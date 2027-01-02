#!/usr/bin/env python3
"""Rebuild the `convo_search` index over the harvested conversation corpus.

The index is POINTERS, not payloads: one DuckDB table
(``memory/convo_search.duckdb``) keyed (harness, part_id) with the
parquet file/row pointer, digest metadata, an 8 KiB snippet, the
granite 384-d embedding, and the native FTS index over the full text
(S3; the SQLite FTS5 sidecar ``memory/convo_search_fts.db`` was RETIRED
in S5 of the duckdb_sidecar_fold proposal). The corpus itself is
the parquet archive written by ``harvest_conversations.py`` — the index
is fully rebuildable from it and never stores full bodies (convo_search
proposal, 2026-09-27; trial-measured: FTS ~1 ms, cosine linear-scan
sub-second at corpus scale, batch≈serial per-text on 1 KiB texts, so
the cold embed rides the pinned pool via ``embed_documents_parallel``
behind the shared ``embed_cache``).

Staleness contract mirrors the search-fresh family: per-corpus-file
blake2b fingerprint; ``--check`` reports new/changed/deleted drift and
exits 1 without writing; default rebuilds EVERYTHING (cheap after the
first pass — the content-addressed cache absorbs unchanged snippets);
``--incremental`` reprocesses only changed files.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    # Repo root on sys.path BEFORE helpers.* imports so the script works
    # as a bare `python3 helpers/maintenance/rebuild_convo_search.py` (the
    # rebuild_*_search convention, Makefile search-fresh shape).
    sys.path.insert(0, str(_REPO_ROOT))

import duckdb  # noqa: E402  # after the sys.path shim (bare-script convention)
from helpers.core import duckdb_shared as ds  # noqa: E402  (bare-script entry point; bootstrap above)
from helpers.core import jsonio  # noqa: E402  (tolerant JSON: corpus meta is data, not trust)
from helpers.misc.duckdb_lock import (  # noqa: E402
    _EXTENDED_RETRY_DELAYS_S,
    connect_with_lock_retry,
    io_lock,
    open_read_only,
)

REPO = _REPO_ROOT
CORPUS_DIR_GLOB = "memory/data/harness/*/conversations/*.parquet"
SNIPPET_CAP = 8 * 1024
MIN_TEXT_LEN = 1
EMBED_DIMS = 384
_PSEUDO_DIMS = 64
# Protocol markers, not conversation: opencode writes a `step-finish` part
# per step whose text is "tool-calls"/"stop" (15,449 corpus rows, and the
# single digest "tool-calls" repeated 14,375 times). The CORPUS keeps
# everything — it is the archive of record — but indexing them spends
# embeddings on the word "stop" and pollutes lexical recall.
SKIP_PART_PREFIXES = ("step-",)

_pseudo_warned = False

# S1 (duckdb_pure_stack): the embedding column is SIZED FLOAT[N] rather than
# FLOAT[]. The size comes from the RUN's resolved embedder dims, never a
# constant: production granite pins 384 (the EMBED_DIMS cache-lane guard
# above), the store stamps convo_meta embed_dims for readers, and a future
# third dim is a model change riding a full rebuild (FI-2 in
# doc/local/evaluations/unified_backend_assessment.md). The legacy apply path
# keeps creating the UNSIZED column: incremental windows never rebuild the
# column, and unsized stores keep accepting any dims until a full pass sizes
# them. (Sizing also used to be load-bearing for the retired HNSW index,
# whose keys must be FLOAT[N] — probe 2026-11-05, /mnt/data/tmp/hnsw_unsized_probe.py.)


def _load_vss(con) -> None:
    """Bind a persisted HNSW index before an in-place write window.

    Historical, but still load-bearing for stores built before the
    2026-11-09 retirement: those carry a persisted HNSW index on
    convo_search.embedding, and a connection that modifies that table
    without the extension loaded fails at bind time — ``unknown index type
    'HNSW'`` (gate-arc hit 2026-11-05: the incremental write window died
    after its 280 s embed). No-op for a post-retirement store (nothing to
    bind) and for fresh tmp builds. Cheap when idle: the extension is cached
    under ~/.duckdb/extensions. Retire with the last HNSW-bearing store
    (proposal convo_search_drop_hnsw_numpy_copy_compact S5).
    """
    con.execute("INSTALL vss")
    con.execute("LOAD vss")


def _convo_search_ddl(dims: int | None) -> str:
    """convo_search DDL; dims=None keeps the legacy unsized FLOAT[] column."""
    sized = f"[{dims}]" if dims is not None else "[]"
    return f"""
CREATE TABLE IF NOT EXISTS convo_search (
  harness VARCHAR, session_id VARCHAR, part_id VARCHAR,
  file_path VARCHAR, row_no BIGINT,
  ts TIMESTAMP, role VARCHAR, agent VARCHAR, model VARCHAR, part_type VARCHAR,
  text VARCHAR, -- full part text (S3): input to the native FTS index
  text_len BIGINT, snippet VARCHAR, embedding FLOAT{sized},
  provenance VARCHAR DEFAULT '',
  content_hash VARCHAR, -- S4: sha256(full text); row_no is NOT identity
  -- bili lane projection (proposal bili_first_class_convo_search S3): the
  -- compression-summary payload carries its own lifecycle fields in the
  -- corpus `meta` JSON, but `meta` itself is up to 1.9 MB per row and
  -- never enters the index. Project ONLY the two the query surface filters
  -- on. NULL means "this row has no bili metadata" — an unspecified
  -- active/tier, never a default of 0/1. Column order MUST match the
  -- migrated live table (content_hash predates bili; bili was appended via
  -- ALTER TABLE ADD COLUMN) or the positional INSERT ... SELECT in
  -- _bulk_insert misaligns.
  bili_active BOOLEAN,
  bili_tier INTEGER,
  PRIMARY KEY (harness, part_id)
)
"""


CONVO_META_DDL = "CREATE TABLE IF NOT EXISTS convo_meta (key VARCHAR PRIMARY KEY, value VARCHAR)"

# Tables a compaction must copy AND count-verify. convo_search/convo_meta
# carry the index proper; harvest_meta/part_index carry the harvest
# watermarks and its own key map. The old swap path had to mirror those two
# by hand (_carry_harvest_state) because it rebuilt from the corpus; COPY
# carries every table, so the parity gate below is what protects them.
_COMPACT_TABLES = ("convo_search", "convo_meta", "harvest_meta", "part_index")


def _corpus_files() -> list[Path]:
    return sorted(REPO.glob(CORPUS_DIR_GLOB))


def _provenance_migration(db_path: Path) -> bool:
    """Add `provenance` to an index built before the column existed.

    Returns True when the column was just added, so the caller can force a full
    rebuild. `CREATE TABLE IF NOT EXISTS` cannot do this — it is a no-op on a
    table that already exists, which is why the DDL change alone would have left
    every pre-existing row reading NULL with no error raised anywhere.

    A missing index file needs no migration: it is built from the DDL.
    """
    ds.assert_not_served(db_path)  # in-place DDL write: forbidden against a served store
    if not db_path.exists():
        return False
    try:
        # A lock conflict here previously read as "table absent" and
        # triggered a pointless rebuild — queue behind the holder first;
        # only after the 60 s ladder gives up do we treat it as absent.
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(db_path), **ds.memory_cap_config()),
            delays=_EXTENDED_RETRY_DELAYS_S,
        )
    except duckdb.Error:
        return False
    try:
        cols = {r[0] for r in con.execute("DESCRIBE convo_search").fetchall()}
    except duckdb.Error:
        return False  # table absent: the fresh build gets the column from the DDL
    finally:
        con.close()
    if "provenance" in cols:
        return False
    con = connect_with_lock_retry(
        lambda: duckdb.connect(str(db_path), **ds.memory_cap_config()),
        delays=_EXTENDED_RETRY_DELAYS_S,
    )
    try:
        _load_vss(con)  # ALTER on a post-S1 store binds the HNSW index
        con.execute(
            "ALTER TABLE convo_search ADD COLUMN IF NOT EXISTS provenance VARCHAR DEFAULT ''"
        )
    finally:
        con.close()
    return True


def _bili_column_migration(db_path: Path) -> bool:
    """Add `bili_active`/`bili_tier` to an index built before S3.

    Same trap as `_provenance_migration`: `CREATE TABLE IF NOT EXISTS` is a
    no-op on an existing table, so changing the DDL alone leaves every
    pre-existing row without the columns and nothing raises.

    Returns True when the columns were just added, which makes the caller
    backfill them from the parquet `meta` (a full re-embed would cost ~45
    minutes to change nothing but these two columns).
    """
    ds.assert_not_served(db_path)  # in-place DDL write: forbidden against a served store
    if not db_path.exists():
        return False
    try:
        # A lock conflict here previously read as "table absent" and
        # triggered a pointless rebuild — queue behind the holder first;
        # only after the 60 s ladder gives up do we treat it as absent.
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(db_path), **ds.memory_cap_config()),
            delays=_EXTENDED_RETRY_DELAYS_S,
        )
    except duckdb.Error:
        return False
    try:
        cols = {r[0] for r in con.execute("DESCRIBE convo_search").fetchall()}
    except duckdb.Error:
        return False  # table absent: the fresh build gets them from the DDL
    finally:
        con.close()
    if {"bili_active", "bili_tier"} <= cols:
        return False
    con = connect_with_lock_retry(
        lambda: duckdb.connect(str(db_path), **ds.memory_cap_config()),
        delays=_EXTENDED_RETRY_DELAYS_S,
    )
    try:
        _load_vss(con)  # ALTER on a post-S1 store binds the HNSW index
        con.execute("ALTER TABLE convo_search ADD COLUMN IF NOT EXISTS bili_active BOOLEAN")
        con.execute("ALTER TABLE convo_search ADD COLUMN IF NOT EXISTS bili_tier INTEGER")
    finally:
        con.close()
    return True


def _file_hash(f: Path) -> str:
    return hashlib.blake2b(f.read_bytes(), digest_size=8).hexdigest()


def _backfill_provenance(db_path: Path, files: list[Path]) -> tuple[int, int]:
    """Fill `provenance` on existing rows from their parquet's `source`.
    Joined on `(file_path, part_id)`, NOT per-file: 19 of the 271 corpus files
    carry MIXED provenance (a session harvested live and also covered by a
    snapshot has both `opencode:live` and `opencode-snap:<ts>` in one file),
    so a per-file UPDATE either writes a lie or skips the file and leaves its
    ~2,670 rows empty. `part_id` is the stable row key — the same doctrine as
    `_provenance_drift`'s join (part_ids survive harness compactions and
    multi-source merges; `row_no` does not: measured 2026-11-10, after the
    dsh snapshot lane merged snapshot+live rows into one seq-ordered file,
    39 of 491 index rows held a `row_no` that no longer matched their parquet
    position, and the old positional backfill swapped two rows' provenance).
    No re-embedding either way.

    Returns (files, rows).
    """
    import pyarrow.parquet as pq

    # Wire-routed write (Slice B wave 2): when the store is served this
    # UPDATE flows over the quack wire and the server serializes it;
    # unserved it is the plain file connect. The swap guard does not
    # apply — this is an in-place relabel, not an os.replace.
    with (
        io_lock(db_path, exclusive=True) if not ds.is_served(db_path) else contextlib.nullcontext()
    ):
        con = ds.connect_shared(str(db_path), read_only=False)
        try:
            files_touched = 0
            for f in files:
                rel = str(f.relative_to(REPO))
                try:
                    tbl = pq.read_table(f, columns=["part_id", "source"])
                except Exception:  # noqa: S112  # unreadable file: --check reports it; index refresh continues
                    continue
                pids = tbl.column("part_id").to_pylist()
                srcs = tbl.column("source").to_pylist()
                if not any(srcs):
                    continue
                # Wire clients cannot bind parameters (Slice B learning):
                # emit literals for both modes — sql_lit renders identically
                # for the file connect.
                rel_lit = ds.sql_lit(rel)
                rows = con.execute(
                    f"SELECT part_id, provenance FROM convo_search WHERE file_path = {rel_lit}"  # noqa: S608  — rel_lit via ds.sql_lit
                ).fetchall()
                if not rows:
                    continue
                by_pid = dict(rows)
                # one UPDATE per distinct source in the file, not per row
                buckets: dict[str, list[str]] = {}
                for pid, src in zip(pids, srcs):
                    if pid and pid in by_pid and src:
                        buckets.setdefault(src, []).append(pid)
                if not buckets:
                    continue
                files_touched += 1
                for src, ids in buckets.items():
                    ph = ",".join(ds.sql_lit(p) for p in ids)
                    con.execute(
                        f"UPDATE convo_search SET provenance = {ds.sql_lit(src)} "  # noqa: S608  — src/rel_lit/pid via ds.sql_lit
                        f"WHERE file_path = {rel_lit} AND part_id IN ({ph})"
                    )
            total_row = con.execute(
                "SELECT count(*) FROM convo_search WHERE provenance <> ''"
            ).fetchone()
            total = int(total_row[0]) if total_row else 0
        finally:
            con.close()
    return (files_touched, total)


def _backfill_models(db_path: Path, files: list[Path]) -> tuple[int, int]:
    """Fill `model` on existing rows from their parquet's `model`.

    Sibling of `_backfill_provenance` for the same in-place-repair blind
    spot: the model migrations (`--migrate-zcode-models` /
    `--migrate-opencode-models`) rewrite corpus parquets with text and
    part_ids untouched, so no incremental rebuild ever notices a changed
    facet — the corpus said one thing, the index another (measured
    2026-10-18: corpus 0 dict-string model rows, index 5,327). Same
    2026-10-18: corpus 0 dict-string model rows, index 5,327). Joins on the
    stable `(file_path, part_id)` key (same doctrine as `_backfill_provenance`),
    no re-embedding; only rows whose index value differs are written, so the
    count is honest.

    Returns (files, rows).
    """
    import pyarrow.parquet as pq

    files_touched = 0
    rows_touched = 0
    with io_lock(db_path, exclusive=True):
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(db_path), **ds.memory_cap_config())
        )
        try:
            _load_vss(con)  # UPDATE convo_search below must bind the HNSW index
            for f in files:
                rel = str(f.relative_to(REPO))
                try:
                    tbl = pq.read_table(f, columns=["part_id", "model"])
                except Exception:  # noqa: S112  # unreadable file: --check reports it; index refresh continues
                    continue
                pids = tbl.column("part_id").to_pylist()
                models = tbl.column("model").to_pylist()
                rows = con.execute(
                    "SELECT part_id, model FROM convo_search WHERE file_path = ?",
                    [rel],
                ).fetchall()
                if not rows:
                    continue
                by_pid = dict(rows)
                # one UPDATE per distinct model value in the file, not per row
                buckets: dict[str, list[str]] = {}
                for pid, m in zip(pids, models):
                    if pid and pid in by_pid and m and by_pid[pid] != m:
                        buckets.setdefault(m, []).append(pid)
                if not buckets:
                    continue
                files_touched += 1
                for m, ids in buckets.items():
                    ph = ",".join("?" * len(ids))
                    con.execute(
                        f"UPDATE convo_search SET model = ? "  # noqa: S608  # constant template; only the placeholder count varies
                        f"WHERE file_path = ? AND part_id IN ({ph})",
                        [m, rel, *ids],
                    )
                    rows_touched += len(ids)
        finally:
            con.close()
    return (files_touched, rows_touched)


def _backfill_bili(db_path: Path, files: list[Path]) -> tuple[int, int]:
    """Fill `bili_active`/`bili_tier` from the parquet `meta` on existing rows.

    Same join doctrine as `_backfill_provenance`: on `(file_path, part_id)`,
    never per file and never positionally. Only bili rows carry the fields,
    but the SELECT is per file anyway — one UPDATE per distinct
    (active, tier) pair, not per row.

    No re-embed: this rewrites two nullable columns.
    """
    import pyarrow.parquet as pq

    with (
        io_lock(db_path, exclusive=True) if not ds.is_served(db_path) else contextlib.nullcontext()
    ):
        con = ds.connect_shared(str(db_path), read_only=False)
        try:
            files_touched = rows_touched = 0
            for f in files:
                rel = str(f.relative_to(REPO))
                try:
                    tbl = pq.read_table(f, columns=["part_id", "agent", "meta"])
                except Exception:  # noqa: S112  # unreadable file: --check reports it
                    continue
                pids = tbl.column("part_id").to_pylist()
                agents = tbl.column("agent").to_pylist()
                metas = tbl.column("meta").to_pylist()
                rel_lit = ds.sql_lit(rel)
                rows = con.execute(
                    f"SELECT part_id FROM convo_search WHERE file_path = {rel_lit}"  # noqa: S608  — rel_lit via ds.sql_lit
                ).fetchall()
                if not rows:
                    continue
                indexed = {r[0] for r in rows}
                # (active, tier) -> [part_id, ...]: a handful of buckets per
                # file, so this is a few UPDATEs rather than one per row.
                buckets: dict[tuple[bool | None, int | None], list[str]] = {}
                for pid, ag, meta in zip(pids, agents, metas, strict=True):
                    if not pid or pid not in indexed:
                        continue
                    proj = _bili_columns({"agent": ag or "", "meta": meta})
                    key = (proj["bili_active"], proj["bili_tier"])
                    if key == (None, None):
                        continue
                    buckets.setdefault(key, []).append(pid)
                if not buckets:
                    continue
                files_touched += 1
                for (active, tier), ids in buckets.items():
                    ph = ",".join(ds.sql_lit(p) for p in ids)
                    act_sql = "NULL" if active is None else ("TRUE" if active else "FALSE")
                    tier_sql = "NULL" if tier is None else str(int(tier))
                    con.execute(
                        f"UPDATE convo_search SET bili_active = {act_sql}, "  # noqa: S608  — literals via ds.sql_lit / int
                        f"bili_tier = {tier_sql} "
                        f"WHERE file_path = {rel_lit} AND part_id IN ({ph})"
                    )
                    rows_touched += len(ids)
        finally:
            con.close()
    return (files_touched, rows_touched)


def _bili_columns(row: dict) -> dict:
    """Project the bili lifecycle fields out of the corpus `meta` JSON.

    S3 of proposal bili_first_class_convo_search: the compression-summary
    payload carries `tier`/`active`/`namespace`, and the corpus `meta`
    column is the ONLY place they live. It is also up to 1.9 MB per row
    (74 MB across the corpus) so it never enters the index — this projects
    just the two the query surface filters on.

    Returns NULL for both on every non-bili row, and on a bili row whose
    payload predates the fields: NULL means "unspecified", which the CLI
    reports as such. It must never become False/0 — that would claim the
    row was deliberately deactivated.
    """
    if row.get("agent") != "bili":
        return {"bili_active": None, "bili_tier": None}
    raw = row.get("meta")
    if not raw:
        return {"bili_active": None, "bili_tier": None}
    try:
        meta = jsonio.loads(raw) if isinstance(raw, str) else raw
    except jsonio.JSONDecodeError, TypeError:
        # A malformed payload is a data problem to surface, not a crash in
        # the middle of a 200k-row rebuild — and not a silent False.
        return {"bili_active": None, "bili_tier": None}
    if not isinstance(meta, dict):
        return {"bili_active": None, "bili_tier": None}
    active = meta.get("active")
    tier = meta.get("tier")
    return {
        "bili_active": None if active is None else bool(active),
        "bili_tier": int(tier) if isinstance(tier, int) else None,
    }


def _read_connection() -> duckdb.DuckDBPyConnection:
    """Read-only in-memory DuckDB connection for parquet pushdowns.

    TimeZone is pinned to UTC because the corpus `ts` column is
    ``timestamp[ms, tz=UTC]`` and the reader stores naive UTC datetimes
    (the old pyarrow ``.replace(tzinfo=None)`` shape); DuckDB otherwise
    renders TIMESTAMPTZ in the host zone.
    """
    con = duckdb.connect(":memory:", **ds.memory_cap_config())
    con.execute("SET TimeZone='UTC'")
    return con


def _convo_row(r: dict, rel: str, harness: str) -> dict | None:
    """One pushed-down parquet row → index row, or None when filtered out."""
    if str(r.get("part_type") or "").startswith(SKIP_PART_PREFIXES):
        return None  # protocol markers — kept in the corpus, not indexed
    text = r.get("text") or ""
    if len(text.strip()) < MIN_TEXT_LEN:
        return None
    ts = r.get("ts")
    return {
        "harness": harness,
        "session_id": r.get("session_id") or "",
        "part_id": r["part_id"],
        "file_path": rel,
        "row_no": int(r["file_row_number"]),
        "ts": ts.replace(tzinfo=None) if ts is not None else None,
        "role": r.get("role") or "",
        "agent": r.get("agent") or "",
        "model": r.get("model") or "",
        "part_type": r.get("part_type") or "text",
        "text": text,
        "text_len": len(text),
        "snippet": text[:SNIPPET_CAP],
        "provenance": r.get("source") or "",
        **_bili_columns(r),
        "content_hash": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
    }


def _harness_of(rel: str) -> str:
    # memory/data/harness/<harness>/conversations/<session>.parquet — the
    # corpus carries no harness column; the segment before `conversations`
    # IS the namespace (works for any corpus root layout).
    parts = Path(rel).parts
    return parts[parts.index("conversations") - 1] if "conversations" in parts else "unknown"


def _read_file(f: Path) -> tuple[str, list[dict]]:
    """One parquet file → (blake2b, index rows); non-text parts dropped."""
    rel = str(f.relative_to(REPO))
    return _read_files([f])[rel]


def _read_files(files: list[Path]) -> dict[str, tuple[str, list[dict]]]:
    """Batch pushdown: one DuckDB scan over all files → (blake2b, rows).

    The parquet predicates (skip protocol parts, non-blank text) and the
    column projection run in DuckDB; ``file_row_number`` preserves the
    original 0-based corpus row pointer. Output is keyed/ordered like the
    old per-file pyarrow loop (every input file appears, even with zero rows).
    """
    if not files:
        return {}
    rels = [str(f.relative_to(REPO)) for f in files]
    hashes = {rel: _file_hash(f) for f, rel in zip(files, rels, strict=True)}
    harnesses = {rel: _harness_of(rel) for rel in rels}
    rows_by_rel: dict[str, list[dict]] = {rel: [] for rel in rels}
    by_path = {str(f): rel for f, rel in zip(files, rels, strict=True)}
    preds = ["NOT starts_with(coalesce(part_type, ''), ?)" for _ in SKIP_PART_PREFIXES]
    preds.append("length(trim(coalesce(text, ''))) >= ?")
    query = (
        "SELECT * FROM read_parquet(?, filename=true, file_row_number=true) "  # noqa: S608  # constant preds + bound params
        f"WHERE {' AND '.join(preds)}"
    )
    con = _read_connection()
    try:
        cur = con.execute(
            query,
            [[str(f) for f in files], *SKIP_PART_PREFIXES, MIN_TEXT_LEN],
        )
        cols = [d[0] for d in cur.description]
        for values in cur.fetchall():
            r = dict(zip(cols, values, strict=True))
            rel = by_path.get(r.get("filename"))
            if rel is None:
                continue
            row = _convo_row(r, rel, harnesses[rel])
            if row is not None:
                rows_by_rel[rel].append(row)
    finally:
        con.close()
    return {rel: (hashes[rel], rows_by_rel[rel]) for rel in rels}


def _stored_hashes(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    try:
        return dict(
            con.execute("SELECT key, value FROM convo_meta WHERE key LIKE 'file:%'").fetchall()
        )
    except duckdb.CatalogException:
        return {}


def _strip_prefix(hashes: dict[str, str]) -> dict[str, str]:
    return {k.removeprefix("file:"): v for k, v in hashes.items()}


def _diff(current: dict[str, str], stored: dict[str, str]) -> dict[str, list[str]]:
    cur, old = set(current), set(stored)
    return {
        "new": sorted(cur - old),
        "changed": sorted(f for f in cur & old if current[f] != stored[f]),
        "deleted": sorted(old - cur),
    }


def _keys_of_file(con: duckdb.DuckDBPyConnection, rel: str) -> list[tuple[str, str]]:
    """(harness, part_id) of every indexed row from one corpus file."""
    return [
        (h, p)
        for h, p in con.execute(
            "SELECT harness, part_id FROM convo_search WHERE file_path = ?", [rel]
        ).fetchall()
    ]


def _delete_duckdb_keys(
    con: duckdb.DuckDBPyConnection, keys: list[tuple[str, str]], chunk: int = 400
) -> None:
    """Delete index rows by composite key, one OR-ed statement per chunk.

    T8: 3.6 ms/key with one statement per key; a chunked statement keeps
    the delta cheap without depending on a secondary index.
    """
    for i in range(0, len(keys), chunk):
        part = keys[i : i + chunk]
        where = " OR ".join(["(harness = ? AND part_id = ?)"] * len(part))
        con.execute(
            f"DELETE FROM convo_search WHERE {where}",  # noqa: S608  # constant template
            [v for k in part for v in k],
        )


def _indexed_state(
    con: duckdb.DuckDBPyConnection, rel: str
) -> dict[tuple[str, str], tuple[str, int, str | None]]:
    """(harness, part_id) → (snippet, text_len, content_hash) indexed for a file.

    S4 (convo_search_dead_block_compaction): ``row_no`` is deliberately NOT
    part of the fingerprint any more. Harness compactions rewrite the
    parquet with text and part_ids untouched but row_no re-shifted; under
    the old row_no-in-fingerprint rule that flagged the whole active
    session for DELETE+reinsert — measured at 694 MB of dead DuckDB
    blocks from ONE refresh (2026-11-06 23:01), because DuckDB 2.0 does
    not reclaim freed blocks at scale and the vector column rides every
    rewrite. Pointers are part-addressed now (``file:part_id``), so a
    renumber is a genuine no-op. Dropped parts still vanish via the
    ``row is None → drop_keys`` path in _rebuild_incremental_mode, and
    true content edits still match via snippet/text_len/content_hash.
    Legacy stores without the content_hash column compare (snippet,
    text_len) with hash=None on both sides — same semantics, minus the
    exact-beyond-snippet-cap detection that arrives with the column.
    """
    cols = {
        r[0]
        for r in con.execute(
            "SELECT column_name FROM duckdb_columns WHERE table_name = 'convo_search'"
        ).fetchall()
    }
    sel = "harness, part_id, snippet, text_len" + (
        ", content_hash" if "content_hash" in cols else ""
    )
    out: dict[tuple[str, str], tuple[str, int, str | None]] = {}
    for h, p, snip, tlen, *rest in con.execute(
        f"SELECT {sel} FROM convo_search WHERE file_path = ?",  # noqa: S608  # constant column list
        [rel],
    ).fetchall():
        out[(h, p)] = (snip, tlen, rest[0] if rest else None)
    return out


def _refresh_fts_index(db_path: Path) -> None:
    """Recreate the native FTS index after an in-place write window.

    DuckDB's FTS index is a one-shot structure: rows written after
    PRAGMA create_fts_index are invisible to it (no incremental
    maintenance), so any in-place window ends with drop + recreate.
    Best-effort by design: a store that cannot host the index answers
    with cosine alone until its next swap rebuild.
    """
    try:
        with io_lock(db_path, exclusive=True):
            con = connect_with_lock_retry(
                lambda: duckdb.connect(str(db_path), **ds.memory_cap_config())
            )
            try:
                _load_vss(con)  # FTS (re)build binds every index on the table
                has_index = con.execute(
                    "SELECT 1 FROM duckdb_schemas WHERE schema_name = 'fts_main_convo_search'"
                ).fetchone()
                con.execute("INSTALL fts")
                con.execute("LOAD fts")
                if has_index:
                    con.execute("PRAGMA drop_fts_index('convo_search')")
                con.execute("PRAGMA create_fts_index('convo_search', 'part_id', 'text')")
            finally:
                con.close()
    except duckdb.Error as exc:
        print(f"convo rebuild: native FTS refresh skipped ({exc})", file=sys.stderr)


def _embed(texts: list[str]) -> tuple[list[list[float]], dict, int, str]:
    """Cache-aware pool embed; degrades to pseudo vectors without the model."""
    global _pseudo_warned
    from helpers.maintenance import rebuild_common as rbc

    embed_fn, dims, model_label, _pseudo_warned = rbc.resolve_embedder(_pseudo_warned, _PSEUDO_DIMS)
    if not texts:
        return [], {"hits": 0, "misses": 0}, dims, model_label
    if dims != EMBED_DIMS:
        return (
            [embed_fn(t) for t in texts],
            {"hits": 0, "misses": len(texts)},
            dims,
            model_label,
        )
    import helpers.core.local_embedder as le

    vecs, cstats = _cached_batch(texts, model_label, le)
    return vecs, cstats, dims, model_label


def _cached_batch(texts: list[str], model_label: str, le) -> tuple[list[list[float]], dict]:
    """cached_embed_batch against the consolidated duckdb embed store.

    Embed-store fold S0: the cache is a native duckdb store opened
    directly (no sqlite sidecar); the convo rebuild conn isn't in scope
    here, so we open a dedicated cache conn for the batch.
    """
    from helpers.core.embed_cache import cached_embed_batch

    from helpers.core.vec_search import open_cache_conn

    cache_conn = open_cache_conn()
    try:
        # No automatic model-difference purge (2026-10-08): a prior-model
        # row is rollback insurance, dead-text eviction is `make embed-gc`.
        return cached_embed_batch(
            cache_conn,
            texts,
            model_label,
            le.embed_documents_parallel,
            source="convo",
        )
    finally:
        cache_conn.close()


_STAGE = "convo_stage_arrow"

# Column order must match _convo_search_ddl() exactly.
_STAGE_SCHEMA_FIELDS = (
    ("harness", "string"),
    ("session_id", "string"),
    ("part_id", "string"),
    ("file_path", "string"),
    ("row_no", "int64"),
    ("ts", "ts"),
    ("role", "string"),
    ("agent", "string"),
    ("model", "string"),
    ("part_type", "string"),
    ("text", "string"),
    ("text_len", "int64"),
    ("snippet", "string"),
    ("embedding", "listf32"),
    ("provenance", "string"),
    ("content_hash", "string"),
    ("bili_active", "bool"),
    ("bili_tier", "int64"),
)


def _bulk_insert(con: duckdb.DuckDBPyConnection, rows: list[dict], vecs: list[list[float]]) -> None:
    """INSERT the staged rows as ONE Arrow batch instead of 52k row binds.

    T6 (2026-09-27): the per-row ``executemany`` was the real cost of a
    rebuild, not the embed — the first cold run spent 45+ min AFTER its
    last vector, compute-bound at 85% CPU and 1.8 GB RSS, binding 52.7k
    rows of (text, 384 floats) one tuple at a time. Arrow hands DuckDB
    columnar buffers with no per-row Python object churn; DuckDB casts
    them to the table's types. Upsert semantics are unchanged
    (``INSERT OR REPLACE`` on the (harness, part_id) primary key).
    """
    import pyarrow as pa

    cols: dict[str, list] = {name: [] for name, _ in _STAGE_SCHEMA_FIELDS}
    for i, r in enumerate(rows):
        for name, _kind in _STAGE_SCHEMA_FIELDS:
            if name == "embedding":
                cols[name].append(vecs[i] if i < len(vecs) else None)
            else:
                cols[name].append(r.get(name))
    schema = pa.schema(
        [
            pa.field("harness", pa.string()),
            pa.field("session_id", pa.string()),
            pa.field("part_id", pa.string()),
            pa.field("file_path", pa.string()),
            pa.field("row_no", pa.int64()),
            pa.field("ts", pa.timestamp("us")),
            pa.field("role", pa.string()),
            pa.field("agent", pa.string()),
            pa.field("model", pa.string()),
            pa.field("part_type", pa.string()),
            pa.field("text", pa.string()),
            pa.field("text_len", pa.int64()),
            pa.field("snippet", pa.string()),
            # f32 == the table's FLOAT and the cache's packing, so this is a
            # reinterpretation, not a lossy conversion
            pa.field("embedding", pa.list_(pa.float32())),
            # corpus `source`: `opencode:live`, `opencode-snap:<ts>`, or
            # `orphan:<harness>` for a session the harness no longer has. Named
            # `provenance` here because `source` collides with the parquet
            # reader's own vocabulary and the index is queried by humans.
            pa.field("provenance", pa.string()),
            # S4: sha256(full text) — the change-fingerprint identity column
            pa.field("content_hash", pa.string()),
            # bili lifecycle projection (S3): NULL for every row that carries no
            # compression-summary metadata, so the filter can distinguish
            # "unspecified" from "superseded" without a sentinel. Column order
            # MUST match the DDL / _STAGE_SCHEMA_FIELDS (positional insert).
            pa.field("bili_active", pa.bool_()),
            pa.field("bili_tier", pa.int64()),
        ]
    )
    table = pa.Table.from_pydict(
        {name: cols[name] for name, _ in _STAGE_SCHEMA_FIELDS}, schema=schema
    )
    con.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
    con.register(_STAGE, table)
    try:
        # sized target (swap-built FLOAT[N]): cast the Arrow list explicitly
        # so a wrong-dim vector fails loudly here instead of silently
        # binding; the size is read from the TARGET table's declared column
        # so legacy unsized stores keep taking any length unchanged
        row = con.execute(
            "SELECT data_type FROM duckdb_columns "
            "WHERE table_name = 'convo_search' AND column_name = 'embedding'"
        ).fetchone()
        if row is None:  # no embedding column: legacy/pre-stage store, no cast
            emb_sql = "embedding"
        else:
            size = row[0].removeprefix("FLOAT[").removesuffix("]")
            emb_sql = f"CAST(embedding AS FLOAT[{size}])" if size.isdigit() else "embedding"
        # S3: the text column only exists in swap-built stores; an
        # in-place window against a pre-S3 store must not reference it
        # (the column arrives at that store's next swap rebuild).
        present = {
            r[0]
            for r in con.execute(
                "SELECT column_name FROM duckdb_columns WHERE table_name = 'convo_search'"
            ).fetchall()
        }
        col_sql = ", ".join(
            emb_sql if n == "embedding" else n for n, _ in _STAGE_SCHEMA_FIELDS if n in present
        )
        con.execute(
            f"INSERT OR REPLACE INTO convo_search "  # noqa: S608  # constant table names
            f"SELECT {col_sql} FROM {_STAGE}"
        )
    finally:
        con.unregister(_STAGE)


class _Phases:
    """Cumulative phase timer. Every rebuild reports where its seconds
    went, because the defects that cost the most here (T6's 45-min
    row-by-row insert, T8's 137 s per-key FTS delete) were invisible in
    a single total."""

    def __init__(self) -> None:
        import time
        from datetime import datetime

        self._t0 = time.perf_counter()
        self._born = datetime.now()
        self.marks: list[tuple[str, float]] = []
        self._walls: list = []

    def mark(self, name: str) -> None:
        import time
        from datetime import datetime

        from helpers.maintenance.maint_timing import current as _active_timer

        at = time.perf_counter() - self._t0
        now = datetime.now()
        prev_at = self.marks[-1][1] if self.marks else 0.0
        prev_wall = self._walls[-1] if self._walls else self._born
        self.marks.append((name, at))
        self._walls.append(now)
        timer = _active_timer()
        if timer is not None:
            timer.record_phase(name, prev_wall, now, elapsed_s=round(at - prev_at, 3))

    def as_dict(self) -> dict[str, float]:
        out: dict[str, float] = {}
        prev = 0.0
        for name, at in self.marks:
            out[name] = round(at - prev, 2)
            prev = at
        return out


def _rebuild_check_mode(db_path: Path, files: list[Path], timer: _Phases) -> dict:
    """Check mode: report corpus-vs-index drift without writing."""
    current = {str(f.relative_to(REPO)): _file_hash(f) for f in files}
    if not db_path.exists():
        diff = {"new": sorted(current), "changed": [], "deleted": []}
    else:
        con = open_read_only(db_path)  # S2/S3: queue + retry, never race the writer
        try:
            diff = _diff(current, _strip_prefix(_stored_hashes(con)))
        finally:
            con.close()
    stale = {
        "stale_new": diff["new"],
        "stale_changed": diff["changed"],
        "stale_deleted": diff["deleted"],
    }
    timer.mark("check")
    return {
        "indexed": 0,
        "mode": "check",
        "index_stale": bool(diff["new"] or diff["changed"] or diff["deleted"]),
        "timings": timer.as_dict(),
        **stale,
    }


def _rebuild_full_mode(
    con, files: list[Path], stored: dict
) -> tuple[list[dict], dict, list[tuple[str, str]], dict]:
    """Full rebuild mode: read all files, diff, and prepare rows."""
    target = _read_files(files)
    current = {rel: h for rel, (h, _rows) in target.items()}
    diff = _diff(current, stored)
    # Wholesale delete is deliberate (T8 lesson, converse of the delta path):
    # a full rebuild clears the index instead of reconciling row-by-row
    # against it (the native FTS refresh right after rebuilds from it).
    con.execute("DELETE FROM convo_search")
    con.execute("DELETE FROM convo_meta")
    drop_keys: list[tuple[str, str]] = []
    keep = [r for _h, rr in target.values() for r in rr]
    return keep, current, drop_keys, diff


def _rebuild_incremental_mode(
    con, files: list[Path], stored: dict
) -> tuple[list[dict], dict, list[tuple[str, str]], dict]:
    """Incremental rebuild mode: delta-only processing.

    Delta-only is the T8b fix, not a style choice: re-inserting unchanged
    rows costs ~11 s of FTS re-tokenization per run for text that never
    changed. Harness parts are append-only and part_ids are stable across
    harness compactions — the parquet rewrite renumbers rows but keeps
    text and part_ids (S4): the fingerprint below is row_no-free, so a
    compaction is a zero-write no-op and only appends, drops and true
    content edits write. Pointers are part-addressed (convo_query), so
    the stale row_no that a no-op leaves behind is harmless metadata.
    """
    current = {str(f.relative_to(REPO)): _file_hash(f) for f in files}
    diff = _diff(current, stored)
    wanted = set(diff["new"]) | set(diff["changed"])
    target = _read_files([f for f in files if str(f.relative_to(REPO)) in wanted])
    drop_keys: list[tuple[str, str]] = []
    keep: list[dict] = []
    for rel in sorted(diff["deleted"]):
        con.execute("DELETE FROM convo_search WHERE file_path = ?", [rel])
    for rel, (_h, file_rows) in target.items():
        if rel not in stored:
            keep.extend(file_rows)
            continue
        seen = _indexed_state(con, rel)
        new_keys = {(r["harness"], r["part_id"]): r for r in file_rows}
        rewritten: set[tuple[str, str]] = set()
        for key, was in seen.items():
            row = new_keys.get(key)
            if row is None:
                drop_keys.append(key)
            elif was != (row["snippet"], row["text_len"], row.get("content_hash")):
                drop_keys.append(key)
                rewritten.add(key)
        keep.extend(r for key, r in new_keys.items() if key not in seen or key in rewritten)
    return keep, current, drop_keys, diff


def _rebuild_embed_and_persist(
    con,
    rows: list[dict],
    drop_keys: list[tuple[str, str]],
    current: dict,
    incremental: bool,
    timer: _Phases,
) -> tuple[dict, str, int]:
    """Embed rows and persist to DuckDB, return (cstats, model_label, dims).

    Retained as the single-write-window variant used by tests; the CLI
    rebuild() uses the three-window flow (contention-window
    minimization S3) that keeps the embed phase OUTSIDE any lock.
    """
    vecs, cstats, dims, model_label = _embed([r["snippet"] for r in rows])
    timer.mark("embed")
    if drop_keys:
        _delete_duckdb_keys(con, drop_keys)
    timer.mark("duckdb_delete")
    if rows:
        _bulk_insert(con, rows, vecs)
    timer.mark("duckdb_insert")
    con.executemany(
        "INSERT OR REPLACE INTO convo_meta VALUES (?, ?)",
        [(f"file:{rel}", h) for rel, h in current.items()]
        + [("embed_model", model_label), ("embed_dims", str(dims)), ("key_schema", "content_v1")],
    )
    return cstats, model_label, dims


COMPACT_GUARD = "Table swap in progress — do not interrupt"


def compact_via_copy(db_path: Path) -> dict:
    """Compact a store by copying it table-by-table into a fresh file.

    This is a COMPACTION, not a rebuild: no corpus read, no embedding, no
    FTS recreate, no HNSW. The corpus is untouched and the store's rows
    are already correct — only the dead blocks are wrong.

    Why COPY and not a swap rebuild (measured 2026-11-09):

    - `COPY FROM DATABASE` carries every table INCLUDING the native FTS
      schema (fts_main_convo_search.dict/docs/fields/stats/stopwords/
      terms) and its persisted match_bm25 macro, so lexical recall
      survives with no 34 s recreate. Row-count parity is exact on
      convo_search / convo_meta / harvest_meta / part_index.
    - It carries a persisted HNSW index TOO — and copying that blob is
      what made the naive recipe cost 158 s. So the index is dropped
      FIRST, which is cheap (0.8 s, and CHECKPOINT then returns the
      freed blocks), and the COPY drops to 14 s. Compaction after HNSW
      retirement therefore costs ~15 s instead of the old 1596 s
      `--swap` rebuild (of which hnsw_build was 1638 s and fts_build 29 s).

    Lock contract: the source is attached READ-ONLY, so concurrent
    convo_query readers keep opening it (shared file lock) for the whole
    copy; a WRITER would get DuckDB's Conflicting lock and fail fast,
    which is the desired outcome during a compaction window. The
    exclusive `io.lock` is taken only around `os.replace`.
    """
    ds.assert_not_served(db_path)  # os.replace would swap the inode under a live server
    from helpers.maintenance.duckdb_block_anatomy import anatomy

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    timer = _Phases()

    tmp = db_path.with_name(f"{db_path.name}.copy-{os.getpid()}.tmp")
    tmp_wal = tmp.with_name(tmp.name + ".wal")

    before_rows: dict[str, int] = {}
    before_bytes = db_path.stat().st_size if db_path.exists() else 0
    print(COMPACT_GUARD, file=sys.stderr, flush=True)
    try:
        tmp.unlink(missing_ok=True)
        tmp_wal.unlink(missing_ok=True)

        # Drop the ANN index before copying. COPY FROM DATABASE carries the
        # index WITH its blob, and copying ~370 MB of graph is what cost
        # 158 s vs 14 s without it (probed 2026-11-09). This has to run on a
        # write connection, i.e. before the read-only attach below — and it
        # is the ONLY write this function performs on the live store, so it
        # takes the exclusive io.lock (queues flock-compliant readers for the
        # ~2 s it needs; the rest of the copy runs lock-free on a READ_ONLY
        # attach). This is the window the guard above names.
        with io_lock(db_path, exclusive=True):
            dropped = _drop_ann_indexes(db_path)
        timer.mark("drop_index")
        if dropped:
            print(
                f"  dropped {', '.join(dropped)} "
                "(COPY FROM DATABASE would carry its blob — 158 s vs 14 s)",
                file=sys.stderr,
                flush=True,
            )

        work = duckdb.connect(":memory:", **ds.memory_cap_config())
        try:
            work.execute("INSTALL fts")
            work.execute("LOAD fts")
            work.execute(f"ATTACH '{db_path}' AS src (READ_ONLY)")
            for table in _COMPACT_TABLES:
                try:
                    res = work.execute(
                        f"SELECT COUNT(*) FROM src.{table}"  # noqa: S608  # fixed constant table list
                    ).fetchone()
                    before_rows[table] = res[0] if res else 0
                except duckdb.CatalogException:
                    before_rows[table] = 0
            timer.mark("probe")

            work.execute(f"ATTACH '{tmp}' AS dst")
            try:
                work.execute("COPY FROM DATABASE src TO dst")
                work.execute("CHECKPOINT dst")
                timer.mark("copy")
                after_rows = {}
                for table in _COMPACT_TABLES:
                    try:
                        res = work.execute(
                            f"SELECT COUNT(*) FROM dst.{table}"  # noqa: S608  # fixed constant table list
                        ).fetchone()
                        after_rows[table] = res[0] if res else 0
                    except duckdb.CatalogException:
                        after_rows[table] = 0
            finally:
                work.execute("DETACH dst")
        finally:
            work.close()
        timer.mark("verify")

        # Measure the temp file on a connection of its OWN. anatomy_from_con
        # closes whatever connection it is handed (its docstring claims
        # otherwise, but its `finally: con.close()` does not), so calling it
        # on `work` above killed that connection and broke the DETACH after it.
        post_anatomy = anatomy(tmp)

        # Parity gate: a torn copy must fail loudly, never be swapped in.
        if after_rows != before_rows:
            raise RuntimeError(f"compact copy row-count mismatch: {after_rows} != {before_rows}")
        if tmp_wal.exists():
            raise RuntimeError(f"compact temp not cleanly closed: {tmp_wal} still exists")

        print(COMPACT_GUARD, file=sys.stderr, flush=True)
        with io_lock(db_path, exclusive=True):
            os.replace(tmp, db_path)
        timer.mark("swap")
    finally:
        tmp.unlink(missing_ok=True)
        tmp_wal.unlink(missing_ok=True)

    after_bytes = db_path.stat().st_size
    timings = timer.as_dict()
    timings["total"] = round(sum(timings.values()), 2)
    return {
        "indexed": after_rows.get("convo_search", 0),
        "mode": "compact",
        "timings": timings,
        "total": after_rows.get("convo_search", 0),
        "bytes_before": before_bytes,
        "bytes_after": after_bytes,
        "post_dead_pct": post_anatomy.get("dead_pct"),
        "index_stale": False,
        "stale_new": [],
        "stale_changed": [],
        "stale_deleted": [],
    }


def _drop_ann_indexes(db_path: Path) -> list[str]:
    """DROP every ANN index on convo_search; return the names dropped.

    A pre-2026-11-09 store carries the persisted HNSW index from the
    `--swap` era. Two reasons to drop it here rather than leave it:

    1. COPY FROM DATABASE copies the index AND its blob, which makes the
       compaction 11x slower (158 s vs 14 s measured 2026-11-09).
    2. The read path no longer consults it (convo_query._cos_hits is an
       exact numpy scan), so every byte it spends is waste.

    `LOAD vss` is required to bind an HNSW index at all; a store with no
    index never reaches the DROP. Idempotent and best-effort: a store from
    the post-retirement era has nothing to drop.
    """
    con = connect_with_lock_retry(
        lambda: duckdb.connect(str(db_path), **ds.memory_cap_config()),
        delays=_EXTENDED_RETRY_DELAYS_S,
    )
    try:
        rows = con.execute(
            "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'convo_search'"
        ).fetchall()
        names = [r[0] for r in rows]
        if not names:
            return []
        con.execute("INSTALL vss")
        con.execute("LOAD vss")
        for name in names:
            con.execute(f'DROP INDEX IF EXISTS "{name}"')  # noqa: S608  # catalog-sourced, quoted
        con.execute("CHECKPOINT")
        return names
    finally:
        con.close()


def _ensure_provenance_backfill(db_path: Path, files: list[Path]) -> None:
    """Backfill the provenance column right after the migration added it.

    The column was just added, so every EXISTING row reads '' instead of
    its corpus source. An incremental run would only re-read changed
    files and leave the rest permanently empty — a silent under-fill that
    looks exactly like "this session has no provenance".

    Backfill it from the parquet instead of forcing a full rebuild: one
    UPDATE per file (the index is keyed by file_path, one parquet per
    session) costs seconds, where a full re-embed of ~200k rows is a
    45-minute job that would change nothing but the vector column.
    """
    if not _provenance_migration(db_path):
        return
    n_files, n_rows = _backfill_provenance(db_path, files)
    print(
        f"provenance: column added — backfilled {n_rows} row(s) from {n_files} parquet file(s)",
        file=sys.stderr,
    )


def _ensure_bili_backfill(db_path: Path, files: list[Path]) -> None:
    """Backfill `bili_active`/`bili_tier` right after the migration added them.

    Identical reasoning to `_ensure_provenance_backfill`: an incremental run
    re-reads only changed files, so every other row would keep NULL forever —
    which the CLI reports as "unspecified" rather than "not bili".
    """
    if not _bili_column_migration(db_path):
        return
    n_files, n_rows = _backfill_bili(db_path, files)
    print(
        f"bili: columns added — backfilled {n_rows} row(s) from {n_files} parquet file(s)",
        file=sys.stderr,
    )


def _apply_write_window(
    db_path: Path,
    stored: dict[str, str],
    drop_keys: list[tuple[str, str]],
    rows: list[dict],
    vecs: list[list[float]],
) -> tuple[int, bool]:
    """Write window 3: TOCTOU re-verify, then delete + bulk insert.

    Returns ``(total_rows, changed)`` — ``changed=True`` means the stored-hash
    fingerprint moved mid-embed (a concurrent rebuild applied a diff inside
    our embed gap); nothing was written on this attempt and the caller must
    redo from the read window (the fresh diff comes back empty for an
    identical corpus, making the redo a clean no-op).
    """
    with io_lock(db_path, exclusive=True):
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(db_path), **ds.memory_cap_config())
        )
        try:
            _load_vss(con)
            if _strip_prefix(_stored_hashes(con)) != stored:
                print(
                    f"convo rebuild: hash state changed mid-embed ({db_path}); re-reading the diff",
                    file=sys.stderr,
                )
                return 0, True
            if drop_keys:
                _delete_duckdb_keys(con, drop_keys)
            if rows:
                _bulk_insert(con, rows, vecs)
            total_row = con.execute("SELECT COUNT(*) FROM convo_search").fetchone()
            return (total_row[0] if total_row else 0), False
        finally:
            # DuckDB closes BEFORE the flock releases — a queued
            # reader's post-flock open is then collision-free.
            con.close()


def rebuild(  # noqa: C901  # incremental/full/check windows + embed/meta/matrix phases
    db_path: Path, write: bool = True, incremental: bool = False, compact: bool = False
) -> dict:
    """The S2 core. ``--check`` (write=False) never resolves the embedder.

    Contention-window minimization S3 — three intent-scoped windows with
    the embed phase OUTSIDE any lock:

    1. read window (io.lock EX, seconds): DDL + stored hashes + diff;
    2. embed (NO convo-db connection — its cache writes land on the
       shared embed_store.db, which must never nest inside this db's
       window);
    3. write window (io.lock EX, seconds): TOCTOU re-verify of the
       stored hashes, then delete + bulk insert; close;
    4. native-FTS refresh (drop + recreate, its own io.lock window),
       THEN a tiny meta window (meta is written only after the refresh
       succeeded — the old one-window failure ordering preserved: a
       failed refresh leaves meta stale and the next run redoes).
    """
    if write:
        ds.assert_not_served(db_path)  # in-place write windows: forbidden against a served store
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    timer = _Phases()

    files = _corpus_files()
    if not write:
        return _rebuild_check_mode(db_path, files, timer)
    if compact:
        return compact_via_copy(db_path)

    _ensure_provenance_backfill(db_path, files)
    _ensure_bili_backfill(db_path, files)

    rows: list[dict] = []
    vecs: list[list[float]] = []
    stored: dict[str, str] = {}
    keep: list[dict] = []
    current: dict[str, str] = {}
    drop_keys: list[tuple[str, str]] = []
    diff: dict[str, list[str]] = {}
    cstats: dict = {}
    model_label = ""
    dims = 0
    total = 0
    for _attempt in (1, 2):
        # -- 1. read window ------------------------------------------------
        with io_lock(db_path, exclusive=True):
            con = connect_with_lock_retry(
                lambda: duckdb.connect(str(db_path), **ds.memory_cap_config())
            )
            try:
                _load_vss(con)  # the mode diff below can DELETE from convo_search
                con.execute(_convo_search_ddl(None))
                con.execute(CONVO_META_DDL)
                stored = _strip_prefix(_stored_hashes(con))
                if incremental:
                    keep, current, drop_keys, diff = _rebuild_incremental_mode(con, files, stored)
                else:
                    keep, current, drop_keys, diff = _rebuild_full_mode(con, files, stored)
            finally:
                con.close()
        timer.mark("hash+read")

        # -- 2. embed, lockless (its cache lives in the shared embed_store) -
        rows = keep
        vecs, cstats, dims, model_label = _embed([r["snippet"] for r in rows])
        timer.mark("embed")

        # -- 3. write window (TOCTOU re-verify BEFORE any write) -----------
        total, changed = _apply_write_window(db_path, stored, drop_keys, rows, vecs)
        if changed:
            continue
        timer.mark("duckdb_write")
        break
    else:
        raise RuntimeError(
            f"convo rebuild lost the interleave race twice on {db_path}; "
            "rerun when concurrent rebuild traffic settles"
        )

    # -- 4. FTS refresh + sync: independent of any convo-db window ------
    # S4: the native-FTS refresh is a full drop+recreate re-tokenization
    # (~34 s over all 27M terms rows) that strands its own dead blocks —
    # pointless when this run wrote nothing (a renumber-only no-op or a
    # quiet gate). full mode always refreshes (it just wiped the store).
    if rows or drop_keys or not incremental:
        _refresh_fts_index(db_path)
    timer.mark("fts_refresh")

    # -- meta window: only after the FTS refresh succeeded (ordering kept) -
    with io_lock(db_path, exclusive=True):
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(db_path), **ds.memory_cap_config())
        )
        try:
            meta_rows = [(f"file:{rel}", h) for rel, h in current.items()] + [
                ("embed_model", model_label),
                ("embed_dims", str(dims)),
                ("key_schema", "content_v1"),
            ]
            # Measured embed rate, read back by harvest_conversations' APPLY
            # table to translate its new-parts count into an embed-time
            # estimate. Only real cache-miss embeds carry timing — the pseudo
            # and dims-mismatch paths return no "timing" key at all.
            cb_s = (cstats.get("timing") or {}).get("miss_embed_callback_seconds")
            if cstats.get("misses") and cb_s:
                meta_rows.append(("embed_s_per_row", str(round(cb_s / cstats["misses"], 4))))
            con.executemany(
                "INSERT OR REPLACE INTO convo_meta VALUES (?, ?)",
                meta_rows,
            )
        finally:
            con.close()
    timer.mark("meta")

    timings = timer.as_dict()
    timings["total"] = round(sum(timings.values()), 2)
    result = {
        "indexed": len(rows),
        "mode": "incremental" if incremental else "full",
        "timings": timings,
        "total": total,
        "embedded": cstats["misses"],
        "embed_cache_hits": cstats["hits"],
        "embed_cache_misses": cstats["misses"],
        "index_stale": False,
        "stale_new": diff["new"],
        "stale_changed": diff["changed"],
        "stale_deleted": diff["deleted"],
    }
    # Persisted matrix for the one-shot mmap KNN lane (convo_matrix.*). Built
    # from the freshly written store; safe to delete, rebuilt on next run.
    try:
        from helpers.core import convo_matrix as _cm

        _cm.refresh_convo_matrix(db_path, model_label=model_label, dims=dims)
    except Exception:  # noqa: BLE001, S110  # matrix refresh must not fail the rebuild
        pass
    if "timing" in cstats:
        result["embed_cache_timing"] = cstats["timing"]
    return result


def summary(stats: dict) -> str:
    if stats.get("mode") == "check":
        return (
            f"convo_search check: {len(stats.get('stale_new', []))} new, "
            f"{len(stats.get('stale_changed', []))} changed, "
            f"{len(stats.get('stale_deleted', []))} deleted"
        )
    t = stats.get("timings") or {}
    phase = " ".join(f"{k}={v}s" for k, v in t.items() if k != "total")
    text = (
        f"convo_search: {stats.get('indexed', 0)} parts indexed "
        f"({stats.get('mode')}, total {stats.get('total', 0)})"
        + (f"\n  phases: {phase}" if phase else "")
    )
    cache_timing = stats.get("embed_cache_timing")
    if cache_timing:
        text += (
            f"\n  embed cache timing: backend={cache_timing['backend']} "
            f"lookup={cache_timing['cache_lookup_seconds']}s "
            f"miss-embed-callback={cache_timing['miss_embed_callback_seconds']}s"
        )
    return text


def main(argv: list[str] | None = None) -> int:
    from helpers.maintenance import rebuild_common as rbc

    spec = rbc.RebuildCliSpec(
        description=__doc__.splitlines()[0],
        default_db=str(REPO / "memory/convo_search.duckdb"),
        db_help="convo_search duckdb path",
        check_help="report corpus-vs-index drift, exit 1, no writes",
        incremental_help="reprocess only new/changed corpus files",
        compact_help=(
            "compact the store in place: COPY FROM DATABASE into a pid-tagged "
            "temp, then os.replace (no corpus read, no re-embed; ~15 s at "
            "204k rows). Prints a do-not-interrupt guard."
        ),
        rebuild_fn=rebuild,
        summary=summary,
        migrated_msg="",
        # The duckdb convo lane has no stamp_table (no shared-store guard),
        # but it still rides the *-fresh loop, which forwards ARGS verbatim
        # to every rebuilder. allow_stale_noop keeps --allow-stale accepted
        # (and ignored) so `make convo-fresh APPLY=1 ARGS=--allow-stale`
        # does not crash — same precedent as rebuild_git_search.
        allow_stale_noop=True,
    )
    return rbc.run_rebuild_cli(argv, spec)


if __name__ == "__main__":
    sys.exit(main())
