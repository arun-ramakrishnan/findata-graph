#!/usr/bin/env python3
"""Restore the UNIQUE(source, target, edge_type) contract on graph_edges.

The DuckDB cutover rebuild produced the live ``graph_edges`` with
PRIMARY KEY(id) + agent_id FK only — the sqlite-era UNIQUE(source, target,
edge_type) never survived. Every writer that relies on the one-interval-per-
triple contract degrades against that shape: ``ON CONFLICT(source, target,
edge_type)`` upserts raise ``BinderException`` (shareholding_sync.
apply_candidates, related_party_sync) and ``INSERT OR IGNORE`` degenerates to
plain INSERT, silently duplicating rows on rerun (extract_relations.
_insert_edge_batch_duckdb and the OR-IGNORE family). Range review finding E3;
proposal doc/improvements/archive/database/range_4b6f5091_review_remediation.md S1
(operator ruling 2026-12-02: restore the constraint, not writer workarounds).

Idempotent maint-time ensure: no-op when the constraint is present; when
absent, verifies preconditions (no duplicate triples, no dangling agent_id,
column set matches the expected schema) and rebuilds the table in ONE
transaction — ids, defaults, the id sequence, the agent_id FK and the three
secondary indexes are all preserved. Known collateral drift from the cutover,
NOT restored here (behavioral scope of S1 is the UNIQUE only): the
source/target → entities(name) FKs and the CHECK (source != target) /
json_valid(properties) CHECKs of the sqlite-era DDL are still absent.

SQLite rollback stores are check-only: their DDL always declared the UNIQUE,
so a missing constraint there means a hand-mangled store — reported, never
rebuilt.

Usage:
    .venv/bin/python3 -m helpers.maintenance.ensure_graph_edges_unique [--db PATH]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db_engine import is_duckdb_conn  # noqa: E402

# (name, type, nullable) in column_index order — the live schema as of the
# 2026-12 cutover rebuild. The rebuild aborts if the store's column set
# drifts from this, so a future schema evolution cannot be silently
# clobbered by a stale copy of this migration.
EXPECTED_COLUMNS: list[tuple[str, str, bool]] = [
    ("id", "BIGINT", False),
    ("source", "VARCHAR", False),
    ("target", "VARCHAR", False),
    ("edge_type", "VARCHAR", False),
    ("weight", "DOUBLE", False),
    ("properties", "VARIANT", False),
    ("valid_from", "DATE", True),
    ("valid_to", "DATE", True),
    ("source_ref", "VARCHAR", False),
    ("symmetric", "BIGINT", False),
    ("created_at", "TIMESTAMP", False),
    ("agent_id", "VARCHAR", True),
    ("source_tier", "VARCHAR", True),
]

_INSERT_COLUMNS = ", ".join(f'"{name}"' for name, _t, _n in EXPECTED_COLUMNS)

# The contract DDL: live schema + UNIQUE(source, target, edge_type). The
# sequence and agent_id FK are carried over verbatim; secondary indexes are
# recreated by _REBUILD_INDEXES after the swap.
GRAPH_EDGES_CONTRACT_DDL = """
CREATE TABLE {new_name} (
    id          BIGINT PRIMARY KEY DEFAULT nextval('graph_edges_id_seq'),
    source      VARCHAR NOT NULL,
    target      VARCHAR NOT NULL,
    edge_type   VARCHAR NOT NULL,
    weight      DOUBLE NOT NULL DEFAULT 1.0,
    properties  VARIANT NOT NULL DEFAULT '{{}}',
    valid_from  DATE,
    valid_to    DATE,
    source_ref  VARCHAR NOT NULL,
    "symmetric" BIGINT NOT NULL DEFAULT 0,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    agent_id    VARCHAR REFERENCES provenance_agents(agent_id),
    source_tier VARCHAR,
    UNIQUE(source, target, edge_type)
);
"""

_REBUILD_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ge_type_idx   ON graph_edges(edge_type);",
    "CREATE INDEX IF NOT EXISTS ge_source_idx ON graph_edges(source);",
    "CREATE INDEX IF NOT EXISTS ge_target_idx ON graph_edges(target);",
    "CREATE INDEX IF NOT EXISTS ge_valid_idx  ON graph_edges(valid_from, valid_to);",
]

_DROP_INDEXES = [
    "DROP INDEX IF EXISTS ge_type_idx;",
    "DROP INDEX IF EXISTS ge_source_idx;",
    "DROP INDEX IF EXISTS ge_target_idx;",
    "DROP INDEX IF EXISTS ge_valid_idx;",
]


def unique_present(con) -> bool:
    """True when graph_edges carries a UNIQUE constraint on the triple.

    duckdb_constraints() on the canonical engine; PRAGMA index_list on the
    sqlite rollback store. Engine-specific introspection throughout — the
    information_schema family has the cross-catalog ghosting bug (review
    finding F1) and must not be used here.
    """
    if is_duckdb_conn(con):
        rows = con.execute(
            "SELECT constraint_text FROM duckdb_constraints() "
            "WHERE table_name = 'graph_edges' AND constraint_type = 'UNIQUE'"
        ).fetchall()
        for (text,) in rows:
            cols = [c.strip().strip('"').lower() for c in text.split("(")[1].rstrip(")").split(",")]
            if cols == ["source", "target", "edge_type"]:
                return True
        return False
    for row in con.execute("PRAGMA index_list('graph_edges')").fetchall():
        # sqlite3 index_list: (seq, name, unique, origin, partial)
        if not row[2]:
            continue
        cols = [r[2] for r in con.execute(f"PRAGMA index_info('{row[1]}')").fetchall()]
        if [c.lower() for c in cols] == ["source", "target", "edge_type"]:
            return True
    return False


def _preconditions(con) -> None:
    """Abort loudly when the store is not safely rebuildable."""
    dups = con.execute(
        "SELECT source, target, edge_type, count(*) AS n FROM graph_edges "
        "GROUP BY source, target, edge_type HAVING count(*) > 1 "
        "ORDER BY n DESC LIMIT 5"
    ).fetchall()
    if dups:
        detail = "; ".join(f"{s}->{t} ({et}) x{n}" for s, t, et, n in dups)
        raise SystemExit(
            "graph_edges already holds duplicate (source, target, edge_type) "
            f"groups — dedupe before restoring the constraint: {detail}"
        )
    orphans = con.execute(
        "SELECT count(*) FROM graph_edges g LEFT JOIN provenance_agents pa "
        "ON g.agent_id = pa.agent_id "
        "WHERE g.agent_id IS NOT NULL AND pa.agent_id IS NULL"
    ).fetchone()[0]
    if orphans:
        raise SystemExit(
            f"{orphans} graph_edges rows reference unknown provenance_agents "
            "rows — the agent_id FK would fail the rebuild. Fix the orphans "
            "first (set NULL or register the agent)."
        )
    # PRAGMA table_info, not duckdb_columns(): the latter's is_nullable
    # reports inverted polarity for NOT NULL/PK columns (live-verified
    # 2026-12-02). table_info.notnull=1 maps straight onto NOT NULL.
    cols = [
        (name, dtype, not bool(notnull))
        for _cid, name, dtype, notnull, _dflt, _pk in con.execute(
            "PRAGMA table_info('graph_edges')"
        ).fetchall()
    ]
    if cols != EXPECTED_COLUMNS:
        raise SystemExit(
            "graph_edges column set drifted from the schema this migration "
            f"knows:\n  expected {EXPECTED_COLUMNS}\n  found    {cols}\n"
            "Update EXPECTED_COLUMNS + the contract DDL together."
        )


def ensure_graph_edges_unique(con) -> bool:
    """Rebuild graph_edges with the UNIQUE contract if missing; return True if rebuilt.

    Idempotent: returns False (and touches nothing) when the constraint is
    already present. DuckDB only — sqlite stores are check-only by contract.
    """
    if not is_duckdb_conn(con):
        raise SystemExit(
            "sqlite rollback store: UNIQUE missing means a hand-mangled "
            "schema (the sqlite DDL always declared it) — migrate manually, "
            "this tool refuses to rebuild sqlite stores."
        )
    if unique_present(con):
        return False
    _preconditions(con)
    n_before = con.execute("SELECT count(*) FROM graph_edges").fetchone()[0]
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(GRAPH_EDGES_CONTRACT_DDL.format(new_name="graph_edges_rebuild"))
        con.execute(
            f"INSERT INTO graph_edges_rebuild ({_INSERT_COLUMNS}) "  # noqa: S608  # column list is the module-constant schema above
            f"SELECT {_INSERT_COLUMNS} FROM graph_edges"
        )
        for stmt in _DROP_INDEXES:
            con.execute(stmt)
        con.execute("DROP TABLE graph_edges")
        con.execute("ALTER TABLE graph_edges_rebuild RENAME TO graph_edges")
        for stmt in _REBUILD_INDEXES:
            con.execute(stmt)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    # Post-verify: row count preserved, contract live.
    if con.execute("SELECT count(*) FROM graph_edges").fetchone()[0] != n_before:
        raise SystemExit("rebuild committed but the graph_edges row count changed?!")
    if not unique_present(con):
        raise SystemExit("rebuild committed but UNIQUE(source, target, edge_type) not visible?!")
    from helpers.core.db import bump_generation  # noqa: PLC0415  # lazy: db imports db_engine

    bump_generation(con)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", help="duckdb path (default: the canonical store via connect())")
    args = ap.parse_args(argv)
    if args.db:
        import duckdb  # noqa: PLC0415

        from helpers.core.duckdb_shared import assert_not_served  # noqa: PLC0415
        from helpers.core.duckdb_shared import memory_cap_config  # noqa: PLC0415

        # DDL on a served store would split-brain it: the server keeps
        # serving the old inode after the swap-replace.
        assert_not_served(args.db)
        con = duckdb.connect(args.db, **memory_cap_config())
        label = args.db
    else:
        from helpers.core.db import connect  # noqa: PLC0415

        con = connect()
        label = "canonical store"
    if unique_present(con):
        print(f"graph_edges on {label}: UNIQUE(source, target, edge_type) already present")
        return 0
    ensure_graph_edges_unique(con)
    row = con.execute("SELECT count(*) FROM graph_edges").fetchone()
    n = row[0] if row is not None else 0
    print(
        f"graph_edges on {label}: rebuilt with UNIQUE(source, target, edge_type); {n} rows preserved"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
