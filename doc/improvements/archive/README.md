# Improvements archive — topic index

Archived proposals grouped by topic (consolidated 2026-08-20;
the security review lives privately under doc/local (untracked);
`sqlite_improvs.txt` removed — a zero-byte stub since the initial
commit, referenced by nothing). Entry numbers point at
`../completed.md`. Live items live in `../pending.md`.

## convo_search/ — Conversation search harvest + rebuild
- [`convo_fresh_new_parts_table.md`](convo_search/convo_fresh_new_parts_table.md) —
  convo-fresh new-parts breakdown — per-harness tally
  (units/parts/quiet/skipped) rendered in BOTH modes: check dry-runs the
  lanes on a never-flushing writer over the real corpus_root
  (persistence impossible by construction — `commit()` raises on
  read-only), so the table shows exactly the next APPLY's numbers
  without writing; `est embed ≈Ns` from `convo_meta.embed_s_per_row`
  recorded by the rebuild on real cache-miss embeds (suppressed until
  first measured) — completed.md #503
- [`timeshift_snapshot_lane.md`](convo_search/timeshift_snapshot_lane.md) —
  timeshift snapshot ingestion: the scalar image count (`opencode-snap:source-count`,
  read `0` after any mount-less harvest so growth was invisible and an absent
  backup mount read as drift) became a UNION-merged stamp registry
  (`snap-images:seen`) that names exactly which image is unharvested; dsh got
  the snapshot glob it never had (16,901 `dsh-snap:<stamp>` rows, v4 preferred
  over v0 to avoid the 1-2 ms re-stamp double count); the live-id probe stopped
  reading the legacy `session` table (0 rows live → empty set → 3 live sessions
  relabelled `orphan:opencode`) and now unions `session_v2`/`session`/
  `session_message`, failing CLOSED on an empty union; zcode gained
  `zcode-snap:<stamp>` per-image labels (the row builders' double-prefix bug
  caught by querying the lane); and 166 doctrine records that survive only in
  images got a dedupe-first `--history` lane in memory_search (stamp kept OUT
  of the record name, oldest image wins). Provenance backfill re-pointed from
  positional `(file_path, row_no)` to `(file_path, part_id)` after the dsh
  seq-merge reordered a parquet under a stale index — completed.md #499
- [`bili_first_class_convo_search.md`](convo_search/bili_first_class_convo_search.md) —
  bili compression summaries as first-class convo_search citizens: the
  as-filed `agent_norm/part_type_norm` columns measured redundant (the
  store already carries exact `agent`/`part_type`) and the ×1.5
  post-fusion cosine boost measured INOPERATIVE (the fused pool is
  `max(limit*4, 20)` rows drawn BEFORE fusion; the best bili summary sits
  at overall rank 308–37,593), so S4 became a `--summary-first` PARTITION
  and the filters became LEG-LEVEL (`RowFilters` into the cosine leg —
  `--agent`, `--part-type`, `--bili-active`, `--bili-tier`; NULL never
  matches; `proxy` unblocked in `HARNESSES`). S2a: the orphan relabel
  stays — `--agent bili` pierces it. S3: `bili_active`/`bili_tier`
  backfilled on the `(file_path, part_id)` join from parquet meta (which
  never enters the index), 1,607 rows / 63 files live — completed.md #500

- [`convo_search_drop_hnsw_numpy_copy_compact.md`](convo_search/convo_search_drop_hnsw_numpy_copy_compact.md) —
  bloat's real source was the persisted HNSW index, not the write path:
  three delta waves WITH it → dead 28→52%, file 1.32→2.705 GB, WITHOUT
  it → flat 2.1% / 1.32 GB; mass UPDATE/DELETE and FTS recreate are
  block-neutral once it is gone (so #485's "VACUUM reclaims 0 bytes" is
  CONDITIONAL on HNSW pinning blocks). Compaction 4.40 GB → 0.977 GB in
  ~15 s vs the old 1596 s `--swap` — drop the index (1.9 s) THEN
  `COPY FROM DATABASE` (14 s); copying the HNSW blob first was the whole
  158 s. Exact-KNN leg in `convo_query` (Arrow zero-copy + numpy + LRU,
  opt-in via `warm_matrix` because F1 proved subprocess-per-query never
  warms it — `array_cosine_distance` stays the default); `--swap` gone,
  `--compact` in, maint tripwire kept as a regression watch that
  APPENDS `--compact` → completed.md #495
- [`convo_search_dead_block_compaction.md`](convo_search/convo_search_dead_block_compaction.md) —
  dead-block compaction: S1 swap rebuild (4.84→1.27 GB, VACUUM
  measured zero — swap-rebuild-only size law), S2 block-anatomy
  tripwire (maint flips --incremental→--swap above max(1 GB, 40%);
  db_maint F4 closed) + S4 zero-churn content-hash delta
  (row_no out of the fingerprint, part-addressed pointers, gated FTS
  refresh — corpus measured append-only; renumber = no-op) + S5
  retention window filed deferred; migration-route doctrine
  (COPY+ALTER preserves HNSW) — completed.md #485
- [`convo_reasoning_capture.md`](convo_search/convo_reasoning_capture.md) —
  capture reasoning + tool blocks across harness lanes: prime
  `thinking`/`toolCall` blocks (0 → 3,541 reasoning / 7,919 tool rows),
  opencode `modelID` facet + encrypted-reasoning marker (1,801 marked),
  zcode `toolCalls` slice (0 → 2,664 tool rows), `--force-lane` recovery
  (full re-read fix), `--refresh-index-models` backfill; 7-trap audit —
  completed.md #412
- [`bili_convo_lane.md`](convo_search/bili_convo_lane.md) — index BILI
  compression summaries in convo_search (new `bili` harvest lane, ~68 rows;
  trial 9/10 vs 4/10 ACTIVE-only). Carries the eval-gate bullet
  (query-visible semantics change). 21 silent-defect traps documented in §0 —
  completed.md #406

## git/ — Git history search

- [`git_history_search.md`](git/git_history_search.md) — index git history as
  a seventh federated leg: SHA-set reconciled commit+diff sidecar over main
  only. S1–S5 + gemma adoption executed same day: deep-body chunk vectors,
  two fusion fixes, bank 24/24 top-3. Measured: 414 commits, 740 KB WHY/WHAT
  messages, patch text 165.6 MB → 74.5 MB after noise-exclude — completed.md #407

## rust/ — Rust toolchain and kernel lanes
- [`python_core_remaining_sql_and_python_fixes_2026_12_28.md`](rust/python_core_remaining_sql_and_python_fixes_2026_12_28.md) —
  Python core follow-up: set-based DuckDB SQL `semantic_neighbors_all` for
  `enrich_relations` semantic_peer kNN + batch insert (projected ~673 s →
  7.71 s live, 8,919 pairs); positional DuckDB rows in
  `extract_relations._load_existing_edges` (459.8/426.9/428.5 →
  216.7/257.7/213.8 ms); `bili_sessions` wanted-session log-union parse
  (top-20 9.23/8.46 → 4.99/5.15 s, 7d 12.47/12.54 → 6.76/6.74 s);
  `hyper_spectral_cluster._eigenvectors` subset dense `eigh` (fresh
  hyper-spectral-check 5.61 → 4.33 s, max ARI 0.0577) — completed.md #629
- [`multithreaded_rust_zstd_backups_2026_12_28.md`](rust/multithreaded_rust_zstd_backups_2026_12_28.md) —
  Rust abi3 `zstd_mt` multithreaded backup compression behind
  `ZSTD_MT_RUST=auto|off` (`db_maint.py` auto mean 219.63 s vs off 245.28 s,
  convo_search 15.09/19.34 → 10.01/9.12 s, bili index 31.52/29.48 →
  13.82/15.54 s, round-trip sha256 parity), plus a measured NO-GO register
  for Mojo/Python/gate-runner port candidates — completed.md #628
- [`rust_unlocks_gates_and_batch_2026_12_27.md`](rust/rust_unlocks_gates_and_batch_2026_12_27.md) —
  Rust unlocks: `py_scan.per_row_write_candidates` write-census port
  (`--json` byte-identical vs Python oracle, 0.15 s vs 4.3 s solo);
  S0 quiet-box measurements (db_maint 267.22 s backup-I/O-bound,
  unserved 10/10 maint 384.79 s, clean perf 38/38); S2 secondary batch
  ports and S3 gate/perf runner port both ruled NO-GO by measurement —
  completed.md #627
- [`python_rust_duckdb_expansion_2026_12_27.md`](rust/python_rust_duckdb_expansion_2026_12_27.md) —
  Python→Rust expansion S1–S5: Rust core-periphery MLE (346 s → 7.38 s
  fit), incidence-form stationary pi (37.82 s → 1.895 s), s-walk
  centralities (90.71 s → 6.21 s CLI), new `Rust/py_scan` scanner
  (`static_checks --full` 29.90 s → 5.94 s, script AST 2.43 s → 0.41 s),
  DuckDB convo parquet read pushdown (8.02 s → 6.45 s); S6 unexecuted —
  completed.md #626
- [`rust_compiler_tools_2026_12_22.md`](rust/rust_compiler_tools_2026_12_22.md) —
  rustdoc warning gate + coverage lane + toolchain pin 1.100.1; Miri
  declined (manual recipe kept), TSan parked, LVing declined, ASan
  deferred — completed.md #622

## security/ — Security arcs over the API + ingestion surface

- [`cloudflare_audit_adoption.md`](security/cloudflare_audit_adoption.md) —
  per-surface attack-class coverage ledger (status enum, `blocked`/`unresolved`
  postures, exclusion reasons), triage-idiom queue/apply, Make targets
  `security-audit/critic/queue/apply/verify/scopes`, verdicts
  `confirmed`/`needs_validation`/`rejected` + anti-inflation R1/R2 + blind
  verifier; caught two real bugs in adoption (image-fetch unbounded read
  64 MiB → `MAX_IMAGE_BYTES`; render amplification 606×/~509 MB →
  `render_limits` checked_open) — completed.md #423
- [`near_duplicate_guard_invariant.md`](security/near_duplicate_guard_invariant.md) —
  near-duplicate guard invariant — the docstring's "min_sim is API-floored at 0.9,
  so the wide case is latent" corrected to the true derivation (`4 × limit ≤ 2000`
  because the API validates `limit ≤ 500`; 0.9 is only the default, domain `(0, 1]`;
  the prune fires 188× on the default path, P=1,186); two `make perf` legs budgeted
  separately (`near_duplicates_default` 7.0 s / `_wide` 8.0 s, measured 2.2–2.4 s /
  3.5–3.6 s warm); AVAIL-1 scope note appended (continuous `min_sim` permits distinct
  ~2 s computes; the LRU bounds cache size, not compute) — completed.md #330
- [`verify_injection_and_boundary_remediation.md`](security/verify_injection_and_boundary_remediation.md) — the 272477d4a review
  follow-ups (two converging delegation legs): verify-path identifier gates + fail-closed semantics
  (restore was fixed, verify was not — `]`-escape and truth-agnostic fail-opens reproduced), fixtures
  boundary canonicalization, dead-noqa/`\Z` cleanup, OCR selection-drift record, review-rule adds
  (desktop + far-doc families, PRODUCT_FAMILIES widened) — completed.md #334
- [`desktop_security_hardening.md`](security/desktop_security_hardening.md) — DESK-1/2/3 hardening —
  webview CSP set (same-origin default, ipc confined to connect-src, devCsp for the
  Vite dev server), opener capability scheme-scoped https/http at the ACL layer,
  arc-doc "least-privilege" claim corrected; posture pinned by
  `tests/test_desktop_security_posture.py` (mutation-verified) — completed.md #332
- [`snapshot_restore_sql_injection.md`](security/snapshot_restore_sql_injection.md) — SNAP-1 fix —
  restore paths interpolate snapshot filenames into SQL: both restores now gate
  every parquet stem against the schema's own tables (+ regex) and SQLite column
  names against the target table; PoC + benign-control regression tests
  (mutation-verified); derive_insights `file_path` containment added — completed.md #333
- [`post_review_api_reaudit.md`](security/post_review_api_reaudit.md) — Security coverage expansion — availability class + cumulative coverage machinery — post-close re-audit (S1), availability review (S2, AVAIL-1), coverage ledger + validator (S3), adversarial-validation trial (S4, AVAIL-2 + CONC-1) — completed.md #247b
- [`avail2_metric_regex_deAmbiguate.md`](security/avail2_metric_regex_deAmbiguate.md) — AVAIL-2 fix — cubic ReDoS in the metric range patterns removed at the pattern; length cap rejected on corpus measurement in favour of the adversarial fuzz guard (10,349 ms old vs ~1 ms fixed) — completed.md #250
- [`conc1_graph_connection_isolation.md`](security/conc1_graph_connection_isolation.md) — CONC-1 fix — per-request graph connections (flask.g + teardown); shared singleton cross-return (63 wrong/3,000 -> 0) eliminated; direct-call singleton preserved — completed.md #251
- [`near_duplicates_api_compute_cap.md`](security/near_duplicates_api_compute_cap.md) — AVAIL-1 fix — near-duplicates self-join memoized per cache generation (keyed on built_at + doc_type/min_sim/limit, dropped on refresh; 59.31 s -> 0.010 ms measured) + 10,000-doc corpus ceiling -> 503, parity with the positions node ceiling; LRU-bounded memo — completed.md #249
- [`security_route_skeleton.md`](security/security_route_skeleton.md) — Route skeleton — `ast`-derived inventory of `app.py`'s 38 routes published to `doc/security/routes.json` and checked by `static_checks.py`; the emitted advisory is shape agreement, explicitly not a security verdict — completed.md #311

## graph/ — Graph layer — algorithms, DuckPGQ retirement, Onager, knowledge-model design

- [`graph_lane_unlocks_residual_2026_12_19.md`](graph/graph_lane_unlocks_residual_2026_12_19.md) —
  Graph lane unlocks residual: `make graph-mst-resilience` consumer for the
  MST backbone resilience census (live 24,376 nodes / 155 components /
  24,221 forest edges / 12,214 bridges = 50.4% of forest); group/index
  records closed in `doc/design/ontology.md` and `pending.md`; zero-caller
  Rust trial bins deleted (`sha_s2.rs`, `trial.rs` ×2); `db_engine_2k`
  perf leg measured and dropped as redundant (10k leg kept, budget 12.0 s) —
  completed.md #623
- [`polyadic_adoption_and_identity.md`](graph/polyadic_adoption_and_identity.md) —
  Polyadic layer adoption: `?min_k=` on the three hyper API routes through
  the shared `set_view` guard with reported `dropped`; `core_periphery` +
  `shared_hyperedges` on peers/neighbors bundle/link_prediction;
  `--source hyper_link_prediction` + `--require-events` on the frozen
  link-prediction scorer (producer crash fixed, 1,541 rows written); S2
  frontend incidence panel (`#inspector-hyper`, structure/neighbors/edge
  routes) and S5 row identity + role vocabulary + four Ossie answers
  (`ossie_semantics.md` §11.1: `company_metrics.id` declared export
  identity, 4-column key NOT unique, 7 role families / 10 zero-role over 17
  families) executed 2026-12-24 — completed.md #602
- [`index_and_read_path_reclaim_2026_12_15.md`](graph/index_and_read_path_reclaim_2026_12_15.md) —
  Graph-cache HNSW witness + read-path reclaims: S1 server-side witness for
  the HNSW pair (`duckdb_indexes()` on a wire attachment reads the client's
  shadow catalog and lists nothing — the catalog read ships via
  `quack_query_by_name`) + the rebuild stamp record + a real-index test; S2
  generation-keyed PPR request memo (785–901 ms → ≈31 ms repeat); S3 row-wrap
  sites already positional, closed with no conversion (cloud's ~545 ms is SQL
  scan + dict build + serialization); S4 search-mirror open drops the unused
  `vss` load (55.3 ms per connection); S5 `/api/graph/hyper/path` (warm
  median 76.0 ms); S6 bookkeeping (dead `embed_store.db` registry entry,
  silent-swallow audit); S7 research-lease pool investigated and NOT taken
  (0.00 warm opens/request — probe19b/c); S8 persistence-pragma stamping in
  the record; plus the duckdb-only residue executed the same day (vestige
  `memory/research.db` deleted, maintenance `DEFAULT_DB` literals →
  `.duckdb`, `research.duckdb` served over the quack wire on 9495 with the
  incremental-start port-collision bug fixed); executed 2026-12-15 (#620)
- [`expanded_edge_insight_trials.md`](graph/expanded_edge_insight_trials.md) — expanded-edge insight trials T1–T6 report-first, zero store writes; NO-GOs measured (T1/T5), GOs spawn follow-on S1–S3 (#610); T5 full-lane OOM → S4 rejected; completed.md #611

- [`graph_reality_refresh_valid_from_durability.md`](graph/graph_reality_refresh_valid_from_durability.md) — Graph reality refresh: live census + design-doc refresh, `loop_members` on the live store, SCC loop truth, durable RPT edge dating, typed RPT roles (S7a/b/c: `rpt_role` stamp/backfill, group scoping, `associate_of`/`promoted_by`/`controlled_by_kmp`, schema v19), D21 full-universe ruling, two-way supplier dating, hyper freshness, maint exit re-stamp, scaling-gate register; S9 remains owed as its own arc (typed DATE columns, full-universe metric extension) — completed.md #607

- [`hyper_cli_gate_adoption.md`](graph/hyper_cli_gate_adoption.md) — Hyper lanes from the CLI and gate runs: `set_view(min_k)` + `--min-k` on every hyper lane (HIF SQL keep-set), `make hyper-check` freshness pin, `hyper-spectral-check` + `hyper-core-periphery-check` gate pins, `company_query` core-periphery/shared-hyperedge sections; S6 edge dating delivered by `hyper_edge_dating` (#599) — completed.md #606

- [`rust_kernel_trials_motif_null_and_shingles.md`](graph/rust_kernel_trials_motif_null_and_shingles.md) —
  Rust abi3 entrants for the motif configuration-null census and windowed-shingle
  affinity (Rust default, Mojo automatic backup, Python oracle last; exact parity
  on the shared deal stream) plus the hypergraph (k,k)-core / robust weight-shape
  stats sections and the weighted-PageRank `--weight-transform` option (log1p
  default); executed 2026-12-03 (#596)
- [`graph_traversal_test_lanes.md`](graph/graph_traversal_test_lanes.md) —
  SCC acyclicity pin `cyclic_components` for the advisory lane (11–18 s → 0.10 s),
  §5 unmet-trigger sweep (nothing fired); executed 2026-11-30 (#584)
- [`scc_cycle_truth_and_batched_walks.md`](graph/scc_cycle_truth_and_batched_walks.md) —
  SCC cycle truth in `derive_ultimate_parent` (`cycle-member` vs `cycle-guard`),
  frontier-batched `_relation_walk`, path-tracked belongs_to probe, parity batch
  worker; executed 2026-11-30 (#585)
- [`overlap_duplicates_and_pair_presence.md`](graph/overlap_duplicates_and_pair_presence.md) —
  overlap QA instruments: `hyper_motifs --check` duplicates detector
  (0 collision groups post-fold / 19 subset pairs / 1 placeholder live),
  `edition_pair_check.py` pair-presence (`--entities`, `--pairs-file`) +
  newsletter completeness (tier-0 label match, 31/32 Reports/ PDFs
  processed); executed 2026-11-30 (#588)

- [`write_path_setbased_completion.md`](graph/write_path_setbased_completion.md) —
  write-path set-based completion: advisory census tool `audit_per_row_writes.py`
  (+ `make write-census`, 2.949 s) with engine-aware tagging (0 duckdb-branch,
  10 sqlite-fallback of 184 sites / 52 files); S2 converted the five
  write_txn-wrapped per-row lanes to single-statement `UNNEST(?::TYPE[])`
  (exchange_sync._fold_one 171.7×, vec_search._write_mirror 164.4×, index_sync
  167.6×, ingest_nse_xbrl.apply_rows 193.1×, harvest Store.commit multi-row
  VALUES); S5 non-goal lanes (extract_relations D5 140.6×, seed_nic2008
  depth-layer 82.5×, shareholding apply_candidates 226.6×, close_superseded
  10.2×); S6 high-row-count sites (enrich_relations company_metrics/entity_gf_map,
  extract_relations._insert_edge_batch, derive_indices.reopen_current,
  related_party_sync apply_pairs/apply_rating_pairs) — completed.md #578
- [`harvest_promotions_and_census_writeup.md`](graph/harvest_promotions_and_census_writeup.md) —
  the 2026-11-20 estate-hunt harvest (#550): U5 SQL motif census
  **REJECTED** (1,258,775 triples at k≤40; 17.0% mult≥2 — edition panel
  duplication + partition definitional zeros; reopen = deduplicated-panel
  QA); S5 frontend/desktop test gate wired, S2a spectral ARI≈0 pin +
  `hyper-spectral-check` guard (+ undeclared-scikit-learn prune found and
  re-declared in the `lens` extra), S2b wrapper-trio dispositions, S2c
  `hyper-predict-bank` target + prereg realized (0 scoreable events),
  S2d `allow_giant` removed + U6 confirmatory (null-level, stays gated),
  S4 32/32 coverage dispositions; S3 MCP server deferred — completed.md #550
- [`hgx_unlock_lanes_and_emeans.md`](graph/hgx_unlock_lanes_and_emeans.md) —
  the 2026-11-20 HGX unlock arc (#549): `hypergraphx[ml]` (sklearn 1.9.1)
  + faiss-cpu 1.16.0 installed; community lanes `hyper_hysc.py` /
  `hyper_core_periphery.py` / `hyper_hypergraphmt.py` (template =
  hyper_communities.py, dry-run default); multi-order spectral consumer
  `hyper_spectral_cluster.py` closes #8 (e-means default when faiss
  importable, ARI vs sector QA target ≈ 0); reducibility representative
  layers adopted as the consumer's `--orders reducible` default (eta
  0.0582 live on sector/theme/industry → 6 orders vs ~101);
  hyperlink_communities stays upstream-blocked (pickle None.hlcd),
  motifs census NO-GO, s-walk repo-native — completed.md #549
- [`mnc_arm_lane.md`](graph/mnc_arm_lane.md) —
  curated `mnc:<parent>` lens for foreign-multinational arms keyed on
  disclosure filers (mnc_dyad_pass 29 symbols → 25 matched / 1,919
  members; mnc_seeds.json + derive_hyperedges S12 lane; relabels:
  HINDUNILVR/COLPAL → Unilever/Colgate-Palmolive, CIE Automotive →
  family:Mahindra; 25 hyper-mnc pins; gates 242/240/239q ACCEPT) —
  completed.md #517
- [`tata_seed_coverage_invariant.md`](graph/tata_seed_coverage_invariant.md) —
  the 2026-11-13 Tata seed coverage arc (#516): corrected context-scoped
  probe refuted the flawed seed-constrained maximality probe (24
  context-multi members outside the seed; 8 Tata-root-token members
  operator-approved → family_seeds v8, Tata 230 → 238; 16 non-token
  suppliers/JV names advisory never seeded) + guard
  `helpers/maintenance/family_label_coverage_check.py` (violations =
  context-multi + root token missing from seed; advisory = context-multi
  no token), blocking qa step `family-label-coverage` (run_gate_report.py
  :286) documented in gates.md; live `--check` PASS 0 violations / 16
  advisory; tests 9/9, suites 59/59.
- [`foreign_links_mapping_lane.md`](graph/foreign_links_mapping_lane.md) —
  the 2026-11-13 foreign-links mapping arc (#515): probe
  `foreign_name_isin_probe.py` (foreign masters 23,190; ISIN only
  BSE/NSE/HKEX/TWSE) + generator `foreign_links_generate.py` (strict = exact
  or fuzzy ≥0.80, review 0.66–0.79; ADR primary-listing preference — US
  NASDAQ/NYSE line is a listing path, demoted to aliases when a home-market
  primary exists; US rows checked only against home-primary entities) +
  curated `helpers/misc/foreign_links.json` + apply lane
  `foreign_links_apply.py` (ticker → alias, ISIN → isin, namespace = exchange,
  source_ref `foreign_links_lane`); 46 rows applied / 31 entities / 8
  namespaces, 0 conflicts, idempotent; coverage 31/150 (remainder
  unlisted/private/not-in-master). Tests 24/24.
- [`semantic_cluster_label_metric.md`](graph/semantic_cluster_label_metric.md) —
  the 2026-11-12 semantic-cluster label metric arc (#513): e-means lane
  `helpers/graph/semantic_clusters.py` (pinned seed/k/nepochs; lazy faiss-cpu;
  fit 0.215s live, sector ARI 0.2401; 0.307 baseline not reproducible on current
  store, re-anchored 0.21-0.24; family alignment ARI 0.056 confirms lens is
  sector-anchored, not family-aware), `write_analytics` DuckDB UPSERT bug fix,
  app wiring + pyproject `lens` optional group, gate ACCEPT 191/0.
- [`group_discovery_scale_lane.md`](graph/group_discovery_scale_lane.md) —
  the 2026-11-12 group-discovery scale-lane arc (#514): component inventory
  `helpers/maintenance/group_discovery_inventory.py` (657 weak components over
  13,233 companies), curated v6+v7 seeds (39 families / 2,439 members / 0
  dropped; first-wave clean single-filer family + blob-core families;
  PSU/JV/MNC-ARM/polysemy exclusions), gate ACCEPT 207/0 then 217/0, growth
  monitor `group_discovery_growth_monitor.py` (S4), hyperedge co-occurrence
  lens `hyperedge_cooccurrence_lens.py` (S5); blob triage recorded in proposal.
- [`group_membership_compaction.md`](graph/group_membership_compaction.md) —
  the 2026-11-12 group-membership compaction arc (#512): compact_group_membership
  in derive_hyperedges.py (964 stale incidences dropped: 962 vigil + 2 $.group
  residue; n_members mismatches 234 -> 0), stranded-orphan purge
  helpers/maintenance/purge_stranded_companies.py (317 purged; orphans 334 -> 17
  named event-referenced residue), 3 vigil group pins added (questions v15, 191),
  gate ACCEPT 191 / 0 reasons (--expect-shrink on group pins), parity 0 after
  make snapshot refresh.
- [`subsector_lane_completion.md`](graph/subsector_lane_completion.md) —
  the 2026-11-12 S9/S11 gap closure arc (#511): curated counterparty
  alias tier (`helpers/misc/counterparty_aliases.json`, 4 entries; 8 →
  4 unresolved, remainder parked skip in the worklist journal), S11
  authored subsector mapping (93 notes; 5 new aliases; `Waste_Management`
  taxonomy node under Infrastructure; Cosmos `Medical Distribution` label
  dropped; 12 → 6 label-unmapped, all members authored; 111 sub_sector
  hyperedges / 1,011 members), gate ACCEPT 188 questions / 0 reasons
  (`--expect-improve` incl. type-sub-sector), questions v14.
- [`name_token_family_seed_lane.md`](graph/name_token_family_seed_lane.md) —
  the 2026-11-12 name-token/family-seed lane arc (#510): read-only candidate
  generator `helpers/maintenance/name_token_candidates.py` (df≤5 core 571
  candidates / 80 hits / 14.0% / 491 new vs the measured evidence 554/80/14.4%),
  v5 seeds (Godrej/ICICI/Raymond/JSW/Welspun/Aarti; 14 families / 351 members /
  0 dropped; Shriram polysemy + foreign Samsung/Oracle + edge-less Max excluded),
  6 `hyper-family-*` pins declared + gate ACCEPT (188 questions, 0 reasons),
  rebaselined questions v13 → v14. Sibling: subsector_lane_completion.md
  (S9/S11 gaps).
- [`canonical_name_resolution.md`](graph/canonical_name_resolution.md) —
  the 2026-11-12 duplicate-spelling fold arc (#509): loose-key census over 28,725
  entities -> 840 clusters, NSE-listing certification -> 22 foldable (41 review,
  777 unlisted never folded), safe/review/reject token classifier (foreign arms
  Wipro Inc / Mphasis Corporation stay separate BY DESIGN; Nifty Private Bank
  guarded), 28 variants folded / 147 edge rows re-pointed / 141 duplicate rows
  collapsed / ledger +28 (kind=canonical), zero loss 87,263 -> 87,122; gate
  ACCEPT with edge-rallis + family-tata declared, probe 213/5/10 parity 0.
- [`entity_resolution_ladder_indexing.md`](graph/entity_resolution_ladder_indexing.md) —
  the 2026-11-11 derive_insights ladder-indexing arc (#508, archived
  2026-11-12 after the archival step was missed): token posting lists for
  `_fuzzy_suggestions` + first-token bucketing for `_qualifier_variants`
  cached on `_ResolverMap` — scan leg 26.4 s -> 6.07 s (4.35x), total
  31.37 s -> 11.15 s (2.8x), 823/823 parity over the 131-file scan;
  benches registered in run_perf_benchmarks (`ladder_indexing`,
  `quick_wins_json_dumps`), advisory AST check
  `check_loop_invariant_recomputation` added
- [`rpt_attribution_filer_resolution_and_group_family.md`](graph/rpt_attribution_filer_resolution_and_group_family.md) —
  the 2026-11-11/12 RPT-loader correctness arc (#507): 61.9% of RPT rows
  disclose a party other than the filer but every edge was attributed to the
  filer (ultimate_parent(Reliance Industries) = Reliance Lithium Werks B.V via
  238 inverted edges); ruled C1 ticker bridge (136 -> 1 unresolved filers,
  GSPL closed by the fork guard), A4 entity-subject attribution with
  `_is_group_relative_text` (live mints on replay 275 -> 0), A-prime
  step-down polarity per-pair + a reroute-made recency tiebreak, the
  replay-mint fork guard (INDHOTEL -> mint hijack), and the curated family
  lane (`family_seeds.json` v3, family:Adani 24 -> 66 with Ambuja kept).
  Gate --expect-change mode added; ACCEPT 182/0; probe v11 213/5/10/0,
  parity 0. Duplicate-entity debt recorded ('Titan'/'Titan company' visible
  in the Rallis pin)
- [`rust_bfs_kernels_stats_trails.md`](graph/rust_bfs_kernels_stats_trails.md) —
  the 2026-11-09 Rust/PyO3 BFS arc: `graph_kernels` abi3 crate fires
  the kernel-selector ladder's custom-kernel rung for BFS-shaped work —
  exact all-pairs histogram stats replace sampled `shortest_path` +
  iFUB (stats CLI 76.63 s → 11.27 s; peak 2.9 GB → 456 MB; canonical
  ties) and batched limited-source trail BFS replaces per-source
  dijkstra + pool pickles (`--full-map` 166.8 s → 3.56 s,
  0.17 ms/source); SciPy and mp.Pool fallbacks kept
  (`TRAIL_BFS_RUST=0` escape hatch); cosine-shaped Rust stays closed
  (0.47–0.49×) — completed.md #497
- [`algorithms_adoption_sweep.md`](graph/algorithms_adoption_sweep.md) —
  the 2026-11-08 library-shelf sweep (8 items): S1 DuckDB fuzzy pushdown
  measured-not-adopted (parity 204/204 but 0.39×; module kept); S2
  scipy.stats significance layer; S3 full-incidence motifs census
  (`hyper_motifs.py` — supply ENRICHED +54.6/+59.6; spun off the group
  triage ruling, the co-supply lane S1+S2 + prereg, and entity-alias
  fold rounds 1+2); S5 igraph second opinions in graph-stats; S7 RRF
  consolidation (6 sites, frozen-bank identical); S4/S6/S8 deferred
  with triggers — completed.md #494
- [`scaling_next_walls.md`](graph/scaling_next_walls.md) — five scaling walls
  (B-C rebuild sharding, trail-map parallelism + Mojo bipartite BFS parity,
  chains-cap exactness via iFUB, bipartite community, blue-green reads) —
  completed.md #474
- [`hgx_shelf_spectral_rw_measurements.md`](graph/hgx_shelf_spectral_rw_measurements.md) —
  HGX lanes 3+5 wrapped + wired: `helpers/graph/hyper_spectral.py`
  (multi-order Laplacian commutativity + RW density with component
  annotation); sub_sector COMMUTES verdict corrected (not reproducible,
  boundary diffs O(order)) — completed.md #472

- [`graph_alpha_lane.md`](graph/graph_alpha_lane.md) — the alpha-research
  discipline arc — S1 dated 46,045 edges from provenance (RPT
  period_end + ref-embedded derive dates; evidenced stamps only,
  901 unresolvable left undated); S2 leak-free re-sweep over all 18
  quarter-ends (96-row table, sector-abnormal targets); **S3 caught
  the lane's first lookahead artifact** (sweep-#1's `competes` t=+3.08
  collapsed to ~0 leak-free) → no pre-registration;
  `rpt_disclosure` h=4 abnormal = WATCH signal (6/12 dates); S4 sweep
  enhancements (multi-horizon, abnormal target, O(1) indexing,
  quarterly cadence) — completed.md #462
- [`price_lane_alpha_research.md`](graph/price_lane_alpha_research.md) —
  the market dimension — S0 as-of substrate (`as_of.py`; 62,570/69,831
  edges visible at 2026-06-30); S1 weekly OHLCV lane (`price_sync.py`
  → 1.17M-row sidecar, 90.2% coverage, `--fill-missing` 429 recovery;
  NO daily feed/no recurring sync per operator); S2 join census
  (`price_join.py` + stats advisory line + D15 register); S3 event
  studies (acquirers −7.2% abnormal at 4w, N=13; `invested_in` ≈ no
  signal; `listed_on_index` dates = ingest stamps, excluded); S4
  pre-registered link-prediction precision instrument (0 measurable
  deals at registration) — completed.md #461
- [`graph_lane_unlocks.md`](graph/graph_lane_unlocks.md) — post-#456–#459
  unlock sweep — S1 matching Hall print fixed (len-of-permutation =
  column count → assignment count; live 958/6083; verdict-flip test
  pinned); S2 `group` convergence pass (1 stale of 507 — curated
  `Welspun`, 0 dyads — dropped); S3 `index` centralities stay OPT-IN
  (default-scope s_betweenness flattens to a 0.110871 top-10 tie);
  S4 `l1_mst --format resilience` (82.7% of forest edges are true
  full-graph bridges); §5 freezes the unmet-trigger register —
  completed.md #460
- [`mst_backbone_wiring.md`](graph/mst_backbone_wiring.md) — MST/MSF
  backbone wiring — `_print_mst_backbone()` advisory section in stats.py
  (whole-call timer per the proposal's rule; live: 19,051 nodes / 114
  components / 18,937 forest edges / weight 20,993.370 / 417 ms whole-call
  vs 5.1 ms scipy leg) + `make graph-mst` target; S3 gate registration
  deferred — completed.md #458
- [`maximum_bipartite_matching_wiring.md`](graph/maximum_bipartite_matching_wiring.md) —
  supplier→consumer matching wiring — `_print_supplier_matching()`
  advisory section in stats.py (timer "incl. load"; live: 6,083 × 8,733,
  matching 958 = 10.97% coverage, 920 ms incl. load) + `make
  graph-matching` target; the `max_matching_size` permutation-length
  quirk parked for a lane-2 algorithmic pass; S3 deferred —
  completed.md #459
- [`graph_analytics_integrity.md`](graph/graph_analytics_integrity.md) —
  served-metric integrity repair — `write_analytics(replace_population=)`
  (voterank + link_prediction + hypermmsbm reconcile on write; empty
  write never prunes); app.py voterank serve freshest-first; clustering
  AND wcc BelongsTo defaults widened onto `_centrality_edge_types` at
  dispatch level (1,209 rows/1 distinct → 19,051/1,287 distinct);
  live-vs-stored drift print per `--apply` (caught +11 stub residue —
  10 person stubs deleted, exchange-synced "Ashima" kept, rows pruned);
  `prune_analytics.py` sweep (dry-run default); 2 formula-debris
  entities deleted (68 edges cascaded); 3 PEP 758 excepts parenthesised;
  by-catch: coverage-ledger `amend` fingerprint restamp defect fixed +
  pinned — completed.md #456
- [`hgx_over_dyads.md`](graph/hgx_over_dyads.md) — dyads → hyperedges —
- [`star_hyperedge_consumer_wiring.md`](graph/star_hyperedge_consumer_wiring.md) — star-hyperedge consumers: k≥3 threshold actually applied to subsidiary/supply stars (386/683, delete-then-insert convergence), context-pack `_HYPER_FAMILIES` six-family lane, `--families` selector + `rederive-hyper` maint step (before snapshot/graph-rebuild), `make hyper-star-centrality` opt-in; S0 dyad audit corrected the rev-1 writer-bug claim (two-way emission is documented design) — completed.md #492
  hy-MMSBM zero-row-sum guard (110 nodes excluded live; store 0 NaN /
  1,102 rows / block-0 = 127 real vs 100 phantoms/302/1,210); `index`
  family registered + applied (57 hyperedges / 6,615 incidences);
  `group` widened filer-keyed per operator direction (498 RPT disclosure
  sets / 10,738 incidences; relationship case-fold 1,545 → 1,450 pairs,
  test-pinned; class-split labels = one-line flip if ever wanted);
  `subsidiary_of`/`supplier_to` DEFERRED; #451 motif NO-GO cause
  corrected (census visibility 24.0%, trigger 1 MET) — completed.md #457
- [`hgx_unlock_shelf_probe.md`](graph/hgx_unlock_shelf_probe.md) —
  probe the six D10-archive §4 trigger-gated HGX capabilities; probed
  and DEFERRED same day (2026-10-28): motifs census NO-GO (only
  trivial within-edge triple on every family, norm_delta 0.0 — no
  cross-edge 3-node overlap in the store), reducibility measured
  (editions 0.637@L3 vs non-edition families ~0.0 — validates the s=2
  s-walk default); items 3–6 stay consumer-gated; three entry-point
  corrections recorded — completed.md #451
- [`cosine_knn_production_integration.md`](graph/cosine_knn_production_integration.md) —
  wire the cosine_knn Rust backend into `query.py::similar_notes` +
  `app.py::_flat_knn_map`; benched and DEFERRED same day (2026-10-28):
  SQL 1.70 ms vs the plan's 1.7 s fetch+decode prerequisite; rust 1.37x
  numpy at N=17,550 (not the claimed 2–3x) — completed.md #450
- [`graph_relational_depth.md`](graph/graph_relational_depth.md) —
  relational depth overhaul, all seven slices executed same day
  (2026-10-25): R6 audit (customer_of falsified as a gap — the RPT sync
  orients both trade directions), R1 typed metapath `connect()`
  (strict-trust ownership, six families, deterministic min-claimant
  BFS, 1.8–9.2 ms warm), R6a subsidiary_of cure (guarded classifier
  ladder + backfill 10,752→7,407, eval gate ACCEPT + v5 rebaseline),
  R6b participation semantics (220 category-holder markers, 12
  clean-majority promotions into subsidiary_of with standing
  reconcile), R3 insight tables (ultimate_parent 23,697 /
  hidden_connections 1,898 at a ≥2-shared-intermediate floor /
  supply_chokepoints 6 / competitive_overlap 8,160; roster v6 +7
  questions, two gate shapes), R2 context_pack deep-relations cards
  (direct-sqlite read path, no v_* mirror), R5 hyper s-paths
  (`semantics="hyper"`, 14/14 live parity, HGX shelved), R4
  vault_scaling ladder rewrite (capability+p95 walls drive, counts are
  guardrails) — completed.md #441
- [`sql_rust_duckdb_items_2026_12_11.md`](database/sql_rust_duckdb_items_2026_12_11.md) — SQL / DuckDB read-path items: ten measured wins (watcher IN-list 1,071→50 ms, prune-audit 0.971→0.017 s, snapshot counts 0.268→0.017 s, stats scalars from an edge-centric kernel served from the stamp (cold route 9.0 s→0.19-0.37 s), positions SQL digest, row-shim bulk routes, kept C-series connection 283-352→49-99 ms, static_checks single walk, `ge_source_idx` 5.8×); each adopted only after measurement with exact parity, and the IN-list law re-measured with no new adoption — completed.md #618
- [`sql_read_path_followups_2026_12_12.md`](database/sql_read_path_followups_2026_12_12.md) — read-path follow-ups to #618: search array-form id fetch 1,717→445 ms, positions digest warm path 555→166 ms, orjson cloud body 145→19 ms, one research connection per request, memoized suggestions/stats headers 579→2.2 / 171→59 ms, integrity-leg raw tuples (check_integrity 10.0→4.4 s), `sql_ledger.py`, integrity-report auto-rotation 73.6→19.7 MB, budgets `integrity_check` 12.0→9.0 s + `route_graph_stats` 7.5→6.5 s (3 s figure deferred), derive_insights frontmatter parse memo — completed.md #619
- [`scale_ladder_2026_12_11.md`](graph/scale_ladder_2026_12_11.md) —
  Proactive k1..k16 wall census (k4 = the T1 definition): rebuild
  two-lane walls (noop linear 1.2→4.4 s; +1-entity full-closure
  10→42 s), 16-leg battery exponents + first-fail-k, BFS/layout/
  lookup/watcher probe waves; landed S1 ladder watch column
  (perf-runner footer), S2 stable `v_node` ids (`v_id_registry`;
  +1-entity applies 10→4.4 s / 14→6.5 s / 42→8.5 s, RSS −68 % at 16×),
  S3 HNSW-skip closed by S2's construction, S4 PPR lane budget
  5.0→16.0 s from per-call measurements (exponent ≈1.32, spsolve
  fill-in), S5 engine-aware layout ceilings (50k numpy / 150k rust),
  S6 no-CSR-promotion posture (exhaustion budget live-scale), S7
  heavy-leg postures — completed.md #617
- [`onager_vendored_source_build.md`](graph/onager_vendored_source_build.md) —
  onager reinstatement after the duckdb 2.0 removal: vendored source
  build of upstream v0.5.0 (the 2.0.0 port; submodule == v2.0.0 tag)
  via `vendor/onager/build.sh` → `models/onager/bin/`; connect-time
  `allow_unsigned_extensions` contract (duckdb 2.0 locks the setting);
  the decisive fix — `graph_fallbacks._dispatch` had zero callers, so
  `algorithms._extension_first` now routes ten families + LP
  extension-first (LP 6.15→2.88 s, route 4.98→2.79 s measured);
  v_centrality ten-table re-stamp; perf-report failure attribution
  (FAIL(budget|rc[, frag])); trust model = distribution-first with the
  CLI-managed `~/.duckdb` community install — completed.md #434
- [`hyper_link_prediction_d10.md`](graph/hyper_link_prediction_d10.md) —
  D10 hyper-native link prediction + the HGX unlock shelf: three
  star-native score lanes (jaccard, s-walk connectance s∈{2,3},
  stationary-π via RW_stationary_state) over prediction-grade families in
  `helpers/graph/hyper_predict.py`; eval bank (temporal split + holdout
  recall@k) in `helpers/bench/hyper_predict_bank.py`; event/jv/country
  stay opt-in; UI/API promotion D15-gated; unlock shelf (motifs,
  multi-order Laplacian, s-walk paths, RW density, community lanes,
  reducibility) recorded in pending.md with reopen triggers —
  completed.md #429
- [`merger_demerger_hyperedges.md`](graph/merger_demerger_hyperedges.md) —
  merger/demerger n-ary hyperedges — ternary M&A facts stop masquerading as
  `acquired` dyads: `hyperedge_types.py` registry (12 families, per-family
  role vocabulary, integrity-gated), `derive_merger_hyperedges.py` (dry-run
  default, converges, never mints entities), extractor routes `merged with` /
  `demerged from` / `formed through the merger of` to the review sidecar
  (never a dyad edge), triage `a[/merger|/demerger[/NAME]]` verbs journal
  structured members, eval gate `hyperedge_labels` shape + 2 question ids;
  first live sitting landed 5 hyperedges (LTM, Clix/LVB, Devyani/Sapphire,
  Bajel, Motherson Sumi Wiring) with 0 dyad rows; two apply-time bugs fixed
  with regression tests — completed.md #426
- [`triage_noise_gate_observability.md`](graph/triage_noise_gate_observability.md) —
  triage noise-gate observability — classify and count silent discards:
  `_noise_reason()` six-code split behind an unchanged `noise_target` bool,
  report-side discard histogram (sums to bucket total), unconditional
  `sidecar_skipped` aggregate, `--noise-tripwire PCT`; post-landing fix for
  the tripwire reading zero on every parallel run (worker `_SKIP_STATS`
  discarded on process exit; 1207-file run 0 → 79 counted, tripwire fires
  77.6% vs 40% threshold); G3→G5 relabel, dead `order` duplicate removed —
  completed.md #413
- [`scipy_csgraph_scale_lanes.md`](graph/scipy_csgraph_scale_lanes.md) — SciPy csgraph scale lanes — the consumer-gate on the csgraph-25 flipped to a scale gate (57,589 edges, all trials sub-10 ms): MST/MSF supply backbone (21,369 forest edges, 105 components, 2.9 ms), supplier bipartite matching (958/8,817 = 10.87% coverage — the Hall-failure surface as a concentration product), conditional optimal assignment (no full matching on invested_in; 82/84, Hall collision on 6 single-investor targets), A² candidate kernel (347,302 supplier-supplier 2-hop pairs, 5.7 ms, top pair Tata Communications/TCS at 81 shared consumers); structural_rank + reverse_cuthill_mckee parked with trial evidence; absorbs the deferred scipy_minimum_spanning_tree.md child — completed.md #393
- [`scipy_csgraph_scale_lane_status.md`](graph/scipy_csgraph_scale_lane_status.md) — A–E status close-out for the scale-lane items: T1 MST / T2 matching / T6 A² landed, T3 conditional partially landed (s3_assign_primary covering construction), T5 reverse_cuthill_mckee stays parked with measured grounds (COLAMD beats RCM on Katz fill-in); T4 structural_rank untouched — completed.md #608
- [`graph_reality_s9_closeout.md`](graph/graph_reality_s9_closeout.md) — S9 of #607: typed DATE for the parsed RPT source columns (0 period/key diffs pre/post, eval gate ACCEPT), full-universe hyper defaults per D21 (centralities 93 s / core-periphery 305 s defaulted, communities bounded — infeasible), Devyani/Sapphire merger date blocked (no NCLT date) — completed.md #609
- [`expanded_edge_followon.md`](graph/expanded_edge_followon.md) — follow-on to the expanded-edge trials: S1 16th family `promoter_coalition` + writer, S2 17th family `event_deal` + writer, S3 role census + gate SHAPE + canonical `group` role map, S4 `hyper_communities` default to `FULL_SOURCES` (T5 falsified the 601 s) — completed.md #610
- [`centrality_attribution_and_full_scale_hyper_communities.md`](graph/centrality_attribution_and_full_scale_hyper_communities.md) — S1–S5 executed (#612): all four attribution families (index/venue/country/cited_in) out of every dyadic centrality projection, index star dropped from the served closeness/harmonic lane (Spearman 0.816/0.838 reversal), contract widened to every projection node via `--grow` (24,375/metric) with the Wasserman–Faust closeness rescale, `replace_population` in the apply-all loop, quack-stop→stamp-centrality re-stamp sequence; S6 sparse HySC + S7 full-scale communities scope DEFERRED, measurements banked in `bench_data/hyper_communities_full_scale/`
- [`s3_sector_unlock.md`](graph/s3_sector_unlock.md) — S3 unlock via per-sector cuts — partition `invested_in` by target `sector_classification`, run assign-primary within each cut, union (live 84/84 assigned, 0 exclusions, 20 sectors; raw contrast 82/84 with 2 named Hall violators); `assign-primary-sector` CLI, read-only; same-day benefit-scheme counter-party veto in the vigil lane — completed.md #401
- [`co_mentioned_weights.md`](graph/co_mentioned_weights.md) — co_mentioned_in weight carry-through — derive-time pair counts as edge weights (count+1, the cited_in convention), backfill_weights idempotent; pagerank_weighted top-10 shifted (Infosys 5→10, Grasim 10→6); live range 2.0–6.0 — completed.md §G G4
- [`ppr_reprobe_economic.md`](graph/ppr_reprobe_economic.md) — PPR re-probe on the economic projection re-anchors the recorded blocker — hub contamination gone on the grown graph, localization is seed-dependent (not universally degenerate); lane stays DEFERRED pending a named consumer; scipy_personalized_pagerank.md §7 updated — completed.md §G G5
- [`l1_closeness_fold.md`](graph/l1_closeness_fold.md) — leaf-folded exact
  closeness/harmonic — 2-core BFS + analytic forest term; 84% of the graph is
  forest; audit 2026-10-15 fixed phantom-N normalization + sibling-via-root
  tree BFS, then exact on the FULL contract (closeness maxdiff=0, harmonic
  2.5e-11), 1.61x faster end-to-end jobs=1 (the earlier 5.34x was a
  phase-vs-phase comparison) — completed.md §L L1c
- [`csr_freshness_lane.md`](graph/csr_freshness_lane.md) — CSR fast-lane freshness — `make csr` / `make csr-check` / `make csr-rebuild` + `csr.py --check` (manifest gen vs live gen, exit 1 on stale) wired into the advisory gate; substrate rebuilt gen 373511 → 414554 (`fresh=True`, ~1 ms vs 477 ms fallback) — completed.md #354

- [`graph_rebuild_fast_path.md`](graph/graph_rebuild_fast_path.md) —
  graph rebuild fast path — per-input fingerprints (`fp:*` in
  `_build_meta`) + copy-then-patch rebuild (no-op 1.11 s vs 3.51 s
  fresh), rebuild-on-apply + stale fail-fast, single-scan
  `_edge_resolved` fold (parity 31/31 tables at live scale), centrality
  + `_cli` splits (zero C901 masks) — completed.md #347

- [`search_enablers.md`](graph/search_enablers.md) —
  search enablers — evidence lanes for triage escalation: zero-key Bing/Google
  News RSS primary, DDG/Bing html demoted to relevance+host-gated fallback,
  Brave API backup only, NEW `_fetch_page_text` direct-fetch layer (r.jina.ai
  demoted after blanket 403s), verbatim-in-evidence quote gate; acceptance on
  the frozen eval-v3 set — floors held exactly (37/37, 55/56), the TCS–MHP row
  flipped unaided (False 0.7 → True 0.95 with a verified quote + lane URL),
  Q1 48 → 51 all truth-correcting — completed.md #344

- [`triage_preannotation_escalation.md`](graph/triage_preannotation_escalation.md) —
  pre-annotation + retrieval escalation for the relations triage queue — glm-5.3
  batch two-question pre-annotation with context, batched evidence escalation for
  low-confidence rows (eval-v3 floors held: 37/37, Q2 55/56, TCS–MHP flipped with
  quoted evidence); closed with the live-queue dry-run over producer-hygiene rows
  and zero-orphan decision carry across the canonical-id re-key — completed.md #342

- [`preannotate_escalation_logic_flaws.md`](graph/preannotate_escalation_logic_flaws.md) —
  escalation judgment-flaw repairs (initials domain gate, fresh-flag routing,
  timeless-cache stamps, Q2 re-judge on flips, survivor-unknowns, honesty tail;
  eval-v3 floors re-held 37/37 + Q2 54/56) — completed.md #350

- [`extract_target_binding.md`](graph/extract_target_binding.md) —
  extract_relations `acquired from|by` target binding — breadcrumb headline
  (`**MHP acquired from Porsche:**`) bound the prior owner as target; the fix
  binds the pre-verb object as forward when it is not the section company, gated
  to `acquired`-anchored matches after live-verifying demerged/merged collateral,
  plus the `mhp` exact-name noise-gate exemption (the corrected row was dying
  before reaching the queue); gate key 59 items, non-noise recall 1.0 —
  completed.md #343

- [`derive_insights_apply_gate.md`](graph/derive_insights_apply_gate.md) — derive_insights apply-gate — deterministic duplicate-fact collapse, full-sentence skip guard, decision briefs, `--stale-only` two-pass, key pin; in-arc defects landed: S2 vault bug (`findata/findata/...` resolution → live gate 0/4302 rows), non-hermetic S3/S4 fixtures, first-pass non-idempotency documented — completed.md #339

- [`near_duplicate_gemm_rework_record.md`](graph/near_duplicate_gemm_rework_record.md) —
  near-duplicate GEMM rework record — the 2026-09-26 SQL→GEMM rework's measurement,
  exactness argument (`sim = 1 − d²/2` = cosine on unit-norm rows, the
  `(dist, path_a, path_b)` triple-key tie order) and accumulation-order dependency
  pulled out of a query.py comment into a durable record; TestNearDuplicateNumerics
  pins collapse determinism with a 1e16-absorption order witness (RED under
  within-path reversal), cross-path interleaving free, the identity on a controlled
  pair; post-split sweep prunes 188→2,342, peak pinned 400 — completed.md #329
- [`graph_rebuild_scaling_probe.md`](graph/graph_rebuild_scaling_probe.md) — Graph rebuild scaling probe — **executed 2026-10-01** (filed, deferred, executed same day): `tests/bench_rebuild_scale.py` lands as a sibling to the existing `tests/bench_scale_bfs.py` and times the *shipping* `query.connect(rebuild=True)` path; measured T(R) ≈ 1.47 s + 2.52 µs·R with T1 = 3.99 s and T2 = 28.08 s, ~82% of the intercept fixed, 5 s crossed at R ≈ 1.40 M = 12.2× live = **T1, not T2**; corrects the record twice over (the ladder rewrite already existed since #204 Phase 0, and its `--degree` default 22 is ~8.4× the measured 2.61 directed rows/node); first-pass evidence under [`graph/evidence/p22/`](graph/evidence/p22/README.md) — completed.md #325

- [`vigil_symmetric_emission_precision.md`](graph/vigil_symmetric_emission_precision.md) —
  VIGIL same-ref mutual pairs cut deterministically: 37 same-ref
  subsidiary_of cycles (all one-filer sub_fwd+sub_rev, 15 rule-order
  artifacts) and 91 cross-period supplier aggregates removed; 4,367 legit
  same-period two-way pairs kept; classify-mirror pinned vs SQL; eval gate
  ACCEPT (164 q) then canonical apply — cycles 37→0, cross-ref untouched —
  completed.md #320
- [`duckdb_concurrency_model_correction.md`](graph/duckdb_concurrency_model_correction.md) — DuckDB concurrency model correction — the `connect()` docstring's "readers never contend with a writer" clause measured false on duckdb 1.5.6 (an RW holder excludes EVERY opener); five-row matrix inline, both conflict directions pinned by cross-process negative tests with A/B controls, and the 37-coordinated / 24-uncoordinated read-only caller audit recorded — completed.md #314
- [`graph_analytics_staleness_comparison.md`](graph/graph_analytics_staleness_comparison.md) — graph_analytics staleness as timestamps — the stats freshness banner's raw string compare across the utc_now/ISO-T shape split decided at index 10 on same-date ties (fresh reported STALE); now `MAX(julianday(col))` both sides in `_staleness_verdict()` with an INDETERMINATE guard; 129 legacy ISO rows left in place; same-day collision test mutation-checked — completed.md #316
- [`hgx_first_scaling.md`](graph/hgx_first_scaling.md) — HGX-first scaling — h_edge/h_incidence cache (schema 15, TIER2 12), incidence-native stats section + co-membership suggestions + hyper API, S3 longest_chains cap 3000 (stride-sampled lower bounds) — D4 absorbed, igraph retired per D16 — completed.md #241
- [`rust_cosine_knn_port.md`](graph/rust_cosine_knn_port.md) —
  script_search vector leg off the row-by-row pure-Python loop (33.3
  ms/query at 705×512) onto a venv-local rust abi3 kernel behind the
  SCRIPT_KNN selector (auto → rust-if-importable → numpy → pure;
  measured 1.12 ms = 892 q/s, 30×; 5k×384 numpy-wins caveat + override
  pinned), raw-blob np.frombuffer fast path, zero-copy numpy 0.22
  arrays, 9-test three-backend parity; eval-bank intent floor
  re-baselined 0.94 → 0.93 on corpus growth 548→705 (proven not-code) —
  completed.md #440
- [`graph_enhancement_roadmap.md`](graph/graph_enhancement_roadmap.md) —
  umbrella sequencing of the post-2.0 now-list: A′ served-mode C-series
  reads LANDED (materialised e_* over the open_read_only funnel — wire
  attach under quack; co_mention re-based to orientation-free
  participation counts after the parity study caught the stored-
  orientation + name-resolution-loss bugs), HGX community shelf evaluated
  stay-gated (MMSBM unchallenged; core_periphery orthogonal-consumerless;
  hyperlink degenerate; HySC/MT dep-walled on sklearn), + the
  authoritative NOT-now trigger register (T1 CSR/ART, T2 Mojo BFS, cosine
  kernel promotion, onager-extension on-ramp) — completed.md #439
- [`longest_chains_cap_policy.md`](graph/longest_chains_cap_policy.md) — the
  silent exact→sampled crossover recorded (universe 20,044 vs the
  accepted-at-1,722 cap); cap raised 3000 → 6000 on a live measurement
  (36.1 s / 2.9 GB sampled) via `stats.CHAIN_CAP`; cap-crossing tripwire
  in graph_scale_watch (SAMPLED advisory, exit 0) so no future crossover
  is silent — completed.md #417
- [`graph_analytics_contract.md`](graph/graph_analytics_contract.md) — the
  served-universe contract table (schema v14): breaks the loop where the
  routed centralities derived their served universe from the
  `graph_analytics` rows they write (frozen 1,732-name top-N union, 8.6%
  of the 20,044-node universe); seeded 1,732 × 3 metrics with FK cascade
  + order pinning, legacy self-read fallback for unseeded/restored
  stores, L1B inline copy collapsed onto the shared reader —
  byte-identical parity verified live; S2 grow path open — completed.md #416

- [`graph_algos.md`](graph/graph_algos.md) — Proposal: Expand graph-algorithm coverage via Onager — link prediction, graph metrics, and additional centralities — completed.md #94, #95, #96
- [`graph_improvs.md`](graph/graph_improvs.md) — Graph Algorithm Improvements — coverage gaps & DuckDB extension surface
- [`graph_pending.md`](graph/graph_pending.md) — Graph Pending Items — Deferred (P2.2, P3.2, P3.3)
- [`duckpgq_retirement.md`](graph/duckpgq_retirement.md) — Proposal: Retire duckpgq — consolidate on Onager + plain SQL — completed.md #91, #92
- [`networkx_duckpgq_gap_plan.md`](graph/networkx_duckpgq_gap_plan.md) — NETWORKX -> DUCKPGQ GAP ANALYSIS & DEPENDENCY PLAN
- [`hierarchy_design_roadmap.md`](graph/hierarchy_design_roadmap.md) — Hierarchy Design Roadmap — enriching the notes ↔ DB ↔ graph knowledge model
- [`hybrid_graph_onager_igraph.md`](graph/hybrid_graph_onager_igraph.md) — Proposal: hybrid graph compute — Onager default + igraph second engine (bridge ROUTING: Leiden, weighted centralities/paths, maxflow/mincut, louvain-compare; seeded Leiden, dry-run default, `--apply` via write_analytics); S1–S7 landed pilot-gated, integration DEFERRED (D15 — EasyGraph C++ re-test closed the engine question: NO Easy-Graph) — completed.md #230
- [`person_resolver_lane.md`](graph/person_resolver_lane.md) — Person/HUF/trust resolver, SHP category normalization, artifact skipping, and management-change audit 5→3; S4 holder-change machinery remains trigger-gated — completed.md #293
- [`person_name_dedup.md`](graph/person_name_dedup.md) — Person-name dedup: legal-line identity model (HUF boundary), 24 within-line fold clusters applied, 4 company-shaped clusters routed back to the company arc, person fold registry wired into the SHP resolver, `make person-census` gate — completed.md #399
- [`entity_name_dedup.md`](graph/entity_name_dedup.md) — Company-name dedup: one canonical name per real-world entity across `graph_edges` — 1,656 variants folded + 257 rows re-pointed + 1,809 collision/self-loop consolidations (entities 26,162→24,506), resolve-before-insert at the vigil boundary, `make dup-census` gate (baseline 0); company markers veto the person shape (2026-10-16 operator ruling: the 4 person-census clusters were unlisted subsidiaries, re-merged here) — completed.md #398
- [`entity_identity_home.md`](graph/entity_identity_home.md) — Entity identity home: one name-normalisation home (`helpers/core/entity_identity.py`) — five drifted normalisers merged, tier model (exact-key identity vs fuzzy scoring), `registry_index`/`fold_registry` lookup structures, resolver hot path re-pointed — completed.md #398
- [`fold_ledger_durability.md`](graph/fold_ledger_durability.md) — Fold ledger durability: append-only `findata/Misc/_*_fold_ledger.jsonl` so a signed fold survives the re-plan that empties the merge-plan artifact (`fold_registry entries: 0` vs `registry_index 24,832` post-merge); `apply_plan` extends (idempotent, verbatim variants), `fold_registry`/`person_fold_registry` union ledger ∪ plan; behaviour-neutral (3→3 person, 0→0 company, no eval gate); the 82 pre-ledger company folds are un-backfillable but same-`name_key` by construction so `registry_index` still resolves them; person ledger seeded 3 rows — completed.md #402
- [`d14_stub_ticker_and_industry_convergence.md`](graph/d14_stub_ticker_and_industry_convergence.md) — D14 stub convergence: S1 EXECUTED (scrip-code ticker repair — 3,678/4,159 = 88.4% via search + hardened identity guard + kite direct-probe; `ticker_hygiene.py` chain-wired fetch/apply; tier-2 BSE PeerSmartSearch 403-blocked here); S2 (`converge_industry` from `exchange_listings.industry`) + S3 (`&amp;` unescape) DEFERRED; rename tail → entity_rename_pass proposal — completed.md #404. **2026-12-08 §7 follow-up (#613):** the D19 re-mint guard hardened — `listed_carrier` ISIN-first + ticker-base in `exchange_sync.py`, the RPT ladder consults the fold ledger by display form (`related_party_sync.py:768`), PCBL variants registered in `_name_fold_ledger.jsonl` + `entity_identifiers` aliases
- [`entity_rename_pass.md`](graph/entity_rename_pass.md) — Entity rename pass: quarterly rename convergence from `ticker_hygiene` `## renames` evidence → operator-signed `rename_entity` executions → re-tier convergence; first pass 41 renames (store-convention names per the entities CHECK), rename_entity fileless-stub fix, 3 OCR rows to the alias lane, 1 UNIQUE-collision rejected; scrip tail 481 → 380 — completed.md #405
- [`recompute_graph_parallel_fanout.md`](graph/recompute_graph_parallel_fanout.md) — Parallel recompute-graph fan-out — common ForkPool with async heavy lanes, Arrow/zstd link artifact, and four-worker Makefile wiring; two maint-full runs passed 27/27 — completed.md #295
- [`csr_substrate.md`](graph/csr_substrate.md) — CSR substrate + Mojo BFS — T1 unlocked early (build-early aim): deterministic int32 CSR (0.17 s build, generation-gated), Beamer Mojo BFS (2.7-3× long-hop), shortest_path CSR lane promotion — completed.md #301. **Promotion figure corrected 2026-09-28** (inert gate + kernel-only number): integrated **42-44× at 1 hop, ~5× at 2 hops, ~2× cold** — see §2.1
- [`csr_lane_remediation.md`](graph/csr_lane_remediation.md) — CSR shortest_path lane remediation — the promotion's `edge_label is None` gate is now actually met: both production callers pass it explicitly (API route + a new CLI `--edge-label` defaulting to `None`); module-side load/pos cache keyed on the connection generation with a freshness rule matching `load()`; `src == dst` parity with SQL; near-dup bound pinned by sort/truncate rather than observed after the fact — completed.md #309
- [`derive_insights_render_hygiene.md`](graph/derive_insights_render_hygiene.md) — derive_insights render hygiene — section markers deduped per distinct heading, `#`-lead paraphrases stripped; 275-note apply net −1,196 lines, corpus render 0 bleed/0 repeats — completed.md #298
- [`layout_anchored_lift.md`](graph/layout_anchored_lift.md) — Layout anchored lift — sampled-anchor FA2 (`fa2-anchored-numpy`, M=1024, per-iteration seeded resampling) lifts the positions ceiling 8,000 → 50,000; live 22,054-node solve 80.9 s (was ~73 min projected / 503); fixed-anchor co-location defect found + fixed; operator visual shakedown PASSED — completed.md #299
- [`scipy_exact_universe.md`](graph/scipy_exact_universe.md) — Scipy exact universe — all-roots exact chains (119-133 s, diameter 13 confirmed, 621 d=13 pairs), structure scalars (9/5/4.046, 36-42 s, 0.09 GB), full-walk WF centralities (38.8 s); S6 default-serving per the switching policy D18 — all-universe tables stamp by default, wall 2.75 s → 27.5 s; shard-diagonal defect caught by job-count invariance — completed.md #300
- [`easygraph_cpp_readoption.md`](graph/easygraph_cpp_readoption.md) — Proposal: EasyGraph C++ re-adoption — build unlocked on 3.11/3.14 (pybind11 branch, setuptools shim), cpp pagerank/louvain fast + best-Q but adoption DEFERRED: betweenness overflow 378/1648 reproduced on both interpreters, closeness/eigenvector ignore weight, no Leiden/flow-cut, parallel-edge collapse; R1–R4 revival triggers + full run log appendix — completed.md #231
- [`graph_perf_l1_bfs_scale.md`](graph/graph_perf_l1_bfs_scale.md) — Proposal: graph perf L1 at VIGIL scale (restricted-source scipy route, 2-core fold, SQL 2-hop pruning, snapshot ephemerality, re-baselined budgets) — all legs green, completed.md #277
- [`scipy_graph_bridge.md`](graph/scipy_graph_bridge.md) — Proposal: scipy graph bridge umbrella (S1 dijkstra lane shipped; S2 Katz+eigsh implemented; S3/S4 children deferred; §7 surface accounting) — completed.md #278
- [`scipy_routing_dispatch.md`](graph/scipy_routing_dispatch.md) — Proposal: ROUTING dispatch (S1+S3 flips, five-route program, pref-attach heap, stamp diet, destructive preambles; convention fork pending) — completed.md #279
- [`scipy_all_pair_reuse.md`](graph/scipy_all_pair_reuse.md) — Proposal: reuse one SciPy dijkstra pass across routed closeness/harmonic metrics in `--all` (14.16 s → 7.26 s; invocation-scoped, ROUTING-gated) — completed.md #283
- [`qa_live_test_isolation.md`](graph/qa_live_test_isolation.md) — Proposal: restore QA critical path by moving live parity checks to advisory and isolating the synthetic `--all` test from routed live lanes — completed.md #284
- [`scipy_katz_exact_solve.md`](graph/scipy_katz_exact_solve.md) — Proposal: Katz exact-solve lane (unweighted finding, admissibility guard, star demo, live parity) — completed.md #280
- [`scipy_eigenvector_eigsh.md`](graph/scipy_eigenvector_eigsh.md) — Proposal: eigsh robustness lane (P100 case, star correction, live agreement) — completed.md #281
- [`scipy_st_lanes_routing_switch.md`](graph/scipy_st_lanes_routing_switch.md) — Proposal: SciPy Yen / max-flow opt-in lanes behind the ROUTING switch with wall-clock budget guards; CLI and projection coverage — completed.md #287
- [`scipy_personalized_pagerank.md`](graph/scipy_personalized_pagerank.md) — Proposal: scipy exact-solve personalized PageRank (S2 child) — filed DEFERRED: no consumer, revisit if it becomes a must — completed.md #272
- [`scipy_maximum_flow.md`](graph/scipy_maximum_flow.md) — Proposal: scipy Dinic max-flow + min-cut listing (S3 child) — filed DEFERRED: no s-t question ordered — completed.md #273
- [`scipy_minimum_spanning_tree.md`](graph/scipy_minimum_spanning_tree.md) — Proposal: scipy MST over weighted CSR (S3 child) — filed DEFERRED: need still deferred — completed.md #274
- [`scipy_yen_k_shortest.md`](graph/scipy_yen_k_shortest.md) — Proposal: scipy Yen K-shortest paths (S3 child) — filed DEFERRED: no consumer yet — completed.md #275
- [`scipy_link_prediction_kernel.md`](graph/scipy_link_prediction_kernel.md) — Proposal: scipy sparse A² link-prediction kernel (S4 child) — filed DEFERRED: SQL L1c delivered exact at 0.65 s — completed.md #276
- [`hypergraph_incidence_hyx.md`](graph/hypergraph_incidence_hyx.md) — Proposal: hypergraph incidence layer — hyper_edges/hyper_incidences star store + derive_hyperedges backfill + HypergraphX compute lanes (hy-MMSBM overlapping communities, higher-order centralities, HIF/Arrow data standard); S0–S21 executed 2026-09-13/14 incl. S9 counterparty FK, S17 taxonomy +22 sub_sectors, S21 quotes attribution; capture-gap ledger deferred inside — completed.md #233
- [`pending_relations_triage.md`](graph/pending_relations_triage.md) — Proposal: Pending-relations triage (`triage_pending_relations`) — enclose the recurring queue workflow — completed.md #155
- [`suggested_relations_accept.md`](graph/suggested_relations_accept.md) — Proposal: Accept path for pending relations — `accept:<edge_type>[:<target>]` writes suggested + known-target rows to graph_edges — completed.md #169
- [`vault_scaling.md`](graph/vault_scaling.md) — Proposal: Vault scaling to 100M doubled rows — tiered trigger ladder (T1 CSR / T2 rebuild+Mojo BFS / T3 validation), Phase A corpus, Phase C similarity; Phase 0 executed (tier tripwire advisory + in-repo BFS scale ladder), Phases A–C trigger-gated with the tripwire watching — completed.md #204
- [`derive_insights_perf.md`](graph/derive_insights_perf.md) — Proposal: derive_insights regex hoisting + get_tickers decode-once company_embeddings (numba evaluated and rejected) — both slices executed — completed.md #208
- [`scan_render_vss_microperf.md`](graph/scan_render_vss_microperf.md) — Proposal: scan/render/VSS micro-perf — C-count line numbers, one frontmatter parse per note, fetch-once VSS run index — all three slices executed — completed.md #211
- [`get_ticker_fixes.md`](graph/get_ticker_fixes.md) — Proposal: per-property Yahoo guards, deprecated endpoint replacements (Net Income derivation, mutualfund_holders), dividends + splits capture — executed — completed.md #212
- [`derive_render_shared_note_grouping.md`](graph/derive_render_shared_note_grouping.md) — Proposal: derive render pass — group shared-note buckets + per-note block plan (Quotes catch-all 3× regression fix), VSS query-core consolidation; honest --corpus parity + churn counters folded in — completed.md #214
- [`quote_capture_coverage.md`](graph/quote_capture_coverage.md) — Proposal: quote capture coverage — close every markdown-to-notes drop (audit 34% → 99% target): quote_coverage_audit tripwire, bracket-marker/resolver/walker fixes, Quotes catch-all super-sector, triage-quotes worklist, 751-note bulk update — completed.md #215
- [`word_overlap_alias_guard.md`](graph/word_overlap_alias_guard.md) — Proposal: Triage hygiene: word-overlap alias guard + discard-persistence noise gate — completed.md #218
- [`country_layer_institution_lanes.md`](graph/country_layer_institution_lanes.md) — Proposal: Country layer + institution counterparties — listed_in edges from exchange tickers, geography tag/frontmatter convergence (947-note apply, A3 whitelist activation), RBI/SEBI institution entities + rated_by/regulated_by/approved_by/penalized_by lanes — completed.md #219
- [`graph_db_optimization.md`](graph/graph_db_optimization.md) — Proposal: Graph perf — Onager round-trip consolidation + result caches (closeness result cache, graph_metrics connectivity short-circuit, with_onager_connection batch context; all three issues incl. the `_splice_sources` warm-memo wrap-up) — completed.md #222
- [`hybrid_derive_graph_microperf.md`](graph/hybrid_derive_graph_microperf.md) — Proposal: residual CPU hotpaths — derive --corpus lanes (events/co_mentions/cited_in) + maint threading, co_mentions pass fusion, Quotes.md 64KB frontmatter cap; S1 deferred, S3 no-op with evidence — completed.md #228
- [`group_dyad_wave2.md`](graph/group_dyad_wave2.md) — Wave-2 extraction from the triaged same_group dyads: S1 PSU/state catalog (`psu_dyad_pass.py`, 26 labels / 419 members, central/state/borderline); S2 JV census (`jv_dyad_census.py` — 208 JV-shaped entities, 1,507 live `jv_with` edges in graph_edges — NOT hyper_edges; anchors AWL 29 / RENUKA 10); S3 residual MNC arms probe (`mnc_arm_probe.py`) — ZFCV already-homed in `vigil:rpt:ZFCVINDIA` (56 members, dynad pass keyed wrong ticker), ASTRAZENEC/NOVARTIS/ABBOTINDIA documented absence (appended mnc_arm_lane.md §5); S4 index-label hygiene verified (NIFTY 500 ≡ Nifty500 Multicap 499/1.0, finding only) — catalog-only default, no seeds/gate pins; 14/14 tests — completed.md #521
- [`rust_kernel_expansion_derive_insights_ipc.md`](graph/rust_kernel_expansion_derive_insights_ipc.md) — Rust kernel expansion (S6 scratch-reuse stamp ~6–7% faster NOT as filed, S7 caller-copy premise corrected to 0.000 ms and landed as `kernel_csr_arrays()`; §6 same-day trials: S4 articulation PASS, S1 matrix-cache CONFIRMED, S2 PPR seed-dependence CONFIRMED, S5 PARTIAL) + derive_insights IPC/YAML wall — executed-partial — completed.md #522
- [`graph_kernels_ppr_lane.md`](graph/graph_kernels_ppr_lane.md) — First-party PPR kernel wired kernel-first into `personalized_pagerank_scores` (parity 1.69e-13, 10.3×/seed live; spsolve fill-in-blowup finding on unstructured graphs) + batch (16.7 ms/seed), set-teleport (50 ms note-style), α-curve, pair-asymmetry (TCS 90.7×) surfaces; cross-sector signal history verdict recorded (§6: composition lives above the solve engine) — completed.md #523 (+ Q3 edge-type attribution harness `ppr_edge_attribution.py`, 2026-11-14)
- [`rust_betweenness_kernel.md`](graph/rust_betweenness_kernel.md) — Rust/PyO3 Brandes fold for the L1b betweenness lane: `brandes_fold_sources` returns the three accumulators (U/TU/KK) for a batched source set, level-synchronous core BFS + O(visited) scratch reset, rayon in 256-source chunks; default-on `L1B_RUST` (unset = kernel, `=0` opts out, `=1` fails loud); 51.8 s → 3.9 s at jobs=1 (**13.3×**), parity 4.6e-13 max relative, textbook-Brandes proptest + `tests/test_l1_kernel_parity.py` + `l1_kernels` perf leg — completed.md #538
- [`rust_closeness_kernel.md`](graph/rust_closeness_kernel.md) — Rust/PyO3 batched core-BFS for the L1c closeness/harmonic lane: `core_bfs_sources_batch` returns a `sources × n` int32 distance matrix (`-1` unreachable); `_scores_chunk` restructured to classify-then-score so every needed root goes through one call, `_SOURCE_BATCH = 256` caps peak memory; default-on `L1C_RUST`; 7.44 s → 3.07 s at jobs=1 (**2.42×**), scores BIT-IDENTICAL at both job counts, exact-equality proptest + new `l1_closeness_compute` parity fixture — completed.md #539
- [`rust_simd_cosine_hop_histogram.md`](graph/rust_simd_cosine_hop_histogram.md) — S1 fused per-row cosine kernel in `cosine_knn` (dot + row-norm in one AVX2+FMA sweep, runtime-selected; prod 717×512 0.826 → 0.442 ms = 1.87× vs scalar, scale shapes 4.9×, ratios 0.84–0.96 of BLAS = parity, `MIN_SCALE_VS_NUMPY` re-pinned 0.14 → 0.70) + S2 pure-Rust hop-histogram lane (`graph_kernels.hop_hist_sources`, histogram folded into the BFS, exact integers, `SB_RUST` selector) for the all-universe stamp pass (32.91 → 3.32 s, 9.91×) + S4 kernel-routed contract closeness/harmonic (7.54 → 0.56 s, 13.4×, closeness bit-identical) + S5 PPR attribution Python pass (one-fetch projection family, byte-exact, run() 6.09 → 2.3 s); S3 `similar_notes` port parked on #450 — completed.md #572

- [`jv_promoter_capture_upgrade.md`](graph/jv_promoter_capture_upgrade.md) — Proposal: JV venture + promoter-group capture upgrade — name-before-marker venture patterns + cross-note group accumulation in `extract_relations.py` (D5+D6 capture arc, no schema change); triage ledger: 30 low-attribution edges removed, 17 real company-note edges kept, post-triage jv_with 69 / same_group 34 — completed.md #237
- [`company_subsector_authored_lane.md`](graph/company_subsector_authored_lane.md) — Proposal: company sub_sector authored lane — optional `subsector:` YAML with canonical precedence in `derive_hyperedges.py` + `sync_tags.py` entity_tags mirror (D7, no schema change); S4 no-op proof at 0 authored values (55 hyperedges / 600 members unchanged); adoption via `findata/Misc/subsector_worklist.json` — completed.md #238
- [`hyper_lane_wiring.md`](graph/hyper_lane_wiring.md) — Proposal: HGX lane wiring — hyper compute into make/maint (skip-hardening + zero-churn write-path pins, `make recompute-hyper`, maint-full TIER2 hyper steps 9→11, doc truth); §5 D-ledger closed (D1–D19 executed or operator-closed; D4/D10 deferrals → `../pending.md`; D11 residue = 16 taxonomy buckets) — completed.md #239
- [`live_inv_longest_chains.md`](graph/live_inv_longest_chains.md) — Proposal: live-invariants longest_chains edge-touched universe — dense n^2 distance matrices over ALL entities carried 5,026 zero-edge D19 stubs (16x cells); universe now = graph_edge-touched entities (6,748 -> 1,722; render 139.5s -> 13.6s) + xdist render dedup + the 036f532a embed-GC test re-pin; S3 superseded by live `hgx_first_scaling.md` — completed.md #240
- [`graph_centrality_index_noise.md`](graph/graph_centrality_index_noise.md) — Proposal: Graph centrality index-noise — `listed_on_index` excluded from the ten Onager structural projections (nine centralities + louvain) on the DB path; index hubs ranked betweenness #2 / collapsed the SME roster into one 495-member community; findings recap incl. link-prediction membership veto + phantom-rebuild poison fix context — completed.md #254
- [`index_membership_fill.md`](graph/index_membership_fill.md) — Proposal: Index-membership fill — NSE constituents into `sources.duckdb::index_constituents` (append-only, `(index_name, symbol, as_of)`), then fileless `index` entities + dyadic `listed_on_index` edges + converged `sector_classification`, then graph cache v16 (`v_index`/`e_listed_on_index`); Wave 1 broad-based + sectoral = 57 indices / 6,615 edges, hyperedges deferred — completed.md #253
- [`subsector_authoring_pass.md`](graph/subsector_authoring_pass.md) — Proposal: Sub-sector authoring pass — the 16 parked worklist buckets resolved via 8 `SUB_SECTOR_ALIASES` additions (incl. the Gaming leaf under Media_Entertainment) + per-note authored `subsector:` on 81 company notes (surgical writer `author_subsector.py`); OKF schema gains the `subsector` property (S0); D7 convergence prune drops stale incidences on relabel; eval gate ACCEPT (164 questions, Gaming declared type-sub-sector); archival verification: zero open members across all residual labels — completed.md #258
- [`graph_centrality_persistent_cache.md`](graph/graph_centrality_persistent_cache.md) — Proposal: Persistent per-generation centrality cache — ten `v_centrality_*` score tables stamped into `graph.duckdb` at rebuild (schema 17, `_EXTRA_MATERIALIZED` registration, VoteRank rank-flattened, louvain modularity in `_build_meta`); readers serve non-empty tables else compute; `--compute` CLI flag + perf-leg wiring keep budgets on the compute path; Arrow-CTAS stamping after the ~4ms/row executemany WAL finding (60s → ~3.3s stamp); warm CLI reads 0.35–0.45s — completed.md #259
- [`note_knn_distance_ranking.md`](graph/note_knn_distance_ranking.md) — Proposal: note-KNN distance ranking — cosine→l2 swap at all six `query.py` KNN sites after the HNSW trial (unit-norm invariant, scores returned as cosine via `1 − d²/2`); per-path section semantics (`_note_ref_vector` renormalized-mean reference), near-duplicate 43M→0.7M pairs, 11× claim corrected to ~1.2–1.3×; HNSW declined (recall 35–57%, +75% disk) — completed.md #266
- [`pagerank_graph_enhancements.md`](graph/pagerank_graph_enhancements.md) — Proposal: PageRank graph enhancements — S1 economic projection (ECONOMIC_EDGE_TYPES, query.pagerank default; 0/10 top-10 overlap vs membership view), S2 weight carry-through re-scoped to onager's native weight consumption (weighted switch; distinct pagerank_weighted metric; cited_in n_quotes+1 backfill), S3 temporal backfill (listed_on_index valid_from 6,615/6,615 + as-of filter) — completed.md #270
- [`centrality_rebuild_contract.md`](graph/centrality_rebuild_contract.md) — Proposal: Centrality rebuild contract — rebuild data-only (369.9s → 3.19s; 99.5% was the BFS-family stamp), ten v_centrality_* dropped at rebuild with readers falling back to live compute; explicit stamp lane stamp_centrality_cache() / make stamp-centrality / maint step 3b (5m59s at scale, warm reads 0.017s); stamp-vs-rebuild swap race found and guarded (inode check + retry) — completed.md #271
- [`graph_read_path_consolidation.md`](graph/graph_read_path_consolidation.md) — Proposal: Graph read-path consolidation — the three C-series read paths (co_mention_top / cross_sector_bridges / edges_by_year) moved off raw `graph_edges` onto hyper-backed DuckDB session projections; _resolve_edges re-cut for DuckDB 2.0 (both INSERT and multi-arm UNION CTAS forms throw on streaming scans); cross_sector_bridges resolves sectors hyper-backed so dual membership is query-visible (Kuantum Papers → Agriculture AND Packaging); per-edge-type CSPE row pins + dual-membership fixture; eval gate ACCEPT 166q/0 reasons, store sha256 unchanged — completed.md #438
- [`mojo_trail_bfs_batch_taskgroup.md`](graph/mojo_trail_bfs_batch_taskgroup.md) — Batched + TaskGroup Mojo bipartite BFS — the 2026-11-18 trial proved the kernel ~9–10× scipy once all sources run in one process (the shipped per-source wiring threw the win away); S1/S2 batched bin + TaskGroup fan-out (live 18.65→13.93 ms w1→w4, parity 20/20), S3 opt-in `MOJO_TRAIL_BATCH=1` lane with Rust left default (operator m01231), S4 survey ranked the no-Rust-kernel lanes that fed #535/#536 — completed.md #534
- [`mojo_a2_kernel_scaling.md`](graph/mojo_a2_kernel_scaling.md) — A² supplier-peer kernel — Mojo scaling spike exact and growing (12.6×→156× by n=4k) but the cutover debate (m01394) ended numpy-first: latent int8 overflow fixed in `a2_candidates.py:71` + sparse int32 argpartition/lexsort, live 4.3 s → 16.9 ms (~250×), exact parity; Mojo kernel stays a parked fallback, not wired — completed.md #535
- [`mojo_hyper_motifs_null_scaling.md`](graph/mojo_hyper_motifs_null_scaling.md) — Hyperedge motif configuration-null — Mojo spike 3.8×→10.2× by R=100 (parity exact); opt-in `MOTIF_NULL_MOJO` lane in `hyper_motifs.py` with exact node-major stub ordering + compounding shuffle parity trick (first edge-major attempt mismatched by 50–150), default untouched, promotion deferred — completed.md #536

## database/ — Databases — DuckDB/SQLite engine and SQL query improvements

- [`materialized_note_embedding_matrix_2027_01_01.md`](database/materialized_note_embedding_matrix_2027_01_01.md) —
  materialized note-embedding matrix lane: `note_ranges` grouping metadata
  over the 19,601-section / 1,437-note `embed_matrix.f32`, best-section
  candidate scoring + renormalized-mean reference, section-count staleness
  gate with SQL fallback, default flipped to the matrix (`NOTE_KNN=sql`
  forces SQL), live wire A/B 105.2→41.9 ms and 85.4→20.8 ms, parity 1.29e-7;
  Rust NO-GO — completed.md #633
- [`range_4b6f5091_review_remediation.md`](database/range_4b6f5091_review_remediation.md) —
  range 4b6f50912..424994921 review remediation: S1 graph_edges UNIQUE
  restore + S2–S10 fixes; S11 no-go; YAGNI Cluster A retirements;
  completed.md #595
- [`sqlite_residue_census_sweep.md`](database/sqlite_residue_census_sweep.md) —
  SQLite-residue census + DuckDB-cutover completion sweep: S0 census (106
  mentions → 84 code-context, 20 runtime-probed; 2 broken maintenance rows
  that created an empty retired host), S1 canonical-default fixes +
  `make maint` PASS, S2 blocking `SQLite residue idioms` static leg (4 real
  import-order violations caught on landing), S3 #570 constants addendum,
  S4 snapshot create-path mismatch logging, S5 embed-gc company ref to the
  DuckDB store, plus the 8 bench probes and 4 dead-default rows repointed —
  completed.md #573
- [`duckdb_build_route.md`](database/duckdb_build_route.md) — SQLite
  retirement BUILD route: P1 cascade rewrites under the zero-FK canonical
  store, P2 verified native DuckDB FTS, P3 integrity orphan checks, P4
  frozen-store deletion + full backup-coverage audit (all stores covered),
  P5 corpus/md_lint cache moves — completed.md #552
- [`parquet_snapshot_duckdb_reader.md`](database/parquet_snapshot_duckdb_reader.md) —
  selector-aware house connect + dual-engine writer helpers; parquet
  snapshot axis engine-aware export/verify/defaults with restore contract
  pinned — completed.md #553
- [`duckdb_watchlist_hardening.md`](database/duckdb_watchlist_hardening.md) —
  recorded the DuckDB watchlist (G1 post-restore note store = uncaught
  `CatalogException: Scalar Function with name match_bm25 does not exist!`;
  G2 doc sidecar not snapshotted; G3 internal `fts_main_<table>.*` layout
  dependence with `duckdb` unpinned; G4 measured tokenization parity drift —
  `cattle-feed` overmatches, `R&D` under-matches, both pinned by test) and
  closed three slices: S1 `perf_smoke.py` advisory leg (per-query
  topk/macro/python-cosine mode + latency), S2 `_fts_shadow_present()`
  post-restore guard (loud warning, no uncaught crash), S3
  `idx_doc_vectors_emb` HNSW (cosine, ef_construction=128) — completed.md #532
- [`duckdb_fts_sql_topk_regression.md`](database/duckdb_fts_sql_topk_regression.md) —
  lexical search ranked via macro-predicate full scans after the sidecar move;
  S1 proved the SQL-top-k fix first (100% top-5 overlap 23/23, avg 6.2×,
  e2e 29–31 ms vs 76–100 ms), S2 `fts_topk` in `helpers/core/duckdb_shared.py`,
  S3 doc/convo/note rollout (convo lexical 663 ms → 53 ms, hybrid 1.4–1.7 s →
  323 ms; found a `by_id`-keyed-on-`harness` bug), S4 removed explicit
  `LOAD fts` (auto-load measured; connection caching rejected — stale-inode
  risk across `os.replace`), S4b donor-embed read-through (cold script rebuild
  20m7s → 88s), S6 vectorized doc cosine leg (326 ms → 34.4 ms) — completed.md #531
- [`note_search_carve_out.md`](database/note_search_carve_out.md) —
  the last FTS5 index left `research.db` (19,356 content rows + shadows) for
  `memory/note_search.duckdb`: S0 embed-cache fold, S1 sidecar build with
  composed `searchtext` + hash-only `--check`, S2 query-surface flip
  (`match_bm25`, sidecar model/dims stamps, `/api/search` hybrid, engine-aware
  TUI/master_query legs), S3 graph-projection RO-ATTACH reads, S4 ops wiring
  (snapshot export/verify, db_maint, gc_embed_cache, seed, store_sweep),
  S5 legacy FTS5 rollback kept green + 15 new tests (python snippet
  highlighting, since DuckDB FTS has no `snippet()`) — completed.md #530
- [`derived_name_columns_guard.md`](database/derived_name_columns_guard.md) —
  FK-shaped integrity for the 6 derived tables / 10 columns that carry entity
  names with no FK (`hidden_connections.a/.b`, `ultimate_parent.company/
  .ultimate_parent`, `competitive_overlap.a/.b/.c`, `supply_chokepoints.
  supplier`, `ppr_results.seed`, `hyper_edges.label`). The 2026-11-16 fold
  hand-rewrote `hidden_connections`, leaving 41,319 where re-derivation gives
  41,328. S1 `derived_name_columns` + two-way registry guard (caught 5
  columns missing from `_REFOLD_COLUMNS`), S2 `derived_cohort_meta`, S3 folds
  stamp `repointed`, S4 ERROR-level `check_derived_names` — completed.md #529
- [`entity_fold_fk_cascade_repair.md`](database/entity_fold_fk_cascade_repair.md) —
  entity fold re-points every child before deleting: nine data-loss defects
  (D1 child FKs never re-pointed; D2 ledger-sweep-only memberships; D3
  move-then-dedupe rolls back the whole `with con:` block on a UNIQUE
  collision; D4 key-column-is-moving-column; D5 wrong `hyper_incidences` key;
  D6 ledger recorded intent not outcome; D7 a rehearsal could write the
  tracked ledger; D8 `hyper_edges.label` orphaned 3 subsidiary hyperedges;
  D9 already-absent reported as retained), fixed by `_REFOLD_COLUMNS` +
  `_refold_entity_refs` (collide-before-move) + `entity_fk_children`
  coverage gate + `_ledger_write_allowed`. Live: 12 variants folded,
  entities 27,826→27,814, edges 87,117→87,082, integrity ok, 0 FK
  violations, fileless dup groups 14→3 — completed.md #526
- [`company_metrics_grain_and_bank.md`](database/company_metrics_grain_and_bank.md) —
  `company_metrics` grain rule (scope-keyed), `metric_value` gate shape, and
  the NL->SQL question bank: 79,396 rows / 49,826 distinct
  `(entity, metric_label, period)` keys with NO row identity — naive
  `SUM(value_num)` over `q_revenue` inflated 1.69x (12,680,960.89 vs
  7,519,934.98); the nine-script trial proved the conflicts are not
  duplicates (0 of 63,390 doc-level keys carry two values; 99.7% are
  consolidated-vs-standalone SCOPE), so ruling A1 keys the grain
  `(entity, metric_label, period, consolidated)` and keeps both scopes;
  read-time certification, not dedup — `consolidated` promoted to a column
  (63,390 backfilled, ingest writes it directly), certified view
  `company_metrics_ruled` (76,976 ruled / 2,420 collapsed), new
  `metric_value` gate shape (frozen set v6 -> v7, 6 pins), probe parity over
  the same rule, advisory grain audit in `check_company_metrics`, and the
  git-tracked bank at `helpers/misc/answerability_questions.json`
  (seed 15: 8 metric both-scope + 7 SQL across the probe's intents; grown
  to 46 in v2 the same day — 20 metric + 26 SQL over 10 intents);
  gate ACCEPT (179 questions, 0 reasons) — completed.md #506

- [`duckdb_full_consolidation.md`](database/duckdb_full_consolidation.md) —
  one-store consolidation decision doc (graph_hnsw_next S4 spin-off):
  trigger verdicts (gate NOT met; HNSW partially fired), B2-lite
  contention map (one-RW-or-many-RO, P1 embedded vs P2 wire posture
  fork), B1-lite port sizing (113 helpers.core.db importers, 19 raw
  sqlite sites, 33 FK CASCADE sites parser-rejected on 2.0.0), S0–S3
  slice plan; recommendation DO NOT MERGE NOW (ops win shrank — convo
  lane self-contained 2.8 GB, remaining sync 3.7 s materialise — cost
  grew 2.6× since September); deferred, revisit on second-writer or
  backup-pain trigger — completed.md #483
- [`graph_hnsw_next.md`](database/graph_hnsw_next.md) — graph-lane HNSW +
  remaining retrieval unlocks: S1 executed (idx_v_embeddings_emb +
  idx_v_note_embeddings_emb cosine ef=128; bounded-KNN reroute via
  literal-ref cosine_distance ORDER BY — probes showed only that form
  routes; quack server INSTALL/LOAD vss so the served path stops
  brute-forcing; step-0 gates pass on the live 194,525-row corpus);
  S2 FTS5-sidecar retirement + S3 doc/script/memory/git lane-CLI
  semantic legs deferred — completed.md #482
- [`duckdb_pure_stack.md`](database/duckdb_pure_stack.md) —
  pure-DuckDB retrieval stack (S1–S4 executed in one arc): persistent
  HNSW in convo_search.duckdb, sqlite-vec retired (12-file surface,
  notes mirror → note_vectors.duckdb), native match_bm25 over a full
  text column with sqlite fallback, anchored RRF k=20/3 anchors; bank
  lexical 22→38, vector 14→27, hybrid 8→40-41, zero-results 22→2/100;
  S5 notes-primary deferred — completed.md #481
- [`opencode_drift_check_fastpath.md`](database/opencode_drift_check_fastpath.md) —
  watermark-guarded opencode drift check (db_scaling_tuning §6.4 spin-off):
  frozen-snapshot skip + scalar-MAX lane guards, no harness-store mutation;
  warm convo-fresh `--check` 31s -> 5.5s — completed.md #470
- [`db_scaling_tuning.md`](database/db_scaling_tuning.md) — DB scaling/tuning — §3.2 Onager DuckDB connection cache (`_get_onager_connection()`, per-call connect+LOAD churn gone) + §3.3 SQLite cache_size 80→256MB env-guarded landed; §3.1 explicit threads/memory_limit DECLINED (DuckDB 2.0 all-core defaults); §6.3 orjson ADOPTED — `helpers/core/jsonio.py` shim, S1 mass lanes (harvest/agent_traces/model_analytics) + repo-wide loads cutover ~80 files, deliberate stdlib stays (models.json, static_checks, corpus), emb-decode tripwire extended, THIRD_PARTY_LICENSES orjson MIT OR Apache-2.0; §6.1 FTS5 optimize MEASURED-NOT-ADOPTED (automerge already flat, zero latency gain); §6.2 preserve_insertion_order MEASURED-NOT-ADOPTED (no write-bound leg, warm-up position-bias law: interleave/reverse A-B); §6.4 opencode drift-query lever parked to pending.md — completed.md #454
- [`msgpack_msgspec_adoption.md`](tooling/msgpack_msgspec_adoption.md) — msgpack + msgspec.Struct internal transport — `helpers/core/msgpackio.py` shim (3 parity tests); embed_cache Rust↔Python IPC msgpack-first with JSON fallback (rmp-serde `with_struct_map`, byte-mode stdout, protocol 1) PROMOTED on production-wire bench: size ratio 0.24 (248 KB vs 1,024 KB JSON, criterion ≤0.70) + decode time ratio 0.09 (1.58 vs 16.87 ms, criterion ≤0.40) — the win is Rust-side f32 floats vs JSON decimal reprs, so Python-side f64 synthetic benches understate it; S2 Struct migrations Edge/Unresolved only (261 tests), remaining candidates audited EXCLUDED with evidence (trace_contracts dict rows, CinParse in-process, Quote/Metric pickle IPC below hot bar, Gf/FhOutcome report rows); rollout: cosine_knn N/A (in-process PyO3 abi3, no wire), queues N/A (Unresolved sidecar is human-review JSONL), S4 bulk-serialize survey no qualifying site (reopen trigger: profiled hot-loop encode/decode); weak-model take-over audit fixed 8 defects incl. missing `msgpackio` import that would have NameError'd + silently disabled the accelerator — completed.md #455
- [`numba_jit_cosine_trial.md`](database/numba_jit_cosine_trial.md) — Numba JIT cosine trial — lane alive on py3.14 (`@njit` 1.82× per-query at 17,497×512, correctness <1e-12); Phase C crossover mapped: numba f32 `prange` wins 1.94× over numpy at 1M×512 (117.4 vs 227.8 ms/q, recall@10 = 1.000) but the trigger only exists ≥ ~500k rows — no production matrix near it, no migration, numba = designated Phase C backend; same run: quant = storage-only (dequant 11–12×), HNSW terminally closed at 512-d, jemalloc tight-decay RSS-neutral short legs — completed.md #443
- [`numkong_7_6_0_cosine_trial.md`](database/numkong_7_6_0_cosine_trial.md) — Numkong 7.6.0 cosine trial — 1.89× per-query at trial scale (delta 2.22e-16); Phase C overturned the batch-GEMM preference: `dots_packed` 145.5 vs numba 117.4 ms/q at 1M and `dots_pack` doubles RSS (4.06 vs 2.29 GB) — verdict downgraded to dependency virtues (no JIT warm-up, no llvmlite), wins no measured lane — completed.md #444
- [`duckdb_20_sqlite_reentry.md`](database/duckdb_20_sqlite_reentry.md) — SQLite retirement re-entry, gated — gate evidence produced then port deferred: B2 contention map PASS (single-writer livable on every research.db lane; writers already serialize via WAL + `busy_timeout=5000`; carve-out: `note_search` FTS5 lives inside research.db and must split first), B1 sized ≈17–24 focused days / ~120 files / 6 phases (census: 105 modules import `helpers.core.db`, 391 connect sites, 62 writer files, 114 PRAGMA sites, 20 CASCADE/SET-NULL FK edges); measured cost > win at today's scale; reopen triggers in §4 — completed.md #431
- [`market_cap_f1_hypergated.md`](database/market_cap_f1_hypergated.md) — F1 market_cap conflict + hypergraph gated lanes — DEFERRED 2026-11-05 post-review: F1 41 conflicts fixed at source 2026-08-05 (live 0 conflicts, ERROR check already in make qa); S4 giant-k probe banked as one-shot QA (country/index load, --k2-cap not max_k, commutes=False, trail linear); S5/S6 parked — completed.md #480
- [`duckdb_vector_search_assessment.md`](database/duckdb_vector_search_assessment.md) — DuckDB search/VARIANT assessment — engine split (SQLite FTS5 + sqlite-vec own search, DuckDB owns set-SQL analytics) with the 2026-08-27 MotherDuck post-by-post reading, the 1.5.5 Quack pilot, the 2.0.0 re-pilot (four write gaps closed, KNN p50 54.9 → 24.9 ms, 400/400 concurrent writes, no bound params over the wire) and the 2.0 VARIANT re-check (path extraction 28.0 → 21.8 ms but storage 1.71× larger and Parquet read 6.2× slower; `json_extract_string` incompatibility gone on 2.0, so storage is now the blocker; post-L2 surface ≈2 reads of 3,507 edges) — DEFERRED, no migration — completed.md #430
- [`duckdb_20_quack.md`](database/duckdb_20_quack.md) — duckdb 2.0 quack server-per-store — resident server per `memory/` store (ports 9494+i, fcntl-locked discovery under `memory/.quack.json`), attach-once wire client; protocol findings: quack_serve exposes ONLY the primary DB, so one-server-many-stores silently routes clients to the wrong store, and `SO_REUSEPORT` lets a second server shadow-bind and split connections between tokens (kernel-truth `ss` pre-flight + explicit port in every uri); wire drops bound params → `inline_params`; reads route through `open_read_only`, writes via `connect_shared`, swap lanes keep `assert_not_served`; read p50 0.44→4.77 ms, 25-row tx 3.2 ms/row, bulk stays file-mode — completed.md #428
- [`convo_search_swap_rebuild.md`](database/convo_search_swap_rebuild.md) — convo_search.duckdb swap-rebuild — `--swap` builds a fresh compact DB into a pid-tagged temp then `os.replace` atomic swap (graph-lane `_rebuild_via_swap` pattern); 648 MB → 213 MB (66% reclaimed), embed cache 76,652 hits / 0 misses — completed.md #355
- [`generic_analytics_lane.md`](database/generic_analytics_lane.md) — Generic analytics lane — `helpers/maintenance/analytics/` mounts every `snapshots/parquet/{duckdb,sqlite,sources}/*.parquet` as `<side>__<stem>` DuckDB views (`query.py`/`cli.py`); `--list`/`--stats`/`--query`; `make analytics-parquet`; live stores never opened — completed.md #356
- [`industry_coding_completion.md`](database/industry_coding_completion.md) — Industry coding completion — scorer v2 bench (all variants falsified, scorer unchanged), yfinance identity guard + alias map (Felix-Gold poisoning killed), per-company NIC-2008 stamps for flagged labels (11 notes: 8 Conglomerates + A&D electronics cluster), Confectioners 10721 pin (164 gate questions), WAL journal_size_limit — completed.md #248

- [`nic2008_seed_table.md`](database/nic2008_seed_table.md) — NIC-2008 vocabulary as a versioned canonical table (1,301 subclasses) + own concept scheme (2,067 concepts), journaled operator review tool (sittings, batch confirm, match-type stacking, skip-parking), 85/117 labels coded onto 101 active crosswalk lanes, 163 gate pins — completed.md #246
- [`ontology_governance.md`](database/ontology_governance.md) — Ontology governance front door — master ontology doc (doc/design/ontology.md, marker rosters, D-O1..O6, zero-counts rule) + qa-gated roster-drift check, concept lifecycle (status candidate|active|superseded, supersede-not-delete converger, --promote/--promote-map, subtree active-only, schema v12), deterministic ontology change gate (8 answer shapes, 79-question doc-driven frozen set at helpers/misc/ontology_questions.json, explicit stamped --rebaseline; EvoOntology design-reference borrow) — completed.md #244
- [`ontology_mapping_glossary_enhancement.md`](database/ontology_mapping_glossary_enhancement.md) — mapping record glossary: 7 repo-native edge entries in doc/reference/ontology_glossary.md (semantics-only, dated db_schema.md pointers per the anti-drift rule) + db_schema.md magnitudes refresh (graph_edges 61,680 / 17-of-19 populated; header block re-dated) — completed.md #493
- [`partof_hascompany_retirement.md`](database/partof_hascompany_retirement.md) — `part_of`/`has_company` retirement — sector hyperedges made CANONICAL once the §8-R3 absorption gate measured complete (1,207/1,207 both directions, zero asymmetry); 2,414 dyad rows deleted in one transaction behind a refusal gate, single write path (`sector_membership.py`), read projection rebuilds both directions into `e_belongs`/`e_has` + walk substrate + Onager source so every dyadic consumer is unchanged, and one surplus incidence (`Kuantum Papers` → `Packaging`) proves dual membership is a gain not a discrepancy — completed.md #418
- [`person_ontology_spine.md`](database/person_ontology_spine.md) — Person ontology spine — D6 drift resolved: `speaker_census.py` (report-only) + `speaker_identity` resolution at speaker level (973 persons minted on operator order, 277 → 1,250; 5,743/6,269 quotes = 91.6% resolve), `org_membership` hyperedge family from `invested_in` dyads (287 members, role/weight carried), `event_participants` n-ary store (schema v16, role registry per event type; event hyperedges build from it at k≥2) — completed.md #419
- [`hyperedge_density_dq.md`](graph/hyperedge_density_dq.md) — Hyperedge density data-quality — per-family singleton verdicts (event k=1 = derive noise → `prune_stale_event_edges()` convergence, 119 dropped; industry/country/org_membership/edition singletons = valid membership facts → KEEP), event family now 1,133 edges ALL k=2 zero singletons (store: 1,708 edges / 10,134 incidences / mean 5.93 / 28.0% k≥3), D10 gate restated per-family in pending.md with reopen triggers (edition/theme/sector prediction-grade now; event/jv wait on participant data) — completed.md #420
- [`parquet_export_wrapper.md`](graph/parquet_export_wrapper.md) — Parquet export wrapper (P3.3) — the 2026-08-08 dangling deferral BUILT, not re-filed: `query.py:export_query(sql, path, *, con=None)` runs `COPY (<sql>) TO '<path>' (FORMAT PARQUET)` over a self-opened read-only cache connection (relative paths resolve under `outputs/`, quote-escaped literal, no WAL on the source cache — asserted), round-trip parity + read-only discipline tests, live smoke off the production cache — completed.md #421
- [`ontology_convention_stack.md`](database/ontology_convention_stack.md) — Ontology convention stack — SKOS/ORG/PROV-O as pure table conventions (no RDF/SHACL/OWL): S1 provenance_agents + source_tier (100% row coverage), S2 concept schemes/concepts/crosswalks (11/403/68), S3 CIN parser + entity_identifiers registry + /api/resolve, S4 hyper_incidences roles/validity + derive_hyperedges --roles (220 role-tagged live), S5 cited glossary; SQLite v7→v11, maint-full 15→17 steps — completed.md #234
- [`duckdb_improvs.md`](database/duckdb_improvs.md) — DuckDB Improvements — core features, SQL, & extension surface — completed.md #72
- [`sql_query_improvements.md`](database/sql_query_improvements.md) — SQL QUERY IMPROVEMENTS — FinData Knowledge Graph — completed.md #73
- [`local_embeddings.md`](database/local_embeddings.md) — In-House Semantic Embeddings via a Local bge-small-en Model — completed.md #141
- [`embedding_blob_migration.md`](database/embedding_blob_migration.md) — Embedding storage: five-surface f32 BLOB migration + embed_cache wipe (DuckDB materialisation off the in-SQL JSON CAST) — completed.md #223
- [`bulk_data_lanes_arrow_numpy.md`](database/bulk_data_lanes_arrow_numpy.md) — Bulk-data lanes: native PyArrow/NumPy snapshot export/restore (pandas middleman dropped, fail-loud mixed-storage guard), embed_matrix BLOB-native revival (refresh silently dead since #223), vss np.isin mask, fts_duckdb_parity bench repair + full fresh baseline — completed.md #224
- [`snapshot_trust_country_exposure.md`](database/snapshot_trust_country_exposure.md) — Snapshot trust + country exposure — verify union, version drill, exposure views — completed.md #221
- [`company_embeddings_maint.md`](database/company_embeddings_maint.md) — Proposal: Cached Company-Embeddings Refresh in maint-full — completed.md #142
- [`sql_capability_unlocks.md`](database/sql_capability_unlocks.md) — Proposal: SQL Capability Unlocks — note vectors in DuckDB (`v_note_embeddings` + 4 wrappers + 2 endpoints), BFS shortest-path fix, bind-param hardening — completed.md #143
- [`maint_full_zero_churn.md`](database/maint_full_zero_churn.md) — Proposal: Zero-Churn maint-full — stable event/embedding writes, seeded+canonical louvain, `ORDER BY ALL` parquet exports, guarded B4 bumps — completed.md #147
- [`embed_store_consolidation.md`](database/embed_store_consolidation.md) — Proposal: Single embed store — consolidate the vector sidecars (pooled content-hash cache + note_search vec0 mirror in one SQLite file; backup streams collapse to two artifacts) — completed.md #166
- [`maint_full_single_snapshot.md`](database/maint_full_single_snapshot.md) — Proposal: maint-full single snapshot + zstd parquet codec — elide the TIER1 snapshot in --full (artifacts always overwritten by the TIER2 tail), gzip→zstd SQLite parquet export, embed-store gz reuse — completed.md #174
- [`embed_full_reembed.md`](database/embed_full_reembed.md) — Proposal: Full re-embed readiness → the granite swap — per-text call shape (~4.5×), llama.cpp runtime A/B (rejected at parity), whole-note bake-off + sectioned granite WIN (deep 14/15 vs bge 11/15), endpoint A/B, S6 swap executed (all four surfaces + rollback cohort), S7 companies overview base (neighbors 6/10), 10-item deferred doctrine — completed.md #210
- [`identifier_fold_validation.md`](database/identifier_fold_validation.md) — Identifier fold and validation ladder — 5,776 exchange ISIN rows, ambiguity/ownership guards, optional CIK support, format/overlap/NULL checks, and idempotent maint wiring — completed.md #292
- [`granite_reprobe_multilingual.md`](database/granite_reprobe_multilingual.md) — Granite re-probe and multilingual capability gate — live hybrid 12/15 versus BM25 14/15; title/section weighting and cosine candidate-union tuning experiments reverted; 12-question Hinglish/Hindi result recorded without auto-wiring — completed.md #289
- [`wikidata_qid_crosswalk.md`](database/wikidata_qid_crosswalk.md) — Wikidata QID crosswalk — identifier-first SPARQL, cached parquet sidecar, dry-run SKOS convergence, and same-QID E3 suppression; live fetch parked, no mappings applied — completed.md #296
- [`snapshot_parallel_and_compressed_backups.md`](database/snapshot_parallel_and_compressed_backups.md) — Parallel per-DB snapshot + zstd-compressed recovery backups — completed.md #175
- [`zstd_binary_backups.md`](database/zstd_binary_backups.md) — zstd binary backups — `.gz` → `.zst` for db-backup/ recovery artifacts — completed.md #176
- [`duckdb_read_side_tuning_trial.md`](database/duckdb_read_side_tuning_trial.md) — DuckDB read-side tuning trial — measured-not-adopted (default threads=4 optimal; 1.5 GB/512 MB memory caps perf-neutral; mmap/read-ahead not exposed on 2.0.0); repo-wide 5 GB `memory_limit` cap landed as operator-requested policy via `memory_cap_config()` on every file-backed connection — completed.md #505
- [`name_key_letter_run_collapse.md`](database/name_key_letter_run_collapse.md) — name_key letter-run collapse (S0–S4, Option A + B): single-char legal-token runs join post-casefold (`A S`≡`AS`, `N V`≡`NV`, `S A B`≡`SAB`) via lambda JOIN; guarded camel split (S0); census red 51→folded back to 0; 2 S1 FK bugs fixed (resolver fold-target existence + ledger-sweep missing canonical); cross-type merge guarded by ASSERTION; 51 clusters folded on live store (27,802→27,751 entities, 0 loss); four normalization homes documented as three intentional tiers (identity / storage format / filer detector) + contract test — completed.md #527
- [`duckdb_rebuild_incremental_carry.md`](database/duckdb_rebuild_incremental_carry.md) — DuckDB rebuild legs got their incremental carry back: the silently-dropped `--incremental` contract restored at every duckdb dispatch (per-row executemany was 80% of wall time); doc carry mtime+hash with stable ids + Arrow batch (warm 81.7 s → 16.98 s, no-op carry 4.68 s), git-leg scoping (delta 13.9 s vs 40 s full); FTS-shadow delta refresh on script/memory/note paths (shadow is one-shot, never DML-updated) + content-keyed memory diff + note NULL-id fix; doc_search.duckdb compacted 89.7 → 70.3 MB; 104 tests + fts_topk parity green — completed.md #528
- [`sql_duckdb_perf_audit.md`](database/sql_duckdb_perf_audit.md) — SQL/DuckDB/Quack performance audit of large-dataset and graph hot paths — evidence-first: all five P1-P5 unlock gates closed on measured no-win (keep k_shards=1; per-type CTAS single cheap scans; onager 100,786-row fetchall ~40 ms, Arrow no clear win; executemany sites cold maintenance lanes; thread A/B 3.57/3.67/3.61 s no win); 6 locked no-churn rules held; NO code/runtime changes — completed.md #570
- [`duckdb_research_swap_execution.md`](database/duckdb_research_swap_execution.md) — Execute the research.db SQLite→DuckDB swap — S4 dual-engine integrity/maintenance (db_maint re-pointed + served-store skip unmasked, snapshot_db DuckDB branches, dual-engine integrity checker with name tie-breaks mirrored into Mojo), S5 consumer sweep (query.py sqlite/native/wire attach dispatch with same-con quack secrets, DuckDB fin-embeddings reader, onager fetch-then-register past the quack multi-scan CTAS limit), S6 cutover (canonical memory/research.duckdb quack-served on :9495, engine-selector env, rollback anchor rehearsed byte-identical pre-cutover, tracked schema/duckdb/research.sql DDL) — eval gate ACCEPT 239/239, swap-FK 0 orphans over the wire, snapshot round-trip exact, qa 15/15 — completed.md #551
- [`sql_write_txn_autocommit.md`](database/sql_write_txn_autocommit.md) — SQL write-path transaction discipline — `write_txn` for raw DuckDB bulk writers (bhavcopy 20k rows 189.4→67.4 s, figi 9.6→3.5 s, mca_cin 5.5→0.28 s), `_DuckDBConn.executemany` one-batch atomicity (10k 71.9→4.8 s, budgets 150→12/25→4), five recurring ≥1k-statement autocommit wraps (vec_search mirror, exchange_sync `_fold_one`, index_sync, ingest_nse_xbrl, harvest `Store.commit`), two triage-found bug fixes (seed_stubs engine-neutral handler, model_analytics re-raise), clean 38-leg battery 36/38 + static_checks/extract_relations budget bumps — mutation proofs 8/8 + 5/5 — completed.md #577
- [`pattern_literal_gates.md`](database/pattern_literal_gates.md) — Pattern literal gates for the extract_relations body scan + DuckDBRow O(1) access — sre-tree walker derives ≤3 positional literal AND-groups per pattern, body-level `str.find` probe skips absent literals (32/33 gated; serial 14.5→6.07 s 2.39x, pooled 7.12→2.50 s 2.85x, perf leg 3.79→2.57 s); optional-REPEAT run-fusion parity bug caught post-landing (tie-up jv_with blocked, 1/33 gates changed, hermetic pin); S2 DuckDBRow shared first-occurrence column map (364→242 ns / 569→262 ns per access); S3 EntityResolver ASCII-guarded name_key + lazy fuzzy tiers (exact-tier build 1.79x, roster parity 32,134/32,134); S4 derive_events sense-regex gates evaluated NO-GO (0.951x — short-line doctrine) — completed.md #592
- [`sql_read_pushdown_token_map.md`](database/sql_read_pushdown_token_map.md) — SQL read pushdown for the name-token candidate map + RPT disclosure collapse — pure-regexp SQL arm behind `backend="auto"` (every duckdb conn → SQL per operator ruling; `\p{L}\p{N}` tokenizer, QUALIFY rarest-token claim, IN-SQL both-orders `trim`+`lower` hit join — wide 29.6k 440–477→239–270 ms 1.7–1.85x, default warm ≈parity); accepted unicode folding variance pinned by test (DuckDB RE2 simple fold vs Python full fold — 7/10 of 11,839 wide rows, all İ/ş/ı, ASCII exact); RPT collapse byte-identical, wall-neutral (shape win); dead ends on measurement: hybrid postings arm, CASE-in-join-keys (830 vs 172 ms), size gate built+removed same day — completed.md #593

## data/ — Certified data-question surfaces over the store

- [`company_ticker_exchange_normalisation.md`](data/company_ticker_exchange_normalisation.md) — Normalise the company ticker and exchange layer: NSE-preferred `.NS` note tickers with ISIN backfill, `listed_in` → exchange (22 exchange entities; 930 legacy country rows retyped `home_country`), empty/duplicate-ticker hygiene, 16 duplicate-identity folds, NSE SME master wiring, index refresh — completed.md #604

- [`hyper_sql_macros.md`](data/hyper_sql_macros.md) — Certified SQL macros for the hyper layer: `co_members`, `shared_hyperedges`, `hyperedge_profile`, `metric_lookup` (ranks on the JSON `value` numerically, returns `computed_at`), `hyper_neighbors` (SQL twin of `/api/graph/hyper/neighbors`); registry 10→15, term catalog rows, 17 tests incl. SQL-vs-route agreement, no bank rows (needs operator sign-off) — completed.md #601

- [`company_ticker_exchange_residue.md`](data/company_ticker_exchange_residue.md) — Company ticker/exchange residue: US venue edges for plain tickers from the exchange master (266 edges; 86 master-less symbols stay in the worklist), `.W/.U/.R` instrument series resolve to their base symbol's venue (10/10), `-SM.NS` index constituents match with a Luhn ISIN guard (11 dummy rows deleted, 17 `listed_on_index`), note-vs-entity ticker sync pinned by an error-level integrity check (3 notes rewritten) — completed.md #605

- [`supplier_concentration_metric.md`](data/supplier_concentration_metric.md) —
  Supplier concentration as company_query's 17th section:
  `section_supply_chain` over the chatter-derived supplier_to edges —
  as-buyer breadth + weight-vector HHI (single CTE, degenerates to
  1/breadth on today's all-1.0 weights) + single-supplier flag +
  top-supplier list, as-supplier reach + top-buyer list, the
  transaction-verification caveat carried in-section, coverage note on
  untouched entities; live parity RELIANCE 211/316 (HHI 1/211), SBIN
  3/13, Tata Motors PV 133/138, Motherson 120/164; 78 tests (+4,
  mixed-weight HHI 0.52 not 0.5); digest/bulk cards verified unchanged;
  eval gate satisfied by construction (read-surface-only, frozen set
  evaluates graph derivations); S2 persisted table + S3 analysis
  consumption trigger-deferred — completed.md #616

- [`company_analysis_algos_2026_12_26.md`](data/company_analysis_algos_2026_12_26.md) —
  seven company-analysis slices: tier/IDF weighted supplier HHI, RPT
  amount-weighted concentration, ordinal credit-rating transitions,
  metric-value parser + sector-relative fundamentals, report-only
  quote-dated event study (13w sector-abnormal +0.0046, pre-registered
  signal present with follow-up proposal), report-only hyper-peer
  reranking probe (HOLD: 0 post-cutoff acquired deals), and shareholding
  drift/category HHI — completed.md #624; follow-on archived as
  `archive/data/quote_dated_followup_2026_12_26.md`

- [`quote_dated_followup_2026_12_26.md`](data/quote_dated_followup_2026_12_26.md) —
  **DEFERRED (archived 2026-12-27)**: quote-dated signal follow-up Q1/Q2
  executed NO-GO — 7,601 dated quote rows collapse to 1,175 entity/date
  clusters; dedup 13w median abnormal +0.0066, entity-cluster CI
  `[-0.0034, +0.0158]` / p 0.1416; both pre-event placebos positive and
  entity-significant (`-4w` +0.0087 CI `[+0.0018, +0.0166]` p 0.0086;
  `-13w` +0.0154 CI `[+0.0026, +0.0250]` p 0.0357). Q3 frozen out-of-sample
  confirmation deferred; Q4 deterministic scaffold landed: write-once
  manifest (`bench_data/alpha_research/quote_dated_followup_manifest.json`,
  SHA256 `c8d9d968…2744b6c4`, baseline 9,319 rows/max id 104,202) and
  no-outcome `confirm --require-matured 30` guard (live exit 3, cohort 0);
  11 tests — completed.md #625

## okf/ — OKF v0.2 — provenance vocabulary, activation, sources maintenance, read-side

- [`okf_adoption.md`](okf/okf_adoption.md) — Proposal: Adopt OKF v0.2 Provenance Vocabulary in Note Frontmatter — completed.md #130, #133
- [`okf_activation.md`](okf/okf_activation.md) — Proposal: Activating OKF Metadata — Coverage Analytics, Source-Driven Incremental Derivation, ` — completed.md #134
- [`okf_readside.md`](okf/okf_readside.md) — Proposal: OKF Read-Side — Per-Claim Footnotes + verify Helper — completed.md #137, #136
- [`okf_sources_maintenance.md`](okf/okf_sources_maintenance.md) — Proposal: OKF `sources[]` Maintenance at Render Time — completed.md #135
- [`newsletter_notes_adoption.md`](okf/newsletter_notes_adoption.md) — Proposal: Namespaced Tags, Validation & Tag Sync for Source Newsletter Notes — completed.md #132
- [`coverage_tags_editions.md`](okf/coverage_tags_editions.md) — Edition coverage tags — 1,286 quote pairs converged into 91 The Chatter notes and 1,380 note_tags rows; idempotent, ontology-gated, and no-perf QA disposition recorded — completed.md #290

## testing/ — Testing & QA — integration, stateful/relational, lint, coverage

- [`test_coverage_gap_sweep.md`](testing/test_coverage_gap_sweep.md) —
  coverage-gap sweep vs the late-October feature wave: P1 unit gaps closed
  (price_sync/price_join/edge_projection/msgpackio), fuzz legs incl. the
  as-of leak property as a Hypothesis invariant, temporal + hyper-family
  integration chains, 4 perf legs; 5 production bugs found → fixed →
  verified (price_sync flat-columns crash + degenerate parquet, as_of
  differential drift gap, msgpackio UnicodeDecodeError class, jsonio NaN
  docstring) — completed.md #463
- [`bold_line_ratio_floor.md`](testing/bold_line_ratio_floor.md) —
  bold-line ratio floor — the scaling gate's one recurring flake closed at the
  discriminator: score only growth ratios whose base is ≥ 1 ms, so sub-millisecond
  scheduler noise cannot inflate the first doubling (gate 1137: [12.39, 4.88, 1.03]);
  the middle doubling carries the 12.2× nested-quantifier regression discriminator;
  warm-up + min-of-5 + the 8.0 threshold stay — completed.md #326
- [`bold_line_guard_failing_path.md`](testing/bold_line_guard_failing_path.md) —
  the BOLD_LINE_RE guard was blind to the very pattern it guarded: the
  success-path ladder grows its shape as n² in LENGTH (so ~4× per rung IS
  linear — measured on the OLD exponential pattern it still passed), and the
  Hypothesis strategy drew random text that never assembles the ~25 complete
  `**seg**` units a blowout needs. Added a FAILING-path ladder
  (`("**" + "a"*1000 + "** ") * segments + "|"`, 8,041 → 32,161 bytes, 2 s
  SIGALRM per rung, median-of-5-back-to-back-rounds ratio < 8.0 — the old
  pattern times out on the second rung) and a structured strategy; crucially,
  Hypothesis' `deadline` fires BETWEEN examples so it cannot interrupt a
  backtracking regex — the structured version HUNG instead of failing, so
  every call now carries an explicit 1 s SIGALRM cap. Proven end to end: the
  old pattern injected turns `-k bold` from `4 passed` into `2 failed`. Also
  recorded the deliberate exclusion of unbalanced bold (0 differing lines
  across 28 PDFs; exactly one vault-note difference in 111,024 `**` lines) —
  completed.md #501
- [`xdist_shared_graph_cache.md`](testing/xdist_shared_graph_cache.md) — one
  shared read-only xdist graph cache (`graph.xdist-shared.duckdb`, force-RO
  default-path connects, controller mtime stamping) + orphan sweep (PID
  liveness + mtime floor) + ladder-gated open; live lane 165 s cold vs
  187–308 s greens, ~40 MiB steady vs ~164 MB per-worker — completed.md #317
- [`new_areas_sweep_2026_12_10.md`](testing/new_areas_sweep_2026_12_10.md) —
  the 2026-12-10 new-areas sweep executed in full 2026-12-11: front-door
  model-hash memo (fan-out 2.66 s median), gates-leg tail-read (1.18 s),
  loopback no-proxy guards (misroute 0/30), master_query perf leg +
  tree-peak RSS column, preregistered cgroup-shield trial (52.7 % of the
  contention tax closed → WARN band ≤ 1.5× landed, S10 declined), the
  xdist rebuild fix (`GRAPH_REBUILD=skip` + skip-HNSW-when-clean;
  newsletter file 99.6 → 8.4 s under -n 2 — the direct successor to the
  `xdist_shared_graph_cache` redirect that exposed it), hyper growth
  record + per-family watcher baselines (live watcher quiet), typed
  coalition roles (eval-gate ACCEPT, frozen set v25), dated-RPT
  cross-sections (vault note), and the convo_query streaming-ingest
  memory fix (warm peak −22 %) — completed.md #615
- [`production_db_copy_audit.md`](testing/production_db_copy_audit.md) —
  estate-wide production-DB copy census; the keep_all amplifiers (30 × 307 MiB
  backups/run) replaced by a shared full_template + reflink clones (−61%
  write volume, −23% wall); note_writers 232.0 → 23.6 MiB by read-surface
  proof; `copy_production_db` deny-by-default behind the operator-owned
  `SANCTIONED_REQUESTORS` registry; backup lane measured, options recorded;
  census revisit trigger armed — completed.md #318

- [`store_census_rerun.md`](testing/store_census_rerun.md) — the armed
  revisit trigger fired and the re-run landed: embed_store 2.08× /
  convo_fts 2.51×, transient 7 MB (the 2026-09-29 mechanisms held),
  backup lane 1.96×; `size_watch` standing advisory in store_sweep.py
  (warn 1.5× / ACT 2×); operator ruling — convo FTS backup retired
  (−79 MiB/run, minutes-class re-index), embed-store backup SANCTIONED
  as downtime-window insurance after it had been stripped as "derived"
  and restored on correction (the recorded lesson: backups are sized
  against disruption time, not storage) — completed.md #415

- [`test_data_items.md`](testing/test_data_items.md) — Proposal: normalize test result data for historical debugging — immutable JUnit/manifest retention, 15-field test facts, xdist-safe worker metadata, and rebuildable artifact ingestion — completed.md #285
- [`test_gap_closure.md`](testing/test_gap_closure.md) — Test-gap closure from a full-suite branch-coverage run — date rot (already fixed by operator), availability hot-route budgets, first perf legs to drive the Flask request path, worker + BrokenProcessPool fallback tests, fuzz guard for the last quadratic regex — completed.md #256
- [`integration_plan.md`](testing/integration_plan.md) — INTEGRATION TEST PLAN — FinData Knowledge Graph
- [`integration_fuzz_enhancement.md`](testing/integration_fuzz_enhancement.md) — Proposal: Integration & Fuzz Test Suite Enhancement — write-side flows, sentinel machinery, query predicates — completed.md #144
- [`stateful_relational_test_plan.md`](testing/stateful_relational_test_plan.md) — STATEFUL / RELATIONAL TEST PLAN — FinData Knowledge Graph — completed.md #73
- [`lint_analysis.md`](testing/lint_analysis.md) — LINT ANALYSIS — ruff replaces flake8 (FinData knowledge graph) — completed.md #73
- [`coverage_extension_plan.md`](testing/coverage_extension_plan.md) — Coverage Analysis & Extension Plan (Updated)
- [`consolidate_tests_fixtures.md`](testing/consolidate_tests_fixtures.md) — Proposal: tests/ fixture & scaffolding consolidation — shared schema, production-DB copy helper (+`keep_all`), Flask client helpers, sys.path strip (78 files/258 deletions), seed/note-template exclusions with evidence — completed.md #203
- [`tmpdir_sanitization.md`](testing/tmpdir_sanitization.md) — Proposal: temp-dir hygiene — fuzz fixtures onto pytest-owned temp (vacuumed copy 176 MiB → ~2.5 MiB/run), bench/pdf/TUI-log scratch self-cleaning, gate-front `make tmp-sweep` (owner + 24 h + prefix guards, dry-run default) wired into qa + advisory; opencode/OpenTUI `/tmp/.{hash}-{chunk}.so` chunks identified as other-tool and excluded; perf ratio guards hardened to interleaved median-of-5 — completed.md #245

## pipeline/ — Data pipeline — parsing, PDF conversion hardening, enrichment, corpus audit

- [`company_composite_query.md`](pipeline/company_composite_query.md) —
  read-only composite company analytics helper `helpers/research/company_query.py`:
  one query string (ticker / ISIN / FIGI / CIN / taxonomy label / family label /
  relation phrase / plain name) with `snapshot`/`group`/`bulk`/`digest` verbs
  across DuckDB live stores + parquet snapshots; 6-step resolver key order,
  candidates listed-first max 10; opt-in typed-key `master_query --legs company`
  digest leg; live-first wire resolution with `{v}` view placeholder fix; SBI
  CIN correction via `mca_cin_manual.csv` manual-wins + surgical backfill;
  `bulk --summary` numeric aggregates; 104 tests — completed.md #579
- [`exchange_ticker_data_update.md`](pipeline/exchange_ticker_data_update.md) —
  exchange/ticker data update: full scriptable-lane refresh
  (`exchange_listings=52353`), JPX `data_e.xlsx` + KOSPI 200 lanes, SEC CIK,
  OpenFIGI 10-job batches (`figi_instruments=1230`), quarterly NSE/BSE
  BhavCopy sample in `sources.duckdb` (74,641 rows), reviewed `ticker_hygiene`
  promotions (68 numeric resolutions), terminal states in
  `entity_ticker_status`, S5 same-issuer triage with operator ISIN overrides
  (`conflicts=0`, `same_issuer=17`), deferred S6–S8/S10; completed.md #576

- [`pdf_engine_indra_ocr_rung2.md`](pipeline/pdf_engine_indra_ocr_rung2.md) — Indra OCR replaces lite/Tesseract at rung 2 — chain `pdf_local → indra → teleocr` (`auto | local | indra | teleocr`); indra_engine.py (ONNX in-process, cached Converter, IndraUnavailable ladder), lite flags cut (liteparse module stays for the bbox sidecar), dep `indra-ocr==1.1.2`, models first-run HF download; S4 OpenRAIL-M (mod.) check use-compliant (personal/research carve-out); scorer: word 94.4%/num 96.1% vs teleocr q4 83.3%/98.9% at <1 s vs 94–118 s/page — completed.md #445

- [`resolver_extractor_hardening.md`](pipeline/resolver_extractor_hardening.md) — residual slices S4–S8 of the hardening arc: S1 canonical-fold resolution (apostrophe/diacritic/camelCase — 4 hand-aliases retired from relation_aliases.json), S2 genuine-tie defers to pending, S3 section-head noise gate, S4 stub chatter block removed + 26 stubs stripped, S5 singular-payment carve-out + header-declared sector precedence, S6/S8 worklist routing + listed-contradiction hints, S7 cross-check handle release — completed.md #396
- [`company_metrics_label_classifier.md`](pipeline/company_metrics_label_classifier.md) — metrics classifier — hyphenated order-book + market-capitalization patterns, guidance-prefix labeling with a bare-`guidance` fallback (non-guidance NULL contract preserved), backfill_metric_labels.py dry-run/apply; 215 of 1,140 NULL rows labeled, 925 remain — completed.md #395
- [`dsh_convo_analytics_lane.md`](pipeline/dsh_convo_analytics_lane.md) — Cover the DeepSeek harness (dsh) in convo + analytics — S1 zstd-log lane (v4-preferred, stable ids, rotation-safe watermarks) + S2 usage/request/tool loaders + S3 drift/check; trace half gated discovery; 6 hermetic tests — completed.md #383
- [`opencode_v2_session_message_lane.md`](pipeline/opencode_v2_session_message_lane.md) — Harvest the v2 session_message lane — S1 message lane + S2 event lane (five dropped part types) + S3 per-session seeds/union drift + S4 analytics loaders + S5 snapshot health + S6 dead traces-lane retirement; shared model normalizer + one-shot migration; 7 hermetic tests — completed.md #382b

- [`markdown_parse_procedure_audit.md`](pipeline/markdown_parse_procedure_audit.md) — markdown_parse.md audit — 11 asserted-but-unverified guards, noise-gate claim false, triage key orphaned 8/8 decisions; doc corrections + code slices S0–S8 landed, extractor write-gate eval key DONE — completed.md #340

- [`parse_extraction_gaps.md`](pipeline/parse_extraction_gaps.md) — Parse & Extraction Coverage Gaps — what the markdown pipeline drops
- [`pdf_conv_md_hardening_fuzz.md`](pipeline/pdf_conv_md_hardening_fuzz.md) — Proposal: Harden Paddle `parse_pages`, consolidate `slugify`, add fuzz coverage — completed.md #114
- [`metric_improvs.md`](pipeline/metric_improvs.md) — yfinance Enrichment Proposal — metric_improvs.md
- [`findata_corpus_audit.md`](pipeline/findata_corpus_audit.md) — Findata Corpus Audit — markdown ↔ SQLite ↔ DuckDB ↔ graph coverage — completed.md #73
- [`market_data_resolution.md`](pipeline/market_data_resolution.md) — Proposal: Combined market-data resolution (FinnHub search → yfinance bulk → GF fallback; ticker-first doctrine, KNN peers, terminal classifications) — completed.md #152
- [`google_finance_ticker_fallback.md`](pipeline/google_finance_ticker_fallback.md) — Proposal: Google-Finance-assisted ticker resolution & data fallback (F1–F4; absorbed into market_data_resolution.md) — completed.md #152
- [`relation_enrichment_sources.md`](pipeline/relation_enrichment_sources.md) — Proposal: Relationship Enrichment from External Sources — Relations 2.0 (E1 prose v2, E2 yfinance KNN 3425, E3 7776 semantic_peer, E4 478 coinfer, E5 715 invested_in, E6 API/UI) — completed.md #153
- [`local_pdf_conversion_fallback.md`](pipeline/local_pdf_conversion_fallback.md) — Proposal: Local PDF conversion fallback (pymupdf4llm primary → Paddle OCR) — completed.md #156
- [`liteparse_pdf_engine.md`](pipeline/liteparse_pdf_engine.md) — Proposal: LiteParse PDF engine promotion — non-OCR default, gap-fill before cutover (Slices 0–2: lite no-ocr 0.10s bbox sidecar, lite OCR Tesseract 0.16–0.30s, pix2text formula opt-in, image sidecar, per-page verify, MPLBACKEND fix, 23 tests) — completed.md #186
- [`teleocr_pdf_fallback.md`](pipeline/teleocr_pdf_fallback.md) — Proposal: TeleOCR PDF fallback — local terminal OCR engine (TeleOCR/NaviDC-OCR Qwen2.5-VL GGUF via llama-server; auto chain `pdf_local → lite OCR → teleocr`), Paddle API cut + pix2text removal; S3 acceptance 100% number recall, control parity with text layer, D5 escalation order deferred — completed.md #353

- [`concall_title_edition_normalisation.md`](pipeline/concall_title_edition_normalisation.md) — Proposal: concall-title edition normalisation — H1 guard at the capture boundary (`edition_index.py` predicate + `edition_title`) + writer worklist (4 pipe/stem + 4 section-leak titles); quotes 8,272/8,272 + metrics 4,033/4,033 already join edition entities — no DB rewrite — completed.md #236
- [`ownership_ingestion_nse_shp.md`](pipeline/ownership_ingestion_nse_shp.md) — Proposal: Ownership ingestion — NSE shareholding-pattern XBRL lane — RSS→XBRL fetch+parser (zstd cache), 38 holder entities (30 person-kind, first in store), 40 invested_in edges at source_tier='regulator', upsert-latest over shp_filings/shp_holders; PAN masking negative finding (invested_in not promoter_of) — completed.md #267
- [`related_party_groups_vigil.md`](pipeline/related_party_groups_vigil.md) — Proposal: Related-party groups — VIGIL bulk RPT dataset — bulk API reverse-engineered (CC0), 3 sync passes: subsidiary_of 11,348 / same_group 9,781 / jv_with 994 / supplier_to 15,533 / rated_by 216; graph 18,291→56,014 edges, ~19K counter-party entities (CHECK-safe scrubber); BSE group-repository falsified — completed.md #268
- [`bse_shareholding_rss.md`](pipeline/bse_shareholding_rss.md) — Proposal: BSE shareholding RSS — second SHP discovery stream — open feed + per-filing HTML (t0/t2/t3 tables), col35 promoter-group tags restore the signal NSE masks; 5 filings / 44 edges / 29 entities / 21 promoter-tagged holders live; no-history-endpoint negative result — completed.md #269
- [`company_metrics_null_labels.md`](pipeline/company_metrics_null_labels.md) — Proposal (deferred): backfill `metric_label` on 3,119 guidance-style NULL rows (476 entities, desktop S3 finding); `guidance*` vocabulary, NULL keeps meaning "unlabeled" — completed.md #308
- [`notes_thin_tail_quality.md`](pipeline/notes_thin_tail_quality.md) — Thin-tail note quality — five-lane program for stub-grade company notes: S1a `--kf-manifest` KF-renderer backfill + UNION evidence model (KF 526 → 1,046), S1b `--from-manifest` yfinance lane (139/152 stubs, 1,701 rows), S1c `--untickered` hygiene (15 resolved, 132 queued), S2 magnitude skip-guard root cause (verified against the edition file, not the entity note; 2,226 rows recovered, 76,172 → 78,683 rows), S2.4 ten new label patterns (NULL 3,119 → 2,539), S3–S5 follow-ups; D1–D3 remainder DEFERRED (144 stubs at `-size -4k`, 132 untickered note-backed entities, 1,946 NULL `metric_label`) — completed.md #452
- [`refresh_chain_parallel.md`](pipeline/refresh_chain_parallel.md) — Refresh chain, parallel — fetch/apply split so independent sources overlap; per-lane `--fetch-only` stages writing scratch JSON under `$TMPDIR/findata-graph/`, parallel phase A, sequential store applies under per-store lock, per-item failure containment; `refresh-chain` Makefile target (default), `refresh-chain-ser` for the original sequential chain — completed.md #403

## tooling/ — Tooling & performance — MCP eval, doc browser/search, perf review, tech survey

- [`pyopencl_optional_gpu_lanes.md`](tooling/pyopencl_optional_gpu_lanes.md) —
  optional pyopencl GPU lanes — measured triage of HD 530 reuse: rust abi3
  (0.044 ms at 705×512) beats pyopencl GPU (0.279/0.343) and PoCL CPU
  (0.192/0.232); S5 CPU trial executed NO-GO, S1–S4/S6 deferred behind
  trigger-gated revisit, `opencl3` selected Rust candidate, `ocl` rejected,
  pyopencl fallback/parity only; decision memo in
  `doc/local/evaluations/opencl_assessment.md` — completed.md #597

- [`static_checks_hot_legs.md`](tooling/static_checks_hot_legs.md) —
  static_checks hot legs: `_pruned_py_files` + `_may_c901` byte prefilter,
  `_c901_scan` single tokenize pass, residue prefilter made sound (h1–h6),
  budget 14.0 → 7.0 s; executed 2026-11-30 (#583)

- [`test_coverage_gap_sweep_nov24.md`](tooling/test_coverage_gap_sweep_nov24.md) —
  the post-2026-11-01 coverage re-pin, executed 2026-11-25
  (#569): S1 `rust-test`/`mojo-test` promoted into blocking qa
  (`RUST_TEST_STRICT=1`); S2 kernel-parity + `embed_cache` boundary pins
  (Python + ten cargo tests); S3 `maint_timing`/`algorithm_wrappers` unit
  pins (25/25 mutation-proof) + HypergraphMT retirement with SQL
  replacements in `helpers/graph/hyper_arrow.py`; S4 six Hypothesis fuzz
  files; S5 four integration chains; S6 three perf legs + the write
  bench; S7 Mojo unit suites + differential kernel pins; S8 cargo-fuzz
  parked; S9 live loader fix; end-of-arc triage T1–T4. Executing it drove
  the gate arc that surfaced #567/#568 and the perf-harness revamp.

- [`perf_followon_gate_reuse_cache.md`](tooling/perf_followon_gate_reuse_cache.md) —
  four perf follow-ons from the 2026-11-24 regression sweep, all
  executed: (1) live-invariants writer/reader split resolved by
  VERIFICATION (exact gate lane 203.5s / 271 passed vs 359.7s in 4777,
  below the ~219s baseline with more tests — served no-flock connect
  had already removed the queue); (2) per-worker wire lease pool in
  `app.py` (`_GRAPH_POOL_IDLE_TTL=5.0`, `_GRAPH_POOL_CAP=4`,
  exclusive leases preserve CONC-1, refresh drains, errored-request
  connections never re-served; `bench_routes` 2.71–2.80s vs 4.07–5.62s
  history; drain-tuple bug caught by pins); (3) persistent cross-run
  template cache (`outputs/.template_cache`, fingerprint over parquet
  axis + DDL, flock + atomic `.part` publish + size sidecar, keep-2;
  schema template 1.50s → 0.01s hit); (4) perf-harness SKIP contract
  (7-tuple legs, `⏸ SKIPPED`, footer `N/M passed, K skipped`, exit 0
  iff passed+skipped==total, `perf.json` warn + raw_status) —
  completed.md #568

- [`bili_table_tier_watch_display_parity.md`](tooling/bili_table_tier_watch_display_parity.md) —
  bili display parity: the sessions table's `saved` now follows the
  dashboard page's LEDGER rule (`netSaved = grossSaved − repayCost −
  summaryCost`; the old raw fold-sum disagreed 4.4× corpus-wide), plus
  spend/payback (`$43.83/$0.21`), lowercase k/m/b formats, tier-ladder
  cells (`23f/21.3k/43.0k` + ord-star, abs `13/95.6k`, growth
  `11.6k/20.0k`, act, per-session blocked `[1:6,2:4,3:1]`),
  switches/viol/proto + violation-banner removal, and a `fold@…`
  tier-watch heartbeat line distilling the ~8-line bili.log fold
  burst — completed.md #525
- [`gate_query_single_facts_table.md`](tooling/gate_query_single_facts_table.md) —
  gate_query: drop the duplicate legacy `tests` table, `tests --run` over the full
  `test_facts` (slowest first, shown/total header), `--group-by file|class|worker`
  aggregates; per-run junit copies no longer retained (index refreshed at run end,
  facts carried forward on re-parse) — completed.md #580
- [`gate_artifact_sidecar_zstd.md`](tooling/gate_artifact_sidecar_zstd.md) —
  zstd-compress gate artifacts at retain time (library-default level per
  policy #174, `copystat` keeps the reader mtime window honest) — pytest
  metadata sidecars `.json.zst` (111.7 MB = 63% of `outputs/.artifacts`;
  load-bearing for `refresh --rebuild-tests` since retained junit carries NO
  pytest properties — 6,486 testcases 0 measured), junit `.xml.zst`
  (34.2 → 5.2 MB, `runs.junit_path` rewritten for exactly the 120 compressed),
  step logs `.log.zst` (31.0 → 5.3 MB, `cmd_output` reads both forms);
  readers keep plain-first fallback, `ZstdError` skipped like
  `JSONDecodeError`; `.artifacts` 176.9 → 26.8 MB; backfill parity
  multiset-hash 369/369 runs identical (275,335 `test_facts` rows re-derived);
  caught `_test_metadata_by_node` stripping `.junit.xml` but not `.zst`
  (sidecar enrichment silently vanished for compressed junit); 94 tests green
  across test_run_gate_report/test_gate_query/test_gate_retain/
  test_report_append_convention — completed.md #548
- [`findata_misc_json_git_inclusion.md`](tooling/findata_misc_json_git_inclusion.md) —
  git-tracking criteria for `findata/Misc/*.json` operator surfaces — the
  criterion written down (track iff runtime input the code reads OR a
  human-curation carrier; regenerable triage scratch stays ignored) + audit of
  the seven whitelisted files: `duckdb_research_swap_cascade_manifest.json`
  (runtime input, read by `swap_fk_integrity.py`/`swap_convert.py`),
  `index_worklist.json`/`subsector_worklist.json` (producer docstrings declare
  them git-tracked), `retro_resolution_worklist.json` (one-shot curation, no
  generator — NEVER regenerate), `country_worklist.json` (stale 235 →
  regenerated 19,141, parked journal empty), `nic_worklist.json` (regenerated;
  old skipped:30 rode `outputs/nic_review/journal.jsonl`, since deleted —
  loss accepted), `counterparty_worklist.json` (regenerated, 0 unresolved /
  4 parked) — seven `!` exceptions at `.gitignore:57+` under the criterion
  comment; no eval-gate bullet (data files, no query-visible semantics) —
  completed.md #547
- [`misc_fix_gate_arc_maintenance.md`](tooling/misc_fix_gate_arc_maintenance.md) —
  the post-#565 maintenance sweep (stgit patch `misc_fix`, 43 files): F1
  gate-query index heal (all 9 tables constraint-less since 11-19, 137 NULL
  run_id runs; `_index_schema_defects`/`_heal_index_schema` + backup +
  parse_state rewind; `recent`/`failures` truthful again); F2 hyper_derive
  18.34 → 4.58 s (batched engine-neutral SQL; budget 12.0); F3 DuckDB cap
  as a law — `memory_cap_config()` = 2 GB + TMPDIR `temp_directory`, all
  115 connect sites capped incl. bench/research (operator struck the
  exemption) + `tests/duckdb_cap.py` conftest default, guard
  `check_duckdb_memory_cap` in the validator + pytest twin, census 0
  uncapped, 6632-pass full suite under the cap; F4 stamp-centrality
  creep root-caused to the all-universe dijkstra pass → integer hop
  histograms 70.0 → 46.1 s jobs=4 (parity asserted); F5 script-index
  `_iter_statements` (statement-list walk) 6.24 → 0.72 s, pending.md :58
  CLOSED; F6 master_query notes leg → note_search.duckdb —
  completed.md #566
- [`group_growth_gate.md`](tooling/group_growth_gate.md) —
  growth monitor promoted to blocking qa leg `group-growth-check`:
  `gate_check` fails on family-hit loss / removed merge flags / gone
  family-bearing component / empty dyads; tracked reference
  group_discovery_reference.json (post-v7: 657 components / 13,233
  companies / 2,428 family hits) moved deliberately with seed edits —
  completed.md #518
- [`perf_quick_wins_json_dumps_regex_hoist.md`](tooling/perf_quick_wins_json_dumps_regex_hoist.md) —
  residual stdlib `json.dumps` → orjson (`jsonio.dumps`) at mass-lane sites
  (agent_traces ×5 + summary print, bili_tier_watch, bili_tunewatch,
  bili_monitor; unused `import json` dropped, monitor gained repo bootstrap)
  + regex hoists (`_yaml_field_re` `@cache`, `_make_target_re` lru_cache,
  `_NAME_OK_RE`/`_SECRET_RE`/`_INDUSTRY_RE`/`_REF_LINE_RE`/`_IMG_SUFFIX_RE`
  module consts) — measured dumps 3.9–9.1×, row-loop 4.1–4.3×, hoist
  0.23 µs/call (hygiene); SECTION_RE already linear by S6, dropped —
  completed.md #504
- [`quadratic_regex_sweep_and_cleanups.md`](tooling/quadratic_regex_sweep_and_cleanups.md) —
  an AST sweep of all 366 `re.compile` sites under `helpers/` found **17 quadratic
  `\s+(?:…)$` patterns** plus `SECTION_RE` (`^\s*` crossing newlines under `re.MULTILINE`),
  ratio 3.89–4.34 per doubling, reachable at **2,616 / 2,642 / 8,530 ms** on a heading with
  an 8000-space run (`parse_newsletter`, `derive_insights._canonicalize`,
  `derive_events._clean_span`) — latent, not live (no ≥20-char whitespace run in 1,401 files;
  the OCR path is the hazard). The obvious `(?<=\s)` lookbehind is linear but drifts
  **166/19,709 spans** (lost list separators), and `\s++` does not help; the shipped
  `(?<!\s)\s+…` consumes the run so the span is identical — ladder 1.89–2.39, parity
  0/19,709. Guarded by a 13-pattern × 3-whitespace ladder at sizes ≥4000 asserting
  ratio < 2.6 (the old `SECTION_RE` guard capped at 400, where the quadratic is 1.49 ms and
  a real 524 ms @8000 newlines is invisible). Same arc: S1 note_search one walk + one hash
  pass (instrumented walks 2→1 / 3→1, fingerprints 1,674→1,398), S2 `_label_from_window`
  literal prefilter (125.7→46.0 ms, 82% of windows short-circuit, import-time guard so a new
  pattern cannot silently bypass it), S4 accumulated `str.count` for `heading_line`
  (480→395 ms), S5 the closeness advisory corrected — the "synthetic edges = 150 s Onager"
  claim was DISPROVED (1.06 s via the igraph fallback); the actual defect was a stale warning
  this path never pays, now gated by `_table_never_stamped()` — completed.md #502
- [`rusqlite_bump_rustsec_2026_0459.md`](tooling/rusqlite_bump_rustsec_2026_0459.md) —
  rusqlite/libsqlite3-sys bump clearing RUSTSEC-2026-0459 (CVE-2026-119375,
  6.8 medium, vendored bundled SQLite) from both lockfiles: rusqlite 0.32
  (desktop `findata-core`) + 0.33 (`embed_cache`) → 0.41.1 — measured FIRST
  stable minor pairing `libsqlite3-sys` ^0.39.0 (0.40.2 still ^0.38.2);
  locks 0.39.1, `cargo audit` rc=0 both, zero API fallout, embed_cache
  README re-baselined (full-pipeline 3.1–4.7×) — completed.md #498
- [`range_review_followups.md`](tooling/range_review_followups.md) —
  first three-leg review (delegation + scan + goldfish) over
  e3147ef3c..4b6f50912 as fix items R1–R14: quack bridge cut,
  connect_shared unsigned-narrowing + doc/security threat note, freeze
  chronology addendum, refresh-chain smoke leg, age-guard wiring tests,
  ty bench error escalation, pinned chain contract + S1b corpus
  fastpath, bench memory-guard tests, lanes name guard —
  completed.md #479
- [`served_store_read_funnel.md`](tooling/served_store_read_funnel.md) —
  namespace-safe served-store liveness (socket port probe on
  ProcessLookupError), wire-attach fallback in open_read_only on lock
  conflict, five raw read sites routed through connect_shared —
  completed.md #476

- [`bili_sessions_filter_first_window.md`](tooling/bili_sessions_filter_first_window.md) —
  `bili_sessions.py --since` applied on /sessions meta BEFORE the
  per-session detail fan-out (2 proxies x 75 sids = ~150 requests, 70 of
  them building rows the window hid): 10.35s -> 1.5-1.7s — completed.md #469
- [`app_server_jemalloc_promotion.md`](tooling/app_server_jemalloc_promotion.md) —
  resident app.py under LD_PRELOAD jemalloc (the #468 S3 lever): 12-min
  ABAB A/B x2, resident RSS −10-12%, wired as `make app-server` —
  completed.md #471
- [`bili_absorb_stats_display.md`](tooling/bili_absorb_stats_display.md) —
  absorb-stat display across the three bili tools (analytics CLI/JSON,
  sessions abs column + detail + JSON, tier_watch heartbeat + JSON):
  census 31 absorbs / ~195.8k tok credit / 90% avg block shrink; the
  absorb↔fold correlation — absorbs tail-anchored (zero cache trash,
  next-3 hits ~85–90%) vs folds prefix-rewriting (31–363k tok trash on
  bad folds); absorbShare + degenerate-fold signature documented —
  completed.md #452
- [`cargo_deny_superset_scan.md`](tooling/cargo_deny_superset_scan.md) — cargo-deny superset scan for `Rust/` (advisories + bans + licenses + sources via `Rust/deny.toml`; `make rust-deny` advisory leg): Rust/ scans fully clean (0 advisories incl. warnings); license gate fixed unlicensed first-party crates (AGPL-3.0-or-later via per-crate exceptions, never the global allow list), CC0-1.0 tiny-keccak allowed deliberately, unmatched MPL-2.0/Unicode-DFS-2016 dropped. cargo-deny 0.20 severity keys take scope values, not warn/deny. Desktop stays on cargo-audit (its unmaintained rows are ERROR under deny defaults; audit DB authoritative there). — completed.md #464
- [`rust_jemalloc_global_allocator.md`](tooling/rust_jemalloc_global_allocator.md) — jemalloc global allocator for the desktop tauri app: `tikv-jemallocator 0.6` under `cfg(not(msvc))`, plugged in on operator ruling after the RSS A/B trials aborted (debug build = devUrl error page; release still showed localhost error — measurement impractical). cdylib crates ruled out by measurement (cosine_knn 176 B/query churn). Verified via 527 `_rjem_*` symbols; audit unchanged. S3 app-server LD_PRELOAD parked. — completed.md #468
- [`rust_proptest_properties.md`](tooling/rust_proptest_properties.md) — proptest property suite for `cosine_knn` (8 properties × 256 cases): ordering + recomputed-cosine, all-identical-rows tie rule both paths, forced single-vs-parallel exact parity, tie parity at scale (n=5–6k, k=64–512), router at the 4_999/5_000/5_001 boundary, zero-row semantics, cosine bounds/symmetry, k-clamp. Shakedown: injected tie bug shrunk to n=2, dim=1, k=2. Workspace tests 8 → 16; rides rust-test leg. — completed.md #465
- [`desktop_lock_advisory_remediation.md`](tooling/desktop_lock_advisory_remediation.md) — desktop lock warnings family: S1 `cargo update -p tokio -p yoke-derive` + green build cleared the unsound tokio row and the yanked yoke-derive row (7 → 5 findings). S2/S3 reframed the rest: lock already has zbus 5.19.0 — RUSTSEC-2026-0370 `patched = []` (fix = zbus 6.0, not targeted by tauri-plugin-opener); proc-macro-error + glib unsound pinned by tauri 2.12's gtk 0.18. All ACCEPT-RISK documented; S4 desktop deny.toml dropped. — completed.md #466
- [`rust_cargo_llvm_cov.md`](tooling/rust_cargo_llvm_cov.md) — cargo-llvm-cov one-shot measurement, closed MEASURED-NO-ACTION: cosine_knn lib 73.86% (uncovered = PyO3 wrappers only, Python-tested), embed_cache lib 100%, trial bins 0% by design; parallel path fully exercised by the proptest suite. No standing leg — it would measure trial-bin noise. — completed.md #467
- [`rust_rayon_parallel_cosine_knn.md`](tooling/rust_rayon_parallel_cosine_knn.md) — Rayon parallel top-k for `cosine_knn` (threshold ≥5k rows) + divan benchmarks: 3× speedup at 100k+ rows (1M rows: single 696 ms → parallel 209 ms), single-threaded at production 717 rows (460 µs). Perf gate `cosine_knn_ratios` guards silent abi3 fallback (ratio collapses to ~1.0). Replaces numba `prange` crossover target (1.94× at ≥500k rows) with rayon 3.3× at 1M rows. No criterion — divan only. — completed.md #448
- [`rust_language_tooling.md`](tooling/rust_language_tooling.md) — Rust/ language tooling — fmt/clippy/test/audit gates, install hook, toolchain pin for the production-carrying `Rust/` workspace: `Rust/rust-toolchain.toml` (1.99.1 + components; both were MISSING — cargo fmt/clippy refused), `rust-fmt` + qa lint_gates format test, `rust-clippy`/`rust-test` advisory legs (clippy first run 23 style-grade warnings, `-D` deferred), cargo-audit extended to `Rust/Cargo.lock`, `rust-install` (12 s release + purelib copy), SCRIPT_KNN_STRICT qa hard pin (vanished `.so` fails qa instead of silent numpy fallback), rule.json + PRODUCT_FAMILIES Rust teeth — completed.md #446
- [`parallel_parquet_export.md`](tooling/parallel_parquet_export.md) —
  4-worker cursor pool for the parquet mirror export loops (sqlite export
  4.7→0.85 s); three duckdb 2.0 traps recorded (cursor USE non-inheritance,
  concurrent cursor() refusal, wire-pool result-stream breakage → wire-served
  stores stay serial via is_served guard) — completed.md #435
- [`jemalloc_adoption.md`](tooling/jemalloc_adoption.md) — jemalloc preload:
  duckdb 2.0 dropped its bundled allocator (zero jemalloc symbols, probed);
  `JEMALLOC=1 make <target>` opt-in block + unconditional env prefix on the
  three resident llama-server launches + quack-start; A/B time-neutral,
  peak-RSS parity requires tight decay (30s-decay preset inflated short-leg
  RSS +7–11%) — config law shipped as `dirty_decay_ms:0`; resident-benefit
  thesis deferred to the next sidecar restart live trial — completed.md #436
- [`mojo_12_adoptions.md`](tooling/mojo_12_adoptions.md) — Mojo 1.2 toolchain
  adoption census (DEFERRED, kept as new-code guidance): 1.0→1.1→1.2 trail
  absorbed, negatives re-verified (no `mojo test`/`format --check`/
  `parallelize`), pattern matching PROVEN with probe evidence + 4 new-code
  traps; retro-ports ruled not worthwhile — completed.md #437

- [`review_preannotate_hints.md`](tooling/review_preannotate_hints.md) —
  automated carrier pre-annotation with recommended hints — every review
  sitting auto-runs `annotate_surface` for its surface (S1; default-on
  `--preannotate`, idempotent per key, non-fatal) and marks the carrier-
  recommended verb with `★ recommended` in the menu/packet (S2;
  `carrier_verdict` → per-surface mapper). Captures the already-landed
  decisions-preannotate/menu/carrier work as S0 — completed.md #425
- [`review_menu_prompt_driven.md`](tooling/review_menu_prompt_driven.md) —
  prompt-driven review menu — one crisp-choice surface for every
  human-in-the-loop queue: `review_menu.py` input backends over the
  `review_kit` spine (S1), relations/quotes/NIC adoption (S2),
  `coverage_ledger.review` + `security_findings.triage` (S3), OCR +
  markdown-parse checklist walkers (S4), docs (S5); demoed live on the
  relations queue; AC#1 journal equivalence — completed.md #424
- [`ocr_review_lanes_7b122d915_e3147ef3c.md`](tooling/ocr_review_lanes_7b122d915_e3147ef3c.md) —
  review lanes: separate Lane A semantic findings (OCR delegation) from
  Lane B mechanical scan findings, with sqlfluff formatting rules down-ranked
  into a `cosmetic` lane below Low and a floor that keeps every finding listed
  (collapsed counts + file list); `ocr_review.md` §4 severity table gains the
  `cosmetic` row + anti-inflation rule 3; `review_scan.py` lane labels +
  `repeat_ledger.json` repeat history keyed by line-free fingerprint; measured
  on `7b122d915..e3147ef3c`: 113 scan findings → 21 ranked + 92 collapsed —
  completed.md #432
- [`tui_perf_sparkline.md`](tooling/tui_perf_sparkline.md) —
  search TUI perf-trend sparkline — the report screen becomes a
  regression detector off data it already had: `_parse_seconds` +
  `sparkline_text` + `perf_ratio_history` (per-benchmark `time/budget`
  across runs) and `gate_pass_rates` (run score line, else `✓ OK` count,
  `None` never `0.0`); `#rep-spark` mounts Textual `Sparkline` rows with
  the glyph caption as the always-on fallback; zero live-gate calls;
  75 → 87 tests; live 26 benchmarks (worst `route_graph_stats` 1.05×)
  and 120 qa runs — completed.md #422
- [`bili_watchers_observability.md`](tooling/bili_watchers_observability.md) —
  bili watcher suite — live tuning observability for the billion-context
  proxy: `bili_tunewatch.py` (one-pass scan; per-session eras, every fold
  with REAL context drop from `[acp-usage]` lines — the proxy's own
  compress-obs shrink% understates badly, measured 4% vs 28.5% — and quota
  burn), `bili_monitor.py` (continuous baseline-vs-delta; events.log,
  snapshots, burn series, heartbeat, `monitor.exit`), `bili_watch_event.py`
  (block until next fold/T1), `bili_thresh_replay.py` (replay every nudge
  evaluation across T1 thresholds — 3,043 evals / 10 sessions; the direct
  instrument for the `nudgeGrowthTokens` decision), `bili_status.sh` /
  `bili_stop_monitor.sh` (process-NAME match, never `pkill -f`);
  `bili_logpath.py` `/proc` cwd discovery. Post-landing fix: watch_event's
  45 s follow-on tail ran even with no event (48 s no-event latency) —
  gated on `hits`. All tools read-only — completed.md #414
- [`doc_leg_embed_cache_persistence.md`](tooling/doc_leg_embed_cache_persistence.md) —
  doc-leg embed cache: S1 persist + surface writes (CachedEmbed attach
  failures loud + lazy re-init every 128 misses; summary `[OFF — …]`
  marker) after a concurrent writer silently uncached 377 doc embeds;
  S2 per-section carry (byte-identical `_doc_basis` reuses stored vectors,
  rows/anchors rebuilt fresh, model-stability gated) — a 30-line
  completed.md edit re-embeds ~2 sections, not ~400 — completed.md #410
- [`range_review_1fda0c158_6182cd2c7.md`](tooling/range_review_1fda0c158_6182cd2c7.md) —
  range review `1fda0c158..6182cd2c7` — 43 findings (9 H / 19 M / 15 L) +
  review-apparatus fixes (selection-teeth proof, exclusion roster,
  `_schema` mirrors); absorbs all 48 commits of the September arc —
  completed.md #394
- [`range_review_two_ranges_2026-10-14.md`](tooling/range_review_two_ranges_2026-10-14.md) —
  combined two-range review remediation (`205a2c719..a4b3e5f81`, 39 findings;
  `63e04dbde..e06b32798`, 72 findings; zero double-reports, all scan mediums
  false-positive): dead `.txt` pointer, `store_sweep` absent-store crash guard
  (executed proof + mutation-checked test), stale build label, two status flips,
  vacuous-assert fix (which exposed a false test premise — `<script>` is valid
  FTS5), dead `proposals/` pointer; R2 security Highs already healed (SNAP-1,
  XSS sanitize + delegated listener); `_schema` mirrors admitted to both review
  legs + db_sync review doctrine — completed.md #392
- [`range_4fd3a20f_review_remediation.md`](tooling/range_4fd3a20f_review_remediation.md) —
  range review 4fd3a20f..0805d829c remediation — all 13 slices executed:
  S1 corpus-cache v3 (B1 blocker), S2/S3 in-literal noqa relocation +
  span-walk fix, S4 CSR swap-pattern + honest verify, S5
  symmetric-convention one-home + live-DB repair, S6 person_names
  word-boundary trust matching, S7 schema_dump engine-keyed shadow
  allowlist, S8 probe-test deletion, S9 selection boundary + deletion
  census, S10 dirty-gate patch-union scope, S11 freshness range
  recording, S12 stale-path sweep, S13 scan-leg suppressions + the
  39-site B608 closing-line sweep; low tier 7 done / 7 parked with
  per-row dispositions — completed.md #382
- [`notes_gemma_adoption.md`](tooling/notes_gemma_adoption.md) —
  notes gemma adoption — the trial winner's shape live: edge-enriched
  lexical leg (ticker + edge_context, rare-first @ 900) + gemma
  query/section vectors (pure-prose prefixed basis) + RRF k=60; 17,263
  npz vectors seeded into the production cache (zero re-embeds);
  `guard_gemma_stamp` refusal semantics; bank gate 41/75 (the recorded
  trial number) — completed.md #369
- [`granite_sidecar_selector.md`](tooling/granite_sidecar_selector.md) —
  granite sidecar preference — third leg on the unified binary (:8733),
  `GRANITE_EMBEDDER=auto|sidecar|process` failsafe-first; quiet 2.86/s
  vs in-process 2.08/s, 4.4× under 4-way parallelism, S3 verdict
  accept-drift; supersedes #366 (filed + parked DEFERRED, revived
  same-day on the trivial-RSS trigger) — completed.md #370
- [`review_scan_leg.md`](tooling/review_scan_leg.md) —
  native scan leg — repo-managed scanners (bandit/shellcheck/sqlfluff/
  semgrep/osv) over the review range on head-materialized content;
  NOQA_MAP + house-config adjudication; rule.json scoping shared with
  the delegation leg; both rosters durable under `outputs/reviews/`;
  golden ranges green — completed.md #371
- [`notes_query_side_levers_trial.md`](tooling/notes_query_side_levers_trial.md) —
  notes query-side levers trial — the pre-adoption trial behind the notes
  flip: bm25 column boosts + edge enrichment on a derive-seeded bank, then
  granite-vs-gemma hybrid arms. Definitive full-pool verdict
  `hy_gemma_enriched` 41/75, +11 over shipped, replicated exactly from the
  quick pool. Enrichment is the lever (20->31); column boosts a measured
  NULL across three runs; vector-basis enrichment rejected (edges
  homogenise sections — lexical field only); composition flat above cap
  900. Adoption landed separately — completed.md #377 (see #369)
- [`checklist_leg_review.md`](tooling/checklist_leg_review.md) — host review
  of the 108 reviewable Python files against the OCR checklist, by checklist
  group. The off-gate ruff rulesets are the mechanical proxy — a whole
  checklist's worth of classes the standing gate cannot see. 536 off-gate
  findings on changed lines → 2 real defects (an unclosed handle in the
  rollout ingest; a dropped exception cause), both fixed with
  mutation-verified teeth; 65 adjudicated benign. The judgement-led classes
  are named as unreviewed, not claimed clean (completed.md #381)
- [`review_pass_findings.md`](tooling/review_pass_findings.md) — six slices
  from the `95caed4de..a7972551d` review, all one failure shape: *the tool
  reports success while having done less than it claims*. Restore the dead
  bandit leg (>50 `.py` files — bandit's stdout progress bar broke
  `json.loads`); stop the false green when a leg fails; fix the noqa span
  walk (12-line cap truncated adjudicated directives; the first fix moved the
  string walk but left the paren walk capped, so semgrep still reported all
  three sites); and stop silently losing the durable roster on a symbolic
  `--to` while exiting 0. Scan over the full arc: 31 findings → 14,
  semgrep 15 → 0, deps scanned 179 → 244 (completed.md #380)
- [`lockfile_coverage.md`](tooling/lockfile_coverage.md) — scan both lock
  files and admit them to the review roster, so a dependency vulnerability is
  both seen and handed to a reviewer. The repo runs two package managers
  (frontend/ bun, desktop/src-vue npm) and only the npm lock file had a
  parser, so the bun side had zero dependency-vuln coverage; and rule.json
  excluded lock files, so the one osv finding of the arc sat unowned since
  2026-10-07. osv 179 deps/1 vuln → 244 deps/0 vuln; selection 185 → 187.
  Two mechanics worth remembering: removing an `exclude` does NOT admit a
  path (1.12.11 needs the explicit `include` past the extension gate), and
  bun's text lockfile is JSONC with trailing commas, so it needs a
  string-aware strip — a regex corrupts integrity hashes (completed.md #379)
- [`review_scan_followups.md`](tooling/review_scan_followups.md) —
  review scan follow-ups — `_rule_scope` fail-open fallback (it raised
  `UnboundLocalError` and killed the leg when `review_selection` is
  unimportable); the statement-span noqa gate given the tests it shipped
  without; `--from/--to` on both legs + the `REVIEW_RANGE_ARGS` macro. The
  finding worth keeping: the paren-only span walk could not reach a noqa
  on a multi-line f-string, so adjudicated B608 findings surfaced in
  rosters — bandit cites the string's first line, ruff honours a
  directive on the closing line — completed.md #373
- [`gate_query_sql_fragment_registry.md`](tooling/gate_query_sql_fragment_registry.md) —
  gate_query SQL fragment registry — the two ternary filter clauses route
  through `_FILTER_CLAUSES` + `_filter_clause(table, key)`, so a fragment
  can only enter by allowlist; the literal-join and `?`-placeholder sites
  are the documented canonical pattern. Records the two-anchor noqa
  placement rule and the three column-alias defects a green linter did
  not catch — completed.md #374
- [`noqa_in_sql_literal_lint.md`](tooling/noqa_in_sql_literal_lint.md) —
  noqa inside a SQL literal — a blocking static_checks family, because a
  directive inside a SQL string is query text and DuckDB rejects it.
  Swept first (43 in-literal hits repo-wide, zero in SQL, so blocking
  with no grandfather list); tokenize-based because source-segment
  extraction reports 76 false positives on concatenated literals.
  Carries the PEP 701 vacuous-zero finding — completed.md #375
- [`convo_embed_gc_stamp.md`](tooling/convo_embed_gc_stamp.md) —
  convo cohort embed-gc stamp — the only cohort in `DEFAULT_REFS` with
  no `stamp_sql`, so rollback insurance was disarmed for 77% of the cache
  by row count; the stamp was in `convo_meta` all along, just never
  queried. Inert today (single-model granite equals the stamp), armed for
  the next migration — completed.md #376
- [`schema_ddl_review_surface.md`](tooling/schema_ddl_review_surface.md) —
  schema DDL review surface — all 14 `memory/` DBs dumped
  deterministically to `schema/<engine>/` (magic-byte classification,
  shadows excluded, digest header); blocking `make qa` drift gate with
  fresh-clone SKIP; rule.json additive include; per-engine sqlfluff —
  and two catches: the golden's vacuous `0 kept` (sqlfluff 4.x emits
  `start_line_no`) and the 298→9 layout-noise resolution via a
  `schema/.sqlfluff` format contract — completed.md #372
- [`script_search_gemma_adoption.md`](tooling/script_search_gemma_adoption.md) —
  script_search gemma adoption — EmbeddingGemma-2 Q8@512 vector-primary
  for scripts: D3 sidecar client + per-surface selector (granite default
  untouched), vector-only mode + identifier router, both-sides
  prefix/stamp contract tests, 54-q bank gate (live intent 0.964, ident
  8/8) — completed.md #363
- [`memory_search_gemma_migration.md`](tooling/memory_search_gemma_migration.md) —
  memory_search gemma migration: per-surface selector (`MEMORY_EMBEDDER`)
  + `guard_gemma_stamp`, gemma prefix basis (shared `_gemma_basis`
  recipe), STAMP-KEYED query side (the granite-hardwired fallback would
  have silently bm25-degraded a gemma-stamped index), embed-gc
  stamp-following Ref; 90/90 live, recall sanity green — completed.md #367
- [`company_embeddings_gemma_trial.md`](tooling/company_embeddings_gemma_trial.md) —
  company gemma trial: 41-question three-way bank (vss / neighbors-peers /
  graph-derived relations), scratch granite+gemma arms; pre-registered
  rule's narrow HOLD overridden by the facet-expanded record (full ledger
  gemma 32/41 vs 31/41, relation-subsidiaries — the harder slice — 5/6 vs
  3/6, calibrated space vs granite's compressed one; counterweights kept)
  and ADOPTED: full per-surface acceptance set live (1,192 rows gemma/512,
  live gate == scratch arm, gc 0 dead / granite retained, graph-rebuild +
  snapshot, peer-edge relabel) + the fp `length(BLOB)` fingerprint fix —
  completed.md #368
- [`llamacpp_unified_server_build.md`](tooling/llamacpp_unified_server_build.md) —
  one owned llama.cpp build for both server legs (pinned `78651c4` +
  vendored qwen2vl head_dim patch — upstream still unfixed; the two
  scratch builds were mutually exclusive): `vendor/llamacpp/` recipe +
  PROVENANCE, `make llamacpp-build/-health`, Makefile rewire, maint-time
  stamp-vs-sidecar warning; executed same day, dual-load cutover proof —
  completed.md #364
- [`improvs_backlog_record.md`](tooling/improvs_backlog_record.md) —
  improvs backlog record — the 2026-10-05 backlog (21 rows, 5
  categories) recorded into the perpetual tracker, then the gitignored
  working copy folded away (no fresh file ever) — completed.md #348

- [`system_one_typed_judgment_framework.md`](tooling/system_one_typed_judgment_framework.md) —
  System One typed-judgment framework — the reusable second source for triage
  queues: typed client (`noul`/`choice`/`score`, `ab()` with per-carrier keys,
  cost-capped, cached), sitting A/B block + non-terminal `second-opinion`
  journal line, S6 "no key, no show" as executable registry, S7 question
  pinning; AC#2 closed with 0/56 per-item verdict diffs vs the eval-v3 record
  and both key-dispute items flagged, $0 ledger — completed.md #345

- [`provider_drift_glm_mercury.md`](tooling/provider_drift_glm_mercury.md) — provider-drift — mercury-decide bit-stable ×3 same key, GLM lane drifted same window (admit 3→0, 5 fact flips); decision: GLM = discovery/extraction, mercury = rubric cross-check — completed.md #341

- [`memory_search_sidecar.md`](tooling/memory_search_sidecar.md) — one FTS5 sidecar over the three harness memory pools (zcode/prime/opencode, 86 rows) + `memory_query.py` CLI with kind filter and stale-warns-and-answers — completed.md #352

- [`jev_pilot_maintenance_gaps.md`](tooling/jev_pilot_maintenance_gaps.md) — S2 evidence executed (WorkflowEvals agent_trace: flash 0.8568 ≈ genuine Jev 0.8612 > mercury-2 0.7829; preference flash > free-jev > mercury-decide > paid jev); S1/S3–S5 + mercury producer deferred — completed.md #349

- [`typed_trace_contracts.md`](tooling/typed_trace_contracts.md) — typed trace contracts — frozen contract dataclasses for the star schema, `@register_parser` harness registry, warn+count validate-at-ingest, `load_log.rows_ok/rows_rejected/unknown_fields`, synthetic fixture tests and `report --legs validation` — completed.md #335
- [`trace_quote_citations.md`](tooling/trace_quote_citations.md) — agent-trace citations — stable `agent-trace:<harness>#<kind>:<id>` resolver, two-run anchor-stability census (all listed ids 100% stable), `--sweep` doc reference-rot mode, §12 citation convention — completed.md #336
- [`markdown_fold.md`](tooling/markdown_fold.md) — doc/ `.txt` → `.md` conversion sweep — the last 12 prose `.txt` under `archive/` converted (S1, content verbatim + lint-blocking formatting only), 67
  inbound references repointed incl. the regenerated desktop doc-browser fixture (S2), 0 md-lint + frontmatter corpus + lifecycle + `search-fresh` rc=0 (S5) — finished the migration opened in `4e1ec8f32` / `711c9a32a`; the 38 `findata/**` item-#11 stubs untouched (vault is writer-owned) — completed.md #346
- [`trace_error_forensics.md`](tooling/trace_error_forensics.md) — trace error forensics — `error_message` on the request fact (contract + zcode extract + ALTER migration; populated on non-completed rows only), synthetic error-row fixture with extract mapping pins, `report --legs column_dispositions` printing the §9.4.2 three-way labels   (provider-absent / harness-wired / class-gated) — completed.md #337
- [`model_analytics_self_contained.md`](tooling/model_analytics_self_contained.md) — spend-loader self-containment — legacy `zai/opencode_usage_query` clients vendored verbatim into `helpers/analytics/model_analytics.py` (sole rename `_zai_parse_range`), AST import ban + fresh-clone simulation, spend parity proven identical — completed.md #357
- [`zcode_rollout_step_ingest.md`](tooling/zcode_rollout_step_ingest.md) — zcode rollout step ingest — `load rollout` → new `fact_model_step` (disjoint requestId space, normalized token contract, capped heads), step-grain report legs (reasoning content, compaction cadence, searchable step errors), token-parity invariant + aggregate-leg byte-invariance guard + seventh anchor-stability column, `fact_log` SCHEMA restoration + `string_agg` determinism fixes — completed.md #358
- [`zcode_conversation_ingest_repair.md`](tooling/zcode_conversation_ingest_repair.md) — zcode conversation ingest repair — harvest model normalization (14 dict shapes → 5 strings, one-shot 7,670-value corpus migration), `full`-kind conversation preference with partial marking, responseId-less error rows searchable, `convo_union.py` retired — completed.md #359
- [`shared_query_vector.md`](tooling/shared_query_vector.md) — share one query vector across the master_query fan-out — parent embeds once (`make_query_vector`), `--query-vector` threads it to the doc/script/convo subprocess legs (no flag = standalone path), `(model_label, dims)` stamp check with own-embed fallback named in status; 4 model loads → 1 per hybrid query, shared-vs-own vectors bit-identical — completed.md #360
- [`duckdb_kill_recovery_test.md`](tooling/duckdb_kill_recovery_test.md) — DuckDB kill recovery tests — SIGKILL-mid-write subprocess pytest contracts for synthetic `convo_search`/`agent_traces` stores: committed-prefix/all-or-nothing reopen invariants, rerun convergence, duplicate-PK guard, and soft WAL replay cost bound — completed.md #338
- [`gate_wall_time_reclaim.md`](tooling/gate_wall_time_reclaim.md) —
  gate wall time reclaim — measurement-first de-flake of the qa/advisory/perf
  surface: the filed xdist worker cap inverted by measurement (suite packs 3.9x
  on 4 workers; the real cost was sequencing, fixed by `Step.exclusive` —
  pytest runs after the cheap-leg pool drains), TMPDIR defaulted to disk
  scratch (tmpfs memory pressure + zswap collision), the maint-chain
  "creep" identified as co-run contention (unshimmed test fails at step 1),
  `snapshot_check` re-budgeted 6.0 → 9.0 with standalone evidence,
  `gate_query --slowest` rank fix, and the `refresh` per-run ingestion
  batched (~7,400 single-row DuckDB INSERTs → Arrow; 35.94s → 0.45s per new
  qa run, ~80x) — with the don't-repeat invariants in §10. Quiet box: qa
  219.6s (11/11), advisory 172.1s (11/12), the pytest leg uncontended and
  its junit timings analysis-grade — completed.md #331
- [`c901_d1_split_batch1.md`](tooling/c901_d1_split_batch1.md) —
  C901 D1 splits batch 1 — the three P2.2-safe ruling masks split
  extraction-only (`csr.try_shortest_path` → _hit_fresh/_cache_lookup/_generation_ok;
  `extract_relations.`process_pattern_matches`` → _queue_unresolved/_resolve_target/
  _process_match; `review_selection.main` → _in_family/_family_traffic/
  _selection_teeth/_print_freshness + helper tests); stale-hit-must-not-reload and
  the noise gate carried verbatim; the P2.2 fold-collision exclusion retracted
  (the arc was doc-only) — completed.md #327
- [`c901_d1_split_near_duplicate_notes.md`](tooling/c901_d1_split_near_duplicate_notes.md) —
  near_duplicate_notes split behind a parity fixture — `query.near_duplicate_notes`
  (129 lines, mccabe 12) → _collapsed_note_matrix/_pair_mask/_scan_top_pairs;
  `helpers/graph/fixture_note_embeddings.py` seeds a tie lattice (two bit-identical
  1.0 pairs, four at 0.96, (c,d) index-reversed so the orientation swap is
  load-bearing), multi-section path, zero vector; parity 88 rows byte-identical
  across seeds {0, 1, 7}; the 4× prune witnessed through the `stats` seam, never by
  parity (the return value is invariant to buffer size) — completed.md #328
- [`duckdb_transient_lock_retry.md`](tooling/duckdb_transient_lock_retry.md) —
  conjunctive transient-lock classifier + pinned 50→800 ms ladder wired at
  all production openers, and `io_lock`/`open_read_only` coordination: long
  writers (convo rebuild ~2 min, graph stamp, bench ETL, db_maint
  checkpoint) hold LOCK_EX across the compute window while readers queue;
  two real-subprocess cross-process tests — completed.md #319
- [`duckdb_long_holder_backoff.md`](tooling/duckdb_long_holder_backoff.md) —
  the 60 s reader ladder for multi-minute holders:
  `_EXTENDED_RETRY_DELAYS_S = (2.0, 10.0, 48.0)` beside the untouched
  1.55 s default, wired into the four reader CLIs the #319 arc missed
  (`connect_memory_read_only` for `memory_query`/`search_tui`,
  `note_query`, `master_query` maint leg), plus memory_search WRITER
  coordination (`_memory_writer_conn` takes LOCK_EX across the window so
  readers queue instead of failing; `--check` uses the reader path;
  absent stores answer empty instead of raising) — completed.md #540
- [`signal_sweep_forward_return_cache.md`](tooling/signal_sweep_forward_return_cache.md) —
  `signal_sweep::sweep` 55.077 s → 17.10 s live: `_forward_return`
  memoized by `(ticker, t, h_bars)` (2,749,949 calls over ~65k distinct
  keys = 42× redundancy) with `edges_as_of` reused per quarter, 0 parity
  diffs over 90 summary + 36 date rows; R14 closed with a hermetic
  `smoke` subcommand + `make signal-sweep` / `signal-sweep-smoke` —
  completed.md #541
- [`database_contention_window_minimization.md`](tooling/database_contention_window_minimization.md) —
  "open with intent, hold locks minimally" made structural: estate census
  (sqlite + duckdb + cross-store nesting map) → the stamp lane swaps (live
  file never RW; 71/71 readers served through a live 2m30s stamp) and the
  convo rebuild runs three intent-scoped windows with embed + FTS lockless
  (~11 s of duckdb windows in a 29 s hot rebuild); reentrant swap-temp bug
  fixed — completed.md #321
- [`duckdb_pin_reconciliation.md`](tooling/duckdb_pin_reconciliation.md) — DuckDB pin reconciliation — uv.lock re-resolved 1.5.5→1.5.6 (gitignored per-machine state; venv/lock agree so `make install-dev` can't downgrade), the stale 1.5.4 doc pins annotated historical, and the duckdb-rs version/ICU coupling banked for any future Rust decision; the 2.0 gate dropped — single-writer / multiple-readers accepted — completed.md #315
- [`agent_traces_store.md`](tooling/agent_traces_store.md) — Proposal: agent behavioral-trace DuckDB (`agent_traces.py`: zcode/opencode/prime loaders, ~127k rows, 10 report legs incl. tool economics, agentic depth, context lifecycle, delegation; provider-keyed oc dedupe; recovery feeds gone-from-disk recorded) — completed.md #297
- [`convo_search.md`](tooling/convo_search.md) — Convo search — the harnesses' own deleted history made queryable: 141-file parquet corpus (96,907 rows) from three harnesses + seven snapshots, pointer/snippet/vector index (53,423 rows) with an FTS5 sidecar, hybrid RRF query + search_tui lane 4, `make convo-fresh`; three performance defects found by measurement (45-82 min insert → 2 min, 3m24s incremental → 8.6 s) and a compaction guard on the row_no pointers — completed.md #304
- [`dirty_gated_corpus_validation.md`](tooling/dirty_gated_corpus_validation.md) — Dirty-gated corpus validation — YAML/schema/OKF legs over the git-status dirty set (~1.55 s → ms, ~30×); lifecycle stays full; default flipped with a maint-full `--full` backstop; weakened guarantee documented in-test — completed.md #260
- [`fastjsonschema_split_track.md`](tooling/fastjsonschema_split_track.md) — Fast validation engine by default, `--strict` opts into jsonschema — 431 µs → 25 µs per validation with 1456/1456 verdict agreement; maint-full advisory `--report` twin; pin + uv lock — completed.md #261
- [`gate_latency_followups.md`](tooling/gate_latency_followups.md) — Gate latency follow-ups — syntax/chokepoint/data_format/sqlite/js/shebang legs gated via py/js scopes with scope-driven iteration (`--dirty` 0.52 s vs `--full` 5.48 s); hygiene refined to in-scope staleness; dead import dropped — completed.md #262
- [`validator_lint_cleanup.md`](tooling/validator_lint_cleanup.md) — Validator lint cleanup — `check_data_format` C901 14 and `check_frontmatter_schema` C901 15 split into named extractions + S607 annotated; extraction-only, verdicts untouched — completed.md #263
- [`snapshot_fresh_gate.md`](tooling/snapshot_fresh_gate.md) — Snapshot freshness pre-gate — generation-only `--quick` over sqlite + DuckDB pairs (0.57 s vs 7.34 s full `--check`); qa `snapshot-fresh` step + `make snapshot-fresh` target; parameterized `COPY TO ?` gotcha recorded — completed.md #264
- [`search_tui_ux_pass.md`](tooling/search_tui_ux_pass.md) — search_tui UX pass — busy indicators (query overlay, monitor row spinners + busy-guard), report panel overhaul (timed headers, worktree copies, collapsed run tree, verify/integrity histories, writer append tests), theme-aware verdict colors — completed.md #265
- [`skylake_igpu_eval.md`](tooling/skylake_igpu_eval.md) — Skylake iGPU eval — HD 530 measured on real corpus data (25.4 MB matrix/36k edges/24.9 MB corpus): routing unchanged (nothing >50 MB), GPU banked — f4@g64 1.89× above copy-ceiling, roofline 1.44→16.5× (ALU-per-byte), hetero co-exec REFUTED on unified memory, zeMemAllocShared zero-copy ADOPTED (upload 2.12×); kernels+harnesses at Mojo/src/gpu, shim vendored, revisit triggers recorded — completed.md #257
- [`advisory_gate_perf_reports.md`](tooling/advisory_gate_perf_reports.md) — Advisory gate perf + report format — tier-walk longest-chains (61s→1.0s render), `listed_on_index` out of BOTH chain views (``CHAIN_FORBIDDEN``, n 2,508→1,735), `--dist=loadgroup` makes xdist_group real (live-invariants 95–226s→60.4s stable), Started/Elapsed in every gate-report header + console pass/fail table embedded verbatim; day-bomb staleness fixture + tui-extra env trap — completed.md #255
- [`review_kit.md`](tooling/review_kit.md) — Review kit — journaled sitting workflow for every triage queue (journal/parking/batch-confirm spine, relations+quotes sittings with DB-resolved targets, export-side parking for country/subsector/counterparty worklists; retro_resolution deliberately unwired) — completed.md #252
- [`mojo_footprint_repair.md`](tooling/mojo_footprint_repair.md) — Mojo footprint repair — 1.1.0 stdlib path migration (alias→comptime ×3, std.gpu→max.gpu, asyncrt→_asyncrt) across 6 bench/common modules, offline diagnosis via compiler probing + std.mojoc container (MPKG magic, zstd at byte 96), release-notes audit of both renames, mojo-build red→green with byte-identical format — completed.md #247
- [`search_tui.md`](tooling/search_tui.md) — Search TUI — one terminal front door over the five search surfaces (docs/scripts/notes/code/literal lanes, call-chain drill-through, index monitor) — completed.md #242
- [`search_tui_semantic_notes.md`](tooling/search_tui_semantic_notes.md) — Search TUI semantic notes lane — cached f32 cosine + BM25 RRF60, staleness fallback, pre-warm, and 62.7 ms warm median — completed.md #294
- [`code_duplication_consolidation.md`](tooling/code_duplication_consolidation.md) — Proposal: Code duplication consolidation — ripwire --clones map to shared scaffolds (rebuild_common.py CLI/report/staleness/backup/embedder core, derive_cli.py args/stale-gate, pdf_local single-owner of the liteparse normalization block, verify_notes YAML primitives, run_pinned_pool for the bench probe); dup 15.0→14.5%, quality-delta gating 28→0, 3 inspected-and-rejected families recorded — completed.md #216
- [`corpus_uniformity.md`](tooling/corpus_uniformity.md) — Proposal: Corpus uniformity — doc/ five-class taxonomy (okf/ + design/), template seeds + PAIRINGS guards, kind='ts' script_search footprint, proposal frontmatter contract (36-file backfill), prettier + ruff-format gates — completed.md #190
- [`markdown_lint_adoption.md`](tooling/markdown_lint_adoption.md) — Proposal: Adopt markdownlint-cli2 — markdown lint gate for doc/ prose + findata Tier-1 defects (MD037 truncation writer + EOF-newline guards fixed at source, permission-gated 524-note backfill, 7 reprint editions quarantined for the reprint-recovery arc), promoted into the qa gate — completed.md #191
- [`md_lint_cache.md`](tooling/md_lint_cache.md) — Proposal: md-lint stale-scan cache — verdict sidecar keyed by content + config hash + cli2 version, symlink-mirror subset scans (cli2 globs-additive trap; search-fresh-epoch shortcut rejected), warm gate 16.8 s → 0.24 s — completed.md #192
- [`libyaml_adoption_and_regex_hotspots.md`](tooling/libyaml_adoption_and_regex_hotspots.md) — Proposal: libyaml C load/dump via shared frontmatter helper + derivation regex collapse (derive_themes `in` tests, derive_events literal prefilters, extract_relations hoist) — derive_insights 3.5–3.7 s → 2.2 s, derive_events → 0.8 s, 0/1243 parity — completed.md #193
- [`shared_corpus_incremental_derive.md`](tooling/shared_corpus_incremental_derive.md) — Proposal: Shared corpus and incremental derive — one walk and stale skip for `findata` (`1243` `5× rglob+ yaml` `→` `Corpus` `DB` `28 MB` `blake2b 8` `shard` `1080` `stale` `0.12s` `advisory` `8+2` `0` `WARNING`) — completed.md #194

- [`mcp_tool_eval.md`](tooling/mcp_tool_eval.md) — mcp_tool_eval.md — codebase-memory-mcp hygiene audit (Aug 2026)
- [`doc_search_embeddings.md`](tooling/doc_search_embeddings.md) — Content-Addressable Doc Search — FTS5 + hybrid embeddings over doc/ — completed.md #148
- [`note_section_search.md`](tooling/note_section_search.md) — Proposal: Note section search — per-H2-section vectors for note_search (14,500 section rows, note-level BM25 dedup + note-best cosine fusion, AND-first/OR-fill candidates, deep-content probe past the 512 cap) — completed.md #209
- [`doc_browser.md`](tooling/doc_browser.md) — Doc Browser & Search — web UI for the doc/ corpus
- [`perf_improvs.md`](tooling/perf_improvs.md) — Performance review — project-wide hotspots
- [`perf_optimization.md`](tooling/perf_optimization.md) — Perf optimization plan — `make perf` hotspots: link-prediction, extract_relations, pdf layout-off — completed.md #163
- [`mojo_regex_via_python_interop.md`](tooling/mojo_regex_via_python_interop.md) — Mojo regex via the Python `regex` bridge — 51-case file-driven battery, ~2.5% overhead on real work — completed.md #180
- [`temporal_analytics.md`](tooling/temporal_analytics.md) — Proposal: Temporal Analytics — REPORT=temporal — completed.md #150
- [`tech_avenues.md`](tooling/tech_avenues.md) — PROPOSAL: Technology avenues — databases, YAML richness, graph, MCP exposure — completed.md #124–#129
- [`docs_consistency_audit.md`](tooling/docs_consistency_audit.md) — Documentation consistency pass — README/procedures/schema/Makefile-guidance repairs vs code+DB ground truth (R/M/S/F/D/E/P/U findings) — completed.md #167
- [`graph_docs_ui_polish.md`](tooling/graph_docs_ui_polish.md) — Proposal: Lens + Reading Room UI polish — graph widget overhaul, edge-filter rendering policy, Desk-register buttons, reader width/focus — completed.md #168
- [`parallel_cold_embed.md`](tooling/parallel_cold_embed.md) — Proposal: parallel cold embed — pinned spawn pool (4×1T) for the bge-small llama.cpp path; cold note_search 16m13s → 6m01s, cold company → 4m46s; measured-not-adopted record (packing/threads/EPP/unpinned-collapse) + deferred-scale triggers — completed.md #173
- [`gate_xdist_phase2.md`](tooling/gate_xdist_phase2.md) — Proposal: gate parallelism phase 2 — live-invariants xdist safety (per-worker DuckDB caches, worker-pid key), live suite 72.5→57.4s serial, advisory ~94→76–87s — completed.md #189
- [`doc_drift_audit_2026_08.md`](tooling/doc_drift_audit_2026_08.md) — Proposal: Documentation drift remediation — 7-day audit (2026-08-22 → 08-28 window + 08-29 session): F1–F10 incl. Mojo backfill, _build_meta keys, #170/#172 run-log backfills, gzip→zstd sweep, note-search --check doc — completed.md #178
- [`pending_improvs.md`](tooling/pending_improvs.md) — Pending Improvements — HISTORICAL (Bundles A–F closed)
- [`shared_routines_cli_guards.md`](tooling/shared_routines_cli_guards.md) — Shared routines pass 2 — stale-gate helper, graph-conn adoption, `--apply` CLI guard unification (dry-run defaults ×4, `--rewrite` retired, census advisory) — completed.md #196
- [`corpus_embeddings_scaling.md`](tooling/corpus_embeddings_scaling.md) — Scale corpus + embeddings to 100M — lazy `iter_notes`, aligned f32 `embed_matrix`, flat exact KNN (`FlatKNN` MAX opt-in), hybrid fallback vec0→flat→cosine — completed.md #195
- [`argv_seam_tail.md`](tooling/argv_seam_tail.md) — CLI test seam for the five out-of-census bare mains (hand-rolled sys.argv ×3, flag-less ×2; no argparse conversion) — completed.md #198
- [`utc_now_unification.md`](tooling/utc_now_unification.md) — utc_now unification — scope disposition closing the #196 W8 deferred item (adopt `db.utc_now()` at the two write-only DB audit stamps + backfill; pin every other timestamp producer as a documented deviation) — completed.md #199
- [`consolidate_helpers_shared_helpers.md`](tooling/consolidate_helpers_shared_helpers.md) — Proposal: helpers/ de-dup — `env.REPO_ROOT` + `db.connect` adoption, `utc_today_iso`, fold of three per-module dup helpers (compute-root / connect-ro / now-utc) — completed.md #201
- [`consolidate_mojo_bench_common.md`](tooling/consolidate_mojo_bench_common.md) — Proposal: Mojo bench/common kernels consolidation — cosine SIMD, f32 loader, bridge helpers (+``venv_env`` libpython PATH fix) — completed.md #202
- [`maint_runtime_hardening.md`](tooling/maint_runtime_hardening.md) — maint runtime hardening — sys.executable spawns (17 sites), derive-cited-in + okf-backfill sources[] converger into PRE_FULL (14-step maint-full, machine-owned-provenance carve-out), pdf_conv_md title from pdfinfo, merged_sources/note_title converger semantics — completed.md #206
- [`archify_diagram_pipeline.md`](tooling/archify_diagram_pipeline.md) — Proposal: Archify diagram pipeline — evidence-marked diagrams as per-section companions (7 landed: topology, ingest, maint-full, embeddings, relations, derive chain, snapshot lifecycle), origin/main SRC pins, census-gated selection, viewport caveat on the lifecycle — completed.md #207
- [`ripwire_adoption.md`](tooling/ripwire_adoption.md) — Measured nav-tooling swap — offline `ripwire` (no daemon/API key) wins the Python structural-discovery surface vs codebase-memory-mcp; AGENTS.md query-don't-scan doctrine, ripwire ↔ rg floor ↔ doc/script_query division of labor, Mojo W1–W2 gated probe bounded (tree-sitter 773 ERROR/MISSING) — completed.md #213
- [`cli_param_bundling_doc_anchor_repair.md`](tooling/cli_param_bundling_doc_anchor_repair.md) — #216 follow-up — 5 spec dataclasses close the 8 params/verbosity debt rows (orchestrator configs; ``check_title_unquoted`` variant derived from note type), quality-baseline sidecar sha≠HEAD self-heal law, selected doc-drift surface to 0 rot + 1 annotation, first expanded-corpus relation harvest (2 stubs → 4 edges, queue 0/0) — completed.md #217
- [`script_metadata_search.md`](tooling/script_metadata_search.md) — Script metadata search (`script_search`) — find helpers/tests by purpose — completed.md #154
- [`mojo_db_integrity_port.md`](tooling/mojo_db_integrity_port.md) — Mojo port of `database_integrity_check.py` — full check surface — completed.md #182
- [`mojo_graph_algos_port.md`](tooling/mojo_graph_algos_port.md) — Mojo port of `make graph-algos` — phase 1: bridge-driven probe — completed.md #183
- [`mojo_doc_script_search.md`](tooling/mojo_doc_script_search.md) — Mojo doc → script_search: store, process, embed the Mojo API surface — completed.md #187
- [`mojo_docstring_promotion.md`](tooling/mojo_docstring_promotion.md) — Mojo docstring promotion — `#` prose → `##` docstrings — completed.md #188
- [`archify_diagram_refresh.md`](tooling/archify_diagram_refresh.md) — Archify diagram refresh — evidence backfill, staleness repair, quote_capture S9 — completed.md #220
- [`archify_c4_coverage_stock.md`](tooling/archify_c4_coverage_stock.md) — Archify C4 coverage on stock schema — external actors + first sequence diagram — completed.md #232
- [`search_tui_enhancements.md`](tooling/search_tui_enhancements.md) — Search TUI enhancements — themes + report lane — completed.md #243
- [`gate_run_search.md`](tooling/gate_run_search.md) — gate_query — DuckDB index + CLI over the append-only gate-run reports (byte-offset incremental refresh, junitxml ingest, zstd rotation to outputs/archives) — completed.md #282
- [`gate_query_improvements.md`](tooling/gate_query_improvements.md) — Historical comparison, test history, failure clusters, generic/native artifact ingestion, timing/critical-path views, and end-to-end CLI example — completed.md #286
- [`gate_report_quality_traces.md`](tooling/gate_report_quality_traces.md) — Gate report quality traces: incremental refresh diagnostics, pending-tail/parser warnings, structured advisory warning capture, JUnit/artifact visibility, and writer-contract coverage — completed.md #288
- [`gate_index_grammar_coverage.md`](tooling/gate_index_grammar_coverage.md) — Gate index grammar coverage: integrity/verify titles never match the block grammar → offsets stuck at 0, O(corpus) rescan per invocation (1.29 s measured); diagnosis banked, S1–S3 designed, not adopted — completed.md #302
- [`agpl_license_migration.md`](tooling/agpl_license_migration.md) — AGPL-3.0-or-later first-party code grant, third-party/asset boundary, source-offer runbook, metadata enforcement, and python-igraph compatibility gate — completed.md #291
- [`trace_analyzer_legs.md`](tooling/trace_analyzer_legs.md) — Proposal: Trace-analyzer coverage — 10 legs + `--legs` (reliability, spend, side_effects, load_health, plan_routing, failure_forensics, session_economics, overhead_tax, turn_quality, store_range); zcode cost materialized from the rate table (3160/3160 priced) after finding zcode's `input` is cache-inclusive and opencode's is not, which had inflated every cross-source token total; `store_range` union corrected twice to reach `fact_log`; S11 concluded as docs + one schema addition (6 of 7 dead columns empty at source) — completed.md #303
- [`review_findings_collation.md`](tooling/review_findings_collation.md) — Review findings collation — one disposition sheet for the ten bake-off classes: dead noqas dropped, test renamed for its real fixture, archive record aligned, `tests/test_review_tooling.py` (12 tests) for the untested review CLIs, 15 stale docstring refs repointed; green-gate + D1-split rulings recorded — completed.md #324
- [`ocr_rule_census.md`](tooling/ocr_rule_census.md) — OCR rule census — version-proof selection (declarative desktop/bench_data includes; lock/snapshot/config excludes), a rule-source catalog in `ocr_review.md` §3, the landed-range freshness-ledger gap, claim-audit + pointer-sweep steps, and the doc-hygiene sweep repaired (was false-MISSINGing real refs) — completed.md #323
- [`ocr_selection_drift.md`](tooling/ocr_selection_drift.md) — OCR selection drift — procedure refreshed for 1.12.11 (include is additive; exclude is the only pruner), doc Markdown admitted to the roster, the host-carried HOUSE_CHECKLIST printed by `make review-patch`, and the §6 session_id review-cost recipe — completed.md #322
- [`ocr_review_pipeline.md`](tooling/ocr_review_pipeline.md) — OCR review pipeline hardening — `.opencodereview/rule.json` widened past a tests-only `include` (which passed the documented test-spine check while selecting zero production files); nine defects fixed in `doc/procedures/ocr_review.md`, the load-bearing one a key-extraction path that could not authenticate at all; `make review-patch` demoted to its deterministic part; mode decision recorded — delegation is the loop, and a managed `glm-5.3-flash` pass measured recall-limited (zero findings where the host track found five) — completed.md #310

- [`resolver_extractor_hardening.md`](tooling/resolver_extractor_hardening.md) — Entity resolution & relation-extractor hardening — first-full-run findings: cross-check dims-match + min_sim 0.80, extractor 2-vs-3 tuple crash, alias-precedence (exact wins), 10 gap aliases; S1–S8 (normalization classes, tie-break audit, section-head noise gate, stub placeholder, sector precedence, analyst routing, integrity transient, ticker enrichment) deferred §D — completed.md #378
- [`default_incremental_rebuilds.md`](tooling/default_incremental_rebuilds.md) — Default incremental rebuilds for search indexes + graph fast path — CLI default flip (`--full` opt-out) across doc/script/memory/note search, ~40 MB no-op gate rewrites avoided, convo-fresh APPLY AttributeError caught by pin; graph patch-dirty fast path already default — completed.md #384
- [`worktree_fresh_trample_guard.md`](tooling/worktree_fresh_trample_guard.md) — Worktree fresh trample guard — a behind-worktree APPLY regresses the shared notes surface and bumps the generation (live ping-pong reproduced 2026-10-12): working-set stamp at apply time (S1), three-valued stale-apply refusal with `--allow-stale` + `--sandbox` preview (S2/S5, 19 guard tests), bump-log ring with `--check`-leg citation (S3, 8 ring/citation tests), Makefile ARGS passthrough + etiquette (S4/F6); delegation-review F1–F9 closed (types annotation, format footprint, export-side stamp exclusion, C901 extraction, schema DDL regen) — completed.md #385
- [`doc_search_gemma_eval.md`](tooling/doc_search_gemma_eval.md) — Doc-search
  gemma eval — EmbeddingGemma-2 vs hybrid-granite vs bm25 on the frozen 18-q
  bank over a drift-clean 3,207-row doc corpus: hybrid-gemma 17/18 recall@5,
  MRR 0.716 vs hybrid-granite 16/18, MRR 0.659, zero exact-tier regressions;
  the @8k cap measured +0.008 MRR (noise), so the adopted recipe stays @4000;
  durable content-hash-keyed vectors, probe outputs and scripts indexed in
  `doc/local/evaluations/emb_gemma_assessment.md` Appendix B — completed.md #386
- [`convo_gemma_adoption.md`](tooling/convo_gemma_adoption.md) —
  Convo gemma adoption — S0 eval gate built the missing convo bank (57 real
  user turns, self/decision/code_ident, raw-verified) and ran the arms;
  hardened verdict: pv_gemma 24/57 vs pv_granite 14/57 (+71%) but bm25 alone
  22/57 beats BOTH hybrids → DEFERRED (embedder parked behind fusion repair;
  bm25 is the precedent-retrieval spine) — completed.md #442
- [`doc_search_gemma_adoption.md`](tooling/doc_search_gemma_adoption.md) —
  Doc-search gemma adoption — the doc leg moves from granite-hardwired 384-d to
  EmbeddingGemma-2 512-d, hybrid serving, on the trial-pinned pure-prose basis
  (title + section title + content[:4000]): S1 build path (embedder selector,
  `guard_gemma_stamp` on the write path, `DOC_EMBEDDER=granite` rollback
  escape), S2 stamp-keyed read path with surfaced degradation notes (the #367
  silent-degradation mirror), S3 cutover seeded from the trial vector snapshot
  at 3,204/3,218 cache hits, S4 live gate reproduced the trial arm-for-arm
  (17/18, exact 7/7, MRR 0.708); the S7 field-enrichment follow-up took MRR to
  0.759 — completed.md #388
- [`store_wide_reclaim.md`](tooling/store_wide_reclaim.md) —
  store-wide reclaim — every sqlite/duckdb store under `memory/` +
  `memory/data/` gets a maint path: the `SIDECAR_*` registry (single
  decision home) folded into `db_maint.run()` per-store isolated (busy =
  skipped row, never a crash), per-store `wasted_pct` + P3.6 alert,
  `make store-sweep` standalone entry importing the same registry with a
  disk-vs-registry cross-check; deep-audit hardening — sqlite takes no
  io_lock (WAL + 5 s busy_timeout), exit code fails on real errors only;
  estate cost when clean ≈0.1 s — completed.md #391
- [`doc_index_stale_mtime_gate.md`](tooling/doc_index_stale_mtime_gate.md) —
  doc_index_stale mtime gate — the read gate compared raw mtimes with `!=`
  while the writer freshness verdict has been content-hash-based since
  2026-08-30, so every sanctioned cross-tree `--allow-stale` apply left the
  shared index permanently phantom-stale (live 2026-10-13: writer fresh +
  reader `stale: True`, 281/353 meta rows skewed, doc consumers scan-degraded
  three times before a `--full` rebuild): S1 reader hash-verifies on mtime
  mismatch and fails closed with zero write access, S2 writer heals carried
  mtimes, S3 sibling-leg survey with the script leg shipped alongside —
  completed.md #387

- [`mojo_12_changelog_trials.md`](tooling/mojo_12_changelog_trials.md) —
  Mojo 1.2 changelog trials + qa re-add: `mojo-parity` leg restored to
  qa; T1–T8 trials measured (slice probes: zero-copy span views, fatal
  asserts, read-only defaults, no span returns); `slice_utils.clamp_slice`
  shipped + `head_bytes` consumer — completed.md #519
- [`mojo_window_shingle_lens.md`](tooling/mojo_window_shingle_lens.md) —
  windowed-shingle local-affinity lens (unfreeze step 3): bench leg
  `window-shingles`, golden oracle, parity 210/210 exact rationals, perf
  smoke 0.001 ms — completed.md #520
- [`mojo_12_build_api_drift.md`](tooling/mojo_12_build_api_drift.md) — Fix `make mojo-build` on Mojo 1.2.0: migrate removed `has_{nvidia,amd,apple}_gpu_accelerator` to `default_accelerator().is_*_gpu()` in analyzer.mojo + analyzer_intel.mojo; 29 binaries green, mojo-test + parity 92/92 — completed.md #537
- [`live_search_perf_slices.md`](tooling/live_search_perf_slices.md) —
  four measured latency slices off the 2026-11-18 Mojo/Rust idea sweep
  (§2 of the proposal is the rejection ledger): S1 production note_search
  cosine 504.3 → 50.28 ms k=None / 21.4 ms k=10 at bit-identical parity
  (sort kept client-side — SQL ORDER BY is not stable and the tie order
  feeds RRF ranks; DuckDB instance-reuse inode bug found and fixed),
  S1.5 company_embeddings 38.33 → 0.07–0.15 ms/call (parity 7.8e-16), S2
  bench harness reads live BLOBs at derived dims (published shape
  384 → 512), S3 fuzzy_duplicate_names 3,814 → 269 ms with the same
  8,764 pairs (whole check 7,771 → 3,406 ms), S3b Mojo names 5,488 →
  1,521 ms at 92/92 parity, S4 cosine gate rebuilt on a two-sided
  feasibility rule (Rayon pinned 1, floor 0.14×, median-of-rounds, top-1
  by score; 3/3 healthy PASS, red at 2×/3×); derive_insights perf snafu
  resolved (scan ProcessPool fork/IPC overhead dominated — 30.8 s pooled
  vs 7.9 s serial; serial now default, leg 8.77 s) — completed.md #545

- [`static_checks_single_pass_cache.md`](tooling/static_checks_single_pass_cache.md) —
  single-pass AST walks + per-process caches for `helpers/validators/`
  `static_checks.py`/`data_format_checks.py`: S1 cached C901 comment lines;
  S2 collapsed nested `ast.walk` in `_json_arg_shape`; S3 root-keyed
  frozenset/tuple caches for def lines + suppression targets; S4 one source
  read + cached enclosing function; S5 single-pass zstd scan; S6 shared
  parsed-Python cache; S7 raw-text defect prefilter before tokenize/AST
  (fragment-aware adjacent-literal folding, FSTRING_MIDDLE handled like
  AST Constants). Standalone wall 11.32 → 6.11–6.50 s (7.0 s budget),
  cProfile 48.19M → 30.82M calls / 13.439 s, residue check 5.649 → 4.240 s,
  `ast.walk` 1,575,033 → 1,153,430; 161 targeted tests + parity OK —
  completed.md #575
- [`wall_time_reclaim_fa2_n1_pytest.md`](tooling/wall_time_reclaim_fa2_n1_pytest.md) —
  wall-time reclaim: fused AVX2 FA2 layout kernel `fa2_repulsion_force`
  (83.9 s → 7.7 s = 10.9×, geometry-parity contract, `LAYOUT_RUST=auto|on|off`,
  engine `fa2-anchored-rust`, numpy oracle + self-cell-after-overlap fix),
  `collect_hyperedges` N+1 → 2 grouped scans (1.98 → 0.50 s),
  `promote_relation_sidecars` single `existing=` load (6–7 scans → 1),
  qa fixture-leak fixes (`test_hyper_incidence` tmp_path pin,
  `test_git_search_index` fixture-repo check), advisory `live-invariants`
  `exclusive=True` (176.28 s quiet-box), S6 measure-first parked, S7 parked —
  completed.md #581
- [`nl_to_sql_certified_attributes.md`](tooling/nl_to_sql_certified_attributes.md) —
  NL-to-SQL certified attributes: S1 persisted answerability coverage artifact
  (`--out/--out-json`, make `answerability-coverage` → `outputs/answerability_coverage.md` + `.json`),
  S2 certified SQL attribute registry (`helpers/core/sql_attributes.py`, 10 read-only
  DuckDB TEMP macros; new `attribute` bank shape through probe/parity/router),
  S3 draft gate (`draft: true` + operator attestation; attested same day → bank 50,
  0 drafts), S4 semantic term catalog (`helpers/core/nl_term_catalog.py`, 35 terms,
  `doc/reference/nl_term_catalog.md`, operator rulings R1–R4); side fix:
  `helpers/graph/metapath.py` optional `con=` reuse (DuckDB single-config
  connection rule) — 4 stale cohorts refreshed, snapshots re-exported,
  `bank-sql-insight-hidden-count` re-pinned 41328 → 41324 —
  completed.md #582
- [`literature_grounding_and_run_memory_2026_12_31.md`](tooling/literature_grounding_and_run_memory_2026_12_31.md) —
  Local literature grounding + run memory: keyless arXiv/OpenAlex harvest into
  `memory/data/literature/`, offline `memory/papers.duckdb` sidecar with
  `paper_query.py` and opt-in `papers` master-query leg; deterministic convo
  paper refs (`convo_query.py --paper`), local experiment ledger
  `memory/run_memory.duckdb` (58,972 runs / 2,132 gate runs) with
  `run_query.py` and opt-in `runs` leg; both wired into `make search-fresh`;
  S5 briefs optional/not built — completed.md #632

## maintenance/ — Maintenance, backfills, and operational tooling

- [`relations_fk_stale_cache_guard.md`](maintenance/relations_fk_stale_cache_guard.md) — relations-enrich endpoint FK guard and stale-cache age protection (14-day warning, 45-day apply refusal without refresh); completed.md #477
- [`ifub_frontier_bfs_and_store_census_closeout.md`](maintenance/ifub_frontier_bfs_and_store_census_closeout.md) — iFUB vectorized frontier BFS close-out (1.5-2.6× faster, parity-pinned) + 2026-11-08 production store census (`_FILING_MB` actually refreshed this time; convo_search 3,170 MiB live; first production `--swap` via the S2 tripwire, ~1.88 GiB reclaimed; owner dispositions + 163.7 MiB per-run transient); completed.md #491
- [`master_query_latency_slices_2027_01_02.md`](maintenance/master_query_latency_slices_2027_01_02.md) — master_query latency slices: persisted convo mmap matrix, FTS unresolved-token skip, git/memory cosine vectorization, in-process legs, shared gemma vector; completed.md #634

## ui/ — Frontend & templates — reader, paper register, findata views

- [`graph_docs_ui_redesign.md`](ui/graph_docs_ui_redesign.md) — Graph docs UI redesign — completed.md #145
- [`consolidate_frontend_reader.md`](ui/consolidate_frontend_reader.md) — Proposal: paper-register reader consolidation — entity.ts/docs.ts shared core (`reader.ts` + `loadActive.ts`), modal CSS purge, head partial reverted (per-page heads stay explicit) — completed.md #200
- [`graph_rendering_overhaul.md`](ui/graph_rendering_overhaul.md) — Proposal: graph canvas measured head-to-head (cytoscape LOD / sigma.js / precomputed layout) → sigma.js v3 WebGL swap seeded by server-side FA2 sidecar (`graph_layout.json` hash-gate, `/api/graph/positions`); cytoscape retired; 59.9 FPS / 18 MB @ 2x vs 1.2 FPS / 417 MB baseline (desktop GPU) — completed.md #225
- [`prefab_ui_flask_views.md`](ui/prefab_ui_flask_views.md) — Proposal: adopt Prefab (`prefab-ui`) for Python-composed Flask views — S0 spike, /v2/stats pilot, /v2/companies + /v2/sectors tables, /v2/docs + /v2/search + /v2/entity (Form Enter-commit, click-to-reader); S4 keeps dual-URL (/findata authoritative), descopes graph-table mirrors, defers pagination — completed.md #226
- [`sugar_high_highlighter.md`](ui/sugar_high_highlighter.md) — Proposal: swap dual highlighters for sugar-high — one bundled lexer (`sugar-high@2.4.0`, `lang()` alias normalization, `--sh-*` tokens.css theming), vendor purge (hljs 128K + prism 80K deleted, dead Prism call site removed); net static −76 KB, autoloader fetches 0 — completed.md #227
- [`unified_search.md`](ui/unified_search.md) — Proposal: unified UI search — `/api/scripts/search` over `search_scripts()` (kind/area filters, stale warn-and-answer, 503+rebuild on missing) + grouped Docs/Scripts/Notes SearchView (allSettled fan-out, mojo≈python snippet labeling); decode-class fixes (script cosine + notes fallback `json.loads`→`load_vec`) and the blocking `check_embedding_decode_chokepoint` static check landed in-arc — completed.md #229
- [`hyper_metric_ui_visibility.md`](ui/hyper_metric_ui_visibility.md) — Proposal: hyper metric UI/API visibility — three fixed rosters in `app.py` + `findata.html` rendering + `graph.ts` block-key label branch; ``J3_ANALYTICS`` seeds real hyper value shapes, allowlist 400s; 19/19 tests + live smoke (ho_pagerank Exide 0.00437, s_betweenness SpaceX 0.17762, s_closeness Gala 0.54139, hy-MMSBM 8 groups) — completed.md #235
- [`findata_graph_desktop.md`](ui/findata_graph_desktop.md) — Proposal: Tauri v2 + Vue 3 desktop viewer promoted from accepted demo to full app — docs browser (doc_search sidecar), metrics/rank tint, Chronoscope as_of, hyperedge halos, opener + deb/AppImage, PRF hybrid search, vue-tsc baseline; 14 commands, 20 core tests, 9 smoke scenarios — completed.md #308
- [`ts_contract_hardening.md`](ui/ts_contract_hardening.md) — TS↔server contract hardening — type-aware contract assertions (`api_contract.py` parser/asserter replacing type-blind spot checks), coverage 25/25 frontend-consumed routes, valibot ^1.5.0 runtime guards generated (`schemas_valibot.ts` + `guards.ts` via `gen_api_guards.py`, `--check` + 14-case bun battery wired into `frontend-check`) passed to `fetchJson` at every view call site (per-bundle guard shaking; spike §3a–c incl. the generator union-bug fix), static bundle `no-cache` header (S4; D3 premise corrected — Flask already no-caches all static); desktop twin filed as `desktop_ipc_shape_guards` — completed.md #361
- [`desktop_ipc_shape_guards.md`](ui/desktop_ipc_shape_guards.md) — desktop IPC shape guards — hand-written valibot schemas over the 20 `findata-core` wire structs (`Db` handle excluded), one `ipc()` wrapper validating all 14 Tauri `invoke()` results (`IpcShapeError` names cmd + dot path), MetricsPanel prober on `AnalyticsValue`, fixture-driven contract gate (`make contract`/`make check`, node:test 14/14) that caught the live stats tuple drift in-survey, build-hygiene note (dist compiled-in) — completed.md #362
- [`embed_preload_sidecar_lock_bfs.md`](tooling/embed_preload_sidecar_lock_bfs.md) —
  sidecar readers queue on a held DuckDB lock (embed-gc crash + 7 raw
  openers incl. the two convo migration probes that misread a held lock
  as "table absent" → ~45-min pointless re-embeds), `CachedEmbed.preload()`
  dict preload closes #528 deferred candidate 2 (one 44.2 ms scan replaces
  4,807 × 0.91 ms point lookups per doc apply; warm doc-apply ~17 s →
  ~9–12 s), `bench_shortest_path._unreachable_dst` recursive CTE (10.65 s
  planner pathology of a 12.0 s leg wall) replaced by a Python BFS over
  one `e_all_und` scan: leg 11.9 s → 1.15–1.21 s at unchanged worst-case
  semantics; psi = contention attribution, not a baseline — completed.md #546
- [`sync_tags_duckdb_setbased.md`](tooling/sync_tags_duckdb_setbased.md) —
  sync_tags per-row DuckDB writes → set-based statements (the perf leg
  0.68 s → 28.5 s regression: python `executemany` is one round-trip
  per row; Arrow register + one INSERT SELECT, one UPDATE FROM; leg
  1.43 s ✓) + the same-day siblings: corpus-cache full-table rewrite
  (120 s → 1.4–2.3 s; float32 mtime quantization), markdown-lint
  verdict writes (17.3 s → 1.07 s), derive_event_participants
  Arrow-staged replace (33.16 s → 2.65 s), incidence batch helper, P4
  house-door fix for `tag_international_entities`; P5 (six sibling
  CLIs on the retired path) deferred to pending.md — completed.md #567
- [`onager_arrow_edge_materialization.md`](graph/onager_arrow_edge_materialization/onager_arrow_edge_materialization.md) —
  synthetic `edges=` `_materialize_edges` giant VALUES SQL string →
  Arrow register + CTAS into `_onager_e` (DuckDB 2.0 drain/unregister
  posture; quack remote-CTAS refusal applies to `_materialize_from_db`,
  not this in-memory path); 20k edges 882–1013 ms → 7.7–8.9 ms, 100k
  5281–5629 ms → 28–45 ms in scratch microbench; schema/empty contract
  preserved; parity test + 113 targeted tests — completed.md #574
- [`hermeticity_unit_fixture_duckdb_redirect.md`](testing/hermeticity_unit_fixture_duckdb_redirect.md) — Hermetic unit fixtures — redirect the research duckdb mirror: generation-lookup redirect in the unit fixture + read-only `_current_generation_for_cache` walk (production write-lock on `/api/graph/stats` hot path removed); con-forwarding rejected (graph cache has no `db_meta`); 3-cycle qa+advisory burn-in, hermeticity-watch OK x3 — completed.md #591
- [`hyper_core_periphery_port.md`](graph/hyper_core_periphery_port.md) — Repo-native core-periphery MLE port: closed-form swap delta over a precomputed switch mass, same model/RNG/acceptance as HGX (exact on tie-free graphs; ties accepted instead of rounding-noise-decided), ≈20–23× (live n_iter=50: 25.4 s → 1.09 s; 20.7 s @1000 vs ≈465 s extrapolated); lane `hyper_core_periphery.py` wired into `make recompute-hyper` + maint TIER2, API scalar metric `core_periphery`, live apply 1,233 rows — completed.md #598
- [`hyper_edge_dating.md`](graph/hyper_edge_dating.md) — Dating the hyperedges: valid_from backfill for the prediction-grade hyper families (edition ← printed masthead date; event ← event_date/as_of_edition; jv ← incidence member pair; merger/demerger ← corporate-record scheme effective date); one-transaction writer with dry-run default, ACCEPT eval gate, 192 edges/1853 incidences applied, 198 dated edges live; `make hyper-dating-census` / `hyper-backfill-dates` — completed.md #599
- [`quote_edition_dating.md`](database/quote_edition_dating.md) — Quote edition dating (schema v18): `quotes.valid_from/valid_to/date_precision/date_source` from each Chatter edition's printed masthead date (never the shared bulk-backfill git date); backfill tool + `derive_insights` writer, 7,556 of 9,228 rows dated and 1,672 honestly undated — completed.md #600
