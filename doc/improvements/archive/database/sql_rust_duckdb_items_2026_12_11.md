---
title: "SQL / DuckDB read-path items — measured hunt, 2026-12-11"
status: executed
filed: "2026-12-12"
executed: "2026-12-12"
completed_md: "618"
area: "database read paths (helpers/validators, helpers/maintenance, helpers/graph, app.py, helpers/core)"
---

# SQL / DuckDB read-path items — measured hunt, 2026-12-11

**Date:** hunted 2026-12-11, filed 2026-12-12, executed 2026-12-12 · **Status:** EXECUTED (all ten items; I4 remainder closed same day; completed.md #618) ·
**Area:** database read paths — scale watcher, integrity/snapshot maintenance,
graph query lanes, app.py routes, core engine and wire layers.

## 1. Motivation

Operator ask (2026-12-11): look for sql/rust/duckdb items we can improve on.
Method: a static census of IN-list and per-row-query sites, a route wall over
the live app server, a per-statement SQL funnel ledger over 15 read-only perf
legs, targeted microbenches and A/B rewrites on scratch copies, and
EXPLAIN ANALYZE probes against the live research store. Every number below is
logged under `/mnt/data/tmp/findata_sql_hunt/logs/` (loaded-box i5-6500 4C/4T,
medians over interleaved repeats; wire numbers against the live served graph
store; scratch-copy numbers on a byte-copy of memory/research.duckdb).

Ten items, each with a measured now → after and a recommendation. Three
durable law-classes fall out of the same measurements (§2.1) and two parked
lenses are recorded but not proposed (§6).

| # | Item | Where | Now | After | Gain | Rec |
|---|------|-------|-----|-------|------|-----|
| I1 | watcher touched-names IN-list | graph_scale_watch.py | 1,071 ms | 16 ms | 67× | DONE: relation subquery |
| I2 | integrity prune-audit N+1 | derive_indices.py | 979 ms/run | 8.8–15 ms | 63–112× | DONE: one CTE-VALUES join |
| I3 | snapshot table counts | snapshot_db.py | 1,026 ms (wire) | 35 ms | 29.6× | DONE: one UNION ALL |
| I4 | stats cold = onager metrics | onager.py + app.py | 6.2–6.7 s/process | ~1.0 s or stamped | 6×+ | DONE: scipy kernel + stamp |
| I5 | positions cache key | layout.py | 671 ms | 168 ms | 4× drop-in | DONE: SQL digest |
| I6 | row-shim bulk routes | app.py ×3 routes | 624/435/548 ms | 346/208/193 ms | 1.8–2.8× | DONE: raw-tuple fetch + ORDER BY |
| I7 | per-request connection churn | app.py + query.py | 174–186 ms/request | 46 ms kept | 4.9× (56× pin) | DONE: Tier 1 kept C-series handle |
| I8 | big IN-list sites | repo-wide | 20 µs/element | 6–20× array form | targeted | DONE: law recorded; I1 only |
| I9 | static_checks double scan | static_checks.py | 2 × 6 s passes | one pass | ~40 % of leg | DONE: single walk |
| I10 | graph_edges source index | research store | 4.14 ms by-source | 0.88 ms | 4.7× | DONE: index re-added |

## 2. Evidence

### 2.1 Measured laws (durable, logged)

- **L1 — wire floor.** Every statement touching the served catalog pays
  ≥ ~16 ms on the quack wire regardless of result size: remote
  `SELECT COUNT(*) FROM v_node` 18.3 ms vs 0.72 ms embedded; bare
  `SELECT 1` is free (0.30 vs 0.28 ms); fetching 256k rows costs 226 vs
  121 ms (×1.9). Statement COUNT is the only wire lever: 100 remote counts
  took 1,909.6 ms vs one UNION ALL of 100 at 43.0 ms (44.4×; k=30 → 32.5×,
  k=10 → 6.6×). logs/wire_floor.txt, wire_batch.txt.
- **L2 — IN-list cost.** Cost is linear, ≈20 µs per element, weakly
  dependent on scan size: 1k → 30 ms, 10k → 211 ms, 33.5k → 768 ms for
  placeholder IN-lists. The array form `IN (SELECT unnest(?::VARCHAR[]))`
  gives 4.8 / 14 / 38 ms at the same sizes → 6× / 15× / 20×. logs/inlist_law.txt.
- **L3 — ART index eligibility.** EXPLAIN prints Seq Scan on graph_edges for
  every predicate shape no matter which indexes exist; EXPLAIN ANALYZE shows
  the truth: single-column equality executes as an index scan (row groups
  scanned 0/3), multi-column AND executes as a sequential scan with row-group
  pruning (2/3). At live scale the deltas are 2.3–3.9 ms per lookup — the
  win is killing the N+1 (I2), not adding composite indexes.
  logs/index_probe.txt, index_probe2.txt.
- **L4 — ledger blind spots.** The statement ledger hooks see only the
  funnel's `_DuckDBConn.execute`; legs on raw duckdb or connect_shared
  (company, context_pack, gate_query, ppr, l1_*, snapshot_check) report zero
  statements, and `WireConnection` is not hooked. Ledger rows are a floor,
  not a census. logs/cli/_index.log.
- **L5 — row-wrap tax.** The DuckDBRow proxy costs 1.63 µs per row to wrap
  and 0.31 µs per positional access vs 0.03 µs raw; in the integrity leg
  fetchone ran 445 times ≈ 1 ms each and `DuckDBRow.__new__` ×206,373 cost
  0.23 s profiled. Immaterial per row, visible on 100k+ row legs.
- **L6 — connection instance reuse.** DuckDB reuses an in-process instance
  only while another connection with the same (path, config, read_only) is
  alive; a config-mismatched second open raises ConnectionException
  ("Can't open a connection to same database file with a different
  configuration"). Each open+close of the research store costs 31 ms vs
  0.55 ms with a pinned handle (56×). logs/conn_cost.txt.
- **L7 — parity is content, not order.** The edge-union row order changes
  call-to-call (the same query twice: only 112,130 of 116,308 edges in the
  same position); sorted and multiset comparisons match exactly. HTTP
  payloads are byte-unstable today — the 13.9 MB cloud body differs across
  two identical calls. logs/cloud_parity.txt.

### 2.2 Route wall (live server, warm medians)

stats 8,323 ms cold / 119 warm · search 1,632 (embedder inference, not SQL) ·
cloud 935 · positions 747 · suggestions 737 · edges-by-year 356 · bridges 322 ·
co-mentions 321 · neighbors 214 · analytics-coverage 203 · hyper-neighbors
105 · rest < 140 (logs/routes_wall.log). The three series routes
(co-mentions/bridges/edges-by-year) spend ~85 % of their warm wall in
connection setup (I7). Param-needing routes (shortest_path, edition_companies,
metrics/<m>, personalized-pagerank, resolve) return 400 without args and were
not probed further.

### 2.3 Leg statement ledger (15 read-only perf legs, pass 1)

wall s | funnel stmts | sql+fetch s | rows — integrity 6.14 | 532 | 2.71 |
206,661 · static_checks 7.42 | 1 | 0.06 | 34,618 · snapshot_check 5.81 | 0
(7 opens) | — | — · derive_insights 10.64 | 8–11 | 0.46 | 134,662 ·
l1_betweenness 8.30 | 0 | — | — · db_engine_10k 7.33 | 6 | 6.78 | 10k ·
watcher 2.06 | 4 | 1.25 | 116,323 · near_dups 3.49 | 1 | — | — ·
l1_centrality 5.36 | 0 | — | — · ppr 3.24 | 0 | — | — (logs/cli/_index.log;
L4 explains the zero-statement rows).

### 2.4 Items

**I1 — watcher touched-names IN-list (67×).**
`_edge_touched_count` helpers/validators/graph_scale_watch.py:354 builds a
33,533-name list and counts entities with a placeholder IN-list — 1,071 ms,
the biggest single statement in the watcher leg. The same names exist as a
SQL relation (edge endpoints + sector pairs); feeding that relation as a
subquery measures 16 ms with identical parity 33,533. Bundle: watcher tests
that call main() without --research-db read the LIVE research store
(~1.3 s/test floor, non-hermetic) — same file, same slice.

**I2 — integrity prune-audit N+1 (63–112×).**
`audit_prune_plan` helpers/graph/derive_indices.py:395 runs one
`SELECT valid_to … WHERE edge_type = ? AND source = ? AND target = ?` per
candidate (loop execute at derive_indices.py:418). With the real 281-candidate
plan_close list that is 3.4 ms per lookup, 979 ms per run funnel-wrapped
(957 ms raw — the row wrap is not the tax; the round trips are). One
set-based fetch returns identical rows: VALUES-join 15.4 ms (63.7×) or
UNNEST-join 8.8 ms (111×), parity exact (logs/integrity_n1.txt). In the
22:09 gate leg the loop measured 1.068 s = 17 % of the 6.1 s integrity leg.
Same class nearby: `_expected_edge_count` helpers/misc/database_integrity_check.py:2642
runs 12 one-row lookups at 17 ms each (0.21 s), and fetchone ran 445 times
≈ 0.46 s across the leg.

**I3 — snapshot count batching (29.6×).**
`_count_tables` helpers/maintenance/snapshot_db.py:578 issues one COUNT per
table — 49 base tables on the graph-store shape. Over the wire that is
1,026.5 ms median vs 34.7 ms for one UNION ALL of 49 counts, identical
counts (logs/wire_batch.txt) — L1 again. Used by `verify_duckdb_snapshot`
helpers/maintenance/snapshot_db.py:514 and the parquet-side check; the
snapshot_check leg shows WireConnection.execute ×153 = 2.55 s profiled
(16.7 ms per statement — the floor, not the data).

**I4 DONE 2026-12-12 (a, b, c).** (a) `_scipy_structural_metrics`
(helpers/graph/onager.py) is the edge-centric kernel behind
`onager_graph_metrics`: scipy CSR adjacency -> A@A elementwise A for
2 x triangles per node, the pinned formulas for transitivity (3T/triples),
avg_clustering (mean over ALL nodes, degree<=1 counting 0), assortativity
(manual Pearson over both directions in CSR order) and density. The Onager
SQL lane stays as fallback (numpy/scipy missing) and parity oracle.
Measured live: SQL lane 4.77-4.87 s vs scipy 1.31-1.43 s; the graph_metrics
wall 5.44 s -> 1.54 s cold. Parity on the live store is exact against the
pinned census: triangles 156542, transitivity 0.009873648059465672,
avg_clustering 0.22038641245307464 (same float as igraph's
transitivity_local_undirected mean), assortativity -0.1288485264100991,
density 0.00017001151812920788. (b) `_structure_scalars` in
helpers/graph/scipy_bridge.py adds the same five to `full_universe_stats`'s
structure dict, so the v_graph_structure stamp now carries them. The stats
route's `structure_exact` already reads the whole stamp. The live graph
cache was re-stamped (quack stopped, `make stamp-centrality`, quack
restarted): v_graph_structure now serves all eleven metrics, the five new
ones matching the census exactly. The stats route now serves its
`structure` block FROM the stamp when it answers (`_STATS_STRUCTURE_KEYS` in
app.py), so the ~1.3-4.4 s kernel no longer runs on a warm request -- the
kernel stays the fallback for a cold/unstamped cache; /api/graph/stats cold
9.0 s -> 0.19-0.37 s warm measured 2026-12-12. One bug the stamp surfaced: load_projection
builds a BOOL matrix and bool matmul SATURATES at True, so the first stamp
undercounted triangles (19,785 vs 156,542) -- `_structure_scalars` now casts
to int32 first, and test_structure_scalars_bool_input_does_not_saturate pins
it on K4. (c) Both drifted comments fixed with the
measured numbers (onager.py "sub-second combined", algorithms.py "~300ms").
Tests: tests/test_scipy_bridge.py 73 passed (the oracle grows the same
scalars via `sb._structure_scalars`), 311 passed across the touched suites;
ruff clean.

**I4 — stats cold = onager metric compute (6.5 s every fresh process).**
`api_graph_stats` app.py:3067 is 119 ms warm but 7.7–8.2 s cold. The cold
mass is `graph_metrics` helpers/graph/algorithms.py:434 →
`onager_graph_metrics` helpers/graph/onager.py:1247 → one statement,
`_GRAPH_METRIC_LOCAL_SQL` helpers/graph/onager.py:1213, at 6,520–6,749 ms
over the wire and 6,150 ms embedded — compute, not wire. Per-metric medians
(wire vs embedded scratch copy, logs/onager_metric_ab.txt):

| metric | wire ms | embedded ms |
|---|---|---|
| avg_clustering | 6,156 | 5,967 |
| assortativity | 1,132 | 1,079 |
| triangles | 971 | 997 |
| transitivity | 45 | 46 |
| components | 80 | 76 |
| density | 22 | 20 |

avg_clustering dominates and wire ≈ embedded throughout — the cost is
onager compute, not transport. The result is recomputed every call
at that layer (27 wire statements per cold call; a second call on the same
connection is 6.9 s). Documentation has drifted ~20×: the comment at
onager.py:1211 says "Cheap structural metrics (sub-second combined)" and the
graph_metrics docstring (algorithms.py:450) says "~300ms".
Closed-form parity is pinned (logs/tri_proto.txt): triangles 156,542;
transitivity 0.009873648059465672; avg_clustering 0.22038641245307464 — the
mean over ALL edge-bearing nodes with degree ≤ 1 counting 0, NOT the textbook
degree > 1 mean (0.3438); assortativity −0.12884852641009906 — Pearson over
BOTH directions of each simple edge (one-direction gives −0.1251); density
0.00017001151812920788 — the dedup simple-edge basis, not 2m/(n(n−1)) over
edge-bearing nodes (0.000206). An edge-centric prototype reproduces all five
in ~1.0 s total (fetch 404 ms + adjacency sets 292 ms + triangles 253 ms;
Σ min(deg) = 1.40M intersection steps).

**I5 — positions cache key (4× drop-in).**
`edge_set_hash` helpers/graph/layout.py:136 sorts and sha256-hashes the edge
rows in Python — 671 ms, most of the 747 ms positions route. A SQL exact
digest (string_agg ORDER BY with chr(30)/(31)/(29) separators) returns the
same hex digest in 168 ms — drop-in, cache-compatible. A COUNT+BIT_XOR(hash())
variant is 11.6 ms but changes the key, costing one relayout once
(logs/ab_wrap.txt family).

**I6 DONE 2026-12-12.** `_DuckDBCursor.fetchall_tuples`
(helpers/core/db_engine.py) returns the raw rows unwrapped; `app.py` gained
`_fetch_pos` (falls back to `fetchall` on sqlite3 cursors, which the
SQLite-only routes use) and the cloud/incidence/count reads go through it.
`_sqlite_edge_union_sql` (app.py:121) now carries a total
`ORDER BY source, target, edge_type` (orders, never dedups), and the
relationship-type count breaks ties with `edge_type`; the cloud payload is
byte-identical across repeats (13,892,427 bytes). `edge_rows`
(helpers/graph/edge_projection.py) uses the same fallback. Of the named
sites only `existing_edge_pairs` was left alone: it already unpacks
positionally and its set comprehension dominates (0.26 s fetch vs 0.12 s
build), so the wrapper removal alone measured no reliable win there.
Cloud wall (test client, warm): ~0.93 s before -> ~0.71-0.77 s after.
275 tests passed (test_api_graph_unit, test_hyper_incidence,
test_incidence_batch, test_integration_ts_contract); ruff clean.

**I6 — row-shim bulk routes (1.8–2.8×) + payload determinism.**
Raw-tuple A/B (logs/ab_routes.txt, cloud_parity.txt): the cloud body
624→346 ms (jsonify floor 139 ms for 14.1 MiB; the edge-union fetch alone
245→80 ms), suggestions
existing_edge_pairs 435→208, `_hyper_incidence` app.py:3376 548→193. The tax
is the DuckDBRow proxy (L5; class helpers/core/db_engine.py:54, per-instance
column maps at db_engine.py:110) and its name-lookup dunder on
`__getitem__` helpers/core/db_engine.py:73.
Parity resolved per L7: content identical, only order varies — so the
rewrite is safe, and a total ORDER BY on `_sqlite_edge_union_sql` app.py:121
makes the 13.9 MB payload byte-stable as a side effect. A shape-subclass row
class (class-level column maps) is a modest general win: wrap 1.8× cheaper,
positional 2.1×, string 1.4×.

**I7 DONE 2026-12-12 (Tier 1).** `_c_series_kept_connection()` in
helpers/graph/query.py keeps ONE wire-attached graph connection for the
C-series wrappers (`co_mention_top`, `cross_sector_bridges`,
`edges_by_year`): exclusive lease (CONC-1), released on close rather than
closed; reused only while idle, within `_C_SERIES_KEEP_TTL` (5 s), the
store is quack-served, the file's mtime+size is unchanged, and a `SELECT 1`
wire probe succeeds. `clear_graph_cache()` / `_reset_c_series_connection()`
retire it on refresh/rebuild (an idle handle closes now, a leased one is
closed by its holder on release). Warm route wall: co-mentions 283-350 ms
-> 49-56 ms, bridges 305-352 -> 56-99, edges-by-year 318-351 -> 59-68
(first call after a cold keep: ~0.9 s attach + extension loads). Queries
themselves are 8-12 ms; the ~0.5 s was open + `LOAD sqlite`/`LOAD vss`
(~90 ms each). 4 threads x 20 calls: no shared-connection errors. Tier 2
(app-scoped pinned research handle, 0.55 ms vs 31 ms opens) not taken.

**I7 — per-request connection churn (up to 56×).**
`get_db_connection` app.py:82 = connect_funnel per request: research open
31 ms vs 0.55 ms pinned (L6). The series routes pay the wire attach tax:
`_c_series_ro_conn` helpers/graph/query.py:4893 → open_read_only →
`_attach_wire` helpers/core/duckdb_shared.py:201 costs 174–186 ms shell +
SECRET + ATTACH per request; a kept-attached connection serves at 46 ms
(4.9×). That is ~85 % of the 320–356 ms warm wall of
co-mentions/bridges/edges-by-year. Counter-evidence to respect: an embedded
cold open of the 135 MiB graph cache measured 5,210 ms vs 702 ms via wire
(logs/onager_metric_ab.txt) — cold opens stay on the wire; the durability
ruling behind wire routing (#428) is untouched, this only reduces round
trips.

**I8 DONE 2026-12-12 (no new adoption; law re-measured).** The array form
was re-measured on the live graph store (`_rollup_of`'s v_node query, the
one site with a genuinely big frontier): n=81 11.0/12.1 ms, n=500
25.1/22.1, n=5,000 87.4/113.9, n=20,000 677.6/634.1, n=30,000 577.3/866.7
(IN-list / unnest) -- i.e. NO consistent win at these sizes on the wire,
unlike the entities-table probe that showed 891 -> 42.7 ms at 33.5k. The
wire also cannot inline a list parameter (`sql_lit` raises TypeError for
`list`), so an unnest adoption at a served store needs the array rendered
as a literal. No new site is adopted; `vec_search.py` keeps its existing
unnest form (embedded store, real 33.5k lists) and the law stays recorded:
measure the site before adopting, do not assume the array form wins.

**I8 — IN-list adoption, targeted.** L2 quantifies the law; 60+ big-list
sites exist, but measured actual sizes at the ledger-visible sites are small
(derive_insights IN-lists total < 0.1 s). The one measured big site is I1.
Adopt the array form where sizes are measured big; record the law for new
sites (vec_search.py already uses it).

**I9 DONE 2026-12-12.** `_sql_literal_legs` (helpers/validators/static_checks.py)
is now the one walk both public legs share: a file is read once and parsed
once, and the residue / dialect classifiers run on one shared
`_sql_string_literals` collector (memoized per path+mtime+size so the second
leg costs ~0). The per-file entry points `_residue_idiom_findings` /
`_sql_dialect_trap_findings` stay for seeded tests; each is a thin wrapper
over the same `_*_findings_from_src` classifiers, so parity is structural.
The residue prefilter is also computed once per file (it tokenizes the whole
source). `--full` leg: 30.98 s before -> 33.6 s after on two noisy whole-run
timings; the two legs themselves went 5.57 s (2.63 + 2.93) -> 4.27 s
(4.27 + 0.005), the profile's remaining cost being ast.parse (1.0 s) and the
one AST walk (3.2 s) over 255 files. 142 tests passed in
tests/test_static_checks.py.

**I9 — static_checks double scan (~40 % of leg).**
`check_sqlite_residue_idioms` helpers/validators/static_checks.py:2458
(6.44 s profiled, via `_residue_idiom_findings` static_checks.py:2371 over
311 files) and `check_sql_dialect_traps` helpers/validators/static_checks.py:2625
(6.00 s, via `_sql_dialect_trap_findings` static_checks.py:2543 over the same
311 files) are two independent full-text passes over identical file sets.
Merging into one per-file pass halves the scanner share of the 7.42 s leg
(target ≈ 4.5 s) with per-check attribution preserved.

**I10 DONE 2026-12-12.** `ge_source_idx` re-added to
`GRAPH_EDGES_INDEXES` (helpers/maintenance/migrate_to_graph_edges.py) and to
the rebuild/drop lists in helpers/maintenance/ensure_graph_edges_unique.py;
the live store carries it (build 0.14 s). Measured on a research.duckdb
copy, 120 random sources x5: by-source lookup 4.157 -> 0.715 ms median
(5.8x), p90 5.594 -> 0.934 ms; 2,000 hub lookups 12.98 s -> 3.12 s; the plan
flips Sequential Scan -> Index Scan. Insert cost unchanged (20k inserts in
one txn 42.62 s before / 42.71 s after). Live over the wire: 0.840 ms
median. One correction to the note above: the composite index WAS measured
to change the plan here -- a (source, target, edge_type) composite is NOT
added, the single-column index is what the planner uses. The prior
"redundant with UNIQUE auto-index" rationale holds only on SQLite, where
the auto-index serves source-only filters; DuckDB has no such auto-index.

**I10 — graph_edges source index (4.7×, optional).**
The live store carries ge_target_idx, ge_type_idx, ge_valid_idx plus
PRIMARY KEY(id) and UNIQUE(source, target, edge_type) — no index on source.
A source index takes by-source lookups 4.139→0.877 ms (4.7×); build 122 ms;
20k-row insert penalty negligible (36.0→36.4 ms). The composite
(source, target, edge_type) index (273 ms build) changes no plan (L3) — do
not add composites.

**Store hygiene — observed, no action.** Live census (logs/store_hygiene.txt):
free blocks are 42–48 % of allocated on research/note_search/embed_store/
convo_search (research 888 of 2,102 blocks), zero WAL bytes everywhere —
DuckDB reuses freed blocks, so file MiB overstates data ~1.6–1.9×. The
probe could not census graph.duckdb: the file lock was held by the quack
server while the served-discovery check returned False — a discovery-drift
glance, parked.

### 2.5 Negative results (measured, do not chase)

- db_engine_10k's 6.75 s executemany is the deliberate per-row lane of the
  #577 write-txn doctrine — known, documented, not a new item.
- derive_insights is PYTHON-bound: scan/parse 8.2 s of the 10.6 s wall, SQL
  0.46 s = 4 % — not a SQL item; a parsing-lane arc would own it.
- l1 betweenness/centrality are Rust-kernel-bound (Brandes core 6.16 s of
  7.7 profiled) — already at the kernel floor; projection load 0.5 s.
- Point lookups are flat to k16 (scale-ladder #617) — no index wall below T2.
- /api/search 1,632 ms is embedder inference, not SQL.

## 3. Design

Ordered by measured value; each item is independently landable.

**S-I1 (watcher IN-list + hermetic tests).** Rewrite the touched-names count
to `WHERE name IN (SELECT name FROM (<the same endpoint/sector-pair relation>))`
— one statement, no Python-side list. Tests: count parity vs the old path on
a fixture and live (both 33,533 at 2026-12-11 census); make the watcher tests
pass --research-db (fixture store) so no test reads the live store. Rollback:
revert one function + test fixture flag.

**S-I1 DONE 2026-12-12.** `_edge_touched_count` now feeds the same relation
as a subquery (stored dyads minus `listed_on_index`, the sector incidence pair
and sector labels), each part probed so narrow fixtures still work. Live
parity 33,533; the count dropped from 1,071 ms to 0.05-0.075 s (the rest of
the old 1.07 s was the store open, unchanged). 16 watcher tests that read the
live research store now pass a fixture `--research-db` (the file ran 40.6 s
before; the fixture builders also got one insert-select per hyperedge inside
one transaction -- a 1,006-member DuckDB insert loop auto-committed per row at
~6.4 s). tests/test_graph_scale_watch.py 33 passed in 11.9 s; ruff clean.

**S-I2 DONE 2026-12-12.** `audit_prune_plan` fetches (source, target, valid_to)
for the whole candidate list in one CTE-VALUES join (portable to the sqlite3
fixtures the tests use; `VALUES` inside a join is DuckDB-only), then runs the
existing classification loop over the fetched rows. 281 live candidates:
0.971 s -> 0.017 s (57.6x, the wire-free lower bound of the measured range),
classification parity exact (write 281 / closed 0 / dateless 0 both arms).
`tests/test_derive_indices.py` 28 passed; ruff clean.

**S-I3 DONE 2026-12-12.** `_count_tables` unions all existing tables' counts
into one statement (catalog probe first so a missing table still drops out of
the dict; a schema-mismatched table falls back to per-table reads). Live
graph store, 49 tables: 0.268 s -> 0.017 s (15.8x embedded; the proposal's
29.6x was the wire case, L1), parity exact. `tests/test_snapshot_db.py`
39 passed; `snapshot_db --check` 3.2-3.5 s; ruff clean. The check's
note/note_search parquet MISMATCH warnings are pre-existing (identical with
the change stashed).

**S-I2 (set-based prune audit).** Inside audit_prune_plan, replace the
per-candidate execute with one UNNEST-join fetch of (source, target,
valid_to) for the candidate list, then run the EXISTING classification loop
over fetched rows in memory — missing candidates still classify as no-ops
(join drops them, matching today's `row is None: continue`); dateless and
already_closed counts identical. Keep the conn=None connect contract. Tests:
existing audit tests at tests/test_derive_indices.py:511 and :529, plus a
loop-vs-set parity test on a fixture with mixed hits/misses/dateless.
Rollback: single-function revert. Apply the same shape to
`_expected_edge_count` (12 lookups → one grouped query).

**S-I3 (snapshot counts in one statement).** Rewrite _count_tables to one
UNION ALL of 49 per-table COUNTs; return shape unchanged, both call sites
(snapshot_db.py:642, :687) untouched. One statement = one wire round trip.
Tests: counts identical to the loop on a fixture db (the existing snapshot
tests already pin counts). Rollback: revert one function.

**S-I4 (stats metrics: kernel + stamp + comment truth).** Three parts.
(a) Port the edge-centric prototype (triangles by ordered-neighbor
intersection + the closed-form scalars) into helpers/graph/onager.py behind
the existing return contract, with a numpy/scipy lane; keep onager's
definitions exactly as pinned in §2.4-I4 — a textbook implementation would
pass a loose test and be wrong. (b) Extend the v_graph_structure stamp (it
already holds diameter/radius/avg_path_length/components/largest_component/
reachable_pairs) with the five scalars; serve the stats route's
structure_exact from the stamp when the generation matches, recompute only
on rebuild. (c) Fix the two drifted comments (onager.py:1211,
algorithms.py:450) with measured numbers. Tests: five-scalar parity pinned
on a fixture graph AND against the live values recorded here (2026-12-11
census); stamp-reuse path test; cold-route timing smoke. Rollback: stamp is
additive; kernel sits behind the same call.

**S-I5 DONE 2026-12-12.** `edge_set_hash` now takes the digest from one SQL
statement (`edge_set_digest`, string_agg with the same chr(29)/chr(30)/chr(31)
separators and ORDER BY keys as the Python form); the Python loop remains the
fallback when the store cannot run it (SQLite fixtures lack sha256/chr). Live:
same hex digest 6225f8ad..., digest step 0.26 s -> 0.16 s. The surrounding
edge_rows + sort + incident set still run because compute_positions_fa2 needs
them, so the end-to-end saving is bounded by that. tests/test_graph_layout.py
12 passed; ruff clean.

**S-I5 (positions digest).** Adopt the SQL digest form returning the SAME
hex digest (drop-in for the cache key); do NOT take the BIT_XOR variant
(would invalidate every layout cache once). Tests: digest equality vs the
Python implementation on live + fixture; positions route smoke. Rollback:
revert one function.

**S-I6 (raw tuples + deterministic payload).** (a) Fetch tuples in the three
bulk routes (cloud, suggestions edge-pairs, hyper-incidence) and build the
response dicts once — keep the funnel row factory everywhere else.
(b) Add a total ORDER BY (source, target, edge_type) to
`_sqlite_edge_union_sql` app.py:121 so payloads become byte-stable.
Tests: multiset parity old-vs-new on a fixture; two-calls byte-identical
test. Rollback: route-local reverts; the ORDER BY is independent.

**S-I7 (pinned handles, guarded).** Two tiers, take either or both.
Tier 1: keep ONE attached wire connection alive for the three series routes
(46 ms vs 225 ms measured), invalidated by a generation/stamp check before
reuse. Tier 2: app-scoped pinned research handle (0.55 ms vs 31 ms opens)
with the same guard. Guards: generation check on every reuse (a snapshot
re-capture or rebuild must be seen), read_only everywhere, one resident
handle per store (RSS budget note: each pinned handle keeps its page cache
resident). If the staleness guard is judged too delicate, ship Tier 1 only.
Tests: route smoke; replace-store-under-handle test (next call must
re-open). Rollback: revert to per-request opens.

**S-I8 (IN-list law adoption).** No repo-wide sweep. I1 is the adopted case;
record L2 in the SQL-dialect doctrine so new big-list sites reach for the
array form (vec_search.py is the in-repo precedent).

**S-I9 (single-pass static_checks).** Merge the two scanner passes into one
walk of the file set running both tokenizers per file, preserving per-check
findings and both checks' public contracts. Tests: existing static_checks
fixtures unchanged; a test asserting both checks still report their fixture
findings. Rollback: revert the merged walker.

**S-I10 (source index).** Add the source index to the index set in
ensure_graph_edges_unique.py and migrate_to_graph_edges.py (the maintenance
paths that already drop/recreate the ge_* set). Optional; adopt on the next
maintenance pass; no behavior change, +122 ms one-time build.

**Artifacts.** On execution, copy /mnt/data/tmp/findata_sql_hunt/logs/ and
the probe scripts to bench_data/sql_read_path_2026_12/ (durable, gitignored)
— the scratch dir itself is volatile (same practice as scale-ladder #617).

## 4. Acceptance

- Targeted tests only — no make pytest / make test.
- Parity gates per item: I1 count parity; I2 row-level parity of the
  classification output (hits/misses/dateless/already_closed); I3 counts
  identical; I4 five-scalar parity pinned (fixture + live values above);
  I5 digest equality; I6 multiset parity + byte-stability; I7 staleness
  guard test; I9 fixture findings unchanged.
- Perf expectations: integrity leg −0.9 s; snapshot_check wire share −1.0 s;
  static_checks −3 s; stats cold 8.3 s → sub-1 s from the stamp (kernel-only
  ≈ 2.1 s); positions 747 → ~250 ms; cloud body −45 %.
- Budgets unchanged — these legs get faster under the same budgets; no
  perf-json or budget edits.
- No eval-gate bullets: no item changes query-visible corporate semantics
  (rosters, crosswalks, hierarchies untouched); value/multiset parity tests
  are the contract here, per the house rule's scope.

## 5. Risks

- Wire-mode parameterization: set-based rewrites cross `WireConnection`
  helpers/core/duckdb_shared.py:492, which inlines params — candidate lists
  expand into literal SQL. The 281-row VALUES list is small; any future
  bigger set-based rewrite over the wire should prefer the UNNEST array form
  (L2, vec_search precedent) and respect wire-param limits.
- I4 definition traps: four of five scalars use non-textbook definitions
  (§2.4-I4); a naive rewrite passes loose tests and silently changes the
  published numbers. The parity pins are mandatory, not optional.
- I7 pinned handles: RSS residency (bounded, one per store) and staleness on
  file replace — ship only with the generation guard, else Tier 1 only.
- I6 ORDER BY changes payload ordering; consumers render from sets, and the
  current order is already nondeterministic (L7), so this is a determinism
  improvement — but it is a behavior change and is called out here.
- All numbers are loaded-box medians on a shared 4C box; relative gains are
  the claim, absolute medians will drift.

## 6. Non-goals

- No embedded reversion of the wire routing (#428 durability ruling).
- No executemany per-row bench change (#577 owns the law).
- No derive_insights parsing rewrite (python-bound, separate arc).
- No L1 kernel work (already Rust floor).
- No composite ART indexes (planner ignores them beyond single-column
  equality at this scale, L3).
- No layout/CSR/rebuild-lane work (scale-ladder #617 owns that lane).
- Parked lenses, not proposed: the qa-gate setup lens (parity fuzz 55 s,
  api_graph_unit setup 19 s, note_embeddings setup 23 s), an EXPLAIN
  ANALYZE audit of rebuild CTAS plans, and a master_query ledger re-run
  (the leg argv is one query token; the ledger runner split it, so
  master_query has no ledger row).

## Appendix A — artifact index

- Scratch root: /mnt/data/tmp/findata_sql_hunt/ — probe scripts
  (sql_census.py, routes_wall.py, conn_cost.py, inlist_law.py, ab_routes.py,
  ab_wrap.py, ab_wire.py, wire_floor.py, wire_batch.py, stats_cold.py,
  onager_trace.py, onager_metric_ab.py, structure_stamp.py, tri_proto.py,
  cloud_parity.py, integrity_n1.py, index_probe.py, index_probe2.py,
  store_hygiene.py, cli_ledger.py, `_ledger.py`, run_cli_ledger.sh).
- Logs: logs/routes_wall.log, wire_floor.txt, wire_batch.txt, stats_cold.txt,
  onager_trace.txt, onager_metric_ab.txt, tri_proto.txt, cloud_parity.txt,
  integrity_n1.txt, index_probe.txt, index_probe2.txt, store_hygiene.txt,
  and logs/cli/ (per-leg .log/.json/.prof.json + `_index.log`).
- Scratch stores: scratch/research.duckdb (byte-copy; carries the two probe
  indexes from §2.4-I10), scratch/graph.duckdb, scratch/db_engine_bench.duckdb.

## Appendix B — raw run values

Per-repeat and per-statement numbers behind §2, folded for future
reference. Source log named next to every table; medians (min) unless
stated; wire = live served graph store, embedded = scratch copy; the box
load at measurement sits in each log's header line.

### B.1 Leg ledger, all 15 legs (logs/cli/_index.log, pass 1)

| leg | wall s | stmts | sql+fetch s | rows |
|---|---|---|---|---|
| watcher | 2.063 | 4 | 1.246 | 116,323 |
| company | 0.610 | 0 | — | — |
| context_pack | 1.394 | 0 | — | — |
| gate_query | 0.405 | 0 | — | — |
| integrity | 6.144 | 532 (215 distinct) | 2.711 | 206,661 |
| snapshot_check | 5.808 | 0 (7 opens) | — | — |
| near_dups | 3.489 | 1 | — | — |
| ppr | 3.239 | 0 | — | — |
| l1_centrality | 5.357 | 0 | — | — |
| l1_betweenness | 8.299 | 0 | — | — |
| db_engine_10k | 7.331 | 6 | 6.779 | 10k |
| quick_wins | 4.745 | 0 | — | — |
| static_checks | 7.418 | 1 | 0.062 | 34,618 |
| master_query | FAILED | — | — | — |
| derive_insights | 10.640 | 8–11 | 0.461 | 134,662 |

master_query FAILED on argv splitting — the leg argv is one query token
(§6, parked lenses). Zero-statement rows are the L4 blind spot, not "no
SQL". Box load during the sweep 2.96–6.27.

### B.2 Wire floor per-probe (logs/wire_floor.txt, 25 interleaved repeats)

| probe | wire | embedded | × | rows |
|---|---|---|---|---|
| SELECT 1 | 0.30 (0.21) | 0.28 (0.21) | 1.1 | — |
| SELECT 1 + fetch | 0.35 (0.22) | 0.31 (0.20) | 1.1 | 1 |
| v_node LIMIT 1 | 22.72 (16.15) | 1.44 (1.00) | 15.8 | 1 |
| COUNT v_node | 18.28 (16.25) | 0.72 (0.62) | 25.6 | 1 |
| v_node kind filter | 23.93 (17.01) | 1.51 (1.17) | 15.8 | 54 |
| point lookup by name | 25.04 (17.22) | 2.21 (1.71) | 11.4 | 1 |
| 1-hop e_all_und CEAT | 25.45 (20.75) | 4.42 (3.72) | 5.8 | 50 |
| GROUP BY kind | 18.15 (15.40) | 1.48 (1.29) | 12.3 | 11 |
| degree top 100 | 21.88 (19.03) | 4.95 (4.11) | 4.4 | 100 |
| fetch e_all_und 3 col | 225.99 (185.41) | 120.81 (114.61) | 1.9 | 256,354 |
| information_schema.columns | 1.72 (1.48) | 1.57 (1.44) | 1.1 | 0 |

Batching k-sweep: k=1 15.57 vs 15.59 (1.0×); k=10 221.27 (22.13 ms/stmt)
vs 33.43 (6.6×); k=30 842.64 (28.09 ms/stmt) vs 25.93 (32.5×); k=100
1,909.57 (19.10 ms/stmt) vs 42.97 (44.4×).

### B.3 Wire batch over 49 base tables (logs/wire_batch.txt)

Per-table loop median 1,026.5 ms (20.95 ms/stmt; runs 1,026/1,125/916);
one UNION ALL median 34.7 ms (runs 84/35/23); 29.6×; parity True;
942,138 rows total.

### B.4 Connect + attach (logs/conn_cost.txt)

Instance diagnostics: bare duckdb.connect 17.79 ms; a cursor on an
existing instance 0.01 ms; capped in-memory shell 17.76 ms. Research
store (unserved): embedded open+SELECT 1+close 32.57 ms (first 26.0);
connect_shared with flock 31.68 ms. Graph attach (served): shell 20.20;
shell + CREATE SECRET 106.62 (secret alone 86.42); shell+secret+ATTACH+USE
185.77 (attach+use 79.15); connect_shared+SELECT 1+close 174.11;
embedded file open 21.40 (first 18.9).

Per-query medians (15 wire/embedded alternated repeats, ms):

| store | query | wire | embedded | × | rows |
|---|---|---|---|---|---|
| graph | count e_all_und | 16.42 | 0.62 | 26.7 | 1 |
| graph | 1-hop neighbours CEAT | 19.74 | 3.64 | 5.4 | 136 |
| graph | fetch e_all_und 3col | 210.05 | 120.53 | 1.7 | 256,354 |
| graph | v_node GROUP BY kind | 15.88 | 1.37 | 11.6 | 11 |
| graph | degree top 100 | 20.80 | 5.42 | 3.8 | 100 |
| graph | incidences of HDFC Bank | 22.58 | 6.76 | 3.3 | 35 |
| research | fetch graph_edges 4col | — | 91.04 | — | 113,780 |
| research | edge_rows UNION ALL | — | 85.45 | — | 116,308 |
| research | hyper incidence sorted | — | 117.26 | — | 117,399 |
| research | 33k IN-list (current) | — | 747.74 | — | 1 |
| research | IN (subquery) | — | 15.59 | — | 1 |
| research | SEMI JOIN + DISTINCT | — | 17.91 | — | 1 |
| research | INNER JOIN + DISTINCT | — | 15.11 | — | 1 |
| research | distinct names only | — | 25.23 | — | 33,533 |
| research | all entity names | — | 13.15 | — | 34,618 |
| research | sql edge-set hash | — | 7.85 | — | 2 |
| research | sector projection | — | 5.18 | — | 1,264 |

### B.5 IN-list law raw (logs/inlist_law.txt; entities, 34,618 rows)

List-size sweep (COUNT over a name IN predicate, ms):

| list | placeholders | literals | unnest array | subquery |
|---|---|---|---|---|
| 10 | 2.28 | 1.90 | 1.98 | 1.99 |
| 100 | 3.85 | 4.31 | 4.71 | 4.45 |
| 1,000 | 30.41 | 29.04 | 4.81 | 4.83 |
| 10,000 | 211.46 | 186.05 | 14.37 | 11.16 |
| 33,533 | 768.27 | 639.22 | 38.12 | 29.49 |

Scan-size sweep at a fixed 1,000-element list (placeholders vs array):

| scan | rows | ph ms | arr ms |
|---|---|---|---|
| entities.name | 34,618 | 14.50 | 3.83 |
| graph_edges.source | 113,780 | 15.33 | 6.16 |
| graph_edges source+target | 227,560 | 16.90 | 7.84 |
| graph_edges cross entity_types | 1,251,580 | 26.54 | 15.84 |

COLLATE sweep (NOCASE IN vs plain vs lower()): 100 → 7.14 / 4.18 / 5.85;
1,000 → 21.32 / 33.61 / 7.95; 10,000 → 156.93 / 172.81 / 18.08.

### B.6 Stats cold, two fresh processes (logs/stats_cold.txt)

| stage | run 1 | run 2 |
|---|---|---|
| import app | 800.0 ms | 510.1 ms |
| cold GET (profiled) | 7.677 s | 8.208 s |
| warm GET | 114.6 / 112.1 ms | 108.3 / 109.4 ms |
| WireConnection.execute, 21 calls | 6.491 s | 6.932 s |
| graph_metrics | 6.272 s | 6.697 s |
| onager_graph_metrics | 6.215 s | 6.647 s |
| get_graph_connection | 0.672 s | 0.723 s |
| _attach_wire, 2 calls | 0.352 s | 0.389 s |
| _is_warm | 0.330 s | 0.364 s |

Warm payload 1,713 bytes on both runs.

### B.7 Onager trace (logs/onager_trace.txt)

Rep 0: open 717.2 ms; cold 6,710.5 ms (27 wire statements); same
connection again 6,896.3 ms. Rep 1: open 649.5 ms; cold 6,701.3 ms (25
statements); again 6,582.3 ms. Metrics equal True on both repeats.
Per-statement (rep 0): the metrics CTE 6,749.3 and 6,519.8; component
count 88.9/81.7; LOAD vss 83.1; LOAD sqlite 78.8; CREATE temp edge table
43.4/34.3; CREATE temp int table 31.0/28.2; LOAD onager 25.1; build-meta
probes 18.2/17.5/13.4/11.7/11.3; ATTACH research 13.1; version() 5.3;
everything else ≤ 1.0 ms.

### B.8 Onager metric A/B raw (logs/onager_metric_ab.txt)

Setup: wire connect+attach 403.7 ms, load+materialize 95.4 ms; embedded
183.4 / 100.6 ms; edge temp table 116,308 rows on both sides.

| metric | wire med (min) | embedded med (min) | value (equal both sides) |
|---|---|---|---|
| density | 21.5 (21.0) | 19.5 (18.7) | 0.00017001151812920788 |
| transitivity | 44.9 (44.7) | 46.1 (43.2) | 0.009873648059465672 |
| avg_clustering | 6,155.6 (6,023.2) | 5,967.4 (5,859.4) | 0.22038641245307541 |
| assortativity | 1,131.6 (1,070.2) | 1,078.6 (1,070.3) | −0.1288485264100991 |
| triangles | 971.2 (970.7) | 996.5 (984.0) | raw 469,626 |
| components | 80.1 (75.8) | 75.9 (69.1) | 51 |

Combined metrics CTE: wire 6,216.2 ms (runs 6,397/6,036); embedded
6,150.1 ms (6,123/6,177); threads 4 and memory_limit 1.8 GiB on both
sides.

### B.9 Integrity N+1 (logs/integrity_n1.txt, on-disk run)

281 candidates from plan_close (148 ms); all 281 present. Per
full-candidate-set arm, median/min over 15 repeats: funnel loop
978.91/922.18 (3.484 ms per lookup); raw loop 956.77/904.11 (3.405);
hits-only 957.14/917.47; misses-only 0.00; VALUES-join raw 15.64/12.80;
VALUES-join funnel 15.36/13.32; UNNEST-join raw 8.79/7.95. Speedups:
VALUES 63.7× and UNNEST 111.4× (an earlier invocation measured 62.8× and
112.2×). Parity: every set-based arm equals the loop result.

### B.10 Index probes (logs/index_probe.txt + index_probe2.txt)

Lookup arms (median ms; 200 random keys per shape, 8 passes):

| shape | no extra index | + source idx | + source + (src,tgt,type) |
|---|---|---|---|
| triple type+source+target | 3.566 | 3.715 (1.0×) | 3.649 (1.0×) |
| pair source+target | 4.459 | 4.336 (1.0×) | 4.633 (1.0×) |
| exists source+target+type | 4.343 | 4.534 (1.0×) | 4.627 (0.9×) |
| by source | 4.139 | 0.877 (4.7×) | 0.912 (4.5×) |
| by target | 0.883 | 0.958 (0.9×) | 0.986 (0.9×) |

Writes and builds: INSERT 20k rows in txn 36.0 → 36.9 → 36.4 ms (1.8
µs/row); UPDATE all rows 2.4/3.1/2.9 ms; index builds 122 ms (source) /
273 ms (source,target,edge_type); store 298.3 MiB, used/free blocks
1,214/888 → 1,193/955 after CHECKPOINT, wal 326→238 KiB. Cardinality:
distinct source 29,780 / target 16,063 / edge_type 21 / (source,target)
pairs 105,287; rows per source p50 2.0, p99 42.0, max 357; per target
p50 2.0, p99 62.4, max 6,081.

EXPLAIN vs EXPLAIN ANALYZE (probe pair ABB India → NIFTY 100; params ≡
literals — src=? 3.151, src AND tgt 3.760):

| predicate | med ms | EXPLAIN says | ANALYZE executes | row groups |
|---|---|---|---|---|
| target only | 2.278 | Seq Scan | Index Scan | 0/3 |
| source only | 3.143 | Seq Scan | Index Scan | 0/3 |
| src IN (1 value) | 3.160 | Seq Scan | Index Scan | 0/3 |
| source AND target | 3.868 | Seq Scan | Seq Scan | 2/3 |
| type AND source | 3.123 | Seq Scan | Seq Scan | 1/3 |
| type+source+target | 3.621 | Seq Scan | Seq Scan | 1/3 |
| target+source+type | 3.411 | Seq Scan | Seq Scan | 1/3 |

Hub (Reliance Industries, 357 rows): source-only 3.849 ms; the same
predicate as COUNT(*) only 4.000 ms — projection width is not the cost.
Storage segments: DICT_FSST 69, Constant 65, RLE 12, BitPacking 9,
Roaring 2, ALP 2; estimated_size 132,546 includes probe rows.

### B.11 Cloud parity (logs/cloud_parity.txt)

116,308 edge rows in every fetch; entities 34,618 on both; type counts
23 rows, equal. Order: same query twice — 112,130 of 116,308 edges in
the same position, list equality False; raw vs funnel order also False.
Content: sorted and multiset comparisons True on edges and entities;
only-in sets empty. Payload 13,892,427 bytes, not byte-identical across
two identical route calls. Edge-union fetch: funnel 245 ms vs raw 80 ms.

### B.12 Triangle prototype (logs/tri_proto.txt + logs/structure_stamp.txt)

Prototype: fetch 403.6 ms (incl. connect + materialize); adjacency sets
291.6 ms; edge-centric triangles 252.5 ms with Σ min(deg) work 1,396,758;
total 1.061 s vs onager 6.2 s. Per-node raw sum 939,252 → unique 156,542
(onager raw 469,626 / 3). Pinned rejections: clustering mean over degree
> 1 nodes 0.34382082005952047 (not onager); assortativity one-direction
−0.12512029497198973 (not onager); density 2m/(n(n−1)) over edge-bearing
nodes 0.000206210172493476 (not onager). scipy lane (structure_stamp):
build 31.6 ms, A@A 2,867.3 ms, count 420.1 ms → triangles 156,542 but
clustering 0.17191041002976024 and assortativity −0.22898178171764835
BOTH mismatch onager — node-centric scipy lanes need the pinned
definitions, not textbook formulas. Stamp shape (v_graph_structure, 6
rows): avg_path_length 4.170713213400305, components 51.0, diameter 12.0,
largest_component 33,234.0, radius 6.0, reachable_pairs 1,104,471,284.0.
Degree census: n 33,587, edges 116,308, max 6,081, Σd² 9.532e7. A 3-way
self-join SQL triangle count (51.9 ms) returned 0 — wrong join
predicates; not pursued.

### B.13 Store hygiene (logs/store_hygiene.txt; 262,144 total blocks per store, wal 0.00 everywhere)

| store | file MiB | used blk | free blk | free ÷ (used+free) |
|---|---|---|---|---|
| research | 298.3 | 1,214 | 888 | 42.2% |
| note_search | 312.0 | 1,248 | 978 | 43.9% |
| embed_store | 481.3 | 2,041 | 1,842 | 47.4% |
| script_search | 21.3 | 86 | 48 | 35.8% |
| git_search | 62.0 | 254 | 145 | 36.3% |
| convo_search | 1,448.0 | 5,792 | 5,383 | 48.2% |
| graph | — | — | — | census FAILED — the file lock was held by the server while the served-discovery check returned False |

The log's own free-% column prints free ÷ total blocks; the table
recomputes against data-allocated blocks only.
