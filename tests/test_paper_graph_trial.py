"""Tests for the paper graph trial (S2/S3)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers.graph.paper_graph_trial import apply, _load_papers, _load_topics


def test_dry_run_does_not_write():
    papers = _load_papers()
    topics = _load_topics()
    before_edges = None
    from helpers.core.db import connect

    con = connect()
    before_edges = con.execute(
        "SELECT count(*) FROM graph_edges WHERE edge_type='studies'"
    ).fetchone()[0]
    con.close()

    stats = apply(papers, topics, dry_run=True)
    assert stats["studies_edges"] == 38

    con = connect()
    after_edges = con.execute(
        "SELECT count(*) FROM graph_edges WHERE edge_type='studies'"
    ).fetchone()[0]
    con.close()
    assert before_edges == after_edges


def test_idempotent_reapply():
    papers = _load_papers()
    topics = _load_topics()
    from helpers.core.db import connect

    stats1 = apply(papers, topics, dry_run=False)
    con = connect()
    n1 = con.execute("SELECT count(*) FROM graph_edges WHERE edge_type='studies'").fetchone()[0]
    con.close()

    stats2 = apply(papers, topics, dry_run=False)
    con = connect()
    n2 = con.execute("SELECT count(*) FROM graph_edges WHERE edge_type='studies'").fetchone()[0]
    con.close()

    assert n1 == n2 == stats1["studies_edges"] == stats2["studies_edges"]


def test_prov_o_invariants():
    from helpers.core.db import connect

    con = connect()
    assert (
        con.execute(
            "SELECT count(*) FROM provenance_agents WHERE agent_id='derive_paper_graph_trial'"
        ).fetchone()[0]
        == 1
    )
    assert (
        con.execute(
            "SELECT count(*) FROM graph_edges WHERE edge_type='studies' AND agent_id IS NULL"
        ).fetchone()[0]
        == 0
    )
    assert (
        con.execute(
            "SELECT count(*) FROM graph_edges WHERE edge_type='studies' AND source_ref NOT LIKE 'paper:%'"
        ).fetchone()[0]
        == 0
    )
    orphans = con.execute(
        "SELECT count(*) FROM graph_edges g LEFT JOIN entities e ON g.source=e.name "
        "LEFT JOIN entities e2 ON g.target=e2.name WHERE g.edge_type='studies' AND (e.name IS NULL OR e2.name IS NULL)"
    ).fetchone()[0]
    assert orphans == 0
    con.close()


def test_studies_excluded_from_centrality():
    from helpers.graph.algorithms import EDGE_TYPES_EXCLUDED_FROM_CENTRALITY

    assert "studies" in EDGE_TYPES_EXCLUDED_FROM_CENTRALITY
