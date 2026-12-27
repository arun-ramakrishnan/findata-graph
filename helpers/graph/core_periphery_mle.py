#!/usr/bin/env python3
"""Core-periphery MLE — repo-native port (hyper_core_periphery_port S1).

Model: the core-periphery structure in hypergraphs of
https://arxiv.org/pdf/2202.12769.pdf, as implemented upstream in
``hypergraphx.communities.core_periphery.model.core_periphery``. The lane
(``hyper_core_periphery.py``) used to call that function directly; the
2026-12-03 hotspot profiling found it was the only multi-second wall left in
the hypergraph family (≈0.465 s per iteration on the live store: 92.83 s at
n_iter=200, ≈465 s extrapolated at the lane default of 1000).

Same model, same switch criterion, same acceptance rule and the same RNG
call sequence as upstream — what changes is the cost of one switch
attempt. Upstream walks the adjacency of both endpoints and re-sums every
member of every incident edge, four times per attempt, against a running
total ``R`` (seeded each sweep with the plain member sum, then moved only
by switch deltas). With ``S_v = Σ_{e ∋ v} w_e / |e|`` precomputed once,
swapping the ranks of ``i`` and ``j`` moves that total by::

    Δ = (S_i − S_j) · (local[order[j]] − local[order[i]])

(an edge holding exactly one endpoint moves by ``w_e/|e| · (l_other −
l_self)``; an edge holding both cancels — upstream subtracts and re-adds it
twice, net zero). Accept when ``Δ >= 0``: upstream rejects only
``new_R < R``, so ties are accepted and ``R`` is carried. The hot loop is
O(1) pure-Python floats.

Determinism and parity: for a fixed seed the sweep parameters and the
proposed switch pairs are exactly upstream's. When no two nodes share a
switch mass no exact tie is ever proposed and the port reproduces upstream
to float noise — asserted exactly in ``tests/test_core_periphery_port.py``.
On an exact tie (``Δ == 0``, i.e. both endpoints carry the same ``S``)
upstream's accept/reject is decided by rounding noise in its
subtract/add chain, while the port accepts per the stated rule. Tie-heavy
graphs therefore diverge per seed and stay inside the model's own
seed-to-seed band (live store, n_iter=50: Spearman 0.998 against upstream
at the same seed, vs 0.993 between two upstream seeds; 399 distinct
masses over 1,233 nodes).

Unweighted: every hyperedge has weight 1 (the incidence store carries no
weights). Duplicate member sets collapse, as upstream's edge set does.
"""

from __future__ import annotations

import math
import os
import random
from collections.abc import Iterable, Mapping

import numpy as np

DEFAULT_SEED = 42
DEFAULT_N_ITER = 1000
CORE_PERIPHERY_RUST_VAR = "CP_RUST"


def _core_periphery_lane() -> str:
    """``"off"`` / ``"auto"`` / ``"force"`` for the core-periphery Rust kernel.

    Same house convention as ``helpers/graph/scipy_bridge.py::_bridge_lane``:
    unset/auto = kernel when it imports, off = the Python oracle, anything
    else = kernel or a loud RuntimeError.
    """
    raw = os.environ.get(CORE_PERIPHERY_RUST_VAR, "").strip().lower()
    if raw in ("0", "off", "false", "no", "python"):
        return "off"
    if raw in ("", "auto"):
        return "auto"
    return "force"


def _core_periphery_rust(  # noqa: C901  # kernel lane guards + CSR build + numpy stream setup
    node2id: dict[str, int],
    edges: list[tuple[int, ...]],
    *,
    seed: int | None,
    n_iter: int,
    greedy_start: bool,
) -> dict[str, float] | None:
    """Run ``graph_kernels.core_periphery_mle``, or None to keep the Python oracle.

    The numpy PCG64 stream for the per-sweep ``(a, b)`` uniforms is drawn in
    Python here so the kernel sees the exact same values as the oracle; the
    CPython MT19937 stream for ``shuffle``/``sample`` is reproduced in Rust.
    """
    mode = _core_periphery_lane()
    if mode == "off":
        return None
    if seed is None:
        if mode == "force":
            raise RuntimeError(
                f"{CORE_PERIPHERY_RUST_VAR} is set but seed is None "
                "(unpredictable seeding stays on the Python oracle)"
            )
        return None
    try:
        import graph_kernels
    except ImportError:
        if mode == "force":
            raise RuntimeError(
                f"{CORE_PERIPHERY_RUST_VAR} is set but graph_kernels is not installed"
            ) from None
        return None
    if not hasattr(graph_kernels, "core_periphery_mle"):
        if mode == "force":
            raise RuntimeError(
                f"{CORE_PERIPHERY_RUST_VAR} is set but graph_kernels lacks "
                "core_periphery_mle (stale build — run `make rust-install`)"
            )
        return None
    seed_abs = abs(int(seed))
    if seed_abs >= 1 << 64:
        if mode == "force":
            raise RuntimeError(
                f"{CORE_PERIPHERY_RUST_VAR} supports seeds below 2**64; got {seed!r}"
            )
        return None
    n_nodes = len(node2id)
    indptr = np.empty(len(edges) + 1, dtype=np.int32)
    indptr[0] = 0
    members_list: list[int] = []
    total = 0
    for idx, edge in enumerate(edges):
        members_list.extend(edge)
        total += len(edge)
        indptr[idx + 1] = total
    members = np.asarray(members_list, dtype=np.int32)
    rng = np.random.default_rng(seed)
    ab = np.empty((n_iter, 2), dtype=np.float64)
    for i in range(n_iter):
        ab[i, 0] = rng.uniform(0, 1)
        ab[i, 1] = rng.uniform(0, 1)
    out = graph_kernels.core_periphery_mle(
        indptr,
        members,
        np.ascontiguousarray(ab),
        n_nodes,
        seed_abs,
        bool(greedy_start),
    )
    id2node = {idx: name for name, idx in node2id.items()}
    return {id2node[idx]: float(out[idx]) for idx in range(n_nodes)}


def transition_values(n_nodes: int, a: float, b: float) -> np.ndarray:
    """Coreness profile over ranks ``1..n_nodes`` (piecewise linear).

    Mirrors upstream ``transition_function`` evaluated at every rank: a
    linear rise to ``(1 − a) / 2`` at rank ``floor(b · N)``, then a linear
    climb from ``(1 + a) / 2`` to 1. When ``floor(b · N) == 0`` no rank
    takes the first branch (ranks start at 1), so only the second is
    evaluated — upstream never divides by zero for the same reason.
    """
    if n_nodes < 1:
        raise ValueError("transition_values needs at least one node")
    breakpoint = math.floor(b * n_nodes)
    ranks = np.arange(1, n_nodes + 1, dtype=np.float64)
    second = ((ranks - breakpoint) * (1.0 - a)) / (2.0 * (n_nodes - breakpoint)) + (1.0 + a) / 2.0
    if breakpoint <= 0:
        return second
    first = (ranks * (1.0 - a)) / (2.0 * breakpoint)
    return np.where(ranks <= breakpoint, first, second)


def _relabel(incidence: Mapping[str, Iterable[str]]):
    """First-seen node ids + the deduplicated edge list, upstream's order."""
    node2id: dict[str, int] = {}
    edge_index: dict[tuple[int, ...], int] = {}
    edges: list[tuple[int, ...]] = []
    for members in incidence.values():
        ids = []
        for name in sorted(members):
            idx = node2id.get(name)
            if idx is None:
                idx = len(node2id)
                node2id[name] = idx
            ids.append(idx)
        key = tuple(sorted(ids))
        if key not in edge_index:
            edge_index[key] = len(edges)
            edges.append(key)
    return node2id, edges


def _core_periphery_mle_python(
    node2id: dict[str, int],
    edges: list[tuple[int, ...]],
    *,
    seed: int | None,
    n_iter: int,
    greedy_start: bool,
) -> dict[str, float]:
    """The Python oracle implementation of the core-periphery MLE sweep."""
    n_nodes = len(node2id)
    rng = np.random.default_rng(seed)
    pyrand = random.Random(None if seed is None else int(seed))  # noqa: S311  # deterministic sweep RNG, not cryptographic

    # Objective at the start of a sweep (upstream get_core_quality — no
    # weight factor): every edge adds the coreness of each of its members,
    # so it is sum_v deg(v) * local[order[v]] — a dot product, no matrix.
    degree = [0] * n_nodes
    switch_mass = [0.0] * n_nodes  # S_v = Σ_{e ∋ v} w_e / |e|, w_e = 1
    for members in edges:
        share = 1.0 / len(members)
        for node in members:
            degree[node] += 1
            switch_mass[node] += share
    deg_arr = np.array(degree, dtype=np.float64)

    greedy_order = None
    if greedy_start:
        greedy_order = [0] * n_nodes
        for rank, (_, node) in enumerate(sorted((degree[n], n) for n in range(n_nodes))):
            greedy_order[node] = rank

    ranks = range(n_nodes)
    num_switch = n_nodes * 10
    cs = np.zeros(n_nodes, dtype=np.float64)

    for _ in range(n_iter):
        a = rng.uniform(0, 1)
        b = rng.uniform(0, 1)
        local = transition_values(n_nodes, a, b)

        if greedy_order is not None:
            order = list(greedy_order)
        else:
            order = list(ranks)
            pyrand.shuffle(order)

        # Label switching: closed-form delta (module docstring). The swap
        # is applied only when it does not lower the objective — the same
        # net effect as upstream's swap / test / swap-back.
        quality = float(deg_arr @ local[order])
        local_l = local.tolist()
        sample = pyrand.sample
        for _ in range(num_switch):
            i, j = sample(ranks, 2)
            rank_i = order[i]
            rank_j = order[j]
            delta = (local_l[rank_j] - local_l[rank_i]) * (switch_mass[i] - switch_mass[j])
            if delta >= 0.0:
                order[i] = rank_j
                order[j] = rank_i
                quality += delta
        # One accumulation per sweep, after the climb, at the surviving order.
        cs += local[order] * quality

    cs *= 1.0 / float(cs.max())
    id2node = {idx: name for name, idx in node2id.items()}
    return {id2node[idx]: float(cs[idx]) for idx in range(n_nodes)}


def core_periphery_mle(  # noqa: C901  # single-pass MLE sweep over the fit grid
    incidence: Mapping[str, Iterable[str]],
    *,
    seed: int | None = DEFAULT_SEED,
    n_iter: int = DEFAULT_N_ITER,
    greedy_start: bool = False,
) -> dict[str, float]:
    """Per-node coreness in [0, 1] (normalised by the maximum).

    ``incidence`` maps a hyperedge label to its member names and must
    already be filtered by the caller's degeneracy guard. Deterministic for
    a fixed ``seed``; ``seed=None`` seeds both generators unpredictably, as
    upstream does.

    Kernel lane: when ``graph_kernels.core_periphery_mle`` is installed the
    sweep runs in Rust (``CP_RUST=auto`` default; ``=off`` forces the Python
    oracle; any other value requires the kernel).
    """
    if n_iter < 1:
        raise ValueError("n_iter must be >= 1")
    node2id, edges = _relabel(incidence)
    n_nodes = len(node2id)
    if not edges:
        raise ValueError("core-periphery MLE needs at least one hyperedge")
    if n_nodes < 2:
        raise ValueError("core-periphery MLE needs at least two nodes")

    fast = _core_periphery_rust(node2id, edges, seed=seed, n_iter=n_iter, greedy_start=greedy_start)
    if fast is not None:
        return fast
    return _core_periphery_mle_python(
        node2id, edges, seed=seed, n_iter=n_iter, greedy_start=greedy_start
    )
