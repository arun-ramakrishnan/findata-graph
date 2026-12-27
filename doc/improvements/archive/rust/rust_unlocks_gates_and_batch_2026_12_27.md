---
title: "Rust unlocks: py_scan write-census and measurement-gated batch ports (gate/perf runners NO-GO)"
status: executed
filed: "2026-12-27"
executed: "2026-12-28"
completed_md: "627"
area: "Rust/py_scan, helpers/maintenance/audit_per_row_writes.py, tests/run_gate_report.py, tests/run_perf_benchmarks.py"
slices:
  - id: S0
    title: "Quiet-box measurement gate (db_maint breakdown, unserved 10/10 maint, clean perf, remaining batch walls)"
    status: executed
    executed: "2026-12-28"
  - id: S1
    title: "Port audit_per_row_writes.py AST census onto Rust/py_scan"
    status: executed
    executed: "2026-12-28"
  - id: S2
    title: "Measurement-gated secondary batch ports (only on a surviving Python-bound wall > 5 s)"
    status: executed
    executed: "2026-12-28"
  - id: S3
    title: "Pre-registered NO-GO: Rust port of the qa/advisory/perf gate runners"
    status: executed
    executed: "2026-12-28"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Rust unlocks: py_scan write-census and measurement-gated batch ports (gate/perf runners NO-GO)

**Date:** 2026-12-27 · **Status:** EXECUTED 2026-12-28 (completed.md #627) ·
**Area:** `Rust/py_scan`, `helpers/maintenance/audit_per_row_writes.py`,
`tests/run_gate_report.py`, `tests/run_perf_benchmarks.py`

**Follows:** `doc/improvements/archive/rust/python_rust_duckdb_expansion_2026_12_27.md`
(#626; S1–S5 executed, S6 unexecuted — no surviving layout/HySC/
ppr_edge_attribution/cosine_knn wall).

## 1. Motivation

Operator observation (2026-12-27): the Python gate runners (qa/advisory/perf)
have slowed substantially over time, and `make perf` appears to struggle with
contention from its own xdist launch. Operator asked whether these should be
ported to Rust, especially perf, before the next batch of Rust ports.

This proposal answers that question with measurements and files only the Rust
ports that survive a pre-registered filter. It deliberately separates three
different things that "gates got slow" conflates:

1. **Python orchestration** (`tests/run_gate_report.py`,
   `tests/run_perf_benchmarks.py`) — a few seconds at most.
2. **Child-process work** (pytest/xdist, Mojo parity, cargo, scipy/LAPACK,
   Python AST/text scans) — 90% of qa and ~60% of advisory.
3. **External CPU saturation** — three `llama-server` embedding daemons with
   `-t 3` each hold load1 4.11–4.43 on a 4-core box even with no gate active.

Slices S0–S3 are ordered: measure first (S0), land the one unambiguous pure-
Python AST port (S1), gate every other candidate behind S0's numbers (S2),
and close the runner-port question with an evidence-backed NO-GO (S3).

## 2. Evidence (measured 2026-12-27, this box)

### 2.1 Gate step tables (baseline run 2026-12-27 11:31:34)

| Gate | Wall | Dominant legs |
|---|---|---|
| `qa` (`outputs/qa_report.md:101710`, run 5303) | 494.9 s | `pytest` **444.57 s (90%)**, `mojo-parity` 41.46 s, `rust-test` 18.05 s, `mojo-test` 16.23 s, `schema-check` 14.23 s, `md-lint` 8.66 s, `static_checks` 7.20 s |
| `advisory` (`outputs/advisory_report.md:139163`, run 5307) | >400 s | `live-invariants` **239.09 s**, `hyper-spectral-check` 57.11 s, `graph-algos` 31.02 s, `rust-clippy` 21.44 s, `perf-smoke` 16.98 s, `write-census` **11.56 s**, `hyper-fresh-check` 9.49 s |
| `perf` (`outputs/perf_report.md`, run 5327 and 5320) | 250.0 s / 260.2 s | 38 sequential subprocesses; **2/38 OK + 36 WARN(contended)** and **7/38 OK + 31 WARN(contended)**; `load1 4.11 > 4 cores` |

`static_checks` is already Rust-backed via `Rust/py_scan`: 29.90 s → 5.94 s
(`static_checks --full`, stdout/stderr line-identical), 7.20 s in qa. The
remaining `write-census` leg is the same class of pure-Python `ast.walk` work
and has not been ported.

### 2.2 Growth over time (`helpers/misc/gate_query.py timing`)

| Leg | 2026-08-31 baseline | Last 12 runs (2026-12) | Driver |
|---|---|---|---|
| `qa` `pytest` | ~65 s wall (187 s serial, `gate_xdist_phase2.md:29`) | median **455.36 s**, range 414–787 s | suite grew 1,944 tests (Aug 20) → 7,731 case rows (run 5303); 20% of serial time in setup (4,447 s of 21,804 s) |
| `advisory` `live-invariants` | **45.5 s** (`gate_xdist_phase2.md:33`) | median **253.81 s**, range 167–689 s | same suite growth + 4 xdist workers on a saturated box |
| `perf` | ~75.6 s quiet (perf 1456 reference, `run_perf_benchmarks.py:176`) | 205–458 s; **10 of last 12 runs FAIL**, both 2026-12-27 runs downgraded to CONTENDED WARN | external saturation, re-baselined budgets |

### 2.3 Contention attribution

- `tests/run_perf_benchmarks.py` has **no xdist and no pytest workers**: 38
  single `subprocess.Popen` calls in `_spawn_and_collect` (:1018), with only
  `l1_betweenness` forking `--jobs 4` (:379). The `CONTENDED` guard
  (`_LOAD_RUN_CEIL = float(os.cpu_count())`, :201) is a *diagnosis* of an
  over-subscribed box, not a contention source.
- Live process census 2026-12-27 22:23 (no gate active, load1 4.43):
  `llama-server` bge-m3-q8_0 (`-t 3`, 25.6% CPU), `llama-server`
  embeddinggemma-2-Q8_0 (`-t 3`), `llama-server` granite-embedding-97M
  (`-t 3`), `helpers/embed_alt.py --unified --parva 4 --port 8734`,
  billion-context node service, and desktop UI daemons. Stopping quack
  alone does **not** remove this load.
- qa and advisory *do* launch `pytest -n auto` (4 workers) in
  `exclusive=True` steps (`tests/run_gate_report.py:283-301`, :438-461) —
  sequenced so they do not overlap short gate legs, but still landing on top
  of the embedding daemons. That, plus suite growth, explains the wall rise;
  Python interpreter speed is not the bottleneck.

### 2.4 Remaining Python walls considered for Rust

| Surface | Measured wall (2026-12-27) | Inner loop | Expected Rust gain |
|---|---|---|---|
| `audit_per_row_writes.py` (advisory `write-census`) | 11.56 s | `ast.walk` + parent map + nested-loop checks over `helpers/**/*.py` | **High** — `Rust/py_scan` already parses with `ruff_python_parser` in parallel |
| `harvest_conversations.py --check` | 10.8 s warm (`_dsh_index_lag` 7.72 s, `_dsh_read_log` 6.25 s / 210,273 calls) | zstd decompress + `orjson` (both Rust-backed); `_dsh_log_max_seq` decompresses whole logs just to read max `seq` | Low — algorithmic tail-read / file-level parallelism, not a Rust port |
| `hyper_communities.py` | 7.64 s (HySC 4.81 s) | hypergraphx Python/numpy EM | Low — tiny wall, high port cost |
| `derive_insights.py findata --no-notes` | 4.90 s (`_extract_sections` 4.28 s) | Python `re`/string loops | Low — `re` is C; below the 5 s filter |
| `helpers/graph/hyper_spectral_cluster.py` (`hyper-spectral-check`) | 57.11 s | `scipy.linalg.eigh(lap.toarray())` per order | None — compiled LAPACK; lever is sparse `eigsh`/fewer orders |
| `tests/run_gate_report.py` / `tests/run_perf_benchmarks.py` | <2 s own CPU | ThreadPoolExecutor(4) + subprocess streaming / serial `Popen` | None — see S3 |

## 3. Design

### S0 — Quiet-box measurement gate (precondition, no code)

Run after the operator's embedding jobs finish, with quack stopped and
restarted after (operator ruling 2026-12-27: quack may be stopped freely;
embed daemons stay running during this arc):

1. Per-store `db_maint` timing breakdown (`helpers/maintenance/db_maint.py:144`
   `SIDECAR_DUCKDB`: BACKUP/CHECKPOINT/VACUUM per file) — read-only profile.
2. Unserved 10/10 `make maint` re-time, to retire the stale 345.1 s /
   22.92 s `stamp-centrality` figures (`outputs/maint_report.md`).
3. A clean `make perf` baseline (38 legs) and solo timings for the S2
   candidates, recorded in §6.

**S1–S2 do not execute until S0's numbers are filed.** The 2026-12-27
numbers above are load-inflated and serve only to rank candidates.

### S1 — Port `audit_per_row_writes.py` onto `Rust/py_scan`

- Extend `Rust/py_scan/src/lib.rs` with a
  `#[pyfunction] per_row_write_candidates(paths, root)` export built on the
  existing `ruff_python_parser` parse and the loop-write / SQL-literal
  extraction used by `duckdb_cap_violations` (:633), parallelized with
  `py.detach(|| paths.par_iter()...)` (the pattern of `parse_py_units`, :146).
- Emit tuples matching `helpers/maintenance/audit_per_row_writes.py::_loop_write_hits`:
  `(file, line, loop_line, kind, call, verb, conn, engine)`; Python keeps all
  report formatting, `--json`, and the advisory exit-0 contract.
- Wire behind `PY_SCAN_RUST=auto` with `_py_scan_kernel()` (same convention as
  `static_checks.py`), keeping the current Python implementation as the
  `=off` oracle.
- Projection: `write-census` 11.56 s → ≤1.5 s, exact JSON parity on the
  live `helpers/` tree.

### S2 — Measurement-gated secondary batch ports

Only a candidate that (a) measures **>5 s solo** on the S0 quiet box AND
(b) has a **Python-interpreter-bound inner loop** (not C/Rust/LAPACK/I/O)
may be ported, in its own sub-slice with an `=off` Python oracle and exact
parity check. Current pre-registered verdicts from §2.4: `harvest_conversations`
NO-GO as a Rust port (fix algorithmically instead — read only the tail for
`_dsh_log_max_seq`, parallelize file decode), `hyper_communities` NO-GO,
`derive_insights` NO-GO, `hyper_spectral_cluster` NO-GO. If none survives,
S2 closes as a recorded NO-GO with S0's numbers.

### S3 — Pre-registered NO-GO: Rust port of the gate/perf runners

Rejected with evidence, not deferred:

- `tests/run_gate_report.py` is a `ThreadPoolExecutor(max_workers=min(jobs,
  len(steps)))` (`run_gate` :654) spawning subprocesses and streaming logs.
  Its own CPU cost is <2 s of a 495 s qa wall. A Rust rewrite leaves pytest
  (444.57 s), Mojo parity (41.46 s), and live-invariants (239.09 s) untouched.
- `tests/run_perf_benchmarks.py` is a serial loop of 38 subprocesses; its own
  overhead is milliseconds per leg. The FAIL/CONTENDED pattern is external
  load (§2.3), not runner overhead or self-xdist.
- **Alternative that actually addresses gate wall:** cap xdist workers to
  free cores (`-n 2` or `OMP_NUM_THREADS`/`--jobs` tuning) and/or schedule
  embedding loads outside gate windows. Both are operational/scheduling
  levers, out of scope for a Rust port; recorded here so the next session
  does not re-litigate the language choice.

## 4. Acceptance criteria & shakedown

1. **S0 recorded before S1/S2 code**: §6 Execution log carries the per-store
   `db_maint` breakdown, unserved 10/10 maint wall, and clean `make perf`
   row count; each timing is a best-of-3 or explicitly marked single run.
2. **S1 parity**: `.venv/bin/python3 helpers/maintenance/audit_per_row_writes.py
   --json` byte-identical between `PY_SCAN_RUST=auto` and `PY_SCAN_RUST=off`
   on the live tree; `cargo test --workspace`, `cargo clippy --workspace --
   -D warnings`, `cargo fmt --check`, `make rust-deny` clean.
3. **S1 wall**: advisory `write-census` leg ≤1.5 s (3 quiet-box runs),
   no regression in `static_checks --full` or `rebuild_script_search`.
4. **No gate run per slice**: one full `make qa` on operator go after S1
   (and S2 if executed), per `doc/procedures/gates.md`; fixes validated by
   targeted legs only.
5. **S2 admission**: each candidate's Go/No-Go ruled by S0's measured wall
   and inner-loop attribution, with the raw numbers in §6 — no speculative
   port.
6. **S3 verdict stands** unless a new measurement shows >10 s of own-CPU
   orchestration in `run_gate_report.py` or `run_perf_benchmarks.py`.

| Projected outcome | Today (load-inflated) | After S0+S1 |
|---|---|---|
| `write-census` advisory leg | 11.56 s | ≤1.5 s |
| `static_checks --full` | 5.94 s (Rust-backed) | unchanged |
| `qa` own orchestration | <2 s | <2 s (not ported) |
| unserved 10/10 `make maint` | 345.1 s (2026-12-26) | measured in S0 |
| `make perf` clean baseline | 2/38 OK, 36 WARN(contended) | measured in S0 |

## 5. Risks

- **Load-inflated S0 numbers** — embedding daemons stay up per operator
  ruling; S0 must record `load1`, `/proc/pressure/cpu`, and active lane
  heartbeats beside every timing, and treat relative per-store breakdown
  (not absolute budgets) as the decision input for S2.
- **AST parity drift in S1** — `ruff_python_parser` vs Python `ast` differ on
  edge cases (`ast.unparse` of `f.value` for `conn`, `is_duckdb_conn` guard
  detection, nested-loop pruning). Mitigation: exact JSON diff over the
  entire live `helpers/` tree plus synthetic fixtures for each branch,
  `=off` oracle retained.
- **Serving interaction in S0** — stopping quack briefly interrupts the live
  wire; restart immediately after the 10/10 maint and verify `/api/graph/stats`.
- **Scope creep to gate capacity** — capping xdist workers or throttling
  embed daemons lowers wall but changes gate verdicts/budgets; explicitly
  excluded here (§6), operator call.

## 6. Non-goals

- **No Rust port of `tests/run_gate_report.py` or `tests/run_perf_benchmarks.py`**
  (S3 NO-GO), and no change to xdist `-n auto` / `exclusive` sequencing.
- **No operational throttling of `llama-server` / `embed_alt.py`**, no change
  to perf's `CONTENDED` refusal policy or budgets.
- **No `db_maint` parallelism/port** — S0 measures the per-store breakdown
  only; any parallelization is a separate proposal if a measured wall
  justifies it.
- **No algorithmic rewrite of `harvest_conversations` or
  `hyper_spectral_cluster`** — noted as the correct non-Rust levers for
  their respective walls, deferred to their owning lanes.
- **No change to `Rust/graph_kernels` or #626's unexecuted S6** — no
  surviving layout/HySC/ppr_edge_attribution/cosine_knn wall was found.

## 7. Execution log

- **S0 (2026-12-28, executed):** quiet-box measurements after embed runs
  finished (quack down for maint/db_maint timings, restarted before perf).
  Load 0.66→3.88/4 cores during the window (one bge-m3 llama-server still
  resident; no embed job saturating the box).
  - `db_maint.py` real run (`--db memory/research.duckdb`, backup_sidecars
    ON): **267.22 s** wall. Breakdown: primary `research.duckdb`
    CHECKPOINT+VACUUM+integrity+fk **0.55 s** (integrity 0.22 s); sidecar
    estate **1.12 s** total (14 stores; `convo_search.duckdb` checkpoint-only
    0.35 s, rest ≤0.12 s; only `graph.xdist-shared`/`agent_traces`/`sources`/
    `model_usage` VACUUM by registry and all near-instant). The dominant wall
    is the backup set (`convo_search` 826M, `embed_store` 425M, `bili_index`
    727M, `memory_sidecars` tar 346M, `convo_corpus` tar, corpus, graph-cache
    maintenance) — ~266 s of 267.22 s — not VACUUM/ANALYZE compute.
  - Unserved 10/10 `make maint` (quack stopped, restarted after): **384.79 s**
    (`outputs/maint_report.md` 2026-12-28 07:44:15). Steps: convo-fresh 2.42 s,
    convo-rebuild 50.82 s, db_maint 285.03 s, rederive-hyper 6.38 s, snapshot
    8.82 s, graph-rebuild 2.23 s, stamp-centrality 23.75 s, csr-rebuild 0.79 s,
    snapshot duckdb parquet mirror 2.50 s, snapshot duckdb .zst backup 1.53 s.
  - Clean `make perf` (quack up): **221.56 s, 38/38 passed, 0 WARN(contended)**
    (2026-12-28 07:47:10 start). Confirms perf is clean when the box is quiet.
  - Solo batch-wall candidates (load 2.7–3.9): `audit_per_row_writes.py --json`
    5.40 / 5.40 / 4.69 s real (200 per-row sites, 57 files) — pure-Python AST
    walk, same class as `py_scan`; `harvest_conversations.py --check` 18.36 s
    real (rc=1, corpus stale/orphan drift reported) — zstd/orjson already
    Rust-backed, not a Rust-port candidate; `derive_insights.py findata
    --no-notes` 5.56 / 5.58 / 4.58 s real (rc=0) — borderline wall, Python
    re/string loops.
- **S1 (2026-12-28, executed):** `py_scan.per_row_write_candidates(paths,
    root)` added in `Rust/py_scan/src/lib.rs` (ruff parse, `py.detach` +
    rayon `par_iter`, innermost-loop attribution, `is_duckdb_conn` engine-guard
    override, UNNEST-in-duckdb-branch skip — mirroring `_loop_write_hits` /
    `_inside_nested_loop` / `_engine_guard`); `helpers/maintenance/audit_per_row_writes.py`
    wired behind `PY_SCAN_RUST=auto` with the Python census kept as the
    `=off` oracle, and `census()` sorts hits by `(file, line, loop_line, kind,
    call, verb, conn, engine)` so both lanes emit one deterministic order
    (the text report already re-sorts). `ty.toml` override extended to the
    new importer. Validation: `cargo test -p py_scan` 6 passed (incl.
    `per_row_writes_innermost_loop_and_engine_guard`), `cargo clippy -p
    py_scan -- -D warnings` clean, `cargo fmt --check` clean, `make rust-deny`
    ok, `make types` rc=0, targeted pytest
    `tests/test_rebuild_script_search.py -k py_scan` 4 passed. **Parity:
    `--json` byte-identical auto vs off on the live tree (44,568 bytes,
    200 per-row sites / 57 files, 17 batched, 10 sqlite-fallback). Wall
    (load 2.6/4, best-of-3): auto 0.15/0.15/0.14 s vs off 4.50/4.29/4.23 s
    (~29x); advisory `write-census` leg target ≤1.5 s met.**
  - S2 ruling by S0: no >5 s candidate with a Python-interpreter-bound inner
    loop except `write-census` (already S1). `harvest_conversations` stays
    NO-GO as a Rust port (algorithmic tail-read / file-level parallelism only);
    `derive_insights`/`hyper_communities`/`hyper_spectral_cluster` remain NO-GO
    per §2.4. `db_maint` wall is backup I/O, not a Rust compute target.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-27 11:31:34 | `make qa` (run 5303) | 494.9 s, 16/18 | `pytest` 444.57 s, `static_checks` 7.20 s, `mojo-parity` 41.46 s |
| 2026-12-27 11:42:09 | `make advisory` (run 5307) | `live-invariants` 239.09 s, `write-census` 11.56 s, `hyper-spectral-check` 57.11 s | `gate-timing-watch`, `convo-fresh-check`, `lint-audit` parked/fixed separately |
| 2026-12-27 11:52:45 / 14:31:23 | `make perf` (runs 5320 / 5327) | 260.2 / 250.0 s; 7/38 + 31 WARN / 2/38 + 36 WARN | `load1 4.11 > 4 cores`, external saturation |
| 2026-12-27 22:23 | `ps` live census + `uptime` | load1 4.43, 4 cores | 3 × `llama-server -t 3`, `embed_alt.py --parva 4`, no gate active |
| 2026-12-27 | `gate_query timing --leg pytest / live-invariants --last 12` | median 455.36 s / 253.81 s | vs 2026-08-31 baselines 65 s / 45.5 s |
| 2026-12-26 18:38:48 | `make maint` (10/10 real run) | 345.1 s; `db_maint` 248.14 s, `stamp-centrality` 22.92 s | last unserved 10/10 baseline, pre-S1–S3 |
| 2026-12-27 11:26:53 | `make maint` (7/10 + 3 skipped served store) | 255.3 s; `db_maint` 228.69 s | post-S1–S5, no unserved 10/10 re-time yet |
| 2026-12-28 07:33:04 | `db_maint.py` (backup_sidecars ON, quack down) | 267.22 s wall; primary 0.55 s, sidecar estate 1.12 s | load 2.09/4; wall = backup set I/O, not CHECKPOINT/VACUUM |
| 2026-12-28 07:37:52 | `make maint` (unserved 10/10, quack down) | 384.79 s; db_maint 285.03 s, stamp-centrality 23.75 s | 10/10 ok; quack restarted after |
| 2026-12-28 07:47:10 | `make perf` (quack up, clean) | 221.56 s, 38/38 passed | load 1.75/4 start, 0 CONTENDED |
| 2026-12-28 07:45-07:46 | `audit_per_row_writes.py --json` (x3) | 5.40 / 5.40 / 4.69 s real | load 2.7–3.9; 200 per-row / 57 files |
| 2026-12-28 07:45:14 | `derive_insights.py findata --no-notes` (x3) | 5.56 / 5.58 / 4.58 s real | rc=0; load 2.7–3.9 |
| 2026-12-28 07:45:xx | `harvest_conversations.py --check` | 18.36 s real | rc=1 (corpus stale/orphans); load 3.88/4 |
| 2026-12-28 08:09:39 | `audit_per_row_writes.py --json` auto vs `PY_SCAN_RUST=off` (x3 each) | auto 0.15/0.15/0.14 s; off 4.50/4.29/4.23 s; `--json` byte-identical | S1; load 2.6/4; 44,568 bytes both lanes |
