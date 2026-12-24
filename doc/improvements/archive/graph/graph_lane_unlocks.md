---
title: "Graph lane unlocks post-#456–#459 — matching quirk fix, group convergence, index centralities, backbone resilience + the unmet-trigger register"
status: executed
filed: "2026-10-31"
executed: "2026-10-31"
completed_md: "460"
area: "helpers/graph (scipy_matching.py, derive_hyperedges.py, hyper_centralities.py, l1_mst.py) + doc/improvements/pending.md"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Graph lane unlocks post-#456–#459 — matching quirk fix, group convergence, index centralities, backbone resilience + the unmet-trigger register

**Date:** 2026-10-31 · **Status:** EXECUTED (#460) ·
**Area:** `helpers/graph/scipy_matching.py`, `helpers/graph/derive_hyperedges.py`,
`helpers/graph/hyper_centralities.py`, `helpers/graph/l1_mst.py`,
`doc/improvements/pending.md`

## 1. Motivation

A repo + `doc/local` unlock sweep the morning after the 2026-10-30/31
arcs landed (completed.md #456 graph_analytics integrity, #457
hgx_over_dyads, #458 MST wiring, #459 matching wiring, plus the
embedded-DB audit) found six items the new state makes executable,
four of them worth slices. This proposal records them as slices and
freezes the STILL-GATED register (§5) so the next sweep does not
re-derive it. None of those arcs is reopened; everything here is
downstream of what they made true.

## 2. Evidence (measured 2026-10-31, this box)

| # | Unlock | Evidence |
|---|---|---|
| U1 | matching lane's Hall print is meaningless | `assign-feasibility` prints `max matching 8733/6083` — `s3_feasibility`'s `max_matching_size` is `len()` of scipy's permutation array = column count (8,733), never the matched count (958 on the same graph); `scipy_matching.py:115`. The wiring arc (completed.md #459) deliberately left this parked; `make graph-matching` now makes the wrong number one command from every user |
| U2 | `group` family staleness is structural | completed.md #457 widened `group` to 498 filer-keyed RPT disclosure sets fed by an upstream that REWRITES (S9 counterparty resolution mutates source_refs/properties); `apply_hyperedges` is ADD/UPDATE-only for every non-event family, so a filer set whose (source_ref, relationship) disappears lingers forever. The event family has an S1 convergence pass; `group` (and the curated `$.group` sets) has none |
| U3 | `index`-family centralities run TODAY | smoke: `hyper_centralities.py --sources index` → 57 loaded / 49 kept (8 giants, exactly as recorded); `ho_pagerank` near-uniform (0.00256–0.00259 — membership broadly shared), `s_betweenness` differentiates (top 0.0695). Healthy per hgx_over_dyads §2.5. Default scope (`DEFAULT_SOURCES`) still excludes `index` |
| U4 | MST backbone has a registered consumer | T1's unlock row (`doc/local/evaluations/graph_layer.md:901`): "backbone viz/resilience consumer is concrete". completed.md #458 serves top-5 edges; the resilience question (which backbone ties are the ONLY tie between their components in the FULL graph) is uncomputed |
| U5 | motif census is library-blocked, not store-blocked | #451 record corrected (#457 S5): the blocker is `compute_motifs`' `get_edges(size=order, up_to=True)` visibility (24.0% incidence coverage). A SQL census over `hyper_incidences` sees 100% — and the store now holds its densest-ever overlap substrate (index 753/744, filer sets 903/320) |
| U6 | `index` community fit is evaluable | 49 edges / 762 nodes survive the giant guard; the honest protocol (broad cap/theme-neutral indexes only) is pre-designed in hgx_over_dyads §2.3 with the circularity trap quantified |

## 3. Design

Ordered by execution. S1 first (only correctness item), S2 (staleness
is structural), S3 (decision), S4 (consumer). S5 records the
available-not-recommended tail.

### S1 — fix `s3_feasibility`'s `max_matching_size` (correctness)

`scipy_matching.py:115` computes `len(perm)`; scipy 1.18.1's
`maximum_bipartite_matching(mat, perm_type="row")` returns an array of
length #columns, so `len()` is the column count, not the match size.
Fix: count assignments (`int((perm >= 0).sum())` — the same idiom
`s2_matching` already uses). The printed Hall line
(`max matching {len}/…`) becomes a real Hall check: matched vs the
deficient-side size. Pin with a test that plants a known Hall
collision (the existing `test_s3_hall_collision` asserts the collision
fires — extend it to assert the MATCHED count too, proving the print
is no longer the column count). No CLI signature changes.

### S2 — `group` convergence pass (staleness)

Mirror the event family's convergence: after the regroup, any stored
`group` hyperedge whose label is NOT in the collected set (curated
`$.group` ∪ RPT filer refs) is stale and drops, with the drop count
printed in the derive report — same shape as the event S1 pass and the
D7 sub_sector prune. Guard the report so a first-run against an old
store shows what WOULD drop (dry-run prints, `--apply` deletes). The
8 curated corporate-group sets participate on the same terms.

### S3 — `index` centralities: decide the slot

Run `hyper_centralities.py --sources sector,theme,industry,sub_sector,index`
vs the default scope, compare live (values, wall, any store-row
churn), and pick: opt-in forever (document the measured shape in
`ontology.md` §`index`) or a default slot in `recompute-hyper`. The
ho_pagerank flatness (U3) is the argument AGAINST a default slot;
s_betweenness differentiation is the argument for. Whatever the pick,
the s-walk lanes' degeneracy census goes in the doc note. No
`graph_analytics` write without the decision.

### S4 — backbone resilience report (T1's registered consumer)

The MSF is a forest, so every forest edge is critical BY CONSTRUCTION
— the honest resilience question is on the FULL undirected projection:
which backbone pairs are bridges of the full graph (removal disconnects
their component) vs backed by alternate paths. Implement as a
`--format resilience` mode on `l1_mst.py` (bridge census over the full
projection — union-find rollback or DFS bridges, both trivial at 33k
undirected edges — cross-referenced with the forest edge list) printing
per-component: backbone edges, full-graph bridges among them, and the
largest tied-together components. Read-only; stats.py section gains one
line (bridge count) only if the mode lands clean.

### S5 — available, not recommended (no slices)

- **U5 SQL-native motif census**: one `hyper_incidences` GROUP BY over
  cross-edge 3-node overlaps, 100% incidence coverage. Still
  consumer-gated — the #451 NO-GO (no production motif lane justified)
  stands; recorded so the corrected record does not decay into
  "motifs are impossible". **MEASURED 2026-11-20, REJECTED as a
  production lane** (`archive/graph/harvest_promotions_and_census_writeup.md`
  §2.1–2.4: 1,258,775 distinct 3-node motifs, 17.0% cross-edge
  multiplicity ≥2; edition 77.1% is period-panel duplication, the
  partition families are definitional zeros). The clique-expansion
  half of the reopen trigger was then FIRED 2026-11-30 and also reads
  no signal (`archive/graph/hgx_unlock_shelf_probe.md` Lane 1 re-open
  block) — the visibility defect is no longer the blocker, the
  consumer is.
- **U6 `index` community fit**: opt-in run only, broad indexes only;
  the §2.3 evidence predicts an EM collapse at k≥12 — run only if a
  consumer asks.

## 4. Acceptance criteria & shakedown

1. **S1**: `pytest tests/test_scipy_matching.py` green with the
   extended Hall-collision test; `assign-feasibility` prints the
   matched count (958-class, not 8733) on the live store.
2. **S2**: dry-run on the live store prints the stale-set census
   (expected small — the family is one day old); planting a synthetic
   stale label in a tmp DB drops it under `--apply` and survives
   dry-run; the 8 curated `$.group` sets survive when their dyads
   exist.
3. **S3**: a written decision in `ontology.md` §`index` with the
   measured comparison; `recompute-hyper` unchanged unless the default
   slot wins.
4. **S4**: `make graph-mst --format resilience` prints per-component
   bridge counts; on a toy graph (path + triangle) the bridge census
   matches hand computation; live run read-only.
5. Targeted tests green (`test_scipy_matching.py`, `test_l1_mst.py`,
   `test_hyper_incidence.py`); `make static_checks` + md-lint pass;
   `make search-fresh APPLY=1` then plain rc=0 (doc/ changes).
6. No eval-gate bullet: nothing here changes query-visible store
   semantics (S2 removes rows no query should have been serving; S3
   defaults are decided, not auto-flipped).

## 5. Unmet-trigger register (STAYS GATED — frozen 2026-10-31; re-swept 2026-11-30, 2026-12-02, 2026-12-08 and 2026-12-13 — T3 closed, no other trigger flipped)

> 2026-12-13 sweep outcome: **no trigger flipped.** Environment unchanged
> (duckdb 2.0.1). Store census: `convo_search.duckdb` 1.54 GB vs the
> 3 GB trigger, `embed_cache` 276,241 rows vs the 500k triggers, live
> `note_search_vec` 19,441 × 512 vs the 10^5 GEMM trigger, cosine top-10
> 110.6 ms cold / 38–42 ms warm, `hyper_incidences` 113,008 (down from
> 117,399 on 12-11), layout 34,620 of 50,000 nodes (69 %, the S9 WARN
> line is 80 %). Scale watch quiet on all four axes. T3's raw shape is
> unchanged (1,154 investors × 177 targets, 2,128 edges); the per-sector
> assignment itself was NOT re-run. The graph store was lock-held by
> another process (PID 1104372), so graph-side figures come from the
> watch and the research store, not a direct read. The 2026-12-12 perf
> run (5226) went 1/39 with four `FAIL(contended)` legs — box under an
> external embed stream, not a lane regression; no leg was re-timed
> because the box was still loaded at sweep time.
>
> 2026-12-24 sweep outcome: **Mojo row flipped by operator ruling
> (explicit unpin).** The 2026-12-03 freeze is lifted; the lane is
> back in normal maintenance. Versions verified at latest:
> `mojo` 1.3.0 (421b1046) and `max` 26.8.0 (PyPI latest for both;
> the one missing shard `max-shmem-libs-26.8.0` was installed to
> complete the set). Lane verified live: `make mojo-build` reports
> binaries up to date, `make mojo-test` passes (7 files). No other
> row flipped: duckdb 2.0.1 = upstream latest, rust 1.100.1 =
> upstream stable, llama.cpp pin `e922afc` (2026-12-18) is ahead of
> the v1.2.0 release. (2026-12-24 also: sources.duckdb compacted
> 49.76 -> 30.26 MiB by copy-rebuild — VACUUM is a no-op for returned
> blocks at 2.0.1 — and D10 closed null-signal after the dating
> backfill gave the predict bank a real temporal split; see
> pending.md restatements.)
>
> 2026-12-08 sweep outcome: **one row FLIPPED (T3)**, one measurement
> refreshed (P2.2), the rest unchanged (duckdb 2.0.1, onager 0.5.0
> community build, convo index 1.49 GB vs the 3 GB trigger, `embed_cache`
> 269,365 rows vs the 500k trigger, `note_search_vec` 19,413 vs the 10^5
> trigger, cosine leg 41 ms warm).
>
> - **T3 `min_weight_full_bipartite_matching` — CLOSED (superseded +
>   trigger met).** The per-sector cut landed 2026-10-16 (#401, 84/84
>   zero exclusions) — 15 days BEFORE the freeze, so the row was already
>   stale when frozen and the 2026-11-30 / 2026-12-02 sweeps copied the
>   2026-10-16 figures without re-running. Live 2026-12-08: `invested_in`
>   is 1,154 investors × 177 targets; the raw full matching assigns
>   175/177 (98.9%, the same two Hall exclusions as #401 — Mitsubishi
>   Chemical Group, Sodexo), and the per-sector cut now assigns
>   **177/177, 0 excluded, 32 sectors**. The 29 targets that had arrived
>   since 2026-10-16 carried no company note (exchange-seeded stubs, no
>   `entities.file_path`) and so had no `sector_classification`; they were
>   labelled from vendor evidence via
>   `helpers/misc/backfill_sector_labels.py` (map
>   `helpers/misc/sector_labels_backfill.json`, 29 rows, source_ref
>   `backfill:invested_in_sector_labels:2026-12-08`) — the E5a note-tag
>   derivation is untouched for every entity that HAS a note. Two of the
>   stubs were duplicates of a note-backed company and were folded rather
>   than labelled: `PCBL Chemical` (minted 2026-09-22 from the listing
>   name "PCBL Chemical Ltd") and bare `PCBL` both fold into
>   **Phillips Carbon Black** (`findata/Companies/Chemicals/
>   Phillips_Carbon_Black.md`, ticker PCBL.NS, ISIN INE602A01031 — the
>   note body records the October-2024 legal rename to PCBL Chemical
>   Limited, so the stub name was the current one and the note title the
>   old one). Every child surface re-pointed with collision-drop
>   (graph_edges 57 moved / 1 duplicate dropped, hyper_incidences 28 moved
>   / 3 duplicate memberships dropped, hidden_connections 11,
>   ppr_results 2, analytics cache rows deduped 36+6, ultimate_parent 2
>   self-rows dropped); post-fold integrity: 0 orphaned edges/incidences/
>   metrics. After the fold the SHP symbol ladder resolves BSE 506590
>   through the `PCBL` ticker bridge onto the canonical entity instead of
>   the deleted stub.
> - **P2.2 — still gated, measurement refreshed** (row below): the
>   `graph_rebuild` leg is over the 5.0 s line, but `graph_pending.md:50`
>   retired that line as a reopen criterion (T(R) ≈ 2.28 s + 3.0 µs·R,
>   ~87% fixed statement overhead) — watch item, no reopen.
> - U5 / U6 / HGX core-periphery / Security Phase 4 / Mojo / numba Phase
>   C / LanceDB / duckdb_20 re-entry: triggers still unmet (consumer
>   check re-run via ripwire: `fit_communities` = `_cli` + bench + 3
>   tests, `fit_core_periphery` = `_cli` + 1 test, `check_family` = `_cli`
>   + 3 tests — still consumerless).
>
> 2026-12-02 sweep outcome: no environment or data trigger flipped
> (duckdb 2.0.1, onager 0.5.0 community build, convo index 1.46 GB vs
> the 3 GB retention trigger, 19,390 note vectors vs the 10^5 GEMM
> trigger). Five rows were closed as **superseded by landed work** —
> recorded in the rows below; the pending.md twins carry the same notes:
>
> - **DuckDB `fts` as lexical engine** — CLOSED. Every FTS5 sidecar moved
>   to DuckDB native FTS (completed.md entries 524, 530, 531); the parity
>   verdict inverted (convo port +77% MRR, `duckdb_20_sqlite_reentry.md`
>   §5.2).
> - **vss HNSW index macros** — CLOSED. The cosine WITH form routes
>   nothing on 2.0.1; both live indexes were decorative and removed
>   (completed.md entry 556). Reopen: a bounded top-k vector consumer
>   appears (plain-l2 index + `array_distance`).
> - **Onager personalised-PageRank wrap** — CLOSED as unneeded. PPR is
>   served by the scipy lane (entry 484) and the Rust kernel (entry 523);
>   the Onager bug is live but no longer blocks a capability.
> - **MAX-engine GEMM rung** — CLOSED. `Inner_matmul_default` is absent
>   from the installed build and the Rust fused kernel reached BLAS
>   parity at 250k–1M rows (entry 572).
> - **duckdb_20_sqlite_reentry** — row REWORDED, item stays open: the
>   "note_search FTS5 sidecar split" precondition no longer exists
>   (`memory/research.db` is gone); the surviving block list is §5 of the
>   proposal, not the 2026-10-23 record.
>
> 2026-11-30 sweep outcome: one row MOVED — U5's reopen trigger fired and
> was measured (both the SQL census on 2026-11-20 and the clique-expansion
> half on 2026-11-30), verdict REJECTED, row restated to a consumer trigger.
> Every other row's trigger is still unmet (perf/SQL arc pushes the
> perf-gated rows further away, not closer).

| Item | Reopen trigger | Measured now |
|---|---|---|
| LanceDB ANN-only sidecar (embedded_db_assessment.md) | cosine leg > ~1 s steady p50 (~5× corpus); sub-50 ms interactive consumer; LanceDB 1.0 + lexical parity | 190 ms steady at 179,264 rows (freeze); 2026-11-30 re-measure: `note_search_vec` = 19,390 rows × 512 dims, top-10 = 100 ms cold / 41 ms warm — nowhere near the trigger; audits show engine lexical legs structurally off FTS5 |
| DuckDB `fts` as lexical engine (duckdb_vector_search_assessment) | CLOSED 2026-12-02 — superseded (native FTS is the lexical engine, entries 524/530/531) | 2026-10-30 re-check: booleans silently ignored, no snippet; externals audited worse |
| duckdb_20_sqlite_reentry port | port cost < win (block list = proposal §5) | B2 PASS; ≈17–24 day sizing; FTS5-sidecar precondition dissolved by entry 530 |
| vss HNSW index macros | CLOSED 2026-12-02 — reopen only on a bounded top-k vector consumer | decorative indexes removed (entry 556): `metric='cosine'` WITH form routes nothing on 2.0.1 |
| `onager_ctr_personalized_pagerank` wrap | CLOSED 2026-12-02 as unneeded — PPR served by scipy (entry 484) + Rust kernel (entry 523) | bug live (`onager.py:1099` ignores the personalisation column, restart hardcoded). Degeneracy cell CORRECTED 2026-10-31 (post-archival audit): the 2026-09-24 "PPR ≈ 1-hop ego" verdict was re-anchored by #409 (2026-10-14, ppr_reprobe_economic.md) — PPR is seed-dependent, NOT universally degenerate (Infosys hop≥2 0.038, ego-local; HDFC Bank hop≥2 0.508, propagates; Reliance post-1-hop top-8 all real companies). Do not cite "degenerate anyway" as an independent blocker |
| MAX-engine GEMM rung | CLOSED 2026-12-02 — entry point absent from the installed build; Rust fused kernel at BLAS parity (entry 572) | embed_cache 259,157 rows (2026-11-30 closest-ever; 179k at the freeze) but the consumer is still single-query brute force (no GEMM shape); watch |
| numba Phase C backend | ≥500k-row production matrix | 259k closest-ever (2026-11-30); not there |
| HGX core-periphery / MMSBM disagreement study | a consumer for block-disagreement QA | consumerless, stay-gated (#439 register) |
| T3 `min_weight_full_bipartite_matching` | CLOSED 2026-12-08 — per-sector cut landed 2026-10-16 (#401) and the trigger is met again; reopen only if a consumer needs the raw un-partitioned matching (the 2 Hall exclusions) or per-sector coverage regresses | raw: 1,154 investors × 177 targets, 175 assigned / 2 excluded (Mitsubishi Chemical Group, Sodexo); per-sector: 177/177 assigned, 0 excluded, 32 sectors |
| P2.2 incremental DuckDB materialization | mirror leg busts perf budget or grows >10× | `graph_rebuild` 6.45 s on 2026-12-12 (perf run 5226, CONTENDED-tagged, budget 10.0 s), 5.70 s on 2026-12-08 (5.56 s on 2026-12-06; 4.2–4.5 s earlier) vs the 5.0 s line — but `graph_pending.md:50` retires that line as a reopen criterion (T(R) ≈ 2.28 s + 3.0 µs·R, ~87% fixed overhead): watch, do not reopen on the 5 s line alone |
| Security Phase 4 (deploy-time) | the app deploys | not deployed |
| Mojo disposition | operator ruling on freeze-vs-retire | **FROZEN 2026-12-03 (operator ruling)** — bench-side only, no new ports; reopen only on an explicit operator call |
| U5 SQL-native motif census (S5; row added 2026-10-31 post-archival audit — S5 items had no trigger) | a hypergraph-structure consumer appears (e.g. the MMSBM block-disagreement row above) — run the census first; one GROUP BY over `hyper_incidences`, 100% incidence coverage | **MEASURED + REJECTED 2026-11-20** at 50.2–100% visibility: 1,258,775 distinct 3-node motifs, 17.0% cross-edge multiplicity ≥2; edition's 77.1% is period-panel duplication, partition families (industry/sub_sector/sector) are definitional zeros (`harvest_promotions_and_census_writeup.md` §2.1–2.4). Clique-expansion reopen half FIRED 2026-11-30, also no signal (`hgx_unlock_shelf_probe.md` Lane 1). Remaining trigger = a consumer needing motif/overlap QA on a **deduplicated** panel — not another census |
| U6 `index` community fit (S5; row added 2026-10-31 post-archival audit — S5 items had no trigger) | a consumer asks for index-community QA — protocol pre-designed (hgx_over_dyads §2.3) | EM collapse at k=12/16 already measured (modularity 0.0000, hgx_over_dyads), so a run is confirmatory, not exploratory |

## 6. Non-goals

- No reopening of #456–#459 scope (their non-goals stand, including
  "no changes to `l1_mst.py` algorithm" — S4 adds a report MODE, not
  an algorithm change; the MST itself is untouched).
- No motif lane, no `hyper_motifs.py` (S5 is a census measurement, and
  only if a consumer appears).
- No default-scope changes to `hyper_communities` (index joins nothing
  without the S3 decision).
- No role-vocabulary canonicalisation beyond #457's case-fold
  (free-text one-offs stay folded-not-canonicalised).
