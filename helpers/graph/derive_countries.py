#!/usr/bin/env python3
"""Derive two listing layers from exchange tickers.

Country layer C1 (doc/improvements/archive/graph/country_layer_institution_lanes.md),
reworked 2026-12-04 (company_ticker_exchange_normalisation S2 — operator
ruling: "company -> country looks wrong; it should be company ->
exchange"):

* ``home_country`` — company -> country. The HOME market (primary listing
  country), not the ADR venue.
* ``listed_in`` — company -> exchange (``entity_type='exchange'``). The
  venue the ticker trades on.

Geography is derived from the one authoritative signal — the exchange
ticker suffix on ``entities.ticker`` — never from chatter (country
mentions are noise-classified by ``noise_target`` at write time) and
never from the note tag lists (the 2026-09-09 census found the three
carriers disagree: 971 geography/india tag rows vs 95 geography: india
frontmatter keys vs 850 India-exchange tickers).

Conservative by design:
  * The suffix maps are closed. An unmapped dotted suffix is never guessed
    — it lands in the worklist with reason ``unmapped_suffix``.
  * A company without a ticker is never guessed either — worklist with
    reason ``no_ticker`` and its current geography/* tag as a HINT
    column (parse_newsletter hardcoded geography/india pre-#215, so the
    hint is weak evidence, not an assignment; the decision is human).
  * A plain (dotless) symbol gets ``home_country = usa`` but NO venue
    edge: it trades in the US, but which venue is not on the symbol.
  * Country entity names equal the geography tag vocabulary (india,
    usa, south_korea, ...) so the C2 convergence stays mechanical.
    Exchange entity names are the venues themselves ("National Stock
    Exchange", "Bombay Stock Exchange", ...) — never the operating
    companies NSE / BSE / Euronext, which stay companies. Both are bare
    rows: no notes, same shape as institutions.

Idempotent via UNIQUE(source, target, edge_type) — re-running is safe.
A company whose ticker LATER changes country keeps the stale edge (the
derive-* convention: INSERT OR IGNORE, never delete); the ticker trail
in edge properties makes that auditable. Pre-rework ``listed_in`` rows
(company -> country) are retyped to ``home_country`` on the first apply.

Usage:
    python3 helpers/graph/derive_countries.py            # dry-run summary
    python3 helpers/graph/derive_countries.py --apply    # entities + edges + worklist
    python3 helpers/graph/derive_countries.py --verbose  # list every edge
"""

from __future__ import annotations

import argparse
import re
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.countries import (  # noqa: E402
    COUNTRY_VOCABULARY,  # noqa: F401  # re-export: the home_country target set
    EXCHANGE_VOCABULARY,  # noqa: F401  # re-export: the listed_in target set
    INSTRUMENT_SUFFIXES,
    MASTER_EXCHANGE_COUNTRIES,
    MASTER_EXCHANGE_NAMES,
    PLAIN_TICKER_OVERRIDES,  # noqa: F401  # re-export (tests + curation docs)
    TICKER_SUFFIX_TO_COUNTRY,  # noqa: F401  # re-export
    TICKER_SUFFIX_TO_EXCHANGE,  # noqa: F401  # re-export
    classify_ticker,
    classify_venue,
)
from helpers.core.db import connect, utc_now  # noqa: E402
from helpers.graph import derive_cli as dcli  # noqa: E402  # S6 shared CLI scaffold
from helpers.graph._edge_writer import apply_typed_edges  # noqa: E402

# Two layers off one signal (S2 rework 2026-12-04 — operator ruling: a
# listing is on an EXCHANGE, the country is a property of that exchange):
#   home_country  company -> country   the home market (plain US symbols
#                  default to usa; audited ADR/OTC overrides apply)
#   listed_in     company -> exchange  the venue (suffixed tickers only —
#                  a plain symbol trades in the US but the ticker does not
#                  say which venue, and that is never guessed)
HOME_EDGE_TYPE = "home_country"
HOME_SOURCE_REF = "derive:countries:ticker-suffix"
EDGE_TYPE = "listed_in"
SOURCE_REF = "derive:exchanges:ticker-suffix"
# Before the rework the 930 listed_in rows were company -> country.
LEGACY_EDGE_TYPE = "listed_in"
LEGACY_SOURCE_REF = "derive:countries:ticker-suffix"
WORKLIST = _REPO_ROOT / "findata" / "Misc" / "country_worklist.json"
SOURCES_DB = _REPO_ROOT / "memory" / "data" / "sources.duckdb"


def master_symbol_venues(conn) -> dict[str, str]:
    """symbol -> exchange-master code, read from the sources store.

    The suffix alone cannot say which venue a plain US symbol trades on, but
    the exchange master can. Empty when the store is missing or the
    connection cannot attach it (SQLite unit fixtures): callers then keep the
    conservative today-behavior (no venue, worklisted).
    """
    if not SOURCES_DB.is_file():
        return {}
    try:
        conn.execute(f"ATTACH '{SOURCES_DB}' AS src_master (READ_ONLY)")
    except Exception:  # noqa: BLE001, S110  # already attached, or a non-DuckDB fixture
        pass
    try:
        rows = conn.execute(
            "SELECT symbol, exchange FROM src_master.exchange_listings"
            " WHERE exchange IN ('NASDAQ','NYSE','NYSEAMER')"
        ).fetchall()
    except Exception:  # noqa: BLE001  # no src_master in this connection
        return {}
    return {sym: ex for sym, ex in rows}


def _instrument_base(ticker: str | None) -> tuple[str, str] | tuple[None, None]:
    """(base symbol, instrument suffix) for a warrant/unit/rights series."""
    t = (ticker or "").strip()
    if "." not in t:
        return None, None
    base, suf = t[: t.rfind(".")], t[t.rfind(".") :].upper()
    return (base, suf) if suf in INSTRUMENT_SUFFIXES else (None, None)


# The ticker maps + classify_ticker / classify_venue live in
# helpers/core/countries.py (shared with geo_converge / sync_tags /
# parse_newsletter) and are re-exported above for this module's tests and
# curation docs.


def _series_fallback(
    ticker: str | None, ticker_by_name: dict[str, str], master: dict[str, str]
) -> tuple[str | None, str | None, tuple[str, str] | None]:
    """Instrument-series fallback (warrants/units/rights carry no venue or
    country of their own): resolve the BASE symbol — entity ticker first,
    master second — and never guess (R2).

    Returns ``(suffix, country, venue)``; the country's ``via`` is
    ``instrument:<suffix>``.
    """
    base, isuf = _instrument_base(ticker)
    if not (isuf and base):
        return None, None, None
    base_ticker = ticker_by_name.get(base) or ""
    venue_name, _vvia = classify_venue(base_ticker)
    if venue_name:
        return isuf, classify_ticker(base_ticker)[0], (venue_name, f"instrument:{isuf}:base-entity")
    code = master.get(base)
    if code and code in MASTER_EXCHANGE_NAMES:
        venue = (MASTER_EXCHANGE_NAMES[code], f"instrument:{isuf}:master")
        return isuf, MASTER_EXCHANGE_COUNTRIES.get(code), venue
    return isuf, None, None


def derive_rows(conn) -> tuple[list, list, list, dict]:
    """Classify every company entity.

    Returns ``(home_edges, venue_edges, worklist, country_counts)`` where
    each edge list holds ``(company, target, properties, source_ref)``
    tuples shaped for apply_typed_edges, and worklist entries carry the
    human-decision hint columns (ticker, sector, current geography tag,
    reason).
    """
    geo_tags = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT entity_name, MIN(tag) FROM entity_tags "
            "WHERE tag LIKE 'geography/%' GROUP BY entity_name"
        )
    }
    home: list[tuple[str, str, dict, str]] = []
    venue: list[tuple[str, str, dict, str]] = []
    worklist: list[dict] = []
    counts: dict[str, int] = {}
    rows = conn.execute(
        "SELECT name, ticker, sector_classification FROM entities "
        "WHERE entity_type = 'company' ORDER BY name"
    ).fetchall()
    master = master_symbol_venues(conn)
    ticker_by_name = {n: t for n, t, _ in rows}
    for name, ticker, sector in rows:
        # Instrument series (warrants/units/rights) carry no venue or country
        # of their own: resolve the BASE symbol, entity ticker first, master
        # second, and never guess (R2).
        isuf, series_country, series_venue = _series_fallback(ticker, ticker_by_name, master)
        country, via = classify_ticker(ticker)
        if country is None and series_country:
            country, via = series_country, f"instrument:{isuf}"
        if country is None:
            worklist.append(
                {
                    "name": name,
                    "ticker": ticker,
                    "sector": sector,
                    "geography_tag": geo_tags.get(name),
                    "reason": "instrument_suffix_no_base" if isuf else via,
                }
            )
            continue
        counts[country] = counts.get(country, 0) + 1
        home.append((name, country, {"ticker": ticker, "via": via}, HOME_SOURCE_REF))
        exchange, vvia = classify_venue(ticker)
        if exchange is None and series_venue:
            exchange, vvia = series_venue
        elif exchange is None and ticker and "." not in ticker:
            code = master.get(ticker)
            if code and code in MASTER_EXCHANGE_NAMES:
                exchange, vvia = MASTER_EXCHANGE_NAMES[code], "plain:master"
        if exchange:
            venue.append((name, exchange, {"ticker": ticker, "via": vvia}, SOURCE_REF))
    return home, venue, worklist, counts


def retype_legacy_country_edges(conn, *, apply: bool = True) -> int:
    """Move pre-rework ``listed_in`` rows (company -> country) onto
    ``home_country``. Idempotent: 0 rows after the first run."""
    if not apply:
        cur = conn.execute(
            "SELECT COUNT(*) FROM graph_edges WHERE edge_type = ? AND source_ref = ?",
            (LEGACY_EDGE_TYPE, LEGACY_SOURCE_REF),
        )
        return cur.fetchone()[0]
    with conn:
        cur = conn.execute(
            "UPDATE graph_edges SET edge_type = ? WHERE edge_type = ? AND source_ref = ?",
            (HOME_EDGE_TYPE, LEGACY_EDGE_TYPE, LEGACY_SOURCE_REF),
        )
        return cur.rowcount


def normalized_name(name: str) -> str:
    """Vault ``normalized_name`` contract (``^[A-Za-z0-9][A-Za-z0-9_]*$``):
    runs of non-alphanumerics collapse to a single ``_``; edge underscores
    trimmed — the same rule as ``derive_indices.normalized_name`` (venue
    display names carry spaces). The integrity gate's normalization check
    flags rows stamped with the raw display name."""
    return re.sub(r"[^A-Za-z0-9]+", "_", (name or "").strip()).strip("_")


def _create_structural_entities(conn, names, entity_type: str, *, apply: bool = True) -> int:
    """Insert one bare entity row per name (idempotent).

    Bare structural rows like themes/institutions — no file_path, no
    note. Mirrors derive_themes.create_theme_entities. Returns the number
    of rows inserted (0 if all already existed; the dry-run count when
    apply=False). ``country`` rows keep their historical raw-name stamp
    (already gate-clean, lowercase); every other type is stamped with the
    vault ``normalized_name``, and an existing row stamped with the raw
    display name is repaired.
    """
    if not apply:
        return len(names)
    now = utc_now()
    inserted = 0
    with conn:
        for name in names:
            nn = name if entity_type == "country" else normalized_name(name)
            cur = conn.execute(
                "INSERT OR IGNORE INTO entities "
                "(name, entity_type, normalized_name, last_updated) "
                "VALUES (?, ?, ?, ?)",
                (name, entity_type, nn, now),
            )
            inserted += cur.rowcount
            if not cur.rowcount and nn != name:
                conn.execute(
                    "UPDATE entities SET normalized_name = ? "
                    "WHERE name = ? AND entity_type = ? AND normalized_name = ?",
                    (nn, name, entity_type, name),
                )
    return inserted


def create_country_entities(conn, countries, *, apply: bool = True) -> int:
    """Insert a ``country`` entity row per derived country (idempotent)."""
    return _create_structural_entities(conn, countries, "country", apply=apply)


def create_exchange_entities(conn, exchanges, *, apply: bool = True) -> int:
    """Insert an ``exchange`` entity row per derived venue (idempotent)."""
    return _create_structural_entities(conn, exchanges, "exchange", apply=apply)


PARKING_JOURNAL = _REPO_ROOT / "outputs" / "worklist_parking" / "countries" / "journal.jsonl"


def write_worklist(worklist: list, path: Path | None = None) -> int:
    """Persist the no-ticker/unmapped companies for human assignment.

    Same pattern as the quote worklists: a git-tracked operator surface
    that future ticker fills consume (re-running the producer after a
    ticker lands moves the company onto an edge automatically).
    Parked companies (``worklist_park.py --queue countries``) are
    suppressed — decided once, never re-asked (review-kit S4).

    ``path`` defaults to ``WORKLIST`` resolved AT CALL TIME: a def-time
    default froze the real vault path at import, so the hermetic maint
    chain (which repoints the module constant) kept rewriting
    ``findata/Misc/country_worklist.json`` on every qa run (2026-12-17).
    """
    from helpers.core.review_kit import latest_action_by

    if path is None:
        path = WORKLIST
    parked = latest_action_by(PARKING_JOURNAL, key_field="name")
    companies = sorted(worklist, key=lambda w: w["name"])
    if parked:
        companies = [w for w in companies if w["name"] not in parked]
    payload = {
        "generated": utc_now(),
        "count": len(companies),
        "parked": len(parked),
        "companies": companies,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return len(companies)  # persisted count (parked suppressed)


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #
_ARGS = dcli.DeriveArgsSpec(
    apply_help="Write country/exchange entities + home_country / listed_in edges"
    " + worklist (default: dry-run summary).",
    stale_help="No-op for countries: the source is entities.ticker (DB-derived), "
    "so there is no watch path to gate on.",
    corpus=False,
)


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Derive home_country (company -> country) and listed_in"
        " (company -> exchange) edges from exchange tickers.",
    )
    dcli.add_derive_args(p, _ARGS)
    args = p.parse_args(argv)

    conn = connect()
    try:
        home, venue, worklist, counts = derive_rows(conn)
        venues: dict[str, int] = {}
        for _company, exchange, _props, _ref in venue:
            venues[exchange] = venues.get(exchange, 0) + 1
        mode = "apply" if args.apply else "dry-run"
        print(
            f"companies={len(home) + len(worklist)} home_country_edges={len(home)} "
            f"listed_in_edges={len(venue)} worklist={len(worklist)} ({mode})",
            file=sys.stderr,
        )
        for country, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {n:4d}  {country}", file=sys.stderr)
        plain = len(home) - len(venue)
        if plain:
            print(
                f"  {plain} company(ies) with a home market but no venue edge"
                " (plain ticker: the US venue is not on the symbol)",
                file=sys.stderr,
            )
        unmapped = [w["ticker"] for w in worklist if w["reason"] == "unmapped_suffix"]
        if unmapped:
            print(
                f"  WARNING {len(unmapped)} unmapped dotted suffixes worklisted: {unmapped}",
                file=sys.stderr,
            )

        countries = sorted(counts)
        c_inserted = create_country_entities(conn, countries, apply=args.apply)
        x_inserted = create_exchange_entities(conn, sorted(venues), apply=args.apply)
        retyped = retype_legacy_country_edges(conn, apply=args.apply)
        home_inserted = apply_typed_edges(
            home,
            edge_type=HOME_EDGE_TYPE,
            symmetric=0,
            conn=conn,
            dry_run=not args.apply,
        )
        edge_inserted = apply_typed_edges(
            venue,
            edge_type=EDGE_TYPE,
            symmetric=0,
            conn=conn,
            dry_run=not args.apply,
        )
        action = "inserted" if args.apply else "would insert"
        print(
            f"{c_inserted} country + {x_inserted} exchange entities {action}; "
            f"{retyped} legacy listed_in rows {'retyped' if args.apply else 'to retype'}"
            f" as {HOME_EDGE_TYPE}; {home_inserted} {HOME_EDGE_TYPE} + "
            f"{edge_inserted} {EDGE_TYPE} edges {action}.",
            file=sys.stderr,
        )
        if args.apply:
            write_worklist(worklist)
            print(
                f"worklist written: {WORKLIST} ({len(worklist)} companies)",
                file=sys.stderr,
            )
        if args.verbose:
            dcli.dump_edges_verbose(home)
            dcli.dump_edges_verbose(venue)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(_cli())
