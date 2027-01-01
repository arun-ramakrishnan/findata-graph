---
title: "Materialized note-embedding matrix: route similar_notes through EmbedMatrixStore and re-open #450"
status: executed
filed: "2027-01-01"
executed: "2027-01-01"
completed_md: "633"
area: "helpers/graph/query.py (similar_notes, notes_like_entity, edition_companies), helpers/core/embed_matrix.py, Rust/cosine_knn, memory/embed_matrix.f32"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; this block is the machine-checkable
     status (static_checks: Proposal lifecycle). -->

# Materialized note-embedding matrix: route `similar_notes` through `EmbedMatrixStore` and re-open #450

**Date:** 2027-01-01 · **Status:** EXECUTED (2027-01-01) ·
**Area:** `helpers/graph/query.py` (similar_notes family), `helpers/core/embed_matrix.py`,
`Rust/cosine_knn`, `memory/embed_matrix.f32` + `.json`.

## 1. Motivation

The #450 deferral (2026-10-28, `cosine_knn_production_integration.md`)
measured `similar_notes(k=10)` in DuckDB SQL at **1.70 ms** against
**1,717.8 ms** to fetch and decode all section vectors into Python. The
verdict: no kernel closes a 1,000× data-movement cost, and the Rust pass
could only win behind a materialized note-embedding matrix (the
`EmbedMatrixStore` pattern).

That matrix now exists. `helpers/core/embed_matrix.py` ships
`EmbedMatrixStore` — a mmap'd, 64B-aligned f32 matrix at
`memory/embed_matrix.f32` + `memory/embed_matrix.json`, with `top_k`
(numpy argpartition) and an opt-in Rust path via `cosine_knn`. It is
already built during `rebuild_note_search` and consumed by
`helpers/misc/note_query.py` for semantic recall.

But `helpers/graph/query.py::similar_notes` (and its siblings
`notes_like_entity`, `edition_companies`) still use DuckDB SQL
`array_distance` over `v_note_embeddings`. They never touch the matrix.
So re-open condition (b) — "a materialized note-embedding matrix lands,
making the Rust pass the dominant remaining cost in `similar_notes`" — is
half-satisfied: the matrix landed, but the consumer hasn't moved.

This proposal moves the consumer and measures whether the Rust pass
becomes the dominant cost, which would finally close #450.

## 2. Evidence (measured 2027-01-01)

| Leg | Measured | Source |
|---|---|---|
| `similar_notes(k=10)` DuckDB SQL | 1.70 ms | #450 bench, 17,550 × 512 |
| Fetch + decode all section vectors to Python | 1,717.8 ms | #450 bench |
| `EmbedMatrixStore.top_k` (numpy, 17,550 × 512) | 11.34 ms | #450 bench |
| `cosine_knn.knn` Rust, k=N (full ranking) | 8.25 ms | #450 bench |
| `cosine_knn.knn` Rust, k=10 | 3.64 ms | #450 bench |
| EmbedMatrixStore load (mmap, zero-copy) | <1 ms | embed_matrix.py (no decode) |

The matrix eliminates the 1.7 s decode cost. The remaining cost is the
cosine scan itself: numpy 11.34 ms vs Rust 8.25 ms (1.37×). The Rust
pass becomes the dominant cost — but only 1.37×, which is the same
"thin" ratio that made #450's `_flat_knn_map` leg a non-starter.

## 3. Design

### S1 — Note-level aggregate in the matrix (prerequisite)

`similar_notes` is path-level: it returns the best-matching section per
note (`GROUP BY file_path + MIN(dist)`). The matrix is per-section. Two
options:

- **(a)** Aggregate section vectors to note-level mean vectors in the
  matrix (matching `_note_ref_vector`'s renormalized-mean logic). This
  is the cleaner option and matches the existing similarity semantics.
- **(b)** Keep the per-section matrix and do the GROUP BY in Python.

**Decision: (a).** Add a note-level aggregate pass to
`rebuild_note_search.py` that writes one row per note (mean of section
vectors, L2-normalized) into a separate `embed_matrix_notes.f32` +
`.json`, OR add a `note_ids`/`note_offsets` index to the existing matrix
that groups sections by note. Prefer the separate file — it keeps the
section-level matrix untouched for `note_query.py`'s semantic recall.

> **Executed correction (2027-01-01): option (b), not (a).** Option (a)
> was based on a misreading: only the *reference* uses the renormalized
> mean (`_note_ref_vector`); each *candidate* note is scored by its
> **best section** (`GROUP BY file_path + MIN distance`). A note-mean
> matrix changes candidate scores and ranks. The shipped design keeps the
> existing per-section matrix and adds `note_ranges` grouping metadata
> (see Execution update §8).

Acceptance: `embed_matrix_notes.f32` has one row per distinct note in
`v_note_embeddings`; `EmbedMatrixStore.load()` returns it; `top_k`
returns note-level results.

### S2 — Route `similar_notes` through the matrix

Rewrite `similar_notes` (and `notes_like_entity`, `edition_companies`) to:

1. Load the note-level matrix via `EmbedMatrixStore().load()`.
2. Compute the reference note's mean vector (reuse `_note_ref_vector`
   logic, but read from the matrix instead of DuckDB).
3. Call `matrix.top_k(ref_vec, k)` — numpy by default, Rust via
   `cosine_knn.knn` when `SCRIPT_KNN=auto` and the abi3 .so is present.
4. Map indices back to (file_path, title) via `matrix.ids`.
5. Apply the `doc_type` filter in Python (or pre-filter the matrix by
   doc_type; the matrix meta already stores per-row doc_type if we extend
   it).

Keep DuckDB SQL as the fallback when the matrix is stale or missing
(the `load_notes_matrix` staleness-gated pattern).

Acceptance: `similar_notes` returns identical (file_path, title, sim)
tuples vs the SQL path on a live fixture; `notes_like_entity` and
`edition_companies` same. Timing recorded.

### S3 — Measure and decide #450

Run the #450 bench shape (17,550 × 512, k=10) on both paths:

- Path A: DuckDB SQL `array_distance` (current, 1.70 ms).
- Path B: matrix + numpy (expected ~11 ms minus decode).
- Path C: matrix + Rust (expected ~3.6 ms).

If Path C ≥ 5× Path A, adopt Rust and close #450. Otherwise, keep
numpy (1.37× is not worth an abi3 dependency on the serving path) and
record the verdict.

### S4 — (optional) master_query ledger re-run

Already done (2027-01-01): `master_query "embed cache"` captured at
3.882 s, 4 funnel stmts, 5 opens. No code change needed; the fix was
proper quoting in the ledger runner invocation.

### S5 — (optional) EXPLAIN ANALYZE audit of rebuild CTAS plans

Already done (2027-01-01): no inefficiency found on graph.duckdb. The plans
are dominated by sequential scans on small tables (32k–128k rows) with hash
joins. The `v_node(name)` index would save ~10 ms on `e_dir` build but is
not justified. Parked lens confirmed low-value; no slice needed.

Extended (2027-01-01): scanned all memory DBs (research, note_search,
papers, run_memory, embed_store, embed_matrix). Every table scans in
<0.1 s; no CTAS or aggregation bottleneck found. All tables are small
(<130k rows). No slice needed.

## 4. Acceptance criteria

1. `embed_matrix_notes.f32` + `.json` built during `rebuild_note_search`,
   one row per distinct note, L2-normalized mean of section vectors.
2. `similar_notes`, `notes_like_entity`, `edition_companies` return
   identical results vs the SQL path on a live fixture (top-k sets and
   scores, within 1e-6).
3. Staleness gate: if the matrix is stale/missing, fall back to DuckDB
   SQL (no error, just slower).
4. Timing recorded: Path A/B/C on the #450 bench shape.
5. `make types`, `ruff check`, `ruff format --check`, `static_checks`
   clean on touched files.
6. Targeted tests: `tests/test_graph_query_similar_notes.py` (new) +
   existing `tests/test_note_query.py`.

## 5. Risks

- **Path-level semantics:** the matrix must aggregate sections to note
  level correctly. `_note_ref_vector` already does this (renormalized
  mean). The matrix must replicate it exactly or scores diverge.
- **doc_type filtering:** currently done in SQL (`WHERE doc_type = ?`).
  The matrix needs per-row doc_type to filter in Python. Add it to the
  matrix meta or store a parallel array.
- **Staleness:** the matrix is rebuilt during `rebuild_note_search`.
  If the rebuild is skipped, the matrix goes stale. The staleness gate
  (count + dims check, as in `load_notes_matrix`) handles this.
- **Rust abi3 dependency on serving path:** even if Rust wins 1.37×,
  adding an abi3 .so to the serving path is a deployment cost. The
  verdict in S3 determines adoption.

## 6. Non-goals

- No change to `note_query.py` semantic recall (already uses the matrix).
- No change to `v_note_embeddings` DuckDB table (still the source of truth).
- No change to HNSW indexes (already shipped, #618 I10).
- No new Rust crate (reuse `cosine_knn`).

## 7. Projected outcome

| Metric | Today | After |
|---|---|---|
| `similar_notes(k=10)` | 1.70 ms (SQL) | ~3.6 ms (Rust) or ~11 ms (numpy) |
| Fetch+decode cost | 1,717.8 ms (avoided) | 0 (matrix is mmap'd) |
| #450 status | deferred | re-opened, measured, closed either way |

The win is not speed (SQL is already 1.70 ms) but eliminating the 1.7 s
decode wall that blocks any Python-side KNN. Whether Rust adopts depends
on the 1.37× ratio justifying an abi3 dependency — likely NO-GO, but
the measurement is the point.

## 8. Execution update (2027-01-01)

Implementation landed in the working tree on top of the `mat_notes` patch
(S1–S3; S4/S5 were already done before filing). Archived 2027-01-01 as
completed.md #633.

### 8.1 Design as shipped (corrects §3 S1)

The per-section matrix is kept. `rebuild_note_search._refresh_embed_matrix`
now also writes `note_ranges` into `memory/embed_matrix.json` — one entry
`[start, end, file_path, doc_type, title]` per note, contiguous because the
builder orders by `file_path, anchor`. A refresh against the live sidecar
rewrote 0 vector rows and wrote **1,437 ranges** over **19,601 sections**.

The lane (`helpers/graph/query.py`):

- `_note_matrix_cached()` — mmap load + cached per-section squared norms,
  keyed by matrix/meta mtime+size.
- `_path_level_knn_matrix()` — pure scorer. Query = renormalized mean of the
  reference note's sections (same as `_note_ref_vector`, float64 then f32).
  Candidates = **best section per note** by squared Euclidean distance
  (`GROUP BY file_path + MIN distance`), score `1 - min_dist²/2`
  (collapses to cosine on the unit-norm corpus; distance form preserves
  SQL parity on non-unit test vectors). Filters `sim > 0`, orders by
  `(-sim, path)` (same total order as SQL `dist, file_path`).
- `_note_matrix_lane_for_path()` — selector + staleness gate. Opt-in via
  `NOTE_KNN=matrix` (also accepts `auto`/`rust`); default `sql`. Gate:
  matrix meta count must equal `SELECT COUNT(*) FROM v_note_embeddings`
  and dims must match; any failure returns `None` → SQL lane.
- Wired into `similar_notes`, `notes_like_entity`, `edition_companies`.
  `notes_like_text` stays on SQL (it queries an arbitrary text vector, not a
  note reference).

### 8.2 S3 measurement and verdict

Parity on the real 19,601 × 512 sidecar vectors (4 reference notes across
company/chatter/sector/points_and_figures): **identical top-10 order**,
worst score drift **1.78e-7** (within the 1e-6 criterion).

Timing (temp embedded DuckDB built from the same sidecar, so like-for-like;
box idle, load ~0.9; median of 60 reps):

| Lane | Median | Min |
|---|---|---|
| SQL execute (prebuilt literal) | 30.0 ms | 27.7 ms |
| `similar_notes` SQL (raw) | 34.2 ms | 32.1 ms |
| matrix pure scoring (cached norms) | 3.09 ms | 2.72 ms |
| `similar_notes` matrix (raw) | 4.96 ms | 4.53 ms |

- **End-to-end ~6.9× faster** in the embedded like-for-like harness.
- The numpy matvec is ~1.3 ms; cached norms removed the second O(N·d) pass.
- **#450 verdict: Rust remains NO-GO.** The scan is already a single numpy
  BLAS matvec; the old Rust full-ranking leg was 8.25 ms (slower). The
  remaining cost is statement/probe overhead and (over the quack wire) the
  ~16 ms round-trip floor, not the kernel.
- **Default flipped to the matrix lane (2027-01-01, after the live A/B).**
  `NOTE_KNN` unset now selects `matrix`; `NOTE_KNN=sql` (or `off`/`0`/
  `false`) forces the SQL lane, and the staleness gate still falls back
  whenever the matrix is absent or out of sync with the graph.

### 8.3 Live graph rebuild + wire A/B (2027-01-01)

- Operator-authorized cycle: `make quack-stop` → `graph-rebuild` (data-only,
  ~2–3 s) → `stamp-centrality` → `make quack-start` + `quack-health` ok.
  `v_note_embeddings` now has **19,601 sections / 1,437 notes**, matching
  the matrix meta (`count=19601`, `note_ranges=1437`, `dims=512`).
- Wire A/B on `gq.connect()` (`on_wire=True`), 3 reference notes × 25 reps,
  clearing `_QUERY_CACHE` per call so the per-generation result cache does
  not mask the lane:

  | Run | SQL median | Matrix median | Speedup | Order | Drift |
  |---|---:|---:|---:|---|---:|
  | A/B `NOTE_KNN` toggle | 105.2 ms | 41.9 ms | 2.51× | identical | 1.29e-7 |
  | Default (unset) vs `sql` | 85.4 ms | 20.8 ms | 4.10× | identical | 1.29e-7 |

  The remaining matrix cost is quack round trips (dims probe + COUNT gate +
  generation lookup); the matvec itself is ~1 ms.

### 8.4 Not done / follow-up

- Tests shipped in the existing canonical file rather than the proposed new
  `tests/test_graph_query_similar_notes.py`: `TestNoteMatrixLane` in
  `tests/test_note_embeddings.py` (4 tests: SQL parity, decorated wiring +
  default-on / `NOTE_KNN=sql` off, stale-count fallback,
  best-section-vs-mean geometry).
- Validation: `test_note_embeddings.py` 35 passed; `test_embed_matrix.py` +
  `test_rebuild_note_search.py` + `test_rebuild_note_search_duckdb.py` +
  `test_graph_note_sidecar.py` 63 passed; `test_api_graph_unit.py -k "note
  or edition or similar or semantic"` 17 passed; `test_note_query.py` 15
  passed; `ruff check` clean; `ruff format` applied; `make static-checks`
  passed; `markdown_lint.py` clean; search indexes fresh.
- Archived 2027-01-01 as `doc/improvements/archive/database/materialized_note_embedding_matrix_2027_01_01.md`;
  completed.md #633.
