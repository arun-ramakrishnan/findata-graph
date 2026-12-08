#!/usr/bin/env python3
"""Pins for the note-less sector backfill (E5a exception lane).

``helpers/misc/backfill_sector_labels.py`` labels exchange-seeded stubs that
hold no company note (so sync_tags' note-tag derivation cannot reach them)
from an evidence-carrying map. The contracts pinned here:

- validation is all-or-nothing: unknown sector / missing entity / duplicate /
  non-company row blocks the batch (no partial apply);
- the column fill never clobbers an authored ``sector_classification`` and
  stamps ``last_updated``;
- the membership write goes through the canonical sector hyperedge family
  and is idempotent on re-run.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from helpers.graph.sector_membership import SECTOR_HYPER_TYPE
from helpers.misc.backfill_sector_labels import _apply_column, run, validate


def _sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT, "
        "sector_classification TEXT, last_updated TEXT)"
    )
    conn.execute(
        "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "edge_type TEXT NOT NULL, label TEXT NOT NULL, source_ref TEXT, "
        "properties TEXT, UNIQUE(edge_type, label))"
    )
    conn.execute(
        "CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT, "
        "valid_from TEXT, valid_to TEXT, PRIMARY KEY(edge_id, entity_name))"
    )
    conn.executemany(
        "INSERT INTO entities (name, entity_type, sector_classification) VALUES (?,?,?)",
        [("Stub Co", "company", None), ("Authored Co", "company", "Banking")],
    )
    conn.commit()


def test_validate_blocks_bad_rows():
    entities = {"Stub Co": ("company", None), "Authored Co": ("company", "Banking")}
    rows = [
        {"name": "Stub Co", "sector": "Chemicals"},
        {"name": "Stub Co", "sector": "Chemicals"},  # duplicate
        {"name": "Ghost Co", "sector": "Chemicals"},  # no entity
        {"name": "Authored Co", "sector": "Not_A_Sector"},  # vocabulary
    ]
    errors = validate(rows, entities)
    assert any("duplicate" in e for e in errors)
    assert any("no entity row" in e for e in errors)
    assert any("not in CANONICAL_SECTORS" in e for e in errors)


def test_apply_column_duckdb_fills_only_empty():
    duckdb = pytest.importorskip("duckdb")
    conn = duckdb.connect(":memory:")
    conn.execute(
        "CREATE TABLE entities (name VARCHAR PRIMARY KEY, entity_type VARCHAR, "
        "sector_classification VARCHAR, last_updated VARCHAR)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?,?,?,?)",
        [
            ("Stub Co", "company", None, None),
            ("Authored Co", "company", "Banking", None),
        ],
    )
    filled = _apply_column(conn, [("Chemicals", "Stub Co"), ("Metals", "Authored Co")], "now")
    assert filled == 1
    assert conn.execute(
        "SELECT sector_classification, last_updated FROM entities WHERE name = 'Stub Co'"
    ).fetchone() == ("Chemicals", "now")
    assert conn.execute(
        "SELECT sector_classification FROM entities WHERE name = 'Authored Co'"
    ).fetchone() == ("Banking",)
    conn.close()


def test_run_sqlite_end_to_end_and_idempotent(tmp_path):
    db = tmp_path / "scratch.db"
    con = sqlite3.connect(db)
    _sqlite_schema(con)
    con.close()

    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps(
            {
                "generated": "2026-12-08",
                "source_ref": "test:map",
                "rows": [
                    {"name": "Stub Co", "sector": "Chemicals"},
                    {"name": "Authored Co", "sector": "Metals"},
                ],
            }
        ),
        encoding="utf-8",
    )

    assert run(map_path, apply=False, db_path=str(db)) == 0
    con = sqlite3.connect(db)  # dry-run wrote nothing
    assert con.execute(
        "SELECT sector_classification FROM entities WHERE name = 'Stub Co'"
    ).fetchone() == (None,)
    con.close()

    assert run(map_path, apply=True, db_path=str(db)) == 0
    con = sqlite3.connect(db)
    assert con.execute(
        "SELECT sector_classification FROM entities WHERE name = 'Stub Co'"
    ).fetchone() == ("Chemicals",)
    assert con.execute(
        "SELECT sector_classification FROM entities WHERE name = 'Authored Co'"
    ).fetchone() == ("Banking",)  # authored label wins, no clobber
    members = con.execute(
        "SELECT he.label FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id "
        "WHERE he.edge_type = ? AND hi.entity_name = 'Stub Co'",
        (SECTOR_HYPER_TYPE,),
    ).fetchall()
    assert members == [("Chemicals",)]
    con.close()

    assert run(map_path, apply=True, db_path=str(db)) == 0  # idempotent
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM hyper_incidences").fetchone() == (1,)
    con.close()


def test_non_company_entity_blocks(tmp_path):
    db = tmp_path / "scratch.db"
    con = sqlite3.connect(db)
    _sqlite_schema(con)
    con.execute("INSERT INTO entities VALUES ('An Index', 'index', NULL, NULL)")
    con.commit()
    con.close()

    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps({"rows": [{"name": "An Index", "sector": "Chemicals"}]}), encoding="utf-8"
    )
    assert run(map_path, apply=True, db_path=str(db)) == 1
