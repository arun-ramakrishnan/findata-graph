"""Rust-vs-scipy parity for the personalized PageRank kernels.

S2 of test_coverage_gap_sweep_nov24. The L1 fold parity (test_l1_kernel_parity.py)
covers the BFS-based kernels; the PPR kernels are the other Rust surface,
and their agreement with the exact scipy solve is pinned here numerically.

- `personalized_pagerank_batch`: batched one-hot PPR ((k, n) float64,
  rayon across seeds). The bridge's fallback lane solves each seed with
  `spsolve`; the two lanes must agree at 1e-9 relative on the same
  binary CSR — including graphs with dangling nodes, where both lanes
  teleport the dangling mass to the seed.
- `personalized_pagerank_vec`: the SET-teleport kernel (S5,
  2026-11-14). It is exported but currently has no production caller —
  pinned as a surface: one-hot teleport must reduce to
  `personalized_pagerank`, arbitrary teleports must converge to a
  probability vector (sum 1), and the solution must be linear in the
  teleport on dangling-free graphs. Its input validation is pinned too,
  because a raw kernel call bypassing the bridge must still reject
  malformed graphs/teleports loudly.

The kernels are optional (`graph_kernels` extension); every test skips
when it is absent, matching the house fixture pattern.
"""

from __future__ import annotations

import os
import re
import types
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from typing import TYPE_CHECKING

from helpers.graph.scipy_bridge import _ppr_spsolve_lane

if TYPE_CHECKING:
    from scipy.sparse import csr_matrix

try:  # the kernels are optional; tests skip without them
    import graph_kernels
except ImportError:  # pragma: no cover - exercised on a machine without cargo
    graph_kernels = None

_HAVE_PPR_KERNEL = graph_kernels is not None and hasattr(graph_kernels, "personalized_pagerank")
_HAVE_PPR_BATCH = graph_kernels is not None and hasattr(
    graph_kernels, "personalized_pagerank_batch"
)
_HAVE_PPR_VEC = graph_kernels is not None and hasattr(graph_kernels, "personalized_pagerank_vec")
_NEEDS_PPR = pytest.mark.skipif(
    not (_HAVE_PPR_KERNEL and _HAVE_PPR_BATCH),
    reason="graph_kernels ppr lanes absent",
)
_NEEDS_PPR_VEC = pytest.mark.skipif(
    not _HAVE_PPR_VEC, reason="graph_kernels personalized_pagerank_vec absent"
)

PPR_REL_EPS = 1e-9
ALPHAS = (0.5, 0.85, 0.95)

# Every `#[pyfunction]` Rust/graph_kernels registers (pinned against the crate
# source below). A lane missing from the installed .so is a stale build.
EXPORTED_LANES = (
    "all_pairs_bfs_stats",
    "brandes_fold_sources",
    "core_periphery_mle",
    "fa2_repulsion_force",
    "hop_hist_sources",
    "hyper_s_walk_centralities",
    "hyper_stationary_pi",
    "limited_bfs_sources",
    "motif_null_census",
    "personalized_pagerank",
    "personalized_pagerank_batch",
    "personalized_pagerank_vec",
    "window_shingle_affinity",
)


def _missing_lanes(module: object) -> list[str]:
    return [lane for lane in EXPORTED_LANES if module is None or not hasattr(module, lane)]


def test_every_exported_lane_is_present_under_qa():
    """T1 of test_coverage_gap_sweep_nov24: one loud failure for a missing or
    stale `.so`.

    Measured 2026-11-24 with the import blocked on the 7 test files that name
    the extension (197 tests): 24 skip, 2 fail by accident, 170 pass on the
    Python fallback — a qa run stays green while every kernel pin vanishes.
    `GRAPH_KERNELS_STRICT=1` (set by the qa harness, the SCRIPT_KNN_STRICT
    pattern) turns that into this failure, naming the missing lanes.
    """
    missing = _missing_lanes(graph_kernels)
    if not missing:
        return
    detail = f"graph_kernels extension is missing lanes: {', '.join(missing)}"
    if os.environ.get("GRAPH_KERNELS_STRICT") == "1":
        pytest.fail(f"{detail} — qa requires the built extension (make rust-install)")
    pytest.skip(detail)


def test_lane_list_matches_the_crate_and_a_stale_build_is_named():
    """The strict pin is only as good as its lane list: it must equal what the
    crate exports, and a stale .so (importable, one lane short) must be told
    apart from a fresh one."""
    source = (
        Path(__file__).resolve().parents[1] / "Rust" / "graph_kernels" / "src" / "lib.rs"
    ).read_text()
    exported = set(re.findall(r"wrap_pyfunction!\((\w+),", source))
    assert exported == set(EXPORTED_LANES)

    stale = types.SimpleNamespace(**{lane: object() for lane in EXPORTED_LANES[:-1]})
    assert _missing_lanes(stale) == [EXPORTED_LANES[-1]]
    assert _missing_lanes(None) == list(EXPORTED_LANES)
    assert (
        _missing_lanes(types.SimpleNamespace(**{lane: object() for lane in EXPORTED_LANES})) == []
    )


def _symmetric_binary_csr(n: int, edges: list[tuple[int, int]]) -> tuple[np.ndarray, np.ndarray]:
    """Build int32 (indptr, indices) for an undirected binary graph."""
    from scipy.sparse import csr_matrix

    rows: list[int] = []
    cols: list[int] = []
    seen: set[tuple[int, int]] = set()
    for i, j in edges:
        if i == j or i >= n or j >= n:
            continue
        for a, b in ((i, j), (j, i)):
            if (a, b) not in seen:
                seen.add((a, b))
                rows.append(a)
                cols.append(b)
    csr = csr_matrix((np.ones(len(rows), dtype=np.int8), (rows, cols)), shape=(n, n))
    csr.sort_indices()
    indptr = np.ascontiguousarray(csr.indptr, dtype=np.int32)
    indices = np.ascontiguousarray(csr.indices, dtype=np.int32)
    return indptr, indices


def _csr_from_kernel_inputs(indptr: np.ndarray, indices: np.ndarray) -> csr_matrix:
    from scipy.sparse import csr_matrix

    n = len(indptr) - 1
    return csr_matrix(
        (np.ones(len(indices), dtype=np.int8), indices, indptr),
        shape=(n, n),
    )


def _rel(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    assert a.shape == b.shape, f"shape {a.shape} vs {b.shape}"
    denom = np.maximum(np.maximum(np.abs(a), np.abs(b)), 1.0)
    return float(np.max(np.abs(a - b) / denom)) if a.size else 0.0


#: graphs with 4..24 nodes, edge prob 0.2..0.7; deliberately allows
#: isolated (dangling) nodes to exercise the teleport semantics.
_graphs = st.builds(
    lambda n, p: (n, [(i, j) for i in range(n) for j in range(i + 1, n) if np.random.rand() < p]),
    n=st.integers(min_value=4, max_value=24),
    p=st.floats(min_value=0.2, max_value=0.7),
).map(lambda t: (t[0], t[1]))


@_NEEDS_PPR
class TestPprBatchParity:
    @given(_graphs, st.sampled_from(ALPHAS), st.integers(min_value=1, max_value=5))
    @settings(max_examples=30, deadline=None)
    def test_batch_matches_spsolve_per_seed(self, graph, alpha, n_seeds):
        assert graph_kernels is not None
        n, edges = graph
        if n_seeds > n:
            n_seeds = n
        indptr, indices = _symmetric_binary_csr(n, edges)
        seeds = list(range(n_seeds)) if n_seeds else []
        rows = graph_kernels.personalized_pagerank_batch(
            indptr, indices, np.asarray(seeds, dtype=np.int32), alpha, 1e-12, 1000
        )
        assert rows.shape == (len(seeds), n)
        assert np.all(np.isfinite(rows))
        assert np.all(rows >= -1e-12)
        assert np.allclose(rows.sum(axis=1), 1.0, atol=1e-9)
        A = _csr_from_kernel_inputs(indptr, indices)
        for k, seed in enumerate(seeds):
            ref = _ppr_spsolve_lane(A, seed, alpha)
            assert _rel(rows[k], ref) <= PPR_REL_EPS, (
                f"seed {seed} alpha {alpha}: kernel vs spsolve rel {_rel(rows[k], ref):.3e}"
            )

    @given(_graphs, st.sampled_from(ALPHAS), st.integers(min_value=2, max_value=5))
    @settings(max_examples=20, deadline=None)
    def test_batch_rows_are_one_hot_solutions(self, graph, alpha, n_seeds):
        """Batched row k equals the single-seed kernel called for seed k."""
        assert graph_kernels is not None
        n, edges = graph
        if n_seeds > n:
            n_seeds = n
        indptr, indices = _symmetric_binary_csr(n, edges)
        seeds = list(range(n_seeds)) if n_seeds else []
        rows = graph_kernels.personalized_pagerank_batch(
            indptr, indices, np.asarray(seeds, dtype=np.int32), alpha, 1e-12, 1000
        )
        for k, seed in enumerate(seeds):
            single = graph_kernels.personalized_pagerank(indptr, indices, seed, alpha, 1e-12, 1000)
            assert _rel(rows[k], single) <= PPR_REL_EPS


@_NEEDS_PPR_VEC
class TestPprVecParity:
    @given(_graphs, st.sampled_from(ALPHAS), st.integers(min_value=0, max_value=24))
    @settings(max_examples=25, deadline=None)
    def test_one_hot_teleport_reduces_to_personalized_pagerank(self, graph, alpha, seed):
        assert graph_kernels is not None
        n, edges = graph
        if seed >= n:
            seed %= n
        indptr, indices = _symmetric_binary_csr(n, edges)
        v = np.zeros(n, dtype=np.float64)
        v[seed] = 1.0
        x = graph_kernels.personalized_pagerank_vec(indptr, indices, v, alpha, 1e-12, 1000)
        ref = graph_kernels.personalized_pagerank(indptr, indices, seed, alpha, 1e-12, 1000)
        assert _rel(x, ref) <= PPR_REL_EPS

    @given(_graphs, st.sampled_from(ALPHAS))
    @settings(max_examples=15, deadline=None)
    def test_arbitrary_teleport_sums_to_one(self, graph, alpha):
        assert graph_kernels is not None
        n, edges = graph
        indptr, indices = _symmetric_binary_csr(n, edges)
        rng = np.random.default_rng(0)
        v = rng.random(n) + 0.01
        x = graph_kernels.personalized_pagerank_vec(indptr, indices, v, alpha, 1e-12, 1000)
        assert np.all(np.isfinite(x))
        assert np.all(x >= -1e-12)
        assert np.isclose(x.sum(), 1.0, atol=1e-9)

    @given(_graphs, st.sampled_from(ALPHAS))
    @settings(max_examples=15, deadline=None)
    def test_no_dangling_linear_in_teleport(self, graph, alpha):
        """On dangling-free graphs PPR is linear in v: x(v)=sum_i v_i x(e_i)."""
        assert graph_kernels is not None
        n, edges = graph
        # force every node to have degree >= 1
        all_nodes = set(range(n))
        incident: set[int] = set()
        for i, j in edges:
            incident.add(i)
            incident.add(j)
        if len(incident) < n:
            extra = all_nodes - incident
            # connect each missing node to node 0 (unless it is node 0)
            for node in extra:
                peer = 0 if node != 0 else 1
                edges.append((node, peer))
        indptr, indices = _symmetric_binary_csr(n, edges)
        rng = np.random.default_rng(1)
        v = rng.random(n) + 0.01
        v /= v.sum()
        x = graph_kernels.personalized_pagerank_vec(indptr, indices, v, alpha, 1e-12, 1000)
        combo = np.zeros(n, dtype=np.float64)
        for i in range(n):
            e = np.zeros(n, dtype=np.float64)
            e[i] = 1.0
            combo += v[i] * graph_kernels.personalized_pagerank_vec(
                indptr, indices, e, alpha, 1e-12, 1000
            )
        assert _rel(x, combo) <= PPR_REL_EPS


@_NEEDS_PPR_VEC
class TestPprVecGuards:
    """Validation must reject malformed graphs/teleports loudly.

    The bridge validates graph shapes before calling the kernel; these
    call the raw kernel to pin that the Rust-side guards exist for
    callers that do not pass through the bridge.
    """

    @pytest.mark.parametrize(
        ("indptr", "indices", "v", "alpha", "tol", "max_iter", "message"),
        [
            (
                np.array([], dtype=np.int32),
                np.array([], dtype=np.int32),
                np.array([0.0]),
                0.85,
                1e-12,
                1000,
                "indptr must carry at least the [0] terminator",
            ),
            (
                np.array([1, 0], dtype=np.int32),
                np.array([], dtype=np.int32),
                np.array([1.0, 0.0]),
                0.85,
                1e-12,
                1000,
                "indptr must be non-decreasing",
            ),
            (
                np.array([0, 2], dtype=np.int32),
                np.array([0], dtype=np.int32),
                np.array([1.0, 0.0]),
                0.85,
                1e-12,
                1000,
                "indptr[-1] must equal len(indices)",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([2, 0], dtype=np.int32),
                np.array([1.0, 0.0]),
                0.85,
                1e-12,
                1000,
                "indices out of range",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([1.0, 0.0]),
                1.5,
                1e-12,
                1000,
                "alpha must be in (0, 1)",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([1.0, 0.0]),
                0.85,
                0.0,
                1000,
                "tol must be positive",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([1.0, 0.0]),
                0.85,
                1e-12,
                0,
                "max_iter must be >= 1",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([1.0]),
                0.85,
                1e-12,
                1000,
                "teleport length must equal the node count",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([1.0, -0.5]),
                0.85,
                1e-12,
                1000,
                "teleport entries must be finite and non-negative",
            ),
            (
                np.array([0, 1, 2], dtype=np.int32),
                np.array([1, 0], dtype=np.int32),
                np.array([0.0, 0.0]),
                0.85,
                1e-12,
                1000,
                "teleport must have positive mass",
            ),
        ],
    )
    def test_rejects_malformed_inputs(self, indptr, indices, v, alpha, tol, max_iter, message):
        assert graph_kernels is not None
        with pytest.raises(ValueError, match=re.escape(message)):
            graph_kernels.personalized_pagerank_vec(indptr, indices, v, alpha, tol, max_iter)

    def test_rejects_non_finite_teleport(self):
        assert graph_kernels is not None
        indptr, indices = _symmetric_binary_csr(3, [(0, 1)])
        v = np.array([1.0, np.inf, 0.0])
        with pytest.raises(ValueError, match=re.escape("finite and non-negative")):
            graph_kernels.personalized_pagerank_vec(indptr, indices, v, 0.85, 1e-12, 1000)


class TestFa2RepulsionParity:
    """FA2 repulsion kernel parity (wall_time_reclaim S1).

    The kernel is the unit under test, so the numeric oracle compares ONE
    iteration's repulsion force against the numpy chunk loop's arithmetic
    at float32 noise scale. The 600-iteration solve around it is chaotic —
    ulp differences grow into per-node jitter — so end-to-end layout
    parity is asserted on chaos-immune layout summaries (edge-length
    mean/p95, locality ratio) plus byte-identical replay per lane
    (operator ruling 2026-11-29: geometry parity, not bit parity; the
    sidecar's ``engine`` field keeps the two lanes separate).
    """

    @staticmethod
    def _seeded_graph(seed: int = 7, n: int = 220) -> tuple[list[str], list[tuple[str, str, str]]]:
        # Preferential-attachment graph: heterogeneous (hubs), like the live
        # citation graph, so the 600-iteration layout has a stable attractor.
        # A near-symmetric ring would amplify f32 noise across many equally
        # good configurations and make geometry correlation meaningless.
        rng = np.random.default_rng(seed)
        nodes = [f"n{i:03d}" for i in range(n)]
        edges = []
        for i in range(1, 5):
            edges.append((nodes[i - 1], nodes[i], "competes_with"))
        degree = np.ones(n)
        for i in range(5, n):
            targets = set()
            while len(targets) < 2:
                targets.add(int(np.argmin(rng.random(n) / degree)))  # weighted pick
            for t in sorted(targets):
                edges.append((nodes[i], nodes[t], "same_group"))
            degree[i] += 1
            for t in targets:
                degree[t] += 1
        return nodes, edges

    @pytest.mark.skipif(
        graph_kernels is None or not hasattr(graph_kernels, "fa2_repulsion_force"),
        reason="graph_kernels fa2_repulsion_force absent",
    )
    def test_one_iteration_force_matches_numpy_chunk_loop(self):
        assert graph_kernels is not None
        rng = np.random.default_rng(3)
        n, m, chunk = 500, 128, 256
        pos = rng.uniform(-1500.0, 1500.0, size=(n, 2)).astype(np.float32)
        anchor_idx = np.sort(rng.choice(n, size=m, replace=False)).astype(np.int64)
        apos = np.ascontiguousarray(pos[anchor_idx])
        sizes = rng.uniform(2.0, 12.0, size=n).astype(np.float32)
        asizes = np.ascontiguousarray(sizes[anchor_idx])
        kk, eps = 10.0, 1e-4

        F = graph_kernels.fa2_repulsion_force(
            pos, apos, sizes, asizes, anchor_idx, kk, float(eps), chunk
        )

        sqm = (apos * apos).sum(-1)
        row_sq = (pos * pos).sum(-1)[:, None]
        d2 = np.maximum(-2.0 * (pos @ apos.T) + sqm[None, :] + row_sq, eps)
        inv = 1.0 / d2
        factor = (kk * kk) * inv
        s_sum = sizes[:, None] + asizes[None, :]
        omask = d2 < (s_sum * s_sum)
        factor[omask] += (s_sum[omask] - np.sqrt(d2[omask])) * (kk * 8.0) * inv[omask]
        # Self term zeroed AFTER the overlap pass (the fixed order — zeroing
        # first lets omask resurrect the self cell at 1/eps scale).
        cols = np.searchsorted(anchor_idx, np.arange(n))
        ok = anchor_idx[np.clip(cols, 0, m - 1)] == np.arange(n)
        factor[ok.nonzero()[0], cols[ok]] = 0.0
        ref = pos * factor.sum(-1)[:, None] - factor @ apos

        # Rows with a near-coincident anchored pair are ill-conditioned at
        # float32 (d2 hits cancellation noise near the eps clamp); uniform
        # spread makes them rare — exclude them from the oracle. The self
        # column IS a coincidence (d2~0 by cancellation), so exclude it
        # before taking the min, like the kernel and the transcription do.
        d2_true = -2.0 * (pos @ apos.T) + sqm[None, :] + row_sq
        has_self = ok
        d2_true[has_self.nonzero()[0], cols[has_self]] = np.inf
        well = d2_true.min(-1) > 100.0
        assert well.mean() > 0.95, f"test data too dense: {well.mean():.2f} well-conditioned"
        scale = max(1.0, float(np.abs(ref[well]).max()))
        assert np.abs(F[well] - ref[well]).max() <= 1e-3 * scale

    @pytest.mark.skipif(
        graph_kernels is None or not hasattr(graph_kernels, "fa2_repulsion_force"),
        reason="graph_kernels fa2_repulsion_force absent",
    )
    def test_deterministic_replay_and_geometry_parity(self, tmp_path: Path, monkeypatch):
        assert graph_kernels is not None
        import helpers.graph.layout as layout

        nodes, edges = self._seeded_graph()
        monkeypatch.setattr(
            layout, "edge_rows", lambda conn: [(s, t, et, 1.0) for s, t, et in edges]
        )

        monkeypatch.setenv(layout.LAYOUT_RUST, "off")
        numpy_payload = layout.load_or_compute_positions(None, path=tmp_path / "numpy.json")
        assert numpy_payload["engine"] == layout.ENGINE

        monkeypatch.setenv(layout.LAYOUT_RUST, "1")
        engine, kernel = layout._fa2_kernel_lane()
        assert engine == layout.ENGINE_RUST and kernel is not None
        rust1 = layout.load_or_compute_positions(None, path=tmp_path / "rust1.json")
        assert rust1["engine"] == layout.ENGINE_RUST
        rust2 = layout.load_or_compute_positions(None, path=tmp_path / "rust2.json")
        assert rust2["positions"] == rust1["positions"]  # replay is byte-identical

        np1 = np.array([numpy_payload["positions"][nm] for nm in nodes], dtype=np.float64)
        np2 = np.array([rust1["positions"][nm] for nm in nodes], dtype=np.float64)

        # Chaos-bounded oracle: per-node coordinates diverge over 600
        # iterations (pairwise-distance correlation is seed/size dependent:
        # measured 0.81 at n=220, 0.96 at n=1500, 0.9997 on the live graph),
        # so parity is asserted on chaos-immune layout summaries instead.
        # Measured on this fixture: edge_len mean 425.6/437.7, p95
        # 662.4/670.1, locality ratio 0.440/0.438 (numpy/rust).
        idx = {nm: i for i, nm in enumerate(nodes)}
        ei = np.array([[idx[s], idx[t]] for s, t, _ in edges])
        rng = np.random.default_rng(5)
        aa = rng.integers(0, len(nodes), 8000)
        bb = rng.integers(0, len(nodes), 8000)
        keep = aa != bb
        aa, bb = aa[keep], bb[keep]

        def summaries(arr: np.ndarray) -> tuple[float, float, float]:
            el = np.linalg.norm(arr[ei[:, 0]] - arr[ei[:, 1]], axis=1)
            rl = np.linalg.norm(arr[aa] - arr[bb], axis=1)
            return float(el.mean()), float(np.percentile(el, 95)), float(el.mean() / rl.mean())

        s_np, s_rs = summaries(np1), summaries(np2)
        for a, b, label in zip(s_np, s_rs, ("edge mean", "edge p95", "locality ratio")):
            assert b <= 1.15 * a, f"layout summary {label} diverged: numpy {a:.1f} rust {b:.1f}"
        # Both engines must draw connected nodes together (locality sanity).
        assert s_np[2] < 0.75 and s_rs[2] < 0.75, (
            f"layout lost locality: numpy {s_np[2]:.3f} rust {s_rs[2]:.3f}"
        )
