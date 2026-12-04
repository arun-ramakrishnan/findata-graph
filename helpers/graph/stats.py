#!/usr/bin/env python3
"""Print a one-shot summary of the FinData graph state.

This is now a THIN RENDERER over DatabaseIntegrityChecker.check_graph_summary()
(the single source of truth for entity/edge/sector/market-cap distributions).
The query logic lives in the checker so the integrity gate and this printer
can never drift apart.

Three presentation-only extras that don't belong in the integrity gate stay
here, queried directly:
  - ``graph_analytics`` freshness (a cache, not a data-integrity concern)
  - notes-on-disk vs company-entity count (a sanity counter, advisory)
  - whole-graph structural metrics (density/diameter/etc.) via Onager —
    Phase 2 of doc/improvements/archive/graph/graph_algos.txt

Usage:
    python3 helpers/graph/stats.py
    make graph-stats
"""

from __future__ import annotations

try:
    from helpers.core.corpus import Corpus  # S1b shared walk

    _HAS_CORPUS = True
except ImportError:  # pragma: no cover
    import sys

    Corpus = None  # type: ignore[assignment]
    _HAS_CORPUS = False
    # A foreign package named `helpers` (the PyPI namesake of the repo
    # package) can satisfy this import in script mode and cache a `helpers`
    # lacking .core in sys.modules — evict it so the post-bootstrap imports
    # re-resolve to the repo package.
    sys.modules.pop("helpers", None)

import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.misc.database_integrity_check import DatabaseIntegrityChecker  # noqa: E402

#: S3 hard cap (hgx_first_scaling): above this many edge-touched nodes the
#: longest-chains diagnostic switches from exact all-pairs to a stride
#: sample of roots. Raised 3000 → 6000 by longest_chains_cap_policy
#: (2026-10-19) with the sampled cost MEASURED at the live 20,044-node
#: universe: 36.1 s wall / 2.9 GB process peak — off-gate, sub-dominant
#: per the S3 doctrine. Single source of truth: graph_scale_watch imports
#: this constant so the tripwire and the diagnostic cannot drift.
CHAIN_CAP = 6000

#: Longest-chains DISPLAY sample (rust_bfs_kernels_stats_trails S2b).
#: When the graph_kernels kernel supplies exact stats over all roots,
#: predecessor rows exist only to render distant-pair examples: below
#: this size the full matrix is cheap and keeps the historic exact-mode
#: selection; above it a stride display sample keeps render memory flat
#: (512 x 19k float64+int32 ~= 118 MB vs 1.75 GB at 6,000 roots).
CHAIN_DISPLAY_ROOTS = 512


def _hr(label: str, char: str = "=") -> str:
    return f"\n{char * 60}\n{label}\n{char * 60}"


def _bar(n: int, total: int, width: int = 30) -> str:
    if total == 0:
        return "[" + " " * width + "] 0"
    filled = int(round(width * n / total))
    return "[" + "#" * filled + "." * (width - filled) + f"] {n}"


# --------------------------------------------------------------------------- #
# Longest chains (capture quality across domains) — hypergraph_incidence_hyx
# follow-up, 2026-09-13. Longest SHORTEST paths (all-pairs BFS, unweighted,
# undirected projection): the diameter is set by periphery-to-periphery
# pairs, and WHICH edge families carry those chains shows how well the
# capture domains bridge each other (a chain that rides only 1-2 families
# = weakly-bridged domains). scipy is a direct import -> declared dep.
# --------------------------------------------------------------------------- #
#: Membership/provenance star families excluded from the ACTIVITY view —
#: taxonomy/country/theme hubs collapse distances without carrying
#: economic signal (same exclusion family as analytics._MEMBERSHIP_TYPES).
#: part_of/has_company stay listed although the dyads are retired
#: (2026-10-19): the projection still emits both labels into e_dir/e_all_und,
#: so their exclusion here is what keeps sector hops out of chain rankings.
_CHAINS_EXCLUDE = (
    "part_of",
    "has_company",
    "belongs_to",
    "cited_in",
    "home_country",
    "listed_in",
    "exposed_to",
)
#: Index membership is forbidden in BOTH views (2026-09-20, operator
#: sign-off): listed_on_index stars are not relationships — they collapsed
#: the whole graph into one 2,508-node component and the "longest chains"
#: devolved into index-roster hops (NIFTY SME EMERGE -> constituent), while
#: the edge-touched universe the distance matrix spans grew 1,722 -> 2,508
#: (quadratic render cost, 21s -> 61s). Same doctrine as
#: EDGE_TYPES_EXCLUDED_FROM_CENTRALITY (graph_centrality_index_noise,
#: completed.md #254) and the louvain amendment.
_CHAIN_FORBIDDEN = frozenset(_CHAINS_EXCLUDE) | {"listed_on_index"}

# `numpy` / `scipy` stay lazily imported inside the helpers that use them —
# they are only needed once a render is actually requested. They appear at
# module scope only inside string annotations, so guard them under
# TYPE_CHECKING to let static tools resolve the names without forcing a
# runtime import (same lazy-import discipline as maintenance/snapshot_db.py).
if TYPE_CHECKING:
    import numpy as np
    from scipy.sparse import csr_matrix


def _chain_dist_stats(dist: np.ndarray) -> tuple[int, float, int, int]:
    """(diameter, median, ordered ties at diameter, finite count).

    Chunked row scan — ordered-pair integer histogram; no triu
    materialization. EXACT mode replicates the old triu_indices pass
    byte-for-byte: diagonal zeros and double-counted ordered pairs drop
    out, and the caller halves ties for canonical (a<b) counting.
    SAMPLED mode deliberately EXCLUDES self-distance zeros too (L7,
    range review 2026-10-11, operator ruling): each sampled root
    contributes a root-to-self 0 cell, and the legacy materialized pass
    counted those n_roots non-pairs — totals differ from the legacy
    sampled render by exactly n_roots, deliberately, so "pairs" means
    distinct-node pairs in both modes. Pinned by
    tests/test_graph_stats.py::test_chain_dist_stats_*.
    """
    import numpy as np

    hist = None
    for lo in range(0, dist.shape[0], 512):
        sub = dist[lo : lo + 512]
        vals = sub[np.isfinite(sub) & (sub > 0)]
        if not vals.size:
            continue
        ints = vals.astype(np.int64)
        chunk_hist = np.bincount(ints)
        if hist is None:
            hist = chunk_hist
        elif chunk_hist.size > hist.size:
            hist = np.concatenate([hist, np.zeros(chunk_hist.size - hist.size, dtype=hist.dtype)])
            hist += chunk_hist
        else:
            hist[: chunk_hist.size] += chunk_hist
    if hist is None:
        return 0, 0.0, 0, 0
    nz = np.nonzero(hist)[0]
    diameter = int(nz.max())
    total = int(hist[nz].sum())
    k1 = (total - 1) // 2
    k2 = total // 2
    cum = np.cumsum(hist)

    def _order_stat(k: int) -> int:
        return int(np.searchsorted(cum, k + 1, side="left"))

    median = (_order_stat(k1) + _order_stat(k2)) / 2.0
    return diameter, median, int(hist[diameter]), total


def kernel_csr_arrays(mat):
    """(indptr, indices) int32 arrays for the graph_kernels extension.

    S7: the two kernel call sites used to repeat tocsr/sort/ascontiguousarray
    inline. Measured 2026-11-14 at 22.3k nodes / 179k nnz: the whole
    conversion is 0.000 ms (scipy CSR constructors already yield int32
    contiguous indptr/indices, so ascontiguousarray is the identity) vs
    ~170 ms kernel — the filed "~10 MB per call" only materializes for an
    int64 upstream matrix. This helper makes the pass-through explicit and
    does the one real cast when needed, so the kernel boundary stays
    zero-copy in the common case. Pinned by test_kernel_csr_arrays_zero_copy.
    """
    import numpy as np

    m = mat.tocsr()
    m.sort_indices()
    return (
        np.ascontiguousarray(m.indptr, dtype=np.int32),
        np.ascontiguousarray(m.indices, dtype=np.int32),
    )


def _graph_kernels_stats(csr_graph):
    """Exact all-pairs BFS stats via the Rust graph_kernels kernel.

    Returns (diameter, median, ordered ties, total ordered pairs) over
    ALL roots: one frontier-BFS sweep per node folded into a single
    distance histogram (live 19k-node projections: ~1.2 s and 74.7 KB
    per-thread scratch, vs ~24 s + a 1.75 GB dist/pred materialisation
    for the 6,000-root scipy sample). Ties are ORDERED pair counts;
    callers halve for the canonical (a<b) figure. Returns None when
    the extension module is not installed so callers fall back to the
    scipy/iFUB lanes; parity is pinned by
    test_ifub_diameter_parity_random_components,
    test_ifub_diameter_kernel_lane_matches_ifub_lane, and the
    longest_chains kernel-lane tests.
    """
    try:
        import graph_kernels
    except ImportError:
        return None

    indptr, indices = kernel_csr_arrays(csr_graph)
    diam, median, ties, total, _hist = graph_kernels.all_pairs_bfs_stats(indptr, indices)
    return int(diam), float(median), int(ties), int(total)


def _ifub_diameter_kernel(csr_graph) -> int | None:
    """Exact diameter via the Rust graph_kernels all-pairs kernel.

    Thin wrapper over _graph_kernels_stats (the S2a entry point):
    returns the exact max finite pairwise distance — semantics matching
    _ifub_diameter — or None when the extension module is not installed
    so the caller falls back to the pure-Python iFUB lane.
    """
    stats = _graph_kernels_stats(csr_graph)
    return None if stats is None else stats[0]


def _ifub_diameter(csr_graph) -> int | None:  # noqa: C901
    """Exact diameter over an undirected unit-weight CSR graph via iFUB.

    Runs iFUB (Crescenzi-Grossi-Habib-Lanzi-Tomescu) per connected
    component: a handful of BFS sweeps (two per eccentricity probe)
    instead of the all-pairs matrix the exact chains path used.
    Returns the max finite diameter — the metric _chain_dist_stats
    reports — or None for an empty graph.

    Correctness proof sketch. For a component, one BFS from a start
    vertex s reaches a farthest vertex u; a second BFS from u gives
    distances d_u and eccentricity e_u = ecc(u). Triangle inequality
    bounds any other vertex eccentricity: ecc(w) <= d_u[w] + e_u.
    We keep the running lower bound lb = max seen ecc. A candidate w
    with d_u[w] + e_u <= lb cannot exceed lb, so it is safely pruned.
    When the descending-sorted candidate list is exhausted, every
    vertex eccentricity <= lb and lb is attained → lb == diameter.
    """
    import numpy as np
    from scipy.sparse.csgraph import connected_components

    n = csr_graph.shape[0]
    if n == 0:
        return None
    if n == 1:
        return 0

    kernel_diam = _ifub_diameter_kernel(csr_graph)
    if kernel_diam is not None:
        return kernel_diam
    n_comp, comp = connected_components(csr_graph, directed=False)

    def _component_diameter(nodes: np.ndarray) -> int:
        sub = csr_graph[nodes][:, nodes].tocsr()
        sub.sort_indices()
        m = len(nodes)
        if m <= 1:
            return 0
        # Precomputed CSR arrays + a vectorized frontier BFS: the previous
        # per-BFS scipy dijkstra call re-validated and re-converted the
        # matrix every time (~1.2 ms fixed cost) and the distance post-
        # processing ran 4 full O(m) passes (isfinite / max / where /
        # argmax). Live render 2026-11-08: 38k BFS sweeps = 128 s, ~46 s
        # of it scipy call overhead, ~67 s the numpy passes. A connected
        # component has ALL distances finite, so the mask work was dead
        # weight too. Parity is pinned by
        # test_ifub_diameter_parity_random_components.
        indptr = sub.indptr.astype(np.int64)
        indices = sub.indices.astype(np.int64)

        def bfs(src_idx: int):
            dist = np.full(m, -1, dtype=np.int64)
            dist[src_idx] = 0
            frontier = np.array([src_idx], dtype=np.int64)
            d = 0
            while frontier.size:
                d += 1
                starts = indptr[frontier]
                counts = indptr[frontier + 1] - starts
                total = int(counts.sum())
                if not total:
                    break
                # gather adj[sub] for the whole frontier in one shot
                offs = np.arange(total, dtype=np.int64) - np.repeat(
                    np.cumsum(counts) - counts, counts
                )
                nbrs = indices[np.repeat(starts, counts) + offs]
                fresh = nbrs[dist[nbrs] < 0]
                if not fresh.size:
                    break
                # duplicate writes are harmless — same d — so no dedupe:
                # np.unique here was 100 s of the render (2026-11-08)
                dist[fresh] = d
                frontier = np.flatnonzero(dist == d)

            ecc = int(dist.max())
            far = int(dist.argmax())
            return dist, ecc, far

        # double sweep: s -> u -> dist_u/e_u, then candidates descending
        _, _, u = bfs(0)
        d_u, e_u, _ = bfs(u)
        lb = e_u
        order = np.argsort(-d_u)  # descending d_u => descending upper bound
        for w in order:
            if d_u[w] + e_u <= lb:
                break  # monotone: no later candidate can beat lb
            if int(w) == u:
                continue
            _, ecc_w, _ = bfs(int(w))
            if ecc_w > lb:
                lb = ecc_w
        return int(lb)

    best = 0
    for c in range(n_comp):
        nodes = np.flatnonzero(comp == c)
        best = max(best, _component_diameter(nodes))
    return best


def _chain_edge_matrix(
    conn,
    idx: dict[str, int],
    n: int,
    forbidden: frozenset[str],
    pair_types: dict[tuple[int, int], set[str]],
) -> csr_matrix:
    """Symmetric adjacency over the edge-touched universe, minus
    ``forbidden`` families; records each pair's family set into
    ``pair_types`` in place (caller reads it after the loop)."""
    import numpy as np
    from scipy.sparse import csr_matrix

    rows_, cols_ = [], []
    for s, tgt, et in conn.execute("SELECT source, target, edge_type FROM graph_edges"):
        if et in forbidden:
            continue
        i, j = idx.get(s), idx.get(tgt)
        if i is None or j is None or i == j:
            continue
        rows_ += [i, j]
        cols_ += [j, i]
        key = (i, j) if i < j else (j, i)
        pair_types.setdefault(key, set()).add(et)
    return csr_matrix((np.ones(len(rows_), dtype=np.int8), (rows_, cols_)), shape=(n, n))


def _chain_pair_tiers(dist, diameter: int, roots):
    """Yield (node_a, node_b, d, row_a) candidate pairs tier by tier.

    Candidates come tier by tier: unweighted BFS gives integer
    distances, so walk d = diameter … 1 and lift each tier's pairs
    with one numpy scan. The old approach materialised ALL n²
    ordered pairs in Python (np.argsort over the full rank matrix +
    a tuple comprehension) — 6.3M tuples for n=2,508, ~97% of a 61s
    render, quadratic in the edge-touched universe (2026-09-20).
    np.nonzero is row-major, matching the old argsort's flat-index
    order within a tier; both orientations of a pair always get the
    same verdict in the selection below (key + endpoint checks are
    symmetric) so exact mode scans the canonical a<b triangle only.
    Yields (node_a, node_b, d, row_a) — node ids for names/sets,
    row_a (the sampled-root row, == node_a when exact) indexes
    dist/pred, which are row-space under the cap.
    """
    import numpy as np

    for d in range(diameter, 0, -1):
        mask = np.isfinite(dist) & (dist == d)
        if roots is None:
            mask = np.triu(mask, 1)
        if not mask.any():
            continue
        for a, b in np.argwhere(mask):
            yield (int(a) if roots is None else int(roots[a]), int(b), d, int(a))


def _select_chain_pairs(dist, diameter: int, roots, top_k: int) -> list[tuple[int, int, int, int]]:
    """Pick the top-K distinct distant pairs, node-disjoint first.

    Distinct-candidate selection: greedy by distance, accepting a pair
    only while BOTH endpoints are unused (node-disjoint), so the top-K
    are K different chains rather than one hub endpoint repeated K
    times (the naive top-5 at the diameter was Food_Processing -> five
    different holders — one chain shape, five times). If the graph
    cannot supply K disjoint pairs, a relaxed second pass fills the
    remainder allowing reuse, never repeating an accepted pair.
    """
    pairs: list[tuple[int, int, int, int]] = []
    seen: set[tuple[int, int]] = set()
    used: set[int] = set()
    for relax in (False, True):
        for a, b, d, _row in _chain_pair_tiers(dist, diameter, roots):
            if len(pairs) == top_k:
                break
            key = (a, b) if a < b else (b, a)
            if key in seen:
                continue
            if not relax and (a in used or b in used):
                continue
            seen.add(key)
            used.update((a, b))
            pairs.append((a, b, d, _row))
        if len(pairs) == top_k:
            break
    return pairs


def _chain_path(pred, row: int, a: int, b: int) -> list[int]:
    """Walk predecessors from ``b`` back to ``a`` (inclusive), hop order."""
    path, cur = [b], b
    while cur != a and pred[row, cur] >= 0:
        cur = int(pred[row, cur])
        path.append(cur)
    return path


def longest_chains(  # noqa: C901  # one flat report over two edge views; splitting scatters the exact-vs-sampled cap contract
    conn, top_k: int = 5, *, max_exact: int = CHAIN_CAP, exact: bool = False
) -> list[str]:
    """Render the longest-chains section lines (pure function of ``conn``).

    Two views: ALL edges (index membership excluded — see
    _CHAIN_FORBIDDEN), and ACTIVITY edges only (membership stars excluded).
    For each: component count, diameter, median distance, the top-K most
    distant pairs, and the #1 chain hop-by-hop with the edge family
    carrying each hop, plus the family tally across all top-K chains (the
    capture-quality signal).

    S3 hard cap (hgx_first_scaling): diameter/distant-pairs are inherently
    pairwise questions, so this diagnostic may NEVER again dominate a
    gate leg — above ``max_exact`` edge-touched nodes the all-pairs
    matrix is replaced by distances from a deterministic stride sample
    of roots (O(sample*n) memory, not O(n^2)); sampled lines are labeled
    and distances read as lower bounds. Below the cap: exact, unchanged.
    Component counts stay exact either way (O(n+m)).

    Cap history: accepted 2026-09-16 while the diagnostic still ran exact
    ("universe 1,722 < 3,000"). The exact→sampled crossover went live
    UNRECORDED as the universe grew — caught 2026-10-18 at n=20,044
    (SAMPLED 3000/20044). longest_chains_cap_policy then raised the cap
    3000 → 6000 with the sampled cost measured: 36.1 s wall / 2.9 GB
    process peak at 6,000 roots on the live graph (2026-10-19; the
    analytic arrays alone are ~1.4 GB at that sample). graph_scale_watch
    now carries the cap-crossing tripwire so no future crossover is
    silent. Wall-3 S1/S2 (2026-11-02): below the cap nothing changes;
    above it the DIAMETER is now computed exactly via iFUB
    (_ifub_diameter, per-component double sweep) and annotated in the
    SAMPLED line — only distant-pair selection stays sampled (lower
    bounds), so the headline metric is never again a guess.

    S2b (rust_bfs_kernels_stats_trails, 2026-11-09): with the
    graph_kernels extension installed, stats for BOTH views come
    exact over ALL roots from the Rust all-pairs kernel and the cap
    stops binding — the SAMPLED compromise, its 1.75 GB dist/pred
    materialisation, and the separate iFUB diameter call exist only
    on the scipy fallback lane. Pair display keeps predecessor rows:
    the full matrix below CHAIN_DISPLAY_ROOTS (historic selection
    preserved byte-identically), a stride display sample above it —
    per-row distances stay exact, the row set is presentational.
    Ties become canonical (a<b) in this lane, matching the historic
    exact branch.

    ``exact=True`` (scipy_exact_universe S2, opt-in — never the gate
    path) lifts the sample to ALL roots: distances become exact, the
    SAMPLED note disappears. Cost at the 21,461-root live set: ~80 s
    dijkstra + ~6 GB peak per projection (full dist float64 +
    predecessors int32, in-process — the 14 GB box holds it; measured
    2026-09-26). The old ``triu_indices`` finite-stats pass (3.7 GB of
    index arrays at 21k, an OOM-shaped leftover from the 1.7k era) is
    replaced by a chunked integer histogram — identical median/diameter/
    ties, O(chunk*n) memory. With the kernel lane live the flag is a
    no-op — stats are already exact over all roots (fallback lanes
    unchanged).
    """
    import numpy as np
    from scipy.sparse.csgraph import connected_components, shortest_path

    # Node universe = entities touched by at least one graph_edge.
    # Isolated entities (e.g. D19 exchange stubs: pathless, ticker-only,
    # zero edges) add n^2 distance-matrix cells while contributing
    # nothing to chains, diameter, or distant pairs — 5,026 of 6,748
    # entities (74%) on 2026-09-16, a 16x cell blowup over the 1,722
    # edge-touched universe this restores.
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM entities WHERE name IN "
            "(SELECT source FROM graph_edges WHERE edge_type != 'listed_on_index' "
            "UNION SELECT target FROM graph_edges WHERE edge_type != 'listed_on_index') "
            "ORDER BY rowid"
        )
    ]
    idx = {n: i for i, n in enumerate(names)}
    n = len(names)
    if not n:
        return ["  ALL edges: no edges", "  ACTIVITY edges: no edges"]

    pair_types: dict[tuple[int, int], set[str]] = {}

    capped = (n > max_exact) and not exact
    roots = np.unique(np.linspace(0, n - 1, max_exact).astype(int)) if capped else None
    n_roots = 0 if roots is None else int(len(roots))
    lines: list[str] = []
    for label, mat in (
        (
            "ALL edges (excl. index membership)",
            _chain_edge_matrix(conn, idx, n, frozenset({"listed_on_index"}), pair_types),
        ),
        (
            "ACTIVITY edges",
            _chain_edge_matrix(conn, idx, n, _CHAIN_FORBIDDEN, pair_types),
        ),
    ):
        n_comp, comp = connected_components(mat, directed=False)
        kernel_stats = _graph_kernels_stats(mat)
        if kernel_stats is not None:
            # S2b: exact stats over ALL roots from the Rust kernel —
            # no n^2 matrices, no sampled lower bounds, cap-proof.
            # Predecessor rows only feed pair display: the full matrix
            # below CHAIN_DISPLAY_ROOTS keeps the historic exact-mode
            # selection byte-identical; a stride display sample above
            # it keeps render memory flat.
            diameter, median, ties, _total = kernel_stats
            ties //= 2  # symmetric square → canonical (a<b) pair count
            if n > CHAIN_DISPLAY_ROOTS:
                roots = np.unique(np.linspace(0, n - 1, CHAIN_DISPLAY_ROOTS).astype(int))
                dist, pred = shortest_path(
                    mat,
                    method="D",
                    unweighted=True,
                    return_predecessors=True,
                    indices=roots,
                )
            else:
                roots = None
                dist, pred = shortest_path(
                    mat, method="D", unweighted=True, return_predecessors=True
                )
        elif capped:
            dist, pred = shortest_path(
                mat,
                method="D",
                unweighted=True,
                return_predecessors=True,
                indices=roots,
            )
            diameter, median, ties, _total = _chain_dist_stats(dist)
            diam_exact = _ifub_diameter(mat)  # Wall-3 S1/S2: exact despite cap
        else:
            dist, pred = shortest_path(mat, method="D", unweighted=True, return_predecessors=True)
            diameter, median, ties, _total = _chain_dist_stats(dist)
            ties //= 2  # symmetric square → canonical (a<b) pair count
        if _total == 0:
            lines.append(f"  {label}: no edges")
            continue
        pairs = _select_chain_pairs(dist, diameter, roots, top_k)
        if kernel_stats is not None:
            cap_note = (
                f" | EXACT all {n} roots via graph_kernels; "
                f"pairs from {len(roots)}-root display sample"
                if roots is not None
                else ""
            )
        elif capped:
            cap_note = (
                f" | SAMPLED {n_roots}/{n} roots (cap {max_exact}): "
                f"d >= {diameter}, pair distances are lower bounds; "
                f"EXACT diameter {diam_exact} via iFUB"
            )
        else:
            cap_note = ""
        lines.append(
            f"  {label}: {n_comp} components | diameter {diameter} "
            f"({ties} pairs at d={diameter}) | median dist {median:.0f}"
            f"{cap_note}"
        )
        family_tally: dict[str, int] = {}
        for cand_i, (a, b, d, row) in enumerate(pairs, 1):
            lines.append(
                f"    {cand_i}. d={d}  {names[a]}  <->  {names[b]}  "
                f"[comp {int((comp == comp[a]).sum())} nodes]"
            )
            # reconstruct this chain and tally the families carrying its hops
            path = _chain_path(pred, row, a, b)
            for u, v in zip(path, path[1:]):
                key = (u, v) if u < v else (v, u)
                for fam in pair_types.get(key, {"?"}):
                    family_tally[fam] = family_tally.get(fam, 0) + 1
        if pairs:
            a, b, _d, row = pairs[0]
            path = _chain_path(pred, row, a, b)
            hops = []
            for u, v in zip(path, path[1:]):
                key = (u, v) if u < v else (v, u)
                fams = "/".join(sorted(pair_types.get(key, {"?"})))
                hops.append(f"{names[u]} -[{fams}]-> {names[v]}")
            lines.append(f"    #1 chain ({len(path) - 1} hops): " + "; ".join(hops))
        tally = ", ".join(
            f"{k} x{v}" for k, v in sorted(family_tally.items(), key=lambda kv: (-kv[1], kv[0]))
        )
        lines.append(f"    chain composition across top-{len(pairs)}: {tally}")
    return lines


def igraph_second_opinion_lines(top_k: int = 8) -> list[str]:
    """igraph second-opinion instruments (algorithms_adoption_sweep S5,
    report-only) — the three cheap structure lenses the Onager lanes
    don't carry, over the SAME graph_edges projection the bridge uses:

    - articulation points: exact cut vertices (near-free; complements
      the sampled betweenness lane for chokepoint QA),
    - coreness: the full k-core profile (generalizes the 2-core peel
      the L1b fold lane builds on),
    - degree assortativity: one-number mixing trend, tracked across
      editions.
    """
    from helpers.graph.igraph_bridge import _require_igraph, build_graph, load_projection

    ig = _require_igraph()
    g, _name_to_id = build_graph(load_projection())
    lines: list[str] = [f"  (projection: {g.vcount()} vertices / {g.ecount()} edges)"]

    aps = sorted({g.vs[i]["name"] for i in g.articulation_points()})
    if aps:
        shown = ", ".join(aps[:top_k]) + (
            f" … +{len(aps) - top_k} more" if len(aps) > top_k else ""
        )
        lines.append(f"  articulation points: {len(aps)} — {shown}")
    else:
        lines.append("  articulation points: 0 (2-connected)")

    core = g.coreness()
    if core:
        max_k = max(core)
        dist: dict[int, int] = {}
        for c in core:
            dist[c] = dist.get(c, 0) + 1
        profile = " ".join(f"k{kk}:{dist[kk]}" for kk in sorted(dist))
        lines.append(f"  coreness: max_k={max_k} ({profile})")

    assort = ig.Graph.assortativity_degree(g)
    lines.append(f"  degree assortativity: {assort:+.4f}")
    return lines


def hyper_structure_lines(conn, top_k: int = 5) -> list[str]:
    """Render the hypergraph structure section (pure function of ``conn``).

    D4's first SQL-over-incidence consumer (hgx_first_scaling S2a):
    block/hyperedge structure straight from the star store — cost scales
    with |incidences| (~6k rows), never with node pairs. The capture-
    quality signal moves here from the dyadic top-K chain tally: the
    family mix across the largest hyperedges shows WHICH capture lanes
    dominate, without materialising any pairwise distance.
    """
    have = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        " AND name IN ('hyper_edges','hyper_incidences')"
    ).fetchone()[0]
    if have != 2:
        return ["  (incidence store absent)"]

    n_he, n_inc = conn.execute(
        "SELECT (SELECT COUNT(*) FROM hyper_edges),       (SELECT COUNT(*) FROM hyper_incidences)"
    ).fetchone()
    fams = conn.execute(
        "SELECT edge_type, COUNT(*) FROM hyper_edges GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()
    roles = conn.execute(
        "SELECT role, COUNT(*) FROM hyper_incidences WHERE role IS NOT NULL"
        " GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()
    dated = conn.execute(
        "SELECT COUNT(*) FROM hyper_incidences WHERE valid_from IS NOT NULL"
    ).fetchone()[0]
    top = conn.execute(
        """
        SELECT he.edge_type, he.label, COUNT(*) AS members
        FROM hyper_edges he JOIN hyper_incidences hi ON hi.edge_id = he.id
        GROUP BY 1, 2 ORDER BY members DESC, 1, 2 LIMIT ?
        """,
        (top_k,),
    ).fetchall()
    blocks = conn.execute(
        "SELECT COUNT(DISTINCT value), MAX(n) FROM"
        " (SELECT value, COUNT(*) AS n FROM graph_analytics"
        "  WHERE metric = 'hypermmsbm_community' GROUP BY value)"
    ).fetchone()

    lines = [
        f"  hyperedges {n_he}  |  incidences {n_inc}  |  dated valid_from {dated}",
        "  families: " + ", ".join(f"{f} {n}" for f, n in fams),
    ]
    if roles:
        lines.append("  roles: " + ", ".join(f"{r} {n}" for r, n in roles))
    lines.append("  top by membership: " + ", ".join(f"{et}/{lab} ({m})" for et, lab, m in top))
    tally = {}
    for et, n in fams:
        for tet, _lab, _m in top:
            if tet == et:
                tally[et] = tally.get(et, 0) + 1
    lines.append(
        "  capture-quality family tally (top-"
        + str(top_k)
        + "): "
        + (
            ", ".join(f"{k} {v}" for k, v in sorted(tally.items(), key=lambda x: (-x[1], x[0])))
            or "—"
        )
    )
    if blocks and blocks[0]:
        lines.append(
            f"  hy-MMSBM blocks {blocks[0]} (largest {blocks[1]} members) — graph_analytics"
        )
    return lines


def hyper_coreness_lines(conn, top_k: int = 5) -> list[str]:  # noqa: C901  # multi-source report-line assembly
    """Hypergraph (k,k)-core over the incidence store.

    The hypergraph core is the joint peel on the bipartite incidence
    graph: a node stays while it is incident to >= k live hyperedges,
    and a hyperedge stays while it has >= k live members. Both sides share
    ONE level k, so the result is the (k,k)-core hierarchy: a node's
    coreness k means it survives in a region where every node there has
    >= k hyperedges AND every hyperedge there has >= k members. This is
    the standard hypergraph k-core and reduces to the dyadic k-core on
    2-uniform edges (then a hyperedge of 2 members counts as one neighbour
    per endpoint, exactly a graph edge).

    Computed with a two-sided bucket sweep (min of the two live degrees),
    ~O(|incidences| log). Pure function of ``conn``; returns [] when the
    incidence store is absent.
    """
    have = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        " AND name IN ('hyper_edges','hyper_incidences')"
    ).fetchone()[0]
    if have != 2:
        return []

    import heapq

    try:
        inc_rows = conn.execute("SELECT edge_id, entity_name FROM hyper_incidences").fetchall()
    except Exception:  # noqa: BLE001  # bare name unresolved -> the fin schema
        inc_rows = conn.execute("SELECT edge_id, entity_name FROM fin.hyper_incidences").fetchall()
    by_edge: dict = {}
    node_edges: dict = {}
    for e, n in inc_rows:
        by_edge.setdefault(e, set()).add(n)
        node_edges.setdefault(n, set()).add(e)
    if not by_edge:
        return ["  hyper-coreness: (empty incidence store)"]

    size = {e: len(ns) for e, ns in by_edge.items()}
    ndeg = {n: len(es) for n, es in node_edges.items()}
    alive_e = set(size)
    alive_n = set(ndeg)
    heap = [(size[e], 0, e) for e in alive_e] + [(ndeg[n], 1, n) for n in alive_n]
    heapq.heapify(heap)
    core_n: dict = {}
    core_e: dict = {}
    k = 0
    while heap:
        d, kind, x = heapq.heappop(heap)
        if kind == 0:
            if x not in alive_e or d != size[x]:
                continue
            alive_e.discard(x)
            k = max(k, d)
            core_e[x] = k
            for n in by_edge[x]:
                if n in alive_n:
                    ndeg[n] -= 1
                    heapq.heappush(heap, (ndeg[n], 1, n))
        else:
            if x not in alive_n or d != ndeg[x]:
                continue
            alive_n.discard(x)
            k = max(k, d)
            core_n[x] = k
            for e in node_edges[x]:
                if e in alive_e:
                    size[e] -= 1
                    heapq.heappush(heap, (size[e], 0, e))

    dist: dict = {}
    for c in core_n.values():
        dist[c] = dist.get(c, 0) + 1
    profile = " ".join(f"k{kk}:{dist[kk]}" for kk in sorted(dist) if kk > 1)
    top = sorted(core_n.items(), key=lambda x: (-x[1], x[0]))[:top_k]
    return [
        f"  hyper-coreness (k,k-core): max_k={k} over {len(core_n)} nodes"
        f" / {len(core_e)} hyperedges",
        f"    distribution (k>1): {profile or '—'}",
        "    top: " + ", ".join(f"{n} ({c})" for n, c in top),
    ]


def _print_mst_backbone() -> None:
    """MST/MSF backbone (mst_backbone_wiring S1): whole-graph minimum
    spanning forest over the lane's projection. Advisory — never fails
    graph-stats."""
    print(_hr("MST/MSF backbone (S1 SciPy lane)", "-"))
    try:
        import time

        from helpers.graph.l1_mst import mst_forest

        t0 = time.perf_counter()
        res = mst_forest()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        # Timer rule (proposal §3 S1): the WHOLE mst_forest() call is what a
        # canonical report carries — res["elapsed_s"] covers only the scipy
        # minimum_spanning_tree leg (~5 ms), not projection + CSR build.
        print(
            f"  nodes {res['n_nodes']} | components {res['n_components']} | "
            f"forest_edges {res['n_forest_edges']} (= V − C) | "
            f"total_weight {res['total_weight']:.3f}"
        )
        print(
            f"  whole-call {elapsed_ms:.0f} ms (incl. projection + CSR; "
            f"scipy leg alone {res['elapsed_s'] * 1000:.1f} ms)"
        )
        top5 = sorted(res["edges"], key=lambda e: -e[2])[:5]
        if top5:
            print("  top edges by weight:")
            for a, b, w in top5:
                print(f"    {a} — {b}: {w:.3f}")
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")


def _print_supplier_matching() -> None:
    """Supplier→consumer max bipartite matching
    (maximum_bipartite_matching_wiring S1). Advisory — never fails
    graph-stats."""
    print(_hr("Supplier→Consumer max bipartite matching (S2 SciPy lane)", "-"))
    try:
        import time

        from helpers.graph.scipy_matching import load_supplier_incidence, s2_matching

        t0 = time.perf_counter()
        res = s2_matching(load_supplier_incidence())
        elapsed_ms = (time.perf_counter() - t0) * 1000
        print(
            f"  suppliers {res['n_suppliers']} | consumers {res['n_consumers']} | "
            f"matching_size {res['matching_size']} | coverage {res['coverage_pct']:.2f}%"
        )
        print(
            f"  unmatched consumers {len(res['unmatched_consumers'])} | "
            f"zero-degree {len(res['zero_degree_consumers'])} | "
            f"elapsed {elapsed_ms:.0f} ms (incl. load)"
        )
        if res["coverage_pct"] < 15.0:
            print("  (sparse — typical for supplier_to topology)")
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")


def _print_price_coverage() -> None:
    """Weekly-price join census (price_lane_alpha_research S2). Advisory —
    clean-skips when the parquet has not been built."""
    print(_hr("Price coverage (weekly, S1 lane)", "-"))
    try:
        from helpers.research.price_join import entity_week_census

        c = entity_week_census()
        print(
            f"  price-joinable {c['joinable']}/{c['tickered_entities']} tickered "
            f"entities ({c['exchange_split'].get('NSE', 0)} NSE / "
            f"{c['exchange_split'].get('BSE', 0)} BSE) | "
            f"full-5y {c['full_depth_5y']} | rows {c['rows']} "
            f"({c['span'][0]}..{c['span'][1]})"
        )
        print(
            f"  yahoo-absent {c['yahoo_absent']} (survivorship caveat — delisted/"
            "renamed absent from every join)"
        )
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")


def _print_structure_metrics() -> None:
    """Print Onager whole-graph metrics and exact stamped structure scalars."""
    print(_hr("Structure (Onager, full edge set)", "-"))
    try:
        from helpers.graph.algorithms import graph_metrics

        metrics = graph_metrics()
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")
    else:
        if not metrics:
            print("  (no edges)")
        else:

            def _fmt(v: float | int | None) -> str:
                if v is None:
                    return "—"
                if isinstance(v, float):
                    return f"{v:.4f}"
                return str(v)

            print(
                f"  density {_fmt(metrics['density'])}"
                f"   triangles {_fmt(metrics['triangles'])}"
                f"   transitivity {_fmt(metrics['transitivity'])}"
            )
            print(
                f"  avg clustering {_fmt(metrics['avg_clustering'])}"
                f"   assortativity {_fmt(metrics['assortativity'])}"
            )
            if metrics["diameter"] is None:
                print(
                    "  diameter/radius/avg path length: — (graph is "
                    "disconnected under this projection)"
                )
            else:
                print(
                    f"  diameter {metrics['diameter']}"
                    f"   radius {metrics['radius']}"
                    f"   avg path length {_fmt(metrics['avg_path_length'])}"
                )
        try:
            import duckdb as _dq

            from helpers.core.duckdb_shared import memory_cap_config
            from helpers.misc.duckdb_lock import connect_with_lock_retry

            # S2 (duckdb_transient_lock_retry): a stamp holding the file
            # RW is transient from a reader's viewpoint — retry, don't
            # fail the stats report.
            _gcon = connect_with_lock_retry(
                lambda: _dq.connect(
                    str(_PROJECT_ROOT / "memory" / "graph.duckdb"),
                    read_only=True,
                    **memory_cap_config(),
                )
            )
            try:
                rows = _gcon.execute("SELECT metric, value FROM v_graph_structure").fetchall()
            finally:
                _gcon.close()
            if rows:
                st = {m: v for m, v in rows}
                print(
                    f"  exact (stamped): diameter {int(st['diameter'])}"
                    f"   radius {int(st['radius'])}"
                    f"   avg path length {st['avg_path_length']:.4f}"
                    f"   components {int(st['components'])}"
                    f"   largest {int(st['largest_component'])}"
                )
            else:
                print("  exact (stamped): absent — run make stamp-centrality")
        except Exception as e:  # noqa: BLE001  # advisory; never fail stats
            print(f"  exact (stamped): unavailable ({type(e).__name__})")


def _staleness_julianday(value: object) -> float | None:
    """Best-effort julianday for the two stamp TEXT shapes (space-separated
    `utc_now()` convention and ISO-T legacy rows) — engine-neutral:
    SQLite's `julianday()` does not exist under DuckDB. Returns None for
    NULL / empty / unparseable values (mirrors julianday's NULL pass)."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    s = text.replace("T", " ")
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt.timestamp() / 86400.0 + 2440587.5


def _staleness_verdict(conn) -> list[str]:
    """The fresh/stale verdict lines for graph_analytics vs entities.

    `last_updated` carries two TEXT shapes in one column — the
    space-separated `utc_now()` convention and ISO-T legacy rows
    (db.py "Bundle T1") — while `computed_at` is space-separated. A raw
    string compare therefore decides at index 10 ('T' > ' ') whenever
    the date prefixes tie, reporting a same-day FRESH snapshot as
    STALE. `julianday()` parses both shapes (and skips NULL/empty as
    NULL), so the decision is by time; the raw strings stay in the
    banner for humans.
    """
    entity_last = conn.execute("SELECT MAX(last_updated) FROM entities").fetchone()[0]
    analytics_last = conn.execute("SELECT MAX(computed_at) FROM graph_analytics").fetchone()[0]
    entity_jd = _staleness_julianday(entity_last)
    analytics_jd = _staleness_julianday(analytics_last)
    if entity_jd is None or analytics_jd is None:
        # widened guard: no parseable stamp on one side is unknown, not fresh
        return [
            f"\n  ⚠ INDETERMINATE: entities.last_updated={entity_last!r} "
            f"analytics.computed_at={analytics_last!r}",
            "    No parseable timestamp on one side — run `make recompute-graph`.",
        ]
    if entity_jd > analytics_jd:
        return [
            f"\n  ⚠ STALE: entities.last_updated={entity_last} "
            f"> analytics.computed_at={analytics_last}",
            "    Run `make recompute-graph` to refresh.",
        ]
    return ["\n  ✓ fresh (analytics computed at/after most recent entity update)"]


def _print_data_hygiene(n_companies: int) -> None:
    """Print data hygiene checks: orphan companies, self-loops, orphan edges,
    analytics freshness, and notes-on-disk count."""
    print(_hr("Data hygiene", "-"))
    # read_only pin (DuckDB cutover): a RW open collides with ANY concurrent
    # holder — under xdist live runs it dies on the IOException below
    # (2026-11-23 live-invariants); print_stats is a pure reader.
    conn = connect(read_only=True)
    try:
        # part_of/has_company retirement (2026-10-19): sector membership is
        # canonical in the incidence store — a company is orphaned when it
        # has no sector hyperedge membership.
        n_orphan_companies = conn.execute(
            """
            SELECT COUNT(*) FROM entities e
            WHERE e.entity_type='company'
              AND NOT EXISTS (
                SELECT 1 FROM hyper_incidences hi
                JOIN hyper_edges he ON he.id = hi.edge_id
                WHERE he.edge_type='sector' AND hi.entity_name = e.name
              )
            """
        ).fetchone()[0]
        n_no_ticker = conn.execute(
            "SELECT COUNT(*) FROM entities "
            "WHERE entity_type='company' AND (ticker IS NULL OR ticker='null')"
        ).fetchone()[0]
        n_self_loops = conn.execute(
            "SELECT COUNT(*) FROM graph_edges WHERE source = target"
        ).fetchone()[0]
        n_orphan_edges = conn.execute(
            """
            SELECT COUNT(*) FROM graph_edges ge
            WHERE ge.source NOT IN (SELECT name FROM entities)
               OR ge.target NOT IN (SELECT name FROM entities)
            """
        ).fetchone()[0]
        print(f"  Companies with no sector edge:    {n_orphan_companies}")
        print(f"  Companies with no ticker:         {n_no_ticker}")
        print(f"  Self-loops in graph_edges:        {n_self_loops} (should be 0)")
        print(f"  Orphan edges (FK violation):      {n_orphan_edges} (should be 0)")

        print(_hr("graph_analytics", "-"))
        ga_metrics = conn.execute(
            "SELECT metric, COUNT(*) AS n, MAX(computed_at) AS last_at "
            "FROM graph_analytics GROUP BY metric ORDER BY metric"
        ).fetchall()
        if not ga_metrics:
            print("  (empty — run `make recompute-graph`)")
        else:
            for metric, n, last_at in ga_metrics:
                print(f"  {metric:25} {n:5} rows  last: {last_at}")
            for line in _staleness_verdict(conn):
                print(line)

        notes_dir = _PROJECT_ROOT / "findata" / "Companies"
        if notes_dir.is_dir():
            n_notes = sum(1 for _ in notes_dir.rglob("*.md"))
            print(_hr("Markdown notes on disk", "-"))
            print(f"  {n_notes} notes under findata/Companies/")
            if n_notes != n_companies:
                print(f"  ⚠ mismatch: {n_companies} company entities vs {n_notes} notes")
            else:
                print(f"  ✓ {n_companies} company entities match")
    finally:
        conn.close()


def _print_distributions(gs: dict) -> None:
    """Print sector size and market cap distributions."""
    print(_hr("Sectors by member count", "-"))
    ss = gs["sector_size_summary"]
    largest = gs["largest_sectors"]
    smallest = gs["smallest_sectors"]
    if ss["sector_count"]:
        print(
            f"  {ss['sector_count']} sectors  "
            f"(min={ss['min']}, median={ss['median']}, "
            f"max={ss['max']}, mean={ss['mean']})"
        )
        print("\n  Top 10 largest:")
        for s in largest:
            print(f"    {s['n']:4}  {s['sector']}")
        print("\n  Bottom 5 smallest:")
        for s in smallest:
            print(f"    {s['n']:4}  {s['sector']}")

    print(_hr("Market cap distribution", "-"))
    for m in gs["market_cap_distribution"]:
        print(f"  {m['tier']:15} {m['n']}")

    _print_edge_weight_shape()


def _print_edge_weight_shape() -> None:
    """Robust per-family weight shape (advisory).

    Edge weight is 1.0 for most families but carries real magnitudes for a
    few (invested_in stakes up to 100, cited_in quote counts, competes_with
    similarity). A min/mean/max summary is exactly what one outlier
    distorts, so report median, MAD, skewness and kurtosis per family.
    Values live in this DuckDB build's aggregate set but were unused in the
    repo before this section.
    """
    print(_hr("Edge weight shape by family (robust aggregates)", "-"))
    try:
        from helpers.graph.query import connect

        _con = connect(read_only=True)
        try:
            _sql = """
                SELECT edge_type, COUNT(*) AS n,
                       median(weight) AS med, mad(weight) AS mad,
                       skewness(weight) AS skew, kurtosis(weight) AS kurt,
                       MIN(weight) AS lo, MAX(weight) AS hi
                FROM {tbl}
                GROUP BY 1 HAVING COUNT(DISTINCT weight) > 1
                ORDER BY 2 DESC
            """
            try:
                _rows = _con.execute(_sql.format(tbl="graph_edges")).fetchall()
            except Exception:  # noqa: BLE001  # bare name unresolved -> fin schema
                _rows = _con.execute(_sql.format(tbl="fin.graph_edges")).fetchall()
        finally:
            _con.close()
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")
        return
    if not _rows:
        print("  (all families uniform weight)")
        return
    for et, n, med, mad, skew, kurt, lo, hi in _rows:
        print(
            f"  {et:16} n={n:6}  median={med:.3g}  MAD={mad:.3g}  "
            f"skew={skew:+.2f}  kurt={kurt:.1f}  range=[{lo:g}, {hi:g}]"
        )


def _print_country_census() -> None:
    """Print country listing census from DuckDB (best-effort)."""
    print(_hr("Countries by listing count", "-"))
    try:
        from helpers.graph.query import DUCKDB_PATH, connect_read_only

        _dcon = connect_read_only(DUCKDB_PATH)
        try:
            _rows = _dcon.execute(
                """
                SELECT c."name", COUNT(*)
                FROM e_home_country e
                JOIN v_country c ON c.id = e.country_id
                GROUP BY 1 ORDER BY 2 DESC
                """
            ).fetchall()
            _row = _dcon.execute(
                """
                SELECT COUNT(*)
                FROM e_home_country e
                JOIN v_company v ON v.id = e.company_id
                WHERE v.market_cap IS NULL
                """
            ).fetchone()
            _unbucketed = _row[0] if _row else 0
        finally:
            _dcon.close()
        _total = sum(n for _, n in _rows)
        for _name, _n in _rows:
            print(f"  {_name:20} {_n:5}  {_bar(_n, _total)}")
        if _unbucketed:
            print(f"  listed without a cap bucket: {_unbucketed}")
    except Exception as e:  # noqa: BLE001  # census is best-effort by design
        print(f"  (graph cache unavailable: {e})")


def _print_retired_edge_types(max_n: int) -> None:
    """Retired edge types stay in the report as their canonical projections.

    part_of/has_company retirement (2026-10-19): membership is canonical in
    the incidence store, so it leaves the dyad breakdown but must not leave
    the report — shown as its own line, projected as the pair a reader knows.
    co_mentioned_in retirement (polyadic S5 2026-11-07): same treatment for
    the edition projections — pairs derived from co_mention_editions'
    canonical edition family, counted the same way the integrity checker
    counts them (_expected_comention_count).
    """
    _mconn = connect(read_only=True)
    try:
        n_membership = _mconn.execute(
            "SELECT COUNT(*) FROM hyper_incidences hi "
            "JOIN hyper_edges he ON he.id = hi.edge_id WHERE he.edge_type='sector'"
        ).fetchone()[0]
        n_comention = _mconn.execute(
            """
            SELECT COUNT(*) FROM (
              SELECT DISTINCT hi1.entity_name AS a, hi2.entity_name AS b
              FROM hyper_edges he
              JOIN hyper_incidences hi1 ON hi1.edge_id = he.id
              JOIN hyper_incidences hi2 ON hi2.edge_id = he.id
                   AND hi2.entity_name > hi1.entity_name
              JOIN entities ea ON ea.name = hi1.entity_name
                   AND ea.entity_type = 'company'
              JOIN entities eb ON eb.name = hi2.entity_name
                   AND eb.entity_type = 'company'
              WHERE he.edge_type = 'edition'
            )
            """
        ).fetchone()[0]
    except Exception:  # noqa: BLE001  # advisory; pre-retirement DBs
        n_membership = 0
        n_comention = 0
    finally:
        _mconn.close()
    if n_membership:
        print(
            f"  {'sector membership':20} {_bar(n_membership, max_n)}"
            "  (hyper_incidences; part_of/has_company are derived, not stored)"
        )
    if n_comention:
        print(
            f"  {'co_mentioned_in':20} {_bar(n_comention, max_n)}"
            "  (edition projections; co-mention pairs are derived, not stored)"
        )


def print_stats(exact_chains: bool = False) -> int:
    # --- Distributions: sourced from the checker (single source of truth) ---
    checker = DatabaseIntegrityChecker()
    try:
        gs = checker.check_graph_summary()
    finally:
        checker.close()

    ec = gs["entity_counts"]
    xec = gs["edge_counts"]
    n_entities = sum(ec.values())
    n_companies = ec.get("company", 0)
    n_sectors = ec.get("sector", 0)
    n_edges = sum(xec.values())

    print(_hr("FinData Graph — Stats"))
    print(f"\nEntities: {n_entities}  (companies: {n_companies}, sectors: {n_sectors})")
    print(f"Edges:    {n_edges}  across graph_edges")

    print("\nEdge-type breakdown:")
    max_n = max(xec.values(), default=1)
    for etype, n in xec.items():
        print(f"  {etype:20} {_bar(n, max_n)}")
    _print_retired_edge_types(max_n)

    _print_structure_metrics()

    # --- SciPy csgraph lanes (mst_backbone_wiring S1 +
    # maximum_bipartite_matching_wiring S1; advisory, never fail stats) ---
    _print_mst_backbone()
    _print_supplier_matching()
    _print_price_coverage()

    # --- Longest chains (capture quality across domains) ---
    print(_hr("Longest chains — capture quality across domains", "-"))
    _conn = connect(read_only=True)  # print_stats readers: see hygiene pin above
    try:
        for _line in longest_chains(_conn, exact=exact_chains):
            print(_line)
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")
    finally:
        _conn.close()

    # --- Hypergraph structure (D4 first SQL-over-incidence consumer) ---
    print(_hr("Hypergraph structure (incidence SQL)", "-"))
    _hconn = connect(read_only=True)  # print_stats readers: see hygiene pin above
    try:
        for _line in hyper_structure_lines(_hconn):
            print(_line)
        for _line in hyper_coreness_lines(_hconn):
            print(_line)
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")
    finally:
        _hconn.close()

    # --- igraph second opinions (S5: exact cut vertices / k-cores / mixing) ---
    print(_hr("igraph second opinions (report-only)", "-"))
    try:
        for _line in igraph_second_opinion_lines():
            print(_line)
    except Exception as e:  # noqa: BLE001  # advisory section; never fail stats
        print(f"  (unavailable: {type(e).__name__}: {str(e)[:120]})")

    _print_distributions(gs)
    _print_country_census()
    _print_data_hygiene(n_companies)

    print()  # trailing newline
    return 0


if __name__ == "__main__":
    import argparse

    _ap = argparse.ArgumentParser(description="FinData graph stats render")
    _ap.add_argument(
        "--exact-chains",
        action="store_true",
        help="longest chains over ALL roots, exact distances (scipy_exact_universe "
        "S2). With graph_kernels installed this is already the default and the "
        "flag is a no-op (~14 s / ~0.5 GB at 22k roots); the scipy fallback is "
        "~80 s / ~6 GB. Never the gate path.",
    )
    _args = _ap.parse_args()
    sys.exit(print_stats(exact_chains=_args.exact_chains))
