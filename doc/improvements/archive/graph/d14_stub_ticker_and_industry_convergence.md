---
title: "D14 stub convergence — ticker hygiene and an industry→sector path for note-less stubs"
status: deferred
filed: "2026-10-16"
executed: "2026-10-16"
completed_md: "404+613"
area: "helpers/maintenance"
---

# D14 stub convergence — ticker hygiene and an industry→sector path for note-less stubs

## 0. TL;RA

The D14 universe seeder (`helpers/maintenance/exchange_sync.py:669 seed_stubs()`)
mints note-less company stubs (name + ticker only) for every exchange row not
already an entity. Two defects leave those stubs permanently outside every
downstream convergence lane:

1. **Ticker hygiene** — the BSE lane stores the exchange's *numeric scrip code*
   as the ticker (`sym + ".BO"` at `helpers/maintenance/exchange_sync.py:469`;
   `exchange_listings.symbol` is `542772` for 360 ONE WAM, `360ONE` on NSE).
   A scrip code is not a Yahoo symbol, so `enrich_from_yfinance` can never
   resolve it: `yf.Ticker('531120.BO').info` → **13 keys, all `None`**, vs
   **162 keys** for `RELIANCE.NS`. **4,159** company entities carry such
   scrip-code tickers (local part contains no letters).
2. **No convergence path for a note-less stub** — `sector_classification`
   derives from the note's `sector/*` tag (`helpers/core/sync_tags.py:463`), and
   the only other writers are `helpers/graph/derive_indices.py:295` (index
   constituents, fill-empty-only) and `helpers/maintenance/move_sector.py:196`
   (refuses a missing source file). `enrich_from_yfinance.update_note()` only
   updates an *existing* note. `doc/design/data_sources.md:220` claims these
   "converge later from index constituents (`derive_indices.py`) and the
   yfinance label lane" — for a note-less stub neither lane can fire.

Observed impact: the S3 sector cut reported **21 unclassified targets**, every one
of them a D14 stub (`created_at = 2026-09-15`, `file_path IS NULL`, numeric `.BO`
ticker, 0 rows in `company_metrics`, 0 hits in
`sources.duckdb::index_constituents` — 6,661 rows). Store-wide, **23,041 of
24,927** entities carry no `sector_classification` (1,886 classified before this
session's out-of-band write).

## 1. The missing ingredient already exists

`exchange_listings` (47,525 rows) carries an `industry` column in exactly the
NSE vocabulary `INDUSTRY_TO_SECTOR` was built against
(`helpers/graph/derive_indices.py:55`). BSE equity rows: **7,019**, of which
**1,579** map today:

| label | rows | → sector |
|---|---|---|
| Capital Goods | 323 | Engineering_Capital_Goods |
| Fast Moving Consumer Goods | 153 | FMCG |
| Financial Services | 152 | Financial_Services |
| Healthcare | 136 | Healthcare |
| Consumer Services | 136 | Consumer |
| Consumer Durables | 117 | Consumer |
| Information Technology | 104 | Technology |
| Chemicals | 83 | Chemicals |
| Construction | 71 | Infrastructure |
| Textiles | 70 | Textiles |
| Automobile and Auto Components | 68 | Automotive |
| Realty | 41 | Real_Estate |
| Power | 25 | Energy |
| Metals & Mining | 24 | Metals |
| Construction Materials | 18 | Building_Materials |
| Oil Gas & Consumable Fuels | 17 | Energy |
| Telecommunication | 17 | Telecommunications |
| Forest Materials | 11 | Packaging |
| Media Entertainment & Publication | 8 | Media_Entertainment |
| Diversified | 5 | Diversified |

So a convergence path is available without any new fetch — the defect is that
`converge_industry` reads only `index_constituents`, never the exchange table.

## 2. Fix — slices

- **S1 ticker hygiene.** Resolve scrip code → Yahoo symbol with the existing
  `helpers/core/get_tickers.py:58 search_ticker()` plus the identity guard
  (`enrich_from_yfinance.identity_ok`, industry_coding_completion S2), and write
  `entities.ticker`. Keep a machine report in the `## ticker_issues` shape
  `helpers/maintenance/enrich_relations.py` already uses. 4,159 candidates.
- **S2 exchange-industry convergence.** Extend `derive_indices.converge_industry`
  (`helpers/graph/derive_indices.py:269`) with the sidecar's exchange `industry`
  as a second label source, fill-empty-only (`WHERE … IS NULL OR … = ''`, never
  clobber an authored sector). Reuses `INDUSTRY_TO_SECTOR` unchanged.
- **S3 label hygiene.** Three unmapped labels are HTML-entity mangled in the
  sidecar — `Media, Entertainment &amp; Publicati` (28), `Metals &amp; Mining`
  (14), `Oil, Gas &amp; Consumable Fuels` (10) — unescape (`&amp;` → `&`) before
  the map lookup. Add `Services` (150) and `Utilities` (16), or park them in
  `index_worklist.json` for curation rather than dropping silently.
- **S4 backfill + report.** Run S1–S3 over the stub population and publish how
  many stubs converge. 5,212 BSE equity rows carry `industry = NULL` and stay in
  the worklist by construction.

## 3. Non-goals

- No note authoring for the stub population — the vault stays the curated layer;
  stubs receive a machine-derived `sector_classification` only, and
  `file_path` stays `NULL`.
- No write to entities that already hold a value (fill-empty-only).
- No change to `s3_assign_primary_sector` / `assign-primary-sector` semantics.

## 4. Acceptance criteria

- `assign-primary-sector` over the S3 targets reports **0 unclassified**.
- `make maint-full` stays green through `sync-sector-links --check` (step 13) and
  `sector-hierarchy --check` (step 14).
- Static checks green (`ruff`, `md-lint`, `--dirty`).
- **Eval gate** (house rule, `doc/improvements/proposals/README.md`): this change
  alters query-visible sector rosters, so it MUST run
  `helpers/misc/ontology_eval_gate.py` over the frozen question set between
  dry-run and the canonical apply.

## 5. Residual from this session

The 21 targets were classified **out-of-band** rather than by a sanctioned
writer, because none exists for a note-less stub: `/mnt/data/tmp/apply21.py`
issues the same guarded UPDATE as `derive_indices.converge_industry`
(`WHERE name = ? AND (sector_classification IS NULL OR sector_classification = '')`).
Result: classified 1,886 → 1,907; S3 cut **118/118, 0 unclassified, 26 sectors**
(was 97/118, 21 unclassified); DuckDB cache rebuilt + `stamp-centrality` re-run
to answer the generation bump.

Assignments (from `get_tickers.search_ticker()` Yahoo `sector`/`industry`, grounded
on already-classified peers):

| company | Yahoo industry | sector |
|---|---|---|
| Patel Engineering | Engineering & Construction | Infrastructure |
| BF Utilities | Infrastructure Operations | Infrastructure |
| Vadilal Industries | Packaged Foods | FMCG |
| Kriti Nutrients | Packaged Foods | FMCG |
| Uniparts India | Farm & Heavy Construction Machinery | Engineering_Capital_Goods |
| Indef Manufacturing | Farm & Heavy Construction Machinery | Engineering_Capital_Goods |
| Bosch Home Comfort India | Furnishings, Fixtures & Appliances | Consumer |
| Krystal Integrated Services | Specialty Business Services | Consumer |
| KSR Footwear | Footwear & Accessories | Consumer |
| Bhartiya International | Footwear & Accessories | Consumer |
| Jay Ushin | Auto Parts | Automotive |
| Shreyans Industries | Paper & Paper Products | Packaging |
| Bedmutha Industries | Steel | Metals |
| Uniphos Enterprises | Chemicals | Chemicals |
| Procter & Gamble Health | Drug Mfrs — Specialty & Generic | Pharma |
| Sai Parenterals | Drug Manufacturers — General | Pharma |
| Senores Pharmaceuticals | Drug Manufacturers — General | Pharma |
| Dhunseri Investments | Capital Markets | Capital_Markets |
| Pilani Investment and Inds | Asset Management | Financial_Services |
| Landmark Global Learning | Consulting Services | Education_Training |
| Landsmill Green | Conglomerates | Diversified |

`entities.ticker` was deliberately **not** repaired in-session, so these 21 remain
unresolvable by `enrich_from_yfinance` until S1 lands.

## 6. Log

| date | event |
|---|---|
| 2026-10-16 | filed; 21 D14 stubs classified out-of-band; S3 cut 118/118 |
| 2026-10-16 | **S1 executed** (`helpers/maintenance/ticker_hygiene.py`, 22 tests): 4,159 scrip tickers → **3,678 verified Yahoo symbols (88.4%)** — 1,110 `.NS` / 2,568 `.BO`; guarded `UPDATE … WHERE name AND old-ticker`, `skipped_moved=0`. Guard hardening in `enrich_from_yfinance._name_tokens` (accent NFKD fold + plural fold, both sides) recovered +45 false refusals (Sai Parenterals, Shangar Décor, Venky's…). Tier-2 BSE PeerSmartSearch fallback built but **403-blocked from this network** (same as the exchange_sync BSE lane) — 481 scrips remain: renames needing an entity-rename pass + search-absent names, all in `outputs/ticker_hygiene_report.md`. dup/person-census 0 after apply. Chain wiring landed: `--fetch-only` in phase A, `--apply-only` in phase B before `enrich_from_yfinance`. |
| 2026-12-08 | follow-up filed (§7): the D19 re-mint guard compares exact tickers, so a listing name that is a *rename* of a note-backed company can still mint a stub when the canonical holds an exchange-suffixed ticker |
| 2026-12-08 | §7 **implemented**: `listed_carrier` (ISIN-first + ticker-base) in the exchange guard; RPT ladder consults the fold ledger by display form (`related_party_sync.py:768`); PCBL variants registered in `_name_fold_ledger.jsonl` + `entity_identifiers` aliases. Measured mint path was the name-only RPT INSERT (`related_party_sync.py:1144`), not `seed_stubs` — both holes closed; residual = name-only mints still need the periodic census pass. Shipped as #613 |

## 7. Follow-up (filed and implemented 2026-12-08, completed.md #613) — the D19 guard misses name-variant re-mints

Surfaced by the 2026-12-08 sector-label backfill on `invested_in`: two
note-less stubs, `PCBL Chemical` and bare `PCBL` (minted 2026-09-22 from
the listing names), duplicated the note-backed entity
`Phillips Carbon Black` (ticker `PCBL.NS`, ISIN `INE602A01031`). The note
body records the October-2024 legal rename to "PCBL Chemical Limited", so
the listing name was the *current* one and the stub minted on it was a
name-variant duplicate that the D19 guard is supposed to stop.

### Why it happened — two holes, and the guard is the smaller one

**(a) The exact-ticker guard.** `helpers/maintenance/exchange_sync.py:983`
(the filed version) compares the listing's ticker verbatim:

```python
("select 1 from entities where ticker = ? and entity_type = 'company'",)
((tk,),)
```

`tk` for an exchange lane is the bare trading symbol (`PCBL`), while
canonical companies carry exchange-suffixed Yahoo tickers (`PCBL.NS`,
written by S1/ticker_hygiene). `'PCBL' != 'PCBL.NS'`, so the guard passes.

**(b) The actual mint path — the guard was never consulted.** Measured
during implementation: `seed_stubs` always stamps a ticker on the row it
creates, yet `PCBL Chemical` has `ticker IS NULL`. The row was not minted
there. It came from the RPT/VIGIL lane,
`helpers/maintenance/related_party_sync.py:1144`:

```python
"INSERT OR IGNORE INTO entities (name, entity_type, normalized_name, file_path)"

(" VALUES (?, 'company', ?, NULL)",)
```

name-only, no carrier check of any kind, fed by filings whose
`source_ref` is `vigil:rpt:<symbol>`. So hardening the exchange guard
alone would not have stopped this instance — but it is still the correct
guard for its own lane (NSE/BSE parse rows do carry `ticker` and `isin`,
`related_party_sync.py:607`/`:666`), and the *same* 2026-09-22 batch is
the documented `_loose_key` twin factory, so the lane is a live producer
of name-variant mints.

Either way the stub's `normalized_name` (`PCBL_Chemical`) then wins the
shareholding resolver's exact-normalization join
(`helpers/maintenance/shareholding_sync.py:1251`), which is how 11
`invested_in` edges, 26 promoter-coalition memberships and 57 graph edges
hung off the wrong node.

**Why it was not a live re-mint.** The BSE listing row (scrip 506590)
already existed in `exchange_listings`, so it never appears in the
refresh's `all_new` set and nothing re-seeded it after 2026-09-22. The
exposure is a listing that disappears and returns (delist → relist, or a
segment reassignment that re-reports it as new).

### What landed (2026-12-08)

1. **Exchange guard, hardened.** `helpers/maintenance/exchange_sync.py:964
   listed_carrier(cur: Any, ticker: str, isin: str = "") -> str | None` —
   ISIN first (`entity_identifiers`, `identifier_type='isin'`, decisive
   *when present*: 12,911 of 44,471 live equity rows), then the ticker
   **base** (`base, _, suffix = tk.partition('.')`, matched against
   `entities.ticker` with `LIKE base || '.%'` — `_escape_like` at
   `:959` keeps `%`/`_` literal). Guard site `:1032`:
   `if tk and listed_carrier(cur, tk, r.get("isin") or ""): continue`.
   Tests in `tests/test_exchange_sync.py` (34 pass, 4 new): base match,
   ISIN wins, missing identifier table still mints, metachars literal.
2. **RPT ladder, hardened.** `helpers/maintenance/related_party_sync.py:768`
   — after `display = _safe_display(raw)`, the ladder consults
   `fold.get(name_key(FOOTNOTE_RE.sub("", display)))` and honours the hit
   only when the canonical exists in this registry. The ledger records the
   display form ("PCBL Chemical"), while a filing's full legal form
   ("PCBL Chemical Limited") keeps the tail in its census key, so without
   this the ladder re-minted the very stub the fold had deleted. Tests:
   `TestResolvePartyFoldDisplayForm` in `tests/test_related_party_sync.py`
   (86 pass, 2 new).
3. **Durable fold record** (no new machinery — both are existing
   repo-tracked surfaces): `_append_ledger` wrote
   `{"PCBL Chemical" → "Phillips Carbon Black"}` and `{"PCBL" → …}` into
   `findata/Misc/_name_fold_ledger.jsonl` (202 rows), and two alias rows
   went into `entity_identifiers` (`identifier_type='alias'`,
   `namespace='rpt_variant'`, `source_ref='fold:pcbl_chemical:2026-12-08'`)
   so the note/classify lane's `get_alias_map` sees them too — it reads
   identifiers, not the ledger.

Verified against the live store: `PCBL Chemical`, `PCBL Chemical Limited`,
`PCBL Chemical Ltd` and bare `PCBL` all resolve to `Phillips Carbon Black`
with 0 mints; `entities` holds at 34,618.

### Residual — what the fix does not promise

- **Name-only mints remain undetectable at the sink.** Nothing in the RPT
  lane compares a disclosed name to a fold or an ISIN, and filings carry
  no ISIN. The ledger is the lever only *after* a variant is known: a new
  rename→mint of the same class still needs a human/periodic census pass
  (the D14 stub audit is that pass) to register the variant. Treat the
  ledger row as the fix for a *known* alias, not a re-mint *preventer*.
- **The shareholding name ladder stays as-is** (non-goal): it already
  bridges through tickers, and with the stub gone resolves 506590 onto the
  canonical.
- **`n_members` restamp untouched.** The fold of the coalition edge left
  `hyper_edge 157540` storing 5 where 4 incidences exist; DuckDB refuses
  `UPDATE` on hyper_edges rows that hyper_incidences reference
  (`helpers/graph/sector_membership.py:86`), so the stale count rides the
  next derive convergence, alongside 7 pre-existing same-class drifts
  (country 850, index 1897/1939/1941/34351, group 13368, sector 7).

Evidence for the fold itself (moved/dropped counts, integrity result):
`doc/improvements/archive/graph/graph_lane_unlocks.md` §5, 2026-12-08
sweep block.
