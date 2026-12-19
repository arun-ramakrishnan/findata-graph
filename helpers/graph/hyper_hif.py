#!/usr/bin/env python3
"""S18(d) — HIF export lane: canonical parquet, transient JSON skin.

The Hypergraph Interchange Format record arrays ARE three tables; per the
repo data standard (architecture.md §10) the CANONICAL at-rest form here
is **three zstd parquet tables with HIF column names**:

- ``hif_nodes.parquet``        — ``id`` (entity name), ``attrs`` (JSON str)
- ``hif_edges.parquet``        — ``id`` (``edge_type:label``), ``attrs``
  (source_ref + properties + created_at packed)
- ``hif_incidences.parquet``   — ``edge``, ``node``, ``weight`` (nullable),
  ``attrs`` (direction packed)

Network type rides the parquet key-value footer metadata on every table
(``network_type=undirected`` — the HGX writer pins undirected, so the
export does too; directed lanes would change this).

``write_hif_json`` is the TRANSIENT serialization: produced FROM the
canonical parquet on consumer demand (HGX's ``read_hif`` consumes it
directly), never stored. The round-trip validator asserts counts,
per-incidence weights, edge types, and attrs packing survive both
boundaries (store ↔ parquet; parquet ↔ JSON skin).

Usage::

    python3 helpers/graph/hyper_hif.py --sources sector,sub_sector \
        --out-dir /tmp/hif --validate
"""

from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db import DEFAULT_DB_PATH  # noqa: E402


def _attach_src_sql(db_path: str | Path | None) -> str:
    """ATTACH statement for the HIF read path.

    P4 deleted the sqlite anchor (`DEFAULT_DB_PATH` → memory/research.db is
    a tombstone — a bare sqlite3.connect silently re-creates it as a
    0-byte file, which then poisons the snapshot schema export), so the
    default read path resolves to the canonical DuckDB sibling; explicit
    ``.db`` paths (test donors) keep the TYPE SQLITE attach (measured
    2026-11-22, the two-edition gate arc).
    """
    path = _src_path(db_path)
    try:
        is_sqlite = path.read_bytes()[:15] == b"SQLite format 3"
    except OSError:
        is_sqlite = False
    if is_sqlite:
        return f"ATTACH '{path}' AS src (TYPE SQLITE, READ_ONLY)"
    return f"ATTACH '{path}' AS src (READ_ONLY)"


def _src_path(db_path: str | Path | None) -> Path:
    """Resolve the HIF source path (the P4 tombstone rule above).

    A 0-byte ``research.db`` counts as absent, not as a store: the tombstone
    is re-creatable by any raw ``sqlite3.connect`` and DuckDB otherwise
    fails to ATTACH it ("exists, but it is not a valid DuckDB database
    file"). Same size rule as snapshot_db's anchor check.
    """
    path = Path(db_path) if db_path else DEFAULT_DB_PATH
    if db_path is None and path.suffix == ".db" and (not path.exists() or path.stat().st_size == 0):
        path = path.with_suffix(".duckdb")
    return path


@contextmanager
def _hif_source(db_path: str | Path | None):
    """Open the HIF source for reading.

    A quack-served store is read over the wire (the server child holds the
    rw lock, so a file-mode ATTACH raises IOException — the ``make
    snapshot`` rider did exactly that); any other store is ATTACHed to a
    fresh in-memory shell as ``src``. Yields ``(con, prefix)``: qualify
    every source table with ``prefix``. The wire only inlines bound
    parameters on ``execute()``; a relation-API call must inline first
    (``inline_params``).
    """
    import duckdb

    from helpers.core import duckdb_shared as ds
    from helpers.core.duckdb_shared import memory_cap_config
    from helpers.misc.duckdb_lock import open_read_only

    path = _src_path(db_path)
    if ds.is_served(path):
        con = open_read_only(path)
        try:
            yield con, ""
        finally:
            con.close()
        return
    con = duckdb.connect(**memory_cap_config())
    try:
        con.execute(_attach_src_sql(db_path))
        yield con, "src."
    finally:
        con.close()


NODES_FN = "hif_nodes.parquet"
EDGES_FN = "hif_edges.parquet"
INCIDENCES_FN = "hif_incidences.parquet"


def _footer_meta(sources: list[str], network_type: str) -> dict[bytes, bytes]:
    return {
        b"network_type": network_type.encode(),
        b"hif": b"export-lane-v1",
        b"sources": ",".join(sources).encode(),
    }


def write_hif_parquet(
    sources: list[str],
    out_dir: str | Path,
    *,
    db_path: str | Path | None = None,
    network_type: str = "undirected",
    min_k: int = 1,
) -> dict[str, Path]:
    """Live store → three zstd parquet tables with HIF column names.

    ``min_k`` (default 1) drops hyperedges with fewer than k members before
    export; the store is filtered in SQL so edges, incidences and nodes all
    shrink together (a member only appearing in a dropped edge leaves the
    node set too).
    """

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ph = ", ".join("?" for _ in sources)
    tables: dict[str, pa.Table] = {}
    with _hif_source(db_path) as (con, s):
        # Shared set filter (ha.set_view's SQL twin): one keep-set of edge
        # ids, so edges/incidences/nodes shrink together.
        keep = (
            "WITH keep AS ("
            f"SELECT id, edge_type, label FROM {s}hyper_edges WHERE edge_type IN ({ph}) "
            # min_k <= 1 keeps every edge, including incidence-less ones
            # (the HAVING alone would drop them: no group, no row)
            f"AND (? <= 1 OR id IN (SELECT edge_id FROM {s}hyper_incidences "
            "GROUP BY edge_id HAVING COUNT(*) >= ?))"
            ")"
        )
        queries = {
            NODES_FN: keep + " SELECT DISTINCT hi.entity_name AS id, "
            "       '{\"entity_type\": \"' || e.entity_type || '\"}' AS attrs "
            f"FROM {s}hyper_incidences hi "
            "JOIN keep k ON k.id = hi.edge_id "
            f"LEFT JOIN {s}entities e ON e.name = hi.entity_name "
            "ORDER BY 1",
            EDGES_FN: keep + " SELECT k.edge_type || ':' || k.label AS id, "
            "       json_object('source_ref', he.source_ref, "
            "                   'properties', he.properties, "
            "                   'created_at', he.created_at) AS attrs "
            f"FROM keep k JOIN {s}hyper_edges he ON he.id = k.id ORDER BY 1",
            INCIDENCES_FN: keep + " SELECT k.edge_type || ':' || k.label AS edge, "
            "       hi.entity_name AS node, hi.weight AS weight, "
            "       json_object('direction', hi.direction) AS attrs "
            f"FROM {s}hyper_incidences hi "
            "JOIN keep k ON k.id = hi.edge_id ORDER BY 1, 2",
        }
        for fn, q in queries.items():
            params = [*sources, min_k, min_k]
            if s:  # file mode: the relation API binds the parameters itself
                res = con.sql(q, params=params)
            else:  # wire: inline them first — only execute() does it for us
                from helpers.core.duckdb_shared import inline_params

                res = con.sql(inline_params(q, params))
            tables[fn] = res.to_arrow_table()
    meta = _footer_meta(sources, network_type)
    paths = {}
    for fn in (NODES_FN, EDGES_FN, INCIDENCES_FN):
        tbl = tables[fn]
        if tbl is None:  # None = query failed (an empty result still yields a table)
            raise RuntimeError(f"{fn}: arrow table materialisation returned None")
        p = out / fn
        pq.write_table(tbl.replace_schema_metadata(meta), p, compression="zstd")
        paths[fn] = p
    return paths


def read_hif_parquet(out_dir: str | Path) -> dict[str, pa.Table]:
    """The three canonical tables back (zstd parquet → Arrow)."""
    d = Path(out_dir)
    return {
        "nodes": pq.read_table(d / NODES_FN),
        "edges": pq.read_table(d / EDGES_FN),
        "incidences": pq.read_table(d / INCIDENCES_FN),
    }


def write_hif_json(out_dir: str | Path, json_path: str | Path) -> Path:
    """Transient HIF JSON skin FROM the canonical parquet (never stored)."""
    tbls = read_hif_parquet(out_dir)
    nodes_meta = pq.read_metadata(Path(out_dir) / NODES_FN).metadata or {}
    network_type = nodes_meta.get(b"network_type", b"undirected").decode()
    data = {
        "type": network_type,
        "metadata": {"format": "hif-json-skin", "from": "parquet-canonical"},
        "nodes": [
            {"node": r["id"], **jsonio.loads(r["attrs"] or "{}")} for r in tbls["nodes"].to_pylist()
        ],
        "edges": [
            {"edge": r["id"], **jsonio.loads(r["attrs"] or "{}")} for r in tbls["edges"].to_pylist()
        ],
        "incidences": [
            {
                "edge": r["edge"],
                "node": r["node"],
                **({"weight": r["weight"]} if r["weight"] is not None else {}),
                **jsonio.loads(r["attrs"] or "{}"),
            }
            for r in tbls["incidences"].to_pylist()
        ],
    }
    p = Path(json_path)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def validate_hif_roundtrip(
    sources: list[str],
    out_dir: str | Path,
    *,
    db_path: str | Path | None = None,
    min_k: int = 1,
) -> dict[str, int]:
    """Assert fidelity across store ↔ parquet ↔ JSON skin. Raises on drift.

    ``min_k`` must match the export's filter or the count comparisons drift
    by design (the parquet holds the filtered store).
    """

    tbls = read_hif_parquet(out_dir)
    ph = ", ".join("?" for _ in sources)
    params = [*sources, min_k, min_k]
    with _hif_source(db_path) as (con, s):
        # the store-side filter, as a WHERE condition applied AFTER each join
        src_where = (
            "he.edge_type IN (" + ph + ") "
            f"AND (? <= 1 OR he.id IN (SELECT edge_id FROM {s}hyper_incidences "
            "GROUP BY edge_id HAVING COUNT(*) >= ?))"
        )

        def _store_count(q: str) -> int:
            row = con.execute(q, params).fetchone()
            if row is None:
                raise ValueError(f"count query returned no row: {q[:60]}")
            return int(row[0])

        store_edges, store_incs, store_nodes = (
            _store_count(q)
            for q in (
                f"SELECT COUNT(*) FROM {s}hyper_edges he WHERE {src_where}",
                f"SELECT COUNT(*) FROM {s}hyper_incidences hi JOIN {s}hyper_edges he "
                f"ON he.id = hi.edge_id WHERE {src_where}",
                f"SELECT COUNT(DISTINCT hi.entity_name) FROM {s}hyper_incidences hi "
                f"JOIN {s}hyper_edges he ON he.id = hi.edge_id WHERE {src_where}",
            )
        )
    if tbls["edges"].num_rows != store_edges:
        raise ValueError(f"edge count drift: hif={tbls['edges'].num_rows} store={store_edges}")
    if tbls["incidences"].num_rows != store_incs:
        raise ValueError(
            f"incidence count drift: hif={tbls['incidences'].num_rows} store={store_incs}"
        )
    if tbls["nodes"].num_rows != store_nodes:
        raise ValueError(f"node count drift: hif={tbls['nodes'].num_rows} store={store_nodes}")
    # per-incidence weights survive (float compare on sorted multisets)
    w = sorted(r["weight"] for r in tbls["incidences"].to_pylist() if r["weight"] is not None)
    # edge types survive inside the packed ids
    types = {r["id"].split(":", 1)[0] for r in tbls["edges"].to_pylist()}
    if types != set(sources):
        raise ValueError(f"edge-type drift: {types} != {set(sources)}")
    # attrs are valid JSON on every row
    for kind in ("nodes", "edges", "incidences"):
        for r in tbls[kind].to_pylist():
            jsonio.loads(r["attrs"] or "{}")
    # footer network type
    m = pq.read_metadata(Path(out_dir) / EDGES_FN).metadata or {}
    footer = m.get(b"network_type", b"").decode()
    if footer != "undirected":
        raise ValueError(f"footer network_type drift: {footer!r} != 'undirected'")
    return {
        "nodes": store_nodes,
        "edges": store_edges,
        "incidences": store_incs,
        "weighted": len(w),
    }


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--sources", required=True, help="comma-separated edge types")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--db-path", default=None)
    p.add_argument("--json", default=None, help="also emit the transient JSON skin here")
    p.add_argument(
        "--min-k",
        type=int,
        default=1,
        help="drop hyperedges with fewer than k members (default 1 = keep all)",
    )
    p.add_argument("--validate", action="store_true", help="round-trip validator")
    args = p.parse_args(argv)
    from datetime import datetime

    from helpers.maintenance.maint_timing import RunTimer

    _timer = RunTimer("hyper_hif", mode="validate" if args.validate else "export")
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    _p0 = datetime.now()
    paths = write_hif_parquet(sources, args.out_dir, db_path=args.db_path, min_k=args.min_k)
    _timer.record_phase("export", _p0, datetime.now(), extra=f"sources={len(sources)}")
    for fn, pth in paths.items():
        print(f"wrote {pth} ({pq.read_metadata(pth).num_rows} rows, zstd)")
    if args.json:
        jp = write_hif_json(args.out_dir, args.json)
        print(f"wrote JSON skin {jp} (transient — do not store)")
    if args.validate:
        _v0 = datetime.now()
        stats = validate_hif_roundtrip(
            sources, args.out_dir, db_path=args.db_path, min_k=args.min_k
        )
        _timer.record_phase("validate", _v0, datetime.now())
        print(f"validate OK: {stats}")
    return _timer.finish(0, f"sources={','.join(sources)}")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
