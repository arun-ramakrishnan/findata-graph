#!/usr/bin/env python3
"""Rebuild the `paper_search` sidecar from the local literature archive.

The durable source of truth is the raw JSON archive under
``memory/data/literature/<source>/`` written by ``harvest_papers.py``.
This rebuilder is offline: it never fetches from the network, and a
missing sidecar can be recreated from the archive at any time.

Usage:
    python3 helpers/maintenance/rebuild_paper_search.py --check
    python3 helpers/maintenance/rebuild_paper_search.py
    python3 helpers/maintenance/rebuild_paper_search.py --full
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import duckdb  # noqa: E402

from helpers.core.vec_codec import load_vec, pack_f32  # noqa: E402
from helpers.maintenance import rebuild_common as rbc  # noqa: E402
from helpers.maintenance.harvest_papers import LITERATURE_DIR  # noqa: E402

PAPER_DB = _REPO_ROOT / "memory" / "papers.duckdb"
PAPER_DUCKDB_DB = PAPER_DB
_EMBED_BASIS_CAP = 4000
_PSEUDO_DIMS = 64
_PAPER_EMBEDDER_ENV = "PAPER_EMBEDDER"
_pseudo_warned = False

PAPERS_DDL = """
CREATE TABLE IF NOT EXISTS papers (
  id BIGINT PRIMARY KEY,
  work_id VARCHAR NOT NULL,
  title VARCHAR,
  abstract VARCHAR,
  authors VARCHAR,
  year INTEGER,
  venue VARCHAR,
  doi VARCHAR,
  arxiv_id VARCHAR,
  pmid VARCHAR,
  openalex_id VARCHAR,
  url VARCHAR,
  source VARCHAR,
  raw_path VARCHAR,
  content_hash VARCHAR,
  embedding BLOB,
  searchtext VARCHAR
);
"""

PAPER_IDS_DDL = """
CREATE TABLE IF NOT EXISTS paper_ids (
  work_id VARCHAR NOT NULL,
  source VARCHAR NOT NULL,
  source_id VARCHAR NOT NULL,
  PRIMARY KEY (source, source_id)
);
"""

PAPERS_META_DDL = """
CREATE TABLE IF NOT EXISTS papers_meta (
  raw_path VARCHAR PRIMARY KEY,
  mtime DOUBLE,
  content_hash VARCHAR
);
"""

PAPERS_INFO_DDL = """
CREATE TABLE IF NOT EXISTS papers_info (key VARCHAR PRIMARY KEY, value VARCHAR);
"""

_WS = re.compile(r"\s+")
_FT_TOKEN = re.compile(r'["\x00]')


def connect_paper_db(db_path: Path | str | None = None, *, read_only: bool = False):
    """Open the paper_search DuckDB sidecar with house lock retry."""
    from helpers.core.duckdb_shared import memory_cap_config
    from helpers.misc.duckdb_lock import _EXTENDED_RETRY_DELAYS_S, connect_with_lock_retry

    path = Path(db_path) if db_path is not None else PAPER_DB
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    return connect_with_lock_retry(
        lambda: duckdb.connect(str(path), read_only=read_only, **memory_cap_config()),
        delays=_EXTENDED_RETRY_DELAYS_S,
    )


def _archive_root() -> Path:
    return Path(LITERATURE_DIR)


def _archive_files(root: Path | None = None) -> list[Path]:
    base = Path(root) if root is not None else _archive_root()
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*.json") if "files" not in p.parts)


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_archive(root: Path | None = None) -> list[dict]:
    base = Path(root) if root is not None else _archive_root()
    records: list[dict] = []
    for path in _archive_files(base):
        try:
            import json

            rec = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        if not isinstance(rec, dict) or not rec.get("work_id"):
            continue
        rec = dict(rec)
        rec["_raw_path"] = str(path)
        rec["_content_hash"] = _file_hash(path)
        records.append(rec)
    return records


def _stable_id(work_id: str) -> int:
    digest = hashlib.blake2b(work_id.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & ((1 << 63) - 1)


def _paper_basis(rec: dict) -> str:
    title = _WS.sub(" ", rec.get("title") or "").strip()
    abstract = _WS.sub(" ", rec.get("abstract") or "").strip()
    return f"title: {title} | abstract: {abstract}"[:_EMBED_BASIS_CAP]


def _searchtext(rec: dict) -> str:
    parts = [
        rec.get("title") or "",
        rec.get("abstract") or "",
        ", ".join(rec.get("authors") or []),
        rec.get("venue") or "",
        str(rec.get("year") or ""),
        rec.get("work_id") or "",
        rec.get("doi") or "",
        rec.get("arxiv_id") or "",
        rec.get("pmid") or "",
        rec.get("openalex_id") or "",
    ]
    return _WS.sub(" ", " ".join(str(p) for p in parts if p)).strip()


def _record_aliases(rec: dict) -> list[tuple[str, str, str]]:
    work_id = str(rec["work_id"])
    aliases: list[tuple[str, str, str]] = [(work_id, "work", work_id)]
    for kind, value in (
        ("doi", rec.get("doi")),
        ("arxiv", rec.get("arxiv_id")),
        ("pmid", rec.get("pmid")),
        ("openalex", rec.get("openalex_id")),
    ):
        if value:
            aliases.append((work_id, kind, str(value).strip().lower()))
    return aliases


def resolve_paper_embedder():
    """(embed_fn, dims, model_label) for the paper sidecar.

    Gemma-first (same stamp contract as doc_search); granite/pseudo fallback
    only when the index is not gemma-stamped (guard enforced at write).
    """
    global _pseudo_warned
    from helpers.core import gemma_embedder

    if gemma_embedder.available():
        return gemma_embedder.embed_document, gemma_embedder.DIM, gemma_embedder.MODEL_LABEL
    fn, dims, label, _pseudo_warned = rbc.resolve_embedder(_pseudo_warned, _PSEUDO_DIMS)
    return fn, dims, label


def query_embedder(model_label: str | None = None):
    """Query-side embedder matching the index stamp."""
    from helpers.core import gemma_embedder

    if model_label == gemma_embedder.MODEL_LABEL and gemma_embedder.available():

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
    try:
        row = conn.execute("SELECT value FROM papers_info WHERE key = 'embed_model'").fetchone()
    except Exception:  # noqa: S110  # missing table on old sidecars
        return None
    return row[0] if row else None


def stored_embed_dims(conn) -> int | None:
    try:
        row = conn.execute(
            "SELECT embedding FROM papers WHERE embedding IS NOT NULL LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: S110
        return None
    if not row or not row[0]:
        return None
    vec = load_vec(row[0])
    return len(vec) if vec else None


def _embed_texts(conn, texts: list[str], model_label: str, embed_fn) -> list[list[float]]:
    from helpers.core.embed_cache import cached_embed_batch

    def _embed_batch(batch: list[str]) -> list[list[float]]:
        return [embed_fn(t) for t in batch]

    vecs, _stats = cached_embed_batch(conn, texts, model_label, _embed_batch, source="papers")
    return vecs


def _ensure_tables(conn) -> None:
    for ddl in (PAPERS_DDL, PAPER_IDS_DDL, PAPERS_META_DDL, PAPERS_INFO_DDL):
        conn.execute(ddl)


def _write_records(conn, records: list[dict]) -> int:
    from helpers.core import gemma_embedder

    if not records:
        return 0
    embed_fn, dims, label = resolve_paper_embedder()
    stored = stored_embed_model(conn)
    gemma_embedder.guard_gemma_stamp(stored, label, os.environ.get(_PAPER_EMBEDDER_ENV))

    texts = [_paper_basis(r) for r in records]
    vectors = _embed_texts(conn, texts, label, embed_fn)
    if vectors and len(vectors[0]) != dims:
        dims = len(vectors[0])

    rows: list[tuple] = []
    aliases: list[tuple[str, str, str]] = []
    meta_rows: list[tuple[str, float, str]] = []
    for rec, basis_vec in zip(records, vectors):
        work_id = str(rec["work_id"])
        raw_path_obj = Path(rec["_raw_path"])
        try:
            raw_path = raw_path_obj.relative_to(_REPO_ROOT).as_posix()
        except ValueError:
            raw_path = str(raw_path_obj)
        rows.append(
            (
                _stable_id(work_id),
                work_id,
                rec.get("title") or "",
                rec.get("abstract") or "",
                ", ".join(rec.get("authors") or []),
                int(rec["year"]) if str(rec.get("year") or "").isdigit() else None,
                rec.get("venue") or "",
                rec.get("doi"),
                rec.get("arxiv_id"),
                rec.get("pmid"),
                rec.get("openalex_id"),
                rec.get("url") or "",
                rec.get("source") or "",
                raw_path,
                rec.get("_content_hash") or "",
                pack_f32(basis_vec),
                _searchtext(rec),
            )
        )
        aliases.extend(_record_aliases(rec))
        meta_rows.append((raw_path, raw_path_obj.stat().st_mtime, rec.get("_content_hash") or ""))

    conn.executemany(
        "INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
    )
    if aliases:
        conn.executemany("INSERT OR IGNORE INTO paper_ids VALUES (?, ?, ?)", aliases)
    if meta_rows:
        conn.executemany("INSERT OR REPLACE INTO papers_meta VALUES (?, ?, ?)", meta_rows)
    conn.executemany(
        "INSERT OR REPLACE INTO papers_info VALUES (?, ?)",
        [
            ("embed_model", label),
            ("embed_dims", str(dims)),
            ("built_at", datetime.now(UTC).isoformat(timespec="seconds")),
        ],
    )
    return len(rows)


def _refresh_fts(conn) -> None:
    try:
        conn.execute("PRAGMA drop_fts_index('papers')")
    except duckdb.Error:
        pass
    conn.execute("PRAGMA create_fts_index('papers', 'id', 'searchtext')")


def paper_index_ready(conn) -> bool:
    try:
        conn.execute("SELECT COUNT(*) FROM papers").fetchone()
        return True
    except Exception:  # noqa: S110
        return False


def _archive_hash_map(root: Path | None = None) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in _archive_files(root):
        try:
            rel = path.relative_to(_REPO_ROOT).as_posix()
        except ValueError:
            rel = str(path)
        out[rel] = _file_hash(path)
    return out


def paper_index_stale(conn, root: Path | None = None) -> bool:
    """True when the archive and the sidecar's per-file hashes differ."""
    want = _archive_hash_map(root)
    try:
        have = {
            r[0]: r[1]
            for r in conn.execute("SELECT raw_path, content_hash FROM papers_meta").fetchall()
        }
    except Exception:  # noqa: S110
        return bool(want)
    return want != have


def _summary_line(stats: dict) -> str:
    return (
        f"paper_search: {stats.get('total_papers', 0)} papers / "
        f"{stats.get('total_ids', 0)} ids ({stats.get('embed_model', 'n/a')})"
    )


def rebuild(
    db_path: Path | str | None = None,
    *,
    write: bool = True,
    incremental: bool = False,
) -> dict:
    """Check or rebuild the paper sidecar from the raw archive."""
    path = Path(db_path) if db_path is not None else PAPER_DB
    if not write:
        if not path.exists():
            return {
                "index_stale": bool(_archive_files()),
                "total_papers": 0,
                "total_ids": 0,
                "embed_model": "n/a",
            }
        con = connect_paper_db(path, read_only=True)
        try:
            ready = paper_index_ready(con)
            total = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0] if ready else 0
            ids = con.execute("SELECT COUNT(*) FROM paper_ids").fetchone()[0] if ready else 0
            stale = (not ready) or paper_index_stale(con)
            return {
                "index_stale": stale,
                "total_papers": total,
                "total_ids": ids,
                "embed_model": stored_embed_model(con) or "n/a",
            }
        finally:
            con.close()

    from helpers.misc.duckdb_lock import io_lock

    records = _read_archive()
    with io_lock(path, exclusive=True):
        con = connect_paper_db(path)
        try:
            _ensure_tables(con)
            con.execute("DELETE FROM papers")
            con.execute("DELETE FROM paper_ids")
            con.execute("DELETE FROM papers_meta")
            total = _write_records(con, records)
            total_ids = con.execute("SELECT COUNT(*) FROM paper_ids").fetchone()[0]
            _refresh_fts(con)
            model = stored_embed_model(con) or "n/a"
        finally:
            con.close()
    return {
        "index_stale": False,
        "total_papers": total,
        "total_ids": total_ids,
        "embed_model": model,
    }


def _fts_expr(q: str) -> str:
    tokens = [f'"{_FT_TOKEN.sub("", t)}"' for t in (q or "").split() if t.strip()]
    return " OR ".join(tokens)


def _highlight(text: str, q: str, width: int = 24) -> str:
    if not text:
        return ""
    tokens = [t.casefold() for t in re.findall(r"[\w']+", q or "")]
    words = text.split()
    pos = next(
        (i for tok in tokens for i, w in enumerate(words) if tok in w.casefold()),
        None,
    )
    if pos is None:
        return " ".join(words[: width * 2])
    start = max(0, pos - width // 2)
    window = words[start : start + width * 2]
    out = " ".join(
        f"<mark>{w}</mark>" if any(tok in w.casefold() for tok in tokens) else w for w in window
    )
    return f" … {out} … " if start or start + len(window) < len(words) else out


def _lexical_hits(conn, expr: str, limit: int) -> list[tuple[int, float]]:
    if not expr:
        return []
    macro = "fts_main_papers.match_bm25(id, ?)"
    try:
        rows = conn.execute(
            f"SELECT id, {macro} AS score FROM papers WHERE {macro} IS NOT NULL "  # noqa: S608  # macro is a fixed literal
            "ORDER BY score DESC LIMIT ?",
            [expr, expr, limit],
        ).fetchall()
    except duckdb.Error:
        return []
    return [(int(r[0]), float(r[1])) for r in rows]


def _cosine_scores(conn, q_vec: list[float]) -> list[tuple[int, float]]:
    norm_q = sum(x * x for x in q_vec) ** 0.5 or 1.0
    scored: list[tuple[int, float]] = []
    for rid, emb in conn.execute(
        "SELECT id, embedding FROM papers WHERE embedding IS NOT NULL"
    ).fetchall():
        vec = load_vec(emb)
        if not vec or len(vec) != len(q_vec):
            continue
        norm_v = sum(x * x for x in vec) ** 0.5 or 1.0
        sim = sum(a * b for a, b in zip(q_vec, vec, strict=False)) / (norm_q * norm_v)
        scored.append((int(rid), float(sim)))
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored


def _resolve_query_vec(conn, query: str, hybrid: bool, query_vec) -> list[float] | None:
    if not hybrid:
        return None
    try:
        idx_model = stored_embed_model(conn)
        idx_dims = stored_embed_dims(conn)
        if idx_dims is None:
            return None
        if query_vec is not None:
            vec = rbc.check_query_vector(idx_model, idx_dims, query_vec)
            if vec is not None:
                return vec
        embed_q, dims = query_embedder(idx_model)
        candidate = embed_q(query)
        if len(candidate) == idx_dims == dims:
            return candidate
    except Exception:  # noqa: S110  # fall back to lexical only
        return None
    return None


def _row_dict(columns: list[str], row: tuple) -> dict:
    return dict(zip(columns, row, strict=False))


_ROW_COLS = [
    "id",
    "work_id",
    "title",
    "abstract",
    "authors",
    "year",
    "venue",
    "doi",
    "arxiv_id",
    "pmid",
    "openalex_id",
    "url",
    "source",
    "raw_path",
]


def search_papers(  # noqa: C901  # column dispatch ladder; measured 12 > 10 pre-existing
    conn,
    query: str,
    limit: int = 5,
    *,
    hybrid: bool = True,
    query_vec=None,
) -> dict:
    """Hybrid (native FTS + cosine RRF) or lexical-only search over papers."""
    expr = _fts_expr(query)
    lex = _lexical_hits(conn, expr, max(limit * 6, 50))
    q_vec = _resolve_query_vec(conn, query, hybrid, query_vec)
    cos = _cosine_scores(conn, q_vec) if q_vec is not None else []

    lex_rank = {rid: i for i, (rid, _s) in enumerate(lex)}
    cos_rank = {rid: i for i, (rid, _s) in enumerate(cos)}
    sim_by_id = {rid: sim for rid, sim in cos}

    ids: list[int] = []
    for rid, _ in lex:
        if rid not in ids:
            ids.append(rid)
    if q_vec is not None:
        for rid, _ in cos[: max(limit * 4, 20)]:
            if rid not in ids:
                ids.append(rid)

    fused: list[tuple[float, int]] = []
    for rid in ids:
        score = 0.0
        if rid in lex_rank:
            score += 1.0 / (60 + lex_rank[rid] + 1)
        if rid in cos_rank:
            score += 1.0 / (60 + cos_rank[rid] + 1)
        fused.append((score, rid))
    fused.sort(key=lambda t: (-t[0], t[1]))
    chosen = [rid for _score, rid in fused[:limit]]
    if not chosen:
        return {"mode": "hybrid" if q_vec is not None else "bm25", "results": []}

    ph = ",".join("?" for _ in chosen)
    rows = conn.execute(
        f"SELECT {', '.join(_ROW_COLS)} FROM papers WHERE id IN ({ph})",  # noqa: S608  # placeholders only
        chosen,
    ).fetchall()
    by_id = {int(r[0]): _row_dict(_ROW_COLS, r) for r in rows}
    results: list[dict] = []
    for rank, (score, rid) in enumerate(fused[:limit], 1):
        row = by_id.get(rid)
        if not row:
            continue
        abstract = row.get("abstract") or ""
        result = {
            "rank": rank,
            "work_id": row["work_id"],
            "title": row["title"],
            "abstract": abstract,
            "authors": row["authors"],
            "year": row["year"],
            "venue": row["venue"],
            "doi": row["doi"],
            "arxiv_id": row["arxiv_id"],
            "pmid": row["pmid"],
            "openalex_id": row["openalex_id"],
            "url": row["url"],
            "source": row["source"],
            "path": row["raw_path"],
            "section_title": "",
            "anchor": None,
            "snippet": _highlight(abstract or row["title"] or "", query),
            "score": round(score, 6),
            "similarity": round(sim_by_id[rid], 6) if rid in sim_by_id else None,
        }
        results.append(result)
    return {"mode": "hybrid" if q_vec is not None else "bm25", "results": results}


def main(argv: list[str] | None = None) -> int:
    return rbc.run_rebuild_cli(
        argv,
        rbc.RebuildCliSpec(
            description="Rebuild/check the paper_search sidecar from memory/data/literature.",
            default_db=str(PAPER_DB),
            db_help="paper_search duckdb path (default: memory/papers.duckdb)",
            check_help="report freshness only; exits 1 when the archive drifted",
            incremental_help="accepted for the search-fresh CLI family (full reconcile is cheap)",
            rebuild_fn=rebuild,
            summary=_summary_line,
            migrated_msg="paper_search sidecar migrated to DuckDB-native FTS.",
            full_help="ignored (archive reconcile always rebuilds the sidecar)",
            stamp_table="papers_info",
            handle_errors=True,
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
