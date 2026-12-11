#!/usr/bin/env python3
"""Persistent stat-signature memo for pinned model-file hash checks
(new_areas_sweep_2026_12_10 S1).

Every fresh CLI process re-hashes the resident GGUF artifacts before use —
~115 MB (granite) + ~310 MB (gemma) of sha256 per master_query / notes /
memory invocation, ~1.7 s of CPU on this box. The per-process ``_verified``
memos in local_embedder / gemma_embedder cannot help across processes, and
re-hashing an unmoved artifact on every start is pure waste.

Mechanism: after a successful full-hash verification, record the file's
stat signature (size, mtime_ns, the pin it verified against, and WHEN it
verified) beside the artifact. The next process seeing the identical
signature skips the hash. A same-size-same-mtime swap is outside the
threat model (mtime_ns granularity), and the pinned sha256 constant rides
the memo entry, so a changed PIN still forces a re-hash.

Trust window (operator ruling 2026-12-11): an entry older than
_MAX_TRUST_S (24 h) is treated as a miss, so at-rest corruption that
keeps size and mtime (bit rot) is re-caught by a full hash at least once
a day — the per-process hash used to catch it at every start. Entries
without a timestamp (pre-ruling memos) miss too and are rewritten in the
new shape by the next successful verification. Memo state is best-effort:
any problem reading or writing it degrades to a full hash, never a
failure.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path

_MAX_TRUST_S = 24 * 3600  # re-hash anything verified longer ago than this


def _now() -> float:
    """Wall clock, isolated in a function so tests can freeze/advance it."""
    return time.time()


def _memo_path(model_path: Path) -> Path:
    return model_path.parent / ".hash_memo.json"


def _load(memo: Path) -> dict:
    try:
        return json.loads(memo.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt memo = full hash
        return {}


def stat_matches(model_path: Path, pinned_sha256: str) -> bool:
    """True when the memo says this exact file already hashed to the pin.

    Never raises; a miss (no memo, moved file, changed pin) returns False
    and the caller hashes fully."""
    try:
        st = model_path.stat()
        entry = _load(_memo_path(model_path)).get(model_path.name)
        return (
            isinstance(entry, dict)
            and isinstance(entry.get("verified_at"), (int, float))
            and _now() - entry["verified_at"] <= _MAX_TRUST_S  # trust window
            and entry.get("size") == st.st_size
            and entry.get("mtime_ns") == st.st_mtime_ns
            and entry.get("sha256") == pinned_sha256
        )
    except OSError:
        return False


def remember(model_path: Path, pinned_sha256: str) -> None:
    """Record a successful verification (atomic tmp+replace).

    Best-effort: an unwritable models/ dir just means every process keeps
    hashing."""
    try:
        memo = _memo_path(model_path)
        data = _load(memo)
        st = model_path.stat()
        data[model_path.name] = {
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": pinned_sha256,
            "verified_at": _now(),
        }
        fd, tmp = tempfile.mkstemp(dir=str(memo.parent), prefix=".hash_memo.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(tmp, memo)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except Exception:  # noqa: BLE001, S110 — memo is an optimisation, never a failure; silent by design (an unwritable models/ dir just degrades to re-hashing)
        pass
