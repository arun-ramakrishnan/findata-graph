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
    entities from the population fails, not missing population members.

Read-only: one ``GROUP BY metric`` over ``graph_analytics`` and one
``SELECT DISTINCT entity_name`` over ``hyper_incidences``. Remediation is
always ``make recompute-hyper``; the message says so.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.db_engine import table_exists  # noqa: E402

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
        stored: dict[str, set[str]] = {}
        for metric, name in conn.execute(
            "SELECT metric, entity_name FROM graph_analytics WHERE metric IN ("  # noqa: S608  # IN-list is ?-bound placeholders over a module constant
            + ",".join("?" for _ in HYPER_METRICS)
            + ")",
            HYPER_METRICS,
        ).fetchall():
            stored.setdefault(metric, set()).add(name)
        population = {
            r[0]
            for r in conn.execute("SELECT DISTINCT entity_name FROM hyper_incidences").fetchall()
        }
    finally:
        conn.close()

    failed = False
    for metric in HYPER_METRICS:
        rows = stored.get(metric)
        if not rows:
            failed = True
            lines.append(f"  {metric:22} MISSING (no rows) — {REMEDIATION}")
            continue
        orphaned = rows - population
        if orphaned:
            failed = True
            sample = ", ".join(sorted(orphaned)[:5])
            lines.append(
                f"  {metric:22} DRIFTED ({len(orphaned)} stored entit(y/ies) not in the "
                f"incidence population, e.g. {sample}) — {REMEDIATION}"
            )
        else:
            lines.append(f"  {metric:22} OK ({len(rows)} rows)")
    if failed:
        return 1, ["hyper-freshness: FAIL"] + lines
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
