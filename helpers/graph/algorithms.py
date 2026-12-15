#!/usr/bin/env python3
"""Graph algorithms for the FinData knowledge graph.

**Architecture (post-duckpgq-retirement, 2026-08-14):** duckpgq was fully
retired (Phases A-E, doc/improvements/archive/graph/duckpgq_retirement.txt) —
it was the sole reason DuckDB was pinned to 1.5.4. Everything now runs on
plain SQL (pattern queries as JOINs over the materialised e_* tables in
``helpers/graph/query.py``; shortest_path as a level-by-level BFS over the
materialised e_all_und adjacency — sql_capability_unlocks B2) plus the
Onager community extension (Apache-2.0) for all graph algorithms.
NetworkX was retired earlier (2026-08-14 consolidation).

| Metric                         | Engine        |
|--------------------------------|---------------|
| pagerank                       | Onager        |
| weakly_connected_component     | Onager        |
| local_clustering_coefficient   | Onager        |
| shortest_path (single label)   | BFS over e_all_und |
| louvain_community              | Onager        |
| betweenness_centrality         | l1b-fold (ROUTING) |
| degree_centrality             | Onager        |
| closeness_centrality           | scipy (ROUTING) |
| eigenvector_centrality         | Onager        |

DB-backed `closeness_centrality` / `harmonic_centrality` calls through
``compute()`` route to the scipy lane
(``helpers/graph/scipy_bridge.py`` — the ROUTING table is the single
source of truth); the low-level functions above stay Onager,
full-population, and synthetic-``edges=`` calls never route.

Onager needs no property graph and stores nothing of its own: it reads the
``graph_edges`` table, projected as plain ``(src, dst, weight)`` integer
edge ids. See helpers/graph/onager.py and doc/design/graph_design.md.

The query wrappers live in ``helpers/graph/query.py`` (plain SQL) and
``helpers/graph/onager.py`` (Onager). This module hosts:
  - A unified ``compute(metric, con=...)`` dispatcher that picks the engine.
  - ``write_analytics()`` — persist results to ``graph_analytics`` (UPSERT).
  - CLI: ``python3 helpers/graph/algorithms.py {degree|pagerank|betweenness|louvain|wcc|clustering|closeness|eigenvector} [--apply]``,
    plus the ``link-predict`` command (Phase 1 of
    doc/improvements/archive/graph/graph_algos.txt — candidate missing-edge
    hypotheses; persisted to ``graph_analytics`` as per-node candidate
    lists under the ``link_prediction`` metric). Writes are opt-in
    ``--apply`` for every metric (D13); dry-run by default.

Conventions (mirrors helpers/graph/query.py):
  - SQLite (memory/research.db) is the sole source of truth.
  - All SQLite access goes through ``helpers.core.db.connect()``.
  - Results are recompute-on-demand, never persisted as Python objects.
  - Results written to ``graph_analytics`` (PRIMARY KEY metric, entity_name)
    via UPSERT.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from datetime import datetime

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple

# Make `from helpers.* import ...` work when this file is run directly as a
# script (`python3 helpers/graph/algorithms.py ...`) — pytest already puts
# the repo root on sys.path, but a bare `python3 <script>` does not.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from helpers.core import duckdb_shared as _ds  # noqa: E402
from helpers.core.db import connect  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402
from helpers.core.forkmap import ForkPool  # noqa: E402

# Metric wrappers from query.py — Onager-backed since Phase A of the
# duckpgq-retirement proposal (formerly duckpgq-native):
from helpers.graph.query import (  # noqa: E402
    _current_generation_for_cache,
    _query_cache_get,
    _query_cache_set,
    clustering_coefficient as _graph_clustering,
    pagerank as _graph_pagerank,
    pagerank_weighted as _graph_pagerank_weighted,
    weakly_connected_components as _graph_wcc,
)
from helpers.graph import query as _graph_query  # noqa: E402


def duckdb_connect(*args: Any, **kwargs: Any) -> Any:
    """query.connect resolved at CALL time, not import time: seams that
    patch helpers.graph.query.connect (tests/conftest.py
    seeded_graph_sqlite_db patches it hermetically) must stay effective
    even for modules first imported inside the patch window — an
    early-bound `from ... import connect` captured the fixture mock
    permanently and broke every later consumer (2026-08-30
    test_graph_stats interference)."""
    return _graph_query.connect(*args, **kwargs)


# Onager-backed metrics with in-tree fallbacks (onager has no duckdb-2.0
# build — completed.md #427): graph_fallbacks exports the same signatures
# and dispatches onager → igraph/scipy/SQL per call, so no lane aborts.
from helpers.graph.graph_fallbacks import (  # noqa: E402
    OnagerUnavailable,
    _extension_first,
    onager_betweenness,
    onager_clustering,
    onager_closeness,
    onager_components,
    onager_degree,
    onager_eigenvector,
    onager_graph_metrics,
    onager_harmonic,
    onager_katz,
    onager_laplacian,
    onager_link_prediction,
    onager_local_reaching,
    onager_voterank,
    onager_louvain,
    onager_pagerank,
    with_onager_connection,
)
from helpers.graph.onager import (  # noqa: E402
    DEFAULT_PREDICTION_EDGE_TYPES,
    PREF_ATTACH_STORE_CAP,
)

PROJECT_ROOT = _PROJECT_ROOT
DB_PATH = PROJECT_ROOT / "memory" / "research.db"


# --------------------------------------------------------------------------- #
# Result containers
# --------------------------------------------------------------------------- #
class LouvainResult(NamedTuple):
    """Result of Louvain community detection.

    ``labels`` maps entity_name -> community id (int). ``modularity`` is the
    graph-level modularity score of that partition.
    """

    labels: dict[str, int]
    modularity: float


# --------------------------------------------------------------------------- #
# Onager-backed metric functions (replace the old NetworkX bridge)
# --------------------------------------------------------------------------- #
def louvain_communities(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> LouvainResult:
    """Louvain community detection via Onager.

    Returns a ``LouvainResult(labels name->community_id, modularity float)``.
    DB path applies the index-membership exclusion (same rule as the
    centralities — index co-membership is not a relationship; see
    EDGE_TYPES_EXCLUDED_FROM_CENTRALITY).
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_louvain(con)
            if cached is not None:
                return LouvainResult(labels=cached[0], modularity=cached[1])
        labels, modularity = _onager_central(onager_louvain, con, edges)
    finally:
        if own:
            con.close()
    return LouvainResult(labels=labels, modularity=modularity)


def compute_louvain_modularity(con: Any | None = None) -> float:
    """Return just the Louvain modularity score for the whole graph."""
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        return _onager_central(onager_louvain, con, None)[1]
    finally:
        if own:
            con.close()


def eigenvector_centrality(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> dict[str, float]:
    """Eigenvector centrality (unweighted) -> {entity_name: score}."""
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_eigenvector")
            if cached is not None:
                return cached
        return _onager_central(onager_eigenvector, con, edges)
    finally:
        if own:
            con.close()


def closeness_centrality(
    con: Any | None = None,
    approximate: bool | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[str, float]:
    """Closeness centrality (unweighted) -> {entity_name: score}.

    ``approximate`` is accepted for API compatibility but ignored: Onager
    computes exact closeness (it is fast enough at our scale).

    DB-backed results (``edges=None``) are cached per generation in the
    query-result cache (P2.3) and served from the persistent
    ``v_centrality_closeness`` table stamped at rebuild
    (graph_centrality_persistent_cache), mirroring ``graph_metrics``: the
    scores are a pure function of the edge set, which only changes when
    the SQLite source bumps its generation; ``clear_graph_cache()``
    (rebuild/refresh) evicts the dict entry. Synthetic ``edges=`` calls
    bypass both layers — they are cheap and may deliberately differ from
    the DB projection.
    """
    key = None
    if edges is None:
        try:
            gen = _current_generation_for_cache()
        except Exception:  # noqa: S110  # best-effort; absence just disables the cache
            gen = None
        key = ("closeness_centrality", gen)
        cached = _query_cache_get(key)
        if cached is not None:
            return cached
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        disk = _cached_central_scores(con, "v_centrality_closeness") if edges is None else None
        if disk is not None:
            if key is not None:
                _query_cache_set(key, disk)  # table -> dict: later reads skip the SQL
            return disk
        result = _onager_central(onager_closeness, con, edges)
    finally:
        if own:
            con.close()
    if key is not None:
        _query_cache_set(key, result)
    return result


def betweenness_centrality(
    con: Any | None = None,
    top_k: int | None = None,
    approximate: bool | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[str, float]:
    """Betweenness centrality (unweighted) -> {entity_name: score}.

    ``approximate`` is accepted for API compatibility but ignored: Onager
    computes exact betweenness efficiently. ``top_k`` returns only the
    ``top_k`` highest-scoring nodes.
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_betweenness")
            if cached is not None:
                bc = cached
            else:
                bc = _onager_central(onager_betweenness, con, edges)
        else:
            bc = _onager_central(onager_betweenness, con, edges)
    finally:
        if own:
            con.close()
    if top_k is not None and top_k > 0:
        return dict(sorted(bc.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k])
    return bc


def degree_centrality(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> dict[str, float]:
    """Degree centrality -> {entity_name: score}, normalised by (n-1)."""
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_degree")
            if cached is not None:
                return cached
        return _onager_central(onager_degree, con, edges)
    finally:
        if own:
            con.close()


# --------------------------------------------------------------------------- #
# Extra centralities (Phase 3, doc/improvements/archive/graph/graph_algos.txt)
# --------------------------------------------------------------------------- #
def harmonic_centrality(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> dict[str, float]:
    """Harmonic centrality (unweighted) -> {entity_name: score}."""
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_harmonic")
            if cached is not None:
                return cached
        return _onager_central(onager_harmonic, con, edges)
    finally:
        if own:
            con.close()


def katz_centrality(
    con: Any | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    alpha: float = 0.0001,
    beta: float = 1.0,
) -> dict[str, float]:
    """Katz centrality -> {entity_name: score}.

    ``alpha`` is pinned to 1e-4 by default: Onager's default 0.1 diverges
    on the live graph (see ``onager_katz``). Raise it only for small /
    known-spectral-radius projections.
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_katz")
            if cached is not None:
                return cached
        return _onager_central(onager_katz, con, edges, alpha=alpha, beta=beta)
    finally:
        if own:
            con.close()


def laplacian_centrality(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> dict[str, float]:
    """Laplacian centrality (Qi et al., unweighted) -> {entity_name: score}."""
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_laplacian")
            if cached is not None:
                return cached
        return _onager_central(onager_laplacian, con, edges)
    finally:
        if own:
            con.close()


def local_reaching_centrality(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> dict[str, float]:
    """Local reaching centrality -> {entity_name: score}.

    Onager's variant: the size of the node's 2-hop neighbourhood
    (incl. itself) — see ``onager_local_reaching``.
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_central_scores(con, "v_centrality_local_reaching")
            if cached is not None:
                return cached
        return _onager_central(onager_local_reaching, con, edges)
    finally:
        if own:
            con.close()


def voterank_seeds(
    con: Any | None = None, edges: list[tuple[int, int, float]] | None = None
) -> list[str]:
    """VoteRank seed set -> ordered list of entity names.

    List-valued (like link prediction), so it is NOT in
    ``_METRIC_DISPATCH``; the CLI persists it via ``_persist_voterank``.
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        if edges is None:
            cached = _cached_voterank(con)
            if cached is not None:
                return cached
        return list(_onager_central(onager_voterank, con, edges))
    finally:
        if own:
            con.close()


# --------------------------------------------------------------------------- #
# Whole-graph structural metrics (Phase 2, doc/improvements/archive/graph/graph_algos.txt)
# --------------------------------------------------------------------------- #
def graph_metrics(
    con: Any | None = None, edge_types: list[str] | None = None
) -> dict[str, float | int | None]:
    """Whole-graph structural metrics (density, diameter, radius,
    avg_path_length, transitivity, triangles, avg_clustering,
    assortativity) via Onager — one round-trip.

    ``edge_types=None`` projects the FULL edge set (all types). Metrics are
    unweighted; diameter/radius/avg_path_length are ``None`` on a
    disconnected projection; ``triangles`` is the unique-triangle count.
    Returns ``{}`` on an empty edge set. Consumers:
    ``make graph-stats`` and ``/api/graph/stats`` (structure block).

    Result is cached per (generation, edge_types) in the query-result cache
    (P2.3) — the metrics are a pure function of the edge set, which only
    changes when the SQLite source bumps its generation. Computing them is
    ~1.5 s cold on the live graph (I4, 2026-12-12: the edge-centric scipy
    kernel in helpers/graph/onager.py, measured against the Onager SQL lane's
    ~5.4 s); the cache makes repeat calls (every ``/api/graph/stats``
    request, repeated ``make graph-stats`` runs) near-free.
    ``clear_graph_cache()`` (invoked on every rebuild/refresh) evicts the
    entry, so the first call after a data change recomputes.
    """
    try:
        gen = _current_generation_for_cache()
    except Exception:  # noqa: S110  # best-effort; absence of generation just disables the cache
        gen = None
    key = ("graph_metrics", tuple(edge_types or []), gen)
    cached = _query_cache_get(key)
    if cached is not None:
        return cached
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        result = _extension_first(onager_graph_metrics, con, edge_types=edge_types)
    finally:
        if own:
            con.close()
    _query_cache_set(key, result)
    return result


# --------------------------------------------------------------------------- #
# Link prediction (Phase 1, doc/improvements/archive/graph/graph_algos.txt)
# --------------------------------------------------------------------------- #
def link_prediction(
    con: Any | None = None,
    edge_types: list[str] | None = None,
    *,
    method: str = "jaccard",
    top: int | None = None,
    allow_all_pairs: bool = False,
) -> list[tuple[str, str, float]]:
    """Rank candidate (missing) edges by neighbourhood similarity.

    Returns ``[(entity_a, entity_b, score), ...]`` sorted by score
    descending. Pairs already connected in the projected subgraph are
    excluded — this is a hypothesis list of *missing* typed edges (the H1
    extraction backlog), most useful for the symmetric types
    (competes_with / jv_with / same_group).

    ``edge_types=None`` projects the non-membership types
    (co_mentioned_in, jv_with, competes_with, same_group) so predictions
    are not dominated by trivial sector co-occurrence (proposal risk #1).
    ``method``: jaccard | adamic-adar | common-neighbors | pref-attach |
    resource-alloc. ``allow_all_pairs`` gates the ``pref-attach`` DB path
    (all-pairs extension — refused without it, see onager_link_prediction).

    Deliberately NOT in ``_METRIC_DISPATCH``: that registry serves the
    node-keyed ``{entity_name: value}`` contract; link prediction is
    pair-valued, so persistence (opt-in ``--apply``, D13) is done by the
    CLI via ``_persist_link_prediction``,
    which stores per-node candidate lists under the ``link_prediction``
    metric. This function itself stays pure/read-only.
    """
    own = False
    if con is None:
        con = duckdb_connect(read_only=True)
        own = True
    try:
        return _extension_first(
            onager_link_prediction,
            con,
            edge_types=edge_types,
            method=method,
            top=top,
            allow_all_pairs=allow_all_pairs,
        )
    finally:
        if own:
            con.close()


def _persist_link_prediction(
    pairs: list[tuple[str, str, float]],
    method: str,
    edge_types: list[str] | None,
    conn: Any | None = None,
) -> int:
    """Persist link-prediction pairs to ``graph_analytics`` (UPSERT).

    The table is node-keyed (PK metric, entity_name), so each predicted pair
    fans out to BOTH endpoints: every node gets a row under the
    ``link_prediction`` metric whose JSON value carries the provenance
    (method + edge_type projection) and that node's candidate list::

        {"method": "jaccard", "edge_types": ["co_mentioned_in", ...],
         "candidates": [{"name": "<other endpoint>", "score": 1.0}, ...]}

    Recomputing with a different method/projection replaces the previous
    rows wholesale (UPSERT on the same metric name), so there is exactly one
    authoritative prediction set at any time. Nodes with no candidates get
    no row. Returns the number of entity rows written.
    """
    projection = list(edge_types) if edge_types is not None else list(DEFAULT_PREDICTION_EDGE_TYPES)
    values: dict[str, dict[str, Any]] = {}

    def _node_row(name: str) -> dict[str, Any]:
        # Any (not dict[str, dict[str, Any]]): ["candidates"] is a list;
        # the narrower annotation makes ty reject .append below.
        return values.setdefault(
            name, {"method": method, "edge_types": projection, "candidates": []}
        )

    for a, b, score in pairs:
        _node_row(a)["candidates"].append({"name": b, "score": score})
        _node_row(b)["candidates"].append({"name": a, "score": score})
    if method == "pref-attach":
        # Unbounded pref-attach output (~243M pairs) is infeasible by
        # nature: persist per-node top-100 (API serves top<=100; pairs
        # arrive globally score-ordered so per-node lists are pre-sorted).
        for row in values.values():
            del row["candidates"][PREF_ATTACH_STORE_CAP:]
    if not values:
        return 0
    # graph_analytics_integrity S4: payload metrics reconcile on write —
    # the per-node candidate population IS the metric's population, so rows
    # for entities that left the projection are pruned in the same
    # transaction (the UPSERT-only version held three date generations /
    # 9,606 rows at once).
    return write_analytics("link_prediction", values, conn=conn, replace_population=True)


def _persist_voterank(seeds: list[str], conn: Any | None = None) -> int:
    """Persist the VoteRank seed set to ``graph_analytics`` (UPSERT).

    VoteRank is graph-valued (one ordered seed list for the whole
    projection), not node-keyed, so — mirroring link_prediction — every
    seed node gets a row under the ``voterank`` metric carrying the same
    provenance payload::

        {"seeds": ["First Seed", "Second Seed", ...]}

    Recomputing replaces the previous rows wholesale
    (``replace_population=True`` — the stored population is exactly the
    seed set; the plain-UPSERT version accumulated seven generations and
    the API served the oldest one, graph_analytics_integrity D2). Returns
    the number of entity rows written.
    """
    if not seeds:
        return 0
    values = {name: {"seeds": list(seeds)} for name in seeds}
    return write_analytics("voterank", values, conn=conn, replace_population=True)


# --------------------------------------------------------------------------- #
# Unified dispatcher
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Metric dispatch
# --------------------------------------------------------------------------- #
# Each handler receives the full parameter set and ignores what it does not use
# via the ``**_`` catch-all, keeping ``compute`` free of a long branch chain.
def _resolve_approx(approximate: bool | None, default: bool) -> bool:
    return default if approximate is None else bool(approximate)


# Centrality projection (graph_centrality_index_noise, 2026-09-19):
# listed_on_index is 36% of all edges (57 star hubs, top degree 752) and
# is a semi-annual CSV list, not an editorial relation — with it in the
# projection NIFTY SME EMERGE ranks betweenness #2 and SME smallcaps
# whose only graph presence is that index fill ranks #7-#10. The nine
# Onager-backed centralities below therefore EXCLUDE it on the DB path.
# Louvain joins the same rule (operator decision 2026-09-19: with
# membership edges the 503-member SME EMERGE roster collapsed into ONE
# 495-member community — the partition mirrored the index list, not
# relationships; communities also churn wholesale every reconstitution).
#
# Place hubs join the exclusion (operator decision 2026-12-06). The
# 2026-12-04 ticker/exchange layer added listed_in (10,477 edges) and
# home_country (10,562) — membership stars over venues and countries, the
# same artifact class as the index fill. A deny-list admits new types
# unreviewed, so they entered every centrality here: `india` (6,081
# edges) ranked betweenness #1 (0.455), eigenvector #1 (0.567) and
# closeness #1, and Louvain's two largest "communities" became the India
# / Japan listing sets (4,998 / 3,872 nodes). PPR and the chain lanes had
# already dropped both types (2026-11-06). Lesson for the next edge-type
# landing: a star-shaped membership family needs a ruling here on day one.
# Co-citation stars joined the same day (S2 of the same record): the
# `cited_in` projection makes each edition a hub of the notes quoting it
# — 135 editions held 10.5% of the raw betweenness mass, one note-ranked
# edition at 9x the top company (company ranks held, Spearman 0.9955,
# but Bharti Hexacom moved x1.76).
# Resolved dynamically (SELECT DISTINCT minus the exclusion) so new edge
# types join automatically; synthetic edges= and explicit edge_types
# bypass. pagerank keeps its own ECONOMIC allow-list (query.py /
# onager.ECONOMIC_EDGE_TYPES) and was never exposed to this noise; the
# wcc/clustering defaults joined this universe on 2026-10-30
# (graph_analytics_integrity S2/S3).
EDGE_TYPES_EXCLUDED_FROM_CENTRALITY = frozenset(
    {"listed_on_index", "listed_in", "home_country", "cited_in"}
)


def _centrality_edge_types(con: Any) -> list[str] | None:
    """DB-backed centrality projection: all edge types except the
    membership-star exclusion — index, venue, country and co-citation
    (graph_centrality_index_noise; place hubs and cited_in added
    2026-12-06). Falls
    back to ``None`` (all edges) when ``fin`` is unreadable — the
    exclusion is a semantics refinement, never a hard failure.

    part_of/has_company retirement (2026-10-19): the pair no longer has
    ``fin.graph_edges`` rows, so a bare DISTINCT would silently drop
    sector membership from the projection — the lane would then disagree
    with the SQLite readers, which project the pair back out of the
    canonical hyperedges (measured: Katz parity fell 0.9999 -> 0.9949).
    The projected labels are therefore added whenever the incidence
    store exists; ``onager._edge_source_sql`` is what supplies the rows.
    """
    try:
        rows = con.execute("SELECT DISTINCT edge_type FROM fin.graph_edges").fetchall()
    except Exception:  # noqa: S110  # best-effort: unreadable fin -> all edges
        return None
    types = [r[0] for r in rows if r[0] not in EDGE_TYPES_EXCLUDED_FROM_CENTRALITY]
    try:
        con.execute("SELECT COUNT(*) FROM fin.hyper_incidences").fetchone()
    except Exception:  # noqa: S110  # pre-retirement restore: no store, no pair
        pass
    else:
        for projected in ("part_of", "has_company"):
            if projected not in types:
                types.append(projected)
    return types or None


_LANE_SERVED_FAMILIES = frozenset({"onager_closeness", "onager_harmonic", "onager_betweenness"})
"""Families whose DB-universe belongs to a scipy_bridge ROUTING lane
(closeness/harmonic → SCIPY, betweenness → L1B_FOLD) — the extension
must not compute them or the served contract forks (the same reason the
stamp drops those tables). Synthetic-edges calls keep today's fallback
behaviour too: uniform per family is easier to reason about than
per-call-shape routing."""


def _onager_central(fn, con, edges, **kw):
    """Dispatch an Onager centrality with the centrality projection rule.

    DB path (``edges is None``): apply the index-noise exclusion. Synthetic
    ``edges=`` lists pass through untouched (they define their own graph).

    Engine order: the signed onager distribution wins per call via
    :func:`_extension_first` when installed; lane-served families stay
    on ``fn`` outright.
    """
    if fn.__name__ in _LANE_SERVED_FAMILIES:
        if edges is not None:
            return fn(con, edges=edges, **kw)
        return fn(con, edge_types=_centrality_edge_types(con), edges=edges, **kw)
    if edges is not None:
        return _extension_first(fn, con, edges=edges, **kw)
    return _extension_first(fn, con, edge_types=_centrality_edge_types(con), edges=edges, **kw)


# --------------------------------------------------------------------------- #
# Persistent centrality cache (graph_centrality_persistent_cache, 2026-09-21)
# --------------------------------------------------------------------------- #
# query._materialise_centrality_cache stamps the ten structural metrics
# into v_centrality_* tables at every rebuild. The DB read path below
# serves a non-empty table; a cold/stale/older cache (table missing or
# empty) falls through to live compute exactly as before. Readers never
# write — the single-writer rebuild contract is untouched. ``--compute``
# (CLI), the perf benchmarks, and the rebuild stamp itself run under
# bypass_centrality_cache() so compute paths stay measurable.
_BYPASS_CENTRALITY_CACHE: ContextVar[bool] = ContextVar("bypass_centrality_cache", default=False)


@contextmanager
def bypass_centrality_cache():
    """Force the compute path for the cached metric family (scoped)."""
    token = _BYPASS_CENTRALITY_CACHE.set(True)
    try:
        yield
    finally:
        _BYPASS_CENTRALITY_CACHE.reset(token)


def _table_never_stamped(table: str) -> bool:
    """True when ``_stamp_score_metric`` DROPS ``table`` by construction.

    Lane-served families (``scipy_bridge.ROUTING`` → SCIPY / L1B_FOLD) never
    get a ``v_centrality_<metric>`` table — the stamp deletes any stale one so
    absence stays the "compute on demand" contract
    (``helpers/graph/query.py:_stamp_score_metric``). Reading such a table is
    therefore a guaranteed miss: one failed SQL round-trip plus a misleading
    "historically slow" advisory on every call. Routing is re-read per call, so
    reverting a ROUTING value resumes both the stamp and the read.
    """
    if not table.startswith("v_centrality_"):
        return False
    metric = f"{table.removeprefix('v_centrality_')}_centrality"
    try:
        from helpers.graph import scipy_bridge as _sb

        return _sb.ROUTING.get(metric) in ("SCIPY", "L1B_FOLD")
    except Exception:  # noqa: S110  # best-effort; unknown -> behave as before
        return False


def _cached_central_scores(con: Any, table: str) -> dict[str, Any] | None:
    """Serve ``{name: score}`` from a warm ``v_centrality_<metric>`` table.

    None (=> compute as today) when bypassed, the table is absent (cold /
    older cache / unstamped metric), or empty. Best-effort by design —
    the disk layer must never make a read harder than the compute it
    replaces. On a miss for a historically slow table, say what comes
    next (and its lane alternative) instead of hanging silently.
    """
    if _BYPASS_CENTRALITY_CACHE.get():
        return None
    if _table_never_stamped(table):
        # Not a "miss" — this table is dropped on purpose (lane-served).
        # S5: no SQL, no advisory; the compute path below is the fast lane.
        return None
    try:
        rows = con.execute(f"SELECT name, score FROM {table}").fetchall()  # noqa: S608
    except Exception:  # noqa: S110  # cold/older cache -> compute
        _advise_slow_miss(table)
        return None
    if not rows:
        _advise_slow_miss(table)
        return None
    return {n: s for n, s in rows} or None


#: Stamp-miss advisories. Lane-served families never have a table (the stamp
#: drops them on purpose), so their hint describes the lane rather than a
#: "cold stamp" cost: the pre-S5 text claimed "≈150-163 s cold" for closeness,
#: but that cost belongs to the vendored-extension path this code never takes —
#: measured 2026-11-10: DuckDB direct 19,130 values in 9.4 s, synthetic
#: ``edges=`` 1.06 s, extension twin 137.6 s (proposal
#: quadratic_regex_sweep_and_cleanups.md, S5). Fast tables miss silently.
_LANE_TABLE_HINTS = {
    "v_centrality_closeness": "lane-served (scipy_bridge.ROUTING: SCIPY) — unstamped by design; computing live (~9 s from DuckDB at live scale)",
    "v_centrality_harmonic": "lane-served (scipy_bridge.ROUTING: SCIPY) — unstamped by design; computing live",
    "v_centrality_betweenness": "lane-served (scipy_bridge.ROUTING: L1B_FOLD) — unstamped by design; computing via the 2-core fold",
}

#: One advisory per table per process: the pre-S5 form re-printed on every
#: call, which turned an operator hint into stderr noise.
_ADVISED_TABLES: set[str] = set()


def _advise_slow_miss(table: str) -> None:
    hint = _LANE_TABLE_HINTS.get(table)
    if hint is None or table in _ADVISED_TABLES:
        return
    _ADVISED_TABLES.add(table)
    print(f"centrality cache: {table} absent — {hint}", file=sys.stderr)


def _cached_voterank(con: Any) -> list[str] | None:
    """Serve the ordered VoteRank seed list (score = 1-based seed rank)."""
    if _BYPASS_CENTRALITY_CACHE.get():
        return None
    try:
        rows = con.execute(
            "SELECT name FROM v_centrality_voterank ORDER BY score"  # noqa: S608
        ).fetchall()
    except Exception:  # noqa: S110
        return None
    return [r[0] for r in rows] or None


def _cached_louvain(con: Any) -> tuple[dict[str, int], float] | None:
    """Serve ``(labels, modularity)`` from the louvain table + _build_meta.

    Both halves or neither: a table without the modularity stamp (or vice
    versa) is a torn read from an older layout — compute both instead.
    """
    if _BYPASS_CENTRALITY_CACHE.get():
        return None
    try:
        rows = con.execute("SELECT name, community_id FROM v_centrality_louvain").fetchall()
        mod = con.execute("SELECT value FROM _build_meta WHERE key='louvain_modularity'").fetchone()
    except Exception:  # noqa: S110
        return None
    if not rows or mod is None or mod[0] is None:
        return None
    return {n: int(c) for n, c in rows}, float(mod[0])


def _run_pagerank(con, *, edges, edge_label, vertex_label, as_of=None, **_) -> dict[str, Any]:
    if edges is not None:
        return onager_pagerank(con, edges=edges, weighted=False)
    return {
        n: s
        for n, s in _graph_pagerank(
            con, edge_label=edge_label, vertex_label=vertex_label, as_of=as_of
        )
    }


def _run_pagerank_weighted(
    con, *, edges, edge_label, vertex_label, as_of=None, weight_transform="log1p", **_
) -> dict[str, Any]:
    """pagerank_graph_enhancements S2: weighted variant over the same
    projection — consumes carried edge weights (cited_in n_quotes+1,
    invested_in stakes, competes_with similarity).

    ``as_of`` (S3): restricts the projection to edges valid at that date
    (NULL valid_from counts as always-valid; valid_to must be after D).

    ``weight_transform`` defaults to log1p (see
    ``algorithm_wrappers.pagerank_weighted`` for the trial rationale);
    pass identity for the pre-2026-12-03 ranking.
    """
    if edges is not None:
        return onager_pagerank(con, edges=edges, weighted=True, weight_transform=weight_transform)
    return {
        n: s
        for n, s in _graph_pagerank_weighted(
            con,
            edge_label=edge_label,
            vertex_label=vertex_label,
            as_of=as_of,
            weight_transform=weight_transform,
        )
    }


def _run_wcc(con, *, edges, edge_label, vertex_label, **_) -> dict[str, Any]:
    if edges is not None:
        return onager_components(con, edges=edges)
    # graph_analytics_integrity S3 (D3): one universe per metric. wcc's
    # BelongsTo default resolves to the part_of star — components that
    # just mirror sector classification. The default joins the same
    # `_centrality_edge_types` universe the other ten centralities use
    # (S2's operator-approved width); non-default edge_label overrides
    # keep the single-type view.
    if edge_label == "BelongsTo" and vertex_label == "Entity":
        types = _centrality_edge_types(con)
        if types is not None:
            return {n: int(c) for n, c in onager_components(con, edge_types=types).items()}
    return {n: c for n, c in _graph_wcc(con, edge_label=edge_label, vertex_label=vertex_label)}


def _run_clustering(con, *, edges, edge_label, vertex_label, **_) -> dict[str, Any]:
    if edges is not None:
        return onager_clustering(con, edges=edges)
    # graph_analytics_integrity S2 (D1): the BelongsTo default resolves to
    # part_of — a triangle-free star forest since the part_of/has_company
    # retirement (2026-10-19) — so every local clustering coefficient was
    # 0.0 by construction (1,209 stored rows, 1 distinct value while the
    # live function returned nonzero for all of them). The default now
    # computes over the same `_centrality_edge_types` universe the other
    # nine centralities use (operator direction 2026-10-30: the 19-type
    # width stands; strict ECONOMIC stays a fallback if hub noise shows
    # up). Non-default edge_label overrides keep the single-type view.
    if edge_label == "BelongsTo" and vertex_label == "Entity":
        types = _centrality_edge_types(con)
        if types is not None:
            return onager_clustering(con, edge_types=types)
    return {
        n: c for n, c in _graph_clustering(con, edge_label=edge_label, vertex_label=vertex_label)
    }


def _run_louvain(con, *, edges, **_) -> dict[str, Any]:
    return louvain_communities(con, edges=edges).labels


def _run_betweenness(con, *, edges, top_k, approximate, db_path=None, **_) -> dict[str, Any]:
    if edges is None and _l1b_routed():
        result = _run_l1b_lane(db_path)
        if top_k is not None and top_k > 0:
            result = dict(sorted(result.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k])
        return result
    return betweenness_centrality(
        con, top_k=top_k, approximate=_resolve_approx(approximate, True), edges=edges
    )


def _run_degree(con, *, edges, **_) -> dict[str, Any]:
    return degree_centrality(con, edges=edges)


def _scipy_routed(metric: str) -> bool:
    """True when ROUTING assigns ``metric`` to the scipy lane.

    The table (``helpers/graph/scipy_bridge.py``) is the single source of
    truth — never a second list here. Imported lazily: scipy/numpy import
    cost must not land on the ``app.py``/``query.py`` import chains, and
    the lane keeps its ``algorithms`` import function-local, so no cycle.
    """
    from helpers.graph import scipy_bridge as _sb

    return _sb.ROUTING.get(metric) == "SCIPY"


def _ppr_metric_name() -> str:
    """The ROUTING-owned name of the personalized-PageRank metric."""
    from helpers.graph import scipy_bridge as _sb

    return _sb.PPR_METRIC


def _l1b_routed() -> bool:
    """True when ROUTING assigns betweenness to the L1b fold lane.

    Separate from ``_scipy_routed`` because the owner value differs
    (``L1B_FOLD``) and the lane lives in ``l1_betweenness``, not the
    bridge. Flipped 2026-09-23 on the §8.3 countersign (toy harness +
    fresh-bypass parity both exact); the table stays the single source
    of truth — reverting the value restores the Onager path.
    """
    from helpers.graph import scipy_bridge as _sb

    return _sb.ROUTING.get("betweenness_centrality") == "L1B_FOLD"


def _run_l1b_lane(db_path: str | Path | None = None) -> dict[str, float]:
    """Serve betweenness from the L1b 2-core fold (contract population).

    Same fail-loud posture as ``_run_scipy_lane``: pre-flight asserts
    fire before compute with the slow-path cost stated (fresh Onager
    betweenness measured 40-50 s cold at VIGIL scale), drift raises
    ``KeyError`` (UPSERT never deletes — skipping would serve stale
    rows), and no silent Onager fallback exists. Normalization mirrors
    the lane's own apply path (unordered raw over ``(n-1)(n-2)/2``,
    ``n`` = ex-membership endpoints: index, venue and country stars are
    out of the projection, so ``n`` counts neither the hubs nor the
    entities whose only edges are those stars).
    """
    from helpers.graph import l1_betweenness as _l1b

    db = _l1b.DEFAULT_DB_PATH if db_path is None else db_path
    try:
        scores, info = _l1b.compute(db, jobs=1)
    except ImportError as e:
        raise RuntimeError(
            "l1b fold lane unavailable (import failed); refusing Onager "
            f"fallthrough (fresh betweenness ≈40-50 s cold): {e}"
        ) from e
    if not scores:
        raise ValueError(
            "l1b fold lane: empty projection; refusing to persist zeros "
            "(an empty write would poison the contract-shaped tables)"
        )
    # graph_analytics_contract S1: the shared reader (contract table with
    # legacy fallback) — the inline DISTINCT copy is gone so the two lanes
    # cannot drift apart again.
    from helpers.graph import scipy_bridge as _sb

    contract = _sb.contract_sources(db, metric=_l1b.BETWEENNESS_METRIC)
    if not contract:
        raise ValueError(
            "l1b fold lane: empty company contract; refusing to compute "
            "against nothing (check the graph_analytics betweenness rows)"
        )
    missing = [c for c in contract if c not in scores]
    if missing:
        raise KeyError(
            f"contract names missing from the fold projection: {missing[:5]}... "
            "(a name whose only edges are excluded stars is pruned by "
            "helpers/maintenance/seed_analytics_contract.py --prune-stranded; "
            "otherwise rebuild the contract or check edge ingest — UPSERT never "
            "deletes, so skipping would serve stale rows indefinitely)"
        )
    norm = (info["endpoints"] - 1) * (info["endpoints"] - 2) / 2.0
    return {name: scores[name] / norm for name in contract}


def _run_scipy_lane_pair(
    db_path: str | Path | None = None,
) -> dict[str, dict[str, float]]:
    """Serve both SCIPY-routed metrics from one bridge computation.

    Pre-flight asserts fire BEFORE any compute, and every message states
    the slow-path cost it saves (fresh Onager closeness measured
    150-163 s cold at VIGIL scale; harmonic ~192 s stamp-share): a
    missing lane dependency, an empty projection, or a drifting
    contract raises immediately. No silent engine fallback — a failed
    fast leg must fail, never degrade into a silent 150 s run (the CLI
    reports FAIL and continues with the remaining legs).

    Projection (2026-12-06): the lane takes the loader's default
    exclusion (``scipy_bridge.LANE_EXCLUDED_EDGE_TYPES``) — index, venue /
    country and co-citation stars. With the venue / country stars in,
    `india` was served closeness #1 (0.453); the index star stayed until
    the same day's S3 reversed the 2026-10-02 all-edges ruling (9 of the
    top-10 closeness scores were indices once the contract widened).
    Closeness is Wasserman-Faust scaled (``compute(reach_scaled=True)``):
    the contract now covers every projection node, and raw (N-1)/sum_d
    lets a small component outscore the giant.
    Names whose only edges are excluded leave the projection — a name
    that drops out of the contract is pruned by
    ``helpers/maintenance/seed_analytics_contract.py --prune-stranded``
    (dry-run by default), which is what keeps ``source_positions`` from
    raising.
    """
    from helpers.graph import scipy_bridge as _sb

    db = _sb.DEFAULT_DB_PATH if db_path is None else db_path
    try:
        A, names = _sb.load_centrality_projection(db)
    except ImportError as e:
        raise RuntimeError(
            "scipy lane unavailable (scipy/numpy import failed); refusing "
            f"Onager fallthrough (fresh closeness ≈150-163 s cold): {e}"
        ) from e
    if A.shape[0] == 0:
        raise ValueError(
            "scipy lane: empty projection; refusing to persist zeros "
            "(an empty write would poison the contract-shaped tables)"
        )
    contract = _sb.contract_sources(db)
    if not contract:
        raise ValueError(
            "scipy lane: empty company contract; refusing to compute "
            "against nothing (check the graph_analytics closeness rows)"
        )
    # KeyError on drift (names the missing name + the fix); UPSERT never
    # deletes, so silently skipping would serve stale rows indefinitely.
    src = _sb.source_positions(contract, names)
    clo, harm = _sb.compute(A, src, jobs=1, reach_scaled=True)
    return {
        _sb.CLOSINESS_METRIC: {name: float(v) for name, v in zip(contract, clo.tolist())},
        _sb.HARMONIC_METRIC: {name: float(v) for name, v in zip(contract, harm.tolist())},
    }


def _run_heavy_chunk(task: tuple[str, Any]) -> Any:
    kind, payload = task
    if kind == "l1b":
        return _run_l1b_lane()
    if kind == "scipy":
        return _run_scipy_lane_pair()
    if kind == "voterank":
        return voterank_seeds()
    if kind == "link-predict":
        method, edge_types, top, allow_all_pairs, output_path = payload
        pairs = link_prediction(
            edge_types=edge_types,
            method=method,
            top=top,
            allow_all_pairs=allow_all_pairs,
        )
        import pyarrow as pa
        import pyarrow.parquet as pq

        pq.write_table(
            pa.table(
                {
                    "source": [pair[0] for pair in pairs],
                    "target": [pair[1] for pair in pairs],
                    "score": [pair[2] for pair in pairs],
                }
            ),
            output_path,
            compression="zstd",
        )
        return {"path": output_path, "rows": len(pairs)}
    raise ValueError(f"unknown heavy lane: {kind}")


def _read_link_prediction_artifact(
    path: str, limit: int | None = None
) -> list[tuple[str, str, float]]:
    import pyarrow.parquet as pq

    parquet = pq.ParquetFile(path)
    if limit is not None:
        batch = next(
            parquet.iter_batches(batch_size=limit, columns=["source", "target", "score"]),
            None,
        )
        rows = batch.to_pylist() if batch is not None else []
    else:
        rows = parquet.read().to_pylist()
    return [(row["source"], row["target"], float(row["score"])) for row in rows]


def _run_scipy_lane(metric: str, db_path: str | Path | None = None) -> dict[str, float]:
    return _run_scipy_lane_pair(db_path)[metric]


def _run_closeness(con, *, edges, approximate=None, db_path=None, **_) -> dict[str, Any]:
    if edges is None and _scipy_routed("closeness_centrality"):
        return _run_scipy_lane("closeness_centrality", db_path)
    return closeness_centrality(con, approximate=_resolve_approx(approximate, False), edges=edges)


def _run_eigenvector(con, *, edges, **_) -> dict[str, Any]:
    return eigenvector_centrality(con, edges=edges)


def _run_harmonic(con, *, edges, db_path=None, approximate=None, **_) -> dict[str, Any]:
    if edges is None and _scipy_routed("harmonic_centrality"):
        return _run_scipy_lane("harmonic_centrality", db_path)
    return harmonic_centrality(con, edges=edges)


def _run_katz(con, *, edges, **_) -> dict[str, Any]:
    return katz_centrality(con, edges=edges)


def _run_laplacian(con, *, edges, **_) -> dict[str, Any]:
    return laplacian_centrality(con, edges=edges)


def _run_local_reaching(con, *, edges, **_) -> dict[str, Any]:
    return local_reaching_centrality(con, edges=edges)


def _run_pagerank_personalized(
    con, *, seed=None, alpha=0.85, edges=None, db_path=None, sector_scope=False, **_
) -> dict[str, Any]:
    """Scipy exact PPR (not via onager — the extension cannot serve it).

    ``seed`` is required (``ValueError`` if missing). ``edges`` is ignored:
    the lane always runs the scipy centrality projection over SQLite
    ``graph_edges`` (db_path-aware, same as the closeness/harmonic DB
    path). Empty store raises via ``load_centrality_projection``.

    ``sector_scope`` (proposal §5c, hybrid): solve on the seed's sector
    cohort UNION its direct relational neighbours instead of the whole
    projection — bounds ego-localization by construction (Infosys held
    0.4257 self-mass on the global relational projection).
    """
    from helpers.graph.scipy_bridge import (
        DEFAULT_DB_PATH,
        PPR_ALPHA_DEFAULT,
        PPR_INCLUDE_EDGE_TYPES,
        load_centrality_projection,
        personalized_pagerank_scores,
        sector_cohort,
    )

    if not seed:
        raise ValueError("pagerank_personalized requires a seed")
    if alpha is None:
        alpha = PPR_ALPHA_DEFAULT
    eff_db_path = db_path if db_path else DEFAULT_DB_PATH
    A, names = load_centrality_projection(eff_db_path, include_edge_types=PPR_INCLUDE_EDGE_TYPES)
    if sector_scope:
        cohort = sector_cohort(eff_db_path, seed)
        keep = [i for i, n in enumerate(names) if n in cohort]
        if not keep or seed not in {names[i] for i in keep}:
            raise KeyError(f"PPR seed {seed!r} not in the projection")
        A = A[keep][:, keep]
        names = [names[i] for i in keep]
    vec = personalized_pagerank_scores(A, names, seed, alpha=alpha)
    return {names[i]: float(vec[i]) for i in range(len(names))}


_METRIC_DISPATCH: dict[str, Callable[..., dict[str, Any]]] = {
    "pagerank": _run_pagerank,
    "pagerank_weighted": _run_pagerank_weighted,
    "weakly_connected_component": _run_wcc,
    "local_clustering_coefficient": _run_clustering,
    "louvain_community": _run_louvain,
    "betweenness_centrality": _run_betweenness,
    "degree_centrality": _run_degree,
    "closeness_centrality": _run_closeness,
    "eigenvector_centrality": _run_eigenvector,
    "harmonic_centrality": _run_harmonic,
    "katz_centrality": _run_katz,
    "laplacian_centrality": _run_laplacian,
    "local_reaching_centrality": _run_local_reaching,
    "pagerank_personalized": _run_pagerank_personalized,
}


def compute(
    metric: str,
    con: Any | None = None,
    *,
    edges: list[tuple[int, int, float]] | None = None,
    edge_label: str = "BelongsTo",
    vertex_label: str = "Entity",
    top_k: int | None = None,
    approximate: bool | None = None,
    as_of: str | None = None,
    weight_transform: str | None = None,
    db_path: str | Path | None = None,
    seed: str | None = None,
    alpha: float | None = None,
    sector_scope: bool = False,
) -> dict[str, Any]:
    """Compute a single graph metric and return {entity_name: value}.

    All metrics are computed directly from the DuckDB connection via
    Onager — no in-memory NetworkX graph is built — EXCEPT metrics the
    ROUTING table (``helpers/graph/scipy_bridge.py``) assigns to a lane
    (``closeness_centrality`` / ``harmonic_centrality`` → scipy bridge,
    ``betweenness_centrality`` → L1b fold): their DB-backed path runs
    the lane over SQLite ``graph_edges`` and returns the
    persisted-contract population. ``con`` is a DuckDB
    connection from ``helpers.graph.query.connect()``; if omitted, a fresh one
    is opened and closed.

    Parameters
    ----------
    metric : one of pagerank, pagerank_weighted, weakly_connected_component,
        local_clustering_coefficient, louvain_community, betweenness_centrality,
        degree_centrality, closeness_centrality, eigenvector_centrality,
        harmonic_centrality, katz_centrality, laplacian_centrality,
        local_reaching_centrality, pagerank_personalized.
    edge_label : graph label (BelongsTo, CompetesWith, ...) resolved to an
        edge_type for the pagerank/wcc/clustering metrics.
    top_k : optional cap on returned nodes (betweenness_centrality).
    approximate : accepted for API compatibility; ignored by Onager except
        where noted (closeness defaults to False, betweenness to True).
    db_path : SQLite store for SCIPY-routed lanes (default: the live
        ``memory/research.db``); tests pass tmp stores. Ignored by
        Onager-backed metrics.
    seed, alpha : ``pagerank_personalized`` only. ``seed`` required
        (``ValueError`` if missing); ``alpha`` defaults to 0.85.
    sector_scope : ``pagerank_personalized`` only (proposal §5c hybrid) —
        solve on the seed's sector cohort ∪ its direct relational
        neighbours instead of the whole projection.
    """
    own = con is None
    if own:
        con = duckdb_connect(read_only=True)
    try:
        handler = _METRIC_DISPATCH.get(metric)
        if handler is None:
            raise ValueError(f"unknown metric: {metric!r}")
        if metric == "pagerank_weighted" and weight_transform is None:
            # The wrapper's documented default is log1p; compute()'s own
            # default is None so explicit "identity" is honoured and every
            # OTHER metric is unchanged.
            weight_transform = "log1p"
        return handler(
            con,
            edges=edges,
            edge_label=edge_label,
            vertex_label=vertex_label,
            top_k=top_k,
            approximate=approximate,
            as_of=as_of,
            weight_transform=weight_transform or "identity",
            db_path=db_path,
            seed=seed,
            alpha=alpha,
            sector_scope=sector_scope,
        )
    finally:
        if own:
            con.close()


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #
_DEGENERACY_MIN_ROWS = 1_000
"""Below this a constant metric is unremarkable (voterank carries one
shared payload per seed by design)."""


def _analytics_rowcount(metric: str, conn: Any | None = None) -> int:
    """Stored row count for one metric (S3 live-vs-stored reporting)."""
    own = conn is None
    if own:
        conn = connect()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM graph_analytics WHERE metric = ?", (metric,)
        ).fetchone()[0]
    finally:
        if own:
            conn.close()


def _warn_degenerate_metric(metric: str, conn: Any) -> None:
    """Log loudly when a metric's persisted values are ALL identical over a
    large population (graph_analytics_integrity S2 — the defect class
    nothing detected: clustering sat at 1,209 rows / 1 distinct value for
    a month because no gate looks at value diversity). Never fatal.
    """
    try:
        n_rows, n_distinct = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT value) FROM graph_analytics WHERE metric = ?",
            (metric,),
        ).fetchone()
    except Exception as exc:  # noqa: BLE001  guard must never break a write
        print(f"[degeneracy-guard] skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
        return
    if n_rows > _DEGENERACY_MIN_ROWS and n_distinct <= 1:
        print(
            f"WARNING: metric {metric!r} is degenerate: {n_rows} rows, "
            f"{n_distinct} distinct value(s) — the projection is probably "
            "wrong (graph_analytics_integrity S2)",
            file=sys.stderr,
        )


@contextmanager
def _detached_fin(con: Any) -> Iterator[None]:
    """Temporarily DETACH the graph lane's ``fin`` attach (the research
    store) so funnel writers can open the same file in-process.

    Post-S6 the fin attach is a real DuckDB FILE attach, and DuckDB keeps
    a per-process file-handle registry: while fin is held, ANY second open
    of the store — a writer's own funnel conn (``write_analytics`` with
    ``conn=None``) — raises ``ResourceInUseException: Unique file handle
    conflict: ... already attached by database "fin"``. Compute reads go
    through the attach (the _mark_warm doctrine, query.py:1102); the
    persist window is the one place writes MUST go through the funnel
    (``graph_analytics`` lives in the research store, not the warm cache
    that is the conn's main catalog), so the attach is dropped for the
    window and re-attached on exit with the same file/sqlite discipline
    query.py uses. A quack wire attach (served store) is left untouched:
    writers route over the wire too (duckdb_shared.connect_shared), so
    there is no file-handle conflict to defuse.
    """
    try:
        row = con.execute(
            "SELECT type, path FROM duckdb_databases() WHERE database_name = 'fin'"
        ).fetchone()
    except Exception:  # noqa: BLE001 — duckdb.Error or proxy quirk; treat as no-attach
        row = None
    if row is None or (row[0] or "") == "quack" or not row[1]:
        # No fin, a wire attach, or an in-memory/pathless source — nothing
        # to defuse; writers can open their own conns as-is.
        yield
        return
    fin_type, fin_path = str(row[0]), str(row[1])
    con.execute("DETACH fin")
    try:
        yield
    finally:
        if fin_type == "sqlite":
            stmt = f"ATTACH '{fin_path}' AS fin (TYPE sqlite, READ_ONLY)"
        else:
            stmt = f"ATTACH '{fin_path}' AS fin (READ_ONLY)"
        try:
            con.execute(stmt + ";")
        except Exception:  # noqa: BLE001 — best-effort, mirrors _attach_sqlite
            try:
                con.execute("DETACH fin;")
                con.execute(stmt + ";")
            except Exception:  # noqa: BLE001,S110 — best-effort optional read
                pass


_WIRE_CHUNK = 500  # (entity, value) rows per literal statement in _wire_diff_legs


def _wire_values(rows: list[list[str]]) -> str:
    """``(entity_name, value)`` pairs as a literal ``VALUES`` list."""
    return ", ".join(f"({_ds.sql_lit(r[0])}, {_ds.sql_lit(r[1])})" for r in rows)


def _wire_diff_legs(
    conn: Any,
    metric: str,
    now: str,
    new: list[list[str]],
    changed: list[list[str]],
) -> None:
    """The DuckDB batch legs for a quack-wire connection.

    The file-mode legs bind ``UNNEST(?::VARCHAR[])`` LIST parameters, and a
    list is the one shape the wire cannot carry (bound parameters do not
    cross it; `helpers/core/duckdb_shared.sql_lit` renders what does). The
    same diff ships as chunked literal statements with identical semantics:
    new rows keep the computed_at DEFAULT, changed rows are stamped to
    ``now``, unchanged rows are never written.
    """
    for i in range(0, len(new), _WIRE_CHUNK):
        rows = new[i : i + _WIRE_CHUNK]
        conn.execute(  # noqa: S608  every value is a sql_lit literal
            "INSERT INTO graph_analytics(entity_name, metric, value) VALUES "
            + ", ".join(
                f"({_ds.sql_lit(r[0])}, {_ds.sql_lit(metric)}, {_ds.sql_lit(r[1])})"
                for r in rows
            )
        )
    for i in range(0, len(changed), _WIRE_CHUNK):
        rows = changed[i : i + _WIRE_CHUNK]
        conn.execute(  # noqa: S608  every value is a sql_lit literal
            f"UPDATE graph_analytics SET value = b.u2, computed_at = {_ds.sql_lit(now)} "
            f"FROM (VALUES {_wire_values(rows)}) AS b(u1, u2) "
            f"WHERE graph_analytics.metric = {_ds.sql_lit(metric)} "
            f"AND graph_analytics.entity_name = b.u1"
        )


def write_analytics(
    metric: str,
    values: dict[str, Any],
    conn: Any | None = None,
    *,
    replace_population: bool = False,
) -> int:
    """Persist a metric result to ``graph_analytics`` (UPSERT).

    ``values`` maps entity_name -> value (value is json-serialised). Returns
    the number of rows written.

    ``replace_population`` (graph_analytics_integrity S1/S4): before the
    upserts, inside the same transaction, delete the metric's rows whose
    entity is NOT in the incoming population. Plain UPSERT alone never
    removes rows for entities that dropped out, so graph-valued metrics
    accumulated generations (voterank served a 2.5-month-old seed list).
    Only for metrics whose stored population is exactly the incoming keys.

    Note on the row-by-row loop: on SQLite this is the native shape and was
    audited as the fast path; DuckDB connections take the batched diff-write
    legs instead (see the engine gate below).
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    # Same shape as the column default (DuckDB CURRENT_TIMESTAMP is naive
    # local wall-clock) and as hyper_edges.created_at, so freshness
    # comparisons never mix encodings (2026-12-08 gate arc).
    now = datetime.now().isoformat(sep=" ", timespec="microseconds")
    try:
        # NOTE: no `with conn:` here — the delete+upsert loop spans a
        # caller-provided conn (own_conn=False), and `with conn:` would
        # commit/rollback per block, not close (DuckDB's proxy matches
        # sqlite3 semantics since 2026-11-21). Both backends auto-commit
        # per statement, so the loop needs no explicit transaction wrapper.
        if replace_population and values:
            names = list(values)
            placeholders = ",".join("?" for _ in names)
            conn.execute(
                f"DELETE FROM graph_analytics WHERE metric = ? "  # noqa: S608  placeholders bounded by len(values)
                f"AND entity_name NOT IN ({placeholders})",
                (metric, *names),
            )
        if values:
            if is_duckdb_conn(conn):
                # DuckDB executes per-statement rows at ~ms each (native
                # executemany re-binds per row, 2026-11-25 bench: 22k plain
                # INSERTs = 145 s; the per-row upsert loop measured
                # minutes per metric on the live store — SQLite never paid
                # this, which is why the old loop survived its audit).
                # Batch legs instead: one fetch + Python diff + set-based
                # INSERT/UPDATE. Unchanged rows are not written, matching
                # the legacy upsert's `WHERE value != excluded.value`
                # no-op semantics; new rows keep the computed_at DEFAULT
                # like the legacy INSERT.
                stored = dict(
                    conn.execute(
                        "SELECT entity_name, value FROM graph_analytics WHERE metric = ?",
                        (metric,),
                    ).fetchall()
                )
                payload = {name: json.dumps(value) for name, value in values.items()}
                new = [[n, v] for n, v in payload.items() if n not in stored]
                changed = [[n, v] for n, v in payload.items() if n in stored and stored[n] != v]
                if _ds.on_wire(conn):
                    _wire_diff_legs(conn, metric, now, new, changed)
                else:
                    if new:
                        conn.execute(
                            "INSERT INTO graph_analytics(entity_name, metric, value) "
                            "SELECT u1, ?, u2 FROM ("
                            "SELECT UNNEST(?::VARCHAR[]) AS u1, UNNEST(?::VARCHAR[]) AS u2"
                            ")",
                            (metric, [r[0] for r in new], [r[1] for r in new]),
                        )
                    if changed:
                        conn.execute(
                            "UPDATE graph_analytics SET value = b.u2, computed_at = ? "
                            "FROM ("
                            "SELECT UNNEST(?::VARCHAR[]) AS u1, UNNEST(?::VARCHAR[]) AS u2"
                            ") b "
                            "WHERE graph_analytics.metric = ? "
                            "AND graph_analytics.entity_name = b.u1",
                            (now, [r[0] for r in changed], [r[1] for r in changed], metric),
                        )
            else:
                for entity_name, value in values.items():
                    conn.execute(
                        "INSERT INTO graph_analytics(entity_name, metric, value) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT(metric, entity_name) DO UPDATE SET "
                        "value = excluded.value, "
                        "computed_at = ? "
                        "WHERE value != excluded.value",
                        (entity_name, metric, json.dumps(value), now),
                    )
            # Once per write, not once per row: inside the legacy loop this
            # re-ran the full-partition aggregate 22k times per metric write
            # (and printed the warning 22k times on degenerate data).
            _warn_degenerate_metric(metric, conn)
    finally:
        # Run stamp (hyper freshness): the diff legs leave computed_at
        # alone on unchanged rows, so a recompute that reproduces every
        # value is invisible to anything reading "last run" off the rows.
        # Record the run itself in db_meta (both engines) — computed_at
        # keeps meaning "when this value last changed".
        _stamp_analytics_run(metric, now, conn)
        # Explicit commit: backend-neutral. DuckDB's Connection.__exit__ would
        # CLOSE a caller-provided conn, and sqlite3's implicit transaction
        # would otherwise stay uncommitted for the same conn — commit here
        # covers both (own_conn branch commits then closes).
        if hasattr(conn, "commit"):
            conn.commit()
        if own_conn:
            conn.close()
    return len(values)


def _stamp_analytics_run(metric: str, stamp: str, conn: Any) -> None:
    """Record ``analytics_run:<metric>`` = ``stamp`` in ``db_meta``.

    Best-effort by design: a store without ``db_meta`` (synthetic fixtures,
    pruned clones) simply carries no run stamp — the write must never fail
    on its own bookkeeping. Same stamp shape as ``computed_at``.
    """
    try:
        conn.execute(
            "INSERT OR REPLACE INTO db_meta (key, value) VALUES (?, ?)",
            (f"analytics_run:{metric}", stamp),
        )
    except Exception:  # noqa: S110  stamp is bookkeeping; never break a write
        pass


def write_ppr_results(
    seed: str,
    payload: dict[str, float],
    *,
    alpha: float | None = None,
    conn: Any | None = None,
    replace: bool = True,
) -> int:
    """Persist a PPR top-N payload to ``ppr_results`` (seed-keyed UPSERT).

    Delegates to ``scipy_bridge.write_ppr_results``. Returns
    ``len(payload)``. ``replace=True`` (default here — the canonical
    refresh posture) deletes the seed's stored rows first so entities
    that dropped out of the payload cannot strand stale scores.
    """
    from helpers.graph.scipy_bridge import (
        PPR_ALPHA_DEFAULT,
        write_ppr_results as _write_ppr,
    )

    alpha = PPR_ALPHA_DEFAULT if alpha is None else alpha
    own_conn = conn is None
    if own_conn:
        conn = connect()
    try:
        return _write_ppr(conn, seed, payload, alpha=alpha, replace=replace)
    finally:
        if own_conn:
            conn.close()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
_METRIC_TO_ANALYTICS_NAME = {
    "degree": "degree_centrality",
    "pagerank": "pagerank",
    "pagerank-weighted": "pagerank_weighted",
    "betweenness": "betweenness_centrality",
    "louvain": "louvain_community",
    "wcc": "weakly_connected_component",
    "clustering": "local_clustering_coefficient",
    "closeness": "closeness_centrality",
    "eigenvector": "eigenvector_centrality",
    "harmonic": "harmonic_centrality",
    "katz": "katz_centrality",
    "laplacian": "laplacian_centrality",
    "local-reaching": "local_reaching_centrality",
    "pagerank-personalized": "pagerank_personalized",
}


def _format_value(v: float | str) -> str:
    return f"{v:.6f}" if isinstance(v, float) else str(v)


def _print_result(
    cmd: str,
    result: dict[str, Any],
    top: int | None,
    *,
    modularity: float | None = None,
) -> None:
    """Pretty-print a metric result. Inverts component-id for wcc."""
    if cmd == "wcc":
        buckets: dict[int, int] = {}
        for cid in result.values():
            buckets[cid] = buckets.get(cid, 0) + 1
        print(f"weakly connected components: {len(buckets)}")
        for cid, size in sorted(buckets.items(), key=lambda kv: (-kv[1], kv[0]))[
            : max(top or 10, 10)
        ]:
            print(f"  component {cid}: {size} nodes")
        return
    if cmd == "louvain":
        buckets2: dict[int, int] = {}
        for label in result.values():
            buckets2[label] = buckets2.get(label, 0) + 1
        print(f"communities: {len(buckets2)}")
        if modularity is not None:
            print(f"modularity: {modularity:.6f}")
        for label, size in sorted(buckets2.items(), key=lambda kv: (-kv[1], kv[0]))[
            : max(top or 10, 10)
        ]:
            print(f"  community {label}: {size} nodes")
        return
    ranked = sorted(result.items(), key=lambda kv: (-kv[1], kv[0]))
    limit = top if top is not None else 10
    for name, value in ranked[:limit]:
        print(f"  {name:40} {_format_value(value)}")
    if top is None:
        print(f"({len(result)} total)", file=sys.stderr)


def _wrap_for_analytics(
    cmd: str,
    result: dict[str, Any],
    *,
    modularity: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Wrap a metric result into the JSON shape expected by graph_analytics."""
    if cmd == "louvain":
        if modularity is not None:
            return {
                node: {"community": label, "modularity": modularity}
                for node, label in result.items()
            }
        return {node: {"community": label} for node, label in result.items()}
    if cmd == "wcc":
        return {node: {"componentId": cid} for node, cid in result.items()}
    return {node: {"value": v} for node, v in result.items()}


def _cli(argv: list[str] | None = None) -> int:  # noqa: C901
    p = argparse.ArgumentParser(description="FinData graph-algorithm CLI")
    p.add_argument(
        "cmd",
        nargs="?",
        choices=[
            "degree",
            "pagerank",
            "pagerank-weighted",
            "betweenness",
            "louvain",
            "wcc",
            "clustering",
            "closeness",
            "eigenvector",
            "harmonic",
            "katz",
            "laplacian",
            "local-reaching",
            "link-predict",
            "voterank",
            "pagerank-personalized",
        ],
        help="Algorithm to run. Omit when using --all/--all-ppr-top50.",
    )
    p.add_argument("--top", type=int, default=None, help="Show/print only top-N nodes.")
    p.add_argument(
        "--seed", default=None, help="pagerank-personalized: seed entity name (required)."
    )
    p.add_argument(
        "--alpha",
        type=float,
        default=None,
        help="pagerank-personalized alpha (default 0.85, must be in (0,1)).",
    )
    p.add_argument(
        "--sector",
        action="store_true",
        help="pagerank-personalized: hybrid per-sector scope — solve on the "
        "seed's sector cohort UNION its direct relational neighbours "
        "(proposal §5c; bounds ego-localization by construction).",
    )
    p.add_argument(
        "--method",
        choices=[
            "jaccard",
            "adamic-adar",
            "common-neighbors",
            "pref-attach",
            "resource-alloc",
        ],
        default="jaccard",
        help="Link-prediction similarity measure (link-predict command).",
    )
    p.add_argument(
        "--allow-all-pairs",
        action="store_true",
        help="permit pref-attach (exact top-K heap over the all-pairs space); refused without it.",
    )
    p.add_argument(
        "--edge-types",
        default=None,
        help="Comma-separated edge_type projection for link-predict (default: "
        "co_mentioned_in,jv_with,competes_with,same_group — the "
        "non-membership types).",
    )
    p.add_argument(
        "--edge-label",
        default="BelongsTo",
        help="edge label (default: BelongsTo). Used by pagerank/wcc/clustering.",
    )
    p.add_argument(
        "--as-of",
        default=None,
        help="Temporal validity filter (S3): rank over edges valid at this ISO "
        "date (YYYY-MM-DD). Edges with NULL valid_from count as always-valid; "
        "applies to pagerank / pagerank-weighted.",
    )
    p.add_argument(
        "--weight-transform",
        choices=["identity", "log1p", "minmax", "rank"],
        default="log1p",
        help="Weighted-PageRank weight reshape (default: log1p). identity "
        "reproduces the pre-trial ranking; minmax/rank force equal edge say.",
    )
    p.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="Parallel heavy lanes for --all (default: 1; >=2 runs L1B fold and SciPy pair in worker processes).",
    )
    p.add_argument(
        "--all",
        action="store_true",
        help="Run all metrics (degree, pagerank, pagerank-weighted, betweenness, "
        "louvain, wcc, clustering, closeness, eigenvector, harmonic, katz, "
        "laplacian, local-reaching) plus link-predict and voterank.",
    )
    p.add_argument(
        "--all-ppr-top50",
        action="store_true",
        help="Trial batch (see proposal scipy_personalized_pagerank §3.5): "
        "run PPR for the 50 India-listed large_cap companies and persist "
        "each under pagerank_personalized. Separate from --all (--all "
        "cannot carry a seed). Without --seeds-file the set is the "
        "alpha-PREFIX of the candidate pool (A–D bias — see review "
        "outcome BLOCKER-1); pass a curated list for a real Nifty-50.",
    )
    p.add_argument(
        "--seeds-file",
        metavar="PATH",
        help="Curated seed list for --all-ppr-top50 (one entity name per "
        "line; '#' comments and blank lines ignored). Names not present "
        "in the projection are counted as skipped in the summary — the "
        "final line reports solved/skipped, never solved=listed.",
    )
    write_flags = p.add_mutually_exclusive_group()
    write_flags.add_argument(
        "--apply",
        action="store_true",
        help="Persist results to graph_analytics (UPSERT). Opt-in for EVERY "
        "metric, link-predict and voterank included (D13); the default "
        "is dry-run. `make recompute-graph` = --all --apply.",
    )
    write_flags.add_argument(
        "--no-apply",
        action="store_true",
        help="Explicitly skip writes (the default; kept for explicitness).",
    )
    p.add_argument(
        "--exact-betweenness",
        action="store_true",
        help="Retained for CLI compatibility. Onager computes exact "
        "betweenness efficiently, so this flag is a no-op.",
    )
    p.add_argument(
        "--compute",
        action="store_true",
        help="Bypass the persistent centrality cache (v_centrality_* tables "
        "stamped at rebuild) and compute via Onager — or via the owning "
        "lane per ROUTING for routed metrics — the benchmarks run "
        "this so their budgets keep measuring COMPUTE, not cache I/O.",
    )
    args = p.parse_args(argv)
    if args.jobs < 1:
        p.error("--jobs must be at least 1")

    if not args.cmd and not args.all and not args.all_ppr_top50:
        p.error("either a command, --all or --all-ppr-top50 is required")
    if args.all and args.cmd:
        p.error("--all cannot be combined with an explicit command")
    if args.all_ppr_top50 and args.cmd:
        p.error("--all-ppr-top50 cannot be combined with an explicit command")
    if args.all and args.all_ppr_top50:
        p.error("--all and --all-ppr-top50 are mutually exclusive")

    cmd_to_metric = {
        "degree": "degree_centrality",
        "pagerank": "pagerank",
        "pagerank-weighted": "pagerank_weighted",
        "betweenness": "betweenness_centrality",
        "louvain": "louvain_community",
        "wcc": "weakly_connected_component",
        "clustering": "local_clustering_coefficient",
        "closeness": "closeness_centrality",
        "eigenvector": "eigenvector_centrality",
        "harmonic": "harmonic_centrality",
        "katz": "katz_centrality",
        "laplacian": "laplacian_centrality",
        "local-reaching": "local_reaching_centrality",
        "pagerank-personalized": "pagerank_personalized",
    }
    # --all refreshes everything recompute-graph persists: node-keyed
    # metrics plus the list-valued link-predict and voterank. Writes are
    # uniformly opt-in via --apply (D13); the default is dry-run.
    commands = [*cmd_to_metric.keys(), "link-predict", "voterank"] if args.all else [args.cmd]

    # --all-ppr-top50 trial batch (proposal §3.5 + ppr_results_table §3.2):
    # 50 India-listed large_cap seeds, top-N per seed under ppr_results
    # (seed-keyed; NO graph_analytics — that table's PK (metric, entity)
    # overwrote all 50 seeds onto one slot set, the 865k-attempt /
    # 17,302-row explosion the live trial measured 2026-11-06).
    if args.all_ppr_top50:
        import time as _time

        from helpers.graph.scipy_bridge import (
            PPR_ALPHA_DEFAULT,
            PPR_INCLUDE_EDGE_TYPES,
            PPR_TOP_DEFAULT,
            load_centrality_projection,
            personalized_pagerank_scores,
        )

        t0 = _time.perf_counter()
        A, names = load_centrality_projection(include_edge_types=PPR_INCLUDE_EDGE_TYPES)
        pos = {n: i for i, n in enumerate(names)}
        # 258 India-listed large_cap candidates; cap 50 (alpha order today;
        # a curated top-50 list is the follow-up).
        # PPR projection is include-only relational (PPR_INCLUDE_EDGE_TYPES):
        # home_country routed mass through the country hub, then
        # co_mentioned_in volume let IT majors hoover every seed's mass.
        # Seeds with no relational edges are skipped loudly below.
        con = connect(read_only=True, row_factory=None)
        try:
            seeds = [
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT t.entity_name FROM entity_tags t "
                    "JOIN graph_edges e ON e.source = t.entity_name "
                    "AND e.edge_type = 'home_country' AND e.target = 'india' "
                    "WHERE t.tag = 'market_cap/large_cap' "
                    "ORDER BY t.entity_name LIMIT 50"
                ).fetchall()
            ]
        finally:
            con.close()
        seed_source = "alpha-prefix sample (A–D bias, NOT curated — review BLOCKER-1)"
        if getattr(args, "seeds_file", None):
            seeds_path = Path(args.seeds_file)
            if not seeds_path.is_file():
                print(f"--seeds-file not found: {seeds_path}", file=sys.stderr)
                return 2
            curated = [
                ln.strip()
                for ln in seeds_path.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            if not curated:
                print(f"--seeds-file is empty: {seeds_path}", file=sys.stderr)
                return 2
            seeds = curated
            seed_source = f"curated list ({seeds_path}, {len(seeds)} seeds)"
        alpha = PPR_ALPHA_DEFAULT if args.alpha is None else args.alpha
        top_n = getattr(args, "top", None) or PPR_TOP_DEFAULT
        print(f"seed set: {seed_source}", file=sys.stderr)
        solved = 0
        skipped: list[str] = []
        applied_rows = 0
        for seed in seeds:
            if seed not in pos:
                print(
                    f"warn: seed {seed!r} not in the projection — skipping (trial guard)",
                    file=sys.stderr,
                )
                skipped.append(seed)
                continue
            vec = personalized_pagerank_scores(A, names, seed, alpha=alpha)
            full = {
                names[i]: float(vec[i])
                for i in range(len(names))
                if math.isfinite(vec[i]) and vec[i] > 0
            }
            # Top-N first (proposal §4): 50 × 100 = 5,000 rows; --full
            # would write the full 17,302/seed (865k attempts).
            payload = dict(sorted(full.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n])
            if args.apply:
                applied_rows += write_ppr_results(seed, payload, alpha=alpha)
            solved += 1
            print(f"seed={seed!r} payload={len(payload)} {'applied' if args.apply else 'dry-run'}")
        elapsed = _time.perf_counter() - t0
        # Review BLOCKER-1 accounting: the summary reports solved vs
        # skipped explicitly — `applied=len(seeds)` read as "50" while
        # the edgeless guard silently shrank the real set.
        if args.apply:
            print(
                f"applied {solved} seeds under 'ppr_results' "
                f"({len(seeds) - solved} skipped, {applied_rows} rows)"
            )
        print(
            f"--all-ppr-top50: {solved} solved / {len(skipped)} skipped of "
            f"{len(seeds)} listed, {elapsed:.1f}s" + (f"; skipped={skipped!r}" if skipped else "")
        )
        return 0

    # Open one DuckDB connection for all metrics in this run. Every metric
    # is Onager-backed (post-duckpgq-retirement); connect() loads sqlite/vss
    # and onager.py loads onager per call.
    parallel_artifact_dir = (
        tempfile.TemporaryDirectory(prefix="recompute-graph-")
        if args.all and args.jobs > 1
        else None
    )
    artifact_path = (
        str(Path(parallel_artifact_dir.name) / "link_predict.parquet")
        if parallel_artifact_dir is not None
        else None
    )
    fork_pool = ForkPool(args.jobs) if args.all and args.jobs > 1 else None
    heavy_futures: dict[str, Any] = {}
    # DuckDB allows only ONE instance config per file per process: a held
    # read_only=True handle blocks the writers' read-write funnel conn
    # (ResourceInUseException, first seen at the link-predict persist in
    # the 2026-11-25 TIER2 chain). Under --apply hold the conn READ-WRITE
    # so write_analytics' internal connect() shares the same instance;
    # without --apply no writer fires and the conn stays read-only.
    duck_con = duckdb_connect(read_only=not args.apply)
    try:
        # Phase 3 (graph_db_optimization): one materialisation shared by
        # every metric in this run — with_onager_connection scopes the
        # skip flag to this invocation; nothing outlives the block.
        # --compute additionally bypasses the persistent centrality cache
        # so the whole run exercises the Onager compute path.
        bypass = bypass_centrality_cache() if args.compute else nullcontext()
        with with_onager_connection(duck_con), bypass:
            pending_writes: list[tuple[str, dict[str, Any]]] = []
            scipy_results: dict[str, dict[str, float]] = {}
            link_artifact: dict[str, Any] | None = None
            link_total: int | None = None
            # Hoisted out of the command loop: the edge-type projection is
            # loop-invariant (same args on every iteration).
            edge_types_arg = (
                [t.strip() for t in args.edge_types.split(",") if t.strip()]
                if args.edge_types
                else None
            )
            if fork_pool is not None:
                if "betweenness" in commands and _l1b_routed():
                    heavy_futures["l1b"] = fork_pool.submit(_run_heavy_chunk, ("l1b", None))
                if any(
                    _scipy_routed(cmd_to_metric[cmd]) for cmd in commands if cmd in cmd_to_metric
                ):
                    heavy_futures["scipy"] = fork_pool.submit(_run_heavy_chunk, ("scipy", None))
                if (
                    "link-predict" in commands
                    and artifact_path is not None
                    and not (args.method == "pref-attach" and not args.allow_all_pairs)
                ):
                    edge_types = edge_types_arg
                    heavy_futures["link"] = fork_pool.submit(
                        _run_heavy_chunk,
                        (
                            "link-predict",
                            (
                                args.method,
                                edge_types,
                                args.top if args.method == "pref-attach" else None,
                                args.allow_all_pairs,
                                artifact_path,
                            ),
                        ),
                    )
                if "voterank" in commands:
                    heavy_futures["voterank"] = fork_pool.submit(
                        _run_heavy_chunk, ("voterank", None)
                    )
            for cmd in commands:
                # pagerank_graph_enhancements S1: the persisted `pagerank`
                # metric runs over the ECONOMIC projection (non-membership
                # types); pass --edge-label to override for a legacy view.
                pr_label = (
                    "Economic"
                    if cmd in ("pagerank", "pagerank-weighted") and args.edge_label == "BelongsTo"
                    else args.edge_label
                )
                if cmd == "link-predict":
                    print(f"\nlink-predict (method={args.method}):")
                    if args.method == "pref-attach" and not args.allow_all_pairs:
                        p.error(
                            "pref-attach enumerates the all-pairs space "
                            "(~243M pairs at VIGIL scale); refused — re-run "
                            "with --allow-all-pairs for the exact top-K heap"
                        )
                    edge_types = edge_types_arg
                    try:
                        if link_artifact is None and "link" in heavy_futures:
                            link_artifact = heavy_futures.pop("link").get()
                        if link_artifact is not None:
                            pairs = _read_link_prediction_artifact(
                                link_artifact["path"],
                                None if args.apply else (args.top if args.top is not None else 20),
                            )
                            link_total = int(link_artifact["rows"])
                        else:
                            pairs = link_prediction(
                                duck_con,
                                edge_types=edge_types,
                                method=args.method,
                                top=args.top if args.method == "pref-attach" else None,
                                allow_all_pairs=args.allow_all_pairs,
                            )
                            link_total = len(pairs)
                    except Exception as e:
                        print(
                            f"  FAIL: {type(e).__name__}: {str(e)[:150]}",
                            file=sys.stderr,
                        )
                        continue
                    print("  [via onager]", file=sys.stderr)
                    limit = args.top if args.top is not None else 20
                    shown = pairs[:limit]
                    if not shown:
                        print("  (no candidate pairs with a positive score)")
                    for a, b, s in shown:
                        print(f"  {a:36} {b:36} {s:.6f}")
                    total_pairs = link_total if link_total is not None else len(pairs)
                    if total_pairs > len(shown):
                        print(
                            f"  ... ({total_pairs} candidate pairs total, showing {len(shown)})",
                            file=sys.stderr,
                        )
                    if not args.apply:
                        print(
                            "  [dry-run: nothing written to graph_analytics (pass --apply to persist)]",
                            file=sys.stderr,
                        )
                    else:
                        # Persist through the funnel while fin is detached
                        # (graph_analytics lives in the research store; a
                        # second open under a held fin attach is the
                        # ResourceInUseException this CM defuses).
                        with _detached_fin(duck_con):
                            n_rows = _persist_link_prediction(pairs, args.method, edge_types)
                        print(
                            f"  applied link_prediction: {n_rows} entity rows to graph_analytics",
                            file=sys.stderr,
                        )
                    continue
                if cmd == "voterank":
                    print("\nvoterank (seed set, in seed order):")
                    try:
                        future = heavy_futures.pop("voterank", None)
                        seeds = future.get() if future is not None else voterank_seeds(duck_con)
                    except Exception as e:
                        print(
                            f"  FAIL: {type(e).__name__}: {str(e)[:150]}",
                            file=sys.stderr,
                        )
                        continue
                    if not seeds:
                        print("  (no seeds)")
                    else:
                        for i, name in enumerate(seeds, 1):
                            print(f"  {i:2}. {name}")
                    if not args.apply:
                        print(
                            "  [dry-run: nothing written to graph_analytics (pass --apply to persist)]",
                            file=sys.stderr,
                        )
                    else:
                        with _detached_fin(duck_con):
                            n_rows = _persist_voterank(seeds)
                        print(
                            f"  applied voterank: {n_rows} entity rows to graph_analytics",
                            file=sys.stderr,
                        )
                    continue
                metric = cmd_to_metric[cmd]
                print(f"\n{cmd} (metric={metric}):")
                louvain_modularity: float | None = None
                if cmd == "louvain":
                    louvain_modularity = louvain_communities(duck_con).modularity
                if args.all and metric == _ppr_metric_name():
                    # PPR is seed-required (scipy_personalized_pagerank #484;
                    # the onager variant this lane replaced hardcoded its
                    # restart node, so a seedless --all result would be
                    # quietly wrong, not merely missing). --all cannot serve
                    # it: say so instead of KeyError-FAIL + empty section
                    # (2026-11-08 advisory graph-algos fallout).
                    print(
                        "  SKIP in --all: pagerank-personalized is seed-required — "
                        "use the dedicated `pagerank-personalized --seed <entity>` command",
                        file=sys.stderr,
                    )
                    continue
                try:
                    as_of = args.as_of if cmd in ("pagerank", "pagerank-weighted") else None
                    if args.all and metric == "betweenness_centrality" and "l1b" in heavy_futures:
                        result = heavy_futures.pop("l1b").get()
                        if args.top is not None and args.top > 0:
                            result = dict(
                                sorted(result.items(), key=lambda kv: (-kv[1], kv[0]))[: args.top]
                            )
                    elif args.all and _scipy_routed(metric):
                        if not scipy_results:
                            future = heavy_futures.pop("scipy", None)
                            scipy_results = (
                                future.get() if future is not None else _run_scipy_lane_pair()
                            )
                        result = scipy_results[metric]
                    else:
                        result = compute(
                            metric,
                            con=duck_con,
                            edge_label=pr_label,
                            top_k=args.top,
                            as_of=as_of,
                            weight_transform=args.weight_transform,
                            seed=args.seed if cmd == "pagerank-personalized" else None,
                            alpha=args.alpha if cmd == "pagerank-personalized" else None,
                            sector_scope=(
                                getattr(args, "sector", False)
                                if cmd == "pagerank-personalized"
                                else False
                            ),
                        )
                    via = "  [via onager]"
                    if _scipy_routed(metric):
                        via = "  [via scipy (ROUTING)]"
                    elif metric == "betweenness_centrality" and _l1b_routed():
                        via = "  [via l1b-fold (ROUTING)]"
                    print(via, file=sys.stderr)
                except Exception as e:
                    print(f"  FAIL: {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
                    continue
                _print_result(cmd, result, args.top, modularity=louvain_modularity)

                # Every metric states its write status (D13 made dry-run the
                # default for ALL commands; silent dry-runs read as omissions).
                if not args.apply:
                    print(
                        "  [dry-run: nothing written to graph_analytics (pass --apply to persist)]",
                        file=sys.stderr,
                    )
                    continue
                metric_db = _METRIC_TO_ANALYTICS_NAME.get(cmd)
                if metric_db is None:
                    continue
                payload = _wrap_for_analytics(cmd, result, modularity=louvain_modularity)
                if cmd == "pagerank-personalized":
                    # ppr_results_table: PPR is seed-conditioned and lives
                    # in ppr_results (seed-keyed), never in graph_analytics
                    # (PK (metric,entity) last-seed-wins would silently
                    # overwrite each seed's row). Truncate BEFORE the
                    # write — the full projection is 17K+/seed.
                    from helpers.graph.scipy_bridge import (
                        PPR_ALPHA_DEFAULT,
                        PPR_TOP_DEFAULT,
                    )

                    top_n = args.top if getattr(args, "top", None) else PPR_TOP_DEFAULT
                    alpha_bin = args.alpha if args.alpha is not None else PPR_ALPHA_DEFAULT
                    ranked = sorted(
                        ((k, v) for k, v in result.items() if isinstance(v, (int, float))),
                        key=lambda kv: (-kv[1], kv[0]),
                    )[:top_n]
                    ppr_payload = {k: float(v) for k, v in ranked}
                    seed = args.seed
                    if seed is None:
                        print(
                            "  FAIL: pagerank-personalized requires --seed",
                            file=sys.stderr,
                        )
                        continue
                    with _detached_fin(duck_con):
                        n_written = write_ppr_results(seed, ppr_payload, alpha=alpha_bin)
                    print(
                        f"  applied {n_written} rows to ppr_results (seed={seed!r})",
                        file=sys.stderr,
                    )
                    continue
                pending_writes.append((metric_db, payload))

            if args.apply:
                if not pending_writes:
                    print("nothing to apply", file=sys.stderr)
                else:
                    total = 0
                    for metric_db, payload in pending_writes:
                        # Persist through funnel conns with fin detached:
                        # graph_analytics lives in the RESEARCH store (fin
                        # on this conn — the main catalog is the warm
                        # graph cache), and a second in-process open of
                        # the file under a held fin attach raises
                        # ResourceInUseException (the _mark_warm doctrine
                        # at query.py:1102, defused per-window by
                        # _detached_fin).
                        with _detached_fin(duck_con):
                            # reconcile on write (2026-12-06): every payload
                            # here is the metric's FULL population
                            # (_wrap_for_analytics never truncates), so rows
                            # for nodes that left the projection go in the
                            # same write. UPSERT alone left 9,095 degree
                            # rows outside a 24,511-node universe.
                            total += write_analytics(metric_db, payload, replace_population=True)
                            # graph_analytics_integrity S3: live-vs-stored per
                            # metric, every run — the population drift that sat
                            # unnoticed for weeks (18,704 stored vs 19,053 live)
                            # becomes visible here.
                            stored = _analytics_rowcount(metric_db)
                        live = len(payload)
                        drift = "" if stored == live else f"  DRIFT: {stored - live:+d} vs live"
                        print(
                            f"  {metric_db}: live {live}, stored {stored}{drift}",
                            file=sys.stderr,
                        )
                    print(
                        f"applied {len(pending_writes)} metric(s), {total} rows to graph_analytics",
                        file=sys.stderr,
                    )
    except OnagerUnavailable as exc:
        # The onager extension has no duckdb-2.0 distribution
        # (completed.md #427). Skip the lane loudly instead of dying
        # with a traceback — the advisory legs behind this CLI stay
        # green and the gap stays visible.
        print(
            f"[algorithms] SKIP — {exc}; see completed.md #427",
            file=sys.stderr,
        )
        return 0
    finally:
        duck_con.close()
        if fork_pool is not None:
            fork_pool.terminate()
        if parallel_artifact_dir is not None:
            parallel_artifact_dir.cleanup()

    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
