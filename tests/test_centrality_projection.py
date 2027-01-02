#!/usr/bin/env python3
"""Centrality projection semantics (graph_centrality_index_noise, 2026-09-19).

The nine Onager-backed centralities exclude the membership stars on the
DB path: ``listed_on_index`` since 2026-09-19 (index hubs are membership
lists, not mediators — with them in the projection NIFTY SME EMERGE ranked
betweenness #2 on the live graph), the venue / country stars
(``listed_in``, ``home_country``) since 2026-12-06 (the ticker/exchange
layer made `india` — 6,081 edges — betweenness #1), and the co-citation
stars (``cited_in``: note -> edition) the same day. Synthetic ``edges=``
lists and explicit ``edge_types`` bypass the exclusion. See
doc/improvements/archive/graph/graph_centrality_index_noise.md.
"""

from __future__ import annotations

import inspect
import sqlite3
import duckdb
import pytest

from helpers.graph import query as gq
from helpers.graph import algorithms as alg
from helpers.graph import l1_betweenness
from helpers.graph import l1_mst
from helpers.graph import scipy_bridge

# Fixture graph: a relation path + three membership stars over the same
# companies. IDX / NSE / india are pure membership hubs — exactly the
# artifact class the exclusion removes.
_REL = [("A", "B"), ("B", "C")]
_STAR = [("A", "IDX"), ("B", "IDX"), ("C", "IDX")]
_PLACE = [(c, "NSE", "listed_in") for c in ("A", "B", "C")] + [
    (c, "india", "home_country") for c in ("A", "B", "C")
]
# NOTE cites both editions; ED1 is cited by A and NOTE — a co-citation star.
_CITE = [("NOTE", "ED1", "cited_in"), ("NOTE", "ED2", "cited_in"), ("A", "ED1", "cited_in")]
_HUB_NAMES = ("IDX", "NSE", "india", "NOTE", "ED1", "ED2")
_HUBS = frozenset(_HUB_NAMES)
# Synthetic edge lists are INT-id triples (ints -> int result keys).
_IDS = {n: i for i, n in enumerate(("A", "B", "C", *_HUB_NAMES))}
_ALL = [(_IDS[s], _IDS[t], 1.0) for s, t in _REL + _STAR] + [
    (_IDS[s], _IDS[t], 1.0) for s, t, _ in _PLACE + _CITE
]


@pytest.fixture()
def con(tmp_path):
    sdb = tmp_path / "g.db"
    sql = sqlite3.connect(sdb)
    sql.execute("CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT, weight REAL)")
    sql.executemany("INSERT INTO graph_edges VALUES (?, ?, 'competes_with', 1.0)", _REL)
    sql.executemany("INSERT INTO graph_edges VALUES (?, ?, 'listed_on_index', 1.0)", _STAR)
    sql.executemany("INSERT INTO graph_edges VALUES (?, ?, ?, 1.0)", _PLACE + _CITE)
    sql.commit()
    sql.close()
    d = duckdb.connect()
    d.execute("LOAD sqlite;")
    d.execute("LOAD onager;")
    d.execute(f"ATTACH '{sdb}' AS fin (READ_ONLY);")
    gq.clear_graph_cache()  # closeness keys its P2.3 cache by generation
    yield d
    gq.clear_graph_cache()
    d.close()


def test_projection_resolver_excludes_membership(con):
    types = alg._centrality_edge_types(con)
    assert types == ["competes_with"]


def test_projection_resolver_falls_back_without_fin():
    bare = duckdb.connect()
    try:
        assert alg._centrality_edge_types(bare) is None
    finally:
        bare.close()


@pytest.mark.parametrize(
    "fn",
    [
        alg.degree_centrality,
        alg.closeness_centrality,
        alg.betweenness_centrality,
        alg.eigenvector_centrality,
        alg.harmonic_centrality,
        alg.laplacian_centrality,
        alg.local_reaching_centrality,
    ],
)
def test_db_path_excludes_membership_hub(con, fn):
    res = fn(con)
    assert not (_HUBS & set(res)), f"{fn.__name__}: membership hub leaked in"
    assert set(res) == {"A", "B", "C"}


def test_db_path_excludes_membership_hub_katz(con):
    # katz alpha pinned small (spectral radius safety on any projection)
    res = alg.katz_centrality(con, alpha=1e-4)
    assert not (_HUBS & set(res))
    assert set(res) == {"A", "B", "C"}


def test_db_path_louvain_excludes_membership_hub(con):
    res = alg.louvain_communities(con)
    assert not (_HUBS & set(res.labels))
    assert set(res.labels) == {"A", "B", "C"}


def test_db_path_louvain_modularity_excludes_membership(con):
    # runs through the same exclusion rule; smoke value check
    assert alg.compute_louvain_modularity(con) >= 0.0


def test_synthetic_louvain_bypasses_exclusion(con):
    res = alg.louvain_communities(con, edges=_ALL)
    assert _IDS["IDX"] in res.labels
    assert set(res.labels) == {_IDS[n] for n in ("A", "B", "C", *_HUB_NAMES)}


def test_db_path_voterank_excludes_membership_hub(con):
    seeds = alg.voterank_seeds(con)
    assert not (_HUBS & set(seeds))
    assert set(seeds) <= {"A", "B", "C"}


def test_synthetic_edges_bypass_exclusion(con):
    # Synthetic edges define their own graph: the stars ARE the input here.
    res = alg.closeness_centrality(con, edges=_ALL)
    assert _IDS["IDX"] in res
    assert set(res) == {_IDS[n] for n in ("A", "B", "C", *_HUB_NAMES)}


def test_exclusion_mirrors_are_pinned_equal():
    """One rule, four homes: ``scipy_bridge`` cannot import ``algorithms``
    at module level, so the set is mirrored per module. This test is what
    keeps the next edge-type ruling from landing in only some of them."""
    full = frozenset(scipy_bridge.LANE_EXCLUDED_EDGE_TYPES)
    assert alg.EDGE_TYPES_EXCLUDED_FROM_CENTRALITY == full
    assert l1_betweenness.INDEX_NOISE == full
    assert l1_mst.INDEX_NOISE == full
    default = (
        inspect.signature(scipy_bridge.load_centrality_projection)
        .parameters["exclude_edge_types"]
        .default
    )
    assert tuple(default) == (
        "listed_on_index",
        *scipy_bridge.PLACE_HUB_EDGE_TYPES,
        *scipy_bridge.NOTE_HUB_EDGE_TYPES,
        *scipy_bridge.PAPER_HUB_EDGE_TYPES,
    )
