#!/usr/bin/env python3
"""Backfill sector labels for note-less companies (E5a exception lane).

Doctrine: a company's ``sector_classification`` is DERIVED from its note's
``sector/*`` tag (sync_tags E5a — notes are the single source of truth), and
sector membership is canonical in the ``sector`` hyperedge family
(``helpers/graph/sector_membership.py``). Exchange-seeded stubs
(``exchange_sync.seed_stubs``) carry neither a note nor a sector, so a stub
that later becomes an ``invested_in`` target is invisible to the per-sector
``assign-primary`` cuts (helpers/graph/scipy_matching.py
``s3_assign_primary_sector``) until it is labelled.

This lane labels those stubs from an explicit, evidence-carrying map file —
it never infers, and it never overwrites an authored label:

    python3 helpers/misc/backfill_sector_labels.py            # dry-run report
    python3 helpers/misc/backfill_sector_labels.py --apply    # write

Map rows: ``{"name", "ticker", "via", "vendor_sector", "vendor_industry",
"sector", "rationale"}``. ``via`` names the evidence class ('vendor' =
yfinance taxonomy for the entity's own ticker, 'attested' = curator-attested
with the evidence spelled out in ``rationale``). Every ``sector`` must be a
``CANONICAL_SECTORS`` member; unknown names and non-company entities block
the whole batch (never a partial apply).

Writes per row, in one transaction:
- ``put_sector_membership(..., preserve_source_ref=True)`` — canonical
  incidence; a roster's edge-level source_ref is not restamped by a bulk
  writer (same contract as sync_tags);
- ``entities.sector_classification`` + ``last_updated`` — ONLY where the
  column is NULL/empty (authored labels win; derive_indices.converge_industry
  contract).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core import jsonio  # noqa: E402
from helpers.core.db import DEFAULT_DB_PATH, connect, utc_now  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402
from helpers.graph.sector_membership import put_sector_membership  # noqa: E402
from helpers.validators.static_checks import CANONICAL_SECTORS  # noqa: E402

DEFAULT_MAP = _REPO_ROOT / "helpers" / "misc" / "sector_labels_backfill.json"


def load_map(path: Path) -> dict:
    payload = jsonio.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: no rows")
    return payload


def validate(rows: list[dict], entities: dict[str, tuple[str, str | None]]) -> list[str]:
    """Return blocking errors. ``entities`` maps name -> (entity_type, sector)."""
    errors: list[str] = []
    seen: set[str] = set()
    for row in rows:
        name = row.get("name")
        sector = row.get("sector")
        if not name:
            errors.append("row without name")
            continue
        if name in seen:
            errors.append(f"{name}: duplicate row")
        seen.add(name)
        if sector not in CANONICAL_SECTORS:
            errors.append(f"{name}: sector {sector!r} not in CANONICAL_SECTORS")
        hit = entities.get(name)
        if hit is None:
            errors.append(f"{name}: no entity row")
        elif hit[0] != "company":
            errors.append(f"{name}: entity_type {hit[0]!r} is not company")
    return errors


def _apply_column(conn, pairs: list[tuple[str, str]], stamp: str) -> int:
    """Fill ``entities.sector_classification`` only where it is NULL/empty."""
    if not pairs:
        return 0
    if not is_duckdb_conn(conn):
        cur = conn.cursor()
        cur.executemany(
            "UPDATE entities SET sector_classification = ?, last_updated = ? "
            "WHERE name = ? AND (sector_classification IS NULL OR sector_classification = '')",
            [(sector, stamp, name) for sector, name in pairs],
        )
        return max(cur.rowcount or 0, 0)

    import pyarrow as pa  # lazy: only the DuckDB research store needs it

    raw = getattr(conn, "raw", conn)
    rel = pa.table(
        {
            "canonical": [sector for sector, _ in pairs],
            "name": [name for _, name in pairs],
        }
    )
    raw.register("_backfill_sector_labels", rel)
    try:
        cur = conn.execute(
            "UPDATE entities SET sector_classification = s.canonical, last_updated = ? "
            "FROM _backfill_sector_labels s "
            "WHERE entities.name = s.name "
            "AND (entities.sector_classification IS NULL "
            "OR entities.sector_classification = '')",
            (stamp,),
        )
    finally:
        raw.unregister("_backfill_sector_labels")
    return max(cur.rowcount or 0, 0)


def run(map_path: Path, *, apply: bool, db_path: str) -> int:
    payload = load_map(map_path)
    rows: list[dict] = payload["rows"]
    source_ref: str = payload.get("source_ref") or "backfill:sector_labels"

    conn = connect(db_path)
    try:
        names = [r["name"] for r in rows if r.get("name")]
        found = {
            name: (etype, sector)
            for name, etype, sector in conn.execute(
                # one bound parameter carries the whole name list, so the
                # statement is a literal on either engine
                (
                    "SELECT name, entity_type, sector_classification FROM entities "
                    "WHERE list_contains(CAST(?::JSON AS VARCHAR[]), name)"
                    if is_duckdb_conn(conn)
                    else "SELECT name, entity_type, sector_classification FROM entities "
                    "WHERE name IN (SELECT value FROM json_each(?))"
                ),
                [jsonio.dumps(names)],
            ).fetchall()
        }
        errors = validate(rows, found)
        if errors:
            for err in errors:
                print(f"ERROR {err}", file=sys.stderr)
            return 1

        fill = [(r["sector"], r["name"]) for r in rows if not found[r["name"]][1]]
        keep = [(r["sector"], r["name"]) for r in rows if found[r["name"]][1]]
        print(
            f"map rows={len(rows)} fill={len(fill)} already-classified={len(keep)} "
            f"({payload.get('generated', 'undated')}, source_ref={source_ref})"
        )
        for sector, name in keep:
            print(f"  keep  {name}: already {found[name][1]!r} (map says {sector!r})")
        for sector, name in fill:
            print(f"  fill  {name} -> {sector}")
        if not apply:
            print("dry-run: nothing written (pass --apply)")
            return 0

        stamp = utc_now()
        with conn:
            added = 0
            for sector, name in fill:
                if put_sector_membership(
                    conn,
                    name,
                    sector,
                    source_ref=source_ref,
                    preserve_source_ref=True,
                ):
                    added += 1
            updated = _apply_column(conn, fill, stamp)
        print(
            f"applied: sector memberships +{added}, sector_classification {updated} row(s) filled"
        )
        return 0
    finally:
        conn.close()


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--map", type=Path, default=DEFAULT_MAP, help="curated label map (JSON)")
    p.add_argument("--db", default=str(DEFAULT_DB_PATH), help="research store path")
    p.add_argument("--apply", action="store_true", help="write (default: dry-run)")
    args = p.parse_args(argv)
    return run(args.map, apply=args.apply, db_path=args.db)


if __name__ == "__main__":
    raise SystemExit(_cli())
