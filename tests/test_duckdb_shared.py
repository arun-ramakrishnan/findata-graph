"""Unit tests for the quack wire helpers (helpers/core/duckdb_shared.py).

The parameter-inlining class is load-bearing for the whole wire lane: the
quack extension drops bound parameters on any table-reading query, so
`inline_params` is what makes prepared SQL work at all. These tests pin
the rendering rules without needing a live server.
"""

from __future__ import annotations

import json
import os
import socket

import datetime as dt

import duckdb
import pytest

from helpers.core import duckdb_shared as ds


class TestSqlLit:
    def test_none_becomes_null(self):
        assert ds.sql_lit(None) == "NULL"

    def test_booleans(self):
        assert ds.sql_lit(True) == "TRUE"
        assert ds.sql_lit(False) == "FALSE"

    def test_numbers_are_bare(self):
        assert ds.sql_lit(7) == "7"
        assert ds.sql_lit(-3) == "-3"
        assert ds.sql_lit(1.5) == "1.5"

    def test_nan_and_infinity_are_cast(self):
        assert ds.sql_lit(float("nan")) == "'NaN'::DOUBLE"
        assert ds.sql_lit(float("inf")) == "'Infinity'::DOUBLE"

    def test_strings_double_their_quotes(self):
        assert ds.sql_lit("abc") == "'abc'"
        assert ds.sql_lit("O'Brien") == "'O''Brien'"

    def test_bytes_are_hex_blobs(self):
        # one \xNN escape per byte (DuckDB blob-literal syntax)
        assert ds.sql_lit(b"\x00\xff") == "'\\x00\\xff'::BLOB"

    def test_dates_datetimes_times_are_iso_cast(self):
        assert ds.sql_lit(dt.date(2026, 12, 17)) == "'2026-12-17'::DATE"
        assert (
            ds.sql_lit(dt.datetime(2026, 12, 17, 15, 33))
            == "'2026-12-17 15:33:00'::TIMESTAMP"
        )
        assert (
            ds.sql_lit(dt.datetime(2026, 12, 17, 15, 33, tzinfo=dt.timezone.utc))
            == "'2026-12-17T15:33:00+00:00'::TIMESTAMPTZ"
        )
        assert ds.sql_lit(dt.time(9, 30)) == "'09:30:00'::TIME"


class TestInlineParams:
    def test_no_params_returns_sql_unchanged(self):
        assert ds.inline_params("SELECT 1", []) == "SELECT 1"

    def test_positional_question_mark(self):
        assert ds.inline_params("SELECT $1", ["a"]) == "SELECT 'a'"

    def test_question_mark_placeholder(self):
        assert ds.inline_params("SELECT ? AS x", ["a"]) == "SELECT 'a' AS x"

    def test_one_based_indexed_placeholder(self):
        assert ds.inline_params("SELECT $1, $2", ["a", "b"]) == "SELECT 'a', 'b'"

    def test_named_placeholder_with_dict(self):
        assert ds.inline_params("SELECT $name", {"name": "x"}) == "SELECT 'x'"

    def test_numeric_key_in_dict(self):
        assert ds.inline_params("SELECT $1", {1: "x"}) == "SELECT 'x'"

    def test_quotes_in_values_are_escaped(self):
        assert ds.inline_params("SELECT $1", ["O'Brien"]) == "SELECT 'O''Brien'"

    def test_none_value_renders_null(self):
        assert ds.inline_params("SELECT $1", [None]) == "SELECT NULL"

    def test_missing_value_raises(self):
        with pytest.raises(ValueError, match="not enough parameters"):
            ds.inline_params("SELECT $1", [])

    def test_missing_named_value_raises(self):
        with pytest.raises(ValueError, match="no value for parameter"):
            ds.inline_params("SELECT $name", {"other": "x"})

    def test_too_few_sequence_values_raises(self):
        with pytest.raises(ValueError, match="not enough parameters"):
            ds.inline_params("SELECT $1, $2", ["a"])

    def test_named_placeholder_needs_a_dict(self):
        with pytest.raises(ValueError, match="needs a dict"):
            ds.inline_params("SELECT $name", ["a"])

    def test_placeholders_inside_string_literals_are_ignored(self):
        sql = "SELECT 'has ? inside' AS a, $1 AS b"
        assert ds.inline_params(sql, ["v"]) == "SELECT 'has ? inside' AS a, 'v' AS b"

    def test_placeholders_inside_comments_are_ignored(self):
        sql = "SELECT 1 -- ? not a param\n, $1 AS b"
        assert ds.inline_params(sql, ["v"]) == "SELECT 1 -- ? not a param\n, 'v' AS b"

    def test_repeated_placeholder_uses_its_value_each_time(self):
        assert ds.inline_params("SELECT $1, $1", ["v"]) == "SELECT 'v', 'v'"


class TestDiscovery:
    def test_missing_discovery_file_reads_as_empty(self, tmp_path):
        assert ds.load_discovery(tmp_path / "absent.json") == {}

    def test_discovery_without_pid_reads_as_empty(self, tmp_path):
        p = tmp_path / "disc.json"
        p.write_text(json.dumps({"alias": {"uri": "quack:localhost:1", "token": "t"}}))
        assert ds.load_discovery(p) == {}

    def test_dead_pid_entry_is_dropped(self, tmp_path):
        p = tmp_path / "disc.json"
        p.write_text(
            json.dumps(
                {
                    "alias": {
                        "uri": "quack:localhost:1",
                        "token": "t",
                        "pid": 999_999_999,
                        "path": str(tmp_path / "x.duckdb"),
                    }
                }
            )
        )
        assert ds.load_discovery(p) == {}

    def test_live_pid_entry_is_kept(self, tmp_path):
        p = tmp_path / "disc.json"
        p.write_text(
            json.dumps(
                {
                    "alias": {
                        "uri": "quack:localhost:1",
                        "token": "t",
                        "pid": os.getpid(),
                        "path": str(tmp_path / "x.duckdb"),
                    }
                }
            )
        )
        loaded = ds.load_discovery(p)
        assert loaded is not None
        assert set(loaded) == {"alias"}

    def test_dead_pid_but_reachable_endpoint_is_kept(self, tmp_path):
        # Namespace-hidden server: pid invisible to us, but the wire port
        # accepts connections -> the entry must be kept (S2 fallback).
        srv = socket.socket()
        try:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            p = tmp_path / "disc.json"
            p.write_text(
                json.dumps(
                    {
                        "alias": {
                            "uri": f"quack:127.0.0.1:{port}",
                            "token": "t",
                            "pid": 999_999_999,
                            "path": str(tmp_path / "x.duckdb"),
                        }
                    }
                )
            )
            loaded = ds.load_discovery(p)
            assert set(loaded) == {"alias"}
        finally:
            srv.close()

    def test_dead_pid_unreachable_endpoint_is_dropped(self, tmp_path):
        # Dead pid AND dead endpoint (closed port) -> entry dropped.
        srv = socket.socket()
        try:
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
        finally:
            srv.close()
        p = tmp_path / "disc.json"
        p.write_text(
            json.dumps(
                {
                    "alias": {
                        "uri": f"quack:127.0.0.1:{port}",
                        "token": "t",
                        "pid": 999_999_999,
                        "path": str(tmp_path / "x.duckdb"),
                    }
                }
            )
        )
        assert ds.load_discovery(p) == {}

    def test_is_served_is_false_without_discovery(self, tmp_path):
        assert ds.is_served(tmp_path / "x.duckdb", discovery=tmp_path / "absent.json") is False

    def test_assert_not_served_is_quiet_when_unserved(self, tmp_path):
        ds.assert_not_served(tmp_path / "x.duckdb", discovery=tmp_path / "absent.json")


class TestConnectSharedUnsigned:
    """connect_shared stays a PLAIN connect — no ambient
    allow_unsigned_extensions. The vendored-build flag and its generic
    helper were retired 2026-11-20 when the signed 2.0.1 distribution
    arrived; nothing loads an unsigned extension over a shared con."""

    def test_file_mode_connect_is_plain(self, tmp_path):
        db = tmp_path / "plain.duckdb"
        con = ds.connect_shared(str(db), read_only=False, discovery=tmp_path / "absent.json")
        try:
            flag = con.execute("SELECT current_setting('allow_unsigned_extensions')").fetchone()[0]
        finally:
            con.close()
        assert flag is False  # duckdb 2.0 surfaces the setting as BOOLEAN


class TestMemoryCapThreads:
    """FINDATA_DUCKDB_THREADS env-gates a DuckDB thread-pool cap (the perf
    lane sets it so a leg cannot saturate every core); unset keeps DuckDB's
    own default."""

    def test_unset_env_has_no_threads_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("FINDATA_DUCKDB_THREADS", raising=False)
        config = ds.memory_cap_config()["config"]
        assert "threads" not in config

    def test_env_sets_threads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FINDATA_DUCKDB_THREADS", "2")
        config = ds.memory_cap_config()["config"]
        assert config["threads"] == 2
        assert config["memory_limit"] == ds.MEMORY_LIMIT

    def test_garbage_env_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FINDATA_DUCKDB_THREADS", "two")
        assert "threads" not in ds.memory_cap_config()["config"]

    def test_zero_and_negative_env_are_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FINDATA_DUCKDB_THREADS", "0")
        assert "threads" not in ds.memory_cap_config()["config"]
        monkeypatch.setenv("FINDATA_DUCKDB_THREADS", "-2")
        assert "threads" not in ds.memory_cap_config()["config"]


class TestWriteTxn:
    """write_txn: ONE transaction around a raw duckdb.connect writer. The
    house proxy batches on its own; a raw connection auto-commits every
    statement, which is one fsync per row inside an executemany."""

    DDL = "CREATE TABLE t (name VARCHAR)"

    @staticmethod
    def _names(db) -> list[str]:
        con = duckdb.connect(str(db), read_only=True)
        try:
            return [r[0] for r in con.execute("SELECT name FROM t ORDER BY name").fetchall()]
        finally:
            con.close()

    def test_clean_exit_commits(self, tmp_path) -> None:
        db = tmp_path / "w.duckdb"
        con = duckdb.connect(str(db), **ds.memory_cap_config())
        try:
            with ds.write_txn(con):
                con.execute(self.DDL)
                con.executemany("INSERT INTO t VALUES (?)", [("A Ltd",), ("B Ltd",)])
        finally:
            con.close()
        assert self._names(db) == ["A Ltd", "B Ltd"]

    def test_exception_rolls_back_everything_and_propagates(self, tmp_path) -> None:
        db = tmp_path / "w.duckdb"
        con = duckdb.connect(str(db), **ds.memory_cap_config())
        try:
            with ds.write_txn(con):
                con.execute(self.DDL)
                con.execute("INSERT INTO t VALUES ('A Ltd')")
            with pytest.raises(RuntimeError, match="boom"):
                with ds.write_txn(con):
                    con.execute("DELETE FROM t")
                    con.execute("INSERT INTO t VALUES ('B Ltd')")
                    raise RuntimeError("boom")
            # the same connection still transacts after the rollback
            with ds.write_txn(con):
                con.execute("INSERT INTO t VALUES ('C Ltd')")
        finally:
            con.close()
        assert self._names(db) == ["A Ltd", "C Ltd"]

    def test_nested_block_fails_loudly_and_leaves_nothing_half_committed(self, tmp_path) -> None:
        """Not reentrant: duckdb refuses a second BEGIN and aborts the outer
        transaction, so a nested block can never look like it joined."""
        con = duckdb.connect(str(tmp_path / "w.duckdb"), **ds.memory_cap_config())
        try:
            with ds.write_txn(con):
                con.execute(self.DDL)
            with pytest.raises(duckdb.TransactionException, match="within a transaction"):
                with ds.write_txn(con):
                    con.execute("INSERT INTO t VALUES ('A Ltd')")
                    with ds.write_txn(con):
                        con.execute("INSERT INTO t VALUES ('B Ltd')")
            con.execute("CREATE TABLE probe (n INT)")  # connection still usable
        finally:
            con.close()
        assert self._names(tmp_path / "w.duckdb") == []
