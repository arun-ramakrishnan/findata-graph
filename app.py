import hashlib
import json
import logging
import os
import sqlite3
import threading
from collections import OrderedDict
import time
import typing
from pathlib import Path
from urllib.parse import urlsplit
from typing import TYPE_CHECKING, Any

import yaml
from dotenv import load_dotenv

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.web.prefab_views import register as _register_prefab_views
from flask import (
    Flask,
    abort,
    g,
    has_request_context,
    jsonify,
    make_response,
    render_template,
    request,
    send_from_directory,
)

if TYPE_CHECKING:
    import duckdb

load_dotenv()

app = Flask(__name__)

# Default DuckDB note_search sidecar (order: sidecar first, legacy sqlite
# FTS5 fallback). Tests monkeypatch this to a nonexistent path when they
# need the legacy path; the production default is colocated
# memory/note_search.duckdb.
_NOTE_SEARCH_SIDECAR_PATH = Path(__file__).resolve().parent / "memory" / "note_search.duckdb"

# Cache for /api/sectors sector_entity file reads (read 42 markdown files +
# YAML-parse on every request otherwise). Keyed on (mtime_ns, size) per file,
# so any content change on disk auto-invalidates — no generation coupling,
# and immune to test-DB swapping because the key is purely file-content based.
_SECTOR_ENTITY_CACHE: tuple[tuple[tuple[int, int], ...], list[dict]] | None = None
_SECTOR_ENTITY_LOCK = threading.Lock()

# Configure logging. In production gunicorn handles stdout handlers; in dev
# we attach a basic one. Level overridable via LOG_LEVEL.
if not app.logger.handlers:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
app.logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

# Prefab page routes (/v2/*) — prefab_ui_flask_views proposal, S1 pilot.
_register_prefab_views(app)


# --- Static File Routes ---
@app.route("/points_and_figures/images/<path:filename>")
def serve_points_and_figures_images(filename):
    """Serve images from Points_And_Figures directory"""
    return send_from_directory(
        os.path.join("findata", "Points_And_Figures", "images"),
        filename,
        mimetype="image/jpeg",  # Default to JPEG, will work for most images
    )


@app.route("/")
def index():
    """Main landing page - FinData Knowledge Graph Viewer"""
    return render_template("findata.html")


# --- FinData Viewer Routes ---


def get_db_connection():
    """Get a research-store connection (duckdb-first default, ``sqlite``
    rollback).

    Routes through ``helpers.core.db_engine.connect_funnel``: the
    ``FINDATA_RESEARCH_ENGINE`` selector (default ``duckdb`` since the S6
    cutover, ``sqlite`` = explicit rollback) decides the engine, and the
    SQLite branch still calls the unchanged ``helpers.core.db.connect`` —
    same FK/WAL pragmas and ``sqlite3.Row`` factory as before.

    S4 (sql_read_path_followups_2026_12_12): inside a request the
    connection is a per-request lease — opened once, stashed on flask.g,
    shared by every helper in that request (a neighbors request used to
    open the store three times, F4), closed by the teardown hook
    ``_close_request_research_connection``. Callers release it with
    :func:`_release_research_conn`, which is a no-op in-request. Outside a
    request (direct callers, scripts) the old shape is unchanged: every
    call opens and the caller closes.
    """
    from helpers.core.db_engine import connect_funnel

    if has_request_context():
        con = getattr(g, "_research_con", None)
        if con is not None:
            return con
        con = connect_funnel(read_only=True)
        g._research_con = con
        return con
    return connect_funnel(read_only=True)


def _release_research_conn(conn) -> None:
    """Close a research-store connection only when the caller owns it.

    Inside a request the connection is the request's shared lease
    (get_db_connection stashes it on flask.g) and the teardown hook closes
    it exactly once — a caller-level close there would hand the next
    helper in the same request a dead connection. Outside a request
    nothing is shared, so the caller still owns the close.
    """
    if not has_request_context():
        conn.close()


def _research_table_exists(conn, name: str) -> bool:
    """Engine-agnostic ``sqlite_master`` table probe (S2 PRAGMA disposition)."""
    from helpers.core.db_engine import is_duckdb_conn

    if is_duckdb_conn(conn):
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ? "
            "AND table_type = 'BASE TABLE'",
            (name,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ? AND type = 'table'", (name,)
        ).fetchone()
    return row is not None


def _research_has_column(conn, table: str, column: str) -> bool:
    """Engine-agnostic ``PRAGMA table_info`` column probe."""
    from helpers.core.db_engine import table_info

    return any(c["name"] == column for c in table_info(conn, table))


def _fetch_pos(cur) -> list:
    """Positional bulk read: plain tuples where the cursor offers them.

    ``fetchall_tuples`` (I6, L5) skips the DuckDBRow wrapper on DuckDB
    connections; sqlite3 cursors (the SQLite-only routes' lane) keep
    ``fetchall``. Consumers of the result index by position or unpack only.
    """
    return getattr(cur, "fetchall_tuples", cur.fetchall)()


def _sqlite_edge_union_sql(conn) -> str:
    """SQL subquery: stored ``graph_edges`` UNION the projected sector pair.

    part_of/has_company retirement (2026-10-19): those two types have no
    ``graph_edges`` rows any more — sector membership is CANONICAL in
    ``hyper_edges``/``hyper_incidences`` and DuckDB readers get the pair
    projected by ``helpers/graph/query.py``. The SQLite-only routes (this
    module's cloud/stats/positions surfaces) read the raw store, so they
    must project it themselves or the sector edges vanish from the canvas.

    When the incidence store is absent (a pre-retirement restore, or a
    minimal fixture that never built it), the probe below returns the plain
    dyad read — the surface degrades instead of erroring.

    A total ORDER BY (source, target, edge_type) keeps consumers' payloads
    byte-stable across runs (I6): without it the UNION ALL's physical order
    leaks into the JSON. Duplicate rows stay duplicates (the cloud counts
    them), so this orders, it does not deduplicate.
    """
    has_store = _research_table_exists(conn, "hyper_incidences")
    if not has_store:
        # absent store (pre-retirement restore, minimal fixture): degrade
        # to the plain dyad read — the S2 engine-agnostic probe now returns
        # a plain bool, so the old `is None` absence branch never fired and
        # minimal fixtures fell into the UNION (no such table) instead
        return (
            "SELECT source, target, edge_type FROM graph_edges ORDER BY source, target, edge_type"
        )
    return """
        SELECT source, target, edge_type FROM graph_edges
        UNION ALL
        SELECT hi.entity_name, he.label, 'part_of'
        FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id
        WHERE he.edge_type = 'sector'
        UNION ALL
        SELECT he.label, hi.entity_name, 'has_company'
        FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id
        WHERE he.edge_type = 'sector'
        ORDER BY source, target, edge_type
    """


def _super_sector_hierarchy() -> list[dict]:
    """Build the super-sector -> child-sectors hierarchy (Bundle M4).

    Returns a list of ``{"name": <super_sector>, "sectors": [...]}`` dicts
    sourced from the `belongs_to` edges. Ordered by super-sector name. If the
    hierarchy hasn't been built yet (no super_sector entities), returns [].
    """
    conn = get_db_connection()
    try:
        super_sectors = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM entities WHERE entity_type='super_sector' ORDER BY name"
            ).fetchall()
        ]
        if not super_sectors:
            return []
        result = []
        for ss in super_sectors:
            children = [
                r[0]
                for r in conn.execute(
                    "SELECT source FROM graph_edges "
                    "WHERE target=? AND edge_type='belongs_to' "
                    "ORDER BY source",
                    (ss,),
                ).fetchall()
            ]
            result.append({"name": ss, "sectors": children})
        return result
    finally:
        _release_research_conn(conn)


# --------------------------------------------------------------------------- #
# Graph DB connection (DuckDB, long-lived per design §9)                        #
# --------------------------------------------------------------------------- #
# Lazy singleton: opened on first /api/graph/* request so an import-time
# DuckDB install failure cannot break the OCR / findata paths (which
# use only SQLite). On failure the exception is cached and re-raised on every
# subsequent call — surfaces as a clean 500 to the client — but only for
# _GRAPH_ERROR_TTL seconds, after which the next call retries connect() so a
# transient blip (mid-copy file, extension download, momentary lock) doesn't
# brick the endpoints until process restart.
#
# Callers should NOT hold a reference; always reach through this helper so the
# /api/graph/refresh endpoint can swap the cached connection in place.
_graph_con: Any = None
_graph_con_error: Exception | None = None
# Wall-clock time the current cached error was recorded (time.monotonic()).
# Used by the TTL auto-recover path in get_graph_connection(): once older than
# _GRAPH_ERROR_TTL, the next request retries connect() instead of re-raising
# the stale error. None when there is no cached error.
_graph_error_at: float | None = None
_GRAPH_ERROR_TTL = 60.0  # seconds; tradeoff between retry cost and recovery latency

# Serializes init/reset of _graph_con across Flask worker threads. DuckDB
# connections are not safe to share across threads for concurrent execute, and
# two threads racing the lazy-init branch would both call connect(). The lock
# covers init AND reset so a refresh can't null the connection mid-query in
# another thread. Query execution itself is NOT locked — concurrent reads on a
# read-write connection are fine; only the init/reset swap needs guarding.
_graph_lock = threading.Lock()

# Cached ETag for /api/graph/* responses (Bundle C4). Derived from the DuckDB
# cache's _build_meta.built_at — the cache is immutable between explicit
# POST /api/graph/refresh calls (which bump built_at), so an ETag keyed on it
# lets browsers absorb repeat traffic as a free 304. None = not yet computed
# or cache unreadable; cleared by _reset_graph_connection() so a refresh
# immediately produces a fresh ETag.
_graph_etag: str | None = None

# AVAIL-1 fix (doc/improvements/archive/security/near_duplicates_api_compute_cap.md):
# memo for the near-duplicates pairwise self-join — an unauthenticated O(n^2)
# query measured at 52.8 s over 9,282 company docs (43 M pairs). Keyed on the
# cache generation (the same built_at the ETag derives) + (doc_type, min_sim,
# limit), so a refresh invalidates it exactly when the data changes. Cleared
# by _reset_graph_connection() alongside _graph_etag. Bounded LRU: min_sim is
# client-controlled, so an unbounded memo would trade a CPU hazard for a
# memory one (each entry holds up to `limit` rows).
_graph_near_dup_cache: OrderedDict[tuple, list] = OrderedDict()
_NEAR_DUP_CACHE_MAX = 64
# Corpus ceiling for the self-join: the join is quadratic in PATHS (one
# mean vector per note file), so the ceiling counts DISTINCT paths — the
# near_dup_prune rewrite (2026-09-26) moved the join to a numpy GEMM
# (1.65 s at 1,186 paths, was 4.71 s SQL over the same data) and the old
# section-row ceiling was measuring the wrong axis anyway (9,930 sections
# ≠ 1,186 paths). 10,000 paths ≈ 3.3 s projected GEMM (measured scaling),
# parity with the positions ceiling posture: refuse rather than stall.
_NEAR_DUP_MAX_PATHS = 10_000


# S5/S6 (sql_read_path_followups_2026_12_12): generation-keyed header memos
# for the two generation-pure computations the F5/F6 ledger flagged — the
# stats header (7 statements, 118.6 ms of the 170.9 ms warm wall) and the
# link-prediction suggestions projection (0.408 s kernel + 0.369 s pair
# fetch + one research open of the 579.1 ms warm wall). Same posture as the
# near-dup memo above: keyed on the store's generation stamp + the request
# params, with a short TTL as the staleness backstop (a failed generation
# read keys on None, and the TTL bounds how long that can serve), cleared by
# _reset_graph_connection() so a refresh invalidates, and bounded so a
# client-controlled param sweep cannot trade CPU cost for memory.
_HEADER_MEMO_TTL_S = 60.0
_HEADER_MEMO_MAX = 16
_SUGGESTION_MEMO: dict[tuple, tuple[float, list[dict]]] = {}
_STATS_HEADER_MEMO: dict[tuple, tuple[float, dict]] = {}


def _memo_generation(con) -> str | None:
    """Generation stamp for the S5/S6 header memos.

    One db_meta read on a connection the caller already holds — never a
    new open. Returns None when the store carries no generation (unit
    fixtures) or the read fails; the memo then keys on None and the TTL
    bounds staleness.
    """
    try:
        from helpers.graph.query import _current_generation_for_cache

        return _current_generation_for_cache(con=con)
    except Exception:  # noqa: BLE001  # key degradation must never break a route
        return None


# index_and_read_path_reclaim_2026_12_15 S2: generation-keyed request memo
# for /api/graph/personalized-pagerank — the route paid wire setup + a
# projection rebuild (785–901 ms measured) to reach a 37 ms solve on EVERY
# call. Same posture as the header memos above: keyed on the store's
# generation stamp via _memo_generation (None ⇒ never cached), bounded LRU
# because the seed is client-controlled, cleared by _reset_graph_connection()
# so a refresh invalidates. The cached value is the sorted top-100 slice
# plus the exact result count — `top` is validated to 1..100, so one slice
# covers every request a key can serve without per-top copies.
_PPR_RESULT_MEMO: OrderedDict[tuple[str, float, bool, str], tuple[int, list[dict]]] = OrderedDict()
_PPR_RESULT_MEMO_MAX = 128
_PPR_RESULT_MEMO_LOCK = threading.Lock()


def _clear_header_memos() -> None:
    """Drop the route memo payloads (invoked from _reset_graph_connection)."""
    _SUGGESTION_MEMO.clear()
    _STATS_HEADER_MEMO.clear()
    _PPR_RESULT_MEMO.clear()


# perf_followon item 2 (2026-11-24): per-worker lease pool for the request
# path. CONC-1 (doc/improvements/archive/security/conc1_graph_connection_isolation.md)
# keeps its invariant — a connection is owned by exactly ONE request at a
# time, never shared across concurrent requests; the pool only amortises the
# per-request open (extension loads + served-store secret/ATTACH + warmth
# probes) across sequential requests. Entries idle longer than
# _GRAPH_POOL_IDLE_TTL are closed on the next borrow, so the pool still
# "releases the DuckDB read lock promptly" for an external rebuild (the
# reason the per-request teardown close exists). _reset_graph_connection
# (POST /api/graph/refresh) drains the pool outright — a post-refresh request
# can never serve from a pre-refresh connection.
_GRAPH_POOL_IDLE_TTL = 5.0
_GRAPH_POOL_CAP = 4
_graph_pool: list[tuple[duckdb.DuckDBPyConnection, float]] = []
_graph_pool_lock = threading.Lock()


def _pool_close_quietly(con: duckdb.DuckDBPyConnection) -> None:
    close = getattr(con, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception as e:  # noqa: BLE001  # a dead pooled conn must never break a request
        app.logger.warning("pooled graph connection close failed: %s", e)


def _pool_borrow() -> duckdb.DuckDBPyConnection | None:
    """Pop the newest idle pooled connection inside the idle TTL, else None.

    A borrowed connection is validated with a one-statement probe: a
    connection closed behind our back (refresh drain, cap overflow, a
    previous request's error path) raises there instead of surfacing as a
    500 inside a handler. Closes (never re-arms) idle-ttl and dead entries
    while walking the pool. Closes happen OUTSIDE _graph_pool_lock —
    duckdb close can block on file locks, and no pool consumer holds the
    lock while waiting on it.
    """
    while True:
        with _graph_pool_lock:
            if not _graph_pool:
                return None
            con, returned_at = _graph_pool.pop()
        if time.monotonic() - returned_at > _GRAPH_POOL_IDLE_TTL:
            _pool_close_quietly(con)
            continue
        try:
            con.execute("SELECT 1").fetchone()
        except Exception:  # noqa: BLE001  # dead entry: drop it, try the next
            _pool_close_quietly(con)
            continue
        return con


def _pool_return(con: duckdb.DuckDBPyConnection) -> None:
    """Return a healthy request connection to the pool (or close it).

    Close-on-return happens when the pool is already full — always the
    OLDEST entry, so warm recency survives a burst wider than the cap.
    """
    overflow: list[duckdb.DuckDBPyConnection] = []
    with _graph_pool_lock:
        _graph_pool.append((con, time.monotonic()))
        while len(_graph_pool) > _GRAPH_POOL_CAP:
            stale, _returned_at = _graph_pool.pop(0)
            overflow.append(stale)
    for stale in overflow:
        _pool_close_quietly(stale)


def _pool_drain() -> None:
    """Close every pooled connection (refresh path — see _reset_graph_connection)."""
    with _graph_pool_lock:
        drained = _graph_pool[:]
        _graph_pool.clear()
    for con, _returned_at in drained:
        _pool_close_quietly(con)


def _open_graph_connection() -> duckdb.DuckDBPyConnection:
    """Open one read-only DuckDB connection to the graph cache.

    Shared by the per-request path and the direct-call singleton path.
    Honours the module-global error cache: a connect failure is re-raised
    without retrying for _GRAPH_ERROR_TTL seconds (fast-fail during a burst),
    then the next call retries so transient blips auto-recover. A successful
    open clears any cached error.
    """
    global _graph_con_error, _graph_error_at
    if (
        _graph_con_error is not None
        and _graph_error_at is not None
        and time.monotonic() - _graph_error_at < _GRAPH_ERROR_TTL
    ):
        raise _graph_con_error
    try:
        from helpers.graph.query import connect as duckdb_connect

        # read_only=True: every /api/graph/* handler only QUERIES the
        # cache, and a read-write DuckDB open demands exclusivity against
        # ALL other connections (even read-only ones — that single detail
        # raced live-invariants against the RO-holding parallel advisory
        # steps on 2026-08-26). connect() falls back to its RW build path
        # automatically when the cache is cold/stale, so read-only is
        # safe for readers and eliminates the cross-process contention.
        con = duckdb_connect(read_only=True)
        _graph_con_error = None
        _graph_error_at = None
        return con
    except Exception as e:
        _graph_con_error = e
        _graph_error_at = time.monotonic()
        app.logger.error("graph connection init failed: %s", e)
        raise


def get_graph_connection() -> duckdb.DuckDBPyConnection:
    """Return a DuckDB connection to the graph cache (design §9).

    CONC-1 fix: inside a request, each request gets its OWN read-only
    connection, stashed on flask.g and closed by the teardown hook. The old
    process-wide singleton was shared across Flask worker threads, and DuckDB
    does not serialise concurrent executes on one connection — so two
    concurrent /api/graph/* requests cross-returned rows (63 wrong results +
    126 errors in 3,000 iterations; a handler asking for the company count
    could be handed the chatter count as well-formed JSON). Per-request
    connections are never shared, so that class cannot occur.

    Outside a request context (direct calls, tests, any non-request caller)
    the long-lived singleton path is preserved unchanged: lazy init under
    _graph_lock with the TTL error cache.
    """
    if has_request_context():
        con = getattr(g, "_graph_con", None)
        if con is not None:
            return con
        # perf_followon item 2: reuse a pooled (idle, probe-validated) RO
        # connection; fall back to a fresh open. Either way the connection
        # is leased to THIS request alone (CONC-1) until teardown.
        con = _pool_borrow()
        if con is None:
            con = _open_graph_connection()
        g._graph_con = con
        return con
    global _graph_con
    # Fast path: connection is live. No lock needed for the read — the worst
    # case under a race is a thread sees None and takes the slow path, which
    # is correct (it'll re-init under the lock below).
    if _graph_con is not None:
        return _graph_con
    with _graph_lock:
        # Re-check inside the lock — another thread may have inited.
        if _graph_con is not None:
            return _graph_con
        _graph_con = _open_graph_connection()
        return _graph_con


def _graph_build_etag() -> str | None:
    """Stable ETag for /api/graph/* responses, derived from the DuckDB cache's
    ``_build_meta.built_at`` (Bundle C4).

    The DuckDB cache is immutable between explicit POST /api/graph/refresh
    calls — refresh rebuilds the whole cache and bumps built_at via
    _mark_warm. So an ETag keyed on built_at lets browsers absorb repeat
    traffic as a free 304, and a refresh provably invalidates every cached
    response.

    Returns None if the cache is cold/unreadable — callers skip caching
    rather than letting a caching-layer failure break the request. The value
    is cached in the module global ``_graph_etag`` and cleared by
    _reset_graph_connection() so a refresh produces a fresh ETag on the next
    request.

    The ETag is weak (``W/``) because multiple gunicorn workers may serve
    byte-different JSON (key ordering) for semantically-identical content.

    Reads built_at from an already-open connection when one is to hand: the
    request's own connection (CONC-1: requests no longer share the
    singleton), else the live direct-call singleton. Otherwise it opens a
    one-off read-only connection. Since 2026-08-26 the singleton itself opens
    read-only (deadlock fix vs parallel make runs), so even the cold-start
    fallback's separate read-only open coexists safely with it — DuckDB
    allows any number of concurrent read-only openers; it only forbids
    mixing configs.
    """
    global _graph_etag
    if _graph_etag is not None:
        return _graph_etag
    r = None
    try:
        live = g._graph_con if (has_request_context() and hasattr(g, "_graph_con")) else _graph_con
        if live is not None:
            # Reuse an already-open connection (request's own, or the singleton).
            r = live.execute("SELECT value FROM _build_meta WHERE key='built_at'").fetchone()
        else:
            # Cold start: no singleton yet, so a read-only connection is safe.
            # Through the house reader door: it wire-routes when the store is
            # served, where a direct file open would raise on the lock and
            # silently blank the ETag.
            from helpers.graph.query import DUCKDB_PATH
            from helpers.misc.duckdb_lock import open_read_only

            con = open_read_only(DUCKDB_PATH)
            try:
                r = con.execute("SELECT value FROM _build_meta WHERE key='built_at'").fetchone()
            finally:
                con.close()
    except Exception as e:
        # Cold cache, missing _build_meta, or DuckDB unavailable. Don't let
        # caching break the request — just skip the ETag.
        app.logger.debug("graph ETag derivation skipped: %s", e)
        return None
    if r is None:
        return None
    _graph_etag = f'W/"graph-{r[0]}"'
    return _graph_etag


def _reset_graph_connection() -> None:
    """Close and discard the cached graph connection (and cached init error).

    Used by the /api/graph/refresh admin endpoint after the SQLite source has
    been updated (e.g. by parse_newsletter --apply + derive-relations) so the
    next /api/graph/* request sees fresh data. Also closes the file handle
    (DuckDB single-writer contract — see doc/design/graph_design.md §8) so the
    subsequent rebuild() can reopen the file read-write.
    """
    global _graph_con, _graph_con_error, _graph_error_at, _graph_etag, _graph_near_dup_cache
    # perf_followon item 2: a refresh invalidates every pooled connection —
    # drain BEFORE the rebuild reopens the file read-write, so pooled
    # read-only handles cannot block it (DuckDB single-writer contract).
    _pool_drain()
    with _graph_lock:
        if _graph_con is not None:
            # Guard getattr: unit tests seed a bare object() sentinel that has
            # no .close(); real DuckDB connections do.
            close = getattr(_graph_con, "close", None)
            if close is not None:
                try:
                    close()
                except Exception as e:
                    app.logger.warning("graph connection close failed: %s", e)
            _graph_con = None
        _graph_con_error = None
        _graph_error_at = None
        # Drop the cached ETag so the next response derives a fresh one from
        # the rebuilt cache's built_at (Bundle C4). Without this, a refresh
        # would keep serving the old ETag and clients could get stale 304s.
        _graph_etag = None
        # AVAIL-1: drop the near-duplicates memo so the next request
        # recomputes against the rebuilt cache (a refresh is the only way
        # the generation key changes).
        _graph_near_dup_cache = OrderedDict()
        # S5/S6 (sql_read_path_followups_2026_12_12): the stats-header and
        # suggestions memos go with it — a refresh must never serve a
        # pre-refresh header.
        _clear_header_memos()
        # CONC-1: if a refresh runs inside a request that already opened its
        # own connection, drop that too — nothing stale may survive a reset.
        if has_request_context() and getattr(g, "_graph_con", None) is not None:
            close = getattr(g._graph_con, "close", None)
            if close is not None:
                try:
                    close()
                except Exception as e:  # noqa: BLE001  # best-effort cleanup
                    app.logger.warning("request graph connection close failed: %s", e)
            g._graph_con = None
        # P1.3: also evict the module-level DuckDB cache in helpers.graph.query
        # so the next get_graph_connection() sees the fresh generation.
        try:
            from helpers.graph.query import clear_graph_cache

            clear_graph_cache()
        except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
            pass


def _graph_near_dup_path_count(con: duckdb.DuckDBPyConnection, doc_type: str) -> int | None:
    """Candidate-PATH count for one doc_type (the self-join's input size).

    The join is quadratic in paths (one mean vector per note file), not
    in section rows — near_dup_prune 2026-09-26 moved the ceiling to the
    true axis. Returns None when the view is unreadable, so the ceiling
    degrades open rather than turning a cold cache into a 500 — the
    wrapper below returns [] on an absent embeddings table, and that
    contract is preserved.
    """
    try:
        row = con.execute(
            "SELECT count(DISTINCT file_path) FROM v_note_embeddings WHERE doc_type = ?",
            [doc_type],
        ).fetchone()
        return None if row is None else row[0]
    except Exception as e:  # noqa: BLE001  # advisory count; never fatal
        app.logger.debug("near-dup ceiling count skipped: %s", e)
        return None


def _cached_near_duplicates(
    con: duckdb.DuckDBPyConnection,
    min_sim: float,
    doc_type: str,
    limit: int,
) -> list[tuple]:
    """Memoized, ceiling-guarded near-duplicate join (AVAIL-1 fix).

    The pairwise self-join over ``v_note_embeddings`` is O(n^2) in candidate
    rows, so it is (a) capped by a corpus ceiling that refuses rather than
    stalls — parity with the positions node ceiling — and (b) memoized on the
    cache generation, keyed on the same ``built_at`` the ETag uses and dropped
    by _reset_graph_connection(). An anonymous client can no longer force
    repeated compute: within one cache generation the endpoint is the 304 it
    already advertised.

    Raises ``ValueError`` over the ceiling — the /positions 503 contract.
    """
    from helpers.graph.query import near_duplicate_notes

    gen = _graph_build_etag()
    if gen is not None:
        key = (gen, doc_type, min_sim, limit)
        hit = _graph_near_dup_cache.get(key)
        if hit is not None:
            try:
                _graph_near_dup_cache.move_to_end(key)  # LRU bump
            except KeyError:
                # Another worker thread evicted this entry between the get
                # and the bump (the memo is lock-free). The value is still
                # valid for this generation — serve it; the LRU order
                # correction is best-effort.
                pass
            return hit
    n = _graph_near_dup_path_count(con, doc_type)
    if n is not None and n > _NEAR_DUP_MAX_PATHS:
        raise ValueError(
            f"near-duplicates corpus too large: {n:,} '{doc_type}' paths "
            f"exceed the {_NEAR_DUP_MAX_PATHS:,}-path compute ceiling"
        )
    results = near_duplicate_notes(con, min_sim=min_sim, doc_type=doc_type, limit=limit)
    if gen is not None:
        _graph_near_dup_cache[key] = results
        while len(_graph_near_dup_cache) > _NEAR_DUP_CACHE_MAX:
            _graph_near_dup_cache.popitem(last=False)  # evict oldest
    return results


def _resolve_entity_with_type_or_404(name: str) -> tuple[str, str]:
    """Same as _resolve_entity_or_404 but also returns entity_type.

    Used by routes that need to branch on company-vs-sector behaviour
    (notably /api/graph/neighbors, which renders a different bundle for each).
    """
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT name, entity_type FROM entities WHERE name = ? COLLATE NOCASE",
            (name,),
        ).fetchone()
    finally:
        _release_research_conn(conn)
    if row is None:
        abort(404, description=f"Entity not found: {name}")
    return row["name"], row["entity_type"]


def _resolve_entity_or_404(name: str) -> str:
    """Case-insensitive entity-name lookup → canonical name. 404 if unknown.

    All /api/graph/<name> routes go through this so URL casing doesn't matter
    (`/api/graph/peers/ceat` resolves to `CEAT`). The canonical name is what
    the graph wrappers need: their SQL WHERE clauses match on exact string
    equality against the materialised names. Delegates to the typed variant
    (S7, code_duplication_consolidation) — one lookup body, two shapes.
    """
    name_, _etype = _resolve_entity_with_type_or_404(name)
    return name_


def _parse_as_of_or_400():
    """Parse the ?as_of= query param, returning None if absent.

    Accepts 'YYYY', 'YYYY-MM', or 'YYYY-MM-DD'. Returns 400 on bad shapes
    so the client gets a clean error rather than a 500 from SQL.
    """
    raw = request.args.get("as_of", "").strip()
    if not raw:
        return None
    from helpers.graph.query import _normalise_as_of

    try:
        return _normalise_as_of(raw)
    except ValueError as e:
        abort(400, description=str(e))


def parse_yaml_frontmatter(content):
    """Parse YAML frontmatter from markdown content"""
    # libyaml C loader via the shared frontmatter helper (perf S3, 2026-09-01).
    from helpers.core.frontmatter import yaml_safe_load

    if content.startswith("---\n"):
        try:
            end_index = content.find("\n---\n", 4)
            if end_index != -1:
                yaml_content = content[4:end_index]
                return yaml_safe_load(yaml_content), content[end_index + 5 :]
        except yaml.YAMLError as e:
            # Malformed frontmatter — log and fall through to raw content rather
            # than masking every exception (the prior bare `except:` would also
            # swallow KeyboardInterrupt/SystemExit).
            app.logger.warning("YAML frontmatter parse error: %s", e)
    return {}, content


@app.route("/entity/<path:entity_path>")
def entity_detail_page(entity_path):
    """Separate page for entity details"""
    return render_template("entity_detail.html", entity_path=entity_path)


@app.route("/findata")
def findata_viewer():
    """Main FinData viewer page"""
    return render_template("findata.html")


@app.route("/api/entities")
def api_entities():
    """API endpoint to get all entities with filtering"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # Get query parameters
    entity_type = request.args.get("type", "")
    sector = request.args.get("sector", "")
    marketcap = request.args.get("marketcap", "")
    search = request.args.get("search", "")
    limit = int(request.args.get("limit", 50))
    offset = int(request.args.get("offset", 0))

    # Filtering uses the normalized entity_tags table (indexed, no fuzzy LIKE).
    # The sector/marketcap params arrive as the human form (e.g. 'Banking',
    # 'large_cap'); we match against the lowercase canonical tag values.
    where = ["1=1"]
    params = []

    if entity_type:
        where.append("entity_type = ?")
        params.append(entity_type)

    if sector:
        where.append(
            "EXISTS (SELECT 1 FROM entity_tags t WHERE t.entity_name = entities.name AND t.tag = ?)"
        )
        params.append("sector/" + sector.lower())

    if marketcap:
        where.append(
            "EXISTS (SELECT 1 FROM entity_tags t WHERE t.entity_name = entities.name AND t.tag = ?)"
        )
        params.append("market_cap/" + marketcap.lower())

    if search:
        # match name OR any sector tag (case-insensitive)
        where.append(
            "(LOWER(entities.name) LIKE LOWER(?) OR "
            "EXISTS (SELECT 1 FROM entity_tags t "
            "WHERE t.entity_name = entities.name AND LOWER(t.tag) LIKE LOWER(?)))"
        )
        params.extend([f"%{search}%", f"sector/%{search}%"])

    where_clause = " AND ".join(where)

    # Data query
    cursor.execute(
        f"SELECT name, entity_type, sector_classification, file_path "  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
        f"FROM entities WHERE {where_clause} ORDER BY name LIMIT ? OFFSET ?",
        params + [limit, offset],
    )
    rows = cursor.fetchall()
    entities = []

    # Bulk-fetch tags for all returned entities from the normalized entity_tags table.
    tags_by_entity = {}
    if rows:
        names = [r[0] for r in rows]
        placeholders = ",".join("?" * len(names))
        cur = conn.cursor()
        cur.execute(
            f"SELECT entity_name, tag FROM entity_tags WHERE entity_name IN ({placeholders})",  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            names,
        )
        for ename, tag in cur.fetchall():
            tags_by_entity.setdefault(ename, []).append(tag)

    for row in rows:
        # Bundle C2: market_cap is derived from the market_cap/* tag (the
        # column was dropped — tag is source of truth). tags_by_entity is
        # already fetched above, so this adds zero queries.
        tags = tags_by_entity.get(row[0], [])
        mc_tag = next((t for t in tags if t.startswith("market_cap/")), None)
        market_cap = mc_tag.split("/", 1)[1] if mc_tag else None
        entity = {
            "name": row[0],
            "entity_type": row[1],
            "sector_classification": row[2],
            "market_cap": market_cap,
            "enhanced_tags": sorted(tags),
            "file_path": row[3],
        }
        entities.append(entity)

    # Total count reuses the same WHERE clause.
    cursor.execute(f"SELECT COUNT(*) FROM entities WHERE {where_clause}", params)  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
    total_count = cursor.fetchone()[0]

    _release_research_conn(conn)

    return jsonify(
        {
            "entities": entities,
            "total_count": total_count,
            "limit": limit,
            "offset": offset,
        }
    )


@app.route("/api/resolve")
def api_resolve():
    """Resolve an identifier (CIN, LEI, CIK, ISIN, LLPIN, alias) to its
    entity (ontology_convention_stack S3).

    Lookup order: the live CIN on entities (normalized), then the
    entity_identifiers registry (case-insensitive — alias values are
    free-form). Graceful degradation: on a DB predating S3 (no cin
    column / registry table) both probes miss and the route reports
    not-found rather than erroring.
    """
    from helpers.core.cin import normalize as cin_normalize

    identifier = (request.args.get("identifier") or "").strip()
    if not identifier:
        return jsonify({"error": "identifier query param required"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        entity = None
        if _research_has_column(conn, "entities", "cin"):
            row = cursor.execute(
                "SELECT name, entity_type, file_path FROM entities WHERE cin = ?",
                (cin_normalize(identifier),),
            ).fetchone()
            if row:
                entity = {
                    "name": row[0],
                    "entity_type": row[1],
                    "file_path": row[2],
                    "matched": "entities.cin",
                }
        if entity is None and _research_table_exists(conn, "entity_identifiers"):
            row = cursor.execute(
                "SELECT i.entity_name, i.identifier_type, e.entity_type, e.file_path "
                "FROM entity_identifiers i JOIN entities e ON e.name = i.entity_name "
                "WHERE i.identifier_value = ? COLLATE NOCASE",
                (identifier,),
            ).fetchone()
            if row:
                entity = {
                    "name": row[0],
                    "entity_type": row[2],
                    "file_path": row[3],
                    "matched": f"entity_identifiers.{row[1]}",
                }
    finally:
        _release_research_conn(conn)

    if entity is None:
        return jsonify({"identifier": identifier, "entity": None}), 404
    return jsonify({"identifier": identifier, "entity": entity})


def _flat_knn_map(q_vec, page_paths, store=None):  # type: ignore[no-untyped-def]
    """S2d (corpus_embeddings_scaling): whole-corpus cosine map from the
    aligned f32 matrix — the fallback of the fallback, used only when the
    vector mirror is unavailable. Same ``{file_path: similarity}`` contract as
    ``knn_similarities`` (global-rank semantics, accepted 2026-08-17).

    Staleness gate: the matrix ids must cover the whole candidate page —
    any page doc missing from the matrix means note_search moved ahead of
    the last rebuild refresh, so return None and let the page-local Python
    cosine loop run (hybrid must degrade, never 500 — never raise).
    """
    try:
        from helpers.core.embed_matrix import EmbedMatrixStore

        em = (store or EmbedMatrixStore()).load()
        id_set = set(em.ids)
        if not all(p in id_set for p in page_paths):
            return None
        return {fp: sim for fp, sim in em.top_k(q_vec, len(em.ids))}
    except Exception:  # noqa: S110  # matrix absent/stale/corrupt -> Python cosine
        return None


def _vec_row_key(row) -> str:
    """KNN key for a note_search result row. Sectioned rows (note
    sectioning, 2026-09-06) key as "{file_path}#{anchor}" — the mirror/matrix
    key rebuild_note_search.vec_row_key writes. Rows fetched from a
    pre-sectioning table carry NULL anchors and key by bare file_path —
    the shape their mirror was built with, still served between code deploy
    and the sectioned rebuild."""
    return f"{row[1]}#{row[8]}" if len(row) > 8 and row[8] is not None else row[1]


def _scored_rows(rows, q_vec, knn: dict[str, float] | None) -> list[tuple[int, Any, float]]:
    """Per-row cosine similarity, from the whole-corpus map when available.

    scored: list of (orig_index, row, similarity) — tuples keep the Row type
    through the re-rank (a dict would widen the row slot to the union of all
    value types). orig_index = BM25 position (rows arrive rank-sorted).

    Map path: similarity is the NOTE's best-section cosine (the map arrives
    pre-collapsed to file_path keys — see _hybrid_search_results); notes
    without a vec row (missing/invalid embedding) get 0.0, same contract as
    the Python path below.
    """
    import math

    from helpers.core.vec_codec import load_vec

    def _cosine(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(x * x for x in b))
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)

    out: list[tuple[int, Any, float]] = []
    for orig_index, row in enumerate(rows):
        if knn is not None:
            sim = knn.get(row[1], 0.0)
        else:
            # Choke-point decode (vec_codec.load_vec): post-blob-migration
            # rows are f32 BLOBs — a raw json.loads here returned None for
            # every row and silently zeroed the whole fallback similarity
            # column (third strike of this class; see unified_search
            # appendix 2026-09-12). load_vec also keeps pre-migration TEXT
            # rows working (the tolerant reader).
            vec = load_vec(row[4]) if row[4] else None
            sim = _cosine(q_vec, vec) if (q_vec and vec) else 0.0
        out.append((orig_index, row, sim))
    return out


def _cosine_positions(
    rows, knn: dict[str, float] | None, scored: list[tuple[int, Any, float]]
) -> dict[int, int]:
    """Cosine-leg position per page index: 0 = most similar.

    Map path (knn is not None): position = the NOTE's global cosine rank
    (best-section similarity, file_path-keyed). Page notes not in the map
    (only missing-embedding notes, since the map covers the whole corpus)
    rank after every hit; orig_index keeps their relative order
    deterministic. Their BM25 leg is unaffected.

    Fallback path: position within the page-local Python cosine ranking.
    """
    if knn is not None:
        knn_order = sorted(knn, key=lambda fp: knn[fp], reverse=True)
        knn_rank = {fp: pos for pos, fp in enumerate(knn_order)}
        worst = len(knn_order)
        return {idx: knn_rank.get(row[1], worst + idx) for idx, row in enumerate(rows)}
    cosine_order = sorted(scored, key=lambda t: t[2], reverse=True)
    return {idx: i for i, (idx, _r, _s) in enumerate(cosine_order)}


def _resolve_query_vec(conn, query: str) -> list[float] | None:
    """Embed the query on the INDEX's side of the asymmetry; None = degrade
    to BM25-only (embedder unavailable, or index/query vector spaces differ —
    mismatched dims would compute zip-truncated garbage cosine)."""
    try:
        import duckdb

        from helpers.maintenance.rebuild_note_search import (
            query_embedder,
            stored_embed_dims,
        )

        if isinstance(conn, duckdb.DuckDBPyConnection):
            # Sidecar stamp lives inside note_search_info (S1), not
            # research.db db_meta.
            try:
                stamp_row = conn.execute(
                    "SELECT value FROM note_search_info WHERE key = 'embed_model'"
                ).fetchone()
            except Exception:  # noqa: BLE001  # missing info table -> unstamped
                stamp_row = None
        else:
            # The backend follows the index stamp (notes_gemma_adoption S3): a
            # gemma-stamped index must be queried with gemma even when the
            # embedder env says otherwise. Unstamped -> None -> legacy path.
            # A db with no db_meta table at all is an unstamped index, NOT a
            # failure — the SELECT must not abort the whole resolver into a
            # silent BM25-only degrade.
            try:
                stamp_row = conn.execute(
                    "SELECT value FROM db_meta WHERE key = 'note_embed_model'"
                ).fetchone()
            except sqlite3.Error:  # no db_meta (hermetic/minimal db) -> unstamped
                stamp_row = None
        embed_q, _dims = query_embedder(stamp_row[0] if stamp_row else None)
        q_vec = embed_q(query)
        idx_dims = stored_embed_dims(conn)
        if idx_dims is not None and idx_dims != len(q_vec):
            return None  # index/query vector spaces differ -> BM25 only
        return q_vec
    except Exception:  # noqa: S110  # embedding unavailable -> fall back to BM25
        return None


def _note_best(knn: dict[str, float]) -> dict[str, float]:
    """Collapse a section-keyed KNN map to NOTE level (best-scoring section
    per file_path) — the cosine leg must rank a note by its BEST section, not
    by whatever section BM25 happened to surface on the page."""
    best: dict[str, float] = {}
    for key, sim in knn.items():
        fp = key.rsplit("#", 1)[0] if "#" in key else key
        if sim > best.get(fp, -2.0):
            best[fp] = sim
    return best


def _hit_dict(row, similarity: float | None) -> dict:
    """Render one search hit from the shared FTS row contract
    (doc_type, file_path, title, sector, [embedding], rank/snippet,
    section_title, anchor)."""
    return {
        "doc_type": row[0],
        "file_path": row[1],
        "title": row[2],
        "sector": row[3],
        "section_title": row[7],
        "snippet": row[6],
        "similarity": None if similarity is None else round(similarity, 6),
    }


def _search_schema(conn) -> tuple[bool, bool] | None:
    """Probe note_search's capabilities; None = table absent (caller 503s).

    DuckDB route note_search lives in a separate sidecar (search route
    returns 503 through the sidecar path), so a missing table here means
    the legacy SQLite FTS5 index is genuinely absent.

    Returns (has_embedding, has_sections): a pre-embedding schema lacks
    ``embedding`` (hybrid degrades to plain FTS rather than 500-ing on the
    column reference); a pre-sectioning schema lacks section_title/anchor
    and is served one-row-per-doc with NULL-filled section slots."""
    if not _research_table_exists(conn, "note_search"):
        return None
    has_embedding = _research_has_column(conn, "note_search", "embedding")
    has_sections = _research_has_column(conn, "note_search", "section_title")
    return has_embedding, has_sections


def _search_params() -> tuple[tuple[str, str, bool, int, int] | None, tuple | None]:
    """Parse /api/search's query params; on error returns (None, response)
    so the route can return the 400 directly."""
    q = request.args.get("q", "").strip()
    doc_type = request.args.get("type", "").strip()
    hybrid = request.args.get("hybrid", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    try:
        limit = int(request.args.get("limit", 20))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return None, (jsonify({"error": "limit/offset must be integers"}), 400)
    if not q:
        return None, (jsonify({"error": "missing required param 'q'"}), 400)
    return (q, doc_type, hybrid, limit, offset), None


def _merge_fill(rows: list, fetch, and_expr: str, or_expr: str, window: int) -> None:
    """AND page first; the OR expression fills the remainder, deduped by
    file_path (both legs paginate notes) — the candidate-generation
    AND-first/OR-fill policy (deep-probe lesson, 2026-09-06)."""
    if and_expr:
        rows.extend(fetch(and_expr))
    if len(rows) < window and or_expr != and_expr:
        seen = {r[1] for r in rows}
        for r in fetch(or_expr):
            if r[1] not in seen:
                rows.append(r)
                seen.add(r[1])


def _hybrid_search_results(conn, rows, query: str, limit: int, offset: int) -> list[dict]:
    """RRF-fuse BM25 rank with vector cosine over an FTS5 candidate page.

    ``rows`` are the FTS5 result rows (already ordered by BM25 `rank`) with the
    shape (doc_type, file_path, title, sector, embedding, rank, snippet). The
    page was fetched as the top ``limit+offset`` candidates so a global
    re-rank + slice preserves pagination semantics.

    Fusion is Reciprocal Rank Fusion (RRF): each doc's position in the BM25
    ranking and in the cosine ranking contribute ``1/(k + position)``, summed.
    This avoids score-calibration between two incommensurable scorers. Docs
    with a missing/invalid embedding get cosine-position 0 (ranked worst) but
    still contribute their BM25 score — a degraded embedding must not drop a
    strong lexical match off the page.

    A1 (2026-08-17; native store moved to a DuckDB sidecar 2026-11-05,
    duckdb_pure_stack S2): the cosine leg comes from a single KNN
    query over the vector mirror table (helpers/core.vec_search) instead of
    a Python loop that JSON-decodes and dot-products every page row.
    ``k=None`` sizes the KNN to the whole corpus so every page doc keeps
    its EXACT similarity value (float32 quantization differs from the
    Python cosine by <1e-7). One deliberate semantic refinement: the
    cosine leg's RANK is the doc's GLOBAL cosine rank, not its rank within
    the BM25 page — a doc's vector similarity no longer depends on which
    docs BM25 happened to surface. Benchmarked on the live 1,227-doc
    index: ~7ms whole-corpus KNN vs ~0.7ms for the page-bound Python loop;
    the ~7ms was accepted by the user (2026-08-17) for the global-rank
    semantics and the future-ready vector infrastructure (real embeddings,
    KNN-as-candidate generation). Any KNN-path failure (package missing,
    extension won't load, table absent) falls back to the original
    page-local Python cosine — hybrid must degrade, never 500.

    The query is embedded on the SAME side of the asymmetry as the index was:
    rebuild_note_search.query_embedder() resolves to embed_query of the local
    bge-small model when available (the index used embed_document of it), and
    to the pseudo-embedder otherwise. A vector-space mismatch — index rebuilt
    with a different model than the query side now resolves to — is detected
    via the stored dims and DEGRADES to BM25-only rather than computing
    zip-truncated garbage cosine over mismatched dimensions.
    """
    q_vec = _resolve_query_vec(conn, query)

    # A1: whole-corpus KNN first (k=None -> exact per-section similarities);
    # None result = unavailable (the old extension's k cap died with S2) ->
    # S2d flat-matrix leg -> Python cosine loop. Whatever map wins,
    # collapse it to NOTE level first: the cosine leg must rank a note by
    # its BEST-scoring section — the page row carries the BM25-best section,
    # whose cosine can be mediocre even when another section of the same
    # note is the corpus's best semantic match.
    knn: dict[str, float] | None = None
    if q_vec is not None:
        try:
            from helpers.core.vec_search import knn_similarities

            knn = knn_similarities(conn, q_vec, None, len(q_vec))
        except Exception:  # noqa: S110  # KNN unavailable -> Python cosine below
            knn = None
        if knn is None:
            knn = _flat_knn_map(q_vec, [_vec_row_key(r) for r in rows])
        if knn is not None:
            knn = _note_best(knn)

    scored = _scored_rows(rows, q_vec, knn)
    cos_pos = _cosine_positions(rows, knn, scored)

    k = 60  # standard RRF constant
    fused = []
    for idx, row, sim in scored:
        rrf = (1.0 / (k + idx + 1)) + (1.0 / (k + cos_pos[idx] + 1))
        fused.append((rrf, row, sim))
    fused.sort(key=lambda t: t[0], reverse=True)

    # Note sectioning: rows are SECTIONS; collapse to note level (best fused
    # score per file_path) BEFORE pagination — one note's many sections must
    # not crowd the result page, and offset/limit count notes.
    results: list[dict] = []
    seen_paths: set[str] = set()
    skipped = 0
    for _rrf, row, sim in fused:
        if row[1] in seen_paths:
            continue
        seen_paths.add(row[1])
        if skipped < offset:
            skipped += 1
            continue
        results.append(_hit_dict(row, sim))
        if len(results) >= limit:
            break
    return results


def _search_notes_duckdb(
    q: str,
    doc_type: str | None,
    hybrid: bool,
    limit: int,
    offset: int,
) -> tuple[list[dict], int] | None:
    """DuckDB note_search sidecar branch for /api/search.

    Returns (results, total_count), or None when the sidecar is absent or
    unusable — the caller then serves the legacy sqlite FTS5 path. Row
    tuples carry the same contract as the legacy path (doc_type, file_path,
    title, sector, embedding, score, snippet, section_title, anchor), so
    the shared fusion builders (_hybrid_search_results) run unchanged.

    Candidate generation (AND-first/OR-fill, native ``match_bm25`` + a
    Python <mark> snippet) lives in helpers/misc/note_query.py, where the
    sidecar build tests can exercise it without the Flask app.
    """
    from helpers.misc.duckdb_lock import open_read_only
    from helpers.misc.note_query import search_notes_duckdb

    sidecar = _NOTE_SEARCH_SIDECAR_PATH
    if not sidecar.exists():
        return None
    try:
        # Wire-routes if the sidecar ever joins the quack line-up; today it
        # is file-mode (duckdb_lock.open_read_only keeps that behaviour).
        conn = open_read_only(sidecar)
        conn.execute("INSTALL fts")  # noqa: S608  # constant
        conn.execute("LOAD fts")  # noqa: S608  # constant
    except Exception:  # noqa: BLE001  # absent/corrupt/locked -> legacy rollback
        return None

    try:
        contract, total_count = search_notes_duckdb(conn, q, limit + offset, 0, doc_type=doc_type)
        if hybrid and contract:
            results = _hybrid_search_results(conn, contract, q, limit, offset)
        else:
            results = [_hit_dict(row, None) for row in contract[offset : offset + limit]]
        return results, total_count
    except Exception as exc:  # bad query syntax -> 400 (not fallback)
        app.logger.info("duckdb search match error for q=%r: %s", q, exc)
        raise
    finally:
        conn.close()


def _sidecar_search_or_bad_request(
    q: str,
    doc_type: str | None,
    hybrid: bool,
    limit: int,
    offset: int,
):
    """Run the DuckDB sidecar branch of /api/search.

    Returns the JSON response, or None when the sidecar is absent/unusable
    (caller falls back to the legacy sqlite FTS5 path). Query-syntax errors
    are converted to a 400 response — legacy parity (the FTS5 path does the
    same for MATCH parse failures)."""
    try:
        ddb = _search_notes_duckdb(q, doc_type, hybrid, limit, offset)
    except Exception as exc:  # duckdb query syntax -> 400 like legacy FTS5
        app.logger.info("search MATCH error for q=%r: %s", q, exc)
        return jsonify({"error": f"invalid query syntax: {exc}"}), 400
    if ddb is None:
        return None
    results, total_count = ddb
    return jsonify(
        {
            "results": results,
            "total_count": total_count,
            "limit": limit,
            "offset": offset,
        }
    )


def _search_legacy_fts5(
    q: str,
    doc_type: str | None,
    hybrid: bool,
    limit: int,
    offset: int,
):
    """Legacy sqlite FTS5 branch of /api/search — used when the DuckDB
    sidecar is absent or unusable (see _sidecar_search_or_bad_request).
    Query-syntax errors are converted to a 400 response, never a 500.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Guard + capability probes: table absent -> 503; pre-embedding and
        # pre-sectioning schemas degrade instead of 500-ing on the column
        # references (see _search_schema).
        caps = _search_schema(conn)
        if caps is None:
            return jsonify(
                {
                    "error": "search index not built; run "
                    "helpers/maintenance/rebuild_note_search.py",
                }
            ), 503
        has_embedding, has_sections = caps
        if hybrid and not has_embedding:
            app.logger.info(
                "search hybrid requested but note_search lacks embedding "
                "column; degrading to FTS-only"
            )
            hybrid = False

        # Candidate generation: AND-first, OR-fill (deep-probe lesson,
        # 2026-09-06). Note sectioning made FTS5's implicit AND
        # section-scoped — a multi-term query now needs ONE section holding
        # every token where pre-sectioning one NOTE sufficed, starving
        # question-shaped queries to empty pages. The AND page (today's
        # precision behavior, quoted tokens via the doc-surface
        # fts_match_expr) is served first; only when it can't cover
        # limit+offset NOTES does the OR expression fill the remainder
        # (idf-weighted BM25 keeps rare tokens on top). Quoting also makes
        # user punctuation unparseable as FTS5 syntax (no more column-filter
        # misparses on hyphenated words). total_count always counts the OR
        # space — the full recall the endpoint can serve.
        from helpers.maintenance.rebuild_doc_search import fts_match_expr

        or_expr = fts_match_expr(q)
        # Same quoted tokens juxtaposed = implicit AND (tokens never contain
        # whitespace, so the joiner is the only " OR " in the string).
        and_expr = or_expr.replace(" OR ", " ") if or_expr else ""

        def _where(expr: str) -> tuple[list[str], list]:
            w = ["note_search MATCH ?"]
            p: list = [expr]
            if doc_type:
                w.append("doc_type = ?")
                p.append(doc_type)
            return w, p

        # Belt for future tokenizer changes: a MATCH expression SQLite still
        # rejects must 400, never 500.
        try:
            window = limit + offset  # both legs paginate notes in Python

            def _fetch(expr: str) -> list:
                where_parts, params = _where(expr)
                where_clause = " AND ".join(where_parts)
                if has_sections:
                    # Rows are SECTIONS; name-typed queries match every
                    # section row of a note (title prefixes each row), which
                    # would crowd the page down to a couple of notes. Dedup
                    # to NOTE level — best (lowest-rank) section per
                    # file_path. The inner LIMIT 1024 caps window input:
                    # FTS5 streams top-N in rank order (the window function
                    # would otherwise materialize the FULL OR match set —
                    # hundreds of ms on broad queries at 14.5k rows);
                    # 1024 ranked sections covers a 50-note page even at the
                    # corpus max of 148 sections/note. Nesting is forced by
                    # SQLite rules — snippet() only evaluates against the
                    # MATCH'ing subquery, and a window function can't appear
                    # in WHERE directly (the ROW_NUMBER alias is selected one
                    # level down).
                    cursor.execute(
                        "SELECT doc_type, file_path, title, sector, embedding, "  # noqa: S608  # parameterized; interpolated part is a `?`-clause list
                        "rank, snip, section_title, anchor FROM ("
                        "  SELECT doc_type, file_path, title, sector, embedding, "
                        "  rank, snip, section_title, anchor, "
                        "  ROW_NUMBER() OVER ("
                        "    PARTITION BY file_path ORDER BY rank"
                        "  ) AS rn"
                        "  FROM ("
                        "    SELECT doc_type, file_path, title, sector, "
                        "    embedding, rank, "
                        "    snippet(note_search, 4, '<mark>', '</mark>', '…', 12) AS snip, "
                        "    section_title, anchor"
                        f"    FROM note_search WHERE {where_clause}"  # noqa: S608  # parameterized; interpolated part is a `?`-clause list
                        "    ORDER BY rank LIMIT 1024"
                        "  )"
                        ") WHERE rn = 1 ORDER BY rank LIMIT ?",
                        params + [window],
                    )
                else:
                    # Pre-sectioning shape: one row per doc. Same column
                    # contract as the sectioned branch (embedding + rank for
                    # the fusion, both section columns NULL-filled; a table
                    # without embeddings NULLs that slot too).
                    emb_col = "embedding" if has_embedding else "NULL AS embedding"
                    cursor.execute(
                        "SELECT doc_type, file_path, title, sector, "  # noqa: S608  # parameterized; schema-conditional constant + `?`-clause list
                        f"{emb_col}, rank, "
                        "snippet(note_search, 4, '<mark>', '</mark>', '…', 12), "
                        "NULL AS section_title, NULL AS anchor "
                        f"FROM note_search WHERE {where_clause} "  # noqa: S608  # parameterized; interpolated part is a `?`-clause list / schema-conditional constant
                        "ORDER BY rank LIMIT ?",
                        params + [window],
                    )
                return cursor.fetchall()

            rows: list = []
            _merge_fill(rows, _fetch, and_expr, or_expr, window)
            or_where, or_params = _where(or_expr)
            cursor.execute(
                (
                    "SELECT COUNT(DISTINCT file_path) FROM note_search "  # noqa: S608  # parameterized; interpolated part is a `?`-clause list
                    f"WHERE {' AND '.join(or_where)}"
                ),
                or_params,
            )
            total_count = cursor.fetchone()[0]
        except Exception as exc:  # sqlite3.OperationalError on bad MATCH syntax
            app.logger.info("search MATCH error for q=%r: %s", q, exc)
            return jsonify(
                {
                    "error": f"invalid query syntax: {exc}",
                }
            ), 400

        if hybrid and rows:
            results = _hybrid_search_results(conn, rows, q, limit, offset)
        else:
            results = [_hit_dict(row, None) for row in rows[offset : offset + limit]]
        return jsonify(
            {
                "results": results,
                "total_count": total_count,
                "limit": limit,
                "offset": offset,
            }
        )
    finally:
        _release_research_conn(conn)


@app.route("/api/search")
def api_search():
    """Free-text search across ALL findata/ markdowns via the note_search index
    (native DuckDB FTS sidecar when present; legacy FTS5 research.db otherwise).

    Unlike /api/entities (which matches entity name + sector tag only), this
    searches the full *body* text of company notes, sector notes, super-sector
    notes, AND the newsletter corpora (The_Chatter, Points_And_Figures,
    The_PlotLines). It finds content the name/tag search structurally cannot —
    e.g. "shrimp feed" resolves to Avanti Feeds + a Points & Figures edition.

    Query params:
        q     (required) free-text query; FTS5 MATCH syntax (quoted phrases ok).
        type  (optional) filter to one doc_type: company | sector |
              super_sector | chatter | points_and_figures | plotlines.
        limit (default 20), offset (default 0).
        hybrid (optional) "1"/"true" — RRF-fuse the BM25 ranking with vector
              cosine similarity against each row's stored embedding. The query
              is embedded with the same pseudo-embedder the rebuild used by
              default, so out of the box this re-ranks by *lexical* proximity
              of the hash vectors; with real embeddings (embed_fn injected into
              rebuild_note_search) it becomes genuinely semantic. Degrades to
              pure FTS ranking when the embedding column is absent.

    Returns a polymorphic hit list (results include non-entity newsletters, so
    the key is `results`, not `entities`). Each hit carries a snippet() with
    <mark>-highlighted matches and a `similarity` (null unless hybrid=true).

    Errors: 400 on empty/ malformed q; 503 if no index exists (sidecar and
    legacy both absent).
    """
    parsed, err = _search_params()
    if err:
        return err
    # _search_params invariant: err is None <=> parsed set
    q, doc_type, hybrid, limit, offset = typing.cast(tuple, parsed)

    # DuckDB sidecar first (S1/S2): native FTS + the same fusion, identical
    # response shape. None = sidecar absent/unusable -> legacy sqlite FTS5.
    resp = _sidecar_search_or_bad_request(q, doc_type, hybrid, limit, offset)
    if resp is not None:
        return resp

    return _search_legacy_fts5(q, doc_type, hybrid, limit, offset)


# --------------------------------------------------------------------------- #
# /api/docs — browse + search the design/improvement docs under doc/           #
# --------------------------------------------------------------------------- #
# The docs corpus lives on disk (markdown + plain-text), NOT in the research
# DB, so the catalog/content routes read the filesystem directly. Search is
# served from the doc_search sidecar index (memory/doc_search.duckdb —
# DuckDB native FTS + per-section embeddings,
# helpers/maintenance/rebuild_doc_search.py) when it
# is present and fresh, degrading to the #107 linear scan otherwise; the
# sidecar is gitignored and structurally never touches research.db or the
# published snapshots (doc/local/ privacy).

_DOC_ROOT = Path(__file__).resolve().parent / "doc"
_DOC_EXTS = {".md", ".txt"}


def _iter_doc_files():
    """Yield (rel_path, full_path) for every browseable doc under doc/.

    Uses the project-root doc/ directory. Directory symlinks are followed
    (helpers.core.fs_walk — cycle-safe), so a git worktree's gitignored
    doc/local symlink lists identically to main's real directory, keeping
    the #107 walk+sort contract with rebuild_doc_search._iter_doc_files
    (both share that walker). Non-doc extensions and broken symlinks are
    skipped. Returns a stable (sorted) listing.
    """
    from helpers.core.fs_walk import iter_tree_files

    if not _DOC_ROOT.is_dir():
        return
    # Sort by POSIX string, NOT by Path: Path comparison is tuple-of-parts,
    # so doc/okf/frontmatter_keys.md ('schema' < 'schema.md', prefix rule)
    # would sort BEFORE doc/design/db_schema.md — contradicting the plain-string order
    # clients (and the API's own "sorted by path" contract) expect.
    for rel in sorted(
        p.relative_to(_DOC_ROOT).as_posix()
        for p in iter_tree_files(_DOC_ROOT)
        if p.suffix.lower() in _DOC_EXTS
    ):
        full = _DOC_ROOT / rel
        yield rel, full


def _doc_title(rel_path: str, full_path: Path) -> str:
    """Derive a human-readable title for a doc file.

    Priority: first Markdown heading line (`# ...`) → the filename stem
    (underscores → spaces). Plain-text files usually have no headings, so the
    filename stem is the sensible fallback.
    """
    try:
        for line in full_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
            # First non-empty line of a .txt file is often the title.
            if stripped and full_path.suffix.lower() == ".txt":
                return stripped[:120]
            if stripped:
                break
    except OSError:
        pass
    return Path(rel_path).stem.replace("_", " ")


def _resolve_doc_path(rel_path: str) -> Path | None:
    """Resolve a doc path to a safe absolute path inside doc/.

    Accepts BOTH forms: doc/-relative ("procedures/embeddings.md", the
    #107 catalog convention) and repo-rooted ("doc/procedures/
    embeddings.md", the doc_search index/CLI convention) — a leading
    `<doc-root-name>/` segment is stripped before resolution.

    Guards against path traversal (`../`, absolute paths, symlink escapes):
    the resolved path must stay within _DOC_ROOT and be a real file.
    """
    if not rel_path or "\x00" in rel_path:
        return None
    # Reject the lexical escapes BEFORE touching the filesystem. This is the
    # primary guard: `..` segments and absolute paths never reach resolve(),
    # so they cannot be laundered through a symlink.
    if rel_path.startswith("/") or rel_path.startswith("\\"):
        return None
    parts = Path(rel_path).parts
    if any(p == ".." for p in parts):
        return None
    strip = _DOC_ROOT.name + "/"
    if rel_path.startswith(strip):
        rel_path = rel_path[len(strip) :]
        if not rel_path:
            return None
    candidate = (_DOC_ROOT / rel_path).resolve()
    # Range review M4: the old check resolved the candidate and demanded it
    # sit under _DOC_ROOT.resolve(). In a git worktree `doc/local` is a
    # SYMLINK to main's real directory — outside this worktree — so every
    # one of the 67 `local/**` entries the catalog listed was refused by the
    # content route: a 404 for every entry. The catalog follows directory
    # symlinks on purpose (see _iter_doc_files), so the resolver has to
    # honour the same roots.
    #
    # Containment is still enforced, against every root the catalog can
    # legitimately serve from: _DOC_ROOT itself plus each symlinked
    # directory under it. A `doc/evil -> /etc` symlink would still be refused
    # unless something actually links there, which is the point — the set is
    # derived from the tree, not from the request.
    for root in _doc_serve_roots():
        try:
            candidate.relative_to(root)
            break
        except ValueError:
            continue
    else:
        return None
    if not candidate.is_file() or not candidate.exists():
        return None
    return candidate


def _doc_serve_roots() -> tuple[Path, ...]:
    """Resolved directories the doc routes may serve from.

    `_DOC_ROOT`, plus every directory symlinked beneath it. Computed by
    walking the tree the same way the catalog does, with a `(st_dev, st_ino)`
    cycle cut and a depth bound — the roots are derived from what is actually
    on disk, so this cannot be widened by a request.
    """
    roots: list[Path] = []
    base = _DOC_ROOT.resolve()
    roots.append(base)
    if not _DOC_ROOT.is_dir():
        return tuple(roots)
    seen = {(base.stat().st_dev, base.stat().st_ino)}
    stack: list[tuple[Path, int]] = [(_DOC_ROOT, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > 8:  # bound the walk; doc/ is not a symlink farm
            continue
        try:
            entries = sorted(os.scandir(cur), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=True):
                    continue
                st = entry.stat(follow_symlinks=True)
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            resolved = Path(entry.path).resolve()
            if not resolved.is_relative_to(base):
                # a symlink out of the tree — the catalog does list it, so
                # it IS a legitimate serve root
                roots.append(resolved)
            stack.append((Path(entry.path), depth + 1))
    return tuple(roots)


@app.route("/api/docs")
def api_docs():
    """Catalog of the design/improvement docs under doc/.

    Query params:
        q (optional) — substring filter on the path; case-insensitive.

    Returns: {"docs": [{"path", "name", "section", "title", "size_bytes",
    "mtime"}]} sorted by path. `path` is REPO-ROOTED (e.g.
    "doc/improvements/completed.md") so it resolves from the repo root —
    same convention as the doc_search index and CLI. `section` stays
    subdir-relative-to-doc/ ("" for top-level files).
    """
    q = request.args.get("q", "").strip().lower()
    docs = []
    for rel_path, full in _iter_doc_files():
        rooted = f"{_DOC_ROOT.name}/{rel_path}"
        if q and q not in rooted.lower():
            continue
        try:
            st = full.stat()
        except OSError:
            continue
        docs.append(
            {
                "path": rooted,
                "name": full.name,
                "section": str(Path(rel_path).parent) if Path(rel_path).parent != Path(".") else "",
                "title": _doc_title(rel_path, full),
                "size_bytes": st.st_size,
                "mtime": int(st.st_mtime),
            }
        )
    return jsonify({"docs": docs})


@app.route("/api/docs/content")
def api_docs_content():
    """Raw content of one doc (markdown or plain text).

    Query params:
        path (required) — doc/-relative ("procedures/embeddings.md") or
        repo-rooted ("doc/procedures/embeddings.md"); both resolve.

    Returns: {"path", "name", "section", "title", "content", "size_bytes",
    "mtime"} — `path` echoed in the canonical repo-rooted form. 404 on
    unknown or out-of-tree paths.

    The body is served raw and rendered client-side with marked.js (the
    frontend already loads it) so the browse view shows faithful formatting.
    """
    rel_path = request.args.get("path", "").strip()
    full = _resolve_doc_path(rel_path)
    if full is None:
        return jsonify({"error": f"no such doc: {rel_path!r}"}), 404
    try:
        content = full.read_text(encoding="utf-8")
        st = full.stat()
    except OSError:
        return jsonify({"error": "unable to read doc"}), 500
    doc_rel = full.relative_to(_DOC_ROOT.resolve())
    return jsonify(
        {
            "path": f"{_DOC_ROOT.name}/{doc_rel.as_posix()}",
            "name": full.name,
            "section": str(doc_rel.parent) if str(doc_rel.parent) != "." else "",
            "title": _doc_title(doc_rel.as_posix(), full),
            "content": content,
            "size_bytes": st.st_size,
            "mtime": int(st.st_mtime),
        }
    )


def _snippet(text: str, q: str, radius: int = 140) -> str:
    """First-match context window around the query, <mark>-wrapped.

    Mirrors the FTS5 snippet convention (literal `<mark>...</mark>` tags) so
    the frontend can reuse its existing highlightSnippet() escaping logic.
    Multi-word queries anchor the window on the first word that actually
    appears in the text.
    """
    words = [w for w in q.split() if w]
    anchor = next((w for w in words if w.lower() in text.lower()), None)
    if anchor is None:
        return text[: radius * 2].replace("\n", " ").strip()
    pos = text.lower().find(anchor.lower())
    start = max(0, pos - radius)
    end = min(len(text), pos + len(anchor) + radius)
    snippet = text[start:end].replace("\n", " ").strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    # Wrap the literal anchor substring in <mark> (first occurrence),
    # case-insensitively so "DuckDB" still matches a "duckdb" query.
    import re as _re

    snippet = _re.sub(
        _re.escape(anchor),
        lambda m: f"<mark>{m.group(0)}</mark>",
        snippet,
        count=1,
        flags=_re.IGNORECASE,
    )
    return snippet


def _docs_index_search(query: str, limit: int, offset: int, hybrid_on: bool):
    """Serve /api/docs/search from the doc_search sidecar; None -> scan.

    Read-only: opens its own short-lived connection to the doc_search
    sidecar (engine routed by suffix via rds.connect_doc_db;
    duckdb_sidecar_fold S1: memory/doc_search.duckdb)
    (module attrs are read at call time so tests can retarget them). Request
    handlers never write — a missing, stale, or corrupt index degrades to
    the #107 filesystem scan instead of failing.
    """
    try:
        from helpers.maintenance import rebuild_doc_search as rds

        if not Path(rds.DOC_DB).exists():
            return None
        conn = rds.connect_doc_db(read_only=True)
    except Exception:
        # Range review M11: the suppression comment here claimed a bound the
        # code did not make. A missing sidecar returns None and the CALLER
        # falls back to the scan, but this handler also swallowed every OTHER
        # failure — an ImportError, a schema change, a genuine bug in
        # rebuild_doc_search — with no log line anywhere. A search silently
        # degrading for a week is indistinguishable from a slow one.
        #
        # Degrading is still correct (a 500 on search is worse); being blind
        # to the cause is not. Log at WARNING so the class is visible.
        logging.getLogger(__name__).warning(
            "doc_search sidecar unavailable; falling back to scan", exc_info=True
        )
        return None
    try:
        if not rds.doc_index_ready(conn) or rds.doc_index_stale(conn):
            return None
        return rds.search_docs(conn, query, limit=limit, offset=offset, hybrid=hybrid_on)
    except Exception:
        logging.getLogger(__name__).warning(
            "doc_search sidecar query failed; falling back to scan", exc_info=True
        )
        return None
    finally:
        conn.close()


def _doc_scan_score(words: list[str], rel_path: str, low: str, title_low: str) -> int:
    """Naive word score of one doc for the filesystem-scan fallback: body
    word matches ×3, word-boundary prefixes ×2, title hits ×5, path hits ×4."""
    score = 0
    for w in words:
        score += 3 * low.count(f" {w} ")  # word match in body
        score += 2 * low.count(f" {w}")  # word-boundary substring
        score += 5 * title_low.count(w)  # in the title
        if w in rel_path.lower():
            score += 4  # in the path
    return score


def _docs_scan_fallback(q: str, limit: int):
    """The #107 filesystem scan behind ``api_docs_search``; stale=true when
    an index exists but no longer matches doc/ (probe best-effort — this
    path must not 500)."""
    stale = False
    try:
        from helpers.maintenance import rebuild_doc_search as rds

        if Path(rds.DOC_DB).exists():
            probe = rds.connect_doc_db(read_only=True)
            try:
                stale = rds.doc_index_ready(probe) and rds.doc_index_stale(probe)
            finally:
                probe.close()
    except Exception:  # noqa: S110  # probe failure must not 500 the search
        stale = False

    words = [w.lower() for w in q.split() if w]
    ranked: list[tuple[int, str, dict[str, str | int | None]]] = []
    for rel_path, full in _iter_doc_files():
        try:
            content = full.read_text(encoding="utf-8")
        except OSError:
            continue
        low = content.lower()
        title = _doc_title(rel_path, full)
        title_low = title.lower()
        score = _doc_scan_score(words, rel_path, low, title_low)
        if score <= 0:
            continue
        section = str(Path(rel_path).parent) if Path(rel_path).parent != Path(".") else ""
        doc_item = {
            "path": f"{_DOC_ROOT.name}/{rel_path}",
            "name": full.name,
            "section": section,
            "title": title,
            "section_title": "",
            "anchor": None,
            "snippet": _snippet(content, q),
            "score": score,
            "similarity": None,
        }
        # Carry the rank key (score, title_lower) as typed locals in the tuple
        # — dict-indexing (d["score"]) widens to `int | str` unions under ty.
        ranked.append((score, title.lower(), doc_item))
    # Sort by (desc score, asc title).
    ranked.sort(key=lambda t: (-t[0], t[1]))
    docs_out = [d for _score, _title, d in ranked[:limit]]
    return jsonify({"query": q, "mode": "scan", "stale": stale, "results": docs_out})


@app.route("/api/docs/search")
def api_docs_search():
    """Search the doc/ corpus — hybrid BM25 + cosine over the doc_search
    sidecar index (proposal: doc/improvements/proposals/
    doc_search_embeddings.md) when present and fresh, degrading to the #107
    filesystem scan otherwise.

    Query params:
        q (required) — free-text query. Tokens are FTS-quoted on the index
          path, so punctuation can never produce a syntax error; the scan
          path is a case-insensitive substring walk with naive word scoring.
        limit (default 25) — max results (clamped 1..100).
        hybrid (default on; hybrid=0 forces the lexical leg only — the
          eval BM25 baseline).

    Returns: {"query", "mode", "stale", "results": [{"path", "name",
    "section", "title", "section_title", "anchor", "snippet", "score"}]}
    sorted by descending score. mode is "hybrid" | "bm25" | "scan"; stale=
    true marks an index that exists but no longer matches doc/ (served by
    the scan). Index-path results are section-level with at most 2 chunks
    per file per page (diversification): each row deep-links by its anchor
    line. Tokens are OR-joined — question-shaped queries must not require
    every token to co-occur in one chunk.
    """
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "missing required param 'q'"}), 400
    try:
        limit = int(request.args.get("limit", 25))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    limit = max(1, min(limit, 100))
    hybrid_on = request.args.get("hybrid", "1") not in ("0", "false")

    indexed = _docs_index_search(q, limit, 0, hybrid_on)
    if indexed is not None:
        return jsonify(
            {
                "query": q,
                "mode": indexed["mode"],
                "stale": False,
                "results": indexed["results"][:limit],
            }
        )

    return _docs_scan_fallback(q, limit)


# Kinds present in the script_search sidecar (measured 2026-09-12:
# script 97 / test 164 / make 61 / ts 17). The ts rows are the
# corpus_uniformity S6 footprint — the proposal listed only four kinds and
# missed ts; the route serves what the index actually holds.
_SCRIPT_KINDS = ("script", "test", "make", "ts")


def _scripts_index_search(
    q: str, limit: int, offset: int, kind: str | None, area: str | None, hybrid_on: bool
) -> tuple[dict, bool] | None:
    """Answer from the script_search sidecar.

    Returns (result_dict, stale), or None when the route must 503 — a
    missing or unreadable index (the script_query CLI's hard-fail
    contract; scripts have no scan fallback, unlike doc/).
    """
    try:
        from helpers.maintenance import rebuild_script_search as rss

        if not Path(rss.SCRIPT_DB).exists():
            return None
        conn = rss.connect_script_db()
    except Exception:  # noqa: S110  # unreadable sidecar -> 503, never a 500
        return None
    try:
        if not rss.script_index_ready(conn):
            return None
        stale = rss.script_index_stale(conn)
        res = rss.search_scripts(
            conn, q, limit=limit, offset=offset, kind=kind, area=area, hybrid=hybrid_on
        )
        return res, stale
    except Exception:  # noqa: S110  # degraded sidecar must never 500 the search
        return None
    finally:
        conn.close()


@app.route("/api/scripts/search")
def api_scripts_search():
    """Search the script/test/make/TS index — hybrid BM25 + cosine
    over the script_search sidecar, wrapping the same search_scripts()
    core the script_query CLI wraps (proposal:
    doc/improvements/archive/ui/unified_search.md S1,
    completed.md #229).

    Query params:
        q (required) — free-text query. Tokens are FTS-quoted on the index
          path, so punctuation can never produce a syntax error.
        limit (default 25) — max results (clamped 1..100).
        offset (default 0) — pagination offset.
        kind (script|test|make|ts) — filter to one row kind.
        area — filter by area (core, misc, graph, web, views, ...).
        hybrid (default on; hybrid=0 forces the lexical leg only).

    Returns: {"query", "mode", "stale", "results": [{"path", "title",
    "kind", "area", "purpose", "snippet", "score", "similarity"}]}
    sorted by descending score; mode is "hybrid" | "bm25". A stale index
    still answers with stale: true (the CLI's warn-and-answer contract —
    slightly outdated knowledge beats none); a missing sidecar is 503
    with the rebuild command in the body.
    """
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "missing required param 'q'"}), 400
    try:
        limit = int(request.args.get("limit", 25))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    limit = max(1, min(limit, 100))
    try:
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return jsonify({"error": "offset must be an integer"}), 400
    if offset < 0:
        return jsonify({"error": "offset must be >= 0"}), 400
    kind = request.args.get("kind") or None
    if kind is not None and kind not in _SCRIPT_KINDS:
        return jsonify({"error": f"kind must be one of {_SCRIPT_KINDS}"}), 400
    area = request.args.get("area") or None
    hybrid_on = request.args.get("hybrid", "1") not in ("0", "false")

    answered = _scripts_index_search(q, limit, offset, kind, area, hybrid_on)
    if answered is None:
        return (
            jsonify(
                {
                    "error": "script_search index missing or unreadable",
                    "rebuild": ".venv/bin/python3 helpers/maintenance/rebuild_script_search.py",
                }
            ),
            503,
        )
    res, stale = answered
    return jsonify({"query": q, "mode": res["mode"], "stale": stale, "results": res["results"]})


@app.route("/api/entity/<path:entity_path>")
def api_entity_detail(entity_path):
    """API endpoint to get entity details including markdown content"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # Try to find entity by file_path or name. Bundle Q1: rewritten from a
    # single ``WHERE file_path = ? OR name = ?`` (which defeated both indexes
    # and did a full SCAN) to a UNION of two indexed SELECTs. The file_path
    # branch uses idx_entities_file_path; the name branch uses the PK.
    cursor.execute(
        """
        SELECT name, entity_type, sector_classification, file_path
        FROM entities WHERE file_path = ?
        UNION
        SELECT name, entity_type, sector_classification, file_path
        FROM entities WHERE name = ?
        LIMIT 1
    """,
        (entity_path, entity_path),
    )

    row = cursor.fetchone()
    if not row:
        _release_research_conn(conn)
        return jsonify({"error": "Entity not found"}), 404

    # Tags now live in the normalized entity_tags table.
    tags = [
        r[0]
        for r in conn.execute(
            "SELECT tag FROM entity_tags WHERE entity_name = ? ORDER BY tag",
            (row[0],),
        ).fetchall()
    ]

    # Bundle C2: market_cap derived from the market_cap/* tag (column dropped).
    mc_tag = next((t for t in tags if t.startswith("market_cap/")), None)
    market_cap = mc_tag.split("/", 1)[1] if mc_tag else None

    entity = {
        "name": row[0],
        "entity_type": row[1],
        "sector_classification": row[2],
        "market_cap": market_cap,
        "enhanced_tags": tags,
        "file_path": row[3],
    }

    _release_research_conn(conn)

    # Read markdown content
    try:
        project_root = Path(__file__).parent.resolve()
        full_path = (project_root / entity["file_path"]).resolve()
        # Defense in depth: file_path comes from the (trusted) DB, but verify
        # the resolved path stays under the project root before opening it.
        try:
            if not full_path.is_relative_to(project_root):
                return jsonify({"error": "Invalid file path"}), 400
        except OSError, ValueError:
            return jsonify({"error": "Invalid file path"}), 400
        if full_path.exists():
            with open(full_path, encoding="utf-8") as f:
                content = f.read()

            frontmatter, markdown_content = parse_yaml_frontmatter(content)
            entity["frontmatter"] = frontmatter
            entity["content"] = markdown_content
            entity["raw_content"] = content

            # Update enhanced_tags to include tags from YAML frontmatter as well
            yaml_tags = []
            if "tags" in frontmatter and isinstance(frontmatter["tags"], list):
                yaml_tags = frontmatter["tags"]

            # Combine database tags with YAML frontmatter tags, avoiding duplicates
            combined_tags = entity["enhanced_tags"].copy() if entity["enhanced_tags"] else []
            for tag in yaml_tags:
                if tag not in combined_tags:
                    combined_tags.append(tag)

            entity["enhanced_tags"] = combined_tags
        else:
            entity["content"] = "File not found"
            entity["raw_content"] = "File not found"
    except Exception as e:
        entity["content"] = f"Error reading file: {str(e)}"
        entity["raw_content"] = f"Error reading file: {str(e)}"

    return jsonify(entity)


# --- Quarkdown artifacts (quarkdown_web_serving_group_dossiers S1/S2) ---
_QUARKDOWN_OUT_ROOT = Path(__file__).resolve().parent / "outputs" / "quarkdown"
_PDF_INFLIGHT: set[str] = set()
_PDF_LOCK = threading.Lock()
_PROJECT_ROOT = Path(__file__).resolve().parent


def _entity_note_path(entity_path: str) -> Path | None:
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT file_path FROM entities WHERE file_path = ? OR name = ? LIMIT 1",
            (entity_path, entity_path),
        ).fetchone()
    finally:
        _release_research_conn(conn)
    if not row or not row[0]:
        return None
    full = (_PROJECT_ROOT / row[0]).resolve()
    if not full.is_relative_to(_PROJECT_ROOT) or not full.is_file():
        return None
    return full


def _company_pdf_cache(note: Path) -> tuple[Path, Path, str]:
    digest = hashlib.sha256(note.read_bytes()).hexdigest()[:16]
    cache_dir = _QUARKDOWN_OUT_ROOT / "company-pdf" / f"{note.stem}-{digest}"
    return cache_dir, cache_dir / "done.json", digest


def _ready_company_pdf(cache_dir: Path, marker: Path) -> Path | None:
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        pdf = cache_dir / data["pdf"]
    except OSError, ValueError, KeyError, TypeError:
        return None
    return pdf if pdf.is_file() else None


def _generate_company_pdf(note: Path, cache_dir: Path, marker: Path, digest: str) -> None:
    try:
        from helpers.misc import quarkdown_export as qe

        prepared = qe.prepare_project("company", [note], cache_dir)
        out_dir = prepared.project_dir.parent / "out"
        rc, log = qe.compile_project(prepared, pdf=True, out_dir=out_dir)
        pdfs = sorted(out_dir.rglob("*.pdf")) if out_dir.is_dir() else []
        chosen = next((p for p in pdfs if p.stem == note.stem), None) or (pdfs[0] if pdfs else None)
        if rc != 0 or chosen is None or "Cannot call function include" in log:
            app.logger.error("quarkdown company PDF failed for %s:\n%s", note, log[-2000:])
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps(
                {
                    "pdf": chosen.relative_to(cache_dir).as_posix(),
                    "hash": digest,
                    "out": str(out_dir),
                }
            ),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        app.logger.exception("quarkdown company PDF generation crashed for %s", note)
    finally:
        with _PDF_LOCK:
            _PDF_INFLIGHT.discard(digest)


@app.route("/api/entity/<path:entity_path>/pdf")
def api_entity_pdf(entity_path):
    """Quarkdown company-preset PDF for one note (cached artifact).

    200 application/pdf when ready; 202 {pending, hash} while a
    background generation runs (first request enqueues it); 404 when
    the entity has no readable note file.
    """
    note = _entity_note_path(entity_path)
    if note is None:
        return jsonify({"error": "no note file for entity"}), 404
    cache_dir, marker, digest = _company_pdf_cache(note)
    pdf = _ready_company_pdf(cache_dir, marker)
    if pdf is not None:
        return send_from_directory(
            pdf.parent,
            pdf.name,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"{note.stem}.pdf",
        )
    with _PDF_LOCK:
        fresh = digest not in _PDF_INFLIGHT
        if fresh:
            _PDF_INFLIGHT.add(digest)
    if fresh:
        threading.Thread(
            target=_generate_company_pdf,
            args=(note, cache_dir, marker, digest),
            daemon=True,
        ).start()
    return jsonify({"pending": True, "hash": digest}), 202


@app.route("/api/dossiers/<path:seed>")
def api_dossier_manifest(seed):
    """Bounded group manifest (no compile in the request path)."""
    try:
        depth = max(0, min(6, int(request.args.get("depth", 2))))
    except TypeError, ValueError:
        return jsonify({"error": "depth must be an integer"}), 400
    listed_only = request.args.get("listed_only") in ("1", "true")
    notes_only = request.args.get("notes_only") in ("1", "true")
    try:
        from helpers.misc import quarkdown_export as qe

        manifest = qe.resolve_group_members(
            seed, max_depth=depth, listed_only=listed_only, notes_only=notes_only
        )
    except LookupError:
        return jsonify({"error": f"seed not resolved: {seed!r}"}), 404
    except Exception:  # noqa: BLE001
        app.logger.exception("dossier manifest failed for %r", seed)
        return jsonify({"error": "dossier manifest unavailable"}), 503
    return jsonify(manifest)


@app.route("/group/<path:seed>")
def group_dossier_page(seed):
    """Group dossier page shell (data via /api/dossiers/<seed>)."""
    return render_template("group.html", seed=seed)


_DOCS_SITE_ROOT = _QUARKDOWN_OUT_ROOT / "docs-site"


@app.route("/docs-site/")
@app.route("/docs-site/<path:filename>")
def serve_docs_site(filename="index.html"):
    """S4 sidecar: serve a compiled Quarkdown docs-type HTML site.

    Convention: ``outputs/quarkdown/docs-site`` is the compiled site
    root (``index.html`` at its top) — compile with the docs preset
    and point this directory (or a symlink) at the emitted
    ``out/<docname>/`` tree. Serving over HTTP is what makes the
    docs-type built-in search work (it is inert from ``file://``).
    """
    if not _DOCS_SITE_ROOT.is_dir():
        return (
            jsonify({"error": "no docs site generated (outputs/quarkdown/docs-site missing)"}),
            404,
        )
    return send_from_directory(_DOCS_SITE_ROOT, filename)


@app.route("/api/sectors")
def api_sectors():
    """API endpoint to get all sectors"""
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT DISTINCT sector_classification
        FROM entities
        WHERE sector_classification IS NOT NULL
        AND entity_type = 'company'
        ORDER BY sector_classification
    """)

    sectors = [row[0] for row in cursor.fetchall()]

    # Also get sector entities
    cursor.execute("""
        SELECT name, file_path
        FROM entities
        WHERE entity_type = 'sector'
        ORDER BY name
    """)

    sector_entities = []
    global _SECTOR_ENTITY_CACHE
    with _SECTOR_ENTITY_LOCK:
        cursor.execute("""
            SELECT name, file_path
            FROM entities
            WHERE entity_type = 'sector'
            ORDER BY name
        """)
        sector_rows = cursor.fetchall()
        # Content signature: (mtime_ns, size) per existing file. Computing it
        # is cheap (~1ms for ~42 files) and any on-disk edit auto-invalidates.
        sig = []
        for row in sector_rows:
            full_path = Path(__file__).parent / row[1]
            if full_path.exists():
                st = full_path.stat()
                sig.append((st.st_mtime_ns, st.st_size))
        sig = tuple(sig)
        if _SECTOR_ENTITY_CACHE is not None and _SECTOR_ENTITY_CACHE[0] == sig:
            sector_entities = _SECTOR_ENTITY_CACHE[1]
        else:
            for row in sector_rows:
                try:
                    full_path = Path(__file__).parent / row[1]
                    if full_path.exists():
                        with open(full_path, encoding="utf-8") as f:
                            content = f.read()
                        frontmatter, markdown_content = parse_yaml_frontmatter(content)
                        sector_entities.append(
                            {
                                "name": row[0],
                                "file_path": row[1],
                                "frontmatter": frontmatter,
                                "content": markdown_content,
                            }
                        )
                except Exception:
                    sector_entities.append(
                        {
                            "name": row[0],
                            "file_path": row[1],
                            "frontmatter": {},
                            "content": "Error reading file",
                        }
                    )
            _SECTOR_ENTITY_CACHE = (sig, sector_entities)

    _release_research_conn(conn)

    # Bundle M4: super-sector hierarchy. Returns the 9 super-sector groupings
    # with their child sectors, sourced from the belongs_to edges. Additive —
    # the existing `classifications` (flat sector list) and `sector_entities`
    # keys are unchanged for backward compatibility.
    super_sectors = _super_sector_hierarchy()

    return jsonify(
        {
            "classifications": sectors,
            "sector_entities": sector_entities,
            "super_sectors": super_sectors,
        }
    )


@app.route("/api/stats")
def api_stats():
    """API endpoint to get database statistics"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # Get entity counts by type
    cursor.execute("SELECT entity_type, COUNT(*) FROM entities GROUP BY entity_type")
    entity_counts = dict(cursor.fetchall())

    # Get sector counts
    cursor.execute("""
        SELECT sector_classification, COUNT(*)
        FROM entities
        WHERE sector_classification IS NOT NULL
        AND entity_type = 'company'
        GROUP BY sector_classification
        ORDER BY COUNT(*) DESC
        LIMIT 10
    """)
    top_sectors = dict(cursor.fetchall())

    # Get market cap counts. Bundle C2: the entities.market_cap column was
    # dropped; the market_cap/* tag is the source of truth. Strip the tag
    # prefix and group by the resulting value.
    cursor.execute("""
        SELECT cap, COUNT(*) FROM (
          SELECT e.name,
                 substr(MIN(t.tag), length('market_cap/')+1) AS cap
          FROM entities e
          JOIN entity_tags t ON t.entity_name = e.name AND t.tag LIKE 'market_cap/%'
          WHERE e.entity_type = 'company'
          GROUP BY e.name
        ) GROUP BY cap
    """)
    market_cap_counts = dict(cursor.fetchall())

    _release_research_conn(conn)

    return jsonify(
        {
            "entity_counts": entity_counts,
            "top_sectors": top_sectors,
            "market_cap_counts": market_cap_counts,
            "total_entities": sum(entity_counts.values()),
        }
    )


# --------------------------------------------------------------------------- #
# Graph API routes (DuckDB, design §9 / §12 Phase 3 item 2)                    #
# --------------------------------------------------------------------------- #
# These wrap helpers/graph/query.py for browser consumption. The connection is
# held in get_graph_connection() and reused across requests (design §9). All
# <path:name> params are resolved case-insensitively to the canonical entity
# name via _resolve_entity_or_404 before being handed to the graph layer.


@app.teardown_request
def _close_request_graph_connection(exc):  # noqa: ARG001  # Flask passes the exception
    """Release the request's graph connection (CONC-1 + perf_followon item 2).

    The request leased its own read-only connection (get_graph_connection).
    A healthy one goes back to the idle pool (amortises the served-store
    secret/ATTACH + extension loads across sequential requests); anything
    this request broke, or a pool beyond its cap, is closed here. The idle
    TTL in _pool_borrow keeps releasing DuckDB read locks promptly for an
    external rebuild, which is why this hook existed.
    """
    con = g._graph_con if hasattr(g, "_graph_con") else None
    if con is None:
        return
    g._graph_con = None
    if exc is not None:
        # The request is unwinding with an error — do not re-serve a
        # connection whose session state may be mid-statement.
        _pool_close_quietly(con)
        return
    _pool_return(con)


@app.teardown_request
def _close_request_research_connection(exc):  # noqa: ARG001  # Flask passes the exception
    """Close the request's shared research connection (S4,
    sql_read_path_followups_2026_12_12).

    get_db_connection leases one read-only connection per request on
    flask.g; every helper in that request reuses it instead of reopening
    the store. Closed here exactly once, on the error path too — a
    connection this request broke is never re-served, and nothing is held
    between requests (the same release-the-read-lock rule the graph pool's
    teardown enforces).
    """
    con = g.pop("_research_con", None)
    if con is None:
        return
    try:
        con.close()
    except Exception as e:  # noqa: BLE001  # teardown must never raise
        app.logger.warning("research connection close failed: %s", e)


@app.after_request
def _graph_cache_headers(response):
    """Add ETag + Cache-Control to GET /api/graph/* responses (Bundle C4).

    The DuckDB cache is immutable between explicit POST /api/graph/refresh
    calls, so the architecture is HTTP-cache-friendly by design. An ETag
    derived from _build_meta.built_at lets browsers absorb repeat traffic as
    a free 304; refresh bumps built_at, invalidating every cached response.

    Policy: ``Cache-Control: no-cache`` — the browser MUST revalidate every
    request (sends If-None-Match), but the server returns 304 when the ETag
    matches. This favours correctness over stale-serving: data can change
    only via refresh, and a 304 is as cheap as a stale hit would be.

    Scoped to /api/graph/* GET 200s only. Non-graph routes, errors, and
    write methods are passed through untouched. If the ETag can't be derived
    (cold cache), the response gets Cache-Control but no ETag (worst case:
    no 304s, identical to pre-C4 behaviour).
    """
    if (
        request.method == "GET"
        and request.path.startswith("/api/graph/")
        and response.status_code == 200
    ):
        response.headers["Cache-Control"] = "no-cache"
        etag = _graph_build_etag()
        if etag is not None:
            response.headers["ETag"] = etag
            # If-None-Match match check. Our ETag is weak (W/"..."); the bare
            # token between the quotes is what contains_weak() compares.
            bare = etag.split('"', 2)[1] if '"' in etag else etag
            if request.if_none_match.contains_weak(bare):
                # Strip the body; 304 must be empty per RFC 7232 §4.1.
                empty = make_response("", 304)
                empty.headers["ETag"] = etag
                empty.headers["Cache-Control"] = "no-cache"
                return empty
    return response


@app.after_request
def _static_bundle_cache_headers(response):
    """Force revalidation of the committed JS bundles (ts_contract_hardening S4).

    The bundles are rebuilt on frontend deploys while their URLs stay
    constant, so a browser heuristic freshness window can serve yesterday's
    bundle against today's API — the stale-bundle window (concern D). Policy:
    ``Cache-Control: no-cache``, mirroring the /api/graph/* handler above —
    the browser MUST revalidate instead of trusting a stale local copy.

    Scoped to GET /static/*.bundle.js 200s; everything else passes through.
    """
    if (
        request.method == "GET"
        and request.path.startswith("/static/")
        and request.path.endswith(".bundle.js")
        and response.status_code == 200
    ):
        response.headers["Cache-Control"] = "no-cache"
    return response


def _entity_file_path(name: str) -> str | None:
    """Return file_path for an entity name, or None. Used so the UI can link
    from a graph node straight to /entity/<path>."""
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT file_path FROM entities WHERE name = ? COLLATE NOCASE",
            (name,),
        ).fetchone()
    finally:
        _release_research_conn(conn)
    return row["file_path"] if row else None


@app.route("/api/graph/peers/<path:name>")
def api_graph_peers(name: str):
    """Companies that compete with `name` (competes_with, symmetric).

    Carries ``core_periphery`` (the focal company's persisted coreness) and
    ``shared_hyperedges`` (``{peer: n}`` over hyperedges with ``>= min_k``
    members) as annotations (polyadic_adoption S3); both degrade to
    ``None`` / ``{}`` when the store has neither."""
    min_k = _hyper_min_k_or_400()
    company = _resolve_entity_or_404(name)
    try:
        from helpers.graph.query import peers

        result = peers(get_graph_connection(), company)
    except Exception as e:
        app.logger.exception("graph peers failed for %r", company)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    payload = {"company": company, "peers": result}
    payload.update(_hyper_features(company, result, min_k=min_k))
    return jsonify(payload)


@app.route("/api/graph/neighbors/<path:name>")
def api_graph_neighbors(name: str):
    """Ego-network bundle for `name`. Branches on entity_type:

      - company → sector, peers, JV partners, group siblings, acquisitions,
        parent (subsidiary_of), suppliers, customers.
      - sector  → member companies (with optional market_cap filter), size,
        and market-cap distribution. The UI renders the sector as the focal
        node with one edge per member.

    Query params:
      - `as_of` (optional YYYY / YYYY-MM / YYYY-MM-DD): filters out edges
        that weren't valid at the given date. NULL valid_from is treated
        as always-valid. Today only `acquired` edges carry valid_from;
        structural edges survive.
      - `market_cap` (sector focal only): narrows members.

    One round trip gives the UI everything it needs to render the focal node
    plus its 1-hop neighbourhood."""
    canonical, entity_type = _resolve_entity_with_type_or_404(name)
    as_of = _parse_as_of_or_400()

    if entity_type == "sector":
        return _sector_neighbors_bundle(canonical)
    # Bundle M4: super_sector → its child sectors; sub_sector → its parent
    # sector. Falls through to the company bundle for any other type.
    if entity_type == "super_sector":
        return _super_sector_neighbors_bundle(canonical)
    if entity_type == "sub_sector":
        return _sub_sector_neighbors_bundle(canonical)
    # D4: theme → its exposed member companies (cross-sector). Themes cut
    # across sectors, so membership is via the exposed_to edge, not part_of.
    if entity_type == "theme":
        return _theme_neighbors_bundle(canonical)
    return _company_neighbors_bundle(canonical, as_of=as_of)


def _company_neighbors_bundle(company: str, as_of: str | None = None):
    """Build the ego-network bundle for a company focal node.

    `as_of` (ISO date or None) threads the temporal filter into every
    wrapper call.

    Uses the coalesced single-round-trip `company_neighbors_bundle` (Bundle C1)
    instead of seven serial GRAPH_TABLE queries: ~9ms vs ~45ms on the live
    graph. The response shape is unchanged.
    """
    try:
        from helpers.graph.query import company_neighbors_bundle

        con = get_graph_connection()
        bundle = company_neighbors_bundle(con, company, as_of=as_of)
    except Exception as e:
        app.logger.exception("graph neighbors failed for %r", company)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    # polyadic_adoption S3: scalar annotations on the coalesced bundle — the
    # 10-arm UNION ALL above is untouched; these come from the research store.
    bundle.update(_hyper_features(company, _bundle_names(bundle), min_k=_hyper_min_k_or_400()))
    return jsonify(
        {
            "entity_type": "company",
            "company": company,
            "as_of": as_of,
            "file_path": _entity_file_path(company),
            **bundle,
        }
    )


def _sector_neighbors_bundle(sector: str):
    """Build the ego-network bundle for a sector focal node.

    Returns the sector's member companies plus aggregate stats. Caps the
    members list at a sensible size to keep the response payload manageable
    for large sectors (Automotive has 86 members; rendering all of them as
    a cytoscape ego-network works but feels cluttered — the UI can opt to
    show a subset and link to /api/graph/sector/<name> for the full list).

    Bundle K2: members + market_cap come from ONE DuckDB GRAPH_TABLE
    (sector_members_with_market_cap), not two hops. The market-cap bucketize
    is done in Python from that single result set, preserving the
    "sum(buckets) == member_count" invariant the old cross-DB hop documented
    (DuckDB graph edges vs the SQLite column can drift — Bundle E5).
    """
    market_cap = request.args.get("market_cap") or None
    try:
        from helpers.graph.query import sector_members_with_market_cap

        con = get_graph_connection()
        pairs = sector_members_with_market_cap(con, sector, market_cap=market_cap)
    except Exception as e:
        app.logger.exception("graph sector-members failed for %r", sector)
        return jsonify({"error": f"graph query failed: {e}"}), 500

    members = [name for name, _ in pairs]
    # Bucketize market_cap from the same DuckDB result set (one source, one
    # trip). None/empty -> 'unknown' to match the old SQLite GROUP BY shape.
    market_cap_counts: dict[str, int] = {}
    for _, cap in pairs:
        key = cap or "unknown"
        market_cap_counts[key] = market_cap_counts.get(key, 0) + 1

    return jsonify(
        {
            "entity_type": "sector",
            "sector": sector,
            "file_path": _entity_file_path(sector),
            "members": members,
            "member_count": len(members),
            "market_cap_counts": market_cap_counts,
        }
    )


def _theme_neighbors_bundle(theme: str):
    """Ego-network bundle for a cross-sector theme focal node (D4).

    Returns the theme's exposed member companies. Themes cut across the GICS
    hierarchy (China+1 = Electronics + EMS + Pharma API + Textiles), so
    membership comes from the exposed_to edge, not part_of. Unlike a sector,
    a theme has no market_cap dimension — members are simply companies whose
    notes carry the theme's signal. Use the /api/graph/sector/<name> shape for
    a sector; this is the cross-sector analogue.
    """
    try:
        from helpers.graph.query import theme_members

        con = get_graph_connection()
        members = theme_members(con, theme)
    except Exception as e:
        app.logger.exception("graph theme-members failed for %r", theme)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify(
        {
            "entity_type": "theme",
            "theme": theme,
            "file_path": _entity_file_path(theme),
            "members": members,
            "member_count": len(members),
        }
    )


def _super_sector_neighbors_bundle(super_sector: str):
    """Ego-network bundle for a super_sector focal node (Bundle M4).

    Returns the super-sector's child sectors (via the belongs_to hierarchy).
    No company members directly — those are reached 2 hops down (sector ->
    company); callers compose via /api/graph/sector/<name> per child.
    """
    try:
        from helpers.graph.query import sectors_in_super

        con = get_graph_connection()
        children = sectors_in_super(con, super_sector)
    except Exception as e:
        app.logger.exception("graph super-sector-children failed for %r", super_sector)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify(
        {
            "entity_type": "super_sector",
            "super_sector": super_sector,
            "file_path": _entity_file_path(super_sector),
            "sectors": children,
            "sector_count": len(children),
        }
    )


def _sub_sector_neighbors_bundle(sub_sector: str):
    """Ego-network bundle for a sub_sector focal node (Bundle M4).

    Returns the parent sector this sub-category belongs to. A sub_sector is
    a facet within a sector (e.g. Metals -> "Iron and Steel"), so its only
    hierarchy edge points upward to the sector.
    """
    try:
        # belongs_to for a sub_sector points to its parent SECTOR (not a
        # super_sector). Read the SQLite edge directly — the DuckDB
        # super_sector_of helper expects a sector source, but a sub_sector's
        # belongs_to target is a sector, so we read it explicitly here.
        conn = get_db_connection()
        parent = conn.execute(
            "SELECT target FROM graph_edges WHERE source=? AND edge_type='belongs_to' LIMIT 1",
            (sub_sector,),
        ).fetchone()
        parent_name = parent[0] if parent else None
        _release_research_conn(conn)
    except Exception as e:
        app.logger.exception("graph sub-sector-parent failed for %r", sub_sector)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify(
        {
            "entity_type": "sub_sector",
            "sub_sector": sub_sector,
            "parent_sector": parent_name,
        }
    )


@app.route("/api/events/<path:name>")
def api_events(name: str):
    """D7 — the timeline for one entity, ordered by event_date.

    Returns every event row for ``name`` (acquisitions, JVs, guidance,
    management changes) as a date-ordered list — the temporal spine the
    roadmap proposed. Dated events come first (oldest -> newest); undated
    events (many management changes / some guidance) sort last by id so they
    remain visible rather than silently dropped. Optional ``?event_type=``
    narrows to one type. Resolves the name case-insensitively against
    entities.name (works for any entity that has events, though events are
    company-scoped today)."""
    canonical, entity_type = _resolve_entity_with_type_or_404(name)
    event_type = request.args.get("event_type", "").strip() or None

    conn = get_db_connection()
    try:
        params: list = [canonical]
        type_clause = ""
        if event_type:
            type_clause = " AND event_type = ?"
            params.append(event_type)
        rows = conn.execute(
            f"""
            SELECT event_type, event_date, period, date_precision, magnitude,
                   counterparty, source_quote, as_of_edition
            FROM events
            WHERE entity = ?
            {type_clause}
            ORDER BY event_date IS NULL, event_date, id
            """,  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            params,
        ).fetchall()
    finally:
        _release_research_conn(conn)

    events = [
        {
            "event_type": r["event_type"],
            "event_date": r["event_date"],
            "period": r["period"],
            "date_precision": r["date_precision"],
            "magnitude": r["magnitude"],
            "counterparty": r["counterparty"],
            "source_quote": r["source_quote"],
            "as_of_edition": r["as_of_edition"],
        }
        for r in rows
    ]
    return jsonify(
        {
            "entity": canonical,
            "entity_type": entity_type,
            "file_path": _entity_file_path(canonical),
            "event_count": len(events),
            "events": events,
        }
    )


@app.route("/api/graph/shortest")
def api_graph_shortest():
    """Shortest path between two entities across all edge types (undirected).

    Query params: a, b (both required), max_hops (optional, default 5),
    as_of (optional YYYY / YYYY-MM / YYYY-MM-DD — temporal filter)."""
    a = request.args.get("a", "").strip()
    b = request.args.get("b", "").strip()
    if not a or not b:
        return jsonify({"error": "both 'a' and 'b' query params are required"}), 400
    # Validate max_hops BEFORE entity resolution so a malformed value is
    # reported as 400 regardless of whether the entities exist.
    try:
        max_hops = int(request.args.get("max_hops", "5"))
    except ValueError:
        return jsonify({"error": "max_hops must be an integer"}), 400
    # Cap at the graph diameter (8, sql_capability_unlocks B3): with the BFS
    # implementation cost is linear per hop, so the cap's job is semantic —
    # beyond the diameter every pair is reachable and "shortest path" stops
    # discriminating. No existing caller passes an explicit max_hops.
    if max_hops < 1 or max_hops > 8:
        return jsonify({"error": "max_hops must be between 1 and 8 (the graph diameter)"}), 400
    as_of = _parse_as_of_or_400()
    a_canon = _resolve_entity_or_404(a)
    b_canon = _resolve_entity_or_404(b)
    try:
        from helpers.graph.query import shortest_path

        path = shortest_path(
            get_graph_connection(),
            a_canon,
            b_canon,
            max_hops,
            edge_label=None,
            as_of=as_of,
        )
    except Exception as e:
        app.logger.exception("graph shortest failed a=%r b=%r", a_canon, b_canon)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    if path is None:
        return jsonify(
            {
                "source": a_canon,
                "target": b_canon,
                "path": None,
                "hops": None,
                "as_of": as_of,
            }
        )
    return jsonify(
        {
            "source": a_canon,
            "target": b_canon,
            "path": [{"name": n, "hop": h} for n, h in path],
            "hops": path[-1][1] if path else 0,
            "as_of": as_of,
        }
    )


@app.route("/api/graph/country/<path:name>")
def api_graph_country(name: str):
    """Companies listed in one country (snapshot_trust_country_exposure S4,
    over the #219 country layer).

    Resolves the country case-insensitively against ``v_country.name``
    ('india', 'usa', ...). Optional ``?market_cap=`` narrows to one bucket."""
    from helpers.graph.query import country_companies

    con = get_graph_connection()
    market_cap = request.args.get("market_cap", "").strip() or None
    rows = country_companies(con, name, market_cap=market_cap)
    if rows is None:
        return jsonify({"error": f"unknown country: {name}"}), 404
    return jsonify({"country": name, "count": len(rows), "companies": rows})


@app.route("/api/graph/exposure")
def api_graph_exposure():
    """Country exposure views (S4): per-country listing totals with the
    market-cap histogram, plus the country x sector matrix. Optional
    ``?country=`` / ``?sector=`` narrow the returned slices."""
    from helpers.graph.query import country_exposure_bundle

    con = get_graph_connection()
    bundle = country_exposure_bundle(con)
    country = request.args.get("country", "").strip().lower()
    sector = request.args.get("sector", "").strip().lower()
    if country:
        bundle["countries"] = [r for r in bundle["countries"] if r["country"].lower() == country]
        bundle["matrix"] = [r for r in bundle["matrix"] if r["country"].lower() == country]
    if sector:
        bundle["matrix"] = [r for r in bundle["matrix"] if r["sector"].lower() == sector]
    return jsonify(bundle)


@app.route("/api/graph/semantic/<path:name>")
def api_graph_semantic(name: str):
    """Semantic neighbours for `name` via vector embeddings (VSS).

    Finds companies with embeddings most similar to `name` using cosine
    similarity over the DuckDB `v_embeddings` table (populated by
    `helpers/graph/embeddings.py`). Mirrors the `semantic-neighbors` CLI
    command (deferred N5 item).

    Query params:
      - `k` (default 10): number of neighbours to return (clamped >= 0).
      - `metric` (default "cosine"): "cosine" or "ip".
      - `cross_sector` (default false): exclude same-sector companies.

    Returns 404 if the entity is unknown. Returns an empty `neighbors` list
    when embeddings aren't populated or the reference company has no
    embedding (matches the CLI's no-results behaviour, not an error).
    """
    company = _resolve_entity_or_404(name)
    try:
        k = int(request.args.get("k", "10"))
    except ValueError:
        return jsonify({"error": "k must be an integer"}), 400
    if k < 0:
        return jsonify({"error": "k must be non-negative"}), 400
    metric = request.args.get("metric", "cosine")
    if metric not in ("cosine", "ip"):
        return jsonify({"error": "metric must be 'cosine' or 'ip'"}), 400
    cross_sector = request.args.get("cross_sector", "false").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        from helpers.graph.query import semantic_neighbors

        results = semantic_neighbors(
            get_graph_connection(),
            company,
            k=k,
            metric=metric,
            cross_sector=cross_sector,
        )
    except Exception as e:
        app.logger.exception("graph semantic failed for %r", company)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify(
        {
            "company": company,
            "k": k,
            "metric": metric,
            "cross_sector": cross_sector,
            "neighbors": [{"name": n, "sector": s, "similarity": sim} for n, s, sim in results],
        }
    )


@app.route("/api/graph/similar/<path:note_path>")
def api_graph_similar(note_path: str):
    """Notes most similar to a note, by embedding cosine (v_note_embeddings).

    sql_capability_unlocks A4: read-only GET over the similar_notes
    wrapper. `note_path` is a findata-relative markdown path, e.g.
    `Companies/Agriculture/Avanti_Feeds.md`.

    Query params:
      - `k` (default 10): number of neighbours (clamped >= 0).
      - `doc_type` (optional): restrict candidates to one doc_type
        ('company', 'sector', 'chatter', ...).

    Returns 404 for an unknown/unembedded note (parity with the other
    graph routes); empty `neighbors` when the note is the only one.
    """
    try:
        k = int(request.args.get("k", "10"))
    except ValueError:
        return jsonify({"error": "k must be an integer"}), 400
    if k < 0:
        return jsonify({"error": "k must be non-negative"}), 400
    doc_type = request.args.get("doc_type") or None
    # Accept both a findata-relative and a repo-relative path form; the
    # wrapper keys on the exact note_search file_path ('findata/...').
    if not note_path.startswith("findata/"):
        note_path = f"findata/{note_path}"
    try:
        from helpers.graph.query import similar_notes

        results = similar_notes(get_graph_connection(), note_path, k=k, doc_type=doc_type)
    except Exception as e:
        app.logger.exception("graph similar failed for %r", note_path)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    if results is None:
        return jsonify({"error": f"no embedded note for path: {note_path}"}), 404
    return jsonify(
        {
            "note": note_path,
            "k": k,
            "doc_type": doc_type,
            "neighbors": [{"file_path": p, "title": t, "similarity": sim} for p, t, sim in results],
        }
    )


@app.route("/api/graph/edition_companies")
def api_graph_edition_companies():
    """Companies most similar to an edition (newsletter) note.

    sql_capability_unlocks A4: read-only GET over the edition_companies
    wrapper — the edge-free reverse of cited_in. `edition` is resolved by
    exact title, full path, or filename stem (with or without .md).

    Query params:
      - `edition` (required): edition title or file stem.
      - `k` (default 10): number of companies (clamped >= 0).

    Returns 404 for an unresolvable edition.
    """
    edition = request.args.get("edition", "").strip()
    if not edition:
        return jsonify({"error": "'edition' query param is required"}), 400
    try:
        k = int(request.args.get("k", "10"))
    except ValueError:
        return jsonify({"error": "k must be an integer"}), 400
    if k < 0:
        return jsonify({"error": "k must be non-negative"}), 400
    try:
        from helpers.graph.query import edition_companies

        results = edition_companies(get_graph_connection(), edition, k=k)
    except Exception as e:
        app.logger.exception("graph edition_companies failed for %r", edition)
        return jsonify({"error": f"graph query failed: {e}"}), 500
    if results is None:
        return jsonify({"error": f"no edition note matches: {edition}"}), 404
    return jsonify(
        {
            "edition": edition,
            "k": k,
            "companies": [{"file_path": p, "title": t, "similarity": sim} for p, t, sim in results],
        }
    )


@app.route("/api/graph/near-duplicates")
def api_graph_near_duplicates():
    """Near-duplicate note pairs above a cosine threshold (QA tripwire).

    graph_docs_ui_redesign S1: read-only GET over
    helpers.graph.query.near_duplicate_notes — the pairwise self-join over
    v_note_embeddings. On-demand only: the UI must not prefetch this; it
    renders behind a loading state.

    AVAIL-1 guards (near_duplicates_api_compute_cap.md): the join is O(n^2)
    in candidate docs (measured 52.8 s at 9,282 company docs, 43 M pairs), so
    it is memoized per cache generation and refused over a corpus ceiling.

    Query params:
      - min_sim (default 0.9): cosine threshold, 0 < v <= 1.
      - doc_type (default 'company'): restricts BOTH sides of each pair.
      - limit (default 100, clamped 1-500): max pairs returned.

    200 with an empty `pairs` list when nothing clears the threshold or the
    embeddings table is absent/empty (wrapper degrades to []).
    503 when the doc_type corpus exceeds the compute ceiling — the join would
    stall; the body names the ceiling and the live count.
    """
    try:
        min_sim = float(request.args.get("min_sim", "0.9"))
    except ValueError:
        return jsonify({"error": "min_sim must be a number"}), 400
    if not 0.0 < min_sim <= 1.0:
        return jsonify({"error": "min_sim must be in (0, 1]"}), 400
    doc_type = request.args.get("doc_type", "").strip() or "company"
    try:
        limit = int(request.args.get("limit", "100"))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    if limit < 1 or limit > 500:
        return jsonify({"error": "limit must be between 1 and 500"}), 400
    try:
        results = _cached_near_duplicates(
            get_graph_connection(),
            min_sim=min_sim,
            doc_type=doc_type,
            limit=limit,
        )
    except ValueError as e:
        # Corpus ceiling — refuse rather than stall the request (parity with
        # the /positions node ceiling).
        return jsonify({"error": str(e), "pairs": None}), 503
    except Exception as e:
        app.logger.exception("graph near-duplicates failed")
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify(
        {
            "doc_type": doc_type,
            "min_sim": min_sim,
            "pairs": [
                {
                    "path_a": pa,
                    "path_b": pb,
                    "title_a": ta,
                    "title_b": tb,
                    "similarity": sim,
                }
                for pa, pb, ta, tb, sim in results
            ],
        }
    )


@app.route("/api/graph/suggestions")
def api_graph_suggestions():
    """Link-prediction suggestions — read-only projection.

    graph_docs_ui_redesign S1: wraps helpers.graph.suggest_relations.
    suggest_relations() NEVER touches findata/_pending_relations.txt; the
    sidecar append stays CLI-only (all-writes-explicit doctrine).

    Query params:
      - method (default 'jaccard'): one of jaccard / adamic-adar /
        common-neighbors / pref-attach / resource-alloc.
      - top (default 25, clamped 1-100): max suggestions returned.
      - min_score (default 0.3): filter threshold, 0 <= v <= 1.
      - companies_only (default on): restrict both endpoints to companies.

    Returns 503 when the graph cache is cold/unavailable (the wrapper needs
    the materialised e_* tables).
    """
    method = request.args.get("method", "jaccard").strip().lower()
    if method not in (
        "jaccard",
        "adamic-adar",
        "common-neighbors",
        "pref-attach",
        "resource-alloc",
    ):
        return jsonify(
            {
                "error": f"unknown method {method!r}",
                "valid_methods": [
                    "jaccard",
                    "adamic-adar",
                    "common-neighbors",
                    "pref-attach",
                    "resource-alloc",
                ],
            }
        ), 400
    if method == "pref-attach":
        # The all-pairs space (~243M pairs at VIGIL scale) must never be
        # enumerated behind a read-only request (AVAIL precedent):
        # refused — use a 2-hop method, or run pref-attach via the CLI
        # (--allow-all-pairs, exact top-K heap). Kept in valid_methods
        # above so the unknown-method error still advertises the full set.
        return jsonify(
            {
                "error": "pref-attach enumerates the all-pairs space; "
                "refused on the request path — use a 2-hop method or run "
                "the CLI with --allow-all-pairs",
                "valid_methods": [
                    "jaccard",
                    "adamic-adar",
                    "common-neighbors",
                    "resource-alloc",
                ],
            }
        ), 400
    try:
        top = int(request.args.get("top", "25"))
    except ValueError:
        return jsonify({"error": "top must be an integer"}), 400
    if top < 1 or top > 100:
        return jsonify({"error": "top must be between 1 and 100"}), 400
    try:
        min_score = float(request.args.get("min_score", "0.3"))
    except ValueError:
        return jsonify({"error": "min_score must be a number"}), 400
    if not 0.0 <= min_score <= 1.0:
        return jsonify({"error": "min_score must be in [0, 1]"}), 400
    companies_only = request.args.get("companies_only", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    try:
        con = get_graph_connection()
        # S5 (sql_read_path_followups_2026_12_12): the projection is a pure
        # function of the graph cache + these four params, but recomputing
        # it costs ~0.58 s (kernel 0.408 s, pair fetch 0.369 s, one research
        # open) — memoize keyed on the cache generation + params, short TTL
        # backstop, cleared by _reset_graph_connection on refresh.
        memo_key = (
            "suggestions",
            _memo_generation(con),
            method,
            top,
            round(min_score, 6),
            companies_only,
        )
        now = time.monotonic()
        hit = _SUGGESTION_MEMO.get(memo_key)
        if hit is not None and now < hit[0]:
            suggestions = hit[1]
        else:
            from helpers.graph.suggest_relations import suggest_relations

            if len(_SUGGESTION_MEMO) >= _HEADER_MEMO_MAX:
                _SUGGESTION_MEMO.clear()
            results = suggest_relations(
                con,
                method=method,
                top=top,
                min_score=min_score,
                companies_only=companies_only,
            )
            suggestions = [
                {"source": s.source, "target": s.target, "score": s.score, "edition": s.edition}
                for s in results
            ]
            _SUGGESTION_MEMO[memo_key] = (time.monotonic() + _HEADER_MEMO_TTL_S, suggestions)
    except Exception as e:
        app.logger.exception("graph suggestions failed")
        return jsonify({"error": f"graph query failed: {e}"}), 500
    return jsonify({"method": method, "top": top, "suggestions": suggestions})


@app.route("/api/analytics/<name>")
def api_analytics(name: str):
    """One named analytics report over the git-tracked Parquet snapshot.

    graph_docs_ui_redesign S1: wraps helpers.graph.analytics.fetch.
    name is one of summary / edge-growth / sector-growth / top-entities /
    coverage / temporal; anything else → 404 (JSON parity with the
    /api/* handlers). temporal (C3) is composite: fetch returns
    list[Report] — serialized as {"reports": [...]} with a top-level
    "titles" convenience list; single reports keep the flat shape.

    Reads snapshots/parquet/ only (read-only); no ETag hook (outside
    /api/graph/*) — reports are cold-opened rarely.
    """
    from helpers.graph.analytics import REPORTS, fetch

    if name not in REPORTS:
        return jsonify(
            {
                "error": f"unknown report {name!r}",
                "valid_reports": sorted(REPORTS),
            }
        ), 404
    try:
        report = fetch(name)
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 503
    except Exception as e:
        app.logger.exception("analytics report %r failed", name)
        return jsonify({"error": f"analytics query failed: {e}"}), 500
    if isinstance(report, list):
        return jsonify(
            {
                "titles": [r.title for r in report],
                "reports": [
                    {
                        "title": r.title,
                        "headers": r.headers,
                        "rows": r.rows,
                        "note": r.note,
                    }
                    for r in report
                ],
            }
        )
    return jsonify(
        {
            "title": report.title,
            "headers": report.headers,
            "rows": report.rows,
            "note": report.note,
        }
    )


@app.route("/api/graph/sector/<path:name>")
def api_graph_sector(name: str):
    """If `name` is a sector: return its member companies.
    If `name` is a company: return its sector.
    The path segment is resolved against entities.name case-insensitively."""
    # Try sector first — sector names are unambiguous and a sector name never
    # collides with a company name in this dataset.
    conn = get_db_connection()
    try:
        sector_row = conn.execute(
            "SELECT name FROM entities WHERE name = ? COLLATE NOCASE AND entity_type = 'sector'",
            (name,),
        ).fetchone()
        company_row = (
            None
            if sector_row
            else conn.execute(
                "SELECT name FROM entities WHERE name = ? COLLATE NOCASE "
                "AND entity_type = 'company'",
                (name,),
            ).fetchone()
        )
    finally:
        _release_research_conn(conn)
    if sector_row is None and company_row is None:
        abort(404, description=f"Entity not found: {name}")
    try:
        from helpers.graph.query import sector_members, sector_of

        con = get_graph_connection()
        if sector_row is not None:
            canonical = sector_row["name"]
            return jsonify(
                {
                    "sector": canonical,
                    "members": sector_members(con, canonical),
                }
            )
        if company_row is None:
            abort(404, description=f"Entity not found: {name}")
        canonical = company_row["name"]
        return jsonify(
            {
                "company": canonical,
                "sector": sector_of(con, canonical),
            }
        )
    except Exception as e:
        app.logger.exception("graph sector failed for %r", name)
        return jsonify({"error": f"graph query failed: {e}"}), 500


# The `structure` block's metric set (matches helpers.graph.algorithms.
# graph_metrics' Onager contract) -- shared by the stamp fast lane and the
# frontend's structure card (I4).
_STATS_STRUCTURE_KEYS = (
    "density",
    "diameter",
    "radius",
    "avg_path_length",
    "transitivity",
    "triangles",
    "avg_clustering",
    "assortativity",
)


def _compute_stats_header(conn):
    """(S6, sql_read_path_followups_2026_12_12) The seven-statement header:
    entity/edge/sector counts, the graph-health CTE and the staleness bits —
    a pure function of the research store. Returns plain dict/tuple
    payloads (no sqlite Row objects) so a cached entry stays safe to
    reuse.
    """
    entity_counts = dict(
        conn.execute("SELECT entity_type, COUNT(*) FROM entities GROUP BY entity_type").fetchall()
    )
    # part_of/has_company retirement (2026-10-19): count the PROJECTED set,
    # not the raw store, so the header total matches what the canvas and
    # every other dyadic reader sees.
    edge_rows = conn.execute(
        f"SELECT edge_type, COUNT(*) FROM ({_sqlite_edge_union_sql(conn)}) "  # noqa: S608
        "GROUP BY edge_type ORDER BY COUNT(*) DESC"
    ).fetchall()
    edges_by_type = {row["edge_type"]: row[1] for row in edge_rows}
    total_edges = sum(edges_by_type.values())
    # Sector-size distribution across company-bearing sectors.
    sector_sizes = conn.execute(
        "SELECT sector_classification, COUNT(*) AS n FROM entities "
        "WHERE entity_type = 'company' AND sector_classification IS NOT NULL "
        "GROUP BY sector_classification ORDER BY n DESC"
    ).fetchall()
    sizes = [row["n"] for row in sector_sizes]
    # C6: single "graph health" CTE — one WITH block, one round-trip.
    # Named CTEs share table scans (companies, edges, tags) and add a
    # conflicting_market_cap counter that didn't exist before (companies
    # with >1 distinct market_cap tag — the latent A1/A2 trigger).
    #
    # part_of/has_company retirement (2026-10-19): membership is canonical
    # in the sector hyperedges. _hyper_present() keeps a pre-retirement
    # restore (or a minimal fixture) on the old dyad predicate instead of
    # erroring on a missing table.
    membership_probe = (
        "SELECT 1 FROM hyper_incidences hi "
        "JOIN hyper_edges he ON he.id = hi.edge_id "
        "WHERE he.edge_type = 'sector' AND hi.entity_name = entities.name"
        if _hyper_present(conn)
        else "SELECT 1 FROM graph_edges ge WHERE ge.edge_type = 'part_of' "
        "AND ge.source = entities.name"
    )
    row = conn.execute(
        f"""
        WITH
        mc_conflicts AS (
            SELECT COUNT(*) AS n FROM (
                SELECT entity_name
                FROM entity_tags
                WHERE tag LIKE 'market_cap/%'
                GROUP BY entity_name
                HAVING COUNT(DISTINCT tag) > 1
            )
        ),
        edge_issues AS (
            SELECT
                SUM(CASE WHEN source = target THEN 1 ELSE 0 END) AS self_loops,
                SUM(CASE WHEN NOT EXISTS (
                            SELECT 1 FROM entities e WHERE e.name = graph_edges.source)
                        OR NOT EXISTS (
                            SELECT 1 FROM entities e WHERE e.name = graph_edges.target)
                        THEN 1 ELSE 0 END) AS orphan_edges
            FROM graph_edges
        ),
        company_issues AS (
            SELECT
                SUM(CASE WHEN (ticker IS NULL OR ticker = '') THEN 1 ELSE 0 END) AS no_ticker,
                SUM(CASE WHEN NOT EXISTS (
                            {membership_probe})
                        THEN 1 ELSE 0 END) AS orphan_companies
            FROM entities
            WHERE entity_type = 'company'
              -- Orphan counting is scoped to NOTE-BACKED companies: a
              -- company with a note must have a part_of home (that is
              -- the hygiene signal). Fileless companies are by-design
              -- intake classes exempted wholesale — D19 listings
              -- (2026-09-16, pathless + ticker'd) and the ~25K VIGIL
              -- counter-party companies (related_party_groups_vigil,
              -- 2026-09-22, homed by same_group/subsidiary_of/jv/
              -- supplier relations instead of notes); mirrors the
              -- integrity checker's scope exactly.
              AND file_path IS NOT NULL
        )
        SELECT
            ci.orphan_companies,
            ci.no_ticker,
            ei.self_loops,
            ei.orphan_edges,
            mc.n AS conflicting_market_cap,
            (SELECT MAX(last_updated) FROM entities) AS most_recent_entity,
            (SELECT MAX(computed_at) FROM graph_analytics) AS most_recent_analytics
        FROM company_issues ci, edge_issues ei, mc_conflicts mc
        """  # noqa: S608  # constant CTE; membership_probe is a fixed literal pair
    ).fetchone()
    orphan_companies = row["orphan_companies"]
    no_ticker = row["no_ticker"]
    self_loops = row["self_loops"]
    orphan_edges = row["orphan_edges"]
    conflicting_market_cap = row["conflicting_market_cap"]
    most_recent_entity = row["most_recent_entity"]
    most_recent_analytics = row["most_recent_analytics"]
    sector_sizes = [(row["sector_classification"], row["n"]) for row in sector_sizes]
    sizes = [n for _sector, n in sector_sizes]
    stale = bool(
        most_recent_entity and most_recent_analytics and most_recent_entity > most_recent_analytics
    )
    return {
        "entity_counts": entity_counts,
        "edges_by_type": edges_by_type,
        "total_edges": total_edges,
        "sector_sizes": sector_sizes,
        "sizes": sizes,
        "hygiene": {
            "orphan_companies": orphan_companies,
            "no_ticker": no_ticker,
            "self_loops": self_loops,
            "orphan_edges": orphan_edges,
            "conflicting_market_cap": conflicting_market_cap,
        },
        "stale": stale,
        "most_recent_entity": most_recent_entity,
        "most_recent_analytics": most_recent_analytics,
    }


@app.route("/api/graph/stats")
def api_graph_stats():
    """Graph-wide stats mirroring helpers/graph/stats.py.

    All-SQLite (no DuckDB needed). Used by the Graph tab's header summary.
    S6 (sql_read_path_followups_2026_12_12): the generation-pure header is
    memoized (see _STATS_HEADER_MEMO); the structure block below stays
    uncached — it degrades through stamp -> kernel and is cheap when the
    stamp answers.
    """
    conn = get_db_connection()
    try:
        memo_key = ("stats_header", _memo_generation(conn))
        now = time.monotonic()
        hit = _STATS_HEADER_MEMO.get(memo_key)
        if hit is not None and now < hit[0]:
            header = hit[1]
        else:
            if len(_STATS_HEADER_MEMO) >= _HEADER_MEMO_MAX:
                _STATS_HEADER_MEMO.clear()
            header = _compute_stats_header(conn)
            _STATS_HEADER_MEMO[memo_key] = (time.monotonic() + _HEADER_MEMO_TTL_S, header)
    finally:
        _release_research_conn(conn)
    entity_counts = header["entity_counts"]
    edges_by_type = header["edges_by_type"]
    total_edges = header["total_edges"]
    sector_sizes = header["sector_sizes"]
    sizes = header["sizes"]
    hygiene = header["hygiene"]
    stale = header["stale"]
    most_recent_entity = header["most_recent_entity"]
    most_recent_analytics = header["most_recent_analytics"]

    # Phase 2 (doc/improvements/archive/graph/graph_algos.txt): whole-graph
    # structural metrics via Onager on the app's cached graph connection.
    # Advisory and fully degradable — if the graph layer is unavailable the
    # block is null and the SQLite-side payload above stays authoritative.
    # I4 (sql_rust_duckdb_items_2026_12_11, b): the stamp is the fast lane.
    # scipy_exact_universe S6 already reads the all-sources scalars from
    # v_graph_structure (refreshed by make stamp-centrality) -- and since I4
    # the stamp carries the SAME five scalars the Onager kernel computes, from
    # the same pinned definitions. So when the stamp answers, serve the
    # `structure` block from it too and skip the ~1.3-4.4 s kernel entirely;
    # the kernel stays the fallback for a cold/unstamped cache. The stamp
    # serves NULL diameter/radius/APL on the disconnected live graph; the
    # `structure_exact` key carries the stamped exact values.
    # Advisory and fully degradable -- absent stamp -> kernel -> null.
    structure = None
    structure_exact = None
    try:
        rows = (
            get_graph_connection().execute("SELECT metric, value FROM v_graph_structure").fetchall()
        )
        if rows:
            structure_exact = {m: v for m, v in rows}
            structure = {m: structure_exact.get(m) for m in _STATS_STRUCTURE_KEYS}
    except Exception:
        structure_exact = None
    if structure is None:
        try:
            from helpers.graph.algorithms import graph_metrics

            structure = graph_metrics(con=get_graph_connection())
        except Exception:
            structure = None

    return jsonify(
        {
            "structure": structure,
            "structure_exact": structure_exact,
            "entities": {
                "total": sum(entity_counts.values()),
                "by_type": entity_counts,
            },
            "edges": {
                "total": total_edges,
                "by_type": edges_by_type,
            },
            "sectors": {
                "count": len(sector_sizes),
                "top": [{"sector": s, "n": n} for s, n in sector_sizes[:10]],
                "size_distribution": {
                    "min": min(sizes) if sizes else 0,
                    "max": max(sizes) if sizes else 0,
                    "mean": round(sum(sizes) / len(sizes), 1) if sizes else 0,
                },
            },
            "hygiene": hygiene,
            "staleness": {
                "stale": stale,
                "most_recent_entity_update": most_recent_entity,
                "most_recent_analytics_compute": most_recent_analytics,
            },
        }
    )


# Relationship-type semantics for the graph cloud + relationship cloud card.
# Mirrors the edge-type table in doc/design/graph_design.md §4. Every live edge type
# is listed; `symmetric` drives arrow rendering, `semantics` feeds the tooltip.
_EDGE_SEMANTICS: dict[str, dict[str, object]] = {
    "co_mentioned_in": {
        "symmetric": True,
        "semantics": "Shared-edition co-mention (derived; S5 — projected from "
        "the canonical edition hyperedge family, no longer a stored dyad)",
    },
    # part_of/has_company retirement (2026-10-19): both remain served — the
    # DuckDB cache projects them from the canonical sector hyperedges — but
    # no longer exist as stored graph_edges rows.
    "part_of": {
        "symmetric": False,
        "semantics": "Company → sector (projected from the sector hyperedge)",
    },
    "has_company": {
        "symmetric": False,
        "semantics": "Sector → company (projected from the sector hyperedge)",
    },
    "exposed_to": {
        "symmetric": False,
        "semantics": "Company → theme (cross-sector)",
    },
    "belongs_to": {
        "symmetric": False,
        "semantics": "Sector → super-sector / sub-sector → sector",
    },
    "subsidiary_of": {
        "symmetric": False,
        "semantics": "Subsidiary → parent",
    },
    "jv_with": {
        "symmetric": True,
        "semantics": "Company ↔ company (JV)",
    },
    "acquired": {
        "symmetric": False,
        "semantics": "Acquirer → acquired (temporal)",
    },
    "competes_with": {
        "symmetric": True,
        "semantics": "Company ↔ company (peers)",
    },
    "supplier_to": {
        "symmetric": False,
        "semantics": "Supplier → customer",
    },
    "customer_of": {
        "symmetric": False,
        "semantics": "Customer → supplier",
    },
    "same_group": {
        "symmetric": True,
        "semantics": "Company ↔ company (promoter group)",
    },
    "associate_of": {
        "symmetric": False,
        "semantics": "Associate → company (significant influence)",
    },
    "promoted_by": {
        "symmetric": False,
        "semantics": "Company → promoter",
    },
    "controlled_by_kmp": {
        "symmetric": False,
        "semantics": "KMP-controlled entity → company",
    },
    "cited_in": {
        "symmetric": False,
        "semantics": "Company/sector → edition (OKF provenance)",
    },
    "semantic_peer": {
        "symmetric": True,
        "semantics": "Company ↔ company (embedding neighbours, cosine)",
    },
    "invested_in": {
        "symmetric": False,
        "semantics": "Institution → company (reported holder stake)",
    },
    "home_country": {
        "symmetric": False,
        "semantics": "Company → country (ticker-derived home market)",
    },
    "listed_in": {
        "symmetric": False,
        "semantics": "Company → exchange (ticker-derived listing venue)",
    },
    "rated_by": {
        "symmetric": False,
        "semantics": "Company → rating agency",
    },
    "regulated_by": {
        "symmetric": False,
        "semantics": "Company → institution (RBI/SEBI)",
    },
    "approved_by": {
        "symmetric": False,
        "semantics": "Company → institution (RBI/SEBI)",
    },
    "penalized_by": {
        "symmetric": False,
        "semantics": "Company → institution (RBI/SEBI)",
    },
}


def _hyper_present(conn) -> bool:
    """True when the star store (hyper_edges/hyper_incidences) exists."""
    return _research_table_exists(conn, "hyper_edges") and _research_table_exists(
        conn, "hyper_incidences"
    )


def _hyper_min_k_or_400() -> int:
    """``?min_k=`` for the hyper-aware routes (polyadic_adoption S1).

    Absent or blank = ``1`` = today's bytes (``set_view`` drops nothing).
    Must be an integer >= 1; anything else is a 400 so the client gets a
    clean error rather than a filtered graph it did not ask for.
    """
    raw = request.args.get("min_k", "").strip()
    if not raw:
        return 1
    try:
        min_k = int(raw)
    except ValueError:
        abort(400, description=f"min_k must be an integer, got {raw!r}")
    if min_k < 1:
        abort(400, description=f"min_k must be >= 1, got {min_k}")
    return min_k


def _hyper_incidence(conn, name: str | None = None) -> dict[str, list[str]]:
    """``{edge_type:label: [members]}`` over the star store, in SQL row order.

    The loader's prefixed-label contract (``hyper_arrow.incidence_dict``)
    read straight off the route's own connection — the routes are all-SQL
    by design (S2c) and must see the store they were handed, not the
    loader's default path. ``name`` scopes to the hyperedges that entity
    belongs to, each with EVERY member, so co-membership is derivable;
    ``None`` = every family.
    """
    from helpers.graph.hyper_arrow import incidence_dict_from_rows

    sql = (
        "SELECT he.edge_type, he.label, hi.entity_name"
        " FROM hyper_edges he JOIN hyper_incidences hi ON hi.edge_id = he.id"
    )
    # _fetch_pos: only (edge_type, label, entity) positions are read (I6).
    if name is None:
        rows = _fetch_pos(conn.execute(sql + " ORDER BY he.edge_type, he.label, hi.entity_name"))
    else:
        rows = _fetch_pos(
            conn.execute(
                sql  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
                + " WHERE hi.edge_id IN (SELECT edge_id FROM hyper_incidences WHERE entity_name = ?)"
                " ORDER BY he.edge_type, he.label, hi.entity_name",
                (name,),
            )
        )
    return incidence_dict_from_rows((r[0], r[1], r[2]) for r in rows)


def _hyper_blocks(conn) -> dict | None:
    """hy-MMSBM block shape from ``graph_analytics`` (None when uncomputed)."""
    blocks = conn.execute(
        "SELECT COUNT(DISTINCT value), MAX(n) FROM"
        " (SELECT value, COUNT(*) AS n FROM graph_analytics"
        "  WHERE metric = 'hypermmsbm_community' GROUP BY value)"
    ).fetchone()
    return {"n": blocks[0], "largest": blocks[1]} if blocks and blocks[0] else None


def _hyper_structure_set_view(conn, min_k: int) -> dict:
    """``min_k > 1`` structure: one ``set_view`` over every family.

    Hyperedges below ``min_k`` members are dropped by the shared guard and
    the drop is REPORTED (``dropped``) — the caller learns what was
    filtered instead of silently seeing a smaller graph. Ordering is fully
    determined here (count desc, then edge_type/label asc), unlike the
    default SQL path whose ``ORDER BY 2 DESC`` leaves ties to the engine.
    """
    from helpers.graph.hyper_arrow import set_view, split_edge_key

    kept, dropped = set_view(_hyper_incidence(conn), min_k=min_k)
    fam_n: dict[str, int] = {}
    top: list[dict] = []
    for key, members in kept.items():
        edge_type, label = split_edge_key(key)
        fam_n[edge_type] = fam_n.get(edge_type, 0) + 1
        top.append({"edge_type": edge_type, "label": label, "members": len(members)})
    families = [
        {"edge_type": edge_type, "n": n}
        for edge_type, n in sorted(fam_n.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    top.sort(key=lambda d: (-d["members"], d["edge_type"], d["label"]))
    return {
        "n_hyperedges": len(kept),
        "n_incidences": sum(len(members) for members in kept.values()),
        "families": families,
        "top": top[:10],
        "blocks": _hyper_blocks(conn),
        "min_k": min_k,
        "dropped": dropped,
    }


@app.route("/api/graph/hyper/structure")
def api_graph_hyper_structure():
    """Hypergraph structure summary (S2c, hgx_first_scaling D4 consumer).

    All-SQLite over the star store — the JSON mirror of the stats.py
    "Hypergraph structure" section: family counts, top hyperedges by
    membership, hy-MMSBM block shape. Empty-but-200 when the store is
    absent (pristine clone).

    ``?min_k=N`` (polyadic_adoption S1): keep only hyperedges with >= N
    members (the shared ``set_view`` guard) and report ``min_k`` +
    ``dropped``. Omitted or ``1`` = today's payload, byte-for-byte."""
    min_k = _hyper_min_k_or_400()
    conn = get_db_connection()
    try:
        if not _hyper_present(conn):
            return jsonify(
                {
                    "n_hyperedges": 0,
                    "n_incidences": 0,
                    "families": [],
                    "top": [],
                    "blocks": None,
                }
            )
        if min_k > 1:
            return jsonify(_hyper_structure_set_view(conn, min_k))
        n_he, n_inc = conn.execute(
            "SELECT (SELECT COUNT(*) FROM hyper_edges),"
            "       (SELECT COUNT(*) FROM hyper_incidences)"
        ).fetchone()
        families = [
            {"edge_type": r[0], "n": r[1]}
            for r in conn.execute(
                # tiebreak on edge_type: without it theme/jv (both n=12 on
                # the live store) swapped places between requests
                "SELECT edge_type, COUNT(*) FROM hyper_edges GROUP BY 1 ORDER BY 2 DESC, 1"
            ).fetchall()
        ]
        top = [
            {"edge_type": r[0], "label": r[1], "members": r[2]}
            for r in conn.execute(
                "SELECT he.edge_type, he.label, COUNT(*) AS members"
                " FROM hyper_edges he JOIN hyper_incidences hi ON hi.edge_id = he.id"
                " GROUP BY 1, 2 ORDER BY members DESC, 1, 2 LIMIT 10"
            ).fetchall()
        ]
        return jsonify(
            {
                "n_hyperedges": n_he,
                "n_incidences": n_inc,
                "families": families,
                "top": top,
                "blocks": _hyper_blocks(conn),
            }
        )
    finally:
        _release_research_conn(conn)


@app.route("/api/graph/hyper/edge/<edge_type>/<path:label>")
def api_graph_hyper_edge(edge_type: str, label: str):
    """Members of one hyperedge (S2c): (name, role, valid_from) rows.

    ``?min_k=N`` (polyadic_adoption S1): a hyperedge below N members is
    reported as dropped (``members: []`` + ``dropped: 1``), not silently
    shrunk. Omitted or ``1`` = today's payload, byte-for-byte."""
    min_k = _hyper_min_k_or_400()
    conn = get_db_connection()
    try:
        if not _hyper_present(conn):
            return jsonify({"error": "incidence store absent"}), 404
        row = conn.execute(
            "SELECT id FROM hyper_edges WHERE edge_type = ? AND label = ? ORDER BY id LIMIT 1",
            (edge_type, label),
        ).fetchone()
        if row is None:
            return jsonify({"error": "hyperedge not found"}), 404
        members = [
            {"name": r[0], "role": r[1], "valid_from": r[2]}
            for r in conn.execute(
                "SELECT entity_name, role, valid_from FROM hyper_incidences"
                " WHERE edge_id = ? ORDER BY entity_name",
                (row[0],),
            ).fetchall()
        ]
        if min_k > 1:
            from helpers.graph.hyper_arrow import edge_key, set_view

            _kept, dropped = set_view(
                {edge_key(edge_type, label): [m["name"] for m in members]}, min_k=min_k
            )
            return jsonify(
                {
                    "edge_type": edge_type,
                    "label": label,
                    "members": [] if dropped else members,
                    "min_k": min_k,
                    "dropped": dropped,
                }
            )
        return jsonify({"edge_type": edge_type, "label": label, "members": members})
    finally:
        _release_research_conn(conn)


def _hyper_neighbors_set_view(conn, canonical: str, min_k: int) -> dict:
    """``min_k > 1`` neighborhood: the entity's hyperedges AFTER ``set_view``.

    ``dropped`` counts the entity's own hyperedges below ``min_k`` members;
    ``co_members`` is derived from the KEPT hyperedges only, so a shared
    dyad no longer reads as set co-membership. Same ordering as the
    default SQL path (edges by edge_type, label; co-members by shared
    desc, then name), capped at 10.
    """
    from helpers.graph.hyper_arrow import edge_key, set_view, split_edge_key

    kept, dropped = set_view(_hyper_incidence(conn, canonical), min_k=min_k)
    roles = {
        edge_key(r[0], r[1]): r[2]
        for r in conn.execute(
            "SELECT he.edge_type, he.label, hi.role FROM hyper_incidences hi"
            " JOIN hyper_edges he ON he.id = hi.edge_id WHERE hi.entity_name = ?",
            (canonical,),
        ).fetchall()
    }
    edges: list[dict] = []
    shared: dict[str, int] = {}
    for key, members in kept.items():
        edge_type, label = split_edge_key(key)
        edges.append({"edge_type": edge_type, "label": label, "role": roles.get(key)})
        for member in dict.fromkeys(members):
            if member != canonical:
                shared[member] = shared.get(member, 0) + 1
    co = [
        {"name": member, "shared": n}
        for member, n in sorted(shared.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    return {
        "entity": canonical,
        "hyperedges": edges,
        "co_members": co,
        "min_k": min_k,
        "dropped": dropped,
    }


@app.route("/api/graph/hyper/neighbors/<path:name>")
def api_graph_hyper_neighbors(name: str):
    """Hyper neighborhood of an entity (S2c): its hyperedges + top
    co-members by shared-hyperedge count — the query mirror of the
    co-membership suggestion lane (S2b). All-SQLite, O(|its rows|).

    ``?min_k=N`` (polyadic_adoption S1): hyperedges below N members are
    dropped by the shared ``set_view`` guard and the drop is reported
    (``dropped``). Omitted or ``1`` = today's payload, byte-for-byte."""
    min_k = _hyper_min_k_or_400()
    canonical, _etype = _resolve_entity_with_type_or_404(name)
    conn = get_db_connection()
    try:
        if not _hyper_present(conn):
            return jsonify({"error": "incidence store absent"}), 404
        if min_k > 1:
            return jsonify(_hyper_neighbors_set_view(conn, canonical, min_k))
        edges = [
            {"edge_type": r[0], "label": r[1], "role": r[2]}
            for r in conn.execute(
                "SELECT he.edge_type, he.label, hi.role"
                " FROM hyper_incidences hi JOIN hyper_edges he ON he.id = hi.edge_id"
                " WHERE hi.entity_name = ? ORDER BY he.edge_type, he.label",
                (canonical,),
            ).fetchall()
        ]
        co = [
            {"name": r[0], "shared": r[1]}
            for r in conn.execute(
                "SELECT i2.entity_name, COUNT(DISTINCT i2.edge_id) AS shared"
                " FROM hyper_incidences i1"
                " JOIN hyper_incidences i2 ON i2.edge_id = i1.edge_id"
                "   AND i2.entity_name != i1.entity_name"
                " WHERE i1.entity_name = ?"
                " GROUP BY 1 ORDER BY shared DESC, 1 LIMIT 10",
                (canonical,),
            ).fetchall()
        ]
        return jsonify({"entity": canonical, "hyperedges": edges, "co_members": co})
    finally:
        _release_research_conn(conn)


@app.route("/api/graph/hyper/trail/<path:name>")
def api_graph_hyper_trail(name: str):
    """Hyper trail distances FROM one entity (polyadic adoption consumer).

    Unlocks the trail engine's product use (pending.md s-walk shortest
    paths gate: "first UI/API path-explanation ask that traverses
    hyperedges"): read-only hop distances from ``name`` to every entity
    reachable within ``hops`` hyperedge hops over the bipartite
    incidence graph, served by ``helpers.graph.hyper_trails`` (repo-native
    BFS; unit-cost hops doctrine — see its module docstring).

    Payload: ``{"source": canonical, "hops": {target: hop_count}, ...}``
    plus ``limit`` reported alongside the lower bounds. Unreachable
    targets are simply absent (cutoffs are lower bounds, not
    reachability claims). An entity with no incidences answers an empty
    ``hops`` (never an error); absent star store answers 404 with
    ``error``. ``hops`` clamped to 1..6 hyperedge hops (bipartite steps
    double); non-integer or out-of-range -> 400. ``min_k`` shares the
    sibling routes' set_view guard (default 1 = today's bytes).
    """
    from helpers.graph import hyper_trails as ht

    canonical, entity_type = _resolve_entity_with_type_or_404(name)
    raw = request.args.get("hops", "3")
    try:
        max_hops = int(raw)
    except ValueError:
        return jsonify({"error": "hops must be an integer"}), 400
    if max_hops < 1 or max_hops > 6:
        return jsonify({"error": "hops must be between 1 and 6"}), 400
    min_k = _hyper_min_k_or_400()
    g = ht.build_bipartite(min_k=min_k)
    if g is None:
        return jsonify({"error": "incidence store absent"}), 404
    labels = g["labels"]
    n_e = g["n_entities"]
    if n_e == 0 or canonical not in labels[:n_e]:
        return jsonify({"hops": {}, "source": canonical, "limit": max_hops}), 200
    distances = ht.trail_distances(g, [canonical], limit=2 * max_hops)[canonical]
    within = {t: h for t, h in distances.items() if h <= max_hops}
    return jsonify({"source": canonical, "hops": within, "limit": max_hops})


@app.route("/api/graph/hyper/path")
def api_graph_hyper_path():
    """s-walk between two entities over the incidence store.

    Exposes ``helpers.graph.metapath.hyper_path`` (graph_relational_depth
    R5, until now fixture-tested with no caller — S5 of
    index_and_read_path_reclaim_2026_12_15): two entities are s-adjacent
    when they share a hyperedge; s-distance counts hyperedges traversed.
    Distance 1 answers with ALL shared hyperedges; longer walks alternate
    entity / ``"type:label"`` bridging hyperedges with min-(label,
    edge_type) claimant determinism (the dyadic BFS convention).

    Payload: ``{"path": <the function's dict verbatim>}``; an unreachable
    pair (or an entity with no incidences) answers ``{"path": null}``.
    400 when ``a``/``b`` is missing or ``max_hops`` is not an integer in
    1..4.

    Reads the star store through metapath's own read-only door: the funnel
    resolves ``metapath.DB_PATH`` (the research store) and serves it over
    the quack wire like every other reader. The path is passed explicitly
    — a default argument binds at import, so patching ``metapath.DB_PATH``
    (the unit fixture's hermeticity seam) would not reach the function.
    """
    from helpers.graph import metapath

    a = (request.args.get("a") or "").strip()
    b = (request.args.get("b") or "").strip()
    missing = [k for k, v in (("a", a), ("b", b)) if not v]
    if missing:
        return jsonify({"error": f"missing required parameter(s): {', '.join(missing)}"}), 400
    raw_hops = request.args.get("max_hops", "3")
    try:
        max_hops = int(raw_hops)
    except ValueError:
        return jsonify({"error": "max_hops must be an integer"}), 400
    if max_hops < 1 or max_hops > 4:
        return jsonify({"error": "max_hops must be between 1 and 4"}), 400
    path = metapath.hyper_path(a, b, max_hops=max_hops, db_path=metapath.DB_PATH)
    return jsonify({"path": path})


def _core_periphery_of(conn, name: str) -> float | None:
    """Persisted ``core_periphery`` coreness in [0, 1] for one entity, or None.

    Same ``json_extract(value, '$.value')`` read as the scalar branch of
    ``/api/graph/metrics`` — the metric is computed by the hyper
    core-periphery lane and persisted by ``write_analytics``; this only
    reads it (polyadic_adoption S3: no new metric, a payload field).
    """
    row = conn.execute(
        "SELECT CAST(json_extract(value, '$.value') AS REAL) FROM graph_analytics"
        " WHERE metric = 'core_periphery' AND entity_name = ? COLLATE NOCASE"
        " AND json_extract(value, '$.value') IS NOT NULL",
        (name,),
    ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _shared_hyperedges(conn, company: str, names: list[str], *, min_k: int = 1) -> dict[str, int]:
    """``{name: n}`` — hyperedges holding both ``company`` and that name.

    Counted over the KEPT hyperedges of ``company`` only (``set_view``,
    ``min_k``): with ``min_k=3`` a shared dyad no longer counts as a
    shared set. Restricted to ``names`` — the pairs the payload already
    carries — and sorted by count desc, then name.
    """
    from helpers.graph.hyper_arrow import set_view

    kept, _dropped = set_view(_hyper_incidence(conn, company), min_k=min_k)
    wanted = set(names)
    shared: dict[str, int] = {}
    for members in kept.values():
        for member in dict.fromkeys(members):
            if member != company and member in wanted:
                shared[member] = shared.get(member, 0) + 1
    return dict(sorted(shared.items(), key=lambda kv: (-kv[1], kv[0])))


def _hyper_features(company: str, names: list[str], *, min_k: int = 1) -> dict:
    """``core_periphery`` + ``shared_hyperedges`` for a "who is like this
    company" payload (polyadic_adoption S3).

    Annotations, not arms: the dyadic queries that produced ``names`` are
    untouched (the bundle keeps its 10-arm UNION ALL shape). A store
    without the metric or the star store yields ``None`` / ``{}`` — these
    fields never turn a working route into a 500. Not ``as_of``-filtered.
    """
    features: dict = {"core_periphery": None, "shared_hyperedges": {}}
    conn = get_db_connection()
    try:
        features["core_periphery"] = _core_periphery_of(conn, company)
        others = [n for n in dict.fromkeys(names) if n and n != company]
        if others and _hyper_present(conn):
            features["shared_hyperedges"] = _shared_hyperedges(conn, company, others, min_k=min_k)
    except Exception as e:  # noqa: BLE001  # annotation fields degrade; never 500 the host route
        app.logger.exception("hyper features unavailable for %r: %s", company, e)
    finally:
        _release_research_conn(conn)
    return features


def _bundle_names(bundle: dict) -> list[str]:
    """Every related entity a company neighbors bundle carries, all arms."""
    names: list[str] = []
    for key in ("peers", "group_siblings", "suppliers", "customers"):
        names.extend(bundle.get(key) or [])
    names.extend(r["partner"] for r in bundle.get("jv_partners") or [] if r.get("partner"))
    names.extend(r["name"] for r in bundle.get("acquired") or [] if r.get("name"))
    if bundle.get("subsidiary_of"):
        names.append(bundle["subsidiary_of"])
    return names


@app.route("/api/graph/cloud")
def api_graph_cloud():
    """Whole-graph cloud for the Graph tab's cloud mode.

    Returns EVERY entity and EVERY typed edge (SQLite-only, no DuckDB needed),
    plus a ``relationship_types`` summary (edge_type → count + symmetric +
    semantics) for the relationship cloud card.

    Query params:
        edge_type (optional) — restrict the edge set to one relationship
          type; only entities incident to those edges are returned (so the
          cloud stays focused when isolating a relationship).

    Returns:
        {"nodes": [{"id", "label", "entity_type"}],
         "edges": [{"source", "target", "edge_type"}],
         "relationship_types": [{"edge_type", "count", "symmetric", "semantics"}],
         "total_nodes": int, "total_edges": int}
    """
    edge_type = request.args.get("edge_type", "").strip() or None
    conn = get_db_connection()
    try:
        # part_of/has_company retirement (2026-10-19): the pair has no
        # graph_edges rows any more — membership is canonical in the sector
        # hyperedges and PROJECTED here, so the cloud keeps rendering the
        # sector edges every consumer expects (option B's contract: dyadic
        # readers see the pair, the store does not).
        edge_src = _sqlite_edge_union_sql(conn)
        # Positional consumers only: _fetch_pos skips the DuckDBRow
        # wrapper tax (I6, L5) -- the loops below index by position.
        if edge_type:
            edge_rows = _fetch_pos(
                conn.execute(
                    f"SELECT source, target, edge_type FROM ({edge_src}) WHERE edge_type = ?",  # noqa: S608  # constant union, bound type
                    (edge_type,),
                )
            )
        else:
            edge_rows = _fetch_pos(
                conn.execute(f"SELECT source, target, edge_type FROM ({edge_src})")  # noqa: S608
            )
        entity_rows = _fetch_pos(conn.execute("SELECT name, entity_type FROM entities"))
        # Relationship-type counts (full edge set — the summary card always
        # shows the whole corpus, even when the canvas is filtered).
        count_rows = _fetch_pos(
            conn.execute(
                f"SELECT edge_type, COUNT(*) AS n FROM ({edge_src}) "  # noqa: S608
                "GROUP BY edge_type ORDER BY n DESC, edge_type"
            )
        )
    finally:
        _release_research_conn(conn)

    entity_types = {row[0]: row[1] for row in entity_rows}

    nodes = []
    seen: set[str] = set()
    edges = []
    for row in edge_rows:
        source, target, et = row[0], row[1], row[2]
        edges.append({"source": source, "target": target, "edge_type": et})
        for name in (source, target):
            if name not in seen:
                seen.add(name)
                nodes.append(
                    {
                        "id": name,
                        "label": name,
                        "entity_type": entity_types.get(name, "unknown"),
                    }
                )
    # Sort by type so the legend/rendering order is stable.
    nodes.sort(key=lambda n: (n["entity_type"], n["id"]))

    relationship_types = [
        {
            "edge_type": row[0],
            "count": row[1],
            "symmetric": bool(_EDGE_SEMANTICS.get(row[0], {}).get("symmetric", False)),
            "semantics": str(
                _EDGE_SEMANTICS.get(row[0], {}).get("semantics", "custom / derived edge type")
            ),
        }
        for row in count_rows
    ]

    payload = {
        "nodes": nodes,
        "edges": edges,
        "relationship_types": relationship_types,
        "total_nodes": len(nodes),
        "total_edges": len(edges),
    }
    # S3 (sql_read_path_followups_2026_12_12): the 14 MiB body serializes
    # orjson-side with sorted keys (145.5 -> 19.1 ms measured; same parsed
    # body, same key order as jsonify's sort_keys default, same
    # application/json content type). The only orjson dumps site in the
    # app — every other dumps stays stdlib per db_scaling_tuning §6.3.
    # make_response over app.response_class: ty binds the latter to the
    # werkzeug sansio base whose __init__ has no `response` slot (the
    # bytes body lands on `status` — gate_fixes 2026-12-12).
    return make_response(
        jsonio.dumps_bytes(payload, sort_keys=True),
        {"Content-Type": "application/json"},
    )


@app.route("/api/graph/positions")
def api_graph_positions():
    """Precomputed whole-graph layout positions (graph_rendering_overhaul lane 3).

    Serves the ``memory/graph_layout.json`` sidecar — deterministic
    ForceAtlas2 positions computed server-side, hash-gated on the edge set
    (the embed-matrix refresh pattern): unchanged topology = byte-identical
    replay, so the client gets stable cross-visit cloud coordinates without
    running fcose. A stale sidecar (SQLite writes without a refresh)
    recomputes here — first request after a topology change pays the solve
    (~8 s at the 22.8k-node scale on the fa2-anchored-rust kernel lane,
    10.9x over the numpy lane's ~84 s; wall_time_reclaim S1); refresh
    pre-warms it.

    Cache semantics: inherits the /api/graph/* ETag policy (keyed on the
    DuckDB cache's built_at) — consistent with the architecture's "data
    changes only via refresh" contract.

    Returns: {"positions": {id: [x, y]}, "edge_set_hash", "engine",
              "engine_params", "computed_at", "node_count", "edge_count",
              "recomputed": bool}
    """
    conn = get_db_connection()
    try:
        from helpers.graph.layout import load_or_compute_positions

        payload = load_or_compute_positions(conn)
    except ValueError as e:
        # Node ceiling — the engine refuses rather than stalling a refresh.
        return jsonify({"error": str(e), "positions": None}), 503
    except Exception as e:
        app.logger.exception("graph positions failed")
        return jsonify({"error": f"graph positions failed: {e}", "positions": None}), 500
    finally:
        _release_research_conn(conn)
    return jsonify(payload)


# Metrics whose values are scalar floats (sortable, rankable). The label
# metrics (louvain_community, weakly_connected_component) carry int labels
# that group rather than rank — handled separately below.
_SCALAR_GRAPH_METRICS = {
    "pagerank",
    "degree_centrality",
    "betweenness_centrality",
    "local_clustering_coefficient",
    "closeness_centrality",
    "eigenvector_centrality",  # last two added in Bundle G1
    # graph_docs_ui_redesign S1: the four unserved centralities computed &
    # persisted by `make recompute-graph`; all store {"value": float}, so the
    # scalar branch below serves them unchanged.
    "harmonic_centrality",
    "katz_centrality",
    "laplacian_centrality",
    "local_reaching_centrality",
    # hyper_metric_ui_visibility D1: HGX lanes (make recompute-hyper / maint
    # TIER2) — value carries {"value": float, "s", "sources", "weighted"}; the
    # scalar branch reads $.value, the provenance keys describe the fit and
    # are ignored here.
    "ho_pagerank",
    "s_betweenness",
    "s_closeness",
    # hyper_core_periphery_port S3: repo-native core-periphery MLE lane (make
    # recompute-hyper / maint TIER2) — value carries {"value": float,
    # "seed", "n_iter"}; same scalar branch as the HGX centralities above.
    "core_periphery",
    # scipy_personalized_pagerank §3.3: seed-conditioned rows persisted by
    # `scipy_bridge.py pagerank-personalized --apply` / `--all-ppr-top50`.
    # (ppr_results_table §C: those rows moved to ppr_results; this entry
    # is a deferred pointer, not a graph_analytics serve path.)
    # "pagerank_personalized",  # removed — see ppr_results_table (seed-keyed table)
}
# Label metrics: value is an int community/component/block id. Ranked/grouped,
# not sorted by value. hypermmsbm_community stores {"block": int,
# "memberships": {...}} — argmax block only; soft memberships stay internal
# (hy-MMSBM is overlapping; the groups shape is single-label).
_LABEL_GRAPH_METRICS = {
    "louvain_community",
    "weakly_connected_component",
    "hypermmsbm_community",
    "hysc_community",
    "semantic_cluster",
}
# Structured-payload metrics: value JSON is not {"value": float}; each gets
# its own response shape in the handler below (graph_docs_ui_redesign §4.3).
_PAYLOAD_GRAPH_METRICS = {"link_prediction", "voterank"}
# Union — the full allowlist served by /api/graph/metrics/<metric>.
_GRAPH_METRIC_ALLOWLIST = _SCALAR_GRAPH_METRICS | _LABEL_GRAPH_METRICS | _PAYLOAD_GRAPH_METRICS


def _graph_metric_payload(conn, metric_lc: str, top: int, entity_filter):
    """Serve a structured-payload metric (voterank seeds, or the
    link_prediction rows capped by ``top`` unless ``entity_filter``
    names one entity). Reads freshest-first (ORDER BY computed_at
    DESC) so a mixed-generation store serves the newest write, not
    whichever row the autoindex scan happens to hit first — that
    ordering served a 2.5-month-old seed list (graph_analytics_integrity
    D2)."""
    rows = conn.execute(
        "SELECT entity_name, value, computed_at FROM graph_analytics "
        "WHERE metric = ? ORDER BY computed_at DESC",
        (metric_lc,),
    ).fetchall()
    if metric_lc == "voterank":
        # Graph-valued: every seed row carries the same ordered
        # {"seeds": [...]} list — serve it once, from the freshest
        # row that parses.
        seeds: list[str] = []
        for r in rows:
            try:
                parsed = jsonio.loads(r["value"])
            except ValueError, TypeError:
                continue
            cand = parsed.get("seeds")
            if isinstance(cand, list) and cand:
                seeds = [s for s in cand if isinstance(s, str)]
                break
        return jsonify(
            {
                "metric": metric_lc,
                "total": len(seeds),
                "seeds": seeds,
            }
        )
    # link_prediction: node-keyed rows, each carrying that node's
    # candidate list. Ranked by best candidate score desc.
    # polyadic_adoption S3: every row also carries the entity's
    # persisted core-periphery coreness (None when the lane has not
    # run for it) — one read, keyed by entity.
    cp = {
        r[0]: float(r[1])
        for r in conn.execute(
            "SELECT entity_name, CAST(json_extract(value, '$.value') AS REAL)"
            " FROM graph_analytics WHERE metric = 'core_periphery'"
            " AND json_extract(value, '$.value') IS NOT NULL"
        ).fetchall()
        if r[1] is not None
    }
    entities: list[dict] = []
    for r in rows:
        try:
            parsed = jsonio.loads(r["value"])
        except ValueError, TypeError:
            continue
        cands = [
            {"name": c.get("name"), "score": c.get("score")}
            for c in parsed.get("candidates", [])
            if isinstance(c, dict)
        ]
        if entity_filter and r["entity_name"].lower() != entity_filter.lower():
            continue
        entities.append(
            {
                "entity": r["entity_name"],
                "method": parsed.get("method"),
                "edge_types": parsed.get("edge_types", []),
                "best_score": max(
                    (c["score"] for c in cands if isinstance(c.get("score"), (int, float))),
                    default=0.0,
                ),
                "candidates": cands,
                "core_periphery": cp.get(r["entity_name"]),
            }
        )
    entities.sort(key=lambda e: e["best_score"], reverse=True)
    # `top` caps the served rows like the scalar branch (default 10,
    # max 500); `total` stays the full scored population. Before the
    # cap the live store served 13,946 rows / 52.6 MB / ~2.1 s per
    # request; the UI slices client-side and reads `total` for its
    # "of N" line, so it is unaffected. An explicit ?entity= is
    # already one row and is never capped.
    n_scored = len(entities)
    if not entity_filter:
        entities = entities[:top]
    return jsonify(
        {
            "metric": metric_lc,
            "total": n_scored,
            "entities": entities,
        }
    )


def _graph_metric_scalar(conn, metric_lc: str, top: int, entity_filter):
    """Ranked scalar metric: value JSON is ``{"value": float}``, with the
    json_extract + CAST + ORDER BY pushed into SQL (Bundle V2)."""
    # value JSON is {"value": float}. Bundle V2: push the json_extract
    # + CAST + ORDER BY into SQL (was: per-row json.loads in Python +
    # Python sort). json_extract returns the value; CAST(...AS REAL)
    # filters non-numeric; ORDER BY ... DESC does the sort in SQLite.
    # Malformed JSON → json_extract returns NULL → CAST fails →
    # filtered out by the `v IS NOT NULL` guard (matches the old
    # try/except + isinstance check).
    if entity_filter:
        rows = conn.execute(
            """
            SELECT entity_name,
                   CAST(json_extract(value, '$.value') AS REAL) AS v
            FROM graph_analytics
            WHERE metric = ? AND entity_name = ? COLLATE NOCASE
              AND json_extract(value, '$.value') IS NOT NULL
            """,
            (metric_lc, entity_filter),
        ).fetchall()
        ranked = [{"entity": r["entity_name"], "value": float(r["v"])} for r in rows]
        total = len(ranked)
    else:
        # B3: COUNT(*) OVER() piggybacks the total on the same scan
        # the ranked query already does — one round-trip instead of
        # two (avoids re-scanning graph_analytics for a bare COUNT).
        rows = conn.execute(
            """
            SELECT entity_name,
                   CAST(json_extract(value, '$.value') AS REAL) AS v,
                   COUNT(*) OVER () AS total
            FROM graph_analytics
            WHERE metric = ?
              AND json_extract(value, '$.value') IS NOT NULL
            ORDER BY CAST(json_extract(value, '$.value') AS REAL) DESC
            LIMIT ?
            """,
            (metric_lc, top),
        ).fetchall()
        ranked = [{"entity": r["entity_name"], "value": float(r["v"])} for r in rows]
        total = rows[0]["total"] if rows else 0
    return jsonify(
        {
            "metric": metric_lc,
            "total": total,
            "ranked": ranked,
        }
    )


def _graph_metric_labels(conn, metric_lc: str):
    """Label metric (community / block / cluster / componentId), grouped by
    label; the per-label modularity (if present) is surfaced once at the
    top level, not duplicated per group."""
    # Label metric: value JSON is {"community": int},
    # {"componentId": int}, or {"block": int} (+ "modularity" for
    # louvain, G2; hy-MMSBM adds soft memberships, ignored here).
    # Group by label; the per-label modularity (if present) is
    # surfaced once at the top level, not duplicated per group.
    label_key = {
        "louvain_community": "community",
        "hypermmsbm_community": "block",  # D1: HGX hy-MMSBM argmax block
        "hysc_community": "block",  # HGX HySC (hypergraph spectral) argmax block
        "semantic_cluster": "cluster",  # e-means argmax cluster id
    }.get(metric_lc, "componentId")
    rows = conn.execute(
        "SELECT entity_name, value FROM graph_analytics WHERE metric = ? ORDER BY entity_name",
        (metric_lc,),
    ).fetchall()
    groups: dict[int, list[str]] = {}
    modularity = None
    for r in rows:
        try:
            parsed = jsonio.loads(r["value"])
        except ValueError, TypeError:
            continue
        label = parsed.get(label_key)
        if isinstance(label, int):
            groups.setdefault(label, []).append(r["entity_name"])
        if modularity is None and "modularity" in parsed:
            modularity = parsed["modularity"]
    group_list = [
        {"label": label, "size": len(members), "members": members}
        for label, members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    payload = {
        "metric": metric_lc,
        "total": sum(len(m) for m in groups.values()),
        "groups": group_list,
    }
    if modularity is not None:
        payload["modularity"] = modularity
    return jsonify(payload)


@app.route("/api/graph/metrics/<metric>")
def api_graph_metrics(metric: str):
    """Serve a computed graph metric from graph_analytics (Bundle J3).

    graph_analytics held pagerank/betweenness/louvain/wcc but no route read
    it — the API exposed structural queries only. This endpoint surfaces the
    computed centrality/community scores so consumers (UI, scripts) can ask
    "top-N by PageRank" or "which community is X in?" without hitting the CLI.

    All-SQLite (no DuckDB needed) — graph_analytics is refreshed by
    `make recompute-graph` (dyadic) and `make recompute-hyper` (HGX
    ho_pagerank/s_betweenness/s_closeness/hypermmsbm_community +
    core_periphery), not by the DuckDB cache rebuild.

    Path param: metric (one of the allowlist below; 400 otherwise).
    Query params:
      - top=N  : limit scalar-metric rankings to the top N entities (default
                 10, max 500). Ignored for label metrics; caps link_prediction
                 rows too (its ``total`` stays the full population).
      - entity=<name> : optional — return only the row(s) for this entity
                        (case-insensitive). For label metrics, still returns
                        the entity's label only (use the ranking shape).

    Response shape (scalar metrics):
      {"metric": ..., "total": N, "ranked": [{"entity": ..., "value": float}, ...]}
    Response shape (label metrics):
      {"metric": ..., "total": N, "groups": [
         {"label": int, "size": int, "members": [name, ...]}, ...]}
    Response shape (voterank, graph_docs_ui_redesign S1):
      {"metric": ..., "total": N, "seeds": [name, ...]}
    Response shape (link_prediction, graph_docs_ui_redesign S1):
      {"metric": ..., "total": N, "entities": [
         {"entity": ..., "method": ..., "edge_types": [...], "best_score": float,
          "candidates": [{"name": ..., "score": ...}, ...]}, ...]}
    """
    # Normalise + validate the metric name. graph_analytics stores metric
    # names in lowercase; accept case-insensitively for URL friendliness.
    metric_lc = metric.lower()
    if metric_lc not in _GRAPH_METRIC_ALLOWLIST:
        return jsonify(
            {
                "error": f"unknown metric {metric!r}",
                "valid_metrics": sorted(_GRAPH_METRIC_ALLOWLIST),
            }
        ), 400

    # Parse top= (scalar metrics only). Capped at 500 to bound payload size.
    top = 10
    raw_top = request.args.get("top")
    if raw_top is not None:
        try:
            top = int(raw_top)
        except ValueError:
            return jsonify({"error": "top must be an integer"}), 400
        if top < 1 or top > 500:
            return jsonify({"error": "top must be between 1 and 500"}), 400

    entity_filter = request.args.get("entity", "").strip() or None

    conn = get_db_connection()
    try:
        if metric_lc in _PAYLOAD_GRAPH_METRICS:
            return _graph_metric_payload(conn, metric_lc, top, entity_filter)
        if metric_lc in _SCALAR_GRAPH_METRICS:
            return _graph_metric_scalar(conn, metric_lc, top, entity_filter)
        return _graph_metric_labels(conn, metric_lc)
    finally:
        _release_research_conn(conn)


@app.route("/api/graph/co-mentions")
def api_graph_co_mentions():
    """C1: Top entities by co-mention frequency.

    Query params:
      - top=N: number of entities (default 20, max 500).

    Returns: {"ranked": [{"entity": ..., "co_mentions": int}, ...]}
    """
    from helpers.graph.query import co_mention_top

    top = 20
    raw_top = request.args.get("top")
    if raw_top is not None:
        try:
            top = max(1, min(500, int(raw_top)))
        except ValueError:
            return jsonify({"error": "top must be an integer"}), 400
    conn = get_db_connection()
    try:
        return jsonify({"ranked": co_mention_top(top, conn=conn)})
    finally:
        _release_research_conn(conn)


@app.route("/api/graph/bridges")
def api_graph_bridges():
    """C3: Cross-sector bridges — M&A and JV activity between sector pairs.

    Returns: {"bridges": [{"edge_type": ..., "sector_a": ..., "sector_b": ...,
             "count": int}, ...]}
    """
    from helpers.graph.query import cross_sector_bridges

    conn = get_db_connection()
    try:
        return jsonify({"bridges": cross_sector_bridges(conn=conn)})
    finally:
        _release_research_conn(conn)


@app.route("/api/graph/edges-by-year")
def api_graph_edges_by_year():
    """C4: Temporal edge formation — M&A and JV activity by year.

    Returns: {"timeline": [{"year": "YYYY", "edge_type": ..., "count": int}, ...]}
    """
    from helpers.graph.query import edges_by_year

    conn = get_db_connection()
    try:
        return jsonify({"timeline": edges_by_year(conn=conn)})
    finally:
        _release_research_conn(conn)


def _ppr_params() -> tuple[tuple[dict, int] | None, tuple[str, float, bool, int] | None]:
    """``((error payload, status), None)`` or ``(None, (seed, alpha, sector, top))``
    for the personalized-PageRank route — every query-param rule lives here."""
    seed = request.args.get("seed", "").strip()
    if not seed:
        return ({"error": "seed is required (entity name)"}, 400), None
    sector = request.args.get("sector", "") in ("1", "true", "yes")
    alpha_raw = request.args.get("alpha", "0.85")
    try:
        alpha = float(alpha_raw)
    except TypeError, ValueError:
        return ({"error": f"alpha must be a number, got {alpha_raw!r}"}, 400), None
    if not 0 < alpha < 1:
        return ({"error": f"alpha must be in (0, 1), got {alpha!r}"}, 400), None
    top_raw = request.args.get("top", "20")
    try:
        top = int(top_raw)
    except TypeError, ValueError:
        return ({"error": f"top must be an integer, got {top_raw!r}"}, 400), None
    if not 1 <= top <= 100:
        return ({"error": f"top must be in 1..100, got {top!r}"}, 400), None
    return None, (seed, alpha, sector, top)


def _ppr_memo_get(key) -> tuple[int, list[dict]] | None:
    """Memo hit for ``key`` (moved to the LRU tail); None on a miss."""
    with _PPR_RESULT_MEMO_LOCK:
        hit = _PPR_RESULT_MEMO.get(key) if key is not None else None
        if hit is not None:
            _PPR_RESULT_MEMO.move_to_end(key)
    return hit


def _ppr_memo_put(key, n: int, ranked: list[dict]) -> None:
    """Store one result, evicting the oldest past ``_PPR_RESULT_MEMO_MAX``."""
    if key is None:
        return
    with _PPR_RESULT_MEMO_LOCK:
        _PPR_RESULT_MEMO[key] = (n, ranked)
        while len(_PPR_RESULT_MEMO) > _PPR_RESULT_MEMO_MAX:
            _PPR_RESULT_MEMO.popitem(last=False)  # evict oldest


@app.route("/api/graph/personalized-pagerank")
def api_graph_personalized_pagerank():
    """Scipy personalized PageRank: seed-conditioned walk proximity.

    Ranked desc by score over the centrality projection (`listed_on_index`
    excluded). Read-only; no persistence.

    Query params:
      - seed=<entity> (required; 400 if missing/unknown)
      - alpha=0.85 (default; must be in (0,1); 400 otherwise)
      - top=20 (default; 1..100; 400 otherwise)
      - sector=1 (optional; hybrid per-sector scope — the seed's sector
        cohort ∪ its direct relational neighbours, proposal §5c)

    Returns: {"seed": ..., "alpha": ..., "sector": <bool>,
              "source": "memo" | "compute",
              "n": <projection size>,
              "results": [{"entity": ..., "score": ...}, ...]}

    Repeat requests with the same (seed, alpha, sector) under an unchanged
    store generation answer from an in-process memo (source: "memo").
    """
    from helpers.graph.algorithms import compute

    bad, params = _ppr_params()
    if bad is not None:
        return jsonify(bad[0]), bad[1]
    seed, alpha, sector, top = params  # ty: ignore[not-iterable]
    conn = get_db_connection()
    try:
        gen = _memo_generation(conn)
        key = (seed, alpha, sector, gen) if gen is not None else None
        hit = _ppr_memo_get(key)
        if hit is not None:
            n, ranked = hit
            source = "memo"
        else:
            try:
                result = compute(
                    "pagerank_personalized",
                    seed=seed,
                    alpha=alpha,
                    sector_scope=sector,
                )
            except (KeyError, ValueError) as e:
                return jsonify({"error": str(e)}), 400
            # top is validated to 1..100 above, so the top-100 slice covers
            # every request this key can serve; `n` stays exact.
            ordered = sorted(result.items(), key=lambda kv: (-kv[1], kv[0]))[:100]
            n = len(result)
            ranked = [{"entity": name, "score": float(value)} for name, value in ordered]
            source = "compute"
            _ppr_memo_put(key, n, ranked)
    finally:
        _release_research_conn(conn)
    return jsonify(
        {
            "seed": seed,
            "alpha": alpha,
            "sector": sector,
            "source": source,
            "n": n,
            "results": ranked[:top],
        }
    )


def _is_same_origin_request() -> bool:
    """Reject cross-site browser requests to write endpoints (CSRF).

    The refresh POST needs no preflight (simple request), so any page open
    in the operator's browser could rebuild the graph cache at
    127.0.0.1:5200. A browser sends Origin (or Referer) on cross-site
    POSTs; non-browser callers (curl, make, the CLI) send neither and are
    allowed. Same-origin means the Origin host[:port] equals the Host
    header the request arrived on.
    """
    origin = request.headers.get("Origin")
    if origin is None:
        referer = request.headers.get("Referer")
        origin = urlsplit(referer).scheme + "://" + urlsplit(referer).netloc if referer else None
    if origin is None:
        return True
    return urlsplit(origin).netloc == request.host


@app.route("/api/graph/refresh", methods=["POST"])
def api_graph_refresh():
    """Rebuild the disk-based DuckDB cache and reset the long-lived connection.

    Call after parse_newsletter --apply / derive-relations / stub-batch runs
    so the disk cache picks up new edges. Equivalent to ``make graph-rebuild``
    but also drops the cached connection so the next request re-opens against
    the freshly-built file. Idempotent; safe to call repeatedly.

    Order matters: we reset (close) the long-lived connection FIRST so the
    DuckDB file is free for rebuild to open it read-write. DuckDB allows
    either one read-write OR many read-only connections per file, never
    both — if we rebuilt before resetting, the Flask connection's read-
    write lock would block the rebuild.

    Returns 200 on success. On rebuild failure (e.g. the SQLite file is
    mid-write) returns 500 with the error in the body — the connection is
    still reset, so the next request will trigger a cold rebuild, but the
    operator gets an honest failure signal rather than a false success.

    Data-only since centrality_rebuild_contract (2026-09-22): the ten
    v_centrality_* tables are dropped, not re-stamped — centrality
    reads fall back to live compute until the explicit
    ``make stamp-centrality`` lane runs. (This is what keeps refresh
    fast: the BFS-family stamp costs minutes at the 56k-edge scale.)
    """
    if not _is_same_origin_request():
        return jsonify({"status": "error", "message": "cross-origin request refused"}), 403
    _reset_graph_connection()
    try:
        from helpers.graph.query import rebuild

        rebuild()
    except Exception as e:
        app.logger.error("graph rebuild failed: %s", e)
        return jsonify({"status": "error", "message": f"rebuild failed: {e}"}), 500
    # Pre-warm the layout-positions sidecar (graph_rendering_overhaul lane 3):
    # hash-gated, so an unchanged edge set is a no-op. Non-fatal — a failure
    # here leaves the sidecar stale and /api/graph/positions self-heals.
    layout_note = ""
    try:
        from helpers.graph.layout import load_or_compute_positions

        _conn = get_db_connection()
        try:
            payload = load_or_compute_positions(_conn)
        finally:
            _release_research_conn(_conn)
        layout_note = (
            f"; layout positions {'recomputed' if payload.get('recomputed') else 'reused'}"
        )
    except Exception as e:  # noqa: BLE001  # advisory for the refresh response
        app.logger.warning("layout positions refresh skipped: %s", e)
    return jsonify({"status": "ok", "message": f"graph rebuilt and connection reset{layout_note}"})


# --------------------------------------------------------------------------- #
# Security headers                                                             #
# --------------------------------------------------------------------------- #
# SEC-3 hardening (private security review, Phase 3):
# all scripts/styles are vendored under /static/vendor/ (same-origin), so the
# CSP can be closed to 'self'. Two deliberate deviations from the strictest
# form, both documented:
#   - style-src 'unsafe-inline': the templates use inline style="" attributes
#     (display toggles) and the syntax highlighters emit per-token inline
#     styles. Blocking those would break the UI; no external styles exist.
#   - img-src data: lightbox/thumbnail placeholders use data: URIs.
@app.after_request
def _security_headers(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# --------------------------------------------------------------------------- #
# JSON error handlers                                                          #
# --------------------------------------------------------------------------- #
# Scope to /api/ paths so browser navigation 404s (e.g. /entity/Unknown) keep
# rendering HTML — only JSON-consuming clients get JSON. For non-API paths we
# fall back to a minimal HTML page (Flask's default 404 handler is replaced
# once a custom @app.errorhandler(404) is registered, so we have to render the
# fallback ourselves).

_DEFAULT_404_HTML = (
    "<!DOCTYPE html><html><head><title>404 Not Found</title></head>"
    "<body><h1>Not Found</h1>"
    "<p>The requested URL was not found on the server.</p>"
    "</body></html>"
)


@app.errorhandler(404)
def _api_not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": e.description or "not found"}), 404
    return _DEFAULT_404_HTML, 404


@app.errorhandler(400)
def _api_bad_request(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": e.description or "bad request"}), 400
    # Minimal HTML fallback for non-API paths (browser navigation etc.).
    # e.description can carry request-derived text (e.g. abort(400,
    # description=str(e))), so it MUST be escaped before interpolation.
    from markupsafe import escape

    return (
        "<!DOCTYPE html><html><head><title>400 Bad Request</title></head>"
        f"<body><h1>Bad Request</h1><p>{escape(e.description or 'bad request')}</p></body></html>",
        400,
    )


if __name__ == "__main__":
    # Dev default is loopback (SEC-5 Phase 4, Addendum 7 §F): gunicorn never
    # runs this block, so the deploy path is unaffected. Opt back into LAN
    # exposure explicitly via FLASK_HOST=0.0.0.0.
    host = os.getenv("FLASK_HOST", "127.0.0.1")
    port = int(os.getenv("FLASK_PORT", 5200))
    debug_mode = os.getenv("FLASK_DEBUG", "False").lower() in ["true", "1", "t"]
    app.run(host=host, port=port, debug=debug_mode)
