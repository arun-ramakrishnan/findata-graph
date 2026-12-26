---
title: "Company analysis algorithms: provenance-weighted concentration, rating transitions, sector factors, and a quote-dated event study"
status: executed
filed: "2026-12-26"
executed: "2026-12-26"
completed_md: "624"
area: "helpers/research/company_query.py"
slices:
  - id: S1
    title: "Fix degenerate supplier concentration with provenance/IDF weights"
    status: executed
    executed: "2026-12-26"
  - id: S2
    title: "RPT amount-weighted concentration, group share, and momentum"
    status: executed
    executed: "2026-12-26"
  - id: S3
    title: "Credit-rating ordinal transitions and agency consensus"
    status: executed
    executed: "2026-12-26"
  - id: S4
    title: "Sector-relative fundamental z-scores from company_metrics_ruled"
    status: executed
    executed: "2026-12-26"
  - id: S5
    title: "Quote-dated event study (report-only trial, no production metric)"
    status: executed
    executed: "2026-12-26"
  - id: S6
    title: "IDF-weighted hyper-peer reranking probe vs frozen linkpred snapshot"
    status: executed
    executed: "2026-12-26"
  - id: S7
    title: "Shareholding drift and holder-category HHI (coverage-gated)"
    status: executed
    executed: "2026-12-26"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Company analysis algorithms: provenance-weighted concentration, rating transitions, sector factors, and a quote-dated event study

**Date:** 2026-12-26 · **Status:** EXECUTED · completed.md #624 ·
**Area:** `helpers/research/company_query.py`, `helpers/research/price_join.py`,
`helpers/research/event_study.py`, `helpers/research/linkpred_precision.py`,
`tests/test_company_query*.py`, `doc/reference/company_query.md`

## 1. Motivation

A live sweep of `company_query snapshot` (all 17 sections), the
`sources.duckdb` tables and the graph stores on 2026-12-26 surfaced six
analytical opportunities. Several existing sections expose raw counts or
degenerate metrics while the underlying stores already carry the fields
needed for a defensible signal; one table (`quotes.valid_from`) was dated
on 2026-12-03 (#600) and has no consumer yet.

| # | Idea | Current state (live, 2026-12-26) |
|---|---|---|
| 1 | Provenance-weighted supplier HHI | `graph_edges` has 18,273 `supplier_to` rows, **all `weight=1.0`**; `company_query.py:923-999` computes `as_buyer_hhi = 1/breadth` exactly (SBIN 0.3333@3, HDFCBANK 0.2@5, TCS 0.0147@68, RELIANCE 0.0047@211) — no information beyond the edge count. 18,261/18,273 rows are dated; `source_tier` = external 18,254 / derive 16 / manual 3. |
| 2 | RPT amount-weighted concentration | `sources.rpt_transactions` has 356,473 rows over 744 symbols, period 2025-03-31..2026-06-30, **100% non-null `amount_during_period`**, plus `approved_value`, `outstanding_balance`, `relationship`, `transaction_type`, `counter_party_pan`, `loan_secured`, `loan_interest_rate`; `company_query.py:1106-1137` ranks top counterparties by `count(*)` only and reports only the per-period amount sum. |
| 3 | Credit-rating transitions + agency consensus | `sources.credit_ratings` has 13,746 rows, 326 distinct rating strings, 2,545 ISINs, dates 2014-08-05..2026-09-18; actions Reaffirm 11,177 / Upgrade 1,244 / Other 923 / New 269 / Downgrade 129 / Others 4; `red_flag_reason` negative_outlook 313, data_quality 212, watch_developing 209, default 180, downgrade 129; Verified 13,273 / Not Verified 473. `company_query.py:1194-1215` returns a raw `LIMIT 8` with no dedup or scale (RELIANCE snapshot repeats CRISIL AAA / CARE AAA six times). |
| 4 | Sector-relative fundamental factors | `company_metrics` holds 79,759 rows (consolidated 0/1/null = 33,779 / 29,611 / 16,369; ruled view `company_metrics_ruled` 77,325 rows, grain fixed by #506). `bulk --summary` skips string values such as `"₹885,078 Cr"` / `"9.9%"` (`doc/reference/company_query.md:62-65`), and `signal_sweep.py:72-81` tests only eight edge-count signals — no fundamentals anywhere. |
| 5 | Quote-dated event study | `quotes` has 9,319 rows, **7,601 with `valid_from`** (`date_source=printed_issue_date`, 81.6%; 1,718 undated) since #600, but nothing consumes those dates. `event_study.py` / `price_join.py` already provide the as-of, weekly-bar and 594-missing-ticker survivorship machinery. |
| 6 | IDF-weighted hyper-peer reranking + shareholding drift | `graph_analytics` carries `link_prediction` (10,901 rows) and `hyper_link_prediction` (1,536); `shared_hyperedges` (`company_query.py:896-920`) scores raw shared counts. `sources.shp_filings` has 196 rows over 130 symbols, `shp_holders` 8,612; SBIN/RELIANCE/HDFCBANK/TCS all show 0 filings, so coverage is narrow. |

## 2. Evidence (measured 2026-12-26, this box)

| Measure | Value | Source |
|---|---|---|
| `supplier_to` rows / distinct weights / weighted HHI | 18,273 / {1.0} / exactly `1/breadth` | `memory/research.duckdb` over the wire |
| `rpt_transactions` rows / symbols / dated span | 356,473 / 744 / 2025-03-31..2026-06-30 | `memory/data/sources.duckdb` |
| `credit_ratings` rows / rating strings / ISINs / span | 13,746 / 326 / 2,545 / 2014-08-05..2026-09-18 | `memory/data/sources.duckdb` |
| `company_metrics` rows / ruled rows | 79,759 / 77,325 | `memory/research.duckdb` over the wire |
| `quotes` dated / total | 7,601 / 9,319 (81.6%) | `memory/research.duckdb` over the wire |
| `shp_filings` rows / symbols | 196 / 130 | `memory/data/sources.duckdb` |

**Trial vs direct implementation.** Four slices are deterministic
read-side aggregations over existing stores and need no research trial:
they land as direct implementation slices, each with a before/after
snapshot and unit tests. Two are empirical questions that must not touch
a served surface until measured:

| Slice | Mode | Why |
|---|---|---|
| S1 supplier HHI | **Direct** | Deterministic weighting over already-present `source_tier`; the degenerate baseline is already measured. Run the before/after probe inside the slice. |
| S2 RPT concentration | **Direct** | SQL aggregation over 356k existing rows; no modelling choice beyond the declared ratios. |
| S3 rating transitions | **Direct** | Ordinal mapping table is policy, not prediction; unit tests pin every bucket. |
| S4 sector fundamentals | **Direct for descriptive factors** | Numeric parser + robust z-scores are deterministic. Any *predictive* use is trial-gated and out of scope here. |
| S5 quote dated event study | **Trial only** | Empirical question; report-only under `doc/local/evaluations/`, pre-registered, both visibility modes, no production metric. |
| S6 hyper-peer reranking | **Probe first, wiring gated** | Changes served score semantics; must beat the frozen baseline on `linkpred_precision.py` protocol before any rerank is wired. |
| S7 shareholding drift | **Direct, coverage-gated** | Deterministic deltas/HHI; narrow coverage reported, never silently zero. |

## 3. Design

### S1 — Provenance-weighted supplier concentration (`section_supply_chain`)

Keep the current fields for compatibility; add weighted companions rather
than silently redefining `as_buyer_hhi`:

- `w(edge) = tier_w(source_tier) * idf(supplier)` where `idf = ln(1 + N_buyers / deg_target(supplier))`
  over `supplier_to` edges (tier table declared in code and docs:
  external 1.0, manual 1.0, derive 0.5; every weight stamped by a
  `weighting: "tier_idf_v1"` marker in the section).
- New fields: `as_buyer_hhi_weighted`, `as_buyer_effective_breadth`
  (`1 / HHI_weighted` or `exp(entropy)`), `as_buyer_top1_share`. Keep
  `as_buyer_hhi` raw with a docstring caveat that raw weights are uniform.
- Caveat string unchanged ("chatter-derived mentions, not
  transaction-verified"); weighting is a **proxy** for specificity, not
  audited spend. Cross-reference S2 where amounts exist.
- Acceptance: live probe over SBIN/HDFCBANK/TCS/RELIANCE shows weighted
  HHI differs from `1/breadth` and is monotone-consistent; unit test on a
  synthetic graph pins the formula and tier table; `pytest` for
  `company_query` green.
- **Completion note (2026-12-26):** `section_supply_chain` stamps
  `weighting: "tier_idf_v1"` and adds 6-decimal
  `as_buyer_hhi_weighted`, `as_buyer_effective_breadth`,
  `as_buyer_top1_share`; raw `as_buyer_hhi` unchanged. Live after:
  HDFCBANK 0.203899 vs 0.2 raw, TCS 0.015268 vs 0.0147, RELIANCE 0.004757
  vs 0.0047; SBIN is 0.333333 = 1/3 exactly because all three suppliers
  are external deg-1 (uniform weights — noted in docs, not varied
  degrees). Guard over 10 breadth>1 varied-degree buyers (Reliance,
  Tata Motors PV, Adani Ports, Samvardhana, Siemens, Bosch, Tata Steel,
  Tech Mahindra, DLF, M&M): zero equal `1/breadth` (6dp); all weighted
  HHI ≥ 1/breadth and effective breadth ≤ breadth. Test:
  `test_supply_chain_weighted_hhi_tier_idf` pins formula, tier table and
  single-supplier 1.0.

### S2 — RPT amount-weighted concentration (`section_rpt_summary`)

Extend `rpt_summary` (no new section name; section order stays 17):

- Per period: `amount_total`, `hhi_amount` over counterparties,
  `top1_share`, `effective_counterparties`, `n_counterparties`,
  `relationship_mix` (top 3), `group_related_share` where relationship
  is subsidiary/fellow-subsidiary/wholly-owned/promoter-group.
- Per symbol: `amount_momentum_qoq` (latest period vs previous) and
  `amount_to_revenue` when `company_metrics_ruled` carries `total_revenue`
  for the same period; never guess a period when null.
- Ranking top counterparties by `SUM(amount_during_period)` (not
  `count(*)`), with count alongside.
- Acceptance: snapshot values for SBIN / RELIANCE / HDFCBANK / TCS;
  seeded fixture tests for group-share and momentum math; zero period
  rows still report coverage string.
- **Completion note (2026-12-26):** `section_rpt_summary` adds per-period
  `amount_total`, `n_counterparties`, `hhi_amount`, `top1_share`,
  `effective_counterparties`, `relationship_mix` (top 3 by amount),
  `group_related_share` (tokens: subsidiar / wholly owned / promoter
  group), symbol `amount_momentum_qoq` (fractional) and exact-period
  `amount_to_revenue` (INR unit table crore_inr/crore/cr/million_inr/inr
  /rupees; ambiguity/missing period/unit -> coverage note). Legacy
  `amount_sum`/`counterparties` kept. Top counterparties now rank by
  summed amount with `txns` beside. Live after: SBIN periods
  31-MAR-2026/30-SEP-2025/31-MAR-2025 amount 11.149B/21.921B/8.1535B,
  hhi .2938/.7873/.6448, group share .3426/.0963/.0, momentum -0.4914;
  RELIANCE 4.14263T, hhi .3158, group share .9574, momentum +.3468;
  HDFCBANK amount 122.9883B, hhi .3975, group .957, momentum -.2277;
  TCS 491.6789B, hhi .0526, group .9647, momentum +.3814.
  `amount_to_revenue` is coverage-only live because every
  `total_revenue` ruled period is `TTM` (no same-period match with
  quarter-end dates). Fixture tests pin HHI 5/9, group shares, momentum
  0.5, ratio 1.0, zero-row coverage.

### S3 — Credit-rating transitions and agency consensus (`section_credit_ratings`)

- Canonical ordinal scale module (new `helpers/research/rating_scale.py`
  or equivalent): strip agency prefixes, map long-term ratings to a notch
  scale (AAA > AA+ > AA ... > D), keep short-term (`A1+` etc.) in a
  separate scale, leave unparsed strings in an explicit `unparsed` bucket
  (counted, never guessed).
- Dedup on `(isin, equity_isin, agency, instrument_type, date_of_rating)`;
  per-agency latest rating + date + outlook; consensus: notch range,
  dispersion, latest action mix; 12/24-month Upgrade/Downgrade counts;
  `red_flag_reason` summary and `verify_status` counts.
- Acceptance: RELIANCE snapshot no longer repeats rows; all 326 distinct
  strings land in a notch or `unparsed`; a unit table covers every
  agency-prefix variant and short-term scale; unparsed count reported.
- **Completion note (2026-12-26):** new `helpers/research/rating_scale.py`
  (22-notch long-term AAA..D, separate 9-notch short-term A1+..D, agency
  prefix/descriptor stripping; unparsed reasons missing/not_applicable/
  withdrawn/non_credit_rating/unrecognized_token/no_rating_token) and
  `tests/test_rating_scale.py` (prefix/scale/descriptor table + unparsed
  bucket table). Live census over all 327 distinct `credit_rating` values
  (326 non-null + None): 286 parsed (241 long-term / 45 short-term
  distinct strings), 41 unparsed = 21
  no_rating_token + 13 withdrawn + 3 ESG + 2 not_applicable + 1
  unrecognized_token + 1 missing. `section_credit_ratings` now returns
  `rows_total`/`rows_deduped`, per-agency latest `agencies`,
  `consensus.long_term`/`short_term` + `action_mix`,
  `transitions.12m`/`24m`, `red_flags`, `verify_status`,
  `unparsed_count`/`unparsed_reasons`. Live: RELIANCE 75 raw -> 65 dedup
  rows, 3 agencies (CARE/CRISIL AAA 2026-09-09, ICRA AAA 2026-01-29),
  consensus unanimous AAA, 0 unparsed (previously 8 repeated raw lines);
  SBIN 277 -> 231 rows, 4 agencies all AA+, unanimous, 4 unparsed
  (3 missing + 1 no_rating_token); TCS/HDFCBANK no ISIN-matched rows
  (pre-existing coverage gap).

### S4 — Sector-relative fundamentals (`company_metrics` section)

- Read **only** `company_metrics_ruled`; parse value strings into typed
  numbers: currency (`₹885,078 Cr`), percents (`9.9%`), ranges
  (`6-8%` → low/mid/high, flagged range), plain numerics; unit and period
  kept; consolidated and standalone never mixed in one series.
- Per `(sector, metric_label, consolidated)` compute robust z-scores
  (median/MAD, min group size threshold; below threshold report `n/a`
  with the group size). Expose top deviations and a per-metric value with
  its group median. Descriptive only — no score is presented as alpha.
- Acceptance: unit tests cover all observed string formats and a
  range/null/duplicate-key fixture; SBIN snapshot shows parsed values and
  z-scores with group size; parsing failures counted, not dropped.
- **Completion note (2026-12-26):** new `helpers/research/metric_value.py`
  (`parse_metric_value`: plain/comma numbers, INR/USD currency to base
  units, percent, bps/basis-points, x multiples, GW/MW power, ranges with
  low/mid/high and `is_range`, null/unparsed errors) + `tests/
  test_metric_value.py`; live census over all 43,978 distinct non-null
  `value_raw`: 1,504 percent, 192 range, 2,540 currency, 103 power, 95 bps,
  15 multiple, 39,523 plain, 6 unparsed (3 inverted "year to percent"
  ranges, 3 malformed comma currencies like `₹2,0002,500 crore`).
  `section_company_metrics` reads only `company_metrics_ruled`; rows keep
  `value` (value_num canonical for scalars, mid for ranges), `value_raw`,
  `value_kind`/`is_range`/range bounds/`unit`/`period`/`consolidated`/
  `parse_error`. Peer stats group by `(sector, metric_label, consolidated,
  period, unit)` — period and unit added so periods/scopes/units never
  mix — with per-entity median collapsing duplicate-key rows, robust z =
  `(value - median)/(1.4826*MAD)`, min group 4; below threshold/zero MAD
  report n/a + `sector_group_size`/`sector_group_median`. Meta:
  `_sector_relative`, `_top_deviations`, `_parse_failures`,
  `_parse_failure_reasons`, `_unlabelled`. Live SBIN: Banking 54 peers;
  parsed `market_capitalization` ₹885,078 Cr = 885077.73 crore_inr,
  z 20.1338 group 42 median 34463.99; `paid_up_equity` 923.06 crore_inr
  z 0.0711/N=34 (consolidated 0 FY26Q4), -0.3348/N=21 (cons 1), FY27Q1
  -0.0603/N=35 and -0.3668/N=21; `total_revenue` z 27.6795/N=42 median
  12121.67; `guidance` ranges "12-14%" value 13 mid etc; gross_margin
  zero MAD reports n/a with group 42. Tests: `test_company_metrics_sector_
  relative_parsing` (4-entity fixture z -1.0117, consolidated scopes
  separate, range 6-8, null/unparsed retained and `_parse_failures` 2,
  duplicate-row collapse, top deviations); full targeted pytest green.

### S5 — Quote-dated event study (report-only trial)

- Reuse `price_join.py` weekly bars + `event_study.py` as-of harness;
  events are quotes with `valid_from` (7,601), stratified by source tier
  and quote metadata; forward window from the first weekly bar strictly
  after `valid_from` (structural lookahead guard); raw and
  sector-abnormal forward returns; the 594-missing-ticker survivorship
  caveat on every header.
- Pre-register hypotheses and thresholds in
  `doc/local/evaluations/quote_dating_event_study.md` before the run;
  report both visibility modes if any undated comparison is attempted;
  undated rows stay excluded, never imputed.
- Acceptance: a report-only artifact plus reproducible script under
  `helpers/research/` or bench data; no `company_query` / API / served
  metric change; report states N events, censored events, parameters.
- **Completion note (2026-12-26):** pre-registered in
  `doc/local/evaluations/quote_dating_event_study.md` before the run;
  new `helpers/research/quote_event_study.py` + 4 tests
  (`tests/test_quote_event_study.py`) implement strict-after-entry
  weekly returns and sector-abnormal medians over 7,601 dated quotes
  (1,718 undated excluded; all source_tier=derive). Report:
  `doc/local/evaluations/quote_dating_event_study_report.md` with the
  survivorship caveat on the header: at 13w `N=5,148` (censored 994,
  no_px 1,459), median sector-abnormal `+0.0046`, Wilcoxon `p=0.0000`,
  90% CI `[+0.0002, +0.0083]` -> pre-registered **SIGNAL PRESENT
  (positive)**; 4w/26w abnormal medians `-0.0014`/`-0.0013`, raw
  medians negative, typed quote_kind strata zero price-joinable;
  report-only, no served/API/company_query change, follow-up proposal
  required before any consumer. All seven proposal slices are now
  executed; operator owns proposal archival.

### S6 — IDF-weighted hyper-peer reranking probe (trial before wiring)

- Build candidate scores for `hyper_link_prediction` candidates:
  `Σ_shared 1 / log(1 + |hyperedge|)` and a BM25-saturated variant,
  versus the current raw counts / Jaccard, over the frozen
  `bench_data/alpha_research/linkpred_snapshot.parquet` protocol.
- Score with `helpers/research/linkpred_precision.py` against realized
  `acquired` edges after `computed_at`; pre-register the decision
  threshold; circular pairs excluded as in the existing protocol.
- Acceptance: probe report with precision/AUC table vs baseline and a
  written verdict. Wiring into served `link_prediction` /
  `hyper_link_prediction` is **only** a follow-up slice if the probe
  clears the pre-registered bar.
- **Completion note (2026-12-26):** pre-registered in
  `doc/local/evaluations/hyper_peer_rerank_prereg.md` before the run;
  new `helpers/research/hyper_peer_probe.py` + 7 tests
  (`tests/test_hyper_peer_probe.py`) build and freeze four top-50
  hyper-arm candidate snapshots (raw shared, Jaccard, IDF, directed
  BM25) from 499 prediction-grade hyperedges / 1,573 nodes and score
  them plus the frozen `link_prediction` baseline through the frozen
  protocol at common cutoff `2026-12-26T16:18:21+00:00`. Report:
  `doc/local/evaluations/hyper_peer_rerank_probe.md` — all arms had
  **0 scoreable events** (all 33 dated acquired edges predate the
  cutoff; 25–27 circular, 6–8 no-row), so precision/AUC are undefined
  and the written verdict is **HOLD (underpowered, no wiring)**; no
  served surface changed, report-only. Re-run when ≥10 post-cutoff
  realized deals exist; `--require-events 10` exits 3 while underpowered.

### S7 — Shareholding drift and holder-category HHI (coverage-gated)

- Over consecutive `shp_filings` per symbol: Δ`promoter_pct`,
  Δ`public_pct`; holder-category HHI from the latest `shp_holders`;
  `top_holders_latest` stays. When a symbol has 0 filings the section
  reports that coverage explicitly (same shape as the 2026-12-09 fix in
  `section_shareholding_recent`), never `0%` drift.
- Acceptance: unit fixture with two periods and holders; live check that
  SBIN/RELIANCE/HDFCBANK/TCS show "0 filings" with store total context;
  listed-symbol count 130 noted in the report.
- **Completion note (2026-12-26):** `section_shareholding_recent` gains
  `drift` (consecutive distinct-period deltas; duplicate peer filings
  that disagree mark the period ambiguous and yield a coverage note, never
  a fabricated 0) and `holder_category_hhi` / `holder_category_count`
  over named holders of the latest filing (subtotal/total artifacts and
  zero-stake rows excluded). `shp_filings.symbol` mixes tickers and BSE
  scrip codes, so the lookup unions the ticker stem with the entity's ISIN
  listing symbols from `exchange_listings` (TATAELXSI now sees its NSE
  500408 rows beside BSE TATAELXSI rows). Tests:
  `tests/test_company_query.py::TestSnapshot` (4 new cases: fixture
  two-period, duplicate-period conflict, ISIN alias symbols, single-filing
  note). Live: `snapshot TATAELXSI.NS` shows 4 filing(s), `drift =
  {"from_period_end": "2025-06-30", "to_period_end": "2025-09-30",
  "promoter_delta_pp": -0.01, "public_delta_pp": 0.01}`,
  `holder_category_hhi: 0.7153` (4 categories); ARSSINFRA direct section
  shows `drift.coverage = "single filing period — drift requires two
  periods"` and `holder_category_hhi = 0.8972`; SBIN/RELIANCE/HDFCBANK/TCS
  show "0 filing(s) for symbol … in store (latest 0 shown; store total
  196)" with no `drift` key. Store covers 130 symbols (196 filings; 122
  from BSE RSS with hierarchy artifacts).

## 4. Acceptance criteria & shakedown

1. Each direct slice lands independently with unit tests and a live
   `company_query snapshot <ticker>` before/after sample in its completion
   note; `pytest tests/test_company_query*.py` green.
2. S5 and S6 produce report-only artifacts with pre-registration headers;
   neither touches served output.
3. `doc/reference/company_query.md` updated for every new field/section
   shape; `make md-lint` clean; `doc/improvements/proposals/README.md`
   live list matches this file until archival.
4. No new dependency; `make qa` green once per arc on operator go
   (targeted tests per slice while iterating).
5. Live guard: after S1, no `as_buyer_hhi_weighted` equals
   `1/as_buyer_breadth` for any entity with `breadth > 1` and varied
   supplier degrees (sample of 10 live entities).

## 5. Risks

- **Weighting is a proxy** — tier/IDF weights do not equal spend;
  mitigation: ship weighted fields beside raw breadth, keep the caveat
  string, version the weighting marker, never label as audited.
- **Rating string drift** — 326 distinct strings across agencies and
  vintages; mitigation: explicit unparsed bucket + tests; never coerce an
  unknown string to a notch.
- **Metric grain mixing** — consolidated vs standalone conflicts (3,119
  groups per #602); mitigation: read `company_metrics_ruled` only and
  key every series by `consolidated`.
- **Lookahead / survivorship in S5** — mitigation: bar strictly after
  `valid_from`, undated excluded, survivorship caveat mandatory.
- **Overfitting the rerank in S6** — mitigation: frozen snapshot,
  pre-registered threshold, no peeking at wiring until verdict.
- **Sparse shareholding coverage** — only 130 symbols; mitigation:
  coverage string and no aggregate claims.

## 6. Non-goals

- No new data ingestion (no yfinance, no PAN-resolution pipeline, no new
  filings scraper).
- No served predictive/alpha metric: S5/S6 stay report-only until a
  later proposal clears pre-registration.
- No re-open of the closed adoption shelf in
  `doc/local/evaluations/algorithms_assessment.md:348-367` (#494).
- No new dependency (no sklearn/statsmodels); pure Python + SQL over
  existing DuckDB stores.
- No change to `company_query` resolution order or verbs; only section
  payloads/extensions.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-26 | `company_query snapshot SBIN.NS` / RELIANCE / HDFCBANK / TCS | 17 sections; supplier HHI = 1/breadth; RELIANCE ratings repeated 6× | live wire store |
| 2026-12-26 | `SELECT weight, count(*) FROM graph_edges WHERE edge_type='supplier_to'` | `[(1.0, 18273)]` | research.duckdb |
| 2026-12-26 | `SELECT count(*), count(amount_during_period), count(DISTINCT symbol) FROM rpt_transactions` | 356,473 / 356,473 / 744 | sources.duckdb |
| 2026-12-26 | `SELECT rating_action, count(*) FROM credit_ratings` | Reaffirm 11,177; Upgrade 1,244; Other 923; New 269; Downgrade 129; Others 4 | sources.duckdb |
| 2026-12-26 | `SELECT count(*), count(valid_from) FROM quotes` | 9,319 / 7,601 (`printed_issue_date`) | research.duckdb |
| 2026-12-26 | `SELECT count(*) FROM company_metrics_ruled` | 77,325 vs 79,759 raw | research.duckdb |
| 2026-12-26 | `SELECT count(*), count(DISTINCT symbol) FROM shp_filings` | 196 / 130 | sources.duckdb |
