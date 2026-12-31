# Ontology — master reference

The normative front door for the repository's ontology layer: the
controlled vocabularies, the binding decisions, and the map of where
live truth lives. Scope = the SQLite store's semantic conventions
(`memory/research.db`), the OKF frontmatter vocabulary, and the derived
DuckDB cache's contract with them.

**The anti-drift contract (read before editing):** membership of a
vocabulary is normative and lives here; **magnitudes — row counts,
census sizes, fill rates — never live here** (they live in
`db_schema.md`, measured against the registry). Code registries are the
executable truth; this document restates them for humans, and the
roster-drift static check (qa-gated) fails when the two disagree in
either direction.

## 1. Posture — conventions, not runtimes

SKOS, W3C ORG, PROV-O Starting Point, and the W3C n-ary Pattern 1 are
adopted as **pure table/field conventions** on SQLite + OKF Markdown —
no RDF store, no SHACL/ShEx execution, no OWL imports. FIBO (MIT) and
schema.org (CC-BY-SA) are cited glossaries for borrowed names; GICS is
proprietary (opaque mapping target only); GDM/OXL are confabulations
(never cite). Full research record: `doc/improvements/` (proposals), `completed.md` (run log); execution history:
`doc/improvements/archive/database/ontology_convention_stack.md`
(#234); citations and licenses: `doc/reference/ontology_glossary.md`.

## 2. Vocabulary rosters

Each roster below sits inside `<!-- roster: name -->` …
`<!-- /roster -->` markers. Rosters marked **gated** are diffed against
their code registry by the `Ontology doc rosters` check in
`helpers/validators/static_checks.py` (a registry change and its doc
update must land in the same change). Others are documented-only until
a shared constant exports cleanly (deferred, ontology_governance §7).

### 2.1 Edge types — dyadic relation vocabulary (gated)

Registry: `_KNOWN_EDGE_TYPES`
(`helpers/misc/database_integrity_check.py`) — the 20-type vocabulary,
check-gated against this doc. (`EDGE_REGISTRY` in
`helpers/graph/query.py` is the DuckDB-materialized SUBSET, not the
vocabulary.) Endpoint conventions and per-type semantics:
`doc/design/db_schema.md` §graph_edges, `doc/design/graph_design.md` §4.

<!-- roster: edge_types -->

- competes_with
- jv_with
- same_group
- associate_of
- promoted_by
- controlled_by_kmp
- supplier_to
- customer_of
- acquired
- subsidiary_of
- co_mentioned_in
- belongs_to
- exposed_to
- cited_in
- semantic_peer
- invested_in
- home_country
- listed_in
- listed_on_index
- rated_by
- regulated_by
- approved_by
- penalized_by
- studies
<!-- /roster -->

**`home_country` / `listed_in` split (2026-12-04, ticker/exchange
normalisation S2).** `listed_in` was company → country with a listing
name; it is now company → exchange (`entity_type='exchange'`, full venue
name — "National Stock Exchange", "Nasdaq"…), and the country layer moved
to `home_country`. Both are ticker-suffix derived
(`helpers/core/countries.py`, producer `helpers/graph/derive_countries.py`,
in `make maint` + the refresh-chain tail); the 930 legacy country rows
were retyped in place. Venue hubs are excluded from chains/PPR ranking
alongside `listed_on_index`.

**Retired (2026-10-19): `part_of`/`has_company`.** The §8-R3 gate
(entry 234; hyperedge absorption) is CLOSED — measured 2026-10-18, all
1,207 `part_of` sources and all 1,207 `has_company` targets sat inside a
sector hyperedge, with zero asymmetry. Sector membership is now CANONICAL
in `hyper_edges`/`hyper_incidences` (the `sector` family) and the dyad
pair is **projected on read**, never stored: `helpers/graph/query.py`
rebuilds both directions into `e_belongs`/`e_has` and the walk substrate,
so the label stays valid downstream (`_EDGE_SEMANTICS`, the frontend
palette, `analytics._MEMBERSHIP_TYPES`) while no `graph_edges` row carries
it. Endpoint conventions and per-type semantics:
`doc/design/db_schema.md` §graph_edges, `doc/design/graph_design.md` §4.

**`subsidiary_of` tightened (2026-10-25, graph_relational_depth R6a).**
VIGIL rows mint only on strict filer-claimed-control vocabulary — the
ordered `classify_relationship` ladder in
`helpers/maintenance/related_party_sync.py`, SQL-mirror parity-pinned:
personnel and related-party-of-subsidiary texts drop, sibling
descriptions ("Subsidiary of (Ultimate) Holding Company", "Fellow
Subsidiary") rehome to `same_group`, strict positives (incl. the
`subsidary` typo, step-down/indirect variants) and plain holding-co
keep. One-time backfill cured the live store: 10,752 → 7,407 rows
(7,332 VIGIL keeps + 75 non-VIGIL), `same_group` grew to 10,382;
read-side strict filters (metapath `_STRICT_OWNERSHIP_REL`) remain
defense-in-depth.

**`invested_in` = the participation family (2026-10-25, R6b).** Stakes
live in `properties` — `stake_pct` percent on the shp filings leg,
`pctHeld` fraction on the yfinance leg; `shareholding_sync.stake_pct_of`
normalizes both to percent (the weight column is mixed-kind ranking
across legs, never a stake). Structural shareholding-page rows
(subtotals, totals, equation lines, subcategory labels) carry
`properties.category_holder=true`, stamped at mint in both holder lanes
(`is_category_holder`). Control arrives ONLY via `subsidiary_of`: named
holders at ≥50% promote as `derive:shareholding_majority:*` edges
(`reconcile_majority_ownership`, standing after every holder-sync
apply); sub-50 control is promoter-coalition closure (R3), not single
majorities. `invested_in` is deliberately routed into NO metapath
family — not even `any`: minority stakes connect everything.

### 2.2 Symmetric edge types — one row, `source LE target` (documented)

<!-- roster: symmetric_edge_types -->

- co_mentioned_in
- competes_with
- jv_with
- same_group
- semantic_peer

<!-- /roster -->

### 2.3 Canonical event types — the temporal spine (gated)

Registry: `CANONICAL_EVENT_TYPES`
(`helpers/validators/static_checks.py`). `events` is the canonical
temporal spine (D-O2); `event`/`jv` hyperedges are derived projections.
`earnings` is deliberately absent (no reliable date source; deferred to
the D8 transcripts lane).

<!-- roster: canonical_event_types -->

- acquisition
- guidance
- jv
- management_change

<!-- /roster -->

### 2.4 Event participant roles (documented)

Registry: `EVENT_ROLE_BY_TYPE`
(`helpers/graph/derive_event_participants.py`, imported by
`helpers/graph/derive_hyperedges.py` for facets) — acquisition →
acquirer/target, jv → partner/partner, guidance → issuer (counterparty
carries no row), management_change → subject (counterparty carries no
row). Unmapped event types carry NO participant rows (never
confabulated). Since the `event_participants` store (v16, S4), these
roles live as `event_participants.role` rows written by
`make derive-event-participants`; the role vocabulary:

<!-- roster: event_roles -->

- acquirer
- issuer
- lead_partner
- partner
- seller
- subject
- target

<!-- /roster -->

### 2.5 Hyperedge types — incidence store vocabulary (documented)

`hyper_edges` over `hyper_incidences` (star store; HIF/Arrow lanes per
entry 233). Roles/validity facets on incidences per entry 234 S4.

<!-- roster: hyperedge_types -->

- country
- demerger
- edition
- event
- event_deal
- group
- index
- industry
- jv
- merger
- org_membership
- promoter_coalition
- sector
- sub_sector
- subsidiary
- supply
- theme

<!-- /roster -->

`index` (hgx_over_dyads S2, 2026-10-30): index membership, star-shaped —
label = the index name, members = the listed companies. Regrouped from
the dyadic `listed_on_index` edges (one-directional company → index, so a
symmetric regroup was rejected): at landing, 6,615 dyads
compressed 116× into 57 hyperedges, 1,274 distinct members, 753 of them in
≥2 indexes. Live 2026-12-05: 54 index hyperedges / 6,346 open incidences
(the 2026-11-13 alias fold took 57 → 53; the largest set is now Nifty 1000
at 1,005 members), regrouped from 6,627 `listed_on_index` dyads of which
281 are closed with `valid_to` by the index-vintage sweep. Written only by
`helpers/graph/derive_hyperedges.py` from the
dyadic store. Caveat that bounds expectations: 8 of the 57 indexes
exceed the community-fit giant threshold (`max_frac=0.25`) and are
dropped from any `hypermmsbm_community` fit — the family is
centrality/query-first (the s-walk lanes measured healthy on it), not a
guaranteed community lane. The dyad type itself stays excluded from the
dyadic centrality projection (hub-noise ruling, 2026-09-19) — that
exclusion is about dyadic degree hubs, not the incidence family.
CENTRALITY SLOT DECISION (graph_lane_unlocks S3, 2026-10-31): `index`
stays OPT-IN for `hyper_centralities` — measured head-to-head on the
live store, adding the 49 surviving index hyperedges to the default
scope collapses s_betweenness into a flat 0.110871 tie across the top-10
(shared-index membership plateaus the s-walk profile) while the default
scope's served ranking genuinely differentiates (0.116–0.174). Also the
giant set shifts with the node universe (6 of 8 giants exceed 25% of the
1,212-node default universe vs 8 of 8 on the 762-node index-only one).
Run `--sources …,index` deliberately; do not add it to
`recompute-hyper`.

`subsidiary` / `supply` (hgx_over_dyads S4, 2026-10-31): the tree/portfolio
families, star-shaped by construction — `subsidiary`: label = the parent,
members = its subsidiaries (at landing 7,419 `subsidiary_of` dyads → 382
portfolios at k≥3, largest 227, 19× compression); `supply`: label = the
buyer, members = its suppliers (at landing 16,696 `supplier_to` dyads → 620
portfolios at k≥3, largest 222, 27×). Live 2026-12-05, after the RPT
replay: 17,357 `subsidiary_of` dyads → 1,450 portfolios (largest 185) and
18,286 `supplier_to` dyads → 688 portfolios (largest 212). Deferred from
the S2/S3 wave for lack of a consumer; registered
+ applied as standing structure with that consumer gap still open — OPT-IN
for centrality lanes (index doctrine: run `--sources …,subsidiary,supply`
deliberately; not added to `recompute-hyper`). Unlike `index`, the largest
portfolios sit far below the community-fit giant threshold on their own
family universes (~7.2k / ~9.1k nodes), so the degeneracy guard is not
expected to bite. Underlying dyads stay centrality-visible (distributed —
no single mega-hub like the index rosters).

`merger` / `demerger` (merger_demerger_hyperedges S1, 2026-10-21): the
n-ary corporate-structure families. A merger is A + B (+ …) → survivor C,
where the SURVIVOR is a member of the fact — the dyadic shape the corpus
carried before ("A merged with B", extracted as a reverse `acquired`
edge) cannot hold the entity that exists after the merger. A demerger
(parent → spun-off child) is not a dyad at all. Both live in the
incidence store: one `hyper_edges` row per fact
(`UNIQUE(edge_type, label)`) plus one `hyper_incidences` row per member,
carrying the family role — `constituent` / `resultant` for `merger`,
`parent` / `resultant` for `demerger`. Roles are per-family and are NOT
part of the `event_roles` roster above (same discipline as
`org_membership`'s promoter/holder): the vocabulary is code-side
(`helpers/graph/hyperedge_types.py`), gated against this roster by
`static_checks` and against the live rows by the integrity gate
(`check_hyperedge_types`). `hyper_edges.edge_type` carries no DDL CHECK —
a new family is a registry entry, not a migration — and the lane-written
facts come only from `helpers/graph/derive_merger_hyperedges.py` off the
triage decisions journal (a fact exists only after a human accepted it).
Live 2026-12-05: 3 `merger` / 19 `demerger` hyperedges. The demerger family
grew from 2 rows on 2026-12-04 (completed splits plus announced/in-progress
ones), and 16 of the 19 rows are hand-authored — `source_ref`
`manual:demerger:2026-12-04` or `manual:reclassify:2026-12-04` — with 13
still undated.
The dyadic graph is untouched: no `graph_edges` row is written here.

`org_membership` (person_ontology_spine S3, 2026-10-19): the
ORG-Membership convention view over the SHP lane — label = company,
members = person holders, `hyper_incidences.role` ∈ {`promoter`,
`holder`} with `weight` = stake percent and `valid_from` = filing
period. Written only by `helpers/graph/derive_org_membership.py` from
the person→company `invested_in` dyads (which stay: they are the
economic edge and the ingest-side truth); 34 companies / 287 members at
activation (unchanged on 2026-12-05: 205 `promoter` + 82 `holder`).
Membership roles are NOT part of the `event_roles` roster
above — different vocabulary, different lane.

`group` WIDENED (hgx_over_dyads S3, operator direction 2026-10-30 —
widen `group` rather than mint a 13th family): the family now holds two
kinds of sets that cannot collide because the RPT labels are filer
source-refs (`vigil:rpt:<SYMBOL>`) while the curated ones are group
names (`Tata`):

- curated corporate groups, as before — keyed on the dyad's
  `$.group` property (8 such sets live on 2026-12-05);
- RPT disclosure sets — "everything declared in one company's
  related-party filing", ONE set per filer keyed on `source_ref`
  (498 filers / ~10.7k member incidences at landing; 602 filer sets on
  2026-12-05, the whole `group` family at 671 hyperedges / 19,175
  incidences over 24,729 `same_group` dyads). The
  normalised relationship class rides `hyper_incidences.role`
  (written by the `--roles` pass); a (filer, member) pair seen under
  several classes (~3% of pairs, measured — carried by direction-swapped
  dyads, since `graph_edges` is UNIQUE(source, target, edge_type))
  takes the DOMINANT folded class (most dyads, tie → lexicographically

  smallest), so the role is deterministic across runs.

Lane contract (B0 ruling, 2026-11-11): the vigil labels are a
**disclosure-scope** lane — what one filer declared in one filing season —
not corporate families; never read `vigil:rpt:<SYMBOL>` membership as one
family, and no algorithmic merge of the two populations survives measurement
(proposal graph/rpt_attribution_filer_resolution_and_group_family.md §2.6).
Real corporate families belong in the curated lane — the 8 `$.group` dyad
sets plus the S6 `family:<name>` lane (built 2026-11-12): git-tracked seeds
in `helpers/misc/family_seeds.json`, widened into `group` by
derive_hyperedges under `family:<name>` labels, each member validated
against entities so a seed typo is dropped and printed (never minted), and
prune-converged — removing a seed prunes its hyperedge on the next run.
Growing a family is an operator curation edit to that seed file. Seeds v2
(2026-11-12, operator mode-1 core-only blessing) grew the lane to 290
members — Tata 233, Adani 24, Bajaj 18, Hinduja 4 (incl. the ruled fact
that Ashok Leyland's parent is Hinduja Automotive), Aditya Birla 4,
Muthoot Pappachan 3, RP Sanjiv Goenka 2, TVS 2 — each family unioned with
the members declared by ≥2 distinct filers in
`bench_data/family_curation/review_sheet.md`. Live 2026-12-05: 37
`family:<name>` sets — largest `family:Tata` 235, `family:DLF` 213,
`family:EMBDL` 187, `family:MOTHERSON` 179, `family:HCLTECH` 130 — plus
24 `mnc:<parent>` sets from the MNC arm lane (2026-11-13), built from
foreign-parent filer labels (`mnc:Siemens AG` 232, `mnc:Honeywell
Automation` 158, `mnc:Schneider Electric` 155, `mnc:Hitachi Energy` 133).

  Ruling 2026-11-08 (group-triage census, algorithms_adoption_sweep S3
  follow-through; report:
  `bench_data/group_triage/group_triage_report.md`): KEEP BOTH
  populations (option b). The full-incidence census measured the
  RPT-set cross-edge overlap as real-but-by-construction — 169 pairs
  share ≥4 members, resolving to 27 business-group constellations
  (Tata ×14 filers, Aditya Birla ×7, Adani ×6; k=3 norm_delta +30.58)
  because group-affiliated filers disclose the whole group. Curated
  redundancy is bounded and recorded: `Tata`'s 7 members are all
  covered by the RPT union, `Adani`'s 2/2 — while `Bajaj`/`TVS` have
  no RPT coverage and are kept precisely because the derivation
  cannot see them. No retirement, no constellation-derived edges, no
  schema change; the populations are already separable by
  `source_ref` (`vigil:rpt:<SYM>` prefix vs `$.group` provenance).

The relationship vocabulary is case-folded, not canonicalised:
`normalise_relationship` (`helpers/graph/derive_hyperedges.py`) folds
Fellow Subsidiary / Fellow subsidiary / Fellow Subsidiaries / Fellow
Subsidiary Company to one class (per-word plural fold; free-text
one-offs like "Subsidiary of Tech Mahindra Limited" pass through
folded). Fold provenance is printed by every derive run — 1,545 raw
(filer, class) pairs → 1,450 folded at activation (2026-10-30); 640
distinct classes over 14,965 role-tagged `group` incidences on 2026-12-05
(4,210 `group` incidences untagged). The
proposal's original shape — class-split sets, one label per
filer:class, exact per-incidence roles — is a one-line keying change
away if the dominant-class rule proves too coarse. Convergence (graph_lane_unlocks S2, #460): apply is still ADD/UPDATE
only, but `group` now converges like the event family in
`derive_hyperedges.py`'s apply path — `prune_stale_group_edges` drops
whole labels the collector no longer produces (a filer that stopped
reporting, an edited curated `$.group` dyad; live at landing: 1 stale of
507 dropped) and `compact_group_membership` drops member incidences with
no current dyad under a surviving label (`family:*`/`mnc:*` seed labels
are exempt from the member-level compaction).

### 2.6 Entity types (documented)

`person` exists as an entity type (opened by the SHP-holder lane #267
and `person_resolver_lane.md`, executed 2026-09-25 — the hierarchy
ledger's D6 row): 277 person entities live (2026-10-18), 287
`invested_in` edges. The quote-speaker half of D6 is RETIRED
(`person_ontology_spine` S2, 2026-10-19): speakers are resolved at
SPEAKER level through the `speaker_identity` map (1,419 aliases; 985
linked to persons after the operator-sanctioned `--mint` minted 973 new
person entities — 277 → 1,250 — resolving 5,743 of 6,269
speaker-bearing quotes; `v_quote_speaker` resolves every quote with
zero per-row writes), so `quotes.speaker_*` stays verbatim string data
while identity is answered by the map. Unmatched strings stay
strings and are counted, never fuzzy-merged (NEVER-MERGE ledger: an HUF
never merges into an individual, #293). ORG Membership/Post/Role stay
keyed on the DIN lane (MCA bulk 403; no appointments source).
Spine proposal filing the full resolution:
`../improvements/archive/database/person_ontology_spine.md` (2026-10-18).

<!-- roster: entity_types -->

- company
- country
- edition
- exchange
- index
- institution
- paper
- person
- research_topic
- sector
- sub_sector
- super_sector
- theme

<!-- /roster -->

`exchange` joined 2026-12-04 with the `home_country`/`listed_in`
split (§2.1): venues are entities of their own kind, not countries.
The roster is documented-only (no shared code constant exports the
live `entities.entity_type` set), so it is verified against the store
rather than gated: `memory/graph.duckdb` `v_node.kind` carries exactly
these kinds.

**Literature trial lane (2027-01-01, paper_graph trial).** `paper` and
`research_topic` are ranking-excluded kinds (venue-hub precedent): they
stay visible to direct-neighbor queries and a dedicated paper view, but
never enter centrality/PPR/metapath-family computation, so existing
company scores cannot move. Metadata authority stays in
`memory/papers.duckdb` (`papers`/`paper_ids`); the graph side stores only
identity (`paper:<work_id>`, `topic:<id>`), identifiers, and `studies`
edges. Node names are stable prefixes `paper:`/`topic:`; no entity DDL
change (no `agent_id`/`source_tier` on `entities`). Promotion to a SKOS
`research_method` concept scheme is the later, separate path.

### 2.7 Concept schemes (documented)

The 9 `entity_tags` namespaces plus the three non-tag schemes (`industry`
from live hyper-edge labels, `super_sector` from the taxonomy trio,
`nic2008` from the vendored NIC-2008 seed). Registry: `_TAG_NAMESPACES`
+ `_EXTRA_SCHEMES` (`helpers/misc/seed_concepts.py`); `nic2008` lives in
its own converger (`NIC2008_SCHEME_ID` in `helpers/misc/seed_nic2008.py`)
with a five-level section→subclass broader chain — the two convergers own
disjoint `seed:` source-ref domains (the `seed:nic2008/%` carve-out).
Crosswalks live ONLY in `concept_mappings` (D-O1).

<!-- roster: concept_schemes -->

- business_model
- entity_type
- geography
- holding_company
- industry
- investment_theme
- market_cap
- nic2008
- risk_investment
- sector
- subsector
- super_sector

<!-- /roster -->

### 2.8 CHECK-constraint enums (gated — `helpers/core/vocab.py`, #244c)

Registry: `helpers/core/vocab.py` exports MATCH_TYPE_VALUES /
IDENTIFIER_TYPE_VALUES / SOURCE_TIER_VALUES / CONCEPT_STATUS_VALUES;
the DDL CHECK clauses (seed_concepts, backfill_identifiers,
backfill_row_provenance) build from the same constants, so a value
change must land in all three places at once. (Gating was deferred at
filing, ontology_governance 244c; joined the gated rosters
2026-09-19.)

From the canonical DDL (`helpers/core/db.py`, `helpers/core/cin.py`,
entry-234 slices):

match_type (concept_mappings, SKOS):

<!-- roster: match_type_values -->

- broadMatch
- closeMatch
- exactMatch
- narrowMatch

<!-- /roster -->

identifier_type (entity_identifiers; `cin` on entities is parsed into
facets, registry rows carry history):

<!-- roster: identifier_type_values -->

- alias
- arxiv
- cin
- cik
- doi
- figi
- isin
- lei
- llpin
- openalex
- pmid

<!-- /roster -->

entity_resolution_status (non-terminal triage gaps; never a re-probe
exclusion):

<!-- roster: resolution_status_values -->

- ambiguous
- conflict
- same-issuer
- unmatched
- unresolved

<!-- /roster -->

source_tier (row provenance; `regulator` reserved, no producer yet):

<!-- roster: source_tier_values -->

- derive
- external
- manual
- migration
- regulator

<!-- /roster -->

Concept lifecycle status (concepts/concept_mappings, lands with S1 of
ontology_governance): `candidate` → `active` → `superseded`; seed-owned
rows supersede (never delete) when the roster drops them, resurrect on
re-add; promotion via the validated `--promote` surface.

<!-- roster: concept_status_values -->

- active
- candidate
- superseded

<!-- /roster -->

## 3. Binding decisions (D-O1 … D-O6)

From the assessment memo §10.3 — binding, supersede conflicting prose
anywhere else:

| ID | Decision |
|---|---|
| D-O1 | One crosswalk home: `concept_mappings` rows only; no match-id columns on `concepts` |
| D-O2 | `events` stays the canonical temporal spine; event/jv hyperedges remain derived projections; n-ary participants land on `hyper_incidences`, never a parallel `event_participants` table |
| D-O3 | No fake confidence: no `confidence` columns until a calibrated producer exists; `source_tier` enum carries the trust story |
| D-O4 | Identifier homes: `entities.cin` + five parsed facets for segmentation; the registry (`entity_identifiers`, CHECK-constrained types) for lei/cik/isin/llpin/alias/figi |
| D-O5 | Slice order for convention work: hygiene → provenance → concepts → identifiers → n-ary → glossary |
| D-O6 | India caveats on record: NIC-2008 vintage (next-NIC/ISIC-5 watchpoint), MCA bulk access paid, AOC-4 XBRL coverage gaps |

## 4. Writer / reader obligations

Every ontology artifact names its producer script and its reader or
check — an artifact without both is cut (the §10.4 doctrine). Current
table (extend in the same change as any new artifact):

| Artifact | Writer (named) | Reader / check (named) |
|---|---|---|
| `provenance_agents` + `agent_id`/`source_tier` | maint-full PRE_FULL converger (`backfill_row_provenance.py`); derive scripts stamp at write time | `check_provenance_coverage` (advisory %) |
| `concept_schemes`/`concepts`/`concept_mappings` | `seed_concepts.py` (PRE_FULL, supersede/upsert); scheme `nic2008` + its 2,067 concepts: `seed_nic2008.py` same slot (disjoint source-ref domain) | `check_concepts` advisories; `subtree()` closure; roster-drift static check (this doc) |
| `entities.cin*` + `entity_identifiers` | `backfill_identifiers.py` converger; `--set-cin`/`--set-id` validated writes; `fold_identifiers.py` (ISIN/CIK/FIGI); triage `cin=<CIN>` funnel | `check_identifiers`; `/api/resolve` |
| `entity_resolution_status` | `fold_identifiers.py --persist-status`; `enrich_relations.py --resolution-classify` | `snapshot_db.py`; operator triage (`[resolution]` report) |
| `figi_instruments` (`sources.duckdb`) | `fold_identifiers.py --figi --apply` (OpenFIGI metadata) | `exchange_sync`/identifier consumers; snapshot manifest |
| `hyper_incidences.role/valid_from/valid_to` | `derive_hyperedges --roles` | reconcile_events dry-run report vs `events` |
| Concept `status` columns (S1) | `seed_concepts.py` supersede/upsert; `--promote` surface | `subtree()` active-only; `check_concepts` advisories |
| Ontology change gate (S2) | `ontology_eval_gate.py` over `helpers/misc/ontology_questions.json` | acceptance criteria of ontology-affecting proposals |
| R3 insight tables (`ultimate_parent` / `hidden_connections` / `supply_chokepoints` / `competitive_overlap`) | `derive_relational_insights.py` (`make derive-relational-insights`, dry-run default, idempotent full-replace, content-digest pins) | eval-gate shapes `ultimate_parent_of` / `insight_counterparts` (roster v6, 7 questions) |
| `doc/reference/ontology_glossary.md` | operator/agent edits | doc_query corpus |
| This document | same-change update with any registry change | roster-drift static check (qa-gated) |

## 5. Where live truth lives

| Question | Answer lives at |
|---|---|
| How many rows / entities / fill rates? | `doc/design/db_schema.md` (measured; never transcribed here) |
| Which edge types / event types exist? | The code registries (§2.1, §2.3) — check-gated against this doc |
| Which hyperedge types / roles? | `derive_hyperedges.py` registries (§2.4, §2.5) |
| What does an extractor write? | The extractor module's docstring |
| License/attribution for a borrowed name? | `doc/reference/ontology_glossary.md` |
| Why was X decided? | Design decision records (`doc/improvements/` proposals, `completed.md` run log) |
| Is the derived cache fresh? | `memory/graph.duckdb` `_SCHEMA_VERSION` + snapshot manifest (not this doc) |

## 6. Governance of this document

- Roster updates land in the **same change** as their registry change —
  the qa-gated roster-drift check enforces it (loader table: edge types,
  canonical event types; joins as constants export cleanly).
- New vocabularies join with a marker block; CHECK enums follow the
  §2.8 pattern.
- This document never carries counts, percentages, or dates-as-data —
  those are measurements belonging to `db_schema.md` or `completed.md`.
- Citation policy for borrowed names (SKOS/ORG/PROV-O/FIBO/schema.org)
  is fixed in the glossary; borrowed names in code carry the citation in
  the module docstring.
- Ontology-affecting changes run the eval gate:
  `helpers/misc/ontology_eval_gate.py` over the frozen set
  `helpers/misc/ontology_questions.json` (the §2 rosters pinned as
  answerable row-sets) — operating procedure, coverage map, and
  rebaseline flow in `doc/procedures/ontology-gate.md`.

Borrowed vocabulary names (prefLabel, exactMatch, subOrganizationOf,
wasGeneratedBy, …) are used per `doc/reference/ontology_glossary.md`
with W3C/EDM/schema.org attribution.
