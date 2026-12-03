---
title: "Repo-native core-periphery MLE port + consumer wiring"
status: executed
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: "598"
area: "graph"
slices:
  - id: S1
    title: "Port HGX core-periphery MLE to repo-native numpy (O(1) swap delta)"
    status: executed
    executed: "2026-12-03"
  - id: S2
    title: "Lane wiring: never-block precheck + scalar value payload"
    status: executed
    executed: "2026-12-03"
  - id: S3
    title: "Consumer wiring: app allowlist + recompute-hyper + maint TIER2 step"
    status: executed
    executed: "2026-12-03"
  - id: S4
    title: "Teeth tests + HGX parity + timing ledger"
    status: executed
    executed: "2026-12-03"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Repo-native core-periphery MLE port + consumer wiring

**Date:** 2026-12-03 · **Status:** EXECUTED — ARCHIVED 2026-12-03
(completed.md #598; live `--apply` done 2026-12-03, 1,233 rows). S1–S4 executed 2026-12-03 on the
tree; archival waits for the gate arc) ·
**Area:** `helpers/graph/hyper_core_periphery.py`, `helpers/graph/core_periphery_mle.py`,
`app.py`, `Makefile`, `helpers/maintenance/maint.py`

## 1. Background

`helpers/graph/hyper_core_periphery.py` had stood as a RECORDED PROBE since
2026-11-20 (harvest_promotions_and_census_writeup S2b): unwired by design — no
make target, no test, zero importers outside `doc/`. The 2026-12-03 hotspot
hunt (graph hotspot profiling, read-only over the live store) found it is the
only multi-second wall left in the hypergraph lane family: everything else
(hyper_predict, semantic_clusters, hyper_spectral, the dyadic dispatch
metrics) is sub-second.

The cost is the upstream algorithm, not the data shape. `hypergraphx`
`communities/core_periphery/model.py` implements the core-periphery model of
<https://arxiv.org/pdf/2202.12769.pdf> as `N_ITER` sweeps of a label-switching
hill climb, and each of the `N_nodes * 10` switch attempts per sweep walks the
full adjacency of both endpoints in pure Python (`aggregate_local_core_values`
re-sums every member of every incident edge, four times per attempt).

Operator directive (2026-12-03): port the algorithm, find a consumer, and
write the wires (test / make / importers).

## 2. Profile ledger — baseline (upstream HGX, live store, read-only)

Machine: this workstation (Intel HD 530 iGPU irrelevant — pure CPU numpy +
Python). Scope: `DEFAULT_SOURCES = sector,theme,industry`; 174 hyperedges
loaded, 152 kept after the degeneracy guard (22 singletons dropped, 0 giants),
1,233 nodes. Source: the 2026-12-03 profiling run
(`/mnt/data/tmp/profile_graph_hotspots.py`, `profile_more.py`).

| Measurement | Value |
|---|---|
| `fit_core_periphery` n_iter=50 | 22.16 s |
| `fit_core_periphery` n_iter=100 | 45.39 s |
| `fit_core_periphery` n_iter=200 | 92.83–93.55 s |
| Scaling | linear, ≈0.465 s / iteration |
| n_iter=1000 (lane default), extrapolated | ≈465 s |
| greedy_start=True vs False @ n_iter=50 | 20.69 s vs 22.51 s |
| top coreness / nodes ≥0.5 | 1.0 / ≈780–787 of 1,233 |
| earlier smoke (#549, sector, n_iter=50) | 1,225 nodes in 14.8 s |

Everything else measured in the same sweep, for contrast: `hyper_predict`
jaccard 0.003–0.016 s per family; candidate generation 0.053–0.117 s;
`stationary_pi` 0.038–0.277 s; `semantic_clusters.fit` 0.256 s (1,213×512,
k=42); `hyper_spectral` load + laplacians 0.598 s; `algorithms.compute`
pagerank 0.147 s, the rest 0.027–0.302 s.

## 3. Mechanism — the port (`helpers/graph/core_periphery_mle.py`)

A repo-native reimplementation with no `hypergraphx` import. Same model, same
objective, same acceptance rule, same RNG call sequence as upstream:

- `a, b ~ U(0,1)` via `np.random.default_rng(seed).uniform(0, 1)` — two scalar
  draws per sweep, in upstream order (`sample_params`).
- initial permutation via `random.Random(seed)` — `shuffle` per sweep, or the
  degree-ascending order when `greedy_start` (`sort_by_degree` ties on node id).
- `pyrand.sample(range(N), 2)` per switch attempt — `NUM_SWITCH = N * 10`.
- transition function is the piecewise-linear coreness profile over ranks
  `1..N` with breakpoint `floor(b * N)`; vectorised with `np.where`, guarded
  for `floor(b * N) == 0` (upstream only avoids the zero denominator because
  no rank satisfies `i <= 0`). Bitwise equal to the scalar transcription over
  2,017 (N, a, b) cases, `floor(b·N) = 0` included.
- accumulation `cs[node] += local_core_values[order[node]] * R`, normalised by
  the maximum at the end — identical.
- node relabelling mirrors upstream's `_edge_list` (insertion-ordered dict
  keyed by the name-sorted member tuple, first-seen ids): duplicate member
  sets collapse, member order inside an edge is irrelevant.

**What changes is the switch delta.** Upstream recomputes the incident-edge
terms of both endpoints by looping; the delta is available in closed form. With
`S_v = Σ_{e ∋ v} w_e / |e|` precomputed once, swapping the ranks of `i` and
`j` changes the objective by

```text
Δ = (S_i − S_j) · (local[order[j]] − local[order[i]])
```

because an edge containing exactly one of the two endpoints moves by
`w_e/|e| · (l_other − l_self)`, and an edge containing both cancels (upstream
subtracts and re-adds it twice, net zero). Accept when `Δ >= 0` (upstream
rejects only `new_R < R`, so ties are accepted and `R` is carried), reject
otherwise. The hot loop becomes O(1) pure-Python floats — no adjacency walk,
no per-edge member sums. The initial `R` is a degree-vector dot product
(`R = Σ_v deg(v) · local[order[v]]`, the plain member sum).

**One upstream quirk is replicated, not fixed:** each sweep seeds `R` with the
plain member sum (no weight factor) and then moves it only by `/ |e|`-weighted
switch deltas. It does not change which swaps are accepted (the acceptance
test compares `R` against a `new_R` built the same way), but `cs` accumulates
that mixed quantity, so the port keeps it.

**Determinism and parity (measured, S4).** The RNG call sequence is unchanged,
so for a fixed seed the sweep parameters and the proposed switch pairs are
exactly upstream's. Where both endpoints have distinct `S`, the accept/reject
decision is exact in both implementations:

- *Tie-free graphs reproduce upstream exactly* — max abs diff < 1e-9 over
  seeds 0/1/42 × greedy on/off (`test_exact_on_a_tie_free_hypergraph`).
- *Exact ties are the one divergence.* `Δ == 0` ⇔ `S_i == S_j`. Upstream
  evaluates `new_R < R` on a subtract/add chain over different edge sets, so
  on a tie the sign of its rounding noise decides; the port accepts per the
  stated rule. The first toy-parity run showed it plainly: 360 cases, 316
  differing > 1e-9, worst abs 0.4615 — and a per-swap instrumented run of
  upstream's own primitives found **every** decision mismatch at `|Δ| == 0.0`
  exactly, while on accepted swaps upstream's `new_R − R` matched the
  closed-form `Δ` to ≤ 5.68e-16 relative (0 mismatches on the 0-tie case).
- *Tie-heavy graphs therefore diverge per seed, inside the seed-to-seed
  band* — the live store has only 399 distinct `S` over 1,233 nodes:

| toy (n nodes / e edges), n_iter=50 | distinct S | up s42 ~ up s43 | port s42 ~ port s43 | up s42 ~ port s42 | up s43 ~ port s43 |
|---|---|---|---|---|---|
| 60 / 40 | 30 | 0.9940 | 0.9930 | 0.9964 | 0.9971 |
| 80 / 60 | 34 | 0.9932 | 0.9942 | 0.9972 | 0.9986 |
| 120 / 80 | 82 | 0.9945 | 0.9940 | 0.9994 | 0.9992 |
| 30 / 20 | 14 | 0.9887 | 0.9861 | 0.9939 | 0.9991 |

  (Spearman over node scores; fixtures drawn from `random.Random(7)`.)

- *Planted core is recovered*: 3 core nodes in all 30 edges + one periphery
  node per edge, seed 42, n_iter=50 — port core `[0.998, 0.987, 1.0]` vs
  periphery max 0.6227; upstream core `[0.987, 0.982, 1.0]` vs 0.6335. At
  n_iter=20 port min-core 0.947 vs periphery max 0.6581; at n_iter=200
  0.994 vs 0.6220.

The lane is seeded (default 42) and `n_iter` is pinned in the payload, so the
maint byte-stable / zero-snapshot-churn contract holds: same seed, same rows.

## 4. Consumer and wiring (as landed)

- **Consumer**: `/api/graph/metrics/core_periphery` — a graded per-node
  coreness in [0,1] that no other seat produces (hy-MMSBM / HySC /
  HypergraphMT emit block labels; this is a ranking). Served by the existing
  scalar branch (`$.value`), ranked `top=N`; `seed` / `n_iter` ride along and
  are ignored by the branch (`test_core_periphery_scalar_served_with_fit_keys_ignored`).
- **Payload**: the lane's stored value moves from `{"coreness": x, ...}` to
  the scalar contract `{"value": x, "seed": n, "n_iter": n}`. The metric was
  never applied in production (unwired probe — live `graph_analytics` census
  2026-12-03: 21 metrics, 0 `core_periphery` rows), so there is no stored
  population to migrate.
- **Lane** (`helpers/graph/hyper_core_periphery.py`): fits through the port,
  no `hypergraphx` import left; never-block `store_rowcount` precheck
  mirroring `hyper_communities` (absent store / no rows → `skipping`,
  return 0); degeneracy guard unchanged (singletons < 2 and giants > 25%
  dropped, guard-exhausted → clean skip); `--apply` writes through
  `algorithms.write_analytics(..., replace_population=True)`.
- **Make**: `make recompute-hyper` gains `hyper_core_periphery.py --apply`.
- **Maint**: TIER2 step `hyper-core-periphery (core-periphery MLE →
  graph_analytics)` after `hyper-centralities`, before the tail snapshot —
  same never-block posture as the other HGX lanes (genuine compute errors
  still fail loudly). TIER2 is now 21 steps.
- **Importers / census**: `app.py` `_SCALAR_GRAPH_METRICS` allowlist +
  endpoint docstring; `doc/design/db_schema.md` `graph_analytics` census
  (22nd metric, 6 hyper company-only); `doc/design/graph_design.md` §5.6;
  `doc/procedures/maintenance.md` TIER2 prose.
- **Tests** (104 collected across the five files, all passing):
  - `tests/test_core_periphery_port.py` (17, new) — transition profile,
    input contract, planted core, upstream parity, lane payload shape.
  - `tests/test_hyper_wiring.py` (+7 → 15) — `TestCorePeripheryLane`: skip
    paths (absent tables / missing db / empty store / guard-exhausted),
    dry-run writes nothing, apply idempotent + `computed_at` never restamped,
    seed / n_iter flags reach the payload.
  - `tests/test_api_graph_metrics.py` (+1 → 22), `tests/test_maint.py`
    (TIER2 count 20 → 21 + order), `tests/test_integration_maint_chain.py`
    (chain shim / SHIM map / pinned script list).
- **Not done here**: the live `--apply`. `graph_analytics.core_periphery`
  rows land on the next `make recompute-hyper` or maint-full run.

## 5. Timing ledger — port vs upstream (live store, read-only)

Same session, same 152 kept hyperedges / 1,233 nodes, seed 42 unless noted.

| Measurement | Port | Upstream | Speed-up |
|---|---|---|---|
| n_iter=50, seed 42 | 1.09 s | 25.38 s | 23.3× |
| n_iter=50, seed 43 | 1.11 s | 24.96 s | 22.5× |
| n_iter=50, seed 42 (vs §2 baseline) | 1.09 s | 22.16 s | 20.3× |
| n_iter=200, seed 42 | 4.80 s | 92.83–93.55 s | 19.3–19.5× |
| n_iter=1000, seed 42 (lane default) | 20.74 s | ≈465 s (extrapolated) | ≈22× |
| per iteration | ≈0.021 s | ≈0.44–0.51 s | — |

Lane end-to-end through the real CLI, production defaults
(`python3 helpers/graph/hyper_core_periphery.py`, dry-run, 2026-12-03):
`fit: 1233 nodes in 19.35s`, process wall 20.09 s, 793 / 1,233 nodes ≥ 0.5.

Toy speed, 1,233 nodes / 152 edges, n_iter=5: upstream 4.37 s, port 0.10 s.

Output agreement on the live store (Spearman over the 1,233 node scores):

| Pair | ρ |
|---|---|
| upstream s42 ~ upstream s43 (seed-to-seed band) | 0.9932 |
| port s42 ~ port s43 | 0.9932 |
| upstream s42 ~ port s42 | 0.9982 |
| upstream s43 ~ port s43 | 0.9979 |
| port n_iter=200 ~ port n_iter=1000 (s42) | 0.9992 |
| port n_iter=1000 s42 ~ upstream n_iter=50 s42 | 0.9951 |

| Run | nodes ≥0.5 | median | top-50 overlap with upstream n_iter=50 s42 |
|---|---|---|---|
| upstream n_iter=50 s42 | 787 | 0.6319 | — |
| upstream n_iter=50 s43 | 837 | 0.6677 | 35 / 50 |
| port n_iter=50 s42 | 789 | 0.6311 | 46 / 50 |
| port n_iter=50 s43 | 836 | 0.6678 | 36 / 50 |
| port n_iter=200 s42 | 783 | 0.6265 | 41 / 50 |
| port n_iter=1000 s42 | 793 | 0.6399 | 41 / 50 |

Reading: same-seed port vs upstream (0.998) sits above the upstream
seed-to-seed band (0.993), and the port tracks its own seed exactly the way
upstream does (port s42 ~ port s43 = 0.9932 = upstream s42 ~ upstream s43;
the ≥0.5 census repeats the seed signature 789/836 vs 787/837).

Scratch evidence scripts (not committed): `/mnt/data/tmp/cp_parity.py`
(transition, toy parity, determinism, toy speed), `cp_diag.py` (per-swap
instrumented upstream loop vs closed form), `cp_live.py` (live parity +
timing), `cp_toy_rank.py` (tie-heavy toy ranks + planted core).

## 6. Slices

- **S1 — Port** (`helpers/graph/core_periphery_mle.py`) — executed.
  `core_periphery_mle(incidence, *, seed=42, n_iter=1000, greedy_start=False)
  -> dict[str, float]`. Unweighted (weights 1), duplicate member sets collapse
  as upstream's edge set does, `N >= 2` and non-empty incidence enforced with
  `ValueError`.
- **S2 — Lane wiring** (`helpers/graph/hyper_core_periphery.py`) — executed.
  Fit call goes to the port (no `hypergraphx` import left in this lane);
  never-block `store_rowcount` precheck; scalar payload.
- **S3 — Consumer wiring** — executed. `app.py` allowlist + endpoint
  docstring, `Makefile` `recompute-hyper`, `maint.py` TIER2 step, with the
  pinned step census/order tests and the integration-chain shim updated.
- **S4 — Tests + ledger** — executed. `tests/test_core_periphery_port.py`
  (transition vector vs scalar reference incl. `floor(b·N)=0`, determinism,
  planted-core ranking, exact parity on a tie-free hypergraph, rank-level
  parity on a tie-heavy one, input guards) and the wiring teeth in
  `tests/test_hyper_wiring.py`. Port timings and parity in §3 / §5.

## 7. Risks and non-goals

- Near-degenerate output on the partition families (≈780–790 of 1,233 nodes
  ≥0.5) is a property of the model on same-sector co-membership hyperedges,
  not of the port; the ranking is the product, the absolute level is not.
- Tie behaviour differs from upstream by design (§3): on an exact tie the
  port accepts (the `Δ` product has an exactly-zero factor), upstream follows
  its rounding noise. Where ties occur the result is one member of the
  seed-to-seed ensemble, not a bias. The live store is tie-heavy (399
  distinct `S` over 1,233 nodes), so its rows are reproducible for a pinned
  seed + `n_iter`, not bit-equal to upstream's.
- Cost per maint run at the lane default: ≈20 s (was ≈465 s if it had been
  wired to upstream).
- No weighted-edge support added (the incidence store is unweighted).
- The other HGX lanes (`hyper_communities`, `hyper_centralities`) keep their
  upstream calls — this proposal does not touch them.
- No eval-gate bullet: `graph_analytics` is a derived cache and the new metric
  is additive (no roster / crosswalk / extractor semantics change).

## 8. Follow-ups (not part of this proposal)

- `doc/improvements/proposals/hyper_cli_gate_adoption.md` — CLI- and
  gate-run-first adoption of the hyper lanes (shared k≥3 filter, gate
  steps, `company_query` consumer, freshness pin).
- `doc/local/evaluations/polyadic_adoption_assessment.md` — the wider
  read-only examination this grew out of.
