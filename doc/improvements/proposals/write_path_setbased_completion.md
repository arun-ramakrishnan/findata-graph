---
title: "Write-path set-based completion — convert wrapped per-row write lanes to UNNEST"
status: proposed
filed: "2026-11-28"
executed: null
completed_md: null
area: "helpers/maintenance/audit_per_row_writes.py (new) + helpers/core/vec_search.py, helpers/maintenance/exchange_sync.py, helpers/maintenance/index_sync.py, helpers/maintenance/ingest_nse_xbrl.py, helpers/maintenance/harvest_conversations.py"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Write-path set-based completion — convert wrapped per-row write lanes to UNNEST

**Date:** 2026-11-28 · **Status:** PROPOSED ·
**Area:** write-path bulk writers (`helpers/core/vec_search.py`,
`helpers/maintenance/exchange_sync.py`, `helpers/maintenance/index_sync.py`,
`helpers/maintenance/ingest_nse_xbrl.py`, `helpers/maintenance/harvest_conversations.py`) + new
advisory census tool `helpers/maintenance/audit_per_row_writes.py`.

## 1. Motivation

`sql_write_txn_autocommit.md` (#577) established the transaction law for
file-backed DuckDB (outside a txn, each statement is a durable commit ≈
fsync, ~5–6 ms, vs ~0.7–0.9 ms in-txn) and wrapped the recurring ≥1k
autocommit lanes in `write_txn`. But **inside** the transaction, the lanes
still write one row per statement. The addendum in
`sql_duckdb_perf_audit.md` measured the set-based end of the spectrum:
`INSERT … SELECT` / `UPDATE … FROM UNNEST` at 0.47 s fresh / 1.57 s
idempotent vs 145.5 s for 22,135 plain INSERTs (~950×). The wrapped lanes
are now transactionally correct but still pay per-statement overhead inside
the txn; converting them to single-statement `UNNEST` inserts removes that
overhead entirely.

Measured lane shapes and sizes (census, `helpers/maintenance/audit_per_row_writes.py`):

| Lane | Wrapper | Columns | Rows |
|---|---|---|---|
| `exchange_sync._fold_one` (`:801`) | `write_txn` | 8 | ≤52,560 |
| `vec_search._write_mirror` | `write_txn` | DELETEs + INSERT | ≤19,390 |
| `index_sync` fold (`:305`) | `write_txn` | 10 | ≤14,210 |
| `ingest_nse_xbrl.apply_rows` (`:195`) | `with conn:` | 10 | 10²–10³ |
| `harvest.Store.commit` (`:245/:253`) | `write_txn` | `sql_lit` OR REPLACE | 10¹–10³ |

The set-based pattern is proven in-repo: `bhavcopy_repin.py:73-79`
(`_BHAVCOPY_INSERT_SQL`) uses `UNNEST(?::TYPE[])` per column with
`list(zip(*rows, strict=True))`.

## 2. Evidence (measured 2026-11-28, this box)

Benchmark `/mnt/data/tmp/opencode/arc577_writebench.py` replicates the four
lane shapes (exchange_listings 52k, vec mirror 19k, index 14k, ingest 3k)
comparing per-row-in-txn vs single-statement UNNEST:

| Configuration | per-row (in txn) | set-based UNNEST | Speedup |
|---|---|---:|
| `exchange_listings` shape (8 cols, 52k) | 35.067 s | 0.204 s | 171.7× |
| `vec_search` mirror shape (19k) | 9.147 s | 0.056 s | 164.4× |
| `index_sync` fold shape (10 cols, 14k) | 12.021 s | 0.072 s | 167.6× |
| `ingest_nse_xbrl` shape (10 cols, 3k) | 2.638 s | 0.014 s | 193.1× |

All four lanes show ≥164× wall improvement; per-row-in-txn costs become
noise (≤0.2 s even at 52k rows). Adopt set-based UNNEST for the wrapped
lanes; keep the transaction wrapper unchanged.

Non-goal lane shapes (the deliberately-kept per-row sites from §6) were
benchmarked with the same harness (`/mnt/data/tmp/opencode/arc577_nongoal_bench.py`)
and also show large set-based wins — so the conversion was extended to them
(§6 now records what was converted, not what was kept):

| Configuration | per-row (in txn) | set-based UNNEST | Speedup |
|---|---|---:|
| `extract_relations.py:3704` D5 UPDATE-by-id (1,507) | 0.915 s | 0.007 s | 140.6× |
| `seed_nic2008` concepts INSERT (1,301) | 1.060 s | 0.013 s | 82.5× |
| `shareholding_sync` invested_in upsert (2,000) | 6.145 s | 0.027 s | 226.6× |
| `derive_indices.close_superseded` UPDATE 3-key (31) | 0.025 s | 0.002 s | 10.2× |
| tail 100 UPDATE-by-id | 0.059 s | 0.003 s | 21.0× |

## 3. Design

- **S1 — census as a repo tool (done).** `helpers/maintenance/audit_per_row_writes.py`
  (AST-based, repo-relative, exit 0 advisory, `--json` mode) + `make write-census`
  target (`.PHONY` entry added; target follows the `static-checks` block). Baseline
  2026-11-28: 191 per-row write sites in 54 files; 13 executemany-batched sites. The
  census is engine-aware: a write loop under an `is_duckdb_conn` guard is tagged
  `[sqlite]` (per-row fallback, non-DuckDB only) or `[duckdb]` (guarded branch);
  UNNEST batch loops in the duckdb branch are excluded from the per-row count
  (they are set-based, one statement per layer/partition). This
  is the reviewer checklist for the #577 follow-up rule ("every raw duckdb.connect bulk
  writer must run inside write_txn"). Added as advisory step `write-census` in
  `tests/run_gate_report.py` (S3).
- **S2 — set-based conversion of the five wrapped lanes (done).** Per-row loops
  replaced with single-statement `INSERT … SELECT FROM UNNEST(?::TYPE[])` per column,
  preserving column order, placeholder typing, and idempotent last-wins / OR REPLACE
  semantics (census after: 185 sites / 52 files):

  1. `exchange_sync._fold_one` — 8 cols, `write_txn`-wrapped → `UNNEST(?::varchar[])`×7 + `?::date[]`.
  2. `vec_search._write_mirror` — DELETEs set-based (`WHERE row_key IN (SELECT unnest(?::varchar[]))`); executablemany→`INSERT … SELECT unnest(?::varchar[]), unnest(?::float[dims][])`; prefix delete loop kept (per-prefix, not per-row).
  3. `index_sync` fold — 10 cols → pending-list pre-filter + `UNNEST(?::varchar[])`×8 + `?::date[]`×2; `stats["inserted"]` preserved.
  4. `ingest_nse_xbrl.apply_rows` — 10 cols, `with conn:` → engine-aware: DuckDB (`is_duckdb_conn`) uses `UNNEST(?::varchar[])`×6 + `?::double[]` + `?::json[]` + `?::boolean[]`; SQLite-legacy path keeps the per-row loop.
  5. `harvest.Store.commit` — `sql_lit` OR REPLACE literal SQL → one multi-row VALUES statement per table (keeps quack-wire literal compatibility).

  Each conversion keeps the existing transaction wrapper (no new autocommit exposure),
  keeps the same column/type contract, and is validated by parity (row counts and
  content identical before/after on a cloned store) and by the existing targeted tests.

- **S3 — advisory wiring (done).** `Step("write-census", (_PY, "helpers/maintenance/audit_per_row_writes.py"))` added to the advisory gate (`tests/run_gate_report.py`), report-only.
- **S4 — engine-aware census tagging (done).** `helpers/maintenance/audit_per_row_writes.py`
  builds a parent map per file and climbs from each write site to find an enclosing
  `is_duckdb_conn` guard:
  - `[sqlite]` — the write loop sits in the guard's `else` fallback; it is per-row
    but runs only on non-DuckDB connections (6 sites tagged: `seed_nic2008:683`,
    `derive_indices:308`, `extract_relations:3719`, `shareholding_sync:905/963`,
    `algorithms:1419` — the last pre-existing).
  - `[duckdb]` — a per-row loop inside the guarded branch (would indicate a
    per-row-on-DuckDB regression; currently 0).
  - UNNEST batch loops in the duckdb branch are excluded from the per-row count
    (set-based, one statement per layer/partition — e.g. `seed_nic2008:660`).
  - `--json` gains `sqlite_fallback_count` / `duckdb_guard_count`.
  Result: 185 sites / 52 files, of which 6 are sqlite-only fallbacks; the DuckDB
  path has zero remaining per-row write loops.
- **S5 — non-goal lane conversions (done).** The §6 "deliberately-kept" sites were
  benchmarked (§2 table: 10.2×–226.6×) and converted with the same engine-aware
  pattern (DuckDB set-based, SQLite fallback loop preserved):
  `extract_relations.py:3704` D5, `seed_nic2008` new-roster per-depth-layer
  (single-statement whole-batch insert violates the `broader_id` self-FK — DuckDB
  checks FKs per row against statement-start state), `derive_indices.close_superseded`,
  `shareholding_sync.apply_candidates` (entities + `graph_edges` upsert; `symmetric`
  is a DuckDB reserved word and is now quoted in both branches). ≤10² tail kept as
  loops (21× ≈ 56 ms on 100 rows = noise). Validated: duckdb smoke (all lanes OK,
  idempotent reruns) + `pytest` 147 passed + lint-audit/static-checks/md-lint green.

## 4. Acceptance criteria & shakedown

1. `make write-census` runs in <5 s and prints the site census (exit 0).
2. For each of the five lanes: `pytest tests/test_<lane-specific>` targeted suites pass
   before and after conversion; same row counts and content on a cloned store.
3. `make lint-audit`, `make static-checks`, `make md-lint`, `git diff --check` green.
4. Microbench (re-run `arc577_writebench.py` in repo form) shows ≥3× wall improvement
   on replicated lane shapes; the lane copy is kept in `doc/local/perf/` if it earns a
   permanent home.

## 5. Risks

- **UNNEST typing** — `??::TYPE[]` casts must match column types exactly; a wrong cast
  raises BinderException. Mitigation: build the SQL from the resolved column list and
  validate with a `DESCRIBE` before INSERT.
- **quack wire** (`harvest.Store.commit`) — applications that do not support `UNNEST`
  array parameters may break; keep the `sql_lit` escape intact and verify with the
  existing harvest tests.
- **Idempotency** — OR REPLACE / last-wins semantics must be preserved; the
  `UPDATE … FROM UNNEST` form used in bhavcopy is the template.

## 6. Non-goals

- No change to `write_txn` itself, no new autocommit paths, no schema changes.
- The original deliberately-kept per-row sites were benchmarked (see §2
  non-goal table) and converted where the set-based win carries: `extract_relations.py:3704`
  (D5 venture props-converge), `seed_nic2008` new-roster INSERT (per depth layer —
  the self-FK on `broader_id` forbids one big statement: DuckDB checks FKs per
  row against statement-start state, so a child in the SAME statement would
  violate FK; depth-split keeps parents-first and is still set-based),
  `derive_indices.close_superseded`, and `shareholding_sync` `apply_candidates`
  (entities + `graph_edges` upsert). The ≤10² tail lanes are kept as loops
  (21× on 100 rows ≈ 56 ms saved — noise; conversion would add engine-aware
  branches for no measurable run cost).
- Engine-aware fallback: each converted lane keeps its per-row loop for SQLite
  connections (`is_duckdb_conn(conn)` → set-based; else loop). `symmetric` is a
  DuckDB reserved word — the shareholding `graph_edges` column is quoted
  (`"symmetric"`) in both branches; the old unquoted SQL would not have parsed
  on DuckDB.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-11-28 | census (audit_per_row_writes.py) | 191 sites / 54 files; 13 batched | baseline |
| 2026-11-28 | arc577_writebench.py | listings 171.7×; vec 164.4×; index 167.6×; ingest 193.1× | background shell sh_2221fa34d001qwdLf2rQjQ3Z3D |
| 2026-11-28 | census after S2 | 185 sites / 52 files; 13 batched | -6 sites: fold/add/apply_rows/Store.commit/vec del loop; sqlite fallback loop retained (engine-aware) |
| 2026-11-28 | census engine-aware tagging | 185 sites / 52 files; 6 sqlite-fallback, 0 duckdb-branch | `audit_per_row_writes.py` now marks loops under `is_duckdb_conn` guards: `[sqlite]` fallback (per-row, non-DuckDB only), `[duckdb]` guarded-branch; UNNEST batch loops in the duckdb branch are excluded from per-row count. Tagged: seed_nic2008:683, derive_indices:308, extract_relations:3719, shareholding_sync:905/963, algorithms:1419 |
| 2026-11-28 | pytest lane suites | 89 passed | exchange_sync/index_sync/vec_search/ingest_nse_xbrl/harvest tables/bili/verbose/zcode_rollout; incl duckdb set-based idempotency test |
| 2026-11-28 | arc577_nongoal_bench.py | extract_relations 140.6×; seed_nic2008 82.5×; shareholding 226.6×; close_superseded 10.2×; tail 21.0× | non-goal lane shapes; per-column `unnest(?::TYPE[])` in SELECT list; `"symmetric"` quoted |
| 2026-11-28 | nongoal_smoke.py (duckdb) | all OK | set-based branches: D5 update-by-id, converge_scheme depth-layer insert (2067 rows, idempotent ×2, no orphan broader_id), apply_candidates entities+upsert (written=3, rerun idempotent), close_superseded (closed=3, rerun 0) |
| 2026-11-28 | pytest non-goal suites | 113 passed | test_shareholding_sync / test_seed_nic2008 / test_derive_indices |
| 2026-11-28 | pytest extract_relations suites | 34 passed | test_extract_relations_v2 / test_extract_relations_apply |
