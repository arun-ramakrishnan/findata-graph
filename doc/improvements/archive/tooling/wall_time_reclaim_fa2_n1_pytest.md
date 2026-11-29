---
title: "Wall-time reclaim: FA2 layout kernel, N+1 reads, qa-pytest fixture fan-out, gate-report aggregates"
status: "executed"
filed: "2026-11-29"
executed: "2026-11-29"
completed_md: "581"
area: "helpers/graph/layout.py + derive_hyperedges.py + extract_relations.py, tests/test_integration_parse_newsletter.py, Makefile advisory scheduling, helpers/misc/gate_query.py"
---

# Wall-time reclaim: FA2 layout kernel, N+1 reads, qa-pytest fixture fan-out

A survey for a successor to the SQL-optimisation arc (2026-11-29). The SQL
arc's shape was: measure a lane, find the pathological mechanism, fix the
call site, re-baseline. This proposal applies the same shape to the lanes
that are now the largest measured walls: one product-path compute kernel,
two read-side query-shape defects, one test-fixture fan-out, and the gate
scheduling/reporting that hides all of it. S1-S5 executed 2026-11-29 (see
the execution record at the end); S6 measure-first and S7 parked. Every
survey-era number below is from the survey and is labelled measured or
estimate.

## Why now

- The full battery is about 21 minutes (qa 624 s, advisory 327 s, perf
  333 s on 2026-11-27). The two biggest single contributors are the qa
  pytest leg (median 517 s, 475-592 over the last 6 runs) and, whenever
  the graph's edge set has changed since the last run, one advisory test
  that spends 85-112 s in the ForceAtlas2 layout solve (280-385 s of a
  346 s median leg).
- The same solve runs on the product path: `POST /api/graph/refresh`
  blocks for the full solve after any edge change (`app.py:3963`).
- Per-test timing IS recorded (`outputs/gate_runs.duckdb` table
  `test_facts`, junit-backed, with worker and phase), but no query surfaces
  per-file or per-worker aggregates, so nobody could see where the pytest
  wall goes.

## Evidence (survey, 2026-11-29)

- **E1 — FA2 solve dominates the live-invariants wall.**
  `tests/test_api_graph_live.py::TestGraphEndpointsLive::test_refresh_resets_connection`
  standalone on a quiet box with a stale sidecar: 87.63 s call; cProfile
  puts 84.87 s cumulative / 75.07 s own time in
  `helpers/graph/layout.py:98` `compute_positions_fa2` (via
  `load_or_compute_positions` `:278`). Rerun with a fresh sidecar: 2.12 s.
  History: 280.78 / 295.43 / 329.00 / 350.67 / 384.88 s in advisory runs
  4872-4797, versus 2.93 s in run 4789.
- **E2 — the solve is memory-traffic bound, not Python bound.**
  Scratch A/B on the live set (22,841 nodes, 89,406 edges, 20 iterations):
  chunk 256 = 187.6 ms/iter (112.5 s per 600), 1024 = 249.2, 4096 = 248.7,
  16384 = 391.0. Output is bit-identical at every chunk size. Each chunk
  does about 14 elementwise passes over a 256x1024 float32 tile and
  allocates several temporaries.
- **E3 — N+1 in `collect_hyperedges`.**
  `helpers/graph/derive_hyperedges.py:1512-1521` runs
  `SELECT DISTINCT participant FROM event_participants WHERE event_id = ?`
  once per event: 2,044 statements, 1.59 s of the dry-run's 2.93 s total
  execute time (cProfile; leg wall 4.55 s unprofiled).
- **E4 — repeated full scans in `extract_relations`.**
  `promote_relation_sidecars` (`helpers/graph/extract_relations.py:3049`)
  calls `apply_edges` six times without `existing=`, so
  `_load_existing_edges` (`:2835`) scans all 86,944 `graph_edges` rows six
  times: 608,608 row objects, 2.93 s cumulative under cProfile in a leg
  whose wall is 5.30 s. The docstring's "~15ms per scan" is stale.
- **E5 — qa pytest wall is a width problem with two fixable humps.**
  Run 4871: 6,946 tests, 1,763 s of serial time over 4 xdist workers
  (410.8 / 404.1 / 411.2 / 537.4 s), pytest wall 560 s. Phase split:
  setup 336 s, call 1,411 s, teardown 17 s. Half the serial time sits in
  the top 80 of 3,841 classes.
  - `tests/test_integration_parse_newsletter.py`: 119-148 s per run across
    6 runs (137 s in 4871). Its `synth_project` fixture (`:155`) is
    function-scoped and each of ~45 tests re-applies the CLI
    (`_run_apply` `:218`, `_run_dry` `:228`).
  - `tests/test_integration_maint_chain.py::TestMaintChain`: 82-111 s per
    run, 7 tests, always on a single worker (loadscope).
  - `tests/test_integration_extract_relations_cli.py`: 34-63 s per run.
  - Six unrelated single tests sit at 10-19 s each across runs
    (`test_parity_harness`, `test_git_search_index`,
    `test_search_tui`, `test_parse_newsletter_analytics` x2,
    `test_fuzz_hyper_hif`) — not yet profiled.
- **E5b — fresh measured run (2026-11-29 09:42, quiet box, load 1.9):**
  458.02 s wall, 6,978 passed, 2 failed. By file (call + setup):
  `test_integration_parse_newsletter.py` 105.5 s (77 entries),
  `test_integration_maint_chain.py` 79.2 s, `test_api_graph_unit.py`
  41.8 s (13.7 s setup over 144 entries), `test_search_tui.py` 33.2 s,
  `test_integration_ts_contract.py` 31.6 s, `test_graph_scale_watch.py`
  29.1 s. The two failures reproduce standalone on HEAD and are not
  from this survey: `tests/test_lint_gates.py::test_ruff_format_footprint_clean`
  (`helpers/graph/name_dedup.py`, `helpers/maintenance/snapshot_db.py`,
  `helpers/misc/swap_fk_gate.py` would be reformatted) and
  `tests/test_fuzz_msgpackio.py::test_invalid_utf8_in_str_chunk_raises_decode_error`.
- **E5c — the qa selection writes into the live tree.** The measured run
  rewrote `findata/Misc/counterparty_worklist.json` (`"Ghost CP Co"`, a
  synthetic test entity; restored with `git checkout`) and overwrote
  `memory/graph_layout.json` with a 6-node layout, which leaves the live
  sidecar stale and forces a full S1 solve on the next graph load. The
  writing tests are not yet identified.
- **E6 — advisory oversubscribes the box.** `live-invariants` runs 4 xdist
  workers (`Makefile:248-250`) while `advisory` runs 3 other jobs in
  parallel (`Makefile:963-965`) on 4 cores. Three live tests take 44-87 s
  in advisory and 10-14 s standalone.
- **E7 — `static_checks` re-parses the corpus per check.** cProfile (21 s
  profiled vs 7.08 s wall): `_c901_suppression_targets` 8.57 s,
  `ast.walk` 1.88M calls, `tokenize` 2.48M tokens. The single-pass cache
  from the `check_perf` arc does not cover these passes.
- **E8 — gate_query mode trap.** `gate_query tests --run N` answers from
  the legacy `tests` table (200 rows: failures plus the slowest). The full
  facts live in `test_facts`, reachable only through `--node`, `--marker`
  or `--slowest`. There is no per-file, per-class or per-worker view.

## Grounded current state

- Perf budgets for `static_checks` (14.0 s) and `extract_relations`
  (10.0 s) were re-baselined on 2026-11-28; neither is a standing red.
  `integrity_check` fell from about 13.5 s to 4.07 s on 2026-11-28.
- YAML already uses the C loader; import tax is at most 1.35 s per CLI.
  Neither is worth a slice.
- Sidecar: `memory/graph_layout.json`, engine `fa2-anchored-numpy`, 600
  iterations, `anchor_samples` 1024.

## Slices

### S1 — FA2 layout kernel (largest payoff)

Replace the per-chunk numpy loop with a fused AVX2+FMA float32 kernel in
the existing `graph_kernels` extension, on the `SB_RUST` auto/on/off
pattern used by the #572 lanes, with the numpy path kept as the fallback
and the parity oracle.

- Contract: identical int positions to the numpy path on the live edge
  set (the sidecar's `engine`/`engine_params` gate decides whether a
  recompute is needed, so the engine string must change with the kernel
  and the first load after landing recomputes once).
- Estimate, NOT measured: 22,841 x 1,024 x 600 = 14.0G pair evaluations.
  At the #572 lanes' efficiency that is a few seconds, versus 85-112 s
  today. A spike measures the real number before any kernel lands.
- Also fix the stale docstring at `app.py:3547-3548` ("~30 s at the
  1.6k-node scale").
- Abort condition: if the spike shows under 5x, stop and report.

### S2 — `collect_hyperedges` event N+1

One grouped query (`event_id, participant` over the events join), regrouped
in Python; keep the `>= 2` member filter and the label format. Dry-run
output must be identical before and after. Small and low risk; it also
runs inside the maint chain. Budget re-tighten after landing.

### S3 — `extract_relations` repeated scans

Load the triple set once in `promote_relation_sidecars` and pass it as
`existing=`, which is what `apply_edges`' docstring already intends.
Dry-run output identical; re-tighten the leg budget.

### S4 — qa pytest fan-out

- `tests/test_integration_parse_newsletter.py`: raise the applied project
  to a class-scoped fixture for the read-only assertion classes; tests
  that mutate (`test_note_not_overwritten_on_rerun`, the idempotency
  tests) keep their own project. Estimate: 137 s serial to roughly 35-40 s.
  Wall gain depends on which worker holds it: up to about 100 s if it is
  on the slowest worker.
- Find and isolate the tests behind E5c (a synthetic entity name and a
  6-node layout reaching live paths); they belong in tmp.
- Profile the six 10-19 s single tests and `TestMaintChain` before
  proposing anything there; report findings in this proposal.

### S5 — advisory scheduling + gate_query aggregates

- `Makefile`: do not schedule `live-invariants` concurrently with the
  other advisory jobs (or cap its workers). Measure advisory wall before
  and after on a quiet box.
- `gate_query`: add a per-run aggregate view (serial seconds by file,
  class and worker, with the slowest-worker figure) and make `tests --run`
  say plainly that it is the legacy 200-row view. A regression test on a
  seeded run.

### S6 — `static_checks` parse reuse (measure first)

Time each check unprofiled, then extend the single-pass cache to the
`tokenize`-based `_c901_comment_lines`/`_def_lines` and the `ast.walk`
scans if the unprofiled split confirms E7's ordering.

### S7 — parked, small

Not sliced unless S1-S6 finish cheaply: `DuckDBRow` per-cell cost
(0.3-0.5 s per 600k-row materialisation, `helpers/core/db_engine.py:53`),
`list.index` in `helpers/graph/stats.py:425`, the 9 ms average statement
in `compact_membership` (not split by statement), `find_cycles`' seven
recursive CTEs at about 1.7 s each (`helpers/graph/query.py:3953`, SQL
shape not yet read).

## Non-goals

- Anything in the `graph_lane_unlocks` section 5 unmet-trigger register.
- Re-tightening perf budgets beyond what each slice actually saves.
- `TestMaintChain`'s step order: it is a genuine ordered chain.

## Validation loop

- Targeted tests only per slice; never a full `make pytest` for a fix.
- One full battery at the end, on the user's go, per
  `doc/procedures/gates.md`; perf timing failures parked.
- Before/after numbers per slice in this file, then archive.

## Execution record (2026-11-29, S1-S5)

- **S1 landed — 10.9x on the solve, ~10x end-to-end.** Rust kernel
  `fa2_repulsion_force` in `Rust/graph_kernels/src/lib.rs` (scalar fallback
  + runtime-gated AVX2 path, rayon over row chunks, 8-lane accumulators,
  deterministic fold; plain scalar was 41.8 ms/kernel-call because the
  branchless loop never auto-vectorized — explicit intrinsics 5.4-6.6 ms).
  Wiring in `helpers/graph/layout.py`: `LAYOUT_RUST` env selector
  (auto/on/off), engine string `fa2-anchored-rust`, kernel lane per
  iteration, numpy lane kept as fallback and oracle. Live 600-iteration
  solve (22,841 nodes): numpy 83.9 s vs rust 7.7 s = **10.9x** (abort bar
  was 5x); product path `load_or_compute_positions` 9.12 s end-to-end vs
  ~84-112 s (stale-sidecar refresh cost drops the same way).
  - Contract revised with the user: int positions are NOT bit-identical —
    600 iterations amplify f32 ulp noise (22,607/22,841 nodes differ, max
    |dx|+|dy| 238 on a 2400 canvas). Geometry parity instead: pairwise
    distance corr 0.9997 (rust vs numpy), edge-length mean/p95 within 0.3%,
    rust replay byte-identical.
  - Bonus correctness fix: the NUMPY lane zeroed the self-cell BEFORE the
    overlap pass, so the overlap term resurrected it at ~1/eps scale and
    injected ulp noise into the damping sums; both lanes now zero AFTER
    the overlap pass (numpy-fixed vs numpy-old product delta: p50 1.4,
    max 66, 187/22,841 nodes >10).
  - Tests: one-iteration numeric oracle vs the numpy chunk-loop arithmetic
    on well-conditioned rows (`tests/test_graph_kernels_parity.py`), byte
    replay + chaos-immune geometry summaries (edge len mean/p95 ±15%,
    locality ratio < 0.75), auto-lane selection pins
    (`tests/test_graph_layout.py`), endpoint tests pin `LAYOUT_RUST=off`.
    S1-S3 combined targeted suite: 170 passed.
- **S2 landed — N+1 gone.** Two grouped scans replace the per-event loop
  (`helpers/graph/derive_hyperedges.py`, `collect_hyperedges`): 2,044
  statements -> 2; collect 1.98 s -> 0.50 s on the live store; event lane
  parity verified (732 events, weights identical).
- **S3 landed — one scan instead of 6-7.**
  `promote_relation_sidecars` (`helpers/graph/extract_relations.py`) loads
  `existing=` once before the per-file loop; each full `graph_edges` scan
  costs 0.235-0.268 s live, so ~1.5 s saved per promote dry-run.
- **S4 premise corrected; the real leaks fixed.** True serial cost of
  `tests/test_integration_parse_newsletter.py` is **9.17 s for 43 tests**
  (fixture 0.17 s/test); the 105-137 s junit figures were xdist
  oversubscription inflation, so the class-scoped-fixture surgery was
  dropped — nothing to reclaim there serially. What the investigation did
  land: (a) E5c's live-tree writer found —
  `tests/test_hyper_incidence.py` `test_alias_tier_resolves_target_entity`
  called the apply path without patching `dh._REPO_ROOT`, leaking
  "Ghost CP Co" into `findata/Misc/counterparty_worklist.json`; now
  pinned to tmp_path, verified clean after a run. (b)
  `tests/test_git_search_index.py::test_cli_accepts_allow_stale_as_noop`
  was walking the LIVE repo's full history for its `--check` leg (8-9 s of
  `git log --numstat`); it now points the check at the fixture repo —
  same flag-parses contract, 9.2 s -> <0.6 s. (c) The other slow singles
  profiled and parked: parity-harness canary = 42 subprocess sides by
  design; fuzz hif = hermetic DuckDB connect per round (~92 ms x 30);
  search-tui 4.1 s; stage6 0.09 s.
- **S5 landed — live-invariants is now exclusive.**
  `tests/run_gate_report.py` marks the advisory `live-invariants` step
  `exclusive=True` (mirrors qa's pytest leg from gate_wall_time_reclaim
  S1, 2026-10-01): the suite's 4 xdist workers co-running with the short
  legs inflated hot tests 3-6x (refresh test 87 s core -> 280-385 s
  in-gate, runs 4797-4872). Exclusive wall measured 176.28 s quiet-box
  vs 228-418 s in-gate before — and in-gate numbers stop being inflated.
  The gate_query aggregates half of S5 shipped separately as #580.
  Standalone run note: 2 failed / 1 skipped are not regressions —
  `test_rw_holder_blocks_a_read_only_opener` is the quack-served
  split-brain guard (its skip sibling documents it), and
  `test_name_dedup.py::TestS2FoldLedgerInvariants::test_ledger_scope_and_variants_gone`
  is live-store drift (the Zetwerk fold lost loose-key certification after
  an exchange sync; needs a fold refresh, an operator data action).
- **Pending on the user's go:** one full battery (then budget re-tightens
  for hyper_derive/extract_relations from measured leg walls, then
  archive). S6 stayed measure-first: cProfile ordering (E7) stands, the
  single-pass-cache extension is parked. S7 stays parked.
