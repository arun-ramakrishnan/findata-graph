#!/usr/bin/env python3
"""agent_traces report null handling — synthetic dsh/opencode rows only.

dsh has no cache split, reasoning or cost: those columns land NULL. The
report must label unrecorded values (`-`/coverage) instead of crashing or
dropping fresh input from the context total.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

import duckdb

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from helpers.analytics import agent_traces  # noqa: E402

DAY = "2026-12-04"
REQ_COLS = (
    "(source, request_id, session_id, model, day, ttft_ms, duration_ms,"
    " input, output, reasoning, cache_read, retry_count, cancelled,"
    " error_type, cost_usd, cost_basis)"
)


def _con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(agent_traces.SCHEMA)
    con.execute(
        f"INSERT INTO fact_model_request {REQ_COLS} VALUES "  # noqa: S608  # constants, not user input
        f"('dsh', 'r-dsh', 'sess-dsh', 'M-dsh', DATE '{DAY}', NULL, 1000,"
        " 100, 20, NULL, NULL, NULL, FALSE, NULL, NULL, NULL),"
        f"('opencode', 'r-oc', 'sess-oc', 'M-oc', DATE '{DAY}', 100, 500,"
        " 10, 5, 2, 40, 2, FALSE, NULL, 0.0123, 'rate:test')"
    )
    con.execute(
        f"INSERT INTO fact_model_request {REQ_COLS} VALUES "  # noqa: S608  # constants, not user input
        f"('zcode', 'r-z', 'sess-z', 'M-z', DATE '{DAY}', NULL, 700,"
        " 7, 4, 0, 3, 0, FALSE, NULL, NULL, NULL)"
    )
    con.execute(
        "UPDATE fact_model_request SET provider = 'plan-x', query_source = 'main_turn' WHERE request_id = 'r-z'"
    )
    con.execute(
        "INSERT INTO dim_session (source, session_id, day, compactions) VALUES "  # noqa: S608  # constants, not user input
        f"('dsh', 'sess-dsh', DATE '{DAY}', NULL),"
        f"('opencode', 'sess-oc', DATE '{DAY}', 1)"
    )
    return con


def test_spend_rows_labels_unrecorded_cache_and_cost() -> None:
    rows = {r["source"]: r for r in agent_traces.spend_rows(_con(), DAY)}
    dsh = rows["dsh"]
    assert dsh["cache_read"] is None
    assert dsh["cost_usd"] is None
    assert dsh["cache_reqs"] == 0
    assert dsh["cache_read_coverage"] == "0/1"
    assert dsh["cost_coverage"] == "not-materialized"
    oc = rows["opencode"]
    assert oc["cache_read"] == 40
    assert oc["cost_usd"] == 0.0123
    assert oc["cache_reqs"] == 1
    assert oc["cache_read_coverage"] == "1/1"


def test_overhead_tax_counts_null_cache_input_in_context() -> None:
    rows = agent_traces.overhead_tax_rows(_con(), DAY)
    bucket = next(r for r in rows if r["bucket"] == "(no query_source)")
    assert bucket["reqs"] == 2
    assert bucket["fresh_input"] == 110
    assert bucket["cached"] == 40
    # dsh's 100 fresh input tokens are counted even though cache_read is NULL.
    assert bucket["context_tokens"] == 150
    assert bucket["fresh_input"] + bucket["cached"] == bucket["context_tokens"]
    assert bucket["cache_reqs"] == 1
    assert bucket["cache_read_coverage"] == "1/2"


def test_report_text_renders_placeholders_not_none() -> None:
    buf = io.StringIO()
    only = (
        "model_latency,reasoning_ratio,overhead_tax,spend,plan_routing,"
        "session_economics,context_lifecycle"
    )
    with contextlib.redirect_stdout(buf):
        agent_traces.report(_con(), DAY, as_json=False, only=only)
    text = buf.getvalue()
    assert "None" not in text
    assert "cached -" in text
    assert "cache 0/1" in text
    assert "[not-materialized reqs, cache 0/1, basis unspecified]" in text
    assert "(fresh 110 / cached 40)" in text
    assert "cache 1/2]" in text
    assert "reasoning -" in text
    assert "= -%" in text
    assert "retries -" in text
    assert "[not-materialized, -]" in text
    assert "session-cost -" in text
    assert "churn -" in text
    assert "peak ctx - Mtok" in text


def test_report_json_preserves_null_semantics() -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        agent_traces.report(_con(), DAY, as_json=True, only="spend,overhead_tax")
    data = json.loads(buf.getvalue())
    dsh = next(r for r in data["spend"] if r["source"] == "dsh")
    assert dsh["cache_read"] is None
    assert dsh["cost_usd"] is None
    assert dsh["cache_read_coverage"] == "0/1"
    bucket = next(r for r in data["overhead_tax"] if r["bucket"] == "(no query_source)")
    assert bucket["context_tokens"] == 150
    assert bucket["cache_read_coverage"] == "1/2"
