#!/usr/bin/env python3
"""Tests for helpers/graph/_edge_writer.py (the shared apply_typed_edges).

This is the consolidated edge-writer that derive_co_mentions.apply_edges and
derive_themes.apply_edges delegate to. The two wrappers' own test suites
(test_derive_co_mentions.py, test_derive_themes.py) cover them end-to-end
through the public API; this file pins the shared util's contract directly,
so a future third caller (or a refactor of the wrapper signatures) has a
focused regression net.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import duckdb
import pytest

from helpers.core.db_engine import connect_funnel  # noqa: E402
from helpers.graph._edge_writer import apply_typed_edges  # noqa: E402
from tests.schema import EDGES_MINIMAL, ENTITIES_MINIMAL  # noqa: E402


def _build_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("".join([ENTITIES_MINIMAL, EDGES_MINIMAL]))
    conn.executemany(
        "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
        [("A", "company"), ("B", "company"), ("C", "company")],
    )
    conn.commit()
    conn.close()
    return db_path


def _edges():
    return [
        ("A", "B", {"k": "v1"}, "ref1"),
        ("B", "C", {"k": "v2"}, "ref2"),
        ("A", "C", {"k": "v3"}, "ref3"),
    ]


class TestApplyTypedEdges:
    def test_inserts_and_counts(self, tmp_path):
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            n = apply_typed_edges(
                _edges(),
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=False,
            )
            assert n == 3
            rows = conn.execute(
                "SELECT source, target, edge_type, symmetric, source_ref, properties "
                "FROM graph_edges ORDER BY source, target"
            ).fetchall()
            assert len(rows) == 3
            for _s, _t, et, sym, sref, props in rows:
                assert et == "exposed_to"
                assert sym == 0
                assert sref.startswith("ref")
                assert props.startswith("{")  # JSON
        finally:
            conn.close()

    def test_dry_run_counts_without_writing(self, tmp_path):
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            n = apply_typed_edges(
                _edges(),
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=True,
            )
            assert n == 3  # would insert all 3
            # Nothing actually written.
            count = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type = 'exposed_to'"
            ).fetchone()[0]
            assert count == 0
        finally:
            conn.close()

    def test_idempotent_rerun_inserts_nothing(self, tmp_path):
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            first = apply_typed_edges(
                _edges(),
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=False,
            )
            second = apply_typed_edges(
                _edges(),
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=False,
            )
            assert first == 3
            assert second == 0  # all already present
            count = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type = 'exposed_to'"
            ).fetchone()[0]
            assert count == 3
        finally:
            conn.close()

    def test_dry_run_after_insert_counts_zero(self, tmp_path):
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            apply_typed_edges(
                _edges(),
                edge_type="co_mentioned_in",
                symmetric=1,
                conn=conn,
                dry_run=False,
            )
            n = apply_typed_edges(
                _edges(),
                edge_type="co_mentioned_in",
                symmetric=1,
                conn=conn,
                dry_run=True,
            )
            assert n == 0  # bulk-fetch sees all existing pairs
        finally:
            conn.close()

    def test_edge_type_and_symmetric_are_passed_through(self, tmp_path):
        """The whole point of the util: edge_type + symmetric are parameters,
        not hardcoded. Two different edge types coexist without interference."""
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            apply_typed_edges(
                _edges(),
                edge_type="co_mentioned_in",
                symmetric=1,
                conn=conn,
                dry_run=False,
            )
            apply_typed_edges(
                _edges(),
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=False,
            )
            # Same (source, target) pairs, different edge_types → both present.
            cm = conn.execute(
                "SELECT symmetric FROM graph_edges WHERE edge_type = 'co_mentioned_in'"
            ).fetchall()
            et = conn.execute(
                "SELECT symmetric FROM graph_edges WHERE edge_type = 'exposed_to'"
            ).fetchall()
            assert len(cm) == 3 and {s for (s,) in cm} == {1}
            assert len(et) == 3 and {s for (s,) in et} == {0}
        finally:
            conn.close()

    def test_own_conn_opens_and_closes(self, tmp_path, monkeypatch):
        """When conn=None, the util opens its own connection and closes it
        (no leak). Verifies the own_conn finally-close branch.

        We monkeypatch the util's ``connect`` so it points at the temp DB
        instead of the live production DB (which the real ``connect()``
        would open, and where A/B/C don't exist)."""
        from helpers.graph import _edge_writer

        db = _build_db(tmp_path)
        monkeypatch.setattr(
            _edge_writer,
            "connect",
            lambda: sqlite3.connect(db),
        )
        n = apply_typed_edges(
            _edges(),
            edge_type="exposed_to",
            symmetric=0,
            conn=None,
            dry_run=False,
        )
        assert n == 3
        # Verify via a fresh connection that the write committed.
        conn = sqlite3.connect(db)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type = 'exposed_to'"
            ).fetchone()[0]
            assert count == 3
        finally:
            conn.close()

    def test_empty_edge_iterable_is_noop(self, tmp_path):
        db = _build_db(tmp_path)
        conn = sqlite3.connect(db)
        try:
            n = apply_typed_edges(
                [],
                edge_type="exposed_to",
                symmetric=0,
                conn=conn,
                dry_run=False,
            )
            assert n == 0
        finally:
            conn.close()


# ── engine parity ────────────────────────────────────────────────────────────
# sqlite gets two guarantees from the graph_edges DDL: UNIQUE(source, target,
# edge_type) and CHECK (source != target). The canonical duckdb DDL
# (schema/duckdb/research.sql) carries neither, so there the writer is the
# only thing that keeps a repeated pair or a self-edge out of the table. The
# mirror below copies that shape (no UNIQUE, no CHECK).

_DUCKDB_GRAPH_EDGES_DDL = (
    "CREATE SEQUENCE graph_edges_id_seq; "
    "CREATE TABLE graph_edges(id BIGINT DEFAULT(nextval('graph_edges_id_seq')), "
    '"source" VARCHAR NOT NULL, "target" VARCHAR NOT NULL, edge_type VARCHAR NOT NULL, '
    "weight DOUBLE DEFAULT(1.0) NOT NULL, properties VARIANT DEFAULT('{}') NOT NULL, "
    "valid_from DATE, valid_to DATE, source_ref VARCHAR NOT NULL, "
    '"symmetric" BIGINT DEFAULT(0) NOT NULL, '
    "created_at TIMESTAMP DEFAULT(CURRENT_TIMESTAMP) NOT NULL, "
    "agent_id VARCHAR, source_tier VARCHAR, PRIMARY KEY(id))"
)


def _typed_store(tmp_path: Path, engine: str) -> Path:
    if engine == "sqlite":
        db = tmp_path / "typed.db"
        conn = sqlite3.connect(db)
        conn.executescript("".join([ENTITIES_MINIMAL, EDGES_MINIMAL]))
        conn.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            [("A", "company"), ("B", "company"), ("C", "company")],
        )
        conn.commit()
        conn.close()
        return db
    path = tmp_path / "typed.duckdb"
    con = duckdb.connect(str(path))
    con.execute(_DUCKDB_GRAPH_EDGES_DDL)
    con.close()
    return path


def _open(path: Path, engine: str):
    return connect_funnel(path) if engine == "duckdb" else sqlite3.connect(path)


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
class TestEngineParity:
    def test_repeat_pair_inside_one_batch_inserts_once(self, tmp_path, engine):
        con = _open(_typed_store(tmp_path, engine), engine)
        try:
            edges = [
                ("A", "B", {"k": "v1"}, "ref1"),
                ("A", "B", {"k": "v2"}, "ref2"),  # same pair, later in the batch
                ("B", "C", {"k": "v3"}, "ref3"),
            ]
            would = apply_typed_edges(
                edges, edge_type="exposed_to", symmetric=0, conn=con, dry_run=True
            )
            assert would == 2  # dry-run counts the repeat once, like apply
            n = apply_typed_edges(
                edges, edge_type="exposed_to", symmetric=0, conn=con, dry_run=False
            )
            assert n == 2
            rows = con.execute(
                "SELECT source, target FROM graph_edges ORDER BY source, target"
            ).fetchall()
            assert [tuple(r) for r in rows] == [("A", "B"), ("B", "C")]
        finally:
            con.close()

    def test_self_edge_never_written(self, tmp_path, engine):
        con = _open(_typed_store(tmp_path, engine), engine)
        try:
            n = apply_typed_edges(
                [("A", "A", {}, "ref1"), ("A", "B", {}, "ref2")],
                edge_type="exposed_to",
                symmetric=0,
                conn=con,
                dry_run=False,
            )
            assert n == 1
            count = con.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE source = target"
            ).fetchone()[0]
            assert count == 0
        finally:
            con.close()
