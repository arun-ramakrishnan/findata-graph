#!/usr/bin/env python3
"""Dating source map for the hyperedge families (hyper_edge_dating S3).

Pins the S1 contract in `helpers/graph/hyper_dating.py` on a synthetic
store: each family resolves from its declared source, an undated source
leaves the row NULL with a reason (never a guessed date), precision is
preserved (year boundary + the precision label, not a false exact day),
and the jv pair match is on the incidence member set, not the label.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.schema import ENTITIES_8COL, EVENTS, HYPER_STORE  # noqa: E402

from helpers.graph import hyper_dating as hd  # noqa: E402


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(ENTITIES_8COL)
    c.executescript(EVENTS)
    # counterparty_entity is a live-store column the shared test DDL predates.
    c.execute("ALTER TABLE events ADD COLUMN counterparty_entity TEXT")
    c.executescript(HYPER_STORE)
    return c


def _edge(c, edge_id: int, edge_type: str, label: str, props: dict | None = None) -> None:
    c.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref, properties) "
        "VALUES (?, ?, ?, 'test', ?)",
        (edge_id, edge_type, label, json.dumps(props or {})),
    )


def _member(c, edge_id: int, name: str) -> None:
    c.execute(
        "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
        (edge_id, name),
    )


def _event(
    c,
    event_id: int,
    entity: str,
    counterparty: str,
    event_date: str | None,
    precision: str = "day",
) -> None:
    c.execute(
        "INSERT INTO events (id, entity, event_type, counterparty_entity, event_date, "
        "date_precision, properties) VALUES (?, ?, 'jv', ?, ?, ?, '{}')",
        (event_id, entity, counterparty, event_date, precision),
    )


def test_event_family_preserves_precision_and_dates():
    c = _conn()
    _event(c, 1, "A", "B", "2024-01-01", precision="year")  # year boundary
    _event(c, 2, "A", "B", "2024-05-09")  # exact day
    _edge(c, 10, "event", "jv:1")
    _edge(c, 11, "event", "jv:2")
    census = hd.collect(c, families=("event",), repo_root=Path("/nonexistent"))
    by_id = {r.edge_id: r for r in census.rows}
    assert by_id[10].valid_from is not None and by_id[10].valid_from.isoformat() == "2024-01-01"
    assert by_id[10].precision == "year"
    assert by_id[11].valid_from is not None and by_id[11].valid_from.isoformat() == "2024-05-09"
    assert by_id[11].precision == "day"
    c.close()


def test_event_family_undated_leaves_null_with_reason():
    c = _conn()
    _event(c, 1, "A", "B", None)
    _edge(c, 10, "event", "jv:1")
    _edge(c, 11, "event", "jv:999")  # no events row
    census = hd.collect(c, families=("event",), repo_root=Path("/nonexistent"))
    by_id = {r.edge_id: r for r in census.rows}
    assert by_id[10].valid_from is None
    assert by_id[10].reason == "no event_date or as_of_edition"
    assert by_id[11].reason == "no events row"
    c.close()


def test_jv_family_matches_on_member_pair_not_label():
    c = _conn()
    _event(c, 1, "Alpha", "Beta", "2023-02-01")
    _event(c, 2, "Alpha", "Beta", "2022-07-01")
    _edge(c, 10, "jv", "Unrelated Venture Name")
    _member(c, 10, "Alpha")
    _member(c, 10, "Beta")
    _edge(c, 11, "jv", "No Match")
    _member(c, 11, "Alpha")
    _member(c, 11, "Gamma")
    census = hd.collect(c, families=("jv",), repo_root=Path("/nonexistent"))
    by_id = {r.edge_id: r for r in census.rows}
    # earliest dated event for the pair wins
    assert by_id[10].valid_from is not None and by_id[10].valid_from.isoformat() == "2022-07-01"
    assert by_id[10].source == "events_pair_event_date"
    assert by_id[11].valid_from is None
    assert by_id[11].reason == "no dated events pair"
    c.close()


def test_merger_family_without_corporate_record_is_reported_undated(tmp_path):
    c = _conn()
    _edge(c, 10, "merger", "merger: X + Y", {"decision_id": "abc"})
    census = hd.collect(c, families=("merger",), repo_root=tmp_path)
    assert census.rows[0].valid_from is None
    assert census.rows[0].reason == "no corporate record"
    c.close()


def test_merger_family_dated_from_the_corporate_record():
    c = _conn()
    _edge(c, 10, "merger", "LTM", {"decision_id": "e7b5b55b87"})
    census = hd.collect(c, families=("merger",), repo_root=Path("/nonexistent"))
    row = census.rows[0]
    assert row.valid_from is not None and row.valid_from.isoformat() == "2022-11-14"
    assert row.source == "corporate_record_effective_date"
    assert row.precision == "day"
    c.close()


def test_summary_counts_dated_and_reasons():
    c = _conn()
    _event(c, 1, "A", "B", "2024-01-01")
    _event(c, 2, "A", "B", None)
    _edge(c, 10, "event", "jv:1")
    _edge(c, 11, "event", "jv:2")
    summary = hd.collect(c, families=("event",), repo_root=Path("/nonexistent")).summary()
    assert summary["event"]["edges"] == 2
    assert summary["event"]["dated"] == 1
    assert summary["event"]["undated:no event_date or as_of_edition"] == 1
    c.close()


def test_check_floor_flags_a_regressed_family():
    ok = {"edition": {"edges": 177, "dated": 115}, "event": {"edges": 732, "dated": 43}}
    assert hd.check_floor(ok) == []
    regressed = {"edition": {"edges": 177, "dated": 3}, "event": {"edges": 732, "dated": 43}}
    assert hd.check_floor(regressed) == ["edition: dated 3 < floor 110"]


def test_edition_family_uses_printed_masthead_date(tmp_path, monkeypatch):
    """The printed issue date is the edition's own date; git add date is
    never borrowed (80+ notes share one backfill commit)."""
    chatter = tmp_path / "findata" / "The_Chatter"
    chatter.mkdir(parents=True)
    (chatter / "Marico_DLF_BSE.md").write_text(
        "---\ntitle: The Chatter: Marico, DLF, BSE\n---\n"
        "# The Chatter: Marico, DLF, BSE\n\nZERODHA JAN 30,2026\n\nbody\n",
        encoding="utf-8",
    )
    (chatter / "Undated_Edition.md").write_text(
        "# Undated Edition\n\nno masthead date here\n", encoding="utf-8"
    )
    monkeypatch.setattr(hd.edition_index, "git_add_date", lambda _p: "2026-08-15")
    c = _conn()
    _edge(c, 10, "edition", "The Chatter: Marico, DLF, BSE")
    _edge(c, 11, "edition", "Undated_Edition")
    census = hd.collect(
        c,
        families=("edition",),
        vault=tmp_path / "findata",
        repo_root=Path("/nonexistent"),
    )
    by_id = {r.edge_id: r for r in census.rows}
    assert by_id[10].valid_from is not None and by_id[10].valid_from.isoformat() == "2026-01-30"
    assert by_id[10].source == "edition_note_printed_issue_date"
    # no printed date -> stays undated, never the backfill commit date
    assert by_id[11].valid_from is None
    c.close()
