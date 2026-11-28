"""model_analytics load-CLI failure semantics.

A dead loader must fail the run (parity with agent_traces.load: the
load_log error row lands via autocommit, then raise) — the old swallow let
a failed source exit 0, skip the backup refresh, and still pass the lane.
"""

from __future__ import annotations

import duckdb
import pytest

from helpers.analytics import model_analytics as ma


class _StubTimer:
    """Stands in for maint_timing.RunTimer — no gate_runs.duckdb writes."""

    def __init__(self, *args, **kwargs) -> None:
        self.phases: list[str] = []

    def record_phase(self, name: str, *_args, **_kwargs) -> None:
        self.phases.append(name)

    def finish(self, *_args, **_kwargs) -> None:
        self.phases.append("finish")


def _load_log(tmp_path, monkeypatch, loaders, source: str = "all"):
    db = tmp_path / "model_usage.duckdb"
    monkeypatch.setattr(ma, "LOADERS", loaders)
    import sys

    monkeypatch.setattr(sys, "argv", ["model_analytics", "load", source, "--db", str(db)])
    import helpers.maintenance.maint_timing as mt

    monkeypatch.setattr(mt, "RunTimer", _StubTimer)
    return db


def test_failed_loader_raises_and_logs_error(tmp_path, monkeypatch) -> None:
    """zai (first by the api-first ordering) dies → error row, then raise —
    the remaining loader never runs."""

    def dead_loader(con, since):
        raise RuntimeError("source down")

    ran: list[str] = []

    def ok_loader(con, since):
        ran.append("opencode")
        return 3

    db = _load_log(tmp_path, monkeypatch, {"zai": dead_loader, "opencode": ok_loader})
    with pytest.raises(RuntimeError, match="source down"):
        ma.main()
    assert ran == []  # aborted before the family loaders
    con = duckdb.connect(str(db))
    try:
        rows = con.execute("select source, rows, status from load_log").fetchall()
    finally:
        con.close()
    assert rows == [("zai", -1, "error")]


def test_ok_loader_logs_ok_and_finishes(tmp_path, monkeypatch) -> None:
    db = _load_log(tmp_path, monkeypatch, {"zai": lambda con, since: 5}, source="zai")
    ma.main()  # must not raise
    con = duckdb.connect(str(db))
    try:
        rows = con.execute("select source, rows, status from load_log").fetchall()
    finally:
        con.close()
    assert rows == [("zai", 5, "ok")]
