#!/usr/bin/env python3
"""DuckDB query layer over the FinData knowledge graph.

Architecture (see doc/design/graph_design.md §3, §5, §8):
  - SQLite (memory/research.db) is the sole writer / source of truth.
  - DuckDB attaches it read-only via the sqlite extension.
  - Graph data is materialised as plain DuckDB tables (``v_node`` vertex
    table + ``e_*`` edge tables per EDGE_REGISTRY entry); every query in
    this module is plain SQL (JOINs / recursive CTEs) over those tables.
  - Graph *algorithms* (pagerank, WCC, clustering, betweenness, ...) run on
    the Onager community extension via helpers/graph/onager.py.
  - duckpgq (SQL/PGQ: CREATE PROPERTY GRAPH / MATCH / GRAPH_TABLE) was
    RETIRED 2026-08-14 — Phases A-E of
    doc/improvements/archive/graph/duckpgq_retirement.txt — which unpinned
    DuckDB (duckpgq had no build for 1.5.5+).
  - Disk-based: DuckDB persists to ``memory/graph.duckdb`` so warm
    connects skip the ~150ms materialisation step. SQLite is re-ATTACHed
    every connect (ATTACH is session-scoped, not persisted in the catalog
    — see §17.10). Materialisation runs only when the file is cold, or
    when ``rebuild=True`` / ``fresh=True`` is passed.

Staleness contract: the ``.duckdb`` file is a read-derived cache of
SQLite. After any SQLite writer (``parse_newsletter --apply``,
``derive-relations``, etc.) the cache goes stale and must be refreshed
explicitly via ``make graph-rebuild`` or POST ``/api/graph/refresh``.
There is no auto-detection; see §18 for rationale.

Usage (library):

    from helpers.graph.query import connect, sector_of, sector_members
    con = connect()
    print(sector_of(con, "CEAT"))                 # 'Automotive'
    print(sector_members(con, "Automotive")[:3])  # ['Amara Raja ...', ...]

Usage (CLI):

    python3 helpers/graph/query.py sector-of CEAT
    python3 helpers/graph/query.py sector-members Automotive --limit 5
    python3 helpers/graph/query.py neighbors "Polycab India"
    python3 helpers/graph/query.py rebuild           # refresh stale cache
    python3 helpers/graph/query.py sql "SELECT * FROM e_belongs LIMIT 5"
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import functools
import re
import sys
import threading
import time
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any
from collections.abc import Callable

import duckdb

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
# _extension_first, onager_pagerank, onager_components, onager_clustering moved
# to helpers/graph/algorithm_wrappers.py with the algorithm wrappers
# (2026-11-08, hotspot-module split item #8). graph_fallbacks is otherwise
# still in use elsewhere in this module.
from helpers.misc.duckdb_lock import connect_with_lock_retry, io_lock  # noqa: E402
from helpers.core import duckdb_shared as ds  # noqa: E402

if TYPE_CHECKING:
    import numpy as np

DB_PATH = PROJECT_ROOT / "memory" / "research.db"
# Disk-based DuckDB cache. The materialised tables (v_node, e_*) persist
# in this file across sessions; only the SQLite ATTACH is re-established
# per connect.
DUCKDB_PATH = PROJECT_ROOT / "memory" / "graph.duckdb"
# xdist workers park the production path here while DUCKDB_PATH points at the
# per-worker copy (tests/conftest.py pytest_configure); `real_graph_cache`
# tests restore from it. Declared so static assignment resolves.
_REAL_DUCKDB_PATH: Path

# P1.2: INSTALL is machine-local + idempotent but still hits disk; only INSTALL
# once per process, thereafter just LOAD (per-connection state).
_DUCKDB_EXT_INSTALLED = False
_DUCKDB_EXT_LOCK = threading.Lock()

# P2.3: Python-side query cache keyed by (generation, sql). In-process lru
# for query results so repeated sector_members("Automotive") etc. don't
# re-hit DuckDB. Invalidated when generation bumps (via _is_warm check).
#
# Note: the connection-object cache (_GRAPH_CACHE / _CachedDuckDBWrapper) that
# previously lived here was removed — its no-op close() violated DuckDB's
# single-writer contract (mixing a cached read-write handle with a later
# read-only open to the same file raises "different configuration"). The disk
# warmness check (_is_warm, ~5ms) already delivers the materialisation-skip
# win; app.py holds its own long-lived singleton for Flask. Each connect()
# returns a real, closeable connection.
_QUERY_CACHE: dict[tuple, Any] = {}
_QUERY_CACHE_LOCK = threading.Lock()
_QUERY_CACHE_MAX = 256

# I7 (sql_rust_duckdb_items_2026_12_11 S-I7, Tier 1): ONE kept wire-attached
# graph connection for the C-series read wrappers. Each open pays the
# served-store shell + SECRET + ATTACH plus the sqlite/vss LOADs (~480-520 ms
# measured 2026-12-12) while the queries themselves run in 8-12 ms; a kept,
# already-attached connection serves them at ~11 ms. The handle is leased to
# ONE caller at a time (CONC-1: DuckDB does not serialise concurrent executes
# on one connection), re-validated against _build_meta.generation on every
# reuse, only kept for a SERVED store (a file-mode kept handle would hold the
# read lock indefinitely and block a rebuild), and closed by
# clear_graph_cache() (refresh/rebuild) or _reset_c_series_connection().
_C_SERIES_KEEP_TTL = 5.0
_C_SERIES_KEEP: dict[str, Any] | None = None
_C_SERIES_LOCK = threading.Lock()


def _query_cache_get(key: tuple) -> Any | None:
    with _QUERY_CACHE_LOCK:
        return _QUERY_CACHE.get(key)


def _query_cache_set(key: tuple, value: Any) -> None:
    with _QUERY_CACHE_LOCK:
        if len(_QUERY_CACHE) >= _QUERY_CACHE_MAX:
            # evict oldest (first inserted) — simple FIFO, not LRU, cheap
            oldest = next(iter(_QUERY_CACHE))
            _QUERY_CACHE.pop(oldest, None)
        _QUERY_CACHE[key] = value


def _query_cache_clear() -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE.clear()


def _current_generation_for_cache(duckdb_path: Path | None = None, *, con=None) -> str | None:
    """Generation string for cache key — None if db_meta absent (pre-migration).

    Pass `con` (a live DuckDB handle) to read the generation from THAT
    db's db_meta instead of opening the live store; the decorator path
    forwards the caller's con so tests with a tmp DuckDB don't touch
    memory/research.db. Returns None if db_meta is missing on the con.
    """
    if con is not None:
        try:
            row = con.execute("SELECT value FROM db_meta WHERE key='generation'").fetchone()
            return str(row[0]) if row else None
        except Exception:
            return None
    try:
        from helpers.core.db import connect as _dbc

        cand = duckdb_path or DUCKDB_PATH
        # Try DB_PATH first, then sibling
        for c in (DB_PATH, Path(cand).with_suffix(".db")):
            if c.exists():
                try:
                    # read_only (hermeticity_unit_fixture_duckdb_redirect S3,
                    # 2026-12-01): this lookup only READS one db_meta string,
                    # but a bare connect() lands write-capable on the live
                    # research store (db_engine's sibling redirect) — a
                    # write-lock acquisition on the hot /api/graph/stats and
                    # centrality/onager cache-key paths, and the exact shape
                    # hermeticity-watch tier A flags when any non-live test
                    # reaches here. Read-only open, same generation value.
                    con = _dbc(str(c), read_only=True)
                    try:
                        row = con.execute(
                            "SELECT value FROM db_meta WHERE key='generation'"
                        ).fetchone()
                        if row:
                            return str(row[0])
                    finally:
                        con.close()
                    break
                except Exception:  # noqa: S112  # best-effort; skip item on failure
                    continue
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass
    return None


def _with_generation_cache(fn):
    """Decorator for query wrappers — cache per generation+args (P2.3)."""

    @functools.wraps(fn)
    def _wrapper(con, *args, **kwargs):
        # con is DuckDB handle — pass it so tmp-DuckDB tests don't read live
        try:
            gen = _current_generation_for_cache(con=con)
        except Exception:
            gen = None
        # Use schema version too so code bumps invalidate
        key = (fn.__name__, args, tuple(sorted(kwargs.items())), gen, _SCHEMA_VERSION)
        cached = _query_cache_get(key)
        if cached is not None:
            return cached
        result = fn(con, *args, **kwargs)
        _query_cache_set(key, result)
        return result

    return _wrapper


# Schema-version recorded in the .duckdb file's _build_meta table. Bump
# when the materialisation shape changes in a way that requires a rebuild
# (e.g. new column on v_node, EDGE_REGISTRY structural change).
# v2 (Bundle L2): e_acquired gained a typed `year` column projected from
# properties JSON at materialise time.
# v3 (Bundle P3): the SQLite source's graph_analytics PK reversed to
# (metric, entity_name). DuckDB doesn't read graph_analytics, but the
# SQLite rebuild (rebuild_schema.py) also re-runs migrate()-equivalent DDL
# on graph_edges (json_valid CHECK) and entities (canonical layout), so
# the DuckDB cache is force-refreshed to stay consistent with the source.
# v4 (Bundle C2): entities.market_cap column was DROPPED (the market_cap/*
# tag in entity_tags is the source of truth; the column disagreed for 126
# companies). v_node now LEFT JOINs entity_tags to materialize market_cap
# from the tag. All DuckDB consumers (sector_members, sector_members_with
# _market_cap, /api/graph/sector) read c.market_cap off the vertex and keep
# working unchanged.
# v5 (Bundle C2 fix): the v4 LEFT JOIN fanned out for 41 companies that had
# MULTIPLE conflicting market_cap/* tags (a data error), producing
# duplicate v_node/v_company rows. Replaced with a correlated subselect
# that picks exactly one tag per entity (MIN) — vertex table is now
# guaranteed 1-row-per-entity regardless of tag conflicts.
# v6 (Bundle M4): the sector hierarchy landed — 9 `super_sector` + 21
# `sub_sector` entities, plus a new `belongs_to` edge type
# (sector->super_sector, sub_sector->sector). v_node now materializes all
# four entity kinds; v_super_sector/v_sub_sector projections added; a
# dedicated e_belongs_to CTAS (the generic EDGE_REGISTRY loop is binary
# company<->sector and can't represent the hierarchy's mixed endpoints).
# v9 (Phase E, duckpgq retirement): the property graph (fin_graph) is no
# longer declared — pattern queries are plain SQL JOINs over the e_* tables.
# The bump forces every existing .duckdb cache cold so no stale fin_graph /
# __duckpgq_internal catalog entries survive.
_SCHEMA_VERSION = "19"  # 19: S7c typed RPT roles (e_associate/e_promoted/e_kmp_controlled)
# 18: country layer C1 rework — e_home_country (company -> country)
# 17: persistent centrality cache — v_centrality_* tables
# 16: index-membership fill — v_index / e_listed_on_index
# 15: h_edge/h_incidence materialised (D4)
# + e_listed_in (company -> exchange) + v_exchange
# 14: + v_country / e_listed_in (country layer C1 — company -> country,
# derived from exchange tickers; out-of-registry like exposed_to because
# the endpoint kinds are mixed).

# Metadata table inside the .duckdb file tracking what was built + when.
# Used to detect "is this file warm or cold" and to record provenance.
_BUILD_META_DDL = """
CREATE TABLE IF NOT EXISTS _build_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""

# Safe literal quoting for the recursive-CTE walks (string-interpolated
# statements that predate parameter support in those code paths).
# Single quotes inside the string are doubled per SQL convention.
_STRING_LIT_RE = re.compile(r"'")
# C0 control characters (incl. NUL) cannot appear inside a DuckDB string
# literal — the parser treats them as a terminator and raises
# ParserException ("unterminated quoted string"), turning a hostile or
# corrupt company name into a query crash. Control chars are never
# meaningful in entity names, so strip them before quoting. Fuzz-discovered
# 2026-08-09 (tests/test_fuzz_semantic.py: company="\x00").
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _lit(value: str | int) -> str:
    """Render a Python string as a SQL string literal (single-quoted, escaped)."""
    return "'" + _STRING_LIT_RE.sub("''", _CONTROL_RE.sub("", str(value))) + "'"


# Edge-type registry: maps graph_edges.edge_type →
# (table_name, source_col, target_col, source_kind, target_kind, label_name).
# New edge types must be registered here so they show up in the property graph.
# source_kind / target_kind: 'company' or 'sector' (which vertex table).
# Tables that are empty at session time are silently skipped in the property
# graph declaration (duckpgq v1.1 rejects empty edge tables with a CSR error).
EDGE_REGISTRY: dict[str, dict[str, str]] = {
    # part_of/has_company retirement (2026-10-19): NEITHER type is a stored
    # graph_edges row any more — sector membership is canonical in the
    # hyperedges. They stay REGISTERED here because this dict drives the
    # DuckDB projection: _materialise_sector_membership() writes the rows
    # into _edge_resolved and _materialise_edge_table() builds e_belongs /
    # e_has from it, which is exactly what keeps every dyadic consumer
    # (onager, igraph, walk substrate, snapshots, API, frontend) unchanged.
    # Removing these entries would delete the projection, not the dyads.
    "part_of": {
        "table": "e_belongs",
        "src": "company_name",
        "dst": "sector_name",
        "src_kind": "company",
        "dst_kind": "sector",
        "label": "BelongsTo",
    },
    "has_company": {
        "table": "e_has",
        "src": "sector_name",
        "dst": "company_name",
        "src_kind": "sector",
        "dst_kind": "company",
        "label": "HasCompany",
    },
    # Phase 2 edge types (company ↔ company unless noted):
    "competes_with": {
        "table": "e_competes",
        "src": "a_name",
        "dst": "b_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "CompetesWith",
    },
    "jv_with": {
        "table": "e_jv",
        "src": "a_name",
        "dst": "b_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "JvWith",
    },
    "same_group": {
        "table": "e_group",
        "src": "a_name",
        "dst": "b_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "SameGroup",
    },
    # S7c (graph_reality_refresh_valid_from_durability): typed RPT roles
    # promoted out of same_group/dropped. Directed by name, like
    # subsidiary_of: associate_of src IS the associate of dst; promoted_by
    # src IS promoted by dst; controlled_by_kmp src IS controlled by a
    # KMP/relative of dst. Endpoint kinds stay open (RPT counterparties can
    # be institutions or persons, and the projection must not lose rows).
    "associate_of": {
        "table": "e_associate",
        "src": "associate_name",
        "dst": "company_name",
        "src_kinds": "company,institution,person",
        "dst_kinds": "company,institution,person",
        "label": "AssociateOf",
    },
    "promoted_by": {
        "table": "e_promoted",
        "src": "company_name",
        "dst": "promoter_name",
        "src_kinds": "company,institution,person",
        "dst_kinds": "company,institution,person",
        "label": "PromotedBy",
    },
    "controlled_by_kmp": {
        "table": "e_kmp_controlled",
        "src": "controlled_name",
        "dst": "company_name",
        "src_kinds": "company,institution,person",
        "dst_kinds": "company,institution,person",
        "label": "ControlledByKmp",
    },
    "supplier_to": {
        "table": "e_supplier",
        "src": "supplier_name",
        "dst": "customer_name",
        "src_kind": "company",
        "dst_kind": "company",
        # related_party_groups_vigil: RPT supply lanes can have an
        # institution endpoint (rating agencies, trusts — e.g. "CRISIL
        # Ratings -> CRISIL"). Same mixed-kind treatment as invested_in.
        # Comma-joined string so every values()-str consumer stays typed.
        "src_kinds": "company,institution",
        "dst_kinds": "company,institution",
        "label": "SuppliesTo",
    },
    "customer_of": {
        "table": "e_customer",
        "src": "customer_name",
        "dst": "supplier_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "CustomerOf",
    },
    "acquired": {
        "table": "e_acquired",
        "src": "acquirer_name",
        "dst": "target_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "AcquiredBy",
    },
    "subsidiary_of": {
        "table": "e_subsidiary",
        "src": "subsidiary_name",
        "dst": "parent_name",
        "src_kind": "company",
        "dst_kind": "company",
        # related_party_groups_vigil: group parents can be institutions
        # ("CRISIL Ratings subsidiary_of CRISIL"). Comma-joined (see above).
        "src_kinds": "company,institution",
        "dst_kinds": "company,institution",
        "label": "SubsidiaryOf",
    },
    "co_mentioned_in": {
        "table": "e_comention",
        "src": "a_name",
        "dst": "b_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "CoMentionedIn",
    },
    "semantic_peer": {
        "table": "e_semantic_peer",
        "src": "a_name",
        "dst": "b_name",
        "src_kind": "company",
        "dst_kind": "company",
        "label": "SemanticPeer",
    },
    "invested_in": {
        "table": "e_invested",
        "src": "institution_name",
        "dst": "company_name",
        "src_kind": "institution",
        "dst_kind": "company",
        "label": "InvestedIn",
    },
}

# Reverse lookup: edge label (e.g. "BelongsTo") → (edge_type, registry spec).
# Used by _shortest_path_cte to translate a graph label into the graph_edges
# .edge_type value for the recursive-walk WHERE filter. Built once at import.
EDGE_REGISTRY_BY_LABEL: dict[str, dict[str, str]] = {
    spec["label"]: {**spec, "edge_type": etype} for etype, spec in EDGE_REGISTRY.items()
}


# --------------------------------------------------------------------------- #
# Connection / property-graph setup
# --------------------------------------------------------------------------- #
def clear_graph_cache() -> None:
    """Clear the in-process query-result cache.

    Called after a rebuild/refresh so stale query results (keyed by the
    prior generation) are not served. (The connection-object cache that also
    lived here was removed; see the note by ``_QUERY_CACHE``.)
    """
    try:
        _query_cache_clear()
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass
    # I7: a kept C-series handle may predate a rebuild/refresh.
    _reset_c_series_connection()
    # Invalidate onager connection + materialization cache
    try:
        from helpers.graph.onager import _invalidate_onager_cache

        _invalidate_onager_cache()
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass


def _reset_c_series_connection() -> None:
    """Retire the kept C-series connection (I7). Safe to call any time.

    An IDLE handle is closed now; a LEASED one is only retired (the lease
    holder closes it on release) so a refresh never yanks a connection out
    from under a running query.
    """
    global _C_SERIES_KEEP
    with _C_SERIES_LOCK:
        kept, _C_SERIES_KEEP = _C_SERIES_KEEP, None
        close_now = kept is not None and not kept["busy"]
    if close_now:
        try:
            kept["con"].close()
        except Exception:  # noqa: S110  # best-effort; a dead handle is already useless
            pass


class _KeptCSeriesLease:
    """A lease on the kept C-series connection (I7).

    DuckDB does not serialise concurrent executes on ONE connection (CONC-1),
    so the kept handle is leased exclusively: ``close()`` returns it to the
    keep instead of closing the wire connection. A second concurrent caller
    finds the keep busy and gets its own short-lived connection instead.
    """

    __slots__ = ("_con", "_keep", "_lock")

    def __init__(self, con, keep: dict, lock: threading.Lock) -> None:
        self._con = con
        self._keep = keep
        self._lock = lock

    def execute(self, *args: Any, **kwargs: Any):
        return self._con.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)

    def close(self) -> None:
        """Release the lease; close only if the keep was retired meanwhile."""
        close_now = False
        with self._lock:
            self._keep["busy"] = False
            self._keep["at"] = time.monotonic()
            close_now = _C_SERIES_KEEP is not self._keep
        if close_now:
            try:
                self._con.close()
            except Exception:  # noqa: S110  # best-effort
                pass


def _stat_key() -> tuple[int, int] | None:
    """(mtime_ns, size) of the store file — the kept-handle change guard."""
    try:
        st = DUCKDB_PATH.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _retire_kept(kept: dict) -> None:
    """Drop the kept C-series handle; the close is best-effort."""
    global _C_SERIES_KEEP
    _C_SERIES_KEEP = None
    try:
        kept["con"].close()
    except Exception:  # noqa: S110  # best-effort
        pass


def _lease_kept_c_series() -> tuple[Any, bool] | None:
    """``(lease, True)`` when the kept handle is idle, younger than
    ``_C_SERIES_KEEP_TTL``, unchanged and still SERVED, else None (the
    caller opens a new one). A stale or dead handle is retired here."""
    global _C_SERIES_KEEP
    with _C_SERIES_LOCK:
        kept = _C_SERIES_KEEP
        if kept is None or kept["busy"]:
            return None
        if (
            time.monotonic() - kept["at"] > _C_SERIES_KEEP_TTL
            or _stat_key() != kept["stat"]
            or not ds.is_served(DUCKDB_PATH)
        ):
            _retire_kept(kept)  # stale: ttl / store changed / no longer served
            return None
        # A reused handle is probe-validated (SELECT 1 over the wire) so a
        # dead server surfaces as a reopen, not a 500.
        try:
            kept["con"].execute("SELECT 1").fetchone()
        except Exception:  # noqa: S110  # dead server: drop and reopen
            _retire_kept(kept)
            return None
        kept["busy"] = True
        return _KeptCSeriesLease(kept["con"], kept, _C_SERIES_LOCK), True


def _c_series_kept_connection() -> tuple[Any, bool]:
    """Lease the kept C-series connection, opening when none is usable (I7).

    The handle is reused only while it is fresh under
    ``_lease_kept_c_series`` (idle, TTL, unchanged store, still SERVED;
    a rebuild/refresh replaces the data under a kept handle, and a refresh
    path calls ``clear_graph_cache()`` anyway). Returns ``(con, owned)``
    where ``owned`` means the caller closes it (a lease releases on close).
    """
    global _C_SERIES_KEEP
    lease = _lease_kept_c_series()
    if lease is not None:
        return lease

    from helpers.misc.duckdb_lock import open_read_only

    con = open_read_only(str(DUCKDB_PATH))
    # Extension loads are per-connection state: pay them once per handle.
    for ext in ("sqlite", "vss"):
        try:
            con.execute(f"LOAD {ext};")
        except Exception:  # noqa: S110  # missing extension → the query itself will say so
            pass
    with _C_SERIES_LOCK:
        # Only a SERVED wire handle is kept: a file-mode handle must not hold
        # the read lock past the call (a rebuild needs the file), and the
        # isinstance check keeps stubbed/test connections on the plain
        # owned-close path.
        if (
            _C_SERIES_KEEP is None
            and ds.is_served(DUCKDB_PATH)
            and isinstance(con, ds.WireConnection)
        ):
            keep = {"con": con, "busy": True, "at": time.monotonic(), "stat": _stat_key()}
            _C_SERIES_KEEP = keep
            return _KeptCSeriesLease(con, keep, _C_SERIES_LOCK), True
    return con, True


def _prep_graph_connection(con: duckdb.DuckDBPyConnection) -> None:
    """Load the sqlite + vss extensions (INSTALL once per process)."""
    # P1.2: only INSTALL once per process (machine-local cache hit after first)
    global _DUCKDB_EXT_INSTALLED
    with _DUCKDB_EXT_LOCK:
        if not _DUCKDB_EXT_INSTALLED:
            for ext in ("sqlite", "vss"):
                try:
                    con.execute(f"INSTALL {ext};")
                except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
                    pass
            _DUCKDB_EXT_INSTALLED = True
    # Phase E (duckpgq retirement): duckpgq is no longer loaded — the graph
    # algorithms run on onager and the pattern queries are plain SQL over
    # the materialised e_* tables. See
    # doc/improvements/archive/graph/duckpgq_retirement.txt.
    # P2.5: vss provides the array_cosine_* scalars used by
    # semantic_neighbors(). HNSW routing facts (EXPLAIN probe on the live
    # store, 2026-11-06): idx_v_embeddings_emb / idx_v_note_embeddings_emb
    # engage only for ORDER BY array_cosine_distance(...) with a FLOAT[N]
    # literal reference — bound-parameter or scalar-subquery references,
    # projection expressions (e.g. 1 - d*d/2), L2/NIP orderings, and
    # GROUP BY aggregates all fall back to sequential scan. (The old
    # b833341 scan-macro breakage note is historical; that path is unused.)
    con.execute("LOAD sqlite;")
    con.execute("LOAD vss;")
    # Onager (graph algorithms) loads lazily per call in helpers/graph/onager.py
    # (_prepare) — idempotent, so no INSTALL here.


def _cache_path_for(db_path: Path, duckdb_path: Path | None) -> Path:
    """The graph-cache file this lane owns for *db_path* (connect()'s rule)."""
    if duckdb_path is not None:
        return Path(duckdb_path)
    return DUCKDB_PATH if db_path == DB_PATH else db_path.with_suffix(".duckdb")


def _is_research_store_path(p: Path) -> bool:
    """True for the production research store (default or selector override)."""
    from helpers.core.db_engine import is_research_store_path

    return is_research_store_path(p)


def _research_source(db_path: Path, cache: Path) -> Path:
    """Resolve the research-store SOURCE for this lane.

    The S6 selector resolves a bare ``.db`` to its converted ``.duckdb``
    sibling (memory/research.db → the canonical store) — for the research
    store only (see _is_research_store_path), and never onto the lane's
    own cache file.
    """
    from helpers.core.db_engine import ResearchEngine

    sel = ResearchEngine.from_env()
    if not sel.opt_in or db_path.suffix.lower() == ".duckdb":
        return db_path
    if not _is_research_store_path(db_path):
        return db_path
    duck = db_path.with_suffix(".duckdb")
    if duck.exists() and duck != cache:
        return duck
    return db_path


def _source_connect(cand: Path, cache: Path, **kw):
    """Open a research-store source read through the funnel, pinned to
    SQLite for any non-research-store path (tmp fixtures) — the funnel
    would otherwise redirect a fixture ``.db`` onto its sibling, which in
    this lane is usually the cache file itself."""
    from helpers.core.db_engine import research_store_connect

    return research_store_connect(cand, **kw)


def _attach_sqlite(
    con: duckdb.DuckDBPyConnection, db_path: Path, duckdb_path: Path | None = None
) -> None:
    """Re-attach the research-store source every connect — DuckDB refuses
    to persist cross-engine ATTACHes in the catalog for safety (§17.10).

    S6 cutover: the source is resolved through the selector (a bare .db →
    its canonical .duckdb sibling, unless that sibling is this lane's own
    cache). Dispatch by resolved type — a DuckDB source attaches natively
    when free, or over the quack wire when a server holds it (the build
    path refuses served caches already, so this fin is reader-only)."""
    src = _research_source(Path(db_path), _cache_path_for(Path(db_path), duckdb_path))
    if src.suffix.lower() == ".duckdb":
        from helpers.core.duckdb_shared import is_served as _is_served
        from helpers.core.duckdb_shared import served_entry_unfiltered

        entry = served_entry_unfiltered(src)
        if entry is not None and _is_served(src):
            from helpers.core.duckdb_shared import sql_lit

            # The secret lives on THIS con (secrets are per-connection —
            # the _attach_wire discipline). Creating it on a throwaway
            # shell destroys it at close() and the ATTACH below fails
            # auth, silently under the best-effort swallow.
            con.execute(
                f"CREATE OR REPLACE SECRET fin_quack (TYPE quack, "
                f"TOKEN {sql_lit(entry['token'])}, SCOPE {sql_lit(entry['uri'])})"
            )
            # quack executor (2026-11-22): a wire ATTACH on a read-only
            # DuckDB connection is refused unless declared READ_WRITE —
            # `Not implemented Error: READ_ONLY is not currently supported
            # for Quack databases - attach "fin" without the READ_ONLY
            # option, or with (READ_WRITE)`. fin is read-only in intent;
            # the declaration only satisfies the attach-mode check.
            stmt = f"ATTACH {sql_lit(entry['uri'])} AS fin (TYPE quack, READ_WRITE)"
        else:
            stmt = f"ATTACH '{src}' AS fin (READ_ONLY)"
    else:
        stmt = f"ATTACH '{src}' AS fin (TYPE sqlite, READ_ONLY)"
    try:
        con.execute(stmt + ";")
    except Exception:
        try:
            con.execute("DETACH fin;")
            con.execute(stmt + ";")
        except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
            pass


def connect_read_only(
    duckdb_path: Path | str,
    *,
    attach_db: Path | str | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open a warm graph cache read-only with the shared prep, no build path.

    For pure-reader CLIs (context_pack) that run on a pre-materialised cache
    and must never trigger the warm/cold build machinery — unlike
    :func:`connect` (``read_only=True`` there still falls back to a build on
    a cold/stale cache). Loads the sqlite+vss extensions (the vss scalars
    back :func:`semantic_neighbors`) and, when *attach_db* is given,
    ATTACHes that SQLite file as ``fin``. Raises duckdb.IOException when the
    cache file is missing/cold — the caller owns the error message. A
    transient lock conflict (racing a foreign writer) is retried across the
    bounded ladder first (duckdb_transient_lock_retry S2).
    """
    # Served store → read over the wire: the quack server holds a read-write
    # lock on the file, so a local read-only open is refused (duckdb 2.0).
    # connect_shared routes to the wire when the store is served and keeps
    # the byte-identical file path when it is not.
    con = connect_with_lock_retry(lambda: ds.connect_shared(str(duckdb_path), read_only=True))
    _prep_graph_connection(con)
    if attach_db is not None:
        _attach_sqlite(con, Path(attach_db), duckdb_path=Path(duckdb_path))
    return con


def export_query(
    sql: str,
    path: Path | str,
    *,
    con: duckdb.DuckDBPyConnection | None = None,
) -> Path:
    """Export a SQL query's result to Parquet (P3.3, the notebook utility).

    ``COPY (<sql>) TO '<path>' (FORMAT PARQUET, COMPRESSION ZSTD)`` over a
    READ-ONLY cache connection: a COPY TO an external file writes the
    filesystem, never the database, so the live cache stays untouched
    (no WAL, no stamp churn). Compression is zstd — the house parquet
    setting (`data_format_checks`) — so an export is never a bigger file
    than the store it came from. When *con* is omitted, the warm cache is opened read-only
    with the SQLite store attached as ``fin`` — the same surface
    :func:`connect_read_only` gives pure-reader CLIs, and the same
    discipline its callers already follow.

    Relative paths resolve under ``outputs/`` (the house scratch root for
    derived artifacts); absolute paths are taken as-is. This is NOT an
    ETL surface — pipeline writers keep their own snapshot lanes
    (hgx_first_scaling S1 writes ``snapshots/parquet/`` directly).

    Returns the resolved output path.
    """
    out = Path(path)
    if not out.is_absolute():
        out = PROJECT_ROOT / "outputs" / out
    out.parent.mkdir(parents=True, exist_ok=True)

    own_con = con is None
    if own_con:
        con = connect_read_only(DUCKDB_PATH, attach_db=DB_PATH)
    try:
        # Single-quote escape for the literal path in the COPY statement.
        lit = str(out).replace("'", "''")
        con.execute(f"COPY ({sql}) TO '{lit}' (FORMAT PARQUET, COMPRESSION ZSTD)")  # noqa: S608
    finally:
        if own_con:
            con.close()
    return out


def _open_read_only_connection(duckdb_path: Path, db_path: Path) -> duckdb.DuckDBPyConnection:
    """Open a read-only connection to a warm cache (transient-lock retry
    per duckdb_transient_lock_retry S2 — the ladder covers a short
    foreign holder; the stamp's io_lock window covers the long one)."""
    con = connect_with_lock_retry(lambda: ds.connect_shared(str(duckdb_path), read_only=True))
    _prep_graph_connection(con)
    _attach_sqlite(con, db_path, duckdb_path=duckdb_path)
    return con


class GraphCacheStaleError(RuntimeError):
    """graph_rebuild_fast_path S2: a read-only open hit a STALE cache.

    Raised instead of silently unlinking the cache and rebuilding inline
    (the pre-S2 behaviour serialised every RO caller behind a full build
    on the build.lock). Remedy: ``make graph-rebuild`` — with S1's dirty
    tracking that is a proportionate copy-then-patch. Set
    ``GRAPH_STALE_REBUILD=inline`` to restore the inline rebuild (the
    test suite does, via conftest).
    """


def _stale_not_cold(duckdb_path: Path, db_path: Path | None) -> bool:
    """True when the cache file has a matching schema but is stale.

    Cold (missing file / no schema) returns False — the bootstrap build
    contract (shared xdist cache, first-run) stays inline. Staleness is
    the union of the three drift checks _is_warm runs.
    """
    try:
        con = connect_with_lock_retry(lambda: ds.connect_shared(str(duckdb_path), read_only=True))
        try:
            r = con.execute("SELECT value FROM _build_meta WHERE key='schema_version'").fetchone()
            if r is None or r[0] != _SCHEMA_VERSION:
                return False
            return (
                _check_generation_staleness(con, duckdb_path, db_path)
                or _check_duckdb_version_drift(con)
                or _check_note_embed_drift(con, duckdb_path, db_path)
            )
        finally:
            con.close()
    except duckdb.Error:
        return False


_GRAPH_STALE_ENV = "GRAPH_STALE_REBUILD"


def _build_graph_connection(
    duckdb_path: Path,
    db_path: Path,
    fresh: bool,
    rebuild: bool,
    stamp_centrality: bool,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Build or open a read-write connection.

    The ``<cache>.build.lock`` flock serializes FILE-MODE builders across
    processes (one builder wins; waiters re-check under the lock). Served
    stores (quack wire) never take it — the server itself serializes
    writers, and a local build against a served store is refused by the
    split-brain guard, so there is no legitimate contender for the flock
    (locking protocol 2026-11-24). Warm read-only opens bypass this path
    entirely (protocol (c)).
    """
    if ds.is_served(duckdb_path):
        return _open_or_build(duckdb_path, db_path, fresh, rebuild, stamp_centrality, read_only)
    lock_path = Path(str(duckdb_path) + ".build.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            return _open_or_build(duckdb_path, db_path, fresh, rebuild, stamp_centrality, read_only)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _open_or_build(
    duckdb_path: Path,
    db_path: Path,
    fresh: bool,
    rebuild: bool,
    stamp_centrality: bool,
    read_only: bool,
) -> duckdb.DuckDBPyConnection:
    """Shared open-or-build body for :func:`_build_graph_connection`.

    Runs under the build flock for file-mode stores, or lock-free for
    served stores (the quack server coordinates writers).
    """
    if (
        read_only
        and not fresh
        and not rebuild
        and duckdb_path.exists()
        and _stale_not_cold(duckdb_path, db_path)
        and os.environ.get(_GRAPH_STALE_ENV, "fail") != "inline"
    ):
        raise GraphCacheStaleError(
            "graph cache is stale — run `make graph-rebuild` "
            f"(or set {_GRAPH_STALE_ENV}=inline to restore inline rebuild)"
        )
    # Single authoritative warmth probe. `connect()` computed the OUTER
    # needs_build before the flock; the world can change between that
    # check and the lock (a concurrent builder finishing is the designed
    # F1 interleave), so this is the authoritative one.
    warm = duckdb_path.exists() and _is_warm(duckdb_path, db_path)
    needs_build = fresh or rebuild or not warm
    if read_only and not needs_build:
        return _open_read_only_connection(duckdb_path, db_path)
    if not fresh and not rebuild and not warm:
        # thin_tail gates fix (2026-10-29): the stale-unlink ran BEFORE
        # the served check, so a stale cache under a live quack server
        # was deleted and the inline rebuild then refused — the server
        # kept serving a deleted inode and every file-mode consumer
        # crashed (qa/perf fallout: the live graph.duckdb vanished
        # mid-gate). Deleting only destroys here — the rebuild below
        # is refused under a served store either way — so skip it.
        if not ds.is_served(duckdb_path):
            try:
                duckdb_path.unlink()
                duckdb_path.with_suffix(".duckdb.wal").unlink(missing_ok=True)
            except OSError:
                pass
    if ds.is_served(duckdb_path):
        # Served store: a file-mode read-write open is impossible
        # (the server holds duckdb 2.0's read-write lock) and a
        # file-mode build would split-brain the store, so the
        # server serializes the writer instead. A build against a
        # served store is refused outright — rebuild with the
        # server stopped.
        if needs_build:
            ds.assert_not_served(duckdb_path)
        con = ds.connect_shared(duckdb_path, read_only=False)
        _prep_graph_connection(con)
        _attach_sqlite(con, db_path, duckdb_path=duckdb_path)
        return con
    from helpers.graph.onager import connect_kwargs

    kw = connect_kwargs()
    kw.setdefault("config", {}).update(ds.memory_cap_config()["config"])
    con = duckdb.connect(str(duckdb_path), **kw)
    _prep_graph_connection(con)
    _attach_sqlite(con, db_path, duckdb_path=duckdb_path)
    if needs_build:
        _build_graph(con, stamp_centrality=stamp_centrality, db_path=db_path)
        _mark_warm(con, db_path)
    return con


def connect(
    db_path: Path | str = DB_PATH,
    duckdb_path: Path | str | None = None,
    rebuild: bool = False,
    fresh: bool = False,
    read_only: bool = False,
    stamp_centrality: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection with the property graph ready to query.

    Disk-based by default: opens/creates ``memory/graph.duckdb`` and skips
    materialisation when the file is warm (``_build_meta`` says the schema
    is present and neither ``rebuild`` nor ``fresh`` was requested).

    Args:
        db_path: SQLite path to ATTACH read-only as ``fin``. Defaults to
            ``DB_PATH`` (production).
        duckdb_path: DuckDB file path. When ``None`` (the default), picks
            ``DUCKDB_PATH`` if ``db_path == DB_PATH`` (production) or a
            sibling ``<db_path>.duckdb`` otherwise (test isolation).
        rebuild: Drop+repopulate the materialised tables in-place even if
            the file is warm. Use after ``parse_newsletter --apply`` /
            ``derive-relations`` so the disk cache picks up new edges.
        fresh: Drop the entire ``.duckdb`` file (and WAL sidecar) and
            rebuild from scratch. Use after DuckDB version bumps or
            materialisation-schema changes.
        read_only: Open the cache file cross-process-safe read-only. On a
            WARM cache this never takes ``<cache>.build.lock`` (locking
            protocol (c), 2026-11-24): readers do not serialize behind a
            builder — the warm-window probe and the open both run outside
            the flock, and the transient-lock ladder covers a builder that
            starts in between. Cold/stale falls back to the read-write
            BUILD path (a read-only opener cannot materialise), serialized
            by the flock on ``<cache>.build.lock`` and re-checked under
            the lock — parallel advisory steps hitting a stale cache queue
            behind one builder instead of racing on the .wal lock; waiters
            that find the cache warmed open read-only after all.
        stamp_centrality: When this connect builds (cold/explicit
            rebuild), also stamp v_centrality_* tables (lane-served
            metrics skipped per ROUTING) — the pre-2026-09-22 one-shot
            behaviour. No effect on a warm
            cache; the always-available stamp lane is
            :func:`stamp_centrality_cache`.
            DuckDB allows any NUMBER of read-only openers across
            processes but a single read-write one. The consequential
            rule, which an earlier revision of this docstring got
            backwards: a read-write holder EXCLUDES every other opener,
            read-only included. The matrix (measured 2026-09-29 on
            duckdb 1.5.6; a blocked open raises ``Could not set lock on
            file "...": Conflicting lock is held``):

            ==========  ==========  =============================
            holder      opener      result
            ==========  ==========  =============================
            RO          RO          concurrent, N allowed
            RW          —           exclusive
            RW          RO          CONFLICT — reader is blocked
            RW          RW          CONFLICT
            RO          RW          CONFLICT — writer is blocked
            ==========  ==========  =============================

            So pure readers (``algorithms --compute``,
            ``suggest_relations``) are safe to run concurrently with
            *each other* under ``make advisory``'s parallel steps, but
            NOT with an unsynchronised writer. Read-only remains the
            right choice for them; what read-only does not buy is
            safety against a concurrent writer.

            The ``<cache>.build.lock`` flock covers builds that go
            through this function and nothing else — it does not
            serialise a foreign writer that never takes the lock.

    Returns a read-write DuckDB connection (unless ``read_only``). The
    first caller to a cold file pays the ~150ms materialisation cost;
    subsequent callers on a warm file pay ~5ms (extensions + ATTACH only).

    SQLite stays the sole writer (§3.1). The ``.duckdb`` file is a
    read-derived cache with explicit invalidation — see §18.
    """
    db_path = Path(db_path)
    # Build-route P4 deleted the frozen SQLite research host; the canonical
    # research store is the .duckdb sibling (the attach path resolves it via
    # _research_source). Treat an existing sibling as present so the graph
    # cache can build/attach from the DuckDB source.
    if not (
        db_path.exists()
        or (db_path.suffix.lower() == ".db" and db_path.with_suffix(".duckdb").exists())
    ):
        raise FileNotFoundError(f"SQLite DB not found: {db_path}")

    if duckdb_path is None:
        if db_path == DB_PATH:
            duckdb_path = DUCKDB_PATH
        else:
            duckdb_path = db_path.with_suffix(".duckdb")
    duckdb_path = Path(duckdb_path)

    if fresh and duckdb_path.exists():
        duckdb_path.unlink()
        duckdb_path.with_suffix(".duckdb.wal").unlink(missing_ok=True)

    if rebuild or fresh:
        clear_graph_cache()

    if read_only and not fresh and not rebuild:
        # (c) locking protocol (2026-11-24): a warm read-only open NEVER
        # takes `<cache>.build.lock` — pure readers do not serialize
        # behind a builder. Verify warmth without the flock and open
        # directly; the transient-lock ladder in
        # `_open_read_only_connection` covers a builder that starts
        # between this probe and the open.
        if duckdb_path.exists() and _is_warm(duckdb_path, db_path):
            return _open_read_only_connection(duckdb_path, db_path)

    return _build_graph_connection(
        duckdb_path, db_path, fresh, rebuild, stamp_centrality, read_only
    )


def _check_generation_staleness(con, duckdb_path: Path, db_path: Path | None) -> bool:
    """Check generation staleness — compare SQLite generation vs DuckDB
    _build_meta.generation. Returns True if stale (needs rebuild)."""
    duck_gen = None
    try:
        gr = con.execute("SELECT value FROM _build_meta WHERE key='generation'").fetchone()
        duck_gen = int(gr[0]) if gr and gr[0] is not None else None
    except Exception:
        duck_gen = None
    sqlite_gen = None
    try:
        # S2/S6: route source reads through the sanctioned research-store
        # funnel (see _source_connect) — opt-in resolves a bare research.db
        # to its converted .duckdb sibling, with the cache-collision pin.

        for cand in (
            (db_path,) if db_path is not None else (duckdb_path.with_suffix(".db"), DB_PATH)
        ):
            # P4 cutover: the SQLite host is retired; resolve a missing
            # .db candidate to its converted .duckdb sibling before the
            # existence gate (the funnel itself already does this).
            if (
                cand.suffix.lower() == ".db"
                and not cand.exists()
                and cand.with_suffix(".duckdb").exists()
            ):
                cand = cand.with_suffix(".duckdb")
            if not cand.exists():
                continue
            try:
                # S6: funnel source read with the cache-collision pin — a
                # fixture-shaped sibling cache would otherwise hijack the
                # resolution (see _source_connect).
                _scon = _source_connect(Path(cand), Path(duckdb_path), read_only=True)
                try:
                    _row = _scon.execute(
                        "SELECT value FROM db_meta WHERE key='generation'"
                    ).fetchone()
                    if _row is not None:
                        sqlite_gen = int(_row[0])
                finally:
                    _scon.close()
            except Exception:  # noqa: S110  # best-effort; unreadable/no db_meta → no generation
                pass
            break
    except Exception:
        sqlite_gen = None
    if duck_gen is None or sqlite_gen is None:
        if duck_gen is None and sqlite_gen is None:
            return False
        return True
    return duck_gen != sqlite_gen


def _check_duckdb_version_drift(con) -> bool:
    """Check DuckDB version drift — rebuild if updated. Returns True if stale."""
    try:
        _row = con.execute("SELECT version()").fetchone()
        cur_duckdb = _row[0] if _row is not None else None
        r_duck = con.execute("SELECT value FROM _build_meta WHERE key='duckdb_version'").fetchone()
        stored_duck = r_duck[0] if r_duck else None
        if (
            stored_duck is not None
            and cur_duckdb is not None
            and str(stored_duck) != str(cur_duckdb)
        ):
            return True
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass
    return False


def _check_note_embed_drift(con, duckdb_path: Path, db_path: Path | None) -> bool:
    """Check note-embedding drift — dims change or model-label change must
    force cold. Returns True if stale."""
    try:
        r_dims = con.execute("SELECT value FROM _build_meta WHERE key='note_embed_dims'").fetchone()
        r_model = con.execute(
            "SELECT value FROM _build_meta WHERE key='note_embed_model'"
        ).fetchone()
    except Exception:
        r_dims = r_model = None
    stored_nd = r_dims[0] if r_dims else None
    stored_nm = r_model[0] if r_model else None
    if stored_nd is not None or stored_nm is not None:
        live_dims, live_model = _probe_note_embed_state(duckdb_path, db_path)
        if str(stored_nd) != str(live_dims) or str(stored_nm) != str(live_model):
            return True
    return False


def _is_warm(duckdb_path: Path, db_path: Path | None = None) -> bool:
    """True if the ``.duckdb`` file has a populated ``_build_meta`` table.

    Used to decide whether ``connect()`` can skip materialisation. A cold
    or partially-built file returns False; the caller rebuilds.

    ``db_path`` is the SQLite source the cache was built from (what
    ``connect()`` ATTACHes). When given, generation/embedding staleness is
    probed against THAT file only. When None (legacy direct calls, tests),
    the colocated ``<duckdb_path>.db`` is tried first, then the production
    ``DB_PATH``. The colocated-first guess predates production's split
    naming (``research.db`` -> ``graph.duckdb``): any stray empty sibling
    ``graph.db`` silently poisons the check — read as "no generation",
    permanently cold — and the build path then unlinks and rebuilds the
    cache on EVERY connect (2026-09-19: every graph CLI paid ~2s for this).
    """
    try:
        # Retry, not fail: a transient conflict here must not masquerade
        # as a cold cache (a spurious False sends the build path at the
        # file while a foreign writer holds it) — S2.
        con = connect_with_lock_retry(lambda: ds.connect_shared(str(duckdb_path), read_only=True))
        try:
            r = con.execute("SELECT value FROM _build_meta WHERE key='schema_version'").fetchone()
            if r is None or r[0] != _SCHEMA_VERSION:
                return False
            if _check_generation_staleness(con, duckdb_path, db_path):
                return False
            if _check_duckdb_version_drift(con):
                return False
            if _check_note_embed_drift(con, duckdb_path, db_path):
                return False
            return True
        finally:
            con.close()
    except duckdb.Error:
        return False


def _note_sidecar_path(duckdb_path: Path) -> Path | None:
    """Path of the note-search sidecar, or None when absent.

    S3 (note_search carve-out): the canonical note index now lives in a
    DuckDB sidecar (``note_search.duckdb``) colocated with the graph
    cache file (production: both under ``memory/``). Colocation-only —
    a fallback to the production path would let tmp test caches
    silently probe the live sidecar. Returns None when absent —
    callers fall back to the legacy sqlite read path.
    """
    cand = duckdb_path.parent / "note_search.duckdb"
    return cand if cand.is_file() else None


def _sidecar_info(sidecar: Path) -> dict:
    """``note_search_info`` (``embed_dims`` / ``embed_model``) from the
    note-search sidecar; ``{}`` when the read fails (best-effort, optional
    read)."""
    try:
        from helpers.misc.duckdb_lock import open_read_only

        # Wire-routes if the sidecar is ever served; identical read today.
        scon = open_read_only(sidecar)
        try:
            rows = scon.execute(
                "SELECT key, value FROM note_search_info WHERE key IN ('embed_dims', 'embed_model')"
            ).fetchall()
        finally:
            scon.close()
        return dict(rows)
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        return {}


def _sqlite_note_probe(cand: Path, duckdb_path: Path) -> tuple[str | None, str | None] | None:
    """``(note_embed_dims, note_embed_model)`` read from the SQLite source
    ``cand``; None when the candidate cannot be opened. Dims come from
    json-parsing the first non-empty note_search embedding (unparsable JSON
    counts as absent); the model from db_meta.note_embed_model."""
    if not cand.exists():
        return None
    try:
        _scon = _source_connect(Path(cand), Path(duckdb_path), read_only=True)
        try:
            dims = None
            try:
                row = _scon.execute(
                    "SELECT embedding FROM note_search "
                    "WHERE embedding IS NOT NULL AND embedding != '' LIMIT 1"
                ).fetchone()
                if row and row[0]:
                    from helpers.core.vec_codec import load_vec as _load_vec

                    vec = _load_vec(row[0])
                    if vec:
                        dims = str(len(vec))
            except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
                pass
            model = None
            try:
                row = _scon.execute(
                    "SELECT value FROM db_meta WHERE key='note_embed_model'"
                ).fetchone()
                model = row[0] if row and row[0] else None
            except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
                pass
            return dims, model
        finally:
            _scon.close()
    except Exception:  # noqa: S112  # best-effort; skip item on failure
        return None


def _probe_note_embed_state(
    duckdb_path: Path, db_path: Path | None = None
) -> tuple[str | None, str | None]:
    """Live (note_embed_dims, note_embed_model) probe for _is_warm.

    Dims come from json-parsing the first non-empty note_search embedding
    (stored_embed_dims discipline: unparsable JSON counts as absent).
    Model comes from db_meta.note_embed_model. Both None when the DB has
    no embeddings/no stamp. ``db_path`` is the SQLite source (no sibling
    guessing); when None, tries the .db COLOCATED with the .duckdb first,
    then DB_PATH — same candidate order (and for the same test-isolation
    reason) as the generation check in _is_warm.

    S3 (note_search carve-out): the configured note-search sidecar
    (``<duckdb-path parent>/note_search.duckdb``) is probed FIRST when it
    exists — its info table (``note_search_info`` keys ``embed_dims`` /
    ``embed_model``) is now the canonical home of the stamp. When no
    sidecar is present (legacy research.db still holding the FTS5 index,
    tests), the sqlite probe below is the fallback.
    """
    sidecar = _note_sidecar_path(duckdb_path)
    if sidecar is not None:
        info = _sidecar_info(sidecar)
        dims = info.get("embed_dims")
        model = info.get("embed_model")
        if dims is not None or model is not None:
            return dims, model
    # S2/S6: route source reads through the funnel (see _source_connect);
    # default stays byte-identical.

    for cand in (db_path,) if db_path is not None else (duckdb_path.with_suffix(".db"), DB_PATH):
        hit = _sqlite_note_probe(Path(cand), duckdb_path)
        if hit is not None:
            return hit
    return None, None


def _mark_warm_note_model(con: duckdb.DuckDBPyConnection, db_path: Path) -> str | None:
    """The note-embedding model label for the warm stamp (sql_capability_
    unlocks A1: note_search rows carry no model column — db_meta is the
    only SQL-side home; stamped by rebuild_note_search's apply path — so
    _is_warm can catch same-dims swaps). S3 (note_search carve-out): the
    sidecar info table is the canonical home, db_meta the fallback."""
    sidecar = _note_sidecar_path(_duckdb_path_of(con))
    if sidecar is not None:
        info = _sidecar_info(sidecar)
        if info.get("embed_model"):
            return info["embed_model"]
    try:
        # read_only pin: same lock-race law as the generation read above.
        _scon = _source_connect(Path(db_path), _duckdb_path_of(con), read_only=True)
        try:
            _row = _scon.execute(
                "SELECT value FROM db_meta WHERE key='note_embed_model'"
            ).fetchone()
            return _row[0] if _row and _row[0] else None
        finally:
            _scon.close()
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        return None


def _mark_warm(con, db_path: Path) -> None:
    """Record build provenance in _build_meta after a successful build."""
    con.execute(_BUILD_META_DDL)
    # P0: stamp generation from the research store's db_meta so _is_warm can
    # do O(1) staleness. Read through THIS connection's ATTACHed source
    # (alias fin) — a second funnel open here defaults to READ-WRITE and
    # loses the lock race to any concurrent holder; the swallowed
    # IOException then ships a stamp-less warm cache whose _is_warm reads
    # stale forever, and every later connect re-inlines a full rebuild
    # (the 2026-11-23 gate-arc integration loop). fin reads cannot lose
    # that race — the attach already holds the source lock, and a
    # fixture-shaped source without db_meta surfaces as CatalogException.
    gen_val = None
    try:
        _row = con.execute("SELECT value FROM fin.db_meta WHERE key='generation'").fetchone()
    except duckdb.CatalogException:
        _row = None
    gen_val = str(int(_row[0])) if _row and _row[0] is not None else None
    note_model = _mark_warm_note_model(con, db_path)
    # sql_capability_unlocks A1: stamp the materialised note-embedding dims
    # (len() of one stored vector; empty table -> no stamp) so _is_warm can
    # detect a dims-changing model swap.
    note_dims = None
    try:
        _row = con.execute("SELECT len(emb) FROM v_note_embeddings LIMIT 1").fetchone()
        note_dims = str(int(_row[0])) if _row and _row[0] else None
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass
    # P3.4 (Phase E): capture the DuckDB version for drift detection
    # (duckpgq_version stamping removed with the duckpgq retirement).
    duckdb_ver = None
    try:
        _row = con.execute("SELECT version()").fetchone()
        duckdb_ver = _row[0] if _row is not None else None
    except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
        pass
    # Build _build_meta insert with generation + versions
    # Use upsert for each key separately to handle optional gen
    # source_db ships inside the git-tracked snapshot, so it must stay
    # repo-relative — an absolute path leaks the build machine's user dir
    try:
        source_db_val = str(Path(db_path).relative_to(PROJECT_ROOT))
    except ValueError:
        source_db_val = str(db_path)  # temp DBs outside the repo (tests)
    base_vals = [
        ("schema_version", _SCHEMA_VERSION),
        ("built_at", date.today().isoformat()),
        ("source_db", source_db_val),
    ]
    if gen_val is not None:
        base_vals.append(("generation", gen_val))
    if note_dims is not None:
        base_vals.append(("note_embed_dims", note_dims))
    if note_model:
        base_vals.append(("note_embed_model", note_model))
    if duckdb_ver:
        base_vals.append(("duckdb_version", str(duckdb_ver)))
    for k, v in base_vals:
        con.execute("INSERT OR REPLACE INTO _build_meta(key, value) VALUES (?, ?)", (k, v))
    # graph_rebuild_fast_path S1: stamp per-input fingerprints so the NEXT
    # rebuild can patch instead of rebuilding everything. Best-effort — a
    # failure leaves no keys and the next rebuild falls back to full.
    _stamp_fingerprints(con)


# Vertex/hierarchy/embedding tables materialised OUTSIDE the EDGE_REGISTRY
# loop (projections + mixed-endpoint edges; see the Bundle M4/D4 notes in
# _build_graph). _build_meta is stamped by connect() after the build
# (CREATE TABLE IF NOT EXISTS), so it is manifest-only — never dropped in
# the build pass. MATERIALISED_TABLES is the single-source manifest of
# every DuckDB table the materialisation owns: _build_graph's drop pass
# reads _EXTRA_MATERIALIZED, and snapshot_db.export_parquet_duckdb
# refuses to snapshot anything outside MATERIALISED_TABLES (stray scratch
# tables are skipped + warned — a 2026-08-21 benchmark leftover otherwise
# shipped an orphan parquet into a snapshot commit).
_EXTRA_MATERIALIZED = (
    "v_node",
    # scale_ladder S2 (2026-12-11): stable-id registry — name -> frozen
    # v_node.id, seeded by every full build (_adopt_id_registry) and
    # honoured by the patch lane (_patch_vertices_stable) so a +1-entity
    # apply stops paying the full edge/substrate/embedding closure.
    # Snapshot-manifest member: export_parquet_duckdb refuses tables
    # outside MATERIALISED_TABLES.
    "v_id_registry",
    "v_company",
    "v_sector",
    "v_super_sector",
    "v_sub_sector",
    "v_theme",
    "v_edition",
    "v_institution",
    "v_country",
    "v_exchange",
    "v_index",
    "v_embeddings",
    "v_note_embeddings",
    "e_belongs_to",
    "e_exposed_to",
    "e_cited_in",
    "e_home_country",
    "e_listed_in",
    "e_listed_on_index",
    "e_all_und",
    "e_dir",
    # D4 (hgx_first_scaling, 2026-09-16): the incidence star store joins
    # the cache — SQL-over-incidence consumers (stats structure section,
    # co-membership suggestions) read these instead of materialising
    # pairwise projections.
    "h_edge",
    "h_incidence",
    # graph_centrality_persistent_cache (2026-09-21): per-metric score
    # tables stamped by _materialise_centrality_cache at rebuild. Score
    # tables keyed by nothing — the file-level _build_meta generation
    # stamp is the whole invalidation contract (same reasoning that
    # keeps v_node unkeyed).
    "v_centrality_degree",
    "v_centrality_closeness",
    "v_centrality_betweenness",
    "v_centrality_eigenvector",
    "v_centrality_harmonic",
    "v_centrality_katz",
    "v_centrality_laplacian",
    "v_centrality_local_reaching",
    "v_centrality_voterank",
    "v_centrality_louvain",
    # scipy_exact_universe S6 all-universe tables (onager reinstatement
    # #434 restored the stamp; fbd7ef80a had dropped them from the mirror
    # ONLY because the extension gap made them unrecomputable — operator
    # rulings 2026-10-24: restore the 9-table mirror set, then add
    # v_graph_structure too so the mirror is self-contained for the
    # structure block the API/frontend read).
    "v_centrality_closeness_full",
    "v_centrality_harmonic_full",
    "v_graph_structure",
)
MATERIALISED_TABLES = frozenset(spec["table"] for spec in EDGE_REGISTRY.values()).union(
    _EXTRA_MATERIALIZED, {"_build_meta"}
)

# S4 (graph_perf_l1_bfs_scale, 2026-09-23): the ten stamped score tables
# are EPHEMERAL in the snapshot contract — the data-only rebuild drops
# them by design (absence == "compute on demand" for every reader), so
# snapshot verification tolerates one-side absence instead of demanding
# them. Present-on-both still verifies counts.
EPHEMERAL_TABLES = frozenset(t for t in _EXTRA_MATERIALIZED if t.startswith("v_centrality_")) | {
    # scipy_exact_universe S6 all-universe stamp tables (drop at rebuild,
    # absent-OK in the snapshot manifest, present-on-both must match):
    "v_centrality_closeness_full",
    "v_centrality_harmonic_full",
    "v_graph_structure",
}
# _build_meta keys owned by the explicit stamp lane
# (stamp_centrality_cache); excluded from snapshot verification — an
# 8-vs-7 key diff across a rebuild/stamp boundary is contract-legal
# drift, not staleness.
STAMP_OWNED_META_KEYS = frozenset({"louvain_modularity"})

# --------------------------------------------------------------------------- #
# graph_rebuild_fast_path S1: per-input dirty tracking
# --------------------------------------------------------------------------- #
# The file-level generation stamp makes ANY sqlite write stale the whole
# cache, and a rebuild then re-plans every CTAS against inputs that mostly
# did not change (T(R) ≈ 2.28 s + 3.0 µs·R, ~87% fixed overhead at live
# scale — pending.md P2.2). These fingerprints give rebuild() the missing
# per-slice signal: hash aggregates over exactly the input slice each
# materialised table reads, stored in _build_meta under ``fp:`` keys and
# diffed on the next rebuild. A missing or mismatched fingerprint is
# conservative: the table rebuilds.
_FP_KEY_PREFIX = "fp:"

_EDGE_FP_COLS = "source, target, weight, properties, source_ref, valid_from, valid_to"


def _hyper_family_fingerprint(con: duckdb.DuckDBPyConnection, edge_type: str) -> str | None:
    """``"<edge_type>:<count>:<xor>"`` over one hyper-edge family's
    incidences; None when there is no hyper store. The projected units
    (part_of / has_company from ``sector``, co_mentioned_in from
    ``edition``) fingerprint from this source — graph_edges never sees
    the projection change."""
    try:
        row = con.execute(
            """
            SELECT COUNT(*), COALESCE(BIT_XOR(hash(he.id, hi.entity_name,
                   he.label, hi.weight, he.valid_from, he.valid_to)), 0)
            FROM fin.hyper_edges he
            JOIN fin.hyper_incidences hi ON hi.edge_id = he.id
            WHERE he.edge_type = ?
            """,
            (edge_type,),
        ).fetchone()
    except duckdb.Error:
        return None
    assert row is not None  # noqa: S101  # ty narrowing; COUNT aggregate always returns one row
    return f"{edge_type}:{int(row[0])}:{int(row[1])}"


def _vertices_fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """v_node reads entities (filtered kinds) plus the market_cap tag slice
    of entity_tags (the correlated subselect in the CTAS)."""
    ent = con.execute(
        """
        SELECT COUNT(*), COALESCE(BIT_XOR(hash(name, entity_type,
               sector_classification, ticker)), 0)
        FROM fin.entities
        WHERE entity_type IN ('company', 'sector', 'super_sector', 'sub_sector',
                              'theme', 'edition', 'institution', 'country',
                              'exchange', 'index', 'person')
        """
    ).fetchone()
    assert ent is not None  # noqa: S101  # ty narrowing; COUNT aggregate always returns one row
    tags = con.execute(
        "SELECT COUNT(*), COALESCE(BIT_XOR(hash(entity_name, tag)), 0) "
        "FROM fin.entity_tags WHERE tag LIKE 'market_cap/%'"
    ).fetchone()
    assert tags is not None  # noqa: S101  # ty narrowing; COUNT aggregate always returns one row
    return f"{int(ent[0])}:{int(ent[1])}:{int(tags[0])}:{int(tags[1])}"


def _hyper_fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """Both hyper-store tables; ``absent`` on a pristine clone."""
    try:
        he = con.execute(
            "SELECT COUNT(*), COALESCE(BIT_XOR(hash(id, edge_type, label, weight, "
            "valid_from, valid_to, source_ref)), 0) FROM fin.hyper_edges"
        ).fetchone()
        hi = con.execute(
            "SELECT COUNT(*), COALESCE(BIT_XOR(hash(edge_id, entity_name, weight, "
            "direction, role, valid_from, valid_to)), 0) FROM fin.hyper_incidences"
        ).fetchone()
    except duckdb.Error:
        # pristine clone: the hypergraph store is absent — h_* stay absent too
        return "absent"
    assert he is not None and hi is not None  # noqa: S101  # ty narrowing; COUNT aggregates always return one row
    return f"{int(he[0])}:{int(he[1])}:{int(hi[0])}:{int(hi[1])}"


def _embeddings_fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """company_embeddings; ``absent`` when the table is missing. octet_length,
    NOT length: DuckDB's sqlite scanner hands the embedding over as BLOB and
    length(BLOB) does not exist (the old expression raised BinderException
    -> the fingerprint silently stamped 'absent' -> fast-path rebuilds never
    saw embedding changes; caught 2026-10-08 by the gemma company flip)."""
    try:
        emb = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(octet_length(embedding)), 0) FROM fin.company_embeddings"
        ).fetchone()
    except duckdb.Error:
        return "absent"
    assert emb is not None  # noqa: S101  # ty narrowing; COUNT aggregates always return one row
    return f"{int(emb[0])}:{int(emb[1])}"


def _sidecar_note_fingerprint(con: duckdb.DuckDBPyConnection) -> str | None:
    """``count:dims:model`` from the colocated ``note_search.duckdb``.

    S3 (note_search carve-out): the sidecar owns the note index, so the
    stamp reads count from its note_search table and dims + model from its
    info table. None when there is no sidecar next to the ``fin`` sqlite
    source, or it cannot be read — the caller falls back to the legacy
    table.
    """
    sidecar = None
    try:
        _src = _fin_sqlite_path(con)
        if _src:
            _cand = Path(_src).with_name("note_search.duckdb")
            if _cand.is_file():
                sidecar = _cand
    except Exception:  # noqa: S110  # best-effort; fall back to legacy
        return None
    if sidecar is None:
        return None
    try:
        from helpers.core.duckdb_shared import memory_cap_config

        _scon = duckdb.connect(str(sidecar), read_only=True, **memory_cap_config())
        try:
            n = _scon.execute(
                "SELECT COUNT(*) FROM note_search WHERE embedding IS NOT NULL AND embedding != ''"
            ).fetchone()
            info = dict(
                _scon.execute(
                    "SELECT key, value FROM note_search_info "
                    "WHERE key IN ('embed_dims', 'embed_model')"
                ).fetchall()
            )
        finally:
            _scon.close()
    except Exception:  # noqa: S110, BLE001  # best-effort; fall back to legacy
        return None
    if n is None:
        return None
    return f"{int(n[0])}:{info.get('embed_dims', '')}:{info.get('embed_model', '')}"


def _legacy_note_fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """Same stamp from the fin-attached sqlite FTS5 table + db_meta.

    Dims ride the fingerprint too: a model swap that keeps count+model but
    changes vector length must dirty v_note_embeddings (the stored
    note_embed_dims stamp alone would only catch it one connect later).
    """
    try:
        n = con.execute(
            "SELECT COUNT(*) FROM fin.note_search WHERE embedding IS NOT NULL AND embedding != ''"
        ).fetchone()
        assert n is not None  # noqa: S101  # ty narrowing; COUNT aggregate always returns one row
    except duckdb.Error:
        return "absent"
    dims = ""
    try:
        row = con.execute(
            "SELECT embedding FROM fin.note_search "
            "WHERE embedding IS NOT NULL AND embedding != '' LIMIT 1"
        ).fetchone()
        if row and row[0]:
            from helpers.core.vec_codec import load_vec as _load_vec

            vec = _load_vec(row[0])
            if vec:
                dims = str(len(vec))
    except Exception:  # noqa: S110, BLE001  # unparsable blob counts as absent dims
        pass
    model = ""
    try:
        r = con.execute("SELECT value FROM fin.db_meta WHERE key='note_embed_model'").fetchone()
        model = r[0] if r and r[0] else ""
    except duckdb.Error:
        pass
    return f"{int(n[0])}:{dims}:{model}"


def _note_embeddings_fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """Sidecar first, legacy table second.

    ``fp:note_embeddings`` is the only thing that dirties
    ``v_note_embeddings`` on the patch lane (``"note_embeddings" in
    dirty``), so the key must be stamped on every path — an earlier C901
    refactor dropped it and note re-embeddings stopped refreshing the graph
    cache (qa run 5260).
    """
    stamped = _sidecar_note_fingerprint(con)
    return stamped if stamped is not None else _legacy_note_fingerprint(con)


def _compute_input_fingerprints(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """Fingerprint every materialised table's input slice, one scan each.

    Requires ``fin`` ATTACHed (the build and patch paths both do). The edge
    fingerprint is a single GROUPING SETS pass — per-edge-type rows plus a
    grand-total row (NULL edge_type → the ``edges:@all`` substrate unit;
    graph_edges.edge_type is NOT NULL by the integrity contract). ``hash()``
    is deterministic per DuckDB version and version drift forces a full
    rebuild anyway (_check_duckdb_version_drift); BIT_XOR is
    order-independent so no ORDER BY is needed. Optional sources that are
    absent (hypergraph store, company_embeddings on a pristine clone)
    fingerprint as ``absent`` and stay absent-consistent.
    """
    fps: dict[str, str] = {}
    rows = con.execute(
        f"""
        SELECT edge_type, COUNT(*),
               COALESCE(BIT_XOR(hash({_EDGE_FP_COLS})), 0)
        FROM fin.graph_edges
        GROUP BY GROUPING SETS ((edge_type), ())
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
    ).fetchall()
    for etype, cnt, x in rows:
        key = "edges:@all" if etype is None else f"edges:{etype}"
        fps[key] = f"{int(cnt)}:{int(x)}"
    # part_of/has_company retirement S3: sector membership is projected
    # from the incidence store, so it must dirty the two registry units
    # (and the @all substrate) from ITS source — a hyper-store change
    # leaves graph_edges untouched, and the CTAS above would otherwise
    # see a frozen (now always-empty) count.
    # part_of/has_company retirement S3 and co_mentioned_in retirement S5:
    # projected units fingerprint from their hyper source (see
    # _hyper_family_fingerprint); @all follows the substrate they feed.
    sec_fp = _hyper_family_fingerprint(con, "sector")
    if sec_fp is not None:
        fps["edges:part_of"] = sec_fp
        fps["edges:has_company"] = sec_fp
        fps["edges:@all"] = f"{fps.get('edges:@all', '0:0')}|{sec_fp}"
    com_fp = _hyper_family_fingerprint(con, "edition")
    if com_fp is not None:
        fps["edges:co_mentioned_in"] = com_fp
        fps["edges:@all"] = f"{fps.get('edges:@all', '0:0')}|{com_fp}"
    fps["vertices"] = _vertices_fingerprint(con)
    fps["hyper"] = _hyper_fingerprint(con)
    fps["embeddings"] = _embeddings_fingerprint(con)
    fps["note_embeddings"] = _note_embeddings_fingerprint(con)
    return fps


def _load_stored_fingerprints(con: duckdb.DuckDBPyConnection) -> dict[str, str] | None:
    """Stored ``fp:*`` keys from _build_meta, prefix-stripped.

    None when no fingerprints exist — a cache built before
    graph_rebuild_fast_path S1, or _build_meta absent. The caller falls back
    to a full build, which stamps fingerprints for next time (_mark_warm).
    """
    try:
        rows = con.execute(
            "SELECT key, value FROM _build_meta WHERE key LIKE ?",
            (f"{_FP_KEY_PREFIX}%",),
        ).fetchall()
    except duckdb.Error:
        return None
    if not rows:
        return None
    return {k[len(_FP_KEY_PREFIX) :]: v for k, v in rows}


def _stamp_fingerprints(con: duckdb.DuckDBPyConnection) -> None:
    """Compute + upsert the fp:* keys into _build_meta (best-effort).

    Called from the full-build path (_mark_warm) so the NEXT rebuild can
    patch instead of rebuilding. A failure here leaves no keys — the next
    rebuild falls back to a full build (conservative).
    """
    try:
        _upsert_fingerprints(con, _compute_input_fingerprints(con))
    except Exception:  # noqa: BLE001  # fingerprints are an optimisation; never fail a build
        print(
            "WARNING: input fingerprint stamping failed; next rebuild will be full",
            file=sys.stderr,
        )


def _patch_capable(duckdb_path: Path) -> bool:
    """Warm-schema check WITHOUT the generation/note-embed staleness arms.

    graph_rebuild_fast_path S1: the copy-then-patch lane must trigger
    exactly when the cache is schema-warm but STALE — which is where
    ``_is_warm`` returns False. The fingerprint diff subsumes generation
    and note-embed drift (note dims+model ride the note fingerprint);
    DuckDB version drift still forbids patching because ``hash()``
    stability is per version.
    """
    try:
        con = connect_with_lock_retry(lambda: ds.connect_shared(str(duckdb_path), read_only=True))
        try:
            r = con.execute("SELECT value FROM _build_meta WHERE key='schema_version'").fetchone()
            if r is None or r[0] != _SCHEMA_VERSION:
                return False
            return not _check_duckdb_version_drift(con)
        finally:
            con.close()
    except duckdb.Error:
        return False


def _drop_centrality_stamps(con: duckdb.DuckDBPyConnection) -> None:
    """Drop every v_centrality_* / structure stamp + the louvain meta key.

    The centrality_rebuild_contract on a patched edge set: absence ==
    compute on demand — a partial edge rebuild must never leave a stamp
    computed over the previous edge universe.
    """
    for t in _CENTRALITY_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {t}")
    ph = ",".join("?" for _ in STAMP_OWNED_META_KEYS)
    con.execute(
        f"DELETE FROM _build_meta WHERE key IN ({ph})",  # noqa: S608  # ?-clauses; STAMP_OWNED_META_KEYS is a schema constant (adjudicated cluster, S13)
        tuple(STAMP_OWNED_META_KEYS),
    )


def _upsert_fingerprints(
    con: duckdb.DuckDBPyConnection, fps: dict[str, str], prefix: str = _FP_KEY_PREFIX
) -> None:
    """Upsert (prefixed) fingerprint keys into _build_meta (S1 helper)."""
    for unit, fp in fps.items():
        con.execute(
            "INSERT OR REPLACE INTO _build_meta(key, value) VALUES (?, ?)",
            (prefix + unit, fp),
        )


def _patch_vertices(con: duckdb.DuckDBPyConnection) -> None:
    """Drop + rebuild v_node and its kind projections (S1 patch arm).

    Positional fallback: only reached when the stable-id registry is
    absent (pre-S2 cache, or the registry was dropped deliberately).
    The registry cannot survive this rebuild positionally — drop it so
    the caller's adoption step re-seeds it from the fresh v_node.
    """
    con.execute("DROP TABLE IF EXISTS v_id_registry")
    for t in (
        "v_node",
        "v_company",
        "v_sector",
        "v_super_sector",
        "v_sub_sector",
        "v_theme",
        "v_edition",
        "v_institution",
        "v_country",
        "v_exchange",
        "v_index",
    ):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    _materialise_v_nodes(con)


_ID_REGISTRY_META_KEY = "id_registry"  # build-meta stamp: "v1" when armed

#: The entity kinds v_node carries — shared by the CTAS in
#: _materialise_v_nodes, the vertices fingerprint, and the stable patch.
#: (Duplicated as SQL literals in those sites since DuckDB in-lists don't
#: parameterise; keep the three copies in sync.)
_V_NODE_KIND_FILTER_SQL = (
    "'company', 'sector', 'super_sector', 'sub_sector', 'theme', "
    "'edition', 'institution', 'country', 'exchange', 'index', 'person'"
)


def _id_registry_present(con: duckdb.DuckDBPyConnection) -> bool:
    """True when the stable-id registry table exists in this cache."""
    row = con.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='main' AND table_name='v_id_registry'"
    ).fetchone()
    return row is not None


def _adopt_id_registry(con: duckdb.DuckDBPyConnection) -> None:
    """Seed/replace the registry from the CURRENT v_node (S2 arm).

    Called after every full build (ids are the fresh positional ones —
    internally consistent by construction) and after a positional patch
    (adoption: the positional result becomes the stable baseline, so
    the NEXT patch is incremental). The ``id_registry`` build-meta key
    rides along for observability; TABLE PRESENCE is the gate.
    """
    con.execute("DROP TABLE IF EXISTS v_id_registry")
    con.execute("CREATE TABLE v_id_registry AS SELECT id, name, kind FROM v_node")
    # a fresh build runs BEFORE the provenance stamp lane creates
    # _build_meta — ensure the table (idempotent) before the observability key
    con.execute(_BUILD_META_DDL)
    con.execute(
        "INSERT OR REPLACE INTO _build_meta(key, value) VALUES (?, 'v1')",
        (_ID_REGISTRY_META_KEY,),
    )


def _patch_vertices_stable(con: duckdb.DuckDBPyConnection) -> None:
    """Incremental vertex patch under the stable-id registry (S2 arm).

    The registry freezes each entity's v_node id across patches:
    inserts continue the id sequence (``max(id)+1..``, name-ordered —
    same ordering aesthetics as the CTAS), deletes retire their ids
    (holes are legal, never reused), and attribute-only changes rewrite
    the row in place with the SAME id. Projections rebuild wholesale
    (small filtered scans). Everything id-keyed — e_*/substrate,
    v_embeddings, the HNSW indexes, even the name-keyed centrality
    stamps — stays untouched: that is the win the ladder measured
    (scale_ladder_2026_12_11 §2.2: a +1-entity apply cost 14.3 s at T1
    / 42.1 s at 4× T1 under the positional closure; patch-only now).
    """
    current: dict[str, tuple] = {
        r[0]: r[1:]
        for r in con.execute(
            f"""
            SELECT e.name, e.entity_type, e.sector_classification,
                   mc.market_cap, e.ticker
            FROM fin.entities e
            LEFT JOIN (
                SELECT entity_name,
                       SUBSTR(MIN(tag), LENGTH('market_cap/') + 1) AS market_cap
                FROM fin.entity_tags
                WHERE tag LIKE 'market_cap/%'
                GROUP BY entity_name
            ) mc ON mc.entity_name = e.name
            WHERE e.entity_type IN ({_V_NODE_KIND_FILTER_SQL})
            """
        ).fetchall()
    }
    reg: dict[str, int] = {
        r[0]: r[1] for r in con.execute("SELECT name, id FROM v_id_registry").fetchall()
    }
    existing: dict[str, tuple] = {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT name, kind, sector_classification, market_cap, ticker FROM v_node"
        ).fetchall()
    }

    deleted = sorted(set(reg) - set(current))
    inserted = sorted(set(current) - set(reg))
    # attribute drift on survivors (incl. kind flips): rewrite the row
    # with the SAME registry id.
    changed = sorted(n for n in set(reg) & set(current) if current[n] != existing.get(n))
    if deleted:
        names = ",".join(ds.sql_lit(n) for n in deleted)
        con.execute(f"DELETE FROM v_node WHERE name IN ({names})")
        con.execute(f"DELETE FROM v_id_registry WHERE name IN ({names})")
    if changed:
        names = ",".join(ds.sql_lit(n) for n in changed)
        con.execute(f"DELETE FROM v_node WHERE name IN ({names})")
        con.execute(
            f"""
            INSERT INTO v_node
            SELECT r.id, s.name, s.entity_type AS kind,
                   s.sector_classification, s.market_cap, s.ticker
            FROM (
                SELECT e.name, e.entity_type, e.sector_classification,
                       mc.market_cap, e.ticker
                FROM fin.entities e
                LEFT JOIN (
                    SELECT entity_name,
                           SUBSTR(MIN(tag), LENGTH('market_cap/') + 1) AS market_cap
                    FROM fin.entity_tags
                    WHERE tag LIKE 'market_cap/%'
                    GROUP BY entity_name
                ) mc ON mc.entity_name = e.name
                WHERE e.entity_type IN ({_V_NODE_KIND_FILTER_SQL})
                  AND e.name IN ({names})
            ) s
            JOIN v_id_registry r ON r.name = s.name
            """
        )
    if inserted:
        names = ",".join(ds.sql_lit(n) for n in inserted)
        con.execute(
            f"""
            INSERT INTO v_node
            SELECT (SELECT COALESCE(MAX(id), 0) FROM v_node)
                       + row_number() OVER (ORDER BY e.entity_type, e.name),
                   e.name, e.entity_type AS kind,
                   e.sector_classification, mc.market_cap, e.ticker
            FROM fin.entities e
            LEFT JOIN (
                SELECT entity_name,
                       SUBSTR(MIN(tag), LENGTH('market_cap/') + 1) AS market_cap
                FROM fin.entity_tags
                WHERE tag LIKE 'market_cap/%'
                GROUP BY entity_name
            ) mc ON mc.entity_name = e.name
            WHERE e.entity_type IN ({_V_NODE_KIND_FILTER_SQL})
              AND e.name IN ({names})
            """
        )
    if inserted or changed:
        # registry sync: brand-new rows join the registry; a kind flip on
        # a changed row updates the informational kind column in place.
        con.execute(
            "INSERT INTO v_id_registry (id, name, kind) "
            "SELECT id, name, kind FROM v_node "
            "WHERE name NOT IN (SELECT name FROM v_id_registry)"
        )
        con.execute(
            "UPDATE v_id_registry SET kind = "
            "(SELECT v.kind FROM v_node v WHERE v.name = v_id_registry.name)"
        )
    _create_v_projections(con)


def _patch_edge_tables(
    con: duckdb.DuckDBPyConnection, edge_dirty: set[str], vertices_dirty: bool
) -> None:
    """Drop + rebuild the dirty edge tables and the walk substrate (S1 arm).

    ``vertices_dirty`` forces every table — but only on the
    POSITIONAL path (registry absent): v_node ids are ``row_number()``
    over entities there, so any entity change can shift ids everywhere.
    The stable-id path (scale_ladder S2) freezes ids via
    ``v_id_registry`` and never sets this flag; only genuinely dirty
    edge tables rebuild. Name-keyed centrality stamps survive either
    way; the caller's ``_drop_centrality_stamps`` handles edge-set
    changes.
    """
    _stage_edges(con)
    _resolve_edges(con)
    for etype, spec in EDGE_REGISTRY.items():
        if etype in edge_dirty or vertices_dirty:
            con.execute(f"DROP TABLE IF EXISTS {spec['table']}")
            _materialise_edge_table(con, etype, spec)
    for mixed_etype, mixed in _MIXED_EDGE_TABLES.items():
        if mixed_etype in edge_dirty or vertices_dirty:
            con.execute(f"DROP TABLE IF EXISTS {mixed['table']}")
            con.execute(mixed["ctas"])
    con.execute("DROP TABLE IF EXISTS e_dir")
    con.execute("DROP TABLE IF EXISTS e_all_und")
    _materialise_walk_substrate(con)


def _patch_dirty_inputs(con, dirty: set[str], edge_dirty: set[str]) -> bool:
    """Drop-and-recreate every table whose input fingerprint changed.

    ``edge_force_all`` (returned) is True when a vertices change must
    still drag every edge/substrate/embedding arm along (pre-S2 caches).
    """
    vertices_dirty = "vertices" in dirty
    any_edge_dirty = bool(edge_dirty)
    # scale_ladder S2 (2026-12-11): with the stable-id registry, a
    # vertices change patches v_node in place (ids frozen — inserts
    # continue the sequence, deletes retire) and no longer forces the
    # edge/substrate/embedding/HNSW/centrality arms. The positional
    # closure below is the registry-absent fallback (pre-S2 caches),
    # and adoption runs at the end of it so the NEXT patch is stable.
    stable_ids = _id_registry_present(con)
    edge_force_all = vertices_dirty and not stable_ids
    if vertices_dirty and stable_ids:
        _patch_vertices_stable(con)
    elif vertices_dirty:
        _patch_vertices(con)
        _adopt_id_registry(con)
    if any_edge_dirty or edge_force_all:
        _patch_edge_tables(con, edge_dirty, edge_force_all)
    if "hyper" in dirty:
        con.execute("DROP TABLE IF EXISTS h_edge")
        con.execute("DROP TABLE IF EXISTS h_incidence")
        _materialise_hyper(con)
    if "embeddings" in dirty or edge_force_all:
        con.execute("DROP TABLE IF EXISTS v_embeddings")
        _materialise_embeddings(con)
    if "note_embeddings" in dirty:
        con.execute("DROP TABLE IF EXISTS v_note_embeddings")
        _materialise_note_embeddings(con)
    return edge_force_all


def _patch_dirty_tables(tmp_duckdb_path: Path, db_path: Path) -> bool:
    """graph_rebuild_fast_path S1 core: patch a COPY of the warm cache.

    The caller has copied the live cache file to *tmp_duckdb_path*; this
    opens it read-write (a pid-tagged temp — never the live file), diffs
    per-input fingerprints against the stored ``fp:*`` keys, and
    drop-and-recreates ONLY the tables whose inputs changed. Returns True
    when the temp was patched (the caller swaps it in); False when the
    caller must fall back to a full build (no stored fingerprints, or any
    internal failure — the temp is discarded either way).

    Dependency closure: v_node ids are ``row_number()`` over entities, so
    ANY entity change can shift ids — vertices dirty forces every
    v_node-joined table (all edges, substrate, v_embeddings). The
    substrate follows any edge change by its own ``edges:@all``
    fingerprint. Any edge/vertex change drops the ``v_centrality_*``
    stamps (centrality_rebuild_contract: absence == compute on demand)
    and the stamp-owned ``louvain_modularity`` meta key.
    """
    from helpers.graph.onager import connect_kwargs

    kw = connect_kwargs()
    kw.setdefault("config", {}).update(ds.memory_cap_config()["config"])
    con = duckdb.connect(str(tmp_duckdb_path), **kw)
    try:
        _prep_graph_connection(con)
        _attach_sqlite(con, db_path, duckdb_path=tmp_duckdb_path)
        stored = _load_stored_fingerprints(con)
        if stored is None:
            return False
        fps = _compute_input_fingerprints(con)
        dirty = {u for u, fp in fps.items() if stored.get(u) != fp}
        edge_dirty = {u[len("edges:") :] for u in dirty if u.startswith("edges:")}
        any_edge_dirty = bool(edge_dirty)
        edge_force_all = _patch_dirty_inputs(con, dirty, edge_dirty)
        # S6b: HNSW recreation is the measured bulk of a noop patch
        # (~4.6-5.4 s DROP+CREATE over unchanged tables). Skip it when no
        # vector input changed AND both indexes are still present;
        # anything unexpected falls back to the idempotent recreation.
        # S2 narrows "vector input" further: a stable-id vertices change
        # leaves both vector tables bit-identical, so it no longer counts.
        vector_dirty = "embeddings" in dirty or "note_embeddings" in dirty or edge_force_all
        outcomes = None
        if vector_dirty or not _hnsw_indexes_present(con):
            outcomes = _create_hnsw_indexes(con)
        # index_and_read_path_reclaim S1: the record reads the catalog, so
        # an index this lane believed present still reads as lost.
        _stamp_hnsw_indexes(con, outcomes)
        if edge_force_all or any_edge_dirty:
            _drop_centrality_stamps(con)
        _mark_warm(con, db_path)
        _upsert_fingerprints(con, fps)
        return True
    except Exception:  # noqa: BLE001  # any patch failure falls back to the full build
        print(
            "WARNING: dirty-table patch failed; falling back to full rebuild",
            file=sys.stderr,
        )
        return False
    finally:
        con.close()


def _build_graph(
    con: duckdb.DuckDBPyConnection,
    *,
    stamp_centrality: bool = False,
    db_path: Path | str | None = None,
) -> None:
    """Materialise vertices + edges + declare the property graph.

    On a warm file this is skipped (see ``connect``). When called directly
    by ``rebuild=True``/``fresh=True`` paths, the caller has already
    dropped the old materialised tables (fresh) or will truncate them
    in-place (rebuild via DROP+CREATE).

    centrality_rebuild_contract (2026-09-22): data-only by default — the
    ten ``v_centrality_*`` tables are DROPPED, not re-stamped (the
    BFS-family stamp costs minutes at the 56k-edge scale while the data
    stages stay ~2s, and every implicit rebuild was paying it). A stamp
    belongs to exactly one edge set, so serving the previous
    generation's scores over new edges would be wrong; absence already
    means "compute on demand" for every reader
    (algorithms._cached_central_*). Stamping is the explicit
    :func:`stamp_centrality_cache` lane (``make stamp-centrality``);
    pass ``stamp_centrality=True`` for the old one-shot behaviour.
    """
    # rebuild=True path: drop existing materialised tables so CREATE
    # TABLE AS SELECT doesn't fail on the warm file. fresh=True path:
    # file was deleted so none of these exist; DROP IF EXISTS is a no-op.
    # graph_rebuild_fast_path S3: on the swap flow the temp file is empty,
    # so the whole pre-drop pass is pure planning overhead (~46 statements,
    # ~0.2 s of the fixed band) — skip it when the catalog is provably
    # empty. TEMP staging tables live in the temp schema, not 'main'.
    pre_existing = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name != '_build_meta'"
    ).fetchone()
    assert pre_existing is not None  # noqa: S101  # ty narrowing; COUNT aggregate always returns one row
    if pre_existing[0]:
        for spec in EDGE_REGISTRY.values():
            con.execute(f"DROP TABLE IF EXISTS {spec['table']}")
        # Bundle M4: also drop the hierarchy vertex projections + the
        # belongs_to edge table (declared outside EDGE_REGISTRY). D4 adds
        # v_theme (theme projection) + e_exposed_to (company -> theme edge),
        # also declared outside the registry for the same mixed-endpoint
        # reason.
        for t in _EXTRA_MATERIALIZED:
            con.execute(f"DROP TABLE IF EXISTS {t}")

    _materialise_vertices(con)
    # scale_ladder S2: every full build (rebuild=True in-place, fresh,
    # swap temp) re-seeds the stable-id registry from the fresh v_node —
    # ids are internally consistent by construction here, so adoption is
    # free and the NEXT patch runs incremental.
    _adopt_id_registry(con)
    _materialise_edges(con)
    _materialise_hyper(con)
    _materialise_note_embeddings(con)
    # index_and_read_path_reclaim S1: record what the catalog holds, right
    # after the (best-effort) creation — a skipped table leaves a reason.
    _stamp_hnsw_indexes(con, _create_hnsw_indexes(con))
    # centrality_rebuild_contract: last, on the fully materialised edge
    # set — but only on the explicit stamp lane. Data-only rebuilds
    # drop the stale stamp instead (see the docstring).
    for t in _CENTRALITY_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {t}")
    if stamp_centrality:
        _materialise_centrality_cache(con, db_path=db_path)
    # Phase E (duckpgq retirement): no property graph is declared any more —
    # the pattern queries are plain SQL JOINs over these materialised tables
    # and the algorithms run on onager.


def _resolve_duckdb_path(db_path: Path) -> Path:
    """Same resolution rule as connect(): production pair or sibling."""
    if db_path == DB_PATH:
        return DUCKDB_PATH
    return db_path.with_suffix(".duckdb")


import itertools  # noqa: E402  (module-level counter for swap temp uniqueness)

_SWAP_TMP_SEQ = itertools.count()


def _rebuild_via_swap(
    db_path: Path | str = DB_PATH,
    *,
    fresh: bool,
    stamp_centrality: bool = False,
    duckdb_path: Path | str | None = None,
) -> None:
    """Build the cache into a temp sibling, then atomically swap it in.

    Deadlock fix (2026-08-26, second instance): rebuilding IN PLACE needs
    an exclusive read-write open of the live file, which conflicts with
    every concurrent reader — observed live as POST /api/graph/refresh
    failing 500 against the RO-holding parallel advisory-gate steps (and
    vice versa). Building into ``<path>.rebuild-<pid>.tmp`` never touches
    the live file; ``os.replace`` swaps it in atomically. In-flight
    readers keep serving the old inode until they close (stale-by-one-
    rebuild is the documented refresh contract anyway).

    Two concurrent rebuilds each get their own pid-tagged temp and race
    only on the final rename — last writer wins, both files valid.
    Reentrant calls in ONE process (the stamp lane now swaps too, and a
    nested rebuild under it was observed in test) get a unique sequence
    tag on top of the pid — two same-pid temps would unlink each other
    mid-build.
    """
    import os

    duckdb_path = Path(duckdb_path) if duckdb_path else _resolve_duckdb_path(Path(db_path))
    ds.assert_not_served(duckdb_path)  # os.replace would swap the inode under a live server
    tmp = duckdb_path.with_name(
        f"{duckdb_path.name}.rebuild-{os.getpid()}-{next(_SWAP_TMP_SEQ)}.tmp"
    )
    tmp_wal = tmp.with_name(tmp.name + ".wal")
    # connect() sidecar lock for the TEMP path — pid-tagged, so this
    # process is its only ever user; unlink it or every swap-rebuild
    # leaves a `<db>.rebuild-<pid>.tmp.build.lock` orphan (nine sprayed
    # in memory/ by the Sep 3–4 gate runs). The MAIN `<db>.build.lock`
    # must persist (flock mutual exclusion depends on the inode).
    tmp_lock = tmp.with_name(tmp.name + ".build.lock")
    tmp.unlink(missing_ok=True)
    tmp_wal.unlink(missing_ok=True)
    tmp_lock.unlink(missing_ok=True)
    try:
        # graph_rebuild_fast_path S1: when the live cache is warm and
        # cleanly closed, COPY it to the temp and rebuild only the tables
        # whose input fingerprints changed (copy-then-patch). The live file
        # is never opened read-write — same invariant as the full build; the
        # patch happens entirely on the pid-tagged copy. Falls back to the
        # full build below when the copy/patch says so (no stored
        # fingerprints, live WAL present, any internal failure). The stamp
        # lane keeps the full build: stamping must refresh every
        # v_centrality_* table regardless of input dirt, and patch's
        # contract is to DROP them.
        patched = False
        if not fresh and not stamp_centrality:
            live_wal = Path(str(duckdb_path) + ".wal")
            if duckdb_path.exists() and not live_wal.exists() and _patch_capable(duckdb_path):
                import shutil

                try:
                    shutil.copyfile(duckdb_path, tmp)
                    patched = _patch_dirty_tables(tmp, Path(db_path))
                except OSError:
                    patched = False
            if not patched:
                tmp.unlink(missing_ok=True)
                tmp_wal.unlink(missing_ok=True)
        if not patched:
            c = connect(
                db_path=db_path,
                duckdb_path=tmp,
                rebuild=True,
                fresh=fresh,
                stamp_centrality=stamp_centrality,
            )
            c.close()
        # Clean close leaves no WAL behind; refuse to swap otherwise.
        if tmp_wal.exists():
            raise RuntimeError(f"rebuild temp not cleanly closed: {tmp_wal} still exists")
        # S3 (duckdb_transient_lock_retry): the swap instant takes the live
        # file's io.lock, so a stamp holding LOCK_EX across its window
        # cannot be orphaned mid-write by this rename. The temp-side
        # build.lock taken above is pid-tagged (never contended), so this
        # nesting cannot form the io.lock -> build.lock / build.lock ->
        # io.lock ABBA cycle with the stamp window.
        with io_lock(duckdb_path, exclusive=True):
            os.replace(tmp, duckdb_path)
    finally:
        tmp.unlink(missing_ok=True)
        tmp_wal.unlink(missing_ok=True)
        tmp_lock.unlink(missing_ok=True)


def _announce_destructive_op(
    action: str, target: Path | str, consequence: str, cost: str, undo: str
) -> None:
    """Cost-and-consequence preamble for destructive lanes (unskippable —
    it lives in the lane function, not the CLI wrapper, so no caller
    bypasses it). Informative, never blocking: these lanes are already
    explicit (dedicated commands/targets); the preamble cures the
    wrong-terminal class without breaking automation. Tests assert its
    presence, never its absence (stderr noise is fine)."""
    print(
        f"destructive op: {action} -> {target} | {consequence} | cost: {cost} | undo: {undo}",
        file=sys.stderr,
        flush=True,
    )


def rebuild(
    db_path: Path | str = DB_PATH,
    *,
    stamp_centrality: bool = False,
    duckdb_path: Path | str | None = None,
) -> None:
    """Rebuild materialised tables (drop + recreate + redeclare).

    Use after any SQLite-side change to ``entities`` or ``graph_edges``
    (``parse_newsletter --apply``, ``derive-relations``, stub batches).
    Idempotent.

    Since 2026-08-26 the build happens in a pid-tagged temp file swapped
    in atomically (see :func:`_rebuild_via_swap`) — a rebuild no longer
    requires an exclusive lock on the live cache, so it cannot deadlock
    against concurrent read-only holders (app server, parallel gate
    steps).

    Data-only since centrality_rebuild_contract (2026-09-22): the
    ``v_centrality_*`` tables are dropped, not re-stamped (stale scores
    over a new edge set would be wrong; readers fall back to live
    compute).     Re-stamp explicitly with :func:`stamp_centrality_cache`
    / ``make stamp-centrality``, or pass ``stamp_centrality=True`` for
    the old one-shot behaviour.

    Test fixtures may set ``GRAPH_REBUILD=skip`` (new_areas_sweep S6a,
    2026-12-11) to make this a no-op that still clears the in-process
    query cache — newsletter apply-tests assert SQLite-side effects and
    don't need the shared xdist cache rebuilt on every apply.
    """
    if os.environ.get("GRAPH_REBUILD", "").strip().lower() == "skip":
        print("GRAPH_REBUILD=skip: graph cache rebuild skipped", file=sys.stderr)
        # Still drop stale cached results so the next query re-reads
        # whatever the apply changed.
        clear_graph_cache()
        return
    _announce_destructive_op(
        "rebuild materialised tables",
        duckdb_path if duckdb_path else _resolve_duckdb_path(Path(db_path)),
        "drops + recreates e_*/v_* tables; v_centrality_* dropped, not re-stamped",
        "~2-3 s data-only",
        "re-derivable (SQLite source of truth untouched); re-stamp for centrality",
    )
    # Drop stale cached results so the next query re-reads post-rebuild.
    clear_graph_cache()
    _rebuild_via_swap(
        db_path, fresh=False, stamp_centrality=stamp_centrality, duckdb_path=duckdb_path
    )


def fresh_rebuild(
    db_path: Path | str = DB_PATH,
    *,
    stamp_centrality: bool = False,
    duckdb_path: Path | str | None = None,
) -> None:
    """Drop the ``.duckdb`` file entirely and rebuild from scratch.

    Use after DuckDB/Onager version bumps, materialisation-schema
    changes (bump ``_SCHEMA_VERSION``), or to recover from corruption.
    Idempotent. Same atomic temp-swap strategy as :func:`rebuild`, and
    the same data-only default (see :func:`rebuild`).
    """
    _announce_destructive_op(
        "fresh rebuild (delete + recreate the .duckdb file)",
        duckdb_path if duckdb_path else _resolve_duckdb_path(Path(db_path)),
        "live cache file replaced; v_centrality_* dropped, not re-stamped",
        "~2-3 s data-only",
        "re-derivable (SQLite source of truth untouched); re-stamp for centrality",
    )
    clear_graph_cache()
    _rebuild_via_swap(
        db_path, fresh=True, stamp_centrality=stamp_centrality, duckdb_path=duckdb_path
    )


def stamp_centrality_cache(
    db_path: Path | str = DB_PATH,
    duckdb_path: Path | str | None = None,
) -> None:
    """(Re-)stamp the ``v_centrality_*`` tables on the graph cache.

    Lane-served metrics (ROUTING: closeness/harmonic → scipy bridge,
    betweenness → L1b fold) are SKIPPED — and any stale table from an
    older stamp is dropped: their served universe comes from the lanes,
    and stamping the Onager scale would fork values while costing the
    whole minutes-scale share of this job (~400 s of 5-6 min). The
    other seven stamp natively fast. Reverting a ROUTING value resumes
    its stamp with no other change.

    centrality_rebuild_contract: the explicit stamp lane. ``rebuild()``
    is data-only and drops the previous stamp, so this is how the
    tables come back — ``make stamp-centrality`` (wired into ``make
    maint``) or ``python3 helpers/graph/query.py stamp-centrality``.

    A cold cache is built first (data-only), then stamped: one call
    fully warms the cache — implemented as a FULL swap rebuild with the
    stamp inside the build (contention-window minimization S2): the
    Onager compute runs on a pid-tagged temp sibling and the live file's
    only lock moment is the os.replace instant; in-flight readers keep
    serving the old tables until they close (stale-by-one-stamp, the
    documented refresh contract).
    """
    _announce_destructive_op(
        "re-stamp centrality tables",
        db_path,
        "drops + restamps seven Onager-native v_centrality_* tables plus the "
        "three S6 all-universe tables (lane-served skipped per ROUTING)",
        "tens of seconds post-S6 (27.5 s measured 2026-09-26; was minutes pre-diet)",
        "idempotent re-stamp; pre-stamp state unrecoverable (stamps are cache, not source)",
    )
    _announce_destructive_op(
        "re-stamp centrality tables",
        db_path,
        "drops + restamps seven Onager-native v_centrality_* tables plus the "
        "three S6 all-universe tables (lane-served skipped per ROUTING)",
        "tens of seconds post-S6 (27.5 s measured 2026-09-26; was minutes pre-diet)",
        "idempotent re-stamp; pre-stamp state unrecoverable (stamps are cache, not source)",
    )
    # contention-window minimization S2 (database_contention_window_
    # minimization.md): the stamp goes through the swap pattern — the FULL
    # rebuild + stamp happens on a pid-tagged TEMP sibling and os.replace
    # swaps it in. The live file is never opened read-write, so its only
    # lock moment is the swap instant (io.lock EX inside _rebuild_via_swap);
    # the 27.5 s Onager compute locks nothing but our private copy, and
    # in-flight readers keep serving the old stamp until they close
    # (stale-by-one, the documented refresh contract). The old orphaned-
    # inode race (2026-09-23: swap mid-stamp killed the tables) is
    # structurally gone: we never write the live file, and concurrent
    # swaps are last-writer-wins on valid files.
    if duckdb_path is not None and Path(duckdb_path) != _resolve_duckdb_path(Path(db_path)):
        raise ValueError(
            f"stamp_centrality_cache: duckdb_path {duckdb_path} does not match "
            f"the sibling resolution of {db_path} — the swap lane stamps the "
            "resolved pair only"
        )
    _rebuild_via_swap(db_path, fresh=True, stamp_centrality=True)
    clear_graph_cache()  # in-process query results keyed by the prior generation


def update_extensions() -> list[tuple[str, str]]:
    """Check installed DuckDB extensions against their source repo and update.

    Returns a list of ``(extension_name, new_version)`` tuples for the
    extensions that were updated. Network-dependent — may take several
    seconds. Run periodically (weekly is sufficient) via
    ``make update-extensions``. DuckDB recommends a process restart after
    updating; that happens naturally for us since every ``connect()`` is
    a fresh process.

    Not called by ``connect()`` — the ~5s network round-trip would
    dominate warm-connect cost (see §18).
    """
    from helpers.core.duckdb_shared import memory_cap_config

    con = duckdb.connect(**memory_cap_config())
    try:
        # DuckDB exposes installed extensions via duckdb_extensions().
        before = {
            r[1]: r[4]
            for r in con.execute("SELECT * FROM duckdb_extensions() WHERE installed").fetchall()
        }
        con.execute("UPDATE EXTENSIONS;")
        after = {
            r[1]: r[4]
            for r in con.execute("SELECT * FROM duckdb_extensions() WHERE installed").fetchall()
        }
        changed = [
            (name, after[name]) for name in after if name in before and before[name] != after[name]
        ]
        return changed
    finally:
        con.close()


def _materialise_vertices(con: duckdb.DuckDBPyConnection) -> None:
    """Materialise the vertex layer: v_node + projections + v_embeddings.

    Thin orchestrator over :func:`_materialise_v_nodes` (split out for the
    graph_rebuild_fast_path S1 patch lane, which rebuilds vertices and
    embeddings on independent input fingerprints) and
    :func:`_materialise_embeddings`.
    """
    _materialise_v_nodes(con)
    _materialise_embeddings(con)


def _materialise_v_nodes(con: duckdb.DuckDBPyConnection) -> None:
    """Create a single vertex table with globally-unique contiguous IDs.

    duckpgq v1.5 silently merges vertex-table IDs across tables when more
    than one VERTEX TABLE is declared — the CSR builder treats the union of
    all vertex IDs as a single pool, so `v_company.id=3` and `v_sector.id=3`
    become the same vertex and weakly_connected_component returns bogus
    component counts (3 super-components where 42 are expected). See
    the retired-duckpgq archive proposal for the full bug history.

    The fix is to use ONE vertex table (`v_node`) containing both companies
    and sectors, with `row_number() OVER ()` producing globally-unique
    contiguous IDs. The `kind` column ('company' | 'sector') preserves the
    label information for WHERE filters and presentation.

    For backwards compatibility with existing MATCH queries that referenced
    `:Company` and `:Sector` labels, we also create `v_company` and `v_sector`
    as **filtered projections** of `v_node`. These projections share the same
    `id` column so edge-table JOINs against either work identically.
    However, only `v_node` is declared as a VERTEX TABLE in the property
    graph — the projections are NOT separate labels.
    """
    con.execute(
        """
        CREATE TABLE v_node AS
        SELECT row_number() OVER (ORDER BY e.entity_type, e.name) AS id,
               e.name,
               e.entity_type AS kind,
               e.sector_classification,
               -- Bundle C2: market_cap is sourced from entity_tags (the
               -- market_cap/* tag is the source of truth; the entities
               -- column was dropped). SUBSTR strips the 'market_cap/' prefix
               -- so the value still reads 'large_cap' etc., matching what
               -- every c.market_cap consumer (sector_members,
               -- sector_members_with_market_cap) expects.
               --
               -- Bundle C2 fix (2026-07-28): the market_cap/* tag is the
               -- source of truth (the entities column was dropped). MIN(tag)
               -- is the deterministic tie-break: a company with MULTIPLE
               -- conflicting market_cap/* tags (a data error — 41 companies,
               -- e.g. Alkem Labs has both large_cap and mid_cap) picks the
               -- alphabetically-first (most-optimistic) tier and stays
               -- 1-row-per-entity (no fan-out). The right fix is to de-
               -- duplicate the tags at the source; this CTAS just guarantees
               -- the vertex table stays exactly one row per entity.
               --
               -- scaling_next_walls Wall-1 S1 (2026-11-02): rewritten from a
               -- correlated subselect to a grouped LEFT JOIN. The pre-
               -- aggregated mc subquery computes MIN(tag) ONCE over all
               -- market_cap/* tags (GROUP BY entity_name) instead of once
               -- per entity row; an entity with no market_cap/* tag still
               -- gets NULL (no fan-out, 1-row-per-entity intact).
               mc.market_cap,
               e.ticker
        FROM fin.entities e
        LEFT JOIN (
            SELECT entity_name,
                   SUBSTR(MIN(tag), LENGTH('market_cap/') + 1) AS market_cap
            FROM fin.entity_tags
            WHERE tag LIKE 'market_cap/%'
            GROUP BY entity_name
        ) mc ON mc.entity_name = e.name
        WHERE e.entity_type IN ('company', 'sector', 'super_sector',
                                'sub_sector', 'theme', 'edition',
                                'institution', 'country', 'exchange', 'index',
                                'person')
        """
    )
    _create_v_projections(con)


def _create_v_projections(con: duckdb.DuckDBPyConnection) -> None:
    """(Re)create the filtered kind projections of ``v_node``.

    Single source for the full build (:func:`_materialise_v_nodes`) and
    the stable-id vertex patch (:func:`_patch_vertices_stable` — small
    filtered scans, safe to rebuild wholesale). All share v_node's id
    space, so edge-table JOINs resolve consistently in both paths.
    """
    # Filtered projections used by edge-table JOINs (resolve by name → id).
    # Both share v_node's id space, so no collision is possible.
    # Self-sufficient drops: the stable-id patch calls this with the
    # projections still in place; on fresh files the drops are no-ops.
    for proj in (
        "v_company",
        "v_sector",
        "v_super_sector",
        "v_sub_sector",
        "v_theme",
        "v_edition",
        "v_institution",
        "v_country",
        "v_exchange",
        "v_index",
    ):
        con.execute(f"DROP TABLE IF EXISTS {proj}")
    con.execute(
        "CREATE TABLE v_company AS "
        "SELECT id, name, sector_classification, market_cap, ticker "
        "FROM v_node WHERE kind='company'"
    )
    con.execute("CREATE TABLE v_sector AS SELECT id, name FROM v_node WHERE kind='sector'")
    # Bundle M4: super_sector / sub_sector projections. Used by the
    # e_belongs_to CTAS and the hierarchy query helpers (super_sector_of,
    # sub_sectors_of). Sectors, super-sectors, and sub-sectors all share
    # v_node's id space, so a belongs_to edge resolves to consistent ids.
    con.execute(
        "CREATE TABLE v_super_sector AS SELECT id, name FROM v_node WHERE kind='super_sector'"
    )
    con.execute("CREATE TABLE v_sub_sector AS SELECT id, name FROM v_node WHERE kind='sub_sector'")
    # D4: theme projection. Cross-sector dimension nodes (China+1, PLI, ...).
    # Endpoint of the exposed_to edge (company -> theme); mixed kind-pair, so
    # like belongs_to it gets a dedicated CTAS rather than the binary
    # EDGE_REGISTRY loop (which only resolves company<->sector).
    con.execute("CREATE TABLE v_theme AS SELECT id, name FROM v_node WHERE kind='theme'")
    # okf_activation P: edition projection. Newsletter-edition nodes (name =
    # note stem) are the target of cited_in (company/sector -> edition).
    # Out-of-registry like v_theme for the same mixed-endpoint reason.
    con.execute("CREATE TABLE v_edition AS SELECT id, name FROM v_node WHERE kind='edition'")
    # Relations 2.0 E5: institution projection — endpoint of invested_in
    # (institution → company). Out-of-registry size is trivial (dozens of US
    # holders), but keeping a dedicated projection mirrors the v_theme/v_edition
    # pattern and lets the generic EDGE_REGISTRY loop JOIN on v_institution.
    con.execute(
        "CREATE TABLE v_institution AS SELECT id, name FROM v_node WHERE kind='institution'"
    )
    # Country layer C1: country projection — endpoint of home_country
    # (company -> country, ticker-derived). Out-of-registry like
    # v_theme/v_edition for the same mixed-endpoint reason.
    con.execute("CREATE TABLE v_country AS SELECT id, name FROM v_node WHERE kind='country'")
    # Listing venue (C1 rework 2026-12-04): endpoint of listed_in
    # (company -> exchange, ticker-derived).
    con.execute("CREATE TABLE v_exchange AS SELECT id, name FROM v_node WHERE kind='exchange'")
    # Index-membership fill S3: index projection — endpoint of
    # listed_on_index (company -> index, NSE constituent-derived).
    # Out-of-registry like v_country for the same mixed-endpoint reason.
    con.execute("CREATE TABLE v_index AS SELECT id, name FROM v_node WHERE kind='index'")


def _fin_sqlite_path(con: duckdb.DuckDBPyConnection) -> str | None:
    """File path of the ``fin`` sqlite ATTACH, or None when unresolvable."""
    try:
        row = con.execute(
            "SELECT path FROM duckdb_databases() WHERE database_name = 'fin'"
        ).fetchone()
        p = row[0] if row else None
        return p or None
    except Exception:  # noqa: S110  # best-effort; caller falls back
        return None


def _duckdb_path_of(con: duckdb.DuckDBPyConnection) -> Path:
    """File path of the graph cache backing ``con`` (main database)."""
    try:
        row = con.execute(
            "SELECT path FROM duckdb_databases() WHERE database_name = current_database()"
        ).fetchone()
        if row and row[0]:
            return Path(row[0])
    except Exception:  # noqa: S110  # best-effort; caller falls back
        pass
    return DUCKDB_PATH


def _read_fin_embeddings(
    con: duckdb.DuckDBPyConnection, table: str, key_cols: str
) -> tuple[list[tuple], int]:
    """Read ``(key..., embedding_blob)`` rows from the fin-attached sqlite file.

    BLOB columns pass through (f32 binary); TEXT JSON rows are packed via
    the tolerant codec (embedding_blob_migration S2/S3). Returns
    ``(rows, dims)`` with ``dims == 0`` when nothing readable — the
    caller falls back to the legacy CAST path or an empty typed table.
    """
    import sqlite3 as _sqlite3

    from helpers.core.vec_codec import dims_from_blob, load_vec, pack_f32

    path = _fin_sqlite_path(con)
    if not path:
        return [], 0
    out: list[tuple] = []
    dims = 0
    try:
        scon = _sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            cur = scon.execute(
                f"SELECT {key_cols}, embedding FROM {table} "  # noqa: S608  # table/key_cols are call-site constants (adjudicated cluster, S13)
                "WHERE embedding IS NOT NULL AND embedding != ''"
            )
            for row in cur:
                emb = row[-1]
                if isinstance(emb, (bytes, bytearray)):
                    blob, d = bytes(emb), dims_from_blob(emb)
                else:
                    vec = load_vec(emb)
                    if not vec:
                        continue
                    blob, d = pack_f32(vec), len(vec)
                if d == 0:
                    continue
                if dims == 0:
                    dims = d
                elif d != dims:
                    continue
                out.append((*row[:-1], blob))
        finally:
            scon.close()
    except Exception:  # noqa: S110  # unreadable source -> caller's fallback
        return [], 0
    return out, dims


def _read_fin_embeddings_duck(
    con: duckdb.DuckDBPyConnection, table: str, key_cols: str
) -> tuple[list[tuple], int]:
    """S6 cutover companion to :func:`_read_fin_embeddings`: the fin
    attach is a DuckDB catalog (the canonical store, possibly wire-served)
    — there is no sqlite file to open side-band, so rows are read through
    the cache connection itself. BLOB columns pass through (f32 binary);
    TEXT JSON rows are packed via the tolerant codec. Same contract:
    ``(rows, dims)`` with ``dims == 0`` when nothing readable."""
    from helpers.core.vec_codec import dims_from_blob, load_vec, pack_f32

    out: list[tuple] = []
    dims = 0
    try:
        cur = con.execute(
            f"SELECT {key_cols}, embedding FROM fin.{table} "  # noqa: S608  # table/key_cols are call-site constants (same adjudication as _read_fin_embeddings)
            "WHERE embedding IS NOT NULL"
        )
        for row in cur.fetchall():
            emb = row[-1]
            if isinstance(emb, (bytes, bytearray)):
                blob, d = bytes(emb), dims_from_blob(emb)
            elif emb is None:
                continue
            else:
                vec = load_vec(emb)
                if not vec:
                    continue
                blob, d = pack_f32(vec), len(vec)
            if d == 0:
                continue
            if dims == 0:
                dims = d
            elif d != dims:
                continue
            out.append((*row[:-1], blob))
    except Exception:  # noqa: S110  # unreadable source -> caller's fallback
        return [], 0
    return out, dims


def _arrow_embedding_table(rows: list[tuple], dims: int, names: list[str]):
    """Build a pyarrow table: ``names`` columns + fixed-size f32 ``emb``."""
    import numpy as _np
    import pyarrow as _pa

    flat = _np.frombuffer(b"".join(r[-1] for r in rows), dtype=_np.float32)
    emb = _pa.FixedSizeListArray.from_arrays(_pa.array(flat), dims)
    cols = {name: _pa.array([r[i] for r in rows]) for i, name in enumerate(names)}
    return _pa.table({**cols, "emb": emb})


def _materialise_embeddings(con: duckdb.DuckDBPyConnection) -> None:
    """Project company embeddings from SQLite into DuckDB.

    If ``fin.company_embeddings`` exists in the SQLite source (populated by
    ``helpers/graph/embeddings.py``), materialises it as a DuckDB table
    joined to ``v_node.id``. The ``embedding`` column is ``FLOAT[]`` — the
    type required by DuckDB VSS scalar functions (``array_cosine_similarity``,
    ``array_negative_inner_product``, ``array_distance``).

    If the SQLite table does not exist, creates an empty DuckDB table with
    the matching schema so ``semantic_neighbors()`` returns empty results
    instead of raising. This lets the module load cleanly on databases that
    haven't been embedded yet.

    HNSW index acceleration (``CREATE INDEX ... USING HNSW``) is not
    applied here — the vss extension's index-scan macros are broken on
    vss b833341/duckdb 1.5.4. Scalar functions are used instead; at ~1k
    companies the brute-force scan is ~3ms. If the macros are fixed in a
    future version, the index can be added to this function.
    """
    try:
        # S6 cutover: engine-agnostic table probe over the fin catalog —
        # a DuckDB fin (canonical store or wire-served) has no
        # sqlite_master, so the old unqualified-sqlite_master probe
        # raised and misrouted the BLOB path into the legacy CAST
        # (BLOB -> FLOAT[] is unimplemented). Same shape as
        # _materialise_hyper's catalog probe.
        r = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_catalog = 'fin' AND table_name = 'company_embeddings'"
        ).fetchone()
        table_exists = r is not None and r[0] > 0
    except Exception:
        table_exists = False
    # Engine of the fin attach: duckdb_tables() lists only DuckDB
    # catalogs — a sqlite-scanner fin never appears there.
    fin_is_duck = False
    if table_exists:
        fr = con.execute(
            "SELECT COUNT(*) FROM duckdb_tables() "
            "WHERE database_name = 'fin' AND table_name = 'company_embeddings'"
        ).fetchone()
        fin_is_duck = fr is not None and fr[0] > 0

    if table_exists:
        # embedding_blob_migration S3: embeddings are f32 BLOBs (legacy
        # TEXT JSON tolerated) — the in-SQL CAST path cannot parse binary,
        # so rows are read Python-side and projected via a registered
        # arrow table (zero-copy f32). The sqlite fin is read side-band
        # from its file; a DuckDB fin (canonical store, possibly
        # wire-served) is read through the cache connection itself.
        if fin_is_duck:
            _rows, _dims = _read_fin_embeddings_duck(con, "company_embeddings", "company_name")
        else:
            _rows, _dims = _read_fin_embeddings(con, "company_embeddings", "company_name")
        if _rows:
            # duckdb 2.0: register() rejects a connection whose pending result
            # was not fully exhausted (fetchone no longer clears it — 1.x did).
            con.execute("SELECT 1").fetchall()  # duckdb2-drain
            con.register("_co_emb_src", _arrow_embedding_table(_rows, _dims, ["company_name"]))
            con.execute(
                """
                CREATE TABLE v_embeddings AS
                SELECT s.company_name,
                       v.id,
                       s.emb AS embedding
                FROM _co_emb_src s
                JOIN v_node v ON v.name = s.company_name
                """
            )
            con.unregister("_co_emb_src")
        elif fin_is_duck:
            # DuckDB fin with an unreadable/empty embedding set: no legacy
            # TEXT fallback exists (the CAST path assumed a sqlite TEXT
            # column) — create the empty typed table so semantic_neighbors
            # returns empty instead of raising.
            con.execute(
                """
                CREATE TABLE v_embeddings (
                    company_name VARCHAR,
                    id BIGINT,
                    embedding FLOAT[]
                )
                """
            )
        else:
            con.execute(
                "SET sqlite_all_varchar=true"
            )  # legacy TEXT fallback (unmigrated DB, unreadable attach)
            con.execute(
                """
                CREATE TABLE v_embeddings AS
                SELECT ve.company_name,
                       v.id,
                       CAST(ve.embedding AS FLOAT[]) AS embedding
                FROM fin.company_embeddings ve
                JOIN v_node v ON v.name = ve.company_name
                """
            )
    else:
        con.execute(
            """
            CREATE TABLE v_embeddings (
                company_name VARCHAR,
                id BIGINT,
                embedding FLOAT[]
            )
            """
        )


def _materialise_hyper(con: duckdb.DuckDBPyConnection) -> None:
    """Materialise the hypergraph incidence star store (D4, hgx_first_scaling).

    ``h_edge`` / ``h_incidence`` mirror ``fin.hyper_edges`` /
    ``fin.hyper_incidences`` — the source the HGX compute lanes and the
    SQL-over-incidence consumers (stats structure section, co-membership
    suggestions) read. Incidence-shaped by design: cost scales with
    |incidences| (~6k rows), never with node pairs — the dyadic n^2 wall
    (live_inv_longest_chains #240) stays out of these paths.

    Degrades cleanly when the star store is absent (pristine clone):
    stale h_* tables are dropped and nothing is created, matching the
    W1 never-block posture of the HGX lanes.
    """
    row = con.execute(
        """
        SELECT COUNT(*) FROM information_schema.tables
        WHERE table_catalog = 'fin'
          AND table_name IN ('hyper_edges', 'hyper_incidences')
        """
    ).fetchone()
    if not row or row[0] != 2:
        con.execute("DROP TABLE IF EXISTS h_edge")
        con.execute("DROP TABLE IF EXISTS h_incidence")
        return
    con.execute(
        """
        CREATE TABLE h_edge AS
        SELECT id, edge_type, label, weight, valid_from, valid_to, source_ref
        FROM fin.hyper_edges
        """
    )
    con.execute(
        """
        CREATE TABLE h_incidence AS
        SELECT edge_id, entity_name, weight, direction, role,
               valid_from, valid_to
        FROM fin.hyper_incidences
        """
    )


def _read_sidecar_note_embeddings(sidecar: Path) -> tuple[list[tuple], int]:
    """Read ``(file_path, doc_type, title, embedding_blob)`` from the sidecar.

    S3 (note_search carve-out): mirrors ``_read_fin_embeddings``'s
    ``(rows, dims)`` contract for the note index now living in the
    DuckDB sidecar. The sidecar stores f32 BLOBs (same codec as the
    legacy sqlite column), so the blob path applies; returns
    ``([], 0)`` on any unreadable state — callers fall back to the
    legacy path or an empty typed table.
    """
    from helpers.core.duckdb_shared import memory_cap_config
    from helpers.core.vec_codec import dims_from_blob, load_vec, pack_f32

    out: list[tuple] = []
    dims = 0
    try:
        scon = duckdb.connect(str(sidecar), read_only=True, **memory_cap_config())
        try:
            cur = scon.execute(
                "SELECT file_path, doc_type, title, embedding FROM note_search "
                "WHERE embedding IS NOT NULL AND embedding != ''"
            )
            for row in cur.fetchall():
                emb = row[-1]
                if isinstance(emb, (bytes, bytearray)):
                    blob, d = bytes(emb), dims_from_blob(emb)
                else:
                    vec = load_vec(emb)
                    if not vec:
                        continue
                    blob, d = pack_f32(vec), len(vec)
                if d == 0:
                    continue
                if dims == 0:
                    dims = d
                elif d != dims:
                    continue
                out.append((*row[:-1], blob))
        finally:
            scon.close()
    except Exception as _exc:  # noqa: S110  # unreadable source -> caller's fallback
        return [], 0
    return out, dims


def _materialise_note_embeddings(con: duckdb.DuckDBPyConnection) -> int:
    """Project the note_search FTS index's embedding column into DuckDB.

    sql_capability_unlocks A1: ``v_note_embeddings`` is the whole-corpus
    vector table (one row per embedded findata doc) that backs
    similar_notes / notes_like_entity / edition_companies /
    near_duplicate_notes. Source is ``fin.note_search`` — an FTS5 virtual
    table, so the DuckDB scanner reads its shadow content table; the
    bridge needs ``sqlite_all_varchar=true`` issued at THIS site (the
    build calls this function directly — the SET inside
    _materialise_embeddings may not have run yet; the SET itself is
    idempotent and connection-wide).

    Dims are probed on one stored row filtered the same way the CTAS
    filters (``IS NOT NULL AND != ''`` — the stored_embed_dims()
    discipline; unparsable JSON counts as absent, via json_array_length
    returning NULL). Zero probeable rows (fresh DB, unembedded index)
    falls back to an empty typed table so wrappers degrade to ``[]``
    instead of raising (mirrors _materialise_embeddings' fallback).

    Returns the resolved dims (0 = empty/unembedded) — _mark_warm stamps
    it into _build_meta as ``note_embed_dims`` for the warm-path drift
    check in _is_warm.
    """
    # S2 cleanup: use the shared engine-agnostic probe (helpers.core.db_engine.table_exists)
    # instead of a raw sqlite_master SELECT that only resolves on SQLite and relies
    # on the try/except to degrade on DuckDB. True when a base table named
    # note_search is attached to this connection: catalog="fin" pins the
    # ATTACHed sqlite source — the default current-catalog scoping
    # (range_4b6f5091_review_remediation S3) would report False here, since
    # note_search lives only on the fin side (the reader below is
    # _read_fin_embeddings, same attach).
    from helpers.core.db_engine import table_exists as _table_exists

    table_exists = _table_exists(con, "note_search", kind="table", catalog="fin")

    dims = 0
    rows: list[tuple[str, str | None, str | None, bytes]] = []
    # S3 (note_search carve-out): sidecar first when present; the legacy
    # sqlite FTS5 ATTACH read is the fallback (tests, unmigrated DBs).
    sidecar = _note_sidecar_path(_duckdb_path_of(con))
    if sidecar is not None:
        rows, dims = _read_sidecar_note_embeddings(sidecar)
    elif table_exists:
        # embedding_blob_migration S3: Python-side read of f32 BLOBs (TEXT
        # tolerated) + arrow projection; the in-SQL CAST cannot parse
        # binary, and this path also skips parsing 140 MB of JSON text
        # per rebuild — the arrow table moves ~25 MB of f32 instead.
        rows, dims = _read_fin_embeddings(con, "note_search", "file_path, doc_type, title")

    if rows:
        con.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
        con.register(
            "_note_emb_src",
            _arrow_embedding_table(rows, dims, ["file_path", "doc_type", "title"]),
        )
        con.execute(
            """
            CREATE TABLE v_note_embeddings AS
            SELECT file_path, doc_type, title, emb
            FROM _note_emb_src
            """
        )
        con.unregister("_note_emb_src")
    else:
        con.execute(
            """
            CREATE TABLE v_note_embeddings (
                file_path VARCHAR,
                doc_type VARCHAR,
                title VARCHAR,
                emb FLOAT[]
            )
            """
        )
    return dims


#: The two persistent HNSW indexes (graph_hnsw_production S1), as
#: (table, vector column, index name). ``_HNSW_INDEX_NAMES`` is the one
#: spelling the freshness witness compares against;
#: helpers/misc/quack_health.py repeats the names to keep its import light
#: (pinned by tests/test_quack_health.py).
_HNSW_SPECS: tuple[tuple[str, str, str], ...] = (
    ("v_embeddings", "embedding", "idx_v_embeddings_emb"),
    ("v_note_embeddings", "emb", "idx_v_note_embeddings_emb"),
)
_HNSW_INDEX_NAMES = frozenset(idx for _table, _col, idx in _HNSW_SPECS)
_HNSW_META_KEY = "hnsw_indexes"  # build-meta stamp: what the catalog holds


def _create_hnsw_indexes(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """Create persistent HNSW indexes on the vector tables (graph_hnsw_production S1).

    Best-effort: skips tables that are missing or whose embedding column is
    not a fixed-size FLOAT[N] (HNSW refuses FLOAT[] lists). Sets the
    experimental-persistence flag first so the index survives reopen.
    Idempotent: DROP INDEX IF EXISTS then CREATE.

    Returns a per-table outcome for :func:`_stamp_hnsw_indexes`: ``ok``, the
    skip reason (``missing``, ``not-float``, ``empty``) or
    ``failed:<exception class>``. A skip used to leave no trace beyond
    stderr, and the served cache lost both indexes unnoticed
    (index_and_read_path_reclaim S1). A persistence-pragma failure lands in
    the same map as ``persistence=failed:<class>`` (S8 of
    index_and_read_path_reclaim_2026_12_15): the indexes it creates would
    not survive a reopen, and the quack-health witness only catches that
    after a restart — the stamp catches it at build time. The happy path
    keeps stamping plain ``ok`` (no ``persistence=ok`` component), so the
    recorded format the writer-lane replay asserts is unchanged.
    """
    outcomes: dict[str, str] = {}
    try:
        con.execute("SET hnsw_enable_experimental_persistence=true")
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not enable hnsw experimental persistence: {exc}", file=sys.stderr)
        outcomes["persistence"] = f"failed:{type(exc).__name__}"
    for table, col, idx in _HNSW_SPECS:
        try:
            exists = con.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema='main' AND table_name=?",
                [table],
            ).fetchone()
            if not exists:
                outcomes[table] = "missing"
                continue
            # fixed-size FLOAT[N] only
            typ = con.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema='main' AND table_name=? AND column_name=?",
                [table, col],
            ).fetchone()
            if not typ or not str(typ[0]).upper().startswith("FLOAT["):
                outcomes[table] = "not-float"
                continue
            n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # ty: ignore[not-subscriptable]
            if n == 0:
                outcomes[table] = "empty"
                continue
            con.execute(f"DROP INDEX IF EXISTS {idx}")
            con.execute(f"CREATE INDEX {idx} ON {table} USING HNSW ({col})")
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: HNSW index on {table} skipped: {exc}", file=sys.stderr)
            outcomes[table] = f"failed:{type(exc).__name__}"
        else:
            outcomes[table] = "ok"
    return outcomes


def _hnsw_indexes_listed(con: duckdb.DuckDBPyConnection) -> set[str]:
    """Names of the two HNSW indexes the catalog lists (empty when introspection fails)."""
    try:
        rows = con.execute(
            "SELECT index_name FROM duckdb_indexes() "
            "WHERE schema_name = 'main' "
            "AND index_name IN ('idx_v_embeddings_emb', 'idx_v_note_embeddings_emb')"
        ).fetchall()
    except Exception:  # noqa: BLE001  # introspection failed: rebuild defensively
        return set()
    return {r[0] for r in rows}


def _stamp_hnsw_indexes(
    con: duckdb.DuckDBPyConnection, outcomes: dict[str, str] | None = None
) -> str:
    """Record what the catalog holds for the two HNSW indexes (index_and_read_path_reclaim S1).

    Stamps ``_build_meta.hnsw_indexes``: ``ok`` when both names are listed,
    else one ``<table>=<reason>`` pair per missing index. The reason is the
    creating lane's outcome when it has one, else ``lost`` — the catalog
    dropped an index nobody reported skipping. A ``persistence=failed:<class>``
    component is appended when the creating lane could not set the
    experimental-persistence pragma (S8, index_and_read_path_reclaim): the
    indexes it created would not survive a reopen even though the catalog
    lists them now, and the witness only catches that after a restart.
    Both writer lanes call this
    last, so a skip or a loss reads as such on the next rebuild, and
    ``make quack-health`` prints the value when the served cache is missing
    an index. Reading the catalog rather than the intent is the point.
    """
    listed = _hnsw_indexes_listed(con)
    # an "ok" the creating lane reported is not a reason: the catalog is
    # the authority, so a missing index reads as lost
    reasons = {table: why for table, why in (outcomes or {}).items() if why != "ok"}
    parts = [
        f"{table}={reasons.get(table, 'lost')}"
        for table, _col, idx in _HNSW_SPECS
        if idx not in listed
    ]
    if "persistence" in reasons:
        parts.append(f"persistence={reasons['persistence']}")
    value = "ok" if not parts else ";".join(parts)
    # a fresh build runs BEFORE the provenance stamp lane creates
    # _build_meta — ensure the table (idempotent) first (the
    # _adopt_id_registry idiom)
    con.execute(_BUILD_META_DDL)
    con.execute(
        "INSERT OR REPLACE INTO _build_meta(key, value) VALUES (?, ?)",
        (_HNSW_META_KEY, value),
    )
    return value


def _hnsw_indexes_present(con: duckdb.DuckDBPyConnection) -> bool:
    """True when both vector tables still carry their HNSW index.

    S6b freshness witness: HNSW indexes are persisted and listed by
    ``duckdb_indexes()`` (listing needs no vss load), so catalog presence
    is the check; a missing index falls back to the idempotent recreation
    in :func:`_create_hnsw_indexes`.
    """
    return _hnsw_indexes_listed(con) >= _HNSW_INDEX_NAMES


# centrality_rebuild_contract: the ten stamped tables. A data-only
# rebuild drops exactly these (a stamp belongs to one edge set);
# stamp_centrality_cache() re-creates them. S6 adds the three
# all-universe tables (full-walk centralities + structure scalars) to
# the same drop/ephemeral contract.
_CENTRALITY_TABLES = (
    "v_centrality_degree",
    "v_centrality_closeness",
    "v_centrality_betweenness",
    "v_centrality_eigenvector",
    "v_centrality_harmonic",
    "v_centrality_katz",
    "v_centrality_laplacian",
    "v_centrality_local_reaching",
    "v_centrality_voterank",
    "v_centrality_louvain",
    "v_centrality_closeness_full",
    "v_centrality_harmonic_full",
    "v_graph_structure",
)


def _stamp_arrow_table(
    con: duckdb.DuckDBPyConnection,
    table: str,
    cols: list[tuple[str, str]],
    rows: list[tuple],
) -> None:
    """Materialise ``table`` from ``rows`` via a registered Arrow relation.

    (graph_rebuild_fast_path S4: extracted from the stamp lane so the
    per-metric arms can live in their own functions with no C901 mask.)

    executemany() on the persistent cache costs ~4ms/row (per-row WAL
    appends — measured 6.8s for 1.7K rows, which would price the ten-table
    stamp at ~60s); one registered Arrow relation + CTAS is the house
    pattern instead (same as _materialise_note_embeddings). Row lists are
    column-pivoted here, not at the call sites.
    """
    import pyarrow as _pa

    types = {"VARCHAR": _pa.string(), "DOUBLE": _pa.float64(), "BIGINT": _pa.int64()}
    con.execute(f"DROP TABLE IF EXISTS {table}")
    if rows:
        src = f"{table}_src"
        con.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
        con.register(
            src,
            _pa.table(
                {n: _pa.array([r[i] for r in rows], type=types[t]) for i, (n, t) in enumerate(cols)}
            ),
        )
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM {src}")  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        con.unregister(src)
    else:
        con.execute(f"CREATE TABLE {table}({', '.join(f'{n} {t}' for n, t in cols)})")


_SCORE_COLS: list[tuple[str, str]] = [("name", "VARCHAR"), ("score", "DOUBLE")]


def _stamp_score_metric(
    con: duckdb.DuckDBPyConnection,
    name: str,
    fn: Callable[..., dict[str, float]],
    lane_served: set[str],
) -> None:
    """Stamp ONE Onager score metric, or drop-and-warn (best-effort).

    Lane-served metrics (scipy_routing_dispatch S1/S3) are skipped —
    stamping their Onager full-pop scale would fork values against the
    served universe AND cost the whole minutes-scale share of this job —
    and any stale table from an older stamp is removed so absence stays
    the "compute on demand" contract. Single source of truth: the ROUTING
    table (reverting a value resumes its stamp).
    """
    if f"{name}_centrality" in lane_served:
        con.execute(f"DROP TABLE IF EXISTS v_centrality_{name}")
        print(f"centrality cache: {name} skipped (lane-served)", file=sys.stderr)
        return
    try:
        scores = fn(con)
        _stamp_arrow_table(con, f"v_centrality_{name}", _SCORE_COLS, list(scores.items()))
    except Exception as e:  # noqa: BLE001  # drop + warn; readers compute
        con.execute(f"DROP TABLE IF EXISTS v_centrality_{name}")
        print(f"centrality cache: {name} unstamped: {e}", file=sys.stderr)


def _stamp_voterank_and_louvain(con: duckdb.DuckDBPyConnection) -> None:
    """Stamp the two special-shape metrics (graph_rebuild_fast_path S4).

    VoteRank is list-valued: ``score`` stores the 1-based seed rank and
    the reader reconstructs the order. Louvain's modularity scalar is
    stamped into ``_build_meta`` (``louvain_modularity``) so
    ``louvain_communities`` can serve a complete LouvainResult. Both
    best-effort: a failure drops the table and warns.
    """
    from helpers.graph.algorithms import louvain_communities, voterank_seeds

    try:
        seeds = voterank_seeds(con)
        _stamp_arrow_table(
            con,
            "v_centrality_voterank",
            _SCORE_COLS,
            [(name, float(rank)) for rank, name in enumerate(seeds, 1)],
        )
    except Exception as e:  # noqa: BLE001
        con.execute("DROP TABLE IF EXISTS v_centrality_voterank")
        print(f"centrality cache: voterank unstamped: {e}", file=sys.stderr)
    try:
        louvain = louvain_communities(con)
        _stamp_arrow_table(
            con,
            "v_centrality_louvain",
            [("name", "VARCHAR"), ("community_id", "BIGINT")],
            list(louvain.labels.items()),
        )
        con.execute(_BUILD_META_DDL)
        con.execute(
            "INSERT OR REPLACE INTO _build_meta(key, value) VALUES ('louvain_modularity', ?)",
            (repr(louvain.modularity),),
        )
    except Exception as e:  # noqa: BLE001
        con.execute("DROP TABLE IF EXISTS v_centrality_louvain")
        print(f"centrality cache: louvain unstamped: {e}", file=sys.stderr)


def _stamp_full_universe(con: duckdb.DuckDBPyConnection, db_path: Path | str | None) -> None:
    """Stamp the scipy_exact_universe S6 all-universe tables (S4 split).

    Stamped by DEFAULT — the pre-lane surfaces were NULL (structure) and
    unserved (full-walk centralities), so defaulting protects no existing
    behaviour; one shared dijkstra pass yields both (~40 s at the 22k-node
    live scale; the old full stamp cost ~6 min). Compute-only contract:
    these tables never feed the 1,734-row lane-served graph_analytics
    contract. Advisory lane: a failure drops all three and warns.
    """
    from helpers.core.parallelism import default_workers as _default_workers

    from helpers.graph import scipy_bridge as _sb_full

    try:
        A_fu, names_fu = _sb_full.load_projection(
            str(db_path) if db_path else _sb_full.DEFAULT_DB_PATH
        )
        fu = _sb_full.full_universe_stats(A_fu, jobs=_default_workers(cap=4))
        _stamp_arrow_table(
            con,
            "v_centrality_closeness_full",
            _SCORE_COLS,
            list(zip(names_fu, map(float, fu["closeness"]))),
        )
        _stamp_arrow_table(
            con,
            "v_centrality_harmonic_full",
            _SCORE_COLS,
            list(zip(names_fu, map(float, fu["harmonic"]))),
        )
        _stamp_arrow_table(
            con,
            "v_graph_structure",
            [("metric", "VARCHAR"), ("value", "DOUBLE")],
            [(k, float(v)) for k, v in fu["structure"].items()],
        )
    except Exception as e:  # noqa: BLE001  # drop + warn; advisory lane
        for t in (
            "v_centrality_closeness_full",
            "v_centrality_harmonic_full",
            "v_graph_structure",
        ):
            con.execute(f"DROP TABLE IF EXISTS {t}")
        print(f"centrality cache: all-universe unstamped: {e}", file=sys.stderr)


def _materialise_centrality_cache(
    con: duckdb.DuckDBPyConnection, db_path: Path | str | None = None
) -> None:
    """Stamp the ten Onager structural metrics into per-metric tables.

    graph_centrality_persistent_cache: the scores are a pure function of
    the edge set, which only changes when the SQLite generation bumps —
    so the rebuild (this function) computes them once and every later
    CLI/worker/API read serves the table (algorithms._cached_central_*).
    Mirrors app.py's per-generation contract on disk: the file-level
    ``_build_meta`` stamp is the invalidation token, so the tables carry
    no generation column (the same contract as ``v_node``).

    Best-effort per metric: a metric that fails to compute is DROPPED
    (table absent) with a stderr warning and readers fall back to live
    compute — a broken stamp must never take the whole rebuild down
    (graph queries don't depend on these tables). Under
    ``bypass_centrality_cache`` so the stamp itself never reads the
    half-built tables it is replacing. (graph_rebuild_fast_path S4: the
    per-metric arms were extracted into module helpers — mask off.)
    """
    from helpers.graph.algorithms import (  # lazy: algorithms imports query
        betweenness_centrality,
        bypass_centrality_cache,
        closeness_centrality,
        degree_centrality,
        eigenvector_centrality,
        harmonic_centrality,
        katz_centrality,
        laplacian_centrality,
        local_reaching_centrality,
    )
    from helpers.graph import scipy_bridge as _sb
    from helpers.graph.graph_fallbacks import with_onager_connection

    lane_served = {m for m, o in _sb.ROUTING.items() if o in ("SCIPY", "L1B_FOLD")}
    score_metrics: list[tuple[str, Callable[..., dict[str, float]]]] = [
        ("degree", degree_centrality),
        ("closeness", closeness_centrality),
        ("betweenness", betweenness_centrality),
        ("eigenvector", eigenvector_centrality),
        ("harmonic", harmonic_centrality),
        ("katz", katz_centrality),
        ("laplacian", laplacian_centrality),
        ("local_reaching", local_reaching_centrality),
    ]
    with with_onager_connection(con), bypass_centrality_cache():
        for name, fn in score_metrics:
            _stamp_score_metric(con, name, fn, lane_served)
        _stamp_voterank_and_louvain(con)
        _stamp_full_universe(con, db_path)


def _stage_edges(con: duckdb.DuckDBPyConnection) -> None:
    """Copy ``fin.graph_edges`` into a session-local TEMP table once per build.

    The ~16 edge CTAS in this module each re-scan the attached SQLite
    table, and the sqlite-scanner's fixed per-scan overhead dominates on
    small corpora (measured on a 370-entity fixture: 0.84s of execute
    time in a 1.2s cold build, roughly flat in row count). Staging once
    and pointing every CTAS at the local copy collapses that to a single
    scanner pass.

    TEMP tables are session-scoped and never reach the ``.duckdb`` file,
    so warm connects, snapshots, and the post-close catalog are
    unaffected. ``CREATE OR REPLACE`` makes a same-session second build
    (e.g. a future in-place refresh path) safe.

    Type parity note: when ``_materialise_embeddings`` has already run
    (company_embeddings exists), ``sqlite_all_varchar=true`` is set
    connection-wide, and the stage copies columns as VARCHAR — exactly
    what the CTAS previously read from the attached table under the same
    setting, so the e_* schemas are unchanged either way.
    """
    con.execute("CREATE OR REPLACE TEMP TABLE _stg_edges AS SELECT * FROM fin.graph_edges")


# Mixed-endpoint edge tables declared OUTSIDE EDGE_REGISTRY (see the Bundle
# M4/D4 notes in their SQL comments): each maps table name → its CTAS. The
# dict form gives the graph_rebuild_fast_path S1 patch lane per-table
# granularity (re-execute one entry) while _materialise_edges keeps the
# original full-build order.
_MIXED_EDGE_TABLES: dict[str, dict[str, str]] = {
    "belongs_to": {
        "table": "e_belongs_to",
        "ctas": """
        CREATE TABLE e_belongs_to AS
        SELECT src_id AS child_id,
               dst_id AS parent_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'belongs_to'
          AND src_kind IN ('sector', 'sub_sector')
          AND dst_kind IN ('super_sector', 'sector')
        """,
    },
    "exposed_to": {
        "table": "e_exposed_to",
        "ctas": """
        CREATE TABLE e_exposed_to AS
        SELECT src_id AS company_id,
               dst_id AS theme_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'exposed_to'
          AND src_kind = 'company'
          AND dst_kind = 'theme'
        """,
    },
    "cited_in": {
        "table": "e_cited_in",
        "ctas": """
        CREATE TABLE e_cited_in AS
        SELECT src_id AS company_id,
               dst_id AS edition_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'cited_in'
          AND src_kind IN ('company', 'sector', 'super_sector')
          AND dst_kind = 'edition'
        """,
    },
    "home_country": {
        "table": "e_home_country",
        "ctas": """
        CREATE TABLE e_home_country AS
        SELECT src_id AS company_id,
               dst_id AS country_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'home_country'
          AND src_kind = 'company'
          AND dst_kind = 'country'
        """,
    },
    "listed_in": {
        "table": "e_listed_in",
        "ctas": """
        CREATE TABLE e_listed_in AS
        SELECT src_id AS company_id,
               dst_id AS exchange_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'listed_in'
          AND src_kind = 'company'
          AND dst_kind = 'exchange'
        """,
    },
    "listed_on_index": {
        "table": "e_listed_on_index",
        "ctas": """
        CREATE TABLE e_listed_on_index AS
        SELECT src_id AS company_id,
               dst_id AS index_id,
               weight, properties, source_ref, valid_from, valid_to
        FROM _edge_resolved
        WHERE edge_type = 'listed_on_index'
          AND src_kind = 'company'
          AND dst_kind = 'index'
        """,
    },
}


def _materialise_sector_membership(con: duckdb.DuckDBPyConnection) -> None:
    """Resolve sector membership from the CANONICAL hyper store (part_of/has_company retirement).

    Sector membership used to be stored twice: as the bidirectional
    ``part_of``/``has_company`` dyad pair in ``graph_edges`` AND as sector
    hyperedges in the incidence store — with the hyperedges *derived from
    the dyads*, which made the incidence store strictly less expressive
    than the membership it copied (Kuantum Papers: two sector hyperedges,
    one ``part_of`` row). S2 of the retirement made the incidence store
    canonical and deleted the 2,414 dyad rows.

    This CTAS is the compatibility projection: ``_sector_resolved`` carries
    the same shape as an ``_edge_resolved`` slice (ids + payload), built
    from ``fin.hyper_incidences`` joined to sector hyperedges. registry
    CTAS for ``part_of``/``has_company`` and the walk substrate read it, so
    every e_belongs/e_has consumer (query.py helpers, onager, igraph,
    snapshot manifest, API) keeps working with ZERO changes — the tables
    still exist under the same names, labels and column shapes.

    Absent store (pristine clone, synthetic benchmark fixture) → empty
    table, no error: the never-block posture of the HGX lanes.

    Idempotent (``CREATE OR REPLACE``): the edge pass and the walk
    substrate both call it, whichever runs first materialises it.
    """
    try:
        # Quack wire ATTACHes cannot run multi-stream scans (two+ fin.*
        # joins in one query raise NotImplementedException), so stage the
        # hyper store into session-local TEMP copies first.
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _stg_hyper_edges AS SELECT * FROM fin.hyper_edges"
        )
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _stg_hyper_incidences AS "
            "SELECT * FROM fin.hyper_incidences"
        )
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _sector_resolved AS
            SELECT c.id AS company_id, s.id AS sector_id,
                   he.id AS edge_id,
                   COALESCE(hi.weight, 1.0) AS weight,
                   he.source_ref, he.valid_from, he.valid_to
            FROM _stg_hyper_edges he
            JOIN _stg_hyper_incidences hi ON hi.edge_id = he.id
            JOIN v_node c ON c.name = hi.entity_name AND c.kind = 'company'
            JOIN v_node s ON s.name = he.label AND s.kind = 'sector'
            WHERE he.edge_type = 'sector'
            """
        )
    except duckdb.Error:
        # no hyper store attached (pristine clone / synthetic fixture):
        # an empty projection keeps every downstream CTAS shape valid.
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _sector_resolved AS
            SELECT CAST(NULL AS BIGINT) AS company_id,
                   CAST(NULL AS BIGINT) AS sector_id,
                   CAST(NULL AS BIGINT) AS edge_id,
                   CAST(NULL AS DOUBLE) AS weight,
                   CAST(NULL AS VARCHAR) AS source_ref,
                   CAST(NULL AS DATE) AS valid_from,
                   CAST(NULL AS DATE) AS valid_to
            WHERE false
            """
        )


def _materialise_co_mention(con: duckdb.DuckDBPyConnection) -> None:
    """Resolve shared-edition pairs from the CANONICAL hyper store (S5, co_mentioned_in retirement).

    The ``co_mentioned_in`` dyads used to be stored in ``graph_edges``
    (9,638 symmetric rows materialising C(n,2) pairs per newsletter
    edition) while the edition hyperedge family carried the SAME
    co-mention context as incidences — and the family is strictly more
    expressive (newsletter sets ∪ quote participation, S8). S5 retired
    the dyads; this CTAS is the compatibility projection:
    ``_comention_resolved`` carries ONE aggregated row per unordered
    company pair (canonical ``a < b``), ``weight = n_shared_editions + 1``
    (the retired ``backfill_weights`` count+1 law, so weight-ranked
    consumers keep their scale), built from the edition family's
    incidences. ``_edge_resolved`` (→ registry CTAS for ``e_comention``)
    and the walk substrate read it, so every consumer — onager
    prediction/economic projections, link prediction, igraph/scipy bridges
    — keeps working with ZERO changes.

    Semantic widening (documented, proposal §S5): the projection covers
    the WHOLE edition family — newsletter co-mentions AND quote
    participation — which is the shared-edition context the dyads
    misnamed company-to-company relations.

    Absent store (pristine clone, synthetic fixture) → empty table, no
    error (the sector-retirement never-block posture). Idempotent
    (``CREATE OR REPLACE``).
    """
    try:
        # Quack wire ATTACHes cannot run multi-stream scans (two+ fin.*
        # joins in one query raise NotImplementedException), so stage the
        # hyper store into session-local TEMP copies first.
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _stg_hyper_edges AS SELECT * FROM fin.hyper_edges"
        )
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _stg_hyper_incidences AS "
            "SELECT * FROM fin.hyper_incidences"
        )
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _comention_resolved AS
            SELECT a.id AS src_id, b.id AS dst_id,
                   'company' AS src_kind, 'company' AS dst_kind,
                   'co_mentioned_in' AS edge_type,
                   COUNT(DISTINCT he.id) + 1 AS weight,
                   '{}' AS properties,
                   'derive:hyperedges:newsletter_co_mention+quotes' AS source_ref,
                   CAST(NULL AS VARCHAR) AS valid_from,
                   CAST(NULL AS VARCHAR) AS valid_to
            FROM _stg_hyper_edges he
            JOIN _stg_hyper_incidences hi1 ON hi1.edge_id = he.id
            JOIN _stg_hyper_incidences hi2
              ON hi2.edge_id = he.id AND hi2.entity_name > hi1.entity_name
            JOIN v_node a ON a.name = hi1.entity_name AND a.kind = 'company'
            JOIN v_node b ON b.name = hi2.entity_name AND b.kind = 'company'
            WHERE he.edge_type = 'edition'
            GROUP BY a.id, b.id
            """
        )
    except duckdb.Error:
        # no hyper store attached (pristine clone / synthetic fixture):
        # an empty projection keeps every downstream CTAS shape valid.
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _comention_resolved AS
            SELECT CAST(NULL AS BIGINT) AS src_id,
                   CAST(NULL AS BIGINT) AS dst_id,
                   CAST(NULL AS VARCHAR) AS src_kind,
                   CAST(NULL AS VARCHAR) AS dst_kind,
                   CAST(NULL AS VARCHAR) AS edge_type,
                   CAST(NULL AS DOUBLE) AS weight,
                   CAST(NULL AS VARCHAR) AS properties,
                   CAST(NULL AS VARCHAR) AS source_ref,
                   CAST(NULL AS VARCHAR) AS valid_from,
                   CAST(NULL AS VARCHAR) AS valid_to
            WHERE false
            """
        )


def _resolve_edges(con: duckdb.DuckDBPyConnection) -> None:
    """graph_rebuild_fast_path S3: resolve every staged edge ONCE.

    One pass over ``_stg_edges`` joined twice against v_node produces the
    session-local ``_edge_resolved`` (ids + endpoint kinds + payload); the
    per-type CTAS in :func:`_materialise_edge_table` and
    ``_MIXED_EDGE_TABLES`` become filtered projections of it instead of
    ~17 re-scans + re-joins of the staged copy. TEMP = session-scoped,
    never reaches the file (same discipline as ``_stg_edges``). Endpoint
    kind filters preserve the old projection-table JOIN semantics exactly:
    ``src_kind = 'company'`` selects precisely the rows the ``v_company``
    JOIN bound.

    part_of/has_company retirement S3: sector membership has no
    ``graph_edges`` rows any more, so its rows are merged into
    ``_edge_resolved`` from the canonical incidence projection
    (:func:`_materialise_sector_membership`) in both stored directions —
    every downstream consumer sees the same shape it always did.

    DuckDB 2.0 restriction ("Multiple streaming scans or streaming scans +
    CTAS / insert in the same query"): neither the original CTAS + INSERT
    appends NOR a single multi-arm UNION-ALL CTAS survive it (both measured
    live on duckdb 2.0.0 — the union form trips the same error). The
    proposal amendment's fallback applies — fully materialised
    intermediates, one statement each: ``_sector_resolved`` first, then
    the staged-edge base, then ``_edge_resolved`` as a UNION-ALL over
    those TEMP tables only.
    """
    _materialise_sector_membership(con)
    _materialise_co_mention(con)
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _edge_resolved_base AS
        SELECT src.id AS src_id, dst.id AS dst_id,
               src.kind AS src_kind, dst.kind AS dst_kind,
               ge.edge_type, ge.weight, ge.properties, ge.source_ref,
               ge.valid_from, ge.valid_to
        FROM _stg_edges ge
        JOIN v_node src ON src.name = ge.source
        JOIN v_node dst ON dst.name = ge.target
        """
    )
    # S5 (co_mentioned_in retirement): the projection from the canonical
    # edition family is the AUTHORITATIVE source for the type — any
    # leftover dyad rows (mid-migration rebuild) are dropped here so
    # e_comention can never double-count.
    con.execute("DELETE FROM _edge_resolved_base WHERE edge_type = 'co_mentioned_in'")
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _edge_resolved AS
        SELECT * FROM _edge_resolved_base
        UNION ALL
        SELECT company_id, sector_id, 'company', 'sector',
               'part_of', weight, '{}', source_ref, valid_from, valid_to
        FROM _sector_resolved
        UNION ALL
        SELECT sector_id, company_id, 'sector', 'company',
               'has_company', weight, '{}', source_ref, valid_from, valid_to
        FROM _sector_resolved
        UNION ALL
        SELECT src_id, dst_id, src_kind, dst_kind,
               edge_type, weight, properties, source_ref, valid_from, valid_to
        FROM _comention_resolved
        """
    )


def _materialise_edge_table(
    con: duckdb.DuckDBPyConnection, etype: str, spec: dict[str, str]
) -> None:
    """Create ONE EDGE_REGISTRY edge table.

    Split from the registry loop (graph_rebuild_fast_path S1) so the
    dirty-tracking patch lane can rebuild a single table. Three CTAS
    shapes, keyed off the spec:

    * ``invested_in`` (E5): mixed source — institution holders plus a
      handful of company holders (e.g. Sanofi as holder) that already
      exist as company entities. The generic v_institution JOIN would
      drop the company-holder edge (714 vs 715); v_node with kind IN
      resolves both.
    * ``src_kinds`` in spec (VIGIL relation lanes, 2026-09-22): mixed
      company/institution endpoints — the invested_in pattern
      generalised to the registry.
    * default: single-kind pair resolved against the projection tables
      (``_KIND_TO_TABLE``).
    """
    if etype == "invested_in":
        src_id_col = spec["src"]
        dst_id_col = spec["dst"]
        con.execute(
            f"""
            CREATE TABLE {spec["table"]} AS
            SELECT src_id AS {src_id_col},
                   dst_id AS {dst_id_col},
                   weight, properties, source_ref, valid_from, valid_to
            FROM _edge_resolved
            WHERE edge_type = '{etype}'
              AND src_kind IN ('institution', 'company', 'person')
              AND dst_kind = 'company'
            """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        )
        return
    if "src_kinds" in spec:
        _sk = ", ".join(f"'{k.strip()}'" for k in spec["src_kinds"].split(","))
        _dk = ", ".join(f"'{k.strip()}'" for k in spec["dst_kinds"].split(","))
        con.execute(
            f"""
            CREATE TABLE {spec["table"]} AS
            SELECT src_id AS {spec["src"]},
                   dst_id AS {spec["dst"]},
                   weight, properties, source_ref, valid_from, valid_to
            FROM _edge_resolved
            WHERE edge_type = '{etype}'
              AND src_kind IN ({_sk})
              AND dst_kind IN ({_dk})
            """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        )
        return
    src_id_col = spec["src"]
    dst_id_col = spec["dst"]
    # Bundle L2: e_acquired carries a typed `year` column projected from
    # properties JSON ONCE at materialise time, so acquisitions() and the
    # AcquiredBy arm of company_neighbors_bundle read it directly instead
    # of calling json_extract_string(e.properties, 'year') per query.
    # json_extract_string returns VARCHAR (matches the consumers' string
    # contract); COALESCE gives '' for the ~10/22 edges with no year.
    # Only e_acquired gets the extra column — other edge types have no
    # single hot-read JSON key worth denormalising (see Bundle L2 notes).
    year_col = ""
    if etype == "acquired":
        year_col = ", COALESCE(json_extract_string(properties, 'year'), '') AS year"
    con.execute(
        f"""
        CREATE TABLE {spec["table"]} AS
        SELECT src_id AS {src_id_col},
               dst_id AS {dst_id_col},
               weight, properties, source_ref, valid_from, valid_to{year_col}
        FROM _edge_resolved
        WHERE edge_type = '{etype}'
          AND src_kind = '{spec["src_kind"]}'
          AND dst_kind = '{spec["dst_kind"]}'
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
    )


def _materialise_edges(con: duckdb.DuckDBPyConnection) -> None:
    """Create per-label edge tables for every registered edge type.

    All CTAS here read the staged ``_stg_edges`` copy (see
    ``_stage_edges``), not the attached SQLite table directly.

    Source/target columns are resolved to integer vertex IDs at
    materialisation time via JOIN on `name`. Integer keys are what the
    Onager table functions require (src/dst as BIGINT; see
    helpers/graph/onager.py) — and what the retired duckpgq CSR layer
    required before them.

    Tables are created unconditionally (even if empty) so wrappers can
    query them without a special case. Empty tables are filtered out at
    property-graph declaration time.

    The JOINs go against `v_company`/`v_sector` projections, which are
    filtered views of `v_node` sharing the SAME id space (see
    `_materialise_vertices`). The result is that all edge endpoints resolve
    to globally-unique v_node ids, regardless of whether the endpoint is a
    company or sector. This is what makes the single-vertex-table property
    graph declaration work correctly.
    """
    _stage_edges(con)
    _resolve_edges(con)
    for etype, spec in EDGE_REGISTRY.items():
        _materialise_edge_table(con, etype, spec)

    # Mixed-endpoint tables (Bundle M4 belongs_to, D4 exposed_to,
    # okf_activation P cited_in, Country layer C1 home_country + listed_in
    # (company -> exchange), Index-membership
    # fill S3 listed_on_index): each can't go through the generic registry
    # loop because that loop is structurally binary — mixed kind-pairs get
    # dedicated CTAS, kept verbatim in _MIXED_EDGE_TABLES. Created
    # unconditionally even if empty so downstream consumers skip them cleanly.
    for _mixed in _MIXED_EDGE_TABLES.values():
        con.execute(_mixed["ctas"])
    # sql_capability_unlocks B1: whole-graph adjacency substrates for the
    # walk queries (see _materialise_walk_substrate for the details).
    _materialise_walk_substrate(con)


def _materialise_walk_substrate(con: duckdb.DuckDBPyConnection, *, k_shards: int = 1) -> None:
    """Create the whole-graph adjacency substrates for the walk queries.

    e_dir keeps each edge in its STORED direction (the directed walk
    find_cycles needs — on a doubled table every edge would read as a
    false 2-cycle and drown the diagnostic). e_all_und doubles every edge
    in both directions (the undirected BFS shortest_path walks). Both
    cover ALL edge types (registry + belongs_to/exposed_to/cited_in — the
    relations view is unfiltered) and carry edge_type + validity so
    per-query label/temporal filters stay WHERE clauses instead of joins
    back to fin.graph_edges. Endpoints resolve to v_node ids like every
    other e_* table; edges with a dangling endpoint (name not in
    entities) drop here, which FK constraints already forbid.

    properties rides along on both substrates (the staged
    ``fin.graph_edges`` payload, verbatim; ``NULL`` on the derived
    part_of/has_company rows, which have no source edge) so JSON-key
    filters work directly on the adjacency — previously the payload was
    dropped here and probes had to know which per-type table owned a
    key (e.g. ``n_quotes`` only exists on ``e_cited_in``). Row-level
    semantics: the aggregate doubles every edge in both directions, so
    a keyed row appears twice, once per direction.

    Reads ``_stg_edges`` (the staged local copy of fin.graph_edges), so
    a direct caller must run ``_stage_edges(con)`` first — the
    production path gets that via ``_materialise_edges``.

    part_of/has_company retirement S3: sector membership lives ONLY in the
    incidence store now, so the substrate appends the derived
    ``part_of``/``has_company`` rows (both stored directions) from
    :func:`_materialise_sector_membership` — walks keep crossing sector
    boundaries exactly as they did when the dyads existed.

    Wall 1 S2 (sharded materialise, 2026-11-02): k_shards controls how
    e_all_und is built. At the default 1 it is byte-identical to the
    historical single CTAS (one statement, no partitioning). Above 1 the
    doubled substrate is built as K hash-range partitions — each INSERT..
    SELECT is scoped to abs(hash(a_id)) % K == i so no single
    statement materialises more than a 1/K slice (the Wall 1 5 s
    per-shard budget, growth path past ~10M rows / the int32 ceiling).
    The final e_all_und table is byte-identical in *content* (same
    rows, both directions) regardless of K — only the internal build
    strategy differs, so every consumer (BFS walk, longest_chains,
    scale_watch COUNT, snapshot parquet export) is untouched. K partitions
    are disjoint and cover the whole edge set exactly once per direction.

    Split out of _materialise_edges so tests with a hand-built minimal
    v_node(id, name) can mount the SAME substrate the production build
    produces — single source for the CTAS shapes.
    """
    _materialise_sector_membership(con)
    _materialise_co_mention(con)
    con.execute(
        """
        CREATE TABLE e_dir AS
        SELECT src.id AS a_id, dst.id AS b_id,
               ge.edge_type, ge.valid_from, ge.valid_to, ge.properties
        FROM _stg_edges ge
        JOIN v_node src ON src.name = ge.source
        JOIN v_node dst ON dst.name = ge.target
        WHERE ge.edge_type != 'co_mentioned_in'
        UNION ALL
        SELECT company_id, sector_id, 'part_of', valid_from, valid_to,
               NULL::VARCHAR AS properties
        FROM _sector_resolved
        UNION ALL
        SELECT sector_id, company_id, 'has_company', valid_from, valid_to,
               NULL::VARCHAR AS properties
        FROM _sector_resolved
        UNION ALL
        SELECT src_id, dst_id, edge_type, valid_from, valid_to,
               NULL::VARCHAR AS properties
        FROM _comention_resolved
        """
    )
    if k_shards <= 1:
        con.execute(
            """
            CREATE TABLE e_all_und AS
            SELECT a_id, b_id, edge_type, valid_from, valid_to, properties
            FROM e_dir
            UNION ALL
            SELECT b_id, a_id, edge_type, valid_from, valid_to, properties
            FROM e_dir
            """
        )
        return
    con.execute(
        """
        CREATE TABLE e_all_und (
            a_id BIGINT, b_id BIGINT, edge_type VARCHAR,
            valid_from DATE, valid_to DATE, properties VARCHAR
        )
        """
    )
    for shard in range(k_shards):
        con.execute(
            """
            INSERT INTO e_all_und
            SELECT a_id, b_id, edge_type, valid_from, valid_to, properties
            FROM e_dir
            WHERE abs(hash(a_id)) % ? = ?
            UNION ALL
            SELECT b_id, a_id, edge_type, valid_from, valid_to, properties
            FROM e_dir
            WHERE abs(hash(b_id)) % ? = ?
            """,
            [k_shards, shard, k_shards, shard],
        )


# --------------------------------------------------------------------------- #
# Query wrappers
# --------------------------------------------------------------------------- #
def _normalise_as_of(as_of: str | None) -> str | None:
    """Accept '2023', '2023-06', or '2023-06-15' → 'YYYY-MM-DD' string.

    Returns None if `as_of` is None, empty, or whitespace-only. Raises
    ValueError on shapes that don't match the three supported forms so
    callers can surface a 400 instead of letting the malformed value reach SQL.
    """
    if not as_of:
        return None
    s = str(as_of).strip()
    if not s:
        return None
    # Year only: '2023'
    if len(s) == 4 and s.isdigit():
        return f"{s}-01-01"
    # Year-month: '2023-06'
    if len(s) == 7 and s[:4].isdigit() and s[4] == "-" and s[5:7].isdigit():
        return f"{s}-01"
    # Full date: '2023-06-15'
    if (
        len(s) == 10
        and s[:4].isdigit()
        and s[4] == "-"
        and s[5:7].isdigit()
        and s[7] == "-"
        and s[8:10].isdigit()
    ):
        return s
    raise ValueError("as_of must be a year (YYYY), year-month (YYYY-MM), or date (YYYY-MM-DD)")


def _as_of_predicate(as_of: str | None, edge_alias: str = "e") -> str:
    """Build the temporal WHERE fragment for a GRAPH_TABLE query.

    NULL semantics: edges with `valid_from IS NULL` are treated as always
    valid (open-ended). This matters because today only the `acquired` edge
    type carries `valid_from` (12 of 3,501 edges); treating NULL as "drop
    when filtered" would nuke the structural backbone of the graph. Returns
    '' when `as_of` is None/empty (today's default behaviour).
    """
    iso = _normalise_as_of(as_of)
    if iso is None:
        return ""
    # iso is already validated by the strict shape check in _normalise_as_of,
    # so it is safe to interpolate into this SQL fragment (it is composed
    # into larger CTE SQL, not passed as a bound parameter).
    return (
        f" AND ({edge_alias}.valid_from IS NULL "
        f"OR {edge_alias}.valid_from <= '{iso}')"
        f" AND ({edge_alias}.valid_to IS NULL "
        f"OR {edge_alias}.valid_to >= '{iso}')"
    )


@_with_generation_cache
def sector_of(con: duckdb.DuckDBPyConnection, company: str, as_of: str | None = None) -> str | None:
    """Return the sector name for a company, or None.

    `as_of` (optional ISO date or year) filters out part_of edges that weren't
    valid at the given date. NULL valid_from is treated as always-valid.
    """
    r = con.execute(
        """
        SELECT v_s.name AS sector
        FROM e_belongs e
        JOIN v_node v_c ON v_c.id = e.company_name
        JOIN v_node v_s ON v_s.id = e.sector_name
        WHERE v_c.name = ? AND v_c.kind = 'company' AND v_s.kind = 'sector'
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [company],
    ).fetchall()
    return r[0][0] if r else None


@_with_generation_cache
def sector_members(
    con: duckdb.DuckDBPyConnection, sector: str, market_cap: str | None = None
) -> list[str]:
    """All companies in a sector, optionally filtered by market_cap."""
    where = "v_s.name = ? AND v_s.kind = 'sector' AND v_c.kind = 'company'"
    params: list[str] = [sector]
    if market_cap:
        where += " AND v_c.market_cap = ?"
        params.append(market_cap)
    r = con.execute(
        """
        SELECT v_c.name AS company
        FROM e_belongs e
        JOIN v_node v_c ON v_c.id = e.company_name
        JOIN v_node v_s ON v_s.id = e.sector_name
        WHERE """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + where,
        params,
    ).fetchall()
    return sorted(row[0] for row in r)


@_with_generation_cache
def theme_members(con: duckdb.DuckDBPyConnection, theme: str) -> list[str]:
    """All companies exposed to a cross-sector theme (D4).

    The exposed_to edge is company -> theme; this returns the source companies.
    Themes cut across the GICS hierarchy (China+1 = Electronics + EMS + Pharma
    + Textiles), so this is the orthogonal-membership query.
    """
    r = con.execute(
        """
        SELECT v_c.name AS company
        FROM e_exposed_to e
        JOIN v_node v_c ON v_c.id = e.company_id
        JOIN v_node v_t ON v_t.id = e.theme_id
        WHERE v_t.name = ? AND v_t.kind = 'theme' AND v_c.kind = 'company'
        """,
        [theme],
    ).fetchall()
    return sorted(row[0] for row in r)


@_with_generation_cache
def sector_members_with_market_cap(
    con: duckdb.DuckDBPyConnection,
    sector: str,
    market_cap: str | None = None,
) -> list[tuple[str, str | None]]:
    """Same as ``sector_members`` but also returns each member's market_cap.

    Bundle K2: the /api/graph/neighbors sector-focal path used to fire a
    SECOND query (SQLite ``WHERE name IN (...) GROUP BY market_cap``) to get
    the market-cap distribution — a Python-mediated GROUP BY between two
    databases. Projecting ``c.market_cap`` in the same GRAPH_TABLE that
    fetches the members collapses the two-trip cross-DB hop into one DuckDB
    query.

    Returns sorted list of ``(company_name, market_cap_or_None)`` tuples.
    The market_cap comes from the same DuckDB vertex row as the membership,
    so ``bucketize()`` over this list preserves the "sum(buckets) == len"
    invariant the old code documented (DuckDB graph edges vs the SQLite
    column can drift — Bundle E5).
    """
    where = "v_s.name = ? AND v_s.kind = 'sector' AND v_c.kind = 'company'"
    params: list[str] = [sector]
    if market_cap:
        where += " AND v_c.market_cap = ?"
        params.append(market_cap)
    r = con.execute(
        """
        SELECT v_c.name AS company, v_c.market_cap AS market_cap
        FROM e_belongs e
        JOIN v_node v_c ON v_c.id = e.company_name
        JOIN v_node v_s ON v_s.id = e.sector_name
        WHERE """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + where,
        params,
    ).fetchall()
    return sorted((row[0], row[1]) for row in r)


# --------------------------------------------------------------------------- #
# Bundle M4: sector-hierarchy queries (super-sector / sub-category)            #
# --------------------------------------------------------------------------- #
# These traverse the `belongs_to` edge (label BelongsToHierarchy), the
# sector->super_sector and sub_sector->sector links added by
# build_sector_hierarchy.py. They mirror sector_of/sector_members but operate
# one level up/down the hierarchy. A sector with no authored sub-categories
# returns [] from sub_sectors_of (37 of 42 sectors).


@_with_generation_cache
def super_sector_of(con: duckdb.DuckDBPyConnection, sector: str) -> str | None:
    """Return the super-sector name for a sector, or None."""
    r = con.execute(
        """
        SELECT v_p.name AS super_sector
        FROM e_belongs_to e
        JOIN v_node v_c ON v_c.id = e.child_id
        JOIN v_node v_p ON v_p.id = e.parent_id
        WHERE v_c.name = ? AND v_c.kind = 'sector' AND v_p.kind = 'super_sector'
        """,
        [sector],
    ).fetchall()
    return r[0][0] if r else None


@_with_generation_cache
def sectors_in_super(con: duckdb.DuckDBPyConnection, super_sector: str) -> list[str]:
    """All sectors belonging to a super-sector, sorted."""
    r = con.execute(
        """
        SELECT v_c.name AS sector
        FROM e_belongs_to e
        JOIN v_node v_c ON v_c.id = e.child_id
        JOIN v_node v_p ON v_p.id = e.parent_id
        WHERE v_p.name = ? AND v_p.kind = 'super_sector' AND v_c.kind = 'sector'
        """,
        [super_sector],
    ).fetchall()
    return sorted(row[0] for row in r)


@_with_generation_cache
def sub_sectors_of(con: duckdb.DuckDBPyConnection, sector: str) -> list[str]:
    """Sub-categories within a sector (empty for the 37 sectors without any)."""
    r = con.execute(
        """
        SELECT v_c.name AS sub_sector
        FROM e_belongs_to e
        JOIN v_node v_c ON v_c.id = e.child_id
        JOIN v_node v_p ON v_p.id = e.parent_id
        WHERE v_p.name = ? AND v_p.kind = 'sector' AND v_c.kind = 'sub_sector'
        """,
        [sector],
    ).fetchall()
    return sorted(row[0] for row in r)


@_with_generation_cache
def neighbors(
    con: duckdb.DuckDBPyConnection, entity: str, max_hops: int = 1
) -> list[tuple[str, str, str]]:
    """1-hop neighbours of an entity via BelongsTo/HasCompany.

    Returns list of (direction, other_name, edge_label):
      direction is 'out' (entity→other) or 'in' (other→entity).
    """
    if max_hops != 1:
        raise NotImplementedError("multi-hop neighbors — use sql() with SHORTEST")

    # Bundle K3 (rewritten plain-SQL, Phase B of the duckpgq retirement):
    # the 4 arms (out/in x BelongsTo/HasCompany) as one UNION ALL of JOINs
    # over the materialised e_* tables. Same (dir, other, label) shape per
    # arm; the final set-dedup + sort (Bundle F3) is unchanged.
    r = con.execute(
        """
        SELECT 'out' AS dir, v_s.name AS other, 'BelongsTo' AS label
        FROM e_belongs e
        JOIN v_node v_c ON v_c.id = e.company_name
        JOIN v_node v_s ON v_s.id = e.sector_name
        WHERE v_c.name = ?
        UNION ALL
        SELECT 'out', v_c.name, 'HasCompany'
        FROM e_has e
        JOIN v_node v_s ON v_s.id = e.sector_name
        JOIN v_node v_c ON v_c.id = e.company_name
        WHERE v_s.name = ?
        UNION ALL
        SELECT 'in', v_c.name, 'BelongsTo'
        FROM e_belongs e
        JOIN v_node v_c ON v_c.id = e.company_name
        JOIN v_node v_s ON v_s.id = e.sector_name
        WHERE v_s.name = ?
        UNION ALL
        SELECT 'in', v_s.name, 'HasCompany'
        FROM e_has e
        JOIN v_node v_s ON v_s.id = e.sector_name
        JOIN v_node v_c ON v_c.id = e.company_name
        WHERE v_c.name = ?
        """,
        [entity] * 4,
    ).fetchall()
    # Dedup (Bundle F3): inverse edge types (BelongsTo vs HasCompany) can
    # emit the same (dir, other, label) tuple twice when both directions are
    # materialised. peers()/group_siblings() already dedup via set(); this
    # brings neighbors() in line. Sorted for stable CLI output.
    return sorted({(d, o, label) for (d, o, label) in r})


def shortest_path(
    con: duckdb.DuckDBPyConnection,
    src: str,
    dst: str,
    max_hops: int = 5,
    edge_label: str | None = "BelongsTo",
    as_of: str | None = None,
) -> list[tuple[str, int]] | None:
    """Shortest path src → dst via the given edge label (level-by-level BFS).

    sql_capability_unlocks B2: the recursive-CTE walk over the attached
    ``fin.graph_edges`` table is replaced by a BFS over the materialised
    undirected adjacency ``e_all_und``. The old CTE materialised every
    simple path ≤ max_hops before ``ORDER BY depth LIMIT 1`` picked one —
    multi-second at hops=5, unbounded at hops=10. BFS touches each edge
    once per level: O(max_hops · (V + E)), with true hop-shortest
    semantics guaranteed by construction (layer order) rather than
    approximated after full enumeration. ``_shortest_path_cte`` survives
    below as the small-fixture oracle the equivalence tests compare
    against.

    Returns a list of (vertex_name, hop_index) tuples from src to dst
    (inclusive), or None if no path within max_hops.

    ``edge_label`` restricts traversal to that edge type (resolved via
    EDGE_REGISTRY); ``None`` or an unrecognized label means no filter —
    traverses all edge types. ``as_of`` filters each hop temporally (valid_from/valid_to
    window must contain the date; NULL valid_from is always-valid).

    csr_substrate (vault_scaling B-A, 2026-09-26): UNFILTERED queries
    (``edge_label=None, as_of=None``) route through the CSR lane
    (``csr.try_shortest_path``) when the connection's
    ``_build_meta.generation`` matches the CSR manifest — measured
    0.15-0.26 ms vs 12-76 ms for this SQL BFS (≫ the >2× promotion
    crossover). The lane is structure-only: ANY filter falls through to
    the SQL path below, and a stale/missing/mismatched CSR falls back
    loudly-quietly (fresh=False → SQL, never an error). Determinism:
    BFS visits neighbors in ascending sorted-id order, identical to the
    SQL path's layer order for hop-shortest semantics.

    csr_lane_remediation S1 (2026-09-28): this signature's default
    ``edge_label`` is a *recognised* label ("BelongsTo"), so it is a
    FILTER and the gate above was never true for the production callers —
    the lane was dead in production while the docs advertised the
    promotion. Both the API route and the ``shortest`` CLI now pass
    ``edge_label=None`` explicitly (the API docstring has always promised
    "all edge types (undirected)"), so the lane actually fires.
    **Do not reintroduce a filter default at either production call site
    (the ``app.py`` route or the ``shortest`` CLI subcommand)** — omitting
    ``edge_label=None`` silently disables the fast path. Changing this
    signature's default to ``None`` is a separate, API-visible behaviour
    change and is NOT covered by S1. ``as_of``-filtered calls stay on SQL
    by design.
    """
    if edge_label is None and as_of is None:
        try:
            from helpers.graph import csr as _csr

            result, fresh = _csr.try_shortest_path(con, src, dst, max_hops=max_hops)
            if fresh:
                return result
        except Exception as e:  # noqa: BLE001  # advisory lane; SQL never blocked
            print(
                f"csr lane: unavailable ({type(e).__name__}: {str(e)[:80]})",
                file=sys.stderr,
            )
    return _shortest_path_bfs(con, src, dst, max_hops, edge_label=edge_label, as_of=as_of)


def _bfs_step_where(edge_label: str | None, as_of: str | None) -> tuple[str, list]:
    """Per-query WHERE fragments + binds for one BFS step.

    edge_label resolves via EDGE_REGISTRY; None or an unrecognized label =
    no filter (the historical behaviour). The temporal window reads
    e_all_und's carried validity columns.
    """
    params: list = []
    clauses = ""
    if edge_label is not None:
        reg = EDGE_REGISTRY_BY_LABEL.get(edge_label)
        if reg is not None:
            clauses += " AND e.edge_type = ?"
            params.append(reg["edge_type"])
    iso = _normalise_as_of(as_of)
    if iso is not None:
        clauses += (
            " AND (e.valid_from IS NULL OR e.valid_from <= ?)"
            " AND (e.valid_to IS NULL OR e.valid_to >= ?)"
        )
        params.extend([iso, iso])
    return clauses, params


def _shortest_path_bfs(
    con: duckdb.DuckDBPyConnection,
    src: str,
    dst: str,
    max_hops: int,
    edge_label: str | None = None,
    as_of: str | None = None,
) -> list[tuple[str, int]] | None:
    """BFS over ``e_all_und`` — the primary shortest-path implementation.

    Mechanics (pinned by the sql_capability_unlocks review): ONE temp
    table, ``_bfs_parents``, carries every discovered node with its BFS
    level (visited reaches ~1.2k nodes, so a ``?``-list bind is the
    wrong shape — ``NOT EXISTS`` against a temp table scales and stays
    in SQL); it is the visited set AND its newest level is the frontier,
    so a hop costs two statements -- on a served store each statement is
    a wire round trip. Each discovered node's parent is picked
    deterministically (``MIN(a_id)``) so path reconstruction is stable
    across runs; level 0 expands src, resolved from ``v_node`` by name.

    Contract pins mirroring the old CTE: ``src == dst`` → ``[(src, 0)]``
    when src is known; unknown src/dst → None; unreachable dst → None (a
    full-graph traversal — bounded by construction, which the enumeration
    CTE was not).

    All value interpolations are bind parameters (Part C): endpoint
    names, edge_type, and the validated as_of date never touch the SQL
    text, so the ``_CONTROL_RE`` NUL-crack class cannot reach this path.
    """
    hops = int(max_hops)
    if hops < 0:
        raise ValueError("max_hops must be >= 0")

    # One lookup for both endpoints (a served store pays a wire round trip
    # per statement, ~10 ms).
    ids = dict(
        con.execute("SELECT name, id FROM v_node WHERE name IN (?, ?)", [src, dst]).fetchall()
    )
    src_id, dst_id = ids.get(src), ids.get(dst)
    if src_id is None or dst_id is None:
        return None
    src_name, dst_name = src, dst

    if src_id == dst_id:
        return [(src_name, 0)]
    if hops == 0:
        return None

    step_where, params = _bfs_step_where(edge_label, as_of)

    # ONE temp table (2026-12-13, served-store round-trip cut): the parents
    # tree carries the BFS level, so it IS the visited set (``NOT EXISTS``
    # against it) and its newest level IS the frontier. Two statements per
    # hop (insert the level, read its size + dst hit) where the old shape
    # issued six across four tables -- 58 statements -> 19 on the bench's
    # 8-hop unreachable case, all of them wire round trips.
    try:
        con.execute(
            "CREATE OR REPLACE TEMP TABLE _bfs_parents "
            "(id BIGINT PRIMARY KEY, parent BIGINT, level INTEGER NOT NULL)"
        )
        for level in range(hops):
            # level 0 expands src alone (src keeps no parents row -- the
            # reconstruction walk terminates on that); every later level
            # expands the previous level, i.e. the frontier.
            if level:
                frontier, front_param = "(SELECT id FROM _bfs_parents WHERE level = ?)", level - 1
            else:
                frontier, front_param = "(SELECT ?::BIGINT AS id)", src_id
            # ``e.b_id <> src``: src has no parents row (the walk terminator),
            # so the NOT EXISTS gate cannot exclude it and its neighbours
            # would re-discover it one level down -- a parent cycle.
            con.execute(
                f"""
                INSERT INTO _bfs_parents
                SELECT e.b_id AS id, MIN(e.a_id) AS parent, ? AS level
                FROM e_all_und e
                WHERE e.a_id IN {frontier}
                  AND e.b_id <> ?
                  AND NOT EXISTS (SELECT 1 FROM _bfs_parents v
                                  WHERE v.id = e.b_id){step_where}
                GROUP BY e.b_id
                """,  # noqa: S608  # ?-bound (adjudicated cluster, S13)
                [level, front_param, src_id, *params],
            )
            row = con.execute(
                "SELECT count(*), coalesce(bool_or(id = ?), false) "
                "FROM _bfs_parents WHERE level = ?",
                [dst_id, level],
            ).fetchone()
            if row is None:  # aggregate always yields a row; guard for the Optional type
                return None
            size, found = row
            if found:
                return _bfs_reconstruct(con, src_name, dst_id, dst_name)
            if not size:
                return None  # walk exhausted — no path exists
    finally:
        con.execute("DROP TABLE IF EXISTS temp._bfs_parents")
    return None


def _bfs_reconstruct(
    con: duckdb.DuckDBPyConnection, src_name: str, dst_id: int, dst_name: str
) -> list[tuple[str, int]]:
    """Walk ``_bfs_parents`` from dst back to src; emit (name, hop) pairs.

    src has no parent row (it was seeded, never discovered), so the chain
    terminates exactly at src. Parents form a BFS tree rooted at src —
    strictly decreasing level — so the walk cannot loop.
    """
    seq: list[str] = []
    node = dst_id
    while True:
        row = con.execute(
            """
            SELECT p.parent, v.name
            FROM _bfs_parents p
            JOIN v_node v ON v.id = p.parent
            WHERE p.id = ?
            """,
            [node],
        ).fetchone()
        if row is None:
            break
        node, name = row
        seq.append(name)
    seq.reverse()  # [src, ..., parent(dst)]
    seq.append(dst_name)  # [src, ..., dst]
    return [(name, hop) for hop, name in enumerate(seq)]


def _walk_edges_sql(con: duckdb.DuckDBPyConnection) -> str:
    """``SELECT source, target, edge_type, valid_from, valid_to`` over the
    attached SQLite DB, honouring the sector-membership projection.

    part_of/has_company retirement (2026-10-19): those two types have no
    ``fin.graph_edges`` rows any more — membership is canonical in the
    hyperedges. Anything that walks the RAW SQLite edge table (this test
    oracle, and any future raw consumer) therefore has to union the
    projected pair back in, or it silently walks a graph missing every
    sector hop. ``e_dir``/``e_all_und`` already do this via
    ``_materialise_walk_substrate``; this is the same contract expressed
    as inline SQL.

    Returns SQL for a subquery with the columns the callers JOIN on. When
    the incidence store is absent (a pre-retirement restore) the union
    contributes nothing and the query is the plain dyad read.
    """
    return """
        SELECT source, target, edge_type, valid_from, valid_to
        FROM fin.graph_edges
        UNION ALL
        SELECT hi.entity_name, he.label, 'part_of',
               hi.valid_from, hi.valid_to
        FROM fin.hyper_incidences hi
        JOIN fin.hyper_edges he ON he.id = hi.edge_id
        WHERE he.edge_type = 'sector'
        UNION ALL
        SELECT he.label, hi.entity_name, 'has_company',
               hi.valid_from, hi.valid_to
        FROM fin.hyper_incidences hi
        JOIN fin.hyper_edges he ON he.id = hi.edge_id
        WHERE he.edge_type = 'sector'
    """


def _shortest_path_cte(
    con: duckdb.DuckDBPyConnection,
    src: str,
    dst: str,
    max_hops: int = 5,
    edge_label: str | None = None,
    as_of: str | None = None,
) -> list[tuple[str, int]] | None:
    """Recursive-CTE shortest-path walk (TEST ORACLE — not production).

    sql_capability_unlocks B2 retired this from the production path: it
    enumerates every simple path ≤ max_hops over the attached SQLite
    ``fin.graph_edges`` before picking one, which is the multi-second
    latency bomb ``_shortest_path_bfs`` replaces. Kept because the
    equivalence tests (tests/test_graph.py) use it as the oracle on small
    fixtures, where its cost is irrelevant and its independence from the
    BFS implementation is the point.

    Walks graph_edges directly as an undirected adjacency matrix and
    returns the full vertex sequence.

    `edge_label` restricts traversal to the requested edge type (matching
    the native path's semantics). Resolved via EDGE_REGISTRY (label →
    edge_type). None or an unrecognized label means no filter — traverses
    all edge types (the historical behavior for unknown labels).

    `as_of` filters each hop: edges whose valid_from/valid_to window does
    not contain the as_of date are excluded. NULL valid_from is treated as
    always-valid.
    """
    # Resolve edge_label → edge_type for the WHERE filter. An unrecognized
    # label (or None) means "traverse all edge types" — the historical
    # behavior when the caller passes an unknown label.
    edge_type_clause = ""
    if edge_label is not None:
        reg = EDGE_REGISTRY_BY_LABEL.get(edge_label)
        if reg is not None:
            edge_type_clause = f" AND ge.edge_type = {_lit(reg['edge_type'])}"

    # Build the temporal predicate against fin.graph_edges. The recursive
    # walk JOINs on ge.source / ge.target, so the filter goes in the JOIN's
    # WHERE clause.
    iso = _normalise_as_of(as_of)
    temporal_clause = ""
    if iso is not None:
        temporal_clause = (
            f" AND (ge.valid_from IS NULL OR ge.valid_from <= '{iso}')"
            f" AND (ge.valid_to IS NULL OR ge.valid_to >= '{iso}')"
        )
    # The walk edges are MATERIALISED into a CTE before the recursion.
    # Inline (`JOIN (<union>) ge`) made DuckDB 2.0.0 raise an INTERNAL
    # "dict-surviving cache: global dictionary column 0 changed identity"
    # error once the attached SQLite grew past ~60k graph_edges rows
    # (observed on the 2026-11-12 store; older restores pass). The
    # materialised form keeps the same rows and the same temporal /
    # edge_type filters, and also stops the attached SQLite being
    # re-scanned on every recursion step.
    query = f"""
    WITH RECURSIVE
      walk_edges AS MATERIALIZED (
{_walk_edges_sql(con)}
      ),
      walk(node, depth, path) AS (
        SELECT name, 0, name AS path
        FROM fin.entities
        WHERE name = {_lit(src)}
      UNION ALL
        SELECT
            CASE WHEN ge.source = w.node THEN ge.target ELSE ge.source END,
            w.depth + 1,
            w.path || '||' ||
              CASE WHEN ge.source = w.node THEN ge.target ELSE ge.source END
        FROM walk w
        JOIN walk_edges ge
          ON (ge.source = w.node OR ge.target = w.node){edge_type_clause}{temporal_clause}
        WHERE w.depth < {int(max_hops)}
          -- Cycle guard (Bundle F1): token-exact membership test, NOT a
          -- substring `instr()` (which falsely matched "ITC" inside
          -- "ITC Infotech" and pruned valid paths). Path is '||'-delimited,
          -- so string_to_array gives the vertex list and array_contains is
          -- exact-token comparison.
          AND NOT array_contains(
              string_to_array(w.path, '||'),
              CASE WHEN ge.source = w.node THEN ge.target ELSE ge.source END
          )
    )
    SELECT path, depth FROM walk WHERE node = {_lit(dst)}
    ORDER BY depth LIMIT 1
    """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
    r = con.execute(query).fetchall()
    if not r:
        return None
    path_str, hops = r[0]
    nodes = path_str.split("||")
    return [(n, i) for i, n in enumerate(nodes)]


def sql(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """Run an arbitrary SQL query (typically with GRAPH_TABLE) and return rows."""
    return con.execute(query).fetchall()


def find_cycles(
    con: duckdb.DuckDBPyConnection,
    *,
    max_hops: int = 4,
    edge_label: str | None = None,
    limit: int = 100,
) -> list[list[str]]:
    """Find cycles in the directed graph (Bundle G3 — diagnostic helper).

    A cycle is a directed path ``A -> ... -> A`` of length 2..max_hops (a
    self-loop is impossible — graph_edges has CHECK (source != target)).
    Returns a list of cycles, each as the list of vertices visited in order
    (start vertex repeated at the end), e.g. ``[['A', 'B', 'C', 'A']]``.

    Unlike ``_shortest_path_cte`` (undirected, prunes cycles), this walks
    edges in their stored direction so a true directional cycle is required
    — ``A -> B`` plus ``B -> A`` (two directed rows) is a 2-cycle, but a
    single symmetric row ``A -> B`` with no return edge is NOT.

    Relevant for sanity-checking edges that are logically directed but could
    be mistakenly doubled: ``same_group``, ``co_mentioned_in`` are declared
    ``symmetric=1`` and stored as one directed row per pair (alphabetical),
    so they should produce NO cycles. ``acquired`` is strictly acyclic by
    definition — any cycle here is a data bug. The VIGIL two-way lanes
    (2026-09-22, completed.md #268) are the documented exception:
    ``supplier_to`` / ``subsidiary_of`` / ``jv_with`` store EXPLICIT
    both-direction rows ("two-way, amounts in properties"), so mutual
    pairs and triangles are storage convention, not bugs — the
    live-invariants acyclicity test skips those labels (and SemanticPeer)
    instead of asserting on them.

    Args:
      max_hops: cycle length cap (2..max_hops). Default 4 keeps the walk
        bounded on the 1070-node graph. Larger values explode combinatorially.
      edge_label: restrict to one edge type (e.g. 'SubsidiaryOf'). None =
        traverse all edge types.
      limit: cap on the number of cycles returned (default 100). The walk
        is bounded by max_hops but a dense subgraph can still emit many.

    Returns:
      List of cycles (each a vertex list, start repeated at end). Empty if
      the graph (or the filtered subgraph) is acyclic.
    """
    if max_hops < 2:
        raise ValueError("max_hops must be >= 2 (self-loops are schema-forbidden)")
    if max_hops > 6:
        raise ValueError("max_hops > 6 is combinatorially explosive; lower the cap")

    # Bind-parameter filter (Part C). An unrecognized label deliberately
    # yields no cycles (no edges match) — RETURN [], don't fall through to
    # an unfiltered walk: the only caller is the CLI `cycles` arm with
    # free-text --edge-label, and a typo'd label silently reporting
    # full-graph cycles is worse than an honest empty result.
    params: list = []
    type_clause = ""
    if edge_label is not None:
        reg = EDGE_REGISTRY_BY_LABEL.get(edge_label)
        if reg is None:
            return []
        type_clause = " AND e.edge_type = ?"
        params.append(reg["edge_type"])

    # Seed every node from v_node, then walk e_dir (stored direction) by
    # vertex id, carrying the name alongside for the path string — the
    # materialised directed substrate gives the ~2.9x constant factor over
    # the attached fin.graph_edges scan this walk used to pay per step
    # (sql_capability_unlocks B1). A cycle closes when an edge leads back
    # to the START node at depth >= 1.
    #
    # The cycle guard is subtler than the undirected walk's: we MUST allow the
    # closing edge (target == start) so the cycle can complete, but still
    # prevent the walk from revisiting any INTERMEDIATE vertex (which would
    # make the cycle non-simple). So the guard excludes start from the
    # visited-set: "target is not in path, UNLESS target is the start node
    # (the closing hop) AND depth >= 1 (can't close at depth 0)".
    query = f"""
    WITH RECURSIVE walk(start, start_id, node, node_id, depth, path) AS (
        SELECT v.name, v.id, v.name, v.id, 0, v.name FROM v_node v
      UNION ALL
        SELECT
            w.start,
            w.start_id,
            vb.name,
            e.b_id,
            w.depth + 1,
            w.path || '||' || vb.name
        FROM walk w
        JOIN e_dir e ON e.a_id = w.node_id{type_clause}
        JOIN v_node vb ON vb.id = e.b_id
        WHERE w.depth < ?
          -- Token-exact guard (same primitive as the undirected walks / F1).
          -- Allow the closing hop back to `start`; forbid revisiting any
          -- other vertex already on the path (keeps cycles simple).
          AND (
              e.b_id = w.start_id
              OR NOT array_contains(string_to_array(w.path, '||'), vb.name)
          )
          -- Once a cycle has closed (we are back at `start` at depth >= 1)
          -- stop extending: re-entering `start` and walking further would
          -- produce non-simple closed walks (vertices revisited). Each simple
          -- cycle is still enumerated once per starting vertex via its own
          -- seed row, so completeness is preserved.
          AND (w.depth = 0 OR w.node != w.start)
    )
    -- A closed cycle: current node is back at the start, at depth >= 2
    -- (depth 1 would be a self-loop, which CHECK (source != target) forbids).
    SELECT path FROM walk
    WHERE depth >= 2 AND node = start
    LIMIT ?
    """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
    rows = con.execute(query, params + [int(max_hops), int(limit)]).fetchall()
    return [r[0].split("||") for r in rows]


def cyclic_components(
    con: duckdb.DuckDBPyConnection,
    *,
    edge_label: str | None = None,
) -> list[list[str]]:
    """Member names of the strongly connected components with >= 2 nodes.

    Bundle G3 companion to :func:`find_cycles` for cycle EXISTENCE: a
    directed cycle of any length exists in a type subgraph iff a strongly
    connected component has >= 2 members (self-loops are schema-forbidden —
    ``graph_edges CHECK (source != target)``). SCC is O(V + E) where the
    walk is exponential in depth, which matters on the dense derived
    labels: on the 2026-11-30 store one ``find_cycles`` call over
    co_mentioned_in (12,095 rows) cost 17.75 s while SCC does every label
    in < 35 ms (graph_traversal_test_lanes S1; live parity with the walk
    verified on the 12 asserted + 5 skipped labels).

    Returns each cyclic component's member names sorted, components
    ordered by first member; empty list = acyclic (or no edges). An
    unrecognized label yields no cycles (no edges match), mirroring
    ``find_cycles``. Directed semantics match the walk — ``e_dir`` stored
    direction, so a single symmetric row is not a cycle. Use
    ``find_cycles`` when the cycle paths themselves are wanted (the CLI
    ``cycles`` diagnostic does).
    """
    type_clause = ""
    params: list = []
    if edge_label is not None:
        reg = EDGE_REGISTRY_BY_LABEL.get(edge_label)
        if reg is None:
            return []  # unrecognized label: no edges match, same as find_cycles
        type_clause = " WHERE e.edge_type = ?"
        params.append(reg["edge_type"])
    rows = con.execute(
        """
        SELECT e.a_id, va.name, e.b_id, vb.name
        FROM e_dir e
        JOIN v_node va ON va.id = e.a_id
        JOIN v_node vb ON vb.id = e.b_id
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + type_clause,
        params,
    ).fetchall()
    if not rows:
        return []

    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import connected_components

    import numpy as np

    index: dict[str, int] = {}
    a_idx: list[int] = []
    b_idx: list[int] = []
    for _a_id, a_name, _b_id, b_name in rows:
        a_idx.append(index.setdefault(a_name, len(index)))
        b_idx.append(index.setdefault(b_name, len(index)))
    graph = csr_matrix(
        ([1] * len(rows), (a_idx, b_idx)), shape=(len(index), len(index)), dtype=np.int8
    )
    _, labels = connected_components(csgraph=graph, directed=True, connection="strong")
    members: dict[int, list[str]] = {}
    for name, i in index.items():
        members.setdefault(int(labels[i]), []).append(name)
    return sorted(sorted(v) for v in members.values() if len(v) >= 2)


# --------------------------------------------------------------------------- #
# Phase 2 wrappers — multi-hop / multi-label queries
# --------------------------------------------------------------------------- #
@_with_generation_cache
def peers(con: duckdb.DuckDBPyConnection, company: str, as_of: str | None = None) -> list[str]:
    """Companies that compete with the given company (symmetric).

    Returns a sorted list of competitor names. Empty if no competes_with
    edges are populated for this company. `as_of` filters temporally (NULL
    valid_from is treated as always-valid).
    """
    r = con.execute(
        """
        SELECT CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END AS peer
        FROM e_competes e
        JOIN v_node v_a ON v_a.id = e.a_name
        JOIN v_node v_b ON v_b.id = e.b_name
        WHERE (v_a.name = ? OR v_b.name = ?)
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [company, company, company],
    ).fetchall()
    return sorted({row[0] for row in r})


@_with_generation_cache
def jv_partners(
    con: duckdb.DuckDBPyConnection, company: str, as_of: str | None = None
) -> list[tuple[str, str]]:
    """JV partners of the given company.

    Returns a sorted list of (partner_name, venture_name) tuples.
    `as_of` filters temporally (NULL valid_from is treated as always-valid).
    """
    r = con.execute(
        """
        SELECT CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END AS partner,
               COALESCE(json_extract_string(e.properties, 'venture'), '') AS venture
        FROM e_jv e
        JOIN v_node v_a ON v_a.id = e.a_name
        JOIN v_node v_b ON v_b.id = e.b_name
        WHERE (v_a.name = ? OR v_b.name = ?)
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [company, company, company],
    ).fetchall()
    # Bundle F4: json extraction pushed down to DuckDB (json_extract_string).
    # Missing key -> NULL -> '' via COALESCE. Malformed JSON now raises
    # (previously the bare `except Exception` silently masked it as ''). This
    # is the data-quality win: a bad row is surfaced instead of hidden.
    return sorted((partner, venture) for partner, venture in r)


def group_siblings(
    con: duckdb.DuckDBPyConnection, company: str, as_of: str | None = None
) -> list[str]:
    """Companies in the same promoter group as `company` (symmetric).

    `as_of` filters temporally (NULL valid_from is treated as always-valid).
    """
    r = con.execute(
        """
        SELECT CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END AS sibling
        FROM e_group e
        JOIN v_node v_a ON v_a.id = e.a_name
        JOIN v_node v_b ON v_b.id = e.b_name
        WHERE (v_a.name = ? OR v_b.name = ?)
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [company, company, company],
    ).fetchall()
    return sorted({row[0] for row in r})


def acquisitions(
    con: duckdb.DuckDBPyConnection, acquirer: str, as_of: str | None = None
) -> list[tuple[str, str]]:
    """Companies acquired by `acquirer`.

    Returns sorted list of (acquired_name, year_str_or_empty).
    `as_of` filters temporally (NULL valid_from is treated as always-valid).
    """
    r = con.execute(
        """
        SELECT v_b.name AS acquired, e.year AS year
        FROM e_acquired e
        JOIN v_node v_a ON v_a.id = e.acquirer_name
        JOIN v_node v_b ON v_b.id = e.target_name
        WHERE v_a.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [acquirer],
    ).fetchall()
    # Bundle L2: `year` is a typed column on e_acquired (projected from
    # properties JSON once at materialise time), so this read is now a
    # direct column access — no per-row json_extract_string. Pre-L2 this
    # did COALESCE(json_extract_string(e.properties, 'year'), '') per row.
    return sorted((acquired, year) for acquired, year in r)


def subsidiary_of_company(
    con: duckdb.DuckDBPyConnection, company: str, as_of: str | None = None
) -> str | None:
    """Parent company of `company` via SubsidiaryOf, or None.

    Inverse-direction lookup: matches the edge where `company` is the
    `subsidiary_name` (source) and returns the `parent_name` (target).
    `as_of` filters temporally (NULL valid_from is treated as always-valid).
    """
    r = con.execute(
        """
        SELECT v_b.name AS parent
        FROM e_subsidiary e
        JOIN v_node v_a ON v_a.id = e.subsidiary_name
        JOIN v_node v_b ON v_b.id = e.parent_name
        WHERE v_a.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + _as_of_predicate(as_of),
        [company],
    ).fetchall()
    return r[0][0] if r else None


def suppliers_and_customers(
    con: duckdb.DuckDBPyConnection,
    company: str,
    as_of: str | None = None,
) -> tuple[list[str], list[str]]:
    """(suppliers_of_company, customers_of_company).

    Supply-chain edges are stored under two inverse labels:
      - SuppliesTo:  supplier → customer
      - CustomerOf:  customer → supplier  (the same fact, opposite viewpoint)

    So a company's suppliers are:
      (a) sources of incoming `SuppliesTo` edges, UNION
      (b) destinations of outgoing `CustomerOf` edges.
    And its customers are:
      (a) destinations of outgoing `SuppliesTo` edges, UNION
      (b) sources of incoming `CustomerOf` edges.

    `as_of` filters temporally across all four queries (NULL valid_from is
    treated as always-valid).
    """
    pred = _as_of_predicate(as_of)
    # Bundle K3 (rewritten plain-SQL, Phase B of the duckpgq retirement):
    # the 4 arms as one UNION ALL of JOINs over e_supplier/e_customer with a
    # `role` discriminator. The four arms mirror the original logic:
    #   suppliers = incoming SuppliesTo ∪ outgoing CustomerOf
    #   customers = outgoing SuppliesTo ∪ incoming CustomerOf
    # Bucket into two sets in Python (same dedup the old code did).
    r = con.execute(
        """
        SELECT 'supplier' AS role, v_a.name AS x
        FROM e_supplier e
        JOIN v_node v_a ON v_a.id = e.supplier_name
        JOIN v_node v_b ON v_b.id = e.customer_name
        WHERE v_b.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
        UNION ALL
        SELECT 'supplier', v_b.name
        FROM e_customer e
        JOIN v_node v_a ON v_a.id = e.customer_name
        JOIN v_node v_b ON v_b.id = e.supplier_name
        WHERE v_a.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
        UNION ALL
        SELECT 'customer', v_b.name
        FROM e_supplier e
        JOIN v_node v_a ON v_a.id = e.supplier_name
        JOIN v_node v_b ON v_b.id = e.customer_name
        WHERE v_a.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
        UNION ALL
        SELECT 'customer', v_a.name
        FROM e_customer e
        JOIN v_node v_a ON v_a.id = e.customer_name
        JOIN v_node v_b ON v_b.id = e.supplier_name
        WHERE v_b.name = ?
        """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred,
        [company] * 4,
    ).fetchall()
    suppliers: set[str] = set()
    customers: set[str] = set()
    for role, name in r:
        (suppliers if role == "supplier" else customers).add(name)
    return sorted(suppliers), sorted(customers)


def company_neighbors_bundle(
    con: duckdb.DuckDBPyConnection,
    company: str,
    as_of: str | None = None,
) -> dict:
    """One-round-trip ego-network bundle for a company.

    Coalesces sector_of, peers, jv_partners, group_siblings, acquisitions,
    subsidiary_of_company, and suppliers_and_customers into a single UNION ALL
    of GRAPH_TABLE blocks (10 arms: the 7 wrappers' labels plus the inverse
    direction for SuppliesTo / CustomerOf that supplies the supplier/customer
    split). ~5x faster than the 7-serial-wrapper form (~9ms vs ~45ms measured
    on the live graph) — one trip through duckpgq's planner instead of seven.

    Returns a dict with the same keys and value shapes that
    ``_company_neighbors_bundle`` in app.py assembles today, so the JSON
    response is byte-identical:

      - ``sector``            : str | None   (first BelongsTo target)
      - ``peers``             : list[str]    (sorted, deduped)
      - ``jv_partners``       : list[{"partner", "venture"}]  (sorted)
      - ``group_siblings``    : list[str]    (sorted, deduped)
      - ``acquired``          : list[{"name", "year"}]        (sorted)
      - ``subsidiary_of``     : str | None   (first SubsidiaryOf target)
      - ``suppliers``         : list[str]    (sorted, deduped across both labels)
      - ``customers``         : list[str]    (sorted, deduped across both labels)

    `as_of` (ISO date / year / None) threads the same temporal filter into every
    arm; NULL valid_from is treated as always-valid, matching each wrapper.

    Direction handling preserves each wrapper's exact semantics:
      - BelongsTo    (c→s, company=c)              → sector
      - CompetesWith (symmetric)                    → peer
      - JvWith       (symmetric)                    → jv_partner  (+ props.venture)
      - SameGroup    (symmetric)                    → group_sibling
      - AcquiredBy   (a→b, company=a)               → acquired    (+ props.year)
      - SubsidiaryOf (a→b, company=a)               → parent
      - SuppliesTo   (company=b incoming → supplier; company=a outgoing → customer)
      - CustomerOf   (company=a → supplier; company=b incoming → customer)

    The individual wrappers (sector_of, peers, ...) remain the source of truth
    and stay exported for callers that need just one relation (notably the
    /api/graph/peers/<name> route and the CLI).
    """
    pred = _as_of_predicate(as_of)
    # Phase B of the duckpgq retirement: the 10 arms are plain-SQL JOINs over
    # the materialised e_* tables (same rows fin_graph was declared from).
    # Each arm projects a uniform (kind, other, props) shape so the UNION ALL
    # type-checks. NULL props for arms that don't need JSON. For JvWith /
    # AcquiredBy, Bundle K1 keeps the JSON extraction INSIDE DuckDB
    # (COALESCE(json_extract_string(...), '')); `year` is the typed column on
    # e_acquired (Bundle L2). Malformed JSON surfaces as a query error
    # instead of being masked as '' (F4 data-quality contract). The CAST on
    # the first arm pins the column type so NULLs in later arms don't widen
    # it ambiguously. Symmetric labels (CompetesWith/JvWith/SameGroup) match
    # both orientations via the CASE/WHERE-pair pattern; e_customer arms use
    # v_ct(customer)/v_sb(supplier) aliases.
    q = (
        """
    WITH bag AS (
      SELECT 'sector' AS kind, v_s.name AS other,
             CAST(NULL AS VARCHAR) AS props
      FROM e_belongs e
      JOIN v_node v_c ON v_c.id = e.company_name
      JOIN v_node v_s ON v_s.id = e.sector_name
      WHERE v_c.name = ? AND v_c.kind = 'company' AND v_s.kind = 'sector'
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'peer', CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END,
             CAST(NULL AS VARCHAR)
      FROM e_competes e
      JOIN v_node v_a ON v_a.id = e.a_name
      JOIN v_node v_b ON v_b.id = e.b_name
      WHERE (v_a.name = ? OR v_b.name = ?)
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'jv_partner', CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END,
             COALESCE(json_extract_string(e.properties, 'venture'), '')
      FROM e_jv e
      JOIN v_node v_a ON v_a.id = e.a_name
      JOIN v_node v_b ON v_b.id = e.b_name
      WHERE (v_a.name = ? OR v_b.name = ?)
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'group_sibling', CASE WHEN v_a.name = ? THEN v_b.name ELSE v_a.name END,
             CAST(NULL AS VARCHAR)
      FROM e_group e
      JOIN v_node v_a ON v_a.id = e.a_name
      JOIN v_node v_b ON v_b.id = e.b_name
      WHERE (v_a.name = ? OR v_b.name = ?)
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'acquired', v_b.name, e.year
      FROM e_acquired e
      JOIN v_node v_a ON v_a.id = e.acquirer_name
      JOIN v_node v_b ON v_b.id = e.target_name
      WHERE v_a.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'parent', v_b.name, CAST(NULL AS VARCHAR)
      FROM e_subsidiary e
      JOIN v_node v_a ON v_a.id = e.subsidiary_name
      JOIN v_node v_b ON v_b.id = e.parent_name
      WHERE v_a.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'supplier', v_a.name, CAST(NULL AS VARCHAR)
      FROM e_supplier e
      JOIN v_node v_a ON v_a.id = e.supplier_name
      JOIN v_node v_b ON v_b.id = e.customer_name
      WHERE v_b.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'supplier', v_sb.name, CAST(NULL AS VARCHAR)
      FROM e_customer e
      JOIN v_node v_ct ON v_ct.id = e.customer_name
      JOIN v_node v_sb ON v_sb.id = e.supplier_name
      WHERE v_ct.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'customer', v_b.name, CAST(NULL AS VARCHAR)
      FROM e_supplier e
      JOIN v_node v_a ON v_a.id = e.supplier_name
      JOIN v_node v_b ON v_b.id = e.customer_name
      WHERE v_a.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
      UNION ALL
      SELECT 'customer', v_ct.name, CAST(NULL AS VARCHAR)
      FROM e_customer e
      JOIN v_node v_ct ON v_ct.id = e.customer_name
      JOIN v_node v_sb ON v_sb.id = e.supplier_name
      WHERE v_sb.name = ?
      """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        + pred
        + """
    )
    SELECT kind, other, props FROM bag
    """  # noqa: S608  # ?-bound (adjudicated cluster, S13)
    )
    # Parameter order mirrors the arms above: sector 1, peer 3, jv 3,
    # group 3, acquired 1, parent 1, supplier 2, customer 2.
    rows = con.execute(q, [company] * 16).fetchall()

    # Bucket rows by kind, then unpack each bucket into its wrapper's shape.
    # Bundle K1: for jv_partner rows, `props` is the pre-extracted venture
    # string (DuckDB did the json_extract in the GRAPH_TABLE COLUMNS clause).
    # Bundle L2: for acquired rows, `props` is the typed `year` column on
    # e_acquired (projected from properties JSON once at materialise time —
    # no per-read json_extract). Both: no Python-side _json.loads + bare
    # except; malformed JSON surfaces as a query error (F4 data-quality
    # contract).
    by_kind: dict[str, list[tuple[str, str | None]]] = {}
    for kind, other, props in rows:
        by_kind.setdefault(kind, []).append((other, props))

    def _jv_list() -> list[dict]:
        out: list[dict] = []
        for partner, venture in by_kind.get("jv_partner", []):
            out.append({"partner": partner, "venture": venture or ""})
        return sorted(out, key=lambda d: (d["partner"], d["venture"]))

    def _acquired_list() -> list[dict]:
        out: list[dict] = []
        for name, year in by_kind.get("acquired", []):
            out.append({"name": name, "year": year or ""})
        return sorted(out, key=lambda d: (d["name"], d["year"]))

    sector_rows = by_kind.get("sector", [])
    parent_rows = by_kind.get("parent", [])
    return {
        "sector": sector_rows[0][0] if sector_rows else None,
        "peers": sorted({o for o, _ in by_kind.get("peer", [])}),
        "jv_partners": _jv_list(),
        "group_siblings": sorted({o for o, _ in by_kind.get("group_sibling", [])}),
        "acquired": _acquired_list(),
        "subsidiary_of": parent_rows[0][0] if parent_rows else None,
        "suppliers": sorted({o for o, _ in by_kind.get("supplier", [])}),
        "customers": sorted({o for o, _ in by_kind.get("customer", [])}),
    }


# --------------------------------------------------------------------------- #
# C-series: read-only analytical queries (C1, C3, C4).                        #
# These aggregate over the raw SQLite graph_edges table — they do NOT need     #
# the DuckDB property graph or duckpgq planner. Each is also exposed as an     #
# /api/graph/* endpoint.                                                        #
# --------------------------------------------------------------------------- #


def _c_series_duck_conn(conn) -> tuple[duckdb.DuckDBPyConnection, bool]:
    """Shared connection resolution for the C-series read-path wrappers.

    Returns ``(con, owned)``; *owned* marks a connection this helper
    opened — the caller closes it in its ``finally``. A passed-through
    DuckDB connection is never closed here (the owner's session
    projections must stay visible).

    graph_read_path_consolidation S2a: the wrappers previously ignored
    *conn* entirely and always opened the warm default cache, so test
    fixtures seeding a scratch SQLite store were silently queried against
    production data. Resolution order:

    - DuckDB connection → passthrough, owned=False.
    - sqlite3.Connection → resolve its file via ``PRAGMA database_list``;
      a NON-default store gets a fresh sibling ``<db>.duckdb`` build
      (fixture isolation). The production store (``DB_PATH``) falls
      through to the warm default — app.py may pass its long-lived
      production conn and a fresh rebuild there would be destructive.
    - None → warm default cache, read-write (TEMP + _resolve_edges need it).
    """
    import sqlite3

    from helpers.graph.query import connect as duck_connect

    if isinstance(conn, duckdb.DuckDBPyConnection):
        return conn, False
    if isinstance(conn, sqlite3.Connection):
        row = conn.execute("PRAGMA database_list").fetchone()
        db_path = Path(row[2]) if row else None
        if db_path is not None and Path(db_path) != DB_PATH:
            # Fixture isolation: build a sibling .duckdb for this scratch
            # store, then reuse it while warm (fresh=True on every call
            # rebuilds per request and breaks best-of-5 latency budgets —
            # test_api_availability_budgets /api/graph/co-mentions).
            # Rebuild only when the sqlite source is newer than the sibling
            # cache: fixture callers insert rows directly, which never bumps
            # db_meta.generation, so _is_warm alone cannot see the change
            # (test_wrapper_parity_fuzz caught stale sibling reads).
            sibling = db_path.with_suffix(".duckdb")
            fresh = True
            try:
                if (
                    sibling != db_path
                    and sibling.exists()
                    and sibling.stat().st_mtime_ns > db_path.stat().st_mtime_ns
                ):
                    fresh = False
            except OSError:
                fresh = True
            return (
                duck_connect(db_path=db_path, fresh=fresh, read_only=False),
                True,
            )
    return duck_connect(read_only=False), True


def _c_series_ro_conn(conn) -> tuple[duckdb.DuckDBPyConnection, bool]:
    """Read-only C-series connection resolution (graph_enhancement_roadmap A′).

    The C-series wrappers read the MATERIALISED ``e_*``/``v_*`` tables — no
    session projections — so the production default is a READ-ONLY connection
    through the duckdb_lock funnel: wire-attach when the store is quack-served
    (a file-mode read-only open conflicts with the server's RW lock under
    DuckDB 2.0 — only one process may hold the file RW and that seat belongs
    to the server), plain read-only file open otherwise. Scratch sqlite
    fixtures keep the RW sibling-build path from :func:`_c_series_duck_conn`
    (the build must materialise ``e_*`` before the read-only SQL can run).

    The production default goes through :func:`_c_series_kept_connection`
    (I7, sql_rust_duckdb_items_2026_12_11): one kept, generation-guarded
    wire handle amortises the ~0.5 s attach + extension loads across
    requests instead of paying them per call.

    Returns ``(con, owned)`` per the ``_c_series_duck_conn`` contract.
    """
    import sqlite3

    if isinstance(conn, duckdb.DuckDBPyConnection):
        return conn, False
    if isinstance(conn, sqlite3.Connection):
        row = conn.execute("PRAGMA database_list").fetchone()
        db_path = Path(row[2]) if row else None
        if db_path is not None and Path(db_path) != DB_PATH:
            # fixture store: materialise a sibling .duckdb (RW build), then
            # query it — the caller closes it via the owned flag.
            return _c_series_duck_conn(conn)
    return _c_series_kept_connection()


def co_mention_top(n: int = 20, conn=None) -> list[dict]:
    """C1: Top entities by co-mention participation.

    graph_enhancement_roadmap A′ (approach B, was deferred): reads the
    materialised ``e_comention`` table over a read-only connection —
    served-store compatible (wire attach under quack) with no session
    projections.

    Semantic re-base (parity-measured 2026-10-25): counts each entity's
    TOTAL pair participations (both ``a_name`` and ``b_name`` sides),
    matching the sqlite source of truth's any-side count. The old
    ``_edge_resolved`` metric counted only each pair's STORED ORIENTATION
    (src side) — arbitrary per row on the live store (one orientation per
    unordered pair; e.g. 360 ONE WAM b_side=0) — and additionally dropped
    rows whose partner name failed v_node resolution (Dhruv Consultancy:
    old 0 vs sqlite truth 5). Orientation-free counting is deterministic
    and matches ``graph_edges`` any-side counts exactly.
    """
    con, owned = _c_series_ro_conn(conn)
    try:
        rows = con.execute(
            """
            SELECT v.name AS entity, SUM(c) AS co_mentions
            FROM (
                SELECT a_name AS eid, COUNT(*) AS c FROM e_comention GROUP BY a_name
                UNION ALL
                SELECT b_name, COUNT(*) FROM e_comention GROUP BY b_name
            ) t
            JOIN v_node v ON v.id = t.eid
            GROUP BY v.id, v.name
            ORDER BY co_mentions DESC, entity
            LIMIT ?
        """,
            (n,),
        ).fetchall()
        return [{"entity": r[0], "co_mentions": r[1]} for r in rows]
    finally:
        if owned:
            con.close()


def cross_sector_bridges(conn=None) -> list[dict]:
    """C3: Cross-sector bridges — materialised reads (roadmap A′).

    S2b semantics unchanged from #438: sectors resolve from the CANONICAL
    hyper membership (``e_belongs`` — the materialised post-#418 incidence
    projection), NOT the single-valued ``v_node.sector_classification``:
    a dual-member company (Kuantum Papers -> Agriculture + Packaging)
    contributes one bridge group per (src sector, dst sector) pair.
    Same-sector pairs excluded per pair; DISTINCT membership guards against
    duplicate membership rows. Parity: 72/72 groups vs the #438
    session-projection implementation (2026-10-25).
    """
    con, owned = _c_series_ro_conn(conn)
    try:
        rows = con.execute("""
            SELECT edge_type, sa.name AS sector_a, sb.name AS sector_b, COUNT(*) AS n
            FROM (
                SELECT 'jv_with' AS edge_type, a_name AS s, b_name AS d FROM e_jv
                UNION ALL
                SELECT 'acquired', acquirer_name, target_name FROM e_acquired
            ) e
            JOIN (SELECT DISTINCT company_name, sector_name FROM e_belongs) ms
              ON ms.company_name = e.s
            JOIN (SELECT DISTINCT company_name, sector_name FROM e_belongs) md
              ON md.company_name = e.d
            JOIN v_node sa ON sa.id = ms.sector_name
            JOIN v_node sb ON sb.id = md.sector_name
            WHERE sa.name <> sb.name
            GROUP BY edge_type, sa.name, sb.name
            ORDER BY n DESC, edge_type, sector_a, sector_b
        """).fetchall()
        return [
            {
                "edge_type": r[0],
                "sector_a": r[1],
                "sector_b": r[2],
                "count": r[3],
            }
            for r in rows
        ]
    finally:
        if owned:
            con.close()


def edges_by_year(conn=None) -> list[dict]:
    """C4: Temporal edge formation — materialised reads (roadmap A′).

    ``e_jv`` / ``e_acquired`` carry ``valid_from`` natively; the DATE→VARCHAR
    cast is the #438 2.0-typing fix, retained. Parity: 8/8 year buckets vs
    the session-projection implementation (2026-10-25).
    """
    con, owned = _c_series_ro_conn(conn)
    try:
        rows = con.execute("""
            SELECT year, edge_type, COUNT(*) AS n FROM (
                SELECT substr(CAST(valid_from AS VARCHAR), 1, 4) AS year,
                       'jv_with' AS edge_type
                FROM e_jv WHERE valid_from IS NOT NULL
                UNION ALL
                SELECT substr(CAST(valid_from AS VARCHAR), 1, 4), 'acquired'
                FROM e_acquired WHERE valid_from IS NOT NULL
            ) t
            GROUP BY year, edge_type
            ORDER BY year, edge_type
        """).fetchall()
        return [{"year": r[0], "edge_type": r[1], "count": r[2]} for r in rows]
    finally:
        if owned:
            con.close()


# --------------------------------------------------------------------------- #
# P2.5 - Vector similarity search (DuckDB VSS scalar functions)               #
# --------------------------------------------------------------------------- #
@_with_generation_cache
def semantic_neighbors(
    con: duckdb.DuckDBPyConnection,
    company: str,
    k: int = 10,
    metric: str = "cosine",
    cross_sector: bool = False,
    as_of: str | None = None,
) -> list[tuple[str, str, float]]:
    """Find companies with embeddings most similar to a given company.

    Requires a populated v_embeddings table (see helpers/graph/embeddings.py
    for population). Default cosine metric routes through the HNSW index
    (idx_v_embeddings_emb, metric='cosine') when it exists; cross_sector
    and the ip metric keep the exact scalar scan (no routed form — probe
    2026-11-06).

    Args:
        con: DuckDB connection (from connect()).
        company: Reference company name to find similar companies to.
        k: Number of nearest neighbors to return (default 10).
        metric: Distance metric -- "cosine" (default) or "ip"
                (inner product, for L2-normalized vectors).
        cross_sector: If True, exclude companies in the same
                sector_classification as company (finds cross-sector
                analogues). Default False.
        as_of: Currently unused -- kept for API symmetry with other wrappers.
                Temporal filtering of embeddings is not supported (embeddings
                are recomputed, not versioned).

    Returns:
        Sorted list of (company_name, sector_classification, similarity_score).
        Higher score = more similar. Empty list if no embeddings are populated
        or the reference company has no embedding.
    """
    # Clamp k to [0, inf) — DuckDB rejects negative LIMIT/OFFSET with a
    # BinderException ("LIMIT/OFFSET cannot be negative"), and k=0 is a
    # valid "return nothing" request. Fuzz-tested invariant (2026-08-09).
    k = max(0, int(k))

    try:
        _row = con.execute("SELECT COUNT(*) FROM v_embeddings").fetchone()
        n = _row[0] if _row is not None else 0
    except Exception:
        return []
    if n == 0:
        return []

    # Determine the embedding dimension at runtime.  The vss extension on
    # duckdb 1.5.4 does not accept variable-length FLOAT[] arrays in its
    # scalar functions -- only fixed-length FLOAT[N] matches.  We read the
    # dimension from the table so the cast is always correct.
    dim_row = con.execute("SELECT len(embedding) FROM v_embeddings LIMIT 1").fetchone()
    dim = dim_row[0] if dim_row else 0
    if dim == 0:
        return []

    if metric == "cosine" and not cross_sector:
        return _semantic_neighbors_cosine(con, company, k, dim)

    # Legacy exact single-query scan — ip always (no routed form, probe
    # 2026-11-06: only cosine-distance ORDER BY engages
    # idx_v_embeddings_emb), and cosine when cross_sector: that filter
    # must apply BEFORE LIMIT, which no routed single-level form does.
    if metric == "cosine":
        # Unit-norm vectors (local_embedder._normalize): l2-ASC ordering ==
        # cosine-DESC ordering, same exact ranking; score converted back via
        # cos = 1 - d*d/2 (note_knn_distance_ranking S3 — the distance scalar
        # is ~11x the cosine scalar at the 16.5k-note scale).
        sim_expr = "array_distance"
        direction = "ASC"
        filter_cond = "sim < 2"  # cos > 0 <=> d < 2 for unit vectors
        score_expr = "1 - ce.sim * ce.sim / 2"
    elif metric == "ip":
        sim_expr = "array_negative_inner_product"
        direction = "DESC"
        filter_cond = "sim < 0"
        score_expr = "ce.sim"
    else:
        raise ValueError("Unknown metric: " + repr(metric) + " (use cosine or ip)")

    # Part C (sql_capability_unlocks): the company name travels as a bind
    # parameter everywhere it appears (reference vector, self-exclusion,
    # cross-sector subquery) — _lit() interpolation is gone from this path,
    # so the _CONTROL_RE NUL-crack class can't reach it. dim/k/metric are
    # internal ints and schema-constant identifiers, safe by construction.
    ref_vec = "(SELECT embedding FROM v_embeddings WHERE company_name = ?)"

    sector_filter = ""
    if cross_sector:
        sector_filter = (
            " AND v.sector_classification != "
            "(SELECT sector_classification FROM v_node "
            "WHERE name = ? AND kind = 'company')"
        )

    # Interpolated parts are metric-whitelist identifiers (sim_expr /
    # filter_cond / direction), int casts (dim, k), or fixed subqueries
    # with ? binds (ref_vec, sector_filter); the company name never
    # touches the SQL text.
    query = (
        "SELECT v.name, v.sector_classification, " + score_expr + " "  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        "FROM ( "
        "  SELECT id, "
        "         "
        + sim_expr
        + "(CAST(embedding AS FLOAT["
        + str(dim)
        + "]), CAST("
        + ref_vec
        + " AS FLOAT["
        + str(dim)
        + "])) AS sim "
        "  FROM v_embeddings "
        "  WHERE company_name != ? "
        ") ce "
        "JOIN v_node v ON v.id = ce.id AND v.kind = 'company' "
        "WHERE ce.sim IS NOT NULL "
        "  AND " + filter_cond + " "
        "  " + sector_filter + " "
        "ORDER BY ce.sim " + direction + " "
        "LIMIT " + str(int(k))
    )

    # Bind order = ?-appearance order: ref_vec (inner CAST subquery),
    # self-exclusion, then the cross-sector subquery when enabled.
    params: list[str] = [company, company]
    if cross_sector:
        params.append(company)
    r = con.execute(query, params).fetchall()
    return [(row[0], row[1], row[2]) for row in r]


def _vec_literal(vec, dim: int) -> str:
    """Numeric FLOAT[N] literal for an embedding vector.

    Routing requirement, not style: the HNSW planner engages idx_*_emb
    only when the reference vector is a literal in the ORDER BY
    expression — a bound parameter or scalar subquery falls back to
    sequential scan (EXPLAIN probe 2026-11-06; same finding as
    vec_search._vec_literal). Values are repr()-formatted floats, so no
    corpus text ever reaches the SQL text.
    """
    return "[" + ", ".join(repr(float(x)) for x in vec) + "]::FLOAT[" + str(dim) + "]"


def _semantic_neighbors_cosine(
    con: duckdb.DuckDBPyConnection,
    company: str,
    k: int,
    dim: int,
) -> list[tuple[str, str, float]]:
    """Routed cosine leg of semantic_neighbors (graph_hnsw_next S1).

    One single-level query — the HNSW index serves ORDER BY
    array_cosine_distance(...) ASC only with a literal reference and no
    projection beyond the distance itself; joins and score conversion
    happen off the routed top-k. Score: array_cosine_distance d on
    unit vectors satisfies cos = 1 - d directly (the legacy L2 path
    converts via 1 - d*d/2 — same value, different distance family).
    Names resolve through v_node (kind='company') with the same
    INNER-JOIN semantics as the legacy form.
    """
    row = con.execute(
        "SELECT embedding FROM v_embeddings WHERE company_name = ?", [company]
    ).fetchone()
    if row is None or not row[0]:
        return []
    # HNSW routes on array_distance (l2) with the default l2 metric; cosine
    # distance does not engage idx_v_embeddings_emb. Vectors are unit-norm so
    # l2 ordering == cosine ordering; score converts via cos = 1 - d*d/2.
    cd = (
        "array_distance(CAST(embedding AS FLOAT["
        + str(dim)
        + "]), CAST("
        + _vec_literal(row[0], dim)
        + " AS FLOAT["
        + str(dim)
        + "]))"
    )
    # d < sqrt(2) is cos > 0 on unit vectors — pushed into the routed WHERE.
    rows = con.execute(
        "SELECT id, " + cd + " AS d FROM v_embeddings "  # noqa: S608  # interpolated: numeric literal + int dims only
        "WHERE company_name != ? AND " + cd + " < 1.4142135623730951 "
        "ORDER BY " + cd + " ASC LIMIT " + str(int(k)),
        [company],
    ).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        return []
    ph = ", ".join("?" for _ in ids)
    meta = con.execute(
        "SELECT id, name, sector_classification FROM v_node "
        "WHERE kind = 'company' AND id IN (" + ph + ")",  # noqa: S608  # ?-bound names; ph count-of-ints
        [*ids],
    ).fetchall()
    by_id = {m[0]: (m[1], m[2]) for m in meta}
    out: list[tuple[str, str, float]] = []
    for i, d in rows:
        m = by_id.get(i)
        if m is not None:
            out.append((m[0], m[1], 1 - float(d) * float(d) / 2))
    return out


def semantic_neighbors_all(
    con: duckdb.DuckDBPyConnection,
    k: int = 10,
) -> dict[str, list[tuple[str, str, float]]]:
    """Top-k cosine neighbours for EVERY embedded company in one SQL pass.

    Set-based companion to :func:`semantic_neighbors`: same candidate set
    (``v_embeddings``, self excluded), same ``d < sqrt(2)`` cut for unit
    vectors and the same ``1 - d*d/2`` score conversion as
    :func:`_semantic_neighbors_cosine`. Returns
    ``{company_name: [(other_name, sector_classification, score), ...]}``
    ordered by distance ascending (ties: ``other_id`` ascending), top-k per
    company. Companies without an embedding get no entry.

    Why: ``enrich_relations.build_semantic_peer_edges`` used to call
    ``semantic_neighbors`` once per company in ``entities`` (32,031) while
    ``v_embeddings`` holds 1,221 rows; every company without an embedding
    still paid three wire round-trips (COUNT(*), dim, lookup). Measured
    2026-12-28: 21.01 ms/call → 672.9 s projected; this one query returns
    all top-k pairs for the embedded set in ~6 s.
    """
    k = max(0, int(k))
    if k == 0:
        return {}
    try:
        _row = con.execute("SELECT COUNT(*) FROM v_embeddings").fetchone()
        n = _row[0] if _row is not None else 0
    except Exception:
        return {}
    if n == 0:
        return {}
    rows = con.execute(
        """
        WITH pairs AS (
            SELECT a.company_name AS company,
                   b.id AS other_id,
                   array_distance(a.embedding, b.embedding) AS d
            FROM v_embeddings a
            JOIN v_embeddings b ON a.company_name != b.company_name
        ), ranked AS (
            SELECT company, other_id, d,
                   row_number() OVER (
                       PARTITION BY company ORDER BY d ASC, other_id ASC
                   ) AS rn
            FROM pairs
            WHERE d < 1.4142135623730951
        )
        SELECT r.company, v.name, v.sector_classification,
               1 - CAST(r.d AS DOUBLE) * CAST(r.d AS DOUBLE) / 2
        FROM ranked r
        JOIN v_node v ON v.id = r.other_id AND v.kind = 'company'
        WHERE r.rn <= ?
        ORDER BY r.company, r.rn
        """,  # noqa: S608  # no user input; fixed identifiers and one ?-bound int
        [k],
    ).fetchall()
    out: dict[str, list[tuple[str, str, float]]] = {}
    for company, other, sector, score in rows:
        out.setdefault(company, []).append((other, sector, score))
    return out


# --------------------------------------------------------------------------- #
# Note-embedding wrappers (sql_capability_unlocks A2 — v_note_embeddings)
#
# Whole-corpus KNN/join queries over the note_search embedding projection.
# All bind-parameterised; all degrade to None/[] when the table is empty
# (the _materialise_note_embeddings fallback) so unwired databases just
# return empty results. Query-prefix asymmetry note (proposal §3.2): these
# are doc-doc joins — prefix-free on both sides, correct by construction.
# Any FUTURE text-query wrapper over v_note_embeddings MUST go through
# rebuild_note_search.query_embedder() (BGE instruction prefix), never
# embed_document.
# Routing note (probe 2026-11-06): these are path-level queries (GROUP BY
# file_path + MIN(dist)), which no row-level index scan can serve — they
# stay exact brute-force (~41ms vs ~10ms routed row-KNN, within the
# <=10x directive) even though idx_v_note_embeddings_emb exists.
# --------------------------------------------------------------------------- #
_EDITION_DOC_TYPES = ("chatter", "points_and_figures", "plotlines")


def _note_emb_dims(con: duckdb.DuckDBPyConnection) -> int:
    """Dims of the stored note vectors; 0 when the table is empty."""
    try:
        row = con.execute("SELECT len(emb) FROM v_note_embeddings LIMIT 1").fetchone()
        return int(row[0]) if row and row[0] else 0
    except Exception:
        return 0


def _note_ref_vector(
    con: duckdb.DuckDBPyConnection, file_path: str, dim: int
) -> list[float] | None:
    """Path-level reference vector: renormalized mean of section vectors.

    ``v_note_embeddings`` stores one row per SECTION of a note (the
    ``fin.note_search`` granularity — measured 2026-09-22: 9,282 company
    rows over 1,181 paths), so ``file_path = ?`` matches several rows
    and a scalar subquery over it crashes on the live db (latent bug in
    the flat-cosine form). The mean keeps every section's vote and
    renormalizing restores the unit norm the l2/cosine identity relies
    on (note_knn_distance_ranking execution note). Returns None when the
    path has no embedded row.
    """
    rows = con.execute(
        "SELECT emb FROM v_note_embeddings WHERE file_path = ?", [file_path]
    ).fetchall()
    if not rows:
        return None
    vecs = [row[0] for row in rows]
    if len(vecs) == 1:
        return [float(v) for v in vecs[0]]
    n = float(len(vecs))
    mean = [sum(float(v[i]) for v in vecs) / n for i in range(dim)]
    norm = sum(v * v for v in mean) ** 0.5
    if norm == 0.0:
        return [float(v) for v in vecs[0]]
    return [v / norm for v in mean]


# --------------------------------------------------------------------------- #
# Matrix lane for path-level note KNN (#450 condition b, 2027-01-01).
#
# The SQL lane scores each candidate NOTE by its best SECTION (MIN
# array_distance == MAX cosine on unit vectors) while the query is the
# renormalized mean of the reference note's sections (_note_ref_vector).
# The aligned section matrix (memory/embed_matrix.f32, built by
# rebuild_note_search) removes the 1.7 s fetch+decode wall that blocked the
# #450 Rust port; note_ranges in its meta carry the contiguous
# section->note grouping + doc_type/title. Enabled by default; force the
# SQL lane with NOTE_KNN=sql (or off/0/false). The staleness gate falls
# back to SQL whenever the matrix is absent or out of sync with the graph.
# --------------------------------------------------------------------------- #

_NOTE_MATRIX_CACHE: dict[str, Any] = {"sig": None, "matrix": None, "norms2": None}


def _note_matrix_cached() -> tuple[Any, Any] | None:
    """Load the section matrix once per file signature (mmap + JSON meta),
    along with its per-section squared norms (cached O(N*d) pass).

    Returns ``(matrix, norms2)`` or None when the derived matrix is absent or
    unreadable — a normal cold state (the matrix is derived state, never
    load-bearing)."""
    import numpy as np

    from helpers.core.embed_matrix import EmbedMatrixStore

    store = EmbedMatrixStore()
    try:
        sm = store.matrix_path.stat()
        sj = store.meta_path.stat()
    except OSError:
        return None
    sig = (sm.st_mtime_ns, sm.st_size, sj.st_mtime_ns, sj.st_size)
    if _NOTE_MATRIX_CACHE["sig"] == sig and _NOTE_MATRIX_CACHE["matrix"] is not None:
        return _NOTE_MATRIX_CACHE["matrix"], _NOTE_MATRIX_CACHE["norms2"]
    try:
        matrix = store.load()
        norms2 = np.asarray(
            (np.asarray(matrix.matrix, dtype=np.float64) ** 2).sum(axis=1),
            dtype=np.float64,
        )
    except Exception:  # noqa: BLE001  # derived matrix: any load failure -> SQL lane
        return None
    _NOTE_MATRIX_CACHE["sig"] = sig
    _NOTE_MATRIX_CACHE["matrix"] = matrix
    _NOTE_MATRIX_CACHE["norms2"] = norms2
    return matrix, norms2


def _path_level_knn_matrix(  # noqa: C901  # SQL-distance parity + best-section reduction
    matrix: Any,
    ref_path: str,
    dim: int,
    k: int,
    *,
    doc_types: tuple[str, ...] | list[str] | set[str] | None = None,
    exclude_ref: bool = True,
    min_sim: float = 0.0,
    norms2: Any | None = None,
) -> list[tuple[str, str, float]] | None:
    """Path-level best-section KNN over the aligned section matrix.

    Pure (no DB): reproduces the SQL semantics of similar_notes — query is
    the renormalized mean of the ref note's sections; each candidate note
    scores by its best section (MAX cosine); outer filter ``sim > min_sim``;
    deterministic order ``sim DESC, path ASC``. Returns None when the matrix
    has no usable ``note_ranges`` or ``ref_path`` is absent (caller falls
    back to SQL)."""
    import numpy as np

    meta = matrix.meta
    ranges = meta.get("note_ranges")
    if not ranges or int(meta.get("dims", 0)) != int(dim):
        return None
    n_rows = int(meta["count"])
    # Ranges must be contiguous and cover the whole matrix (the rebuild
    # orders sections by file_path, anchor). A malformed/stale meta falls
    # back rather than silently scoring a partial grouping.
    if ranges[0][0] != 0 or ranges[-1][1] != n_rows:
        return None
    for prev, nxt in zip(ranges, ranges[1:]):
        if prev[1] != nxt[0]:
            return None
    ref_i = next((i for i, r in enumerate(ranges) if r[2] == ref_path), None)
    if ref_i is None:
        return None
    s, e = int(ranges[ref_i][0]), int(ranges[ref_i][1])
    mat = matrix.matrix
    # Query = renormalized mean of the ref note's sections (the exact
    # _note_ref_vector contract). Compute the mean/norm in float64 like the
    # Python reference, then round to f32 — the SQL inlines the vector as a
    # literal and CASTs it to FLOAT[dims], so the server-side query is the
    # same f32 rounding.
    ref_mean = np.asarray(mat[s:e], dtype=np.float64).mean(axis=0)
    norm = float(np.linalg.norm(ref_mean))
    q64 = (ref_mean / norm) if norm > 0.0 else np.asarray(mat[s], dtype=np.float64)
    q = q64.astype(np.float32)
    # Reproduce the SQL score EXACTLY, including on non-unit fixture vectors:
    #   sim = 1 - array_distance(v, q)^2 / 2
    # and best note = MIN distance over its sections. The squared Euclidean
    # distance expands to ||q||^2 + ||v||^2 - 2 q.v (no sqrt). On the
    # production unit-norm corpus this collapses to q.v (cosine); keeping
    # the distance form preserves the SQL value/order on any non-unit rows.
    q_norm2 = float((q.astype(np.float64) ** 2).sum())
    dots = np.asarray(mat @ q, dtype=np.float64)
    if norms2 is None:
        # Direct/test callers: one O(N*d) pass. The production lane passes
        # the process-cached norms (see _note_matrix_cached) so this runs
        # once per matrix signature, not once per query.
        norms2 = np.asarray((mat * mat).sum(axis=1), dtype=np.float64)
    else:
        norms2 = np.asarray(norms2, dtype=np.float64)
    dist2 = q_norm2 + norms2 - 2.0 * dots
    np.maximum(dist2, 0.0, out=dist2)
    starts = np.asarray([int(r[0]) for r in ranges], dtype=np.int64)
    best_dist2 = np.minimum.reduceat(dist2, starts)
    best_sim = 1.0 - best_dist2 / 2.0
    allowed = set(doc_types) if doc_types is not None else None
    out: list[tuple[str, str, float]] = []
    for i, r in enumerate(ranges):
        path, doc, title = r[2], r[3], r[4]
        if exclude_ref and path == ref_path:
            continue
        if allowed is not None and doc not in allowed:
            continue
        sim = float(best_sim[i])
        if not sim > float(min_sim):  # mirrors SQL `sim > 0` (drops NaN too)
            continue
        out.append((path, title or path, sim))
    # SQL orders by distance ASC, file_path ASC; sim is monotone decreasing
    # in distance, so (-sim, path) is the same total order.
    out.sort(key=lambda t: (-t[2], t[0]))
    return out[: max(0, int(k))]


def _note_matrix_lane_for_path(
    con: duckdb.DuckDBPyConnection,
    ref_path: str,
    dim: int,
    k: int,
    *,
    doc_types: tuple[str, ...] | None = None,
    min_sim: float = 0.0,
    live_count: int | None = None,
) -> list[tuple[str, str, float]] | None:
    """Selector + staleness gate for the matrix lane.

    The matrix lane is the default; ``NOTE_KNN=sql`` (or ``off``/``0``/
    ``false``) forces the DuckDB SQL lane. The matrix section count must
    equal the graph projection's (the matrix is built from note_search;
    v_note_embeddings is the graph projection — a graph rebuild gap means
    drift, and SQL stays authoritative). ``live_count`` (optional) lets a
    caller pass an already-fetched count; when omitted the lane runs one
    lightweight ``COUNT(*)`` gate statement."""
    mode = os.environ.get("NOTE_KNN", "matrix").strip().lower()
    if mode in ("sql", "off", "0", "false"):
        return None
    loaded = _note_matrix_cached()
    if loaded is None:
        return None
    matrix, norms2 = loaded
    if live_count is None:
        try:
            row = con.execute("SELECT COUNT(*) FROM v_note_embeddings").fetchone()
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        live_count = int(row[0])
    if int(live_count) != int(matrix.meta.get("count", -1)):
        return None
    try:
        return _path_level_knn_matrix(
            matrix,
            ref_path,
            dim,
            k,
            doc_types=doc_types,
            min_sim=min_sim,
            norms2=norms2,
        )
    except Exception:  # noqa: BLE001  # lane is an accelerator, never the contract
        return None


@_with_generation_cache
def similar_notes(
    con: duckdb.DuckDBPyConnection,
    file_path: str,
    k: int = 10,
    doc_type: str | None = None,
) -> list[tuple[str, str, float]] | None:
    """K nearest NOTES to a note over ``v_note_embeddings``.

    Path-level: rows are per-section embeddings, so the reference is the
    note's renormalized mean section vector (``_note_ref_vector``) and
    each candidate note is scored by its best-matching section
    (GROUP BY + MIN distance). Ranks by l2 distance (unit-norm vectors,
    so the ordering equals the cosine ordering exactly —
    note_knn_distance_ranking S1) and returns ``list[(file_path, title,
    sim)]`` with cosine-converted scores, sorted by descending
    similarity, EXCLUDING the query note itself (self-cosine is 1.0 by
    construction). ``None`` when the reference file_path has no embedded
    row (unknown note or unembedded doc); ``[]`` when it is the only note.
    ``doc_type`` optionally restricts candidates ('company', 'sector',
    'chatter', ...).
    """
    k = max(0, int(k))
    dim = _note_emb_dims(con)
    if dim == 0:
        return None
    # Matrix lane (#450 condition b): enabled by default; returns None on
    # any staleness/absence and we fall through to the SQL lane.
    lane = _note_matrix_lane_for_path(
        con,
        file_path,
        dim,
        k,
        doc_types=(doc_type,) if doc_type is not None else None,
    )
    if lane is not None:
        return lane
    ref_vec = _note_ref_vector(con, file_path, dim)
    if ref_vec is None:
        return None
    type_clause = ""
    params: list = [file_path]
    if doc_type is not None:
        type_clause = " AND doc_type = ?"
        params.append(doc_type)
    ref_lit = _vec_literal(ref_vec, dim)
    # Candidates are path-level: rows are per-section, so GROUP BY
    # file_path + MIN(dist) = the note's best-matching section, one row
    # per note (same single distance pass as a flat scan).
    r = con.execute(
        f"""
        SELECT file_path, title, 1 - dist * dist / 2 AS sim FROM (
          SELECT file_path, title,
                 MIN(array_distance(
                     CAST(emb AS FLOAT[{dim}]),
                     CAST({ref_lit} AS FLOAT[{dim}]))) AS dist
          FROM v_note_embeddings
          WHERE file_path != ?{type_clause}
          GROUP BY file_path, title
        )
        WHERE sim IS NOT NULL AND sim > 0
        ORDER BY dist, file_path
        LIMIT {int(k)}
        """,  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        params,
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in r]


@_with_generation_cache
def notes_like_entity(
    con: duckdb.DuckDBPyConnection,
    entity: str,
    k: int = 10,
    doc_types: tuple[str, ...] = _EDITION_DOC_TYPES,
) -> list[tuple[str, str, float]] | None:
    """Newsletter notes semantically closest to an entity's note.

    The reverse of the ``cited_in`` edge, but needs no edge: KNN from the
    entity's embedded note over the newsletter doc types. ``entity`` is a
    company/sector normalized_name; its note row is resolved through
    ``fin.entities.file_path``. Returns ``list[(file_path, title, sim)]``
    or ``None`` when the entity is unknown / has no embedded note.
    """
    k = max(0, int(k))
    dim = _note_emb_dims(con)
    if dim == 0:
        return None
    ref = con.execute(
        "SELECT file_path FROM fin.entities WHERE name = ? AND file_path IS NOT NULL",
        [entity],
    ).fetchone()
    if ref is None:
        return None
    ref_path = ref[0]
    lane = _note_matrix_lane_for_path(con, ref_path, dim, k, doc_types=doc_types)
    if lane is not None:
        return lane
    ref_vec = _note_ref_vector(con, ref_path, dim)
    if ref_vec is None:
        return None
    in_ph = ", ".join("?" for _ in doc_types)
    ref_lit = _vec_literal(ref_vec, dim)
    # Path-level candidates (see similar_notes): best section per note.
    r = con.execute(
        f"""
        SELECT file_path, title, 1 - dist * dist / 2 AS sim FROM (
          SELECT file_path, title,
                 MIN(array_distance(
                     CAST(emb AS FLOAT[{dim}]),
                     CAST({ref_lit} AS FLOAT[{dim}]))) AS dist
          FROM v_note_embeddings
          WHERE file_path != ?
            AND doc_type IN ({in_ph})
          GROUP BY file_path, title
        )
        WHERE sim IS NOT NULL AND sim > 0
        ORDER BY dist, file_path
        LIMIT {int(k)}
        """,  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        [ref_path, *doc_types],
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in r]


def notes_like_text(
    con: duckdb.DuckDBPyConnection,
    text: str,
    k: int = 5,
    doc_type: str = "company",
    min_sim: float = 0.0,
    embed_fn: Callable[[str], list[float]] | None = None,
) -> list[tuple[str, str, float]] | None:
    """Embedded notes closest to arbitrary TEXT (not an existing note).

    The parse_newsletter --cross-check primitive: a NEW-flagged company
    has no note yet, so notes_like_entity cannot resolve it — embed the
    text itself (query prefix; the get_tickers vss_match pattern) and
    KNN over ``v_note_embeddings``. ``embed_fn`` overrides the embedder
    (tests inject fakes); the default probes the gemma sidecar first,
    then the granite sidecar, and takes whichever query dims match the
    note vectors (gemma-era notes are 512d, granite queries 384d — a
    bare local_embedder default returned None for every gemma-era
    corpus, silently disabling the check). Returns ``list[(file_path,
    title, sim)]`` or ``None`` when no usable same-dim embedder exists.
    """
    dim = _note_emb_dims(con)
    if dim == 0:
        return None
    if embed_fn is None:
        from helpers.core import gemma_embedder, local_embedder

        for candidate in (gemma_embedder, local_embedder):
            if not candidate.available():
                continue
            vec = candidate.embed_query(text)
            if vec and len(vec) == dim:
                embed_fn = candidate.embed_query
                break
        if embed_fn is None:
            return None
    vec = embed_fn(text)
    if not vec or len(vec) != dim:
        return None
    k = max(0, int(k))
    # The query vector is inlined as a numeric literal (_vec_literal),
    # never a bound parameter: a list parameter has no sql_lit rendering,
    # so the wire-mode connection (graph.duckdb served by a resident
    # quack server) raises TypeError before the SQL is even sent.
    r = con.execute(
        f"""
        SELECT file_path, title, 1 - dist * dist / 2 AS sim FROM (
          SELECT file_path, title,
                 MIN(array_distance(
                     CAST(emb AS FLOAT[{dim}]),
                     {_vec_literal(vec, dim)})) AS dist
          FROM v_note_embeddings
          WHERE doc_type = ?
          GROUP BY file_path, title
        )
        WHERE sim IS NOT NULL AND sim > ?
        ORDER BY dist, file_path
        LIMIT {int(k)}
        """,  # noqa: S608  # vec is a repr()-formatted float literal; text never touches SQL
        [doc_type, float(min_sim)],
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in r]


@_with_generation_cache
def edition_companies(
    con: duckdb.DuckDBPyConnection, edition: str, k: int = 10
) -> list[tuple[str, str, float]] | None:
    """Companies most similar to an edition (newsletter) note.

    ``edition`` is resolved against the newsletter doc types by exact
    title, full file_path, or filename stem (with or without .md) —
    deterministic first match by file_path order. Returns
    ``list[(file_path, title, sim)]`` over ``doc_type='company'``
    candidates, or ``None`` when the edition can't be resolved.
    """
    k = max(0, int(k))
    dim = _note_emb_dims(con)
    if dim == 0:
        return None
    stem = edition[:-3] if edition.endswith(".md") else edition
    in_ph = ", ".join("?" for _ in _EDITION_DOC_TYPES)
    ref = con.execute(
        f"""
        SELECT file_path FROM v_note_embeddings
        WHERE doc_type IN ({in_ph})
          AND (title IN (?, ?)
               OR file_path IN (?, ?, ?)
               OR split_part(file_path, '/', -1) IN (?, ?))
        ORDER BY file_path
        LIMIT 1
        """,  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        [
            *_EDITION_DOC_TYPES,
            edition,
            stem,
            edition,
            stem,
            f"findata/{edition}",
            stem,
            f"{stem}.md",
        ],
    ).fetchone()
    if ref is None:
        return None
    ref_path = ref[0]
    lane = _note_matrix_lane_for_path(con, ref_path, dim, k, doc_types=("company",))
    if lane is not None:
        return lane
    ref_vec = _note_ref_vector(con, ref_path, dim)
    if ref_vec is None:
        return None
    ref_lit = _vec_literal(ref_vec, dim)
    # Path-level candidates (see similar_notes): best section per note.
    r = con.execute(
        f"""
        SELECT file_path, title, 1 - dist * dist / 2 AS sim FROM (
          SELECT file_path, title,
                 MIN(array_distance(
                     CAST(emb AS FLOAT[{dim}]),
                     CAST({ref_lit} AS FLOAT[{dim}]))) AS dist
          FROM v_note_embeddings
          WHERE file_path != ? AND doc_type = 'company'
          GROUP BY file_path, title
        )
        WHERE sim IS NOT NULL AND sim > 0
        ORDER BY dist, file_path
        LIMIT {int(k)}
        """,  # noqa: S608  # ?-bound (adjudicated cluster, S13)
        [ref_path],
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in r]


def _collapsed_note_matrix(
    rows: list[tuple[str, str, list[float]]],
) -> tuple[np.ndarray, list[str], list[str]]:
    """Vectorized section→path collapse: one renormalized mean vector per
    path (c901_d1_split_near_duplicate_notes S2 — the numerical core of
    near_duplicate_notes). First-seen path order is preserved by the dict
    and is what makes the np.add.at accumulation bit-reproducible: reordering
    rows within a path changes low-order float bits, so the row sequence is
    part of the contract, not an implementation detail."""
    import numpy as np

    dim = len(rows[0][2])
    acc: dict[str, list] = {}
    for fp, title, _emb in rows:
        if fp not in acc:
            acc[fp] = [title, len(acc)]
    P = len(acc)
    X = np.zeros((P, dim), dtype=np.float64)
    # One conversion, not 12k nested Python float loops: np.asarray on the
    # row tuples is bitwise-identical (f64 doubles in, f64 out; checked on
    # the live 12,097 x 512 matrix 2026-12-13) and read 0.30 s vs 0.99 s.
    emb_rows = np.asarray([emb for _fp, _t, emb in rows], dtype=np.float64)
    path_idx = np.array([acc[fp][1] for fp, _t, _emb in rows])
    np.add.at(X, path_idx, emb_rows)
    counts = np.bincount(path_idx, minlength=P).astype(np.float64)
    X /= counts[:, None]
    norms = np.sqrt((X * X).sum(-1))
    norms[norms == 0] = 1.0
    X /= norms[:, None]

    paths = [fp for fp in sorted(acc, key=lambda k: acc[k][1])]
    titles = [acc[fp][0] for fp in paths]
    return X, paths, titles


def _pair_mask(block: np.ndarray, lo: int, P: int, min_sim: float) -> np.ndarray:
    """Upper-triangle candidate mask for one block: above min_sim, no self
    pairs, `a < b` only (index space)."""
    import numpy as np

    hi = lo + block.shape[0]
    mask = block >= float(min_sim)
    mask[np.arange(hi - lo), np.arange(lo, hi)] = False  # no self pairs
    mask &= np.arange(P)[None, :] > np.arange(lo, hi)[:, None]  # a < b only
    return mask


def _scan_top_pairs(
    S: np.ndarray,
    paths: list[str],
    limit: int,
    min_sim: float,
    stats: dict | None,
) -> list[tuple[float, str, str, int, int]]:
    """Bounded top-`limit` scan over the similarity matrix — the block loop,
    the canonical string orientation, the 4x prune with its stats bookkeeping,
    and the final exact sort + truncate. Returns `(-sim, path_a, path_b, a_i,
    b_i)` tuples, sorted, at most `limit` of them."""
    import numpy as np

    # Bounded top-`limit` accumulator (csr_lane_remediation S4). The order is
    # (-sim, path_a, path_b) ascending, so sort + truncate is exact — but the
    # retired version appended EVERY pair above min_sim first, which at a low
    # min_sim and the 10,000-path ceiling could hold ~50M pairs before the
    # truncation ever ran. Pruning to `limit` once the buffer passes 4x keeps
    # memory O(limit) at amortised-sort cost, and is exact: a discarded pair
    # already has `limit` pairs ranked ahead of it in the buffer, so it can
    # never reach the final top-`limit`.
    out: list[tuple[float, str, str, int, int]] = []
    prune_at = 4 * limit
    BLOCK = 512
    P = len(paths)
    for lo in range(0, P, BLOCK):
        hi = min(lo + BLOCK, P)
        block = S[lo:hi]
        mask = _pair_mask(block, lo, P, min_sim)
        for a, b in np.argwhere(mask):
            a_i, b_i = int(lo + a), int(b)
            # canonical string orientation — matches the retired SQL
            # join's `a.file_path < b.file_path` pair emission, so the
            # (dist, path_a, path_b) tie-break is identical
            if paths[a_i] > paths[b_i]:
                a_i, b_i = b_i, a_i
            out.append((-float(block[a, b]), paths[a_i], paths[b_i], a_i, b_i))
            if stats is not None and len(out) > stats.get("peak", 0):
                stats["peak"] = len(out)
            if len(out) >= prune_at:
                out.sort()
                del out[limit:]
                if stats is not None:
                    stats["prunes"] = stats.get("prunes", 0) + 1
                    stats["post_prune_max"] = max(stats.get("post_prune_max", 0), len(out))
    out.sort()
    del out[limit:]
    return out


def near_duplicate_notes(
    con: duckdb.DuckDBPyConnection,
    min_sim: float = 0.9,
    doc_type: str = "company",
    limit: int = 100,
    stats: dict | None = None,
) -> list[tuple[str, str, str, str, float]]:
    """Near-duplicate NOTE pairs above a cosine threshold (QA tripwire).

    Pairwise self-join over path-level mean vectors (one renormalized
    mean of the note's section embeddings per path — see
    ``_note_ref_vector``) restricted to one doc_type; the upper triangle
    (``a < b``) emits each unordered pair once. Top pairs are exactly the
    rename-candidates / duplicate clusters the rename machinery cares
    about (measured 2026-08-21: Patanjali-Ruchi Soya rename,
    Ujjivan/Piramal/Muthoot pairs).

    near_dup_prune (2026-09-26, L1c-style): the join left SQL — the
    per-row ``array_distance`` self-join cost 4.71 s at 1,186 paths
    (~5.7 µs/pair, row-VM-bound), while the whole problem fits one f64
    GEMM (1,186²×384 ≈ 0.5 GFLOP). The section→path collapse is
    vectorized the same way (np.add.at replaces the per-row Python float
    loop). Exactness unchanged: same renormalized means, same
    sim = 1 − d²/2 = cosine, same (dist, path_a, path_b) ordering.

    Memory (csr_lane_remediation S4, 2026-09-28): the earlier claim that
    the block loop keeps this "O(block·paths), never O(paths²)" was wrong
    about the dominant term — ``S = X @ X.T`` materialises the FULL P×P
    f64 matrix before the blocks are read (8·P² bytes; 800 MB at the
    10,000-path ceiling, ~11 MB at the live 1,186 paths). What the blocks
    do bound is the *scan*; the GEMM is what the ceiling is really
    guarding. The pair accumulator is separately bounded to O(limit): it is
    pruned back to ``limit`` (sort + slice, no heap) whenever it reaches
    ``4 x limit`` — unconditionally ≤ 2,000, because the API validates
    ``1 <= limit <= 500``. The bound does not depend on ``min_sim``: the
    API domain is the full ``(0, 1]`` (0.9 is only the default), and the
    prune is load-bearing on the default path — 188 fires measured at
    ``min_sim=0.9``, P=1,186 (2026-10-01; counter table in the
    near_duplicate_gemm_rework_record proposal).

    ``stats`` (optional, test seam): when a dict is passed it receives
    ``peak`` (the accumulator high-water mark), ``prunes`` (how many times the
    4x bound actually fired) and ``post_prune_max`` (the largest buffer size
    immediately after a prune — so "pruned back to ``limit``" is asserted, not
    assumed). The bound is otherwise **unobservable from the return value** —
    the final sort+truncate below makes the result invariant to how much the
    buffer retains, so an output-equality test passes whether pruning runs or
    not. This seam is what lets the bound be asserted rather than merely
    inspected. Costs a few dict lookups per candidate pair when supplied,
    nothing when not.

    A maintenance command, deliberately NOT an API hot path and NOT
    generation-cached. Returns ``list[(path_a, path_b, title_a,
    title_b, sim)]`` sorted by descending similarity.
    """
    limit = max(0, int(limit))
    rows = con.execute(
        "SELECT file_path, title, emb FROM v_note_embeddings WHERE doc_type = ?",
        [doc_type],
    ).fetchall()
    if not rows:
        return []
    X, paths, titles = _collapsed_note_matrix(rows)
    # Exact GEMM: S = X Xᵀ is the cosine similarity matrix (rows are
    # unit-norm); sim = 1 − d²/2 degenerates to it for normalized means.
    S = X @ X.T
    if limit == 0:
        return []
    out = _scan_top_pairs(S, paths, limit, min_sim, stats)
    if not out:
        return []
    return [
        (paths[a_i], paths[b_i], titles[a_i], titles[b_i], -neg_sim)
        for neg_sim, _pa, _pb, a_i, b_i in out
    ]


# --------------------------------------------------------------------------- #
# Metric algorithm wrappers (Onager-backed; formerly duckpgq-native)
#
# Phase A of the duckpgq-retirement proposal
# (doc/improvements/archive/graph/duckpgq_retirement.txt): pagerank /
# weakly_connected_component / local_clustering_coefficient now run via the
# Onager extension over a plain (src, dst, weight) projection of the label's
# graph_edges rows — the same rows the e_* tables / fin_graph were built
# from, so the outputs are equivalent (wcc partition + clustering verified
# exact on the live graph; pagerank preserves ranking, scale differs by
# normalisation). The public contract is unchanged: companies-only rows,
# same sort orders, same signatures.
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Country layer exposure (C1 / #219 layer; snapshot_trust_country_exposure S3)
# --------------------------------------------------------------------------- #
def country_companies(
    con: duckdb.DuckDBPyConnection,
    country: str,
    market_cap: str | None = None,
) -> list[dict] | None:
    """Companies whose home market is one country (the ``home_country`` edge).

    ``country`` resolves case-insensitively against ``v_country.name``
    ('india', 'usa', ...). Optional ``market_cap`` narrows to one bucket
    (``large_cap`` / ``mid_cap`` / ``small_cap`` / ``micro_cap``).
    Returns ``None`` when the country doesn't exist (404 parity for the
    API layer), else a list of company dicts ordered by name."""
    row = con.execute(
        'SELECT id FROM v_country WHERE lower("name") = lower(?)', [country]
    ).fetchone()
    if row is None:
        return None
    sql = """SELECT v.id, v."name", v.sector_classification, v.market_cap, v.ticker
             FROM e_home_country e
             JOIN v_company v ON v.id = e.company_id
             WHERE e.country_id = ?"""
    params: list = [row[0]]
    if market_cap:
        sql += " AND v.market_cap = ?"
        params.append(market_cap)
    sql += ' ORDER BY v."name"'
    return [
        dict(zip(["id", "company", "sector", "market_cap", "ticker"], r))
        for r in con.execute(sql, params).fetchall()
    ]


def companies_on_exchange(
    con: duckdb.DuckDBPyConnection,
    exchange: str,
    market_cap: str | None = None,
) -> list[dict] | None:
    """Companies listed on one exchange (the ``listed_in`` edge).

    ``exchange`` resolves case-insensitively against ``v_exchange.name``
    ('National Stock Exchange', 'Tokyo Stock Exchange', ...). Optional
    ``market_cap`` narrows to one bucket. Returns ``None`` when the
    exchange doesn't exist (404 parity for the API layer), else a list of
    company dicts ordered by name."""
    row = con.execute(
        'SELECT id FROM v_exchange WHERE lower("name") = lower(?)', [exchange]
    ).fetchone()
    if row is None:
        return None
    sql = """SELECT v.id, v."name", v.sector_classification, v.market_cap, v.ticker
             FROM e_listed_in e
             JOIN v_company v ON v.id = e.company_id
             WHERE e.exchange_id = ?"""
    params: list = [row[0]]
    if market_cap:
        sql += " AND v.market_cap = ?"
        params.append(market_cap)
    sql += ' ORDER BY v."name"'
    return [
        dict(zip(["id", "company", "sector", "market_cap", "ticker"], r))
        for r in con.execute(sql, params).fetchall()
    ]


def country_exposure_bundle(con: duckdb.DuckDBPyConnection) -> dict:
    """Country exposure in two queries (bundle convention: aggregation in
    SQL, Python gets result sets only).

    - ``countries``: per-country listing totals with the market-cap bucket
      histogram (the v14 country layer over ``e_home_country`` x ``v_company``).
    - ``matrix``: country x sector counts (``sector_classification``)."""
    summary = con.execute(
        """
        SELECT c."name" AS country, COUNT(*) AS companies,
               SUM(CASE WHEN v.market_cap = 'large_cap' THEN 1 ELSE 0 END) AS large_cap,
               SUM(CASE WHEN v.market_cap = 'mid_cap' THEN 1 ELSE 0 END) AS mid_cap,
               SUM(CASE WHEN v.market_cap = 'small_cap' THEN 1 ELSE 0 END) AS small_cap,
               SUM(CASE WHEN v.market_cap = 'micro_cap' THEN 1 ELSE 0 END) AS micro_cap,
               SUM(CASE WHEN v.market_cap IS NULL THEN 1 ELSE 0 END) AS unbucketed
        FROM e_home_country e
        JOIN v_country c ON c.id = e.country_id
        JOIN v_company v ON v.id = e.company_id
        GROUP BY 1 ORDER BY companies DESC, country
        """
    ).fetchall()
    matrix = con.execute(
        """
        SELECT c."name" AS country, v.sector_classification AS sector, COUNT(*) AS n
        FROM e_home_country e
        JOIN v_country c ON c.id = e.country_id
        JOIN v_company v ON v.id = e.company_id
        WHERE v.sector_classification IS NOT NULL
        GROUP BY 1, 2 ORDER BY country, n DESC
        """
    ).fetchall()
    return {
        "countries": [
            dict(
                zip(
                    [
                        "country",
                        "companies",
                        "large_cap",
                        "mid_cap",
                        "small_cap",
                        "micro_cap",
                        "unbucketed",
                    ],
                    r,
                )
            )
            for r in summary
        ],
        "matrix": [dict(zip(["country", "sector", "companies"], r)) for r in matrix],
    }


# --- Algorithm wrappers extracted to helpers/graph/algorithm_wrappers.py ---
# See that module for the canonical definitions (split 2026-11-08, item #8);
# these names are kept here as a thin re-export so existing import sites
# (`from helpers.graph.query import pagerank, ...`) keep resolving.
# The underscore helpers are re-exported too: algorithm_wrappers.py is the
# canonical home, but tests and callers reach them through this module
# (tests/test_query_helpers.py::TestLabelToTable), and an un-re-exported
# private name is exactly the breakage a "public surface unchanged" claim
# misses.
from helpers.graph.algorithm_wrappers import (  # noqa: E402, F401
    _company_names,
    _label_to_edge_type,
    _label_to_table,
    clustering_coefficient,
    pagerank,
    pagerank_weighted,
    weakly_connected_components,
)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="FinData graph query CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sector-of", help="Get sector for a company").add_argument("company")
    sp = sub.add_parser("sector-members", help="List companies in a sector")
    sp.add_argument("sector")
    sp.add_argument("--market-cap", default=None)
    sp.add_argument("--limit", type=int, default=50)

    sp = sub.add_parser("neighbors", help="1-hop neighbours of an entity")
    sp.add_argument("entity")

    sp = sub.add_parser("shortest", help="Shortest path src → dst")
    sp.add_argument("src")
    sp.add_argument("dst")
    sp.add_argument("--max-hops", type=int, default=5)
    sp.add_argument(
        "--edge-label",
        default=None,
        help="Restrict to one edge label (e.g. SubsidiaryOf). Default: all edge types",
    )

    sp = sub.add_parser(
        "sql", help="Run arbitrary SQL over the attached databases (fin.*, e_*, v_node)"
    )
    sp.add_argument("query")

    sp = sub.add_parser("peers", help="Competitors of a company (competes_with)")
    sp.add_argument("company")

    sp = sub.add_parser("jv-partners", help="JV partners of a company")
    sp.add_argument("company")

    sp = sub.add_parser("group-siblings", help="Promoter-group siblings of a company")
    sp.add_argument("company")

    sp = sub.add_parser("acquisitions", help="Companies acquired by the given acquirer")
    sp.add_argument("acquirer")

    sp = sub.add_parser(
        "cycles",
        help="Find directed cycles (diagnostic — Bundle G3). "
        "Should be empty for same_group/co_mentioned_in (one row per pair) "
        "and acquired/subsidiary_of (strictly acyclic).",
    )
    sp.add_argument("--max-hops", type=int, default=4, help="Max cycle length (2..6; default 4)")
    sp.add_argument(
        "--edge-label",
        default=None,
        help="Restrict to one edge label (e.g. SubsidiaryOf)",
    )
    sp.add_argument("--limit", type=int, default=100, help="Cap on cycles returned")

    sp = sub.add_parser("semantic-neighbors", help="Find companies with similar embeddings (VSS)")
    sp.add_argument("company")
    sp.add_argument("-k", "--k", type=int, default=10, help="Number of neighbors (default 10)")
    sp.add_argument("--metric", choices=["cosine", "ip"], default="cosine")
    sp.add_argument("--cross-sector", action="store_true", help="Exclude same-sector companies")

    sp = sub.add_parser(
        "similar-notes", help="K nearest notes by embedding cosine (v_note_embeddings)"
    )
    sp.add_argument(
        "file_path",
        help="Reference note path (e.g. findata/Companies/Agriculture/Avanti_Feeds.md)",
    )
    sp.add_argument("-k", "--k", type=int, default=10, help="Number of neighbors (default 10)")
    sp.add_argument("--doc-type", default=None, help="Restrict candidates to one doc_type")

    sp = sub.add_parser("notes-like", help="Newsletters semantically closest to an entity's note")
    sp.add_argument("entity")
    sp.add_argument("-k", "--k", type=int, default=10, help="Number of neighbors (default 10)")

    sp = sub.add_parser("edition-companies", help="Companies most similar to an edition note")
    sp.add_argument("edition", help="Edition title or file stem")
    sp.add_argument("-k", "--k", type=int, default=10, help="Number of neighbors (default 10)")

    sp = sub.add_parser(
        "near-duplicates",
        help="Near-duplicate note pairs above a cosine threshold (QA tripwire)",
    )
    sp.add_argument("--min-sim", type=float, default=0.9)
    sp.add_argument("--doc-type", default="company")
    sp.add_argument("--limit", type=int, default=100)

    sp = sub.add_parser(
        "rebuild",
        help="Rebuild materialised tables in-place (run after parse_newsletter --apply / derive-relations)",
    )
    sp.add_argument(
        "--stamp-centrality",
        action="store_true",
        help="Also re-stamp v_centrality_* tables (lane-served metrics skipped; default: drop them; use stamp-centrality later instead)",
    )
    sp.add_argument(
        "--duckdb",
        default=None,
        help=(
            "Target the .duckdb cache file explicitly (default: the live graph.duckdb). "
            "The build is a SWAP (os.replace of the target inode) — refused while the "
            "store is served by the quack server, and destructive to the live cache; "
            "point it at a scratch file for a hermetic rebuild."
        ),
    )
    sp = sub.add_parser(
        "fresh",
        help="Drop the .duckdb file and rebuild from scratch (use after version bumps or corruption)",
    )
    sp.add_argument(
        "--stamp-centrality",
        action="store_true",
        help="Also re-stamp v_centrality_* tables (lane-served metrics skipped)",
    )
    sp.add_argument(
        "--duckdb",
        default=None,
        help="Target the .duckdb cache file explicitly (default: the live graph.duckdb)",
    )
    sub.add_parser(
        "stamp-centrality",
        help="Re-stamp v_centrality_* tables on the warm cache (lane-served metrics skipped per ROUTING; centrality_rebuild_contract explicit lane)",
    )
    sub.add_parser(
        "update-extensions",
        help="Check installed DuckDB extensions for updates and install them",
    )

    args = p.parse_args(argv)

    handled = _cli_admin_cmd(args)
    if handled is not None:
        return handled

    con = connect()
    for arm in (
        _cli_sector_arms,
        _cli_edge_arms,
        _cli_pair_arms,
        _cli_semantic_arms,
        _cli_note_arms,
        _cli_market_arms,
    ):
        handled = arm(con, args)
        if handled is not None:
            return handled
    return 0


def _cli_admin_cmd(args: argparse.Namespace) -> int | None:
    """graph_rebuild_fast_path S4: the no-connection admin arms of _cli,
    extracted with the mask off. Returns None when *args.cmd* is not one
    of these (the caller falls through to the query arms)."""
    # rebuild / fresh / update-extensions don't need a query connection.
    if args.cmd == "rebuild":
        rebuild(stamp_centrality=args.stamp_centrality, duckdb_path=args.duckdb)
        note = (
            " (+ centrality stamp)"
            if args.stamp_centrality
            else " (data-only; v_centrality_* dropped)"
        )
        target = args.duckdb or DUCKDB_PATH
        print(f"✓ DuckDB graph rebuilt ({target}){note}", file=sys.stderr)
        return 0
    if args.cmd == "fresh":
        fresh_rebuild(stamp_centrality=args.stamp_centrality, duckdb_path=args.duckdb)
        note = (
            " (+ centrality stamp)"
            if args.stamp_centrality
            else " (data-only; v_centrality_* dropped)"
        )
        target = args.duckdb or DUCKDB_PATH
        print(f"✓ DuckDB graph rebuilt from scratch ({target}){note}", file=sys.stderr)
        return 0
    if args.cmd == "stamp-centrality":
        stamp_centrality_cache()
        print(f"✓ centrality cache stamped ({DUCKDB_PATH})", file=sys.stderr)
        return 0
    if args.cmd == "update-extensions":
        changed = update_extensions()
        if changed:
            for name, version in changed:
                print(f"  updated {name} → {version}")
        else:
            print("✓ all extensions up to date")
        return 0
    return None


def _cli_sector_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: sector/neighborhood print arms. None = not my command."""
    if args.cmd == "sector-of":
        print(sector_of(con, args.company) or "<no sector>")
    elif args.cmd == "sector-members":
        members = sector_members(con, args.sector, market_cap=args.market_cap)
        for m in members[: args.limit]:
            print(m)
        print(f"({len(members)} total)", file=sys.stderr)
    elif args.cmd == "neighbors":
        for direction, other, label in neighbors(con, args.entity):
            print(f"{direction:3} --{label}--> {other}")
    elif args.cmd == "shortest":
        path = shortest_path(
            con, args.src, args.dst, max_hops=args.max_hops, edge_label=args.edge_label
        )
        if path is None:
            print(f"no path {args.src!r} → {args.dst!r} within {args.max_hops} hops")
            return 1
        for name, hop in path:
            print(f"  hop {hop}: {name}")
    else:
        return None
    return 0


def _cli_edge_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: raw-SQL and pairwise-relation print arms. None = not mine."""
    if args.cmd == "sql":
        for row in sql(con, args.query):
            print(row)
    elif args.cmd == "peers":
        peers_list = peers(con, args.company)
        if not peers_list:
            print(f"no competitors recorded for {args.company!r}")
        for p in peers_list:
            print(p)
    else:
        return None
    return 0


def _cli_pair_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: JV / group-sibling print arms. None = not my command."""
    if args.cmd == "jv-partners":
        partners = jv_partners(con, args.company)
        if not partners:
            print(f"no JVs recorded for {args.company!r}")
        for partner, venture in partners:
            print(f"{partner:30} {venture}")
    elif args.cmd == "group-siblings":
        sibs = group_siblings(con, args.company)
        if not sibs:
            print(f"no group siblings recorded for {args.company!r}")
        for s in sibs:
            print(s)
    else:
        return None
    return 0


def _cli_semantic_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: embedding-backed print arms. None = not my command."""
    if args.cmd == "semantic-neighbors":
        results = semantic_neighbors(
            con,
            args.company,
            k=args.k,
            metric=args.metric,
            cross_sector=args.cross_sector,
        )
        if not results:
            print(
                "no embeddings found for "
                + repr(args.company)
                + " (run helpers/graph/embeddings.py)"
            )
            return 1
        for name, sector, sim in results:
            print("{:.4f}  {}  [{}]".format(sim, name, sector or "unknown"))
        print(f"({len(results)} results)", file=sys.stderr)
    elif args.cmd == "similar-notes":
        results = similar_notes(con, args.file_path, k=args.k, doc_type=args.doc_type)
        if results is None:
            print(f"no embedded note for {args.file_path!r}")
            return 1
        for path, title, sim in results:
            print(f"{sim:.4f}  {title}  ({path})")
        print(f"({len(results)} results)", file=sys.stderr)
    else:
        return None
    return 0


def _cli_note_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: note-embedding print arms. None = not my command."""
    if args.cmd == "notes-like":
        results = notes_like_entity(con, args.entity, k=args.k)
        if results is None:
            print(f"no embedded note for entity {args.entity!r}")
            return 1
        for path, title, sim in results:
            print(f"{sim:.4f}  {title}  ({path})")
        print(f"({len(results)} results)", file=sys.stderr)
    elif args.cmd == "edition-companies":
        results = edition_companies(con, args.edition, k=args.k)
        if results is None:
            print(f"no edition note matches {args.edition!r}")
            return 1
        for path, title, sim in results:
            print(f"{sim:.4f}  {title}  ({path})")
        print(f"({len(results)} results)", file=sys.stderr)
    else:
        return None
    return 0


def _cli_market_arms(con: duckdb.DuckDBPyConnection, args: argparse.Namespace) -> int | None:
    """S4 split: acquisitions/cycles/near-duplicate arms. None = not mine."""
    if args.cmd == "acquisitions":
        acqs = acquisitions(con, args.acquirer)
        if not acqs:
            print(f"no acquisitions recorded for {args.acquirer!r}")
        for acquired, year in acqs:
            print(f"{acquired:30} {year}")
    elif args.cmd == "cycles":
        # Bundle G3 diagnostic: directed cycles in the graph. Should be empty
        # for symmetric edge types (one directed row per pair) and strictly
        # acyclic types (acquired, subsidiary_of). Any cycle is a data bug.
        cycles = find_cycles(
            con, max_hops=args.max_hops, edge_label=args.edge_label, limit=args.limit
        )
        if not cycles:
            label_note = f" for edge_label={args.edge_label!r}" if args.edge_label else ""
            print(f"no directed cycles found{label_note} (max_hops={args.max_hops})")
        else:
            for c in cycles:
                print("  " + " -> ".join(c))
            print(f"({len(cycles)} cycle(s))", file=sys.stderr)
    elif args.cmd == "near-duplicates":
        pairs = near_duplicate_notes(
            con, min_sim=args.min_sim, doc_type=args.doc_type, limit=args.limit
        )
        if not pairs:
            print(f"no note pairs above {args.min_sim} (doc_type={args.doc_type!r})")
        for pa, pb, ta, tb, sim in pairs:
            print(f"{sim:.4f}  {ta or pa}  <->  {tb or pb}")
        print(f"({len(pairs)} pair(s))", file=sys.stderr)
    else:
        return None
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
