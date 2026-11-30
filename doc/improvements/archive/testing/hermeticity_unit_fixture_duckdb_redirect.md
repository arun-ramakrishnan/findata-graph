---
title: Hermetic unit fixtures — redirect the research duckdb mirror
status: executed
filed: 2026-11-30
executed: 2026-12-01
completed_md: "591"
area: testing/gates
---

# Hermetic unit fixtures — redirect the research duckdb mirror

**Date:** filed 2026-11-30 · executed 2026-12-01 · **Status:** EXECUTED (completed.md #591)

## Problem

Non-live-marked tests open the live `memory/research.duckdb`
write-capable, so the advisory `hermeticity-watch` leg fails
intermittently. The watch is report-only and advisory is
informational, so the gate still "passes", but the violations are
real: a budget test exercises a route against the operator's live
research store during every advisory run that trips it.

## Evidence

- Advisory run 4983 (2026-11-30 21:47), `outputs/advisory_report.md`
  hermeticity-watch section: `1 recording(s) — 6 write-touch
  violation(s), 10 read-only touch(es)`. All six FIRE lines are the
  same test/route:
  `tests/test_api_availability_budgets.py::test_hot_route_returns_within_budget[/api/graph/stats]: duckdb:connect -> .../memory/research.duckdb`.
- Chronic flicker predating the 2026-11-30 gate arc: red in advisory
  runs 4912 (2026-11-29 17:02) and 4928 (2026-11-30 14:10), green in
  4926/4927 — order/environment-dependent, so a targeted rerun proves
  nothing.
- Root cause: the `unit_client` fixture
  (`tests/conftest.py:689`) → `seeded_graph_sqlite_db`
  (`tests/conftest.py:444`) monkeypatches
  `app.get_db_connection` and `helpers.graph.query.connect` —
  the sqlite and graph-cache sides only.
- Exact leak path (stack captured 2026-12-01 with a `duckdb.connect`
  stack probe, reproducible in isolation — not order-dependent once
  the plugin is loaded):
  `app.py:3172 api_graph_stats` → `graph_metrics(con=...)` →
  `helpers/graph/algorithms.py:457 _current_generation_for_cache()`
  (no `con` forwarded) → `helpers/graph/query.py:145-148` walks
  `(DB_PATH, <cache>.db)`, `memory/research.db` exists (0-byte
  host) → `helpers.core.db.connect` → `research_store_connect` →
  `db_engine.py:373` sibling redirect → `duckdb_shared.connect_shared`
  → `duckdb.connect(memory/research.duckdb)` write-capable. A second
  hit per request comes from `helpers/graph/onager.py:67
  _onager_cache_key` → the same bare lookup. The function's own
  docstring documents the hermetic shape ("pass `con` … so tests
  with a tmp DuckDB don't touch memory/research.db"); the
  `_with_generation_cache` decorator honours it, four bare callers
  do not (`algorithms.py:239,457`, `onager.py:67,442`).
- Corollary: redirecting `query.DUCKDB_PATH` (the mechanism this
  proposal first named) does NOT close the leak — the walk tries the
  hard-coded `query.DB_PATH` first, and `helpers.core.db.connect`
  is not wrapped by the fixture. Patching `query.DB_PATH` itself is
  also unsafe: `connect()`'s cache-path rule
  (`query.py:441`, `query.py:845`) keys on `db_path == DB_PATH`.
- The recorder wraps `sqlite3.connect` with
  `_guarded_sqlite_connect` during the leg
  (`tests/hermeticity_watch.py:125`); its own hint names the two
  sanctioned shapes: *"Point the fixture at a tmp clone or pass
  backup_sidecars=False; live-marked tests are the sanctioned
  surface."*
- Precedent: the 2026-11-21 maint skip-masking fix surfaced the same
  class of leak (success test reading the LIVE quack server) and
  pinned it `_graph_store_served=False` (`doc/improvements/pending.md`
  maint skip-masking entry).

## Design

Extend the unit fixture redirection to cover the research mirror,
rather than live-marking the affected test:

1. **Redirect over live-mark.** A hot-route budget test exists to
   prove routes stay fast against a representative store — that
   property is hermetic-friendly; marking the test live would
   sanctify an accidental dependency instead of removing it.
2. **Where.** In `seeded_graph_sqlite_db`, redirect
   `_current_generation_for_cache` itself: with a `con` it reads
   the fixture's own `db_meta` (the documented hermetic path);
   without one it returns `None` (no fixture store to key on —
   the autouse `_clear_graph_query_cache` keeps None-keyed entries
   sound). Every module that bound the real function at import
   (`algorithms.py` does) is redirected via a `sys.modules` sweep,
   with plain save/restore (no `monkeypatch` — see the ordering
   note on `_no_local_embedder`). No tmp clone is needed: the leak
   never reads data, only a generation string.
3. **Clone over empty.** The `/api/graph/stats` route expects real
   schema; the existing seeded shape stays the store (route code
   paths unchanged). The tmp-clone option is moot under the
   generation-lookup redirect — the live file is never opened.
4. **Read-only touches are out of scope for the FAIL** — the watch
   already treats them as report-only. S2 triages them, but nothing
   in this proposal makes read-only opens a failure.

## Slices

- **S1 — fixture redirect.** Cover the research duckdb path in the
  unit fixture; `test_api_availability_budgets.py` passes with zero
  live-mirror opens (recording empty for that test). Targeted:
  budget suite + `pytest tests/test_api_availability_budgets.py`.
- **S2 — sweep + burn-in.** Run the hermeticity-watch leg across
  repeated full advisory runs; triage any remaining read-only
  touches (document or redirect); confirm no other write-touchers
  surface once the known one is gone.
- **S3 — read-only generation lookup (added 2026-12-01).** The bare
  `_current_generation_for_cache()` walk opens the live research
  store WRITE-capable (`helpers/graph/query.py:148`) purely to read
  one `db_meta` string — a write-lock acquisition on the hot
  `/api/graph/stats` and centrality/onager cache-key paths in
  PRODUCTION, not just under tests. Pass `read_only=True` through
  `helpers.core.db.connect` (both funnel engines forward it). The
  con-forwarding alternative is REJECTED: the `con` those callers
  hold is the graph-cache connection and `memory/graph.duckdb` has
  no `db_meta` (only `_build_meta`), so generation would collapse
  to None in production — graph_metrics and `_ONAGER_MAT` lose
  their cache keys (~300 ms recompute per stats call).

## Execution log

- **S1 — 2026-12-01, done** (`tests/conftest.py`
  `seeded_graph_sqlite_db`: `_fixture_generation` +
  `_generation_bindings` sweep). Validation, all `-p no:xdist`:
  stack probe on `tests/test_api_availability_budgets.py` → 0
  `research.duckdb` connects (was 2 per `/api/graph/stats` request,
  6 per test); module 10 passed in both plugin orders (randomly on
  and off); targeted set of 12 modules (all `unit_client` /
  `seeded_graph_sqlite_db` users, `test_api_graph_{unit,metrics,
  bundles}.py`, `test_graph_{stats,rebuild_fast_path}.py`,
  `test_integration_graph_rebuild.py`, hermeticity tests) → 297
  passed, recording 53 touches / **0 tier A**. ruff check + format
  clean.
- **S2 — 2026-12-01, done** (operator go at 09:25). Three consecutive
  full cycles (qa + advisory, `-j 4`): qa runs **4994 / 4999 / 5004 —
  all exit 0 PASS** (full suite, `-m "not live" -n auto`); advisory
  runs **4998 / 5003 / 5008** — hermeticity-watch section **OK in all
  three** (5 recordings, 0 write-touch violations, 951 read-only
  touches, report-only). Order-flip note: pytest-randomly is NOT
  installed (`pytest_randomly` spec is None), so `-p no:randomly` is
  vacuous — every gate run is fixed collection order; the axis that
  actually flipped the historical verdicts (xdist worker scheduling +
  co-running advisory legs) varied naturally across the three cycles.
  The FIRE-ing test is absent from all violation lists; it does
  appear among the read-only touches (8× — the `app.py:448
  _graph_build_etag` cold path), consistent with tier-B disposition.
- **S2 lint regression found and fixed**: cycles 1-2 lint-audit red
  with C901 `seeded_graph_sqlite_db` too complex (12 > 10) — the S1
  inline block pushed the fixture over the threshold. Fixed by
  extracting module-level `_generation_redirect()`
  (`tests/conftest.py`); cycle 3 ran the refactored fixture —
  hermeticity OK, ruff clean. Cycles 1-2 were behaviourally identical
  for hermeticity purposes (lint is a style leg).
- **S2 residual advisory reds (out of criterion, operator's call)**:
  gate-timing-watch (maint/stamp-centrality drift — parked per gates
  doctrine), script-search-check STALE, convo-fresh-check (live
  corpus drift incl. this session's own parts), lint-audit C901 on
  OTHER lanes' files (`search_tui_app._fill`,
  `triage_pending_relations.ask`) present in the shared tree.
- **S2 triage inventory (unchanged disposition — all tier B,
  report-only, none redirected):
  - `memory/graph.duckdb` via `app.py:448 _graph_build_etag`
    cold path (called from `_graph_cache_headers`, `app.py:2212`,
    on every 200 under `/api/graph/`): opens `DUCKDB_PATH`
    read-only directly when no singleton is live — the unit fixture
    never has one, so this fires for every graph route. Candidate
    redirect: reuse the request's `flask.g._graph_con`; left for S2
    because it is app code, not fixture code.
  - `note_search.duckdb` / `doc_search.duckdb` / `graph.duckdb` /
    `research.duckdb` read-only from `test_integration_ts_contract.py`
    and `test_api_flask_integration.py` — contract/parity readers
    comparing against live stores; document or live-mark in S2.
- **S3 — 2026-12-01, done** (`helpers/graph/query.py:148`:
  `_dbc(str(c), read_only=True)`). Validation: generation still
  resolves (`1145755`, bare and via the candidate path);
  read_only probe on `tests/test_integration_graph_algorithms.py`
  (production path, 77 passed) → all 66 `research.duckdb` connects
  `read_only=True`; targeted set re-run with S3 + the algorithms
  module → 374 passed, recording 141 touches / **0 tier A**. ruff
  check + format clean. `_sqlite_connect` forwards `read_only`,
  so the sqlite-selector fallback behaves as before (no `db_meta`
  on the 0-byte host → None).
- Out of scope, noted for the operator: forwarding `con` at the four
  bare call sites was considered for S3 and REJECTED — see the
  Slices entry (the graph cache carries no `db_meta`; production
  cache keys would collapse).

## Acceptance criteria

- `hermeticity-watch` green in ≥3 consecutive advisory runs,
  including at least one full-suite pytest run and one with
  `-p no:randomly` disabled/enabled orders flipped.
- Zero `FIRE` (write-touch) lines in the recording.
- Budget tests unchanged in assertion content; no route code
  modified.
- No eval-gate bullet: test-fixture-only change, query-visible
  semantics untouched.

## Risks

- Fixture surgery on a shared fixture (`unit_client`) has blast
  radius across the whole budget suite — land S1 behind the full
  budget-suite targeted run, not just the one failing param.
- xdist: per-worker tmp paths must not collide (follow the existing
  per-worker cache pattern).
- Fixture cost: the redirect adds no clone and no I/O (budget module
  11.2 s standalone with randomly off, 10.4 s on — unchanged envelope).
- A later importer that re-binds `_current_generation_for_cache`
  after the fixture's sweep would escape it; the sweep runs at fixture
  setup (post-import), so only lazy module imports inside a test could
  — the watch stays the detector for that.

## Non-goals

- No redesign of `hermeticity_watch` tiers or severity model.
- No change to the served quack wire or `backup_sidecars`
  semantics outside the unit fixture.
- Advisory stays informational; this proposal does not promote
  hermeticity-watch to a blocking leg.
- The perf gate-timing items (stamp-centrality drift) are tracked
  separately in the 2026-11-30 gate-arc trailers.
