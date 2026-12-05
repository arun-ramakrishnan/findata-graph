#!/usr/bin/env python3
"""Core-periphery lane (HGX unlock-shelf #2), repo-native port.

Per-node coreness in [0,1] from the core-periphery MLE of
https://arxiv.org/pdf/2202.12769.pdf — a graded signal no other seat
produces (MMSBM/HySC/HypergraphMT emit blocks; this emits a coreness
score).

Standing (2026-12-03, hyper_core_periphery_port S2): WIRED. The fit is
the repo-native port ``helpers.graph.core_periphery_mle`` — same model,
objective, acceptance rule and RNG call sequence as upstream
``hypergraphx``, with a closed-form switch delta (≈0.021 s per iteration
on the live store vs ≈0.47–0.50 s upstream). Consumers: ``make
recompute-hyper``, maint-full TIER2 (after hyper-centralities, before
the snapshot) and ``/api/graph/metrics/core_periphery``. Before this it
was a RECORDED PROBE (2026-11-20 → 2026-12-03): unwired, run by hand.

    python3 helpers/graph/hyper_core_periphery.py            # dry-run
    python3 helpers/graph/hyper_core_periphery.py --apply    # metric core_periphery
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import argparse  # noqa: E402
from helpers.graph import hyper_arrow as ha  # noqa: E402
from helpers.graph.core_periphery_mle import (  # noqa: E402
    DEFAULT_N_ITER,
    DEFAULT_SEED,
    core_periphery_mle,
)
from helpers.graph.hyper_communities import FULL_SOURCES  # noqa: E402

DEFAULT_SOURCES = FULL_SOURCES  # D21 full universe (measured 305 s, 2026-12-06)
METRIC = "core_periphery"
_LANE = "[hyper-core-periphery]"


def _exclude_degenerate(incidence, allow_giant=False, max_frac=0.25):
    n_nodes = len({m for members in incidence.values() for m in members})
    threshold = max(2.0, max_frac * n_nodes)
    kept = {}
    giants = []
    singles = []
    for label, members in incidence.items():
        if len(members) < 2:
            singles.append(label)
        elif len(members) > threshold and not allow_giant:
            giants.append(label)
        else:
            kept[label] = members
    return kept, giants, singles


def fit_core_periphery(incidence, seed=DEFAULT_SEED, n_iter=DEFAULT_N_ITER, greedy_start=False):
    """``{node: {"value": coreness in [0,1], "seed", "n_iter"}}``.

    ``value`` is the scalar key the ``/api/graph/metrics`` scalar branch
    reads (same shape as the ``hyper_centralities`` lanes).
    """
    scores = core_periphery_mle(incidence, seed=seed, n_iter=n_iter, greedy_start=greedy_start)
    return {
        node: {"value": round(float(score), 8), "seed": seed, "n_iter": n_iter}
        for node, score in scores.items()
    }


def _report(memberships):
    lines = ["top-10 coreness:"]
    for node, payload in sorted(memberships.items(), key=lambda kv: (-kv[1]["value"], kv[0]))[:10]:
        lines.append(f"  {payload['value']:.4f}  {node}")
    n_core = sum(1 for v in memberships.values() if v["value"] >= 0.5)
    lines.append(f"nodes with coreness>=0.5: {n_core} / {len(memberships)}")
    return lines


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Core-periphery lane")
    p.add_argument("--sources", default=",".join(DEFAULT_SOURCES))
    p.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p.add_argument("--n-iter", type=int, default=DEFAULT_N_ITER)
    p.add_argument("--greedy-start", action="store_true")
    p.add_argument("--allow-giant", action="store_true")
    p.add_argument(
        "--apply",
        action="store_true",
        help=f"persist per-node coreness to graph_analytics (metric {METRIC}); default: report only",
    )
    p.add_argument(
        "--min-k",
        type=int,
        default=1,
        help="drop hyperedges with fewer than k members (shared set filter; default 1 = keep all)",
    )
    args = p.parse_args(argv)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    # Never-block precheck (hyper_lane_wiring W1): absent store / no rows
    # for the requested sources -> clean skip (maint-full on fresh DBs).
    if not ha.store_rowcount(sources):
        print(
            f"{_LANE} incidence store empty for sources "
            f"({', '.join(sources) or 'none'}) — nothing to compute, skipping"
        )
        return 0
    raw = ha.incidence_dict(ha.load_incidence_arrow(sources))
    raw, n_min_k = ha.set_view(raw, min_k=args.min_k)
    kept, giants, singles = _exclude_degenerate(raw, allow_giant=args.allow_giant)
    if giants:
        print(f"WARNING: excluded {len(giants)} giant hyperedge(s)", file=sys.stderr)
    if not kept:
        print("SKIP: no hyperedges left after the degeneracy guard — nothing to compute")
        return 0
    print(
        f"incidence: {len(raw)} hyperedges, {len(kept)} kept, {len(singles)} singletons dropped"
        + (f", {n_min_k} below --min-k {args.min_k}" if n_min_k else "")
    )
    t0 = time.perf_counter()
    memberships = fit_core_periphery(
        kept, seed=args.seed, n_iter=args.n_iter, greedy_start=args.greedy_start
    )
    print(f"fit: {len(memberships)} nodes in {time.perf_counter() - t0:.2f}s")
    for line in _report(memberships):
        print(line)
    if args.apply:
        from helpers.graph.algorithms import write_analytics

        n = write_analytics(METRIC, memberships, replace_population=True)
        print(f"APPLY: wrote {n} rows (metric {METRIC})")
    else:
        print("DRY-RUN (use --apply to persist)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
