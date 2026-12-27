#!/usr/bin/env python3
"""
Rebuild the `script_search` FTS5 index over the repo's own code surface.

The repo has ~57 scripts under helpers/, ~127 test modules under tests/,
the root app.py, 44 Makefile targets — and the Mojo footprint (15
Mojo/src + Mojo/tests modules) plus the TS footprint (~13 first-party
frontend/src + frontend/types modules; corpus_uniformity S6) — and grows
weekly. ripwire answers STRUCTURE questions (symbols, callers);
it does not answer INTENT questions: which script audits relation diffs,
which test file covers the yfinance driver, what `make qa` actually
runs, which Mojo module owns the integrity parity checks, which view
wires the stats endpoint. That knowledge lives in module docstrings,
argparse declarations, the Makefile, (for Mojo) `mojo doc`'s API JSON,
and (for TS) the frontend/scripts/extract_ts_docs.mjs structural
extract — unindexed. This script gives it the content-addressable
treatment doc/ already has (proposal:
doc/improvements/archive/tooling/script_metadata_search.md; Mojo corpus:
doc/improvements/archive/tooling/mojo_doc_script_search.md):

- one FTS5 row per script / test module / make target / Mojo source
  module / TS module, composed from the module docstring (purpose =
  first paragraph), regex-extracted argparse flags, AST-import-derived
  `tested_by` links, Makefile wiring, for Mojo rows the `mojo doc` decl
  (signatures, summaries, aliases) + the source's leading '#' header
  block, and for TS rows the extractor JSON (exported signatures + JSDoc)
  + the leading block comment;
- per-row JSON embedding (local bge-small when available, deterministic
  pseudo fallback) for hybrid RRF ranking, reusing the shared
  (sha256(text), model) sidecar cache — machinery imported from
  rebuild_doc_search, NOT forked.

RESIDENCE — own sidecar DB, never research.db, same doctrine as doc_search:
memory/script_search.duckdb (duckdb_sidecar_fold S3 native-FTS store; the
legacy FTS5 sidecar memory/script_search.db remains as the rollback path)
is gitignored via memory/, never snapshotted, never attached to DuckDB.
Derived state; delete it and one warm rebuild restores everything
(embeddings included — the cache is content-addressed).

Usage:
    python3 helpers/maintenance/rebuild_script_search.py            # rebuild, exit 0
    python3 helpers/maintenance/rebuild_script_search.py --db PATH  # alternate sidecar
    python3 helpers/maintenance/rebuild_script_search.py --check    # freshness report
    python3 helpers/maintenance/rebuild_script_search.py --incremental

Cross-file inputs: a script row's `tested_by` / `make` fields are derived
from OTHER units (test imports, Makefile recipes), so unlike doc_search the
incremental mode cannot skip re-reading unchanged files — it always
re-extracts every unit (cheap: ~185 small files, well under a second) and
re-composes all rows, but only re-EMBEDS through the shared cache (free for
unchanged text) and only WRITES rows whose tuple actually changed
(row-keyed diff on `title`). `--check` recomposes units but does NOT embed
(the verdict is a unit-level content-hash compare that never reads the
embedding column — mirror of rebuild_note_search / rebuild_doc_search);
the mojo/ts decl caches are still consulted (source-derived, cheap when
warm) and only the applying rebuild warms the embedding cache. `--check`
reports the unit-level
(file set + content-hash) drift — mtime is only a carry hint, never part
of the verdict: git worktrees skew mtimes on identical content while
the index DBs are shared (2026-08-30) — and exits 1 on drift; the house gate
doctrine, enforced by the rebuild_script_search entry in make perf
(tests/run_perf_benchmarks.py). Deliberately NOT in make qa: code edits
land between maint cycles and would redden qa constantly.

Exit codes: 0 success/fresh, 1 fatal error OR --check detected drift.
"""

import ast
import hashlib
import inspect
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

# Repo root: helpers/maintenance/rebuild_script_search.py -> parents[2]. Must
# be on sys.path BEFORE the helpers.* imports below so the script works as a
# subprocess (make perf) the same way it works under pytest. (House bootstrap.)
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402  (engine dispatch: raw conn OR _DuckDBConn proxy)
from helpers.core import gemma_embedder  # noqa: E402
from helpers.core.embed_cache import CachedEmbed  # noqa: E402
from helpers.core.vec_codec import load_vec, pack_f32  # noqa: E402
from helpers.maintenance import rebuild_common as rbc  # noqa: E402
from helpers.core.rank_fusion import rrf_two_leg  # noqa: E402  (algorithms_adoption_sweep S7)
from helpers.maintenance import rebuild_doc_search as rds  # noqa: E402
from helpers.core.duckdb_shared import fts_topk  # noqa: E402  (duckdb_fts_sql_topk_regression S2)

import duckdb  # noqa: E402  (duckdb_sidecar_fold S3: native-FTS script sidecar path)

# Monkeypatchable (the VAULT_ROOT lesson: import-bound root constants silently
# point tests at the live tree — tests MUST retarget all of these).
HELPERS_ROOT = _REPO_ROOT / "helpers"
TESTS_ROOT = _REPO_ROOT / "tests"
APP_PY = _REPO_ROOT / "app.py"
MAKEFILE = _REPO_ROOT / "Makefile"
SCRIPT_DB = _REPO_ROOT / "memory" / "script_search.duckdb"
SCRIPT_DUCKDB_DB = SCRIPT_DB
_SCRIPT_SQLITE_DB = _REPO_ROOT / "memory" / "script_search.db"
# Mojo footprint (mojo_doc_script_search proposal): every src/test module is
# one 'mojo' row, composed from `mojo doc` JSON (cached content-addressed in
# the sidecar — ~3.5 s/file compiler cost must not ride every rebuild) plus
# the source's leading '#' header block (mojo doc doesn't surface it, and
# that's where the prose lives).
MOJO_SRC_ROOT = _REPO_ROOT / "Mojo" / "src"
MOJO_TESTS_ROOT = _REPO_ROOT / "Mojo" / "tests"
MOJO_BIN = _REPO_ROOT / ".venv" / "bin" / "mojo"
# TS footprint (corpus_uniformity S6): every first-party frontend module
# (frontend/src/** + frontend/types/**) is one 'ts' row, composed from the
# frontend/scripts/extract_ts_docs.mjs JSON extract (content-addressed here
# like mojo doc — node startup must not ride every rebuild) plus the
# leading block comment. typescript@7 ships NO JS compiler API (native
# compiler, version metadata only), so the extractor is a structural
# scanner — see its header. node is nvm-managed (NOT under .venv), hence
# the PATH lookup instead of a repo-local binary.
FRONTEND_ROOT = _REPO_ROOT / "frontend"
TS_SRC_ROOT = FRONTEND_ROOT / "src"
TS_TYPES_ROOT = FRONTEND_ROOT / "types"
TS_EXTRACTOR = FRONTEND_ROOT / "scripts" / "extract_ts_docs.mjs"
NODE_BIN = shutil.which("node")

# FTS5 DDL, mirroring doc_search's shape (title is the match-heavy column;
# kind/rel_path/area/purpose are UNINDEXED handles + display surface, never
# tokenized). FTS5 can't ALTER TABLE ADD COLUMN, so a schema change requires
# DROP + recreate (see _migrate_schema).
SCRIPT_SEARCH_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS script_search USING fts5("
    "title, "  # 0  rel path (scripts/tests) or 'make <target>'
    "kind UNINDEXED, "  # 1  'script' | 'test' | 'make'
    "rel_path UNINDEXED, "  # 2  repo-rooted path or bare make target name
    "area UNINDEXED, "  # 3  helpers/<area> dir | 'app' | 'test' | 'make'
    "purpose UNINDEXED, "  # 4  docstring first para / '##' annotation (display)
    "content, "  # 5  composed block (purpose/details/cli/defs/...)
    "embedding UNINDEXED, "  # 6  JSON vector for hybrid ranking; not tokenized
    "tokenize = 'porter unicode61'"
    ")"
)
_SCRIPT_SEARCH_COLUMNS = {
    "title",
    "kind",
    "rel_path",
    "area",
    "purpose",
    "content",
    "embedding",
}

# Per-unit fingerprint (py file or Makefile). The raw file text IS the change
# key — blake2b(text) is the identity of record; mtime is only a carry hint
# (ignored by the freshness verdict: worktree/checkout mtime skew on
# identical content must not flag drift while the index DBs are shared).
SCRIPT_SEARCH_META_DDL = (
    "CREATE TABLE IF NOT EXISTS script_search_meta ("
    " unit_path TEXT PRIMARY KEY,"
    " mtime REAL NOT NULL,"
    " content_hash TEXT NOT NULL"
    ")"
)

# Model stamp home inside the sidecar (never research.db). --check never
# writes it: the stamp must describe the table's CONTENT.
SCRIPT_SEARCH_INFO_DDL = (
    "CREATE TABLE IF NOT EXISTS script_search_info ( key TEXT PRIMARY KEY, value TEXT NOT NULL)"
)

# Raw `mojo doc` JSON per Mojo unit, content-addressed (unit_path,
# content_hash = blake2b of the SOURCE text). The ~3.5 s/file compiler
# invocation only runs when the source hash changes; unchanged rebuilds read
# the stored JSON. Lives in the same gitignored sidecar (rides the last-good
# backup); delete the DB and one rebuild regenerates everything.
MOJO_DOC_DDL = (
    "CREATE TABLE IF NOT EXISTS script_search_mojo_doc ("
    " unit_path TEXT PRIMARY KEY,"
    " content_hash TEXT NOT NULL,"
    " doc_json TEXT NOT NULL"
    ")"
)

# Same content-addressed contract for the TS extractor JSON (per frontend
# module, hash = blake2b of the SOURCE text; ~150 ms/file node startup is
# cached away exactly like mojo doc's ~3.5 s/file compiler cost).
TS_DOC_DDL = (
    "CREATE TABLE IF NOT EXISTS script_search_ts_doc ("
    " unit_path TEXT PRIMARY KEY,"
    " content_hash TEXT NOT NULL,"
    " doc_json TEXT NOT NULL"
    ")"
)

# Composed-content caps: enough for BM25 + the 4K-char embed cap in
# rds._embedding_f32 to stay meaningful, without storing whole modules.
_DETAILS_CAP = 3000
_RECIPE_CAP = 3000
_DEFS_CAP = 40
_CLI_CAP = 30

# argparse surface, regex over source (discovery surface, not contract
# surface — `--help` remains ground truth).
_ADD_ARGUMENT = re.compile(r"add_argument\(\s*[\"'](-[\w-]+)[\"']")
_ADD_PARSER = re.compile(r"add_parser\(\s*[\"']([\w-]+)[\"']")

_ROW_COLS = "title, kind, rel_path, area, purpose, content, embedding"


def connect_script_db(db_path: Path | str | None = None):
    """Open (creating if needed) the script_search sidecar.

    Engine dispatch (duckdb_sidecar_fold S3): a ``.duckdb`` suffix opens a
    DuckDB-native store (native FTS + inline embeddings + the mojo/ts doc
    caches, house memory cap); anything else opens the legacy FTS5 sidecar
    via the house sqlite helper (standard pragmas: Row factory, WAL,
    busy_timeout)."""
    path = Path(db_path) if db_path is not None else SCRIPT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".duckdb":
        from helpers.core.duckdb_shared import memory_cap_config
        from helpers.misc.duckdb_lock import (
            _EXTENDED_RETRY_DELAYS_S,
            connect_with_lock_retry,
        )

        # Queue behind a live holder instead of asserting.
        return connect_with_lock_retry(
            lambda: duckdb.connect(str(path), **memory_cap_config()),
            delays=_EXTENDED_RETRY_DELAYS_S,
        )

    from helpers.core.db import connect as _db_connect

    return _db_connect(path)


def _iter_py_units(
    helpers_root: Path | None = None,
    tests_root: Path | None = None,
    app_py: Path | None = None,
):
    """Yield (rel, abs_path, kind) for every indexable Python file.

    Repo-rooted rel paths ("helpers/misc/x.py", "tests/test_x.py",
    "app.py") built from each root's own NAME, so monkeypatched tmp roots
    behave identically to the live tree. __init__.py files are skipped
    (pure package markers); conftest.py is KEPT (it carries the fixtures
    a session most often needs to find).
    """
    for root, kind in (
        (Path(helpers_root or HELPERS_ROOT), "script"),
        (Path(tests_root or TESTS_ROOT), "test"),
    ):
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            if p.name == "__init__.py":
                continue
            yield f"{root.name}/{p.relative_to(root).as_posix()}", p, kind
    app = Path(app_py or APP_PY)
    if app.is_file():
        yield "app.py", app, "script"


def _area_of(rel: str) -> str:
    """Directory-derived area: helpers/<area>/x.py -> <area>; a py directly
    under helpers/ -> 'helpers'; app.py -> 'app'; every tests/** row -> 'test'."""
    parts = rel.split("/")
    if rel == "app.py":
        return "app"
    if rel.startswith("tests/"):
        return "test"
    return parts[1] if len(parts) > 2 else "helpers"


def _dotted(rel: str) -> str:
    """Module dotted name for import matching (helpers/misc/x.py ->
    'helpers.misc.x'; app.py -> 'app')."""
    return rel[: -len(".py")].replace("/", ".")


def _split_docstring(doc: str | None) -> tuple[str, str]:
    """(first paragraph, remaining paragraphs) of a module docstring.

    Paragraphs split on blank lines; both sides whitespace-normalized per
    line but line structure kept (code blocks read better verbatim)."""
    if not doc:
        return "", ""
    parts = [p.strip("\n") for p in re.split(r"\n\s*\n", doc.strip())]
    parts = [p for p in parts if p.strip()]
    if not parts:
        return "", ""
    return parts[0], "\n\n".join(parts[1:])


def _top_level_names(tree: ast.Module | None) -> list[str]:
    """Top-level def/class names — row ENRICHMENT only, not a symbol index
    (ripwire owns symbols; this just lets 'the script with
    rebuild()' match without reading it)."""
    if tree is None:
        return []
    return [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]


# Statement-list fields through which Python nests statements: the bodies of
# the compound statements (if/for/while/try/with/def/class) and the lists of
# owners that carry one (except handlers, match cases).
_STMT_LIST_FIELDS = ("body", "orelse", "finalbody")
_STMT_LIST_OWNERS = ("handlers", "cases")


def _iter_statements(tree: ast.AST):
    """Yield every statement of *tree*, descending through statement lists ONLY.

    ``ast.walk`` visits every node of the tree, and expressions are nearly all
    of them (1.44 M nodes for the ~660 repo Python units, 6.2 s — 60% of a
    script-index apply, measured 2026-11-23). An import is a statement, and the
    grammar nests statements solely through the compound-statement bodies, so a
    walk of statement lists reaches the same imports without entering any
    expression. Field access is generic (any statement exposing one of these
    list fields is descended), so a later compound statement needs no edit here.
    Tests hold this equal to an ``ast.walk`` reference on every compound form
    and on a sample of repo sources (tests/test_rebuild_script_search.py)."""
    stack: list[list[ast.stmt]] = [list(getattr(tree, "body", []))]
    while stack:
        for node in stack.pop():
            yield node
            for field in _STMT_LIST_FIELDS:
                body = getattr(node, field, None)
                if isinstance(body, list):
                    stack.append(body)
            for field in _STMT_LIST_OWNERS:
                stack.extend(owner.body for owner in getattr(node, field, None) or ())


def _import_candidates(tree: ast.Module | None) -> set[str]:
    """Dotted module names an AST references, as import-match candidates.

    `import a.b.c` -> {a.b.c}; `from a.b import c` -> {a.b, a.b.c}. This is
    the ONLY test->script mapping signal (no grep-mention: comments and
    string literals would make `tested_by` noisy, and it is only useful if
    precise). Relative imports (`from . import x`) are skipped: they name no
    importable dotted module."""
    if tree is None:
        return set()
    names: set[str] = set()
    for node in _iter_statements(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def _unit_hash(src: str) -> str:
    """The one definition of a unit's content fingerprint (search_check_corpus_walk_s3
    S1): 8-byte blake2b hex of the decoded text. The write path and the
    --check meta-only walk MUST hash identically or a fresh store reads as
    stale. Used by both _extract_py_unit and _collect_units(meta_only=True)."""
    return hashlib.blake2b(src.encode("utf-8", errors="replace"), digest_size=8).hexdigest()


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
    if not hasattr(py_scan, "analyze_py_source"):
        if mode == "force":
            raise RuntimeError(
                f"{PY_SCAN_RUST_VAR} is set but py_scan lacks analyze_py_source "
                "(stale build — run `make rust-install`)"
            )
        return None
    return py_scan


def _extract_py_unit(abs_path: Path, rel: str, kind: str) -> dict | None:
    """Read + AST-parse one Python file into its unit dict, or None on read
    error (caller treats unreadable files as absent, mirroring doc_search).
    A SyntaxError degrades to a filename-derived row — findable by path
    beats dropped.

    Kernel lane: ``py_scan.analyze_py_source`` parses with
    ruff_python_parser and returns the module docstring, top-level defs and
    import candidates (``PY_SCAN_RUST=auto`` default; ``=off`` forces the
    CPython ``ast`` oracle)."""
    try:
        src = abs_path.read_text(encoding="utf-8", errors="replace")
        mtime = abs_path.stat().st_mtime
    except OSError:
        return None
    kernel = _py_scan_kernel()
    if kernel is not None:
        _ok, raw_doc, defs, imports = kernel.analyze_py_source(src)
        doc = inspect.cleandoc(raw_doc) if raw_doc is not None else None
        imports_set = set(imports)
    else:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            tree = None
        doc = ast.get_docstring(tree) if tree else None
        defs = _top_level_names(tree)
        imports_set = _import_candidates(tree)
    purpose, details = _split_docstring(doc)
    if not purpose:
        purpose = abs_path.stem.replace("_", " ")
    flags = sorted(set(_ADD_ARGUMENT.findall(src)))
    subs = sorted(set(_ADD_PARSER.findall(src)))
    return {
        "rel": rel,
        "kind": kind,
        "area": _area_of(rel),
        "dotted": _dotted(rel),
        "purpose": " ".join(purpose.split())[:240],
        "details": details,
        "cli": flags[:_CLI_CAP],
        "subcommands": subs,
        "defs": defs,
        "imports": imports_set,
        "mtime": mtime,
        "hash": _unit_hash(src),
    }


def _parse_makefile(text: str) -> list[dict]:
    """Parse targets + recipes out of the house Makefile.

    House dialect: '>' recipe prefix, '## ...' help annotations on target
    lines, occasional target-line vars (`relations-enrich ARGS=...:`).
    Skipped: ':=' assignments, dot-pseudo-targets (.PHONY/.RECIPEPREFIX),
    and lines without a colon. Returns [{'name', 'purpose', 'recipe'}]."""
    targets: list[dict] = []
    current: dict | None = None
    for line in text.split("\n"):
        if line.startswith(">"):
            if current is not None:
                current["recipe"].append(line[1:].lstrip())
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":=" in line:
            current = None
            continue
        head = line.split(":", 1)[0]
        if head.startswith(".") or not head.strip():
            current = None
            continue
        name = head.split()[0]
        if "=" in name:
            # '=' in the NAME is an assignment ('FOO = x' has no colon, but
            # a colon-form line like 'FOO = a:b' lands here); an '=' after
            # the name is a target-line var (relations-enrich ARGS=...) and
            # is fine — the target is the first token.
            current = None
            continue
        ann = re.search(r"##\s*(.+?)\s*$", line)
        current = {
            "name": name,
            "purpose": (ann.group(1) if ann else "").strip(),
            "recipe": [],
        }
        targets.append(current)
    for t in targets:
        t["recipe"] = "\n".join(t["recipe"]).strip()
    return targets


def _make_refs(targets: list[dict], known_paths: list[str]) -> dict[str, list[str]]:
    """Map each make target to the indexed unit paths its recipe invokes
    (plain substring — recipes name scripts verbatim)."""
    refs: dict[str, list[str]] = {}
    for t in targets:
        hits = sorted(p for p in known_paths if p in t["recipe"])
        if hits:
            refs[t["name"]] = hits
    return refs


# --- Script-surface embedder selector (script_search_gemma_adoption S1) ---
# local_embedder is the single source of truth for every OTHER surface, so
# its constants are never swapped: the script surface resolves the
# EmbeddingGemma-2 sidecar backend whenever it is available (default
# follows availability; SCRIPT_EMBEDDER=granite forces the shared path).
SCRIPT_EMBEDDER_ENV = "SCRIPT_EMBEDDER"


def _gemma_basis(title: str, purpose: str, content: str) -> str:
    """Gemma doc-side basis: the two-sided prefix contract's index half
    (assessment §5.1 — `title: {t} | text: {content}`, `title: none` when
    absent, mirroring the eval). Applied at the index site, never inside
    the embedder module, so cache keys are exactly the embedded text."""
    return f"title: {title or 'none'} | text: {purpose}\n{content[: rds._EMBED_BODY_CAP]}"


def resolve_script_embedder() -> tuple:
    """(embed_fn, dims, model_label, gemma_active) for the script surface.

    Adoption default (script_search_gemma_adoption S4): gemma whenever the
    sidecar/model is available, granite fallback otherwise — for indexes
    NOT gemma-stamped. A gemma-stamped index REFUSES the fallback at the
    write path (helpers.core.gemma_embedder.guard_gemma_stamp, 2026-10-08:
    the silent fallback un-migrated the stamp twice live); SCRIPT_EMBEDDER
    overrides: `granite` forces the shared path (the demotion escape),
    `gemma` forces gemma.
    """
    want = os.environ.get(SCRIPT_EMBEDDER_ENV, "").strip().lower()
    if want == "granite":
        fn, dims, label = rds.resolve_embedder()
        return fn, dims, label, False
    if gemma_embedder.available():
        return (
            gemma_embedder.embed_document,
            gemma_embedder.DIM,
            gemma_embedder.MODEL_LABEL,
            True,
        )
    if want == "gemma":
        print(
            "WARNING: SCRIPT_EMBEDDER=gemma but the gemma sidecar/model is "
            "unavailable — falling back to the granite path",
            file=sys.stderr,
            flush=True,
        )
    fn, dims, label = rds.resolve_embedder()
    return fn, dims, label, False


def query_embedder(model_label: str | None = None) -> tuple:
    """Selector-aware query side: (embed_fn, dims).

    The INDEX stamp decides, not the env — the query must live in the
    index's vector space. A gemma-stamped index with a down sidecar
    raises at embed time and the cosine leg degrades to BM25-only (same
    contract as a missing granite backend); it never embeds granite
    vectors against a gemma index.
    """
    if model_label == gemma_embedder.MODEL_LABEL:
        return gemma_embedder.embed_query, gemma_embedder.DIM
    return rds.query_embedder()


def _compose_rows(
    py_units: list[dict], make_unit: dict | None, embed_fn, gemma: bool = False
) -> list[tuple]:
    """Compose every FTS row from the extracted units (pure function of the
    units — deterministic, so row-level diffs are meaningful). Mojo units
    (kind='mojo') ride the same _row/embed path."""
    scripts = [u for u in py_units if u["kind"] == "script"]
    tests = [u for u in py_units if u["kind"] == "test"]
    mojo_units = [u for u in py_units if u["kind"] == "mojo"]
    ts_units = [u for u in py_units if u["kind"] == "ts"]
    dotted_to_rel = {u["dotted"]: u["rel"] for u in scripts}

    # test -> imported script rels; inverse onto script rows (tested_by).
    imports_by_test: dict[str, list[str]] = {}
    tested_by: dict[str, set[str]] = {}
    for t in tests:
        matched = sorted(dotted_to_rel[d] for d in t["imports"] if d in dotted_to_rel)
        imports_by_test[t["rel"]] = matched
        for rel in matched:
            tested_by.setdefault(rel, set()).add(t["rel"])

    # make wiring: target -> scripts, scripts -> targets.
    known_paths = [u["rel"] for u in py_units]
    make_rows: list[tuple] = []
    make_by_script: dict[str, set[str]] = {}
    targets = make_unit["targets"] if make_unit else []
    refs = _make_refs(targets, known_paths)
    for t in targets:
        for rel in refs.get(t["name"], []):
            make_by_script.setdefault(rel, set()).add(t["name"])
        purpose = t["purpose"] or t["recipe"].split("\n")[0][:120]
        content = (
            f"purpose: {purpose}\n"
            f"recipe:\n{t['recipe'][:_RECIPE_CAP]}\n"
            f"scripts: {' '.join(refs.get(t['name'], []))}"
        )
        make_rows.append(
            _row(
                title=f"make {t['name']}",
                kind="make",
                rel_path=t["name"],
                area="make",
                purpose=purpose,
                content=content,
                embed_fn=embed_fn,
                gemma=gemma,
            )
        )

    rows = list(make_rows)
    for u in scripts:
        rows.append(
            _row(
                title=u["rel"],
                kind="script",
                rel_path=u["rel"],
                area=u["area"],
                purpose=u["purpose"],
                content=_module_content(
                    u,
                    make_targets=sorted(make_by_script.get(u["rel"], [])),
                    tests=sorted(tested_by.get(u["rel"], [])),
                ),
                embed_fn=embed_fn,
                gemma=gemma,
            )
        )
    for u in tests:
        rows.append(
            _row(
                title=u["rel"],
                kind="test",
                rel_path=u["rel"],
                area=u["area"],
                purpose=u["purpose"],
                content=_module_content(
                    u,
                    imports=sorted(d for d in u["imports"] if d in dotted_to_rel),
                ),
                embed_fn=embed_fn,
                gemma=gemma,
            )
        )
    for u in mojo_units:
        rows.append(
            _row(
                title=u["rel"],
                kind="mojo",
                rel_path=u["rel"],
                area=u["area"],
                purpose=u["purpose"],
                content=_mojo_content(u),
                embed_fn=embed_fn,
                gemma=gemma,
            )
        )
    for u in ts_units:
        rows.append(
            _row(
                title=u["rel"],
                kind="ts",
                rel_path=u["rel"],
                area=u["area"],
                purpose=u["purpose"],
                content=_ts_content(u),
                embed_fn=embed_fn,
                gemma=gemma,
            )
        )
    return rows


def _module_content(
    u: dict,
    *,
    make_targets: list[str] | None = None,
    tests: list[str] | None = None,
    imports: list[str] | None = None,
) -> str:
    """Labeled content block for a py row: purpose/details/cli/defs plus the
    cross-file wiring (make targets, tested_by / imports)."""
    parts = [f"purpose: {u['purpose']}"]
    if u["details"]:
        parts.append(f"details: {u['details'][:_DETAILS_CAP]}")
    if u["cli"]:
        parts.append(f"cli: {' '.join(u['cli'])}")
    if u["subcommands"]:
        parts.append(f"subcommands: {' '.join(u['subcommands'])}")
    if u["defs"]:
        shown = ", ".join(u["defs"][:_DEFS_CAP])
        if len(u["defs"]) > _DEFS_CAP:
            shown += f" (+{len(u['defs']) - _DEFS_CAP} more)"
        parts.append(f"defs: {shown}")
    if imports is not None and imports:
        parts.append(f"imports: {' '.join(imports)}")
    if make_targets:
        parts.append(f"make: {' '.join(make_targets)}")
    if tests:
        parts.append(f"tested_by: {' '.join(tests)}")
    return "\n".join(parts)


def _row(
    *,
    title: str,
    kind: str,
    rel_path: str,
    area: str,
    purpose: str,
    content: str,
    embed_fn,
    gemma: bool = False,
) -> tuple:
    """One FTS row tuple, embedding via the doc_search helper (title +
    purpose + capped content as the vector basis — the purpose paragraph
    dominates, which is exactly the intent signal this index exists for).
    gemma=True switches the basis to the gemma doc-side prefix form and
    packs the (already 512-d) vector directly; the granite path is
    untouched."""
    if gemma:
        try:
            vec = embed_fn(_gemma_basis(title, purpose, content))
        except Exception:  # noqa: S110  # best-effort; missing rows stay searchable
            vec = None
        embedding = pack_f32(vec) if vec else None
    else:
        embedding = rds._embedding_f32(embed_fn, title, purpose, content)
    return (
        title,
        kind,
        rel_path,
        area,
        purpose,
        content,
        embedding,
    )


def _extract_make_unit(makefile: Path | None) -> dict | None:
    try:
        text = Path(makefile or MAKEFILE).read_text(encoding="utf-8", errors="replace")
        mtime = Path(makefile or MAKEFILE).stat().st_mtime
    except OSError:
        return None
    return {
        "rel": "Makefile",
        "mtime": mtime,
        "hash": hashlib.blake2b(text.encode("utf-8", errors="replace"), digest_size=8).hexdigest(),
        "targets": _parse_makefile(text),
    }


# --- Mojo footprint (mojo_doc_script_search proposal) -----------------------


def _iter_mojo_units(src_root: Path | None = None, tests_root: Path | None = None):
    """Yield (rel, abs_path, area) for every Mojo source/test module.

    rel is "<Mojo-parent-name>/src/<pkg>/<name>.mojo" (or /tests/), built
    from the roots' own parents so monkeypatched tmp trees behave like the
    live tree. area mirrors the py convention: the package dir (bench/common)
    for sources, 'test' for tests."""
    src_root = Path(src_root or MOJO_SRC_ROOT)
    tests_root = Path(tests_root or MOJO_TESTS_ROOT)
    prefix = src_root.parent.name  # 'Mojo' live and in tmp trees alike
    if src_root.is_dir():
        for p in sorted(src_root.glob("*/*.mojo")):
            yield f"{prefix}/src/{p.relative_to(src_root).as_posix()}", p, p.parent.name
    if tests_root.is_dir():
        for p in sorted(tests_root.glob("*.mojo")):
            yield f"{prefix}/tests/{p.name}", p, "test"


def _mojo_import_flags(src_root: Path) -> list[str]:
    """-I flags for `mojo doc`: every src package dir + vendored lib srcs
    (mirrors Makefile.mojo's MOJO_IMPORT_FLAGS)."""
    flags: list[str] = []
    for d in sorted(src_root.glob("*")):
        if d.is_dir():
            flags += ["-I", str(d)]
    vendor = src_root.parent / "vendor"
    for d in sorted(vendor.glob("*/src")) if vendor.is_dir() else []:
        flags += ["-I", str(d)]
    return flags


def _run_mojo_doc(path: Path, src_root: Path, mojo_bin: Path | None) -> str | None:
    """Raw `mojo doc` JSON text for one source, or None on any failure.

    Writes to a temp file (-o) rather than stdout: the toolchain prints
    compiler warnings to stdout too. ~3.5 s/file — callers must cache."""
    binary = Path(mojo_bin or MOJO_BIN)
    if not binary.is_file():
        return None
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
        out = Path(fh.name)
    try:
        r = subprocess.run(  # noqa: S603  # repo-local venv binary, constant args
            [
                str(binary),
                "doc",
                *_mojo_import_flags(src_root),
                "-o",
                str(out),
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            cwd=str(_REPO_ROOT),
            check=False,
        )
        if r.returncode != 0 or not out.is_file():
            return None
        return out.read_text(encoding="utf-8", errors="replace")
    except OSError, subprocess.TimeoutExpired:
        return None
    finally:
        out.unlink(missing_ok=True)


def _unwrap_mojo_decl(doc_json: str | None) -> dict | None:
    """Parse a mojo doc document (stored or freshly generated) to its
    `decl` tree; None on malformed input. Every stored form is the FULL
    document ("decl" + "version") — unwrapping here is the single gate
    that keeps both cache paths composing identical rows."""
    if doc_json is None:
        return None
    try:
        doc = jsonio.loads(doc_json)
    except jsonio.JSONDecodeError:
        return None
    return doc.get("decl") if isinstance(doc, dict) else None


def _mojo_stored_doc(
    conn: sqlite3.Connection | None, rel: str, chash: str
) -> tuple[str | None, bool]:
    """(doc_json, is_exact) for a unit from the sidecar cache: the exact
    content-hash copy when present, else the LAST stored copy (the regen
    fallback). (None, False) when never generated or the store errors."""
    if conn is None:
        return None, False
    try:
        row = conn.execute(
            "SELECT doc_json FROM script_search_mojo_doc WHERE unit_path = ? AND content_hash = ?",
            (rel, chash),
        ).fetchone()
        if row is not None:
            return row[0], True
        old = conn.execute(
            "SELECT doc_json FROM script_search_mojo_doc WHERE unit_path = ?",
            (rel,),
        ).fetchone()
        return (old[0], False) if old else (None, False)
    except sqlite3.Error, duckdb.Error:
        return None, False


def _doc_cache_write(conn, table: str, rel: str, chash: str, doc_json: str) -> None:
    """Content-addressed mojo/ts decl cache write, engine-agnostic.

    Plain statement + explicit commit — deliberately NOT `with conn:`. On a
    RAW duckdb connection (the `.duckdb` sidecar lane — ``connect_script_db``
    opens ``duckdb.connect`` directly, not the funnel proxy) ``with conn:``
    CLOSES the connection on exit: probed on duckdb 2.0.1, 2026-11-24 —
    after the block even a fresh ``duckdb.connect`` to the same file dies
    with ``Connection Error: Connection already closed!``. The
    ``_DuckDBConn`` proxy (helpers/core/db_engine.py:238) restores sqlite3
    semantics only for funnel conns, so the two engine-native behaviors
    differ and the raw lane must not use the context manager. Observed
    failure when a new Mojo unit took this INSERT path (2026-11-24, right
    after S7 added Mojo test files): the closed conn made every later
    embed-cache lookup silently miss, all ~919 rows re-embedded uncached,
    every cache store failed, and the rebuild ended ``ERROR: Connection
    already closed!``. sqlite3 keeps the same statement+commit shape, so
    one helper serves both lanes.
    """
    conn.execute(
        f"INSERT OR REPLACE INTO {table} "  # noqa: S608  # fixed internal table name
        "(unit_path, content_hash, doc_json) VALUES (?, ?, ?)",
        (rel, chash, doc_json),
    )
    conn.commit()


def _mojo_decl_cached(
    conn: sqlite3.Connection | None,
    rel: str,
    chash: str,
    path: Path,
    src_root: Path,
    mojo_bin: Path | None,
) -> dict | None:
    """Parsed `mojo doc` decl for a unit, via the content-addressed sidecar
    cache (regenerate only when the source hash changed; a failed regen
    falls back to the LAST stored JSON for that unit). --check mode also
    populates the cache: it's source-derived like the embed cache (the
    --check pre-warm lesson), not a content stamp."""
    stored, exact = _mojo_stored_doc(conn, rel, chash)
    if exact:
        return _unwrap_mojo_decl(stored)
    generated = _run_mojo_doc(path, src_root, mojo_bin)
    if generated is not None:
        decl = _unwrap_mojo_decl(generated)
        if decl is not None:
            if conn is not None:
                try:
                    _doc_cache_write(conn, "script_search_mojo_doc", rel, chash, generated)
                except sqlite3.Error, duckdb.Error:
                    pass
            return decl
    return _unwrap_mojo_decl(stored)


def _flatten_mojo_decl(decl: dict) -> tuple[str, list[str]]:
    """(details block, top-level def names) from a `mojo doc` decl.

    One line per API item: fn name(signature) — summary; args are already in
    the signature, so only docstring summaries are appended. Aliases carry
    their comptime value (constants ARE surface for graph-algos-style code);
    structs carry field name: type lines."""
    lines: list[str] = []
    defs: list[str] = []
    for fn in decl.get("functions", []):
        defs.append(fn["name"])
        ov = fn["overloads"][0] if fn.get("overloads") else {}
        line = f"fn {ov.get('signature') or fn['name']}"
        summary = (ov.get("summary") or ov.get("description") or "").strip()
        if summary:
            line += f" — {' '.join(summary.split())}"
        lines.append(line)
    for alias in decl.get("aliases", []):
        defs.append(alias["name"])
        value = (alias.get("value") or "").strip()
        shown = f" = {value}" if value and len(value) <= 120 else ""
        lines.append(f"alias {alias['name']}{shown}")
    for st in decl.get("structs", []):
        defs.append(st["name"])
        lines.append(f"struct {st['name']}")
        for field in st.get("fields", []):
            lines.append(f"  {field['name']}: {field.get('type', '')}")
    for tr in decl.get("traits", []):
        defs.append(tr["name"])
        lines.append(f"trait {tr['name']}")
    return "\n".join(lines[:60]), defs


def _mojo_header_purpose(src: str) -> str:
    """First paragraph of the leading '#' comment block (mojo doc does not
    surface '#' comments, and that's where our module prose lives)."""
    lines: list[str] = []
    for line in src.split("\n"):
        if line.startswith("#"):
            lines.append(line.lstrip("#").strip())
        elif line.strip():
            break  # first non-comment, non-blank code line ends the header
    para: list[str] = []
    for line in lines:
        if not line:
            break
        para.append(line)
    return " ".join(" ".join(para).split())


def _extract_mojo_unit(
    rel: str, path: Path, area: str, decl: dict | None, mtime: float, chash: str
) -> dict:
    """One mojo unit dict, same shape contract as the py units."""
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        src = ""
    purpose, details, defs = "", "", []
    if decl is not None:
        details, defs = _flatten_mojo_decl(decl)
        # mojo doc splits the module docstring: first paragraph -> 'summary',
        # remainder -> 'description' (both must join, or the purpose loses
        # its opening sentence — the whole intent line for most modules).
        purpose = ((decl.get("summary") or "") + " " + (decl.get("description") or "")).strip()
    if not purpose:
        purpose = _mojo_header_purpose(src)
    if not purpose:
        purpose = path.stem.replace("_", " ")
    return {
        "rel": rel,
        "kind": "mojo",
        "area": area,
        "purpose": " ".join(purpose.split())[:240],
        "details": details,
        "defs": defs,
        "mtime": mtime,
        "hash": chash,
    }


def _mojo_content(u: dict) -> str:
    """Labeled content block for a mojo row (no cross-file wiring yet: the
    Makefile.mojo rules are wildcard-based, so no per-module make targets
    exist; mojo tests can't be AST-import-matched)."""
    parts = [f"purpose: {u['purpose']}"]
    if u["details"]:
        parts.append(f"api:\n{u['details'][:_DETAILS_CAP]}")
    if u["defs"]:
        shown = ", ".join(u["defs"][:_DEFS_CAP])
        if len(u["defs"]) > _DEFS_CAP:
            shown += f" (+{len(u['defs']) - _DEFS_CAP} more)"
        parts.append(f"defs: {shown}")
    return "\n".join(parts)


# --- TS footprint (corpus_uniformity S6) -------------------------------------


def _iter_ts_units(src_root: Path | None = None, types_root: Path | None = None):
    """Yield (rel, abs_path, area) for every first-party TS module.

    rel is 'frontend/src/<dir>/<name>.ts' (or /types/), built from the
    roots' own parents so monkeypatched tmp trees behave like the live
    tree. area mirrors the py convention: the package dir (core, views —
    'src' for root-level modules) for src, 'types' for declarations."""
    src_root = Path(src_root or TS_SRC_ROOT)
    types_root = Path(types_root or TS_TYPES_ROOT)
    prefix = src_root.parent.name  # 'frontend' live and in tmp trees alike
    if src_root.is_dir():
        for p in sorted(src_root.glob("**/*.ts")):
            yield (
                f"{prefix}/src/{p.relative_to(src_root).as_posix()}",
                p,
                p.parent.name,
            )
    if types_root.is_dir():
        for p in sorted(types_root.glob("*.ts")):
            yield f"{prefix}/types/{p.name}", p, "types"


def _run_ts_extract(path: Path, node_bin: str | None = None) -> str | None:
    """Raw extractor JSON text for one TS module, or None on any failure
    (node absent, extractor missing, timeout, nonzero exit) — the same
    silent-skip contract as _run_mojo_doc; callers must cache."""
    binary = node_bin if node_bin is not None else NODE_BIN
    if not binary or not TS_EXTRACTOR.is_file():
        return None
    try:
        r = subprocess.run(  # noqa: S603  # repo-local node + checked-in extractor
            [binary, str(TS_EXTRACTOR), str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(_REPO_ROOT),
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return r.stdout


def _unwrap_ts_decl(doc_json: str | None) -> dict | None:
    """Parse an extractor document (stored or freshly generated) to its
    decl dict; None on malformed input. Single gate that keeps both cache
    paths composing identical rows (the mojo unwrap-lesson)."""
    if doc_json is None:
        return None
    try:
        doc = jsonio.loads(doc_json)
    except jsonio.JSONDecodeError:
        return None
    return doc if isinstance(doc, dict) and "exports" in doc else None


def _ts_stored_doc(
    conn: sqlite3.Connection | None, rel: str, chash: str
) -> tuple[str | None, bool]:
    """(doc_json, is_exact) for a TS unit from the sidecar cache — the
    exact-hash copy, else the LAST stored one (regen fallback)."""
    if conn is None:
        return None, False
    try:
        row = conn.execute(
            "SELECT doc_json FROM script_search_ts_doc WHERE unit_path = ? AND content_hash = ?",
            (rel, chash),
        ).fetchone()
        if row is not None:
            return row[0], True
        old = conn.execute(
            "SELECT doc_json FROM script_search_ts_doc WHERE unit_path = ?",
            (rel,),
        ).fetchone()
        return (old[0], False) if old else (None, False)
    except sqlite3.Error, duckdb.Error:
        return None, False


def _ts_decl_cached(
    conn: sqlite3.Connection | None,
    rel: str,
    chash: str,
    path: Path,
    node_bin: str | None,
) -> dict | None:
    """Parsed extractor decl for a TS unit, content-addressed exactly like
    _mojo_decl_cached (regen only on hash change; failed regen falls back
    to the LAST stored JSON; --check also populates the cache)."""
    stored, exact = _ts_stored_doc(conn, rel, chash)
    if exact:
        return _unwrap_ts_decl(stored)
    generated = _run_ts_extract(path, node_bin)
    if generated is not None:
        decl = _unwrap_ts_decl(generated)
        if decl is not None:
            if conn is not None:
                try:
                    _doc_cache_write(conn, "script_search_ts_doc", rel, chash, generated)
                except sqlite3.Error, duckdb.Error:
                    pass
            return decl
    return _unwrap_ts_decl(stored)


def _flatten_ts_decl(decl: dict) -> tuple[str, list[str]]:
    """(details block, export names) from an extractor decl: one line per
    exported symbol — signature — JSDoc (mirrors _flatten_mojo_decl)."""
    lines: list[str] = []
    defs: list[str] = []
    for ex in decl.get("exports", []):
        defs.append(ex["name"])
        line = ex.get("signature") or ex["name"]
        doc = " ".join((ex.get("doc") or "").split())
        if doc:
            line += f" — {doc}"
        lines.append(line)
    return "\n".join(lines[:60]), defs


def _ts_header_purpose(src: str) -> str:
    """First paragraph of the leading block/line comment (where our module
    prose lives — the JS-syntax sibling of _mojo_header_purpose)."""
    text = src.lstrip("\ufeff").lstrip()
    lines: list[str] = []
    if text.startswith("/*"):
        end = text.find("*/")
        if end != -1:
            for raw in text[2:end].split("\n"):
                lines.append(raw.lstrip(" \t*").strip())
    else:
        for line in src.split("\n"):
            t = line.lstrip()
            if t.startswith("//"):
                lines.append(t.lstrip("/").strip())
            elif t.strip():
                break
    while lines and not lines[0]:
        lines.pop(0)  # the /** opener leaves a blank first line
    para: list[str] = []
    for line in lines:
        if not line:
            break
        para.append(line)
    return " ".join(" ".join(para).split())


def _extract_ts_unit(
    rel: str, path: Path, area: str, decl: dict | None, mtime: float, chash: str
) -> dict:
    """One ts unit dict, same shape contract as the py/mojo units."""
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        src = ""
    purpose, details, defs = "", "", []
    if decl is not None:
        details, defs = _flatten_ts_decl(decl)
        purpose = " ".join((decl.get("module_doc") or "").split())
    if not purpose:
        purpose = _ts_header_purpose(src)
    if not purpose:
        purpose = path.stem.replace("_", " ")
    return {
        "rel": rel,
        "kind": "ts",
        "area": area,
        "purpose": purpose[:240],
        "details": details,
        "defs": defs,
        "mtime": mtime,
        "hash": chash,
    }


def _ts_content(u: dict) -> str:
    """Labeled content block for a ts row (no cross-file wiring: no make
    targets run TS modules; the api.ts contract tests live Python-side)."""
    parts = [f"purpose: {u['purpose']}"]
    if u["details"]:
        parts.append(f"api:\n{u['details'][:_DETAILS_CAP]}")
    if u["defs"]:
        shown = ", ".join(u["defs"][:_DEFS_CAP])
        if len(u["defs"]) > _DEFS_CAP:
            shown += f" (+{len(u['defs']) - _DEFS_CAP} more)"
        parts.append(f"defs: {shown}")
    return "\n".join(parts)


def _stamp_model(conn: sqlite3.Connection, model_label: str, dims: int) -> None:
    """Record the embedding model + dims in script_search_info (apply only)."""
    conn.execute(SCRIPT_SEARCH_INFO_DDL)
    conn.executemany(
        "INSERT OR REPLACE INTO script_search_info (key, value) VALUES (?, ?)",
        [("embed_model", model_label), ("embed_dims", str(dims))],
    )


def _migrate_schema(conn: sqlite3.Connection) -> bool:
    """Drop a stale script_search so the new DDL applies (FTS5 can't ALTER
    TABLE ADD COLUMN; the rebuild repopulates anyway). True if dropped."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='script_search'"
    ).fetchone()
    if not row:
        return False
    if all(col in row[0] for col in _SCRIPT_SEARCH_COLUMNS):
        return False
    conn.execute("DROP TABLE script_search")
    return True


def _collect_mojo_units(
    units: list, units_meta: dict, conn, meta_only: bool, base: Path, mojo_src, mojo_tests, mojo_bin
) -> None:
    """Walk the Mojo corpus, appending units + meta hashes (2026-11-21
    lint-audit split out of _collect_units for the C901 budget)."""
    src_root = Path(mojo_src) if mojo_src else base / "Mojo" / "src"
    mojo_tests_root = Path(mojo_tests) if mojo_tests else base / "Mojo" / "tests"
    for rel, path, area in _iter_mojo_units(src_root, mojo_tests_root):
        try:
            mtime = path.stat().st_mtime
            src_bytes = path.read_bytes()
        except OSError:
            continue
        chash = hashlib.blake2b(src_bytes, digest_size=8).hexdigest()
        decl = None
        if not meta_only:
            decl = _mojo_decl_cached(conn, rel, chash, path, src_root, mojo_bin)
        units.append(_extract_mojo_unit(rel, path, area, decl, mtime, chash))
        units_meta[rel] = (mtime, chash)


def _collect_ts_units(
    units: list, units_meta: dict, conn, meta_only: bool, base: Path, ts_src, ts_types, node_bin
) -> None:
    """Walk the frontend TS corpus, appending units + meta hashes
    (2026-11-21 lint-audit split out of _collect_units)."""
    ts_src_root = Path(ts_src) if ts_src else base / "frontend" / "src"
    ts_types_root = Path(ts_types) if ts_types else base / "frontend" / "types"
    for rel, path, area in _iter_ts_units(ts_src_root, ts_types_root):
        try:
            mtime = path.stat().st_mtime
            src_bytes = path.read_bytes()
        except OSError:
            continue
        chash = hashlib.blake2b(src_bytes, digest_size=8).hexdigest()
        decl = None
        if not meta_only:
            decl = _ts_decl_cached(conn, rel, chash, path, node_bin)
        units.append(_extract_ts_unit(rel, path, area, decl, mtime, chash))
        units_meta[rel] = (mtime, chash)


def _collect_units(
    helpers_root,
    tests_root,
    app_py,
    makefile,
    conn=None,
    mojo_src=None,
    mojo_tests=None,
    mojo_bin=None,
    ts_src=None,
    ts_types=None,
    node_bin=None,
    meta_only: bool = False,
):
    """Extract every unit: py files + the Makefile + Mojo sources/tests +
    frontend TS modules. Returns (py_units, make_unit, units_meta) where
    units_meta keys the --check/incremental fingerprint. Mojo and TS units
    are APPENDED to py_units (they flow through the same
    compose/embed/write paths; kind='mojo' / kind='ts').

    Mojo and TS roots DERIVE from the helpers root's parent
    (<base>/Mojo/src|tests, <base>/frontend/src|types) when not passed
    explicitly — the VAULT_ROOT lesson applied to each corpus: tmp-tree
    tests that retarget helpers_root must not silently sweep the LIVE
    Mojo tree (and its ~3.5 s/file `mojo doc`) or the live frontend into
    their fixtures.

    ``meta_only`` (search_check_corpus_walk_s3 S1): --check needs only the
    (rel, mtime, hash) triples ``_source_staleness`` compares, plus
    ``by_kind`` from the iterator — never purpose/details/defs/imports or
    a Mojo `mojo doc` / tsc decl. Setting it skips the AST parse and the
    decl cache entirely (measured 2,909 ms -> 178.5 ms warm) and yields
    minimal unit dicts with exactly the fields the stale check reads;
    callers that need unit bodies must NOT set it. Both modes hash through
    :func:`_unit_hash` so a fresh store cannot read as stale."""
    py_units = []
    for rel, path, kind in _iter_py_units(helpers_root, tests_root, app_py):
        if meta_only:
            try:
                src = path.read_text(encoding="utf-8", errors="replace")
                mtime = path.stat().st_mtime
            except OSError:
                continue  # unreadable == absent, same as _extract_py_unit
            py_units.append({"rel": rel, "kind": kind, "mtime": mtime, "hash": _unit_hash(src)})
            continue
        unit = _extract_py_unit(path, rel, kind)
        if unit is not None:
            py_units.append(unit)
    make_unit = _extract_make_unit(makefile)
    units_meta = {u["rel"]: (u["mtime"], u["hash"]) for u in py_units}
    if make_unit is not None:
        units_meta[make_unit["rel"]] = (make_unit["mtime"], make_unit["hash"])
    base = Path(helpers_root or HELPERS_ROOT).parent
    _collect_mojo_units(py_units, units_meta, conn, meta_only, base, mojo_src, mojo_tests, mojo_bin)
    _collect_ts_units(py_units, units_meta, conn, meta_only, base, ts_src, ts_types, node_bin)
    return py_units, make_unit, units_meta


def _unit_bases(helpers_root, tests_root, app_py, makefile) -> list[Path]:
    """Candidate repo roots for resolving a stored unit path ('helpers/x.py'
    etc.) back to an abs path — the PARENTS of the four corpus roots, so
    monkeypatched tmp trees resolve like the live tree."""
    bases = []
    for p in (
        helpers_root or HELPERS_ROOT,
        tests_root or TESTS_ROOT,
        app_py or APP_PY,
        makefile or MAKEFILE,
    ):
        base = Path(p).parent
        if base not in bases:
            bases.append(base)
    return bases


def _stored_meta(conn) -> dict[str, tuple[float, str]]:
    return {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT unit_path, mtime, content_hash FROM script_search_meta"
        ).fetchall()  # fetchall: duckdb conns are not row-iterable (S1 lesson)
    }


def _write_full(
    conn: sqlite3.Connection,
    all_rows: list[tuple],
    units_meta: dict,
    model_label: str | None,
    embed_dims: int,
) -> bool:
    """Full rewrite (the convergence pass). Returns content_changed — the
    zero-churn stat (the maint_full_zero_churn lesson); tuple() each stored
    row because sqlite3.Row never == a plain tuple."""
    from collections import Counter

    stored = [
        tuple(r)
        for r in conn.execute(
            f"SELECT {_ROW_COLS} FROM script_search"  # noqa: S608  # interpolates the fixed column-list constant only
        )
    ]
    content_changed = Counter(stored) != Counter(all_rows)
    with conn:
        conn.execute("DELETE FROM script_search")
        conn.executemany(
            f"INSERT INTO script_search ({_ROW_COLS}) "  # noqa: S608  # fixed column list
            f"VALUES (?, ?, ?, ?, ?, ?, ?)",
            all_rows,
        )
        conn.execute("DELETE FROM script_search_meta")
        conn.executemany(
            "INSERT OR REPLACE INTO script_search_meta "
            "(unit_path, mtime, content_hash) VALUES (?, ?, ?)",
            [(u, m, h) for u, (m, h) in sorted(units_meta.items())],
        )
        if model_label is not None:
            _stamp_model(conn, model_label, embed_dims)
    return content_changed


def _write_incremental(
    conn: sqlite3.Connection,
    all_rows: list[tuple],
    units_meta: dict,
    stored_meta: dict,
    model_label: str | None,
    embed_dims: int,
) -> tuple[int, int]:
    """Row-keyed diff write: only titles whose tuple moved get
    DELETE+INSERT; meta is refreshed for changed units and GC'd for
    vanished ones. Returns (upserts, deletes)."""
    stored_by_title: dict[str, tuple] = {
        r[0]: tuple(r)
        for r in conn.execute(
            f"SELECT {_ROW_COLS} FROM script_search"  # noqa: S608  # interpolates the fixed column-list constant only
        )
    }
    new_by_title = {r[0]: r for r in all_rows}
    to_delete = [t for t in stored_by_title if t not in new_by_title]
    to_upsert = [t for t, row in new_by_title.items() if stored_by_title.get(t) != row]
    changed_units = [
        u for u in units_meta if u not in stored_meta or stored_meta[u][1] != units_meta[u][1]
    ]
    with conn:
        for t in to_delete:
            conn.execute("DELETE FROM script_search WHERE title = ?", (t,))
        for t in to_upsert:
            conn.execute("DELETE FROM script_search WHERE title = ?", (t,))
            conn.executemany(
                f"INSERT INTO script_search ({_ROW_COLS}) "  # noqa: S608  # fixed column list
                f"VALUES (?, ?, ?, ?, ?, ?, ?)",
                [new_by_title[t]],
            )
        for u in stored_meta:
            if u not in units_meta:
                conn.execute("DELETE FROM script_search_meta WHERE unit_path = ?", (u,))
        conn.executemany(
            "INSERT OR REPLACE INTO script_search_meta "
            "(unit_path, mtime, content_hash) VALUES (?, ?, ?)",
            [(u, *units_meta[u]) for u in changed_units],
        )
        if (to_upsert or to_delete) and model_label is not None:
            _stamp_model(conn, model_label, embed_dims)
    return len(to_upsert), len(to_delete)


def _resolve_embedder(conn, write: bool, stats: dict, embed_fn=None) -> tuple:
    """Embedder + dims + model label + gemma flag for a rebuild run
    (helper keeps rebuild()'s decision count down — C901)."""
    if embed_fn is not None:
        return embed_fn, rds._PSEUDO_DIMS, None, False
    if write:
        resolved, embed_dims, model_label, gemma_active = resolve_script_embedder()
        stats["embed_model"] = model_label
        # Top-level demotion guard (helpers.core.gemma_embedder,
        # 2026-10-08): a gemma-stamped index is never silently
        # re-embedded by the fallback model — that un-migrated the
        # stamp AND purged its cache twice in one day. SCRIPT_
        # EMBEDDER=granite is the explicit escape.
        gemma_embedder.guard_gemma_stamp(
            _script_stored_embed_model(conn),
            model_label,
            os.environ.get(SCRIPT_EMBEDDER_ENV),
        )
        if model_label != f"dry-run-v{rds._PSEUDO_DIMS}":
            # NO automatic model-difference purge, on EITHER path
            # (2026-10-08: a sidecar-down granite fallback purged
            # the gemma rows — the third purge incident). The
            # script cohort is multi-model by adoption design; the
            # non-active model's rows are the rollback path, and
            # dead-text eviction is `make embed-gc`.
            resolved = CachedEmbed(resolved, model_label, conn, source="script")
        return resolved, embed_dims, model_label, gemma_active
    # --check: verdict is unit content-hash — skip model
    # resolution + sidecar cache lookups (mirror of the
    # rebuild_note_search / rebuild_doc_search change).
    return rds._noop_embed, rds._PSEUDO_DIMS, None, False


def _source_staleness(conn, units_meta: dict) -> tuple[dict, dict]:
    """Freshness verdict: unit-level diff of corpus vs stored meta
    (hash-exact; every content change flows through some unit's text,
    including the cross-file inputs of script rows). mtime is only
    the carry hint, never verdict input — worktree/checkout mtime
    skew on identical content must not flag drift (2026-08-30)."""
    stored_meta = _stored_meta(conn)
    stale_new = sorted(u for u in units_meta if u not in stored_meta)
    stale_deleted = sorted(u for u in stored_meta if u not in units_meta)
    stale_changed = sorted(
        u for u in units_meta if u in stored_meta and stored_meta[u][1] != units_meta[u][1]
    )
    stats_part = {
        "stale_new": stale_new,
        "stale_changed": stale_changed,
        "stale_deleted": stale_deleted,
        "index_stale": bool(stale_new or stale_changed or stale_deleted),
    }
    return stats_part, stored_meta


def rebuild(  # noqa: C901  # rebuild: stage ladder
    db_path: Path | None = None,
    write: bool = True,
    incremental: bool = False,
    embed_fn=None,
    helpers_root: Path | None = None,
    tests_root: Path | None = None,
    app_py: Path | None = None,
    makefile: Path | None = None,
) -> dict:
    """Rebuild the script_search FTS index. Returns a stats dict."""
    from datetime import datetime

    from helpers.maintenance.maint_timing import current as _mt_timer

    db_path = Path(db_path) if db_path is not None else SCRIPT_DB
    if db_path.suffix.lower() == ".duckdb":
        # duckdb_rebuild_incremental_carry S3: the DuckDB-native store
        # carries a row-keyed delta; --full forces the replacement rebuild.
        return rebuild_script_duckdb(
            db_path,
            write=write,
            incremental=incremental,
            embed_fn=embed_fn,
            helpers_root=helpers_root,
            tests_root=tests_root,
            app_py=app_py,
            makefile=makefile,
        )

    conn = connect_script_db(db_path)
    stats: dict = {}
    _mt = _mt_timer()  # None outside a CLI run (tests): all timing below is a no-op
    try:
        migrated = _migrate_schema(conn)
        conn.execute(SCRIPT_SEARCH_DDL)
        conn.execute(SCRIPT_SEARCH_META_DDL)
        conn.execute(SCRIPT_SEARCH_INFO_DDL)
        conn.execute(MOJO_DOC_DDL)
        conn.execute(TS_DOC_DDL)
        # Resolve the embedder once; internally-resolved embedders get the
        # shared (sha256, model) sidecar cache (Attached as <sidecar>_vec.db —
        # shared text populations with the other indexers are free cache hits).
        embed_fn, embed_dims, model_label, gemma_active = _resolve_embedder(
            conn, write, stats, embed_fn
        )

        _collect_started = datetime.now()
        py_units, make_unit, units_meta = _collect_units(
            helpers_root,
            tests_root,
            app_py,
            makefile,
            conn=conn,
        )
        if _mt:
            _mt.record_phase(
                "collect",
                _collect_started,
                datetime.now(),
                extra=f"units={len(units_meta)}",
            )
        _compose_started = datetime.now()
        all_rows = _compose_rows(py_units, make_unit, embed_fn, gemma=gemma_active)
        if _mt:
            _mt.record_phase(
                "compose_embed",
                _compose_started,
                datetime.now(),
                extra=f"rows={len(all_rows)}",
            )

        if isinstance(embed_fn, CachedEmbed):
            stats["embed_cache_hits"] = embed_fn.hits
            stats["embed_cache_misses"] = embed_fn.misses
            if embed_fn.dirty:
                # Commit cache rows NOW (the --check pre-warm lesson).
                conn.commit()

        stats["total_units"] = len(units_meta)
        stats["total_rows"] = len(all_rows)
        stats["embedded"] = sum(1 for r in all_rows if r[6])
        stats["migrated"] = migrated

        # Freshness verdict: unit-level diff of corpus vs stored meta
        # (hash-exact; every content change flows through some unit's text,
        # including the cross-file inputs of script rows). mtime is only
        # the carry hint, never verdict input — worktree/checkout mtime
        # skew on identical content must not flag drift (2026-08-30).
        stored_meta = _stored_meta(conn)
        stale_new = sorted(u for u in units_meta if u not in stored_meta)
        stale_deleted = sorted(u for u in stored_meta if u not in units_meta)
        stale_changed = sorted(
            u for u in units_meta if u in stored_meta and stored_meta[u][1] != units_meta[u][1]
        )
        stats["stale_new"] = stale_new
        stats["stale_changed"] = stale_changed
        stats["stale_deleted"] = stale_deleted
        stats["index_stale"] = bool(stale_new or stale_changed or stale_deleted)

        if not write:
            print(
                f"(--check mode: would index {stats['total_units']} units / "
                f"{stats['total_rows']} rows)",
                file=sys.stderr,
            )
            _print_staleness(stats)
            return stats

        _write_started = datetime.now()
        if not incremental:
            stats["mode"] = "full"
            stats["content_changed"] = _write_full(
                conn, all_rows, units_meta, model_label, embed_dims
            )
            stats["indexed"] = conn.execute("SELECT COUNT(*) FROM script_search").fetchone()[0]
            if _mt:
                _mt.record_phase("write", _write_started, datetime.now())
            return stats

        # Incremental: rows were recomposed for everyone (cross-file
        # inputs), but WRITES are row-keyed — only titles whose tuple moved
        # get DELETE+INSERT, so a no-change cycle writes nothing.
        stats["mode"] = "incremental"
        stats["upserts"], stats["deletes"] = _write_incremental(
            conn, all_rows, units_meta, stored_meta, model_label, embed_dims
        )
        if stats["upserts"] or stats["deletes"]:
            # S3 (duckdb_rebuild_incremental_carry): the native FTS shadow
            # is one-shot - plain DML leaves it stale and lexical search
            # would silently miss the delta until the next --full.
            rbc.refresh_fts_shadow(conn, "script_search")
        stats["indexed"] = conn.execute("SELECT COUNT(*) FROM script_search").fetchone()[0]
        if _mt:
            _mt.record_phase("write", _write_started, datetime.now())
        return stats
    finally:
        conn.close()


def _print_staleness(stats: dict) -> None:
    """--check verdict: FRESH, or the drift breakdown + remediation
    (mirrors rebuild_doc_search / sync_sector_wikilinks --check shape)."""
    rbc.print_staleness(
        stats,
        count_key="total_units",
        unit="units",
        refresh_cmd="python3 helpers/maintenance/rebuild_script_search.py",
    )


# --- read-path gates (script_query CLI; an /api endpoint would reuse these) ---


def script_index_ready(conn) -> bool:
    """True when the script_search table exists (at least one rebuild ran).

    Uses the funnel's shared ``is_duckdb_conn`` so the ``_DuckDBConn`` proxy
    takes the DuckDB branch, exactly like :func:`search_scripts` should.
    """
    try:
        if is_duckdb_conn(conn):
            row = conn.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_name = 'script_search'"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='script_search'"
            ).fetchone()
    except Exception:  # noqa: S110  # engine error / absent store -> not ready
        return False
    return row is not None


def _scan_disk_units(bases: list[Path]) -> set[str]:
    """Unit paths visible on disk under the candidate roots ('helpers/x.py',
    'tests/y.py', 'app.py', 'Makefile', 'Mojo/src/<pkg>/<n>.mojo',
    'Mojo/tests/<n>.mojo', 'frontend/src/<dir>/<n>.ts',
    'frontend/types/<n>.ts') — the stale probe's corpus walk (rel-path
    convention matches _iter_py_units/_iter_mojo_units/_iter_ts_units)."""
    on_disk: set[str] = set()
    for base in bases:
        for name in ("helpers", "tests"):
            root = base / name
            if not root.is_dir():
                continue
            for p in root.rglob("*.py"):
                if p.name != "__init__.py":
                    on_disk.add(f"{name}/{p.relative_to(root).as_posix()}")
        if (base / "app.py").is_file():
            on_disk.add("app.py")
        if (base / "Makefile").is_file():
            on_disk.add("Makefile")
        on_disk.update(_scan_mojo_units(base))
        on_disk.update(_scan_ts_units(base))
    return on_disk


def _scan_mojo_units(base: Path) -> set[str]:
    """Mojo source/test unit paths under one candidate base (rel-path
    convention matches _iter_mojo_units)."""
    units: set[str] = set()
    mojo_src = base / "Mojo" / "src"
    if mojo_src.is_dir():
        for p in mojo_src.rglob("*.mojo"):
            units.add(f"Mojo/src/{p.relative_to(mojo_src).as_posix()}")
    mojo_tests = base / "Mojo" / "tests"
    if mojo_tests.is_dir():
        for p in mojo_tests.glob("*.mojo"):
            units.add(f"Mojo/tests/{p.name}")
    return units


def _scan_ts_units(base: Path) -> set[str]:
    """TS module unit paths under one candidate base (rel-path convention
    matches _iter_ts_units). MANDATORY companion of the ts corpus: without
    it, TS rows in script_search_meta would read as permanently stale."""
    units: set[str] = set()
    ts_src = base / "frontend" / "src"
    if ts_src.is_dir():
        for p in ts_src.rglob("*.ts"):
            units.add(f"frontend/src/{p.relative_to(ts_src).as_posix()}")
    ts_types = base / "frontend" / "types"
    if ts_types.is_dir():
        for p in ts_types.glob("*.ts"):
            units.add(f"frontend/types/{p.name}")
    return units


def _units_current(
    meta: dict[str, tuple[float, str]], on_disk: set[str], bases: list[Path]
) -> bool:
    """True when every on-disk unit matches the stored meta.

    mtime_gate S1 (sibling leg): content decides, mtime is only the fast
    path — a mtime mismatch is *suspect*, so hash-verify (blake2b-8 of the
    source bytes, the writer's own identity of record) before judging.
    Cross-tree --allow-stale applies legitimately carry hash-equal units
    under the other tree's mtimes; a raw mtime comparison flagged the
    whole index stale until a full rebuild (2026-10-13 doc-leg incident).
    Fails closed: unreadable unit ⇒ stale.
    """
    for rel in on_disk:
        prev = meta.get(rel)
        if prev is None:
            return False
        abs_path = next((b / rel for b in bases if (b / rel).exists()), None)
        if abs_path is None:
            return False
        try:
            if abs_path.stat().st_mtime == prev[0]:
                continue  # fast path: mtime match ⇒ unchanged
            if (
                not prev[1]
                or hashlib.blake2b(abs_path.read_bytes(), digest_size=8).hexdigest() != prev[1]
            ):
                return False  # hash differs (or missing) ⇒ stale
        except OSError:
            return False  # unreadable ⇒ stale (fail closed)
    return True


def script_index_stale(
    conn: sqlite3.Connection,
    *,
    helpers_root: Path | None = None,
    tests_root: Path | None = None,
    app_py: Path | None = None,
    makefile: Path | None = None,
) -> bool:
    """True when the corpus differs from script_search_meta (unit set or
    mtimes) — the cheap read-path staleness probe (~190 stats). Any error
    counts as stale (safe side)."""
    try:
        meta = {
            r[0]: (r[1], r[2])
            for r in conn.execute(
                "SELECT unit_path, mtime, content_hash FROM script_search_meta"
            ).fetchall()
            # fetchall: duckdb conns are not row-iterable (S1 lesson)
        }
    except Exception:  # noqa: S110  # engine error / absent meta -> stale (safe side)
        return True
    if not meta:
        return True
    bases = _unit_bases(helpers_root, tests_root, app_py, makefile)
    on_disk = _scan_disk_units(bases)
    if meta.keys() - on_disk:
        return True
    return not _units_current(meta, on_disk, bases)


# --- query core (shared by helpers/misc/script_query; future /api/scripts) ---


def _script_stored_embed_dims(conn: sqlite3.Connection) -> int | None:
    """Dims of the first stored script_search embedding, or None when empty.

    Same contract as rebuild_doc_search.stored_embed_dims — duplicated (not
    imported) because that helper hardcodes the doc_search table name; a
    mismatch here means the cosine leg must degrade to BM25-only."""
    try:
        row = conn.execute(
            "SELECT embedding FROM script_search "
            "WHERE embedding IS NOT NULL AND embedding != '' LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: S110  # missing table / corrupt index -> None
        return None
    if not row or not row[0]:
        return None
    vec = load_vec(row[0])
    return len(vec) if vec else None


def _script_stored_embed_model(conn: sqlite3.Connection) -> str | None:
    """Index-side model label from script_search_info, or None when the
    sidecar predates the stamp (dims-only back-compat, not a reject)."""
    try:
        row = conn.execute(
            "SELECT value FROM script_search_info WHERE key = 'embed_model'"
        ).fetchone()
    except Exception:  # noqa: S110  # missing table on old sidecars -> None
        return None
    return row[0] if row else None


def _knn_backend() -> str:
    """Cosine-leg backend selector (rust_cosine_knn_port S2/S3, 2026-10-25).

    ``SCRIPT_KNN`` env: ``auto`` (default) → rust if the abi3 module
    imports, else numpy, else the pure loop; explicit ``numpy`` / ``rust``
    / ``pure`` overrides. Measured LIVE corpus 705×512 with the bytes
    fast path (2026-10-25): rust 1.12 ms (892 q/s) > numpy 2.76 ms
    (363 q/s) > pure 33.3 ms (30 q/s) — at production shape one fused
    Rust pass beats numpy's per-ufunc dispatch; on a 5k×384 synthetic
    numpy's BLAS matvec leads (3,100 vs 367 q/s), so the override exists
    for larger shapings. Every fast path degrades to the pure loop on
    any failure (hybrid must degrade, never 500 — app.py doctrine).
    """
    import os

    return os.environ.get("SCRIPT_KNN", "auto")


def _cosine_rank_rows(
    q_vec: list[float],
    rids: list[int],
    vecs: list[list[float]],
    blobs: list[bytes | str | None] | None = None,
) -> tuple[list[tuple[int, float]], dict[int, float]]:
    """Score decoded (rowid, vec) pairs against q_vec across backends.

    ``blobs`` (the RAW stored column values) enable the zero-copy fast
    path: when every blob is a 4*dim f32 binary row (the post-blob-migration
    shape), the matrix is built by ``np.frombuffer(b"".join(...))`` — the
    list→array conversion of 705×512 python floats measured ~10 ms/query
    and dominated BOTH kernels before this (live bench 2026-10-25: numpy
    10.9 ms ≈ rust 11.0 ms ≈ conversion-bound).

    Backend parity is pinned by tests/test_cosine_knn_backends.py; the pure
    loop is the semantic reference (stable sort; zero-norm rows score 0.0
    exactly like the original _cosine_leg loop).
    """
    import numpy as np

    backend = _knn_backend()
    dim4 = 4 * len(q_vec)
    matrix = None
    if (
        blobs is not None
        and len(blobs) == len(rids)
        and all(isinstance(b, (bytes, bytearray)) and len(b) == dim4 for b in blobs)
    ):
        from typing import cast

        raw = cast("list[bytes | bytearray]", blobs)
        matrix = np.frombuffer(b"".join(raw), dtype="<f4").reshape(len(rids), len(q_vec))
    if matrix is None:
        matrix = np.asarray(vecs, dtype=np.float32)
    qn = np.asarray(q_vec, dtype=np.float32)
    if backend in ("auto", "rust"):
        try:
            # Dynamic import: the module is OPTIONAL (box-local abi3 wheel
            # built from Rust/cosine_knn — absent on machines without the
            # build), so the static deptry scan must not treat it as a
            # declared dep. Same availability-follows pattern as the
            # embedder selector.
            import importlib

            cosine_knn = importlib.import_module("cosine_knn")

            top = cosine_knn.knn(np.ascontiguousarray(qn), np.ascontiguousarray(matrix), len(rids))
            scored = [(rids[row], float(score)) for row, score in top]
            return scored, {rids[row]: float(score) for row, score in top}
        except ImportError:  # auto without the module -> numpy below
            if backend == "rust":
                pass  # explicit rust stays silent-fallback (never 500)
        except Exception:  # noqa: S110  # degrade, never 500
            pass
    if backend in ("auto", "numpy"):
        try:
            denom = np.linalg.norm(matrix, axis=1) * np.linalg.norm(qn)
            sims = np.where(denom > 0.0, (matrix @ qn) / np.where(denom > 0.0, denom, 1.0), 0.0)
            order = np.argsort(-sims, kind="stable")
            return (
                [(rids[i], float(sims[i])) for i in order],
                {rids[i]: float(sims[i]) for i in order},
            )
        except Exception:  # noqa: S110  # degrade to the pure loop, never 500
            pass
    # pure reference loop (unchanged semantics from the pre-S2 _cosine_leg)
    norm_q = sum(x * x for x in q_vec) ** 0.5 or 1.0
    scored: list[tuple[int, float]] = []
    sims: dict[int, float] = {}
    for rid, vec in zip(rids, vecs):
        norm_v = sum(x * x for x in vec) ** 0.5 or 1.0
        sim = sum(a * b for a, b in zip(q_vec, vec)) / (norm_q * norm_v)
        scored.append((rid, sim))
        sims[rid] = sim
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored, sims


def _cosine_leg(
    conn: sqlite3.Connection,
    q: str,
    query_vec: rbc.QueryVector | None = None,
    *,
    key_col: str = "rowid",
) -> tuple[list[tuple[int, float]], dict[int, float]]:
    """Cosine ranking: (scored [(key, sim)] sorted desc, sims map), keyed on key_col.

    ([], {}) when the embedder is unavailable or the stored dims mismatch —
    the BM25 leg then carries the whole ranking (same degradation contract
    as rebuild_doc_search.search_docs). ``query_vec`` (shared_query_vector):
    a parent-fanned-out embedding used instead of a local model load when
    its stamp matches; on mismatch the leg embeds locally as before.

    Scoring runs through _cosine_rank_rows (SCRIPT_KNN backend selector:
    numpy default, rust opt-in, pure fallback — rust_cosine_knn_port S2)."""
    if key_col not in ("rowid", "id"):
        raise ValueError(f"key_col must be 'rowid' or 'id', got {key_col!r}")
    try:
        idx_dims = _script_stored_embed_dims(conn)
        q_vec: list[float] | None = None
        if query_vec is not None:
            q_vec = rbc.check_query_vector(_script_stored_embed_model(conn), idx_dims, query_vec)
        if q_vec is None:
            # Stamp decides the query backend (never the env): the query
            # must live in the index's vector space.
            embed_q, _dims = query_embedder(_script_stored_embed_model(conn))
            candidate = embed_q(q)
            if idx_dims != len(candidate):
                return [], {}
            q_vec = candidate
    except Exception:  # noqa: S110  # embedder unavailable -> BM25 only
        return [], {}
    rids: list[int] = []
    vecs: list[list[float]] = []
    blobs: list[bytes | str | None] = []
    for rid, emb in conn.execute(
        f"SELECT {key_col}, embedding FROM script_search WHERE embedding IS NOT NULL AND embedding != ''"  # noqa: S608  # key_col is a whitelisted identifier (rowid|id)
    ).fetchall():  # fetchall: duckdb conns are not row-iterable (S1 lesson)
        # Stored embeddings are vec_codec blobs (dump_vec), NOT JSON —
        # json.loads here decoded zero rows and silently killed the cosine
        # leg (mode never "hybrid", similarity always null). Found via the
        # unified_search S1 endpoint tests 2026-09-12; load_vec matches the
        # doc-side decode (rds.search_docs uses it for the same loop).
        vec = load_vec(emb)
        if not vec or len(vec) != len(q_vec):
            continue
        rids.append(rid)
        vecs.append(vec)
        blobs.append(emb)
    return _cosine_rank_rows(q_vec, rids, vecs, blobs=blobs)


def _rows_by_rid(
    conn: sqlite3.Connection,
    kind: str | None,
    area: str | None,
    *,
    key_col: str = "rowid",
) -> dict[int, sqlite3.Row]:
    """key_col -> row map for cosine-only candidates, filtered like the page
    (UNINDEXED kind/area can't take part in MATCH, but a plain Python-side
    predicate is free at this scale). key_col: 'rowid' (SQLite path) or
    'id' (DuckDB path — the explicit id column, not the implicit rowid)."""
    if key_col not in ("rowid", "id"):
        raise ValueError(f"key_col must be 'rowid' or 'id', got {key_col!r}")

    def _match(r) -> bool:
        return (kind is None or r[2] == kind) and (area is None or r[4] == area)

    return {
        r[0]: r
        for r in conn.execute(
            f"SELECT {key_col}, title, kind, rel_path, area, purpose, content FROM script_search"  # noqa: S608  # key_col is a whitelisted identifier (rowid|id)
        ).fetchall()  # fetchall: duckdb conns are not row-iterable (S1 lesson)
        if _match(r)
    }


def _fuse_scores(
    candidates: list[tuple[int, sqlite3.Row, str]], cos_rank: dict[int, int] | None
) -> list[tuple[float, sqlite3.Row, str]]:
    """RRF-fuse (bm25_pos, row, snippet) candidates into sorted hits
    (the shared two-leg formula, same as search_docs)."""
    worst = len(cos_rank) if cos_rank else 0
    return rrf_two_leg(candidates, cos_rank, worst)


def _fused_hits(
    conn: sqlite3.Connection,
    page: list[sqlite3.Row],
    scored: list[tuple[int, float]],
    cos_rank: dict[int, int] | None,
    *,
    kind: str | None,
    area: str | None,
    limit: int,
    offset: int,
) -> list[tuple[float, sqlite3.Row, str]]:
    """Final hit page: union the BM25 page with cosine-only candidates
    (content-head snippets — no lexical match to mark), fuse, window by
    offset+limit. The fused head is pool-independent, so pagination stays
    consistent."""
    candidates: list[tuple[int, sqlite3.Row, str]] = [
        (pos, row, row[8]) for pos, row in enumerate(page)
    ]
    if cos_rank is not None:
        page_rids = {row[0] for row in page}
        rows_by_rid = _rows_by_rid(conn, kind, area)
        extra_pos = 0
        for rid, _sim in scored[: limit + offset]:
            if rid in page_rids:
                continue
            row = rows_by_rid.get(rid)
            if row is None:
                continue
            head = " ".join((row[6] or "").split())[:200]
            candidates.append((len(page) + extra_pos, row, head))
            extra_pos += 1
    return _fuse_scores(candidates, cos_rank)[offset : offset + limit]


def _hit_dicts(hits: list[tuple[float, sqlite3.Row, str]], sims: dict[int, float]) -> list[dict]:
    """Shape fused hits into result dicts — keys always present (null when
    no cosine leg) so future API surfaces get uniform shapes (the
    TS-contract lesson)."""
    return [
        {
            "path": row[3],
            "title": row[1],
            "kind": row[2],
            "area": row[4],
            "purpose": row[5],
            "snippet": snippet,
            "score": round(rrf, 6),
            "similarity": round(sims[row[0]], 6) if row[0] in sims else None,
        }
        for rrf, row, snippet in hits
    ]


def _vector_hits(
    conn: sqlite3.Connection,
    scored: list[tuple[int, float]],
    sims: dict[int, float],
    kind: str | None,
    area: str | None,
    limit: int,
    offset: int,
    *,
    key_col: str = "rowid",
) -> list[tuple[float, sqlite3.Row, str]]:
    """Vector-only page: cosine-ranked rows (kind/area-filtered like the
    BM25 page), score = cosine similarity (no RRF — there is nothing to
    fuse). A dead cosine leg yields an empty page, never a silent BM25
    substitution (the mode says "vector"; the fan-out's other legs still
    answer). Snippet = content head, same as cosine-only extras above.
    key_col must match the cosine leg's key (rowid for SQLite, id for
    DuckDB) or the rows_by_rid lookup misses every row."""
    rows_by_rid = _rows_by_rid(conn, kind, area, key_col=key_col)
    hits: list[tuple[float, sqlite3.Row, str]] = []
    for rid, sim in scored[: limit + offset]:
        row = rows_by_rid.get(rid)
        if row is None:
            continue
        head = " ".join((row[6] or "").split())[:200]
        hits.append((sim, row, head))
    return hits[offset : offset + limit]


# Code-punctuation triggers: a multi-token query containing one of these
# is an exact invocation/identifier, not a paraphrase (assessment §5.2 —
# fixed fusion weights fail one side or the other, so the router splits
# by query shape instead of weighting).
_ROUTER_CODE_CHARS = ("_", "--", "::", "(", ")", "/")


def is_identifier_query(q: str) -> bool:
    """True when q is identifier-shaped: a single bare token, or a
    multi-token query carrying code punctuation (an exact invocation like
    `rev-list --all --objects`). Natural-language paraphrase (the
    vector-primary surface) rarely contains these markers. Public for
    the contract test; the bank in helpers/misc/script_eval_questions.json
    pins the boundary."""
    toks = q.split()
    if not toks:
        return False
    if len(toks) == 1:
        return True
    return any(c in q for c in _ROUTER_CODE_CHARS)


def _is_gemma_index(conn: sqlite3.Connection) -> bool:
    """True when the connected index is gemma-stamped (the shape switch
    below keys on the stamp, never the env — mixed-version sidecars rank
    in their own space)."""
    try:
        return _script_stored_embed_model(conn) == gemma_embedder.MODEL_LABEL
    except Exception:  # noqa: S110  # no stamp table -> granite-era sidecar
        return False


def search_scripts(
    conn: sqlite3.Connection,
    q: str,
    limit: int = 25,
    offset: int = 0,
    *,
    kind: str | None = None,
    area: str | None = None,
    hybrid: bool = True,
    query_vec: rbc.QueryVector | None = None,
    vector_only: bool = False,
) -> dict:
    """Hybrid BM25 + cosine search over script_search. Never raises.

    Same candidate-union + RRF design as rebuild_doc_search.search_docs
    (the vector leg is a co-equal retriever for OR-joined question-shaped
    tokens); differs in filtering on UNINDEXED kind/area columns (cheap at
    ~200 rows) and NO per-file diversification cap — every row already IS
    a distinct script/test/target.

    Vector-primary (script_search_gemma_adoption S2): on a gemma-stamped
    index the default shape routes by query — identifier-shaped queries
    take the lexical path (BM25 owns exact lookups), everything else goes
    vector-only (the 0.964 arm; equal-weight RRF dilutes it to 0.908).
    Granite-stamped indexes keep today's hybrid default untouched.
    Explicit vector_only=True forces the vector shape on any index;
    explicit hybrid=False keeps the BM25 shape on any index."""
    if is_duckdb_conn(conn):
        return _search_scripts_duckdb(
            conn,
            q,
            limit,
            offset,
            kind=kind,
            area=area,
            hybrid=hybrid,
            query_vec=query_vec,
            vector_only=vector_only,
        )
    expr = rds.fts_match_expr(q)
    if not expr:
        return {"mode": "bm25", "results": []}
    # Shape switch: explicit flags always win; otherwise a gemma-stamped
    # index routes (identifier -> lexical, paraphrase -> vector-only) and
    # a granite index keeps the hybrid default. BM25 owns exact lookups
    # (27/27 at rank 1, every leg — assessment §3.4).
    gemma_idx = hybrid and not vector_only and _is_gemma_index(conn)
    routed_vector = vector_only or (gemma_idx and not is_identifier_query(q))
    routed_lexical = gemma_idx and is_identifier_query(q)
    where = "script_search MATCH ?"
    params: list = [expr]
    if kind:
        where += " AND kind = ?"
        params.append(kind)
    if area:
        where += " AND area = ?"
        params.append(area)
    try:
        page = conn.execute(
            f"SELECT rowid, title, kind, rel_path, area, purpose, embedding, rank, "  # noqa: S608  # WHERE is fully parameterized; f-string interpolates fixed column list only
            f"snippet(script_search, 5, '<mark>', '</mark>', ' … ', 16) AS snip "
            f"FROM script_search WHERE {where} "
            f"ORDER BY bm25(script_search, 2.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0) "
            f"LIMIT ?",
            [*params, limit + offset],
        ).fetchall()
    except sqlite3.Error:
        return {"mode": "bm25", "results": []}

    scored, sims = (
        _cosine_leg(conn, q, query_vec)
        if (routed_vector or (hybrid and not routed_lexical))
        else ([], {})
    )
    if routed_vector:
        return {
            "mode": "vector",
            "results": _hit_dicts(
                _vector_hits(conn, scored, sims, kind, area, limit, offset), sims
            ),
        }
    cos_rank = {rid: pos for pos, (rid, _s) in enumerate(scored)} if scored else None
    hits = _fused_hits(
        conn,
        page,
        scored,
        cos_rank,
        kind=kind,
        area=area,
        limit=limit,
        offset=offset,
    )
    mode = "hybrid" if cos_rank is not None else "bm25"
    return {"mode": mode, "results": _hit_dicts(hits, sims)}


def _summary_line(stats: dict) -> str:
    return (
        f"script_search: {stats.get('total_units', 0)} units / "
        f"{stats.get('total_rows', 0)} rows "
        f"({stats.get('embed_model', 'n/a')})"
    )


# ---------------------------------------------------------------------------
# DuckDB-native sidecar (duckdb_sidecar_fold S3, 2026-11-15)
#
# Native FTS (fts_main_script_search.match_bm25) over a composed searchtext
# (title + content — the legacy bm25 weight matrix, title 2.0 / content
# 1.0; purpose rides inside content as the "purpose:" block). kind/rel_path/
# area become plain SQL columns (better filters than the legacy UNINDEXED
# FTS5 columns). The doc/memory S1/S2 lessons apply unchanged: native
# duckdb cache handle (embed-store fold S0), replacement rebuild, no
# snippet()/highlight() (rds._highlight_window replacement). The mojo/ts
# content-addressed doc caches live in the same duckdb store (same tables).
SCRIPT_DUCKDB_DDL = """
CREATE TABLE IF NOT EXISTS script_search (
  id BIGINT PRIMARY KEY,
  title TEXT,
  kind TEXT,
  rel_path TEXT,
  area TEXT,
  purpose TEXT,
  content TEXT,
  embedding BLOB,
  searchtext TEXT
)
"""
SCRIPT_DUCKDB_META_DDL = """
CREATE TABLE IF NOT EXISTS script_search_meta (
  unit_path TEXT PRIMARY KEY,
  mtime REAL NOT NULL,
  content_hash TEXT NOT NULL
)
"""
SCRIPT_DUCKDB_INFO_DDL = """
CREATE TABLE IF NOT EXISTS script_search_info ( key TEXT PRIMARY KEY, value TEXT NOT NULL)
"""
SCRIPT_DUCKDB_MOJO_DOC_DDL = """
CREATE TABLE IF NOT EXISTS script_search_mojo_doc (
  unit_path TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  doc_json TEXT NOT NULL
)
"""
SCRIPT_DUCKDB_TS_DOC_DDL = """
CREATE TABLE IF NOT EXISTS script_search_ts_doc (
  unit_path TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  doc_json TEXT NOT NULL
)
"""


def _compose_script_searchtext(row: tuple) -> str:
    """Composed native-FTS field: title first (the legacy 2.0 weight), then
    content (the legacy 1.0 weight; the labeled content block already
    carries purpose/details/cli/defs/wiring)."""
    title, _kind, _rel_path, _area, _purpose, content, _emb = row
    return " ".join(s for s in (title, content) if s)


def rebuild_script_duckdb(
    db_path: Path | str | None = None,
    *,
    write: bool = True,
    embed_fn=None,
    helpers_root: Path | None = None,
    tests_root: Path | None = None,
    app_py: Path | None = None,
    makefile: Path | None = None,
    incremental: bool = True,
) -> dict:
    """Build/rebuild the DuckDB-native script_search store (S3).

    Reuses the engine-agnostic extraction pipeline (``_collect_units`` —
    with the mojo/ts content-addressed doc caches living in the SAME
    duckdb store — and ``_compose_rows``) plus the pooled embed cache via
    the native duckdb handle (``rds.CachedEmbed`` — the duckdb host conn
    IS the cache conn, embed-store fold S0). ``incremental`` (the CLI
    default via rebuild_common — duckdb_rebuild_incremental_carry S3)
    writes a row-keyed delta: rows are recomposed for everyone (cross-file
    inputs) but only titles whose tuple moved are DELETE+INSERTed with
    stable row ids; a no-change cycle writes nothing and leaves the
    one-shot FTS shadow untouched. A cold store, an embed-model stamp
    mismatch, or ``incremental=False`` (--full) forces the replacement
    rebuild. ``write=False`` (--check): freshness verdict only — no DDL,
    no writes, no embedder resolution (content hashes are the identity of
    record; the mojo/ts caches still serve the collection the same way
    the legacy --check pre-warms them).
    """
    db_path = Path(db_path) if db_path is not None else SCRIPT_DUCKDB_DB
    stats: dict = {}

    if not write:
        # Freshness verdict vs the stored meta (same doctrine as the legacy
        # --check: source-file content hashes; stale = new/changed/deleted).
        _check_freshness_script_duckdb(db_path, helpers_root, tests_root, app_py, makefile, stats)
        _print_staleness(stats)
        return stats

    conn = connect_script_db(db_path)
    try:
        conn.execute(SCRIPT_DUCKDB_DDL)
        conn.execute(SCRIPT_DUCKDB_META_DDL)
        conn.execute(SCRIPT_DUCKDB_INFO_DDL)
        conn.execute(SCRIPT_DUCKDB_MOJO_DOC_DDL)
        conn.execute(SCRIPT_DUCKDB_TS_DOC_DDL)

        embed_fn, embed_dims, model_label, gemma_active = _resolve_script_embedder_duckdb(
            conn, embed_fn, stats
        )

        py_units, make_unit, units_meta = _collect_units(
            helpers_root, tests_root, app_py, makefile, conn=conn
        )
        all_rows = _compose_rows(py_units, make_unit, embed_fn, gemma=gemma_active)
        stats["total_rows"] = len(all_rows)
        stats["total_units"] = len(py_units) + (1 if make_unit else 0)
        stats["embedded"] = sum(1 for r in all_rows if r[6])
        by_kind = {}
        for r in all_rows:
            by_kind[r[1]] = by_kind.get(r[1], 0) + 1
        stats["by_kind"] = by_kind

        stored_meta: dict = {}
        try:
            stored_meta = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT unit_path, mtime, content_hash FROM script_search_meta"
                ).fetchall()
            }
        except duckdb.Error:
            stored_meta = {}
        stamp = _script_stored_embed_model(conn)
        can_carry = (
            bool(incremental)
            and bool(stored_meta)
            and (model_label is None or stamp is None or model_label == stamp)
        )
        if can_carry:
            stats["mode"] = "incremental"
            stats["upserts"], stats["deletes"] = _write_script_incremental(
                conn, all_rows, units_meta, stored_meta, model_label, embed_dims
            )
        else:
            stats["mode"] = "full"
            _write_script_store(conn, all_rows, units_meta, model_label, embed_dims)

        stats["indexed"] = conn.execute("SELECT COUNT(*) FROM script_search").fetchone()[0]
        if isinstance(embed_fn, CachedEmbed):
            stats["embed_cache_hits"] = embed_fn.hits
            stats["embed_cache_misses"] = embed_fn.misses
            stats["embed_cache_state"] = embed_fn.status_line()
        return stats
    finally:
        if isinstance(embed_fn, CachedEmbed):
            embed_fn.close()
        conn.close()


def _check_freshness_script_duckdb(
    db_path: Path, helpers_root, tests_root, app_py, makefile, stats: dict
) -> None:
    """--check staleness verdict vs the stored meta; absent store reads as
    all-new. Mutates stats in place (by_kind/total_units/total_rows + the
    staleness part)."""
    try:
        conn = connect_script_db(db_path)
        try:
            py_units, make_unit, units_meta = _collect_units(
                helpers_root, tests_root, app_py, makefile, conn=conn, meta_only=True
            )
            stats["total_rows"] = conn.execute("SELECT COUNT(*) FROM script_search").fetchone()[0]
            stats_part, _stored = _source_staleness(conn, units_meta)
        finally:
            conn.close()
        by_kind: dict[str, int] = {}
        for u in py_units:
            by_kind[u["kind"]] = by_kind.get(u["kind"], 0) + 1
        stats["by_kind"] = by_kind
        stats["total_units"] = len(py_units) + (1 if make_unit else 0)
    except Exception:  # noqa: S110  # store absent/unreadable: everything reads as new
        py_units, make_unit, units_meta = _collect_units(
            helpers_root, tests_root, app_py, makefile, conn=None, meta_only=True
        )
        stats_part = {
            "stale_new": sorted(units_meta),
            "stale_changed": [],
            "stale_deleted": [],
            "index_stale": bool(units_meta),
        }
        stats["total_rows"] = 0
        by_kind = {}
        for u in py_units:
            by_kind[u["kind"]] = by_kind.get(u["kind"], 0) + 1
        stats["by_kind"] = by_kind
        stats["total_units"] = len(py_units) + (1 if make_unit else 0)
    stats.update(stats_part)


def _resolve_script_embedder_duckdb(conn, embed_fn, stats: dict):
    """Resolve the script embedder for the DuckDB store. An injected
    embed_fn passes through as the dry-run pseudo-embedder."""
    embed_dims = rds._PSEUDO_DIMS
    model_label: str | None = None
    gemma_active = False
    if embed_fn is None:
        embed_fn, embed_dims, model_label, gemma_active = resolve_script_embedder()
        stats["embed_model"] = model_label
        # Top-level demotion guard (mirrors the legacy sqlite path): a
        # gemma-stamped store is never silently re-embedded by the
        # fallback model. SCRIPT_EMBEDDER=granite is the explicit escape.
        gemma_embedder.guard_gemma_stamp(
            _script_stored_embed_model(conn),
            model_label,
            os.environ.get(SCRIPT_EMBEDDER_ENV),
        )
        if model_label != f"dry-run-v{rds._PSEUDO_DIMS}":
            # Native duckdb cache handle: the duckdb host conn IS the
            # cache conn (embed-store fold S0 — no sqlite attach).
            embed_fn = rds.CachedEmbed(embed_fn, model_label, conn, source="script")
    return embed_fn, embed_dims, model_label, gemma_active


def _stable_script_row_id(title: str) -> int:
    """Stable per-title row id: 47 masked blake2b bits of the title.

    duckdb_rebuild_incremental_carry S3: the full writer's positional
    enumerate ids shift on any delta and collide with carried rows; ids
    are opaque join keys (FTS shadow docs.name), so only uniqueness
    matters. The 128-bit digest is MASKED to 47 bits (int64-safe for the
    row binds; the raw >> 17 shift would leave 111 bits and overflow)."""
    return (
        int(
            hashlib.blake2b(
                f"script-row:{title}".encode("utf-8", errors="replace"), digest_size=16
            ).hexdigest(),
            16,
        )
        & 0x7FFF_FFFF_FFFF
    )


def _write_script_incremental(
    conn, all_rows: list, units_meta: dict, stored_meta: dict, model_label, embed_dims
) -> tuple[int, int]:
    """Row-keyed delta write for the duckdb store (S3).

    Rows are recomposed for everyone (cross-file inputs), but only titles
    whose tuple moved get DELETE+INSERT with stable row ids
    (:func:`_stable_script_row_id`); meta is refreshed for changed units
    and GC'd for vanished ones. A no-change cycle writes nothing and
    leaves the one-shot FTS shadow untouched — any dirty apply refreshes
    it (plain DML leaves the shadow stale and lexical search would miss
    the delta until the next --full)."""
    row_cols = "title, kind, rel_path, area, purpose, content, embedding"
    stored_by_title = {
        r[0]: tuple(r) for r in conn.execute(f"SELECT {row_cols} FROM script_search").fetchall()
    }
    new_by_title = {r[0]: tuple(r) for r in all_rows}
    to_delete = [t for t in stored_by_title if t not in new_by_title]
    to_upsert = sorted(t for t, row in new_by_title.items() if stored_by_title.get(t) != row)
    changed_units = [
        u for u in units_meta if u not in stored_meta or stored_meta[u][1] != units_meta[u][1]
    ]
    if not to_upsert and not to_delete and not changed_units:
        return 0, 0
    for t in to_delete:
        conn.execute("DELETE FROM script_search WHERE title = ?", (t,))
    for t in to_upsert:
        conn.execute("DELETE FROM script_search WHERE title = ?", (t,))
        conn.execute(
            "INSERT INTO script_search "
            "(id, title, kind, rel_path, area, purpose, content, embedding, searchtext) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _stable_script_row_id(t),
                *new_by_title[t],
                _compose_script_searchtext(new_by_title[t]),
            ),
        )
    for u in stored_meta:
        if u not in units_meta:
            conn.execute("DELETE FROM script_search_meta WHERE unit_path = ?", (u,))
    conn.executemany(
        "INSERT OR REPLACE INTO script_search_meta "
        "(unit_path, mtime, content_hash) VALUES (?, ?, ?)",
        [(u, *units_meta[u]) for u in changed_units],
    )
    if (to_upsert or to_delete) and model_label is not None:
        conn.executemany(
            "INSERT OR REPLACE INTO script_search_info (key, value) VALUES (?, ?)",
            [("embed_model", model_label), ("embed_dims", str(embed_dims))],
        )
    if to_upsert or to_delete:
        rbc.refresh_fts_shadow(conn, "script_search")
    return len(to_upsert), len(to_delete)


def _write_script_store(
    conn, all_rows: list[tuple], units_meta: dict, model_label: str | None, embed_dims: int
) -> None:
    """Replacement write: delete-all + insert rows/meta/info stamps, then
    rebuild the native FTS index (one-shot structure; drop+recreate covers
    both fresh and pre-existing stores)."""
    conn.execute("DELETE FROM script_search")
    conn.execute("DELETE FROM script_search_meta")
    if all_rows:
        conn.executemany(
            "INSERT INTO script_search "
            "(id, title, kind, rel_path, area, purpose, content, embedding, searchtext) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, *r, _compose_script_searchtext(r)) for i, r in enumerate(all_rows)],
        )
    conn.executemany(
        "INSERT OR REPLACE INTO script_search_meta (unit_path, mtime, content_hash) "
        "VALUES (?, ?, ?)",
        [(u, m, h) for u, (m, h) in sorted(units_meta.items())],
    )
    if model_label is not None:
        conn.executemany(
            "INSERT OR REPLACE INTO script_search_info (key, value) VALUES (?, ?)",
            [("embed_model", model_label), ("embed_dims", str(embed_dims))],
        )
    try:
        conn.execute("PRAGMA drop_fts_index('script_search')")
    except duckdb.Error:
        pass
    conn.execute("PRAGMA create_fts_index('script_search', 'id', 'searchtext')")


def _search_scripts_duckdb(  # noqa: C901  # search: topk/macro/fallback ladder
    conn,
    q: str,
    limit: int = 25,
    offset: int = 0,
    *,
    kind: str | None = None,
    area: str | None = None,
    hybrid: bool = True,
    query_vec: rbc.QueryVector | None = None,
    vector_only: bool = False,
) -> dict:
    """Native match_bm25 + Python highlight + cosine leg over the DuckDB store.

    Result dict shape is identical to the FTS5 path (mode/results, the
    script ``area`` key), so script_query/app.py consumers are untouched.
    The kind/area axis rides as plain SQL predicates on the kind/area
    columns; the gemma shape switch (identifier → lexical, paraphrase →
    vector-only) is preserved verbatim.
    """
    expr = rds.fts_match_expr(q)
    if not expr:
        return {"mode": "bm25", "results": []}
    gemma_idx = hybrid and not vector_only and _is_gemma_index(conn)
    routed_vector = vector_only or (gemma_idx and not is_identifier_query(q))
    routed_lexical = gemma_idx and is_identifier_query(q)

    # SQL top-k over the FTS posting tables (macro-free; DuckDB 2.0.0's
    # match_bm25 macro-predicate form seq-scans, 30–80× slower than sqlite
    # FTS5 — duckdb_fts_sql_topk_regression S2). Fallback to the macro
    # path unchanged when schema/token resolution fails.
    where_extra = ""
    params_extra: list = []
    if kind:
        where_extra += " AND ss.kind = ?"
        params_extra.append(kind)
    if area:
        where_extra += " AND ss.area = ?"
        params_extra.append(area)
    rows, topk_mode = fts_topk(
        conn,
        fts_table="fts_main_script_search",
        base_table="script_search",
        tokens=rds.fts_query_tokens_duckdb(q),  # fts_query_token_parity S1
        limit=limit + offset,
        where_extra=where_extra,
        params_extra=params_extra,
    )
    page = None
    if topk_mode == "topk" and rows is not None:
        ids = [rid for rid, _s in rows]
        if ids:
            ph = ", ".join("?" for _ in ids)
            by_id = {
                r[0]: r
                for r in conn.execute(
                    f"SELECT id, title, kind, rel_path, area, purpose, content "
                    f"FROM script_search WHERE id IN ({ph})",
                    ids,
                ).fetchall()
            }
            page = [by_id[rid] for rid in ids if rid in by_id]
    else:
        sc = "fts_main_script_search.match_bm25(id, ?)"
        where = f"{sc} IS NOT NULL"
        params: list = [expr, expr]
        if kind:
            where += " AND kind = ?"
            params.append(kind)
        if area:
            where += " AND area = ?"
            params.append(area)
        try:
            page = conn.execute(
                f"SELECT id, title, kind, rel_path, area, purpose, content, {sc} AS score "  # noqa: S608  # WHERE fully parameterized; f-string interpolates fixed columns only
                f"FROM script_search WHERE {where} "
                f"ORDER BY score DESC LIMIT ?",
                [*params, limit + offset],
            ).fetchall()
        except duckdb.Error:
            return {"mode": "bm25", "results": []}
    if page is None:
        return {"mode": "bm25", "results": []}

    scored, sims = (
        _cosine_leg(conn, q, query_vec, key_col="id")
        if (routed_vector or (hybrid and not routed_lexical))
        else ([], {})
    )  # key_col="id": the DuckDB page/candidates key on the explicit id column
    if routed_vector:
        return {
            "mode": "vector",
            "results": _hit_dicts(
                _vector_hits(conn, scored, sims, kind, area, limit, offset, key_col="id"),
                sims,
            ),
        }

    cos_rank = {rid: pos for pos, (rid, _s) in enumerate(scored)} if scored else None
    # candidates: bm25 page first (highlight via the Python window), then
    # cosine-only extras (200-char head) — the legacy _fused_hits shape.
    candidates: list[tuple[int, tuple, str]] = [
        (pos, row, rds._highlight_window(row[6], q)) for pos, row in enumerate(page)
    ]
    if cos_rank is not None:
        page_ids = {row[0] for row in page}
        # Keyed on id (not the shared _rows_by_rid's rowid): the DuckDB page
        # and the id-keyed cosine leg above both key on the explicit id
        # column, so the extras map must too — and the rows are plain tuples
        # (DuckDB fetchall), matching the candidates annotation.
        rows_by_id = {
            r[0]: r
            for r in conn.execute(
                "SELECT id, title, kind, rel_path, area, purpose, content FROM script_search"
            ).fetchall()
            if (kind is None or r[2] == kind) and (area is None or r[4] == area)
        }
        extra_pos = 0
        for rid, _sim in scored[: limit + offset]:
            if rid in page_ids:
                continue
            row = rows_by_id.get(rid)
            if row is None:
                continue
            head = " ".join((row[6] or "").split())[:200]
            candidates.append((len(page) + extra_pos, row, head))
            extra_pos += 1

    fused = rrf_two_leg(candidates, cos_rank, len(cos_rank) if cos_rank else 0)
    return {
        "mode": "hybrid" if cos_rank is not None else "bm25",
        "results": _hit_dicts(fused[offset : offset + limit], sims),
    }


def main(argv: list[str] | None = None) -> int:
    return rbc.run_rebuild_cli(
        argv,
        rbc.RebuildCliSpec(
            description=__doc__.split("\n\n")[0],
            default_db=str(SCRIPT_DB),
            db_help="Path to the script_search sidecar (default: memory/script_search.duckdb; legacy FTS5 path: memory/script_search.db).",
            check_help="Dry-run: count units/rows, report index freshness "
            "(changed/new/deleted), no writes. Exits 1 when stale.",
            incremental_help="Incremental rebuild (row-keyed diff; unchanged rows not rewritten).",
            full_help="Full rebuild: delete the sidecar and rebuild from scratch.",
            rebuild_fn=rebuild,
            summary=_summary_line,
            migrated_msg="(schema migrated: script_search recreated)",
            stamp_table="script_search_info",
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
