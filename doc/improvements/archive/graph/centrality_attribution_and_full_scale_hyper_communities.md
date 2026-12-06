---
title: "Exclude attribution families from the centrality projections; run hyper communities at full-universe scale past the dense-eig crash"
status: executed
filed: "2026-12-06"
executed: "2026-12-06"
completed_md: "612"
area: "helpers/graph (algorithms.py, scipy_bridge.py, l1_betweenness.py, l1_mst.py, hyper_communities.py, hyper_hysc.py), helpers/maintenance/seed_analytics_contract.py"
slices:
  - id: "S1"
    title: "listed_in + home_country exclusion, contract prune path"
    status: "executed"
    executed: "2026-12-06"
  - id: "S2"
    title: "cited_in exclusion (note hubs out of dyadic centrality)"
    status: "executed"
    executed: "2026-12-06"
  - id: "S3"
    title: "drop listed_on_index from the served closeness/harmonic lane"
    status: "executed"
    executed: "2026-12-06"
  - id: "S4"
    title: "widen the three contract metrics to all nodes (--grow, WF rescale, budget)"
    status: "executed"
    executed: "2026-12-06"
  - id: "S5"
    title: "stale graph_analytics row cleanup + contract re-stamp"
    status: "executed"
    executed: "2026-12-06"
  - id: "S6"
    title: "sparse HySC replacement + EM tolerance stop"
    status: "deferred"
  - id: "S7"
    title: "full-scale communities ruling: scope families + partition lane"
    status: "deferred"
---

# Exclude attribution families from the centrality projections; run hyper communities at full-universe scale past the dense-eig crash

**Date:** 2026-12-06 · **Status:** EXECUTED (S1-S5; S6/S7 deferred) ·
**Area:** `helpers/graph` centrality projections (algorithms, scipy_bridge, l1_betweenness, l1_mst) and the hyper-communities lanes (hyper_communities, hyper_hysc); `helpers/maintenance/seed_analytics_contract.py`.

## 1. Motivation

Trigger 1 — the 2026-12-06 qa run: perf leg `graph_l1_betweenness` at **19.69 s against an 8.0 s budget**. Mechanism: every dyadic centrality projection is a deny-list ("SELECT DISTINCT edge_type minus the exclusion"), so the 2026-12-04 ticker/exchange layer (`listed_in` 10,477 edges, `home_country` 10,562) auto-joined betweenness, eigenvector, closeness, harmonic, MST and louvain with no code change. Place hubs took ranks 1–4 of every metric (`india` 6,081 edges, `japan` 3,885, Tokyo SE 3,882, BSE 3,087, NSE 2,995).

Trigger 2 — the operator's 2026-12-06 instruction, four asks: add the two place types to the exclusion; look at the `cited_in` note hubs; consider contract centralities beyond the frozen contract; consider algo+memory work for full-universe hyper communities. (Vulkan GPU offload was parked by the operator earlier the same day; the Rust betweenness kernel was ruled out — it is already 3.3× numpy and `--jobs` is a no-op on that lane.)

This proposal records the four investigations as slices with their measured numbers; S1 is landed, S2–S7 await an operator go each.

## 2. Evidence (measured 2026-12-06, this box; read-only except the S1 contract prune)

### 2.1 S1 — place-layer exclusion (executed)

| Configuration | L1b fold kernel | Core nodes / edges | Endpoints |
|---|---|---|---|
| with the 2026-12-04 layer (gate-failing) | 16.61 s (gate leg 19.69 s) | 21,354 / 77,064 | 33,535 |
| minus `listed_in` only | 6.56 s | 12,378 / — | — |
| minus `home_country` only | 7.16 s | 12,377 / — | — |
| **minus both (S1)** | **6.63-6.93 s in-process (three runs)** | **12,209 / 55,966** | **24,511** |

Either type alone restores the budget; both are excluded because the mechanism is one family (attribution). The gate leg itself (`helpers/graph/l1_betweenness.py betweenness-fold --jobs 4`, the leg's own command, run by hand on a box at load average 2.1-2.4) measures 7.15 / 7.33 / 7.64 s wall over three runs, and one earlier run 8.46 s — against an 8.0 s budget it passes with thin headroom, which is why the operator raised the budget to 12.0 s (below). `graph_l1_centrality` (the leg's own command): 1.70 s wall. Betweenness top: `A_Quarter_That_Refuses_To_Behave` 0.323752, Reliance Industries 0.034989, CRISIL 0.023842.

Hub distortion that motivated the exclusion (dry runs, 2026-12-06): with the layer, `india` held betweenness 0.455 / NSE 0.272 / `japan` 0.125 / Tokyo SE 0.090 = ranks 1–4; eigenvector top-3 = `india` 0.567 / NSE 0.296 / BSE 0.271 vs best company 0.0175; louvain collapsed to 195 communities (modularity 0.4185) whose two largest (4,998 and 3,872 nodes) were listing/country blobs holding 20% and 0% relation-bearing members. Without the layer: 245 communities, modularity 0.4410, largest 1,879.

S1 also shipped: the four exclusion sites kept in step (`EDGE_TYPES_EXCLUDED_FROM_CENTRALITY` in helpers/graph/algorithms.py; `PLACE_HUB_EDGE_TYPES` + the `load_centrality_projection` default in helpers/graph/scipy_bridge.py; `INDEX_NOISE` in helpers/graph/l1_betweenness.py and helpers/graph/l1_mst.py), a prune path in `seed_analytics_contract.py` (`lane_projection_names`, `prune(db_path, apply=False)`, `--prune-stranded`), and the live prune: 63 contract rows + 63 `graph_analytics` cache rows deleted (21 country names × 3 metrics; contract now 1,709 rows per metric, was 1,730). Without the prune the served lanes raise `KeyError: "contract names missing from the projection: ['austria', 'canada', 'china', ...]"`. Backup: `/mnt/data/tmp/contract_prune_backup_20261206.json` (restore script beside it).

Decision taken inside S1: the served closeness/harmonic lane keeps `listed_on_index` (2026-10-02 all-edges ruling, doc/improvements/archive/graph/scipy_routing_dispatch.md:22-121). Promoting the index drop is S3 below.

Validation: 19 targeted test files → 528 passed; ruff clean; `ty` 4 pre-existing diagnostics; md-lint clean.

### 2.2 S2 — cited_in note hubs (measured, not applied)

`cited_in` (2,066 edges to 135 editions) still sits in the dyadic projections.

| Fact | Number |
|---|---|
| Hub note `A_Quarter_That_Refuses_To_Behave` | 401 `cited_in` edges, only 12 with n_quotes > 0 |
| Share of raw betweenness mass | 10.5% (#1, at 9× the top company) |
| Company betweenness Spearman, with vs without | 0.9955 (ranks broadly stable) |
| Largest individual rank moves | Bharti Hexacom ×1.76, Adani Enterprises ×1.37, Adani Power ×1.35 |
| Closeness / harmonic Spearman | 0.9826 / 0.9839 |
| Eigenvector: mass held by editions | 35.8% |

D21 (full-universe ruling, 2026-12-05) says notes are attributes — co-citation hubs are note structure, not company relations. Excluding would strand 117 names × 3 metrics for the prune path.

### 2.3 S3+S4 — index stars and contract widening (measured, not applied)

At full universe in today's served closeness/harmonic lane:

| Fact | Number |
|---|---|
| Indices in the top-10 closeness/harmonic | 9 of 10 (`Nifty 1000` #1 at 0.429; `NIFTY TOTAL MARKET`, `NIFTY 500`, …) |
| Indices in the top-50 | 12; after an index drop: **zero in the top-500** (top names become CRISIL, Tata Power, ICRA, JSW Energy, Torrent Power) |
| Companies with no closeness/harmonic/betweenness row today | ≈21.9k (13 of the top-100 betweenness brokers unserved: Embassy Developments, Adani Ports & SEZ, GE Vernova T&D India, Adani Green Energy, L&T, Patel Engineering, Apollo Hospitals; 117 of the top-500) |
| Frozen-contract coverage vs universe | the contract's 90th percentile sits at the universe's 52nd percentile (betweenness) |
| Cost of widening closeness+harmonic to all nodes | 0.30 s → 3.0–3.8 s per maint run (`jobs` inert on the kernel lane: 3.75 s at jobs=1, 3.78 s at jobs=4); fold +0 s; writes 0.21 s for ~70k rows; UI reads stay 1–8 ms |
| Routed closeness formula | (N−1)/Σd, no reach scaling: 589 nodes score above 1 (max 25,224); the CLI's `--universe all` branch has the Wasserman–Faust rescale but refuses `--apply` |
| Missing machinery | no `--grow` in seed_analytics_contract.py; perf leg `graph_l1_centrality` budget 5.0 s vs ≈5 s post-widening (needs ~8 s) |
| Zeros | 65% of companies have betweenness exactly 0 |

Ordering: S3 before S4 — widening with the index star in place serves index-dominated leaderboards.

### 2.4 S5 — stale graph_analytics rows (found 2026-12-06)

The `--all --apply` loop (helpers/graph/algorithms.py:2170) writes without `replace_population`, so rows of nodes that left the universe linger:

| Metric | Rows in store | Universe | Stale |
|---|---|---|---|
| degree_centrality | 31,227 | 24,511 | 9,095 (9,007 of them only-excluded-type nodes, e.g. `india`) |
| eigenvector | — | 24,511 | 109 |
| pagerank | — | 24,511 | 88 |

The three contract metrics were last stamped 2026-12-05 05:43 under the OLD rule, so the UI serves hub-inflated values until a re-stamp. A plain re-stamp does not remove the stale rows. (Context: 548 non-company contract rows per metric.)

### 2.5 S6+S7 — hyper communities at full scale (measured, not applied)

Root cause of the 2026-12-05 crash (`L1_communities` rc=124 at 601 s, then attributed to "pairwise setup"; already named as the HySC fold in the tree comment at helpers/graph/hyper_communities.py:74-81, which supersedes the EM-only T5 probe of `expanded_edge_followon`): HGX 1.8's `HySC` (hypergraphx/communities/hy_sc/model.py) builds the Laplacian as dense N×N float64 matrices and calls the general `np.linalg.eig`:

| N | Dense HySC | Sparse operator (same spectrum) |
|---|---|---|
| 1,234 (default scope) | 0.68 s / 0.31 GB | 0.02 s / — |
| 4,034 | 23.24 s / 1.19 GB (cubic) | — |
| 19,289 (L1) | ≈50 min / ≈30 GB (extrapolated; 14 GB box) | 2.04 s / 0.23 GB |
| 20,301 (L3) | — | 2.02 s / 0.23 GB |
| 31,434 (whole store) | — | 4.00–4.60 s / 0.25 GB |

Scope census (pickled scopes, duplicate member sets merged as HGX does — 47 default / 190 L1 / 231 L3 / 251 ALL): L1 19,289 nodes / 2,878 hyperedges / nnz 42,244 / 260 components (largest 15,326); L3 20,301 / 3,256 / 50,962 / 202 (largest 17,966); ALL 31,434 / 9,288 / 110,753 / 208 (largest 29,695). `FULL_SOURCES` predates two families: `promoter_coalition` (5,892 kept hyperedges / 15,161 nodes) and `event_deal` (144 / 1,291).

HyMMSBM EM (K=8, the repo's config) is linear and never was the problem:

| Scope | 500 iterations | tolerance=1e-4 stop | Zero-row nodes @stop / @500 | ARI stop vs 500 |
|---|---|---|---|---|
| default | 0.53 s | iter 80 (0.08 s) | 0 / 99 (8.0%) | 0.9979 |
| L1 | 4.04 s (7.9 ms/iter) | iter 80 (0.65 s) | 0 / 3,231 (16.8%) | 0.9917 |
| L3 | 4.71 s (9.0 ms/iter) | iter 120 (1.10 s) | 120 / 3,559 (17.5%) | 0.9928 |
| ALL | 8.28 s (15.9 ms/iter) | iter 80 (1.30 s) | 0 / 9,595 (30.5%) | 0.9908 |

The EM's "no community" rows are a late-iteration u-underflow artifact; the fit's own criterion removes them (blocks stay balanced: ≈0.9k–2.9k at L1/L3, 1.4k–6.1k at ALL) — but it changes the served population, so it needs the go.

Quality at scale is the real blocker, crash fix notwithstanding:

| Partition (K=24 unless noted) | Largest block | Sector-label NMI | Seed stability (ARI) |
|---|---|---|---|
| default spectral (raw) | 288 | 0.79 | 1.00 |
| L1 spectral, raw | 12,838 | 0.18 | 0.99 |
| L1 spectral, giant-only row-normalised | 3,991 (K=48: 1,242) | 0.42 (K=48: 0.54) | 0.60 |
| L3 spectral, giant-only row-normalised | 11,917 (K=48: 6,648) | 0.26 (K=48: 0.40) | 0.97 |
| L1 Leiden on the 2-section | 1,793 (364 communities, modularity 0.9354) | 0.59 | n/a |
| L3 Leiden on the 2-section | 1,426 (504 communities, modularity 0.6598) | 0.65 | n/a |
| L1/L3 HyMMSBM K=8 | ≈0.9k–3.4k blocks | 0.18–0.34 | deterministic (seed) |

Cross-algorithm agreement collapses at scale: default HySC-vs-Leiden ARI 0.5661, but ≤0.05 for every pair at L1/L3/ALL — second-opinion validation does not carry past the taxonomy scope. Leiden on the weighted 2-section is the balanced partition there (0.26–0.65 s), but igraph 1.0.0's `community_leiden` takes no seed (364 vs 354 communities on identical input) and its Python-list graph construction MemoryErrors at ALL's 26.9M pairs under a 5 GB cap — array-based construction required.

Parity of the sparse replacement at default scope: spectrum identical to HGX; partition ARI 0.9638, above HGX's own seed-to-seed noise (0.958–0.968). Dropping ALL trivial (per-component) modes — deflated exactly, `Dv^1/2·1_c` normalised by component volume, applied inside the operator — makes the partition K-means-seed-stable (ARIs 0.995–1.0). HGX keeps one arbitrary trivial basis vector, which is why its G3 record drifted: the repo's own `fit_hysc` re-check gives seed 42 vs 43 ARI 0.9583 (banked 0.994; gate ≥0.80 still passes). HySC also truncates `.real` on complex eigenvector pairs (54 of 1,234 columns complex at default; 300 of 4,034; 22 distinct of 23 embedding columns at N≥3,101).

Eigensolver: plain Lanczos on the deflated operator wins — `which="LA"` tol=0 2.11 s (1,201 matvecs at 0.59 ms), tol=1e-6 1.42 s (898), ncv=4k 3.01 s; `which="BE"` 13.43 s and wrong (returns deflated modes); shift-invert with CG inner solves 16.35–28.79 s. L eigenvalues at L1 start at 0.00122; reading of the block sizes: the slow modes localise on appendages (one giant block + pockets), which is the degeneration above.

## 3. Design

Slices, each independently landable; earlier numbers re-verified live before each landing.

- **S1 (executed 2026-12-06):** place-layer exclusion + contract prune, as evidenced above. Working tree holds the code (11 files); the operator stages and commits.
- **S2 (go-request 1):** add `cited_in` to the same four exclusion sites; run `seed_analytics_contract.py --prune-stranded --apply` (117 names × 3 metrics); re-stamp. Rationale: D21 notes-are-attributes; 10.5% of betweenness mass is one note hub.
- **S3 (go-request 2; precedes S4):** drop `listed_on_index` from the served closeness/harmonic lane only (the `PLACE_HUB_EDGE_TYPES` default in scipy_bridge). Supersedes the 2026-10-02 all-edges ruling for this lane with the measured star numbers above; betweenness is unaffected (its lane already excludes index edges). Prune + re-stamp follow.
- **S4 (go-request 3; needs S3):** widen the three contract metrics to every node: add `--grow` to seed_analytics_contract.py; port the Wasserman–Faust rescale into the routed closeness/harmonic lane (the CLI `--universe all` branch already has it); bump the `graph_l1_centrality` perf budget 5.0 → 8.0 s. Cost ≈3–4 s per maint run.
- **S5 (go-requests 4+5):** make the `--all --apply` loop write with `replace_population=True` (population = universe), delete the stale rows on the next re-stamp, and re-stamp the three contract metrics so the UI reflects S1.
- **S6 (go-request 6; lands with S7):** replace the dense HySC call in the fold with the sparse deflated operator (banked builder `hyper_hysc_sparse_20261206.py`, parity-tested), and fit the EM with its own `tolerance=1e-4` so the served population stops losing 8–30% of nodes to u-underflow. Both change served populations (documented above); G3 re-checks before and after.
- **S7 (go-request 7):** ruling, then wiring: are `promoter_coalition` and `event_deal` in "full universe" for communities? Is the full-scale partition lane Leiden-on-2-section (balanced, non-deterministic, needs array-based graph construction) or HyMMSBM (deterministic, balanced, ~1–8 s)? The taxonomy-only scope keeps all three algorithms usable and mutually validating; beyond it, spectral clustering degenerates and the lanes disagree.

Alternatives that lost: Rust/Mojo ports of the kernels (ladder law — no measured wall; the EM is 15.9 ms/iter at whole-store scale); dense `np.linalg.eigh` on a banded Laplacian (still N² memory); restricting to the giant component and row-normalising the embedding (measured: largest block 12,838 raw / 3,991 row-normalised of 15,326 at L1); keeping HGX's embedding and raising K (K=48: largest 1,242 at L1 but 6,648 at L3, NMI ≤0.54, seed stability 0.60 at L1/K=24).

## 4. Acceptance criteria & shakedown

1. **S1:** `make perf` leg `graph_l1_betweenness` under its 8.0 s budget; targeted pytest for the five touched test files passes; `seed_analytics_contract.py --prune-stranded` (no `--apply`) reports zero further strands; contract rowcount 1,709 per served metric.
2. **S2:** company betweenness Spearman vs the S1 store ≥ 0.99; no note names in the served top-100 betweenness; prune report matches the measured 117 × 3.
3. **S3:** no index entity in the served top-500 closeness or harmonic; served lane's projection edge count drops by the index-layer count; closeness/harmonic still read ≤ 8 ms from the UI store.
4. **S4:** routed closeness values ≤ 1 outside the giant component (WF rescale in place); every universe node has a contract row; `graph_l1_centrality` under its (bumped) budget; three consecutive maint runs within ±10% of the 3–4 s measurement.
5. **S5:** `graph_analytics` wide-metric row counts equal the universe population after a re-stamp; zero rows for nodes outside it.
6. **S6:** sparse-vs-dense partition ARI at default scope ≥ HGX's own seed-noise level (0.96 measured); served `hysc_community`/`hypermmsbm_community` populations equal each fit's assigned population; G3 (seed 42 vs 43) ≥ 0.80 through the change.
7. **S7:** the ruling is recorded in this file and `hyper_communities` module docstring; the chosen lane's community count and NMI table re-measured on the landing day.

| Projected outcome | Today | After S1–S7 |
|---|---|---|
| `graph_l1_betweenness` gate leg | 19.69 s (budget 8.0) | ≈6.7 s |
| Contract rows per served metric | 1,709 | ≈24.4k (every lane node) |
| Hyper communities at full scope | crash (601 s timeout) | spectral ≈2 s, EM ≈1–5 s, Leiden ≈0.3–0.7 s |
| Peak RSS of the communities lane | ≈30 GB (extrapolated) | 0.25-0.69 GB measured (2.1 GB at the whole store, 2-section pair table) |
| EM "no community" nodes | 8–30% | ≈0 (tolerance stop) |

## 5. Risks

- **Spectral degeneration at scale** — the sparse fix removes the crash but not the one-block-plus-pockets partition; until S7 rules on the lane, do not serve full-scale spectral communities. Mitigation: S6 lands only with S7's ruling.
- **Served-population changes** (S2 prune, S4 widening, S6 EM tolerance) change rank tints and "no community" badges in the UI. Mitigation: each lands with its own re-stamp; the prune reports names before `--apply`.
- **Budget bumps are gate-visible** (S4: `graph_l1_centrality` 5.0 → 8.0 s; operator: `graph_l1_betweenness` 8.0 → 12.0 s). Mitigation: both carry measured headroom (≈4.5 s and ≈7.2 s against 8.0 s and 12.0 s).
- **Leiden non-determinism** if chosen in S7 — two runs differ (364 vs 354). Mitigation: fix `initial_membership` from the previous stamp, or pick HyMMSBM.
- **igraph list-based MemoryError at ALL** — array-based construction is mandatory above ~1M pairs (measured failure at 26.9M).

## 6. Non-goals

No Rust or Mojo port of any kernel (no measured wall; scale-ladder law). No change to the taxonomy-only default scope of the communities lanes before the S7 ruling. No change to the `index` family's role in the s-walk lanes (S3 is closeness/harmonic-only). No rosters, crosswalks or extractor changes (no ontology eval gate required). No work in `findata/**`. Vulkan GPU offload stays parked (operator ruling 2026-12-06).

## 7. Side findings from the same hunt (recorded, no slice)

- completed.md #610 claims S4 widened `hyper_communities.DEFAULT_SOURCES` to `FULL_SOURCES`; helpers/graph/hyper_communities.py:73 still holds the four-family default, and #611 records S4 as rejected — the #610 wording overstates.
- The pagerank economic allow-list (helpers/graph/onager.py:1003) lacks the 2026-12-05 typed-role edge types `associate_of`, `promoted_by`, `controlled_by_kmp`.
- Vestigial `INDEX_NOISE` copies at helpers/graph/a2_candidates.py:31 and helpers/graph/scipy_matching.py:37 (the exclusion now lives in the four S1 sites; these two are dead weight or drift risks).
- The structure lane `v_graph_structure` still reads all edges: diameter 11 / radius 6 / APL 4.135 (hub-inflated; same family as S1/S3).

## 8. Operator ruling (2026-12-06, after the recommendation table)

Accepted in full as recommended, in this order: **S2 → S3 → S4 → S5 → the re-stamp of slice 4**; **S6 and S7 deferred**; `graph_l1_betweenness` budget raised to **12.0 s** (the recommendation had offered 10.0 s).

Measurements taken for the recommendation (read-only, this box):

| Question | Result |
|---|---|
| What does the index drop (S3) strand in the contract? | **0** of 1,709 names (projection 25,225 → 24,511 nodes, nnz 149,650 → 136,328) — no prune needed |
| What does `cited_in` (S2) strand? | 117 names × 3 metrics (all note names); with S2+S3 the projection is 24,375 nodes / 132,196 nnz |
| Candidate full-scale scope without country (L4 = `FULL_SOURCES` + `promoter_coalition` + `event_deal`) | 23,065 nodes / 9,272 hyperedges / nnz 100,214 / 220 components (largest 21,102); sparse spectral 18.20 s, largest block 20,527 (degenerate); Leiden 1,558,324 pairs, 0.99 s, 549 communities, modularity 0.7555; EM 500 iterations 13.88 s (24.7 ms/iter), tolerance stop at iteration 90 (2.42 s), zero rows 0 at stop / 5,291 (22.9%) at 500; pairwise ARI ≤ 0.042; sector NMI 0.0092 / 0.1623 / 0.1244 |
| Are the two post-D21 families clean enough for a scope ruling? | Not yet: `event_deal` groups `jv_with`/`acquired` dyads by `(edge_type, source_ref)` (its design, `expanded_edge_followon` S2), so one source document yields one cross-deal set — sampled 14 of 144: an `acquired` set holds Adani Power, Adobe, Figma and Imperial Blue; a 36-member `jv_with` set spans unrelated real-estate and hospitality groups. `promoter_coalition` (5,892 kept, sizes 2–229, median 5) reads as shared-promoter sets (JSW, BAT, Wilmar) but reaches 2,313 nodes no other family touches |

Caveat on the L4 / ALL sparse-path numbers: the incidence store carries repeated members inside 351 hyperedges (2,312 extra rows, `promoter_coalition` + `subsidiary`); the banked builder sums them into the CSR weights. L1/L3 carry 5 such hyperedges (127 rows); the EM path uses HGX's own objects throughout.

## 9. Execution record (2026-12-06, S2-S5 + the slice-4 re-stamp)

All five slices landed in one working-tree pass (uncommitted; the
operator stages and commits). Code: `scipy_bridge.py` gained
`NOTE_HUB_EDGE_TYPES = ("cited_in",)` and
`LANE_EXCLUDED_EDGE_TYPES = ("listed_on_index",) + PLACE_HUB_EDGE_TYPES + NOTE_HUB_EDGE_TYPES`
(loader default, lane pair, CLI, contract seeder all follow it) and
`compute(..., reach_scaled=True)` applies the Wasserman-Faust rescale in
the served lane only (`--universe all` and the raw path stay unscaled);
`algorithms.py` `EDGE_TYPES_EXCLUDED_FROM_CENTRALITY` is the same 4-type
set and the `--all --apply` loop writes with `replace_population=True`
(S5); `l1_betweenness.py` / `l1_mst.py` `INDEX_NOISE` = the 4-type set;
`seed_analytics_contract.py` gained `--grow` (adds every projection node
missing from the contract, origin `grow`, refuses while names are
stranded). Tests: 123 targeted (scipy_bridge, centrality projection,
analytics contract, l1_betweenness, l1_mst) green including the two
live serving-stack tests after the store apply; ruff clean.

Live store apply (backups first: `graph_analytics` 311,422 rows,
`graph_analytics_contract` 5,127 rows -> `/mnt/data/tmp/s234_backup_20261206/*.parquet`):
`--prune-stranded --apply` removed 117 names x 3 metrics (351 rows);
`--grow --apply` added 22,783 x 3 (contract now **24,375 rows per served
metric**, seq 1718..24500, origin `grow`); `make stamp-centrality`
rebuilt the Onager `v_centrality_*` cache under the new exclusion
(29.6 s; needed `make quack-stop` / `quack-start` around it - the swap
rebuild refuses file-mode writes under a live quack server); then
`algorithms.py --all --jobs 4 --apply` twice (first run still served the
stale cache; second run after the rebuild reaped every wide metric to
**24,375 rows**, zero hub rows: `india`, `japan`, `NIFTY 50` and the
roundup-note hub are gone; `NSE` the exchange entity remains via genuine
non-listing edges). Contract re-stamp walls: closeness 11.1 s, harmonic
8.5 s, betweenness 13.7 s full-population.

Rank impact, measured on the 1,592 comparable contract names
(read-only, before the apply): closeness Spearman old-vs-new 0.8159 /
top-100 overlap 54 / median value ratio 0.97; harmonic 0.8379 / 58 /
0.78 - the same size as the 2026-10-02 record (0.87 / 56) the S3 flip
supersedes. Served tops after the re-stamp: betweenness Reliance 0.0337
(note hub gone), closeness Renewable_Energy 0.2556 (WF), harmonic
Renewable_Energy 6,673, degree Reliance 0.0174.

Budgets: `graph_l1_centrality` 5.0 -> **8.0** (measured 4.5-4.6 s at the
widened universe), `graph_l1_betweenness` 8.0 -> **12.0** (measured
6.6-6.9 s wall, one 8.46 s under load; internal fold 6.07/6.33 s) -
`tests/run_perf_benchmarks.py` comment table updated with the 2026-12-06
numbers.

Doc drift fixed in the same pass: the S2/S3 design passages
(`graph_design.md` cited_in + exclusion + universes), the glossary's
`listed_on_index` entry, and this proposal's slice statuses.

## Appendix — raw measurement log

All runs on this box, 2026-12-06, under `ulimit -v` caps + `timeout` where noted; builders, logs and scope pickles banked in `bench_data/hyper_communities_full_scale/` (see its README; scratch originals under /mnt/data/tmp). Place-layer dry runs: scripts `l1b_diag_20261206.py` / `louvain_layer_check.py` (scratch). Contract prune: `seed_analytics_contract.py --prune-stranded --apply` → 63+63 rows; backup `/mnt/data/tmp/contract_prune_backup_20261206.json`.

| Run | Command shape | Result | Notes |
|---|---|---|---|
| 2026-12-05 | hyper ladder L1 communities (then-unknown cause) | rc=124 @601 s | root cause priced 2026-12-06 (dense HySC) |
| 2026-12-06 | dense HySC pricing N=1,234 / 4,034 | 0.68 s/0.31 GB; 23.24 s/1.19 GB | cubic; → ~50 min/~30 GB at 20k |
| 2026-12-06 | sparse deflated eigsh, L1/L3/ALL | 2.04 / 2.02 / 4.0–4.6 s; ≤0.25 GB | parity at default: ARI 0.9638 |
| 2026-12-06 | HyMMSBM K=8 500 iters, default→ALL | 0.53 → 8.28 s | tol=1e-4 stops iter 80–120 |
| 2026-12-06 | Leiden 2-section, default/L1/L3 | 0.01 / 0.26 / 0.65 s | 16 / 364 / 504 communities |
| 2026-12-06 | spectral-quality variants (giant, row-norm, K sweep) | logs `spectral_quality_*.log` | NMI 0.79 default → 0.15–0.26 at scale |
| 2026-12-06 | `fit_hysc` G3 re-check | 0.75 s/seed; ARI(42,43)=0.9583 | banked 0.994; gate ≥0.80 |
| 2026-12-06 | full-universe closeness/harmonic widening | 3.0–3.8 s; 589 nodes > 1 | WF rescale exists only in CLI --universe all |
| 2026-12-06 | contract prune | 63 contract + 63 cache rows | 1,730 → 1,709 rows/metric |
| 2026-12-06 | targeted pytest (19 files) | 528 passed | S1 validation |
| 2026-12-06 | S3 rank impact over 1,592 comparable names | clo 0.8159/54, harm 0.8379/58 | index drop; 2026-10-02 record was 0.87/56 |
| 2026-12-06 | prune + grow + re-stamp (live) | contract 1,592 -> 24,375/metric; wide metrics 24,375 rows | backups `s234_backup_20261206/` |
| 2026-12-06 | targeted pytest after S2-S5 | 123 passed | incl. the 2 live serving-stack tests |
