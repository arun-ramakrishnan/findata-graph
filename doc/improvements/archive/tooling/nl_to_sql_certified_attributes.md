---
title: "NL-to-SQL certified attributes — persist coverage, name reusable SQL, grow the bank, catalog the terms"
status: "executed"
filed: "2026-11-29"
executed: "2026-11-29"
completed_md: "582"
area: "helpers/misc/answerability_probe.py + helpers/misc/answerability_router.py + helpers/core/sql_attributes.py"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json -->
# NL-to-SQL certified attributes — persist coverage, name reusable SQL, grow the bank, catalog the terms

**Date:** 2026-11-29 · **Status:** EXECUTED 2026-11-29 (S1–S4 shipped; operator actions 1–3 closed same day; staging/commit is operator-owned) ·
**Area:** `helpers/misc/answerability_probe.py`, `helpers/misc/answerability_router.py`,
`helpers/misc/answerability_questions.json`, `helpers/core/sql_attributes.py`,
`Makefile`, `outputs/answerability_coverage.*`

## 1. Motivation

The ontology NL front door shipped 2026-11-29 (`helpers/misc/answerability_router.py`):
it routes free text to a certified bank entry and replays that entry's SQL or
metric lookup. It deliberately never generates SQL, so its capability is exactly
the 47-entry bank (`helpers/misc/answerability_questions.json`: 20 `metric_value`,
27 `sql`, all 27 SQL parameter blocks unique — measured 2026-11-29).

Two gaps remain, both named in `doc/local/evaluations/auto_ontology_assessment.md:133-156`:

- **No persisted coverage artifact.** `answerability_probe.py` prints its per-intent
  table and exits; nothing lands in `outputs/`, so drift between runs is invisible.
- **No named attribute layer.** Bank SQL repeats the same joins/expressions inline
  (e.g. `SELECT entity_name FROM sqlite__entity_identifiers WHERE identifier_value = ...`),
  and the assessment's proposed names (`latest_market_cap_tag`,
  `stake_pct_normalized`, `supply_chokepoint_score`) do not exist in `helpers/` or
  `tests/` (rg, 2026-11-29). Views DO exist (`company_metrics_ruled` at
  `helpers/maintenance/migrate_to_graph_edges.py:322`, `relations` at `:384`,
  analytics auto-mount at `helpers/maintenance/analytics/query.py:28`), but there is
  **zero `CREATE MACRO`** in `helpers/` — the reusable-expression layer is missing,
  not the view substrate.

The menu was ranked by risk and reversibility: persist first (no SQL semantics
change), then name reusable SQL (read-only), then grow the bank behind operator
attestation, then catalog terms (largest, needs rulings). Bounded LLM SQL
generation is a non-goal — the Auto Ontology pattern was rejected in the prior
trial (`convo_query` pointer
`memory/data/harness/dsh/conversations/session-d7afe1ba-5dec-4779-90c3-4ac2e06a4ed8.parquet:session-d7afe1ba-5dec-4779-90c3-4ac2e06a4ed8:2772#0`:
Auto Ontology no adoption, Ossie no format adoption).

## 2. Evidence (measured 2026-11-29, this box)

| Item | Value | Source |
|---|---|---|
| bank entries | 47 (20 `metric_value`, 27 `sql`), now 50 (2 `attribute` + 1 draft) | `jq` over `answerability_questions.json` |
| unique SQL params | 27 / 27 | `jq` |
| router ambiguity guard | `MIN_SCORE=0.45`, `AMBIGUITY_MARGIN=0.04` | `helpers/misc/answerability_router.py` |
| probe CLI output flags | `--json`, `--intent`, `--parity`, `--fail-on`; **no `--out`** | `answerability_probe.py:790` |
| named attributes in code | 0 (`latest_market_cap_tag`, `stake_pct_normalized`, `supply_chokepoint_score`) | `rg` |
| `CREATE MACRO` in helpers | 0 | `rg 'CREATE (OR REPLACE )?\(VIEW\|MACRO)' helpers --glob '*.py'` |
| views today | `company_metrics_ruled`, `relations`, analytics `<side>__<name>` | `migrate_to_graph_edges.py:322,384`; `analytics/query.py:28` |

`outputs/*_report.md` is the gate-report corpus (`helpers/misc/gate_query.py:4`;
explicit `_REPORTS` list in `helpers/misc/search_tui.py:1490`). The coverage
artifact must therefore NOT use a `*_report.md` name — it would either be ignored
by the explicit list or invite accidental gate indexing. Chosen names:
`outputs/answerability_coverage.md` and `outputs/answerability_coverage.json`.

## 3. Design

### S1 — Persist the coverage artifact (SHIPPED)

- `--out PATH` (markdown) and `--out-json PATH` (machine report) added to
  `helpers/misc/answerability_probe.py`; both write from the SAME probe run so
  markdown and JSON cannot disagree. Both are mutually exclusive with `--parity`.
- Markdown gets a provenance header (generated-at UTC, question-set version,
  bank version/count, source, totals); body is the existing per-intent table plus
  drifted/empty/errored/draft sections.
- `make answerability-coverage` added (one probe run, both files); stdout
  behaviour unchanged.
- Targeted tests added: a fake report writes both files; `--out` parent dirs are
  created; `--out` + `--parity` exits 2; no gate-index pollution
  (name does not end in `_report.md`). 53 targeted tests green at ship time.
- Artifacts: `outputs/answerability_coverage.md` and `.json`.

### S2 — Certified SQL attribute registry (SHIPPED)

- New `helpers/core/sql_attributes.py`: **10** named, read-only DuckDB expressions
  (`entity_by_identifier`, `edge_neighbors`, `edge_inbound`, `hyperedge_members`,
  `hyperedge_label_census`, `event_counterparties`, `ultimate_parent_of`,
  `latest_market_cap_tag`, `stake_pct_normalized`, `supply_chokepoint_score`),
  exposed as scalar macros (`AS (<body>)`) or table macros (`AS TABLE <body>`),
  installed by one `install(con)` call. Read-only snapshot connections require
  `TEMP MACRO`, so `install(..., temp=True)` is the default.
- Prefix `""` installs on the live store; `sqlite__` on the committed snapshot.
  The snapshot has no `company_metrics_ruled`, so `latest_market_cap_tag` reads
  raw `company_metrics` with explicit `as_of_edition DESC NULLS LAST,
  created_at DESC, id DESC` ordering; scalar bodies carry `ORDER BY 1 LIMIT 1`
  for deterministic pins.
- Bank entries gained an optional `attribute` field: when present the router and
  probe resolve it through `sql_attributes` instead of replaying raw SQL;
  `params.sql` stays supported for backward compatibility. `--shape attribute`
  in the probe synthesizes an empty `adhoc-attribute` and correctly errors that
  `params.attribute` is required — verify via the full bank run, not `--shape`.
- Snapshot + live parity: each attribute answer matches on `connect_snapshots()`
  and the live store; `mismatches 0`. Existing 27 SQL entries keep unchanged pins.
- No roster/crosswalk/hierarchy/extractor semantics change (read-only expressions),
  so no ontology-eval-gate run was required; `--parity` was exercised in tests.

### S3 — Bank expansion behind operator attestation (GATE SHIPPED)

- `draft: true` support added to bank entries: `probe_all`, the router, and
  `check_parity` refuse drafts (status `draft`, never `answered`; parity skips them).
- One draft candidate filed: `bank-draft-control-ultimate-parent-reliance`
  (attribute `ultimate_parent_of`, expected `["Reliance Industries"]`). Attested
  2026-11-29 by operator (draft flag removed; pin verified against live attribute
  answer). Bank now has zero drafts.
- Drift triage: `--fail-on drifted` already existed; the persisted artifact's
  drifted list is the triage note (18 drifted entries; 4 stale derived cohorts).

### S4 — Semantic term catalog (doc/registry, SHIPPED)

- `helpers/core/nl_term_catalog.py`: `Term` dataclass, `TERMS` **35** rows,
  `lookup(term)` and `validate()`. This is an inventory, not a router input — S4
  does NOT widen the router or add new bank entries, and generates no SQL.
- `doc/reference/nl_term_catalog.md`: the same 35 rows as a markdown table plus a
  family summary, generated from the module.
- Term families: **6** CHECK-constraint enums from `helpers/core/vocab.py`
  (`match_type`, `identifier_type`, `resolution_status`, `terminal_ticker_status`,
  `source_tier`, `concept_status`), **9** certified metrics
  (`q_revenue`, `q_ebitda`, `q_basic_eps`, `q_pat`, `q_ebit`, `q_pbt`,
  `q_depreciation`, `q_diluted_eps`, `market_capitalization`), **10** entity types
  (ontology doc §2.6 roster), and the **10** S2 SQL attributes.
- `validate()` checks every referenced table exists in the snapshot; returns `[]`
  against the 31 `sqlite__` views. `source_tier` is certified against
  `company_metrics.source_tier` (the `entities` table has no such column).
- Operator rulings recorded 2026-11-29 (§7.1): lane delegation for owner,
  certified-metrics-only for derived scope (B impact studied in §9), coarse
  person-type-only with person-name refusal roster, and no separate exit gate.
  No runtime effect added by these rulings.

Order followed: S1 → S2 → S3 → S4. S1 was independent; S2 unblocked S3's
`attribute` entries; S4 consumed S2's names.

## 4. Acceptance criteria & shakedown

1. S1: `make answerability-coverage` writes both files; a second run overwrites
   with a newer generated-at and the same question/bank counts; `--json` stdout
   still parses.
2. S2: `pytest tests/test_sql_attributes.py` green; every installed macro/view is
   read-only and answers identically on snapshot and live store; the 27 existing
   bank SQL entries still answer with unchanged pins.
3. S3: draft entries are never `answered`; attesting one flips it to `answered`
   with its pin; no drift introduced in existing entries.
4. S4: every catalog row names a real column/view and an owner; no SQL is generated.
5. Targeted tests only during the arc; full gates on the operator's explicit go.
6. Tree left dirty for operator staging; no `stg`/commit lifecycle ops.

| Outcome | Before arc | Now (2026-11-29) |
|---|---|---|
| persisted coverage | none (stdout only) | `outputs/answerability_coverage.{md,json}` (S1 done) |
| reusable SQL names | 0 | 10 certified attributes (S2 done) |
| bank entries | 47 | 50 (2 attribute attested + 1 attested-on-lookup; 0 drafts) |
| NL→SQL generation | none by design | none (unchanged) |

## 5. Risks

- **Attribute drift** — a macro changes meaning silently; mitigation: each
  attribute gets a pin test and snapshot/live parity.
- **Bank bloat with weak pins** — mitigation: `draft: true` + operator attestation;
  drafts never answer.
- **Artifact mistaken for a gate** — mitigation: non-`_report.md` names; probe
  remains informational (`--fail-on none` default).
- **Semantics creep into rosters/extractors** — mitigation: S2 is read-only
  expressions over existing views; any such change would need its own proposal
  and the ontology eval gate.

## 6. Non-goals

- No LLM/network SQL generation, no Postgres/NIM/MCP (Path B constraint).
- No writes to the live store; no new graph rebuilds.
- No change to the frozen ontology question set or the eval gate.
- No re-baselining of existing bank pins.

## 7. Operator actions — status (2026-11-29)

1. **Attest the draft bank entry — DONE (operator, 2026-11-29).** `draft: true`
   removed from `bank-draft-control-ultimate-parent-reliance` in
   `helpers/misc/answerability_questions.json` after its pin `["Reliance Industries"]`
   was verified against the live `ultimate_parent_of` attribute answer. Bank now has
   zero drafts; the entry reports `answered` in probe/router/coverage.
2. **Refresh stale derived cohorts — DONE (operator, 2026-11-29).** The 4 cohorts
   (`competitive_overlap`, `hidden_connections`, `supply_chokepoints`,
   `ultimate_parent`) were stale at fingerprint `d42e140ffa7d535a` vs entity set
   `2fdec40778ec431e`. `make derive-relational-insights APPLY=1` was run after a
   DuckDB-connection fix (see §8); all four now stamp `2fdec40778ec431e` and
   `stale_cohorts()` returns `[]`. Coverage regenerated: answered 265 / negative 6 /
   drifted 18 (the 18 are data/name drift, not cohort staleness).
   The refresh closed the 4-row gap by re-deriving over the current edge base, which
   moved `hidden_connections` **41,328 → 41,324** and broke the live==snapshot parity
   contract (`test_live_and_snapshot_agree`). Closed by operator ruling (m02022):
   `make snapshot` re-export + HIF rider re-run (after removing the `memory/research.db`
   tombstone that the §8 sqlite-engine probe had recreated and that poisoned the HIF
   ATTACH — see §8.1), `snapshot_db.py --check` green (74 parquet tables + DuckDB
   mirror + note/sources all OK), and the attested pin `bank-sql-insight-hidden-count`
   re-pinned **41,328 → 41,324** with an explicit note (the bank's documented
   "honest derived refresh" pattern; live == snapshot == pin). Coverage re-run green:
   answered 265 / negative 6 / drifted 18, `cohort_stale: []`, pin answered.
3. **Term-catalog rulings — DONE (operator, 2026-11-29).** Four rulings below;
   S4 now has its policy. R1-B impact studied in §9; NO runtime effect added.
4. **Stage and commit the dirty tree — STILL OPEN (operator).** No full-gates rerun
   unless explicitly requested (the full battery was already green 2026-11-29).

### 7.1 Term-catalog rulings (operator, 2026-11-29)

Answers to the four inherited questions (`doc/local/evaluations/auto_ontology_assessment.md`
§7 Q1/Q2/Q4/Q5). Recorded verbatim as decisions; `helpers/core/nl_term_catalog.py`
`TERMS` stays at 35 rows, `validate() == []`.

- **R1 — derived-metric scope: A (certified metrics only), then study B.** The catalog
  certifies only the 9 attested `company_metrics` labels; `graph_analytics` / `v_*`
  stay out until a named consumer arrives. Operator asked to study the impact of
  adding B — recorded in §9.
- **R2 — certification owner: B (lane delegation).** CHECK-enum and entity-type rows
  are owned by the ontology-governance lane (#244c / ontology doc §2.6); the operator
  reserves sign-off for certified-metric and SQL-attribute rows. The agent may only
  propose rows and must keep `validate() == []` green (same doctrine as bank attestation).
- **R3 — PII / person roster: A (coarse type only, refuse names).** Keep
  `entity_type:person` as a coarse filter; refuse any term naming an individual or
  exposing `v_quote_speaker.person_name`, `alias_name`, or `speaker_title`.
  Refusal roster: person names, DIN/PAN, director/appointment fields, quote-speaker
  identity. Corporate identifiers (CIN/ISIN/FIGI/LEI/LLPIN) remain certifiable.
- **R4 — exit criteria: A (no separate gate).** Retire a term only when its backing
  family is retired (vocab enum deleted, metric label decertified, attribute removed),
  enforced by `validate()` + static-check rosters; review at each governance revision.
  No MCP/answerability numeric threshold (no MCP surface in scope; coverage drift is
  data drift, not catalog obsolescence).

## 8. Derive-lane fix required by action 2

`helpers/graph/derive_relational_insights.py --apply` failed under the S6 canonical
DuckDB store: `main()` opens a read-write connection while
`metapath.ownership_parents()` opened a second read-only connection to the same file,
and DuckDB rejects mixed read-only/read-write connections to one database
(`_duckdb.ConnectionException: Can't open a connection to same database file with a
different configuration than existing connections`). Fix: `metapath._live_generation`,
`_build_adjacency`, `_adjacency`, and `ownership_parents` accept an optional `con=`
and reuse the caller's connection (closing only one they opened); the deriver passes
its read-write connection via `ownership_parents(db_path, con=conn)`.
Dry-run and `--apply` both succeed; `tests/test_derive_relational_insights.py` +
`tests/test_metapath.py` = 51 passed; ruff check/format clean.

### 8.1 Tombstone recurrence: `memory/research.db` recreated by a diagnostic probe

The action-2 diagnosis ran `FINDATA_RESEARCH_ENGINE=sqlite helpers/graph/derive_relational_insights.py`
once (failed, expected — the canonical store is the `.duckdb` sibling), and that run
silently re-created the P4-tombstoned `memory/research.db` as a valid-but-empty 4,096-byte
SQLite file (mtime 15:52). Consequence surfaced at the snapshot re-export: `make snapshot`'s
HIF rider failed with `Catalog Error: Table with name hyper_incidences does not exist!`
because `hyper_hif._attach_src_sql` (`helpers/graph/hyper_hif.py:48-69`) only falls back
to `research.duckdb` when the `.db` anchor does NOT exist — an existing empty SQLite file
attaches cleanly as `TYPE SQLITE` and simply has no graph tables. Removing the untracked
tombstone restored the documented P4 state and the HIF export went green
(hif_nodes 13,993 / hif_edges 837 / hif_incidences 21,446 rows). Lesson: any probe that
may touch a `.db` path with a bare `sqlite3.connect` (or an sqlite-engine env override)
must clean up the tombstone afterwards; `_attach_src_sql` treats existence, not
emptiness, as signal.

**Second-order damage, found in the same-day battery triage:** the same 4,096-byte
tombstone ALSO defeated `snapshot_db.py`'s anchor guard. `_export_research_duckdb`
(`helpers/maintenance/snapshot_db.py:1227-1246`) treats `research.db` as the SQLite
rollback anchor when it exists with `st_size > 0` — the size check admits a
valid-but-schema-less tombstone — and rewrote the pinned
`snapshots/parquet/_schema.sqlite.sql` (554 lines) from the empty capture. With the
sidecar truncated, every template-restoring qa fixture failed with
`ValueError: UNEXPECTED SNAPSHOT FILE 'co_mention_editions.parquet': stem ... is not
a table created by the snapshot schema DDL — refusing restore` (test_tmp_hygiene ×3,
test_rebuild_schema ×3, test_fuzz_shortest_path ×4, test_integration_near_duplicates,
test_parse_newsletter_analytics ×2, test_relation_sidecars ×7) — initially
mis-attributed to a transient DuckDB lock. Fix: sidecar restored from the
pre-clobber commit (`460dfe330^`), and the guard hardened — the capture is accepted
only if it contains at least one `CREATE TABLE`, otherwise the anchor is logged as
not-a-rollback-anchor and the pinned DDL is kept (same treat-as-absent doctrine as
the 0-byte case). Lesson 2: a tombstone check must verify schema content, not file
size; hermeticity tier-A probes and the anchor guard now both fail closed.

## 9. R1-B impact study — adding `graph_analytics` metrics to the catalog (NOT adopted)

Measured against `memory/research.duckdb` (read-only, 2026-11-29), no files changed:

- `graph_analytics` holds **244,436 rows / 20 distinct metrics / 22,220 entities**;
  columns `(entity_name, metric, value, computed_at)`. Snapshot view
  `sqlite__graph_analytics` has the same 20 metrics / 244,436 rows — parity holds.
- Metric roster (rows): `eigenvector_centrality`, `local_reaching_centrality`,
  `weakly_connected_component`, `local_clustering_coefficient`, `louvain_community`,
  `katz_centrality`, `laplacian_centrality`, `degree_centrality` (22,220 each);
  `pagerank_weighted`, `pagerank` (20,749); `link_prediction` (13,946);
  `harmonic_centrality`, `betweenness_centrality`, `closeness_centrality` (1,731);
  `ho_pagerank`, `s_betweenness`, `s_closeness` (1,229); `semantic_cluster` (1,213);
  `hypermmsbm_community` (1,129); `voterank` (10).
- Grain is clean: zero NULLs in `entity_name`/`metric`/`value`, zero duplicate
  `(entity_name, metric)` pairs. `computed_at` spans 2026-07-27 → 2026-11-25 — a
  recompute timestamp, NOT a filing `as_of_edition`, so no A1/B1 latest-filing rule
  applies; each `(entity, metric)` is already unique.
- Adding 20 `graph_analytics` term rows would bring `TERMS` 35 → 55 and
  `validate()` still passes (all metrics present in the snapshot view). Cost: one
  new family ("derived analytic metric") with grain "one row per (entity, metric),
  latest compute" and an owner ruling (the 20 metrics currently have no attesting
  lane). Benefit: the catalog would cover the 8 centrality/community metrics that
  the answerability bank's `insight` shapes actually query — but S4 generates no SQL
  and adds no router capability, so the benefit is documentation-only until a
  downstream consumer is named. Recommendation: defer until that consumer exists
  (operator ruled A for now); revisit if an `insight`-intent bank entry needs a
  certified term rather than raw SQL.
