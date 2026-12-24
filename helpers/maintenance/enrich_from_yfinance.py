#!/usr/bin/env python3
"""enrich_from_yfinance.py — refresh company financials + industry edges from yfinance.

Fetches structured data from Yahoo Finance for all companies with exchange tickers
and writes:
  - company_metrics: clean financial snapshot (margins, P/E, market cap, etc.)
  - graph_edges: competes_with edges from shared yfinance industry classification
  - company notes: structural profile section (industry, employees, holdings) +
    frontmatter `industry` field

Standalone tool — run via `make metrics-rebuild`. Not part of maint / maint-full.

Usage:
    python3 helpers/maintenance/enrich_from_yfinance.py [OPTIONS]

Options:
    --apply            Fetch AND write to DB + notes (default: dry-run report;
                       formerly the flag polarity was inverted via --dry-run —
                       guard unification, shared_routines_cli_guards W2)
    --workers N        ThreadPool parallelism (default: 2)
    --company NAME     Enrich only one company (by name or ticker)
    --max-age-days N   Skip companies refreshed within N days (default: 0 = all)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, UTC
from pathlib import Path

import requests
import yfinance as yf

logging.getLogger("yfinance").setLevel(logging.CRITICAL)

# --- project bootstrap -------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db import connect  # noqa: E402

# --- constants ---------------------------------------------------------------
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
log = logging.getLogger("enrich")

DB_PATH = PROJECT_ROOT / "memory" / "research.db"
COMPANIES_DIR = PROJECT_ROOT / "findata" / "Companies"
FETCH_SCRATCH = (
    Path(os.environ.get("TMPDIR", "/mnt/data/tmp/opencode")) / "findata-graph" / "yf_fetch_scratch"
)

SOURCE_REF = "yfinance"
SOURCE_REF_PREFIX = "yfinance"

# Sentinel markers for the note body section (mirrors derive_insights.py pattern)
_PROFILE_BEGIN = "<!-- BEGIN auto company profile (enrich_from_yfinance.py) -->"
_PROFILE_END = "<!-- END auto company profile -->"
_PROFILE_HEADING = "## Company Profile (yfinance)"
_PROFILE_PATTERN = re.compile(
    re.escape(_PROFILE_BEGIN) + r".*?" + re.escape(_PROFILE_END) + r"\n?",
    re.DOTALL,
)

# Any `<!-- BEGIN auto ... --><!-- END auto ... -->` region. Used to keep the
# profile insertion point from landing inside a sibling auto-block (e.g. the
# derive_insights key-figures region) — the root cause of the historical
# profile-block-stripping collision, where a profile lodged between the KF
# BEGIN/END markers got destroyed on the next `derive_insights --apply`.
# Marker pairs are matched with a STACK walk, not a non-greedy regex: the
# regions nest (a chatter region can enclose the key-figures region), and a
# non-greedy `BEGIN.*?END` pairs the outer BEGIN with the FIRST inner END,
# misplacing the region boundary (2026-08-19: 10 of 58 restored profiles
# landed inside the true chatter region this way).
_AUTO_MARKER = re.compile(r"<!--\s*(BEGIN|END)\s+auto\b.*?-->", re.DOTALL)
_INDUSTRY_RE = re.compile(r"^industry:\s*(.*)$")


def _auto_region_spans(text: str) -> list[tuple[int, int]]:
    """Maximal (start, end) spans of top-level auto-block regions."""
    spans: list[tuple[int, int]] = []
    stack: list[int] = []
    for m in _AUTO_MARKER.finditer(text):
        if m.group(1) == "BEGIN":
            stack.append(m.start())
        elif stack:
            start = stack.pop()
            if not stack:  # outermost pair closed
                spans.append((start, m.end()))
        # END without BEGIN: corrupted note — ignore that marker
    return spans


def _outside_auto_region(text: str, pos: int) -> int:
    """If ``pos`` falls inside an auto-block region, return that region's start.

    Ensures the profile is placed before a sibling auto-block's BEGIN marker
    rather than nested inside it.
    """
    for start, end in _auto_region_spans(text):
        if start <= pos < end:
            return start
    return pos


# yfinance fields that go to company_metrics (volatile, DB-only)
_METRIC_FIELDS = {
    "market_capitalization": "marketCap",
    "total_revenue": "totalRevenue",
    "gross_margin": "grossMargins",
    "operating_margin": "operatingMargins",
    "net_profit_margin": "profitMargins",
    "debt_to_equity": "debtToEquity",
    "pe_ratio": "trailingPE",
    "price_to_book": "priceToBook",
    "beta": "beta",
    "revenue_growth_yoy": "revenueGrowth",
    "earnings_growth_yoy": "earningsGrowth",
    "held_percent_insiders": "heldPercentInsiders",
    "held_percent_institutions": "heldPercentInstitutions",
}

# Maps our metric_label → (unit, period) for company_metrics rows
_METRIC_META = {
    "market_capitalization": ("crore_inr", "latest"),
    "total_revenue": ("crore_inr", "TTM"),
    "gross_margin": ("percent", "TTM"),
    "operating_margin": ("percent", "TTM"),
    "net_profit_margin": ("percent", "TTM"),
    "debt_to_equity": ("ratio", "TTM"),
    "pe_ratio": ("ratio", "latest"),
    "price_to_book": ("ratio", "latest"),
    "beta": ("dimensionless", "latest"),
    "revenue_growth_yoy": ("percent", "TTM"),
    "earnings_growth_yoy": ("percent", "TTM"),
    "held_percent_insiders": ("percent", "latest"),
    "held_percent_institutions": ("percent", "latest"),
}

_INSERT_METRIC_SQL = """
INSERT INTO company_metrics
    (entity, metric_label, value_raw, value_num, unit, period,
     as_of_edition, source_quote, source_ref, properties)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# --- fetching ----------------------------------------------------------------


def _format_value(raw: float, metric_label: str) -> str:
    """Format a numeric value for the value_raw column (human-readable)."""
    unit = _METRIC_META.get(metric_label, ("", ""))[0]
    if unit == "percent":
        return f"{raw * 100:.1f}%" if raw < 1 else f"{raw:.1f}%"
    if unit == "crore_inr":
        return f"₹{raw / 1e7:,.0f} Cr"  # yfinance returns INR, convert to crore
    if unit == "ratio":
        return f"{raw:.1f}"
    return f"{raw:.2f}"


def _convert_value(raw: float, metric_label: str) -> float:
    """Convert yfinance values to our standard units."""
    unit = _METRIC_META.get(metric_label, ("", ""))[0]
    if unit == "percent" and raw < 1:
        return raw * 100  # 0.338 → 33.8
    if unit == "crore_inr":
        return raw / 1e7  # ₹ → ₹ crore
    return raw


class _TimeoutSession(requests.Session):
    """Session that bounds every request: (connect, read) seconds.

    yfinance 1.7 exposes no timeout parameter (Ticker(ticker, session=...)
    and get_info() take none) — the 2026-11-03 --refresh-cache hang was
    workers sitting forever on stalled Yahoo responses. Routing fetches
    through this session turns a hang into a failure fetch_company
    already retries, in bounded time.
    """

    _TIMEOUT = (5, 30)

    def send(self, *args, **kwargs):  # type: ignore[override]
        kwargs.setdefault("timeout", self._TIMEOUT)
        return super().send(*args, **kwargs)


_YF_SESSION: requests.Session | None = None


def _get_yf_session() -> requests.Session:
    global _YF_SESSION
    if _YF_SESSION is None:
        _YF_SESSION = _TimeoutSession()
    return _YF_SESSION


def fetch_company(ticker: str, retries: int = 1) -> dict | None:
    """Fetch yfinance .info for a single ticker. Returns dict or None on failure.

    Retries once after a short delay to handle transient rate-limiting.
    Every request is bounded by _TimeoutSession (connect 5s / read 30s).
    """
    for attempt in range(1 + retries):
        try:
            info = yf.Ticker(ticker, session=_get_yf_session()).get_info()
            # Some tickers only populate shortName (e.g. HYUNDAI.NS); accept
            # either as proof the instrument exists and has data.
            if not info or not (info.get("longName") or info.get("shortName")):
                return None
            return info
        except Exception:
            if attempt < retries:
                time.sleep(0.5)
                continue
            return None
    return None


def load_canned_info(path: str | Path) -> dict[str, dict]:
    """Load a canned ticker -> ``.info`` table (JSON) for offline fetches."""
    return json.loads(Path(path).read_text())


def make_canned_fetch(table: dict[str, dict]):
    """``fetch_fn`` stand-in: canned ``.info`` per ticker, ``None`` on a miss.

    Offline transport for the perf leg (engineering_hunt_2026_12_09 S4b):
    the leg times parse + report without Yahoo. A miss returns ``None``
    like a failed live fetch, so the BLOCKED(network) skip still declares
    when a canned run selects no fixture rows — the fixture is part of
    the leg's contract, pinned by its entry in run_perf_benchmarks.py.
    """

    def _fetch(ticker: str) -> dict | None:
        info = table.get(ticker)
        return dict(info) if info else None

    return _fetch


# --- identity guard (industry_coding_completion S2, 2026-09-19) --------------
#
# Wrong-entity ticker matches poison three write surfaces at once: metrics
# rows, the ``industry:`` frontmatter field, and the note profile block.
# Case proven 2026-09-19: Felix Industries (water/waste-water recycling,
# Ahmedabad) carries ``industry: Gold`` because yfinance resolved FELIX.NS to
# Felix Gold Limited (Alaska mineral explorer, HQ Brisbane). The guard is a
# corporate-suffix-stripped token subset test in either direction; legitimate
# renames (e.g. Shriram Pistons -> SPR Auto Technologies) ride the tracked
# alias map below instead of loosening the rule.

_CORP_SUFFIXES = {
    "ltd",
    "limited",
    "inc",
    "corp",
    "corporation",
    "plc",
    "co",
    "company",
    "llp",
    "pvt",
    "of",
    "the",
    "and",
}
ALIASES_PATH = Path(__file__).resolve().parent / "yf_name_aliases.json"


def _name_tokens(name: str) -> set[str]:
    """Significant name tokens: lowercase, accents folded, corporate/filler
    suffixes stripped, light plural folding (``textiles`` -> ``textile``).

    Accents and plurals are folded because live Yahoo longNames differ from
    note names exactly there (``Shangar Décor`` vs ``Shangar Decor``,
    ``Lambodhara Textiles`` vs ``Lambodhara Textile``, ``Sai Parenteral's``
    vs ``Sai Parenterals``) — the old exact-token rule produced identity-guard
    false negatives on real scrips (S1 hygiene pass, 2026-10-16). The fold is
    applied on BOTH sides of the subset test, so it only widens matching
    symmetrically; different words still never match.
    """
    low = name.lower().replace("&", " and ")
    low = "".join(ch for ch in unicodedata.normalize("NFKD", low) if not unicodedata.combining(ch))
    return {
        _fold_plural(tok)
        for tok in re.split(r"[^a-z0-9]+", low)
        if len(tok) > 1 and tok not in _CORP_SUFFIXES
    }


def _fold_plural(tok: str) -> str:
    """Light plural fold — consistent across both sides, so ``textiles`` and
    ``textile`` meet at ``textile`` while distinct stems stay distinct."""
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def fetch_todo(
    todo: list[tuple[str, str, str | None]],
    *,
    workers: int,
    aliases: dict[str, list[str]],
    fetch_fn=fetch_company,
    progress_every: int = 250,
    progress_seconds: float = 30.0,
    stalled_after: float = 60.0,
) -> tuple[
    list[tuple[str, str, str | None, dict]],
    list[tuple[str, str, str | None]],
    list[tuple[str, str, str]],
]:
    """Fetch .info for every (name, ticker, file_path) todo triple.

    Returns (results, failures, mismatches): results carry the info dict,
    failures are (name, ticker, file_path) with no resolvable info, and
    mismatches are (name, ticker, yf_name) identity-guard rejections.

    Progress reporting (2026-11-03, ported from enrich_relations.fetch_all):
    the old as_completed loop printed only on successful multiples of 100 —
    an all-failing lane (four orphaned copies tripping Yahoo 429s) stayed
    silent for 46 minutes before dumping "0/6081". fetch_todo reports every
    progress_every completions or progress_seconds, whichever first:
    count/total, rate, ETA, running failure count, and the in-flight tickers
    with per-ticker elapsed seconds — anything over stalled_after is flagged
    STALLED, the kill/no-kill signal.
    """
    results: list[tuple[str, str, str | None, dict]] = []
    failures: list[tuple[str, str, str | None]] = []
    mismatches: list[tuple[str, str, str]] = []
    total = len(todo)
    if total == 0:
        return results, failures, mismatches

    def _fetch_task(item: tuple[str, str, str | None]):
        name, ticker, file_path = item
        info = fetch_fn(ticker)
        return name, ticker, file_path, info

    started = time.monotonic()
    last_report = started
    last_count = 0
    in_flight: dict[object, tuple[str, float]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures: dict[Future, tuple[str, str, str | None]] = {}
        for item in todo:
            fut = pool.submit(_fetch_task, item)
            futures[fut] = item
            in_flight[fut] = (item[1], time.monotonic())
        done_count = 0
        pending = set(futures)
        while pending:
            done_now, pending = wait(pending, timeout=progress_seconds, return_when=FIRST_COMPLETED)
            now = time.monotonic()
            for fut in done_now:
                in_flight.pop(fut, None)
                done_count += 1
                name, ticker, file_path = futures[fut]
                try:
                    _, _, _, info = fut.result()
                except Exception:  # defensive: fetch_fn contract says None, not raise
                    info = None
                if info is None:
                    failures.append((name, ticker, file_path))
                    continue
                if not identity_ok(name, info, aliases):
                    yf_name = info.get("longName") or info.get("shortName") or "?"
                    mismatches.append((name, ticker, yf_name))
                    continue
                results.append((name, ticker, file_path, info))
            due_count = done_count >= last_count + progress_every
            due_time = (now - last_report) >= progress_seconds
            if done_count == total or due_count or due_time:
                elapsed = now - started
                rate = done_count / elapsed if elapsed > 0 else 0.0
                remaining = total - done_count
                eta = remaining / rate if rate > 0 else None
                flight = ", ".join(
                    f"{tk} ({el:.0f}s{' STALLED' if el > stalled_after else ''})"
                    for tk, el in sorted(
                        ((t, now - t0m) for t, t0m in in_flight.values()),
                        key=lambda kv: -kv[1],
                    )[:workers]
                )
                log.info(
                    "fetch progress: %d/%d (%.0f%%) %.1f/s eta %s | failures %d | in-flight: %s",
                    done_count,
                    total,
                    100.0 * done_count / total,
                    rate,
                    f"{eta / 60:.0f}min" if eta is not None else "?",
                    len(failures),
                    flight or "-",
                )
                last_report = now
                last_count = done_count
    return results, failures, mismatches


def load_aliases(path: Path | None = None) -> dict[str, list[str]]:
    """Operator-curated entity renames: note name -> accepted yfinance names.

    Schema: ``{"Entity Name": ["New Exchange Name", ...]}`` in
    ``helpers/maintenance/yf_name_aliases.json``. Missing file = no aliases.
    """
    p = path or ALIASES_PATH
    try:
        data = jsonio.loads(p.read_text(encoding="utf-8"))
    except OSError, jsonio.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def identity_ok(
    name: str,
    info: dict,
    aliases: dict[str, list[str]] | None = None,
    *,
    min_subset_tokens: int = 1,
) -> bool:
    """True when the fetched yfinance info plausibly describes THIS company.

    Either name's significant tokens must be a subset of the other's (short
    exchange spellings like ``HDFC Bank`` pass against long note names), or an
    alias from the curated map must cover the exchange name. Empty names on
    either side refuse the write — there is nothing to anchor identity on.

    ``min_subset_tokens`` tightens the ``ours <= theirs`` direction for
    one-word note names (thin_tail S1c): ``Take`` subset-matches
    ``Take-Two Interactive Software`` and ``GEE`` matches ``Geely`` — a
    single significant token is too weak an anchor to write a ticker on.
    Exact token-set equality always passes (``PepsiCo`` vs
    ``PepsiCo, Inc.``); the ``theirs <= ours`` direction (exchange name
    shorter than ours) is the safe direction and stays ungated.
    """
    return identity_margin(name, info, aliases, min_subset_tokens=min_subset_tokens) != "none"


def identity_margin(
    name: str,
    info: dict,
    aliases: dict[str, list[str]] | None = None,
    *,
    min_subset_tokens: int = 1,
) -> str:
    """WHICH identity_ok rule fired — the strength of the identity evidence.

    ``exact``          same significant token set
    ``theirs_subset``  exchange name is a subset of ours (safe direction)
    ``ours_subset``    OUR name is a strict subset of the exchange name —
                       the weak direction: ``Global Education`` sits inside
                       ``Virtual Global Education Limited`` (thin_tail D2
                       near-miss) exactly as ``Thai Union`` sits inside
                       ``Thai Union Group``; no token rule tells them apart
    ``alias``          a curated alias covers the exchange name
    ``none``           identity_ok is False

    ``ours_subset`` is what callers use to route a match to review instead
    of writing it (ticker_hygiene ``foreign_review``).
    """
    if aliases is None:
        aliases = load_aliases()
    yf_name = info.get("longName") or info.get("shortName") or ""
    ours, theirs = _name_tokens(name), _name_tokens(yf_name)
    if not ours or not theirs:
        return "none"
    if ours == theirs:
        return "exact"
    if ours <= theirs and len(ours) >= min_subset_tokens:
        return "ours_subset"
    if theirs <= ours:
        return "theirs_subset"
    if any(
        (theirs <= _name_tokens(accepted)) or (_name_tokens(accepted) <= theirs)
        for accepted in aliases.get(name, [])
    ):
        return "alias"
    return "none"


def extract_metrics(name: str, info: dict) -> list[dict]:
    """Extract company_metrics rows from yfinance .info."""
    metrics = []
    now = datetime.now(UTC).isoformat(timespec="seconds")
    props = json.dumps({"fetched_at": now, "source": "yfinance"}, sort_keys=True)

    # Some companies (e.g. Infosys) report financials in USD even on .NS.
    # marketCap is always in local currency (INR); revenue/ebitda may be in
    # financialCurrency. Convert to INR for consistency.
    fin_currency = info.get("financialCurrency", "INR")
    usd_to_inr = 83.0  # approximate; good enough for cross-company comparison

    for metric_label, yf_field in _METRIC_FIELDS.items():
        raw = info.get(yf_field)
        if raw is None:
            continue
        try:
            raw_float = float(raw)
        except ValueError, TypeError:
            continue
        # Convert USD revenue to INR for consistency
        if metric_label in ("total_revenue",) and fin_currency == "USD":
            raw_float *= usd_to_inr
        unit, period = _METRIC_META[metric_label]
        value_num = _convert_value(raw_float, metric_label)
        value_raw = _format_value(raw_float, metric_label)
        metrics.append(
            {
                "entity": name,
                "metric_label": metric_label,
                "value_raw": value_raw,
                "value_num": value_num,
                "unit": unit,
                "period": period,
                "as_of_edition": None,
                "source_quote": None,
                "source_ref": SOURCE_REF,
                "properties": props,
            }
        )
    return metrics


def extract_profile(name: str, info: dict) -> dict | None:
    """Extract structural profile data for the note body section."""
    industry = info.get("industry")
    if not industry:
        return None
    summary = info.get("longBusinessSummary", "")
    if len(summary) > 300:
        summary = summary[:297] + "…"
    return {
        "industry": industry,
        "employees": info.get("fullTimeEmployees"),
        "promoter_holding": info.get("heldPercentInsiders"),
        "institutional_holding": info.get("heldPercentInstitutions"),
        "business_summary": summary,
    }


def render_profile_block(profile: dict) -> str:
    """Render the sentinel-wrapped note body section."""
    lines = [_PROFILE_BEGIN, "", _PROFILE_HEADING, ""]

    industry = profile.get("industry")
    if industry:
        lines.append(f"- **Industry**: {industry}")

    employees = profile.get("employees")
    if employees is not None:
        lines.append(f"- **Employees**: {int(employees):,}")

    promoter = profile.get("promoter_holding")
    if promoter is not None:
        lines.append(f"- **Promoter Holding**: {promoter * 100:.1f}%")

    institutional = profile.get("institutional_holding")
    if institutional is not None:
        lines.append(f"- **Institutional Holding**: {institutional * 100:.1f}%")

    summary = profile.get("business_summary")
    if summary:
        lines.append(f"- **Business Summary**: {summary}")

    today = datetime.now().strftime("%Y-%m-%d")
    lines.append("")
    lines.append(f"_Source: yfinance | Refreshed: {today}_")
    lines.extend([_PROFILE_END, ""])
    return "\n".join(lines)


# --- note updates ------------------------------------------------------------


def _update_frontmatter(text: str, industry: str) -> str:
    """Add or update the `industry:` field in YAML frontmatter."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text

    # Find end of frontmatter
    fm_end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            fm_end = i
            break
    if fm_end is None:
        return text

    # Check if industry already exists
    industry_re = _INDUSTRY_RE
    for i in range(1, fm_end):
        m = industry_re.match(lines[i])
        if m:
            # Update existing
            lines[i] = f"industry: {industry}"
            return "\n".join(lines)

    # Insert industry after the `sector:` line if present, else after ticker
    insert_at = 1  # fallback: right after opening ---
    for i in range(1, fm_end):
        if lines[i].startswith("sector:"):
            insert_at = i + 1
            break
        if lines[i].startswith("ticker:"):
            insert_at = i + 1

    lines.insert(insert_at, f"industry: {industry}")
    return "\n".join(lines)


def _insert_profile_section(text: str, block: str) -> str:
    """Replace or insert the sentinel-wrapped profile block."""
    if _PROFILE_PATTERN.search(text):
        return _PROFILE_PATTERN.sub(block, text)

    # Find insertion point: after Company Overview / first ## heading
    for heading_re in (r"^## Company Overview", r"^## Overview", r"^## "):
        m = re.search(heading_re, text, re.MULTILINE)
        if m:
            nxt = re.search(r"^## ", text[m.end() :], re.MULTILINE)
            pos = m.end() + (nxt.start() if nxt else 0)
            # Don't insert inside a sibling auto-block region (e.g. the
            # derive_insights key-figures block): place before its BEGIN marker.
            pos = _outside_auto_region(text, pos)
            return text[:pos] + "\n" + block + text[pos:]

    return text + "\n" + block


def update_note(file_path: Path, industry: str | None, profile: dict | None) -> bool:
    """Update a company note with industry frontmatter + profile section.

    Returns True if the file was modified.
    """
    if not file_path.exists():
        return False

    text = file_path.read_text(encoding="utf-8")
    original = text

    if industry:
        text = _update_frontmatter(text, industry)

    if profile:
        block = render_profile_block(profile)
        text = _insert_profile_section(text, block)

    if text != original:
        file_path.write_text(text, encoding="utf-8")
        return True
    return False


# --- DB writes ---------------------------------------------------------------


def write_metrics(conn: sqlite3.Connection, metrics: list[dict]) -> int:
    """Delete old yfinance metrics for affected entities, then insert new ones."""
    if not metrics:
        return 0

    entities = list({m["entity"] for m in metrics})
    placeholders = ",".join("?" * len(entities))
    conn.execute(
        f"DELETE FROM company_metrics WHERE source_ref = ? AND entity IN ({placeholders})",  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
        [SOURCE_REF] + entities,
    )

    inserted = 0
    for m in metrics:
        cur = conn.execute(
            _INSERT_METRIC_SQL,
            (
                m["entity"],
                m["metric_label"],
                m["value_raw"],
                m["value_num"],
                m["unit"],
                m["period"],
                m["as_of_edition"],
                m["source_quote"],
                m["source_ref"],
                m["properties"],
            ),
        )
        inserted += cur.rowcount
    return inserted


# NOTE (E2, 2026-08-24): the v1 write_competitor_edges() clique path was
# RETIRED — it never effectively applied (zero 'yfinance:*' rows in the DB;
# see proposal relation_enrichment_sources.md §1) and is superseded by the
# bounded-KNN topology in helpers/maintenance/enrich_relations.py. This
# script is now metrics/notes-only.


# --- skip logic --------------------------------------------------------------


def get_stale_companies(
    conn: sqlite3.Connection, all_names: list[str], max_age_days: int
) -> set[str]:
    """Return names of companies that have yfinance data newer than max_age_days."""
    if max_age_days <= 0:
        return set()
    cutoff = (datetime.now(UTC) - timedelta(days=max_age_days)).isoformat()
    rows = conn.execute(
        "SELECT DISTINCT entity FROM company_metrics WHERE source_ref = ? AND created_at >= ?",
        (SOURCE_REF, cutoff),
    ).fetchall()
    return {r[0] for r in rows}


def get_enriched_companies(file_paths: list[tuple[str, str | None]]) -> set[str]:
    """Return names of companies whose notes already have ``industry:`` in frontmatter.

    Used to skip fetching when the note is already enriched and the user
    hasn't requested a forced full refresh (``--max-age-days 0``).
    """
    enriched: set[str] = set()
    for name, fp_str in file_paths:
        if not fp_str:
            continue
        fp = PROJECT_ROOT / fp_str
        if not fp.exists():
            continue
        text = fp.read_text()
        # Check frontmatter only (between first pair of ---)
        if text.startswith("---"):
            fm_end = text.find("---", 3)
            if fm_end > 0 and "\nindustry:" in text[:fm_end]:
                enriched.add(name)
    return enriched


# --- report -------------------------------------------------------------------

REPORT_PATH = PROJECT_ROOT / "outputs" / "metrics_report.md"


def write_report(
    results: list[tuple[str, str, str | None, dict]],
    failures: list[tuple[str, str, str | None]],
    metrics_written: int,
    edges_written: int,
    notes_updated: int,
    notes_skipped: int,
    total_time: float,
    dry_run: bool,
) -> None:
    """Write a detailed enrichment report to outputs/metrics_report.md (append)."""
    mode_label = "DRY-RUN" if dry_run else "APPLIED"
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT_PATH, "a", encoding="utf-8") as f:
        f.write(f"# yfinance Enrichment Report — {mode_label}\n\n")
        f.write(f"**Generated:** {ts}  ·  **Duration:** {total_time:.1f}s\n\n")

        # Summary
        f.write("| Metric | Value |\n|---|---|\n")
        f.write(f"| Total companies attempted | {len(results) + len(failures)} |\n")
        f.write(f"| Successfully fetched | {len(results)} |\n")
        f.write(f"| Failed (404 / no data) | {len(failures)} |\n")
        f.write(f"| Skipped (already enriched) | {notes_skipped} |\n")
        if not dry_run:
            f.write(f"| Metrics written to DB | {metrics_written} |\n")
            f.write(f"| competes_with edges added | {edges_written} |\n")
            f.write(f"| Company notes updated | {notes_updated} |\n")
        f.write("\n")

        # Success details — industry distribution
        if results:
            from collections import Counter

            industries = Counter()
            for _, _, _, info in results:
                ind = info.get("industry", "(unknown)")
                industries[ind] += 1

            f.write("## Industries (fetched)\n\n")
            f.write("| Companies | Industry |\n|---|---|\n")
            for ind, cnt in industries.most_common():
                f.write(f"| {cnt} | {ind} |\n")
            f.write("\n")

        # Failures — full list with file paths
        if failures:
            f.write("## Failed Tickers (404 or no data)\n\n")
            f.write("| Name | Ticker | Note path |\n|---|---|---|\n")
            for name, ticker, file_path in sorted(failures):
                fp = file_path or "(no file_path)"
                f.write(f"| {name} | {ticker} | {fp} |\n")
            f.write("\n")

    log.info("report appended to %s", REPORT_PATH.relative_to(PROJECT_ROOT))


# --- main --------------------------------------------------------------------


def _manifest_entities(conn, path: str) -> list[str]:
    """Read a ``--from-manifest`` file: one entity name or note path per line.

    ``#`` comments and blank lines skipped. Lines containing ``/`` are
    repo-relative note paths resolved through ``entities.file_path``;
    anything else is an exact ``entities.name``. Unresolvable lines are
    logged and dropped; the caller's ticker/non-company filters apply on
    top (a manifest name for an untickered entity selects nothing).
    """
    names: list[str] = []
    path_like: list[str] = []
    for ln in (PROJECT_ROOT / path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        (path_like if "/" in ln else names).append(ln)
    for ln in path_like:
        r = conn.execute("SELECT name FROM entities WHERE file_path = ?", (ln,)).fetchone()
        if r is None:
            log.warning("manifest path %r: no entity row — dropped", ln)
            continue
        names.append(r[0])
    return names


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    parser = argparse.ArgumentParser(description="Enrich company data from yfinance.")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write fetched metrics/industries to DB and notes (default: dry-run report)",
    )
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="fetch yfinance .info, stage to scratch JSON (no store writes); pairs with --apply-only",
    )
    parser.add_argument(
        "--apply-only",
        action="store_true",
        help="apply staged yfinance results (no fetch); pairs with --fetch-only",
    )
    parser.add_argument(
        "--workers", type=int, default=2, help="ThreadPool parallelism (default: 8)"
    )
    parser.add_argument(
        "--company",
        type=str,
        default=None,
        help="Enrich only one company (by name or ticker)",
    )
    parser.add_argument(
        "--canned-file",
        type=str,
        default=None,
        metavar="FILE",
        help="Serve fetches from a canned ticker -> .info JSON table instead "
        "of Yahoo (offline perf-leg transport, hunt S4b); a ticker absent "
        "from the table fetches as a failure",
    )
    parser.add_argument(
        "--from-manifest",
        type=str,
        default=None,
        metavar="FILE",
        help="Enrich only the entities listed in FILE (one entities.name or "
        "repo-relative note path per line, '#' comments). Affects ONLY the "
        "selection — skip-logic (--max-age-days) still applies on top; pass "
        "--max-age-days 0 (the default) to force-fetch the manifest.",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=0,
        help="Skip companies refreshed within N days (default: 0 = all)",
    )
    args = parser.parse_args(argv)

    if args.fetch_only and args.apply_only:
        print("[enrich] --fetch-only and --apply-only are mutually exclusive")
        return 2

    FETCH_SCRATCH.mkdir(parents=True, exist_ok=True)

    # DRY-RUN (default) never writes: open read-only so a concurrent holder
    # (another perf run, a live gate) can never block the open with a lock
    # conflict; --apply keeps the writable open it needs.
    conn = connect(DB_PATH, read_only=not args.apply)

    # Load companies with tickers
    if args.from_manifest:
        names = _manifest_entities(conn, args.from_manifest)
        if names:
            placeholders = ",".join("?" for _ in names)
            rows = conn.execute(
                "SELECT name, ticker, file_path FROM entities "  # noqa: S608  # parameterized; interpolated part is a `?`-clause
                "WHERE entity_type = 'company' "
                "AND ticker IS NOT NULL AND ticker != '' "
                f"AND name IN ({placeholders})",
                tuple(names),
            ).fetchall()
            missing = set(names) - {r[0] for r in rows}
            if missing:
                log.warning(
                    "manifest: %d/%d entities not selectable (untickered or non-company): %s",
                    len(missing),
                    len(names),
                    sorted(missing)[:10],
                )
    elif args.company:
        like = f"%{args.company}%"
        rows = conn.execute(
            "SELECT name, ticker, file_path FROM entities "
            "WHERE entity_type = 'company' "
            "AND ticker IS NOT NULL AND ticker != '' "
            "AND (name LIKE ? OR ticker LIKE ?)",
            (like, like),
        ).fetchall()
        # Fallback: strip the exchange suffix (e.g. KSB.NS → KSB) so that a
        # ticker with a different suffix in the DB (KSB.SG) or a bare company
        # name still matches. This mirrors get_tickers.py's resolution, which
        # matches the yfinance longName — not the stored ticker string.
        if not rows:
            base = re.sub(r"\.[A-Za-z]{1,3}$", "", args.company.strip())
            if base != args.company:
                base_like = f"%{base}%"
                rows = conn.execute(
                    "SELECT name, ticker, file_path FROM entities "
                    "WHERE entity_type = 'company' "
                    "AND ticker IS NOT NULL AND ticker != '' "
                    "AND (name LIKE ? OR ticker LIKE ?)",
                    (base_like, base_like),
                ).fetchall()
    else:
        rows = conn.execute(
            "SELECT name, ticker, file_path FROM entities "
            "WHERE entity_type = 'company' "
            "AND ticker IS NOT NULL AND ticker != ''",
        ).fetchall()

    if not rows:
        log.error("no companies with tickers found")
        conn.close()
        return 1

    # Apply skip-logic
    #   max_age_days=0  → full refresh (fetch everything)
    #   max_age_days>0  → incremental: skip companies that already have
    #                     industry: in their note frontmatter AND have yfinance
    #                     metrics newer than max_age_days
    all_names = [r[0] for r in rows]
    fresh = get_stale_companies(conn, all_names, args.max_age_days)
    industry_enriched: set[str] = set()
    if args.max_age_days > 0:
        enriched_pairs: list[tuple[str, str | None]] = [(str(r[0]), str(r[2])) for r in rows]
        industry_enriched = get_enriched_companies(enriched_pairs)
    skip_set = fresh | industry_enriched
    notes_skipped = len(skip_set)
    if skip_set:
        log.info(
            "skipping %d companies (%d fresh metrics, %d already enriched)",
            notes_skipped,
            len(fresh),
            len(industry_enriched),
        )

    todo = [(r[0], r[1], r[2]) for r in rows if r[0] not in skip_set]
    log.info(
        "enriching %d/%d companies (workers=%d, apply=%s)",
        len(todo),
        len(rows),
        args.workers,
        args.apply,
    )

    # --------------------------------------------------------------- #
    # Fetch phase — network-bound, no research.db writes              #
    # --------------------------------------------------------------- #
    results: list[tuple[str, str, str | None, dict]] = []  # (name, ticker, file_path, info)
    failures: list[tuple[str, str, str | None]] = []  # (name, ticker, file_path)
    mismatches: list[tuple[str, str, str]] = []  # (name, ticker, yf name)
    t0 = time.perf_counter()

    if args.apply_only:
        # Read staged results from scratch (no fetch)
        staged_files = sorted(FETCH_SCRATCH.glob("*.json"))
        for sf in staged_files:
            try:
                data = jsonio.loads(sf.read_text())
                results.append((data["name"], data["ticker"], data.get("file_path"), data["info"]))
            except Exception as exc:  # noqa: BLE001
                log.warning("[enrich] failed to read staged %s: %s", sf.name, exc)
        log.info("loaded %d staged results from %s", len(results), FETCH_SCRATCH)
    else:
        aliases = load_aliases()
        fetch_fn = (
            make_canned_fetch(load_canned_info(args.canned_file))
            if args.canned_file
            else fetch_company
        )
        results, failures, mismatches = fetch_todo(
            todo, workers=args.workers, aliases=aliases, fetch_fn=fetch_fn
        )

        fetch_time = time.perf_counter() - t0
        log.info(
            "fetched %d/%d companies in %.1fs (%d failed)",
            len(results),
            len(todo),
            fetch_time,
            len(failures),
        )

    if failures:
        log.info(
            "failed tickers (%d): %s",
            len(failures),
            ", ".join(f"{n}({t})" for n, t, _ in failures),
        )
    if mismatches:
        # identity-guarded: wrong-entity ticker matches; nothing written for these
        log.warning(
            "identity mismatches skipped (%d): %s",
            len(mismatches),
            ", ".join(f"{n}({t}) -> {y})" for n, t, y in mismatches),
        )

    # engineering_hunt_2026_12_09 S4(a): when EVERY fetch failed the wall is
    # the network's, not the code's — 24 of 24 perf batteries ended
    # `fetched 0/3 ... (3 failed)` and the 5.0 s budget turned three
    # timeouts into a recurring false red. Declare the perf-runner skip
    # contract (exit 0 + a `SKIP:` line on STDOUT); the budget binds again
    # as soon as one fetch succeeds.
    if failures and not results and not args.apply_only:
        print(
            f"SKIP: enrich_yfinance BLOCKED(network) - 0 of {len(todo)} fetches "
            f"succeeded in {time.perf_counter() - t0:.1f}s "
            f"({', '.join(t for _n, t, _f in failures[:5])}"
            f"{' ...' if len(failures) > 5 else ''}); re-measure when the network path works"
        )
        conn.close()
        return 0

    if args.fetch_only:
        # Stage results to scratch JSON (one file per company, no store writes)
        staged = 0
        for name, ticker, file_path, info in results:
            safe = ticker.replace(".", "_").replace("/", "_")
            scratch = FETCH_SCRATCH / f"{safe}.json"
            scratch.write_text(
                json.dumps(
                    {
                        "name": name,
                        "ticker": ticker,
                        "file_path": file_path,
                        "info": info,
                    }
                )
            )
            staged += 1
        print(f"[FETCH-ONLY] staged={staged} results -> {FETCH_SCRATCH}")
        conn.close()
        return 0

    if not args.apply:
        # Display sample results
        for name, ticker, _, info in results[:5]:
            metrics = extract_metrics(name, info)
            profile = extract_profile(name, info)
            print(f"\n{'=' * 60}")
            print(f"  {name} ({ticker})")
            print(f"{'=' * 60}")
            if profile:
                print(f"  Industry: {profile['industry']}")
                print(f"  Employees: {profile.get('employees')}")
            print(f"  Metrics ({len(metrics)}):")
            for m in metrics:
                print(f"    {m['metric_label']:25s} {m['value_raw']:>15s}  [{m['unit']}]")
        if len(results) > 5:
            print(f"\n  ... and {len(results) - 5} more (use --company NAME for details)")

        # E2 (2026-08-24): the dry-run "Projected competes_with edges" clique
        # projection was RETIRED — its n*(n-1)/2 number (~5900) never matched
        # what any apply path could write (proposal §1 confusion). Edge
        # projections now live ONLY in `enrich_relations.py --dry-run`.

        conn.close()
        total_time = time.perf_counter() - t0
        write_report(results, failures, 0, 0, 0, notes_skipped, total_time, dry_run=True)
        return 0

    # Write to DB
    all_metrics = []
    name_to_industry = {}
    notes_updated = 0

    with conn:
        for name, ticker, file_path, info in results:
            # company_metrics
            metrics = extract_metrics(name, info)
            all_metrics.extend(metrics)

            # industry for competitor edges
            industry = info.get("industry")
            if industry:
                name_to_industry[name] = industry

            # note update
            fp = PROJECT_ROOT / file_path if file_path else None
            if fp and fp.exists():
                profile = extract_profile(name, info)
                if update_note(fp, industry, profile):
                    notes_updated += 1

        # Write metrics
        metrics_written = write_metrics(conn, all_metrics)
        log.info(
            "wrote %d metric rows for %d companies",
            metrics_written,
            len({m["entity"] for m in all_metrics}),
        )

    log.info("updated %d company notes", notes_updated)

    conn.close()

    total_time = time.perf_counter() - t0
    # E2: edges_written is gone — competes_with moved to enrich_relations.py.
    log.info(
        "✓ enrichment complete in %.1fs (%d fetched, %d metrics, %d notes, %d skipped)",
        total_time,
        len(results),
        metrics_written,
        notes_updated,
        notes_skipped,
    )
    write_report(
        results,
        failures,
        metrics_written,
        0,
        notes_updated,
        notes_skipped,
        total_time,
        dry_run=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
