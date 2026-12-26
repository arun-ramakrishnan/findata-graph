---
title: "Quote-dated signal follow-up — cluster-robust replication, falsification, and frozen out-of-sample confirmation"
status: deferred
filed: "2026-12-26"
executed: "2026-12-27"
completed_md: "625"
area: "helpers/research/quote_event_study.py"
slices:
  - id: Q1
    title: "Deduplicated entity-clustered replication of the 13-week quote signal"
    status: executed
    executed: "2026-12-27"
  - id: Q2
    title: "Falsification: pre-event placebo windows, concentration, and coverage audit"
    status: executed
    executed: "2026-12-27"
  - id: Q3
    title: "Frozen out-of-sample confirmation with maturity guard"
    status: deferred
    executed: null
  - id: Q4
    title: "Deterministic Q3 confirmation scaffold — frozen manifest hash + read-only maturity guard (no outcome evaluation)"
    status: executed
    executed: "2026-12-27"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Quote-dated signal follow-up — cluster-robust replication, falsification, and frozen out-of-sample confirmation

**Date:** 2026-12-26 · **Status:** DEFERRED — ARCHIVED 2026-12-27
(Q1/Q2 NO-GO; Q3 deferred; Q4 scaffold executed) · completed.md #625 ·
**Area:** `helpers/research/quote_event_study.py`,
`tests/test_quote_event_study.py`,
`doc/local/evaluations/quote_dating_event_study_report.md`

**Follows:** `company_analysis_algos_2026_12_26` archived as
`doc/improvements/archive/data/company_analysis_algos_2026_12_26.md`
(completed.md #624). Its pre-registered S5 quote-dated event study
found a report-only signal but explicitly required a follow-up proposal
before any consumer or served metric.

## 1. Motivation

The archived S5 trial was report-only and its own limitations make the
13-week result too fragile to adopt as-is:

- 7,601 dated quote rows collapse to only **1,175 distinct
  `(entity, valid_from)` clusters**, with up to **43 quote rows** on one
  entity/date; treating rows as independent events inflates precision
  and understates uncertainty.
- The primary 13-week sector-abnormal median is **+0.0046** with a
  seeded 90% bootstrap CI whose lower bound is only **+0.0002**, while
  the 4-week and 26-week abnormal medians are **negative**
  (`-0.0014`, `-0.0013`) and all raw medians are negative.
- Every dated row has `source_tier = derive` (no cross-tier
  comparison); the typed `quote_kind` strata have **zero**
  price-joinable events; and the survivorship/universe caveat applies
  to every join.
- Under the archived pre-registration this means **report-only, no
  served output**; it does not authorize a metric, API field, or
  `company_query` section.

This proposal tests whether the signal survives clustering and
false-positive controls, then freezes an out-of-sample confirmation.
It still does **not** wire any served surface.

## 2. Evidence (measured 2026-12-26, this box)

| Measure | Result |
|---|---|
| Dated quote rows (`quotes.valid_from` non-null) | 7,601 of 9,319 total; undated 1,718 excluded, never imputed |
| Distinct dated `(entity, valid_from)` pairs | 1,175; max 43 rows per pair |
| Source tiers on dated rows | `derive`: 7,601 (all); no other tier observed |
| 13-week sector-abnormal primary | N=5,148; censored 994; no_px 1,459; median +0.0046; Wilcoxon p=0.0000; 90% CI [+0.0002, +0.0083]; sign p=0.0638 |
| 4-week sector-abnormal | N=5,606; median -0.0014; Wilcoxon p=0.0384; 90% CI [-0.0027, -0.0008]; raw median -0.0114 |
| 26-week sector-abnormal | N=4,205; median -0.0013; Wilcoxon p=0.0043; 90% CI [-0.0070, +0.0045]; raw median -0.0184 |
| `quote_kind` strata | `untyped` 7,017 (usable events); `catch_all` 500 (1 entity, 0 tickered), `sector_commentary` 84 (8 entities, 0 tickered) — typed strata have 0 price-joinable events |
| `speaker_role` at 13w (descriptive) | `executive` N=3,175, median abnormal +0.0024; `other_or_missing` N=1,973, median +0.0117 |

The 13-week CI barely excludes zero, with sign consistency absent across
horizons and strong row clustering; the primary next step is
cluster-robust replication and falsification, not adoption. S5's full
tables and survivorship caveat live in
`doc/local/evaluations/quote_dating_event_study_report.md`.

## 3. Design

Pre-register the follow-up rules in a new
`doc/local/evaluations/quote_dating_followup_prereg.md` before executing
Q1/Q2; keep all work report-only and read-only over existing stores.

### Q1 — Deduplicated entity-clustered replication

- Build the primary event set on distinct `(entity, valid_from)` pairs
  (collapse duplicate quote rows at the same entity/date; retain a
  per-cluster quote count for disclosure), and report full-row vs
  deduplicated results side by side at 4/13/26 weeks.
- Add entity-clustered uncertainty: seed-42 entity-block bootstrap
  90% CI for the median abnormal return and entity-level permutation /
  cluster-robust p-value (reuse the existing seeded `_significance`
  conventions where applicable; pure Python/numpy/scipy, no new
  dependency).
- **Pass condition for Q1:** deduplicated 13-week median
  sector-abnormal return > 0 with the entity-clustered 90% CI lower
  bound > 0 and entity-level p < 0.05.
- **Completion note (2026-12-27):** pre-registered in
  `doc/local/evaluations/quote_dating_followup_prereg.md`; report
  `doc/local/evaluations/quote_dating_followup_report.md`. 7,601 dated
  rows collapsed to 1,175 clusters (6,426 duplicates; max 43/pair,
  mean 6.469); dedup 13w N=843, median abnormal +0.0066, entity-cluster
  90% CI `[-0.0034, +0.0158]`, entity sign-flip p 0.1416 (full-row 13w
  N=5,148 median +0.0046, row CI `[+0.0002, +0.0083]`, but entity CI
  `[-0.0075, +0.0185]`, p 0.5527). 4w/26w dedup medians negative
  (`-0.0005`, `-0.0013`); Q1 **FAIL** on the entity-clustered bar.
  Script/CLI `helpers/research/quote_event_study.py followup`; 9 tests
  pass (dedup, clustered bootstrap/permutation, placebo guard, LOEO/top,
  coverage audit). No served change.

### Q2 — Falsification and coverage audit

- Pre-event placebo windows at `valid_from - 4w` and `valid_from - 13w`
  (same strictly-after-bar entry rule), plus leave-one-entity-out and
  top-contributor concentration diagnostics; report whether a single
  entity/date cluster drives the median or sign.
- Audit the typed `catch_all`/`sector_commentary` entities against the
  existing `exchange_listings` / alias maps to explain their zero
  ticker coverage; no new ingestion or scraping.
- **Pass condition for Q2:** neither placebo window shows a same-sign
  significant abnormal return (pre-registered 90% CI excludes 0), and
  dropping any single entity does not flip the Q1 13-week median sign;
  if either fails, stop before Q3 and record a NO-GO.
- **Completion note (2026-12-27):** both pre-event placebos fail:
  `valid_from-4w` h=4 N=924 median +0.0087, entity CI `[+0.0018,
  +0.0166]`, entity p 0.0086; `valid_from-13w` h=13 N=918 median
  +0.0154, entity CI `[+0.0026, +0.0250]`, entity p 0.0357 — positive
  same-sign significant pre-event abnormal returns. LOEO passes
  (531 entities, range `[+0.0058, +0.0073]`, 0 flips; max single-entity
  share 0.0071). Typed coverage audit: `catch_all` 500 rows on
  `Quotes` (super_sector, 45 clusters) and 8 `sector_commentary` sector
  entities (84 rows, 11 clusters) are category nodes with 0 ticker/CIN,
  0 identifiers, 0 ISIN/name `exchange_listings` matches, 0 resolution
  rows — structurally unpriceable. Q2 **FAIL**; NO-GO before Q3.

### Q3 — Frozen out-of-sample confirmation

- Freeze a manifest at cutoff `2026-12-26T22:00:00+00:00` containing the
  quote-row selection rule, IDs/dates hash, strict-after-bar return
  formula, and pre-registered thresholds. Evaluate only quotes with
  `valid_from > cutoff` whose 13-week window has matured (no peeking or
  interim re-runs before maturity).
- Reuse the pre-registered decision rule (`N >= 30`, median abnormal
  > 0, p < 0.05, 90% CI lower > 0) on the frozen cohort under the Q1
  deduplication/entity-clustered method; a `--require-matured 30`-style
  guard exits 3 while insufficient matured events exist.
- Even if Q3 passes, this proposal only produces a report; any served
  output requires a separate adoption proposal and (if query-visible
  semantics change) the `ontology_eval_gate.py` gate.
- **Not executed (2026-12-27):** Q1 and Q2 failed; per the
  pre-registration's stop rule, Q3 was not started (no out-of-sample
  look). Slice deferred; a new pre-registration/proposal is needed to
  pursue the leakage/mechanism question.

### Q4 — deterministic Q3 confirmation scaffold (executed 2026-12-27)

- **Scope:** implement only the deterministic, outcome-blind scaffold
  needed ahead of Q3 maturity — no forward returns are computed or shown
  by this slice, and Q3 remains deferred.
- **Manifest:** `helpers/research/quote_event_study.py manifest` writes
  a write-once canonical JSON manifest at
  `bench_data/alpha_research/quote_dated_followup_manifest.json`:
  cutoff `2026-12-26T22:00:00+00:00`; baseline all-quote snapshot
  `rows=9,319`, `max_quote_id=104,202`, IDs/dates SHA256
  `8444d000cd6e29402d46b3410f910ed5ab79322424c8f1c9d8c55aa64ad180c0`;
  selection rule `id > 104202 AND valid_from > 2026-12-26` with
  `(entity, valid_from)` dedup; frozen strict-after-bar formula and
  thresholds (`N>=30`, median >0, entity CI90 lower >0, entity p<0.05,
  seed 42, 2000/10000 resamples). File SHA256
  `c8d9d9684832dfac17ef5d65b8df044cb84c0a9b6c48488b7979d9ee2744b6c4`;
  existing manifest is never overwritten by later ingestion.
- **Guard:** `confirm --require-matured 30` re-hashes the baseline
  (`id <= 104202`) and counts matured 13w out-of-sample clusters using
  only bar availability (no returns). Live 2026-12-27: baseline hash OK,
  cohort `rows=0`, `clusters=0`, `matured_13w=0`, required 30 → **exit
  3**, no outcome evaluation. If ≥30 matured, the guard would exit 0 and
  print that outcome evaluation is intentionally not implemented in the
  deferred scaffold.
- **Acceptance:** deterministic manifest bytes/digest on repeated build;
  write-once refusal to overwrite; baseline tamper fails closed; guard
  returns exit 3 below threshold and exit 0 once a synthetic fixture
  reaches it; no return values emitted. Tests:
  `tests/test_quote_event_study.py` — 11 passed.

## 4. Acceptance criteria & shakedown

1. Q1 report/CLI executes read-only and pins: 7,601 dated rows → 1,175
   distinct entity/date clusters (max 43 rows/pair), full-row vs
   deduplicated medians, entity-clustered 90% CI, and entity-level
   p-value at all three horizons.
2. Q2 report includes both pre-event placebo windows, leave-one-entity-
   out/concentration diagnostics, and the typed-strata coverage audit;
   the pass/fail rule is explicit and reproducible.
3. Q3 has a frozen manifest/hash, a maturity guard that exits 3 before
   `N >= 30` matured out-of-sample events, and no early evaluation.
4. Tests: `tests/test_quote_event_study.py` extended with pure-fixture
   checks for duplicate-cluster collapse, entity-cluster bootstrap/
   permutation determinism, placebo entry strictly after placebo date,
   top-contributor diagnostics, and maturity guard exit code; targeted
   pytest green, ruff and md-lint clean.
5. Report-only: no `company_query`, API, served metric, or gate change;
   no query-visible semantics change in this proposal (the ontology
   eval-gate bullet applies only if a later adoption proposal adds one).
6. Q4 scaffold: deterministic write-once manifest hash, baseline tamper
   fail-closed, and `confirm --require-matured` exit 3 before threshold
   without evaluating or printing outcomes; covered by 11 targeted tests.

## 5. Risks

- **Clustering false positive** — 7,601 rows over 1,175 entity/date
  clusters; mitigation: Q1 requires entity-clustered CI/p and dedup
  median to pass, not row-level p.
- **Lookahead / pre-trend / news leakage** — `valid_from` is printed
  issue date, not necessarily public timestamp; mitigation: strict
  first-bar-after entry for every event/peer and Q2 pre-event placebo
  windows; stop if placebos show the same-sign effect.
- **Low power / waiting period** — out-of-sample 13-week events need
  calendar time; mitigation: frozen manifest, maturity guard exit 3,
  no peeking; report can be deferred without changing thresholds.
- **Survivorship and coverage bias** — missing/delisted tickers and
  zero-joinable typed `quote_kind` strata; mitigation: keep the
  `SURVIVORSHIP_CAVEAT` on every report header and audit coverage in
  Q2; never impute or silently drop.
- **Multiple testing / concentration** — several horizons and
  descriptive strata; mitigation: primary decision remains the
  pre-registered 13-week clustered endpoint, all secondary tables
  descriptive.

## 6. Non-goals

- No served metric, API route, `company_query` section, alert, or UI
  consumer in this proposal (even if Q3 passes).
- No new data ingestion, scraper, or yfinance/price backfill, and no
  new dependency.
- No re-open of S6 hyper-peer wiring (archived #624 recorded HOLD, 0
  scoreable realized acquired deals; separate trigger).
- No retrospective rewriting of the S5 preregistration or replacement
  of the archived trial record.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-26 | `python3 helpers/research/quote_event_study.py run` | 7,601 dated; 1,718 undated excluded | all source_tier=derive |
| 2026-12-26 | same, 13w row | N=5,148; censored 994; no_px 1,459; median +0.0046; p=0.0000; CI [+0.0002, +0.0083] | pre-registered SIGNAL PRESENT report-only |
| 2026-12-26 | same, 4w/26w rows | abnormal -0.0014 / -0.0013; raw -0.0114 / -0.0184 | mixed horizons |
| 2026-12-26 | SQL quote census | 7,601 dated rows → 1,175 distinct `(entity, valid_from)`; max 43 per pair | motivates Q1 clustering |
| 2026-12-26 | SQL typed-strata census | `catch_all` 500 (1 entity, 0 tickered); `sector_commentary` 84 (8 entities, 0 tickered) | motivates Q2 coverage audit |
| 2026-12-27 | `quote_event_study.py followup` | Q1 dedup 13w N=843 median +0.0066, entity CI [-0.0034,+0.0158], p 0.1416; Q2 placebos both same-sign significant; NO-GO | Q1/Q2 executed, stop before Q3 |
| 2026-12-27 | `quote_event_study.py manifest` | manifest sha256 `c8d9d968…b6c4`; baseline 9,319 rows / max id 104,202 / id-date hash `8444d000…c0` | Q4 write-once scaffold |
| 2026-12-27 | `quote_event_study.py confirm --require-matured 30` | baseline OK; cohort rows 0, clusters 0, matured 0 → exit 3 | no outcomes computed; Q3 remains deferred |
