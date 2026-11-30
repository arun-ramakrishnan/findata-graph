"""reattribute_edition_quotes: plan routing, provenance, sector-anchor fix.

2026-11-30 Disney arc: parse-time capture routed a bare-heading company
section's quotes to the sector catch-all above it ('Media_Entertainment')
and to the 'Quotes' catch-all when no entity existed yet. The tool maps
each catch-all row's source_ref line to the nearest section heading and
re-attributes; these tests pin the routing rules on a synthetic store.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from helpers.maintenance import reattribute_edition_quotes as rq


@pytest.fixture()
def store():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE entities(name TEXT PRIMARY KEY, entity_type TEXT, normalized_name TEXT)"
    )
    conn.execute(
        "CREATE TABLE quotes(id INTEGER PRIMARY KEY, entity TEXT, "
        "source_ref TEXT, as_of_edition TEXT, properties TEXT)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?,?,?)",
        [
            ("Xiaomi", "company", "Xiaomi"),
            ("Medtronic", "company", "Medtronic"),
            ("Media_Entertainment", "sector", "Media_Entertainment"),
            ("NVIDIA Corporation", "company", "NVIDIA_Corporation"),
        ],
    )
    return conn


@pytest.fixture()
def note(tmp_path):
    p = tmp_path / "Ed.md"
    # lines: 1 '# Ed', 3 '### Xiaomi Corporation', 7 '### Medtronic'
    p.write_text(
        "# Ed\n\n### Xiaomi Corporation\n\nbody\n\n### Medtronic\n\nmore\n",
        encoding="utf-8",
    )
    return p


def _insert(conn, rows, edition="Ed"):
    conn.executemany(
        "INSERT INTO quotes(id, entity, source_ref, as_of_edition) VALUES (?,?,?,?)",
        [(rid, ent, ref, edition) for rid, ent, ref in rows],
    )


def test_plan_moves_catch_alls_and_reports_rest(store, note):
    _insert(
        store,
        [
            (1, "Quotes", "derive:quotes:Ed:2"),  # under Xiaomi heading
            (2, "Quotes", "derive:quotes:Ed:6"),  # under Medtronic heading
            (3, "NVIDIA Corporation", "derive:quotes:Ed:6"),  # company: left
            (4, "Quotes", "derive:quotes:Ed:99"),  # no heading near
        ],
    )
    moves, unresolved, left = rq.plan(store, edition="Ed", note_path=note)
    assert {(m["id"], m["to"]) for m in moves} == {(1, "Xiaomi"), (2, "Medtronic")}
    assert [row["id"] for row in left] == [3]
    assert [row["id"] for row in unresolved] == [4]


def test_apply_moves_stamps_provenance(store, note):
    _insert(store, [(1, "Quotes", "derive:quotes:Ed:2")])
    moves, _, _ = rq.plan(store, edition="Ed", note_path=note)
    assert rq.apply_moves(store, moves, dry_run=True) == 0
    entity, _ = store.execute("SELECT entity, properties FROM quotes WHERE id=1").fetchone()
    assert entity == "Quotes"  # dry-run wrote nothing
    assert rq.apply_moves(store, moves, dry_run=False) == 1
    entity, props = store.execute("SELECT entity, properties FROM quotes WHERE id=1").fetchone()
    assert entity == "Xiaomi"
    stamped = json.loads(props)
    assert stamped["reattributed_from"] == "Quotes"
    assert stamped["reattribution_stage"] == "edition_heading_window"
    # idempotent: a second plan finds nothing to move
    moves2, _, _ = rq.plan(store, edition="Ed", note_path=note)
    assert moves2 == []


def test_sector_anchor_prefers_company_heading(store, tmp_path):
    """'# Media & Entertainment' resolves (via normalized_name) to the SECTOR
    entity; the row must follow the company heading below it instead."""
    store.execute(
        "INSERT INTO entities VALUES "
        "('The Walt Disney Company','company','The_Walt_Disney_Company')"
    )
    p = tmp_path / "Ed2.md"
    p.write_text(
        "# Ed2\n\n# Media & Entertainment\n\n### The Walt Disney Company\n\nbody\n",
        encoding="utf-8",
    )
    _insert(store, [(1, "Media_Entertainment", "derive:quotes:Ed2:3")], edition="Ed2")
    moves, unresolved, _ = rq.plan(store, edition="Ed2", note_path=p)
    assert unresolved == []
    assert [m["to"] for m in moves] == ["The Walt Disney Company"]
    assert [m["from"] for m in moves] == ["Media_Entertainment"]
