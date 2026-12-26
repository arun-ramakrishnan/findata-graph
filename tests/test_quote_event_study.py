#!/usr/bin/env python3
"""S5 — quote-dated event study pure tests (strict lookahead guard,
sector-abnormal math, metadata bins, SQL loader, decision rule)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta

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


def test_dedupe_events_collapses_entity_date_clusters():
    events = [
        {"id": 1, "subject": "A", "date": date(2026, 1, 8), "quote_kind": "untyped"},
        {"id": 2, "subject": "A", "date": date(2026, 1, 8), "quote_kind": "untyped"},
        {"id": 3, "subject": "A", "date": date(2026, 1, 15), "quote_kind": "untyped"},
        {"id": 4, "subject": "B", "date": date(2026, 1, 8), "quote_kind": "untyped"},
    ]
    dedup, meta = qes.dedupe_events(events)
    assert meta == {
        "input_rows": 4,
        "clusters": 3,
        "duplicate_rows": 1,
        "max_rows_per_cluster": 2,
        "min_rows_per_cluster": 1,
        "mean_rows_per_cluster": 1.333,
    }
    assert len(dedup) == 3
    assert dedup[0]["quote_count"] == 2
    assert dedup[0]["quote_ids"] == [1, 2]


def test_entity_cluster_stats_deterministic():
    pairs = [("A", 0.05), ("A", 0.03), ("B", 0.04), ("C", 0.01), ("D", -0.01)]
    first = qes.entity_cluster_stats(pairs, n_boot=80, n_perm=200)
    second = qes.entity_cluster_stats(pairs, n_boot=80, n_perm=200)
    assert first == second
    assert first["n"] == 5 and first["n_entities"] == 4
    assert first["median"] == pytest.approx(0.03)
    assert len(first["ci90"]) == 2 and first["ci90"][0] <= first["ci90"][1]
    assert 0.0 < first["p_perm"] <= 1.0
    empty = qes.entity_cluster_stats([])
    assert empty["ci90"] is None and empty["p_perm"] is None


def test_collect_outcomes_placebo_uses_strictly_after_shifted_date():
    # Event on 2026-01-29; -4 weeks = 2026-01-01. Entry must be Jan 8
    # (strictly after Jan 1), not Jan 1 itself; exit for h=1 is Jan 15.
    bars = _bars(
        [
            ((2026, 1, 1), 100.0),
            ((2026, 1, 8), 200.0),
            ((2026, 1, 15), 300.0),
        ]
    )
    pbars = _bars(
        [
            ((2026, 1, 1), 10.0),
            ((2026, 1, 8), 20.0),
            ((2026, 1, 15), 24.0),
        ]
    )
    events = [{"subject": "A", "date": date(2026, 1, 29)}]
    out = qes.collect_outcomes(
        events,
        {"A": "A.NS", "B": "B.NS"},
        {"A.NS": bars, "B.NS": pbars},
        {"A": {"B"}},
        horizons=(1,),
        date_shift_weeks=-4,
    )[1]
    assert out["raw"] == [pytest.approx(0.5)]  # 300/200 - 1
    # Peer: Jan 8 20 -> Jan 15 24 = +20%; abnormal 0.5 - 0.2 = 0.3.
    assert out["abnormal"] == [pytest.approx(0.3)]


def test_loeo_and_top_contributors():
    pairs = [("A", 0.5), ("A", 0.6), ("B", -0.1)]
    lo = qes.loeo_diagnostics(pairs)
    assert lo["overall_median"] == pytest.approx(0.5)
    assert [f["entity"] for f in lo["flips"]] == ["A"]
    assert lo["pass"] is False

    top = qes.top_contributors([("A", 0.05), ("A", 0.03), ("B", 0.04), ("C", 0.01)], top=2)
    assert top["max_entity_share"] == 0.5
    assert [s["entity"] for s in top["by_count"]] == ["A", "B"]
    assert top["by_sum"][0]["entity"] == "A"
    assert top["by_sum"][0]["sum_abnormal"] == pytest.approx(0.08)


class _FakeSources:
    def __init__(self):
        self.calls = 0

    def has(self, domain, table):
        return domain == "sources" and table == "exchange_listings"

    def fetch(self, domain, table, sql, params=None):
        self.calls += 1
        if "isin IN" in sql:
            return [("INE000", "NSE", "TECH")]
        return []


def test_coverage_audit_metadata_and_listings():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    with closing(con):
        con.executescript(
            """
            CREATE TABLE entities (name TEXT, entity_type TEXT, ticker TEXT, cin TEXT, normalized_name TEXT);
            CREATE TABLE entity_identifiers (entity_name TEXT, identifier_type TEXT, identifier_value TEXT);
            CREATE TABLE entity_resolution_status (entity_name TEXT, status TEXT);
            INSERT INTO entities VALUES
                ('Quotes', 'super_sector', NULL, NULL, 'Quotes'),
                ('Technology', 'sector', NULL, NULL, 'Technology');
            INSERT INTO entity_identifiers VALUES ('Technology', 'isin', 'INE000');
            """
        )
        events = [
            {"subject": "Quotes", "date": date(2026, 1, 8), "quote_kind": "catch_all"},
            {"subject": "Quotes", "date": date(2026, 1, 8), "quote_kind": "catch_all"},
            {"subject": "Technology", "date": date(2026, 1, 9), "quote_kind": "sector_commentary"},
            {"subject": "A", "date": date(2026, 1, 9), "quote_kind": "untyped"},
        ]
        fake = _FakeSources()
        rows = qes.coverage_audit(events, con, fake)
    assert len(rows) == 2
    by_entity = {r["entity"]: r for r in rows}
    assert by_entity["Quotes"]["quote_rows"] == 2
    assert by_entity["Quotes"]["clusters"] == 1
    assert by_entity["Quotes"]["entity_type"] == "super_sector"
    assert by_entity["Quotes"]["ticker"] is None
    assert by_entity["Technology"]["identifier_count"] == 1
    assert by_entity["Technology"]["isin_listing_matches"] == 1
    assert fake.calls == 2


def _scaffold_db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE quotes (
            id INTEGER, entity TEXT, source_tier TEXT, speaker_title TEXT,
            properties TEXT, valid_from TEXT
        );
        INSERT INTO quotes VALUES
            (1, 'A', 'derive', NULL, '{}', '2026-12-01'),
            (2, 'B', 'derive', NULL, '{}', '2026-12-02');
        """
    )
    return con


def test_confirm_manifest_deterministic_hash_and_oos_selection(tmp_path):
    con = _scaffold_db()
    with closing(con):
        m1 = qes.build_confirm_manifest(con)
        m2 = qes.build_confirm_manifest(con)
        assert m1 == m2
        assert qes._manifest_json_bytes(m1) == qes._manifest_json_bytes(m2)
        assert m1["baseline_quote_snapshot"]["rows"] == 2
        assert m1["baseline_quote_snapshot"]["max_quote_id"] == 2
        assert len(m1["baseline_quote_snapshot"]["ids_dates_sha256"]) == 64
        assert m1["selection_rule"]["id_gt"] == 2

        path = tmp_path / "manifest.json"
        frozen, digest = qes.write_confirm_manifest(con, path)
        assert digest == qes.write_confirm_manifest(con, path)[1]
        con.executescript(
            """
            INSERT INTO quotes VALUES
                (3, 'A', 'derive', NULL, '{}', '2027-01-05'),
                (4, 'A', 'derive', NULL, '{}', '2027-01-05'),
                (5, 'C', 'derive', NULL, '{}', '2027-01-05');
            """
        )
        # Existing manifest is not overwritten by later quote ingestion.
        assert qes.write_confirm_manifest(con, path)[0] == frozen
        assert qes.verify_manifest_baseline(con, frozen) is True
        events, counts = qes.load_quote_events(con)
        assert counts["dated"] == 5
        cohort, meta = qes.oos_cohort(events, frozen)
        assert meta["cohort_rows"] == 3 and meta["clusters"] == 2
        assert [c["subject"] for c in cohort] == ["A", "C"]
        assert cohort[0]["quote_count"] == 2


def test_confirm_status_maturity_guard_exit_codes():
    con = _scaffold_db()
    with closing(con):
        manifest = qes.build_confirm_manifest(con)
        con.executescript(
            """
            INSERT INTO quotes VALUES
                (3, 'A', 'derive', NULL, '{}', '2027-01-05'),
                (4, 'A', 'derive', NULL, '{}', '2027-01-05'),
                (5, 'C', 'derive', NULL, '{}', '2027-01-05');
            """
        )
        # Weekly bars start 2027-01-08 (first bar strictly after Jan 5),
        # 14 bars so entry_idx 0 reaches h=13.
        start = date(2027, 1, 8)
        bars = _bars([((start + timedelta(weeks=i)).timetuple()[:3], 100.0 + i) for i in range(14)])
        prices = {"A.NS": bars, "B.NS": bars}
        tickers = {"A": "A.NS", "B": "B.NS"}
        peers = {"A": {"B"}}
        short = qes.confirm_status(con, manifest, tickers, prices, peers, require_matured=2)
        assert short["baseline_ok"] is True
        assert short["cohort_meta"]["cohort_rows"] == 3
        assert short["matured"] == 1
        assert short["exit_code"] == 3
        met = qes.confirm_status(con, manifest, tickers, prices, peers, require_matured=1)
        assert met["matured"] == 1 and met["exit_code"] == 0
        report = qes.format_confirm_status(short, manifest, "digest")
        assert "exit 3" in report and "no outcome evaluation" in report
        # Baseline tamper fails closed.
        con.execute("UPDATE quotes SET valid_from = '2026-12-09' WHERE id = 1")
        assert qes.verify_manifest_baseline(con, manifest) is False
