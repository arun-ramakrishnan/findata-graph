#!/usr/bin/env python3
"""polyadic_adoption S4 — linkpred_precision.py source selector + exit guard.

The scorer is a FROZEN pre-registered instrument (doc/local/evaluations/
linkpred_precision_prereg.md). These tests pin that exactly two things were
added — ``--source hyper_link_prediction`` (a separate, UNREGISTERED arm
reading the producer's persisted lists) and ``--require-events N`` (a
non-zero exit instead of an empty table) — and that the default arm keeps
its exit codes.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from helpers.core import db as _db
from helpers.research import linkpred_precision as lp

HYPER = lp.HYPER_METRIC


def _cands(*names: str) -> str:
    """One persisted ``hyper_link_prediction`` payload (producer's shape)."""
    return json.dumps(
        {
            "method": "jaccard",
            "edge_types": ["sector"],
            "candidates": [
                {"name": n, "score": round(1.0 / (i + 1), 6)} for i, n in enumerate(names)
            ],
        }
    )


@pytest.fixture
def point_at(tmp_path, monkeypatch):
    """Seed a tmp store and point the scorer's ``connect`` at it.

    The frozen snapshot is pointed at a path that does not exist, so any
    test that needs the default arm to run says so explicitly.
    """
    state: dict = {}

    def _point(*, analytics=(), deals=(), n_entities: int = 4):
        db = tmp_path / "linkpred.db"
        conn = sqlite3.connect(str(db))
        conn.executescript(
            """
            CREATE TABLE entities (name TEXT PRIMARY KEY);
            CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT, valid_from TEXT);
            CREATE TABLE graph_analytics (
                entity_name TEXT, metric TEXT, value TEXT, computed_at TEXT);
            """
        )
        conn.executemany("INSERT INTO entities VALUES (?)", [(f"E{i}",) for i in range(n_entities)])
        conn.executemany("INSERT INTO graph_edges VALUES (?, ?, 'acquired', ?)", deals)
        conn.executemany("INSERT INTO graph_analytics VALUES (?,?,?,?)", analytics)
        conn.commit()
        conn.close()
        state["db"] = db
        monkeypatch.setattr(lp, "connect", lambda **kw: _db.connect(db, read_only=True))
        monkeypatch.setattr(lp, "SNAPSHOT", tmp_path / "missing_snapshot.parquet")
        return db

    return _point


class TestHyperCandidates:
    def test_parses_persisted_lists_newest_generation_per_node(self, point_at):
        point_at(
            analytics=[
                ("A", HYPER, _cands("B", "C"), "2026-05-01T00:00:00+00:00"),
                ("A", HYPER, _cands("D"), "2026-06-01T00:00:00+00:00"),  # newer generation wins
                ("B", HYPER, "not json", "2026-06-01T00:00:00+00:00"),  # malformed → skipped
                ("C", HYPER, json.dumps(["list", "not", "dict"]), "2026-06-01T00:00:00+00:00"),
                ("D", "link_prediction", _cands("A"), "2026-06-01T00:00:00+00:00"),  # other metric
            ]
        )
        with closing(lp.connect(read_only=True)) as con:
            cand = lp._hyper_candidates(con)
        assert cand == {"A": ("2026-06-01T00:00:00+00:00", ["D"])}


class TestRequireEvents:
    def test_nonzero_while_nothing_scoreable_two_consecutive_runs(self, point_at, capsys):
        # The only deal predates the candidate generation → circular → 0 scoreable.
        point_at(
            analytics=[("A", HYPER, _cands("B"), "2026-06-01T00:00:00+00:00")],
            deals=[("A", "B", "2026-05-01")],
        )
        for _ in range(2):  # acceptance 7: the non-zero exit is checked twice
            capsys.readouterr()
            assert lp.score(HYPER, require_events=1) == 3
            out = capsys.readouterr().out
            assert "realized deals since snapshot generations: 0" in out
            assert "--require-events 1: only 0 scoreable event(s)" in out
            assert "precision@" not in out  # no empty table that reads like a result
            assert "unregistered arm" in out

    def test_table_once_scoreable(self, point_at, capsys):
        # Two post-generation deals; one target is in the acquirer's list, one is a miss.
        point_at(
            analytics=[("A", HYPER, _cands("B", "C"), "2026-06-01T00:00:00+00:00")],
            deals=[("A", "B", "2026-07-01"), ("A", "E3", "2026-08-01")],
        )
        assert lp.score(HYPER, require_events=1) == 0
        out = capsys.readouterr().out
        assert "realized deals since snapshot generations: 2" in out
        for k in (10, 25, 50):
            assert f"precision@{k}: 1/2 = 50.0%" in out
        assert "p (binomial" in out and "BH-adjusted" in out

    def test_default_arm_unchanged_without_guard(self, point_at, capsys):
        # No guard → today's behaviour: the 0/0 table prints and the exit is 0.
        point_at(
            analytics=[("A", HYPER, _cands("B"), "2026-06-01T00:00:00+00:00")],
            deals=[("A", "B", "2026-05-01")],
        )
        assert lp.score(HYPER) == 0
        out = capsys.readouterr().out
        assert "precision@10: 0/0 = —" in out
        assert "NOT the pre-registered hypothesis" in out

    def test_guard_satisfied_at_exact_count(self, point_at, capsys):
        point_at(
            analytics=[("A", HYPER, _cands("B"), "2026-06-01T00:00:00+00:00")],
            deals=[("A", "B", "2026-07-01")],
        )
        assert lp.score(HYPER, require_events=1) == 0
        assert lp.score(HYPER, require_events=2) == 3  # one short of the bar


class TestCli:
    def test_snapshot_required_only_for_the_default_source(self, point_at, capsys):
        point_at()
        assert lp._cli(["score", "--source", "hyper_link_prediction"]) == 0
        # Missing frozen snapshot → today's exit code for the pre-registered arm.
        assert lp._cli(["score"]) == 1
        assert lp._cli(["score", "--source", "link_prediction"]) == 1
        assert "no snapshot" in capsys.readouterr().err

    def test_source_is_a_closed_choice(self, point_at):
        point_at()
        with pytest.raises(SystemExit) as e:
            lp._cli(["score", "--source", "bogus"])
        assert e.value.code == 2
