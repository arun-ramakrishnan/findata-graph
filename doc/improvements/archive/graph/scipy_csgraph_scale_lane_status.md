---
title: "SciPy csgraph scale-lane status — A–E recorded, only T5 (reverse_cuthill_mckee) open"
status: executed
filed: "2026-12-05"
executed: "2026-12-06"
completed_md: "608"
area: "doc/local/evaluations/graph_layer.md, doc/improvements/archive/graph/scipy_csgraph_scale_lanes.md, doc/improvements/archive/graph/scipy_minimum_spanning_tree.md, doc/improvements/archive/graph/maximum_bipartite_matching_wiring.md, helpers/graph/{l1_mst,scipy_matching,a2_candidates}.py"
---

# SciPy csgraph scale-lane status — A–E recorded, only T5 (reverse_cuthill_mckee) open

**Date:** 2026-12-05 · **Status:** PROPOSED ·
**Area:** `doc/local/evaluations/graph_layer.md` trial table (SciPy csgraph extras, §"SciPy csgraph extras — scale trials"), the four landed SciPy csgraph lanes, and the parked T5.

## 1. Motivation

The operator asked to look for items to unlock (not to re-derive "model ident").
The `doc/local/evaluations/graph_layer.md` table ("SciPy csgraph extras — scale trials") numbers six
candidate scipy csgraph publics on the grown graph (21,474 ex-index nodes, 57,589 edges,
33,518 undirected deduped, 105 components). This proposal records the A–E status after the
`scipy_csgraph_scale_lanes` arc (completed.md #393) and its follow-ups, so the tracker
stops re-offering landed lanes and shows the one genuinely open item.

## 2. Evidence (from the trial table + landed arcs)

| # | item | verdict | landed? | evidence |
|---|---|---|---|---|
| A | T1 `minimum_spanning_tree` | unlocked | **yes** | `helpers/graph/l1_mst.py`, `make graph-mst`; completed.md #274 (scipy_minimum_spanning_tree), verified: 21,369 forest edges, 105 components, 0.002 s |
| B | T2 `maximum_bipartite_matching` | unlocked | **yes** | `helpers/graph/scipy_matching.py`, `make graph-matching`; completed.md #459 (maximum_bipartite_matching_wiring), verified: 958/8817 = 10.87% coverage |
| C | T3 `min_weight_full_bipartite_matching` | unlocked (2026-12-08) | **yes** | `s3_assign_primary` + `s3_assign_primary_sector` (`helpers/graph/scipy_matching.py`, `assign-primary` / `assign-primary-sector` CLI). The per-sector cut IS the covering projection the row was conditional on; after the 29 note-less targets were labelled (`helpers/misc/backfill_sector_labels.py`, 2026-12-08) live per-sector = **177/177 assigned, 0 excluded, 32 sectors** (raw contrast 175/177, 2 Hall exclusions) |
| D | T5 `reverse_cuthill_mckee` | parked | **no** | 3.4 ms, bandwidth 21,458 → 14,134 (1.52×); "parked — modest tightening, no dense-materialization consumer to feed; re-open if a dense/banded lane appears". RCM use-case hunt (2026-12-05): only banded/profile consumers benefit; none exist. Katz `spsolve` fill-in measured n=33,589: COLAMD 2,402,694 nnz/0.709 s beats RCM 4,402,456 nnz/1.012 s (NATURAL 152,642,320/259 s). scipy default already COLAMD → no consumer. |
| E | T6 A² link-prediction kernel | feasible at scale | **yes** | `helpers/graph/a2_candidates.py` (S4 of scipy_csgraph_scale_lanes + mojo_a2_kernel_scaling resolution: numpy-first wins); verified 347,302 candidate pairs in 5.7 ms |

T4 `structural_rank` was judged "not worth a lane" (restates T2) and is out of scope.

## 3. Design

- A, B, C, E stay as-is: they are wired lanes with their own Make targets and acceptance
  records. No new wiring.
- D has no lane, no consumer, no proposal file, and no record in any index. It stays
  parked. Per the lane doctrine (do not build ahead of a consumer), no implementation is
  proposed for D unless a dense/banded consumer appears.
- The only action this proposal forces: none in code. It is a status record so the
  "any other scaling problems we can attack" ask does not re-surface A–E.

## 4. Acceptance criteria

1. This proposal exists in `doc/improvements/proposals/` and is indexed by `master_query "scipy csgraph scale-lane status"`.
2. `doc/local/evaluations/graph_layer.md` T1/T2/T3/T6 rows are annotated "landed" (A–E) and T5 keeps "parked".
3. No code changes; `make qa` unaffected.

## 5. Risks

None: no behavior change.

## 6. Non-goals

T4 (not worth a lane), D implementation (parked by doctrine), routing A² candidates into
derive lanes (blocked behind the human-triage throughput gate).
