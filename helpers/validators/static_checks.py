#!/usr/bin/env python3
"""Fast static checks for the FinData repo.

Runs in a few hundred ms on a laptop. Designed to be the FIRST gate in
`make qa` — catches low-effort regressions before the slower validators /
pytest / snapshot checks run.

Exits 0 on success, 1 if any check fails. Each failure is reported once,
with the offending file/line, so a single run surfaces every issue.

Checks (in order, cheapest first):
  1. Python syntax    — py_compile every .py under repo (excluding venv/git)
  2. JS syntax        — node --check every .js under static/ (skipped if no node)
  3. Merge markers + artifacts — stgit-stack-scoped conflict-marker scan
                        (applied patches' files; fallback: pruned repo walk)
  4. Helper shebangs  — every helpers/**/*.py starts with a #! line
  5. YAML parse       — every findata/**/*.md frontmatter parses as YAML
  6. Required files   — pytest.ini, pyproject.toml, Makefile exist

Usage:
    python3 helpers/validators/static_checks.py
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Sequence
import functools
import io
import os
import py_compile
import re
import subprocess
import sys
import tokenize
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# yaml / sqlite3 are optional in principle but always available in this
# project's env; import them up-front so the findata-specific checks below
# don't have to repeat the dance.
try:
    import sqlite3
except ImportError:  # pragma: no cover
    sqlite3 = None
try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

# Prefer the C-accelerated loader when available (5-10x faster than the
# pure-Python safe_load). The four findata checks parse 1102 YAML frontmatters
# per run; this was the dominant static_checks cost.
if yaml is not None:
    try:
        from yaml import CSafeLoader as _SafeLoader
    except ImportError:  # pragma: no cover - PyYAML without libyaml
        from yaml import SafeLoader as _SafeLoader

REPO_ROOT = Path(__file__).resolve().parents[2]

PY_SCAN_RUST_VAR = "PY_SCAN_RUST"


def _py_scan_lane() -> str:
    """``"off"`` / ``"auto"`` / ``"force"`` for the Rust Python-source scanner."""
    raw = os.environ.get(PY_SCAN_RUST_VAR, "").strip().lower()
    if raw in ("0", "off", "false", "no", "python"):
        return "off"
    if raw in ("", "auto"):
        return "auto"
    return "force"


def _py_scan_kernel():
    """`py_scan` module when installed, else None (or loud in force mode)."""
    mode = _py_scan_lane()
    if mode == "off":
        return None
    try:
        import py_scan
    except ImportError:
        if mode == "force":
            raise RuntimeError(f"{PY_SCAN_RUST_VAR} is set but py_scan is not installed") from None
        return None
    return py_scan


# Patterns of files/dirs to skip when walking.
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", "bench_data"}
# bench_data: durable session-archaeology scratch (gitignored banks/scorers);
# historical probe scripts there are not repo code and must not gate checks.
SKIP_SUFFIXES = {".pyc", ".pyo"}

# Files committed but should never be.
ARTIFACT_PATTERNS = re.compile(r"(__pycache__|\.pyc$|\.pyo$|\.DS_Store$|.*\.swp$|\.bak$)")

MERGE_MARKER_RE = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.MULTILINE)

# Cache/dependency dirs that must never be committed. Encountered ones are
# FLAGGED (advisory) and pruned from any walk — never recursed into.
STRAY_DIR_NAMES = {"__pycache__", "venv", ".venv", "node_modules", ".pytest_cache"}

# Binary suffixes a merge-marker scan can never match in. Guard for the
# FALLBACK walk only (the stgit stack scope touches source/doc files) —
# without it the walk reads+decodes ~83MB of gguf/duckdb/parquet per run
# (found 2026-08-21; the .gguf arrived with the local embedder).
_BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".pdf",
    ".zip",
    ".gz",
    ".db",
    ".pkl",
    ".gguf",
    ".duckdb",
    ".parquet",
    ".wal",
    ".so",
    ".node",
    ".ttf",
    ".woff",
    ".woff2",
    ".map",
}
# Dotfiles with no suffix — Path(".coverage").suffix is "", so these need a
# name check.
_BINARY_NAMES = {".coverage", ".DS_Store"}


# Dirty-gating (dirty_gated_corpus_validation, default-flipped 2026-09-21):
# module-global scope for the three corpus legs (Findata YAML, Frontmatter
# schema, OKF conformance). None = full run — reached only via --full or
# when no scope is available (git absent / schemas dirty: degrade to full,
# never to skip).
_DIRTY_SCOPE: set[Path] | None = None

# Dirty `.py` set for the code-scan legs (syntax, chokepoint,
# data_format). None = full run — engaged alongside _DIRTY_SCOPE by
# --dirty (default), cleared by --full.
_DIRTY_PY_SCOPE: set[Path] | None = None

# Dirty `.js` set for the JS syntax leg. None = full run. Same
# engage/clear rhythm as the py scope.
_DIRTY_JS_SCOPE: set[Path] | None = None

# Validation engine for the schema leg (fastjsonschema_split_track):
# False (default) = fast engine everywhere; True (--strict) = jsonschema
# with all violations. Verdicts agree; only message count differs.
_STRICT: bool = False

# Watched corpus roots for the dirty-gated legs. Dirty paths outside these
# never enter a leg's file set.
_WATCHED_PREFIXES = (
    "findata/",
    "doc/improvements/proposals/",
    "doc/improvements/archive/",
)
_SCHEMA_PREFIX = "doc/okf/"


def _parse_porcelain(out: str) -> set[str]:
    """Porcelain v1 lines → repo-relative paths (rename/copy: the NEW side)."""
    rels = set()
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:  # R/C entries: `old -> new`
            path = path.split(" -> ", 1)[1]
        path = path.strip().strip('"')
        if path:
            rels.add(path)
    return rels


def _porcelain_rels() -> set[str] | None:
    """Repo-relative paths from git status, or None when git is
    absent/failing (callers degrade to full, never to skip). Untracked
    files arrive via ``--untracked-files=all`` — no separate glob needed.
    """
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],  # noqa: S607  # PATH-resolved binary by design (same as node/python3 call sites)
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError, OSError, subprocess.SubprocessError:
        return None
    if proc.returncode != 0:
        return None
    return _parse_porcelain(proc.stdout)


def _scope_from_rels(rels: set[str], suffix: str, prefixes: tuple[str, ...] | None) -> set[Path]:
    """Repo-absolute existing files for one suffix (+ optional prefixes).

    Drops deletes (no file to validate), non-matching suffixes, paths
    outside the prefixes, and cache/venv parts.
    """
    scope = set()
    for r in rels:
        if not r.endswith(suffix):
            continue
        if prefixes is not None and not r.startswith(prefixes):
            continue
        if any(part in SKIP_DIRS for part in Path(r).parts):
            continue
        p = REPO_ROOT / r
        if p.is_file():
            scope.add(p.absolute())
    return scope


def get_dirty_scope() -> set[Path] | None:
    """Git-status dirty set as repo-absolute Paths, or None for a full run.

    Returns None — degrade to full, never to skip — when git is
    absent/failing, or when a schema file under ``doc/okf/`` is dirty
    (changed schemas invalidate the assumptions a scoped run would rest
    on).
    """
    rels = _porcelain_rels()
    if rels is None:
        return None
    if any(r == "doc/okf" or r.startswith(_SCHEMA_PREFIX) for r in rels):
        return None
    return _scope_from_rels(rels, ".md", _WATCHED_PREFIXES)


def get_dirty_py_scope() -> set[Path] | None:
    """Dirty ``.py`` set for the code-scan legs (syntax, chokepoint,
    data_format), or None for a full run.

    Same porcelain source as the corpus scope, but no schema rule (a
    ``doc/okf`` change says nothing about Python files) — only git
    failure degrades to full. Repo-wide: each leg applies its own root
    filter (helpers/ + app.py for the scans, whole repo for syntax).

    S10 (range review): the scope is the dirty tree UNION the applied
    stgit patch surface — a defect committed inside an applied patch was
    permanently invisible on a clean worktree (the B3 noqa-in-literal
    crash lived in a committed patch while every dirty-gated run came
    back green). `_stack_files()` already had the surface. Set
    `STATIC_CHECKS_DIRTY_SCOPE=worktree` to escape the union for a
    one-off narrow run; a non-stgit checkout (no stack) behaves exactly
    as before.
    """
    rels = _porcelain_rels()
    if rels is None:
        return None
    scope = _scope_from_rels(rels, ".py", None)
    if os.environ.get("STATIC_CHECKS_DIRTY_SCOPE") != "worktree":
        stack = _stack_files()
        if stack:
            scope = (scope or set()) | {p for p in stack if p.suffix == ".py"}
    return scope


def get_dirty_js_scope() -> set[Path] | None:
    """Dirty ``.js`` set for the JS syntax leg, or None for a full run.

    Repo-wide like the py scope; the leg filters to static/ (its walk
    root). Only git failure degrades to full.
    """
    rels = _porcelain_rels()
    if rels is None:
        return None
    return _scope_from_rels(rels, ".js", None)


def _is_text_candidate(p: Path) -> bool:
    """True when a merge-marker scan should read this file's content."""
    return p.suffix.lower() not in _BINARY_SUFFIXES and p.name not in _BINARY_NAMES


def _stack_files() -> set[Path] | None:
    """Union of files touched by the APPLIED stgit patches.

    ``stg series --applied`` -> ``stg files <name>`` per patch (git-status
    style output). Returns None when stgit is unavailable or REPO_ROOT
    isn't a stack (plain checkouts, tests) — callers fall back to the
    filesystem walk. Unapplied patches are deliberately skipped: their
    content isn't in the working tree, and a push conflict leaves markers
    in applied-surface files where the next run catches them.
    """
    try:
        series = subprocess.run(  # noqa: S603  # list-form call; controlled stgit CLI
            ["stg", "series", "--applied"],  # noqa: S607  # PATH-resolved stgit by design
            capture_output=True,
            text=True,
            check=True,
            cwd=str(REPO_ROOT),
        ).stdout
    except OSError, subprocess.CalledProcessError:
        return None
    names: list[str] = []
    for line in series.splitlines():
        # Applied patches print as '+ name' (or '> name' for the top).
        if line[:1] in "+>":
            name = line[1:].strip()
            if name:
                names.append(name)
    files: set[Path] = set()
    for name in names:
        try:
            out = subprocess.run(  # noqa: S603  # list-form call; controlled stgit CLI
                ["stg", "files", name],  # noqa: S607  # PATH-resolved stgit by design
                capture_output=True,
                text=True,
                check=True,
                cwd=str(REPO_ROOT),
            ).stdout
        except OSError, subprocess.CalledProcessError:
            continue
        for line in out.splitlines():
            # 'XY <path>' (single-letter status is common: 'M file').
            _status, _sep, path_part = line.partition(" ")
            path_part = path_part.strip()
            if " -> " in path_part:  # rename: take the destination
                path_part = path_part.rsplit(" -> ", 1)[1]
            if path_part:
                files.add(REPO_ROOT / path_part)
    return files


def _walk(root: Path, suffix: str):
    """Yield files under `root` matching `suffix`, skipping venv/cache."""
    for p in root.rglob(f"*{suffix}"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        yield p


def _all_files():
    """Yield every file under repo, skipping venv/cache."""
    for p in REPO_ROOT.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.suffix in SKIP_SUFFIXES:
            continue
        yield p


# --------------------------------------------------------------------------- #
# Individual checks                                                            #
# --------------------------------------------------------------------------- #
def _scoped_py_files(scope: set[Path], *prefixes: str) -> list[Path]:
    """Scope members for one leg: live `.py` files under the prefixes.

    Scope-driven iteration (gate_latency_followups Slice C): no rglob,
    so clean trees pay zero enumeration. TOCTOU-safe (rechecks is_file);
    prefixes empty = repo-wide (syntax leg).
    """
    out = []
    for p in scope:
        if p.suffix != ".py" or not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if prefixes:
            try:
                rel = p.relative_to(REPO_ROOT).as_posix()
            except ValueError:
                continue
            if not rel.startswith(prefixes):
                continue
        out.append(p)
    return sorted(out)


def check_python_syntax(scope: set[Path] | None = None) -> list[str]:
    """py_compile every .py — surfaces syntax errors without running them.

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    files = _scoped_py_files(scope) if scope is not None else _walk(REPO_ROOT, ".py")
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "python_syntax_errors"):
        return kernel.python_syntax_errors([str(p) for p in files], str(REPO_ROOT))
    failures = []
    for p in files:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            failures.append(f"{p.relative_to(REPO_ROOT)}: {e}")
    return failures


def check_js_syntax(scope: set[Path] | None = None) -> list[str]:
    """node --check every .js under static/. Skipped if node isn't installed.

    A scope restricts to dirty files under static/ (dirty-gating); None
    falls back to the module-global _DIRTY_JS_SCOPE (itself None = full).
    An empty scope returns before the node probe — nothing to check.
    """
    if scope is None:
        scope = _DIRTY_JS_SCOPE
    if scope is not None:
        # Scope-driven iteration: no static/ walk on clean trees.
        js_files = sorted(
            p
            for p in scope
            if p.suffix == ".js" and p.is_file() and _under(p, REPO_ROOT / "static")
        )
    else:
        static = REPO_ROOT / "static"
        js_files = (
            [p for p in static.rglob("*.js") if not any(part in SKIP_DIRS for part in p.parts)]
            if static.is_dir()
            else []
        )
    if not js_files:
        return []
    if not _has_node():
        return []  # advisory skip; not a failure

    def _check_one(p: Path) -> str | None:
        rc = subprocess.run(  # noqa: S603  # list-form call; shell=False (default); args are constants/controlled paths
            ["node", "--check", str(p)],  # noqa: S607  # PATH-resolved interpreter/binary (python3/node/grep) by design
            capture_output=True,
            text=True,
        )
        if rc.returncode != 0:
            first = rc.stderr.strip().splitlines()[0] if rc.stderr else "unknown error"
            return f"{p.relative_to(REPO_ROOT)}: {first}"
        return None

    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=min(len(js_files), 8)) as pool:
        for result in pool.map(_check_one, js_files):
            if result:
                failures.append(result)
    return failures


def check_helper_shebangs(scope: set[Path] | None = None) -> list[str]:
    """Every helpers/**/*.py must start with a shebang line.

    Exceptions:
      - `__init__.py` files are package markers, not executables.
      - `_*`-prefixed modules are internal library modules (imported, never
        run directly) — e.g. ``helpers/graph/_edge_writer.py``. They don't
        take a shebang.

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    helpers = REPO_ROOT / "helpers"
    if not helpers.is_dir():
        return []
    failures = []
    if scope is not None:
        candidates = sorted(
            p for p in scope if p.suffix == ".py" and p.is_file() and _under(p, helpers)
        )
    else:
        candidates = [p for p in helpers.rglob("*.py")]
    for p in candidates:
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.name == "__init__.py":
            continue  # package marker, not an executable
        if p.name.startswith("_"):
            continue  # private library module, not an executable
        try:
            first_line = p.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except IndexError:
            failures.append(f"{p.relative_to(REPO_ROOT)}: empty file")
            continue
        if not first_line.startswith("#!"):
            failures.append(f"{p.relative_to(REPO_ROOT)}: missing shebang")
    return failures


def _scan_file_for_markers(p: Path, rel: str) -> tuple[list[str], list[str]]:
    """Scan one file for merge-conflict markers + stray artifact patterns.

    Returns (merge_failures, artifact_failures). Non-text files and unreadable
    paths are skipped best-effort. Stray-dir discovery is left to the caller so
    the stgit-stack and plain-checkout code paths can track them differently.
    """
    artifact_failures: list[str] = []
    merge_failures: list[str] = []
    if ARTIFACT_PATTERNS.search(rel):
        artifact_failures.append(rel)
    if not _is_text_candidate(p):
        return merge_failures, artifact_failures
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: S112  # best-effort; skip item on failure
        return merge_failures, artifact_failures
    if MERGE_MARKER_RE.search(text):
        merge_failures.append(f"{rel}: merge conflict markers")
    return merge_failures, artifact_failures


def check_merge_markers_and_artifacts() -> tuple[list[str], list[str]]:
    """Merge markers + stray artifacts, scoped to the APPLIED stgit stack.

    stgit surface (2026-08-21): markers enter through patches — a push or
    rebase conflict leaves <<<<<<< in the working tree and a hasty refresh
    folds it in — so the scan covers the union of files touched by applied
    patches (`_stack_files`). Every patch is checked while it lives in the
    stack; main is trusted by graduation (a marker in the merged base is a
    one-time manual `git grep '<<<<<<<'`, not a recurring gate cost).

    Fallback (no stgit / not a stack — plain checkouts, tests): walk the
    repo, pruning cache/dependency dirs (flagged as advisory, never
    recursed) and binary suffixes.

    Returns (merge_failures, advisories) — artifacts and stray dirs are
    advisory, matching the pre-existing contract.
    """
    merge_failures: list[str] = []
    artifact_failures: list[str] = []
    stray_dirs: set[str] = set()

    stack = _stack_files()
    if stack is not None:
        for p in sorted(stack):
            try:
                rel = p.relative_to(REPO_ROOT).as_posix()
            except ValueError:
                continue  # patch path outside the repo — nothing to scan
            stray_dirs.update(d for d in p.parts[:-1] if d in STRAY_DIR_NAMES)
            m, a = _scan_file_for_markers(p, rel)
            merge_failures.extend(m)
            artifact_failures.extend(a)
    else:
        for root, dirs, files in os.walk(REPO_ROOT):
            rel_root = Path(root).relative_to(REPO_ROOT)
            for d in list(dirs):
                if d in STRAY_DIR_NAMES or d == ".git":
                    if d in STRAY_DIR_NAMES:
                        stray_dirs.add((rel_root / d).as_posix())
                    dirs.remove(d)  # prune: never descend into caches/venvs
            for name in files:
                p = Path(root) / name
                rel = (rel_root / name).as_posix()
                m, a = _scan_file_for_markers(p, rel)
                merge_failures.extend(m)
                artifact_failures.extend(a)

    advisory = artifact_failures + sorted(stray_dirs)
    return merge_failures, advisory


def check_required_files() -> list[str]:
    """Repo must contain pytest.ini, pyproject.toml, Makefile."""
    required = ["pytest.ini", "pyproject.toml", "Makefile"]
    return [f for f in required if not (REPO_ROOT / f).exists()]


# --------------------------------------------------------------------------- #
# findata-specific checks (require SQLite + YAML parsing)                      #
# --------------------------------------------------------------------------- #
# Canonical 42-sector set. Generated from entities.sector_classification;
# the canonical tag form is sector/<lowercase_of_this_value>.
CANONICAL_SECTORS = {
    "Agriculture",
    "Automotive",
    "Aviation",
    "Banking",
    "Building_Materials",
    "Capital_Markets",
    "Chemicals",
    "Consumer",
    "Defense",
    "Diagnostics",
    "Diversified",
    "Education_Training",
    "Electronics",
    "EMS_Manufacturing",
    "Energy",
    "Engineering_Capital_Goods",
    "Fertilizer",
    "Financial_Services",
    "Fintech_Payments",
    "FMCG",
    "Healthcare",
    "Hospitals",
    "Housing_Finance",
    "Infrastructure",
    "Insurance",
    "International",
    "Logistics",
    "Media_Entertainment",
    "Metals",
    "Mining",
    "NBFC",
    "Packaging",
    "Pharma",
    "Railways",
    "Real_Estate",
    "Renewables",
    "Retail",
    "Semiconductors",
    "Technology",
    "Telecommunications",
    "Textiles",
    "Travel",
}
CANONICAL_SECTOR_TAGS = {f"sector/{s.lower()}" for s in CANONICAL_SECTORS}

# Canonical cross-sector theme set (D4). Themes CUT ACROSS the GICS hierarchy
# (China+1 spans Electronics + EMS + Pharma API + Textiles), so they are a
# separate orthogonal dimension, not a sector child. Each was chosen because
# keyword evidence showed real membership density across company notes (see
# the alias map in helpers/graph/derive_themes.py). The canonical tag form is
# investment_theme/<lowercase_of_this_value> (the existing namespace, synced
# via sync_tags). Curated, not extracted — mirrors the CANONICAL_SECTORS
# discipline so theme membership is high-precision, not free-text sprawl.
CANONICAL_THEMES = {
    "China_Plus_One",
    "PLI_Scheme",
    "Premiumization",
    "EV_Transition",
    "Data_Center_Infrastructure",
    "Renewable_Energy",
    "Make_In_India",
    "Defense_Indigenization",
    "Battery_Energy_Storage",
    "Electronic_Manufacturing_Services",
    "API_Manufacturing",
    "Beverage_Portfolio",
}
CANONICAL_THEME_TAGS = {f"investment_theme/{t.lower()}" for t in CANONICAL_THEMES}

# D7 — the temporal-spine event vocabulary. Events are timestamped happenings
# (acquisitions, JVs, guidance, management changes) giving every company a
# timeline. Curated, not free-text — mirrors the CANONICAL_SECTORS/THEMES
# discipline so the events table stays a controlled vocabulary. The integrity
# check rejects any event_type outside this set. `earnings` is deliberately
# absent: no reliable date source in the corpus (deferred to D8 transcripts).
CANONICAL_EVENT_TYPES = frozenset({"acquisition", "jv", "guidance", "management_change"})


def _db_path() -> Path:
    return REPO_ROOT / "memory" / "research.db"


def _parse_frontmatter(text: str) -> dict | None:
    """Return parsed YAML frontmatter dict, or None if absent/unparseable."""
    if yaml is None or not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    try:
        return yaml.load(text[3:end], Loader=_SafeLoader)
    except yaml.YAMLError:
        return None


def _live_store_exists(db: Path) -> bool:
    """True when ``db`` or its converted ``.duckdb`` sibling is a non-empty file
    (a 0-byte file counts as absent, as in database_integrity_check)."""
    for cand in (db, db.with_suffix(".duckdb")):
        if cand.exists() and cand.stat().st_size > 0:
            return True
    return False


def check_orphan_markdown_files() -> list[str]:
    """Markdown files in findata/Companies or findata/Sectors whose
    normalized_name isn't in entities.normalized_name. Reverse of the
    DB->filesystem check in database_integrity_check.py."""
    db = _db_path()
    if sqlite3 is None:
        return []
    # The live store is the canonical research.duckdb sibling; the .db path
    # is only the selector key. Guarding on it alone made this check a
    # silent no-op from the day memory/research.db was retired (2026-12-02).
    if not _live_store_exists(db):
        return []  # live DB unavailable; skip
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.core.db import connect as _db_connect

    conn = _db_connect(str(db), read_only=True)
    try:
        rows = conn.execute(
            "SELECT normalized_name FROM entities WHERE normalized_name IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    known = {r[0] for r in rows}

    failures = []
    for sub in ("Companies", "Sectors"):
        root = REPO_ROOT / "findata" / sub
        if not root.is_dir():
            continue
        for p in root.rglob("*.md"):
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            normalized = p.stem  # filename minus .md
            if normalized not in known:
                failures.append(str(p.relative_to(REPO_ROOT)))
    return failures


def check_tag_canonicalization() -> tuple[list[str], list[str]]:
    """Two-tier check on sector/* tags in note YAML.

    Fatal: tag value has wrong casing (any uppercase letter). The canonical
           form is sector/<lowercase>. Casing drift splits tag-based queries.
    Advisory: tag value is lowercase but doesn't match any canonical sector.
              These are synonyms (e.g. sector/telecom vs sector/telecommunications)
              and need human judgment to merge.
    """
    fatal, advisory = [], []
    findata = REPO_ROOT / "findata"
    if not findata.is_dir():
        return fatal, advisory
    for p, _text, fm in _iter_findata_md(findata):
        if not fm:
            continue
        f, a = _check_tags_one(p, fm)
        fatal.extend(f)
        advisory.extend(a)
    return fatal, advisory


def _check_tags_one(p: Path, fm: dict) -> tuple[list[str], list[str]]:
    """Per-file tag-canonicalization logic (shared by standalone + combined)."""
    tags = fm.get("tags") or []
    if not isinstance(tags, list):
        return [], []
    fatal, advisory = [], []
    rel = p.relative_to(REPO_ROOT)
    for tag in tags:
        if not isinstance(tag, str) or not tag.startswith("sector/"):
            continue
        value = tag.split("/", 1)[1]
        if value != value.lower():
            fatal.append(f"{rel}: tag '{tag}' should be lowercase")
        elif tag not in CANONICAL_SECTOR_TAGS:
            advisory.append(f"{rel}: tag '{tag}' not in canonical set")
    return fatal, advisory


def check_permalink_sector_consistency() -> tuple[list[str], list[str]]:
    """Company note permalinks must match the sector dir the file lives in.

    Fatal: permalink's sector slug differs from the file's parent dir.
    Catches both misclassification (file in wrong sector dir) and stale
    permalinks (file moved but permalink not updated).

    Note: prior to #7 normalization (Jul 2026) this was advisory because
    399 permalinks were either flat or used hyphen slugs. Post-normalization
    it's fatal so future drift fails fast.
    """
    failures, advisory = [], []
    companies = REPO_ROOT / "findata" / "Companies"
    if not companies.is_dir():
        return failures, advisory
    for p, _text, fm in _iter_findata_md(companies):
        if not fm:
            continue
        failures.extend(_check_permalink_one(p, fm))
    return failures, advisory


def _check_permalink_one(p: Path, fm: dict) -> list[str]:
    """Per-file permalink/sector-dir logic (shared by standalone + combined)."""
    permalink = fm.get("permalink")
    if not permalink or not isinstance(permalink, str):
        return []
    sector_dir = p.parent.name
    expected_slug = sector_dir.lower()
    rel = p.relative_to(REPO_ROOT)
    permalink_clean = permalink.lstrip("/")
    if permalink_clean.startswith("companies/"):
        parts = permalink_clean.split("/", 2)
        if len(parts) >= 2 and parts[1] != expected_slug:
            return [f"{rel}: permalink '{permalink}' sector='{parts[1]}' != dir '{expected_slug}'"]
    return []


def check_date_sanity() -> list[str]:
    """YAML frontmatter: last_modified must be >= created (when both present)."""
    failures = []
    findata = REPO_ROOT / "findata"
    if not findata.is_dir():
        return failures
    for p, _text, fm in _iter_findata_md(findata):
        if not fm:
            continue
        failures.extend(_check_date_one(p, fm))
    return failures


def _check_date_one(p: Path, fm: dict) -> list[str]:
    """Per-file date-sanity logic (shared by standalone + combined)."""
    created = fm.get("created")
    modified = fm.get("last_modified")
    if not created or not modified:
        return []
    c = str(created).strip("'\"")
    m = str(modified).strip("'\"")
    if m < c:
        return [f"{p.relative_to(REPO_ROOT)}: last_modified ({m}) < created ({c})"]
    return []


def _under(p: Path, root: Path) -> bool:
    """True when p lives under root (scope-driven iteration guard)."""
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def _iter_findata_md(root: Path, scope: set[Path] | None = None):
    """Single-walk generator: yield (path, text, frontmatter_or_None) per .md.

    Reads each file once and parses YAML frontmatter once, so callers don't
    repeat the I/O + parse cost. Used by the three findata YAML checks to
    avoid 3× walks of the 1102-file corpus. With a scope (dirty-gating),
    iterate scope members instead of walking — zero enumeration on clean
    trees (gate_latency_followups Slice C); non-scope files are never
    read. TOCTOU-safe (rechecks is_file).
    """
    if scope is not None:
        files = sorted(
            p
            for p in scope
            if p.suffix == ".md"
            and p.is_file()
            and _under(p, root)
            and not any(part in SKIP_DIRS for part in p.parts)
        )
    else:
        files = [p for p in root.rglob("*.md") if not any(part in SKIP_DIRS for part in p.parts)]
    for p in files:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: S112  # best-effort; skip item on failure
            continue
        yield p, text, _parse_frontmatter(text)


def check_findata_yaml(scope: set[Path] | None = None) -> tuple[list[str], list[str]]:
    """Combined single-walk runner for the three findata YAML checks.

    Replaces check_tag_canonicalization + check_permalink_sector_consistency +
    check_date_sanity in the CHECKS list so the 1102-file corpus is walked,
    read, and YAML-parsed exactly ONCE instead of three times. The individual
    check functions remain available for tests / targeted use. An explicit
    scope restricts the walk (dirty-gating); None falls back to the
    module-global _DIRTY_SCOPE (itself None = full under default runs).
    """
    if scope is None:
        scope = _DIRTY_SCOPE
    fatal, advisory = [], []
    findata = REPO_ROOT / "findata"
    companies = REPO_ROOT / "findata" / "Companies"
    if not findata.is_dir():
        return fatal, advisory
    for p, _text, fm in _iter_findata_md(findata, scope):
        if not fm:
            continue
        # tag canonicalization (all of findata)
        f, a = _check_tags_one(p, fm)
        fatal.extend(f)
        advisory.extend(a)
        # date sanity (all of findata)
        fatal.extend(_check_date_one(p, fm))
        # permalink/sector (Companies only)
        if companies.is_dir() and p.is_relative_to(companies):
            fatal.extend(_check_permalink_one(p, fm))
    return fatal, advisory


def check_frontmatter_schema_contract() -> tuple[list[str], list[str]]:
    """B1: JSON-Schema structural validation of note frontmatter.

    Thin wrapper over helpers/validators/frontmatter_schema.py, which loads
    doc/okf/frontmatter.<type>.v1.json and checks key presence, value
    types, formats/enums and rogue keys for Companies/Sectors/Super_Sectors
    notes (the frontmatter-bearing note types). Degrades to an advisory when
    the dev-only jsonschema package is absent.
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.validators.frontmatter_schema import check_frontmatter_schema

    return check_frontmatter_schema(scope=_DIRTY_SCOPE, strict=_STRICT)


def _check_archived_proposals(archive_dir: Path, fatal: list[str]) -> None:
    """Archived proposals must be status: executed (or deferred, when a
    deferred remainder is tracked inside the archived copy) with dates +
    number; a header without frontmatter means an un-backfilled proposal."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.validators.frontmatter_schema import (
        _has_proposal_header,
        parse_frontmatter,
    )

    if not archive_dir.is_dir():
        return
    for p in sorted(archive_dir.rglob("*.md")):
        if p.name == "README.md":
            continue
        fm = parse_frontmatter(p)
        if fm is None:
            if _has_proposal_header(p):
                fatal.append(
                    f"archive/{p.relative_to(archive_dir)}: proposal header "
                    f"present but no frontmatter block (backfill it)"
                )
            continue
        if fm.get("status") not in ("executed", "deferred"):
            fatal.append(
                f"archive/{p.relative_to(archive_dir)}: archived proposal must be status: executed (or deferred)"
            )
        if fm.get("executed") is None or fm.get("completed_md") is None:
            fatal.append(
                f"archive/{p.relative_to(archive_dir)}: executed proposal "
                f"needs an executed date and completed_md number"
            )


def _archived_proposal_names(archive_dir: Path) -> set[str]:
    """Every proposal basename that already lives under archive/ (any topic dir)."""
    if not archive_dir.is_dir():
        return set()
    return {p.name for p in archive_dir.rglob("*.md")}


def _scan_live_bullets(section: str, archived: set[str], fatal: list[str]) -> None:
    """Flag any live-list bullet that advertises an already-archived topic.

    Split into bullets so a marker on one bullet never excuses another; a
    wrapped entry keeps its marker on the opening line by convention. A
    bullet counts as historical when it carries any of the house markers
    this list uses for "not live": *(archived ...)* on a single entry, or
    *(none live)* / *(none before this)* on the trailing recap bullet that
    enumerates a whole archived batch.
    """
    historical = ("*(archived", "*(none live", "*(none before this")
    bullet: list[str] = []

    def _flush(lines: list[str]) -> None:
        if not lines:
            return
        body = "\n".join(lines)
        if any(marker in body for marker in historical):
            return
        for token in re.findall(r"`([\w./-]+)`", body):
            if "/" in token:
                continue
            stem = token if token.endswith(".md") else f"{token}.md"
            if stem in archived:
                fatal.append(
                    f"proposals/README live list still advertises "
                    f"{token}, which is archived (archive/{stem}) — mark "
                    f"the bullet *(archived <date>)* and point it at the "
                    f"archive copy"
                )

    for line in section.splitlines():
        if line.startswith("- "):
            _flush(bullet)
            bullet = [line]
        elif bullet and line.strip():
            bullet.append(line)
        else:
            _flush(bullet)
            bullet = []
    _flush(bullet)


def _check_live_list_refs(
    proposals_dir: Path, live: set[str], fatal: list[str], archive_dir: Path | None = None
) -> None:
    """The proposals README live list may only reference files that
    exist in proposals/ (archived entries belong in archive/README.md),
    and no bullet there may still advertise an ALREADY-ARCHIVED topic
    without saying so.

    The second half was the 2026-11-03 → 2026-11-08 hole: an executed,
    archived proposal (`served_store_read_funnel`, #476) sat in the live
    list for five days because the first check only looked for a
    `.md`-suffixed token that was missing from `proposals/` — the stale
    line named the proposal WITHOUT the extension, so neither half fired.
    A live-list bullet that names an archived proposal must carry an
    `*(archived` marker (the house convention every other entry follows).
    """
    readme = proposals_dir / "README.md"
    if not readme.is_file():
        return
    text = readme.read_text(encoding="utf-8", errors="replace")
    section = text.split("## Current live proposals", 1)[-1]
    for name in re.findall(r"`([\w./-]+\.md)`", section):
        if "/" in name:
            continue  # cross-references to archive paths, not live entries
        if name not in live:
            fatal.append(
                f"proposals/README live list references {name}, which is "
                f"not in proposals/ (archived entries belong in "
                f"archive/README.md)"
            )
    if archive_dir is None:
        return
    _scan_live_bullets(section, _archived_proposal_names(archive_dir), fatal)


def _check_readme_section_boundary(proposals_dir: Path, advisory: list[str]) -> None:
    """ADVISORY (S12, sql_read_path_followups_2026_12_12): the proposals
    README's live list keeps its section boundary. The 2026-12-12 arc
    patch dropped both the ``*(none)*`` pointer and the ``## Archived
    proposals`` heading and parked an archived bullet at the end of the
    live list — and nothing caught it, because the fatal checks above
    only look at bullet markers. Two structural rules, both advisory:

    * a live list with no bullets needs its ``*(none ...)*`` pointer;
    * a live list that holds real live bullets AND an ``*(archived ...)*``
      bullet needs the ``## Archived proposals`` heading between them.
    """
    readme = proposals_dir / "README.md"
    if not readme.is_file():
        return
    text = readme.read_text(encoding="utf-8", errors="replace")
    if "## Current live proposals" not in text:
        return
    after = text.split("## Current live proposals", 1)[1]
    live = re.split(r"^## ", after, maxsplit=1, flags=re.MULTILINE)[0]
    bullets = [ln for ln in live.splitlines() if ln.startswith("- ")]
    if not bullets:
        if "*(none" not in live:
            advisory.append(
                "proposals/README live list is empty and carries no `*(none)*` pointer "
                "— add one so an emptied list does not read as an unedited one"
            )
        return
    if not any(ln.startswith("- *(archived") for ln in bullets):
        return
    if not any(not ln.startswith("- *(") for ln in bullets):
        return  # a lone retired entry is the accepted house convention
    tail = re.split(r"^## ", after, maxsplit=1, flags=re.MULTILINE)
    has_heading = len(tail) > 1 and tail[1].startswith("Archived proposals")
    if not has_heading:
        advisory.append(
            "proposals/README: an *(archived ...)* bullet sits inside the live list "
            "with live bullets — add the `## Archived proposals` heading between them"
        )


def check_proposal_lifecycle() -> tuple[list[str], list[str]]:
    """P0 (corpus_uniformity S3): proposal frontmatter agrees with its
    directory and itself — every live proposals/*.md (README excluded)
    is status: proposed with null executed/completed_md; every archived
    proposal (frontmatter OR bold-line header present) is status:
    executed with a real executed date and completed_md number; the
    proposals README live list references only files that exist there."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.validators.frontmatter_schema import parse_frontmatter

    fatal: list[str] = []
    proposals_dir = REPO_ROOT / "doc" / "improvements" / "proposals"
    archive_dir = REPO_ROOT / "doc" / "improvements" / "archive"
    if not proposals_dir.is_dir():
        return fatal, []

    live: set[str] = set()
    for p in sorted(proposals_dir.glob("*.md")):
        if p.name == "README.md":
            continue
        live.add(p.name)
        fm = parse_frontmatter(p)
        if fm is None:
            fatal.append(f"{p.name}: live proposal without frontmatter block")
            continue
        if fm.get("status") != "proposed":
            fatal.append(f"{p.name}: live proposal must be status: proposed")
        if fm.get("executed") is not None or fm.get("completed_md") is not None:
            fatal.append(f"{p.name}: proposed proposal must keep executed/completed_md null")

    _check_archived_proposals(archive_dir, fatal)

    _check_live_list_refs(proposals_dir, live, fatal, archive_dir)

    advisory: list[str] = []
    _check_readme_section_boundary(proposals_dir, advisory)

    return fatal, advisory


def check_okf_conformance_contract() -> tuple[list[str], list[str]]:
    """OKF v0.2 §11 sweep (doc/okf/README.md) — whole-vault, ADVISORY-ONLY.

    Thin wrapper over frontmatter_schema.check_okf_conformance: every
    non-reserved findata note must carry parseable frontmatter with a
    non-empty ``type`` (OKF §11's two hard rules), newsletter OKF blocks
    get the producer-shape check (actor/at/bundle-relative resources), and
    the provenance census (trust tiers + staleness) reports adoption
    progress. Advisory-only in ``make qa`` by design: the B1 schema check
    (check_frontmatter_schema_contract) already gates the derived trees,
    and OKF §11 forbids consumers from rejecting over optional-key issues
    on the OCR-source trees — missing ``type`` on a newsletter surfaces in
    ``--okf`` CLI output rather than failing the build.
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.validators.frontmatter_schema import check_okf_conformance

    fatal, advisory = check_okf_conformance(scope=_DIRTY_SCOPE)
    # Downgrade the §11 structural fatals to advisories for qa (see
    # docstring); the CLI --okf mode keeps them fatal for manual runs.
    for line in fatal:
        advisory.append(line)
    return [], advisory


def check_dependency_pinning() -> tuple[list[str], list[str]]:
    """Advisory only: [project].dependencies using loose (>=, >, <, <=) pins.

    Sourced from pyproject.toml since the dependency manifest migrated there
    (2026-08-13); bare names with no version are allowed, only range operators
    trigger the advisory.
    """
    advisory: list[str] = []
    pp = REPO_ROOT / "pyproject.toml"
    if not pp.exists():
        return [], advisory
    # requires-python >= 3.14 guarantees tomllib is always available.
    try:
        import tomllib as toml

        data = toml.loads(pp.read_text(encoding="utf-8"))
        deps = (data.get("project", {}) or {}).get("dependencies", []) or []
    except Exception:
        return [], advisory
    for dep in deps:
        if any(op in dep for op in (">=", ">", "<=", "<")) and "==" not in dep:
            advisory.append(f"pyproject.toml: dependency '{dep}' is unpinned (use ==)")
    return [], advisory


# --------------------------------------------------------------------------- #
# Runner                                                                       #
# --------------------------------------------------------------------------- #
def _has_node() -> bool:
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)  # noqa: S607  # PATH-resolved interpreter/binary (python3/node/grep) by design
        return True
    except subprocess.CalledProcessError, FileNotFoundError:
        return False


def check_sqlite_helper_usage(scope: set[Path] | None = None) -> list[str]:  # noqa: C901
    """P0: every sqlite3.connect outside helpers/core/db.py must be allowlisted.

    The allowlist covers legitimate ephemeral/temp DBs and the helper itself:
      - helpers/core/db.py  (the definition)
      - helpers/maintenance/db_maint.py     (backup pairs + VACUUM/checkpoint
        isolation_level=None — 5 sites: 293, 339, 340, 435, 746)
    Any other sqlite3.connect is a violation (should use helpers.core.db.connect).

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full). The tests/
    exemption, allowlist, and self-skip apply identically on both paths.
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    allowlist_prefixes = (
        "helpers/core/db.py",
        "helpers/maintenance/db_maint.py",
        # Statement ledger (S8, sql_read_path_followups_2026_12_12): it
        # references sqlite3.connect only to WRAP the constructor with a
        # recording proxy — it opens no store itself (its tests open
        # :memory:). A house connect() here would be invisible to the
        # raw-connection hook this module exists to provide.
        "helpers/misc/sql_ledger.py",
        # Bench probes: mode=ro URI connections for measurement SELECTs plus
        # throwaway sandbox copies — diagnostics that must never take the
        # writer path (FK enforcement irrelevant, no production writes).
        "helpers/bench/",
        # bench_data/ is gitignored machine-local scratch (.gitignore:134
        # "machine-local, NOT for git"). Its A/B drivers open throwaway
        # copies and mode=ro URI reads of the sidecars, same as
        # helpers/bench/ above. It is not repo content, so it must not
        # gate: the unit-test twin (tests/test_static_checks.py
        # ::test_no_sqlite3_connect_outside_allowlist) already scopes itself
        # to helpers/ + app.py and never sees these.
        "bench_data/",
        # One-shot embedding codec migration (embedding_blob_migration S4):
        # per-surface transactions + VACUUM on production files; connect()
        # targets research.db only and cannot reach the doc/script/vec stores.
        "helpers/maintenance/migrate_embedding_blob.py",
        # Read-only materialisation reads against the duckdb-attached
        # sqlite file resolved at build time (test redirects change the
        # target — a house connect() cannot express "the ATTACH target of
        # this duckdb connection"). SELECTs only, no writes.
        "helpers/graph/query.py",
        # Desktop fixture generator: mode=ro URI on path-walk-located
        # research.db + the doc_search sidecar, mirroring the Rust data
        # layer's shapes. Standalone by design (no helpers import in the
        # Tauri test subtree); SELECTs only, never the writer path.
        "desktop/src-vue/test/make_fixtures.py",
        # Read-only mode=ro URI open of a SIDECAR file (the convo FTS5
        # sidecar). connect() would open it read-write and CREATE an empty
        # db when the sidecar is missing — mode=ro must fail loudly instead
        # of leaving a phantom 0-byte index behind. (Mirrors the pytest
        # allowlist in tests/test_static_checks.py.)
        "helpers/misc/convo_query.py",
        # Read-only mode=ro URI opens of the HARNESS's own live store (the
        # opencode db) to decide which corpus sessions are still live. A
        # read-write connect() would take a write lock on the very store the
        # harvester must never disturb, and would create an empty db when the
        # harness has none. connect() also targets research.db, a different
        # database. (Mirrors the pytest allowlist in tests/test_static_checks.py.)
        "helpers/maintenance/harvest_conversations.py",
        # Read-only mode=ro URI open of the HARNESS's own live store (the
        # billion-context plugin's index.db, which holds the compressed block
        # store) to read the tier pools. A read-write connect() would take a
        # write lock on the very store the tool must never disturb, and would
        # create an empty db when the store is missing. connect() also targets
        # research.db, a different database. (Mirrors the pytest allowlist in
        # tests/test_static_checks.py.)
        "helpers/analytics/bili_tier_nudge.py",
        # Swap converter retired 2026-12-02 (post-cutover; no live callers).
    )
    failures: list[str] = []
    if scope is not None:
        # Scope-driven iteration: repo-wide like the walk (the tests/
        # exemption and allowlist filter below, exactly as the full path).
        candidates = sorted(
            p
            for p in scope
            if p.suffix == ".py" and p.is_file() and not any(part in SKIP_DIRS for part in p.parts)
        )
    else:
        candidates = [
            p for p in REPO_ROOT.rglob("*.py") if not any(part in SKIP_DIRS for part in p.parts)
        ]
    for py in candidates:
        try:
            rel = py.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            continue
        # P0: only enforce helpers/ + app.py (production code); tests/ and
        # ephemeral :memory: DBs are exempt (they use sqlite3.connect intentionally)
        if rel.startswith("tests/"):
            continue
        if rel.startswith("helpers/core/db.py"):
            continue
        if rel == "helpers/validators/static_checks.py":
            continue  # this file's own string literal scanner would self-flag
        if any(rel == pref or rel.startswith(pref) for pref in allowlist_prefixes):
            # Still report if db_maint adds unexpected extra sites outside known lines
            # For now, allow any use inside that file (maintenance-only ephemeral)
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except Exception:  # noqa: S112  # best-effort; skip item on failure
            continue
        # Tokenize-based scan: flag only real sqlite3.connect attribute-access
        # code. Comment/docstring/string-literal mentions (e.g.
        # rebuild_note_search.py docstring) are inert.
        if "sqlite3.connect" in text:
            try:
                toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
            except IndentationError, SyntaxError, tokenize.TokenError:
                # Parse-fragile file (rare); fall back to the text scan.
                toks = []
            if toks:
                seen: set[int] = set()
                for idx, tok in enumerate(toks):
                    if tok.type != tokenize.NAME or tok.string != "sqlite3":
                        continue
                    if idx + 2 >= len(toks):
                        continue
                    dot, name = toks[idx + 1], toks[idx + 2]
                    if (
                        dot.type == tokenize.OP
                        and dot.string == "."
                        and name.type == tokenize.NAME
                        and name.string == "connect"
                    ):
                        line_no = tok.start[0]
                        if line_no not in seen:
                            seen.add(line_no)
                            failures.append(
                                f"{rel}:{line_no}: use helpers.core.db.connect instead of sqlite3.connect"
                            )
            else:
                for i, line in enumerate(text.splitlines(), start=1):
                    if "sqlite3.connect" in line and "helpers/core/db" not in line:
                        failures.append(
                            f"{rel}:{i}: use helpers.core.db.connect instead of sqlite3.connect"
                        )
    return failures


# --------------------------------------------------------------------------- #
# DuckDB memory cap (2026-11-23 operator cap: 2 GB max per connection)         #
# --------------------------------------------------------------------------- #

#: Calls that return the repo cap config (`connect_kwargs` is onager's thin
#: wrapper over `memory_cap_config`).
_DUCKDB_CAP_HELPERS = frozenset({"memory_cap_config", "connect_kwargs"})

#: Escape hatch for a site that cannot apply the cap in either supported
#: form. Empty today — an entry needs a comment saying why. This is the
#: single home of the allowlist; the pytest twin
#: (tests/test_static_checks.py) drives this module rather than keeping its
#: own copy.
_DUCKDB_CONNECT_ALLOWLIST: dict[str, str] = {}


def _inline_cap_literal(node: ast.Call) -> str | None:
    """``memory_limit`` from an inline ``config={"memory_limit": "..."}``
    keyword — the form for a bare script that cannot import the cap helper
    (helpers/misc/parquet_textconv.py, a git textconv driver). None when the
    call carries no such literal."""
    for kw in node.keywords:
        if kw.arg != "config" or not isinstance(kw.value, ast.Dict):
            continue
        for key, value in zip(kw.value.keys, kw.value.values, strict=False):
            if (
                isinstance(key, ast.Constant)
                and key.value == "memory_limit"
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                return value.value
    return None


def _duckdb_cap_aliases(tree: ast.AST) -> tuple[set[str], set[str], list[tuple[str, int]]]:
    """Collect duckdb module/fn aliases and cap-helper assignment vars for one file."""
    mod_aliases: set[str] = set()
    fn_aliases: set[str] = set()
    cap_vars: list[tuple[str, int]] = []  # (name, assignment line)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mod_aliases.update(a.asname or a.name for a in node.names if a.name == "duckdb")
        elif isinstance(node, ast.ImportFrom) and node.module == "duckdb":
            fn_aliases.update(a.asname or a.name for a in node.names if a.name == "connect")
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if (
                func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            ) in _DUCKDB_CAP_HELPERS:
                cap_vars.extend(
                    (t.id, node.lineno) for t in node.targets if isinstance(t, ast.Name)
                )
    return mod_aliases, fn_aliases, cap_vars


def _duckdb_cap_file_violations(text: str, rel: str, *, limit: str) -> list[str]:
    """Per-file half of the DuckDB memory-cap guard (see
    check_duckdb_memory_cap). ``limit`` is duckdb_shared.MEMORY_LIMIT,
    injected by the caller so this stays a pure function the unit-test twin
    can drive with fake sources.

    AST-based (a grep cannot tell a capped call from a bare one). A call is
    capped in one of three forms: a cap helper is called inside it —
    ``duckdb.connect(p, **memory_cap_config())``; a ``**name`` keyword names a
    variable assigned from a cap helper earlier in the file (``kw =
    connect_kwargs()``); or, for a bare script that cannot import the helper,
    an inline ``config={"memory_limit": ...}`` whose literal equals ``limit``.
    Honours ``import duckdb as X`` and ``from duckdb import connect as X``.
    No path category is skipped.
    """
    if rel in _DUCKDB_CONNECT_ALLOWLIST:
        return []
    tree = ast.parse(text)
    mod_aliases, fn_aliases, cap_vars = _duckdb_cap_aliases(tree)

    file_hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "connect":
            if not (isinstance(func.value, ast.Name) and func.value.id in mod_aliases):
                continue
        elif isinstance(func, ast.Name) and func.id in fn_aliases:
            pass
        else:
            continue
        capped = any(
            sub is not node
            and isinstance(sub, ast.Call)
            and (
                (sub.func.id if isinstance(sub.func, ast.Name) else getattr(sub.func, "attr", None))
                in _DUCKDB_CAP_HELPERS
            )
            for sub in ast.walk(node)
        )
        if not capped:
            capped = any(
                kw.arg is None
                and isinstance(kw.value, ast.Name)
                and any(name == kw.value.id and line <= node.lineno for name, line in cap_vars)
                for kw in node.keywords
            )
        if not capped:
            # Inline form: compliant only while the literal tracks MEMORY_LIMIT.
            capped = _inline_cap_literal(node) == limit
        if not capped:
            file_hits.append(node.lineno)
    # ast.walk is breadth-first: restore source order within the file.
    return [f"{rel}:{line}" for line in sorted(file_hits)]


def check_duckdb_memory_cap(scope: set[Path] | None = None) -> list[str]:
    """P0: every ``duckdb.connect`` in production code (helpers/ + app.py)
    must carry the repo memory cap (operator 2026-11-23: "restrict its
    memory to 2GB max"; the 2026-11-23 gate-arc swap storm was driven by
    concurrent uncapped claims).

    The cap rides per call site via
    ``helpers.core.duckdb_shared.memory_cap_config()``; onager's
    ``connect_kwargs()`` wraps it. Capped connections also spill to the
    system temp dir, never a cwd-relative ``.tmp`` (same ruling —
    ``temp_directory()`` rides in the same config). A bare script with no
    package import path passes the same limit inline
    (``config={"memory_limit": ...}``, checked against MEMORY_LIMIT;
    helpers/misc/parquet_textconv.py). ``tests/`` is exempt: test-side
    connects are capped at runtime by ``tests/duckdb_cap.py`` (installed at
    conftest import), and the unit-test twin
    (tests/test_static_checks.py
    ::test_no_uncapped_duckdb_connect_outside_allowlist) drives this check
    full-tree.

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full). The scope pin,
    allowlist, and inline-literal rule apply identically on both paths.
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from helpers.core.duckdb_shared import MEMORY_LIMIT  # noqa: PLC0415

    failures: list[str] = []
    prod: list[Path] = []
    if scope is not None:
        candidates = sorted(
            p
            for p in scope
            if p.suffix == ".py" and p.is_file() and not any(part in SKIP_DIRS for part in p.parts)
        )
    else:
        candidates = [
            p for p in REPO_ROOT.rglob("*.py") if not any(part in SKIP_DIRS for part in p.parts)
        ]
    for py in candidates:
        try:
            rel = py.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            continue
        # P0: production code only (helpers/ + app.py). tests/ are
        # runtime-capped by tests/duckdb_cap.py; desktop/, scripts/ and
        # gitignored scratch never enter the pinned scope.
        if not (rel == "app.py" or rel.startswith("helpers/")):
            continue
        prod.append(py)
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "duckdb_cap_violations"):
        return kernel.duckdb_cap_violations(
            [str(p) for p in prod],
            str(REPO_ROOT),
            str(MEMORY_LIMIT),
            sorted(_DUCKDB_CONNECT_ALLOWLIST),
        )
    for py in prod:
        rel = py.relative_to(REPO_ROOT).as_posix()
        try:
            text = py.read_text(encoding="utf-8")
            failures.extend(_duckdb_cap_file_violations(text, rel, limit=MEMORY_LIMIT))
        except OSError, SyntaxError:  # noqa: S112  # best-effort; skip item on failure
            continue
    return failures


_EMB_DECODE_IDENT_RE = re.compile(r"emb|vec", re.IGNORECASE)


def _json_arg_shape(arg: ast.AST) -> tuple[bool, list[str]]:
    """One ``ast.walk(arg)``: (contains a Call, all Name/Attribute idents).

    S2: the old tripwire walked ``arg`` three times — once for Call, once
    for Name, once for Attribute. The walk order does not matter to the
    final ``any()`` over identifiers, so one pass is sufficient.
    """
    has_call = False
    idents: list[str] = []
    for n in ast.walk(arg):
        if isinstance(n, ast.Call):
            has_call = True
        elif isinstance(n, ast.Name):
            idents.append(n.id)
        elif isinstance(n, ast.Attribute):
            idents.append(n.attr)
    return has_call, idents


def _flag_json_loads_on_embedding_receivers(src: str) -> list[tuple[int, str]]:
    """Per-file scan: (line, receiver) for every json.loads(<expr>) whose
    identifiers match emb|vec and whose argument is not a file-read shape
    (a call — .read_text()/.read() reads JSON documents off disk, a
    different format by design; the strike class was DB columns)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    flagged: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "loads"
            and isinstance(func.value, ast.Name)
            # json.loads AND jsonio.loads (orjson parse cutover 2026-10-30):
            # the strike class is raw-JSON decode of embedding receivers, and
            # the faster engine commits it identically — same tripwire, both
            # module names.
            and func.value.id in ("json", "jsonio")
        ):
            continue
        arg = node.args[0] if node.args else None
        if arg is None:
            continue
        has_call, idents = _json_arg_shape(arg)
        if has_call:
            continue  # .read_text()/.read() = file-read shape, not a DB column
        if any(_EMB_DECODE_IDENT_RE.search(i or "") for i in idents):
            flagged.append((node.lineno, ast.get_source_segment(src, arg) or "<expr>"))
    return flagged


def check_embedding_decode_chokepoint(scope: set[Path] | None = None) -> list[str]:  # noqa: C901  # scope selection + kernel fallback
    """Decode-class tripwire (unified_search S3): stored embeddings are
    vec_codec f32 BLOBs since embedding_blob_migration; the tolerant reader
    is helpers.core.vec_codec.load_vec. A raw json.loads on an emb/vec-named
    receiver has silently zeroed three similarity paths (script_search
    cosine, /api/search Python fallback, the deep-probe bench — all fixed
    2026-09-12; the embed_matrix refresh was the #224 strike). AST scan of
    production code (helpers/ + app.py); known gap, accepted: receivers
    with opaque names (e, row[0]) rely on the BLOB-seeded behavior tests.

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    allowlist_prefixes = (
        "helpers/core/vec_codec.py",
        # One-shot migration reads pre-blob TEXT by design.
        "helpers/maintenance/migrate_embedding_blob.py",
    )
    failures: list[str] = []
    if scope is not None:
        candidates = _scoped_py_files(scope, "helpers/", "app.py")
    else:
        candidates = []
        for py in REPO_ROOT.rglob("*.py"):
            if any(part in SKIP_DIRS for part in py.parts):
                continue
            rel = py.relative_to(REPO_ROOT).as_posix()
            if not (rel.startswith("helpers/") or rel == "app.py"):
                continue
            candidates.append(py)
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "embedding_decode_findings"):
        return kernel.embedding_decode_findings(
            [str(p) for p in candidates], str(REPO_ROOT), list(allowlist_prefixes)
        )
    for py in candidates:
        rel = py.relative_to(REPO_ROOT).as_posix()
        if rel.startswith(allowlist_prefixes):
            continue
        try:
            src = py.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            continue  # py_compile owns syntax/encoding failures
        for lineno, receiver in _flag_json_loads_on_embedding_receivers(src):
            failures.append(
                f"{rel}:{lineno}: json/jsonio.loads({receiver}) on an emb/vec receiver — "
                "decode via helpers.core.vec_codec.load_vec (BLOB-tolerant)"
            )
    return failures


# --- C901 suppression integrity (c901_complexity_debt S1) ------------------ #
#
# A C901 suppression is a *claim* that a function is too complex to split
# cleanly. Three ways that claim rots, all invisible to `make lint-audit`
# (which only asks "is every finding suppressed?"):
#
#   1. MISPLACED  the comment sits on some other line (a signature's closing
#                 paren, a decorator) so ruff never honours it, while the
#                 author believes the function is annotated.
#   2. STALE      the anchor is honoured, but the function is now under the
#                 mccabe threshold -- the split happened, the noqa survived.
#   3. BLANKET    a file-scope `ruff: noqa` naming C901 hides N functions at
#                 once and cannot be counted by reading the file.
#
# Detection strips every C901 suppression into a temp mirror of the tree,
# re-runs ruff so the real complexity numbers surface, then compares against
# where the suppressions actually sit. Advisory only: reporting the drift is
# the goal, blocking `make qa` on it would only teach authors to add noqas.

_C901_DIRECTIVE_RE = re.compile(r"noqa:\s*([A-Z]+\d+(?:\s*,\s*[A-Z]+\d+)*)")
_C901_FILE_NOQA_RE = re.compile(r"ruff:\s*noqa:[^\n]*\bC901\b")
# Directive-shaped text quoted in prose is a mention, not a suppression. Ruff
# tolerates it silently; this check must not report the house's own rationale.
_PROSE_TAIL_RE = re.compile(r"^[`*_'\"]")


def _is_c901_directive(text: str) -> bool:
    """True if ``text`` is a real noqa directive naming C901.

    Anchors on the directive grammar (``noqa: <codes>``) and rejects a
    trailing prose tail, so documentation *about* suppressions does not get
    counted as one -- otherwise this check reports itself.
    """
    m = _C901_DIRECTIVE_RE.search(text)
    if not m:
        return False
    if "C901" not in {c.strip() for c in m.group(1).split(",")}:
        return False
    return not _PROSE_TAIL_RE.match(text[m.end() :].lstrip())


# Token types that may sit between `def` and its name, or inside the run of
# trivia around a suppression, without starting anything else: comment-only
# and blank lines arrive as COMMENT/NL and ENCODING only ever comes first.
# (A NEWLINE never separates `async` from its `def` in valid source, so it
# is correctly not filler.)
_C901_FILLER_TOKENS = frozenset({tokenize.COMMENT, tokenize.NL, tokenize.ENCODING})


@functools.cache
def _c901_scan(path: Path) -> tuple[dict[int, str], dict[str, frozenset[int]]]:
    """One tokenize pass over ``path``: (suppression comments, def lines).

    The first mapping is what :func:`_c901_comment_lines` reports. The
    second is function name -> ``def`` line numbers, the table
    :func:`_def_lines` reads off an AST: a ``def`` NAME token (or the
    ``async`` in front of it) followed by the function's name.

    S2 (static_checks_hot_legs, 2026-11-30): the sweep tokenized a target
    here and then ast.parse'd it again for the def lines — 1.31 s over the
    live targets, the largest files in the repo. The same tokens carry
    both tables.

    This does not parse. For source that does not compile, def lines
    still come back where the AST path returns ``{}`` (SyntaxError): the
    sweep's advisory wording shifts from "misplaced" to "stale" for a
    suppression that sits on a real ``def`` line, and the blocking
    "Python syntax" check owns the parse failure.

    Memoized per process. Callers must not mutate the returned mappings.
    """
    comments: dict[int, str] = {}
    def_lines: dict[str, set[int]] = {}
    pending_def_line: int | None = None  # `def` seen, name not yet
    async_line: int | None = None  # `async` seen, `def` not yet
    try:
        with open(path, "rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.type == tokenize.COMMENT:
                    if _is_c901_directive(tok.string) or _C901_FILE_NOQA_RE.search(tok.string):
                        comments[tok.start[0]] = tok.string
                elif tok.type == tokenize.NAME:
                    if tok.string == "def":
                        pending_def_line = tok.start[0] if async_line is None else async_line
                        async_line = None
                    elif tok.string == "async":
                        async_line = tok.start[0]
                    elif pending_def_line is not None:
                        def_lines.setdefault(tok.string, set()).add(pending_def_line)
                        pending_def_line = None
                    else:
                        async_line = None
                elif tok.type not in _C901_FILLER_TOKENS:
                    async_line = None
    except SyntaxError, tokenize.TokenError, UnicodeDecodeError, OSError:
        return {}, {}
    return comments, {name: frozenset(ls) for name, ls in def_lines.items()}


def _c901_comment_lines(path: Path) -> dict[int, str]:
    """C901 suppression comments in ``path`` keyed by line number.

    Tokenize (not substring search) so a `noqa: C901` quoted inside a
    docstring -- e.g. the rationale note in backfill_quotes_attribution.py --
    is not mistaken for a live suppression.

    The first half of :func:`_c901_scan`, which documents the memo and the
    error path (any tokenize/open failure reads as "no suppression").
    """
    return _c901_scan(path)[0]


@functools.cache
def _def_lines(src: str) -> dict[str, frozenset[int]]:
    """Function name -> line numbers of its ``def`` statement.

    Ruff anchors a function-level suppression on the ``def`` line, so this is
    the only place a well-placed ``# noqa: C901`` can live.

    S3: memoized per process by source text, keyed on an immutable value.
    The frozenset values cannot be mutated by callers holding a cached dict.

    static_checks_hot_legs S2: no longer on the sweep's path — that reads
    its def lines off the same tokens as the suppressions
    (:func:`_c901_scan`). This stays as the AST oracle `_c901_scan` is
    parity-tested against (tests/test_parity_harness.py).
    """
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    lines: dict[str, set[int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            lines.setdefault(node.name, set()).add(node.lineno)
    return {name: frozenset(ls) for name, ls in lines.items()}


def _strip_c901(src: str, comment_lines: dict[int, str]) -> str:
    """Neutralise C901 suppressions in ``src`` (comment tokens -> plain text).

    Works from COMMENT token positions rather than line regexes so inline
    suppressions survive the rewrite in valid Python.
    """
    out = src
    for lineno in sorted(comment_lines, reverse=True):
        lines = out.splitlines(keepends=True)
        target = lines[lineno - 1]
        stripped = _C901_DIRECTIVE_RE.sub("c901-swept", target, count=1)
        if stripped == target:
            stripped = _C901_FILE_NOQA_RE.sub("c901-swept", target, count=1)
        lines[lineno - 1] = stripped
        out = "".join(lines)
    return out


def _ruff_c901_findings(root: Path) -> dict[str, dict[str, int]]:
    """Run ruff's C901 over ``root``; return {relpath: {funcname: complexity}}."""
    try:
        proc = subprocess.run(  # noqa: S603  # sys.executable is absolute, fixed argv, no shell
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "--isolated",
                "--select",
                "C901",
                "--no-cache",
                "--output-format",
                "concise",
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        raise RuntimeError(f"ruff C901 sweep failed to run: {e}") from e

    # ruff exits 0 = clean, 1 = findings; >= 2 means the sweep itself failed
    # (syntax error in a target, bad invocation, ...). Swallowing that here
    # would make a broken sweep indistinguishable from "no findings".
    if proc.returncode not in (0, 1):
        stderr_tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
        raise RuntimeError(
            f"ruff C901 sweep failed (rc={proc.returncode}): {stderr_tail or 'no stderr'}"
        )

    found: dict[str, dict[str, int]] = {}
    for line in proc.stdout.splitlines():
        m = re.match(r"^(.+?):\d+:\d+: C901 `([^`]+)` is too complex \((\d+)", line)
        if not m:
            continue
        rel = str(Path(m.group(1)).resolve().relative_to(root.resolve()))
        found.setdefault(rel, {})[m.group(2)] = int(m.group(3))
    return found


def _c901_suppression_targets() -> tuple[Path, ...]:
    """Repo .py files carrying at least one C901 suppression.

    S3: per-process cache keyed by the *current* root. Tests (and future
    callers) may swap ``REPO_ROOT``, so a no-key global cache would serve
    one root's targets to another. The returned tuple is immutable.
    """
    return _suppression_targets_for_root(REPO_ROOT)


def _pruned_py_files(root: Path) -> Iterator[Path]:
    """``*.py`` files under ``root``, SKIP_DIRS never listed.

    S1 (static_checks_hot_legs, 2026-11-30): ``rglob`` followed by a
    parts filter enumerated 12,916 paths on the live tree to keep 729 —
    0.186 s per sweep, nearly all of it inside .venv and node_modules.
    Pruning ``dirnames`` skips those subtrees outright. Yielded sorted,
    so callers that report in walk order stay deterministic.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in filenames:
            if name.endswith(".py"):
                yield Path(dirpath) / name


def _may_carry_c901(path: Path) -> bool:
    """Cheap yes/no on whether ``path`` can hold a C901 suppression.

    A suppression comment carries the literal ``C901``, so a file whose
    bytes lack it is not a target and need not be tokenised. A NUL byte
    means the source is not ASCII-compatible (PEP 263: UTF-16/32 source),
    where the ASCII bytes of ``C901`` are interleaved with zeros — such a
    file is kept rather than guessed at. Unreadable files fall through
    too: :func:`_c901_scan` owns the error path and reads them as "no
    suppression", as it did before this prefilter existed.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return True
    return b"C901" in data or b"\x00" in data


@functools.cache
def _suppression_targets_for_root(root: Path) -> tuple[Path, ...]:
    """Cached inner leg of :func:`_c901_suppression_targets`.

    S1: the byte prefilter in :func:`_may_carry_c901` runs before any
    tokenising. On the live tree 616 of 729 files have no ``C901`` text
    and were tokenised for nothing (0.706 s of the sweep).
    """
    out: list[Path] = []
    for path in _pruned_py_files(root):
        if not _may_carry_c901(path):
            continue
        if _c901_comment_lines(path):
            out.append(path)
    return tuple(out)


def _c901_notes_for_file(
    rel: Path,
    defs: dict[str, frozenset[int]],
    live: dict[str, int],
    comment_lines: dict[int, str],
) -> tuple[list[str], int]:
    """Drift notes for one file, plus its file-level blanket count."""
    notes: list[str] = []
    placed: set[str] = set()
    blankets = 0
    for lineno, text in sorted(comment_lines.items()):
        if _C901_FILE_NOQA_RE.search(text):
            blankets += 1
            hidden = ", ".join(
                f"{k} {v}" for k, v in sorted(live.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            notes.append(
                f"  file-level blanket: hides {len(live)} function(s) ({hidden or 'none'})"
            )
            continue
        owners = [n for n, ls in defs.items() if lineno in ls]
        if not owners:
            owner = _enclosing_function(REPO_ROOT / rel, lineno)
            notes.append(
                f"  misplaced: {rel}:{lineno} {text.strip()!r} is not a def line"
                + (f" (inside {owner})" if owner else "")
            )
            continue
        placed.update(owners)
    for name in sorted(placed - set(live)):
        notes.append(f"  stale: {rel} {name!r} carries noqa: C901 but is under threshold")
    return notes, blankets


def check_dead_c901_noqa() -> tuple[list[str], list[str]]:
    """c901_complexity_debt S1: report C901 suppressions that no longer hold.

    Advisory. Returns ([], findings) so the drift is visible in every
    `make static-checks` run without gating the QA leg.
    """
    import tempfile

    targets = _c901_suppression_targets()
    if not targets:
        return [], []

    rels = [p.relative_to(REPO_ROOT) for p in targets]
    # S4: read each target once. `_strip_c901` used to re-read the same
    # file; on a C901-heavy tree that doubled file I/O.
    src_by_rel = {
        rel: (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace") for rel in rels
    }
    # wall_time_reclaim S6 / static_checks_hot_legs S2: one tokenise pass per
    # target yields both tables. The def lines used to come from a second,
    # `ast.parse` pass over the same source (1.31 s across the live
    # targets); `_def_lines` stays as the oracle this is parity-tested
    # against.
    scans = {rel: _c901_scan(REPO_ROOT / rel) for rel in rels}
    comment_lines_by_rel = {rel: scan[0] for rel, scan in scans.items()}
    defs = {rel: scan[1] for rel, scan in scans.items()}

    with tempfile.TemporaryDirectory(prefix="c901-sweep-") as tmp:
        root = Path(tmp)
        for rel in rels:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(
                _strip_c901(src_by_rel[rel], comment_lines_by_rel[rel]),
                encoding="utf-8",
            )
        try:
            stripped = _ruff_c901_findings(root)
        except RuntimeError as e:
            return [], [str(e)]

    advisory: list[str] = []
    blankets = 0
    for rel in sorted(rels, key=str):
        notes, count = _c901_notes_for_file(
            rel, defs[rel], stripped.get(str(rel), {}), comment_lines_by_rel[rel]
        )
        blankets += count
        if notes:
            advisory.append(f"{rel}: C901 suppression drift")
            advisory.extend(notes)

    if blankets:
        advisory.insert(0, f"C901 file-level blanket suppressions: {blankets}")
    advisory.append(
        f"c901-swept {len(rels)} file(s); {sum(len(v) for v in stripped.values())} function(s) over threshold"
    )
    return [], advisory


@functools.cache
def _enclosing_function(path: Path, lineno: int) -> str | None:
    """Name of the innermost function whose body covers ``lineno``, if any.

    S4: memoized by (path, lineno) — a misplaced suppression used to
    re-parse the whole file for every anchor it described.
    """
    import ast

    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError, OSError:
        return None
    best: tuple[int, str] | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        if node.lineno <= lineno <= end:
            if best is None or node.lineno > best[0]:
                best = (node.lineno, node.name)
    return best[1] if best else None


# Each check returns either:
#   list[str]             -> fatal failures only
#   (list[str], list[str]) -> (fatal, advisory). Advisory never affects exit code.
def check_data_format(py_scope: set[Path] | None = None) -> tuple[list[str], list[str]]:
    """S19: parquet(zstd) at rest + Arrow in flight (shrinking baselines)."""
    from helpers.validators.data_format_checks import check_data_format as _run

    if py_scope is None:
        py_scope = _DIRTY_PY_SCOPE
    return _run(py_scope)


# --- chain_tally_determinism S3: bare negated sort keys over .items() ------- #


def _is_items_call(node: ast.expr) -> bool:
    """True for ``<mapping>.items()`` call expressions."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "items"
        and not node.args
        and not node.keywords
    )


def check_bare_negated_sort_keys(scope: set[Path] | None = None) -> list[str]:  # noqa: C901
    """chain_tally_determinism S3: reject tally renders with hash-order ties.

    ``sorted(d.items(), key=lambda kv: -kv[1])`` sorts by count only; equal
    counts tie and render in dict iteration order, which varies with
    PYTHONHASHSEED (the proven stats-report flake). The deterministic shape
    adds a key tiebreak: ``key=lambda kv: (-kv[1], kv[0])``.

    AST scan (regexes miss multi-line lambdas). Scope: sorts whose FIRST
    positional is a ``<mapping>.items()`` call — single-field sorts of
    unique keys elsewhere are out of scope by proposal. Violating shapes
    (ocr_remediation F3 adjudication 2026-09-29, probe: 9 genuine sites,
    0 false positives):

    - a bare unary minus body (the original rule), and
    - ANY other single-field value sort — ``key=lambda kv: kv[1]`` with or
      without ``reverse=True`` ties identically; only the direction
      differs.

    Accepted scope, stated EXACTLY as the code accepts it (ocr review F8(2)):
    a literal ``kv[0]`` subscript is the only statically-provable key-field
    shape — a *derived* key body like ``kv[0].lower()`` or ``str(kv[0])`` is
    a Call and lands in the flagged branch (over-approximation, latent: no
    live sites; accept via the c901-suppression mechanism if one ever
    exists). Tuple-key bodies are trusted, not proven: the checker cannot
    verify the tuple's last element is unique per entry (ocr review F8(3)) —
    e.g. onager.py's ``(-len(kv[1]), min(kv[1]))`` IS deterministic because
    component min-ids are unique across disjoint groups, but only the author
    can see that. Single-field sorts of unique keys outside ``.items()``
    remain out of scope (#305 §5).

    A scope restricts to dirty files (dirty-gating); None falls back to
    the module-global _DIRTY_PY_SCOPE (itself None = full).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    if scope is not None:
        candidates = _scoped_py_files(scope, "helpers/", "app.py")
    else:
        candidates = [
            p
            for p in REPO_ROOT.rglob("*.py")
            if not any(part in SKIP_DIRS for part in p.parts)
            and p.relative_to(REPO_ROOT).as_posix().startswith(("helpers/", "app.py"))
        ]
    failures: list[str] = []
    ordered = sorted(candidates, key=str)
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "bare_negated_sort_findings"):
        return kernel.bare_negated_sort_findings([str(p) for p in ordered], str(REPO_ROOT))
    for py in ordered:
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:  # noqa: S110  # syntax leg owns the report
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _target_name(node.func) != "sorted":
                continue
            if not node.args or not _is_items_call(node.args[0]):
                continue
            key = next((kw for kw in node.keywords if kw.arg == "key"), None)
            if key is None or not isinstance(key.value, ast.Lambda):
                continue
            body = key.value.body
            rel = py.relative_to(REPO_ROOT).as_posix()
            if isinstance(body, ast.UnaryOp) and isinstance(body.op, ast.USub):
                failures.append(
                    f"{rel}:{node.lineno}: sorted(<dict>.items(), key=…) with a bare "
                    "negated field ties render in PYTHONHASHSEED order — add a name "
                    "tiebreak: key=lambda kv: (-kv[1], kv[0])"
                )
            elif isinstance(body, ast.Tuple):
                continue  # deterministic by construction
            elif (
                isinstance(body, ast.Subscript)
                and isinstance(body.slice, ast.Constant)
                and body.slice.value == 0
            ):
                continue  # keyed on the unique key field — no ties possible
            else:
                # direction-aware hint (ocr review F8(1)): suggesting the
                # negated form for an ascending sort would silently invert it
                descending = any(
                    kw.arg == "reverse" and getattr(kw.value, "value", True) is True
                    for kw in node.keywords
                )
                hint = (
                    "key=lambda kv: (-kv[1], kv[0])"
                    if descending
                    else "key=lambda kv: (kv[1], kv[0])"
                )
                failures.append(
                    f"{rel}:{node.lineno}: sorted(<dict>.items(), key=…) with a "
                    f"single value field ({'descending' if descending else 'ascending'}) "
                    "ties render in PYTHONHASHSEED order — add a name tiebreak: "
                    f"{hint}"
                )
    return failures


def _target_name(func: ast.expr) -> str | None:
    """``sorted``/``x.sorted`` → 'sorted'; anything else → None-ish id."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


# --- noqa_in_sql_literal_lint: a suppression must never become query text --- #

_SQL_EXEC_METHODS = {"execute", "executemany", "executescript"}
_NOQA_IN_LITERAL_RE = re.compile(r"#\s*noqa\b")
# Cheap necessary-condition prefilter (S6: keeps this family off the
# fast-leg critical path). A finding needs BOTH a directive and a SQL
# execute call in the file, so either test failing means no parse: 237 of
# 493 repo files survive, 6.8s -> 1.0s. Sound because the precise check
# below is a strict subset of the two conditions.
_SQL_EXEC_CALL_RE = re.compile(r"\.(?:execute|executemany|executescript)\s*\(")


def _noqa_inside_string_tokens(source: str) -> list[int]:
    """Lines (relative to `source`) where `# noqa` sits inside a string literal.

    tokenize is load-bearing, not incidental. A grep cannot tell a literal
    from a comment, and `ast.get_source_segment` cannot either: for
    implicitly concatenated literals the segment spans first quote to
    last, so it swallows the REAL comment sitting between the parts —
    which is exactly the house placement for a multi-part SQL string
    (`execute("SELECT … "  # noqa: S608` / `"WHERE …", params)`). tokenize
    labels that `COMMENT` and only a genuine in-literal directive
    literal, which is the distinction the whole check rests on.

    PEP 701 (3.12+) means an f-string is NOT one STRING token: the literal
    chunks arrive as FSTRING_MIDDLE between FSTRING_START/END. Matching
    STRING alone would report 0 findings on every f-string — a vacuous
    pass, the exact failure mode this family exists to catch. Hence the
    FSTRING/TSTRING literal types are included alongside STRING.
    """
    literal_types = {tokenize.STRING}
    for name in ("FSTRING_MIDDLE", "TSTRING_MIDDLE"):
        ttype = getattr(tokenize, name, None)
        if ttype is not None:
            literal_types.add(ttype)
    hits: list[int] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type not in literal_types or not _NOQA_IN_LITERAL_RE.search(tok.string):
                continue
            first = tok.start[0]
            body = tok.string.split("\n")
            for off in range(len(body)):
                if _NOQA_IN_LITERAL_RE.search(body[off]):
                    hits.append(first + off)
    except tokenize.TokenError, IndentationError, SyntaxError:
        return hits  # malformed segment: the syntax leg owns the report
    return hits


def _node_segment(src_lines: list[bytes], node: ast.expr) -> str | None:
    """Exact source text of `node`, sliced from pre-split UTF-8 lines.

    Replaces `ast.get_source_segment`, which re-splits the WHOLE source on
    every call (`_splitlines_no_ff`) — O(n²) across a file's execute calls,
    and the single largest cost in this family before the fix. col_offset
    is a UTF-8 *byte* offset, so the slicing is done in bytes rather than
    str, which keeps non-ASCII SQL text exact instead of merely usually
    right.
    """
    lineno = getattr(node, "lineno", None)
    end_lineno = getattr(node, "end_lineno", None)
    if lineno is None or end_lineno is None or end_lineno > len(src_lines):
        return None
    col = node.col_offset
    end_col = node.end_col_offset
    if end_lineno == lineno:
        return src_lines[lineno - 1][col:end_col].decode("utf-8", errors="replace")
    parts = [src_lines[lineno - 1][col:], *src_lines[lineno : end_lineno - 1]]
    parts.append(src_lines[end_lineno - 1][:end_col])
    return b"".join(parts).decode("utf-8", errors="replace")


def _sql_literal_noqa_findings(py: Path) -> list[str]:
    """Findings for one file: a suppression directive inside a string passed
    to a SQL execute call. Split out of the family body for C901 headroom."""
    try:
        src = py.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    # Cheap necessary-condition prefilter — see _SQL_EXEC_CALL_RE. A finding
    # needs BOTH a directive and a SQL execute call in the file.
    if "noqa" not in src or not _SQL_EXEC_CALL_RE.search(src):
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError:  # noqa: S110  # syntax leg owns the report
        return []
    src_lines = src.encode("utf-8").splitlines(keepends=True)
    rel = py.relative_to(REPO_ROOT).as_posix()
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = _target_name(node.func)
        if method not in _SQL_EXEC_METHODS:
            continue
        for arg in (*node.args, *(kw.value for kw in node.keywords)):
            seg = _node_segment(src_lines, arg)
            if not seg or "# noqa" not in seg:
                continue
            for off in _noqa_inside_string_tokens(seg):
                # `off` is 1-based within the ARG's own text, so it rebases
                # on the argument's line — not the call's, which differs
                # whenever the arg is not on the `execute(` line (the
                # single-line `con.execute(f"""…directive…""")` shape).
                line = getattr(arg, "lineno", node.lineno) + off - 1
                out.append(
                    f"{rel}:{line}: `# noqa` inside a string literal passed to "
                    f"{method}() — it becomes query text (SQL engines reject it), "
                    "not a suppression; move it after the closing quotes"
                )
    return out


def check_noqa_in_sql_literal(
    scope: set[Path] | None = None,
) -> tuple[list[str], list[str]]:
    """noqa_in_sql_literal_lint S2: a `# noqa` inside a SQL string literal is
    query text, not a suppression.

    Blocking. The defect is silent — ruff correctly ignores an inert
    directive inside a literal (so it re-reports S608, correctly), but
    nothing in the QA chain says the STRING is now corrupt. It was live in
    the gate_query_sql_fragment_registry arc and caught by hand: the text
    reached DuckDB, which rejects it (`ParserException` near `"#"`).

    Only direct arguments are resolved; `sql = f"…"; con.execute(sql)` is
    dataflow and out of scope (proposal §3.3).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    files = _scoped_py_files(scope) if scope is not None else _walk(REPO_ROOT, ".py")
    ordered = sorted(files, key=str)
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "sql_literal_noqa_findings"):
        return (
            kernel.sql_literal_noqa_findings(
                [str(p) for p in ordered],
                [p.relative_to(REPO_ROOT).as_posix() for p in ordered],
            ),
            [],
        )
    failures: list[str] = []
    for py in ordered:
        failures.extend(_sql_literal_noqa_findings(py))
    return failures, []


# --- sqlite_residue_census_sweep S2: DuckDB-cutover residue idioms ---------- #

_SQLISH_RE = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|WITH|CREATE\s+(?:TABLE|INDEX|VIEW))\b",
    re.IGNORECASE,
)
# E5: SQLite's 2-arg scalar min()/max() has no DuckDB form (BinderException
# under GROUP BY; sqlite 3.50.4 has no least/greatest) — dual-engine SQL
# must use CASE pairs.
_SQL_2ARG_MINMAX_RE = re.compile(r"\b(?:min|max)\s*\([^()]*,[^()]*\)", re.IGNORECASE)
# The parameterized inequality defect (`IS NOT ?`) is a ParserException on
# DuckDB; the dual-engine form is `IS DISTINCT FROM ?`.
_SQL_IS_NOT_PARAM_RE = re.compile(r"\bIS\s+NOT\s+(?:\?|:\w+|\$\d+)", re.IGNORECASE)
_DEFER_FK_RE = re.compile(r"defer_foreign_keys", re.IGNORECASE)
# A defer_foreign_keys is legal only on an sqlite-gated path; the window
# accepts the observed gate idioms (engine conditional / sqlite3 type test /
# driver import) near the pragma.
_FK_GATE_RE = re.compile(
    r"(?:\bis_sqlite\b|\bis_duckdb_conn\b|engine\s*==\s*[\"']sqlite[\"']"
    r"|isinstance\([^)]*sqlite3\.Connection|import sqlite3|sqlite3\.connect)",
    re.IGNORECASE,
)
_FK_GATE_WINDOW = 6  # lines of context each side of the pragma
_HELPERS_IMPORT_RE = re.compile(r"^(?:from|import)\s+helpers[\.\s]", re.MULTILINE)
_SYS_PATH_INSERT_RE = re.compile(r"^\s*sys\.path\.insert", re.MULTILINE)
# S7: the only three regexes that can actually produce a (b)/(c)/(d) finding.
# A file whose raw source and decoded string tokens contain none of them cannot
# yield one, so ast.parse + ast.walk can be skipped entirely.
_SQL_DEFECT_RES = (_SQL_2ARG_MINMAX_RE, _SQL_IS_NOT_PARAM_RE, _DEFER_FK_RE)
# Every defect pattern contains one of these fragments (case-insensitive
# like the patterns themselves) — a cheap trigger run on the whole open
# run before the three patterns confirm.
_TOKEN_FRAGMENT_RE = re.compile(r"(?:min|max|IS\s+NOT|defer_)", re.IGNORECASE)
# Tokens that can sit between two pieces of one implicit-concatenation run
# without being part of the expression — the AST merges across them.
_RUN_FILLER_TOKENS = frozenset({tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT})
_STRING_PREFIX_RE = re.compile(r"[a-zA-Z]*")
_FSTRING_OPENER_RE = re.compile("([fFrRtT]*)(\"\"\"|'''|\"|')")
_FSTRING_CLOSER_RE = re.compile("\"\"\"|'''|\"|'")
_SIMPLE_ESCAPES = {
    "\\": "\\",
    "'": "'",
    '"': '"',
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
}
# One escape sequence of a non-raw str literal: \xHH, 1-3 octal digits,
# \uHHHH, \UHHHHHHHH, \N{NAME}, a simple escape, or a backslash-newline
# (line join). Any other backslash pair is not matched and stays as written,
# which is what CPython does with an unknown escape.
_ESCAPE_RE = re.compile(
    r"\\(?:x[0-9a-fA-F]{2}|[0-7]{1,3}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}"
    r"|N\{[^}]*\}|\\|'|\"|a|b|f|n|r|t|v|\n)"
)


def _unescape(text: str) -> str:
    """Decode the escape sequences of one NON-raw string piece.

    CPython's rules for a str literal. Raises ValueError / KeyError for
    input CPython rejects at parse time (a malformed ``\\N{}`` name, a code
    point past U+10FFFF); callers turn that into "candidate".
    """

    def one(m: re.Match[str]) -> str:
        e = m.group(0)[1:]
        c = e[0]
        if c == "N":
            return unicodedata.lookup(e[2:-1])
        if c in "xuU":
            return chr(int(e[1:], 16))
        if c in "01234567":
            return chr(int(e, 8))
        if c == "\n":
            return ""
        return _SIMPLE_ESCAPES[c]

    return _ESCAPE_RE.sub(one, text)


def _string_token_piece(text: str) -> str | None:
    """Runtime value of one STRING token, or None when not modelled.

    Bytes literals return ``""`` — they can never be part of a str Constant
    (implicit concatenation may not mix the two).
    """
    m = _STRING_PREFIX_RE.match(text)
    letters = m.group(0).lower() if m else ""
    if "f" in letters or "t" in letters:
        return None  # a pre-3.12 tokenizer's f/t-string: not modelled
    if "b" in letters:
        return ""
    rest = text[len(letters) :]
    quote = rest[:3] if rest[:3] in ('"""', "'''") else rest[:1]
    body = rest[len(quote) : -len(quote)]
    if "r" in letters or "\\" not in body:
        return body
    try:
        return _unescape(body)
    except ValueError, KeyError:
        return None


def _middle_piece(text: str, prefix: str) -> str | None:
    """Runtime value of one FSTRING_MIDDLE / TSTRING_MIDDLE chunk.

    ``prefix`` is the lowercased prefix of the f/t-string the chunk sits in
    (``f_stack`` in the caller). The tokenizer has already turned ``{{`` and
    ``}}`` into brace characters, so the chunk text is the literal text.
    """
    if "r" in prefix or "\\" not in text:
        return text
    try:
        return _unescape(text)
    except ValueError, KeyError:
        return None


def _residue_token_value(tok: tokenize.TokenInfo, f_stack: list[str]) -> tuple[str | None, str]:
    """(value, kind) for one token in the prefilter's model.

    ``kind`` is ``"piece"`` for string-ish tokens (``value`` their runtime
    value, or None when the token is not one of the modelled shapes — the
    caller must answer "candidate"), ``"filler"`` for tokens that are
    skipped without ending an implicit-concatenation run, ``"break"``
    otherwise. START/END tokens push/pop ``f_stack`` in place and decode
    to ``""`` (a bytes piece does too — it can never join a str Constant).
    """
    name = tokenize.tok_name.get(tok.type, "")
    if name in ("FSTRING_START", "TSTRING_START"):
        m = _FSTRING_OPENER_RE.fullmatch(tok.string)
        if m is None:
            return None, "piece"
        f_stack.append(m.group(1).lower())
        return "", "piece"
    if name in ("FSTRING_END", "TSTRING_END"):
        if _FSTRING_CLOSER_RE.fullmatch(tok.string) is None:
            return None, "piece"
        if f_stack:
            f_stack.pop()
        return "", "piece"
    if name in ("FSTRING_MIDDLE", "TSTRING_MIDDLE"):
        return _middle_piece(tok.string, f_stack[-1] if f_stack else ""), "piece"
    if tok.type == tokenize.STRING:
        return _string_token_piece(tok.string), "piece"
    if name.startswith(("FSTRING", "TSTRING")):
        return None, "piece"
    return None, "filler" if tok.type in _RUN_FILLER_TOKENS else "break"


def _raw_source_has_residue_candidate(src: str) -> bool:
    """S7 cheap prefilter: could ``src`` hide a residue-idiom finding?

    True whenever some str Constant of the AST could match one of
    ``_SQL_DEFECT_RES``; False only when none can, so ``ast.parse`` and the
    walk can be skipped. A False is a claim about the AST, so the token model
    has to cover everything the parser does to string literals:

    * a piece's value is its text with escape sequences decoded (raw pieces
      are not decoded) — ``"\\x3f"`` is ``?``;
    * adjacent pieces form ONE Constant: plain strings and field-less
      f/t-strings concatenate, also across comments and blank lines inside
      brackets; a replacement field ends the run (``f"IS NOT {y}" "?"`` is
      two Constants), as does any other token.

    static_checks_hot_legs S3 (2026-11-30): the first version reset its run
    at every FSTRING token, regex-checked FSTRING_MIDDLE text raw, decoded
    only a token that already showed a fragment, and looked for that
    fragment in single pieces — so an escape-encoded pattern was invisible
    (123 of 135 such cases in a seeded differential fuzz), and so was one
    whose fragment straddled two literals (``"SELECT mi" "n(a, b)"``). A
    token outside the shapes above answers True, as do tokenize failures:
    ``ast.parse`` stays the authority.
    """
    if any(rx.search(src) for rx in _SQL_DEFECT_RES):
        return True
    # Decoded text of the open run, from its first piece: a fragment itself
    # can be split across pieces (`"SELECT mi" "n(a, b)"`, or an f-string
    # middle cut at a `\N{...}`), so the trigger below reads the whole run.
    pending = ""
    f_stack: list[str] = []  # prefixes of the f/t-strings currently open
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            piece, kind = _residue_token_value(tok, f_stack)
            if kind == "break":
                pending = ""
                continue
            if kind == "filler":
                continue
            if piece is None:
                return True  # string-ish, but not one of the modelled shapes
            pending += piece
            # One cheap trigger per piece; the three patterns confirm.
            if _TOKEN_FRAGMENT_RE.search(pending) and any(
                rx.search(pending) for rx in _SQL_DEFECT_RES
            ):
                return True
    except IndentationError, SyntaxError, ValueError, tokenize.TokenError:
        return True
    return False


def _sql_string_literals(tree: ast.AST) -> list[ast.Constant]:
    """SQL-bearing string constants of one parsed file, docstrings excluded.

    Shared by the residue (S2) and dialect-trap (S1) legs so a file is
    parsed ONCE per walk (I9): comments never enter the tree and docstrings
    (formula prose, pragma-history notes) are dropped by node id.
    """
    docstrings: set[int] = set()
    string_nodes: list[ast.Constant] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            body = n.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            string_nodes.append(n)
    return [n for n in string_nodes if id(n) not in docstrings]


def _residue_findings_from_src(
    py: Path, src: str, rel: str, literals: list[ast.Constant] | None
) -> list[str]:
    """Residue findings from an already-read source + collected literals.

    ``literals is None`` means the file was not parsed (prefilter miss or
    SyntaxError): only the source-level (a) check runs, matching the
    standalone leg's early returns.
    """
    out: list[str] = []
    # (a) E2: a REPO_ROOT sys.path.insert must precede the first helpers.*
    # import — direct CLI runs die with ModuleNotFoundError otherwise.
    hm = _HELPERS_IMPORT_RE.search(src)
    sm = _SYS_PATH_INSERT_RE.search(src)
    if hm and sm and hm.start() < sm.start():
        line = src[: hm.start()].count("\n") + 1
        out.append(
            f"{rel}:{line}: `from/import helpers` appears ABOVE the REPO_ROOT "
            "sys.path.insert — direct CLI runs die with ModuleNotFoundError "
            "(fold_identifiers E2); move the insert to the top of the module"
        )
    # (b)/(c)/(d) run over AST string constants — comments never enter the
    # tree, and docstrings (formula prose, pragma-history notes) are
    # excluded by the collector, so `max(|q|, |e|)` in a docstring cannot
    # false-positive.
    if literals is None:
        return out
    src_lines = src.splitlines()
    for node in literals:
        value = node.value
        if not isinstance(value, str):
            continue  # collector admits only str Constants; narrow for ty
        base_line = node.lineno - 1
        if _DEFER_FK_RE.search(value):
            # (d) seeders E-class: the pragma on the DuckDB funnel conn is a
            # ParserException; only an sqlite-gated context may issue it.
            window = "\n".join(
                src_lines[max(0, base_line - _FK_GATE_WINDOW) : base_line + _FK_GATE_WINDOW + 1]
            )
            if not _FK_GATE_RE.search(window):
                out.append(
                    f"{rel}:{node.lineno}: PRAGMA defer_foreign_keys outside an "
                    "sqlite-gated context — DuckDB rejects the pragma "
                    "(ParserException); gate it on the engine or drop it"
                )
        if not _SQLISH_RE.search(value):
            continue
        for m in _SQL_2ARG_MINMAX_RE.finditer(value):
            line = base_line + value[: m.start()].count("\n") + 1
            out.append(
                f"{rel}:{line}: 2-argument scalar min()/max() inside a SQL "
                "literal — DuckDB has no 2-arg form (E5 BinderException; "
                "sqlite 3.50.4 lacks least/greatest); use CASE pairs"
            )
        for m in _SQL_IS_NOT_PARAM_RE.finditer(value):
            line = base_line + value[: m.start()].count("\n") + 1
            out.append(
                f"{rel}:{line}: bare `IS NOT ?` in a SQL literal — the "
                "dual-engine form is `IS DISTINCT FROM ?` (ParserException "
                "on DuckDB)"
            )
    return out


def _residue_idiom_findings(py: Path) -> list[str]:
    """Per-file findings for the census S2 leg (all four idioms)."""
    try:
        src = py.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rel = py.relative_to(REPO_ROOT).as_posix()
    # The leg's own definition site cites every pattern below (finding
    # messages / regex literals) — exempt it or the leg self-flags forever.
    if rel == "helpers/validators/static_checks.py":
        return []
    literals: list[ast.Constant] | None = None
    # S7: skip ast.parse + the walk for the ~75% of helper files that contain
    # no candidate idiom at all (was a coarse SELECT/INSERT/... prefilter).
    if _raw_source_has_residue_candidate(src):
        try:
            literals = _sql_string_literals(ast.parse(src))
        except SyntaxError:  # noqa: S110  # the syntax leg owns the report
            literals = None
    return _residue_findings_from_src(py, src, rel, literals)


#: (path, mtime_ns, size) fingerprint -> (residue, dialect) findings. The
#: two public legs share ONE walk per unchanged tree (I9); the fingerprint
#: keeps a rewritten fixture file from reading a stale entry.
_SQL_LITERAL_LEG_CACHE: dict[tuple, tuple[list[str], list[str]]] = {}


def _leg_scope_files(scope: set[Path] | None) -> list[Path]:
    """Sorted .py files under review (the whole ``helpers/`` tree by default)."""
    if scope is None:
        files = _walk(REPO_ROOT / "helpers", ".py")
    else:
        files = [p for p in scope if p.suffix == ".py"]
    return sorted(files, key=str)


def _legs_cache_key(files: list[Path]) -> tuple:
    """``(repo root, (path, mtime_ns, size) per file)`` — the memo key."""
    fingerprint: list[tuple] = []
    for py in files:
        try:
            st = py.stat()
        except OSError:
            continue
        fingerprint.append((str(py), st.st_mtime_ns, st.st_size))
    return (str(REPO_ROOT), tuple(fingerprint))


def _leg_wants(src: str) -> tuple[bool, bool, bool]:
    """``(raw residue candidate, residue leg, dialect leg)`` prefilters for
    one source; each leg keeps its own prefilter so findings match the
    standalone functions. The candidate is returned so the caller does not
    tokenize the source a second time."""
    residue_candidate = _raw_source_has_residue_candidate(src)
    residue_wants = residue_candidate or bool(_HELPERS_IMPORT_RE.search(src))
    dialect_wants = bool(
        _DIALECT_TRAP_TRIGGER_SQLISH_RE.search(src)
        and (_DIALECT_TRAP_TRIGGER_IS_RE.search(src) or _DIALECT_TRAP_TRIGGER_MISC_RE.search(src))
    )
    return residue_candidate, residue_wants, dialect_wants


def _sql_literal_legs(scope: set[Path] | None = None) -> tuple[list[str], list[str]]:  # noqa: C901  # shared prefilters + Rust/Python parse lanes
    """One walk, one parse per file, feeding BOTH SQL-literal legs (I9).

    The residue (S2) and dialect-trap (S1) legs each read + parsed the same
    helpers/ tree; here a file is read and parsed once and both classifiers
    run on the shared AST. Each leg keeps its own prefilter and exemptions,
    so the findings are identical to the standalone functions -- those
    remain the per-file entry points the tests seed. The pair of results is
    memoized per file fingerprint so the two public legs share one walk.
    """
    files = _leg_scope_files(scope)
    key = _legs_cache_key(files)
    cached = _SQL_LITERAL_LEG_CACHE.get(key)
    if cached is not None:
        return cached
    kernel = _py_scan_kernel()
    fast_literals: dict[str, list] = {}
    if kernel is not None and hasattr(kernel, "sql_string_literals"):
        import types

        # Parse ALL candidate files in one Rust call (rayon). The (b)-(d) and
        # dialect regexes stay in Python on these (value, lineno) pairs, so
        # findings are line-for-line identical to the ast.Constant path.
        fast_literals = {
            str(p): [types.SimpleNamespace(value=value, lineno=lineno) for value, lineno in pairs]
            for p, pairs in zip(
                files,
                kernel.sql_string_literals([str(p) for p in files]),
                strict=True,
            )
        }
    kernel = _py_scan_kernel()
    fast_candidates: dict[str, bool] = {}
    if kernel is not None and hasattr(kernel, "residue_candidates"):
        fast_candidates = {
            str(p): bool(flag)
            for p, flag in zip(
                files, kernel.residue_candidates([str(p) for p in files]), strict=True
            )
        }
    residue: list[str] = []
    dialect: list[str] = []
    for py in files:
        try:
            src = py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = py.relative_to(REPO_ROOT).as_posix()
        if rel == "helpers/validators/static_checks.py":
            continue  # defines every pattern: self-flagging exemption
        # one prefilter call per file: it tokenizes the whole source
        if fast_candidates:
            residue_candidate = fast_candidates[str(py)]
            residue_wants = residue_candidate or bool(_HELPERS_IMPORT_RE.search(src))
            dialect_wants = bool(
                _DIALECT_TRAP_TRIGGER_SQLISH_RE.search(src)
                and (
                    _DIALECT_TRAP_TRIGGER_IS_RE.search(src)
                    or _DIALECT_TRAP_TRIGGER_MISC_RE.search(src)
                )
            )
        else:
            residue_candidate, residue_wants, dialect_wants = _leg_wants(src)
        if not (residue_wants or dialect_wants):
            continue
        if fast_literals:
            literals = fast_literals[str(py)]
        else:
            try:
                tree = ast.parse(src)
            except SyntaxError:  # noqa: S110  # the syntax leg owns the report
                continue
            literals = _sql_string_literals(tree)
        if residue_wants:
            # standalone parity: (b)-(d) only run when the RAW prefilter
            # matched -- a helpers-import-only file yields just (a)
            residue.extend(
                _residue_findings_from_src(py, src, rel, literals if residue_candidate else None)
            )
        if dialect_wants:
            dialect.extend(_dialect_findings_from_src(rel, literals))
    result = (residue, dialect)
    _SQL_LITERAL_LEG_CACHE.clear()  # one tree per process: bounded by design
    _SQL_LITERAL_LEG_CACHE[key] = result
    return result


def check_sqlite_residue_idioms(scope: set[Path] | None = None) -> list[str]:
    """sqlite_residue_census_sweep S2: static leg for the DuckDB-cutover
    residue idioms so the class cannot regrow. Blocking — each idiom was a
    live runtime crash during the 2026-11-25 maint chain and was found only
    by running it. Scope: helpers/ (the sweep's domain)."""
    return _sql_literal_legs(scope)[0]


# --- sql_lint_fuzz S1: DuckDB dialect traps in SQL literals ---------------- #

# Each rule seeds one LIVE trap that only runtime caught (the 2026-11-28
# SQL gates arc plus the 2026-12-02 read-pushdown arc). Traps that are
# deliberately NOT lintable here, recorded so nobody re-derives them:
#   - mirror-edge dedupe needs UNION not UNION ALL (structural — needs the
#     join shape, not the text),
#   - registered-CTE base-column re-projection (same),
#   - CASE-swapped join keys collapsing the hash join (perf heuristics,
#     not a correctness trap),
#   - fetchall() on a reused DuckDBPyConnection leaving an unfinished
#     result → next execute raises ResourceInUseException (flow-sensitive,
#     Python-level — not a SQL-text rule).
_DIALECT_TRAP_ALLOWLIST: dict[str, tuple[str, ...]] = {
    # engine-branched DuckDB-only upsert: IS NOT against excluded.* is the
    # correct form there and the lint cannot see the engine context
    # (helpers/graph/embeddings.py:416).
    "helpers/graph/embeddings.py": ("IS NOT excluded.",),
}

# `IS`/`IS NOT` with a column/expression operand — DuckDB 2.0.1 raises
# ParserException; the dual-engine forms are `=` and `IS [NOT] DISTINCT
# FROM`. Safe shapes excluded by the lookahead: IS NULL, IS [NOT] NULL,
# IS [NOT] DISTINCT FROM, and parameter placeholders (`IS ?` is the
# residue family's (c) rule, plain `IS ?` stays theirs).
# Case-SENSITIVE on purpose: repo SQL style is uppercase keywords, and the
# 2026-12-02 census showed the case-insensitive shape flags 66 English-prose
# sites (LLM prompts, help= strings, SQL comments) in one class — every
# real trap landed with uppercase IS.
_SQL_IS_COL_RE = re.compile(
    r"\bIS\s+NOT\s+(?!NULL\b|DISTINCT\b|\?|:\w+|\$\d+)"
    r"|\bIS\s+(?!NOT\b|NULL\b|DISTINCT\b|\?|:\w+|\$\d+)"
)
# DuckDB has no btrim (sqlite/PG spellings); the 2-arg trim(x, chars) form
# is the dual-engine one. RE2 btrim absent, mirrors sqlite's trim().
_SQL_BTRIM_RE = re.compile(r"\bbtrim\s*\(", re.IGNORECASE)
# `= ANY(?)` with a bound LIST param raises on DuckDB; the portable form
# is the IN-builder. Only bare placeholders fire — scalar-subquery ANY
# stays legal.
_SQL_ANY_PARAM_RE = re.compile(r"\bANY\s*\(\s*(?:\?|:\w+|\$\d+)\s*\)", re.IGNORECASE)
# duckdb_databases() renamed file_path → path (DuckDB 2.0): a ~120-char
# window on EITHER side of the call catches both the dot form
# (duckdb_databases().file_path) and the SELECT-list form.
_SQL_DUCKDB_DB_FILEPATH_RE = re.compile(
    r"duckdb_databases\s*\([^)]*\)(?:[^;]|$){0,120}?\bfile_path\b"
    r"|\bfile_path\b(?:[^;]|$){0,120}?duckdb_databases\s*\([^)]*\)",
    re.IGNORECASE | re.DOTALL,
)
# Unquoted reserved keyword `symmetric` as a GROUP BY / ORDER BY identifier
# raises on DuckDB (ParserException); quote it ("symmetric") or rename.
_SQL_SYMMETRIC_IDENT_RE = re.compile(
    r"\b(?:group\s+by|order\s+by)\b[^;,()]{0,80}?\bsymmetric\b",
    re.IGNORECASE,
)
# Cheap raw-source OR-triggers before ast.parse (S7 trick from the residue
# family): every rule needs one of these fragments in the file. The IS
# trigger is case-SENSITIVE to mirror the case-sensitive rule — a
# case-insensitive trigger pays ast.parse for nearly every prose-bearing
# file (the 2026-12-02 census class), ~2.8s of wall for zero findings.
_DIALECT_TRAP_TRIGGER_IS_RE = re.compile(r"\bIS\b")
_DIALECT_TRAP_TRIGGER_MISC_RE = re.compile(
    r"\bbtrim\b|\bANY\s*\(|duckdb_databases|\bsymmetric\b", re.IGNORECASE
)
# And a raw SQL-shape gate: a file that never writes a SQL keyword cannot
# carry a SQL-literal trap, no matter how many uppercase `IS` its prose has.
_DIALECT_TRAP_TRIGGER_SQLISH_RE = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.IGNORECASE
)


def _dialect_findings_from_src(rel: str, literals: list[ast.Constant]) -> list[str]:
    """Dialect-trap findings from already-collected literals (five rules)."""
    allowlist = _DIALECT_TRAP_ALLOWLIST.get(rel, ())
    out: list[str] = []
    for node in literals:
        value = node.value
        if not isinstance(value, str):
            continue  # collector admits only str Constants; narrow for ty
        if not _SQLISH_RE.search(value):
            continue
        base_line = node.lineno - 1
        for pattern, message in (
            (
                _SQL_IS_COL_RE,
                "`IS`/`IS NOT` against a column or expression in a SQL "
                "literal — DuckDB raises ParserException; the dual-engine "
                "forms are `=` and `IS [NOT] DISTINCT FROM`",
            ),
            (
                _SQL_BTRIM_RE,
                "btrim() in a SQL literal — DuckDB has no btrim; use the 2-arg trim(x, chars)",
            ),
            (
                _SQL_ANY_PARAM_RE,
                "= ANY(<param>) with a bound placeholder in a SQL literal — "
                "DuckDB rejects list params on ANY; use the IN-builder",
            ),
            (
                _SQL_DUCKDB_DB_FILEPATH_RE,
                "duckdb_databases().file_path — the column is named `path` "
                "on DuckDB 2.0 (file_path was retired)",
            ),
            (
                _SQL_SYMMETRIC_IDENT_RE,
                "unquoted reserved keyword `symmetric` as a GROUP BY/ORDER "
                "BY identifier — DuckDB raises ParserException; quote it or "
                "rename the column",
            ),
        ):
            for m in pattern.finditer(value):
                window = value[m.start() : m.end() + 40]
                if any(fragment in window for fragment in allowlist):
                    continue
                line = base_line + value[: m.start()].count("\n") + 1
                out.append(f"{rel}:{line}: {message}")
    return out


def _sql_dialect_trap_findings(py: Path) -> list[str]:
    """Per-file findings for the S1 dialect-trap leg (five rules)."""
    try:
        src = py.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rel = py.relative_to(REPO_ROOT).as_posix()
    # This module defines every pattern below — exempt it or the leg
    # self-flags forever (same law as the residue family).
    if rel == "helpers/validators/static_checks.py":
        return []
    if not (
        _DIALECT_TRAP_TRIGGER_SQLISH_RE.search(src)
        and (_DIALECT_TRAP_TRIGGER_IS_RE.search(src) or _DIALECT_TRAP_TRIGGER_MISC_RE.search(src))
    ):
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError:  # noqa: S110  # the syntax leg owns the report
        return []
    return _dialect_findings_from_src(rel, _sql_string_literals(tree))


def check_sql_dialect_traps(scope: set[Path] | None = None) -> list[str]:
    """sql_lint_fuzz S1: static leg for the DuckDB dialect traps that only
    runtime caught, so the class cannot regrow. Blocking — each rule seed
    was a live ParserException/BinderException during the 2026-11-28 gates
    arc or the 2026-12-02 read-pushdown arc. Scope: helpers/ (dual-engine
    SQL lives there; test fixtures are engine-pinned by design)."""
    return _sql_literal_legs(scope)[1]


# --- ontology_governance S0: master-doc roster drift ----------------------- #

ONTOLOGY_DOC = Path("doc/design/ontology.md")

_ROSTER_RE = re.compile(r"<!--\s*roster:\s*(\w+)\s*-->(.*?)<!--\s*/roster\s*-->", re.DOTALL)
_ROSTER_ITEM_RE = re.compile(r"^\s*-\s+(\S+)\s*$", re.MULTILINE)


def parse_roster_blocks(text: str) -> dict[str, set[str]]:
    """Extract ``<!-- roster: name -->`` blocks → {name: set(items)}.

    Items are the first token of each bullet line between the markers;
    prose inside the block is ignored.
    """
    blocks: dict[str, set[str]] = {}
    for match in _ROSTER_RE.finditer(text):
        items = set(_ROSTER_ITEM_RE.findall(match.group(2)))
        blocks.setdefault(match.group(1), set()).update(items)
    return blocks


def roster_registry_sources() -> dict[str, set[str]]:
    """Gated rosters → their code registries.

    Local imports: database_integrity_check imports CANONICAL_EVENT_TYPES
    from this module (module-level import would be circular), and its own
    imports are light. Edge vocabulary truth is _KNOWN_EDGE_TYPES (19 after
    the 2026-10-19 part_of/has_company retirement; was 21) — query.py's
    EDGE_REGISTRY is the DuckDB-materialized SUBSET, not the vocabulary.
    """
    from helpers.core.vocab import (
        CONCEPT_STATUS_VALUES,
        IDENTIFIER_TYPE_VALUES,
        MATCH_TYPE_VALUES,
        SOURCE_TIER_VALUES,
    )
    from helpers.graph.hyperedge_types import HYPEREDGE_TYPES
    from helpers.misc.database_integrity_check import _KNOWN_EDGE_TYPES

    return {
        "edge_types": set(_KNOWN_EDGE_TYPES),
        "canonical_event_types": set(CANONICAL_EVENT_TYPES),
        # merger_demerger_hyperedges S1: the hyperedge families the
        # incidence store may carry (hyper_edges.edge_type has NO DDL
        # CHECK — the vocabulary is code-side and doc-gated here).
        "hyperedge_types": set(HYPEREDGE_TYPES),
        # ontology_governance #244c: DDL CHECK enums join the gated rosters
        "match_type_values": set(MATCH_TYPE_VALUES),
        "identifier_type_values": set(IDENTIFIER_TYPE_VALUES),
        "source_tier_values": set(SOURCE_TIER_VALUES),
        "concept_status_values": set(CONCEPT_STATUS_VALUES),
    }


def check_ontology_doc_rosters(doc_path: Path | None = None) -> list[str]:
    """ontology_governance S0: doc/design/ontology.md rosters match registries.

    Fails in BOTH directions — a registry value missing from the doc, or a
    doc value the registry doesn't know — so the master doc and the code
    registries can never silently drift apart. Documented-only rosters
    (no loader entry here) are exempt; they join when a shared constant
    exports cleanly (proposal §7).
    """
    path = doc_path or (REPO_ROOT / ONTOLOGY_DOC)
    if not path.is_file():
        return [f"{ONTOLOGY_DOC}: master ontology doc missing (ontology_governance S0)"]
    blocks = parse_roster_blocks(path.read_text(encoding="utf-8"))
    failures: list[str] = []
    for name, registry in roster_registry_sources().items():
        if name not in blocks:
            failures.append(f"{ONTOLOGY_DOC}: gated roster '{name}' absent from the doc")
            continue
        doc_only = sorted(blocks[name] - registry)
        code_only = sorted(registry - blocks[name])
        if doc_only:
            failures.append(
                f"{ONTOLOGY_DOC} roster '{name}': not in code registry: " + ", ".join(doc_only)
            )
        if code_only:
            failures.append(
                f"{ONTOLOGY_DOC} roster '{name}': missing from doc: " + ", ".join(code_only)
            )
    return failures


# --- OKF concept notes: ontology rosters rendered as OKF ------------------- #

OKF_CONCEPTS_DIR = Path("memory/okf_concepts")


def check_okf_concept_notes() -> list[str]:
    """Validate the generated concept-note set against the ontology rosters.

    The note set is operator-local (``memory/`` is gitignored), so an absent
    directory is a silent skip; when present, every registry value must have
    exactly one valid note and no note may name a value the registries no
    longer carry (helpers/misc/okf_concepts.py --check).
    """
    from helpers.misc.okf_concepts import check_concept_notes

    return check_concept_notes(REPO_ROOT / OKF_CONCEPTS_DIR)


def check_coverage_ledger() -> tuple[list[str], list[str]]:
    """security-coverage arc (#247b S3): API-route coverage ledger enforcement.

    The ledger lives in gitignored doc/local/security/ — operator-local by
    design — so its absence (fresh clone) is an advisory skip, never a
    failure. When present, completeness and consistency enforce as fatal
    and fingerprint STALEs fail too (strict): a stale row means the handler
    changed after its recorded review, which is exactly the drift this
    check exists to catch.
    """
    import io
    from contextlib import redirect_stdout

    from helpers.validators.coverage_ledger import (
        DEFAULT_APP,
        DEFAULT_LEDGER,
        check as ledger_check,
    )

    if not DEFAULT_LEDGER.is_file():
        return [], ["coverage ledger absent (doc/local is untracked) — check skipped"]
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = ledger_check(DEFAULT_APP, DEFAULT_LEDGER, strict=True)
    if rc != 0:
        return [ln for ln in buf.getvalue().splitlines() if ln.strip()], []
    return [], []


def check_route_skeleton() -> tuple[list[str], list[str]]:
    """Published surface-shape skeleton (route_skeleton module).

    The coverage ledger's verdicts are operator-local by design, so its
    completeness half only holds for the operator: on any fresh clone the
    ledger is absent and the check skips. The route skeleton is the tracked,
    publishable half — route paths and methods, already public as literals in
    app.py — so an unlisted new route fails the gate for everyone. Absence of
    the skeleton is fatal, not a skip; that visibility is the whole point.
    """
    from helpers.validators.route_skeleton import (
        DEFAULT_APP,
        DEFAULT_SKELETON,
        check as skeleton_check,
    )

    fatal, advisory = skeleton_check(DEFAULT_APP, DEFAULT_SKELETON)
    return fatal, advisory


# --------------------------------------------------------------------------- #
# Loop-invariant recomputation (anti-repeat-work AST lint)                     #
# --------------------------------------------------------------------------- #
# Ladder-indexing arc (2026-11-11): derive_insights' two hotspots each scanned
# the full 48,793-key resolver_map per call (729 qualifier + 94 fuzzy calls)
# and rebuilt per-entry token sets / re-scanned keys every time. The durable
# guard for that class is a static rule: a set()/split()/re.compile() call
# inside a for-loop whose operands reference only names bound OUTSIDE the loop
# produces the identical object each iteration — redundant recompute that
# scales with iterations × operand cost.
_LOOP_INVARIANT_FUNCS = ("set", "frozenset")


def _is_loop_invariant_call(node: ast.AST) -> ast.Call | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return node if func.id in _LOOP_INVARIANT_FUNCS else None
    if isinstance(func, ast.Attribute):
        if func.attr == "split":
            return node
        if func.attr == "compile" and isinstance(func.value, ast.Name) and func.value.id == "re":
            return node
    return None


def _collect_bound_names(stmts: list[ast.stmt]) -> set[str]:
    """All names stored anywhere in a statement list (pruned at nested defs)."""
    bound: set[str] = set()
    for node in stmts:
        for child in ast.walk(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                bound.add(child.id)
    return bound


def _for_target_names(f: ast.For) -> set[str]:
    """The loop variable(s) of a ``for`` — bound per iteration, so operands
    referencing them are legitimately per-iteration data."""
    return {n.id for n in ast.walk(f.target) if isinstance(n, ast.Name)}


def _call_operand_names(call: ast.Call) -> set[str]:
    """Names a candidate call READS: positional/keyword operands plus the
    receiver of a method call (``x.split()`` reads ``x``). The callable
    itself (``set``/``frozenset``) is not an operand; the ``re`` module in
    ``re.compile(pat)`` is a namespace, not data.
    """
    names: set[str] = set()
    values = [*call.args, *(kw.value for kw in call.keywords)]
    func = call.func
    if isinstance(func, ast.Attribute):
        receiver = func.value
        is_module_qualifier = (
            func.attr == "compile" and isinstance(receiver, ast.Name) and receiver.id == "re"
        )
        if not is_module_qualifier:
            values.append(receiver)
    for value in values:
        for n in ast.walk(value):
            if isinstance(n, ast.Name):
                names.add(n.id)
    return names


def _scan_scope(items: Sequence[ast.AST], hits: list[tuple[int, str]]) -> None:
    """Find every for-loop in module/function scope and scan its body.

    Module scope and function bodies are scanned alike (a loop inside a
    function is still a loop); the loop body's own scope rules are applied
    by :func:`_scan_loop_body`.
    """
    for node in items:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _scan_scope(node.body, hits)
            continue
        if isinstance(node, ast.For):
            bound = _collect_bound_names(node.body) | _for_target_names(node)
            _scan_loop_body(node.body, bound, hits)
            continue
        for child in ast.iter_child_nodes(node):
            _scan_scope([child], hits)


def _scan_loop_body(items: Sequence[ast.AST], bound: set[str], hits: list[tuple[int, str]]) -> None:
    """Scan one loop body for loop-invariant recomputes.

    ``bound`` holds the names bound by this loop AND every enclosing loop
    (loop targets plus names assigned in the loop body). A candidate call is
    flagged only when NONE of its operands is bound there — then the call
    yields the identical object on every iteration. A single operand that
    depends on a loop variable disqualifies the whole call.
    """
    for node in items:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue  # a nested def is not per-iteration work
        if isinstance(node, ast.For):
            inner = bound | _collect_bound_names(node.body) | _for_target_names(node)
            # the iterable is evaluated once per ENCLOSING iteration
            _scan_loop_body([node.iter], bound, hits)
            _scan_loop_body(node.body, inner, hits)
            continue
        call = _is_loop_invariant_call(node)
        if call is not None:
            operands = _call_operand_names(call)
            if operands and not (operands & bound):
                hits.append((call.lineno, ", ".join(sorted(operands))))
        for child in ast.iter_child_nodes(node):
            _scan_loop_body([child], bound, hits)


def check_loop_invariant_recomputation(
    scope: set[Path] | None = None,
) -> tuple[list[str], list[str]]:
    """ADVISORY: flag set()/split()/re.compile() calls whose operands are loop-invariant.

    A call inside a for-loop that references only names bound outside the loop
    is recomputed identically every iteration — the derive_insights ladder
    pattern (2026-11-11). Operands bound inside the loop (e.g. the loop
    variable) and nested function bodies are correctly ignored.

    Advisory (never blocks ``make qa``): the tree holds ~27 set/frozenset and
    ~169 re.compile sites in-loop today; surfacing is the first step, a
    hoist sweep is the follow-on (mirrors S2/\"502 sweep).
    """
    if scope is None:
        scope = _DIRTY_PY_SCOPE
    files = _scoped_py_files(scope) if scope is not None else _walk(REPO_ROOT, ".py")
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "loop_invariant_findings"):
        return [], kernel.loop_invariant_findings([str(p) for p in files], str(REPO_ROOT))
    advisory: list[str] = []
    for p in files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except OSError, SyntaxError:
            continue
        hits: list[tuple[int, str]] = []
        _scan_scope(tree.body, hits)

        seen: set[tuple[int, str]] = set()
        for lineno, free in hits:
            key = (lineno, free)
            if key in seen:
                continue
            seen.add(key)
            advisory.append(
                f"{p.relative_to(REPO_ROOT)}:{lineno}: loop-invariant recompute "
                f"(set()/split()/re.compile() on {free}) inside a for-loop"
            )
    return [], advisory


CHECKS = [
    ("Python syntax", check_python_syntax),
    ("JS syntax", check_js_syntax),
    ("Merge markers + artifacts", check_merge_markers_and_artifacts),
    ("Helper shebangs", check_helper_shebangs),
    ("Required files", check_required_files),
    ("Orphan markdown", check_orphan_markdown_files),
    # Combined single-walk: tags + permalink/sector + date sanity in one pass
    # over the 1102-file corpus (was 3 separate walks + 3× YAML parse).
    ("Findata YAML", check_findata_yaml),
    # B1: structural frontmatter contract (doc/okf/*.json)
    ("Frontmatter schema", check_frontmatter_schema_contract),
    # corpus_uniformity S3: proposals/ = proposed, archive/ = executed
    ("Proposal lifecycle", check_proposal_lifecycle),
    ("OKF conformance", check_okf_conformance_contract),
    ("Dependency pinning", check_dependency_pinning),
    ("SQLite helper usage", check_sqlite_helper_usage),
    # duckdb_cap S1 (2026-11-23): every duckdb.connect outside tests/ carries
    # the repo memory cap (helpers.core.duckdb_shared.MEMORY_LIMIT + the
    # TMPDIR spill rule) — the 2026-11-23 gate-arc swap storm was driven by
    # concurrent uncapped claims; tests/ are runtime-capped by conftest
    # (tests/duckdb_cap.py).
    ("DuckDB memory cap", check_duckdb_memory_cap),
    ("Embedding decode chokepoint", check_embedding_decode_chokepoint),
    ("Data format (parquet zstd + Arrow in flight)", check_data_format),
    # ontology_governance S0: master-doc rosters vs code registries
    ("Ontology doc rosters", check_ontology_doc_rosters),
    # OKF concept notes: the ontology rosters rendered as OKF notes
    # (operator-local memory/okf_concepts; silent skip when absent)
    ("OKF concept notes", check_okf_concept_notes),
    # c901_complexity_debt S1: suppressions that no longer suppress anything
    # (advisory — surfaces drift, never gates the QA leg)
    ("Dead C901 noqas", check_dead_c901_noqa),
    # chain_tally_determinism S3: bare -kv[1] sort keys tie in hash order
    ("Bare negated sort keys", check_bare_negated_sort_keys),
    # S2 of proposal noqa_in_sql_literal_lint: a suppression directive placed
    # inside a SQL string is query text, not a suppression (blocking — the
    # tree is clean; the house-wide sweep measured zero SQL hits)
    ("noqa inside SQL literal", check_noqa_in_sql_literal),
    # sqlite_residue_census_sweep S2 (2026-11-26): the DuckDB-cutover residue
    # idioms cannot regrow — helpers-import above sys.path.insert (E2),
    # 2-arg min/max in SQL literals (E5), bare `IS NOT ?`, defer_foreign_keys
    # outside an sqlite gate (seeders). Blocking: each was a live runtime
    # crash during the 2026-11-25 maint chain, found only by running it.
    ("SQLite residue idioms", check_sqlite_residue_idioms),
    # sql_lint_fuzz S1 (2026-12-02): DuckDB dialect traps that only runtime
    # caught — IS/is-NOT against a column, btrim(), = ANY(<param>),
    # duckdb_databases().file_path, unquoted `symmetric` identifier.
    # Blocking: each seed was a live ParserException/BinderException on the
    # 2026-11-28 gates arc or the 2026-12-02 read-pushdown arc; the
    # embeddings.py excluded.* upsert is the single allowlisted site.
    ("SQL dialect traps", check_sql_dialect_traps),
    # ladder_indexing arc (2026-11-11): redundancy guard for the derive_insights
    # pattern — loop-invariant set()/split()/re.compile() recompute (advisory:
    # surfaces drift, never gates qa; hoist sweep is the follow-on)
    ("Loop-invariant recomputation", check_loop_invariant_recomputation),
    # security-coverage #247b S3: API-route coverage ledger (advisory-skip
    # when the operator-local ledger is absent)
    ("Coverage ledger", check_coverage_ledger),
    ("Route skeleton", check_route_skeleton),
]


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    import argparse

    ap = argparse.ArgumentParser(description="Fast static checks for the FinData repo")
    ap.add_argument(
        "--dirty",
        action="store_true",
        help="run the three corpus legs over the git-status dirty set only "
        "(the default since 2026-09-21; flag kept for explicitness)",
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="force a full-corpus run — opts out of the dirty-gated default; "
        "use in maint-full / release checks (the periodic full backstop)",
    )
    ap.add_argument(
        "--strict",
        action="store_true",
        help="validate with the jsonschema engine (all violations per file; "
        "default: fastjsonschema fail-fast — same verdicts, first error only)",
    )
    args = ap.parse_args(argv)
    global _DIRTY_SCOPE, _STRICT, _DIRTY_PY_SCOPE, _DIRTY_JS_SCOPE
    _STRICT = args.strict
    if args.full:
        _DIRTY_SCOPE = None
        _DIRTY_PY_SCOPE = None
        _DIRTY_JS_SCOPE = None
    else:
        # Each family degrades independently (md: git absent or schemas
        # dirty; py/js: git absent only) — a None scope means full for
        # that family's legs.
        _DIRTY_SCOPE = get_dirty_scope()
        _DIRTY_PY_SCOPE = get_dirty_py_scope()
        _DIRTY_JS_SCOPE = get_dirty_js_scope()
        md = "full" if _DIRTY_SCOPE is None else f"{len(_DIRTY_SCOPE)} note(s)"
        py = "full" if _DIRTY_PY_SCOPE is None else f"{len(_DIRTY_PY_SCOPE)} python file(s)"
        js = "full" if _DIRTY_JS_SCOPE is None else f"{len(_DIRTY_JS_SCOPE)} js file(s)"
        print(f"  … dirty-gated: {md}, {py}, {js}")
    print("🔍 Static checks...")
    total_failures = 0
    total_advisory = 0
    for label, fn in CHECKS:
        result = fn()
        if isinstance(result, tuple):
            # Handle (fatal, advisory) or (fatal_list, advisory_list)
            if len(result) == 2 and isinstance(result[0], list) and isinstance(result[1], list):
                failures, advisory = result
            else:
                failures, advisory = result, []
        else:
            failures, advisory = result, []
        if failures:
            print(f"  ✗ {label}: {len(failures)} issue(s)")
            for f in failures[:5]:
                print(f"      {f}")
            if len(failures) > 5:
                print(f"      ... and {len(failures) - 5} more")
            total_failures += len(failures)
        elif advisory:
            # No fatal issues but some advisory ones — report but pass.
            print(f"  ~ {label}: {len(advisory)} advisory")
            for a in advisory[:3]:
                print(f"      {a}")
            if len(advisory) > 3:
                print(f"      ... and {len(advisory) - 3} more")
            total_advisory += len(advisory)
        else:
            print(f"  ✓ {label}")

    if total_failures == 0:
        msg = "✓ All static checks passed."
        if total_advisory:
            msg += f" ({total_advisory} advisory warnings — non-blocking)"
        print(msg)
        return 0
    print(f"\n✗ {total_failures} static-check failure(s).", file=sys.stderr)
    if total_advisory:
        print(f"  ({total_advisory} additional advisory warnings)", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
