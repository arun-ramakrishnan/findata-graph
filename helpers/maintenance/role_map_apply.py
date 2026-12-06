#!/usr/bin/env python3
"""Apply the canonical ``group`` role vocabulary (expanded_edge_followon S3).

The T4 census (``helpers/maintenance/hyper_role_census.py``) found 640
distinct free-text ``group`` role values over 14,965 incidences. This lane
folds ``hyper_incidences.role`` through ``GROUP_ROLE_MAP`` (= ``canon_role``
over the measured vocabulary), keeping the raw value in the hyperedge's
``properties`` so the filing phrase is not lost (polyadic_adoption S1-136).

Contract:
- ONLY ``group`` incidences with a non-empty role are touched; no other
  family, no member set, no dyad, no entity.
- Dry-run is the default; ``--apply`` writes in one transaction.
- Idempotent: re-running reports 0 rows changed.
- Store-agnostic (SQLite rollback + canonical DuckDB).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402
from helpers.maintenance.hyper_role_census import (  # noqa: E402
    GROUP_ROLE_MAP,
    canon_role,
)

GROUP_TYPE = "group"


def collect(conn) -> dict:
    """Census the role fold without writing."""
    rows = conn.execute(
        "SELECT hi.edge_id, hi.entity_name, hi.role FROM hyper_incidences hi "
        "JOIN hyper_edges he ON he.id=hi.edge_id "
        "WHERE he.edge_type=? AND hi.role IS NOT NULL AND TRIM(hi.role) <> ''",
        (GROUP_TYPE,),
    ).fetchall()
    before = Counter(str(role) for _eid, _name, role in rows)
    after = Counter(canon_role(value) for value in before)
    changed = [
        (eid, name, str(role), canon_role(str(role)))
        for eid, name, role in rows
        if canon_role(str(role)) != str(role)
    ]
    return {
        "rows": len(rows),
        "distinct_before": len(before),
        "distinct_after": len(after),
        "changed_rows": len(changed),
        "updates": changed,
    }


def apply_fold(conn, updates: list[tuple], *, dry_run: bool = True) -> dict:
    """Rewrite only the ``group`` role column; keep raw in properties."""
    stats = {"rows_changed": len(updates)}
    if dry_run or not updates:
        return stats
    duck = is_duckdb_conn(conn)
    # Preserve the raw value in each hyperedge's properties (one row per
    # edge; an edge's incidences can carry several raw phrases).
    raw_by_edge: dict[int, set[str]] = {}
    for eid, _name, raw, _canon in updates:
        raw_by_edge.setdefault(int(eid), set()).add(raw)
    with conn:
        for eid, raws in raw_by_edge.items():
            row = conn.execute("SELECT properties FROM hyper_edges WHERE id = ?", (eid,)).fetchall()
            if not row:
                continue
            props = {}
            try:
                props = json.loads(row[0][0]) if row[0][0] else {}
            except ValueError, TypeError:
                props = {}
            raw_map = dict(props.get("raw_roles") or {})
            # deterministic: sorted so a colliding raw (two raws -> same
            # canonical on one edge) reproducibly keeps the alphabetically
            # first; `setdefault` never overwrites an already-preserved raw.
            for raw in sorted(raws):
                raw_map.setdefault(canon_role(raw), raw)
            props["raw_roles"] = raw_map
            conn.execute(
                "UPDATE hyper_edges SET properties = ? WHERE id = ?",
                (json.dumps(props, sort_keys=True), eid),
            )
        if duck:
            # DuckDB: one UPDATE ... FROM (VALUES) per chunk, same shape as
            # derive_hyperedges.py:2282-2289.
            CHUNK = 500
            for i in range(0, len(updates), CHUNK):
                part = updates[i : i + CHUNK]
                marks = ",".join("(?, ?, ?)" for _ in part)
                conn.execute(
                    f"UPDATE hyper_incidences SET role = data.role "  # noqa: S608
                    f"FROM (SELECT col0 AS role, col1 AS edge_id, col2 AS entity_name "
                    f"FROM (VALUES {marks})) AS data "
                    f"WHERE hyper_incidences.edge_id = data.edge_id "
                    f"AND hyper_incidences.entity_name = data.entity_name",
                    [v for row in part for v in (row[3], row[0], row[1])],
                )
        else:
            conn.executemany(
                "UPDATE hyper_incidences SET role = ? WHERE edge_id = ? AND entity_name = ?",
                [(canon, eid, name) for eid, name, _raw, canon in updates],
            )
    return stats


def derive(db_path: str | Path = DEFAULT_DB_PATH, *, apply: bool = False) -> dict:
    conn = connect(db_path)
    try:
        census = collect(conn)
        stats = apply_fold(conn, census["updates"], dry_run=not apply)
        print(
            f"group roles: {census['rows']} rows, "
            f"{census['distinct_before']} distinct -> {census['distinct_after']} after map"
        )
        print(
            f"  {'[apply]' if apply else '[dry-run]'} "
            f"rows_to_change={census['changed_rows']} "
            f"(map entries={len(GROUP_ROLE_MAP)})"
        )
        return {**census, **stats}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="research store path")
    parser.add_argument("--apply", action="store_true", help="write (default: dry-run)")
    args = parser.parse_args(argv)
    derive(args.db, apply=args.apply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
