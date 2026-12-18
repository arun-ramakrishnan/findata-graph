#!/usr/bin/env python3
"""
Rebuild the `doc_search` FTS5 index over the repo's own doc/ corpus.

The doc/ tree is the repo's institutional memory — architecture.md,
graph_design.md, the archived proposals, the completed.md run log, the
procedures, and the gitignored doc/local/ assessments. The #107 doc
browser (app.py /api/docs*) reads it from the filesystem with a naive
substring scan: no stemming, no ranking model, no semantics, and no way
for an agent session to query it without the Flask app running. This
script gives the corpus the same content-addressable treatment the notes
vault has (proposal: doc/improvements/archive/tooling/doc_search_embeddings.md):

- FTS5 BM25 over section-level chunks (one row per `##` section, plus the
  preamble as its own row) — whole-doc embeddings would truncate at the
  embedder's 512-token context and render everything past the first few
  KB of the 166 KB run log invisible to the vector leg.
- Per-row JSON embedding (local bge-small when available, deterministic
  pseudo fallback — same resolution as rebuild_note_search) for hybrid
  RRF ranking, reusing the shared (sha256(text), model) sidecar cache.

RESIDENCE — own sidecar DB, never research.db: doc/local/ is private
("never for git") and the published form of the database is the
git-tracked snapshots/parquet/ export. Keeping the index (which stores
doc/local/ PLAINTEXT in the FTS content column) inside research.db
would make its privacy manifest-dependent — one future export-allowlist
edit away from leaking. memory/doc_search.duckdb is gitignored via memory/,
never snapshotted, never attached to DuckDB, never touched by db_maint:
locality is structural. Deleting it costs one warm rebuild. No
bump_generation either — nothing downstream derives from this table.

Usage:
    python3 helpers/maintenance/rebuild_doc_search.py            # rebuild, exit 0
    python3 helpers/maintenance/rebuild_doc_search.py --db PATH  # alternate sidecar
    python3 helpers/maintenance/rebuild_doc_search.py --check    # freshness report
    python3 helpers/maintenance/rebuild_doc_search.py --incremental

--check writes no doc_search rows AND does not embed: the freshness
verdict is a content-hash compare (per file) that never reads the
embedding column, and a cold sidecar would turn a check into a full
embedding pass. It reports an exact (hash-level) freshness verdict:
FRESH, or the changed/new/deleted breakdown plus the refresh command,
exiting 1 on drift (the house --check gate doctrine — enforced by the
rebuild_doc_search entry in make perf / tests/run_perf_benchmarks.py,
which fails on drift or missing sidecar). The applying rebuild (the real
run) warms the shared embedding cache. Unlike rebuild_note_search
there is no "DB not found" error: the sidecar is created on first run
(that is its job).

Exit codes: 0 success/fresh, 1 fatal error OR --check detected drift.
"""

import hashlib
import re
import sqlite3
import os
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

# Repo root: helpers/maintenance/rebuild_doc_search.py -> parents[2]. Must be
# on sys.path BEFORE the `from helpers.core.embed_cache import ...` below so
# the script works as a subprocess (make maint-full) the same way it works
# under pytest. (Mirrors the rebuild_note_search.py bootstrap.)
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.embed_cache import CachedEmbed  # noqa: E402
from helpers.core import gemma_embedder  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402  (engine dispatch: raw conn OR _DuckDBConn proxy)
from helpers.core.vec_codec import load_vec, pack_f32  # noqa: E402
from helpers.core.fs_walk import iter_tree_files  # noqa: E402
from helpers.maintenance import rebuild_common as rbc  # noqa: E402
import duckdb  # noqa: E402  (used by the DuckDB-native sidecar path, S1)

# Module-level and monkeypatchable (the VAULT_ROOT lesson: import-bound root
# constants silently point tests at the live vault — tests MUST retarget both).
DOC_ROOT = _REPO_ROOT / "doc"
# duckdb_sidecar_fold S1 default: the DuckDB-native store. The legacy FTS5
# sidecar (doc_search.db) stays openable via --db for rollback; tests pin
# both paths (tests/test_doc_query_duckdb.py, tests/test_rebuild_doc_search.py).
DOC_DB = _REPO_ROOT / "memory" / "doc_search.duckdb"
DOC_DUCKDB_DB = _REPO_ROOT / "memory" / "doc_search.duckdb"

DOC_EXTS = {".md", ".txt"}

# FTS5 DDL, mirroring note_search's shape (title/sector -> title/section_title;
# UNINDEXED file_path + anchor are deep-link handles, never tokenized).
# FTS5 can't ALTER TABLE ADD COLUMN, so a schema change requires DROP +
# recreate (see _migrate_schema).
DOC_SEARCH_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS doc_search USING fts5("
    "title, "  # 0  file-level title (#107 _doc_title derivation)
    "section_title, "  # 1  '## ' header text of this chunk ('' = preamble)
    "file_path UNINDEXED, "  # 2  doc/-relative POSIX path
    "anchor UNINDEXED, "  # 3  1-based line number of the section header
    "content, "  # 4  full section body (header line included)
    "embedding UNINDEXED, "  # 5  JSON vector for hybrid ranking; not tokenized
    "meta, "  # 6  frontmatter title/status/area, no key prefixes (S7)
    "links, "  # 7  outgoing md links + ref lines, cap 900 (S7)
    "trail, "  # 8  first h1 (S7)
    "tokenize = 'porter unicode61'"
    ")"
)
_DOC_SEARCH_COLUMNS = {
    "title",
    "section_title",
    "file_path",
    "anchor",
    "content",
    "embedding",
    "meta",
    "links",
    "trail",
}

# Per-file fingerprint for the incremental mode (P2.1 analogue). Docs have no
# DB-side inputs (unlike note entity docs), so the raw file text IS the change
# key — blake2b(text) is the identity of record; mtime is only the carry
# fast-path hint (ignored by the freshness verdict: git worktrees/checkouts
# skew mtimes on identical content while the index DBs are shared).
DOC_SEARCH_META_DDL = (
    "CREATE TABLE IF NOT EXISTS doc_search_meta ("
    " file_path TEXT PRIMARY KEY,"
    " mtime REAL NOT NULL,"
    " content_hash TEXT NOT NULL"
    ")"
)

# Model stamp home (the db_meta.note_embed_model analogue, but inside the
# sidecar — research.db must stay untouched). --check never writes it: the
# stamp must describe the table's CONTENT.
DOC_SEARCH_INFO_DDL = (
    "CREATE TABLE IF NOT EXISTS doc_search_info ( key TEXT PRIMARY KEY, value TEXT NOT NULL)"
)

# How much of each chunk's body feeds the embedder. bge-small truncates at
# ~512 tokens (~2K chars) anyway; 4K keeps a little headroom for the
# title/section prefix without paying JSON-serialization weight per row.
_EMBED_BODY_CAP = 4000

# Doc-leg embedder selector (doc_search_gemma_adoption S1, #363 shape):
# adoption default resolves the EmbeddingGemma-2 sidecar whenever it is
# available; DOC_EMBEDDER=granite forces the legacy shared path (the
# rollback/diagnostic escape — it must never write a gemma-stamped index,
# guard_gemma_stamp refuses that at the write path).
DOC_EMBEDDER_ENV = "DOC_EMBEDDER"

_H2 = "## "


def connect_doc_db(db_path: Path | str | None = None, *, read_only: bool = False):
    """Open (creating if needed) the doc_search sidecar.

    Path suffix decides the engine: ``.duckdb`` → a DuckDB-native store
    (duckdb_sidecar_fold S1 — native FTS + inline embeddings); anything
    else → the house SQLite connection helper (standard pragmas: Row
    factory, WAL, busy_timeout — so concurrent app.py readers never
    collide with a maint rebuild).

    ``read_only=True`` is for the query/serve paths (doc_query CLI, app
    handler): it never creates the index and never takes a write lock —
    hermeticity tier A (2026-11-29): a search must not open the live
    index write-capable. The caller guards existence (app.py checks
    ``DOC_DB.exists()``; run_query_cli checks when
    ``connect_read_only`` is set). A live rebuild (read-write holder)
    blocks a read-only DuckDB open by config — callers degrade (the app
    falls back to the filesystem scan) rather than queue behind it.
    """
    path = Path(db_path) if db_path is not None else DOC_DB
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".duckdb":
        from helpers.core.duckdb_shared import memory_cap_config
        from helpers.misc.duckdb_lock import (
            _EXTENDED_RETRY_DELAYS_S,
            connect_with_lock_retry,
        )

        # Queue behind a live holder (rebuild/apply in flight) instead of
        # asserting — query CLIs share this opener with the rebuild paths.
        return connect_with_lock_retry(
            lambda: duckdb.connect(str(path), read_only=read_only, **memory_cap_config()),
            delays=_EXTENDED_RETRY_DELAYS_S,
        )
    from helpers.core.db import connect as _db_connect

    return _db_connect(path, read_only=read_only)


def _iter_doc_files(root: Path | None = None):
    """Yield (repo_rooted_rel, abs_path) for every indexable doc under doc/.

    Same walk + sort contract as app.py::_iter_doc_files (#107), but the
    yielded path is REPO-ROOTED (the doc-root dir name + '/' + rel, e.g.
    ``doc/procedures/embeddings.md``): every consumer — CLI output, API
    results, eval labels — can resolve it directly from the repo root
    without knowing the corpus root convention. The root's own name is
    used so monkeypatched tmp roots in tests behave identically.

    Both #107 walkers share helpers.core.fs_walk.iter_tree_files —
    directory symlinks are followed (cycle-safe), so a worktree's
    gitignored doc/local symlink indexes identically to main's real
    directory (2026-08-30; rglob does not descend symlinked dirs, which
    made the shared index see those rows as deleted from the worktree).
    """
    root = Path(root) if root is not None else DOC_ROOT
    if not root.is_dir():
        return
    prefix = root.name
    for rel in sorted(
        p.relative_to(root).as_posix()
        for p in iter_tree_files(root)
        if p.suffix.lower() in DOC_EXTS
    ):
        yield f"{prefix}/{rel}", root / rel


def _doc_title(text: str, rel_path: str) -> str:
    """File-level title, from the file's own text (no second read).

    Mirrors app.py::_doc_title (#107): first '#' heading line; for .txt the
    first non-empty line (capped 120 chars); else the filename stem with
    underscores -> spaces.
    """
    is_txt = rel_path.lower().endswith(".txt")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
        if stripped and is_txt:
            return stripped[:120]
        if stripped:
            break
    return Path(rel_path).stem.replace("_", " ")


def _split_sections(text: str) -> list[tuple[str, int, str]]:
    """Split into (section_title, anchor_line, body) chunks on '## ' headers.

    '###' and deeper do NOT split — they belong to the parent '##' section.
    The preamble before the first header is its own chunk ('' title, anchor
    1); its body carries the H1 so the file title stays searchable. The
    header line is included in its chunk's body so FTS matches on section
    headings. Whitespace-only chunks are dropped (an empty file therefore
    yields zero rows).
    """
    chunks: list[tuple[str, int, str]] = []
    title = ""
    anchor = 1
    lines: list[str] = []

    def _flush() -> None:
        body = "\n".join(lines)
        if body.strip() or title:
            chunks.append((title, anchor, body))

    for lineno, line in enumerate(text.split("\n"), start=1):
        if line.startswith(_H2):
            _flush()
            title = line[len(_H2) :].strip()
            anchor = lineno
            lines = [line]
        else:
            lines.append(line)
    _flush()
    return chunks


# Embedding resolution: identical semantics to rebuild_note_search (index side
# embed_document / query side embed_query, pseudo fallback with a one-time
# WARNING) so `make maint-full` is green on machines without the model file
# and both legs of hybrid search always share a vector space.
_PSEUDO_DIMS = 64

# DuckDB rebuild deferred candidate #1 (duckdb_rebuild_incremental_carry,
# completed.md #528): delta-apply on a near-full corpus is slower than a
# clean full rebuild (measured 26.9 s vs 17.0 s at 100 % changed). When
# the touched-file fraction (changed + deleted) reaches this threshold,
# fold the carried files into the delta and run the full write path.
# Overridable via env for tuning; default keeps small deltas incremental.
DELTA_FULL_FALLBACK_THRESHOLD = float(os.environ.get("DOC_DELTA_FULL_FALLBACK_THRESHOLD", "0.8"))

_pseudo_warned = False


def resolve_embedder() -> tuple[Callable[[str], list[float]], int, str]:
    """Index-side embedder: (embed_fn(text) -> list[float], dims, model_label)."""
    global _pseudo_warned
    fn, dims, label, _pseudo_warned = rbc.resolve_embedder(_pseudo_warned, _PSEUDO_DIMS)
    return fn, dims, label


def resolve_doc_embedder() -> tuple[Callable[[str], list[float]], int, str, bool]:
    """(embed_fn, dims, model_label, gemma_active) for the doc surface.

    Adoption default (doc_search_gemma_adoption S1): gemma whenever the
    sidecar/model is available, granite fallback otherwise — for indexes
    NOT gemma-stamped. A gemma-stamped index REFUSES the fallback at the
    write path (helpers.core.gemma_embedder.guard_gemma_stamp, 2026-10-08:
    the silent fallback un-migrated the stamp twice live on the script
    leg); DOC_EMBEDDER overrides: `granite` forces the legacy shared path
    (the rollback escape), `gemma` forces gemma.
    """
    want = os.environ.get(DOC_EMBEDDER_ENV, "").strip().lower()
    if want == "granite":
        fn, dims, label = resolve_embedder()
        return fn, dims, label, False
    if gemma_embedder.available():
        return (
            gemma_embedder.embed_document,
            gemma_embedder.DIM,
            gemma_embedder.MODEL_LABEL,
            True,
        )
    if want == "gemma":
        print(
            "WARNING: DOC_EMBEDDER=gemma but the gemma sidecar/model is "
            "unavailable — falling back to the granite path",
            file=sys.stderr,
            flush=True,
        )
    fn, dims, label = resolve_embedder()
    return fn, dims, label, False


def query_embedder(
    model_label: str | None = None,
) -> tuple[Callable[[str], list[float]], int]:
    """Query-side counterpart for hybrid search, stamp-aware (#363 shape):
    the INDEX stamp decides, not the env — the query must live in the
    index's vector space. The gemma label serves the sidecar with
    task="search" (the exact prose contract the #386 trial scored);
    anything else keeps the granite path (legacy default). Callers
    enforce the same-model rule via stored_embed_model/stored_embed_dims.
    """
    if model_label == gemma_embedder.MODEL_LABEL:

        def _gemma_q(text: str) -> list[float]:
            return gemma_embedder.embed_query(text, task="search")

        return _gemma_q, gemma_embedder.DIM

    from helpers.core import local_embedder

    if local_embedder.available():
        return local_embedder.embed_query, local_embedder.DIM

    def _pseudo(text: str) -> list[float]:
        from helpers.graph.embeddings import _pseudo_embedding

        return _pseudo_embedding(text, _PSEUDO_DIMS)

    return _pseudo, _PSEUDO_DIMS


def stored_embed_model(conn) -> str | None:
    """Index-side model label from doc_search_info, or None when the
    sidecar predates the stamp (shared_query_vector: missing label keeps
    the dims-only back-compat check, not a hard reject)."""
    try:
        row = conn.execute("SELECT value FROM doc_search_info WHERE key = 'embed_model'").fetchone()
    except Exception:  # noqa: S110  # missing table on old sidecars -> None
        return None
    return row[0] if row else None


def stored_embed_dims(conn) -> int | None:
    """Dims of the first stored doc_search embedding, or None when empty.

    Hybrid-search gate (same contract as rebuild_note_search.stored_embed_dims):
    a mismatch between the stored vector space and the query side means every
    cosine would be zip-truncated garbage — the caller degrades to BM25-only.
    """
    try:
        row = conn.execute(
            "SELECT embedding FROM doc_search "
            "WHERE embedding IS NOT NULL AND embedding != '' LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: S110  # missing table / corrupt index -> None
        return None
    if not row or not row[0]:
        return None
    vec = load_vec(row[0])
    return len(vec) if vec else None


def _default_embed(text: str) -> list[float]:
    """Default per-chunk embedder: whatever resolve_embedder() picks."""
    fn, _dims, _label = resolve_embedder()
    return fn(text)


def _noop_embed(_text: str) -> list[float]:
    """--check stallion (mirror of rebuild_note_search): the freshness
    verdict is a content-hash compare and never reads embeddings — the
    check must not resolve the model nor run cache-hit embeddings against
    the sidecar for zero signal. Returns an empty vector so
    ``_embedding_f32`` stores None (bytes; f32 BLOB codec). Apply path uses the real embedder."""
    return []


def _doc_basis(title: str, section_title: str, content: str, *, gemma: bool) -> str:
    """Embed text for one section.

    gemma=True: the trial-pinned pure-prose recipe (#386, byte-exact —
    the form the eval scored; `title: none` when absent, mirroring the
    script leg's index half). gemma=False: the legacy newline-form
    prefix (granite era) — kept verbatim so granite rollback rebuilds
    hit the same cache keys as the rows they replace. The basis is
    applied at the index site, never inside the embedder module, so
    cache keys are exactly the embedded text (basis form + cap ride in
    the sha256; the model label rides beside it in the (hash, model)
    key).
    """
    if gemma:
        return f"title: {title or 'none'} | text: {section_title}\n{content[:_EMBED_BODY_CAP]}"
    return f"{title}\n{section_title}\n{content[:_EMBED_BODY_CAP]}"


_REF_LINE_RE = re.compile(
    r"\*\*(Follows|Follow-up|See also|See|References?|Adopted (?:in|by))\*\*"
    r"|completed\.md #\d+|see `doc/"
)
_IMG_SUFFIX_RE = re.compile(r"\.(png|jpg|jpeg|svg|gif)$", re.I)


def _file_enrichment(text: str) -> tuple[str, str, str]:
    """(meta, links, trail) enrichment columns for one file (adoption S7).

    Byte-exact port of the probe's parse_corpus per-file logic
    (bench_data/embgemma2/scripts/docs_probe_enrich.py — the harness the
    S7 numbers were measured with). meta = frontmatter title/status/area,
    no key prefixes; links = outgoing md links (skipping http/mailto/data/
    anchors/images) + reference lines (**Follows**/completed.md #N/
    see `doc/), stripped of emphasis, cap 900; trail = first h1.
    """
    lines = text.splitlines()
    fm: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if ":" in line:
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip().strip('"')
    trail = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), "")
    parts: list[str] = []
    for m in re.finditer(r"\[([^\]]+)\]\(([^)\s]+)\)", text):
        tgt = m.group(2).strip()
        if tgt.startswith(("http", "mailto:", "data:", "#")):
            continue
        if _IMG_SUFFIX_RE.search(tgt):
            continue
        parts.append(f"{m.group(1).strip()} {tgt}")
    ref_line = _REF_LINE_RE
    for ln in lines:
        if ref_line.search(ln):
            parts.append(re.sub(r"[*`]", "", ln).strip())
    meta = " ".join(fm.get(k, "") for k in ("title", "status", "area")).strip()
    links = " ".join(parts)[:900]
    return meta, links, trail


def _embedding_f32(
    embed_fn, title: str, section_title: str, content: str, *, gemma: bool = False
) -> bytes | None:
    """Embed one chunk and serialize to f32 bytes, or None on failure.

    Text basis via _doc_basis (gemma selects the trial-pinned recipe).
    """
    try:
        vec = embed_fn(_doc_basis(title, section_title, content, gemma=gemma))
    except Exception:  # noqa: S110  # best-effort; missing rows stay searchable
        return None
    if not vec:
        return None
    return pack_f32(vec)


def _text_hash(abs_path: Path) -> str | None:
    """blake2b of the file text — the same digest _file_rows keys (None on
    read error, mirroring _file_rows' absent-file contract)."""
    try:
        text = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return hashlib.blake2b(text.encode("utf-8", errors="replace"), digest_size=8).hexdigest()


def _file_rows(
    abs_path: Path,
    rel: str,
    embed_fn,
    *,
    gemma: bool = False,
    prev_rows: list[tuple] | None = None,
) -> tuple[list[tuple], str | None, int]:
    """Read one doc file into its FTS row tuples + its raw-text fingerprint.

    Returns (rows, content_hash, sections_carried); (rows=[], hash=None, 0)
    on read error — the caller treats unreadable files as absent (mirrors
    rebuild_note_search).

    ``prev_rows`` (S2, doc_leg_embed_cache_persistence): the file's stored
    rows from the previous generation. Sections whose ``_doc_basis`` is
    byte-identical reuse the stored embedding bytes verbatim, skipping the
    embed call, while title/anchor/meta/links/trail are rebuilt fresh —
    anchors are line numbers, so a shifted section must not reuse its old
    ROW, only its old VECTOR. Callers must pass prev_rows only when the
    embedding model is unchanged: the basis is model-agnostic, the stored
    vectors are not.
    """
    try:
        text = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], None, 0
    title = _doc_title(text, rel)
    meta, links, trail = _file_enrichment(text)
    carry: dict[str, bytes] = {}
    if prev_rows:
        for pr in prev_rows:
            if pr[5]:
                carry[_doc_basis(pr[0], pr[1], pr[4], gemma=gemma)] = pr[5]
    rows = []
    carried = 0
    for section_title, anchor, body in _split_sections(text):
        emb = carry.get(_doc_basis(title, section_title, body, gemma=gemma))
        if emb is not None:
            carried += 1
        else:
            emb = _embedding_f32(embed_fn, title, section_title, body, gemma=gemma)
        rows.append(
            (
                title,
                section_title,
                rel,
                anchor,
                body,
                emb,
                meta,
                links,
                trail,
            )
        )
    # Raw text IS the change key for this corpus (no DB-side inputs).
    chash = hashlib.blake2b(text.encode("utf-8", errors="replace"), digest_size=8).hexdigest()
    return rows, chash, carried


def _stamp_model(conn: sqlite3.Connection, model_label: str, dims: int) -> None:
    """Record the embedding model + dims in doc_search_info (apply path only)."""
    conn.execute(DOC_SEARCH_INFO_DDL)
    conn.executemany(
        "INSERT OR REPLACE INTO doc_search_info (key, value) VALUES (?, ?)",
        [("embed_model", model_label), ("embed_dims", str(dims))],
    )


def _migrate_schema(conn: sqlite3.Connection) -> bool:
    """Drop a stale doc_search so the new DDL applies (FTS5 can't ALTER TABLE
    ADD COLUMN; the full rebuild repopulates anyway). True if dropped."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='doc_search'"
    ).fetchone()
    if not row:
        return False
    if all(col in row[0] for col in _DOC_SEARCH_COLUMNS):
        return False
    conn.execute("DROP TABLE doc_search")
    return True


def rebuild(
    db_path: Path | None = None,
    write: bool = True,
    incremental: bool = False,
    embed_fn=None,
    root: Path | None = None,
) -> dict:
    """Rebuild the doc_search index. Returns a stats dict.

    Engine dispatch (duckdb_sidecar_fold S1): a ``.duckdb`` target uses
    the native-FTS path (``rebuild_duckdb``; incremental carry by
    default, ``--full`` forces the replacement rebuild — same CLI
    contract as the sqlite path below).
    """
    db_path = Path(db_path) if db_path is not None else DOC_DB
    if db_path.suffix.lower() == ".duckdb":
        return rebuild_duckdb(
            db_path, write=write, embed_fn=embed_fn, root=root, incremental=incremental
        )
    return _rebuild_sqlite(
        db_path, write=write, incremental=incremental, embed_fn=embed_fn, root=root
    )


def _rebuild_sqlite(  # noqa: C901
    db_path: Path,
    write: bool = True,
    incremental: bool = False,
    embed_fn=None,
    root: Path | None = None,
) -> dict:
    """Rebuild the doc_search FTS index. Returns a stats dict."""
    from datetime import datetime

    from helpers.maintenance.maint_timing import current as _mt_timer

    db_path = Path(db_path) if db_path is not None else DOC_DB
    conn = connect_doc_db(db_path)
    stats: dict = {}
    _mt = _mt_timer()  # None outside a CLI run (tests): all timing below is a no-op
    try:
        migrated = _migrate_schema(conn)
        conn.execute(DOC_SEARCH_DDL)
        conn.execute(DOC_SEARCH_META_DDL)
        conn.execute(DOC_SEARCH_INFO_DDL)
        # Resolve the embedder once; internally-resolved embedders get the
        # shared Q3 sidecar cache (attached as <sidecar>_vec.db — a separate
        # cache file from the notes one, which is free: the corpora share no
        # text). Injected test embed_fn stay raw; pseudo hashes are never
        # cached (caching a hash would only bloat the sidecar).
        embed_dims = _PSEUDO_DIMS
        model_label: str | None = None
        gemma_active = False
        if embed_fn is None:
            if write:
                embed_fn, embed_dims, model_label, gemma_active = resolve_doc_embedder()
                stats["embed_model"] = model_label
                # Top-level demotion guard (helpers.core.gemma_embedder,
                # 2026-10-08, script-leg incidents): a gemma-stamped index
                # is never silently re-embedded by the fallback model —
                # that un-migrates the stamp. DOC_EMBEDDER=granite is the
                # explicit escape.
                gemma_embedder.guard_gemma_stamp(
                    stored_embed_model(conn),
                    model_label,
                    os.environ.get(DOC_EMBEDDER_ENV),
                )
                if model_label != f"dry-run-v{_PSEUDO_DIMS}":
                    # No automatic model-difference purge (2026-10-08): a
                    # prior-model row is rollback insurance, dead-text
                    # eviction is `make embed-gc`.
                    embed_fn = CachedEmbed(embed_fn, model_label, conn, source="doc")
                    embed_fn.preload()
            else:
                # --check: verdict is content-hash only — skip model
                # resolution + sidecar cache lookups (mirror of the
                # rebuild_note_search change).
                embed_fn = _noop_embed

        # Incremental preload: meta fingerprints + stored rows (file-granular —
        # a file owns N section rows, carried verbatim on an mtime match).
        existing: dict[str, tuple[float, str]] = {}
        reuse: dict[str, list[tuple]] | None = None
        carried: set[str] = set()
        if incremental:
            existing = {
                r[0]: (r[1], r[2])
                for r in conn.execute("SELECT file_path, mtime, content_hash FROM doc_search_meta")
            }
            reuse = {}
            by_file: dict[str, list[tuple]] = {}
            for r in conn.execute(
                "SELECT title, section_title, file_path, anchor, content, embedding, "
                "meta, links, trail FROM doc_search"
            ):
                by_file.setdefault(r[2], []).append(tuple(r))
            for fp, rows in by_file.items():
                prev = existing.get(fp)
                if prev is not None:
                    reuse[fp] = rows

        _walk_started = datetime.now()
        rows_by_file: dict[str, list[tuple]] = {}
        hash_by_file: dict[str, str] = {}
        # S2 gate: stored embeddings may only be carried when the model is
        # unchanged — _doc_basis is model-agnostic, the stored vectors are
        # not (a stamp-flipped rollback rebuild must re-embed everything).
        model_stable = bool(model_label) and model_label == stored_embed_model(conn)
        sections_carried = 0
        for rel, abs_path in _iter_doc_files(root):
            if reuse is not None and rel in reuse:
                try:
                    mtime = abs_path.stat().st_mtime
                except OSError:
                    mtime = None
                if mtime is not None and mtime == existing[rel][0]:
                    # Stored rows are correct by construction for unchanged
                    # content — no read, no chunk, no embed, no re-hash.
                    rows_by_file[rel] = reuse[rel]
                    carried.add(rel)
                    continue
                if (
                    mtime is not None
                    and existing[rel][1]
                    and (_text_hash(abs_path) == existing[rel][1])
                ):
                    # mtime drifted but the content hash matches (git
                    # worktree/checkout, touch, shared index DBs): the hash
                    # is the identity of record — carry the stored rows,
                    # skip chunk+embed.
                    rows_by_file[rel] = reuse[rel]
                    carried.add(rel)
                    continue
            rows, chash, carried_n = _file_rows(
                abs_path,
                rel,
                embed_fn,
                gemma=gemma_active,
                prev_rows=reuse.get(rel) if (reuse and model_stable) else None,
            )
            if chash is None:
                continue
            sections_carried += carried_n
            rows_by_file[rel] = rows
            hash_by_file[rel] = chash

        if _mt:
            _mt.record_phase(
                "walk_chunk_embed",
                _walk_started,
                datetime.now(),
                extra=f"files={len(rows_by_file)}",
            )
        if isinstance(embed_fn, CachedEmbed):
            stats["embed_cache_hits"] = embed_fn.hits
            stats["embed_cache_misses"] = embed_fn.misses
            stats["embed_cache_state"] = embed_fn.status_line()
            if embed_fn.dirty:
                # Commit cache rows NOW (the --check pre-warm lesson): the
                # cache is content-addressed, so committing early is safe
                # even if the FTS write later fails.
                conn.commit()

        all_rows = [r for rows in rows_by_file.values() for r in rows]
        stats["total_files"] = len(rows_by_file)
        stats["total_rows"] = len(all_rows)
        stats["sections_carried"] = sections_carried
        stats["embedded"] = sum(1 for r in all_rows if r[5])
        stats["migrated"] = migrated

        # Freshness verdict: exact diff of the corpus vs the STORED index.
        # Content-hash level — mtime is deliberately NOT part of the
        # comparison (it is only the carry fast path above): shared index
        # DBs across git worktrees/checkouts see mtime skew on identical
        # content, and mtime-first verdicts flagged whole corpora STALE
        # (2026-08-30). Always computed — cheap — so stats carry it;
        # --check prints it and main() turns drift into exit 1 (the house
        # --check gate doctrine).
        stored_meta = existing or {
            r[0]: (r[1], r[2])
            for r in conn.execute("SELECT file_path, mtime, content_hash FROM doc_search_meta")
        }
        on_disk = set(rows_by_file)
        stale_new = sorted(fp for fp in on_disk if fp not in stored_meta)
        stale_deleted = sorted(fp for fp in stored_meta if fp not in on_disk)
        stale_changed = sorted(
            fp
            for fp in on_disk
            if fp in stored_meta
            and fp not in carried  # carried = mtime/hash match = unchanged
            and stored_meta[fp][1] != hash_by_file[fp]
        )
        stats["stale_new"] = stale_new
        stats["stale_changed"] = stale_changed
        stats["stale_deleted"] = stale_deleted
        stats["index_stale"] = bool(stale_new or stale_changed or stale_deleted)

        if not write:
            print(
                f"(--check mode: would index {stats['total_files']} files / "
                f"{stats['total_rows']} section rows)",
                file=sys.stderr,
            )
            _print_staleness(stats)
            return stats

        # Threshold fallback (mirrors the DuckDB carry path): when the
        # delta set (changed + deleted) approaches the full corpus, a clean
        # full rebuild is cheaper than the incremental write path. Fold
        # carried files' hashes into hash_by_file so the full meta write
        # covers the whole corpus.
        _fallback_full = False
        if incremental and rows_by_file:
            _total_files = len(rows_by_file)
            _carried_count = len(carried)
            _stored = existing or {
                r[0]: (r[1], r[2])
                for r in conn.execute("SELECT file_path, mtime, content_hash FROM doc_search_meta")
            }
            _deleted_count = len([fp for fp in _stored if fp not in rows_by_file])
            _touched = _total_files - _carried_count + _deleted_count
            if _total_files > 0 and (_touched / _total_files) >= DELTA_FULL_FALLBACK_THRESHOLD:
                _fallback_full = True
        if _fallback_full:
            for _rel in list(carried):
                for _iter_rel, _iter_path in _iter_doc_files(root):
                    if _iter_rel == _rel:
                        _h = _text_hash(_iter_path)
                        if _h is not None:
                            hash_by_file[_rel] = _h
                        break

        _write_started = datetime.now()
        if not incremental or _fallback_full:
            from collections import Counter

            # Zero-churn sibling (the maint_full_zero_churn lesson): bump
            # nothing when the content multiset is unchanged. tuple() each
            # stored row — sqlite3.Row never == a plain tuple.
            stored = [
                tuple(r)
                for r in conn.execute(
                    "SELECT title, section_title, file_path, anchor, content, embedding, "
                    "meta, links, trail FROM doc_search"
                )
            ]
            content_changed = Counter(stored) != Counter(all_rows)
            with conn:
                conn.execute("DELETE FROM doc_search")
                if all_rows:
                    conn.executemany(
                        "INSERT INTO doc_search "
                        "(title, section_title, file_path, anchor, content, embedding, "
                        "meta, links, trail) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        all_rows,
                    )
                conn.execute("DELETE FROM doc_search_meta")
                conn.executemany(
                    "INSERT OR REPLACE INTO doc_search_meta (file_path, mtime, content_hash) "
                    "VALUES (?, ?, ?)",
                    [(rel, _mtime_of(root, rel), hash_by_file[rel]) for rel in rows_by_file],
                )
                if model_label is not None:
                    _stamp_model(conn, model_label, embed_dims)
            stats["indexed"] = conn.execute("SELECT COUNT(*) FROM doc_search").fetchone()[0]
            stats["mode"] = "full"
            stats["content_changed"] = content_changed
            if _mt:
                _mt.record_phase("write", _write_started, datetime.now())
            return stats

        # Incremental: diff against meta at file granularity. A file is
        # reprocessed when its content hash differs (mtime drift alone is
        # the worktree/checkout case and carries above) or it has no meta
        # yet. The hash comparison also covers zero-row files (e.g. empty
        # placeholders), which have no stored rows to carry and would
        # otherwise re-upsert every cycle.
        seen = set(rows_by_file)
        to_delete = [fp for fp in existing if fp not in seen]
        to_upsert = []
        for rel, rows in rows_by_file.items():
            if rel in carried:
                continue
            prev = existing.get(rel)
            if prev is not None and prev[1] == hash_by_file[rel]:
                continue
            to_upsert.append(rel)
        with conn:
            for fp in to_delete:
                conn.execute("DELETE FROM doc_search WHERE file_path = ?", (fp,))
                conn.execute("DELETE FROM doc_search_meta WHERE file_path = ?", (fp,))
            for rel in to_upsert:
                conn.execute("DELETE FROM doc_search WHERE file_path = ?", (rel,))
                if rows_by_file[rel]:
                    conn.executemany(
                        "INSERT INTO doc_search "
                        "(title, section_title, file_path, anchor, content, embedding, "
                        "meta, links, trail) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows_by_file[rel],
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO doc_search_meta (file_path, mtime, content_hash) "
                    "VALUES (?, ?, ?)",
                    (rel, _mtime_of(root, rel), hash_by_file[rel]),
                )
            # Mtime heal (mtime_gate S2): hash-equal files whose disk mtime
            # drifted from the stored row (cross-tree apply, checkout) are
            # content-identical — the writer just proved that via carry or
            # hash-equal skip — so converge the meta row instead of leaving
            # the skew for the reader's mtime fast path to re-flag forever.
            # Meta-only writes: no doc_search rewrite, no stamp/generation
            # touch (zero-churn discipline).
            healed = 0
            for rel in rows_by_file:
                if rel in to_upsert:
                    continue
                mtime = _mtime_of(root, rel)
                if mtime is not None and mtime != existing[rel][0]:
                    conn.execute(
                        "UPDATE doc_search_meta SET mtime = ? WHERE file_path = ?",
                        (mtime, rel),
                    )
                    healed += 1
            stats["mtime_healed"] = healed
            if (to_upsert or to_delete) and model_label is not None:
                _stamp_model(conn, model_label, embed_dims)
        stats["indexed"] = conn.execute("SELECT COUNT(*) FROM doc_search").fetchone()[0]
        stats["mode"] = "incremental"
        stats["upserts"] = len(to_upsert)
        stats["deletes"] = len(to_delete)
        if _mt:
            _mt.record_phase("write", _write_started, datetime.now())
        return stats
    finally:
        conn.close()


def _print_staleness(stats: dict) -> None:
    """--check verdict: FRESH, or the drift breakdown + remediation.

    Mirrors the sync_sector_wikilinks --check shape: name the drift and
    the exact refresh command so gate output is actionable on its own.
    """
    rbc.print_staleness(
        stats,
        count_key="total_files",
        unit="files",
        refresh_cmd="python3 helpers/maintenance/rebuild_doc_search.py",
    )


def _mtime_of(root: Path | None, rel: str) -> float:
    """Stat mtime for a stored (repo-rooted) path under the corpus root.

    Stored paths carry the root dir as their first segment ("doc/x.md") —
    drop it before joining, or the stat targets root/doc/x.md and every
    fingerprint lands at 0.0 (which reads as permanently stale).
    """
    base = Path(root) if root is not None else DOC_ROOT
    parts = PurePosixPath(rel).parts[1:] or (rel,)
    try:
        return base.joinpath(*parts).stat().st_mtime
    except OSError:
        return 0.0


# --- query core (shared by app.py /api/docs/search and helpers/misc/doc_query) ---

# RRF constant, identical to app.py::_hybrid_search_results.
from helpers.core.duckdb_shared import fts_query_tokens_duckdb, fts_topk  # noqa: E402  (duckdb_fts_sql_topk_regression S3; fts_query_token_parity S1)

from helpers.core.rank_fusion import rrf_two_leg  # noqa: E402  (algorithms_adoption_sweep S7)

# Diversification cap: max section-chunks per file in a result page.
_MAX_PER_FILE = 2

# Stripped from every token before quoting: '"' would close the phrase
# early; '\x00' terminates it from FTS5's C-string side ("unterminated
# string" — fuzz-found). search_docs' except-sqlite3.Error guard already
# degrades gracefully, but the generator's contract is stronger: its
# output is ALWAYS a valid MATCH expression.
_FT_TOKEN = re.compile(r'["\x00]')


def fts_match_expr(q: str) -> str:
    """Free-text query -> safe FTS5 MATCH expression.

    Each whitespace token is double-quoted (inner quotes stripped) and the
    tokens are OR-joined. Quoting keeps user/agent input like "duckpgq
    retirement (Phase E)" from being parsed as FTS5 syntax, and OR (not
    AND) matches the question-shaped queries this surface exists for —
    "why did we not adopt langgraph" must not require every stopword to
    co-occur in one chunk. BM25's idf weighting is the precision leg:
    rare tokens dominate the ranking over ubiquitous ones.
    """
    tokens = [f'"{_FT_TOKEN.sub("", t)}"' for t in q.split() if t.strip()]
    return " OR ".join(tokens)


def doc_index_ready(conn) -> bool:
    """True when the doc_search table exists (i.e. at least one rebuild ran)."""
    try:
        if is_duckdb_conn(conn):
            row = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name = 'doc_search'"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_search'"
            ).fetchone()
    except Exception:  # noqa: S110
        return False
    return row is not None


def doc_index_stale(conn, root: Path | None = None) -> bool:
    """True when doc/ differs from doc_search_meta.

    The read-path gate for /api/docs/search: a stale index degrades to the
    #107 filesystem scan instead of serving outdated rankings. ~53 stats —
    cheap enough to run per request. Any error counts as stale (safe side).

    Verdict mirrors the writer's freshness doctrine (2026-08-30): content
    decides, mtime is only the fast path — mtime mismatch means *suspect*,
    not stale, so hash-verify before judging (mtime_gate S1). Cross-tree
    applies (--allow-stale) legitimately carry hash-equal files under the
    other tree's mtimes; a raw mtime comparison flagged them stale
    forever, degrading every doc consumer to scan until a --full rebuild.
    Fails closed: unreadable file or missing meta hash ⇒ stale.
    """
    try:
        if is_duckdb_conn(conn):
            rows = conn.execute(
                "SELECT file_path, mtime, content_hash FROM doc_search_meta"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT file_path, mtime, content_hash FROM doc_search_meta"
            ).fetchall()
        meta = {r[0]: (r[1], r[2]) for r in rows}
    except Exception:  # noqa: S110
        return True
    if not meta:
        return True
    on_disk = set()
    for rel, abs_path in _iter_doc_files(root):
        on_disk.add(rel)
        prev = meta.get(rel)
        if prev is None:
            return True  # new file
        try:
            if abs_path.stat().st_mtime == prev[0]:
                continue  # fast path: mtime match ⇒ unchanged
            if not prev[1] or _text_hash(abs_path) != prev[1]:
                return True  # hash differs (or missing) ⇒ stale
        except OSError:
            return True  # unreadable ⇒ stale (fail closed)
    return bool(meta.keys() - on_disk)


def search_docs(
    conn,
    q: str,
    limit: int = 25,
    offset: int = 0,
    *,
    hybrid: bool = True,
    query_vec: rbc.QueryVector | None = None,
) -> dict:
    """Hybrid BM25 + cosine search over doc_search. Never raises.

    Dispatches on the connection engine: DuckDB-native store → native
    ``match_bm25`` + Python highlight (``_search_docs_duckdb``); legacy
    SQLite FTS5 → the historical bm25+snippet path below. Both return
    the same dict contract.

    Degradation: a dims mismatch or embedder failure drops the cosine leg
    (mode bm25); the CALLER handles missing/stale tables (scan fallback)
    — this function requires doc_index_ready(conn).
    """
    if isinstance(conn, duckdb.DuckDBPyConnection):
        return _search_docs_duckdb(
            conn, q, limit=limit, offset=offset, hybrid=hybrid, query_vec=query_vec
        )
    return _search_docs_sqlite(
        conn, q, limit=limit, offset=offset, hybrid=hybrid, query_vec=query_vec
    )


def _search_docs_sqlite(  # noqa: C901
    conn: sqlite3.Connection,
    q: str,
    limit: int = 25,
    offset: int = 0,
    *,
    hybrid: bool = True,
    query_vec: rbc.QueryVector | None = None,
) -> dict:
    """Hybrid BM25 + cosine search over doc_search. Never raises.

    Returns {"mode": "hybrid"|"bm25", "results": [...]}. Degradation:
    a dims mismatch or embedder failure drops the cosine leg (mode bm25);
    the CALLER handles missing/stale tables (scan fallback) — this
    function requires doc_index_ready(conn).

    ``query_vec`` (shared_query_vector): a parent-fanned-out embedding
    used instead of a local model load when its stamp matches the
    index's; on stamp mismatch the leg embeds locally as before.

    Candidate generation (the eval-driven difference from /api/search):
    the union of the BM25 page (limit+offset rows) and the top cosine
    rows, RRF-fused. The vector leg is a co-equal RETRIEVER here, not
    just a re-ranker — with OR-joined tokens (question-shaped queries),
    BM25 alone can bury the answer chunk under frequent-token matches,
    and a cosine-only re-rank of that page cannot rescue it. Cosine-only
    candidates get a plain head-of-content snippet (no lexical match to
    mark).
    """
    expr = fts_match_expr(q)
    if not expr:
        return {"mode": "bm25", "results": []}
    try:
        # Column-weighted BM25 (schema-length: the S7 enrichment columns
        # ride at 1.0, the UNINDEXED handles at 0.0): title +
        # section_title matches count double against body matches
        # (pool-independent, unlike a post-hoc boost) — a file whose TITLE
        # says "completed work log" must not lose its best chunk to a
        # body-dense competitor (the eval's completed.md lesson). Weights
        # follow PRAGMA column order; the legacy 6-col schema keeps its
        # exact historical vector.
        col_w: dict[str, float] = {
            "title": 2.0,
            "section_title": 2.0,
            "file_path": 0.0,
            "anchor": 0.0,
            "content": 1.0,
            "embedding": 0.0,
            "meta": 1.0,
            "links": 1.0,
            "trail": 1.0,
        }
        cols = [r[1] for r in conn.execute("PRAGMA table_info(doc_search)")]
        weights = ", ".join(str(col_w.get(c, 0.0)) for c in cols)
        page = conn.execute(
            "SELECT rowid, title, section_title, file_path, anchor, embedding, rank, "  # noqa: S608  # {weights} is per-column floats from the col_w table keyed by PRAGMA column order; only the MATCH expression is bound
            f"snippet(doc_search, 4, '<mark>', '</mark>', ' … ', 16) AS snip "
            f"FROM doc_search WHERE doc_search MATCH ? "
            f"ORDER BY bm25(doc_search, {weights}) LIMIT ?",
            (expr, limit + offset),
        ).fetchall()
    except sqlite3.Error:
        return {"mode": "bm25", "results": []}

    # Cosine leg: whole-table Python scan (no vector mirror at this scale —
    # ~600 rows x 384 dims is sub-millisecond) gated on the stored stamp:
    # the query must live in the index's vector space (S2, the #367
    # mirror). A shared QueryVector whose model/dims disagree with the
    # stamp is dropped (NOTE, reason surfaced) and the leg re-embeds
    # stamp-locally; an unresolvable space (sidecar down on a gemma
    # index) degrades to BM25 with the reason on the result. hybrid=False
    # (the eval BM25 baseline / the ?hybrid=0 opt-out) skips it.
    q_vec: list[float] | None = None
    note: str | None = None
    if hybrid:
        try:
            idx_model = stored_embed_model(conn)
            idx_dims = stored_embed_dims(conn)
            if query_vec is not None:
                q_vec = rbc.check_query_vector(idx_model, idx_dims, query_vec)
                if q_vec is None and query_vec.model != (idx_model or ""):
                    note = (
                        f"query-vector stamp mismatch (index "
                        f"{idx_model or 'unstroked'}/{idx_dims}d, QV "
                        f"{query_vec.model}/{query_vec.dims}d) — embedding locally"
                    )
            if q_vec is None:
                embed_q, _dims = query_embedder(idx_model)
                candidate = embed_q(q)
                if idx_dims is not None and idx_dims == len(candidate):
                    q_vec = candidate
        except Exception:  # noqa: S110  # embedder unavailable -> BM25 only
            note = note or "vector embedder unavailable — bm25-only"
            q_vec = None

    cos_rank: dict[int, int] | None = None
    sims: dict[int, float] = {}
    scored: list[tuple[int, float]] = []
    if q_vec is not None:
        norm_q = sum(x * x for x in q_vec) ** 0.5 or 1.0
        for rid, emb in conn.execute(
            "SELECT rowid, embedding FROM doc_search "
            "WHERE embedding IS NOT NULL AND embedding != ''"
        ):
            vec = load_vec(emb)
            if not vec or len(vec) != len(q_vec):
                continue
            norm_v = sum(x * x for x in vec) ** 0.5 or 1.0
            sim = sum(a * b for a, b in zip(q_vec, vec)) / (norm_q * norm_v)
            scored.append((rid, sim))
            sims[rid] = sim
        scored.sort(key=lambda t: t[1], reverse=True)
        cos_rank = {rid: pos for pos, (rid, _s) in enumerate(scored)}

    # Candidate union: (bm25_pos, row, snippet). Page rows carry the
    # term-aware FTS snippet; cosine-only rows carry a content head.
    candidates: list[tuple[int, sqlite3.Row, str]] = [
        (pos, row, row[7]) for pos, row in enumerate(page)
    ]
    if cos_rank is not None:
        page_rids = {row[0] for row in page}
        rows_by_rid = {
            r[0]: r
            for r in conn.execute(
                "SELECT rowid, title, section_title, file_path, anchor, content FROM doc_search"
            )
        }
        extra_pos = 0
        for rid, _sim in scored[: limit + offset]:
            if rid in page_rids:
                continue
            row = rows_by_rid.get(rid)
            if row is None:
                continue
            head = " ".join((row[5] or "").split())[:200]
            candidates.append((len(page) + extra_pos, row, head))
            extra_pos += 1

    worst = len(cos_rank) if cos_rank else 0
    fused = rrf_two_leg(candidates, cos_rank, worst)

    # Diversification: at most _MAX_PER_FILE chunks per file in the final
    # order. A knowledge query wants the best DISTINCT documents; without
    # the cap, one multi-section file can flood the page (and the fused
    # head is pool-independent, so pagination stays consistent).
    from collections import Counter

    per_file: Counter = Counter()
    emitted: list[tuple[float, sqlite3.Row, str]] = []
    for rrf, row, snippet in fused:
        fp = row[3]
        if per_file[fp] >= _MAX_PER_FILE:
            continue
        per_file[fp] += 1
        emitted.append((rrf, row, snippet))
        if len(emitted) >= offset + limit:
            break

    results = []
    for rrf, row, snippet in emitted[offset:]:
        path = row[3]
        # Stored paths are repo-rooted ("<docroot>/<rel>"); `section` keeps
        # the #107 semantics of subdir-relative-to-doc/ (drop the root
        # segment: doc/local/x.md -> "local", doc/x.md -> "").
        parts = PurePosixPath(path).parts
        parent = "/".join(parts[1:-1]) if len(parts) > 2 else ""
        item = {
            "path": path,
            "name": PurePosixPath(path).name,
            "section": parent,
            "title": row[1],
            "section_title": row[2],
            "anchor": int(row[4]) if row[4] not in (None, "") else None,
            "snippet": snippet,
            "score": round(rrf, 6),
            # Always present (null when no cosine leg) — the TS contract
            # checker requires declared fields on every hit.
            "similarity": round(sims[row[0]], 6) if row[0] in sims else None,
        }
        results.append(item)
    out = {"mode": "hybrid" if cos_rank is not None else "bm25", "results": results}
    if note:
        out["note"] = note
    return out


# --------------------------------------------------------------------------- #
# DuckDB-native sidecar (duckdb_sidecar_fold S1, 2026-11-15)
# --------------------------------------------------------------------------- #
# Same row shape as the legacy FTS5 store; `searchtext` is the composed
# FTS field (title + section_title + content + meta + links + trail) —
# DuckDB native `create_fts_index` indexes ONE text column. The cosine leg
# reads `embedding` (identical f32 BLOB codec) from the same rows.
DOC_DUCKDB_DDL = """
CREATE TABLE IF NOT EXISTS doc_search (
  id BIGINT PRIMARY KEY,
  title VARCHAR, section_title VARCHAR, file_path VARCHAR, anchor VARCHAR,
  content VARCHAR, embedding BLOB,
  meta VARCHAR, links VARCHAR, trail VARCHAR,
  searchtext VARCHAR
);
"""

DOC_DUCKDB_META_DDL = """
CREATE TABLE IF NOT EXISTS doc_search_meta (
  file_path VARCHAR PRIMARY KEY, mtime DOUBLE, content_hash VARCHAR
);
"""

DOC_DUCKDB_INFO_DDL = """
CREATE TABLE IF NOT EXISTS doc_search_info (key VARCHAR PRIMARY KEY, value VARCHAR);
"""


def _compose_searchtext(row: tuple) -> str:
    """The composed native-FTS field for a stored row ("-joined)."""
    title, section_title, _fp, _anchor, content, _emb, meta, links, trail = row
    return " ".join(s for s in (title, section_title, content, meta, links, trail) if s)


def _section_id(rel: str, section_idx: int, taken: set[int]) -> int:
    """Stable per-section id: 47 blake2b bits of the file path << 16 | idx.

    Positional ids (``enumerate`` over the whole corpus) force every row
    after an edit point to be rewritten on an incremental apply; stable
    ids let the delta insert only the changed files' sections and keep
    every carried row's id byte-identical. Ids are opaque join keys to
    every consumer (FTS shadow ``docs.name``, the ``doc_vectors``
    mirror), so only uniqueness matters: legacy positional ids 0..N sit
    far below the 47-bit range, and a (never-in-practice) collision
    bumps the section salt until the id is free — deterministic per
    (rel, idx) against a given store."""
    salt = 0
    while True:
        digest = hashlib.blake2b(f"{rel}#{salt}".encode(), digest_size=8).digest()
        sid = ((int.from_bytes(digest, "big") >> 17) << 16) | (section_idx & 0xFFFF)
        if sid not in taken:
            taken.add(sid)
            return sid
        salt += 1


_DOC_ROW_COLS = (
    "id, title, section_title, file_path, anchor, content, embedding, "
    "meta, links, trail, searchtext"
)
_DOC_ROW_NAMES = (
    "id",
    "title",
    "section_title",
    "file_path",
    "anchor",
    "content",
    "embedding",
    "meta",
    "links",
    "trail",
    "searchtext",
)


def _bulk_insert_doc_rows(conn, rows: list[tuple]) -> None:
    """Insert doc rows as ONE Arrow batch (convo-leg T6 precedent,
    rebuild_convo_search.py ``_bulk_insert``).

    DuckDB ``executemany`` binds one Python tuple per call — measured
    7.7 ms/row on this corpus (35.3 s for the 4.6k-row doc_search insert
    plus 34.2 s for the vector mirror = 80% of an 86 s warm rebuild).
    One Arrow batch hands DuckDB columnar buffers with no per-row
    Python churn. ``rows`` are full 11-tuples in ``_DOC_ROW_NAMES``
    order."""
    if not rows:
        return
    import pyarrow as pa

    # Types are INFERRED (anchor arrives as an int line number; DuckDB
    # casts each column to the target type on INSERT — same doctrine as
    # the convo _bulk_insert: strict schemas push the burden back into
    # every producer).
    table = pa.table({name: [r[i] for r in rows] for i, name in enumerate(_DOC_ROW_NAMES)})
    conn.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
    conn.register("_doc_row_stage", table)
    try:
        conn.execute(
            f"INSERT INTO doc_search ({_DOC_ROW_COLS}) SELECT {_DOC_ROW_COLS} FROM _doc_row_stage"  # noqa: S608  fixed column list
        )
    finally:
        conn.unregister("_doc_row_stage")


def rebuild_duckdb(  # noqa: C901  # full duckdb rebuild: stage ladder
    db_path: Path | str | None = None,
    *,
    write: bool = True,
    embed_fn=None,
    root: Path | None = None,
    incremental: bool = True,
) -> dict:
    """Build/apply the DuckDB-native doc_search store (S1).

    Reuses the engine-agnostic walk/chunk/embed pipeline (``_iter_doc_files``
    + ``_file_rows``); writes one ``doc_search`` table + meta/info stamp
    tables, then rebuilds the two derived structures (native FTS shadow +
    ``doc_vectors`` mirror) wholesale.

    ``incremental`` (the CLI default via rebuild_common) applies a per-file
    delta: a file whose stored mtime matches (fast path) is CARRIED — no
    read, no chunk, no embed, no id churn; an mtime drift falls back to a
    content-hash compare (mtime is only a hint — the shared-index/worktree
    lesson from the sqlite carry), and only changed/new files are
    re-chunked and re-embedded (through the cache) with stable ids
    (:func:`_section_id`). Deleted files' rows are removed. A cold store,
    a model-stamp mismatch, or ``incremental=False`` (--full) forces the
    full replacement rebuild.

    ``write=False`` (--check): freshness verdict only — no DDL, no
    writes, no embedder resolution (mirrors the legacy check posture:
    the verdict is content-hash only, hash is the identity of record).
    """
    db_path = Path(db_path) if db_path is not None else DOC_DUCKDB_DB
    stats: dict = {"mode": "full"}

    files: dict[str, Path] = {}
    mtimes: dict[str, float] = {}
    for rel, abs_path in _iter_doc_files(root):
        files[rel] = abs_path
        try:
            mtimes[rel] = abs_path.stat().st_mtime
        except OSError:
            mtimes[rel] = 0.0

    if not write:
        hash_by_file = {rel: h for rel in files if (h := _text_hash(files[rel])) is not None}
        stats["total_files"] = len(hash_by_file)
        return _check_freshness_duckdb(hash_by_file, db_path, stats)
    stats["total_files"] = len(files)

    conn = connect_doc_db(db_path)
    try:
        conn.execute(DOC_DUCKDB_DDL)
        conn.execute(DOC_DUCKDB_META_DDL)
        conn.execute(DOC_DUCKDB_INFO_DDL)

        embed_fn, embed_dims, model_label, gemma_active = _resolve_doc_embedder_duckdb(
            conn, embed_fn, stats
        )

        stored: dict[str, tuple[float, str]] = {}
        try:
            stored = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT file_path, mtime, content_hash FROM doc_search_meta"
                ).fetchall()
            }
        except duckdb.Error:
            stored = {}
        existing_ids: set[int] = {
            r[0] for r in conn.execute("SELECT id FROM doc_search").fetchall()
        }

        # A stamped store is only carried into the SAME embedder (the meta
        # basis is model-agnostic, the vectors are not). An injected
        # embed_fn (tests — model_label None) carries against whatever is
        # stamped; an unstamped legacy store carries unchecked.
        stamp = stored_embed_model(conn)
        can_carry = (
            bool(incremental)
            and bool(stored)
            and (model_label is None or stamp is None or model_label == stamp)
        )

        hash_by_file: dict[str, str] = {}
        rows_by_file: dict[str, list[tuple]] = {}
        carried: set[str] = set()
        dropped: set[str] = set()
        for rel, abs_path in files.items():
            st = stored.get(rel) if can_carry else None
            if st is not None and mtimes[rel] == st[0]:
                carried.add(rel)  # mtime fast path: no read, no hash, no embed
                continue
            chash = _text_hash(abs_path)
            if chash is None:
                if can_carry and rel in stored:
                    dropped.add(rel)  # unreadable now → treated as absent
                continue
            hash_by_file[rel] = chash
            if st is not None and chash == st[1]:
                carried.add(rel)  # mtime drift, content identical (worktree skew)
                continue
            rows, rhash, _carried = _file_rows(abs_path, rel, embed_fn, gemma=gemma_active)
            if rhash is None:
                hash_by_file.pop(rel, None)
                if can_carry and rel in stored:
                    dropped.add(rel)
                continue
            hash_by_file[rel] = rhash
            rows_by_file[rel] = rows

        # Threshold fallback (deferred candidate #1): when the delta set
        # (changed + deleted) approaches the full corpus, the incremental
        # write path is slower than a clean full rebuild. Fold any carried
        # files into the delta (compute their rows + hashes) and switch
        # to the full write path so no rows/meta are lost.
        if can_carry and files:
            _deleted_now = (set(stored) - set(files)) | dropped
            _touched = len(rows_by_file) + len(_deleted_now)
            _total = len(files)
            if _total > 0 and (_touched / _total) >= DELTA_FULL_FALLBACK_THRESHOLD:
                for _rel in list(carried):
                    _abs = files[_rel]
                    _rows, _rhash, _carried_n = _file_rows(_abs, _rel, embed_fn, gemma=gemma_active)
                    if _rhash is None:
                        dropped.add(_rel)
                        carried.discard(_rel)
                        continue
                    hash_by_file[_rel] = _rhash
                    rows_by_file[_rel] = _rows
                    carried.discard(_rel)
                can_carry = False

        if can_carry:
            deleted_files = sorted((set(stored) - set(files)) | dropped)
            mode = "incremental"
        else:
            carried = set()
            deleted_files = []
            mode = "full"

        _write_doc_store(
            conn,
            rows_by_file=rows_by_file,
            carried=carried,
            deleted_files=deleted_files,
            mtimes=mtimes,
            root=root,
            hash_by_file=hash_by_file,
            existing_ids=existing_ids,
            model_label=model_label,
            embed_dims=embed_dims,
            full=not can_carry,
        )

        stats["mode"] = mode
        stats["carried_files"] = len(carried)
        stats["changed_files"] = len(rows_by_file)
        stats["deleted_files"] = len(deleted_files)
        total = conn.execute("SELECT COUNT(*) FROM doc_search").fetchone()[0]
        stats["total_rows"] = total
        stats["sections_carried"] = total - sum(len(r) for r in rows_by_file.values())
        stats["embedded"] = conn.execute(
            "SELECT COUNT(*) FROM doc_search WHERE embedding IS NOT NULL"
        ).fetchone()[0]
        stats["indexed"] = total
        if isinstance(embed_fn, CachedEmbed):
            stats["embed_cache_hits"] = embed_fn.hits
            stats["embed_cache_misses"] = embed_fn.misses
            stats["embed_cache_state"] = embed_fn.status_line()
        return stats
    finally:
        if isinstance(embed_fn, CachedEmbed):
            embed_fn.close()
        conn.close()


def _rebuild_doc_vectors_mirror(conn) -> int:
    """Drop + recreate the ``doc_vectors`` cosine mirror from stored
    embeddings (S6, duckdb_fts_sql_topk_regression).

    Derived state, rebuilt wholesale every apply (reads the packed f32
    blobs back and reloads them as one Arrow batch). Index-free by
    measurement (2026-11-22): the cosine leg is a whole-corpus scored
    sweep by design (fusion needs every doc's rank), so no HNSW index
    can ever be routed here — see the note at the former index site.
    Absent when nothing is embedded (query leg falls back to the Python
    scan). Returns the mirror row count."""
    conn.execute("DROP TABLE IF EXISTS doc_vectors")
    packed = conn.execute(
        "SELECT id, embedding FROM doc_search WHERE embedding IS NOT NULL ORDER BY id"
    ).fetchall()
    vectors = []
    for rid, blob in packed:
        vec = load_vec(blob)
        if vec:
            vectors.append((rid, vec))
    if not vectors:
        return 0
    import pyarrow as pa

    dims = len(vectors[0][1])
    conn.execute(f"CREATE TABLE doc_vectors (id BIGINT PRIMARY KEY, embedding FLOAT[{int(dims)}])")
    table = pa.table(
        {
            "id": pa.array([v[0] for v in vectors], pa.int64()),
            "embedding": pa.array([v[1] for v in vectors], pa.list_(pa.float32())),
        }
    )
    conn.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
    conn.register("_doc_vec_stage", table)
    try:
        conn.execute("INSERT INTO doc_vectors SELECT * FROM _doc_vec_stage")
    finally:
        conn.unregister("_doc_vec_stage")
    # NO HNSW index here (removed 2026-11-22, search_lane_hnsw_rollout S0):
    # the cosine leg scores the WHOLE mirror (fusion needs every doc's
    # cos_rank), and the routing matrix on 2.0.1 shows the metric='cosine'
    # WITH form routes nothing anyway — only a plain-l2 index + an
    # ORDER BY array_distance(...) ASC LIMIT k plan routes. Reopen trigger:
    # a bounded top-k doc-vector consumer appears → create the plain-l2
    # index (vectors are unit-norm) and route array_distance.
    return len(vectors)


def _refresh_fts_shadow(conn) -> None:
    """Rebuild the native FTS shadow over ``searchtext``.

    One-shot structure: plain INSERTs leave the shadow unchanged (probe
    2026-11-16 — ``fts_main_<t>.docs`` count static after an insert), so
    any apply that wrote or deleted rows must drop + recreate it or
    lexical search silently misses the delta until the next --full."""
    try:
        conn.execute("PRAGMA drop_fts_index('doc_search')")
    except duckdb.Error:
        pass
    conn.execute("PRAGMA create_fts_index('doc_search', 'id', 'searchtext')")


def _write_doc_store(
    conn,
    *,
    rows_by_file: dict[str, list[tuple]],
    carried: set[str],
    deleted_files: list[str],
    mtimes: dict[str, float],
    root: Path | None,
    hash_by_file: dict[str, str],
    existing_ids: set[int],
    model_label: str | None,
    embed_dims: int,
    full: bool,
) -> None:
    """Apply the rebuild to the store, then rebuild the two derived
    structures wholesale (``doc_vectors`` mirror + HNSW, native FTS
    shadow).

    Full mode: delete-all + insert every row/meta. Incremental mode:
    delete only the changed/deleted files' rows, carry the rest
    verbatim, insert the delta with stable ids (:func:`_section_id`).
    Row writes go through one Arrow batch (:func:`_bulk_insert_doc_rows`)
    — per-row executemany was 80% of the pre-fix rebuild wall time.
    ``carried``/``mtimes`` are the carry bookkeeping from
    ``rebuild_duckdb`` (accepted for signature symmetry; the writer
    derives everything it writes from ``rows_by_file``/``hash_by_file``/
    ``deleted_files``)."""
    if full:
        conn.execute("DELETE FROM doc_search")
        conn.execute("DELETE FROM doc_search_meta")
    else:
        touched = sorted(set(rows_by_file) | set(deleted_files))
        if touched:
            conn.executemany(
                "DELETE FROM doc_search WHERE file_path = ?", [(fp,) for fp in touched]
            )
            conn.executemany(
                "DELETE FROM doc_search_meta WHERE file_path = ?", [(fp,) for fp in touched]
            )

    # hash_by_file = every file whose hash was (re)computed this apply:
    # changed files (fresh hash) + hash-verified carried files. Upserting
    # their meta heals drifted mtimes so the next apply takes the fast
    # path; mtime-matched files already hold correct meta rows.
    meta_rows = [(rel, _mtime_of(root, rel), hash_by_file[rel]) for rel in sorted(hash_by_file)]
    if meta_rows:
        conn.executemany("INSERT OR REPLACE INTO doc_search_meta VALUES (?, ?, ?)", meta_rows)
    if model_label is not None:
        conn.executemany(
            "INSERT OR REPLACE INTO doc_search_info VALUES (?, ?)",
            [("embed_model", model_label), ("embed_dims", str(embed_dims))],
        )

    # Stable ids for the delta; in full mode the table was just emptied,
    # so a fresh pool (not the pre-delete ids) keeps ids deterministic.
    id_pool: set[int] = set() if full else existing_ids
    delta_rows = []
    for rel in sorted(rows_by_file):
        for i, row in enumerate(rows_by_file[rel]):
            sid = _section_id(rel, i, id_pool)
            delta_rows.append((sid, *row, _compose_searchtext(row)))
    _bulk_insert_doc_rows(conn, delta_rows)

    # Derived state — wholesale every apply (~2.5 s FTS at 4.6k rows: fixed
    # seconds bought for not re-embedding the corpus). The mirror is
    # index-free (2026-11-22): no vss LOAD needed in this window anymore.
    _rebuild_doc_vectors_mirror(conn)
    _refresh_fts_shadow(conn)


def _resolve_doc_embedder_duckdb(conn, embed_fn, stats: dict):
    """Resolve the embedder for a DuckDB rebuild: an injected embed_fn
    (tests) passes through; otherwise resolve the house default, run the
    gemma demotion guard, and wrap in the native duckdb cache handle
    (the duckdb host conn IS the cache conn — no dedicated sqlite handle,
    embed-store fold S0). Returns (embed_fn, embed_dims, model_label,
    gemma_active)."""
    if embed_fn is not None:
        return embed_fn, _PSEUDO_DIMS, None, False
    embed_fn, embed_dims, model_label, gemma_active = resolve_doc_embedder()
    stats["embed_model"] = model_label
    # Top-level demotion guard (mirrors the legacy sqlite path): a
    # gemma-stamped store is never silently re-embedded by the
    # fallback model. DOC_EMBEDDER=granite is the explicit escape.
    gemma_embedder.guard_gemma_stamp(
        stored_embed_model(conn),
        model_label,
        os.environ.get(DOC_EMBEDDER_ENV),
    )
    if model_label != f"dry-run-v{_PSEUDO_DIMS}":
        embed_fn = CachedEmbed(embed_fn, model_label, conn, source="doc")
        embed_fn.preload()
    return embed_fn, embed_dims, model_label, gemma_active


def _check_freshness_duckdb(hash_by_file: dict[str, str], db_path: Path, stats: dict) -> dict:
    """Freshness verdict vs the stored DuckDB store (same doctrine as the
    legacy --check: content hashes; stale = new/changed/deleted). Mutates
    and returns ``stats``; the verdict is printed here (legacy contract:
    main() only maps index_stale to the exit code)."""
    stats["sections_carried"] = 0
    stats["embedded"] = 0
    try:
        conn = connect_doc_db(db_path)
        try:
            stored_meta = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT file_path, mtime, content_hash FROM doc_search_meta"
                ).fetchall()
            }
            stats["total_rows"] = conn.execute("SELECT COUNT(*) FROM doc_search").fetchone()[0]
        finally:
            conn.close()
    except Exception:  # noqa: S110  # store absent/unreadable: all files read as new
        stored_meta = {}
        stats["total_rows"] = 0
    on_disk = set(hash_by_file)
    stats["stale_new"] = sorted(fp for fp in on_disk if fp not in stored_meta)
    stats["stale_deleted"] = sorted(fp for fp in stored_meta if fp not in on_disk)
    stats["stale_changed"] = sorted(
        fp for fp in on_disk if fp in stored_meta and stored_meta[fp][1] != hash_by_file[fp]
    )
    stats["index_stale"] = bool(
        stats["stale_new"] or stats["stale_changed"] or stats["stale_deleted"]
    )
    _print_staleness(stats)
    return stats


def _highlight_window(content: str, q: str, width: int = 16) -> str:
    """Word-window snippet with <mark> around query-token matches.

    DuckDB native FTS has no snippet()/highlight(); this is the Python
    replacement (note_snippet pattern, `helpers/misc/note_query.py:71`).
    Output shape matches what the legacy FTS5 snippet() produced:
    a ≤~32-word window around the first matching token, matches wrapped
    in <mark>…</mark>, clipped edges ellipsized.
    """
    if not content:
        return ""
    tokens = re.findall(r"[\w']+", q.casefold())
    words = content.split()
    lowered = [w.casefold() for w in words]
    pos = next(
        (i for token in tokens for i, w in enumerate(lowered) if token in w),
        None,
    )
    if pos is None:
        return " ".join(words[: width * 2])
    start = max(0, pos - width // 2)
    window = words[start : start + width * 2]
    out = " ".join(
        f"<mark>{w}</mark>" if any(t in w.casefold() for t in tokens) else w for w in window
    )
    return f" … {out} … " if start or start + len(window) < len(words) else out


def _resolve_q_vec_duckdb(
    conn, q: str, hybrid: bool, query_vec: rbc.QueryVector | None
) -> tuple[list[float] | None, str | None]:
    """Resolve the query vector for the DuckDB cosine leg: a stamp-matched
    shared QV wins; otherwise embed locally when the index dims agree.
    Returns (q_vec, note) — (None, note) means the BM25 leg carries the
    whole ranking (same degradation contract as the FTS5 path)."""
    if not hybrid:
        return None, None
    q_vec: list[float] | None = None
    note: str | None = None
    try:
        idx_model = stored_embed_model(conn)
        idx_dims = stored_embed_dims(conn)
        if query_vec is not None:
            q_vec = rbc.check_query_vector(idx_model, idx_dims, query_vec)
            if q_vec is None and query_vec.model != (idx_model or ""):
                note = (
                    f"query-vector stamp mismatch (index "
                    f"{idx_model or 'unstroked'}/{idx_dims}d, QV "
                    f"{query_vec.model}/{query_vec.dims}d) — embedding locally"
                )
        if q_vec is None:
            embed_q, _dims = query_embedder(idx_model)
            candidate = embed_q(q)
            if idx_dims is not None and idx_dims == len(candidate):
                q_vec = candidate
    except Exception:  # noqa: S110
        note = note or "vector embedder unavailable — bm25-only"
        q_vec = None
    return q_vec, note


def _cosine_leg_duckdb(
    conn, q_vec: list[float] | None
) -> tuple[list[tuple[int, float]], dict[int, float], dict[int, int] | None]:
    """Cosine-score every stored embedding against q_vec (keyed on id):
    (scored desc, sims, cos_rank). ([], {}, None) when q_vec is None —
    the BM25 leg then carries the whole ranking.

    S6 fast path: whole-table vectorized cosine over the colocated
    ``doc_vectors`` mirror (built at rebuild). Falls back to the Python
    scan for pre-S6 stores or schema drift (mirror absent, dims mismatch).
    """
    if q_vec is None:
        return [], {}, None
    try:
        from helpers.core.vec_search import _vec_literal

        lit = _vec_literal(q_vec, len(q_vec))
        hits = conn.execute(
            "SELECT id, "
            "CASE WHEN sqrt(array_dot_product(embedding, embedding)) = 0 THEN 0.0 "
            "ELSE array_cosine_similarity(embedding, " + lit + ") END AS sim "
            "FROM doc_vectors ORDER BY sim DESC"
        ).fetchall()
        if hits:
            scored: list[tuple[int, float]] = [(rid, float(sim)) for rid, sim in hits]
            sims: dict[int, float] = dict(scored)
            cos_rank: dict[int, int] = {rid: pos for pos, (rid, _s) in enumerate(scored)}
            return scored, sims, cos_rank
    except Exception:  # noqa: S110  # mirror absent/wrong-dims → python scan
        pass
    norm_q = sum(x * x for x in q_vec) ** 0.5 or 1.0
    scored: list[tuple[int, float]] = []
    sims: dict[int, float] = {}
    for rid, emb in conn.execute(
        "SELECT id, embedding FROM doc_search WHERE embedding IS NOT NULL AND embedding != ''"
    ).fetchall():
        vec = load_vec(emb)
        if not vec or len(vec) != len(q_vec):
            continue
        norm_v = sum(x * x for x in vec) ** 0.5 or 1.0
        sim = sum(a * b for a, b in zip(q_vec, vec)) / (norm_q * norm_v)
        scored.append((rid, sim))
        sims[rid] = sim
    scored.sort(key=lambda t: t[1], reverse=True)
    cos_rank = {rid: pos for pos, (rid, _s) in enumerate(scored)}
    return scored, sims, cos_rank


def _search_docs_duckdb(  # noqa: C901  # search: topk/macro/fallback ladder
    conn,
    q: str,
    limit: int = 25,
    offset: int = 0,
    *,
    hybrid: bool = True,
    query_vec: rbc.QueryVector | None = None,
) -> dict:
    """Native match_bm25 + Python highlight + cosine leg over the DuckDB store.

    Result dict shape is identical to the FTS5 path (mode/results/note),
    so `doc_query`/app.py consumers are untouched.
    """
    expr = fts_match_expr(q)
    if not expr:
        return {"mode": "bm25", "results": []}
    # Fast path: SQL top-k over the FTS postings (macro-free). Falls back
    # to the match_bm25 macro below when any token is unresolvable.
    page: list[tuple]
    try:
        rows, mode = fts_topk(
            conn,
            fts_table="fts_main_doc_search",
            base_table="doc_search",
            tokens=fts_query_tokens_duckdb(q),  # fts_query_token_parity S1
            limit=limit + offset,
        )
    except duckdb.Error:
        mode = "macro"
    if mode == "topk" and rows is not None:
        ids = [rid for rid, _ in rows]
        page = []
        if ids:
            ph = ", ".join("?" for _ in ids)
            by_id = {
                r[0]: r
                for r in conn.execute(
                    "SELECT id, title, section_title, file_path, anchor, content, embedding "  # noqa: S608  # ph is a computed ?, list, not user input
                    f"FROM doc_search WHERE id IN ({ph})",
                    ids,
                ).fetchall()
            }
            page = [by_id[i] for i in ids if i in by_id]
    else:
        sc = "fts_main_doc_search.match_bm25(id, ?)"
        try:
            page = conn.execute(
                "SELECT id, title, section_title, file_path, anchor, content, "  # noqa: S608  # sc is a fixed literal (match_bm25 macro call), not user input
                f"embedding, {sc} AS score "
                f"FROM doc_search WHERE {sc} IS NOT NULL "
                f"ORDER BY score DESC LIMIT ?",
                (expr, expr, limit + offset),
            ).fetchall()
        except duckdb.Error:
            return {"mode": "bm25", "results": []}

    q_vec, note = _resolve_q_vec_duckdb(conn, q, hybrid, query_vec)
    scored, sims, cos_rank = _cosine_leg_duckdb(conn, q_vec)

    # page rows: (id, title, section_title, file_path, anchor, content, embedding, score)
    candidates: list[tuple[int, tuple, str]] = [
        (pos, row[:5], _highlight_window(row[5], q)) for pos, row in enumerate(page)
    ]
    if cos_rank is not None:
        page_rids = {row[0] for row in page}
        extra_pos = 0
        for rid, _sim in scored[: limit + offset]:
            if rid in page_rids:
                continue
            row = conn.execute(
                "SELECT id, title, section_title, file_path, anchor, content "
                "FROM doc_search WHERE id = ?",
                (rid,),
            ).fetchone()
            if row is None:
                continue
            head = " ".join((row[5] or "").split())[:200]
            candidates.append((len(page) + extra_pos, row[:5], head))
            extra_pos += 1

    worst = len(cos_rank) if cos_rank else 0
    fused = rrf_two_leg(candidates, cos_rank, worst)

    results = _emit_doc_results(fused, sims, offset, limit)
    out = {"mode": "hybrid" if cos_rank is not None else "bm25", "results": results}
    if note:
        out["note"] = note
    return out


def _emit_doc_results(
    fused: list[tuple[float, tuple, str]],
    sims: dict[int, float],
    offset: int,
    limit: int,
) -> list[dict]:
    """Per-file diversification cap + offset slice + hit-dict building
    (the FTS5 path's emit tail, shared shape)."""
    from collections import Counter

    per_file: Counter = Counter()
    emitted: list[tuple[float, tuple, str]] = []
    for rrf, row, snippet in fused:
        fp = row[3]
        if per_file[fp] >= _MAX_PER_FILE:
            continue
        per_file[fp] += 1
        emitted.append((rrf, row, snippet))
        if len(emitted) >= offset + limit:
            break

    results = []
    for rrf, row, snippet in emitted[offset:]:
        path = row[3]
        parts = PurePosixPath(path).parts
        parent = "/".join(parts[1:-1]) if len(parts) > 2 else ""
        results.append(
            {
                "path": path,
                "name": PurePosixPath(path).name,
                "section": parent,
                "title": row[1],
                "section_title": row[2],
                "anchor": int(row[4]) if row[4] not in (None, "") else None,
                "snippet": snippet,
                "score": round(rrf, 6),
                "similarity": round(sims[row[0]], 6) if row[0] in sims else None,
            }
        )
    return results


def _summary_line(stats: dict) -> str:
    carried = stats.get("sections_carried", 0)
    carry = f"; {carried} section embeddings carried" if carried else ""
    return (
        f"doc_search: {stats.get('total_files', 0)} files / "
        f"{stats.get('total_rows', 0)} section rows "
        f"({stats.get('embed_model', 'n/a')}{carry})"
    )


def main(argv: list[str] | None = None) -> int:
    return rbc.run_rebuild_cli(
        argv,
        rbc.RebuildCliSpec(
            description=__doc__.split("\n\n")[0],
            default_db=str(DOC_DB),
            db_help="Path to the doc_search sidecar (default: memory/doc_search.duckdb).",
            check_help="Dry-run: count files/rows, report index freshness "
            "(changed/new/deleted), no writes. Exits 1 when stale.",
            incremental_help="Incremental rebuild (only re-index changed/deleted files).",
            full_help="Full rebuild: delete the sidecar and rebuild from scratch.",
            rebuild_fn=rebuild,
            summary=_summary_line,
            migrated_msg="(schema migrated: doc_search recreated)",
            stamp_table="doc_search_info",
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
