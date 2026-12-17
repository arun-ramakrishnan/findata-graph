"""Unit pin: created_at survives the S0 prune for unchanged hyperedges."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import duckdb  # noqa: E402

from helpers.graph import derive_hyperedges as dh  # noqa: E402

OLD = "2026-12-01 09:00:00"


def _store(tmp_path):
    con = duckdb.connect(str(tmp_path / "h.duckdb"))
    con.execute(
        "CREATE TABLE hyper_edges (id BIGINT, edge_type VARCHAR, label VARCHAR, "
        "weight DOUBLE, source_ref VARCHAR, created_at TIMESTAMP DEFAULT current_timestamp)"
    )
    con.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, weight, source_ref, created_at) "
        "VALUES (1, 'subsidiary', 'Old Parent', 1.0, 'derive:hyperedges:subsidiary_of', ?),"
        "(2, 'subsidiary', 'Dropped Parent', 1.0, 'derive:hyperedges:subsidiary_of', ?)",
        [OLD, OLD],
    )
    con.commit()
    return con


def test_restore_puts_the_old_stamp_on_the_surviving_label(tmp_path):
    con = _store(tmp_path)
    stamps = dh._capture_created_stamps(con, ["subsidiary"])
    assert set(stamps) == {("subsidiary", "Old Parent"), ("subsidiary", "Dropped Parent")}
    # the prune deletes; the apply re-inserts Old Parent (unchanged) only —
    # Dropped Parent fell below the threshold and is gone
    con.execute("DELETE FROM hyper_edges WHERE id IN (1, 2)")
    con.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, weight, source_ref) "
        "VALUES (3, 'subsidiary', 'Old Parent', 1.0, 'derive:hyperedges:subsidiary_of')"
    )
    restored = dh._restore_created_stamps(con, stamps)
    row = con.execute("SELECT created_at FROM hyper_edges WHERE label = 'Old Parent'").fetchone()
    assert str(row[0]) == OLD  # the re-insert did not re-stamp unchanged content
    assert restored == 1
    con.close()


def test_restore_takes_the_literal_values_path_on_the_wire(tmp_path, monkeypatch):
    """A wire conn cannot plan UPDATE ... FROM a registered relation, so the
    restore renders literal VALUES instead; same rows, same stamps."""
    from helpers.core import duckdb_shared as ds

    monkeypatch.setattr(ds, "on_wire", lambda _conn: True)
    con = _store(tmp_path)
    stamps = dh._capture_created_stamps(con, ["subsidiary"])
    con.execute("DELETE FROM hyper_edges WHERE id IN (1, 2)")
    con.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, weight, source_ref) "
        "VALUES (3, 'subsidiary', 'Old Parent', 1.0, 'derive:hyperedges:subsidiary_of')"
    )
    assert dh._restore_created_stamps(con, stamps) == 1
    row = con.execute("SELECT created_at FROM hyper_edges WHERE label = 'Old Parent'").fetchone()
    assert str(row[0]) == OLD
    con.close()


def test_capture_reads_only_the_derived_rows_of_the_given_families(tmp_path):
    con = _store(tmp_path)
    con.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, weight, source_ref) "
        "VALUES (4, 'supply', 'ACME', 1.0, 'derive:hyperedges:supplier_to')"
    )
    stamps = dh._capture_created_stamps(con, ["supply"])
    assert list(stamps) == [("supply", "ACME")]
    con.close()
