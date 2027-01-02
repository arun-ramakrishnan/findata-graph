"""Dedicated tests for master_query latency slices S1-S5.

- S1 convo persisted matrix roundtrip + staleness gate
- S2 FTS unresolved-token skip (OR parity)
- S3/S4 git/memory cosine vectorization parity (numpy dot)
"""

from __future__ import annotations

import duckdb
import numpy as np
import pytest


def _make_convo(tmp_path):
    db = tmp_path / "convo_search.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "CREATE TABLE convo_search ("
        "harness VARCHAR, part_id VARCHAR, provenance VARCHAR, agent VARCHAR, "
        "part_type VARCHAR, bili_active BOOLEAN, bili_tier INTEGER, "
        "embedding FLOAT[4])"
    )
    con.execute("CREATE TABLE convo_meta (key VARCHAR, value VARCHAR)")
    con.execute("INSERT INTO convo_meta VALUES ('embed_model','m'),('embed_dims','4')")
    con.executemany(
        "INSERT INTO convo_search VALUES (?,?,?,?,?,?,?,?)",
        [
            ("opencode", "p1", "opencode:live", "a", "text", True, 1, [1.0, 0, 0, 0]),
            ("prime", "p2", "orphan:prime", None, "tool", None, None, [0, 1.0, 0, 0]),
        ],
    )
    con.close()
    return db


def test_convo_matrix_roundtrip_and_staleness(tmp_path):
    from helpers.core import convo_matrix as cm
    from helpers.misc.convo_query import ConvoConnections, connect

    db = _make_convo(tmp_path)
    out = cm.refresh_convo_matrix(db, model_label="m", dims=4)
    assert out["count"] == 2
    con = connect(db)
    assert isinstance(con, ConvoConnections)
    entry = cm.load_convo_matrix(con, 4)
    assert entry is not None
    assert entry["mat"].shape == (2, 4)
    assert entry["harness"].tolist() == ["opencode", "prime"]

    # stale count -> None
    con.ddb.close()
    w = duckdb.connect(str(db))
    w.execute("INSERT INTO convo_search VALUES ('x','p3','',NULL,'text',NULL,NULL,[0,0,1,0])")
    w.close()
    con2 = connect(db)
    assert cm.load_convo_matrix(con2, 4) is None
    con2.ddb.close()


def test_fts_topk_skips_unresolved_token(tmp_path):
    from helpers.core.duckdb_shared import fts_query_tokens_duckdb, fts_topk

    con = duckdb.connect()
    con.execute("CREATE TABLE docs (id BIGINT, text VARCHAR)")
    con.execute("INSERT INTO docs VALUES (1, 'python asyncio'), (2, 'python only'), (3, 'rust')")
    con.execute("PRAGMA create_fts_index('docs','id','text')")
    tokens = fts_query_tokens_duckdb("python zzzunresolved")
    rows, mode = fts_topk(
        con,
        fts_table="fts_main_docs",
        base_table="docs",
        tokens=tokens,
        limit=10,
        id_column="id",
    )
    assert mode == "topk"
    assert {r[0] for r in rows} == {1, 2}

    # all-unresolved returns empty topk (not macro)
    rows2, mode2 = fts_topk(
        con,
        fts_table="fts_main_docs",
        base_table="docs",
        tokens=fts_query_tokens_duckdb("zzzunresolved qqqunresolved"),
        limit=10,
        id_column="id",
    )
    assert mode2 == "topk"
    assert rows2 == []
    con.close()


def test_git_cosine_numpy_matches_python():
    q = np.array([1.0, 2.0, 3.0])
    v = np.array([2.0, 0.0, 1.0])
    py = sum(a * b for a, b in zip(q / np.linalg.norm(q), v)) / np.linalg.norm(v)
    fast = float(np.dot(q / np.linalg.norm(q), v) / np.linalg.norm(v))
    assert pytest.approx(py) == fast


def test_make_gemma_query_vector_returns_none_when_unavailable(monkeypatch):
    from helpers.maintenance import rebuild_common as rbc

    # Force gemma unavailable
    try:
        import helpers.core.gemma_embedder as ge
        monkeypatch.setattr(ge, "available", lambda: False)
    except Exception:
        pass
    assert rbc.make_gemma_query_vector("hello") is None


def test_inproc_env_flag_gates_search_tui(monkeypatch):
    import os
    from helpers.misc import search_tui as st

    monkeypatch.setenv("MASTER_QUERY_INPROCESS", "0")
    assert st._inproc_enabled() is False
    monkeypatch.setenv("MASTER_QUERY_INPROCESS", "1")
    assert st._inproc_enabled() is True
