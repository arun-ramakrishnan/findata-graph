#!/usr/bin/env python3
"""One-shot health probe for the resident quack servers (duckdb_20_quack
Slice B — `make quack-health`), in the llamacpp_health.py shape.

One server per store: iterates every live discovery entry
(`memory/.quack.json`, {alias: {uri, token, pid, path}}, entries for
dead pids dropped), wire-attaches each on its own connection, and
asserts the served store actually answers:

- identity: `SELECT 1` round-trip per server;
- routing coherence: the server's own store file is held rw (the
  read-write hold is the server's identity) — recorded by the entry's
  absolute path; a live pid + wire SELECT 1 is the contract;
- catalog resolution: duckdb_tables() resolves on the attached
  catalog (0 tables is legal for a fresh store — the assertion is
  that the catalog query resolves, not that rows exist);
- graph-cache witness: the server holding memory/graph.duckdb must
  list both HNSW indexes in its own catalog. The read goes through
  ``quack_query_by_name`` because ``duckdb_indexes()`` on the wire
  attachment answers from the client's shadow catalog, which lists no
  indexes. A miss prints the reason the build recorded under
  ``hnsw_indexes`` — ``unrecorded`` on a cache built before the record
  existed.

Exit 0 only when everything answers. Usable from maint / cron /
operator shell; read-only over loopback. With no live servers this is
a clean, immediately-failing probe (exit 1, one line) — never a hang.

Usage: python3 helpers/misc/quack_health.py [--discovery memory/.quack.json]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from helpers.core import duckdb_shared as ds  # noqa: E402

#: The graph cache and the HNSW indexes it must carry. The names repeat
#: ``helpers.graph.query._create_hnsw_indexes`` on purpose — importing the
#: build module would cost this probe its light import — and
#: tests/test_quack_health.py pins the two in step.
_GRAPH_CACHE = Path(__file__).resolve().parents[2] / "memory" / "graph.duckdb"
_HNSW_INDEX_NAMES = ("idx_v_embeddings_emb", "idx_v_note_embeddings_emb")
#: ``_build_meta`` key the writer lanes stamp with what the catalog holds.
_HNSW_META_KEY = "hnsw_indexes"


def _serves_graph_cache(entry: dict) -> bool:
    """True when a discovery entry is the resident server for the graph cache."""
    try:
        return Path(str(entry.get("path", ""))).resolve() == _GRAPH_CACHE.resolve()
    except OSError:
        return False


#: Catalog read the SERVER runs for the witness. ``duckdb_indexes()`` on the
#: wire attachment answers from the client's shadow catalog, which carries
#: table entries but no index entries: it lists nothing even while the
#: server holds both indexes (2026-12-15 — read that way, a healthy cache
#: looks index-less). ``quack_query_by_name`` ships the statement across.
_SERVER_INDEXES = "SELECT index_name FROM duckdb_indexes()"


def _server_index_read(alias: str) -> str:
    """The one statement the server answers with its own index catalog."""
    return f"SELECT index_name FROM quack_query_by_name({ds.sql_lit(alias)}, {ds.sql_lit(_SERVER_INDEXES)})"  # noqa: S608  # alias + statement escaped via ds.sql_lit


def _missing_hnsw_indexes(con: duckdb.DuckDBPyConnection, alias: str) -> list[str]:
    """Index names the server's own catalog should list but does not."""
    rows = con.execute(_server_index_read(alias)).fetchall()
    listed = {str(r[0]) for r in rows}
    return [name for name in _HNSW_INDEX_NAMES if name not in listed]


def _recorded_hnsw_state(con: duckdb.DuckDBPyConnection) -> str:
    """The build's own record of the indexes, or ``unrecorded``."""
    try:
        row = con.execute(
            f"SELECT value FROM _build_meta WHERE key = {ds.sql_lit(_HNSW_META_KEY)}"  # noqa: S608  # schema constant, escaped via ds.sql_lit
        ).fetchone()
    except Exception:  # noqa: BLE001 — a cache built before the record has no such key
        return "unrecorded"
    return str(row[0]) if row and row[0] else "unrecorded"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--discovery", default=None, help="discovery file (default memory/.quack.json)")
    args = ap.parse_args(argv)

    disc = ds.load_discovery(Path(args.discovery) if args.discovery else None)
    if not disc:
        print(f"FAIL quack: no live server (discovery {args.discovery or ds.discovery_path()})")
        return 1

    errs: list[str] = []
    for alias, entry in sorted(disc.items()):
        try:
            con = ds._attach_wire(entry, alias)
        except Exception as e:  # noqa: BLE001 — probe reports, never raises
            errs.append(f"{alias!r} ({entry.get('uri')}) wire attach failed: {e}")
            continue
        try:
            con.execute("SELECT 1").fetchall()
            con.execute(
                f"SELECT COUNT(*) FROM duckdb_tables() WHERE database_name = {ds.sql_lit(alias)}"  # noqa: S608  — alias is a code constant via ds.sql_lit
            ).fetchone()
            # a witness that cannot run (no quack_query_by_name on this
            # client) is a failed probe, not a verdict on the indexes
            missing = _missing_hnsw_indexes(con, alias) if _serves_graph_cache(entry) else []
        except Exception as e:  # noqa: BLE001 — probe reports, never raises
            errs.append(f"{alias!r} probe failed: {e}")
        else:
            if missing:
                errs.append(
                    f"{alias!r} HNSW indexes missing: {', '.join(missing)}; "
                    f"recorded: {_recorded_hnsw_state(con)} — an offline rebuild "
                    "(make quack-stop, make graph-rebuild, make quack-start) recreates them"
                )
        finally:
            con.close()

    if errs:
        for e in errs:
            print(f"FAIL quack: {e}")
        return 1
    pids = ",".join(str(e.get("pid")) for e in disc.values())
    print(f"ok   quack dbs={sorted(disc)} pids=[{pids}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
