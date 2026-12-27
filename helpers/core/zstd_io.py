#!/usr/bin/env python3

"""Streaming zstd file compression for recovery artifacts.

House helper for the db-backup/ copies (db_maint, sidecar rebuilds):
compresses the WAL-consistent plain staging copy into ``<name>.zst``.
stdlib ``compression.zstd`` (PEP 784, Python 3.14) at the LIBRARY
DEFAULT level — per the #174 level policy there is deliberately no
explicit level switch (see
doc/improvements/archive/database/zstd_binary_backups.md §2).

Optional Rust lane (multithreaded_rust_zstd_backups_2026_12_28 S1):
``ZSTD_MT_RUST=auto|off`` (default ``auto``) selects the ``zstd_mt``
abi3 extension, which compresses at the same level 3 with libzstd
multithreading; any import/runtime failure falls back to the stdlib
oracle. Multithreaded frames differ in byte size, so parity is on
round-trip decompression, never ``.zst`` byte equality.

Manual recovery of a compressed backup:
  zstd -dc db-backup/research_backup.db.zst > memory/research.db
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

_CHUNK = 1 << 20  # 1 MiB streaming chunks


def zst_path(path: Path) -> Path:
    """`backup.db` → `backup.db.zst` (append, not suffix-replace)."""
    return path.with_name(path.name + ".zst")


def _zstd_mt_rust() -> Any | None:
    """Return the Rust lane module when enabled and importable, else None."""
    if os.environ.get("ZSTD_MT_RUST", "auto").lower() == "off":
        return None
    try:
        import zstd_mt
    except ImportError:
        return None
    return zstd_mt


def compress_file(src: Path, dst: Path) -> int:
    """Stream-compress `src` into `dst`; returns the compressed size."""
    rust = _zstd_mt_rust()
    if rust is not None:
        try:
            return rust.compress_file(str(src), str(dst), 0)
        except OSError, RuntimeError:
            # Fall through to the stdlib oracle (bad input / busy file).
            pass
    from compression import zstd

    with src.open("rb") as fin, zstd.open(dst, "wb") as fout:
        shutil.copyfileobj(fin, fout, _CHUNK)
    return dst.stat().st_size


def decompress_file(src: Path, dst: Path) -> int:
    """Stream-decompress `src` into `dst`; returns the decompressed size."""
    rust = _zstd_mt_rust()
    if rust is not None:
        try:
            return rust.decompress_file(str(src), str(dst))
        except OSError, RuntimeError:
            pass
    from compression import zstd

    with zstd.open(src, "rb") as fin, dst.open("wb") as fout:
        shutil.copyfileobj(fin, fout, _CHUNK)
    return dst.stat().st_size
