#!/usr/bin/env python3
"""quack_health — the graph-cache HNSW witness (index_and_read_path_reclaim S1).

The probe is driven through a scripted stand-in for the wire connection
``duckdb_shared._attach_wire`` hands it; no server is started.
"""

from __future__ import annotations

import duckdb
import pytest

from helpers.core import duckdb_shared as ds
from helpers.misc import quack_health as qh


class _Rows:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None


class _FakeWire:
    """Answers the probe's statements and records every one it is asked."""

    def __init__(
        self,
        indexes: tuple[str, ...] = (),
        record: str | None = None,
        record_missing: bool = False,
        no_server_read: bool = False,
    ) -> None:
        self.indexes = indexes
        self.record = record
        self.record_missing = record_missing
        self.no_server_read = no_server_read
        self.sql: list[str] = []
        self.closed = False

    def execute(self, sql: str, *args: object) -> _Rows:
        s = " ".join(sql.split())
        self.sql.append(s)
        if s == "SELECT 1":
            return _Rows([(1,)])
        if "duckdb_tables()" in s:
            return _Rows([(12,)])
        if s == qh._server_index_read("graph"):
            if self.no_server_read:
                raise duckdb.BinderException(
                    "Binder Error: No function matches 'quack_query_by_name'"
                )
            return _Rows([(name,) for name in self.indexes])
        if "_build_meta" in s:
            if self.record_missing:
                raise duckdb.CatalogException("Table with name _build_meta does not exist!")
            return _Rows([(self.record,)] if self.record else [])
        raise AssertionError(f"unexpected statement: {s}")

    def close(self) -> None:
        self.closed = True


def _entry(path: str, pid: int = 1) -> dict:
    return {"uri": "quack:localhost:9494", "token": "t", "pid": pid, "path": path}


@pytest.fixture()
def served(monkeypatch):
    """Route discovery + wire attach to fakes; yields (discovery, fakes)."""
    disc: dict[str, dict] = {}
    fakes: dict[str, _FakeWire] = {}

    def fake_attach(entry, alias):
        return fakes[alias]

    monkeypatch.setattr(ds, "load_discovery", lambda p=None: disc)
    monkeypatch.setattr(ds, "_attach_wire", fake_attach)
    return disc, fakes


def test_graph_cache_with_both_indexes_is_ok(served, capsys):
    disc, fakes = served
    disc["graph"] = _entry(str(qh._GRAPH_CACHE))
    disc["research"] = _entry("/elsewhere/research.duckdb", pid=2)
    fakes["graph"] = _FakeWire(indexes=qh._HNSW_INDEX_NAMES)
    fakes["research"] = _FakeWire()
    assert qh.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("ok   quack dbs=['graph', 'research']")
    # only the graph cache is asked about indexes
    assert any("duckdb_indexes()" in s for s in fakes["graph"].sql)
    assert not any("duckdb_indexes()" in s for s in fakes["research"].sql)


def test_missing_index_fails_with_the_recorded_reason(served, capsys):
    disc, fakes = served
    disc["graph"] = _entry(str(qh._GRAPH_CACHE))
    fakes["graph"] = _FakeWire(
        indexes=("idx_v_embeddings_emb",), record="v_note_embeddings=failed:BinderException"
    )
    assert qh.main([]) == 1
    err = capsys.readouterr().out
    assert err.startswith(
        "FAIL quack: 'graph' HNSW indexes missing: idx_v_note_embeddings_emb; "
        "recorded: v_note_embeddings=failed:BinderException"
    )
    assert fakes["graph"].closed is True


@pytest.mark.parametrize("fake", [_FakeWire(record_missing=True), _FakeWire()])
def test_no_record_reads_as_unrecorded(served, capsys, fake):
    """A cache built before the record existed has no key — or no table."""
    disc, fakes = served
    disc["graph"] = _entry(str(qh._GRAPH_CACHE))
    fakes["graph"] = fake
    assert qh.main([]) == 1
    assert "recorded: unrecorded" in capsys.readouterr().out


def test_the_read_runs_on_the_server(served):
    """The client catalog lists no index over the wire, healthy or not; the
    witness must be the one statement the server answers."""
    disc, fakes = served
    disc["graph"] = _entry(str(qh._GRAPH_CACHE))
    fakes["graph"] = _FakeWire(indexes=qh._HNSW_INDEX_NAMES)
    assert qh.main([]) == 0
    read = qh._server_index_read("graph")
    assert (
        read
        == "SELECT index_name FROM quack_query_by_name('graph', 'SELECT index_name FROM duckdb_indexes()')"
    )
    assert [s for s in fakes["graph"].sql if "duckdb_indexes()" in s] == [read]


def test_a_client_without_the_server_read_fails_as_a_probe(served, capsys):
    """No `quack_query_by_name` on the client is not a verdict on the indexes."""
    disc, fakes = served
    disc["graph"] = _entry(str(qh._GRAPH_CACHE))
    fakes["graph"] = _FakeWire(no_server_read=True)
    assert qh.main([]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL quack: 'graph' probe failed: Binder Error")
    assert "HNSW indexes missing" not in out


def test_a_non_graph_store_is_never_asked_for_indexes(served, capsys):
    disc, fakes = served
    disc["research"] = _entry("/elsewhere/research.duckdb")
    fakes["research"] = _FakeWire()
    assert qh.main([]) == 0
    assert fakes["research"].sql == [
        "SELECT 1",
        "SELECT COUNT(*) FROM duckdb_tables() WHERE database_name = 'research'",
    ]


def test_graph_cache_path_is_matched_after_resolution():
    dotdot = qh._GRAPH_CACHE.parent / ".." / "memory" / "graph.duckdb"
    assert qh._serves_graph_cache(_entry(str(dotdot))) is True
    assert qh._serves_graph_cache(_entry("/elsewhere/graph.duckdb")) is False


def test_index_names_and_key_match_the_build_lane():
    """The probe repeats the names to keep its import light; pin them."""
    import helpers.graph.query as q

    assert qh._HNSW_INDEX_NAMES == tuple(idx for _t, _c, idx in q._HNSW_SPECS)
    assert qh._HNSW_META_KEY == q._HNSW_META_KEY
