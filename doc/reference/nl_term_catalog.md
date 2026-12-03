# NL term catalog

Semantic inventory for the certified NL front door (`helpers/misc/answerability_router.py`).
This is a **registry, not a generator**: every row names a real snapshot
table/column and its certification owner; no SQL is produced at runtime and no
bank entry or router capability is added here. Machine form:
`helpers/core/nl_term_catalog.py` (`TERMS`, `lookup`, `validate`). Proposal:
`../improvements/archive/tooling/nl_to_sql_certified_attributes.md` S4.

Verified 2026-11-29 against the 31 `sqlite__` snapshot views:
`helpers.core.nl_term_catalog.validate()` returns `[]`.

## Operator rulings (2026-11-29)

Policy recorded per §7.1 of
`../improvements/archive/tooling/nl_to_sql_certified_attributes.md`:

- **R1 — derived-metric scope: certified metrics only.** The 9 attested
  `company_metrics` labels are the only certified metric terms; `graph_analytics`
  / `v_*` are deferred until a named consumer arrives (impact of adding them is
  studied in proposal §9, not adopted).
- **R2 — certification owner: lane delegation.** CHECK-enum and entity-type rows
  are owned by the ontology-governance lane (#244c / ontology doc §2.6);
  certified-metric and SQL-attribute rows require operator sign-off. The agent
  may only propose rows and must keep `validate() == []` green.
- **R3 — PII / person roster: coarse type only, refuse names.** `entity_type:person`
  stays as a coarse filter; terms naming an individual or exposing
  `v_quote_speaker.person_name` / `alias_name` / `speaker_title` are refused.
  Refusal roster: person names, DIN/PAN, director/appointment fields,
  quote-speaker identity. Corporate identifiers (CIN/ISIN/FIGI/LEI/LLPIN) remain
  certifiable.
- **R4 — exit criteria: no separate gate.** Retire a term only when its backing
  family is retired (vocab enum deleted, metric decertified, attribute removed),
  enforced by `validate()` + static-check rosters; reviewed at each governance
  revision. No MCP/answerability numeric threshold.

## Families

| family | terms | backing table / column | certification owner |
|---|---|---|---|
| CHECK enum | 6 (`match_type`, `identifier_type`, `resolution_status`, `terminal_ticker_status`, `source_tier`, `concept_status`) | `concept_mappings.match_type`, `entity_identifiers.identifier_type`, `entity_resolution_status.status`, `entity_ticker_status.status`, `company_metrics.source_tier`, `concepts.status` | ontology-governance #244c (`helpers/core/vocab.py`) |
| certified metric | 9 (`q_revenue`, `q_ebitda`, `q_basic_eps`, `q_pat`, `q_ebit`, `q_pbt`, `q_depreciation`, `q_diluted_eps`, `market_capitalization`) | `company_metrics.value_num`, filter `metric_label = <term>` | reporting lane (operator attests pins) |
| entity type | 10 (ontology doc §2.6 roster) | `entities.entity_type`, filter `entity_type = <term>` | ontology doc §2.6 (documented roster); coarse person filter only — PII roster refused (R3) |
| certified SQL attribute | 15 (S2 registry + hyper_sql_macros S1) | `helpers/core/sql_attributes.ATTRIBUTES` (installed macros) | NL-to-SQL proposal S2 |

## Certified metric grain

One row per `(entity, metric_label, period, consolidated)` — latest filing
within scope (ruling A1/B1). The snapshot has no `company_metrics_ruled`
view, so S2's `latest_market_cap_tag` reads `sqlite__company_metrics` with
an explicit `as_of_edition DESC NULLS LAST, created_at DESC, id DESC`
ordering; the live store has the certified view and reads it through
`helpers/core/db.py`'s `company_metrics_ruled`.

## Rows

| term | family | table | column | filter | grain | owner |
|---|---|---|---|---|---|---|

| `match_type` | CHECK enum | `concept_mappings` | `match_type` | `match_type IN ('broadMatch', 'closeMatch', 'exactMatch', 'narrowMatch')` | one row per stored value | ontology-governance #244c |
| `identifier_type` | CHECK enum | `entity_identifiers` | `identifier_type` | `identifier_type IN ('alias', 'cin', 'cik', 'figi', 'isin', 'lei', 'llpin')` | one row per stored value | ontology-governance #244c |
| `resolution_status` | CHECK enum | `entity_resolution_status` | `status` | `status IN ('ambiguous', 'conflict', 'same-issuer', 'unmatched', 'unresolved')` | one row per stored value | ontology-governance #244c |
| `terminal_ticker_status` | CHECK enum | `entity_ticker_status` | `status` | `status IN ('amalgamated', 'delisted', 'no-candidates', 'still-dead', 'tier2_refused', 'tier3_dead', 'tier3_rename', 'unverified')` | one row per stored value | ontology-governance #244c |
| `source_tier` | CHECK enum | `company_metrics` | `source_tier` | `source_tier IN ('derive', 'external', 'manual', 'migration', 'regulator')` | one row per stored value | ontology-governance #244c |
| `concept_status` | CHECK enum | `concepts` | `status` | `status IN ('active', 'candidate', 'superseded')` | one row per stored value | ontology-governance #244c |
| `q_revenue` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_revenue'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_ebitda` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_ebitda'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_basic_eps` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_basic_eps'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_pat` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_pat'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_ebit` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_ebit'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_pbt` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_pbt'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_depreciation` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_depreciation'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `q_diluted_eps` | certified metric | `company_metrics` | `value_num` | `metric_label = 'q_diluted_eps'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `market_capitalization` | certified metric | `company_metrics` | `value_num` | `metric_label = 'market_capitalization'` | one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1) | reporting lane (operator attests pins) |
| `entity_type:company` | entity type | `entities` | `entity_type` | `entity_type = 'company'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:country` | entity type | `entities` | `entity_type` | `entity_type = 'country'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:edition` | entity type | `entities` | `entity_type` | `entity_type = 'edition'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:index` | entity type | `entities` | `entity_type` | `entity_type = 'index'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:institution` | entity type | `entities` | `entity_type` | `entity_type = 'institution'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:person` | entity type | `entities` | `entity_type` | `entity_type = 'person'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:sector` | entity type | `entities` | `entity_type` | `entity_type = 'sector'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:sub_sector` | entity type | `entities` | `entity_type` | `entity_type = 'sub_sector'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:super_sector` | entity type | `entities` | `entity_type` | `entity_type = 'super_sector'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_type:theme` | entity type | `entities` | `entity_type` | `entity_type = 'theme'` | one row per entity | ontology doc §2.6 (documented roster) |
| `entity_by_identifier` | certified SQL attribute | `<installed macro> entity_by_identifier(ident_value)` | `scalar` | `ident_value` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `edge_neighbors` | certified SQL attribute | `<installed macro> edge_neighbors(src, etype)` | `table` | `src; etype` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `edge_inbound` | certified SQL attribute | `<installed macro> edge_inbound(dst, etype)` | `table` | `dst; etype` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `hyperedge_members` | certified SQL attribute | `<installed macro> hyperedge_members(etype, elabel)` | `table` | `etype; elabel` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `hyperedge_label_census` | certified SQL attribute | `<installed macro> hyperedge_label_census(etype)` | `table` | `etype` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `co_members` | certified SQL attribute | `<installed macro> co_members(entity_name, min_k)` | `table` | `entity_name; min_k` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `shared_hyperedges` | certified SQL attribute | `<installed macro> shared_hyperedges(entity_a, entity_b)` | `table` | `entity_a; entity_b` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `hyperedge_profile` | certified SQL attribute | `<installed macro> hyperedge_profile(etype, elabel)` | `table` | `etype; elabel` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `metric_lookup` | certified SQL attribute | `<installed macro> metric_lookup(metric, entity_name, top_k)` | `table` | `metric; entity_name; top_k` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `hyper_neighbors` | certified SQL attribute | `<installed macro> hyper_neighbors(entity_name, min_k)` | `table` | `entity_name; min_k` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `event_counterparties` | certified SQL attribute | `<installed macro> event_counterparties(entity_name, etype)` | `table` | `entity_name; etype` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `ultimate_parent_of` | certified SQL attribute | `<installed macro> ultimate_parent_of(company_name)` | `scalar` | `company_name` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `latest_market_cap_tag` | certified SQL attribute | `<installed macro> latest_market_cap_tag(entity_name)` | `scalar` | `entity_name` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `stake_pct_normalized` | certified SQL attribute | `<installed macro> stake_pct_normalized(value_num, unit)` | `scalar` | `value_num; unit` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
| `supply_chokepoint_score` | certified SQL attribute | `<installed macro> supply_chokepoint_score(supplier_name)` | `scalar` | `supplier_name` | read-only SELECT over the store's existing tables | NL-to-SQL proposal S2 (this module's registry) |
