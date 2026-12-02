"""SQL plan guards (sql_lint_fuzz lane B verdict).

The 2026-12-02 EXPLAIN probe found DuckDB 2.0.1 plan shape CANNOT see
expression-key slowdowns (the CASE-swapped join keys that cost 830ms vs
172ms still plan as ``Hash Join``) — so wall-time regressions stay owned
by tests/run_perf_benchmarks.py, not by EXPLAIN. What plan shape DOES pin
structurally is the equi-join contract: a dropped/renamed equality
predicate on the name_token pair self-join degrades to a nested-loop /
BLOCKWISE cross product. These tests pin that contract (and prove the
guard has teeth via the degraded-plan negative control).
"""

import duckdb
import pytest

from helpers.maintenance import name_token_candidates as ntc

pytest.importorskip("duckdb")

_NAMES = [
    "Tata Motors",
    "Tata Steel",
    "Tata Chemicals",
    "Mahindra & Mahindra",
    "Mahindra CIE",
    "Reliance Industries",
    "Adani Enterprises",
    "Adani Power",
] + [f"Alpha {i} Industries" for i in range(40)]


class _SpyConn:
    """DuckDBPyConnection.execute is a read-only attribute — proxy instead."""

    def __init__(self, con):
        self._con = con
        self.grabbed: tuple[str, tuple] | None = None

    def execute(self, query, *args):
        self.grabbed = (query, args)
        return self._con.execute(query, *args)

    def __getattr__(self, name):
        return getattr(self._con, name)


def _grab_pair_statement():
    """Run the SQL arm on a scratch store and capture its statement+params.

    Returns the OPEN conn — the statement reads ``_ntc_names``, registered
    by the arm on this very connection, so EXPLAIN must run here too.
    Caller closes.
    """
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    spy = _SpyConn(con)
    ntc._generate_candidates_sql(spy, names=_NAMES, max_df=5, strict=False)
    assert spy.grabbed is not None, "SQL arm issued no statement"
    q, args = spy.grabbed
    params = tuple(args[0]) if len(args) == 1 and isinstance(args[0], list) else args
    return con, q, params


def _plan_for(con, q: str, params: tuple) -> str:
    return con.execute("EXPLAIN " + q, params).fetchone()[1]


def test_pair_join_keeps_hash_join_contract():
    con, q, params = _grab_pair_statement()
    try:
        plan = _plan_for(con, q, params)
    finally:
        con.close()
    assert "Hash Join" in plan, "pair enumeration lost the equi-join path"
    assert "Nested Loop" not in plan and "BLOCKWISE" not in plan


def test_guard_has_teeth_dropped_equality_degrades_plan():
    con, q, params = _grab_pair_statement()
    try:
        assert "a.tok = b.tok" in q, "pair join predicate moved — update the control"
        degraded = q.replace("a.tok = b.tok AND ", "")
        plan = _plan_for(con, degraded, params)
    finally:
        con.close()
    # other equi-joins in the statement stay hash; the PAIR join goes nested-loop
    assert "Nested Loop" in plan, "negative control no longer degrades"
