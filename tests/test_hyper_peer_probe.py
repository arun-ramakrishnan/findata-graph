#!/usr/bin/env python3
"""S6 — pure scoring, AUC, snapshot, and decision-rule tests for the
report-only hyper-peer reranking probe (``helpers/research/hyper_peer_probe.py``).
"""

from __future__ import annotations

import math
import sqlite3
from contextlib import closing

import pytest

from helpers.research import hyper_peer_probe as hp


def test_score_hypergraph_formulas_and_directions():
    edges = {
        1: {"A", "B"},
        2: {"A", "B", "C"},
        3: {"A", "D"},
    }
    scores = hp.score_hypergraph(edges)
    assert set(scores) == set(hp.METHODS)

    def lookup(method: str, node: str, other: str) -> float:
        return dict(scores[method][node])[other]

    assert lookup("hyper_raw_shared", "A", "B") == 2.0
    assert lookup("hyper_jaccard", "A", "B") == pytest.approx(2.0 / 3.0)
    expected_idf = 1.0 / math.log(1.0 + 2.0) + 1.0 / math.log(1.0 + 3.0)
    assert lookup("hyper_idf", "A", "B") == pytest.approx(expected_idf)
    assert lookup("hyper_idf", "B", "A") == pytest.approx(expected_idf)

    # N=4 nodes with incidence: A=3, B=2, C=1, D=1; avgdl=7/4.
    n, avgdl, k1, b = 4, 7.0 / 4.0, 1.2, 0.75
    idf2 = math.log(1.0 + (n - 2 + 0.5) / (2.0 + 0.5))
    idf3 = math.log(1.0 + (n - 3 + 0.5) / (3.0 + 0.5))
    common = idf2 + idf3
    fac_b = (k1 + 1.0) / (1.0 + k1 * (1.0 - b + b * (2.0 / avgdl)))
    fac_a = (k1 + 1.0) / (1.0 + k1 * (1.0 - b + b * (3.0 / avgdl)))
    assert lookup("hyper_bm25", "A", "B") == pytest.approx(common * fac_b)
    assert lookup("hyper_bm25", "B", "A") == pytest.approx(common * fac_a)
    assert fac_b != fac_a


def test_score_hypergraph_caps_lists_and_keeps_top_scores():
    edges = {1000: {"A", "B", "C"}}
    scores = hp.score_hypergraph(edges, top_k=2)
    assert len(scores["hyper_jaccard"]["A"]) == 2
    # Everything is symmetric here; equal scores tie-break on name.
    assert [n for n, _ in scores["hyper_jaccard"]["A"]] == ["B", "C"]


def test_auc_events_handles_circular_missing_and_ties():
    cand = {
        "A": ("2026-01-01", [("B", 2.0), ("C", 1.0)]),
        "T": ("2026-01-01", [("X", 1.0), ("Y", 1.0)]),
    }
    deals = [
        ("A", "B", "2026-02-01"),  # 1.0
        ("A", "C", "2026-02-01"),  # 0.0
        ("A", "D", "2026-02-01"),  # absent -> -inf -> 0.0
        ("A", "C", "2026-01-01"),  # circular -> excluded
        ("T", "X", "2026-02-01"),  # tie -> 0.5
    ]
    auc, n = hp.auc_events(cand, deals, "2026-01-01")
    assert n == 4
    assert auc == pytest.approx((1.0 + 0.0 + 0.0 + 0.5) / 4.0)
    assert hp.auc_events(cand, [], "2026-01-01") == (None, 0)


def test_evaluate_arm_reuses_frozen_precision_and_base_rate():
    cand = {
        "A": ("2026-01-01", [("B", 0.9), ("C", 0.1)]),
    }
    deals = [
        ("A", "B", "2026-02-01"),
        ("A", "C", "2026-02-01"),
        ("A", "B", "2025-12-01"),  # circular
        ("Z", "B", "2026-02-01"),  # no row
    ]
    result = hp.evaluate_arm("hyper_idf", cand, deals, 10, "2026-01-01")
    assert result["events"] == 2
    assert result["hits"][10] == 2
    assert result["precision"][25] == 1.0
    assert result["auc"] == pytest.approx(0.5)
    assert result["base_rate"] == pytest.approx(2 / (1 * 10))
    assert result["circular"] >= 1
    assert result["no_row"] >= 1


def test_probe_snapshot_roundtrip(tmp_path):
    scores = hp.score_hypergraph({1: {"A", "B"}, 2: {"B", "C"}})
    path = tmp_path / "probe.parquet"
    hp.write_probe_snapshot(scores, path, "2026-12-26T00:00:00+00:00")
    loaded = hp.read_probe_snapshot(path)
    assert set(loaded) == set(hp.METHODS)
    for method in hp.METHODS:
        assert set(loaded[method]) == set(scores[method])
        for node, entries in scores[method].items():
            stamp, load_entries = loaded[method][node]
            assert stamp == "2026-12-26T00:00:00+00:00"
            assert [n for n, _ in load_entries] == [n for n, _ in entries]
            for (_name1, s1), (_name2, s2) in zip(entries, load_entries, strict=True):
                assert s1 == pytest.approx(s2)


def test_load_incidence_filters_and_dedups():
    con = sqlite3.connect(":memory:")
    with closing(con):
        con.executescript(
            """
            CREATE TABLE hyper_edges (id INTEGER, edge_type TEXT);
            CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT);
            INSERT INTO hyper_edges VALUES (1, 'sector'), (2, 'event'), (3, 'industry');
            INSERT INTO hyper_incidences VALUES (1, 'A'), (1, 'B'), (1, 'A'),
                                                (2, 'A'), (2, 'C'), (3, 'B');
            """
        )
        assert hp.load_incidence(con) == {1: {"A", "B"}, 3: {"B"}}


def _synthetic_results(*, n: int, idf_p25: float, base_p25: float, auc_idf: float) -> dict:
    def row(prec25: float, auc: float, base: float) -> dict:
        return {
            "events": n,
            "precision": {10: prec25, 25: prec25, 50: prec25},
            "auc": auc,
            "base_rate": base,
        }

    return {
        "link_prediction": row(base_p25, 0.5, 0.005),
        "hyper_raw_shared": row(0.1, 0.5, 0.01),
        "hyper_jaccard": row(0.1, 0.5, 0.01),
        "hyper_idf": row(idf_p25, auc_idf, 0.01),
        "hyper_bm25": row(0.1, 0.5, 0.01),
    }


def test_decision_rule_hold_keep_nogo():
    assert hp.decide(_synthetic_results(n=9, idf_p25=0.9, base_p25=0.0, auc_idf=0.9)).startswith(
        "HOLD"
    )
    keep = hp.decide(_synthetic_results(n=10, idf_p25=0.3, base_p25=0.1, auc_idf=0.7))
    assert keep.startswith("KEEP") and "hyper_idf" in keep
    nogo = hp.decide(_synthetic_results(n=10, idf_p25=0.05, base_p25=0.1, auc_idf=0.7))
    assert nogo.startswith("NO-GO")
