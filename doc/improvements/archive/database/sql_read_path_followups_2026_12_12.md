---
title: "Read-path follow-ups: array-form id fetch, digest-only layout warm path, orjson cloud body, memoized headers"
status: executed
filed: "2026-12-12"
executed: "2026-12-12"
completed_md: "619"
area: "database read paths (app.py routes, FTS search lanes, helpers/graph, gate instrumentation)"
slices:
  - id: S1
    title: "Array-form id fetch in the note-search lane, then the four sibling lanes"
    status: executed
    executed: "2026-12-12"
  - id: S2
    title: "Digest-only warm path for the positions sidecar"
    status: executed
    executed: "2026-12-12"
  - id: S3
    title: "orjson body for the cloud route"
    status: executed
    executed: "2026-12-12"
  - id: S4
    title: "One research connection per request"
    status: executed
    executed: "2026-12-12"
  - id: S5
    title: "Memoize link suggestions"
    status: executed
    executed: "2026-12-12"
  - id: S6
    title: "Memoize the stats header"
    status: executed
    executed: "2026-12-12"
  - id: S7
    title: "Integrity-leg leftovers: grouped expected-count, raw-tuple fetches"
    status: executed
    executed: "2026-12-12"
  - id: S8
    title: "Close the statement-ledger blind spot"
    status: executed
    executed: "2026-12-12"
  - id: S9
    title: "Integrity report retention"
    status: executed
    executed: "2026-12-12"
  - id: S10
    title: "Re-tighten perf budgets"
    status: executed
    executed: "2026-12-12"
  - id: S11
    title: "derive_insights row-wrap and frontmatter-parse leftovers"
    status: executed
    executed: "2026-12-12"
  - id: S12
    title: "Bookkeeping: DDL listings, README guard, archived Rec column, probe params"
    status: executed
    executed: "2026-12-12"
---

# Read-path follow-ups: array-form id fetch, digest-only layout warm path, orjson cloud body, memoized headers

**Date:** hunted 2026-12-12, filed 2026-12-12, executed 2026-12-12 · **Status:**
EXECUTED (all twelve slices; S10 in part — completed.md #619) ·
**Area:** app.py routes, the FTS search lanes, helpers/graph layout and
suggestions, gate instrumentation ·
**Follows:** the SQL / DuckDB read-path items arc, archived the same day
(completed.md #618)

## 1. Motivation

Operator ask, 2026-12-12, with the read-path arc (completed.md #618) archived:
"what else can we improve upon over this". Method: re-measure the
application's route walls after the arc (31 routes, the hunt's own probe
script), take a per-route statement ledger that also sees the quack wire,
profile the slow routes without a filter, and A/B every proposed fix
in-process (probe-process monkeypatch or source rewrite — no tracked file
was touched). Every number below is measured on this box (i5-6500, 4
threads, DuckDB 2.0.1). The box was shared: load1 2.9–10.6 across the
session, so interleaved A/Bs are the evidence and absolute walls are
indicative.

| surface | today, ms | after (measured A/B unless marked est.) | slice |
|---|---|---|---|
| `/api/search`, hybrid on | 1,717.6 | 444.9 | S1 |
| `/api/search`, hybrid off | 1,405.2 | 283.0 | S1 |
| positions warm path (helper) | 554.9 | 166.1 | S2 |
| cloud body serialization | 145.5 | 19.1 | S3 |
| research opens per request, neighbors / events | 77.7 / 77.6 | ≈ 26 (est.) | S4 |
| `/api/graph/suggestions` | 579.1 | 2.2 | S5 |
| `/api/graph/stats`, warm | 170.9 | 58.9 | S6 |
| integrity leg, 11 lookups + seven wide fetches | 524.5 | ≈ 180 (est.) | S7 |
| derive_insights, six wide fetches | 363.7 | ≈ 190 (est. from the profiled A/B) | S11 |

### 1.1 Three corrections to the arc's own record

1. **`/api/search` is SQL, not the embedder.** The archived proposal
   attributes this route to "embedder inference, not SQL" (its §2.2).
   Measured: the hybrid fusion step is 125 ms of a 1.3–1.5 s route; one
   wide-row fetch by placeholder IN-list is 1,169 ms (§2.3).
2. **The IN-list law needs a width term.** "~20 µs per element" is the
   NARROW-row constant. Cost is k × one scan of the projected row WIDTH —
   about 1.1 ms per element on the note-search content+embedding rows
   (§2.3). The arc's "big-list sites measured small at runtime" held
   because its ledger-visible sites were narrow.
3. **Two acceptance targets did not land.** Positions is 636–686 ms warm
   against the arc's "~250 ms" (§2.4). Stats reads 1.80 s cold in a fresh
   process (load 10.6) against "0.19–0.37 s", and its warm wall is the
   per-request header (§2.7). The stats cold figure needs a quiet-box
   re-measure before it is called either way.

## 2. Evidence (measured 2026-12-12, this box)

### 2.1 Summary and recommendations

| id | finding | measured | fix | recommendation |
|---|---|---|---|---|
| F1 | note-search fetches 1,024 wide rows through a placeholder IN-list | 1,405 → 283 ms (5.0×), parity 10/10 | one statement + pins; four sibling lanes | GO, first |
| F2 | positions warm path builds and discards the full edge list | 554.9 → 166.1 ms (3.3×) | reorder two calls | GO |
| F3 | the 13.9 MB cloud body is serialized by stdlib json | 145.5 → 19.1 ms (7.6×), round-trip equal | one route's return | GO |
| F4 | five routes open the research store 2–3× per request | 52–78 ms per request | request-scoped connection | GO |
| F5 | suggestions recompute a generation-pure result per request | 579 ms warm | TTL memo + invalidation | GO (operator call on TTL) |
| F6 | the stats header's seven statements run per request | 171 ms warm, 146 ms of it SQL | same memo | GO, after F4 |
| F7 | integrity and derive_insights still pay the row-shim tax and the lookup loop | lookups 193 ms, wrap ≈ 134 ms, fetch 364 ms | raw tuples + one grouped COUNT | GO |
| F8 | the gate's statement ledger is blind to raw connections | search reads as 0 statements | hook the raw surfaces | GO (instrumentation) |
| F9 | integrity report retention is manual-only | 73.6 MB, 115 runs, 1.19 s per parse | auto-rotate trigger | GO |
| F10 | perf budgets sit at pre-arc values | integrity 12.0 s, stats route 7.5 s | budget edits | GO (partial: 9.0 / 6.5) |
| F11 | derive_insights runs at 89 % of its budget | 10.64 s of 12.0 s | raw tuples, parse memo | GO (taken) |
| F12 | bookkeeping left by the arc | see §2.9 | four small edits | GO |
| F13 | cloud payload shape (columnar / interned) | −40 % / −78 % bytes | cross-layer contract | DEFER |

### 2.2 Route walls after the arc

Warm medians. "pre" is the hunt's sweep of 2026-12-11 (load 2.96–6.27),
"post" this sweep (load 9.6–10.6), "ledger pass" a second measurement at
load 4.7 (median of 3). The full 31-route table with cold values is
Appendix B.1.

| route | pre | post | ledger pass | verdict |
|---|---|---|---|---|
| `/api/graph/suggestions` | 737.3 | 2,518.5 (min 510.5) | 579.1 | load-sensitive; untouched |
| `/api/search` | 1,632.4 | 1,570.7 | 1,218.7 | untouched by the arc → F1 |
| `/api/graph/cloud` | 935.3 | 805.2 | 646.1 | I6 landed, 1.2–1.5× |
| `/api/graph/positions` | 747.3 | 681.2 | 635.8 | I5 landed, target missed → F2 |
| `/api/graph/neighbors/HDFC Bank` | 214.3 | 428.0 (min 200.9) | 187.7 | load-sensitive; 3 opens → F4 |
| `/api/graph/stats` | 119.3 | 184.1 | 170.9 | header per request → F6 |
| `/api/analytics/coverage` | 202.5 | 160.1 | 149.2 | — |
| `/api/graph/peers/CEAT` | 140.1 | 146.2 | 123.9 | 2 opens → F4 |
| `/api/sectors` | 136.3 | 142.9 | 117.3 | 2 opens → F4 |
| `/api/events/Reliance Industries` | 126.5 | 105.1 | 109.2 | 3 opens → F4 |
| `/api/graph/edges-by-year` | 355.7 | 91.3 | 53.9 | I7 landed, 3.9× |
| `/api/graph/co-mentions` | 320.6 | 65.8 | 55.6 | I7 landed, 4.9× |
| `/api/graph/bridges` | 322.2 | 61.3 | 54.7 | I7 landed, 5.3× |

The arc's kept-connection win reproduces (bridges, co-mentions,
edges-by-year). Suggestions and neighbors look slower in the post sweep
but read 579 ms and 188 ms in the quieter ledger pass — their medians
move with load (link prediction and the incidence queries are
multithreaded), so no regression is claimed. The stats warm wall (119.3 →
171–184 ms) is likewise within what load alone can explain; either way the
whole warm wall is the per-request header, which F6 removes.

Seven of the 31 probed routes answered 400 (shortest ×2, metrics ×2,
personalized-pagerank, edition_companies, resolve) — those rows time the
error path, not the handler (S12).

### 2.3 F1 — `/api/search`: one wide fetch is the route

The route is 1,218.7 ms warm in the ledger pass and 1,484–1,571 ms under
load. Step split on a kept raw read-only connection to the note-search
sidecar (median of 5, load 9.1):

| step | ms |
|---|---|
| open + INSTALL/LOAD fts | 27.9 |
| top-k match rows, limit 1,024 | 24.8 |
| match count | 19.1 |
| wide fetch of 1,024 ids — placeholder IN-list (current) | 1,169.4 |
| the same fetch — array form | 41.5 |
| dedupe loop + 896 snippets (the route returns 5 rows) | 28.6 |
| hybrid fusion | 125.4 |
| phase-2 wide fetch for the 5 returned ids | 1.6 |

The fetch is one statement. Its call site, with the function's
definition:

- `search_notes_duckdb` (`helpers/misc/note_query.py:172`)
- call site `helpers/misc/note_query.py:237`

**Mechanism** (EXPLAIN ANALYZE, 4 threads). With placeholders the plan is
Projection → Filter on the IN predicate → Table Scan: the filter sits
above the scan, so every one of the 1,024 comparisons materializes the
projected row. Total Time 1.37 s. With the array form it is a Hash Join
SEMI (id = #0) between a sequential scan and an UNNEST projection: Total
Time 0.163 s, Data Read 7.6 MB. The sidecar has no indexes
(`duckdb_indexes()` is empty), 19,417 rows, average content 1,489 chars
and a 2,048-byte embedding BLOB per row.

**List-size sweep** (median of 3, ms; id+content / no-content, each as
placeholders / array):

| ids | wide, placeholders | wide, array | narrow, placeholders | narrow, array |
|---|---|---|---|---|
| 10 | 1.8 | 1.3 | 1.1 | 1.7 |
| 100 | 172.1 | 37.3 | 3.0 | 3.4 |
| 250 | 339.6 | 28.2 | 5.2 | 1.9 |
| 500 | 555.3 | 38.5 | 16.1 | 4.3 |
| 1,024 | 1,105.2 | 33.1 | 19.5 | 4.6 |

Baselines: a full scan of id+content limited to 1,024 rows is 5.0 ms, so
the placeholder form costs about one such scan PER ELEMENT on wide rows
(1,105 / 1,024 ≈ 1.1 ms) and 0.02 ms per element on narrow ones. The
array form is flat at 28–39 ms.

**A/B.** The function was recompiled from its own source with ONLY the
fetch statement changed to `IN (SELECT unnest(?::BIGINT[]))` (six
repetitions per arm):

| query | matches | hybrid | top hit | identical |
|---|---|---|---|---|
| promoter holding | 1,186 | on | Sakam_Trading | yes |
| promoter holding | 1,186 | off | Spencers_Retail | yes |
| sbi quarterly results | 677 | on | The_Chatter/SBI_Delhivery_Titan | yes |
| sbi quarterly results | 677 | off | same file | yes |
| reliance jio | 274 | on | Companies/Energy/Reliance_Industries | yes |
| reliance jio | 274 | off | Companies/Technology/Just_Dial | yes |
| bank npa ratio | 876 | on | Sectors/Banking | yes |
| bank npa ratio | 876 | off | Companies/Banking/Central_Bank_of_India | yes |
| sectors | 857 | on | Sectors/Metals | yes |
| sectors | 857 | off | Sectors/Banking | yes |

Hybrid on: 1,717.6 → 444.9 ms (3.9×). Hybrid off: 1,405.2 → 283.0 ms
(5.0×). Contract rows and the total count are identical in all ten
comparisons. At route level (connection-proxy arm) the wall went
1,483.9 → 282.5 ms.

**Same shape elsewhere.** The four sibling FTS lanes fetch their page the
same way (id list in placeholders, content in the projection):

- call site `helpers/maintenance/rebuild_doc_search.py:1869` (content, embedding)
- call site `helpers/maintenance/rebuild_script_search.py:2564` (content)
- call site `helpers/maintenance/rebuild_memory_search.py:1814` (content)
- call site `helpers/maintenance/rebuild_git_search.py:1768` (files, content)

Their k is the page size, not 1,024, so the win is unmeasured — the
perf-leg medians are doc 0.38 s, script 0.49 s, memory 1.49 s. Other
wide-projection candidates from the hunt's static census (heuristic,
unmeasured): three note-embedding fetches and two company-embedding
queries in the graph query module, one metric-value fetch in
derive_insights (3 × 13 ms in the hunt's ledger), one row-count-plus-size
probe. Appendix B.12 lists them with call sites.

**S1 executed 2026-12-12.** The note-search lane fetch is the array form
(`helpers/misc/note_query.py`, `WHERE id IN (SELECT unnest(?::BIGINT[]))`,
single list parameter); parity pinned in `tests/test_note_query_duckdb.py`
(`TestS1ArrayFetchParity`: contract rows + total count equal to a
source-level placeholder-form recompilation, three queries, hybrid on and
off; statement shape — one array-form fetch, one list parameter, no
comma-placeholder IN). Suites: test_note_query_duckdb 20/20,
test_api_search + test_rank_fusion + test_note_query +
test_shared_query_vector 74/74. The A/B of record stays source-level
recompilation (a connection proxy degrades the hybrid cosine leg
silently).

Sibling lanes — measured at real page sizes 5 / 20 and at the topk worst
case, median of 5 interleaved reps on the live stores, parity (sorted
rows) true on every arm. At the REAL page sizes (the lanes fetch
`limit` ≤ 25 — doc/script/git entry points default 25, memory 5, callers
5–25) the array form is NOT adopted: 0.9–1.1× everywhere. The k-linear
cliff only exists for large-limit callers, measured here for the record:

| lane | k at topk cap | placeholder ms | array ms | × |
|---|---|---|---|---|
| doc (`embed cache`) | 1,024 | 30.9 | 11.7 | 2.6 |
| script (`IN-list`) | 124 | 4.9 | 3.2 | 1.5 |
| memory (`stg refresh scope`) | 204 | 413.9 | 12.6 | 32.8 |
| git (`bili namespace routing`) | 404 | 8,238.0 | 92.3 | 89.3 |

Row widths dominate: git rows carry diff text (~44–61 k chars/row), so
the placeholder scan re-reads ~26 MB per page at k=404. If a future
caller raises a lane's limit, the array form is the first edit; the four
sites stay placeholder-form today per the design criterion (adopt only
where the real-page-size A/B shows ≥ 2×). Probe:
`bench_data/sql_read_path_2026_12/post_arc/s1_siblings.{py,log}`.

### 2.4 F2 — positions: the warm path builds the edge list and throws it away

`load_or_compute_positions` (`helpers/graph/layout.py:429`) calls
`edge_set_hash` (`helpers/graph/layout.py:136`) before it reads the
sidecar. That helper returns the digest plus the incident list and the
edge list; on a warm sidecar only the digest is compared and the two
lists are dropped. Measured (two repetitions):

| step | ms |
|---|---|
| research open + close | 29.4 / 26.8 |
| edge rows (`edge_rows`, `helpers/graph/edge_projection.py:51`) | 115.8 / 102.0 |
| digest only (`edge_set_digest`, `helpers/graph/layout.py:185`) | 158.1 / 120.9 |
| digest + two Python sorts over 116,308 rows (`edge_set_hash`) | 536.7 / 451.2 |
| route, warm, as is | 642.1 / 618.9 |
| route helper with a digest-only warm path | 166.1 / 150.4 |

The sidecar (1,246,905 bytes) reads and parses in 14.2 ms. The digest-only
arm returned the same digest with the sidecar untouched. Reordering takes
the warm route to about 250 ms — the target the arc set and missed.

**S2 executed 2026-12-12.** The warm path now gates on
`edge_set_digest(conn)` alone (`helpers/graph/layout.py`, the
`load_or_compute_positions` warm check); `edge_set_hash`'s
incident/edge build runs only on the compute branch, and the
Python-fallback branch (SQLite fixtures: no `sha256`/`chr`) keeps its
`edge_set_hash` check since it needs the rows anyway. Verified on the
live store (33,587 nodes / 116,308 edges, sidecar copy, read-only conn):
warm replay median 157.9 ms (runs 242/209/150/158/155), `recomputed=False`
— the probe's 166 ms estimate holds, ~3.5× off the old 554.9 ms warm call.
Pins: `tests/test_graph_layout.py::TestS2DigestOnlyWarmPath` — a DuckDB
store through a statement-recording proxy asserts the warm replay executes
the digest CTE and ZERO `SELECT source, target, ...` (edge_rows) scans,
with payload parity against the compute pass; the SQLite fallback stays
covered by the existing hash-gate tests. Suites: test_graph_layout 13/13,
test_graph_scale_watch 33/33.

### 2.5 F3 — cloud: the body is serialized by stdlib json

`api_graph_cloud` (`app.py:3754`) returns 33,587 nodes, 116,308 edges and
23 relationship types through `jsonify`. Flask's default provider is
stdlib json with sorted keys and ASCII escaping. The route is 646.1 ms
in the ledger pass (805.2 under load); its four statements are 125.8 ms.

| encoding | ms | bytes |
|---|---|---|
| as served (stdlib, sorted keys) | 145.5 / 144.5 | 13,892,427 |
| orjson, sorted keys | 19.1 / 18.7 | 13,879,727 |
| orjson, columnar nodes and edges | 14.4 | 8,306,067 |
| orjson, interned index pairs | 7.0 | 3,112,081 |
| gzip -6 of the served body | 527 | 1,571,721 |
| gzip -6 of columnar | 385 | 1,139,095 |
| gzip -6 of interned | 285 | 681,322 |
| parse of the served body (orjson) | 123.3 | — |
| Python build replay (two list-of-dict passes + sort) | 126.8 | — |

Serialization is 18–23 % of the route wall and orjson is 7.6× — both bars
of the standing orjson criterion (parse or dump share ≥ ~20 % AND ≥ 2×
on the real corpus; the arc that set it kept dumps on stdlib). The
orjson body parses back equal to the served one, with the same key order;
it is 12,700 bytes shorter because orjson writes no space after the
separators. The two shape variants are DEFERRED: they change the payload
contract for every consumer.

**S3 executed 2026-12-12.** The route tail returns
`app.response_class(jsonio.dumps_bytes(payload, sort_keys=True),
mimetype="application/json")` — the app's ONLY orjson dumps site (the
`jsonio` import comment in `app.py:15` names the exception; every other
dumps stays stdlib per db_scaling_tuning §6.3). Non-ASCII handling
differs (orjson emits raw UTF-8, Flask escapes \uXXXX) — parsed-equal,
12.7 kB shorter, per the deferred-byte-identity note above. Pin:
`tests/test_api_graph_unit.py::TestGraphCloud::test_s3_orjson_body_contract`
— content type `application/json`, keys sorted at every nesting level
(object_pairs_hook), deep-equal to the stdlib canonical form of the same
payload, and no exotic types orjson would coerce differently. Suites:
the 8 GraphCloud tests pass, ruff clean on `app.py` +
`tests/test_api_graph_unit.py`. Acceptance item 3 (≥ 100 ms warm off the
served route) is evidenced by the serialization delta (145.5 → 19.1 ms,
126 ms) — the served-route re-baseline rides the S10 quiet-gate pass.

### 2.6 F4 — research connection churn per request

Ledger pass (median of 3, load 4.7). One research open costs 26–28 ms.

| route | opens | open ms | wall ms | share |
|---|---|---|---|---|
| `/api/graph/neighbors/HDFC Bank` | 3 | 77.7 | 187.7 | 41 % |
| `/api/events/Reliance Industries` | 3 | 77.6 | 109.2 | 71 % |
| `/api/graph/hyper/neighbors/Reliance Industries` | 2 | 53.9 | 103.6 | 52 % |
| `/api/graph/peers/CEAT` | 2 | 55.9 | 123.9 | 45 % |
| `/api/sectors` | 2 | 51.7 | 117.3 | 44 % |
| `/api/graph/stats` | 1 | 27.2 | 170.9 | 16 % |
| `/api/graph/suggestions` | 1 | 37.7 | 579.1 | 7 % |
| `/api/graph/positions` | 1 | 27.3 | 635.8 | 4 % |
| `/api/graph/cloud` | 1 | 28.0 | 646.1 | 4 % |
| `/api/search` | 1 | 18.0 | 1,218.7 | 1 % |
| `/api/analytics/coverage` | 1 (raw, in-memory) | 15.1 | 149.2 | 10 % |

Two helpers open their own store connection: `_entity_file_path`
(`app.py:2269`) and `_resolve_entity_or_404` (`app.py:627`). The
neighbors route resolves the entity, looks up its file path, then opens
its own — three opens for one request.

**S4 executed 2026-12-12.** `get_db_connection` (`app.py:82`) now leases
one research connection per request onto `flask.g` (`_research_con`);
helpers in the same request share it. `_release_research_conn`
(`app.py:117`) closes only when the caller owns the connection (outside a
request context); inside one it is a no-op and the new
`@app.teardown_request` hook `_close_request_research_connection`
(`app.py:2246` region) closes the lease exactly once, swallowing close
errors so teardown never raises. All 26 funnel-sourced close sites were
converted to the release helper — attribution is "the most recent
funnel-sourced open of that variable", so one open can own two closes
(the 404 early-return and the happy path in `api_entity_detail`), and
the three non-funnel sites keep their own `conn.close()`: the DuckDB
sidecar (`app.py:1213`), the doc DB (`:1748`) and the script DB
(`:1897`). Five cursor-style handlers that never closed their
connection (`api_entities` `:691`, legacy search `:1246`, `api_sectors`
`:2040`, `api_graph_stats` `:3105`, metrics `:4006`) are now
teardown-closed under the lease — a leak fix, not a read-semantics
change. Wall re-baseline rides the S10 quiet gate.

Counting-funnel probe (live store, real app test_client; `s4_pre.json`
vs `s4_post.json`): opens per request 4→2 on neighbors, 3→1 on events,
2→1 on hyper/neighbors, 2→1 on peers, 2→1 on sectors — and every body
byte-equal pre/post (sha1s in the JSONs). Neighbors' remaining second
open is the graph-cache staleness probe
(`helpers/graph/query.py:1092` → `research_store_connect` →
`connect_funnel`), a process-lifetime one-shot fired on the first
graph-cache open, not per-request churn. Pins: `tests/test_api_graph_unit.py`
`TestS4ResearchConnLease` (bespoke fixture — `unit_client` replaces
`get_db_connection` wholesale and cannot exercise the g-lease; the pin
patches the call-time funnel import instead and classifies opens by the
immediate caller frame, with the staleness probe counted as a separate
class so leak assertions never net the two): exactly one lease per
request on five routes, and 200 requests → 200 leases, 200 teardown
closes. Suites: `test_api_graph_unit` 117 passed, `test_api_flask_integration`
+ `test_integration_ts_contract` 94 passed.

### 2.7 F5 and F6 — generation-pure headers recomputed per request

**Suggestions** (579.1 ms warm, min 533.4): nine wire statements are
248.9 ms, the research open 37.7 ms, and the rest is Python — under the
profiler the link-prediction call is 0.408 s and the existing-edge-pair
fetch 0.369 s. `suggest_relations`
(`helpers/graph/suggest_relations.py:235`) is a pure function of the
graph and four request parameters.

**Stats** (170.9 ms warm): open 27.2 ms, seven statements 118.6 ms, two
wire statements 11.2 ms. The statements are the edge-type counts over the
edge union (77.1 ms), a health CTE (25.5 ms), three table-existence
probes (11.4 ms), entity counts (2.8 ms) and sector sizes (1.7 ms). None
sector sizes (1.7 ms). None of it depends on the request.

**S5 and S6 executed 2026-12-12.** One mechanism for both headers
(`app.py:295`–`330`): the payload is memoised on the store's generation
stamp plus the request parameters, with a 60 s TTL as the staleness
backstop and a 16-entry cap so a parameter sweep cannot trade CPU for
memory; the graph-connection reset clears both. Measured after the
edit with the hunt's own probe, median of 5 warm calls, load 3.3 on 4
cores: suggestions 579.1 → 2.2 ms, stats 170.9 → 58.9 ms (51.4 ms
min). Both beat the estimate. The first call after a generation change
still pays the full cost (2,744.8 ms and 1,263.7 ms cold here).

### 2.8 F7 — the row-shim tax is still on the two big legs

**S7 executed 2026-12-12.** Two edits. (1) `positional_rows` added to
`helpers/core/db_engine.py` (`fetchall_tuples` when the handle offers it,
plain `fetchall` on the sqlite path — sqlite cursors are already tuples),
with `fetchall_tuples` added to the `_DuckDBConnCursor` shim so cursor-based
callers opt out of the wrap too. Seven sites converted:
`database_integrity_check.py` get_all_entities / check_normalization /
check_duplicate_tickers / check_fuzzy_duplicate_names / `_query` /
check_integrity's two homing sets, and `helpers/graph/derive_indices.py`
plan_close. (2) `_expected_edge_counts` — one `GROUP BY` for plain
edge_types plus one query per DISTINCT (src,dst) kind pair replaces the
eleven per-type lookups; the reconcile loop reads
`expected_edge_counts.get(etype, 0)` (zero-count etypes are absent from
the GROUP BY, matching a COUNT of 0). Parity on a copy of the live store
(`/mnt/data/tmp/sql_followup/s7_parity.py`, pre/post JSONs `s7_parity_pre.json` /
`s7_parity_post.json`): `check_integrity` report content EQUAL (only
`elapsed_s`/`ended`/`timestamp` run metadata differ); check_normalization,
check_duplicate_tickers, check_fuzzy_duplicate_names, `_reconcile_cache`,
get_all_entities, `_query_rows` and the per-type expectation map all
byte-equal. Batched map == per-type map on the live store and on the
unit fixture (new pins `TestS7ExpectedEdgeCounts` in
tests/test_database_integrity_check.py). Timings on the second (warm
page-cache) run, so deltas are upper bounds: check_integrity 10.0 →
4.4 s, check_normalization 0.31 → 0.19, check_duplicate_tickers
0.046 → 0.023, check_fuzzy 0.48 → 0.35, get_all_entities 0.13 → 0.07.
Test fakes updated: `_FakeSqliteCon._R` in tests/test_validators.py
gained `fetchall` (sqlite3 cursor contract) and a `GROUP BY`-guard
returning no rows; suites test_validators + test_database_integrity_check
(109+2) + test_derive_indices + test_swap_fk_integrity +
test_sidecar_temporal_integrity = 223 passed. The full-check parity on
the LIVE store is re-evidenced by the next gate run (the checker never
runs outside the gate).

### 2.8 F7 — the row-shim tax is still on the two big legs (hunt, pre-S7)

The hunt's leg ledgers (2026-12-11). The prune-audit loop (281 lookups,
1,068 ms) is gone since I2; what remains:

**integrity leg** (wall 6.144 s, ledger 2.711 s):

| ledger row (call site) | n | exec ms | fetch ms | rows | disposition |
|---|---|---|---|---|---|
| `helpers/misc/database_integrity_check.py:2676:_expected_edge_count` | 11 | 193.4 | 0.5 | 11 | one grouped COUNT (S7) |
| `helpers/misc/database_integrity_check.py:387:get_all_entities` | 1 | 31.8 | 77.9 | 34,618 | raw tuples (S7) |
| `helpers/misc/database_integrity_check.py:520:one` | 1 | 77.6 | 0.1 | 1 | compute-bound, left |
| `helpers/misc/database_integrity_check.py:1436:check_normalization` | 1 | 1.2 | 68.9 | 34,618 | raw tuples (S7) |
| `helpers/graph/derive_indices.py:243:plan_close` | 1 | 14.3 | 43.9 | 6,661 | raw tuples (S7) |
| `helpers/misc/database_integrity_check.py:1123:check_company_metrics` | 1 | 58.0 | 0.0 | 1 | compute-bound, left |
| `helpers/misc/database_integrity_check.py:2899:check_integrity` | 1 | 12.6 | 42.9 | 33,581 | raw tuples (S7) |
| `helpers/misc/database_integrity_check.py:1202:check_orphan_companies` | 1 | 45.8 | 0.0 | 1 | compute-bound, left |
| `helpers/misc/database_integrity_check.py:2831:_query` | 1 | 1.1 | 39.5 | 34,618 | raw tuples (S7) |
| `helpers/misc/database_integrity_check.py:977:check_orphan_spine_refs` | 1 | 39.3 | 0.0 | 1 | compute-bound, left |
| `helpers/misc/database_integrity_check.py:1806:check_fuzzy_duplicate_names` | 1 | 1.4 | 34.1 | 32,035 | raw tuples (S7) |
| `helpers/misc/database_integrity_check.py:1490:check_duplicate_tickers` | 1 | 6.0 | 23.9 | 10,562 | raw tuples (S7) |

The seven raw-tuple sites fetch 186,693 rows in 331.1 ms; at the hunt's
measured wrap tax (1.63 vs 0.86 µs per row) that is about 134 ms to
recover. The eleven expected-count lookups are 17.6 ms each.

**derive_insights leg** (wall 10.640 s, ledger 0.461 s — 79 % of its SQL
time is fetch):

| ledger row (call site) | n | exec ms | fetch ms | rows |
|---|---|---|---|---|
| `helpers/core/stable_write.py:54:_plan` | 1 | 4.8 | 87.5 | 9,250 |
| `helpers/graph/derive_insights.py:3343:_metrics_from_db` | 2 | 29.3 | 61.4 | 35,814 |
| `helpers/graph/derive_insights.py:3448:_build_resolver_map` | 1 | 4.2 | 73.5 | 32,035 |
| `helpers/graph/derive_insights.py:2983:_display_names` | 1 | 1.1 | 63.1 | 34,618 |
| `helpers/graph/derive_insights.py:3070:_peers_from_db` | 1 | 4.8 | 46.0 | 14,616 |
| `helpers/graph/derive_insights.py:2526:_paths_by_entity` | 3 | 39.6 | 6.2 | 2,976 |
| `helpers/graph/derive_insights.py:4531:_cli` | 1 | 1.8 | 1.1 | 1,075 |

Under the profiler the row accessor is called 703,261 times for 0.61 s
of its own time, and per-file frontmatter parsing runs 3,115 times for
1.44 s cumulative. The leg sits at 89 % of its 12.0 s budget, so this is
headroom, not only speed.

### 2.9 F8–F13 — instrumentation, budgets, bookkeeping

**F8 — the ledger cannot see most of the app.** The gate's statement
ledger hooks the funnel cursor only. In the per-route ledger pass
`/api/search` shows zero funnel statements for a route that is 94 %
removable SQL; suggestions' 249 ms of wire statements are invisible to
the funnel hook; in the hunt's 15-leg sweep nine of the fourteen legs
that ran read 0 statements. A zero means NOT INSTRUMENTED. The probe's
hook (hooking the raw connection's execute and fetch plus
`WireConnection.execute` (`helpers/core/duckdb_shared.py:506`)) is the
prototype — script kept in Appendix A.

**S8 executed 2026-12-12.** The hunt's bench-side prototype now lives in
the repo as `helpers/misc/sql_ledger.py` (driver: `python -m
helpers.misc.sql_ledger <script.py> [args...]`; JSON to
`$SQL_LEDGER_OUT` with the contract `{wall_s, stmts, opens,
instrumented}`). Hooked surfaces: the funnel classes
(`_DuckDBConn.execute`/`executemany` + the cursor's fetch methods, with
fetch walls attributed back to their statement),
`duckdb_shared.WireConnection.execute` (the quack wire — the surface
this finding was about), and `sqlite3.connect` (opens plus a delegate
recorder over the returned connection). Two deliberate non-hooks, each
learned from a failing test: a recorder under `duckdb.connect` would
record every funnel statement twice (the funnel proxy IS the raw
connection surface), and `WireConnection.executemany` already loops
`self.execute` (hooking both double-counts). The reporting rule is
enforced in code: `report_line()` returns `NOT INSTRUMENTED` when no
statement was recorded, and `dump()` prints that label instead of a
zero-count line. `install()` is idempotent; `uninstall()` restores every
surface. Pins: tests/test_sql_ledger.py, 12 tests (funnel statement +
fetch attribution, wire execute, sqlite recorder, opens, the
NOT-INSTRUMENTED rule both ways, JSON contract, idempotent install).
Smoke: `s8_smoke.py` under `post_arc/` records 3 sqlite statements.
Scope note: this lands the ledger; wiring it into the perf gate's per-leg
subprocesses (`tests/run_perf_benchmarks.py`, `_LEG_ENV`) is not done —
no gate leg prints a statement count today, so there was no 0 to replace.
Trigger: the first leg that needs one.

**F9 — integrity report retention.** `outputs/database_integrity_report.md`
is 73,621,471 bytes over 115 runs; parsing it costs a median 1.19 s
(1.19 / 1.35 / 1.17) per gate_query call. Rotation exists but is
manual-only (precedent: 97 runs / 31.5 MB archived, incremental refresh
1.29 → 0.65 s).

**S9 executed 2026-12-12.** `gate_query.auto_rotate()` in
`helpers/misc/gate_query.py` runs the existing rotate path
(`_rotation_plan` + `_apply_rotation`: archive, truncate, rebase the live
offsets) with its own runaway policy — `AUTO_ROTATE_MB = 32.0`,
`AUTO_KEEP_RUNS = 30`, ceiling overridable by `GATE_QUERY_AUTO_ROTATE_MB`
— above the manual 8 MB policy, so ordinary rotation stays a deliberate
`gate_query rotate --apply`. It fires from exactly one place: the APPLY
branch of `gate_query refresh` (`make gate-fresh APPLY=1`, main-tree
guarded). It never fires on a query, on `--check`, or on the
auto-refresh-before-verb path. Two guards: `GATE_QUERY_NO_AUTO_ROTATE=1`
disables it, and a live gate lane (`.gate_active` heartbeat + pid
liveness, the perf runner's rule) defers it with a printed
`auto-rotate skipped: gate lane … active` line, because an in-place
rewrite under a lane mid-append would lose that lane's tail. Pins in
tests/test_gate_query.py (6): below-ceiling no-op, the full
past-ceiling rotation (30 live / 10 archived, offsets in bounds, the
following refresh re-parses 0 runs), never on `--check`, env off, live
lane skipped, stale heartbeat ignored. Applied on the live index:
`database_integrity_report.md` 73,621,471 → 19,659,821 bytes, first 85
runs archived to
`outputs/archives/database_integrity_report/database_integrity_report.20261130T181406.zst`
(812,415 bytes); archive + tail = 73,621,471 bytes (lossless), tail
begins on a block head, 30 live runs with offsets in bounds, index
533 runs for that report (503 archived, 30 live). Gate-query wall was
0.36–0.43 s before and 0.33–0.36 s after — the 1.19 s in this finding
was a cold-parse number, so the win is cold/first-call parse cost and
73 MB of per-call I/O, not the warm wall. Other reports are under the
ceiling (largest: ticker_hygiene 11.8 MB).

**S12 executed 2026-12-12**, item by item, with two deviations
recorded rather than papered over.

- *Schema dump* — `make schema-dump`: `schema/duckdb/graph.sql` gains
  the `v_id_registry` line from #617; `schema_dump.py --check` rc=0
  (16 DBs match).
- *DDL listings* — `snapshots/parquet/_schema.sqlite.sql` (the
  maintained, tracked restore schema) gains `ge_source_idx`, DDL loads
  clean. DEVIATION: `findata/Misc/duckdb_research_swap_ddl_draft.sql`
  was NOT edited. Its own header says it is a 2026-11-17 generated
  snapshot of a sqlite_master that no longer exists ("DRAFT … NOT
  LIVE"), and it sits in the writer-owned vault; hand-editing a dated
  generated artifact would misstate what it is a record of. The
  proposal's "both listings" premise was wrong about that file.
- *Maintenance index verdict* — measured, not assumed:
  `DBMaintainer.index_report` on a SQLite store built from the snapshot
  DDL flags `ge_source_idx ['source'] redundant_with
  sqlite_autoindex_graph_edges_1` (the UNIQUE(source, target, edge_type)
  prefix). The flag is REPORT-ONLY (an attribute annotation in the
  index report; no consumer drops or fails on it), and it only applies
  to SQLite stores — the live DuckDB store has no such unique index.
  So: not fatal, and expected.
- *README boundary guard* — `check_proposal_lifecycle` now returns an
  advisory list from a new `_check_readme_section_boundary`
  (`helpers/validators/static_checks.py`): an empty live list without
  its `*(none …)*` pointer, and an `*(archived …)*` bullet sitting
  among live bullets without the `## Archived proposals` heading. A
  lone retired entry stays accepted (house convention). 7 pins in
  tests/test_static_checks.py (five shapes + the live repo is clean);
  suite 148 passed.
- *Archived Rec column* —
  `doc/improvements/archive/database/sql_rust_duckdb_items_2026_12_11.md`
  rows I4, I6, I8, I9, I10 now read DONE with the mechanism, matching
  their entries.
- *Probe routes* — `post_arc/routes_wall_post.py`: all seven
  non-2xx routes now exercise their handlers (shortest takes `a`/`b`,
  edition_companies an `edition`, metrics the full metric name,
  personalized-pagerank `seed`, resolve a REGISTERED typed key —
  `INE883A01011`, MRF's ISIN; the hyper-edge route a real
  `coalition:…` label). The probe now takes `--out` and exits 1 when
  any route is non-2xx, so the next wrong param cannot publish
  silently. Rerun: 31/31 routes 200.
- *noqa drift* — `static_checks.py` had one misplaced `# noqa: C901`
  (on `_residue_findings_from_src`'s return-type line, inside the
  function body) and one stale one (`_dialect_findings_from_src`,
  under threshold). Both removed; `check_dead_c901_noqa` reports no
  misplaced or stale suppression repo-wide.

Two close-out items that the slices themselves surfaced:

- *Coverage ledger re-review.* The S3–S6 handler edits staled 92
  (route, attack-class) rows across 23 surfaces — 80 STALE, 92 HELPER
  CHANGED. Re-reviewed the four mechanisms as a delta (the request-scoped
  read-only lease and its teardown, the two generation-keyed memos, the
  orjson cloud body) per class and appended 92 amend rows
  (`doc/local/security/coverage_decisions.jsonl`, verdict clean, each
  note naming the delta it examined); `coverage_ledger.py apply --write`
  re-stamped the handler fingerprints and `seed` the helper closures
  (the documented post-re-review step — `apply` alone leaves HELPER
  CHANGED standing). Ledger check: rc=0, 39/39 routes. One reviewer
  caveat, recorded rather than hidden: these are delta reviews of a
  uniform mechanical edit, not 92 independent full reviews.
- *Ledger allowlist.* `helpers/misc/sql_ledger.py` references
  `sqlite3.connect` only to wrap it; added to the P0 sqlite-helper
  allowlist with that reason. `static_checks.py` rc=0.

The rerun also produced a post-arc route table (same probe, this box,
NOT a quiet-box claim): warm medians — personalized-pagerank 1,042 ms
(1,918 ms in the first, more loaded rerun), cloud 515 ms, search 301 ms, positions 276 ms, analytics
coverage 169 ms, neighbors 136 ms, stats 50.8 ms. One new observation
for the backlog: `/api/graph/personalized-pagerank` costs about 1.0 s
on EVERY warm call — it has no memo, unlike the headers S5/S6 covered.

**F10 — budgets.** integrity_check 12.0 s (the budget comment's quiet
samples are 4.15–5.03 s from BEFORE I2 removed about 1.05 s);
route_graph_stats 7.5 s (comment: 3.3–5.5 s; the route is now 0.2–1.8 s
cold); static_checks 14.0 s (leg 7.42 s); snapshot_check 6.0 s (quiet
2.92–3.28 s). Re-tighten after F7 and one quiet-box gate, never from
loaded-box numbers.

**S10 executed 2026-12-12, with one deviation.** No gate ran (operator
call: no full gates), so these are NOT the quiet-box gate samples the
design asked for. They are direct runs of the two legs on a box whose
load average other sessions held at 3.3–3.8 on 4 cores. A loaded-box
sample is slower than a quiet one, so ×2 of it errs loose — the
direction that cannot fail the gate.

- `integrity_check` 12.0 → 9.0 s. Five samples 3.71 / 3.33 / 4.88 /
  3.92 / 6.41 s; ×2 of the 3.92 s median is 7.8, ×2 of the 6.41 s
  outlier is 12.8. 9.0 is the arc's target and sits 1.4× above the
  worst sample; if the next gate trips it, that outlier is the reason.
- `route_graph_stats` 7.5 → 6.5 s, not the ~3 s the design projected.
  Five samples 2.88 / 2.58 / 3.22 / 3.11 / 3.05 s; ×2 of the 3.22 s
  max is 6.4. A 3 s budget needs a quiet sample near 1.5 s and none
  was taken — the route itself is fast (2.1–3.2 ms inside the
  harness); the outer wall is Flask boot plus the graph build.
  Moved to the deferred list below.
- `derive_insights` keeps 12.0 s.

**S11 executed 2026-12-12** (taken on the operator's call). (1) The six
wide fetch sites read raw tuples through `positional_rows`:
`_metrics_from_db`, `_build_resolver_map`, `_display_names`,
`_peers_from_db`, `_paths_by_entity` and the distinct-entity read in
`_cli`; consumers index by position. (2) `_load_frontmatter_path`
memoises the per-note parse by path, mtime and size; a hit also
requires the cached text to equal the note's text, so a write inside
one mtime tick cannot serve a pre-write parse. The returned dict is
shared, so `_splice_sources` copies before it assigns `sources[]`.

Measured: the dry-run run parses 2,976 times for 1,770 notes before
and 1,230 times after (1,746 memo hits); under cProfile the fetch
calls drop 0.448 → 0.236 s and the run 15.4 → 13.0 s, function calls
14.45 M → 10.46 M. Wall on the loaded box is 9.3–10.5 s both before
and after (three interleaved pairs, spread ±0.6 s): the ~1 s saving is
inside the noise there. The ≈ 180 ms fetch estimate in §1.1 is NOT
confirmed: the profiled fetch time fell 47 %, which scales to ≈ 190 ms
unprofiled, but the fetch was not isolated outside the profiler and no
wall claim is made. The budget's headroom is unchanged in practice.
Parity: dry-run stdout and stderr are byte-identical before and after.

**F12 — bookkeeping left by the arc.**

- The proposals README lost its none-pointer and its archived-section
  heading in the arc patch; the archived entry sat under "Current live
  proposals". Repaired in this filing (the live entry needs the
  boundary). No check caught it — `_scan_live_bullets`
  (`helpers/validators/static_checks.py:919`) only looks at bullet
  markers.
- The archived proposal's summary table still reads adopt / optional for
  I4, I6, I9 and I10 while its entries say DONE.
- The source index that I10 created is absent from both tracked DDL
  listings (`snapshots/parquet/_schema.sqlite.sql` lines 378–382 and the
  research swap DDL draft, lines 407–409); `index_report`
  (`helpers/maintenance/db_maint.py:401`) may flag it as redundant-with
  on SQLite stores — unverified in a gate.
- `schema_dump.py --check` reports one drift on main: the id-registry
  table from the scale-ladder arc (completed.md #617). Remedy is the
  schema-dump make target.
- The arc's adoption-phase numbers exist only as proposal text; no logs
  were kept. This hunt parked everything under bench_data first.

## 3. Design

Slices are independently landable; order is by value over risk.

**S1 — array-form id fetch.** In the note-search lane replace the
placeholder list and the positional ids with the array form:
`WHERE id IN (SELECT unnest(?::BIGINT[]))` bound to the id list. Pin
parity (both forms, three queries, hybrid on and off: contract rows and
total count equal) and the statement shape. Then measure the four
sibling page fetches at their real page size and adopt where the A/B
shows ≥ 2×. The id column type decides the cast.

**S2 — digest-only warm path.** In the positions loader call the digest
helper first and build the incident and edge lists only on the compute
branch. The staleness test and the warm payload are unchanged. Pin: a
second call on a fresh sidecar returns the same payload with
recomputed false and executes no edge-row fetch.

**S3 — orjson body for one route.** The cloud route returns a response
built from the existing jsonio shim with sorted keys instead of
`jsonify`. Every other dumps site stays stdlib. Pin: parsed body
deep-equals the stdlib body, key order equal, content type equal.

**S4 — one research connection per request.** The route's connection is
kept on the request context and closed on teardown; the two helpers that
open their own today take the request's. The app-scoped pinned handle
stays parked (residency, and staleness after an atomic store replace).

**S5 — memoize suggestions.** Cache the pure result per parameter tuple
with a short TTL and invalidate on the graph refresh route. Reuse one
edge-row fetch for the existing-pairs set inside a call.

**S6 — memoize the stats header.** Same mechanism; the three
table-existence probes fold into the memoized block.

**S7 — integrity leftovers.** One grouped COUNT replaces the eleven
expected-count lookups; the seven wide fetch sites use
`fetchall_tuples` (`helpers/core/db_engine.py:137`). Parity: the
report's JSON is equal before and after on the live store.

**S8 — ledger coverage.** Teach the gate's statement ledger the raw
connection surfaces and the wire connection (prototype: the per-route
probe). Legs with no hookable statement print NOT INSTRUMENTED, never 0.

**S9 — report retention.** Rotate automatically past a size or run-count
threshold through the existing rotate command; the incremental index
follows (precedent above). The parser reads the tail.

**S10 — budgets.** After S7 and one quiet-box gate: integrity_check to
about 9 s, route_graph_stats to about 3 s, per the ×2 quiet-sample
house rule. derive_insights keeps 12.0 s. *Outcome: 9.0 and 6.5 from
loaded-box samples, no gate; the 3 s figure is deferred (§2.9).*

**S11 — derive_insights (optional).** Raw tuples on the six wide fetch
sites; memoize per-file frontmatter parsing by path and mtime.
*Outcome: executed 2026-12-12, wall-neutral within noise (§2.9).*

**S12 — bookkeeping.** Add the source index to both DDL listings and
confirm the maintenance index report's verdict on it; an advisory in the
proposal-lifecycle check for the README's section boundary (a live
section pointer, and the archived heading whenever archived bullets
exist); mark the archived Rec column; fix the probe's seven 400 routes
so they exercise their handlers; run the schema dump.

Deferred, with triggers:

- **Cloud payload shape** (columnar −40 %, interned −78 % bytes; gzip to
  11 % of the size at 527 ms server cost) — trigger: a consumer asks for
  it, or the route moves off localhost.
- **App-scoped pinned research handle** (open 31 → 0.55 ms) — trigger:
  S4 lands and route walls still show the open.
- **Cheaper layout digest** (COUNT + BIT_XOR of hashes, 11.6 ms instead
  of 168) — trigger: S2 lands and the warm positions route is still
  hot; it is a new key, so one relayout.
- **The 60+ narrow IN-list sites** — measured small at runtime; trigger:
  a ledger shows one above 10 ms.
- **Sibling wide fetches beyond the four lanes** — trigger: S1's
  measurement step reaches them.
- **`route_graph_stats` to ~3 s** (S10 remainder; budget is 6.5 s from
  loaded-box samples) — trigger: the next quiet-box gate, whose perf
  leg is the sample; the same run confirms 9.0 s for
  `integrity_check`.

## 4. Acceptance criteria & shakedown

1. S1: the new parity test passes; on an interleaved 5-repetition A/B the
   warm search route is ≤ 450 ms with hybrid on (today 1,484–1,718).
2. S2: the new sidecar test passes; the warm positions route is ≤ 300 ms
   over 5 repetitions (today 636–686).
3. S3: the new body test passes; the cloud route loses ≥ 100 ms warm over
   5 repetitions.
4. S4: a counting hook sees exactly one research open per request on the
   five routes; zero leaked connections after 200 requests.
5. S5/S6: a memo hit returns a payload equal to the uncached one; a
   refresh request invalidates; the TTL expires.
6. S7: the integrity report's JSON is byte-equal before and after.
7. S8: the perf report labels uninstrumented legs NOT INSTRUMENTED; the
   search and suggestions route probes show their statements.
8. Gates: targeted suites only while slices land; the four full gates
   once per arc on the operator's go. `make static-checks` must return 0
   — it currently returns 1 on main for four stale perf-ledger rows,
   which must be resolved first (pre-existing, outside this proposal).
9. Repeat counts: every timing claim is a median of ≥ 5 interleaved
   repetitions; never one run.

No slice alters query-visible semantics (rosters, crosswalks,
hierarchies, extractor rules); S1's parity pin covers the one place
where result order could move.

| Projected outcome | Today | After |
|---|---|---|
| `/api/search`, warm | 1,219–1,571 ms | ≈ 300 ms |
| `/api/graph/positions`, warm | 636–686 ms | ≈ 250 ms |
| `/api/graph/cloud`, warm | 646–805 ms | ≈ 520–680 ms |
| `/api/graph/suggestions`, warm | 579 ms | 2.2 ms |
| `/api/graph/stats`, warm | 171 ms | 58.9 ms |
| neighbors / events, warm | 188 / 109 ms | ≈ 135 / 60 ms |
| integrity_check leg | ≈ 5.1 s | ≈ 4.8 s |
| derive_insights leg | 10.64 s | ≈ 10.3 s |

## 5. Risks

- **Typed arrays** — the array form needs the column's type in the cast
  (`BIGINT` here); a mismatch is a binder error at first call, caught by
  the parity test.
- **Body not byte-identical (S3)** — separators lose a space; any ETag
  derived from the body changes once. Clients parse JSON; none is known
  to hash the body.
- **Request-scoped connection lifetime (S4)** — must close on teardown
  on success, error and 500 alike; the leak test in acceptance item 4.
- **Memo staleness (S5/S6)** — out-of-band writers (derive scripts) are
  not seen until TTL expiry. Short TTL plus the refresh hook; the TTL
  value is an operator call.
- **Parity in S7** — set-based replacements must reproduce the report
  exactly; the byte-equal pin.
- **Budget flakiness (S10)** — tightening from loaded-box numbers would
  fail the gate; quiet box, ×2 rule.
- **A/B method** — a connection proxy changes hybrid results (the KNN
  leg degrades on a non-connection object and reorders rows silently);
  A/B by source rewrite.

## 6. Non-goals

- The hybrid ranking itself, the embedder and the quack wire protocol.
- The cloud payload contract (deferred above).
- Graph algorithm costs (betweenness, centrality, PPR) — Rust-kernel
  bound, out of scope.
- The write lane (executemany bench) — deliberate per-row path.

## Appendix A — artifacts (durable, gitignored)

`bench_data/sql_read_path_2026_12/post_arc/` (21 files, 1.2 MB), plus the
table generators beside them:

- Route walls: routes_wall_post.py (a copy of the hunt's probe), its
  JSON and log.
- Probes: probe_post2.py (positions split, per-route ledger with the
  wire hook, cloud encoding, unfiltered profiles, report parser),
  probe_post3.py (search step split), probe_post4.py (plans and the
  list-size sweep), probe_post5.py (served encoding, static triage),
  probe_post6.py (in-process A/Bs), probe_post7.py (hybrid
  determinism), probe_post8.py (faithful source-level A/B) — each with
  its log.
- derive_insights profile (cProfile dump and log), prof_print.py,
  gen_tables.py, gen_integrity.py.

## Appendix B — raw run values

Medians (min) unless stated; box load at measurement is named per table.

### B.1 Route walls, pre and post (ms)

Same probe script both days; warm = median of 5. Pre sweep 2026-12-11
17:2x at load 2.96–6.27; post sweep 2026-12-12 17:09–17:11 at load
9.61–10.59. Sorted by post warm.

| route (probe order: post-arc warm median, high to low) | st | KiB | cold | warm | pre | x |
|---|---|---|---|---|---|---|
| `/api/graph/suggestions` | 200 | 4.3 | 626.7 | 2,518.5 | 737.3 | 0.3 |
| `/api/search?q=promoter%20holding&limit=5` | 200 | 2.5 | 1,800.4 | 1,570.7 | 1,632.4 | 1.0 |
| `/api/graph/cloud` | 200 | 13,566.8 | 760.0 | 805.2 | 935.3 | 1.2 |
| `/api/graph/positions` | 200 | 1,217.7 | 19,753.6 | 681.2 | 747.3 | 1.1 |
| `/api/graph/neighbors/HDFC%20Bank` | 200 | 1.6 | 332.1 | 428.0 | 214.3 | 0.5 |
| `/api/graph/stats` | 200 | 1.8 | 1,802.2 | 184.1 | 119.3 | 0.6 |
| `/api/analytics/coverage` | 200 | 2.5 | 187.9 | 160.1 | 202.5 | 1.3 |
| `/api/graph/peers/CEAT` | 200 | 0.6 | 1,180.5 | 146.2 | 140.1 | 1.0 |
| `/api/sectors` | 200 | 641.6 | 153.4 | 142.9 | 136.3 | 1.0 |
| `/api/graph/hyper/neighbors/Reliance%20Industries` | 200 | 7.2 | 116.6 | 112.9 | 104.7 | 0.9 |
| `/api/events/Reliance%20Industries` | 200 | 2.0 | 118.7 | 105.1 | 126.5 | 1.2 |
| `/api/graph/edges-by-year` | 200 | 0.4 | 54.8 | 91.3 | 355.7 | 3.9 |
| `/api/graph/hyper/structure` | 200 | 1.2 | 91.3 | 69.2 | 66.2 | 1.0 |
| `/api/graph/country/India` | 200 | 613.5 | 76.8 | 68.3 | 63.8 | 0.9 |
| `/api/graph/co-mentions` | 200 | 0.9 | 558.3 | 65.8 | 320.6 | 4.9 |
| `/api/graph/bridges` | 200 | 5.2 | 71.1 | 61.3 | 322.2 | 5.3 |
| `/api/stats` | 200 | 0.5 | 47.8 | 58.6 | 51.4 | 0.9 |
| `/api/graph/hyper/edge/promoter_coalition/PROMOTER%20COALITION` | 404 | 0.0 | 68.8 | 55.4 | 47.4 | 0.9 |
| `/api/entities` | 200 | 7.7 | 43.2 | 45.5 | 62.0 | 1.4 |
| `/api/graph/exposure?company=Reliance%20Industries` | 200 | 9.0 | 41.9 | 40.1 | 67.7 | 1.7 |
| `/api/graph/semantic/CEAT` | 200 | 0.9 | 249.2 | 35.5 | 35.1 | 1.0 |
| `/api/graph/sector/Banking` | 200 | 1.1 | 1,032.6 | 34.4 | 35.3 | 1.0 |
| `/api/graph/similar/Companies/Banking/Hdfc_Bank.md` | 200 | 1.3 | 199.3 | 1.4 | 1.4 | 1.0 |
| `/api/graph/near-duplicates` | 200 | 21.4 | 2,183.3 | 1.2 | 1.2 | 1.0 |
| `/api/graph/personalized-pagerank?company=Reliance%20Industries` | 400 | 0.0 | 0.4 | 0.4 | 0.4 | 1.1 |
| `/api/graph/edition_companies` | 400 | 0.0 | 0.4 | 0.3 | 0.3 | 1.0 |
| `/api/resolve?q=HDFC` | 400 | 0.0 | 4.0 | 0.3 | 0.4 | 1.2 |
| `/api/graph/shortest?from=CEAT&to=MRF` | 400 | 0.1 | 0.4 | 0.3 | 0.3 | 1.0 |
| `/api/graph/metrics/betweenness` | 400 | 0.5 | 0.3 | 0.3 | 0.5 | 1.5 |
| `/api/graph/metrics/degree` | 400 | 0.5 | 0.4 | 0.3 | 0.6 | 2.0 |
| `/api/graph/shortest?from=CEAT&to=Automotive` | 400 | 0.1 | 0.3 | 0.3 | 0.3 | 1.0 |

### B.2 Per-route statement ledger (2026-12-12 17:19–17:20, load 4.71–4.79)

Median of 3; funnel = the gate's cursor hook, wire = the served graph
store's connection.

| route | wall (min) | opens n / ms | wire n / ms | funnel n / ms |
|---|---|---|---|---|
| `/api/graph/positions` | 635.8 (627.2) | 1 / 27.3 | 0 / 0 | 4 / 188.3 |
| `/api/graph/cloud` | 646.1 (637.9) | 1 / 28.0 | 0 / 0 | 4 / 125.8 |
| `/api/graph/suggestions` | 579.1 (533.4) | 1 / 37.7 | 9 / 248.9 | 3 / 15.9 |
| `/api/graph/neighbors/HDFC Bank` | 187.7 (182.6) | 3 / 77.7 | 2 / 35.6 | 6 / 41.1 |
| `/api/graph/peers/CEAT` | 123.9 (117.2) | 2 / 55.9 | 1 / 0.5 | 5 / 39.2 |
| `/api/analytics/coverage` | 149.2 (135.3) | 1 / 15.1 | 0 / 0 | 0 / 0 |
| `/api/sectors` | 117.3 (114.2) | 2 / 51.7 | 0 / 0 | 14 / 46.6 |
| `/api/events/Reliance Industries` | 109.2 (108.0) | 3 / 77.6 | 0 / 0 | 3 / 8.1 |
| `/api/graph/hyper/neighbors/Reliance Industries` | 103.6 (100.3) | 2 / 53.9 | 0 / 0 | 5 / 37.5 |
| `/api/graph/edges-by-year` | 53.9 (53.3) | 1 / 25.6 | 2 / 13.4 | 0 / 0 |
| `/api/graph/co-mentions` | 55.6 (51.7) | 1 / 28.5 | 2 / 15.0 | 0 / 0 |
| `/api/graph/bridges` | 54.7 (50.6) | 1 / 26.4 | 2 / 16.8 | 0 / 0 |
| `/api/graph/country/India` | 53.7 (53.1) | 0 / 0 | 3 / 32.6 | 0 / 0 |
| `/api/graph/stats` | 170.9 (169.5) | 1 / 27.2 | 2 / 11.2 | 7 / 118.6 |
| `/api/stats` | 43.4 | 1 / 24.6 | 0 / 0 | 3 / 13.4 |
| `/api/entities` | 43.2 | 1 / 25.0 | 3 / 11.6 | 0 / 0 |
| `/api/graph/exposure` | 39.1 | 0 / 0 | 3 / 28.6 | 0 / 0 |
| `/api/graph/semantic/CEAT` | 36.9 | 1 / 25.5 | 1 / 0.8 | 0 / 0 |
| `/api/search` | 1,218.7 (1,203.0) | 1 / 18.0 | 0 / 0 | 0 / 0 |

Top statements: positions — digest 172.1 ms, edge-rows execute 10.6,
table-info 3.2, incidence-store probe 2.5. cloud — count by edge type
65.5, edges execute 51.4, table-exists 7.9, entities 0.9. graph stats —
edge-type counts 77.1, health CTE 25.5, three table-exists probes 11.4,
entity counts 2.8, sector sizes 1.7. neighbors — incidence 14.6, two
table-exists 11.4, core-periphery 8.7, file path 3.3, entity resolve
3.0. sectors — the super-sector hierarchy's ten queries 34.3.

### B.3 Search step split (load 9.1, median of 5)

Helper, hybrid off: 1,399.2 / 1,328.3 ms; hybrid on: 1,501.5 / 1,468.7;
5 results, 1,186 matches. Earlier runs at load 5.8–9.9: hybrid off
1,604.3, 1,981.3, 1,546.5; hybrid on 2,809.6, 2,296.2, 2,004.4.

| step | ms |
|---|---|
| open + close, raw read-only | 27.9 / 23.4 |
| INSTALL fts | 0.3 |
| LOAD fts | 1.6 / 0.3 |
| top-k, limit 1,024 | 24.8 / 22.4 |
| count | 19.1 / 17.1 |
| wide fetch, placeholders | 1,169.4 / 1,123.3 |
| wide fetch, array | 41.5 / 34.9 |
| narrow fetch (no content, no embedding), placeholders | 26.3 / 26.0 |
| narrow fetch, array | 5.6 / 4.6 |
| ids + embedding only | 20.1 / 19.2 |
| ids + content only | 1,153.6 / 1,110.4 |
| dedupe loop + snippets, 896 rows | 28.6 / 27.5 |
| hybrid fusion | 125.4 / 113.7 |
| phase-2 wide fetch, 5 ids | 1.6 / 1.3 |

Fetched per wide call: 604,770 chars of content (average 590); the
embedding is a 2,048-byte BLOB.

### B.4 Search A/B, source-level (probe_post8, load 4)

| arm | median ms | x |
|---|---|---|
| hybrid on, current | 1,717.6 | — |
| hybrid on, array form | 444.9 | 3.9 |
| hybrid off, current | 1,405.2 | — |
| hybrid off, array form | 283.0 | 5.0 |

Connection-proxy arm (probe_post6, load 2.9–4.3): hybrid off 1,421.2 /
1,352.5 → 248.3 / 241.1 (results identical); route wall 1,483.9 /
1,322.6 → 282.5 / 259.7. Hybrid on through the proxy was NOT identical
(first differing row: a 0.73 similarity against 0.0, order differs) —
a probe artifact: the cosine leg falls back silently when handed a
proxy. Determinism check (probe_post7, three runs): the unchanged path
is self-identical, the proxy path is self-identical, the two differ.

### B.5 Positions split (load 4.7; probe_post6 at load 2.9–4.3)

| step | ms |
|---|---|
| research open + close | 29.4 / 26.8 |
| edge rows | 115.8 / 102.0 |
| digest | 158.1 / 120.9 |
| digest + sorts | 536.7 / 451.2 |
| route, warm, 7 repetitions | 685.7 / 661.2 |
| loader, current (sidecar fresh, 33,587 nodes) | 554.9 / 519.0 |
| loader, digest-only warm path | 166.1 / 150.4 |
| route, as is (probe_post6) | 642.1 / 618.9 |
| sidecar read + parse (1,246,905 bytes) | 14.2 / 11.8 |

### B.6 Cloud encoding (load 9; served form confirmed by a live call)

Served: status 200, 13,892,427 bytes, zero non-ASCII bytes, content type
application/json. Provider: default, sorted keys, ASCII escaping.

| encoding | ms | bytes |
|---|---|---|
| stdlib, sorted keys, as served | 145.5 / 144.5 | 13,892,427 |
| orjson, sorted keys | 19.1 / 18.7 | 13,879,727 |
| orjson, same shape (first run) | 27.2 / 23.8 / 17.6 | 13,879,727 |
| orjson, columnar | 14.4 | 8,306,067 |
| orjson, interned index pairs | 7.0 | 3,112,081 |
| gzip -6, served | 527 | 1,571,721 |
| gzip -6, columnar | 385 | 1,139,095 |
| gzip -6, interned | 285 | 681,322 |

Non-compact stdlib runs (NOT the served form — separators keep a space):
157.8 ms / 14,791,986 bytes; ASCII-off compact sorted 212.7 ms /
13,879,727; ASCII-off compact unsorted 174.6. Parse of the served body
123.3 ms; Python build replay 126.8 ms; round-trip equal in every arm.

### B.7 Leg ledgers (2026-12-11 hunt; exec and fetch per statement)

integrity: wall 6.144 s, 215 distinct statements, ledger 2.711 s, 206,661
rows. db_engine_10k: wall 7.331 s, ledger 6.779 s (executemany 6,747.3 —
the deliberate per-row write lane). derive_insights: wall 10.640 s, 8
distinct statements, ledger 0.461 s, 134,662 rows. watcher: wall 2.063 s,
ledger 1.246 s (the 33,533-placeholder count at 964.7 ms — since fixed
by I1). static_checks: wall 7.418 s, one statement, 0.062 s. The
integrity and derive_insights top rows are in §2.8.

### B.8 derive_insights profile (cProfile inflates; unprofiled wall 10.64 s)

14,451,854 calls in 15.266 s. Own time: sentence metric extraction
60,391 calls 1.023 s; content scan 136 calls 1.016 s (cumulative 6.779);
regex search 140,776 calls 0.945; poll 0.724; per-file scan 136 calls
0.640 (cumulative 7.449); row accessor 703,261 calls 0.606 (cumulative
0.809); regex sub 339,847 calls 0.528; scan 731 calls 0.461; YAML
single-data 3,115 calls 0.417 (cumulative 1.441); cursor fetchall 11
calls 0.318 (cumulative 0.443). Cumulative: quote extraction 5,929 calls
1.947; metric extraction 1,695 calls 2.491; edition resolution 1,770
calls 0.742; metrics-from-db 2 calls 0.584.

### B.9 Budgets (tests/run_perf_benchmarks.py)

| leg | budget s | measured | note |
|---|---|---|---|
| integrity_check | 12.0 → 9.0 | 4.15–5.03 quiet, pre-I2; 3.33–6.41 loaded, post-S7 (5 samples) | 3.92 s loaded median |
| route_graph_stats | 7.5 → 6.5 | 3.3–5.5 s in the budget comment; 2.58–3.22 loaded, post-S5/S6 (5 samples) | ~3 s deferred to a quiet gate |
| static_checks | 14.0 | 7.18–7.42 | — |
| snapshot_check | 6.0 | 2.92–3.28 quiet | — |
| derive_insights | 12.0 | 10.64 | 89 % utilisation |
| doc_query | 3.0 | 0.38 median (0.32–0.85) | 12.7 % |
| script_query | 3.0 | 0.49 median (0.44–0.95) | 14.7 % |
| memory_query | 3.0 | 1.49 median (0.88–1.90) | 29.3 % |

### B.10 Integrity report

73,621,471 bytes, 115 runs; parse median 1.19 s (1.19 / 1.35 / 1.17).
Other gate reports on the box are 0.7–8 MB.

### B.11 Hunt leg ledger, zero-statement rows (2026-12-11)

company 0.610 s, context_pack 1.394, gate_query 0.405, snapshot_check
5.808 (7 opens), near_dups 3.489 (1 statement), ppr 3.239,
l1_centrality 5.357, l1_betweenness 8.299, quick_wins 4.745 — nine legs
the funnel hook does not see. master_query failed on argv splitting.

### B.12 Static census of IN-lists (1,955 records; count is not cost)

By kind: execute-in-loop 898 (149 files), N+1 by callee 413 (119 files),
fetch-all-then-reduce 291, order-without-limit 169, big IN-list 97 (39
files), LIKE wildcard 39, select-star 37, connect-in-loop 11. Wide-row
candidates among the 97 (heuristic, ±45 lines; unmeasured):

| call site | projection |
|---|---|
| `helpers/misc/note_query.py:237` | content, embedding |
| `helpers/maintenance/rebuild_git_search.py:1767` | files, content |
| `helpers/graph/query.py:1682` | embedding |
| `helpers/graph/query.py:5392` | embedding |
| `helpers/graph/query.py:1582` | count, sum of embedding size |
| `helpers/graph/derive_insights.py:3343` | raw metric value |
| `helpers/graph/query.py:3444` | edge properties (rebuild lane) |
| `helpers/graph/query.py:3460` | edge properties (rebuild lane) |

## Harness traps (cost turns; recorded so the next hunt does not repeat them)

- A proxy around the DuckDB connection silently changes hybrid search
  results: the KNN leg catches the type mismatch and falls back, and the
  cosine rank becomes zero with no error. A/B by recompiling the
  function from source.
- The stdlib provider's default separators are not the served bytes;
  confirm the served body with a live call before quoting sizes.
- Seven probe routes answer 400; read the status column before reading a
  wall.
- `schema_dump.py --out` to a directory outside the repo writes the
  files, then raises.
- Profiler output multiplies under load (×1.5–2.5 here); quote
  interleaved A/Bs, and unprofiled walls for budgets.
