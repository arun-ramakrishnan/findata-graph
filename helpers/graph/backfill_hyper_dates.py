#!/usr/bin/env python3
"""Backfill `valid_from` on the prediction-grade hyperedges.

Why this exists: the dating sources are measured in
`helpers/graph/hyper_dating.py` (proposal S1), but nothing writes them
back. `derive_hyperedges.py` restamps `valid_from` only on edges with no
incidences (`derive_hyperedges.py:2054-2075`), and every target family has
incidences, so this is the write path (proposal S2 of
`doc/improvements/archive/graph/hyper_edge_dating.md`).

Contract:
  - dry-run is the default: per-family would-date counts and the undated
    reasons, no writes;
  - `--apply` dates only the edges the census resolved, inside ONE
    transaction, setting `hyper_edges.valid_from` and the same value on
    each of the edge's `hyper_incidences.valid_from`;
  - idempotent: `IS DISTINCT FROM` guards every UPDATE, so a re-run is a
    no-op and an already-dated edge is never moved backwards;
  - an undated edge stays NULL and is reported with its reason, never
    guessed.

Query-visible semantics change (dated rows feed the temporal split in the
predict bank), so the apply is gated by `helpers/misc/ontology_eval_gate.py`
over the frozen question set between a pre-change copy and the candidate.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.graph import hyper_dating as hd  # noqa: E402


def _dated(census: hd.DatingCensus) -> list[hd.Dating]:
    return [row for row in census.rows if row.dated]


def apply_dates(conn, census: hd.DatingCensus, *, dry_run: bool = True) -> dict[str, int]:
    """Write resolved dates for the dated edges; return the tallies.

    One transaction: the edge row and all its incidences get the same
    date, and only rows whose value actually differs are touched.
    """
    stats = {"edges": 0, "incidences": 0, "unchanged": 0}
    dated = _dated(census)
    if dry_run:
        for row in dated:
            stats["edges"] += 1
            stats["incidences"] += conn.execute(
                "SELECT COUNT(*) FROM hyper_incidences WHERE edge_id = ?",
                [row.edge_id],
            ).fetchone()[0]
        return stats
    with conn:
        for row in dated:
            iso = row.valid_from.isoformat()  # ty: ignore[missing-union-attribute]
            changed = conn.execute(
                "UPDATE hyper_edges SET valid_from = ? WHERE id = ? "
                "AND valid_from IS DISTINCT FROM ?",
                [iso, row.edge_id, iso],
            )
            if changed.rowcount == 0:
                stats["unchanged"] += 1
                continue
            stats["edges"] += 1
            stats["incidences"] += conn.execute(
                "UPDATE hyper_incidences SET valid_from = ? WHERE edge_id = ? "
                "AND valid_from IS DISTINCT FROM ?",
                [iso, row.edge_id, iso],
            ).rowcount
    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="Write the dates (default: dry-run).")
    p.add_argument(
        "--family",
        action="append",
        choices=list(hd.TARGET_FAMILIES),
        help="Limit to one family (repeatable); default all five.",
    )
    p.add_argument("--verbose", "-v", action="store_true", help="Print every edge.")
    p.add_argument("--vault", default="findata", help="Vault root (default findata).")
    p.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Store path.")
    args = p.parse_args(argv)
    conn = connect(args.db, read_only=not args.apply)
    try:
        families = tuple(args.family) if args.family else hd.TARGET_FAMILIES
        census = hd.collect(conn, families=families, vault=Path(args.vault))
        stats = apply_dates(conn, census, dry_run=not args.apply)
    finally:
        conn.close()
    print(hd.format_summary(census.summary()))
    mode = "[apply]" if args.apply else "[dry-run]"
    print(
        f"{mode} edges={stats['edges']} incidences={stats['incidences']} "
        f"unchanged={stats['unchanged']}"
    )
    if args.verbose:
        for row in census.rows:
            detail = row.source or row.reason or "?"
            print(f"  {row.edge_type}:{row.edge_id} {row.label} -> {row.valid_from} ({detail})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
