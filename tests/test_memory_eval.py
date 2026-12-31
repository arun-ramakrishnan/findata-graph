"""Tests for the paper/run-memory evaluation bank and metric helper."""

import json
from pathlib import Path

from helpers.research import eval_memory_legs as eml


def test_rank_of_matches_any_expected_case_insensitive():
    assert eml._rank_of(["arXiv:2506.06962"], ["x", "arxiv:2506.06962 title"]) == 2
    assert eml._rank_of(["missing"], ["a", "b"]) is None
    assert eml._rank_of([], ["a"]) is None


def test_eval_banks_are_valid_and_cover_at_least_20_queries():
    for path in (eml.PAPER_BANK, eml.RUN_BANK):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        queries = data["queries"]
        assert len(queries) >= 20
        for item in queries:
            assert item["q"].strip()
            assert item["expected"]
