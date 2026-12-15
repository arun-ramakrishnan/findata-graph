#!/usr/bin/env python3
"""gate_query — DuckDB-indexed search over the repo's gate run reports.

The append-only ``outputs/*_report.md`` corpus (main + worktree copies
under ``outputs/wt/<name>/``) is already machine-shaped:
``# make <gate>`` headers, ``**Generated/Started/Elapsed**`` meta lines,
``| leg | seconds | status |`` tables. This tool indexes that corpus
incrementally (byte-offset: only new bytes are parsed; the trailing
incomplete run stays pending until its summary row lands) and answers
the two prompts actually ask:

    latest      digest of the newest run (when, wall, exit, legs)
                (--gate defaults to qa; --gate all = newest run PER gate)
    recent      last N runs of a gate, PASS/FAIL each (--tests for ids)
    failures    failed legs + failed test node_ids + error heads
    tests       per-test rows for a run (slowest first; --outcome, --limit),
                 --group-by file|class|worker aggregates, or history
                 by --node/--marker/--slowest
    compare     compare two indexed runs
    clusters    group recurring normalized test failures
    artifacts   read-only generic gate artifact records
    timing      per-leg timing history vs budget
    grep        keyword over failure text
    rotate      archive run prefixes to outputs/archives/*.zst (dry-run default;
                also fired automatically past 32 MB by an APPLY refresh — S9;
                keep policy: last 30 runs per report, rotate past 8 MB —
                override with --keep-runs / --max-mb)
    refresh     force (re)index (--full rebuilds; default incremental;
                --check reports drift without indexing, exit 1 when behind)

Refresh runs automatically before every verb. The reports stay the
source of truth; the index (``outputs/gate_runs.duckdb``) is derived
and rebuildable. Parsing truth lives in search_tui (regexes + block
builders imported — one parser, two surfaces).

Examples:
    python3 helpers/misc/gate_query.py latest
    python3 helpers/misc/gate_query.py failures --full
    python3 helpers/misc/gate_query.py latest -wt graph_algos   # -wt = --wt
    python3 helpers/misc/gate_query.py timing --leg graph_l1_centrality --last 20
    python3 helpers/misc/gate_query.py rotate --apply --keep-runs 30

Root override for tests: env ``GATE_QUERY_ROOT`` (default: this repo's
``outputs/``); the DB lands at ``<root>/gate_runs.duckdb`` unless
``GATE_QUERY_DB`` says otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
from compression.zstd import ZstdError, compress, decompress

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from helpers.core import jsonio  # noqa: E402  (parse side of the orjson cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.duckdb_shared import memory_cap_config  # noqa: E402
from helpers.misc import search_tui as st  # noqa: E402  (stdlib-only at import)

REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROOT = REPO_ROOT / "outputs"
ROOT = Path(os.environ.get("GATE_QUERY_ROOT", _DEFAULT_ROOT))
DB_PATH = Path(os.environ.get("GATE_QUERY_DB", ROOT / "gate_runs.duckdb"))
ERR_CAP = 16_000  # per-test err_blob cap
TEST_ARTIFACT_SCHEMA = "test-facts.v1"
ARTIFACT_SCHEMA = "gate-artifact.v1"
# Per-step stdout logs retained beside the junit (tests/run_gate_report.py).
_STEP_LOG_SUFFIX = ".log"

_STARTED_RE = re.compile(r"\*\*Started:\*\*\s+([\d: -]+)")
_COMMIT_RE = re.compile(r"\*\*Commit:\*\*\s*([0-9a-f]+)")
_WT_RE = re.compile(r"\*\*Worktree:\*\*\s*(\S+)")
_EXIT_RE = re.compile(r"\*\*Exit:\*\*\s*(\d+)")
_ARTIFACTS_RE = re.compile(r"\*\*Artifacts:\*\*\s+(\S+)")
_SUMMARY_ROW_RE = re.compile(r"^\|\s*\*\*", re.MULTILINE)
_FAILED_LINE_RE = re.compile(r"^(FAILED|ERROR)\s+(\S+)")
_WARNING_RE = re.compile(
    r"(?:\b(?:UserWarning|DeprecationWarning|FutureWarning|PendingDeprecationWarning|"
    r"RuntimeWarning|SyntaxWarning|ResourceWarning|PytestWarning|ImportWarning)\s*:|"
    r":\d+(?::\d+)?:\s+warning(?:\[[^\]]+\])?\s+|^(?:warning|warn)\s*:)",
    re.IGNORECASE,
)
_TS_FMT = "%Y-%m-%d %H:%M:%S"

SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS run_seq;
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY DEFAULT nextval('run_seq'),
    src_rel TEXT NOT NULL,
    wt TEXT NOT NULL DEFAULT '',
    gate TEXT NOT NULL,
    started_at TIMESTAMP,
    generated_at TIMESTAMP,
    elapsed_s DOUBLE,
    jobs INTEGER,
    python_ver TEXT,
    commit_sha TEXT,
    patch_name TEXT,
    exit_code INTEGER,
    summary TEXT,
    header_offset UBIGINT NOT NULL,
    nbytes UBIGINT,
     junit_path TEXT,
     arch_path TEXT,
     artifact_schema TEXT,
     artifact_dir TEXT,
     artifact_state TEXT,
     complete BOOLEAN NOT NULL DEFAULT TRUE
 );

CREATE TABLE IF NOT EXISTS legs (
    run_id INTEGER NOT NULL,
    leg TEXT NOT NULL,
    seconds DOUBLE,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bench (
    run_id INTEGER NOT NULL,
    bench TEXT NOT NULL,
    seconds DOUBLE NOT NULL,
    budget_s DOUBLE,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
    run_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_s DOUBLE,
    message TEXT,
    fingerprint TEXT,
    metadata_json TEXT,
    schema TEXT NOT NULL,
    source_rel TEXT,
    source_offset UBIGINT
);
CREATE TABLE IF NOT EXISTS test_facts (
    run_id INTEGER NOT NULL,
    leg TEXT NOT NULL,
    node_id TEXT NOT NULL,
    file TEXT,
    outcome TEXT NOT NULL,
    seconds DOUBLE,
    phase TEXT,
    phase_seconds_json TEXT,
    markers_json TEXT,
    file_line INTEGER,
    err_head TEXT,
    err_blob TEXT,
    error_fingerprint TEXT,
    worker TEXT,
    artifact_schema TEXT NOT NULL
);
ALTER TABLE test_facts ADD COLUMN IF NOT EXISTS phase_seconds_json TEXT;
CREATE INDEX IF NOT EXISTS test_facts_node_idx ON test_facts(node_id, run_id);
CREATE INDEX IF NOT EXISTS test_facts_error_idx ON test_facts(error_fingerprint, run_id);
CREATE INDEX IF NOT EXISTS artifacts_kind_target_idx ON artifacts(kind, target, run_id);
CREATE INDEX IF NOT EXISTS artifacts_status_idx ON artifacts(status, run_id);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS artifact_schema TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS artifact_dir TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS artifact_state TEXT;
ALTER TABLE legs ADD COLUMN IF NOT EXISTS err_head TEXT;
CREATE TABLE IF NOT EXISTS parse_state (
    src_rel TEXT PRIMARY KEY,
    parse_offset UBIGINT NOT NULL,
    size UBIGINT NOT NULL,
    mtime_ns BIGINT NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
"""

# ---------------------------------------------------------------- SQL fragment registry


_FILTER_CLAUSE_TABLES = ("b", "l", "r", "a", "tf")


_FILTER_CLAUSES: dict[str, str] = {
    # The only permitted filter fragments in this module are the keys of
    # _FILTER_CLAUSES. Every WHERE-clause interpolation site either appends
    # literal fragments to a `where` list (the canonical safe builder —
    # see cmd_artifacts / _cluster_payload) or routes through this registry.
    # Values are f-string templates with a single {table} hole so each
    # fragment is bound to its table alias by construction; the accessor
    # raises KeyError for anything not explicitly allowlisted, so no new
    # fragment can be introduced without passing through the allowlist.
    "notfail_notskip": (
        " AND {table}.status NOT LIKE '%FAIL%' AND {table}.status NOT LIKE '%SKIP%'"
    ),
}


def _filter_clause(table: str, key: str) -> str:
    """Return an allowlisted filter fragment for `table` and `key`.

    Raises KeyError if `table` is not in _FILTER_CLAUSE_TABLES or `key`
    is not in _FILTER_CLAUSES, so unbounded WHERE-clause construction is
    caught at the point of introduction rather than at query time.
    """
    if table not in _FILTER_CLAUSE_TABLES:
        msg = f"table {table!r} not allowlisted; allowed: {_FILTER_CLAUSE_TABLES}"
        raise KeyError(msg)
    if key not in _FILTER_CLAUSES:
        msg = f"fragment {key!r} not allowlisted; allowed keys: {list(_FILTER_CLAUSES)}"
        raise KeyError(msg)
    return _FILTER_CLAUSES[key].format(table=table)


# ---------------------------------------------------------------- helpers


def connect() -> duckdb.DuckDBPyConnection:
    from helpers.misc.duckdb_lock import connect_with_lock_retry

    # S2 (duckdb_transient_lock_retry): two concurrent gate_query
    # invocations (query + refresh) race this RW open; the ladder
    # absorbs the transient conflict.
    con = connect_with_lock_retry(lambda: duckdb.connect(str(DB_PATH), **memory_cap_config()))
    con.execute(SCHEMA)
    _drop_legacy_tests_table(con)
    _heal_dead_junit_paths(con)
    return con


def _drop_legacy_tests_table(con) -> None:
    """Single per-test store (gate_query_single_facts_table S1).

    The legacy ``tests`` table duplicated every junit row already held in
    ``test_facts``. Its only non-duplicated rows are failures parsed from the
    pytest ``-ra`` summary for runs whose junit was never retained; those are
    carried over (file/phase/worker/seconds NULL, schema tag
    ``test-facts.text-ra``) before the table is dropped. Idempotent: a no-op
    once the table is gone. No compatibility view, by operator ruling."""
    exists = con.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name = 'tests' AND table_type = 'BASE TABLE'"
    ).fetchone()[0]
    if not exists:
        return
    con.execute(
        """INSERT INTO test_facts
             (run_id, leg, node_id, file, outcome, seconds, phase, markers_json,
              file_line, err_head, err_blob, error_fingerprint, worker, artifact_schema)
           SELECT t.run_id, t.leg, t.node_id, NULL, t.outcome, NULL, NULL, NULL,
                  NULL, t.err_head, t.err_blob, NULL, NULL, 'test-facts.text-ra'
           FROM tests t
            WHERE NOT EXISTS (SELECT 1 FROM test_facts f
                               WHERE f.run_id = t.run_id AND f.node_id = t.node_id)"""
    )
    con.execute("DROP TABLE tests")


def _heal_dead_junit_paths(con) -> int:
    """Clear ``runs.junit_path`` rows that name a file which is gone.

    Per-run junit copies under ``.artifacts/`` stopped being retained on
    2026-11-29 and the existing ones were deleted, so for every earlier run
    the column pointed at nothing while the facts stayed indexed. Such a
    row is set to NULL and the run's ``artifact_state`` is recomputed from
    what its artifact dir still holds (step logs, or nothing). Idempotent:
    no rows match once healed. Returns the number of runs healed."""
    rows = con.execute(
        "SELECT run_id, gate, wt, artifact_dir FROM runs WHERE junit_path LIKE '%/.artifacts/%'"
    ).fetchall()
    healed = 0
    for run_id, gate, wt, artifact_dir in rows:
        junit, state = _retained_artifact_junit(gate, wt, artifact_dir)
        if junit is not None:
            continue  # a copy still exists (older tree): leave the row alone
        con.execute(
            "UPDATE runs SET junit_path = NULL, artifact_state = ? WHERE run_id = ?",
            [state, run_id],
        )
        healed += 1
    return healed


# The live index lost every PRIMARY KEY and column default on 2026-11-19
# (gate-arc window): all nine tables came back constraint-less, so the
# `INSERT ... RETURNING run_id` store path started yielding NULL run_ids
# and every run_id-keyed verb went blind (`recent`/`failures` reported
# PASS for failed runs). SCHEMA's CREATE TABLE IF NOT EXISTS cannot
# retrofit constraints onto existing tables, so refresh detects the wipe
# and `--full` heals it IN PLACE: keyed rows are preserved with their ids
# (their junit-derived tests rows cannot all be re-derived — artifact
# retention rotates the junit away), NULL-keyed runs are dropped and
# re-ingested from the reports by rewinding parse_state, and run_seq
# restarts past the highest preserved id.

_HEAL_TABLES = ("runs", "legs", "bench", "artifacts", "test_facts")


def _index_schema_defects(con) -> list[str]:
    """Key invariants index correctness relies on, as human-readable defects.

    Empty list = healthy. Checks what the store path actually depends on:
    the runs.run_id identity (PK + DEFAULT nextval('run_seq') + NOT NULL)
    and NOT NULL on every child run_id. parse_state's missing PK is NOT a
    defect — refresh's explicit DELETE+INSERT upsert is deliberately
    correct on both the legacy (no-PK) and current schemas — but the heal
    rebuilds parse_state with its PK anyway. The legacy `tests` table is gone (single_facts_table S1):
    `test_facts` is the only per-test store. The maint_* tables are
    another writer's (maint_timing) and assign ids explicitly, so they
    are not checked here.
    """
    expected_pks = {"runs": ("run_id",)}
    have = {
        (row[0], tuple(row[1]))
        for row in con.execute(
            "SELECT table_name, constraint_column_names FROM duckdb_constraints() "
            "WHERE constraint_type = 'PRIMARY KEY'"
        ).fetchall()
    }
    cols = {
        (row[0], row[1]): (row[2], row[3])
        for row in con.execute(
            "SELECT table_name, column_name, column_default, is_nullable "
            "FROM information_schema.columns WHERE table_schema = 'main'"
        ).fetchall()
    }
    defects: list[str] = []
    for table, key in expected_pks.items():
        if (table, key) not in have:
            defects.append(f"{table} lost its PRIMARY KEY on {key}")
    run_id = cols.get(("runs", "run_id"))
    if run_id is None:
        defects.append("runs.run_id missing")
    else:
        if run_id[0] != "nextval('run_seq')":
            defects.append("runs.run_id lost its DEFAULT nextval('run_seq')")
        if run_id[1] != "NO":
            defects.append("runs.run_id lost NOT NULL")
    for child in ("legs", "bench", "artifacts", "test_facts"):
        col = cols.get((child, "run_id"))
        if col is not None and col[1] != "NO":
            defects.append(f"{child}.run_id lost NOT NULL")
    return defects


def _heal_index_schema(con) -> dict:
    """Rebuild the report-side tables with SCHEMA's constraints in place.

    Preserves keyed rows (explicit-id copy) and their children, drops the
    NULL-keyed runs for re-ingestion (parse_state rewound to the earliest
    dropped block per report copy), and restarts run_seq past the highest
    preserved id. Backs the database file up (plus a live .wal) before
    touching anything. parse_state is rebuilt too so the src_rel PRIMARY
    KEY lands on every file, legacy or not.
    """
    paths = [
        row[0] for row in con.execute("SELECT path FROM duckdb_databases()").fetchall() if row[0]
    ]
    if not paths:
        raise RuntimeError("heal: the index database is not file-backed")
    src = Path(paths[0])
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = src.with_name(src.name + f".pre-heal-{stamp}.bak")
    con.execute("CHECKPOINT")  # merge the WAL so the copy is complete
    shutil.copy2(src, backup)
    wal = src.with_name(src.name + ".wal")
    if wal.exists():
        shutil.copy2(wal, backup.with_name(backup.name + ".wal"))
    rewinds = con.execute(
        "SELECT src_rel, min(header_offset) FROM runs WHERE run_id IS NULL GROUP BY src_rel"
    ).fetchall()
    dropped = con.execute("SELECT count(*) FROM runs WHERE run_id IS NULL").fetchone()[0]
    max_id = con.execute("SELECT max(run_id) FROM runs").fetchone()[0]
    start = (max_id or 0) + 1
    try:
        _rebuild_drop_indexes(con)
        con.execute("DROP SEQUENCE IF EXISTS run_seq")
        con.execute(f"CREATE SEQUENCE run_seq START {start}")
        for table in (*_HEAL_TABLES, "parse_state"):
            con.execute(f"ALTER TABLE {table} RENAME TO _heal_{table}_old")  # noqa: S608
        con.execute(SCHEMA)
        for table in (*_HEAL_TABLES, "parse_state"):
            new_cols = [
                row[1]
                for row in con.execute(f"PRAGMA table_info('{table}')").fetchall()  # noqa: S608
            ]
            old_cols = {
                row[1]
                for row in con.execute(f"PRAGMA table_info('_heal_{table}_old')").fetchall()  # noqa: S608
            }
            shared = [c for c in new_cols if c in old_cols]
            collist = ", ".join(f'"{c}"' for c in shared)
            keep = "TRUE" if table == "parse_state" else "run_id IS NOT NULL"
            con.execute(
                f"INSERT INTO {table} ({collist}) SELECT {collist} "  # noqa: S608
                f"FROM _heal_{table}_old WHERE {keep}"  # noqa: S608
            )
            con.execute(f"DROP TABLE _heal_{table}_old")  # noqa: S608
        for rel, min_off in rewinds:
            con.execute(
                "UPDATE parse_state SET parse_offset = ? WHERE src_rel = ? AND parse_offset > ?",
                [int(min_off), rel, int(min_off)],
            )
    except Exception as err:
        raise RuntimeError(
            "heal failed after a partial rebuild — restore from the backup "
            f"{backup} ({type(err).__name__}: {err})"
        ) from err
    preserved = con.execute("SELECT count(*) FROM runs WHERE run_id IS NOT NULL").fetchone()[0]
    return {
        "backup": str(backup),
        "preserved_runs": preserved,
        "dropped_runs": dropped,
        "rewound_files": [row[0] for row in rewinds],
        "sequence_start": start,
    }


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), _TS_FMT)
    except ValueError:
        return None


def report_copies(root: Path | None = None) -> list[tuple[str, Path, str, str]]:
    """(gate, path, wt, kind) for every report copy under root.

    Mirrors search_tui.report_files() but parameterised by root so tests
    can point it at a tmp corpus.
    """
    root = root or ROOT
    out: list[tuple[str, Path, str, str]] = []
    for name, rel, kind in st._REPORTS:  # noqa: SLF001
        p = root / Path(rel).name  # rel is repo-rooted ("outputs/x.md"); root IS outputs/
        if p.exists():
            out.append((name, p, "", kind))
    wt_root = root / "wt"
    if wt_root.is_dir():
        for wt in sorted(p.name for p in wt_root.iterdir() if p.is_dir()):
            for name, rel, kind in st._REPORTS:
                p = wt_root / wt / Path(rel).name
                if p.exists():
                    out.append((name, p, wt, kind))
    return out


def _split_blocks(text: str, base_offset: int) -> list[tuple[int, int, str, list[str]]]:
    """(start_off, end_off, kind, lines) per run block, byte-tracked."""
    lines = text.splitlines(keepends=True)
    offs, off = [], 0
    for ln in lines:
        offs.append(off)
        off += len(ln.encode())
    starts: list[tuple[int, int, str]] = []
    for i, ln in enumerate(lines):
        stripped = ln.rstrip("\n")
        kind = ""
        if st._GATE_HEADER_RE.match(stripped):  # noqa: SLF001
            kind = "gate"
        elif st._PERF_HEADER_RE.match(stripped):  # noqa: SLF001
            kind = "perf"
        elif st._INTEGRITY_TITLE_RE.match(stripped):  # noqa: SLF001
            kind = "integrity"
        elif st._VERIFY_TITLE_RE.match(stripped):  # noqa: SLF001
            kind = "verify"
        if kind:
            starts.append((i, base_offset + offs[i], kind))
    blocks = []
    for j, (i, off, kind) in enumerate(starts):
        end_i = starts[j + 1][0] if j + 1 < len(starts) else len(lines)
        end_off = starts[j + 1][1] if j + 1 < len(starts) else base_offset + len(text.encode())
        blocks.append((off, end_off, kind, [ln.rstrip("\n") for ln in lines[i:end_i]]))
    return blocks


def _extra_meta(lines: list[str]) -> dict:
    out: dict = {}
    for ln in lines[:8]:
        for key, rx in (
            ("started", _STARTED_RE),
            ("commit", _COMMIT_RE),
            ("wt", _WT_RE),
            ("artifacts", _ARTIFACTS_RE),
            ("exit", _EXIT_RE),
        ):
            if key not in out and (m := rx.search(ln)):
                out[key] = m.group(1).strip()
    return out


def _parse_block(gate: str, kind: str, lines: list[str]) -> st.RunBlock | None:
    try:
        if kind == "perf":
            rb = st._build_perf_block(gate, lines)  # noqa: SLF001
        elif kind == "integrity":
            rb = _build_integrity_block(gate, lines)
        elif kind == "verify":
            rb = _build_verify_block(gate, lines)
        else:
            rb = st._build_gate_block(gate, lines)  # noqa: SLF001
    except Exception:
        return None
    return rb


_INTEGRITY_GEN_RE = re.compile(r"^\*\*Generated:\*\*\s+(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})")


def _build_integrity_block(gate: str, lines: list[str]) -> st.RunBlock:
    """Integrity report block -> RunBlock: one leg per `## CHECK (SEV)`
    section, FAIL iff its `-> errors=N` counter is > 0 (the section may
    DECLARE an ERROR level yet pass — integrity_verdict's own rule)."""
    rows = st._parse_integrity_chunk(lines)  # noqa: SLF001
    steps = []
    ok = 0
    for r in rows:
        errors = max((int(n) for n in st._ERR_COUNTER_RE.findall(r.summary)), default=0)  # noqa: SLF001
        failed = r.severity.upper() == "ERROR" and errors > 0
        steps.append(st.RunStep(r.name, None, "✗ FAIL" if failed else "✓ OK"))
        ok += not failed
    m = next(
        (_INTEGRITY_GEN_RE.match(ln) for ln in lines if ln.startswith("**Generated:**")),
        None,
    )
    ts = f"{m.group(1)} {m.group(2)}" if m else ""
    elapsed = next(
        (
            float(e.group(1))
            for ln in lines
            if (e := st._ELAPSED_RE.search(ln))  # noqa: SLF001
        ),
        None,
    )
    total = len(rows)
    verdict = "PASS" if ok == total else "FAIL"
    return st.RunBlock(
        gate,
        ts,
        None,
        tuple(steps),
        f"{ok}/{total} checks ok · integrity {verdict}",
        elapsed,
    )


def _build_verify_block(gate: str, lines: list[str]) -> st.RunBlock:
    """Verify report block -> RunBlock: metrics from the table, one leg per
    `### bucket (N)` issue section, `## Verdict` line as the summary."""
    vr = st._parse_verify_chunk(lines)  # noqa: SLF001
    steps: list[st.RunStep] = []
    section = ""
    for ln in lines:
        if ln.startswith("## "):
            section = ln[3:].strip()
            continue
        bm = st._VERIFY_BUCKET_RE.match(ln)  # noqa: SLF001
        if bm:
            sev = "✗ FAIL" if "ERROR" in section.upper() else "⚠ WARN"
            steps.append(st.RunStep(bm.group(1), None, f"{sev} ({bm.group(2)})"))
    verdict_ln = next((ln for ln in lines if ln.startswith("## Verdict")), None)
    vidx = lines.index(verdict_ln) if verdict_ln else len(lines)
    verdict_text = next(
        (ln.strip().lstrip("-").strip() for ln in lines[vidx + 1 :] if ln.strip()), ""
    )
    summary = f"{vr.total_files} files · {vr.errors} errors, {vr.warnings} warnings" + (
        f" · {verdict_text[:120]}" if verdict_text else ""
    )
    return st.RunBlock(gate, vr.timestamp, None, tuple(steps), summary, None)


# gate_output_fidelity S3: the pre-fix budget (6 lines / 2,000 chars) was
# sized for a report tail that often carried no diagnostic at all — 1,021 of
# 3,825 indexed FAIL legs had err_head IS NULL (perf 51%, integrity 41%,
# verify 100%, measured 2026-11-09). A failed leg now records enough text to
# diagnose without re-running it; the full log rides in the run artifacts.
_ERR_HEAD_LINES = 40
_ERR_HEAD_CHARS = 8000


def _leg_err_head(lines: list[str], label: str) -> str | None:
    """First non-blank lines of a leg's ``## <label> (FAILED)`` section."""
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith(f"## {label} (FAILED"):
            start = i + 1
            break
    if start is None:
        return None
    body: list[str] = []
    for ln in lines[start:]:
        if ln.startswith("## "):
            break
        if ln.strip():
            body.append(ln)
        if len(body) >= _ERR_HEAD_LINES:
            break
    text = "\n".join(body).strip()
    return text[:_ERR_HEAD_CHARS] or None


def _verify_err_head(lines: list[str], label: str) -> str | None:
    """Issue lines under a failed verify bucket's ``### <label> (N)`` section.

    The verify report puts the finding on the bullet lines (one file + one
    reason each) and leaves the bucket heading as the only leg record, so
    the pre-fix head was NULL for every verify FAIL leg (8 of 8, measured
    2026-11-09).
    """
    section_error = False
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            section_error = "ERROR" in ln[3:].upper()
            continue
        bm = st._VERIFY_BUCKET_RE.match(ln)  # noqa: SLF001
        if bm and bm.group(1) == label and section_error:
            start = i + 1
            break
    if start is None:
        return None
    body: list[str] = []
    for ln in lines[start:]:
        if ln.startswith("## ") or st._VERIFY_BUCKET_RE.match(ln):  # noqa: SLF001
            break
        if ln.strip():
            body.append(ln.strip())
        if len(body) >= _ERR_HEAD_LINES:
            break
    text = chr(10).join(body).strip()
    return text[:_ERR_HEAD_CHARS] or None


def _warning_records(lines: list[str], rel: str, offset: int) -> list[dict]:
    current_leg = ""
    records: list[dict] = []
    for line in lines:
        if line.startswith("## ") and " (" in line:
            current_leg = line[3:].split(" (", 1)[0]
            continue
        message = line.strip()
        if not current_leg or not message or not _WARNING_RE.search(message):
            continue
        records.append(
            {
                "kind": "warning",
                "target": current_leg,
                "status": "warn",
                "message": message[:400],
                "fingerprint": _error_fingerprint(message),
                "metadata_json": json.dumps(
                    {"adapter": "gate-report-warning", "leg": current_leg},
                    separators=(",", ":"),
                ),
                "schema": "gate-warning.v1",
                "source_rel": rel,
                "source_offset": offset,
            }
        )
    return records


def _error_fingerprint(blob: str) -> str | None:
    if not blob:
        return None
    text = re.sub(r"/tmp/pytest-of-[^\s'\"]+", "<tmp>", blob)  # noqa: S108
    text = re.sub(r"/tmp/[^\s'\"]+", "<tmp>", text)  # noqa: S108
    text = re.sub(r"0x[0-9a-fA-F]+", "<addr>", text)
    text = re.sub(r"\b\d+(?:\.\d+)?s\b", "<duration>", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\b", "<time>", text)
    text = re.sub(r"line \d+", "line <line>", text)
    return hashlib.sha256(text[:ERR_CAP].encode()).hexdigest()[:16]


def _test_metadata_by_node(
    junit: Path, run_start: datetime | None, run_gen: datetime | None
) -> dict[str, dict]:
    lo = run_start or run_gen or datetime.fromtimestamp(junit.stat().st_mtime)
    hi = run_gen or datetime.fromtimestamp(junit.stat().st_mtime)
    # gate_artifact_sidecar_zstd S5: the retained junit itself may be the
    # compressed <gate>.junit.xml.zst — strip .zst first so the sidecar
    # candidates still resolve to <gate>.metadata.json[.zst].
    base_name = junit.name.removesuffix(".zst").removesuffix(".junit.xml")
    base = junit.with_name(f"{base_name}.metadata.json")
    # gate_artifact_sidecar_zstd S2: retain_test_artifacts stores the
    # sidecars zstd-compressed (<name>.json.zst); plain .json stays readable
    # (pre-backfill run dirs, or any external producer). The plain globs do
    # not match ".json.zst" names, so the compressed forms are separate
    # candidates.
    candidates = [
        base,
        *sorted(junit.parent.glob(f"{base_name}.metadata.*.json")),
        junit.with_name(base.name + ".zst"),
        *sorted(junit.parent.glob(f"{base_name}.metadata.*.json.zst")),
    ]
    out: dict[str, dict] = {}
    for path in candidates:
        if not path.exists():
            continue
        mtime = datetime.fromtimestamp(path.stat().st_mtime)
        if not (lo - timedelta(seconds=120) <= mtime <= hi + timedelta(seconds=300)):
            continue
        try:
            raw = path.read_bytes()
            if path.name.endswith(".zst"):
                raw = decompress(raw)
            payload = jsonio.loads(raw)
        except OSError, ZstdError, jsonio.JSONDecodeError:
            continue
        if payload.get("schema") != "test-metadata.v1":
            continue
        for item in payload.get("tests", []):
            if isinstance(item, dict) and item.get("node_id"):
                out[item["node_id"]] = item
    return out


def _junit_node_id(classname: str, name: str) -> str:
    """Rebuild pytest's node id from junit classname + name.

    JUnit flattens the whole dotted path into classname: for
    tests/test_x.py::TestThing::test_it it emits tests.test_x.TestThing.
    Only the MODULE portion becomes a path; class segments stay
    '::'-joined. Splitting on the first capitalised segment is what
    tells them apart, and it is exact here: pytest.ini pins
    python_classes = Test*, so every class segment starts uppercase
    while module segments (tests, test_x) do not.

    Treating every dot as a separator (pre-fix behaviour) produced
    tests/test_x/TestThing.py::test_it - a path that does not exist -
    for every class-based test. Measured on qa run 3520: 821 of 1007
    indexed file values were fabricated and 3527 of 5838 rows attached
    to them, silently breaking marker filtering (118/783 integration
    tests matched), per-file timing and history-by-file queries.
    """
    if not classname:
        return name
    parts = classname.split(".")
    split = next((i for i, part in enumerate(parts) if part[:1].isupper()), len(parts))
    module = "/".join(parts[:split]) + ".py"
    classes = parts[split:]
    return "::".join([module, *classes, name])


def _junit_facts(
    gate: str,
    wt: str,
    run_start: datetime | None,
    run_gen: datetime | None,
    junit: Path | None = None,
) -> tuple[str | None, list[dict]]:
    retained = junit is not None
    junit = junit or ROOT / ".junit" / f"{gate}.junit.xml"
    if not junit.exists() or (wt and not retained):
        return None, []
    mtime = datetime.fromtimestamp(junit.stat().st_mtime)
    lo = run_start or (run_gen or mtime)
    hi = run_gen or mtime
    if not (lo - timedelta(seconds=120) <= mtime <= hi + timedelta(seconds=300)):
        return None, []
    try:
        # machine-local gate-run junit (operator-generated, not attacker input);
        # defusedxml not a dep by design — three-tool suppression per the house
        # noqa doctrine: ruff S314 + bandit nosec + semgrep nosemgrep (L15).
        # gate_artifact_sidecar_zstd S5: retained junit arrives zstd-compressed
        # (<gate>.junit.xml.zst); the live staging file stays plain.
        if junit.name.endswith(".zst"):
            root = ET.fromstring(decompress(junit.read_bytes()))  # noqa: S314  # nosec B314  # nosemgrep: python.lang.security.use-defused-xml-parse.use-defused-xml-parse
        else:
            root = ET.parse(junit).getroot()  # noqa: S314  # nosec B314  # nosemgrep: python.lang.security.use-defused-xml-parse.use-defused-xml-parse
    except ET.ParseError, OSError, ZstdError:
        return None, []
    metadata = _test_metadata_by_node(junit, run_start, run_gen)
    facts: list[dict] = []
    for case in root.iter("testcase"):
        cls = case.get("classname", "")
        name = case.get("name", "")
        node = _junit_node_id(cls, name)
        meta = metadata.get(node, {})
        try:
            secs = float(case.get("time") or 0)
        except ValueError:
            secs = None
        kid = next((c for c in case if c.tag in ("failure", "error", "skipped")), None)
        outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}.get(
            kid.tag if kid is not None else "", "passed"
        )
        blob = "" if kid is None else ((kid.get("message") or "") + "\n" + (kid.text or "")).strip()
        props = {
            p.get("name", ""): p.get("value", "") for p in case.findall("./properties/property")
        }
        markers = sorted(
            {name.removeprefix("pytest.mark.") for name in props if name.startswith("pytest.mark.")}
            | set(meta.get("markers") or [])
        )
        line = props.get("line") or props.get("lineno")
        try:
            file_line = int(line) if line else None
        except ValueError:
            file_line = None
        if file_line is None:
            file_line = meta.get("file_line")
        facts.append(
            {
                "node_id": node,
                "file": node.split("::", 1)[0],
                "outcome": outcome,
                "seconds": secs,
                "phase": "total",
                "phase_seconds": meta.get("phases") or {},
                "markers": markers,
                "file_line": file_line,
                "err_head": blob[:400] or None,
                "err_blob": blob[:ERR_CAP] or None,
                "error_fingerprint": _error_fingerprint(blob),
                "worker": props.get("worker") or props.get("xdist_worker") or meta.get("worker"),
                "artifact_schema": TEST_ARTIFACT_SCHEMA,
            }
        )
    return str(junit), facts


def _junit_rows(
    gate: str, wt: str, run_start: datetime | None, run_gen: datetime | None
) -> tuple[str | None, list[tuple]]:
    junit, facts = _junit_facts(gate, wt, run_start, run_gen)
    rows = [
        (
            fact["node_id"],
            fact["outcome"],
            fact["seconds"],
            fact["err_head"] or "",
            fact["err_blob"] or "",
        )
        for fact in facts
    ]
    return junit, rows


def _artifact_kind(label: str, report_kind: str) -> str | None:
    if label == "pytest":
        return None
    if report_kind == "perf":
        return "perf"
    return {
        "lint": "ruff",
        "md-lint": "search",
        "types": "ty",
        "deptry": "security",
        "static_checks": "integrity",
        "verify_notes": "integrity",
        "integrity_check": "integrity",
        "snapshot-fresh": "integrity",
        "snapshot_check": "integrity",
        "tmp-sweep": "search",
    }.get(label)


def _artifact_base(wt: str, artifact_dir: str | None) -> Path | None:
    if not artifact_dir:
        return None
    worktree_root = ROOT / f"wt/{wt}" if wt else ROOT
    base = (worktree_root / artifact_dir).resolve()
    root = ROOT.resolve()
    if root != base and root not in base.parents:
        return None
    return base


def _retained_artifact_junit(
    gate: str, wt: str, artifact_dir: str | None
) -> tuple[Path | None, str]:
    base = _artifact_base(wt, artifact_dir)
    if base is None:
        return None, "not_collected" if not artifact_dir else "invalid"
    junit = base / f"{gate}.junit.xml"
    if junit.exists():
        return junit, "retained"
    # gate_artifact_sidecar_zstd S5: retained junit arrives compressed.
    junit_zst = base / (junit.name + ".zst")
    if junit_zst.exists():
        return junit_zst, "retained"
    # A run whose lane retains per-leg stdout logs but has no junit at all
    # (perf, maint, integrity, verify) is NOT a broken run — it is a lane
    # with a different artifact shape. The pre-fix answer ('missing') read
    # as data loss and hid the fact that `gate_query output` works.
    if any(base.glob(f"{gate}.*{_STEP_LOG_SUFFIX}")) or any(
        base.glob(f"{gate}.*{_STEP_LOG_SUFFIX}.zst")
    ):
        return None, "logs"
    return None, "missing"


def _artifact_record(
    kind: str,
    target: str,
    status: str,
    path: Path,
    schema: str,
    *,
    duration_s: float | None = None,
    message: str | None = None,
    fingerprint: str | None = None,
    metadata: dict | None = None,
) -> dict:
    return {
        "kind": kind,
        "target": target[:500],
        "status": status,
        "duration_s": duration_s,
        "message": message[:400] if message else None,
        "fingerprint": fingerprint,
        "metadata_json": json.dumps(metadata or {}, separators=(",", ":")),
        "schema": schema,
        "source_rel": str(path),
        "source_offset": None,
    }


def _diagnostic_artifact_records(path: Path, kind: str, raw: object, schema: str) -> list[dict]:
    if not isinstance(raw, list):
        return []
    if not raw:
        return [
            {
                "kind": kind,
                "target": kind,
                "status": "pass",
                "duration_s": None,
                "message": None,
                "fingerprint": None,
                "metadata_json": json.dumps({"adapter": f"{kind}-json", "diagnostics": 0}),
                "schema": schema,
                "source_rel": str(path),
                "source_offset": None,
            }
        ]
    records = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        code = str(
            item.get("code") or item.get("rule") or item.get("ruleId") or item.get("id") or ""
        )
        target = str(
            item.get("filename")
            or item.get("path")
            or item.get("file")
            or item.get("uri")
            or item.get("target")
            or kind
        )[:500]
        message = str(item.get("message") or item.get("description") or "")[:400]
        severity = str(item.get("severity") or item.get("level") or "error").lower()
        status = (
            "fail"
            if severity in {"error", "fatal", "failure"}
            else ("warn" if severity in {"warning", "warn"} else "info")
        )
        records.append(
            {
                "kind": kind,
                "target": target,
                "status": status,
                "duration_s": None,
                "message": message or None,
                "fingerprint": _error_fingerprint(f"{code}\n{message}\n{target}"),
                "metadata_json": json.dumps(
                    {
                        "adapter": f"{kind}-json",
                        "code": code or None,
                        "severity": severity,
                    },
                    separators=(",", ":"),
                ),
                "schema": schema,
                "source_rel": str(path),
                "source_offset": None,
            }
        )
    return records


def _native_artifact_records(base: Path) -> list[dict]:  # noqa: C901
    records = []
    for kind, filename in (("ruff", "ruff.json"), ("ty", "ty.json")):
        path = base / filename
        if not path.exists():
            continue
        try:
            payload = jsonio.loads(path.read_text())
        except OSError, jsonio.JSONDecodeError:
            continue
        raw = payload.get("diagnostics", []) if isinstance(payload, dict) else payload
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or item.get("rule") or item.get("id") or "")
            target = str(
                item.get("filename")
                or item.get("path")
                or item.get("file")
                or item.get("target")
                or kind
            )[:500]
            message = str(item.get("message") or item.get("description") or "")[:400]
            severity = str(item.get("severity") or item.get("level") or "error").lower()
            status = (
                "fail"
                if severity in {"error", "fatal", "failure"}
                else ("warn" if severity in {"warning", "warn"} else "info")
            )
            records.append(
                {
                    "kind": kind,
                    "target": target,
                    "status": status,
                    "duration_s": None,
                    "message": message or None,
                    "fingerprint": _error_fingerprint(f"{code}\n{message}\n{target}"),
                    "metadata_json": json.dumps(
                        {
                            "adapter": f"{kind}-json",
                            "code": code or None,
                            "severity": severity,
                        },
                        separators=(",", ":"),
                    ),
                    "schema": f"{kind}-json.v1",
                    "source_rel": str(path),
                    "source_offset": None,
                }
            )
        if not raw:
            records.append(
                {
                    "kind": kind,
                    "target": kind,
                    "status": "pass",
                    "duration_s": None,
                    "message": None,
                    "fingerprint": None,
                    "metadata_json": json.dumps({"adapter": f"{kind}-json", "diagnostics": 0}),
                    "schema": f"{kind}-json.v1",
                    "source_rel": str(path),
                    "source_offset": None,
                }
            )
    for filename in ("coverage.json", "coverage.xml"):
        path = base / filename
        if not path.exists():
            continue
        fail_under = None
        try:
            if filename.endswith(".xml"):
                # coverage xml from this repo's own gate runs — same three-tool
                # suppression as the junit leg above (L15)
                root = ET.parse(path).getroot()  # noqa: S314  # nosec B314  # nosemgrep: python.lang.security.use-defused-xml-parse.use-defused-xml-parse
                line_rate = float(root.get("line-rate", "0"))
                branch_rate = float(root.get("branch-rate", "0"))
                percent = line_rate * 100
                message = f"line {percent:.2f}% · branch {branch_rate * 100:.2f}%"
                status = "pass"
            else:
                payload = jsonio.loads(path.read_text())
                totals = payload.get("totals", payload) if isinstance(payload, dict) else {}
                percent = float(totals.get("percent", totals.get("line_percent", 0)))
                fail_under = totals.get("fail_under")
                message = f"line coverage {percent:.2f}%"
                status = "pass"
        except ET.ParseError, OSError, TypeError, ValueError, jsonio.JSONDecodeError:
            continue
        if fail_under is not None:
            try:
                if percent < float(fail_under):
                    status = "fail"
            except TypeError, ValueError:
                pass
        records.append(
            _artifact_record(
                "coverage",
                "total",
                status,
                path,
                "coverage-json.v1" if filename.endswith(".json") else "coverage-xml.v1",
                message=message,
                metadata={"adapter": "coverage", "percent": percent},
            )
        )
    for filename in ("perf.json", "perf.jsonl"):
        path = base / filename
        if not path.exists():
            continue
        try:
            if filename.endswith(".jsonl"):
                payload = [
                    jsonio.loads(line) for line in path.read_text().splitlines() if line.strip()
                ]
            else:
                payload = jsonio.loads(path.read_text())
        except OSError, jsonio.JSONDecodeError:
            continue
        raw = (
            payload.get("benchmarks", payload.get("results", []))
            if isinstance(payload, dict)
            else payload
        )
        if not isinstance(raw, list):
            raw = [payload] if isinstance(payload, dict) else []
        for item in raw:
            if not isinstance(item, dict):
                continue
            target = str(item.get("name") or item.get("bench") or item.get("target") or "benchmark")
            try:
                duration = float(item.get("seconds", item.get("duration_s", item.get("time", 0))))
            except TypeError, ValueError:
                duration = None
            budget = item.get("budget_s", item.get("budget"))
            status = str(item.get("status", "pass")).lower()
            if status not in {"pass", "fail", "warn", "info"}:
                status = "pass"
            try:
                threshold = float(budget)
            except TypeError, ValueError:
                threshold = None
            if (
                status == "pass"
                and threshold is not None
                and duration is not None
                and duration > threshold
            ):
                status = "fail"
            records.append(
                _artifact_record(
                    "perf",
                    target,
                    status,
                    path,
                    "perf-json.v1",
                    duration_s=duration,
                    message=str(item.get("message") or "")[:400] or None,
                    fingerprint=_error_fingerprint(f"{target}\n{item.get('message', '')}"),
                    metadata={"adapter": "perf", "budget_s": budget},
                )
            )
        if not raw:
            records.append(_artifact_record("perf", "perf", "pass", path, "perf-json.v1"))
    for filename in ("integrity.json", "snapshot.json"):
        path = base / filename
        if not path.exists():
            continue
        try:
            payload = jsonio.loads(path.read_text())
        except OSError, jsonio.JSONDecodeError:
            continue
        raw = payload.get("checks", [payload]) if isinstance(payload, dict) else payload
        if not isinstance(raw, list):
            raw = [raw]
        for item in raw:
            if not isinstance(item, dict):
                continue
            target = str(item.get("name") or item.get("check") or filename.removesuffix(".json"))
            ok = item.get("ok", item.get("valid", item.get("passed")))
            status = str(item.get("status", "pass" if ok is not False else "fail")).lower()
            if status not in {"pass", "fail", "warn", "info"}:
                status = "pass"
            message = str(item.get("message") or item.get("summary") or "")[:400] or None
            records.append(
                _artifact_record(
                    "integrity",
                    target,
                    status,
                    path,
                    "integrity-json.v1",
                    message=message,
                    fingerprint=_error_fingerprint(message or target),
                    metadata={"adapter": "integrity"},
                )
            )
    for filename in ("security.sarif", "secret-scan.json"):
        path = base / filename
        if not path.exists():
            continue
        try:
            payload = jsonio.loads(path.read_text())
        except OSError, jsonio.JSONDecodeError:
            continue
        if filename.endswith(".sarif"):
            raw = []
            if isinstance(payload, dict):
                for run in payload.get("runs", []):
                    if isinstance(run, dict):
                        raw.extend(run.get("results", []))
        else:
            raw = payload.get("findings", payload) if isinstance(payload, dict) else payload
        records.extend(
            _diagnostic_artifact_records(
                path,
                "security",
                raw if isinstance(raw, list) else [],
                "sarif.v1" if filename.endswith(".sarif") else "secret-scan-json.v1",
            )
        )
    for filename in ("frontend.json", "tsc.json", "eslint.json", "prettier.json"):
        path = base / filename
        if not path.exists():
            continue
        try:
            payload = jsonio.loads(path.read_text())
        except OSError, jsonio.JSONDecodeError:
            continue
        raw = (
            payload.get("diagnostics", payload.get("results", payload))
            if isinstance(payload, dict)
            else payload
        )
        records.extend(_diagnostic_artifact_records(path, "frontend", raw, "frontend-json.v1"))
    return records


def _retained_artifact_records(wt: str, artifact_dir: str | None) -> list[dict]:
    base = _artifact_base(wt, artifact_dir)
    if base is None:
        return []
    records = []
    manifest = base / "gate-artifacts.json"
    if manifest.exists():
        try:
            payload = jsonio.loads(manifest.read_text())
        except OSError, jsonio.JSONDecodeError:
            payload = None
        raw = payload.get("artifacts", []) if isinstance(payload, dict) else payload
        default_schema = payload.get("schema") if isinstance(payload, dict) else None
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict) or not item.get("kind") or not item.get("target"):
                continue
            if item.get("status") not in {"pass", "fail", "warn", "info"}:
                continue
            records.append(
                {
                    "kind": str(item["kind"]),
                    "target": str(item["target"]),
                    "status": item["status"],
                    "duration_s": item.get("duration_s"),
                    "message": str(item["message"])[:400] if item.get("message") else None,
                    "fingerprint": item.get("fingerprint")
                    or _error_fingerprint(str(item.get("message", ""))),
                    "metadata_json": json.dumps(item.get("metadata") or {}, separators=(",", ":")),
                    "schema": item.get("schema") or default_schema or ARTIFACT_SCHEMA,
                    "source_rel": str(manifest),
                    "source_offset": None,
                }
            )
    records.extend(_native_artifact_records(base))
    return records


def refresh(con, *, full: bool = False, check: bool = False, root: Path | None = None) -> dict:  # noqa: C901  (per-kind incremental ingestion branches)
    """Incremental byte-offset index of every report copy. Returns counts.

    ``check=True`` reports drift without writing: counts ``changed_files`` /
    ``changed_bytes`` / ``new_files`` (files the byte-offset ladder would
    re-read) instead of parsing or touching ``parse_state``. A truncated
    file (size shrank) re-reads whole on the real run, so it counts as
    drifted with no byte delta."""
    root = root or ROOT
    counts: dict = {
        "files": 0,
        "runs": 0,
        "skipped_pending": 0,
        "parse_errors": 0,
        "zero_block_files": [],
        "changed_files": 0,
        "changed_bytes": 0,
        "new_files": 0,
    }
    for gate, path, wt, _kind in report_copies(root):
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        rel = str(path.relative_to(root))
        row = con.execute(
            "SELECT parse_offset, size, mtime_ns FROM parse_state WHERE src_rel = ?",
            [rel],
        ).fetchone()
        if check:
            counts["files"] += 1
            if full or row is None:
                counts["changed_files"] += 1
                counts["changed_bytes"] += len(raw)
                if row is None:
                    counts["new_files"] += 1
            elif row[1] > len(raw):
                counts["changed_files"] += 1  # truncated/rotated: full re-parse pending
            elif len(raw) > row[0]:
                counts["changed_files"] += 1
                counts["changed_bytes"] += len(raw) - row[0]
            continue
        new_offset = 0 if (full or row is None) else min(row[0], len(raw))
        if row is not None and row[1] > len(raw):
            new_offset = 0  # truncated/rotated by hand: re-parse whole file
        if len(raw) == new_offset:
            counts["files"] += 1
            continue
        text = raw[new_offset:].decode("utf-8", errors="replace")
        new_off = new_offset
        blocks = _split_blocks(text, new_offset)
        for j, (boff, eoff, kind, lines) in enumerate(blocks):
            is_last = j == len(blocks) - 1
            has_summary = bool(_SUMMARY_ROW_RE.search("\n".join(lines)))
            has_exit = any(ln.startswith("**Exit:**") for ln in lines)
            has_bench_rows = sum(1 for ln in lines if st._PERF_TABLE_ROW_RE.match(ln)) >= 2  # noqa: SLF001
            # kind-aware completeness: an integrity run is finished iff its
            # meta line carries **Ended:**; a verify run iff ## Verdict landed
            # (both appended-per-run writers tail with a partial block on a
            # mid-write crash — same pending-tail rule as gate blocks).
            has_kind_marker = (
                any(st._INTEGRITY_ENDED_RE.search(ln) for ln in lines)  # noqa: SLF001
                if kind == "integrity"
                else any(ln.strip() == "## Verdict" for ln in lines)
                if kind == "verify"
                else False
            )
            complete = (
                (not is_last)
                or has_summary
                or has_exit
                or (kind == "perf" and has_bench_rows)
                or has_kind_marker
            )
            if is_last and not complete:
                counts["skipped_pending"] += 1
                break  # pending tail: do not advance offset past it
            rb = _parse_block(gate, kind, lines)
            if rb is None:
                counts["parse_errors"] += 1
                new_off = eoff
                continue
            meta = _extra_meta(lines)
            new_off = eoff
            _store_run(
                con,
                rel,
                wt,
                gate,
                kind,
                lines,
                rb,
                meta,
                boff,
                eoff - boff,
                complete=True,
            )
            counts["runs"] += 1
        if not blocks and text.strip():
            # S3 loud zero-block invariant: newly-read bytes that yield no
            # parseable block mean a writer drifted off the shared grammar
            # (the exact silent 45 MB-rescan failure class) — name it.
            counts["zero_block_files"].append(rel)
        now = datetime.now()
        # Explicit DELETE+INSERT instead of INSERT OR REPLACE: legacy
        # gate_runs.duckdb files carry a parse_state table without the
        # src_rel PRIMARY KEY (CREATE TABLE IF NOT EXISTS won't retrofit a
        # constraint onto an existing table), and DuckDB then rejects
        # INSERT OR REPLACE with "no UNIQUE/PRIMARY KEY constraints". This
        # form is correct on both the old (no-PK) and current (PK) schemas,
        # and mirrors the DELETE-then-INSERT pattern used by _store_run.
        con.execute("DELETE FROM parse_state WHERE src_rel = ?", [rel])
        con.execute(
            "INSERT INTO parse_state VALUES (?, ?, ?, ?, ?)",
            [rel, new_off, len(raw), path.stat().st_mtime_ns, now],
        )
        counts["files"] += 1
    return counts


def _integrity_err_head(
    rows: list[st.CheckRow] | tuple[st.CheckRow, ...], label: str
) -> str | None:
    """A failed integrity check's summary plus its first detail lines.

    The summary is where a whole class of failure lives: RELATIONS reports
    `total=60543 ... type_mismatch=42 ... -> errors=42` with no detail lines
    at all, so a detail-only head recorded NULL for a genuinely failed gate
    (95 of 230 indexed integrity FAIL legs, measured 2026-11-09). Capped
    like `_leg_err_head`.
    """
    r = next((r for r in rows if r.name == label), None)
    if r is None:
        return None
    body = [r.summary] if r.summary else []
    body.extend(r.detail)
    text = "\n".join(body[:_ERR_HEAD_LINES]).strip()
    return text[:_ERR_HEAD_CHARS] or None


def _store_report_run(con, rel, wt, gate, kind, lines, rb, meta, boff, nbytes, complete) -> int:
    """Lean store path for the integrity/verify report kinds: no junit
    artifacts, no warning records (integrity `## SECTION` headings must not
    be mis-ingested as warnings), exit_code 0/1 by the run's own error
    counters; legs carry the per-check/bucket verdicts."""
    if kind == "integrity":
        rows = st._parse_integrity_chunk(lines)  # noqa: SLF001
        exit_code = 1 if "integrity FAIL" in rb.summary else 0
    else:
        rows = ()  # verify legs carry their own counts; no detail heads
        m = re.search(r"\b([1-9]\d*) errors", rb.summary)
        exit_code = 1 if m else 0
    started = gen = _ts(rb.timestamp) or datetime.now()
    # integrity/verify write their own markdown reports and used to store
    # artifact_dir NULL unconditionally — so their retained per-check logs
    # were unreachable from the index even after the lanes started keeping
    # them (791 integrity + 529 verify runs, measured 2026-11-09).
    artifact_dir = meta.get("artifacts") if meta else None
    _junit, artifact_state = _retained_artifact_junit(gate, wt, artifact_dir)
    run_id = con.execute(
        """INSERT INTO runs (src_rel, wt, gate, started_at, generated_at, elapsed_s,
                             jobs, python_ver, commit_sha, patch_name, exit_code, summary,
                             header_offset, nbytes, junit_path, arch_path, artifact_schema,
                             artifact_dir, artifact_state, complete)
           VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?, ?, NULL, NULL,
                   NULL, ?, ?, ?) RETURNING run_id""",
        [
            rel,
            wt,
            gate,
            started,
            gen,
            rb.elapsed,
            exit_code,
            rb.summary,
            boff,
            nbytes,
            artifact_dir,
            artifact_state,
            complete,
        ],
    ).fetchone()[0]
    con.execute("DELETE FROM legs WHERE run_id = ?", [run_id])
    for s in rb.steps:
        if kind == "integrity" and "FAIL" in s.status:
            err_head = _integrity_err_head(rows, s.label)
        elif kind == "verify" and "FAIL" in s.status:
            err_head = _verify_err_head(lines, s.label)
        else:
            err_head = None
        con.execute(
            "INSERT INTO legs VALUES (?, ?, ?, ?, ?)",
            [run_id, s.label, s.seconds, s.status, err_head],
        )
    return run_id


def _insert_rows_batch(con, table: str, columns: str | None, rows: list[tuple]) -> None:
    """Batch-insert via an Arrow-registered temp view. DuckDB single-row
    INSERTs cost ~0.6 ms each (3,000 rows: 1.78s row-at-a-time vs 0.02s
    batched, measured 2026-10-01), so every new qa run was paying ~7,400
    of them — ~36s inside refresh — because the junit per-test ingestion
    re-inserts a run's WHOLE testcase list whenever the run block lands
    (the reports are byte-incremental; the junit is not: it is written
    atomically at run end). pyarrow is already a repo dependency
    (hyper_arrow, query)."""
    import pyarrow as pa

    if not rows:
        return
    tbl = pa.Table.from_pydict({f"c{i}": list(col) for i, col in enumerate(zip(*rows))})
    con.execute("SELECT 1").fetchall()  # duckdb2-drain: pending result blocks register()
    con.register("_gq_batch", tbl)
    try:
        collist = f" ({columns})" if columns else ""
        select = ", ".join(f"c{i}" for i in range(tbl.num_columns))
        con.execute(f"INSERT INTO {table}{collist} SELECT {select} FROM _gq_batch")  # noqa: S608  # identifiers are schema constants at every call site ("test_facts" + literal column list); row data rides the registered Arrow view as bound data
    finally:
        con.unregister("_gq_batch")


def _store_junit_rows(con, run_id, jfacts) -> None:
    """Replace a run's test_facts rows from re-derived junit facts.

    One writer for both the first ingest and a re-parse that still reaches
    a junit, so both write identical rows."""
    con.execute("DELETE FROM test_facts WHERE run_id = ?", [run_id])
    if jfacts:
        _insert_rows_batch(
            con,
            "test_facts",
            (
                "run_id, leg, node_id, file, outcome, seconds, phase, phase_seconds_json, "
                "markers_json, file_line, err_head, err_blob, error_fingerprint, worker, "
                "artifact_schema"
            ),
            [
                (
                    run_id,
                    "pytest",
                    fact["node_id"],
                    fact["file"],
                    fact["outcome"],
                    fact["seconds"],
                    fact["phase"],
                    json.dumps(fact["phase_seconds"], separators=(",", ":"))
                    if fact["phase_seconds"]
                    else None,
                    json.dumps(fact["markers"], separators=(",", ":")) if fact["markers"] else None,
                    fact["file_line"],
                    fact["err_head"],
                    fact["err_blob"],
                    fact["error_fingerprint"],
                    fact["worker"],
                    fact["artifact_schema"],
                )
                for fact in jfacts
            ],
        )


def _store_run(con, rel, wt, gate, kind, lines, rb, meta, boff, nbytes, complete) -> int:  # noqa: C901
    # Cascade the replace: when a block re-parses, the old run row goes and
    # so must its children (legs/bench/tests/test_facts/artifacts keyed by
    # the OLD run_id). Leaking them — the pre-2026-11-09 behaviour — left
    # 552 phantom FAIL legs with no run behind them, inflating every
    # failure and timing aggregate (measured 2026-11-09).
    old_ids = [
        r[0]
        for r in con.execute(
            "SELECT run_id FROM runs WHERE src_rel = ? AND header_offset = ?", [rel, boff]
        ).fetchall()
    ]
    # No junit may reach this re-parse (per-run copies are not retained
    # since 2026-11-29 and the staging file belongs to a newer run), but the
    # facts were indexed when the run happened: snapshot them before the
    # cascade so they can be carried over under the new run_id.
    con.execute("CREATE OR REPLACE TEMP TABLE _carry_facts AS SELECT * FROM test_facts WHERE false")
    if old_ids:
        marks = ", ".join("?" for _ in old_ids)
        con.execute(
            f"INSERT INTO _carry_facts SELECT * FROM test_facts WHERE run_id IN ({marks})",  # noqa: S608  # `marks` is "?" placeholders, not data
            old_ids,
        )
    for old_id in old_ids:
        for table in ("legs", "bench", "test_facts", "artifacts"):
            con.execute(f"DELETE FROM {table} WHERE run_id = ?", [old_id])  # noqa: S608  # table names are a literal tuple
    con.execute("DELETE FROM runs WHERE src_rel = ? AND header_offset = ?", [rel, boff])
    if kind in ("integrity", "verify"):
        return _store_report_run(con, rel, wt, gate, kind, lines, rb, meta, boff, nbytes, complete)
    gen = _ts(rb.timestamp) or datetime.now()
    started = _ts(meta.get("started")) or gen
    pyv = next(
        (ln.split("**Python:**")[-1].strip() for ln in lines if "**Python:**" in ln),
        None,
    )
    run_wt = meta.get("wt", wt) or wt
    retained_junit, artifact_state = _retained_artifact_junit(gate, run_wt, meta.get("artifacts"))
    junit_path, jfacts = _junit_facts(gate, run_wt, started, gen, retained_junit)
    if retained_junit is not None and junit_path is None:
        artifact_state = "corrupt"
    elif not meta.get("artifacts") and junit_path is not None:
        artifact_state = "live"
    exit_code = (
        int(meta["exit"])
        if "exit" in meta
        else (1 if "gate FAIL" in rb.summary else (0 if "gate PASS" in rb.summary else None))
    )
    run_id = con.execute(
        """INSERT INTO runs (src_rel, wt, gate, started_at, generated_at, elapsed_s,
                             jobs, python_ver, commit_sha, patch_name, exit_code, summary,
                             header_offset, nbytes, junit_path, arch_path, artifact_schema,
                             artifact_dir, artifact_state, complete)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?) RETURNING run_id""",
        [
            rel,
            meta.get("wt", wt) or wt,
            gate,
            started,
            gen,
            rb.elapsed,
            rb.jobs,
            pyv,
            meta.get("commit"),
            None,
            exit_code,
            rb.summary,
            boff,
            nbytes,
            junit_path,
            TEST_ARTIFACT_SCHEMA if junit_path else None,
            meta.get("artifacts"),
            artifact_state,
            complete,
        ],
    ).fetchone()[0]
    con.execute("DELETE FROM legs WHERE run_id = ?", [run_id])
    for s in rb.steps:
        err_head = _leg_err_head(lines, s.label) if "FAIL" in s.status else None
        con.execute(
            "INSERT INTO legs VALUES (?, ?, ?, ?, ?)",
            [run_id, s.label, s.seconds, s.status, err_head],
        )
    con.execute("DELETE FROM artifacts WHERE run_id = ?", [run_id])
    for warning in _warning_records(lines, rel, boff):
        con.execute(
            """INSERT INTO artifacts
               (run_id, kind, target, status, duration_s, message, fingerprint,
                metadata_json, schema, source_rel, source_offset)
               VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)""",
            [
                run_id,
                warning["kind"],
                warning["target"],
                warning["status"],
                warning["message"],
                warning["fingerprint"],
                warning["metadata_json"],
                warning["schema"],
                warning["source_rel"],
                warning["source_offset"],
            ],
        )
    for s in rb.steps:
        artifact_kind = _artifact_kind(s.label, kind)
        if artifact_kind is None:
            continue
        message = _leg_err_head(lines, s.label) if "FAIL" in s.status else None
        status = "fail" if "FAIL" in s.status else ("info" if "SKIP" in s.status else "pass")
        con.execute(
            """INSERT INTO artifacts
               (run_id, kind, target, status, duration_s, message, fingerprint,
                metadata_json, schema, source_rel, source_offset)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                run_id,
                artifact_kind,
                s.label,
                status,
                s.seconds,
                message,
                _error_fingerprint(message or ""),
                json.dumps(
                    {"adapter": "gate-report-leg", "leg": s.label},
                    separators=(",", ":"),
                ),
                ARTIFACT_SCHEMA,
                rel,
                boff,
            ],
        )
    for artifact in _retained_artifact_records(run_wt, meta.get("artifacts")):
        con.execute(
            """INSERT INTO artifacts
               (run_id, kind, target, status, duration_s, message, fingerprint,
                metadata_json, schema, source_rel, source_offset)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                run_id,
                artifact["kind"],
                artifact["target"],
                artifact["status"],
                artifact["duration_s"],
                artifact["message"],
                artifact["fingerprint"],
                artifact["metadata_json"],
                artifact["schema"],
                artifact["source_rel"],
                artifact["source_offset"],
            ],
        )
    con.execute("DELETE FROM bench WHERE run_id = ?", [run_id])
    if kind == "perf":
        budgets = _perf_budgets(lines)
        for s in rb.steps:
            con.execute(
                "INSERT INTO bench VALUES (?, ?, ?, ?, ?)",
                [run_id, s.label, s.seconds or 0.0, budgets.get(s.label), s.status],
            )
    _store_junit_rows(con, run_id, jfacts)
    if junit_path is not None:
        return run_id  # junit ingested — the -ra text fallback would double-count
    if not con.execute("SELECT 1 FROM _carry_facts LIMIT 1").fetchone():
        con.execute("DROP TABLE IF EXISTS _carry_facts")
    else:
        con.execute(
            "INSERT INTO test_facts SELECT ?, leg, node_id, file, outcome, seconds, phase, "
            "phase_seconds_json, markers_json, file_line, err_head, err_blob, "
            "error_fingerprint, worker, artifact_schema FROM _carry_facts",
            [run_id],
        )
        con.execute("DROP TABLE _carry_facts")
        return run_id
    for ln in lines:  # fallback: pytest -ra summary lines (no junit / legacy blocks)
        m = _FAILED_LINE_RE.match(ln)
        if m:
            con.execute(
                """INSERT INTO test_facts
                     (run_id, leg, node_id, file, outcome, seconds, phase, markers_json,
                      file_line, err_head, err_blob, error_fingerprint, worker, artifact_schema)
                   VALUES (?, ?, ?, NULL, ?, NULL, NULL, NULL, NULL, ?, NULL, NULL, NULL,
                           'test-facts.text-ra')""",
                [run_id, "pytest", m.group(2), m.group(1).lower(), ln.strip()[:400]],
            )
    return run_id


def _perf_budgets(lines: list[str]) -> dict[str, float]:
    out = {}
    for ln in lines:
        m = st._PERF_TABLE_ROW_RE.match(ln)  # noqa: SLF001
        if m and not ln.startswith("| Benchmark") and "---" not in ln:
            try:
                out[m.group(1).strip()] = float(m.group(3).rstrip("s"))
            except ValueError:
                pass
    return out


# ---------------------------------------------------------------- queries


def _pick_run(con, run: int | None, wt: str, gate: str | None, only_failed: bool = False):
    q = "SELECT * FROM runs WHERE wt = ?"
    args: list = [wt]
    if gate:
        q += " AND gate = ?"
        args.append(gate)
    if only_failed:
        q += """ AND run_id IN (
            SELECT run_id FROM legs WHERE status LIKE '%FAIL%'
            UNION SELECT run_id FROM test_facts WHERE outcome IN ('failed','error'))"""
    if run:
        q += " AND run_id = ?"
        args.append(run)
    q += " ORDER BY started_at DESC NULLS LAST LIMIT 1"
    rows = con.execute(q, args).fetchall()
    if not rows:
        return None
    cols = [d[0] for d in con.description]
    return dict(zip(cols, rows[0]))


def _artifact_trace(r: dict) -> str:
    parts = [r.get("artifact_state") or "not_collected"]
    if r.get("artifact_dir"):
        parts.append(f"dir={r['artifact_dir']}")
    if r.get("junit_path"):
        parts.append(f"junit={r['junit_path']}")
    return " · ".join(parts)


def _warning_count(con, run_id: int) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM artifacts WHERE run_id = ? AND kind = 'warning' AND status = 'warn'",
        [run_id],
    ).fetchone()[0]


def _run_digest(con, r: dict, max_legs: int = 24) -> str:
    bad = [
        lg
        for lg in con.execute(
            "SELECT leg, seconds, status FROM legs WHERE run_id = ? AND status LIKE '%FAIL%'",
            [r["run_id"]],
        ).fetchall()
    ]
    legs = con.execute(
        "SELECT leg, seconds, status FROM legs WHERE run_id = ? LIMIT ?",
        [r["run_id"], max_legs],
    ).fetchall()
    ntests = con.execute(
        "SELECT outcome, COUNT(*) FROM test_facts WHERE run_id = ? GROUP BY outcome",
        [r["run_id"]],
    ).fetchall()
    out = [
        f"run {r['run_id']}  {r['gate']}{'@' + r['wt'] if r['wt'] else ''}  started {r['started_at']}  wall {r['elapsed_s']}s  exit {r['exit_code']}"
    ]
    out.append(
        f"  summary: {r['summary']}" + (f"  commit {r['commit_sha']}" if r["commit_sha"] else "")
    )
    out.append(f"  artifacts: {_artifact_trace(r)}")
    warning_count = _warning_count(con, r["run_id"])
    out.append(f"  warnings: {warning_count} (see: gate_query artifacts --status warn)")
    for leg, secs, status in legs:
        out.append(f"  {leg:.<34s} {secs if secs is not None else '—':>7}  {status}")
    if ntests:
        out.append("  tests: " + ", ".join(f"{n} {o}" for o, n in ntests))
    if bad:
        out.append("  FAILED LEGS: " + ", ".join(lg[0] for lg in bad))
    return "\n".join(out)


def cmd_artifacts(con, args) -> str:  # noqa: C901
    where = ["1 = 1"]
    params: list = []
    if args.run is not None:
        where.append("a.run_id = ?")
        params.append(args.run)
    if args.kind:
        where.append("a.kind = ?")
        params.append(args.kind)
    if args.status:
        where.append("a.status = ?")
        params.append(args.status)
    if args.gate:
        where.append("r.gate = ?")
        params.append(args.gate)
    if args.wt:
        where.append("r.wt = ?")
        params.append(args.wt)
    rows = con.execute(
        f"""SELECT a.run_id, r.gate, r.wt, r.started_at, a.kind, a.target, a.status,
                          a.duration_s, a.message, a.fingerprint, a.metadata_json, a.schema,
                          a.source_rel, a.source_offset
             FROM artifacts a JOIN runs r USING (run_id)
             WHERE {" AND ".join(where)}
             ORDER BY r.started_at DESC, a.kind, a.target LIMIT ?""",  # noqa: S608 (where list appends literal column fragments — canonical builder, see _filter_clause)
        [*params, args.last],
    ).fetchall()
    names = [
        "run_id",
        "gate",
        "wt",
        "started_at",
        "kind",
        "target",
        "status",
        "duration_s",
        "message",
        "fingerprint",
        "metadata_json",
        "schema",
        "source_rel",
        "source_offset",
    ]
    records = []
    for row in rows:
        record = dict(zip(names, row, strict=True))
        raw_metadata = record.pop("metadata_json")
        try:
            record["metadata"] = jsonio.loads(raw_metadata or "{}")
        except jsonio.JSONDecodeError:
            record["metadata"] = {"raw": raw_metadata}
        records.append(record)
    if args.json:
        return json.dumps(records, default=str, sort_keys=True)
    if not records:
        return "no matching artifacts (optional artifact outputs are not collected)"
    out = [f"{len(records)} artifact record(s)"]
    for record in records:
        duration = f" {record['duration_s']:.2f}s" if record["duration_s"] is not None else ""
        scope = f"@{record['wt']}" if record["wt"] else ""
        message = f" — {record['message'].splitlines()[0]}" if record["message"] else ""
        out.append(
            f"  run {record['run_id']} {record['gate']}{scope} {record['kind']} "
            f"{record['target']} {record['status']}{duration}{message}"
        )
    return "\n".join(out)


def cmd_latest(con, args) -> str:
    gate = None if args.gate == "all" else args.gate
    if gate is None and not args.run:
        gates = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT gate FROM runs WHERE wt = ? ORDER BY gate", [args.wt]
            ).fetchall()
        ]
        out = ["newest run per gate:"]
        for g in gates:
            r = _pick_run(con, None, args.wt, g)
            if r:
                warnings = _warning_count(con, r["run_id"])
                warning_suffix = f"  warnings={warnings}" if warnings else ""
                out.append(
                    f"  {r['gate']:12s} run {r['run_id']}  {r['started_at']}  "
                    f"exit {r['exit_code']}  {r['summary']}{warning_suffix}"
                )
        return "\n".join(out)
    r = _pick_run(con, args.run, args.wt, gate)
    if r is None:
        return "no indexed runs (run a gate, then retry; refresh is automatic)"
    if args.json:
        return json.dumps(r, default=str)
    return _run_digest(con, r)


def cmd_failures(con, args) -> str:
    if getattr(args, "recent", None):
        return _recent_failures(con, args)
    gate = None if args.gate == "all" else args.gate
    r = _pick_run(con, args.run, args.wt, gate, only_failed=not args.any_run)
    if r is None:
        return "no failed runs indexed" if not args.any_run else "no runs indexed"
    tests = con.execute(
        "SELECT node_id, outcome, seconds, err_head, err_blob FROM test_facts "
        "WHERE run_id = ? AND outcome IN ('failed','error') LIMIT ?",
        [r["run_id"], args.limit],
    ).fetchall()
    bad_legs = con.execute(
        "SELECT leg, status FROM legs WHERE run_id = ? AND status LIKE '%FAIL%'",
        [r["run_id"]],
    ).fetchall()
    lines = [
        f"run {r['run_id']}  {r['gate']}{'@' + r['wt'] if r['wt'] else ''}  started {r['started_at']}  exit {r['exit_code']}"
    ]
    lines.append(f"  artifacts: {_artifact_trace(r)}")
    warning_count = _warning_count(con, r["run_id"])
    lines.append(f"  warnings: {warning_count} (see: gate_query artifacts --status warn)")
    if not tests and not bad_legs:
        lines.append("  no failures in this run")
    leg_heads = {
        lg[0]: lg[1]
        for lg in con.execute(
            "SELECT leg, err_head FROM legs WHERE run_id = ? AND err_head IS NOT NULL",
            [r["run_id"]],
        ).fetchall()
    }
    for leg, status in bad_legs:
        lines.append(f"  LEG FAIL: {leg} ({status})")
        for el in (leg_heads.get(leg) or "").splitlines()[:6]:
            lines.append(f"      {el}")
    for node, outcome, secs, ehead, _eblob in tests:
        lines.append(
            f"  {outcome.upper()}: {node} ({secs:.2f}s)" if secs else f"  {outcome.upper()}: {node}"
        )
        if ehead and not args.brief:
            for el in ehead.splitlines()[:6]:
                lines.append(f"      {el}")
    if args.full:
        lines.extend(_full_tail(r))
    text = "\n".join(lines)
    return (
        text
        if args.full or len(text) < 4000
        else text[:4000] + "\n  … (--full for complete error text)"
    )


def cmd_recent(con, args) -> str:
    """Last N runs of a gate, newest first, PASS/FAIL each (run history)."""
    gate = None if args.gate == "all" else args.gate
    q = "SELECT * FROM runs WHERE wt = ?"
    qargs: list = [args.wt]
    if gate:
        q += " AND gate = ?"
        qargs.append(gate)
    q += " ORDER BY started_at DESC LIMIT ?"
    qargs.append(args.last)
    rows = con.execute(q, qargs).fetchall()
    if not rows:
        return "no indexed runs for this gate/wt"
    cols = [d[0] for d in con.description]
    out = [f"last {len(rows)} {gate or 'all-gate'} runs (newest first):"]
    for row in rows:
        r = dict(zip(cols, row))
        bad_legs = [
            lg[0]
            for lg in con.execute(
                "SELECT leg FROM legs WHERE run_id = ? AND status LIKE '%FAIL%'",
                [r["run_id"]],
            ).fetchall()
        ]
        failed = con.execute(
            "SELECT node_id FROM test_facts WHERE run_id = ? AND outcome IN ('failed','error')",
            [r["run_id"]],
        ).fetchall()
        status = "FAIL" if (bad_legs or failed) else "PASS"
        warnings = _warning_count(con, r["run_id"])
        wt = f"@{r['wt']}" if r["wt"] else ""
        line = (
            f"  run {r['run_id']}  {r['gate']}{wt}  {r['started_at']}  "
            f"exit {r['exit_code']}  {status}"
        )
        if warnings:
            line += f"  warnings={warnings}"
        if bad_legs:
            line += f"  legs: {', '.join(bad_legs)}"
        if failed:
            line += f"  tests: {len(failed)} failed"
        out.append(line)
        if args.tests and failed:
            for (node,) in failed[:5]:
                out.append(f"        {node}")
            if len(failed) > 5:
                out.append(f"        +{len(failed) - 5} more")
    return "\n".join(out)


def _recent_failures(con, args) -> str:
    """Cross-run view: one line per failed run among the last N runs."""
    gate = None if args.gate == "all" else args.gate
    q = "SELECT * FROM runs WHERE wt = ?"
    qargs: list = [args.wt]
    if gate:
        q += " AND gate = ?"
        qargs.append(gate)
    q += " ORDER BY started_at DESC LIMIT ?"
    qargs.append(args.recent)
    rows = con.execute(q, qargs).fetchall()
    if not rows:
        return "no indexed runs for this gate/wt"
    cols = [d[0] for d in con.description]
    out, nfail = [], 0
    for row in rows:
        r = dict(zip(cols, row))
        legs = con.execute(
            "SELECT leg FROM legs WHERE run_id = ? AND status LIKE '%FAIL%'",
            [r["run_id"]],
        ).fetchall()
        ntests = con.execute(
            "SELECT COUNT(*) FROM test_facts WHERE run_id = ? AND outcome IN ('failed','error')",
            [r["run_id"]],
        ).fetchone()[0]
        if not legs and not ntests:
            continue
        nfail += 1
        legnames = ", ".join(lg[0] for lg in legs)
        tpart = f"; {ntests} failed test(s)" if ntests else ""
        wt = f"@{r['wt']}" if r["wt"] else ""
        out.append(
            f"  run {r['run_id']}  {r['gate']}{wt}  {r['started_at']}  "
            f"exit {r['exit_code']}  - {legnames or 'tests'}{tpart}"
        )
    scope = gate or "all gates"
    head = f"{nfail} of the last {len(rows)} {scope} runs failed  (detail: --run ID)"
    return head + ("\n" + "\n".join(out) if out else " — all green")


def _full_tail(r: dict) -> list[str]:
    """Last 60 lines of the run's raw block — live file or zstd archive."""
    if r["arch_path"]:
        blob = decompress(Path(r["arch_path"]).read_bytes()).decode("utf-8", errors="replace")
        return ["--- archived block tail (last 60 lines) ---"] + blob.splitlines()[-60:]
    path = ROOT / r["src_rel"]
    if not path.exists():
        return ["  (raw report file no longer present)"]
    with open(path, "rb") as f:
        f.seek(r["header_offset"])
        blob = f.read(r["nbytes"]).decode("utf-8", errors="replace")
    return ["--- full block tail (last 60 lines) ---"] + blob.splitlines()[-60:]


def _run_record(con, run_id: int, gate: str | None = None) -> dict | None:
    query = "SELECT * FROM runs WHERE run_id = ?"
    params: list = [run_id]
    if gate:
        query += " AND gate = ?"
        params.append(gate)
    row = con.execute(query, params).fetchone()
    if row is None:
        return None
    return dict(zip([column[0] for column in con.description], row))


def _compare_facts(con, run_id: int) -> dict[str, dict]:
    rows = con.execute(
        """SELECT node_id, leg, file, outcome, seconds, phase, phase_seconds_json,
                  markers_json, file_line, error_fingerprint, worker
           FROM test_facts WHERE run_id = ? ORDER BY node_id""",
        [run_id],
    ).fetchall()
    names = [
        "leg",
        "file",
        "outcome",
        "seconds",
        "phase",
        "phase_seconds_json",
        "markers_json",
        "file_line",
        "error_fingerprint",
        "worker",
    ]
    return {row[0]: dict(zip(names, row[1:], strict=True)) | {"node_id": row[0]} for row in rows}


def _pct_delta(before: float | None, after: float | None) -> float | None:
    if before in (None, 0) or after is None:
        return None
    return (after - before) / before * 100


def _compare_payload(con, run_a: int, run_b: int, gate: str | None = None) -> dict:  # noqa: C901
    left = _run_record(con, run_a, gate)
    right = _run_record(con, run_b, gate)
    if left is None or right is None:
        missing = run_a if left is None else run_b
        return {"error": f"run {missing} not found"}
    leg_rows = {}
    for label, record in (("a", left), ("b", right)):
        leg_rows[label] = {
            row[0]: {"seconds": row[1], "status": row[2]}
            for row in con.execute(
                "SELECT leg, seconds, status FROM legs WHERE run_id = ?",
                [record["run_id"]],
            ).fetchall()
        }
    leg_names_a, leg_names_b = set(leg_rows["a"]), set(leg_rows["b"])
    leg_changes = []
    for leg in sorted(leg_names_a & leg_names_b):
        before = leg_rows["a"][leg]
        after = leg_rows["b"][leg]
        if before != after:
            leg_changes.append(
                {
                    "leg": leg,
                    "before": before,
                    "after": after,
                    "delta_s": (
                        after["seconds"] - before["seconds"]
                        if after["seconds"] is not None and before["seconds"] is not None
                        else None
                    ),
                    "delta_pct": _pct_delta(before["seconds"], after["seconds"]),
                }
            )
    facts_a, facts_b = _compare_facts(con, run_a), _compare_facts(con, run_b)
    failed_a = {node for node, fact in facts_a.items() if fact["outcome"] in ("failed", "error")}
    failed_b = {node for node, fact in facts_b.items() if fact["outcome"] in ("failed", "error")}
    outcome_changes = []
    for node in sorted(facts_a.keys() & facts_b.keys()):
        before, after = facts_a[node], facts_b[node]
        if before["outcome"] != after["outcome"]:
            outcome_changes.append(
                {
                    "node_id": node,
                    "before": before["outcome"],
                    "after": after["outcome"],
                    "before_seconds": before["seconds"],
                    "after_seconds": after["seconds"],
                    "delta_s": (
                        after["seconds"] - before["seconds"]
                        if after["seconds"] is not None and before["seconds"] is not None
                        else None
                    ),
                }
            )
    warnings = []
    for key, label in (
        ("gate", "gate"),
        ("wt", "worktree"),
        ("python_ver", "Python version"),
        ("jobs", "job count"),
        ("commit_sha", "source commit"),
    ):
        if left.get(key) != right.get(key):
            warnings.append(f"{label} differs: {left.get(key)!r} -> {right.get(key)!r}")
    if left.get("complete") != right.get("complete"):
        warnings.append("run completeness differs")
    if leg_names_a != leg_names_b:
        warnings.append("gate shape differs: leg labels are not identical")
    if len(facts_a) != len(facts_b):
        warnings.append(f"test count differs: {len(facts_a)} -> {len(facts_b)}")
    for label, record in (("a", left), ("b", right)):
        record["test_count"] = con.execute(
            "SELECT COUNT(*) FROM test_facts WHERE run_id = ?", [record["run_id"]]
        ).fetchone()[0]
    return {
        "run_a": left,
        "run_b": right,
        "legs": {
            "added": sorted(leg_names_b - leg_names_a),
            "removed": sorted(leg_names_a - leg_names_b),
            "changed": leg_changes,
        },
        "tests": {
            "added": sorted(facts_b.keys() - facts_a.keys()),
            "removed": sorted(facts_a.keys() - facts_b.keys()),
            "failed_added": sorted(failed_b - failed_a),
            "failed_removed": sorted(failed_a - failed_b),
            "failed_persisting": sorted(failed_a & failed_b),
            "outcome_changes": outcome_changes,
        },
        "warnings": warnings,
    }


def cmd_compare(con, args) -> str:
    payload = _compare_payload(con, args.run_a, args.run_b, args.gate)
    if "error" in payload:
        return payload["error"]
    if args.json:
        return json.dumps(payload, default=str, sort_keys=True)
    left, right = payload["run_a"], payload["run_b"]
    out = [
        f"compare run {left['run_id']} -> {right['run_id']} ({left['gate']} -> {right['gate']})",
        f"  metadata: commit {left.get('commit_sha')} -> {right.get('commit_sha')}, "
        f"elapsed {left.get('elapsed_s')}s -> {right.get('elapsed_s')}s",
    ]
    changed = payload["legs"]["changed"]
    out.append(f"  legs: {len(changed)} changed")
    for change in changed:
        out.append(
            f"    {change['leg']}: {change['before']['seconds']}s {change['before']['status']} -> "
            f"{change['after']['seconds']}s {change['after']['status']} "
            f"({change['delta_s']:+.2f}s)"
            if change["delta_s"] is not None
            else f"    {change['leg']}: {change['before']['status']} -> {change['after']['status']}"
        )
    for key, label in (
        ("failed_added", "failed added"),
        ("failed_removed", "failed removed"),
        ("failed_persisting", "failed persisting"),
    ):
        values = payload["tests"][key]
        if values:
            out.append(f"  {label}: {', '.join(values)}")
    changes = payload["tests"]["outcome_changes"]
    if changes:
        out.append(f"  outcome changes: {len(changes)}")
        for change in changes:
            out.append(f"    {change['node_id']}: {change['before']} -> {change['after']}")
    if payload["warnings"]:
        out.append("  warnings:")
        out.extend(f"    {warning}" for warning in payload["warnings"])
    return "\n".join(out)


def _test_history_rows(con, args) -> tuple[list[dict], str]:
    where = ["1 = 1"]
    params: list = []
    if getattr(args, "gate", None):
        where.append("r.gate = ?")
        params.append(args.gate)
    if getattr(args, "wt", ""):
        where.append("r.wt = ?")
        params.append(args.wt)
    if args.node:
        where.append("tf.node_id = ?")
        params.append(args.node)
        metric = "node history"
        order = "r.started_at DESC"
    elif args.marker:
        where.append("tf.markers_json LIKE ?")
        params.append(f'%"{args.marker}"%')
        metric = f"marker={args.marker}"
        order = "r.started_at DESC, tf.seconds DESC NULLS LAST"
    elif args.slowest:
        metric = "slowest serial testcase seconds (not wall time)"
        order = "tf.seconds DESC NULLS LAST, r.started_at DESC"
    else:
        return [], "specify --run, --node, --marker, or --slowest"
    query = f"""SELECT r.run_id, r.gate, r.wt, r.started_at, r.commit_sha, r.python_ver,
                         r.jobs, tf.node_id, tf.file, tf.outcome, tf.seconds, tf.phase,
                         tf.phase_seconds_json, tf.markers_json, tf.file_line,
                         tf.error_fingerprint, tf.worker
                  FROM test_facts tf JOIN runs r USING (run_id)
                   WHERE {" AND ".join(where)} ORDER BY {order} LIMIT ?"""  # noqa: S608 (where list appends literal column fragments; order is a literal-join builder — see _filter_clause)
    params.append(args.last)
    names = [
        "run_id",
        "gate",
        "wt",
        "started_at",
        "commit_sha",
        "python_ver",
        "jobs",
        "node_id",
        "file",
        "outcome",
        "seconds",
        "phase",
        "phase_seconds_json",
        "markers_json",
        "file_line",
        "error_fingerprint",
        "worker",
    ]
    rows = []
    for row in con.execute(query, params).fetchall():
        record = dict(zip(names, row, strict=True))
        for key, default in (("phase_seconds_json", "{}"), ("markers_json", "[]")):
            try:
                record[key.removesuffix("_json")] = jsonio.loads(record[key] or default)
            except jsonio.JSONDecodeError:
                record[key.removesuffix("_json")] = default
        rows.append(record)
    return rows, metric


_FACT_NAMES = [
    "node_id",
    "file",
    "outcome",
    "seconds",
    "phase",
    "phase_seconds_json",
    "markers_json",
    "file_line",
    "error_fingerprint",
    "worker",
    "err_head",
]

_FACT_SELECT = ", ".join(f"tf.{name}" for name in _FACT_NAMES)

# group key -> SQL expression over the `tf` alias. Keys are literals; a row
# with no value for the key lands in "(unknown)" rather than silently
# merging with a real group.
_GROUP_KEYS = {
    "file": "coalesce(tf.file, '(unknown)')",
    "class": (
        "CASE WHEN len(string_split(tf.node_id, '::')) >= 3 "
        "THEN split_part(tf.node_id, '::', 2) ELSE '(module)' END"
    ),
    "worker": "coalesce(tf.worker, '(unknown)')",
}

_GROUP_NAMES = ["group", "tests", "seconds", "setup", "call", "teardown", "failed", "skipped"]

_GROUP_SELECT = """SELECT {key},
       count(*),
       sum(tf.seconds),
       coalesce(sum(try_cast(json_extract_string(tf.phase_seconds_json, '$.setup.seconds') AS DOUBLE)), 0),
       coalesce(sum(try_cast(json_extract_string(tf.phase_seconds_json, '$.call.seconds') AS DOUBLE)), 0),
       coalesce(sum(try_cast(json_extract_string(tf.phase_seconds_json, '$.teardown.seconds') AS DOUBLE)), 0),
       coalesce(sum(CASE WHEN tf.outcome IN ('failed', 'error') THEN 1 ELSE 0 END), 0),
       coalesce(sum(CASE WHEN tf.outcome = 'skipped' THEN 1 ELSE 0 END), 0)
  FROM test_facts tf JOIN runs r USING (run_id)
 WHERE {where}
 GROUP BY 1
 ORDER BY 3 DESC NULLS LAST, 2 DESC, 1"""


def _tests_scope(con, args) -> tuple[list[str], list]:
    """WHERE fragments + params selecting the rows a `tests` query spans.

    `--run` pins one run; otherwise the most recent `--last` runs of the
    gate/worktree filter. `--outcome` narrows either."""
    where = ["1 = 1"]
    params: list = []
    if args.run is not None:
        where.append("tf.run_id = ?")
        params.append(args.run)
    else:
        where.append(
            "r.run_id IN (SELECT run_id FROM runs "  # noqa: S608  # schema-constant fragments + ?-binds
            "WHERE run_id IN (SELECT DISTINCT run_id FROM test_facts) "
            + ("AND gate = ? " if getattr(args, "gate", None) else "")
            + ("AND wt = ? " if getattr(args, "wt", "") else "")
            + "ORDER BY started_at DESC NULLS LAST LIMIT ?)"
        )
        if getattr(args, "gate", None):
            params.append(args.gate)
        if getattr(args, "wt", ""):
            params.append(args.wt)
        params.append(max(1, args.last))
    if args.outcome != "all":
        where.append("tf.outcome = ?")
        params.append(args.outcome)
    return where, params


def _run_label(con, run_id: int) -> str:
    row = con.execute("SELECT gate, wt FROM runs WHERE run_id = ?", [run_id]).fetchone()
    if row is None:
        return f"run {run_id}"
    return f"run {run_id} ({row[0]}{'@' + row[1] if row[1] else ''})"


def _test_groups(con, args, where: list[str], params: list) -> list[dict]:
    rows = con.execute(
        _GROUP_SELECT.format(key=_GROUP_KEYS[args.group_by], where=" AND ".join(where)),
        params,
    ).fetchall()
    return [dict(zip(_GROUP_NAMES, row, strict=True)) for row in rows]


def cmd_tests(con, args) -> str:  # noqa: C901  (three modes: aggregates, one run, history)
    limit = getattr(args, "limit", 50)
    if getattr(args, "group_by", None):
        where, params = _tests_scope(con, args)
        scope = (
            _run_label(con, args.run)
            if args.run is not None
            else (
                f"last {max(1, args.last)} run(s)"
                + (f" of {args.gate}" if getattr(args, "gate", None) else "")
                + (f"@{args.wt}" if getattr(args, "wt", "") else "")
            )
        )
        groups = _test_groups(con, args, where, params)
        shown = groups if limit <= 0 else groups[:limit]
        if args.json:
            return json.dumps(shown, default=str)
        if not groups:
            return f"no test rows for {scope}"
        total_rows = sum(g["tests"] for g in groups)
        head = (
            f"{scope} by {args.group_by}: {len(shown)} of {len(groups)} group(s), "
            f"{total_rows} row(s); sorted by seconds desc "
            f"(--limit {limit}; 0 = all)"
        )
        out = [
            head,
            f"  {'seconds':>9s} {'setup':>8s} {'call':>9s} {'teardown':>8s} "
            f"{'tests':>6s} {'failed':>6s} {'skipped':>7s}  {args.group_by}",
        ]
        for g in shown:
            out.append(
                f"  {g['seconds'] or 0.0:9.2f} {g['setup']:8.2f} {g['call']:9.2f} "
                f"{g['teardown']:8.2f} {g['tests']:6d} {g['failed']:6d} {g['skipped']:7d}  "
                f"{g['group']}"
            )
        return "\n".join(out)
    if args.run is not None:
        where, params = _tests_scope(con, args)
        total = con.execute(
            f"SELECT outcome, count(*) FROM test_facts tf WHERE {' AND '.join(where)} "  # noqa: S608 (where list appends literal column fragments with ? placeholders — see _tests_scope)
            "GROUP BY 1 ORDER BY 1",
            params,
        ).fetchall()
        if (
            not total
            and con.execute("SELECT 1 FROM runs WHERE run_id = ?", [args.run]).fetchone() is None
        ):
            return f"run {args.run} not indexed"
        # Slowest first is the default: the point of the verb is to find
        # where the serial time goes. --slowest is kept as an alias.
        rows = con.execute(
            f"SELECT {_FACT_SELECT} FROM test_facts tf WHERE {' AND '.join(where)} "  # noqa: S608 (same builder)
            "ORDER BY tf.seconds DESC NULLS LAST, tf.node_id" + ("" if limit <= 0 else " LIMIT ?"),
            params + ([] if limit <= 0 else [limit]),
        ).fetchall()
        records = []
        for row in rows:
            record = dict(zip(_FACT_NAMES, row, strict=True))
            for key, default in (("phase_seconds_json", "{}"), ("markers_json", "[]")):
                try:
                    record[key.removesuffix("_json")] = jsonio.loads(record[key] or default)
                except jsonio.JSONDecodeError:
                    record[key.removesuffix("_json")] = default
            records.append(record)
        if args.json:
            return json.dumps(records, default=str)
        scope = _run_label(con, args.run)
        n_total = sum(n for _o, n in total)
        if not records:
            return f"{scope}: no test rows" + (
                "" if n_total == 0 else f" for outcome={args.outcome}"
            )
        counts = ", ".join(f"{n} {o}" for o, n in total)
        out = [
            f"{scope}: showing {len(records)} of {n_total} row(s) for outcome={args.outcome} "
            f"({counts}); slowest first (--limit {limit}; 0 = all)"
        ]
        for record in records:
            duration = f" ({record['seconds']:.2f}s)" if record["seconds"] is not None else ""
            worker = f"[{record['worker']}] " if record["worker"] else ""
            out.append(f"  {record['outcome'].upper():7s} {worker}{record['node_id']}{duration}")
        return "\n".join(out)
    rows, metric = _test_history_rows(con, args)
    if args.json:
        return json.dumps(rows, default=str, sort_keys=True)
    if not rows:
        return f"no test history for {metric}"
    out = [metric]
    for row in rows:
        duration = f" ({row['seconds']:.2f}s)" if row["seconds"] is not None else ""
        markers = ",".join(row["markers"])
        marker_text = f" markers={markers}" if markers else ""
        scope = f"@{row['wt']}" if row["wt"] else ""
        out.append(
            f"  run {row['run_id']} {row['gate']}{scope} {row['started_at']} "
            f"{row['outcome']} {row['node_id']}{duration}{marker_text}"
        )
    return "\n".join(out)


def _cluster_payload(con, args) -> list[dict]:
    where = [
        "tf.error_fingerprint IS NOT NULL",
        "tf.error_fingerprint != ''",
        "tf.outcome IN ('failed', 'error')",
    ]
    params: list = []
    if args.fingerprint:
        where.append("tf.error_fingerprint = ?")
        params.append(args.fingerprint)
    if args.last:
        where.append("r.run_id IN (SELECT run_id FROM runs ORDER BY started_at DESC LIMIT ?)")
        params.append(args.last)
    names = [
        "fingerprint",
        "run_id",
        "gate",
        "wt",
        "started_at",
        "commit_sha",
        "node_id",
        "outcome",
        "err_head",
        "src_rel",
        "header_offset",
        "junit_path",
    ]
    grouped: dict[str, dict] = {}
    for row in con.execute(
        f"""SELECT tf.error_fingerprint, r.run_id, r.gate, r.wt, r.started_at,
                   r.commit_sha, tf.node_id, tf.outcome, tf.err_head, r.src_rel,
                   r.header_offset, r.junit_path
            FROM test_facts tf JOIN runs r USING (run_id)
             WHERE {" AND ".join(where)} ORDER BY r.started_at, r.run_id, tf.node_id""",  # noqa: S608 (where list appends literal column fragments — canonical builder, see _filter_clause)
        params,
    ).fetchall():
        record = dict(zip(names, row, strict=True))
        fingerprint = record["fingerprint"]
        cluster = grouped.setdefault(
            fingerprint,
            {
                "fingerprint": fingerprint,
                "first_seen": record["started_at"],
                "last_seen": record["started_at"],
                "run_ids": set(),
                "distinct_commits": set(),
                "distinct_worktrees": set(),
                "affected_node_ids": set(),
                "representative_error_head": None,
                "transitions": [],
                "sources": [],
                "history": [],
            },
        )
        cluster["last_seen"] = record["started_at"]
        cluster["run_ids"].add(record["run_id"])
        cluster["distinct_commits"].add(record["commit_sha"] or "")
        cluster["distinct_worktrees"].add(record["wt"] or "")
        cluster["affected_node_ids"].add(record["node_id"])
        if not cluster["representative_error_head"] and record["err_head"]:
            cluster["representative_error_head"] = record["err_head"][:400]
        prior = next(
            (item for item in reversed(cluster["history"]) if item["node_id"] == record["node_id"]),
            None,
        )
        if prior and prior["outcome"] != record["outcome"]:
            cluster["transitions"].append(
                {
                    "node_id": record["node_id"],
                    "from": prior["outcome"],
                    "to": record["outcome"],
                    "at": record["started_at"],
                }
            )
        cluster["history"].append(
            {
                "run_id": record["run_id"],
                "node_id": record["node_id"],
                "outcome": record["outcome"],
                "started_at": record["started_at"],
            }
        )
        source = {
            "run_id": record["run_id"],
            "report": record["src_rel"],
            "report_offset": record["header_offset"],
            "junit": record["junit_path"],
        }
        if source not in cluster["sources"]:
            cluster["sources"].append(source)
    for cluster in grouped.values():
        cluster["run_count"] = len(cluster.pop("run_ids"))
        cluster["distinct_commits"] = len(cluster["distinct_commits"])
        cluster["distinct_worktrees"] = len(cluster["distinct_worktrees"])
        cluster["affected_node_ids"] = sorted(cluster["affected_node_ids"])
    return sorted(grouped.values(), key=lambda item: item["last_seen"], reverse=True)


def cmd_clusters(con, args) -> str:
    clusters = _cluster_payload(con, args)
    if args.json:
        return json.dumps(clusters, default=str, sort_keys=True)
    if not clusters:
        return "no recurring normalized failures"
    out = [f"{len(clusters)} normalized failure cluster(s)"]
    for cluster in clusters:
        out.append(
            f"  {cluster['fingerprint']}  runs={cluster['run_count']}  "
            f"commits={cluster['distinct_commits']}  worktrees={cluster['distinct_worktrees']}"
        )
        out.append(
            f"    {cluster['first_seen']} -> {cluster['last_seen']}  "
            f"nodes={', '.join(cluster['affected_node_ids'])}"
        )
        if cluster["transitions"]:
            transitions = ", ".join(
                f"{item['node_id']} {item['from']}->{item['to']}" for item in cluster["transitions"]
            )
            out.append(f"    transitions: {transitions}")
        if cluster["representative_error_head"]:
            out.append(
                f"    representative: {cluster['representative_error_head'].splitlines()[0]}"
            )
    return "\n".join(out)


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _test_phase_totals(con, run_ids: list[int]) -> dict[str, float]:
    if not run_ids:
        return {}
    placeholders = ",".join("?" for _ in run_ids)
    totals = {"total": 0.0, "setup": 0.0, "call": 0.0, "teardown": 0.0}
    for seconds, phase_json in con.execute(
        f"""SELECT seconds, phase_seconds_json FROM test_facts
             WHERE run_id IN ({placeholders})""",  # noqa: S608 (? placeholders only, joined from the `run_ids` param list)
        run_ids,
    ).fetchall():
        if seconds is not None:
            totals["total"] += seconds
        try:
            phases = jsonio.loads(phase_json or "{}")
        except jsonio.JSONDecodeError:
            phases = {}
        for phase in ("setup", "call", "teardown"):
            value = phases.get(phase, {}).get("seconds")
            if isinstance(value, (int, float)):
                totals[phase] += value
    return totals


def cmd_timing(con, args) -> str:
    pass_only = getattr(args, "pass_only", False)
    status_clause = _filter_clause("b", "notfail_notskip") if pass_only else ""
    rows = con.execute(
        f"""SELECT r.run_id, r.started_at, b.seconds, b.budget_s, b.status, r.wt
            FROM bench b JOIN runs r USING (run_id)
            WHERE b.bench = ?{status_clause} ORDER BY r.started_at DESC LIMIT ?""",  # noqa: S608 (status filter clause allowlisted in _FILTER_CLAUSES)
        [args.leg, args.last],
    ).fetchall()
    if not rows:
        leg_clause = _filter_clause("l", "notfail_notskip") if pass_only else ""
        rows = con.execute(
            f"""SELECT r.run_id, r.started_at, l.seconds, NULL, l.status, r.wt
                FROM legs l JOIN runs r USING (run_id)
                WHERE l.leg = ?{leg_clause} ORDER BY r.started_at DESC LIMIT ?""",  # noqa: S608 (leg filter clause allowlisted in _FILTER_CLAUSES)
            [args.leg, args.last],
        ).fetchall()
    if not rows:
        return f"no history for leg {args.leg!r}"
    out = [f"{args.leg} — last {len(rows)} runs (newest first)"]
    for _, started, secs, budget, status, wt in rows:
        b = f" / budget {budget}s" if budget else ""
        out.append(f"  {started}{'@' + wt if wt else '':14s} {secs:7.2f}s{b}  {status}")
    values = [row[2] for row in rows if row[2] is not None]
    if values:
        out.append(
            f"  stats: min {min(values):.2f}s · p25 {_percentile(values, 0.25):.2f}s · "
            f"median {_percentile(values, 0.5):.2f}s · p75 {_percentile(values, 0.75):.2f}s · "
            f"max {max(values):.2f}s"
        )
    budget = rows[0][3]
    if budget:
        out.append(
            f"  latest budget utilization: {rows[0][2] / budget * 100:.1f}% "
            f"({rows[0][2]:.2f}s / {budget:.2f}s)"
        )
    run_ids = [row[0] for row in rows]
    phase_totals = _test_phase_totals(con, run_ids)
    if phase_totals["total"]:
        out.append(
            "  test phases (serial testcase seconds; not wall time): "
            f"total {phase_totals['total']:.2f}s · setup {phase_totals['setup']:.2f}s · "
            f"call {phase_totals['call']:.2f}s · teardown {phase_totals['teardown']:.2f}s"
        )
    if getattr(args, "critical_path", False):
        placeholders = ",".join("?" for _ in run_ids)
        critical = con.execute(
            f"""SELECT r.run_id, r.started_at, tf.node_id, tf.worker, tf.seconds
                FROM test_facts tf JOIN runs r USING (run_id)
                WHERE tf.run_id IN ({placeholders})
                ORDER BY tf.seconds DESC NULLS LAST LIMIT 10""",  # noqa: S608 (? placeholders only, joined from the `run_ids` param list)
            run_ids,
        ).fetchall()
        out.append("  critical-path candidates (serial testcase seconds; not wall time):")
        out.extend(
            f"    run {run_id} {started} {seconds:.2f}s worker {worker or 'unknown'} {node}"
            for run_id, started, node, worker, seconds in critical
            if seconds is not None
        )
    return "\n".join(out)


_UNSAFE_STEP_LABEL = re.compile(r"[/\\\x00]")


def _safe_step_label(label: str) -> str:
    """Mirror of `helpers.misc.gate_retain.safe_label` — writer and reader
    must derive the same filename, so both sanitize identically."""
    return _UNSAFE_STEP_LABEL.sub("_", label)


def cmd_output(con, args) -> str:
    """Print a leg's retained full stdout (gate_output_fidelity S3).

    The report carries a capped tail and the index carries a capped
    ``err_head``; neither is the whole story when a leg fails deep inside
    its output. ``retain_test_artifacts`` retains each step's complete
    stdout next to the junit as ``<gate>.<label>.log`` — zstd-compressed as
    ``<gate>.<label>.log.zst`` since gate_artifact_sidecar_zstd S6 (plain
    logs from older runs stay readable) — so this verb reads the record of
    what actually happened instead of re-running the leg and getting a
    different tree, load average, and (for perf) verdict.
    """
    gate = None if args.gate == "all" else args.gate
    r = _pick_run(con, args.run, args.wt, gate, only_failed=False)
    if r is None:
        return "no runs indexed"
    base = _artifact_base(r["wt"], r["artifact_dir"])
    if base is None:
        return (
            f"run {r['run_id']} has no retained artifact directory "
            f"({r['artifact_state'] or 'not_collected'}) — no output log to read "
            f"(the lane predates artifact retention)"
        )
    label = args.leg
    if not label:
        # gate_artifact_sidecar_zstd S6: logs are retained as .log.zst; older
        # run dirs still hold the plain form — list both.
        available = sorted(
            p.name
            for p in (
                *base.glob(f"*{_STEP_LOG_SUFFIX}"),
                *base.glob(f"*{_STEP_LOG_SUFFIX}.zst"),
            )
        )
        if not available:
            return f"run {r['run_id']}: no per-step output logs retained in {base}"
        return "retained output logs (pass --leg <name>):\n" + "\n".join(
            f"  {name}" for name in available
        )
    path = base / f"{r['gate']}.{_safe_step_label(label)}{_STEP_LOG_SUFFIX}"
    if not path.exists():
        path = base / (path.name + ".zst")
    if not path.exists():
        known = sorted(
            p.name.removesuffix(".zst").removesuffix(_STEP_LOG_SUFFIX).removeprefix(f"{r['gate']}.")
            for p in (
                *base.glob(f"{r['gate']}.*{_STEP_LOG_SUFFIX}"),
                *base.glob(f"{r['gate']}.*{_STEP_LOG_SUFFIX}.zst"),
            )
        )
        return (
            f"no retained output for leg {label!r} in run {r['run_id']} "
            f"(retained legs: {', '.join(known) or 'none'})"
        )
    raw = path.read_bytes()
    if path.name.endswith(".zst"):
        raw = decompress(raw)
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if args.grep:
        needle = args.grep.lower()
        kept = [ln for ln in lines if needle in ln.lower()]
        if not kept:
            return f"{path.name}: no line matching {args.grep!r} ({len(lines)} lines)"
        return _cap_output(
            f"{path.name}: {len(kept)} of {len(lines)} line(s) matching {args.grep!r}",
            kept,
            args.tail,
        )
    return _cap_output(f"{path.name}: {len(lines)} line(s)", lines, args.tail)


def _cap_output(header: str, lines: list[str], tail: int) -> str:
    if tail <= 0 or len(lines) <= tail:
        return header + "\n" + "\n".join(lines)
    return header + f" · showing last {tail} (--tail 0 for all)\n" + "\n".join(lines[-tail:])


def cmd_grep(con, args) -> str:
    rows = con.execute(
        """SELECT r.run_id, r.gate, r.started_at, t.node_id, t.err_head
           FROM test_facts t JOIN runs r USING (run_id)
           WHERE t.err_blob LIKE ? LIMIT ?""",
        [f"%{args.substr}%", args.limit],
    ).fetchall()
    return (
        "\n".join(
            f"[{rid}] {gate} {started}: {node} — {(ehead or '')[:120]}"
            for rid, gate, started, node, ehead in rows
        )
        or "no matches in indexed failure text"
    )


# ---------------------------------------------------------------- rotation


def _rotation_plan(con, args) -> list[tuple]:
    """Reports over the keep policy: [(rel, path, prefix_end, arch, n_old)].
    (2026-11-21 lint-audit split out of cmd_rotate for the C901 budget.)"""
    plan = []
    for gate, path, wt, _kind in report_copies():
        if wt:
            continue  # worktree copies are tiny; main corpus is the growth risk
        rel = str(path.relative_to(ROOT))
        size = path.stat().st_size
        if size <= args.max_mb * 1024 * 1024:
            continue
        blocks = con.execute(
            """SELECT run_id, header_offset, started_at FROM runs
               WHERE src_rel = ? AND arch_path IS NULL AND complete
               ORDER BY header_offset""",
            [rel],
        ).fetchall()
        if len(blocks) <= args.keep_runs:
            continue
        cut = blocks[len(blocks) - args.keep_runs]
        # Clamp to the live file: an index whose offsets drifted past EOF
        # (rotations before 2026-11-19 never rebased live rows — see the
        # header_offset rebase below) would otherwise cut beyond the tail,
        # and f.read(prefix_end) then returns the WHOLE file, archiving it
        # and truncating the live report to 0 bytes. Symptom 2026-11-19:
        # database_integrity_report.md 154,375,253 -> 0 bytes.
        prefix_end = min(cut[1], size)
        if prefix_end <= 0 or prefix_end >= size:
            continue  # never archive the whole file; nothing real to keep
        ts = blocks[0][2]
        stamp = ts.strftime("%Y%m%dT%H%M%S") if ts else str(int(time.time()))
        arch = ROOT / "archives" / Path(rel).stem / f"{Path(rel).stem}.{stamp}.zst"
        plan.append((rel, path, prefix_end, arch, len(blocks) - args.keep_runs))
    return plan


def _apply_rotation(con, args, plan: list[tuple]) -> list[str]:
    """Archive + truncate each planned report, rebasing live index rows.
    Returns the per-report output lines (2026-11-21 lint-audit split)."""
    out = []
    for rel, path, prefix_end, arch, n in plan:
        out.append(f"  {rel}: archive first {n} runs (bytes < {prefix_end}) -> {arch}")
        if args.apply:
            with open(path, "rb") as f:
                prefix = f.read(prefix_end)
            arch.parent.mkdir(parents=True, exist_ok=True)
            arch.write_bytes(compress(prefix))
            tail = path.read_bytes()[prefix_end:]
            tmp = path.with_suffix(path.suffix + ".rot")
            tmp.write_bytes(tail)
            os.replace(tmp, path)
            con.execute(
                "UPDATE runs SET arch_path = ? WHERE src_rel = ? AND header_offset < ?",
                [str(arch), rel, prefix_end],
            )
            # Rebase the SURVIVORS. Removing prefix_end bytes from the head
            # shifts every remaining block start down by exactly that much;
            # before 2026-11-19 this rebase was missing, so each rotation
            # left live header_offsets inflated by the cumulative archived
            # prefix. (_full_tail's f.seek then read past EOF and returned
            # empty; cmd_rotate's cut eventually landed beyond the tail and
            # archived the WHOLE file, truncating it to 0 bytes.)
            con.execute(
                "UPDATE runs SET header_offset = header_offset - ? "
                "WHERE src_rel = ? AND arch_path IS NULL AND header_offset >= ?",
                [prefix_end, rel, prefix_end],
            )
            # Rows whose offset was already past EOF cannot be recovered by
            # the shift alone (the bytes they point at are gone) — drop them
            # so the next index pass re-derives the surviving tail blocks
            # from the live file instead of trusting a stale pointer.
            stale_ids = [
                r[0]
                for r in con.execute(
                    "SELECT run_id FROM runs WHERE src_rel = ? AND arch_path IS NULL "
                    "AND header_offset >= ?",
                    [rel, len(tail)],
                ).fetchall()
            ]
            for old_id in stale_ids:
                for table in ("legs", "bench", "test_facts", "artifacts"):
                    con.execute(f"DELETE FROM {table} WHERE run_id = ?", [old_id])  # noqa: S608  # table names are a literal tuple
            if stale_ids:
                con.execute(
                    "DELETE FROM runs WHERE src_rel = ? AND arch_path IS NULL AND header_offset >= ?",
                    [rel, len(tail)],
                )
            con.execute(
                "UPDATE parse_state SET parse_offset = GREATEST(parse_offset - ?, 0), size = ?, mtime_ns = ?, updated_at = ? WHERE src_rel = ?",
                [prefix_end, len(tail), path.stat().st_mtime_ns, datetime.now(), rel],
            )
    return out


def cmd_rotate(con, args) -> str:
    plan = _rotation_plan(con, args)
    if not plan:
        return (
            f"nothing to rotate (default keep policy: last {args.keep_runs} runs, "
            f"rotate past {args.max_mb:g} MB per report; tune with --keep-runs/--max-mb)"
        )
    out = _apply_rotation(con, args, plan)
    header = "ROTATION PLAN (dry-run; --apply to execute):" if not args.apply else "ROTATED:"
    return header + "\n" + "\n".join(out)


# (index name, "table(cols)") for the ART indexes the schema-heal path must
# route around: DuckDB 2.0.0 index maintenance fails ("Failed to delete
# all rows from index") on rows whose entries went missing from the index
# — measured on the live index 2026-11-09, orphaned test_facts rows are
# unindexed — so the heal drops them up front and re-creates them from
# the post-heal tables, repairing the latent staleness.
_REBUILD_INDEXES = (
    ("test_facts_node_idx", "test_facts(node_id, run_id)"),
    ("test_facts_error_idx", "test_facts(error_fingerprint, run_id)"),
    ("artifacts_kind_target_idx", "artifacts(kind, target, run_id)"),
    ("artifacts_status_idx", "artifacts(status, run_id)"),
)


def _rebuild_drop_indexes(con) -> None:
    """Drop the ART indexes the schema-heal path must route around (see
    _REBUILD_INDEXES); re-created from the post-rebuild tables at the end."""
    for name, _target in _REBUILD_INDEXES:
        con.execute(f"DROP INDEX IF EXISTS {name}")


def _rebuild_create_indexes(con) -> None:
    for name, target in _REBUILD_INDEXES:
        con.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")


def _refresh_check_message(counts: dict) -> str:
    if counts["changed_files"] == 0:
        return f"gate index up to date ({counts['files']} report copies scanned)"
    return (
        f"check: {counts['changed_files']} of {counts['files']} report copies drifted "
        f"({counts['changed_bytes']} new bytes, {counts['new_files']} new file(s)) "
        "not yet indexed — APPLY=1 (make gate-fresh) or `gate_query refresh` to index"
    )


def cmd_refresh(con, args) -> str:
    if args.check:
        defects = _index_schema_defects(con)
        counts = refresh(con, full=args.full, check=True)
        if not defects:
            return _refresh_check_message(counts)
        return (
            "INDEX SCHEMA DEFECTS — run `gate_query refresh --full` to heal in "
            "place (keyed runs preserved; NULL-keyed runs re-indexed):\n"
            + "".join(f"- {d}\n" for d in defects)
            + _refresh_check_message(counts)
        )
    defects = _index_schema_defects(con)
    if defects and not args.full:
        return (
            "refusing to index into the constraint-less schema — every new run "
            "would land with a NULL run_id and stay invisible to run_id-keyed "
            "verbs. Run `gate_query refresh --full` to heal in place. Defects: "
            + "; ".join(defects)
        )
    heal_note = ""
    if defects:
        h = _heal_index_schema(con)
        heal_note = (
            f"healed: report tables rebuilt with PRIMARY KEY + defaults; preserved "
            f"{h['preserved_runs']} keyed runs (ids intact, sequence restarts at "
            f"{h['sequence_start']}); dropped {h['dropped_runs']} NULL-keyed runs for "
            f"re-indexing (parse_state rewound for {len(h['rewound_files'])} file(s)); "
            f"backup {h['backup']}\n"
        )
        counts = refresh(con)  # incremental: only the rewound files re-read
    else:
        counts = refresh(con, full=args.full)
    rotated = auto_rotate(con)
    warning = (
        ""
        if not counts.get("zero_block_files")
        else (
            "\nWARNING: zero parseable blocks over newly-read bytes (writer drifted off "
            f"the shared grammar): {', '.join(counts['zero_block_files'])}"
        )
    )
    return (
        (
            heal_note + f"indexed: {counts['files']} files, {counts['runs']} new runs, "
            f"{counts['skipped_pending']} pending tails, {counts['parse_errors']} parse errors"
        )
        + warning
        + ("\n" + "\n".join(rotated) if rotated else "")
    )


# ------------------------------------------------------------ auto-rotation
# S9 (sql_read_path_followups_2026_12_12). The manual `rotate` policy is
# 8 MB; this ceiling only catches runaway growth — outputs/
# database_integrity_report.md reached 73,621,471 bytes / 115 runs, and
# every gate_query call paid ~1.2 s to parse it. Fired ONLY by an APPLY
# refresh (make gate-fresh), never by a query or a --check.
AUTO_ROTATE_MB = 32.0
AUTO_KEEP_RUNS = 30


def _auto_rotate_mb() -> float:
    raw = os.environ.get("GATE_QUERY_AUTO_ROTATE_MB")
    try:
        return float(raw) if raw else AUTO_ROTATE_MB
    except ValueError:
        return AUTO_ROTATE_MB


def _gate_lane_alive(root: Path) -> str | None:
    """A live gate lane's heartbeat, or None. Rotation rewrites report
    files in place; a lane mid-append would lose its tail. pid-liveness
    keeps a crashed lane's stale heartbeat from blocking forever."""
    seen: set[Path] = set()
    for base in (root / "outputs", root.parent / "outputs"):
        if not base.is_dir():
            continue
        for beat in base.rglob(".gate_active"):
            if beat in seen:
                continue
            seen.add(beat)
            try:
                raw = json.loads(beat.read_text())
                pid = int(raw["pid"])
                os.kill(pid, 0)
            except PermissionError:
                pass  # another user's lane: alive
            except OSError, ValueError, KeyError, TypeError:
                continue
            return f"gate lane {raw.get('lane', '?')} active (pid {pid})"
    return None


def auto_rotate(con, *, root: Path | None = None) -> list[str]:
    """Rotate reports past the runaway ceiling through the existing rotate
    path (`_rotation_plan` + `_apply_rotation`: archive + truncate +
    rebase, so the incremental index follows). Returns output lines for the
    refresh message — empty when nothing is due. Disabled by
    GATE_QUERY_NO_AUTO_ROTATE=1; skipped while a gate lane is alive."""
    if os.environ.get("GATE_QUERY_NO_AUTO_ROTATE"):
        return []
    root = root or ROOT
    lane = _gate_lane_alive(root)
    if lane is not None:
        return [f"auto-rotate skipped: {lane} (run `gate_query rotate --apply` when quiet)"]
    mb = _auto_rotate_mb()
    policy = argparse.Namespace(keep_runs=AUTO_KEEP_RUNS, max_mb=mb, apply=True)
    plan = _rotation_plan(con, policy)
    if not plan:
        return []
    out = _apply_rotation(con, policy, plan)
    return [
        f"AUTO-ROTATED: report(s) past the {mb:g} MB ceiling, last "
        f"{AUTO_KEEP_RUNS} runs kept live (`gate_query rotate` lists the archives):"
    ] + out


# ---------------------------------------------------------------- main


def _nonneg_int(text: str) -> int:
    """--last / --limit: a negative value reaches `LIMIT ?` and dies in the binder."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {text!r}")
    return value


def _build_parser() -> argparse.ArgumentParser:  # noqa: C901
    ap = argparse.ArgumentParser(
        prog="gate_query",
        description=__doc__.split("\n")[0],
        epilog="Gates indexed: qa | advisory | integration | maint | perf "
        "(integrity/verify pending S4). --gate defaults to qa — the "
        "gate prompts run — pass --gate all for the newest run "
        "across gates.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (
        ("latest", "digest of the newest run"),
        ("recent", "last N runs of a gate, PASS/FAIL each (--tests for node ids)"),
        ("failures", "failed legs/tests of the newest (or given) run"),
        (
            "tests",
            "per-test rows for a run (--group-by file|class|worker for aggregates), "
            "or historical node/marker/slowest queries",
        ),
        ("compare", "compare two indexed runs"),
        ("clusters", "group recurring normalized test failures"),
        ("artifacts", "read-only generic gate artifact records"),
        ("timing", "leg timing history vs budget"),
        ("grep", "keyword over indexed failure text"),
        ("output", "print a leg's retained full stdout (--leg; no rerun)"),
        ("rotate", "archive old runs to outputs/archives (zstd)"),
        ("refresh", "force re-index"),
    ):
        sp = sub.add_parser(name, help=help_)
        if name in ("latest", "failures"):
            sp.add_argument(
                "-wt",
                "--wt",
                default="",
                metavar="NAME",
                help="worktree name (default main; -wt NAME and --wt NAME both work)",
            )
            sp.add_argument(
                "--gate",
                default="qa",
                help="gate filter (default: qa; one of qa|advisory|integration|maint|perf, or 'all')",
            )
            sp.add_argument("--run", type=int, default=None, help="explicit run id")
            sp.add_argument("--json", action="store_true")
        if name == "failures":
            sp.add_argument("--full", action="store_true", help="append full block tail")
            sp.add_argument("--brief", action="store_true", help="node ids only")
            sp.add_argument("--limit", type=int, default=20)
            sp.add_argument("--any-run", action="store_true", help="don't require failures")
            sp.add_argument(
                "--recent",
                type=int,
                default=None,
                metavar="N",
                help="cross-run view: one line per failed run among the last N runs",
            )
        if name == "recent":
            sp.add_argument(
                "-wt",
                "--wt",
                default="",
                metavar="NAME",
                help="worktree name (default main)",
            )
            sp.add_argument("--gate", default="qa", help="gate filter (default: qa; or 'all')")
            sp.add_argument(
                "--last",
                type=_nonneg_int,
                default=10,
                help="how many runs to list (default: 10)",
            )
            sp.add_argument(
                "--tests",
                action="store_true",
                help="list failed test node ids under each failed run",
            )
        if name == "compare":
            sp.add_argument("run_a", type=int)
            sp.add_argument("run_b", type=int)
            sp.add_argument("--gate", default=None, help="require both runs to use this gate")
            sp.add_argument("--json", action="store_true")
        if name == "clusters":
            sp.add_argument("--fingerprint", default=None, help="restrict to one fingerprint")
            sp.add_argument(
                "--last", type=_nonneg_int, default=0, help="inspect only the last N runs"
            )
            sp.add_argument("--json", action="store_true")
        if name == "artifacts":
            sp.add_argument("--run", type=int, default=None, help="restrict to one run")
            sp.add_argument("--kind", default=None, help="filter by artifact kind")
            sp.add_argument("--status", default=None, choices=("pass", "fail", "warn", "info"))
            sp.add_argument("--gate", default=None, help="optional gate filter")
            sp.add_argument("-wt", "--wt", default="", metavar="NAME", help="worktree filter")
            sp.add_argument("--last", type=_nonneg_int, default=50, help="maximum records")
            sp.add_argument("--json", action="store_true")
        if name == "tests":
            sp.add_argument("--run", type=int, default=None, help="show one run")
            sp.add_argument(
                "--group-by",
                default=None,
                choices=tuple(_GROUP_KEYS),
                help="aggregate serial seconds per file, class or worker "
                "(one run with --run, else the most recent --last runs)",
            )
            sp.add_argument(
                "--limit",
                type=int,
                default=50,
                help="rows or groups to show for --run / --group-by (0 = all)",
            )
            sp.add_argument("--node", help="show history for one node ID")
            sp.add_argument("--marker", help="show history for one pytest marker")
            sp.add_argument("--slowest", action="store_true", help="rank serial testcase seconds")
            sp.add_argument(
                "--last", type=_nonneg_int, default=10, help="history rows or runs to inspect"
            )
            sp.add_argument("--gate", default=None, help="optional gate filter")
            sp.add_argument("-wt", "--wt", default="", metavar="NAME", help="worktree filter")
            sp.add_argument("--outcome", default="all")
            sp.add_argument("--json", action="store_true")
        if name == "timing":
            sp.add_argument("--leg", required=True)
            sp.add_argument("--last", type=_nonneg_int, default=20)
            sp.add_argument("--pass-only", action="store_true", help="exclude failed/skipped runs")
            sp.add_argument(
                "--critical-path",
                action="store_true",
                help="show slowest indexed testcase candidates",
            )
        if name == "grep":
            sp.add_argument("substr")
            sp.add_argument("--limit", type=int, default=25)
        if name == "output":
            sp.add_argument(
                "-wt",
                "--wt",
                default="",
                metavar="NAME",
                help="worktree name (default main; -wt NAME and --wt NAME both work)",
            )
            sp.add_argument("--run", type=int, default=None, help="explicit run id")
            sp.add_argument("--gate", default="qa", help="gate filter (default: qa; or 'all')")
            sp.add_argument("--leg", default=None, help="step label (omit to list retained legs)")
            sp.add_argument(
                "--grep",
                default=None,
                help="print only lines matching this substring (case-insensitive)",
            )
            sp.add_argument(
                "--tail",
                type=int,
                default=200,
                help="lines to show from the end (default: 200; 0 = all)",
            )
        if name == "rotate":
            sp.add_argument("--apply", action="store_true", help="execute (default: dry-run plan)")
            sp.add_argument(
                "--keep-runs",
                type=int,
                default=30,
                help="runs kept live per report (default: 30)",
            )
            sp.add_argument(
                "--max-mb",
                type=float,
                default=8.0,
                help="rotate only when the report exceeds this size (default: 8 MB)",
            )
        if name == "refresh":
            sp.add_argument("--full", action="store_true")
            sp.add_argument(
                "--check",
                action="store_true",
                help="report drift without indexing (exit 1 when behind; make gate-fresh default)",
            )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    con = connect()
    try:
        if args.cmd != "refresh":
            defects = _index_schema_defects(con)
            if defects:
                # Auto-refresh would land every new run with a NULL run_id
                # (the store path keys rows via RETURNING run_id against a
                # schema whose default is gone). Pause ingestion until the
                # index is healed; query verbs stay usable read-only, but
                # their answers can be stale.
                print(
                    "WARNING: gate index schema lost its constraints (inserts would "
                    "land with NULL run_ids) — auto-refresh skipped; run "
                    "`gate_query refresh --full` to heal in place.",
                    file=sys.stderr,
                )
            else:
                counts = refresh(con)
                if counts.get("zero_block_files"):
                    print(
                        "WARNING: report file(s) yielded zero parseable blocks over newly-read "
                        f"bytes — writer drifted off the shared grammar: "
                        f"{', '.join(counts['zero_block_files'])}",
                        file=sys.stderr,
                    )
                if counts["skipped_pending"]:
                    print(
                        "WARNING: gate report has an incomplete trailing run; it is not indexed yet. "
                        "Retry after the gate finishes.",
                        file=sys.stderr,
                    )
                if counts["parse_errors"]:
                    print(
                        f"WARNING: gate report parser rejected {counts['parse_errors']} block(s).",
                        file=sys.stderr,
                    )
        fn = {
            "latest": cmd_latest,
            "recent": cmd_recent,
            "failures": cmd_failures,
            "tests": cmd_tests,
            "compare": cmd_compare,
            "clusters": cmd_clusters,
            "artifacts": cmd_artifacts,
            "timing": cmd_timing,
            "grep": cmd_grep,
            "output": cmd_output,
            "rotate": cmd_rotate,
            "refresh": cmd_refresh,
        }[args.cmd]
        if args.cmd == "refresh" and args.check:
            # Check mode: report drift only (no auto-refresh, no writes);
            # exit 1 when the index is behind — the search-fresh convention.
            counts = refresh(con, full=args.full, check=True)
            defects = _index_schema_defects(con)
            if defects:
                print(
                    "INDEX SCHEMA DEFECTS — run `gate_query refresh --full` to heal "
                    "in place (keyed runs preserved; NULL-keyed runs re-indexed):",
                    file=sys.stderr,
                )
                for d in defects:
                    print(f"- {d}", file=sys.stderr)
            print(_refresh_check_message(counts))
            return 1 if (counts["changed_files"] or defects) else 0
        print(fn(con, args))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
