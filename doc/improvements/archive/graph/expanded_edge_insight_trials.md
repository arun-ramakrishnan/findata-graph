---
title: "Expanded-edge insight trials — measure what the new company edges actually unlock"
status: executed
filed: "2026-12-06"
executed: "2026-12-06"
completed_md: "611"
area: "graph"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Expanded-edge insight trials — measure what the new company edges actually unlock

**Date:** 2026-12-06 · **Status:** PROPOSED (all slices are trials; none applied) ·
**Area:** `helpers/graph/`, `helpers/maintenance/`, `doc/local/evaluations/`

## 1. Motivation

The last six weeks expanded the company edge vocabulary substantially — typed
RPT roles (`associate_of`, `promoted_by`, `controlled_by_kmp`, schema v19,
`graph_reality_refresh_valid_from_durability` #607), demerger family expansion
(#604/#605-era arcs; `git log` fa394529d, aee346e3f), ticker/exchange venue and
index-constituent edges, and full-universe centrality defaults (D21, #609).
The store now carries **106,639** dyadic edges and **4,149 / 66,838** star rows
over 15 families (`doc/design/db_schema.md:15-19`, live census 2026-12-05).

What has *not* been measured is whether those new edges change any answer.
The doctrine is explicit: "the trigger-gated algorithm shelf ... wire when a
named consumer asks" (`hypergraph-next`), and the adoption assessment's own
verdict is that **adoption is a consumer problem, not a storage problem**
(`doc/local/evaluations/polyadic_adoption_assessment.md:17-19`). The last
PxR-style attribution run found `same_group` was the single largest
disruptor of a seed's ranking (Jaccard μ 0.470, rank displacement μ 0.402,
`doc/improvements/archive/graph/graph_kernels_ppr_lane.md:186-193`) — strong
evidence that *relationship-family composition is signal*, but that run
predates the new edge types.

This proposal is a **trial arc**: six independently landable, report-first
slices that measure the incremental value of each new edge family before any
consumer is wired or any role vocabulary is minted. Every slice has a
pre-declared NO-GO rule. Nothing here changes query-visible semantics until
its trial is green and a follow-on arc is filed.

## 2. Evidence (measured 2026-12-06 unless dated, this box)

| Configuration | Result | Verdict |
|---|---|---|
| Live store | entities 32,235; `graph_edges` 106,639 (18/20 types); `hyper_edges` 4,149 / `hyper_incidences` 66,838 (15 families) | expansion is real — `doc/design/db_schema.md:15-19` |
| PPR edge attribution (first run, 2026-11-14) | `same_group` ablation Jaccard μ **0.470**, rank displacement μ **0.402**; `subsidiary_of` next (0.832); `customer_of`/`acquired`/`jv_with` near-inert (≥0.955) | family composition is signal; **NOT yet re-run on the new types** |
| Star degeneracy (2026-12-03) | `event` 723 of 732 hyperedges are k=2; only **9** k≥3; `jv` **12/12** at k=2; 87 single-member + 844 two-member hyperedges overall | the n-ary frontier is thin exactly where deals matter — `polyadic_adoption_assessment.md:34-36,55,62` |
| `group` role vocabulary (2026-12-04) | **14,969** free-text role values; `fellow subsidiary` 4,397 vs `fellow subsidary` 151 vs `fellow subisidary` 26; canonical tokens only `promoter` 205, `holder` 82, `parent` 71 | largest family unassayable as a role dimension — `polyadic_adoption_and_identity.md:42-50` |
| S7 typed RPT roles (2026-12-05) | 356,473 rows over 4,925 texts → 18 `RPT_ROLES`; associates and KMP-controlled entities leave the `group` family | clean coalition source now exists — `graph_reality_refresh_valid_from_durability.md`, memory `hypergraph-next` |
| Promoter source law | public XBRL **masks** `PermanentAccountNumberOfShareholder` and `TypeOfPromoterShareholding` (all `******`); promoter membership aggregated only — "member-level `promoter_of` edges are NOT derivable from this feed" | **B3 of the assessment must be re-scoped** to available sources — `helpers/maintenance/shareholding_sync.py:8-17` |
| Event participant store | `event_participants` already exists with FK + per-(event,participant,role) PK; `EVENT_ROLE_BY_TYPE` shared with `derive_hyperedges`; source `events` carries only `entity` + `counterparty_entity` → **zero k≥3** | **C1 of the assessment must be re-scoped** from "promote a payload" to "author k≥3 sets" — `helpers/graph/derive_event_participants.py:2-30` |
| Full-universe community lane (2026-12-05) | hy-MMSBM **601 s timeout** at L1, unfinished at 14 min; `hyper_communities` full scale killed; even `--n-iter 1` timed out at 600 s | "needs algorithm work" — `graph_reality_refresh_valid_from_durability.md:480`, `:568` |
| Full-universe centralities/core (2026-12-06) | centralities 93 s rc0 (20,301 nodes; 2,335 off largest component); core-periphery 305 s / fit 303.7 s; top-coreness Tata Technologies 1.0000 | feasible, now default `FULL_SOURCES` — `graph_reality_s9_closeout.md:47-51` |
| Live scale watch (2026-12-06) | `h_incidence` 65,997 (max 6,075 all / **1,006 lane scope**, WARN ≥1,000); clique tax 28,885,942; `v_node` 34,620 / 50,000 (69%); `e_all_und` 256,244 (0.26 of T1); edge-touched n 33,535 > cap 6,000 (5.6×, exact all-roots served) | lane-scope max just crossed WARN; no capacity wall yet — `graph_scale_watch.py --check` output |
| Gate health | 8 of last 12 qa runs failed (5148, 5129, 5110, 5053, 5046, 5035, 5023, 5011 — types/pytest/integrity/schema); perf gate no PASS since run 5018; runs 5030/5060/5083 CONTENDED (box load 4.2–5.3 on 4 cores, every FAIL row under budget) | trials are report-only; wiring needs an idle box and a green gate — `gate_query failures --recent 12`, scaling register §4 |

What is ruled out, **measured, do not re-audit**:

- **Clique expansion is not an option.** ΣC(m,2) = 28.9M dyads (8.4× the
  louvain-OOM anchor); `country/india` alone is a 6,016-member star. Store
  expansion must stay star-native (`polyadic_adoption_assessment.md:142-163`).
- **Motif census stays rejected** (1,258,775 triples, definitional zeros in
  partition families). Reopen only on a deduplicated `edition by (period,filer)`
  panel (`hypergraph-next`, `algorithms-sweep-2026-11`).
- **D21 is settled**: analysis runs at full stock-universe scale; holding a
  vault note is an attribute, never a scope criterion. No trial may re-introduce
  a vault-only filter.
- **The new edges are not yet in any ablation cohort.** `ppr_edge_attribution.py`
  covers the 8 relational types only; first run's `customer_of`/`acquired`/
  `jv_with` near-inert result says nothing about the S7 role types, demerger,
  `listed_in`, or `home_country`.

## 3. Design

Six trial slices, all report-first. Order matters only in that T2/T3 decide
whether a writer is ever filed; T4 and T5/T6 are independent. A green trial
does **not** authorize wiring — it authorizes a follow-on proposal with its
own eval gate.

### T1 — Re-run PPR edge attribution over the new vocabulary (small)

Extend `helpers/graph/ppr_edge_attribution.py`'s leave-one-type-out cohort from
the 8 relational types to include the three S7 RPT role types, `demerger`,
`listed_in`, and `home_country`. Report per-type top-k Jaccard, rank
displacement, score L-∞ shift and self-mass delta, with the same cohort size,
α and seed as the first run (α 0.85, k 10, cohort 20, 8.95 s) so the comparison
is valid. The batch PPR kernel is 16.7 ms/seed, so the added types cost seconds,
not minutes.

*Alternatives.* (a) Compute a fresh centrality set — lost: the question is
*attribution*, already owned by this harness; a new metric answers a different
question. (b) Add the types to the default projection permanently — lost: that
is a wiring decision the trial must earn.

**NO-GO rule:** if every added type is near-inert (Jaccard ≥0.955 and rank
displacement <0.05 on ≥18/20 seeds), record "new edges carry no incremental
PPR signal" and do not file a consumer arc for them.

### T2 — Promoter-coalition sets from *available* sources (medium)

**Re-scoped from assessment B3.** The masked public XBRL cannot yield
member-level `promoter_of` edges (`shareholding_sync.py:8-17`), so the trial
builds *candidate coalitions* from what the store actually has:

1. S7 typed-role edges (`promoted_by`, `controlled_by_kmp`, `associate_of`) on
   company endpoints;
2. `same_group` edges minted from shared bodies-corporate holders ≥10%
   (`shareholding_sync.py:16-19`);
3. the `group` hyperedge family's `promoter group` role text (1,185 values,
   2026-12-04 census);
4. `entity_identity.fold_registry` to collapse alias variants before set
   formation (the co-supply lane's by-product law).

For each company, union the 1-hop sources into a candidate set, record its
size/k distribution, and measure overlap with the existing `group` family by
Jaccard. Report-only; **no hyperedge family is minted in this slice**.

*Alternatives.* (a) Use XBRL `TypeOfPromoterShareholding` — dead (masked).
(b) Mint `promoter_coalition` as a 16th family directly — lost: the co-supply
lane showed top ranks can be identity duplicates until folds are applied, and
we have not measured whether these sets are just the `group` family renamed.

**NO-GO rule:** if ≥80% of candidate sets reproduce an existing `group:vigil:rpt:*`
set at Jaccard ≥0.9, record "coalition is already captured by `group`" and stop.
This closes the assessment's B3 without adding a family.

### T3 — Authoring k≥3 event/JV sets (medium)

**Re-scoped from assessment C1.** The `event_participants` store and shared
`EVENT_ROLE_BY_TYPE` already exist; the blocker is that `events` has only two
endpoint columns, giving zero k≥3. The trial groups existing `jv_with` /
`acquired` dyads **by shared `source_ref`** into candidate participant sets
(the Jio Financial–BlackRock–Allianz fragment is exactly this shape —
`hyper_graph_assessment.md:76-78`), checks how many reach k≥3 after alias
folds, and compares against `event_participants` rows already present. Report
the candidate CSV plus a 10-row human-readable spot-check; no writer is added.

*Alternatives.* (a) Read `events.properties.participants` only — dead: that
payload is the n-ary prose extractor's field and the speaker→event join is a
documented dead end (0/1,477 events join, 14/461 substring rescue —
`derive_event_participants.py:24-29`). (b) Clique-expand the dyads into a new
dyad edge type — dead by the clique-tax law.

**NO-GO rule:** if fewer than 20 candidate sets reach k≥3 on live data, record
"event n-ary mass insufficient to warrant a writer" and close C1.

### T4 — `group` role-vocabulary census and typo-fold map (medium)

Land the read-only `helpers/maintenance/hyper_role_census.py` left deferred by
`polyadic_adoption_and_identity` S5, with per-family role coverage and a
`group`-specific value-frequency table. Derive a proposed canonical map by
typo-fold + token rules from the 14,969 values (the three `fellow subsid*`
spellings alone are 4,574 rows). Report coverage before/after and the residual
long tail; print the map for operator ruling. **No canonical mapping is applied
to the store** — a role change is query-visible, so it needs its own proposal
with an eval gate.

*Alternatives.* (a) Hand-write the map — lost: 14,969 values with a long tail
is not a hand job. (b) Normalize by exact string equality only — lost: misses
the 151/26 typo variants that the census is designed to expose.

**NO-GO rule:** none — the census is the deliverable; "no stable canonical set
emerges" is a valid result and is recorded.

### T5 — Full-universe community feasibility mitigations (medium)

Attack the 601 s hy-MMSBM timeout with a report-only parameter/structure sweep,
not a new algorithm: (a) `n_iter=1` (already known to time out at 600 s —
include only as the control), (b) pre-splitting the giant `country/india`-class
edge by listing venue, (c) capping incidence at the `hyper_spectral.k2_cap`
shape, (d) reducing K, (e) scope L1 vs L3. Measure wall time and membership
quality where available; the EM-collapse diagnostic on the size-850 India edge
is the known failure mode (`hyper_communities.py:26-30`).

*Alternatives.* (a) Install more ML deps — lost: sklearn 1.9.1 already landed
(#549); the timeout is algorithmic, not a missing import. (b) Make full-universe
communities the default on a guess — lost: D18(a) requires a measured win.

**NO-GO rule:** if no configuration finishes within a 600 s budget, record
"full-universe overlapping communities infeasible at current scale" and keep
the bounded 4-family default permanently.

### T6 — Centrality re-stamp and lane-budget trials (small)

Two measurements on the hot maintenance path:

1. **Conditional re-stamp.** S10 added an exit re-stamp whenever a rebuild ran
   with no stamp following (`maint.py`, #607 §S10). Measure how often a plain
   `maint --full` actually drops `v_centrality_*` and whether a read-only probe
   can distinguish "genuinely stale" from "hyper-only patch" — the 6.0 → 12–14.5 s
   stamp leg fired 15× and was never sped up. Report-only; no `maint.py` change.
2. **Lane-scope max recheck.** Live `graph_scale_watch` now WARNs at 1,006
   lane-scope hyperedge size (threshold 1,000; all families 6,075). Re-run the
   lane budgets with the widened `FULL_SOURCES` defaults and report whether any
   operator (spectral/community lanes build up to `max_k`) actually breaches.

**NO-GO rule:** if the re-stamp probe cannot read the cache positively, record
the limitation — S10 already learned that "unreadable" must not be treated as
"not missing", and a false green is worse than a reported failure.

## 4. Acceptance criteria & shakedown

1. Every slice exits 0 with a report path under `bench_data/expanded_edge_trials/`;
   all raw commands and outputs land in that directory (canonical, gitignored).
2. Zero writes to `memory/research*.duckdb`, `graph_analytics`, or `events` from
   any trial; `git status` and a `snapshot-check` before/after show no store drift.
3. Every NO-GO rule above is answered explicitly in the outcome log — an empty
   or partial result is itself a recorded verdict, never silence.
4. Timing-shaped results (T1, T5, T6) run at least **twice**; a single wall time
   is not a measurement. Because the perf gate is CONTENDED, record box load
   alongside each run and do not compare across different load bands.
5. **Eval-gate bullet (mandatory for the follow-on, not this trial):** T2's
   coalition sets and T4's role map alter query-visible set membership/roles.
   When a follow-on arc applies either, run
   `helpers/misc/ontology_eval_gate.py` over the frozen question set between
   dry-run and canonical apply — zero regressions, no undeclared changes,
   declared improvements materialize (`ontology_governance S2`).

| Projected outcome | Today | After (best case) |
|---|---|---|
| New-edge PPR signal | unmeasured (8-type cohort only) | per-type Jaccard/displacement table; inert types conclusively closed |
| Coalition membership | only `group:vigil:rpt:*` | measured redundancy vs genuinely new sets; B3 closed either way |
| k≥3 event sets | 9 event / 0 jv | count of source_ref-formed candidate sets; C1 closed either way |
| `group` role vocabulary | 14,969 free-text values | reviewed canonical map + residual tail, operator-ruled |
| Full-universe communities | 601 s timeout | feasible config or permanent "infeasible" record |
| Re-stamp / lane budgets | 12–14.5 s, WARN at 1,006 | measured probe verdict + lane-budget recheck |

## 5. Risks

- **Trials drift into writes.** Mitigation: every trial CLI defaults to report-only;
  no `--apply` flag is added in this arc; acceptance criterion 2 is checked before
  and after.
- **Attribution comparison is invalid if the cohort changes.** Mitigation: T1 pins
  α 0.85, k 10, cohort 20, seed and cohort selection to the first run's exact
  values and records them in the Appendix.
- **Coalition sets are identity duplicates in disguise.** Mitigation: T2 applies
  `entity_identity.fold_registry` before set formation and reports folded counts,
  following the co-supply lane's alias-exclusion law.
- **A "feasible" community config is a degenerate one.** Mitigation: T5 reports
  the EM-collapse diagnostic and block-count, not just wall time; the size-850
  giant is the known trap.
- **CONTENDED gate runs contaminate timing verdicts.** Mitigation: record load,
  run twice, and never promote a config on a single timing.

## 6. Non-goals

- No new hyperedge family, no new dyad edge type, no schema migration.
- No writer to `event_participants`, `group`, `graph_analytics`, or `events`.
- No change to `FULL_SOURCES`, lane defaults, `set_view`/`min_k`, or the
  `country`-out-of-default-scope standing rule.
- No frontend / API consumer wiring (assessment A1/A2 are separate arcs; A2
  already landed via `hyper_cli_gate_adoption`).
- No motif census revival, no `hypergraphx[ml]` reinstall, no GPU/OpenCL trial,
  no fuzzy-pushdown revisit — all are closed with named reopen triggers.
- No full gate arc: trials are read-only; the arc gate runs on the operator's go
  after a follow-on applies any trial's outcome.

## Appendix — raw measurement log

| Run | Command / source | Result | Notes |
|---|---|---|---|
| 2026-12-06 | `.venv/bin/python3 helpers/validators/graph_scale_watch.py --check` | `h_incidence` 65,997; max 6,075 all / 1,006 lane scope (WARN); clique tax 28,885,942; `v_node` 34,620/50,000; `e_all_und` 256,244; edge-touched 33,535 | live console output, this box |
| 2026-12-06 | `.venv/bin/python3 helpers/misc/gate_query.py failures --recent 12` | 8 of 12 qa runs failed; list in §2 | index warns main has unseen commits |
| 2026-12-06 | `.venv/bin/python3 helpers/research/company_query.py digest SBIN.NS` | 1 typed-key hit; `research=live graph=wire` | consumer leg is live |
| 2026-11-14 | `ppr_edge_attribution` first live run (`bench_data/graph_kernels_ppr/edge_attribution.json`) | `same_group` Jaccard μ 0.470 / displacement 0.402; cohort 20, wall 8.95 s | `graph_kernels_ppr_lane.md:186-193` |
| 2026-12-05 | hyper scope ladder dry runs (`.../hyper_ladder`) | centralities 1→57 s; core 24→405/319 s; communities 7 s→timeout 601 s | `graph_reality_refresh_valid_from_durability.md:568` |
| 2026-12-06 | S2 full-universe measurement | centralities 93 s rc0 (20,301 nodes); core-periphery 305 s fit 303.7 s | `graph_reality_s9_closeout.md:47-51` |
| 2026-12-04 | role / event / jv census | `group` 14,969 roles; `event` 723/732 k=2; `jv` 12/12 k=2 | `polyadic_adoption_and_identity.md:42-50`, `polyadic_adoption_assessment.md:55,62` |
| 2026-09-22 | XBRL field census | PAN + promoter type masked on all public rows | `helpers/maintenance/shareholding_sync.py:8-17` |

*All numbers above were read from the cited files or live commands; none are projected except the explicit "After (best case)" column. Trial outputs will be appended here as they land.*
