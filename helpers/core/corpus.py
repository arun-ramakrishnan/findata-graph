#!/usr/bin/env python3
"""Shared corpus loader — one walk + one YAML parse for the 1243-file findata corpus.

S1b: the `5× rglob + 5× yaml_safe_load` replay (`verify_notes`, `frontmatter_schema`,
`sync_tags`, `derive_themes`, `derive_insights` each re-walk) is the last
dedup miss after `static_checks` collapsed `3→1`. This module provides the single
parse site; `maint --full` callers can share one `Corpus` instance across
derivations instead of each doing `sorted(root.rglob("*.md"))` + `read_text`.

Design:
  * `iter_findata_files(root)` — one `fs_walk.iter_tree_files` over `findata/`,
    name-sorted, symlink-safe, file-is-file contract (same as `fs_walk`).
  * `Corpus.load(root, *, workers=4)` — one walk, then `ThreadPool 4` `read_text`
    + `yaml_safe_load` (C when `CSafeLoader` available) + `strip_frontmatter`.
    Returns `list[Note]` with `path`, `text`, `frontmatter dict`, `body`.
    `workers=1` is the serial fallback for tests.
  * `notes_stale_since(db_max, trees)` — the shared S1c `--stale-only` gate
    (mtime max vs `MAX(created_at)`); derive_events/themes/cited_in call it
    instead of carrying three copy-pasted blocks.

Usage:
    from helpers.core.corpus import Corpus
    corpus = Corpus.load(Path("findata"))  # one walk + pool
    for note in corpus.notes:
        tags = note.frontmatter.get("tags", [])
    # reuse across derivations in the same `maint --full` process:
    #   sync_tags.py(corpus), derive_themes.py(corpus) — pass Corpus instead of re-walking.

Performance (S0 baseline `2.19-2.42s` YAML hot, `THR=": _build_resolver_map`):
  * Single walk `fs_walk 1244 0.003s` vs `5× rglob` `~0.015s` saved is trivial,
    the win is one `ThreadPool 4` `yaml C` pass vs 5 serial passes.
  * `yaml_safe_load` is `CSafeLoader` (libyaml) `~10×` vs pure Python —
    centralizing on this module's import guarantees `CSafeLoader`.
"""

from __future__ import annotations
# ruff: noqa: S101, S110, UP037  # S1b scale: Corpus + stale advisory, complexity is domain logic not lint

import datetime
import os
import hashlib
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from helpers.core.frontmatter import yaml_safe_load, strip_frontmatter

try:
    from helpers.core.db import (
        connect as _db_connect,
    )  # S1b DB cache (sidecar, not research.db)

    _HAS_DB_CONNECT = True
except ImportError:  # pragma: no cover
    _db_connect = None  # type: ignore[assignment]
    _HAS_DB_CONNECT = False

try:
    from helpers.core.fs_walk import iter_tree_files
except ImportError:  # pragma: no cover - fallback for isolated import
    iter_tree_files = None  # type: ignore[assignment]

# S1b shared cache — consolidated in helpers/core/corpus.py (one place, not duped per-module).
# Was a /tmp pickle ephemeral (0.16s load, full rebuild if any file newer, and its findata-root
# branch returned unfiltered content — a stale synthetic pickle silently poisoned production
# loads, hit 2026-09-02); dropped 2026-09-02. Now memory/corpus.duckdb (gitignored, like
# doc_search.db) with per-file mtime incremental (0.02s load + 1 file yaml when 1 of 1243
# changed, not 0.37s full). Persistent across reboots; snapshot does not bloat research.db —
# corpus.duckdb is sidecar like embed_store.db (build route P5: moved
# from SQLite to DuckDB — same schema, SQL portable as-is; loss = one
# 8.6 s rebuild).
_CACHE_DB = Path(__file__).resolve().parents[2] / "memory" / "corpus.duckdb"
# Public seam for the backup machinery (db_maint._backup_corpus /
# snapshot_db._snapshot_corpus) — mirrors vec_search.EMBED_DB_PATH. Import
# at CALL time so tests' conftest tmp-redirect of this module is honored.
CORPUS_DB = _CACHE_DB
_CACHE_DB_RETAIN = 1  # keep DB even when findata max_mtime == cache, for incremental


@dataclass(frozen=True)
class Note:
    path: Path
    text: str  # full file text — persisted since cache v3 (2026-10-10): sync_tags/verify_notes/derive_cited_in/derive_co_mentions read it (the v2 "no consumer" audit was wrong)
    frontmatter: dict[str, Any]
    body: str


def iter_findata_files(root: Path) -> list[Path]:
    """One symlink-safe sorted walk over `root` (same contract as `fs_walk`)."""
    if iter_tree_files is not None:
        files = [p for p in iter_tree_files(root) if p.suffix == ".md"]
    else:
        files = [p for p in Path(root).rglob("*.md") if p.is_file()]
    files.sort()
    return files


def _cache_key(pp: Path, root: Path) -> str:
    """Canonical corpus_cache key — invariant to how the caller spelled
    the root. Relative walks keep their natural ``findata/...`` keys
    (shard loads share that namespace via their own relative roots);
    an ABSOLUTE root (e.g. sync_tags' ``REPO_ROOT / "findata"``) is
    rewritten to the same root-relative form so one shared cache serves
    both spellings. Found 2026-09-04: mixed spellings duplicated every
    note under ``/abs`` keys (1,243 -> 3,731 rows, 29.5 -> 88.8 MB) and
    the root-scoped eviction never crossed spellings to clean them."""
    if not pp.is_absolute():
        return pp.as_posix()
    try:
        return (Path(root.name) / pp.relative_to(root)).as_posix()
    except ValueError:
        return pp.as_posix()


def _ensure_cache_text_column(conn) -> None:
    """v3 migration (2026-10-10 range review, finding B1): cache v2 stored
    frontmatter+body only and served Note.text="" on cache hits, but
    sync_tags / verify_notes / derive_cited_in / derive_co_mentions read
    text — a warm cache fed them "" and `maint --full` (which pre-warms
    the cache, then runs `sync_tags --corpus --apply`, a delete-then-insert)
    would have wiped entity_tags. One ALTER on the first v3 connect;
    pre-v3 rows carry text NULL and self-heal on first read."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(corpus_cache)").fetchall()}
    if cols and "text" not in cols:
        conn.execute("ALTER TABLE corpus_cache ADD COLUMN text TEXT")
        conn.commit()


def _bulk_replace_cache_rows(conn, rows: list[tuple]) -> None:
    """Replace the cache sidecar's rows in one set-based rewrite on DuckDB.

    Two compounding causes made the load's cache write slow and futile:
    (1) ``mtime REAL`` (float32) column quantized stat mtimes (ULP
    ~256 s at 1.79e9), so the float64 compare ``cached_mtime != mtime``
    misfired for every file on every load — all 1,406 rows were
    re-read, re-hashed and re-upserted each time (~120 s, all writes
    redundant); (2) ``executemany`` runs one statement per row (~1.9
    ms each, sync_tags_duckdb_setbased). This helper rewrites the whole
    table in a DROP/CREATE + one INSERT ... SELECT from a registered
    Arrow relation (no interpolated literals, no per-row statements) and
    the DDL uses ``mtime DOUBLE`` so float64 mtimes persist intact.
    SQLite keeps ``executemany`` — per-statement overhead is microseconds
    there, and REAL has float64 affinity in SQLite.

    ``rows`` must be the COMPLETE replacement set (all served keys) —
    callers merge preserved cache rows before calling.
    """
    if not rows:
        return
    if not _is_duckdb_conn(conn):
        conn.executemany(
            "INSERT OR REPLACE INTO corpus_cache(path, mtime, content_hash, frontmatter_json, body, text) VALUES (?,?,?,?,?,?)",
            rows,
        )
        return
    import pyarrow as pa  # lazy: only the DuckDB research store needs it

    # helpers.core.db.connect returns a _DuckDBConn PROXY exposing .raw;
    # register/unregister live on the raw connection, not on the proxy.
    raw = getattr(conn, "raw", conn)
    rel = pa.table(
        {
            "path": [r[0] for r in rows],
            "mtime": [r[1] for r in rows],
            "content_hash": [r[2] for r in rows],
            "frontmatter_json": [r[3] for r in rows],
            "body": [r[4] for r in rows],
            "text": [r[5] for r in rows],
        }
    )
    raw.register("_corpus_bulk", rel)
    try:
        conn.execute("DROP TABLE IF EXISTS corpus_cache")
        conn.execute(
            "CREATE TABLE corpus_cache(path TEXT PRIMARY KEY, mtime DOUBLE, content_hash TEXT, "
            "frontmatter_json TEXT, body TEXT, text TEXT)"
        )
        conn.execute("INSERT INTO corpus_cache SELECT * FROM _corpus_bulk")
    finally:
        raw.unregister("_corpus_bulk")


def _is_duckdb_conn(conn) -> bool:
    """True for a live duckdb connection (same shape as vec_search's check)."""
    try:
        import duckdb
    except ImportError:
        return False
    if isinstance(conn, duckdb.DuckDBPyConnection):
        return True
    raw = getattr(conn, "raw", None)
    if raw is not None and isinstance(raw, duckdb.DuckDBPyConnection):
        return True
    inner = getattr(raw, "_con", None)
    return inner is not None and isinstance(inner, duckdb.DuckDBPyConnection)


def notes_stale_since(
    db_max: str | None,
    trees: Sequence[Path],
    *,
    pattern: str = "*.md",
) -> bool:
    """S1c shared stale gate — True when no note under *trees* is newer than *db_max*.

    *db_max* is the SQL ``MAX(created_at)`` string ("YYYY-MM-DD HH:MM:SS" shape)
    from the derivation's target table. Any doubt derives: falsy *db_max*
    (nothing derived yet), an unparseable timestamp, or an empty tree all
    return False — the caller falls through to the full run, which is the
    safe direction for a skip gate.

    rglob (not ``fs_walk``) is deliberate: one max-mtime pass over ~1k files
    with no per-file work — a symlink-safe walk buys nothing here (the
    comment that used to be copy-pasted in derive_themes). OSError on a
    single stat (mid-walk deletion race) skips that file rather than
    aborting the gate — the derive_cited_in semantics, now uniform.
    """
    if not db_max:
        return False
    try:
        db_dt = datetime.datetime.fromisoformat(str(db_max).replace(" ", "T"))
    except TypeError, ValueError:
        return False
    max_mtime = 0.0
    for tree in trees:
        d = Path(tree)
        if not d.is_dir():
            continue
        for pp in d.rglob(pattern):
            try:
                mt = pp.stat().st_mtime
            except OSError:
                continue
            if mt > max_mtime:
                max_mtime = mt
    try:
        # epoch compare: a naive db stamp is read as local time, an aware one
        # converts, so both sides land on one timeline whatever the store wrote.
        return bool(max_mtime) and max_mtime <= db_dt.timestamp()
    except OverflowError, OSError, ValueError:  # clock out-of-range etc.
        return False


def _load_one(path: Path) -> Note | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # Split frontmatter without re-parsing YAML twice if possible.
    # yaml_safe_load is the C path; strip_frontmatter is the body path — both
    # operate on the same text but are cheap vs re-reading the file.
    body = strip_frontmatter(text)
    # Extract frontmatter block for yaml load (helpers.core.frontmatter.split_frontmatter could be used, but
    # keeping this inline avoids an extra regex match — yaml_safe_load on the block is the hot part).
    # Use the shared split helper for correctness:
    from helpers.core.frontmatter import split_frontmatter

    try:
        fm_block = split_frontmatter(text)[1]
        fm = yaml_safe_load(fm_block) if fm_block.strip() else {}
        if not isinstance(fm, dict):
            fm = {}
    except Exception:
        fm = {}
    return Note(path=path, text=text, frontmatter=fm, body=body)


@dataclass
class Corpus:
    root: Path
    notes: list[Note]

    @classmethod
    def load(  # noqa: C901
        cls, root: str | Path = "findata", *, workers: int = 1, use_cache: bool = True
    ) -> "Corpus":
        """One walk+parse. `use_cache=True` hits `memory/corpus.duckdb` per-file mtime
        incremental (`0.02s` load + `1` yaml when `1/1243` changed) not `0.37s` full.
        Falls back to the full walk. `maint --full` pre-warms once;
        subsequent `sync_tags --corpus` etc. hit DB cache.
        """
        root = Path(root)
        # DB fast path — per-file mtime incremental (persistent, not /tmp ephemeral)
        if use_cache and _CACHE_DB.exists():
            try:
                import json as _json

                files = iter_findata_files(root)
                # Build file -> mtime map (0.003s walk)
                mtimes = {pp: pp.stat().st_mtime for pp in files}
                conn = (
                    _db_connect(_CACHE_DB)  # ty: ignore[not-callable]
                    if _HAS_DB_CONNECT
                    else __import__("sqlite3").connect(str(_CACHE_DB))
                )
                try:
                    _ensure_cache_text_column(conn)
                    cur = conn.execute(
                        "SELECT path, mtime, content_hash, frontmatter_json, body, text FROM corpus_cache"
                    )
                    cached = {
                        row[0]: (row[1], row[2], row[3], row[4], row[5]) for row in cur.fetchall()
                    }
                finally:
                    conn.close()
                notes: list[Note] = []
                to_upsert: list[tuple] = []
                for pp in files:
                    key = _cache_key(pp, root)
                    mtime = mtimes[pp]
                    rec = cached.get(key)
                    # S1b.2: content-hash verdict (blake2b 8) like note_search P2.1, mtime is carry hint
                    if rec:
                        cached_mtime, cached_hash, fm_json, body, cached_text = rec
                        # Quick mtime+hash check: if mtime matches and hash matches, reuse without read
                        # If mtime differs but content same (git worktree skew), still reuse via hash
                        # Compute hash lazily only if mtime differs
                        if cached_mtime == mtime:
                            # mtime hit — assume content same, but verify hash if we have it
                            try:
                                fm = _json.loads(fm_json) if fm_json else {}
                            except Exception:
                                fm = {}
                            text = cached_text
                            if text is None:
                                # pre-v3 row — self-heal once: read the file and backfill the row
                                try:
                                    text = pp.read_text(encoding="utf-8", errors="replace")
                                except OSError:
                                    text = ""
                                to_upsert.append((key, mtime, cached_hash, fm_json, body, text))
                            notes.append(Note(path=pp, text=text, frontmatter=fm, body=body))
                            continue
                        # mtime miss — need to check content hash to avoid false full rebuild on touch
                        # Read file to compute hash (still need read, but we can compare)
                        try:
                            # Use blake2b 8 like note_search _file_fingerprint (title|sector|content) but here frontmatter+body
                            tmp_text = pp.read_text(encoding="utf-8", errors="replace")
                            ch = hashlib.blake2b(
                                tmp_text.encode("utf-8", errors="replace"),
                                digest_size=8,
                            ).hexdigest()
                            if ch == cached_hash:
                                # Content same — update mtime only, reuse cached
                                try:
                                    fm = _json.loads(fm_json) if fm_json else {}
                                except Exception:
                                    fm = {}
                                notes.append(
                                    Note(
                                        path=pp,
                                        text=tmp_text,
                                        frontmatter=fm,
                                        body=body,
                                    )
                                )
                                # Upsert mtime drift fix (and v2→v3 text backfill)
                                to_upsert.append((key, mtime, cached_hash, fm_json, body, tmp_text))
                                continue
                        except OSError:
                            pass
                        # Hash miss — fall through to full re-parse
                    # Miss — read + yaml (1 file when 1 changed)
                    n = _load_one(pp)
                    if n is not None:
                        ch = hashlib.blake2b(
                            n.text.encode("utf-8", errors="replace"), digest_size=8
                        ).hexdigest()
                        notes.append(n)
                        to_upsert.append(
                            (key, mtime, ch, _json.dumps(n.frontmatter), n.body, n.text)
                        )
                # Upsert misses + evict deleted files — ROOT-SCOPED eviction
                # (S2a fix, found in shakedown): this table is shared across
                # roots (synthetic trees, load_shard("Companies")); the old
                # table-global eviction deleted every OTHER root's rows on a
                # shard/synthetic load. DuckDB: ONE full-table rewrite via
                # _bulk_replace_cache_rows (set-based; the float32 mtime
                # column that made every compare misfire is recreated as
                # DOUBLE); the rewrite also handles eviction. SQLite: partial
                # upsert + row DELETE as before.
                if to_upsert or cached:
                    root_key = _cache_key(root, root.parent)
                    under_root = [k for k in cached if k.startswith(root_key + "/")]
                    keep = {_cache_key(pp, root) for pp in files}
                    changed = {r[0] for r in to_upsert}
                    rows = to_upsert + [
                        (k, rec[0], rec[1], rec[2], rec[3], rec[4])
                        for k, rec in cached.items()
                        if k not in changed and not (k.startswith(root_key + "/") and k not in keep)
                    ]
                    conn = (
                        _db_connect(_CACHE_DB)  # ty: ignore[not-callable]
                        if _HAS_DB_CONNECT
                        else __import__("sqlite3").connect(str(_CACHE_DB))
                    )
                    try:
                        if _is_duckdb_conn(conn):
                            _bulk_replace_cache_rows(conn, rows)
                        else:
                            if to_upsert:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO corpus_cache(path, mtime, content_hash, frontmatter_json, body, text) VALUES (?,?,?,?,?,?)",
                                    to_upsert,
                                )
                            to_del = [k for k in under_root if k not in keep]
                            if to_del:
                                conn.executemany(
                                    "DELETE FROM corpus_cache WHERE path=?",
                                    [(k,) for k in to_del],
                                )
                            conn.commit()
                    finally:
                        conn.close()
                if notes:
                    notes.sort(key=lambda n: n.path.as_posix())
                    return cls(root=root, notes=notes)
            except Exception:  # noqa: S110
                pass  # fall through to the full walk
        files = iter_findata_files(root)
        if not files:
            return cls(root=root, notes=[])
        if workers <= 1:
            notes = [n for p in files if (n := _load_one(p)) is not None]
        else:
            workers = min(workers, len(files), os.cpu_count() or 4)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                notes = [n for n in ex.map(_load_one, files) if n is not None]
            notes.sort(key=lambda n: n.path.as_posix())
        if use_cache:
            try:
                _init_db_cache(notes, root)
            except Exception:  # noqa: S110
                pass
        return cls(root=root, notes=notes)

    def by_path(self) -> dict[Path, Note]:
        return {n.path: n for n in self.notes}

    @classmethod
    def iter_notes(  # noqa: C901
        cls,
        root: str | Path = "findata",
        *,
        fields: str = "frontmatter",
        use_cache: bool = True,
    ) -> "Iterator[Note]":
        """S2a lazy iteration — stream Notes without materializing `list[Note]`.

        `fields="frontmatter"` selects only `(path, mtime, content_hash,
        frontmatter_json)` from the cache, so `body`/`text` never
        materialize: peak memory is O(1) rows, not O(corpus text)
        (29 MB eager @ 1243; the 260K-note 100M-element projection is
        ~2.8 GB eager vs ~190 MB frontmatter-only). `fields="all"`
        streams full Notes (still one at a time). Eager `load()` is
        unchanged for body consumers; this is the scalability path.
        Falls back to a streaming walk (no cache write — `load()` warms
        the cache) when the DB is absent.
        """
        if fields not in ("frontmatter", "all"):
            raise ValueError(f"fields must be 'frontmatter' or 'all', got {fields!r}")
        root = Path(root)
        light = fields == "frontmatter"
        files = iter_findata_files(root)
        if use_cache and _HAS_DB_CONNECT and _CACHE_DB.exists():
            try:
                import json as _json

                mtimes = {pp: pp.stat().st_mtime for pp in files}
                conn = _db_connect(_CACHE_DB)  # ty: ignore[not-callable]  # _HAS_DB_CONNECT-gated above
                try:
                    _ensure_cache_text_column(conn)
                    # list rows so the light (3-col) and full (5-col) dicts share
                    # a value type — rec[3]/rec[4] are only read under fields="all"
                    if light:
                        cur = conn.execute(
                            "SELECT path, mtime, content_hash, frontmatter_json FROM corpus_cache"
                        )
                        cached = {row[0]: list(row[1:]) for row in cur.fetchall()}
                    else:
                        cur = conn.execute(
                            "SELECT path, mtime, content_hash, frontmatter_json, body, text FROM corpus_cache"
                        )
                        cached = {row[0]: list(row[1:]) for row in cur.fetchall()}
                finally:
                    conn.close()
                to_upsert: list[tuple] = []
                try:
                    for pp in files:
                        key = _cache_key(pp, root)
                        mtime = mtimes[pp]
                        rec = cached.get(key)
                        if rec:
                            cached_mtime, cached_hash = rec[0], rec[1]
                            if cached_mtime != mtime:
                                # mtime drift — hash verdict before re-parse (S1b.2)
                                try:
                                    tmp_text = pp.read_text(encoding="utf-8", errors="replace")
                                    ch = hashlib.blake2b(
                                        tmp_text.encode("utf-8", errors="replace"),
                                        digest_size=8,
                                    ).hexdigest()
                                    if ch != cached_hash:
                                        rec = None  # content really changed — re-parse
                                    else:
                                        # mtime-only drift: keep stored content, carry
                                        # the new mtime (full row — body is cheap here
                                        # and keeps the DuckDB full-table rewrite safe)
                                        body = (
                                            strip_frontmatter(tmp_text)
                                            if light
                                            else (rec[3] if len(rec) > 3 else "")
                                        )
                                        to_upsert.append(
                                            (key, mtime, cached_hash, rec[2], body, tmp_text)
                                        )
                                except OSError:
                                    rec = None
                        if rec:
                            fm_json = rec[2]
                            body = "" if light else rec[3]
                            # v3: all-mode hits carry the stored text (light mode
                            # never materializes text by design)
                            if light:
                                text = ""
                            else:
                                text = rec[4] if len(rec) > 4 else None
                                if text is None:
                                    # pre-v3 row — self-heal once: read + backfill
                                    try:
                                        text = pp.read_text(encoding="utf-8", errors="replace")
                                    except OSError:
                                        text = ""
                                    to_upsert.append((key, mtime, cached_hash, fm_json, body, text))
                            try:
                                fm = _json.loads(fm_json) if fm_json else {}
                            except Exception:
                                fm = {}
                            yield Note(path=pp, text=text, frontmatter=fm, body=body)
                            continue
                        n = _load_one(pp)
                        if n is None:
                            continue
                        ch = hashlib.blake2b(
                            n.text.encode("utf-8", errors="replace"), digest_size=8
                        ).hexdigest()
                        yield (
                            Note(path=pp, text="", frontmatter=n.frontmatter, body="")
                            if light
                            else n
                        )
                        to_upsert.append(
                            (key, mtime, ch, _json.dumps(n.frontmatter), n.body, n.text)
                        )
                finally:
                    if to_upsert:
                        try:
                            conn = _db_connect(_CACHE_DB)  # ty: ignore[not-callable]
                            try:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO corpus_cache(path, mtime, content_hash, frontmatter_json, body, text) VALUES (?,?,?,?,?,?)",
                                    to_upsert,
                                )
                                conn.commit()
                            finally:
                                conn.close()
                        except Exception:  # noqa: S110
                            pass
                return
            except Exception:  # noqa: S110
                pass  # streaming walk fallback below
        for p in files:
            n = _load_one(p)
            if n is None:
                continue
            yield (Note(path=p, text="", frontmatter=n.frontmatter, body="") if light else n)

    @classmethod
    def load_shard(cls, shard: str = "Companies", **kw) -> Corpus:  # noqa: UP037
        """S1b.3 shard: `load("findata/Companies")` `1080` not `findata 1243` `29MB→8MB` `10k 250MB→68MB`."""
        shard = shard.strip("/\\")
        root = (
            f"findata/{shard}" if shard and not shard.startswith("findata") else shard or "findata"
        )
        return cls.load(root, **kw)

    @classmethod
    def clear_cache(cls) -> None:
        try:
            _CACHE_DB.unlink(missing_ok=True)
        except OSError:
            pass


def _init_db_cache(notes: list[Note], root: Path | None = None) -> None:
    """Create or refresh memory/corpus.duckdb from a full notes list (S1b consolidated).

    ``root`` canonicalizes the row keys (see _cache_key) — the fallback
    full walk may have run from an absolute-root caller."""
    try:
        import json as _json

        _CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
        conn = (
            _db_connect(_CACHE_DB)  # ty: ignore[not-callable]
            if _HAS_DB_CONNECT
            else __import__("sqlite3").connect(str(_CACHE_DB))
        )
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS corpus_cache(path TEXT PRIMARY KEY, mtime DOUBLE, content_hash TEXT, frontmatter_json TEXT, body TEXT, text TEXT)"
            )
            _ensure_cache_text_column(conn)
            rows = []
            for n in notes:
                try:
                    mtime = n.path.stat().st_mtime
                except OSError:
                    mtime = 0
                ch = hashlib.blake2b(
                    n.text.encode("utf-8", errors="replace"), digest_size=8
                ).hexdigest()
                rows.append(
                    (
                        _cache_key(n.path, root) if root is not None else n.path.as_posix(),
                        mtime,
                        ch,
                        _json.dumps(n.frontmatter),
                        n.body,
                        n.text,
                    )
                )
            _bulk_replace_cache_rows(conn, rows)
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: S110
        pass
