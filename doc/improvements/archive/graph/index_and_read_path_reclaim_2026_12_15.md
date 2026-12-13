---
title: "Graph-cache HNSW witness + read-path leftovers: recorded index outcome, PPR request memo, positional fetches, hyper path route"
status: executed
filed: "2026-12-15"
executed: "2026-12-15"
completed_md: "620"
area: "helpers/graph (query, algorithms, metapath), helpers/misc (quack_health), helpers/core (db_engine, vec_search), helpers/maintenance (db_maint), app.py"
slices:
  - id: S1
    title: "Graph HNSW: record the index outcome, witness it server-side, pin it with a real test"
    status: executed
  - id: S2
    title: "Personalized PageRank route: generation-keyed request memo"
    status: executed
  - id: S3
    title: "Positional fetches at the remaining row-wrap sites (measure-first)"
    status: executed
  - id: S4
    title: "Search-mirror open: drop the unused vss load"
    status: executed
  - id: S5
    title: "Expose metapath.hyper_path at /api/graph/hyper/path"
    status: executed
  - id: S6
    title: "Bookkeeping: deleted-store registry entry, silent-swallow audit"
    status: executed
  - id: S7
    title: "Research-lease pool (investigated — no warm-route win, not taken)"
    status: deferred
  - id: S8
    title: "Stamp a failed HNSW persistence pragma in the build record"
    status: executed
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Graph-cache HNSW witness + read-path leftovers: recorded index outcome, PPR request memo, positional fetches, hyper path route

**Date:** 2026-12-15 · **Status:** PROPOSED ·
**Area:** `helpers/graph/query.py`, `helpers/graph/algorithms.py`,
`helpers/graph/metapath.py`, `helpers/misc/quack_health.py`,
`helpers/core/db_engine.py`, `helpers/core/vec_search.py`,
`helpers/maintenance/db_maint.py`, `app.py`
**Evidence:** `bench_data/graph_hnsw_regression/` (probe scripts, captured
logs, `verdicts.md` with every number transcribed)

## 1. Motivation

A three-area sweep on 2026-12-15 (graph algorithms, Rust/hardware,
SQL/DuckDB/analytics) concluded that no hot path is compute-bound: the
existing Rust kernels already own the measured compute hotspots, and the
remaining wall time is connection setup, projection rebuilds, row wrapping
and unobserved state. This arc keeps the six items that survived
verification and moves everything else to non-goals with its measured
reason.

S1 opened as the sweep's one regression and closed as a measurement
artifact. Since completed.md #555 the graph cache is meant to carry an
HNSW index on each of its two embedding tables, and both are there — in
the file and in the served process. The reading that said otherwise came
from the client side of the wire. What remains is the gap the misread
exposed: no routine check reads the server's catalog, a skipped index
leaves no trace in the file, and no test had created a real index.

## 2. Evidence (measured 2026-12-15, this box, quiet)

| # | Finding | Measurement | Source |
|---|---|---|---|
| S1 | The served cache carries both indexes | the server's own catalog, read with `quack_query_by_name('graph', …)`, lists `idx_v_embeddings_emb` and `idx_v_note_embeddings_emb`; the live file lists the same two | `probes/probe12_wire_catalog.py`, `logs/wire_catalog.txt` |
| S1 | The client catalog over the wire is blind to indexes | on the same attachment `duckdb_indexes()` → `[]` while `duckdb_tables()` resolves 50 tables; `EXPLAIN` returns a 179-character client placeholder | `probes/probe12_wire_catalog.py`, `probes/probe13_wire_timing.py` |
| S1 | The indexes are in use in the served process | over the wire, note table: routed 23.47 ms vs a non-routable control 57.70 ms (gap 34.2 ms); a scratch copy with `LOAD vss` shows the same gap (30.5 ms), without vss every shape scans (35–38 ms) | `probes/probe13_wire_timing.py`, `logs/wire_timing.txt` |
| S1 | Both retained snapshots carry both indexes | `graph.snapshot.duckdb.zst` (2026-12-12 21:16) and `graph_backup.duckdb.zst` (2026-12-13 09:55): generation 1145758, rows (1220, 19417) | `probes/probe14_snapshot_indexes.py`, `logs/snapshot_indexes.txt` |
| S1 | Today's code creates and keeps both indexes on every writer lane | fresh full build 7.9–8.5 s, both indexes; warm noop patch 1.15 s, both kept; vector-dirty patch 4.33 s, both kept | real `rebuild` CLI on scratch, `probes/repro.sh`, `probes/probe8_dirty_patch.py` |
| S1 | A checkpoint without the persistence flag does not drop them | seven connection shapes, all kept | `probes/probe3.py` |
| S1 | What a lost index would cost: only the entity table has a production consumer that routes through one | 2.67 ms indexed vs 4.68 ms full scan, median of 200 queries | `helpers/graph/query.py:5327`, `probes/probe4_recall.py` |
| S1 | The entity route is exact on today's data; the note index is approximate and unused | overlap@10 1.0000 (worst 10/10) on `v_embeddings`; 0.9930 (worst 6/10) on `v_note_embeddings` | `probes/probe4_recall.py` |
| S1 | No test pinned a real index before this slice | `TestHnswIndexSkip` monkeypatched both helpers; the perf leg's scratch has an empty note table | `tests/test_graph_rebuild_fast_path.py:506`, `tests/run_perf_benchmarks.py:446-453` |
| S2 | PPR route recomputes on every request | 901.1 ms, then 784.7 ms for the identical call; 970.2 ms with `sector=1` | `app.py:4396`, `probes/probe5_ppr_wire.py` |
| S2 | The cost is setup, not the solve | 831 ms under the profiler: connection setup 455 ms, projection rebuild 304 ms, kernel 37 ms | `logs/profile.txt` |
| S2 | `ppr_results` cannot serve the route | schema `seed, entity, score, alpha, computed_at`; 4,924 rows, 50 seeds, dated 2026-11-06; no `sector`, no generation | `DESCRIBE ppr_results` |
| S3 | The named sites were already positional when this proposal was written | `api_graph_cloud` fetches all four sets through `_fetch_pos` (`app.py:3944-3957`), `_hyper_incidence` too (`:3592-3600`) — both from sql_read_path_followups I6/L5; suggestions memoized 1.2–1.7 ms; re-baselines: cloud 502.8–607.4 ms median (13.9 MB body), `_hyper_incidence` 22.8–31.6 ms on 9.5–10.4k rows | `probes/probe9_wrap_sites.py`, `logs/wrap_sites2.txt` |
| S3 | Cloud's remaining ~545 ms is SQL + loop + serialization, not the wrap | edge fetch 168.0 + entity 19.1 + count 67.2 + build loop 175.6 + orjson dumps 33.5 ms (116,333 edges, 34,620 entities); the count summary re-scans the same union subquery | `probes/probe17_s3_cloud_split.py`, `logs/s3_cloud_split.txt` |
| S4 | Search-mirror open loads an extension it does not use | `_HNSW_PRAGMAS` runs `INSTALL vss`, `LOAD vss` and an HNSW persistence `SET`; `LOAD vss` 55.3 ms vs `LOAD fts` 18.2 ms | `helpers/core/vec_search.py:164-173`, `probes/probe10_vss_load.py` |
| S4 | The cosine scalars are core functions, not vss | they resolve with vss `loaded = False`; `internal: True` in `duckdb_functions()` | `probes/probe11_vss_autoload.py` |
| S5 | `hyper_path` has no API or frontend caller | no hit in `app.py` or `frontend/src`; fixture tests exist | `helpers/graph/metapath.py:406`, `tests/test_metapath.py:312-348` |
| S6 | Maint registry names a deleted store | `SIDECAR_SQLITE` lists `memory/embed_store.db`; the live store is registered separately | `helpers/maintenance/db_maint.py:136-140`, `:156` |

How S1 was misread. The sweep's first reading of the served cache —
`duckdb_indexes()` through `connect_shared(memory/graph.duckdb)`, the same
statement the file-mode probes use — returned `[]`, and a lost index was
written up from it. Nothing was lost. On a wire attachment the catalog
functions answer from the client's shadow catalog, which has table entries
and no index entries: the statement cannot see an index, present or absent.
Asked on the server, the catalog lists both; the routed top-k form runs at
index speed; and the file and both retained snapshots agree. Every writer
lane replayed on a copy of the 2026-12-13 backup kept them too. What the
misread exposed is real: nothing in the routines answers "does the served
cache hold its indexes", so a false claim about it stood for most of a
session, and a true loss would have been as invisible.

## 3. Design

### S1 — Graph HNSW: record the outcome, witness it server-side, pin it

**Executed 2026-12-15** (helpers/graph/query.py, helpers/misc/quack_health.py,
helpers/misc/quack_servers.sh, tests/test_graph_rebuild_fast_path.py,
tests/test_quack_health.py; `make quack-health` exits 0 against the live
store, whose record reads `unrecorded` until its next build).

**What HNSW is here.** The graph cache holds two `FLOAT[512]` embedding
tables, `v_embeddings` (1,221 companies) and `v_note_embeddings` (19,441
note sections). Since #555 each is meant to carry an HNSW index so the
"similar companies" query (`_semantic_neighbors_cosine`,
`helpers/graph/query.py:5327`, `:5415`) can use an index scan instead of a
full scan.

**What is missing.** Nothing is lost: both indexes are in the file and in
the served process. What is missing is any way to tell. The build helper
catches every failure and only prints a warning, so a cache built without
an index carries no trace of why; no routine check reads the server's
catalog; and the one catalog read that comes naturally over the wire is
blind to indexes, which is how this slice was first written up as a
regression. No query path changes.

1. **Record.** `_create_hnsw_indexes` (`helpers/graph/query.py:2973`)
   returns a per-table outcome, and both writer lanes stamp what the
   catalog holds into `_build_meta` under `hnsw_indexes`: `ok` when both
   names are in `duckdb_indexes()` on the writing connection, otherwise a
   `;`-joined list of `<table>=<reason>` — `missing`, `empty`,
   `not-float`, `failed:<ExceptionClass>`, or `lost` when the creation
   reported success and the catalog still lacks the index. Stamping the
   catalog rather than the intent means an absent index reads as absent.
   The patch lane already recreates a missing index
   (`helpers/graph/query.py:2019-2020`), so a recorded skip self-heals on
   the next rebuild.
2. **Witness.** `helpers/misc/quack_health.py` (`make quack-health`) gains
   one expectation: for `memory/graph.duckdb`, the server's own catalog
   lists both index names, read with
   `quack_query_by_name('<alias>', 'SELECT index_name FROM duckdb_indexes()')`
   — that function ships the statement to the server. On a miss it prints
   the recorded reason (`unrecorded` on a cache built before the record
   existed) and exits 1; `make quack-status` shows the store as
   `degraded`. A client without `quack_query_by_name` fails as a probe,
   never as a verdict on the indexes.
3. **Test.** Extend `tests/test_graph_rebuild_fast_path.py` beyond the
   monkeypatched `TestHnswIndexSkip` (`:506`) with real cases on a small
   in-memory connection carrying two `FLOAT[8]` tables: after
   `_create_hnsw_indexes` both names are in the catalog and the record
   reads `ok`; a forced `CREATE INDEX` failure (a view standing in for the
   table, a variable-size `FLOAT[]` column) lands in the record instead of
   passing silently; each skip reason; an index dropped behind the
   helper's back reads `lost`. `tests/test_quack_health.py` drives the
   witness through a scripted connection and pins the names, the record
   key and the server-side statement against the build lane.

**Alternative considered — abort the build when an index cannot be
created.** Rejected: `make maint` is documented always-safe
(`Makefile:364`), a missing index costs a full scan and nothing else, and
a recorded skip already self-heals. Reopen if a skip is ever recorded on
a real build.

### S2 — Personalized PageRank route: generation-keyed request memo

**Executed 2026-12-15.** Measured live (`probes/probe15_ppr_memo_live.py`,
`logs/ppr_memo_live.txt`): 20 seeds × both sector modes, every repeat
payload identical to the compute path apart from `source`; compute median
1,026 ms (938–1,370), repeat median 38.3 ms (max 45.5) against a 24.6 ms
attach + close floor; unit tests in
`tests/test_api_graph_unit.py::TestPersonalizedPagerankMemo` pin the memo,
the invalidation axes and the LRU cap.

`/api/graph/personalized-pagerank` (`app.py:4396`) is read-only by
contract and has no memo, so every request pays the connection setup and a
projection rebuild (`load_centrality_projection` on every call,
`helpers/graph/algorithms.py:1190`) to reach a 37 ms solve.

1. An in-process memo at the route keyed on the full argument set that
   changes the result — `(seed, alpha, sector, top)` — plus the research
   store `generation`. Bounded LRU (128 entries), guarded by a lock, never
   persisted. The generation is store-wide, so the memo over-invalidates
   and never under-invalidates.
2. The response gains `source: "memo" | "compute"` so hits are auditable;
   update the route's contract expectations. A hit still pays the route's
   fixed per-request store cost — the research wire attach + close
   (`connect_shared` 25.6 ms + close 5.2 ms, measured) that every
   research-touching route pays for its generation read; no memo removes
   that floor.
3. Optional, measured after (1): cache the loaded projection `(A, names)`
   per `(generation, include_edge_types)` so a first-time seed skips the
   268–307 ms reload (`probes/probe6_ppr_split.py`). Adopt only on a
   measured win.

**Rejected — serving from the `ppr_results` table.** The route's `sector`
parameter changes the result (19,319 vs 70 entries, `app.py:4419`,
`:4441`), the table has no `sector` or generation column, and its rows
predate several graph generations. A `(seed, alpha)` key would serve wrong
rankings.

### S3 — Positional fetches at the remaining row-wrap sites (measure-first)

**Measured 2026-12-15 — no conversion available.** The premise was stale:
every named site already fetches positionally. `api_graph_cloud`
(`app.py:3944-3957`) and `_hyper_incidence` (`:3592-3600`) go through
`_fetch_pos` (`app.py:150-157`, sql_read_path_followups I6/L5), and on the
research store's SQLite lane that helper is plain `fetchall` — the
`DuckDBRow` wrap never existed on this path. Re-baselines: cloud 502.8 /
545.4 / 607.4 ms median across runs (13.9 MB body); `_hyper_incidence`
22.8–31.6 ms on 9.5–10.4k rows; suggestions 1.2–1.7 ms memoized. The split
(`probes/probe17_s3_cloud_split.py`) puts cloud's cost in the SQL scan
(edge fetch 168.0 ms; the count summary re-scans the same union subquery
for 67.2 ms), the 116k-row dict build (175.6 ms) and orjson dumps
(33.5 ms) — none of it is the row wrap, and none of it is this slice's to
take. The original 470.1 ms evidence figure was already a post-conversion
number.

`DuckDBRow` already shares one name-to-index map per cursor
(`helpers/core/db_engine.py:106-112`); what each row still pays is the
wrap itself (`:67-71`). The unwrap helper exists (`positional_rows`,
`:222`) and is used by the integrity leg and the derive lanes; `app.py`
has no call site.

1. Measure each site on a quiet box before touching it. Baselines today:
   `api_graph_cloud` (`app.py:3914`) 470.1 ms median with a 13.9 MB body is
   the only plausible candidate; `_hyper_incidence` (`app.py:3576`) is
   about 20 ms on 9–10k rows; `api_graph_suggestions` (`app.py:2981`) is
   memoized to 1.4 ms by #619 and is out unless the measurement says
   otherwise. The 2026-12-11 loaded-box figures are obsolete as baselines.
2. Convert a site only where its consumers need plain tuples and its wall
   drops by at least 10 %. Record every before/after pair.
3. No shim rewrite.

### S4 — Search-mirror open: drop the unused vss load

**Executed 2026-12-15.** `_OPEN_PRAGMAS` (`helpers/core/vec_search.py:172-175`,
renamed from `_HNSW_PRAGMAS`) is `INSTALL fts` + `LOAD fts`; the pair
measured 144.5 ms → 49.6 ms per open in one run and 136.4 ms → 34.0 ms in
another (`probes/probe16_open_pragmas_pair.py`, `logs/open_pragmas_pair.txt`;
the banked load costs alone are 55.3 vs 18.2 ms, `probe10_vss_load.py`).

The pre-change pragma set (`_HNSW_PRAGMAS`, then at
`helpers/core/vec_search.py:168-174`) ran `INSTALL vss`, `LOAD vss` and
`SET hnsw_enable_experimental_persistence = true` on every search-mirror
connection. The comment said the load was load-bearing for the
`array_cosine_*` scans. On DuckDB 2.0.1 that is no longer
true: `array_cosine_similarity`, `array_cosine_distance` and
`array_distance` are core functions that resolve with vss not loaded, and
no HNSW index has existed on the mirror since #556.

1. Reduce the pragma set to `fts`; rename the constant and rewrite the
   comment.
2. Pin the fact the slice relies on: a test that both names the DuckDB
   version and proves the scalars resolve on a connection that never
   loaded vss (`tests/test_vec_search.py::TestOpenPragmasNoVss`). The
   fact is version-gated: re-check on every DuckDB upgrade or
   `make update-extensions`.

### S5 — Expose `metapath.hyper_path` at `/api/graph/hyper/path`

**Executed 2026-12-15.** Route at `app.py:3842`
(`api_graph_hyper_path`), payload `{"path": <the function's dict
verbatim>}`, `{"path": null}` for an unreachable pair, 400 on a missing
`a`/`b` or a non-integer/ out-of-range `max_hops`. Two seams the route
had to respect: `hyper_path`'s `db_path` default binds at import, so the
route passes `db_path=metapath.DB_PATH` at call time (that attribute read
is also the unit fixture's patch seam), and `jsonify` renders the
function's `shared` tuples as JSON arrays — the tests compare across the
JSON boundary. The published-surface contract is the route skeleton
(`doc/security/routes.json`, enforced by
`helpers/validators/route_skeleton.py`'s agreement check), not a test-file
table. The security-coverage ledger carries the route's four
`(surface, attack_class)` rows (cover decisions, journal rotation per the
2026-10-20 archive pattern) and the personalized-pagerank surface was
re-reviewed for the S2 memo delta. Live: cold 637.8 ms (one-time `_Hyper`
build over the wire), warm
76.0 ms median — metapath's own per-call read-only open for the
generation/stamp cache key dominates the residual; the store itself is
cached per `(path, generation, stamp)`
(`probes/probe18_hyper_path_live.py`, `logs/hyper_path_live.txt`).

`hyper_path(a, b, max_hops=3, db_path=DB_PATH)`
(`helpers/graph/metapath.py:406`) explains how two entities connect through
shared hyperedges. It is fixture-tested and has no caller. The three
sibling routes are at `app.py:3652`, `:3712`, `:3799`.

1. `GET /api/graph/hyper/path?a=<name>&b=<name>&max_hops=<1..4>`: 400 when
   a required parameter is missing, a `path: null` payload when the
   function returns `None`.
2. Add the route to the published-surface skeleton
   (`doc/security/routes.json`; the agreement check in
   `helpers/validators/route_skeleton.py` fails the gate on any unlisted
   route) and pin the payload + 400s in `tests/test_api_graph_unit.py`.
3. No frontend work.

### S6 — Bookkeeping

**Executed 2026-12-15.** `SIDECAR_SQLITE` is now `()`
(`helpers/maintenance/db_maint.py:140`) — the entry named a store that is
absent from disk (only `embed_store.duckdb` exists; it is registered in
`SIDECAR_DUCKDB`). The two remaining mentions were reviewed:
`_backup_embed_store`'s docstring now says the sqlite twin was deleted
after its soak (P4), and the ``embed_store.db`` line in the backup-coverage
dedup set (`db_maint.py:900`) is KEPT — it is inert while the file is
absent, and if a rollback ever restores the legacy twin it correctly keeps
the generic sqlite loop from double-handling it. The same dead store also
carried a 527.07 MB baseline row in `store_sweep._FILING_MB`
(`store_sweep.py:293` region) — removed; a baseline for a store the sweep
can never find is dead weight. Consumers are safe with the empty tuple
(`store_sweep.py:407` iterates it; tests monkeypatch it —
`tests/test_store_sweep.py:174` already exercised the `()` case).

**Silent-swallow audit** — warning-only `except Exception` sites in the
graph build core (`helpers/graph/query.py`; derive lanes and read paths
are out of scope for this pass):

| site | failure mode | verdict |
|---|---|---|
| `query.py:1687` input-fingerprint stamping | next rebuild is full | keep — self-healing (the retry IS the recovery), visible as slowness |
| `query.py:2030` dirty-table patch | full-rebuild fallback | keep — the fallback is the reference path; correctness never depends on the patch |
| `query.py:2990` HNSW persistence pragma | indexes may not survive a restart | **record** — done as S8: `persistence=failed:<class>` lands in the S1 outcome map (`:3018`) and the build record; the witness stays the post-restart authority |
| `query.py:3166`/`:3190`/`:3206` centrality cache unstamped | table dropped, readers recompute | keep — truly optional derived cache |
| `query.py:4200` csr lane unavailable | advisory lane skipped | keep — advisory by design |

1. `SIDECAR_SQLITE` (`helpers/maintenance/db_maint.py:140`) no longer
   registers a store; the live `memory/embed_store.duckdb` is registered
   in `SIDECAR_DUCKDB`. The tests that touch the tuple monkeypatch it, so
   none pins the real value.
2. Silent-swallow audit: the S1 fix is the template. List the other
   `except Exception` sites in the graph build path that only print a
   warning, and classify each as record (like S1) or keep (truly
   optional). The list goes in the slice report.

### S7 — Research-lease pool (investigated — NOT taken)

**Deferred 2026-12-15, measured first.** The follow-up hypothesis: every
request pays one research open+close (~31 ms: connect_shared 25.6 ms +
close 5.2 ms, probe16), so a graph-pool-style lease pool for the S4
research connection should shave that off every research-touching route.
The pool was implemented exactly on the graph pool's pattern (idle-TTL
5 s, cap 4, borrow-probe, error-path close, sqlite rollback bypass,
`_research_poolable` gate mirroring the funnel's engine+resolved-path
decision), with seven passing unit tests — and then REVERTED, because the
A/B and the open-count scan show no warm route pays the floor any more:

- probe19 (A/B, pool off vs on, 4 interleaved rounds, in-process test
  client): ppr 1.63 → 1.53 ms, stats 7.14 → 8.10 ms, entity 4.40 →
  4.38 ms — all within noise.
- probe19b: bare warm `connect_funnel` open is REAL (23.91 ms median,
  n=10, min 23.02) — but warm repeats of ppr/stats/entity make **0.00
  funnel opens per request**.
- probe19c (11-route scan): every warm route reads through the pooled
  graph-cache connection — neighbors 73.18 ms / 0.00 opens, peers
  35.58 / 0.00, sectors 38.85 / 0.00, hyper/neighbors 21.41 / 0.00,
  search 201.91 / 0.00. The stamp fast lane (#618), the S2 PPR memo and
  the graph pool already moved warm reads off the research store.
- The only remaining per-request opener is `hyper/path`: 4.00 opens/req
  at **0.31 ms** each — metapath's own door is
  `helpers.core.db.connect` (`helpers/graph/metapath.py:193` and
  :238/:318/:332), which is selector-aware post-S6
  (`helpers/core/db.py:148`): the research store resolves through
  `research_store_connect` to `memory/research.duckdb`. Verified
  2026-12-15: the door returns a raw `DuckDBPyConnection` and reads
  113,008 hyper_incidences rows. The opens are cheap because the process
  is warm — probe19b's fresh process pays 23.91 ms for the same open.
  AMENDS an earlier claim in this section: hyper/path does NOT read the
  sqlite twin; `memory/research.db` is an EMPTY vestige (0 tables,
  checked 2026-12-15), opened by no data path, so "twin parity" is moot.

Residue of "duckdb only", corrected + EXECUTED 2026-12-15 (the original
open question here assumed a live twin — wrong): (a) the empty vestige
file `memory/research.db` — DELETED 2026-12-15 (a raw
`sqlite3.connect` re-creates it empty on open, so it can regrow under
`FINDATA_RESEARCH_ENGINE=sqlite`; a rollback has no data behind it —
rollback means backup restore, stated in the door's docstring);
(b) `DEFAULT_DB = memory/research.db` literals in the maintenance
writers — FIXED to `research.duckdb`
(`helpers/maintenance/home_orphaned_companies.py:41`,
`helpers/maintenance/foreign_links_apply.py:34`); (c) research.duckdb
is now SERVED over the quack wire (port 9495, discovery alias
`research`; `DEFAULT_DBS` in `helpers/misc/quack_servers.sh` covers
both stores) — the cold-process 23.91 ms file open becomes a wire
attach, and in-place writers ride the same wire via the door. That
start also fixed a port-allocation bug: the port was
`PORT_BASE + index-in-todo-list`, so an incremental start handed the
new store the base port a live server already owned (the child's
shadow-bind check refused it).

The 23.9 ms warm open survives as a LATENT cost: paid on cold first
requests after process start and by direct (non-request) callers. If a
future slice moves a hot route back onto the research store, this probe
pair (probe19/probe19b/probe19c in
`bench_data/graph_hnsw_regression/probes/`) is the template to re-run
before reaching for the pool again.

### S8 — Stamp a failed HNSW persistence pragma (executed)

**Executed 2026-12-15.** The S6 audit's one `record` verdict:
`_create_hnsw_indexes`'s persistence-pragma failure
(`helpers/graph/query.py:2990`) used to print a stderr warning only — but
a pragma failure means the indexes created afterwards would NOT survive a
reopen, and the quack-health witness only catches that after a restart.
Now the failure lands in the S1 outcome map as
`persistence=failed:<ExceptionClass>` (`helpers/graph/query.py:3018`
region), and `_stamp_hnsw_indexes` appends it to the
`_build_meta.hnsw_indexes` record. The happy path keeps stamping plain
`ok` — no `persistence=ok` component — so the record format the
writer-lane replay asserts is unchanged. Test:
`TestHnswIndexRecord::test_persistence_pragma_failure_is_stamped`
(execute goes through a tiny proxy wrapper — raw `DuckDBPyConnection`
attributes are read-only, so the pragma is refused via a forwarding
object, not monkeypatch).

## 4. Acceptance criteria & shakedown

1. **S1**: `make quack-health` against the live store exits 0, and its
   server-side read lists `idx_v_embeddings_emb` and
   `idx_v_note_embeddings_emb`.
2. **S1**: `_build_meta.hnsw_indexes` reads `ok` after each of the three
   lanes (fresh build, noop patch, vector-dirty patch) and reads a reason
   after an injected failure. The live cache, built before the record
   existed, reads `unrecorded` until its next build.
3. **S1**: `make quack-health` exits 1 against a store missing one index
   and 0 against the live store.
4. **S1**: `tests/test_graph_rebuild_fast_path.py`,
   `tests/test_quack_health.py`, `tests/test_graph_disk.py` and
   `tests/test_semantic_neighbors.py` stay green; no query path changes.
5. **S2**: a repeat request with the same `(seed, alpha, sector, top)`
   answers from the memo at the route's fixed store floor while the
   generation is unchanged. Measured (20 repeats, in-process): 38.3 ms
   median, 45.5 ms max — of which ≈31 ms is the request's own research
   attach + close (`/api/graph/stats`, itself fully memoized, costs the
   same 36.9 ms; a 404 costs 0.31 ms). The 937–1,588 ms compute is what
   the memo removes; going below the floor needs a pooled research
   connection (the graph pool's shape), which is a separate slice.
6. **S2**: results are identical to the uncached path for 10 seeds in both
   sector modes; a `sector=1` request never receives a `sector=0` result;
   a generation bump forces a recompute; the LRU cap holds under more
   distinct seeds than the cap.
7. **S3**: no conversion taken — every named site was already positional
   when measured; the re-baselines and the cloud cost split are recorded
   (`probes/probe9_wrap_sites.py` rerun in `logs/wrap_sites2.txt`,
   `probes/probe17_s3_cloud_split.py` in `logs/s3_cloud_split.txt`), the
   routes are untouched, so the JSON is byte-identical.
8. **S4**: `rg -n "vss|hnsw" helpers/core/vec_search.py` finds prose only;
   the new no-vss parity test, `tests/test_vec_search.py` and the
   search-lane tests stay green; one timing pair shows a search-mirror
   connection no longer paying the load.
9. **S5**: the route payload equals the function's dict for two fixture
   pairs and is `null` for an unreachable pair; 400 on missing parameters;
   the contract test is updated and green. — **Met 2026-12-15**: six unit
   tests (`TestHyperPath`) on the seeded store + live shakedown
   (`logs/hyper_path_live.txt`: parity OK, warm 76.0 ms median, cold
   637.8 ms); the route is in `doc/security/routes.json`, so
   `static_checks` passes with 40 routes.
10. **S6**: no path under `SIDECAR_SQLITE` is absent from disk; the
    silent-swallow list is in the slice report. — **Met 2026-12-15**: the
    tuple is empty (nothing registered, nothing absent), the audit table
    is in the S6 section with one record-classified site (`query.py:2990`)
    parked as a follow-up candidate — taken as S8 (below); `test_db_maint`
    + `test_db_maint_convo`
    + `test_store_sweep` + `test_gate_watch_legs` stay green (74 passed).
11. **S8**: a refused persistence pragma shows up in the build record, not
    only stderr; the happy-path record stays plain `ok`. — **Met
    2026-12-15**:
    `TestHnswIndexRecord::test_persistence_pragma_failure_is_stamped`
    (proxy-refused pragma → `persistence=failed:InvalidInputException` in
    the stamp; `ok` unchanged when the pragma succeeds);
    `tests/test_graph_rebuild_fast_path.py` 29 passed.
12. **S7**: measured before kept — if no warm route pays the research
    open, the pool is not taken. — **Resolved 2026-12-15, NOT taken**:
    probe19 A/B within noise (ppr 1.63 → 1.53 ms, stats 7.14 → 8.10 ms,
    entity 4.40 → 4.38 ms), probe19b/c show 0.00 funnel opens per request
    on every warm route (bare warm open itself is 23.91 ms median — real,
    but unpaid); implementation reverted, probes kept as evidence.

**Eval gate.** Not triggered: no slice alters rosters, crosswalks,
hierarchies or extractor rules, which is the README's criterion. The parity
tests in items 6 and 7 stand in.

| Projected outcome | Today | After |
|---|---|---|
| HNSW indexes on the served graph cache | 2 of 2, unobserved | 2 of 2, recorded and checked |
| A failed index creation | stderr warning only | recorded in `_build_meta`; `make quack-health` exits 1 |
| PPR repeat request | 785–901 ms | ≈ 31 ms — the per-request research attach + close, the fixed floor every research route pays |
| PPR first request, new arguments | 785–901 ms | unchanged; about 480–630 ms if the projection cache is adopted |
| Search-mirror connection open | 55.3 ms `LOAD vss` | 0 ms |
| hyper path API | absent | served |
| deleted store in the maint registry | 1 | 0 |
| warm research opens per request | assumed 1 per route (the ≈31 ms floor) | measured 0.00 on every warm route (probe19c) — the floor is paid by nobody |
| a refused persistence pragma | stderr only | `persistence=failed:<class>` in the build record (S8) |

(All six slices executed 2026-12-15; the projected "After" column is the
measured state, not a forecast. Post-A amendment: S8 executed, S7
investigated and deferred — seven of eight slices carried code.)

Item 5's floor note is stale as written: its 38.3 ms/31 ms split was
measured before the stamp fast lane and the stats memo landed. The
current split is probe19b's: warm route repeats make 0.00 research
opens; the 23.9 ms warm open is latent (cold first requests after
process start, direct callers).

## 5. Risks

- **S1 experimental persistence** — DuckDB's HNSW persistence is
  experimental; the record and the witness exist for that reason. Rollback
  is `DROP INDEX`, and queries fall back to the full scan.
- **S1 witness reads the catalog, not the planner** — an index that is
  listed but no longer routed (a changed query shape, a planner change)
  passes the witness. `probes/probe13_wire_timing.py` is the check for
  routing: the routed form must beat the control by the scan cost.
- **S2 response shape** — the added `source` field is additive; clients
  that validate exact key sets need the contract update.
- **S3 consumer assumptions** — not triggered: nothing was converted. The
  opt-in-per-site rule stands for any future positional conversion.
- **S4 version-gated fact** — on DuckDB versions from before the scalars
  moved into core, the load was required. The pin test fails loudly on a
  downgrade instead of the scans failing at runtime.
- **S5** — parameter validation only.
- **S8** — the record is display-only; the catalog-reading witness stays
  the authority. No consumer parses `persistence=` specially, so a
  failed-pragma record changes nothing programmatically.
- **S7** — none: no code was kept. The slice exists to record WHY the
  pool was not taken, so the next "research open is slow" hunch starts
  from the measured split instead of re-implementing it.

## 6. Non-goals

- **Merging the BFS per-hop statements** (`helpers/graph/query.py:4233-4250`,
  `:4271-4280`) — measured no-go: a trivial statement costs 0.28 ms on the
  wire (median of 30), so the merge is worth about 2 ms on an 8-hop path.
  `INSERT … RETURNING` does work over the wire on a temp table, but it
  returns rows where the code needs a two-number aggregate. The
  `shortest_path_bfs` leg's wall is harness and load; its budget was set to
  16.0 s on 2026-12-13 (`tests/run_perf_benchmarks.py:258-262`).
- **Typing `graph_analytics.value`** — no consumer aggregates it and the
  column is polymorphic by design (`core_periphery` stores JSON,
  `app.py:3835`). Trigger: the first aggregating consumer.
- **Rewriting the row shim** — superseded by S3; the map is already shared.
- **Serving PPR from `ppr_results`** — superseded by S2.
- **Aborting the build on an index failure** — rejected in S1.
- **Rebuilding the live cache to restore its indexes** — dropped
  2026-12-15: they were never missing (see the S1 interpretation).
- **Reconsidering the note-table HNSW index** — no production query routes
  through it (path-level `GROUP BY`, `helpers/graph/query.py:5483-5488`)
  and its recall is approximate (0.9930 mean, worst 6/10), at about 2.4 s
  per full build. Revisit when a direct top-k consumer appears, the
  trigger #556 already names.
- **Array-form IN at the four page-size fetches** — trigger: a ledger
  entry above 10 ms (`helpers/maintenance/rebuild_doc_search.py:1868`,
  `helpers/maintenance/rebuild_script_search.py:2565`,
  `helpers/maintenance/rebuild_memory_search.py:1815`,
  `helpers/misc/convo_query.py:280`).
- **`_collapsed_note_matrix`** — landed 2026-12-13, 0.99 s to 0.30 s
  (`helpers/graph/query.py:5792-5795`).
- **New Rust kernels or GPU work** — no hot leg is compute-bound; the PPR
  kernel is 37 ms of an 831 ms call.
- **N-ary hyperedge link prediction, temporal as-of algorithms, weighted
  centralities** — each needs a consumer or a dependency decision before
  code.

## Appendix — raw measurement log

Every run is transcribed in `bench_data/graph_hnsw_regression/verdicts.md`;
scripts in `probes/`, captured logs in `logs/`.

| Date | Run | Result | Artifact |
|---|---|---|---|
| 2026-12-15 | catalog over the quack wire | client `duckdb_indexes()` → `[]`, `duckdb_tables()` → 50; server-side → both indexes; record unrecorded | `probes/probe12_wire_catalog.py`, `logs/wire_catalog.txt` |
| 2026-12-15 | routed vs non-routable top-10, wire and file copy | wire: note 23.47 vs 57.70 ms, entity 23.62 vs 25.46 ms; file with `LOAD vss`: note 4.64 vs 35.15 ms; without vss every shape scans | `probes/probe13_wire_timing.py`, `logs/wire_timing.txt` |
| 2026-12-15 | retained snapshots | 2026-12-12 and 2026-12-13 copies both list both indexes; generation 1145758 | `probes/probe14_snapshot_indexes.py`, `logs/snapshot_indexes.txt` |
| 2026-12-15 | every writer lane replayed on a copy of the 2026-12-13 backup | checkpoint, patch ×2, stamp, the run's sequence, hyper-dirty patch, plain write: all kept both indexes and stamped `ok` | `probes/replay_writer_lanes.sh`, `probes/replay_step.py`, `logs/replay.log` |
| 2026-12-15 | in-place index build on a copy of the live store | 0.47 s + 2.39 s; 187.7 MB; persists on reopen | `probes/probe.py` |
| 2026-12-15 | top-10 latency, in place | note 2.90 vs 34.19 ms; entity 2.53 vs 4.12 ms | `probes/probe2.py` |
| 2026-12-15 | scratch rebuild without sidecar | 4.99 s; entity index only; note table empty; 71.1 MB | `logs/scratch_rebuild_no_sidecar.log` |
| 2026-12-15 | seven connection shapes | all kept both indexes | `probes/probe3.py` |
| 2026-12-15 | real CLI, fresh build then noop patch | 8.54 s both; 1.15 s both kept; 138.4 MB | `probes/repro.sh`, `logs/run1.log`, `logs/run2.log` |
| 2026-12-15 | real CLI, vector-dirty patch | 4.33 s, no fallback, both kept | `probes/probe8_dirty_patch.py` |
| 2026-12-15 | recall@10 vs exact, 200 queries | entity 1.0000; note 0.9930 | `probes/probe4_recall.py` |
| 2026-12-15 | PPR compute, split, profile | 901.1 / 784.7 / 970.2 ms; load 268–307 ms; solve 41–42 ms; kernel 37 ms of 831 ms | `probes/probe5_ppr_wire.py`, `probe6_ppr_split.py`, `logs/profile.txt` |
| 2026-12-15 | wire statement floor | 0.28 ms median | `probes/probe5_ppr_wire.py` |
| 2026-12-15 | row-wrap sites | cloud 470.1 ms; suggestions 1.4 ms; `_hyper_incidence` 9.9–21.7 ms (470.1 was already post-conversion — the sites were positional; see the next two rows) | `probes/probe9_wrap_sites.py`, `logs/wrap_sites.txt` |
| 2026-12-15 | row-wrap re-baselines, current tree | cloud 502.8 / 545.4 / 607.4 ms median (13.9 MB); suggestions 1.2–1.7 ms; `_hyper_incidence` 22.8–31.6 ms on 9.5–10.4k rows | `probes/probe9_wrap_sites.py`, `logs/wrap_sites2.txt` |
| 2026-12-15 | cloud cost split | edge fetch 168.0 + entity 19.1 + count 67.2 + build loop 175.6 + orjson dumps 33.5 ms; whole route 575.0 ms; 116,333 edges, 34,620 entities | `probes/probe17_s3_cloud_split.py`, `logs/s3_cloud_split.txt` |
| 2026-12-15 | extension loads on a fresh connection | `LOAD fts` 18.2 ms; `LOAD vss` 55.3 ms | `probes/probe10_vss_load.py`, `logs/vss_load.txt` |
| 2026-12-15 | cosine scalars without vss, fresh process | resolve; vss `loaded = False` before and after; `internal: True` | `probes/probe11_vss_autoload.py`, `logs/vss_autoload.txt` |
