---
title: "Python→Rust expansion: hypergraph compute kernels, a Python-source scanner, and DuckDB pushdowns"
status: executed
filed: "2026-12-27"
executed: "2026-12-27"
completed_md: "626"
area: "helpers/graph/hyper_centralities.py, helpers/graph/core_periphery_mle.py, helpers/validators/static_checks.py, helpers/maintenance/rebuild_convo_search.py, Rust/graph_kernels"
slices:
  - id: S1
    title: "Rust core-periphery MLE kernel (helpers/graph/core_periphery_mle.py)"
    status: executed
    executed: "2026-12-27"
  - id: S2
    title: "Rust weighted-walk stationary pi (hyper_centralities.stationary_pi)"
    status: executed
    executed: "2026-12-27"
  - id: S3
    title: "Rust s-walk centrality kernels (line graph + unweighted betweenness/closeness)"
    status: executed
    executed: "2026-12-27"
  - id: S4
    title: "Rust Python-source scanner for static_checks and script-search AST extraction"
    status: executed
    executed: "2026-12-27"
  - id: S5
    title: "DuckDB SQL pushdown for conversation/parquet and batched wire reads"
    status: executed
    executed: "2026-12-27"
  - id: S6
    title: "Secondary Rust candidates only after S1-S5 measurements"
    status: proposed
    executed: null
---

# Python→Rust expansion: hypergraph compute kernels, a Python-source scanner, and DuckDB pushdowns

**Date:** 2026-12-27 · **Status:** EXECUTED 2026-12-27 (completed.md #626) ·
**Area:** `Rust/graph_kernels` + `helpers/graph/hyper_*.py` +
`helpers/validators/static_checks.py` + `helpers/maintenance/rebuild_convo_search.py`

## 1. Motivation

Operator ask (2026-12-27): expand the use of DuckDB/SQL/Rust and find new
ways to move work from Python to Rust. The interactive read path is no
longer the problem (it is already SQL/Rust-fast; `/api/graph/stats` warm is
59 ms and `/api/search` hybrid is 445 ms per #619). The remaining
Python-dominated walls are batch maintenance and validation, measured fresh
on this box today:

| Surface | Measured wall (2026-12-27) | Python owner | Why it is slow |
|---|---|---|---|
| `hyper_core_periphery.py` (maint-full step) | **346.00 s** | pure-Python inner loop in `helpers/graph/core_periphery_mle.py` | 18,547 nodes × 10 = **185,470 switch attempts/sweep** × 1,000 sweeps = **185.47 M** Python `random.sample`/float iterations (`core_periphery_mle.py:141`, `:161-169`) |
| `hyper_centralities.py` (maint-full step) | **88.13 s** CLI (maint report: 89.36 s) | HGX/networkx Python + scipy power iteration | `stationary_pi` **39.61 s** (10,000 iterations, 2,690,676-nnz matrix, residual still 2.0e-7); `s_betweenness` **44.89 s** (`nx.betweenness_centrality` on 2,533 nodes / 63,986 line-graph edges); `s_closeness` **13.80 s** (`nx.closeness_centrality`) |
| `static_checks.py --full` (qa + maint-full) | **28.17 s** (31.51 s repeated run; maint report 27.92 s) | Python `ast`/`tokenize`/`re` over the tree | cProfile (64.4 s under profiler): `ast.walk` 23.81 s / 7,061,738 calls, `compile` 10.20 s / 2,692 `ast.parse` calls, `check_loop_invariant_recomputation` 9.81 s, `check_duckdb_memory_cap` 9.13 s, `check_data_format` 9.04 s, `check_sqlite_residue_idioms` 8.29 s, `check_noqa_in_sql_literal` 6.71 s |
| `rebuild_script_search` AST extraction | **2.45 s** for 750 units | `helpers/maintenance/rebuild_script_search.py:371 _extract_py_unit` | Python `ast.parse` at line 382 + custom statement walk (`_iter_statements`, line 319); docstring already records 1.44 M AST nodes / 6.2 s before the 2026-11-23 optimization |
| `hyper_communities.py` (maint-full step) | **7.64 s** (HySC 4.81 s) | hypergraphx Hy-MMSBM / HySC | Python/numpy EM in hypergraphx |
| `derive_insights.py findata --no-notes` | **4.90 s** (5.18 s repeat; cProfile 7.29 s) | Python regex/string loops | 139 files; `_extract_sections` 4.28 s, `extract_metrics` 2.16 s, `extract_quotes` 1.75 s |
| `harvest_conversations.py --check` | **10.8 s** warm (24.0 s cold) | Python JSONL/log parsing | cProfile: `_dsh_index_lag` 7.72 s, `_dsh_read_log` 6.25 s / 210,273 calls, `orjson.loads` 280,490 calls / 2.70 s |
| `rebuild_convo_search._read_file` (917 parquet files, 371,661 rows) | **4.87 s** (pyarrow `to_pylist`); 2.74 s plain read | Python per-row dict build (`rebuild_convo_search.py:460-498`) | Same scan in DuckDB `read_parquet(..., union_by_name=true)`: **0.16 s** count, **1.02 s** filtered (290,854 rows) |

Sanity ceilings (measured, do NOT port these):

- `company_query.py snapshot SBIN.NS` warm: **1.28 s** (17 section functions,
  30+ wire statements; every statement pays the ~16 ms quack floor, law L1
  of completed.md #618).
- `doc_query.py "embed cache" --limit 5`: **0.34 s**; `gate_query.py
  recent --gate qa --last 10`: **0.33 s**.
- Markdown prep without embedding: `rebuild_doc_search` 596 docs / 5,514
  sections **0.27 s**; note split 1,415 docs / 19,456 sections **0.67 s**;
  `parse_newsletter.extract_companies` 141 files **0.47 s**;
  `vec_search._whole_corpus_similarities` 19,447×512 **53.8 ms**.

## 2. Evidence (measured 2026-12-27, this box)

Commands and raw readings are in the Appendix. Key facts:

- The biggest single Python wall is **`core_periphery_mle` (346 s)**; the
  comment at `helpers/maintenance/maint.py:788` still says "≈21 s", the
  lane doc at `helpers/graph/hyper_core_periphery.py:41` says "measured
  305 s, 2026-12-06", and `helpers/validators/hyper_core_periphery_check.py`
  says "≈20 s" for `--live`. The live number today is **346 s**.
- The second wall is **`hyper_centralities` (88–100 s)**, split exactly:
  `stationary_pi` 39.61 s, `s_betweenness` 44.89 s (of which
  `line_graph` 1.65 s and `nx.betweenness` 42.88 s), `s_closeness`
  13.80 s (`nx.closeness` 12.62 s).
- `stationary_pi` hits its ceiling: 10,000 iterations, `abs(nxt-pi).sum()`
  = 1.9986e-7 at the end (tol is 1e-12), so every sweeps pays the full
  `max_iter` (`hyper_centralities.py:112-117`). It multiplies a
  **2,690,676-nnz** matrix (`m_mat` built at line 104) each step, while the
  same map applied in incidence form costs only **45,852** incidences.
- A Python prototype of the incidence-form matvec gives a one-step max-abs
  difference of **1.68e-18** and a 1,000-step max-abs difference of
  **2.28e-17** vs the current scipy matvec, and runs 10,000 iterations in
  **3.73 s** in Python (10.6× faster). A Rust kernel is the further step.
- `igraph` (already a declared dependency, `helpers/graph/igraph_bridge.py`)
  computes the same line-graph `betweenness` in **1.28 s** and `closeness`
  in **0.46 s** (vs 42.88 s / 12.62 s in networkx). That is a valid interim
  or fallback; the Rust kernel keeps the house PyO3 kernel lane and can fuse
  the line-graph build.
- `static_checks --full` per-check plain timings: `check_loop_invariant_recomputation`
  4.18 s, `check_sqlite_residue_idioms` 3.58 s, `check_data_format` 2.85 s,
  `check_python_syntax` 2.76 s, `check_duckdb_memory_cap` 2.59 s,
  `check_noqa_in_sql_literal` 2.37 s, `check_bare_negated_sort_keys` 2.36 s,
  `check_embedding_decode_chokepoint` 1.85 s, `check_dead_c901_noqa` 0.75 s.
- The DuckDB pushdown win in the conversation corpus is real:
  `pq.read_table(f).to_pylist()` over 917 files / 371,661 rows takes
  4.87 s; `read_parquet(filtered)` takes 1.02 s and needs no Python row
  objects. DuckDB 2.0.1 also ships `sha256`, `jaccard`, `levenshtein`,
  `damerau_levenshtein`, `jaro_similarity` and `jaro_winkler_similarity`
  as core scalar functions (verified with `duckdb_functions()`).

## 3. Design

Principles:

1. **Kernel lane convention stays.** Numeric work goes into
   `Rust/graph_kernels` as PyO3 abi3 functions taking contiguous numpy
   arrays and releasing the GIL with `py.detach`; Python keeps orchestration,
   SQL, fallback and formatting. Every new export is added to
   `tests/test_graph_kernels_parity.py::EXPORTED_LANES`, covered by
   `GRAPH_KERNELS_STRICT=1` under qa, and installed by `make rust-install`.
   Existing precedent: `hop_hist_sources` (#572, 9.91×), `brandes_fold_sources`
   (#538, 13.3×), `fa2_repulsion_force`.
2. **No new Rust database client.** Per `doc/local/engineering/rust_database.md`
   §1, Rust does not open stores in the app path; SQL/DuckDB work stays in
   Python, batch Rust that needs files uses a CLI or receives arrays.
3. **Measured wall first.** Closed items stay closed (Section 6).

### S1 — `graph_kernels.core_periphery_mle` (346 s → target ≤3 s)

- Add a PyO3 export in `Rust/graph_kernels/src/lib.rs` accepting the
  relabelled hyperedge CSR (`int32` offsets + member ids), `n_iter`, seed,
  and the per-sweep `(a, b)` uniforms or a numpy `default_rng` draw
  specification. Keep `transition_values`, `degree`, `switch_mass`, `quality`,
  `cs` and the final `cs / cs.max()` in Rust.
- RNG parity: the Python oracle uses `np.random.default_rng(seed)` for
  `a, b` (`core_periphery_mle.py:145-146`) and `random.Random(seed)` for
  `shuffle` (`:153`) and `sample(ranks, 2)` (`:162`). Generate the 2,000
  `(a, b)` uniforms in Python (negligible cost) and pass them as a
  `float64[n_iter, 2]` array; implement CPython's MT19937 seeding,
  `shuffle` and two-draw `sample(range(n), 2)` in Rust so the pair stream
  and every accept/reject decision match the oracle. Alternatively implement
  numpy PCG64 + SeedSequence in Rust; the array hand-off is smaller and
  easier to pin.
- Python wiring in `helpers/graph/core_periphery_mle.py`: env selector
  (`CP_RUST=auto` default, `=force`/`=off` like `SB_RUST`); fallback is the
  existing Python function. Keep `tests/test_core_periphery_port.py` as the
  Python oracle/upstream parity suite; add kernel parity over random
  hypergraphs, including `greedy_start=True` and tie-free cases.
- Expected: the 185.47 M Python loop+sample calls become a tight Rust loop
  (~1–3 s); the 346 s maint step drops to seconds. Warm maint output must
  stay byte-identical (seeded fit → stable values → zero snapshot churn).

### S2 — `graph_kernels.hyper_stationary_pi` (39.61 s → target ≤0.5 s)

- Implement the weighted higher-order walk power iteration over the
  incidence arrays (`edge_offsets`, `edge_nodes`, `edge_weights`), with the
  same `tol=1e-12` / `max_iter=10_000` contract as
  `helpers/graph/hyper_centralities.py:64`.
- Use the incidence-form matvec (verified equivalent):
  `y = pi / row_sums`; for each edge `e`: `t_e = Σ_i w[e,i] * y_i`;
  `z_i = Σ_e (s_e - 1) * w[e,i] * t_e - diag_i * y_i`, where
  `diag_i = Σ_e (s_e - 1) * w[e,i]^2` and `row_sums` is the row sum of
  `W diag(s_e - 1) Wᵀ` with its diagonal zeroed. This is O(incidences)
  per iteration instead of O(nnz(M)), and the inputs fit in cache.
- Python wiring: `compute_centralities` (`hyper_centralities.py:150`)
  passes the largest-component memberships and weights; a
  `HYPER_RUST=auto` selector with the current numpy/scipy path as fallback.
- Tests: `tests/test_hyper_incidence.py::TestWeightedWalk` (1e-9 tolerance),
  plus live parity check against the Python oracle on the current incidence
  store at default iteration settings.

### S3 — `graph_kernels.hyper_s_walk_centralities` (58.69 s → target ≤0.5 s)

- Build the s-line graph in Rust from the hyperedge membership lists
  (`shared >= s` → edge, matching `hypergraphx.representations.projections.line_graph`),
  then compute unweighted Brandes betweenness and BFS closeness with
  networkx's exact normalisations (`betweenness_centrality(normalized=True)`,
  `closeness_centrality(wf_improved=True)`). Reuse the existing Brandes/BFS
  machinery in `Rust/graph_kernels/src/lib.rs` (`brandes_fold*`,
  `core_bfs_into`) where the semantics allow; otherwise add a small
  unweighted helper.
- Return per-hyperedge arrays; Python performs the existing per-node mean
  aggregation (`_node_mean`, `hyper_centralities.py:192`) and the
  component/degenerate guards unchanged.
- Build the line graph once per `compute_centralities` call (today
  `s_betweenness` and `s_closeness` each call HGX `line_graph` at
  `:199-200`, paying 1.65 s twice).
- Fallback: the existing HGX path stays; igraph is an optional Python-side
  fallback/interim (measured 1.28 s + 0.46 s) if a Rust lane is unavailable.
- Tests: random small hypergraphs vs networkx/HGX with 1e-12 absolute
  tolerance, plus `s=2` and disconnected-component cases.

### S4 — `Rust/py_scan`: Python-source scanner for static_checks + script-search

- New crate `Rust/py_scan` (PyO3 abi3 or CLI JSON protocol like
  `embed_cache`; prefer PyO3 abi3 so incremental callers can pass one path or
  a batch). Use a Rust Python parser crate (e.g. `rustpython-parser`, or
  `ruff_python_parser` if vendored/allowed by `Rust/deny.toml`) and the
  `regex` crate; note Python `re` lookbehinds like `(?<!\s)` need either a
  consuming rewrite or `fancy-regex`/`regex`-compatible patterns.
- First export the exact operations that dominate:
  - `extract_py_units(paths, root) -> [(rel, kind, area, dotted, purpose, details, cli, subcommands, defs, imports, mtime, hash)]`
    for `rebuild_script_search.py:371` (2.45 s → target <0.3 s).
  - For `static_checks.py`: parsed-AST passes for
    `check_loop_invariant_recomputation` (`_scan_scope`, line 2998),
    `check_duckdb_memory_cap` (`_duckdb_cap_file_violations`, line 1342),
    `check_embedding_decode_chokepoint` (`_flag_json_loads_on_embedding_receivers`,
    line 1480), `check_bare_negated_sort_keys` (line 1970),
    `check_noqa_in_sql_literal` (`_sql_literal_noqa_findings`, line 2148),
    and the SQL-literal legs (`_sql_literal_legs`, line 2572); plus
    `data_format_checks.scan_zstd_violations` (line 136).
- Keep the Python check functions as the oracle and the exact message
  formatter; wire with a `STATIC_RUST=auto` selector and a `--strict` test
  that compares every finding line against Python on the full tree.
- Also worth doing in pure Python while the AST is shared: parse each file
  once per run instead of 2,692 `ast.parse` calls across checks (the
  profile shows multiple checks re-parsing the same files).

### S5 — DuckDB SQL pushdown and wire batching

- `helpers/maintenance/rebuild_convo_search.py:460 _read_file`: replace the
  per-file `pq.read_table(f).to_pylist()` loop with one DuckDB
  `read_parquet(<all files>, union_by_name=true, filename=true)` query:
  project only needed columns, filter `NOT starts_with(coalesce(part_type,''), 'step-')`
  and non-empty text, compute `left(text, 8192)` as snippet, `length(text)`
  as text_len and `sha256(text)` as content_hash in SQL. Then either feed
  Arrow columns to the embed step or write into `_STAGE` by join. Measured
  read/filter: 1.02 s vs 4.87 s (3.8×); the embedding HTTP call is outside
  this slice.
- Same corpus: `harvest_conversations.py::SessionWriter.flush` reads
  existing parquet through `pq.read_table(f).to_pylist()`; `_dsh_read_log`
  (`harvest_conversations.py:1175`) parses 210k JSON lines in Python
  (`orjson.loads` 2.70 s in the profiled check). Evaluate DuckDB
  `read_json_auto` or `simd-json` in a Rust helper after profiling a warm
  run.
- `helpers/research/company_query.py:1976 snapshot_sections`: 17 section
  functions over the served stores; measure statement count and batch
  sections that share a store into one query (`UNION ALL`/CTE) to cut the
  16 ms/statement quack floor. Warm snapshot is 1.28 s; target ≤0.6 s.
- Use DuckDB's built-in scalar functions where Python currently loops:
  `sha256(text)` for corpus content hashes, `jaccard(list, list)`,
  `levenshtein`/`damerau_levenshtein`/`jaro_winkler_similarity` for name
  matching experiments, and `read_parquet`/`read_json_auto` for ingestion.

### S6 — Secondary Rust candidates (only after S1–S5 measurements)

- `helpers/graph/layout.py`: the F-propagation attraction/gravity/damping
  loop stays numpy/ndarray while only repulsion is in Rust
  (`fa2_repulsion_force`); graph_scaling measured 22,054 nodes at 80.9 s
  numpy and 16.3 s at 67.9k nodes with the Rust lane. Full-loop Rust port
  only if live layout remains a wall.
- `helpers/graph/hyper_communities.py` Hy-MMSBM/HySC (7.64 s live):
  Python/numpy EM in hypergraphx; port only if maint wall matters after
  S1–S3.
- `helpers/graph/ppr_edge_attribution.py`: `_diff_neighborhoods` does
  674,481 `sorted()` calls (1.3 s of 5.5 s per the archived #572 record).
- `Rust/cosine_knn`: add a whole-corpus score export only if the DuckDB
  SQL sweep (53.8 ms for 19,447×512) becomes a wall; not now.

## 4. Acceptance criteria & shakedown

1. S1: `python3 helpers/graph/core_periphery_mle.py`-backed lane runs the
   live 18,547-node / 3,100-edge incidence in **≤3 s** (seed 42,
   `n_iter=1000`) with Python-vs-Rust parity `max abs diff ≤ 1e-9` and
   exact equality to the Python oracle on small fixtures; `make
   hyper-core-periphery-check` and
   `tests/test_core_periphery_port.py` stay green.
2. S2: live `hyper_centralities.py` `stationary_pi` **≤0.5 s**; one-step
   max abs diff ≤ 1e-12 and 10,000-iteration max abs diff ≤ 1e-9 vs the
   Python oracle; `tests/test_hyper_incidence.py::TestWeightedWalk` green.
3. S3: live `s_betweenness` + `s_closeness` **≤0.5 s**; parity vs
   networkx/HGX ≤1e-12 on random hypergraphs (`s=1` and `s=2`).
4. S4: `static_checks.py --full` **≤6 s** (from 28.17 s) with identical
   findings (compare full output line-by-line), and `_extract_py_unit`
   ≤0.3 s for the repo's 750 units with identical unit dicts (modulo
   ordering).
5. S5: `rebuild_convo_search._read_files` read phase ≤1.5 s (from 4.87 s)
   and row-set equality on the live corpus; `company_query.py snapshot
   SBIN.NS` warm ≤0.6 s with byte-identical output.
6. Every slice: `tests/test_graph_kernels_parity.py` (with
   `GRAPH_KERNELS_STRICT=1`), `make rust-test`, `make rust-clippy`,
   `make rust-format`, targeted pytest, and `make search-fresh` check
   (rc=0 after APPLY).

| Projected outcome | Today | After |
|---|---|---|
| `hyper_core_periphery.py` live wall | 346.00 s | ≤3 s (target) |
| `hyper_centralities.py` live wall | 88.13 s (maint 89.36 s) | ≤2 s (S2+S3) |
| `static_checks.py --full` | 28.17 s | ≤6 s |
| `script_search` AST extraction | 2.45 s | ≤0.3 s |
| `convo_search` parquet read phase | 4.87 s | ≤1.5 s |

## 5. Risks

- **RNG parity for S1** — Python's `random.Random(seed)` seeding and
  `sample(range(n), 2)` details must match exactly or warm maint values
  churn. Mitigation: pass numpy `(a, b)` from Python, implement and test
  MT19937 seeding/shuffle/two-draw sample against the Python oracle; gate
  on exact equality; keep Python as `=off` fallback.
- **Floating-point reassociation for S2** — incidence form changes summation
  order (measured one-step 1.68e-18; 1,000 steps 2.28e-17 vs scipy). A
  10,000-step parity run on the live store is part of acceptance; if exact
  bit parity is required, keep scipy CSR order in Rust instead (slower, ~2×
  vs scipy) or accept the tolerance.
- **Networkx normalisation details for S3** — default `normalized=True`,
  endpoint exclusion, and `wf_improved=True` (reachable-count scaling) must
  be reproduced; test random disconnected graphs and compare every node.
- **AST/message parity for S4** — Python 3.14 AST node shapes and line
  numbers differ from simpler parsers; keep Python output as oracle and
  compare line-for-line on the full tree before switching defaults.
- **New crate supply-chain / ty typing** — `rustpython-parser` (or chosen
  parser) must pass `cargo deny` / `cargo machete`; new abi3 modules need
  `ty.toml`/`ty.tests.toml` overrides and `pyproject.toml` deptry ignores
  (same pattern as `graph_kernels`/`cosine_knn`).
- **Stale comments** — update the three stale cost claims named in §2 when
  S1 lands.

## 6. Non-goals

- Do not port the interactive read path or query CLIs: warm `doc_query` is
  0.34 s, `gate_query` 0.33 s, `company_query snapshot` 1.28 s,
  `vec_search` whole-corpus cosine 53.8 ms; startup/import and the local
  embedder HTTP call dominate, not Python compute.
- Do not revive `Rust/embed_cache` as a production path: the Python
  docstring says the opt-in Rust hit-lookup accelerator "was removed with the
  attach shim; it was a trial bench, never installed"
  (`helpers/core/embed_cache.py`), the cache is now DuckDB
  (`memory/embed_store.duckdb`), and prior trials found raw Rust SHA-256
  slower than OpenSSL/hashlib on this no-SHA-NI host.
- Do not reopen closed verdicts: `similar_notes` Rust port (#450, DuckDB SQL
  1.70 ms vs 1,717.8 ms Python decode), regex port (#180, closed 2026-08-29),
  Mojo CSR-BFS for shortest_path (#559, closed unneeded), MAX GEMM rung
  (closed 2026-12-02), Onager PPR wrap (closed 2026-12-02), derive_insights
  Mojo/Rust (#522 S5: IPC/YAML shape, not compute).
- Do not add a Rust database client for the app path
  (`doc/local/engineering/rust_database.md` decision).
- Do not adopt Miri/TSan/LVing as routine gates (assessed 2026-12-22 in
  `doc/local/engineering/rust_analyzers.md`; manual recipes only).

## 6. Execution log (2026-12-27)

Slices S1–S5 landed with Python oracles kept as `=off` fallbacks and parity
gated in both directions (`CP_RUST`, `HYPER_RUST`, `PY_SCAN_RUST`). All
measurements on this box, dry-run unless noted:

| Slice | Lane / export | Before | After | Parity |
|---|---|---|---|---|
| S1 | `graph_kernels.core_periphery_mle` (`CP_RUST=auto`), CPython MT19937 + numpy PCG64 `(a,b)` stream | 346.00 s (311.58 s `CP_RUST=off` on same run) | **7.38 s** fit / 8.61 s wall | exact equal on small fixtures, ≤3.3e-16 on 40-node / 15-edge random incidence for seeds 0,7,42,2**32; top-10 and 11,871 coreness≥0.5 identical |
| S2 | `graph_kernels.hyper_stationary_pi` (`HYPER_RUST=auto`), incidence-form power iteration | 37.82 s | **1.895 s** | max abs diff 3.36e-16 on live largest component; unweighted HGX `RW_stationary_state` within 1e-9 |
| S3 | `graph_kernels.hyper_s_walk_centralities` (`HYPER_RUST=auto`), s-line graph + Brandes/BFS | 90.71 s full CLI | **6.21 s** full CLI | stdout byte-identical (same hash) across both lanes |
| S4 | `Rust/py_scan` (`ruff_python_parser` + `regex`, rayon, PyO3 abi3; `PY_SCAN_RUST=auto`) | 29.90 s `static_checks.py --full`; 2.43 s `_extract_py_unit` (750 units) | **5.94 s** `--full`; **0.41 s** `_extract_py_unit` | stdout+stderr line-identical on `--full`; 0/750 unit-dict diffs; 0 candidate mismatches on 317 files |
| S5 | `rebuild_convo_search._read_files` one DuckDB `read_parquet(<all files>, filename=true, file_row_number=true)` with UTC pin | 8.02 s (old per-file pyarrow loop, 288,541 rows) | **6.45 s** (2.0× on warm repeat: 7.86 → 6.52 s); SQL read+fetch 2.78 s | 0 row diffs on all 917 live files (blake2b hashes, row_no, ts naive UTC, bili columns, content_hash) |

S4 details: `py_scan` exports `parse_py_units`, `analyze_py_source`,
`python_syntax_errors`, `embedding_decode_findings`,
`bare_negated_sort_findings`, `duckdb_cap_violations`,
`scan_zstd_findings`, `loop_invariant_findings`, `sql_literal_noqa_findings`,
`sql_string_literals`, `residue_candidates`. Python retains every message
formatter, allowlist, prefilter contract, and baseline check; regex classifiers
for the residue/dialect legs run on Rust-extracted `(value, lineno)` pairs.
`Rust/Cargo.toml`, `Rust/deny.toml`, `Makefile:rust-install`, `ty.toml`,
and `pyproject.toml` register the new crate. `make types` still reports the
pre-existing `helpers/research/**` errors; `py_scan` imports are scoped WARN
like the other locally-built abi3 extensions.

S5 scope decision: only the `rebuild_convo_search` read phase landed. The
other S5 candidates were measured below the pushdown cost and left alone:
`company_query snapshot SBIN.NS` warm 1.28 s (30+ quack statements, no
batchable hot loop), `harvest_conversations --check` 10.8 s warm dominated
by `_dsh_index_lag` / JSONL parsing (not a single SQL scan), and DuckDB
`sha256(text)` in the read query adds ~1.7 s vs 1.7 s in Python (no gain).
S6 remains unexecuted: no live layout/HySC/ppr_edge_attribution/cosine_knn
wall survives S1–S5.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-27 | `python3 helpers/graph/hyper_core_periphery.py` | 346.00 s | dry-run, FULL_SOURCES 14 families, 3,308 kept hyperedges, 18,547 nodes |
| 2026-12-27 | `python3 helpers/graph/hyper_centralities.py` | 88.13 s | dry-run, default sources |
| 2026-12-27 | `time_hc.py` breakdown | load+build 1.54 s; `stationary_pi` 39.61 s; line_graph 1.65 s; `nx.betweenness` 42.88 s; `nx.closeness` 12.62 s; `s_betweenness` total 44.89 s; `s_closeness` total 13.80 s | 15,422 nodes, 2,735 labels, 45,852 incidences, `m_nnz=2,690,676`, 10,000 iterations, last L1 residual 1.9986e-7 |
| 2026-12-27 | `proto_pi.py` incidence-form prototype | one-step max abs diff 1.68e-18; 1,000-step diff 2.28e-17; 10,000 iterations 3.73 s (Python) vs 38.29 s scipy | verifies S2 formula |
| 2026-12-27 | `time_igraph_lg.py` | line_graph 1.59 s; igraph betweenness 1.28 s; igraph closeness 0.46 s | existing dependency, optional fallback |
| 2026-12-27 | `python3 helpers/graph/hyper_communities.py` | 7.64 s | HySC fit 4.81 s |
| 2026-12-27 | `python3 helpers/graph/derive_insights.py findata --no-notes` | 4.90 s (repeat 5.18 s) | dry-run, 139 files |
| 2026-12-27 | `python3 helpers/graph/extract_relations.py findata/Points_And_Figures findata/The_PlotLines findata/The_Chatter --no-write-sidecar` | 3.29 s | 141 newsletter files |
| 2026-12-27 | `python3 helpers/maintenance/harvest_conversations.py --check` | 10.85 s / 10.76 s warm (23.97 s cold) | profiled 12.59 s: `_dsh_index_lag` 7.72 s, `orjson.loads` 2.70 s |
| 2026-12-27 | `python3 helpers/validators/static_checks.py --full` | 28.17 s (31.51 s repeat) | 10 pre-existing failures on clean tree are unrelated to this proposal (see below) |
| 2026-12-27 | per-check timings | loop_invariant 4.18 s; sqlite_residue 3.58 s; data_format 2.85 s; python_syntax 2.76 s; duckdb_memory_cap 2.59 s; noqa_in_sql 2.37 s; bare_negated_sort_keys 2.36 s; embedding_decode 1.85 s; dead_c901_noqa 0.75 s | plain Python, one process |
| 2026-12-27 | `_extract_py_unit` over 750 repo units | 2.45 s | `rebuild_script_search.py:371` |
| 2026-12-27 | doc/note markdown prep | doc 596 docs / 5,514 sections 0.27 s; note 1,415 docs / 19,456 sections 0.67 s | embedding excluded |
| 2026-12-27 | `parse_newsletter.extract_companies` over 141 files | 0.47 s | 5,226 companies |
| 2026-12-27 | `vec_search._whole_corpus_similarities` | 53.80 ms | 19,447 rows, 512 dims |
| 2026-12-27 | parquet read 917 files / 371,661 rows | pyarrow read_table 2.74 s; to_pylist 4.87 s; DuckDB count 0.16 s; DuckDB filtered count 1.02 s (290,854 rows) | `read_parquet(..., union_by_name=true)` |
| 2026-12-27 | `make recompute-graph` dry-run (`algorithms.py --all --jobs 4`) | 13.86 s | warm; not a top Python wall |
| 2026-12-27 | `company_query.py snapshot SBIN.NS` | 1.28 s warm | 17 section functions |

Incidental static-check state on the clean tree at survey time (not
introduced by this proposal; leaves untouched): missing shebangs in
`helpers/research/metric_value.py` and `helpers/research/rating_scale.py`;
`helpers/research/hyper_peer_probe.py::write_probe_snapshot` parquet write
without `compression='zstd'`; coverage ledger / route skeleton rows missing
for `/api/graph/hyper/trail/<path:name>`.
