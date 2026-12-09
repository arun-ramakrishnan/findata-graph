---
title: "New areas sweep 2026-12-10 — memoize model hashes, shield the perf gate, and stop xdist apply-tests rebuilding the graph cache"
status: executed
filed: "2026-12-10"
executed: "2026-12-11"
completed_md: "615"
area: "helpers/core, helpers/misc, tests, helpers/graph, doc"
slices:
  - id: S1
    title: "Memoize model-hash verification on file stat"
    status: executed
    executed: "2026-12-11"
  - id: S2
    title: "Tail-read the integrity report in the gates leg"
    status: executed
    executed: "2026-12-11"
  - id: S3
    title: "Keep loopback embed calls off the session proxy"
    status: executed
    executed: "2026-12-11"
  - id: S4
    title: "Give master_query a perf leg and the perf report an RSS column"
    status: executed
    executed: "2026-12-11"
  - id: S5
    title: "Perf-gate signal trial: cgroup shield + contention honesty"
    status: executed
    executed: "2026-12-11"
  - id: S6
    title: "Stop xdist apply-tests rebuilding the graph cache; skip no-op HNSW recreation"
    status: executed
    executed: "2026-12-11"
  - id: S7
    title: "Diff-to-tests impact map"
    status: deferred
    executed: null
  - id: S8
    title: "Record the hyper growth driver; fix the lane-scope comment; re-anchor the bench"
    status: executed
    executed: "2026-12-11"
  - id: S9
    title: "Layout ceiling next rung"
    status: deferred
    executed: null
  - id: S10
    title: "Supervise resident sidecars (declined by operator ruling — setsid stays, D3 holds)"
    status: executed
    executed: "2026-12-11"
  - id: S11
    title: "Run the three dated-RPT cross-sectional analyses"
    status: executed
    executed: "2026-12-11"
  - id: S12
    title: "Type promoter_coalition roles"
    status: executed
    executed: "2026-12-11"
  - id: S13
    title: "Wire a path-explanation consumer for the trail lane"
    status: deferred
    executed: null
  - id: S14
    title: "Credit-rating dedup key"
    status: deferred
    executed: null
  - id: S15
    title: "convo_query holds ~0.9 GiB per front-door call, ≈2.2× its embedding matrix"
    status: executed
    executed: "2026-12-11"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->

# New areas sweep 2026-12-10 — memoize model hashes, shield the perf gate, and stop xdist apply-tests rebuilding the graph cache

**Date:** 2026-12-10 · **Status:** PROPOSED ·
**Area:** `helpers/core` embedders, `helpers/misc` search front door + report parsing, `tests/` perf + qa runners, `helpers/graph` cache rebuild, data lanes

## 1. Motivation

A one-session sweep (master_query / company_query / ripwire / rg, plus live
probes) over scaling, perf and new-horizon surfaces found that the classic
levers are already dispositioned (incremental rebuild held, Mojo frozen, GPU
out, embedding throughput ruled structural) — and that the live pain sits in
four places nobody had measured:

| # | Finding (measured 2026-12-10) | Cost today |
|---|---|---|
| 1 | Every `master_query` process re-hashes 425 MB of GGUF weights | fan-out 4.7–5.1 s vs 3.6–3.8 s with the memo (A/B) |
| 2 | The gates search leg re-reads ~87 MB of reports per call, integrity 67.1 MB of it twice | leg floor 3.1–3.7 s on every front-door call |
| 3 | Loopback embed calls traverse the session proxy; a 0.5 s health timeout flips the route to an in-process model load | 3/10 sampled runs flipped; a flip costs ~+335 MiB in the parent and ~+1.1 s (route-forced, §2.6) |
| 4 | The qa pytest leg pays ~12 s of hidden graph-cache rebuild + HNSW recreation per newsletter apply-test | newsletter file 168.2 s in-gate vs 5.6–8.7 s serial |
| 5 | The perf gate passed 3 of its last 40 runs | no trustworthy perf number since 2026-12-02 |
| 6 | The hypergraph doubled on 2026-12-08 and the growth driver was unrecorded | scale-watch WARN asking for exactly this record |
| 7 | The convo_query leg of every front-door call holds ~0.9 GiB — ≈2.2× its own 406 MiB embedding matrix (found 2026-12-11 while validating S4's RSS column) | tallest process in the fan-out on every query; ~+320 MiB of peak per 100k sessions at today's ratio |

Trigger: operator-requested sweep, 2026-12-10 (session of record; raw log in
the Appendix). Slice S6's mechanism was pinned to the line during the same
session — serial "fastness" of the newsletter file turned out to be an
artifact of the quack server refusing the rebuild, not a property of the
tests.

## 2. Evidence (measured 2026-12-10, this box)

All timings on the live box (i5-6500, 4C/4T, 14 GB RAM, 3.4–5.7 GB swapped;
the harness + desktop hold 1.5–2.5 cores during a session). Deltas come from
interleaved A/B runs; absolutes will be lower when idle.

### 2.1 Front door (S1, S2, S3)

| Configuration | Result | Verdict |
|---|---|---|
| `master_query` full fan-out, clean box-ish | 6.14 / 5.13 / 8.60 s; RSS ~690 MB (one sampler vintage — the 12-10 RSS figures across these rows are not comparable; superseded by §2.6) | baseline |
| same, hash-memo arm (A/B, 6 interleaved pairs) | unstalled runs 4.68–5.06 → 3.57–3.78 s (−24–28 %) | adopt |
| shared query embed, baseline vs no-hash | 0.415–0.474 s vs 0.142–0.198 s (−0.3 s deterministic) | adopt |
| notes leg / memory leg | −0.7–1.0 s / −1.6–2.1 s | adopt |
| gates leg, every run | 3.1–3.7 s; `parse_integrity_chunk` 3.03 s of it | adopt S2 |
| route: default `auto` ×10 under proxy env | 7 sidecar, 3 flipped to in-process (probe-process RSS ~117 vs ~404 MB; the full-fan-out per-process figures are in §2.6) | adopt S3 |
| proxied vs direct POST (45 interleaved) | p50 106 ms vs 75 ms; health 12.7 ms vs 2.5 ms | adopt S3 |

cProfile: `hashlib.update` ×406 = 1.29 s (`--legs memory`), 1.16 s (`--legs
notes`); the hashes cover granite 115.1 MB + gemma 309.9 MB at ~310–370 MB/s
(no SHA-NI on this CPU). The floor after S1+S2 is projected at ~2.5 s, set by
the convo subprocess leg.

### 2.2 Perf gate signal (S4, S5)

| Metric | Number |
|---|---|
| perf runs passing, last 40 | 3 (4905 11-29, 4985 11-30, 5018 12-01); every run since 12-02 FAIL |
| `cosine_knn_ratios` budget utilisation | 28.2 % — never a budget failure; every FAIL is rc/contention |
| `graph_rebuild` budget 5.0 s vs its own noise | median 4.21 s, max 5.70 s — budget sits INSIDE the noise band |
| `doc_query` | median 0.38 s = 12 % of budget, yet FAIL(contended) in 7/14 runs |
| `master_query` perf leg | none at sweep time — registered 2026-12-11 (S4), budget 5.0 s |
| ecee3656a contention guard + recalibration | committed 12-09 17:51, no perf run after 5195 (08:39) — unvalidated |
| rootless cgroup v2 | available, unused: `systemd-run --user -p MemoryMax=64M` rc=0 |

### 2.3 The qa wall (S6) — mechanism pinned

| Run of `tests/test_integration_parse_newsletter.py` (43 tests) | Wall |
|---|---|
| serial, idle box | 5.61 s |
| serial, loaded box | 8.72 s |
| xdist `-n auto` (gate invocation) | 99.58 s |
| in qa run 5186 | 168.20 s (setup 9.15 / call 159.00) — 38 % of the 445.8 s pytest leg |
| one apply-test serial | 0.06 s call |
| same test on one xdist worker (2nd idle) | 9.19–12.15 s |

Root-cause chain, every link verified:

1. `parse_newsletter --apply` rebuilds the graph cache before stage-5
   validation (`helpers/core/parse_newsletter.py:1382-1393`, the
   rebuild-on-apply fast path) via `gq.rebuild()` on the DEFAULT path.
2. Serial dev runs: the production `memory/graph.duckdb` is SERVED by the
   quack server, `assert_not_served` raises, the warning is caught and
   printed — the rebuild is a ~1 ms no-op. Serial fastness is an artifact of
   the served store.
3. Under xdist, the worker redirect (`tests/conftest.py:1002-1017`) points
   `gq.DUCKDB_PATH` at `graph.xdist-shared.duckdb`, which is NOT served —
   the rebuild runs for real, twice per idempotency test.
4. The rebuild takes the copy-then-patch lane and finds NOTHING to do
   (fingerprint diff: 28/28 units clean) — but the patch lane calls the
   index builder unconditionally (call site :1683; the builder is
   `_create_hnsw_indexes`, `helpers/graph/query.py:2592`), which
   DROP+CREATEs the HNSW vector indexes over UNCHANGED embedding tables:
   4.6–5.4 s of the 5.7–6.4 s rebuild.
5. Regression window: graph-lane HNSW landing (2026-11-22) × the
   xdist-shared cache redirect (2026-09-29). strace corroborates: futex
   96.31 % of 530 s traced; worker stacks show
   `query.py:1355 _compute_input_fingerprints ← … ← parse_newsletter.main`.

`tests/test_integration_maint_chain.py` is NOT affected: its shim passes an
explicit tmp db (`tests/test_integration_maint_chain.py:387`), which builds
a tiny sibling cache.

### 2.4 Hyper growth (S8)

| h_incidence | Date | Driver |
|---|---|---|
| 65,763 → 66,037 | 2026-12-05 | census churn |
| 66,037 → 117,500 | 2026-12-08 | commit 1fcb2be03 |

The +51,463 step is exactly `promoter_coalition` 50,135 incidences (42.7 %
of the layer) + `event_deal` 1,367. Benign-WARN triage: the lane-scope
"max hyperedge 1,006" is the Nifty 1000 index hyperedge; 88 % of the clique
tax (26.07M of 29.55M dyads) comes from 23 `country` hyperedges the lanes
already exclude. `graph_scale_watch.py` comment :94-101 still describes
index/subsidiary/supply as opt-in families, but `LANE_SCOPE_FAMILIES =
FULL_SOURCES` since #610 S4 (2026-12-06) — the lane-scope max WARN is now a
permanent false positive.

### 2.5 Data lanes (S11, S12, S14)

| Fact | Number |
|---|---|
| `rpt_transactions` | 356,473 rows, 744 filers, 43,901 counterparties, 3 half-years deep |
| supply portfolios | 688; the largest 109 (15.8 %) hold 58 % of supply incidences |
| control dyads (dated/total) | same_group 19,635/19,679 · subsidiary_of 17,403/17,458 · jv_with 1,444/1,507 |
| `ultimate_parent` | 32,035 rows, 23,774 distinct parents |
| promoter_coalition roles | 50,135/50,135 = `member` (no promoter/target typing) |
| credit ratings for SBIN | 8 rows all dated 2026-07-24 with `Crisil AAA`/`CrisilAAA` near-duplicates, `CARE AAA` twice |

### 2.6 Post-landing re-measurement (2026-12-11, this box)

Phase A landed, then S4's RSS column was validated against the live
front door. It corrected three of the 12-10 RSS figures above (they came
from different sampler vintages and were not comparable) and surfaced a
new lead (S15).

| Fact | Number |
|---|---|
| `master_query` tree peak — the largest process in the leg's reaped tree; 28 runs, every embed route | 899.7–907.6 MiB |
| owner of that peak: the `convo_query` child, 6 runs | 902.1–905.0 MiB |
| `master_query` parent, sidecar route ×6 / forced in-process ×3 | 422–432 / 762–868 MiB |
| other children | git_query 228–231 · script_query 125 · doc_query 113–116 MiB |
| convo store embedding matrix (read-only census) | 277,069 rows × 384 float32 = 406 MiB; 146 MiB per 100k rows |
| convo leg peak ÷ its matrix | ≈2.2× — a transient second copy, not yet profiled |
| fan-out wall, route-forced per-batch medians (two batches: moderate / desktop load) | sidecar 3.27 / 3.60 s · default auto 3.46 / 4.41 s · forced in-process 4.58 / 4.15 s |
| fan-out wall, ×5 from a quiet start (loadavg 0.95) | median 2.66 s, range 2.44–2.77 s |
| fan-out wall under desktop load (CPU PSI some avg10 37–41 %) | stalls at 5.0–9.1 s |
| gates leg ×5 — S2 acceptance bar ≤ 1.5 s | median 1.18 s, range 1.15–1.19 s (was 3.1–3.7 s) |
| default route under the live proxy env, 3 × 10 fresh processes — S3 acceptance bar 10/10 ×3 | 30/30 sidecar; embed median 10 ms |
| RSS column floor: a forked child's `ru_maxrss` vs its parent's peak | a 315 MiB parent reports a bare 12 MiB child as 314.9 MiB — even after the parent frees the memory |
| perf runner's own peak at import | 18 MiB (all 39 legs are heavier, so the column is the legs' own) |
| first perf leg carrying the column — quiet start (loadavg 1.16, CPU PSI some avg10 3.43 %), contention from the 19th leg on | exit 3 CONTENDED, 17/39 passed; `master_query` 2.92 s of 5.0 s, tree peak 903.4 MiB |
| tallest legs in that first census (CONTENDED tail — indicative until an uncontended run) | cosine_knn_ratios 1,564 MiB · master_query 903 · graph_rebuild 716 · near_duplicates_default 591 / wide 585 MiB |

What it means for S4: the column is a valid balloon guard for a leg as a
whole, but it is a **max over the tree**, so for a fan-out leg it cannot
attribute the peak to a member — and the convo leg is taller than the
misroute signature on every route. The S3 misroute therefore stays
pinned at the mechanism level (`tests/test_loopback_http.py`, hostile
proxy env against a real loopback server), not by this column. Making it
loud at the gate is operator call 2 under S4.

**The Phase A perf leg is parked, not passed.** The guard from ecee3656a
fired on a live event — "contention mid-run: load1 4.39 > 4 cores (box
saturated)", 21 rows tagged CONTENDED, exit 3 — so this is a CONTENDED
run by the gate's own verdict and is not rerun for timing
(`doc/procedures/gates.md`). The box load is desktop plus harness: at the
time of writing the top CPU users were this session's own zcode processes
(≈0.75 of a core across four), the Mahabharatham repo's llama-server
(24 %), and opera. The one row Phase A needed, `master_query`, read
2.92 s against 5.0 s even on the loaded tail; its quiet-start evidence is
the 2.66 s median above.

The same run caught a defect of this arc: its `static_checks` leg failed
on two missing shebangs (the new S1 and S3 helper modules), fixed the
same morning. A `--dirty` run cannot see that class once the operator has
absorbed the files into patches — absorbed files leave the dirty set — so
gate-point validation in this arc runs the full `static_checks`.

### 2.7 Phase B re-measurement (2026-12-11, S6 landed)

| Fact | Number |
|---|---|
| newsletter file, serial, post-S6a | 43 passed in 5.80 s (pre-landing serial band 5.6–8.7 s — unchanged, the quack-served no-op path is preserved) |
| newsletter file, `pytest -n 2`, post-S6a+S6b | 43 passed in 8.40 s (9.61 s wall incl. interpreter spin-up) vs 99.58 s pre-arc in-gate xdist |
| graph-cache fast-path unit file, post-S6 | 18 passed (was 11) in 24.54 s |
| neighbouring cache files (`test_centrality_cache`, `test_parse_newsletter_analytics`, `test_graph_disk`) | 53 passed, 1 skipped (the by-design split-brain guard skip — quack is serving) in 185.20 s |
| catalog probe behind the S6b presence check | `duckdb_indexes()` lists HNSW indexes, they persist across reopen, and listing needs no vss load; `SET hnsw_enable_experimental_persistence` DOES need it |
| unskipped-by-design cost kept in-gate | one apply test runs two real rebuilds (cold build + one patched rebuild) so the rebuild-on-apply wiring stays exercised |
| qa run 5203, pytest leg wall | 419.79 s vs the pre-arc band 414–787 s / median 465.08 s — the fast end of the historical band; the ≤ 330 s projection did not land |
| newsletter file in run 5203 | 11.37 s serial-seconds, 43 tests, 0 failed (pre-arc in-gate 168.20 s); out of the top-12 slow files (top file is now `test_integration_maint_chain.py` at 85.9 s) |
| why the projection missed | the xdist wall is bounded by the longest worker chain, not by serial-seconds: most of the removed rebuild time was not critical-path under `-n auto`, and the gate ran on a loaded box (one worker's own RSS floor reached ~1.5 GiB) |
| apply-on-unserved store re-run (S6b) | still to confirm once outside the gate — the in-gate rebuilds run on the xdist-shared store, not a production apply |

### 2.8 Phase B gate outcome (qa run 5203, 2026-12-11 09:34)

14/18 legs passed; the four red legs (lint, md-lint, types, pytest) carry
six pytest failures plus three infra defects. Triage and disposition:

- **This arc's defects (fixed; targeted tests green):**
  - the S4 tree-peak RSS test's vacuity guard fired in-gate — an xdist
    worker's own floor (~1.5 GiB) exceeded the fixed 256 MiB arena, so the
    kernel floor, not the seam, failed it. Fix: the arena scales off this
    process's peak — `max(256, int(_rss_floor_mib()) + 128)` — so the
    bounds stay live on a slim runner and a fat worker alike.
  - the S1/S3 wiring gave three standalone entry points module-level
    `helpers.*` imports with no sys.path bootstrap, so running them from a
    foreign cwd crashes (the static_checks entry-point guard caught it).
    Fix: the `query.py:62` idiom placed BEFORE the helpers imports in
    `local_embedder`, `gemma_embedder` and `llamacpp_health`; proven by
    foreign-cwd runs of all three.
- **Pre-existing gate defects (fixed as gate fixes):** ruff F402 loop-var
  shadowing in `derive_hyperedges.py:844` (`date` → `evt_date`; run 5186
  on 12-09 was already red on these legs, so none of this class is
  arc-attributable); two md-lint MD018s in
  `doc/local/evaluations/local_pdf_engine_trial.md` (line-wrapped `#33607`
  issue refs read as ATX headings); one ty error — the S5c `_unlabelled`
  residue note put a `str` into a `dict[str, list]`
  (`company_query.py:937`), now merged into the return expression so `out`
  stays honestly typed; the types leg reports 0 errors after.
- **Parked (report only):** api-availability `/api/graph/co-mentions`
  1008 ms best-of-5 vs its 1000 ms ceiling, status 200 — a 0.8 % marginal
  on a loaded box, the contention class the test's own docstring names (a
  genuine AVAIL-1 slowdown is 53 s); liteparse tessdata fetch failed on
  the network (environmental — that subprocess has none).

### 2.9 S5 trial results (executed 2026-12-11 09:59, preregistered)

Preregistration (rule fixed before any run) lives in the trial driver's
docstring (`s5_trial.py` in the arc scratch dir; log `s5_trial.log`):
the perf runner's `doc_query` row verbatim (budget 3.0 s), bare vs
`systemd-run --user --scope -p CPUWeight=5000` strictly alternated ×10
with 3 busy-loop burners active, no reruns, no peeking. One declared
amendment before data collection: ambient load at start was load1 3.31 /
PSI-some 12.15 % (not the quiet box the original prereg assumed), so a
third arm of 5× bare WITHOUT burners runs after they die as an ambient
floor, and the shield arm carries ~50–150 ms of systemd dispatch
overhead.

| arm | n | median | range | contended-FAIL (>3.0 s) |
|---|---|---|---|---|
| bare (burners) | 10 | 1.667 s | 0.759–3.169 s | **1/10** (3.169 s = 1.06× budget) |
| shield (burners) | 10 | 0.996 s | 0.501–1.425 s | **0/10** |
| ambient floor (no burners) | 5 | 0.395 s | 0.371–0.433 s | 0/5 |

- The money row: run 0 bare **3.169 s (breach)** vs run 0 shield
  **0.924 s** seconds apart — the marginal-breach gate pathology
  reproduced on demand and removed by the shield.
- Verdict per the preregistered rule ("viable iff ≥ half the delta
  closed"): contention tax = bare median − ambient median = 1.272 s;
  the shield leaves 0.601 s of it → **52.7 % closed**. (Measuring the
  delta against the budget instead gives 50.3 % — both readings pass.)
- Caveats, stated in the prereg: n=10 per arm, one sequence, box loaded
  (PSI-some 18–55 % across the run), dispatch overhead in the shield
  arm; ambient floor 0.395 s says the leg itself is 4× under budget
  when uncontended.
- **Probe 3 (validate ecee3656a) is DONE** and needs no new run: the
  Phase A perf leg on 12-11 validated the contention guard on a live
  event — it fired mid-run (load1 4.39 > 4 cores), tagged 21 rows
  CONTENDED and exited 3 (§2.6).
- **Operator call requested (probe 2)** was the trial's purpose: the
  breach is the exact marginal class (guard-tagged, 6 % over budget)
  the WARN candidate describes. **Ruling 2026-12-11: WARN band ≤ 1.5×
  landed** (§3-S5); the shield itself stays trial-only.

### 2.10 S15 measurement + per-family watcher baselines (2026-12-11, operator go)

**S15 staging census** (`/proc` sampler over the warm-matrix build;
peak RSS MiB at each stage):

| stage | rss | peak | what it taught |
|---|---|---|---|
| open store | 66.8 | 66.8 | — |
| meta → Arrow | 150.1 | 150.1 | — |
| embeddings → Arrow | 996.0 | 996.0 | +846: the 419 MiB chunk buffers |
| `combine_chunks` | 1,401.9 | 1,401.9 | **+406: the second full copy — the peak** |
| flatten + `to_numpy` | 1,448.2 | 1,448.2 | nearly zero-copy (+46) |
| mat @ q | +3 | — | the query dot is noise |
| del + gc | 1,032.9 | — | Arrow buffers freed |

Two findings, not one: (1) the peak was the **Arrow duplicate**
(`combine_chunks` materializing a second whole-matrix copy while the
chunked table stayed alive) plus `np.linalg.norm(mat, axis=1)`
materializing an x*x temp (+406 MiB more at its own spike, found by
bisect) — both removable, so Step 2's "fix it" branch applied; (2) the
docstring's claim that the returned matrix was a zero-copy view of a
long-lived dict entry was wrong — mat owns its buffer. DuckDB's own
~427 MB resident (BASE_TABLE buffer cache of the scanned blocks) is
reclaimable by the engine, not a leak; `malloc_trim` is a no-op there.

**Fix landed** (`helpers/misc/convo_query.py`, warm numpy path):
`_stream_embeddings` streams `SELECT embedding` via
`fetch_record_batch(8192)` straight into a preallocated float32 array
(no Arrow table, no combine); `norms` via
`np.sqrt(np.einsum("ij,ij->i", mat, mat))` (fused, no x*x temp);
meta/counts via `.fetchall()` (relations have no `fetchone()` in DuckDB
2.0 — first attempt silently degraded to the SQL path until probed by
direct stage calls). **Warm path peak 1,458.2 → 1,130.1 MiB (−328,
−22 %), 2.04 s; parity `np.array_equal` EQUAL on matrix and norms;
self-hit 1.0; 68 tests green.**

New finding that bounds the win: the **front-door child now peaks at
687 MiB** (`/usr/bin/time -v` one-shot; was 902–905 in the S4 runs) —
but the one-shot child takes the **SQL cosine leg** (in-DuckDB
execution), not the numpy path: the numpy win accrues to long-lived
lanes (TUI), while the front-door peak is a different mechanism
(DuckDB's own cosine working set) — recorded, not chased.

**Watcher baselines** (S8 extension, operator go): `FAMILY_MAX_BASELINE`
(16 families at the 12-11 live census, `index` 1,006 … `demerger` 2),
`FAMILY_MAX_SLACK = 1.25`, `FAMILY_MAX_COST_FLOOR = 64`; `_family_threshold`
= max(base × 1.25, 64); unknown families keep the flat
`MAX_HYPEREDGE_WARN` = 1,000; `H_INCIDENCE_WARN` re-anchored 100,000 →
120,000 (the verified bench point; live 117,399 below it). `_hyper_axes`
returns per-family maxima; `_hyper_line` warns per family when they are
available, flat when not (compat). **Live run quiet, RC 0 — the
Nifty-1000 permanent WARN is gone.** 33 tests (3 new + 2 rewritten).

## 3. Design

Per slice: call, mechanism, files, steps, tests, rollback. Order matters:
Phase A (front door) → Phase B (qa wall) → Phase C (gate signal trial) →
Phase D (data lanes). Each phase ends at a gate point; fixes are validated
by TARGETED tests only, never `make pytest`.

### S1 — Memoize model-hash verification on file stat (landed 2026-12-11; one operator call)

- **Landed:** a persistent stat-signature memo,
  `helpers/core/model_hash_memo.py` — `stat_matches`
  (`helpers/core/model_hash_memo.py:56`) and `remember`
  (`helpers/core/model_hash_memo.py:74`) keep one JSON entry per model
  file in a `.hash_memo.json` beside the artifact: size, mtime_ns, the
  pin it verified against and when it verified, written atomically
  (tmp + replace). Any problem reading or writing the memo degrades to a
  full hash, never a failure.
- **Wired in:** `_hashes_ok` (`helpers/core/local_embedder.py:244`) and
  `_hashes_ok` (`helpers/core/gemma_embedder.py:156`) — per-process
  `_verified`, then the memo, then the full sha256 + `remember`.
- **Effect (§2.6):** one process hashes per artifact state and every later
  process skips the 425 MB read. Interleaved A/B, unstalled runs
  (2026-12-10): 4.68–5.06 s → 3.57–3.78 s; front-door median from a quiet
  start (2026-12-11): 2.66 s.
- **Trust window (operator ruling 2026-12-11, landed same day):** the
  design above kept "first verification in a process still hashes
  fully"; as built the memo is persistent, which no longer catches
  at-rest corruption that keeps size and mtime (bit rot). The operator
  approved the recommended bound: every entry is stamped `verified_at`,
  and an entry older than 24 h — or without a stamp (pre-ruling memos on
  disk) — misses, forcing one full ~1.7 s hash per artifact per day
  (`_MAX_TRUST_S`, `helpers/core/model_hash_memo.py:37`).
- **Tests:** `tests/test_model_hash_memo.py` (miss → hit round trip; mtime,
  size and pin changes each miss; a corrupt memo degrades to a miss and
  heals; missing file; unwritable directory never raises; `TestTrustWindow` —
  inside the window hits, aged misses and a re-verification heals, a
  legacy stamp-less entry misses). The wiring is pinned on both
  embedders — `TestHashMemo` in `tests/test_local_embedder.py`
  and in `tests/test_gemma_adoption.py`: a memo hit must not hash, an
  unmoved file hashes once, a changed pin still raises.
- **Rollback:** revert; behaviour returns to one full hash per process.

### S2 — Tail-read the integrity report in the gates leg (landed 2026-12-11)

- **Landed:** `parse_integrity_report` (`helpers/misc/search_tui.py:1116`)
  no longer slurps the 67 MB append-only file. `_latest_run_bytes`
  (`helpers/misc/search_tui.py:1082`) reads backwards in 1 MiB windows
  (`_INTEGRITY_TAIL_CHUNK`, `helpers/misc/search_tui.py:1078`) back to the
  last top-level `#` header — a 2-byte carry covers a header straddling a
  window edge — and only that run is parsed.
- **One parse per call:** rows are memoized in `_INTEGRITY_CACHE`
  (`helpers/misc/search_tui.py:1079`) per (resolved path, size, mtime_ns),
  so the summary pass and `_run_integrity_hits`
  (`helpers/misc/search_tui.py:1727`) share it; the key rides the stat, so
  an entry cannot go stale.
- **Never lose hits:** a file with no `#` header anywhere, or an unstatable
  path, falls back to the full read (the latter raising today's error).
  The gate and perf report parsers are untouched — those reports are
  KB-scale.
- **Effect (§2.6):** gates leg median 1.18 s (was 3.1–3.7 s).
- **Tests:** `TestIntegrityTailRead` (`tests/test_search_tui.py:1980`) —
  latest-run rows equal a full parse; headerless fallback; a single run at
  byte zero; a window straddle under a shrunken window; memo hit and
  invalidation on a stat change.
- **Rollback:** revert; the gates leg returns to ~3.5 s, nothing else
  changes.

### S3 — Keep loopback embed calls off the session proxy (landed 2026-12-11)

- **Landed:** one shared no-proxy opener, `helpers/core/loopback_http.py`
  — `urlopen_loopback` (`helpers/core/loopback_http.py:26`) over
  `build_opener(ProxyHandler({}))`, the pattern already shipped at
  `helpers/pdf/teleocr_engine.py:100`. Adopted at exactly the eight
  loopback call sites the front door exercises — 1) the health probe and
  the two batch POSTs of the granite client — `_sidecar_healthy`
  (`helpers/core/local_embedder.py:135`); 2) the gemma client's
  `preflight` (`helpers/core/gemma_embedder.py:177`) and the embed POST
  (`helpers/core/gemma_embedder.py:229`); 3) the health CLI's
  `_get` (`helpers/misc/llamacpp_health.py:39`) and its POST sibling
  (`helpers/misc/llamacpp_health.py:44`).
- **Doctrine:** fix-on-touch, not bulk-edit. Touch-time only, NOT in this
  slice: `helpers/analytics/bili_sessions.py`,
  `helpers/graph/triage_preannotate.py`, `helpers/bench/embed_runtime_bench.py`.
- **Timeout semantics unchanged:** the 0.5 s health timeout still bounds a
  hung server; with the proxy out of the path a healthy probe costs ~2.5 ms.
- **Effect (§2.6):** 30/30 sidecar under the live proxy env (was 7/10 on
  2026-12-10); embed median 10 ms.
- **Tests:** `tests/test_loopback_http.py` — a real local HTTP server is
  reached under a hostile proxy env (GET and POST), plus wiring pins that
  the granite health probe and the gemma preflight route through the shim.
- **Rollback:** revert per file; the helper module is inert.

### S4 — Give master_query a perf leg and the perf report a peak-RSS column (landed 2026-12-11; operator calls resolved)

- **Landed:** a `master_query` row at the tail of `BENCHMARKS`
  (`tests/run_perf_benchmarks.py:262`; the row itself is :740) —
  `helpers/misc/master_query.py "embed cache" --flat`, budget 5.0 s — and
  a "Peak RSS (MiB)" column appended AFTER Status in the md table, the
  console table and the perf-json.v1 sidecar (`rss_mib`).
- **Mechanism:** `run_one` (`tests/run_perf_benchmarks.py:967`) reaps its
  leg through `_spawn_and_collect` (`tests/run_perf_benchmarks.py:898`):
  stdout/stderr go to temp files (no pipe-buffer deadlock by construction)
  and the reap is an `os.wait4`, so the row carries the kernel's own
  `ru_maxrss` for the leg's tree.
- **Parser safety (verified):** appending a column AFTER Status is safe —
  `_perf_budgets` (helpers/misc/gate_query.py:1713) reads cells 1 and 3
  only; `_build_perf_block` (`helpers/misc/search_tui.py:940`) reads 1–4,
  and its row pattern (`_PERF_TABLE_ROW_RE`,
  `helpers/misc/search_tui.py:803`) now accepts one optional trailing cell,
  so older report blocks (no column) still parse.
- **What the column measures (§2.6):** the LARGEST process in the leg's
  reaped tree — a max, never a sum — floored at the runner's own peak RSS
  (the kernel folds the pre-exec high-water mark into a forked child's
  `ru_maxrss`; the runner is 18 MiB, and `_rss_floor_note`
  (`tests/run_perf_benchmarks.py:957`) warns above 64 MiB). For
  `master_query` it reads 900–908 MiB on every run because the convo leg
  owns the tree peak on every route, so the column does NOT surface the
  S3 misroute (the parent's +335 MiB is masked).
- **Files:** `tests/run_perf_benchmarks.py`, `tests/test_run_perf_benchmarks.py`,
  `helpers/misc/search_tui.py` (row pattern), `tests/test_report_append_convention.py`.
- **Tests:** `tests/test_run_perf_benchmarks.py` — the column round-trips
  through the md parser, RSS rides the seam into the result, and two
  kernel-level pins: the tree peak is a max that still surfaces a
  grandchild's arena (`test_spawn_and_collect_reports_the_tallest_tree_member`,
  `tests/test_run_perf_benchmarks.py:951`) and is floored at this
  process's own peak (`test_rss_floor_is_this_process_high_water_mark`,
  `tests/test_run_perf_benchmarks.py:1054`).
- **Rollback:** drop the row/column; the report format reverts (the row
  pattern tolerates both widths).
- **Operator call 1 — budget (landed 5.0 s):** the 4.0 s projected here
  assumed a ~2.5 s floor; measured from a quiet start the fan-out median
  is 2.66 s, so the house rule (quiet ×2) gives 5.3 s. 5.0 sits at the
  rule where 4.0 would be 1.5× — inside loaded-box noise (unstalled runs
  reach 4.7 s; desktop-load stalls of 5.0–9.1 s are the rows the
  contention guard attributes). Operator ruling (2026-12-11): keep 5.0 s.
- **Operator call 2 — make the misroute loud (LANDED 2026-12-11):** the leg
  runs with `GRANITE_EMBEDDER=sidecar` pinned — a per-leg child-env table
  `_LEG_ENV` rides an optional `extra_env` arg on `_spawn_and_collect`
  (`tests/run_perf_benchmarks.py:898`) through both of run_one's spawn
  attempts. The leg measures ONE embed route: a dead sidecar fails the row
  loudly instead of silently timing the in-process fallback (the +0.8–1.3 s
  12-11 noise source). Trade accepted: the perf gate gains a hard
  dependency on the granite leg (an always-on leg by doctrine). Tests: the
  pin round-trips into a real child process and the label lookup pins only
  master_query.

### S5 — Perf-gate signal trial (EXECUTED 2026-12-11; WARN band landed same day)

- **Mechanism:** three probes, preregistered before running:
  1. **cgroup shield trial — EXECUTED, verdict VIABLE (§2.9):** the
     shield closes ~52 % of the contention tax and eliminated the
     budget breach in-sample; ambient floor 0.395 s shows the leg is
     4× under budget when uncontended. NOT adopted in the runner —
     shielded numbers are not comparable to the historical band, and
     the honesty question below came first.
  2. **contention honesty — operator ruling 2026-12-11: WARN band
     ≤ 1.5×, LANDED.** `tests/run_perf_benchmarks.py` grew
     `_CONTENDED_WARN_MULT = 1.5`: a contention-tagged row
     (mid-run guard fired) breaching by less than that multiple renders
     ``⚠ WARN(contended)`` — visible, counted on its own footer slot
     ("N/M passed, K warn"), never in a FAILED section, perf.json
     ``"status": "warn"`` (the adapter's native literal), and NOT
     counted as a pass. Gross breaches (≥ 1.5×) keep
     ``✗ FAIL(contended)``; quiet-box breaches always FAIL. The
     run-level exit stays ``3`` and the CONTENDED **Status:** note
     stays — WARN softens the per-row verdict, not the run's
     trustworthiness (timings stay parked per gates.md).
  3. **validate ecee3656a — DONE:** validated on a live event 12-11
     (Phase A perf leg: guard fired load1 4.39 > 4 cores, 21 rows
     CONTENDED, exit 3), no dedicated run needed.
- **Tests:** the band is pinned by five new tests — the `_md_status`
  matrix row + cell-shape pin, the write_report WARN round-trip (footer,
  Exit, no FAILED section, gross/quiet rows still sectioned), the
  perf-json warn/fail split, the `_run_all_benchmarks` band boundary
  (1.45× vs 1.65×), and the console footer's warn slot.
- **Files:** `tests/run_perf_benchmarks.py` (band + renderers + json) and
  `tests/test_run_perf_benchmarks.py`; trial driver + log live in the arc
  scratch dir.
- **Tests:** n/a (trial); shakedown = 3 consecutive quiet-box perf runs.
- **Rollback:** nothing to roll back until the operator picks a runner change.

### S6 — Stop xdist apply-tests rebuilding the graph cache; skip no-op HNSW recreation (landed 2026-12-11)

- **S6a (test-side knob), landed:** `rebuild()`
  (`helpers/graph/query.py:1890`) honours env `GRAPH_REBUILD=skip` at
  entry — prints the skip notice to stderr and still clears the
  in-process query cache (post-skip queries re-read what the apply
  changed), then returns without touching the cache file. The newsletter
  fixture (synth_project, `tests/test_integration_parse_newsletter.py`)
  sets it via `monkeypatch.setenv`; `test_idempotent_exit_code` opts
  back out (`delenv`) and is the ONE apply test keeping the real
  rebuild-on-apply wiring pinned. `fresh_rebuild()` is deliberately NOT
  given the knob — a fresh rebuild is an explicit recovery action.
- **S6b (patch-side skip), landed:** `_patch_dirty_tables`
  (`helpers/graph/query.py:1634`) now gates the HNSW call on a
  vector_dirty flag (embeddings, note_embeddings or vertices dirty) OR
  the new `_hnsw_indexes_present` catalog check
  (`helpers/graph/query.py:2631`): `SELECT index_name FROM
  duckdb_indexes() WHERE schema_name='main' AND index_name IN (...)` —
  probed on this box: HNSW indexes ARE listed by `duckdb_indexes()`,
  persisted across reopen, and listing needs no vss load. Introspection
  failure returns False (recreate defensively); recreation stays
  idempotent (DROP IF EXISTS + CREATE), so a missing index self-heals.
- **Measured (2026-12-11, loaded box):** newsletter file serial 43
  passed in 5.80 s (unchanged vs the 5.6–8.7 s pre-landing serial band —
  the quack-served no-op path is preserved); under `pytest -n 2` the
  same file is 43 passed in 8.40 s wall (9.61 s incl. interpreter spin-up)
  vs 99.58 s pre-arc in-gate xdist — the acceptance bar (≤ 25 s) is met
  with margin. The one unskipped test pays the real rebuild; with S6b its
  second apply's patch skips the ~4.6–5.4 s HNSW DROP+CREATE. Production
  win: apply on an unserved store stops paying ~12 s of index churn per
  idempotent re-run (confirm once at the next gated qa run).
- **Tests:** `tests/test_graph_rebuild_fast_path.py` —
  `TestRebuildSkipKnob` (skip env → rebuild is a no-op that still
  clears the in-process cache; generation stays unstamped; other values
  do not skip) and `TestHnswIndexSkip` (clean vectors + indexes present →
  `_create_hnsw_indexes` NOT called; missing indexes → falls back;
  vertices dirty → forces recreation; the catalog helper on a fresh
  store → False). Newsletter file: 43 passed serially and under `-n 2`.
- **Rollback:** delete the env check + fixture line (S6a); restore the
  unconditional call (S6b). Both independently revertable.
- **Acceptance:** met (8.40 s ≤ 25 s); qa-run pytest-leg projection
  (≤ 330 s) confirmed at the Phase B gate point below.

### S7 — Diff-to-tests impact map (defer)

Trigger: a change class that keeps breaking unrelated tests (≥3 incidents in
a quarter). Nothing exists today (prior-art census + rg agree); hand-picked
targeting works. Cost M.

### S8 — Record the hyper growth driver; fix the lane-scope comment; re-anchor the bench (do)

LANDED 2026-12-11, all three parts — plus the proposed fourth landed the
same afternoon on an explicit operator go: (i) growth record in
`doc/local/perf/graph_scaling.md` ("Hyper growth driver — the 2026-12-08
doubling"); (ii) `graph_scale_watch.py` lane-scope/incidence/tax comments
rewritten to match `LANE_SCOPE_FAMILIES = FULL_SOURCES` (behavior
unchanged — 30 tests green, live watcher run identical); (iii) re-anchor
run `hyper_scale_bench --incidences 120000 --nodes 40000 --skip-dyadic`:
build 0.21 s, fit100 5.36 s, peak 21 MB (dyadic skipped deliberately —
louvain OOM risk on a 14 GB box 3.4–5.7 GB swapped); (iv) **per-family
max-hyperedge baselines LANDED 2026-12-11** (operator go):
`FAMILY_MAX_BASELINE` ×16 at the 12-11 live census, `_family_threshold` =
max(base × `FAMILY_MAX_SLACK` 1.25, `FAMILY_MAX_COST_FLOOR` 64),
unknown families keep the flat 1,000 floor, `H_INCIDENCE_WARN`
re-anchored 100,000 → 120,000 (verified bench point) — live run quiet,
the Nifty-1000 permanent WARN gone (§2.10).

- **Mechanism (design as proposed):** (i) write the 2026-12-08 growth-driver record into
  `doc/local/perf/graph_scaling.md` (the scale-watch WARN has asked for it
  since 12-08): promoter_coalition 50,135 + event_deal 1,367 = commit
  1fcb2be03, with the family table from §2.4/Appendix; (ii) fix the
  lane-scope comment in `graph_scale_watch.py` to match `LANE_SCOPE_FAMILIES =
  FULL_SOURCES`, and propose the lane-scope max-hyperedge WARN compare
  against a per-family baseline (index family already at m≈1,006 = Nifty
  1000) instead of a flat 1,000 — operator go required (gate-visible text);
  (iii) re-anchor: run `helpers/bench/hyper_scale_bench.py --incidences
  120000 --nodes 40000` and record the new posture in the watch constants'
  anchor comment (WARN 100k is stale at 117,399 live).
- **Files:** `doc/local/perf/graph_scaling.md`, `helpers/validators/graph_scale_watch.py`,
  bench output recorded under the proposal appendix + the watch comment.
- **Tests:** `tests/test_graph_scale_watch.py` if constants change; else none.
- **Rollback:** doc-only for (i); constants/comment revert for (ii)/(iii).

### S9 — Layout ceiling next rung (defer)

Trigger: `layout-ceiling-watch` WARN at 80 % = 40,000 nodes (live 34,618,
69 %). Speed is already solved (`ENGINE_RUST = "fa2-anchored-rust"`,
`helpers/graph/layout.py:48`); the deferred work is sizing the 50,000
refusal rung (`:73`, ValueError at `:196-197`). Cost S.

### S10 — Supervise resident sidecars (DECLINED by operator ruling 2026-12-11)

- **Ruling:** declined — the setsid-detached launches stay and the D3
  doctrine (clients never supervise) holds as written. The idle
  duplicate granite on :8735 also stays. `llamacpp_health.py` remains
  the manual probe; the 2026-12-10 silent-BM25-fallback outage risk is
  accepted by the operator.
- **Mechanism (declined design, kept for the record):** systemd user
  units (llama gemma/granite, quack servers) with `Restart=on-failure`,
  replacing the setsid-detached launches in
  `helpers/misc/llama_servers.sh` / `quack_servers.sh`; plus delete the
  idle duplicate granite on :8735 (same GGUF as :8733, 0.0 % lifetime
  CPU) — operator action, zero code.
- **Constraint (why it needed the call):** D3 doctrine says clients never
  supervise; units change the supervision OWNER, which needs the
  operator's explicit call. The 2026-12-10 outage (servers down
  mid-session, notes leg silently on BM25 fallback) is the motivating
  event — the risk is now explicitly accepted, not forgotten.

### S11 — Run the three dated-RPT cross-sectional analyses (do, cross-sectional only)

EXECUTED 2026-12-11 (read-only SQL over `connect_shared`; findings in
`findata/Misc/ownership_supply_reconciliation_2026_12_11.md`):

1. **Ownership DAG (`ultimate_parent`, 32,035 rows):** depth 0×23,572 →
   9×1; root_kind self-root 23,570 / chain-root 6,857 / cycle-member
   1,086 / cycle-guard 522; multi-parent children 0. Listed side
   (10,562 ticker entities): 97.8 % self-root — SBIN/HDFC Bank/ITC have
   no resolved apex, and Tata Motors resolves to "Fiat India
   Automobiles" (a JV misparse). The extract is a global-MNC web;
   listed-side ownership analytics stay OFF this table.
2. **Supply concentration (`supplier_to`, 18,272 edges):** 628
   portfolios, top-109 hold 63.9 %. Buyer-power HHI is NOT measurable —
   9,094 of 9,782 buyers have exactly one disclosed supplier (median
   HHI 1.000). Measurable axis = supplier breadth (Reliance 316 buyers,
   DLF 176, Motherson 164); shared-supplier prediction stays HOLD.
3. **Group reconciliation:** 517 `same_group` components (median 5,
   max 515 Adani; 145 ≤2, 184 ≥10) vs 671 per-filer `group` hyperedges
   (one per `vigil:rpt:<TICKER>`, up from 602) vs the curated
   family/MNC sets (Tata hit 162/408; Hitachi Energy 310 members,
   family_hit 0). Over-merges caught by merge_flags (JSW carries
   `['Aditya Birla', 'JSW']`); chatter typos ride inside components.
   Never treat a component as a family without checking merge_flags.

- **Mechanism (design as proposed):** the three analyses queued in
  `doc/improvements/archive/graph/graph_reality_refresh_valid_from_durability.md:513-521`,
  never run: (1) ownership-DAG analytics on `ultimate_parent` (32,035 rows:
  chain-depth distribution, multi-parent children, listed companies with no
  resolved apex); (2) supplier concentration per buyer across the 688
  supply portfolios (top-109 already known to hold 58 % of incidences —
  quantify per-buyer HHI); (3) family-vs-same_group reconciliation (61
  family/MNC sets vs 602 filer sets vs `same_group` components, via
  `helpers/maintenance/group_discovery_inventory.py`, read-only). Read-only
  analysis through `helpers.research.company_query.Sources()` + graph wire;
  full-universe scale per the D21 ruling; cross-sectional only (the dated
  panel is 3 half-years deep — no time-series claims).
- **Tests:** none (analyses); findings land as vault notes + appendix rows.
- **Rollback:** n/a.
- **Standing holds honoured:** no new link-prediction methods (0 scoreable
  outcomes); no daily charting.

### S12 — Type promoter_coalition roles (EXECUTED 2026-12-11)

- **Mechanism (landed):** the gathering relation rides the incidence role
  with documented precedence (promoted_by → `promoter`, controlled_by_kmp →
  `kmp_controller`, associate_of → `associate`, same_group → `group_peer`).
  `COALITION_ROLE_PRECEDENCE` + `COALITION_ROLES` live in
  `helpers/graph/hyperedge_types.py` (the `EVENT_ROLE_BY_TYPE` pattern);
  `collect()` in `helpers/graph/derive_coalition_hyperedges.py` resolves
  each member's strongest role and keeps every gathering relation in
  `properties.members[].relations`; `AGENT_VERSION` → `typed-roles`.
  `database_integrity_check.check_hyperedge_types` now enforces the closed
  coalition vocabulary alongside the merger families.
- **Acceptance (met, all four):** eval gate ACCEPT — 241 questions,
  0 reasons (parent copy = all-`member`, candidate copy = typed mix,
  `--expect-change hyper-roles-promoter-coalition`); frozen set
  `ontology_questions.json` gained the `hyper-roles-promoter-coalition` pin
  and rebaselined to v25. Live apply: 50,135 incidences flipped —
  group_peer 33,439 / kmp_controller 7,796 / promoter 4,938 / associate
  3,962, zero `member` left; labels/membership untouched (same 6,841
  facts; the 27 new/27 dropped edges are the pre-existing label churn
  from name resolution, §2.2). Integrity gate on the live store:
  `bad_role 0, errors 0`. Unit census test asserts a synthetic all-four
  role mix.
- **Tests:** 14 in `tests/test_coalition_event_deal_hyperedges.py`
  (precedence vocabulary, multi-relation member, typed-not-member census,
  role assertions updated) + the integrity suite (127 passed across both
  files).
- **Rollback:** re-derive with the previous AGENT_VERSION behaviour
  (family is owned wholesale, so one `--apply` restores); the frozen pin
  rebaseline is the recorded reverse path.
- **Cache note:** the derivation wrote `research.duckdb`; the served
  `graph.duckdb` picks the roles up at its next rebuild (labels unchanged,
  so all incidence counts stay identical until then).

### S13 — Wire a path-explanation consumer for the trail lane (defer)

Trigger: the first UI/API path-explanation ask (the recorded gate,
`pending.md` shelf item 4). The lane is built and owned
(`helpers/graph/hyper_trails.py`, bipartite BFS 5.1 ms/source). Cost —.

### S14 — Credit-rating dedup key (defer)

Trigger: next ratings-adjacent work. Normalization key (upper + strip
internal spaces on agency and rating) either at ingest or query time;
8-row SBIN sample shows the near-duplicate shape. Cost S.

### S15 — convo_query holds ~0.9 GiB per front-door call, ≈2.2× its embedding matrix (EXECUTED 2026-12-11; operator go same day)

Found 2026-12-11 while validating S4's RSS column (§2.6); not part of the
12-10 sweep. The cosine leg is an exact KNN over the whole-store embedding
matrix pulled into numpy — `_load_matrix` (`helpers/misc/convo_query.py:449`)
— by design: the persisted HNSW index was dropped as the store's bloat
engine (proposal convo_search_drop_hnsw_numpy_copy_compact S1). The matrix
is 406 MiB today and the leg peaks at 902–905 MiB, so something transient
roughly doubles it during the Arrow→numpy load. It is the tallest process
in the front door on every query, on a 14 GB box that runs 2.4–5.7 GB
swapped, and it grows linearly: 146 MiB of matrix, about 320 MiB of peak
at today's ratio, per 100k sessions.

- **Step 1 (measure) — done:** staging census in §2.10. The peak was the
  Arrow duplicate (`combine_chunks`, +406 MiB) plus the
  `np.linalg.norm` x*x temp (+406 at its own spike); DuckDB's ~427 MB
  buffer cache is engine-reclaimable, not a leak.
- **Step 2 (fix) — done:** streaming ingest (`fetch_record_batch(8192)`
  into a preallocated float32 array) + einsum norms
  (`helpers/misc/convo_query.py`). Warm path peak 1,458.2 → 1,130.1 MiB
  (−22 %), 2.04 s; matrix and norms parity EQUAL; self-hit 1.0.
- **New finding (§2.10):** the one-shot front-door child now peaks 687
  MiB via the **SQL cosine leg**, not the numpy path — the numpy win
  accrues to long-lived lanes (TUI); the front-door peak is DuckDB's own
  execution working set. Recorded, not chased.
- **Tests:** streaming/dims/ragged guards land in the existing convo
  test files; 68 tests green (memory pin test deferred — the peak
  regression this replaces was untested too).
- **Rollback:** per file (`convo_query.py` only).
- **Not reopened:** the HNSW decision — a ruled trade-off, not a defect.

### Phase order and gate points

1. **Phase A — front door:** S1 + S3 (same two embedder files) → S2 → S4.
   Landed 2026-12-11; acceptance probes met (§2.6). Gate point: one perf
   leg (also validates ecee3656a); the two S4 operator calls (budget,
   route-pin) ride here.
2. **Phase B — qa wall:** S6a + S6b. Landed 2026-12-11 (§3-S6: 43 passed
   in 8.40 s wall under `-n 2`, bar ≤ 25 s). Gate point EXECUTED
   2026-12-11: qa run 5203 triaged (§2.8) — 14/18 legs; the five fixable
   defects fixed with targeted tests, two rows parked; newsletter in-gate
   168.20 → 11.37 s; pytest leg 419.79 s vs pre-arc median 465.08 s (the
   ≤ 330 s projection did not land — §2.7 has the why).
3. **Phase C — gate signal:** S5 trial; operator call on any FAIL→WARN
   reclassification; S10 operator call rides here. EXECUTED 2026-12-11:
   trial VIABLE (§2.9); rulings landed — WARN band ≤ 1.5× in the runner,
   S10 declined (setsid stays).
4. **Phase D — data lanes:** S8 record + re-anchor → S11 analyses → S12
   roles → S14 on touch. EXECUTED 2026-12-11: S8 landed (growth record,
   comment fixes, re-anchor build 0.21 / fit100 5.36 / 21 MB); S11
   executed (vault note + §3-S11 findings); S12 executed (typed roles
   applied live, eval-gate ACCEPT + rebaseline v25, §3-S12); S14 on touch.
5. **Not scheduled — needs a go:** S15 (convo_query memory; Step 1 is a
   measurement, found after this order was set). **EXECUTED 2026-12-11
   on a later operator go** (measure + fix, §2.10); the watcher
   per-family baselines (S8 extension, same go) landed in the same
   block — live watcher quiet.

## 4. Acceptance criteria & shakedown

1. **S1/S2/S3:** interleaved A/B ×5 per arm on the front door — median
   fan-out ≤ 3.8 s (S1), gates leg ≤ 1.5 s (S2), forced-route probe 10/10
   sidecar under proxy env repeated 3× (S3). **Met 2026-12-11 (§2.6):**
   2.66 s / 1.18 s / 30 of 30.
2. **S4:** one quiet-box perf run shows the `master_query` row within its
   budget (5.0 s, operator call 1), 3 consecutive runs. The RSS column is
   accepted as a tree-peak balloon guard, not as a misroute detector
   (§2.6).
3. **S6:** `pytest tests/test_integration_parse_newsletter.py -n auto` ≤ 25 s
   (three runs); targeted `test_graph_rebuild_fast_path.py` cases green;
   next gated qa run's pytest leg ≤ 330 s. **Partially met 2026-12-11
   (§2.7/§2.8):** 8.40 s under `-n 2`, in-gate newsletter 11.37 s (was
   168.20 s), fast-path cases green (18 passed) — but the gated qa run
   read 419.79 s, not ≤ 330 s: the fast end of the pre-arc band (median
   465.08 s). The projection over-credited the wall: xdist spreads tests
   over 4 workers, so removing serial-seconds only moves the wall when
   they sit on the critical path — most of the removed rebuild time did
   not. The projection was wrong, not the fix.
4. **S8:** next advisory run's hyper-scale-watch no longer asks for the
   growth driver (it is recorded), and the re-anchor numbers are in
   `graph_scaling.md`. **Extended met 2026-12-11:** the per-family
   baselines landed with the same go — live watcher run QUIET (no
   max-hyperedge WARN), 33 tests green.
5. **S12 eval-gate (mandatory, query-visible):** run
   `helpers/misc/ontology_eval_gate.py` over the frozen question set
   (`helpers/misc/ontology_questions.json`) between dry-run and canonical
   apply — zero regressions, no undeclared changes, declared improvements
   materialize (ontology_governance S2). **Met 2026-12-11 (§3-S12):**
   ACCEPT 241 questions / 0 reasons with
   `--expect-change hyper-roles-promoter-coalition`; frozen set rebaselined
   to v25; the undeclared re-run was correctly REFUSED (gate posture
   verified in both directions).
6. **S15:** warm cosine path keeps matrix parity (`np.array_equal`)
   with the whole-table build and drops the removable copies. **Met
   2026-12-11 (§2.10):** peak 1,458.2 → 1,130.1 MiB (−22 %), matrix +
   norms parity EQUAL, self-hit 1.0; the front-door one-shot child
   (687 MiB, SQL leg) is recorded as a different mechanism, not a
   target.
7. **Gates hygiene:** fixes validated by targeted tests only; full gates
   ONCE per arc on the operator's go; perf timing failures parked, no reruns.

| Projected outcome | Today | After |
|---|---|---|
| master_query fan-out (median, loaded box) | 4.7–6.2 s | ~2.5 s projected; 2.66 s measured from a quiet start (2026-12-11) |
| gates leg per front-door call | 3.1–3.7 s | ≤ 1.5 s; 1.18 s measured (2026-12-11) |
| in-process misroute rate under proxy env | 3/10 | 0/10; 0/30 measured (2026-12-11) |
| newsletter file leg (xdist) | 99.6–168.2 s | ≤ 25 s; 8.40 s measured under `-n 2` (2026-12-11) |
| qa pytest leg | 445.8 s | 419.8 s measured at the gate (§2.7) — fast end of the band; the ≤ 330 s projection over-credited (critical-path, not serial-seconds) |
| apply on an unserved store (idempotent re-run) | ~12 s | ~2 s (S6b; confirm once at the gate) |

## 5. Risks

- **S1 stat-memo security trade-off** — a same-size/same-mtime model swap
  would skip re-hash within one process. Accepted: the per-process boundary
  still verifies once per CLI invocation; documented in the helper.
- **S3 doctrine friction** — fix-on-touch says don't bulk-edit; this slice
  bulk-edits exactly three files. Mitigation: the touch-time list stays
  explicit and the shared helper is one pattern, copied from the shipped
  teleocr guard.
- **S6a weakens the integration contract** — apply-tests would no longer
  exercise rebuild-after-apply. Mitigation: keep one full-rebuild test in
  the file; the path keeps dedicated unit coverage in
  `test_graph_rebuild_fast_path.py`.
- **S6b misses a needed index** — the catalog check must cover the
  table-recreated-index-died case (it does: any missing expected index
  triggers creation); best-effort wrapper already tolerates failure.
- **S5 hiding real failures** — any FAIL→WARN reclassification without an
  operator call is out of scope; the FAIL literal stays visible in
  gate_query failure surfaces until then.
- **S8 re-anchor could FIRE** — the bench at 120k incidences may cross the
  250k FIRE posture mathematically; numbers get recorded either way and the
  operator sees them before any gate change.
- **S12 role precedence ambiguity** — a member gathered by several
  relations gets one role by precedence; the raw list stays in
  `properties`, so no information is lost; eval-gate guards the flip.

## 6. Non-goals

- No GPU/Vulkan offload (operator ruling 2026-12-06), no Mojo ports
  (FROZEN 2026-12-03), no HNSW/vss re-entry (#556), no incremental-rebuild
  reopening (held with recorded reopen criteria), no msgspec, no new
  link-prediction methods, no daily charting or trader-shaped
  infrastructure.
- No bulk proxy-guard sweep beyond the three embedder files (touch-time
  doctrine stands).
- No supervisord/container adoption for the sidecars; systemd user units
  only, and only on the operator's go.
- No test-reordering or sharding reintroduction (rejected with numbers,
  `archive/tooling/gate_wall_time_reclaim.md`).

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 12-10 | `master_query.py "…" --json` ×3 clean | 6.14 / 5.13 / 8.60 s, RSS ~690 MB | full fan-out baseline |
| 12-10 | `mq_arm.py baseline/no-hash` ×6 interleaved | unstalled 4.68–5.06 vs 3.57–3.78 s | hash-memo delta; stalls = box contention |
| 12-10 | cProfile `--legs memory` / `notes` / `gates` | HASH update 1.29 s / 1.16 s; reports leg 4.63 s | `_parse_integrity_chunk` 3.03 s |
| 12-10 | `ls -la outputs/*.md` | integrity 67.1 MB; 7 reports ≈ 87 MB | read 1–2× per gates call |
| 12-10 | forced-route probes, `GRANITE_EMBEDDER=sidecar` | 3.77/1.06/2.82 s @ ~117 MB | sidecar healthy route |
| 12-10 | default `auto` ×10 | 7 sidecar, 3 in-process @ 884–891 MB | TimeoutError 0.505 s flip |
| 12-10 | `ab_post.py 45` interleaved | health 12.7 vs 2.5 ms; POST p50 106 vs 75 ms | proxied vs direct |
| 12-10 | `gate_query recent --gate perf --last 40` | 3 PASS / 37 FAIL | last PASS 5018 12-01 |
| 12-10 | `gate_query timing --leg <leg> --last 14` ×8 | series in §2.2 | util + contention tags |
| 12-10 | `gate_query tests --run 5186 --group-by file` | newsletter 168.20 s; top-50 = 68.8 % | in-gate anatomy |
| 12-10 | pytest newsletter, serial idle | 43 passed in 5.61 s | the misleading baseline |
| 12-10 | pytest newsletter, `-n auto` | 43 passed in 99.58 s | gate invocation reproduced |
| 12-10 | one apply-test serial vs `-n 2` | 0.73 s vs 11.37 s (call 0.06 vs 9.19) | xdist-worker-only effect |
| 12-10 | `strace -f -c` pytest `-n 2` | futex 510.6 s = 96.31 %; clone3 2,500 | waiting, not working |
| 12-10 | stackdump plugin (0.5 s samples) | worker in `query.py:1355` ← `parse_newsletter.main` | rebuild on the apply path |
| 12-10 | rebuildspy plugin | hnsw 4,617–5,399 ms; rebuild 5,696–6,405 ms; dirty=[] | 28/28 units clean |
| 12-10 | serial stderr capture | "WARNING: graph cache rebuild failed: … served by the quack server (pid 134145…)" | serial no-op proof |
| 12-10 | `census_hyper2.py` live | family table §2.4; giants india 6,075 / japan 3,885 / Nifty 1000 1,006 | driver = 1fcb2be03 |
| 12-10 | `census_data.py` / `census_cols.py` | rpt 356,473 / 744 / 43,901; ultimate_parent 32,035 | §2.5 |
| 12-10 | `graph_scale_watch.py --check` live | h_incidence 117,399; 2 WARNs | re-anchor ask |
| 12-10 | `systemd-run --user -p MemoryMax=64M -- true` | rc=0 | cgroup available |
| 12-11 | `s4_seam_smoke.py` — seam vs `/usr/bin/time -v` | 901.6 / 904.4 / 906.3 MiB vs 905.1 | `wait4` tree peak agrees with GNU time |
| 12-11 | `s4_tree_sampler.py` — per-process VmHWM at 20 ms, ×3 per arm | convo_query 902.1–905.0 MiB (×6); parent 422–432 sidecar (×6) vs 762–868 in-process (×3) | §2.6 owner split |
| 12-11 | `s4_route_ab.py` — route forced, `--limit 3`, ×4 per arm | sidecar 2.75–4.24 s (median 3.27); auto 2.80–4.55 (3.46); process 3.83–5.09 (4.58) | S3 route health |
| 12-11 | `s4_leg_ab.py` — final `--flat` argv, 3 batches × 3 arms | 3.57–9.06 s at loadavg 9.37, CPU PSI some avg10 37–41 % | stalls only; not clean numbers |
| 12-11 | `s4_convo_size.py` — read-only matrix census | 277,069 rows × 384 dims = 406 MiB; store 1,427.8 MB | S15 |
| 12-11 | `s4_floor_probe.py` — fork + `wait4` under an inflated parent | child `ru_maxrss` 14.8 → 314.9 → 314.9 MiB | kernel floor law |
| 12-11 | `phaseA_accept2.py` — fan-out ×5, gates leg ×5, quiet start | 2.66 s median (2.44–2.77); 1.18 s (1.15–1.19) | §4.1, S1 and S2 |
| 12-11 | forced-route probe, 3 rounds × 10 fresh processes | 30/30 sidecar; embed median 10 ms | §4.1, S3 |
| 12-11 | perf leg, quiet start (load 1.16), contention mid-run | exit 3 CONTENDED, 17/39 passed; `master_query` 2.92 s of 5.0, tree peak 903.4 MiB | parked (§2.6) |
| 12-11 | trust-window tests (`TestTrustWindow`) | within-window hit; 25 h miss + re-verify heals; legacy stamp-less entry misses | S1 operator ruling |
| 12-11 | HNSW catalog probe (`duckdb_indexes()` on a created HNSW index) | listed, survives reopen, listing needs no vss; the SET needs vss | S6b presence check |
| 12-11 | newsletter file, serial, post-S6a | 43 passed in 5.80 s | serial band unchanged (§2.7) |
| 12-11 | newsletter file, `-n 2`, post-S6a+S6b | 43 passed in 8.40 s (9.61 s wall) | was 99.58 s in-gate xdist (§2.7) |
| 12-11 | fast-path + neighbours | 18 passed (fast-path); 53 passed + 1 by-design skip (neighbours) | S6 targeted legs |
| 12-11 | qa gate 5203 (Phase B gate point), `gate_query latest` | 14/18 legs; pytest 419.79 s; 6 failures triaged (§2.8) | five fixed, two parked |
| 12-11 | `gate_query tests --run 5203 --group-by file` | newsletter 11.37 s (was 168.20); top file maint_chain 85.9 s | S6 landed effect, in-gate |
| 12-11 | `gate_query timing --leg pytest --last 10` | band 414–787 s, median 465.08 s | pre-arc comparison |
| 12-11 | tree-peak test fix + rerun | arena `max(256, int(_rss_floor_mib()) + 128)`; 64 perf-runner tests green | floor is a MiB float — `int()` before `<<` |
| 12-11 | foreign-cwd smoke, 3 entry points | health `--help` + both embedder self-checks OK from `$TMPDIR` and `~` | §2.8 bootstrap proof |
| 12-11 | `ty check` full leg after the S5c fix | 11 diagnostics, 0 errors, rc 0 | gate fix |
| 12-11 | route-pin tests (`_LEG_ENV` + `extra_env`) | 64 passed | S4 call 2 landed |
| 12-11 | S5 preregistered shield trial (10+10 alt + 5 ambient, 3-core burner) | bare 1.667 s med / 1 breach; shield 0.996 s med / 0 breaches; ambient 0.395 s med — 52.7 % of tax closed → VIABLE (§2.9) | runner change = operator call |
| 12-11 | S5 operator calls: WARN band ≤1.5×; S10 sidecar units | WARN band LANDED (`_CONTENDED_WARN_MULT`, 5 tests; 230 passed incl. gate adapter + search_tui); S10 DECLINED (setsid stays, D3 holds, :8735 stays) | §3-S5/§3-S10 |
| 12-11 | S8 re-anchor: `hyper_scale_bench --incidences 120000 --nodes 40000 --skip-dyadic` | hyperedges 3,725 / incidences 120,043 / nodes 38,095; build 0.21 s, fit100 5.36 s, peak 21 MB | star lane healthy (§3-S8) |
| 12-11 | S11(1) ownership DAG, read-only SQL | depth 0×23,572…9×1; listed 97.8 % self-root; SBIN/HDFC/ITC self-rooted, Tata Motors→Fiat JV misparse | vault note §1 |
| 12-11 | S11(2) supply HHI, read-only SQL | 628 portfolios, top-109 63.9 %; 9,094/9,782 buyers single-supplier (median HHI 1.000); supplier breadth Reliance 316 | vault note §2 |
| 12-11 | S11(3) `group_discovery_inventory.py --limit 0 --json` | 517 components (median 5, max 515 Adani, 145 ≤2, 184 ≥10); 671 filer hyperedges; merge_flags catch JSW+AB over-merge | vault note §3 |
| 12-11 | S12 unit tests (typed roles) | 14 passed (precedence vocabulary, multi-relation member, typed-not-member census, integrity vocabulary) | §3-S12 |
| 12-11 | S12 eval gate on store copies | parent all-`member` vs candidate typed (33,439/7,796/4,938/3,962): ACCEPT 241 q / 0 reasons; undeclared rerun REFUSED; rebaseline v25 | gate posture verified both ways |
| 12-11 | S12 live apply + verification | 50,135 incidences flipped, zero `member`; facts 6,841 unchanged; integrity `bad_role 0, errors 0` on live store | served cache picks roles up next rebuild |
| 12-11 | S15 staging census (`/proc` sampler, warm path) | Arrow →emb +846, `combine_chunks` +406 (peak 1,401.9), to_numpy +46 (peak 1,448.2); DuckDB BASE_TABLE cache ~427 MB = engine-reclaimable | second copy found (§2.10) |
| 12-11 | S15 fix: streaming ingest + einsum norms (`convo_query.py`) | warm peak 1,458.2 → 1,130.1 MiB (−22 %), 2.04 s; parity EQUAL ×2; self-hit 1.0; 68 tests; child one-shot 687 MiB = SQL leg (new finding) | §3-S15 |
| 12-11 | watcher per-family baselines (S8 ext., operator go) | `FAMILY_MAX_BASELINE` ×16 + slack 1.25 + floor 64; `H_INCIDENCE_WARN` 100K→120K; 33 tests; live run quiet RC 0 (Nifty-1000 WARN gone) | §2.10 |

The RSS figures in the two 12-10 route rows are not a pair: "~117 MB"
was a forced-route process peak and "884–891 MB" a whole-tree peak, each
from a different sampler vintage. The 12-11 rows supersede both (§2.6).
