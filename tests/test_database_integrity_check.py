"""Tests for helpers/misc/database_integrity_check.py — the untested methods.

Most of DatabaseIntegrityChecker is already covered by test_validators.py
(validate_file_path, check_integrity, check_relations, check_entity_tags,
check_orphan_companies, check_normalization — 25+ tests). This file fills
the three remaining gaps:

  - get_all_entities        — the basic SELECT wrapper
  - check_events            — D7 events-table integrity (unknown_type,
                              orphaned entity, bad properties JSON)
  - check_duplicate_tickers — semantic-uniqueness (two companies, one ticker)

These need an `events` table, which the shared `integrity_db` fixture's
schema does not create — so each test builds a small DB in tmp_path with
the production `events` DDL and seeds the specific defect under test.
"""

import inspect
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from helpers.core.db import connect  # noqa: E402
from helpers.misc.database_integrity_check import DatabaseIntegrityChecker  # noqa: E402
from helpers.maintenance.migrate_to_graph_edges import (  # noqa: E402
    COMPANY_METRICS_RULED_VIEW_DDL,
)

ENTITIES_DDL = (
    "CREATE TABLE entities ("
    "name TEXT PRIMARY KEY, entity_type TEXT, file_path TEXT, "
    "normalized_name TEXT, sector_classification TEXT, ticker TEXT)"
)
EVENTS_DDL = (
    "CREATE TABLE events ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "entity TEXT NOT NULL, "
    "event_type TEXT NOT NULL, "
    "event_date DATE, period TEXT, date_precision TEXT, "
    "magnitude TEXT, counterparty TEXT, source_quote TEXT, "
    "as_of_edition TEXT, source_ref TEXT NOT NULL, "
    "properties TEXT NOT NULL DEFAULT '{}', "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "CHECK (json_valid(properties)))"
)


@contextmanager
def _make_checker_db(tmp_path: Path):
    """Build a minimal DB with entities + events tables, yield (path, checker).

    The checker uses base_path=tmp_path so file_path validation resolves
    against the temp dir (not the real repo). Tests insert their own rows.
    Closes the checker's memoized connection on exit.
    """
    db_path = tmp_path / "check.db"
    conn = sqlite3.connect(db_path)
    conn.execute(ENTITIES_DDL)
    conn.execute(EVENTS_DDL)
    conn.commit()
    conn.close()
    checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
    try:
        yield db_path, checker
    finally:
        checker.close()


# --- E2: dangling agent ids --------------------------------------------------


def _seed_ghost_agent_store(tmp_path: Path, *, duck: bool):
    """Minimal fact store with one unregistered agent_id in graph_edges."""
    path = tmp_path / ("ghost.duckdb" if duck else "ghost.db")
    if duck:
        import duckdb

        con = duckdb.connect(str(path))
        con.execute("CREATE TABLE provenance_agents (agent_id VARCHAR PRIMARY KEY)")
        con.execute("INSERT INTO provenance_agents VALUES ('manual')")
        con.execute("CREATE TABLE graph_edges (id INTEGER, agent_id VARCHAR)")
        con.execute("INSERT INTO graph_edges VALUES (1, 'manual'), (2, 'ghost')")
    else:
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE provenance_agents (agent_id TEXT PRIMARY KEY)")
        con.execute("INSERT INTO provenance_agents VALUES ('manual')")
        con.execute("CREATE TABLE graph_edges (id INTEGER, agent_id TEXT)")
        con.execute("INSERT INTO graph_edges VALUES (1, 'manual'), (2, 'ghost')")
    con.commit()
    con.close()
    return path


@pytest.mark.parametrize("duck", [False, True], ids=["sqlite", "duckdb"])
def test_check_dangling_agent_ids_sees_seeded_ghost(tmp_path, duck):
    """E2: the real method used to see 0 — the unqualified inner reference
    resolved to provenance_agents' own column (a tautology)."""
    db = _seed_ghost_agent_store(tmp_path, duck=duck)
    checker = DatabaseIntegrityChecker(db_path=str(db), base_path=str(tmp_path))
    try:
        assert checker.check_dangling_agent_ids() == {
            "total": 1,
            "orphaned": 1,
            "errors": 1,
        }
    finally:
        checker.close()


# --- get_all_entities -------------------------------------------------------


class TestGetAllEntities:
    def test_returns_all_rows_as_dicts(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, file_path, normalized_name, "
                "sector_classification) VALUES (?,?,?,?,?)",
                [
                    (
                        "Zen Co",
                        "company",
                        "findata/Companies/X/Zen_Co.md",
                        "Zen_Co",
                        "X",
                    ),
                    ("X", "sector", "findata/Sectors/X.md", "X", None),
                ],
            )
            conn.commit()
            conn.close()

            entities = checker.get_all_entities()
            assert len(entities) == 2
            # each row is a dict keyed by column name
            names = {e["name"] for e in entities}
            assert names == {"Zen Co", "X"}
            # the projected columns are present
            zen = next(e for e in entities if e["name"] == "Zen Co")
            assert zen["entity_type"] == "company"
            assert zen["file_path"] == "findata/Companies/X/Zen_Co.md"

    def test_empty_db_returns_empty_list(self, tmp_path):
        with _make_checker_db(tmp_path) as (_, checker):
            assert checker.get_all_entities() == []

    def test_ordered_by_entity_type_then_name(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type) VALUES (?,?)",
                [
                    ("Zeta Co", "company"),
                    ("Alpha Co", "company"),
                    ("Z Sector", "sector"),
                ],
            )
            conn.commit()
            conn.close()
            entities = checker.get_all_entities()
            # companies sort before sectors; within type, alphabetical
            assert [e["name"] for e in entities] == ["Alpha Co", "Zeta Co", "Z Sector"]


# --- check_events -----------------------------------------------------------


class TestCheckEvents:
    def test_clean_events_zero_errors(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities (name, entity_type) VALUES ('Co A', 'company')")
            conn.execute(
                "INSERT INTO events (entity, event_type, source_ref, properties) "
                "VALUES ('Co A', 'guidance', 'manual:x', '{}')"
            )
            conn.commit()
            conn.close()

            r = checker.check_events()
            assert r["total"] == 1
            assert r["unknown_type"] == 0
            assert r["orphaned"] == 0
            assert r["bad_properties"] == 0
            assert r["errors"] == 0

    def test_unknown_event_type_flagged(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities (name, entity_type) VALUES ('Co A', 'company')")
            # 'speculation' is not in CANONICAL_EVENT_TYPES
            conn.execute(
                "INSERT INTO events (entity, event_type, source_ref, properties) "
                "VALUES ('Co A', 'speculation', 'manual:x', '{}')"
            )
            conn.commit()
            conn.close()

            r = checker.check_events()
            assert r["unknown_type"] == 1
            assert r["errors"] >= 1

    def test_orphaned_entity_flagged(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities (name, entity_type) VALUES ('Co A', 'company')")
            # event references an entity not in the entities table
            conn.execute(
                "INSERT INTO events (entity, event_type, source_ref, properties) "
                "VALUES ('Ghost Co', 'guidance', 'manual:x', '{}')"
            )
            conn.commit()
            conn.close()

            r = checker.check_events()
            assert r["orphaned"] == 1
            assert r["errors"] >= 1

    def test_missing_events_table_returns_zeros(self, tmp_path):
        # A DB with no events table (pre-D7) → the early-return zeros branch
        db_path = tmp_path / "no_events.db"
        conn = sqlite3.connect(db_path)
        conn.execute(ENTITIES_DDL)
        conn.commit()
        conn.close()
        checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
        try:
            r = checker.check_events()
            assert r == {
                "total": 0,
                "unknown_type": 0,
                "orphaned": 0,
                "bad_properties": 0,
                "errors": 0,
            }
        finally:
            checker.close()


# --- check_duplicate_tickers ------------------------------------------------


class TestCheckDuplicateTickers:
    def test_clean_distinct_tickers_zero_errors(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)",
                [("Co A", "company", "A.NS"), ("Co B", "company", "B.NS")],
            )
            conn.commit()
            conn.close()

            r = checker.check_duplicate_tickers()
            assert r["duplicate_ticker_groups"] == {}
            assert r["errors"] == 0

    def test_duplicate_ticker_grouped_and_flagged(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)",
                [
                    # two distinct names sharing one ticker — the bug class
                    ("Groww", "company", "GROWW.NS"),
                    ("Billionbrains", "company", "GROWW.NS"),
                    ("Other Co", "company", "OTHER.NS"),
                ],
            )
            conn.commit()
            conn.close()

            r = checker.check_duplicate_tickers()
            assert "GROWW.NS" in r["duplicate_ticker_groups"]
            group = r["duplicate_ticker_groups"]["GROWW.NS"]
            assert set(group) == {"Groww", "Billionbrains"}
            assert r["errors"] == 1  # one duplicate group

    def test_null_and_empty_tickers_ignored(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)",
                [
                    ("Unlisted A", "company", None),
                    ("Unlisted B", "company", ""),
                    ("Listed C", "company", "C.NS"),
                ],
            )
            conn.commit()
            conn.close()

            r = checker.check_duplicate_tickers()
            # NULL/empty tickers are excluded — they don't form a "group"
            assert r["duplicate_ticker_groups"] == {}
            assert r["errors"] == 0

    def test_sectors_ignored(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, ticker) VALUES (?,?,?)",
                [
                    ("Co A", "company", "DUP.NS"),
                    # a sector with the same ticker string must NOT group with the company
                    ("Some Sector", "sector", "DUP.NS"),
                ],
            )
            conn.commit()
            conn.close()

            r = checker.check_duplicate_tickers()
            # only the company row counts; no duplicate group
            assert r["duplicate_ticker_groups"] == {}
            assert r["errors"] == 0


# ===========================================================================
# Additional unit tests — pure helpers + DB-backed check methods
# ===========================================================================

GRAPH_EDGES_DDL = (
    "CREATE TABLE graph_edges ("
    "source TEXT, target TEXT, edge_type TEXT, "
    "valid_from TEXT, valid_to TEXT, properties TEXT)"
)
ENTITY_TAGS_DDL = "CREATE TABLE entity_tags (entity_name TEXT, tag TEXT, UNIQUE(entity_name, tag))"
QUOTES_DDL = (
    "CREATE TABLE quotes ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, "
    "speaker TEXT, source_quote TEXT, source_ref TEXT NOT NULL, "
    "as_of_edition TEXT, properties TEXT NOT NULL DEFAULT '{}', "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
)
COMPANY_METRICS_DDL = (
    "CREATE TABLE company_metrics ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, "
    "metric_label TEXT, value_raw TEXT, value_num REAL, "
    "unit TEXT, period TEXT, as_of_edition TEXT, "
    "source_quote TEXT, source_ref TEXT NOT NULL, "
    "properties TEXT NOT NULL DEFAULT '{}', "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
)


@contextmanager
def _make_rich_db(tmp_path: Path, extra_tables=None):
    """Build a DB with entities + events + optional extra tables."""
    db_path = tmp_path / "check.db"
    conn = sqlite3.connect(db_path)
    conn.execute(ENTITIES_DDL)
    conn.execute(EVENTS_DDL)
    conn.execute(GRAPH_EDGES_DDL)
    conn.execute(ENTITY_TAGS_DDL)
    conn.execute(QUOTES_DDL)
    conn.execute(COMPANY_METRICS_DDL)
    if extra_tables:
        for ddl in extra_tables:
            conn.execute(ddl)
    conn.commit()
    conn.close()
    checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
    try:
        yield db_path, checker
    finally:
        checker.close()


# ---------------------------------------------------------------------------
# _meaningful_tokens — static method, pure
# ---------------------------------------------------------------------------
class TestMeaningfulTokens:
    def test_strips_punctuation(self):
        result = DatabaseIntegrityChecker._meaningful_tokens("Infosys, Ltd.")
        assert "infosys" in result
        assert "ltd" not in result  # stopword

    def test_empty_string(self):
        assert DatabaseIntegrityChecker._meaningful_tokens("") == set()

    def test_none_input(self):
        assert DatabaseIntegrityChecker._meaningful_tokens(None) == set()

    def test_normalizes_case(self):
        result = DatabaseIntegrityChecker._meaningful_tokens("TATA Motors")
        assert "tata" in result
        assert "motors" in result

    def test_strips_non_alnum(self):
        result = DatabaseIntegrityChecker._meaningful_tokens("360-ONE!")
        assert "360" in result
        assert "one" in result


# ---------------------------------------------------------------------------
# _check_directory_structure — semi-pure
# ---------------------------------------------------------------------------
class TestDirectoryStructure:
    def test_company_valid(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert (
            checker._check_directory_structure("findata/Companies/Energy/Test_Co.md", "company")
            is True
        )

    def test_company_too_deep(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert (
            checker._check_directory_structure("findata/Companies/Energy/Sub/Test_Co.md", "company")
            is False
        )

    def test_sector_valid(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_directory_structure("findata/Sectors/Energy.md", "sector") is True

    def test_super_sector_valid(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert (
            checker._check_directory_structure(
                "findata/Super_Sectors/Financials.md", "super_sector"
            )
            is True
        )

    def test_sub_sector_exempt(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_directory_structure("any/path.md", "sub_sector") is True

    def test_unknown_prefix(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_directory_structure("other/Test_Co.md", "company") is False


# ---------------------------------------------------------------------------
# _path_exempt — the fileless-but-valid entity classes
# ---------------------------------------------------------------------------
class TestPathExempt:
    # structural facets are fileless by design (2026-10-26: persons join —
    # the vault holds no person notes, so file coverage is not a person
    # metric; edge-less persons are a purge question, not a directory defect)
    def test_structural_types_exempt(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        for et in ("sub_sector", "theme", "institution", "country", "index", "person"):
            assert checker._path_exempt(et, None, "X", set()) is True, et

    def test_tickered_company_exempt(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("company", "TCS.NS", "TCS", set()) is True

    def test_relation_homed_exempt(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("company", None, "Sub_Co", {"Sub_Co"}) is True

    def test_junk_company_not_exempt(self, tmp_path):
        # the junk signature (company, no path, no ticker, no relation)
        # must keep counting invalid
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("company", None, "Sub-Total (A)(1)", set()) is False

    def test_sector_homed_company_exempt(self, tmp_path):
        # 2026-11-13 orphan homing: a company whose home is a SECTOR hyperedge
        # incidence has no note by design — same fileless class as a
        # relation-homed company.
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("company", None, "Homeless_Co", set(), {"Homeless_Co"}) is True

    def test_sector_home_does_not_exempt_non_company(self, tmp_path):
        # the sector-home class is company-scoped
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("sector", None, "Homeless_Co", set(), {"Homeless_Co"}) is False

    def test_sector_homed_absent_still_invalid(self, tmp_path):
        # not sector-homed -> keeps counting invalid
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._path_exempt("company", None, "Homeless_Co", set(), set()) is False


# ---------------------------------------------------------------------------
# _check_filename_format — pure
# ---------------------------------------------------------------------------
class TestFilenameFormat:
    def test_valid_pascalcase(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_filename_format("findata/Companies/X/Test_Co.md") is True

    def test_valid_leading_digit(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_filename_format("findata/Companies/X/360_ONE.md") is True

    def test_empty_stem(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_filename_format("findata/Companies/X/.md") is False

    def test_special_chars(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        assert checker._check_filename_format("findata/Companies/X/Test-Co.md") is False


# ---------------------------------------------------------------------------
# validate_file_path — with tmp_path files
# ---------------------------------------------------------------------------
class TestValidateFilePath:
    def test_empty_path(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        ok, msg = checker.validate_file_path("", "company")
        assert ok is False

    def test_missing_names_tree_with_the_file(self, tmp_path):
        # S7: trees share memory/research.db but not findata/ — the note lives
        # in a sibling checkout; the checker must say that instead of a bare
        # "does not exist".
        this_tree = tmp_path / "this"
        sibling = tmp_path / "main"
        (sibling / "findata/Companies/X").mkdir(parents=True)
        (sibling / "findata/Companies/X/Missing.md").write_text("# Note")
        (this_tree / "findata/Companies/X").mkdir(parents=True)
        checker = DatabaseIntegrityChecker(base_path=str(this_tree), other_roots=[str(sibling)])
        ok, msg = checker.validate_file_path("findata/Companies/X/Missing.md", "company")
        assert ok is False
        assert "present in" in msg and str(sibling) in msg
        assert "this tree" in msg

    def test_missing_no_other_tree_keeps_old_msg(self, tmp_path):
        checker = DatabaseIntegrityChecker(
            base_path=str(tmp_path), other_roots=[str(tmp_path / "nowhere")]
        )
        ok, msg = checker.validate_file_path("findata/Companies/X/Missing.md", "company")
        assert ok is False
        assert msg.startswith("File does not exist:")
        assert "present in" not in msg

    def test_nonexistent_file(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        ok, msg = checker.validate_file_path("findata/Companies/X/Missing.md", "company")
        assert ok is False
        assert "does not exist" in msg

    def test_not_markdown(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        (tmp_path / "findata" / "Companies" / "X").mkdir(parents=True)
        (tmp_path / "findata" / "Companies" / "X" / "Test.txt").write_text("x")
        ok, msg = checker.validate_file_path("findata/Companies/X/Test.txt", "company")
        assert ok is False

    def test_valid_company(self, tmp_path):
        checker = DatabaseIntegrityChecker(base_path=str(tmp_path))
        sector_dir = tmp_path / "findata" / "Companies" / "Energy"
        sector_dir.mkdir(parents=True)
        (sector_dir / "Test_Co.md").write_text("# Test")
        ok, msg = checker.validate_file_path("findata/Companies/Energy/Test_Co.md", "company")
        assert ok is True
        assert msg == "Valid"


# ---------------------------------------------------------------------------
# check_orphan_companies — DB-backed
# ---------------------------------------------------------------------------
class TestOrphanCompanies:
    def test_no_relations_table(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_orphan_companies()
            assert result["errors"] == 0
            assert result["total_companies"] == 0

    def test_clean_companies(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute("INSERT INTO entities VALUES ('Co B', 'company', 'x', 'Co_B', 'X', NULL)")
            conn.execute(
                "INSERT INTO graph_edges VALUES ('Co A', 'X', 'part_of', NULL, NULL, '{}')"
            )
            conn.execute(
                "INSERT INTO graph_edges VALUES ('Co B', 'X', 'part_of', NULL, NULL, '{}')"
            )
            conn.execute(
                "CREATE VIEW relations AS "
                "SELECT source, target, edge_type AS relation_type FROM graph_edges"
            )
            conn.commit()
            conn.close()
            result = checker.check_orphan_companies()
            assert result["orphan_companies"] == 0
            assert result["errors"] == 0

    def test_orphan_detected(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute("INSERT INTO entities VALUES ('Co B', 'company', 'x', 'Co_B', 'X', NULL)")
            # Only Co A has part_of; Co B is orphan
            conn.execute(
                "INSERT INTO graph_edges VALUES ('Co A', 'X', 'part_of', NULL, NULL, '{}')"
            )
            conn.execute(
                "CREATE VIEW relations AS "
                "SELECT source, target, edge_type AS relation_type FROM graph_edges"
            )
            conn.commit()
            conn.close()
            result = checker.check_orphan_companies()
            assert result["orphan_companies"] == 1
            assert result["errors"] == 1

    # --- exemption classes on the live predicate shape (incidence store) ---
    #
    # 2026-11-28 perf fix: the relation-homed exemption is two equality
    # EXISTS joined by OR. The disjunctive single-EXISTS form returned the
    # same numbers but cost 9.6 s per statement on the live DuckDB store, so
    # these tests pin SEMANTICS only (both engines, both disjuncts); the
    # shape pin below the class guards the speed.
    _ORPHAN_CLASSES = (
        # name, file_path, ticker, counted_as_orphan
        ("Note Orphan", "findata/Companies/X/Note_Orphan.md", None, True),
        ("Note Ticker", "findata/Companies/X/Note_Ticker.md", "NTX.NS", True),
        ("Listed Co", None, "LST.NS", False),  # D19 listings intake
        ("Rel Homed", None, None, False),  # VIGIL relation-homed
        ("Junk Co", None, None, True),  # pathless, tickerless, edgeless
        ("Sector Homed", None, None, False),  # sector hyperedge incidence
    )

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    @pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
    def test_exemption_classes(self, tmp_path, engine, endpoint):
        path = tmp_path / ("check.db" if engine == "sqlite" else "check.duckdb")
        conn = connect(str(path))
        for ddl in (
            ENTITIES_DDL,
            "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type TEXT NOT NULL)",
            "CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT)",
            GRAPH_EDGES_DDL,
            "CREATE VIEW relations AS "
            "SELECT source, target, edge_type AS relation_type FROM graph_edges",
        ):
            conn.execute(ddl)
        conn.executemany(
            "INSERT INTO entities (name, entity_type, file_path, ticker) VALUES (?, 'company', ?, ?)",
            [(name, fp, tk) for name, fp, tk, _ in self._ORPHAN_CLASSES],
        )
        conn.execute("INSERT INTO hyper_edges VALUES (1, 'sector')")
        conn.execute("INSERT INTO hyper_incidences VALUES (1, 'Sector Homed')")
        conn.execute("INSERT INTO entities (name, entity_type) VALUES ('Some Org', 'organization')")
        # The relation-homed company's only edge has a NON-company on the
        # other side (no other class becomes an endpoint), and it sits on
        # one side only — each parametrization exercises a different disjunct.
        pair = ("Rel Homed", "Some Org") if endpoint == "source" else ("Some Org", "Rel Homed")
        conn.execute(
            "INSERT INTO graph_edges VALUES (?, ?, 'supplier_to', NULL, NULL, '{}')",
            (*pair,),
        )
        conn.commit()
        conn.close()
        checker = DatabaseIntegrityChecker(db_path=str(path), base_path=str(tmp_path))
        try:
            result = checker.check_orphan_companies()
        finally:
            checker.close()
        expected = sum(1 for c in self._ORPHAN_CLASSES if c[3])
        assert result == {
            "total_companies": len(self._ORPHAN_CLASSES),
            "orphan_companies": expected,
            "errors": expected,
        }


def test_orphan_predicate_is_not_a_disjunctive_correlation():
    """Shape pin for the 2026-11-28 perf fix.

    ``EXISTS (... r.source = e.name OR r.target = e.name)`` returns the right
    numbers but DuckDB cannot decorrelate it: 9.6 s per statement on the live
    store vs ~40 ms for two equality EXISTS joined by OR. Both carriers — the
    checker and the purge tool's copy of the predicate — keep the split form.
    """
    import helpers.maintenance.purge_stranded_companies as purge_mod

    checker_src = inspect.getsource(DatabaseIntegrityChecker.check_orphan_companies)
    checker_code = "\n".join(
        line for line in checker_src.splitlines() if not line.lstrip().startswith("#")
    )
    for text in (checker_code, purge_mod._ORPHAN_PREDICATE):
        assert "OR EXISTS (" in text
        assert re.search(r"OR\s+r\.target\s*=", text) is None


# ---------------------------------------------------------------------------
# check_normalization — DB-backed
# ---------------------------------------------------------------------------
class TestNormalization:
    def test_clean(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Test Co', 'company', 'findata/Companies/X/Test_Co.md', 'Test_Co', 'X', NULL)"
            )
            conn.commit()
            conn.close()
            result = checker.check_normalization()
            assert result["errors"] == 0

    def test_missing_normalized_name(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Test Co', 'company', 'x', NULL, 'X', NULL)")
            conn.commit()
            conn.close()
            result = checker.check_normalization()
            assert result["missing"] == 1
            assert result["errors"] == 1

    def test_duplicate_normalized_name(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('A', 'company', 'x', 'Same_Name', 'X', NULL)"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('B', 'company', 'x', 'Same_Name', 'X', NULL)"
            )
            conn.commit()
            conn.close()
            result = checker.check_normalization()
            assert len(result["duplicates"]) == 1
            assert result["errors"] >= 1

    def test_bad_format_double_underscore(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('A', 'company', 'x', 'Bad__Name', 'X', NULL)"
            )
            conn.commit()
            conn.close()
            result = checker.check_normalization()
            assert len(result["bad_format"]) == 1

    def test_file_mismatch_warning(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Test', 'company', 'path/Different.md', 'Test', 'X', NULL)"
            )
            conn.commit()
            conn.close()
            result = checker.check_normalization()
            assert len(result["file_mismatches"]) == 1


# ---------------------------------------------------------------------------
# check_market_cap_conflicts — DB-backed
# ---------------------------------------------------------------------------
class TestMarketCapConflicts:
    def test_no_entity_tags_table(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_market_cap_conflicts()
            assert result["errors"] == 0

    def test_clean(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute("INSERT INTO entity_tags VALUES ('Co A', 'market_cap/large_cap')")
            conn.commit()
            conn.close()
            result = checker.check_market_cap_conflicts()
            assert result["errors"] == 0

    def test_conflict_detected(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute("INSERT INTO entity_tags VALUES ('Co A', 'market_cap/large_cap')")
            conn.execute("INSERT INTO entity_tags VALUES ('Co A', 'market_cap/mid_cap')")
            conn.commit()
            conn.close()
            result = checker.check_market_cap_conflicts()
            assert result["errors"] == 1
            assert len(result["conflicts"]) == 1
            assert len(result["conflicts"][0]["tags"]) == 2


# ---------------------------------------------------------------------------
# check_validity_window — DB-backed
# ---------------------------------------------------------------------------
class TestValidityWindow:
    def test_no_graph_edges(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_validity_window()
            assert result["warnings"] == 0
            assert result["errors"] == 0

    def test_all_dated(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO graph_edges VALUES ('A', 'B', 'acquired', '2024-01-01', NULL, '{}')"
            )
            conn.commit()
            conn.close()
            result = checker.check_validity_window()
            assert result["warnings"] == 0
            assert "acquired" in result["by_type"]

    def test_missing_valid_from_on_acquired(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO graph_edges VALUES ('A', 'B', 'acquired', NULL, NULL, '{}')")
            conn.commit()
            conn.close()
            result = checker.check_validity_window()
            assert result["warnings"] == 1

    def test_part_of_not_counted(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO graph_edges VALUES ('A', 'X', 'part_of', NULL, NULL, '{}')")
            conn.commit()
            conn.close()
            result = checker.check_validity_window()
            # part_of is not in _SHOULD_BE_DATED, so no warning
            assert result["warnings"] == 0


# ---------------------------------------------------------------------------
# check_fuzzy_duplicate_names — DB-backed
# ---------------------------------------------------------------------------
class TestFuzzyDuplicates:
    def test_no_duplicates(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Tata Motors', 'company', 'x', 'Tata_Motors', 'X', 'TATAMOTORS.NS')"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('Infosys', 'company', 'x', 'Infosys', 'X', 'INFY.NS')"
            )
            conn.commit()
            conn.close()
            result = checker.check_fuzzy_duplicate_names()
            assert len(result["fuzzy_duplicate_pairs"]) == 0

    def test_single_token_match(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Hindalco', 'company', 'x', 'Hindalco', 'X', 'A')"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('Hindalco Industries', 'company', 'x', 'Hindalco_Industries', 'X', 'B')"
            )
            conn.commit()
            conn.close()
            result = checker.check_fuzzy_duplicate_names()
            assert len(result["fuzzy_duplicate_pairs"]) == 1

    def test_same_ticker_skipped(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Hindalco', 'company', 'x', 'Hindalco', 'X', 'HINDALCO.NS')"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('Hindalco Industries', 'company', 'x', 'Hindalco_Industries', 'X', 'HINDALCO.NS')"
            )
            conn.commit()
            conn.close()
            result = checker.check_fuzzy_duplicate_names()
            # Same ticker → skipped (already caught by duplicate_tickers check)
            assert len(result["fuzzy_duplicate_pairs"]) == 0


# ---------------------------------------------------------------------------
# check_quotes — DB-backed
# ---------------------------------------------------------------------------
class TestQuotes:
    def test_no_quotes_table(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_quotes()
            assert result["errors"] == 0

    def test_clean(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute(
                "INSERT INTO quotes (entity, speaker, source_quote, source_ref) VALUES ('Co A', 'CEO', 'quote', 'test')"
            )
            conn.commit()
            conn.close()
            result = checker.check_quotes()
            assert result["errors"] == 0
            assert result["total"] == 1

    def test_orphaned_entity(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO quotes (entity, speaker, source_quote, source_ref) VALUES ('Ghost', 'CEO', 'q', 't')"
            )
            conn.commit()
            conn.close()
            result = checker.check_quotes()
            assert result["orphaned"] == 1
            assert result["errors"] == 1


# ---------------------------------------------------------------------------
# check_company_metrics — DB-backed
# ---------------------------------------------------------------------------
class TestCompanyMetrics:
    def test_no_table(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_company_metrics()
            assert result["errors"] == 0

    def test_clean(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute(
                "INSERT INTO company_metrics (entity, metric_label, source_ref) VALUES ('Co A', 'pe_ratio', 'test')"
            )
            conn.commit()
            conn.close()
            result = checker.check_company_metrics()
            assert result["errors"] == 0

    def test_orphaned(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO company_metrics (entity, metric_label, source_ref) VALUES ('Ghost', 'pe_ratio', 't')"
            )
            conn.commit()
            conn.close()
            result = checker.check_company_metrics()
            assert result["orphaned"] == 1
            assert result["errors"] == 1

    def test_grain_audit_zeroed_on_a_pre_grain_store(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            result = checker.check_company_metrics()
            assert result["errors"] == 0
            assert result["ruled"] == 0
            assert result["collapsed"] == 0
            assert result["null_keys"] == 0
            assert result["key_conflicts"] == 0

    def test_grain_audit_counts_collapse_and_conflicts(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute("ALTER TABLE company_metrics ADD COLUMN consolidated INTEGER")
            conn.execute(
                "INSERT INTO company_metrics (entity, metric_label, value_num, period, "
                "source_ref, properties, consolidated) VALUES "
                "('Co A', 'q_revenue', 100.0, 'FY27Q1', 'x', '{}', 1), "
                "('Co A', 'q_revenue', 120.0, 'FY27Q1', 'y', '{}', 1), "
                "('Co A', 'q_revenue', 40.0, 'FY27Q1', 'z', '{}', 0), "
                "('Co A', NULL, NULL, NULL, 'w', '{}', NULL)"
            )
            conn.execute(COMPANY_METRICS_RULED_VIEW_DDL)
            conn.commit()
            conn.close()
            result = checker.check_company_metrics()
            assert result["errors"] == 0  # the audit is advisory, never a gate
            assert result["null_keys"] == 1
            assert result["key_conflicts"] == 1  # the consolidated q_revenue group
            assert result["ruled"] == 3  # 2 certified + 1 null-key passthrough
            assert result["collapsed"] == 1


# --------------------------------------------------------------------------- #
# check_graph_summary — DB-backed (advisory, never errors)
# ---------------------------------------------------------------------------
class TestGraphSummary:
    def test_empty_db(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            result = checker.check_graph_summary()
            assert result["errors"] == 0
            assert result["entity_counts"] == {}

    def test_with_data(self, tmp_path):
        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'Energy', NULL)"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('Co B', 'company', 'x', 'Co_B', 'Energy', NULL)"
            )
            conn.execute(
                "INSERT INTO entities VALUES ('Energy', 'sector', 'x', 'Energy', NULL, NULL)"
            )
            conn.execute(
                "INSERT INTO graph_edges VALUES ('Co A', 'Energy', 'part_of', NULL, NULL, '{}')"
            )
            conn.execute(
                "INSERT INTO graph_edges VALUES ('Co B', 'Energy', 'part_of', NULL, NULL, '{}')"
            )
            conn.commit()
            conn.close()
            result = checker.check_graph_summary()
            assert result["entity_counts"]["company"] == 2
            assert result["entity_counts"]["sector"] == 1
            assert result["edge_counts"]["part_of"] == 2
            assert result["sector_size_summary"]["sector_count"] == 1


# ---------------------------------------------------------------------------
# check_db_meta — DB-backed
# ---------------------------------------------------------------------------
class TestDbMeta:
    def test_no_db_meta_table(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            result = checker.check_db_meta()
            assert result["errors"] >= 1
            assert "db_meta" in result["reasons"][0]

    def test_with_db_meta(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE db_meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO db_meta VALUES ('generation', '100')")
            conn.execute("INSERT INTO db_meta VALUES ('schema_version', '7')")
            conn.execute("PRAGMA user_version = 7")
            conn.commit()
            conn.close()
            result = checker.check_db_meta()
            assert "generation" in result
            assert result["generation"] == "100"


# ---------------------------------------------------------------------------
# _query — DB-backed
# ---------------------------------------------------------------------------
class TestQuery:
    def test_query_returns_rows(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.commit()
            conn.close()
            rows = checker._query("SELECT name FROM entities")
            assert len(rows) == 1
            assert rows[0][0] == "Co A"


# ---------------------------------------------------------------------------
# get_connection — memoized
# ---------------------------------------------------------------------------
class TestGetConnection:
    def test_file_not_found(self, tmp_path):
        checker = DatabaseIntegrityChecker(db_path="/nonexistent/path.db", base_path=str(tmp_path))
        with pytest.raises(FileNotFoundError):
            checker.get_connection()

    def test_memoized(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            conn1 = checker.get_connection()
            conn2 = checker.get_connection()
            assert conn1 is conn2  # same object

    def test_close_resets(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            checker.get_connection()
            checker.close()
            assert checker._conn is None


# --- check_note_tags (newsletter_notes_adoption S4) --------------------------


class TestCheckNoteTags:
    def _note(self, tags: str) -> str:
        return f"---\ntype: newsletter\ntags:\n{tags}\n---\n# Ed\n"

    def test_clean_rows_zero_errors(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            note = tmp_path / "findata" / "The_Chatter" / "Ed.md"
            note.parent.mkdir(parents=True)
            note.write_text(self._note("- series/the_chatter"))
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE note_tags (note_path TEXT NOT NULL, "
                "tag TEXT NOT NULL, PRIMARY KEY (note_path, tag))"
            )
            conn.execute(
                "INSERT INTO note_tags VALUES ('findata/The_Chatter/Ed.md', 'series/the_chatter')"
            )
            conn.commit()
            conn.close()
            assert checker.check_note_tags() == {"total": 1, "stale": 0, "errors": 0}

    def test_missing_note_and_dropped_tag_flagged(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            note = tmp_path / "findata" / "The_Chatter" / "Ed.md"
            note.parent.mkdir(parents=True)
            note.write_text(self._note("- publisher/zerodha"))  # tag gone
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE note_tags (note_path TEXT NOT NULL, "
                "tag TEXT NOT NULL, PRIMARY KEY (note_path, tag))"
            )
            conn.executemany(
                "INSERT INTO note_tags VALUES (?, ?)",
                [
                    ("findata/The_Chatter/Ed.md", "series/the_chatter"),
                    ("findata/The_Chatter/Gone.md", "series/the_chatter"),
                ],
            )
            conn.commit()
            conn.close()
            r = checker.check_note_tags()
            assert r == {"total": 2, "stale": 2, "errors": 2}

    def test_missing_table_returns_zeros(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            assert checker.check_note_tags() == {"total": 0, "stale": 0, "errors": 0}


# --- check_identifiers ------------------------------------------------------
# S3 (ontology_convention_stack): CIN format/facet hygiene + the
# entity_identifiers registry. The fixture reuses the minimal entities
# DDL and lets the production self-ensure (backfill_identifiers) add the
# cin facet block + registry — the same DDL path maint-full uses.


class TestCheckIdentifiers:
    def _db(self, tmp_path: Path) -> Path:
        from helpers.misc import backfill_identifiers as bi

        db_path = tmp_path / "ident.db"
        conn = sqlite3.connect(db_path)
        conn.execute(ENTITIES_DDL)
        conn.execute("CREATE TABLE entity_tags (entity_name TEXT, tag TEXT)")
        bi.ensure_schema(conn)  # cin facet block + entity_identifiers
        conn.commit()
        conn.close()
        return db_path

    def _checker(self, tmp_path: Path) -> DatabaseIntegrityChecker:
        return DatabaseIntegrityChecker(db_path=str(tmp_path / "ident.db"), base_path=str(tmp_path))

    def _insert_entity(self, db_path: Path, **cols) -> None:
        names = ",".join(cols)
        marks = ",".join("?" * len(cols))
        conn = sqlite3.connect(db_path)
        conn.execute(
            f"INSERT INTO entities ({names}) VALUES ({marks})",  # noqa: S608  # test fixture, caller-controlled columns
            tuple(cols.values()),
        )
        conn.commit()
        conn.close()

    def test_clean_cin_zero_warnings(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(
            db_path,
            name="Tata Steel",
            ticker="TATASTEEL.NS",
            cin="L01631KA2010PTC096843",
            cin_listing="L",
            cin_nic5="01631",
            cin_state="KA",
            cin_year=2010,
            cin_ownership="PTC",
        )
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO entity_tags VALUES ('Tata Steel', 'geography/india')")
        conn.commit()
        conn.close()
        r = self._checker(tmp_path).check_identifiers()
        assert r["cin_entities"] == 1
        assert r["warnings"] == 0
        assert r["errors"] == 0

    def test_facet_drift_flagged(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(
            db_path,
            name="Drift Co",
            ticker="DRIFT.NS",
            cin="L01631KA2010PTC096843",
            cin_listing="L",
            cin_nic5="01631",
            cin_state="MH",  # stale — real state is KA
            cin_year=2010,
            cin_ownership="PTC",
        )
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO entity_tags VALUES ('Drift Co', 'geography/india')")
        conn.commit()
        conn.close()
        r = self._checker(tmp_path).check_identifiers()
        assert r["facet_drift"] == 1
        assert r["warnings"] == 1

    def test_malformed_cin_counted(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(db_path, name="Bad Co", cin="garbage")
        r = self._checker(tmp_path).check_identifiers()
        assert r["malformed_cin"] == 1
        assert r["warnings"] == 1

    def test_pre2008_vintage_is_warning(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(
            db_path,
            name="Legacy Co",
            ticker="LEGACY.NS",
            cin="L01631KA1996PTC096843",
            cin_listing="L",
            cin_nic5="01631",
            cin_state="KA",
            cin_year=1996,
            cin_ownership="PTC",
        )
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO entity_tags VALUES ('Legacy Co', 'geography/india')")
        conn.commit()
        conn.close()
        r = self._checker(tmp_path).check_identifiers()
        assert r["warning_kinds"] == {"vintage_pre2008": 1}
        assert r["warnings"] == 1

    def test_listing_ticker_cross_checks(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(
            db_path,
            name="Listed No Ticker",
            cin="L01631KA2010PTC096843",
            cin_listing="L",
            cin_nic5="01631",
            cin_state="KA",
            cin_year=2010,
            cin_ownership="PTC",
        )
        self._insert_entity(
            db_path,
            name="Unlisted With Ticker",
            ticker="PRIVATE.NS",
            cin="U01631MH2005PLC123456",
            cin_listing="U",
            cin_nic5="01631",
            cin_state="MH",
            cin_year=2005,
            cin_ownership="PLC",
        )
        r = self._checker(tmp_path).check_identifiers()
        assert r["listed_without_ticker"] == 1
        assert r["ticker_without_listing"] == 1

    def test_state_geography_mismatch(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(
            db_path,
            name="No Geo Co",
            cin="L01631KA2010PTC096843",
            cin_listing="L",
            cin_nic5="01631",
            cin_state="KA",
            cin_year=2010,
            cin_ownership="PTC",
        )
        r = self._checker(tmp_path).check_identifiers()
        assert r["state_geography_mismatch"] == 1
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO entity_tags VALUES ('No Geo Co', 'geography/india')")
        conn.commit()
        conn.close()
        r2 = self._checker(tmp_path).check_identifiers()
        assert r2["state_geography_mismatch"] == 0

    def test_registry_dangling_and_window_inversion(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(db_path, name="Real Co")
        conn = sqlite3.connect(db_path)
        conn.executemany(
            "INSERT INTO entity_identifiers (entity_name, identifier_type, "
            "identifier_value, source_ref, valid_from, valid_to) VALUES (?,?,?,?,?,?)",
            [
                ("Real Co", "lei", "A" * 20, "manual", None, None),
                ("Ghost Co", "cik", "123456", "manual", None, None),  # dangling
                (
                    "Real Co",
                    "isin",
                    "US0378331005",
                    "manual",
                    "2021-01-01",
                    "2019-01-01",
                ),
            ],
        )
        conn.commit()
        conn.close()
        r = self._checker(tmp_path).check_identifiers()
        assert r["registry"]["rows"] == 3
        assert r["registry"]["dangling_entity"] == 1
        assert r["registry"]["window_inversion"] == 1
        assert r["warnings"] == 2

    def test_registry_format_overlap_and_null_hygiene(self, tmp_path):
        db_path = self._db(tmp_path)
        self._insert_entity(db_path, name="Real Co")
        conn = sqlite3.connect(db_path)
        conn.executemany(
            "INSERT INTO entity_identifiers (entity_name, identifier_type, "
            "identifier_value, source_ref, valid_from, valid_to) VALUES (?,?,?,?,?,?)",
            [
                ("Real Co", "isin", "BAD", "manual", None, None),
                ("Real Co", "alias", "", "manual", None, None),
                ("Real Co", "lei", "A" * 20, "manual", "2020-01-01", "2022-01-01"),
                ("Real Co", "lei", "B" * 20, "manual", "2021-01-01", "2023-01-01"),
            ],
        )
        conn.commit()
        conn.close()
        result = self._checker(tmp_path).check_identifiers()
        assert result["registry"]["format_errors"] == 1
        assert result["registry"]["window_overlap"] == 1
        assert result["registry"]["null_hygiene"] == 1
        assert result["warnings"] == 3

    def test_pre_s3_schema_skips(self, tmp_path):
        db_path = tmp_path / "pre.db"
        conn = sqlite3.connect(db_path)
        conn.execute(ENTITIES_DDL)
        conn.commit()
        conn.close()
        checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
        try:
            assert checker.check_identifiers() == {
                "warnings": 0,
                "errors": 0,
                "skipped": 1,
            }
        finally:
            checker.close()


class TestCheckCinNic2008:
    """nic2008_seed_table S4: cin_nic5 vintage warnings against nic2008."""

    def _db(self, tmp_path, entities, codes):
        db_path = tmp_path / "nic.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, cin_nic5 TEXT, cin_year TEXT)")
        conn.execute("CREATE TABLE nic2008 (subclass TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO entities VALUES (?,?,?)", entities)
        conn.executemany("INSERT INTO nic2008 VALUES (?)", [(c,) for c in codes])
        conn.commit()
        conn.close()
        return DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))

    def test_counts_and_samples(self, tmp_path):
        checker = self._db(
            tmp_path,
            [
                ("Native Co", "62099", "2015"),  # in table, post-2008
                ("Missing Co", "72900", "2011"),  # post-2008 absent -> data quality
                ("Legacy Co", "31100", "1997"),  # pre-2008 -> vintage-labeled
                ("NoYear Co", "99999", None),  # no year parses as 0 -> pre-2008 bucket
            ],
            ["62099"],
        )
        r = checker.check_cin_nic2008()
        assert r["native_codes"] == 1
        assert r["absent_post2008"] == 1
        assert r["vintage_pre2008"] == 2
        assert r["warnings"] == 3 and r["errors"] == 0
        assert "Missing Co (72900, 2011)" in r["sample_absent"]

    def test_skips_when_arc_tables_absent(self, tmp_path):
        db_path = tmp_path / "bare.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE entities (name TEXT)")
        conn.commit()
        conn.close()
        checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
        assert checker.check_cin_nic2008() == {"warnings": 0, "errors": 0, "skipped": 1}


# --- _expected_edge_count (kind-filtered cache expectation) ------------------
# The DuckDB mirror filters src_kinds/dst_kinds specs to those entity kinds
# at materialise time; a person-typed subsidiary parent exists in SQLite but
# is absent from the mirror BY DESIGN. The expectation must apply the same
# filter or every such row reads as cache staleness (2026-10-26: 6 such rows
# made the cache check fail post-purge with a freshly rebuilt cache).


class TestExpectedEdgeCount:
    def _seed(self, tmp_path: Path):
        db_path = tmp_path / "edges.db"
        conn = sqlite3.connect(db_path)
        conn.execute(ENTITIES_DDL)
        conn.execute(
            "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "source TEXT NOT NULL, target TEXT NOT NULL, edge_type TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO entities VALUES (?,?,?,?,?,?)",
            [
                ("ChildCo", "company", None, "ChildCo", None, None),
                ("ParentCo", "company", None, "ParentCo", None, None),
                ("Promoter Person", "person", None, "Promoter_Person", None, None),
                ("Big Insurer", "institution", None, "Big Insurer", None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type) VALUES (?,?,?)",
            [
                ("ChildCo", "ParentCo", "subsidiary_of"),
                ("ChildCo", "Promoter Person", "subsidiary_of"),
                ("ChildCo", "ParentCo", "same_group"),
                ("ChildCo", "Big Insurer", "same_group"),
                ("Promoter Person", "ChildCo", "invested_in"),
            ],
        )
        conn.commit()
        conn.close()
        return DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))

    def test_plain_spec_counts_raw(self, tmp_path: Path):
        checker = self._seed(tmp_path)
        try:
            # both same_group rows, including the institution-endpoint one
            assert checker._expected_edge_count("same_group", {"table": "e_group"}) == 2
        finally:
            checker.close()

    def test_singular_kind_spec_excludes_out_of_family_endpoints(self, tmp_path: Path):
        # registry default branch (e.g. same_group): singular src_kind/
        # dst_kind filter the CTAS applies — the institution-endpoint
        # row lives in SQLite but is absent from e_group BY DESIGN
        # (2026-11-03: 5 vigil:rpt same_group rows failed the cache check
        # on a freshly rebuilt cache until the expectation caught up).
        checker = self._seed(tmp_path)
        try:
            spec = {"src_kind": "company", "dst_kind": "company"}
            assert checker._expected_edge_count("same_group", spec) == 1
        finally:
            checker.close()

    def test_invested_in_expects_materializer_kind_sets(self, tmp_path: Path):
        # invested_in CTAS admits company/person holders despite the
        # singular institution src_kind; the expectation must keep the
        # materializer kind sets or person-holder rows read as staleness
        checker = self._seed(tmp_path)
        try:
            spec = {"src_kind": "institution", "dst_kind": "company"}
            assert checker._expected_edge_count("invested_in", spec) == 1
        finally:
            checker.close()

    def test_kind_spec_excludes_out_of_family_endpoints(self, tmp_path: Path):
        checker = self._seed(tmp_path)
        try:
            spec = {
                "src_kinds": "company,institution",
                "dst_kinds": "company,institution",
            }
            # raw count is 2; the mirror keeps only the company/institution pair
            assert checker._expected_edge_count("subsidiary_of", spec) == 1
        finally:
            checker.close()


class TestExpectedComentionCount:
    """S5 co_mentioned_in retirement (2026-11-07): the cache-reconcile
    expectation for ``co_mentioned_in`` must mirror the e_comention
    compatibility projection (edition-family pairs), not the retired
    graph_edges dyad count — otherwise a freshly rebuilt cache reads as
    staleness (e_comention duckdb=11315 vs sqlite=0)."""

    def _seed(self, tmp_path: Path, *, with_hyper_store: bool = True):
        db_path = tmp_path / "comention.db"
        conn = sqlite3.connect(db_path)
        conn.execute(ENTITIES_DDL)
        conn.execute(
            "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "source TEXT NOT NULL, target TEXT NOT NULL, edge_type TEXT NOT NULL)"
        )
        if with_hyper_store:
            conn.execute(
                "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE hyper_incidences ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, edge_id INTEGER NOT NULL, "
                "entity_name TEXT NOT NULL)"
            )
            conn.executemany(
                "INSERT INTO entities VALUES (?,?,?,?,?,?)",
                [
                    ("AlphaCo", "company", None, "AlphaCo", None, None),
                    ("BetaCo", "company", None, "BetaCo", None, None),
                    ("Lone Person", "person", None, "Lone_Person", None, None),
                ],
            )
            # edition 1: Alpha+Beta+person; edition 2: Alpha+Beta; sector: Alpha.
            # Distinct unordered COMPANY pairs over the edition family: 1.
            conn.executemany(
                "INSERT INTO hyper_edges VALUES (?,?)",
                [(1, "edition"), (2, "edition"), (3, "sector")],
            )
            conn.executemany(
                "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
                [
                    (1, "AlphaCo"),
                    (1, "BetaCo"),
                    (1, "Lone Person"),
                    (2, "AlphaCo"),
                    (2, "BetaCo"),
                    (3, "AlphaCo"),
                ],
            )
        conn.commit()
        conn.close()
        return DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))

    def test_projection_counts_edition_family_pairs(self, tmp_path: Path):
        checker = self._seed(tmp_path)
        try:
            # Alpha+Beta share two editions → ONE aggregated pair row;
            # the person incidence and the sector edge are out of family.
            assert checker._expected_comention_count() == 1
        finally:
            checker.close()

    def test_absent_store_yields_zero(self, tmp_path: Path):
        # no hyper store → the materializer's empty-table posture (0),
        # NOT the legacy dyad fallback — the co-mention cache build has
        # no dyad path post-S5.
        checker = self._seed(tmp_path, with_hyper_store=False)
        try:
            assert checker._expected_comention_count() == 0
        finally:
            checker.close()


# --- check_derived_names (S4 of derived_name_columns_guard) -----------------


class TestCheckDerivedNames:
    """FK-less derived name columns: a row may name an entity that no longer
    exists and SQLite will not stop it. Measured live on 2026-11-16 — the fold
    left ``hidden_connections`` 9 pairs adrift with a GREEN integrity check."""

    @staticmethod
    def _seed(tmp_path: Path, *, dangling: bool) -> DatabaseIntegrityChecker:
        db_path = tmp_path / "derived.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
        conn.execute(
            "CREATE TABLE hidden_connections (a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY (a, b))"
        )
        conn.execute(
            "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type TEXT, label TEXT)"
        )
        conn.executemany("INSERT INTO entities VALUES (?, 'company')", [("Alpha",), ("Beta",)])
        conn.execute("INSERT INTO hidden_connections VALUES ('Alpha', 'Beta')")
        # an entity-family label (must be checked) and a free-text label
        # (event ids — must NOT be counted)
        conn.execute("INSERT INTO hyper_edges VALUES (1, 'subsidiary', 'Beta')")
        conn.execute("INSERT INTO hyper_edges VALUES (2, 'event', 'acquisition:12')")
        conn.execute("INSERT INTO hyper_edges VALUES (3, 'subsidiary', 'Ghost Co')")
        if not dangling:
            # the point of the exercise: a free-text label naming no entity is
            # NOT an error, so a clean store reports 0 even though
            # 'acquisition:12' resolves to nothing
            conn.execute("DELETE FROM hyper_edges WHERE id=3")
        conn.commit()
        conn.close()
        return DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))

    def test_clean_store_reports_zero(self, tmp_path: Path):
        checker = self._seed(tmp_path, dangling=False)
        try:
            res = checker.check_derived_names()
        finally:
            checker.close()
        assert res["errors"] == 0
        assert res["checked_columns"] == 3  # hidden_connections.a/.b + hyper_edges.label

    def test_dangling_entity_label_is_an_error(self, tmp_path: Path):
        checker = self._seed(tmp_path, dangling=True)
        try:
            res = checker.check_derived_names()
        finally:
            checker.close()
        assert res["errors"] == 1
        assert res["by_column"]["hyper_edges.label"] == 1

    def test_hyperedge_free_text_family_is_not_counted(self, tmp_path: Path):
        """``event``/``group``/``edition`` labels are prose, not entity names —
        counting them would make the section permanently red (2,089 live rows)
        and therefore ignored."""
        checker = self._seed(tmp_path, dangling=False)
        try:
            res = checker.check_derived_names()
        finally:
            checker.close()
        assert res["by_column"]["hyper_edges.label"] == 0

    def test_absent_tables_yield_zero(self, tmp_path: Path):
        db_path = tmp_path / "bare.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
        conn.commit()
        conn.close()
        checker = DatabaseIntegrityChecker(db_path=str(db_path), base_path=str(tmp_path))
        try:
            res = checker.check_derived_names()
        finally:
            checker.close()
        assert res["errors"] == 0


# ---------------------------------------------------------------------------
# check_orphan_spine_refs — the FK-drop backstop (fk_referenced_row_immutability)
# ---------------------------------------------------------------------------
class TestOrphanSpineRefs:
    def test_registry_row_is_error_severity(self):
        from helpers.misc.database_integrity_check import _CHECKS

        row = {c.name: c for c in _CHECKS}
        assert "orphan_spine_refs" in row
        assert row["orphan_spine_refs"].severity == "error"

    def test_absent_tables_yield_zero(self, tmp_path):
        with _make_checker_db(tmp_path) as (_db_path, checker):
            res = checker.check_orphan_spine_refs()
        assert res["errors"] == 0
        assert res["orphaned"] == 0
        assert set(res["by_column"].values()) == {0}

    def test_clean_refs_pass(self, tmp_path):
        extra = [
            "CREATE TABLE entity_identifiers (entity_name TEXT, identifier_type TEXT, "
            "identifier_value TEXT, namespace TEXT, valid_from TEXT, valid_to TEXT, "
            "source_ref TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "last_updated TIMESTAMP, PRIMARY KEY (entity_name, identifier_type, identifier_value))",
            "CREATE TABLE speaker_identity (alias_name TEXT PRIMARY KEY, "
            "canonical_name TEXT NOT NULL, person_name TEXT, source_ref TEXT NOT NULL, "
            "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        ]
        with _make_rich_db(tmp_path, extra_tables=extra) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute(
                "INSERT INTO entity_identifiers (entity_name, identifier_type, "
                "identifier_value, source_ref) VALUES ('Co A', 'cin', 'U12345', 'seed')"
            )
            conn.execute(
                "INSERT INTO speaker_identity (alias_name, canonical_name, person_name, "
                "source_ref) VALUES ('Chair', 'Co A', 'Co A', 'seed')"
            )
            conn.commit()
            conn.close()
            res = checker.check_orphan_spine_refs()
        assert res["errors"] == 0
        assert res["by_column"]["entity_identifiers.entity_name"] == 0
        assert res["by_column"]["speaker_identity.person_name"] == 0

    def test_orphan_detected_per_column(self, tmp_path):
        extra = [
            "CREATE TABLE graph_analytics (entity_name TEXT, metric TEXT, value TEXT NOT NULL, "
            "computed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (metric, entity_name))",
            "CREATE TABLE speaker_identity (alias_name TEXT PRIMARY KEY, "
            "canonical_name TEXT NOT NULL, person_name TEXT, source_ref TEXT NOT NULL, "
            "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        ]
        with _make_rich_db(tmp_path, extra_tables=extra) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO entities VALUES ('Co A', 'company', 'x', 'Co_A', 'X', NULL)")
            conn.execute(
                "INSERT INTO graph_analytics (entity_name, metric, value) "
                "VALUES ('Co A', 'degree', '12')"
            )
            # person_name NULL is legal (nullable column) — only non-NULL dangling counts
            conn.execute(
                "INSERT INTO speaker_identity (alias_name, canonical_name, person_name, "
                "source_ref) VALUES ('Ghost', 'Ghost Alias', NULL, 'seed')"
            )
            conn.execute(
                "INSERT INTO speaker_identity (alias_name, canonical_name, person_name, "
                "source_ref) VALUES ('Dangle', 'Dangle Alias', 'Gone Co', 'seed')"
            )
            conn.commit()
            conn.close()
            res = checker.check_orphan_spine_refs()
        assert res["orphaned"] == 1
        assert res["errors"] == 1
        assert res["by_column"]["graph_analytics.entity_name"] == 0
        assert res["by_column"]["speaker_identity.person_name"] == 1


# --- connection mode --------------------------------------------------------


class TestConnectionIsReadOnly:
    """The checker only SELECTs, so its store handle is opened read-only.

    On a DuckDB store a writable handle is an exclusive PROCESS lock for
    the whole run. The qa gate runs the store-reading legs concurrently,
    and that lock took schema-check, group-growth-check,
    family-label-coverage, mojo-parity and snapshot_check down in every
    run after the research store moved to DuckDB (qa runs 4622-4755).
    """

    @staticmethod
    def _probe_opens_read_only(store: Path) -> subprocess.CompletedProcess[str]:
        code = "import duckdb, sys; duckdb.connect(sys.argv[1], read_only=True).close()"
        return subprocess.run(
            [sys.executable, "-c", code, str(store)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_duckdb_store_stays_openable_by_another_process(self, tmp_path):
        duckdb = pytest.importorskip("duckdb")
        store = tmp_path / "check.duckdb"
        duckdb.connect(str(store)).close()
        checker = DatabaseIntegrityChecker(db_path=str(store), base_path=str(tmp_path))
        try:
            checker.get_connection()
            # A same-process open would pass even against a writable
            # handle (duckdb shares one database instance per process),
            # so the probe has to be a separate process.
            probe = self._probe_opens_read_only(store)
            assert probe.returncode == 0, probe.stderr
        finally:
            checker.close()

    def test_sqlite_store_rejects_writes_through_the_checker(self, tmp_path):
        with _make_checker_db(tmp_path) as (_db_path, checker):
            conn = checker.get_connection()
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute("INSERT INTO entities (name) VALUES ('x')")


# --- check_note_ticker_sync -------------------------------------------------


class TestCheckNoteTickerSync:
    def _note(self, tmp_path: Path, name: str, ticker: str | None) -> str:
        rel = f"findata/Companies/Test/{name}.md"
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        line = f"ticker: {ticker}" if ticker is not None else "ticker: null"
        p.write_text(f"---\ntitle: {name}\n{line}\n---\n\nbody ticker: BODY.NS\n", encoding="utf-8")
        return rel

    def test_agreeing_note_is_clean(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            rel = self._note(tmp_path, "Co A", "A.NS")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities (name, entity_type, ticker, file_path) VALUES (?,?,?,?)",
                ("Co A", "company", "A.NS", rel),
            )
            conn.commit()
            conn.close()

            r = checker.check_note_ticker_sync()
            assert r["mismatches"] == []
            assert r["errors"] == 0

    def test_stale_note_ticker_flagged(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            rel = self._note(tmp_path, "Gujarat Energy", "GUJGASLTD.NS")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO entities (name, entity_type, ticker, file_path) VALUES (?,?,?,?)",
                ("Gujarat Energy", "company", "GUJENERGY.NS", rel),
            )
            conn.commit()
            conn.close()

            r = checker.check_note_ticker_sync()
            assert r["errors"] == 1
            assert r["mismatches"][0]["note"] == "GUJGASLTD.NS"
            assert r["mismatches"][0]["entity"] == "GUJENERGY.NS"

    def test_body_ticker_line_ignored_and_null_skipped(self, tmp_path):
        with _make_checker_db(tmp_path) as (db_path, checker):
            rel_a = self._note(tmp_path, "Null Co", None)  # body says BODY.NS
            rel_b = self._note(tmp_path, "No Ticker Co", "B.NS")
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities (name, entity_type, ticker, file_path) VALUES (?,?,?,?)",
                [("Null Co", "company", "A.NS", rel_a), ("No Ticker Co", "company", "B.NS", rel_b)],
            )
            conn.commit()
            conn.close()

            r = checker.check_note_ticker_sync()
            assert r["errors"] == 0  # null note ticker and the body line never count


# ===========================================================================
# S7 (sql_read_path_followups_2026_12_12) — batched edge-expectation parity
# ===========================================================================


class TestS7ExpectedEdgeCounts:
    """The batched expectation map must equal the per-type method for
    every registry shape: plain counts, the invested_in forced kinds, a
    spec kind pair, and zero-count etypes (absent from the GROUP BY, so
    callers read ``.get(etype, 0)``)."""

    def test_batch_equals_per_type(self, tmp_path):
        from helpers.graph.query import EDGE_REGISTRY

        with _make_rich_db(tmp_path) as (db_path, checker):
            conn = sqlite3.connect(db_path)
            conn.executemany(
                "INSERT INTO entities VALUES (?,?,?,?,?,?)",
                [
                    ("Alpha", "company", "x", "Alpha", "X", "A.NS"),
                    ("Beta", "company", "x", "Beta", "X", "B.NS"),
                    ("Hldr", "institution", "x", "Hldr", "X", None),
                    ("Kmp", "person", "x", "Kmp", "X", None),
                ],
            )
            conn.executemany(
                "INSERT INTO graph_edges VALUES (?,?,?,?,?,?)",
                [
                    ("Alpha", "Beta", "same_group", None, None, "{}"),
                    ("Alpha", "Beta", "competes_with", None, None, "{}"),
                    # invested_in forced kinds admit institution AND person
                    # holders despite any singular spec kinds (2026-11-03).
                    ("Hldr", "Alpha", "invested_in", None, None, "{}"),
                    ("Kmp", "Alpha", "invested_in", None, None, "{}"),
                    ("Alpha", "Beta", "supplier_to", None, None, "{}"),
                    ("Alpha", "Beta", "ghost_type", None, None, "{}"),
                ],
            )
            conn.commit()
            conn.close()

            per_type = {e: checker._expected_edge_count(e, s) for e, s in EDGE_REGISTRY.items()}
            batched = checker._expected_edge_counts(EDGE_REGISTRY)
            assert {e: batched.get(e, 0) for e in per_type} == per_type
            assert set(batched) <= set(per_type), "no spurious keys"
            assert per_type["invested_in"] == 2  # institution + person holders
            assert batched.get("co_mentioned_in", 0) == 0  # zero-count → default

    def test_batch_empty_store_gives_empty_map(self, tmp_path):
        from helpers.graph.query import EDGE_REGISTRY

        with _make_rich_db(tmp_path) as (_, checker):
            assert checker._expected_edge_counts(EDGE_REGISTRY) == {}
