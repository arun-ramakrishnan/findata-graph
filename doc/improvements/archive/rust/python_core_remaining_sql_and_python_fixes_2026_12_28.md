---
title: "Python core follow-up: set-based semantic_peer kNN and residual loop fixes"
status: executed
filed: "2026-12-28"
executed: "2026-12-28"
completed_md: "629"
area: "helpers/maintenance/enrich_relations.py, helpers/graph/query.py, helpers/graph/extract_relations.py, helpers/analytics/bili_sessions.py, helpers/graph/hyper_spectral_cluster.py"
slices:
  - id: S1
    title: "Set-based DuckDB SQL for semantic_peer neighbours and edge writes"
    status: executed
    executed: "2026-12-28"
  - id: S2
    title: "extract_relations._load_existing_edges positional rows (drop DuckDBRow wrapper)"
    status: executed
    executed: "2026-12-28"
  - id: S3
    title: "bili_sessions: parse the wanted-session log union once per only set"
    status: executed
    executed: "2026-12-28"
  - id: S4
    title: "hyper_spectral_cluster: exact dense subset eigh instead of full spectrum"
    status: executed
    executed: "2026-12-28"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Python core follow-up: set-based semantic_peer kNN and residual loop fixes

**Date:** 2026-12-28 · **Status:** EXECUTED 2026-12-28 (completed.md #629) ·
**Area:** `helpers/maintenance/enrich_relations.py`,
`helpers/graph/query.py`, `helpers/graph/extract_relations.py`,
`helpers/analytics/bili_sessions.py`,
`helpers/graph/hyper_spectral_cluster.py`

**Follows:** `doc/improvements/archive/rust/multithreaded_rust_zstd_backups_2026_12_28.md`
(completed.md #628) and
`doc/improvements/archive/rust/rust_unlocks_gates_and_batch_2026_12_27.md`
(completed.md #627). Operator asked (2026-12-28) whether more of the Python
core should move to Rust and DuckDB SQL, then directed: "ok write a proposal
with sql item and also add the secondary items in it as slices and fix them
all".

## 1. Motivation

A fresh survey of the Python core (measurements in §2, full commands in the
Appendix) found no new >5 s Python-interpreter-bound hotspot in the web/search
path beyond #626/#627/#628, and **no new Rust port is justified**. It did find
one genuine DuckDB SQL opportunity and three smaller residual Python/loop
costs. This proposal fixes all four:

- **S1 (DuckDB SQL)** — `enrich_relations.build_semantic_peer_edges` loops
  over all 32,031 companies calling `semantic_neighbors` per company, but only
  1,221 have embeddings. Each missing company still pays three DuckDB wire
  round-trips; each embedded one pays a literal cosine query. Projected run
  cost ~631–768 s. The fix is set-based SQL over the 1,221-row
  `v_embeddings` table (plus a set-based `semantic_peer` insert).
- **S2 (Python shim)** — `extract_relations._load_existing_edges` wraps every
  one of 113,835 rows in `DuckDBRow` even though it unpacks positionally.
- **S3 (algorithmic)** — `bili_sessions` re-parses the 264 MB log family
  because per-session file subsets thrash `lru_cache(maxsize=4)`.
- **S4 (algorithmic)** — `hyper_spectral_cluster._eigenvectors` computes the
  full dense spectrum with `eigh(lap.toarray())` but uses only the lowest
  `m` non-trivial eigenpairs.

Rust verdict summary (measured 2026-12-28, no action beyond the NO-GO register
already in #628 §2.2): the remaining heavy paths are already Rust
(`graph_kernels.hop_hist_sources` 6.73 s, `brandes_fold_sources` 5.92 s,
`cosine_knn`), DuckDB SQL (`duckdb_shared.execute`), compiled LAPACK
(`hyper_spectral_cluster`), C libraries (`pymupdf`), or sub-10 s Python
pipelines (`derive_insights.py` 7.76–8.12 s with a 4-worker process pool,
`parse_newsletter.py` 1.51–1.81 s, `master_query.py` 3.77 s with parallel
legs 2.39 s). The only other large number is SQLite C's `PRAGMA quick_check`
inside `db_maint._backup_bili_index` (153.40 s of a 252.39 s run), which is a
safety-policy decision, not a Python/Rust/DuckDB port.

## 2. Evidence (measured 2026-12-28, this box)

### 2.1 S1 — semantic_peer N+1

| Probe | Result |
|---|---|
| live `entities` companies | **32,031** |
| live `company_embeddings` / `v_embeddings` distinct companies | **1,221** / **1,221** |
| 50 `gq.semantic_neighbors` calls (first 50 alphabetical companies) | **1.050 s** → 21.01 ms/call → **672.9 s** over 32,031 |
| 50 `gq.semantic_neighbors` calls on embedded companies | **5.162 s** → 103.25 ms/call (163.44 ms first call) |
| median SQL probe timings (wire) | `SELECT COUNT(*) FROM v_embeddings` 7.75 ms; `SELECT len(embedding) …` 6.60 ms; `SELECT embedding … WHERE company_name = ?` 5.92 ms; main literal cosine query 79.8–91.3 ms |
| set-based all-pairs top-10 SQL over `v_embeddings` | **5.95 s**, **12,210 rows** (1,221 companies × k=10) |

Mechanism: `helpers/maintenance/enrich_relations.py:1010` selects every
company and `:1014` loops `_semantic_pair_for_company` (`:930`) →
`gq.semantic_neighbors` (`:940`). `semantic_neighbors`
(`helpers/graph/query.py:5386`) runs `COUNT(*)` (`:5426`), `len(embedding)`
(`:5437`) and the lookup (`:5549`) before returning `[]` for a company with
no embedding. Over the quack wire every statement pays the ~16 ms floor
(completed.md #618 law L1).

`apply_semantic_peer_edges` (`helpers/maintenance/enrich_relations.py:1045`)
also inserts one `INSERT OR IGNORE` per edge at `:1071`; a set-based
`UNNEST` insert mirrors the sibling writers in
`helpers/maintenance/related_party_sync.py:1172` and
`helpers/maintenance/shareholding_sync.py:893`.

### 2.2 S2 — DuckDBRow wrapper on positional scans

| Probe | Result |
|---|---|
| `extract_relations._load_existing_edges(conn)` (live DuckDB, 113,835 rows) | **459.8 / 426.9 / 428.5 ms** |
| same query with `fetchall_tuples()` + positional unpack | **185.9 ms**, same set (`eq=True`) |
| profile of `extract_relations.py … --no-write-sidecar` (4.29 s) | `db_engine.py:74 __getitem__` 0.747 s / 715,041 calls; `db_engine.py:68 __new__` 0.238 s / 259,701 calls |

`helpers/core/db_engine.py:55` `DuckDBRow` wraps every DuckDB row;
`helpers/core/db_engine.py:224` `positional_rows(res)` (or
`cursor.fetchall_tuples()`) already bypasses it. `extract_relations.py:2859`
still calls `.fetchall()` and unpacks `r[0], r[1], r[2]`.

### 2.3 S3 — bili_sessions log-family re-parse

| Probe | Result |
|---|---|
| `bili_sessions.py` (default `--since 7d`, 46 kept sessions) | **13.87 s** CLI; spy: **39 `parse_log` calls over 10 unique files** |
| `bili_sessions.py --top 20 --json` | **8.73 s** CLI; cProfile: 20 `run_for_sid`, 8 `_index_paths`, **29 `parse_log`** calls, 6.86 s in `parse_log` |
| `bili_sessions.py` over all 648 dashboard sessions | 82.67 s spy wall; **163 `parse_log` calls over 27 unique files** |
| full 26-file family parse (`parse_logs(family, None)`) | 5.004 s |
| log family | 26 files, 264,495,929 bytes (each rotated file ~10 MB) |

Mechanism: `helpers/analytics/bili_sessions.py:502` `_index_paths` and
`:486` `_family_index` are `lru_cache(maxsize=4)` over the per-session file
subset tuple; each session's subset differs, so entries are evicted and the
same 10 MB log files are parsed again (29 parses of 10 unique files for
`--top 20`).

### 2.4 S4 — dense full spectrum for a subset of eigenpairs

| Probe | Result |
|---|---|
| `hyper_spectral_cluster.py --max-ari 0.15` fresh | **wall 5.61 s**, rc=0, max ARI 0.0563 @ order 106 (guard 0.15) |
| advisory leg `hyper-spectral-check` (run 5307) | 57.11 s (loaded box) |
| order 106 Laplacian shape | 1263 × 1263, nnz 11,449 |
| `eigh(X)` full vs `eigh(X, subset_by_index=[1, 8])` on order 106 | **1.12 s** vs **0.20 s** (eigenvalues equal; null-space eigenvectors differ by basis, expected) |
| `eigsh(lap, k=9, which='SM')` on order 106 | 0.00 s but **wrong** eigenvalues `[1.8e-14, 107, 107, 107]` — unreliable on this disconnected PSD Laplacian (matches the `helpers/graph/hyper_spectral.py:151-153` note) |

Mechanism: `helpers/graph/hyper_spectral_cluster.py:59-60` computes the full
dense spectrum (`eigh(lap.toarray())`) and keeps columns `1..m`. Using
LAPACK's partial-spectrum driver (`eigh(..., subset_by_index=[1, upper])`)
returns exactly the same lowest eigenpairs without computing the rest.

## 3. Design

### S1 — Set-based DuckDB SQL for `semantic_peer`

- Add to `helpers/graph/query.py` a set-based companion to
  `semantic_neighbors`, e.g.
  `semantic_neighbors_all(con, k=10) -> dict[str, list[tuple[str, str, float]]]`
  (or a pair list), running ONE query over `v_embeddings` that:
  - computes `array_distance(a.embedding, b.embedding)` for
    `a.company_name != b.company_name`;
  - keeps pairs with `d < sqrt(2)` (same `cos > 0` bound as
    `_semantic_neighbors_cosine`);
  - ranks `row_number() OVER (PARTITION BY a.company_name ORDER BY d ASC)`
    and keeps `rn <= k`;
  - joins `v_node` (`kind='company'`) on the other id and returns
    `(company, other_name, sector_classification, 1 - d*d/2)` — the exact
    score conversion of `_semantic_neighbors_cosine`.
  - `k <= 0` returns `{}`; an empty `v_embeddings` returns `{}`.
- Rewrite `build_semantic_peer_edges` (`enrich_relations.py:962`) to call the
  set-based function once, then run the existing canonical-pair / threshold /
  rank / same-QID suppression logic unchanged. On any exception, fall back to
  the per-company loop restricted to companies present in `v_embeddings`
  (not all 32,031).
- Rewrite the DuckDB branch of `apply_semantic_peer_edges`
  (`enrich_relations.py:1045`) to one `INSERT OR IGNORE … SELECT unnest(…)`
  mirroring `extract_relations._insert_edge_batch_duckdb`; keep the per-row
  loop for non-DuckDB connections.

Acceptance: top-k sets and scores match `semantic_neighbors` for every
embedded company in a synthetic fixture; `apply_semantic_peer_edges` inserts
the same rows and is idempotent; projected wall drops from ~673 s to single-digit
seconds.

### S2 — `extract_relations._load_existing_edges` positional rows

Replace `.fetchall()` at `helpers/graph/extract_relations.py:2867` with
`positional_rows(conn.execute(...))` (imported from
`helpers.core.db_engine`). SQLite cursors already return plain tuples;
`positional_rows` falls back to `fetchall()` there. Acceptance: same set
(`eq=True`), 113,835 rows, ~250 ms saved per run.

### S3 — `bili_sessions`: parse the wanted-session union once

In `_session_analysis` (`helpers/analytics/bili_sessions.py:579`), when
`only` is a non-empty frozenset and `log_path` is a list/tuple, parse the
UNION of files naming any wanted session (from the already-cached
`sid_log_index(only)`) as one `_index_paths` key, instead of each session's
own subset. The returned bucket for a session is identical because the union
is a superset of its containing files and `parse_logs(..., session_filter=only)`
filters lines to wanted sessions; `row["logs"]` keeps the per-session
`containing` list. If no union paths exist, keep the current per-session tuple.
`_index_paths` stays `lru_cache(maxsize=4)`; one entry now serves the whole
CLI run. Acceptance: `--top 20 --json` output identical (same rows and JSON
bytes before/after), and `parse_log` call count drops to the number of unique
files (10) instead of 29.
- Also fix the `lru_cache` handling so `reset_caches()` clears any new cache
  (already clears `_family_index`/`_index_paths`; no new cache needed if the
  union approach is used).

### S4 — `hyper_spectral_cluster`: exact dense subset `eigh`

In `_eigenvectors` (`helpers/graph/hyper_spectral_cluster.py:59`), replace
full `eigh(lap.toarray())` + column slice with
`eigh(X, subset_by_index=[1, upper])` where `upper = min(m, n - 1)`, returning
`V` (shape `(n, upper)`) directly; handle `n <= 1` or `upper < 1` by
returning an empty `(n, 0)` array. Acceptance: eigenvalues equal to the full
spectrum's lowest `m`, qualitative tests in
`tests/test_hyper_spectral_cluster.py` stay green, live guard stays ≤ 0.15,
and eigen wall drops ~5× on order 106. Note: the eigenvectors within a
degenerate (zero) eigenspace are an arbitrary basis in both old and new code
— the ARI read is noise either way; record the fresh live ARI alongside the
guard.

## 4. Acceptance criteria & shakedown

1. Targeted tests green: `tests/test_enrich_relations.py`,
   `tests/test_semantic_neighbors.py`, `tests/test_extract_relations_*.py`,
   `tests/test_bili_sessions_index.py`,
   `tests/test_hyper_spectral_cluster.py` (plus new tests for S1/S2/S3/S4).
2. S1: synthetic-fixture parity — for every embedded company,
   `semantic_neighbors_all` top-k equals `semantic_neighbors(con, c, k)` on
   `(other, sector, score)` tuples; `apply_semantic_peer_edges` DuckDB batch
   insert matches per-row inserts and is idempotent.
3. S2: `_load_existing_edges` returns the same triple set as the old
   `.fetchall()` path on the live store; timing recorded.
4. S3: `bili_sessions.py --top 20 --json` output is byte-identical to the
   pre-fix run (same rows, same keys), with `parse_log` call count ≤ unique
   files.
5. S4: `make hyper-spectral-check` passes (`max ARI ≤ 0.15`), and
   `tests/test_hyper_spectral_cluster.py` passes.
6. `make rust-deny` / `cargo` unaffected (no Rust changes in this arc);
   `make types`, `ruff check`, `ruff format --check`, `static_checks`,
   `make md-lint` clean on touched files.

| Projected outcome | Today | After |
|---|---|---|
| `enrich_relations --source embeddings` build | ~673 s projected (32,031 companies) | ~6 s set-based SQL + ~0 s for 32k stubs |
| `semantic_peer` apply (up to ~12k edges) | one execute per edge | one set-based insert |
| `_load_existing_edges` | 427–460 ms | ~186 ms |
| `bili_sessions --top 20` | 8.73 s (29 file parses over 10 files) | ~4 s (10 file parses) |
| `bili_sessions` default 7d | 13.87 s (39 parses over 10 files) | ~8 s (10 parses) |
| `hyper_spectral_cluster` eigen step (order 106) | 1.12 s full `eigh` | 0.20 s subset `eigh` |

## 5. Risks

- **Set-based kNN tie-breaking**: `row_number()` without a secondary sort key
  could pick a different tie than per-company `ORDER BY d ASC LIMIT k`.
  Mitigate by adding a deterministic tiebreak (`d ASC, other_id ASC`) and
  comparing top-k sets/scores against `semantic_neighbors` on live embedded
  companies (report any ties).
- **Eigenvector basis change (S4)**: dense subset `eigh` uses a different
  LAPACK driver and, with large zero eigenspaces, an arbitrary null-space
  basis. KMeans labels can shift even though the spectrum is identical.
  Mitigate by checking the guard band and recording fresh ARIs before/after.
- **bili_sessions output drift (S3)**: the union parse must return identical
  buckets. Mitigate with byte-level diff of `--top 20 --json` and the
  existing equivalence tests (`tests/test_bili_sessions_index.py`).
- **Wire latency noise**: timings on this box are load-sensitive
  (`llama-server` daemons); every A/B is run back-to-back and load recorded.

## 6. Non-goals

- No new Rust crate or Rust port (verdict above).
- No change to `db_maint` / SQLite `quick_check` policy (operator decision).
- No change to `derive_insights`, `parse_newsletter`, `doc_query`,
  `master_query`, or gate runners (already judged NO-GO / sub-10 s).
- No commit or StGit stack operations (operator owns patches).

## 7. Execution results (2026-12-28)

All four slices landed. `make search-fresh` APPLY is parked per operator
directive (2026-12-28) and was not run.

### S1 — set-based semantic_peer SQL (executed)

- `helpers/graph/query.py`: new `semantic_neighbors_all(con, k=10) ->
  dict[str, list[tuple[str, str, float]]]` — ONE DuckDB query over
  `v_embeddings` (self-excluded, `d < sqrt(2)`, `row_number() OVER
  (PARTITION BY company ORDER BY d ASC, other_id ASC) <= k`, `v_node`
  join, score `1 - CAST(d AS DOUBLE)^2 / 2` matching
  `_semantic_neighbors_cosine`). Includes a `COUNT(*)` guard for an empty
  table (empty `v_embeddings` has an unsized FLOAT[] column, which would
  otherwise binder-error on `array_distance`).
- `helpers/maintenance/enrich_relations.py`: `build_semantic_peer_edges`
  calls `semantic_neighbors_all` once over the embedded set, filters to
  `entities` company names, and keeps the existing canonical-pair / threshold
  / rank / same-QID logic (`_semantic_pairs_from_neighbors`). Fallback on
  exception: per-company `semantic_neighbors` restricted to `v_embeddings`
  companies. `apply_semantic_peer_edges` gained a DuckDB `INSERT OR IGNORE
  … SELECT unnest(…)` batch path (with per-row fallback); both SQL strings
  now quote `"symmetric"` (unquoted fails DuckDB's parser).
- Live measurement: `build_semantic_peer_edges` **7.71 s**, **8,919** pairs,
  dry-run fresh **1,735** (previously projected ~673 s over 32,031 companies;
  live `semantic_neighbors_all` 6.63 s, 1,221 companies, 12,210 rows).
  Parity: 25-company live sample 0 mismatches; synthetic fixture
  `TestSemanticPeer` and `TestSemanticNeighborsAll` green (29 passed).
  Exact-parity detail: casting `array_distance`'s FLOAT result to DOUBLE was
  required for bit-exact scores vs Python.

### S2 — positional rows (executed)

- `helpers/graph/extract_relations.py:2859` `_load_existing_edges` now uses
  `helpers.core.db_engine.positional_rows(...)` (import at :106).
- Live: `_load_existing_edges` **216.7 / 257.7 / 213.8 ms** vs
  **459.8 / 426.9 / 428.5 ms** before (113,835 rows, identical set); full
  dry-run CLI **3.04 s** (was 4.29 s under earlier load), output unchanged.
  New tests `TestLoadExistingEdgesPositional` green.

### S3 — bili_sessions union parse (executed)

- `helpers/analytics/bili_sessions.py`: new `_wanted_index_paths(only)`
  returns the sorted union of files naming any session in `only`; when
  non-empty, `_session_analysis` parses that union once instead of each
  session's own subset. Measured A/B (output bytes identical in both lanes):

  | Mode | off (per-session subset) | auto (union) |
  |---|---|---|
  | `--top 20 --json` | 9.23 / 8.46 s, 29 `parse_log` calls | **4.99 / 5.15 s, 10 calls** |
  | default 7d `--json` | 12.47 / 12.54 s, 39 `parse_log` calls | **6.76 / 6.74 s, 10 calls** |

  Existing `TestIndexMatchesPerSessionParse` suite green; new
  `test_wanted_union_parses_each_file_once` green.

### S4 — subset dense eigh (executed)

- `helpers/graph/hyper_spectral_cluster.py:59` `_eigenvectors` now calls
  `eigh(lap.toarray(), subset_by_index=[1, upper])` (`upper = min(m, n-1)`)
  with an empty `(n, 0)` return when `n <= 1` or `upper < 1`.
- Fresh `make hyper-spectral-check`: **4.33 s** wall (was 5.61 s fresh),
  max ARI vs sector **0.0577** at order 106 (was 0.0563; guard 0.15 holds).
  Order-106 eigen step 1.12 s full → 0.20 s subset (micro-benchmark).
  New `test_eigenvectors_are_lowest_nontrivial_subset` and
  `test_eigenvectors_small_matrix_edge_cases` green; full
  `tests/test_hyper_spectral_cluster.py` green.

## Appendix — raw measurement log (2026-12-28, this box)

| Run | Command | Result | Notes |
|---|---|---|---|
| 1 | `company_query snapshot SBIN.NS` | 2.12 s | load 0.85/4 |
| 2 | `master_query.py 'supplier concentration'` | 3.77 s | legs parallel total 2.39 s (convo 1.80) |
| 3 | per-leg query timings | docs 0.40, scripts 0.60, notes 1.44, memory 0.52, git 0.81, convo 2.15, gate 0.52 s | sequential shell runs |
| 4 | `database_integrity_check.py --json` | 5.36 s | 2.15 s in 264 `duckdb_shared.execute` calls under cProfile |
| 5 | `derive_insights.py` | 7.76 / 7.80 / 8.12 s | perf leg 8.061 s; `_scan_content` profile share |
| 6 | `graph/algorithms.py --all --no-apply` | 12.95 s | Rust `hop_hist_sources`/`brandes_fold_sources` |
| 7 | `hyper_spectral_cluster.py --max-ari 0.15` | 5.61 s, max ARI 0.0563 @ order 106 | 2.89 s imports, `eigh` 2.2 s under profiler |
| 8 | `extract_relations.py … --no-write-sidecar` | 4.29 s | `DuckDBRow.__getitem__` 0.747 s |
| 9 | `_load_existing_edges` vs `fetchall_tuples` | 459.8/426.9/428.5 ms vs 185.9 ms | 113,835 rows, `eq=True` |
| 10 | `bili_sessions.py --top 20 --json` | 8.73 s | 29 `parse_log` / 10 unique files |
| 11 | `bili_sessions.py` default | 13.87 s | 39 `parse_log` / 10 unique files |
| 12 | 50 `semantic_neighbors` calls (32,031 company sample) | 1.050 s → 21.01 ms/call → 672.9 s projected | 50 embedded calls 5.162 s → 103.25 ms/call |
| 13 | set-based top-10 kNN over `v_embeddings` | 5.95 s, 12,210 rows | 1,221 companies |
| 14 | `db_maint.py` final | 252.39 s (load 0.46) | `_backup_bili_index` 173.48 s: VACUUM INTO 19.35, quick_check 153.40, zstd_mt 8.58 |
| 15 | `make perf` (run 5329) | 220.9 s, 38/38 OK | quiet box |
| 16 | live `build_semantic_peer_edges` after S1 | **7.71 s**, 8,919 pairs, dry-run fresh 1,735 | `semantic_neighbors_all` 6.63 s / 1,221 companies / 12,210 rows |
| 17 | `_load_existing_edges` after S2 | **216.7 / 257.7 / 213.8 ms** | 113,835 rows, was 459.8 / 426.9 / 428.5 ms |
| 18 | `bili_sessions --top 20 --json` off vs auto | off 9.23 / 8.46 s (29 calls) vs auto **4.99 / 5.15 s (10 calls)** | output bytes identical (335,709) |
| 19 | `bili_sessions --json` (7d) off vs auto | off 12.47 / 12.54 s (39 calls) vs auto **6.76 / 6.74 s (10 calls)** | output bytes identical (393,738) |
| 20 | `make hyper-spectral-check` after S4 | **4.33 s**, max ARI 0.0577 @ order 106 | was 5.61 s fresh, max ARI 0.0563 |
| 21 | targeted pytest after fixes | 386 passed + `test_semantic_neighbors.py` 29 passed | 11 test files + live-marked semantic-neighbors module |
