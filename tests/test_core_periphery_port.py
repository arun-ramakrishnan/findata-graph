"""Repo-native core-periphery MLE port (hyper_core_periphery_port S1/S4).

Pins ``helpers.graph.core_periphery_mle``: the transition profile, input
guards, determinism, duplicate handling, a planted core, and parity with
the upstream ``hypergraphx`` fit — exact on tie-free hypergraphs, at rank
level on tie-heavy ones (upstream decides an exact tie on float noise,
the port accepts it — see the module docstring).
"""

from __future__ import annotations

import math
import random
import warnings

import numpy as np
import pytest
from scipy.stats import spearmanr

from helpers.graph.core_periphery_mle import core_periphery_mle, transition_values

_CHAIN = {
    "sector:Banking": ["Alpha", "Beta"],
    "theme:Digital": ["Beta", "Gamma"],
    "industry:Banks": ["Gamma", "Delta"],
}


def _upstream():
    """Upstream fit, or skip: the parity pins are meaningless without it."""
    hgx = pytest.importorskip("hypergraphx", reason="hypergraphx is a pyproject dep")
    with warnings.catch_warnings():
        # hypergraphx emits SyntaxWarnings under py3.14 (same suppress as the lanes)
        warnings.simplefilter("ignore", SyntaxWarning)
        from hypergraphx.communities.core_periphery.model import core_periphery

    return hgx.Hypergraph, core_periphery


def _transition_scalar(i: int, n_nodes: int, a: float, b: float) -> float:
    """Upstream ``transition_function``, transcribed."""
    if i <= math.floor(b * n_nodes):
        return (i * (1 - a)) / (2 * math.floor(b * n_nodes))
    return (i - math.floor(b * n_nodes)) * (1 - a) / (2 * (n_nodes - math.floor(b * n_nodes))) + (
        1 + a
    ) / 2


def _switch_masses(incidence: dict[str, list[str]]) -> dict[str, float]:
    """``S_v = Σ_{e ∋ v} 1 / |e|`` — the quantity a switch delta is proportional to."""
    mass: dict[str, float] = {}
    for members in incidence.values():
        for m in members:
            mass[m] = mass.get(m, 0.0) + 1.0 / len(members)
    return mass


def _tie_free_hypergraph(rng: random.Random, n_nodes: int = 9, n_edges: int = 6) -> dict:
    """Random hypergraph whose nodes all carry distinct switch masses.

    An exact tie (two nodes with the same ``S``) is the one input class
    where the port may diverge from upstream, so exact parity needs a
    graph that never proposes one. Sums of 1/2, 1/3 and 1/4 collide often
    — bounded deterministic search with the precondition asserted.
    """
    names = [f"n{k}" for k in range(n_nodes)]
    for _ in range(4000):
        inc = {f"e{k}": rng.sample(names, rng.randint(2, 4)) for k in range(n_edges)}
        mass = _switch_masses(inc)
        if len(mass) == n_nodes and len({round(v, 12) for v in mass.values()}) == n_nodes:
            return inc
    raise AssertionError("no tie-free hypergraph in 4000 draws")


def _max_abs_diff(a: dict[str, float], b: dict[str, float]) -> float:
    assert set(a) == set(b)
    return max(abs(a[n] - b[n]) for n in a)


class TestTransitionProfile:
    def test_matches_upstream_scalar_exactly(self):
        rng = np.random.default_rng(0)
        n_zero_breakpoint = 0
        for n_nodes in (1, 2, 3, 7, 12, 40):
            for _ in range(50):
                a, b = rng.uniform(0, 1, 2)
                n_zero_breakpoint += math.floor(b * n_nodes) == 0
                got = transition_values(n_nodes, a, b)
                ref = np.array(
                    [_transition_scalar(i, n_nodes, a, b) for i in range(1, n_nodes + 1)]
                )
                np.testing.assert_array_equal(got, ref)
        # the floor(b·N) == 0 branch (no rank takes the first piece) was exercised
        assert n_zero_breakpoint > 0

    def test_monotone_in_rank_and_within_unit_interval(self):
        values = transition_values(50, 0.3, 0.4)
        assert values.shape == (50,)
        assert bool(np.all(np.diff(values) > 0))
        assert 0.0 < values[0] < values[-1] <= 1.0

    def test_needs_at_least_one_node(self):
        with pytest.raises(ValueError, match="at least one node"):
            transition_values(0, 0.5, 0.5)


class TestInputContract:
    def test_guards(self):
        with pytest.raises(ValueError, match="at least one hyperedge"):
            core_periphery_mle({})
        with pytest.raises(ValueError, match="at least two nodes"):
            core_periphery_mle({"e": ["A"]})
        with pytest.raises(ValueError, match="n_iter must be >= 1"):
            core_periphery_mle(dict(_CHAIN), n_iter=0)

    def test_scores_normalised_to_unit_max(self):
        got = core_periphery_mle(_CHAIN, n_iter=10)
        assert set(got) == {"Alpha", "Beta", "Gamma", "Delta"}
        assert max(got.values()) == pytest.approx(1.0)
        assert all(0.0 <= v <= 1.0 for v in got.values())

    def test_deterministic_for_a_fixed_seed(self):
        first = core_periphery_mle(_CHAIN, seed=7, n_iter=25)
        assert first == core_periphery_mle(_CHAIN, seed=7, n_iter=25)
        assert first != core_periphery_mle(_CHAIN, seed=8, n_iter=25)

    def test_duplicate_member_sets_collapse(self):
        base = {"e0": ["A", "B", "C"], "e1": ["C", "D"], "e2": ["D", "E", "A"]}
        dup = dict(base, e3=["C", "B", "A"])  # same member set as e0
        assert core_periphery_mle(base, n_iter=20) == core_periphery_mle(dup, n_iter=20)

    def test_member_order_within_an_edge_is_irrelevant(self):
        base = {"e0": ["A", "B", "C"], "e1": ["C", "D"], "e2": ["D", "E", "A"]}
        reordered = {"e0": ["C", "B", "A"], "e1": ["D", "C"], "e2": ["A", "E", "D"]}
        assert core_periphery_mle(base, n_iter=20) == core_periphery_mle(reordered, n_iter=20)


class TestPlantedCore:
    def test_core_ranks_above_periphery(self):
        # 3 core nodes sit in every hyperedge; each periphery node in one.
        core = [f"Core{k}" for k in range(3)]
        inc = {f"e{k}": core + [f"P{k}"] for k in range(30)}
        got = core_periphery_mle(inc, n_iter=50, seed=42)
        assert min(got[c] for c in core) > max(got[f"P{k}"] for k in range(30))


class TestUpstreamParity:
    @pytest.mark.parametrize("greedy", [False, True])
    @pytest.mark.parametrize("seed", [0, 1, 42])
    def test_exact_on_a_tie_free_hypergraph(self, seed, greedy):
        # No exact tie is ever proposed -> every accept/reject decision is
        # upstream's, so the fits agree to float accumulation noise.
        Hypergraph, upstream = _upstream()
        inc = _tie_free_hypergraph(random.Random(11))
        hg = Hypergraph(edge_list=[tuple(m) for m in inc.values()])
        got = core_periphery_mle(inc, seed=seed, n_iter=40, greedy_start=greedy)
        ref = upstream(hg, greedy_start=greedy, N_ITER=40, seed=seed)
        assert _max_abs_diff(got, ref) < 1e-9
        # teeth: the pin is seed-sensitive, not a constant both fits return
        other = upstream(hg, greedy_start=greedy, N_ITER=40, seed=seed + 1000)
        assert _max_abs_diff(got, other) > 1e-9

    def test_rank_level_on_a_tie_heavy_hypergraph(self):
        # 60 nodes / 40 edges of size 2..5: ~half the nodes share a switch
        # mass, exact ties are proposed constantly and the two fits drift
        # apart per seed — inside the model's own seed-to-seed band
        # (measured: 0.996 against upstream at the same seed, 0.994 between
        # two upstream seeds).
        Hypergraph, upstream = _upstream()
        rng = random.Random(7)
        names = [f"N{x}" for x in range(60)]
        inc = {f"e{k}": rng.sample(names, rng.randint(2, 5)) for k in range(40)}
        assert len({round(v, 12) for v in _switch_masses(inc).values()}) < len(names)
        hg = Hypergraph(edge_list=[tuple(m) for m in inc.values()])
        got = core_periphery_mle(inc, n_iter=50, seed=42)
        ref = upstream(hg, N_ITER=50, seed=42)
        nodes = sorted(ref)
        rho = spearmanr([got[n] for n in nodes], [ref[n] for n in nodes]).statistic
        assert rho > 0.9


def test_lane_payload_is_the_api_scalar_shape():
    """The lane wraps the fit as {"value", "seed", "n_iter"} — the shape the
    /api/graph/metrics scalar branch reads."""
    from helpers.graph import hyper_core_periphery as hcp

    got = hcp.fit_core_periphery(_CHAIN, seed=3, n_iter=15)
    assert set(got) == {"Alpha", "Beta", "Gamma", "Delta"}
    assert got["Alpha"] == {
        "value": round(core_periphery_mle(_CHAIN, seed=3, n_iter=15)["Alpha"], 8),
        "seed": 3,
        "n_iter": 15,
    }


class TestRustKernelParity:
    """S1 (python_rust_duckdb_expansion): graph_kernels.core_periphery_mle
    must match the Python oracle, including both CPython sample branches
    (pool for n <= 21, set above), greedy_start, and seed handling."""

    @staticmethod
    def _inc(n: int, k: int) -> dict[str, list[str]]:
        rng = random.Random(3)
        names = [f"N{i}" for i in range(n)]
        return {f"e{j}": rng.sample(names, rng.randint(2, min(8, n))) for j in range(k)}

    @staticmethod
    def _require_kernel():
        gk = pytest.importorskip("graph_kernels")
        if not hasattr(gk, "core_periphery_mle"):
            pytest.skip("graph_kernels lacks core_periphery_mle")
        return gk

    @pytest.mark.parametrize("n,k", [(8, 4), (40, 15)])
    @pytest.mark.parametrize("greedy", [False, True])
    @pytest.mark.parametrize("seed", [0, 42])
    def test_kernel_matches_python_oracle(self, monkeypatch, n, k, greedy, seed):
        self._require_kernel()
        inc = self._inc(n, k)
        monkeypatch.setenv("CP_RUST", "force")
        fast = core_periphery_mle(inc, seed=seed, n_iter=25, greedy_start=greedy)
        monkeypatch.setenv("CP_RUST", "off")
        ref = core_periphery_mle(inc, seed=seed, n_iter=25, greedy_start=greedy)
        assert set(fast) == set(ref)
        assert _max_abs_diff(fast, ref) < 1e-12

    def test_force_with_seed_none_is_loud(self, monkeypatch):
        self._require_kernel()
        monkeypatch.setenv("CP_RUST", "force")
        with pytest.raises(RuntimeError, match="seed is None"):
            core_periphery_mle(_CHAIN, seed=None, n_iter=5)

    def test_force_missing_kernel_is_loud(self, monkeypatch):
        self._require_kernel()
        import helpers.graph.core_periphery_mle as mod

        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "graph_kernels":
                raise ImportError("simulated missing extension")
            return real_import(name, *args, **kwargs)

        monkeypatch.setenv("CP_RUST", "force")
        monkeypatch.setattr("builtins.__import__", fake_import)
        with pytest.raises(RuntimeError, match="graph_kernels is not installed"):
            mod.core_periphery_mle(_CHAIN, seed=42, n_iter=5)


class TestStationaryPiRustParity:
    """S2 (python_rust_duckdb_expansion): graph_kernels.hyper_stationary_pi
    (incidence form) must match the scipy oracle within float noise."""

    def test_kernel_matches_python_oracle(self, monkeypatch):
        from helpers.graph.hyper_centralities import stationary_pi

        gk = pytest.importorskip("graph_kernels")
        if not hasattr(gk, "hyper_stationary_pi"):
            pytest.skip("graph_kernels lacks hyper_stationary_pi")
        inc = {
            "e0": {"A", "B", "C", "D"},
            "e1": {"C", "D", "E"},
            "e2": {"A", "E", "F"},
            "e3": {"B", "F"},
        }
        weights = {("e0", "A"): 2.5, ("e1", "E"): 0.5, ("e2", "F"): 3.0}
        monkeypatch.setenv("HYPER_RUST", "force")
        fast = stationary_pi(inc, weights=weights, tol=1e-12, max_iter=500)
        monkeypatch.setenv("HYPER_RUST", "off")
        ref = stationary_pi(inc, weights=weights, tol=1e-12, max_iter=500)
        assert set(fast) == set(ref)
        assert max(abs(fast[k] - ref[k]) for k in ref) < 1e-12

    def test_unweighted_reduction_matches_hgx_in_kernel(self, monkeypatch):
        from helpers.graph.hyper_centralities import stationary_pi

        gk = pytest.importorskip("graph_kernels")
        if not hasattr(gk, "hyper_stationary_pi"):
            pytest.skip("graph_kernels lacks hyper_stationary_pi")
        import warnings

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore")
            from hypergraphx import Hypergraph
            from hypergraphx.dynamics.randwalk import RW_stationary_state

        hg = Hypergraph(edge_list=[("A", "B", "C"), ("C", "D")])
        ref = dict(zip(hg.get_nodes(), RW_stationary_state(hg), strict=True))
        monkeypatch.setenv("HYPER_RUST", "force")
        ours = stationary_pi({"e1": {"A", "B", "C"}, "e2": {"C", "D"}})
        for n, v in ref.items():
            assert abs(ours[n] - v) < 1e-9

    def test_zero_mass_is_an_error(self, monkeypatch):
        from helpers.graph.hyper_centralities import stationary_pi

        gk = pytest.importorskip("graph_kernels")
        if not hasattr(gk, "hyper_stationary_pi"):
            pytest.skip("graph_kernels lacks hyper_stationary_pi")
        monkeypatch.setenv("HYPER_RUST", "force")
        with pytest.raises(ValueError, match="walk undefined"):
            stationary_pi({"e1": {"A"}})


class TestHyperSCentralitiesRustParity:
    """S3 (python_rust_duckdb_expansion): graph_kernels.hyper_s_walk_centralities
    must match the hypergraphx/networkx oracle for s=1 and s=2."""

    INC = {
        "e0": ["A", "B", "C", "D"],
        "e1": ["C", "D", "E"],
        "e2": ["E", "F", "G"],
        "e3": ["A", "F"],
    }

    @pytest.mark.parametrize("s", [1, 2])
    def test_kernel_matches_python_oracle(self, monkeypatch, s):
        from helpers.graph.hyper_centralities import compute_centralities

        gk = pytest.importorskip("graph_kernels")
        if not hasattr(gk, "hyper_s_walk_centralities"):
            pytest.skip("graph_kernels lacks hyper_s_walk_centralities")
        monkeypatch.setenv("HYPER_RUST", "force")
        fast = compute_centralities(
            {k: list(v) for k, v in self.INC.items()}, s=s, allow_giant=True
        )
        monkeypatch.setenv("HYPER_RUST", "off")
        ref = compute_centralities({k: list(v) for k, v in self.INC.items()}, s=s, allow_giant=True)
        for metric in ("ho_pagerank", "s_betweenness", "s_closeness"):
            assert set(fast[metric]) == set(ref[metric])
            assert max(abs(fast[metric][k] - ref[metric][k]) for k in ref[metric]) < 1e-12
