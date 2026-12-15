#!/usr/bin/env python3
"""note_query — hybrid search over the `findata/**` vault notes.

Notes are the one index that had no CLI: the query legs lived inside
`search_tui.py` as TUI-lane adapters, which makes them unreachable from
a shell — useless for an agent session and for scripting. This module is
the canonical query surface; the TUI lane delegates here (TUI = the
interactive front door, not the implementation).

Two legs over the same rows in the note_search store (default:
`memory/note_search.duckdb` — the S1 sidecar; the legacy `research.db`
FTS5 host is reachable via `--db memory/research.db`):

- **bm25**: native DuckDB FTS `match_bm25` (sidecar) or FTS5
  `note_search` (legacy; porter tokens). Lexical precision — exact
  terms, tickers, metric names.
- **cosine**: the note semantic matrix (`memory/embed_matrix.f32` via
  `EmbedMatrixStore`) searched with `top_k`. Semantic recall — a query
  phrased differently from the note still lands.

Fused with RRF, keyed on ``(file_path, anchor)`` because one note has
many sections. Hits carry ``file_path:line`` so a caller can Read the
exact section — notes are real markdown, so the pointer is a text
locator, unlike convo_search's parquet rows.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from functools import lru_cache
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

REPO = _REPO
DEFAULT_DB = REPO / "memory/note_search.duckdb"
HEAD = 400
SEMANTIC_CANDIDATES = 200


Key = tuple[str, str]


def open_note_index(db_path):
    """Open the note_search store for queries; returns (conn, engine).

    Engine is ``"duckdb"`` for the S1 sidecar (``.duckdb``) and
    ``"sqlite"`` for the legacy research.db FTS5 host. Read-only in both
    cases. The native FTS extension is NOT loaded explicitly: DuckDB
    2.0.0 auto-loads core extensions on first use (verified 2026-11-16
    — ``duckdb_extensions()`` shows fts autoload/autoinstall, and the
    macro fallback path resolves without ``LOAD fts``; explicit LOAD
    costs ~34 ms per fresh connection).

    S2 note on the deliberate funnel exception: the ``.duckdb`` branch
    intentionally uses ``duckdb_lock.open_read_only`` (flock ``LOCK_SH``
    + the 2/10/48 s retry ladder) instead of ``connect_funnel``. The
    note sidecar is rebuilt by a long holder (multi-minute), and a
    plain funnel open would fail fast against it — a regression. The
    sidecar is a SEPARATE store from research.db; only research-store
    consumers take the ``FINDATA_RESEARCH_ENGINE`` funnel. Metadata
    probes (``_index_count_dims``/``_stored_note_model``) do route via
    the funnel so the opt-in selector applies there.
    """
    if str(db_path).endswith(".duckdb"):
        from helpers.misc.duckdb_lock import (
            _EXTENDED_RETRY_DELAYS_S,
            open_read_only,
        )

        # duckdb_long_holder_backoff: queue + 60 s / 3-retry ladder for a
        # reader arriving while a sidecar rebuild holds the file. Native
        # FTS stays auto-loaded (DuckDB 2.0.0) — no explicit LOAD (~34 ms).
        con = open_read_only(db_path, delays=_EXTENDED_RETRY_DELAYS_S)
        return con, "duckdb"
    from helpers.core.db import connect as db_connect

    return db_connect(Path(db_path), read_only=True, wal=False), "sqlite"


def _is_duckdb(conn) -> bool:
    """Engine check for the conn returned by :func:`open_note_index`.

    S2: delegates to the funnel's shared ``is_duckdb_conn`` so both the
    raw ``DuckDBPyConnection`` (sidecar backoff path) and the
    ``_DuckDBConn`` proxy (funnel path) are recognised with one rule.
    """
    from helpers.core.db_engine import is_duckdb_conn

    return is_duckdb_conn(conn)


def fts_safe(query: str) -> str:
    """Make a raw query safe for an FTS5 MATCH, degrading to OR-tokens.

    Bare hyphens and other punctuation parse as FTS5 column-filter syntax
    (``no such column: dup``); quoted tokens are the reliable form.
    """
    if re.fullmatch(r"[\w']+(?:\s+[\w']+)*", query.strip(), re.UNICODE):
        return query
    from helpers.core.db import connect as _db_connect

    try:
        probe = _db_connect(":memory:", wal=False)
        probe.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        probe.execute("SELECT * FROM t WHERE t MATCH ?", (query,))
        probe.close()
        return query
    except sqlite3.OperationalError:
        pass
    tokens = [t for t in re.findall(r"[\w']+", query) if t]
    if not tokens:
        return '""'
    return " OR ".join(f'"{t}"' for t in tokens)


def note_snippet(content: str, query: str) -> str:
    """A 32-word window of `content` centred on the first query token.

    Word-window rather than character offsets: note sections are prose,
    and matching on token-in-word (``revenue`` in ``revenues``) beats
    exact substring hits on the raw text.
    """
    tokens = re.findall(r"[\w']+", query.casefold())
    if not tokens or not content:
        return ""
    words = content.split()
    lowered = [w.casefold() for w in words]
    position = next(
        (i for token in tokens for i, word in enumerate(lowered) if token in word),
        0,
    )
    start = max(0, position - 8)
    return " ".join(words[start : start + 32])


def note_snippet_highlighted(content: str, query: str) -> str:
    """A 32-word window centred on the first query token, with matching
    tokens wrapped in <mark>…</mark>.

    DuckDB native FTS has no snippet()/highlight(); this restores the
    legacy FTS5 snippet() contract /api/search returns (marks + ellipsized
    edges). note_snippet stays plain for CLI/TUI surfaces.
    """
    tokens = re.findall(r"[\w']+", query.casefold())
    if not tokens or not content:
        return ""
    words = content.split()
    lowered = [w.casefold() for w in words]
    position = next(
        (i for token in tokens for i, word in enumerate(lowered) if token in word),
        0,
    )
    start = max(0, position - 8)
    window = words[start : start + 32]
    out = " ".join(
        f"<mark>{w}</mark>" if any(t in w.casefold() for t in tokens) else w for w in window
    )
    if start > 0:
        out = "… " + out
    if start + 32 < len(words):
        out = out + " …"
    return out


def search_notes_duckdb(  # noqa: C901  # search: topk/macro/fallback ladder
    conn,
    q: str,
    limit: int = 20,
    offset: int = 0,
    *,
    doc_type: str | None = None,
) -> tuple[list[tuple], int]:
    """DuckDB note_search sidecar candidate generation for /api/search.

    Returns (rows, total_count); rows carry the legacy FTS5 contract
    (doc_type, file_path, title, sector, embedding, score, highlighted
    snippet, section_title, anchor) so app.py's shared fusion builders run
    unchanged on both engines.

    Policy mirrors the legacy AND-first/OR-fill (deep-probe lesson,
    2026-09-06): the quoted-token AND expression is served first, the OR
    expression fills the remainder, deduped to NOTE level (best-scoring
    section per file_path — rows arrive score-desc, so first occurrence
    wins). total_count always counts the OR space, like the legacy route.
    """
    from helpers.core.duckdb_shared import fts_query_tokens_duckdb
    from helpers.maintenance.rebuild_doc_search import fts_match_expr
    from helpers.core.duckdb_shared import fts_topk, fts_topk_count

    or_expr = fts_match_expr(q)
    if not or_expr:
        return [], 0

    # Fast path: SQL top-k over the FTS postings (macro-free). The
    # blended score keeps docs matching ALL tokens on top (more term
    # summands), mirroring the legacy AND-first/OR-fill policy; the
    # count mirrors the legacy OR-space total. Falls back to the macro
    # block below when any token is unresolvable.
    where_extra = ""
    params_extra: list = []
    if doc_type:
        where_extra = " AND ss.doc_type = ?"
        params_extra.append(doc_type)
    rows_tk, mode = fts_topk(
        conn,
        fts_table="fts_main_note_search",
        base_table="note_search",
        tokens=fts_query_tokens_duckdb(q),  # fts_query_token_parity S1
        limit=1024,
        where_extra=where_extra,
        params_extra=params_extra,
    )
    if mode == "topk" and rows_tk is not None:
        total_count = (
            fts_topk_count(
                conn,
                fts_table="fts_main_note_search",
                base_table="note_search",
                tokens=fts_query_tokens_duckdb(q),  # fts_query_token_parity S1
                where_extra=where_extra,
                params_extra=params_extra,
                count_col="file_path",
            )
            or 0
        )
        nids = [rid for rid, _ in rows_tk]
        rows: list[tuple] = []
        if nids:
            # Array form (sql_read_path_followups S1): the placeholder IN list
            # re-scans the wide projection once per element (~1.1 ms/element on
            # content+embedding rows; 1,024 ids -> 1.1 s); the unnest form is a
            # hash semi-join and stays ~35 ms. Parity pinned in
            # tests/test_note_query_duckdb.py.
            fetch_rows = conn.execute(
                "SELECT id, doc_type, file_path, title, sector, embedding, content, "
                "section_title, anchor FROM note_search "
                "WHERE id IN (SELECT unnest(?::BIGINT[]))",
                [nids],
            ).fetchall()
            by_id = {r[0]: r for r in fetch_rows}
            score_of = dict(rows_tk)
            best: dict[str, tuple] = {}
            for rid in nids:
                r = by_id.get(rid)
                if r is None:
                    continue
                if r[2] not in best:
                    best[r[2]] = (
                        r[1],
                        r[2],
                        r[3],
                        r[4],
                        r[5],
                        float(score_of.get(rid, 0.0)),
                        note_snippet_highlighted(r[6], q),
                        r[7],
                        r[8],
                    )
            rows = list(best.values())
        contract = rows
        return contract, total_count

    and_expr = or_expr.replace(" OR ", " ") if or_expr else ""
    sc = "fts_main_note_search.match_bm25(id, ?)"

    def _fetch(expr: str) -> list[tuple]:
        where_parts = [f"{sc} IS NOT NULL"]
        params: list = [expr, expr]  # sc appears twice: SELECT score + WHERE
        if doc_type:
            where_parts.append("doc_type = ?")
            params.append(doc_type)
        rows = conn.execute(
            "SELECT doc_type, file_path, title, sector, embedding, "
            f"{sc} AS score, content, section_title, anchor "  # noqa: S608  # sc is a fixed literal
            f"FROM note_search WHERE {' AND '.join(where_parts)} "
            "ORDER BY score DESC LIMIT 1024",
            params,
        ).fetchall()
        best: dict[str, tuple] = {}
        for r in rows:
            best.setdefault(r[1], r)
        return list(best.values())

    window = limit + offset  # both legs paginate notes in Python
    rows = list(_fetch(and_expr)) if and_expr else []
    if len(rows) < window and or_expr != and_expr:
        seen = {r[1] for r in rows}
        for r in _fetch(or_expr):
            if r[1] not in seen:
                rows.append(r)
                seen.add(r[1])
            if len(rows) >= window:
                break

    where_parts = [f"{sc} IS NOT NULL"]
    params: list = [or_expr]
    if doc_type:
        where_parts.append("doc_type = ?")
        params.append(doc_type)
    total_count = conn.execute(
        f"SELECT COUNT(DISTINCT file_path) FROM note_search WHERE {' AND '.join(where_parts)}",
        params,
    ).fetchone()[0]

    # Replace raw content (index 6) with the <mark>-highlighted snippet —
    # the legacy snippet() contract /api/search returns.
    contract = [
        (r[0], r[1], r[2], r[3], r[4], r[5], note_snippet_highlighted(r[6], q), r[7], r[8])
        for r in rows
    ]
    return contract, total_count


def bm25_hits(conn, query: str, limit: int) -> list[dict]:
    """Token-safe bm25 hits; engine-routed.

    SQLite: FTS5 ``bm25(note_search)`` (lower-is-better rank → negate).
    DuckDB: native ``match_bm25`` macro (higher-is-better score; the
    ``IS NOT NULL`` filter is mandatory — non-matching rows carry NULL
    scores and would leak into the tail otherwise).

    Returns full dicts — the bm25 leg owns every prose field, so the
    fusion has something to show even when the semantic leg adds a hit.
    """
    if _is_duckdb(conn):
        return _bm25_hits_duckdb(conn, query, limit)
    return _bm25_hits_sqlite(conn, query, limit)


def _bm25_hits_sqlite(conn, query: str, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT file_path, anchor, title, section_title, sector, doc_type, "
        "substr(content, 1, 4000) AS content, bm25(note_search) "
        "FROM note_search WHERE note_search MATCH ? "
        "ORDER BY bm25(note_search) LIMIT ?",
        (fts_safe(query), limit),
    ).fetchall()
    return [
        {
            "path": str(r[0]).removeprefix("/"),
            "line": _anchor_line(r[1]),
            "title": r[2] or "",
            "section": r[3] or "",
            "sector": r[4] or "",
            "doc_type": r[5] or "",
            "head": note_snippet(r[6] or "", query),
            "score": -float(r[7] or 0.0),
        }
        for r in rows
    ]


def _bm25_hits_duckdb(conn, query: str, limit: int) -> list[dict]:
    q = " ".join(f'"{w.replace(chr(34), chr(34) * 2)}"' for w in query.split())
    sc = "fts_main_note_search.match_bm25(id, ?)"
    rows = conn.execute(
        "SELECT file_path, anchor, title, section_title, sector, doc_type, "
        "substr(content, 1, 4000), "
        + sc
        + " FROM note_search WHERE "
        + sc
        + " IS NOT NULL ORDER BY "
        + sc
        + " DESC LIMIT ?",
        [q, q, q, limit],
    ).fetchall()
    return [
        {
            "path": str(r[0]).removeprefix("/"),
            "line": _anchor_line(r[1]),
            "title": r[2] or "",
            "section": r[3] or "",
            "sector": r[4] or "",
            "doc_type": r[5] or "",
            "head": note_snippet(r[6] or "", query),
            "score": float(r[7] or 0.0),
        }
        for r in rows
    ]


@lru_cache(maxsize=4)
def load_notes_matrix(db_path: str):
    """Staleness-gated note semantic matrix (cached; 25 MB, do not reload).

    Raises RuntimeError with an operator-actionable message when the
    matrix no longer matches the index — the caller degrades to bm25
    rather than searching a stale space.
    """
    import numpy as np  # noqa: F401  (import guard: numpy missing = bm25 only)

    from helpers.core.embed_matrix import EmbedMatrixStore

    row_count, dims = _index_count_dims(Path(db_path))
    matrix = EmbedMatrixStore().load()
    if int(matrix.meta["count"]) != row_count:
        raise RuntimeError("matrix stale — run rebuild-note-search")
    if dims is not None and int(dims) != int(matrix.meta["dims"]):
        raise RuntimeError("matrix dimensions stale — run rebuild-note-search")
    return matrix


def _index_count_dims(db_path: Path) -> tuple[int, int | None]:
    """(row_count, embed_dims) from the index store, engine-agnostic.

    SQLite: COUNT + stored_embed_dims (first non-null embedding). DuckDB
    sidecar: the info table's ``row_count``/``embed_dims`` stamps (written
    by the rebuild; no need to decode a blob).
    """
    from helpers.core.db_engine import connect_funnel, is_duckdb_conn

    # S2: route through the sanctioned research-store funnel so the
    # FINDATA_RESEARCH_ENGINE selector applies (duckdb-first default since
    # the S6 cutover). Extension still decides the engine (a .duckdb
    # sidecar opens DuckDB under every selector), and the SQLite branch is
    # byte-identical to the old db_connect.
    conn = connect_funnel(db_path, read_only=True, wal=False)
    try:
        if is_duckdb_conn(conn):
            row_count = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()
            dims_row = conn.execute(
                "SELECT value FROM note_search_info WHERE key = 'embed_dims'"
            ).fetchone()
            dims = int(dims_row[0]) if dims_row and dims_row[0] else None
            rc = int(row_count[0]) if row_count is not None else 0
            return rc, dims
        from helpers.maintenance.rebuild_note_search import stored_embed_dims

        row_count = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
        dims = stored_embed_dims(conn)
        return row_count, dims
    finally:
        conn.close()


def note_query_embedder(model_label: str | None = None):
    """Cached query embedder for the note semantic leg.

    Follows the index STAMP (notes_gemma_adoption S3): callers pass the
    stored db_meta.note_embed_model so the backend matches the vector
    space the matrix was built in, whatever NOTES_EMBEDDER says. None
    (unstamped legacy index) keeps the in-process resolution."""
    from helpers.maintenance.rebuild_note_search import query_embedder

    return query_embedder(model_label)


def _stored_note_model(db_path: Path) -> str | None:
    """Index-side model label, engine-agnostic.

    SQLite: ``db_meta.note_embed_model``. DuckDB sidecar: the info
    table's ``embed_model`` stamp. None when unstamped (dims-only
    back-compat, not a reject)."""
    from helpers.core.db_engine import connect_funnel, is_duckdb_conn

    # S2: route through the funnel (see _index_count_dims for the contract).
    conn = None
    try:
        conn = connect_funnel(db_path, read_only=True, wal=False)
        if is_duckdb_conn(conn):
            row = conn.execute(
                "SELECT value FROM note_search_info WHERE key = 'embed_model'"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT value FROM db_meta WHERE key = 'note_embed_model'"
            ).fetchone()
        return row[0] if row else None
    except Exception:  # noqa: BLE001  # missing table / locked db -> None
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001, S110  # best-effort close
                pass


def semantic_hits(db_path: Path, query: str, limit: int, query_vec=None) -> tuple[list[dict], str]:
    """Exact cosine top-k over the note matrix. Returns (hits, reason).

    Hits carry path/line/score only — the bm25 leg owns the prose fields.
    ``query_vec`` (shared_query_vector): a parent-fanned-out embedding
    used instead of a local model load when its stamp matches; on
    mismatch the leg embeds locally as before.
    """
    try:
        import numpy as np

        from helpers.maintenance import rebuild_common as rbc

        matrix = load_notes_matrix(str(db_path))
        vec: list[float] | None = None
        if query_vec is not None:
            vec = rbc.check_query_vector(
                _stored_note_model(db_path), int(matrix.meta["dims"]), query_vec
            )
        if vec is None:
            embed_query, _d = note_query_embedder(_stored_note_model(db_path))
            vec = embed_query(query)
        raw = matrix.top_k(np.asarray(vec), max(limit * 4, SEMANTIC_CANDIDATES))
        best: dict[Key, float] = {}
        for key, score in raw:
            path, _sep, anchor = str(key).partition("#")
            k = (path.removeprefix("/"), anchor)
            if float(score) > best.get(k, -1.0):
                best[k] = float(score)
        return [
            {"path": p, "line": _anchor_line(a), "score": s}
            for (p, a), s in sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        ], ""
    except RuntimeError as exc:
        return [], str(exc)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        AttributeError,
    ) as exc:
        return [], f"semantic notes unavailable: {type(exc).__name__}"


from helpers.core.rank_fusion import rrf  # noqa: E402  (algorithms_adoption_sweep S7 — the one RRF home)


def _fuse_key(h: dict) -> Key:
    return (h["path"], str(h.get("line") or ""))


def _fuse_line_key(k: Key, per_note: bool) -> Key:
    return (k[0], "") if per_note else k


def _fuse_borrow_prose(rows: dict[Key, dict], base: dict, lk: Key, per_note: bool) -> dict:
    """per_note collapse may have kept a semantic key whose bm25 twin
    has a different anchor — borrow that row's prose if it exists."""
    if not per_note or base.get("head"):
        return base
    for k, h in rows.items():
        if _fuse_line_key(k, per_note) == lk and h.get("head"):
            return dict(h)
    return base


def fuse(bm25: list[dict], semantic: list[dict], limit: int, per_note: bool = False) -> list[dict]:
    """RRF the two legs. Keys are (path, anchor) — one note has many
    sections, so per-SECTION is the default.

    ``per_note=True`` collapses to the best-scoring section per note.
    That is what the TUI lane shows (one row per note, not eight
    sections of the same file), so the difference is a flag rather than
    two implementations.
    """
    rows: dict[Key, dict] = {}
    for h in semantic:
        rows[_fuse_key(h)] = h
    for h in bm25:
        rows[_fuse_key(h)] = h
    scores = rrf([(_fuse_key(h), 0.0) for h in bm25], [(_fuse_key(h), 0.0) for h in semantic])

    best: dict[Key, tuple[float, Key]] = {}
    for key, score in scores.items():
        lk = _fuse_line_key(key, per_note)
        if lk not in best or score > best[lk][0]:
            best[lk] = (score, key)
    ordered = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0]))
    out = []
    for _lk, (score, key) in ordered[:limit]:
        base = _fuse_borrow_prose(rows, dict(rows.get(key, {})), _lk, per_note)
        base["score"] = round(score, 6)
        out.append(base)
    return out


def search(
    db_path: Path,
    query: str,
    limit: int = 5,
    hybrid: bool = True,
    per_note: bool = False,
) -> dict:
    """Hybrid (default) or bm25-only note search; returns hits + mode."""
    conn, _engine = open_note_index(db_path)
    try:
        pool = max(limit * 4, 20)
        bm = bm25_hits(conn, query, pool)
        reason = ""
        if not hybrid or not bm:
            ranked, mode = bm, "bm25"
        else:
            sem, reason = semantic_hits(db_path, query, pool)
            if not sem:
                ranked, mode = bm, "bm25"
            else:
                ranked, mode = fuse(bm, sem, pool, per_note=per_note), "hybrid"
        top = ranked[:limit]
        results = []
        for hit in top:
            row = conn.execute(
                "SELECT title, section_title, sector, doc_type FROM note_search "
                "WHERE file_path IN (?, ?) AND anchor = ? LIMIT 1",
                (
                    f"/{hit['path'].lstrip('/')}",
                    hit["path"],
                    str(hit.get("line") or ""),
                ),
            ).fetchone()
            results.append(
                {
                    "path": hit["path"],
                    "line": hit.get("line"),
                    "title": hit.get("title") or (row[0] if row else "") or "",
                    "section": hit.get("section") or (row[1] if row else "") or "",
                    "sector": hit.get("sector") or (row[2] if row else "") or "",
                    "doc_type": hit.get("doc_type") or (row[3] if row else "") or "",
                    "head": hit.get("head") or "",
                    "score": hit.get("score"),
                }
            )
    finally:
        conn.close()
    out = {"mode": mode, "results": results}
    if reason:
        out["note"] = reason
    return out


def _anchor_line(anchor: str | None) -> int | None:
    try:
        return int(anchor) if anchor not in (None, "") else None
    except TypeError, ValueError:
        return None


def render(results: list[dict]) -> None:
    for i, r in enumerate(results, 1):
        loc = f":{r['line']}" if r.get("line") else ""
        score = r.get("score")
        head = f"[{score:.4f}] " if isinstance(score, (int, float)) else ""
        head += f"{r.get('sector') or '-'} · {r.get('doc_type') or '-'}  {r.get('title') or ''}"
        print(f"{i:>2}. {head}"[:160])
        if r.get("section"):
            print(f"    {r['section']}")
        if r.get("head"):
            print(f"    {r['head'][:HEAD]}")
        print(f"    {r['path']}{loc}")


def main(argv: list[str] | None = None) -> int:
    from helpers.maintenance.rebuild_common import positive_int

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("query", help="free-text query; punctuation is safe")
    p.add_argument("--limit", type=positive_int, default=5, help="max hits (default 5; >= 1)")
    p.add_argument(
        "--db",
        default=str(DEFAULT_DB),
        help="note_search store path (.duckdb sidecar or legacy research.db)",
    )
    p.add_argument("--bm25", action="store_true", help="lexical leg only (skip cosine)")
    p.add_argument(
        "--per-note",
        action="store_true",
        help="one hit per note (best section) instead of per section",
    )
    p.add_argument("--json", action="store_true", dest="as_json", help="raw result dicts")
    args = p.parse_args(argv)

    if not Path(args.db).exists():
        # same honesty as doc_query's "index not built": a missing store is
        # one line + exit 1, never an sqlite3.OperationalError traceback
        print(
            f"note_search store not found: {args.db}. Run:\n"
            "  python3 helpers/maintenance/rebuild_note_search.py",
            file=sys.stderr,
        )
        return 1
    out = search(
        Path(args.db),
        args.query,
        limit=max(1, min(args.limit, 50)),
        hybrid=not args.bm25,
        per_note=args.per_note,
    )
    if out.get("note"):
        print(f"({out['note']})", file=sys.stderr)
    if args.as_json:
        print(json.dumps({"mode": out["mode"], "results": out["results"]}, indent=2))
        return 0
    if not out["results"]:
        print(f"(no hits for {args.query!r}; mode={out['mode']})", file=sys.stderr)
        return 0
    print(f"# {len(out['results'])} hit(s), mode={out['mode']}", file=sys.stderr)
    render(out["results"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
