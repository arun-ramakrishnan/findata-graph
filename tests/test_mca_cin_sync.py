"""Unit tests for the mca_cin sidecar writer (helpers/maintenance/mca_cin_sync.py)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from helpers.maintenance import mca_cin_sync as mc


def _row(name: str, cin: str) -> dict:
    return {
        "entity_name": name,
        "cin": cin,
        "mca_name": name,
        "status": "Active",
        "class": "Public",
        "pba": "test",
        "state": "Maharashtra",
        "via": "test",
        "query": name,
        "fetched_at": "2026-11-28",
    }


def _table(db: Path) -> list[tuple[str, str]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute("SELECT entity_name, cin FROM mca_cin ORDER BY entity_name").fetchall()
    finally:
        con.close()


def test_rebuild_replaces_the_table(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mc, "SOURCES_DB", tmp_path / "sources.duckdb")
    mc._write_duckdb({"A Ltd": _row("A Ltd", "CIN-A"), "B Ltd": _row("B Ltd", "CIN-B")})
    mc._write_duckdb({"A Ltd": _row("A Ltd", "CIN-A2")})
    assert _table(tmp_path / "sources.duckdb") == [("A Ltd", "CIN-A2")]


def test_failed_rebuild_leaves_the_previous_table_standing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DROP + CREATE + INSERT are ONE transaction: a row the engine cannot
    bind must not cost the operator the table that was there before."""
    monkeypatch.setattr(mc, "SOURCES_DB", tmp_path / "sources.duckdb")
    mc._write_duckdb({"A Ltd": _row("A Ltd", "CIN-A")})
    bad = _row("Z Ltd", "CIN-Z")
    bad["cin"] = {"not", "a string"}  # no python set -> VARCHAR conversion in duckdb
    with pytest.raises(duckdb.Error, match="Unable to transform python value"):
        mc._write_duckdb({"A Ltd": _row("A Ltd", "CIN-A2"), "Z Ltd": bad})
    assert _table(tmp_path / "sources.duckdb") == [("A Ltd", "CIN-A")]
