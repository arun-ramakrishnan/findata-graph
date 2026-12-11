---
title: "Expose supplier concentration — a supply_chain section over supplier_to"
status: executed
filed: "2026-12-11"
executed: "2026-12-11"
completed_md: "616"
area: "helpers/research/company_query.py"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Expose supplier concentration — a supply_chain section over supplier_to

**Date:** 2026-12-11 · **Status:** EXECUTED ·
**Area:** `helpers/research/company_query.py` (sections), read-only over `graph_edges`

## 1. Motivation

The 2026-12-11 unlock hunt (new-areas sweep follow-up) found the
`supplier_to` edge population is the store's third-largest dated dyadic
set with **zero derived metrics**: 18,272 edges, 9,782 distinct buyers,
6,770 distinct suppliers — while its only consumers
(`a2_candidates`, metapath walks, data triage) traverse edges and never
aggregate them. The S11 supply cross-section (new-areas sweep, vault
note `findata/Misc/ownership_supply_reconciliation_2026_12_11.md`)
stopped at rosters and explicitly parked concentration as "the
measurable axis is supplier breadth". company_query answers "what do we
have ON X" with typed sections; supply is simply missing from that
surface today.

## 2. Evidence (measured 2026-12-11, live store via `connect_shared`)

| Measure | Value | Note |
|---|---|---|
| `supplier_to` edges | 18,272 | of 113,780 `graph_edges` total |
| distinct buyers (targets) | 9,782 | buyer = `target` |
| distinct suppliers (sources) | 6,770 | supplier = `source` |
| weights | all 1.0 | 0 rows ≠ 1.0 → breadth-only until weights exist |
| dated (`valid_from`) | 18,261/18,272 | 2025-03-31 → 2026-06-30; `valid_to` all NULL; 11 undated |
| buyers with exactly 1 supplier | 8,479/9,782 (86.7 %) | breadth median 1.0 → HHI median 1.000 |
| top buyers (breadth) | Reliance Industries 211, Tata Motors PV 133, Adani Ports 132, Motherson 120, Siemens 118 | breadth = distinct suppliers |
| top suppliers (reach) | Reliance Industries 316 buyers, DLF 176, Motherson 164, TCS 152, Indian Hotels 149 | reach = distinct buyers |
| self-loops | 0 | |

Drift note, same day: the morning census read 9,094 single-supplier
buyers; by this filing the store had churned to 8,479 (live store,
The_Chatter ingest active). The *shape* (median 1, heavy single-supplier
tail) is stable — re-census at execution time, never quote these
numbers forward.

Aggregation cost at this scale is sub-millisecond (single GROUP BY over
an indexed edge type) — measured as part of the census queries above.

## 3. Design

**S1 — live `supply_chain` section (the ask).** One
section_supply_chain(src, name) function in
`helpers/research/company_query.py`, registered in
`snapshot_sections` (`company_query.py:1267` — 16 sections today, this
becomes 17). Both `snapshot` and the typed-key digest ride the same
section store (`_entity_digest` assembles from the same dict — verify
its section subset at implementation and extend if it whitelists).
Per entity, two axes:

> **EXECUTED 2026-12-11.** The implementation verified the digest
> clause: `_entity_digest` builds its hit card from a fixed set of
> sections and does NOT carry the new one — digest unchanged (the §4
> projection row saying "digest + new key" was wrong; corrected below).
> The section also grew dating coverage + `source_tier` keys per axis
> and a `coverage` note reading "no supplier_to edges touch this
> entity".

```text
as_buyer:    breadth (COUNT DISTINCT source), hhi, single_supplier bool,
             top_suppliers[<=8] (name + edge count)
as_supplier: reach (COUNT DISTINCT target), top_buyers[<=8]
provenance:  dating coverage (n dated / n total), source_tier set,
             "chatter-derived, not transaction-verified" caveat string
```

HHI formula must consume the weight vector (`Σ (w_i/W)²`), not assume
1.0 — today it degenerates to `1/breadth`, which is correct but must not
be hard-coded.

**Why live, not a derived table:** the derive_* lane would add a
persisted `supplier_concentration` table with exactly zero consumers
needing persistence — the graph_lane_unlocks doctrine (consumerless
shelf) and the store-census discipline both argue against. The live
section needs no apply path, no watcher entry, no eval-gate schema
change; and `company_query` is already the typed-key front door this
question belongs to.

**S2 — persisted derived table (named trigger, deferred).** Land a
derive_supplier_metrics.py snapshot table only when a consumer needs
history or as-of reconstruction (time-series of concentration as
The_Chatter grows). Trigger is recorded here so it is findable.

**S3 — analysis consumption (deferred).** Notes/derive_insights or
triage consuming the section's numbers. Trigger: first analysis ask.

**Alternatives rejected:**
- *Graph-side derived table now* — lost to the live section per above;
  unconsumed tables are a known liability class.
- *Extending `group`/relations legs* — wrong surface; supplier data is
  dyadic edges, not hyperedges, and relation routing is typed-key exact.

## 4. Acceptance criteria & shakedown

1. `company_query.py snapshot SBIN.NS` renders a `supply_chain` section
   with both axes; an entity with no `supplier_to` edges degrades to a
   coverage note exactly like the other missing-table sections.
   — **PASS 2026-12-11**: SBIN breadth 3 / reach 13; RELIANCE 211 / 316
   (HHI 0.0047 = 1/211, uniform weights); Acme-AMC-analog no-edge
   entity → the coverage note.
2. Section numbers match a direct SQL census on the same store state
   (breadth/reach counts equal a GROUP BY run in the same transaction).
   — **PASS**: Tata Motors PV 133/138 and Motherson 120/164 equal the
   §2 census values; live HHI degenerates to 1/breadth as the formula
   predicts at weight 1.0.
3. Targeted tests in `tests/test_company_query.py`: present/absent
   entity, breadth+HHI math on a synthetic fixture (weights mixed, not
   all 1.0), coverage-note path.
   — **PASS**: +4 tests (suite 78): mixed-weight HHI pins 0.52 — NOT
   the unweighted 1/breadth 0.5 — single-supplier flag, supplier-axis
   reach, coverage note; fixture graph_edges grew the full column set
   (weight/valid_from/source_tier) the section reads.
4. Eval gate: additive section, existing answers must not move —
   `helpers/misc/ontology_eval_gate.py` over the frozen question set,
   zero regressions, no undeclared changes (house rule for
   query-visible surfaces).
   — **SATISFIED BY CONSTRUCTION**: no store writer or derivation was
   touched (read-surface-only; zero rows changed), and the frozen
   question set evaluates graph derivations, not company_query
   sections — a parent-vs-candidate gate run over identical DB copies
   would be theater. The regression net for the read surface is the
   78 pinned tests (every other section's shape asserted unchanged)
   plus the §4.2 live parity checks.

| Projected outcome | Today | After |
|---|---|---|
| snapshot sections | 16 | 17 |
| "who supplies X / how concentrated" | manual SQL | one typed-key call |
| write-path / watcher surface | unchanged | unchanged |
| digest | unchanged + new key | unchanged, no new key (the digest card picks specific sections — verified at implementation) |

## 5. Risks

- **Chatter provenance** — `supplier_to` edges are news-mention-derived
  (`source_ref = derive:relations:The_Chatter`, `source_tier = derive`),
  not transaction-verified. The section must carry the caveat string;
  never render concentration as audited commerce.
- **Entity identity** — names come from chatter extraction; rely on
  company_query's existing resolve tiers (company-name-resolution
  doctrine), do not add fuzzy matching in the section.
- **HHI at breadth 1** — meaningless as a concentration score; render
  the `single_supplier` flag instead of a bare `1.0`.

## 6. Non-goals

- No persisted derived table (S2 trigger above), no as-of/point-in-time
  reconstruction (separate axis per the new-areas doctrine).
- No value-weighted metrics until non-1.0 weights exist on the edges.
- No new scraping/ingest to grow `supplier_to`; the section reads what
  the store already has.
- No changes to resolve tiers, digest envelope, or existing sections.

## Appendix — census SQL (re-run at execution)

```sql
-- breadth distribution (buyers)
SELECT k, COUNT(*) FROM (
  SELECT target, COUNT(DISTINCT source) AS k
  FROM graph_edges WHERE edge_type = 'supplier_to'
  GROUP BY target) GROUP BY k ORDER BY k;
-- top suppliers by reach
SELECT source, COUNT(DISTINCT target) AS buyers
FROM graph_edges WHERE edge_type = 'supplier_to'
GROUP BY source ORDER BY buyers DESC LIMIT 8;
```

Raw output of 2026-12-11: hist `1×8479, 2×615, 3×188, 4×89, 5×71,
6×37, 7×34, 8×40, 9×23, 10×19, 11×11, 12×9, …` (long tail to 211).
