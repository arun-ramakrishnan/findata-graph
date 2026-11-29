---
title: "gate_query: one test-facts table, honest `tests --run`, per-file/class/worker aggregates"
status: "executed"
filed: "2026-11-29"
executed: "2026-11-29"
completed_md: "580"
area: "helpers/misc/gate_query.py, tests/test_gate_query.py, AGENTS.md gate_query block"
---

# gate_query: one test-facts table, honest `tests --run`, aggregates

The per-test facts for every gate run are already stored twice in
`outputs/gate_runs.duckdb`: the legacy `tests` table and the newer
`test_facts`. The `gate_query tests --run N` branch reads the older one,
returns at most 200 rows in pytest execution order (the fastest first),
and prints nothing that says so. This proposal removes the duplicate
table with no compatibility shim, makes `tests --run` answer from the
full facts, and adds the per-file, per-class and per-worker aggregates
that the pytest wall-time survey had to query by hand. Executed on the
same day as an operator-requested follow-on, S6, stopped retaining the
per-run junit copies (see the execution record).

## Correction to the survey wording

The survey called this a "legacy 200-row table". That is wrong in one
part and right in another. The table is not small: it holds 1,037,105
rows over 449 runs. The 200-row cap is in the CLI branch, not the table.
What is true is that the branch silently answers from a capped,
unordered slice.

## Evidence (read-only queries on outputs/gate_runs.duckdb, 2026-11-29)

- **E1 — two tables, same rows.** `tests` (7 columns, DDL at
  `helpers/misc/gate_query.py:133`) holds 1,037,105 rows, all with
  `leg = 'pytest'`. `test_facts` holds 1,037,042 rows, all with
  `artifact_schema = 'test-facts.v1'`.
- **E2 — one writer feeds both.** `_store_junit_rows` (`gate_query.py:1439`)
  derives both tables from the same `jfacts`, and both rotate through the
  same keep lists (`:1511`, `:2684`, `:2741`). Every junit run is
  duplicated byte for byte on the shared columns.
- **E3 — the only rows that are not duplicated are 63 text-parsed
  failures.** 63 rows over 30 runs exist in `tests` and not in
  `test_facts`: runs 2104-2141 (qa), 2273-2283 (advisory), 2482, 2503,
  3488 (maint). They come from the `-ra` summary fallback at
  `gate_query.py:1652`, which writes only `tests`. None of those 30 runs
  has a retained junit (`artifact_dir` is NULL), so they cannot be
  re-derived.
- **E4 — `test_facts` has no null file and no duplicates.** 0 rows with
  `file IS NULL`, 0 duplicate `(run_id, node_id)`, 1,535 rows with
  `worker IS NULL`. There is nothing in `tests` that `test_facts` needs.
- **E5 — the legacy branch hides the answer.** `cmd_tests`
  (`gate_query.py:2236`) selects `node_id, outcome, seconds, err_head`
  with `LIMIT 200` and no `ORDER BY` unless `--slowest` is passed. On run
  4871 (6,946 tests, 560 s wall) that is 200 of 6,946 rows.
- **E6 — the aggregates do not exist as a command.** The survey's
  per-file, per-class and per-worker numbers for run 4871 (worker loads
  411 / 404 / 411 / 537 s; `tests/test_integration_parse_newsletter.py`
  137 s; phase split setup 336 s, call 1,411 s, teardown 17 s) came from
  a throwaway script against the database, not from `gate_query`.
- **E7 — nine read sites still use `tests`.** `_pick_run` `:1682`,
  `cmd_latest` `:1723` (outcome counts in the digest),
  `cmd_failures` `:1848`, `cmd_recent` `:1917` and `:1964` (PASS/FAIL
  status), `cmd_grep` `:2588`, plus `cmd_tests` `:2236`, the fallback
  writer `:1652` and `_store_junit_rows` `:1444`. `_compare_facts` `:2012`
  and `_test_history_rows` already read `test_facts`.

## Design

- One table. `test_facts` is the only per-test store.
- The text fallback keeps working. When a run has no junit, the `-ra`
  parse writes failure rows into `test_facts` with
  `artifact_schema = 'test-facts.text-ra'`, `file`, `phase`, `worker` and
  `seconds` NULL. The schema column is what tells a reader the row is
  incomplete.
- No compatibility view. The operator ruled one out on 2026-11-29: no
  gate runs are planned in the meantime, so the table is dropped and every
  reader moves in the same arc.
- `tests --run N` returns facts, slowest first, with a default `--limit`
  of 50 and a line that states how many rows the run has and how many are
  shown. No silent cap.
- A new `--group-by file|class|worker` option prints the aggregates.
  Default limit applies to the group rows too.

## Slices

- **S1 — migrate the 63 text-parsed rows, drop the table.**
  Move the E3 rows into `test_facts`, `DROP TABLE tests`. Point the
  fallback writer at `test_facts`. Remove `tests` from the schema
  constants, `_HEAL_TABLES`, the child drop lists and the rotate lists.
  Delivered as
  an idempotent step at the end of `connect()`, so an existing index
  upgrades on its next open.
- **S2 — move the nine read sites to `test_facts`.** Outcome counts must
  count each row once. Status checks keep `outcome IN ('failed','error')`.
  `cmd_grep` keeps matching `err_blob LIKE`.
- **S3 — honest `tests --run`.** Read `test_facts`, return the full column
  set in `--json`, default sort slowest first, print the shown/total line.
  Keep `--outcome` and `--slowest`.
- **S4 — aggregates.** `--group-by file`, `class` (second `::` segment of
  `node_id`, `(module)` for a bare test) and `worker`. Each group prints count, serial seconds, setup
  and call seconds, and failures. `--json` returns the same rows.
- **S5 — tests and docs.** Seeded-database tests in
  `tests/test_gate_query.py` for a run with more than `--last` tests, for
  a text-fallback run, and for each group-by. Update the `gate_query`
  example block in `AGENTS.md` with the aggregate command.
- **S6 — stop retaining per-run junit copies (added at execution).** The
  operator asked whether the junit duplication was gone and ruled: remove
  the files, the index holds the facts.

S1 and S2 land together: once the table is gone, every reader has to be
moved in the same change. S3 and S4 are independent of each other.

## Risks

- Dropping `tests` on an index that another process holds open. `refresh`
  already heals in place. The drop is idempotent and re-runs on open.
- **S6 breaks two readers of the retained copy.** All 419 indexed runs
  with facts were ingested FROM the retained copy (0 staging-sourced), and
  a full re-parse re-derived each run from it. Both are handled below.- Something outside `helpers/misc/gate_query.py` reads `tests` by SQL. A
  repo grep for `FROM tests` and `INTO tests` outside `tests/` found no
  other Python reader. With no compatibility view, a missed reader fails
  loudly with a catalog error instead of silently working.
- Tests in `tests/test_gate_query.py` assert on text output. They need
  new expected strings for the shown/total line.

## Not in scope

- Changing the `keep 40` run retention or the per-step log retention.
- The rest of the `gate_query` surface.
- The advisory scheduling change. That stays in
  `wall_time_reclaim_fa2_n1_pytest.md` S5, which also names the
  aggregates; if this proposal is executed first, that item is done here.

## Execution record (2026-11-29)

- S1-S5 landed as designed. `tests` (1,037,105 rows) is gone; the 63
  text-parsed rows moved over as `test-facts.text-ra`. `tests --run N`
  prints a shown/total header and sorts slowest first; `--group-by
  file|class|worker` prints the aggregates. `tests/test_gate_query.py`: 61
  passed.
- Live sample, run 4871 by worker: gw3 537.41 s / gw2 411.18 s / gw0
  410.76 s / gw1 404.08 s. By file: `tests/test_integration_parse_newsletter.py`
  137.03 s, `tests/test_integration_maint_chain.py` 111.71 s,
  `tests/test_integration_extract_relations_cli.py` 62.25 s.
- S6. `retain_test_artifacts` no longer copies the junit XML or the pytest
  metadata sidecars; per-step logs and native artifacts are kept. The
  1,020 existing copies (170 junit, 850 sidecar, 34.2 MB) were deleted
  after confirming every run with a junit had its facts indexed
  (`outputs/.artifacts` 79 MB -> 44 MB). Precondition query: 0 runs with
  `junit_path` and no `test_facts` row; 1,037,042 v1 rows before and after.
- S6 follow-ons the deletion made necessary:
  - `index_run()` in `tests/run_gate_report.py` refreshes the index at the
    end of every gate run, while the staging junit in `outputs/.junit/` is
    still inside the run's time window. The staging file is overwritten by
    the next run of the same gate, and `gate_query` reads it only inside
    that window. Indexing is housekeeping: any failure prints a warning
    and never changes the gate verdict.
  - `_store_run` carries a run's existing `test_facts` rows over to the
    new `run_id` when a re-parse reaches no junit, so `refresh --full`
    no longer wipes them and re-derives degraded `-ra` text rows.
  - `refresh --rebuild-tests` is removed with `rebuild_test_facts`: it
    re-derived facts from the retained copies and has no source now.
- `runs.junit_path` for the 419 earlier runs named the deleted copy.
  `_heal_dead_junit_paths(con)` now runs on every `connect()`: a row whose
  path sits under `.artifacts/` and whose file is gone is set to NULL and
  the run's `artifact_state` is recomputed from its artifact dir (391
  `logs`, 414 `missing` = dirs already pruned by `keep 40`, on the live
  index). Facts are untouched.
