---
title: "Graph reality refresh — live census, doc refresh, ownership/loop truth, durable RPT edge dating, scaling-gate register"
status: executed
filed: "2026-12-05"
executed: "2026-12-05"
completed_md: "607"
area: "graph"
slices:
  - id: S1
    title: "Design docs refreshed to the live store (entities, edges, hyperedges, cache, routing)"
    status: executed
    executed: "2026-12-05"
  - id: S2
    title: "loop_members on the live ultimate_parent table + tracked DDL (company_query group crash)"
    status: executed
    executed: "2026-12-05"
  - id: S3
    title: "Re-derive the four relational-insight tables — SCC loop truth applied"
    status: executed
    executed: "2026-12-05"
  - id: S4
    title: "Restore RPT edge dating; the RPT loader stamps valid_from at mint; integrity counter; jv_with joins Class A; latest period by date"
    status: executed
    executed: "2026-12-05"
  - id: S5
    title: "Row-provenance convergence (maint-full PRE_FULL pass) — 19,712 rows stamped; the TIER2 tail is owed, see S9"
    status: executed
    executed: "2026-12-05"
  - id: S6
    title: "Core analysis universe — RULED 2026-12-05: no scoping; analysis runs at full stock-universe / corporate scale, notes are attributes (D21)"
    status: executed
    executed: "2026-12-05"
  - id: S7
    title: "Canonicalise the RPT relationship classes (4,925 relationship texts -> typed roles); S7a/b/c executed: rpt_role stamped + backfilled, group scoping by role, associate_of/promoted_by/controlled_by_kmp minted"
    status: executed
    executed: "2026-12-05"
  - id: S8
    title: "Two-way supplier dating, hyper freshness on hyperedge change, scale-watch lane scope, layout-ceiling watcher"
    status: executed
    executed: "2026-12-05"
  - id: S9
    title: "Owed — typed DATE for parsed source columns, full-universe extension of the hyper and contract lanes"
    status: executed
    executed: "2026-12-06"
  - id: S10
    title: "maint.py exit re-stamp — no maint-full exit leaves a centrality-less graph cache (a rebuild ran, no stamp followed, stamps missing)"
    status: executed
    executed: "2026-12-05"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Graph reality refresh — live census, doc refresh, ownership/loop truth, durable RPT edge dating, scaling-gate register

**Date:** 2026-12-05 · **Status:** PROPOSED (S1–S8 and S10 executed same
day; S9 open) ·
**Area:** `doc/design/{db_schema,graph_design,ontology}.md`,
`helpers/maintenance/{related_party_sync,date_edges,maint}.py`,
`helpers/graph/derive_relational_insights.py`,
`helpers/misc/database_integrity_check.py`,
`helpers/validators/{graph_scale_watch,hyper_freshness}.py`,
`helpers/research/company_query.py`

## 1. Motivation

Operator ask 2026-12-05: understand all recent graph work "including edges
created for companies", then (in order) a doc refresh to reflect reality,
an examination of every scaling gate that has fired, and new algorithm runs
to extract meaning from the relations. A read-only census of the live store
(`connect_funnel(read_only=True)`) showed the design docs describing a graph
roughly half the real size, and four defects the docs' staleness was hiding.
Later the same day: "what about the other scaling gates we have flagged and
some of which fired", "isn't ISO date the standard format — why was this
even allowed", and the scope ruling recorded as D21 (notes are
supplementary information; graph analysis runs at full stock-universe /
corporate scale).

## 2. Evidence (measured 2026-12-05, this box)

| Quantity | Docs said | Live store | Note |
|---|---|---|---|
| entities | 24,733 | 32,236 | 29,656 companies / 1,607 persons / 531 institutions / 143 sub_sectors / 135 editions / 54 indexes / 42 sectors / 23 countries / 22 exchanges / 12 themes / 10 super_sectors |
| graph_edges | 61,680 (17 of 19 types) | 106,644 (18 of 20 types) | growth = 2026-11-11 RPT replay (+27,166) + 2026-12-04 ticker/exchange layer (~19.7k) |
| hyper_edges / incidences | 3,447 / 43,869 | 4,149 / 66,838 | 15 families; 28,868 member entities |
| graph cache objects / schema | 44 / v17 | 45 stamped / v18 | e_home_country added; 36 after a data-only rebuild until `stamp-centrality` |
| graph_analytics | 208,942 rows, "21 + 1" metrics | 248,389 rows, 23 metric keys | |
| edges with valid_from | "46,045 rows dated" (graph_alpha_lane) | 23,242 before / 84,873 after | 79.6%; see 2.2 |

### 2.1 Where the edges are (live 2026-12-05)

| edge_type | rows | dated | source |
|---|---|---|---|
| same_group | 24,729 | 24,685 | 99.8% VIGIL RPT |
| supplier_to | 18,286 | 18,275 | 99.9% VIGIL RPT |
| subsidiary_of | 17,357 | 17,302 | 99.5% VIGIL RPT |
| home_country | 10,485 | 0 | ticker suffix (new type 2026-12-04) |
| listed_in | 10,134 | 0 | ticker suffix -> exchange (reworked 2026-12-04) |
| semantic_peer | 8,911 | 8,886 | embeddings |
| listed_on_index | 6,627 | 6,604 | 281 closed by the vintage sweep |
| competes_with | 3,577 | 3,525 | 96% yfinance |
| invested_in | 2,128 | 2,128 | institution 1,449 / person 596 / company 83 |
| cited_in | 2,066 | 1,772 | OKF provenance |
| jv_with | 1,507 | 1,444 | 94% VIGIL RPT |
| exposed_to 359 · belongs_to 185 · rated_by 212 · acquired 56 · regulated_by 17 · approved_by 7 · customer_of 1 | | | |
| penalized_by, co_mentioned_in | 0 | | registered, zero rows |

Only one edge TYPE is new in the window (`home_country`); the growth is
what existing types carry. Every one of the 61,631 VIGIL rows is dated
(same_group 24,685 · supplier_to 18,268 · subsidiary_of 17,267 · jv_with
1,411).

### 2.2 The four defects the census found

1. **Live consumer crash.** `company_query group` raised a Binder Error on
   `loop_members` from 2026-11-30: the SCC loop-truth arc landed two readers
   of that column, but the live `ultimate_parent` table was last derived
   2026-11-29 10:33 and never carried it.
2. **Edge dating wiped.** The graph alpha lane dated same_group 10,299 /
   supplier_to 16,007 / subsidiary_of 7,325 rows from the filing period. The
   2026-11-11 entity-subject replay re-minted all 61,631 VIGIL rows on
   2026-11-12 without `valid_from` (the RPT loader wrote no validity window);
   coverage fell to 0 / 7 / 35. Every row still carried
   `properties.period_end`.
3. **Stale derived tables.** `ultimate_parent` and `hidden_connections` were
   flagged `repointed` in `derived_cohort_meta` (a fold re-pointed names
   without re-derivation).
4. **Unstamped provenance.** 19,712 rows of the 2026-12-04 ticker/exchange
   layer carried NULL `source_tier` (that layer ran `make maint`, not
   maint-full).

### 2.3 Two more the second pass found

5. **Supply periods chosen by string order.** `_SUPPLY_SQL` took
   `MAX(period_end_date)` over `DD-MON-YYYY` text. `MAX` on a VARCHAR is
   lexicographic, so 1,771 of 19,661 supply pairs (9.0%) got a real but
   not-latest period (the census: 12,436 pairs are multi-period), and the
   same-period two-way test compared string maxima. The ISO sibling
   `period_end_date_parsed` was complete all along (356,473 of 356,473,
   consistent). Same class, same day, one site over: the RPT history in
   `company_query` ordered periods by the printed text. This is the second
   occurrence of the class — #316 (`graph_analytics_staleness_comparison`,
   2026-09-29) fixed a lexicographic timestamp comparison at one site and
   produced no standing rule. Why it was allowed: both columns are VARCHAR.
   A typed `DATE` cannot hold `31-MAR-2026`; text can, and nothing in the
   engine or the lint layer objects to ordering it. (Day-first text such as
   `DD-MM-YYYY` would not have sorted either — only year-first does.)
6. **Hyper metrics behind the hyperedge store.** 2,157 hyperedges were
   re-derived on 2026-12-04 (subsidiary +1,450, supply +688, demerger +17,
   country +2; +10 edition for the Nov 25 lanes) after every hyper lane's
   last run (ho/s 2026-11-25, communities 2026-12-01, core-periphery
   2026-12-03). The freshness check passed the store: it keyed on the entity
   population only. After the operator's `make recompute-hyper` the row
   counts moved (hypermmsbm 1,110 -> 1,135, ho_pagerank 1,225 -> 1,232) —
   the metrics it replaced were materially behind.
7. **Counterparty apply crashed maint-full.** `derive-hyperedges --apply
   --roles` updated `events.counterparty_entity` through a scalar subquery
   that searched `entities` across three tiers — when two entity rows
   satisfy one tier (case variants, a shared `normalized_name`), DuckDB 2.x
   raises instead of silently picking a random row (the silent-wrong-answer
   class again; 2.x turned it into an error). Aborted maint-full run 5 at
   26 of 27 steps. Fixed the same day: the resolver resolves to ONE stored
   name in Python (deterministic on collision) and the apply is a plain
   assignment; regression tests in `tests/test_hyper_incidence.py`.

### 2.4 What runs at full scale — the universe inventory (D21)

| metric group (keys) | population | companies (of 29,656) | at full scale? |
|---|---|---|---|
| degree, eigenvector, katz, laplacian, local_reaching, louvain, wcc, local_clustering (8) | 22,220 | 20,662 | yes — every company holding a non-ticker, non-index edge; 5 ticker-only companies are in it |
| pagerank, pagerank_weighted (2) | 20,747 | 20,662 | yes (ECONOMIC edge set) |
| link_prediction · hyper_link_prediction (2) | 13,943 · 1,537 | 13,943 · 1,264 | payload metrics, replace-on-write |
| betweenness, closeness, harmonic (3) | 1,730 | 1,182 (4.0%) | **no** — the frozen `graph_analytics_contract` list |
| hypermmsbm_community, hysc_community, ho_pagerank, s_betweenness, s_closeness, core_periphery (6) | 1,135–1,234 | 1,232–1,234 (4.2%) | **no** — default sources are the taxonomy families |
| semantic_cluster (1) | 1,210 | 1,210 | by nature — needs note embeddings |
| voterank (1) | 10 | 8 | payload metric |

The six hyper metrics' default sources are `sector,theme,industry,sub_sector`
(`DEFAULT_SOURCES` in all three lanes); those families have 1,234 member
entities and 1,220 of them carry a vault note. The hyper analysis has been
running on the note-covered universe in practice.

## 3. Design

Slices, in the order they were executed. Order matters: the loader fix (S4a)
lands before maint-full (S5) so the sync lanes cannot wipe the dating again.

- **S1 — doc refresh.** `db_schema.md`, `graph_design.md`, `ontology.md`
  rewritten to the live numbers above: store framing (DuckDB-canonical since
  2026-11-21), per-type edge table, per-family hyperedge counts, the 23
  `graph_analytics` metrics with populations, per-lane engine routing, all
  23 API routes, the file layout, and decision-log rows that had landed but
  were never recorded (D19 DuckDB-canonical store, D20 per-lane routing;
  D21 added with the S6 ruling). Also repaired `proposals/README.md`: the
  2026-12-04 commit dropped the index link of the live ticker/exchange
  proposal.
- **S2 — `loop_members`.** One `ALTER TABLE ultimate_parent ADD COLUMN
  loop_members TEXT` through the house connect (the migration statement the
  derive lane itself runs), then `make schema-dump` — a 2-line diff in
  `schema/duckdb/research.sql`.
- **S3 — re-derive.** `derive_relational_insights.py --apply`:
  ultimate_parent 29,656 rows, hidden_connections 41,323, supply_chokepoints
  9, competitive_overlap 8,160; all four cohorts now `derived`. Root kinds:
  self-root 21,224 · chain-root 6,523 · cycle-member 1,101 (loop membership
  stored) · cycle-guard 808 — the split the loop-truth arc designed.
- **S4 — durable dating.**
  a. `date_edges.period_end_date(props)` is THE one RPT dating rule:
     `properties.period_end`, otherwise the LATER of a cross-period
     survivor's `sale_period_end` / `purchase_period_end`. The RPT loader's
     `_valid_from` delegates to it, so the lane and the loader cannot drift;
     on conflict an existing date is kept and a NULL is filled (COALESCE).
     Ruling on two-way rows: the later filing — the row's properties quote
     both filings, so an earlier `valid_from` would leak the later one into
     an as-of view.
  b. `date_edges.py`: `jv_with` joins CLASS_A_FAMILIES (1,411 rows).
  c. `check_validity_window` reports `undated_rpt_rows` — VIGIL rows that
     carry a filing period but no `valid_from` — summed into its warnings.
  d. `_SUPPLY_SQL` takes the latest period by DATE (`arg_max` over
     `period_end_date_parsed`) for the pair and for each direction;
     `company_query` orders the RPT history by the ISO sibling.
  e. Tests: a real mint asserts every RPT edge is dated; the two-way survivor
     is dated to the later filing; latest-by-date beats latest-by-string;
     same-period two-way is judged by date.
- **S5 — maint-full** (`maint.py --full`). The PRE_FULL row-provenance step
  converged `source_tier` (19,712 rows mapped; 2 older NULL rows remain).
  Four runs on the day; the last passed 15 of 16 steps and aborted at
  `rebuild-doc-search` — the routine mid-arc divergence (HEAD moved
  `c75e0956c` -> `19166c648` under it as a fold landed). Runs 1–3 stopped
  earlier: the trample guard over another session's in-flight note edits
  (not forced), four stale sector-note indexes (regenerated), and a lock
  held by a concurrent test run of this session's own. Operator ruling:
  no rerun loop. The TIER2 tail is owed (S9).
- **S6 — RULED 2026-12-05 (D21): no scoping.** As filed, the default scope
  for relation algorithms was the vault-covered universe, on the premise
  that the centrality population held "thousands of degree-2 stubs". Both
  halves were wrong. Operator objection: "we track relations like group
  companies, demergers etc and many of those have no notes" — measured:

  | family | companies reachable | with a vault note | without |
  |---|---|---|---|
  | `same_group` | 13,202 | 440 | 12,762 (96.7%) |
  | `supplier_to` | 11,979 | 518 | 11,461 (95.7%) |
  | `subsidiary_of` | 10,269 | 508 | 9,761 (95.1%) |
  | `jv_with` | 1,489 | 259 | 1,230 (82.6%) |
  | `demerger` hyperedge members | 33 | 21 | 12 |

  A note-covered scope (1,220 companies) would have removed 19,439
  relation-bearing companies. And the premise was false: the 22,220-node
  centrality population holds 5 ticker-only companies, not thousands. The
  ruling: "note is just additional info we gathered but all our graph
  analysis has to run at full stock universe/corporate scale." Recorded as
  D21 in `graph_design.md` §10. Consequence, not yet executed: the nine
  keys in §2.4 that run on 1.2–1.7k nodes (S9).
- **S7 (executed 2026-12-05: S7a/b/c) — RPT relationship classes; census executed.**
  `rpt_transactions` carries 356,473 rows over 4,925 distinct
  `relationship` texts — 3,196 after a case/space fold and cutting the
  third-party tail after " of "; 2,159 of those have <= 10 rows; the top 12
  cover 53.7% and the top 30 cover 68.0%. (The "640 folded classes" quoted
  at filing was the folded count on the role-tagged `group` incidences of
  the research store, not this table.) Today's ladder
  (`classify_relationship`) yields five outcomes over rows: `same_group`
  128,865 (36.2%) · dropped 103,315 (29.0%) · `sub_fwd` 101,914 (28.6%) ·
  `sub_rev` 12,763 (3.6%) · `jv_with` 9,616 (2.7%). What the census shows:

  1. `same_group` is a catch-all for relations with different meaning:
     fellow subsidiaries ("fellow subsidiary" 38,794 · "fellow subsidiaries"
     4,245 · "subsidiary of …" 20,978 · "wholly owned subsidiary of …" 4,082),
     promoters ("promoter group" 5,886 · "promoter" 1,701 · "promoters group"
     1,026), associates ("associate" 3,395 · "associates" 1,387 · "associate
     company" 1,272 · "fellow associate" 1,023 — significant influence, not
     common control; not a group company), common control ("entities with
     joint control or significant influence over entity" 2,750 · "entity
     under common control" 1,163), untyped ("group company" 1,578 · "group
     entity" 1,091).
  2. Corporate relations dropped entirely, because the personnel guard is
     right for directors and wrong for these: KMP/relative-controlled
     entities (rel_group `KMP/Dir Controlled`, 7,188 rows), trusts
     (`Trust`, 1,260), government-controlled peers (`Govt/PSU`, 526),
     investors (`Investor`, 220), "parent" 539, "holding" 528, "sister
     concern" 259, "jointly controlled" 236.
  3. About 19.7k rows carry a transaction with an unspecified role ("other
     related party" 16,306 · "others" 1,552 · "other related parties" 1,065).
  4. The subsidiary catch-all misses misspellings: "subsidary" 199,
     "subsidairies" 183.
  5. Direction-ambiguous texts are minted with a direction: "holding
     subsidiary" 2,096 and "holding-subsidiary" 1,438 name a holding–
     subsidiary PAIR without saying which side the counterparty is; all
     3,534 rows are minted `sub_fwd`.

  First-cut typed-role vocabulary, with each role's share of source rows
  under a simulated ladder (a sizing estimate — the simulation's own
  ordering errors are the traps listed after it):

  | role | relation | example texts | today | share |
  |---|---|---|---|---|
  | `subsidiary` | down | subsidiary, wholly owned subsidiary | sub_fwd | 28.7% |
  | `fellow_subsidiary` | lateral | fellow subsidiary, subsidiary of <third party> | same_group | 24.1% |
  | `related_party_unspecified` | unknown | other related party, others | dropped | 9.3% |
  | `kmp` · `kmp_relative` | persons, no corporate edge | director, KMP; relative of … | dropped (correct) | 8.9% · 3.0% |
  | `kmp_controlled_entity` | KMP / relative interest | entities over which KMP … have control or significant influence | dropped | 4.2% |
  | `promoter` | named promoter | promoter, promoter group | same_group | 4.1% |
  | `parent` | up | holding company, parent company | sub_rev | 3.4% |
  | `ultimate_parent` | up | ultimate holding company | sub_rev | 3.3% |
  | `associate` | significant influence | associate, associate company | same_group | 3.0% |
  | `joint_venture` | shared vehicle | joint venture | jv_with | 2.5% |
  | `common_control` | shared controller | entity under common control | same_group | 2.1% |
  | `step_down_subsidiary` | down, grandchild | step down subsidiary | sub_rev (A-prime) | 1.6% |
  | `group_company` | untyped group member | group company, group entity | same_group | 1.0% |
  | `trust` · `government_controlled` · `investor` | fiduciary · state · shareholder | trust · government-controlled · investor | dropped | 0.4% · 0.3% · 0.1% |

  Traps a real ladder must handle, each seen in the simulation: lateral
  tails that name the top of the tree ("fellow subsidiaries and
  subsidiaries of ultimate holding company" 1,736 · "joint venture of
  ultimate holding company" 1,590 · "associate of parent company" 2,337 ·
  "key managerial personnel (kmp) of …" 1,506) — the third-party-tail and
  personnel guards must run BEFORE the parent rules; the same folded text
  splits by its tail ("subsidiary of …" is `same_group` for 20,978 rows and
  `sub_fwd` for 2,448 — "of the company" is the filer's own subsidiary, and
  a role map must keep the split); "holding-subsidiary" needs a direction
  rule; misspellings need an alias list or a fuzzy fold.

  Design options, for the operator: **S7a (recommended first slice)** stamp
  `properties.rpt_role` on every RPT edge at mint — additive, replay-safe,
  no new edge type, readers filter on it. **S7b** scope the `group`
  hyperedge family by role (associates, KMP-controlled entities and trusts
  are not under common control) — changes membership, so the hyperedge
  derive and the hyper metrics re-run. **S7c (optional)** promote roles to
  edge types (`associate_of`, `promoted_by`, `controlled_by_kmp`) —
  first-class queryable, but touches the 20-type registry, the integrity
  check, the schema docs and the hyperedge derive. Never auto-applied: the
  ladder lands as a dry-run plan reviewed against the filer sets first.

  The first-cut ladder is now IN CODE behind `related_party_sync.classify_role`
  (18-role `RPT_ROLES` vocabulary; benefit plans before personnel; the KMP
  family split into controlled entities / relatives / officers; lateral
  tails before upward rules, with step-down texts outranking the lateral
  tail — "step-down subsidiary of X" names a grandchild, not a co-member;
  the filings' own misspellings "subsidary" / "subsidairies" are caught).
  `related_party_sync --roles-plan` prints the plan read-only over
  `rpt_transactions`: per-role rows / filers / texts, the meaning-changing
  moves vs today's five-class outcome, and the top texts per role for the
  review. 12 tests in `tests/test_related_party_sync.py`. The live plan run
  is recorded in the Execution record.

  **Executed 2026-12-05 (the operator chose all three slices).** S7a:
  `rpt_role` is stamped into the minted properties of every RPT edge
  (group and supply pairs) and `--roles-backfill` stamps the existing rows
  (dry-run default; live: 18,254 of 56,904 changed, idempotent). S7b: the
  `group` disclosure sets are scoped by each member's dominant role
  (`_NON_GROUP_ROLES`: associates, KMP/relatives, KMP-controlled entities,
  trusts, government-controlled, investors, benefit plans are not under
  common control) — live 602 RPT sets → 534 kept, 2,380 members dropped.
  S7c: the three roles became first-class edge types
  (`associate_of`, `promoted_by`, `controlled_by_kmp`), registered in
  `helpers/graph/query.py` (schema version 19: `e_associate`, `e_promoted`,
  `e_kmp_controlled`) and in every vocabulary (integrity roster,
  `ontology.md`, `graph_design.md`, the app, metapath, context pack,
  igraph bridge); live 2,928 / 3,638 / 5,095, `same_group` 19,735.
  The eval gate REJECTed `edge-rallis-india-same-group` (Tata members that
  leave `same_group` for the typed edges) and was accepted with
  `--expect-shrink` for exactly that declared re-base: ACCEPT, 239
  questions, 0 reasons.
- **S8 — executed 2026-12-05.**
  - Two-way supplier dating: the 770 cross-period survivors dated (dump
    `date_edges_pre_apply_20261205_c.json` under /mnt/data/tmp); histogram
    2025-09 52 · 2025-12 7 · 2026-03 700 · 2026-06 11. All 61,631 VIGIL rows
    dated; `undated_rpt_rows` 0; total 84,873 of 106,644 (79.6%).
  - Hyper freshness: `hyper_freshness.py` adds the hyperedge-change rule —
    a metric's last run must postdate the newest `hyper_edges.created_at`
    WITHIN the default hyper-lane scope (`sector`, `theme`, `industry`,
    `sub_sector` — the union of the three lanes' DEFAULT_SOURCES, drift-pinned
    to them by test). Timestamps are parsed per value, never MAXed as text.
    Live verdicts: FAIL on landing (population-only rule), OK after
    `make recompute-hyper`, then FAIL again after maint-full's S0 prune
    re-minted 2,138 OUT-OF-SCOPE rows — the scoping is the second iteration.
    Limits: a deleted hyperedge leaves no stamp; membership growth on an
    existing hyperedge re-stamps nothing (covered by the recompute CLI's
    live-vs-stored print). The check sits in the advisory gate.
  - created_at semantics: `derive_hyperedges`' S0 prune deletes and
    re-inserts whole threshold families; without preservation, unchanged
    rows re-stamp and created_at stops meaning "content changed" (this
    exact false STALE). The prune now captures `(edge_type, label) ->
    created_at` and restores it on surviving labels; new/changed labels
    keep fresh stamps. Unit-pinned in `tests/test_s0_created_at.py`.
  - Scale-watch lane scope: the hyper WARNs decide on the lane-scope
    maximum (`sector`, `theme`, `industry`, `sub_sector` are out of scope);
    the line prints both numbers — `max hyperedge=6,016 all families, 103
    in lane scope; clique tax=28,508,827 / 57,993 dyads`.
  - Layout-ceiling watcher: `layout-ceiling-watch: v_node=32,236 of 50,000
    (64%) OK`, WARN at 80%.
  - Tests: dating lane + loader 77 (10 new) · company_query 72 (fixture
    extended) · hyper-freshness 10 (4 new) · scale watch + integrity +
    hyper-freshness files 146.
- **S9 (EXECUTED 2026-12-06 in its own arc: `doc/improvements/archive/graph/graph_reality_s9_closeout.md`, completed.md #609; state updated 2026-12-09).** Typed DATE landed (live sources.duckdb: `rpt_transactions.broadcast_date_parsed` / `period_end_date_parsed` are DATE); full-universe feasibility measured and centralities + core-periphery defaulted to `FULL_SOURCES`; the Devyani/Sapphire effective date stays blocked (no NCLT order). Done: the TIER2 tail
  (run 8, 35 of 35) and the supply-pair convergence (same day, see the
  Execution record). Still open, both need their own arc:
  - **Typed DATE for the parsed source columns.**
    `rpt_transactions.period_end_date_parsed` / `broadcast_date_parsed` are
    ISO VARCHAR. A real `DATE` makes ordering by the printed column a type
    error instead of a silent wrong answer. Sources-store DDL change
    (migration + replay). Non-ISO raw values live in exactly three columns:
    those two raw siblings and `credit_ratings.broadcast_datetime`.
  - **Full-universe extension (D21).** Bring the six hyper metrics and the
    three contract centralities to the full universe — measured
    feasibility runs first (§5).
- **S10 — executed 2026-12-05: the exit re-stamp.** Operator ask: "what
  clears the v_centrality and why since i have to run stamp-centrality
  manually". A data-only rebuild drops the `v_centrality_*` tables by
  contract (#271: a stamp belongs to exactly one edge set; absence =
  compute on demand), and the re-stamp is its own lane because the stamp
  cost minutes when the split was made. The gap was wider than the abort
  that exposed it. `--full` elides the TIER1 stamp, re-stamps once at TIER2
  step 8, then rebuilds AGAIN at step 16 — `graph-rebuild-h` runs the same
  `query.py rebuild`, whose patch path drops the stamps on any edge/vertex
  change — with no stamp after it. So an abort inside the seven-step window
  (run 4) and a clean run whose tail rebuild saw an edge change both ended
  centrality-less, to "re-warm on the next plain maint" — skipped whenever
  the store is quack-served. Fix in `maint.py`: `main()` tracks every
  rebuild (opens) and stamp (closes) by step name; if the run ends with the
  window open, the exit path runs the recipe's own stamp command once,
  labelled `stamp-centrality (exit re-stamp: a rebuild ran, no stamp
  followed)` — never under a served store (skipped and reported), never in
  a dry run, never as a retry of a recipe stamp that just failed. A
  read-only probe of the cache can only VETO: no re-stamp when it
  positively finds the stamps (a hyper-only patch keeps them). A cache it
  cannot read answers None and the step record decides — the first version
  read "unreadable" as "not missing", and a live check caught it: the
  quack server restarting held the lock, the probe returned False, and the
  re-stamp would have been skipped silently. A failed exit re-stamp is a
  reported failure. 13 tests in `tests/test_maint.py`; the probe uses the
  house memory-cap connect. The tables run 4 dropped were restored by the
  operator (`make stamp-centrality`; 45 objects again).

Alternative rejected: re-dating by re-running the RPT replay. It needs the
network source and rewrites 61k rows to recover a column the dating lane
restores from stored properties in one pass.

## 4. Scaling-gate register (measured 2026-12-05)

Run live: `helpers/validators/graph_scale_watch.py --check` (exit 0). Under
D21 the question for each gate is not "which entities can we drop" but
"what keeps a full-scale run feasible".

| Gate | Threshold | Live | Fired? | Disposition |
|---|---|---|---|---|
| Dyadic T1 tripwire (`e_all_und`) | warn 500k, fire 1M | 241,958 (0.24 of T1, 0.48 of warn) | no | nothing now; review at 400k |
| Hyper incidences | warn 100k, fire 250k | 66,838 (0.67 of warn) | no | nothing now; growth is owned by `group` (13,209 members), `subsidiary` (8,522), `supply` (6,239) |
| Max hyperedge | warn 1,000 | 6,016 all families (`country/india`); 103 in lane scope | fired | closed for lane defaults — the watcher decides on the lane-scope maximum; `country` stays out of default hyper-lane scopes (standing rule, as `index`) |
| Clique tax ΣC(m,2) | warn 3.4M (louvain OOM anchor) | 28,508,827 all families (8.4×); 57,993 in lane scope | fired | closed for lane defaults (same change); a lane that wants `country` splits it by listing venue or reads the dyad store |
| Layout ceiling | 50,000 nodes, WARN at 80% | 32,236 (64%) | no | now watched; ~7.8k of headroom to the WARN line — raise `_MAX_NODES` or sample when it fires |
| Chains cap | 6,000 | edge-touched 31,086 (5.2×) | crossed | handled — exact all-roots stats from the Rust kernel; only pair display samples above 512 roots |
| `stamp-centrality` timing (gate-timing-watch) | >1.5× baseline and >5 s | 6.0 s -> 12.0–14.5 s; OK in advisory runs 5029 / 5039 / 5076 | fired 15× | NOT fixed — the baseline caught up, the leg did not get faster. Open perf slice: re-stamp only when centralities changed (the data-only rebuild drops `v_centrality_*` by design). S10 adds one conditional re-stamp at the end of maint-full |
| Hyper metric freshness (`make hyper-check`) | metric run postdates newest hyperedge | 6 of 6 STALE on landing; OK after `make recompute-hyper` | fired (new rule) | closed today; promotion to qa after two clean advisory arcs |
| Store size-watch | 1.5× warn, 2× act | re-based 2026-11-26 | fired, handled | — |
| `hyper_spectral` k2_cap | 300 | group / subsidiary / supply portfolios exceed it | n/a (probe) | opt-in probe only; raise the cap or scope before promoting the lane |
| Onager eigenvector convergence | 100 power iterations | FAIL printed inside `recompute-graph --all` at the 31k-node store (run 5); the step exits 0 and the metric keeps its previous stamp | fired | watch — one metric left stale per recompute; raise the iteration budget or scope the metric, on a measurement |
| Perf gate | per-leg budgets | raised on measurement | — | no PASS since run 5018 (2026-12-01). Attributed: runs 5030 / 5060 / 5083 are CONTENDED verdicts (box load 4.2–5.3 on 4 cores; every FAIL row under budget — the gate refusing to trust timings on a busy box); 5040 was `static_checks` on that day's tree (green now) + `enrich_yfinance` 5.84 s vs 5.0 s with all 3 tickers failing to fetch. No leg regression; the gate needs an idle box |

Standing rule until a lane needs otherwise: keep `country` out of default
hyper-lane scopes, as with `index`.

## 5. Algorithm runs — what is worth doing, and what is closed

Nothing here was applied in this arc; item 2 was measured by dry run.
Ordered by leverage under D21.

1. **RPT typed roles (S7)** — the prerequisite for clean group membership:
   associates and KMP-controlled entities leave the `group` family, and
   promoters / parents / ultimate parents become addressable.
2. **Full-universe extension of the nine below-scale keys (§2.4) —
   measured, and the lanes split three ways.** The three hyper lanes are
   read-only without `--apply`, so each scope was dry-run on this box (4
   cores / 14 GB). L0 is today's default (the taxonomy families); L1 adds
   `group` + `subsidiary` + `supply`; L3 is every family but `country`.

   | lane | L0 | L1 | L3 | at the larger scope |
   |---|---|---|---|---|
   | s-walk centralities | 1 s | 57 s | not run | degenerate — s-betweenness top 10 all 0.098613, s-closeness 8 of 10 tied, ho-pagerank a Tata-group list |
   | core-periphery | 24 s (1,234 nodes) | 405 s (19,235 nodes) | 319 s (20,516 nodes) | usable — top 10 differentiates; 64% of nodes core at every scope |
   | hy-MMSBM communities | 7 s | timed out at 601 s | unfinished at 14 min | needs algorithm work |

   The 25% giant guard is relative to the loaded universe and excludes
   nothing at full scale (`index` max 1,005 = 3.5%; `country/india` 6,016 =
   20.8%), so the old reason for leaving families out does not apply. What
   does apply is cost and shape. Cost tracks pairwise terms ΣC(m,2), not
   node count: 57,993 at L0 · 1,300,228 at L1 · 2,782,056 with `index` ·
   2,798,369 at L3 · 28,508,827 with `country` (`index` alone is
   1,481,828). Shape: a star portfolio gives every member the same
   incidence row, so s-walk centralities tie at the top — the degeneracy
   the October `index` decision measured, arriving through `group` and
   `subsidiary`.

   - **s-walk centralities — do not extend.** The relation families are
     already served at full scale by the dyadic centralities; the lane
     keeps its taxonomy default, where it differentiates.
   - **core-periphery — extendable today** (5–7 min). Widen
     `DEFAULT_SOURCES` to every family but `country` when a consumer wants
     it.
   - **communities — the real candidate, and the one that needs work.**
     The cost is the pairwise-term SETUP, not the EM: a run limited to
     ONE iteration timed out at 600 s as well, so fewer iterations or a
     smaller K buys nothing. The work targets the pair-term construction
     itself — a pairwise-term budget (drop or split the few hyperedges
     that carry most of the terms), per-family fits, or a representation
     that never materialises the pairs. Measure by rung before any
     default changes.
   - **betweenness / closeness / harmonic** (1,182 companies): grow the
     1,730-name contract by the top-N-by-degree path named in
     `db_schema.md`; the cache already stamps full-walk closeness /
     harmonic (D18).

   Dry-run logs under /mnt/data/tmp/graph_census_20261205/hyper_ladder/.
3. **Ownership-DAG analytics** on the 17,357 `subsidiary_of` dyads now that
   loops are resolved: chain depth (to 9 live), multi-parent children,
   listed companies with no resolved apex.
4. **Supply position**: supplier concentration per buyer across 688
   portfolios, buyer power. The shared-supplier prediction has a
   pre-registration waiting on realized outcomes (5 of ≥20).
5. **Family reconciliation**: agreement between the 61 family/MNC sets, the
   602 filer sets and the `same_group` components
   (`helpers/maintenance/group_discovery_inventory.py`, read-only).

Hold: new link-prediction methods (0 scoreable outcomes to date — the
dating restored here is the precondition), and the recorded negatives
(motif census, spectral clustering to sector, hyperlink communities,
index-community fit).

## 6. Risks

- **Loader dating semantics** — `valid_from` is the filing period END, the
  conservative evidence date the alpha lane already chose; an as-of filter
  before that date excludes the row, biasing toward missing signal. A
  cross-period survivor is hidden until the LATER filing's period end.
- **Stale periods already stamped** — the 1,771 string-max pairs carry a
  real but not-latest period until S9 converges them.
- **Hyper-freshness rule is conservative** — a change in a family a lane
  does not read also reads STALE; the remediation is the same recompute.
- **S7 ladder traps** (§3): lateral tails, personnel-first order, the
  "of the company" split, direction-ambiguous pairs, misspellings.
- **Full-universe extension** multiplies the hyper lanes' input by ~23×;
  defaults do not flip before measured runs.

## 7. Non-goals

- No new edge types, no change to RPT classification, no auto-canonicalisation.
- No entity scoping of any kind (D21).
- Snapshot parquet refresh and tracked-snapshot convergence ride the
  operator's db_sync patch, not this arc.

## Appendix — raw measurement log

| Date | Command | Result | Notes |
|---|---|---|---|
| 2026-12-05 | read-only census via `connect_funnel(read_only=True)` | entities 32,235 · graph_edges 106,639 · hyper 4,149 / 66,838 | generation 1145757 |
| 2026-12-05 | `company_query.py group RELIANCE.NS` | Binder Error `loop_members` | before S2; rc 0 after |
| 2026-12-05 | `schema_dump.py` (dump, then `--check`) | 16 DBs match | after S2 |
| 2026-12-05 | `derive_relational_insights.py --apply` | 29,656 / 41,323 / 9 / 8,160 | S3 |
| 2026-12-05 | `date_edges.py --apply --dump …` (pass a, b) | 59,450 + 1,411 rows dated | S4; dumps under /mnt/data/tmp |
| 2026-12-05 | `date_edges.py --apply --dump …` (pass c) | 770 rows dated; `undated_rpt_rows` 0; 84,873 / 106,644 | S8 |
| 2026-12-05 | period-order census over `sources.duckdb::rpt_transactions` | 19,661 supply pairs · 1,771 string-max != latest | §2.3; `period_end_date_parsed` 356,473 / 356,473 |
| 2026-12-05 | date-shape census, both stores | 3 non-ISO raw columns, all in `sources.duckdb` | §2.3 |
| 2026-12-05 | `hyper_freshness.py` | FAIL 6 / 6 STALE, then OK | before / after `make recompute-hyper` |
| 2026-12-05 | S7 relationship-class census (read-only) | 356,473 rows · 4,925 texts · 3,196 folded | §3 S7; scripts under /mnt/data/tmp/graph_census_20261205 |
| 2026-12-05 | S6 scope sizing + universe inventory (read-only) | note-covered 1,220 · relation-bearing 21,304 · 9 keys below full scale | §2.4, §3 S6 |
| 2026-12-05 | `graph_scale_watch.py --check` | exit 0; max hyperedge 6,016 / 103 in lane scope | §4 |
| 2026-12-05 | `gate_query.py recent --gate perf --last 10` | no PASS since run 5018 | §4 |
| 2026-12-05 | pytest (dating lane, RPT sync, company_query, hyper freshness, scale watch, integrity) | 77 · 72 · 10 · 146 | after S4 / S8 |
| 2026-12-05 | hyper scope ladder — dry runs of the three lanes (`hyper_communities.py` / `hyper_centralities.py` / `hyper_core_periphery.py`, no `--apply`) | centralities 1 s → 57 s (ties) · core-periphery 24 s → 405 s / 319 s · communities 7 s → timeout 601 s, and timeout 600 s with `--n-iter 1` | §5; logs under /mnt/data/tmp/graph_census_20261205/hyper_ladder |
| 2026-12-05 | pytest `tests/test_maint.py` + `tests/test_maint_timing.py` | 65 passed (13 new) | after S10 |

## Execution record

- **2026-12-05 S1–S4 executed.** Doc refresh validated: static checks rc 0
  (ontology rosters green), 177 targeted tests passed, markdown lint clean,
  search indexes fresh, zero doc-drift anchors on the three docs. Store
  writes: one additive column, four derived tables re-derived, 60,861 edges
  dated. Pre-apply dumps for both dating passes kept under /mnt/data/tmp
  (regenerable from `properties.period_end`).
- **2026-12-05 S5 partially executed.** `maint.py --full`: PRE_FULL provenance
  pass APPLIED (graph_edges 19,712 mapped); run 1 aborted at
  `rebuild-note-search` (trample guard — HEAD moved to `8697bc8a6` during
  the run and the tree held another session's note edits). A background
  wrapper's `echo` masked the non-zero exit — read `maint_report.md` / the
  step table, never a wrapper's rc.
- **2026-12-05 S8 executed, S4 extended, S6 ruled.** Runs 2–4 of maint-full
  on the operator's "run the maint-full now" (run 2: four stale sector
  indexes; run 3: a lock held by this session's own concurrent test run —
  no store access while maint is in flight; run 4: 15 of 16, the mid-arc
  divergence). Operator then: "dont keep running maint-full in a loop. move
  on". Two-way dating applied and verified. The period-order defect found
  while verifying it, fixed in the loader and `company_query`. The
  hyper-freshness rule landed FAIL on the live store; the operator ran
  `make recompute-hyper`. S6 withdrawn and replaced by ruling D21 after the
  operator's objection; the "thousands of degree-2 stubs" premise corrected
  by measurement (5).
- **2026-12-05 S10 executed.** The exit re-stamp in `maint.py`. Its first
  test run failed on a CLEAN `--full` run and the failure was the finding:
  an earlier step listing in this session (a regex that ran past
  `TIER2_STEPS` into the elision set) had invented a tail stamp at step 28
  — TIER2 has 23 steps and its last rebuild, step 16, has no stamp after
  it. The fix therefore keys on the actual cache state, not on the abort.
- **2026-12-05 maint-full completed (runs 5-8, on the operator's "do
  maint-full first").** Run 5: 26 of 27, new defect — the events
  counterparty apply's scalar subquery (§2.3 item 7); fixed (resolve in
  Python, plain UPDATE) and folded. Run 6: 31 of 32 — `derive-hyperedges`
  and all three hyper lanes green; `static-checks --full` caught two
  working-set issues (the archived ticker proposal's unquoted
  `completed_md: 604` — a HEAD defect only `--full` surfaces — and this
  session's bare-negated sort keys in `roles_plan`); both fixed. Run 7:
  refused at the trample guard (the fold landed mid-run); indexes
  converged `--allow-stale`, plain check rc 0. Run 8: **35 of 35, PASS**.
  Store after: graph_edges 106,779 (84,873 dated; all 61,631 VIGIL rows
  dated), events 2,034 (1,575 counterparty resolved), hyper 3,574 edges /
  65,763 incidences (the convergence compacted 575 stale rows),
  ultimate_parent 29,656, cache 45 objects with 8 `v_centrality_*` tables,
  quack serving. Post-run `hyper-check` FAILed on out-of-scope mints →
  the family scoping + the created_at preservation above. One residual
  watch: Onager eigenvector convergence inside `recompute-graph` (§4).
- **2026-12-05 S7 live plan.** `related_party_sync --roles-plan` over the
  live 356,473 rows: subsidiary 28.7% · fellow_subsidiary 23.7% · kmp
  10.6% · related_party_unspecified 7.6% · kmp_controlled_entity 5.6% ·
  associate 4.3% · promoter 4.2% · joint_venture 3.3% · kmp_relative 3.3%
  · parent 2.5% · common_control 2.1% · step_down_subsidiary 1.4% ·
  group_company 1.0% · ultimate_parent 0.5% · benefit_plan 0.4% ·
  government_controlled 0.3% · trust 0.3% · investor 0.1%. The
  meaning-changing moves total ≈ 78k rows — chiefly same_group ->
  associate 15,225 / promoter 14,422 / common_control 7,214 and
  dropped -> kmp_controlled_entity 19,848. The operator then chose all of
  S7a/b/c (see the S7 section).
- **2026-12-05 S7a/b/c applied live.** `related_party_sync --group --apply`
  (the served store ignored the copy path, so this is the live store):
  purge subsidiary_of 17,267 / same_group 24,685 / jv_with 1,411, then
  50,311 edges re-minted; `same_group` 19,735, `associate_of` 2,928,
  `promoted_by` 3,638, `controlled_by_kmp` 5,095. `--roles-backfill
  --apply`: 18,254 of 56,904 RPT edges stamped. Eval gate: REJECT on
  `edge-rallis-india-same-group`, ACCEPT with `--expect-shrink` (239
  questions, 0 reasons). Graph cache rebuilt; integrity rc 0.
- **2026-12-05 supply-pair convergence applied (S9 item 2).** The
  fixed loader's pairs re-derived over the live store; 1,759
  `supplier_to` rows converged to loader-exact period keys and
  `valid_from` (1,141 from a string-max `31-MAR-2025`, 387 from
  `31-DEC-2025`, 231 cross-period survivors re-keyed). Idempotent
  re-run: 0. Dated coverage unchanged (84,873 — values moved, not
  coverage). Cache refreshed in the quack window (rebuild +
  stamp-centrality, 45 objects); hyper-check green under the scoped
  rule. Script: /mnt/data/tmp/graph_census_20261205/converge_supply_periods.py.
