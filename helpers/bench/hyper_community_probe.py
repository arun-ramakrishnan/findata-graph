#!/usr/bin/env python3
"""Wall-4 S1 probe bench (banked, gitignored bench_data):
clique-projection louvain (onager) vs incidence-native Hy-MMSBM.

The CLIQUE_TAX wall: louvain/onager community work needs the clique
projection - C(m,2) per hyperedge, 34-48x inflation, OOM at >=3.42M
dyads (live 2.45M tax @ 51,554 incidences). This probe banks the
comparison the landing slices are gated on (proposal scaling_next_walls.md
Wall 4):

  (a) projection baseline : DuckDB SQL self-join -> dyads -> onager
       louvain (the exact #473 wall, reused verbatim from lane_dyadic).
  (b) incidence-native     : Hy-MMSBM (hyper_communities.fit_communities)
       directly over the incidence; no projection ever materialized.

Supplieranted-community synthetic generator (seeded) so both methods have a
recoverable signal; ARI is scored between the methods and vs the planted
ground truth. Rows banked to bench_data/hyper_community_probe/<ts>.json:
  n_incidences, n_entities, n_dyads, blowup_x, t_projection_s,
  t_onager_louvain_s, t_hgx_fit_s, ari_methods (proj vs hgx),
  ari_proj_truth, ari_hgx_truth, nodes_common, k, seed, n_hyperedges.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

from sklearn.metrics import adjusted_rand_score  # noqa: E402

from helpers.core.duckdb_shared import memory_cap_config  # noqa: E402
from helpers.graph.hyper_communities import _exclude_degenerate, fit_communities  # noqa: E402


def gen_hyper_planted(
    n_nodes: int,
    target_inc: int,
    cap: int,
    k: int,
    noise_frac: float = 0.15,
    seed: int = 7,
) -> tuple[list[tuple[int, ...]], dict[int, int]]:
    """Seeded planted-community hypergraph (ground truth in return).

    Nodes are split into k blocks; each hyperedge draws members from one
    block with prob (1-noise_frac) (else uniform across all nodes). The
    second return value maps node id -> ground-truth block so both methods
    can be scored against a recoverable signal."""
    rng = random.Random(seed)  # noqa: S311 — seeded reproducible probe sampler, not crypto
    blocks = [[] for _ in range(k)]
    for n in range(n_nodes):
        blocks[rng.randrange(k)].append(n)
    truth = {}
    for b, members in enumerate(blocks):
        for n in members:
            truth[n] = b
    edges = []
    total = 0
    while total < target_inc:
        size = min(
            max(2, int(np.random.default_rng(rng.randrange(1 << 30)).lognormal(3.1, 0.9))),
            cap,
        )
        if rng.random() < noise_frac:
            pool = list(range(n_nodes))
        else:
            pool = blocks[rng.randrange(k)]
        edges.append(tuple(rng.sample(pool, min(size, len(pool)))))
        total += len(edges[-1])
    return edges, truth


def incidence_dict(edges):
    return {f"h{i}": [f"n{n}" for n in members] for i, members in enumerate(edges)}


def projection_dyads(con, edges):
    """SQL self-join clique expansion (same SQL as lane_dyadic). Returns (s, n_dyads)."""
    con.execute("CREATE TABLE inc(edge_id INTEGER, node INTEGER)")
    con.executemany(
        "INSERT INTO inc VALUES (?, ?)", [(e, n) for e, m in enumerate(edges) for n in m]
    )
    t0 = time.perf_counter()
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _onager_e AS "
        "SELECT DISTINCT p1.node::BIGINT AS src, p2.node::BIGINT AS dst, 1.0::DOUBLE AS weight "
        "FROM inc p1 JOIN inc p2 ON p1.edge_id = p2.edge_id AND p1.node < p2.node"
    )
    expand_s = time.perf_counter() - t0
    n_dy = con.execute("SELECT COUNT(*) FROM _onager_e").fetchone()[0]
    return expand_s, n_dy


def onager_louvain(con, seed=42):
    rows = con.execute(
        "SELECT node_id, community FROM onager_cmm_louvain("
        "(SELECT src, dst, weight FROM _onager_e), seed => ?)",
        (seed,),
    ).fetchall()
    return {int(n): int(c) for n, c in rows}


def run_case(edges, truth, k, seed):
    import duckdb

    con = duckdb.connect(**memory_cap_config())
    try:
        try:
            con.execute("INSTALL onager")
        except duckdb.Error:
            pass
        con.execute("LOAD onager")

        inc = incidence_dict(edges)
        kept, giants, singletons = _exclude_degenerate(inc, allow_giant=False)
        t0 = time.perf_counter()
        fit = fit_communities(kept, k=k, seed=seed, n_iter=30)
        t_hgx = time.perf_counter() - t0

        t_proj, n_dy = projection_dyads(con, edges)
        t0 = time.perf_counter()
        proj_comm = onager_louvain(con, seed=seed)
        t_louvain = time.perf_counter() - t0

        n_inc = sum(len(e) for e in edges)
        n_entities = len({m for members in kept.values() for m in members})
        named_proj = {f"n{k}": c for k, c in proj_comm.items()}
        common = sorted(set(fit.keys()) & set(named_proj.keys()))
        if len(common) < 2:
            ari_methods = ari_proj_truth = ari_hgx_truth = None
        else:
            ari_methods = float(
                adjusted_rand_score(
                    [fit[c]["block"] for c in common],
                    [named_proj[c] for c in common],
                )
            )
            truth_vals = [truth[int(c[1:])] for c in common]
            ari_proj_truth = float(adjusted_rand_score(truth_vals, [named_proj[c] for c in common]))
            ari_hgx_truth = float(
                adjusted_rand_score(truth_vals, [fit[c]["block"] for c in common])
            )
        blowup = round(n_dy / max(1, n_inc), 1)
        return {
            "n_incidences": n_inc,
            "n_entities": n_entities,
            "n_hyperedges": len(edges),
            "n_dyads": n_dy,
            "blowup_x": blowup,
            "t_projection_s": round(t_proj, 3),
            "t_onager_louvain_s": round(t_louvain, 3),
            "t_hgx_fit_s": round(t_hgx, 3),
            "ari_methods": ari_methods,
            "ari_proj_truth": ari_proj_truth,
            "ari_hgx_truth": ari_hgx_truth,
            "nodes_common": len(common),
            "k": k,
            "seed": seed,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Live-family variant (G2/G3 gate — pending.md:832-857)
# ---------------------------------------------------------------------------
# The planted cases above bank G1 (ARI vs planted truth >= 0.60). The live
# variant banks G2 (second-opinion ARI >= 0.15 vs the incumbent
# bipartite_louvain_community over the common node set on the real
# DEFAULT_SOURCES families) and G3 (seed stability 42->43 ARI >= 0.80 with
# block count within +/-25% of the incumbent). Candidate is HySC by default
# (returns block labels, ARI-comparable); core_periphery returns a continuous
# coreness score and is not ARI-comparable, so it is out of scope here.

LIVE_DEFAULT_SOURCES = ("sector", "theme", "industry", "sub_sector")
LIVE_METRIC_INCUMBENT = "bipartite_louvain_community"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--incidences", type=int, default=6_000)
    p.add_argument("--nodes", type=int, default=8_000)
    p.add_argument("--cap", type=int, default=500)
    p.add_argument("--k", type=int, default=8)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--live",
        action="store_true",
        help="run the live-family G2/G3 gate variant (candidate vs incumbent "
        "bipartite_louvain_community on DEFAULT_SOURCES) instead of the planted case",
    )
    p.add_argument(
        "--candidate",
        default="hysc",
        choices=["hysc"],
        help="live variant candidate lane (default: hysc)",
    )
    p.add_argument(
        "--sources",
        default=",".join(LIVE_DEFAULT_SOURCES),
        help="live variant sources (comma-separated; default: sector,theme,industry,sub_sector)",
    )
    p.add_argument(
        "--hysc-planted",
        action="store_true",
        help="run the planted HySC positive control (G1) instead of the default "
        "bipartite/Hy-MMSBM/onager case",
    )
    args = p.parse_args(argv)

    if args.live:
        return _live_cli(
            [
                "--sources",
                args.sources,
                "--candidate",
                args.candidate,
                "--k",
                str(args.k),
                "--seed",
                str(args.seed),
                *(["--json"] if args.json else []),
            ]
        )

    edges, truth = gen_hyper_planted(args.nodes, args.incidences, args.cap, args.k, seed=args.seed)
    if args.hysc_planted:
        row = run_case_hysc_planted(edges, truth, args.k, args.seed)
    else:
        row = run_case_bip(edges, truth, args.k, args.seed)

    out_dir = Path("bench_data/hyper_community_probe")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"probe_{ts}.json"
    out_path.write_text(json.dumps(row, indent=2) + "\n")

    if args.json:
        print(json.dumps(row))
    else:
        print("  ".join(f"{k}={v}" for k, v in row.items()))
        print(f"banked -> {out_path}")
    return 0


def bipartite_louvain_pairs(pairs, seed=42):
    """igraph Louvain (multilevel) over the bipartite (hub, entity) graph.

    Incidence-native: no clique projection materialized; modularity is
    optimized on the bipartite representation directly (same objective
    family as the onager projection baseline, so ARI parity is the
    meaningful go/no-go). Returns {entity_name: cid} for entity nodes.
    """
    import igraph as ig

    entities = sorted({e for _, e in pairs})
    hubs = sorted({h for h, _ in pairs})
    e_idx = {e: i for i, e in enumerate(entities)}
    h_idx = {h: len(entities) + i for i, h in enumerate(hubs)}
    n = len(entities) + len(hubs)
    g = ig.Graph(n=n, edges=[(e_idx[e], h_idx[h]) for h, e in pairs], directed=False)
    g.es["weight"] = [1.0] * len(pairs)
    comm = g.community_multilevel(weights=g.es["weight"])
    return {e: int(comm.membership[e_idx[e]]) for e in entities}


def run_case_hysc_planted(edges, truth, k, seed):
    """HySC planted positive control (G1): ARI vs planted truth on kept incidence.

    Mirrors run_case_bip's truth mapping (entities are named "n<id>"); banks
    the G1 record at the gate scale (12,023 incidences). HySC returns
    {entity: {block, ...}} — ARI-comparable. core_periphery is out of scope
    (continuous coreness, not a partition).
    """
    inc = incidence_dict(edges)
    kept, giants, singletons = _exclude_degenerate(inc, allow_giant=False)
    from helpers.graph.hyper_hysc import fit_hysc

    t0 = time.perf_counter()
    fit = fit_hysc(kept, k=k, seed=seed)
    t_hysc = time.perf_counter() - t0

    n_inc = sum(len(m) for m in kept.values())
    n_entities = len({m for members in kept.values() for m in members})
    common = sorted(set(fit.keys()))
    ari_hysc_truth = None
    if len(common) >= 2:
        tv = [truth[int(c[1:])] for c in common]
        ari_hysc_truth = float(
            adjusted_rand_score(tv, [fit[c]["block"] for c in common])
        )
    n_blocks = len({int(fit[c]["block"]) for c in common})
    return {
        "n_incidences": n_inc,
        "n_entities": n_entities,
        "n_hyperedges": len(kept),
        "t_hysc_fit_s": round(t_hysc, 3),
        "ari_hysc_truth": ari_hysc_truth,
        "n_blocks": n_blocks,
        "nodes_common": len(common),
        "k": k,
        "seed": seed,
        "g1_pass": ari_hysc_truth is not None and ari_hysc_truth >= 0.60,
    }


def run_case_bip(edges, truth, k, seed):
    """Both incidence-native legs vs the projection baseline; ARI vs truth and vs each other."""
    import duckdb

    con = duckdb.connect(**memory_cap_config())
    try:
        try:
            con.execute("INSTALL onager")
        except duckdb.Error:
            pass
        con.execute("LOAD onager")

        inc = incidence_dict(edges)
        kept, giants, singletons = _exclude_degenerate(inc, allow_giant=False)
        t0 = time.perf_counter()
        fit = fit_communities(kept, k=k, seed=seed, n_iter=30)
        t_hgx = time.perf_counter() - t0

        kept_pairs = []
        for h, members in kept.items():
            for m in members:
                kept_pairs.append((h[1:], m))
        t0 = time.perf_counter()
        bip_comm = bipartite_louvain_pairs(kept_pairs, seed=seed)
        t_bip = time.perf_counter() - t0

        t_proj, n_dy = projection_dyads(
            con, [tuple(sorted(int(m[1:]) for m in members)) for members in kept.values()]
        )
        t0 = time.perf_counter()
        proj_comm = onager_louvain(con, seed=seed)
        t_louvain = time.perf_counter() - t0

        n_inc = sum(len(m) for m in kept.values())
        n_entities = len({m for members in kept.values() for m in members})
        named_proj = {f"n{k}": c for k, c in proj_comm.items()}
        common = sorted(set(fit.keys()) & set(named_proj.keys()) & set(bip_comm.keys()))
        ari = {}
        if len(common) < 2:
            ari = {
                "method_proj": None,
                "method_bip": None,
                "proj_truth": None,
                "bip_truth": None,
                "hgx_truth": None,
                "proj_bip": None,
                "proj_hgx": None,
                "bip_hgx": None,
            }
        else:
            tv = [truth[int(c[1:])] for c in common]
            pv = [named_proj[c] for c in common]
            bv = [bip_comm[c] for c in common]
            hv = [fit[c]["block"] for c in common]
            ari = {
                "method_proj": float(adjusted_rand_score(tv, pv)),
                "method_bip": float(adjusted_rand_score(tv, bv)),
                "proj_truth": float(adjusted_rand_score(tv, pv)),
                "bip_truth": float(adjusted_rand_score(tv, bv)),
                "hgx_truth": float(adjusted_rand_score(tv, hv)),
                "proj_bip": float(adjusted_rand_score(pv, bv)),
                "proj_hgx": float(adjusted_rand_score(pv, hv)),
                "bip_hgx": float(adjusted_rand_score(bv, hv)),
            }
        blowup = round(n_dy / max(1, n_inc), 1)
        return {
            "n_incidences": n_inc,
            "n_entities": n_entities,
            "n_hyperedges": len(kept),
            "n_dyads": n_dy,
            "blowup_x": blowup,
            "t_projection_s": round(t_proj, 3),
            "t_onager_louvain_s": round(t_louvain, 3),
            "t_bip_louvain_s": round(t_bip, 3),
            "t_hgx_fit_s": round(t_hgx, 3),
            "ari": ari,
            "nodes_common": len(common),
            "k": k,
            "seed": seed,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Live-family variant (G2/G3 gate — pending.md:832-857)
# ---------------------------------------------------------------------------
# The planted cases above bank G1 (ARI vs planted truth >= 0.60). The live
# variant banks G2 (second-opinion ARI >= 0.15 vs the incumbent
# bipartite_louvain_community over the common node set on the real
# DEFAULT_SOURCES families) and G3 (seed stability 42->43 ARI >= 0.80 with
# block count within +/-25% of the incumbent). Candidate is HySC by default
# (returns block labels, ARI-comparable); core_periphery returns a continuous
# coreness score and is not ARI-comparable, so it is out of scope here.


def _live_incidence(sources):
    """Live h_incidence as {edge_type:label: [members]} via the canonical loader.

    Returns None when the star store is absent (pristine clone) — the live
    variant SKIPs cleanly, never crashes."""
    from helpers.graph import hyper_arrow as ha

    n = ha.store_rowcount(list(sources))
    if not n:
        return None
    tbl = ha.load_incidence_arrow(list(sources), source="live")
    return ha.incidence_dict(tbl)


def _candidate_blocks(incidence, *, candidate, k, seed):
    """Run the candidate lane over the live incidence; return {entity: block_id}.

    HySC returns {entity: {block, ...}} (ARI-comparable). core_periphery returns
    a continuous score and is rejected here — G2/G3 need a partition."""
    kept, _giants, _singles = _exclude_degenerate(incidence, allow_giant=False)
    if candidate == "hysc":
        from helpers.graph.hyper_hysc import fit_hysc

        fit = fit_hysc(kept, k=k, seed=seed)
        return {e: int(p["block"]) for e, p in fit.items()}
    msg = f"live candidate must be 'hysc' (ARI-comparable), got {candidate!r}"
    raise ValueError(msg)


def _incumbent_blocks(incidence, *, seed):
    """Incumbent bipartite_louvain_community over the same incidence."""
    from helpers.graph.bipartite_communities import bipartite_louvain_communities

    kept, _giants, _singles = _exclude_degenerate(incidence, allow_giant=False)
    pairs = [(f"h{i}", m) for i, members in enumerate(kept.values()) for m in members]
    return bipartite_louvain_communities(pairs, seed=seed)


def run_case_live(*, sources=LIVE_DEFAULT_SOURCES, candidate="hysc", k=8, seed=42):
    """G2 (second-opinion ARI vs incumbent) + G3 (seed 42->43 stability).

    Banks to bench_data/hyper_community_probe/live_<ts>.json. Returns the row
    dict; SKIPs (returns {"skip": reason}) when the star store is absent."""
    incidence = _live_incidence(sources)
    if incidence is None:
        return {"skip": "h_incidence absent (star store not built)"}

    t0 = time.perf_counter()
    inc_comm = _incumbent_blocks(incidence, seed=seed)
    t_inc = time.perf_counter() - t0

    t0 = time.perf_counter()
    cand_comm = _candidate_blocks(incidence, candidate=candidate, k=k, seed=seed)
    t_cand = time.perf_counter() - t0

    # G3: seed stability — rerun candidate at seed+1
    t0 = time.perf_counter()
    cand_comm_s2 = _candidate_blocks(incidence, candidate=candidate, k=k, seed=seed + 1)
    t_cand_s2 = time.perf_counter() - t0

    common = sorted(set(inc_comm) & set(cand_comm))
    common_s2 = sorted(set(inc_comm) & set(cand_comm_s2))
    ari_g2 = ari_g3 = None
    if len(common) >= 2:
        ari_g2 = float(
            adjusted_rand_score(
                [inc_comm[c] for c in common],
                [cand_comm[c] for c in common],
            )
        )
    if len(common_s2) >= 2:
        ari_g3 = float(
            adjusted_rand_score(
                [cand_comm[c] for c in common_s2],
                [cand_comm_s2[c] for c in common_s2],
            )
        )

    n_inc_blocks = len(set(inc_comm.values()))
    n_cand_blocks = len(set(cand_comm.values()))
    n_cand_blocks_s2 = len(set(cand_comm_s2.values()))
    block_ratio = round(n_cand_blocks / max(1, n_inc_blocks), 3)
    block_ratio_s2 = round(n_cand_blocks_s2 / max(1, n_inc_blocks), 3)

    return {
        "sources": list(sources),
        "candidate": candidate,
        "n_incidences": sum(len(m) for m in incidence.values()),
        "n_entities": len({m for members in incidence.values() for m in members}),
        "n_hyperedges": len(incidence),
        "t_incumbent_s": round(t_inc, 3),
        "t_candidate_s": round(t_cand, 3),
        "t_candidate_s2_s": round(t_cand_s2, 3),
        "ari_g2_vs_incumbent": ari_g2,
        "ari_g3_seed_stability": ari_g3,
        "n_incumbent_blocks": n_inc_blocks,
        "n_candidate_blocks": n_cand_blocks,
        "n_candidate_blocks_s2": n_cand_blocks_s2,
        "block_ratio": block_ratio,
        "block_ratio_s2": block_ratio_s2,
        "nodes_common": len(common),
        "k": k,
        "seed": seed,
        "g2_pass": ari_g2 is not None and ari_g2 >= 0.15,
        "g3_pass": (
            ari_g3 is not None
            and ari_g3 >= 0.80
            and abs(block_ratio - 1.0) <= 0.25
            and abs(block_ratio_s2 - 1.0) <= 0.25
        ),
    }


def _live_cli(argv=None):
    p = argparse.ArgumentParser(description="Live-family G2/G3 gate probe")
    p.add_argument("--sources", default=",".join(LIVE_DEFAULT_SOURCES))
    p.add_argument("--candidate", default="hysc", choices=["hysc"])
    p.add_argument("--k", type=int, default=8)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    row = run_case_live(sources=sources, candidate=args.candidate, k=args.k, seed=args.seed)

    out_dir = Path("bench_data/hyper_community_probe")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"live_{ts}.json"
    out_path.write_text(json.dumps(row, indent=2) + "\n")

    if args.json:
        print(json.dumps(row))
    else:
        if "skip" in row:
            print(f"SKIP: {row['skip']}")
        else:
            print("  ".join(f"{k}={v}" for k, v in row.items()))
        print(f"banked -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
