#!/usr/bin/env python3
"""Aligned f32 embedding matrix — the 100M-element KNN substrate (S2b/S2c).

Proposal ``doc/improvements/archive/tooling/corpus_embeddings_scaling.md``
(S2b/S2c; BLOB-native revival in bulk_data_lanes S3): the embedding
substrate (``research.db note_search`` f32-BLOB column, DuckDB vector
mirror in ``memory/note_vectors.duckdb``) has no mmap-able **aligned**
float32 matrix, which
is the contract the 2026-09-02 MAX bench proved required — the JIT CPU kernel
reads host inputs zero-copy with ``vmovaps`` loads that need 32-byte
alignment (misaligned inputs segfaulted 8/8; aligned passed 8/8).

Design:
  * ``memory/embed_matrix.f32`` — row-major ``N × dims`` float32, one row per
    note, rows padded so every row starts 64B-aligned (``stride`` floats;
    ``dims=384`` needs no padding: ``384*4 = 1536 ≡ 0 mod 64``).
  * ``memory/embed_matrix.json`` — meta: model tag, dims, count, stride,
    ids (note_search file_path order), per-row ``blake2b(embedding, 8)``
    hashes.
  * ``EmbedMatrixStore.build()`` full write; ``.refresh()`` hash-gated —
    rewrites ONLY changed rows in place (fixed stride → random access);
    model-tag or id-set mismatch ⇒ full rebuild (same semantics as the
    ``embed_cache`` (sha256+model) key: a model swap re-embeds once).
  * ``EmbedMatrix.matrix`` — zero-copy strided view of the mmap
    (``[count, dims]``); ``.aligned`` asserts the 64B contract.
  * ``top_k(query, k)`` — flat EXACT scan (numpy matvec; embeddings are
    L2-normalized in note_search, cosine == dot). ``FlatKNN`` is the MAX
    opt-in (compile once ~2.5 s, then the benched 19.7 ms @ 100M pattern);
    requires ``stride == dims`` (contiguous rows for the zero-copy handoff)
    and aligns the query into a 64B buffer.

Derived state exactly like ``embed_store.db``: safe to delete, rebuilt from
``note_search``; excluded from snapshots.

Usage:
    from helpers.core.embed_matrix import EmbedMatrixStore
    store = EmbedMatrixStore()
    store.build(ids, embeddings, model="note_search")   # or .refresh(...)
    hits = store.load().top_k(query_vec, k=10)          # [(file_path, score), ...]
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MATRIX_PATH = _REPO_ROOT / "memory" / "embed_matrix.f32"
_META_PATH = _REPO_ROOT / "memory" / "embed_matrix.json"
_ALIGNMENT = 64  # vmovaps needs 32; 64 keeps every row SSE/AVX/AMX-friendly


def _stride_floats(dims: int) -> int:
    """Row stride in floats so each row start is _ALIGNMENT-byte aligned."""
    row_bytes = dims * 4
    stride_bytes = -(-row_bytes // _ALIGNMENT) * _ALIGNMENT  # ceil to 64
    return stride_bytes // 4


def _row_hash(vec: np.ndarray) -> str:
    return hashlib.blake2b(
        np.ascontiguousarray(vec, dtype=np.float32).tobytes(), digest_size=8
    ).hexdigest()


@dataclass
class EmbedMatrix:
    """Zero-copy view over the aligned matrix file + its meta."""

    meta: dict[str, Any]
    mm: np.memmap
    ids: list[str]
    matrix: np.ndarray = field(init=False)  # [count, dims] strided view

    def __post_init__(self) -> None:
        stride = int(self.meta["stride"])
        dims = int(self.meta["dims"])
        count = int(self.meta["count"])
        self.matrix = self.mm.reshape(count, stride)[:, :dims]
        if self.matrix.ctypes.data % _ALIGNMENT:
            raise RuntimeError(
                f"embed_matrix: base pointer {self.matrix.ctypes.data:#x} not {_ALIGNMENT}B-aligned"
                " — MAX vmovaps contract violated (SEGV risk)"
            )

    @property
    def aligned(self) -> bool:
        return self.matrix.ctypes.data % _ALIGNMENT == 0

    def top_k(self, query: np.ndarray, k: int = 10) -> list[tuple[str, float]]:
        """Exact flat cosine top-k. Rows are unit-norm (note_search); the query
        is normalized defensively. Returns [(id, score)] sorted desc."""
        q = np.asarray(query, dtype=np.float32).ravel()
        n = np.linalg.norm(q)
        if n == 0 or not np.isfinite(n):
            return []
        scores = self.matrix @ (q / n)
        k = min(k, len(scores))
        idx = np.argpartition(-scores, k - 1)[:k]
        idx = idx[np.argsort(-scores[idx], kind="stable")]
        return [(self.ids[i], float(scores[i])) for i in idx]


@dataclass
class EmbedMatrixStore:
    # default_factory resolves the module globals at CONSTRUCTION time
    # (tests monkeypatch them; a class-level default would freeze the binding
    # and a `Path | None` field poisons every downstream attribute type).
    matrix_path: Path = field(default_factory=lambda: _MATRIX_PATH)
    meta_path: Path = field(default_factory=lambda: _META_PATH)

    def build(
        self,
        ids: list[str],
        embeddings: np.ndarray,
        model: str = "note_search",
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Full write of matrix + meta. `embeddings` is [N, dims] float32.

        ``extra_meta`` is merged into the JSON meta verbatim (used by the
        note-level path grouping: ``note_ranges`` for path-level KNN)."""
        emb = np.ascontiguousarray(embeddings, dtype=np.float32)
        if emb.ndim != 2 or emb.shape[0] != len(ids):
            raise ValueError(f"embeddings {emb.shape} does not match {len(ids)} ids")
        count, dims = emb.shape
        stride = _stride_floats(dims)
        self.matrix_path.parent.mkdir(parents=True, exist_ok=True)
        with self.matrix_path.open("wb") as f:
            if stride == dims:
                emb.tofile(f)
            else:
                padded = np.zeros((count, stride), dtype=np.float32)
                padded[:, :dims] = emb
                padded.tofile(f)
        meta = {
            "model": model,
            "dims": dims,
            "count": count,
            "stride": stride,
            "alignment": _ALIGNMENT,
            "ids": list(ids),
            "row_hashes": [_row_hash(emb[i]) for i in range(count)],
        }
        if extra_meta:
            meta.update(extra_meta)
        self.meta_path.write_text(json.dumps(meta))
        return {
            "count": count,
            "rewritten": count,
            "rebuild": True,
            "model": model,
            "dims": dims,
        }

    def refresh(
        self,
        ids: list[str],
        embeddings: np.ndarray,
        model: str = "note_search",
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Hash-gated incremental refresh — rewrite ONLY changed rows in place.
        Model-tag / id-set / dims mismatch ⇒ full rebuild.

        ``extra_meta`` is merged into the persisted meta on every call (so
        derived metadata such as ``note_ranges`` updates even when zero
        vector rows changed)."""
        emb = np.ascontiguousarray(embeddings, dtype=np.float32)
        if emb.ndim != 2 or emb.shape[0] != len(ids):
            raise ValueError(f"embeddings {emb.shape} does not match {len(ids)} ids")
        if not self.meta_path.exists() or not self.matrix_path.exists():
            return self.build(ids, emb, model, extra_meta=extra_meta)
        meta = jsonio.loads(self.meta_path.read_text())
        if (
            meta.get("model") != model
            or meta.get("ids") != list(ids)
            or meta.get("dims") != emb.shape[1]
        ):
            return self.build(ids, emb, model, extra_meta=extra_meta)
        stride, dims = int(meta["stride"]), int(meta["dims"])
        hashes = meta["row_hashes"]
        changed = [i for i in range(len(ids)) if _row_hash(emb[i]) != hashes[i]]
        if changed:
            mm = np.memmap(self.matrix_path, dtype=np.float32, mode="r+", shape=(len(ids), stride))
            try:
                for i in changed:
                    mm[i, :dims] = emb[i]
                    hashes[i] = _row_hash(emb[i])
            finally:
                mm.flush()
                del mm
            meta["row_hashes"] = hashes
        if extra_meta:
            meta.update(extra_meta)
        if changed or extra_meta:
            self.meta_path.write_text(json.dumps(meta))
        return {
            "count": len(ids),
            "rewritten": len(changed),
            "rebuild": False,
            "model": model,
            "dims": dims,
        }

    def load(self) -> EmbedMatrix:
        meta = jsonio.loads(self.meta_path.read_text())
        mm = np.memmap(
            self.matrix_path,
            dtype=np.float32,
            mode="r",
            shape=(int(meta["count"]), int(meta["stride"])),
        )
        return EmbedMatrix(meta=meta, mm=mm, ids=list(meta["ids"]))


def matrix_from_rows(rows: list[tuple[str, Any]]) -> tuple[list[str], np.ndarray]:
    """(key, embedding) rows -> (ids, [N, dims] f32 matrix).

    bulk_data_lanes S3 shared builder for every matrix-fill site.
    All-BLOB fast path (the post-#223 storage): one concat + frombuffer
    — 0.018 s for the 16,479-row corpus vs 0.504 s per-row decode.
    Mixed/legacy rows fall back to the tolerant ``vec_codec.load_vec``
    (TEXT JSON from un-migrated DBs still works). Raises ValueError on
    zero usable vectors — callers must fail loud, not build an empty
    matrix (the silence mode that froze this lane through #223).
    """
    from helpers.core.vec_codec import load_vec

    blobs = [v for _, v in rows if isinstance(v, (bytes, bytearray))]
    ids = [k for k, v in rows if isinstance(v, (bytes, bytearray))]
    if blobs and len(blobs) == len(rows):
        dims = len(blobs[0]) // 4
        if dims and all(len(b) == dims * 4 for b in blobs):
            emb = np.frombuffer(b"".join(blobs), dtype=np.float32)
            return ids, emb.reshape(len(blobs), dims)
    vecs: list[list[float]] = []
    out_ids: list[str] = []
    for key, value in rows:
        try:
            vec = load_vec(value)
        except TypeError, ValueError:
            continue  # individually undecodable row (e.g. short blob)
        if vec:
            out_ids.append(key)
            vecs.append(vec)
    if not vecs:
        raise ValueError(
            f"matrix_from_rows: 0 usable vectors ({len(rows)} rows — embedding storage changed?)"
        )
    return out_ids, np.array(vecs, dtype=np.float32)


def group_note_ranges(
    ids: list[str],
    meta_by_id: dict[str, tuple[str, str | None, str | None]],
) -> list[list[Any]]:
    """Group section matrix rows into contiguous per-note ranges.

    The note matrix is ordered by ``file_path, anchor`` (see
    ``rebuild_note_search._refresh_embed_matrix``), so a note's sections are
    contiguous. Returns ``[[start, end, file_path, doc_type, title], ...]``
    in first-seen order, where ``[start, end)`` indexes matrix rows.

    ``meta_by_id`` maps a matrix id (``file_path#anchor`` or bare
    ``file_path``) to ``(file_path, doc_type, title)``. Rows whose id is
    absent are skipped from grouping (they still occupy matrix rows, so the
    range boundaries are computed from the id sequence itself — callers
    must only use ranges whose ``[start, end)`` covers real rows).
    """
    ranges: list[list[Any]] = []
    cur_path: str | None = None
    start = 0
    cur_doc: str | None = None
    cur_title: str | None = None

    def _flush(end: int) -> None:
        if cur_path is not None:
            ranges.append([start, end, cur_path, cur_doc, cur_title])

    for i, mid in enumerate(ids):
        meta = meta_by_id.get(mid)
        path = meta[0] if meta else (mid.rsplit("#", 1)[0] if "#" in mid else mid)
        doc = meta[1] if meta else None
        title = meta[2] if meta else None
        if path != cur_path:
            _flush(i)
            cur_path = path
            start = i
            cur_doc = doc
            cur_title = title
        else:
            if cur_doc is None and doc is not None:
                cur_doc = doc
            if cur_title is None and title is not None:
                cur_title = title
    _flush(len(ids))
    return ranges


def from_note_search(
    db_path: str | Path = "memory/research.db",
) -> tuple[list[str], np.ndarray]:
    """Read the live embedding source — note_search (file_path, embedding BLOB).

    Post-#223 the embedding column is f32 BLOB; legacy TEXT JSON is
    tolerated via ``matrix_from_rows``'s ``load_vec`` fallback. Keys are
    sectioned (``file_path#anchor``) when the anchor column exists —
    the same shape ``rebuild_note_search.vec_row_key`` writes.

    Routes through helpers.core.db.connect (B2 guard: no direct stdlib
    connect outside the allowlist); read_only — this is a
    diagnostic/refresh reader."""
    from helpers.core.db import connect

    conn = connect(db_path, read_only=True)
    try:
        has_anchor = conn.execute(
            "SELECT 1 FROM pragma_table_info('note_search') WHERE name = 'anchor'"
        ).fetchone()
        key_sql = "file_path || '#' || anchor" if has_anchor else "file_path"
        rows = conn.execute(
            f"SELECT {key_sql}, embedding FROM note_search"  # noqa: S608  # key_sql is a schema-conditional constant
            " WHERE embedding IS NOT NULL ORDER BY file_path" + (", anchor" if has_anchor else "")
        ).fetchall()
    finally:
        conn.close()
    return matrix_from_rows(rows)
