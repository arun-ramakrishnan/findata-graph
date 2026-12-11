# FinData Graph Design

**Status:** LIVE architecture (v2.0, 2026-08-15; store framing, engine
routing and magnitudes refreshed 2026-12-05). Path D — DuckDB layered
read-only over SQLite — became **DuckDB-canonical** at the 2026-11-21
research-store cutover: `memory/research.duckdb` is the store of record and
`memory/research.db` the frozen SQLite rollback anchor (D19). duckpgq was
RETIRED 2026-08-14 (Phases A-E:
`doc/improvements/archive/graph/duckpgq_retirement.md`); algorithms are
routed per lane (D20 and the head of §5) — Rust graph kernels and scipy own
the path/BFS family, Onager is the first choice for the remaining default
dyadic metrics, in-tree twins are the fallback — on top of plain SQL.
NetworkX was retired the same day. This revision
compresses the historical record (see the archive proposal + git history)
and adds the full algorithm catalog (§5).

**Diagram:** `diagrams/derive_chain.{json,html}` — the derive_* chain
(extract → edges → event promotion → insights/quotes) as a staged
dataflow (archify; JSON IR is the committed source, HTML regenerable).
Executable spec: tests/test_integration_derive_chain.py. Re-render when
the chain changes (see
`improvements/archive/tooling/archify_diagram_pipeline.md`).

## 1. Problem & Scope

The knowledge graph stores 32,235 entities in the canonical research store
(`memory/research.duckdb`) — 29,656 companies, 1,607 persons, 531
institutions, 143 sub_sectors, 135 editions, 54 indexes, 42 sectors, 23
countries, 22 exchanges, 12 themes, 10 super_sectors (2026-12-05) —
connected by 106,639 dyadic edges across 20 registered semantic edge types
(§4; 18 populated — `penalized_by` registered with zero rows,
`co_mentioned_in` retired to the `edition` hyperedge family, and the
`part_of`/`has_company` pair retired 2026-10-19), plus a hypergraph of
4,149 hyperedges / 66,838 incidences over 15 families (`ontology.md` §2.5).
It was 1,685 entities / 19,325 edges on 2026-09-14; the 2026-11-11 RPT
replay under entity-subject attribution and the 2026-12-04 ticker/exchange
layer did most of the growth. The company universe is three populations —
a vault-covered core (~1.2k), ≈19.2k unlisted RPT-disclosed entities, and
≈4.5k foreign-listed ticker-only stubs whose whole degree is two
(`home_country` + `listed_in`). At this size a server-grade graph DB is
still not warranted — DuckDB gives in-process graph SQL + analytics — but
the graph has crossed its first scaling caps: the ladder and its promotion
triggers are in `doc/improvements/archive/graph/vault_scaling.md`, the
tripwires in `helpers/validators/graph_scale_watch.py`.

## 2. Architecture

```text
WRITES: markdown_parse / parse_newsletter / derive-* / sync lanes / mutations
    └─> memory/research.duckdb (canonical store, single writer;
         memory/research.db = frozen SQLite rollback anchor)
          entities, graph_edges, hyper_edges + hyper_incidences,
          events + event_participants, entity_tags, graph_analytics

READS (memory/graph.duckdb disk cache — quack wire when served, else a
       read-only attach; schema v18, §8):
      v_node (32,235 rows: all 11 entity kinds) + 20 e_* tables
          + h_edge / h_incidence
    ├── pattern queries ............ plain SQL JOINs (query.py)
    ├── shortest_path / find_cycles  plain-SQL walks (BFS / recursive CTEs)
    └── algorithms ................. per-lane routing (§5): Rust graph
          kernels + scipy on the path/BFS family, Onager first on the
          default dyadic metrics, igraph / numpy / pure-Python fallback
```

## 3. Core Principles

1. **One store of record.** The canonical research store
   (`memory/research.duckdb`; SQLite rollback anchor) is the only home of
   graph data — the graph cache never holds authoritative rows. FK cascades
   propagate renames/deletes into the next cache session. Analytics results
   are written *back* to the research store (`graph_analytics`) — never
   hand-edited; `make recompute-graph` / `make recompute-hyper` are the only
   writers.
2. **DuckDB is the graph engine; algorithms are routed per lane.** Pattern
   queries are plain JOINs over the materialised `v_node`/`e_*` tables.
   Each lane names its engine through the `ROUTING` table
   (`helpers/graph/scipy_bridge.py`) and the `compute()` dispatch
   (`helpers/graph/algorithms.py`): Rust graph kernels and scipy own the
   path/BFS family, Onager (Apache-2.0 community extension, loaded at
   runtime — not a Python dep) is the first choice for the default dyadic
   metrics, and in-tree igraph / numpy / pure-Python twins take over when
   the extension is absent. duckdb is unpinned; onager tracks DuckDB
   releases.
3. **Dyads and stars.** A pairwise fact that carries its own evidence stays
   a dyadic row (`supplier_to`, `subsidiary_of`, `invested_in`); a
   set-valued fact is canonical as a hyperedge (`sector`, `index`, `group`,
   `edition`, `merger`/`demerger`) and projected to pairs on read —
   canonicality follows the arity of the fact (`ontology.md` §2.5, D-O2).
4. **Disk-cached projections, manual invalidation.** `v_node`/`e_*` live in
   `memory/graph.duckdb`; warm connects skip materialisation (~3.5×
   faster). No auto-detection — rebuild after research-store writes (§8).
   `make qa` catches drift via `check_cache_consistency` (ERROR when
   present-but-stale; WARNING-skip when absent).

Module split: `query.py` (connect/materialise + every pattern query +
`semantic_neighbors`), `onager.py` (Onager-backed metrics over
`(src,dst,weight)` integer edges), `algorithms.py` (`compute()` dispatcher,
CLI, persistence), `scipy_bridge.py` / `l1_betweenness.py` /
`graph_fallbacks.py` (scipy, Rust-kernel and in-tree engines), `hyper_*.py`
(incidence-store consumers), `stats.py` (human summary), `embeddings.py`
(`v_embeddings`), `derive_*.py`/`extract_relations.py` (edge, event and
hyperedge producers). Full layout: §11.

## 4. Store Schema (source of truth)

Logical shape below, in the SQLite-era spelling the rollback anchor still
uses; the byte-exact live DDL of the canonical DuckDB store is the tracked
dump `schema/duckdb/research.sql` (`make schema-dump`). Column-level notes
and live counts: `db_schema.md`.

```sql
CREATE TABLE graph_edges (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL REFERENCES entities(name)
                  ON DELETE CASCADE ON UPDATE CASCADE,
    target      TEXT NOT NULL REFERENCES entities(name)
                  ON DELETE CASCADE ON UPDATE CASCADE,
    edge_type   TEXT NOT NULL,
    weight      REAL NOT NULL DEFAULT 1.0,
    properties  TEXT NOT NULL DEFAULT '{}',   -- JSON
    valid_from  DATE, valid_to  DATE,         -- NULL valid_to = current
    source_ref  TEXT NOT NULL,                -- provenance, e.g. "The Chatter #69 L218"
    symmetric   INTEGER NOT NULL DEFAULT 0,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, target, edge_type),
    CHECK (source != target)
);
CREATE INDEX ge_type_idx   ON graph_edges(edge_type);
CREATE INDEX ge_source_idx ON graph_edges(source);
CREATE INDEX ge_target_idx ON graph_edges(target);
-- ge_source_idx re-added 2026-12-12: DuckDB's UNIQUE constraint gives the
-- planner no usable ART index, so source-only filters were sequential scans
-- (by-source lookups 4.16 -> 0.72 ms median; sql_rust_duckdb_items I10).

CREATE TABLE graph_analytics (          -- written ONLY by recompute-graph
    entity_name TEXT NOT NULL REFERENCES entities(name)
                  ON DELETE CASCADE ON UPDATE CASCADE,
    metric      TEXT NOT NULL,
    value       TEXT NOT NULL,           -- JSON
    computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (metric, entity_name)    -- metric-first: hot queries are
);                                      -- WHERE metric=? ORDER BY entity_name

CREATE VIEW relations AS                -- backward-compat (READ-ONLY!)
    SELECT source, target, edge_type AS relation_type FROM graph_edges;
```

Edge types (extensible; TEXT column). Live counts 2026-12-05 — 23 registered
types, 18 populated (`penalized_by` carries no rows; `associate_of`,
`promoted_by` and `controlled_by_kmp` are the S7c typed-RPT roles, minted on
the next RPT pass; the 2026-10-19
retirement removed `part_of`/`has_company` from the roster and its 2,414
rows from the store; `co_mentioned_in` followed on 2026-11-06):

| edge_type | Direction / semantics | sym | rows |
|---|---|---|---|
| `same_group` | company ↔ company (99.8% VIGIL RPT — group-relative relationships disclosed in related-party filings, flattened by the 2026-11-11 entity-subject attribution; the cross-note prose lane and manual rows are the remainder, D6) | 1 | 24,729 |
| `associate_of` | associate → company (RPT "associate"/significant influence; S7c typed role) | 0 | 0 |
| `promoted_by` | company → promoter (RPT promoter group; S7c typed role) | 0 | 0 |
| `controlled_by_kmp` | KMP-controlled entity → company (RPT KMP/Dir Controlled; S7c typed role) | 0 | 0 |
| `supplier_to` / `customer_of` | supplier → buyer (asymmetric; 99.9% VIGIL RPT — same-period two-way trade emits both directions, the documented shape, not a duplicate) | 0 | 18,286 / 1 |
| `subsidiary_of` | subsidiary → parent (99.5% VIGIL RPT, minted on the strict filer-claimed-control ladder — `ontology.md` §2.1) | 0 | 17,357 |
| `home_country` | company → country (ticker-suffix derived, `derive_countries.py`; renamed from `listed_in` 2026-12-04) | 0 | 10,485 |
| `listed_in` | company → exchange (listing venue, `entity_type='exchange'`, ticker-suffix derived; S2 2026-12-04) | 0 | 10,134 |
| `semantic_peer` | company ↔ company (embedding kNN similarity, derived — enrich_relations E3; weight = rank score) | 1 | 8,911 |
| `listed_on_index` | company → index (NSE constituent-derived, `derive_indices.py`; a membership the index-vintage sweep closes carries `valid_to`) | 0 | 6,627 (281 closed) |
| `competes_with` | company ↔ company (96% yfinance industry peers) | 1 | 3,577 |
| `invested_in` | investor → company — institution 1,449 / person 596 / company 83; stakes ride in `properties` (`ontology.md` §2.1) | 0 | 2,128 |
| `cited_in` | company / sector / super_sector → edition (OKF provenance; okf_activation P) | 0 | 2,061 |
| `jv_with` | company ↔ company (JV; 94% VIGIL RPT; `properties.venture` where prose names it — the `jv` regroup key, D5) | 1 | 1,507 |
| `exposed_to` | company → theme (cross-sector) | 0 | 359 |
| `belongs_to` | sub_sector → sector (143) / sector → super_sector (42) — hierarchy only since the sector-membership retirement | 0 | 185 |
| `rated_by` | company → rating agency (145 agency-typed as company, 67 as institution) | 0 | 212 |
| `acquired` | acquirer → acquired (temporal; set valid_to) | 0 | 56 |
| `regulated_by` | company → institution (RBI, SEBI) | 0 | 17 |
| `approved_by` | company → institution | 0 | 7 |
| `penalized_by` | company → institution (RBI, SEBI) | 0 | 0 — registered, not yet produced |
| ~~`co_mentioned_in`~~ | company ↔ company — **RETIRED as stored rows 2026-11-06**; canonical in the `edition` hyperedge family and projected on read into `e_comention` | – | 0 (projected: 11,863) |
| ~~`part_of` / `has_company`~~ | company ↔ sector — **RETIRED as stored rows 2026-10-19**; canonical in the sector hyperedges and projected on read into `e_belongs`/`e_has` | – | 0 (projected: 1,236 each) |

Sub_sector classification (D11, 2026-09-15): three lanes — the S11/S17
industry-alias map, the D7 note `subsector:` field, and the
version-controlled `COMPANY_SUB_SECTORS` map in derive_hyperedges.py
(operator-curated; canonical precedence, map wins; NO note writes — the
preferred lane until the D12/D13 NIC revisit). Naming rule: children
name the segment only; the parent supplies the domain word; never
collide with a sector name (machine-warned via
`build_sector_hierarchy --check`).

`sym` drift: none on 2026-12-05 — every `same_group`, `semantic_peer`,
`competes_with` and `jv_with` row carries `symmetric=1` (the 105 + 10
drift rows recorded on 2026-09-14 are gone).

**Edition nodes (okf_activation P, 2026-08-19):** editions are entities
(`entity_type='edition'`, name = note STEM — the canonical edition key;
quotes/company_metrics.as_of_edition now STORE stems too — normalized at
the derive write boundary via edition_index, #136: 99.4%/99.7% of sourced
rows join directly; 4 known mangled/unresolvable titles stay verbatim and
are reported, never guessed). `cited_in` edges project the OKF `sources[]`
frontmatter into the graph (props `{resource, n_quotes}`); fan-in is hub-
skewed (`A_Quarter_That_Refuses_To_Behave` = 401 of 2,066 edges over 135
editions, 2026-12-06; 389 of those 401 carry no quote), so analytics
exclude it from activity views (`_MEMBERSHIP_TYPES`), link-prediction's
default projection omits it, and context packs rank it last and never
expand hops through it. The dyadic centrality projections joined on
2026-12-06: editions held 12.4% of the folded betweenness mass (the
roundup note alone 10.5%, #1 at 9x the top company). Measured before the
flip, dropping `cited_in` moves company ranks little (Spearman:
betweenness 0.9955, closeness 0.9826, harmonic 0.9839, eigenvector
0.9690) and shortens the fold kernel 5.6 s → 4.4 s; the flip strands any
edition name whose only edges are `cited_in` (117 names, pruned by
`seed_analytics_contract.py --prune-stranded`). Standalone target
`make derive-cited-in-rebuild`
(writes entities+edges, then rebuilds this DuckDB cache).

**Symmetric convention:** one row per pair in canonical alphabetical order
(`source LE target`). `part_of`/`has_company` are gone as stored rows
(2026-10-19 retirement — sector membership is canonical in the hyperedges
and BOTH directions are projected on read, so the two-row pattern died
with the dyads). `belongs_to`/`exposed_to` are
materialised via dedicated CTASs outside `EDGE_REGISTRY` (mixed endpoint
kinds). `listed_on_index` is company → index only, so it is not symmetric;
it regroups into the `index` hyperedge family (`ontology.md` §2.5) and its
dyads stay out of the dyadic centrality projection as hub noise.
`listed_in` and `home_country` joined that exclusion on 2026-12-06: the
ticker/exchange layer had turned every venue and country into a star of up
to 6,081 edges (`india` — betweenness #1 at 0.455, eigenvector and
closeness #1 too) and tripled the fold kernel (≈5 s → 16.6 s). `cited_in`
joined the same day (note-hub fan-in, above). All four membership types
are out of every centrality projection
(`EDGE_TYPES_EXCLUDED_FROM_CENTRALITY`); the served closeness/harmonic
lane also drops the index star since 2026-12-06, superseding the kept
all-edges ruling (`scipy_routing_dispatch.md`, 2026-10-02) with measured
reversal numbers of the same size as that record (Spearman old-vs-new
0.816 closeness / 0.838 harmonic, top-100 overlap 54/58 over the 1,592
comparable contract names) and leaving no index entity in the served
tops. The lane rescales closeness by reachable fraction (Wasserman–Faust;
`compute(..., reach_scaled=True)`) so disconnected-universe values stay
comparable; harmonic needs no rescale. The contract serves every
projection node (`seed_analytics_contract.py --grow`, 24,375 names per
metric since 2026-12-06), and a name whose last lane edge leaves the
projection is pruned by `--prune-stranded` (dry-run by default). Venue,
country, note and index hubs are excluded from chains and PPR ranking.

Constraints: orphan edges impossible (FK); no self-loops (CHECK); no
duplicate directed edges (UNIQUE); provenance NOT NULL; the canonical store
is single-writer (served over the quack wire, or file-locked when unserved);
the graph cache is read-only.

## 5. Graph Algorithms Catalog

**Engine routing (refreshed 2026-12-05).** There is no single engine: each
lane names its owner. `ROUTING` (`helpers/graph/scipy_bridge.py`) is the
single source of truth and `compute()` (`helpers/graph/algorithms.py`)
dispatches on it — `closeness_centrality` / `harmonic_centrality` → scipy;
`betweenness_centrality` → the L1b 2-core fold
(`helpers/graph/l1_betweenness.py`, Rust Brandes kernel first); the s-t
lanes (Yen k-shortest, max-flow) and personalized PageRank → scipy, PPR
itself Rust-kernel-first with a scipy fallback; every other dyadic metric →
Onager first, degrading per call to in-tree twins (igraph for bulk
centralities and Louvain, numpy power iteration for Katz, pure-Python
closed forms for Laplacian / local-reaching / VoteRank, set algebra for
link prediction — `helpers/graph/graph_fallbacks.py`). Routed lanes fail
loud: there is no silent Onager fallthrough. Hypergraph lanes read the
incidence store through `helpers/graph/hyper_arrow.py`.
CLI:
`python3 helpers/graph/algorithms.py <cmd> [--top N] [--apply]`;
`--all --apply` (= `make recompute-graph`) refreshes every metric.

### 5.1 Node metrics → `graph_analytics`, JSON value

| metric (CLI cmd) | semantics (all hand-verified) |
|---|---|
| `degree` | degree / (n−1), undirected, reverse rows deduped |
| `pagerank` | damping default; ranking preserved vs old duckpgq (2026-08-14) |
| `pagerank-weighted` | weight-carrying PageRank over the economic projection; `weight_transform` defaults to log1p (Spearman 0.989 vs identity on the 22,841-node graph, 2026-12-03) |
| `eigenvector` | L2-normalised, sign-fixed so max is positive |
| `closeness` | exact, undirected ((n−1)/Σd) |
| `betweenness` | exact; `--top N` caps output |
| `clustering` | local clustering coefficient |
| `harmonic` | Σ 1/d(v,u); well-defined on disconnected graphs |
| `katz` | **alpha pinned 1e-4** (Onager default 0.1 DIVERGES on the live graph: hub degree 89 → λmax>10; "Convergence failed after 100 iterations"); ranking stable in [1e-4,1e-2]; beta=1 |
| `laplacian` | Qi et al. 2012: X(v)=d²+d+2·Σ_{u∈N(v)} d(u) |
| `local-reaching` | Onager variant = \|2-hop neighbourhood incl. self\| (NOT networkx's definition) |
| `wcc` | weakly-connected component id |
| `louvain` | community id (+ modularity) |

### 5.2 Pair-valued: link prediction (`link-predict`)

`onager_lnk_{jaccard,adamic_adar,common_neighbors,pref_attach,resource_alloc}`
(`--method`). Canonicalised pairs (LEAST/GREATEST — onager pair direction is
layout-dependent), existing edges excluded both directions, positive scores
only, score-desc. Default projection = non-membership types
(co_mentioned_in, jv_with, competes_with, same_group) so predictions are not
trivial sector co-occurrence; `--edge-types a,b` overrides. At landing
(2026-08-15): 3,509 candidate pairs / 236 entity rows (jaccard). Live
2026-12-05: `link_prediction` holds 13,943 entity rows (last computed
2026-11-25) and the route caps its output with `?top=` (default 10, max
500) since 2026-12-04; the hyper-native sibling `hyper_link_prediction`
(`helpers/graph/hyper_predict.py`, jaccard over the prediction-grade
families) holds 1,537 rows. **Opt-in `--apply`** (D13;
default dry-run): per-node candidate lists
`{"method","edge_types","candidates":[{name,score}...]}` under metric
`link_prediction`; recompute replaces wholesale.

### 5.3 Graph-valued

- `graph_metrics()` (Phase 2) — one round-trip over the eight `onager_mtr_*`:
  density, diameter, radius, avg_path_length, transitivity, triangles
  (unique = per-node sum/3), avg_clustering, assortativity. Unweighted;
  node set = edge endpoints; **diameter/radius/APL are NULL on disconnected
  projections** (no component collapse); assortativity 0.0 on regular
  graphs. At the 2026-08-15 graph (connected): density .0042, 5460
  triangles, transitivity .271, avg_clustering .193, assortativity −.405,
  diameter 8, radius 5, APL 4.32. Live 2026-12-05 (cache table
  `v_graph_structure`, whole-graph all-pairs BFS): diameter 11, radius 6,
  APL 4.135 over 949,046,048 reachable pairs, 45 components, largest
  30,807 nodes — the store is no longer connected, so the
  `graph_metrics()` trio reads NULL there. Consumers: `make graph-stats` ("Structure" section)
  and `/api/graph/stats` (`structure` block; null-safe degradation).
  **Result cached per (generation, edge_types) in the P2.3 query cache**
  (2026-08-15, #106): pure function of the edge set, so repeat calls are
  ~1ms instead of ~300ms; `clear_graph_cache()` on rebuild/refresh evicts.
- `voterank` (Phase 3) — ordered seed list (output order IS the ranking; do
  not re-sort; `num_seeds` caps). Opt-in `--apply` like every metric (D13):
  `{"seeds":[ordered names]}` per seed node. Live: 10 sector hubs
  (Automotive first). List-valued → not in `_METRIC_DISPATCH`.

### 5.4 Query-layer algorithms (plain SQL / VSS — `query.py`)

- `shortest_path(src, dst, max_hops, as_of)` — level-by-level BFS over the
  materialised undirected adjacency (`e_all_und`), O(max_hops · (V + E));
  the recursive CTE (`_shortest_path_cte`) survives only as the
  small-fixture oracle the equivalence tests compare against.
- `find_cycles()` — recursive CTE walk; `cyclic_components()` (scipy SCC,
  2026-11-30) is the exact directed-cycle oracle the advisory acyclicity
  check uses.
- `semantic_neighbors(company, k, cross_sector, as_of)` — cosine similarity
  over `v_embeddings`; the default cosine metric routes through the
  persistent HNSW index (graph-lane HNSW, 2026-11-22).
- Pattern queries — plain JOINs over `e_*`: `sector_of`, `sector_members`
  (+ market_cap variants), `theme_members`, hierarchy walks
  (`super_sector_of`, `sectors_in_super`, `sub_sectors_of`), `neighbors`,
  `peers`, `jv_partners`, `group_siblings`, `acquisitions`,
  `subsidiary_of_company`, `suppliers_and_customers`,
  `company_neighbors_bundle`, plus batch reports `co_mention_top`,
  `cross_sector_bridges`, `edges_by_year`. `as_of` temporal slicing on 8
  wrappers (NULL valid_from = always-valid).

### 5.5 Cross-cutting conventions

Unweighted by default (weights ignored by all onager metrics except
pagerank-weighted, S2); undirected with
reverse/duplicate rows deduped; `{}`/`[]` on empty edge sets; company-only
rows where the historical contract demands (some metrics 1165 rows vs 1648).

Weight carry-through (pagerank_graph_enhancements S2, 2026-09-22): the
pre-S2 census note "onager ignores weights" was WRONG — `onager_ctr_pagerank`
consumes the materialised weight column (verified: 9:1 weighted star gives
0.371 vs 0.075 leaf scores). Contract since S2: the plain `pagerank` metric
passes unit weights (`onager_pagerank(weighted=False)`); the distinct
`pagerank_weighted` metric consumes carried weights — cited_in carries
`n_quotes + 1` (backfilled at derive time by `derive_cited_in.backfill_weights`,
live range 1.0–44.0), invested_in carries stake %, competes_with carries
similarity. co_mentioned_in has NO recoverable per-pair count in the store
(properties hold only the latest edition; the UNIQUE constraint collapses
cross-edition history) — unit weights, derive-time gap noted. Scale
heterogeneity (stakes ≤100 vs similarity ≤0.914) is carried raw; the
weighted top-10 overlaps the unweighted 10/10 (weights refine, do not
distort — evaluated live 2026-09-22).

Temporal as-of projection (pagerank_graph_enhancements S3, 2026-09-22):
``listed_on_index.valid_from`` is backfilled from ``properties.as_of``
(6,615/6,615 rows, the constituents-CSV snapshot date; wired into
``derive_indices.backfill_validity``) — joining ``invested_in`` (filing
dates, 799/799) as the only fully dated types. ``onager_pagerank(as_of=D)``
filters the projection to edges valid at D (NULL ``valid_from`` =
always-valid; ``valid_to`` must be after D); ISO dates are validated before
SQL inlining. Surface: ``query.pagerank(as_of=...)`` /
``pagerank_weighted(as_of=...)`` and ``algorithms.py pagerank --as-of``.
Live semantics check: invested_in edges valid 799 today vs 91 at 2025-06-30
— the filter genuinely excludes later filings; the Economic top-8 is
stable across D (structural edges are undated and dominate), which is the
honest current-state reading.

Coverage on 2026-12-05: 23,242 of 106,639 edges carry `valid_from` (21.8%)
— `semantic_peer` 8,886/8,911, `competes_with` 3,525/3,577, `invested_in`
2,128/2,128, `cited_in` 1,772/2,061, `listed_on_index` 6,604/6,627. The
four VIGIL RPT families are undated (`same_group` 0/24,729, `supplier_to`
7/18,286, `subsidiary_of` 35/17,357, `jv_with` 33/1,507): the graph alpha
lane had dated 33,631 of those rows from `properties.period_end`
(`helpers/maintenance/date_edges.py`, 2026-10-31), but the 2026-11-11 RPT
replay re-minted all 61,631 VIGIL rows on 2026-11-12 without `valid_from`
(`related_party_sync.py` writes no validity window). Every replayed row
still carries `properties.period_end`, so the dating is re-derivable with
`date_edges.py --apply`. `home_country` and `listed_in` carry no dates.

Pagerank projection (pagerank_graph_enhancements S1, 2026-09-22): the
persisted `pagerank` metric runs over the **ECONOMIC projection** —
`onager.ECONOMIC_EDGE_TYPES`, every non-membership edge type
(competes_with, cited_in, co_mentioned_in, invested_in, subsidiary_of,
same_group, jv_with, supplier_to, customer_of, acquired, semantic_peer,
rated_by, regulated_by, approved_by) — so the rank measures economic
centrality, not index-membership degree. `query.pagerank` defaults to
`edge_label="Economic"`; the CLI maps the default to it (explicit
`--edge-label` overrides); the legacy membership view stays available as
`BelongsTo`. On the live 56k-edge graph the two projections share 0/10
of their top-10 (Economic: Reliance, M&M, JSW Energy, Wipro, Infosys;
BelongsTo: membership-star artifacts).

Metric universes — one universe per metric (graph_analytics_integrity
S3, 2026-10-30). The part_of/has_company retirement (2026-10-19) turned
the `BelongsTo` default into a triangle-free star, which silently made
`local_clustering_coefficient` constant-zero and reduced `wcc` to a
sector mirror; both defaults now compute over the **centrality
universe** — `_centrality_edge_types` (all edge types minus the four
membership stars `listed_on_index`, `listed_in`, `home_country`,
`cited_in`, plus the projected part_of/has_company pair), the same
19-type population the
nine Onager centralities use. Non-default
`--edge-label` overrides keep the single-type view. Populations as of
the fix: pagerank 17,747 (ECONOMIC) · degree/eigenvector/katz/laplacian/
local_reaching/louvain/wcc/clustering ≈ 19,053 (centrality universe) ·
betweenness/closeness/harmonic 1,731 each (scipy-lane contract,
`graph_analytics_contract`) · voterank/link_prediction payload metrics
(replace-on-write, store population == last computation). Populations on
2026-12-05: `pagerank` / `pagerank_weighted` 20,747 (ECONOMIC) · the eight
centrality-universe metrics 22,220 each · betweenness / closeness /
harmonic 1,730 each · `link_prediction` 13,943 · `hyper_link_prediction`
1,537 · the hyper company-only metrics 1,135–1,234. Populations on
2026-12-06, with the venue/country stars out of the projection: the
eight centrality-universe metrics 24,511 each · betweenness / closeness
/ harmonic 1,709 each (21 country names pruned from the contract).
Populations after the 2026-12-06 cited_in + index-star exclusions and
the contract widening (`--grow`): the eight centrality-universe metrics
24,375 each · betweenness / closeness / harmonic 24,375 each — the
contract now serves every projection node, closeness Wasserman–Faust
rescaled · `link_prediction` 10,901 · `hyper_link_prediction` 1,537 ·
the hyper company-only metrics 1,135–1,234. One of these
universes is below the full-universe rule (D21): the hyper metrics
default to the taxonomy families, whose 1,234 members are the
note-covered companies. The recompute
CLI prints live-vs-stored counts per metric on every `--apply` run, and
`write_analytics` logs a loud warning when a metric persists one
distinct value over >1,000 rows — the two drift detectors this arc
added.

**Do not wrap `onager_ctr_personalized_pagerank`**: its personalisation
column is ignored, the restart node is hardcoded to node_id 1, and it errors
without one (Onager bug, documented in onager.py — revisit on a future
build). Personalised PPR is therefore served by the first-party lane
instead: `personalized_pagerank_scores` in `helpers/graph/scipy_bridge.py`
(Rust kernel first, scipy fallback) over `PPR_INCLUDE_EDGE_TYPES`
(competes_with, same_group, supplier_to, customer_of, subsidiary_of,
jv_with, acquired, semantic_peer), persisted seed-keyed in `ppr_results`
(4,924 rows on 2026-12-05) and served by
`GET /api/graph/personalized-pagerank`. Tests: `tests/test_onager_capabilities.py` (contract, hand-computed
values), `tests/test_integration_graph_algorithms.py` (dispatcher + CLI +
persistence), perf: `graph_link_prediction` benchmark.

Ontology vocabulary (edge/event/hyperedge/role rosters, binding decisions
D-O1…O6): `doc/design/ontology.md` — the master reference.

### 5.6 Persistence & refresh

`make recompute-graph` → `--all --apply`: the 15 dyadic metrics (13
dispatch metrics + link_prediction + voterank; the 14th dispatch key,
`pagerank_personalized`, persists to `ppr_results` instead). Node metrics
store
`{"value": X}` (louvain adds `"community"`+`"modularity"`; wcc
`"componentId"`). UPSERT on metric-first PK; recompute replaces wholesale.
`make qa` warns when `computed_at` < `max(entities.last_updated)` (advisory).
`make recompute-hyper` → the HGX lanes (`hyper_communities` +
`hyper_centralities` + `hyper_core_periphery`; also maint-full TIER2,
after `derive-hyperedges` and before the tail snapshot): 6 hyper
metrics at 1,110–1,230 company rows each on 2026-12-05 (`hypermmsbm_community`,
`hysc_community`, `ho_pagerank`, `s_betweenness`, `s_closeness`,
`core_periphery` — the last is the repo-native core-periphery MLE,
`hyper_core_periphery_port` 2026-12-03); the eigen trio is
uniform-hypergraph-only and skips at the mixed-size default scope.
Seeded fits (seed 42) → warm cycles converge byte-stable values through
the same upsert (zero snapshot churn).

## 6. API surface (`app.py`)

23 routes live on 2026-12-05 (22 GET, 1 POST):

| Route | Backed by |
|---|---|
| `GET /api/graph/peers/<name>` | `query.peers` |
| `GET /api/graph/semantic/<name>` | `query.semantic_neighbors` (HNSW cosine, `?k= ?metric= ?cross_sector=`) |
| `GET /api/graph/neighbors/<name>` | ego bundle (sector+peers+jv+siblings+acq+parent+suppliers+customers), `?as_of=` |
| `GET /api/graph/shortest?a=&b=` | `query.shortest_path` (+`as_of`) |
| `GET /api/graph/sector/<name>` | `sector_of` / `sector_members` |
| `GET /api/graph/country/<name>` | `country_companies` (#219 layer; `?market_cap=`) |
| `GET /api/graph/exposure` | `country_exposure_bundle` (per-country totals + country x sector matrix; `?country= ?sector=`) |
| `GET /api/graph/stats` | store aggregates + `structure` block (null-safe; cached per generation, #106) |
| `GET /api/graph/metrics/<metric>` | `graph_analytics` reader |
| `GET /api/graph/co-mentions` `bridges` `edges-by-year` | batch reports |
| `GET /api/graph/hyper/structure` | hyperedge families overview; `?min_k=` set filter (2026-12-04) |
| `GET /api/graph/hyper/edge/<edge_type>/<label>` | one hyperedge and its members; `?min_k=` |
| `GET /api/graph/hyper/neighbors/<path:name>` | shared-hyperedge neighbours; `?min_k=` |
| `GET /api/graph/personalized-pagerank` | seed PPR read from `ppr_results` (first-party kernel lane) |
| `GET /api/graph/cloud` `positions` | whole-graph layout (ForceAtlas2, Rust repulsion lane) |
| `GET /api/graph/suggestions` | relation-suggestion review queue |
| `GET /api/graph/edition_companies` `near-duplicates` `similar/<path:note_path>` | edition rosters; note-similarity lanes |
| `POST /api/graph/refresh` | rebuild cache + reset the long-lived connection |

Long-lived cached DuckDB connection (`get_graph_connection()`; lazy,
failure-cached with TTL, thread-safe). Case-insensitive entity resolution;
JSON 404s scoped to `/api/`; ETag from `_build_meta`. UI: Graph tab in
`findata.html` (cytoscape.js ego network, typeahead, shortest-path tool).

## 7. Sync Contract

| Operation | Research store | Graph cache (`graph.duckdb`) | Analytics |
|---|---|---|---|
| add/rename/delete entity or edge | txn; FK cascades | nothing (read next session) | optional |
| newsletter parse / derive-* | txn | nothing | optional hook |
| ad-hoc query | none | open warm session, query | n/a |
| recompute | read | run algos, write back to the research store | *is* the refresh |
| `make qa` | none | cache-consistency ERROR-if-stale | advisory staleness |

Materialisation write-ups (add entity → INSERT + sector membership in the
incidence store + note file; rename → UPDATE, cascades, mv note + YAML;
delete → DELETE, cascades, rm note) are mechanical; see git history for
worked examples.

## 8. Disk Cache (`memory/graph.duckdb`)

- **API:** `connect()` (warm-aware), `connect(rebuild=True)` /
  `make graph-rebuild`, `connect(fresh=True)` / `fresh_rebuild()` (drop +
  recreate; version bumps, corruption), `connect(db_path=...)` → colocated
  `.duckdb` (test isolation). Cold ~1.1s / warm ~0.3s.
- **`_build_meta`:** schema_version (code constant; mismatch = rebuild),
  built_at, source_db, generation, duckdb_version, note_embed_dims,
  note_embed_model. `_is_warm()` opens read-only and checks (the
  note_embed_* pair catches same-dims model swaps).
- **Staleness:** no auto-detection — after any research-store write
  (`parse_newsletter --apply`, `derive-relations`, stubs, ...) rebuild via
  `make graph-rebuild` / `POST /api/graph/refresh` /
  `check_cache_consistency` (per-table counts; runs in `make qa`). Rejected
  alternatives: row-count compare (misses renames), generation counter
  (touches every writer).
- **Centrality stamp (centrality_rebuild_contract, 2026-09-22):** the
  rebuild is DATA-ONLY and DROPS the
  `v_centrality_*` tables (8 live on 2026-12-05) — a stamp belongs to one
  edge set, and the
  BFS-family stamp (closeness/harmonic/betweenness, all-pairs over 26k
  nodes) costs minutes. Readers fall back to live compute when the
  tables are absent (algorithms `_cached_central_*`). Re-stamp
  explicitly: `make stamp-centrality` /
  `python3 helpers/graph/query.py stamp-centrality` /
  `query.stamp_centrality_cache()` — wired into `make maint`;
  `rebuild(stamp_centrality=True)` keeps the old one-shot. First
  centrality read after a data-only rebuild pays live compute (~3 min
  for the BFS family on the live graph) — that is the documented price
  until the stamp lane runs. Snapshot contract (graph_perf_l1_bfs_scale
  S4, 2026-09-23): `snapshot-check` treats those tables — and the
  stamp's `louvain_modularity` `_build_meta` key — as EPHEMERAL:
  absent on either side is contract-legal, present-on-both must match
  counts. Parquet export prunes stale `v_centrality_*.parquet` so
  `--restore` cannot resurrect last generation's scores.
- **Concurrency:** DuckDB allows one RW or many RO connections — never both.
  `/api/graph/refresh` rebuilds + resets the Flask connection in one call.
- **Snapshots/maintenance:** `make snapshot` snapshots both SQLite and
  DuckDB (Parquet into git-tracked `snapshots/parquet/` + zstd copies into
  local `db-backup/`; `--no-duckdb` to skip); `make maint` adds CHECKPOINT +
  VACUUM (`--skip-duckdb` to skip); `make snapshot-restore` rebuilds
  `memory/` from the Parquet snapshot; `memory/*.duckdb*` gitignored.
- **Extensions:** `make update-extensions` (weekly; `connect()` never calls
  UPDATE — 5s round-trip).
- **CLI inspection:** duckdb/sqlite3 CLIs are fine for one-off looks
  (~140ms); anything reusable belongs in a wrapper (in-process queries are
  ~25× cheaper). `COPY (...) TO 'x.parquet'` exports any result (PARQUET
  recommended; CSV untyped; JSON COPY broken on 1.5.4).
- **`market_cap`** is tag-derived: `v_node` materialises it from
  `entity_tags` via a correlated MIN(tag) subselect (exactly one row per
  entity even with conflicting tags). SQLite side uses `market_cap_sql()` /
  JOIN. Columns were dropped 2026-07-28; live regression guards protect
  against stale-snapshot restores.

## 9. Live Caveats

1. **`relations` VIEW is read-only.** SQLite views aren't writable; all
   writers target `graph_edges`. (`doc/procedures/misc/*.md` may still show
   the old INSERT-into-relations pattern.)
2. **ATTACH is session-scoped** — DuckDB refuses to persist cross-engine
   ATTACHes; every `connect()` re-issues it. The `fin` alias is fresh per
   session; only the row→id materialisation is cached on disk.
3. **Read-only CHECKPOINT assumption** — backups open the `.duckdb`
   read-only then CHECKPOINT (valid on DuckDB ≥1.5; no online-backup API
   yet). A caught Error degrades to file+WAL copy with a WARNING — that
   WARNING on a known-good file is the signal the contract changed.
   Re-tested at the 2.0.0 bump (2026-10-24): file-mode CHECKPOINT works
   in BOTH modes, but **CHECKPOINT through a quack attach raises
   "Checkpoint not implemented yet"** (extension gap) — a SERVED store
   therefore always takes the file+WAL fallback, which is complete (the
   WAL sidecar ships alongside). snapshot_db logs that served-state
   fallback at INFO (expected, not an alarm) and keeps the WARNING for
   an unexpected unserved failure.
4. **SQLite WAL + `shutil.copy`** — copy via the backup API or
   `PRAGMA wal_checkpoint(TRUNCATE)` first; raw copy can miss WAL-resident
   tables.
5. **Version bumps** — onager/duckpgq-era quirks (stricter-than-ISO PGQ,
   string-key CSR segfaults, ID-collision merges) are history (see archive
   proposal). Current contract: onager tracks DuckDB; re-test
   `tests/test_onager_capabilities.py` + the CHECKPOINT assumption on bumps.

## 10. Decision Log

| # | Decision | Rationale |
|---|---|---|
| D1 | Path D (DuckDB over SQLite) | in-process, read-only attach, no server |
| D2 | SQLite sole writer | no 2PC; cascades handle rename/delete |
| D3 | `relations` → `graph_edges` (+ view alias) | single source of truth, backward compat |
| D4 | symmetric edges: one canonical row | halves undirected edge count |
| D5 | analytics: manual refresh + advisory qa gate | no hidden cost in hot paths |
| D6 | part_of/has_company keep two-row pattern | **SUPERSEDED 2026-10-19**: both retired as stored rows; the pair is projected on read from the canonical sector hyperedges (see §4) |
| D7 | disk-cached DuckDB; CLI per-invocation, app long-lived | 3.5× warm connects |
| D8 | duckdb UNPINNED (was ==1.5.4 for duckpgq) | duckpgq gone; onager tracks releases |
| D9 | retire duckpgq; Onager for ALL algorithms (2026-08-14) | duckpgq had no 1.5.5 build |
| D10 | link-predict + voterank apply by default; node metrics opt-in `--apply` | hypotheses belong in the DB; bulk refresh is explicit |
| D11 | katz alpha pinned 1e-4 | Onager default diverges on the live graph |
| D12 | ppr not wrapped (Onager bug) | personalisation column ignored; restart hardcoded |
| D13 | every CLI metric opt-in `--apply` (reverses D10's link-predict/voterank default-apply) | uniform write switch; exploratory `--method`/`--edge-types` runs were silently replacing the persisted table |
| D14 | igraph stays a SECOND engine behind Onager, run from the pilot venv only (no igraph in `.venv`/pyproject); GPL-2.0-or-later cleared by the operator 2026-09-12, re-cleared without reservation same day (owner-operated repo) — pilot-venv split is now operational, not legal | keep-both: Onager keeps the validated Apache-2.0 SQL lanes; igraph covers Leiden/weighted centralities/weighted paths/max-flow where Onager has gaps (`helpers/graph/igraph_bridge.py`, ROUTING table); lazy import keeps `.venv` collection working; promotion of any lane (or of igraph into pyproject) needs its own proposal; pilot recipe carries duckdb 1.5.5 so `--apply` runs real |
| D15 | igraph integration DEFERRED — bridge stays pilot-gated, no consumers; trigger was the operator's working EasyGraph C++ source build, but the same-day re-test CLOSED the engine question: NO Easy-Graph stands (cpp betweenness broken on live data, louvain unwired; full log folded into doc/improvements/archive/graph/easygraph_cpp_readoption.md appendix) | igraph keeps every second-engine lane; what defers is prod wiring until a real consumer needs a lane (proposal §7 (b)/(c)) — wiring ahead of demand would mean maintaining an unused integration |
| D16 | igraph pilot RETIRED and deleted (`helpers/graph/igraph_bridge.py` + tests, operator decision 2026-09-13): the alternate-engine seat passes to the HGX hypergraph lane (hypergraph_incidence_hyx S7) — BSD-3, main-venv, `helpers/graph/hyper_communities.py`. | Lane disposition: Leiden superseded by hy-MMSBM overlapping communities; weighted centralities replaced by HGX higher-order lanes (`RW_stationary_state`, `s_betweenness`/`s_closeness` — s-walk semantics over incidence, a recorded semantics change); `maxflow_mincut` and directed weighted shortest-path RETIRED unserved (directed paths stay SQL BFS per D9). Onager keeps every dyadic SQL lane; reviving a dyadic weighted lane needs its own proposal |
| D17 | GPL-family deps integration-clean; igraph REOPENED as second dyadic engine in the main venv (operator decision 2026-09-26). First-party code relicensed AGPL-3.0-or-later (commit f8ce2bc5, 2026-09-25), voiding D14's pilot-venv split and D16's license axis. Bridge + tests restored verbatim from commit 720e38ff (deleted at acbba048); igraph declared in pyproject. | Lane disposition: Leiden, weighted centralities, weighted shortest path, maxflow/mincut, isomorphism/motifs are SERVED again (dyadic, igraph); HGX keeps the higher-order seat — both seats live. scipy lane stays primary for L1a closeness/harmonic (shipped, exact, zero-dep); igraph digit-identical there adds nothing. D15's consumer-gated wiring discipline stands: prod route promotion (app.py/API/Onager dispatch handover) still needs a real consumer, not wiring ahead of demand. EasyGraph/Graphina verdicts were technical, unaffected |
| D18 | Switching policy for promotion decisions (operator ruling 2026-09-26, scipy_exact_universe S6): when a newer/cheaper engine makes a previously-impossible surface computable, classify by the OLD surface state before choosing default vs flag. (a) NULL/skipped/UNSERVED + maintenance-class cost (fits stamp/advisory lane) → DEFAULT it into the standing pipeline automatically — flags on nothing are unwired value, and defaulting protects no existing behaviour; no proposal round-trip needed, only record the convention. (b) existing sampled/approx GATE output whose exact version exceeds the gate budget or memory envelope → OPT-IN flag, cost documented beside it (S3 chains doctrine). (c) existing served output with a frozen contract and a different universe → SEPARATE surface, never overwrite (apply-refusal pattern). | Acting on (a) is automatic next time — no operator round-trip. Applied in S6: structure scalars + full-walk WF centralities stamped by default (`v_graph_structure`, `v_centrality_closeness_full/harmonic_full`, stamp wall 2.75 s → 27.5 s); exact chains stays opt-in per (b); full-walk never overwrites the 1,734-row contract per (c). Full table: doc/local/perf/graph_scaling.md §Switching policy |
| D19 | Research store cut over to DuckDB (2026-11-21): `memory/research.duckdb` is canonical and `memory/research.db` the frozen SQLite rollback anchor (`FINDATA_RESEARCH_ENGINE=sqlite`). Supersedes D2's "SQLite sole writer" and re-reads D1 as DuckDB-canonical with a SQLite anchor. | One engine behind the selector in `helpers/core/db_engine.py`; the graph cache stays a read-side projection. Record: `doc/improvements/archive/database/duckdb_research_swap_execution.md` |
| D20 | Algorithm engine is routed per lane through the `ROUTING` table (`helpers/graph/scipy_bridge.py`) — closeness / harmonic → scipy, betweenness → the L1b 2-core fold, s-t lanes and personalized PageRank → scipy with the Rust kernel first; Onager stays first choice for the remaining default dyadic metrics, with in-tree igraph / numpy / pure-Python twins as fallback (betweenness flipped 2026-09-23; kernel-first lanes landed 2026-11-14 → 2026-11-25). Recorded here 2026-12-05. | Refines D9's "Onager for ALL algorithms": the routed lanes are exact and cheaper than the fresh Onager path (fresh betweenness ≈40-50 s cold at VIGIL scale) and fail loud instead of falling through. Records: `doc/improvements/archive/graph/rust_bfs_kernels_stats_trails.md`, `rust_simd_cosine_hop_histogram.md`, `graph_kernels_ppr_lane.md` |
| D21 | Graph analysis runs over the FULL stock universe at corporate scale — every listed company and every corporate entity the store holds. A vault note is supplementary information on an entity, never a scope criterion; no lane's default population may be narrowed by note coverage (operator ruling 2026-12-05). Recorded consequence, executed 2026-12-06 (S9 close-out, measured): the six hyper metrics — full-universe centralities (93 s) and core-periphery (305 s) now DEFAULT to the 13-family `FULL_SOURCES` set (every family except country, the measured-degenerate giant star) per D18(a); communities stays on the 4 taxonomy families because full-scale communities is infeasible (L1 601 s timeout, full-scale killed); betweenness / closeness / harmonic keep serving the 1,730-name `graph_analytics_contract` universe (a separate surface per D18(c)); the eight centrality-universe metrics and `pagerank` already cover 20,662 companies. Validator scopes widened with the defaults (`hyper_freshness.SCOPE_FAMILIES`, `graph_scale_watch.LANE_SCOPE_FAMILIES` — derived from `FULL_SOURCES`, never a second hand-kept list). | A note-covered default scope would have removed 96.7% of `same_group` companies (12,762 of 13,202), 95.7% of `supplier_to` and 95.1% of `subsidiary_of` — the group companies and demerger children have no note by nature. Record: `doc/improvements/proposals/graph_reality_refresh_valid_from_durability.md` (S6) |

## 11. File Layout

```text
helpers/graph/   72 modules (2026-12-05), by role —
  cache + read     query.py csr.py edge_projection.py sector_membership.py
                   layout.py embeddings.py as_of.py
  engines          onager.py scipy_bridge.py l1_betweenness.py l1_mst.py
                   graph_fallbacks.py algorithm_wrappers.py igraph_bridge.py
  dispatch+report  algorithms.py stats.py analytics.py
  dyadic producers extract_relations.py _edge_writer.py derive_co_mentions.py
                   derive_cited_in.py derive_countries.py derive_indices.py
                   derive_themes.py derive_insights.py derive_cli.py
                   (RPT + shareholding sync live in helpers/maintenance/)
  events           derive_events.py derive_event_participants.py
  hypergraph       hyperedge_types.py hyper_arrow.py incidence_batch.py
                   derive_hyperedges.py derive_merger_hyperedges.py
                   derive_org_membership.py hyper_hif.py hyper_dating.py
                   backfill_hyper_dates.py
  hyper consumers  hyper_communities.py hyper_hysc.py hyper_centralities.py
                   hyper_core_periphery.py core_periphery_mle.py
                   hyper_spectral.py hyper_spectral_cluster.py hyper_trails.py
                   hyper_motifs.py hyper_predict.py
  relations+identity  metapath.py derive_relational_insights.py
                   context_pack.py name_dedup.py person_dedup.py
                   speaker_resolution.py speaker_census.py
  analysis+triage  a2_candidates.py co_supply.py bipartite_communities.py
                   scipy_matching.py semantic_clusters.py
                   ppr_edge_attribution.py suggest_relations.py
                   triage_*.py pattern_gate.py
Rust/graph_kernels/  all-pairs + limited BFS, personalized PageRank, Brandes
                   fold, hop histograms, FA2 repulsion, motif-null census,
                   windowed-shingle affinity (PyO3, parity-gated)
tests/           test_graph*.py test_hyper*.py test_onager_capabilities.py
                 test_integration_graph_algorithms.py test_graph_stats.py
                 test_api_graph*.py
doc/             graph_design.md (this file)
memory/          research.duckdb (canonical)  research.db (frozen anchor)
                 graph.duckdb (cache; gitignored)
snapshots/       parquet/ (git-tracked, restorable)  _schema.*.sql
db-backup/       *.snapshot.*.zst + *_backup.*.zst  (local scratch, gitignored)
```

Make targets: `graph-smoke` `graph-stats` `graph-algos` `graph-rebuild`
`update-extensions` `recompute-graph` `recompute-hyper` `stamp-centrality`
`derive-hyperedges` `derive-relational-insights` `hyper-predict-bank`
`snapshot` `maint`.

---
### History (compressed)

- **v1 (2026-07-17):** design; Phase 1 migration `relations`→`graph_edges`
  + property-graph layer; Phases 2-3 (real edges, endpoints, temporal
  `as_of`, UI) landed through 2026-07-28. Version 1.5-1.9 changelogs (disk
  persistence, schema rebuild bundles, market_cap tag migration) live in
  git history.
- **2026-08-14:** duckpgq RETIRED (A-E) — algorithms → Onager, MATCH →
  plain JOINs, SHORTEST → recursive CTE, property graph deleted; NetworkX
  retired; duckdb unpinned. `doc/improvements/archive/graph/duckpgq_retirement.md`.
- **2026-08-14/15:** graph_algos proposal Phases 1-3 — link prediction
  (apply-by-default), whole-graph metrics (graph-stats + /api/graph/stats),
  extra centralities (harmonic/katz/laplacian/local-reaching/voterank).
  `doc/improvements/archive/graph/graph_algos.md`.
