"""Step 5 tests: engine-agnostic connection funnel (helpers/core/db_engine.py).

Builds parallel SQLite + DuckDB stores with identical schema/data, opens
both through ``connect_funnel``, and asserts equivalence of the shared
read surface: connection routing, row access (index + name), table_info,
column_names, schema_version, and read-only enforcement.
"""

from __future__ import annotations

import sqlite3

import duckdb
import pytest

from helpers.core.db_engine import (
    column_names,
    connect_funnel,
    is_duckdb_conn,
    quick_check,
    schema_version,
    table_exists,
    table_info,
)

ENTITIES_DDL = """
CREATE TABLE entities (
    name VARCHAR PRIMARY KEY NOT NULL,
    entity_type VARCHAR NOT NULL,
    ticker VARCHAR
);
"""

META_DDL = """
CREATE TABLE db_meta (
    key VARCHAR PRIMARY KEY,
    value VARCHAR
);
"""

SEED = [
    ("A Ltd", "company", "A.NS"),
    ("B Ltd", "company", "B.BO"),
    ("C Ltd", "company", "A.NS"),
    ("D Ltd", "company", None),
    ("E Ltd", "company", ""),
]


def _seed_sqlite(path):
    con = sqlite3.connect(str(path))
    con.execute(ENTITIES_DDL)
    con.execute(META_DDL)
    con.executemany("INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)", SEED)
    con.execute("INSERT INTO db_meta VALUES ('schema_version','17')")
    con.commit()
    con.close()


def _seed_duckdb(path):
    con = duckdb.connect(str(path))
    con.execute(ENTITIES_DDL)
    con.execute(META_DDL)
    con.executemany("INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)", SEED)
    con.execute("INSERT INTO db_meta VALUES ('schema_version','17')")
    con.close()


@pytest.fixture()
def sqlite_store(tmp_path):
    db = tmp_path / "research.db"
    _seed_sqlite(db)
    return db


@pytest.fixture()
def duckdb_store(tmp_path):
    db = tmp_path / "research.duckdb"
    _seed_duckdb(db)
    return db


@pytest.fixture(autouse=True)
def _no_ambient_selector(monkeypatch):
    """Engine-semantics tests pin the S6 selector off.

    The sibling fixture pairs here are deliberately named research.db /
    research.duckdb — under the cutover selector connect_funnel redirects
    the .db onto its sibling, which is this module's DATA-shape subject
    matter, not its routing subject. The redirect behavior itself is
    covered by tests/test_research_engine_switch.py. Ambient env from the
    operator shell (post-cutover .envrc) must not leak in (same
    hermeticity class the served-store maint leak exposed).
    """
    monkeypatch.delenv("FINDATA_RESEARCH_ENGINE", raising=False)
    monkeypatch.delenv("FINDATA_RESEARCH_DB_PATH", raising=False)


def test_connect_funnel_routes_by_extension(sqlite_store, duckdb_store):
    con_sql = connect_funnel(sqlite_store)
    con_duck = connect_funnel(duckdb_store)
    assert not is_duckdb_conn(con_sql)
    assert is_duckdb_conn(con_duck)
    assert isinstance(con_duck, duckdb.DuckDBPyConnection) or hasattr(con_duck, "raw")
    con_sql.close()
    con_duck.close()


def test_rows_equal_by_index_and_name(sqlite_store, duckdb_store):
    q = "SELECT name, ticker FROM entities ORDER BY name"
    con_sql = connect_funnel(sqlite_store)
    con_duck = connect_funnel(duckdb_store)
    rows_sql = con_sql.execute(q).fetchall()
    rows_duck = con_duck.execute(q).fetchall()
    assert [tuple(r) for r in rows_sql] == [tuple(r) for r in rows_duck]
    # name access works on both engines (funnel proxy for duckdb)
    assert rows_sql[0]["name"] == rows_duck[0]["name"] == "A Ltd"
    assert rows_sql[2]["ticker"] == rows_duck[2]["ticker"] == "A.NS"
    con_sql.close()
    con_duck.close()


def test_row_name_lookup_shares_one_map_per_result(duckdb_store):
    """S2 pattern_literal_gates: the {name: index} map is built once per
    cursor and referenced by every row — not rebuilt per access or per row."""
    con = connect_funnel(duckdb_store)
    try:
        rows = con.execute("SELECT name, ticker FROM entities ORDER BY name").fetchall()
        assert rows[0]["name"] == "A Ltd"
        assert rows[0]._map is rows[1]._map is rows[2]._map
        # A fresh execute is a fresh result set with its own map (no stale
        # columns leaking across statements on one connection).
        rows2 = con.execute("SELECT ticker FROM entities ORDER BY name").fetchall()
        assert rows2[0]["ticker"] == "A.NS"
        assert rows2[0]._map is not rows[0]._map
    finally:
        con.close()


def test_row_unknown_column_raises_keyerror_without_cause(duckdb_store):
    con = connect_funnel(duckdb_store)
    try:
        row = con.execute("SELECT name FROM entities LIMIT 1").fetchone()
        with pytest.raises(KeyError) as exc:
            row["nope"]
        assert exc.value.__suppress_context__  # `from None`, not ValueError-chained
    finally:
        con.close()


def test_row_duplicate_columns_first_match_and_full_keys(duckdb_store):
    """tuple.index parity: duplicate names keep BOTH entries in keys() and
    name lookup resolves to the FIRST occurrence."""
    con = connect_funnel(duckdb_store)
    try:
        row = con.execute("SELECT 1 AS x, 2 AS x").fetchone()
        assert row["x"] == 1
        assert row.keys() == ("x", "x")
        assert tuple(row) == (1, 2)
    finally:
        con.close()


def test_row_factory_none_returns_raw_duckdb(duckdb_store):
    con = connect_funnel(duckdb_store, row_factory=None)
    assert isinstance(con, duckdb.DuckDBPyConnection)
    assert not isinstance(con, type("X", (), {}))
    con.close()


def test_table_info_matches_across_engines(sqlite_store, duckdb_store):
    con_sql = connect_funnel(sqlite_store)
    con_duck = connect_funnel(duckdb_store)
    info_sql = table_info(con_sql, "entities")
    info_duck = table_info(con_duck, "entities")
    assert [c["name"] for c in info_sql] == [c["name"] for c in info_duck]
    assert [c["type"] for c in info_sql] == [c["type"] for c in info_duck]
    assert [c["notnull"] for c in info_sql] == [c["notnull"] for c in info_duck]
    assert info_sql[0]["pk"] >= 1  # sqlite sees the PK
    assert [c["cid"] for c in info_sql] == [c["cid"] for c in info_duck]
    con_sql.close()
    con_duck.close()


def test_column_names_both_engines(sqlite_store, duckdb_store):
    assert column_names(connect_funnel(sqlite_store), "entities") == [
        "name",
        "entity_type",
        "ticker",
    ]
    assert column_names(connect_funnel(duckdb_store), "entities") == [
        "name",
        "entity_type",
        "ticker",
    ]


def test_schema_version_reads_db_meta_both_engines(sqlite_store, duckdb_store):
    assert schema_version(connect_funnel(sqlite_store)) == 17
    assert schema_version(connect_funnel(duckdb_store)) == 17


def test_schema_version_absent_meta_returns_none(tmp_path):
    import os

    con = sqlite3.connect(str(tmp_path / "bare.db"))
    con.execute("CREATE TABLE t (x INTEGER)")
    con.commit()
    con.close()
    assert schema_version(connect_funnel(tmp_path / "bare.db")) is None
    os.unlink(tmp_path / "bare.db")


def test_read_only_rejects_write_both_engines(sqlite_store, duckdb_store):
    for db in (sqlite_store, duckdb_store):
        con = connect_funnel(db, read_only=True)
        with pytest.raises(Exception):  # sqlite.OperationalError / duckdb.IOError
            con.execute("INSERT INTO entities VALUES ('X','company',NULL)")
        con.close()


def test_table_info_rejects_bad_identifier(sqlite_store):
    con = connect_funnel(sqlite_store)
    with pytest.raises(ValueError):
        table_info(con, "entities; DROP TABLE entities")
    con.close()


def test_duckdb_cursor_is_iterable(sqlite_store, duckdb_store):
    """Regression: duckdb 2.0 ``connection.execute()`` returns the connection,
    which is not iterable — ``_DuckDBCursor.__iter__`` must iterate the
    materialized rows, keeping the sqlite cursor iteration surface."""
    duck = connect_funnel(duckdb_store)
    sqlite = connect_funnel(sqlite_store)
    duck_rows = [row[0] for row in duck.execute("SELECT name FROM entities ORDER BY name")]
    sqlite_rows = [row[0] for row in sqlite.execute("SELECT name FROM entities ORDER BY name")]
    assert duck_rows == sqlite_rows
    duck.close()
    sqlite.close()


def test_is_duckdb_conn_detects_raw_duckdb_module(duckdb_store):
    """Regression (S2): duckdb 2.0 raw connections report
    ``type(conn).__module__ == '_duckdb'`` (older builds: ``'duckdb'``).
    Consumers such as note_query's ``_is_duckdb`` delegate here; a bare
    ``== 'duckdb'`` check silently misdetected raw sidecar connections and
    routed them down the SQLite FTS5 branch (ParserException on MATCH)."""
    raw = duckdb.connect(str(duckdb_store), read_only=True)
    try:
        assert type(raw).__module__ in ("duckdb", "_duckdb")
        assert is_duckdb_conn(raw) is True
    finally:
        raw.close()
    proxied = connect_funnel(duckdb_store, read_only=True)
    try:
        assert is_duckdb_conn(proxied) is True
    finally:
        proxied.close()
    import sqlite3

    sqlite = sqlite3.connect(":memory:")
    try:
        assert is_duckdb_conn(sqlite) is False
    finally:
        sqlite.close()


def test_duckdb_conn_context_manager_keeps_conn_open(duckdb_store):
    """Regression (2026-11-21): ``_DuckDBConn.__exit__`` previously called
    ``close()`` — each ``with conn:` block silently killed the connection,
    so the next statement raised ``Connection already closed!`` (seen in
    derive_hyperedges S0 prune loop). It must match ``sqlite3.Connection``:
    commit on clean exit and leave the connection OPEN."""
    duck = connect_funnel(duckdb_store)
    try:
        with duck:
            duck.execute("INSERT INTO entities (name, entity_type) VALUES ('X', 'company')")
        # connection remains usable after the with-block
        rows = duck.execute("SELECT name FROM entities ORDER BY name").fetchall()
        assert any(r[0] == "X" for r in rows)
    finally:
        # roll the test row back out so the fixture stays clean for siblings
        duck.execute("DELETE FROM entities WHERE name = 'X'")
        duck.commit()
        duck.close()


class TestWithBlockTransactionSemantics:
    """#563 first slice: `with conn:` on the DuckDB funnel is a REAL
    transaction. Before this, DuckDB auto-committed every statement and
    the exception-path rollback had nothing to undo — a failed compound
    write persisted its earlier statements (the Wakefit edge-loss
    incident). Contract: outermost with-block = transaction boundary;
    nested blocks join it; statements outside any with-block keep
    autocommit; commit()/rollback() mid-block end the transaction early
    (sqlite3.Connection parity)."""

    def test_with_block_rolls_back_on_exception(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(RuntimeError, match="boom"):
                with duck:
                    duck.execute("DELETE FROM entities WHERE name = 'A Ltd'")
                    raise RuntimeError("boom")
            rows = duck.execute("SELECT COUNT(*) FROM entities").fetchone()
            assert rows[0] == 5, "DELETE inside a failed with-block must not persist"
        finally:
            duck.close()

    def test_with_block_commits_on_clean_exit(self, duckdb_store, tmp_path):
        duck = connect_funnel(duckdb_store)
        try:
            with duck:
                duck.execute("INSERT INTO entities (name, entity_type) VALUES ('Z', 'company')")
        finally:
            # read through a FRESH connection: the write must be durable
            fresh = connect_funnel(duckdb_store)
            rows = fresh.execute("SELECT COUNT(*) FROM entities").fetchone()
            assert rows[0] == 6
            fresh.execute("DELETE FROM entities WHERE name = 'Z'")
            fresh.commit()
            fresh.close()
            duck.close()

    def test_statements_outside_with_stay_autocommit(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            duck.execute("INSERT INTO entities (name, entity_type) VALUES ('Y', 'company')")
            fresh = connect_funnel(duckdb_store)
            rows = fresh.execute("SELECT COUNT(*) FROM entities").fetchone()
            assert rows[0] == 6, "bare execute must persist immediately (autocommit)"
            fresh.close()
        finally:
            duck.execute("DELETE FROM entities WHERE name = 'Y'")
            duck.commit()
            duck.close()

    def test_nested_with_blocks_join_the_outer_transaction(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(RuntimeError, match="boom"):
                with duck:
                    duck.execute("DELETE FROM entities WHERE name = 'A Ltd'")
                    with duck:  # joins the outer txn — no nested BEGIN
                        duck.execute("DELETE FROM entities WHERE name = 'B Ltd'")
                        raise RuntimeError("boom")
            rows = duck.execute("SELECT COUNT(*) FROM entities").fetchone()
            assert rows[0] == 5, "outer rollback must undo nested-block writes too"
        finally:
            duck.close()

    def test_commit_inside_block_pins_writes_against_later_exception(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(RuntimeError, match="boom"):
                with duck:
                    duck.execute("INSERT INTO entities (name, entity_type) VALUES ('W', 'company')")
                    duck.commit()  # ends the txn early — 'W' is durable from here
                    duck.execute("INSERT INTO entities (name, entity_type) VALUES ('V', 'company')")
                    raise RuntimeError("boom")
            names = {r[0] for r in duck.execute("SELECT name FROM entities").fetchall()}
            assert "W" in names, "explicit commit() inside the block persists"
            assert "V" in names, (
                "after commit() the txn is closed — the next statement ran autocommit, "
                "so the block's later exception cannot undo it (sqlite3 parity)"
            )
        finally:
            duck.execute("DELETE FROM entities WHERE name IN ('W', 'V')")
            duck.commit()
            duck.close()

    def test_rollback_and_reuse_after_failed_block(self, duckdb_store):
        """The raising statement aborts the DuckDB txn; __exit__'s ROLLBACK
        must tolerate that and the conn must stay usable."""
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(duckdb.Error):
                with duck:
                    duck.execute("DELETE FROM entities WHERE name = 'A Ltd'")
                    duck.execute(
                        "INSERT INTO entities (name, entity_type) VALUES ('A Ltd', 'company', 'A.NS', 'extra')"
                    )
            rows = duck.execute("SELECT COUNT(*) FROM entities").fetchone()
            assert rows[0] == 5
            # conn still usable
            duck.execute("SELECT 1").fetchall()
        finally:
            duck.close()


class TestExecutemanyBatchTransaction:
    """A bare ``executemany`` is ONE transaction (2026-11-28 perf arc).

    DuckDB auto-commits every statement outside a transaction, so a bulk
    batch on a file store paid one durable commit per row (~5–6 ms/row
    measured against ~0.8 ms/row inside a transaction) and a row failing
    halfway left the rows before it written. Contract: outside a with-block
    the batch is durable when the call returns, a failed batch writes
    nothing, a caller's open transaction is joined (and is NOT aborted by
    the probe that detects it), and the returned cursor still reports the
    batch — not the COMMIT the proxy ran after it."""

    SQL = "INSERT INTO entities (name, entity_type, ticker) VALUES (?, ?, ?)"
    BATCH = [("F Ltd", "company", "F"), ("G Ltd", "company", "G")]

    def _names(self, store):
        fresh = connect_funnel(store)
        try:
            return {r[0] for r in fresh.execute("SELECT name FROM entities").fetchall()}
        finally:
            fresh.close()

    @pytest.mark.parametrize("store", ["sqlite_store", "duckdb_store"])
    def test_batch_then_commit_is_visible_to_another_connection(self, store, request):
        """Both engines, the bulk-writer idiom: executemany + commit()."""
        path = request.getfixturevalue(store)
        con = connect_funnel(path)
        try:
            con.executemany(self.SQL, self.BATCH)
            con.commit()
            assert {"F Ltd", "G Ltd"} <= self._names(path)
        finally:
            con.close()

    def test_bare_batch_is_durable_without_a_commit(self, duckdb_store):
        """DuckDB only: the batch commits itself — a caller that forgets
        commit() loses nothing (before: every row was already committed)."""
        duck = connect_funnel(duckdb_store)
        try:
            duck.executemany(self.SQL, self.BATCH)
            assert {"F Ltd", "G Ltd"} <= self._names(duckdb_store)
        finally:
            duck.close()

    def test_failed_batch_writes_nothing(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(duckdb.Error):
                duck.executemany(
                    self.SQL,
                    [
                        ("F Ltd", "company", "F"),
                        ("A Ltd", "company", "dup"),
                        ("G Ltd", "company", "G"),
                    ],
                )
            names = self._names(duckdb_store)
            assert "F Ltd" not in names, "the row before the failing one must not persist"
            assert "G Ltd" not in names
            # the conn is usable again
            duck.execute("SELECT 1").fetchall()
        finally:
            duck.close()

    def test_batch_joins_a_callers_manual_begin(self, duckdb_store):
        """rename_entity / move_sector / migrate_to_graph_edges / rebuild_schema
        open their transaction with ``conn.execute("BEGIN")`` — invisible to
        the proxy's depth counter. The batch must join it and leave it open."""
        duck = connect_funnel(duckdb_store)
        try:
            duck.execute("BEGIN")
            duck.executemany(self.SQL, self.BATCH)
            assert not {"F Ltd", "G Ltd"} & self._names(duckdb_store), (
                "must not commit inside the caller's txn"
            )
            duck.execute("INSERT INTO entities (name, entity_type) VALUES ('H', 'company')")
            duck.execute("ROLLBACK")
            assert not {"F Ltd", "G Ltd", "H"} & self._names(duckdb_store), (
                "the caller's rollback undoes the batch"
            )
        finally:
            duck.close()

    def test_batch_inside_a_with_block_is_the_callers_to_roll_back(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            with pytest.raises(RuntimeError, match="boom"):
                with duck:
                    duck.executemany(self.SQL, self.BATCH)
                    raise RuntimeError("boom")
            assert not {"F Ltd", "G Ltd"} & self._names(duckdb_store)
        finally:
            duck.close()

    def test_cursor_reports_the_batch_not_the_trailing_commit(self, duckdb_store, tmp_path):
        """The raw connection keeps ONE result: after the proxy's COMMIT its
        rowcount is -1 and its description is the COMMIT's. The batch's own
        rowcount / columns / rows must survive on the returned cursor."""
        duck = connect_funnel(duckdb_store)
        raw = duckdb.connect(str(tmp_path / "raw.duckdb"))
        try:
            cur = duck.executemany(self.SQL, self.BATCH)
            got = cur.fetchall()
            raw.execute(ENTITIES_DDL)
            raw.executemany(self.SQL, self.BATCH)
            assert cur.rowcount == raw.rowcount
            assert got and got[0].keys() == tuple(d[0] for d in raw.description)
            assert [tuple(r) for r in got] == [tuple(r) for r in raw.fetchall()]
            assert cur.fetchone() is None
        finally:
            raw.close()
            duck.close()

    def test_cursor_handle_reports_the_batch_too(self, duckdb_store):
        duck = connect_funnel(duckdb_store)
        try:
            handle = duck.cursor().executemany(self.SQL, self.BATCH)
            assert [d[0] for d in handle.description] == ["Count"]
            assert handle.rowcount == len(self.BATCH)
        finally:
            duck.close()


# --- S6/S3: row sharp edges + cross-catalog ghosting ------------------------


def test_duckdb_row_integer_out_of_range_raises_index_error(duckdb_store):
    """S6: integer access mirrors the tuple/sqlite3.Row prototypes —
    KeyError is reserved for NAME misses, which DuckDBRow keeps."""
    con = connect_funnel(duckdb_store)
    try:
        row = con.execute("SELECT name FROM entities ORDER BY name LIMIT 1").fetchone()
        assert row[0] == "A Ltd" and row[-1] == "A Ltd"
        with pytest.raises(IndexError, match="tuple index out of range"):
            row[1]
        with pytest.raises(IndexError, match="tuple index out of range"):
            row[-2]
        with pytest.raises(KeyError):
            row["missing"]
    finally:
        con.close()


def test_attached_mirror_does_not_ghost_duckdb_introspection(duckdb_store, tmp_path):
    """S3: information_schema is catalog-scoped; an ATTACHed mirror with a
    same-named table must not double columns or resurrect a dropped table."""
    mirror = tmp_path / "mirror.duckdb"
    m = duckdb.connect(str(mirror))
    m.execute("CREATE TABLE entities (mirror_only VARCHAR)")
    m.close()
    con = connect_funnel(duckdb_store)
    try:
        con.execute(f"ATTACH '{mirror}' AS fin")  # noqa: S608  # tmp_path-only test fixture
        assert [c["name"] for c in table_info(con, "entities")] == [
            "name",
            "entity_type",
            "ticker",
        ]
        assert table_exists(con, "entities") is True
        con.execute("DROP TABLE entities")
        assert table_exists(con, "entities") is False
        assert quick_check(con) == ["ok"]
    finally:
        con.close()
