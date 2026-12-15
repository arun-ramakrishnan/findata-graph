"""Production lanes must not open a served store as a file.

``memory/graph.duckdb`` and ``memory/research.duckdb`` are served by the
resident quack server (``helpers/misc/quack_servers.sh`` ``DEFAULT_DBS``).
A direct ``duckdb.connect`` on either raises on the server's lock — and
behind a bare ``except`` it degrades silently: the 2026-12-17 lane sweep
(``doc/local/engineering/file_mode_lane_sweep_2026_12_17.md``) found the
graph ETag blanked on every served request that way. These pins hold the
migrated lanes on the house reader door,
``helpers.misc.duckdb_lock.open_read_only``, which wire-routes when served.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

REPO = Path(__file__).resolve().parents[1]

# maint.py's stamp step opens the graph store by literal under its own
# `_served_file_lane_skip` guard: the whole step is skipped when served.
ALLOWED_LITERAL_OPENS = {"helpers/maintenance/maint.py": "served-skip guard upstream"}

_SERVED_NAME = re.compile(r"(graph|research)\.duckdb|DUCKDB_PATH|DEFAULT_DB_PATH|\bCANONICAL\b")


def _literal_opens() -> list[tuple[str, int]]:
    """(file, line) of every ``.connect(...)`` in production whose argument
    names a served store or its path constant (multi-line calls included)."""
    out: list[tuple[str, int]] = []
    files = [REPO / "app.py", *sorted((REPO / "helpers").rglob("*.py"))]
    for f in files:
        s = f.read_text(encoding="utf-8")
        for m in re.finditer(r"\.connect\(", s):
            i, depth = m.end(), 1
            while i < len(s) and depth:
                depth += {"(": 1, ")": -1}.get(s[i], 0)
                i += 1
            if _SERVED_NAME.search(s[m.end() : i - 1]):
                out.append((str(f.relative_to(REPO)), s.count("\n", 0, m.start()) + 1))
    return out


def test_no_literal_file_open_of_a_served_store():
    bad = [(f, n) for f, n in _literal_opens() if f not in ALLOWED_LITERAL_OPENS]
    assert bad == [], (
        f"direct file open of a served store at {bad} — use "
        "helpers.misc.duckdb_lock.open_read_only (or assert_not_served for writes)"
    )


class _DoorSpy:
    """Stands in for ``open_read_only`` AND for the connection it returns:
    records the path asked for and serves ``rows`` from every query."""

    def __init__(self, rows):
        self.paths: list[Path] = []
        self.rows = rows
        self.sql: list[str] = []
        self.closed = False

    def __call__(self, path, **kwargs):
        self.paths.append(Path(path))
        return self

    def execute(self, sql, parameters=None):
        self.sql.append(" ".join(sql.split()))
        return self

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def close(self):
        self.closed = True


def test_graph_etag_cold_start_reads_through_the_door(monkeypatch):
    import app as A

    from helpers.misc import duckdb_lock

    spy = _DoorSpy([("2026-12-17 08:00:00",)])
    monkeypatch.setattr(duckdb_lock, "open_read_only", spy)
    monkeypatch.setattr(A, "_graph_etag", None)
    monkeypatch.setattr(A, "_graph_con", None)
    assert A._graph_build_etag() == 'W/"graph-2026-12-17 08:00:00"'
    # The door takes the CONFIGURED cache path: under xdist conftest repoints
    # it to a shared copy (graph.xdist-shared.duckdb), so compare names.
    import helpers.graph.query as gq

    assert [p.name for p in spy.paths] == [gq.DUCKDB_PATH.name]
    assert spy.closed


def test_swap_fk_gate_reads_through_the_door(tmp_path, monkeypatch):
    from helpers.misc import duckdb_lock, swap_fk_gate

    store = tmp_path / "t.duckdb"
    duckdb.connect(str(store)).close()
    spy = _DoorSpy([])
    monkeypatch.setattr(duckdb_lock, "open_read_only", spy)
    assert swap_fk_gate.main([str(store)]) == 0
    assert spy.paths == [store]
    assert spy.closed


def test_group_inventory_reads_through_the_door(tmp_path, monkeypatch):
    """The inventory used to take the store's READ-WRITE lock to read."""
    from helpers.maintenance import group_discovery_inventory as gdi
    from helpers.misc import duckdb_lock

    store = tmp_path / "t.duckdb"
    con = duckdb.connect(str(store))
    con.execute(
        "CREATE TABLE entities(name VARCHAR, entity_type VARCHAR, sector_classification VARCHAR)"
    )
    con.execute(
        "CREATE TABLE graph_edges(source VARCHAR, target VARCHAR, source_ref VARCHAR, edge_type VARCHAR)"
    )
    con.close()
    spy = _DoorSpy([])
    monkeypatch.setattr(duckdb_lock, "open_read_only", spy)
    assert gdi._cli(["--db", str(store)]) == 0
    assert spy.paths == [store]


def test_unique_ddl_refuses_a_served_store(tmp_path, monkeypatch):
    """``--db`` is a DDL lane: a served store is refused before any open."""
    from helpers.core import duckdb_shared as ds
    from helpers.maintenance import ensure_graph_edges_unique as egu

    store = tmp_path / "t.duckdb"
    monkeypatch.setattr(ds, "load_discovery", lambda discovery=None: {"g": {}})
    monkeypatch.setattr(
        ds, "served_entry", lambda disc, p: {"pid": 1, "uri": "quack:localhost:9494"}
    )
    with pytest.raises(RuntimeError, match="split-brain"):
        egu.main(["--db", str(store)])
    assert not store.exists(), "the refused lane must not even create the store"


def test_backup_of_a_served_store_is_skipped_by_name(tmp_path, monkeypatch, caplog):
    """Served means skipped up front, with a label that says why — not a
    lock error dressed up as "busy"."""
    import logging

    from helpers.core import duckdb_shared as ds
    from helpers.maintenance.db_maint import DBMaintainer

    monkeypatch.setattr(ds, "is_served", lambda p, **kw: True)
    m = DBMaintainer.__new__(DBMaintainer)  # only _log is used
    m.logger = logging.getLogger("db_maint")
    duckdb.connect(str(tmp_path / "t.duckdb")).close()
    dst = tmp_path / "out" / "b.duckdb"
    with caplog.at_level(logging.WARNING, logger="db_maint"):
        size = m._duckdb_zstd_backup(tmp_path / "t.duckdb", dst, "t.duckdb")
    assert size == -1
    assert "is served by the quack server — backup skipped" in caplog.text
    assert not dst.parent.exists()


def test_snapshot_of_a_served_store_copies_with_its_wal(tmp_path, monkeypatch, caplog):
    """The research store is served permanently: its snapshot must still be
    produced — file copied as-is, WAL tail alongside, no file-mode open."""
    import logging

    from helpers.core import duckdb_shared as ds
    from helpers.maintenance.snapshot_db import _create_snapshot_duckdb

    store = tmp_path / "t.duckdb"
    con = duckdb.connect(str(store))
    con.execute("CREATE TABLE t(x INT)")
    con.close()
    (tmp_path / "t.duckdb.wal").write_bytes(b"wal-tail")
    monkeypatch.setattr(ds, "is_served", lambda p, **kw: True)
    monkeypatch.setattr(
        duckdb, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("file-mode open"))
    )
    out = tmp_path / "out" / "s.zst"
    out.parent.mkdir()  # the caller (create_snapshot) owns this
    with caplog.at_level(logging.INFO):
        res = _create_snapshot_duckdb(store, out, logging.getLogger("snap"))
    assert "skipped" not in res
    assert res["source_bytes"] == store.stat().st_size
    assert out.exists() and (tmp_path / "out" / "s.zst.wal.zst").exists()
    assert "is served by the quack server — snapshot copies the file as-is" in caplog.text


def test_hif_export_reads_a_served_store_through_the_door(tmp_path, monkeypatch):
    """Served: no file-mode ATTACH — the wire connection (unqualified
    names) answers, with bound parameters inlined."""
    from helpers.core import duckdb_shared as ds
    from helpers.graph import hyper_hif as hh
    from helpers.misc import duckdb_lock

    served = duckdb.connect()
    served.execute(
        "CREATE TABLE hyper_edges(id VARCHAR, edge_type VARCHAR, label VARCHAR, "
        "source_ref VARCHAR, properties VARCHAR, created_at DATE)"
    )
    served.execute(
        "INSERT INTO hyper_edges VALUES ('e1', 'sector', 'Banks', 'r', '{}', DATE '2026-12-17')"
    )
    served.execute(
        "CREATE TABLE hyper_incidences(edge_id VARCHAR, entity_name VARCHAR, "
        "weight DOUBLE, direction VARCHAR)"
    )
    served.execute(
        "INSERT INTO hyper_incidences VALUES ('e1', 'X', 1.0, 'none'), ('e1', 'Y', NULL, 'none')"
    )
    served.execute("CREATE TABLE entities(name VARCHAR, entity_type VARCHAR)")
    served.execute("INSERT INTO entities VALUES ('X', 'company')")
    monkeypatch.setattr(ds, "is_served", lambda p, **kw: True)

    class _Wire:  # stand-in wire connection: serves, never really closes
        def execute(self, q, p=None):  # real wire: inlines p, runs native
            from helpers.core.duckdb_shared import inline_params

            return served.execute(inline_params(q, p) if p is not None else q)

        sql = staticmethod(served.sql)

        def close(self):
            pass

    monkeypatch.setattr(duckdb_lock, "open_read_only", lambda path, **kw: _Wire())
    monkeypatch.setattr(duckdb, "connect", lambda *a, **k: served)  # no shell to ATTACH into

    paths = hh.write_hif_parquet(["sector"], tmp_path / "hif", db_path=tmp_path / "s.duckdb")
    import pyarrow.parquet as pq

    assert pq.read_table(paths[hh.NODES_FN]).column("id").to_pylist() == ["X", "Y"]
    incs = pq.read_table(paths[hh.INCIDENCES_FN]).to_pylist()
    assert [(r["node"], r["weight"]) for r in incs] == [("X", 1.0), ("Y", None)]
    assert hh.validate_hif_roundtrip(
        ["sector"], tmp_path / "hif", db_path=tmp_path / "s.duckdb"
    ) == {
        "nodes": 2,
        "edges": 1,
        "incidences": 2,
        "weighted": 1,
    }


class _NoJoinDelete:
    """A connection that refuses every DELETE carrying a subquery — a
    strict stand-in for the duckdb 2.0 + quack limit on DELETEs that
    reference a client-side temp table ("PlanDelete not implemented
    yet"). It also answers ``rowcount = -1`` like the wire does."""

    def __init__(self, con):
        self._con = con

    @property
    def rowcount(self):
        return -1

    def execute(self, sql, params=None):
        if sql.lstrip().startswith("DELETE") and ("SELECT" in sql or "EXISTS" in sql):
            raise RuntimeError("Not implemented Error: PlanDelete not implemented yet")
        return self._con.execute(sql, params) if params is not None else self._con.execute(sql)


@pytest.mark.parametrize("wire", [False, True])
def test_compact_prunes_stale_incidences_in_both_modes(tmp_path, monkeypatch, wire):
    """The compaction's DELETE: one anti-join statement in file mode; over
    the wire (where that statement is not implemented) resolve-then-delete
    by primary key. Same rows removed either way."""
    from helpers.core import duckdb_shared as ds
    from helpers.graph import derive_hyperedges as dh

    con = duckdb.connect(str(tmp_path / "t.duckdb"))
    con.execute("CREATE TABLE hyper_edges(id BIGINT, edge_type VARCHAR, label VARCHAR)")
    con.execute("INSERT INTO hyper_edges VALUES (1, 'group', 'L1'), (2, 'group', 'L2')")
    con.execute(
        "CREATE TABLE hyper_incidences(edge_id BIGINT, entity_name VARCHAR, "
        "PRIMARY KEY (edge_id, entity_name))"
    )
    con.execute(
        "INSERT INTO hyper_incidences VALUES (1, 'A'), (1, 'B'), (1, 'stale-C'), (2, 'A'), (2, 'stale-D')"
    )
    monkeypatch.setattr(ds, "on_wire", lambda c: wire)
    monkeypatch.setattr(dh, "_SQL_CHUNK", 2)  # force several chunks
    lane = _NoJoinDelete(con) if wire else con

    want = {"L1": {"A", "B"}, "L2": {"A"}}
    assert dh.compact_membership(lane, "group", want, dry_run=True) == 2
    assert dh.compact_membership(lane, "group", want, dry_run=False) == 2
    assert set(con.execute("SELECT edge_id, entity_name FROM hyper_incidences").fetchall()) == {
        (1, "A"),
        (1, "B"),
        (2, "A"),
    }
    assert dh.compact_membership(lane, "group", want, dry_run=False) == 0  # converged
