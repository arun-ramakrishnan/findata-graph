---
title: "master_query latency slices (convo mmap matrix, FTS unresolved-token skip, per-leg cosine vectorization)"
status: executed
filed: "2027-01-02"
executed: "2027-01-02"
completed_md: "634"
area: "search latency / master_query / convo_query / FTS legs"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header below STAYS for human readers; this block is the machine-checkable status (static_checks: Proposal lifecycle). -->

# master_query latency slices

**Date:** 2027-01-02 · **Status:** EXECUTED (2027-01-02) ·
**Area:** search latency / master_query / convo_query / FTS legs

## 1. Motivation

`master_query.py` fans out seven legs (docs, notes, scripts, memory, convo, git, gates) in a thread pool; wall-clock is the slowest leg. Measured 2027-01-01 (fresh process, hybrid, shared vector): docs 700–940 ms, notes 680–760 ms, scripts 800–830 ms, memory 570–580 ms, convo 1360–2670 ms, git 1190–1490 ms, gates 1060–1230 ms. `all7` wall 2478–2534 ms. The convo leg (289,841 parts × 384 dims) and git leg (pure-Python cosine over 1.58M genexpr calls) dominate; the gates/reports leg re-reads 59.8 MB of Markdown per query.

## 2. Evidence (measured 2027-01-01, this box)

| leg | one-shot ms | hotspot |
|---|---|---|
| convo | 1360–2670 | Arrow matrix load 971 ms (cold) + SQL cosine scan 115–278 ms + FTS 128–216 ms + OR-scan `_fetch_rows` 203 ms |
| git | 1190–1490 | pure-Python cosine 836 ms (`_consider` 3079 calls, 1.58M genexpr) |
| memory | 570–580 | pure-Python cosine 113 ms (214,947 genexpr over 419×512) |
| gates/reports | 1060–1230 | reads 9 report files (59.8 MB) + parses 5.25 MB qa report per query |
| notes | 680–760 | FTS macro fallback when any token unresolved (149 ms macro vs 8.7 ms top-k) |
| docs | 700–940 | subprocess start + imports; DuckDB cosine 42 ms |
| scripts | 800–830 | numpy import 97 ms in fresh child |

FTS leg detail (all stores, query "python asyncio timeout"):

| store | tokens resolved | fts_topk ms | macro fallback ms | dict postings |
|---|---|---|---|---|
| convo | python/asyncio/timeout all resolve | 128–162 | n/a (topk) | python 100,286; asyncio 181; timeout 13,588 |
| notes | python only (asyncio/timeout missing) | 8.7 (resolved subset) | 149 (macro) | python 47 |
| memory | python + timeout (asyncio missing) | n/a | 57 (macro) | python 610; timeout 51 |
| git | all three resolve | 36–88 (OR) | n/a | python 4,178; asyncio 39; timeout 410 |
| doc | all three resolve | 19 | n/a | python 2,439; asyncio 1; timeout 135 |
| script | python + timeout (asyncio missing) | n/a | macro | python 631; timeout 10 |

Key FTS finding: an unresolved token contributes zero to `match_bm25` (OR semantics), so dropping unresolved tokens from `fts_topk` is score- and count-equivalent. The all-or-none contract (`None, "macro"` on any unresolvable token) forces the 30–80× slower macro scan for partial misses. FTS5 token parity: `fts_query_tokens_duckdb` splits on non-alphanumerics and drops 1-char/digit-only tokens.

## 3. Design / Slices

### S1 — convo persisted mmap matrix (one-shot unlock)
- Add `helpers/core/convo_matrix.py` with `refresh_convo_matrix(db_path, ...)` and `load_convo_matrix(con, dims)`.
- Files: `memory/convo_matrix.f32` (N×384 f32), `convo_matrix.norms.npy`, `convo_matrix.{harness,part_id,provenance,agent,part_type}.npy` (fixed-width str), `convo_matrix.bili_{active,tier}.npy` (int8, -1/-128 for NULL), `convo_matrix.meta.json` (model, dims, count, stride, db mtime/size).
- Staleness gate: model match, live count match, db mtime+size match.
- `convo_query._load_matrix` tries persisted first (even under `cache_only`), then legacy Arrow build.
- `rebuild_convo_search.rebuild` refreshes the matrix after the meta window.
- Expected: one-shot convo cosine 233 ms (was 278–971 ms) and full `search()` 590 ms (was 2703 ms).

### S2 — FTS unresolved-token skip
- `duckdb_shared.fts_topk` and `fts_topk_count`: on an unresolvable token, skip it instead of returning `(None, "macro")`; all-unresolved → `([], "topk")` / `0`.
- Score/count parity preserved (unresolved term contributes 0 under OR).
- Expected: notes/memory/script legs avoid the macro scan on partial misses.

### S3 — git cosine vectorization
- Replace pure-Python `sum(a*b)` with `np.dot` in `_cosine_leg` (`_consider`).
- Expected: 836 ms → ~40–80 ms.

### S4 — memory cosine vectorization
- Same treatment in `_cosine_leg_memory_duckdb`.
- Expected: 113 ms → ~10–20 ms.

### S5 — convo cold-import deferral
- Defer `from helpers.core import local_embedder` and `from helpers.maintenance import rebuild_common` so a supplied `query_vec` does not pay the 86+75 ms import.
- Guard numpy/pyarrow imports behind the persisted-matrix path.
- Expected: -160 ms on the shared-vector path.

### S6 — master_query in-process legs (optional, higher risk)
- Run docs/scripts/convo/git in-process instead of subprocess where thread-safe; saves 300–500 ms interpreter startup per leg.
- Gate behind a flag; keep subprocess fallback.

### S7 — gates/reports index reuse
- `_run_reports` should query `gate_runs.duckdb` (runs/legs/test_facts already indexed) instead of re-reading 59.8 MB of Markdown.
- Expected: 1060–1230 ms → <100 ms.

### S8 — shared gemma vector
- Compute the gemma 512-dim vector once in `fan_out` and pass to notes/docs/scripts/memory/git so they skip the 40–52 ms loopback re-embed.
- Requires extending the runner kwarg to carry both vectors.

## 4. Acceptance criteria
- convo `search()` one-shot ≤ 700 ms (measured 590 ms after S1+S2).
- git leg ≤ 200 ms.
- memory leg ≤ 100 ms.
- notes leg with partial-token query uses top-k (mode `"topk"`), not macro.
- `tests/test_convo_search.py`, `tests/test_note_embeddings.py`, `tests/test_note_query.py` green.
- `make qa` targeted tests green (no full pytest).

## 5. Risks
- Persisted matrix is derived state; staleness gate must reject any mismatch or the lane silently searches a stale space.
- FTS skip changes a long-standing "any unresolvable → macro" contract; callers' total-count semantics rely on OR equivalence (verified for match_bm25).
- In-process legs (S6) touch thread-safety of DuckDB connections; keep subprocess default until measured.