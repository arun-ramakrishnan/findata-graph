#!/usr/bin/env python3
"""
Maintenance helper for the canonical research store (memory/research.duckdb
since the S6 DuckDB cutover, 2026-11-21; the SQLite body below remains the
rollback path for memory/research.db — dispatch is by file suffix).

Performs, in this order:
  1. Snapshot settings + pre-maintenance metrics (size, pages, freelist, stat-staleness, indexes)
  2. BACKUP            (recovery point — BEFORE any mutation)
  3. VACUUM            (reclaim free pages; rebuilds file + indexes — PRAGMA
                        incremental_vacuum first when auto_vacuum=INCREMENTAL,
                        full VACUUM whenever >5% freelist survives it)
  4. ANALYZE           (refresh sqlite_stat1 planner stats)
  5. REINDEX           (rebuild indexes; no-op after VACUUM but harmless)
  6. Post-maintenance metrics
  7. integrity_check + foreign_key_check   (verify final state)
  8. (optional) --sync-check shells out to verify_notes.py + database_integrity_check.py
  S8: agent_id guard triggers installed at run start; provenance_agent_report
      is emitted after step 7 (both advisory/DDL, never fail-blocking)

Note: index *usage* cannot be detected (SQLite keeps no per-index read counters),
so only structural *redundancy* is reported, never "unused".

Produces zstd-compressed PRE-MUTATION recovery points (snapshot_parallel_and_compressed_backups.md
D2; stdlib compression.zstd, library-default level):
``db-backup/research_backup.db.zst`` (+ the embed-store twin
``embed_store_backup.db.zst``, or the legacy ``<db>_vec.db.zst`` when it
exists; + the corpus-cache twin ``corpus_backup.db.zst`` — full note
bodies, the private-content class the git snapshot excludes, so db-backup
is its only copy — added 2026-09-04) and ``db-backup/graph_backup.duckdb.zst`` (DuckDB cache). These
are deliberately kept distinct from ``snapshot_db.py``'s
``db-backup/research.snapshot.duckdb.zst`` and ``db-backup/graph.snapshot.duckdb.zst``
(which are POST-mutation, gzipped, and git-tracked). 2026-10-19 census
re-run (production_db_copy_audit addendum): the convo_search FTS sidecar
was RETIRED from this lane — a derived lookup index, zero unique content,
rebuild is a mechanical re-index. The embed-store twin STAYS: it is the
downtime-window insurance that rescued multiple cache-blowout incidents
(2-5 h re-embed each), operator reaffirmed 2026-10-19. Distinct purposes:
  - ``research_backup.db.zst`` / ``graph_backup.duckdb.zst``
                                 : recovery if VACUUM corrupts (rare but
                                   possible; overwritten each run, not
                                   versioned). Manual restore:
                                   ``zstd -dc db-backup/research_backup.db.zst > memory/research.db``
  - ``research.snapshot.duckdb.zst`` / ``graph.snapshot.duckdb.zst``
                                 : reconstructable state for git history
                                   (taken after maintenance completes).
  - ``bili_index_backup.db.zst``
                                 : recovery copy of the billion-context
                                   proxy's PRIMARY session store (added
                                   2026-11-15). Since billion-context
                                   0.1.214 the proxy persists sessions to
                                   ``~/.local/share/billion-context/sessions/index.db``
                                   ONLY (the legacy JSON envelope is no
                                   longer written), so that file is the
                                   sole durable copy of the proxy's
                                   sessions. The repo-side harvested corpus
                                   keeps only the compression summaries,
                                   so the raw proxy history has no other
                                   recovery path. Manual restore:
                                   ``zstd -dc db-backup/bili_index_backup.db.zst > ~/.local/share/billion-context/sessions/index.db``
                                   (with the proxy stopped).

See also: ``helpers/maintenance/maint.py`` — the orchestrator that runs
db_maint → snapshot_db → graph-rebuild in the right order. Prefer
``make maint`` over invoking this script directly.

Usage:
  python3 helpers/maintenance/db_maint.py [--db PATH] [--backup PATH] [--dry-run]
                                          [--log LEVEL] [--sync-check]
"""

import argparse
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_SECRET_RE = re.compile(
    r"(^\.env$)|(svc_account)|(credential)|(secret)|(token)|(\.key$)|(\.pem$)",
    re.IGNORECASE,
)

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"

_SYNC_HELPERS = [
    ("verify_notes", "helpers/validators/verify_notes.py"),
    ("database_integrity_check", "helpers/misc/database_integrity_check.py"),
]

# Decode numeric PRAGMA values to human-readable labels.
_SYNC_MAP = {0: "OFF", 1: "NORMAL", 2: "FULL", 3: "EXTRA"}
_AUTO_VACUUM_MAP = {0: "NONE", 1: "FULL", 2: "INCREMENTAL"}


def _fmt_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _pragma_ident(name: str) -> str:
    """PRAGMA arguments can't be bound; validate the identifier to avoid injection."""
    if not name or not all(c.isalnum() or c == "_" for c in name):
        raise ValueError(f"Invalid identifier for PRAGMA: {name!r}")
    return name


# Repo root: helpers/maintenance/db_maint.py -> parents[2]. Required for the
# lazy `from helpers.core.vec_search import EMBED_DB_PATH` in
# _backup_embed_store — without it the script crashes with ModuleNotFoundError
# when run as a subprocess (make maint step 1).
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.env import REPO_ROOT  # noqa: E402  (folds _compute_root)
from helpers.core.db import connect  # noqa: E402

# --- Registered sidecar estate (store_wide_reclaim §2) -----------------------
# The single owner of "which stores exist and how they are maintained":
# DBMaintainer.run() folds them after its backup step (S3), and
# store_sweep.py imports these lists for the standalone/CI entry — never
# re-implements. Primaries (research.db, graph.duckdb) are NOT here; they
# are db_maint's own maintained objects.
# Empty since index_and_read_path_reclaim S6 (2026-12-15): the last entry
# named memory/embed_store.db, a store the build-route cutover deleted
# after its soak (P4); the live memory/embed_store.duckdb is registered in
# SIDECAR_DUCKDB below.
SIDECAR_SQLITE: tuple[str, ...] = ()
# (path, vacuum) — convo_search is CHECKPOINT-only: its compact-copy
# rewrites the file wholesale, the checkpoint is the belt-and-braces
# (§5.4 ruling). xdist-shared is registered skip-busy (§5.3 ruling).
SIDECAR_DUCKDB: tuple[tuple[str, bool], ...] = (
    ("memory/convo_search.duckdb", False),
    ("memory/script_search.duckdb", False),
    (
        "memory/doc_search.duckdb",
        False,
    ),  # duckdb_sidecar_fold S1: native FTS; small file, CHECKPOINT rides maint
    (
        "memory/memory_search.duckdb",
        False,
    ),  # duckdb_sidecar_fold S2: native FTS; small file, CHECKPOINT rides maint
    (
        "memory/embed_store.duckdb",
        False,
    ),  # embed-store fold S0: pooled content-hash cache; CHECKPOINT rides maint
    (
        "memory/note_search.duckdb",
        False,
    ),  # note_search carve-out S1: native FTS sidecar; CHECKPOINT rides maint
    (
        "memory/corpus.duckdb",
        False,
    ),  # S1b corpus cache (build route P5: moved from SQLite); CHECKPOINT rides maint
    (
        "memory/md_lint_cache.duckdb",
        False,
    ),  # lint verdict cache (build route P5: moved from SQLite); CHECKPOINT rides maint
    ("memory/graph.xdist-shared.duckdb", True),
    (
        "memory/note_vectors.duckdb",
        False,
    ),  # derived vector mirror (vec_search); captured since 2026-11-21
    ("memory/gate_runs.duckdb", False),  # gate-run bookkeeping; captured since 2026-11-21
    ("memory/data/agent_traces.duckdb", True),
    ("memory/data/sources.duckdb", True),
    ("memory/data/model_usage.duckdb", True),
)

_AGENT_FACT_TABLES: tuple[str, ...] = (
    "graph_edges",
    "events",
    "quotes",
    "company_metrics",
    "hyper_edges",
)


def install_agent_id_guard(conn: sqlite3.Connection) -> list[str]:
    """S8 guard: reject ``''``/unregistered ``agent_id`` writes in the DB
    itself, so the rule holds even on raw ``sqlite3.connect`` (FK off).

    The FK on ``agent_id`` already covers FK-off sessions for unregistered
    ids; the trigger additionally quarantines the empty-string case — the
    class of five-edge ``db_maint`` drift the S8 audit recorded. Table
    tables absent or lacking the column are skipped silently.
    """
    if (
        conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='provenance_agents'"
        ).fetchone()[0]
        == 0
    ):
        return []
    installed: list[str] = []
    for table in _AGENT_FACT_TABLES:
        for event in ("INSERT", "UPDATE"):
            ddl = (
                f"CREATE TRIGGER IF NOT EXISTS {table}_agent_id_registered_{event.lower()} "  # noqa: S608  # {table} rides the _AGENT_FACT_TABLES constant
                f'BEFORE {event} ON "{table}" '
                "FOR EACH ROW "
                "WHEN NEW.agent_id IS NOT NULL "
                "     AND (LENGTH(NEW.agent_id) = 0 "
                "          OR NEW.agent_id NOT IN (SELECT agent_id FROM provenance_agents)) "
                "BEGIN "
                "    SELECT RAISE(ABORT, 'agent_id must be NULL or a registered non-empty id'); "
                "END"
            )
            try:
                conn.execute(ddl)
                installed.append(f"{table}:{event}")
            except sqlite3.OperationalError as exc:
                msg = str(exc)
                if "no such table" in msg or "no such column" in msg:
                    continue
                raise
    return installed


def provenance_agent_report(conn: Any) -> dict:  # sqlite3.Connection | DuckDB (S4)
    """S8 advisory probe: counts of ``''`` and unregistered ``agent_id``
    rows per fact table, plus the registered-agent count. Return shape:
    ``{"registered": int, "empty_agent_id": {table: count},
       "unregistered_agent_id": {table: [ids]}}``.
    """
    out: dict = {"registered": 0, "empty_agent_id": {}, "unregistered_agent_id": {}}
    # S4: probes are best-effort per-table on BOTH engines now (DuckDB
    # raises duckdb.CatalogException for a missing table where SQLite
    # raises OperationalError) — the except is deliberately broad.
    try:
        out["registered"] = conn.execute("SELECT COUNT(*) FROM provenance_agents").fetchone()[0]
        id_ok = True
    except Exception:  # noqa: BLE001 — per-probe best-effort, both engines
        id_ok = False
    for table in _AGENT_FACT_TABLES:
        try:
            empty = conn.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE agent_id IS NOT NULL AND LENGTH(agent_id)=0'  # noqa: S608  # {table} rides the _AGENT_FACT_TABLES constant
            ).fetchone()[0]
        except Exception:  # noqa: BLE001, S112 — per-probe best-effort, both engines
            continue
        if empty:
            out["empty_agent_id"][table] = empty
        if id_ok:
            try:
                unreg = conn.execute(
                    f'SELECT DISTINCT agent_id FROM "{table}" '  # noqa: S608  # {table} rides the _AGENT_FACT_TABLES constant
                    "WHERE agent_id IS NOT NULL AND LENGTH(agent_id) > 0 "
                    "AND agent_id NOT IN (SELECT agent_id FROM provenance_agents)"
                ).fetchall()
                if unreg:
                    out["unregistered_agent_id"][table] = sorted(r[0] for r in unreg)
            except Exception:  # noqa: BLE001, S110 — per-probe best-effort, both engines
                pass
    return out


class DBMaintainer:
    """Encapsulates maintenance steps for a SQLite database (+ optional DuckDB cache)."""

    def __init__(
        self,
        db_path: Path,
        backup_path: Path,
        dry_run: bool = False,
        logger: logging.Logger | None = None,
        duckdb_path: Path | None = None,
        duckdb_backup_path: Path | None = None,
        backup_sidecars: bool = True,
        maintain_sidecars: bool = True,
    ):
        self.db_path = db_path
        self.backup_path = backup_path
        self.dry_run = dry_run
        self.logger = logger or logging.getLogger(__name__)
        # Optional DuckDB graph cache path. When set and the file exists,
        # `run()` issues CHECKPOINT + VACUUM on it after the SQLite steps.
        self.duckdb_path = duckdb_path
        # Optional DuckDB pre-mutation recovery backup path. Mirrors the
        # SQLite backup_path semantics: a non-versioned, non-compressed
        # copy taken BEFORE any mutation so VACUUM corruption is
        # recoverable. Distinct from snapshot_db.py's gzipped snapshot.
        self.duckdb_backup_path = duckdb_backup_path
        # Production sidecar backups (embed store, note corpus, the
        # convo_search index pair, convo corpus tar, memory/ catch-all)
        # copy HUNDREDS OF MB of rebuildable production state per run.
        # Tests run against tmp copies and must not drag that world into
        # pytest basetemp (the tmpfs-amplification lesson, 2026-09-27) —
        # they pass backup_sidecars=False; production keeps the default.
        self.backup_sidecars = backup_sidecars
        # The registered sidecar maintenance lane (CHECKPOINT/VACUUM/F4
        # probe on every memory/ sidecar) is REPO-anchored live state,
        # independent of --db. Hermetic integration tests maintain a tmp
        # project store and must not mutate the live sidecars — that is
        # a hermeticity tier-A violation (advisory run 4928: test_chain_
        # idempotence, 70 write-touch violations). Tests pass False;
        # production keeps the default.
        self.maintain_sidecars = maintain_sidecars

    def _log(self, level: int, msg: str) -> None:
        if self.logger:
            self.logger.log(level, msg)
        else:
            print(msg, flush=True)

    def ensure_paths(self) -> None:
        if not self.db_path.exists():
            raise FileNotFoundError(f"Database not found: {self.db_path}")
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        if self.duckdb_backup_path:
            self.duckdb_backup_path.parent.mkdir(parents=True, exist_ok=True)

    # ----- diagnostics (read-only) ----------------------------------------

    def settings(self, conn) -> dict:
        names = [
            "journal_mode",
            "synchronous",
            "cache_size",
            "auto_vacuum",
            "page_size",
            "encoding",
            "user_version",
            "journal_size_limit",
            "mmap_size",
            "wal_autocheckpoint",
            "temp_store",
        ]
        snap = {}
        for p in names:
            try:
                row = conn.execute(f"PRAGMA {p}").fetchone()
                snap[p] = row[0] if row else None
            except sqlite3.Error:
                snap[p] = None
        if isinstance(snap.get("synchronous"), int):
            snap["synchronous"] = _SYNC_MAP.get(snap["synchronous"], snap["synchronous"])
        if isinstance(snap.get("auto_vacuum"), int):
            snap["auto_vacuum"] = _AUTO_VACUUM_MAP.get(snap["auto_vacuum"], snap["auto_vacuum"])
        return snap

    def metrics(self, conn) -> dict:
        page_size = conn.execute("PRAGMA page_size").fetchone()[0] or 0
        pages = conn.execute("PRAGMA page_count").fetchone()[0] or 0
        freelist = conn.execute("PRAGMA freelist_count").fetchone()[0] or 0
        wasted_pct = (freelist / pages * 100.0) if pages else 0.0
        # P3.6: WAL size monitoring
        wal_path = self.db_path.parent / (self.db_path.name + "-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        return {
            "file_size": self.db_path.stat().st_size,
            "pages": pages,
            "page_size": page_size,
            "freelist": freelist,
            "wasted_bytes": freelist * page_size,
            "wasted_pct": wasted_pct,
            "wal_bytes": wal_bytes,
        }

    def stat_staleness(self, conn) -> dict:
        """Compare sqlite_stat1 row estimates to live COUNT(*) per table."""
        try:
            rows = conn.execute("SELECT tbl, stat FROM sqlite_stat1").fetchall()
        except sqlite3.Error:
            return {}  # ANALYZE has never run
        est_by_tbl = {}
        for tbl, stat in rows:
            if tbl in est_by_tbl or not stat:
                continue
            try:
                est_by_tbl[tbl] = int(stat.split()[0])
            except ValueError, IndexError:
                pass
        out = {}
        for tbl, est in est_by_tbl.items():
            try:
                live = conn.execute(
                    f"SELECT COUNT(*) FROM {_pragma_ident(tbl)}"  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
                ).fetchone()[0]
            except sqlite3.Error:
                live = None
            out[tbl] = {
                "stat": est,
                "live": live,
                "stale": live is not None and est != live,
            }
        return out

    def index_report(self, conn) -> list[dict[str, Any]]:
        """Per-table index list + structural redundancy detection.

        An index A is flagged 'redundant' only if it is a user-created, non-unique,
        non-partial index whose column list is a leading prefix of some other index B,
        AND each prefixed column matches on collation. Unique / PK / auto / partial
        indexes are never flagged (they enforce constraints).

        Collation matters: ``PRAGMA index_info`` does not expose it, so a
        ``COLLATE NOCASE`` index on a column also covered by a BINARY-collated PK
        auto-index would be falsely flagged. We use ``PRAGMA index_xinfo`` (which
        reports collation per column) and require a collation match for a prefix
        to count as redundant — a NOCASE index is a genuinely different index from
        the BINARY PK and can be load-bearing (e.g. the entities.name resolver).
        """
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        report: list[dict[str, Any]] = []
        for table in tables:
            # live row count for this table (for empty-table index detection)
            try:
                row_count = conn.execute(
                    f"SELECT COUNT(*) FROM {_pragma_ident(table)}"  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
                ).fetchone()[0]
            except sqlite3.Error:
                row_count = None
            empty_table = row_count == 0
            idx_rows = conn.execute(f"PRAGMA index_list({_pragma_ident(table)})").fetchall()
            # cols: seq, name, unique, origin, partial
            indexes: list[dict[str, Any]] = []
            for _seq, name, unique, origin, partial in idx_rows:
                # xinfo rows: (seqno, cid, name, desc, collation, key)
                # key=1 marks a key column (cid>=0); key=0 is the auxiliary
                # rowid/extra column. We only compare key columns.
                xinfo = [
                    r
                    for r in conn.execute(f"PRAGMA index_xinfo({_pragma_ident(name)})").fetchall()
                    if r[5] == 1  # key columns only
                ]
                cols = [r[2] for r in xinfo]
                collations = [r[4] for r in xinfo]
                indexes.append(
                    {
                        "name": name,
                        "columns": cols,
                        "collations": collations,
                        "unique": bool(unique),
                        "origin": origin,
                        "partial": bool(partial),
                        "redundant_with": None,
                        "empty_table": empty_table,
                    }
                )
            # redundancy check — column prefix AND per-column collation must match
            for a in indexes:
                if not (a["origin"] == "c" and not a["unique"] and not a["partial"]):
                    continue  # only consider droppable user indexes as candidates
                n = len(a["columns"])
                for b in indexes:
                    if b is a or b["partial"]:
                        continue
                    if (
                        len(b["columns"]) >= n
                        and b["columns"][:n] == a["columns"]
                        and b["collations"][:n] == a["collations"]
                    ):
                        a["redundant_with"] = b["name"]
                        break
            report.append({"table": table, "row_count": row_count, "indexes": indexes})
        return report

    # ----- maintenance -----------------------------------------------------

    def _backup(self, conn) -> int:
        """WAL-consistent online backup, stored zstd-compressed
        (``<backup_path>.zst``; the plain copy exists only as a temp
        staging file)."""
        from helpers.core.zstd_io import compress_file, zst_path

        dst = zst_path(self.backup_path)
        with tempfile.NamedTemporaryFile(
            suffix=".db", dir=self.backup_path.parent, delete=False
        ) as tf:
            tmp_path = Path(tf.name)
        try:
            bconn = sqlite3.connect(str(tmp_path))
            try:
                with bconn:
                    conn.backup(bconn)
            finally:
                bconn.close()
            if dst.exists():
                dst.unlink()
            return compress_file(tmp_path, dst)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _sqlite_zstd_backup(self, src: Path, dst: Path, *, label: str) -> int:
        """WAL-consistent sqlite online-backup → zstd. Shared tail of the
        paired store backups (embed store, corpus cache, convo FTS sidecar
        — S7, code_duplication_consolidation); the resolution logic that
        picks ``src``/``dst`` stays with each caller."""
        from helpers.core.zstd_io import compress_file, zst_path

        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._log(
                logging.WARNING,
                f"cannot create backup dir ({e}); {label} backup skipped",
            )
            return 0
        zst_dst = zst_path(dst)
        with tempfile.NamedTemporaryFile(
            suffix=".db", dir=self.backup_path.parent, delete=False
        ) as tf:
            tmp_path = Path(tf.name)
        try:
            sconn = sqlite3.connect(str(src))
            bconn = sqlite3.connect(str(tmp_path))
            try:
                with bconn:
                    sconn.backup(bconn)
            finally:
                bconn.close()
                sconn.close()
            if zst_dst.exists():
                zst_dst.unlink()
            size = compress_file(tmp_path, zst_dst)
            self._log(logging.INFO, f"{label} backed up to {zst_dst}")
            return size
        finally:
            tmp_path.unlink(missing_ok=True)

    def _backup_embed_store(self) -> int:
        """Paired recovery copy of the consolidated embed store.

        Since the embed_store consolidation the pooled content-hash
        cache lives in ONE DuckDB database (``memory/embed_store.duckdb``,
        see helpers/core/vec_search.py; the sqlite ``embed_store.db``
        twin was deleted after its soak — build route P4 — and the DuckDB
        store is registered in ``SIDECAR_DUCKDB``); a
        research_backup.db without it restores to a cold re-embed (~minutes
        of CPU). Resolution order: a per-db ``<db>_vec.db`` sibling wins
        (pre-migration clones and tests that seed one); otherwise the
        shared EMBED_DB_PATH store is backed up as ``embed_store_backup.duckdb``
        beside this run's backup. Same DuckDB checkpoint-then-copy backup
        as _duckdb_zstd_backup; absent state just skips.

        2026-10-19 census re-run: a proposal to retire this twin was
        REJECTED by the operator — this backup is the downtime-window
        insurance that rescued multiple embed-cache blowout incidents
        (2-5 h of re-embed work each). Size is not the factor; the
        disruption window is. Growth past its filing size is sanctioned
        (production_db_copy_audit addendum)."""
        vec_src = self.db_path.with_name(self.db_path.name + "_vec.db")
        if vec_src.exists():
            src, dst = (
                vec_src,
                self.backup_path.with_name(self.backup_path.name.replace(".db", "_vec.db")),
            )
            return self._sqlite_zstd_backup(src, dst, label="Embed store")
        from helpers.core.vec_search import EMBED_DB_PATH

        src = Path(EMBED_DB_PATH)
        if not src.exists():
            self._log(logging.INFO, f"Embed store absent — backup skipped ({src})")
            return 0
        dst = self.backup_path.parent / "embed_store_backup.duckdb"
        return self._duckdb_zstd_backup(src, dst, label="Embed store")

    def _backup_corpus(self) -> int:
        """Paired recovery copy of the S1b corpus cache (memory/corpus.duckdb).

        corpus_cache holds path/mtime/content_hash/frontmatter_json/body
        for every vault note — the private-content class the git snapshot
        deliberately excludes, so this is its only recovery copy
        (operator decision 2026-09-04). Rebuildable (one findata walk),
        but a lost cache also loses the mtime-incremental baseline.
        DuckDB checkpoint-then-copy + zstd exactly as _backup_embed_store
        (which remains SQLite); absent state just skips."""
        from helpers.core.corpus import CORPUS_DB

        src = Path(CORPUS_DB)
        if not src.exists():
            self._log(logging.INFO, f"Corpus cache absent — backup skipped ({src})")
            return 0
        dst = self.backup_path.parent / "corpus_backup.duckdb"
        return self._duckdb_zstd_backup(src, dst, label="Corpus cache")

    def _duckdb_zstd_backup(self, src: Path, dst: Path, label: str) -> int:
        """Checkpoint-then-copy one DuckDB file into ``<dst>.zst``.

        DuckDB has no online-backup API, so the canonical safe pattern
        is: open read-only, force CHECKPOINT (flushes the WAL into the
        main file), close, then copy the quiescent file. With no writer
        active and the WAL merged, the copy is consistent.

        Version-sensitive assumption: read-only CHECKPOINT relies on
        DuckDB >= 1.5 allowing a reader connection to flush the WAL; the
        fallback (catch duckdb.Error -> copy as-is) degrades gracefully
        if a bump rejects it. See doc/design/graph_design.md §9.3
        (Bundle O3) for the full caveat + how to re-test on pin bumps.

        A file another process holds open (a running rebuild) raises
        IOException on connect — that is a normal "busy", logged and
        skipped, never a backup failure.

        A quack-served store is refused up front and returns -1: the
        server child holds the rw lock, so a file-mode open could only
        fail. There is no online backup over the wire yet — stop the
        server (``make quack-stop``) for an offline backup.
        """
        import shutil

        try:
            import duckdb
        except ImportError:
            self._log(logging.WARNING, "duckdb not installed; skipping DuckDB backup")
            return 0
        if not src.exists():
            self._log(logging.INFO, f"{label} absent — backup skipped ({src})")
            return 0
        from helpers.core.duckdb_shared import is_served as _is_served

        if _is_served(src):
            self._log(
                logging.WARNING,
                f"{label} is served by the quack server — backup skipped "
                "(the server holds the rw lock; stop it with `make quack-stop` "
                "for an offline backup)",
            )
            return -1
        try:
            # S3 (duckdb_transient_lock_retry): the whole open+checkpoint
            # window sits under io.lock SH — a concurrent long writer
            # (rebuild, stamp) makes the backup QUEUE instead of hitting
            # the RW hold and skipping; a queued writer waits its turn
            # behind the checkpoint.
            from helpers.misc.duckdb_lock import io_lock as _io_lock

            from helpers.core.duckdb_shared import memory_cap_config

            with _io_lock(src, exclusive=False):
                con = duckdb.connect(str(src), read_only=True, **memory_cap_config())
                try:
                    con.execute("CHECKPOINT;")
                except duckdb.Error as e:
                    self._log(
                        logging.WARNING,
                        f"read-only CHECKPOINT failed ({e}); copying as-is",
                    )
                finally:
                    con.close()
        except (duckdb.Error, OSError) as e:
            self._log(
                logging.WARNING,
                f"{label} busy/unreadable ({type(e).__name__}: {e}); backup skipped",
            )
            return 0
        from helpers.core.zstd_io import compress_file, zst_path

        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._log(
                logging.WARNING,
                f"cannot create backup dir ({e}); {label} backup skipped",
            )
            return 0
        zst_dst = zst_path(dst)
        with tempfile.NamedTemporaryFile(suffix=src.suffix, dir=dst.parent, delete=False) as tf:
            tmp_path = Path(tf.name)
        try:
            shutil.copy2(src, tmp_path)
            if zst_dst.exists():
                zst_dst.unlink()
            size = compress_file(tmp_path, zst_dst)
            self._log(logging.INFO, f"{label} backed up to {zst_dst}")
            return size
        finally:
            tmp_path.unlink(missing_ok=True)

    def _backup_convo_search(self) -> int:
        """Recovery copy of the convo_search primary (vectors included).

        ``memory/convo_search.duckdb`` (pointers + snippets + vectors)
        stays backed up: the embed-store twin (same lane, downtime-window
        insurance — see _backup_embed_store) plus this copy together
        avoid the 2h10m cold re-embed pool lane (2026-09-27). The FTS5
        sidecar ``memory/convo_search_fts.db`` was RETIRED
        2026-11-15 (duckdb_sidecar_fold S5): the native FTS index lives
        inside this store, and a derived lookup index with zero unique
        content adds nothing. Skipped silently while a rebuild holds the
        lock.
        """
        from helpers.maintenance.rebuild_convo_search import (
            REPO,
        )

        idx = REPO / "memory/convo_search.duckdb"
        total = self._duckdb_zstd_backup(
            idx,
            self.backup_path.parent / "convo_search_backup.duckdb",
            label="convo_search index",
        )
        return total

    def _backup_convo_corpus(self) -> int:
        """Tar+zstd copy of the harvested conversation corpus.

        ``memory/data/harness/<harness>/conversations/*.parquet`` is the
        archive of record for harness history the harnesses themselves
        delete (opencode purges sessions, prime purges sessions, zcode
        rotates rollouts). The parquet corpus is derived from harness
        sources, but those sources are exactly what disappears, and the
        timeshift window is finite — so unlike the index this artifact
        has no rebuild path. One tar.zst, ~10 MB for ~35 MB of parquet.
        """
        import tarfile

        from helpers.core.zstd_io import zst_path
        from helpers.maintenance.harvest_conversations import CORPUS_ROOT

        root = Path(CORPUS_ROOT)
        files = sorted(root.glob("*/conversations/*.parquet"))
        if not files:
            self._log(logging.INFO, f"convo corpus empty — backup skipped ({root})")
            return 0
        dst = self.backup_path.parent / "convo_corpus_backup.tar"
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._log(
                logging.WARNING,
                f"cannot create backup dir ({e}); corpus backup skipped",
            )
            return 0
        from compression import zstd

        with zstd.open(zst_path(dst), "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w|") as tar:  # streaming, no temp tar
                for f in files:
                    tar.add(f, arcname=str(f.relative_to(root.parent)))
        size = zst_path(dst).stat().st_size
        self._log(
            logging.INFO,
            f"convo corpus ({len(files)} parquet) backed up to {zst_path(dst)}",
        )
        return size

    def _backup_bili_index(self) -> int:
        """Recovery copy of the billion-context proxy's PRIMARY session store.

        Since billion-context 0.1.214 the proxy persists sessions to
        ``~/.local/share/billion-context/sessions/index.db`` ONLY (the legacy
        JSON envelope is no longer written), so that file is the SOLE durable
        copy of the proxy's sessions. The repo-side harvested corpus keeps
        only the compression summaries, so the RAW proxy history has no other
        recovery path — unlike the other harness stores, whose full
        conversation rows are captured in the harvested parquet corpus
        (``db-backup/convo_corpus_backup.tar.zst``).

        The source is opened READ-ONLY: the live proxy owns that file, and a
        read-write open would take a write lock on the very store the tools
        must never disturb. Three rungs, tried in order (2026-11-20
        hardening after a malformed ``index.db`` refused the first rung):

        1. ``VACUUM INTO`` — a consistent snapshot of a live WAL database
           (one read transaction; the proxy's writer is not blocked) and a
           clean, compacted copy.
        2. online backup API (``Connection.backup``) — page-copy fallback;
           works when logical corruption blocks ``VACUUM INTO``. The result
           is structurally identical to the source, INCLUDING any latent
           corruption, so it is forensic-grade rather than a clean restore
           point.
        3. CLI salvage (``sqlite3 <src> .recover``) — rebuilds a clean DB
           from every reachable row when both SQLite-side paths fail
           (requires the sqlite3 CLI on PATH).

        The produced artifact is ``PRAGMA quick_check``-ed before
        compression; a non-ok verdict ships the copy anyway (something
        recoverable beats nothing) but logs it as FORENSIC-ONLY.
        """
        from helpers.core.zstd_io import compress_file, zst_path
        from helpers.maintenance.harvest_conversations import bili_index_path

        src = bili_index_path()
        if not src.exists():
            self._log(logging.INFO, f"bili proxy index absent — backup skipped ({src})")
            return 0
        dst = self.backup_path.parent / "bili_index_backup.db"
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._log(
                logging.WARNING,
                f"cannot create backup dir ({e}); bili index backup skipped",
            )
            return 0
        fd, staging_name = tempfile.mkstemp(suffix=".db", dir=dst.parent)
        os.close(fd)
        staging = Path(staging_name)
        staging.unlink(missing_ok=True)  # VACUUM INTO refuses an existing target
        try:
            con = connect(src, read_only=True, enable_fk=False)
            try:
                try:
                    con.execute("VACUUM INTO ?", (str(staging),))
                    rung = "snapshot"
                except sqlite3.Error:
                    # Older SQLite builds lack VACUUM INTO, and a malformed
                    # source refuses it too — the online backup API is the
                    # next rung (page-copy; read-only at the source).
                    try:
                        bconn = sqlite3.connect(str(staging))
                        try:
                            con.backup(bconn)
                        finally:
                            bconn.close()
                        rung = "online-backup (forensic)"
                    except sqlite3.Error:
                        # Last rung: salvage every reachable row via the CLI
                        # .recover (clean rebuild; requires the CLI).
                        sqlite3_bin = shutil.which("sqlite3")
                        if sqlite3_bin is None:
                            raise
                        dump = staging.with_suffix(".sql")
                        try:
                            with dump.open("wb") as fh:
                                subprocess.run(  # noqa: S603 - fixed argv, sqlite3 CLI resolved above
                                    [sqlite3_bin, str(src), ".recover"],
                                    check=True,
                                    stdout=fh,
                                    stderr=subprocess.PIPE,
                                )
                            with dump.open("rb") as fh:
                                subprocess.run(  # noqa: S603 - fixed argv, sqlite3 CLI resolved above
                                    [sqlite3_bin, str(staging)],
                                    check=True,
                                    stdin=fh,
                                    stderr=subprocess.PIPE,
                                )
                        finally:
                            dump.unlink(missing_ok=True)
                        rung = "salvage (.recover)"
            finally:
                con.close()
            try:
                chk = sqlite3.connect(str(staging)).execute("PRAGMA quick_check").fetchone()[0]
            except sqlite3.Error as e:
                chk = f"unreadable ({type(e).__name__}: {e})"
            if chk != "ok":
                self._log(
                    logging.WARNING,
                    f"bili proxy index backed up to {zst_path(dst)} "
                    f"[{rung}; quick_check={chk!r}] — FORENSIC-ONLY copy "
                    f"(source malformed)",
                )
            else:
                self._log(
                    logging.INFO,
                    f"bili proxy index backed up to {zst_path(dst)} [{rung}]",
                )
            size = compress_file(staging, zst_path(dst))
        except (sqlite3.Error, OSError, subprocess.CalledProcessError) as e:
            self._log(
                logging.WARNING,
                f"bili proxy index backup skipped ({type(e).__name__}: {e})",
            )
            return 0
        finally:
            staging.unlink(missing_ok=True)
        self._log(logging.INFO, f"bili proxy index backed up to {zst_path(dst)}")
        return size

    def _backup_memory_sidecars(self) -> int:  # noqa: C901  # maintenance population, keep per archived c901_complexity_debt D1 verdict
        """Catch-all: every ``memory/`` + ``memory/data/`` file WITHOUT its
        own registration goes into one tar.zst.

        Operator thesis (2026-09-27): at bare minimum everything under
        ``memory/`` and ``memory/data/`` belongs in ``db-backup/``. The
        big artifacts each have a bespoke routine above (research,
        graph, embed_store, corpus, doc/script search, sources, agent
        traces, model_usage, convo index pair + corpus) because their
        engines need WAL-consistent or checkpointed copies. What is left
        is a long tail of derived matrices, layout JSON, fetch caches,
        worklists and raw ingest drops (~44 MB raw) that nobody had
        registered — a coverage gap, not a judgement.

        Two deny-lists, both deliberate and both logged so the skip is
        auditable rather than silent:

        - SECRETS never enter a backup: ``.env``, service-account JSON,
          anything matching key/credential/token/secret. ``memory/``
          holds live GCP credentials, and a blanket tar would multiply
          them.
        - Transient files are not state: ``*-wal``, ``*-shm``,
          ``*.lock``. The WAL is already merged by the online-backup /
          checkpoint routines of the artifacts that own one.
        """
        import tarfile

        from compression import zstd

        from helpers.core.zstd_io import zst_path

        mem = self.db_path.parent
        data_dir = mem / "data"
        # already covered by a dedicated routine (relative to memory/)
        covered = {
            "research.db",
            "graph.duckdb",
            "embed_store.db",
            "embed_store.duckdb",
            "corpus.duckdb",
            "doc_search.db",
            "memory_search.db",
            "memory_search.duckdb",
            "script_search.duckdb",
            "convo_search.duckdb",
            "note_search.duckdb",
            "data/sources.duckdb",
            "data/agent_traces.duckdb",
            "data/model_usage.duckdb",
            "data/harness",
        }
        secret_re = _SECRET_RE
        transient_suffixes = ("-wal", "-shm", ".lock", ".tmp")
        # A catch-all must not become a way to tar a data lake: one huge
        # drop (model weights, a raw ingest) is LOGGED as a coverage gap
        # and left out, never silently archived and never a failure.
        max_file_bytes = 512 * 2**20

        def _skip(rel: str, size: int) -> str | None:
            if rel in covered:
                return "covered"
            if secret_re.search(Path(rel).name):
                return "secret"
            if rel.endswith(transient_suffixes):
                return "transient"
            if size > max_file_bytes:
                return "oversize"
            return None

        members: list[Path] = []
        seen: set[str] = set()
        skipped: dict[str, list[str]] = {}

        def _corpus_file(rel: str) -> bool:
            # only the harvested corpus has its own tar (T5) — the rest of
            # data/harness/ holds operator artifacts (prime-rlm's
            # memory_trail.md + the pre-consolidation harness_state tarball)
            # that nothing else backs up, so the sweep must take them.
            # Shape: data/harness/<harness>/conversations/<session>.parquet
            parts = Path(rel).parts
            return len(parts) >= 4 and parts[-2] == "conversations"

        for base in (mem, data_dir):
            if not base.exists():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file() and not p.is_symlink():
                    continue
                rel = str(p.relative_to(mem))
                if _corpus_file(rel):
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                why = _skip(rel, size)
                if why:
                    skipped.setdefault(why, []).append(rel)
                    continue
                if rel in seen:
                    continue  # memory/ and memory/data/ walks overlap
                seen.add(rel)
                members.append(p)
        if not members:
            self._log(logging.INFO, "memory sidecars: nothing uncovered — backup skipped")
            return 0
        dst = self.backup_path.parent / "memory_sidecars_backup.tar"
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._log(
                logging.WARNING,
                f"cannot create backup dir ({e}); sidecar backup skipped",
            )
            return 0
        with zstd.open(zst_path(dst), "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w|") as tar:
                for p in members:
                    tar.add(p, arcname=str(p.relative_to(mem)))
        for why, names in sorted(skipped.items()):
            self._log(
                logging.INFO,
                f"memory sidecars: skipped {len(names)} {why} file(s): "
                + ", ".join(sorted(names)[:6])
                + (" …" if len(names) > 6 else ""),
            )
        self._log(
            logging.INFO,
            f"memory sidecars ({len(members)} files) backed up to {zst_path(dst)}",
        )
        return zst_path(dst).stat().st_size

    def _backup_duckdb(self) -> int:
        """Pre-mutation recovery copy of the DuckDB cache file,
        stored zstd-compressed (``<duckdb_backup_path>.zst``).

        Delegates to :meth:`_duckdb_zstd_backup` (the checkpoint-then-copy
        routine, shared with the convo_search index) — see that method for
        the version-sensitive read-only CHECKPOINT caveat and
        doc/design/graph_design.md §9.3 (Bundle O3).

        See https://ducklake.select/docs/stable/duckdb/guides/backups_and_recovery.html
        """
        src, bp = self.duckdb_path, self.duckdb_backup_path
        if src is None or bp is None:
            return 0
        return self._duckdb_zstd_backup(src, bp, label="graph.duckdb")

    # Freelist share above which the file counts as wasted — the P3.6 alert
    # threshold. reclaim_freelist() falls back to a full VACUUM at the same
    # line so a run acts on its own waste instead of only alerting about it.
    WASTED_PCT = 5.0

    # DuckDB dead-block alert thresholds (the F4 metric — see
    # duckdb_block_anatomy). DuckDB has no VACUUM-based reclamation
    # (measured zero on a bloated copy, 2026-11-06), so this alerts
    # toward the compact step instead of acting itself: the
    # maint.py cycle owns the --compact tripwire.
    DUCKDB_DEAD_PCT = 40.0
    DUCKDB_DEAD_BYTES = 1_000_000_000

    def reclaim_freelist(
        self, conn: sqlite3.Connection, auto_vac: int, freelist_before: int
    ) -> str:
        """Reclaim free pages; returns the path taken.

        "skipped"            — freelist=0, nothing to do
        "incremental"        — PRAGMA incremental_vacuum ran and did the job
                               (auto_vacuum=INCREMENTAL only)
        "incremental+vacuum" — incremental ran but more than WASTED_PCT of the
                               file is still freelist → full VACUUM anyway
        "vacuum"             — full VACUUM (auto_vacuum=NONE, or incremental
                               raised and fell back)

        2026-10-13 live measurement: ``incremental_vacuum(5003)`` reclaimed ONE
        page on research.db — no error raised, so the old error-only fallback
        never fired and the run ended by P3.6-alerting at its own 12.5%
        freelist. Hence the re-measure: a full VACUUM is 3.3 s on the current
        270 MB file, cheap enough to always pay when the incremental pass did
        not do the job.
        """
        if auto_vac == 2 and freelist_before > 0:  # 2 == INCREMENTAL
            self._log(logging.INFO, f"incremental_vacuum({freelist_before} pages)")
            try:
                # incremental_vacuum(N) reclaims at most N freelist pages; N=0 means all
                conn.execute(f"PRAGMA incremental_vacuum({int(freelist_before)})")
            except sqlite3.Error as e:
                self._log(
                    logging.WARNING,
                    f"incremental_vacuum failed ({e}); falling back to VACUUM",
                )
                conn.execute("VACUUM")
                return "vacuum"
            freelist_left = conn.execute("PRAGMA freelist_count").fetchone()[0]
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            wasted_pct = (freelist_left / pages * 100.0) if pages else 0.0
            if wasted_pct > self.WASTED_PCT:
                self._log(
                    logging.WARNING,
                    f"incremental_vacuum reclaimed only {freelist_before - freelist_left} of "
                    f"{freelist_before} pages ({wasted_pct:.1f}% freelist left > "
                    f"{self.WASTED_PCT:g}%) — full VACUUM",
                )
                conn.execute("VACUUM")
                return "incremental+vacuum"
            self._log(
                logging.INFO,
                f"incremental_vacuum done: reclaimed {freelist_before - freelist_left} of "
                f"{freelist_before} pages ({wasted_pct:.1f}% left, no full rewrite)",
            )
            return "incremental"
        if freelist_before == 0:
            self._log(logging.INFO, "VACUUM skipped (freelist=0, no wasted pages)")
            return "skipped"
        self._log(
            logging.INFO,
            f"VACUUM (freelist={freelist_before} pages, auto_vacuum={_AUTO_VACUUM_MAP.get(auto_vac, auto_vac)})",
        )
        conn.execute("VACUUM")
        return "vacuum"

    def check(self) -> dict:
        """Read-only diagnostics pass (``--check``): open the target store
        and run every non-mutating diagnostic — no backups, no vacuum, no
        sidecar writes. Engine-agnostic via ``connect_funnel``: a
        ``.duckdb`` target routes to the DuckDB branch (Step 5 funnel).
        DuckDB targets additionally run the first-party FK orphan scan
        (Step 4 checker) over the Step 2 manifest edges.
        """
        from helpers.core.db_engine import connect_funnel, is_duckdb_conn

        result: dict = {"status": "check"}
        conn = connect_funnel(self.db_path, read_only=True)
        try:
            if is_duckdb_conn(conn):
                result["engine"] = "duckdb"
                try:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
                    ).fetchone()
                    result["tables"] = int(row[0]) if row else 0
                except Exception:  # noqa: BLE001 — diagnostic best-effort
                    result["tables"] = None
                try:
                    from helpers.misc.swap_fk_integrity import scan_orphans

                    orphans, checked = scan_orphans(conn)
                    result["fk_orphans"] = orphans
                    result["fk_edges_checked"] = checked
                    result["fk_ok"] = not orphans
                except Exception as e:  # noqa: BLE001 — diagnostic best-effort
                    result["fk_error"] = str(e)
            else:
                result["engine"] = "sqlite"
                result["settings"] = self.settings(conn)
                result["metrics"] = self.metrics(conn)
                result["stat_staleness"] = self.stat_staleness(conn)
            return result
        finally:
            conn.close()

    def run(self) -> dict:  # noqa: C901
        # S4 (duckdb_research_swap_execution): a `.duckdb` research store
        # takes the first-party DuckDB maintenance branch — the SQLite body
        # below is VACUUM/ANALYZE/REINDEX/wal_checkpoint-shaped and cannot
        # run on DuckDB.
        if self.db_path.suffix.lower() == ".duckdb":
            return self._run_duckdb_research()
        steps = [
            "SNAPSHOT",
            "BACKUP",
            "VACUUM",
            "ANALYZE",
            "REINDEX",
            "wal_checkpoint(TRUNCATE)",
            "SNAPSHOT",
            "integrity_check",
            "foreign_key_check",
            "agent_id_guard",
            "provenance_agent_report",
        ]
        if self.duckdb_path and self.duckdb_path.exists():
            steps.extend(["DuckDB BACKUP", "DuckDB CHECKPOINT", "DuckDB VACUUM"])
        if self.dry_run:
            return {"status": "dry_run", "steps": steps}
        self.ensure_paths()
        # autocommit mode: VACUUM/ANALYZE/REINDEX cannot run inside a
        # transaction, so we open with isolation_level=None directly rather
        # than via helpers.core.db.connect() (which opens in deferred mode
        # and exposes no isolation_level kwarg). FK enforcement is irrelevant
        # here — this connection issues no INSERT/UPDATE/DELETE, only DDL +
        # PRAGMA diagnostics (foreign_key_check reports violations regardless
        # of the connection's enforcement flag).
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        try:
            settings = self.settings(conn)
            before = self.metrics(conn)
            before_staleness = self.stat_staleness(conn)
            indexes = self.index_report(conn)

            guard_installed = install_agent_id_guard(conn)
            self._log(
                logging.INFO,
                f"S8 agent_id guard installed: {len(guard_installed)} trigger(s) "
                f"({len(guard_installed) // 2} fact table(s), INSERT+UPDATE)",
            )

            self._log(logging.INFO, f"Backing up to {self.backup_path}")
            backup_size = self._backup(conn)
            if self.backup_sidecars:
                self._backup_embed_store()
                self._backup_corpus()
                self._backup_convo_search()
                self._backup_convo_corpus()
                # The proxy's primary session store is NOT repo-anchored
                # (unlike every store above), but it is the same class of
                # thing: a primary copy with no rebuild path. Under the
                # pure-SQLite default (billion-context 0.1.214+) it holds the
                # proxy's raw messages, which the harvested corpus keeps only
                # as compression summaries. Gated by the same flag for the
                # same reason — it is a heavy production copy.
                self._backup_bili_index()
                self._backup_memory_sidecars()

            # P2.5: incremental vacuum when auto_vacuum==INCREMENTAL and freelist
            # exists; full VACUUM otherwise (the one-time INCREMENTAL migration is
            # --migrate-incremental). 2026-10-14: reclaim_freelist re-measures after
            # the incremental pass and pays for a full VACUUM when >5% waste
            # survives — measured 2026-10-13, incremental_vacuum(5003) moved 1 page.
            auto_vac = None
            try:
                auto_vac = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
            except Exception:
                auto_vac = 0
            freelist_before = before.get("freelist", 0) if isinstance(before, dict) else 0
            self.reclaim_freelist(conn, auto_vac, freelist_before)
            self._log(logging.INFO, "ANALYZE")
            # P1.1: use PRAGMA optimize when available (faster than ANALYZE on large DBs, SQLite 3.32+)
            try:
                conn.execute("PRAGMA optimize")
                self._log(logging.INFO, "PRAGMA optimize done")
            except sqlite3.Error:
                pass
            conn.execute("ANALYZE")
            self._log(logging.INFO, "REINDEX")
            conn.execute("REINDEX")
            # In WAL mode VACUUM's rebuild lives in the -wal file; checkpoint so
            # the on-disk .db reflects the compacted state and the 'after' size is real.
            self._log(logging.INFO, "wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

            after = self.metrics(conn)
            after_staleness = self.stat_staleness(conn)
            # P3.6: monitoring alerts
            for label, m in (("before", before), ("after", after)):
                wpct = m.get("wasted_pct", 0)
                wbytes = m.get("wal_bytes", 0)
                if wpct > self.WASTED_PCT:
                    self._log(
                        logging.WARNING,
                        f"P3.6 alert ({label}): freelist {wpct:.1f}% ({m.get('freelist')} pages) >{self.WASTED_PCT:g}% — consider VACUUM",
                    )
                if wbytes > 67108864:  # 64 MB
                    self._log(
                        logging.WARNING,
                        f"P3.6 alert ({label}): WAL {wbytes} bytes >64 MB — check checkpoint",
                    )

            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            provenance_report = provenance_agent_report(conn)
            if provenance_report["empty_agent_id"] or provenance_report["unregistered_agent_id"]:
                self._log(
                    logging.WARNING,
                    f"S8: '' agent_id rows: {provenance_report['empty_agent_id']}; "
                    f"unregistered: {provenance_report['unregistered_agent_id']} — "
                    "repair via helpers/misc/backfill_row_provenance.py --apply",
                )
            else:
                self._log(
                    logging.INFO,
                    f"S8: provenance clean (registered agents: {provenance_report['registered']})",
                )
        finally:
            conn.close()

        # S3 (store_wide_reclaim): one maint owns the whole estate — the
        # registered sidecars ride after the primary (its backup + reclaim
        # ran first). Per-store isolated: a busy store is a skipped row,
        # never a failed run.
        sidecar_rows = self.maintain_registered_sidecars() if self.maintain_sidecars else []

        result = {
            "status": "complete",
            "settings": settings,
            "backup": {"path": str(self.backup_path), "size": backup_size},
            "before": before,
            "after": after,
            "stat_staleness_before": before_staleness,
            "stat_staleness_after": after_staleness,
            "indexes": indexes,
            "integrity_check": integrity,
            "foreign_key_violations": len(fk_violations),
            "provenance_agent_report": provenance_report,
            "sidecars": sidecar_rows,
        }

        # Optional DuckDB cache maintenance. Runs after SQLite so the
        # connection is closed (DuckDB allows one read-write OR many
        # read-only connections per file, never both).
        if self.duckdb_path and self.duckdb_path.exists():
            result["duckdb"] = self._maintain_duckdb()
        return result

    def _run_duckdb_research(self) -> dict:
        """S4: maintenance branch for a `.duckdb` RESEARCH store.

        The SQLite run() body (VACUUM/ANALYZE/REINDEX/wal_checkpoint/
        integrity_check/foreign_key_check + trigger guard install) is
        engine-shaped and cannot execute here. The DuckDB equivalent:

        - BACKUP: pre-mutation recovery copy via _duckdb_zstd_backup
          (checkpoint-then-copy, shared with the graph cache).
        - CHECKPOINT + VACUUM under the store's io_lock (EX), served-store
          skip identical to _maintain_duckdb.
        - integrity_check / foreign_key_check: the first-party engine
          helpers (db_engine.quick_check / foreign_key_check) — DuckDB has
          no PRAGMA equivalents.
        - agent_id guard: SKIPPED — DuckDB has no triggers; the S8 checks
          ride CHECK constraints in the swap DDL instead.
        - provenance_agent_report: plain SQL, engine-neutral.
        - The registered sidecars, the heavy backup set and the graph-cache
          maintenance still run (same estate tail as the SQLite run()) —
          a served primary skips only its own CHECKPOINT/VACUUM/integrity
          part, never the rest of the estate.
        """
        steps = [
            "BACKUP",
            "CHECKPOINT",
            "VACUUM",
            "integrity_check",
            "foreign_key_check",
            "agent_id_guard (skipped: CHECK constraints)",
            "provenance_agent_report",
        ]
        if self.dry_run:
            return {"status": "dry_run", "engine": "duckdb", "steps": steps}
        self.ensure_paths()
        result: dict = {"engine": "duckdb", "path": str(self.db_path), "steps": steps}

        from helpers.core import db_engine as _db_engine
        from helpers.core.duckdb_shared import is_served as _is_served
        from helpers.core.duckdb_shared import memory_cap_config
        from helpers.misc.duckdb_lock import io_lock as _io_lock

        if _is_served(self.db_path):
            # Served store: the quack child holds the RW file lock — a
            # file-mode open here raises IOException (2026-10-22 precedent
            # on the graph cache). Skip only the primary's own part, with a
            # truthful skip marker; the estate tail below still runs.
            self._log(
                logging.WARNING,
                f"{self.db_path} is served by the quack server — "
                "CHECKPOINT/VACUUM/integrity skipped (stop it with "
                "`make quack-stop` for offline maintenance)",
            )
            result["checkpoint"] = "skipped (served)"
        else:
            if self.backup_path:
                self._log(logging.INFO, f"DuckDB backup → {self.backup_path}")
                import duckdb  # local: only the DuckDB branch needs the engine

                backup_size = self._duckdb_zstd_backup(
                    self.db_path, self.backup_path, label=self.db_path.name
                )
                result["backup"] = {"path": str(self.backup_path), "size": backup_size}

            with _io_lock(self.db_path, exclusive=True):
                con = duckdb.connect(str(self.db_path), **memory_cap_config())
                try:
                    before_size = self.db_path.stat().st_size
                    self._log(logging.INFO, f"DuckDB CHECKPOINT ({self.db_path})")
                    con.execute("CHECKPOINT;")
                    self._log(logging.INFO, "DuckDB VACUUM")
                    con.execute("VACUUM;")
                    con.execute("CHECKPOINT;")
                    after_size = self.db_path.stat().st_size
                    result["before_bytes"] = before_size
                    result["after_bytes"] = after_size
                    # First-party integrity + FK (no PRAGMA surface on DuckDB).
                    integrity = _db_engine.quick_check(con)
                    fk = _db_engine.foreign_key_check(con)
                    result["integrity"] = integrity
                    result["integrity_ok"] = integrity == ["ok"]
                    result["fk_violations"] = len(fk)
                    if fk:
                        self._log(logging.WARNING, f"FK violations: {fk}")
                    result["provenance"] = provenance_agent_report(con)
                finally:
                    con.close()

        # S6: same estate tail as the SQLite run() — the sidecar fold and
        # the graph-cache maintenance ride after the primary regardless of
        # the primary's served-store skip.
        if self.backup_sidecars:
            self._backup_embed_store()
            self._backup_corpus()
            self._backup_convo_search()
            self._backup_convo_corpus()
            # The proxy's primary session store is NOT repo-anchored
            # (unlike every store above), but it is the same class of
            # thing: a primary copy with no rebuild path. Under the
            # pure-SQLite default (billion-context 0.1.214+) it holds the
            # proxy's raw messages, which the harvested corpus keeps only
            # as compression summaries. Gated by the same flag for the
            # same reason — it is a heavy production copy.
            self._backup_bili_index()
            self._backup_memory_sidecars()
        result["sidecars"] = self.maintain_registered_sidecars() if self.maintain_sidecars else []
        if self.duckdb_path and self.duckdb_path.exists():
            result["duckdb"] = self._maintain_duckdb()
        result["status"] = "ok"
        return result

    def _maintain_duckdb(self) -> dict:
        """Back up + CHECKPOINT + VACUUM the DuckDB cache file.

        Order: BACKUP first (pre-mutation recovery copy via CHECKPOINT +
        shutil.copy2), then CHECKPOINT + VACUUM. Skips silently if
        ``self.duckdb_path`` doesn't exist (caller already checks, but
        this method is also defensive).
        """
        if not self.duckdb_path or not self.duckdb_path.exists():
            return {"status": "skipped", "reason": "no file"}
        try:
            import duckdb
        except ImportError:
            self._log(logging.WARNING, "duckdb not installed; skipping DuckDB maintenance")
            return {"status": "skipped", "reason": "duckdb not installed"}

        from helpers.core.duckdb_shared import memory_cap_config

        result: dict = {"path": str(self.duckdb_path)}

        # Pre-mutation recovery backup. Same shape as the SQLite backup:
        # non-versioned, non-compressed, overwritten each run. Distinct
        # from snapshot_db.py's gzipped, git-tracked snapshot.
        if self.duckdb_backup_path:
            self._log(logging.INFO, f"DuckDB backup → {self.duckdb_backup_path}")
            backup_size = self._backup_duckdb()
            if backup_size < 0:  # served store: skipped, see _duckdb_zstd_backup
                result["backup"] = {"path": str(self.duckdb_backup_path), "skipped": "served"}
            else:
                result["backup"] = {
                    "path": str(self.duckdb_backup_path),
                    "size": backup_size,
                }

        before_size = self.duckdb_path.stat().st_size
        self._log(logging.INFO, f"DuckDB CHECKPOINT ({self.duckdb_path})")
        # S3 (duckdb_transient_lock_retry): LOCK_EX spans the
        # checkpoint+VACUUM window — readers queue on the io.lock instead
        # of racing the RW hold.
        from helpers.misc.duckdb_lock import io_lock as _io_lock

        from helpers.core.duckdb_shared import is_served as _is_served

        if _is_served(self.duckdb_path):
            # Quack-served store: the server child holds the 2.0 rw file
            # lock and does its own checkpointing; a file-mode rw connect
            # here raises IOException and would abort the whole maint
            # run (2026-10-22). Skip gracefully instead.
            self._log(
                logging.WARNING,
                f"{self.duckdb_path} is served by the quack server — "
                "CHECKPOINT/VACUUM skipped (stop it with `make quack-stop` "
                "for offline maintenance)",
            )
            result.update(status="ok", checkpoint="skipped (served)")
            return result
        with _io_lock(self.duckdb_path, exclusive=True):
            con = duckdb.connect(str(self.duckdb_path), **memory_cap_config())
            try:
                con.execute("CHECKPOINT;")
                self._log(logging.INFO, "DuckDB VACUUM")
                con.execute("VACUUM;")
                # Final checkpoint to flush VACUUM's rewrite to the main file.
                con.execute("CHECKPOINT;")
            finally:
                con.close()
        after_size = self.duckdb_path.stat().st_size
        self._log(
            logging.INFO,
            f"DuckDB size: {_fmt_bytes(before_size)} → {_fmt_bytes(after_size)}",
        )
        result.update(
            status="ok",
            before_bytes=before_size,
            after_bytes=after_size,
        )
        return result

    def maintain_registered_sidecars(self) -> list[dict]:
        """S3/S4 (store_wide_reclaim): maintain every registered sidecar.

        Per sqlite store (no io_lock — WAL + the engine's own locking bound
        every conflict; house ``connect()``): ``reclaim_freelist`` → ANALYZE
        iff ``sqlite_stat1`` was never primed → ``wal_checkpoint(TRUNCATE)``
        → ``quick_check`` iff mutated. Per duckdb store: ``io_lock(EX)`` →
        CHECKPOINT [+ VACUUM per the registry flag] + the F4 dead-block
        probe (duckdb_block_anatomy, measured over the same connection —
        a nested open would deadlock on our own flock) — a foreign RW
        holder fails the open → skipped. Per-store isolated: a busy store
        is a ``skipped`` row, never a failed run. Every sqlite row
        reports ``wasted_pct``; values above ``WASTED_PCT`` raise the
        P3.6 alert; duckdb rows report ``dead_pct``/``dead_bytes`` above
        the DUCKDB_DEAD_* thresholds.
        """
        rows: list[dict] = []
        for rel in SIDECAR_SQLITE:
            rows.append(self._maintain_sidecar_sqlite(REPO_ROOT / rel, rel))
        try:
            import duckdb
        except ImportError:
            self._log(logging.WARNING, "duckdb not installed — duckdb sidecars skipped")
            return rows
        from helpers.misc.duckdb_lock import io_lock

        from helpers.core.duckdb_shared import memory_cap_config

        for rel, vacuum in SIDECAR_DUCKDB:
            p = REPO_ROOT / rel
            row: dict = {"store": rel, "engine": "duckdb"}
            if not p.exists():
                row["action"] = "absent"
                rows.append(row)
                continue
            t0 = time.time()
            try:
                with io_lock(p, exclusive=True):
                    con = duckdb.connect(str(p), **memory_cap_config())
                    try:
                        con.execute("CHECKPOINT")
                        if vacuum:
                            con.execute("VACUUM")
                            # Flush VACUUM's rewrite out of the WAL.
                            con.execute("CHECKPOINT")
                        # F4: the DuckDB waste metric, measured AFTER the
                        # checkpoint (dead blocks only exist on disk here).
                        from helpers.maintenance.duckdb_block_anatomy import anatomy_from_con

                        a = anatomy_from_con(con, p)
                    finally:
                        con.close()
                row["action"] = "checkpoint+vacuum" if vacuum else "checkpoint"
                if a.get("status") == "ok":
                    row["dead_blocks"] = a["dead_blocks"]
                    row["dead_pct"] = a["dead_pct"]
                    row["dead_bytes"] = a["dead_bytes"]
            except duckdb.IOException as e:  # foreign RW holder -> never force
                row["action"] = f"skipped ({type(e).__name__})"
                self._log(logging.WARNING, f"{rel}: {row['action']}")
            except Exception as e:  # noqa: BLE001  # per-store isolation IS the contract
                row["action"] = f"error ({type(e).__name__})"
                self._log(logging.ERROR, f"{rel}: {row['action']}: {e}")
            row["secs"] = round(time.time() - t0, 2)
            # F4 alert, P3.6 shape: advisory warning toward the compact
            # step (the maint cycle owns the --compact tripwire; db_maint
            # never compacts DuckDB — VACUUM reclaims zero here).
            if (
                row.get("dead_pct", 0) > self.DUCKDB_DEAD_PCT
                or row.get("dead_bytes", 0) > self.DUCKDB_DEAD_BYTES
            ):
                self._log(
                    logging.WARNING,
                    f"F4 alert ({rel}): dead blocks {row['dead_pct']}% "
                    f"dead / {row['dead_bytes'] / 1e9:.2f} GB — compact "
                    f"(rebuild_convo_search.py --compact) is the only compactor",
                )
            rows.append(row)
        return rows

    def _maintain_sidecar_sqlite(self, p: Path, rel: str) -> dict:
        """One registered sqlite sidecar, isolated (never raises)."""
        row: dict = {"store": rel, "engine": "sqlite"}
        if not p.exists():
            row["action"] = "absent"
            return row
        if p.stat().st_size == 0:
            row["action"] = "skipped (0-byte artifact)"
            return row
        t0 = time.time()
        try:
            conn = connect(p)
            try:
                pages = conn.execute("PRAGMA page_count").fetchone()[0]
                freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
                auto_vac = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
                row["wasted_pct"] = round(freelist / pages * 100.0, 1) if pages else 0.0
                mode = self.reclaim_freelist(conn, auto_vac, freelist)
                if mode != "skipped":
                    # WAL: VACUUM's rebuild lives in the -wal file; the
                    # checkpoint makes the on-disk .db the real post-sweep
                    # size and quick_check pays only on a mutated store.
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    row["quick"] = conn.execute("PRAGMA quick_check").fetchone()[0]
                try:
                    stat1 = conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]
                except sqlite3.Error:
                    stat1 = -1  # never primed
                if stat1 <= 0:
                    conn.execute("ANALYZE")
                    row["analyzed"] = True
            finally:
                conn.close()
            row["action"] = mode
            if row.get("quick", "ok") != "ok":
                self._log(logging.ERROR, f"{rel}: quick_check: {row['quick']}")
        except Exception as e:  # noqa: BLE001  # per-store isolation IS the contract
            if isinstance(e, sqlite3.Error) and (
                "locked" in str(e).lower() or "busy" in str(e).lower()
            ):
                # Single-writer contention: the designed degradation, same
                # shape as the DuckDB skip.
                row["action"] = "skipped (database is locked)"
                self._log(logging.WARNING, f"{rel}: {row['action']}")
            else:
                row["action"] = f"error ({type(e).__name__})"
                self._log(logging.ERROR, f"{rel}: {row['action']}: {e}")
        row["secs"] = round(time.time() - t0, 2)
        # S4: the P3.6 waste alert generalized to every sqlite store in the
        # estate — the census value is what accumulated since the last run.
        if row.get("wasted_pct", 0) > self.WASTED_PCT:
            self._log(
                logging.WARNING,
                f"P3.6 alert ({rel}): freelist {row['wasted_pct']}% "
                f">{self.WASTED_PCT:g}% — consider VACUUM",
            )
        return row


def _print_report(r: dict) -> None:  # noqa: C901
    if r.get("engine") == "duckdb":
        # S4: the DuckDB research-store branch carries a different result
        # shape (no PRAGMA settings/metrics/indexes; first-party integrity).
        print("=== BACKUP (duckdb) ===")
        if r.get("backup"):
            b = r["backup"]
            print(f"-> {b.get('path')} ({_fmt_bytes(b.get('size', 0))})")
        else:
            # Served store: the file is RW-locked by the quack child, the
            # checkpoint-then-copy backup cannot open it (busy → skip).
            print("-> skipped (served store)")
        print("\n=== MAINTENANCE ===")
        if r.get("checkpoint") == "skipped (served)":
            print("CHECKPOINT: skipped (served)  VACUUM: skipped (served)")
            print("integrity: skipped (served)")
        else:
            print(
                f"CHECKPOINT: ok  VACUUM: ok  "
                f"({r.get('before_bytes', 0)} -> {r.get('after_bytes', 0)} B)"
            )
            print(f"integrity_ok: {r.get('integrity_ok')}  fk_violations: {r.get('fk_violations')}")
        print("agent_id guard: skipped (CHECK constraints in DDL)")
        prov = r.get("provenance") or {}
        print(
            f"provenance: registered={prov.get('registered', 0)} "
            f"empty={prov.get('empty_agent_id', {})} "
            f"unregistered={prov.get('unregistered_agent_id', {})}"
        )
        print("\n=== SIDECARS (store_wide_reclaim estate) ===")
        for row in r.get("sidecars", []):
            note = f"  wasted {row['wasted_pct']}%" if "wasted_pct" in row else ""
            print(
                f"{row['store']:36} {row['engine']:6} {row['action']:28}{note}  {row.get('secs', '?')}s"
            )
        return
    s = r["settings"]
    print("=== SETTINGS ===")
    print(
        f"journal_mode={s.get('journal_mode')}  synchronous={s.get('synchronous')}  "
        f"auto_vacuum={s.get('auto_vacuum')}  cache_size={s.get('cache_size')}  "
        f"page_size={s.get('page_size')}  encoding={s.get('encoding')}"
    )

    def metrics_line(label, m):
        print(
            f"{label}: file={_fmt_bytes(m['file_size'])}  pages={m['pages']}  "
            f"freelist={m['freelist']} ({m['wasted_pct']:.1f}%, "
            f"{_fmt_bytes(m['wasted_bytes'])} wasted)"
        )

    def staleness_line(label, st):
        if not st:
            print(f"{label}: (no sqlite_stat1 — ANALYZE had not run)")
            return
        parts = []
        for tbl, d in st.items():
            tag = "STALE" if d["stale"] else "fresh"
            parts.append(f"{tbl} stat={d['stat']} live={d['live']} {tag}")
        print(f"{label}: " + "; ".join(parts))

    print("\n=== BEFORE ===")
    metrics_line("metrics", r["before"])
    staleness_line("stat_staleness", r["stat_staleness_before"])

    print(f"\n=== BACKUP ===\n-> {r['backup']['path']} ({_fmt_bytes(r['backup']['size'])})")

    print("\n=== MAINTENANCE ===\nVACUUM: ok\nANALYZE: ok\nREINDEX: ok")

    print("\n=== SIDECARS (store_wide_reclaim estate) ===")
    for row in r.get("sidecars", []):
        note = f"  wasted {row['wasted_pct']}%" if "wasted_pct" in row else ""
        dead = (
            f"  dead {row['dead_pct']}% ({_fmt_bytes(row['dead_bytes'])})"
            if "dead_pct" in row
            else ""
        )
        quick = f"  quick={row['quick']}" if "quick" in row else ""
        print(
            f"{row['store']:36} {row['engine']:6} {row['action']:28}"
            f"{note}{dead}{quick}  {row.get('secs', '?')}s"
        )

    print("\n=== AFTER ===")
    metrics_line("metrics", r["after"])
    staleness_line("stat_staleness", r["stat_staleness_after"])

    print("\n=== INDEXES ===")
    for entry in r["indexes"]:
        table = entry["table"]
        idxs = entry["indexes"]
        rc = entry["row_count"]
        user = [i for i in idxs if i["origin"] == "c"]
        auto = [i for i in idxs if i["origin"] != "c"]
        redundant = [i["name"] for i in idxs if i["redundant_with"]]
        empty = rc == 0
        flags = []
        if redundant:
            flags.append(f"redundant={redundant}")
        else:
            flags.append("redundancy=none")
        if empty:
            flags.append("EMPTY-TABLE")
        print(f"{table}: {rc} rows; {len(user)} user + {len(auto)} auto; " + "; ".join(flags))
        for i in idxs:
            attrs = []
            if i["unique"]:
                attrs.append("unique")
            if i["origin"] != "c":
                attrs.append(i["origin"])  # 'pk' or 'u'
            if i["partial"]:
                attrs.append("partial")
            # Surface non-default collation (NOCASE indexes look like plain
            # column indexes otherwise and are easy to mistake for redundant).
            non_default = [
                f"{c}:{col}" for c, col in zip(i["columns"], i["collations"]) if col != "BINARY"
            ]
            if non_default:
                attrs.append("collation=" + ",".join(non_default))
            if i["redundant_with"]:
                attrs.append(f"REDUNDANT-WITH:{i['redundant_with']}")
            if i["empty_table"]:
                attrs.append("EMPTY-INDEX: 0 rows")
            suffix = f" ({', '.join(attrs)})" if attrs else ""
            print(f"  {i['name']} {i['columns']}{suffix}")

    print("\n=== INTEGRITY ===")
    print(f"integrity_check: {r['integrity_check']}")
    print(f"foreign_key_check: {r['foreign_key_violations']} violations")
    p = r.get("provenance_agent_report") or {}
    print(
        f"provenance_agents: {p.get('registered', '?')} registered; "
        f"empty-agent_id rows: {p.get('empty_agent_id', {})}; "
        f"unregistered: {p.get('unregistered_agent_id', {})}"
    )


def _run_sync_check(root: Path) -> dict:
    out = {}
    for name, rel in _SYNC_HELPERS:
        path = root / rel
        if not path.exists():
            out[name] = {"exit": None, "note": f"missing: {path}"}
            continue
        # sys.executable, not a PATH-resolved "python3": sync helpers must
        # run under the same interpreter (venv or not) running db_maint.
        proc = subprocess.run([sys.executable, str(path)], capture_output=True, text=True)  # noqa: S603  # list-form call; shell=False (default); args are constants/controlled paths
        tail = "\n".join((proc.stdout or "").strip().splitlines()[-3:])
        out[name] = {"exit": proc.returncode, "tail": tail}
    return out


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    parser = argparse.ArgumentParser(
        description="Maintenance for the canonical research store "
        "(memory/research.duckdb; --db memory/research.db keeps the SQLite rollback path)."
    )
    parser.add_argument(
        "--db",
        default="memory/research.duckdb",
        help="Path to the research store (relative to repo root).",
    )
    parser.add_argument(
        "--backup",
        default="db-backup/research_backup.duckdb",
        help="Backup path (will be created if needed).",
    )
    parser.add_argument(
        "--duckdb",
        default="memory/graph.duckdb",
        help="Path to the DuckDB cache file (relative to repo root). Maintenance is skipped if the file is absent.",
    )
    parser.add_argument(
        "--duckdb-backup",
        default="db-backup/graph_backup.duckdb",
        help="Pre-mutation DuckDB recovery backup path (relative to repo root). Overwritten each run.",
    )
    parser.add_argument(
        "--skip-duckdb",
        action="store_true",
        help="Skip DuckDB maintenance even if the file exists.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned operations without executing them.",
    )
    parser.add_argument(
        "--log", default="INFO", help="Logging level (DEBUG, INFO, WARNING, ERROR)."
    )
    parser.add_argument(
        "--no-backup-sidecars",
        action="store_true",
        help="Skip the production sidecar backups (embed store, convo_search "
        "index + corpus tar, memory/ catch-all). These copy hundreds of MB "
        "of REPO-anchored live state per run — the convo index alone was "
        "2.5 GB after the pure-duckdb vector inline (2026-11-05), which is "
        "what made every hermetic maint-chain run pay a 22 s live-store "
        "backup (qa gate regression, 2026-11-08). CLI mirror of the "
        "DBMaintainer(backup_sidecars=False) the unit tests already use.",
    )
    parser.add_argument(
        "--skip-sidecar-maintenance",
        action="store_true",
        help="Skip the registered sidecar maintenance lane entirely "
        "(CHECKPOINT/VACUUM/F4-probe on every memory/ sidecar). The "
        "hermetic maint-chain shim uses this: its --db is a tmp project "
        "store, but the sidecar registry is REPO-anchored live state — "
        "maintaining it from a non-live test is a hermeticity tier-A "
        "violation (qa advisory run 4928; 70 write-touch violations)",
    )
    parser.add_argument(
        "--sync-check",
        action="store_true",
        help="After maintenance, run verify_notes.py + database_integrity_check.py.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read-only diagnostics pass (Step 6): open the --db store and "
        "run the non-mutating diagnostics only — no backups, no vacuum. "
        "A .duckdb target routes through the Step 5 funnel and adds the "
        "Step 4 FK orphan scan. Exit 0 when the store opens and all "
        "diagnostics pass (duckdb: fk_ok; sqlite: no hard errors).",
    )
    parser.add_argument(
        "--migrate-incremental",
        action="store_true",
        help="One-time migration: set PRAGMA auto_vacuum=INCREMENTAL and VACUUM to convert file (P2.5). File will be rewritten once.",
    )
    args = parser.parse_args(argv)

    log_level = getattr(logging, args.log.upper(), logging.INFO)
    logging.basicConfig(level=log_level, format=LOG_FORMAT)

    # P2.5 one-time migration: convert auto_vacuum NONE -> INCREMENTAL
    if args.migrate_incremental:
        import sqlite3 as _sqlite3

        root_m = REPO_ROOT
        dbp = Path(args.db)
        if not dbp.is_absolute():
            dbp = root_m / dbp
        if not dbp.exists():
            print(f"DB not found for migration: {dbp}", file=sys.stderr)
            return 1
        mcon = _sqlite3.connect(str(dbp), isolation_level=None)
        try:
            cur = mcon.execute("PRAGMA auto_vacuum").fetchone()[0]
            print(f"auto_vacuum before: {_AUTO_VACUUM_MAP.get(cur, cur)} ({cur})")
            if cur != 2:
                print("Setting PRAGMA auto_vacuum=INCREMENTAL and VACUUMing (one-time rewrite)...")
                mcon.execute("PRAGMA auto_vacuum = INCREMENTAL")
                mcon.execute("VACUUM")
                cur2 = mcon.execute("PRAGMA auto_vacuum").fetchone()[0]
                print(f"auto_vacuum after: {_AUTO_VACUUM_MAP.get(cur2, cur2)} ({cur2})")
                print("Migration complete — future maint will use incremental_vacuum.")
            else:
                print("Already INCREMENTAL — nothing to do.")
        finally:
            mcon.close()
        return 0

    root = REPO_ROOT
    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = root / db_path
    backup_path = Path(args.backup)
    if not backup_path.is_absolute():
        backup_path = root / backup_path
    duckdb_path: Path | None = None
    duckdb_backup_path: Path | None = None
    if not args.skip_duckdb:
        dp = Path(args.duckdb)
        duckdb_path = dp if dp.is_absolute() else root / dp
        dbk = Path(args.duckdb_backup)
        duckdb_backup_path = dbk if dbk.is_absolute() else root / dbk

    maintainer = DBMaintainer(
        db_path,
        backup_path,
        dry_run=args.dry_run,
        logger=logging.getLogger("db_maint"),
        duckdb_path=duckdb_path,
        duckdb_backup_path=duckdb_backup_path,
        backup_sidecars=not args.no_backup_sidecars,
        maintain_sidecars=not args.skip_sidecar_maintenance,
    )
    if args.check:
        try:
            summary = maintainer.check()
        except Exception as e:  # noqa: BLE001 — CLI hard-error path: any open/diagnostic failure → rc 1
            print(f"ERROR: {e}")
            return 1
        print(json.dumps(summary, indent=2, default=str))
        if summary.get("engine") == "duckdb":
            return 0 if summary.get("fk_ok", False) else 1
        return 0
    try:
        results = maintainer.run()
    except FileNotFoundError as e:
        print(f"ERROR: {e}")
        return 1
    except Exception as e:
        print(f"ERROR during maintenance: {e}")
        return 2

    if args.dry_run:
        print("Dry run. Planned steps:")
        for step in results["steps"]:
            print(f"  - {step}")
        return 0

    _print_report(results)

    sync_ok = True
    if args.sync_check:
        print("\n=== SYNC CHECK (DB <-> filesystem) ===")
        for name, res in _run_sync_check(root).items():
            exit_code = res["exit"]
            ok = exit_code == 0
            sync_ok = sync_ok and ok
            mark = "PASS" if ok else "FAIL"
            print(f"{name}: exit={exit_code} [{mark}]")
            if res.get("tail"):
                for line in res["tail"].splitlines():
                    print(f"  {line}")

    # exit non-zero if integrity failed, FK violations, or sync-check failed
    if results.get("engine") == "duckdb":
        # S4: first-party shapes (integrity list == ['ok'], fk count).
        # S6: a served primary skips its integrity part — absent
        # integrity_ok is a truthful skip, not a failure (rc stays 0).
        healthy = (
            results.get("integrity_ok", True) and results.get("fk_violations", 0) == 0 and sync_ok
        )
    else:
        healthy = (
            results["integrity_check"] == "ok"
            and results["foreign_key_violations"] == 0
            and sync_ok
        )
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
