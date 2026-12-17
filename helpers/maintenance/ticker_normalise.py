#!/usr/bin/env python3
"""Normalise the company ticker / exchange layer (proposal
``company_ticker_exchange_normalisation`` — S1, S3, S4, S5, S7, plus the two
repairs its execution surfaced, S8 and S9).

Dry-run by default; ``--apply`` writes. Slices select with ``--slices``.

- **S1** — note-backed ``.BO`` tickers become NSE-preferred ``.NS`` where the
  company is on the NSE equity master (ISIN match first — the ISIN is the
  security's identity — then symbol), the note frontmatter ``ticker`` follows,
  and the NSE ISIN is registered. A different entity already holding
  ``<SYM>.NS``, or the twin's ISIN being registered to another entity, blocks
  the move (``conflict`` — usually a duplicate stub, see S4); a symbol-only
  match that fails the name check goes to the review list; names in
  ``HOLD_S1`` wait for an operator identity decision. Where a note's frontmatter
  ticker differs from the entity's but both name the same listing
  (``513108.BO`` vs ``GANDHITUBE.BO``), the note is converged on the entity
  ticker — the price sidecar keys on the alphabetic form.
- **S3** — ``ticker = ''`` becomes NULL (the store contract: NULL = unknown);
  verified fills for the listed names come from ``VERIFIED_TICKERS``.
- **S4** — duplicate-identity folds: when two entities are the same listed
  company (a note-backed row and an exchange-seeded stub holding the NSE
  ticker, or two spellings of one BSE ticker), the stub folds into the
  note-backed row through ``helpers.graph.name_dedup.apply_plan`` — every
  reference re-pointed, the fold ledger appended. Only pairs listed in
  ``FOLDS`` fold; each was reviewed by hand.
- **S5** — NSE-listed names absent from the universe are seeded through
  ``exchange_sync.seed_stubs`` (the seeding contract: ticker + ISIN), never an
  ad-hoc insert. A row that IS in the universe under another spelling fills an
  empty ticker (``fill``) or repoints a note-less stub that carries a stale
  symbol (``repoint``); a note-backed row with a different ticker, a name in
  ``S5_HOLD``, or a containment near-match is reported, never written.
- **S7** — tickers for note-backed companies without one: ``VERIFIED_TICKERS``
  first (exchange master, then web), then an exact legal-name-stem match on the
  exchange masters. Verified-unlisted names stay NULL on purpose.
- **S8** — re-segmentation of the 2026-09-15 D16 backfill rows the BSE store
  holds as ``segment='main'`` although they are not equity (G-secs/SDL, bonds,
  CP, mutual funds, preference shares): ``segment`` becomes the asset class, so
  the equity master stops flagging them ``gone``.
- **S9** — registry repair for the same backfill: the pseudo-IDs
  ``NSE:<SYMBOL>`` / ``BSE:<SYMBOL>`` it left in ``exchange_listings`` were
  registered as ``isin`` rows; they are removed (a real ISIN never contains a
  colon) and ``fold_identifiers.py --apply`` re-adds the real ones.

Every write path goes through ``helpers.core.db.connect()`` (foreign keys on).

Usage:
    python3 helpers/maintenance/ticker_normalise.py                  # plan (dry-run)
    python3 helpers/maintenance/ticker_normalise.py --apply          # execute
    python3 helpers/maintenance/ticker_normalise.py --slices S1,S3   # subset
"""

from __future__ import annotations

import argparse
import collections
import difflib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import duckdb

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.core.duckdb_shared import memory_cap_config, write_txn  # noqa: E402
from helpers.graph import name_dedup as nd  # noqa: E402
from helpers.maintenance.fold_identifiers import _is_isin  # noqa: E402
from helpers.maintenance import exchange_sync as xs  # noqa: E402

SOURCES_DB = _REPO_ROOT / "memory" / "data" / "sources.duckdb"
PRICE_PARQUET = _REPO_ROOT / "memory" / "data" / "price_history_weekly.parquet"
SOURCE_REF = "ticker_normalise"
FOLD_PLAN = _REPO_ROOT / "findata" / "Misc" / "_name_merge_plan_ticker_norm.txt"

# Verified ticker fills (S3 empty-string rows, S7 untickered notes). Each entry
# is (ticker | None, evidence). None = verified UNLISTED (stays NULL on
# purpose). Populated only after an exchange-master or web check — never a
# guess; the evidence string is the re-verification pointer.
VERIFIED_TICKERS: dict[str, tuple[str | None, str]] = {
    # S7 web-verified (2026-12-04, subagent batches) — fills
    "Arcil": (
        "ARCIL.NS",
        "NSE master ARCIL 'Asset Reconstruction Company (India) Limited' INE148G01016; IPO Sep 2026, BSE 544921",
    ),
    "Brooks": (
        "BROOKS.NS",
        "NSE master BROOKS 'Brooks Laboratories Limited' INE650L01011 (pharma; BSE 533543)",
    ),
    "Hitachi Energy": (
        "POWERINDIA.NS",
        "NSE master POWERINDIA 'Hitachi Energy India Limited' INE07Y701011; BSE 543187",
    ),
    "Mod-Tek Packaging": (
        "MOLDTKPAC.NS",
        "NSE master MOLDTKPAC 'Mold-Tek Packaging Limited' INE893J01029; BSE 533080",
    ),
    "Piramal Enterprises": (
        "PIRAMAL.NS",
        "NSE master PIRAMAL 'Piramal Enterprises Limited' INE287B01021; BSE 500302",
    ),
    "SQM Group": (
        "SQM",
        "NYSE master SQM 'Sociedad Quimica y Minera S.A.' (ADR; also Santiago SQM-A/SQM-B)",
    ),
    "HKC": (
        "001399.SZ",
        "web: HKC Corporation Ltd, Shenzhen main board 001399 (IPO 2026-06-26); no SZSE master in the store — fill by hand",
    ),
    # The earlier web pass called this private; the NSE SME master has it
    # (the note itself says "Listed on NSE SME (ticker not yet captured)").
    "Q-Line Biotech": (
        "QLINE.NS",
        "NSE master QLINE 'Q-Line Biotech Limited' INE1G2W01011 (SME, series ST)",
    ),
    # S7 web-verified unlisted (None = verified not publicly traded)
    "Abhyudaya Co-operative Bank": (None, "web: multi-state scheduled cooperative bank, unlisted"),
    "Accelya Holding World": (
        None,
        "web: Spanish private holding (S.L.U.); Accelya Solutions India (ACCELYA.NS) is the listed subsidiary",
    ),
    "Agilus Diagnostics": (None, "web: DRHP withdrawn 2024-02-12; unlisted (ISIN INE089F01014)"),
    "Apollo HealthCo": (
        None,
        "web: demerged Apollo entity; listing expected ~Q4 FY27, not yet listed",
    ),
    "Aster GCC": (
        None,
        "web: private Gulf group; Indian opco renamed Aster DM Quality Care (ASTERDM.NS)",
    ),
    "August Electronics": (
        None,
        "web: private EMS firm (Calgary), acquired by Kaynes Technology May 2025; unlisted",
    ),
    "BPSL": (
        None,
        "web: Bhushan Power & Steel — unlisted public co under JSW control (CIRP resolution)",
    ),
    "BYJUs": (None, "web: Think and Learn Pvt Ltd, private; CIRP since Jul 2024"),
    "Baba Jewellers": (None, "web: private limited (CIN U27141DL2006PTC152515), unlisted"),
    "Bajaj Allianz General Insurance": (
        None,
        "web: unlisted insurer; JV of Bajaj Finserv + Allianz SE",
    ),
    "Bata (BN) BV": (
        None,
        "web: Dutch private holding of Bata India (BATAINDIA.NS); the holding itself unlisted",
    ),
    "Bawa Jewellers": (None, "web: private limited (CIN U36911DL1996PTC077720), unlisted"),
    "Bevco": (None, "web: Beverages Corporation of Kerala — state-owned, unlisted"),
    "Bharat Co operative Bank Mumbai": (
        None,
        "web: multi-state scheduled cooperative bank, unlisted",
    ),
    "Bharat Serums and Vaccines": (
        None,
        "web: private; 100% subsidiary of Mankind Pharma since Oct 2024",
    ),
    "Brakes India": (None, "web: private (Pvt Ltd, TN), TVS/Santhanam controlled; unlisted"),
    "CRIF High Mark": (None, "web: private RBI-licensed credit bureau (CRIF Lending Solutions)"),
    "Camso": (None, "web: private subsidiary (Canada); sold to CEAT Dec 2024; itself unlisted"),
    "Carraro Group": (None, "web: Carraro S.p.A. delisted from Borsa Italiana 2021-08-06; private"),
    "Comfort Click": (None, "web: UK private limited (05614133) + Indian subsidiary; unlisted"),
    "Cosmos Co-operative Bank": (
        None,
        "web: multi-state scheduled cooperative bank (Pune), unlisted",
    ),
    "Damas": (
        None,
        "web: private (Dubai); delisted from Nasdaq Dubai 2012; Titan acquired 67% (2025-26)",
    ),
    "Dr. Dangs Lab": (None, "web: private LLP; acquired by Asia Healthcare Holdings May 2025"),
    "Ecom Express": (
        None,
        "web: public co but unlisted; IPO withdrawn 2025-05-01; Delhivery acquired control",
    ),
    "Emami Agrotech": (
        None,
        "web: unlisted public company (Emami Group arm); no standalone listing",
    ),
    "Encora": (
        None,
        "web: private (Advent/Warburg); acquisition by Coforge announced Dec 2025 (pending)",
    ),
    "Fintellix": (None, "web: private fintech; ICRA acquired 98.75% Oct 2025"),
    "Fisdom": (None, "web: private fintech; acquired by Groww, wholly-owned from 2025-10-03"),
    "Forbes Enviro Solutions": (
        None,
        "web: subsidiary of Forbes and Company; unlisted (BSE 543482 is Eureka Forbes, a different issuer)",
    ),
    "Graviss Foods": (
        None,
        "web: private (CIN U15200MH1984PTC033837); Baskin Robbins franchisee, unlisted",
    ),
    "Gujarat Maritime Board": (None, "web: state-government statutory body, not a company"),
    "Gulf Oil International": (
        None,
        "web: private holding; listed arm is Gulf Oil Lubricants India (GULFOILLUB.NS)",
    ),
    "Haleon India": (
        None,
        "web: no listed Indian entity; GSK Consumer amalgamated into HUL and delisted (2021-06-24)",
    ),
    "IKEA": (None, "web: Ingka Group / Inter IKEA Systems privately held"),
    "Imperial Blue": (None, "web: whisky brand of Pernod Ricard India (private parent)"),
    "JWIL Infra": (
        None,
        "web: public unlisted material subsidiary of JITF Infralogistics (JITFINFRA.NS)",
    ),
    "Janata Sahakari Bank Pune": (
        None,
        "web: urban multi-state scheduled cooperative bank, unlisted",
    ),
    "Jaya Hind Industries": (None, "web: private limited (CIN U74999PN1947PTC005480), unlisted"),
    "Jayhawk": (
        None,
        "web: Jayhawk Fine Chemicals LLC (US, private); acquired by Anupam Rasayan Feb 2026",
    ),
    "Jindal Pipes": (None, "web: active public co but unlisted (CIN U27101UP1970PLC020637)"),
    "Jinnaite Machinery": (None, "web: Chinese private foundry (Hubei), unlisted"),
    "Jos Alukkas": (
        None,
        "web: private (CIN U36911KL2004PTC017440), unlisted; no JOSELUKKA on NSE Emerge",
    ),
    "Jupiter Alloys & Steel India": (
        None,
        "web: amalgamated, was unlisted (CIN U28998WB1982PLC034569)",
    ),
    "KSK Mahanadi": (
        None,
        "web: post-CIRP; JSW Energy plan implemented 2025-03-06 → JSW Mahanadi Power, unlisted",
    ),
    "Kering Beaute": (None, "web: subsidiary of Kering (EPA: KER); no standalone listing"),
    "Kokusan Denki": (None, "web: delisted from TSE 2015-07-24 (cash-out by MAHLE Japan)"),
    "Kotak Mahindra Life Insurance": (
        None,
        "web: 100% subsidiary of Kotak Mahindra Bank, unlisted",
    ),
    "Kutch Copper": (None, "web: Adani Enterprises subsidiary (Mundra smelter), private"),
    "Lucas Indian Service": (None, "web: unlisted public company (CIN U35999TN1930PLC005705)"),
    "Lunolux": (
        None,
        "web: Cyprus SPV of Advent International (holds ~62-72.5% of Eureka Forbes), private",
    ),
    "M1Xchange": (None, "web: private fintech (invoice-discounting platform), unlisted"),
    "Manjushree Technopack": (
        None,
        "web: private (Advent International-owned rigid plastic packaging)",
    ),
    "Medall Healthcare": (None, "web: private healthcare-services company, unlisted"),
    "Meller": (
        None,
        "web: brand of Stellio Ventures S.L. (Spain), private; 80% owned by Lenskart since 2025",
    ),
    "NKGSB Co-operative Bank": (None, "web: multi-state scheduled cooperative bank, unlisted"),
    "NPCIL": (None, "web: state-owned, unlisted"),
    "NSE": (None, "web: NSE Ltd shares not publicly traded"),
    "NSE Clearing": (None, "web: clearing arm of NSE, no separate listing"),
    "NTPC Parmanu Urja Nigam": (
        None,
        "web: wholly owned subsidiary of NTPC (inc 2025-01-07), unlisted",
    ),
    "Nainital Bank": (None, "web: unlisted banking company; Bank of Baroda holds ~98.57%"),
    "Neuberg Diagnostics": (None, "web: private diagnostics company"),
    "Nippon Life India AIF Management": (None, "web: unlisted (NAM-INDIA.NS is the listed AMC)"),
    "OpenAI India": (None, "web: subsidiary of private OpenAI"),
    "Oracle Global Mauritius": (None, "web: Mauritius entity of Oracle, private"),
    "Oswal Woollen Mills": (None, "web: unlisted public company; 2006 DRHP never consummated"),
    "PAGAC Ecstasy": (
        None,
        "web: Singapore private Pte Ltd (ACRA 202024187D); promoter of Nuvama Wealth, itself not listed",
    ),
    "Parksons Packaging": (None, "web: unlisted public company; majority owned by Warburg Pincus"),
    "Parle Products": (None, "web: private"),
    "Pathkind Diagnostics": (None, "web: private diagnostics"),
    "Paul Merchants Finance": (
        None,
        "web: wholly owned NBFC subsidiary of listed Paul Merchants Ltd (PML.NS); subsidiary itself unlisted",
    ),
    "PhonePe": (None, "web: privately held, backed by Walmart"),
    "Q Tech India": (None, "web: private limited (Dixon acquired 51% Sep 2025); unlisted"),
    "RPG Enterprises": (None, "web: holding group, not a listed entity"),
    "Reliance Consumer Products": (None, "web: unlisted subsidiary of Reliance Industries"),
    "Reliance Retail": (None, "web: unlisted subsidiary of Reliance Industries"),
    "Robert Bosch GmbH": (
        None,
        "web: German parent privately held/foundation-owned; the listed Indian entity is Bosch Ltd (BOSCHLTD.NS)",
    ),
    "Royal Enfield": (None, "web: brand of Eicher Motors (EICHERMOT.NS); no standalone listing"),
    "SAS Taiwan": (None, "web: subsidiary of private SAS Institute"),
    "SK Enmove": (
        None,
        "web: Korean subsidiary of SK Innovation; absorbed into SK On effective 2025-11-01; not listed",
    ),
    "SRL Diagnostics": (None, "web: private diagnostics"),
    "Sakam Trading": (None, "web: private"),
    "Samayat Services LLP": (
        None,
        "web: LLP (AAM-5367); promoter of Vishal Mega Mart but itself unlisted",
    ),
    "Saraswat Bank": (None, "web: cooperative bank, unlisted"),
    "Shamrao Vithal Co-operative Bank": (
        None,
        "web: cooperative bank (SVC Co-op Bank Ltd), unlisted",
    ),
    "Shree Hari Infraprojects": (
        None,
        "web: private (CIN U45201RJ2009PTC028804); no NSE Emerge listing found",
    ),
    "Shri Lakshmi Cotsyn": (
        None,
        "web: delisted under liquidation (NSE 2021-08-27, BSE 2021-10-28)",
    ),
    "Simple Energy": (None, "web: private EV startup"),
    "Sterlite Power Transmission": (None, "web: private; bonds listed, equity not listed"),
    "Sunil Bharti Mittal": (None, "web: person, not a company"),
    "Tamil Nadu Industrial Development Corporation": (None, "web: state-owned (TIDCO), unlisted"),
    "Tata AutoComp": (None, "web: JV subsidiary of Tata Sons, unlisted"),
    "Telecommunications Consultants India": (None, "web: state-owned (TCIL), unlisted"),
    "Thane Janata Sahakari Bank (TJSB)": (None, "web: cooperative bank, unlisted"),
    "The Cotton Corporation": (None, "web: state-owned PSU, unlisted"),
    "The ePlane Company": (None, "web: private aerospace startup, unlisted"),
    "Time-bound Solutions": (None, "web: private company, unlisted"),
    "Totally Foxed Solutions": (None, "web: private (bookstore chain), unlisted"),
    "Twizza": (None, "web: South African private company, unlisted"),
    "Unacademy": (None, "web: private edtech, unlisted"),
    "Upstox": (None, "web: Upstox Securities Pvt Ltd — NSE member directory 'Listed: No'"),
    "Vedantu": (None, "web: private edtech, unlisted"),
    "Veeda Clinical Research": (None, "web: DRHP Sep 2021 never launched; unlisted"),
    "Velvette": (None, "web: private beauty brand, unlisted"),
    "Vivo Mobile": (None, "web: private (Vivo Mobile India Pvt Ltd)"),
    "Wabco India": (None, "web: acquired by ZF in 2020 and delisted"),
    "Wall Education": (None, "web: private, unlisted"),
    "Xduce Infotech": (None, "web: private, unlisted"),
    "Yes Securities": (None, "web: brokerage subsidiary of Yes Bank, unlisted"),
    "Yog Loans": (None, "web: brand of private NBFC (Yog NBFC Ltd)"),
    # exchange-master verified (exchange_sync 2026-12-04)
    "Greenleaf Envirotech": (
        "GREENLEAF.NS",
        "NSE master GREENLEAF 'Greenleaf Envirotech Ltd.' INE0PLX01017",
    ),
    "Hero Motors": ("HEROMOTORS.NS", "NSE master HEROMOTORS 'Hero Motors Limited' INE012G01022"),
    "Rentomojo": ("RENTOMOJO.NS", "NSE master RENTOMOJO 'Rentomojo Limited' INE08T701025"),
    "Mastercard": ("MA", "NYSE master MA 'Mastercard Incorporated Common Stock'"),
    "MUFG": ("8306.T", "TSE master 8306 'Mitsubishi UFJ Financial Group,Inc.'"),
    "Anthropic": (
        "ANT",
        "web: Anthropic, PBC Class A trades on Nasdaq as ANT since 2026-11-19"
        " (anthropic.com/news/ipo-close); NASDAQ master row ANT",
    ),
    # web verified (2026-12-04)
    "Sankyu Corporation": ("9065.T", "web: TSE Prime 9065 Sankyu Inc. (en.sankyu.co.jp IR)"),
    "Hyosung": ("004800.KS", "web: KOSPI 004800 Hyosung Corporation (englishdart.fss.or.kr)"),
    "Indorama": ("IVL.BK", "web: SET IVL Indorama Ventures PCL (set.or.th factsheet)"),
    "MHP": ("MHPC.L", "web: LSE GDR MHPC, MHP SE (adrbny.com DR directory)"),
    "ANSA McAL": (None, "listed on TTSE as AMCL — no Yahoo Finance symbol; ticker left NULL"),
    # verified UNLISTED
    "Pizza Hut": (
        None,
        "brand; sold by Yum! Brands to LongRange Capital 2026-09-01 (private)",
    ),
    "Al Habtoor Group": (None, "web: private, family-owned (IPO plans on hold, June 2026)"),
    "General Atomics Aeronautical Systems": (
        None,
        "web: affiliate of privately held General Atomics",
    ),
    "New York Life": (None, "web: mutual insurer, no public stock"),
    "Clix Capital": (None, "web: privately held NBFC; only NCDs listed"),
    "Google": (
        None,
        "subsidiary of Alphabet Inc. (GOOGL) — the entity 'Alphabet' carries the ticker",
    ),
    "Mindtree": (None, "amalgamated into LTIMindtree 2022-11-14 (survivor LTIM.NS)"),
    "Larsen & Toubro Infotech": (
        None,
        "renamed LTIMindtree 2022-11-15 — former name of the entity 'LTIMindtree'"
        " (LTIM.NS); rename-fold follow-up",
    ),
    "Kelvin": (
        None,
        "Kelvin Air Conditioning and Ventilation Systems Private Limited — private,"
        " never listed (CIN U74999MH2007PTC174783); 51.33% owned by Fabtech"
        " Technologies Cleanrooms Ltd (BSE 544332) since 2025-04-03",
    ),
}

# Reviewed duplicate-identity folds (canonical, variant): the variant is an
# exchange-seeded stub (no note) for the same listed company.
FOLDS: list[tuple[str, str]] = [
    ("EaseMyTrip (Easy Trip Planners)", "Easy Trip Planners"),
    ("Fredun Pharma", "Fredun Pharmaceuticals"),
    ("Thomas Scott", "Thomas Scott (India)"),
    ("Forbes and Company", "Forbes & Company"),
    ("Anthropic", "Anthropic, PBC - Class A Common Stock"),
    ("MUFG", "Mitsubishi UFJ Financial Group,Inc"),
    ("Sankyu Corporation", "SANKYU INC"),
    ("HEG", "HEG Graphite"),
    ("LTM", "LTIMindtree"),
    ("LTM", "Larsen & Toubro Infotech"),
    ("Arcil", "Asset Reconstruction Company (India)"),
    ("Brooks", "Brooks Laboratories"),
    ("Hitachi Energy India", "Hitachi Energy"),
    ("Mold Tek Packaging", "Mod-Tek Packaging"),
    ("TSF Investments", "TSF Group"),
]

# S1 names that wait for an operator identity decision (reason).
HOLD_S1: dict[str, str] = {
    "HEG": (
        "HEG.BO (scrip 509631) now trades as HEG Advanced Materials; the"
        " note-backed 'HEG' is the graphite business, repointed to"
        " HEGRAPHITE.NS through S5 (operator ruling 2026-12-04) — a bare"
        " symbol move to the stale NSE 'HEG' row would be wrong"
    ),
}

S5_HOLD: dict[str, str] = {}

# Reviewed NSE-symbol -> existing entity spellings the name stem cannot bridge.
S5_ALIASES: dict[str, str] = {
    "INDPRUD": "The Industrial & Prudential Investment Co",
    "LAKSHMIMIL": "The Lakshmi Mills Company",
}

# Reviewed ticker corrections (entity -> NSE symbol, evidence): the entity carries
# a symbol that is not the company's NSE symbol, so the master row's ISIN never
# reached it.
VERIFIED_REPOINTS: dict[str, tuple[str, str]] = {
    "HEG": (
        "HEGRAPHITE",
        "operator ruling 2026-12-04: the note tracks the graphite business,"
        " re-listed as HEG Limited (HEGRAPHITE.NS, INE0Y9J01020, BSE 544896)"
        " after the 2026-09-01 demerger",
    ),
    "Trident Techlabs": (
        "TECHLABS",
        "NSE master TECHLABS 'Trident Techlabs Ltd.' INE0QD201012 — TRIDENTTECH is not an NSE symbol",
    ),
    "ABS Marine Services": (
        "ABSMARINE",
        "NSE master ABSMARINE 'ABS Marine Services Ltd.' INE0QRV01016 — ABS is not its NSE symbol",
    ),
    "Sacheerome": (
        "SACHEEROME",
        "NSE master SACHEEROME 'Sacheerome Ltd.' INE1ARD01016 — SACHEOME is a misspelling",
    ),
    "Cyber Media Research & Services": (
        "CMRSL",
        "NSE master CMRSL 'Cyber Media Research & Services Ltd.' INE075Z01011 — CYBERMEDIA.BO is"
        " the parent Cyber Media (India)",
    ),
}

NAME_CHECK_MIN = 0.5  # difflib ratio on slug names for symbol-only matches
NEAR_MIN = 10  # chars of the shorter stem before a containment match blocks a seed

_TOKEN = re.compile(r"[^a-z0-9]+")
_LEGAL_TAILS = frozenset(
    {
        "the",
        "and",
        "company",
        "co",
        "corporation",
        "corp",
        "limited",
        "ltd",
        "plc",
        "pvt",
        "private",
        "llp",
    }
)

# Yahoo Finance ticker form per exchange master (the store's ticker convention).
YAHOO_SUFFIX = {
    "NSE": ".NS",
    "BSE": ".BO",
    "TSE": ".T",
    "HKEX": ".HK",
    "KRX": ".KS",
    "LSE": ".L",
    "TWSE": ".TW",
    "XETRA": ".DE",
    "EURONEXT": ".PA",
    "TSX": ".TO",
    "SSE": ".SS",
    "SZSE": ".SZ",
}
BARE_EXCHANGES = frozenset({"NASDAQ", "NYSE", "NYSEAMER", "NYSEARCA", "BATS"})
EXCHANGE_RANK = (
    "NSE",
    "NASDAQ",
    "NYSE",
    "BSE",
    "TSE",
    "HKEX",
    "KRX",
    "TWSE",
    "XETRA",
    "EURONEXT",
    "TSX",
    "LSE",
    "NYSEAMER",
    "NYSEARCA",
    "BATS",
    "SSE",
    "SZSE",
)


def slug(name: str) -> str:
    """Lowercase alnum tokens joined by single spaces ('L&T Infotech' ->
    'l t infotech') — the comparison form for the name check."""
    return " ".join(t for t in _TOKEN.sub(" ", (name or "").lower()).split() if t)


def stem(name: str) -> str:
    """Legal-name stem: slug of the cleaned name without legal tails
    ('Greenleaf Envirotech' == 'Greenleaf Envirotech Ltd.')."""
    return " ".join(t for t in slug(xs.clean_name(name or "")).split() if t not in _LEGAL_TAILS)


def name_ratio(a: str, b: str) -> float:
    sa, sb = slug(a), slug(b)
    if not sa or not sb:
        return 0.0
    if sa == sb or sa in sb or sb in sa:
        return 1.0
    return difflib.SequenceMatcher(None, sa, sb).ratio()


def yahoo_ticker(exchange: str, symbol: str) -> str | None:
    """The store's ticker for an (exchange, symbol) master row, or None when
    the exchange has no Yahoo Finance suffix."""
    base = symbol.split(".")[0] if exchange == "KRX" else symbol
    if exchange in BARE_EXCHANGES:
        return base.upper()
    suf = YAHOO_SUFFIX.get(exchange)
    return f"{base}{suf}" if suf else None


def load_masters() -> dict[str, list[dict]]:
    """Equity masters from the exchange store. Only segmented rows count: the
    D16 bhavcopy residue (``segment IS NULL``, no ISIN, names cut at 30
    characters) is not a master and never vouches for a ticker."""
    from helpers.misc.duckdb_lock import open_read_only

    # Wire-routes if sources.duckdb is ever served; identical read today.
    con = open_read_only(SOURCES_DB)
    try:
        rows = con.execute(
            "select exchange, symbol, name, isin, segment, asset_type, fetched_at::varchar"
            " from exchange_listings where asset_type = 'equity' and segment is not null"
        ).fetchall()
    finally:
        con.close()
    out: dict[str, list[dict]] = collections.defaultdict(list)
    for exch, sym, nm, isin, seg, atype, fetched in rows:
        out[exch].append(
            {
                "exchange": exch,
                "symbol": sym,
                "name": nm or "",
                "isin": isin,
                "segment": seg,
                "asset_type": atype,
                "fetched_at": fetched or "",
            }
        )
    return out


def _newest(rows: list[dict]) -> dict | None:
    """The newest-fetched row (today's master beats a 2026-09-15 backfill)."""
    return max(rows, key=lambda r: (r["fetched_at"], r["segment"] == "main")) if rows else None


# --------------------------------------------------------------------- S1
def _s1_find_twin(
    isins: set[str], sym: str, bse_isins: dict[str, set[str]], nse_by_isin: dict, nse_by_sym: dict
) -> tuple[dict | None, str | None]:
    """``(twin, via)`` for a .BO symbol: route 1 an ISIN the entity already
    carries, route 2 the ISIN(s) the BSE master holds for the symbol, route 3
    bare symbol equality."""
    for i in sorted(isins):
        if i in nse_by_isin:
            return nse_by_isin[i], "isin:entity"
    for i in sorted(bse_isins.get(sym, ())):
        if i in nse_by_isin:
            return nse_by_isin[i], "isin:bse-master"
    if sym in nse_by_sym:
        return nse_by_sym[sym], "symbol"
    return None, None


def _s1_decide(
    con, rec: dict, twin: dict | None, via: str | None, holders: dict[str, str]
) -> tuple[str, dict]:
    """``(bucket, record)`` for one .BO entity (move / review / bse_only /
    conflict / hold); every reason string is the operator-facing one."""
    if twin is None:
        return "bse_only", rec | {"reason": "no NSE equity twin in the master"}
    name = rec["name"]
    new = twin["symbol"] + ".NS"
    ratio = name_ratio(name, twin["name"])
    rec |= {
        "new": new,
        "isin": twin["isin"],
        "nse_name": twin["name"],
        "ratio": round(ratio, 2),
    }
    if name in HOLD_S1:
        return "hold", rec | {"reason": HOLD_S1[name]}
    if via == "symbol" and ratio < NAME_CHECK_MIN:
        return "review", rec | {"reason": "symbol-only match fails the name check"}
    other = holders.get(new.lower())
    if other and other != name:
        return "conflict", rec | {"reason": f"{new} already held by {other}"}
    if via != "isin:entity" and twin["isin"]:
        owner = con.execute(
            "select entity_name from entity_identifiers where identifier_type = 'isin'"
            " and identifier_value = ? and entity_name != ? limit 1",
            [twin["isin"], name],
        ).fetchone()
        if owner:
            return "conflict", rec | {"reason": f"ISIN {twin['isin']} registered to {owner[0]}"}
    return "move", rec


def plan_s1(con, masters: dict[str, list[dict]]) -> dict:
    """For each note-backed .BO entity: find its NSE twin and decide."""
    nse = masters.get("NSE", [])
    by_isin: dict[str, list[dict]] = collections.defaultdict(list)
    by_sym: dict[str, list[dict]] = collections.defaultdict(list)
    for r in nse:
        if r["isin"]:
            by_isin[r["isin"]].append(r)
        by_sym[r["symbol"]].append(r)
    nse_by_isin = {i: _newest(rs) for i, rs in by_isin.items()}
    nse_by_sym = {s: _newest(rs) for s, rs in by_sym.items()}
    bse_isins: dict[str, set[str]] = {}
    for r in masters.get("BSE", []):
        if r["isin"]:
            bse_isins.setdefault(r["symbol"], set()).add(r["isin"])

    rows = con.execute(
        "select name, ticker, file_path from entities where entity_type = 'company'"
        " and file_path is not null and ticker like '%.BO' order by name"
    ).fetchall()
    holders: dict[str, str] = {
        t.lower(): n
        for t, n in con.execute(
            "select ticker, name from entities where ticker is not null"
            " and ticker != '' and entity_type = 'company'"
        ).fetchall()
    }
    plan: dict[str, list[dict]] = {
        "move": [],
        "review": [],
        "bse_only": [],
        "conflict": [],
        "hold": [],
        "converge": [],
    }
    for name, ticker, path in rows:
        sym = ticker[:-3]
        note_ticker = _note_ticker(path)
        isins = {
            v
            for (v,) in con.execute(
                "select identifier_value from entity_identifiers"
                " where entity_name = ? and identifier_type = 'isin'",
                [name],
            ).fetchall()
        }
        twin, via = _s1_find_twin(isins, sym, bse_isins, nse_by_isin, nse_by_sym)
        rec = {"name": name, "old": ticker, "note_ticker": note_ticker, "path": path, "via": via}
        key, rec = _s1_decide(con, rec, twin, via, holders)
        plan[key].append(rec)
    # notes whose frontmatter ticker disagrees with the entity on a listing
    # that stays .BO: converge on the entity ticker (price-sidecar form)
    for rec in plan["bse_only"] + plan["review"] + plan["conflict"] + plan["hold"]:
        if rec["note_ticker"] != rec["old"]:
            plan["converge"].append(rec | {"target": rec["old"]})
    return plan


def _note_ticker(path: str | None) -> str | None:
    """The note frontmatter's ticker value (None for null / missing)."""
    if not path or not Path(path).is_file():
        return None
    parts = Path(path).read_text(encoding="utf-8").split("---", 2)
    if len(parts) < 3 or parts[0].strip():
        return None
    m = re.search(r"(?m)^ticker:(.*)$", parts[1])
    if not m:
        return None
    v = m.group(1).split("#")[0].strip().strip("'\"")
    return None if v in ("", "null", "None", "~") else v


def _rewrite_note_ticker(path: str, new: str, today: str, old: str | None = None) -> bool:
    """Set the frontmatter ``ticker`` value and bump ``last_modified``.

    ``old`` names the value expected on the line (verbatim); None matches a
    null / empty value (``ticker: null``). A filled ticker also drops a
    ``listed: false`` line — the flag records known-unlisted companies."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    if len(parts) < 3 or parts[0].strip():
        return False
    fm = parts[1]
    if old is None:
        pat = r"(?m)^(ticker:[ \t]*)['\"]?(?:null|None|~)?['\"]?[ \t]*$"
    else:
        pat = rf"(?m)^(ticker:[ \t]*)['\"]?{re.escape(old)}['\"]?[ \t]*(?:#.*)?$"
    # unquoted, the corpus convention (966 notes carry ``ticker: X.NS`` bare)
    fm2, n = re.subn(pat, lambda m: m.group(1) + new, fm, count=1)
    if n != 1:
        return False
    fm2 = re.sub(r"(?m)^listed:[ \t]*false[ \t]*\r?\n", "", fm2, count=1)
    fm2 = re.sub(r"(?m)^last_modified:.*$", f"last_modified: '{today}'", fm2, count=1)
    p.write_text("---".join((parts[0], fm2, parts[2])), encoding="utf-8")
    return True


def apply_s1(con, plan: dict, today: str) -> list[dict]:
    done = []
    for rec in plan["move"]:
        if not _rewrite_note_ticker(rec["path"], rec["new"], today, old=rec["note_ticker"]):
            print(f"  ! note frontmatter ticker not rewritten: {rec['path']}")
            continue
        con.execute(
            "update entities set ticker = ?, last_updated = now() where name = ?",
            [rec["new"], rec["name"]],
        )
        if rec["isin"]:
            con.execute(
                "insert or ignore into entity_identifiers (entity_name, identifier_type,"
                " identifier_value, namespace, source_ref, created_at, last_updated)"
                " values (?, 'isin', ?, 'NSE', ?, now(), now())",
                [rec["name"], rec["isin"], SOURCE_REF],
            )
        done.append(rec)
    for rec in plan["converge"]:
        if _rewrite_note_ticker(rec["path"], rec["target"], today, old=rec["note_ticker"]):
            done.append(rec | {"new": rec["target"]})
        else:
            print(f"  ! note frontmatter ticker not converged: {rec['path']}")
    con.commit()
    return done


# ----------------------------------------------------------- S3 / S7 fills
def plan_fills(con, names: list[tuple[str, str | None]], masters: dict[str, list[dict]]) -> dict:
    """Ticker decisions for (name, note path) pairs: VERIFIED_TICKERS first,
    then an exact legal-name-stem match on the equity masters."""
    by_stem: dict[str, list[dict]] = collections.defaultdict(list)
    for rows in masters.values():
        for r in rows:
            by_stem[stem(r["name"])].append(r)
    holders: dict[str, str] = {
        t.lower(): n
        for t, n in con.execute(
            "select ticker, name from entities where ticker is not null"
            " and ticker != '' and entity_type = 'company'"
        ).fetchall()
    }
    out: dict[str, list] = {"fill": [], "unlisted": [], "unverified": [], "dup": []}
    for name, path in names:
        if name in VERIFIED_TICKERS:
            ticker, evidence = VERIFIED_TICKERS[name]
            if ticker is None:
                out["unlisted"].append({"name": name, "evidence": evidence})
                continue
            rec = {
                "name": name,
                "path": path,
                "ticker": ticker,
                "evidence": evidence,
                "via": "verified",
            }
        else:
            cands = by_stem.get(stem(name), [])
            isins = {r["isin"] for r in cands if r["isin"]}
            pick = _pick_master_row(cands) if len(isins) <= 1 else None
            if pick is None:
                out["unverified"].append(name)
                continue
            ticker = yahoo_ticker(pick["exchange"], pick["symbol"])
            evidence = f"{pick['exchange']} master {pick['symbol']} '{pick['name']}' {pick['isin'] or ''}".strip()
            if ticker is None:
                out["unlisted"].append({"name": name, "evidence": f"listed elsewhere — {evidence}"})
                continue
            rec = {
                "name": name,
                "path": path,
                "ticker": ticker,
                "evidence": evidence,
                "via": "master",
            }
        other = holders.get(rec["ticker"].lower())
        if other and other != name:
            out["dup"].append(rec | {"held_by": other})
            continue
        out["fill"].append(rec)
    return out


def _pick_master_row(cands: list[dict]) -> dict | None:
    """One master row for a stem: the best-ranked exchange, newest fetch."""
    if not cands:
        return None
    rank = {e: i for i, e in enumerate(EXCHANGE_RANK)}
    return min(
        cands, key=lambda r: (rank.get(r["exchange"], 99), r["segment"] != "main", r["fetched_at"])
    )


def plan_s3(con, masters: dict[str, list[dict]]) -> dict:
    empty = con.execute(
        "select name, file_path from entities where ticker = '' order by name"
    ).fetchall()
    out = plan_fills(con, list(empty), masters)
    out["to_null"] = [
        {"name": n, "path": p} for n, p in empty if n not in {r["name"] for r in out["fill"]}
    ]
    return out


def plan_s7(con, masters: dict[str, list[dict]]) -> dict:
    rows = con.execute(
        "select name, file_path from entities where entity_type = 'company' and file_path"
        " is not null and ticker is null order by name"
    ).fetchall()
    return plan_fills(con, rows, masters)


def apply_fills(con, recs: list[dict], today: str) -> list[dict]:
    done = []
    with con:  # the research-store connection runs the block as one transaction
        for rec in recs:
            cur = con.execute(
                "select ticker from entities where name = ?", [rec["name"]]
            ).fetchone()
            if cur is None:
                print(f"  ! no such entity: {rec['name']!r}")
                continue
            if (cur[0] or "").lower() == rec["ticker"].lower():
                continue  # an earlier slice already filled it
            con.execute(
                "update entities set ticker = ?, last_updated = now() where name = ?",
                [rec["ticker"], rec["name"]],
            )
            if rec["ticker"].endswith(".NS") and rec.get("isin"):
                con.execute(
                    "insert or ignore into entity_identifiers (entity_name, identifier_type,"
                    " identifier_value, namespace, source_ref, created_at, last_updated)"
                    " values (?, 'isin', ?, 'NSE', ?, now(), now())",
                    [rec["name"], rec["isin"], SOURCE_REF],
                )
            done.append(rec)
    for rec in done:  # after the commit: a failed rewrite is a visible note lag
        if rec["path"] and not _rewrite_note_ticker(rec["path"], rec["ticker"], today, old=None):
            print(f"  ! note frontmatter ticker not rewritten: {rec['path']}")
    return done


# --------------------------------------------------------------- S4 folds
def plan_s4(con) -> list[dict]:
    out = []
    for canon, variant in FOLDS:
        c = con.execute(
            "select entity_type, file_path, ticker from entities where name = ?", [canon]
        ).fetchone()
        v = con.execute(
            "select entity_type, file_path, ticker from entities where name = ?", [variant]
        ).fetchone()
        rec: dict = {"canonical": canon, "variant": variant, "status": "fold"}
        if v is None:
            rec["status"] = "already-absent"
        elif c is None:
            rec["status"] = "REFUSE: canonical missing"
        elif c[0] != v[0]:
            rec["status"] = f"REFUSE: entity_type {c[0]} vs {v[0]}"
        elif v[1]:
            rec["status"] = "REFUSE: variant carries a note"
        rec |= {
            "canonical_ticker": c[2] if c else None,
            "variant_ticker": v[2] if v else None,
            "variant_refs": _refs(con, variant) if v else {},
        }
        out.append(rec)
    return out


def _refs(con, name: str) -> dict[str, int]:
    """Every (table.column) count holding ``name`` — the post-fold dangling
    check (``pragma table_info`` names sit at index 1)."""
    out: dict[str, int] = {}
    for t in sorted(nd._table_names(con)):  # noqa: SLF001  # the fold's own table probe
        cols = [r[1] for r in con.execute(f"pragma table_info('{t}')").fetchall()]
        for c in cols:
            try:
                n = con.execute(
                    f'select count(*) from "{t}" where "{c}" = ?',  # noqa: S608  # identifiers from the schema probe
                    [name],
                ).fetchone()[0]
            except Exception:  # noqa: BLE001, S112  # non-text columns reject the comparison
                continue
            if n:
                out[f"{t}.{c}"] = n
    return out


def apply_folds(con, plan: list[dict], today: str) -> dict:
    """Write the fold plan artifacts, then run the repo's fold."""
    live = [r for r in plan if r["status"] == "fold"]
    if not live:
        return {"folded": 0, "note": "nothing to fold"}
    lines = [
        f"# Entity-name merge plan (ticker_normalise S4 — {today})",
        f"# clusters: {len(live)} | source: duplicate-identity folds that block S1/S3",
        "# survivor rule: the note-backed row wins; the variant is an exchange-seeded stub",
        "# applied by helpers/maintenance/ticker_normalise.py --slices S4 --apply",
        f"# machine form: {FOLD_PLAN.with_suffix('.jsonl').name} (verbatim names; regenerate together)",
        "",
    ]
    jsonl = []
    for r in live:
        lines.append(
            f"== {r['canonical']}  (key: {nd.normalise(r['canonical'])}; refs {r['variant_refs']})"
        )
        lines.append(f"   {r['variant']}  -> fold")
        lines.append("")
        jsonl.append(
            {
                "canonical": r["canonical"],
                "variants": [r["variant"]],
                "key": nd.normalise(r["canonical"]),
                "listed_hit": bool(r["canonical_ticker"]),
            }
        )
    FOLD_PLAN.write_text("\n".join(lines) + "\n", encoding="utf-8")
    FOLD_PLAN.with_suffix(".jsonl").write_text(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in jsonl), encoding="utf-8"
    )
    # fold_identifiers rewrites this table per entity; a variant row is stale
    # the moment its entity folds
    # one scalar statement per variant: the wire binds scalars only
    con.executemany(
        "delete from entity_resolution_status where entity_name = ?",
        [(r["variant"],) for r in live],
    )
    con.commit()
    res = nd.apply_plan(con, FOLD_PLAN, yes=True)
    closed = 0
    with con:
        for r in live:
            # a membership the fold left under the old spelling: drop it where
            # the canonical already sits on that hyperedge, re-point it otherwise
            closed += con.execute(
                "delete from hyper_incidences where entity_name = ? and exists ("
                "select 1 from hyper_incidences c where c.edge_id = hyper_incidences.edge_id"
                " and c.entity_name = ?)",
                [r["variant"], r["canonical"]],
            ).rowcount
            con.execute(
                "update hyper_incidences set entity_name = ? where entity_name = ?",
                [r["canonical"], r["variant"]],
            )
    res["memberships_closed"] = closed
    res["dangling"] = {r["variant"]: _refs(con, r["variant"]) for r in live}
    return res


# --------------------------------------------------------------------- S5
def _s5_classify_candidate(rec: dict, cands: list[tuple]) -> tuple[str, dict]:
    """``(bucket, record)`` for a master row with same-stem entity
    candidates: fill an entity with no ticker, repoint a verified one, else
    hold (ambiguous stem, or a different ticker)."""
    e = cands[0]
    rec |= {"entity": e[0], "entity_ticker": e[1], "note": bool(e[2]), "path": e[2]}
    verified = VERIFIED_REPOINTS.get(e[0])
    if len(cands) > 1:
        return "hold", rec | {"reason": f"ambiguous: {len(cands)} entities share the stem"}
    if not e[1]:
        return "fill", rec
    if verified and verified[0] == rec["symbol"]:
        return "repoint", rec | {"reason": verified[1]}
    return "hold", rec | {"reason": "entity carries a different ticker"}


def _near_entities(by_stem: dict[str, list[tuple]], k: str) -> list[str]:
    """Entity names whose stem contains, or is contained in, ``k`` (both at
    least ``NEAR_MIN`` long) — the 'near miss' review list."""
    return sorted(
        {
            e[0]
            for s_, es in by_stem.items()
            if s_ and s_ != k and (s_ in k or k in s_) and min(len(s_), len(k)) >= NEAR_MIN
            for e in es
        }
    )


def _s5_open_master_rows(masters: dict[str, list[dict]], registered: set[str]) -> list[dict]:
    """Master rows still worth a listing: a real, unregistered ISIN, one
    row per symbol (the master carries a symbol once per series), and not
    an instrument series. Each row carries its planned ``ticker``."""
    seen: set[str] = set()
    rows = []
    for r in masters.get("NSE", []):
        if not r["isin"] or not _is_isin(r["isin"]) or r["isin"] in registered:
            continue
        if r["symbol"] in seen or xs.is_instrument_series(r["symbol"]):
            continue
        seen.add(r["symbol"])
        rows.append(r | {"ticker": r["symbol"] + ".NS"})
    return rows


def _s5_classify_candidate(rec: dict, cands: list[tuple]) -> tuple[str, dict]:
    """``(bucket, record)`` for a master row with same-stem entity
    candidates: fill an entity with no ticker, repoint a verified one, else
    hold (ambiguous stem, or a different ticker)."""
    e = cands[0]
    rec |= {"entity": e[0], "entity_ticker": e[1], "note": bool(e[2]), "path": e[2]}
    verified = VERIFIED_REPOINTS.get(e[0])
    if len(cands) > 1:
        return "hold", rec | {"reason": f"ambiguous: {len(cands)} entities share the stem"}
    if not e[1]:
        return "fill", rec
    if verified and verified[0] == rec["symbol"]:
        return "repoint", rec | {"reason": verified[1]}
    return "hold", rec | {"reason": "entity carries a different ticker"}


def _near_entities(by_stem: dict[str, list[tuple]], k: str) -> list[str]:
    """Entity names whose stem contains, or is contained in, ``k`` (both at
    least ``NEAR_MIN`` long) — the 'near miss' review list."""
    return sorted(
        {
            e[0]
            for s_, es in by_stem.items()
            if s_ and s_ != k and (s_ in k or k in s_) and min(len(s_), len(k)) >= NEAR_MIN
            for e in es
        }
    )


def plan_s5(con, masters: dict[str, list[dict]]) -> dict:
    """NSE equity rows with no identifier link and no entity ticker. Only a
    real ISIN vouches for a listing — the D16 backfill left pseudo-IDs
    (``NSE:DRAGARWQ``) on rows that are not listings."""
    ents = con.execute(
        "select name, ticker, file_path from entities where entity_type = 'company'"
    ).fetchall()
    by_stem: dict[str, list[tuple]] = collections.defaultdict(list)
    for e in ents:
        by_stem[stem(e[0])].append(e)
    by_ticker = {e[1].lower(): e for e in ents if e[1]}
    registered = {
        v
        for (v,) in con.execute(
            "select identifier_value from entity_identifiers where identifier_type = 'isin'"
        ).fetchall()
    }
    out: dict[str, list[dict]] = {
        "fill": [],
        "repoint": [],
        "hold": [],
        "near": [],
        "seed": [],
        "delete": [],
    }
    for name, ticker, _path in ents:
        if ticker == "SMLMAH-RE":  # rights entitlement minted as a company 2026-12-04
            out["delete"].append({"name": name, "ticker": ticker, "refs": _refs(con, name)})
    for rec in _s5_open_master_rows(masters, registered):
        if by_ticker.get(rec["ticker"].lower()) or by_ticker.get(rec["symbol"].lower() + ".bo"):
            continue  # covered: an entity already carries the ticker
        cands = by_stem.get(stem(rec["name"]), [])
        if not cands and rec["symbol"] in S5_ALIASES:
            cands = [e for e in ents if e[0] == S5_ALIASES[rec["symbol"]]]
        if cands:
            key, rec = _s5_classify_candidate(rec, cands)
            out[key].append(rec)
            continue
        if rec["symbol"] in S5_HOLD:
            out["hold"].append(rec | {"reason": S5_HOLD[rec["symbol"]]})
            continue
        near = _near_entities(by_stem, stem(rec["name"]))
        if near:
            out["near"].append(rec | {"entities": near[:4]})
            continue
        out["seed"].append(rec)
    return out


def apply_s5(con, plan: dict, today: str) -> dict:
    out: dict[str, object] = {}
    # the master row carries the LISTING name; the fill acts on the entity
    fills = [r | {"name": r["entity"]} for r in plan["fill"]]
    out["filled"] = apply_fills(con, fills, today)
    rewritten: list[dict] = []
    with con:  # the research-store connection runs the block as one transaction
        for rec in plan["repoint"]:
            con.execute(
                "update entities set ticker = ?, last_updated = now() where name = ?",
                [rec["ticker"], rec["entity"]],
            )
            con.execute(
                "insert or ignore into entity_identifiers (entity_name, identifier_type,"
                " identifier_value, namespace, source_ref, created_at, last_updated)"
                " values (?, 'isin', ?, 'NSE', ?, now(), now())",
                [rec["entity"], rec["isin"], SOURCE_REF],
            )
            rewritten.append(rec)
        removed = []
        for rec in plan["delete"]:
            others = {k: v for k, v in rec["refs"].items() if k != "entities.name"}
            if others:
                print(f"  ! referenced elsewhere, kept: {rec['name']} {others}")
                continue  # referenced elsewhere — leave it for a reviewed fold
            con.execute("delete from entities where name = ?", [rec["name"]])
            removed.append(rec["name"])
    for rec in rewritten:  # after the commit: a failed rewrite is a visible note lag
        if rec["note"] and not _rewrite_note_ticker(
            rec["path"], rec["ticker"], today, old=rec["entity_ticker"]
        ):
            print(f"  ! note frontmatter ticker not rewritten: {rec['path']}")
    out["repointed"] = len(rewritten)
    out["deleted"] = removed
    out["seeded"] = xs.seed_stubs(plan["seed"], apply=True)  # the seeding contract
    return out


# ------------------------------------------------------------------ main
def _price_census(tickers: list[str]) -> dict:
    """How many of these tickers have weekly price rows (price_sync keys on
    the ticker — a .BO -> .NS move must be reported against the sidecar)."""
    if not tickers or not PRICE_PARQUET.is_file():
        return {"checked": 0, "with_prices": 0, "rows": 0}
    con = duckdb.connect(":memory:", **memory_cap_config())
    try:
        with_prices = 0
        total = 0
        for i in range(0, len(tickers), 500):
            chunk = tickers[i : i + 500]
            # one literal statement: the parquet path and the ticker chunk
            # ride binds (read_parquet cannot be prepared inside CREATE VIEW)
            row = con.execute(
                "select count(distinct symbol), count(*) from read_parquet(?) "
                "where list_contains(?::VARCHAR[], symbol)",
                [str(PRICE_PARQUET), chunk],
            ).fetchone()
            with_prices += row[0] if row else 0
            total += row[1] if row else 0
    finally:
        con.close()
    return {"checked": len(tickers), "with_prices": with_prices, "rows": total}


# ------------------------------------------------------------------ S8 / S9
def plan_s8(scon) -> dict:
    """The re-segmentation plan, by asset class, plus any doubled key."""
    by_class = scon.execute(
        "select asset_type,"
        " case when asset_type = 'other' and symbol like '8%' then 'gsec' else asset_type end,"
        " count(*) from exchange_listings"
        " where exchange = 'BSE' and segment = 'main' and asset_type <> 'equity'"
        " group by 1, 2 order by 1, 2"
    ).fetchall()
    dups = scon.execute(
        "select symbol, segment, list(asset_type order by asset_type) from exchange_listings"
        " where exchange = 'BSE' group by 1, 2 having count(*) > 1 order by 1"
    ).fetchall()
    return {
        "by_class": [{"asset_type": a, "new_segment": seg, "rows": n} for a, seg, n in by_class],
        "total": sum(n for _, _, n in by_class),
        "dup_keys": [
            {"symbol": sym, "segment": seg, "asset_types": list(t)} for sym, seg, t in dups
        ],
    }


def apply_s8(scon, plan: dict) -> dict:
    """One UPDATE (segment = asset class); a doubled BSE key loses its
    non-equity row (the first fold-guard draft inserted it on 2026-12-04)."""
    removed = 0
    with write_txn(scon):
        for d in plan["dup_keys"]:
            cur = scon.execute(
                "delete from exchange_listings where exchange = 'BSE' and symbol = ?"
                " and segment = ? and asset_type <> 'equity'"
                " and exists (select 1 from exchange_listings k where k.exchange = 'BSE'"
                " and k.symbol = ? and k.segment = ? and k.asset_type = 'equity')",
                [d["symbol"], d["segment"], d["symbol"], d["segment"]],
            ).fetchone()
            removed += cur[0] if cur else 0
        moved = scon.execute(
            "update exchange_listings set segment ="
            " case when asset_type = 'other' and symbol like '8%' then 'gsec'"
            " else asset_type end"
            " where exchange = 'BSE' and segment = 'main' and asset_type <> 'equity'"
        ).fetchone()
    left = scon.execute(
        "select count(*) from exchange_listings"
        " where exchange = 'BSE' and segment = 'main' and asset_type <> 'equity'"
    ).fetchone()[0]
    return {"moved": moved[0] if moved else 0, "dup_removed": removed, "left": left}


def plan_s9(con) -> dict:
    """Registry pseudo-ISIN rows, split by whether a real ISIN already sits
    beside them on the same entity."""
    rows = con.execute(
        "select j.entity_name, j.identifier_value,"
        " exists(select 1 from entity_identifiers k where k.entity_name = j.entity_name"
        " and k.identifier_type = 'isin' and k.identifier_value not like '%:%')"
        " from entity_identifiers j"
        " where j.identifier_type = 'isin' and j.identifier_value like '%:%'"
        " order by 1"
    ).fetchall()
    return {
        "count": len(rows),
        "with_real_sibling": [r[0] for r in rows if r[2]],
        "without_real_sibling": [r[0] for r in rows if not r[2]],
        "values": [r[1] for r in rows],
    }


def apply_s9(con) -> int:
    cur = con.execute(
        "delete from entity_identifiers"
        " where identifier_type = 'isin' and identifier_value like '%:%'"
    ).fetchone()
    con.commit()
    return cur[0] if cur else 0


def main() -> int:  # noqa: C901  # CLI arg dispatcher (one branch per mode/flag combination)
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--apply", action="store_true", help="write (default: dry-run plan)")
    ap.add_argument("--slices", default="S4,S1,S3,S5,S7", help="comma list")
    ap.add_argument("--report", type=Path, help="write the plan/execution log as JSON here")
    args = ap.parse_args()
    slices = {s.strip().upper() for s in args.slices.split(",")}
    today = datetime.now(UTC).strftime("%Y-%m-%d")

    masters = load_masters()
    con = connect()
    log: dict[str, object] = {"date": today, "apply": args.apply}
    if "S8" in slices:
        from helpers.misc.duckdb_lock import open_read_only

        scon = xs._connect() if args.apply else open_read_only(SOURCES_DB)
        try:
            p8 = plan_s8(scon)
            log["S8_plan"] = p8
            print(
                f"[S8] BSE 'main' rows that are not equity: {p8['total']}; doubled keys: {len(p8['dup_keys'])}"
            )
            for c in p8["by_class"]:
                print(f"     {c['asset_type']} -> {c['new_segment']}: {c['rows']}")
            if args.apply:
                log["S8_applied"] = apply_s8(scon, p8)
                print(f"     applied: {log['S8_applied']}")
        finally:
            scon.close()
    try:
        if "S9" in slices:
            p9 = plan_s9(con)
            log["S9_plan"] = {k: v for k, v in p9.items() if k != "values"}
            print(
                f"[S9] registry pseudo-ISIN rows: {p9['count']} "
                f"(real sibling: {len(p9['with_real_sibling'])}, none: {len(p9['without_real_sibling'])})"
            )
            if args.apply:
                log["S9_applied"] = apply_s9(con)
                print(f"     removed {log['S9_applied']}")
        if "S4" in slices:
            folds = plan_s4(con)
            log["S4_folds"] = folds
            print(f"[S4] reviewed folds: {len(folds)}")
            for r in folds:
                print(
                    f"     {r['status']}: {r['variant']!r} -> {r['canonical']!r}"
                    f" | tickers {r['variant_ticker']} -> {r['canonical_ticker']}"
                    f" | refs {r['variant_refs']}"
                )
            if args.apply:
                log["S4_applied"] = apply_folds(con, folds, today)
                print(
                    f"     applied: { {k: v for k, v in log['S4_applied'].items() if k != 'dangling'} }"
                )
                dang = log["S4_applied"].get("dangling") or {}
                dang = {k: v for k, v in dang.items() if v}
                print(f"     dangling refs after fold: {dang or 'none'}")
                if any("hyper_edges.label" in v for v in dang.values()):
                    print(
                        "     ! derived hyperedge labels keep the old name — rebuild them:"
                        " python3 helpers/graph/derive_hyperedges.py --apply"
                    )

        if "S1" in slices:
            p1 = plan_s1(con, masters)
            log["S1_plan"] = p1
            print(
                f"[S1] note-backed .BO: move={len(p1['move'])} bse_only={len(p1['bse_only'])} "
                f"review={len(p1['review'])} conflict={len(p1['conflict'])} "
                f"hold={len(p1['hold'])} converge={len(p1['converge'])}"
            )
            for key in ("review", "conflict", "hold", "converge"):
                for rec in p1[key]:
                    print(
                        f"     ? [{key}] {rec['name']}: {rec.get('reason')} "
                        f"(nse: {rec.get('nse_name')}, ratio {rec.get('ratio')},"
                        f" note {rec['note_ticker']} -> {rec.get('new', rec.get('target'))})"
                    )
            old = [r["old"] for r in p1["move"]]
            new = [r["new"] for r in p1["move"]]
            log["S1_price_census_before"] = _price_census(old)
            log["S1_price_census_new"] = _price_census(new)
            print(
                f"     price sidecar — old .BO with rows: {log['S1_price_census_before']}; "
                f"new .NS already with rows: {log['S1_price_census_new']}"
            )
            if args.apply and (p1["move"] or p1["converge"]):
                done = apply_s1(con, p1, today)
                log["S1_applied"] = done
                print(f"     applied {len(done)} note/entity tickers")

        if "S3" in slices:
            p3 = plan_s3(con, masters)
            log["S3_plan"] = p3
            print(
                f"[S3] ticker='': to_null={len(p3['to_null'])} fill={len(p3['fill'])} "
                f"unlisted={len(p3['unlisted'])} unverified={len(p3['unverified'])} "
                f"dup={len(p3['dup'])}"
            )
            for key in ("fill", "unlisted", "unverified", "dup"):
                for rec in p3[key]:
                    print(f"     - [{key}] {rec}")
            if args.apply:
                filled = apply_fills(con, p3["fill"], today)
                con.execute(
                    "update entities set ticker = null, last_updated = now() where ticker = ''"
                )
                con.commit()
                left = con.execute("select count(*) from entities where ticker = ''").fetchone()[0]
                log["S3_applied"] = {
                    "nulled": len(p3["to_null"]),
                    "filled": len(filled),
                    "left": left,
                }
                print(f"     applied: nulled={len(p3['to_null'])} filled={len(filled)} left={left}")

        if "S5" in slices:
            p5 = plan_s5(con, masters)
            log["S5_plan"] = p5
            print(
                f"[S5] NSE rows unlinked: fill={len(p5['fill'])} repoint={len(p5['repoint'])} "
                f"hold={len(p5['hold'])} near={len(p5['near'])} seed={len(p5['seed'])} "
                f"delete={len(p5['delete'])}"
            )
            for key in ("fill", "repoint", "hold", "near", "delete", "seed"):
                for rec in p5[key]:
                    print(
                        f"     - [{key}] {rec.get('symbol', '')} {rec.get('name', '')}"
                        f" ({rec.get('isin', '')})"
                        + (
                            f" -> entity {rec.get('entity')!r} ticker {rec.get('entity_ticker')}"
                            if rec.get("entity")
                            else ""
                        )
                        + (
                            f" | {rec.get('reason', '')} {rec.get('entities', '')}"
                            if rec.get("reason") or rec.get("entities")
                            else ""
                        )
                    )
            if args.apply:
                log["S5_applied"] = apply_s5(con, p5, today)
                print(f"     applied: {log['S5_applied']}")

        if "S7" in slices:
            p7 = plan_s7(con, masters)
            log["S7_plan"] = p7
            print(
                f"[S7] note-backed untickered: fill={len(p7['fill'])} unlisted={len(p7['unlisted'])} "
                f"unverified={len(p7['unverified'])} dup={len(p7['dup'])}"
            )
            for key in ("fill", "unlisted", "dup"):
                for rec in p7[key]:
                    print(f"     - [{key}] {rec}")
            print(f"     unverified ({len(p7['unverified'])}): {'; '.join(p7['unverified'])}")
            if args.apply and p7["fill"]:
                filled = apply_fills(con, p7["fill"], today)
                log["S7_applied"] = filled
                print(f"     filled {len(filled)}")
    finally:
        con.close()
    if args.report:
        args.report.write_text(json.dumps(log, indent=1, default=str), encoding="utf-8")
        print(f"report -> {args.report}")
    return 0


if __name__ == "__main__":
    main()
