#!/usr/bin/env python3
"""Seed the ``graph_analytics_contract`` served-universe table (graph_analytics_contract S1).

The routed centralities (closeness, harmonic, betweenness) used to derive
their served universe FROM the table they write to:
``SELECT DISTINCT entity_name FROM graph_analytics WHERE metric = ?``
(``scipy_bridge.contract_sources`` + the L1B lane's inline copy). The
definition equalling its own output froze the contract at an accumulated
1,732-name top-N union (2026-07-27 → 2026-10-16) — 8.6% of the live
20,044-node universe, growable only by luck.

This script materializes the contract ONCE from that legacy query, in
legacy query order (``seq`` — order is part of the contract,
``scipy_bridge.source_positions``), into a table whose FK to
``entities(name) ON DELETE/UPDATE CASCADE`` keeps the delete/rename
self-healing the self-read used to inherit implicitly. After seeding,
``contract_sources`` reads THIS table; ``graph_analytics`` rows become
pure cache. Day-one serving is byte-identical by construction: the seed
copies exactly what the legacy query returns, in the order it returns
it.

Dry-run default (house rule). ``--apply`` is idempotent
(``ON CONFLICT DO NOTHING``) and stamps schema v14 via
``ensure_db_meta``. Unseeded / pre-v14 stores need nothing:
``contract_sources`` falls back to the legacy self-read when the table
is absent or empty for the metric (restore-safe).

The inverse path is ``prune`` (``--prune-stranded``): a served name can
lose its last lane edge without the entity going away (a projection-rule
change — 2026-12-06, venue / country stars left the centrality
projection), so the FK cascade never fires and the lane raises on every
run. The stranded row leaves with its ``graph_analytics`` cache twin.

Growth is ``grow`` (``--grow``, 2026-12-06): each lane serves every
node of its own projection, so ``--grow`` adds each lane's serveable
names that the contract lacks, appended in sorted order after the last
existing ``seq`` (``origin`` ``'grow'``). ``--apply`` refuses while any
name is stranded — prune first (``--prune-stranded``; both flags
together prune, then grow).
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

# Repo root: helpers/maintenance/seed_analytics_contract.py -> parents[2].
# Must be on sys.path BEFORE the helpers.* imports below so the script
# works as a subprocess the same way it works under pytest. (House
# bootstrap, mirrors the rebuild_* scripts.)
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect, ensure_db_meta  # noqa: E402
from helpers.graph import l1_betweenness, scipy_bridge  # noqa: E402
from helpers.graph.l1_betweenness import BETWEENNESS_METRIC  # noqa: E402
from helpers.graph.scipy_bridge import (  # noqa: E402
    CLOSINESS_METRIC,
    HARMONIC_METRIC,
    contract_sources,
)

CONTRACT_DDL = """
CREATE TABLE IF NOT EXISTS graph_analytics_contract (
    metric      TEXT NOT NULL,
    entity_name TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    seq         INTEGER NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'seed',
    seeded_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (metric, entity_name)
)
"""

# The metrics the routed lanes serve — the only rows contract_sources
# consults. Anything else in graph_analytics (degree, pagerank, ...) is
# already full-universe and stays outside the contract concept.
SERVED_METRICS = (CLOSINESS_METRIC, HARMONIC_METRIC, BETWEENNESS_METRIC)


def _legacy_contract(con, metric: str) -> list[str]:
    """The pre-S1 definition, verbatim — the seed's source of truth and the
    reader's fallback."""
    return [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT entity_name FROM graph_analytics WHERE metric = ?",
            (metric,),
        ).fetchall()
    ]


def _contract_seeded(con) -> bool:
    """True when the contract table exists (it may still be empty)."""
    try:
        con.execute("SELECT 1 FROM graph_analytics_contract LIMIT 1").fetchall()
    except sqlite3.OperationalError:  # table absent: fresh / pre-v14 restore
        return False
    return True


def lane_projection_names(
    db_path: str | Path = DEFAULT_DB_PATH,
) -> dict[str, frozenset[str]]:
    """The names each routed lane can serve: its projection's endpoints.

    These ARE the lanes' own loaders, so a name missing here is exactly a
    name ``scipy_bridge.source_positions`` / the L1B lane raises
    ``KeyError`` on.
    """
    _, scipy_names = scipy_bridge.load_centrality_projection(db_path)
    fold_names, _ = l1_betweenness.load_projection(db_path)
    return {
        CLOSINESS_METRIC: frozenset(scipy_names),
        HARMONIC_METRIC: frozenset(scipy_names),
        BETWEENNESS_METRIC: frozenset(fold_names),
    }


def seed(
    db_path: str | Path = DEFAULT_DB_PATH, *, apply: bool = False
) -> dict[str, tuple[int, int]]:
    """Seed (or, dry-run, only measure) the contract table.

    Returns ``{metric: (legacy_count, contract_rows)}`` — for ``apply``
    the second figure is the table's row count post-insert (so an
    idempotent re-run shows identical numbers, proving parity held).
    """
    con = connect(db_path)
    try:
        report: dict[str, tuple[int, int]] = {}
        if not apply:
            for metric in SERVED_METRICS:
                names = _legacy_contract(con, metric)
                report[metric] = (len(names), len(names))
                print(f"[dry-run] {metric}: would seed {len(names)} contract rows")
            print("[dry-run] nothing written — pass --apply to materialize")
            return report

        con.execute(CONTRACT_DDL)
        inserted = 0
        for metric in SERVED_METRICS:
            names = _legacy_contract(con, metric)
            before = con.execute(
                "SELECT COUNT(*) FROM graph_analytics_contract WHERE metric = ?",
                (metric,),
            ).fetchone()[0]
            con.executemany(
                "INSERT INTO graph_analytics_contract (metric, entity_name, seq, origin) "
                "VALUES (?, ?, ?, 'seed') ON CONFLICT (metric, entity_name) DO NOTHING",
                ((metric, name, seq) for seq, name in enumerate(names)),
            )
            after = con.execute(
                "SELECT COUNT(*) FROM graph_analytics_contract WHERE metric = ?",
                (metric,),
            ).fetchone()[0]
            inserted += after - before
            report[metric] = (len(names), after)
            print(
                f"{metric}: legacy {len(names)} rows → contract table {after} "
                f"(+{after - before} this run)"
            )
        # Stamp v14 (idempotent): the DDL above is the schema delta; this
        # also refreshes the db_meta.schema_version mirror.
        ensure_db_meta(con)
        con.commit()
        print(
            f"seeded graph_analytics_contract ({inserted} new rows total)"
            if inserted
            else "contract table already current"
        )
        return report
    finally:
        con.close()


def prune(db_path: str | Path = DEFAULT_DB_PATH, *, apply: bool = False) -> dict[str, list[str]]:
    """Drop served-contract names that no longer have an edge in their lane.

    A stranded name is not slow to serve — it is unservable: the lane
    raises ``KeyError`` on EVERY run, for every entity, until the row
    goes. The ``graph_analytics`` cache twin goes with it: UPSERT never
    deletes, and in an unseeded store that cache row IS the contract, so
    leaving it would strand the lane again. Entities and their edges are
    untouched.

    Returns ``{metric: [stranded name, ...]}`` in contract order — the
    rows deleted (dry-run: the rows that would be deleted). A re-run is a
    no-op; a pruned name returns only through ``seed``, once it has a
    cache row and a lane edge again.
    """
    serveable = lane_projection_names(db_path)
    # Every read happens on read-only connections, and they are all CLOSED
    # before the write connection opens: DuckDB refuses a second
    # configuration — the read_only flag included — for a file it already
    # has open in this process (the live apply died in contract_sources
    # on 2026-12-06 until this moved above the connect).
    report = {
        metric: [n for n in contract_sources(db_path, metric=metric) if n not in serveable[metric]]
        for metric in SERVED_METRICS
    }
    con = connect(db_path, read_only=not apply)
    try:
        seeded = _contract_seeded(con)
        for metric in SERVED_METRICS:
            stranded = report[metric]
            cached = {
                r[0]
                for r in con.execute(
                    "SELECT entity_name FROM graph_analytics WHERE metric = ?",
                    (metric,),
                ).fetchall()
            }
            n_cache = sum(n in cached for n in stranded)
            shown = ", ".join(stranded[:8]) + ("…" if len(stranded) > 8 else "")
            verb = "pruned" if apply else "stranded"
            print(f"{metric}: {verb} {len(stranded)} contract rows ({n_cache} cache rows)")
            if shown:
                print(f"    {shown}")
            if apply and stranded:
                con.executemany(
                    "DELETE FROM graph_analytics WHERE metric = ? AND entity_name = ?",
                    ((metric, n) for n in stranded),
                )
                if seeded:
                    con.executemany(
                        "DELETE FROM graph_analytics_contract WHERE metric = ? AND entity_name = ?",
                        ((metric, n) for n in stranded),
                    )
        if apply:
            con.commit()
        else:
            print("[dry-run] nothing written — pass --apply to prune")
        return report
    finally:
        con.close()


def grow(db_path: str | Path = DEFAULT_DB_PATH, *, apply: bool = False) -> dict[str, list[str]]:
    """Add every serveable name the contract lacks.

    Returns ``{metric: [name, ...]}`` — the names added (dry-run: the
    names that would be added), sorted. Existing rows are not touched:
    the new names take ``seq`` after the metric's last row, so a seeded
    name keeps its position and its served value. ``apply`` raises
    ``SystemExit`` while the contract holds a name its lane cannot serve —
    that row fails the lane before any of this matters (``prune``).
    """
    serveable = lane_projection_names(db_path)
    # All reads on read-only connections, closed before the writer opens
    # (same-config law — see prune).
    current = {metric: contract_sources(db_path, metric=metric) for metric in SERVED_METRICS}
    report = {
        metric: sorted(serveable[metric].difference(current[metric])) for metric in SERVED_METRICS
    }
    stranded = {
        metric: [n for n in current[metric] if n not in serveable[metric]]
        for metric in SERVED_METRICS
    }
    con = connect(db_path, read_only=not apply)
    try:
        for metric in SERVED_METRICS:
            print(
                f"{metric}: {'grown' if apply else 'to grow'} {len(report[metric])} contract rows "
                f"(served {len(current[metric])} before)"
            )
        if apply and any(stranded.values()):
            raise SystemExit(
                "refusing to grow: the contract holds stranded names "
                f"({ {m: len(n) for m, n in stranded.items() if n} }) — the lanes raise on them; "
                "run --prune-stranded --apply first (or pass both flags)"
            )
        if not apply:
            if any(stranded.values()):
                print("[note] stranded names present: --apply will refuse until --prune-stranded")
            print("[dry-run] nothing written — pass --apply to grow")
            return report
        if not _contract_seeded(con):
            # DuckDB's parser rejects the CASCADE forms in the FK clause, so
            # the DDL only ever runs on a store that has no table yet.
            con.execute(CONTRACT_DDL)
        known = {r[0] for r in con.execute("SELECT name FROM entities").fetchall()}
        for metric in SERVED_METRICS:
            names = [n for n in report[metric] if n in known]
            skipped = len(report[metric]) - len(names)
            if (
                not _contract_seeded(con)
                or not con.execute(
                    "SELECT 1 FROM graph_analytics_contract WHERE metric = ? LIMIT 1", (metric,)
                ).fetchone()
            ):
                # unseeded store (or metric): the legacy self-read IS the
                # contract — materialize it first so seq starts from it
                con.executemany(
                    "INSERT INTO graph_analytics_contract (metric, entity_name, seq, origin) "
                    "VALUES (?, ?, ?, 'seed') ON CONFLICT (metric, entity_name) DO NOTHING",
                    ((metric, n, i) for i, n in enumerate(current[metric])),
                )
            start = con.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM graph_analytics_contract WHERE metric = ?",
                (metric,),
            ).fetchone()[0]
            con.executemany(
                "INSERT INTO graph_analytics_contract (metric, entity_name, seq, origin) "
                "VALUES (?, ?, ?, 'grow')",
                ((metric, n, start + i) for i, n in enumerate(names)),
            )
            report[metric] = names
            print(
                f"{metric}: +{len(names)} rows (seq {start}..{start + len(names) - 1}, origin grow)"
                + (f", {skipped} skipped: no entities row" if skipped else "")
            )
        ensure_db_meta(con)
        con.commit()
        return report
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="research store path")
    parser.add_argument("--apply", action="store_true", help="write (default: dry-run)")
    parser.add_argument(
        "--prune-stranded",
        action="store_true",
        help="drop contract names with no edge left in their lane (default: dry-run)",
    )
    parser.add_argument(
        "--grow",
        action="store_true",
        help="add every lane-serveable name the contract lacks (default: dry-run)",
    )
    args = parser.parse_args(argv)
    if args.grow:
        if args.prune_stranded:
            prune(args.db, apply=args.apply)
        added = grow(args.db, apply=args.apply)
        total = sum(len(names) for names in added.values())
        print(
            f"\n{total} contract rows {'added' if args.apply else 'to add'} across {len(added)} served metrics"
        )
        return 0
    if args.prune_stranded:
        stranded = prune(args.db, apply=args.apply)
        total = sum(len(names) for names in stranded.values())
        print(f"\n{total} stranded contract rows across {len(stranded)} served metrics")
        return 0
    report = seed(args.db, apply=args.apply)
    total = sum(legacy for legacy, _ in report.values())
    print(f"\n{total} contract rows across {len(report)} served metrics")
    return 0


if __name__ == "__main__":
    sys.exit(main())
