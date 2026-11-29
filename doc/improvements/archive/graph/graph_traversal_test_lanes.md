---
title: "graph: SCC acyclicity pin for the advisory lane, traversal-survey residue parked"
status: "executed"
filed: "2026-11-30"
executed: "2026-11-30"
completed_md: "584"
area: "helpers/graph/query.py, tests/test_graph.py, doc/improvements/archive/graph/graph_lane_unlocks.md"
---

# graph: SCC acyclicity pin for the advisory lane, traversal-survey residue parked

Origin: the follow-up menu after `wall_time_reclaim` (#581) — "graph CTE
lanes + the `graph_lane_unlocks` §5 unmet-trigger sweep". Both halves were
measured on the live store before filing; only one slice survives its own
numbers.

## Evidence

All probes read-only over the quack wire, load1 1.9–2.5,
2026-11-30. `tests/test_graph.py` is module-level `pytest.mark.live`, so
both lanes below bill the advisory leg only (inflated 3–6× by the 4-worker
xdist + parallel jobs; standalone cores are the honest numbers).

- **E1 — the acyclicity test is one pathological call, not seven.**
  `test_every_edge_type_is_acyclic` runs `find_cycles` per edge label; 12
  labels are asserted. Per-call wall: 17–230 ms for every label EXCEPT
  `CoMentionedIn` — **17.75 s** — because `e_dir` carries 12,095 dense
  co-mention rows and the depth-4 walk enumerates them all. One call is
  98% of the test's ~18 s standalone core (44–87 s in the advisory
  reports).
- **E2 — cycle-existence is an SCC question, and SCC agrees with the
  walk.** A directed cycle of any length exists in a type subgraph iff a
  strongly connected component has ≥ 2 members (self-loops are
  schema-forbidden: `graph_edges CHECK (source != target)`). scipy
  `connected_components(connection="strong")` per label over the type's
  edge list: 0.0–35 ms per label (worst: SameGroup, 24,733 edges), i.e.
  **< 0.5 s for all 20 types** against 18 s for the 12 asserted ones.
  Live parity: SCC cyclic ⟺ `find_cycles` non-empty on **12/12 asserted
  labels AND the 5 skipped ones** (SemanticPeer, JvWith, SuppliesTo,
  SubsidiaryOf, SameGroup all correctly cyclic; the skipped labels give
  free positive controls for the equivalence).
- **E3 — the BFS oracle test amortises badly.**
  `test_bfs_matches_cte_oracle`: 6 pairs × 3 hops × 3 labels = 54
  iterations, each a filtered `shortest_path` (SQL lane, 57 ms — the CSR
  fast lane is bypassed by design for labelled queries) plus a
  `_shortest_path_cte` oracle call (150 ms; each call re-materialises the
  walk-edges CTE). Standalone core 10.5 s. A batched oracle (one
  recursive CTE per `(label, hops)` seeded from all 6 sources,
  `arg_min(path, depth)` per `(start, node)`) reaches shape parity 54/54
  but only **8.5 → 6.5 s (1.3×)** — the unfiltered `NoSuchLabel` column's
  enumeration dominates, and batching cannot shrink enumeration.
- **E4 — the §5 register: nothing fired.** Note cosine leg (the LanceDB
  trigger's lane): `note_search_vec` = 19,390 rows × 512 dims, top-10 =
  100 ms cold / 41 ms warm — the trigger is "steady p50 > ~1 s (~5×
  corpus)" ≈ 97k rows; not close. `embed_cache` (the MAX-GEMM/numba
  corpus) grew 179,264 → **259,157** rows since the freeze, but its
  consumers are still single-query brute-force bench probes — no batched
  consumer, and 259k < the numba 500k trigger. Onager extension installed
  from community, no upstream personalisation fix observed; the PPR wrap
  stays gated. U5/U6/HGX/T3/Mojo/duckdb-fts/sqlite-reentry/vss-HNSW:
  consumer/parity/ruling triggers unchanged — no new consumers landed
  since the 2026-10-31 freeze.

## Slices

- **S1 (execute) — SCC acyclicity pin.** New helper in
  `helpers/graph/query.py` beside `find_cycles`:
  `cyclic_components(con, *, edge_label) -> list[list[str]]` — the member
  names of strongly connected components with ≥ 2 nodes in that type's
  `e_dir` subgraph (empty = acyclic; unknown label = empty, mirroring
  `find_cycles`'s contract). scipy is already a graph-layer dependency.
  `find_cycles` itself is untouched (it stays the CLI `cycles`
  diagnostic). The test asserts per label `cyclic_components(...) == []`
  with the first offending component in the assertion message; the
  mixed-type sanity test keeps exercising `find_cycles` so the walk's own
  contract stays pinned. Expected: the lane's live core 18 s → < 1 s.
- **S2 (ride-along, doc-only) — §5 register refresh.** Update two
  "Measured now" cells in
  `doc/improvements/archive/graph/graph_lane_unlocks.md`: the cosine-leg
  row (190 ms @ 179,264 rows → 41–100 ms @ 19,390 note rows, trigger
  untouched) and a dated closest-ever corpus note on the MAX-GEMM/numba
  rows (179k → 259k, consumer still unbatched). No trigger flips.

## Parked (measured, not taken)

- **Batched CTE oracle (E3)** — 1.3× for a second oracle implementation
  (~40 lines of recursive SQL that must keep parity with the naive one).
  The advisory wall re-balances after S1 + #581 S5 (exclusive
  live-invariants); revisit if the oracle test re-enters the top of the
  advisory tail.
- **`test_print_stats_returns_zero` setup (13.8 s standalone)** —
  `longest_chains` is already on the Rust `all_pairs_bfs_stats` kernel
  (4.0 s); the reclaimable part is ~0.9 s of `list.index` /
  `tuple.index` in `stats.py:425` plus the sqlite3-Row emulation tax
  (`db_engine.py:53-76`, 0.52 s). Micro class; fold into a future
  stats arc if one opens.

## Acceptance

- S1: `cyclic_components` unit tests on a synthetic cyclic fixture
  (2-cycle and 3-cycle detected, unknown label → empty) + the live parity
  evidence E2 pinned as a test (per-label `find_cycles` ↔ SCC agreement on
  the small types is cheap; the expensive labels are asserted via SCC
  only). `test_every_edge_type_is_acyclic` goes green in < 5 s standalone;
  `make qa` unaffected (live-marked file). `find_cycles` output unchanged
  for the CLI.
- S2: two register cells updated with the measured values and the date;
  `make search-fresh` converged.

## Dead ends (measured, not attempted)

- Making the CSR lane serve labelled `shortest_path` queries — the lane is
  structure-only by design; labelled traversal needs filtered adjacency,
  which is exactly the SQL path's job.
- Trimming the oracle test's hop/label matrix — weakens a pinned
  equivalence to save ~2 s; the batched-oracle measurement above is the
  honest ceiling of that direction.

## Execution record (2026-11-30, S1 + S2 executed)

Leg timings for future reference. Probe context: read-only over the quack
wire, load1 1.9–3.0, store v_node = 32,129 nodes / e_dir = 101,327 rows
over 20 edge types; the registry (EDGE_REGISTRY_BY_LABEL) has 12 labels =
7 asserted + 5 skipped.

Before (walk lane, per asserted label, `find_cycles(max_hops=4,
limit=1000)`): AcquiredBy 18.5 ms, BelongsTo 15.2, CompetesWith 32.6,
CustomerOf 13.8, HasCompany 14.5, InvestedIn 15.1, **CoMentionedIn
10,496.5 ms** (12,095 rows; 17.75 s in the first probe) — one label is
~99% of the walk total 10,606 ms. Test wall: 11–18 s standalone core;
43.8–87.1 s inflated in advisory runs 4777–4872.

After (SCC lane, per asserted label): 6.1–28.6 ms, total **95 ms** —
**test_every_edge_type_is_acyclic call 0.10 s** (setup 0.53 s), ~150× off
the old core. Parity: SCC cyclic ⟺ walk non-empty on 7/7 asserted labels
(both sides empty on today's store) and on the mixed-type walk; synthetic
positive control detects the 2-cycle {Alpha,Beta} and the 3-cycle
{Delta,Epsilon,Zeta} exactly. Skipped labels measured for the record:
SuppliesTo 326 comps (max 1,186), SubsidiaryOf 145 (max 146), SameGroup 9
(max 144), JvWith 0, SemanticPeer 0 — the last two have NO SCC ≥ 2 on
today's store (their skip is convention, not observation).

Untouched lanes, same session: test_bfs_matches_cte_oracle 10.77 s
(54 calls: labelled `shortest_path` ~57 ms + `_shortest_path_cte` ~150 ms
each), _temporal 7.41 s; whole tests/test_graph.py 88 passed in 28–29 s
(3 new tests). Batched CTE oracle prototype: 8.5 → 6.5 s (1.3×), 54/54
shape parity — parked.

Corrections made while executing (both probe-contrast lessons):

- **Registry keys vs stored slugs.** The first probe passed e_dir slugs
  (`co_mentioned_in`) as labels; `EDGE_REGISTRY_BY_LABEL` keys are the
  CamelCase labels, so the lookup silently missed and every measurement
  saw the FULL graph (152 comps, max 9,830 members — including the
  survey's "all 5 skipped labels cyclic" claim, which was that artifact).
  All numbers above use registry labels.
- **find_cycles' unknown-label contract was doc-only.** The docstring
  said "an unrecognized label yields no cycles" but the code fell through
  to an unfiltered walk; the only caller is the CLI `cycles` arm with
  free-text `--edge-label`, so a typo'd label silently reported full-graph
  cycles. Both `find_cycles` and `cyclic_components` now return `[]` on
  an unknown label (asserted by the synthetic test).

S2: §5 register refreshed (heading notes the 2026-11-30 re-sweep; LanceDB
row now carries the 19,390-row / 41–100 ms cosine-leg measurement,
MAX-GEMM + numba rows the 259,157-row closest-ever with the consumer
still unbatched). No trigger flipped.

Oracle-batching follow-up (2026-11-30, user-ordered probe, verdict kept
as PARKED — no efficiency gain to bank):

- **Round 1, `(label, hops)`-batched oracle** (one recursive CTE per
  label walking to depth 3 for all six starts, `min(CASE WHEN depth <= h
  THEN depth END)` per cap, then shape-asserted from the batch): parity
  54/54, but the test call **regressed 10.77 → 12.13 s**. Mechanism: the
  per-pair oracle's `WHERE node = dst ORDER BY depth LIMIT 1` lets DuckDB
  stream-stop the recursion once the target row qualifies (targets are
  shallow); a batch must enumerate every reachable node to depth 3 for
  all starts AND pay a GROUP BY aggregation — batching cannot share the
  enumeration, only the per-call `_walk_edges_sql` materialisation.
- **Round 2, temp-table oracle** (edge source materialised once per
  label into `_oracle_walk_edges_*` TEMP tables derived from the attached
  fin.*, oracle body verbatim against the temp table, 54 fast calls + a
  6-call spot-pin against the production `_shortest_path_cte`): parity
  green, test call **11.22 s vs 10.77 s** — a wash within run noise
  (±5–10%); the ~0.5–1.5 s materialisation saving is offset by the added
  spot-pin and temp-table builds, and it would put a second oracle
  implementation in the test module for a sub-second return. **Reverted;
  the original per-pair oracle stands.** Temporal leg untouched (7.41 s;
  one `as_of` per call by design).
