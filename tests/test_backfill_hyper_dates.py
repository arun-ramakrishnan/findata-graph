#!/usr/bin/env python3
"""Backfill writer for hyperedge valid_from (hyper_edge_dating S3).

Pins the S2 contract in `helpers/graph/backfill_hyper_dates.py` on a
synthetic store: dry-run writes nothing, apply dates the edge and its
incidences together, an undated edge stays NULL, and a second apply is a
no-op (idempotent via IS DISTINCT FROM).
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

from helpers.graph import backfill_hyper_dates as bh  # noqa: E402
from helpers.graph import hyper_dating as hd  # noqa: E402


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(ENTITIES_8COL)
    c.executescript(EVENTS)
    c.execute("ALTER TABLE events ADD COLUMN counterparty_entity TEXT")
    c.executescript(HYPER_STORE)
    c.execute(
        "INSERT INTO events (id, entity, event_type, event_date, date_precision) "
        "VALUES (1, 'A', 'jv', '2024-03-01', 'day')"
    )
    c.execute("INSERT INTO events (id, entity, event_type, event_date) VALUES (2, 'B', 'jv', NULL)")
    for edge_id, label in [(10, "jv:1"), (11, "jv:2")]:
        c.execute(
            "INSERT INTO hyper_edges (id, edge_type, label, source_ref, properties) "
            "VALUES (?, 'event', ?, 'test', ?)",
            (edge_id, label, json.dumps({})),
        )
        c.execute("INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, 'A')", (edge_id,))
        c.execute("INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, 'B')", (edge_id,))
    return c


def _dates(c) -> dict[int, str | None]:
    return {r[0]: r[1] for r in c.execute("SELECT id, valid_from FROM hyper_edges ORDER BY id")}


def test_dry_run_writes_nothing():
    c = _conn()
    census = hd.collect(c, families=("event",), repo_root=Path("/nonexistent"))
    stats = bh.apply_dates(c, census, dry_run=True)
    assert stats["edges"] == 1
    assert stats["incidences"] == 2
    assert _dates(c) == {10: None, 11: None}
    c.close()


def test_apply_dates_edge_and_incidences_together():
    c = _conn()
    census = hd.collect(c, families=("event",), repo_root=Path("/nonexistent"))
    bh.apply_dates(c, census, dry_run=False)
    assert _dates(c)[10] == "2024-03-01"
    assert _dates(c)[11] is None  # undated source stays NULL, never guessed
    inc = {
        r[0]: r[1]
        for r in c.execute(
            "SELECT edge_id, valid_from FROM hyper_incidences WHERE entity_name = 'A'"
        )
    }
    assert inc[10] == "2024-03-01"
    assert inc[11] is None
    c.close()


def test_second_apply_is_a_noop():
    c = _conn()
    census = hd.collect(c, families=("event",), repo_root=Path("/nonexistent"))
    bh.apply_dates(c, census, dry_run=False)
    again = bh.apply_dates(c, census, dry_run=False)
    assert again["edges"] == 0
    assert again["incidences"] == 0
    assert again["unchanged"] == 1
    c.close()
