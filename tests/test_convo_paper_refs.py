"""
Tests for convo_query --paper (run_memory.convo_paper_refs -> convo_search).
Hermetic: tmp convo_search + tmp run_memory DuckDB files.
"""

import json

import duckdb
import pytest

from helpers.maintenance import rebuild_run_memory as rrm
from helpers.misc import convo_query as cq


pytestmark = [pytest.mark.integration]


@pytest.fixture
def stores(tmp_path):
    convo_db = tmp_path / "convo_search.duckdb"
    con = duckdb.connect(str(convo_db))
    con.execute(
        "CREATE TABLE convo_search (harness VARCHAR, session_id VARCHAR, part_id VARCHAR, "
        "file_path VARCHAR, row_no BIGINT, ts TIMESTAMP, role VARCHAR, agent VARCHAR, "
        "model VARCHAR, part_type VARCHAR, text VARCHAR, text_len BIGINT, snippet VARCHAR, "
        "provenance VARCHAR)"
    )
    con.execute(
        "INSERT INTO convo_search VALUES "
        "('opencode', 's1', 'p1', 'memory/data/harness/opencode/conversations/s1.parquet', 0, "
        "TIMESTAMP '2026-12-01 10:00:00', 'user', '', 'model-a', 'text', "
        "'We read arXiv:2506.06962 and discuss caching.', 48, "
        "'We read arXiv:2506.06962 and discuss caching.', 'opencode:live')"
    )
    con.close()

    run_db = tmp_path / "run_memory.duckdb"
    rcon = rrm.connect_run_memory_db(run_db)
    try:
        rcon.execute(rrm.CONVO_PAPER_REFS_DDL)
        rcon.execute(
            "INSERT INTO convo_paper_refs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "opencode",
                "p1",
                "s1",
                "m1",
                "2026-12-01 10:00:00",
                "user",
                "arxiv",
                "2506.06962",
                "arxiv:2506.06962",
                "We read arXiv:2506.06962 and discuss caching.",
                "resolved",
            ),
        )
    finally:
        rcon.close()
    return convo_db, run_db


def test_paper_results_matches_ref(stores):
    convo_db, run_db = stores
    con = cq.connect(convo_db)
    try:
        out = cq.paper_results(
            con,
            "arXiv:2506.06962",
            limit=5,
            db_path=run_db,
        )
        assert out["mode"] == "paper_refs"
        assert len(out["results"]) == 1
        r = out["results"][0]
        assert r["pointer"] == "memory/data/harness/opencode/conversations/s1.parquet:p1"
        assert r["role"] == "user"
        assert r["harness"] == "opencode"
    finally:
        con.close()


def test_paper_results_unknown_paper_empty(stores):
    convo_db, run_db = stores
    con = cq.connect(convo_db)
    try:
        assert cq.paper_results(con, "arXiv:9999.99999", db_path=run_db)["results"] == []
    finally:
        con.close()


def test_convo_query_cli_paper_without_query(stores, capsys):
    convo_db, run_db = stores
    rc = cq.main(
        [
            "--paper",
            "arXiv:2506.06962",
            "--db",
            str(convo_db),
            "--run-memory-db",
            str(run_db),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "paper_refs"
    assert payload["results"][0]["session_id"] == "s1"
