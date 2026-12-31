---
title: "Paper graph nodes, PROV-O provenance, and vault brief notes — a bounded trial over the #632 paper corpus"
status: proposed
filed: "2027-01-01"
executed: null
completed_md: null
area: "helpers/graph/paper_graph_trial.py (new), helpers/misc/paper_briefs.py (new), helpers/core/vocab.py, helpers/misc/database_integrity_check.py, helpers/validators/static_checks.py, helpers/validators/frontmatter_schema.py, helpers/validators/verify_notes.py, helpers/maintenance/rebuild_note_search.py, doc/design/ontology.md, doc/okf/frontmatter.paper.v1.json (new), findata/References/Papers/ (new generated tree), memory/research.duckdb, memory/graph.duckdb"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Paper graph nodes, PROV-O provenance, and vault brief notes — a bounded trial over the #632 paper corpus

**Date:** 2027-01-01 · **Status:** PROPOSED ·
**Area:** new `helpers/graph/paper_graph_trial.py` + `helpers/misc/paper_briefs.py`,
ontology/OKF registration sites, new generated vault tree
`findata/References/Papers/`, live `memory/research.duckdb` + projected
`memory/graph.duckdb`.

## 1. Motivation

The #632 arc (completed.md #632, archived proposal
`literature_grounding_and_run_memory_2026_12_31.md`) landed the paper
archive (`memory/data/literature/`), the `memory/papers.duckdb` search
sidecar (22 papers / 60 ids), the run-memory ledger, and the opt-in
`papers` / `runs` master-query legs. The operator then asked whether
OKF/ontology needed enhancement for this work, and on 2027-01-01 asked
for a proposal to:

1. model a paper as a **graph entity / node** in a bounded trial and
   capture its metadata on the graph side;
2. test the usefulness of the deferred **S5 grounded brief** as
   **vault notes** (not only `outputs/` exports);
3. include the **PROV-O provenance chain** end to end in the trial;
4. "let's see" — measure before committing to a permanent ontology
   expansion.

The earlier OKF/ontology answer still holds for the *search* legs:
papers/runs are sidecars with their own DDL
(`schema/duckdb/papers.sql`, `schema/duckdb/run_memory.sql`), and OKF
governs vault-note frontmatter (`doc/okf/README.md:1-3`). This proposal
covers the **optional next step** — connecting that sidecar to the
knowledge graph and the vault — as a reversible, measured trial rather
than a permanent roster expansion.

## 2. Evidence (measured 2027-01-01, this box)

| Surface | Measured fact | Implication |
|---|---|---|
| `memory/papers.duckdb` | 22 papers; `papers` row carries `work_id, title, abstract, authors, year, venue, doi, arxiv_id, pmid, openalex_id, url, source, raw_path, content_hash`; `paper_ids` holds 60 alias rows | Metadata capture needs **no new sidecar columns**; the graph side should reference `work_id`, not duplicate metadata |
| Company-overlap probe (read-only, vault filenames 1,225 names vs title+abstract) | 4/22 papers matched a vault name, and **all 4 are generic-word false positives**: `Amazon` in the SemEval answer-selection paper, `Target` in LinkQ, `Diversified` in the unmanned-systems KBQA paper, `Technology` in the DeFi GNN paper | Auto-minting `studies` edges to Indian listed companies would produce ~0 true edges. **Do not build company linking on name match** |
| Theme roster (`entities` where `entity_type='theme'`, live `research.duckdb`) | 12 themes, all investment/business: `API_Manufacturing`, `Battery_Energy_Storage`, `Beverage_Portfolio`, `China_Plus_One`, `Data_Center_Infrastructure`, `Defense_Indigenization`, `EV_Transition`, `Electronic_Manufacturing_Services`, `Make_In_India`, `PLI_Scheme`, `Premiumization`, `Renewable_Energy` | The methods corpus maps to essentially **none** of the existing themes; the missing graph layer is *research method/topic*, not another company edge |
| Method-term coverage over the 22 abstracts/titles | question answering 10, large language model 7, knowledge graph 5, financial 5, graph neural network 4, embedding 3, retrieval augmented 2, fraud 1, supply chain 1, multi-agent 1 | A small curated topic vocabulary (~8–12 topics) covers the corpus deterministically |
| `schema/duckdb/research.sql:16` | `entities("name" PK, entity_type, created_at, file_path, last_updated, normalized_name, sector_classification, ticker, cin*)` — **no `agent_id`, no `source_tier`, no `properties`** | Entity provenance rides `file_path` + identifier `source_ref` + outgoing edges; do not ALTER `entities` in a trial |
| `schema/duckdb/research.sql:26` | `graph_edges(source, target, edge_type, weight, properties VARIANT, valid_from, valid_to, source_ref, symmetric, created_at, agent_id FK→provenance_agents, source_tier, UNIQUE(source,target,edge_type))` | Edges already carry the full PROV-O stamp surface; the trial needs no edge DDL change |
| `schema/duckdb/research.sql:18` | `entity_identifiers(entity_name, identifier_type, identifier_value, namespace, valid_from, valid_to, source_ref, …)` — **no CHECK on `identifier_type` in the live DDL** | Adding `doi`/`arxiv`/`pmid`/`openalex` is a vocab + doc-roster change, not a table migration |
| `helpers/core/vocab.py` | `IDENTIFIER_TYPE_VALUES = ("alias","cin","cik","figi","isin","lei","llpin")`; `SOURCE_TIER_VALUES = ("derive","external","manual","migration","regulator")` | New identifier kinds join the gated tuple + ontology §2.8 roster in the same change |
| `helpers/misc/database_integrity_check.py:77-104` | `_KNOWN_EDGE_TYPES` = **23** stored edge types (measured 2027-01-01; `exposed_to`, `cited_in`, `semantic_peer`, `home_country`, `listed_in`, `approved_by`, …); ontology.md §2.1 roster also has 23 and the static gate enforces parity; integrity check counts `relations` rows whose type is outside the tuple as unknown | A new `studies` edge type must register in the tuple **and** the doc roster or integrity/static checks go red |
| `helpers/validators/static_checks.py:2899-2930` | `roster_registry_sources()` gates ontology.md §2.1 edge roster against `_KNOWN_EDGE_TYPES`, §2.8 identifier/source-tier enums against `vocab.py`; entity types are **documented-only** (ontology.md §2.6, verified against `v_node.kind`, not a code enum) | Adding an entity *kind* is a doc-roster edit; adding an edge/identifier value is a code+doc gated change |
| Graph projection | `make graph-rebuild` → `helpers/graph/query.py rebuild` (Makefile:492-494) rebuilds `memory/graph.duckdb` from the canonical research store; `schema/duckdb/graph.sql:49` `v_node(id,name,kind,…)`; `helpers/graph/edge_projection.py` owns the retired-pair projection | Trial writes land in `research.duckdb`; a cache rebuild makes them visible to graph readers |
| Served store | quack child serves `memory/research.duckdb` (observed PID 327265, port 9495, discovery `memory/.quack.json`); AGENTS.md mandates `helpers.core.db.connect()` for all `memory/research.db` writes | Trial writer must use the shared connect/wire path; never file-write a served store; stop quack only if a leg is actually blocked, per gates.md |
| OKF / note indexing | `helpers/validators/frontmatter_schema.py:73-99` `DIR_TO_TYPE` (line 73) + `SCHEMA_FILES` (line 83); `helpers/maintenance/rebuild_note_search.py:187-196` prefix→doc_type map (`Companies/`, `Sectors/`, `Super_Sectors/`, newsletters, `Misc/`); `helpers/validators/verify_notes.py:506` `_check_permalink_prefix` with per-type branches | A new `References/Papers/` tree needs one registration line in each of three places plus a new schema JSON |
| Run linkage | `run_memory.runs` (`schema/duckdb/run_memory.sql`) has `run_id PK, kind, command, commit_sha, status, session_id, message_ref, outcome_summary, …`; #632 added `convo_paper_refs` and `convo_query.py --paper` | Briefs can list the conversations and (after the next convo harvest) the exact apply run that produced them |
| Frontend | `frontend/src/views/graphRenderer.ts`, `frontend/types/api.ts`, `frontend/types/schemas_valibot.ts`, `frontend/tests/guards.test.ts` reference edge types including `semantic_peer` | A new edge label needs a palette/schema/guard check, or explicit tolerance of unknown labels |

**What the evidence says:** the paper corpus is a *methods* corpus. Its
graph value is not paper→company edges; it is (a) a stable identity anchor
with standard identifiers, (b) a small curated research-topic layer,
(c) human-readable vault briefs that join abstract + graph links +
conversation/run provenance, and (d) a complete PROV-O chain showing
where every node, edge, and note came from. The trial builds exactly
that narrow slice and measures whether it is used before any permanent
ontology promotion.

## 3. Naming and ontology decisions (recommendations; open in §9)

- **Paper node name:** `paper:<work_id>` — e.g.
  `paper:arxiv:2506.06962`, `paper:doi:10.48550/arxiv.2311.11944`.
  Stable, collision-free, prefix-greppable, and independent of title
  churn. The human title stays in `papers.duckdb` and the brief note.
- **New entity kinds (documented-only §2.6):** `paper` and
  `research_topic`. Neither gets a `vocab.py` enum because entity types
  are not CHECK-gated; both get roster bullets in ontology.md §2.6.
- **New edge type (gated §2.1):** `studies` — paper → research_topic
  (and, only when real evidence exists, paper → company/theme).
  Non-symmetric, weight 1.0, `source_ref = paper:<work_id>`.
- **Identifier kinds:** extend `IDENTIFIER_TYPE_VALUES` with `doi`,
  `arxiv`, `pmid`, `openalex` and the ontology §2.8 roster. These are
  the same class as `is in`/`figi` and the live table has no CHECK to
  migrate.
- **Topic layer in the trial:** `research_topic` **entities** minted
  from a small curated mapping file, not a new SKOS scheme. The
  ontology-pure end state — a `research_method` concept scheme in
  `concepts`/`concept_schemes` with `concept_mappings` — is the
  *promotion path* if the entity-layer trial is used; it is not built
  now.
- **Ranking isolation:** `paper` and `research_topic` nodes are excluded
  from centrality/PPR/metapath-family computation the same way venue
  hubs and `listed_on_index` are today (ontology.md §2.1 venue-hub
  note), so the trial cannot move existing company scores. They remain
  visible to direct-neighbor queries and a dedicated paper view.

## 4. Design — slices

### S0 — Read-only spike (DONE 2027-01-01; numbers in §2)

The overlap/term/roster probes above were run read-only against
`papers.duckdb`, `research.duckdb` (via `helpers.core.db.connect`), and
the vault filename set. No writes. The decisive result: zero true
company overlap, strong method-term coverage → topic layer, not company
linking.

### S1 — Ontology + identifier registration

- `helpers/core/vocab.py`: append `doi`, `arxiv`, `pmid`, `openalex` to
  `IDENTIFIER_TYPE_VALUES` (keep tuple order; add a comment that these
  identify literature works, not issuers).
- `doc/design/ontology.md`:
  - §2.1 edge roster: add `studies` with one-line semantics
    ("paper → research topic/entity it studies; trial lane
    paper_graph_trial, source_ref `paper:<work_id>`");
  - §2.6 entity roster: add `paper`, `research_topic`;
  - §2.8 identifier roster: add the four values;
  - add a short "Literature trial lane" paragraph near §2.6 recording
    that paper/topic nodes are ranking-excluded and that metadata
    authority stays in `papers.duckdb`.
- `helpers/misc/database_integrity_check.py:_KNOWN_EDGE_TYPES`: add
  `"studies"` with a trial-lane comment.
- Check every other edge-type registry the static gate or runtime uses
  (`helpers/graph/query.py` `EDGE_REGISTRY` materialized subset,
  `helpers/graph/igraph_bridge.py:86` `KNOWN_EDGE_TYPES`,
  `frontend/src/views/graphRenderer.ts`, `frontend/types/api.ts`,
  `frontend/types/schemas_valibot.ts`,
  `frontend/tests/guards.test.ts`) and update only those that would
  otherwise reject or mislabel the type; unknown-label tolerance is
  acceptable in the graph renderer if the guard permits it.

### S2 — Graph trial writer (`helpers/graph/paper_graph_trial.py`, new)

Default **dry-run**; `--apply` writes through
`helpers.core.db.connect()` (never a raw `sqlite3.connect`, per AGENTS.md).

- Constants mirroring `derive_merger_hyperedges.py:76-79`:
  `AGENT_ID = "derive_paper_graph_trial"`, name/version/script/as_of.
- `_ensure_agent(conn)`: `INSERT OR IGNORE INTO provenance_agents …`
  with script `helpers/graph/paper_graph_trial.py` and the exact argv in
  `command` (the provenance pattern at
  `helpers/graph/derive_merger_hyperedges.py:294`).
- Load papers from `memory/papers.duckdb` **read-only** (the graph
  writer never writes the paper sidecar).
- Mint one `entities` row per paper:
  `name = paper:<work_id>`, `entity_type='paper'`,
  `normalized_name` = slug, `file_path = raw_path` (the archive JSON
  path; informational — `memory/` is gitignored), `last_updated` now.
- Mint `entity_identifiers` rows for every present identifier
  (`doi`/`arxiv`/`pmid`/`openalex`) with
  `source_ref = paper:<work_id>` and `namespace='literature'`.
- Idempotency: deterministic names + the existing
  `UNIQUE(source,target,edge_type)`; the apply is a scoped full-replace
  of this agent's `studies` edges (delete by `agent_id`/edge type then
  insert), matching other derive lanes.
- `properties` JSON per edge:
  `{"match": "curated_keyword"|"embedding"|"manual", "topic": …,
  "evidence": "<matched term/span>", "matcher_version": "trial-1",
  "paper_work_id": …, "run_id": <best-effort run_memory id or null>}`.
- Print a dry-run/apply report: nodes, identifier rows, topic nodes,
  edges by topic, skipped papers.

### S3 — Curated topic layer + `studies` edges

- New data file `helpers/graph/paper_topics.json` (or `.yaml`):
  ~8–12 topics, each with `topic_id` (snake case), display label, and
  deterministic keyword/regex rules over title+abstract. Initial set
  derived from §2 term counts: `knowledge_graph_qa`,
  `retrieval_augmented_generation`, `graph_neural_networks`,
  `financial_question_answering`, `fraud_detection`,
  `supply_chain_finance`, `decentralized_finance`,
  `multi_agent_systems`, `embeddings_and_similarity`,
  `temporal_knowledge_graphs`.
- Mint `research_topic` entities named e.g. `topic:<topic_id>`
  (same prefix convention as papers).
- For each paper × topic whose rules hit, insert
  `studies(paper:<work_id>, topic:<id>)` stamped as above. A paper may
  study several topics; no edge when no rule hits (never force a topic).
- **No company edges in S3.** An optional S3b embedding-similarity
  probe between paper abstracts and company-note embeddings may produce
  a *review queue* only (threshold + sample), never auto-apply.
- Register `paper`/`research_topic` in the centrality/PPR exclusion
  lists in `helpers/graph/query.py` (and the Onager/igraph path if it
  has its own node filter), following the venue-hub precedent.
- After apply: `make graph-rebuild` (data-only projection), then
  targeted graph smoke (direct neighbors of one paper node; top-50
  centrality unchanged for existing companies).

### S4 — Vault brief notes (`helpers/misc/paper_briefs.py`, new)

One generated OKF note per paper under a **new tree**
`findata/References/Papers/<year>-<slug>.md` (22 notes for the live
corpus). The generator is the only writer; notes carry a `generated:`
stamp and are fully regenerated for the trial (no hand-edited sections
yet; a preserved `## Curator notes` merge can come later if the trial
survives).

- New schema `doc/okf/frontmatter.paper.v1.json`: required
  `title, type:"paper", paper_id (work_id), tags, created,
  last_modified, generated, sources`; optional
  `doi, arxiv_id, pmid, openalex_id, authors[], year, venue, url,
  permalink, stale_after`. `sources[]` holds the raw archive JSON
  repo-relative path plus the canonical external URL (OKF v0.2
  provenance key, `doc/okf/frontmatter_keys.md`).
- Register in `frontmatter_schema.py`:
  `DIR_TO_TYPE["References/Papers"] = "paper"` and
  `SCHEMA_FILES["paper"] = "frontmatter.paper.v1.json"`.
- Register in `rebuild_note_search.py:_DOC_TYPE_BY_PREFIX`:
  `("References/Papers/", "paper")` (before any catch-all; `Misc/`
  stays last).
- Add a paper branch in `verify_notes.py` calling
  `_check_permalink_prefix(..., "/references/papers/")`; permalink
  shape `/references/papers/<slug>`.
- Note body sections, in order:
  1. `# <title>` + one-line citation (authors, year, venue, ids/URL);
  2. `## Abstract` (verbatim from `papers.duckdb`, escaped for Markdown);
  3. `## Topics` — curated topic labels as plain text (topics are not
     vault notes, so **no dead wikilinks**);
  4. `## Graph` — the paper node id, its `studies` edges, and any
     identifier rows, as a small table;
  5. `## Discussed in` — conversation pointers from
     `convo_query.paper_results(work_id)` (session id, message/part ref,
     harness, date) rendered as code/list items, not wikilinks;
  6. `## Runs` — matching `run_memory.runs` rows (command/run id,
     status, commit) when the sidecar is present;
  7. `## Sources` — archive JSON path, external URL, harvest timestamp.
- Wikilinks to existing vault notes are emitted **only** when the
  target resolves through the same vault index the quarkdown exporter
  uses (`helpers/misc/quarkdown_export.py` `VaultIndex`); unresolved
  mentions stay plain text. The generator must emit markdownlint-clean
  output itself — `markdownlint --fix` is never run on `findata/**`
  (AGENTS.md).
- Reuse, do not duplicate: paper lookup from `paper_query`/
  `rebuild_paper_search`, convo links from `convo_query`, run rows from
  `run_query`'s core, and slug/frontmatter helpers from
  `helpers/core/frontmatter.py`.
- Optional (not required for the trial verdict): a `research` preset in
  `quarkdown_export.py` that compiles one brief or the whole
  `References/Papers/` tree to PDF/HTML — this is the original #632 S5
  export path and stays separate from vault-note usefulness.

### S5 — PROV-O chain (first-class, verified)

The repo adopts PROV-O as table/field conventions, not an RDF store
(`doc/local/engineering/unity_catalog_assessment.md:65`). The trial's
mapping:

| PROV-O concept | Trial carrier |
|---|---|
| `prov:Entity` (paper) | `entities` row `paper:<work_id>` + brief `.md` file |
| `prov:Entity` (topic) | `entities` row `topic:<id>` |
| `prov:Entity` (source artifact) | `memory/data/literature/<source>/<id>.json` (`papers.raw_path`) and the external URL inside it |
| `prov:wasDerivedFrom` | paper node/identifiers ← `raw_path` archive JSON ← source URL; brief note ← paper row + `convo_paper_refs` + `runs` |
| `prov:Activity` | harvest (#632), `paper_graph_trial --apply`, `paper_briefs` generation; each identified by a `provenance_agents` row (script + exact command + `as_of`) and, after the next convo harvest, a `run_memory.runs.run_id` / session part |
| `prov:Agent` | `provenance_agents.agent_id = derive_paper_graph_trial` (FK enforced on every edge) |
| `prov:wasAssociatedWith` | `graph_edges.agent_id` on every `studies` row |
| `prov:atLocation` / source | `graph_edges.source_ref = paper:<work_id>`; `entity_identifiers.source_ref` same prefix; `source_tier='derive'` for matcher-produced edges (the metadata itself is `external`, but the edge is a derivation) |

Known asymmetry, recorded not fixed in the trial: `entities` has no
`agent_id`/`source_tier` columns (`research.sql:16`). Entity
provenance therefore rides `file_path` + identifier `source_ref` + the
stamped outgoing edges. If the trial promotes, a separate proposal can
add entity-level provenance columns.

Verification query (read-only) after apply: every `studies` edge has a
registered agent, a non-null `source_ref` starting `paper:`, and both
endpoints exist in `entities`; every paper node has ≥1 identifier or
an explicit reason (OpenAlex-only works); every brief's `paper_id`
exists in `papers.duckdb`.

### S6 — Tests, measurement, close-out

- New `tests/test_paper_graph_trial.py` on a fixture DuckDB built from
  the canonical DDL: dry-run writes nothing; apply mints
  nodes/identifiers/edges; second apply is a no-op (idempotent);
  rollback deletes exactly the trial's rows; unknown edge type never
  appears; ranking-exclusion list contains the new kinds.
- New `tests/test_paper_briefs.py`: frontmatter validates against
  `frontmatter.paper.v1.json`; one note per fixture paper; no dead
  wikilinks; convo/run sections render from fixture rows; regenerate is
  byte-stable; markdown shape (heading order, no trailing whitespace).
- Extend the ontology roster/static-check tests for the new edge and
  identifier values; update the frontend guard only if it pins the
  full edge list.
- Targeted pytest nodes only (gates.md Phase 2 — never the full suite
  mid-arc).
- Live trial numbers recorded in the close-out: paper nodes,
  identifier rows by kind, topic nodes, `studies` edges by topic,
  briefs written, graph rebuild seconds, note_search latency, and
  before/after top-50 centrality identity.
- Proposal archives as the next completed.md number with the measured
  table and an explicit **keep / revise / roll back** verdict.

## 5. Validation and go/no-go

**Correctness gates (must pass for the trial to land):**

1. `pytest tests/test_paper_graph_trial.py tests/test_paper_briefs.py`
   plus the touched roster/static/frontmatter/verify nodes.
2. `python3 -m helpers.validators.static_checks` — ontology rosters,
   proposal lifecycle, OKF conformance all green.
3. `make md-lint` on the new doc/schema; the generated vault notes are
   checked by the repo's own markdown/verify path, never auto-fixed.
4. `database_integrity_check`: zero unknown edge types, zero orphan
   `studies` endpoints, FK agent valid.
5. `make graph-rebuild` succeeds; one paper's neighbor query returns
   its topics; existing-company top-50 centrality is unchanged.
6. note_search finds the new tree: five frozen paper questions (e.g.
   "FinanceBench financial question answering", "fraud detection
   supply chain graph neural") return the matching brief in the top 3
   note hits after a note-search refresh.
7. `schema_dump --check` stays green (no table DDL changes expected;
   only roster/data changes).

**Usefulness verdict (the actual "let's see"):** the trial is
*promoted* only if, within the observation window after landing (next
gate arc or ~2 weeks), at least two of these hold:

- briefs are opened/cited in later sessions (growth in
  `convo_paper_refs` and direct brief reads);
- paper/topic nodes are queried through graph/master/company surfaces
  (run_memory command evidence);
- the topic layer answers a question the `papers` leg alone does not
  (e.g. "which papers touch fraud in supply-chain finance" traversed
  via topic edges).

Otherwise the trial is rolled back and literature stays a search-only
sidecar; the proposal records the negative result so the expansion is
not re-proposed without new evidence.

## 6. Rollback

All trial graph rows are identifiable without touching other data:

```sql
DELETE FROM graph_edges       WHERE agent_id = 'derive_paper_graph_trial';
DELETE FROM entity_identifiers WHERE source_ref LIKE 'paper:%';
DELETE FROM entities          WHERE entity_type IN ('paper','research_topic');
```

Then delete `findata/References/Papers/`, the two new helper files, the
new schema JSON, revert the registration lines, and run
`make graph-rebuild`. `papers.duckdb` and the literature archive are
independent and untouched. A pre-apply `stg export` checkpoint per
gates.md Phase 3 backs the patch state; the graph DB itself is
restorable through the normal snapshot/maint path.

## 7. Non-goals

- No PDF download/full-text section embedding; abstracts only in this
  trial (full text remains a future harvest flag).
- No remote calls during graph/brief generation — both read local
  sidecars and the vault.
- No auto-minting of paper→company edges on weak name/embedding
  similarity; company links require a reviewed queue.
- No `entities` schema migration and no new PROV tables — conventions
  only.
- No SKOS `research_method` scheme, no frontend redesign, no mandatory
  quarkdown PDF.
- No change to centrality/metapath semantics for existing company
  nodes; the new kinds are isolated.
- No full gate re-run beyond the arc's single authorized battery
  (gates.md one-run rule); fixes validate targeted nodes.

## 8. Resolved decisions (operator, 2027-01-01)

All six open questions were answered before execution; the trial slices
above already reflect them, and the proposal is no longer open-ended.

1. **Vault tree name + commit policy:** `findata/References/Papers/`,
   **tracked** in git (Q2). New top-level `References/` tree leaves room
   for `References/Reports/` later; briefs are committed as the reading
   surface (precedent: generated reports under `findata/Misc/`).
2. **Edge label:** `studies` (Q3) — paper → topic/entity, non-symmetric.
3. **Topic modeling:** curated `paper_topics.json` entities for the trial;
   promote to a SKOS `research_method` concept scheme **only if the trial
   succeeds** (Q4).
4. **Identifier enum:** extend `IDENTIFIER_TYPE_VALUES` with
   `doi`/`arxiv`/`pmid`/`openalex` now, and mint `entity_identifiers`
   rows with `source_ref = paper:<work_id>` (Q5).
5. **Execution order:** gates first, then the trial **in the same arc**
   (Q6). The trial's changes ride the baseline already running and are
   validated by targeted tests only (gates.md one-run rule; no second full
   battery). The user-created empty `blnk` patch is left untouched; gate
   fixes stay as working-tree dirt unless the operator says otherwise.
