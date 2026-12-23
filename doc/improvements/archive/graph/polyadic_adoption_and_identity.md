---
title: "Adopt the polyadic layer — consumer wiring, a decidable prediction instrument, and declared row identity"
status: executed
filed: "2026-12-04"
executed: "2026-12-24"
completed_md: "602"
area: "graph"
slices:
  - id: S1
    title: "One shared set filter in the query path — set_view behind a min_k parameter on the hyper API routes"
    status: executed
    executed: "2026-12-04"
  - id: S2
    title: "Incidence mode in the graph view — the frontend consumes the hyper API routes"
    status: executed
    executed: "2026-12-24"
  - id: S3
    title: "Core-periphery as a feature in the peers / neighbors / link-prediction payloads"
    status: executed
    executed: "2026-12-04"
  - id: S4
    title: "A decidable prediction instrument — wire the hyper link-prediction metric into the frozen precision scorer"
    status: executed
    executed: "2026-12-04"
  - id: S5
    title: "Declared row identity and role vocabulary — answer the four Ossie open questions in the record"
    status: executed
    executed: "2026-12-24"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Adopt the polyadic layer — consumer wiring, a decidable prediction instrument, and declared row identity

**Date:** 2026-12-04 · **Status:** EXECUTED (S1, S3, S4 on 2026-12-04; S2, S5 on 2026-12-24) · completed.md #602 ·
**Area:** `app.py` (hyper routes), `frontend/src/views/graph.ts`, `helpers/graph/hyper_arrow.py`, `helpers/graph/query.py`, `helpers/research/linkpred_precision.py`, `helpers/core/sql_attributes.py`, `doc/local/engineering/ossie_semantics.md`

## 1. Motivation

Three questions were put to `doc/local` on 2026-12-04 and came back with three live, un-gated items. They share one root: **the polyadic layer is stored but not used**. The store is rich; every consumer path that could read it still runs on dyads, and the two instruments that would tell us whether polyadic structure *carries signal* — a pre-registered scorer and an export contract — are both blocked on wiring, not on measurement.

The measured cost, per item:

| Item | Where the cost sits | Measured |
|---|---|---|
| 1. Adoption | Query surface | 15 families, 4,130 hyperedges, 57,254 incidences, 3,199 of 4,130 (77%) with 3+ members — and **0 of 3** `/api/graph/hyper/*` routes called from `frontend/src` |
| 1. Adoption | Duplicated guard | 931 size-1/2 hyperedges; `set_view` (`helpers/graph/hyper_arrow.py:182`) is the one shared filter but is reached only by the six lanes, never by a query path |
| 1. Adoption | Orphaned rank | `core_periphery` is written to `graph_analytics` and rendered by `company_query` (`helpers/research/company_query.py:85`, :827) but is consumed by **no** payload — `_PAYLOAD_GRAPH_METRICS` is `{link_prediction, voterank}` only (`app.py:3624`) |
| 2. Precision | Undecidable | The scorer `helpers/research/linkpred_precision.py` reads the metrics API shape; the hyper predictor persists `hyper_link_prediction` (`helpers/graph/hyper_predict.py:53`) and **no caller wires the two together** — 3 runs, 0 scoreable events each time |
| 3. Ossie | Undeclared | `(entity, metric_label, period, as_of_edition)` is **not** unique — 27,372 duplicate groups over 79,679 `company_metrics` rows — so the export cannot certify losslessness; and 10 of 15 hyperedge families carry **no** role at all, so `hyperedge_profile` returns NULL roles for them |

Trigger and date: operator request 2026-12-04 (m00423 "look in doc/local for new areas to explore" → m00471 "write items 1/2/3 as a detailed proposal first"), following the 2026-12-03 operator direction recorded in `doc/improvements/proposals/hyper_cli_gate_adoption.md` — use the hyper algorithms from command-line invokes during gate runs rather than from the API layer. That arc landed S1-S5; this proposal is the consumer half it left open.

## 2. Evidence (measured 2026-12-04, this box)

| Configuration | Result | Verdict |
|---|---|---|
| Hyper store, status quo | 15 families; 4,130 edges; 57,254 incidences; 3,199 (77%) with 3+ members; 931 of size 1-2 | store is not the bottleneck |
| `/api/graph/hyper/*` consumers | `structure` (`app.py:3330`), `edge/<type>/<label>` (:3386), `neighbors/<name>` (:3412); grep over `frontend/src` = **0** hits | consumer gap is real |
| `set_view(incidence, *, min_k=1)` | `helpers/graph/hyper_arrow.py:182`; `min_k<=1` returns `(dict(incidence), 0)` — byte-for-byte today's behaviour | adopt as the single guard |
| `core_periphery` readers | `app.py:3604` (`_SCALAR_GRAPH_METRICS`), `company_query.py:85`/:827, `hyper_freshness.py:44`, `hyper_core_periphery_check.py`; payload consumers = none | adopt as a feature |
| Certified hyper macros | 6 of 15 attributes at `helpers/core/sql_attributes.py:94-147` (`hyperedge_members`, `hyperedge_label_census`, `co_members`, `shared_hyperedges`, `hyperedge_profile`, `hyper_neighbors`); `tests/test_sql_attributes.py:47` asserts `len(ATTRIBUTES) == 15` | A3 is already half-built |
| Link-pred precision, run 2026-12-03 | 0 scoreable; base rate 0.0052, universe 32,134; 56 `acquired`, 32 dated, max `valid_from` 2026-08-24 | instrument starved, not refuted |
| `company_metrics` identity | 79,679 rows / 1,076 entities / 86 labels; NULL `period` 3,817; NULL `as_of_edition` 75,414; **27,372** dup groups on the 4-col key; 3,096 on `(entity, metric_label, period, consolidated)`; `source_tier` non-null on all rows | key NOT unique → synthetic key required |
| Hyperedge roles | non-null on 16,741 of 57,254 incidences; `direction` NULL on all 57,254; families with any role = group (14,969), event (1,474), org_membership (287), merger (7), demerger (4); **10 families with zero** | 10 vocabularies must be invented |
| `group` role values | 14,969 values, free text: `fellow subsidiary` 4,397, `partner` 1,362, `promoter group` 1,185, `fellow subsidiaries` 582, `associate` 543, `fellow subsidary` 151, `fellow subisidary` 26; canonical tokens only `promoter` 205, `holder` 82, `parent` 71, `target`/acquirer 55 | needs normalisation, not just naming |

What the numbers mean, and what is ruled out — **measured, do not re-audit**:

- **Storage is not the bottleneck.** 77% of hyperedges are genuine sets. The dyad-only consumers are a wiring choice, not a data limit.
- **The degeneracy guard already exists once.** `set_view` is the sanctioned filter (polyadic_adoption_assessment A2); the 931 small hyperedges are the reason. Re-implementing it per route is the thing to avoid.
- **The dating arc is done.** `helpers/graph/hyper_dating.py --check-floor` gives demerger 2/2, edition 115/177 (62 unresolved), event 33/732 (699 with no `event_date`), jv 6/12, merger 3/3. B4 is executed, not pending.
- **The precision pre-registration is intact and unfalsified.** Registered 2026-10-31 before any measurement; thresholds unchanged by the 2026-11-08 amendment (binomial + BH p-values are reporting-only). Three runs, all 0-scoreable: the instrument has never been given hyper candidates to score.
- **The `company_metrics` key is not unique and cannot be assumed unique.** The Ossie record (`doc/local/engineering/ossie_semantics.md:727` §9.3) said the candidate key "must be VERIFIED not assumed" — it is now verified false. `schema/duckdb/research.sql:39` already works around it with `company_metrics_ruled` (`row_number() OVER (PARTITION BY entity, metric_label, period, consolidated) = 1`), which is a *selection*, not an identity.
- **e-means is done** (`semantic_cluster`, commit `b15692062`); `cache_traces` is stale against the live config (`nudgeGrowthTokens` 43000, t1 65000 / t2 6500 / t3 1500). Neither belongs in this arc.

## 3. Design

One arc, five slices. S1 unblocks S2; S3 depends on S1's shape; S4 and S5 are independent of all of them and of each other. Order matters only inside the adoption chain.

### S1 — One shared set filter in the query path (small)

Add `min_k` to the three hyper routes (`app.py:3330`, :3386, :3412), defaulting to `1` so today's bytes are unchanged, and route every route-side degeneracy decision through `set_view` (`helpers/graph/hyper_arrow.py:182`) rather than a local comprehension. `set_view` already returns `(kept, dropped)`, so each route reports the dropped count alongside its payload — the caller learns that 931 hyperedges were filtered rather than silently seeing a smaller graph.

*Alternatives.* (a) Filter in SQL with `HAVING COUNT(*) >= ?` per route — lost because it re-derives the guard three times and cannot report the dropped count without a second query. (b) Filter at write time in the derive lanes — lost because the lanes already take `--min-k` (10 lanes, S1 of `hyper_cli_gate_adoption`) and the store must keep the small hyperedges for the event family, where 723 of 732 edges are dyads by nature.

### S2 — Incidence mode in the graph view (small)

`frontend/src/views/graph.ts` gains an incidence panel backed by the three routes: `structure` for the family census, `neighbors/<name>` for the co-membership lens, `edge/<type>/<label>` for the member roster with roles and `valid_from`. `HYPER_METRICS` (:194) stays as-is — it is the recompute refresh set, not a fetch list; the panel fetches structure, not metrics.

*Alternatives.* (a) Extend the existing metrics panel with hyper metrics — lost because `HYPER_METRICS` feeds `refreshCmd` (:1014), a recompute command, so a metrics-panel entry would imply a recompute the panel does not need. (b) A separate route — lost on cost: three endpoints already exist and are uncalled.

### S3 — Core-periphery as a feature (small)

Add `core_periphery` (and `shared_hyperedges` where the entity pair is known) to the payloads that already answer "who is like this company": `/api/graph/peers/<name>` (`app.py:2264`), `/api/graph/neighbors/<name>` (:2280) and the bundle at `helpers/graph/query.py:4342` `company_neighbors_bundle` (keys `sector`, peers, jv_partners, group_siblings, acquired, subsidiary_of, suppliers, customers), plus a `core_periphery` field on the `link_prediction` payload rows.

*Alternatives.* (a) A new `/api/graph/features/<name>` route — lost because the bundle is already the one-shot answer and a second route splits the consumer. (b) A new `graph_analytics` metric — lost because `core_periphery` is already computed, stored and rendered by `company_query`; the gap is a payload field.

### S4 — A decidable prediction instrument (medium)

Wire `hyper_link_prediction` rows into `helpers/research/linkpred_precision.py`: the scorer gains a source selector so `score` reads either `link_prediction` or `hyper_link_prediction` from `graph_analytics`, keyed by node, with the existing `realized_deals` / `_stats_lines` path untouched (frozen instrument, frozen thresholds). Add a `--require-events N` guard so a run with 0 scoreable events exits non-zero instead of printing an empty table — three runs have now produced three empty tables that read like results.

*Alternatives.* (a) Recompute candidates in the scorer — lost because the pre-registration names the *persisted* lists as the hypothesis under test. (b) Retire the pre-registration — lost because it has never been given data; a NO-GO verdict requires ≥10 realized deals.

### S5 — Declared row identity and role vocabulary (medium)

Three deliverables, one record. (i) **Row identity**: declare a synthetic `company_metrics` key (the `id` column already present, `schema/duckdb/research.sql:7`) as the export identity, and record that the 4-column candidate is *not* unique, with the 27,372 / 3,096 duplicate counts as evidence. (ii) **Role vocabulary**: a read-only census (`helpers/maintenance/hyper_role_census.py`, new) reporting role coverage per family, and a recorded decision that 5 families (group, event, org_membership, merger, demerger) have a vocabulary and 10 need one invented — starting with `group`, whose 14,969 free-text values must be normalised to a closed set before any export can be lossless. (iii) **The four Ossie questions** (`doc/local/engineering/ossie_semantics.md:812` §11) answered in the record: Q1 lossless export via `nonportable_extensions` accepted as *not* certified-standard, Q2 as in (ii), Q3 as in (i), Q4 `ai_context` deferred — it appears **only** in that document (grep over `helpers/` + doc/ finds no implementation), so it is a product question, not an engineering one.

*Alternatives.* (a) Composite natural key with a `consolidated` column added — lost because 3,096 duplicate groups survive that extension. (b) Normalise `group` roles by hand — lost because 14,969 values with a long tail is not a hand job; the census makes the mapping reviewable. (c) Answer Q4 with a build — lost because nothing consumes it and the standard has no slot for it.

## 4. Acceptance criteria & shakedown

1. `python3 -m helpers.validators.static_checks` exits 0 — shebangs on any new helper, proposal lifecycle clean, no allowlist growth.
2. `curl -s localhost:5000/api/graph/hyper/structure?min_k=3` reports the kept and dropped counts, and `min_k=1` (or omitted) reproduces today's payload byte-for-byte.
3. `grep -c 'api/graph/hyper' frontend/src/views/graph.ts` is ≥ 3 after S2.
4. `python3 helpers/research/linkpred_precision.py score --source hyper_link_prediction --require-events 1` exits non-zero while 0 events are scoreable, and produces the precision@10/25/50 table with binomial and BH-adjusted p-values once ≥1 is.
5. `python3 helpers/maintenance/hyper_role_census.py` exits 0 and prints per-family role coverage with 5 families non-empty and 10 empty, matching the measured counts above.
6. `pytest tests/test_sql_attributes.py tests/test_static_checks.py -q` stays green (the `len(ATTRIBUTES) == 15` pin must not move unless a macro is added deliberately).
7. Repeat-count: S1's byte-for-byte claim is checked on **three** consecutive requests per route (payload hashing), never once; S4's non-zero exit is checked on two consecutive runs.
8. **Eval gate (mandatory — S1/S3 alter query-visible semantics):** run `helpers/misc/ontology_eval_gate.py` over `helpers/misc/ontology_questions.json` between dry-run and canonical apply — zero regressions, no undeclared changes, declared improvements materialize (ontology_governance S2). The `hyperedge_members` pins at :1910, :2770, :2815, :2827, :2844, :3092, :3154, :3166, :3275, :3336 must all stay `answered`.

| Projected outcome | Today | After |
|---|---|---|
| Hyper routes with a frontend caller | 0 of 3 | 3 of 3 |
| Query paths using the shared `set_view` guard | 0 | 3 routes + 6 lanes |
| Payload consumers of `core_periphery` | 0 | peers, neighbors, bundle, link_prediction |
| Scoreable link-pred events | 0 (3 runs) | ≥1, with a decided verdict path |
| Hyperedge families with a declared role vocabulary | 5 of 15 | 5 declared + 10 inventoried |
| `company_metrics` declared export identity | none | synthetic id, with the failed candidate recorded |

## 5. Risks

- **Payload growth.** Adding `core_periphery` and `shared_hyperedges` to the bundle grows the response — mitigate by keeping the bundle's 10-arm UNION ALL shape (`helpers/graph/query.py:4342`, ~9 ms vs ~45 ms measured) and adding scalar fields, not arms.
- **Frontend drift.** `HYPER_METRICS` is a recompute-refresh set; conflating it with a fetch list would trigger spurious recomputes — mitigate by leaving :194 untouched and fetching structure in the new panel only.
- **Role normalisation is lossy.** Collapsing 14,969 free-text values to a closed set loses the filing phrase — mitigate by keeping the raw value in `properties` and normalising only the `role` column, with the census as the review artefact.
- **Pre-registration integrity.** Any change to thresholds turns the pre-registration into a post-hoc fit — mitigate by treating `linkpred_precision.py` as frozen: S4 adds a source selector and an exit guard only.
- **Snapshot divergence.** The live `memory/research.duckdb` is locked by another process and the quack wire needs a token, so S5's numbers come from the git-tracked snapshot; re-measure against the live store before the canonical apply.

## 6. Non-goals

- No new hyperedge families, no new derive lanes, no change to the 15-family roster (`helpers/graph/hyperedge_types.py:69`).
- No re-implementation of the derive lanes' `--min-k` handling; S1 consumes `set_view`, it does not fork it.
- No change to the frozen link-prediction thresholds (NO-GO ≤ base rate at ≥10 deals, KEEP ≥2× sustained) and no post-hoc re-registration.
- No `ai_context` implementation (S5 records the deferral only).
- No `company_metrics` backfill or re-keying of existing rows; S5 declares identity for export, it does not rewrite the store.
- Nothing in `findata/**`, no gate promotion (the hyper steps stay advisory), no patch-lifecycle operations.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-04 | `read_parquet('snapshots/parquet/sqlite/hyper_incidences.parquet')` group by role | 57,254 rows; 16,741 with role; 0 with direction | git-tracked snapshot; live store locked (PID 563038) |
| 2026-12-04 | same, per edge_type | group 19,180/14,969; subsidiary 14,986/0; supply 8,575/0; index 6,341/0; edition 1,829/0; event 1,474/1,474; sector 1,234/0; industry 1,013/0; sub_sector 1,011/0; country 930/0; theme 359/0; org_membership 287/287; jv 24/0; merger 7/7; demerger 4/4 | (incidences / with-role) |
| 2026-12-04 | same, hyper_edges per type | subsidiary 1,450; event 732; supply 688; group 671; edition 177; industry 120; sub_sector 112; index 54; sector 42; org_membership 34; country 21; theme 12; jv 12; merger 3; demerger 2 = 4,130 | 15 families |
| 2026-12-04 | company_metrics duplicate groups | 79,679 rows; 27,372 on 4-col; 3,096 on 3-col+consolidated; NULL period 3,817; NULL as_of_edition 75,414 | key NOT unique |
| 2026-12-04 | `grep -rn 'api/graph/hyper' frontend/src` | 0 hits | consumer gap |
| 2026-12-04 | `grep -n 'core_periphery'` over app.py, helpers/ | written + rendered by company_query, no payload consumer | S3 gap |
| 2026-12-03 | `linkpred_precision.py score` | 0 scoreable; base rate 0.0052, universe 32,134 | third empty run |

## 7. Execution log (2026-12-04)

S1, S3 and S4 landed; S2 (frontend incidence panel) and S5 (row identity + Ossie questions) were deferred by the operator on 2026-12-04 ("skip the frontend part and also the ossie part for now").

- **S1.** `?min_k=` on the three hyper routes through `set_view`; the default path is the pre-change SQL and the `min_k > 1` path reports `min_k` + `dropped`. Byte-for-byte on the default was measured against bodies captured before the edit (unit fixture: 3 routes × 3 requests; live: `edge` and `neighbors` identical). Live: `structure?min_k=3` keeps 3,196 and drops **932** (this proposal measured 931; the store moved by one on the day).
- **S1 follow-up.** The default `families` ordering was non-deterministic — `theme`/`jv` (both n = 12) swapped between requests — so `ORDER BY 2 DESC` gained an `edge_type` tiebreak. This changes the default bytes for one of the two orderings, by design.
- **S3.** `core_periphery` and `shared_hyperedges` on `/api/graph/peers`, the company neighbors bundle and the `link_prediction` rows, as scalar annotations that degrade to `null` / `{}` instead of failing the route. Live: CEAT carries coreness 0.4325 and shared counts for all 13 peers; 924 link-prediction rows carry a coreness.
- **S3 follow-up.** `/api/graph/metrics/link_prediction` served 13,946 rows / 52.6 MB / ~2.1 s per request with no cap; `top=` now caps it (3.6 KB, `total` keeps the full population). The opt-in `structure?min_k>1` path costs 235–300 ms against 54 ms for the default.
- **S4.** `--source` and `--require-events` on the frozen scorer; the default arm's statements and exit codes are unchanged. The producer `helpers/graph/hyper_predict.py` had crashed on any non-empty result (`_print_report` unpacked `(a, b, score)` triples as pairs), which is why the store had no `hyper_link_prediction` rows; fixed, and `--apply` wrote 1,541 rows.
- **S4 outcome.** The hyper arm stays at 0 scoreable events on current data: 26 of the 32 dated deals predate the generation date and are excluded as circular, 6 acquirers have no candidate row. The projected "≥ 1 scoreable" is reachable only once deals land after a generation date; the instrument reports that (exit 3) rather than printing an empty table.
- **Gates.** `static_checks` exit 0 after the coverage-ledger re-review (20 stale rows on 5 surfaces seeded, 6 rows carry dated notes); eval gate ACCEPT over 239 questions (67 `hyperedge_members`); 30 live graph tests in file mode after a quack-window graph cache rebuild; `make types` rc 0.
- **Filed from this arc.** `coverage_ledger_helper_fingerprint` (proposals/) — the neighbors change lived in a helper and never went stale.

## 8. Execution log (2026-12-24) — S2, S5

S2 and S5 landed on operator instruction ("You can do S4, S2+S5"; S4's 2026-12-19 bench re-measurement was done in the same pass).

- **S2 (frontend incidence mode).** `frontend/src/views/graph.ts` now mounts `#inspector-hyper` in the graph inspector for the focused entity: `_loadInspectorHyperedges()` fetches `/api/graph/hyper/structure` (family census, hyperedge/incidence totals) and `/api/graph/hyper/neighbors/<name>` (the entity's hyperedges + shared-context co-members); `_toggleHyperRoster()` expands a hyperedge's member roster (role + `valid_from`) on demand from `/api/graph/hyper/edge/<edge_type>/<label>`, cached per hyperedge in `GraphState.hyperRosters`. `HYPER_METRICS` is untouched. `grep -c 'api/graph/hyper' frontend/src/views/graph.ts` = **8** (acceptance ≥ 3). Response types added to `frontend/types/api.ts` (`HyperStructureResponse`, `HyperEdgeResponse`, `HyperNeighborsResponse`, and their nested row types); guards regenerated via `helpers/misc/gen_api_guards.py` (68 guards). Three contract tests added to `tests/test_integration_ts_contract.py` (`TestGraphAnalyticsContract.test_hyper_structure_matches_hyperstructureresponse`, `…hyper_edge…`, `…hyper_neighbors…`), the three routes added to `_COVERED_ROUTES`, and `test_coverage_count_matches_the_measured_surface` moved 25 → 28: `pytest tests/test_integration_ts_contract.py -q` = 76 passed. Frontend: `bun x tsc --noEmit` rc 0, prettier clean, `bun test tests` 23 pass, `static/findata.bundle.js` rebuilt. CSS for `.inspector-hyper` added to `static/findata.css`.
- **S5 (declared row identity + role vocabulary + Ossie answers).** Answered in `doc/local/engineering/ossie_semantics.md` §11.1 (reproduction commands in §12): Q1 no certified lossless export (`nonportable_extensions` only, outside the standard); Q2 live census = 17 families, **7 with roles** (promoter_coalition, group, event_deal, event, org_membership, demerger, merger) and **10 zero-role** (subsidiary, country, supply, index, edition, sector, industry, sub_sector, theme, jv); `group` = 366 distinct raw roles over 10,546 non-null rows → 140 after the identity/typo map; Q3 the 4-column key is NOT unique — 27,399 duplicate groups on `(entity, metric_label, period, as_of_edition)` and 3,119 on `(entity, metric_label, period, consolidated)` over 79,759 rows — so `company_metrics.id` (`schema/duckdb/research.sql:7`) is declared the export identity (0 NULLs, 79,759 distinct); Q4 `ai_context` deferred (only mentioned in the doc, no implementation). Census: `python3 helpers/maintenance/hyper_role_census.py` exits 0. `role_map_apply.py` exists but was **not** run (live `group` roles are still raw values).
- **S4 bench re-measurement (2026-12-19 park).** `db_engine_write_bench.py` run on 2026-12-24: 10k executemany 5.37/5.80/5.56 s, bulk_rewrite 0.43/0.33/0.30 s; 2k executemany 1.16/1.20/1.13 s, bulk_rewrite 0.26/0.25/0.26 s. `db_engine_2k` removed from `tests/run_perf_benchmarks.py` as redundant (same code path, larger n less noise; 10k budget stays 12.0 s).
- **Advisory drift cleanup (same pass).** `helpers/core/duckdb_shared.py:531` `sql_lit` split into `_sql_float_lit` / `_sql_temporal_lit` (extraction only, behavior unchanged); `helpers/core/sync_tags.py:270` `_bulk_put_sector_membership` split into `_sector_edge_map` / `_bulk_put_sector_membership_sqlite` / `_bulk_put_sector_membership_wire` / `_bulk_put_sector_membership_file`; `tests/test_duckdb_shared.py:52` `dt.timezone.utc` → `dt.UTC`. `ruff check --select S,UP,C901 .` → All checks passed; `pytest tests/test_duckdb_shared.py tests/test_sync_tags.py -q` → 110 passed.
