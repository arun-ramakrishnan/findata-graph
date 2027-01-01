# Live proposals

Home for proposals awaiting execution (first occupant: the doc-search
proposal, archived 2026-08-23). House rule (2026-08-21): file a proposal
here BEFORE implementing multi-slice work. Acceptance criteria for any
change that alters query-visible semantics (rosters, crosswalks,
hierarchies, extractor rules) MUST carry an eval-gate bullet —
`helpers/misc/ontology_eval_gate.py` over the frozen question set
between dry-run and canonical apply (ontology_governance S2). On Status
EXECUTED, move it to
`../archive/<topic>/` and add the `../completed.md` entry in the same
change — and update any `embed_eval_questions.json` labels referencing
the old path (see `doc/procedures/search.md` §Corpus lifecycle;
reference-rot sweeps: `doc/procedures/doc-hygiene.md`).

Full archival checklist (extended 2026-08-26 after finding a duplicate
entry number and stale DONE pointers):

1. `git mv` to `../archive/<topic>/`; repoint any `**Follows**:` /
   cross-references at the old `proposals/` path.
2. `../completed.md`: entry exists and number is UNIQUE (audit
   `rg '^## \d+\.'` for duplicates — parallel sessions can mint the same
   number; suffix the un-referenced one, e.g. `105b`, never renumber).
3. `../pending.md`: grep the topic; close/annotate deferred items the
   work completes.
4. `../archive/README.md`: add the topic-index line with the completed.md
   number; reset the live-proposal pointer below to `*(none)*`.
5. `make search-fresh APPLY=1`, then plain `make search-fresh` (rc=0)
   to converge the doc index.
6. Flip the frontmatter block in the same change: `status: executed`
   + the executed date + the completed.md number — the Proposal
   lifecycle static check fails an archived proposal still saying
   `proposed` (corpus_uniformity S3).
7. Reference-rot sweep: grep by proposal NAME, not by tracked path —
   proposals are filed untracked, so path-based sweeps never see code
   references (range review 4fd3a20f, H2; the 2026-10-11 sweep
   repointed 16 dead sites).

## Current live proposals

- [`paper_graph_nodes_prov_briefs_trial_2027_01_01.md`](paper_graph_nodes_prov_briefs_trial_2027_01_01.md)
  — bounded trial: paper + research_topic graph nodes, `studies` edges,
  literature identifier kinds, PROV-O agent/source_ref chain, and generated
  OKF brief notes under `findata/References/Papers/`; measured S0 spike
  found 0 true company overlap across 22 papers, so the topic layer (not
  company linking) is the trial's core; keep/rollback verdict after use

## Archived proposals

- *(archived 2027-01-01)* — `materialized_note_embedding_matrix_2027_01_01`
  (database/, filed + executed 2027-01-01, completed.md #633 — section-matrix
  lane for `similar_notes` / `notes_like_entity` / `edition_companies`,
  `note_ranges` meta, SQL fallback gate, default flipped to matrix)
- *(archived 2026-12-31)* — `literature_grounding_and_run_memory_2026_12_31`
  (tooling/, filed + executed 2026-12-31, completed.md #632 — paper archive +
  `paper_query.py` + `papers` master-query leg; convo paper refs +
  `run_query.py` + `runs` leg; both wired into `make search-fresh`; local
  trial runs only, no remote compute)
- *(archived 2026-12-28)* — `python_core_remaining_sql_and_python_fixes_2026_12_28`
  (rust/, filed + executed 2026-12-28, completed.md #629 — set-based DuckDB
  SQL for semantic_peer kNN/inserts, positional DuckDB rows, bili_sessions
  log-union parse, subset dense `eigh`)
- *(archived 2026-12-28)* — `multithreaded_rust_zstd_backups_2026_12_28`
  (rust/, filed + executed 2026-12-28, completed.md #628 — Rust abi3
  `zstd_mt` multithreaded backup compression behind `ZSTD_MT_RUST=auto|off`,
  plus a measured NO-GO register for Mojo/Python/gate-runner ports)
- *(archived 2026-12-28)* — `rust_unlocks_gates_and_batch_2026_12_27`
  (rust/, filed 2026-12-27, executed 2026-12-28, completed.md #627 —
  S0 quiet-box measurements (db_maint 267.22 s backup-I/O-bound,
  unserved 10/10 maint 384.79 s, clean perf 38/38 221.56 s); S1
  `py_scan.per_row_write_candidates` write-census port, `--json`
  byte-identical vs Python oracle, 0.15 s vs 4.3 s solo; S2 secondary
  batch ports NO-GO by measurement; S3 gate/perf runner Rust port
  pre-registered NO-GO)

- *(archived 2026-12-27)* — `python_rust_duckdb_expansion_2026_12_27`
  (rust/, filed + executed 2026-12-27, completed.md #626 — S1–S5: Rust
  `core_periphery_mle` 346 → 7.38 s fit, incidence-form `stationary_pi`
  37.82 → 1.895 s, `hyper_s_walk_centralities` 90.71 → 6.21 s CLI, new
  `Rust/py_scan` scanner (`static_checks --full` 29.90 → 5.94 s,
  `_extract_py_unit` 2.43 → 0.41 s), DuckDB convo parquet read pushdown
  8.02 → 6.45 s; S6 unexecuted)

- *(archived 2026-12-27, deferred)* — `quote_dated_followup_2026_12_26`
  (data/, filed 2026-12-26, Q1/Q2 executed 2026-12-27, completed.md #625 —
  Q1 dedup 13w N=843 median +0.0066, entity CI `[-0.0034, +0.0158]`,
  p 0.1416 FAIL; Q2 pre-event placebos both positive/significant
  (`-4w` +0.0087 CI `[+0.0018, +0.0166]`; `-13w` +0.0154 CI
  `[+0.0026, +0.0250]`) FAIL → NO-GO; Q3 out-of-sample confirmation
  deferred/not started; Q4 deterministic scaffold executed: write-once
  manifest hash `c8d9d968…2744b6c4` + baseline hash, no-outcome
  `confirm --require-matured 30` guard exits 3 at cohort 0; 11 tests)

- *(archived 2026-12-26)* — `company_analysis_algos_2026_12_26` (data/,
  filed 2026-12-26, executed 2026-12-26, completed.md #624 — seven
  company-analysis slices: tier/IDF weighted supplier HHI, RPT
  amount-weighted concentration, credit-rating ordinal transitions,
  metric parser + sector-relative z-scores, report-only quote-dated
  event study (13w sector-abnormal +0.0046, pre-registered signal
  present), report-only hyper-peer reranking probe (HOLD, 0 scoreable
  post-cutoff acquired deals), shareholding drift/category HHI; 115
  targeted tests; follow-on archived as
  `archive/data/quote_dated_followup_2026_12_26.md`, completed.md #625)

- *(archived 2026-12-24)* — `graph_lane_unlocks_residual_2026_12_19` (graph/,
  filed 2026-12-19, executed 2026-12-19 for S1–S3 and 2026-12-24 for S4,
  completed.md #623 — four slices: `make graph-mst-resilience` wiring of the
  MST backbone resilience census (live 24,376 nodes / 155 components /
  24,221 forest edges / 12,214 bridges = 50.4% of forest), group/index
  records closed in `doc/design/ontology.md` + `../pending.md`, zero-caller Rust
  trial bins deleted (`Rust/embed_cache/src/bin/{sha_s2,trial}.rs`,
  `Rust/cosine_knn/src/bin/trial.rs`), `db_engine_2k` perf leg measured and
  dropped as redundant (`db_engine_10k` kept, budget 12.0 s))

- *(archived 2026-12-15)* — `index_and_read_path_reclaim_2026_12_15` (graph/,
  filed 2026-12-15, executed 2026-12-15, completed.md #620 — eight slices:
  HNSW record/server-side witness/real-index test (S1 — the "missing index"
  was a client shadow-catalog artifact), PPR generation-keyed request memo
  785–901 ms → ≈31 ms repeat (S2), row-wrap sites already positional, closed
  with no conversion (S3), search-mirror open drops the unused `vss` load
  55.3 ms per connection (S4), `/api/graph/hyper/path` warm 76 ms (S5),
  bookkeeping (S6), research-lease pool investigated and NOT taken — 0.00
  warm opens/request (S7, deferred), persistence-pragma stamping in the
  build record (S8); plus the duckdb-only residue executed the same day:
  vestige `memory/research.db` deleted, maintenance `DEFAULT_DB` literals →
  `.duckdb`, `research.duckdb` served over the quack wire (9495) with the
  incremental-start port-collision bug fixed; artifacts in
  bench_data/graph_hnsw_regression/)

- *(archived 2026-12-12)* — `sql_read_path_followups_2026_12_12` (database/,
  filed 2026-12-12, executed 2026-12-12, completed.md #619 — twelve slices
  over the read paths left by #618: `/api/search` array-form id fetch
  (1,717 → 445 ms — S1), positions digest-only warm path (555 → 166 ms —
  S2), orjson cloud body (145 → 19 ms — S3), one research connection per
  request (S4), memoized suggestions / stats headers (579 → 2.2 ms,
  171 → 59 ms — S5/S6), integrity-leg raw tuples + grouped count
  (check_integrity 10.0 → 4.4 s — S7), `helpers/misc/sql_ledger.py` (S8),
  integrity-report auto-rotation 73.6 → 19.7 MB (S9), budgets
  `integrity_check` 12.0 → 9.0 s and `route_graph_stats` 7.5 → 6.5 s from
  loaded-box samples, the ~3 s figure deferred (S10), derive_insights
  frontmatter parse memo (S11) and bookkeeping (S12); artifacts in
  bench_data/sql_read_path_2026_12/)
- *(archived 2026-12-12)* — `sql_rust_duckdb_items_2026_12_11` (database/,
  filed 2026-12-12, executed 2026-12-12, completed.md #618 — ten measured
  read-path items: watcher IN-list 67x, integrity prune-audit N+1 set-based,
  snapshot counts one UNION ALL, stats scalars from an edge-centric kernel +
  the stamp (cold stats 9.0 s -> 0.19-0.37 s), positions SQL digest,
  row-shim bulk routes, kept C-series connection, IN-list law re-measured,
  static_checks single walk, graph_edges source index; each adopted only
  after measurement, parity exact)

- *(archived 2026-12-11)* — `scale_ladder_2026_12_11` (graph/,
  filed 2026-12-11, executed 2026-12-11, completed.md #617 — the
  proactive k1..k16 wall census (k4 = T1): rebuild two-lane walls
  (noop linear 1.2→4.4 s; +1-entity full-closure 10→42 s), 16-leg
  battery exponents + first-fail-k (superlinear class:
  matching/louvain/link-pred/mst; PPR batch lane REFUSED at 4× T1),
  BFS/layout/lookup/watcher probe waves. Landed: S1 ladder watch
  column in the perf-report footer; S2 stable `v_node` ids
  (`v_id_registry`, +1-entity applies 10→4.4 s (k1) / 14→6.5 s (T1) /
  42→8.5 s vertices-only (16×), RSS −68 % at 16×); S3 closed by S2's
  construction; S4 PPR lane budget 5.0→16.0 s from per-call
  measurements (exponent ≈1.32); S5 engine-aware layout ceilings
  (50k numpy / 150k rust, watcher anchor unchanged); S6 no-CSR-
  promotion posture (exhaustion budget live-scale, guard = component
  census); S7 heavy-leg postures (matching trigger-gated, rest
  no-work). Probe artifacts: bench_data/scale_ladder_2026_12/)

- *(archived 2026-12-11)* — `supplier_concentration_metric` (data/,
  filed 2026-12-11, executed 2026-12-11, completed.md #616 —
  company_query's 17th section: supply_chain over the chatter-derived
  supplier_to edges, as-buyer breadth + weight-vector HHI + top lists,
  as-supplier reach; digest/bulk cards verified unchanged; S2 persisted
  table and S3 analysis consumption deferred behind named triggers)

- *(archived 2026-12-11)* — `new_areas_sweep_2026_12_10` (testing/,
  filed 2026-12-10, executed 2026-12-11, completed.md #615 — the
  new-areas sweep mined from the repo on 12-10, executed in full the
  next day: front-door model-hash memo (S1, fan-out 4.7-6.2 → 2.66 s),
  gates-leg tail-read (S2, 1.18 s), loopback no-proxy guards (S3,
  misroute 3/10 → 0/30), master_query perf leg + tree-peak RSS column
  (S4), the preregistered cgroup-shield trial + contended WARN band
  ≤ 1.5× (S5; S10 supervision declined, setsid stays), the xdist
  rebuild fix (S6, newsletter file 99.6 → 8.4 s, in-gate 168.2 →
  11.4 s), the hyper growth record + per-family watcher baselines
  (S8 + operator-go extension, live watcher quiet, Nifty-1000 WARN
  gone), the three dated-RPT cross-sections (S11, vault note), typed
  coalition roles (S12, eval-gate ACCEPT, frozen set v25), and the
  convo_query memory census + streaming fix (S15, warm peak −22 %).
  Deferred with named triggers: S7 impact map, S9 layout rung, S13
  path explanation, S14 ratings dedup. Deferred slices carry their
  triggers in the archived copy's §1/§3.)

- *(archived 2026-12-09)* — `engineering_hunt_2026_12_09`
  (testing/, filed + executed 2026-12-09, completed.md #614 — candidate
  menu from the 2026-12-09 engineering hunt: the cosine gate's cold-core
  false red (S1), graph_rebuild re-profile (S2), budget recalibration (S3),
  the enrich_yfinance leg that never completes a fetch (S4), the metric-label
  pass that did not survive re-derivation (S5), company_query coverage truth
  (S6); graph-algo and Rust leftovers recorded with their reopen conditions
  (S7/S8))
- *(archived 2026-12-06)* —
  `centrality_attribution_and_full_scale_hyper_communities` (#612 — S1–S5:
  four attribution families out of every centrality projection, index
  dropped from the served closeness/harmonic lane, contract `--grow` to
  24,375/metric + WF rescale, `replace_population`, budget bumps; S6/S7
  deferred)
- *(archived 2026-12-06)* — `graph_reality_s9_closeout`
- *(archived 2026-12-06)* — `expanded_edge_followon` (#610)
- *(archived 2026-12-06)* — `scipy_csgraph_scale_lane_status`
  (graph/, filed 2026-12-05, executed 2026-12-06, completed.md #608 — A–E close-out of the SciPy csgraph scale-trial items: T1 MST / T2 matching / T6 A² landed, T3 conditionally partially landed (`s3_assign_primary` covering construction), T5 reverse_cuthill_mckee parked with measured fill-in grounds; T4 structural_rank untouched)

- *(archived 2026-12-05)* — `graph_reality_refresh_valid_from_durability`
  (graph/, filed + executed 2026-12-05, completed.md #607 — live census and
  design-doc refresh, `loop_members` on the live store, SCC loop truth
  applied, RPT edge dating restored and made durable in the loader, typed
  RPT roles S7a/b/c (`rpt_role` stamp + backfill, group scoping, the
  `associate_of`/`promoted_by`/`controlled_by_kmp` edge types, schema v19),
  the full-universe analysis ruling (D21), two-way supplier dating, hyper
  freshness on hyperedge change, the maint exit re-stamp, the scaling-gate
  register; grew out of the 2026-12-05 graph census)

- *(archived 2026-12-05)* — `hyper_cli_gate_adoption`
  (graph/, filed 2026-12-03, executed 2026-12-03 with S6 on 2026-12-05,
  completed.md #606 — shared k≥3 `--min-k` set filter on every hyper lane
  CLI, `hyper-fresh` freshness pin and hyper QA pins as gate steps,
  `company_query` core-periphery + shared-hyperedge sections; S6 edge
  dating delivered by the `hyper_edge_dating` arc; grew out of
  `doc/local/evaluations/polyadic_adoption_assessment.md`)

- *(archived 2026-12-05)* — `company_ticker_exchange_residue`
  (data/, filed + executed 2026-12-05, completed.md #605 — US venue edges
  for plain tickers from the exchange master, `.W/.U/.R` instrument-series
  resolution, NSE SME index-constituent matching with a Luhn ISIN guard,
  note-vs-entity ticker sync pinned by a new integrity check)

- *(archived 2026-12-04)* — `company_ticker_exchange_normalisation`
  (data/, filed + executed 2026-12-04, completed.md #604 — NSE-preferred
  tickers on authored notes with ISIN backfill, `listed_in` coverage for
  the stub universe, empty-ticker and duplicate-ticker hygiene, stubs for
  absent NSE listings, index membership refresh, untickered-note
  verification; grew out of the 2026-12-04 company/ticker/exchange sweep)

- *(archived 2026-12-04)* — `coverage_ledger_helper_fingerprint`
  (security/, filed + executed 2026-12-04, completed.md #603 — ledger rows
  record the module-level helpers their fingerprint covers; a helper edit
  flags its rows with the helper named (warning, error under `--strict`);
  `seed` baselined the 180-row ledger under operator go)

- *(archived 2026-12-04)* — `polyadic_adoption_and_identity`
  (graph/, filed + executed 2026-12-04, completed.md #602, S2 + S5 executed
  2026-12-24 — `min_k` on the three hyper routes through `set_view`
  (byte-for-byte default, dropped count reported), core-periphery +
  shared-hyperedge annotations on peers / neighbors / link-prediction
  payloads, `--source` + `--require-events` on the frozen precision scorer
  and the producer crash that had kept the hyper arm empty; `link_prediction`
  payload capped; S2 frontend incidence panel in the graph inspector, S5 row
  identity / role vocabulary / four Ossie answers in
  `doc/local/engineering/ossie_semantics.md` §11.1)
- *(archived 2026-12-03)* — `hyper_sql_macros`
  (data/, filed + executed 2026-12-03, completed.md #601 — five certified SQL
  macros for the hyper layer: `co_members`, `shared_hyperedges`,
  `hyperedge_profile`, `metric_lookup`, `hyper_neighbors`; term catalog rows +
  teeth, no bank rows; read separately from the gate programme)
- *(archived 2026-12-03)* — `hyper_edge_dating`
  (graph/, filed + executed 2026-12-03, completed.md #599 — valid_from
  backfill for the prediction-grade hyperedge families: edition from the
  printed masthead date, event from `event_date`/`as_of_edition`, jv from the
  incidence member pair, merger/demerger from the corporate record; 192 edges
  / 1853 incidences applied after an ACCEPT eval gate, 198 dated edges live;
  grew out of S6 of `hyper_cli_gate_adoption`)
- *(archived 2026-12-03)* — `quote_edition_dating`
  (database/, filed + executed 2026-12-03, completed.md #600 — schema v18
  `quotes.valid_from/valid_to/date_precision/date_source` from each Chatter
  edition's printed masthead date; 7,556 of 9,228 rows dated, 1,672 left
  honestly undated; backfill tool + `derive_insights` writer; follows
  `hyper_edge_dating`)
- *(archived 2026-12-03)* — `hyper_core_periphery_port`
  (graph/, filed + executed 2026-12-03, completed.md #598 — repo-native
  port of the HGX core-periphery MLE with an O(1) switch delta, ≈20–23×
  over upstream, live-applied as the 22nd `graph_analytics` metric;
  follow-up work continues in `hyper_cli_gate_adoption`)
- *(archived 2026-12-03)* — `pyopencl_optional_gpu_lanes`
  (tooling/, filed + deferred 2026-12-03, completed.md #597 — evaluation-only
  triage of HD 530 reuse: rust abi3 0.044 ms beats pyopencl GPU 0.279/0.343
  and PoCL CPU 0.192/0.232 at 705×512; S5 CPU trial executed NO-GO, S1–S4/S6
  deferred behind revisit triggers, `opencl3` selected as Rust candidate,
  `ocl` rejected, pyopencl fallback-only; decision memo
  `doc/local/evaluations/opencl_assessment.md`)
- *(archived 2026-12-02)* — `range_4b6f5091_review_remediation`
  (database/, filed + executed 2026-12-02, completed.md #595 — three-leg range
  review 4b6f50912..424994921: S1 graph_edges UNIQUE restore + S2–S10 fixes;
  S11 no-go; YAGNI Cluster A retirements + embed_store.db removal executed;
  verdict: outputs/reviews/review_verdict_4b6f5091..42499492.md)
- *(archived 2026-12-02)* — `sql_read_pushdown_token_map`
  (database/, filed + executed 2026-12-02, completed.md #593 — SQL read
  pushdown: pure-regexp SQL arm behind `backend="auto"` for the
  name-token candidate map (wide 29.6k 1.7–1.85x, default warm ≈parity,
  cold cost accepted per operator ruling), accepted unicode folding
  variance pinned by test, RPT disclosure collapse byte-identical and
  wall-neutral; hybrid arm / CASE-in-join-keys / size gate all dead on
  measurement).

- *(archived 2026-12-01)* — `pattern_literal_gates`
  (database/, filed + executed 2026-12-01, completed.md #592 — S1
  mechanically derived literal AND-group gates for the PATTERNS body scan
  (2.39x serial / 2.85x pooled Companies, 1.47x perf leg; post-landing
  parity fixup: optional-REPEAT run fusion blocked tie-up jv_with matches,
  1/33 gates changed), S2 DuckDBRow shared first-occurrence column map
  (1.5–2.2x per-access), S3 `EntityResolver` ASCII/lazy-fuzzy build
  (1.79x exact-tier, roster parity 32,134/32,134), S4 derive_events
  sense-regex gates evaluated NO-GO (0.951x — short-line doctrine)).

- *(archived 2026-12-01)* — `hermeticity_unit_fixture_duckdb_redirect`
  (testing/, filed 2026-11-30 + executed 2026-12-01, completed.md #591 —
  S1 generation-lookup redirect in `seeded_graph_sqlite_db`
  (`_generation_redirect` + bindings sweep), S3 read-only walk in
  `helpers/graph/query.py:148`, S2 burn-in qa 4994/4999/5004 all PASS +
  hermeticity-watch OK x3 (advisory 4998/5003/5008); con-forwarding
  rejected — graph cache has no `db_meta`).
- *(archived 2026-11-30)* — `overlap_duplicates_and_pair_presence`
  (graph/, filed + executed 2026-11-30, completed.md #588 — S1 duplicates
  detector (`hyper_motifs --check`: 0 collision groups post-fold / 19
  subset pairs / 1 placeholder live), S2 edition pair-presence
  (`edition_pair_check.py --entities` / `--pairs-file`), S3 newsletter
  completeness (tier-0 label match 31/32 Reports/ PDFs processed);
  17 hermetic tests, adjacent suites 158 passed).

- *(archived 2026-11-30)* — `scc_cycle_truth_and_batched_walks` (graph/, filed +
  executed 2026-11-30, completed.md #585 — S1 SCC truth in
  `derive_ultimate_parent` (`cycle-member` 1,101 / `cycle-guard` 808 /
  chain-root 6,527 live; `loop_members` column; context_pack loop line),
  S2 `company_query group` circular-ownership roster, S3 frontier-batched
  `_relation_walk` (Wipro d=2: 146 queries 1.113 s → 2 queries 0.033–0.070 s,
  parity exact on 9 walks), S4 path-tracked belongs_to probe (rings 11/12/40
  hops: 0 → 11/12/40), S5 parity batch worker (9.00 → 4.56 s, byte-identical);
  216 tests green).

- *(archived 2026-11-30)* — `graph_traversal_test_lanes` (graph/, filed + executed
  2026-11-30, completed.md #584 — S1 `cyclic_components` SCC acyclicity pin
  (advisory call 11–18 s → 0.10 s; walk↔SCC parity pinned live + synthetic;
  find_cycles unknown-label contract made real), S2 §5 register re-swept
  (nothing fired; cosine 41–100 ms @ 19,390 rows, embed_cache 259,157
  closest-ever). Parked with numbers: batched CTE oracle (12.13 s regression /
  11.22 s wash vs 10.77 s), stats longest_chains index tax (~0.9 s).

- *(archived 2026-11-30)* — `static_checks_hot_legs` (tooling/, filed + executed
  2026-11-30, completed.md #583 — S1 `_pruned_py_files` + `_may_c901` byte
  prefilter (target leg 1.625 → 0.645–0.717 s), S2 `_c901_scan` single
  tokenize pass (check first pass 2.708 → 0.75–0.94 s), S3 residue prefilter
  made sound (h1–h6; HEAD missed 143/412 fuzz truth-positive → 0 misses;
  decoder parity 0 mismatches; prefilter earns ~0.6 s), S4 budget 14.0 → 7.0 s
  (leg 3.48–3.69 s); 168 tests green.

- *(archived 2026-11-29)* — `nl_to_sql_certified_attributes` (tooling/, filed +
  executed 2026-11-29, completed.md #582 — S1 persisted coverage artifact
  (`--out/--out-json`, make `answerability-coverage` → `outputs/answerability_coverage.md` + `.json`),
  S2 certified SQL attribute registry (`helpers/core/sql_attributes.py`, 10 read-only
  DuckDB macros installed TEMP on the read-only snapshot connection; new `attribute`
  bank shape through probe/parity/router), S3 draft gate (`draft: true` +
  operator attestation; entry attested same day → bank 50 entries, 0 drafts),
  S4 semantic term catalog (`helpers/core/nl_term_catalog.py`, 35 terms,
  `doc/reference/nl_term_catalog.md`, operator rulings R1–R4 recorded);
  side fix: `helpers/graph/metapath.py` optional `con=` reuse so
  `make derive-relational-insights APPLY=1` runs under DuckDB's single-config
  connection rule — 4 stale cohorts refreshed, snapshots re-exported, pin re-pinned).

- *(archived 2026-11-29)* — `wall_time_reclaim_fa2_n1_pytest` (tooling/, filed +
  executed 2026-11-29, completed.md #581 — wall-time reclaim: fused AVX2 FA2
  layout kernel `fa2_repulsion_force` (83.9 s → 7.7 s = 10.9×, geometry-parity
  contract, `LAYOUT_RUST=auto|on|off`, engine `fa2-anchored-rust`),
  `collect_hyperedges` N+1 → 2 grouped scans (1.98 → 0.50 s), `promote_relation_sidecars`
  single `existing=` load (6–7 full scans → 1), qa fixture-leak fixes
  (`test_hyper_incidence` tmp_path pin, `test_git_search_index` fixture-repo check),
  advisory `live-invariants` `exclusive=True` (176.28 s quiet-box), S6 measure-first
  parked, S7 parked).

- *(archived 2026-11-29)* — `gate_query_single_facts_table` (tooling/, filed +
  executed 2026-11-29, completed.md #580 — gate_query: one per-test store
  (`test_facts`), `tests --run` over the full facts with a shown/total header,
  `--group-by file|class|worker` aggregates; per-run junit copies no longer
  retained, index refreshed at the end of each gate run).

- *(archived 2026-11-28)* — `sql_write_txn_autocommit` (database/, filed +
  executed 2026-11-28, completed.md #577 — write-path transaction
  discipline: `write_txn` for raw DuckDB bulk writers,
  `_DuckDBConn.executemany` one-batch atomicity, the recurring >=1k-statement
  per-row autocommit wraps, two triage-found bug fixes, clean 38-leg battery
  record + budget bumps).

- *(archived 2026-11-28)* — `company_composite_query` (pipeline/, filed
  2026-11-27, executed 2026-11-28, completed.md #579 — read-only composite
  company analytics helper `helpers/research/company_query.py`: one query
  string (ticker/ISIN/FIGI/CIN/taxonomy/family label/relation phrase/plain
  name) with `snapshot`/`group`/`bulk`/`digest` verbs across DuckDB
  snapshots + live sources; opt-in typed-key `master_query --legs company`
  digest leg, `bulk --summary`, live-first wire resolution; 104 tests).

- *(archived 2026-11-28)* — `write_path_setbased_completion` (graph/, filed +
  executed 2026-11-28, completed.md #578 — write-path set-based completion:
  census tool + five write_txn-wrapped lane conversions to single-statement
  UNNEST, engine-aware census tagging, non-goal lane conversions, S6
  high-row-count site conversions; final census 184 sites/52 files with 0
  duckdb-branch per-row loops).

- `exchange/ticker data` update executed 2026-11-27 as completed.md
  #576 (see the pipeline archive); the static-checks single-pass/cache sweep
  executed 2026-11-26 as completed.md #575 (see the tooling archive); the
  onager synthetic-edge Arrow materialization executed 2026-11-26 as
  completed.md #574 (see the graph archive). See the retired markers below.

- *(archived 2026-11-27)* — `exchange_ticker_data_update` (pipeline/, filed +
  executed 2026-11-27, completed.md #576 — exchange/ticker data update; JPX
  `data_e.xlsx` lane landed; Yahoo-residue, ticker-hygiene, identifier
  folding, source pinning, terminal classes).

- *(archived 2026-11-26)* — the static-checks single-pass/cache sweep executed
  as completed.md #575 (see the tooling archive); the onager synthetic-edge
  Arrow materialization executed 2026-11-26 as completed.md #574 (see the
  graph archive). See the retired markers below.

- *(archived 2026-11-25)* — `rust_simd_cosine_hop_histogram` (graph/,
  filed + executed 2026-11-25, completed.md #572 — S1 fused SIMD per-row
  kernel inside `cosine_knn` (AVX2+FMA runtime-selected; prod 717×512
  0.83 → 0.44 ms = 1.87× vs scalar, scale shapes 4.9×, ratios now
  0.84–0.96 of BLAS, gate floor re-pinned 0.14 → 0.70), S2 pure-Rust
  hop-histogram lane for the all-universe stamp pass (3.32 s vs 32.91 s
  scipy, 9.91×, closeness + structure exact), S4 kernel-routed contract
  closeness + harmonic (0.56 s vs 7.54 s, 13.4×), S5 PPR
  edge-attribution Python pass (one-fetch projection family, 6.09 s →
  2.3 s, report EXACT); S3 `similar_notes` port stayed parked on the
  #450 evidence.

- *(archived 2026-11-25)* — `sql_duckdb_perf_audit` (database/, filed +
  executed 2026-11-25, completed.md #570 — evidence-first DuckDB/SQL/Quack
  audit of large-dataset and graph hot paths; all five P1-P5 unlock gates
  closed on measured no-win (k_shards=1 kept; per-type CTAS single cheap scans;
  onager fetchall ~40 ms, Arrow no clear win; executemany sites cold maintenance
  lanes; thread A/B 3.57/3.67/3.61 s no win); 6 locked no-churn rules held;
  NO code/runtime changes — gate stays shut on measured no-win).
- *(archived 2026-11-23)* — `misc_fix_gate_arc_maintenance` (tooling/,
  filed + executed 2026-11-23, completed.md #566 — the post-#565
  maintenance sweep in stgit patch `misc_fix`: gate-query index heal
  (constraint wipe, NULL run_id era), hyper_derive 18.34 → 4.58 s batched
  engine-neutral SQL (budget 12.0), the DuckDB 2 GB + TMPDIR cap as a law
  across all 115 connect sites with a validator + conftest guard, the
  stamp-centrality hop-histogram worker (70 → 46 s jobs=4), the script-index
  statement-list walk (pending.md :58 CLOSED), and the master_query notes
  mapping fix).

- *(archived 2026-11-21)* — `duckdb_build_route` (database/, filed +
  executed 2026-11-21, completed.md #552 — SQLite retirement BUILD route:
  P1 cascade rewrites under the zero-FK canonical store, P2 verified
  native DuckDB FTS, P3 integrity orphan checks, P4 frozen-store deletion
  + backup-coverage audit, P5 corpus/md_lint cache moves).
- *(archived 2026-11-21)* — `parquet_snapshot_duckdb_reader` (database/,
  filed + executed 2026-11-21, completed.md #553 — S1 selector-aware house
  connect + dual-engine writer helpers; S2–S5 parquet snapshot axis
  engine-aware export/verify/defaults with pinned restore contract).
- *(archived 2026-11-20)* — `hgx_unlock_lanes_and_emeans` (graph/, filed +
  executed 2026-11-20, completed.md #549 — HGX unlock: `hypergraphx[ml]`
  (sklearn 1.9.1) + faiss-cpu 1.16.0 installed; HySC / core-periphery /
  HypergraphMT community lanes; multi-order spectral consumer
  `hyper_spectral_cluster.py` (#8) with e-means default; reducibility
  representative layers adopted as the `--orders reducible` default (#6);
  hyperlink_communities parked upstream (pickle None.hlcd), motifs census
  NO-GO, s-walk repo-native).
- *(archived 2026-11-20)* — `findata_misc_json_git_inclusion` (tooling/, filed
  + executed 2026-11-20, completed.md #547 — writes down the inclusion
  criterion for `findata/Misc/*.json` operator surfaces (track iff runtime
  input the code reads OR a human-curation carrier; regenerable triage
  scratch stays ignored) and whitelists the seven audited files: cascade
  manifest (runtime input), index/subsector worklists (producer-declared),
  retro_resolution_worklist (one-shot curation, never regenerate), and the
  country (235 → 19,141) / nic (journal source gone) / counterparty
  worklists regenerated same-day; no eval-gate bullet — data files only).
- *(archived 2026-11-21)* — `harvest_promotions_and_census_writeup` (graph/,
  filed 2026-11-20 + executed 2026-11-20/21, completed.md #550 — records
  the 2026-11-20 estate hunt: the U5 SQL-native 3-node motif census
  **REJECTED** (1,258,775 distinct triples at k≤40; cross-edge mult≥2 only
  17.0% — edition temporal-panel duplication (77.1% within-family) plus
  partition-family definitional zeros; #451 NO-GO cause corrected, refined
  reopen trigger = motif/overlap QA on a (period, filer)-deduplicated
  panel); slices landed: S5 frontend/desktop test gate (real `test`
  script + `desktop-contract` target), S2a spectral ARI≈0 pin + `--max-ari`
  guard + `hyper-spectral-check` (+ the undeclared-scikit-learn prune
  side-find re-declared in the `lens` extra), S2b wrapper-trio Standing
  dispositions, S2c hyper-predict bank target + tests + prereg realized
  (0 scoreable events — all deals predate snapshot generations), S2d
  `allow_giant` removed + U6 confirmatory (anchors reproduce, EM-collapse
  doesn't — null-level, stays gated), S4 all 32 stem-unmentioned modules
  dispositioned; S3 read-only MCP server DEFERRED).
- *(archived 2026-11-21)* — `duckdb_research_swap_execution` (database/,
  filed 2026-11-19 + executed 2026-11-19/21, completed.md #551 — canonical
  research store cut over to `memory/research.duckdb` (quack-served
  :9495, selector `FINDATA_RESEARCH_ENGINE=duckdb`); sqlite frozen as the
  rollback anchor (pre-cutover db-backup, SHA256 f547a037…, restore
  rehearsed); eval gate ACCEPT 239/239 at cutover; gates qa 15/15,
  perf 34/35, advisory reds chronic-only; follow-up: parquet snapshot
  leg DuckDB reader stays OPEN in pending.md).
- *(archived 2026-11-20)* — `gate_artifact_sidecar_zstd` (tooling/, filed +
  executed 2026-11-19, completed.md #548 — zstd-compress gate artifacts at
  retain time: pytest metadata sidecars (111.7 MB = 63% of `outputs/.artifacts`,
  load-bearing for `--rebuild-tests` since retained junit carries no pytest
  properties), junit (34.2 → 5.2 MB) and step logs (31.0 → 5.3 MB) —
  `.artifacts` 176.9 → 26.8 MB; parity 369/369 runs multiset-identical after
  rebuilding 275,335 test_facts rows from compressed artifacts; caught the
  `removesuffix(".junit.xml")`-vs-`.zst` enrichment bug en route).
- *(archived 2026-11-19)* — `embed_preload_sidecar_lock_bfs` (tooling/, filed
  + executed 2026-11-19, completed.md #546 — sidecar readers queue on a held
  DuckDB lock (embed-gc crash + 7 raw openers incl. the two convo migration
  probes that misread a held lock as "table absent" → ~45-min pointless
  re-embeds), `CachedEmbed.preload()` dict preload closes #528 deferred
  candidate 2 (one 44.2 ms scan replaces 4,807 × 0.91 ms point lookups per
  doc apply), and `bench_shortest_path._unreachable_dst`'s recursive CTE
  (10.65 s of a 12.0 s leg wall — planner pathology) replaced by a Python
  BFS over one `e_all_und` scan: leg 11.9 s → 1.21 s at unchanged worst-case
  semantics; plus doctrine corrections (psi = contention attribution, not a
  baseline; Mojo perf work continues — only the replace-Python goal retired)).
- *(archived 2026-11-19)* — `live_search_perf_slices` (tooling/, filed
  2026-11-18, executed 2026-11-19, completed.md #545 — four measured latency
  slices: S1 note_search cosine 504.3 → 50.28 ms k=None / 21.4 ms k=10 at
  bit-identical parity (sort stayed client-side — SQL ORDER BY is not stable
  and the tie order feeds RRF ranks), S1.5 company_embeddings 38.33 →
  0.07–0.15 ms/call (parity 7.8e-16), S2 bench harness reads live BLOBs at
  derived dims (published shape 384 → 512), S3 fuzzy_duplicate_names 3,814 →
  269 ms with the same 8,764 pairs (whole check 7,771 → 3,406 ms), S3b Mojo
  names 5,488 → 1,521 ms at 92/92 parity, S4 cosine gate rebuilt on a
  two-sided feasibility rule (Rayon pinned 1, floor 0.14×, median-of-rounds,
  top-1 by score; 3/3 healthy PASS, red at 2×); plus the derive_insights
  perf snafu resolved — the scan ProcessPool's fork/IPC overhead dominated
  (30.8 s pooled vs 7.9 s serial), serial is now the default, leg 8.77 s.)
- *(archived 2026-11-18)* — `search_check_corpus_walk_s3` +
  `fts_query_token_parity` + `fts_stem_ladder_and_topk_coverage`
  (tooling/, filed + executed 2026-11-18, completed.md #542 / #543 / #544
  — the DuckDB search-index sweep: `--check` verdicts made hash-only
  (script AST walk 3.18 s → 0.33 s, git whole-history numstat
  short-circuited 6,890 ms → 77 ms median via a sha-set + extraction-
  policy stamp), `fts_query_tokens_duckdb` aligned with the DuckDB
  analyzer (punctuated queries leave the 12–160 ms macro scan for the
  top-k path; `R&D` documented as unfixable), `_stem_guesses` rebuilt as
  a depth-3 superset generator at stemmer parity (corpus misses
  112/400 → 7/400, residuals = analyzer stopwords), and the memory/git
  legs routed through `fts_topk`.)
- *(archived 2026-11-18)* — `rust_betweenness_kernel` + `rust_closeness_kernel`
  (graph/, filed + executed 2026-11-18, completed.md #538 / #539 — the two
  L1 fold lanes' BFS-shaped work moved into `graph_kernels` as opt-in
  kernels: `brandes_fold_sources` returns the U/TU/KK accumulators for a
  batched source set (51.8 s → 3.9 s at jobs=1, **13.3×**, parity
  4.6e-13), `core_bfs_sources_batch` returns a `sources × n` distance
  matrix (7.44 s → 3.07 s, **2.42×**, scores bit-identical). Fold
  decomposition and score assembly stay in Python; lanes are DEFAULT-ON
  with an opt-out (`L1B_RUST=0` / `L1C_RUST=0`) and loud failure when
  forced.)
- *(archived 2026-11-18)* — `duckdb_long_holder_backoff` +
  `signal_sweep_forward_return_cache` (tooling/, filed + executed
  2026-11-18, completed.md #540 / #541 — the 60 s reader ladder
  `_EXTENDED_RETRY_DELAYS_S = (2.0, 10.0, 48.0)` beside the untouched
  1.55 s default, wired into the four reader CLIs #319 missed plus
  memory_search writer LOCK_EX coordination; and
  `signal_sweep::sweep` 55.077 s → 17.10 s via `(ticker, t, h_bars)`
  memoization at 0 parity diffs, closing R14 with a hermetic `smoke`
  subcommand.)
- *(archived 2026-11-16)* — `note_search_carve_out` (database/, filed
  2026-11-15, executed 2026-11-16, completed.md #530 — the last FTS5 index
  left `research.db` for a DuckDB native-FTS sidecar: S0 embed-cache fold,
  S1 sidecar build (`memory/note_search.duckdb`, composed `searchtext`,
  hash-only `--check`), S2 query-surface flip (`match_bm25` branch,
  sidecar model/dims stamps, `/api/search` hybrid, engine-aware TUI legs),
  S3 graph-projection reads, S4 ops wiring (snapshot export/verify, db_maint,
  gc, seed, store_sweep), S5 legacy FTS5 rollback kept green + 15 new tests).
- *(archived 2026-11-16)* — `duckdb_fts_sql_topk_regression` (database/,
  filed 2026-11-16, executed 2026-11-16, completed.md #531 — lexical queries
  were doing macro-predicate full scans; S1 proved 100% top-5 overlap
  (23/23) at 6.2× before engineering, S2 `fts_topk` in
  `helpers/core/duckdb_shared.py`, S3 doc/convo/note rollout (found and fixed
  a `convo_query` `by_id`-keyed-on-`harness` bug), S4 dropped explicit
  `LOAD fts` after measuring auto-load, S4b donor-embed read-through (cold
  script rebuild 20m7s → 88s), S6 vectorized doc cosine leg 326ms → 34.4ms).
- *(archived 2026-11-16)* — `duckdb_watchlist_hardening` (database/, filed
  2026-11-16, executed 2026-11-16, completed.md #532 — recorded the DuckDB
  watchlist (doc sidecar not snapshotted, internal `fts_main_*` layout
  dependence with `duckdb` unpinned, measured tokenization drift, three API
  footguns) and closed three slices: S1 `perf_smoke.py` advisory leg, S2
  post-restore FTS-shadow probe (fixes the uncaught
  `CatalogException: Scalar Function with name match_bm25 does not exist!`),
  S3 `idx_doc_vectors_emb` HNSW on `doc_vectors`).
- *(archived 2026-11-17)* — `derived_name_columns_guard` (database/,
  filed 2026-11-17, executed 2026-11-17, completed.md #529 —
  FK-shaped integrity for the 6 derived tables / 10 columns that carry
  entity names with no FK: the 2026-11-16 fold hand-rewrote
  `hidden_connections` in place, leaving 41,319 pairs where a true
  re-derivation gives 41,328, and only a pinned bank question noticed.
  S1 machine-enumerated registry + two-way test guard (which immediately
  caught 5 columns missing from `_REFOLD_COLUMNS`), S2
  `derived_cohort_meta` freshness marker, S3 fold stamps `repointed`
  instead of claiming derivation, S4 ERROR-level dangling-name check).
- *(archived 2026-11-16)* — `duckdb_rebuild_incremental_carry` (database/,
  filed 2026-11-16, executed 2026-11-16, completed.md #528 —
  restore the silently-dropped `--incremental` contract to the DuckDB
  rebuild legs: doc-leg per-file carry (mtime fast path + hash fallback)
  with stable section ids + one Arrow batch insert replacing 69.5 s of
  per-row executemany (warm rebuild 81.7 s → 16.98 s / no-op carry
  4.68 s); git-leg duckdb apply scoping (delta 13.9 s vs 40 s full);
  FTS-shadow delta refresh on the script/memory/note incremental paths
  (shadow is one-shot, not DML-updated — lexical search was missing
  deltas); content-keyed memory diff; one-off compaction of
  doc_search.duckdb 89.7 → 70.3 MB).
- *(archived 2026-11-14)* — `graph_kernels_ppr_lane` (graph/, filed
  2026-11-14, executed 2026-11-14, completed.md #523 — first-party
  power-iteration PPR kernel wired kernel-first into
  `personalized_pagerank_scores` with the scipy spsolve solve as
  fallback: 10.3×/seed on the live projection, parity 1.69e-13,
  spsolve fill-in-blowup finding on unstructured graphs; batch (16.7
  ms/seed), set-teleport (50 ms), α-curve and pair-asymmetry (90.7×)
  surfaces; cross-sector signal verdict §6).
- *(archived 2026-11-13)* — `group_dyad_wave2` (graph/, filed 2026-11-13,
  executed 2026-11-13, completed.md #521 — S1 `psu_dyad_pass.py` 26 labels /
  419 members; S2 `jv_dyad_census.py` 208 JV-shaped entities, 1,507 live
  `jv_with` edges (graph_edges, not hyper_edges); S3 `mnc_arm_probe.py`
  — ZFCV already-homed in `vigil:rpt:ZFCVINDIA` (56 members), ASTRAZENEC/
  NOVARTIS/ABBOTINDIA documented absence; S4 NIFTY 500 ≡ Multicap 499/1.0
  verified; 14/14 tests, catalog-only default).

- *(archived 2026-11-12)* — `semantic_cluster_label_metric`
  (graph/, filed 2026-11-12, executed 2026-11-12, completed.md #513 —
  `graph/semantic_cluster_label_metric.md`). Add a semantic_cluster
  label metric — e-means (faiss contrib) over the 1,209×512
  company_embeddings as a taxonomy-drift instrument (live sector ARI
  0.2401, re-anchored 0.21–0.24; NMI ceiling 0.537; optional faiss-cpu
  dep, pinned seed/k/nepochs). Evidence in
  `doc/local/engineering/emeans_algorithm.md` (machine-local), §4–§5.

- *(archived 2026-11-12)* — `name_token_family_seed_lane`
  (graph/, filed 2026-11-12, executed 2026-11-12, completed.md #510 —
  `graph/name_token_family_seed_lane.md`). Extend the
  name-token/family-seed group lane: a read-only candidate generator over
  entity names (76× lift, works on unlisted parents) feeding the curated
  `family_seeds.json` sink; vector-space detection measured and rejected
  (4.8×, blind on 99.4% of subsidiary_of edges). Evidence in
  `doc/local/engineering/emeans_algorithm.md` (machine-local), §9.

- *(archived 2026-11-12)* — `group_discovery_scale_lane`
  (graph/, filed 2026-11-12, executed 2026-11-12, completed.md #514 —
  `../archive/graph/group_discovery_scale_lane.md`). Component inventory +
  curated family seeds at corpus scale: 657 weak components over 13,233
  company-company same_group dyads; v6 first-wave (16 clean single-filer
  families) + v7 blob-core families (9 new + 2 extensions; 39 families /
  2,439 members / 0 dropped); gate ACCEPT 207/0 then 217/0; growth
  monitor + hyperedge co-occurrence lens. Evidence in
  `bench_data/group_discovery_inventory/` and `bench_data/hyperedge_cooccurrence/`.

- *(archived 2026-11-12)* — `group_membership_compaction`
  (graph/, filed + executed 2026-11-12, completed.md #512 —
  `../archive/graph/group_membership_compaction.md`). Compact vigil group-hyperedge
  membership (964 stale incidences, n_members mismatches 234 -> 0), purge the
  334 stranded-orphan tail (317 purged, 17 named event-referenced residue);
  first group-membership gate pins hyper-group-{tcs,reliance,mam}, gate ACCEPT
  191/0. Evidence in `bench_data/orphan_cleanup/`.

- *(archived 2026-11-12)* — `canonical_name_resolution`
  (graph/, filed + executed 2026-11-12, #509 —
  `../archive/graph/canonical_name_resolution.md`). NSE-certified duplicate-spelling
  folds: 22 foldable clusters, 28 variants folded, 147 rows re-pointed, zero loss.

- *(archived 2026-11-12)* — `entity_resolution_ladder_indexing`
  (graph/, filed + executed 2026-11-11, #508 —
  `../archive/graph/entity_resolution_ladder_indexing.md`). The archival
  step was missed at execution time; flipped and moved during the #507
  close-out. Ladder indexing 2.8x/4.35x, parity 823/823.

- *(archived 2026-11-12)* — `rpt_attribution_filer_resolution_and_group_family`
  (graph/, filed 2026-11-11, executed same arc, #507
  — `../archive/graph/rpt_attribution_filer_resolution_and_group_family.md`).
  Ruled C1 + A4 + A-prime + B0/B4 (m02492): ticker bridge, entity-subject
  attribution, step-down polarity with a reroute-made recency tiebreak, the
  replay-mint fork guard, and the curated family lane
  (helpers/misc/family_seeds.json). Gate ACCEPT 182/0 with --expect-change;
  probe v11 213 answered / 5 negative / 10 drifted / 0 errored. Evidence in
  bench_data/vigil_attribution/ + bench_data/stepdown_polarity/.

- *(archived 2026-11-11)* — `company_metrics_grain_and_bank` filed and
  executed same day, #506
  (`../archive/database/company_metrics_grain_and_bank.md`). The trial
  (`bench_data/metric_grain/`) proved the 18,956 "conflicting"
  `(entity, metric_label, period)` keys were 99.7% consolidated-vs-standalone
  SCOPE, not duplicates (0 of 63,390 document-level keys carry two values) —
  so ruling A1 keys the grain `(entity, metric_label, period, consolidated)`
  and keeps BOTH scopes; certification is READ-TIME (a `company_metrics_ruled`
  view, 76,976 ruled / 2,420 collapsed) rather than write-time dedup, which
  would have destroyed provenance. The `consolidated` flags moved from
  `properties` JSON to a real column (63,390 backfilled; ingest writes it
  directly), the gate gained a `metric_value` shape with the frozen set at v7
  (6 pins, both scopes), the probe gained the same rule over Parquet plus a
  git-tracked bank at `helpers/misc/answerability_questions.json` (seed 15,
  grown to 46 entries in v2 the same day),
  and `check_company_metrics` gained an advisory grain audit. Gate ACCEPT on
  179 questions with 0 reasons; probe parity 0 mismatches; 163 targeted tests
  green. Naive `SUM(value_num)` was inflating `q_revenue` by 1.69x
  (12,680,960.89 vs 7,519,934.98) — that is the migration notice.

- *(archived 2026-11-10)* — `bold_line_guard_failing_path` executed same
  day, #501 (`../archive/testing/bold_line_guard_failing_path.md`; the
  BOLD_LINE_RE rewrite was correct but BOTH guards were blind to the pattern
  it replaced — monkeypatching the old `(?:\*\*.+?\*\*\s*)+` back in still
  gave `2 passed`; S1 added a failing-path ladder
  (`("**" + "a"*1000 + "** ") * segments + "|"`, 8,041 → 32,161 bytes, 2 s
  SIGALRM per rung, median-of-5-rounds ratio < 8.0), S3 made the Hypothesis
  strategy assemble complete segments plus a non-closing terminator AND
  replaced `deadline` with an explicit SIGALRM cap because deadline cannot
  interrupt a running regex (it HUNG instead of failing), S2 corrected the
  misleading comment (the shape is quadratic in LENGTH by construction, so
  the 8.0 budget only catches a cubic regression), S4 pinned the deliberate
  exclusion of unbalanced bold with the 0/28-PDF differential as the reason
  it is safe; discrimination proven end to end — the old pattern injected
  turns `-k bold` from `4 passed` into `2 failed`)
- *(archived 2026-11-10)* — `bili_first_class_convo_search` executed same
  day, #500 (`../archive/convo_search/bili_first_class_convo_search.md`;
  bili compression summaries as first-class convo_search citizens:
  leg-level `--agent/--part-type/--bili-active/--bili-tier` filters +
  `--summary-first` partition, orphan relabel kept — `--agent bili`
  pierces it, `bili_active/bili_tier` backfilled on the
  `(file_path, part_id)` join across 1,607 rows / 63 files; the as-filed
  `agent_norm/part_type_norm` columns measured redundant and the ×1.5
  post-fusion boost measured inoperative — the pool is drawn before
  fusion — so S4 became the partition)
- *(archived 2026-11-10)* — `timeshift_snapshot_lane` executed same day,
  #499 (`../archive/convo_search/timeshift_snapshot_lane.md`;
  `snap-images:seen` stamp registry replaces the inert source-count scalar
  (an ABSENT backup mount is never drift), dsh snapshot glob adds 16,901
  `dsh-snap:<stamp>` rows where there were none, the live-id probe unions
  `session_v2`/`session`/`session_message` and fails closed instead of
  relabelling 3 live sessions, `zcode-snap:<stamp>` per-image labels (plus
  the double-prefix composition bug caught by querying the lane), and a
  166-record `--history` lane in memory_search for doctrine that only
  survives in snapshots)

- *(archived 2026-11-09)* — `rusqlite_bump_rustsec_2026_0459` executed
  same day, #498 (`../archive/tooling/rusqlite_bump_rustsec_2026_0459.md`;
  rusqlite 0.41.1 both workspaces, `libsqlite3-sys` 0.39.1, `cargo audit`
  rc=0 both locks, embed_cache README re-baselined 3.1–4.7× pipeline)
- *(archived 2026-11-09)* — `rust_bfs_kernels_stats_trails` executed
  same day, #497
  (`../archive/graph/rust_bfs_kernels_stats_trails.md`; `graph_kernels`
  abi3 crate: exact all-pairs BFS stats — stats CLI 76.63 s → 11.27 s,
  peak 2.9 GB → 456 MB, canonical ties; batched trail kernel — full map
  166.8 s → 3.56 s at 0.17 ms/source with hop-level parity; SciPy/pool
  fallbacks kept behind `TRAIL_BFS_RUST=0`; cosine-shaped Rust stays
  closed).
- *(archived 2026-11-09)* — `gate_output_fidelity_and_integration_leg`
  filed and executed the same day, #496
  (`../archive/testing/gate_output_fidelity_and_integration_leg.md`;
  node-id fix 118→783, retained step logs + `gate_query output` verb,
  the ~141 s redundant `integration` leg retired from the arc battery,
  and a §7 addendum covering retention for the four lanes that never
  ride the runner — perf, maint, integrity, verify).
- *(archived 2026-11-09)* — `convo_search_drop_hnsw_numpy_copy_compact`
  executed same day, #495
  (`../archive/convo_search/convo_search_drop_hnsw_numpy_copy_compact.md`;
  HNSW was the bloat source, not the write path; compaction 4.40 GB →
  0.977 GB in ~15 s by dropping the index BEFORE the COPY — the naive
  copy carried the 370 MB graph blob and cost 158 s; exact-KNN numpy leg
  is opt-in after F1, `--swap` retired, tripwire kept as a regression
  watch).
- *(archived 2026-11-08)* — `star_hyperedge_consumer_wiring` executed
  same day, #492
  (`../archive/graph/star_hyperedge_consumer_wiring.md`; S0 dyad audit
  reversed the rev-1 writer-bug claim — same-period two-way emission is
  documented design — and applied the k≥3 threshold for the first time,
  re-deriving the stars to 386/683 with delete-then-insert convergence;
  S1 six-family `_HYPER_FAMILIES` context-pack lane; S2 `--families`
  selector + `rederive-hyper` maint step (snapshot-ordering lesson
  included); S3 `make hyper-star-centrality` opt-in).
- *(archived 2026-11-08)* — `ontology_mapping_glossary_enhancement`
  executed same day, #493
  (`../archive/database/ontology_mapping_glossary_enhancement.md`;
  7 repo-native mapping entries in
  `doc/reference/ontology_glossary.md` — semantics-only,
  magnitudes in `doc/design/db_schema.md` per the anti-drift rule,
  refreshed same sitting; per-type dispositions for all 11 exclusions).
- *(archived 2026-11-08)* — `ifub_frontier_bfs_and_store_census_closeout`
  executed same day, #491
  (`../archive/maintenance/ifub_frontier_bfs_and_store_census_closeout.md`;
  iFUB vectorized frontier BFS verified 1.5-2.6× faster with parity pin;
  `_FILING_MB` refreshed to 2026-11-08 live values after the 10-27
  refresh was found never to have reached the code; first production
  `--swap` via the S2 tripwire (~1.88 GiB reclaimed off convo_search);
  owner dispositions recorded; pending.md C901 + census records
  corrected).
- *(archived 2026-11-06)* — `scipy_personalized_pagerank` filed +
  executed same day, #484 (`../archive/graph/scipy_personalized_pagerank.md`;
  deferred exact-solve PPR lane shipped beside Onager — whose
  personalised-pagerank bug the custom build does NOT fix — CLI + API +
  dispatch + `--all-ppr-top50` (50 India-listed large_cap seeds, 5,000
  rows live); review outcomes §5b (BLOCKER-1 `--seeds-file` shipped,
  MAJOR-1 recorded); hybrid per-sector slice §5c (`--sector` /
  `sector_scope=True` / `?sector=1`); replaces the stale 2026-09-23
  deferral copy, whose §7 gate record is preserved in the archived doc).
- *(archived 2026-11-06)* — `ppr_results_table` filed + executed same
  day, #484 (`../archive/database/ppr_results_table.md`; seed-keyed
  `ppr_results` schema v17 live + the same-day projection-evolution
  record: `listed_in` country-hub drop, include-only 8-type relational
  PPR projection (`co_mentioned_in` volume + `invested_in` dropped),
  and the per-seed `replace=True` writer fix for payload-dropout
  staleness).
- *(archived 2026-11-06)* — `graph_hnsw_next` filed + executed S1 same
  day, #482 (`../archive/database/graph_hnsw_next.md`; graph-lane HNSW
  landed: indexes + stopgap-reroute + served-path vss, step-0 gates
  pass; S2 FTS5-sidecar retirement + S3 lane-CLI semantic legs
  deferred remainder, tracked in the archived copy).
- *(archived 2026-11-06)* — `duckdb_full_consolidation` filed + deferred
  same day 2026-11-06, #483
  (`../archive/database/duckdb_full_consolidation.md`; trigger verdicts
  gate NOT met, B2-lite contention map, B1-lite port sizing — 113
  importers, 33 CASCADE sites, FK CASCADE parser-rejected on 2.0.0 —
  P1/P2 posture fork; recommendation: do not merge now, revisit on
  trigger 2 second-writer or a backup-pain event).
- *(archived 2026-11-07)* — `polyadic_capture_edge_fidelity` filed
  2026-11-06, executed 2026-11-07, #486–#490
  (`../archive/graph/polyadic_capture_edge_fidelity.md`; S1 n-ary
  event participants 11 new k≥3; S2 supply k=1 census 200 buyer
  entities alias-folded; S3 sidecar as_of→valid_from promotion +
  integrity check; S3b standing-edge date backfill rated_by 211/214;
  S4 agency-family canonicalization; S5 edition clique retired —
  9,638 dyads → 0, incidence canonical, `--expect-shrink` gate
  extension; S6 parked). No fuzzy entity expansion (2026-10 operator
  ruling baked in as constraint).
- *(archived 2026-11-07)* — `convo_search_dead_block_compaction` filed
  2026-11-06, executed 2026-11-07, #485
  (`../archive/convo_search/convo_search_dead_block_compaction.md`;
  S1 swap compaction 4.84→1.27 GB, S2 dead-block tripwire + db_maint
  F4 closure, S3 swap-rebuild-only size law, S4 zero-churn content-hash
  delta + part-addressed pointers, S5 retention window filed deferred
  trigger-gated; migration-route doctrine recorded in-proposal).
- *(archived 2026-11-03)* — `served_store_read_funnel` filed and executed
  the same day out of a parallel unlocked-work session, #476
  (`../archive/tooling/served_store_read_funnel.md`; PID-namespace
  blindness in the served-store liveness probe broke the blocking
  schema-drift gate — wire attach is byte-identical, so the failure was
  never data; S1 wire-attach fallback in `open_read_only`, S2
  namespace-aware liveness probe, S3 routed the five raw bypass sites).
  This entry sat un-archived in the live list from 2026-11-03 to
  2026-11-08 — the lifecycle static check only inspected the archived
  file's frontmatter, never this pointer (see the guard added
  2026-11-08).
- *(archived 2026-11-05)* — `market_cap_f1_hypergated` filed + deferred
  same day 2026-11-05, #480
  (`../archive/database/market_cap_f1_hypergated.md`; post-review
  correction: F1 41 conflicts fixed at source 2026-08-05, live 0;
  S4 giant-k probe banked as one-shot QA, S5/S6 parked).
- *(archived same day)* — `scaling_next_walls` filed + executed +
  archived same day 2026-11-02, #474
  (`../archive/graph/scaling_next_walls.md`; five measured scaling walls
  all landed: B-C rebuild sharding (hash-range e_all_und, parity),
  trail-map parallelism (multiprocessing pool) + Mojo bipartite BFS
  parity twin (promotion gated on >2× crossover), chains-cap exactness
  (iFUB diameter), incidence-native bipartite community (louvain on
  live h_incidence), blue-green reads (rebuild-window DEGRADED mirror
  fallback)).
- *(archived same day)* — `hyper_trail_bipartite_bfs_lane` filed + executed +
  archived same day 2026-11-02, #473
  (`../archive/graph/hyper_trail_bipartite_bfs_lane.md`;
  HGX unlock shelf lane 4: upstream `dict_to_df` is a dead end twice
  over — crash unfixed AND n^2-dense design; repo-native bipartite BFS
  trail lane landed instead — full live map 18,233 entities in 166.8 s,
  156 MB).
- *(archived same day)* — `opencode_drift_check_fastpath` filed + executed +
  archived same day 2026-11-02, #470
  (`../archive/database/opencode_drift_check_fastpath.md`;
  db_scaling_tuning §6.4 spin-off — warm convo-fresh `--check` 31s -> 5.5s,
  zero harness-store mutation).

- *(none before this)* — `rust_jemalloc_global_allocator` executed + archived
  same day (S1 desktop adopt on operator ruling, S3 parked).
- *(none live)* — `opencode_drift_check_fastpath` filed + executed +
  archived same day 2026-11-02, #470
  (`../archive/database/opencode_drift_check_fastpath.md`;
  db_scaling_tuning §6.4 spin-off — warm convo-fresh `--check` 31s -> 5.5s,
  zero harness-store mutation), and `bili_sessions_filter_first_window`
  retro-filed + executed same day, #469
  (`../archive/tooling/bili_sessions_filter_first_window.md`;
  `--since 1d` startup 10.35s -> 1.5-1.7s), then
  `app_server_jemalloc_promotion` retro-filed + executed same day, #471
  (`../archive/tooling/app_server_jemalloc_promotion.md`; resident
  app.py RSS −10-12% under jemalloc, wired as `make app-server`), then
  `hgx_shelf_spectral_rw_measurements` wrapped + wired + archived
  (#472, `../archive/graph/hgx_shelf_spectral_rw_measurements.md`;
  lanes 3+5 production wire, sub_sector commute verdict corrected).
  *(before these: `rust_jemalloc_global_allocator` executed + archived
  same day (S1 desktop adopt on operator ruling, S3 parked).)*
  *(previously live: the 2026-11-01 tooling batch (`rust_proptest_properties`,
  `desktop_lock_advisory_remediation`, `rust_cargo_llvm_cov`) executed and
  archived same day.)* Most recent archived:
  `rust_jemalloc_global_allocator` (#468, S1 desktop adopt, S3 parked),
  then `rust_cargo_llvm_cov` (#467, llvm-cov one-shot, MEASURED-NO-ACTION),
  then `desktop_lock_advisory_remediation` (#466, tokio/yoke cleared,
  zbus family accept-risk), then `rust_proptest_properties` (#465, 8
  properties, shrunken-counterexample shakedown), then
  `cargo_deny_superset_scan` (filed + executed same day
  2026-11-01, #464, retro-filed at operator request —
  `../archive/tooling/cargo_deny_superset_scan.md`; Rust/ fully clean, AGPL
  first-party licenses + per-crate exceptions, `make rust-deny` advisory
  leg), then `test_coverage_gap_sweep` (filed + executed
  same day 2026-11-01, #463,
  `../archive/testing/test_coverage_gap_sweep.md`; P1 unit gaps closed,
  fuzz legs incl. the as-of leak property, two integration chains, 4
  perf legs, 5 production bugs fixed — then `graph_alpha_lane` (filed +
  executed same day 2026-10-31, #462,
  `../archive/graph/graph_alpha_lane.md`; 46k edges dated, leak-free
  re-sweep, first lookahead artifact caught — `competes` — no
  pre-registration; `rpt_disclosure` h=4 abnormal = watch), then `price_lane_alpha_research` (filed + executed
  same day 2026-10-31, #461,
  `../archive/graph/price_lane_alpha_research.md`; as-of substrate,
  weekly OHLCV sidecar 90.2%, event studies, pre-registered precision
  instrument), then `graph_lane_unlocks` (filed + executed same
  day 2026-10-31, #460,
  `../archive/graph/graph_lane_unlocks.md`; S1 matching Hall print,
  S2 group convergence, S3 index opt-in decision, S4 backbone
  resilience 82.7% bridges, §5 trigger register frozen), then
  `mst_backbone_wiring` (filed 2026-10-30, executed
  2026-10-30, #458,
  `../archive/graph/mst_backbone_wiring.md`; stats.py advisory section
  plus `make graph-mst`) and `maximum_bipartite_matching_wiring` (filed
  2026-10-30, executed 2026-10-30, #459,
  `../archive/graph/maximum_bipartite_matching_wiring.md`; stats.py
  advisory section + `make graph-matching`), then
  `graph_analytics_integrity` (filed + executed
  same day 2026-10-30, #456,
  `../archive/graph/graph_analytics_integrity.md`; voterank
  freshest-wins + replace-on-write, clustering/wcc off the star at
  dispatch level, live-vs-stored drift print, `prune_analytics.py`
  sweep, debris-entity quarantine; ledger-amend fingerprint-restamp
  defect fixed as by-catch) and `hgx_over_dyads` (filed + executed same
  day 2026-10-30, #457, `../archive/graph/hgx_over_dyads.md`; hy-MMSBM
  NaN guard, `index` family 57/6,615, `group` widened filer-keyed
  498/10,738 with fold provenance 1,545→1,450, `subsidiary_of`/
  `supplier_to` DEFERRED, #451 record corrected), then
  `db_scaling_tuning` (filed 2026-10-29, executed 2026-10-30,
  #454, `../archive/database/db_scaling_tuning.md`; §3.2 conn cache +
  §3.3 SQLite cache 80→256MB landed in `db_tuning`, §3.1 threads/
  memory_limit declined, §6.3 orjson ADOPTED via `helpers/core/jsonio.py`,
  §6.1 FTS5-optimize and §6.2 preserve_insertion_order
  MEASURED-NOT-ADOPTED, §6.4 opencode drift-query lever parked to
  pending.md), then `bili_absorb_stats_display` (filed + executed +
  archived same day 2026-10-29, #452,
  `../archive/tooling/bili_absorb_stats_display.md`) and
  `notes_thin_tail_quality` (filed 2026-10-28, executed with its D1–D3
  remainder DEFERRED 2026-10-29, #453,
  `../archive/pipeline/notes_thin_tail_quality.md`; remainder tracked
  in `../pending.md`). Detail bullets for every archived proposal live
  in `../archive/README.md`; `../completed.md` is the canonical
  record.

- Family provenance: split 2026-10-21 from the bundled
  `duckdb20_quack_variant` filing; the executed 2.0-compat migration
  is completed.md #427. Upstream changeset:
  <https://github.com/duckdb/duckdb/releases/tag/v2.0.0>.
- *(archived 2026-11-11)* — `convo_fresh_new_parts_table` executed same
  day, #503 (`../archive/convo_search/convo_fresh_new_parts_table.md`;
  per-harness new-parts tally in APPLY and check — check dry-runs the
  lanes on a never-flushing writer over the real corpus_root so the
  table shows exactly the next APPLY's numbers without writing;
  `est embed ≈Ns` from `convo_meta.embed_s_per_row`, recorded by the
  rebuild on real cache-miss embeds).
