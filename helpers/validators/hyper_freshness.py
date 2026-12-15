#!/usr/bin/env python3
"""Hyper-metric freshness pin (hyper_cli_gate_adoption S2).

The six HGX hyper metrics live in ``graph_analytics`` and are only as good
as the last ``make recompute-hyper``: a store write (derive-hyperedges,
maint) leaves them behind the incidence population, and nothing currently
says so. This validator compares each metric's stored rows against the
current incidence store and exits 1 when one is missing or has drifted.

Contract:
  - each of the six metrics must have at least one row in ``graph_analytics``
    (a metric missing entirely = the lane never ran, or was purged);
  - each metric's entity set must be a subset of the current incidence
    population (an entity that left the store is a stale row);
  - a metric may be SMALLER than the population (the lanes drop singletons,
    giants and off-component nodes by design), so only absence of stored
    entities from the population fails, not missing population members;
  - a metric's last run must postdate the newest hyperedge: a hyperedge's
    ``created_at`` is re-stamped only when its content changes (the derive
    writers delete-and-reinsert changed labels and leave the rest alone),
    so a metric whose newest row is older was computed over a different
    hypergraph. Live 2026-12-05: 2,157 hyperedges re-derived on Dec 4, all
    six metrics last run Nov 25 - Dec 3, and this check passed. A DELETED
    hyperedge leaves no stamp — this catches additions and rewrites only.

Read-only: one ``GROUP BY metric`` over ``graph_analytics`` and one
``SELECT DISTINCT entity_name`` over ``hyper_incidences``. Remediation is
always ``make recompute-hyper``; the message says so.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn, table_exists  # noqa: E402
from helpers.graph.hyper_communities import FULL_SOURCES  # noqa: E402

# The six metrics `make recompute-hyper` refreshes (Makefile:740-744).
HYPER_METRICS: tuple[str, ...] = (
    "hypermmsbm_community",
    "hysc_community",
    "ho_pagerank",
    "s_betweenness",
    "s_closeness",
    "core_periphery",
)

REMEDIATION = "run `make recompute-hyper` to refresh graph_analytics"

#: The families `make recompute-hyper` computes over — the union of the three
#: lanes' DEFAULT_SOURCES (hyper_communities is the superset). The freshness
#: comparison is scoped to them: a mint in `subsidiary`/`supply`/`edition`
#: cannot stale a metric that never reads that family (2026-12-05: maint-full's
#: S0 prune re-minted 2,138 out-of-scope rows and the unscoped rule cried wolf
#: on a green store). Drift-pinned by
#: test_hyper_freshness.test_scope_matches_the_lane_defaults.
SCOPE_FAMILIES: frozenset[str] = frozenset(FULL_SOURCES)


def _has_column(conn: Any, table: str, column: str) -> bool:
    """Engine-agnostic column probe (fixture stores build bare tables)."""
    if is_duckdb_conn(conn):
        row = conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
            (table, column),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM pragma_table_info(?) WHERE name = ?", (table, column)
        ).fetchone()
    return row is not None


#: The two scope reads below spell their IN-lists out in the SQL text: the
#: quack wire ships literal SQL with scalar parameters only, so a list cannot
#: ride a bind. test_sql_in_lists_match_the_constants pins both lists to
#: HYPER_METRICS / SCOPE_FAMILIES.
_METRIC_ROWS_SQL = (
    "SELECT metric, entity_name, computed_at FROM graph_analytics "
    "WHERE metric IN ('hypermmsbm_community', 'hysc_community', 'ho_pagerank', "
    "'s_betweenness', 's_closeness', 'core_periphery')"
)
_SCOPE_MINTS_SQL = (
    "SELECT edge_type, created_at FROM hyper_edges WHERE edge_type IN ("
    "'sector', 'theme', 'industry', 'sub_sector', 'group', 'subsidiary', "
    "'supply', 'index', 'edition', 'org_membership', 'event', 'jv', "
    "'demerger', 'merger')"
)


_RUN_STAMPS_SQL = (
    "SELECT substr(key, 15), value FROM db_meta WHERE substr(key, 1, 14) = 'analytics_run:'"
)


def _as_naive(raw: object) -> datetime | None:
    """A TIMESTAMP or ISO text ('T' or space) -> naive LOCAL wall-clock; else None.

    Parsed per value on purpose: a SQL MAX over a text column is only
    chronological while every value shares one ISO shape.

    Values are naive local wall-clock in this store (DuckDB's
    ``CURRENT_TIMESTAMP`` default; ``write_analytics`` writes the same
    shape since the 2026-12-08 gate arc, when it still stamped
    UTC-offset text into the same column). A naive value is taken as
    written; an aware one is converted to local.
    """
    dt = raw if isinstance(raw, datetime) else None
    if dt is None and isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
    if dt is None:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def _read_store(
    conn: Any,
) -> tuple[dict[str, set[str]], dict[str, list[datetime]], set[str], list[tuple[str, datetime]]]:
    """(stored entities per metric, run stamps per metric, incidence
    population, in-scope mints) — everything the per-metric verdicts read."""
    stored: dict[str, set[str]] = {}
    ran_at: dict[str, list[datetime]] = {}
    for metric, name, computed_at in conn.execute(_METRIC_ROWS_SQL).fetchall():
        stored.setdefault(metric, set()).add(name)
        stamp = _as_naive(computed_at)
        if stamp:
            ran_at.setdefault(metric, []).append(stamp)
    # A recompute that reproduces every value leaves computed_at alone (the
    # writer is a no-op diff), so "last run" also reads the db_meta run
    # stamp write_analytics records; _metric_line takes the newest of both.
    try:
        run_stamps = conn.execute(_RUN_STAMPS_SQL).fetchall()
    except Exception:  # noqa: BLE001  no db_meta in this store: nothing recorded
        run_stamps = []
    for metric, raw in run_stamps:
        stamp = _as_naive(raw)
        if stamp:
            ran_at.setdefault(metric, []).append(stamp)
    population = {
        r[0] for r in conn.execute("SELECT DISTINCT entity_name FROM hyper_incidences").fetchall()
    }
    minted: list[tuple[str, datetime]] = []
    if _has_column(conn, "hyper_edges", "created_at"):
        minted = [
            (family, stamp)
            for family, raw in conn.execute(_SCOPE_MINTS_SQL).fetchall()
            if (stamp := _as_naive(raw))
        ]
    return stored, ran_at, population, minted


def _metric_line(
    metric: str,
    stored: dict[str, set[str]],
    ran_at: dict[str, list[datetime]],
    population: set[str],
    minted: list[tuple[str, datetime]],
    newest: datetime | None,
) -> tuple[bool, str]:
    """(failed, report line) for one metric: MISSING > DRIFTED > STALE > OK."""
    rows = stored.get(metric)
    if not rows:
        return True, f"  {metric:22} MISSING (no rows) — {REMEDIATION}"
    orphaned = rows - population
    if orphaned:
        sample = ", ".join(sorted(orphaned)[:5])
        return True, (
            f"  {metric:22} DRIFTED ({len(orphaned)} stored entit(y/ies) not in the "
            f"incidence population, e.g. {sample}) — {REMEDIATION}"
        )
    runs = ran_at.get(metric)
    newer = [family for family, stamp in minted if stamp > max(runs)] if runs else []
    if runs and newer:
        top = sorted(Counter(newer).items(), key=lambda kv: (-kv[1], kv[0]))[:4]
        by_family = ", ".join(f"{family} +{n}" for family, n in top)
        return True, (
            f"  {metric:22} STALE (last run {max(runs):%Y-%m-%d %H:%M}, "
            f"{len(newer)} hyperedge(s) minted after it: {by_family}) — {REMEDIATION}"
        )
    return False, f"  {metric:22} OK ({len(rows)} rows)"


def check_hyper_freshness(db_path: str | Path | None = None) -> tuple[int, list[str]]:
    """Return ``(exit_code, lines)``; exit 1 when a metric is missing or drifted.

    ``db_path`` follows ``helpers.core.db.connect`` (DuckDB research store by
    default); tests redirect it to a synthetic store.
    """
    path = Path(db_path) if db_path else DEFAULT_DB_PATH
    lines: list[str] = []
    if not (path.exists() or path.with_suffix(".duckdb").exists()):
        return 1, [f"hyper-freshness: FAIL — research store absent at {path}"]
    conn = connect(path, read_only=True)
    try:
        if not (table_exists(conn, "graph_analytics") and table_exists(conn, "hyper_incidences")):
            return 1, [
                "hyper-freshness: FAIL — graph_analytics or hyper_incidences missing "
                f"({REMEDIATION})"
            ]
        stored, ran_at, population, minted = _read_store(conn)
    finally:
        conn.close()

    newest = max((stamp for _f, stamp in minted), default=None)
    failed = False
    for metric in HYPER_METRICS:
        bad, line = _metric_line(metric, stored, ran_at, population, minted, newest)
        failed = failed or bad
        lines.append(line)
    if failed:
        return 1, ["hyper-freshness: FAIL"] + lines
    if newest is not None and ran_at:
        lines.append(
            f"  newest in-scope hyperedge {newest:%Y-%m-%d %H:%M}; every metric ran after it"
        )
    return 0, ["hyper-freshness: OK (6 metrics present, no population drift)"] + lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db-path", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    rc, lines = check_hyper_freshness(args.db_path)
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
