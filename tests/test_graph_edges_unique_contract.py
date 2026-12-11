"""E3 contract teeth: graph_edges UNIQUE(source, target, edge_type) (S1b).

The 2026-11-21 DuckDB cutover rebuilt graph_edges WITHOUT the UNIQUE that
the sqlite-era DDL declared, and every writer relying on the
one-interval-per-triple contract degraded: ON CONFLICT upserts crash with a
BinderException, INSERT OR IGNORE duplicates on rerun. The regression
shipped because the writer tests exercise the sqlite lane only, whose
fixture DDL declares the constraint by hand.

These tests clone the LIVE post-cutover shape (PRIMARY KEY(id) + agent_id
FK, NO UNIQUE — byte-matched to duckdb_tables().sql on memory/research.
duckdb, 2026-12-02) and pin both directions:

  under the restored contract (ensure_graph_edges_unique):
    - apply_candidates rerun upserts in place (idempotent);
    - _insert_edge_batch_duckdb rerun inserts nothing (OR IGNORE skips);
    - ids, the id sequence, the agent_id FK and the secondary indexes
      survive the rebuild;
  without the contract (pre-migration shape — the mutation tooth):
    - apply_candidates raises duckdb.BinderException;
    - _insert_edge_batch_duckdb duplicates rows.

A fixture that declared the UNIQUE by hand would pass both halves and
prove nothing: deleting the UNIQUE line from
helpers/maintenance/ensure_graph_edges_unique.GRAPH_EDGES_CONTRACT_DDL must
turn this file red.
"""

from __future__ import annotations

import duckdb
import pytest

from helpers.core import db_engine
from helpers.graph.extract_relations import Edge, _insert_edge_batch_duckdb
from helpers.maintenance.ensure_graph_edges_unique import (
    ensure_graph_edges_unique,
    unique_present,
)
from helpers.maintenance.shareholding_sync import apply_candidates

# --- live post-cutover DDL (pre-migration shape) -------------------------- #

PROVENANCE_AGENTS_DDL = """CREATE TABLE provenance_agents(agent_id VARCHAR, "name" VARCHAR NOT NULL,
    "version" VARCHAR NOT NULL, repo_ref VARCHAR, script VARCHAR, command VARCHAR,
    as_of VARCHAR NOT NULL, PRIMARY KEY(agent_id))"""

ENTITIES_DDL = """CREATE TABLE entities (name VARCHAR PRIMARY KEY,
    entity_type VARCHAR NOT NULL, normalized_name VARCHAR, file_path VARCHAR)"""

# Byte-matched to the live store: NO UNIQUE(source, target, edge_type).
GRAPH_EDGES_PRE_DDL = """CREATE TABLE graph_edges(id BIGINT DEFAULT(nextval('graph_edges_id_seq')),
    "source" VARCHAR NOT NULL, "target" VARCHAR NOT NULL, edge_type VARCHAR NOT NULL,
    weight DOUBLE DEFAULT(1.0) NOT NULL, properties VARIANT DEFAULT('{}') NOT NULL,
    valid_from DATE, valid_to DATE, source_ref VARCHAR NOT NULL,
    "symmetric" BIGINT DEFAULT(0) NOT NULL,
    created_at TIMESTAMP DEFAULT(CURRENT_TIMESTAMP) NOT NULL,
    agent_id VARCHAR, source_tier VARCHAR, PRIMARY KEY(id),
    FOREIGN KEY (agent_id) REFERENCES provenance_agents(agent_id))"""


def make_cands() -> list[dict]:
    """Company-kind holders (registry rows) — the resolver path is skipped."""
    return [
        {
            "holder": "TSF Investments",
            "holder_norm": "TSF_INVESTMENTS",
            "holder_kind": "company",
            "target": "Wheels India",
            "category": "Promoters",
            "stake_pct": 51.0,
            "shares": 5_100_000,
            "voting_pct": 51.0,
            "pledged": 0.0,
            "filing_id": "F1",
            "valid_from": "2026-09-30",
        },
        {
            "holder": "Acme Holdings",
            "holder_norm": "ACME_HOLDINGS",
            "holder_kind": "company",
            "target": "Wheels India",
            "category": "Promoters",
            "stake_pct": 12.5,
            "shares": 1_250_000,
            "voting_pct": 12.5,
            "pledged": 0.0,
            "filing_id": "F1",
            "valid_from": "2026-09-30",
        },
    ]


NORM_TO_NAME = {
    "TSF_INVESTMENTS": "TSF Investments",
    "ACME_HOLDINGS": "Acme Holdings",
}


@pytest.fixture()
def pre_store():
    """Live-shape store: provenance_agents + entities + pre-migration graph_edges.

    The writers run `with conn:` blocks — a RAW duckdb connection's
    __exit__ CLOSES it (ConnectionException "Connection already closed!",
    the derive_hyperedges incident in db_engine.py:318-320), so the fixture
    goes through the house _DuckDBConn proxy like every production caller.
    """
    con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
    con.execute("CREATE SEQUENCE graph_edges_id_seq START 1")
    con.execute(PROVENANCE_AGENTS_DDL)
    con.execute(ENTITIES_DDL)
    con.execute(GRAPH_EDGES_PRE_DDL)
    con.execute(
        "INSERT INTO entities VALUES ('Wheels India', 'company', 'WHEELS_INDIA', NULL), "
        "('TSF Investments', 'company', 'TSF_INVESTMENTS', NULL), "
        "('Acme Holdings', 'company', 'ACME_HOLDINGS', NULL)"
    )
    con.execute(
        "INSERT INTO provenance_agents VALUES ('test-agent', 'test', '1', NULL, NULL, NULL, '2026-12-02')"
    )
    return con


# --- migration ------------------------------------------------------------ #


def test_ensure_rebuilds_and_preserves(pre_store):
    con = pre_store
    # Seed one agent-attributed edge on the pre-migration shape.
    con.execute(
        "INSERT INTO graph_edges (source, target, edge_type, agent_id, source_ref) "
        "VALUES ('X', 'Y', 'related', 'test-agent', 't:0')"
    )
    id_before = con.execute("SELECT id FROM graph_edges").fetchone()[0]
    assert not unique_present(con)

    assert ensure_graph_edges_unique(con) is True
    assert unique_present(con)
    # Idempotent.
    assert ensure_graph_edges_unique(con) is False

    rows = con.execute("SELECT id, source, target, edge_type, agent_id FROM graph_edges").fetchall()
    assert rows == [(id_before, "X", "Y", "related", "test-agent")]  # row + id + FK value kept
    # Sequence still drives the PK default after the swap.
    con.execute(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
        "VALUES ('A', 'B', 'related', 't:2')"
    )
    assert (
        con.execute("SELECT count(*) FROM graph_edges WHERE id > ?", [id_before]).fetchone()[0] == 1
    )
    # Secondary indexes recreated.
    idx = {
        r[0]
        for r in con.execute(
            "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'graph_edges'"
        ).fetchall()
    }
    assert {"ge_type_idx", "ge_source_idx", "ge_target_idx", "ge_valid_idx"} <= idx


def test_apply_candidates_upserts_idempotently_under_contract(pre_store):
    con = pre_store
    assert ensure_graph_edges_unique(con) is True
    cands = make_cands()
    _n_new, _fresh, written = apply_candidates(con, cands, NORM_TO_NAME, dry_run=False)
    assert written == 2
    # Rerun: no new rows, upsert in place.
    _n_new, fresh, written = apply_candidates(con, cands, NORM_TO_NAME, dry_run=False)
    assert (fresh, written) == (0, 2)
    assert con.execute("SELECT count(*) FROM graph_edges").fetchone()[0] == 2
    # A newer filing upserts the pair: latest stake wins, valid_to re-opened.
    cands[0]["stake_pct"] = 49.0
    cands[0]["filing_id"] = "F2"
    apply_candidates(con, cands, NORM_TO_NAME, dry_run=False)
    row = con.execute(
        "SELECT weight, valid_to, json_extract_string(properties, '$.filing_id') "
        "FROM graph_edges WHERE source = 'TSF Investments'"
    ).fetchone()
    assert row[0] == 49.0 and row[1] is None and row[2] == "F2"


def test_apply_candidates_crashes_without_contract(pre_store):
    # Pre-migration shape: the ON CONFLICT target binds to nothing.
    with pytest.raises(duckdb.BinderException):
        apply_candidates(pre_store, make_cands(), NORM_TO_NAME, dry_run=False)


# --- edge-writer lane ------------------------------------------------------ #


def test_edge_batch_skips_duplicates_under_contract(pre_store):
    con = pre_store
    assert ensure_graph_edges_unique(con) is True
    edges = [Edge(source="A", target="B", edge_type="related", source_ref="t:1")]
    assert _insert_edge_batch_duckdb(con, edges)[0] == 1  # inserted
    assert _insert_edge_batch_duckdb(con, edges)[0] == 0  # OR IGNORE skips
    assert con.execute("SELECT count(*) FROM graph_edges").fetchone()[0] == 1


def test_edge_batch_duplicates_pre_contract(pre_store):
    # The corruption shape on the live store before the migration: rerun
    # silently duplicates. Kept as the mutation tooth — a hand-declared
    # UNIQUE fixture would make this test (and the bug) invisible.
    edges = [Edge(source="A", target="B", edge_type="related", source_ref="t:1")]
    assert _insert_edge_batch_duckdb(pre_store, edges)[0] == 1
    assert _insert_edge_batch_duckdb(pre_store, edges)[0] == 1
    assert pre_store.execute("SELECT count(*) FROM graph_edges").fetchone()[0] == 2
