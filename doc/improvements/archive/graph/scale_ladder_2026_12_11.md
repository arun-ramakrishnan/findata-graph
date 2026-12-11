---
title: "Scale ladder 2026-12-11 — proactive wall census from live scale to T2"
status: executed
filed: "2026-12-11"
executed: "2026-12-11"
completed_md: "617"
area: "graph lane scaling (helpers/graph/**, tests/run_perf_benchmarks.py, doc/local/perf/graph_scaling.md)"
---

# Scale ladder 2026-12-11 — proactive wall census from live scale to T2

**Date:** 2026-12-11 · **Status:** EXECUTED (all seven slices
resolved 2026-12-11; completed.md #617) — **S1** ladder watch column
in the perf-runner footer; **S2** stable `v_node` ids (−56/−54/−36 %
+1-entity applies, −80 % vertices-only at 16×); **S3** closed by S2's
construction (tests pin the skip); **S4** PPR lane budget
re-baselined from per-call measurements (5.0→16.0 s); **S5**
engine-aware layout ceilings (50k numpy / 150k rust); **S6** posture:
no CSR promotion, exhaustion budget stays live-scale (first-fail-k=k2
in the watch column); **S7** posture: matching measure-before-choose
trigger-gated, louvain/link-pred/mst confirmed no-work, betweenness
parked for the gate arc ·
**Area:** graph lane scaling — `helpers/graph/query.py` rebuild lanes,
CSR substrate (`helpers/graph/csr.py`), layout engine
(`helpers/graph/layout.py`), perf-gate graph legs
(`tests/run_perf_benchmarks.py`), scale watcher
(`helpers/validators/graph_scale_watch.py`)

## 1. Motivation

The ladder doctrine (doc/improvements/archive/graph/vault_scaling.md §2)
is explicit: capability and p95 walls DRIVE; counts are guardrails. But
the current walls were recorded at past scales — the T1 promotion wall
("full-graph BFS p95 > 100 ms sustained") has never been MEASURED
beyond live scale, and the operator directive (2026-12-11) is to stop
waiting for the count triggers to fire:

> investigate scalability legs and dont wait for trigger to hit for
> next level of graph/node/edge scale and investigate

Position at filing (live census 2026-12-11):

| axis | live | T1 (doctrine) | fraction of T1 |
|---|---|---|---|
| e_all_und doubled rows | 256,354 | ~1M | 0.26 |
| h_incidence | 117,399 | — | 0.47 of the 250k FIRE line |
| v_node | 34,618 | — | 0.69 of layout cap 50,000 |

The tightest existing caps: layout (69% of `_MAX_NODES`), the HNSW build
share of rebuild, and the centrality legs at 1.2–1.5× their budgets at
LIVE scale. What nobody has measured: where each wall actually breaks
along a controlled size ladder, and which legs break FIRST.

This proposal measures the whole graph lane on a synthetic scale ladder
(k1 = live-shaped, k2/k4/k8/k16 = 2×–16× rows) with the gate's own
argvs, and converts the results into per-wall recommendations with
explicit headroom multiples.

## 2. Evidence

All measurements 2026-12-11 on this box (i5-6500 4C/4T, 14 GB, 3.4–5.7 GB
swapped at session start). Waves ran sequentially; load was recorded
per leg and the interleaving discipline (no concurrent measurement) was
kept except where noted. Raw rows: Appendix A.

### 2.1 Harness — synthetic stores + a tripwired shim

Per k, a degree-templated configuration-model research store (live kind
mix, live edge-type mix, live-ticker name pool) at k×{entities, edges,
hyper_incidences, company_embeddings}; the 327 MB note-embed sidecar is
copied (not linked) into each k dir so the note-embed staleness probe
sees a consistent pair. Cache materialised by the real
`gq.connect(rebuild=True)`; counts verified against the generator
(k1 = live clone 34,618/256,354/117,399; k16 = 533,698 entities /
3,988,132 doubled rows / 1,807,092 incidences — see the §2.2 table).
k4 lands on the T1 definition (1,004,624 doubled rows ≈ 1M); k16 is
4× T1.

The shim (`scale_lib.py` in the probe scratch, not in-repo):

- a `duckdb.connect` **tripwire** refusing any production `memory/`
  path — armed before any helpers import;
- def-time default rebinding + a module-constant **sweep** (every
  `helpers.*`/`tests.*` module: `DB_PATH`-like Path/str constants →
  scratch twins), re-run after every import;
- `FINDATA_RESEARCH_DB_PATH` pinned to the scratch research store so
  the S6 selector's duckdb-first routing resolves the synthetic pair.

Two redirect holes were caught by controls, not by luck:

1. **First run misroute (production, read-only harm):** `gq.connect`
   def-time default named production; verified untouched after (mtime
   + counts unchanged, zero probe rows).
2. **`__main__` scripts escape the sweep.** Bare-script legs
   (`python3 helpers/graph/query.py …`) run in a fresh unswept
   namespace: `scipy_matching` tripped the tripwire on production
   `research.duckdb`, `query.py near-duplicates` hit
   `assert_not_served` on production `graph.duckdb`, and
   **`context_pack` silently read production over the quack wire**
   (rc=0, "entity not found" for an entity that IS in the scratch
   `v_node` — the wire read is invisible to the tripwire).
   `context_pack.py:60` compounds it with a RELATIVE default
   (`Path("memory") / "graph.duckdb"`), which string-twin matching
   missed. Fix: every leg runs through a wrapper
   (`scale_runleg.py`) that imports the lane by canonical module name,
   sweeps, THEN calls its `main`/`_cli`; the twin table matches relative
   spellings; and every k carries a **scratch-read control** —
   `context_pack SCALE-PROBE-ENTITY-2` (an entity that exists only in
   the scratch store) must rc=0 or the whole k's wave is discarded.

   The lesson generalises: the quack wire makes production reads
   SILENT for any probe that misroutes — a read-only misroute never
   fails, it just measures the wrong store. Probes against stores served
   by quack need a positive control on a probe-owned entity, not just
   negative tripwires.

### 2.2 Rebuild — two lanes, two very different walls

The probe accidentally separated two rebuild lanes that production code
conflates in conversation:

- `connect(rebuild=True)` → `_open_or_build` → **in-place full build**
  (`_build_graph`), never fast-paths;
- `rebuild()` (the CLI/apply lane) → `_rebuild_via_swap(fresh=False)` →
  **copy-then-patch** (`_patch_dirty_tables` at
  helpers/graph/query.py:1634).

| k | e_all_und (doubled) | ×live | nodes | cold full build s* | lane-2 noop s | lane-2 +1 entity s |
|---|---|---|---|---|---|---|
| k1 (= live clone) | 256,354 | 1.00× | 34,618 | 13.0 | 1.18 | 9.97 |
| k2 | 506,680 | 1.98× | 67,890 | 15.6 | 1.68 | 13.58 |
| k4 (= T1) | 1,004,624 | 3.92× | 134,434 | 20.7 | 1.89 | 14.28 |
| k8 | 1,998,794 | 7.80× | 267,522 | 26.8 | 2.65 | 21.01 |
| k16 (= 4× T1) | 3,988,132 | 15.56× | 533,698 | 39.2 | 4.36 | 42.06 |

\* cold rows measured under load 4.3–9.5 (the first ladder overlapped
session work); lane-2 rows under load 1.8–5.0. Directional, not
laboratory.

Findings:

1. **Noop applies stay cheap to 16×** — 1.2→4.4 s, exponent ~0.94 ≈
   linear in cache file size (the copy is the floor: 129→529 MiB).
   The S6b HNSW-skip guard holds at every k (no HNSW in a dirty=∅
   patch; `_hnsw_indexes_present` at helpers/graph/query.py:2631).
2. **One new entity pays the FULL closure at every k** (the
   dependency closure over `vertices` — `_patch_dirty_tables`
   docstring: v_node ids are `row_number()` over entities, so ANY
   entity change shifts ids — rematerialises every `e_*` table, the
   walk substrate, `v_embeddings`, AND recreates both HNSW indexes
   (`vector_dirty` includes `vertices_dirty` at
   helpers/graph/query.py:1687)). Measured: 10.0 s at k1 → 42.1 s at
   k16; the cost crosses the cold build at k16 (42.1 vs 39.2 s — the
   patch pays the copy AND the closure). At T1 (k4 ≈ 1M doubled rows)
   a single newsletter apply that introduces ANY new entity costs
   ~14 s of serial rebuild.
3. HNSW recreate is the largest single stage inside both cold and
   vertex-dirty builds (5.6→14.3 s cold, 16×) and `_materialise_edges`
   is second (3.6→19.7 s, exponent ~1.23 — load-contended at the top
   end).

### 2.3 Gate legs on the ladder (v3 battery)

Latest row per (k, leg); scratch-read control rc=0 at every k (a red
control invalidates the wave). Bold = over its live-scale budget; `cap` =
probe SIGKILL at budget×4+60 s (the kill IS the wall data point); `err` =
leg-level failure (see footnotes). Loads 3.5–8.6 (the battery itself was
the box's runner; k1 ran lightest).

| leg | budget s | k1 (live) | k2 (2×) | k4 = T1 | k8 | k16 (4× T1) | exp(k1..k16) | first-fail-k |
|---|---|---|---|---|---|---|---|---|
| graph_pagerank | 3.0 | 1.8 | 1.8 | **3.8** | **7.2** | **13.8** | 0.74 | k4 |
| graph_eigenvector | 2.0 | 1.8 | **2.0** | **3.4** | **7.0** | **14.5** | 0.75 | k2 |
| graph_link_prediction | 6.0 | 1.8 | 3.0 | **7.4** | **20.3** | **49.1** | 1.20 | k4 |
| graph_mst | 2.0 | 1.2 | 1.8 | **3.6** | **9.8** | **32.1** | 1.20 | k4 |
| graph_matching | 3.0 | 1.8 | **6.4** | **47.2** | 72.3 cap | 72.4 cap | 1.34 | k2 |
| hyper_trails | 2.0 | 1.4 | **2.0** | **5.4** | **9.7** | **16.1** | 0.89 | k2 |
| context_pack | 2.6 | 1.0 | 1.0 | 1.8 | 1.2 | 1.2 | 0.07 | — |
| ladder_indexing | 1.0 | **1.0** | 0.8 | 0.8 | **1.0** | 0.8 | −0.08 | k1 |
| shortest_path_bfs | 8.0† | 2.6 | 3.2 | 5.0 err | 8.4 err | 12.6 err | 0.57 | k4 |
| ppr_edge_attribution | 10.0 | 5.5 | **10.3** | **23.0** | **47.1** | 28.1 err | 0.60 | k2 |
| graph_l1_centrality | 8.0 | **9.6** | **24.8** | **67.8** | 92.3 cap | 92.3 cap | 0.83 | k1 |
| graph_l1_betweenness | 12.0 | 11.3 | **88.7** | 108.2 cap | 108.2 cap | 108.4 cap | 0.82 | k2 |
| graph_louvain | 4.0 | 2.0 | **4.0** | **11.8** | **27.1** | 76.4 cap | 1.33 | k2 |
| near_duplicates_default | 7.0 | 2.8 | 3.0 | 3.0 | 3.0 | 2.4 | −0.06 | — |
| near_duplicates_wide | 8.0 | 3.8 | 4.6 | 3.8 | 4.2 | 3.4 | −0.04 | — |
| hyper_derive | 6.0 | 4.2 | 5.4 | **7.8** | **11.4** | **16.6** | 0.50 | k4 |

Readings:

1. **Three posture classes.** Flat (exp ≈ 0): context_pack,
   near-duplicates — embed-store-driven, not graph-scale; no wall to
   4× T1. Linear (0.5–0.9): pagerank, eigenvector, centrality,
   betweenness, trails, hyper_derive, ppr. Superlinear (1.2–1.34):
   **matching, louvain, link-prediction, mst** — the first class to
   leave "slow" and enter "minutes", matching capped at k8 (72 s+),
   louvain at k16 (76 s+).
2. **T1 verdict: 12 of 16 legs over budget/err/capped.** The gate's
   live-scale budgets encode live intent; at T1 they are theater —
   which is the §3-S1 argument for a watch column rather than budget
   churn.
3. **A second budget layer exists in code: `LANE_BUDGETS`**
   (helpers/graph/scipy_bridge.py:175, enforced by `_assert_budget`
   :1185) — the personalized-pagerank lane REFUSES its result outright
   at k16 (RuntimeError, rc=1) instead of returning slow. This is the
   right fail-loud posture, but it means at T1+ some lanes do not
   degrade — they stop. Any scale plan must re-baseline
   `LANE_BUDGETS` with fresh measurements (its own docstring says
   exactly that) or the lanes fall over at a data scale the perf gate
   never sees (the gate runs these legs at live scale only).
4. † shortest_path rows at k4+ are SQL-fallback artifacts (no CSR
   substrate existed at leg time; the 250 ms lane-exhaustion bar
   tripped on the SQL path). §2.4 measures the gate-faithful shape
   with the substrate built.

### 2.4 BFS / CSR — the T1 promotion axis, per degree class

Methodology note: the battery's own `shortest_path_bfs` rows are
SQL-path artifacts — the scratch CSR substrate did not exist at leg
time, so `try_shortest_path` silently fell back and the bench's 250 ms
lane-exhaustion bar tripped on the SQL path at k4 (886 ms). This
§2.4 wave builds the substrate FIRST (per k: converge the cache, build
CSR, then measure), and re-runs the bench leg gate-faithfully after.

Substrate + component shape:

| k | CSR build s | csr nodes | csr nnz | components | largest | max degree |
|---|---|---|---|---|---|---|
| k1 | 0.50 | 33,589 | 232,620 | 51 | 33,236 | 12,162 |
| k2 | 0.93 | 59,060 | 455,114 | 212 | 58,629 | 20,276 |
| k4 | 1.53 | 119,839 | 898,904 | 405 | 119,009 | 37,314 |
| k8 | 4.34 | 242,623 | 1,788,392 | 706 | 241,181 | 72,010 |
| k16 | 11.04 | 487,692 | 3,564,804 | 1,262 | 485,095 | 139,868 |

Served-shape BFS per degree class (best-of-3 ms; `exhaust` = lane
exhaustion into the smallest non-hub component = a FULL component
sweep, best-of-1; `csr` = raw `csr.bfs_path` reachable case):

| k | median d | served | sql-fallback | exhaust | csr reach |
|---|---|---|---|---|---|
| k1 | 4 | 1.2 | 123 | 250 | 0.02 |
| k2 | 6 | 1.4 | 170 | 415 | 0.13 |
| k4 | 6 | **247.0**¹ | 206 | 724 | **245.8**¹ |
| k8 | 6 | 2.1 | 416 | 1,556 | 0.83 |
| k16 | 6 | 1.6 | 883 | 3,104 | 0.37 |

(p90/p99/hub rows show the same profile — served 0.9–3.1 ms at 18/20
cells; ¹ k4-median and k16-p90 read 247 ms / 90 ms with `csr_reach`
matching at 245.8 / 91.3 ms — a GRAPH-DISTANCE effect, not stack
overhead: those sources sit far enough from the hub that the level
sweep crosses a large frontier. The raw lane and the served lane agree,
which is the parity we want to see.)

Readings:

1. **The serving lane holds at T1.** Reachable-shape BFS is
   sub-3 ms at essentially every (k, class) cell to 4× T1 — 100×
   inside the doctrine's 100 ms p95 wall. The CSR-lane promotion
   trigger is NOT met by the reachable shape.
2. **The exhaustion shape is the real wall, and it breaks at k2.** The
   gate-faithful bench leg re-run (substrate present): k1 PASS
   (213 ms < 250 ms), k2 **FAIL — 427 ms** (lane-exhaustion budget),
   worsening to 724 ms (k4) → 3.1 s (k16). The SQL fallback grows
   linearly 109→883 ms and holds its 2 s budget to 4× T1. So the
   doctrine's p95 trigger is met at T1 only if cross-component queries
   are part of the p95 population — for the reachable production
   shape, it is not.
3. **Substrate build is cheap to 4× T1** (11 s at k16, linear-ish);
   the `csr.build` stage is not a promotion blocker either.

### 2.5 Layout — the tightest hard cap

The cap is ENGINE-BLIND: `compute_positions_fa2` refuses n >
`_MAX_NODES` (50,000; helpers/graph/layout.py:196-197) before any
engine-specific cost. Both engines refuse at k2 (67,892 nodes) today.

| k | n | numpy 600-iter | rust 600-iter | RSS (peak, MiB) |
|---|---|---|---|---|
| k1 (in cap) | 34,620 | 178.1 s (measured) | 9.9 s (measured) | 202 |
| k2 (refused) | 67,892 | 294.6 s (extrap.) | **16.3 s** (extrap.) | 287 |
| k4 (refused) | 134,436 | 474.3 s | **57.9 s** | 444 |
| k8 (refused) | 267,524 | 906.5 s | **76.6 s** | 758 |
| k16 (refused) | 533,700 | 1,670.5 s | **131.2 s** | 1,372 |

(extrapolated = s/iter measured over a 60-iteration probe run past the
neutralised cap × 10; the anchored kernel is O(n·M), which the
sub-linear growth from k4→k16 reflects. The numpy numbers CONFIRM the
stale comment's cost basis: "50k nodes ≈ 3 min" was a NUMPY-era
figure — 178 s at 34.6k extrapolates to ~250 s at 50k — but the Rust
lane that landed 2026-10 rewrites it: 50k ≈ 12 s.)

### 2.6 Point lookups — index coverage at scale

All best-of-N wall-clock ms against the research store (read-only):

| k | by_target (idx) | by_source (no idx) | type+target (composite gap) | inc_by_entity (PK edge-leading) |
|---|---|---|---|---|
| k1 | 5.7 | 6.8 | 7.2 | 4.1 |
| k2 | 7.7 | 6.6 | 6.6 | 4.2 |
| k4 | 8.8 | 10.6 | 6.6 | 13.5 |
| k8 | 8.6 | 9.0 | 6.4 | 9.7 |
| k16 | 9.2 | 12.1 | 6.3 | 14.8 |

**No index wall below T2.** DuckDB's scans over ≤1.7M rows are so fast
that the missing `source` index and the entity_name-leading composite
gap cost low tens of ms at worst (inc_by_entity 4→15 ms, the only
visible growth). EXPLAIN plan classification was inconclusive (DuckDB
2.0 output text); the timings carry the verdict alone. Revisit at T2.

### 2.7 Watcher trips on the ladder

`graph_scale_watch --check` per k (advisory exit codes):

| k | rc | trips |
|---|---|---|
| k1 | 0 | quiet (live-shaped: the 12-11 family baselines hold) |
| k2 | 0 | quiet |
| k4 | 1 | h_incidence FIRE (455,903 > 250k) + "T1 reached" FIRE |
| k8 | 1 | same |
| k16 | 1 | + per-family max WARN (index 4,882 ≥ 1,257; sector 1,608 ≥ 133; …) + clique-tax WARN (68.9M lane dyads ≥ 3.42M louvain-OOM anchor) + layout ceiling WARN (1,067% of cap) |

The trip map is exactly the doctrine's ladder: quiet at live and 2×,
FIRE between 2× and T1 on incidence, report-only family/tax/ceiling
WARNs stacking at 4× T1. The 2026-12-11 family baselines produced no
false trips at k1/k2 — calibration is good. The map seeds S1's watch
column directly.

## 3. Design — recommended ladder actions

Each slice: mechanism, touched surface, expected win (measured where the
ladder already gives it), risk. Recommended order: S2 first (largest
measured production win — **LANDED 2026-12-11**, see its section), S1
alongside (trivial), S4/S5 after the probe wave lands their numbers.

### S1 — perf-report ladder watch column (trivial)

`tests/run_perf_benchmarks.py`: the report footer gains one line — per
graph leg, its measured first-fail-k from this proposal's table (§2.3),
regenerated whenever the ladder is re-run. Budgets themselves stay
live-scale (they police live regressions; the ladder polices growth).
Risk: none (report text only). This table is the seed data.

### S2 — stable `v_node` ids: make +1-entity applies patch-only

**Status: LANDED 2026-12-11 (same day as filing; measured numbers in
"Expected win" below).**

**Mechanism (as filed).** `v_node.id` is positional on a FULL build
(`row_number() OVER (ORDER BY e.entity_type, e.name)`,
helpers/graph/query.py:2293), so the patch lane used to treat ANY
entity change as id-shifting-everywhere (`_patch_edge_tables` closure,
query.py:1807; the `any_edge_dirty or vertices_dirty` OR at the arms
below). The ladder measured the consequence: +1 entity = 10 s live /
14 s T1 / 42 s at 16× — ≥ a cold build from k4 up, because the closure
rematerialises every `e_*` table, the walk substrate, `v_embeddings`,
and recreates both HNSW indexes — on top of the cache copy.

**As landed.** A cache-local **id registry** now rides the graph store:

- `v_id_registry (name, id, kind)` is created after every full build
  (`_adopt_id_registry`, query.py:1646 — re-seeded from the fresh
  positional ids, which are internally consistent by construction) and
  is a snapshot-manifest member (`_EXTRA_MATERIALIZED`,
  query.py:1256).
- `_patch_vertices_stable` (query.py:1666) patches `v_node`
  incrementally: survivors keep ids, deletes retire ids from both
  `v_node` and the registry (holes never reused), inserts continue the
  sequence (`max(id)+row_number()` in name order), changed rows are
  rewritten in place, projections refresh via `_create_v_projections`
  (query.py:2339, self-sufficient drops — single source for full build
  + patch).
- The closure narrows (query.py:1848-1873): with the registry present,
  a vertices change patches vertices ONLY; edge tables rebuild on
  `any_edge_dirty` alone; `v_embeddings`/HNSW on their own fingerprints
  only (`edge_force_all` survives as the registry-absent fallback).
  Positional behaviour remains the migration path: a pre-S2 cache
  patches positionally ONCE, then adoption re-arms the stable path.
- Consumers were already registry-safe by construction: centrality
  stamps are name-keyed (`_SCORE_COLS`, query.py:2925); the CSR
  builder unions the id pool; no live contiguity consumer exists
  (duckpgq retired). New entities' embeddings rows materialise on the
  next embeddings-dirty pass (accepted one-apply staleness, as filed).

**Expected win (measured 2026-12-11, §2.2 ladder caches, +1 entity +
1 supplier_to edge unless noted; loaded box):**

| store | v_node | positional (pre-S2) | migration patch (first) | stable patch (S2) | stable, vertices-only |
|---|---|---|---|---|---|
| k1 | 34,621 | 9.97 s | 10.04 s | **4.36 s (−56 %)** | — |
| k4 (T1) | 134,438 | 14.28 s | 13.04 s | **6.53 s (−54 %)** | — |
| k16 (4×T1) | 533,702 | 42.06 s | 44.94 s | **26.71 s (−36 %)** | **8.45 s (−80 %)** |

Peak RSS on the stable path at k16: 708 MiB vs 2,224 MiB positional
(−68 % — no full CTAS cascade). The residual edge-path cost is honest
work (`e_supplier` + walk-substrate CTAS over genuinely dirty edges),
not id-shift waste; the noop floor (cache copy) is 1.4/1.6/6.6 s at
k1/k4/k16. Verification at every leg: survivor ids frozen, new id =
`max(id)+1`, registry count == `v_node` count, projections carry the
new row.

**Risk (as filed, plus landing notes).** The id contract is the graph
lane's hottest invariant — v_embeddings, centrality tables, CSR, and
every `e_*` join assume ids match `v_node` per build. Mitigations: the
registry rides the copy-then-patch file (patch = the only path that
can mix id generations, and it is pid-tagged + swapped atomically);
table PRESENCE (not the meta key) gates the stable path with fallback
to the positional closure on absence — and that fallback now ends in
adoption, so a pre-S2 cache self-migrates on its first entity change;
rollback = `DROP TABLE v_id_registry` + delete the meta key, next
patch takes the positional path, next full build re-seeds.
Tests (tests/test_graph_rebuild_fast_path.py): the entity-change test
was rewritten to the stable contract (vertices-only patch, id == max+1,
projections refreshed), plus attribute-change-keeps-id,
delete-retires-id-without-reuse, positional-fallback re-adoption, and
the S6b flip-side (entity insert no longer recreates HNSW; an injected
`fp:note_embeddings` delta still does). 22/22 in the file, 30/30 in
the consumer files (centrality cache, tmp_sweep, maint chain), 131
green across snapshot-manifest/disk/query-helper/integration lanes.
Per gates doctrine: targeted tests only.

### S3 — HNSW recreate share (falls out of S2)

**Status: CLOSED BY CONSTRUCTION 2026-12-11** — S2's narrowed
`vector_dirty` (vertices no longer force the vector axis) removes HNSW
from the +1-entity path, and the S2 suite pins it both ways
(`test_entity_insert_no_longer_recreates_hnsw` asserts calls==[],
`test_true_vector_dirty_still_forces_recreation` poisons fingerprints
and asserts calls==["hnsw"]). No further work; this row exists so the
next rebuild investigation doesn't re-open it.

Cold-build HNSW is 5.6→14.3 s (k1→k16) and re-runs on every
vertex-dirty patch via `vector_dirty`. S2's narrowed conditions remove
it from the +1-entity path by construction; no separate work needed
beyond S2's tests asserting the skip. Recorded so the next rebuild
investigation doesn't re-open it.

### S4 — `LANE_BUDGETS` re-baseline policy (scipy_bridge)

**Status: LANDED 2026-12-11 — PPR re-baselined from a per-call ladder
measurement; yen/max-flow stand.**

**Mechanism (as filed).**
`helpers/graph/scipy_bridge.py:175` refuses slow lanes outright
(`_assert_budget` :1185) — measured at k16: personalized-pagerank
RuntimeError, rc=1. Correct fail-loud posture, but the table is
live-scale: at T1+ lanes STOP rather than degrade, at a scale the perf
gate never exercises. Recommendation: re-baseline the affected lanes
with ladder measurements (the fail-loud docstring demands exactly
that), and record in `doc/local/perf/graph_scaling.md` which lanes
carry hard internal walls. Do NOT raise blindly (the docstring's own
law) — re-baseline with the ladder numbers from Appendix A.

**As landed.** The instrumented probe
(`bench_data/scale_ladder_2026_12/s4_ppr_budget.py` — `_assert_budget`
wrapped in
a recorder that keeps the raise) measured the PER-CALL elapsed the
assertion actually sees, on each k's union projection
(`s4_ctx`/`s4_assert` rows in results.jsonl):

| k | nodes | nnz | single s | multi8 (cohort) s |
|---|---|---|---|---|
| k1 (live) | 33,591 | 191,790 | 0.139 | 0.340 |
| k4 = T1 | 119,841 | 850,004 | 0.241 | 0.953 |
| k8 | 242,623 | 1,728,874 | 1.280 | 4.081 |
| k16 = 4× T1 | 487,694 | 3,485,408 | 2.936 | **12.867 → refused at 5.0** |

The per-call exponent is ≈ 1.32 (spsolve fill-in — the battery's
full-suite linear reading was masking the batch lane's true shape).
`LANE_BUDGETS[PPR_LANE]` 5.0 → **16.0** (= measured 12.87 × 1.25,
comment carries the derivation): 4× T1 now computes-and-returns
(~13 s) instead of refusing; the exponent predicts the next honest
refusal around 8× T1 (~32 s) — the guard still fires, past the rung it
was silently breaking. Yen/max-flow were not ladder-exercised (no gate
leg; live ~0.03 s) — 5.0 stands. Lane-wall table recorded in
`doc/local/perf/graph_scaling.md` ("PPR lane budget re-baseline"
section). Tests: tests/test_scipy_bridge.py 73/73 (the budget-table
tests pin membership, not values — no pin churn).

### S5 — engine-aware layout ceiling (recommended, cheap)

**Status: LANDED 2026-12-11 — `_MAX_NODES_NUMPY` = 50,000 /
`_MAX_NODES_RUST` = 150,000, refusal names the engine.**

Make `_MAX_NODES` engine-aware instead of flat: the Rust lane
(`fa2-anchored-rust`, resolved via `_fa2_kernel_lane()`) gets a
measured ceiling — the ladder says 67.9k = 16.3 s, 534k = 131 s,
peak RSS 1.37 GiB, so a **150k rust ceiling** covers 4× T1 with
headroom and keeps worst-case under ~3 minutes; the numpy lane keeps
50,000 (its true cost basis: 178 s at 34.6k). Touch surface:
`helpers/graph/layout.py` refusal site + the stale 50k-cost comment
rewritten to name both engines' bases; the sidecar `engine` field
already records the resolved lane. Risk: low —
the refusal is advisory-shaped (refresh hook logs, client falls back);
tests pin the two ceilings and the numpy/rust split (a 50,001-node
count refuses on numpy, computes on the rust lane, and 150,001
refuses on rust). This unlocks
whole-graph layout at 2× live immediately, with 202 MB→1.4 GB RSS as
the honest memory cost to watch on this 14 GB box. LANDING NOTE: the
watcher's `LAYOUT_MAX_NODES` stays 50,000 on purpose — the
conservative live-scale anchor keeps its 80 % WARN firing before the
numpy-era wall regardless of resolved engine
(test_layout_ceiling_constant_matches_layout pins the coupling).

### S6 — BFS/CSR: no promotion; re-scope the exhaustion budget

**Status: POSTURE ADOPTED 2026-12-11** — no promotion (the S2 stable-id
work made the incremental path cheaper, further weakening the case for
a CSR hop layer); the exhaustion budget stays live-scale; first-fail-k
= k2 IS recorded in the S1 watch column
(`LADDER_FIRST_FAIL_K["shortest_path_bfs"] == "k2"`, landed with the
perf-runner footer); guard metric = the component census (51 live →
212 at k2 — eyeball it on any watcher-probe run before touching the
250 ms budget). Probe artifacts: `bench_data/scale_ladder_2026_12/`
(scale_bfs.py, scale_lookup.py + results.jsonl `bfs_*`/`probe_*` rows).

The reachable shape (everything production actually serves) holds
sub-3 ms to 4× T1 — the Phase-B promotion trigger (§T1 watch) is NOT
met by it, and promoting CSR to a hop layer now would be architecture
in search of a wall. The one wall that DID break: the bench's
lane-exhaustion case (cross-component query = full component sweep)
passes at live (213 ms < 250 ms) and fails from k2 (427 ms) — a
ladder-only artifact while live stays green, so: keep the budget
live-scale, record first-fail-k = k2 in the S1 watch column, and
revisit only if the live component census starts drifting toward the
k2 shape (components 51 → 212 is the guard metric to eyeball). The
SQL fallback path holds its 2 s budget to 4× T1 (883 ms at k16) — no
action.

### S7 — heavy-leg posture at T1 (matching / louvain / link-prediction / mst)

**Status: POSTURE ADOPTED 2026-12-11** — per the dispositions below:
louvain + link-pred/mst need no work (confirmations only, watch column
carries them via `LADDER_FIRST_FAIL_K`); betweenness/centrality parked
for the gate arc (as filed); matching's measure-before-choose stays
OPEN but trigger-gated — the trigger is a live perf-gate trip or the
watcher's clique-tax FIRE, not a calendar date. No gate-arc decisions
were made in this proposal (its charter is the ladder census; §6).

The superlinear class (exp 1.2–1.34) is the first to leave "slow" for
"minutes" (matching 47 s at T1, 72 s+ capped at k8; louvain 12 s →
76 s+ capped). Recommendation per leg, D21-constrained (analysis stays
full-universe; approvers-only exclusions):

- **graph_matching (scipy match-suppliers)** — worst exponent (1.34)
  and 16× its budget at T1. Recommend: sample-or-cap the candidate
  pair set at a watcher threshold (the gate leg already has
  `--no-apply` shape), OR move it off the perf gate at the k8 trip and
  keep the CLI. Measure before choosing; the 2026-12-02 T3 matching
  close-out (b7ac4a38e) owns its semantics.
- **graph_louvain** — the clique-tax WARN already routes community
  analytics to `bipartite_communities` past the 3.42M-dyad anchor
  (§2.7's k16 row); the gate leg itself stays live-scale-only. No new
  work; the ladder confirms the existing posture.
- **link-prediction / mst** — exp 1.20, minutes-scale at 4× T1, but
  both are offline/batch-shaped (jaccard --no-apply, mst --format
  summary). Recommend: accept-slow, record in the watch column;
  revisit when a production caller exists past T1.
- **betweenness / centrality** (linear but 8-9× budget at T1) —
  betweenness-fold is already sources-limited (`--jobs 4`); the ladder
  says its wall is linear with a big constant. De-scope from the gate
  past a trip threshold OR re-baseline budgets with the §2.3 numbers —
  a per-leg decision for the gate arc, not this proposal.

## 4. Acceptance

- All §2 tables carry k, wall, rc, load, and the control verdict for
  that k's wave (a red control invalidates the wave — re-run).
- Every wall claim states its k and the budget/cap it is measured
  against; headroom multiples computed against live scale (k1), not
  against other synthetic ks.
- Shape-fidelity caveat recorded wherever synthetic walls are used to
  make production claims (§5).
- No production store is written by any probe: verified by tripwire,
  scratch-read controls, and pre/post mtime+count snapshots.
- On any go for §3 slices: normal gate arcs apply (`doc/procedures/
  gates.md`); this proposal's own numbers are re-runnable from the
  probe scripts listed in Appendix A.
- **S2 landing record (2026-12-11).** Targeted tests only, per gates
  doctrine: tests/test_graph_rebuild_fast_path.py 22/22 (the
  rewritten stable-id suite); consumer files tests/test_centrality_cache.py,
  tests/test_tmp_sweep.py, tests/test_integration_maint_chain.py
  30/30; snapshot-manifest + graph-disk + query-helper lanes
  (tests/test_snapshot_db.py, tests/test_snapshot.py,
  tests/test_snapshot_parquet_duckdb_source.py, tests/test_graph_disk.py,
  tests/test_query_helpers.py) 121 passed + 1 by-design skip (quack
  split-brain guard); tests/test_integration_snapshot_cycle.py 10/10.
  No production store written: the ladder caches lived under
  `$TMPDIR/findata_scale/` (scratch, since deleted — probes preserved
  at `bench_data/scale_ladder_2026_12/`); the probe inserted
  SCALE-PROBE-ENTITY-4..7 only there.
- **S1/S4/S5 landing record (2026-12-11).** S1:
  tests/test_run_perf_benchmarks.py 77/77 (3 new watch-line tests) +
  parser guards tests/test_search_tui.py -k perf 7/7 and
  tests/test_gate_query.py -k "perf or json" 2/2 — the watch line
  renders BELOW the md table (parser-inert). S4:
  tests/test_scipy_bridge.py 73/73; the probe wrote only to the
  scratch ladder caches. S5: tests/test_graph_layout.py 12/12,
  tests/test_graph_scale_watch.py + tests/test_graph_kernels_parity.py
  53/53 (watcher anchor coupling re-pinned to the numpy ceiling).

## 5. Risks

- **Synthetic shape fidelity.** The configuration model preserves the
  live DEGREE sequence and kind mix but not community structure
  (sector hierarchy, cliques). Structure-sensitive legs (louvain,
  mst-backbone, betweenness-fold routing) may under- or over-state
  walls on ladder shapes; live k1 remains the anchor for absolute
  values, the ladder for growth exponents.
- **Contention.** The first rebuild ladder overlapped session work
  (load 4.3–9.5); its k8/k16 rows are flagged contended. The battery
  and probe waves ran alone but the box itself idles at load ~2-4
  (quack servers, harness sessions).
- **Cap truncation.** Probe caps (budget×4+60 s) turn "wall" into
  "≥ cap" for the heaviest legs at k8/k16 — recorded as capped, not
  extrapolated.
- **Relative-path and `__main__` probe hazards** are documented in
  §2.1 for the next probe author; the wrapper + control pattern is
  the durable mitigation.

## 6. Non-goals

- No T2 (10M-row) measurements in this pass — memory and time; the
  ladder's structural legs extrapolate cleanly, the rest wait for
  real T1 data.
- No changes to production budgets, caps, or the watcher without the
  operator's explicit go (this proposal only recommends).
- No Rust/CSR rewrite scheduling — the promotion doctrine already owns
  that decision; this arc supplies the missing measurements.

## Appendix A — raw log

- Probe home (2026-12-11): `bench_data/scale_ladder_2026_12/`
  (gitignored, durable). The original session scratch
  `/mnt/data/tmp/findata_scale/` (5.8 GB: the k1..k16 store dirs +
  base clone) is deleted; the scripts, logs and results.jsonl moved
  there first. results.jsonl carries every emitted row (leg, k, wall,
  rc, RSS, load, ts); scripts: scale_rebuild.py, scale_noop.py,
  scale_legs.py, scale_runleg.py, scale_bfs.py, scale_layout.py,
  scale_lookup.py, scale_lib.py, s2_measure.py, s4_ppr_budget.py,
  run_legs_ladder.sh, run_probes.sh.
- Rebuild ladder log: rebuild_ladder.log (first wave, load-noted).
- Battery log: legs_ladder.log (v3 wrapper battery).
- Probe wave log: probes.log.
