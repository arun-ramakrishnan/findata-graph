#!/usr/bin/env python3
"""Onager-backed graph algorithms (replaces the NetworkX bridge in
``helpers/graph/algorithms.py`` for eigenvector / closeness / betweenness /
louvain / degree centrality).

Onager is a DuckDB *community* extension (Rust, Apache-2.0) that exposes
native graph-analytics table functions. Its contract is deliberately simple:
every function takes a **plain edge table** ``(src BIGINT, dst BIGINT,
optional weight DOUBLE)`` as a subquery and returns rows. There is no
property-graph model, no vertex/edge label tables, and nothing is persisted
— Onager is pure compute over whatever edge subquery you hand it.

That means Onager needs **no new table format and stores nothing of its own**.
It operates on the *same* ``graph_edges`` data the retired DuckPGQ layer
used (2026-08-14; see the duckpgq_retirement archive), just projected as
``(src, dst, weight)``. Onager reads the edges via a subquery over the SQLite
``graph_edges`` table that is attached to the DuckDB connection as ``fin``.

Because our ``graph_edges.source/target`` columns store **entity names** (not
integer ids), and Onager requires ``src``/``dst`` to be ``BIGINT``, we remap
entity names to deterministic integer ids. For the DB-backed path this remap
is done **entirely in SQL** (a ``row_number()`` over the distinct endpoint
names) which is far faster than pulling every edge into Python and re-inserting
it (DuckDB's ``executemany`` is pathologically slow — ~5s for ~4k rows, versus
~15ms for the SQL remap). Synthetic callers that pass an ``edges=`` list get a
single batched ``VALUES`` insert instead.

Storage summary
---------------
* Onager: no persistent tables. We materialise two temp tables per call:
  ``_onager_int`` (name -> int id) and ``_onager_e`` (remapped edges), inside
  the caller's DuckDB connection.
* duckpgq: RETIRED entirely (Phases A-E, 2026-08-14 — see
  doc/improvements/archive/graph/duckpgq_retirement.txt). There is no property
  graph; ``query.py`` materialises plain ``v_node`` / ``e_*`` tables and all
  pattern queries are plain SQL JOINs. See doc/design/graph_design.md.
"""

from __future__ import annotations

import contextlib
import hashlib
import heapq
import re
import threading
from typing import Any

import duckdb

# graph_edges is attached to the DuckDB connection as `fin` (SQLite, read-only)
# by connect() in helpers/graph/query.py.
_EDGE_TABLE = "fin.graph_edges"

# Gen-keyed connection + materialization cache (corrected S1).
# Mirrors P2.3 query.cache: per (generation, edge_types_tuple).
# Invalidated by clear_graph_cache() (bumps SQLite generation).
_ONAGER_CONN: dict[tuple[str, tuple[str, ...] | None], duckdb.DuckDBPyConnection] = {}
_ONAGER_MAT: set[tuple[str, tuple[str, ...] | None]] = set()


def _onager_cache_key(
    edge_types: list[str] | None = None,
) -> tuple[str, tuple[str, ...] | None]:
    """Cache key = (generation, edge_types_tuple) — None = ALL."""
    from helpers.graph.query import _current_generation_for_cache

    gen = _current_generation_for_cache() or "no-gen"
    et = tuple(sorted(edge_types)) if edge_types else None
    return (gen, et)


def _get_onager_connection(
    edge_types: list[str] | None = None,
) -> duckdb.DuckDBPyConnection:
    """Return cached DuckDB connection with onager loaded (owns=False)."""
    key = _onager_cache_key(edge_types)
    if key in _ONAGER_CONN:
        return _ONAGER_CONN[key]
    # Build fresh: repo memory cap. The unsigned flag is gone with the
    # vendored build (retired 2026-11-20); the signed distribution loads
    # flaglessly.
    from helpers.core.duckdb_shared import memory_cap_config

    con = duckdb.connect(config=memory_cap_config()["config"])
    con.execute("LOAD sqlite;")
    _load_onager(con)
    _ONAGER_CONN[key] = con
    return con


def _invalidate_onager_cache() -> None:
    """Called by clear_graph_cache() — closes all cached conns, clears mats."""
    for con in _ONAGER_CONN.values():
        try:
            con.close()
        except Exception:  # noqa: S110  # best-effort close; ignore failure
            pass
    _ONAGER_CONN.clear()
    _ONAGER_MAT.clear()


def _edge_source_sql(con: duckdb.DuckDBPyConnection) -> str:
    """SQL source for the edge projection — dyads UNION the projected
    sector-membership pair.

    part_of/has_company retirement (2026-10-19): the pair has no
    ``fin.graph_edges`` rows any more; membership is canonical in the
    hyperedges. Onager materialises straight from ``fin.graph_edges``, so
    without this union every ``edge_types=['part_of','has_company']`` call
    (pagerank/wcc over ``BelongsTo``) silently sees an EMPTY graph — which
    is exactly how `tests/test_graph.py::TestPhase3NativeAlgorithms`
    caught it (pagerank over BelongsTo returned 0 rows against 1,208
    projected memberships).

    Returns the plain table when the incidence store is absent (a
    pre-retirement restore, where the dyads are still the source).
    """
    # hyper_incidences lives in the attached SQLite DB. DuckDB does not
    # expose the attachment's sqlite_master reliably, so probe the table
    # itself and treat a catalog miss as "no store" (pre-retirement restore).
    try:
        con.execute("SELECT COUNT(*) FROM fin.hyper_incidences").fetchone()
        has_store = 1
    except duckdb.Error:
        has_store = 0
    if not has_store:
        return _EDGE_TABLE
    return """
        (SELECT source, target, edge_type, weight, valid_from, valid_to
         FROM fin.graph_edges
         UNION ALL
         SELECT hi.entity_name, he.label, 'part_of',
                COALESCE(hi.weight, he.weight), hi.valid_from, hi.valid_to
         FROM fin.hyper_incidences hi
         JOIN fin.hyper_edges he ON he.id = hi.edge_id
         WHERE he.edge_type = 'sector'
         UNION ALL
         SELECT he.label, hi.entity_name, 'has_company',
                COALESCE(hi.weight, he.weight), hi.valid_from, hi.valid_to
         FROM fin.hyper_incidences hi
         JOIN fin.hyper_edges he ON he.id = hi.edge_id
         WHERE he.edge_type = 'sector')
    """


# --------------------------------------------------------------------------- #
# Connection handling
# --------------------------------------------------------------------------- #
class OnagerUnavailable(RuntimeError):
    """The onager extension is not installed for this DuckDB build.

    Onager loads from the signed community-repo distribution
    (``INSTALL onager FROM community;``). On a box where it is absent,
    ``LOAD onager`` fails with ``IO Error: Extension ... not found``.
    Callers that can degrade gracefully (the graph-algos and
    suggest-relations CLIs, the advisory legs behind them) catch this
    and skip the onager lane instead of dying with a traceback.
    """


def _load_onager(con: duckdb.DuckDBPyConnection) -> None:
    """LOAD onager, translating a missing extension into the typed
    ``OnagerUnavailable`` signal (the raw duckdb.IOException is an
    implementation detail of the distribution gap).

    The vendored build (``models/onager/bin/``, ``ONAGER_VENDORED_EXTENSION``)
    was RETIRED 2026-11-20: the signed upstream distribution now serves the
    2.0.1 artifact (``INSTALL onager FROM community;``), so only the trusted
    ``LOAD onager`` path remains. A con that cannot load it degrades to the
    fallbacks — the never-abort posture.
    """
    try:
        con.execute("LOAD onager;")
    except duckdb.Error as exc:
        raise OnagerUnavailable("onager extension unavailable (no signed distribution)") from exc


def connect_kwargs() -> dict[str, Any]:
    """``duckdb.connect`` kwargs for onager lanes.

    Since the vendored build was retired (2026-11-20), onager loads from the
    signed upstream distribution (``INSTALL onager FROM community;``) with a
    flagless connection. This now only enforces the repo memory cap; it is
    kept as the single connection factory used by every onager lane (and by
    the graph build path / quack server child so they share one config).
    """
    from helpers.core.duckdb_shared import memory_cap_config

    return memory_cap_config()


def _prepare(
    con: duckdb.DuckDBPyConnection | None,
    edge_types: list[str] | None = None,
) -> tuple[duckdb.DuckDBPyConnection, bool]:
    """Return (con, owns).
    - con=None: return cached onager connection (owns=False, do NOT close).
    - con supplied: load onager (idempotent); owns=False.
    """
    if con is None:
        return _get_onager_connection(edge_types), False
    _load_onager(con)
    return con, False


# --------------------------------------------------------------------------- #
# Edge materialisation (the name->int remap)
# --------------------------------------------------------------------------- #
def _where(edge_types: list[str] | None) -> tuple[str, list[str]]:
    """Return a ``(WHERE clause, params)`` fragment filtering by edge_type.

    Uses DuckDB *numbered* parameters (``$1``) rather than positional ``?``
    because the fragment is interpolated more than once in the same
    statement (``_materialize_from_db`` filters both the source and target
    endpoint subqueries); numbered parameters may repeat, positional ones
    may not.
    """
    if not edge_types:
        return "", []
    ph = ",".join(f"${i + 1}" for i in range(len(edge_types)))
    return f" WHERE edge_type IN ({ph})", list(edge_types)


# Perf (2026-08-26): duckdb's Python client imports pandas (~0.5s) on the
# FIRST parameterized execute of the process — measured via import-spy, it
# fires inside _materialize_from_db's first con.execute(sql, params). The
# link-predict CLI budget is 2.0s, so that fixed tax matters. Edge-type
# names are simple identifiers; when they pass the strict pattern below we
# inline them as SQL literals instead of binding parameters, which skips
# the pandas-importing binding path entirely. Non-matching names fall back
# to parameter binding (correctness over speed).
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _where_inline(edge_types: list[str] | None, as_of: str | None = None) -> str:
    """Literal-inlined variant of :func:`_where` (no param binding).

    Returns "" for no filter. Raises ValueError on anything that does not
    look like a bare snake_case identifier — callers never pass arbitrary
    user text here (CLI --edge-type values are validated upstream), but the
    check makes inlining unconditionally safe.

    ``as_of`` (S3 temporal): appends an as-of validity filter — an edge is
    valid at date D when it starts on/before D (or has no start) and ends
    after D (or has no end). Must be a bare ISO date (YYYY-MM-DD); validated
    before inlining for the same reason as edge types.
    """
    if not edge_types and as_of is None:
        return ""
    for t in edge_types or []:
        if not _IDENT_RE.match(t):
            raise ValueError(f"edge type not a bare identifier: {t!r} — refusing to inline")
    if as_of is not None and not _DATE_RE.match(as_of):
        raise ValueError(f"as_of not a bare ISO date: {as_of!r} — refusing to inline")
    parts = []
    if edge_types:
        lst = ", ".join(f"'{t}'" for t in edge_types)
        parts.append(f"edge_type IN ({lst})")
    if as_of is not None:
        parts.append(f"(valid_from IS NULL OR valid_from <= DATE '{as_of}')")
        parts.append(f"(valid_to IS NULL OR valid_to > DATE '{as_of}')")
    return " WHERE " + " AND ".join(parts)


def _fin_is_wire(con: duckdb.DuckDBPyConnection) -> bool:
    """True when ``fin`` is a quack wire attach (S6 cutover).

    The materialization's multi-scan CTAS is not supported over two wire
    attachments (the quack executor's streaming-scan limit —
    "Multiple streaming scans or streaming scans + CTAS / insert in the
    same query"), so the wire shape takes the fetch-then-register path:
    one plain SELECT (single streaming statement — wire-safe), then the
    CTAS reads a registered LOCAL arrow table. A file-attached fin
    (type 'sqlite' / 'duckdb') keeps the direct SQL path.
    """
    try:
        row = con.execute(
            "SELECT type FROM duckdb_databases() WHERE database_name = 'fin'"
        ).fetchone()
    except duckdb.Error:
        return False
    return row is not None and row[0] == "quack"


def _materialize_from_db(
    con: duckdb.DuckDBPyConnection,
    edge_types: list[str] | None,
    as_of: str | None = None,
) -> bool:
    """Build ``_onager_int`` (name -> int id) and ``_onager_e`` (remapped
    edges) directly from ``fin.graph_edges`` using SQL.

    Returns ``True`` if any edges were materialised, ``False`` if the edge
    table is empty.
    """
    # Inlined literals, not bound params: duckdb's python client imports
    # pandas (~0.5s fixed cost) on the first parameterized execute. See
    # _where_inline above.
    where = _where_inline(edge_types, as_of)
    edge_src = _edge_source_sql(con)
    wire = _fin_is_wire(con)
    if wire:
        import pyarrow as pa

        # One plain statement over the wire (the filter rides along), then
        # the CTASes below read the registered LOCAL table — no remote
        # scans inside a CTAS, which the quack executor refuses.
        rows = con.execute(
            f"SELECT source, target, TRY_CAST(weight AS DOUBLE) AS weight "  # noqa: S608  # edge_src/where are schema-constant / _where_inline-validated
            f"FROM {edge_src}{where}"
        ).fetchall()
        con.register(
            "_fin_edges_local",
            pa.table(
                {
                    "source": pa.array([r[0] for r in rows], pa.string()),
                    "target": pa.array([r[1] for r in rows], pa.string()),
                    "weight": pa.array(
                        [None if r[2] is None else float(r[2]) for r in rows], pa.float64()
                    ),
                }
            ),
        )
        edge_from = "_fin_edges_local"
        int_where = ""  # the fetch already applied the filter
        e_where = ""
    else:
        edge_from = edge_src  # already parenthesized by _edge_source_sql
        int_where = where
        e_where = where
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _onager_int AS
        SELECT name, (row_number() OVER (ORDER BY name) - 1)::BIGINT AS nid
        FROM (
            SELECT source AS name FROM {edge_from}{int_where}
            UNION
            SELECT target AS name FROM {edge_from}{int_where}
        );
        """,  # noqa: S608
    )
    # ORDER BY src, dst (maint_full_zero_churn F3): without it the parallel
    # scan hands louvain a different edge order every run, and onager's
    # community detection is order-sensitive — pinning the input order is
    # one half of the determinism fix (the other half is the fixed seed).
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _onager_e AS
        SELECT s.nid AS src, t.nid AS dst,
               COALESCE(TRY_CAST(e.weight AS DOUBLE), 1.0) AS weight
        FROM {edge_from} e
        JOIN _onager_int s ON s.name = e.source
        JOIN _onager_int t ON t.name = e.target{e_where}
        ORDER BY src, dst;
        """,  # noqa: S608
    )
    row = con.execute("SELECT count(*) FROM _onager_e").fetchone()
    if wire:
        # duckdb 2.0: unregister() refuses a connection with a pending
        # result (the register()/temp-table reads leave one) — same drain
        # the embeddings path does before register().
        con.execute("SELECT 1").fetchall()  # duckdb2-drain
        con.unregister("_fin_edges_local")
    return row is not None and row[0] > 0


def _materialize_edges(con: duckdb.DuckDBPyConnection, edges: list[tuple[int, int, float]]) -> None:
    """Materialise ``_onager_e`` from a Python edge list.

    The old path built one giant ``INSERT ... VALUES`` SQL string (a 2026-08-15
    replacement for DuckDB ``executemany``, which was pathologically slow).
    Stage through a registered Arrow relation instead: same local-relation
    pattern the wire-backed ``_materialize_from_db`` path already uses, but
    here the source is an in-memory Python edge list, not a remote quack scan
    (no quack remote-CTAS refusal applies). The temp table keeps the same name
    and schema so every onager/fallback consumer is unchanged.
    """
    if not edges:
        con.execute("CREATE OR REPLACE TEMP TABLE _onager_e(src BIGINT, dst BIGINT, weight DOUBLE)")
        return
    import pyarrow as pa

    stage = "_onager_e_stage"
    tbl = pa.table(
        {
            "src": pa.array([int(e[0]) for e in edges], type=pa.int64()),
            "dst": pa.array([int(e[1]) for e in edges], type=pa.int64()),
            "weight": pa.array([float(e[2]) for e in edges], type=pa.float64()),
        }
    )
    raw = getattr(con, "raw", con)
    # duckdb 2.0 refuses register()/unregister() while a result is pending;
    # drain defensively (same posture as the wire _materialize_from_db path).
    with contextlib.suppress(Exception):
        con.execute("SELECT 1").fetchall()
    raw.register(stage, tbl)
    try:
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE _onager_e AS "  # noqa: S608  # stage is a local constant
            f"SELECT CAST(src AS BIGINT) AS src, CAST(dst AS BIGINT) AS dst, "
            f"CAST(weight AS DOUBLE) AS weight FROM {stage}"
        )
    finally:
        with contextlib.suppress(Exception):
            con.execute("SELECT 1").fetchall()
        with contextlib.suppress(Exception):
            raw.unregister(stage)


# --------------------------------------------------------------------------- #
# Single-invocation batching (graph_db_optimization Phase 3)
# --------------------------------------------------------------------------- #
# Per-thread flag set only while a with_onager_connection() block is active.
# Outside a block every call materialises exactly as before; inside one,
# successive computes that resolve to the SAME projection skip the rebuild.
_BATCH_CTX = threading.local()


def _batch_sig(
    edge_types: list[str] | None,
    edges: list[tuple[int, int, float]] | None,
    as_of: str | None = None,
) -> str | None:
    """Signature of a materialisation, or ``None`` when batching is inactive.

    DB path: graph generation (bumped on rebuild/refresh) + sorted edge
    types, so a generation change inside a long-lived block re-materialises.
    Synthetic path: order-sensitive content hash (louvain is edge-order
    sensitive, so two orderings of the same content must NOT share a skip).
    """
    if not getattr(_BATCH_CTX, "active", False):
        return None
    if edges is not None:
        payload = repr([tuple(e) for e in edges])
        # usedforsecurity=False: content fingerprint for a skip-signature,
        # not security (same idiom as vss_index._decoded_vss_table).
        return "edges:" + hashlib.sha1(payload.encode(), usedforsecurity=False).hexdigest()
    from helpers.graph.query import _current_generation_for_cache

    try:
        gen = _current_generation_for_cache()
    except Exception:  # noqa: S110  # best-effort; absence just widens the key
        gen = None
    payload = repr((str(gen), sorted(edge_types or []), as_of))
    # usedforsecurity=False: cache-key fingerprint, not security.
    return "db:" + hashlib.sha1(payload.encode(), usedforsecurity=False).hexdigest()


def _sig_state(con: duckdb.DuckDBPyConnection, sig: str) -> bool | None:
    """True/False from the connection-local signature table, None if absent."""
    try:
        row = con.execute("SELECT sig, nonempty FROM _onager_sig").fetchone()
    except duckdb.Error:
        return None
    if row is None or row[0] != sig:
        return None
    return bool(row[1])


def _ensure_materialized(
    con: duckdb.DuckDBPyConnection,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    as_of: str | None = None,
) -> bool:
    """Materialise ``_onager_e`` (+ ``_onager_int`` on the DB path), or skip.

    Skips if:
    - _BATCH_CTX.active (block-level) and signature matches, OR
    - module-level cache key (generation + edge_types) already materialized
    """
    # Block-level signature (existing behavior).
    # Temp tables live per-connection, so cross-connection reuse of the
    # module-level `_ONAGER_MAT` set is UNSAFE: connection B never saw
    # connection A's `_onager_e`, and if B just materialised different
    # edge_types, `_onager_e` exists with WRONG data. Same-connection dedup
    # is handled by `_sig_state` via the `_onager_sig` temp table below.
    # `_ONAGER_MAT.add(key)` at the end is a no-op guard retained for
    # provenance; the set is never consulted for skip decisions.
    sig = _batch_sig(edge_types, edges, as_of)
    if sig is not None:
        state = _sig_state(con, sig)
        if state is not None:
            return state

    # Materialize
    if edges is None:
        ok = _materialize_from_db(con, edge_types, as_of)
    else:
        _materialize_edges(con, edges)
        ok = True

    if sig is not None:
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _onager_sig AS "
            f"SELECT '{sig}' AS sig, {int(bool(ok))} AS nonempty"
        )
    _ONAGER_MAT.add(_onager_cache_key(edge_types))
    return ok


@contextlib.contextmanager
def with_onager_connection(con: duckdb.DuckDBPyConnection | None = None):
    """Share one connection and one materialisation across a batch of
    Onager computes (graph_db_optimization Phase 3).

    Use as::

        with with_onager_connection(duck_con):
            a = closeness_centrality(duck_con)
            b = eigenvector_centrality(duck_con)

    Inside the block, successive ``onager_*`` calls whose projection matches
    the already-materialised one skip the ~34 ms rebuild (the signature —
    graph generation + edge types, or synthetic edge content — is kept in
    the connection's TEMP schema). Outside the block nothing changes: every
    call materialises afresh, exactly as before.

    Contract (proposal wording): scoped to a SINGLE CLI/API invocation and
    never spanning the ``query.connect()`` seam — ``con`` is the caller's
    connection (honoured, never cached, never closed here); when ``con`` is
    omitted a fresh in-memory connection is opened for the block and closed
    on exit. No module-level state outlives the block: the flag is
    thread-local and reset, and the signature table is dropped on exit.
    Mutating ``fin.graph_edges`` inside the block without a generation bump
    voids the skip guarantee.
    """
    owns = False
    if con is None:
        con, owns = _prepare(None)
    else:
        _prepare(con)
    prev = getattr(_BATCH_CTX, "active", False)
    _BATCH_CTX.active = True
    try:
        yield con
    finally:
        _BATCH_CTX.active = prev
        try:
            con.execute("DROP TABLE IF EXISTS _onager_sig")
        except duckdb.Error:  # noqa: S110  # best-effort cleanup
            pass
        if owns:
            con.close()


def _onager_named(
    con: duckdb.DuckDBPyConnection,
    fn: str,
    col: str,
    extra: str = "",
    params: list[Any] | None = None,
    weighted: bool = True,
) -> dict[str, float]:
    """Run an Onager table function and map integer node_ids back to names.

    ``extra`` appends named-function parameters (e.g. ``", alpha => $1"``)
    bound from ``params`` — Onager's non-table parameters are named-only.
    ``weighted=False`` passes unit weights regardless of what the
    materialisation carries (S2 unweighted contract).
    """
    wcol = "weight" if weighted else "1.0 AS weight"
    rows = con.execute(
        f"""
        SELECT i.name, out.{col}
        FROM {fn}((SELECT src, dst, {wcol} FROM _onager_e){extra}) out
        JOIN _onager_int i ON i.nid = out.node_id
        """,  # noqa: S608
        params or [],
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def _onager_int(
    con: duckdb.DuckDBPyConnection,
    fn: str,
    col: str,
    extra: str = "",
    params: list[Any] | None = None,
    weighted: bool = True,
) -> dict[int, float]:
    """Run an Onager table function, returning int node_id -> value."""
    wcol = "weight" if weighted else "1.0 AS weight"
    rows = con.execute(
        f"SELECT node_id, {col} FROM {fn}((SELECT src, dst, {wcol} FROM _onager_e){extra})",  # noqa: S608
        params or [],
    ).fetchall()
    return {int(r[0]): r[1] for r in rows}


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def onager_eigenvector(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Eigenvector centrality (unweighted) -> name->score or int->score.

    Onager returns the principal eigenvector on an arbitrary scale; we L2-
    normalise it (matching NetworkX ``eigenvector_centrality``'s unit-norm
    contract) and flip the global sign so the dominant node is positive.
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            # max_iter: the default 100 no longer converges on the live
            # 33,717-node projection (2026-12-05); 300 converges.
            res = _onager_named(
                con, "onager_ctr_eigenvector", "eigenvector", extra=", max_iter => 300"
            )
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(
                con, "onager_ctr_eigenvector", "eigenvector", extra=", max_iter => 300"
            )
    finally:
        if owns:
            con.close()
    norm = (sum(v * v for v in res.values())) ** 0.5
    if norm > 0:
        res = {k: v / norm for k, v in res.items()}
    if res and max(res.values()) < 0:
        res = {k: -v for k, v in res.items()}
    return res


def onager_closeness(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Closeness centrality (unweighted) -> name->score or int->score."""
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            res = _onager_named(con, "onager_ctr_closeness", "closeness")
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_ctr_closeness", "closeness")
    finally:
        if owns:
            con.close()
    return res


def onager_betweenness(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Betweenness centrality (unweighted) -> name->score or int->score."""
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            res = _onager_named(con, "onager_ctr_betweenness", "betweenness")
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_ctr_betweenness", "betweenness")
    finally:
        if owns:
            con.close()
    return res


def onager_degree(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Degree centrality -> name->score or int->score.

    Onager exposes ``onager_ctr_degree`` as ``in_degree`` / ``out_degree``
    columns that are *already undirected* — it treats the edge table as an
    undirected multigraph and deduplicates reverse edges, so ``in_degree ==
    out_degree ==`` undirected degree. We therefore use ``in_degree`` (not the
    sum) and divide by ``(n - 1)`` to match NetworkX ``degree_centrality``
    semantics.
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            res = _onager_named(con, "onager_ctr_degree", "in_degree")
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_ctr_degree", "in_degree")
    finally:
        if owns:
            con.close()
    nodes = set(res.keys())
    n = len(nodes)
    if n > 1:
        res = {k: v / (n - 1) for k, v in res.items()}
    return res


def onager_pagerank(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    weighted: bool = True,
    as_of: str | None = None,
    weight_transform: str = "identity",
) -> dict[Any, float]:
    """PageRank -> name->score or int->score.

    Replaces the duckpgq-native ``pagerank(fin_graph, ...)`` wrapper. The
    score scale differs slightly from duckpgq's (different normalisation);
    the node ranking is preserved (verified on the live graph, 2026-08-14).

    ``weighted=False`` passes unit weights regardless of what the
    materialisation carries — the pagerank_graph_enhancements S2
    contract: the plain ``pagerank`` metric ignores weights,
    ``pagerank_weighted`` consumes them. Verified 2026-09-22: onager's
    pagerank IS weight-sensitive (9:1 weighted star -> 0.371 vs 0.075
    leaf scores), contrary to the pre-S2 census note.

    ``weight_transform`` (identity/log1p/minmax/rank) reshapes carried
    weights before ranking. The extension path cannot apply it inside
    the CTR, so a non-identity transform routes through the igraph
    fallback twin (same projection, same contract).
    """
    if weight_transform != "identity":
        from helpers.graph import graph_fallbacks as _fb

        return _fb.onager_pagerank(
            con,
            edge_types=edge_types,
            edges=edges,
            weighted=weighted,
            as_of=as_of,
            weight_transform=weight_transform,
        )
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types, as_of=as_of):
                return {}
            res = _onager_named(con, "onager_ctr_pagerank", "rank", weighted=weighted)
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_ctr_pagerank", "rank", weighted=weighted)
    finally:
        if owns:
            con.close()
    return {k: float(v) for k, v in res.items()}


def onager_components(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, int]:
    """Weakly-connected components -> name->component id or int->component id.

    Replaces the duckpgq-native ``weakly_connected_component(fin_graph, ...)``
    wrapper. Component ids are arbitrary labels (as with duckpgq) — only the
    *partition* is meaningful. Verified exact partition parity on the live
    graph (42 = 42 components over the BelongsTo subgraph, 2026-08-14).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            res = _onager_named(con, "onager_par_components", "component")
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_par_components", "component")
    finally:
        if owns:
            con.close()
    return {k: int(v) for k, v in res.items()}


def onager_clustering(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Local clustering coefficient -> name->coefficient or int->coefficient.

    Replaces the duckpgq-native ``local_clustering_coefficient(fin_graph,
    ...)`` wrapper. Verified exact value parity on the live graph (max abs
    diff 0.0 across all nodes, 2026-08-14).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            res = _onager_named(con, "onager_par_clustering", "coefficient")
        else:
            _ensure_materialized(con, edges=edges)
            res = _onager_int(con, "onager_par_clustering", "coefficient")
    finally:
        if owns:
            con.close()
    return {k: float(v) for k, v in res.items()}


def _canonical_relabel(labels: dict[Any, int]) -> dict[Any, int]:
    """Renumber communities canonically: descending member count, ties
    broken by the smallest member. Onager's raw community ids follow node
    iteration order, so a rebuild of the same graph permutes them — the
    maint_full_zero_churn F3 audit saw all 1,293 labels change under a
    bit-identical modularity. Canonical numbering makes the labels a pure
    function of the partition (members may be names or int node ids; a
    graph never mixes them)."""
    groups: dict[int, list[Any]] = {}
    for member, cid in labels.items():
        groups.setdefault(cid, []).append(member)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), min(kv[1])))
    remap = {old: new for new, (old, _) in enumerate(ordered)}
    return {member: remap[cid] for member, cid in labels.items()}


def onager_louvain(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> tuple[dict[Any, int], float]:
    """Louvain community detection -> (labels, modularity).

    ``labels`` is name->community (or int->community when ``edges`` is
    given), canonically renumbered (see ``_canonical_relabel``) so the
    same partition always yields the same labels regardless of node
    iteration order. The detection itself is seeded (``seed => 42``) —
    without a seed onager's louvain is non-deterministic run-to-run
    (observed modularity 0.3286–0.3322 and community counts 21–24 on the
    same graph), which churned all louvain_community rows on every
    recompute. Modularity is computed in Python from the edge set
    (Onager does not return a modularity scalar from
    ``onager_cmm_louvain``).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}, 0.0
            rows = con.execute(
                """
                SELECT out.node_id, i.name, out.community
                FROM onager_cmm_louvain(
                    (SELECT src, dst, weight FROM _onager_e), seed => 42) out
                JOIN _onager_int i ON i.nid = out.node_id
                """
            ).fetchall()
            labels_name = {r[1]: int(r[2]) for r in rows}
            labels_int = {int(r[0]): int(r[2]) for r in rows}
            edges_int = [
                (int(r[0]), int(r[1]), float(r[2]))
                for r in con.execute("SELECT src, dst, weight FROM _onager_e").fetchall()
            ]
        else:
            _ensure_materialized(con, edges=edges)
            rows = con.execute(
                "SELECT node_id, community FROM onager_cmm_louvain("
                "(SELECT src, dst, weight FROM _onager_e), seed => 42)"
            ).fetchall()
            labels_name = {int(r[0]): int(r[1]) for r in rows}
            labels_int = labels_name
            edges_int = edges
    finally:
        if owns:
            con.close()
    return _canonical_relabel(labels_name), _modularity(edges_int, labels_int, None)


# --------------------------------------------------------------------------- #
# Link prediction (Phase 1, doc/improvements/archive/graph/graph_algos.txt)
# --------------------------------------------------------------------------- #
# Onager's link-prediction table functions share the same (src, dst, weight)
# edge contract and return (node1, node2, score) — one row per unordered
# node pair, canonical node1 < node2 (verified live 2026-08-14). All five
# reward shared neighbourhood structure; only preferential-attachment is
# degree-only (deg(u) * deg(v)).
_LINK_METHODS: dict[str, tuple[str, str]] = {
    "jaccard": ("onager_lnk_jaccard", "coefficient"),
    "adamic-adar": ("onager_lnk_adamic_adar", "score"),
    "common-neighbors": ("onager_lnk_common_neighbors", "count"),
    "pref-attach": ("onager_lnk_pref_attach", "score"),
    "resource-alloc": ("onager_lnk_resource_alloc", "score"),
}

# Default projection for candidate-edge prediction: the NON-membership edge
# types (proposal risk #1 — predicting over membership/hierarchy edges is
# trivially sector co-occurrence). Callers override with edge_types=[...].
#: Hub-side degree cap for the SQL 2-hop candidate join (graph_perf_l1 S3).
#: Shared-neighbour rows whose shared node has degree > cap are skipped: a
#: high-degree shared neighbour carries almost no discriminative signal
#: (every candidate pair shares the hub) while its star join is the
#: quadratic term. The four shared-neighbour methods remain EXACT in their
#: candidate set at any cap for scores that matter (score > 0 requires at
#: least one UNCAPPED shared neighbour); only hub-only-signal pairs drop.
LP_HUB_DEGREE_CAP = 512

#: pref-attach compute floor: the exact top-K heap serves K = top, or this
#: floor when the caller leaves top unbounded (persistence fans out
#: per-node top-100, which needs global headroom; display caps
#: separately). The unbounded all-pairs output (~243M pairs at VIGIL
#: scale) stays infeasible by nature — no engine fixes output size.
PREF_ATTACH_COMPUTE_FLOOR = 5000

#: pref-attach persistence: per-node candidate cap (the API serves
#: top<=100; the old "persist every positive pair" is ~243M rows for
#: pref-attach — infeasible by nature, not by engine). Pairs arrive
#: globally score-ordered, so per-node lists are pre-sorted before trim.
PREF_ATTACH_STORE_CAP = 100


def _sym_degrees(
    con: duckdb.DuckDBPyConnection,
) -> tuple[dict[Any, int], set[tuple[Any, Any]]]:
    """Symmetrised deduped degrees + unordered existing-edge set over
    ``_onager_e`` (the same degree definition the 2-hop SQL uses)."""
    deg = {
        r[0]: r[1]
        for r in con.execute(
            "SELECT a, COUNT(*) FROM ("
            "SELECT DISTINCT src AS a, dst AS b FROM _onager_e "
            "UNION "
            "SELECT DISTINCT dst AS a, src AS b FROM _onager_e"
            ") GROUP BY a"
        ).fetchall()
    }
    edge_set = set()
    for a, b in con.execute("SELECT DISTINCT src, dst FROM _onager_e").fetchall():
        if a != b:
            edge_set.add((a, b) if a < b else (b, a))
    return deg, edge_set


def _pref_attach_topk(con: duckdb.DuckDBPyConnection, top: int) -> list[tuple[Any, Any, float]]:
    """Exact top-K preferential-attachment pairs (degree-product scores).

    score(a,b) = deg(a)*deg(b) factors, so the top-K never needs the full
    pair space: nodes in degree-desc order, nested loop over a running
    min-heap keyed (score, -lo, -hi) — inner breaks when d[i]*d[j] drops
    strictly below the heap minimum (later j only score lower, and the
    minimum only rises), outer breaks on d[i]*d[i+1] likewise. Ties
    expand (only strictly-smaller prunes), then trim by (score DESC, lo,
    hi) — identical to the extension's ORDER BY. Degrees come from the
    symmetrised deduped projection (the same definition the 2-hop SQL
    uses); existing edges and non-positive scores excluded. Complexity
    follows the pruned prefix, not the pair space (ms-scale at VIGIL
    scale for bounded K; the raw extension it replaces measured 10+ min
    / 8GB+ on 2026-09-23).
    """
    deg, edge_set = _sym_degrees(con)
    names = {r[0]: r[1] for r in con.execute("SELECT nid, name FROM _onager_int").fetchall()}
    order = sorted(deg, key=lambda v: (-deg[v], v))
    dd = [deg[v] for v in order]
    m = len(order)
    heap: list[tuple[int, int, int, int, int]] = []
    for i in range(m):
        if len(heap) >= top and i + 1 < m and dd[i] * dd[i + 1] < heap[0][0]:
            break
        for j in range(i + 1, m):
            s = dd[i] * dd[j]
            if len(heap) >= top and s < heap[0][0]:
                break
            if s <= 0:
                continue
            a, b = order[i], order[j]
            lo, hi = (a, b) if a < b else (b, a)
            if (lo, hi) in edge_set:
                continue
            key = (s, -lo, -hi)
            if len(heap) >= top and key <= heap[0][:3]:
                continue
            heapq.heappush(heap, (s, -lo, -hi, lo, hi))
            if len(heap) > top:
                heapq.heappop(heap)
    kept = sorted(heap, key=lambda e: (-e[0], e[3], e[4]))[:top]
    return [(names[lo], names[hi], float(s)) for s, _nl, _nh, lo, hi in kept]


DEFAULT_PREDICTION_EDGE_TYPES = [
    "co_mentioned_in",
    "jv_with",
    "competes_with",
    "same_group",
]

# pagerank_graph_enhancements S1: the ECONOMIC projection — every
# non-membership edge type, i.e. competition, news/research co-occurrence,
# and the ownership/supply/ratings mass the data lanes landed (2026-09-22:
# subsidiary_of 11.3k, same_group 9.8k, supplier_to 15.5k, invested_in 755,
# rated_by 216). Membership stars (listed_on_index, home_country, part_of,
# has_company, belongs_to) are excluded by design: PageRank over them
# measures index membership, not economic centrality.
ECONOMIC_EDGE_TYPES = [
    "competes_with",
    "cited_in",
    "co_mentioned_in",
    "invested_in",
    "subsidiary_of",
    "same_group",
    "jv_with",
    "supplier_to",
    "customer_of",
    "acquired",
    "semantic_peer",
    "rated_by",
    "regulated_by",
    "approved_by",
]


def onager_link_prediction(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    method: str = "jaccard",
    top: int | None = None,
    hub_degree_cap: int | None = LP_HUB_DEGREE_CAP,
    allow_all_pairs: bool = False,
) -> list[tuple[Any, Any, float]]:
    """Rank candidate (missing) edges by neighbourhood similarity.

    Returns ``[(name1, name2, score), ...]`` (int-keyed when ``edges`` is
    given) sorted by score descending, ties broken by ascending node order
    for determinism. This is a *missing-edge* hypothesis list, not a
    similarity ranking of existing links: pairs that already have an edge in
    the projected subgraph are excluded (both directions checked), and
    zero-score pairs are dropped (no shared-neighbour signal).

    ``edge_types=None`` (DB path) projects ``DEFAULT_PREDICTION_EDGE_TYPES``
    — the non-membership types — so scores are not dominated by trivial
    sector co-occurrence. ``method`` is one of the ``_LINK_METHODS`` keys;
    ``top`` caps the returned list. ``allow_all_pairs`` gates the
    ``pref-attach`` DB path (the all-pairs extension: ~485M pair scans,
    ~60 s at VIGIL scale — refused without it); synthetic ``edges=``
    calls are the caller's explicit graph and are never gated.

    This function is pure/read-only: persistence lives one layer up
    (``algorithms._persist_link_prediction``, opt-in ``--apply`` in the
    CLI — D13, reversing the 2026-08-14 default-apply answer).
    """
    if method not in _LINK_METHODS:
        raise ValueError(
            f"unknown link-prediction method: {method!r} (choose from {sorted(_LINK_METHODS)})"
        )
    if method == "pref-attach" and edges is None and not allow_all_pairs:
        raise RuntimeError(
            "pref-attach enumerates the all-pairs space (~243M pairs at "
            "VIGIL scale) — refused without explicit consent. Pass "
            "allow_all_pairs=True (CLI: --allow-all-pairs) for the exact "
            "top-K heap (pruned degree-ordered scan, ms-scale for bounded "
            "top; unbounded output stays infeasible by nature)."
        )
    con, owns = _prepare(con)
    try:
        if edges is None:
            types = DEFAULT_PREDICTION_EDGE_TYPES if edge_types is None else edge_types
            if not _ensure_materialized(con, types):
                return []
            endpoints = "i1.name, i2.name"
            name_joins = "JOIN _onager_int i1 ON i1.nid = s.lo JOIN _onager_int i2 ON i2.nid = s.hi"
            # pref-attach branch aliases its pair subquery `p`, not `s`
            # (the 2-hop branch below uses `s`) — same joins, own alias.
            pairs_joins = (
                "JOIN _onager_int i1 ON i1.nid = p.lo JOIN _onager_int i2 ON i2.nid = p.hi"
            )
        else:
            _ensure_materialized(con, edges=edges)
            endpoints = "s.lo, s.hi"
            name_joins = ""
            pairs_joins = ""
        legacy_endpoints = endpoints.replace("s.", "p.")
        # int(top) validated before interpolation; LIMIT cannot bind a ?.
        limit = f" LIMIT {int(top)}" if top is not None else ""
        if method == "pref-attach":
            # No shared-neighbour requirement -> a 2-hop candidate join
            # would CHANGE semantics (score = deg product is nonzero for any
            # co-degree pair). Consented calls take the exact top-K heap
            # (degree-ordered pruning — same pairs and order as the raw
            # extension, which measured 10+ min / 8GB+ on 2026-09-23 and
            # now serves synthetic-only paths); unbounded output stays
            # infeasible by nature, so top resolves to
            # PREF_ATTACH_COMPUTE_FLOOR when the caller leaves it open.
            if edges is None:
                return _pref_attach_topk(con, top if top is not None else PREF_ATTACH_COMPUTE_FLOOR)
            fn, col = _LINK_METHODS[method]
            fn, col = _LINK_METHODS[method]
            rows = con.execute(
                f"""
                WITH pairs AS (
                    SELECT DISTINCT LEAST(node1, node2) AS lo, GREATEST(node1, node2) AS hi,
                           {col} AS score
                    FROM {fn}((SELECT src, dst, weight FROM _onager_e))
                )
                SELECT {legacy_endpoints}, p.score
                FROM pairs p
                {pairs_joins}
                WHERE p.score > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM _onager_e ee
                      WHERE (ee.src = p.lo AND ee.dst = p.hi)
                         OR (ee.src = p.hi AND ee.dst = p.lo))
                ORDER BY p.score DESC, p.lo, p.hi
                {limit}
                """  # noqa: S608  # parameterized; interpolated parts are schema-constant identifiers / validated int
            ).fetchall()
        else:
            # S3 (graph_perf_l1): SQL-side 2-hop candidate join over the
            # materialised projection — jaccard / adamic-adar /
            # common-neighbors / resource-alloc are all zero iff the pair
            # shares a neighbour, so the 2-hop candidate set is EXACT (the
            # all-pairs extension scanned ~485M pairs for 633k real
            # candidates; 61 s -> sub-second, measured 2026-09-23).
            # DISTINCT sym: the arcs may arrive bidirectional (tests feed
            # both directions); degrees must count each neighbour once.
            wexpr, sexpr = {
                "jaccard": ("1.0", "a.cn::DOUBLE / (da.d + dh2.d - a.cn)"),
                "adamic-adar": ("(1.0 / ln(ds.d))", "a.wsum"),
                "common-neighbors": ("1.0", "a.cn::DOUBLE"),
                "resource-alloc": ("(1.0::DOUBLE / ds.d)", "a.wsum"),
            }[method]
            cap = LP_HUB_DEGREE_CAP if hub_degree_cap is None else int(hub_degree_cap)
            # per-lo retention: top-K output can hold at most K pairs of any
            # one lo; unlimited ranking (top=None) keeps everything.
            topk_filter = f"rn <= {int(top)}" if top is not None else "TRUE"
            rows = con.execute(
                f"""
                WITH sym AS (
                    SELECT DISTINCT src AS a, dst AS b FROM _onager_e
                    UNION
                    SELECT DISTINCT dst AS a, src AS b FROM _onager_e
                ),
                deg AS (SELECT a, count(*) AS d FROM sym GROUP BY a),
                cand AS (
                    SELECT s1.a AS lo, s2.a AS hi, s1.b AS shared
                    FROM sym s1
                    JOIN sym s2 ON s2.b = s1.b AND s1.a < s2.a
                    JOIN deg dh ON dh.a = s1.b
                    WHERE dh.d <= {cap}
                ),
                agg AS (
                    SELECT c.lo, c.hi,
                           count(c.shared) AS cn,
                           sum({wexpr}) AS wsum
                    FROM cand c
                    JOIN deg ds ON ds.a = c.shared
                    GROUP BY c.lo, c.hi
                ),
                scored AS (
                    SELECT a.lo AS lo, a.hi AS hi,
                           {sexpr} AS score
                    FROM agg a
                    JOIN deg da ON da.a = a.lo
                    JOIN deg dh2 ON dh2.a = a.hi
                ),
                -- canonical existing-edge set: the correlated NOT-EXISTS
                -- with an OR defeats DuckDB's decorrelation and turns the
                -- filter into a nested loop (4.9 s of the old 5.0 s run).
                ex AS (
                    SELECT DISTINCT LEAST(src, dst) AS lo, GREATEST(src, dst) AS hi
                    FROM _onager_e
                ),
                clean AS (
                    SELECT sc.lo, sc.hi, sc.score
                    FROM scored sc
                    WHERE sc.score > 0
                      AND NOT EXISTS (
                          SELECT 1 FROM ex WHERE ex.lo = sc.lo AND ex.hi = sc.hi)
                )
                -- top-K early exit (S3): any global top-K pair is within its
                -- lo's top-K under the SAME ordering key, so pruning here is
                -- exact for the final LIMIT and keeps one hub-lo tie cluster
                -- from fanning the anti-join/name steps out to ~500k rows.
                , ranked AS (
                    SELECT lo, hi, score,
                           row_number() OVER (
                               PARTITION BY lo
                               ORDER BY score DESC, hi
                           ) AS rn
                    FROM clean
                ),
                kept AS (
                    SELECT lo, hi, score FROM ranked
                    WHERE {topk_filter}
                )
                SELECT {endpoints}, s.score
                FROM kept s
                {name_joins}
                ORDER BY s.score DESC, s.lo, s.hi
                {limit}
                """  # noqa: S608  # parameterized; interpolated parts are constants / validated int
            ).fetchall()
    finally:
        if owns:
            con.close()
    return [(r[0], r[1], float(r[2])) for r in rows]


# --------------------------------------------------------------------------- #
# Whole-graph structural metrics (Phase 2, doc/improvements/archive/graph/graph_algos.txt)
# --------------------------------------------------------------------------- #
# Cheap structural metrics (sub-second combined): density, transitivity,
# avg_clustering, assortativity, triangles. Always computed.
# MEASURED 2026-12-12 on the live projection (sql_rust_duckdb_items I4):
# NOT sub-second combined -- avg_clustering alone is ~5.6 s, triangles
# ~1.0 s, assortativity ~0.9 s, transitivity ~0.04 s, density ~0.02 s
# (~7.6 s total; the 5.4 s graph_metrics wall after warm materialisation).
# The scipy kernel below replaces this statement; the SQL stays as the
# extension lane and the parity oracle.
_GRAPH_METRIC_LOCAL_SQL = """
    WITH ee AS (SELECT src, dst, weight FROM _onager_e)
    SELECT
      (SELECT density           FROM onager_mtr_density((SELECT * FROM ee))),
      (SELECT transitivity      FROM onager_mtr_transitivity((SELECT * FROM ee))),
      (SELECT avg_clustering    FROM onager_mtr_avg_clustering((SELECT * FROM ee))),
      (SELECT assortativity     FROM onager_mtr_assortativity((SELECT * FROM ee))),
      (SELECT coalesce(sum(triangles), 0)
                             FROM onager_mtr_triangles((SELECT * FROM ee)))
"""

# All-pairs hop metrics: each is an internal all-pairs BFS, ~1 s apiece on
# the production graph (~95% of the whole metrics cost). Only run when the
# projection is CONNECTED — on a disconnected graph the extension returns
# NULL for all three, so a ~10 ms component check skips ~3 s of work.
# (Approach-A consolidation is NOT available upstream: no multi-metric
# extension function exists, floyd_warshall is O(n^3) — 24 s measured on
# 1.6k nodes — and multi-source par_bfs aborts. Recorded in the
# graph_db_optimization proposal, Issue 5.)
_GRAPH_METRIC_PATH_SQL = """
    WITH ee AS (SELECT src, dst, weight FROM _onager_e)
    SELECT
      (SELECT diameter          FROM onager_mtr_diameter((SELECT * FROM ee))),
      (SELECT radius            FROM onager_mtr_radius((SELECT * FROM ee))),
      (SELECT avg_path_length   FROM onager_mtr_avg_path_length((SELECT * FROM ee)))
"""

# Undirected component count over the same projection: 1 == connected.
_GRAPH_CONNECTED_SQL = """
    SELECT count(DISTINCT component) FROM onager_cmm_components(
        (SELECT src, dst, weight FROM _onager_e))
"""


def _scipy_structural_metrics(
    con: duckdb.DuckDBPyConnection,
) -> tuple[float, float, float, float, int] | None:
    """Edge-centric kernel for the five local metrics (I4): density,
    transitivity, avg_clustering, assortativity, triangles.

    Same definitions as ``_GRAPH_METRIC_LOCAL_SQL``, pinned by parity tests
    against the extension lane AND the live census (2026-12-11):

    * the graph is the deduplicated UNDIRECTED simple graph over
      ``_onager_e``'s endpoints (``n`` counts edge-bearing nodes only);
    * ``triangles`` is the UNIQUE count -- a triangle appears once in the
      edge list but six times as closed walks, hence ``/ 6``;
    * ``transitivity`` = 3T / triples with ``triples = sum d(d-1)/2``;
    * ``avg_clustering`` is the mean over ALL nodes, degree<=1 counting 0;
    * ``assortativity`` is Pearson over BOTH directions of each simple edge,
      in CSR (row-major) order;
    * ``density`` = 2m / (n(n-1)).

    Returns None (caller keeps the SQL lane) when numpy/scipy is missing.
    """
    try:
        import numpy as np
        from scipy.sparse import csr_matrix
    except ImportError:
        return None
    rows = con.execute("SELECT src, dst FROM _onager_e").fetchall()
    if not rows:
        return None
    adj: dict[int, set[int]] = {}
    for s, t in rows:
        if s == t:
            continue
        adj.setdefault(s, set()).add(t)
        adj.setdefault(t, set()).add(s)
    nodes = list(adj)
    n = len(nodes)
    if n == 0:
        return 0.0, 0.0, 0.0, 0.0, 0
    idx = {name: i for i, name in enumerate(nodes)}
    r: list[int] = []
    c: list[int] = []
    for u, nbrs in adj.items():
        iu = idx[u]
        for v in nbrs:
            r.append(iu)
            c.append(idx[v])
    m = len(r) // 2
    A = csr_matrix((np.ones(len(r), dtype=np.int32), (r, c)), shape=(n, n))
    A.data[:] = 1
    deg = np.asarray(A.sum(axis=1)).ravel().astype(np.int64)
    A2 = (A @ A).tocsr()
    # (A@A)[i, j] = shared neighbours; keeping only adjacent pairs and
    # summing a row counts each incident triangle twice.
    twice = np.asarray(A2.multiply(A).sum(axis=1)).ravel().astype(np.int64)
    triangles = int(twice.sum()) // 6
    triples = float((deg * (deg - 1) // 2).sum())
    transitivity = 3.0 * triangles / triples if triples else 0.0
    denom = deg * (deg - 1)
    local = np.where(deg > 1, twice / np.maximum(denom, 1), 0.0)
    avg_clustering = float(local.mean()) if n else 0.0
    rows_nz, cols_nz = A.nonzero()
    x = deg[rows_nz].astype(np.float64)
    y = deg[cols_nz].astype(np.float64)
    mx, my = x.mean(), y.mean()
    num = float(((x - mx) * (y - my)).mean())
    sxx, syy = float(x.std()), float(y.std())
    assortativity = num / (sxx * syy) if sxx and syy else 0.0
    density = 2.0 * m / (n * (n - 1)) if n > 1 else 0.0
    return density, transitivity, avg_clustering, assortativity, triangles


def onager_graph_metrics(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[str, float | int | None]:
    """Whole-graph structural metrics in one round-trip.

    Returns a dict with (all UNWEIGHTED — the documented Onager caveat;
    weights are ignored, verified live 2026-08-14):

    * ``density`` — 2m / (n(n-1)) over the deduplicated undirected simple
      graph; n counts edge *endpoints* only (isolated entities have no
      edges and therefore never appear).
    * ``diameter`` / ``radius`` / ``avg_path_length`` — hop distances.
      ``None`` when the projected graph is DISCONNECTED (Onager returns
      NULL rather than component-wise or infinite values) or empty.
    * ``transitivity`` — 3 x triangles / connected triples.
    * ``triangles`` — UNIQUE triangle count (the per-node sum counts each
      triangle three times; we divide).
    * ``avg_clustering`` — mean local clustering (degree<=1 nodes count
      as 0, not excluded).
    * ``assortativity`` — Pearson degree correlation across edges; 0.0 on
      regular graphs (undefined 0/0 collapsed to 0).

    Returns ``{}`` when the projected edge set is empty.
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
        else:
            if not edges:
                return {}
            _ensure_materialized(con, edges=edges)
        fast = _scipy_structural_metrics(con)
        if fast is not None:
            density, transitivity, aclustering, assort, tri_unique = fast
        else:
            row = con.execute(_GRAPH_METRIC_LOCAL_SQL).fetchone()
            if row is None:
                return {}
            density, transitivity, aclustering, assort, tri_sum = row
            tri_unique = int(tri_sum) // 3
        conn_row = con.execute(_GRAPH_CONNECTED_SQL).fetchone()
        connected = conn_row is not None and conn_row[0] == 1
        if connected:
            # Single statement, three packed scalar subqueries: DuckDB
            # executes independent subqueries concurrently (threads=4
            # here), so the trio costs ~max(one metric), not the sum.
            # A thread-pool alternative measured SLOWER (1.51 s vs 0.95 s
            # — per-connection setup dominates); see the proposal.
            path_row = con.execute(_GRAPH_METRIC_PATH_SQL).fetchone()
            diameter, radius, apl = path_row if path_row is not None else (None, None, None)
        else:
            # Disconnected projection: the extension returns NULL for all
            # three anyway — skip the ~3 s of all-pairs BFS (metrics gate
            # contract: None on disconnected, values on connected).
            diameter = radius = apl = None
    finally:
        if owns:
            con.close()
    return {
        "density": float(density) if density is not None else None,
        "diameter": int(diameter) if diameter is not None else None,
        "radius": int(radius) if radius is not None else None,
        "avg_path_length": float(apl) if apl is not None else None,
        "transitivity": float(transitivity) if transitivity is not None else None,
        "triangles": tri_unique,
        "avg_clustering": float(aclustering) if aclustering is not None else None,
        "assortativity": float(assort) if assort is not None else None,
    }


def _modularity(
    edges: list[tuple[int, int, float]],
    labels: dict[Any, int],
    id_to_name: dict[int, str] | None,
) -> float:
    """Standard modularity Q for an undirected weighted graph.

    ``labels`` must be keyed by the *integer node id* of each edge endpoint.
    For the DB-backed path ``labels_int`` is int-keyed; for the synthetic path
    the labels are already int-keyed and ``id_to_name`` is ``None``.
    """
    if not edges:
        return 0.0
    total = sum(w for _, _, w in edges)
    if total == 0.0:
        return 0.0
    two_m = 2.0 * total
    deg: dict[int, float] = {}
    for s, t, w in edges:
        deg[s] = deg.get(s, 0.0) + w
        deg[t] = deg.get(t, 0.0) + w

    q = 0.0
    for s, t, w in edges:
        if labels[s] == labels[t]:
            q += w - (deg[s] * deg[t]) / two_m
    return q / two_m


# --------------------------------------------------------------------------- #
# Extra centralities (Phase 3, doc/improvements/archive/graph/graph_algos.txt)
#
# NOTE: onager_ctr_personalized_pagerank from the same family is
# deliberately NOT wrapped: its 4-column edge projection's personalization
# column is ignored entirely (any positive values give byte-identical
# output), the restart node is hardcoded to node_id 1, and it raises
# "Personalization node 1 not found in graph" on any projection without a
# node id 1. Verified 2026-08-14 on synthetic graphs; re-verified
# 2026-10-13 on the rebuilt extension (build ab472a7, 2026-10-05) — all
# three behaviours unchanged. Revisit if a later onager build wires the
# personalization column through.
# --------------------------------------------------------------------------- #
def onager_harmonic(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Harmonic centrality (unweighted) -> name->score or int->score.

    score(v) = sum over reachable u != v of 1/d(v,u); unreachable nodes
    contribute 0, so harmonic (unlike closeness) stays well-defined on
    disconnected graphs. Hand-verified on a 5-node star (center 4.0,
    leaves 2.5) and P5 ([25/12, 17/6, 3.5, 17/6, 25/12]).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            return _onager_named(con, "onager_ctr_harmonic", "harmonic")
        _ensure_materialized(con, edges=edges)
        return _onager_int(con, "onager_ctr_harmonic", "harmonic")
    finally:
        if owns:
            con.close()


def onager_katz(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    alpha: float = 0.0001,
    beta: float = 1.0,
) -> dict[Any, float]:
    """Katz centrality -> name->score or int->score.

    ``alpha`` is PINNED to 1e-4 (``beta`` 1.0) for a reason: Katz
    converges iff alpha < 1/lambda_max(A), and Onager's default
    alpha=0.1 DIVERGES on the live graph ("Convergence failed after 100
    iterations", 2026-08-14 — max degree 89 pushes lambda_max past 10).
    1e-4 keeps a ~100x margin below 1/d_max; the node ranking is stable
    across alpha in [1e-4, 1e-2]. Hand-verified on a 5-node star with
    alpha=0.1 (center 1.4583 = 1 + 4a/(1-4a^2)... exact star solution).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            return _onager_named(
                con,
                "onager_ctr_katz",
                "katz",
                extra=", alpha => $1, beta => $2",
                params=[alpha, beta],
            )
        _ensure_materialized(con, edges=edges)
        return _onager_int(
            con,
            "onager_ctr_katz",
            "katz",
            extra=", alpha => $1, beta => $2",
            params=[alpha, beta],
        )
    finally:
        if owns:
            con.close()


def onager_laplacian(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Laplacian centrality (Qi et al. 2012, unweighted) -> name->score or
    int->score: X(v) = d(v)^2 + d(v) + 2*sum_{u in N(v)} d(u) — the drop in
    Laplacian graph energy when v is removed. Hand-verified on a 5-node
    star (center 28, leaves 10) and P5 ([6, 12, 14, 12, 6]).
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            return _onager_named(con, "onager_ctr_laplacian", "centrality")
        _ensure_materialized(con, edges=edges)
        return _onager_int(con, "onager_ctr_laplacian", "centrality")
    finally:
        if owns:
            con.close()


def onager_local_reaching(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
) -> dict[Any, float]:
    """Local reaching centrality -> name->score or int->score.

    Empirically (2026-08-14, verified on star/P5/C6): the size of the
    2-hop neighbourhood including the node itself — NOT networkx's
    average-reachable-fraction definition. P5 -> [3, 4, 5, 4, 3]; C6 ->
    all 5.0; 5-node star -> all 5.0.
    """
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return {}
            return _onager_named(con, "onager_ctr_local_reaching", "centrality")
        _ensure_materialized(con, edges=edges)
        return _onager_int(con, "onager_ctr_local_reaching", "centrality")
    finally:
        if owns:
            con.close()


def onager_voterank(
    con: duckdb.DuckDBPyConnection | None = None,
    edge_types: list[str] | None = None,
    edges: list[tuple[int, int, float]] | None = None,
    num_seeds: int | None = None,
) -> list[Any]:
    """VoteRank seed set -> ordered list of names (DB path) or node ids
    (edges path). VoteRank's output IS the ranking: one column (node_id),
    rows in seed order — do NOT re-sort. The list stops when no remaining
    node has a positive vote score (star -> only the center; P5 ->
    [1, 3]). ``num_seeds`` optionally caps it (Onager named param).
    """
    extra = ", num_seeds => $1" if num_seeds is not None else ""
    params: list[Any] = [num_seeds] if num_seeds is not None else []
    con, owns = _prepare(con)
    try:
        if edges is None:
            if not _ensure_materialized(con, edge_types):
                return []
            rows = con.execute(
                f"""
                SELECT i.name
                FROM onager_ctr_voterank(
                    (SELECT src, dst, weight FROM _onager_e){extra}) v
                JOIN _onager_int i ON i.nid = v.node_id
                """,  # noqa: S608
                params,
            ).fetchall()
            return [r[0] for r in rows]
        _ensure_materialized(con, edges=edges)
        rows = con.execute(
            f"SELECT node_id FROM onager_ctr_voterank((SELECT src, dst, weight FROM _onager_e){extra})",  # noqa: S608
            params,
        ).fetchall()
        return [int(r[0]) for r in rows]
    finally:
        if owns:
            con.close()
