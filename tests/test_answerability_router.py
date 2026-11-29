"""Tests for the deterministic NL front door over the question bank."""

from __future__ import annotations

import pytest

from helpers.misc.answerability_router import answer, load_bank, normalise, route

BANK = {
    "version": 9,
    "questions": [
        {
            "id": "bank-metric-wam-q-revenue-fy27q1-cons",
            "question": "What was 360 ONE WAM's consolidated quarterly revenue for FY27Q1, in crore?",
            "intent": "metrics",
            "shape": "metric_value",
            "params": {
                "entity": "360 ONE WAM",
                "metric_label": "q_revenue",
                "period": "FY27Q1",
                "scope": "consolidated",
            },
            "expected": ["1226.09"],
        },
        {
            "id": "bank-sql-identity-isin",
            "question": "Which company does ISIN INE040A01034 identify?",
            "intent": "identity",
            "shape": "sql",
            "params": {
                "sql": "SELECT entity_name FROM sqlite__entity_identifiers WHERE identifier_value = 'INE040A01034'"
            },
            "expected": ["HDFC Bank"],
        },
        {
            "id": "bank-metric-wam-q-revenue-fy27q1-solo",
            "question": "And 360 ONE WAM's standalone quarterly revenue for the same quarter?",
            "intent": "metrics",
            "shape": "metric_value",
            "params": {
                "entity": "360 ONE WAM",
                "metric_label": "q_revenue",
                "period": "FY27Q1",
                "scope": "standalone",
            },
            "expected": ["70.63"],
        },
    ],
}


def test_normalise_is_punctuation_and_case_insensitive():
    assert normalise("  What was HDFC Bank's  EBITDA? ") == "what was hdfc bank s ebitda"


def test_exact_match_wins_over_fuzzy():
    result = route(BANK["questions"][1]["question"], BANK["questions"])
    assert result["status"] == "resolved"
    assert result["match"] == "exact"
    assert result["entry"]["id"] == "bank-sql-identity-isin"


def test_paraphrase_routes_to_the_anchored_metric_entry():
    result = route("360 ONE WAM consolidated quarterly revenue FY27Q1?", BANK["questions"])
    assert result["status"] == "resolved"
    assert result["match"] == "fuzzy"
    assert result["entry"]["id"] == "bank-metric-wam-q-revenue-fy27q1-cons"


def test_scope_token_disambiguates_the_standalone_variant():
    result = route("360 ONE WAM standalone quarterly revenue FY27Q1?", BANK["questions"])
    assert result["status"] == "resolved"
    assert result["entry"]["id"] == "bank-metric-wam-q-revenue-fy27q1-solo"


def test_unknown_question_is_unresolved_with_candidates():
    result = route("What is the weather in Chennai?", BANK["questions"])
    assert result["status"] == "unresolved"
    assert result["candidates"] == [] or all(c["score"] < 0.45 for c in result["candidates"])


def test_tied_scores_are_ambiguous_not_guessed():
    twin = [
        {"id": "a", "question": "Revenue FY27Q1 consolidated Acme", "shape": "sql", "expected": []},
        {
            "id": "b",
            "question": "Revenue FY27Q1 consolidated Zenith",
            "shape": "sql",
            "expected": [],
        },
    ]
    assert route("Revenue FY27Q1 consolidated", twin)["status"] == "ambiguous"


def test_answer_uses_injected_runner_and_reports_pin_status():
    seen = {}

    def runner(conn, entry):
        seen["id"] = entry["id"]
        return ["1226.09"]

    result = answer(
        "What was 360 ONE WAM's consolidated quarterly revenue for FY27Q1, in crore?",
        bank=BANK,
        conn=object(),
        answer_fn=runner,
    )
    assert seen["id"] == "bank-metric-wam-q-revenue-fy27q1-cons"
    assert result["status"] == "answered"
    assert result["answer"] == ["1226.09"]
    assert result["pin"] == ["1226.09"]


def test_answer_flags_pin_drift():
    result = answer(
        "What was 360 ONE WAM's consolidated quarterly revenue for FY27Q1, in crore?",
        bank=BANK,
        conn=object(),
        answer_fn=lambda conn, entry: ["999.0"],
    )
    assert result["status"] == "drifted"


def test_live_bank_loads_and_routes():
    doc = load_bank()
    assert doc["version"] >= 9
    result = route(
        "What was Reliance Industries' consolidated EBITDA for FY27Q1, in crore?",
        doc["questions"],
    )
    assert result["status"] == "resolved"
    assert result["entry"]["id"] == "bank-metric-reliance-q-ebitda-fy27q1-cons"


@pytest.mark.parametrize("text", ["", "   ", "???"])
def test_empty_question_is_unresolved(text):
    assert route(text, BANK["questions"])["status"] == "unresolved"


class TestDraftRouting:
    def test_draft_entry_is_reported_not_answered(self):
        doc = {
            "version": 1,
            "questions": [
                {
                    "id": "draft-entry",
                    "question": "Who is the ultimate parent of Reliance Industries?",
                    "intent": "control",
                    "shape": "attribute",
                    "params": {"attribute": "ultimate_parent_of", "args": ["Reliance Industries"]},
                    "expected": ["Reliance Industries"],
                    "draft": True,
                }
            ],
        }
        result = answer("Who is the ultimate parent of Reliance Industries?", bank=doc)
        assert result["status"] == "draft"
        assert "draft" in result["reason"]
        assert result["answer"] == []
