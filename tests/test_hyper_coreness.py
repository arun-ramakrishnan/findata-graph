"""hyper_coreness_lines: (k,k)-core on hand-built incidence stores."""

from __future__ import annotations

import sqlite3

from helpers.graph.stats import hyper_coreness_lines


def _conn(hyperedges, incidences):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY)")
    con.execute("CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT)")
    con.executemany("INSERT INTO hyper_edges (id) VALUES (?)", [(e,) for e in hyperedges])
    con.executemany("INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)", incidences)
    return con


def test_single_hyperedge_gives_k1():
    # One hyperedge {a,b,c}: after the first node peels the edge has < 3
    # members, so nothing sustains k=2.
    con = _conn([1], [(1, "a"), (1, "b"), (1, "c")])
    joined = "\n".join(hyper_coreness_lines(con))
    assert "max_k=1" in joined


def test_two_shared_hyperedges_reach_k2():
    # a,b share two size-3 hyperedges, so the edge side sustains k=2.
    con = _conn([1, 2], [(1, "a"), (1, "b"), (1, "c"), (2, "a"), (2, "b"), (2, "d")])
    joined = "\n".join(hyper_coreness_lines(con))
    assert "max_k=2" in joined


def test_absent_store_returns_empty():
    con = sqlite3.connect(":memory:")
    assert hyper_coreness_lines(con) == []
