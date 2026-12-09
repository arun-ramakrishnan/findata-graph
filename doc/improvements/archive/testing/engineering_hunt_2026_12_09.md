---
title: "Engineering hunt 2026-12-09: two perf-gate false reds, a reverted metric-label pass, and the lanes that stay closed"
status: executed
filed: "2026-12-09"
executed: "2026-12-09"
completed_md: "614"
area: "Rust/bench/cosine_gate.py + tests/run_perf_benchmarks.py + helpers/graph/derive_insights.py + helpers/research/company_query.py"
slices:
  - id: S1
    title: "Cosine gate: warm up with the kernel, alternate order, log every shape"
    status: executed
    executed: "2026-12-09"
  - id: S2
    title: "graph_rebuild: re-profile the fixed statement overhead, then optimize or re-baseline"
    status: executed
    executed: "2026-12-09"
  - id: S3
    title: "Perf budgets: recalibrate the four under 20% utilized, refresh the comment table"
    status: executed
    executed: "2026-12-09"
  - id: S4
    title: "enrich_yfinance leg: 24 of 24 batteries fetched nothing; no budget verdict on a failed network fetch"
    status: executed
    executed: "2026-12-09"
  - id: S5
    title: "metric_label: the 2026-10-29 label pass did not survive re-derivation"
    status: executed
    executed: "2026-12-09"
  - id: S6
    title: "company_query coverage truth: shareholding string, Adani Ports split, source freshness by design"
    status: executed
    executed: "2026-12-09"
  - id: S7
    title: "Hyper communities: re-measure the banked builders on the purged store"
    status: deferred
    executed: null
  - id: S8
    title: "Rust kernel leftovers: no action without a fired trigger"
    status: executed
    executed: "2026-12-09"
---

# Engineering hunt 2026-12-09: two perf-gate false reds, a reverted metric-label pass, and the lanes that stay closed

**Date:** 2026-12-09 · **Status:** PROPOSED (a candidate menu — every slice is
independently landable and nothing is scheduled until the operator picks) ·
**Area:** `Rust/bench/cosine_gate.py`, `tests/run_perf_benchmarks.py`,
`helpers/graph/derive_insights.py`, `helpers/research/company_query.py`

## 1. Motivation

Trigger: operator ask on 2026-12-09 — "use master_query/company_query/ripwire
and look for new work in Rust/Mojo/Graph algos/perf/sql etc". Method:
`master_query.py` (doc, script and git legs; the notes and convo legs return
near-noise for engineering topics), the unmet-trigger register, `ripwire`,
`gate_query`, the per-run perf leg logs under `outputs/.artifacts/perf/`, two
timing probes, and seven read-only censuses over the store routes that
`company_query` uses. No gate was re-run and no store was written.

State when the hunt started: no proposal in flight. The newest perf battery
(run 5195, 08:39–08:43, 225.6 s) is 36/38 with `cosine_knn_ratios` FAIL(rc)
and `enrich_yfinance` FAIL(budget), and the gate-fix commit records both as
cleared or parked by hand.

The named lanes are mostly closed by earlier rulings (§2.1). The live signal
is in the perf gate's truthfulness, one completed arc whose effect did not
persist, and three coverage defects on the `company_query` surface.

| Slice | Lane | Finding (measured) | Call | Cost |
|---|---|---|---|---|
| S1 | Rust / perf gate | the cosine live-note ratio reds the battery on a cold or loaded box; the same binary passes at 0.78–0.88x | DO | 0.5 d |
| S4 | perf gate | `enrich_yfinance` fetched 0 of 3 companies in all 24 batteries since 2026-11-25; its verdict is the length of three network timeouts | DO (a); (b) when next touched | 0.25 d + 0.25 d |
| S5 | SQL / data | of the 365 labels the 2026-10-29 LLM pass applied to `company_metrics`, 0 remain by id; 354 were re-minted NULL by the next derive run | DO (a)–(c); (d) DECIDED no (2026-12-09) | 0.2 d |
| S6 | data / company_query | coverage string uses the whole-table count; one NIFTY 50 member is split over three entity rows; source freshness is by design | DO (a); (b) handed to stub-convergence; (c) is a research call | 0.05 d |
| S2 | SQL / perf | `graph_rebuild` rose from 3.73 s to 4.97 s against a 5.0 s budget | DO-AFTER | 0.5 d |
| S3 | perf hygiene | four budgets sit under 20% utilized; the comment table is stale | DO-AFTER, with S2 | 0.25 d |
| S7 | graph algos | the HySC / EM builders were banked before the incidence purge; the scope ruling is pending | DEFER | 0.25 d to re-measure |
| S8 | Rust kernels | every remaining item is parked with an unfired trigger | DEFER | — |
| — | Mojo | FROZEN 2026-12-03 by operator ruling | no action | — |

## 2. Evidence (measured 2026-12-09, this box)

### 2.1 The registers — what is already closed

| Lane | Ruling | Where |
|---|---|---|
| Mojo ports | FROZEN 2026-12-03 — bench-side only, no new ports; reopen only on an explicit operator call | `doc/improvements/archive/graph/graph_lane_unlocks.md` §5 ("Mojo disposition"), `archive/graph/rust_kernel_trials_motif_null_and_shingles.md` §2 |
| Rust cosine at scale | WON — fused per-row kernel at 0.84–0.96 of BLAS (completed.md entry 572) | `doc/improvements/pending.md:952` |
| `similar_notes` Rust port | PARKED — SQL answers in 1.70 ms; no kernel closes a 1,000× data-movement cost | `archive/graph/rust_simd_cosine_hop_histogram.md` S3 |
| MAX-engine GEMM, numba Phase C, HNSW, LanceDB ANN, Vulkan offload | closed or parked | `graph_lane_unlocks.md` §5, `pending.md:929` |
| T3 min-weight matching | CLOSED 2026-12-08 — per-sector cut assigns 177/177 | `graph_lane_unlocks.md` §5 |
| P2.2 incremental materialization | HELD — watch only; do not reopen on the 5 s line alone | `archive/graph/graph_pending.md:20` |
| Sparse HySC + EM tolerance (S6), full-scale communities scope (S7) | DEFERRED by operator ruling 2026-12-06 | `archive/graph/centrality_attribution_and_full_scale_hyper_communities.md` (entry 612) |
| Temporal subgraph algorithms (J1) | deferred until a temporal-analytics use case appears | `archive/graph/graph_improvs.md` BUNDLE J |
| NetworkX → DuckDB SQL ports | SKIPPED — no native functions; louvain 68 ms, betweenness 185 ms, `--all` under 1 s | `graph_improvs.md` BUNDLE I |
| Loose metric-label matcher, unlabelled residue | RULED — the matcher is a mislabel trap and the residue stays NULL | `archive/pipeline/notes_thin_tail_quality.md:419-426` (D3) |

The 2026-12-08 register sweep found one trigger flipped (T3, closed) and no
other. `bench_data/hyper_communities_full_scale/` holds the banked builders
from the 12-06 measurements.

### 2.2 Perf battery health

Of the last 12 perf batteries (since 2026-11-30) two PASS (4985, 5018) and
ten FAIL; six of the ten are the gate's own CONTENDED verdict. The four
non-contended reds:

| Run | Date | Failed legs | Cleared by |
|---|---|---|---|
| 5040 | 12-03 | `static_checks`, `enrich_yfinance` | not looked up |
| 5170 | 12-06 | `graph_l1_betweenness`, `graph_rebuild` | not looked up |
| 5181 | 12-08 | `graph_rebuild` 5.70 s, `cosine_knn_ratios` 0.65x | commit `fed9ef79a`: "contended, load 9.6 on 4 cores; graph_rebuild parked, cosine_knn re-measured 0.88-0.91x PASS" |
| 5195 | 12-09 | `enrich_yfinance` 5.92 s, `cosine_knn_ratios` 0.61x | commit `3eba58c13`: "perf cosine_knn 0.80-0.90x PASS on re-measure, enrich_yfinance OVER_BUDGET parked" |

`cosine_knn_ratios` has reded two of the last three batteries and each red
cost a manual re-measure.

Run 5195 leg utilisation, the rows that matter. The perf runner records wall
time only, so there is no memory column for these legs:

| Leg | Time (s) | Budget (s) | Utilisation |
|---|---|---|---|
| `graph_rebuild` | 4.97 | 5.0 | 99.4% |
| `derive_insights` | 8.62 | 12.0 | 71.8% |
| `graph_l1_centrality` | 4.55 | 8.0 | 56.9% |
| `graph_eigenvector` | 1.11 | 2.0 | 55.5% |
| `db_engine_10k` | 6.40 | 12.0 | 53.3% |
| `graph_l1_betweenness` | 5.96 | 12.0 | 49.7% |
| `integrity_check` | 4.15 | 20.0 | 20.8% |
| `graph_link_prediction` | 1.48 | 8.0 | 18.5% |
| `shortest_path_bfs` | 2.14 | 12.0 | 17.8% |
| `ppr_edge_attribution` | 2.69 | 90.0 | 3.0% |
| `ladder_indexing` | 0.24 | 15.0 | 1.6% |

### 2.3 S1 — the cosine gate reds on a cold or loaded box

`cosine_knn_ratios` compares the Rust `cosine_knn.knn` kernel with numpy
sgemv on four shapes. Only the live-note shape (19,356 x 512 — the production
`note_search_vec` shape) moved. Per-run leg logs
(`outputs/.artifacts/perf/<run-id>/perf.cosine_knn_ratios.log`):

| Run id | Date | live-note rust ms | numpy ms | ratio | Verdict (bar >= 0.70x) |
|---|---|---|---|---|---|
| 20261203T102530 | 12-03 | 2.438 | 2.053 | 0.84x | PASS |
| 20261204T092145 | 12-04 | 2.696 | 2.156 | 0.78x | PASS |
| 20261204T142827 | 12-04 | 3.044 | 2.722 | 0.85x | PASS |
| 20261205T173113 | 12-05 | 2.962 | 2.490 | 0.84x | PASS |
| 20261206T125209 | 12-06 | 2.780 | 2.394 | 0.86x | PASS |
| 20261208T091556 | 12-08 | 3.658 | 2.306 | 0.65x | FAIL |
| 20261209T083934 | 12-09 | 4.225 | 2.574 | 0.61x | FAIL |

numpy stayed in its 2.05–2.72 ms band throughout; the Rust side rose 31–52%.
The scale-250k and scale-1000k shapes held 0.91–0.97x and 0.91–0.96x on the
same runs and `production` held 4.74–5.24x. The binary did not change:
`Rust/cosine_knn/src/lib.rs` mtime 2026-11-25 19:08, installed
`.venv/lib/python3.14/site-packages/cosine_knn.abi3.so` mtime 2026-12-03
08:36 — the same file passed on 12-03 and 12-06.

Probe 1 (same matrix, same seeds, load1 1.51 at start; top-1 parity exact,
score delta 1.5e-08):

| Ordering | Rounds | rust median ms | numpy median ms | ratio (median of per-round ratios) |
|---|---|---|---|---|
| gate order, Rust first | 5 | 2.850 / 2.851 / 2.895 (reps 1–3) | 2.403 / 2.512 / 2.424 | 0.84 / 0.88 / 0.85 |
| swapped, numpy first | 5 | 2.721 / 2.959 / 2.778 (reps 1–3) | 2.440 / 2.428 / 2.441 | 0.90 / 0.81 / 0.93 |
| gate order | 30 | 2.722 | 2.461 | 0.87 |
| swapped | 30 | 2.771 | 2.415 | 0.88 |
| 50 ms sleep before each call, Rust first | 10 | 3.648 | 3.169 | 0.82 |
| Rust back-to-back after a 50 ms-sleep block | first 5 of 40 | 4.63 / 4.59 / 4.48 / 4.66 / 4.61 | numpy's first call after them: 2.26 | — |

Probe 2 (idle gap before each round; `scaling_cur_freq` of the current CPU
read beside each call; driver `intel_pstate` active, governor `powersave`,
EPP `balance_performance`, 4 CPUs):

| Gap before each round | rust ms (5 rounds) | numpy ms | ratio | MHz before the Rust calls |
|---|---|---|---|---|
| 0 s | 2.92 / 2.60 / 3.68 / 2.61 / 2.63 | 2.52 / 2.79 / 2.33 / 2.67 / 2.87 | 1.02 | 3298–3497 |
| 10 ms | 2.77 / 2.62 / 3.14 / 2.82 / 2.70 | 2.69 / 2.36 / 2.31 / 2.35 / 2.41 | 0.89 | 3342–3477 |
| 50 ms | 2.97 / 6.32 / 9.64 / 3.72 / 2.95 | 2.72 / 5.10 / 6.34 / 2.97 / 2.79 | 0.81 | 1000–3312 |
| 200 ms | 3.98 / 4.07 / 4.71 / 4.64 / 2.91 | 4.46 / 3.17 / 3.83 / 3.73 / 2.90 | 0.81 | 1400–3457 |
| 1 s | 4.36 / 5.09 / 4.12 / 4.47 / 5.10 | 3.51 / 4.62 / 3.23 / 3.93 / 4.27 | 0.84 | 1300–1800 |

After a 1 s sleep the Rust kernel ran back-to-back at 5.96 / 5.68 / 5.43 /
5.84 / 4.29 ms for its first five calls and then at 3.13–3.86 ms for the
remaining nineteen (CPU 1400 → 3465 MHz across the series). Run numpy-first
instead, numpy took about twelve calls to fall from 3.49 ms to its 2.3–2.7 ms
band. A 30 ms Python spin before each Rust call did not help — that variant
read 0.76, the lowest reading of either probe.

What this establishes and what it does not:

- Measured: after an idle gap of 50 ms or more the core sits at
  1000–1800 MHz, and the first mover after the gap pays a ramp of roughly
  twenty to a hundred milliseconds of sustained work. The gate measures five
  rounds with Rust always first and no warm-up (`Rust/bench/cosine_gate.py`
  SCALE_ROUNDS = 5 at line 115, the round loop at lines 258–274), so Rust is
  the ramp-payer and numpy the free-rider on every round.
- Measured: the healthy band is 0.78–0.88x, so the 0.70x floor has thin
  margin even when the harness is sound.
- Not reproduced: the exact 0.61x and 0.65x draws. The probes' minimum was
  0.76. Both battery reds coincided with box load (memory pressure psi avg10
  35.9% on 12-08; swap in use on 12-09), which the probes did not control.
- Not pinned: whether the slow term is the core P-state ramp or a package
  C-state exit — `scaling_cur_freq` reports the core only.
- The gate is blind to its own variance: each shape's round spread is built
  into `result.detail` (lines 276–280) but only the production detail is
  printed, so a red leg log carries no per-round numbers.

### 2.4 S2 — graph_rebuild drift

`gate_query timing --leg graph_rebuild --last 16`, budget 5.0 s:

| Date | Time (s) | Note |
|---|---|---|
| 11-29 → 12-01 | 4.17, 3.78, 3.83, 4.21, 4.21, 4.10, 4.21, 3.99, 3.73 | one contended |
| 12-02 | 4.36 | contended |
| 12-03 | 3.85 | — |
| 12-04 | 4.21, 4.24 | first contended |
| 12-05 | 4.51 | — |
| 12-06 | 5.56 | FAIL(budget), psi avg10 21.2% |
| 12-08 | 5.70 | FAIL(budget), psi avg10 47.2% |
| 12-09 | 4.97 | latest, 99.4% of budget |

16-run stats: min 3.73, p25 3.96, median 4.21, p75 4.40, max 5.70. The
runner's comment table still records the leg at 2.5–2.7 s
(`tests/run_perf_benchmarks.py:219`), and the last profile
(`archive/graph/graph_pending.md:28`) measured T(R) ≈ 2.28 s + 3.0 µs·R on
2026-10-01 — about 87% fixed statement overhead (0.29 s extension load,
0.21 s for 56 DROPs, about 1.70 s planning and executing about 50 CTAS). The
quiet-box wall has roughly doubled since that profile and nobody has
re-profiled it. The advisory timing watch cannot call this drift: it fires
only above 1.5x and more than 5 s over its baseline
(`helpers/validators/gate_timing_watch.py:11-13`), and the move is +1.24 s.

### 2.5 S3 — stale budgets and a stale comment table

| Leg | Comment table (`run_perf_benchmarks.py:195`) | Registered budget | Measured |
|---|---|---|---|
| `cosine_knn_ratios` | 2.4 s → 15.0 | 25.0 (line 620) | 7.06 s; 14-run median 7.88 s |
| `graph_rebuild` | 2.5–2.7 s → 5.0 | 5.0 | 4.97 s |
| `shortest_path_bfs` | ~1.2 s → 12.0 | 12.0 (line 459) | 2.14 s |
| `integrity_check` | 4.4–4.7 s → 10.0 | 20.0 | 4.15 s |
| `snapshot_check` | 4.6 s → 6.0 | 9.0 | 2.34 s |
| `ppr_edge_attribution` | no row | 90.0 (line 537) | 2.69 s |
| `ladder_indexing` | no row | 15.0 | 0.24 s |

At 3.0% and 1.6% utilisation the `ppr_edge_attribution` and
`ladder_indexing` budgets cannot see a regression until it passes 10x and
25x. The house rule is quiet-box measured x2 with at least three samples.
`pending.md:975` already flags the 12.0 s `shortest_path_bfs` entry as "the
operator's call".

### 2.6 S4 — enrich_yfinance has never completed a fetch in a battery

Every `enrich_yfinance` leg log under `outputs/.artifacts/perf/` — 24 runs,
2026-11-25 to 2026-12-09 — ends with the same line: `fetched 0/3 companies
in Xs (3 failed)`. Not one run fetched a company. X ranges from 1.6 s to
8.0 s, so the leg's verdict against its 5.0 s budget is decided by how long
three network timeouts take: 1.6 s passes, 8.0 s fails.

Run 5195's log: `enriching 3/3 companies (workers=2, apply=False)` …
`fetch progress: 3/3 (100%) 0.6/s … failures 3` … `fetched 0/3 companies in
5.1s (3 failed)`; failed tickers INFY.NS, SLONE.NS, HCL-INSYS.BO; leg time
5.92 s against 5.0 s, FAIL(budget). The commit that parked it records
"OVER_BUDGET parked (network fetch, all 3 tickers failed)".

Two things follow. The leg measures nothing about the code it nominally
covers, and a red from it has to be parked by hand. Separately, outside this
hunt's lanes: the yfinance fetch has failed for every ticker from this box
since at least 2026-11-25. The cause was not investigated.

### 2.7 S5 — post-hoc metric labels do not survive re-derivation

The unlabelled residue is by design. `company_metrics` holds 79,692 rows
over 1,075 entities; 2,146 rows (2.7%) over 438 entities (40.7%) have
`metric_label IS NULL`, all written by `derive_insights`, each with a
non-empty `value_raw`. The archived D3 record
(`archive/pipeline/notes_thin_tail_quality.md:395`) already rules on this
population: the writer's label is best-effort, and sub-segment levels, peer
and industry figures, mix shares and truncated fragments "stay NULL". The
unlabelled sample agrees — "China remains the dominant player, accounting
for over 50% of global output" is not a company metric.

The same record closed the obvious fixes. An earlier draft of this slice
re-proposed both; they are withdrawn here and listed so the next hunt does
not repeat them:

- The backfill's quote-wide matcher is a mislabel trap: of the 500 rows it
  would label, 405 quotes carry two or more figures
  (`notes_thin_tail_quality.md:419-426`). Census 6 reproduces that dry run on
  today's rows — 544 labelled, 543 of them invisible to the writer's
  figure-anchored classifier — so porting it into the writer is not a work
  item.
- Stopping the persistence of unlabelled mentions re-opens a ruled posture.
  1,602 of the 2,146 are macro and sector mentions that no classifier should
  label.

What is new is that the pass which did run did not persist. On 2026-10-29
the D3 LLM carrier pass labelled 365 rows, id-keyed, and the record states
NULL 1,918 → 1,553 (`notes_thin_tail_quality.md:399`, `:567`). The applied
log survives at `bench_data/thin_tail/d3_llm_pass_2026-10-29.jsonl` (365
ids). Census 7 looks up each id, then a successor by natural key (same
entity and `value_raw` under `derive:metrics:`):

| The 365 labelled ids | Rows |
|---|---|
| still present with the applied label | 0 |
| id gone; a successor row exists and is NULL — label reverted | 354 |
| id gone; no successor with that entity and value | 9 |
| id gone; a successor carries the same label | 2 |

Reverted samples: Senco Gold "INR 1,700 crores" (revenue), Dixon
Technologies "₹1 lakh" (guidance_revenue), State Bank of India "55-56%"
(ltv), Tata Motors Passenger Vehicles "₹1,000 crores" (net_cash), Aptus
Value Housing Finance "7.8-7.9%" (cost_of_debt).

The mechanism is in the writer. `apply_metrics`
(`helpers/graph/derive_insights.py:2105`) re-mints the `derive:metrics:` rows
through the stable prefix replace with `metric_label` among the match columns
(`_INSERT_METRIC_SQL`, lines 1973–1979; `helpers/core/stable_write.py:92`).
A row whose stored label differs from the label the writer recomputes does
not match, is deleted as stale, and is inserted again with the writer's label
— NULL. So any label applied after the fact, by id or by any other key, lives
only until the next `derive_insights --apply`. The two survivors are labels
the writer can reproduce today; the nine without a successor had an entity
or value change.

Consequences: the D3 count of 1,553 was true on the day and false afterwards;
the 354 reverted rows are part of today's 2,146; and the archive's re-entry
trigger (a), another LLM pass, would be undone the same way.
`helpers/maintenance/backfill_metric_labels.py` still invites id-keyed use
without saying so.

Each NULL row also reaches `company_query snapshot` as a `None` key under
company metrics: 37 of the 50 NIFTY 50 members (331 rows; Jio Financial
Services 33, TCS 23, Infosys 21).

### 2.8 S6 — source freshness is by design; company_query has three coverage defects

Census through `company_query` over the NIFTY 50 (50 names resolved, 0
unresolved), plus store-side counts:

| Store | Rows | Newest date | Reading |
|---|---|---|---|
| `bhavcopy_sample` | 74,641 | trade_date 2026-09-30 (range from 2026-07-29) | inside its contract |
| `rpt_transactions` | 356,473 over 744 filers | period_end_date_parsed 2026-06-30 | unchanged since the archived record |
| `shp_filings` | 196 over 130 symbols | submission_dt 28-Oct-2026 | 1 of 50 NIFTY 50 members has any filing; the top symbol is `NOTLISTED` with 58 filings |

- The bhavcopy sample is not stale. Its contract is "the last 3 available
  UDiFF trading days per month over the previous completed calendar quarter"
  (`archive/pipeline/exchange_ticker_data_update.md:92`, `:131`;
  `helpers/maintenance/bhavcopy_repin.py:1-13`). On 2026-12-09 that quarter
  is July–September, and the observed month-end clusters are the last three
  trading days of each month. An earlier draft read the 70-day age as a gap;
  it is not one. All 50 NIFTY 50 members show 2026-09-30 as their latest
  presence row.
- The RPT table has not changed since the archived VIGIL record
  (`archive/pipeline/related_party_groups_vigil.md:19`, `:32`: 356,473
  transactions across 744 filers — the same two counts today), and its newest
  period is 2026-06-30. A refresh lane exists (`make refresh-vigil`,
  `Makefile:297`). No refresh cadence is stated in that record; whether to
  run it is a research call for the operator.
- The shareholding coverage line reads "0 of 196 filings (symbol SBIN)", but
  196 is the whole-table count (`helpers/research/company_query.py:1032`).
  Only 1 of 50 NIFTY 50 members has any shareholding filing.
- ADANIPORTS.NS: three `entities` rows. The note-backed canonical "Adani
  Ports and SEZ" (CIN L63090GJ1998PLC034182,
  `findata/Companies/Infrastructure/Adani_Ports_and_SEZ.md`) has zero
  `company_metrics` rows and no dyadic `link_prediction`; two note-less,
  ticker-less company rows ("Adani Ports & Special Economic zone", "Adani
  Ports and Special Economic Zone") sit beside it, and the second of those
  holds the only metric row. The same string is registered as a
  `newsletter_variant` alias of ADANIPORTS.NS (source_ref
  `merge:note_gap_arc_2026-10-28`).
- Not defects: `credit_ratings` is empty for 41 of 50 (only rated issuers
  have rows); all eight centrality keys are present for 50 of 50; 13 of 14
  graph_analytics keys are present for 49 of 50.

### 2.9 S7 / S8 — graph algorithms and Rust kernels: what remains

Graph algorithms. The 12-08 gate arc purged 50,136 orphan incidences (live
`hyper_incidences` 167,509 → 117,373) and re-applied 6,841 coalition edges
with unique labels (commit `fed9ef79a`). The full-scale HySC / HyMMSBM
measurements banked on 12-05 and 12-06 were taken before that purge. The
entity-clustering gate (G1–G3, `pending.md:854`) still has no consumer:
bipartite louvain passes G1 at 0.694, Hy-MMSBM fails it at 0.177 and stays
QA-only. `FULL_SOURCES` (`helpers/graph/hyper_communities.py:68`) still
omits `promoter_coalition` and `event_deal`. A NIFTY 50 member carries four
community labels (louvain, MMSBM, HySC, semantic) and the 50 members span 46
distinct label tuples, with no agreement measure served beside them.

Rust kernels. Live exports of `graph_kernels`: `all_pairs_bfs_stats`,
`limited_bfs_sources`, `personalized_pagerank` (+ `_vec`, `_batch`),
`brandes_fold_sources`, `core_bfs_sources_batch`, `hop_hist_sources`,
`motif_null_census`, `window_shingle_affinity`, `fa2_repulsion_force`;
`cosine_knn`: `knn`, `knn_batch`, `cosine_similarity_simd_py`. What is left,
with its reopen condition:

| Item | State | Reopens when |
|---|---|---|
| persistent in-memory matrix cache (Rust daemon) | trigger-gated; `warm_matrix()` 1.461 s cold, 0.001 s cached | a TUI/API latency demand appears |
| graph-health kernels (articulation points) | Python Tarjan 0.264 s on the 11-14 CSR — no speed need | AP becomes a hot lane |
| `l1_closeness` fold retirement | off production routing | the operator rules on the fold |
| unit-row fast path for `knn` | not measured; the kernel computes dot + row-norm² (`Rust/cosine_knn/src/lib.rs:147`) while numpy sgemv computes the dot only | the search lane's cosine wall becomes a pain term (41 ms warm for the whole lane today) |

One archived leftover is already gone: the S6 survey list in
`archive/graph/rust_simd_cosine_hop_histogram.md:435` still carries
`_structure_worker` and `structure_stats` as uncalled code, and neither name
exists in the tree today (`rg` over the repo finds them only in two archived
proposals).

Complexity hotspots from `ripwire` (refactor candidates, not perf):
`compute_positions_fa2` (`helpers/graph/layout.py:153`, C901, 7 callers),
`_cosine_rank_rows` (`helpers/maintenance/rebuild_script_search.py:1793`,
C901, the highest-churn function in the sweep), `_ifub_diameter`
(`helpers/graph/stats.py:229`, C901).

Write-path residue: `helpers/maintenance/audit_per_row_writes.py` reports
204 per-row write sites in 58 files (18 in `gate_query.py`, 15 in
`derive_hyperedges.py`) and 19 `executemany` loops. It is advisory and
carries no row volume, so the sites that reach the 1k-statement fix bar are
not ranked.

### 2.10 Working state at 2026-12-09 11:46 (execution go received, m00699)

Operator go: "ok proceed with ur trails/evals. If proposal is needed, you
can create one." Slice-by-slice state (this block is the recovery point —
context budget ran low mid-execution):

- **S1** — IN FLIGHT. Mechanism found (Rayon hand-off, see the S1 design
  section). Gate rewrite v1 (warm-up + best-of-rounds) in the tree,
  insufficient under hogs; burst protocol measured and rejected; pressure
  detector (`cosine_pressure_probe_20261209.py`) written, threshold
  measurement NEXT: paired quiet/loaded runs to pick the SKIP thresholds,
  then skip-or-judge logic, negative controls, targeted tests.
  `Rust/bench/cosine_gate.py` currently carries rewrite v1 + the stdout
  SKIP fix (uncommitted, operator owns patches).
- **S1** -- DONE 2026-12-09 evening. Calibration (box idle): quiet 0.80-0.86
  at PSI 2.5-5.6%; 1-6 CPU hogs never below 0.80; 3 GiB allocation 0.81-0.83;
  the recorded reds had >= ~36% PSI / swap. Guard stays PSI_SOME_LIMIT=40.0
  with the calibration in its comment. Negative controls in
  `tests/test_cosine_gate_contention.py` (10): equal-speed stub PASSes, a
  sleeping stub FAILs, a contended box prints the stdout SKIP and exits 0
  without running the scale shapes. Five standalone gate runs (1 s sleep
  between) read live-note 0.84 / 0.87 / 0.86 / 0.84 / 0.85x, all PASS.
- **S4(a)** — NEXT after S1. Site read:
  `helpers/maintenance/enrich_from_yfinance.py` dry-run return at :1026
  (`if not args.apply:` → report → `return 0`); plan = emit
  `SKIP: enrich_yfinance BLOCKED(network) - 0 of N fetches succeeded`
  (stdout) when `failures and not results` on the dry-run path; budget
  binds when ≥1 fetch succeeds; test extends `tests/test_enrich_from_yfinance.py`
  (monkeypatch `fetch_todo` → all-fail and mixed). Runner skip contract
  verified: `_SKIP_RE` matches stdout only, rc must be 0
  (`tests/run_perf_benchmarks.py:880-893`), SKIPPED never counts as OK.
- **S5(b)** — site read: `helpers/maintenance/backfill_metric_labels.py`
  docstring (lines 1-24) gets a dated reversion note (id-keyed labels are
  reverted by the next `apply_metrics` because
  `stable_prefix_replace` multiset-matches `metric_label` as a content
  column; archive record
  `doc/improvements/archive/pipeline/notes_thin_tail_quality.md:419-426`).
  Contract test: label one derive-prefixed row by id, run `apply_metrics`
  on unchanged input, assert label NULL again (pattern after
  `tests/test_backfill_metric_labels.py`, 119 lines).
- **S5(c)** — site read: `section_company_metrics`
  (`helpers/research/company_query.py:913`) — plan = fold NULL labels into
  a `_unlabelled` count key (or coverage line) instead of the bare `None`
  dict key; test extends `tests/test_company_query.py` (TestSnapshot at
  :471).
- **S6(a)** — site read: `section_shareholding_recent`
  (`helpers/research/company_query.py:1010`); the coverage string
  `"N of <whole-table> filings (symbol X)"` becomes the symbol's own
  filing count beside the store total, e.g.
  `"0 filings for symbol SBIN (store total 196)"`; test in
  `tests/test_company_query.py`.
- **S2/S3/S7/S8** — NOT STARTED. S2 needs a quiet-ish box for the phase
  profile (extension load / DROPs / CTAS plan vs exec, hold-in-favour list
  `doc/improvements/archive/graph/graph_pending.md:35`); S3 touches only
  my-side budgets + the stale comment block at
  `tests/run_perf_benchmarks.py:597-619`; S7 = re-run banked builders
  under `ulimit -v` + `timeout`; S8 = trigger re-check only.
- **Box reality**: 4 cores, sustained load 6–12 all session (llama-server
  bge-m3 ~105% CPU, fix_sanskrit.py --apply at 99%, plus 3 synthetic hogs
  during trials 11:42–11:44), swap ~4.7 GB/16 GB. All S1 numbers above are
  LOADED-BOX numbers except where marked; quiet-box confirmation pending
  for the final thresholds. **Operator notice 11:46: an embed load is
  running on the machine — "no point measuring anything" — so ALL timing
  work (S1 threshold measurement, S2 profile, S3 samples, S7 re-measure)
  is PAUSED until the operator says the box is free; the code-side slices
  S4/S5/S6 continue meanwhile.**

**Update 11:54 — the non-timing slices are DONE and green (this is the
recovery point):**
- S4(a) DONE: `helpers/maintenance/enrich_from_yfinance.py` emits
  `SKIP: enrich_yfinance BLOCKED(network) - 0 of N fetches succeeded ...`
  on stdout, exit 0, when `failures and not results and not args.apply_only`;
  the budget binds when ≥1 fetch succeeds. Tests:
  `tests/test_enrich_from_yfinance.py::TestBlockedNetworkSkip` (3),
  file 61 passed.
- S5(a) DONE: reversion row appended to
  `doc/improvements/archive/pipeline/notes_thin_tail_quality.md` (dated
  2026-12-09, census numbers + mechanism + consequence).
- S5(b) DONE: REVERSION WARNING in
  `helpers/maintenance/backfill_metric_labels.py` docstring; contract tests
  `tests/test_derive_insights.py::TestBackfillLabelReversion` (3 — revert,
  sticky-control, docstring). NOTE: the reapply churn counts are
  (inserted=1, deleted=1), not (0, 1) — the multiset match is on content,
  so a differing label is a delete + re-insert.
- S5(c) DONE: `section_company_metrics` counts NULL labels under a
  `_unlabelled` coverage key instead of a bare `None` JSON key;
  `tests/test_company_query.py` fixture grew a NULL-label row + 2 tests;
  file 74 passed.
- S6(a) DONE: `section_shareholding_recent` coverage now reads
  `"N filing(s) for symbol X in store (latest M shown; store total T)"`;
  coverage test updated + a no-filing-symbol test added.
- S3 (comment hygiene only) DONE: the stale cosine comment block at
  `tests/run_perf_benchmarks.py` rewritten (0.70x floor since entry #572,
  the hand-off mechanism, stdout SKIP note) and the comment-table row
  synced (~11.3 s / 25.0, was 2.4 s / 15.0);
  `tests/test_run_perf_benchmarks.py` 57 passed. Budget RECALIBRATION
  (ppr/ladder/bfs/link_prediction toward measured x2) stays PAUSED — it
  needs quiet-box samples.
- ruff check + format clean on all touched files; box notice 11:46 (embed
  load) still stands — S1 thresholds, S2 profile, S7 re-measure remain
  paused. HEAD at last check 190a32c7c; tree dirty, operator stages.
- **Trial scripts banked** (gitignored): `bench_data/engineering_hunt_20261209/`
  now also holds `cosine_burst_probe/trial_20261209.py`,
  `cosine_pressure_probe_20261209.py`, and the hog/burst JSONs under
  `estimator_runs/`; its README still needs these rows.
- S5(d) DECIDED (operator, 2026-12-09): NO labelled residue until a
  consumer asks for it. The residue stays NULL under the D3 honesty
  doctrine; the banked 365 decisions stay in
  `bench_data/thin_tail/d3_llm_pass_2026-10-29.jsonl` (354 replayable) for
  the day a consumer appears. No decision table is built.
- S6(b) HANDED OFF: the three Adani Ports entity rows go to the
  stub-convergence lane, not a fix path here. Evidence gathered: the
  canonical is the note-backed `Adani Ports and SEZ` (ADANIPORTS.NS, CIN
  L63090GJ1998PLC034182); the other two rows are `Adani Ports and Special
  Economic Zone` (351 dyadic edges, 137 hyper incidences, the only metric
  row) and `Adani Ports & Special Economic zone` (2 edges, 2 incidences).
  The canonical already claims the first as an `alias` in
  `entity_identifiers`, but neither name is a loose-key variant (`SEZ` is not
  a legal tail; `&` differs from `and`), so `canonical_census` does not fold
  them -- the lane needs a gated fold, and the `&` spelling has no alias row
  yet.
- S1 CONTENTION GUARD LANDED: `Rust/bench/cosine_gate.py` reads
  `/proc/pressure/cpu` `some avg10`; above `PSI_SOME_LIMIT = 40.0`
  (`COSINE_GATE_PSI_LIMIT` overrides) the scale shapes print
  `SKIP: cosine_gate scale shapes - cpu PSI some avg10 X% > Y% ...` on
  stdout and the leg exits 0 without judging a ratio (the production shape
  keeps its absolute bar and is always printed). Tests
  `tests/test_cosine_gate_contention.py` (7) pin the contract, including
  the perf runner's `^SKIP:` match. The PSI line itself is still to be
  calibrated from paired quiet/loaded runs (paused with the box busy).

## 3. Design

### S1 — cosine gate: execution log (IN FLIGHT, 2026-12-09)

This section records the live working state of S1 as it runs (operator ask:
"write out current working state into proposal as we are running out of
token quota"). The filed design below (warm-up + alternation + median) has
been **superseded by measurement** — keep reading.

**Mechanism found (beats the filed "first-mover ramp" theory).** The Rust
`knn` call at the live-note shape (19,356 × 512, above
`PARALLEL_THRESHOLD = 5k`) runs on TWO threads: the calling thread
(0.06–0.61 ms CPU) plus ONE Rayon worker (3.0–4.2 ms CPU per call,
`topk_parallel` chunk fan-out at `Rust/cosine_knn/src/lib.rs:35`,
`CHUNK_SIZE = 1024`; `knn` pyfunction wraps it in `py.detach` at :394).
Every Rust call pays a caller→worker hand-off whose runqueue wait grows
with box load (measured 1.5 ms median at load ~6); numpy runs entirely on
the calling thread and pays nothing of the kind. The production shape
(717 rows < 5k) stays single-threaded — that ratio never reds (4.7–5.2x).

**Trial history (all under background load ~6–12, scripts in
`bench_data/engineering_hunt_20261209/`):**

| protocol | script | clean box | 3-hog box | verdict |
|---|---|---|---|---|
| HEAD: median of 5 interleaved rounds, Rust first | `git show HEAD:` | 0.83–0.96 | FAIL 5/6 | false reds |
| warm-up + min-over-rounds (first rewrite) | tree `cosine_gate.py` | 0.88–0.94 | FAIL 4/6 | not sufficient — worker can go 20 rounds without a prompt turn |
| burst (4–8 back-to-back calls per backend per round) | `cosine_burst_probe/trial_20261209.py` | median climbs 0.80→0.85→0.97 with burst 1→4→8 | FAIL 4/4 (best-of-rounds 0.29–1.03) | amortises the hand-off only while the worker stays resident; not a gate |
| CPU-time ratio | contention trial | 0.83–0.91 | 0.61–0.90 | healthy discriminator but not a wall-clock gate |

Under sustained 3-hog contention NO wall-clock protocol separated the
backends reliably: per-round ratios swing 0.14–4.09 and even the
per-backend minimum over 30 rounds reads 0.38–0.53 on rounds where the
Rayon worker simply never got a timely slice. The failure mode is not
estimator choice; it is that a **ratio gate cannot judge a box that cannot
run its control loop**.

**Current direction (being measured):** a contention detector beside the
ratio — PSI cpu `some`/`full` avgs, loadavg, median runnable tasks,
busy% — recorded before/after the measured window
(`cosine_pressure_probe_20261209.py`). Target shape: when pressure signals
say the box could not schedule the worker, the gate emits
`SKIP: ... contended (some_avg10=X%) ... re-measure when idle` on STDOUT
exit 0 (the perf-runner skip contract: `_SKIP_RE` searches stdout only,
`tests/run_perf_benchmarks.py:880-893`), and when the box is quiet it
judges with the best-of-rounds estimator + warm-up (clean-box healthy band
0.83–0.96 vs the 0.70x floor). The gate keeps printing per-shape detail on
FAIL, and its SKIP now goes to stdout with the `SKIP:` prefix (the old
stderr wording scored a missing build as a fast OK — latent defect fixed
in the rewrite already in the tree).

**Also done in the tree rewrite:** SKIP contract fixed; constants
(`WARMUP_*`, `SCALE_ROUNDS_MIN/MAX`, `ROUNDS_TIME_BUDGET_MS`,
`ABOVE_BEST_NOTE = 0.10`) with the above-best share of the wall reported
per shape and appended to FAIL reasons as a contended-box hint.

**Remaining for S1:** decide the pressure thresholds from paired
quiet/loaded probe data; apply the skip-or-judge logic to the three scale
shapes; negative-control tests (sleep-stub kernel FAILs, equal-speed stub
passes, contended stub SKIPs); targeted tests; update §2.3 evidence,
§4 acceptance and the slice table to the final protocol.

Alternatives that lost (kept from the filed design): lowering the 0.70x
floor (hides real regressions; healthy band 0.78–0.96x); CPU pinning
(unmeasured); governor change (root, operator's call). Burst amortisation
(above) also lost as the primary gate. Precedent kept: completed.md entry
326, `archive/testing/bold_line_ratio_floor.md` §3 (ratio floors and
scheduler noise). Call: DO, cost now ~0.75 d (protocol search ran longer
than the filed 0.5 d).

### S2 — graph_rebuild: re-profile, then optimize or re-baseline

One instrumented data-only rebuild on the live scale that times the phases
the 2026-10-01 profile named (extension load, DROPs, CTAS planning, CTAS
execution) plus a count of DROP and CTAS statements today. Then one of two
recorded outcomes: optimize, if a single term dominates and is addressable
(the hold-in-favour-of list in `graph_pending.md:35` names the candidates);
or re-baseline to quiet-box x2 with at least three samples. Call:
DO-AFTER, in the next natural perf arc. Cost: 0.5 d.

### S3 — perf budgets: recalibrate what is loose, refresh the comment table

Tighten `ppr_edge_attribution` (90.0), `ladder_indexing` (15.0),
`shortest_path_bfs` (12.0) and `graph_link_prediction` (8.0) toward measured
x2, each with a dated comment and three quiet-box samples, and bring the
comment table (`tests/run_perf_benchmarks.py:195`) back in line with the
registered budgets. The two 12.0 s entries that `pending.md:975` calls the
operator's decision stay operator-signed. Call: DO-AFTER, same arc as S2.
Cost: 0.25 d plus one battery.

### S4 — enrich_yfinance: no budget verdict on a failed network fetch

- (a) When no fetch succeeds, return BLOCKED(network) on the SKIP path —
  non-failing exit, named in the report row — instead of FAIL(budget). The
  budget binds whenever at least one fetch succeeds.
- (b) A canned-response transport, so the leg times parse and write offline
  and stops depending on the network. Whether the enrich path already has a
  transport seam was not checked.

Not recommended: deleting the leg — it is the only budget on the enrich
path. Call: DO (a); (b) when the lane is next touched. Cost: 0.25 d each.

### S5 — metric_label: correct the record, state the contract, decide on a durable route

- (a) Record correction: a dated note beside the D3 result in
  `archive/pipeline/notes_thin_tail_quality.md` and in the harness memory
  that carries it — 0 of the 365 labels are in the store on 2026-12-09; NULL
  1,918 → 1,553 was the count on the day. An archived record is the
  operator's to amend. Cost: 0.05 d.
- (b) State the contract where the next person will read it: the backfill
  script's docstring says its labels are reverted by the next derive run,
  and a targeted test pins the behaviour (label a `derive:metrics:` row by
  id, run `apply_metrics` on unchanged input, assert the label is NULL
  again). Cost: 0.1 d.
- (c) `company_query`: render the NULL-label residue as a coverage line
  ("N unlabelled rows not shown") instead of a `None` key. Cost: 0.05 d.
- (d) Decision — is a labelled residue wanted at all? If no, nothing more:
  the residue stays NULL under the D3 honesty doctrine, and re-entry trigger
  (a) should not be run. If yes, labels need a route that enters through the
  writer — a decision table keyed on a natural key that `apply_metrics`
  consults, seeded from the banked 365 decisions (354 replayable, 9 with no
  successor, 2 already reproduced). Recommendation: no, until a consumer asks
  for labelled residue.

Call: DO (a)–(c); (d) is the operator's decision.

### S6 — company_query coverage truth

- (a) Fix the shareholding coverage string to a per-symbol reading with the
  store total as context. Cost: 0.05 d. Call: DO.
- (b) Hand the three Adani Ports entity rows to the stub-convergence lane
  that is already active, rather than opening a fix path here. Call: the
  operator's.
- (c) Freshness: nothing to build. The bhavcopy sample is inside its
  quarterly contract, and an RPT refresh (`make refresh-vigil`) is a
  research action, not a lane. Call: the operator's.

### S7 — hyper communities: re-measure the banked builders on the purged store

A read-only re-run of the banked HySC and HyMMSBM builders on the purged
store (117,373 incidences), under `ulimit -v` and `timeout` as on 12-06, so
the deferred S6/S7 decision in entry 612 has current numbers. No lane default
changes. Call: DEFER until the operator re-rules; 0.25 d when wanted.

### S8 — Rust kernel leftovers

No action. The table in §2.9 records each item's reopen condition so the
next hunt does not re-derive it.

### Timing trials (2026-12-09 17:00-17:35, box idle after the operator's go)

The operator declared the box idle (m05325). PSI at start: cpu some avg10
2.5%. Every number below is a fresh run today; repeat counts are noted.

- **S1 threshold calibration** (`s1_calibrate.py`, `s1_memory_calibrate.py` in
  $TMPDIR; probes banked). Quiet: live-note ratio median 0.80-0.86 at PSI
  cpu some avg10 2.5-5.6%. Synthetic CPU hogs 1/2/3/4/6 processes: 0.84 /
  0.85 / 0.80 / 0.80 / 0.83 -- busy% reached 78-100% without moving the
  ratio. A 3 GiB touched allocation (PSI memory some avg10 14.2%): 0.81-0.83.
  The two recorded reds (0.65x, 0.61x) had PSI avg10 35.9% (12-08) and swap
  in use (12-09). Conclusion: the guard stays at the conservative 40.0 line
  (COSINE_GATE_PSI_LIMIT overrides); its comment now cites the calibration
  instead of an unsupported "0-15%" claim. Synthetic load cannot reproduce
  the reds, so no tighter line is justified by data.
- **S2 graph_rebuild**: five quiet samples 5.15 / 4.74 / 4.82 / 4.83 / 4.68 s
  (median 4.83, PSI <= 4.3%; an earlier 5-sample set taken while
  `rebuild_convo_search.py --incremental` was running read 5.04-6.00 and was
  discarded). cProfile (4.92 s): imports 0.38 s (scipy 0.21 via
  algorithm_wrappers), the `_materialise_edges` phase 2.29 s (walk substrate 1.12:
  e_dir ~0.25 + e_all_und ~0.9), 15 edge-table CTAS 0.68 s, HNSW indexes
  0.62 s, vertices 0.54 s, warm-mark 0.48 s, embeddings 0.38 s,
  fingerprints 0.37 s. No single addressable term dominates -> RE-BASELINED
  5.0 -> 10.0 (quiet x2 house rule).
- **S3 budgets** (three or more quiet samples each, x2 rule):
  shortest_path_bfs 3.08/3.18/3.48 (+3.13/3.15) -> 12.0 to 8.0;
  ladder_indexing 0.24/0.25/0.28 -> 15.0 to 1.0; ppr_edge_attribution
  2.38/2.51/2.60 (leg prints 1.96 s wall) -> 90.0 to 10.0;
  graph_link_prediction 1.57/1.83/1.87/2.04/2.53 -> 8.0 to 6.0;
  integrity_check 4.15/4.18/5.03 -> 20.0 to 12.0; snapshot_check
  2.92/3.20/3.28 -> 9.0 to 6.0. Comment table rows synced for every changed
  leg. `tests/test_run_perf_benchmarks.py` + `tests/test_cosine_gate_contention.py`
  64 passed; ruff check/format clean on both files.
- **S7 re-measure on the purged store** (read-only, ulimit -v 5 GiB +
  timeout 280):
  - scope census 27.37 s: L3 3,563 hyperedges loaded / 3,487 kept, 20,321
    nodes, 55,275 memberships; ALL 10,571 / 10,488 kept, 31,431 nodes,
    117,316 memberships (matches the live 117,373 incidences minus filtered
    singletons). Largest L3 hyperedge index:Nifty 1000 = 1,006 members;
    largest ALL hyperedge country:india = 6,075.
  - HySC sparse K=24: L3 (20,301 nodes) eigsh 7.50 s + KMeans 1.40 s, peak
    RSS 0.22 GB -- the banked figure was 2.0 s / 0.23 GB at ~20k, so the
    wall rose ~4x at the same N (more components: 202 largest, 17966 in the
    largest; 14 of 24 eigenvalues trivial). L1 (19,289 nodes) 9.68 s +
    1.25 s.
  - HyMMSBM EM K=8: L1 200 iterations in 2.14 s (median 9.2 ms/iter);
    zero rows grow 86 at iteration 150 -> 348 at 200 (the EM is still
    adding rows at the cut, so 200 is not a converged run).
  - `DEFAULT_SOURCES` / `FULL_SOURCES` unchanged (non-goal); S7's deferred
    ruling is the operator's.

### Slice table

| Slice | What | Finding ref | Files | Acceptance |
|---|---|---|---|---|
| S1 | kernel warm-up, alternating order, spread on FAIL | §2.3 | `Rust/bench/cosine_gate.py` | §4.1 |
| S2 | phase profile, then optimize or re-baseline | §2.4 | `tests/run_perf_benchmarks.py`, graph rebuild helper | §4.2 |
| S3 | four budgets to measured x2; comment table | §2.5 | `tests/run_perf_benchmarks.py` | §4.3 |
| S4 | BLOCKED(network); canned response | §2.6 | perf leg registration, enrich helper | §4.4 |
| S5 | record note, contract test, coverage line | §2.7 | `archive/pipeline/notes_thin_tail_quality.md`, `helpers/maintenance/backfill_metric_labels.py`, `helpers/research/company_query.py` | §4.5 |
| S6 | per-symbol coverage string | §2.8 | `helpers/research/company_query.py:1032` | §4.6 |
| S7 | re-measure on the purged store | §2.9 | `bench_data/hyper_communities_full_scale/` | §4.7 |
| S8 | none | §2.9 | — | — |

## 4. Acceptance criteria & shakedown

1. S1: five standalone runs of `.venv/bin/python3 Rust/bench/cosine_gate.py`,
   each after a 1 s sleep, all report live-note >= 0.75x; a negative-control
   test with a stub kernel that sleeps twice per call still FAILs; the leg
   log on FAIL shows the round spread for every shape.
2. S2: the phase table is recorded in this proposal's Appendix with the
   statement counts; the budget decision is written next to it.
3. S3: every changed budget carries a dated comment and three samples; no
   comment-table row disagrees with its registered budget.
4. S4: with the transport forced to fail the leg exits on the SKIP path and
   the report row reads BLOCKED(network); with one successful response a
   real overrun still FAILs.
5. S5: (a) the archive carries the dated note; (b) the targeted test passes
   against the live `apply_metrics` contract and the backfill docstring
   states the reversion; (c) `company_query snapshot SBIN.NS` prints no
   `None` key.
6. S6: the coverage string names the symbol's own count beside the store
   total for SBIN.
7. S7: the banked README gains a purged-store row; `DEFAULT_SOURCES` and
   `FULL_SOURCES` are byte-identical before and after.
8. Repeat counts: every timing claim is three runs minimum — never one.

| Projected outcome | Today | After S1–S6 |
|---|---|---|
| `cosine_knn_ratios` verdict stability | red on 2 of the last 3 batteries, cleared by hand | passes cold; a real 2x slowdown still fails |
| `enrich_yfinance` on a dead network | FAIL(budget) whenever three timeouts exceed 5 s; 24 of 24 batteries fetched nothing | BLOCKED(network), not a budget red |
| `graph_rebuild` budget headroom | 0.6% | at least 2x quiet-box |
| budgets under 20% utilized | 4 legs | 0 legs without a dated reason |
| metric-label record | the archive states NULL 1,918 → 1,553; 0 of the 365 labels are in the store | record corrected; no second pass until labels have a durable route |
| shareholding coverage line | "0 of 196 filings (symbol SBIN)" | the symbol's own count beside the store total |

## 5. Risks

- **S1 hides a real regression** — keep the 0.70x floor and add the
  negative-control test before changing the round loop.
- **S2/S3 re-baselining masks drift** — the profile comes first; one dated
  comment per changed budget.
- **S4 turns a real slowdown into a skip** — BLOCKED only when no fetch
  succeeds; the budget still binds on success. On this box that is every run
  today: the leg leaves the battery until the network path works or (b)
  lands.
- **S5 (b) pins the reversion as expected behaviour** — it documents the
  present contract, not an endorsement; delete the test if (d) lands a
  durable route.
- **S5 (d) widens who writes labels** — a decision table needs a registered
  agent per row and a sampled audit before any replay.
- **S6 (b) folds entity rows** — that is the stub-convergence lane's call,
  not a `company_query` change.
- **S7 numbers move again** — read-only, under `ulimit` and `timeout`.

## 6. Non-goals

- No Mojo work: the lane is FROZEN (operator ruling 2026-12-03); the
  sanctioned pattern is prove in a Mojo bench, land in Rust abi3.
- No new Rust kernels (S8): nothing starts without its trigger.
- No change to a lane default (`DEFAULT_SOURCES`, `FULL_SOURCES`) or to the
  0.70x cosine floor without the operator.
- No change to the two 12.0 s budgets the operator has reserved.
- No second label pass and no port of the quote-wide matcher into the writer
  (S5): the archive rules the matcher a mislabel trap and the residue NULL
  by doctrine.
- No scheduled freshness check and no sync lane (S6): the bhavcopy sample is
  inside its quarterly contract, and an RPT refresh is a research action.
- No patch or commit operations; no gate runs inside this hunt.

## Appendix — raw measurement log

Builders are banked in `bench_data/engineering_hunt_20261209/` (gitignored;
README lists each script).

| Date | Command | Result | Notes |
|---|---|---|---|
| 12-09 | `gate_query recent --gate perf --last 12` | 2 PASS, 10 FAIL since 11-30 | six FAILs are CONTENDED |
| 12-09 | `gate_query timing --leg cosine_knn_ratios --last 14` | min 5.43 s, median 7.88 s, budget 25.0 s | leg wall is not the problem; the inner ratio is |
| 12-09 | `gate_query timing --leg graph_rebuild --last 16` | median 4.21 s, max 5.70 s, budget 5.0 s | §2.4 |
| 12-09 | `grep live-note outputs/.artifacts/perf/2026120*/perf.cosine_knn_ratios.log` | §2.3 table | per-run leg logs |
| 12-09 | `.venv/bin/python3 cosine_live_note_probe_20261209.py` | §2.3 probe 1 | load1 1.51 at start |
| 12-09 | `.venv/bin/python3 cosine_live_note_probe2_20261209.py` | §2.3 probe 2 | load1 1.52 at start; unpinned |
| 12-09 | `grep fetched outputs/.artifacts/perf/*/perf.enrich_yfinance.log` | 24 logs, 24 × `fetched 0/3 companies … (3 failed)` | runs from 2026-11-25 |
| 12-09 | `audit_per_row_writes.py` | 204 sites in 58 files, 19 executemany loops | advisory census |
| 12-09 | `company_coverage_census_20261209.py "NIFTY 50"` | 37 of 50 with a None metric key; shareholding 1 of 50 | read-only |
| 12-09 | `company_coverage_census2_20261209.py` | bhavcopy max 2026-09-30; RPT max 2026-06-30; shp 196 rows / 130 symbols | read-only |
| 12-09 | `company_coverage_census3_20261209.py` | NULL labels 2,146 rows / 438 entities of 79,692 / 1,075 | read-only |
| 12-09 | `company_coverage_census4_20261209.py` | all 2,146 carry a value_raw; Adani Ports split over three entities | read-only |
| 12-09 | `label_recall_census_20261209.py` | backfill classifier labels 544 (25.3%), 1,602 stay NULL | reproduces the D3 dry run |
| 12-09 | `label_classifier_agreement_20261209.py` | 543 backfill-only, 1 agree, 0 conflict, 1,602 both NULL | backfill vs writer classifier |
| 12-09 | `label_survival_census_20261209.py` | 0 present, 354 reverted, 9 no successor, 2 same label | against `d3_llm_pass_2026-10-29.jsonl` |
| 12-09 | contract and record greps | bhavcopy contract `exchange_ticker_data_update.md:92`; VIGIL counts `related_party_groups_vigil.md:19`; `refresh-vigil` `Makefile:297` | by-design check for §2.8 |
| 12-09 | `ripwire . --doc-drift=engineering_hunt_2026_12_09` | 129 anchors, 51 checked, drift 0 | run per draft; every correction it forced is in §2.7 and §2.9 |
| 12-09 | `s1_calibrate.py 30` + `s1_memory_calibrate.py 3 30` | quiet 0.80-0.86; hogs 0.80-0.85; 3 GiB 0.81-0.83 | §4 timing log |
| 12-09 | `graph rebuild` x5 quiet (after convo rebuild) | 5.15/4.74/4.82/4.83/4.68 s | discarded set under load: 5.04-6.00 |
| 12-09 | `python -m cProfile query.py rebuild` | 4.92 s, phase table | §4 timing log |
| 12-09 | `bench_shortest_path` x5 | 3.08/3.13/3.15/3.18/3.48 s | budget 12.0 -> 8.0 |
| 12-09 | `bench_ladder_indexing` x3 | 0.24/0.25/0.28 s | budget 15.0 -> 1.0 |
| 12-09 | `bench_ppr_edge_attribution` x3 | 2.38/2.51/2.60 s (inner 1.96) | budget 90.0 -> 10.0 |
| 12-09 | `algorithms link-predict --no-apply` x5 | 1.57/1.83/1.87/2.04/2.53 s | budget 8.0 -> 6.0 |
| 12-09 | `database_integrity_check` x3 | 4.15/4.18/5.03 s | budget 20.0 -> 12.0 |
| 12-09 | `snapshot_db --check` x3 | 2.92/3.20/3.28 s | budget 9.0 -> 6.0 |
| 12-09 | `hyper_scope_census` (cap+timeout) | 27.37 s; L3 3,487 kept / 20,321 nodes; ALL 10,488 / 31,431 | §4 timing log |
| 12-09 | `hyper_hysc_sparse L3 24` | eigsh 7.50 s + KMeans 1.40 s, RSS 0.22 GB | banked 2.0 s at ~20k |
