"""
Tier 1 tests for the static_checks validator itself.

Each test seeds a minimal fake findata/ + DB layout under tmp_path and proves
the check under test flags the intended defect and passes when clean.
"""

from __future__ import annotations

import ast
import random
import re
import sqlite3
import unicodedata
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

from helpers.core import duckdb_shared  # noqa: E402
from helpers.validators import static_checks as sc  # noqa: E402


# --------------------------------------------------------------------------- #
# Tag canonicalization                                                         #
# --------------------------------------------------------------------------- #
def test_tag_canonicalization_flags_uppercase(tmp_path, monkeypatch):
    """A note with sector/Pharma (uppercase) is flagged as fatal."""
    # Repoint REPO_ROOT/findata to our tmp_path so the walk stays isolated.
    fake_findata = tmp_path / "findata"
    fake_findata.mkdir()
    (fake_findata / "X.md").write_text(
        "---\n"
        "title: X\ntype: company\npermalink: companies/x/y\n"
        "tags:\n- sector/Pharma\n"
        "---\n# X\nbody.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_tag_canonicalization()
    assert len(fatal) == 1
    assert "sector/Pharma" in fatal[0]
    assert advisory == []


def test_tag_canonicalization_lowercase_canonical_passes(tmp_path, monkeypatch):
    """A note with sector/pharma (lowercase, canonical) is clean."""
    fake_findata = tmp_path / "findata"
    fake_findata.mkdir()
    (fake_findata / "X.md").write_text(
        "---\n"
        "title: X\ntype: company\npermalink: companies/x/y\n"
        "tags:\n- sector/pharma\n"
        "---\n# X\nbody.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_tag_canonicalization()
    assert fatal == []
    assert advisory == []  # 'pharma' is in the canonical set


def test_tag_canonicalization_synonym_is_advisory_not_fatal(tmp_path, monkeypatch):
    """sector/telecom is lowercase but not in the canonical set -> advisory only."""
    fake_findata = tmp_path / "findata"
    fake_findata.mkdir()
    (fake_findata / "X.md").write_text(
        "---\n"
        "title: X\ntype: company\npermalink: companies/x/y\n"
        "tags:\n- sector/telecom\n"
        "---\n# X\nbody.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_tag_canonicalization()
    assert fatal == []  # casing is correct
    assert len(advisory) == 1
    assert "sector/telecom" in advisory[0]


# --------------------------------------------------------------------------- #
# Orphan markdown files                                                        #
# --------------------------------------------------------------------------- #
def test_orphan_markdown_flags_file_not_in_db(tmp_path, monkeypatch):
    """A file on disk whose normalized_name isn't in entities is flagged."""
    # Build a fake DB with one entity.
    db = tmp_path / "memory" / "research.db"
    db.parent.mkdir()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE entities (name TEXT, normalized_name TEXT)")
    conn.execute("INSERT INTO entities VALUES ('Acme', 'Acme')")
    conn.commit()
    conn.close()

    # Two files: one matches 'Acme', one is an orphan.
    companies = tmp_path / "findata" / "Companies" / "Tech"
    companies.mkdir(parents=True)
    (companies / "Acme.md").write_text("# Acme", encoding="utf-8")
    (companies / "Mystery_Co.md").write_text("# Mystery", encoding="utf-8")

    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_orphan_markdown_files()
    assert len(failures) == 1
    assert "Mystery_Co.md" in failures[0]
    assert "Acme.md" not in failures[0]


def test_orphan_markdown_passes_when_all_files_known(tmp_path, monkeypatch):
    """All files match entities.normalized_name -> no failures."""
    db = tmp_path / "memory" / "research.db"
    db.parent.mkdir()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE entities (name TEXT, normalized_name TEXT)")
    conn.execute("INSERT INTO entities VALUES ('Acme', 'Acme')")
    conn.commit()
    conn.close()

    (tmp_path / "findata" / "Companies" / "Tech").mkdir(parents=True)
    (tmp_path / "findata" / "Companies" / "Tech" / "Acme.md").write_text("# Acme", encoding="utf-8")

    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_orphan_markdown_files() == []


# --------------------------------------------------------------------------- #
# Permalink / sector consistency                                               #
# --------------------------------------------------------------------------- #
def test_permalink_mismatch_is_fatal(tmp_path, monkeypatch):
    """A file in Companies/Tech/ with permalink 'companies/wrong/x' is fatal."""
    companies = tmp_path / "findata" / "Companies" / "Tech"
    companies.mkdir(parents=True)
    (companies / "Acme.md").write_text(
        "---\ntitle: Acme\npermalink: companies/wrong/acme\n---\n# Acme\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_permalink_sector_consistency()
    assert len(fatal) == 1
    assert "wrong" in fatal[0]
    assert advisory == []


def test_permalink_match_passes(tmp_path, monkeypatch):
    """A file in Companies/Tech/ with permalink 'companies/tech/acme' is clean."""
    companies = tmp_path / "findata" / "Companies" / "Tech"
    companies.mkdir(parents=True)
    (companies / "Acme.md").write_text(
        "---\ntitle: Acme\npermalink: companies/tech/acme\n---\n# Acme\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_permalink_sector_consistency()
    assert fatal == []
    assert advisory == []


# --------------------------------------------------------------------------- #
# Date sanity                                                                  #
# --------------------------------------------------------------------------- #
def test_date_sanity_flags_modified_before_created(tmp_path, monkeypatch):
    findata = tmp_path / "findata"
    findata.mkdir()
    (findata / "X.md").write_text(
        "---\ntitle: X\ncreated: '2026-07-10'\nlast_modified: '2026-07-01'\n---\n# X\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_date_sanity()
    assert len(failures) == 1
    assert "2026-07-01" in failures[0]


def test_date_sanity_passes_when_modified_after_created(tmp_path, monkeypatch):
    findata = tmp_path / "findata"
    findata.mkdir()
    (findata / "X.md").write_text(
        "---\ntitle: X\ncreated: '2026-07-01'\nlast_modified: '2026-07-10'\n---\n# X\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_date_sanity() == []


# --------------------------------------------------------------------------- #
# Dependency pinning                                                           #
# --------------------------------------------------------------------------- #
def test_dependency_pinning_flags_unpinned(tmp_path, monkeypatch):
    """pyproject.toml [project].dependencies with a '>= pin' is advisory, not fatal."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "x"\n'
        'version = "0.1.0"\n'
        'dependencies = ["flask==3.0", "somepkg>=1.24.6"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_dependency_pinning()
    assert fatal == []  # advisory only
    assert len(advisory) == 1
    assert "somepkg" in advisory[0]


def test_dependency_pinning_passes_when_all_pinned(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "x"\n'
        'version = "0.1.0"\n'
        'dependencies = ["flask==3.0", "gunicorn==23.0"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_dependency_pinning()
    assert fatal == []
    assert advisory == []


# --------------------------------------------------------------------------- #
# Existing checks still work (smoke)                                          #
# --------------------------------------------------------------------------- #


def test_helper_shebangs_detects_missing(tmp_path, monkeypatch):
    helpers = tmp_path / "helpers" / "misc"
    helpers.mkdir(parents=True)
    (helpers / "no_shebang.py").write_text('print("x")\n', encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_helper_shebangs()
    assert len(failures) == 1
    assert "no_shebang.py" in failures[0]


def test_helper_shebangs_exempts_private_modules_and_init(tmp_path, monkeypatch):
    """`_*`-prefixed modules and `__init__.py` are library/package files, not
    executables, so they're exempt from the shebang rule (added when
    helpers/graph/_edge_writer.py was introduced as a shared lib module)."""
    helpers = tmp_path / "helpers" / "graph"
    helpers.mkdir(parents=True)
    (helpers / "__init__.py").write_text('"""pkg"""\n', encoding="utf-8")
    (helpers / "_edge_writer.py").write_text('"""internal lib"""\n', encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_helper_shebangs()
    assert failures == []


# --------------------------------------------------------------------------- #
# sqlite3.connect discipline (B2 guard)                                        #
# --------------------------------------------------------------------------- #
# Modules allowed to call sqlite3.connect() directly. Each has a documented
# reason it can't (or shouldn't) route through helpers.core.db.connect().
# The guard catches NEW writer bypasses that silently skip FK enforcement +
# WAL — the class of bug that left orphaned rows on rename/delete.
_SQLITE3_CONNECT_ALLOWLIST = {
    # The canonical helper itself.
    "helpers/core/db.py",
    # autocommit (isolation_level=None) — VACUUM/ANALYZE/REINDEX can't run in
    # a transaction; connect() exposes no isolation_level kwarg.
    "helpers/maintenance/db_maint.py",
    # Same reason: gc_embed_cache DELETEs unreferenced rows and then VACUUMs
    # the pooled store to return the pages (SQLite never shrinks on DELETE).
    "helpers/maintenance/gc_embed_cache.py",
    # Online-backup API + snapshot verify need their own throwaway connections
    # to scratch files; connect() targets the production DB path.
    "helpers/maintenance/snapshot_db.py",
    # build_route_p4.py retired 2026-12-02 (P4 deletion readiness probe).
    # Read-only diagnostics (foreign_key_check, integrity_check) — FK
    # enforcement is irrelevant for PRAGMAs and SELECTs.
    "helpers/misc/database_integrity_check.py",
    # Read-only SELECT in a validator. FK enforcement irrelevant for SELECT.
    "helpers/validators/static_checks.py",
    # Read-only mode=ro URI opens of the HARNESS's own live store (the
    # opencode db). A read-write connect() would take a write lock on the
    # very store the harvester must never disturb, and would create an empty
    # db if the harness has none.
    "helpers/maintenance/harvest_conversations.py",
    # Read-only mode=ro URI open of the HARNESS's own live store (the
    # billion-context plugin's index.db, which holds the compressed block
    # store) to read the tier pools. A read-write connect() would take a
    # write lock on the very store the tool must never disturb, and would
    # create an empty db when the store is missing. connect() also targets
    # research.db, a different database.
    "helpers/analytics/bili_tier_nudge.py",
    # Read-only mode=ro URI open of a SIDECAR file (the convo FTS5 sidecar).
    # connect() would open it read-write and CREATE an empty db when the
    # sidecar is missing — mode=ro must fail loudly instead of leaving a
    # phantom 0-byte index behind.
    "helpers/misc/convo_query.py",
    # Swap converter retired 2026-12-02 (post-cutover; no live callers).
    # Read-only diagnostics bench tools (mode=ro URI connections to the
    # note_search/doc_search sidecars for measurement SELECTs; FK
    # enforcement irrelevant — no writes ever). Sandbox copies (A/B
    # drivers) open throwaway files the house connect() would bootstrap
    # production schema into.
    "helpers/bench/embed_model_trial.py",
    "helpers/bench/embed_runtime_bench.py",
    "helpers/bench/embed_token_cap.py",
    "helpers/bench/embed_pool_probe.py",
    "helpers/bench/note_deep_probe.py",
    "helpers/bench/note_deep_probe_candidates.py",
    "helpers/bench/note_ab_granite.py",
    "helpers/bench/company_neighbors_base_probe.py",
    "helpers/bench/fts_duckdb_parity.py",
    # One-shot embedding codec migration (embedding_blob_migration S4):
    # per-surface transactions + VACUUM on production files; connect()
    # targets research.db only and cannot reach the doc/script/vec stores.
    "helpers/maintenance/migrate_embedding_blob.py",
    # Read-only SELECTs against the duckdb-attached sqlite file resolved at
    # build time (test redirects change the target — a house connect()
    # cannot express "the ATTACH target of this duckdb connection"). FK
    # enforcement irrelevant for SELECT.
    "helpers/graph/query.py",
}


def test_no_sqlite3_connect_outside_allowlist():
    """B2 guard: sqlite3.connect() must only appear in the allowlisted modules.

    Every other DB-touching module must route through helpers.core.db.connect(),
    which guarantees PRAGMA foreign_keys = ON + journal_mode = WAL. A direct
    sqlite3.connect() silently skips both — the ON DELETE/UPDATE CASCADE rules
    never fire and deletes/renames leave orphaned rows.

    If you genuinely need a new direct-connect site, add it to the allowlist
    WITH a comment explaining why connect() doesn't fit (e.g. autocommit mode,
    backup API, read-only diagnostics).
    """
    import subprocess

    # grep -rn for sqlite3.connect( across helpers/ + app.py, excluding venv.
    result = subprocess.run(
        [  # noqa: S607  # PATH-resolved interpreter/binary (python3/node/grep) by design
            "grep",
            "-rn",
            "--include=*.py",
            r"sqlite3\.connect(",
            "helpers/",
            "app.py",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    # grep returns 1 for "no matches", which is the success case for new code.
    hits = [line for line in result.stdout.strip().splitlines() if line]

    violations = []
    for line in hits:
        # Each line is "path:lineno:code". Extract the path.
        path = line.split(":", 1)[0]
        if path not in _SQLITE3_CONNECT_ALLOWLIST:
            violations.append(line)

    assert not violations, (
        "sqlite3.connect() found outside the allowlist. These callers bypass "
        "helpers.core.db.connect() and silently skip FK enforcement + WAL. "
        "Route through connect() or, if you have a documented reason, add the "
        "path to _SQLITE3_CONNECT_ALLOWLIST.\n\nViolations:\n  " + "\n  ".join(violations)
    )


# --------------------------------------------------------------------------- #
# duckdb.connect memory-cap discipline (2026-11-23 operator cap: 2 GB max)     #
# --------------------------------------------------------------------------- #
# The classifier lives in helpers/validators/static_checks.py as the single
# home shared by the dirty-scope validator (check_duckdb_memory_cap, rendered
# in the qa static_checks step) and this pytest twin (the tests below drive
# sc._duckdb_cap_file_violations and sc.check_duckdb_memory_cap directly).
# The cap itself: helpers.core.duckdb_shared.memory_cap_config() —
# memory_limit (2 GB operator cap, 2026-11-23) + temp_directory (TMPDIR,
# never a cwd-relative .tmp — same ruling). No category is exempt (benches
# and research one-shots have driven the box to swap before); the single-file
# allowlist is the escape hatch, and it lives next to the classifier.


def test_duckdb_cap_guard_flags_only_uncapped_sites():
    """The guard's per-file classifier (helpers/validators/static_checks.py
    ::_duckdb_cap_file_violations): capped inline, capped via a variable, and
    an inline literal that tracks MEMORY_LIMIT pass; a bare connect (including
    through an import alias), a wrong variable, and a stale inline literal are
    all flagged. The allowlist honours its escape hatch."""
    stale = "5GB" if duckdb_shared.MEMORY_LIMIT != "5GB" else "6GB"
    mod_src = (
        "import duckdb\n"
        "import duckdb as _dq\n"
        "from duckdb import connect as _connect\n"
        "from helpers.core.duckdb_shared import memory_cap_config\n"
        "\n"
        "GOOD_INLINE = duckdb.connect(':memory:', **memory_cap_config())\n"
        "\n"
        "\n"
        "def f():\n"
        "    from helpers.graph.onager import connect_kwargs\n"
        "\n"
        "    kw = connect_kwargs()\n"
        "    return duckdb.connect(str(1), read_only=True, **kw)\n"
        "\n"
        "\n"
        "BAD_ALIAS = _dq.connect()\n"
        "BAD_FROM = _connect(':memory:')\n"
        "BAD_BARE = duckdb.connect()\n"
        "BAD_WRONG_VAR = duckdb.connect(':memory:', **unrelated)\n"
        "GOOD_LITERAL = duckdb.connect(database=':memory:', "
        "config={'memory_limit': '" + duckdb_shared.MEMORY_LIMIT + "'})\n"
        "BAD_STALE_LITERAL = duckdb.connect(database=':memory:', "
        "config={'memory_limit': '" + stale + "'})\n"
    )
    assert sc._duckdb_cap_file_violations(
        mod_src, "helpers/core/mod.py", limit=duckdb_shared.MEMORY_LIMIT
    ) == [
        "helpers/core/mod.py:16",
        "helpers/core/mod.py:17",
        "helpers/core/mod.py:18",
        "helpers/core/mod.py:19",
        "helpers/core/mod.py:21",
    ]
    bench_src = "import duckdb\n\ncon = duckdb.connect()\n"
    assert sc._duckdb_cap_file_violations(
        bench_src, "helpers/bench/probe.py", limit=duckdb_shared.MEMORY_LIMIT
    ) == ["helpers/bench/probe.py:3"]
    textconv_src = (
        "import duckdb\n\n"
        "con = duckdb.connect(database=':memory:', "
        "config={'memory_limit': '" + duckdb_shared.MEMORY_LIMIT + "'})\n"
    )
    assert (
        sc._duckdb_cap_file_violations(
            textconv_src, "helpers/misc/parquet_textconv.py", limit=duckdb_shared.MEMORY_LIMIT
        )
        == []
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sc, "_DUCKDB_CONNECT_ALLOWLIST", {"helpers/bench/probe.py": "why"})
        assert (
            sc._duckdb_cap_file_violations(
                bench_src, "helpers/bench/probe.py", limit=duckdb_shared.MEMORY_LIMIT
            )
            == []
        )


def test_no_uncapped_duckdb_connect_outside_allowlist():
    """Guard: every duckdb.connect under helpers/ + app.py applies the repo
    memory cap (helpers.core.duckdb_shared.MEMORY_LIMIT, 2 GB since 2026-11-23)
    — production, maintenance, benches and research one-shots alike.

    A new connect site must pass ``**memory_cap_config()`` (or onager's
    ``**connect_kwargs()``). A bare script with no package import path passes
    the same limit inline (``config={"memory_limit": ...}``, checked against
    MEMORY_LIMIT). Only a site that can do neither goes into
    ``_DUCKDB_CONNECT_ALLOWLIST`` (in helpers/validators/static_checks.py,
    the single home of this guard), WITH a comment.
    """
    violations = sc.check_duckdb_memory_cap()

    assert not violations, (
        "duckdb.connect() without the repo memory cap. Each site claims DuckDB's "
        "default limit (~70% of RAM) and can drive the box to swap under "
        "concurrent legs. Pass **memory_cap_config() "
        "(helpers.core.duckdb_shared), or the same limit inline where the "
        "helper cannot be imported, or, with a documented reason, add the path "
        "to _DUCKDB_CONNECT_ALLOWLIST in helpers/validators/static_checks.py.\n\n"
        "Violations:\n  " + "\n  ".join(violations)
    )


def test_conftest_caps_test_side_duckdb_connects():
    """tests/conftest.py installs (tests/duckdb_cap.py) the repo defaults —
    MEMORY_LIMIT + the TMPDIR spill dir — for every test-side
    ``duckdb.connect`` (the test tree's own ~230 sites are capped once per
    process, not edited one by one): the bare default is capped, a caller's
    ``config`` keys survive, and a caller's own ``memory_limit`` or
    ``temp_directory`` win.

    ``duckdb.connect`` may carry later wrappers by now (the hermeticity
    recorder), so the uncapped baseline comes from ``duckdb_cap.REAL_CONNECT``
    rather than from the attribute itself."""
    import duckdb
    from tests import duckdb_cap

    real = duckdb_cap.REAL_CONNECT
    assert duckdb.connect is not real

    def limit(con: object) -> str:
        return con.execute("SELECT current_setting('memory_limit')").fetchone()[0]

    def spill(con: object) -> str:
        return con.execute("SELECT current_setting('temp_directory')").fetchone()[0]

    uncapped = real(":memory:", config={})
    try:
        bare_default = limit(uncapped)
    finally:
        uncapped.close()
    capped = limit(duckdb.connect(":memory:"))
    assert spill(duckdb.connect(":memory:")) == duckdb_shared.temp_directory()
    assert spill(duckdb.connect(":memory:")) == duckdb_shared.temp_directory()
    assert capped == limit(real(":memory:", **duckdb_shared.memory_cap_config()))
    assert capped != bare_default

    own = duckdb.connect(":memory:", config={"memory_limit": "512MB"})
    try:
        assert limit(own) == limit(real(":memory:", config={"memory_limit": "512MB"}))
        assert limit(own) != capped
    finally:
        own.close()
    tuned = duckdb.connect(":memory:", config={"threads": "1"})
    try:
        threads = tuned.execute("SELECT current_setting('threads')").fetchone()[0]
        assert str(threads) == "1"
        assert limit(tuned) == capped
    finally:
        tuned.close()
    # duckdb.connect() rejects config=None itself; the wrapper normalises it.
    assert limit(duckdb.connect(":memory:", config=None)) == capped


# --------------------------------------------------------------------------- #
# entities.name COLLATE NOCASE index (C2 guard)                               #
# --------------------------------------------------------------------------- #
def test_entities_name_nocase_index_constant_is_valid_ddl(tmp_path):
    """C2 guard: the migration DDL constant creates a usable COLLATE NOCASE
    index, and a resolver-style query uses it (SEARCH, not SCAN).

    Every /api/graph/<name> request resolves the path segment via
    `WHERE name = ? COLLATE NOCASE`. Without this index SQLite falls back to
    a SCAN of the entities PRIMARY KEY (verified via EXPLAIN QUERY PLAN on the
    live DB during Bundle C2). This test pins the fix against regression: if
    someone drops the constant or weakens it to a plain (non-NOCASE) index,
    the resolver silently reverts to a full scan.
    """
    from helpers.maintenance.migrate_to_graph_edges import ENTITIES_NAME_NOCASE_INDEX

    db = tmp_path / "c2.db"
    conn = sqlite3.connect(db)
    # Minimal entities table — just the column the index covers.
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO entities VALUES ('CEAT'), ('MRF'), ('Apollo Tyres')")
    conn.execute(ENTITIES_NAME_NOCASE_INDEX)
    conn.commit()

    # The index exists and is declared COLLATE NOCASE.
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='idx_entities_name_nocase'"
    ).fetchone()[0]
    assert "COLLATE NOCASE" in sql

    # And the resolver query plan uses it as a SEARCH, not a SCAN.
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT name FROM entities WHERE name = ? COLLATE NOCASE",
        ("ceat",),
    ).fetchall()
    plan_str = " ".join(row[-1] for row in plan)
    assert "SEARCH" in plan_str and "idx_entities_name_nocase" in plan_str, (
        f"resolver query is not using the NOCASE index; plan={plan_str!r}"
    )
    conn.close()


# --------------------------------------------------------------------------- #
# Entry-point sys.path discipline (B2 regression guard)                       #
# --------------------------------------------------------------------------- #
def test_helper_entry_points_set_sys_path_before_helpers_import():
    """Guard: any helpers/*.py entry point (has ``if __name__ == "__main__"``)
    that imports from ``helpers.*`` must set up ``sys.path`` itself.

    Without this, the script works under pytest (which puts the repo root on
    sys.path) but crashes with ``ModuleNotFoundError: No module named 'helpers'``
    when invoked as a subprocess — the path used by ``make sync-tags``,
    ``maint.py --full``, and the performance tests. This class of regression
    was introduced when B2 routed writers through ``from helpers.core.db
    import connect``; the fix is a ``sys.path.insert(0, str(PROJECT_ROOT))``
    bootstrap before the import.

    Uses AST (not textual grep) so docstring usage examples like
    ``from helpers.graph.query import connect`` don't false-positive.
    """
    import ast

    helpers_dir = REPO_ROOT / "helpers"
    violations: list[str] = []

    for py in helpers_dir.rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        src = py.read_text(encoding="utf-8")
        # Only check entry points (scripts runnable as subprocesses).
        if '__name__ == "__main__"' not in src and "__name__ == '__main__'" not in src:
            continue
        # Does it import from helpers.* at all? (AST, so docstrings are skipped.)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        has_helpers_import = any(
            (isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("helpers"))
            or (isinstance(n, ast.Import) and any(a.name.startswith("helpers") for a in n.names))
            for n in ast.walk(tree)
        )
        if not has_helpers_import:
            continue
        # Must set up sys.path somewhere in the file.
        if "sys.path.insert" not in src and "sys.path.append" not in src:
            violations.append(str(py.relative_to(REPO_ROOT)))

    assert not violations, (
        "These helpers/ entry-point scripts import from helpers.* but never set "
        "up sys.path — they crash with ModuleNotFoundError when run as a "
        "subprocess (make targets, maint.py, perf tests). Add a "
        "`sys.path.insert(0, str(PROJECT_ROOT))` bootstrap before the first "
        "`from helpers.* import`.\n\nViolations:\n  " + "\n  ".join(violations)
    )


# --------------------------------------------------------------------------- #
# Bundle E1: canonical ENTITIES_DDL + indexes                                 #
# --------------------------------------------------------------------------- #
def test_entities_ddl_constant_creates_table_with_all_columns():
    """E1: ENTITIES_DDL produces the full 8-column production schema on a
    fresh DB. Previously the canonical entities DDL existed only in the live
    .db file (built out-of-band + ALTER-added); a from-scratch rebuild silently
    dropped columns. This pins the canonical definition.

    Bundle C2/L2 (2026-07-28): market_cap + index_membership were DROPPED
    (market_cap is sourced from the market_cap/* tag; index_membership was
    99.4% empty). Column count went 10 -> 8.
    """
    from helpers.maintenance.migrate_to_graph_edges import ENTITIES_DDL

    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()]
    expected = [
        "name",
        "entity_type",
        "created_at",
        "file_path",
        "last_updated",
        "normalized_name",
        "sector_classification",
        "ticker",
    ]
    assert cols == expected, f"columns mismatch: {cols}"
    conn.close()


def test_entities_ddl_enforces_name_suffix_check():
    """E1: the name-suffix CHECK rejects company names ending in the banned
    suffixes (Ltd, Limited, Ltd., Pvt, Private). This constraint existed only
    in the live .db file before E1; a rebuild would lose it silently.
    """
    from helpers.maintenance.migrate_to_graph_edges import ENTITIES_DDL

    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    # A clean name inserts fine.
    conn.execute(
        "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
        ("Reliance Industries", "company"),
    )
    # Each banned suffix is rejected.
    for bad in ["Foo Ltd", "Bar Limited", "Baz Ltd.", "Qux Pvt", "Quux Private"]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
                (bad, "company"),
            )
    conn.close()


def test_entities_indexes_constants_are_valid_ddl():
    """E1: ENTITIES_INDEXES are valid DDL that create the 4 production indexes
    on a fresh entities table. Previously these indexes had no source DDL.
    """
    from helpers.maintenance.migrate_to_graph_edges import (
        ENTITIES_DDL,
        ENTITIES_INDEXES,
    )

    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    for idx in ENTITIES_INDEXES:
        conn.execute(idx)
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='entities'"
        ).fetchall()
    }
    expected = {
        "idx_entities_sector_classification",
        "idx_entities_normalized_name",
        "idx_entities_entity_type",
        "idx_entities_file_path",
    }
    assert expected <= names, f"missing indexes: {expected - names}"
    conn.close()


def test_entities_file_path_index_constant_is_valid_ddl():
    """Bundle Q1: the idx_entities_file_path index must be present in
    ENTITIES_INDEXES and create cleanly. Without it, /api/entity/<path>
    and derive_co_mentions do a full SCAN of entities on every call."""
    from helpers.maintenance.migrate_to_graph_edges import (
        ENTITIES_DDL,
        ENTITIES_INDEXES,
    )

    # The index constant must exist in the list.
    assert any("idx_entities_file_path" in idx for idx in ENTITIES_INDEXES), (
        "idx_entities_file_path missing from ENTITIES_INDEXES"
    )
    # It must create without error on a fresh entities table.
    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    for idx in ENTITIES_INDEXES:
        conn.execute(idx)
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='entities'"
        ).fetchall()
    }
    assert "idx_entities_file_path" in names
    conn.close()


def test_migrate_creates_entities_with_check(tmp_path):
    """E1: migrate() on a fresh DB creates entities with the CHECK live. This
    is the end-to-end proof that Step 0 works: a bad-suffix insert is rejected
    after running migrate() against an empty DB.
    """
    import sqlite3

    # Patch DB_PATH to a temp file, run migrate, then verify the CHECK.
    import helpers.maintenance.migrate_to_graph_edges as m

    tmp_db = tmp_path / "fresh.db"
    orig_path = m.DB_PATH
    m.DB_PATH = tmp_db
    try:
        m.migrate(verbose=False)
    finally:
        m.DB_PATH = orig_path

    conn = sqlite3.connect(tmp_db)
    # Good name works.
    conn.execute(
        "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
        ("Good Co", "company"),
    )
    # Bad suffix is rejected — proves the CHECK survived a fresh migrate().
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            ("Bad Co Ltd", "company"),
        )
    conn.close()


# --------------------------------------------------------------------------- #
# Bundle E4: CHECK (json_valid(properties)) on graph_edges                    #
# --------------------------------------------------------------------------- #
def test_graph_edges_ddl_has_json_valid_check():
    """E4: GRAPH_EDGES_DDL includes a CHECK(json_valid(properties)) constraint
    so malformed JSON cannot be inserted. Pins the constraint against removal.
    """
    from helpers.maintenance.migrate_to_graph_edges import GRAPH_EDGES_DDL

    assert "json_valid(properties)" in GRAPH_EDGES_DDL, (
        "GRAPH_EDGES_DDL lost its json_valid CHECK — malformed JSON could be "
        "inserted into the properties column again."
    )


def test_graph_edges_rejects_malformed_properties():
    """E4: a fresh graph_edges table (from GRAPH_EDGES_DDL) accepts valid JSON
    in the properties column but rejects malformed JSON via the CHECK.
    """
    from helpers.maintenance.migrate_to_graph_edges import ENTITIES_DDL, GRAPH_EDGES_DDL

    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    conn.execute(GRAPH_EDGES_DDL)
    conn.execute("INSERT INTO entities (name, entity_type) VALUES (?, ?)", ("A", "company"))
    conn.execute("INSERT INTO entities (name, entity_type) VALUES (?, ?)", ("B", "company"))
    # Valid JSON inserts fine.
    conn.execute(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref, properties) "
        "VALUES (?, ?, ?, ?, ?)",
        ("A", "B", "part_of", "test", '{"year": 2020}'),
    )
    # Malformed JSON is rejected.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref, properties) "
            "VALUES (?, ?, ?, ?, ?)",
            ("B", "A", "has_company", "test", "not json{"),
        )
    conn.close()


def test_graph_edges_indexes_constants_are_valid_ddl():
    """GRAPH_EDGES_INDEXES are valid DDL that create the production indexes
    on a fresh graph_edges table. Mirrors the E1 test for ENTITIES_INDEXES;
    closes the gap noted in doc/improvements/archive/database/sql_query_improvements.md (the edges indexes had no
    validity test even on :memory:).

    ge_source_idx was removed (2026-08-04) as redundant with the SQLite UNIQUE
    auto-index, then re-added 2026-12-12 (sql_rust_duckdb_items I10): on DuckDB
    the UNIQUE constraint gives the planner no usable ART index, so a source-only
    filter was a sequential scan (by-source lookups 4.16 -> 0.72 ms median)."""
    from helpers.maintenance.migrate_to_graph_edges import (
        GRAPH_EDGES_DDL,
        GRAPH_EDGES_INDEXES,
        ENTITIES_DDL,
    )

    conn = sqlite3.connect(":memory:")
    conn.execute(ENTITIES_DDL)
    conn.execute(GRAPH_EDGES_DDL)
    for idx in GRAPH_EDGES_INDEXES:
        conn.execute(idx)
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='graph_edges'"
        ).fetchall()
    }
    expected = {"ge_type_idx", "ge_source_idx", "ge_target_idx", "ge_valid_idx"}
    assert expected <= names, f"missing graph_edges indexes: {expected - names}"
    conn.close()


# --------------------------------------------------------------------------- #
# Bundle P: live-DB schema conformance regression guards                      #
# --------------------------------------------------------------------------- #
# These tests hit the LIVE research store to verify the physical schema
# matches the canonical DDL/constants. They exist because CREATE TABLE IF
# NOT EXISTS (used by migrate()) is a no-op on pre-existing tables, so the
# live store can silently diverge from source. The rebuild_schema.py script
# (Bundle P) closes the gap; these tests keep it closed.
#
# Post-P4 the canonical research store is DuckDB (memory/research.duckdb,
# selected by helpers.core.db / db_engine). The guards are engine-aware so
# they work on the canonical DuckDB store and on a SQLite rollback store.
#
# Marked `live` so they only run via `make test-live` / `make qa` (which
# includes live), not the fast unit-only `make test`.

from helpers.core import db as _db  # noqa: E402
from helpers.core.vec_search import _is_duckdb_conn  # noqa: E402

LIVE_DB = REPO_ROOT / "memory" / "research.db"
LIVE_DUCKDB = REPO_ROOT / "memory" / "research.duckdb"


def _live_store_path() -> Path | None:
    """Return a present live research store path, preferring canonical DuckDB."""
    if LIVE_DUCKDB.exists():
        return LIVE_DUCKDB
    if LIVE_DB.exists():
        return LIVE_DB
    return None


def _live_conn():
    path = _live_store_path()
    if path is None:
        pytest.skip("live research store not present")
    return _db.connect(path, read_only=True)


def _table_sql(conn, table: str) -> str:
    if _is_duckdb_conn(conn):
        row = conn.execute(
            "SELECT sql FROM duckdb_tables() WHERE table_name = ?",
            [table],
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        # duckdb_tables.sql can be NULL for some internal/materialized views;
        # fall back to column/constraint introspection signal.
        cols = conn.execute(
            "SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = ? ORDER BY column_index",
            [table],
        ).fetchall()
        assert cols, f"missing table {table}"
        return "CREATE TABLE " + table + "(" + ", ".join(f"{c} {t}" for c, t in cols) + ")"
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        [table],
    ).fetchone()
    assert row and row[0], f"missing table {table}"
    return str(row[0])


def _table_columns(conn, table: str) -> set[str]:
    if _is_duckdb_conn(conn):
        rows = conn.execute(
            "SELECT column_name FROM duckdb_columns() WHERE table_name = ?",
            [table],
        ).fetchall()
        return {str(r[0]) for r in rows}
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()  # noqa: S608 - internal fixed table name
    return {str(r[1]) for r in rows}


def _server_index_names(conn, table: str) -> set[str]:
    """Index names read from the SERVER's own catalog over the wire.

    A wire attachment's shadow catalog carries no index entries — local
    ``duckdb_indexes()`` lists nothing even while the server holds them
    (quack_health doctrine; verdict 11) — so the catalog read is shipped
    to the server via ``quack_query_by_name``, the same witness
    ``helpers/misc/quack_health.py`` uses. Non-wire connections have no
    such table function; their empty local answer is the truth.
    """
    import helpers.core.duckdb_shared as ds

    try:
        aliases = [
            str(r[0])
            for r in conn.execute(
                "SELECT database_name FROM duckdb_databases() WHERE NOT internal"
            ).fetchall()
        ]
    except Exception:  # noqa: BLE001 — not a DuckDB catalog we can read
        return set()
    names: set[str] = set()
    for alias in aliases:
        inner = f"SELECT index_name FROM duckdb_indexes() WHERE table_name = {ds.sql_lit(table)}"  # noqa: S608  # table escaped via ds.sql_lit
        stmt = (
            "SELECT index_name FROM "  # noqa: S608  # alias/table escaped via ds.sql_lit
            f"quack_query_by_name({ds.sql_lit(alias)}, {ds.sql_lit(inner)}) "
            "WHERE index_name IS NOT NULL"
        )
        try:
            rows = conn.execute(stmt).fetchall()
        except Exception:  # noqa: BLE001, S112 — file-mode conn: no quack table function
            continue
        names |= {str(r[0]) for r in rows}
    return names


def _index_names(conn, table: str) -> set[str]:
    if _is_duckdb_conn(conn):
        rows = conn.execute(
            "SELECT index_name FROM duckdb_indexes() WHERE table_name = ?",
            [table],
        ).fetchall()
        names = {str(r[0]) for r in rows}
        if not names:
            names |= _server_index_names(conn, table)
        return names
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?",
        [table],
    ).fetchall()
    return {str(r[0]) for r in rows}


def _plan_text(conn, sql: str) -> str:
    if _is_duckdb_conn(conn):
        # DuckDB EXPLAIN returns a physical plan; QUERY PLAN is SQLite syntax.
        rows = conn.execute(f"EXPLAIN {sql}").fetchall()
    else:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
    return " | ".join(str(cell) for row in rows for cell in row)


@pytest.mark.live
def test_live_graph_edges_has_json_valid_check():
    """P1 regression guard: the LIVE graph_edges must enforce JSON properties.

    SQLite canonical DDL uses CHECK(json_valid(properties)). DuckDB stores
    properties as JSON/STRUCT-shaped data; the guard accepts either explicit
    json_valid DDL or a DuckDB properties column typed as JSON."""
    conn = _live_conn()
    try:
        ddl = _table_sql(conn, "graph_edges")
        if _is_duckdb_conn(conn):
            rows = conn.execute(
                "SELECT data_type FROM duckdb_columns() "
                "WHERE table_name='graph_edges' AND column_name='properties'"
            ).fetchall()
            types = {str(r[0]).upper() for r in rows}
            # DuckDB canonical schema uses JSON/VARIANT typed properties; either
            # explicit json_valid DDL or a typed JSON/VARIANT column is acceptable.
            assert "json_valid(properties)" in ddl or any(
                ("JSON" in t or "VARIANT" in t) for t in types
            ), (
                "LIVE graph_edges properties are not JSON-typed/validated on DuckDB — "
                f"ddl={ddl!r} types={sorted(types)!r}"
            )
        else:
            assert "json_valid(properties)" in ddl, (
                "LIVE graph_edges is missing CHECK (json_valid(properties)) — "
                "run: python3 helpers/maintenance/rebuild_schema.py"
            )
    finally:
        conn.close()


@pytest.mark.live
def test_live_graph_analytics_pk_is_metric_first():
    """P3 regression guard: graph_analytics PK must be (metric, entity_name).

    SQLite exposes this in table DDL; DuckDB exposes PK columns through
    duckdb_constraints/constraint_column_usage."""
    conn = _live_conn()
    try:
        if _is_duckdb_conn(conn):
            rows = conn.execute(
                """
                SELECT constraint_column_names
                FROM duckdb_constraints()
                WHERE table_name = 'graph_analytics'
                  AND constraint_type = 'PRIMARY KEY'
                """
            ).fetchall()
            pk_cols: list[str] = []
            for row in rows:
                names = row[0]
                if isinstance(names, list):
                    pk_cols.extend(str(n) for n in names)
            assert pk_cols[:2] == ["metric", "entity_name"], (
                "LIVE graph_analytics PK is not (metric, entity_name) — "
                f"got {pk_cols!r}; run: python3 helpers/maintenance/rebuild_schema.py"
            )
        else:
            ddl = _table_sql(conn, "graph_analytics")
            assert "PRIMARY KEY (metric, entity_name)" in ddl, (
                "LIVE graph_analytics PK is not (metric, entity_name) — "
                "run: python3 helpers/maintenance/rebuild_schema.py"
            )
    finally:
        conn.close()


@pytest.mark.live
def test_live_entities_file_path_query_uses_index():
    """Q1 regression guard: file_path lookup must be index-backed.

    SQLite EXPLAIN reports SEARCH + index name; DuckDB EXPLAIN reports
    index/scan details differently, so accept an index scan/seek hint or
    the named index if present."""
    conn = _live_conn()
    try:
        detail = _plan_text(conn, "SELECT name FROM entities WHERE file_path = 'x'")
        detail_l = detail.lower()
        ok = "idx_entities_file_path" in detail_l or ("index" in detail_l and "scan" in detail_l)
        if not ok and _is_duckdb_conn(conn):
            # DuckDB may choose seq scan on tiny live snapshots; assert index exists.
            idx = _index_names(conn, "entities")
            ok = "idx_entities_file_path" in idx
        assert ok, (
            f"file_path lookup is not using the index: {detail} — "
            f"run: python3 helpers/maintenance/migrate_to_graph_edges.py"
        )
    finally:
        conn.close()


@pytest.mark.live
def test_live_entities_has_no_market_cap_column():
    """C2 regression guard: LIVE entities must NOT have market_cap."""
    conn = _live_conn()
    try:
        cols = _table_columns(conn, "entities")
        assert "market_cap" not in cols, (
            "LIVE entities still has a market_cap column (dropped in C2) — "
            "run: python3 helpers/maintenance/rebuild_schema.py"
        )
        idx_names = _index_names(conn, "entities")
        assert "idx_entities_market_cap" not in idx_names, (
            "LIVE entities still has idx_entities_market_cap (column dropped in C2)"
        )
    finally:
        conn.close()


@pytest.mark.live
def test_live_entities_has_no_index_membership_column():
    """L2 regression guard: LIVE entities must NOT have index_membership."""
    conn = _live_conn()
    try:
        cols = _table_columns(conn, "entities")
        assert "index_membership" not in cols, (
            "LIVE entities still has an index_membership column (dropped in L2) — "
            "run: python3 helpers/maintenance/rebuild_schema.py"
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# _parse_frontmatter — pure function
# ---------------------------------------------------------------------------
def test_parse_frontmatter_valid():
    text = "---\ntitle: Test\ntags:\n- sector/healthcare\n---\n\n# Body"
    fm = sc._parse_frontmatter(text)
    assert fm is not None
    assert fm["title"] == "Test"


def test_parse_frontmatter_no_frontmatter():
    text = "# Just a heading"
    assert sc._parse_frontmatter(text) is None


def test_parse_frontmatter_no_closing():
    text = "---\ntitle: Test\n"
    assert sc._parse_frontmatter(text) is None


def test_parse_frontmatter_bad_yaml():
    text = "---\nbad: yaml: [unclosed\n---"
    assert sc._parse_frontmatter(text) is None


# ---------------------------------------------------------------------------
# _check_tags_one — per-file tag logic
# ---------------------------------------------------------------------------
def test_check_tags_one_lowercase_canonical():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"tags": ["sector/healthcare", "entity_type/company"]}
    f, a = sc._check_tags_one(p, fm)
    assert f == []
    assert a == []


def test_check_tags_one_uppercase_fatal():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"tags": ["sector/Healthcare"]}
    f, a = sc._check_tags_one(p, fm)
    assert len(f) == 1
    assert "Healthcare" in f[0]


def test_check_tags_one_synonym_advisory():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"tags": ["sector/nonexistent"]}
    f, a = sc._check_tags_one(p, fm)
    assert f == []
    assert len(a) == 1


def test_check_tags_one_non_sector_tag_ignored():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"tags": ["entity_type/company", "edition/123"]}
    f, a = sc._check_tags_one(p, fm)
    assert f == []
    assert a == []


def test_check_tags_one_tags_not_list():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"tags": "sector/healthcare"}
    f, a = sc._check_tags_one(p, fm)
    assert f == []
    assert a == []


def test_check_tags_one_no_tags():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {}
    f, a = sc._check_tags_one(p, fm)
    assert f == []
    assert a == []


# ---------------------------------------------------------------------------
# _check_permalink_one — per-file permalink/sector logic
# ---------------------------------------------------------------------------
def test_check_permalink_one_match():
    p = sc.REPO_ROOT / "findata" / "Companies" / "healthcare" / "Test_Co.md"
    fm = {"permalink": "companies/healthcare/Test_Co"}
    assert sc._check_permalink_one(p, fm) == []


def test_check_permalink_one_mismatch():
    p = sc.REPO_ROOT / "findata" / "Companies" / "healthcare" / "Test_Co.md"
    fm = {"permalink": "companies/technology/Test_Co"}
    failures = sc._check_permalink_one(p, fm)
    assert len(failures) == 1
    assert "technology" in failures[0]


def test_check_permalink_one_no_permalink():
    p = sc.REPO_ROOT / "findata" / "Companies" / "healthcare" / "Test_Co.md"
    fm = {}
    assert sc._check_permalink_one(p, fm) == []


def test_check_permalink_one_non_companies():
    p = sc.REPO_ROOT / "findata" / "Sectors" / "healthcare.md"
    fm = {"permalink": "sectors/healthcare"}
    assert sc._check_permalink_one(p, fm) == []


# ---------------------------------------------------------------------------
# _check_date_one — per-file date logic
# ---------------------------------------------------------------------------
def test_check_date_one_ok():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"created": "2025-01-01", "last_modified": "2025-06-01"}
    assert sc._check_date_one(p, fm) == []


def test_check_date_one_modified_before_created():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"created": "2025-06-01", "last_modified": "2025-01-01"}
    failures = sc._check_date_one(p, fm)
    assert len(failures) == 1


def test_check_date_one_missing_created():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"last_modified": "2025-06-01"}
    assert sc._check_date_one(p, fm) == []


def test_check_date_one_missing_modified():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"created": "2025-01-01"}
    assert sc._check_date_one(p, fm) == []


def test_check_date_one_quoted_dates():
    p = sc.REPO_ROOT / "findata" / "Test.md"
    fm = {"created": "'2025-06-01'", "last_modified": "'2025-01-01'"}
    failures = sc._check_date_one(p, fm)
    assert len(failures) == 1


# ---------------------------------------------------------------------------
# _iter_findata_md — with temp directory
# ---------------------------------------------------------------------------
def test_iter_findata_md(tmp_path, monkeypatch):
    # Create a simple findata-like tree
    findata = tmp_path / "findata"
    findata.mkdir()
    (findata / "Test.md").write_text("---\ntitle: T\ntags: []\n---\n\n# T")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    results = list(sc._iter_findata_md(findata))
    assert len(results) == 1
    p, text, fm = results[0]
    assert fm is not None
    assert fm["title"] == "T"


# ---------------------------------------------------------------------------
# _has_node — just verify it returns a bool
# ---------------------------------------------------------------------------
def test_has_node_returns_bool():
    assert isinstance(sc._has_node(), bool)


# ---------------------------------------------------------------------------
# check_dependency_pinning — with temp pyproject.toml
# ---------------------------------------------------------------------------
def test_dependency_pinning_with_unpinned(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\ndependencies = ["yfinance>=0.2", "yaml==6.0"]\n',
    )
    _, advisory = sc.check_dependency_pinning()
    assert len(advisory) == 1
    assert "yfinance" in advisory[0]


def test_dependency_pinning_all_pinned(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\ndependencies = ["yfinance==0.2.31"]\n',
    )
    _, advisory = sc.check_dependency_pinning()
    assert advisory == []


def test_dependency_pinning_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    _, advisory = sc.check_dependency_pinning()
    assert advisory == []


# ---------------------------------------------------------------------------
# _walk — with temp directory
# ---------------------------------------------------------------------------
def test_walk_finds_py_files(tmp_path):
    (tmp_path / "a.py").write_text("x = 1")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.py").write_text("y = 2")
    (tmp_path / "c.txt").write_text("z")
    result = list(sc._walk(tmp_path, ".py"))
    assert len(result) == 2
    names = {p.name for p in result}
    assert names == {"a.py", "b.py"}


def test_walk_skips_venv(tmp_path):
    (tmp_path / "good.py").write_text("x")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "bad.py").write_text("x")
    result = list(sc._walk(tmp_path, ".py"))
    assert len(result) == 1
    assert result[0].name == "good.py"


# ---------------------------------------------------------------------------
# check_python_syntax — with temp directory
# ---------------------------------------------------------------------------
def test_python_syntax_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "good.py").write_text("x = 1\n")
    assert sc.check_python_syntax() == []


def test_python_syntax_catches_error(tmp_path, monkeypatch):
    """check_python_syntax surfaces compilation errors."""
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "bad.py").write_text("def f(\n")
    failures = sc.check_python_syntax()
    assert len(failures) >= 1
    assert "bad.py" in failures[0]


# ---------------------------------------------------------------------------
# check_helper_shebangs — with temp directory
# ---------------------------------------------------------------------------
def test_shebangs_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    (helpers / "good.py").write_text("#!/usr/bin/env python3\nx = 1")
    assert sc.check_helper_shebangs() == []


def test_shebangs_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    (helpers / "bad.py").write_text("x = 1")
    failures = sc.check_helper_shebangs()
    assert len(failures) == 1
    assert "bad.py" in failures[0]


def test_shebangs_skips_init(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    (helpers / "__init__.py").write_text("x = 1")
    assert sc.check_helper_shebangs() == []


def test_shebangs_skips_private(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    (helpers / "_private.py").write_text("x = 1")
    assert sc.check_helper_shebangs() == []


def test_shebangs_empty_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    (helpers / "empty.py").write_text("")
    failures = sc.check_helper_shebangs()
    assert len(failures) == 1
    assert "empty" in failures[0]


# ---------------------------------------------------------------------------
# check_merge_markers_and_artifacts — with temp directory
# ---------------------------------------------------------------------------
def test_merge_markers_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "code.py").write_text("x = 1\n")
    merge_failures, artifact_failures = sc.check_merge_markers_and_artifacts()
    assert merge_failures == []
    assert artifact_failures == []


def test_merge_markers_detects_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "conflict.py").write_text(
        "x = 1\n<<<<<<< HEAD\na = 1\n=======\na = 2\n>>>>>>> feature\n"
    )
    merge_failures, artifact_failures = sc.check_merge_markers_and_artifacts()
    assert len(merge_failures) == 1
    assert artifact_failures == []


def test_merge_markers_skips_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "image.png").write_bytes(b"\x89PNG\x00\x00\x00")
    merge_failures, artifact_failures = sc.check_merge_markers_and_artifacts()
    assert merge_failures == []
    assert artifact_failures == []


# ---------------------------------------------------------------------------
# check_required_files
# ---------------------------------------------------------------------------
def test_required_files_all_present(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    for f in ("pytest.ini", "pyproject.toml", "Makefile"):
        (tmp_path / f).write_text("x")
    assert sc.check_required_files() == []


def test_required_files_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "pytest.ini").write_text("x")
    failures = sc.check_required_files()
    assert "pyproject.toml" in failures
    assert "Makefile" in failures


# ---------------------------------------------------------------------------
# check_findata_yaml — combined runner with temp directory
# ---------------------------------------------------------------------------
def test_findata_yaml_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    findata = tmp_path / "findata"
    findata.mkdir()
    (findata / "test.md").write_text("---\ntitle: T\ntags: []\n---\n\n# T")
    fatal, advisory = sc.check_findata_yaml()
    assert fatal == []


# ---------------------------------------------------------------------------
# _db_path
# ---------------------------------------------------------------------------
def test_db_path(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    result = sc._db_path()
    assert result == tmp_path / "memory" / "research.db"


# ---------------------------------------------------------------------------
# check_sqlite_helper_usage — with temp directory
# ---------------------------------------------------------------------------
def test_sqlite_helper_usage_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    core = helpers / "core"
    core.mkdir(parents=True)
    (core / "db.py").write_text("import sqlite3\n")
    (core / "other.py").write_text("from helpers.core.db import connect\nx = 1")
    failures = sc.check_sqlite_helper_usage()
    assert failures == []


def test_sqlite_helper_usage_detects_violation(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    helpers = tmp_path / "helpers"
    misc = helpers / "misc"
    misc.mkdir(parents=True)
    (misc / "bad.py").write_text("import sqlite3\nconn = sqlite3.connect('x.db')\n")
    failures = sc.check_sqlite_helper_usage()
    assert len(failures) >= 1
    assert "bad.py" in failures[0]


# ---------------------------------------------------------------------------
# _live_store_exists — the orphan-markdown guard (2026-12-02)
# ---------------------------------------------------------------------------
def test_live_store_exists_sees_duckdb_sibling_only(tmp_path):
    """memory/research.db is retired: the .duckdb sibling alone is the store.
    Guarding on the .db path made check_orphan_markdown_files a silent no-op."""
    assert sc._live_store_exists(tmp_path / "research.db") is False
    (tmp_path / "research.duckdb").write_bytes(b"x")
    assert sc._live_store_exists(tmp_path / "research.db") is True


def test_live_store_exists_ignores_empty_file(tmp_path):
    (tmp_path / "research.db").touch()
    assert sc._live_store_exists(tmp_path / "research.db") is False


def test_orphan_markdown_guard_is_not_the_retired_db_path(tmp_path, monkeypatch):
    db = tmp_path / "memory" / "research.db"
    db.parent.mkdir()
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sc, "_live_store_exists", lambda _db: True)

    def _boom(*_a, **_k):
        raise FileNotFoundError("store unreadable")

    # check imports the house door lazily from helpers.core.db
    monkeypatch.setattr("helpers.core.db.connect", _boom)
    # Guard passed and the store was opened read-only (not skipped silently).
    with pytest.raises(FileNotFoundError):
        sc.check_orphan_markdown_files()


class TestMakefileHelpCompleteness:
    """Help output = every annotated target, alphabetically (drift guard).
    Added when the help block was regenerated (#138): 11 targets had
    silently gone missing from it."""

    def test_help_echoes_every_annotated_target(self):
        """Every `name: ## desc` target appears in the help echo block."""
        mk = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
        import re

        annotated = {m.group(1) for m in re.finditer(r"^([a-z0-9-]+):[^#\n]*##", mk, re.M)} - {
            "help"
        }
        echoed = set(re.findall(r'@echo "  ([a-z0-9-]+)', mk))
        assert annotated == echoed, (
            f"missing from help: {sorted(annotated - echoed)}; "
            f"stale in help: {sorted(echoed - annotated)}"
        )

    def test_help_lines_are_alphabetical(self):
        mk = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
        import re

        names = re.findall(r'@echo "  ([a-z0-9-]+)', mk)
        assert names == sorted(names), "help lines drifted out of alphabetical order"


# ---------------------------------------------------------------------------
# check_merge_markers_and_artifacts — stgit stack scope (2026-08-21)
# ---------------------------------------------------------------------------
def test_stack_scope_scans_only_stack_files(tmp_path, monkeypatch):
    """With a stack present, ONLY files touched by applied patches are
    scanned — the merged base is trusted by graduation."""
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "in_stack.py").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    (tmp_path / "not_in_stack.py").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    monkeypatch.setattr(sc, "_stack_files", lambda: {tmp_path / "in_stack.py"})
    merge_failures, _advisory = sc.check_merge_markers_and_artifacts()
    assert len(merge_failures) == 1
    assert "in_stack.py" in merge_failures[0]


def test_stack_scope_artifacts_and_stray_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "helpers").mkdir()
    (tmp_path / "helpers" / "x.bak").write_text("junk")
    (tmp_path / "helpers" / "__pycache__").mkdir()
    (tmp_path / "helpers" / "__pycache__" / "m.py").write_text("ok")
    monkeypatch.setattr(
        sc,
        "_stack_files",
        lambda: {
            tmp_path / "helpers" / "x.bak",
            tmp_path / "helpers" / "__pycache__" / "m.py",
        },
    )
    merge_failures, advisory = sc.check_merge_markers_and_artifacts()
    assert merge_failures == []
    assert any("x.bak" in a for a in advisory)  # artifact advisory
    assert any("__pycache__" in a for a in advisory)  # stray dir, no recursion


def test_fallback_flags_stray_dirs_without_recursing(tmp_path, monkeypatch):
    """No stack (plain checkout): cache/venv dirs are flagged once and
    their contents never scanned."""
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "code.py").write_text("x = 1\n")
    pycache = tmp_path / "__pycache__"
    pycache.mkdir()
    (pycache / "gen.py").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "lib.py").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    monkeypatch.setattr(sc, "_stack_files", lambda: None)
    merge_failures, advisory = sc.check_merge_markers_and_artifacts()
    assert merge_failures == []  # markers inside pruned dirs not scanned
    assert any("__pycache__" in a for a in advisory)
    assert any("venv" in a for a in advisory)


def test_fallback_skips_dotfile_binaries(tmp_path, monkeypatch):
    """.coverage is a suffix-less dotfile: name check, not suffix check."""
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / ".coverage").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    (tmp_path / "model.gguf").write_bytes(b"<<<<<<<\x00\x01")
    monkeypatch.setattr(sc, "_stack_files", lambda: None)
    merge_failures, _advisory = sc.check_merge_markers_and_artifacts()
    assert merge_failures == []


def test_fallback_used_when_not_a_stack_repo(tmp_path, monkeypatch):
    """A REPO_ROOT outside any stgit stack naturally degrades to the walk
    (the existing tmp_path tests exercise this implicitly; this pins it)."""
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    (tmp_path / "conflict.py").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    # The real _stack_files runs here: tmp_path is outside any stack -> None.
    merge_failures, _advisory = sc.check_merge_markers_and_artifacts()
    assert len(merge_failures) == 1


# --------------------------------------------------------------------------- #
# Embedding decode chokepoint (unified_search S3)                              #
# --------------------------------------------------------------------------- #
def _seed_py(monkeypatch, tmp_path, rel: str, body: str) -> None:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)


def test_embedding_decode_flags_json_loads_on_embedding_name(tmp_path, monkeypatch):
    """The strike shape: json.loads(embedding) in production code."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "app.py",
        "import json\n"
        "def f(row):\n"
        "    embedding = row[4]\n"
        "    vec = json.loads(embedding) if embedding else None\n",
    )
    fatal = sc.check_embedding_decode_chokepoint()
    assert len(fatal) == 1
    assert "app.py:4" in fatal[0]
    assert "load_vec" in fatal[0]


def test_embedding_decode_flags_vec_receiver(tmp_path, monkeypatch):
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/x.py",
        "import json\nv = json.loads(emb_blob)\n",
    )
    fatal = sc.check_embedding_decode_chokepoint()
    assert len(fatal) == 1
    assert "helpers/misc/x.py:2" in fatal[0]


def test_embedding_decode_passes_on_load_vec(tmp_path, monkeypatch):
    _seed_py(
        monkeypatch,
        tmp_path,
        "app.py",
        "from helpers.core.vec_codec import load_vec\nvec = load_vec(row[4]) if row[4] else None\n",
    )
    assert sc.check_embedding_decode_chokepoint() == []


def test_embedding_decode_passes_on_file_read_shapes(tmp_path, monkeypatch):
    """JSON documents on disk (caches, question banks) are a different
    format by design — read_text() calls are exempt even when named
    VEC_CACHE."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/bench/x.py",
        'import json\ncache = json.loads(VEC_CACHE.read_text(encoding="utf-8"))\n',
    )
    assert sc.check_embedding_decode_chokepoint() == []


def test_embedding_decode_passes_on_unrelated_json_loads(tmp_path, monkeypatch):
    _seed_py(
        monkeypatch,
        tmp_path,
        "app.py",
        "import json\ncfg = json.loads(config_text)\n",
    )
    assert sc.check_embedding_decode_chokepoint() == []


def test_embedding_decode_allowlists_migration_readers(tmp_path, monkeypatch):
    """The one-shot blob migration reads legacy TEXT by design."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/maintenance/migrate_embedding_blob.py",
        "import json\nvec = json.loads(value)\n",
    )
    assert sc.check_embedding_decode_chokepoint() == []


def test_embedding_decode_ignores_tests(tmp_path, monkeypatch):
    """Production scope only — tests legitimately seed TEXT fixtures."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "tests/test_x.py",
        "import json\nvec = json.loads(embedding_text)\n",
    )
    assert sc.check_embedding_decode_chokepoint() == []


# --------------------------------------------------------------------------- #
# Ontology doc roster drift (ontology_governance S0)                          #
# --------------------------------------------------------------------------- #


def _write_matching_doc(tmp_path: Path) -> Path:
    """A doc whose gated rosters exactly mirror the live registries."""
    lines = ["# t", ""]
    for name, values in sc.roster_registry_sources().items():
        lines += [f"<!-- roster: {name} -->", ""]
        lines += [f"- {v}" for v in sorted(values)]
        lines += ["", "<!-- /roster -->", ""]
    doc = tmp_path / "ontology.md"
    doc.write_text("\n".join(lines), encoding="utf-8")
    return doc


def test_ontology_rosters_pass_when_doc_matches_registries(tmp_path):
    assert sc.check_ontology_doc_rosters(_write_matching_doc(tmp_path)) == []


def test_ontology_rosters_fail_on_removed_value(tmp_path):
    doc = _write_matching_doc(tmp_path)
    text = doc.read_text(encoding="utf-8")
    first_edge = next(iter(sc.roster_registry_sources()["edge_types"]))
    doc.write_text(text.replace(f"- {first_edge}\n", "", 1), encoding="utf-8")
    failures = sc.check_ontology_doc_rosters(doc)
    assert len(failures) == 1
    assert "edge_types" in failures[0] and "missing from doc" in failures[0]
    assert first_edge in failures[0]


def test_ontology_rosters_fail_on_unknown_value(tmp_path):
    doc = _write_matching_doc(tmp_path)
    text = doc.read_text(encoding="utf-8")
    doc.write_text(
        text.replace("<!-- /roster -->", "- not_a_real_edge\n\n<!-- /roster -->", 1),
        encoding="utf-8",
    )
    failures = sc.check_ontology_doc_rosters(doc)
    assert len(failures) == 1
    assert "not in code registry: not_a_real_edge" in failures[0]


def test_ontology_rosters_fail_when_gated_roster_absent(tmp_path):
    doc = tmp_path / "ontology.md"
    doc.write_text("# t — no roster blocks at all\n", encoding="utf-8")
    failures = sc.check_ontology_doc_rosters(doc)
    assert len(failures) == len(sc.roster_registry_sources())
    assert all("absent from the doc" in f for f in failures)


def test_ontology_rosters_live_doc_is_green():
    """The shipped doc/design/ontology.md matches the code registries."""
    assert sc.check_ontology_doc_rosters() == []


# --------------------------------------------------------------------------- #
# Bare negated sort keys (chain_tally_determinism S3)                         #
# --------------------------------------------------------------------------- #


def test_bare_negated_sort_key_rejected(tmp_path, monkeypatch):
    """The proven flake shape: -kv[1] alone ties in PYTHONHASHSEED order."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/graph/tally.py",
        "def render(counts):\n    return sorted(counts.items(), key=lambda kv: -kv[1])\n",
    )
    fatal = sc.check_bare_negated_sort_keys()
    assert len(fatal) == 1
    assert "tally.py:2" in fatal[0]
    assert "tiebreak" in fatal[0]


def test_negated_sort_key_with_name_tiebreak_passes(tmp_path, monkeypatch):
    """The deterministic shape S1/S2 landed across the 18 tally sites."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/graph/tally.py",
        "def render(counts):\n    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))\n",
    )
    assert sc.check_bare_negated_sort_keys() == []


def test_bare_negated_sort_scoped_to_items_calls(tmp_path, monkeypatch):
    """Single-field sorts of unique keys (no .items()) are out of scope."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/graph/tally.py",
        "def render(pairs):\n    return sorted(pairs, key=lambda kv: -kv[1])\n",
    )
    assert sc.check_bare_negated_sort_keys() == []


def test_bare_negated_sort_ignores_tests(tmp_path, monkeypatch):
    """Production scope only (helpers/ + app.py), matching the chokepoint leg."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "tests/test_tally.py",
        "def render(counts):\n    return sorted(counts.items(), key=lambda kv: -kv[1])\n",
    )
    assert sc.check_bare_negated_sort_keys() == []


def test_bare_negated_sort_live_repo_is_green():
    """The shipped tree carries no bare -kv[1] tally renders."""
    assert sc.check_bare_negated_sort_keys() == []


# --------------------------------------------------------------------------- #
# Large production-data copies in tests (tmpfs amplification, 2026-09-27)    #
# --------------------------------------------------------------------------- #

_SANCTIONED_TEMPLATE_OWNER = "tests/_tmp_hygiene.py"
# tests that EXIST to cover the sidecar backups, hermetically (REPO and
# store roots retargeted to tmp via monkeypatch — no production reads).
_SIDECAR_BACKUP_COVERAGE_ALLOWLIST = {"test_db_maint_convo.py"}
# copy_production_db lives here and serves module/class-scoped fixtures
# (fuzz shortest_path 1x/worker, test_graph, the integration CLIs) —
# known debt, deferred with sizes in doc/improvements/pending.md
# ("production-DB copies in tests"); convert to a shared pruned template
# only if the deferred trigger fires. The test_integration_* entries
# carry the same pattern inline (module/class-scoped production backups
# for the integration gate). test_static_checks.py only mentions the
# pattern in this guard's own text. New test FILES must not add
# sqlite3.connect + .backup() of their own.
_PRODUCTION_COPY_ALLOWLIST = {
    "helpers.py",
    # downsampler class — operator-adjudicated VALID 2026-09-29: these
    # pin assertions against real downsampled production data; per-scope
    # backups stay (D2 closed: the schema-class consumers moved to
    # tests._tmp_hygiene.schema_template).
    "test_integration_maint_chain.py",
    "test_integration_note_writers.py",
    "test_static_checks.py",  # this guard's own text
    # _EvilConn mock (db maint convo restore drills): delegates .backup to
    # a real read-only conn but refuses VACUUM INTO — no production DB is
    # copied; the textual ".backup(" is the mock's delegation, flagged
    # 2026-11-20 gate triage (db_swap arc fallout).
    "test_db_maint_convo.py",
}


def _tests_dir() -> Path:
    return Path(__file__).resolve().parent


def test_no_production_db_backups_in_tests():
    """The only sanctioned production-DB copy in tests is the shared
    template builder (sqlite3.connect(production) + .backup(...) there).

    The lesson: a session/module-scoped fixture that backs up the
    production DB per xdist worker materialised ~6x 308 MB per
    live-invariants run and filled the tmpfs — 65 gate failures that
    looked like code. Route through the shared template family in
    tests/_tmp_hygiene (trimmed_template / schema_template /
    full_template, per the data shape the tests need).
    """
    for py in sorted(_tests_dir().glob("*.py")):
        rel = f"tests/{py.name}"
        if rel == _SANCTIONED_TEMPLATE_OWNER or py.name == "conftest.py":
            continue
        if py.name in _PRODUCTION_COPY_ALLOWLIST:
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        has_connect = "sqlite3.connect" in text
        has_backup = re.search(r"\.backup\(", text) is not None
        assert not (has_connect and has_backup), (
            f"{rel}: copies a sqlite DB inside a test — production-sized "
            "materialisations per worker are the tmpfs-amplification bug. "
            "Build from the shared template family in tests/_tmp_hygiene "
            "(trimmed/schema/full, per the data shape the tests need) instead."
        )


def test_copy_production_db_requestors_are_sanctioned():
    """copy_production_db call sites and SANCTIONED_REQUESTORS stay in
    1:1 lockstep (production_db_copy_audit, 2026-09-29).

    Deny-by-default at runtime only bites when the call is MADE; this
    guard bites at review time — an unsanctioned (or dead) entry can't
    land silently. Every call site must pass ``requestor="<key>"`` as a
    string literal, every key must be in the registry, and every
    registry key must still have a live call site.
    """
    from tests.helpers import SANCTIONED_REQUESTORS

    call_re = re.compile(r"copy_production_db\((?:[^()]|\([^()]*\))*\)", re.DOTALL)
    req_re = re.compile(r'requestor="([^"]+)"')
    seen: set[str] = set()
    for py in sorted(_tests_dir().glob("*.py")):
        if py.name == "helpers.py":
            continue  # the chokepoint module itself (no call sites; the
            # runtime gate + its registry live there)
        text = py.read_text(encoding="utf-8", errors="replace")
        for call in call_re.findall(text):
            m = req_re.search(call)
            assert m is not None, (
                f"tests/{py.name}: copy_production_db without a literal "
                'requestor="..." — the sanction gate needs a statically '
                "checkable key"
            )
            seen.add(m.group(1))
    unsanctioned = seen - set(SANCTIONED_REQUESTORS)
    assert not unsanctioned, f"unsanctioned copy_production_db requestors: {sorted(unsanctioned)}"
    dead = set(SANCTIONED_REQUESTORS) - seen
    assert not dead, (
        f"sanctioned but no live call site (sanctions must not outlive "
        f"their requestors): {sorted(dead)}"
    )


def test_dbmaintainer_constructions_opt_out_of_sidecar_backups():
    """Every DBMaintainer( in tests must pass backup_sidecars=False.

    run() otherwise copies the PRODUCTION sidecar world (embed store,
    note corpus, convo_search index pair, convo corpus tar, memory/
    catch-all — hundreds of MB) into pytest basetemp. The one exception
    is the module whose subject IS the sidecar coverage, hermetic via
    monkeypatched roots.
    """
    call_re = re.compile(r"DBMaintainer\((?:[^()]|\([^()]*\))*\)", re.DOTALL)
    for py in sorted(_tests_dir().glob("*.py")):
        if py.name in _SIDECAR_BACKUP_COVERAGE_ALLOWLIST:
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        for i, call in enumerate(call_re.findall(text)):
            assert "backup_sidecars=False" in call, (
                f"tests/{py.name}: DBMaintainer construction #{i + 1} lacks "
                "backup_sidecars=False — run() would copy the production "
                "sidecar world into pytest tmp."
            )


# --------------------------------------------------------------------------- #
# noqa inside a SQL literal (noqa_in_sql_literal_lint S3)                     #
# --------------------------------------------------------------------------- #


def test_noqa_inside_sql_literal_rejected(tmp_path, monkeypatch):
    """The live defect: the directive precedes the closing quotes, so it is
    interpolated into the SQL. DuckDB rejects it (ParserException near "#"),
    and ruff cannot see the corruption — only re-reports S608."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/bad.py",
        "def rows(con):\n"
        "    return con.execute(\n"
        '        f"""SELECT a, b  # noqa: S608\n'
        '            FROM t WHERE k = ?""",\n'
        "        [],\n"
        "    )\n",
    )
    fatal, advisory = sc.check_noqa_in_sql_literal()
    assert advisory == []
    assert len(fatal) == 1, fatal
    assert "bad.py:3" in fatal[0]
    assert "query text" in fatal[0]


def test_noqa_on_later_line_of_multiline_literal_rejected(tmp_path, monkeypatch):
    """B2 (range review): the span walk must reach EVERY line of a
    multi-line literal. The old walk ran "1 + body.count(<newline>)" on the
    already-split LIST — always 0 — so only line 1 was inspected and a
    directive seeded on a later line was silently unadjudicated."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/bad_later_line.py",
        "def rows(con):\n"
        "    return con.execute(\n"
        '        f"""SELECT a, b\n'
        "            FROM t  # noqa: S608\n"
        '            WHERE k = ?""",\n'
        "        [],\n"
        "    )\n",
    )
    fatal, advisory = sc.check_noqa_in_sql_literal()
    assert advisory == []
    assert len(fatal) == 1, fatal
    assert "bad_later_line.py:4" in fatal[0]


def test_noqa_between_concatenated_parts_is_a_real_comment(tmp_path, monkeypatch):
    """The §2.2 trap: a directive BETWEEN implicitly concatenated parts is a
    genuine COMMENT token, not literal text. ast.get_source_segment reports
    it as a hit (76 false positives measured); tokenize must not."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/ok_concat.py",
        "def rows(con):\n"
        "    return con.execute(\n"
        '        "SELECT a, b "  # noqa: S608  # parameterized\n'
        '        "FROM t",\n'
        "        [],\n"
        "    )\n",
    )
    assert sc.check_noqa_in_sql_literal() == ([], [])


def test_noqa_after_closing_quotes_passes(tmp_path, monkeypatch):
    """The house-correct multi-line placement: ruff's span ends on the line
    holding the closing quotes, so the directive trails there."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/ok_placed.py",
        "def rows(con):\n"
        "    return con.execute(\n"
        '        f"""SELECT a, b\n'
        '            FROM t WHERE k = ?""",  # noqa: S608  # values ?-bound\n'
        "        [],\n"
        "    )\n",
    )
    assert sc.check_noqa_in_sql_literal() == ([], [])


def test_noqa_in_executemany_fault_and_docstring_is_not_flagged(tmp_path, monkeypatch):
    """executemany is the same hazard; a module DOCSTRING that merely quotes
    the convention is prose, never an execute() argument."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/ok_many.py",
        '"""Writes rows; a directive here (`# noqa: S608`) is prose."""\n'
        "def rows(con, data):\n"
        "    con.executemany(\n"
        '        f"""INSERT INTO t VALUES (?  # noqa: S608\n'
        '        )""",\n'
        "        data,\n"
        "    )\n",
    )
    fatal, advisory = sc.check_noqa_in_sql_literal()
    assert advisory == []
    assert len(fatal) == 1, fatal
    assert "executemany()" in fatal[0]


def test_noqa_inside_single_line_fstring_reports_the_right_line(tmp_path, monkeypatch):
    """The arg shares the `execute(` line, so the finding must NOT be off by
    one — pins the rebase onto arg.lineno rather than the call's line."""
    _seed_py(
        monkeypatch,
        tmp_path,
        "helpers/misc/bad_inline.py",
        'def rows(con):\n    return con.execute(f"""SELECT a FROM t  # noqa: S608""", [])\n',
    )
    fatal, _ = sc.check_noqa_in_sql_literal()
    assert len(fatal) == 1, fatal
    assert "bad_inline.py:2" in fatal[0]


# --------------------------------------------------------------------------- #
# Proposal lifecycle: live list may not advertise an archived proposal         #
# --------------------------------------------------------------------------- #
def _seed_proposals(monkeypatch, tmp_path, bullets: str, archived: tuple[str, ...] = ()):
    """Seed a minimal doc/improvements tree and repoint REPO_ROOT at it."""
    proposals = tmp_path / "doc" / "improvements" / "proposals"
    archive = tmp_path / "doc" / "improvements" / "archive"
    proposals.mkdir(parents=True)
    archive.mkdir(parents=True)
    (proposals / "README.md").write_text(
        "# Live proposals\n\n## Current live proposals\n\n" + bullets, encoding="utf-8"
    )
    for name in archived:
        (archive / f"{name}.md").write_text("# archived\n", encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    return proposals, archive


def test_live_list_flags_archived_proposal_without_marker(tmp_path, monkeypatch):
    """2026-11-08 regression: `served_store_read_funnel` sat in the live list
    for five days after #476 archived it, because the stale bullet named the
    proposal WITHOUT a .md extension — the pre-existing existence check only
    looked at `.md`-suffixed tokens, so nothing fired."""
    _seed_proposals(
        monkeypatch,
        tmp_path,
        "- `served_store_read_funnel` — filed 2026-11-03, S1 wire-attach\n"
        "  fallback, S2 liveness probe.\n",
        archived=("served_store_read_funnel",),
    )
    fatal, _ = sc.check_proposal_lifecycle()
    assert len(fatal) == 1, fatal
    assert "still advertises served_store_read_funnel" in fatal[0]
    assert "*(archived" in fatal[0]


def test_live_list_accepts_archived_marker(tmp_path, monkeypatch):
    """The house marker retires the warning even though the name is archived."""
    _seed_proposals(
        monkeypatch,
        tmp_path,
        "- *(archived 2026-11-03)* — `served_store_read_funnel` filed and\n"
        "  executed the same day, #476 (`../archive/tooling/served_store_read_funnel.md`).\n",
        archived=("served_store_read_funnel",),
    )
    assert sc.check_proposal_lifecycle() == ([], [])


def test_live_list_recap_bullet_marker_retires_batch(tmp_path, monkeypatch):
    """The trailing recap bullet enumerates a whole archived batch under one
    *(none live)* marker; its members must not each be flagged."""
    _seed_proposals(
        monkeypatch,
        tmp_path,
        "- *(none live)* — `rust_proptest_properties` filed + executed +\n"
        "  archived same day, and `rust_cargo_llvm_cov` archived the same day.\n",
        archived=("rust_proptest_properties", "rust_cargo_llvm_cov"),
    )
    assert sc.check_proposal_lifecycle() == ([], [])


def test_live_list_marker_on_one_bullet_does_not_excuse_another(tmp_path, monkeypatch):
    """The marker is per-bullet: a retired entry never shields the next one."""
    _seed_proposals(
        monkeypatch,
        tmp_path,
        "- *(archived 2026-11-03)* — `first_topic` (#476).\n"
        "- `second_topic` — still advertised live.\n",
        archived=("first_topic", "second_topic"),
    )
    fatal, _ = sc.check_proposal_lifecycle()
    assert len(fatal) == 1, fatal
    assert "still advertises second_topic" in fatal[0]


def _readme_section_bullet_cases() -> list[tuple[str, str, list[str]]]:
    """(name, README live-section text, expected advisory substrings)."""
    live = "## Current live proposals\n"
    return [
        (
            "live_plus_archived_no_heading",
            live + "- `topic_a` — live.\n- *(archived 2026-12-11)* — `old_x` #618.\n",
            ["## Archived proposals"],
        ),
        (
            "live_plus_archived_with_heading",
            live
            + "- `topic_a` — live.\n\n## Archived proposals\n\n- *(archived 2026-12-11)* — `old_x` #618.\n",
            [],
        ),
        (
            "lone_retired_entry_is_convention",
            live + "- *(archived 2026-12-11)* — `old_x` #618.\n",
            [],
        ),
        ("empty_without_pointer", live + "\n", ["*(none)*"]),
        ("empty_with_pointer", live + "- *(none)* — nothing live.\n", []),
    ]


@pytest.mark.parametrize(("name", "text", "want"), _readme_section_bullet_cases())
def test_readme_section_boundary_advisory(tmp_path, monkeypatch, name, text, want):
    """S12 (sql_read_path_followups_2026_12_12): the README boundary rules
    are ADVISORY — never fatal — and fire on exactly the 2026-12-12 shape."""
    _seed_proposals(monkeypatch, tmp_path, text.split("## Current live proposals\n", 1)[1])
    readme = tmp_path / "doc" / "improvements" / "proposals" / "README.md"
    readme.write_text(text, encoding="utf-8")
    fatal, advisory = sc.check_proposal_lifecycle()
    assert fatal == [], fatal
    for sub in want:
        assert any(sub in line for line in advisory), (name, advisory)
    if not want:
        assert advisory == [], (name, advisory)


def test_readme_section_boundary_live_repo_is_clean():
    """The real README keeps its pointer / heading (the arc defect)."""
    _, advisory = sc.check_proposal_lifecycle()
    assert not any("proposals/README" in line for line in advisory), advisory


# --------------------------------------------------------------------------- #
# Loop-invariant recomputation (ladder_indexing arc, 2026-11-11)              #
# --------------------------------------------------------------------------- #
def test_loop_invariant_set_recomputation_flagged(tmp_path, monkeypatch):
    """set() on an operand bound outside the loop is advisory-flagged."""
    src = "def f(names, m):\n    for k in m:\n        s = set(names.split())\n        del s\n"
    (tmp_path / "probe.py").write_text(src, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_loop_invariant_recomputation()
    assert fatal == []
    assert len(advisory) == 1
    assert "probe.py:3" in advisory[0]
    assert "set()/split()/re.compile() on names" in advisory[0]


def test_loop_invariant_recompile_flagged(tmp_path, monkeypatch):
    """re.compile() on a loop-invariant operand is advisory-flagged."""
    src = (
        "import re\n"
        "def f(pat, lines):\n"
        "    for line in lines:\n"
        "        rx = re.compile(pat)\n"
        "        rx.search(line)\n"
    )
    (tmp_path / "probe.py").write_text(src, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_loop_invariant_recomputation()
    assert fatal == []
    assert len(advisory) == 1
    assert "probe.py:4" in advisory[0]


def test_loop_variable_operand_not_flagged(tmp_path, monkeypatch):
    """Operands bound inside the loop (e.g. the loop var) are legitimate."""
    src = "def f(m):\n    for k in m:\n        s = set(k.split())\n        del s\n"
    (tmp_path / "probe.py").write_text(src, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_loop_invariant_recomputation()
    assert (fatal, advisory) == ([], [])


def test_nested_function_body_not_flagged(tmp_path, monkeypatch):
    """Calls inside a nested def are not per-iteration work — skipped."""
    src = (
        "def f(m):\n"
        "    for k in m:\n"
        "        def g():\n"
        "            return set(names.split())\n"
        "        del g\n"
    )
    (tmp_path / "probe.py").write_text(src, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_loop_invariant_recomputation()
    assert (fatal, advisory) == ([], [])


# ---------------------------------------------------------------------------
# sqlite_residue_census_sweep S2: SQLite residue idioms leg
# ---------------------------------------------------------------------------
def test_residue_idioms_clean(tmp_path, monkeypatch):
    """Insert above helpers imports, no 2-arg min/max in SQL, no `IS NOT ?`,
    pragma absent (or gated): zero findings, incl. a Python `min(a, b)` and
    a `IS NOT NULL` which must NOT trip the SQL-literal regexes."""
    f = tmp_path / "helpers" / "misc" / "ok.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
        "from helpers.core.db import connect  # noqa: E402\n"
        "mn = min(a, b)\n"
        'SQL = "SELECT * FROM t WHERE x IS NOT NULL AND y = ?"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_sqlite_residue_idioms() == []


def test_residue_idioms_raw_prefilter_skips_ast(tmp_path, monkeypatch):
    """S7: a SQL-ish file with no candidate idiom must skip ast.parse/walk.

    `SELECT ... IS NOT NULL` used to pass the coarse SELECT/INSERT prefilter
    and pay for a full parse; the S7 defect-pattern prefilter rejects it.
    """
    f = tmp_path / "helpers" / "misc" / "sql_only.py"
    f.parent.mkdir(parents=True)
    src = 'SQL = "SELECT * FROM t WHERE x IS NOT NULL"\n'
    f.write_text(src, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    real_parse = sc.ast.parse
    calls: list[tuple] = []

    def _spy(*args, **kwargs):
        calls.append(args)
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(sc.ast, "parse", _spy)
    assert sc._residue_idiom_findings(f) == []
    # literal_eval parses each string token; only the whole-file parse matters.
    assert [call for call in calls if call[0] == src] == []


def test_residue_idioms_adjacent_literals_still_flagged(tmp_path, monkeypatch):
    """S7 guard: implicit concatenation is a candidate even when no single
    raw substring matches, so the prefilter must not skip the AST pass."""
    f = tmp_path / "helpers" / "misc" / "adjacent.py"
    f.parent.mkdir(parents=True)
    f.write_text('SQL = "DELETE FROM t WHERE x IS NOT " "?"\n', encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_sqlite_residue_idioms()
    assert len(failures) == 1
    assert "IS DISTINCT FROM" in failures[0]


def test_residue_idioms_catches_all_four(tmp_path, monkeypatch):
    """One file, four idioms: (a) helpers import above the insert, (b) 2-arg
    min/max in a SQL literal, (c) bare `IS NOT ?`, (d) defer_foreign_keys
    without an sqlite gate nearby."""
    f = tmp_path / "helpers" / "misc" / "bad.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        "from helpers.core import db\n"
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
        'SQL = "SELECT min(a, b) FROM t GROUP BY g"\n'
        'SQL2 = "DELETE FROM t WHERE x IS NOT ?"\n'
        'SQL3 = "PRAGMA defer_foreign_keys = ON"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_sqlite_residue_idioms()
    assert len(failures) == 4
    joined = "\n".join(failures)
    assert "sys.path.insert" in joined
    assert "2-argument" in joined
    assert "IS DISTINCT FROM" in joined
    assert "defer_foreign_keys" in joined


def test_residue_idioms_skips_docstrings_comments_typechecking(tmp_path, monkeypatch):
    """The 2026-11-26 false-positive classes: formula prose in docstrings
    (`max(|q|, |e|)`), removal-note comments ("no PRAGMA defer_foreign_keys"),
    and TYPE_CHECKING-guarded helpers imports above the insert are all
    legal — none may be flagged."""
    f = tmp_path / "helpers" / "misc" / "doc_prose.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from helpers.core.corpus import Corpus\n"
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
        "def probe(q, e):\n"
        '    """Score = |overlap| / max(|q_tokens|, |e_tokens|).\n'
        "    The SQL is `SELECT min(a, b) FROM t` in the docs only.\n"
        '    """\n'
        "    return 1.0\n"
        "# No `PRAGMA defer_foreign_keys` here: DuckDB rejects the pragma.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_sqlite_residue_idioms() == []


def test_residue_idioms_pragma_with_sqlite_gate_is_clean(tmp_path, monkeypatch):
    """(d) is context-sensitive: a defer_foreign_keys within the gate window
    (sqlite3 import / is_sqlite conditional nearby) is legal."""
    f = tmp_path / "helpers" / "misc" / "gated.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        "import sqlite3\n"
        'SQL = "PRAGMA defer_foreign_keys = ON"\n'
        'SQL2 = "SELECT min(a, b) FROM t"\n',  # still flagged: not gated-ness, (b)
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_sqlite_residue_idioms()
    assert len(failures) == 1
    assert "2-argument" in failures[0]


def test_residue_idioms_leg_self_site_exempt(tmp_path, monkeypatch):
    """The leg's own definition site cites every pattern in finding messages
    and regex literals — exempt it or it self-flags forever."""
    f = tmp_path / "helpers" / "validators" / "static_checks.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        'MSG = "PRAGMA defer_foreign_keys outside an sqlite-gated context"\n'
        'SQL = "SELECT min(a, b) FROM t"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_sqlite_residue_idioms() == []


# ---------------------------------------------------------------------------
# sql_lint_fuzz S1: DuckDB dialect traps leg
# ---------------------------------------------------------------------------
def test_dialect_traps_clean(tmp_path, monkeypatch):
    """Safe shapes stay clean: IS NULL / IS NOT NULL / IS [NOT] DISTINCT
    FROM, parameter placeholders, trim(x, chars), scalar-subquery ANY,
    duckdb_databases() without file_path, quoted `symmetric` — and the
    2026-12-02 census false-positive class (lowercase English `is` inside
    prompts, help strings and SQL comments) must NOT flag: the IS rule is
    case-sensitive on purpose."""
    f = tmp_path / "helpers" / "misc" / "ok.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        'SQL = "SELECT * FROM t WHERE x IS NOT NULL AND y IS NULL"\n'
        'SQL2 = "SELECT * FROM s WHERE a IS NOT DISTINCT FROM b"\n'
        'SQL3 = "SELECT * FROM s WHERE a IS DISTINCT FROM ?"\n'
        "SQL4 = \"SELECT trim(name, ' ') FROM t\"\n"
        'SQL5 = "SELECT * FROM t WHERE k = ANY((SELECT id FROM u))"\n'
        'SQL6 = "SELECT path FROM duckdb_databases()"\n'
        'SQL7 = "SELECT region FROM sales GROUP BY region"\n'
        'PROMPT = "For each entity, read its concall section: it is our "\n'
        'HELP = "explicitly delete ONE model\'s cache rows (rollback insurance)"\n'
        'COMMENT_SQL = "SELECT x FROM t -- valid values is documented above"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_sql_dialect_traps() == []


def test_dialect_traps_catches_all_five(tmp_path, monkeypatch):
    """One file, the five landed traps: `x IS y` and `x IS NOT other.col`
    (IS rule, both arms), btrim(), `= ANY(?)` with a bound placeholder,
    duckdb_databases().file_path, unquoted GROUP BY `symmetric`."""
    f = tmp_path / "helpers" / "misc" / "bad.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        'SQL1 = "SELECT * FROM t WHERE x IS y"\n'
        'SQL2 = "UPDATE u SET flag = 1 WHERE k IS NOT other.k"\n'
        "SQL3 = \"SELECT btrim(name, ' ') FROM t\"\n"
        'SQL4 = "SELECT * FROM t WHERE k = ANY(?)"\n'
        'SQL5 = "SELECT file_path FROM duckdb_databases()"\n'
        'SQL6 = "SELECT region FROM sales GROUP BY symmetric"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc.check_sql_dialect_traps()
    assert len(failures) == 6
    joined = "\n".join(failures)
    assert "IS [NOT] DISTINCT FROM" in joined
    assert "2-arg trim" in joined
    assert "IN-builder" in joined
    assert "named `path`" in joined
    assert "`symmetric`" in joined


def test_dialect_traps_embeddings_upsert_allowlisted(tmp_path, monkeypatch):
    """The one allowlisted site: the engine-branched DuckDB-only upsert in
    helpers/graph/embeddings.py uses `IS NOT excluded.*` correctly — clean
    there, flagged anywhere else."""
    good = tmp_path / "helpers" / "graph" / "embeddings.py"
    other = tmp_path / "helpers" / "misc" / "other.py"
    good.parent.mkdir(parents=True)
    other.parent.mkdir(parents=True)
    upsert = (
        "SQL = (\n"
        '    "UPDATE company_embeddings SET model = excluded.model "\n'
        '    "WHERE company_embeddings.embedding IS NOT excluded.embedding"\n'
        ")\n"
    )
    good.write_text(upsert, encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    # the allowlisted path itself is clean
    assert sc.check_sql_dialect_traps() == []
    # the identical text at a non-allowlisted path still flags
    other.write_text(upsert, encoding="utf-8")
    failures = sc.check_sql_dialect_traps()
    assert len(failures) == 1
    assert "helpers/misc/other.py" in failures[0]
    assert "IS [NOT] DISTINCT FROM" in failures[0]


def test_dialect_traps_leg_self_site_exempt(tmp_path, monkeypatch):
    """The leg's own definition site cites every pattern in finding
    messages and regex literals — exempt it or it self-flags forever."""
    f = tmp_path / "helpers" / "validators" / "static_checks.py"
    f.parent.mkdir(parents=True)
    f.write_text(
        'MSG = "IS/IS NOT against a column or expression in a SQL literal"\n'
        'SQL = "SELECT btrim(x) FROM t"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    assert sc.check_sql_dialect_traps() == []


# --- static_checks_hot_legs S3: the residue prefilter must be sound --------- #
# Each source keeps its defect pattern out of a raw-source regex — escape
# encoded, split across pieces, or inside an f/t-string. The AST pass reports
# every one; the prefilter used to wave the file through without parsing.

_SEEDED_BAD_SOURCES = [
    # (h1) an escape-encoded character completes a split pattern
    (r'SQL = "SELECT 1 WHERE a IS NOT " "\x3f"', "IS DISTINCT FROM"),
    (r'SQL = "DELETE FROM t WHERE x IS NOT " "\77"', "IS DISTINCT FROM"),
    (r'SQL = "DELETE FROM t WHERE x IS NOT " "\N{QUESTION MARK}"', "IS DISTINCT FROM"),
    # (h2) an encoded keyword in a token that shows no fragment
    (r'SQL = "SELECT \x6dax(a, b) FROM t"', "2-argument"),
    # (h3) FSTRING_MIDDLE text is not the literal's value
    (r'SQL = f"SELECT 1 WHERE a IS NOT \x3f"', "IS DISTINCT FROM"),
    # (h4) a field-less f-string joins its neighbours into one Constant
    ('SQL = f"DELETE FROM t WHERE x IS NOT " "?"', "IS DISTINCT FROM"),
    ('SQL = "DELETE FROM t WHERE x IS NOT " f"?"', "IS DISTINCT FROM"),
    # (h5) t-strings (PEP 750) are str Constants too
    (r'SQL = t"DELETE FROM t WHERE x IS NOT \x3f"', "IS DISTINCT FROM"),
    # (h6) the fragment itself straddles two pieces
    ('SQL = "SELECT mi" "n(a, b) FROM t"', "2-argument"),
    ('SQL = "defer_" "foreign_keys"', "defer_foreign_keys"),
    (r'SQL = f"SELECT m\N{LATIN SMALL LETTER I}n(q, e) FROM t"', "2-argument"),
]
_SEEDED_BAD_IDS = [
    "h1-hex",
    "h1-octal",
    "h1-named",
    "h2-encoded-keyword",
    "h3-fmiddle",
    "h4-fieldless-first",
    "h4-fieldless-second",
    "h5-tstring",
    "h6-split-min",
    "h6-split-defer",
    "h6-fstring-cut",
]


@pytest.mark.parametrize(("src", "marker"), _SEEDED_BAD_SOURCES, ids=_SEEDED_BAD_IDS)
def test_residue_prefilter_admits_hidden_patterns(tmp_path, monkeypatch, src, marker):
    """The prefilter cannot see these in the raw source; the AST can."""
    assert not any(rx.search(src) for rx in sc._SQL_DEFECT_RES)
    f = tmp_path / "helpers" / "misc" / "hidden.py"
    f.parent.mkdir(parents=True)
    f.write_text(src + "\n", encoding="utf-8")
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    failures = sc._residue_idiom_findings(f)
    assert len(failures) == 1, failures
    assert marker in failures[0]


def test_residue_prefilter_still_skips_escape_only_files():
    """Cost guard: escape sequences alone do not make a file a candidate."""
    src = (
        "import re\n"
        r'PATH = "a\tb\x41\n"'
        "\n"
        r'REGEX = r"\d+\s+"'
        "\n"
        r'FMT = f"{name}\t\x41"'
        "\n"
        r'TPL = t"{name}\x41"'
        "\n"
    )
    assert sc._raw_source_has_residue_candidate(src) is False


_FUZZ_VOCAB = [
    "SELECT 1 WHERE a IS NOT ",
    "?",
    "SELECT ",
    "max(a, b) FROM t",
    "min(a, b)",
    "SELECT min(q, e) FROM t",
    "defer_foreign_keys",
    "PRAGMA ",
    " = ON",
    "PRAGMA defer_",
    "foreign_keys = ON",
    "x",
    "",
    "IS ",
    "NOT ",
    " ",
    "SELECT :n FROM t WHERE a IS NOT ",
    "IS NOT $1",
    "DELETE FROM t WHERE x IS NOT ",
    ":param",
    "\\n",
    "{}",
    "INSERT INTO t VALUES (?)",
]
_FUZZ_TAILS = [
    "n(a, b) FROM t",
    "x(q, e)",
    "OT ?",
    "OT :p",
    "OT $1",
    "foreign_keys",
    " ?",
    "oreign_keys = ON",
]
_FUZZ_PREFIXES = ["", "r", "u", "f", "rf", "fr", "t", "rt", "tr"]
_FUZZ_QUOTES = ['"', "'", '"""', "'''"]


def _fuzz_escape(ch: str, rng: random.Random) -> str:
    n = ord(ch)
    if (ch in "?:" or ch.isalpha()) and rng.random() < 0.3:
        kind = rng.choice(["x", "o", "u", "N"])
        if kind == "x" and n < 256:
            return f"\\x{n:02x}"
        if kind == "o" and n < 128:
            return f"\\{n:03o}"
        if kind == "u":
            return f"\\u{n:04x}"
        if kind == "N":
            try:
                return f"\\N{{{unicodedata.name(ch)}}}"
            except ValueError:
                return ch
    return ch


def _fuzz_piece(value: str, rng: random.Random, allow_t: bool) -> str | None:
    prefix = rng.choice(_FUZZ_PREFIXES)
    if "t" in prefix and not allow_t:
        return None
    quote = rng.choice(_FUZZ_QUOTES)
    body = value
    if "f" in prefix or "t" in prefix:
        body = body.replace("{", "{{").replace("}", "}}")
    if "r" not in prefix:
        body = "".join(_fuzz_escape(c, rng) for c in body)
    if quote[0] in body:
        return None
    piece = f"{prefix}{quote}{body}{quote}"
    is_ft = "f" in prefix or "t" in prefix
    if is_ft and rng.random() < 0.2 and not body.endswith("\\"):
        piece = piece[:-1] + "{y}" + piece[-1]  # a replacement field ends a run
    return piece


def _fuzz_source(rng: random.Random) -> str | None:
    """One assignment whose right side is 1-4 implicitly joined pieces."""
    allow_t = rng.random() < 0.15
    parts = []
    for _ in range(rng.randint(1, 3)):
        value = rng.choice(_FUZZ_VOCAB)
        if rng.random() < 0.45:
            # cut the value, often inside a fragment
            frags = [m for m in re.finditer(r"(?i)min|max|IS\s+NOT|defer_", value)]
            if frags and rng.random() < 0.8:
                fm = rng.choice(frags)
                cut = fm.start() + rng.randint(1, max(1, fm.end() - fm.start() - 1))
            else:
                cut = rng.randint(1, max(1, len(value) - 1))
            value = value[:cut]
        piece = _fuzz_piece(value, rng, allow_t)
        if piece is None:
            return None
        parts.append(piece)
    if rng.random() < 0.5:
        piece = _fuzz_piece(rng.choice(_FUZZ_TAILS), rng, allow_t)
        if piece is not None:
            parts.append(piece)
    joiner = rng.choice([" ", "\n", "  # note\n", "", "\\\n"])
    inner = joiner.join(parts)
    return f"X = (\n    {inner}\n)\n" if "\n" in joiner else f"X = {inner}\n"


def test_residue_prefilter_is_sound_on_a_seeded_corpus(tmp_path, monkeypatch):
    """The contract: the AST pass reports a finding only in a file the
    prefilter called a candidate. The corpus mixes prefixes, quote styles,
    escape encodings, f/t-strings, joiners and cuts inside a fragment; it is
    seeded, so a failure reproduces. Before S3 it missed ~90% of the
    hidden-pattern cases."""
    f = tmp_path / "helpers" / "m.py"
    f.parent.mkdir()
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    real = sc._raw_source_has_residue_candidate
    rng = random.Random(20261130)
    seen: set[str] = set()
    positive = hidden = 0
    for _ in range(3000):
        src = _fuzz_source(rng)
        if src is None or src in seen:
            continue
        seen.add(src)
        try:
            ast.parse(src)
        except SyntaxError:
            continue
        f.write_text(src, encoding="utf-8")
        monkeypatch.setattr(sc, "_raw_source_has_residue_candidate", lambda s: True)
        truth = sc._residue_idiom_findings(f)
        monkeypatch.setattr(sc, "_raw_source_has_residue_candidate", real)
        assert sc._residue_idiom_findings(f) == truth, src
        if truth:
            positive += 1
            hidden += not any(rx.search(src) for rx in sc._SQL_DEFECT_RES)
    # the corpus is not vacuous: it contains reported cases, most of them
    # invisible to a raw-source scan
    assert positive >= 40, (positive, hidden)
    assert hidden >= 15, (positive, hidden)
