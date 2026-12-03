"""
Shared pytest fixtures for the FinData QA suite.

Builds a synthetic vault + a seeded SQLite DB with intentional defects so the
two validators can be exercised deterministically, isolated from the live
memory/research.db / findata vault.
"""

import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

# Make the repo root importable so `import app as A` and `from helpers...`
# work regardless of whether pytest was invoked as `pytest tests/foo.py`
# (rootdir = tests/) or as `pytest` / `pytest tests/` (rootdir = repo root
# via pytest.ini's testpaths). Canonical import root is `helpers.*` — do NOT
# re-add a helpers/ insert (legacy bare-import shim, removed 2026-10-14).
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from helpers.misc.database_integrity_check import DatabaseIntegrityChecker  # noqa: E402
from helpers.validators.verify_notes import NotesVerifier  # noqa: E402
from helpers.maintenance.migrate_to_graph_edges import ENTITIES_DDL  # noqa: E402
from tests.duckdb_cap import install as install_duckdb_cap  # noqa: E402

# Default DuckDB memory cap for every TEST-SIDE `duckdb.connect` (the test
# tree's own ~230 sites, capped once per process instead of edited one by
# one). Installed at import so each xdist worker has it before any test module
# loads; rationale and design in tests/duckdb_cap.py.
install_duckdb_cap()


# --------------------------------------------------------------------------- #
# Onager availability gate (originally the duckdb 2.0 park — completed.md #427;
# distribution landed 2026-11-20, vendored build retired). Probe once per
# session and skip the extension-native modules when onager is not installed
# locally (``INSTALL onager FROM community;``). The fallback lanes serve every
# consumer surface, so only extension-native suites stay gated; ONAGER_GATE=off
# re-enables the rest to prove the fallbacks answer.
# --------------------------------------------------------------------------- #
def _onager_available() -> bool:
    try:
        import duckdb

        from helpers.graph.onager import _load_onager, connect_kwargs

        con = duckdb.connect(":memory:", **connect_kwargs())
        try:
            # Same resolution the engine uses: signed distribution LOAD
            # (vendored build retired 2026-11-20).
            _load_onager(con)
            return True
        finally:
            con.close()
    except Exception:
        return False


ONAGER_OK = _onager_available()

# Whole modules whose suite is onager-native (skip in full when the
# extension is missing — every test in them exercises the extension).
# Fallback-validated modules (onager fallbacks via helpers/graph/
# graph_fallbacks.py serve the same signatures; fallbacks are the default
# engine now — see helpers/graph/graph_fallbacks.py and completed.md #427):
# tests/test_onager_capabilities.py (58 fail without the extension) and
# tests/test_centrality_projection.py (fixture-level direct onager use)
# stay; the rest were proven green on the fallbacks under ONAGER_GATE=off.
ONAGER_MODULES = frozenset(
    {
        "tests/test_onager_capabilities.py",
        "tests/test_centrality_projection.py",
    }
)

# --------------------------------------------------------------------------- #
# Markdown note templates (values chosen to match what each validator checks) #
# --------------------------------------------------------------------------- #
GOOD_COMPANY = """\
---
title: Good Bank
type: company
tags:
- entity_type/company
- sector/banking
created: '2025-01-01'
last_modified: '2025-01-02'
normalized_name: Good_Bank
sector: banking
permalink: /companies/banking/good-bank
---
# Good Bank

A large private-sector bank with a nationwide retail and corporate franchise.
Strong deposit franchise and digital banking leadership.
"""

# Missing the required 'type' field -> check_yaml_structure flags it.
MISSING_TYPE_COMPANY = """\
---
title: No Type Co
tags:
- entity_type/company
permalink: /companies/x/no-type
---
# No Type Co

Some real content line one.
Some real content line two.
"""

# Has a heading but <2 meaningful (non-placeholder) lines -> content_minimal.
THIN_CONTENT_COMPANY = """\
---
title: Thin Co
type: company
permalink: /companies/x/thin
---
# Thin Co

N/A
"""

# 2 meaningful lines but NO heading anywhere -> content_missing_structure.
NO_HEADING_COMPANY = """\
---
title: No Heading Co
type: company
permalink: /companies/x/no-heading
---

This is a meaningful content line one.
This is a meaningful content line two.
"""

# Sector that violates the /sectors/ permalink rule.
BAD_SECTOR_PERMALINK = """\
---
title: Bad Permalink Sector
type: sector
tags:
- entity_type/sector
created: '2025-01-01'
last_modified: '2025-01-02'
normalized_name: Bad_Permalink_Sector
permalink: /companies/wrong
---
# Bad Permalink Sector

Description of this sector line one.
Description of this sector line two.
"""

# A compliant sector note (allowed fields only, dates quoted, title unquoted).
GOOD_SECTOR = """\
---
title: Banking
type: sector
tags:
- entity_type/sector
created: '2025-01-01'
last_modified: '2025-01-02'
normalized_name: Banking
permalink: /sectors/banking
---
# Banking

Sector overview line one.
Sector overview line two.
"""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def fake_vault(tmp_path) -> Path:
    """A synthetic findata/ vault tree under tmp_path with good + broken notes."""
    companies = tmp_path / "findata" / "Companies" / "Banking"
    sectors = tmp_path / "findata" / "Sectors"

    _write(companies / "Good_Bank.md", GOOD_COMPANY)
    _write(companies / "Missing_Type.md", MISSING_TYPE_COMPANY)
    _write(companies / "Thin_Content.md", THIN_CONTENT_COMPANY)
    _write(companies / "No_Heading.md", NO_HEADING_COMPANY)
    _write(sectors / "Bad_Permalink_Sector.md", BAD_SECTOR_PERMALINK)
    _write(sectors / "Banking.md", GOOD_SECTOR)
    return tmp_path


@pytest.fixture
def notes_verifier(fake_vault) -> NotesVerifier:
    return NotesVerifier(project_root=fake_vault)


def _create_schema(conn: sqlite3.Connection) -> None:
    # entities: canonical DDL from the migration module (Bundle E1) — the
    # name-suffix CHECK and all 10 production columns live in one place.
    conn.execute(ENTITIES_DDL)
    conn.executescript(
        """
        CREATE TABLE relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            UNIQUE(source, target, relation_type),
            -- FKs declared to match production; tests that intentionally
            -- create inconsistent rows do so with PRAGMA foreign_keys = OFF
            -- (the SQLite default), so the inserts succeed.
            FOREIGN KEY (source) REFERENCES entities(name)
                ON DELETE CASCADE ON UPDATE CASCADE,
            FOREIGN KEY (target) REFERENCES entities(name)
                ON DELETE CASCADE ON UPDATE CASCADE
        );
        CREATE TABLE entity_tags (
            entity_name TEXT NOT NULL,
            tag         TEXT NOT NULL,
            PRIMARY KEY (entity_name, tag),
            FOREIGN KEY (entity_name) REFERENCES entities(name)
                ON DELETE CASCADE ON UPDATE CASCADE
        );
        -- part_of/has_company retirement (2026-10-19): the canonical sector
        -- membership store the relations checks now validate.
        CREATE TABLE hyper_edges (  -- noqa: E501
            id INTEGER PRIMARY KEY,
            edge_type TEXT NOT NULL,
            label TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            valid_from DATE, valid_to DATE,
            source_ref TEXT NOT NULL,
            properties TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME,
            UNIQUE(edge_type, label)
        );
        CREATE TABLE hyper_incidences (
            edge_id INTEGER NOT NULL,
            entity_name TEXT NOT NULL,
            weight REAL, direction TEXT, role TEXT,
            valid_from DATE, valid_to DATE,
            PRIMARY KEY (edge_id, entity_name)
        );
        """
    )


@pytest.fixture
def integrity_db(fake_vault):
    """
    A seeded DB whose file_path values point into fake_vault, with intentional
    defects: a missing (nonexistent) file, an empty path, and a bad filename.
    """
    db_path = fake_vault / "test.db"
    conn = sqlite3.connect(db_path)
    _create_schema(conn)
    conn.executemany(
        "INSERT INTO entities (name, entity_type, file_path, normalized_name) VALUES (?, ?, ?, ?)",
        [
            # Valid company: file exists on disk under the vault.
            (
                "Good Bank",
                "company",
                "findata/Companies/Banking/Good_Bank.md",
                "Good_Bank",
            ),
            # Defect 1: file_path points at a file that does not exist.
            (
                "Ghost Co",
                "company",
                "findata/Companies/Banking/Does_Not_Exist.md",
                "Does_Not_Exist",
            ),
            # Defect 2: empty file_path.
            ("No Path Co", "company", "", "No_Path"),
            # Defect 3: invalid filename format (hyphen) — file created below so
            # the only failing check is filename format, not file-not-found.
            (
                "Bad Name Co",
                "company",
                "findata/Companies/Banking/Bad-Name.md",
                "Bad-Name",
            ),
            # Valid sector.
            ("Banking", "sector", "findata/Sectors/Banking.md", "Banking"),
        ],
    )
    # A clean sector membership (canonical incidence store, 2026-10-19).
    conn.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref) "
        "VALUES (1, 'sector', 'Banking', 'seed')"
    )
    conn.execute("INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (1, 'Good Bank')")
    conn.commit()
    conn.close()

    # Materialise the bad-filename file so its sole defect is the format.
    _write(fake_vault / "findata" / "Companies" / "Banking" / "Bad-Name.md", GOOD_COMPANY)

    checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(fake_vault))
    yield db_path, checker
    checker.close()  # release the memoized connection


# --------------------------------------------------------------------------- #
# Shared graph-API unit-test infrastructure                                   #
# --------------------------------------------------------------------------- #
# Promoted from tests/test_api_graph.py during the file split so every split
# file (test_api_graph_unit/metrics/bundles) shares one schema + seed +
# client fixture. `app` is imported lazily inside the context manager so
# collecting non-graph tests doesn't trigger Flask app startup (load_dotenv
# etc.); the repo root is already on sys.path via REPO_ROOT above.

_UNIT_SCHEMA = """
CREATE TABLE entities (
    name TEXT PRIMARY KEY,
    entity_type TEXT,
    file_path TEXT,
    sector_classification TEXT,
    ticker TEXT,
    last_updated DATETIME
);
CREATE TABLE entity_tags (
    entity_name TEXT NOT NULL,
    tag         TEXT NOT NULL,
    PRIMARY KEY (entity_name, tag)
);
CREATE TABLE graph_edges (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    target      TEXT NOT NULL,
    edge_type   TEXT NOT NULL,
    weight      REAL NOT NULL DEFAULT 1.0,
    properties  TEXT NOT NULL DEFAULT '{}',
    valid_from  DATE,
    valid_to    DATE,
    source_ref  TEXT NOT NULL,
    symmetric   INTEGER NOT NULL DEFAULT 0,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, target, edge_type),
    CHECK (source != target)
);
CREATE TABLE graph_analytics (
    entity_name TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       TEXT NOT NULL,
    computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (metric, entity_name)
);
CREATE TABLE hyper_edges (
    id INTEGER PRIMARY KEY,
    edge_type TEXT,
    label TEXT,
    weight REAL,
    valid_from TEXT,
    valid_to TEXT,
    source_ref TEXT
);
CREATE TABLE hyper_incidences (
    edge_id INTEGER,
    entity_name TEXT,
    weight REAL,
    direction TEXT,
    role TEXT,
    valid_from TEXT,
    valid_to TEXT
);
"""

# (name, type, file_path, sector_classification, ticker)
_UNIT_ENTITIES = [
    (
        "HDFC Bank",
        "company",
        "findata/Companies/Banking/Hdfc_Bank.md",
        "Banking",
        "HDFCBANK",
    ),
    (
        "ICICI Bank",
        "company",
        "findata/Companies/Banking/ICICI_Bank.md",
        "Banking",
        "ICICIBANK",
    ),
    (
        "Infosys",
        "company",
        "findata/Companies/Technology/Infosys.md",
        "Technology",
        "INFY",
    ),
    ("Banking", "sector", "findata/Sectors/Banking.md", None, None),
    ("Technology", "sector", "findata/Sectors/Technology.md", None, None),
    ("No Ticker Co", "company", "findata/Companies/X/No_Ticker.md", "Technology", None),
]

# market_cap/* tags for the unit entities (the source of truth post-C2).
_UNIT_TAGS = [
    ("HDFC Bank", "market_cap/large_cap"),
    ("ICICI Bank", "market_cap/large_cap"),
    ("Infosys", "market_cap/large_cap"),
    ("No Ticker Co", "market_cap/small_cap"),
]

# (source, target, edge_type, source_ref)
#
# NB: no part_of/has_company rows — sector membership is CANONICAL in the
# incidence store since the 2026-10-19 retirement, and the pair is projected
# on read by helpers/graph/query.py (see _UNIT_MEMBERSHIP below). Seeding the
# dyads here would both duplicate the projection and resurrect a retired type.
_UNIT_EDGES = [
    ("HDFC Bank", "ICICI Bank", "competes_with", "seed"),
    ("ICICI Bank", "Infosys", "subsidiary_of", "seed"),
]

# (sector, member) — the canonical sector-membership store for the unit seed.
_UNIT_MEMBERSHIP = [
    ("Banking", "HDFC Bank"),
    ("Banking", "ICICI Bank"),
    ("Technology", "Infosys"),
    ("Technology", "No Ticker Co"),
]

# The pair as READERS see it: query.py projects both directions out of the
# store, so the API/property-graph surface reports these tuples even though
# no graph_edges row carries them (symmetric by construction — the retired
# dyad pair could be asymmetric, a single incidence cannot).
_UNIT_PROJECTED = [(member, sector, "part_of", "seed") for sector, member in _UNIT_MEMBERSHIP] + [
    (sector, member, "has_company", "seed") for sector, member in _UNIT_MEMBERSHIP
]

# What a reader-facing assertion should count: stored dyads + the projection.
_UNIT_ALL_EDGES = _UNIT_EDGES + _UNIT_PROJECTED


def _generation_redirect(qmod):
    """Build (bindings, real_fn, fixture_fn) for the unit fixture's
    generation-lookup redirect (hermeticity_unit_fixture_duckdb_redirect
    S1, 2026-12-01).

    _current_generation_for_cache() called WITHOUT a con walks
    (DB_PATH, <cache>.db) and opens the first one that exists through
    helpers.core.db.connect -> research_store_connect. The 0-byte
    memory/research.db exists, and the funnel resolves it onto its
    write-capable memory/research.duckdb sibling — a path the connect
    mock never sees (it wraps query.connect, not db.connect). That is
    the hermeticity-watch tier-A FIRE behind
    test_api_availability_budgets[/api/graph/stats] (advisory 4983: six
    write-touches, two per request — graph_metrics + onager's
    _onager_cache_key).

    The fixture function: with a con, the real lookup reads the
    fixture's own db_meta (the hermetic path the production docstring
    documents); without one there is no fixture store to key on, so the
    generation is unknown (None) — the autouse _clear_graph_query_cache
    makes None-keyed entries sound. algorithms.py binds the name at
    import time, so every module holding the real function is
    redirected via bindings, not just query.
    """
    real = qmod._current_generation_for_cache

    def fixture_generation(duckdb_path=None, *, con=None):
        if con is not None:
            return real(con=con)
        return None

    bindings = [
        (mod, getattr(mod, "_current_generation_for_cache"))
        for mod in list(sys.modules.values())
        if getattr(mod, "_current_generation_for_cache", None) is real
    ]
    return bindings, real, fixture_generation


def _restore_unit_graph_fixture(
    *,
    app_module,
    qmod,
    saved_get_db_connection,
    real_connect,
    real_rebuild,
    real_fresh_rebuild,
    generation_bindings,
    real_generation,
    open_conns,
):
    """Undo every patch installed by ``seeded_graph_sqlite_db``.

    Order matters: restore the query layer first, then the generation
    bindings, then the app connection hook, and finally close the sqlite
    connections opened during the test.
    """
    qmod.connect = real_connect  # ty: ignore[invalid-assignment]
    qmod.rebuild = real_rebuild  # ty: ignore[invalid-assignment]
    qmod.fresh_rebuild = real_fresh_rebuild  # ty: ignore[invalid-assignment]
    for mod, _binding in generation_bindings:
        mod._current_generation_for_cache = real_generation  # ty: ignore[invalid-assignment]
    app_module.get_db_connection = saved_get_db_connection  # ty: ignore[invalid-assignment]
    try:
        app_module._reset_graph_connection()
    except Exception:  # noqa: S110  # defensive
        pass
    for conn in open_conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass


@contextmanager
def seeded_graph_sqlite_db(tmp_path):
    """Build a tiny SQLite DB with the schema + seed data above.

    Yields a Flask test_client with app.get_db_connection monkey-patched to
    return a fresh sqlite3.connect() against the temp file. The connection
    uses sqlite3.Row factory to match production (helpers.core.db.connect
    sets row_factory=sqlite3.Row); without this, route code that does
    row["name"] would break under the test fixture.
    """
    import app as A  # lazy: avoid Flask-app startup at collection time

    db_path = tmp_path / "unit_graph.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_UNIT_SCHEMA)
    conn.executemany(
        "INSERT INTO entities "
        "(name, entity_type, file_path, sector_classification, ticker) "
        "VALUES (?,?,?,?,?)",
        _UNIT_ENTITIES,
    )
    conn.executemany(
        "INSERT INTO entity_tags (entity_name, tag) VALUES (?,?)",
        _UNIT_TAGS,
    )
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
        _UNIT_EDGES,
    )
    # Hypergraph star store (S2c unit seed): two sector hyperedges.
    conn.executemany(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?,?,?,?)",
        [(1, "sector", "Banking", "seed"), (2, "sector", "Technology", "seed")],
    )
    conn.executemany(
        "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
        [(1, "HDFC Bank"), (1, "ICICI Bank"), (2, "Infosys"), (2, "No Ticker Co")],
    )
    conn.commit()
    conn.close()

    _open_conns: list[sqlite3.Connection] = []

    def _open():
        c = sqlite3.connect(str(db_path))
        c.row_factory = sqlite3.Row
        _open_conns.append(c)
        return c

    # Hermetic DuckDB graph layer: routes that need DuckDB/Onager (e.g. the
    # /api/graph/stats structure block, Phase 2 of the graph_algos proposal)
    # must read THIS temp DB, not the production research.db. We patch the
    # underlying helpers.graph.query.connect (NOT app.get_graph_connection)
    # so the app's real connection machinery — lazy init, cached-error TTL,
    # locking — keeps running and its guard tests keep exercising real
    # semantics. query.connect() already isolates the .duckdb cache file as
    # a sibling of a non-production db_path.
    import helpers.graph.query as _q

    _real_q_connect = _q.connect
    _real_q_rebuild = _q.rebuild
    _real_q_fresh_rebuild = _q.fresh_rebuild

    # Hermetic generation lookup (hermeticity_unit_fixture_duckdb_redirect
    # S1, 2026-12-01) — the what/why lives on _generation_redirect(); here
    # just the wiring (kept inline count low: C901 lint-audit).
    _generation_bindings, _real_q_generation, _fixture_generation = _generation_redirect(_q)

    def _mock_q_connect(*args, **kwargs):
        kwargs.pop("db_path", None)
        return _real_q_connect(db_path, *args, **kwargs)

    def _mock_rebuild(_db_path=db_path, *, fresh=False):
        # Hermetic rebuild: /api/graph/refresh must never touch the
        # PRODUCTION memory/graph.duckdb under this fixture. Since
        # rebuild() swaps a pid-tagged temp onto the resolved production
        # path (2026-08-26 deadlock fix), routing it through the mocked
        # connect alone is NOT enough — patch rebuild itself to rebuild
        # the FIXTURE duckdb in place (pre-swap behaviour).
        _q.clear_graph_cache()
        c = _real_q_connect(db_path, rebuild=True, fresh=fresh)
        c.close()

    saved = A.get_db_connection
    A.get_db_connection = _open  # ty: ignore[invalid-assignment]
    # Drop any graph connection cached by an earlier test (module global):
    # it would point at a different temp DB (or production).
    try:
        A._reset_graph_connection()
    except Exception:  # noqa: S110  # defensive
        pass
    _q.connect = _mock_q_connect  # ty: ignore[invalid-assignment]
    _q.rebuild = _mock_rebuild  # ty: ignore[invalid-assignment]
    _q.fresh_rebuild = _mock_rebuild  # ty: ignore[invalid-assignment]
    for mod, _binding in _generation_bindings:
        mod._current_generation_for_cache = _fixture_generation  # ty: ignore[invalid-assignment]
    try:
        yield A.app.test_client()
    finally:
        _restore_unit_graph_fixture(
            app_module=A,
            qmod=_q,
            saved_get_db_connection=saved,
            real_connect=_real_q_connect,
            real_rebuild=_real_q_rebuild,
            real_fresh_rebuild=_real_q_fresh_rebuild,
            generation_bindings=_generation_bindings,
            real_generation=_real_q_generation,
            open_conns=_open_conns,
        )


@pytest.fixture(autouse=True)
def _no_local_embedder():
    """Pin the local bge embedder OFF for every unit test (local_embeddings,
    2026-08-20): the suite must behave identically on machines with and
    without the models/ GGUF artifact + llama-cpp backend. Everything then
    takes the deterministic 64-dim pseudo path. Tests that exercise the real
    or faked local path opt in explicitly (test_local_embedder.py re-enables
    it; consumer tests monkeypatch available/embed_* behind the same
    interface).

    Deliberately NOT using monkeypatch: an autouse fixture that requests
    monkeypatch instantiates it BEFORE fixtures like unit_client, so at
    teardown unit_client's restore (helpers.graph.query.connect) runs first
    and monkeypatch's snapshot-restore then RE-APPLIES the mock — the leak
    behind the test_integration_graph_rebuild failures (found 2026-08-21).
    A plain save/restore in this fixture keeps the ordering untouched.

    Extended 2026-10-10 (gate wall-time regression): the gemma/granite
    sidecar probes are pinned the same way. The gemma-era rebuilders
    (rebuild_note/script_search resolve_embedder) probe
    gemma_embedder.available() BEFORE any local-embedder fallback, so with
    `make embgemma-server`/`granite-server` left running, hermetic tests
    silently re-embedded their fixtures through REAL llama-server
    inference — qa pytest leg 247s (2026-10-08, servers down) -> 453-703s
    (2026-10-09, servers up; one maint-chain test alone 476s in-suite vs
    133s standalone). Same plain save/restore style; explicit opt-outs
    (TestLiveSidecar) restore the real probe for their own tests."""
    from helpers.core import gemma_embedder, local_embedder

    orig = local_embedder.available
    orig_gemma = gemma_embedder.available
    orig_sidecar = local_embedder._sidecar_healthy

    def _unavailable(*_args: object, **_kwargs: object) -> bool:
        return False

    local_embedder.available = _unavailable  # ty: ignore[invalid-assignment]
    gemma_embedder.available = _unavailable  # ty: ignore[invalid-assignment]
    local_embedder._sidecar_healthy = _unavailable  # ty: ignore[invalid-assignment]
    yield
    local_embedder.available = orig
    gemma_embedder.available = orig_gemma
    local_embedder._sidecar_healthy = orig_sidecar


@pytest.fixture(autouse=True)
def _embed_store_to_tmp(tmp_path):
    """Redirect the consolidated embed store (vec_search.EMBED_DB_PATH) into
    the per-test tmp dir (embed_store_consolidation, 2026-08; S0 moved
    the store to DuckDB). Without this, ANY file-backed connection
    resolving the cache — rebuilders' tmp index DBs included — would
    open/create the live memory/embed_store.duckdb during pytest. Same
    plain save/restore style as _no_local_embedder: an autouse
    monkeypatch would instantiate before unit_client and re-apply after
    its restore (the leak ordering documented there). The :memory:-main
    branch in _resolve_cache_conn bypasses this path entirely; a dedicated
    test pins that."""
    from helpers.core import vec_search

    orig = vec_search.EMBED_DB_PATH
    orig_vec_index = vec_search.VEC_INDEX_DB_PATH
    # Deliberately NO mkdir here: vec_search self-creates parents on first
    # real use, and tests that assert EXACT tmp_path contents (e.g.
    # test_exchange_search filename sanitisation) would see the stray
    # memory/ dir as pollution.
    vec_search.EMBED_DB_PATH = tmp_path / "memory" / "embed_store.duckdb"
    # Pure-DuckDB arc S2: the note_search_vec mirror moved out of the embed
    # store into its own DuckDB sidecar -- redirect it per-test too, or any
    # KNN-path test would create the live memory/note_vectors.duckdb.
    vec_search.VEC_INDEX_DB_PATH = tmp_path / "memory" / "note_vectors.duckdb"
    yield
    vec_search.EMBED_DB_PATH = orig
    vec_search.VEC_INDEX_DB_PATH = orig_vec_index


@pytest.fixture(autouse=True)
def _embed_matrix_to_tmp(tmp_path):
    """Redirect the aligned f32 matrix (embed_matrix._MATRIX_PATH/_META_PATH)
    into the per-test tmp dir — same class as _embed_store_to_tmp above.

    rebuild_note_search._refresh_embed_matrix constructs EmbedMatrixStore()
    with the DEFAULT paths, so any in-process rebuild against a seeded DB
    (test_rebuild_note_search rebuilds, the maint-chain _shim_note_search)
    would clobber the real derived memory/embed_matrix.* — a 13×64
    pseudo-embedder stub landed there during qa 2026-09-04 (refresh()
    falls to a full build() on id mismatch, so a stub REPLACES a real
    matrix). Plain save/restore, not monkeypatch, for the same leak-
    ordering reason; EmbedMatrixStore's default_factory resolves the
    module globals at construction, so the assignment covers every
    store instantiated during the test."""
    from helpers.core import embed_matrix as emm

    orig = (emm._MATRIX_PATH, emm._META_PATH)
    emm._MATRIX_PATH = tmp_path / "memory" / "embed_matrix.f32"
    emm._META_PATH = tmp_path / "memory" / "embed_matrix.json"
    yield
    emm._MATRIX_PATH, emm._META_PATH = orig


@pytest.fixture(autouse=True)
def _corpus_db_to_tmp(tmp_path):
    """Redirect the S1b corpus cache (corpus._CACHE_DB/CORPUS_DB) into the
    per-test tmp dir — same class as _embed_store_to_tmp above. Since
    2026-09-04 db_maint and snapshot_db back the corpus cache up by
    default (private note bodies — its only copy lives in db-backup);
    their call-time imports honor this redirect, keeping backup tests
    hermetic instead of compressing the real ~30 MB cache per test."""
    from helpers.core import corpus as corpus_mod

    orig = (corpus_mod._CACHE_DB, corpus_mod.CORPUS_DB)
    corpus_mod._CACHE_DB = tmp_path / "memory" / "corpus.duckdb"
    corpus_mod.CORPUS_DB = corpus_mod._CACHE_DB
    yield
    corpus_mod._CACHE_DB, corpus_mod.CORPUS_DB = orig


#: Non-existent source for the note-embed probe redirect. The probe's
#: candidate loop is ``(db_path,)`` whenever db_path is not None, so
#: passing this skips the production ``DB_PATH`` fallback entirely.
_NOTE_PROBE_NO_SOURCE = Path("/nonexistent/note-embed-probe-redirect.db")


def _is_production_cache_path(qmod, duckdb_path) -> bool:
    """True when *duckdb_path* lives beside a production store.

    Reads the LIVE module globals: under xdist ``pytest_configure``
    rebinds ``qmod.DUCKDB_PATH`` to the shared worker cache (still under
    ``memory/``), so import-time constants would go stale.
    """
    parent = Path(duckdb_path).resolve().parent
    return parent in {
        Path(qmod.DUCKDB_PATH).resolve().parent,
        Path(qmod.DB_PATH).resolve().parent,
    }


@pytest.fixture(autouse=True)
def _note_embed_probe_to_fixture():
    """Hermeticity: a temp cache's note-embed probe must never read the
    production store when ``db_path`` is omitted
    (hermeticity_unit_fixture_duckdb_redirect S2, 2026-12-03).

    ``_probe_note_embed_state(duckdb_path, None)`` walks
    ``(duckdb_path.with_suffix('.db'), DB_PATH)`` and returns the first
    readable candidate's (dims, model). A temp cache whose colocated
    source is absent therefore falls through to the LIVE research store:
    the warm check compares a fixture's ``_build_meta`` stamps against
    production dims/model, so the same temp cache can read warm or cold
    depending on what the live store happens to hold (qa 5023's cluster
    flapped this way under parallel load). ``_is_warm``'s sibling test
    (``test_stray_sibling_db_does_not_poison_warm_check``) documents the
    same candidate-order hazard for the generation check.

    The redirect mirrors the probe's own first guess: pass the colocated
    ``.db`` when it exists, else a guaranteed-absent path. Production
    caches (under ``memory/``) keep the real call, so legacy direct
    callers see byte-identical behavior. Plain save/restore, not
    monkeypatch, for the fixture-ordering reason documented on
    ``_no_local_embedder``.
    """
    import functools

    from helpers.graph import query as _gq

    real = _gq._probe_note_embed_state

    @functools.wraps(real)
    def fixture_probe(duckdb_path, db_path=None):
        if db_path is None and not _is_production_cache_path(_gq, duckdb_path):
            colocated = Path(duckdb_path).with_suffix(".db")
            db_path = colocated if colocated.exists() else _NOTE_PROBE_NO_SOURCE
        return real(duckdb_path, db_path)

    _gq._probe_note_embed_state = fixture_probe
    yield
    _gq._probe_note_embed_state = real


@pytest.fixture(autouse=True)
def _clear_graph_query_cache():
    """Isolation: the process-global query result cache must not leak
    between tests.

    ``_with_generation_cache`` keys results on the SQLite ``db_meta``
    generation, but tests pin temp source DBs via ``query.connect(
    db_path=...)`` whose generation can EQUAL the live DB's (seeded
    copies). A result computed against a temp DB would then be served to
    a later test running against the live one (observed live:
    ``sector_members("Banking")`` returning a temp 2-row list while
    ``sector_members_with_market_cap`` returned the real 51). Clearing
    before every test is cheap and removes the whole class."""
    try:
        from helpers.graph import query as _gq

        _gq._query_cache_clear()
    except Exception:  # noqa: S110  # defensive: cache is best-effort
        pass
    yield


@pytest.fixture
def unit_client(tmp_path):
    """Flask test_client backed by a seeded SQLite graph DB (unit-isolated)."""
    with seeded_graph_sqlite_db(tmp_path) as c:
        yield c


@pytest.fixture
def bare_client():
    """Bare Flask test_client (no DB patching — for endpoints that never
    touch the research DB)."""
    import app as A  # lazy: avoid Flask-app startup at collection time

    with A.app.test_client() as c:
        yield c


# --------------------------------------------------------------------------- #
# xdist: per-worker graph cache (gate_xdist_phase2 Slice A, 2026-08-31)        #
# --------------------------------------------------------------------------- #
# query.connect() resolves the default cache path from the module global
# DUCKDB_PATH at call time. Under pytest-xdist each worker is a separate
# PROCESS, and a process holding an open RW connection excludes every other
# process's open — the live suite's module-scoped fixtures held the real
# memory/graph.duckdb for a module lifetime, so `pytest -m live -n 4`
# collided 67-72 times at setup ("Could not set lock on file ...graph.duckdb:
# Conflicting lock is held"). Redirecting the default to
# memory/graph.xdist-<worker>-<pid>.duckdb gives every worker its own cache
# built from the same research.db: N workers, N files, zero cross-process
# locks. The PID is part of the key because the advisory gate runs TWO
# concurrent pytest invocations (live-invariants AND integration), each
# numbering its workers gw0..gw3 — worker index alone would put both
# invocations' gw0 on the same file (measured 2026-08-31: 4/5 advisory
# runs FAILed before the PID was added). Tests that must exercise the REAL
# default path use the `real_graph_cache` marker; worker files (+
# .wal/.build.lock/rebuild temporaries) are removed at session finish.


_TEST_METADATA_SCHEMA = "test-metadata.v1"
_test_metadata_enabled = False
_test_metadata_items: dict[str, dict] = {}
_test_metadata_reports: dict[str, dict[str, dict]] = {}


def pytest_addoption(parser):
    group = parser.getgroup("findata-test-metadata")
    group.addoption("--test-metadata-manifest", action="store", default=None)


def _test_metadata_target(config):
    raw = config.getoption("--test-metadata-manifest")
    if not raw:
        return None
    target = Path(raw)
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker:
        target = target.with_name(f"{target.stem}.{worker}{target.suffix}")
    return target


def pytest_collection_modifyitems(config, items):
    global _test_metadata_enabled
    # Onager gate first (duckdb 2.0 park — completed.md #427): when the
    # extension has no distribution, skip the onager-native modules and
    # `onager`-marked tests before anything else looks at them. The
    # fallback lanes (helpers/graph/graph_fallbacks.py) serve every
    # consumer surface, so only extension-native suites stay gated;
    # ONAGER_GATE=off re-enables the rest to prove the fallbacks answer.
    if not ONAGER_OK and os.environ.get("ONAGER_GATE", "").lower() not in {
        "off",
        "0",
        "false",
    }:
        repo_prefix = str(REPO_ROOT) + "/"
        for item in items:
            fspath = str(item.fspath)
            rel = fspath[len(repo_prefix) :] if fspath.startswith(repo_prefix) else fspath
            if rel in ONAGER_MODULES or item.get_closest_marker("onager"):
                item.add_marker(
                    pytest.mark.skip(
                        reason="onager signed distribution not installed (INSTALL onager FROM community;)"
                    )
                )
    target = _test_metadata_target(config)
    if target is None:
        return
    _test_metadata_enabled = True
    _test_metadata_items.clear()
    _test_metadata_reports.clear()
    for item in items:
        source = Path(str(item.path))
        try:
            source = source.resolve().relative_to(REPO_ROOT)
        except ValueError:
            source = source.resolve()
        _test_metadata_items[item.nodeid] = {
            "node_id": item.nodeid,
            "file": str(source),
            "file_line": item.location[1] + 1,
            "markers": sorted({marker.name for marker in item.iter_markers()}),
        }


def pytest_runtest_logreport(report):
    if not _test_metadata_enabled:
        return
    phases = _test_metadata_reports.setdefault(report.nodeid, {})
    phases[report.when] = {
        "seconds": float(report.duration),
        "outcome": report.outcome,
    }


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """Hermeticity-watch attribution: live-store touches during this
    test's setup/call/teardown carry its node id. live-marked tests are
    exempt — live-invariants legitimately touches the live stores."""
    from tests import hermeticity_watch

    live = item.get_closest_marker("live") is not None
    hermeticity_watch.current_node(None if live else item.nodeid)
    yield
    hermeticity_watch.current_node(None)


def _write_test_metadata(session):
    target = _test_metadata_target(session.config)
    if target is None:
        return
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    tests = []
    for node_id, item in _test_metadata_items.items():
        phases = _test_metadata_reports.get(node_id, {})
        if worker and not phases:
            continue
        tests.append(
            {
                **item,
                "phases": phases,
                "worker": worker,
            }
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"schema": _TEST_METADATA_SCHEMA, "worker": worker, "tests": tests},
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def pytest_configure(config):
    # graph_rebuild_fast_path S2: tests keep the inline-rebuild posture
    # (the suite rebuilds stale caches freely); production CLIs fail
    # fast instead. Individual tests opt into the fail-fast arm with
    # monkeypatch.delenv.
    os.environ.setdefault("GRAPH_STALE_REBUILD", "inline")
    # Hermeticity watch (qa gate regression sweep, 2026-11-08): record
    # live-store touches per test; the advisory leg reports them. The
    # CONTROLLER wipes stale recordings first so the leg only ever reads
    # this run's workers.
    from tests import hermeticity_watch

    hermeticity_watch.install()
    if os.environ.get("PYTEST_XDIST_WORKER") is None:
        try:
            if hermeticity_watch.REPORT_DIR.is_dir():
                for old in hermeticity_watch.REPORT_DIR.glob("*.json"):
                    old.unlink()
        except Exception:  # noqa: S110 — hygiene must never fail a run
            pass
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker:
        from helpers.graph import query as gq

        # S2: ONE shared cache instead of N per-worker copies (~164 MB ->
        # ~41 MB transient peak on 4 workers; measured 2026-09-29: the
        # shared shape also OPENS faster — 3.2 s vs 5.5 s wall — because
        # four parallel 40 MB materialisations contend). The first cold
        # worker builds under the existing <cache>.build.lock flock;
        # waiters re-check warmth under the lock and attach read-only.
        gq._REAL_DUCKDB_PATH = gq.DUCKDB_PATH
        gq.DUCKDB_PATH = gq.DUCKDB_PATH.with_name(
            f"{gq.DUCKDB_PATH.stem}.xdist-shared{gq.DUCKDB_PATH.suffix}"
        )
        gq.connect = _make_shared_cache_connect(gq)
        return
    # Controller / plain run: this invocation's workers do not exist
    # yet, so any graph.xdist-* on disk is an orphan (killed leg) or a
    # CONCURRENT invocation's live cache — the sweep's PID guard keeps
    # the latter (xdist_shared_graph_cache S1). Best-effort, observable.
    try:
        from helpers.graph import query as gq
        from tests._tmp_hygiene import sweep_stale_xdist_caches

        removed = sweep_stale_xdist_caches(gq.DUCKDB_PATH.parent)
        if removed:
            names = ", ".join(p.name for p in removed)
            print(f"[xdist-cache] reclaimed {len(removed)} stale file(s): {names}")
    except Exception:  # noqa: S110  # hygiene must never fail a run
        pass


def _make_shared_cache_connect(gq):
    """S2/S3: force every default-path ``connect()`` in an xdist worker
    onto the READ-ONLY shared-cache open, retried across the transient
    lock ladder.

    An RW holder excludes every other opener (the DuckDB matrix), so a
    worker holding the shared file read-write for a module lifetime
    would wedge the whole suite — the original per-worker-cache failure
    mode, reborn on one file. Read-only openers coexist across
    processes, which is the entire point of sharing. The retry (S3,
    helpers/misc/duckdb_lock.py — one helper, no second ladder) covers
    the residual window: a warm outer check racing a rebuilder's RW
    hold resolves in under a second and must not kill a worker.

    Scope is deliberately narrow: only calls that resolve to the
    PRODUCTION db_path with NO explicit duckdb_path. Anything pointing
    at an explicit non-production path keeps full semantics — connect() already isolates
    those to a sibling ``<db>.duckdb`` — and ``real_graph_cache``-marked
    tests get the pristine production path + real connect via the
    autouse opt-out fixture.
    """
    import functools
    from pathlib import Path

    from helpers.misc.duckdb_lock import connect_with_lock_retry

    orig_connect = gq.connect

    @functools.wraps(orig_connect)
    def _shared_connect(*args, **kwargs):
        db_path = args[0] if args else kwargs.get("db_path", gq.DB_PATH)
        explicit_duckdb = "duckdb_path" in kwargs or len(args) > 1
        if explicit_duckdb or Path(db_path) != Path(gq.DB_PATH):
            return orig_connect(*args, **kwargs)
        kwargs.pop("read_only", None)  # the shared-cache invariant wins
        return connect_with_lock_retry(lambda: orig_connect(*args, read_only=True, **kwargs))

    gq._REAL_CONNECT = orig_connect
    return _shared_connect


@pytest.fixture(autouse=True)
def _real_graph_cache_optout(request):
    """`real_graph_cache`-marked tests use the production default path even
    under xdist (they assert real-cache semantics, not worker-copy ones)."""
    if os.environ.get("PYTEST_XDIST_WORKER") is None:
        yield
        return
    if request.node.get_closest_marker("real_graph_cache") is None:
        yield
        return
    from helpers.graph import query as gq

    redirected_path, redirected_connect = gq.DUCKDB_PATH, gq.connect
    gq.DUCKDB_PATH = gq._REAL_DUCKDB_PATH
    gq.connect = getattr(gq, "_REAL_CONNECT", redirected_connect)
    yield
    gq.DUCKDB_PATH = redirected_path
    gq.connect = redirected_connect


def pytest_unconfigure(config):
    """Keep-1 pytest run roots (tests/_tmp_hygiene.py): gate_query owns
    run history (junit + artifacts retained per run), so stale basetemp
    roots are pure ballast — tmpfs-capped /tmp in shells without TMPDIR,
    disk under /mnt/data/tmp where the operator set it (2026-09-28).
    Quiet-window + current-run guards keep concurrent live runs
    untouched. Best-effort by design.
    """
    try:
        factory = getattr(config, "_tmp_path_factory", None)
        base = getattr(factory, "_basetemp", None)
        if base is None:
            return
        from tests._tmp_hygiene import prune_old_pytest_roots

        prune_old_pytest_roots(base)
    except Exception:  # noqa: S110  # hygiene must never fail a run
        pass


def pytest_sessionfinish(session, exitstatus):
    from tests import hermeticity_watch

    hermeticity_watch.write_report(session.config)
    _write_test_metadata(session)
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return  # workers own no private cache under the shared-cache design
    # S2 bookkeeping: read-only opens never touch mtime, so the shared
    # cache's age is "last session finish", not "last build". Stamp it
    # here (controller only, xdist runs only) and the S1 sweep's age
    # rule reclaims only caches no xdist session has used for 24 h —
    # a daily-used cache is never rebuilt just for age.
    if getattr(session.config.option, "numprocesses", None):
        try:
            from helpers.graph import query as gq

            shared = gq.DUCKDB_PATH.with_name(
                f"{gq.DUCKDB_PATH.stem}.xdist-shared{gq.DUCKDB_PATH.suffix}"
            )
            if shared.exists():
                os.utime(shared)
        except Exception:  # noqa: S110  # hygiene must never fail a run
            pass
