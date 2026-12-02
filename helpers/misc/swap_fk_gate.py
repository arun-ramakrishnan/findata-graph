#!/usr/bin/env python3
"""swap_fk_gate.py — advisory gate leg: FK-orphan check on the research store.

Post-cutover (S6, 2026-11-21) the canonical research store is DuckDB
(memory/research.duckdb); a store that is already DuckDB needs no
sqlite_scanner conversion. The pre-cutover converted-copy lanes
(explicit converted copy construction, $SWAP_CONVERTED_DUCKDB, scratch
cache rebuild via sqlite_scanner) were retired 2026-12-02 — there is no
SQLite source to convert. Pass an explicit 'store' to scan a specific
DuckDB file instead of the canonical.

Advisory convention (perf-smoke): always exits 0; findings show up in
the gate report, not the exit code. No writes.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
CANONICAL = REPO / "memory" / "research.duckdb"

sys.path.insert(0, str(REPO))
from helpers.misc.swap_fk_integrity import scan_orphans  # noqa: E402

EXPLICIT = "explicit"
CANONICAL_DIRECT = "canonical-direct"


def _select_store(explicit: str | None) -> tuple[Path, str]:
    if explicit:
        return Path(explicit), EXPLICIT
    if CANONICAL.exists():
        return CANONICAL, CANONICAL_DIRECT
    raise FileNotFoundError(f"no canonical research store: {CANONICAL}")


def main(argv: list[str] | None = None) -> int:
    import argparse

    import duckdb  # local: only needed on the check path

    from helpers.core.duckdb_shared import memory_cap_config

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "store",
        nargs="?",
        default=None,
        help="explicit DuckDB store to check (default: canonical research.duckdb)",
    )
    args = ap.parse_args(argv)

    try:
        store, provenance = _select_store(args.store)
    except Exception as e:  # noqa: BLE001 - advisory leg, report and stay green
        print(f"swap-fk-gate: status=error ({e})")
        return 0

    con = duckdb.connect(str(store), read_only=True, **memory_cap_config())
    try:
        findings, checked = scan_orphans(con)
    finally:
        con.close()

    tag = f"{store} ({provenance})"
    if findings:
        print(f"swap-fk-gate: ORPHANS={len(findings)} store={tag} edges={checked}")
        for f in findings:
            print("   ", f)
    else:
        print(f"swap-fk-gate: orphans=0 store={tag} edges={checked}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
