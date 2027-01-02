#!/usr/bin/env python3
"""Rebuild the local run/experiment memory sidecar and paper links.

Inputs (all local):
  * harvested conversation parquet files under ``memory/data/harness``
  * ``outputs/gate_runs.duckdb`` (gate run summaries)
  * ``memory/papers.duckdb`` (optional, for resolving paper references)

Derived tables live in ``memory/run_memory.duckdb``:
  * ``convo_paper_refs`` — paper identifiers mentioned in user/assistant text
  * ``runs`` — local run/experiment records (conversation tool calls + gate runs)
  * ``run_metrics`` / ``run_events`` — numeric metrics and evidence excerpts

This script NEVER executes commands and NEVER fetches from the network.

Usage:
    python3 helpers/maintenance/rebuild_run_memory.py --check
    python3 helpers/maintenance/rebuild_run_memory.py
"""

from __future__ import annotations

import glob
import hashlib
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import duckdb  # noqa: E402

from helpers.maintenance import rebuild_common as rbc  # noqa: E402
from helpers.maintenance.rebuild_paper_search import (  # noqa: E402
    PAPER_DB,
    connect_paper_db,
)

RUN_MEMORY_DB = _REPO_ROOT / "memory" / "run_memory.duckdb"
RUN_MEMORY_DUCKDB_DB = RUN_MEMORY_DB
CORPUS_DIR_GLOB = "memory/data/harness/*/conversations/*.parquet"
GATE_RUNS_DB = _REPO_ROOT / "outputs" / "gate_runs.duckdb"
PAPER_ARCHIVE_DIR = _REPO_ROOT / "memory" / "data" / "literature"
# Bump when extraction rules or the normalized row shape change, so --check
# notices a code-only change without waiting for the corpus mtime to move.
# v2: gate-run freshness no longer follows gate_runs.duckdb's file mtime,
# which maintenance timing (maint_runs/maint_phases) rewrites on every CLI.
EXTRACTOR_VERSION = 2

_WS = re.compile(r"\s+")

# Paper identifier patterns.  Deliberately conservative and deterministic.
_ARXIV_PATTERNS = (
    re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5})(?:v\d+)?\b", re.IGNORECASE),
    re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE),
)
_DOI_PATTERN = re.compile(r"\b(10\.\d{4,9}/[^\s<>\"'\]\[()]+)", re.IGNORECASE)
_PMID_PATTERNS = (
    re.compile(r"\bPMID:\s*(\d{4,9})\b", re.IGNORECASE),
    re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{4,9})", re.IGNORECASE),
)

_EXIT_PATTERNS = (
    re.compile(r"(?:^|\b)exit\s+code\s*[:=]?\s*(-?\d+)", re.IGNORECASE),
    re.compile(r"(?:^|\b)exit(?:ed)?\s+with\s+(?:code|status)\s*[:=]?\s*(-?\d+)", re.IGNORECASE),
    re.compile(r"(?:^|\b)exit\s+status\s*[:=]?\s*(-?\d+)", re.IGNORECASE),
    re.compile(
        r"(?:^|\b)process\s+exited\s+with\s+(?:code|status)\s*[:=]?\s*(-?\d+)", re.IGNORECASE
    ),
)

CONVO_PAPER_REFS_DDL = """
CREATE TABLE IF NOT EXISTS convo_paper_refs (
  harness VARCHAR,
  part_id VARCHAR,
  session_id VARCHAR,
  message_id VARCHAR,
  ts TIMESTAMP,
  role VARCHAR,
  ref_kind VARCHAR,
  ref_id VARCHAR,
  work_id VARCHAR,
  snippet VARCHAR,
  status VARCHAR,
  PRIMARY KEY (harness, part_id, ref_kind, ref_id)
);
"""

RUNS_DDL = """
CREATE TABLE IF NOT EXISTS runs (
  run_id VARCHAR PRIMARY KEY,
  kind VARCHAR,
  command VARCHAR,
  cwd VARCHAR,
  started_at TIMESTAMP,
  ended_at TIMESTAMP,
  exit_code INTEGER,
  status VARCHAR,
  harness VARCHAR,
  session_id VARCHAR,
  part_id VARCHAR,
  message_ref VARCHAR,
  commit_sha VARCHAR,
  outcome_summary VARCHAR,
  artifact_paths_json VARCHAR,
  metrics_json VARCHAR,
  content_hash VARCHAR
);
"""

RUN_METRICS_DDL = """
CREATE TABLE IF NOT EXISTS run_metrics (
  run_id VARCHAR,
  name VARCHAR,
  value DOUBLE,
  unit VARCHAR
);
"""

RUN_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS run_events (
  run_id VARCHAR,
  event_no INTEGER,
  kind VARCHAR,
  text VARCHAR
);
"""

RUN_INFO_DDL = """
CREATE TABLE IF NOT EXISTS run_info (key VARCHAR PRIMARY KEY, value VARCHAR);
"""

_ALL_DDL = (CONVO_PAPER_REFS_DDL, RUNS_DDL, RUN_METRICS_DDL, RUN_EVENTS_DDL, RUN_INFO_DDL)


def connect_run_memory_db(db_path: Path | str | None = None, *, read_only: bool = False):
    from helpers.core.duckdb_shared import memory_cap_config
    from helpers.misc.duckdb_lock import _EXTENDED_RETRY_DELAYS_S, connect_with_lock_retry

    path = Path(db_path) if db_path is not None else RUN_MEMORY_DB
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    return connect_with_lock_retry(
        lambda: duckdb.connect(str(path), read_only=read_only, **memory_cap_config()),
        delays=_EXTENDED_RETRY_DELAYS_S,
    )


def _corpus_files() -> list[Path]:
    pattern = CORPUS_DIR_GLOB
    full = pattern if Path(pattern).is_absolute() else str(_REPO_ROOT / pattern)
    return sorted(Path(p) for p in glob.glob(full))


def _archive_files() -> list[Path]:
    if not PAPER_ARCHIVE_DIR.is_dir():
        return []
    return sorted(p for p in PAPER_ARCHIVE_DIR.rglob("*.json") if "files" not in p.parts)


def _source_signature() -> str:
    h = hashlib.sha256()
    h.update(f"extractor:v{EXTRACTOR_VERSION}\n".encode())
    paths = [*_corpus_files(), *_archive_files()]
    for p in sorted(set(paths)):
        try:
            st = p.stat()
        except OSError:
            continue
        h.update(f"{p}|{st.st_size}|{st.st_mtime_ns}\n".encode())

    # Gate-run summaries are read from outputs/gate_runs.duckdb, but that DB
    # is also the maint_timing ledger: every timed maintenance CLI appends to
    # maint_runs/maint_phases and rewrites the file mtime even when the gate
    # runs themselves are unchanged. Hash the gate-run rows' content instead
    # of the file mtime so a maintenance check cannot invalidate itself.
    gate = Path(GATE_RUNS_DB)
    if gate.exists():
        try:
            from helpers.core.duckdb_shared import memory_cap_config

            con = duckdb.connect(str(gate), read_only=True, **memory_cap_config())
            try:
                tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
                if "runs" in tables:
                    rows = con.execute(
                        "SELECT run_id, src_rel, wt, gate, started_at, generated_at, "
                        "elapsed_s, exit_code, commit_sha, summary, complete "
                        "FROM runs ORDER BY run_id"
                    ).fetchall()
                    h.update(f"gate_runs={len(rows)}\n".encode())
                    for row in rows:
                        h.update(repr(row).encode() + b"\\n")
                else:
                    st = gate.stat()
                    h.update(f"{gate}|{st.st_size}|{st.st_mtime_ns}\n".encode())
            finally:
                con.close()
        except Exception:  # noqa: S110  # best-effort signature; fall back to file stat
            try:
                st = gate.stat()
                h.update(f"{gate}|{st.st_size}|{st.st_mtime_ns}\n".encode())
            except OSError:
                pass
    return h.hexdigest()


def _harness_from_filename(filename: str) -> str:
    parts = Path(filename).parts
    return parts[parts.index("conversations") - 1] if "conversations" in parts else "unknown"


def _snippet(text: str, start: int, end: int, pad: int = 80) -> str:
    lo = max(0, start - pad)
    hi = min(len(text), end + pad)
    return _WS.sub(" ", text[lo:hi]).strip()[:240]


def extract_paper_refs(text: str) -> list[tuple[str, str, str]]:
    """Return unique (ref_kind, ref_id, snippet) mentions in text."""
    if not text:
        return []
    low = text.lower()
    if not any(k in low for k in ("arxiv", "doi", "pmid", "pubmed")) and not re.search(
        r"10\.\d{4,9}/", low
    ):
        return []
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for pat in _ARXIV_PATTERNS:
        for m in pat.finditer(text):
            ref_id = m.group(1).lower()
            found.setdefault(("arxiv", ref_id), (ref_id, _snippet(text, m.start(), m.end())))
    for m in _DOI_PATTERN.finditer(text):
        ref_id = m.group(1).rstrip(".,;:)]}*").lower()
        if len(ref_id) > 4:
            found.setdefault(("doi", ref_id), (ref_id, _snippet(text, m.start(), m.end())))
    for pat in _PMID_PATTERNS:
        for m in pat.finditer(text):
            ref_id = m.group(1)
            found.setdefault(("pmid", ref_id), (ref_id, _snippet(text, m.start(), m.end())))
    return [(kind, rid, snip) for (kind, rid), (_rid, snip) in sorted(found.items())]


def extract_exit_code(text: str | None) -> int | None:
    """Last explicit exit code in text, or None (never inferred)."""
    if not text:
        return None
    last: int | None = None
    last_pos = -1
    for pat in _EXIT_PATTERNS:
        for m in pat.finditer(text):
            if m.start() >= last_pos:
                last_pos = m.start()
                last = int(m.group(1))
    return last


def _load_meta(meta_raw) -> dict:
    if not meta_raw:
        return {}
    try:
        meta = json.loads(meta_raw) if isinstance(meta_raw, str) else meta_raw
    except ValueError, TypeError:
        return {}
    return meta if isinstance(meta, dict) else {}


_COMMAND_KEY_RE = re.compile(
    r"""['"](?:command|cmd)['"]\s*:\s*('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
)


def _parse_input(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        val = json.loads(raw)
        if isinstance(val, dict):
            return val
    except ValueError:
        pass
    # Python-repr dicts (opencode stores them with single quotes) are
    # handled by the command regex in _command_from_raw; never literal_eval
    # arbitrary embedded code here (slow + SyntaxWarning noise).
    return {}


def _decode_literal(lit: str) -> str:
    """Decode a quoted string literal without evaluating arbitrary code."""
    if lit.startswith('"'):
        try:
            return str(json.loads(lit))
        except ValueError:
            pass
    body = lit[1:-1] if len(lit) >= 2 else lit
    return body.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _commands_from_code(code: str) -> str:
    pat = re.compile(r"tools\.bash\(\{\s*command:\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')")
    cmds: list[str] = []
    for m in pat.finditer(code or ""):
        val = _decode_literal(m.group(1))
        if val:
            cmds.append(val)
    return "\n".join(cmds)


def _command_from_raw(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    m = _COMMAND_KEY_RE.search(raw)
    if not m:
        return None
    val = _decode_literal(m.group(1)).strip()
    return val or None


def extract_command(meta: dict) -> str | None:
    """Command string from a tool-call meta dict, or None."""
    raw_input = meta.get("input")
    payload = _parse_input(raw_input)
    for key in ("command", "cmd"):
        val = payload.get(key) or meta.get(key)
        if isinstance(val, list):
            val = " ".join(str(x) for x in val)
        if isinstance(val, str) and val.strip():
            return val.strip()
    if isinstance(payload.get("code"), str) and payload["code"].strip():
        cmds = _commands_from_code(payload["code"])
        if cmds:
            return cmds
    return _command_from_raw(raw_input)


def _status_from(exit_code: int | None, meta_status: str | None) -> str:
    if exit_code is not None:
        return "success" if exit_code == 0 else "fail"
    status = (meta_status or "").strip().lower()
    if status in ("error", "failed", "fail"):
        return "fail"
    return "unknown"


def _paper_alias_map(paper_db: Path | None = None) -> dict[tuple[str, str], str]:
    path = Path(paper_db) if paper_db is not None else Path(PAPER_DB)
    if not path.exists():
        return {}
    try:
        con = connect_paper_db(path, read_only=True)
    except Exception:  # noqa: S110
        return {}
    try:
        rows = con.execute("SELECT source, source_id, work_id FROM paper_ids").fetchall()
    except Exception:  # noqa: S110
        return {}
    finally:
        con.close()
    return {(str(s), str(i).lower()): str(w) for s, i, w in rows}


def _run_id(prefix: str, *parts: object) -> tuple[str, str]:
    raw = "|".join(str(p or "") for p in parts)
    digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()
    return f"{prefix}:{digest[:20]}", digest


def _outcome_summary(text: str, fallback: str = "") -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and ln.strip() != "---"]
    if not lines:
        return fallback[:240]
    exit_lines = [ln for ln in lines if re.search(r"exit\s*(code|status)", ln, re.IGNORECASE)]
    pick = exit_lines[-1] if exit_lines else lines[-1]
    return pick[:240]


def _read_gate_runs() -> tuple[list[tuple], list[tuple]]:
    """Read gate run summaries from outputs/gate_runs.duckdb."""
    gate_db = Path(GATE_RUNS_DB)
    if not gate_db.exists():
        return [], []
    from helpers.core.duckdb_shared import memory_cap_config

    try:
        con = duckdb.connect(str(gate_db), read_only=True, **memory_cap_config())
    except Exception:  # noqa: S110
        return [], []
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "runs" not in tables:
            return [], []
        rows = con.execute(
            "SELECT run_id, src_rel, wt, gate, started_at, generated_at, elapsed_s, "
            "exit_code, commit_sha, summary, complete FROM runs"
        ).fetchall()
    except Exception:  # noqa: S110
        return [], []
    finally:
        con.close()

    run_rows: list[tuple] = []
    event_rows: list[tuple] = []
    for (
        run_no,
        src_rel,
        _wt,
        gate,
        started_at,
        generated_at,
        elapsed_s,
        exit_code,
        commit_sha,
        summary,
        complete,
    ) in rows:
        rid, digest = _run_id("gate", run_no, src_rel, gate)
        status = _status_from(exit_code, None)
        kind = f"gate:{gate or 'run'}"
        src = str(src_rel or "")
        artifact = src if src.startswith("outputs/") else f"outputs/{src}"
        summary_text = _WS.sub(" ", str(summary or "")).strip()
        if not summary_text:
            summary_text = f"{gate} run {run_no} exit {exit_code} ({elapsed_s}s)"
        metrics = json.dumps(
            {"elapsed_s": elapsed_s, "exit_code": exit_code, "complete": bool(complete)},
            sort_keys=True,
        )
        run_rows.append(
            (
                rid,
                kind,
                f"gate {gate or ''} {src_rel or ''}".strip(),
                str(_REPO_ROOT),
                started_at,
                generated_at,
                int(exit_code) if exit_code is not None else None,
                status,
                "gate_runs",
                None,
                f"gate_runs:{run_no}",
                None,
                commit_sha,
                summary_text[:400],
                json.dumps([artifact]),
                metrics,
                digest,
            )
        )
        event_rows.append((rid, 0, "gate_summary", summary_text[:1000]))
    return run_rows, event_rows


def rebuild(  # noqa: C901  # multi-lane rebuild dispatcher; measured 22 > 10 pre-existing
    db_path: Path | str | None = None,
    *,
    write: bool = True,
    incremental: bool = False,
) -> dict:
    """Check or rebuild memory/run_memory.duckdb from local inputs."""
    path = Path(db_path) if db_path is not None else RUN_MEMORY_DB
    sig = _source_signature()
    if not write:
        if not path.exists():
            return {
                "index_stale": bool(_corpus_files() or _archive_files()),
                "paper_refs": 0,
                "runs": 0,
                "gate_runs": 0,
            }
        con = connect_run_memory_db(path, read_only=True)
        try:
            ready = run_memory_ready(con)
            stored = None
            if ready:
                row = con.execute("SELECT value FROM run_info WHERE key = 'source_sig'").fetchone()
                stored = row[0] if row else None
                counts = con.execute(
                    "SELECT (SELECT COUNT(*) FROM convo_paper_refs), "
                    "(SELECT COUNT(*) FROM runs), "
                    "(SELECT COUNT(*) FROM runs WHERE harness = 'gate_runs')"
                ).fetchone()
            else:
                counts = (0, 0, 0)
            return {
                "index_stale": (not ready) or stored != sig,
                "paper_refs": counts[0],
                "runs": counts[1],
                "gate_runs": counts[2],
            }
        finally:
            con.close()

    from helpers.misc.duckdb_lock import io_lock

    corpus_files = _corpus_files()
    aliases = _paper_alias_map()
    ref_rows: list[tuple] = []
    run_rows: list[tuple] = []
    event_rows: list[tuple] = []

    if corpus_files:
        from helpers.core.duckdb_shared import memory_cap_config

        con = duckdb.connect(**memory_cap_config())
        try:
            glob_pattern = str(_REPO_ROOT / CORPUS_DIR_GLOB)
            if Path(CORPUS_DIR_GLOB).is_absolute():
                glob_pattern = CORPUS_DIR_GLOB
            cur = con.execute(
                "SELECT filename, part_id, message_id, session_id, ts, role, part_type, text, meta "
                "FROM read_parquet(?, filename=true)",
                [glob_pattern],
            )
            while True:
                batch = cur.fetchmany(2000)
                if not batch:
                    break
                for (
                    filename,
                    part_id,
                    message_id,
                    session_id,
                    ts,
                    role,
                    part_type,
                    text,
                    meta_raw,
                ) in batch:
                    harness = _harness_from_filename(str(filename))
                    text_s = text or ""
                    role_s = role or ""
                    ptype_s = part_type or ""
                    if (
                        text_s
                        and role_s in ("user", "assistant")
                        and ptype_s not in ("tool", "step-finish")
                        and not ptype_s.startswith("step-")
                    ):
                        for ref_kind, ref_id, snippet in extract_paper_refs(text_s):
                            work_id = aliases.get((ref_kind, ref_id.lower()))
                            ref_rows.append(
                                (
                                    harness,
                                    str(part_id or ""),
                                    str(session_id or ""),
                                    str(message_id or ""),
                                    ts,
                                    role_s,
                                    ref_kind,
                                    ref_id,
                                    work_id,
                                    snippet,
                                    "resolved" if work_id else "unresolved",
                                )
                            )
                    meta = _load_meta(meta_raw)
                    if not meta:
                        continue
                    command = extract_command(meta)
                    if not command:
                        continue
                    exit_code = extract_exit_code(text_s)
                    status = _status_from(exit_code, meta.get("status"))
                    rid, digest = _run_id("convo", harness, session_id, part_id, command)
                    tool = str(meta.get("tool") or "tool")
                    kind = f"tool:{tool}"
                    summary = _outcome_summary(
                        text_s, f"tool status: {meta.get('status') or 'unknown'}"
                    )
                    run_rows.append(
                        (
                            rid,
                            kind,
                            command,
                            None,
                            ts,
                            None,
                            exit_code,
                            status,
                            harness,
                            str(session_id or ""),
                            str(part_id or ""),
                            f"{filename}:{part_id}",
                            None,
                            summary,
                            json.dumps([]),
                            json.dumps({"tool": tool}),
                            digest,
                        )
                    )
                    if status != "success" and text_s:
                        event_rows.append((rid, 0, "output_excerpt", text_s[:1000]))
        finally:
            con.close()

    gate_rows, gate_events = _read_gate_runs()
    run_rows.extend(gate_rows)
    event_rows.extend(gate_events)

    # Deduplicate by primary key (later gate rows win, refs by key).
    dedup_runs: dict[str, tuple] = {row[0]: row for row in run_rows}
    dedup_events: dict[tuple[str, int], tuple] = {(row[0], row[1]): row for row in event_rows}
    dedup_refs: dict[tuple[str, str, str, str], tuple] = {
        (row[0], row[1], row[6], row[7]): row for row in ref_rows
    }

    with io_lock(path, exclusive=True):
        out = connect_run_memory_db(path)
        try:
            for ddl in _ALL_DDL:
                out.execute(ddl)
            for table in ("convo_paper_refs", "runs", "run_metrics", "run_events", "run_info"):
                out.execute(f"DELETE FROM {table}")  # noqa: S608  # table names are a module constant tuple, not user input
            if dedup_refs:
                app = out.appender("convo_paper_refs")
                for row in dedup_refs.values():
                    app.append_row(*row)
                app.flush()
            if dedup_runs:
                app = out.appender("runs")
                for row in dedup_runs.values():
                    app.append_row(*row)
                app.flush()
            if dedup_events:
                app = out.appender("run_events")
                for key in sorted(dedup_events):
                    app.append_row(*dedup_events[key])
                app.flush()
            out.executemany(
                "INSERT OR REPLACE INTO run_info VALUES (?, ?)",
                [
                    ("source_sig", sig),
                    ("built_at", datetime.now(UTC).isoformat(timespec="seconds")),
                    ("paper_refs", str(len(dedup_refs))),
                    ("runs", str(len(dedup_runs))),
                    ("gate_runs", str(len(gate_rows))),
                ],
            )
        finally:
            out.close()
    return {
        "index_stale": False,
        "paper_refs": len(dedup_refs),
        "runs": len(dedup_runs),
        "gate_runs": len(gate_rows),
    }


def paper_refs_for(
    paper_id: str, db_path: Path | str | None = None, limit: int = 200
) -> list[dict]:
    """Return convo_paper_refs rows matching a paper id/work id/kind:id."""
    path = Path(db_path) if db_path is not None else RUN_MEMORY_DB
    if not path.exists() or not (paper_id or "").strip():
        return []
    needle = paper_id.strip().lower()
    con = connect_run_memory_db(path, read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "convo_paper_refs" not in tables:
            return []
        rows = con.execute(
            "SELECT harness, part_id, session_id, message_id, ts, role, ref_kind, "
            "ref_id, work_id, snippet, status FROM convo_paper_refs "
            "WHERE LOWER(ref_id) = ? OR LOWER(coalesce(work_id, '')) = ? "
            "OR LOWER(ref_kind || ':' || ref_id) = ? "
            "ORDER BY ts DESC NULLS LAST LIMIT ?",
            [needle, needle, needle, max(1, int(limit))],
        ).fetchall()
    finally:
        con.close()
    keys = (
        "harness",
        "part_id",
        "session_id",
        "message_id",
        "ts",
        "role",
        "ref_kind",
        "ref_id",
        "work_id",
        "snippet",
        "status",
    )
    out = []
    for r in rows:
        d = dict(zip(keys, r, strict=False))
        if d.get("ts") is not None:
            d["ts"] = d["ts"].isoformat(sep=" ", timespec="seconds")
        out.append(d)
    return out


def run_memory_ready(conn) -> bool:
    try:
        conn.execute("SELECT COUNT(*) FROM runs").fetchone()
        return True
    except Exception:  # noqa: S110
        return False


def run_memory_stale(conn) -> bool:
    try:
        row = conn.execute("SELECT value FROM run_info WHERE key = 'source_sig'").fetchone()
    except Exception:  # noqa: S110
        return True
    return not row or row[0] != _source_signature()


def _summary_line(stats: dict) -> str:
    return (
        f"run_memory: {stats.get('runs', 0)} runs "
        f"({stats.get('gate_runs', 0)} gate) / {stats.get('paper_refs', 0)} paper refs"
    )


def _parse_since(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        from helpers.core.ranges import parse_range

        amount, unit = parse_range(raw)
        seconds = {
            "s": 1.0,
            "min": 60.0,
            "h": 3600.0,
            "d": 86400.0,
            "w": 604800.0,
            "mo": 2629800.0,
            "y": 31557600.0,
        }.get(unit)
        if seconds:
            return datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=amount * seconds)
    except Exception:  # noqa: S110
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


_RUN_SELECT = (
    "SELECT run_id, kind, command, cwd, started_at, ended_at, exit_code, status, "
    "harness, session_id, part_id, message_ref, commit_sha, outcome_summary, "
    "artifact_paths_json, metrics_json, content_hash FROM runs"
)


def _run_result(row: tuple) -> dict:
    keys = [
        "run_id",
        "kind",
        "command",
        "cwd",
        "started_at",
        "ended_at",
        "exit_code",
        "status",
        "harness",
        "session_id",
        "part_id",
        "message_ref",
        "commit_sha",
        "outcome_summary",
        "artifact_paths_json",
        "metrics_json",
        "content_hash",
    ]
    out = dict(zip(keys, row, strict=False))
    for k in ("started_at", "ended_at"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat(sep=" ", timespec="seconds")
    return out


def search_runs(
    db_path: Path | str | None = None,
    query: str = "",
    limit: int = 20,
    *,
    kind: str | None = None,
    status: str | None = None,
    since: str | None = None,
    session: str | None = None,
    command: str | None = None,
) -> list[dict]:
    path = Path(db_path) if db_path is not None else RUN_MEMORY_DB
    if not path.exists():
        return []
    con = connect_run_memory_db(path, read_only=True)
    try:
        where: list[str] = []
        params: list = []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if status:
            where.append("status = ?")
            params.append(status)
        if session:
            where.append("session_id = ?")
            params.append(session)
        if command:
            where.append("LOWER(command) LIKE ?")
            params.append(f"%{command.lower()}%")
        cutoff = _parse_since(since)
        if cutoff is not None:
            where.append("started_at >= ?")
            params.append(cutoff)
        for tok in [t for t in (query or "").split() if t.strip()]:
            where.append(
                "LOWER(coalesce(command, '') || ' ' || coalesce(outcome_summary, '') || "
                "' ' || coalesce(kind, '') || ' ' || coalesce(session_id, '') || "
                "' ' || coalesce(commit_sha, '')) LIKE ?"
            )
            params.append(f"%{tok.lower()}%")
        sql = _RUN_SELECT
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC NULLS LAST LIMIT ?"
        params.append(max(1, int(limit)))
        rows = con.execute(sql, params).fetchall()
        return [_run_result(r) for r in rows]
    finally:
        con.close()


def run_stats(db_path: Path | str | None = None) -> dict:
    path = Path(db_path) if db_path is not None else RUN_MEMORY_DB
    if not path.exists():
        return {"total": 0, "by_kind": [], "by_status": []}
    con = connect_run_memory_db(path, read_only=True)
    try:
        total = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        by_kind = con.execute(
            "SELECT kind, COUNT(*) FROM runs GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        by_status = con.execute(
            "SELECT status, COUNT(*) FROM runs GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        return {
            "total": total,
            "by_kind": [{"kind": k, "count": int(c)} for k, c in by_kind],
            "by_status": [{"status": k, "count": int(c)} for k, c in by_status],
        }
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    return rbc.run_rebuild_cli(
        argv,
        rbc.RebuildCliSpec(
            description="Rebuild/check memory/run_memory.duckdb (paper links + local runs).",
            default_db=str(RUN_MEMORY_DB),
            db_help="run_memory duckdb path (default: memory/run_memory.duckdb)",
            check_help="report freshness only; exits 1 when inputs drifted",
            incremental_help="accepted for the search-fresh CLI family (full reconcile is cheap)",
            rebuild_fn=rebuild,
            summary=_summary_line,
            migrated_msg="run_memory sidecar initialized.",
            full_help="ignored (full reconcile is always run)",
            stamp_table="run_info",
            handle_errors=True,
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
