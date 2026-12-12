#!/usr/bin/env python3
"""Server-side whole-graph layout — precomputed cloud positions (lane 3).

Companions: ``doc/improvements/archive/ui/graph_rendering_overhaul.md`` (S0
measured fcose at 55 s client-side at the 1,649/19,261 scale; this module
turns that into a snapshot-time job with an edge-set hash gate, the same
pattern as ``helpers/core/embed_matrix.py``). The engine is a numpy
ForceAtlas2 variant (multigraph edge weights, degree-sized nodes,
swing/traction damping) — chosen over headless fcose so the Python deploy
stays Node-free; the positions also seed any future sigma.js lane (1+3
composition) since WebGL renderers need an initial position set anyway.

Storage: ``memory/graph_layout.json`` sidecar —
``{"edge_set_hash", "engine", "engine_params", "computed_at",
"node_count", "edge_count", "positions": {id: [x, y]}}``. Regenerates only
when the edge set changes; ``POST /api/graph/refresh`` calls the gate after
rebuilding the DuckDB cache, and ``GET /api/graph/positions`` self-heals
(stale sidecar → recompute) so direct SQLite writes without a refresh
still converge.

Determinism: sorted-node circular init + seeded jitter, then purely
deterministic float ops — same edge set, same positions. Consumers get
stable cross-visit coordinates (the thing neither concentric nor fcose
gave, per the proposal's motivation).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[2]
POSITIONS_PATH = _REPO_ROOT / "memory" / "graph_layout.json"

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.graph.edge_projection import edge_rows  # noqa: E402

# Mirror of the S0 harness params (graph_measure.mjs lane 1) so the server
# engine and the measured browser FA2 stay comparable.
ENGINE = "fa2-anchored-numpy"
ENGINE_RUST = "fa2-anchored-rust"  # wall_time_reclaim S1: graph_kernels repulsion lane
LAYOUT_RUST = "LAYOUT_RUST"  # selector: unset/auto = kernel when importable, off/numpy = numpy lane
ENGINE_PARAMS: dict[str, Any] = {
    "iterations": 600,
    "scaling_ratio": 10.0,
    "gravity": 1.0,
    "slow_down": 2.0,
    "seed": 42,
    # Sampled-anchor repulsion (layout_anchored_lift 2026-09-26): each node
    # repels against a seeded subset of M anchors instead of all n —
    # O(n*M) per iteration instead of O(n^2). Measured at 22,054 incident
    # nodes: 7.34 s/iter full (73 min/600) -> 0.134 s/iter at M=1024
    # (1.3 min/600); stress-vs-graph-distances parity with the full solve
    # at 1.6k nodes (7.94M vs 7.90M, same pair set). Anchors are RESAMPLED
    # per iteration (L6, range review: the old "fixed for the whole solve"
    # comment was stale) — sorted+seeded, so the solve stays deterministic
    # given the edge set, which is the sidecar's cross-visit stability
    # contract.
    "anchor_samples": 1024,
}

# Anchored cost is O(n * anchor_samples) per iteration. Ceilings are
# ENGINE-AWARE (scale_ladder_2026_12_11 S5, measured): the numpy lane
# keeps its true cost basis — 178 s for a 600-iteration solve at 34.6k
# nodes, so 50k ≈ 4-5 min; the Rust kernel lane measured 16.3 s at 67.9k
# and 131 s at 534k (peak RSS 1.37 GiB), so 150k covers the 4× T1
# (134k-vertex) graph with headroom while keeping worst-case wall under
# ~3 minutes. Refuse loudly above the ceiling instead of stalling a
# refresh (the old O(n^2) engine capped at 8,000 — the anchored engine
# moved the ceiling 6.25x out at comparable wall time).
_MAX_NODES_NUMPY = 50_000
_MAX_NODES_RUST = 150_000
_CHUNK = 256


def _rust_lane(var: str) -> str:
    """Rust-kernel selector mode for ``var``: "off", "auto" or "force".

    House convention (``l1_betweenness._rust_lane``, ``stats.py``,
    ``scipy_bridge._ppr_kernel_lane``): the kernel is the DEFAULT when the
    extension imports, and the env var exists to opt OUT. UNSET = "auto"
    (kernel when ``graph_kernels`` exposes the symbol, else the numpy
    lane); "0"/"off"/"numpy" = the incumbent numpy lane; "auto" = the same
    as unset; anything else ("1"/"on"/"rust") = kernel or a loud
    RuntimeError (a silent fallback would mask a build problem behind a
    10x slower lane).
    """
    raw = os.environ.get(var, "").strip().lower()
    if raw in ("0", "off", "false", "no", "numpy"):
        return "off"
    if raw in ("", "auto"):
        return "auto"
    return "force"


def _fa2_kernel_lane() -> tuple[str, Any]:
    """Resolve the FA2 repulsion lane: ``(engine_name, kernel_module|None)``.

    The sidecar's ``engine`` field names the lane that produced the
    stored positions, so switching lanes (or losing the .so) invalidates
    the sidecar and the next load recomputes — that is the design, not a
    bug: the two engines agree to 0.9997 pairwise-distance correlation
    but NOT bit-for-bit (the solve amplifies float32 ulp differences over
    600 chaotic iterations), so cross-engine reuse would silently mix
    layouts.
    """
    mode = _rust_lane(LAYOUT_RUST)
    if mode == "off":
        return ENGINE, None
    try:
        import graph_kernels
    except ImportError:
        if mode == "force":
            raise RuntimeError(
                f"{LAYOUT_RUST} is set but graph_kernels is not installed "
                "(stale build — run `make rust-install`)"
            ) from None
        return ENGINE, None
    if not hasattr(graph_kernels, "fa2_repulsion_force"):
        if mode == "force":
            raise RuntimeError(
                f"{LAYOUT_RUST} is set but graph_kernels lacks fa2_repulsion_force "
                "(stale build — run `make rust-install`)"
            )
        return ENGINE, None
    return ENGINE_RUST, graph_kernels


def edge_set_hash(conn: Any) -> tuple[str, list[str], list[tuple[str, str, str]]]:
    """Hash the whole-graph edge set exactly as ``/api/graph/cloud`` reads it.

    The cloud endpoint derives nodes from edge endpoints (incident nodes
    only), so the hash covers the same triples + incident ids — a filter or
    entity-text edit cannot move it, only edge/topology changes can.

    part_of/has_company retirement (2026-10-19): the cloud endpoint now
    projects the retired pair out of the canonical sector hyperedges, so
    this hash must read the same projected set — otherwise the sidecar
    would look fresh against a graph that no longer matches the canvas
    (and sector membership would stop influencing the layout).
    """
    rows = edge_rows(conn)
    edges = sorted((s, t, et) for s, t, et, _w in rows)
    incident = sorted({name for e in edges for name in (e[0], e[1])})
    digest = edge_set_digest(conn)
    if digest is not None:
        return digest, incident, edges
    h = hashlib.sha256()
    h.update("\x1e".join(incident).encode())
    h.update(b"\x1f")
    h.update("\x1e".join(f"{s}\x1d{t}\x1d{et}" for s, t, et in edges).encode())
    return h.hexdigest(), incident, edges


#: The edge-set digest as one SQL statement (I5, sql_rust_duckdb_items_2026_12_11:
#: 159 ms vs 502 ms for the Python loop over 116,308 edges). Same bytes hashed,
#: same hex digest -- the separator order and sort keys mirror
#: :func:`edge_set_hash` exactly, so the layout sidecar stays cache-compatible.
_EDGE_SET_DIGEST_SQL = """
WITH e AS (
    SELECT source AS s, target AS t, COALESCE(edge_type, '') AS et FROM graph_edges
    UNION ALL
    SELECT hi.entity_name, he.label, 'part_of'
    FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id
    WHERE he.edge_type = 'sector'
    UNION ALL
    SELECT he.label, hi.entity_name, 'has_company'
    FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id
    WHERE he.edge_type = 'sector'
),
inc AS (SELECT DISTINCT n FROM (SELECT s AS n FROM e UNION ALL SELECT t FROM e)),
inc_s AS (SELECT string_agg(n, chr(30) ORDER BY n) AS x FROM inc),
e_s AS (SELECT string_agg(s || chr(29) || t || chr(29) || et, chr(30) ORDER BY s, t, et) AS x FROM e)
SELECT sha256(inc_s.x || chr(31) || e_s.x) FROM inc_s, e_s
"""


def edge_set_digest(conn: Any) -> str | None:
    """SQL form of :func:`edge_set_hash`'s digest, or None when the store
    cannot answer it (SQLite fixtures: no sha256/chr) -- callers fall back."""
    try:
        row = conn.execute(_EDGE_SET_DIGEST_SQL).fetchone()
    except Exception:  # noqa: BLE001  # dialect/extension gap: fall back to Python
        return None
    return str(row[0]) if row and row[0] else None


def compute_positions_fa2(  # noqa: C901  (fallback chain: cached → components → concentric)
    nodes: list[str],
    edges: list[tuple[str, str, str]],
    *,
    iterations: int = ENGINE_PARAMS["iterations"],
    scaling_ratio: float = ENGINE_PARAMS["scaling_ratio"],
    gravity: float = ENGINE_PARAMS["gravity"],
    slow_down: float = ENGINE_PARAMS["slow_down"],
    seed: int = ENGINE_PARAMS["seed"],
    anchor_samples: int = ENGINE_PARAMS["anchor_samples"],
    engine: str = ENGINE,
) -> dict[str, list[int]]:
    """Deterministic ForceAtlas2 positions for the whole-graph cloud.

    Vectorized numpy, chunked repulsion against a per-iteration resampled
    seeded ANCHOR SUBSET (sampled-anchor FA2 — O(n*M) per iteration; layout_anchored_lift
    2026-09-26; was full O(n^2), 73 min at 22k nodes, ceiling 8k), multigraph
    edges aggregated into pair weights, node radii from a sqrt-degree curve
    so hubs push neighbours apart (FA2 adjustSizes behaviour). Returns
    ``{node_id: [x, y]}`` with rounded ints, centred and normalized to a
    stable output radius.

    ``engine="fa2-anchored-rust"`` swaps the chunked numpy repulsion for
    the fused AVX2 kernel in ``graph_kernels`` (wall_time_reclaim S1:
    600-iteration live solve 83.9 s -> 7.7 s, 10.9x). The physics is
    identical and the anchor resampling stays numpy-seeded, but the solve
    is chaotic: per-iteration float32 ulp differences (BLAS-vs-elementwise
    d2, summation order) grow into per-node jitter, so the two engines are
    NOT bit-identical — geometry parity is 0.9997 pairwise-distance
    correlation, and the sidecar's ``engine`` field keeps them separate.

    Repulsion micro-optimizations (same physics, one-pass arithmetic):
    one reciprocal of d² feeds both the inverse-square term and the
    overlap term; the distance sqrt runs only on the overlap-masked
    subset (overlap > 0 requires d < s_i + s_j, rare at cloud scale).

    Raises ValueError above the engine's ceiling (``_MAX_NODES_RUST`` for
    the kernel lane, ``_MAX_NODES_NUMPY`` otherwise; refresh hook logs
    and skips; the endpoint surfaces 503 and the client renders its own
    components/concentric fallback).
    """
    n = len(nodes)
    if n == 0:
        return {}
    ceiling = _MAX_NODES_RUST if engine == ENGINE_RUST else _MAX_NODES_NUMPY
    if n > ceiling:
        raise ValueError(f"graph layout refuses {n} nodes (ceiling {ceiling} for engine {engine})")

    index = {name: i for i, name in enumerate(nodes)}
    k = scaling_ratio

    # Deterministic init: circle by sorted index + seeded jitter. float32
    # throughout the solve: half the memory traffic of the elementwise
    # passes, and layout precision beyond 1e-3 is meaningless after the
    # int rounding at the end.
    rng = np.random.default_rng(seed)
    angles = 2.0 * np.pi * np.arange(n) / n
    radius = max(50.0, np.sqrt(n) * k * 0.5)
    pos = np.column_stack([np.cos(angles), np.sin(angles)]) * radius
    pos += rng.normal(0.0, radius * 0.05, size=(n, 2))
    pos = pos.astype(np.float32)

    # Degree → node radius (sqrt curve, 2..12 units) for overlap avoidance.
    degree = np.zeros(n, dtype=np.float64)
    valid_edges: list[tuple[int, int]] = []
    for s, t, _et in edges:
        si, ti = index.get(s), index.get(t)
        if si is None or ti is None or si == ti:
            continue
        valid_edges.append((si, ti))
        degree[si] += 1
        degree[ti] += 1
    sizes = (2.0 + 10.0 * np.sqrt(degree) / max(1.0, np.sqrt(degree.max() if n else 1.0))).astype(
        np.float32
    )

    # Multigraph → weighted unique pairs (parallel edges strengthen pull).
    if valid_edges:
        pair_w: dict[tuple[int, int], float] = {}
        for si, ti in valid_edges:
            key = (si, ti) if si < ti else (ti, si)
            pair_w[key] = pair_w.get(key, 0.0) + 1.0
        pairs = np.array(list(pair_w.keys()), dtype=np.int64)
        weights = np.array(list(pair_w.values()), dtype=np.float64)
    else:
        pairs = np.zeros((0, 2), dtype=np.int64)
        weights = np.zeros(0, dtype=np.float64)

    force_prev = np.zeros((n, 2), dtype=np.float32)
    eps = np.float32(1e-4)

    # Sampled-anchor repulsion: each iteration draws a fresh seeded anchor
    # subset. Per-iteration resampling (vs one fixed set) is what breaks
    # co-location symmetry — two nodes that collapse onto each other feel
    # identical forces until one of them serves as the other's anchor
    # (expected 600*M/n times per solve). M >= n degenerates to the exact
    # full-repulsion engine.
    m = min(max(1, anchor_samples), n)
    anchored = m < n
    rng_anchor = np.random.default_rng(seed + 1)
    empty_idx = np.zeros(0, dtype=np.int64)
    # Unanchored keeps an EMPTY anchor array (never None) so the numpy
    # lane's searchsorted/subscript stays type-checkable and the kernel
    # call passes one uniform type; the kernel treats empty as "every row
    # is its own anchor".
    anchor_idx = np.sort(rng_anchor.choice(n, size=m, replace=False)) if anchored else empty_idx
    apos = pos[anchor_idx] if anchored else pos
    asizes = sizes[anchor_idx] if anchored else sizes
    buf = np.empty((_CHUNK, m), dtype=np.float32)
    # Rust repulsion lane (wall_time_reclaim S1): fused AVX2 kernel for the
    # chunked repulsion; attraction/gravity/damping stay numpy in both
    # lanes so the physics around the kernel is byte-shared.
    rust_kernel = None
    if engine == ENGINE_RUST:
        rust_kernel = _fa2_kernel_lane()[1]
        if rust_kernel is None:  # engine named the kernel but the .so is gone
            raise RuntimeError(
                f"layout engine {ENGINE_RUST} requested but graph_kernels is unavailable"
            )

    # Repulsion is linear in the separation vector:
    #   F_i = Σ_j f_ij (pos_i − pos_j) = (Σ_j f_ij) pos_i − (f @ pos)
    # so the (chunk, m, 2) delta tensor collapses into two BLAS matmuls
    # (distances via |a|²+|b|²−2ab) — exact same physics, matmul-bound
    # instead of allocation-bound. One reciprocal of d² feeds both the
    # inverse-square factor and the overlap term; the distance sqrt runs
    # only on the overlap-masked subset.
    for _ in range(iterations):
        if anchored:
            anchor_idx = np.sort(rng_anchor.choice(n, size=m, replace=False))
            apos = pos[anchor_idx]
            asizes = sizes[anchor_idx]
        force = np.zeros((n, 2), dtype=np.float32)
        if rust_kernel is not None:
            force = rust_kernel.fa2_repulsion_force(
                np.ascontiguousarray(pos),
                np.ascontiguousarray(apos),
                sizes,
                np.ascontiguousarray(asizes),
                anchor_idx,
                float(k),
                float(eps),
                _CHUNK,
            )
        else:
            sq = (pos * pos).sum(-1)
            sqm = (apos * apos).sum(-1)
            row_sq = sq[:, None]
            for lo in range(0, n, _CHUNK):
                hi = min(lo + _CHUNK, n)
                np.multiply(pos[lo:hi] @ apos.T, -2.0, out=buf[: hi - lo])
                buf[: hi - lo] += sqm[None, :]
                buf[: hi - lo] += row_sq[lo:hi]
                d2 = buf[: hi - lo]
                np.maximum(d2, eps, out=d2)
                s_sum = sizes[lo:hi, None] + asizes[None, :]
                inv = 1.0 / d2
                factor = (k * k) * inv
                rows = np.arange(hi - lo)
                # Absolute indices for the self-cell: the Rust kernel zeroes
                # (lo+i, lo+i), not (i, i). Reverting to `rows` here costs
                # 8 ULP-scale units at n=300 and 61 at n=1024 (S5 probe).
                cols = (
                    np.searchsorted(anchor_idx, np.arange(lo, hi))
                    if anchored
                    else np.arange(lo, hi)
                )
                ok = (
                    anchor_idx[np.clip(cols, 0, m - 1)] == np.arange(lo, hi)
                    if anchored
                    else np.ones(hi - lo, dtype=bool)
                )
                # overlap needs true distance, but only where it can bite:
                # d < s_i+s_j  <=>  d² < (s_i+s_j)²
                omask = d2 < (s_sum * s_sum)
                if omask.any():
                    d_masked = np.sqrt(d2[omask])
                    ov = s_sum[omask] - d_masked
                    np.clip(ov, 0.0, None, out=ov)
                    factor[omask] += ov * (k * 8.0) * inv[omask]
                # Self-repulsion is zeroed AFTER the overlap pass (S1 order
                # fix, wall_time_reclaim 2026-11-29): the old zero-first
                # order let the overlap term resurrect the self cell at
                # d2=eps — a spurious ~1e6-scale factor (inv = 1/1e-4) that
                # only cancels approximately in the linear-form fold below,
                # injecting float32 ulp noise into the damping sums every
                # iteration. The Rust kernel matches this order.
                if ok.any():
                    factor[rows[ok], cols[ok]] = 0.0
                force[lo:hi] = pos[lo:hi] * factor.sum(-1)[:, None] - factor @ apos

        # Attraction along weighted unique pairs: F = w * d^2 / k toward
        # the neighbour (opposes the separation direction). bincount
        # scatter (np.add.at is an order slower at 19k pairs × 600 iters).
        if len(pairs):
            ui, vi = pairs[:, 0], pairs[:, 1]
            d_vec = pos[ui] - pos[vi]
            d_len = np.sqrt((d_vec * d_vec).sum(-1)) + eps
            f_mag = weights * (d_len * d_len) / k
            f_vec = d_vec * (f_mag / d_len)[:, None]
            for dim in (0, 1):
                force[:, dim] -= np.bincount(ui, weights=f_vec[:, dim], minlength=n)
                force[:, dim] += np.bincount(vi, weights=f_vec[:, dim], minlength=n)

        # Gravity to the origin: linear in distance (FA2 non-strong mode).
        d_center = np.sqrt((pos * pos).sum(-1)) + eps
        force -= pos * (gravity * k / d_center)[:, None]

        # Swing/traction damping (FA2): converged hubs stop moving, loose
        # satellites keep travelling. Displacement capped per node.
        f_mag_node = np.sqrt((force * force).sum(-1)) + eps
        p_mag_node = np.sqrt((force_prev * force_prev).sum(-1)) + eps
        swing = np.abs(f_mag_node - p_mag_node)
        traction = 0.5 * (f_mag_node + p_mag_node)
        factor = slow_down * traction.sum() / (1.0 + np.sqrt(swing.sum()) + eps)
        node_factor = factor * (1.0 + np.sqrt(swing))
        step = force * (node_factor / f_mag_node)[:, None]
        step_mag = np.sqrt((step * step).sum(-1))
        cap = np.maximum(1.0, sizes * 0.5)
        step *= np.minimum(1.0, cap / (step_mag + eps))[:, None]
        pos += step
        force_prev = force

    # Normalize: centre on the mean, scale the 95th-percentile radius to a
    # stable canvas extent, round to ints for a compact sidecar.
    pos -= pos.mean(axis=0)
    r = np.sqrt((pos * pos).sum(-1))
    target = 1200.0
    p95 = np.percentile(r, 95) if n > 1 else 1.0
    if p95 > eps:
        pos *= target / p95
    return {name: [int(round(v)) for v in pos[index[name]]] for name in nodes}


def load_or_compute_positions(
    conn: Any,
    *,
    path: Path | str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Hash-gated read/write of the positions sidecar.

    Returns the full sidecar payload (``positions`` + meta + ``recomputed``
    flag). Computes only when the stored ``edge_set_hash`` differs from the
    live edge set (or the file is missing/corrupt) — the embed-matrix
    refresh pattern. The write is atomic (tmp file + ``os.replace``) so a
    crashed compute never leaves a half-written sidecar behind.
    """
    sidecar = Path(path) if path is not None else POSITIONS_PATH
    # The sidecar is stamped with the RESOLVED lane (:414), not the ENGINE
    # constant: in the default (unset LAYOUT_RUST) lane the Rust kernel is
    # selected when importable, and comparing against ENGINE made every
    # replay look stale (S2/E1 — 2nd call recomputed=True ~9.12 s).
    positions_engine, kernel = _fa2_kernel_lane()

    # S2 (sql_read_path_followups_2026_12_12): the warm replay gates on the
    # SQL digest alone — edge_set_hash's incident/edge build (a full
    # edge_rows scan plus Python sorts, the bulk of the 0.55 s warm call)
    # runs only on the compute branch below. The Python-fallback hash
    # (SQLite fixtures: no sha256/chr) needs the rows anyway, so it keeps
    # its edge_set_hash warm check.
    stored: dict[str, Any] = {}
    if sidecar.exists():
        try:
            stored = jsonio.loads(sidecar.read_text())
        except jsonio.JSONDecodeError, OSError:
            stored = {}
        if stored:
            digest = edge_set_digest(conn)
            if digest is None:
                digest, _incident, _edges = edge_set_hash(conn)
            if (
                stored.get("edge_set_hash") == digest
                and stored.get("engine") == positions_engine
                and stored.get("engine_params") == (params or ENGINE_PARAMS)
            ):
                return {**stored, "recomputed": False}

    digest, incident, edges = edge_set_hash(conn)
    positions = compute_positions_fa2(incident, edges, engine=positions_engine, **(params or {}))
    payload = {
        "edge_set_hash": digest,
        "engine": positions_engine,
        "engine_params": params or ENGINE_PARAMS,
        "computed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "node_count": len(incident),
        "edge_count": len(edges),
        "positions": positions,
        "recomputed": True,
    }
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(sidecar.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        os.chmod(tmp, 0o644)  # mkstemp is 0600; match the other sidecars
        os.replace(tmp, sidecar)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return payload
