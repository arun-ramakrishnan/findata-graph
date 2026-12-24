# Pending improvements

Full annotated triage map with live-verified trigger status.
Open items below keep their revisit triggers inline; executed work is compressed to records.

- **Data-quality sweep 2026-11-29 — no outstanding operator action**:
  dup-census is `0 <= baseline 0` (closed above); the Zetwerk fold is
  certified — `findata/Misc/_name_fold_ledger.jsonl:202` carries
  `Zetwerk Manufacturing Businesses → Zetwerk Manufacturing Business`
  as `kind=alias`, `ruled_by=gate_fixes 2026-11-28`, and the live
  `tests/test_name_dedup.py::TestS2FoldLedgerInvariants::test_ledger_scope_and_variants_gone`
  passes (1 passed). Null `valid_from` stays advisory by design
  (`hyper_incidences.valid_from` = unbounded when NULL; the integrity
  check warns only on the should-be-dated `acquired` / `subsidiary_of`
  types): live census 24/56 `acquired` and 17,324/17,359
  `subsidiary_of` missing — dateless structural shareholding edges, no
  provenance-backed salvage path in this arc, monitor as coverage drift.
  `ticker_hygiene` D2 was last re-measured 2026-11-17 (quarterly, not
  due) and D1 thin-tail needs new newsletter editions — both parked.

- **maint skip-masking — served-store no-ops report as "✓ OK" in a
  10/10 PASS — FIXED 2026-11-21 (was: OPEN, filed 2026-11-20,
  gate-triage incident)**. `_StepResult.skip_reason` +
  `⊘ SKIP (served store)` in the step table; summary/report footers
  now read `8/10 steps ok · 2 skipped (served store) · maint PASS`
  instead of `10/10 ok`. Regression test
  `test_served_store_skips_are_reported_not_ok`; the pre-existing
  success test was reading the LIVE quack server (hermeticity leak the
  fix surfaced) and is now pinned `_graph_store_served=False`. 105
  tests green (maint + integration chain + gate_query). The five-run
  stamp creep (59.17 → 93.28 s) stays the watch item. Original
  record: Under
  the served quack store, `make maint`'s `graph-rebuild` and
  `stamp-centrality` steps no-op via the `assert_not_served`
  split-brain guard and the step table records `0.00 s · ✓ OK`; the
  summary still prints `10/10 steps ok · maint PASS`. Evidence:
  30 of 51 maint runs in `outputs/maint_report.md` carry 0.00 s
  stamps; 2026-11-20 22:04 ran 10/10 PASS with both steps at 0.00
  (server up) while 22:42 (server stopped for the cache bounce)
  executed them for real. Consequences: (a) a green maint can leave
  the DuckDB cache unstamped while the SAME run's snapshot step
  exports stale `v_centrality_*` tables to the tracked parquet;
  (b) real-run timing creep is invisible — stamp-centrality's last
  five REAL runs went 59.17 → 66.92 → 76.19 → 93.28 s (+57% in five
  days) unnoticed under the skip noise; (c) the gen-bump-vs-served
  cache trap then surfaces as graph-algos / suggest-relations /
  live-invariants reds with maint itself green (gates-timing-sweep
  2026-11 memory). Exposing incident resolved 2026-11-21: the 22:42
  chain death was collateral of a global OOM under the swap storm
  (kernel victim: `llama-server`, 7.9 Gi VM, `oom_score_adj=200`;
  kern.log 22:44:23) — NOT a stamp-centrality regression: the solo
  re-run on the same duckdb 2.0.1 + signed-onager stack and identical
  store completed in 70 s at 488 MiB peak RSS. The five-real-run
  creep (59.17 → 93.28 s) stays the watch item; the skip-masking
  defect above is unchanged.
  Fix shape: the step runner distinguishes SKIP (with reason:
  served-store guard) from OK in the table and summary —
  `8/10 ok, 2 skipped (served store)` — and/or `gate_query` flags
  0.00 s graph steps as a watch row. Trigger: next maint-adjacent
  arc or operator go; single-slice fix, no proposal needed per the
  multi-slice bar.
  Watch item update 2026-11-23 (scratch profile on a store copy, live
  files untouched): the real-run stamp cost IS the all-universe pass —
  `scipy_bridge.full_universe_stats` is ~57–60 s of a 63 s build +
  stamp, everything else ≈ 6 s. Not node growth: n = 22,840 / 69,913
  edges today against the same ~22k scale of the 27.5 s 2026-09-26
  baseline. `_full_universe_worker` no longer reduces whole-shard
  float matrices (1–4 GB temporaries per fork) but 256-row blocks via
  an integer hop histogram: 70.0 → 46.1 s at jobs=4, 121.4 → 61.3 s
  at jobs=2, parity asserted (closeness bit-identical, harmonic
  max diff 1.8e-12). The remainder is scipy's heap `dijkstra` (~98 s
  CPU, ≈ 4.3 ms per source); the next lever is a compiled queue-BFS
  hop-histogram kernel in `graph_kernels` (Rust/PyO3 rung, fired for
  BFS-shaped work) — operator's call. **FIRED 2026-11-25**:
  `graph_kernels.hop_hist_sources` folds the per-hop histogram into the
  BFS and serves both the all-universe pass (32.91 s → 3.32 s = 9.91×)
  and the contract closeness/harmonic pair (7.54 s → 0.56 s = 13.4×)
  behind `SB_RUST=auto` — see completed.md #572. **Re-timed 2026-11-29
  (real run, served quack stopped for the duration, restarted after):
  `make stamp-centrality` completed in 17.05 s wall / 667,144 KB peak
  RSS** (three lane-served metrics skipped per ROUTING; vs the 59.17 →
  93.28 s five-real-run creep that motivated the watch item). Watch item
  closed; maint chain itself remains operator-owned.
  **CLOSED 2026-12-03 (operator go)** — the 2026-11-29 re-time (17.05 s
  wall vs the 59–93 s creep) is the closing measurement; the compiled
  BFS kernel lever already fired (#572), so nothing further is owed on
  this item.

- **Parquet snapshot leg does not read the DuckDB research store — DONE
  2026-11-21** (multi-slice proposal `parquet_snapshot_duckdb_reader`,
  archived `status: executed` completed.md #553): S1 selector-aware house
  connect + dual-engine writer helpers landed; S2–S5 re-wired the
  git-tracked `snapshots/parquet/sqlite/` axis to engine-aware
  export/verify/defaults with the restore contract pinned; the
  freeze-or-build call resolved to BUILD (completed.md #552), so the
  frozen sqlite store was deleted and the axis now reads DuckDB
  exclusively.

- **Graph deferred register (P2.2 / P3.2 / P3.3) — PARKED 2026-12-03
  (operator call)**: `archive/graph/graph_pending.md` stays as-is. P2.2's
  row-level incremental diff is closed on the 2026-10-01 measurement (the
  profitable parts shipped in #347); P3.2 waits on a TEMP B-tree spill at
  10k+ tags (none observed); P3.3 shipped (#421). Reopen only on a
  measured wall, not on the 5 s ladder line.

- **DuckDB rebuild deferred candidates — CLOSED 2026-11-23 (all three
  shipped; was: OPEN)** (from
  `duckdb_rebuild_incremental_carry`, completed.md #528; measured
  2026-11-16, all three non-blocking): (1) delta-apply on a
  100%-changed corpus ran **26.9 s vs 17.0 s full** — threshold
  fallback (>= 0.8 touched) shipped in rebuild_doc_search (DuckDB +
  sqlite carry paths);
  (2) ~~CachedEmbed point-lookup preload~~ **DONE 2026-11-19**
  (`CachedEmbed.preload()`, opt-in, wired at both doc rebuild
  sites; one 44 ms scan replaces 4,807 × 0.91 ms point lookups);
  (3) ~~`--allow-stale` stamped legs still apply as full rebuilds
  (script one-off 84 s mid-arc)~~ **ROOT-CAUSED + FIXED 2026-11-23**:
  `--allow-stale` only lifts the apply-stamp guard
  (`rebuild_common.stale_apply_reason`) and never forces a full
  rebuild. The script leg's real cost was `ast.walk` over every Python
  unit in `_import_candidates` (1.44 M nodes, 6.2 s of a ~10 s
  apply); it now walks statement lists only (`_iter_statements`) with
  identical import sets: `_import_candidates` 6.24 → 0.72 s,
  `_collect_units` 8.43 → 2.70 s under cProfile. Re-open trigger: any
  `make search-fresh` APPLY leg regressing past its 2026-11-16
  baseline.

- **Entity-alias fold round 2 — EXECUTED 2026-11-08** (menu+rulings:
  `bench_data/entity_alias_triage/round2/`). Operator ruled the 19
  un-ruled plan rows: 17 folds (the 16 legal-name variants — Allied
  Blenders, Gillette, HDFC AMC/Life, Hindalco, IRFC, Macrotech/Lodha,
  LIC, Manipal case-variant, MCX, Nippon Life, PNB, Sagility,
  Saregama, TCS paren-stub, Tempsens — plus Sun Pharma Holdings,
  ruled the same top-level holdco) + 2 keeps (Welspun Holdings =
  distinct holdco; SBI Ventures = distinct PE-type arm). Scoped apply
  (backup `db-backup/research_backup_pre_alias_fold_round2_
  2026-11-08.db`): 17 variants folded, 2 rows re-pointed, 222
  duplicate rows consolidated (Hindalco 241+200 was the big split),
  9 entity rows deleted, zero-loss. Post: derive-hyperedges +
  graph-rebuild + stamp-centrality; integrity 100%. **dup-census
  re-baselined at 79** (was FAIL 80 > 0; gate green — future FAILs =
  genuine writer drift; the 79 remaining clusters are post-plan
  ingest growth, a future round-3 worklist). Co-supply stable
  (515 buyers; top ranks unchanged genuine peers).

- **Entity-alias fold round 1 — EXECUTED 2026-11-08** (source:
  co-supply S1 by-product worklist; menu+rulings:
  `bench_data/entity_alias_triage/`). Operator ruled in-session: 7
  canonical folds (Indian Hotels 3-way, Titan 3-way incl. case
  variant, Larsen and Toubro `&` variant, TATA MOTORS→Tata Motors
  Passenger Vehicles rename, CG Power 2 long forms, Agratas, Aditya
  Birla Renewables) + 12 KEEP (parent/subsidiary/JV shapes: Tata
  Capital×Housing Finance, Tata Comms×TCTS/TCCS, Tata Power×RE/DD,
  Tata Motors×Finance/Insurance/GS, Air India×Sats/TAJ SATS/Taco,
  Adani Ennore, JLR China). Execution: pre-mutation backup
  (`db-backup/research_backup_pre_alias_fold_2026-11-08.db`), rows
  merged into `_name_merge_plan.{txt,jsonl}`, SCOPED apply via
  `name_dedup.apply_plan` routing to the MAIN ledger (the plan's 19
  UN-RULED census rows — incl. suspicious SBI←SBI Ventures /
  Welspun Corp←Welspun Holdings / Sun Pharma←Sun Pharma Holdings
  parent-shapes — left PENDING, not applied). Stats: 13 variants
  folded, 126 edge rows re-pointed, **1,515 duplicate edges
  consolidated**, 13 entity rows deleted, 0 FK-retained,
  zero_loss_ok. Post: derive-hyperedges (980 hyperedges/14,638
  incidences regenerated) + graph-rebuild + stamp-centrality;
  integrity 100%. **Verified**: buyers 547→517, duplicate pairs gone
  from the co-supply top — genuine peers now rank (ACC×Ambuja 0.97,
  TMPV×Tata Steel, Adani group pairs); pair mass 6,603→4,942 (high
  band 3,196→1,959). **Closed 2026-11-29**: live `name_dedup.py --check`
  is `0 <= baseline 0` (census 0 clusters); operator-requested apply
  of the 6-case duplicate-ticker plan found all 6 variants already
  absent / no graph rows changed; no re-baseline. Bharti
  Airtel×Bharti Hexacom (0.97) remains the live example the S2
  prereg's alias-exclusion rule covers.

- **Co-supply peer lane — S1+S2 LANDED 2026-11-08**
  (`co_supply_peer_lane.md`; parent: archive/graph/algorithms_adoption_sweep.md S3 verdict). S1: `helpers/graph/co_supply.py` + `make co-supply-peers`
  (report-only; 7 hermetic tests) — buyer-pair shared-supplier
  scoring, `shared/min(n1,n2)` normalization, census-≥4 high band.
  Live: 6,603 pairs ≥2 shared (high 3,196 / watch 3,407), matching
  the census. **By-product finding: entity-duplicate pairs dominated
  the top ranks** (Adani Ports SEZ × APSEZ 0.99, Ambuja Cement ×
  Ambuja Cements 0.98, Titan × Titan Company 1.00 — alias worklist
  for the identity lanes) → eliminated at source same day (see
  "Entity-alias fold round 1"). S2: pre-registration filed BEFORE
  measurement (`doc/local/evaluations/cosupply_precision_prereg.md` —
  hypothesis: ≥4-shared-supplier pairs co-occur in future staged
  editions above the buyer-pair base rate; NO-GO/KEEP decision rule
  frozen; alias exclusion via `entity_identity.fold_registry` as
  defense-in-depth — the Bharti Airtel × Bharti Hexacom 0.97 shape
  is a legitimate prediction, not excluded). Runner
  `helpers/research/cosupply_precision.py` (freeze/score; 7 hermetic
  tests). Instrument frozen: `bench_data/alpha_research/
  cosupply_snapshot.csv` — 4,942 pairs / 517 buyers (universe 285) at
  2026-11-08T16:19:27Z; realization surface = `co_mention_editions`
  newly-staged titles (edition hyper_edges carry no valid_from —
  staging clock caveat recorded). Registration run: realized 0.
  Re-run at each `make derive-co-mentions` close; context-pack
  wiring (S3) gated on the KEEP read.

- **Group-family triage — CLOSED 2026-11-08, operator ruling (b):
  keep both populations** (`bench_data/group_triage/group_triage_report.md`
  + `group_pairs_ge4.csv`, reproducible via `hyper_motifs --pairs-out`).
  The merge-hypothesis REJECTED: 163/169 high-overlap pairs are
  vigil-vs-vigil (Tata/AB/Adani constellations — per-ticker
  related-party disclosures of group-affiliated tickers share members
  by construction; k=3 +30.6 is the derivation working). Ruling
  recorded as a dated paragraph in the `ontology.md` §2.5 `group`
  block: curated redundancy bounded and on record (`Tata` 7/7 RPT
  union coverage, `Adani` 2/2; `Bajaj`/`TVS` kept because RPT-blind);
  no retirement, no constellation-derived edges, no schema change;
  populations separable by `source_ref`. Worklist closed.

- **Range-review follow-ups a6fccfb23..4b6f50912 — EXECUTED 2026-11-04**
  (archive/tooling/range_review_followups.md; completed.md #479):
  R1–R14 all closed same-day — quack bridge cut, connect_shared narrowed
  (plain connect; unsigned explicit at onager/build/server-child only +
  doc/security note), freeze chronology recorded, hyper_spectral finding
  mis-aimed (lane CLI, house pattern #472), refresh-chain smoke leg,
  age-guard wiring tests, qa_gate frontmatter, onager-rationale reword,
  ty bench error + sklearn carve-out, oracle + pinned step contract +
  S1b corpus fastpath, bench guard tests, lanes name guard. Residual:
  none.

- **Thin-tail note quality — D1–D3 remainder — DEFERRED 2026-10-29**
  (archive/pipeline/notes_thin_tail_quality.md; completed.md #452):
  2026-11-17 re-measure (this arc): D1 live = 145 stubs ≤3072 B / 202 ≤4096 B over 1,213 company notes (was 144/202 at 2026-10-29 — flat growth); D2 untickered note-backed = 134 (was 117; +17 drift, partly entity-fold backfill); D3 NULL `metric_label` = 1,990 rows / 401 entities (was 1,553 — grew +437); units percent 1,459 / crore 277 / bps 98 / bn_usd 59 / mn_usd 42 / lakh 30 / (null) 22 / x 3; 523 rows carry a current-vocab noun somewhere in quote (mislabel trap class, unchanged doctrine), 1,467 carry none. D3 re-entry trigger ("vocabulary growth from NEW corpus — re-run the bigram census on the then-NULL set") fired; re-run recorded at `bench_data/thin_tail/d3_bigram_census_2026-11-17.txt` — result NEGATIVE: top bigrams are HTML-table cell fragments (`td td` ×382, `tr td` ×41, `th th` ×98), connectives (`year year` ×71), and neighbor nouns (`market share` ×17 Ashok Leyland 12.8% — correctly unlabeled elsewhere); 0/523 rows gain an honest new label; the genuinely-unlabeled posture stands, the LLM-carrier pass remains the vehicle for the residue and is network/budget-gated, not this arc. D2 verify-open five re-verified live 2026-11-17: PML.BO → Paul Merchants Ltd (parent, ≠ the unlisted demerger vehicle — hold), CARR.MI NO DATA, CARRARO.BO → Carraro India (twin), KER.PA → Kering SA (parent), 6501.T → Hitachi, Ltd. (parent); `HITACHIENERGY.NS` no data on Yahoo. Rulings (leave NULL) hold. The D2 re-run's prior stage file (`$TMPDIR/opencode/findata-graph/ticker_hygiene_stage_untickered.jsonl`) is gone with the 2026-11-16 scratch cleanup — a quarterly re-run must redo all 134 candidates; its SEARCH/WRITE lane exists (`ticker_hygiene.py --untickered --notes-only`) and remains operator-gated (network sweep + triage rulings per D2 trigger (a)). **D3 re-entry trigger re-run 2026-12-24** (live store, `bench_data/thin_tail/d3_bigram_census_2026-12-24.txt`): NULL `metric_label` = 2,194 rows of 79,759; 546 carry a current-vocab noun in the quote; 0 rows gain an honest new label (loose `classify_row` labels 546; the figure-anchored classifier labels 1 — `Dhara Rail Projects` → `order_book`); top bigrams are generic connective/HTML-table fragments (`td td` 640, `of the` 170, `in the` 160, `basis points` 111) — result **NEGATIVE**, same posture as 2026-11-17, the genuinely-unlabeled residue stays for the LLM-carrier pass.
  S1–S5 executed — KF evidence UNION + `--kf-manifest` backfill (KF
  526 → 1,046), `--from-manifest` yfinance lane (139/152 stubs, 1,701
  rows), `--untickered` hygiene (15 resolved, 132 queued in
  `outputs/ticker_hygiene_report.md`), the S2 magnitude skip-guard root
  cause (verified against the entity note, not the edition file; 2,226
  rows recovered, `company_metrics` 76,172 → 78,683), S2.4 ten new label
  patterns (NULL 3,119 → 2,539). Remainder re-measured live 2026-10-29:
  D1 144 stubs at `-size -4k` (≤3072 B; 202 below 4096 B), D2 132
  untickered note-backed entities, D3 1,946 NULL `metric_label` of
  78,683 rows → same-day D3 census round 2 (+9 patterns, credit_cost
  rejected) relabeled 28 id-keyed → same-day LLM carrier pass (session
  agent as carrier over all 1,918 residue groups; 365 rows labeled
  id-keyed under `metric_label IS NULL`, 53 new nouns promoted,
  artifacts in bench_data/thin_tail/) → D3 remainder 1,553 (2.0% of
  78,683; sub-segment levels/growths, peer/industry figures,
  mix/coverage shares, bps deltas, and truncated-subject fragments
  stay NULL by doctrine). Same-day D2 operator triage via menu
  buckets (rulings m00469): 15 tickers filled (5 confirmed India +
  Forbes and Company FORBESCO.BO + 6 foreign home-market — UBS
  UBSG.SW, SMBC 8316.T, NEC 6701.T, Thai Union TU.BK, Piaggio PIA.MI,
  Liberty Media FWONA — + 2 NSE-SME India CGRAPHICS.NS/TECHERA.NS +
  Gujarat Gas GUJGASLTD.NS), 5 dispositions in `entity_ticker_status`
  (Piramal Enterprises amalgamated → Piramal Finance; BPSL/Wabco/
  Shri Lakshmi Cotsyn/Sterlite Power delisted), Forbes Enviro note-meta
  ticker misattribution cleared (EUREKAFORB.NS → null; belongs to
  Eureka Forbes), untickered note-backed 132 → 117; decisions in
  bench_data/thin_tail/d2_triage_decisions.json. Revisit
  triggers: D1 new newsletter editions, ~90
  section-variant + 47 collision curation follow-ups, an explicit
  disposition pass (+4 routed stubs: Baba Jewellers, HKC, TSF Group,
  Time-bound Solutions; Mod-Tek Packaging merged into Mold
  Tek Packaging MOLDTKPAC.NS — operator ruling 2026-10-29:
  `entity_identifiers` alias + stub redirect; fabricated body ticker
  MOTE.NS removed; 0 metrics rows, count stays 117); D2 quarterly re-run + the 5 verify-open
  rows (Paul Merchants Finance, Carraro Group, Kering Beaute, Hitachi
  Energy, Jos Alukkas) + geography-aware suffix preference in
  `identity_ok` — **2026-12-02, done differently than specified**: a live
  search shows the Global Education near-miss is NOT a geography problem
  (Yahoo returns no `GLOBAL.NS`; the 2-token hit is `VIRTUALG.NS` /
  `VIRTUALG.BO`, "Virtual Global Education Limited" — Indian on both
  suffixes, and `GEC.TO` "Global Education Communities Corp." would pass
  the same subset test). Suffix preference cannot separate it. What the
  lane now does: `identity_margin` (`enrich_from_yfinance.py`) names the
  rule that fired (`exact` / `theirs_subset` / `ours_subset` / `alias`),
  and `resolve_one` routes an `ours_subset` match in the `--untickered`
  foreign-accept path to a new `foreign_review` status — reported with
  the candidate, never written. Cost: valid strict-subset foreign fills
  (Thai Union → `TU.BK` shape) now land in review too; those were
  operator-ruled fills (qC) anyway. Indian-suffix path unchanged; D3 vocabulary
  growth from new corpus (re-run the bigram census on the then-NULL
  set), #308 desktop em-dash fallback posture.

- **Review lanes (semantic vs mechanical + cosmetic floor) — EXECUTED 2026-10-22**
  (archive/tooling/ocr_review_lanes_7b122d915_e3147ef3c.md; completed.md #432):
  S1 procedure §4 lanes (`cosmetic` row below Low + anti-inflation rule 3)
  → S2 `review_scan.py` lane labels (`cosmetic` never ranks; collapse to count
  + file list) → S3 roster grouping → S4 freshness record with lane counts
  (`repeat_ledger.json`, line-free fingerprint keyed by rule/path/repeat).
  Measured on `7b122d915..e3147ef3c`: 113 findings → 21 ranked + 92 collapsed.
  No query-visible semantics change → eval-gate not triggered. Gates deferred
  to the operator's next full run.

- **Merger/demerger n-ary hyperedges — EXECUTED 2026-10-21**
  (archive/graph/merger_demerger_hyperedges.md; completed.md #426):
  S1 `hyperedge_types.py` registry (12 families, per-family roles,
  integrity-gated) → S2 `derive_merger_hyperedges.py` derive lane →
  S3 extractor routing + `a[/merger|/demerger[/NAME]]` triage verbs →
  S4 `hyperedge_labels` eval shape (2 question ids, ACCEPT 166/0) →
  S5 docs. First live sitting landed 5 hyperedges with zero dyad rows;
  two apply-time bugs fixed with regression tests. Gates deferred to the
  operator's next full run.

- **Prompt-driven review menu — EXECUTED 2026-10-21** (archive/tooling/
  review_menu_prompt_driven.md; completed.md #424): S1–S6 landed —
  `review_menu.py` backends over the `review_kit` spine, relations/quotes/
  NIC adoption, `coverage_ledger.review` + `security_findings.triage`,
  OCR + markdown-parse checklist walkers; AC#1 journal equivalence;
  eval-gate not triggered (no query-visible semantics change). Demoed
  live on the relations queue (dry-run, 3 real rows).

- **Automated carrier pre-annotation + recommended hints — EXECUTED 2026-10-21**
  (archive/tooling/review_preannotate_hints.md; completed.md #425):
  S1 auto-run `annotate_surface` per surface on every review sitting
  (default-on `--preannotate`, idempotent, non-fatal), S2 `★ recommended`
  menu/packet hints via `carrier_verdict` → per-surface verb mappers;
  captures the decisions-preannotate/menu/carrier work as S0; eval-gate
  not triggered (no query-visible semantics change). Gates (qa +
  integration + perf + advisory) deferred to the operator's go.

- **C901 D1 splits — four named functions scheduled (operator ruling
  2026-09-30)** (`archive/graph/c901_complexity_debt.md` §4.1 "no new
  suppression" vs the lint-audit arc's four new masks):
  `csr.try_shortest_path` (11>10), `extract_relations._process_pattern_matches`
  (12>10), `query.near_duplicate_notes` (12>10), `review_selection.main`
  (11>10; 12 in the working tree since the house checklist grew `main`).
  Each split lands → its `# noqa: C901` comes off. Disposition record:
  `archive/tooling/review_findings_collation.md` (class 8, S6).
  **Batch 1 landed 2026-10-01** (csr, extract_relations,
  review_selection — masks off, parity green; see
  `archive/tooling/c901_d1_split_batch1.md`).
  **`query.near_duplicate_notes` landed 2026-10-01** (split behind a
  parity fixture — byte-identical across pinned hash seeds; mask off;
  see `archive/tooling/c901_d1_split_near_duplicate_notes.md`; the earlier
  batch-2 hold expired — the P2.2 arc was doc-only). **All four ruling
   masks executed.** The earlier statement that two pre-existing query.py masks remained is stale.
   query.py has no remaining `# noqa: C901` masks; `.venv/bin/python3 -m ruff check --select C901 .` reports `All checks passed!`;
   no current repo-wide C901 violation is recorded. No code split is in scope for this census arc.
  **Batch 2 landed 2026-11-21 (lint-audit cleanup, harvest_promotions
  gate arc)**: the 13 functions the audit leg had accumulated since the
  ruling all SPLIT (no new masks — the no-new-suppression doctrine
  held): spectral `_cli` (+`_resolve_orders`/`_sector_targets`/
  `_run_order`/`_qa_guard`), bench_cosine_knn `_bench_corpus` (+
  `_bench_scale`/`_scaled_matrix`), hyper_trails `_trail_stats_mojo_batch`
  (+`_mojo_batch_invoke`), rebuild_memory_search `_search_memory_duckdb`
  (+`_memory_topk_page`/`_memory_macro_page`), gate_query `cmd_rotate`
  (+`_rotation_plan`/`_apply_rotation`), rebuild_script_search
  `_collect_units` (+`_collect_mojo_units`/`_collect_ts_units`),
  rebuild_git_search `_search_commits_duckdb` (+`_git_topk_page`/
  `_git_macro_page`), duckdb_shared `_stem_step` (+`_stem_class_strips`),
  hyper_motifs `_mojo_null` (+`_mojo_null_write_replicates`/
  `_mojo_null_invoke`), database_integrity_check
  `check_fuzzy_duplicate_names` (+`_fuzzy_token_cache`/`_fuzzy_supersets`/
  `_fuzzy_row_superset`/`_fuzzy_collect_pairs`), swap_rewrite_flows
  `drop_entity` (+`_drop_set_null_and_edges`/`_drop_event_and_children`)
  and `rename_entity` (+`_rename_edge_children`/
  `_rename_entity_children`). Every split behavior-identical: 278
  targeted tests across the touched files (swap flows/fk-gate,
  integrity 97, FTS stem-parity battery, hyper motifs/trails/spectral,
  gate_query 55, git-query) + live CLI/query smoke per lane; S608's 39
  sites dispositioned the same pass (per-file-ignores for the swap
  family per the query.py precedent; one real bind fix in
  test_gate_query). `make lint-audit` green; no C901 mask remains.

- **production-store copy census — TRIGGER ARMED 2026-09-29, FIRED
  2026-10-13 — RE-RUN DONE 2026-10-19 (completed.md #415) — BASELINE
  REFRESHED 2026-10-27 — RE-BASELINED 2026-11-08 (completed.md #491,
  `archive/maintenance/ifub_frontier_bfs_and_store_census_closeout.md` —
  the 10-27 refresh had never reached `_FILING_MB`; live values now in
  code, size-watch re-armed below)** (`archive/testing/production_db_copy_audit.md`,
  executed same day): every copy/backup site is verdict-tabled there, and
  the chokepoint is gated deny-by-default —
  `copy_production_db(requestor=...)` + the operator-owned
  `SANCTIONED_REQUESTORS` registry in `tests/helpers.py`, with a static
  check holding call sites and registry in 1:1 lockstep. **REVISIT
  TRIGGER: re-run the census (store sizes, per-run transient,
  backup-lane cost) when any production store roughly doubles** — a
  sanction is sized against the data of its day and decays silently
  otherwise (the keep_all class: copies sanctioned as small became
  307 MiB × 30 per gate run). Store sizes at original filing:
  convo_search 820.5, research 307.2, embed_store 184.6, convo_fts
  102.0, corpus 52.6, graph 39.3 + 39.0, doc_search 24.7 MiB. **Measured
  2026-10-13: convo_fts 232.5 (2.28× — FIRED), embed_store 311.7
  (1.69× — also past 1.5×), research 313.7, convo_search.duckdb 841,
  graph 48.0 + 48.5, doc_search 31.8, corpus 27.2 MiB.** Growth
  drivers: convo_fts/embed_store scale with the harvest+embed lanes
  (gemma cohort rows), so per-copy cost has roughly doubled for the two
  biggest sanctioned classes — the census re-run (size per lane,
  transient per run, backup-lane cost) is the outstanding action.
  **2026-10-14: dead-page reclamation + a maint path for every store
  landed** (store_wide_reclaim, completed.md #391 — ≈84 MiB reclaimed
  across the two passes) — this census re-run stays armed for payload
  growth: reclaim frees pages, never shrinks payloads (store_wide_reclaim
  §F5). **2026-10-19 re-run verdicts:** embed_store 2.08× SANCTIONED
  (downtime-window insurance — it rescued multiple 2-5 h
  cache-blowouts; size was never the factor, operator ruling),
  convo_search_fts 2.51× → its per-run backup RETIRED from the db_maint.
  **2026-10-27 baseline refresh** (`store_sweep.py` `_FILING_MB` updated):
  convo_search.duckdb 414.3, convo_search_fts 304.0, embed_store 435.9,
  corpus 53.3, doc_search 25.1, script_search 3.9, memory_search 2.4,
  md_lint_cache 0.3, graph.xdist-shared.duckdb 58.5, agent_traces
  185.8, sources 41.5, model_usage 1.8 MiB. All size-watch lines now
  silent (ratio 1.0×).
  lane (−79 MiB/run; derived lookup index, minutes-class re-index),
  transient 7 MB (the 2026-09-29 mechanisms held), backup lane 1.96×.
  Standing watch: `size_watch` in store_sweep.py (warn 1.5× / ACT 2×,
  advisory-only) — trigger RE-ARMED on the same rule against the
  2026-11-08 live sizes (the 2026-10-19 baseline is superseded; see the
  census reconciliation below).

   **2026-11-26 census re-run (supersedes the 2026-11-17 baseline; trigger FIRED same day by the size-watch lines — ACT md_lint_cache 5.51×, warn embed_store.duckdb 1.88× / graph.xdist-shared 1.62×).** Read-only block census through `helpers.misc.duckdb_lock.open_read_only`; no live store written. Findings: `embed_store.duckdb` is FLAT in content — live blocks 432.25 MiB ≈ 1.02× the 424.01 filing, the growth was 1,553/3,282 free blocks (388.25 MiB, 47.3%, VACUUM-reclaimable; registered `vacuum=False`); `md_lint_cache.duckdb` was a denominator artifact — 5/10 blocks free (1.25 of 1.76 MiB); `graph.xdist-shared.duckdb` is REAL growth — `e_all_und` 115,148 → 202,994 (+76%), jump dated to the 2026-11-12 RPT/group-lane snapshot refresh (tracked parquet 2,397 → 3,472 KiB at `aa3a7a3d0`; mix: same_group 49,466 / supplier_to 36,586 / subsidiary_of 34,718 / co_mentioned_in 24,190 / semantic_peer 17,834) with only ~2.75 MiB free in-file, so VACUUM reclaims little there. Primaries sit OUTSIDE the watch: `memory/research.duckdb` 285.76 MiB with 491/1,156 blocks free (122.75 MiB, 42.5% — reclaimable via the db_maint lane); `memory/graph.duckdb` 123.51 MiB (quack-served; block split not captured read-only). Embed-store containment: 327 of 230,391 SQLite keys absent from the DuckDB cache (0.14%, embeddinggemma note/doc/script/memory rows) vs 26,689 DuckDB-only — the legacy file is NOT a redundant copy; it stays (operator ruling: SQLite is the legacy leg, DuckDB the primary). Backup-lane cost: 46 files / 7,951 MiB → 29 / 4,506.3 MiB (3,444.7 MiB freed 2026-11-26: the hash-identical embed snapshot twin, the uncompressed pre_s1–s5 forensic set of the closed 2026-11-07 polyadic arc, cutover-morning `research.snapshot.db.zst`, the husk `gate_runs_backup.duckdb.zst`, inert wal/shm stragglers, the uncompressed pre-cutover .db twin, the accidental `.zst.zst` embed copy, the rebuildable xdist-fixture backup, and the 2026-11-21 sidecar one-offs superseded by the Nov 26 `memory_sidecars_backup.tar.zst`; documented anchors KEPT: `research_backup.db.zst` (build_route_p4 mapping), the #551 pre-cutover anchor (payload SHA256 f547a037… re-verified), the `pre_alias_fold` pair cited above (:106/:126), the frozen FTS5 twins + parquet-axis tars). Transient NOT re-measured this pass (the 2026-11-08 figure 163.7 MiB stands). Actions: `store_sweep._PRIMARIES` renamed to `memory/research.duckdb` so the canonical store stops warning as unregistered (supersedes the 2026-11-08 keep-the-warnings ruling — ownership is unambiguous now, and a restored legacy `memory/research.db` would now warn, the correct post-cutover posture); `_FILING_MB` re-derived to the 2026-11-26 live values, `note_vectors.duckdb` 49.26 recorded at its first census, `gate_runs.duckdb` 0.01 encoding the 12 KiB zero-table memory/ husk (real index: `outputs/gate_runs.duckdb`); size-watch re-armed (all lines quiet at filing). Residue: the `snapshot_db.py` restore hint and the `db_maint.py` / `maint.py` docstrings repointed to `research.snapshot.duckdb.zst` (what `--duckdb-snapshot-only` actually refreshes); `DEFAULT_OUT`/`DEFAULT_DB` stay the SQLite rollback-anchor pair by design (snapshot_db.py S1 comment). Compaction EXECUTED 2026-11-26 (operator-authorized copy-rebuild): `embed_store.duckdb` 795.51 → 430.26 MiB via `COPY FROM DATABASE` swap (1,721/1,721 blocks, 0 free; 256,899 rows multiset-verified); `research.duckdb` 285.76 → 155.76 MiB via verbatim-DDL replay — `COPY FROM DATABASE` cannot take it (alphabetical table order violates the `concepts.broader_id` self-FK mid-copy) and `EXPORT DATABASE` refuses self-referencing FKs (duckdb 2.0.1), so all 33 table / 21 index / 3 view / 5 sequence DDLs were replayed in FK-topo order with `concepts` loaded by iterative ready-set rounds (parallel append ignores ORDER BY for FK checks; ALTER ADD FOREIGN KEY is unimplemented); schema + 193 constraints (incl. 7 FK) + sequence positions + per-table multiset verified before the atomic swap; pre-compact zst anchors: `db-backup/{embed_store,research}_backup_pre_compact_2026-11-26.duckdb.zst`. `_FILING_MB` embed re-based 795.51 → 430.26 post-swap.

   **2026-12-24 census re-run (trigger FIRED by ACT sources.duckdb 2.21×; read-only `pragma_database_size` block census, no store written, no compaction).** Sources decomposed: live content 32.00 MiB (128 used blocks) = 1.42× the 22.51 filing + 17.75 MiB free (71 blocks, 36% of the 49.76 MiB file) — real content growth plus bloat; compaction candidate (~18 MiB reclaimable), operator call. **COMPACTED
   2026-12-24 (operator go):** DuckDB `VACUUM` returned no blocks
   (0.03 s no-op at 2.0.1), so a faithful copy-rebuild (original DDL +
   `INSERT SELECT`, 19/19 constraints, 4 views, row counts verified)
   swapped under the store `io_lock`: file 49.76 → 30.26 MiB (20.5 MiB
   reclaimed); pre-compaction copy kept at
   `$TMPDIR/sources_pre-compact_2026_12_24.duckdb` pending operator
   deletion. Convo content FLAT (live 1,383.75 MiB ≈ 1.02× filing; file 1,489.01 carries 105.25 MiB free); embed live 471.50 (1.10× the 430.26 post-compact filing, 38.75 MiB free); agent_traces file 363.26 (1.49× — just under WARN; live 289.50, 73.75 MiB free); note_vectors 71.01 (live 52.25 ≈ filing, 20 MiB free); doc_search live shrank (79.50 vs 95.01 filing). Primaries outside the watch: `memory/research.duckdb` 322.26 MiB file, `memory/graph.duckdb` 138.76 MiB (quack-served; the wire pragma returns zeros, block split not captured — same limit as prior censuses). `graph.xdist-shared.duckdb` ABSENT at census (120.51 baseline stands). Actions: `_FILING_MB` re-derived to the 2026-12-24 file sizes in `store_sweep.py` (sources carries its bloated size pending compaction, per the Nov 26 embed precedent), size-watch docstring date updated, `tests/test_store_sweep.py` 9 passed (synthetic baselines — no live values pinned); the 0-byte `memory/research.db` tombstone behind the unregistered-store warning removed (the `connect()` tombstone guard prevents recreation). Size-watch silent at filing; dry-run reclaimed 0.0M across 14 stores.

   **2026-11-17 census reconciliation (supersedes the 2026-11-08 block below).** `helpers/maintenance/store_sweep.py` `_FILING_MB` re-derived from the live 2026-11-17 store measurements; `size_watch` baseline comment, its docstring, and the module docstring now say 2026-11-17: graph.xdist 74.51, convo_search 1286.76 (post-#524 compaction: 3,170.01 → 1,286.76), embed_store.duckdb 424.01, embed_store.db 527.07, doc_search.duckdb 99.76, memory_search.duckdb 13.26, script_search.duckdb 17.26, note_search 216.76, corpus 58.81, doc_search 43.55, memory_search 6.64, md_lint_cache 0.32, agent_traces 221.01, sources 22.51, model_usage 1.26. Two consistency fixes landed with it: the dead `memory/script_search.db` baseline entry (never a sweep row — it is not in `db_maint.SIDECAR_SQLITE`; the live sidecar is `memory/script_search.duckdb`) was removed and replaced by a `memory/script_search.db` owned-elsewhere ruling matching the git_search.db/legacy FTS5 doctrine, and baselines were recorded for the four swept stores that had none (embed_store.db, script_search.duckdb, doc_search.duckdb, memory_search.duckdb). `memory/git_search.db` and `memory/script_search.db` are now reported `[owned elsewhere]` by rebuild_git_search.py / rebuild_script_search.py (legacy rollback, live path is the `.duckdb` sidecars). The dry-run exited 0 over 15 registered stores; size-watch lines are silent at the new filing (all ratios ≈1.0×).

   Unregistered stores still on disk (both warnings stay visible; operator ruling 2026-11-08 unamended): `memory/research.duckdb` (now 69,742,592 B / 66.51 MiB; built 2026-11-09, generation 782975, source memory/research.db — keep visible and unregistered: do not adopt into db_maint, do not delete) and `memory/gate_runs.duckdb` (12,288 B, zero tables; live gate index is `outputs/gate_runs.duckdb`, ~307 MB). Both are registry drift candidates but untouched in this arc. **Superseded 2026-11-17 (swap-readiness arc, operator via session):** `memory/research.duckdb`, its lock files, and the tracked DDL `schema/duckdb/research.sql` were deleted; `schema-dump --check` passes at 21 DBs and `test_schema_drift` stays green. The keep-ruling above stands as history.

   The 2026-11-08 census reconciliation (kept as history): `helpers/maintenance/store_sweep.py:272-285` carried the 2026-11-08 MiB filing: graph.xdist 66.26, convo_search 3170.01, embed_store 450.09, convo_fts 486.66, corpus 58.46, doc_search 30.19, script_search 4.32, memory_search 3.14, md_lint_cache 0.30, agent_traces 211.76, sources 47.26, model_usage 1.76.

   Live `memory/convo_search.duckdb` is 3,323,998,208 B (3,170.01 MiB), not the earlier 2,491.8 MiB estimate. `helpers/maintenance/store_sweep.py --dry-run` exited 0 over 12 registered stores, reported no size-watch ACT lines and reclaimed 0.0 MiB; SQLite sidecar freelist remained 0 and page size 4096.

   The dry-run reports `memory/git_search.db` and `memory/note_vectors.duckdb` as owned elsewhere (their own rebuild/vector owners), while `memory/research.duckdb` remains the one unregistered stale derived file (50,081,792 B, built 2026-10-19 from `memory/research.db`, generation 615698) and `memory/findata-graph.db` remains an unregistered 0-byte artifact; both warnings stay visible and neither was changed. Owner disposition 2026-11-08: keep both stores visible and unregistered — do not adopt them into `db_maint` and do not delete them. Post-maint observation (same day): `memory/findata-graph.db` is no longer on disk (operator-removed; the ruling stands as history) and `memory/research.duckdb` is unchanged at 50,081,792 B.

   Backup directory `/mnt/data/findata-graph/db-backup` (repo symlink `db-backup/`) contained 21 files, 4,229,130,159 B total; `.zst` files 2,201,659,311 B, raw `.db` files 2,027,438,080 B, and other sidecars 32,768 B. The eight currently named per-store backup artifacts (convo_search, embed_store, memory_sidecars, convo_corpus, research, graph, agent_traces, model_usage backups) sum to 1,704,221,448 B compressed. The directory total includes duplicate snapshots and five 405,487,616-byte `research_backup_pre_*` files, so it is not itself a per-run transient measurement; no backup was deleted.

   The 2026-10-19 per-run transient figure remains 7 MB; it was not remeasured because an isolated targeted-test attempt failed before setup with `OSError: [Errno 30] Read-only file system: '/mnt/data/tmp/store-census-chain-20261108'`. No test ran in that attempt and no temp directory was created. Re-measured 2026-11-08 once the operator made `/mnt/data/tmp` writable: `tests/test_integration_maint_chain.py -q` under `pytest --basetemp=/mnt/data/tmp/store-census-chain-20261108` — 9 passed in 75.41 s, transient footprint 171,670,450 B (163.7 MiB), entirely outside the repo tree. The 7 MB figure is now historical only. No full gate was run in this arc (none was authorized); validation stayed on targeted tests per gates.md.

- **production-DB copies in tests (§D2) — CLOSED 2026-09-29 (schema class
  migrated; downsampler class adjudicated VALID)**: the schema-only class
  migrated onto a shared per-run `schema_template()`
  (`tests/_tmp_hygiene.py`, same flock+atomic-publish S1 mechanism as
  `trimmed_template`; production schema + db_meta, zero rows, VACUUMed
  tiny — FTS5 gotchas encoded: `delete-all` only for contentless/
  external-content tables, never DELETE shadows). Migrated consumers:
  test_fuzz_shortest_path (the ~308 MB/worker vacuumed copy), test_graph
  `_minimal_db`, both extraction/events CLIs, snapshot_cycle,
  near_duplicates (both sites). **Operator adjudication 2026-09-29: the
  remaining downsampler class (`test_integration_maint_chain.py`,
  `test_integration_note_writers.py`) is a VALID use case** — they pin
  assertions against real downsampled production data (company subsets
  with live edges/tags/metrics), which no template can substitute; their
  per-scope backups stay, guarded by the allowlist. `helpers.py`
  `copy_production_db` stays as their sanctioned builder. No further
  D2 work — superseded the same day by the estate-wide chase
  (`archive/testing/production_db_copy_audit.md`, the census item above),
  which fixed the keep_all amplifiers D2's census never listed,
  content-pruned note_writers, and gated the chokepoint.

- **trace-analyzer coverage — EXECUTED 2026-09-26 (#303)**
  (`archive/tooling/trace_analyzer_legs.md`): 10 legs + `--legs` landed
  (`reliability`, `spend`, `side_effects`, `load_health`, `plan_routing`,
  `failure_forensics`, `session_economics`, `overhead_tax`, `turn_quality`,
  `store_range`); census now reads 29 of the original 39 columns (111
  populated store-wide, 90 read, 21 unread) and S1 surfaces the orphaned
  `fact_log` (527 prime "provider stream failure" + 1419 model-resolution
  warnings). S5 materialized zcode cost from the existing price table
  (3160/3160 requests priced, $71.5713) and, in doing so, exposed a token
  convention bug — zcode's `input` is inclusive of cache reads, opencode's is
  exclusive — that had been double-counting every cross-source token total
  and billing zcode's cache at the uncached rate; the subset invariant
  against `mu` went from violated on 9/10 days to holding on 9/11, and the
  local/quota-wide cost ratio from an impossible 1.87x to 0.346x. Lane-4's
  open question (§6 of `doc/local/engineering/capture_traces.md`) also
  settled: the 22M-token turn is 134 sequential requests summed, not a
  context overrun. S11 concluded with no join — 6 of 7 dead columns are
  empty at the source, and the one genuinely partial column
  (`error_message`, 16/3160) needs a schema addition, not a loader fix.
  Closed 2026-10-02 by `trace_error_forensics` (completed.md #337): the
  column landed on the request schema and every provider-absent column
  got a disposition label (`report --legs column_dispositions`).

- **gate_query integrity/verify grammar gap — IMPLEMENTED 2026-09-29 (completed.md #313; designed #302)**
  (`archive/tooling/gate_index_grammar_coverage.md`): the integrity and verify
  report titles never matched the `# make <target> — gate report` block grammar,
  so parse offsets stayed 0 and every gate_query invocation (main() auto-refresh)
  rescanned them in full: 47.3 of 48.9 MB corpus bytes. S1–S3 executed exactly as
  designed (search_tui grammar reuse → both gates indexed; rotate catch-up —
  97 runs / 31.5 MB archived, live file 22 MB; loud zero-block invariant).
  Measured: backfill 918 s one-time (564 runs: integrity 195, verify 170,
  0 parse errors); incremental refresh 1.29 s → **0.65 s median**;
  `latest --gate integrity` / `failures` / `timing` live.

- **gate_query historical/artifact intelligence — EXECUTED 2026-09-24 (#286)**
  (`archive/tooling/gate_query_improvements.md`): added run comparison,
  historical test queries, failure clustering, generic/native artifact
  ingestion, timing/critical-path views, and an end-to-end CLI example.
  Full-QA fixes covered xdist custom-option registration in QA/integration/
  advisory and the scheduler-sensitive regex guard.

- **test_data normalization — EXECUTED 2026-09-24 (#285)**
  (`archive/testing/test_data_items.md`): `gate_query` now retains immutable
  per-run JUnit/manifest artifacts, indexes 15-field normalized test facts with
  phase/marker/worker/fingerprint metadata, handles missing/corrupt artifacts,
  and rebuilds retained facts through `refresh --full`. Existing DuckDB schemas
  migrate additively; the non-live suite passed 3476 tests with 3 skips.

- **QA live-test isolation — EXECUTED 2026-09-24 (#284)**
  (`archive/graph/qa_live_test_isolation.md`): `gate_query` history
  identified the run-34→37 pytest jump (116.64s → 155.62s). Three live
  parity tests were moved to advisory `live-invariants`; the synthetic
  `--all` test now stubs routed lanes and runs in 0.46s instead of 16.68s
  after pair reuse (39.15s before it).

- **gate_query test-run search — EXECUTED 2026-09-24 (#282)**
  (`archive/tooling/gate_run_search.md`): DuckDB index + CLI over the
  append-only gate reports — latest-run digest, failed-test details
  (junitxml-backed), timing-vs-budget history, byte-offset incremental
  refresh, zstd rotation into `outputs/archives/`. Solves the
  prompts-parsing-huge-gate-output problem; writer enhancements land in
  `tests/run_gate_report.py` (junitxml, Commit/Worktree/Exit meta).

- **scipy routing dispatch — EXECUTED 2026-09-23; pair-reuse follow-up
  EXECUTED 2026-09-24 (#283)**
  (`archive/graph/scipy_routing_dispatch.md`,
  `archive/graph/scipy_all_pair_reuse.md`): all five
  routes are closed. SCIPY serves closeness/harmonic, `L1B_FOLD` serves
  betweenness, pref-attach has the consent gate plus exact bounded top-K
  heap, routed metrics are skipped by the centrality stamp lane, and hop
  metrics are closed under their measured/cache-backed path. The follow-up
  makes `--all` compute the closeness/harmonic dijkstra pair once instead
  of once per metric: 14.16 s median became 7.26 s, saving 6.90 s with
  invocation-scoped reuse and no persistent cache surface.

- **scipy_algos umbrella batch — FILED 2026-09-23, five children
  DEFERRED + ARCHIVED 2026-09-23** (completed.md #272–276; triggers
  recorded in each record): `personalized_pagerank` (**UN-DEFERRED +
  EXECUTED 2026-11-06** via the scipy exact-solve lane — completed.md
  #484: `compute("pagerank_personalized")`, CLI
  `pagerank-personalized`, GET /api/graph/personalized-pagerank,
  batch `--all-ppr-top50` into the new seed-keyed `ppr_results` table
  (schema v17); the Onager wrap stays forbidden — the scipy lane sits
  beside Onager; **hybrid per-sector slice landed same day**
  (archive/graph/scipy_personalized_pagerank.md §5c: `--sector` /
  `sector_scope=True` / `?sector=1`, solve on seed's sector cohort ∪
  direct relational neighbours; batch stays global; **solve engine
  went kernel-first 2026-11-14** — Rust power iteration, 10.3×/seed,
  parity 1.7e-13, batch/set-teleport/α-curve/asymmetry surfaces —
  `archive/graph/graph_kernels_ppr_lane.md`, completed.md #523),
  `maximum_flow` (**un-deferred + implemented 2026-09-24** via
  `archive/graph/scipy_st_lanes_routing_switch.md`), `minimum_spanning_tree`
  (need still deferred), `yen_k_shortest` (**un-deferred + implemented
  2026-09-24** via the same proposal),
  `link_prediction_kernel` (SQL L1c delivered exact at 0.65 s).
  Implemented from the batch: Katz exact-solve + eigsh eigenvector
  lanes (`helpers/graph/scipy_bridge.py`, opt-in, no dispatch flip) +
  the two s-t lanes (Yen / max-flow) behind the ROUTING switch with
  wall-clock budget guards.
  (children of `archive/graph/scipy_graph_bridge.md`, umbrella patch
  `scipy_algos`): Katz (exact solve retires the 1e-4 alpha pin;
  near-critical alpha restores the flattened spread),
  personalized PageRank — archived (restart-hardcoded bug),
  eigenvector eigsh (robust fallback where Onager
  hits "Convergence failed after 100 iterations"; Onager stays
  default), maximum flow — **un-deferred 2026-09-24** (Dinic, retired
  igraph seat, read-only — s-t has no per-entity metric shape; ROUTING
  switch + budget guard), minimum spanning tree — archived (deferred
  need wired; Kruskal toy oracle), Yen K-shortest — **un-deferred
  2026-09-24** (new capability, opt-in; ROUTING switch + budget guard).
  Full 27-public csgraph surface accounting added as
  the umbrella's §7 footnotes (owned-elsewhere / converters /
  no-consumer-recorded dispositions, nothing else silently owed).

- **Served-vs-stamp convention fork (closeness/harmonic) — RESOLVED
  2026-10-02 (Onager C++ source verification)**: the fork is the
  `listed_on_index` edge set, not a formula or constant. Verification
  (appendix to `doc/improvements/archive/graph/scipy_routing_dispatch.md`): (a) Onager C++/Rust source
  (`onager/src/algorithms/centrality.rs`, `external/graphina/src/centrality/`)
  has **no global normalization** — closeness = improved
  Wasserman-Faust `(reachable/sum)*(reachable/(n-1))`, harmonic =
  `sum(1/d)`, both pass through FFI unchanged; (b) stored
  `graph_analytics` `closeness_centrality`/`harmonic_centrality` are
  **bit-exact** with the lane on the all-edges projection
  (`max_abs = 0.00e+00`, n=22054 nodes, 1734 contract names); (c) the
  "underived ×1.2383 constant" is **disproven** — the all-edges/ex-index
  ratio is not constant (closeness p10/med/p90: 0.8829/0.9133/0.9538;
  harmonic: 1.1077/1.1419/1.1795) and ranks stay nearly identical
  (ρ ≥ 0.9596). Resolution: keep the current posture
  (scipy_routing_dispatch §2) — serve the all-edges lane, preserve
  bit-exact. The "black-box C++ normalization" and "underived constant"
  theories were refuted by source inspection; reconciling by unifying
  the projection would shift served absolutes (-4-12% closeness,
  -10-18% harmonic on disconnected components) with no net gain since
  rankings are preserved.

- **graph_perf_l1 S1 write-surface call — RESOLVED 2026-09-23**: the
  restricted-source lane writes `graph_analytics` (the contract's own
  home; write_analytics UPSERT, --apply); the v_centrality_* stamp
  keeps full-walk semantics. Implementation:
  `helpers/graph/scipy_bridge.py` (scipy route (d), owned by
  scipy_graph_bridge.md; 2.9 s wall both metrics; contract alive in
  research.db, mirrored at
  snapshots/parquet/sqlite/). See the §3 surface note in
  graph_perf_l1_bfs_scale.md. (An earlier "orphan parquet" reading of
  the sqlite mirror was wrong — corrected 2026-09-23.)

- **§G2 word-overlap alias guard + §G3 discard-persistence noise gate** — executed as `doc/improvements/archive/graph/word_overlap_alias_guard.md` (completed.md #218, 2026-09-09).

- **HGX D10 prediction/motifs lanes** (D4 EXECUTED as hgx_first_scaling
  #241: h_edge/h_incidence cache + SQL consumers + hyper API —
  remaining trigger: hyper-native link prediction, unstarted). D10
  **LANDED 2026-10-22 (S1):** `helpers/graph/hyper_predict.py` — three
  score lanes (jaccard, s-walk s∈{2,3}, stationary-π via
  RW_stationary_state), star-native only (no clique projection), per
  prediction-grade family (edition/theme/sector/industry/sub_sector/
  org_membership), report-first, `--apply` (D13 opt-in) writes the
  `hyper_link_prediction` metric. `event`/`jv`/`country` stay opt-in.
  stays gated on incidence density (measured 2026-09-15: group 8/k=3.8,
  jv 6/k=2.0; hyper_edges 533 live).
  [2026-10-19 RESTATEMENT (hyperedge_density_dq): the two-family gate
  (group/jv) watched two of the LEAST-dense families while edition/
  industry/sub_sector/sector/theme carried the real higher-order mass —
  and the event family (the largest) was structurally capped at k=2
  until `event_participants` (v16) landed. The gate is now the
  per-family density TABLE below, re-measured live after the S1
  event-family convergence (stale/sub-threshold event labels pruned,
  1,252 → 1,133). D10 reopens PER-FAMILY, never globally:

    | family | edges | k=1 | k=2 | k≥3 |
    |---|---|---|---|---|
    | event | 1,133 | 0 | 1,133 | **0** |
    | edition | 222 | 1 | 0 | 221 |
    | industry | 119 | 22 | 12 | 85 |
    | sub_sector | 110 | 17 | 12 | 79 |
    | sector | 42 | 0 | 1 | 41 |
    | org_membership | 34 | 4 | 1 | 29 |
    | country | 21 | 11 | 3 | 7 |
    | theme | 12 | 0 | 0 | 12 |
    | group | 9 | 0 | 5 | 4 |
    | jv | 6 | 0 | 6 | 0 |
    | **total** | **1,708** | **55** | **1,173** | **478** (28.0%) |

  mean density 5.93. One-query re-measure:
  `SELECT edge_type, COUNT(*) edges, SUM(k=1) k1, SUM(k=2) k2,
  SUM(k>=3) kge3 FROM (SELECT he.id, he.edge_type, COUNT(hi.entity_name)
  k FROM hyper_edges he LEFT JOIN hyper_incidences hi ON
  hi.edge_id=he.id GROUP BY he.id) GROUP BY edge_type;`
  Reopen triggers, per family: edition/industry/sub_sector/sector/theme
  are prediction-grade NOW (k≥3 ≥ 60% of family edges) — the blocker
  for D10 is the engine decision (hgx-native predictor vs D15-class),
  not density. event/jv reopen when participant data arrives (speakers
  cannot join events upstream — measured 0/1,477); group re-measures on
  every same_group derive. Register note: the old "edge-touched n ~10×
  above 1,722" condition was the longest_chains S3 cap baseline
  (`archive/graph/longest_chains_cap_policy.md`), NOT a D10 density
  condition — two gates had been merged in the scratch register;
  density is the only D10 gate.]
  [2026-12-24 RESTATEMENT (dating backfill APPLY, hunt item 2): the
  `hyper_edge_dating` #599 S2 writer finally ran gated — 161 edges /
  1,570 incidences dated in one transaction (edition 117, event 33,
  jv 6, merger 3, demerger 2 resolvable; live dated now 203/369 =
  55% incl. derive-stamped rows; blockers are source absence: edition
  unresolved 63, event no-date 122, demerger no corporate record 17).
  `hyper_predict_bank.py` also repaired (raw SQLITE ATTACH of the
  tombstone path → `helpers.core.db.connect` routing) and now runs
  its temporal split for real: edition cutoff 2026-07-17 (73/73),
  event cutoff 2025-01-01 (19/24), recall@k ≈ 0 across all three
  lanes — an honest null where the split was previously empty.
  **D10 ENGINE DECISION 2026-12-24 (operator go):** full bank across
  all six prediction-grade families — recall@k = 0.0 in every cell
  except edition/event single-digit hits (best: event holdout
  jaccard recall@100 0.294 on 34 truth pairs; every temporal cell
  ≤0.0016). Three diverse lanes converging on ~0 is a signal absence,
  not an engine gap, so no D15-class predictor build is justified:
  **D10 CLOSED as null-signal** (spectral-lane Nov-29 precedent).
  Reopen only on a named link-prediction consumer with a recall
  floor, or feature/embedding signal entering the candidate set.]
  [2026-11-02 RESTATEMENT (hgx shelf re-probe): the 2026-10-19 table
  above is STALE — the live store is now 11,693 hyperedges / 51,554
  incidences / mean density 4.41 (6.8× edges via the later supply,
  subsidiary, group, index, merger, demerger arcs; event k≥3 is
  STILL 0 — participant data never arrived). Live per-family:

    | family | edges | k=1 | k=2 | k≥3 |
    |---|---|---|---|---|
    | supply | 8,733 | 7,521 | 592 | 620 |
    | event | 1,099 | 0 | 1,099 | **0** |
    | subsidiary | 724 | 271 | 71 | 382 |
    | group | 506 | 0 | 66 | 440 |
    | edition | 225 | 1 | 0 | 224 |
    | index | 57 | 0 | 0 | 57 |
    | industry | 119 | 21 | 12 | 86 |
    | sub_sector | 110 | 16 | 12 | 80 |
    | sector | 42 | 0 | 1 | 41 |
    | org_membership | 34 | 4 | 1 | 29 |
    | country | 21 | 11 | 3 | 7 |
    | theme | 12 | 0 | 0 | 12 |
    | jv | 6 | 0 | 6 | 0 |
    | merger | 3 | 0 | 2 | 1 |
    | demerger | 2 | 0 | 2 | 0 |
    | **total** | **11,693** | **7,845** | **1,867** | **1,979** (16.9%) |

  36 edition and 35 event rows are duplicate-label duplicates (same
  member set) and collapse under the HGX member-tuple contract.
  Prediction-grade by the k≥3≥60% test is now edition, industry,
  sub_sector, sector, org_membership, theme, PLUS group (87%) and
  index (100%); supply (7.1%, mass is singletons) and subsidiary
  (52.8%) carry k≥3 mass but fail the test — the engine decision
  stays the D10 blocker.]

  D11 residue: RESOLVED 2026-09-19
  by the subsector authoring pass (completed.md #258,
  `archive/graph/subsector_authoring_pass.md`) — 16 buckets → 8
  cleared by SUB_SECTOR_ALIASES additions (incl. the Gaming leaf) +
  8 covered by per-note authored `subsector:` (81 notes; every member
  company resolved, `unmapped_authored` empty). The label-level
  worklist detector still lists the 8 authored-covered labels — they
  re-ask on future label drift by design (S4 reopen intent).

- **HGX unlock shelf — 6 trigger-gated capabilities** (D10 archive §4
  claims these "land in pending.md"; they never did — recorded here
  2026-10-28 with first probe verdicts; full detail + do-not-re-probe
  gates: `archive/graph/hgx_unlock_shelf_probe.md` #451). All six
  verified present in
  hypergraphx 1.8.0 (`prediction` module is NOT — §3 first-party lane
  stands). Entry-point corrections vs the archive table:
  `compute_directed_motifs` → `hypergraphx.motifs.directed_motifs`;
  `calc_HO_shortest_paths` / `calc_prop_true_dyad_paths_per_spl` /
  `calc_sizes_redundancies_of_shortest_paths` →
  `hypergraphx.measures.shortest_paths` (not s_centralities);
  `core_periphery` → `hypergraphx.communities.core_periphery.model`.

  **[2026-11-02 RE-PROBE (trigger 2 FIRED — live store 6.8× the
  2026-10-28 baseline):** lane 1 NO-GO re-confirmed (norm_delta 0.0
  on every measurable family, merger now included; census-visibility
  defect unchanged). Lane 2 re-measured: edition L3 0.5486 / L4
  0.4006 (was 0.637/0.485), industry/sub_sector/org_membership still
  ≈0.0 — verdict unchanged. Lane 3 FIRST MEASURED: per-order
  Laplacians build to max_k (edition 34, industry 51, sub_sector 50,
  org_membership 31 orders) and commute on sub_sector but NOT on
  edition/industry/org_membership. ~~commute on sub_sector~~ CORRECTED
  2026-11-02 (#472): not reproducible — boundary max|L_i-L_i+1| is
  O(order) (2.0, 3.0, 4.0, ...), structurally non-commuting; ALL four
  default families read NOT under the production check. Lane 4 BLOCKED UPSTREAM: HGX 1.8.0
  `calc_HO_shortest_paths` → `dict_to_df` raises "ValueError: setting
  an array element with a sequence" (measures/shortest_paths.py:262)
  on this py3.14/numpy stack — code bug, not data. **BLOCKER
  RECLASSIFIED 2026-11-02 (hyper_trail_bipartite_bfs_lane):** lane 4 is
  no longer waiting upstream — we own the implementation. The upstream
  fix is a dead end twice over (1.8.0 is the newest release AND a
  patched dict_to_df would still allocate n^2-dense ~2.7 GB at 18,233
  entities); the unit-cost trail lane goes repo-native (scipy bipartite
  BFS over `h_incidence`, proposal filed 2026-11-02, 5.1 ms/source
  measured). Lane 5 measured on
  largest components: edition is the only single-component family
  (771/771 nodes); industry/sub_sector/org_membership LCs hold
  6%/5%/15% of nodes — any diffusion lens there needs component
  handling first. Lane 6: core-periphery MEASURED (top-coreness ≈1.0
  gradient on edition/industry; 49.7 s @771 nodes, 22.9 s @984 —
  expensive), HySC/HypergraphMT blocked on missing scikit-learn (venv
  lacks the hypergraphx[ml] extra — LOCAL action, not upstream: verified
  2026-11-05 `uv pip install --dry-run 'hypergraphx[ml]'` = 5 packages,
  incl. scikit-learn 1.9.1; hy_sc/model.py imports sklearn.cluster.KMeans
  with a `KMeans = None` fallback; hypergraph_mt/model.py has no sklearn
  import). **UNBLOCKED + WIRED 2026-11-20 (#549,
  `archive/graph/hgx_unlock_lanes_and_emeans.md`):** sklearn 1.9.1 +
  faiss-cpu 1.16.0 installed; community lanes `hyper_hysc.py`,
  `hyper_core_periphery.py` (sector smoke 14.8 s @1225 nodes), and
  `hyper_hypergraphmt.py` (opt-in slow) landed, dry-run default.
  hyperlink_communities blocked on
  an upstream pickle bug ("Failed to load pickle 'None.hlcd'" — exception-type
  mismatch: readwrite/io_pickle.load_pickle wraps any failure as
  ReadwriteError, never FileNotFoundError, so the caller's `except
  FileNotFoundError` fallback never fires; save path also needs
  expose_data_structures a numpy array lacks; density wall stands).
  Giant-k families re-characterized 2026-11-05 (was "unprobed at full
  scale"): country 10 k>=2 edges LOAD (919 nodes, max edge 850, 0.34 s);
  index 57 LOAD (1,274 nodes, max edge 752, 0.13 s); group 506 /
  subsidiary 451 / supply 709 RAISE the `k2_cap` guard in
  hyper_spectral.py load_family (count guard, not the max_k order cap).
  Spectral cost country max_k 60->850 = 3.0->2.9 s (RSS ~173-179 MB).
  Deferred with the source proposal: `archive/database/market_cap_f1_hypergated.md`
  (#480, 2026-11-05 post-review, S4 banked and S5/S6 parked).
  Detail: the Re-probe 2026-11-02 section of archive/graph/hgx_unlock_shelf_probe.md.]

  1. **Motifs census** (`compute_motifs`, `directed_motifs`) — PROBED
     2026-10-28, **NO-GO on current data**: order-3 census (runs=10,
     seed=42) over every k≥3 family returns ONLY the trivial
     within-edge triple (industry 12, sub_sector 9, org_membership 7,
     group 2, sector 1, country 1; edition 0, theme 0) — zero
     multi-edge intersection motifs, norm_delta 0.0 throughout (no
     enrichment vs config model). ~~Cause: node pools (270–1,211) are
     large relative to edge counts (4–85) → cross-edge 3-node overlaps
     essentially never occur.~~ **Cause CORRECTED 2026-10-30
     (hgx_over_dyads S5):** the census only SEES edges of size ≤ order
     (`get_edges(size=order, up_to=True)`) — order 3 measured 24.0% of
     live incidence mass, 93.1% of it event-family clique-expanded dyads.
     Cross-edge 3-node overlap is in fact MET live (edition 714 entities
     in ≥2 edges; listed_on_index 753/744; same_group 903/320) — the
     blocker for any future census is the visibility defect, not
     sparsity. REOPEN trigger remains: re-probe only with a census that
     sees the full incidence (or a deliberately clique-expanded one).
     **TRIGGER FIRED 2026-11-30 — measured, lane stays closed on the
     merits** (`archive/graph/hgx_unlock_shelf_probe.md`, Lane 1
     re-open block). Clique expansion to order-subsets
     (`itertools.combinations` + dedupe + `Hypergraph(edge_list=...)`)
     covers 100% of incidence, and the reopened `compute_motifs`
     (order 3, `runs_config_model=0`) does return cross-edge keys:
     edition 76,203 triples → ((1,2),(1,3)) 271,729 /
     ((1,2),(1,3),(2,3)) 78,924; theme 169,902 → 117,754 / 170,912;
     org_membership 1,890 → 1,695 / 11,103; industry 8,972 → 1,403 /
     78,409. Verdict UNCHANGED (NO-GO): the HGX motif vocabulary is the
     within-edge subset lattice, so every non-trivial key is a
     tree-vs-triangle 2-section distinction with no family-specific
     signal, and the family-specific statistic (full-incidence
     pair-overlap census, `helpers/graph/hyper_motifs.py`) was already
     REJECTED 2026-11-20 (`archive/graph/harvest_promotions_and_census_writeup.md`
     §2.4). Remaining trigger: a consumer needing motif/overlap QA on a
     deduplicated panel. **Deduplicated panel BUILT 2026-11-30:** the
     "period-panel duplication" was edition title-variant duplication
     (107 underscore spellings, retired dyad extractor); fixed at
     derivation + ported (`harvest_promotions_and_census_writeup.md`
     §2.3 correction). Post-fix edition overlap census reads ENRICHED
     at k=2 (+5.45) and k=3 (+9.33) — the earlier k=2 DEPLETED was the
     artifact. Lane stays closed: still no consumer. One placeholder
     edge ('<edition title>', 26 members) is kept and reported each
     derive run — operator disposition. **Proposal filed 2026-11-30:**
     `proposals/overlap_duplicates_and_pair_presence.md` — the
     deduplicated-panel QA instruments (S1 duplicates detector, S2
     pair-presence, S3 newsletter completeness).
  2. **Reducibility** (`layer_reducibility`) — MEASURED 2026-10-28,
     one-shot QA recorded (not wired): editions reducible at layer 3
     (0.637) / layer 4 (0.485) — a majority of edition structure is
     explainable at order ≤4; industry/sub_sector/sector/org_membership
     ≈ 0.0 at layers 2–6 — genuinely higher-order. This VALIDATES the
     s=2 default of the landed `s_betweenness`/`s_closeness` lanes on
     the non-edition families (irreducible → s-walk is the right lens)
     and flags editions as the family where dyadic/lower-order
     explanations partially suffice. Re-run per-family on major store
     growth; no production lane justified (one query, no recurring
     consumer). **ADOPTED 2026-11-20 (#549):** the representative-layer
     mechanism now feeds the spectral consumer default
     (`hyper_spectral_cluster.py --orders reducible`, computed live per
     family; sizes→orders via size, else size−1).
  3. **Multi-order Laplacian** (`compute_multiorder_laplacian`,
     `are_commuting`) — WIRED 2026-11-02 (#472):
     `helpers/graph/hyper_spectral.py --lane spectral` (nnz/tolerance
     commutativity check — HGX are_commuting is broken on this scipy —
     plus opt-in --spectra algebraic connectivity). **Consumer LANDED
     2026-11-20 (#549):** `hyper_spectral_cluster.py` (top-m eigenvectors
     per order → e-means/k-means; ARI vs sector taxonomy as QA target;
     `--orders reducible` default per item 2 above; persists
     `spectral_community_order<N>`). ARI ≈ 0 at every representative
     order (max 0.0418 at order 101). **Null-signal CLOSED 2026-11-29:**
     that is a taxonomy-blind QA instrument, not taxonomy rediscovery —
     `make hyper-spectral-check` pins the live band (`--max-ari 0.15`)
     and `tests/test_hyper_spectral_cluster.py` proves the instrument can
     still recover aligned (sector ARI >0.5) and crossing (theme ARI
     >0.95, sector ARI <0.1) structure on a hermetic grid. The ask that
     stays open is an entity-clustering CONSUMER with its own gate, not
     a spectral→sector mapping (see item 6 below).
  4. **s-walk shortest paths** (`calc_HO_shortest_paths` et al.) —
     still gated: first UI/API path-explanation ask that traverses
     hyperedges. Directed B/F-hyperpath (Gallo) remains out of HGX;
     the directed lane stays plain-SQL BFS (`graph_design.md` D9).
     **RECLASSIFIED 2026-11-02 (hyper_trail_bipartite_bfs_lane):** the
     undirected unit-cost leg is OWNED, not upstream-blocked —
     repo-native bipartite BFS (`helpers/graph/hyper_trails.py`,
     proposed) replaces the HGX call; HGX keeps the rest of the shelf.
  5. **RW density** (`random_walk_density`, sig `(HG, s: ndarray,
     time) -> list`) — WIRED 2026-11-02 (#472):
     `hyper_spectral.py --lane rw` (component annotation FIRST — the
     fragmentation finding made visible — then RW density on the LC).
     The information-diffusion question (edition/news spread) remains
     open; the lane is the instrument. `RW_stationary_state` itself is
     already landed as `ho_pagerank` (S12/S14). **RE-MEASURED
     2026-12-24** (`hyper_spectral.py --lane rw`, all default families):
     edition LC 812/812 (100%, was 771) final max density 0.005837 (was
     0.006035), L2 0.035→0.045 rising; industry/sub_sector/org_membership
     still FRAGMENTED with LC sizes unchanged (63/983 6.4%, 51/992 5.1%,
     41/273 15.0%) and final densities 0.0199/0.0196/0.0426 within ~10%
     of the 2026-11-02 readings — the Nov-2 structural verdict stands
     verbatim; no diffusion consumer has appeared, lane stays gated.
  6. **Community lanes 2–4** (`core_periphery.model.core_periphery`,
     `hyperlink_comm.hyperlink_communities`, `hypergraph_mt.model`,
     `hy_sc.model`; hy_mmsbm landed in `hyper_communities.py`) — still
     gated, but the gate itself is undefined (verified 2026-11-05):
     `sweep_k` (hyper_communities.py:178) reports only log_likelihood/
     bic/effective_blocks/fit_s and its `allow_giant` parameter is DEAD
     inside (filtering happens upstream in `_cli`/`_exclude_degenerate`);
     no disagreement metric/threshold named anywhere. Only existing
     second-opinion harness: `helpers/bench/hyper_community_probe.py`
     (ARI proj-vs-hgx, synthetic planted hypergraphs only — no live-family
     variant; needs the sklearn install from lane 6's correction to run).
     With `allow_giant=True` the size-850 country edge collapses HyMMSBM
     to one block (894/919 nodes). Signal: `archive/database/market_cap_f1_hypergated.md` §3.2 S5 (deferred #480).
     **Gate DEFINED 2026-11-29 (entity-clustering / community lanes;
     no lane wired by this definition):** measurement protocol, not a
     production change. Before wiring any of HySC/HypergraphMT/
     core_periphery/hyperlink_communities as an entity-clustering
     consumer, all three must hold: (G1) seeded planted-hypergraph
     positive control via `helpers/bench/hyper_community_probe.py` —
     ARI vs planted truth ≥0.60 at the 12,023-incidence scale (banked:
     bipartite louvain 0.694 PASSES, Hy-MMSBM 0.177 FAILS and stays
     QA-only); (G2) live second-opinion ARI ≥0.15 between the candidate
     and the incumbent `bipartite_louvain_community`
     (`helpers/graph/bipartite_communities.py:33`, Wall 4 S3), over a
     common node set on `DEFAULT_SOURCES=sector,theme,industry,
     sub_sector` with `_exclude_degenerate(max_frac=0.25)` applied
     identically and no `allow_giant` arm (giant-collapse case above
     stays excluded until a giant arm is defined) — calibration: live
     spectral-vs-sector null ≤0.0418 and semantic-vs-hy-MMSBM floor
     0.053 (`doc/local/engineering/emeans_algorithm.md:185`), so
     ARI <0.05 = null/no-go, 0.05–0.15 = inconclusive (second seed or
     family, re-measure), ≥0.15 = second opinion; (G3) seed stability
     42→43 ARI ≥0.80 with block count within ±25% of the incumbent —
     a giant edge collapsing a fit to one block is a no-go for that
     family. Sector-taxonomy ARI is NOT part of the gate: crossing
     structure can be real while taxonomy-blind (hermetic theme ARI
     1.0 vs sector −0.0604 in `tests/test_hyper_spectral_cluster.py`).
     These close the S5 "gate metric undefined" blocker; the named
     consumer still has to appear before any lane is wired.
     **GATE RUN 2026-12-24 (HySC candidate, gate-faithful params;
     `helpers/bench/hyper_community_probe.py`, banked
     `bench_data/hyper_community_probe/live_20261224-150846.json`): G1
     planted HySC ARI 0.090 (6,018 kept incidences, 4,235 entities,
     164 hyperedges, k=8, seed 7, fit 26.4 s) — FAIL vs ≥0.60
     (incumbent bipartite louvain banked 0.694 PASSES at this scale;
     Hy-MMSBM 0.177 FAILS). G2 live (seed 42→43, DEFAULT_SOURCES,
     3,645 incidences / 1,263 entities / 284 hyperedges): HySC-vs-
     incumbent ARI 0.054 — FAIL vs ≥0.15, at the null/inconclusive
     boundary (calibration: <0.05 null, 0.05–0.15 inconclusive); the
     2026-12-06 non-gate-params run (k=4, seed 7) read 0.012. G3:
     seed-stability ARI 1.000 PASS, but block ratio 0.32 (8 candidate
     vs 25 incumbent blocks) — FAIL vs ±25%. Verdict: HySC stays
     unwired as an entity-clustering consumer; no lane default
     changes. Reopen only with a named consumer and a candidate
     passing G1.**

- **Convo gemma embedder upgrade** (deferred #442,
  `archive/tooling/convo_gemma_adoption.md`). S0 bank + hardened verdict
  on record: pv_gemma 24/57 vs pv_granite 14/57 (+71%) but bm25 alone
  22/57 beats both hybrids — the hybrid is bm25-bound, so the fusion
  parameters, not the embedder, are the bottleneck; the 27–51 h re-embed
  wall (gemma ≈ 288 tok/s vs granite ≈ 1,265 tok/s measured) waits
  behind fusion repair. **FUSION REPAIRED 2026-10-27** (#449):
  bm25-anchored fusion (`_anchored_fusion`, FTS top-5 kept as ranks 1–5,
  fused order fills) lands 25/57 granite / 27/57 gemma on the frozen
  bank vs the 22/57 floor — trigger 1 FIRED and closed with granite
  production vectors, no re-embed. The embedder decision (gemma's +2
  under the anchor) stays parked behind the 27–51 h wall.
  **Reopen triggers (embedder):** a semantic-paraphrase recall miss the
  anchored fusion demonstrably can't cover; faster gemma serving (batch
  endpoint/quantization) bringing the wall under ~1 day.

- **DuckDB 2.0 async Parquet writes for `make snapshot`** (parked
  2026-10-27, operator ruling). The 58-table mirror measures 2.6–3.7 s
  at live scale (P2.2 review) — async I/O attacks a non-pain-term, and
  the async-write API surface is new in 2.0. **Revisit trigger:** the
  mirror leg exceeding its perf budget, or the mirror growing >10×.

- **MAX engine = the viable future small-batch GEMM route** (recorded
  2026-10-26, Mojo-vs-Rust review; no execution yet). When embedding
  scale hits the trigger below, the small-batch rung of the kernel
  selector is the `max` PYTHON PACKAGE (pip; `max.graph`/`max.engine`,
  `Inner_matmul_default`) — NOT Mojo-the-language. Measured edge
  (doc/local/mojo/mojo_pilot.md §Scale, same box): n=8 query batches
  beat OpenBLAS on every shape ≥7.6M elements (2.5×/2.2×/1.7×/2.4× at
  7.6M/10M/12.8M/100M); numpy sgemm wins n=64 at EVERY shape incl.
  K=768 (4.50 vs 5.97 ms) — the rung is strictly n≈2–16. Banked traps:
  inputs must be 32B-aligned (vmovaps SEGV, root-caused 2026-09-02);
  `InferenceSession(num_threads=…)` hard-crashes for any value — leave
  default. Mojo itself stays retired (bench-side only, #437; the
  std.python bridge holds the GIL — no in-process kernel boundary
  exists, so Mojo cannot follow the PyO3/cosine_knn model). Selector
  ladder for the trigger day: n=1–16 big-matrix → max package; n≥64 →
  numpy sgemm; ≥~500k rows → numba prange (Phase C 1.94× numpy, recall
  1.000); custom zero-copy logic → Rust/PyO3; set-SQL → DuckDB.
  Trigger: embeddings ~10⁵+ (current 1,209, DuckDB brute ~3 ms) or any
  measured batch-GEMM wall in production.
  **Re-measured 2026-11-18 (`live_search_perf_slices`): trigger still cold —
  no searched corpus reaches 10⁵ (note_search_vec 19,356 is the largest;
  company_embeddings 1,209; script_search 840). `max.engine` imports and
  exposes `InferenceSession`/`Model`/`CompiledModel`, but the specific
  `Inner_matmul_default` entry point this rung depends on is ABSENT from the
  installed build, so the rung is not actionable even if it fired. numpy sgemm
  at the live shapes: 717×512 batch-8 ≈ 19 ms, 19,356×512 ≈ 27 ms, batch-64
  4.3 ms. Rung stays parked.** **CLOSED 2026-12-02 as unneeded** — the
  fused Rust per-row kernel (#572, FIRED note in the next entry) holds
  0.84–0.96 of BLAS at 250k–1M rows, so no GEMM rung is owed at any
  scale the selector ladder reaches; the missing `Inner_matmul_default`
  entry point stands.
- **Rust/PyO3 rung of the ladder — FIRED for BFS-shaped work (not GEMM)**
  (2026-11-09, `rust_bfs_kernels_stats_trails`, executed same day):
  `graph_kernels` (Rust/graph_kernels, abi3) ships two adopted entrants —
  `all_pairs_bfs_stats` (exact diameter/median/ties histograms; stats CLI
  76.6 s → 11.3 s, 1.75 GB sampled matrices → ~0.3 MB scratch) and
  `limited_bfs_sources` (batched trail histograms; full map 166.8 s →
  3.56 s, 6.35 → 0.17 ms/source). The Mojo per-source-subprocess lesson
  is the design rule: batch ALL sources into one in-process call. Kernel
  ladder for embeddings is unchanged — cosine-shaped Rust stays closed
  (0.47–0.49× vs numpy, refuted with rayon).
  **Re-measured 2026-11-18 (`live_search_perf_slices`): the 0.46–0.49× gap is
  FLAT from 250k to 1M rows, so it is a per-row efficiency gap, not dispatch
  overhead — and it is NOT a threading gap: rayon is already active and the
  old "817 ms single-thread @1M" figure does not reproduce (139 ms on the
  current build). Single-threaded, Rust is 1.42× slower than numpy sgemv and
  2.4× slower than numpy on 4 threads. The fix direction is the per-row
  kernel, not more rayon. `Rust/bench/cosine_gate.py` now also covers the
  shapes where Rust loses (see pending.md:745-761 for the ANN note).**
  **FIRED 2026-11-25: the per-row kernel landed** — `cosine_knn` now
  scores rows with a fused dot + row-norm AVX2+FMA sweep: production
  717×512 0.826 → 0.442 ms (1.87× vs the scalar loop, 5.1–5.3× numpy),
  scale shapes 4.9× faster, ratios 0.84–0.96 of BLAS (parity — the
  ceiling the 2026-11-18 analysis projected); `MIN_SCALE_VS_NUMPY`
  re-pinned 0.14 → 0.70. "Cosine-shaped Rust stays closed" is hereby
  re-opened and closed as WON — completed.md #572 (S1).**

- **Mojo CSR-BFS kernel for the shortest_path_bfs leg — CLOSED
  UNNEEDED 2026-11-22 (completed.md #559, `mojo_csr_bfs_kernel`
  pre-flight)**: the proposal's motivating number (98.8% of the 12.0 s
  leg budget, 2026-11-21 survey) was dissolved by the SAME DAY's bench
  reshape — the first post-reshape run measures **2.28 s total (19%
  utilization)** with cases 0.6 ms (default), 150.3 ms (lane
  exhaustion), 85.8 ms (SQL fallback), all passing. The kernel's only
  residual value is ~2.3× on the rare unreachable-pair query (spike:
  61-65 ms vs 147-149 ms, subprocess included) — not enough to clear
  the wiring cost (new kernel + dispatch + parity + fallback contract +
  promotion arc) under the no-new-moves-without-a-measured-wall
  doctrine; the l1 Brandes Tier-1 item was already declined as
  Rust-owned. Reopen trigger: the lane-exhaustion case regressing
  toward its 250 ms budget under real load, or a consumer needing
  faster unreachable-pair answers. The l1_kernels-style budget
  recalibration of the 12.0 s entry is the operator's call (perf legs
  park; recommend recalibrating on the next natural perf arc).

- **Wrap `onager_ctr_personalized_pagerank`** (deferred N5 item 6). Onager bug:
  personalisation column ignored, restart node hardcoded to `node_id 1`, and it
  requires a weight column of type `BIGINT`; variants A/B produce identical
  output. Documented at `helpers/graph/onager.py:836` and graph_design.md §5.5.
  Do not wrap until a future Onager build honours the personalisation vector.
  (2026-10-24 reinstatement — `archive/graph/onager_vendored_source_build.md`,
  completed.md #434 — changed NOTHING here: v0.5.0 is the 2.0.0 API port, the
  personalised-pagerank algorithm is untouched by both the vendored build and
  the community dist artifact.)
  Even a fixed build does not unblock the lane — but ONLY because of
  the Onager bug: the older "graph-structure degeneracy (PPR ≈ 1-hop
  ego rank)" claim was CORRECTED 2026-10-31 per #409
  (`ppr_reprobe_economic.md`) — PPR is seed-dependent, not universally
  degenerate (Infosys hop≥2 0.038 ego-local, HDFC Bank hop≥2 0.508
  propagates); do not cite degeneracy as an independent blocker (see
  `archive/graph/graph_lane_unlocks.md` §5).
  Re-probed 2026-09-22 (same build): both bugs live — pers→node2×100 vs
  pers→node4×100 byte-identical (neither equals plain pagerank, so restart is
  hardcoded to node 1), and any projection without `node_id 1` errors
  "Personalization node 1 not found". **Re-probed 2026-10-13 on the
  rebuilt extension (build `ab472a7`, installed 2026-10-05): still live**
  — pers on node2 vs node4 byte-identical (peak 0.3022 at node 1), and the
  projection without node 1 raises `Invalid Input Error: Personalized
  PageRank failed: Invalid argument: Personalization node 1 not found in
  graph`. Contract note: named args required,
  weight col must be `BIGINT`, pers col `DOUBLE` strictly positive (zeros
  rejected). Wrap path + projection ladder tracked in
  `archive/graph/pagerank_graph_enhancements.md` (S5 watch; proposal
  executed 2026-09-22 as completed.md #270 — S5 stayed parked).
  **CLOSED 2026-12-02 as unneeded** — personalised PPR is served by the
  scipy exact-solve lane (#484) and the Rust kernel-first lane (#523);
  the Onager bug (v0.5.0 community build) stays live but blocks no
  capability. The wrap stays deliberately NOT implemented
  (`helpers/graph/onager.py`).

- **Security Phase 4 (deploy-time; app confirmed NOT deployed 2026-08-17)**
  (private security review under doc/local, untracked;
  Phases 1/1b/2/3/5 DONE — completed.md #116/#117; SEC-9 closed: key
  revoked, GitHub never had the blobs — standing caution: never
  `git push --mirror` / push `main.stgit`; keep running `make secret-scan`
  after big pushes). Activates only if the Flask app is ever deployed
  publicly: dev-default `FLASK_HOST=127.0.0.1`; auth/shared-secret in
  front of `POST /api/graph/refresh`; `uv lock`. Re-verified 2026-09-18 by
  the security-coverage arc (completed.md #247b): SEC-5 re-checked three
  separate times and still deploy-gated, and the arc added two more
  unauthenticated findings that strengthen this gate — AVAIL-1 (53 s
  quadratic GET, remediated #249), AVAIL-2 (cubic metric regex, remediated
  #250) and CONC-1 (shared connection returning wrong rows, remediated
  #251). All three fix proposals are executed and archived under
  `archive/security/`. The coverage claim itself is
  now machine-checked: `helpers/validators/coverage_ledger.py check`.
  Follow-up EXECUTED 2026-09-20 (completed.md #256,
  `archive/testing/test_gap_closure.md`): the availability class now has
  hot-route budgets + the first perf legs to drive the Flask request path,
  the worker/`BrokenProcessPool` fallback is tested, and the last
  quadratic regex has a fuzz guard. `make qa` 10/10.

- **B2 relation sidecars — IMPLEMENTED 2026-10-03** (tech-avenues leftover,
  `archive/tooling/tech_avenues.md` §3): per-relation YAML sidecars in
  `findata/Misc/_relations/<source>-<edge_type>-<target>.yaml` with
  edge_type, counterparties, as_of, confidence, provenance. Sidecar promotion
  is wired into `extract_relations` (B2 lane, `promote:sidecar` source_ref) —
  idempotent re-ingestion of human-accepted edges. Closed the B2 triage queue
  in one pass (8 prose rows: 1 discard to the noise gate, 7 accepts -> 7
  edges in `graph_edges`/`graph.duckdb`), including a fix for
  `triage_pending_relations.py::_parse_accept` (reverse-capture rows with an
  explicit accept target produced a self-loop; now writes the mention as
  source with the accepted target).

- **OpenViking context-server pilot DEFERRED** (2026-08-20; gap targeted real semantic embeddings — closed in-house #141, bge-small-en). Revive only for the context-server differentiators (L0/L1 hierarchy,
  automatic memory extraction, retrieval traces); the labeled eval set
  transfers verbatim. Known-if-revived: default embedder is Chinese-tuned
  with a one-model registry (swap needs `model_path` + explicit `dimension` +
  full rebuild — upstream issue #1523); `vlm` key is `api_base`.

- **P2.2 incremental DuckDB materialization — RE-EVALUATED 2026-10-15,
  S1/S2 + rebuild-on-apply shipped; trigger criterion retired**
  (`archive/graph/graph_pending.md`; `graph_rebuild_fast_path` S1/S2,
  `helpers/graph/query.py`, `tests/test_graph_rebuild_fast_path.py` 12/12).
  Remaining (ii)/(iii) are measurement-gated optimization only.
  — row trigger FIRED 2026-09-05 (17,323 graph_edges > 10k) but the deferred
  reason (rebuild cost) is not binding: full rebuild measures 3.0 s against
  vault_scaling's 5 s DuckDB budget. Scale strategy is owned by
  `archive/graph/vault_scaling.md` (#204); re-evaluate when its T1 fires
  (~1M doubled rows; currently 34K) or measured rebuild > 5 s.
  **Re-decided 2026-10-01 on measurement, not on the 5 s line** (that line is
  the T2 ladder LABEL, and the ladder's own §2 answers the over-budget band
  with a recorded waiver + ART bridge, not with this item). Scratch-isolated
  rebuild cost, R = `e_all_und` doubled rows: **T(R) ≈ 2.28 s + 3.0 µs·R**
  (measured R=0 → 2.28 s, R=115,030 live → 2.62 s, R=460,120 → 3.72 s), so at
  live scale the rebuild is **~87% fixed statement overhead** (0.29 s ext
  INSTALL/LOAD, 0.21 s for 56 `DROP TABLE IF EXISTS`, ~1.70 s planning +
  executing ~50 CTAS) and only ~13% per-row. P2.2's row-level diff therefore
  targets the small term while adding partial-application risk against the
  single file-level `_build_meta.generation` stamp read by 23 `connect()`
  callers, `csr.py:298` and snapshot verification. **HOLD in favour of:**
  (ii) fold the 12 `EDGE_REGISTRY` CTAS + `e_all_und`/`e_dir` into one
  `edge_type`-discriminated scan of `fin.graph_edges` and drop the
  duplicated `v_centrality_*` DROPs (aims at the 1.70 s);
  (iii) table-level dirty tracking via per-input hashes in `_build_meta`,
  rebuilding only dirty tables — scales with the *dominant* term and keeps
  per-table drop-and-rebuild correctness; (C) call `rebuild()` from
  `derive-relations --apply` / `parse_newsletter --apply` and make the
  stale-cache path fail fast, because **no ingest lane calls `rebuild()`
  today** so the cost is paid inline by the first graph query after any
  generation bump (and `read_only=True` callers cannot take the RO fast path
  when stale — they serialise on `<cache>.build.lock`). Also note the record
  itself is stale: `PROPERTY GRAPH` was retired (#92) and the build is ~118
  statements, not "34 tables". Re-anchor + in-repo probe filed as
  `archive/graph/graph_rebuild_scaling_probe.md` (DEFERRED); the ladder's materialize
  column is re-anchored in `archive/graph/vault_scaling.md`.

  - **graph_db optimization — ALL ISSUES EXECUTED 2026-09-10**
    (`archive/graph/graph_db_optimization.md`, completed.md #222):
    closeness_centrality result cache (repeat calls 1.62s→0.001s),
    graph_metrics connectivity short-circuit (disconnected 1.2s→0.21s),
    with_onager_connection batch context (14→7 materialisations per
    --all run), Issue 4 `_splice_sources` (source_note_index now warms
    _TITLE_MEMO — ~1,400 per-run source re-reads eliminated; derive_insights
    CLI 3.33s→2.75s measured).

- **Quote-extractor hardening — CLOSED 2026-11-23, EXECUTED same day**
  (#562, `archive/database/quote_extractor_hardening.md`): parity
  closers + masthead/frontmatter guards landed; estate repair ran as
  one stable-replace apply (17 new / 9,089 kept / 62 stale — the
  delete-first dance proved unnecessary); census converged
  (9,106 = 9,106, affected stems 0; null_speaker 2,481 → 2,444, the
  residue legitimately anonymous); S4 hand-block folds landed
  shape-preserving. Census driver banked at
  `bench_data/quote_extractor_census/`.

- **Metric reconciliation driver (newsletter ↔ NSE-XBRL) — CLOSED
  2026-11-23, EXECUTED same day (#564)**: driver + sidecar landed
  (`helpers/maintenance/reconcile_newsletter_metrics.py`,
  `metric_reconciliation` table); live baseline written (4,170 rows,
  all unmatched — zero absolute-magnitude candidates exist yet, the
  unit/period gates refuse growth figures rather than mis-anchor).
  First anchored pairs expected from the next edition parsed after an
  exchange refresh (§10.3 cycle ordering).

## Executed — records only (kept for audit; details in completed.md / archive)

- **Technology avenues** — EXECUTED & ARCHIVED 2026-08-17→18
  (`archive/tooling/tech_avenues.txt`): A1 sqlite-vec KNN #124, B1 JSON-Schema
  contract #125, C1 context packs #127, C2 link-prediction + A3 parquet
  analytics #129, A4 PRAGMA-optimize #128. Parked: D MCP server (§5 seam
  sketch; re-open on operator request). Blocked: C4 Kùzu (upstream archived).
  Dropped: Obsidian-UI. Anti-recs standing: LanceDB/third vector store,
  Turso, pgvector, YAML anchors.
- **C3 temporal analytics** — DONE 2026-08-25 (#150;
  `archive/tooling/temporal_analytics.md`): `make analytics REPORT=temporal`.
- **OKF read-side live propagation** — DONE 2026-08-25. N1: 318 notes carry
  `[^chatter-*]` footnotes (commit 4da573b). N3: first `okf_verify.py`
  `verified[]` stamps operator-recorded. No further work.
- **Parallel cold embed** — DONE 2026-08-29 (#173;
  `archive/tooling/parallel_cold_embed.md`): cold note_search 16m13s → 6m01s
  (2.70×); company ~11–15 min → 4m46s. Its §7 deferred-at-scale record holds
  the remaining deferred levers with revisit triggers (all unmet as of
  2026-09-05). Incremental-snapshot item closed by #174.

- **Ontology governance #244 deferred** (2026-09-17; (c) resolved
  2026-09-19) — (a) Mapping record glossary note (EvoOntology Mapping:
  term→table/column/filter/grain) — SHIPPED 2026-11-08 de-facto
  (completed.md #493: 7 repo-native mapping entries in
  `doc/reference/ontology_glossary.md`, semantics-only with dated
  `db_schema.md` pointers — the EvoOntology term→grain discipline
  satisfied without the metrics Q&A lane; trigger closed — and the metrics
  Q&A lane has since landed its first half: completed.md #506 (grain rule +
  `metric_value` gate shape + the NL->SQL question bank at
  `helpers/misc/answerability_questions.json`, grown to 46 entries over 10
  business intents on 2026-11-11 — NL text, shape, params and a pin each); what
  remains open from it is the NL front door runtime (a question router over the
  bank) and the certified SQL attribute layer behind it, not the
  `term→table/column/filter/grain` mapping); **NL front door SHIPPED
  2026-11-29**: `helpers/misc/answerability_router.py` (make
  `answerability-router ARGS="<question>"`) routes NL text to the bank by
  exact/fuzzy token match with an explicit ambiguity guard, then answers
  through the ontology eval gate (or the probe's read-only SQL runner) and
  reports id/intent/pin/status — 12 targeted tests green; it certifies
  only bank entries and never invents SQL; the certified SQL attribute
  layer behind it SHIPPED 2026-11-29 too (completed.md #582: 10 read-only
  DuckDB macros in `helpers/core/sql_attributes.py`, new `attribute` bank
  shape, semantic term catalog `helpers/core/nl_term_catalog.py`), so what
  remains open is only arbitrary-NL SQL generation, deliberately out of
  scope); the ownership side of the bank
  is now backed too — completed.md #507 (2026-11-12, RPT attribution: the
  filer-subject defect that rooted Reliance at Reliance Lithium Werks B.V is
  fixed, `uparent-reliance-industries` landed in frozen v8 as self-root,
  and the group family carries the curated `family:<name>` lane);
  (b) LLM-judge protocol 2 for the change gate (`"llm_judge"`
  slot reserved in the report schema, aggregation from EvoOntology
  evaluation.py:63) — trigger: an LLM-API posture (terrain C4 revival
  condition); (c) DONE 2026-09-19: `helpers/core/vocab.py` exports
  MATCH_TYPE_VALUES / IDENTIFIER_TYPE_VALUES / SOURCE_TIER_VALUES /
  CONCEPT_STATUS_VALUES; the three DDL CHECK sites (seed_concepts,
  backfill_identifiers, backfill_row_provenance) build their clauses
  from it, and all four rosters are now gated in
  `roster_registry_sources()` against the master doc (documented-only
  exemption closed).
- **Perf graph-leg budgets post-ingest** — RESOLVED 2026-09-19, root
  cause found and fixed (not corpus growth): a stray empty
  `memory/graph.db` (4KB, zero tables) poisoned `_is_warm`'s
  colocated-sibling guess, so every graph CLI connect unlinked and fully
  rebuilt the ~35MB cache (~2s) before computing — eigenvector's native
  compute is ~0.04s, its entire overage was the rebuild. Fix in
  `helpers/graph/query.py` (`_is_warm`/`_probe_note_embed_state` take
  the real `db_path` from `connect()`; legacy sibling guess kept only
  for direct calls) + `test_graph_disk.py` regression test. Operator
  waivers (2.0s → 6.0s) removed, original budgets restored: 22/22 at
  eigenvector 0.37s, link_prediction 1.34s, closeness 2.97s,
  betweenness 2.23s. The same arc also excluded `listed_on_index`
  from the Onager structural projections (completed.md #254) and
  filed the persistent-cache follow-up — EXECUTED 2026-09-21 as
  completed.md #259
  (`archive/graph/graph_centrality_persistent_cache.md`): ten
  `v_centrality_*` tables stamped at rebuild (schema 17), warm CLI
  reads 0.35–0.45s, centrality perf legs now run `--compute` so
  budgets keep measuring compute. SUPERSEDED-in-part 2026-09-23 by
  completed.md #271 (centrality_rebuild_contract): the rebuild is
  data-only and DROPS the tables (BFS family = minutes at 56k edges);
  stamping is the explicit stamp-centrality lane. The advisory-side twin
  (live-invariants wall 95–226s) resolved 2026-09-20 —
  completed.md #255 (`archive/tooling/advisory_gate_perf_reports.md`);
  original state below:
  eigenvector 0.37s, link_prediction 1.34s, closeness 2.97s,
  betweenness 2.23s. FOLLOW-UP FILED 2026-09-23:
  `archive/graph/graph_perf_l1_bfs_scale.md` — first perf run at VIGIL
  scale blew the three cold `--compute` legs 12-31x (closeness 156.8s,
  link_prediction 57.0s, betweenness 48.9s); budgets deliberately left
  RED as the tracker; slices L1a source-restricted closeness/harmonic,
  L1b 2-core betweenness, L1c link-pred candidate pruning, snapshot
  manifest ephemerality, gate re-tightening. CLOSED 2026-09-23
  (completed.md #277 — all legs green: centrality 2.66/5.0,
  betweenness 3.67/8.0, link-prediction 2.08/4.0; perf gate 23/23).
  KERNEL FOLLOW-UP EXECUTED 2026-11-18 (completed.md #538/#539):
  the two L1 fold lanes' BFS-shaped work moved into `graph_kernels` —
  `brandes_fold_sources` (betweenness 51.8 s → 3.9 s at jobs=1, 13.3x,
  parity 4.6e-13) and `core_bfs_sources_batch` (closeness 7.44 s → 3.07 s,
  2.42x, scores bit-identical), both opt-in `L1B_RUST` / `L1C_RUST` with
  the Python fold decomposition and score assembly unchanged.
- **test_fuzz_shortest_path leaks a 176MB sp.db tempdir per run** —
  DONE 2026-09-17 (#245; `archive/testing/tmpdir_sanitization.md`): the
  tmpdir-hygiene arc — fixture onto pytest basetemp with a vacuumed copy,
  bench/pdf/TUI-log scratch lifecycles, gate-front `make tmp-sweep`
  (owner + 24 h + prefix guards, dry-run default).
- **ty-tests warnings** — DONE 2026-09-19: all 16 warnings cleared to
  zero (RichLog-typed `#preview` queries + honest drive() return
  annotations in test_search_tui, fetchone() None guards in
  test_snapshot/test_search_tui, importlib spec asserts in
  test_mca_cin_resolve/test_seed_nic2008, db_filter_rows row typing).
  `make types-tests` now reports zero diagnostics.
- **`listed_on_index` membership edge** (deferred N5 item 7) — DONE
  2026-09-19 (#253, `archive/graph/index_membership_fill.md`): the
  09-09 re-deferral's revisit trigger — "a real index-constituent data
  source appears" — fired (NSE constituent CSVs; the `index_membership`
  frontmatter key stays dropped, the data comes from the sidecar
  instead). `make refresh-indices` lands 57 indices / 6,661 constituent
  rows; `derive_indices` projects fileless `index` entities + 6,615
  dyadic `listed_on_index` edges, cache v16. The induced structural
  noise (36% of all edges, 57 star hubs) is kept out of metrics by #254
(`EDGE_TYPES_EXCLUDED_FROM_CENTRALITY` + `_CHAIN_FORBIDDEN`).   Closes
   listed_on_index.
- **Dirty-gate the remaining static_checks legs** — EXECUTED
  2026-09-21 (archived to `archive/tooling/gate_latency_followups.md`,
  completed.md #262). Syntax + chokepoint + data_format
  gated via `_DIRTY_PY_SCOPE` (3.35 s → ms on small-dirty trees);
  end-to-end `--dirty` 0.72 s vs `--full` 4.97 s best-of-3, identical
  verdicts. Proposal lifecycle stays full (0.01 s); SQLite/ledger/JS
  legs untouched (no file-set semantics or no prize).
- **Kill the enumeration floor: cached corpus file list** —
  REDIRECTED 2026-09-21, no persistent cache built (recorded in
  completed.md #262, `archive/tooling/gate_latency_followups.md`). Scope-driven
  iteration (legs iterate live scope members, zero rglob when scoped)
  captures the prize (~0.22 s) with zero staleness surface; a
  cross-run cache would save ~10 ms more for an invalidation-correctness
  burden — declined unless a future profile says otherwise. Known
  divergence class: gitignored files (rglob sees them, porcelain
  doesn't); `--full` remains the arbiter.
- **Trim gate-process import costs** — DONE 2026-09-21 (recorded in
  completed.md #262, `archive/tooling/gate_latency_followups.md`). Slice 1
  (empty-scope early return, ≈77 ms/run) landed earlier; slice 2
  resolved by deletion, not lazy-loading: the `helpers.core.corpus`
  import was dead (imported, never referenced) — removed, pinned by a
  fresh-interpreter test. Honest correction: wall effect ≈ nil
  (0.076 → ~0.070 s; interpreter startup dominates) — kept as
  hygiene, not a latency win.
- **fastjsonschema split-track — EXECUTED 2026-09-21 (archived to
  `archive/tooling/fastjsonschema_split_track.md`, completed.md
  #261).** Soundness: 1456/1456 corpus verdict agreement (0 FP/FN),
  28/28 mutations both-flagged. Gate defaults to the fast engine
  (`--strict` opts into jsonschema); schema leg 0.93 → 0.40 s
  best-of-3, `--full` end-to-end 7.17 → 6.15 s; maint-full keeps
  blocking `static-checks --full` + new advisory `--report` twin.
  350 tests green, deptry clean, pin + `uv lock` landed.

- **resolver/extractor hardening — DEFERRED 2026-10-10 → EXECUTED 2026-10-15**
  (`archive/tooling/resolver_extractor_hardening.md` §D, completed.md
  #378): the four in-run stop-gaps (cross-check dims-match + min_sim
  0.80, extractor tuple crash, alias precedence) landed first;
  **S1–S4 executed 2026-10-15** (canonical-fold resolution, tie-break
  defers, section-head noise gate, stub chatter removal — 4 hand-aliases
  retired from `relation_aliases.json`) and **S5–S8 executed same day**
  (`archive/pipeline/resolver_extractor_hardening.md`, completed.md
  #396: sector precedence, worklist routing, cross-check handle
  release, listed-contradiction hints). **AUDIT REVISIT (2026-10-15):**
  S6 + S8 detection rewritten same day (word-boundary name resolution,
  analyst-marker attribution, company-note headings never route,
  ticker-less entities surface as manual-check rows; 8 tests).
  Backfill-script bugs (UPDATE keying, exit code, ruff) fixed same day
  — see #395. S7's commit() remains a hypothesis, not the identified
  root cause. Original trigger: the next alias-file addition for a name
  class §S1 covers, or any wrong-company edge traced to a tie-break.
  Checked 2026-10-15: alias file SHRANK by 4 net entries (the S1
  classes now covered structurally).
- **resolver extractor S9 — analyst-marker calibration — DEFERRED
  2026-10-15** (`archive/pipeline/resolver_extractor_hardening.md`
  S9): S6's `_ANALYST_MARKER_RE` is a first cut (8 phrases); uncovered
  attribution styles ("in a note dated…", "street expects", speaker
  title lines, channel checks) fail safe — the section stays on the
  company worklist. **REVISIT TRIGGER: the next real parse run where an
  analyst-voiced section (JM-Financial shape) fails to route, or a
  manual spot-check of N editions.** Calibration acceptance: marker
  additions test-pinned, zero management sections flagged in the repro
  set. **EXECUTED 2026-12-24**: `helpers/core/parse_newsletter.py`
  `_ANALYST_MARKER_RE` extended with `research analyst|associate|lead|head`,
  `equity research`, `head of research`, `brokerage`, `sell-side`,
  `buy-side`, `investment bank`, `broker note`, `note dated`,
  `street (is) expect(s|ing|ations?)`, `channel checks`; test-pinned in
  `tests/test_parse_newsletter_entities.py` (`test_s9_uncovered_attribution_styles_route`,
  `test_s9_management_voice_never_routes`); corpus spot-check over all
  112 `findata/The_Chatter/*.md` editions: 0 candidate attribution lines
  missed, management voice not routed. Item closed.
- **convo-fresh `--check` wall — opencode-lane drift queries — EXECUTED
  2026-11-02 (#470, `archive/database/opencode_drift_check_fastpath.md`)**:
  resolved without touching the harness stores — watermark guards on the
  existing `:v2`/`:evt` keys (frozen-snapshot skip + scalar-MAX lane
  guards); warm `--check` 31s -> 5.5s. Profile attribution corrected: the
  wall was the event-table GROUP BY on the snapshot mounts, not the v2
  session query. Entry closed.
- **bili proxy storage default flipped to pure SQLite (0.1.214) — FIXED
  2026-11-15** (upgrade notice: sessions now persist to `index.db` ONLY,
  the legacy JSON envelope is no longer written, and `index.db` is the sole
  durable copy): the repo's convo-fresh lane read `index.db` all along, so
  nothing broke — but three things were stale. (1) The lane's own rationale
  still said `index.db` was a derived shadow artefact, so a `lost` index read
  as recoverable; it is now the PRIMARY store and its loss is real data loss
  (`helpers/maintenance/harvest_conversations.py` — `_bili_root()` docstring,
  new public `bili_index_path()`, `lost` note names the recovery copy,
  corrupt store is REPORTED not raised). (2) NOTHING backed up `index.db`
  (~804 MB live, namespaces dsh 102 / opencode 51 / proxy 19, 154,037
  messages) and `db_maint`'s sidecar estate is repo-anchored, so the raw
  proxy messages had no recovery path — `DBMaintainer._backup_bili_index()`
  now writes `db-backup/bili_index_backup.db.zst` from a READ-ONLY source
  (never `_sqlite_zstd_backup`, which opens its source read-write).
  (3) `db-backup/` never covered the raw harness stores either
  (`~/.local/share/opencode/opencode.db`, `~/.dsh/sessions`,
  `~/.prime/agent/sessions`, `~/.zcode/cli/rollout`) — only the repo-side
  harvested corpus tar (`convo_corpus_backup.tar.zst`) is backed up; that
  corpus keeps compression summaries, not the raw proxy messages. UPDATE
  2026-11-20: (a) unified FULL mode confirmed ACTIVE — v0.1.216, both live
  lanes log "unified FULL mode ENABLED" (opencode :18787, dsh :18788) and
  the `bili` CLI (`ls`/`rm`/`archive`/`restore`/`gc`) operates again;
  only `storage.jsonWriter=on` remains unset, so `index.db` is still the
  single live copy (dual-write off) — mitigated by the refreshed
  `db-backup/bili_index_backup.db.zst` + the hardened leg below. (b)
  CORRUPTION INCIDENT same day: `integrity_check` on `index.db` (989.9 MB)
  found Tree 3 page 240081 bad ptr-map entry (key=241595 expected=(3,240081)
  got=(5,125224)) + 65 never-used pages; `bili` CLI refused ("database disk
  image is malformed", owner policy: no degradation) and `VACUUM INTO`
  failed. RECOVERED via `sqlite3 .recover` salvage swap — 190,078 messages
  / 194 sessions preserved, `integrity_check`=ok, node:sqlite opens it;
  forensic copies at `/mnt/data/tmp/index_db_corrupt_forensic/`; backup
  refreshed (17:32Z). Root cause NOT established: sharing one `index.db`
  across live proxy instances is billion-context's SUPPORTED topology
  (managed by the tool itself, #5082/#3923) — this is not an
  operator-managed lane split, and no operator-side change is implied.
  (c) db_maint `_backup_bili_index` HARDENED:
  VACUUM INTO → online-backup API → CLI `.recover` salvage ladder with a
  `PRAGMA quick_check` verdict on the artifact (non-ok ships but logs
  FORENSIC-ONLY), so a malformed source can never again silently skip the
  leg. Docs: bili_convo_lane.md §15,
  timeshift_snapshot_lane.md §2.6, procedures/maintenance.md restore row.
- **bili tier_watch `log_age` negative — verdict-clock tz mismatch — FIXED
  2026-10-30** (helpers/analytics/bili_tier_watch.py:616-627): `age`
  stamped `tzinfo=UTC` onto the plugin verdict-clock ts, but `vts` is
  LOCAL wall time on this IST box — observed `vts=2026-10-30T12:19:19`
  against row stamp `06:50:12Z` yields `log_age=-19747s` (≈ −UTC+5:30)
  in every row. FIX LANDED same day: naive parse → `.astimezone()` (treat
  as local). RE_TS (:118) truncates every line stamp to seconds with no
  offset, so an offset-preferring branch would be dead code — if the
  plugin ever emits RFC3339 stamps, widen RE_TS first (comment at the fix
  site). Live smoke: `log_age=6s`. Tests:
  `test_log_age_treats_naive_verdict_ts_as_local`,
  `test_log_age_reads_z_stamped_lines_as_local_too` (tz-portable). (Note:
  `STRANDED` in the same rows is documented watcher vocabulary — "T1 is
  under its bar", bili_tier_watch.py:40 — not a defect.)
- **bili tier_watch `folds`/`blocks` counters diverge from proxy —
  semantics unpinned — DEFERRED 2026-10-30** (observed 2026-10-30
  06:50:12Z row, session c4f9c507): after the proxy created blocks
  b8/b9/b10 in one compress call (its report: folds 5→8, saved
  144.8k→~223k), the row read `folds=6 saved=222.9k blocks=7`. `saved`
  total is right; `folds` counts fold ACTS via `[acp-compress-obs]`
  dedup key `(ts, sid)` (bili_tier_watch.py:368-384) — one obs line
  per compress call, so a 3-block call counts +1; `blocks` reads
  `len(state.active)` from the plugin verdict state
  (bili_tier_watch.py:679) which reported 7 while the session held 10
  active blocks — mechanism unpinned (stale snapshot vs `active` set
  definition vs tier filtering). Decide intended semantics (fold acts
  vs folded ranges; active blocks vs created) and align watcher with
  the plugin dashboard. REFINED same day: a 12:23:50 bili_sessions
  row showed `folds=7 blocks=11` against the proxy's 8/11 —
  bili_sessions `blocks` AGREES with the proxy; its folds lag (−1)
  is an obs-line deficit, and tier_watch's `blocks=7` (from
  `state.active`) stays the outlier. RESOLVED same day (post-T2-distill
  row showed `blocks=1`): the three surfaces use three definitions
  under one label — tier_watch `blocks=len(state.active)` counts
  active=1 rows in `~/.local/share/billion-context/sessions/index.db`
  (bili_tier_nudge.py:161-162,199; bili_tier_watch.py:679), the
  bili_sessions column is the dashboard TOTAL (creation count), the
  proxy reports per-call creations. Live DB check: our session holds 11
  rows, b1–b10 `active=0`, b11 (tier-2) `active=1` → `blocks=1` is
  CORRECT. The earlier `blocks=7` was a mid-arc newest-verdict snapshot
  (bili_tier_watch.py:301-310). Residue: rename/unify the label
  (`blocks` vs `active`), and note the T2 sweep consumed the WHOLE
  tier-1 set (b1/b2/b7 included beyond the listed b3–b10) — listed
  range ≠ consumed range. LABEL SPLIT LANDED same day: tier_watch
  `Sample.blocks` = `len(state.blocks)` (creation-count TOTAL, matches
  bili_sessions/proxy) and a new `Sample.act` = `len(state.active)` (the
  active-flag subset the tier sums are measured over); render shows
  `blocks=14 act=4`, json carries both. Tests:
  `test_blocks_counts_all_rows_and_act_the_active_subset`.
- **bili_sessions `shrink` cell truncates mid-float — `46.42…` — FIXED
  2026-10-30** (helpers/analytics/bili_sessions.py:570-580, :956, :1119):
  the `shrink` column averaged raw per-fold shrink floats and the
  shrinkable-column padder (`…` truncator, natural_cap 6) cut the
  unrounded value mid-digit — rendered `46.42…`. FIX LANDED same day:
  `round(mean, 1)` at the row build (`run_for_sid` merged row), so every
  renderer/table/json sees a clean value; the padder never sees raw
  floats. Test: `test_shrink_pct_is_rounded_at_the_row`.
- **LanceDB ANN-only sidecar for convo_search — SHELVED 2026-10-31,
  trigger-gated** (embedded_db_assessment.md, doc/local/evaluations/):
  all three single-store candidates (LanceDB/UQA/LatticeDB) REJECTED as
  FTS5-parity replacements — failures confirmed STRUCTURAL by the
  same-day audit (AND/OR constructions change nothing; LatticeDB's
  analyzer is hard-coded; UQA's text_match ignores boolean syntax).
  LanceDB survives as an ANN-only sidecar candidate (IVF_PQ +
  refine_factor 5 ~= exact ceiling, 12 ms p50 vs brute force, 61 s
  build) but the trigger does not exist: the production DuckDB
  brute-force cosine leg measures ~190 ms steady-state at 179,264 rows.
  REOPEN on any ONE: cosine leg > ~1 s steady-state p50 (~5× corpus
  growth); a sub-50 ms interactive consumer fusing convo vector
  results; or LanceDB 1.0 + a lexical leg passing the assessment's
  parity protocol (would dissolve the FTS5 carve-out class).
  **CLOSED 2026-12-02** — the FTS5 carve-out class no longer exists: all
  sidecars are DuckDB native FTS (#524, #530) and the decorative HNSW
  indexes were removed (#556). The ANN question is now "a bounded top-k
  vector consumer appears → plain-l2 HNSW + `array_distance`" (the #556
  reopen trigger), not LanceDB.
- **FI-1 provenance JSON → VARIANT — CLOSED NO-GO 2026-11-22
  (completed.md #558, `variant_provenance_fi1` census)**: the
  twice-deferred item's premise had no live substrate — the estate-wide
  census (55 provenance-bearing columns across all ten DuckDB stores,
  driver + table in `bench_data/fi1_provenance_census/`) found ZERO
  JSON-shaped ones. Every provenance column is a plain VARCHAR scalar:
  convo_search.provenance carries snap-marker strings, and
  agent_id/source_ref/source_tier are relational scalars under the FK
  to provenance_agents; no json_extract read path touches any of them
  (the only nearby hit selects source_ref as a column beside a
  properties extraction). The "read-heavy long-tail key access" trigger
  therefore has no substrate; the #554 VARIANT adoption stays scoped to
  the properties columns. Reopen only if a provenance column is ever
  introduced as JSON-TEXT.
- **Referenced-row write immutability (DuckDB 2.x FK limitation) —
  CLOSED 2026-11-23, EXECUTED (#563)**: the deferred design was unparked
  alongside the quotes arc — transaction semantics fixed first (explicit
  BEGIN/COMMIT/ROLLBACK in `_DuckDBConn`, six pinning tests), 17
  constraining FKs dropped by shadow-table rebuild (24 → 7; kept = five
  provenance `agent_id` + concepts' two), `check_orphan_spine_refs`
  ERROR check added to the integrity gate. Reopen only if a DuckDB pin
  fixes the non-key-UPDATE false positive (the FKs can then return; the
  #560 guards are best-effort and no-op either way).
- **Multilingual concall/transcript ingest — PARKED 2026-10-31, no
  source pinned** (operator): the strategic multilingual play (gemma
  11/12 vs granite 4/12 has had no consumer since #363) needs a
  transcript source first; `doc/design/data_sources.md` has no lane for
  it. Sourcing is the blocker, not machinery. Reopen when a source is
  pinned.
- **MCP server for the estate — PARKED 2026-10-31 (operator)**: zero MCP
  surface repo-wide (38 Flask routes + 8 search CLIs + TUI are all
  single-harness). Small, well-shaped, purely operator-workflow
  leverage; parked only for sequencing behind the price-lane arc
  (`price_lane_alpha_research.md`).
- **App-server jemalloc LD_PRELOAD trial — MEASURED + PROMOTED
  2026-11-02 (resident RSS −10-12%); wiring landed as `make app-server`
  (JEMALLOC_ENV prefix, entry #471)** (parked
  from `rust_jemalloc_global_allocator` #468 S3, 2026-11-01): 12-min A/B
  legs ×2, ABAB-interleaved, fixed 8-endpoint request mix
  (`/mnt/data/tmp/jemalloc_ab/`, summary.json). jemalloc
  (tight-decay MALLOC_CONF): peak RSS −10.4% (75.0 vs 83.7 MB mean),
  final RSS −11.9% (73.5 vs 83.5 MB), startup neutral (1.1s both),
  request behavior identical. VmHWM +3.7% (transient touch higher —
  decay returns pages after the peak; end-state is what matters for a
  resident). Reps consistent, non-overlapping ranges. First probe
  overcame two traps: the 2026-11-01 "localhost not found" was the
  TAURI build's devUrl page, not this server (app.py starts clean under
  LD_PRELOAD), and pid-capture/`pkill -f` self-match subtleties —
  witr-verified pgids for cleanup. Wiring = add JEMALLOC_ENV prefix to
  the app.py launch path (no make target exists today); NEVER combine
  with the desktop app's compiled-in jemalloc (different processes).

- **Six sibling CLIs broken-by-default on the retired store path
  (sync_tags_duckdb_setbased P5, archived as #567) — FIXED 2026-11-25**:
  all six (`psu_dyad_pass.py`, `mnc_arm_probe.py`, `mnc_dyad_pass.py`,
  `jv_dyad_census.py`, `foreign_links_generate.py`,
  `foreign_name_isin_probe.py`) now default `--db=None` and open via
  `helpers.core.db.connect` (verified: no stray `memory/research.db`
  created; 33 tests green). pending.md was stale.

- **Coverage-sweep #569 parked operator calls — OPEN, filed 2026-11-25**
  (`test_coverage_gap_sweep_nov24`, archived as #569): (1) `db_engine_2k` leg added alongside `db_engine_10k` in
  `tests/run_perf_benchmarks.py` (budget 25.0; 2000 rows ≈ 12.7 s
  measured) — S4 decided 2026-12-24: `db_engine_write_bench.py` measured
  on box load ~3.4, executemany / bulk_rewrite: 10k 5.3697/5.7994/5.5619 s ·
  0.4266/0.3287/0.2981 s; 2k 1.1586/1.1982/1.1260 s ·
  0.2623/0.2506/0.2607 s → the redundant `db_engine_2k` leg was DROPPED
  (the 10k leg stays, budget 12.0 s);
  (2) T2 triage: `Rust/embed_cache/src/bin/sha_s2.rs` and
  `trial.rs` (and `Rust/cosine_knn/src/bin/trial.rs`) have zero
  production callers (re-verified 2026-12-19) — propose deletion,
  operator call; tracked in
  `archive/graph/graph_lane_unlocks_residual_2026_12_19.md` S3/S4;
  DONE 2026-12-19 (#623 S3): bins deleted, `embed-cache-lookup.rs`
  only remains; pending twin closed 2026-12-24;
  (3) five SQLite-dialect schema guards in `tests/test_static_checks.py`
  (engine-aware via `_is_duckdb_conn` since the DuckDB cutover) — DONE; pending.md stale; (4) `convo-fresh-check` stays
  parked on live-session drift; (5) gate-timing-watch contended pair
  (`maint/graph-rebuild` 0.6→6.8, `maint/stamp-centrality` 31→87.1)
  parked as box-load attribution from run 4777.
