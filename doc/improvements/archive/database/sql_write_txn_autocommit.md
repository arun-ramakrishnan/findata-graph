---
title: "SQL write-path transaction discipline: write_txn, executemany batch atomicity, and the >=1k-statement autocommit census"
status: executed
filed: "2026-11-28"
executed: "2026-11-28"
completed_md: "577"
area: "helpers/core/duckdb_shared.py (write_txn) + helpers/core/db_engine.py (_DuckDBConn.executemany) + raw sources.duckdb bulk writers + recurring per-row autocommit lanes (vec_search, exchange_sync, index_sync, ingest_nse_xbrl, harvest_conversations)"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# SQL write-path transaction discipline: write_txn, executemany batch atomicity, and the >=1k-statement autocommit census

**Date:** 2026-11-28 · **Status:** EXECUTED 2026-11-28 (completed.md #577) ·
**Area:** `helpers/core/duckdb_shared.py` (`write_txn`), `helpers/core/db_engine.py`
(`_DuckDBConn.executemany`), the three raw `sources.duckdb` bulk writers, and
the recurring per-row autocommit lanes named in §3.

> **Follows:** the SQL/DuckDB/Quack performance audit (executed as
> completed.md #570) and its addendum `sql_duckdb_perf_audit.md:500-528`
> ("22,135 native executemany INSERTs 145.5 s (~6.6 ms/row); set-based
> 0.47 s fresh / 1.57 s idempotent (~950x)"). This proposal is the
> write-path half of that audit's recommendations: transaction discipline
> first (mechanical, low risk), set-based rewrites only where a shape
> already dominates the census.

## 1. The law being applied

On a file-backed DuckDB store every statement that runs OUTSIDE a
transaction is one durable commit ≈ one fsync (~5–6 ms measured here; see
the commit-probe table in the arc ledger). Inside one transaction the same
statement costs ~0.7–0.9 ms. So the write-path cost model is not "rows ×
insert cost" but "statements × autocommit penalty", and the levers, in
order of risk: (a) put multi-statement writers in ONE transaction, (b)
make the atomicity contract explicit in tests, (c) reserve set-based
rewrites for shapes that need them (graph_edges upsert ~400x; audit #570).

## 2. Slices executed 2026-11-28

### S1 — `_DuckDBConn.executemany` is one transaction (proxy)

A bare `executemany` batch through the house proxy (DuckDB engine) now
opens its own transaction when none is open, commits it before returning,
and rolls back on failure; inside a caller's `with conn:` block it joins
the caller's transaction. The cursor's rowcount/columns/rows are pinned
before the trailing COMMIT (raw-duckdb parity for result readers).
Open-transaction detection is `SELECT current_transaction_id()` read twice
— equal ⇒ a transaction is open (the try-BEGIN-and-catch probe was
REJECTED: a refused BEGIN aborts the caller's transaction).
Proxy-wide implicit transactions for every `execute` were REJECTED
(a missed commit = data loss).
Tests: `tests/test_db_engine.py::TestExecutemanyBatchTransaction` (8 tests:
durability without commit, failed-batch-writes-nothing, joins a caller's
manual BEGIN, joins a `with` block, cursor reports the batch). Mutation
proof: 5/5 killed (`/mnt/data/tmp/perf_sql/mut_db_engine.py`).
Bench (`db_engine_write_bench.py`, quiet box, 3 reps): 10k executemany
71.87/69.21/71.10 s → 4.85/4.79/4.77 s; 2k 0.998/0.977/0.960 s. Gate
budgets re-baselined 150.0 → 12.0 (10k) and 25.0 → 4.0 (2k), with the
scaling-class comment kept in `tests/run_perf_benchmarks.py`.

### S2 — `write_txn` + the three raw `sources.duckdb` bulk writers

`helpers/core/duckdb_shared.py::write_txn(con)` — one context manager for
RAW `duckdb.connect` writers: BEGIN on entry, COMMIT on clean exit,
ROLLBACK + re-raise on any `BaseException` (connection stays open; a
ROLLBACK of an already-terminated transaction is tolerated).

| writer | rows/run | before s | after s (3 reps, loaded box) | speedup |
|---|---|---|---|---|
| `bhavcopy_repin.persist_sample` | 20,000 | 189.381 | 67.840 / 67.361 / 67.674 | 2.8x |
| `fold_identifiers.persist_figi_instruments` | 1,230 | 9.607 | 3.751 / 3.457 / 3.138 | 2.7x |
| `mca_cin_sync._write_duckdb` | 1,020 | 5.528 | 0.301 / 0.283 / 0.265 | ~19x |

- bhavcopy additionally went set-based: one `INSERT OR REPLACE … SELECT …
  FROM UNNEST(?)` over deduped columns (an in-batch repeated key resolves
  last-wins, pinned by `test_persist_sample_repeated_key_keeps_the_last_row`).
- mca_cin is DROP+CREATE+executemany inside the txn — a failed rebuild
  leaves the previous table standing
  (`test_failed_rebuild_leaves_the_previous_table_standing`).
- Mutation proof (`mut_write_txn.py`): **8/8 killed, restored green** —
  4 `write_txn` mutants (no-BEGIN / no-ROLLBACK / no-COMMIT / swallow-
  exception) + 4 writer mutants (mca_cin, figi, bhavcopy unwrap; bhavcopy
  no-dedupe). The bhavcopy unwrap mutant initially SURVIVED: the set-based
  single INSERT hides DDL/INSERT atomicity from the failed-batch test, so
  `test_persist_sample_failed_first_write_leaves_no_table` was added (a
  failed FIRST write must not leave an empty table behind).

### S3 — recurring >=1k-statement per-row autocommit sites

Census: 192 per-row write `execute()` sites in 55 helper files; 75
autocommit sites triaged read-only (`agent_triage/report.md`; census rows
21–24 are runtime-transactional false positives). The fix bar: RECURRING
paths that can reach >=1,000 statements per run — first-run-only spikes
and sub-1k lanes stay as they are (wrap cost > fsync saving at 10¹ rows).

| site | est stmts/run | fix |
|---|---|---|
| `vec_search._write_mirror` (:465/:472/:484 + fresh-build executemany) | ≤19,390 (full re-embed) | `write_txn` around the delta / the re-mirror insert |
| `exchange_sync._fold_one` (:801) | 5.2×10⁴ (full re-fold of 52,560) | `write_txn` around the insert loop |
| `index_sync` fold (:305) | ~10³ (full re-fold of 14,210) | `write_txn` around the apply pass |
| `ingest_nse_xbrl.apply_rows` (:195) | 10²–10³ | `with conn:` around the loop (engine-neutral; trailing `commit()` kept for the sqlite-legacy engine) |
| `harvest_conversations.Store.commit` (:245/:253) | 10¹–10³ (full harvest novel parts) | `write_txn` around both loops; pending lists survive a failed commit |

**Deliberately NOT fixed** (recorded so the census closes honestly):
`extract_relations.py:3704` (1,507 jv-edge updates on FIRST `--apply`,
0 steady), `seed_nic2008` converge (1,301 first run, 0 steady),
`derive_indices.close_superseded` (31 typical, valve 5,000), shareholding
store writers (network-bound lane, tens of rows), and the whole ≤10²
bounded tail (triage §B). Wrapping a ≤ handful-row writer buys one empty
txn's fsync and costs review surface for nothing.

### S4 — agent-reported bugs fixed (found by the triage, not perf)

1. `exchange_sync.seed_stubs` (:864) caught only `sqlite3.IntegrityError`
   — on the live DuckDB-research-store path that exception class never
   fires (the proxy raises `duckdb.ConstraintException`; `INSERT OR
   IGNORE` swallows UNIQUE conflicts, but a CHECK violation still raises).
   The docstring's "rejects skipped to the worklist, not fatal" contract
   was broken on the canonical engine. Now catches both; pinned by a
   ConstraintException-raising cursor-stub test.
2. `model_analytics` load CLI (:1922) printed FAILED and CONTINUED — a
   dead loader left `load_ok = True`, ran the backup refresh, and exited 0,
   while the parallel `agent_traces.load` inserts the error row and
   re-raises. Now raises after the error row (parity);
   `tests/test_model_analytics_load.py` pins both the abort path (family
   loaders never run, error row lands) and the clean path.

## 3. Verification

- Targeted suites for every touched lane: 268 passed / 1 skipped
  (pre-existing skip) — bhavcopy_repin, mca_cin_sync, fold_identifiers,
  duckdb_shared, vec_search, exchange_sync, index_sync, ingest_nse_xbrl,
  db_engine, model_analytics (self-contained + load), harvest, edge_writer,
  scipy_bridge.
- Mutation proofs: executemany 5/5, write_txn + writers 8/8.
- `ruff check` + `ruff format --check` clean on all touched files; `ty`
  (qa `types` gate): 9 pre-existing warnings only (7 Rust `.so`
  import-not-found, 2 `@contextmanager -> Iterator` deprecations from the
  committed write_txn annotation) — exit-zero-on-warning gate passes.
- PEP 758 note: `except sqlite3.IntegrityError, duckdb.ConstraintException:`
  (paren-less) is the `ruff format`-mandated py314 form — do not re-paren.

## 4. Rejected / parked decisions

- try-BEGIN-and-catch as an open-transaction probe — aborts a caller's
  txn; the double `current_transaction_id()` read replaced it.
- Proxy-wide implicit transactions for every `execute` — a missed commit
  becomes data loss; only executemany batches (a known bulk shape) get
  the own-transaction behavior.
- `fsync_mode=NONE` — durability trade, not recommended.
- Set-based rewrites for the ≥1k lanes beyond wrapping — the wrap already
  removes the per-statement fsync; set-based shapes are audited
  separately (graph_edges ~400x stays the model where it matters).
- HNSW index on the note-vector mirror — stays removed (2026-11-22
  decision; revisit only when a bounded top-k consumer appears).

## 5. Perf battery record — clean solo re-run, 38 legs

2026-11-28 17:14–17:18 IST, gated start (load1 0.80), end load1 3.01 (the
box's rsync resumed mid-run — tail legs carry mild contention). **36/38
passed**; the two timing overs below were PARKED per doctrine (no reruns)
and their budgets bumped the same day. Before column = the last clean
pre-arc battery (2026-11-25 19:52, 37/39 — `outputs/perf_report.md`).

| benchmark | 2026-11-25 s | 2026-11-28 s | budget | note |
|---|---|---|---|---|
| integrity_check | 12.97 | 4.07 | 20.0 | disjunctive-EXISTS split (arc) |
| verify_notes | 0.60 | 0.62 | 3.0 | |
| sync_tags | 1.21 | 1.27 | 2.0 | |
| static_checks | 4.79 | 7.08 | **14.0** (was 7.0) | corpus growth; budget bumped |
| snapshot_check | 1.97 | 3.49 | 9.0 | |
| graph_pagerank | 1.00 | 1.38 | 3.0 | |
| graph_l1_centrality | 0.94 | 1.04 | 5.0 | |
| graph_louvain | 1.35 | 1.76 | 4.0 | |
| graph_l1_betweenness | 5.31 | 5.17 | 8.0 | |
| graph_eigenvector | 0.96 | 1.17 | 2.0 | |
| graph_link_prediction | 1.64 | 2.08 | 8.0 | |
| graph_rebuild | 3.65 | 3.71 | 5.0 | |
| graph_mst | 0.85 | 0.78 | 2.0 | |
| graph_matching | 1.42 | 1.22 | 3.0 | |
| hyper_derive | 4.71 | 4.55 | 12.0 | |
| price_census | 0.26 | 0.31 | 1.0 | |
| route_graph_stats | 2.53 | 2.62 | 7.5 | |
| shortest_path_bfs | 1.65 | 2.93 | 12.0 | |
| extract_relations | 5.00 OVER | 5.30 | **10.0** (was 5.0) | sat AT budget; bumped |
| derive_co_mentions | 0.55 | 0.57 | 2.0 | |
| derive_events | 3.20 | 3.55 | 5.0 | |
| doc_query | 0.33 | 0.34 | 3.0 | |
| script_query | 0.40 | 0.41 | 3.0 | |
| memory_query | 1.43 | 1.44 | 3.0 | |
| pdf_pipeline_local | 2.77 | 3.05 | 7.0 | |
| derive_insights | 8.48 | 8.40 | 12.0 | |
| ladder_indexing | 0.19 | 0.18 | 15.0 | |
| ppr_edge_attribution | 2.79 | 3.03 | 90.0 | set-based upsert landed pre-11-25 |
| l1_kernels | 66.26 | — | — | leg retired (script deleted by 1701a9794) |
| quick_wins_json_dumps | 4.46 | 4.40 | 8.0 | |
| parse_newsletter | 0.97 | 1.12 | 3.0 | |
| enrich_yfinance | 7.16 OVER | 3.26 | 5.0 | back under budget |
| near_duplicates_default | 2.51 | 2.97 | 7.0 | |
| near_duplicates_wide | 3.51 | 3.72 | 8.0 | |
| cosine_knn_ratios | 7.92 | 7.96 | 25.0 | |
| db_engine_10k | 65.91 | 6.67 | **12.0** (was 150.0) | S1 executemany one-txn |
| db_engine_2k | 11.64 | 1.75 | **4.0** (was 25.0) | S1 |
| hyper_trails | 0.72 | 0.79 | 2.0 | |
| context_pack | 0.72 | 0.94 | 2.6 | |

Budget-bump rationale (quiet-box baseline x2 house rule, dated comments
landed in `tests/run_perf_benchmarks.py`):

- `static_checks` 7.0 → **14.0**: measured 4.79 (11-25) → 6.38 (loaded
  run 1) → 7.08 (clean solo 11-28) — the 7.0 budget tripped at 7.08 on
  doc/proposal corpus growth, not code; growth is monotonic, no re-tighten.
- `extract_relations` 5.0 → **10.0**: quiet-box steady state sat AT the
  budget (5.00 exactly on 11-25 — that battery's one budget fail; 5.30 on
  11-28) with no code change from this arc (the jv-edge autocommit wrap
  was deliberately not applied — first-run-only volume, §3). Corpus-
  adjacent drift parked as accepted baseline.
- `db_engine_10k`/`db_engine_2k` were re-baselined in S1 the same way.

RSS axis: the battery captures wall time only (script has no per-leg RSS);
the measured RSS evidence for this arc's writers is in §2 (wrap bench
rss_hwm +8–15 MB for the set-based UNNEST trade) and S1 (db_engine bench
rss_peak 174 MB).

## 6. Follow-ups
- If a future lane adds a raw `duckdb.connect` bulk writer, the review
  checklist question is: "does every statement run inside `write_txn` (or
  one explicit txn)?" — the census script
  (`/mnt/data/tmp/perf_sql/census_per_row_write.py`) re-runs in seconds.
- Archival: DONE 2026-11-28 — status flipped to executed, moved to
  `../archive/database/`, completed.md entry #577 added, references
  repointed, `make search-fresh APPLY=1` + plain check rc=0 (proposals
  README checklist).
