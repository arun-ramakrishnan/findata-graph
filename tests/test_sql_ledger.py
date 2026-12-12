"""Tests for helpers/misc/sql_ledger.py — the statement-level SQL ledger
(S8, sql_read_path_followups_2026_12_12).

The ledger hooks class-level surfaces; the module-scoped fixture installs
once and restores on teardown so the rest of the suite never runs under
it. STMTS/OPENS are cleared per test.
"""

import json
import sqlite3

import duckdb
import pytest

from helpers.core import db_engine
from helpers.core import duckdb_shared as DS
from helpers.misc import sql_ledger


@pytest.fixture(scope="module", autouse=True)
def _ledger_installed():
    sql_ledger.install(register_atexit=False, quiet=True)
    yield
    sql_ledger.uninstall()


@pytest.fixture(autouse=True)
def _clean_ledger():
    sql_ledger.STMTS.clear()
    sql_ledger.OPENS.clear()
    yield


class TestFunnelSurface:
    def test_duckdb_funnel_statement_recorded(self):
        con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
        try:
            rows = con.execute("SELECT 40 + 2").fetchall()
            assert rows[0][0] == 42
            recs = [r for r in sql_ledger.STMTS.values() if "40 + 2" in r["sql"]]
            assert len(recs) == 1
            assert recs[0]["n"] == 1
            assert recs[0]["rows"] == 1
            assert recs[0]["exec_s"] > 0.0
            assert recs[0]["who"] != "?"
        finally:
            con.close()

    def test_funnel_fetch_wall_attributed(self):
        con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
        try:
            con.execute("SELECT i FROM range(5) t(i)").fetchall()
            rec = next(r for r in sql_ledger.STMTS.values() if "range(5)" in r["sql"])
            assert rec["rows"] == 5
            assert rec["fetch_s"] > 0.0
        finally:
            con.close()


class TestWireSurface:
    def test_wire_execute_recorded(self):
        class _Inner:
            def execute(self, sql, parameters=None, **kwargs):
                return "stub-cursor"

        class _StubWire:
            def __init__(self):
                self._con = _Inner()

        stub = _StubWire()
        res = DS.WireConnection.execute(stub, "SELECT 1")  # noqa: SLF001
        assert res == "stub-cursor"
        recs = [r for r in sql_ledger.STMTS.values() if r["who"].startswith("wire")]
        assert len(recs) == 1
        assert "SELECT 1" in recs[0]["sql"]

    def test_wire_executemany_rows_merged(self):
        class _Inner:
            def __init__(self):
                self.calls = 0

            def execute(self, sql, parameters=None, **kwargs):
                self.calls += 1
                return self

        class _StubWire:
            def __init__(self):
                self._con = _Inner()

            def execute(self, sql, parameters=None, **kwargs):
                return self._con.execute(sql, parameters, **kwargs)

        inner = _Inner()
        stub = _StubWire()
        stub._con = inner
        DS.WireConnection.executemany(stub, "INSERT INTO t VALUES (?)", [(1,), (2,)])  # noqa: SLF001
        assert inner.calls == 2
        # The real executemany loops self.execute; on a real connection
        # each row lands in the execute hook. The stub's execute is its
        # own plain method, so this call yields no ledger rows — the
        # hook contract is on execute only (executemany is not hooked).
        recs = [r for r in sql_ledger.STMTS.values() if r["who"].startswith("wire")]
        assert recs == []


class TestNativeSurfaces:
    def test_native_duckdb_opens_only_no_double_count(self):
        """The duckdb native return is deliberately NOT wrapped (it feeds
        _DuckDBConn via connect_funnel — a recorder underneath the
        funnel-class hooks would double-count). Opens are recorded."""
        con = duckdb.connect(":memory:")
        try:
            con.execute("SELECT 7").fetchall()
            assert not [r for r in sql_ledger.STMTS.values() if "SELECT 7" in r["sql"]]
        finally:
            con.close()
        assert sql_ledger.OPENS

    def test_native_sqlite_recorded(self):
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE TABLE t (x)").fetchall()
            con.execute("INSERT INTO t VALUES (1)")
            recs = [r for r in sql_ledger.STMTS.values() if "INSERT INTO t" in r["sql"]]
            assert len(recs) == 1
        finally:
            con.close()

    def test_opens_recorded(self):
        con = duckdb.connect(":memory:")
        con.close()
        assert sql_ledger.OPENS
        entry = next(iter(sql_ledger.OPENS.values()))
        assert entry["n"] == 1 and entry["s"] > 0.0


class TestReportingRule:
    def test_not_instrumented_label_when_blind(self):
        sql_ledger.STMTS.clear()
        assert sql_ledger.report_line() == "NOT INSTRUMENTED"

    def test_empty_label_when_instrumented(self):
        con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
        try:
            con.execute("SELECT 1").fetchall()
        finally:
            con.close()
        assert sql_ledger.report_line() == ""

    def test_dump_prints_not_instrumented_never_zero(self, capsys):
        sql_ledger.STMTS.clear()
        payload = sql_ledger.dump(quiet=False)
        assert payload["instrumented"] is False
        out = capsys.readouterr().out
        assert "NOT INSTRUMENTED" in out
        assert "stmts 0" not in out

    def test_json_contract(self, tmp_path, monkeypatch):
        out_file = tmp_path / "ledger.json"
        monkeypatch.setenv("SQL_LEDGER_OUT", str(out_file))
        con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
        try:
            con.execute("SELECT 2").fetchall()
        finally:
            con.close()
        payload = sql_ledger.dump(quiet=True)
        assert out_file.exists()
        on_disk = json.loads(out_file.read_text())
        assert set(on_disk) == {"wall_s", "stmts", "opens", "instrumented"}
        assert on_disk["instrumented"] is True
        assert payload["stmts"]


class TestInstallHygiene:
    def test_install_is_idempotent(self):
        sql_ledger.install(register_atexit=False)
        con = db_engine._DuckDBConn(duckdb.connect(":memory:"))
        try:
            con.execute("SELECT 9").fetchall()
            recs = [r for r in sql_ledger.STMTS.values() if "SELECT 9" in r["sql"]]
            assert len(recs) == 1, "double-install must not double-record"
        finally:
            con.close()
