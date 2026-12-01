#!/usr/bin/env python3
"""HySC (hypergraph spectral clustering) community fit (HGX unlock-shelf).

Folded into `hyper_communities` as the consumer arc call site (2026-12-01)
— per the shelf note "prefer folding the invocation under hyper_communities
over keeping a standalone lane". This module now ONLY ships the fit function
and the gate-validated config; the CLI/apply wiring lives in
`hyper_communities._cli`, which fits ``hysc_community`` alongside
``hypermmsbm_community`` on the same filtered incidence.

Consumer-arc gate record (banked in bench_data/hyper_community_probe/; all
three gates pass at HYSC_K/HYSC_SEED):
  G1 planted ARI vs truth: 0.852 @12,050 inc (k=12), 0.822 @12,060 inc
      (k=24), 0.744 @3,018 inc (k=8) — threshold >=0.60.
  G2 live second-opinion ARI vs incumbent bipartite_louvain_community:
      0.536 (k=24, seed=42) — threshold >=0.15.
  G3 seed stability 42->43: ARI 0.994, block ratio 1.0 — thresholds
      >=0.80 / within ±25%.
"""

from __future__ import annotations

import warnings

# Gate-validated config (consumer arc; see module docstring). The folded
# invocation in hyper_communities._cli uses exactly these — never the CLI's
# user-supplied k/seed, so the served hysc_community population always
# matches the banked gate record.
HYSC_K = 24
HYSC_SEED = 42

METRIC = "hysc_community"


def _require_hgx():
    """Import HypergraphX lazily (keeps collection working without it)."""
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=SyntaxWarning)
            from hypergraphx import Hypergraph
            from hypergraphx.communities.hy_sc.model import HySC
    except ImportError as exc:  # pragma: no cover - depends on env
        raise ImportError(
            "hypergraphx is not installed in this interpreter "
            "(pyproject dependency since hypergraph_incidence_hyx)."
        ) from exc
    return Hypergraph, HySC


def fit_hysc(incidence, *, k, seed=42):
    """Fit HySC; return ``{entity: {block, memberships, k, seed}}``.

    ``incidence`` must already be filtered by the caller's degeneracy guard
    (hyper_communities._exclude_degenerate). ``model.fit`` returns the soft
    membership matrix u; argmax gives the block label. Deterministic for a
    fixed seed.
    """
    Hypergraph, HySC = _require_hgx()
    hg = Hypergraph(edge_list=[tuple(members) for members in incidence.values()])
    model = HySC(seed=seed)
    u = model.fit(hg, K=k)
    node2id = hg.get_mapping()._to_int
    id2node = {v: name for name, v in node2id.items()}
    out: dict[str, dict] = {}
    for i in range(u.shape[0]):
        name = id2node[i]
        row = u[i]
        out[name] = {
            "block": int(row.argmax()),
            "memberships": {str(b): round(float(row[b]), 4) for b in range(u.shape[1])},
            "k": k,
            "seed": seed,
        }
    return out
