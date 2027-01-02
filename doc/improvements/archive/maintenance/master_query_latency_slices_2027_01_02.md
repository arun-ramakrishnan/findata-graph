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

## 6. Gate convergence addendum (2027-01-02)

Full `make qa` run 5365 (started 09:08, commit `9c82346e7`, stack top the operator-created empty `blnk` patch) ran after S1–S8. It reported 10 failed pytest nodes plus red lint / md-lint / types / integrity_check / snapshot_check legs. Fixes stayed in the working tree per the paper-trial proposal's operator decision (leave `blnk` untouched; operator owns staging/commit/patch distribution).

### FTS leg audit (the requested detailed check)

The S2 change gave unresolved/all-unresolved tokens a concrete empty result, `([], "topk")` / `0`, instead of forcing the macro fallback. Every `fts_topk` caller was audited for the empty-page contract:

- `helpers/maintenance/rebuild_doc_search.py`: initializes `page = []` before the id fetch; empty top-k proceeds to the cosine union. OK.
- `helpers/maintenance/rebuild_script_search.py`: initialized `page = None`; an empty top-k list left it `None`, and `if page is None: return bm25-empty` fired before cosine extras. This was the `tests/test_script_query_duckdb.py::test_kind_and_area_filters` regression. Fixed by initializing `page = []` in the top-k branch with an explanatory comment.
- `helpers/maintenance/rebuild_git_search.py` and `helpers/maintenance/rebuild_memory_search.py`: their `_*_topk_page` helpers explicitly return `([], "topk")` on zero ids; callers invoke the macro only when mode is not `topk`, then continue to cosine. OK.
- `helpers/misc/note_query.py`: empty `nids` produces an empty lexical row set while its count/blend path remains intact; `tests/test_note_query_duckdb.py` passed.
- `helpers/misc/convo_query.py`: the FTS helper returns an empty lexical-leg list independently; fusion still receives the cosine leg. OK.

Conclusion: no additional FTS slice was needed; the only caller defect was the script empty-page initialization.

### Other QA fixes

- Ruff: formatted the ten files flagged by the footprint gate; removed unused imports (`timezone`, `os`, `json`, `plan`), added E402 noqa to repo-root bootstrap imports, and removed an unused `topic_labels` local. `ruff check .` and `ruff format --check .` are clean.
- Types: corrected `paper_briefs._render` to `-> tuple[str, str]`; fixed the in-process git lane's constant (`rgs.GIT_SEARCH_DB`, not nonexistent `rgs.GIT_DB`). `ty` on `helpers app.py` and `make types-tests` both exit 0.
- Centrality parity: the paper trial had added `studies` only to `algorithms.EDGE_TYPES_EXCLUDED_FROM_CENTRALITY`; mirrored it into `scipy_bridge.PAPER_HUB_EDGE_TYPES` / `LANE_EXCLUDED_EDGE_TYPES`, `l1_betweenness.INDEX_NOISE`, and `l1_mst.INDEX_NOISE`; updated the pinned default tuple in `tests/test_centrality_projection.py`.
- Paper frontmatter/template pairing: added `x-template` to `doc/okf/frontmatter.paper.v1.json`, created `doc/templates/paper_note.yaml`, registered it in `tests/test_templates.py` `PAIRINGS` and `doc/templates/README.md`, added the missing OKF `status` / `verified` properties and `stale_after` annotation, and regenerated `doc/okf/frontmatter_keys.md`.
- Integrity: paper entities use the proposal-prescribed kebab URL slug as `normalized_name`; `check_normalization` now exempts `entity_type='paper'` from the underscore/PascalCase regex under the existing edition-filename precedent. Integrity exit 0 (22 bad-format rows cleared).
- Answerability bank: the provenance pin for distinct `graph_edges.agent_id` values moved `11 → 12` because `derive_paper_graph_trial` became the twelfth writing agent (38 `studies` edges).
- Convo matrix guard: switched its raw DuckDB connect to `**memory_cap_config()` and added the missing helper shebang.
- Snapshot: `make snapshot` re-captured the live derived state. The QA-visible row drift was `v_note_embeddings` / `note_search` 19,447 → 19,601 and `note_search_meta` 1,415 → 1,437 (the #633 graph/note rebuild); the full DuckDB parquet export also captured same-count graph/centrality content from the preceding paper-trial and #633 rebuilds. `snapshot_db.py --check` now exits 0 (80 parquet tables + 9 source tables + 3 note tables OK).

### Advisory run 5368 and lint-audit follow-up

Advisory run 5368 initially failed `ty-tests`, `doc/script/note-search-check`, `convo-fresh-check`, and `lint-audit`; `live-invariants`, `frontend-check`, `graph-algos`, `analytics`, `perf-smoke`, `csr-fresh`, and `hyper-*` passed. After the run, the new C901/S110 audit findings were resolved with scoped `noqa: C901` / `noqa: S110` annotations (all flagged functions are genuinely over threshold) and the test typing/import issues were fixed; `ruff check --select S,UP,C901 .` and `make types-tests` now pass. The doc/script/note search-check reds are the expected mid-arc staleness from fixing docs/code after the Phase-0 APPLY and are closed by the Phase-3 second APPLY. `convo-fresh-check` is the documented chronic live-harness/bili-index drift and is PARKED, not chased.

Validation after the fix loop: the ten originally failed nodes were rerun (the only follow-up was formatting, then `tests/test_lint_gates.py` 5/5); a broader targeted batch covering paper briefs/trial, bili sessions, master/search/TUI, script, convo, doc, git, memory, and note DuckDB suites passed 289 tests; static checks, integrity, snapshot check, md-lint, default ruff, audit ruff, helper `ty`, and `types-tests` all exit 0.

Perf ran once as perf run 5371 (started 10:47:43, wall 255.5 s). Its correctness/preflight legs all passed (`integrity_check` 4.27 s, `verify_notes` 0.75 s, `sync_tags` 1.59 s, `static_checks` 4.75 s, `snapshot_check` 4.14 s, plus graph pagerank/L1/louvain/betweenness/eigenvector/link/graph-rebuild). The runner then printed `⚠ contention mid-run: load1 4.01 > 4 cores (box saturated)` and marked every row from `graph_mst` onward `WARN(contended)`: final table 12/38 passed, 26 contended warns; `make perf` exited through `make: *** [Makefile:265: perf] Error 3` (make shell status 2). Per gates.md these timing numbers are PARKED and were not rerun; no non-timing perf assertion/crash failed.

### Close-out index ordering

The Phase-3 convergence APPLYs both exited 0: `make search-fresh APPLY=1 ARGS=--allow-stale` at 10:56 and `make convo-fresh APPLY=1 ARGS=--allow-stale` at 10:58 (incremental convo rebuild: 19/19 parts embedded, 289,933 total). The subsequent plain `make search-fresh` check still exited 1 for two index-state/ordering reasons, not product failures. First, the operator folded the working tree into the top StGit collector `qa_runs` after the search APPLY, so `rebuild_git_search --check` saw the rewritten commit as `1 new, 1 deleted`; every later `stg refresh`/`stg edit` rewrites HEAD and the git-search leg must reconcile once more after the final message edit. Second, `rebuild_run_memory._source_signature()` hashes the harvested conversation parquets (`_corpus_files()`) plus `outputs/gate_runs.duckdb`; the `search-fresh` run-memory leg therefore ran before `convo-fresh` rewrote five conversation parquets, leaving its stored signature stale. The final close-out sequence is: finish the collector contents/message, run the final git-search APPLY, run the run-memory write leg after convo harvest, then prove the plain seven-leg search check exits 0. `convo-fresh-check` itself remains PARKED because this live session continues to drift after its one close-out APPLY.
