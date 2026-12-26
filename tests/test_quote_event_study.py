#!/usr/bin/env python3
"""S5 — quote-dated event study pure tests (strict lookahead guard,
sector-abnormal math, metadata bins, SQL loader, decision rule)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date

import pytest

from helpers.research import quote_event_study as qes


def _bars(rows):
    return [(date(*d), close, 1.0) for d, close in rows]


def test_strict_after_entry_guard_and_sector_abnormal():
    prices = {
        "A.NS": _bars(
            [
                ((2026, 1, 1), 100.0),
                ((2026, 1, 8), 200.0),
                ((2026, 1, 15), 100.0),
                ((2026, 1, 22), 150.0),
            ]
        ),
        "B.NS": _bars(
            [
                ((2026, 1, 1), 50.0),
                ((2026, 1, 8), 40.0),
                ((2026, 1, 15), 60.0),
                ((2026, 1, 22), 75.0),
            ]
        ),
    }
    events = [
        {
            "id": 1,
            "subject": "A",
            "date": date(2026, 1, 8),
            "source_tier": "derive",
            "speaker_role": "executive",
            "quote_kind": "untyped",
        },
        {
            "id": 2,
            "subject": "Missing",
            "date": date(2026, 1, 8),
            "source_tier": "derive",
            "speaker_role": "executive",
            "quote_kind": "untyped",
        },
        {
            "id": 3,
            "subject": "A",
            "date": date(2026, 1, 22),
            "source_tier": "derive",
            "speaker_role": "executive",
            "quote_kind": "untyped",
        },
    ]
    result = qes.study_quotes(
        events,
        {"A": "A.NS", "B": "B.NS"},
        prices,
        {"A": {"B"}},
        horizons=(1,),
    )
    row = result["rows"][0]
    assert result["n_events"] == 3
    assert row["n"] == 1
    assert row["no_price_data"] == 1
    assert row["censored"] == 1
    # Event on Jan 8: entry is Jan 15 (100), exit Jan 22 (150) -> +50%.
    # Same-day Jan 8 close (200) would have been -25%; guard pins strict >.
    assert row["median_raw"] == pytest.approx(0.5)
    # Peer B: Jan 15 (60) -> Jan 22 (75) = +25%; abnormal = +25%.
    assert row["median_abnormal"] == pytest.approx(0.25)
    assert row["pct_raw_positive"] == 100.0
    assert row["pct_abnormal_positive"] == 100.0
    assert row["p_sign"] == 1.0
    assert result["strata"]["source_tier"]["derive"]["n_events"] == 3


def test_metadata_bins():
    assert qes._speaker_role("Managing Director & CEO") == "executive"
    assert qes._speaker_role("Chief Financial Officer") == "executive"
    assert qes._speaker_role("Analyst") == "other_or_missing"
    assert qes._speaker_role(None) == "other_or_missing"
    assert qes._quote_kind("{}") == "untyped"
    assert qes._quote_kind('{"kind": "sector_commentary"}') == "sector_commentary"
    assert qes._quote_kind('{"kind": "catch_all"}') == "catch_all"
    assert qes._quote_kind('{"kind": "other"}') == "other_typed"
    assert qes._quote_kind("not-json") == "other_typed"


def test_load_quote_events_excludes_undated_and_reports_counts():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    with closing(con):
        con.executescript(
            """
            CREATE TABLE quotes (
                id INTEGER, entity TEXT, source_tier TEXT, speaker_title TEXT,
                properties TEXT, valid_from TEXT
            );
            INSERT INTO quotes VALUES
                (1, 'A', 'derive', 'CEO', '{}', '2026-01-08'),
                (2, 'B', 'derive', NULL, '{"kind":"catch_all"}', '2026-02-01'),
                (3, 'C', 'derive', NULL, '{}', NULL);
            """
        )
        events, counts = qes.load_quote_events(con)
    assert counts == {"total": 3, "dated": 2, "undated": 1}
    assert [e["id"] for e in events] == [1, 2]
    assert events[0]["speaker_role"] == "executive"
    assert events[1]["quote_kind"] == "catch_all"
    assert str(events[0]["date"]) == "2026-01-08"


def _decision_row(**overrides):
    row = {
        "horizon_weeks": 13,
        "n": 30,
        "median_abnormal": 0.05,
        "p_wilcoxon": 0.01,
        "ci90": (0.01, 0.09),
    }
    row.update(overrides)
    return row


def test_decision_rule_thresholds():
    assert qes.decide([_decision_row()]).startswith("SIGNAL PRESENT (positive)")
    assert qes.decide([_decision_row(median_abnormal=-0.05, ci90=(-0.09, -0.01))]).startswith(
        "SIGNAL PRESENT (negative)"
    )
    assert qes.decide([_decision_row(n=29)]).startswith("NO PRE-REGISTERED")
    assert qes.decide([_decision_row(p_wilcoxon=0.06)]).startswith("NO PRE-REGISTERED")
    assert qes.decide([_decision_row(ci90=(-0.01, 0.1))]).startswith("NO PRE-REGISTERED")
