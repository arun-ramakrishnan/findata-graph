#!/usr/bin/env python3
"""
Rebuild the `note_search` FTS5 full-text-search index over findata/ markdowns.

The knowledge graph stores structured data (entities, edges, tags) in SQLite,
but the richest prose — company overviews, business models, product portfolios,
and the newsletter corpora (The_Chatter, Points_And_Figures, The_PlotLines) —
lives only in the markdown files on disk. This script builds a standalone FTS5
inverted index over ALL findata/**/*.md documents so that free-text queries like
"shrimp feed", "drip irrigation", or "diesel engine" can find the companies,
sectors, and newsletter editions that discuss them — content that the existing
/api/entities search (name + sector-tag only) cannot reach.

WHY STANDALONE FTS (not external-content mode): external-content FTS indexes DB
columns only, but (a) note *body* text exists only in files, never in a column,
and (b) the 103 newsletter files have ZERO entity rows. The user's goal (cover
companies + sectors + newsletters) therefore requires reading files at rebuild
time. This is the content-search use case re-evaluated in doc/improvements/sqlite_improvs.txt S4,
distinct from the (still-rejected) name-typeahead use case.

The table (one row per markdown document):

    CREATE VIRTUAL TABLE note_search USING fts5(
        doc_type,            -- company|sector|super_sector|chatter|points_and_figures|plotlines
        file_path UNINDEXED, -- findata/... path; deep-link target, not indexed
        title,               -- entities.title / normalized_name, or newsletter H1
        sector,              -- entities.sector_classification for entity docs; '' otherwise
        content,             -- body text (frontmatter stripped; OCR/HTML noise dropped)
        embedding UNINDEXED, -- JSON vector for hybrid ranking (cosine x BM25); not indexed
        tokenize = 'porter unicode61'
    );

porter unicode61: case-folds + stem-folds ("batteries" matches "battery").

`embedding` is a JSON-encoded float vector stored per row (UNINDEXED = kept in
the table but never tokenized). It enables hybrid ranking: /api/search?hybrid=true
embeds the query, computes cosine similarity against each candidate row's
embedding, and fuses the BM25 rank with the cosine rank (RRF). Since 2026-08-20
(local_embeddings proposal) the default embedder is the local bge-small-en-v1.5
model (helpers/core/local_embedder.py) when available; the deterministic
pseudo-embedding remains as the offline fallback (see resolve_embedder).

Full rebuild each run (DELETE + reinsert) -> idempotent, self-correcting.
Mirrors the sync_tags.py full-rebuild pattern. Captured automatically by
snapshots (SQLite online backup handles virtual tables + shadow tables).

Usage:
    python3 helpers/maintenance/rebuild_note_search.py            # rebuild, exit 0
    python3 helpers/maintenance/rebuild_note_search.py --db PATH  # alternate DB
    python3 helpers/maintenance/rebuild_note_search.py --check    # staleness verdict, no writes

--check writes no research.db rows AND does not embed: the freshness
verdict is a content-hash compare (title|sector|body per file) that never
reads the embedding column — sectioning (2026-09-06) multiplied section
rows ~13x (~1.3k -> ~16k), so embedding every row per check was all cost
and zero signal, and a cold embedding sidecar turned a check into a full
minutes-long embed. The applying rebuild (the real run) still warms the
embedding cache.

--check reports the drift breakdown (changed/new/deleted file paths, same
shape as rebuild_doc_search / rebuild_script_search) so gate output is
actionable on its own.

Exit codes: 0 success/fresh, 1 DB not found / fatal error OR --check
detected drift (the house --check gate doctrine).
"""

import hashlib
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

# Repo root: helpers/maintenance/rebuild_note_search.py -> parents[2]. Must be
# on sys.path BEFORE the `from helpers.core.db import connect` below so the
# script works as a subprocess (make maint-full) the same way it works under
# pytest. (Mirrors the sync_tags.py bootstrap.)
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect, bump_generation  # noqa: E402
from helpers.core.vec_search import sync_vec_table  # noqa: E402
from helpers.core.frontmatter import split_frontmatter_with_title as _strip_frontmatter  # noqa: E402
from helpers.maintenance import rebuild_common as rbc  # noqa: E402
import duckdb  # noqa: E402  (used by the DuckDB-native sidecar path, S1)

DEFAULT_DB = _REPO_ROOT / "memory" / "research.db"  # legacy rollback host (deleted build-route P4)
NOTE_DB = _REPO_ROOT / "memory" / "note_search.duckdb"  # canonical default (S1 native sidecar)
FINDATA = _REPO_ROOT / "findata"

# S1 (note_search_carve_out): DuckDB-native sidecar store. The legacy FTS5
# The S1 native sidecar is the only default after build-route P4 deleted
# the legacy SQLite research.db FTS5 host (memory/research.db); an
# explicit `--db memory/research.db` now fails closed with a clear ERROR.
# Gitignored via memory/ (same as doc_search.duckdb).
NOTE_DUCKDB_DB = _REPO_ROOT / "memory" / "note_search.duckdb"


def connect_note_db(path):
    """Open the note_search store: ``.duckdb`` → DuckDB native (S1),
    anything else → the legacy SQLite research.db FTS5 host."""
    if Path(path).suffix.lower() == ".duckdb":
        from helpers.core.duckdb_shared import memory_cap_config
        from helpers.misc.duckdb_lock import (
            _EXTENDED_RETRY_DELAYS_S,
            connect_with_lock_retry,
        )

        # Queue behind a live holder (note_query readers vs a rebuild
        # APPLY) instead of asserting.
        con = connect_with_lock_retry(
            lambda: duckdb.connect(str(path), **memory_cap_config()),
            delays=_EXTENDED_RETRY_DELAYS_S,
        )
        # Native FTS is an extension: load it on EVERY connection (the
        # build connection's PRAGMA create_fts_index loads it implicitly,
        # but fresh reader connections must load it explicitly — the
        # doc sidecar previously relied on ambient process state, which
        # is not hermetic).
        try:
            con.execute("INSTALL fts")
        except duckdb.Error:
            pass
        try:
            con.execute("LOAD fts")
        except duckdb.Error:
            pass
        return con
    return connect(path)


# FTS5 DDL. standalone table (no content='' external-content link) so we can
# index body text read from files + the newsletter corpora (which have no
# entity rows). file_path is UNINDEXED so path strings aren't searched;
# embedding is UNINDEXED too — stored per row for hybrid cosine ranking but
# never tokenized (hybrid ranking, N5 item). FTS5 doesn't support ALTER TABLE
# ADD COLUMN, so a schema change requires DROP + recreate (see _migrate_schema).
# Note-sectioning (note_section_search proposal, 2026-09-06): one row per
# H2 SECTION (plus the preamble), mirroring the doc_search pattern — the
# 512-token bge cap truncated 79% of whole-note vectors to note heads
# (39% token mass); per-section rows fit the window. Row identity is
# (file_path, anchor); title/sector stay note-level in every row.
NOTE_SEARCH_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS note_search USING fts5("
    "doc_type, "  # 0
    "file_path UNINDEXED, "  # 1
    "title, "  # 2
    "sector, "  # 3
    "content, "  # 4 — section body (preamble chunk for heading-less docs)
    "embedding UNINDEXED, "  # 5
    "section_title, "  # 6 — '' for the preamble chunk
    "anchor UNINDEXED, "  # 7 — line number of the section H2 ('1' preamble)
    "ticker, "  # 8 — entities.ticker for company docs ('' otherwise)
    "edge_context, "  # 9 — ACCEPTED graph relations as text (notes_gemma_adoption S2)
    "tokenize = 'porter unicode61'"
    ")"
)

# Columns we expect in note_search. Used by _migrate_schema to detect a stale
# (pre-sectioning / pre-embedding / pre-enrichment) table and drop it so the
# new DDL applies.
_NOTE_SEARCH_COLUMNS = {
    "doc_type",
    "file_path",
    "title",
    "sector",
    "content",
    "embedding",
    "section_title",
    "anchor",
    "ticker",
    "edge_context",
}

# Section body cap for the embedding text base (mirrors doc_search's
# _EMBED_BODY_CAP). 8000 chars ≈ 2k tokens = granite's ctx window
# (embed_full_reembed S6, 2026-09-06): the 1,450 long sections keep their
# tails visible instead of truncating at bge's 512-token/4000-char shape.
# H2 section composition itself is unchanged — only the window grew.
_SECTION_EMBED_CAP = 8000

# Path prefix (under findata/) -> doc_type. Order matters: longer prefixes
# first so 'Super_Sectors' isn't shadowed by a hypothetical 'S' rule. The
# newsletter dirs map to distinct types so callers can filter per-publication.
_DOC_TYPE_BY_PREFIX = [
    ("Companies/", "company"),
    ("Sectors/", "sector"),
    ("Super_Sectors/", "super_sector"),
    ("References/Papers/", "paper"),
    ("The_Chatter/", "chatter"),
    ("Points_And_Figures/", "points_and_figures"),
    ("The_PlotLines/", "plotlines"),
    ("Misc/", "misc"),
]

# Files / dirs to skip. images/ holds OCR artefacts; image_map.md is an image
# manifest, not prose. Both would inject noise (base64-ish alt text, paths)
# into the index.
_SKIP_PARTS = {"images"}
_SKIP_NAMES = {"image_map.md", "_pending_triage_report.md"}

# Regexes for stripping non-prose noise from newsletter bodies (which lack
# frontmatter and wrap content in HTML divs / OCR image embeds).
_HTML_DIV_OPEN = re.compile(r"<div[^>]*>")
_IMG_EMBED = re.compile(r"!\[\[[^\]]*\]\]")
_HTML_IMG_TAG = re.compile(r"<img[^>]*/?>")
_H1_TITLE = re.compile(r"^#\s+(.+?)\s*$", re.M)
# P2 perf: compiled whitespace-collapse (was inline re.sub per call in _clean_body).
_WS_RE = re.compile(r"\s+")


def _doc_type_for(rel_path: Path) -> str | None:
    """Map a findata-relative path to its doc_type, or None if unmapped."""
    rel = rel_path.as_posix()  # forward slashes for prefix matching
    for prefix, dtype in _DOC_TYPE_BY_PREFIX:
        if rel.startswith(prefix):
            return dtype
    return None


def _clean_body(body: str) -> str:
    """Drop non-prose noise (HTML wrappers, image embeds) and collapse
    whitespace. Applied to newsletter bodies (entity notes rarely have these)."""
    body = _HTML_DIV_OPEN.sub("", body)
    body = _IMG_EMBED.sub("", body)
    body = _HTML_IMG_TAG.sub("", body)
    return _WS_RE.sub(" ", body).strip()


def _newsletter_title(text: str) -> str:
    """Extract the H1 title from a newsletter file (e.g.
    '# The Chatter: Anchor and Ambitions' -> 'The Chatter: Anchor and
    Ambitions'). Falls back to the filename stem."""
    m = _H1_TITLE.search(text)
    return m.group(1).strip() if m else ""


# Embedding resolution (notes_gemma_adoption S2, 2026-10-08): the notes
# surface adopts the embeddinggemma sidecar as PRIMARY (the extended-bank
# winner, hy_gemma_enriched 41/75) with the legacy in-process model as
# failsafe for indexes that were never gemma-stamped. A gemma-stamped
# notes index REFUSES a non-gemma rebuild at the write path
# (guard_gemma_stamp semantics — the notes vectors are banked in
# embed_cache under the gemma label; silently repopulating them with
# another model would serve a wrong vector space). The QUERY side follows
# the stored stamp, not the env. Env: NOTES_EMBEDDER=auto|gemma|granite.
NOTES_EMBEDDER_ENV = "NOTES_EMBEDDER"
DELTA_FULL_FALLBACK_THRESHOLD = float(os.environ.get("NOTES_DELTA_FULL_FALLBACK_THRESHOLD", "0.8"))

_PSEUDO_DIMS = 64

_pseudo_warned = False


def resolve_embedder() -> tuple[Callable[[str], list[float]], int, str]:
    """Index-side embedder: (embed_fn(text) -> list[float], dims, model_label).

    Gemma sidecar when reachable (adoption default), else the legacy
    in-process resolver (granite model, pseudo fallback) with the usual
    warnings — the STAMP GUARD at the write path decides whether that
    failsafe may actually run (a gemma-stamped index refuses it).
    Resolved once per rebuild and threaded through _collect_rows; the
    label is recorded in the stats report.
    """
    mode = os.environ.get(NOTES_EMBEDDER_ENV, "auto").strip().lower()
    from helpers.core import gemma_embedder

    if mode in ("auto", "gemma") and gemma_embedder.available():
        return (
            gemma_embedder.embed_document,
            gemma_embedder.DIM,
            gemma_embedder.MODEL_LABEL,
        )
    if mode == "gemma":
        print(
            "WARNING: NOTES_EMBEDDER=gemma but the sidecar is down; "
            "resolving the failsafe (the stamp guard still applies at write time)",
            file=sys.stderr,
            flush=True,
        )
    global _pseudo_warned
    fn, dims, label, _pseudo_warned = rbc.resolve_embedder(_pseudo_warned, _PSEUDO_DIMS)
    return fn, dims, label


def query_embedder(
    model_label: str | None = None,
) -> tuple[Callable[[str], list[float]], int]:
    """Query-side counterpart for hybrid search (app.py, note_query.py).

    Backend follows the INDEX STAMP, not the env: a gemma-stamped index
    must be queried with gemma even when NOTES_EMBEDDER asks for granite
    — anything else is a zip-truncated cosine. Callers pass the stored
    stamp (db_meta.note_embed_model / _stored_note_model); None (legacy
    unstamped index) keeps the in-process resolution. Callers further
    gate on stored_embed_dims(), so a stamp/dims disagreement still
    degrades to BM25-only instead of garbage."""
    from helpers.core import gemma_embedder

    if model_label == gemma_embedder.MODEL_LABEL:
        if not gemma_embedder.available():
            raise RuntimeError(
                "notes index is gemma-stamped but the sidecar is down — "
                "start it (make gemma-server) or the semantic leg degrades to BM25"
            )
        return gemma_embedder.embed_query, gemma_embedder.DIM

    from helpers.core import local_embedder

    if local_embedder.available():
        return local_embedder.embed_query, local_embedder.DIM

    def _pseudo(text: str) -> list[float]:
        from helpers.graph.embeddings import _pseudo_embedding

        return _pseudo_embedding(text, _PSEUDO_DIMS)

    return _pseudo, _PSEUDO_DIMS


def stored_embed_dims(conn) -> int | None:
    """Dims of the first stored note_search embedding (source of truth), or
    None when the index is empty/unembedded.

    Hybrid-search gate: the query vector must share the vector space of the
    STORED rows, whatever model produced them (e.g. index built with bge-384,
    query side now resolving to pseudo-64 because the model file is gone).
    A mismatch means every cosine — KNN or the Python fallback — is zip-
    truncated garbage, so the caller degrades to BM25-only instead."""
    try:
        row = conn.execute(
            "SELECT embedding FROM note_search "
            "WHERE embedding IS NOT NULL AND embedding != '' LIMIT 1"
        ).fetchone()
    except Exception:
        return None
    if not row or not row[0]:
        return None
    vec = load_vec(row[0])
    return len(vec) if vec else None


def _default_embed(text: str) -> list[float]:
    """Default per-doc embedder: whatever resolve_embedder() picks. Kept as a
    named function for tests and external callers."""
    fn, _dims, _label = resolve_embedder()
    return fn(text)


def _noop_embed(_text: str) -> list[float]:
    """--check stallion: the freshness verdict is a content-hash compare and
    never reads embeddings — with sectioning (~16k rows) embedding every row
    per check was all cost / zero signal, and a cold sidecar turned a check
    into a minutes-long full embed. Returns an empty vector so
    ``_embedding_json`` stores None. Apply path uses the real embedder."""
    return []


# --- Q3 vector cache (§4.4 of the local_embeddings proposal) -----------------
# Measured 2026-08-20: with the real bge model a FULL note_search refresh
# costs minutes of CPU (maint step 6 rebuilds full every run), busting the
# maint budget. Remedy per the proposal: a (sha256(text), model) -> vector
# cache so unchanged docs never re-embed. It lives in the vec SIDECAR
# (<db>_vec.db, schema vecdb) — derived, snapshot-excluded, lazily rebuilt
# state, exactly like the DuckDB vector mirror; a new table in research.db
# would collide with the schema-drift guards and DuckDB scanner expectations.
# Extracted to helpers/core/embed_cache.py (2026-08-21) when the company-
# embeddings populate became the second consumer; the sidecar table keeps
# its note_search_emb_cache name (renaming would orphan warm caches).
from helpers.core.embed_cache import CachedEmbed  # noqa: E402
from helpers.core.vec_codec import load_vec, pack_f32  # noqa: E402


def _embedding_text(title: str, sector: str, section_title: str, content: str) -> str:
    """Section-level embedding text basis — MUST stay identical across the
    per-doc and batch paths or the pooled cache keys diverge.

    notes_gemma_adoption S2 (2026-10-08): the embeddinggemma query-side
    contract — a task-prefixed composition. This string is byte-identical
    to the trial arm that won the extended bank (hy_gemma_enriched 41/75)
    AND to helpers/maintenance/seed_note_gemma_cache.py, so the seeded
    cache (17,263 vectors banked from the definitive 4-hour npz) hits
    with zero re-embeds. Doc-side rows use the bare document form; the
    query side adds its own instruction prefix (gemma_embedder.embed_query).
    """
    return f"title: {title} | text: {sector} — {section_title}\n{content[:_SECTION_EMBED_CAP]}"


def _embedding_f32(
    embed_fn, title: str, sector: str, section_title: str, content: str
) -> bytes | None:
    """Embed one section row and pack to an f32 BLOB, or None on failure."""
    try:
        vec = embed_fn(_embedding_text(title, sector, section_title, content))
    except Exception:  # noqa: S110  # best-effort; missing rows stay searchable
        return None
    if not vec:
        return None
    return pack_f32(vec)


def _iter_findata_docs():
    """Yield (doc_type, abs_path, rel_path) for every indexable markdown doc."""
    for p in sorted(FINDATA.rglob("*.md")):
        if any(part in _SKIP_PARTS for part in p.parts):
            continue
        if p.name in _SKIP_NAMES:
            continue
        rel = p.relative_to(FINDATA)
        dtype = _doc_type_for(rel)
        if dtype is None:
            continue  # unmapped area (e.g. a stray top-level file)
        yield dtype, p, rel


# --- Edge-context enrichment (notes_gemma_adoption S2, 2026-10-08) ----------
# Production port of the trial winner's composition
# (bench_data/embgemma2/notes_build_enriched.py: rare-first, cap 900,
# per-rel 8 — the exact shape the extended bank scored 41/75).
# edge_context is INDEXED FTS text: the company's accepted graph relations
# as discriminative lexical segments, rare relations first so truncation
# pressure can't eat them. vector-basis enrichment was REJECTED (§6.4) —
# edges stay lexical-only.
_CTX_CAP = 900
_CTX_PER_REL = 8
_CTX_SEG_ORDER = (
    "group",
    "competitor",
    "supplier",
    "customer",
    "parent",
    "subsidiaries",
)


def _edge_ctx_maps(conn) -> tuple[dict[str, str], dict[str, str]]:
    """(ticker_by_name, edge_context_by_name) for company docs, from the
    accepted graph_edges + entities. Byte-equivalent to the trial
    builder (notes_build_enriched.collect + context_for). Hermetic dbs
    without the substrate (entities/graph_edges) enrich to empty — the
    pre-adoption behavior, never a rebuild failure."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "entities" not in have or "graph_edges" not in have:
        return {}, {}

    from collections import defaultdict

    norm: dict[str, str] = {}
    ticker: dict[str, str] = {}
    for name, normalized_name, tick in conn.execute(
        "SELECT name, normalized_name, ticker FROM entities WHERE entity_type='company'"
    ):
        norm[name] = normalized_name
        ticker[normalized_name] = tick or ""

    def collect(etype: str, flip: bool = False) -> dict[str, list[str]]:
        m: dict[str, list[str]] = defaultdict(list)
        for s, t in conn.execute(
            "SELECT source, target FROM graph_edges WHERE edge_type=?", (etype,)
        ):
            s, t = norm.get(s), norm.get(t)
            if s is None or t is None:
                continue
            a, b = (t, s) if flip else (s, t)
            m[a].append(b)
        return m

    rel = {
        "parent": collect("subsidiary_of"),
        "subsidiaries": collect("subsidiary_of", flip=True),
        "competitor": collect("competes_with"),
        "supplier": collect("supplier_to", flip=True),
        "customer": collect("supplier_to"),
        "group": collect("same_group"),
    }

    ctx: dict[str, str] = {}
    for title in ticker:
        bits: list[str] = []
        for label in _CTX_SEG_ORDER:
            others = rel[label].get(title, [])
            if others:
                bits.append(f"{label}: {', '.join(sorted(set(others))[:_CTX_PER_REL])}")
        ctx[title] = ("; ".join(bits))[:_CTX_CAP]
    return ticker, ctx


def _carry_row(
    row: tuple,
    dtype: str,
    rel_posix: str,
    ent_by_path: dict[str, tuple[str, str | None, str, str]],
) -> bool:
    """P2.2: can the stored note_search row be carried verbatim?

    Entity docs take title/sector from the entities table, so they must
    also match their current entities-row — a DB-side rename/reclassify
    without touching the file returns False and gets reprocessed (the
    content-hash diff then upserts it instead of carrying staleness).
    """
    if dtype in ("company", "sector", "super_sector"):
        norm, sec, tick, ctx = ent_by_path.get(rel_posix, ("", None, "", ""))
        # ticker/edge_context must match too — a graph_edges change without a
        # file touch must never carry stale enrichment (notes_gemma_adoption S2).
        return (norm or "") == row[2] and (sec or "") == row[3] and row[8] == tick and row[9] == ctx
    return True


def _emit_row(
    rows: list[tuple],
    deferred: list[tuple[int, str]] | None,
    dtype: str,
    rel_posix: str,
    title: str,
    sector: str,
    section_title: str,
    anchor: str,
    body: str,
    embed_fn,
    ticker: str = "",
    edge_context: str = "",
) -> None:
    """Append one SECTION row — single emission point for both modes.

    Two-phase mode (``deferred`` is a list): row gets a None embedding and
    (row_index, text) lands in the caller's deferred list for the batch
    embed pass. Per-doc mode: embedding computed inline via embed_fn.
    ticker/edge_context are note-level enrichment columns (identical for
    every section of a doc — notes_gemma_adoption S2)."""
    if deferred is not None:
        rows.append(
            (
                dtype,
                rel_posix,
                title,
                sector,
                body,
                None,
                section_title,
                anchor,
                ticker,
                edge_context,
            )
        )
        deferred.append((len(rows) - 1, _embedding_text(title, sector, section_title, body)))
    else:
        rows.append(
            (
                dtype,
                rel_posix,
                title,
                sector,
                body,
                _embedding_f32(embed_fn, title, sector, section_title, body),
                section_title,
                anchor,
                ticker,
                edge_context,
            )
        )


def _note_sections(text: str, entity_doc: bool) -> list[tuple[str, int, str]]:
    """Split a note into (section_title, anchor_line, body) chunks on H2
    headers — the exact rebuild_doc_search._split_sections semantics
    (deeper headings belong to the parent; the preamble is its own chunk).
    Newsletters split BEFORE _clean_body (its whitespace collapse would
    break the '^## ' prefix match applied afterwards)."""
    from helpers.maintenance.rebuild_doc_search import _split_sections

    if entity_doc:
        return _split_sections(text)
    return [(sec, anchor, _clean_body(body)) for sec, anchor, body in _split_sections(text)]


def _try_carry(
    rel_posix: str,
    abs_path,
    dtype: str,
    reuse: dict[str, tuple[float, list[tuple]]],
    ent_by_path: dict[str, tuple[str, str | None, str, str]],
    carried: set[str] | None,
) -> bool:
    """P2.2 verbatim-carry attempt: the stored rows carry over when the
    file's mtime is untouched AND every row's entity title/sector still
    match (a DB-side rename/reclassify must never carry stale even when
    the file's mtime is)."""
    try:
        mtime = abs_path.stat().st_mtime
    except OSError:
        return False
    if mtime != reuse[rel_posix][0]:
        return False
    doc_rows = reuse[rel_posix][1]
    if not all(_carry_row(row, dtype, rel_posix, ent_by_path) for row in doc_rows):
        return False
    if carried is not None:
        carried.add(rel_posix)
    return True


def _collect_rows(
    conn,
    embed_fn=None,
    reuse: dict[str, tuple[float, list[tuple]]] | None = None,
    carried: set[str] | None = None,
    deferred: list[tuple[int, str]] | None = None,
) -> tuple[list[tuple], dict[str, Path]]:
    """Collect one row per doc: (dtype, rel_path, title, sector,
    body, embedding_json).

    Also returns the abs_path of every doc it walked, keyed by the same
    ``findata/<rel>`` path used in the rows. The caller needs those paths
    for the meta fingerprint; returning them here is what lets the rebuild
    do ONE tree walk and ONE fingerprint pass instead of three of each
    (S1, quadratic_regex_sweep_and_cleanups).

    ``deferred`` switches embedding to two-phase batch mode: rows are
    collected with a None embedding and (row_index, text) pairs appended
    to the caller's list — the caller then batch-embeds via
    cached_embed_batch (pinned pool; parallel_cold_embed proposal) and
    patches the rows. embed_fn is unused in that mode. Reuse-carried rows
    are untouched by deferral (they bring their old embedding)."""
    """Build the full FTS row set by reading files + one bulk entity lookup.

    Returns (rows, doc_paths): a list of (doc_type, file_path, title, sector,
    content, embedding) tuples — embedding is a JSON string (or None if
    embedding failed/unavailable) — and a file_path -> abs_path map for the
    same docs. Entity docs (company/sector/super_sector) get their canonical title +
    sector_classification from the entities table via a single file_path->row
    map (avoids N+1). Newsletters have no entity row; their title is the H1.

    P2.2 fast path (incremental no-op cycles): ``reuse`` maps file_path to
    (stored_mtime, existing row tuple). When the file's stat mtime matches,
    the stored row is carried over VERBATIM — no read, no body clean, no
    cache lookup, no vector JSON round-trip (the stored embedding is already
    correct for unchanged content); the path is recorded in ``carried`` so
    the diff loop can skip re-hashing it. Entity docs additionally verify
    their entities-table title/sector, so a DB-side rename/reclassify is
    never carried stale even when the file's mtime is untouched. mtime is
    the change key on this path otherwise (same-mtime content edits are
    the full rebuild's job — the non-incremental mode stays the
    self-healing convergence pass).
    """
    embed_fn = embed_fn or _default_embed
    # Bulk entity lookup: file_path -> (title via normalized_name, sector).
    # title fallback chain: entities.title doesn't exist as a column; the
    # note's YAML title is human form. Use normalized_name (the DB key) as the
    # FTS title for entity docs — it's the resolvable handle the API/graph use.
    ent_by_path: dict[str, tuple[str, str | None, str, str]] = {}
    ticker_map, ctx_map = _edge_ctx_maps(conn)
    for r in conn.execute(
        "SELECT file_path, normalized_name, sector_classification "
        "FROM entities WHERE file_path IS NOT NULL"
    ):
        norm = r["normalized_name"] or ""
        ent_by_path[r["file_path"]] = (
            norm,
            r["sector_classification"],
            ticker_map.get(norm, ""),
            ctx_map.get(norm, ""),
        )

    rows = []
    doc_paths: dict[str, Path] = {}
    for dtype, abs_path, rel in _iter_findata_docs():
        rel_posix = f"findata/{rel.as_posix()}"
        if reuse is not None and rel_posix in reuse:
            if _try_carry(rel_posix, abs_path, dtype, reuse, ent_by_path, carried):
                rows.extend(reuse[rel_posix][1])
                doc_paths[rel_posix] = abs_path
                continue
        try:
            text = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        doc_paths[rel_posix] = abs_path
        sector = ""
        ticker = ctx = ""
        if dtype in ("company", "sector", "super_sector"):
            fm_title, body = _strip_frontmatter(text)
            norm_name, sector, ticker, ctx = ent_by_path.get(rel_posix, ("", None, "", ""))
            # Prefer the DB normalized_name (resolvable handle); fall back to
            # the YAML title if the entity isn't in the DB (shouldn't happen
            # for entity docs, but be defensive).
            title = norm_name or fm_title or ""
            chunks = _note_sections(body, entity_doc=True)
        else:
            # Newsletter: no frontmatter, no entity row. Title = H1.
            title = _newsletter_title(text) or abs_path.stem
            chunks = _note_sections(text, entity_doc=False)
        for section_title, anchor, sec_body in chunks:
            _emit_row(
                rows,
                deferred,
                dtype,
                rel_posix,
                title,
                sector or "",
                section_title,
                str(anchor),
                sec_body.strip(),
                embed_fn,
                ticker,
                ctx,
            )
    return rows, doc_paths


# P2.1: incremental meta table — stores per-file fingerprint to avoid
# re-reading/indexing unchanged docs. Populated on full rebuild, consulted
# on incremental rebuild.
NOTE_SEARCH_META_DDL = (
    "CREATE TABLE IF NOT EXISTS note_search_meta ("
    " file_path TEXT PRIMARY KEY,"
    " mtime REAL NOT NULL,"
    " content_hash TEXT NOT NULL"
    ")"
)


def _rows_by_path(rows: list[tuple]) -> dict[str, list[tuple]]:
    """Group section rows by file_path — the FILE stays the diff/fingerprint
    unit (note_search_meta stays file-keyed); only rows multiply."""
    grouped: dict[str, list[tuple]] = {}
    for r in rows:
        grouped.setdefault(r[1], []).append(r)
    return grouped


def vec_row_key(row: tuple) -> str:
    """Composite vector-mirror/matrix key for a section row: "{file_path}#{anchor}".
    The FILE must not contain '#' (findata paths don't) — one separator,
    unambiguous split."""
    return f"{row[1]}#{row[7]}"


def _file_fingerprint(abs_path: Path, title: str, sector: str, content: str) -> tuple[float, str]:
    """Return (mtime, hash) for incremental check (P2.1).

    Hash covers title+sector+content so entity DB changes (sector reclass)
    invalidate even when file mtime is unchanged.  P2 perf: hashlib moved to
    module-level import (was per-file).
    """
    try:
        mtime = abs_path.stat().st_mtime
    except OSError:
        mtime = 0.0
    # Fast hash — blake2b over title|sector|content (first 8 hex chars enough for change detection)
    h = hashlib.blake2b(f"{title}\x00{sector}\x00{content}".encode(), digest_size=8).hexdigest()
    return mtime, h


def _migrate_schema(conn) -> bool:
    """Drop a stale (pre-sectioning or pre-embedding) note_search so the new
    DDL applies. FTS5 virtual tables can't ALTER TABLE ADD COLUMN, so the
    sectioning columns require DROP + recreate. Since the rebuild fully
    repopulates the table every run (DELETE + reinsert), dropping is safe —
    the shadow tables are recreated by CREATE VIRTUAL TABLE.

    Returns True if a migration (drop) happened, else False.
    """
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='note_search'"
    ).fetchone()
    if not sql:
        return False  # no table yet — fresh create will have the new schema
    if all(name in sql[0] for name in ("section_title", "embedding", "ticker", "edge_context")):
        return False  # already current
    conn.execute("DROP TABLE note_search")
    return True


def _refresh_embed_matrix(conn) -> int | None:  # type: ignore[no-untyped-def]
    """S2d (corpus_embeddings_scaling): best-effort refresh of the aligned
    f32 matrix (memory/embed_matrix.f32) after note_search embeddings move.
    Same derived-state class as the vector mirror — rebuilt here, never
    load-bearing; any failure downgrades to a one-line stderr warning (the
    search-side staleness gate falls back to the Python cosine, not to
    stale matrix results).

    bulk_data_lanes S3: the row build routes through
    ``embed_matrix.matrix_from_rows`` (BLOB-native frombuffer; TEXT
    fallback via vec_codec.load_vec). Before this, a raw ``json.loads``
    reader silently died on every post-#223 BLOB and returned None —
    freezing the matrix at pre-migration content with no signal.
    """
    try:
        from helpers.core.embed_matrix import (
            EmbedMatrixStore,
            group_note_ranges,
            matrix_from_rows,
        )

        # Pre-sectioning tables (the deploy gap before the sectioned rebuild
        # runs) have no anchor column — key those by bare file_path.
        has_anchor = conn.execute(
            "SELECT 1 FROM pragma_table_info('note_search') WHERE name = 'anchor'"
        ).fetchone()
        key_expr = "file_path || '#' || anchor" if has_anchor else "file_path"
        # Extra columns feed the path-level note_ranges grouping (#450
        # condition b): doc_type/title let the matrix lane filter and label
        # without a second SQL round-trip.
        rows = conn.execute(
            f"SELECT {key_expr} AS row_key, file_path, doc_type, title, embedding "  # noqa: S608  # key_expr is a schema-conditional constant
            "FROM note_search WHERE embedding IS NOT NULL "
            "ORDER BY file_path" + (", anchor" if has_anchor else "")
        ).fetchall()
        if not rows:
            return None
        matrix_rows = [(r[0], r[4]) for r in rows]
        ids, emb = matrix_from_rows(matrix_rows)
        meta_by_id = {r[0]: (r[1], r[2], r[3]) for r in rows}
        note_ranges = group_note_ranges(ids, meta_by_id)
        extra = {
            "note_ranges_version": 1,
            "note_ranges": note_ranges,
        }
        return EmbedMatrixStore().refresh(ids, emb, extra_meta=extra)["rewritten"]
    except Exception as e:  # noqa: BLE001  # matrix refresh is best-effort, never gate the rebuild
        print(f"[notes] warn: embed_matrix refresh skipped ({e})", file=sys.stderr)
        return None


def _stamp_note_model(conn, model_label: str) -> None:
    """Record the note_search embedding model in db_meta (A1, apply path only).

    note_search rows carry no model column, so db_meta is the only SQL-side
    home; query.py::_is_warm compares it against the DuckDB _build_meta
    stamp to catch same-dims model swaps (a dims probe alone can't see a
    384->384 swap). Never called from --check: the stamp must describe the
    table's CONTENT, and --check writes no rows.
    """
    conn.execute("CREATE TABLE IF NOT EXISTS db_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(
        "INSERT OR REPLACE INTO db_meta(key, value) VALUES ('note_embed_model', ?)",
        (model_label,),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# DuckDB-native sidecar (note_search_carve_out S1, 2026-11-15)
# --------------------------------------------------------------------------- #
# Same row shape as the legacy FTS5 store; `searchtext` is the composed FTS
# field (title + sector + content + section_title + ticker + edge_context +
# doc_type) — DuckDB native `create_fts_index` indexes ONE text column. The
# cosine leg reads `embedding` (identical f32 BLOB codec) from the same rows.
NOTE_DUCKDB_DDL = """
CREATE TABLE IF NOT EXISTS note_search (
  id BIGINT PRIMARY KEY,
  doc_type VARCHAR, file_path VARCHAR,
  title VARCHAR, sector VARCHAR, content VARCHAR, embedding BLOB,
  section_title VARCHAR, anchor VARCHAR, ticker VARCHAR, edge_context VARCHAR,
  searchtext VARCHAR
);
"""

NOTE_DUCKDB_META_DDL = """
CREATE TABLE IF NOT EXISTS note_search_meta (
  file_path VARCHAR PRIMARY KEY, mtime DOUBLE, content_hash VARCHAR
);
"""

NOTE_DUCKDB_INFO_DDL = """
CREATE TABLE IF NOT EXISTS note_search_info (key VARCHAR PRIMARY KEY, value VARCHAR);
"""


def _compose_searchtext(row: tuple) -> str:
    """The composed native-FTS field for a stored row ("-joined).

    Legacy FTS5 indexes every note_search column except file_path/embedding/
    anchor; the composed field covers the same token set.
    """
    doc_type, _fp, title, sector, content, _emb, section_title, _anchor, ticker, edge_context = row
    return " ".join(
        s for s in (doc_type, title, sector, content, section_title, ticker, edge_context) if s
    )


def _text_hash(abs_path: Path) -> str | None:
    """Raw-file content hash (blake2b-8 hex) — the meta identity of a file."""
    try:
        data = abs_path.read_bytes()
    except OSError:
        return None
    return hashlib.blake2b(data, digest_size=8).hexdigest()


def _read_note_info(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM note_search_info WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _read_note_meta(conn) -> dict[str, tuple[float, str]]:
    try:
        return {
            r[0]: (r[1], r[2])
            for r in conn.execute(
                "SELECT file_path, mtime, content_hash FROM note_search_meta"
            ).fetchall()
        }
    except Exception:  # noqa: BLE001
        return {}


def rebuild_note_duckdb(  # noqa: C901  # full duckdb rebuild: stage ladder
    db_path: Path | str | None = None,
    *,
    write: bool = True,
    embed_fn=None,
    incremental: bool = True,
) -> dict:
    """Build/rebuild the DuckDB-native note_search store (S1).

    Reuses the engine-agnostic walk/section pipeline (``_iter_findata_docs``
    + ``_collect_rows``) against the research.db connection for the entity
    lookups; writes one ``note_search`` table + meta/info stamp tables, then
    builds the native FTS index over ``searchtext``. The embed cache lives
    in this sidecar (duckdb host conn == cache conn, S0 fold).
    Incremental carry (P2.1/P2.2): mtime fast path + content-hash diff, with a
    threshold fallback to a full replacement rebuild when the delta grows large.
    ``write=False`` (--check): freshness verdict only — no DDL, no writes,
    no embedder resolution, no entity lookups (hash-only verdict).
    """
    db_path = Path(db_path) if db_path is not None else NOTE_DUCKDB_DB
    stats: dict = {}

    meta_info: dict[str, tuple[float, str]] = {}
    for _dtype, abs_path, rel in _iter_findata_docs():
        chash = _text_hash(abs_path)
        if chash is None:
            continue
        rel_posix = f"findata/{rel.as_posix()}"
        try:
            mtime = abs_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        meta_info[rel_posix] = (mtime, chash)

    stats["total_files"] = len(meta_info)
    stats["total_docs"] = len(meta_info)
    stats["mode"] = "full"

    if not write:
        return _check_freshness_note_duckdb(meta_info, db_path, stats)

    conn = connect_note_db(db_path)
    research = None
    deferred: list[tuple[int, str]] | None = None
    try:
        conn.execute(NOTE_DUCKDB_DDL)
        conn.execute(NOTE_DUCKDB_META_DDL)
        conn.execute(NOTE_DUCKDB_INFO_DDL)

        embed_dims = _PSEUDO_DIMS
        model_label = None
        cache = None
        if embed_fn is None:
            embed_fn, embed_dims, model_label = resolve_embedder()
            stats["embed_model"] = model_label
            from helpers.core.gemma_embedder import guard_gemma_stamp

            guard_gemma_stamp(
                _read_note_info(conn, "embed_model"),
                model_label,
                os.environ.get(NOTES_EMBEDDER_ENV),
            )
            if model_label != f"dry-run-v{_PSEUDO_DIMS}":
                cache = CachedEmbed(embed_fn, model_label, conn, source="note")
                embed_fn = cache
                deferred = []
        else:
            embed_fn = embed_fn  # injected test embedder

        # P2.2 fast path: in incremental mode, preload the meta table and the
        # existing rows so _collect_rows can carry over mtime-unchanged files
        # without reading/cleaning/embedding them.
        existing: dict[str, tuple[float, str]] = {}
        reuse: dict[str, tuple[float, list[tuple]]] | None = None
        carried: set[str] | None = None
        stamp = _read_note_info(conn, "embed_model")
        _sm = _read_note_meta(conn)
        can_carry = (
            bool(incremental)
            and bool(_sm)
            and (model_label is None or stamp is None or model_label == stamp)
        )
        if can_carry:
            existing = _sm
            reuse = {}
            for r in conn.execute(
                "SELECT doc_type, file_path, title, sector, content, embedding, "
                "section_title, anchor, ticker, edge_context FROM note_search"
            ).fetchall():
                prev = existing.get(r[1])
                if prev is not None:
                    reuse.setdefault(r[1], (prev[0], []))[1].append(tuple(r))
            carried = set()

        # Entity-lookup host: the legacy sqlite rollback file when present
        # (tests repoint DEFAULT_DB), else the canonical DuckDB research store
        # (sqlite host deleted in build-route P4). A zero-byte tombstone
        # does not count as present.
        research = (
            connect(DEFAULT_DB)
            if (Path(DEFAULT_DB).exists() and Path(DEFAULT_DB).stat().st_size > 0)
            else connect()
        )
        rows, doc_paths = _collect_rows(
            research, embed_fn=embed_fn, reuse=reuse, carried=carried, deferred=deferred
        )
        if deferred is not None:
            from helpers.core import gemma_embedder, local_embedder
            from helpers.core.embed_cache import cached_embed_batch

            idxs = [i for i, text in deferred if text.strip()]
            texts = [text for _i, text in deferred if text.strip()]
            if model_label == gemma_embedder.MODEL_LABEL:

                def _gemma_batch(missing: list[str]) -> list[list[float]]:
                    return [gemma_embedder.embed_document(t) for t in missing]

                batch_fn = _gemma_batch
            else:
                batch_fn = local_embedder.embed_documents_parallel
            try:
                if model_label is None:
                    raise ValueError("model_label unresolved before batch embed")
                vecs, batch_stats = cached_embed_batch(
                    conn, texts, model_label, batch_fn, source="note"
                )
            except Exception as e:  # noqa: BLE001  # degrade -> same as legacy
                print(f"[notes] warn: batch embed failed ({e})", file=sys.stderr)
                vecs = []
                batch_stats = {"hits": 0, "misses": len(texts)}
            # vecs is aligned to the TEXTS batch order, not the row index:
            # patch by batch POSITION. The old vecs[i] (row index) misaligned
            # whenever deferral was partial — the incremental case, where
            # only the changed file's rows are deferred at non-zero row
            # indexes — so changed rows were silently left NULL-embedded
            # (searchable but unembeddable) until a full rebuild healed them.
            for pos, (i, _text) in enumerate(zip(idxs, texts)):
                if pos >= len(vecs):
                    continue
                vec = vecs[pos]
                if vec is None:
                    continue
                row = rows[i]
                rows[i] = row[:5] + (pack_f32(vec),) + row[6:]
            if cache is not None:
                # Report the BATCH stats, not the wrapper counters: batch mode
                # bypasses CachedEmbed.embed(), so cache.hits/misses stay 0
                # and the post-write report printed "0 hits, 0 misses" while
                # the batch actually embedded (2026-11-23 false "broke again"
                # alarm). Same shape as the legacy path's cstats below.
                stats["embed_cache_hits"] = batch_stats.get("hits", cache.hits)
                stats["embed_cache_misses"] = batch_stats.get("misses", cache.misses)

        all_rows = rows
        stats["total_rows"] = len(all_rows)
        # total_docs was seeded as the FILE count (:929); the summary line
        # prints it as "docs" — overwrite with the SECTION-row count and set
        # by_type so the breakdown isn't "()" (1403-docs false alarm,
        # 2026-11-23). total_files keeps the file count; the --check path
        # keeps its own file-count semantics (different contract there).
        stats["total_docs"] = len(all_rows)
        from collections import Counter

        stats["by_type"] = dict(Counter(r[0] for r in all_rows))
        stats["embedded"] = sum(1 for r in all_rows if r[5])

        # Current meta = file-content fingerprints (matches _write_note_store /
        # _check_freshness_note_duckdb scheme: _text_hash over file bytes).
        current_meta: dict[str, tuple[float, str]] = dict(meta_info)
        rows_by_path: dict[str, list[tuple]] = {}
        for r in all_rows:
            rows_by_path.setdefault(r[1], []).append(r)

        # Decide mode.
        if can_carry:
            deleted_files = sorted(set(existing) - set(current_meta))
            changed_files = []
            for rel_posix, (mtime, chash) in current_meta.items():
                prev = existing.get(rel_posix)
                if prev is None or prev[1] != chash:
                    changed_files.append(rel_posix)
            # Threshold fallback: if delta too large, fold carried into delta
            # and switch to full write path.
            touched = len(changed_files) + len(deleted_files)
            total = len(current_meta) or 1
            if total > 0 and (touched / total) >= DELTA_FULL_FALLBACK_THRESHOLD:
                # re-collect carried rows without reuse
                can_carry = False
                carried = None
                reuse = None
                # re-run collect without reuse (rows currently include carried
                # from reuse, which is fine; but changed detection now treats all
                # as changed). Force all current files as changed.
                changed_files = list(current_meta.keys())
                deleted_files = sorted(set(existing) - set(current_meta))
                # also mark carried (still present) as changed so they get
                # re-written with stable ids? For simplicity keep as-is.
            mode = "incremental" if can_carry else "full"
        else:
            deleted_files = []
            changed_files = list(current_meta.keys())
            mode = "full"

        stats["mode"] = mode

        if can_carry:
            # Delta write: remove deleted + changed files' rows, insert changed.
            for fp in deleted_files:
                conn.execute("DELETE FROM note_search WHERE file_path = ?", (fp,))
                conn.execute("DELETE FROM note_search_meta WHERE file_path = ?", (fp,))
            for fp in changed_files:
                conn.execute("DELETE FROM note_search WHERE file_path = ?", (fp,))
                doc_rows = rows_by_path.get(fp, [])
                if doc_rows:
                    conn.executemany(
                        "INSERT INTO note_search "
                        "(id, doc_type, file_path, title, sector, content, embedding, "
                        "section_title, anchor, ticker, edge_context, searchtext) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [(_stable_note_row_id(r), *r, _compose_searchtext(r)) for r in doc_rows],
                    )
                if fp in current_meta:
                    mtime, chash = current_meta[fp]
                    conn.execute(
                        "INSERT OR REPLACE INTO note_search_meta VALUES (?, ?, ?)",
                        (fp, mtime, chash),
                    )
            # Update meta for carried (already present) — no-op.
            # Stamp model + row_count.
            if model_label is not None:
                conn.executemany(
                    "INSERT OR REPLACE INTO note_search_info VALUES (?, ?)",
                    [
                        ("embed_model", model_label),
                        ("embed_dims", str(embed_dims)),
                        (
                            "row_count",
                            str(conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]),
                        ),
                    ],
                )
            # Rebuild FTS if any delta.
            if deleted_files or changed_files:
                try:
                    conn.execute("PRAGMA drop_fts_index('note_search')")
                except duckdb.Error:
                    pass
                conn.execute("PRAGMA create_fts_index('note_search', 'id', 'searchtext')")
                # A1/S2 parity with the legacy host path (see the full
                # branch note): mirror the same delta into the vector
                # sidecar + the aligned f32 matrix. Changed files are
                # prefix-deleted first so dropped sections leave no stale
                # vectors; carried rows are untouched (their embeddings
                # did not move). The matrix refresh is hash-gated —
                # unchanged rows are no-ops.
                stats["vec_rows"] = sync_vec_table(
                    conn,
                    embed_dims,
                    upsert_rows=[
                        (vec_row_key(r), r[5])
                        for fp in changed_files
                        for r in rows_by_path.get(fp, [])
                    ],
                    delete_files=list(changed_files) + list(deleted_files),
                )
                stats["matrix_rows"] = _refresh_embed_matrix(conn)
            stats["carried_files"] = len(current_meta) - len(changed_files)
            stats["changed_files"] = len(changed_files)
            stats["deleted_files"] = len(deleted_files)
        else:
            # Full replacement write.
            _write_note_store(conn, all_rows, meta_info, model_label, embed_dims)
            stats["carried_files"] = 0
            stats["changed_files"] = len(current_meta)
            stats["deleted_files"] = 0
            # A1/S2 parity with the legacy host path (added 2026-11-22,
            # search_lane_hnsw_s0 follow-up): the native core inherited
            # NEITHER the vector-mirror sync NOR the f32 matrix refresh —
            # only the legacy sqlite path ever synced, so a --full rebuilt
            # embeddings and left the sidecar/matrix untouched. full=True
            # re-mirrors the whole column; the matrix refresh is hash-gated.
            stats["vec_rows"] = sync_vec_table(conn, embed_dims, full=True)
            stats["matrix_rows"] = _refresh_embed_matrix(conn)

        stats["indexed"] = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
        if cache is not None:
            stats["embed_cache_state"] = cache.status_line()
        return stats
    finally:
        if research is not None:
            research.close()
        conn.close()


def _write_note_store(
    conn,
    all_rows: list[tuple],
    meta_info: dict[str, tuple[float, str]],
    model_label: str | None,
    embed_dims: int,
) -> None:
    """Replacement write: delete-all + insert rows/meta/info stamps, then
    rebuild the native FTS index (one-shot structure; drop+recreate covers
    both fresh and pre-existing stores)."""
    conn.execute("DELETE FROM note_search")
    conn.execute("DELETE FROM note_search_meta")
    if all_rows:
        conn.executemany(
            "INSERT INTO note_search "
            "(id, doc_type, file_path, title, sector, content, embedding, "
            "section_title, anchor, ticker, edge_context, searchtext) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, *r, _compose_searchtext(r)) for i, r in enumerate(all_rows)],
        )
    conn.executemany(
        "INSERT OR REPLACE INTO note_search_meta VALUES (?, ?, ?)",
        [(rel, mtime, chash) for rel, (mtime, chash) in meta_info.items()],
    )
    if model_label is not None:
        conn.executemany(
            "INSERT OR REPLACE INTO note_search_info VALUES (?, ?)",
            [
                ("embed_model", model_label),
                ("embed_dims", str(embed_dims)),
                ("row_count", str(len(all_rows))),
            ],
        )
    try:
        conn.execute("PRAGMA drop_fts_index('note_search')")
    except duckdb.Error:
        pass
    conn.execute("PRAGMA create_fts_index('note_search', 'id', 'searchtext')")


def _stable_note_row_id(row: tuple) -> int:
    """Stable per-section id: 47 masked blake2b bits of the row key.

    duckdb_rebuild_incremental_carry S3: the full writer's positional
    enumerate ids shift on any delta and collide with carried rows; ids
    are opaque join keys (FTS shadow docs.name), so only uniqueness
    matters. The 128-bit digest is MASKED to 47 bits (int64-safe for
    Arrow-batch inserts; the raw shift left 111 bits)."""
    return (
        int(
            hashlib.blake2b(
                f"note-row:{vec_row_key(row)}".encode("utf-8", errors="replace"),
                digest_size=16,
            ).hexdigest(),
            16,
        )
        & 0x7FFF_FFFF_FFFF
    )


def _check_freshness_note_duckdb(
    meta_info: dict[str, tuple[float, str]], db_path: Path, stats: dict
) -> dict:
    """Freshness verdict vs the stored DuckDB store (same doctrine as the
    legacy --check: content hashes; stale = new/changed/deleted). Mutates
    and returns ``stats``; the verdict is printed here (legacy contract:
    main() only maps index_stale to the exit code)."""
    stats["sections_carried"] = 0
    stats["embedded"] = 0
    try:
        conn = connect_note_db(db_path)
        try:
            stored_meta = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT file_path, mtime, content_hash FROM note_search_meta"
                ).fetchall()
            }
            stats["total_rows"] = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
        finally:
            conn.close()
    except Exception:  # noqa: S110  # store absent/unreadable: all files read as new
        stored_meta = {}
        stats["total_rows"] = 0
    on_disk = set(meta_info)
    stats["stale_new"] = sorted(fp for fp in on_disk if fp not in stored_meta)
    stats["stale_deleted"] = sorted(fp for fp in stored_meta if fp not in on_disk)
    stats["stale_changed"] = sorted(
        fp for fp in on_disk if fp in stored_meta and stored_meta[fp][1] != meta_info[fp][1]
    )
    stats["index_stale"] = bool(
        stats["stale_new"] or stats["stale_changed"] or stats["stale_deleted"]
    )
    stats["total_docs"] = len(on_disk)
    _print_staleness(stats)
    return stats


def rebuild(  # noqa: C901
    db_path: Path,
    write: bool = True,
    incremental: bool = False,
    embed_fn=None,
) -> dict:
    """Rebuild the note_search FTS index. Returns a stats dict."""
    if Path(db_path).suffix.lower() == ".duckdb":
        return rebuild_note_duckdb(db_path, write=write, embed_fn=embed_fn, incremental=incremental)
    from datetime import datetime

    from helpers.maintenance.maint_timing import current as _mt_timer

    conn = connect(db_path)
    stats: dict = {}
    _mt = _mt_timer()  # None outside a CLI run (tests): all timing below is a no-op
    try:
        migrated = _migrate_schema(conn)
        conn.execute(NOTE_SEARCH_DDL)
        conn.execute(NOTE_SEARCH_META_DDL)
        # Resolve the embedder once: real local model when available, pseudo
        # fallback otherwise. The resolved dims flow into the vector mirror
        # so the KNN table always matches the JSON column's vector space.
        # Internally-resolved embedders get the Q3 sidecar cache (unchanged
        # docs never re-embed); injected test embed_fn stay raw.
        embed_dims = _PSEUDO_DIMS
        cache = None
        model_label = None
        if embed_fn is None:
            if write:
                embed_fn, embed_dims, model_label = resolve_embedder()
                stats["embed_model"] = model_label
                # guard_gemma_stamp (notes_gemma_adoption S2): a gemma-stamped
                # notes index refuses a non-gemma rebuild — the vectors are
                # banked in embed_cache under the gemma label, and a fallback
                # rebuild would un-migrate the stamp AND serve a wrong vector
                # space. NOTES_EMBEDDER=granite is the explicit escape.
                from helpers.core.gemma_embedder import guard_gemma_stamp

                conn.execute(
                    "CREATE TABLE IF NOT EXISTS db_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                stored = conn.execute(
                    "SELECT value FROM db_meta WHERE key = 'note_embed_model'"
                ).fetchone()
                guard_gemma_stamp(
                    stored[0] if stored else None,
                    model_label,
                    os.environ.get(NOTES_EMBEDDER_ENV),
                )
                cache = (
                    # No automatic model-difference purge (2026-10-08): a
                    # prior-model row is rollback insurance, dead-text
                    # eviction is `make embed-gc`.
                    CachedEmbed(embed_fn, model_label, conn, source="note")
                    # Pseudo embedding is a hash — caching it would only bloat
                    # the sidecar; only the real model costs CPU per doc.
                    if (model_label != f"dry-run-v{_PSEUDO_DIMS}")
                    else None
                )
                if cache is not None:
                    embed_fn = cache
            else:
                # --check: verdict only (content-hash compare). Skip model
                # resolution, the sidecar cache and the batch embed — 2026-09-
                # 06 sectioning multiplied rows ~13x (1.3k -> 16k), and every
                # check re-embedded/mass-cache-looked them; a cold sidecar
                # made a check a full ~4-5 min embed.
                embed_fn = _noop_embed
        # P2.2 fast path: in incremental mode, preload the meta table and
        # the existing rows so _collect_rows can carry over mtime-unchanged
        # files without reading/cleaning/embedding them.
        existing: dict[str, tuple[float, str]] = {}
        reuse: dict[str, tuple[float, list[tuple]]] | None = None
        carried: set[str] | None = None
        if incremental:
            existing = {
                r[0]: (r[1], r[2])
                for r in conn.execute("SELECT file_path, mtime, content_hash FROM note_search_meta")
            }
            # Section rows: reuse maps file_path -> (mtime, [section rows]) —
            # a file carries over only when ALL its rows' entity title/sector
            # still match (_carry_row per row).
            reuse: dict[str, tuple[float, list[tuple]]] = {}
            for r in conn.execute(
                "SELECT doc_type, file_path, title, sector, content, embedding, "
                "section_title, anchor, ticker, edge_context FROM note_search"
            ):
                prev = existing.get(r[1])
                if prev is not None:
                    reuse.setdefault(r[1], (prev[0], []))[1].append(tuple(r))
            carried = set()
        # Two-phase batch mode (parallel_cold_embed proposal, 2026-08-29):
        # with the real model + cache, rows are collected WITHOUT
        # embeddings; the texts then go through cached_embed_batch ->
        # local_embedder.embed_documents_parallel (pinned spawn pool;
        # cold 16m13s -> ~4-5 min, warm cycles unchanged: ~0 misses means
        # the pool never spawns). Injected embed_fn (tests) and the pseudo
        # fallback keep the per-doc path.
        deferred: list[tuple[int, str]] | None = [] if cache is not None else None
        _walk_started = datetime.now()
        print(
            "[notes] phase: walking findata + collecting rows...",
            file=sys.stderr,
            flush=True,
        )
        rows, doc_paths = _collect_rows(
            conn, embed_fn=embed_fn, reuse=reuse, carried=carried, deferred=deferred
        )
        print(
            f"[notes] phase: collected {len(rows)} rows"
            + (f", {len(deferred or [])} to embed" if deferred is not None else ""),
            file=sys.stderr,
            flush=True,
        )
        if _mt:
            _mt.record_phase(
                "walk_collect", _walk_started, datetime.now(), extra=f"rows={len(rows)}"
            )
        if deferred is None:
            if cache is not None:
                stats["embed_cache_hits"] = cache.hits
                stats["embed_cache_misses"] = cache.misses
                if cache.dirty:
                    # Commit cache rows NOW, not with the later note_search
                    # transaction: --check returns before that transaction,
                    # and uncommitted inserts would roll back on close
                    # (observed in the warm measurement: hits=0 after a
                    # --check pre-warm). The cache is content-addressed, so
                    # committing early is safe even if the FTS write later
                    # fails.
                    conn.commit()
        else:
            from helpers.core import gemma_embedder, local_embedder
            from helpers.core.embed_cache import cached_embed_batch

            # Empty/whitespace texts stay un-embedded (same degrade as the
            # per-doc path's except-None) instead of poisoning the batch.
            idxs = [i for i, text in deferred if text.strip()]
            texts = [text for _i, text in deferred if text.strip()]
            if model_label is None:  # unreachable: batch mode implies resolve
                raise RuntimeError("batch embed without a model label")
            if model_label == gemma_embedder.MODEL_LABEL:
                # Sidecar batches are plain serial requests (the granite spawn
                # pool's process fan-out doesn't apply to an HTTP embedder);
                # steady-state is cache hits — the batch fn only runs for
                # genuinely new section bases (fresh ingests).
                def _gemma_batch(missing: list[str]) -> list[list[float]]:
                    return [gemma_embedder.embed_document(t) for t in missing]

                batch_fn: Callable[[list[str]], list[list[float]]] = _gemma_batch
            else:
                batch_fn = local_embedder.embed_documents_parallel
            print(
                f"[notes] phase: embedding {len(texts)} section bases...",
                file=sys.stderr,
                flush=True,
            )
            _embed_started = datetime.now()
            try:
                vec_list, cstats = cached_embed_batch(
                    conn,
                    texts,
                    model_label,
                    batch_fn,
                    source="note",
                )
                by_idx = dict(zip(idxs, vec_list))
                rows = [
                    r if i not in by_idx else r[:5] + (pack_f32(by_idx[i]),) + r[6:]
                    for i, r in enumerate(rows)
                ]
                stats["embed_cache_hits"] = cstats["hits"]
                stats["embed_cache_misses"] = cstats["misses"]
            except Exception as e:  # best-effort: a broken pool must never
                # break the rebuild — docs stay lexical-searchable (mirrors
                # _embedding_json's per-doc degrade, just coarser).
                print(
                    f"WARNING: batch embed failed ({e}); docs remain searchable without vectors",
                    file=sys.stderr,
                )
                stats["embed_cache_hits"] = 0
                stats["embed_cache_misses"] = len(deferred)
            if _mt:
                _mt.record_phase(
                    "embed_batch",
                    _embed_started,
                    datetime.now(),
                    extra=f"bases={len(texts)}",
                )

        # Per-doc_type counts for the report.
        from collections import Counter

        by_type = Counter(r[0] for r in rows)
        stats["by_type"] = dict(by_type)
        stats["total_docs"] = len(rows)
        stats["embedded"] = sum(1 for r in rows if r[5])
        stats["migrated"] = migrated

        # Freshness verdict (2026-08-26): exact diff of the on-disk corpus
        # vs the stored meta — same fingerprint semantics as the
        # incremental diff loop below (mtime + content hash over
        # title|sector|content), so --check reports exactly the drift an
        # incremental run would apply. Always computed (cheap: one stat +
        # one blake2b per doc); --check prints it and main() turns drift
        # into exit 1 (house --check gate doctrine, as rebuild_doc_search
        # / rebuild_script_search already do — note-search-check in the
        # advisory gate previously passed silently even when stale).
        stored_meta = existing or {
            r[0]: (r[1], r[2])
            for r in conn.execute("SELECT file_path, mtime, content_hash FROM note_search_meta")
        }
        rows_by_path = _rows_by_path(rows)
        # One fingerprint pass, fed by the paths _collect_rows already walked.
        # The staleness verdict, the full-branch meta refresh and the
        # incremental diff all read this dict — no second or third tree walk.
        current_meta: dict[str, tuple[float, str]] = {}
        for rel_posix, abs_path in doc_paths.items():
            doc_rows = rows_by_path.get(rel_posix)
            if not doc_rows:
                continue
            title, sector = doc_rows[0][2], doc_rows[0][3]
            joined = "\x00".join(r[4] for r in doc_rows)
            current_meta[rel_posix] = _file_fingerprint(abs_path, title, sector, joined)
        on_disk = set(current_meta)
        stale_new = sorted(fp for fp in on_disk if fp not in stored_meta)
        stale_deleted = sorted(fp for fp in stored_meta if fp not in on_disk)
        # Content-hash level: mtime is deliberately excluded from the
        # verdict (it is only the carry fast path) — shared index DBs
        # across git worktrees/checkouts see mtime skew on identical
        # content (2026-08-30). The hash covers title+sector+content, so
        # entity DB changes (sector reclass) still invalidate.
        stale_changed = sorted(
            fp for fp in on_disk if fp in stored_meta and stored_meta[fp][1] != current_meta[fp][1]
        )
        stats["stale_new"] = stale_new
        stats["stale_changed"] = stale_changed
        stats["stale_deleted"] = stale_deleted
        stats["index_stale"] = bool(stale_new or stale_changed or stale_deleted)

        if not write:
            print(f"(--check mode: would index {len(rows)} docs)", file=sys.stderr)
            _print_staleness(stats)
            return stats

        _write_started = datetime.now()
        if not incremental:
            # maint_full_zero_churn (F2 sibling): capture the pre-rebuild
            # content so the B4 bump below fires only when it actually
            # changed — the full branch bumped unconditionally, flipping
            # _is_warm and churning db_meta on every no-op maint-full cycle.
            from collections import Counter as _Counter

            # tuple() each row: sqlite3.Row never == a plain tuple, so the
            # multiset compare would report a phantom change every cycle.
            existing_rows = [
                tuple(r)
                for r in conn.execute(
                    "SELECT doc_type, file_path, title, sector, content, embedding, "
                    "section_title, anchor, ticker, edge_context FROM note_search"
                )
            ]
            content_changed = _Counter(existing_rows) != _Counter(rows)
            # Full rebuild inside one transaction: DELETE + executemany insert.
            with conn:
                conn.execute("DELETE FROM note_search")
                if rows:
                    conn.executemany(
                        "INSERT INTO note_search "
                        "(doc_type, file_path, title, sector, content, embedding, "
                        "section_title, anchor, ticker, edge_context) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                # Refresh meta for incremental next run
                conn.execute("DELETE FROM note_search_meta")
                meta_rows = [
                    (rel_posix, mtime, chash) for rel_posix, (mtime, chash) in current_meta.items()
                ]
                if meta_rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO note_search_meta (file_path, mtime, content_hash) VALUES (?, ?, ?)",
                        meta_rows,
                    )
            # Sanity: row count matches.
            n = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
            stats["indexed"] = n
            stats["mode"] = "full"
            # A1/S2: mirror the embedding column into the DuckDB vector
            # sidecar (after the FTS commit — sync is idempotent and
            # best-effort; the JSON column stays the source of truth).
            print("[notes] phase: syncing vector mirror...", file=sys.stderr, flush=True)
            stats["vec_rows"] = sync_vec_table(conn, embed_dims, full=True)
            # S2d: keep the aligned f32 matrix in step (hash-gated row rewrites)
            print("[notes] phase: refreshing f32 matrix...", file=sys.stderr, flush=True)
            stats["matrix_rows"] = _refresh_embed_matrix(conn)
            # B4 (sql_capability_unlocks): note_search is invisible to the
            # entities/graph_edges generation triggers (FTS5 can't carry
            # them), so the apply path bumps manually — a warm DuckDB whose
            # v_note_embeddings projection reads this table goes cold on the
            # next connect. ONLY when the rebuild actually changed content
            # (mirrors the incremental branch's to_upsert/to_delete guard).
            # --check/sidecar-only paths never reach here.
            # A1: the model stamp rides along (same-only-SQL-side-home rule).
            if model_label is not None:
                _stamp_note_model(conn, model_label)
            if content_changed:
                stats["generation_bumped"] = bump_generation(conn)
            if _mt:
                _mt.record_phase("write", _write_started, datetime.now())
            return stats
        else:
            # P2.1 incremental: diff against meta, only touch changed/deleted files
            # (existing / reuse / carried were preloaded above for the fast path)
            # Section rows: the FILE stays the diff unit — to_upsert carries a
            # file's full section-row list (a changed file re-emits all its
            # sections; unchanged section texts hit the content-hash embed
            # cache, so only genuinely changed sections cost CPU).
            seen_on_disk = set(rows_by_path.keys())
            to_upsert: list[tuple[list[tuple], float, str]] = []
            to_delete: list[str] = []
            # Also handle deleted files (in meta but not on disk)
            for fp in list(existing.keys()):
                if fp not in seen_on_disk:
                    to_delete.append(fp)
            # Re-iterate the collected file set (no second walk) to diff
            # fingerprints computed above.
            for rel_posix, (mtime, chash) in current_meta.items():
                prev = existing.get(rel_posix)
                if prev is not None and prev[1] == chash:
                    # Hash-only guard: an mtime drift with identical content
                    # (worktree/checkout skew) must NOT re-upsert — it would
                    # bump the DB generation and cool the warm DuckDB cache
                    # for no content change.
                    continue
                to_upsert.append((rows_by_path[rel_posix], mtime, chash))
            # Apply delta in one transaction
            with conn:
                for fp in to_delete:
                    conn.execute("DELETE FROM note_search WHERE file_path = ?", (fp,))
                    conn.execute("DELETE FROM note_search_meta WHERE file_path = ?", (fp,))
                for doc_rows, mtime, chash in to_upsert:
                    fpath = doc_rows[0][1]
                    # Whole-file replace: removed sections must not survive.
                    conn.execute("DELETE FROM note_search WHERE file_path = ?", (fpath,))
                    conn.executemany(
                        "INSERT INTO note_search (doc_type, file_path, title, sector, "
                        "content, embedding, section_title, anchor, ticker, edge_context) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        doc_rows,
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO note_search_meta (file_path, mtime, content_hash) VALUES (?, ?, ?)",
                        (fpath, mtime, chash),
                    )
            n = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
            stats["indexed"] = n
            stats["mode"] = "incremental"
            stats["upserts"] = len(to_upsert)
            stats["deletes"] = len(to_delete)
            if to_upsert or to_delete:
                # S3 (duckdb_rebuild_incremental_carry): the native FTS
                # shadow is one-shot - the delta above is invisible to
                # match_bm25 until the index is dropped + recreated.
                rbc.refresh_fts_shadow(conn, "note_search")
            # A1/S2: mirror the same delta into the vector sidecar. Keys are
            # composite "{file_path}#{anchor}" row keys; every upserted file
            # is prefix-deleted first so dropped sections leave no stale
            # vectors behind.
            stats["vec_rows"] = sync_vec_table(
                conn,
                embed_dims,
                upsert_rows=[
                    (vec_row_key(r), r[5]) for doc_rows, _m, _c in to_upsert for r in doc_rows
                ],
                # prefix delete per changed/deleted FILE (dropped sections
                # must not survive); exact delete_paths stays for callers
                # that know true row keys.
                delete_files=[doc_rows[0][1] for doc_rows, _m, _c in to_upsert] + to_delete,
            )
            # S2d: same delta through the aligned matrix (full refresh is
            # hash-gated — unchanged rows are no-ops; a delete changes the
            # id set and forces one clean rebuild).
            stats["matrix_rows"] = _refresh_embed_matrix(conn)
            # B4: same writer-side bump as the full branch, but only when the
            # incremental pass actually changed rows — an empty delta leaves
            # the generation (and the warm DuckDB) untouched.
            if to_upsert or to_delete:
                if model_label is not None:
                    _stamp_note_model(conn, model_label)
                stats["generation_bumped"] = bump_generation(conn)
            if _mt:
                _mt.record_phase("write", _write_started, datetime.now())
            return stats
    finally:
        conn.close()


def _print_staleness(stats: dict) -> None:
    """--check verdict: FRESH, or the drift breakdown + remediation
    (mirrors rebuild_doc_search / rebuild_script_search --check shape)."""
    rbc.print_staleness(
        stats,
        count_key="total_docs",
        unit="docs",
        refresh_cmd="python3 helpers/maintenance/rebuild_note_search.py",
    )


def _summary_line(stats: dict) -> str:
    by_type = stats.get("by_type", {})
    breakdown = ", ".join(f"{t}={by_type[t]}" for t in sorted(by_type))
    return f"note_search: {stats.get('total_docs', 0)} docs ({breakdown})"


def _default_db() -> str:
    """CLI default: the legacy sqlite rollback host when it still exists
    (tests patch DEFAULT_DB), else the canonical S1 native sidecar.

    A zero-byte tombstone (e.g. ``memory/research.db`` silently recreated
    by a stray ``sqlite3.connect`` after build-route P4 deleted the host)
    does NOT count as the host existing — treat it as absent so the
    canonical sidecar wins.
    """
    legacy = Path(DEFAULT_DB)
    if legacy.exists() and legacy.stat().st_size > 0:
        return str(legacy)
    return str(NOTE_DB)


def _resolve_db(db_arg: str) -> Path | None:
    """Anchor relative --db paths at the repo root; guard existence.

    Returns None (after printing the ERROR) when the DB is missing —
    run_rebuild_cli maps that to exit 1. Unlike the doc/script sidecars
    (created on first run), note_search reads research.db, which must
    already exist. Exception: a ``.duckdb`` target is the S1 sidecar
    (created on first run), so a missing file is fine.
    """
    db_path = Path(db_arg)
    if not db_path.is_absolute():
        db_path = _REPO_ROOT / db_path
    if not db_path.exists() and db_path.suffix.lower() != ".duckdb":
        print(f"ERROR: database not found: {db_path}", file=sys.stderr)
        return None
    return db_path


def main(argv: list[str] | None = None) -> int:
    return rbc.run_rebuild_cli(
        argv,
        rbc.RebuildCliSpec(
            description=__doc__.split("\n\n")[0],
            default_db=_default_db(),
            db_help=(
                "Path to the note_search store (default: memory/note_search.duckdb, "
                "S1 native sidecar). The legacy SQLite research.db host was deleted "
                "in build-route P4 — an explicit memory/research.db fails closed."
            ),
            check_help="Count indexable docs without writing (for CI / dry-run).",
            incremental_help="Incremental rebuild (only re-index changed/deleted files, P2.1).",
            full_help="Full rebuild: delete the sidecar and rebuild from scratch.",
            rebuild_fn=rebuild,
            summary=_summary_line,
            migrated_msg="(schema migrated: note_search recreated with embedding column)",
            stamp_table="db_meta",
            resolve_db=_resolve_db,
            handle_errors=False,
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
