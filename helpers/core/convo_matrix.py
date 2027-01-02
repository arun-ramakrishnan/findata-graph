#!/usr/bin/env python3
"""Persisted float32 embedding matrix for convo_search (S-convo-matrix).

Mirrors helpers.core.embed_matrix.EmbedMatrixStore but tailored to the
convo corpus: embeddings are flat parts (one row per (harness,part_id)),
and the matrix must carry the metadata needed by the exact-KNN lane's
row mask (harness/source/RowFilters). Those metadata columns are stored
as sidecar .npy arrays so a cold open is an mmap + a few array loads
(~15-30 ms) instead of the ~971 ms Arrow transfer that the in-memory
builder pays.

Derived state: safe to delete; rebuilt by rebuild_convo_search.rebuild.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import duckdb

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _paths(db_path: Path):
    d = db_path.parent
    return {
        "f32": d / "convo_matrix.f32",
        "meta": d / "convo_matrix.meta.json",
        "norms": d / "convo_matrix.norms.npy",
        "harness": d / "convo_matrix.harness.npy",
        "part_id": d / "convo_matrix.part_id.npy",
        "provenance": d / "convo_matrix.provenance.npy",
        "agent": d / "convo_matrix.agent.npy",
        "part_type": d / "convo_matrix.part_type.npy",
        "bili_active": d / "convo_matrix.bili_active.npy",
        "bili_tier": d / "convo_matrix.bili_tier.npy",
    }


def _maxlen(xs: list[str]) -> int:
    return max((len(x) for x in xs), default=1)


def refresh_convo_matrix(db_path, model_label=None, dims=None) -> dict:
    """Rebuild the persisted matrix from the live convo_search store."""
    db_path = Path(db_path)
    from helpers.core.duckdb_shared import memory_cap_config

    con = duckdb.connect(str(db_path), read_only=True, **memory_cap_config())
    try:
        rows = con.execute(
            "SELECT harness, part_id, provenance, agent, part_type, "
            "bili_active, bili_tier, embedding FROM convo_search "
            "WHERE embedding IS NOT NULL ORDER BY rowid"
        ).fetchall()
        if model_label is None:
            mr = con.execute("SELECT value FROM convo_meta WHERE key = 'embed_model'").fetchall()
            model_label = mr[0][0] if mr else None
        if dims is None:
            dr = con.execute("SELECT value FROM convo_meta WHERE key = 'embed_dims'").fetchall()
            dims = int(dr[0][0]) if dr else None
    finally:
        con.close()

    if not rows:
        return {"count": 0, "rebuilt": False, "reason": "no rows"}

    harnesses = [str(r[0]) for r in rows]
    part_ids = [str(r[1]) for r in rows]
    provenances = [str(r[2] or "") for r in rows]
    agents = [str(r[3] or "") for r in rows]
    part_types = [str(r[4] or "") for r in rows]
    bili_active = np.array(
        [1 if r[5] is True else (0 if r[5] is False else -1) for r in rows],
        dtype=np.int8,
    )
    bili_tier = np.array([int(r[6]) if r[6] is not None else -128 for r in rows], dtype=np.int8)
    emb = np.array([list(r[7]) for r in rows], dtype=np.float32)
    if dims is None:
        dims = int(emb.shape[1])
    if emb.shape[1] != dims:
        raise ValueError(f"convo matrix dims mismatch: {emb.shape[1]} vs {dims}")

    paths = _paths(db_path)
    stride = dims
    with paths["f32"].open("wb") as f:
        emb.tofile(f)

    def _save_str(name, vals):
        arr = np.array(vals, dtype=f"<U{_maxlen(vals)}")
        np.save(paths[name], arr)

    _save_str("harness", harnesses)
    _save_str("part_id", part_ids)
    _save_str("provenance", provenances)
    _save_str("agent", agents)
    _save_str("part_type", part_types)
    np.save(paths["bili_active"], bili_active)
    np.save(paths["bili_tier"], bili_tier)

    norms = np.sqrt(np.einsum("ij,ij->i", emb, emb)).astype(np.float32)
    np.save(paths["norms"], norms)

    st = db_path.stat()
    meta = {
        "model": model_label,
        "dims": int(dims),
        "count": int(emb.shape[0]),
        "stride": int(stride),
        "db_mtime_ns": int(st.st_mtime_ns),
        "db_size": int(st.st_size),
    }
    paths["meta"].write_text(__import__("json").dumps(meta))
    return {"count": int(emb.shape[0]), "dims": int(dims), "rebuilt": True}


def load_convo_matrix(con, dims):  # noqa: C901  # six independent staleness gates before mmap load
    """Return an entry dict compatible with convo_query._load_matrix's output,
    or None if the persisted matrix is missing/stale/unusable."""
    import json as _json
    import pyarrow.compute as pc

    db_path = getattr(con, "db_path", None)
    if db_path is None:
        return None
    db_path = Path(db_path)
    paths = _paths(db_path)
    if not paths["meta"].exists() or not paths["f32"].exists():
        return None
    try:
        meta = _json.loads(paths["meta"].read_text())
    except OSError, ValueError:
        return None
    if int(meta.get("dims", -1)) != int(dims):
        return None
    count = int(meta.get("count", 0))
    if count <= 0:
        return None
    stride = int(meta.get("stride", dims))

    # model staleness
    try:
        rows = con.ddb.execute("SELECT value FROM convo_meta WHERE key = 'embed_model'").fetchall()
        stored_model = rows[0][0] if rows else None
    except Exception:
        stored_model = None
    model = meta.get("model")
    if model is not None and stored_model is not None and model != stored_model:
        return None

    # live count
    try:
        live_count = int(
            con.ddb.execute(
                "SELECT COUNT(*) FROM convo_search WHERE embedding IS NOT NULL"
            ).fetchone()[0]
        )
    except Exception:
        return None
    if live_count != count:
        return None

    # db stat
    try:
        st = db_path.stat()
        if int(meta.get("db_mtime_ns", -1)) != int(st.st_mtime_ns):
            return None
        if int(meta.get("db_size", -1)) != int(st.st_size):
            return None
    except OSError:
        return None

    try:
        mm = np.memmap(paths["f32"], dtype=np.float32, mode="r", shape=(count, stride))
        matrix = mm.reshape(count, stride)[:, :dims]
        harness_arr = np.load(paths["harness"], allow_pickle=False)
        part_id_arr = np.load(paths["part_id"], allow_pickle=False)
        prov_arr = np.load(paths["provenance"], allow_pickle=False)
        agent_arr = np.load(paths["agent"], allow_pickle=False)
        part_type_arr = np.load(paths["part_type"], allow_pickle=False)
        bili_active_arr = np.load(paths["bili_active"], allow_pickle=False)
        bili_tier_arr = np.load(paths["bili_tier"], allow_pickle=False)
        norms = np.load(paths["norms"], allow_pickle=False)
    except OSError, ValueError:
        return None

    # Keep metadata as numpy arrays; pyarrow compute converts on demand and
    # avoids a ~285 ms str-array -> Arrow conversion on every cold open.
    entry = {
        "table": None,
        "mat": matrix,
        "norms": norms,
        "harness": harness_arr,
        "part_id": part_id_arr,
        "provenance": prov_arr,
        "agent": agent_arr,
        "part_type": part_type_arr,
        "bili_active": bili_active_arr,
        "bili_tier": bili_tier_arr,
        "pc": pc,
    }
    return entry
