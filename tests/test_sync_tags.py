"""Tests for helpers/core/sync_tags.py — sector_classification derivation (E5a).

E5a makes the note's sector/* tag the single source of truth for sector:
sync_tags.py now also UPDATEs entities.sector_classification from the tag,
eliminating drift between the column and the entity_tags table.

These tests seed a minimal DB + note files under tmp_path, run sync_tags.main()
with --db, and assert the column is derived correctly.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


from helpers.maintenance.migrate_to_graph_edges import (  # noqa: E402
    ENTITIES_DDL,
    HYPER_EDGES_DDL,
    HYPER_INCIDENCES_DDL,
)
from helpers.validators.static_checks import CANONICAL_SECTORS  # noqa: E402
import helpers.core.sync_tags as sync_tags  # noqa: E402


pytestmark = [pytest.mark.integration]


def _note_with_sector(sector_tag: str, title: str = "Test Co") -> str:
    """A minimal note whose YAML front matter carries one sector/* tag."""
    return (
        "---\n"
        f"title: {title}\n"
        "type: company\n"
        "tags:\n"
        "- entity_type/company\n"
        f"- {sector_tag}\n"
        "---\n"
        f"# {title}\n\n"
        "Line one of real content.\n"
        "Line two of real content.\n"
    )


def _seed_db(db_path: Path, rows: list[tuple]) -> None:
    """Create entities table + insert (name, entity_type, file_path,
    sector_classification) rows. The hyper tables come too: the apply-mode
    sweep writes sector membership into the incidence store (D17 residual,
    2026-10-27 Zetwerk orphan)."""
    conn = sqlite3.connect(db_path)
    conn.execute(ENTITIES_DDL)
    conn.execute(HYPER_EDGES_DDL)
    conn.execute(HYPER_INCIDENCES_DDL)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entity_tags ("
        "  entity_name TEXT NOT NULL, tag TEXT NOT NULL, "
        "  PRIMARY KEY (entity_name, tag),"
        "  FOREIGN KEY (entity_name) REFERENCES entities(name)"
        "    ON DELETE CASCADE ON UPDATE CASCADE)"
    )
    conn.executemany(
        "INSERT INTO entities (name, entity_type, file_path, sector_classification) "
        "VALUES (?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


def _run_sync(db_path: Path, *extra: str) -> int:
    """Invoke sync_tags.main() with --db pointing at db_path."""
    return sync_tags.main(["--db", str(db_path), *extra])


def test_sync_tags_dry_run_default_writes_nothing(tmp_path, monkeypatch):
    """Guard unification (shared_routines_cli_guards W2): sync_tags mutates
    entity_tags/sector_classification, so the default is a dry-run report —
    writes require --apply."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    note_dir = tmp_path / "findata" / "Companies" / "Banking"
    note_dir.mkdir(parents=True)
    (note_dir / "Dry_Co.md").write_text(_note_with_sector("sector/banking", "Dry Co"))

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [("Dry Co", "company", "findata/Companies/Banking/Dry_Co.md", "StaleValue")],
    )

    rc = _run_sync(db_path)  # bare: the dry-run default under test
    assert rc == 0

    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?", ("Dry Co",)
    ).fetchone()[0]
    tags = conn.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0]
    conn.close()
    assert val == "StaleValue", "dry-run must not touch sector_classification"
    assert tags == 0, "dry-run must not populate entity_tags"

    # ...and --apply performs the write.
    rc = _run_sync(db_path, "--apply")
    assert rc == 0
    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?", ("Dry Co",)
    ).fetchone()[0]
    tags = conn.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0]
    conn.close()
    assert val == "Banking"
    assert tags > 0


def test_sync_tags_updates_sector_classification_from_note_tag(tmp_path, monkeypatch):
    """E5a: an entity whose sector_classification column is stale gets updated
    to match its note's sector/* tag."""
    # Repoint _REPO_ROOT so file_path resolves under tmp_path.
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    note_dir = tmp_path / "findata" / "Companies" / "Banking"
    note_dir.mkdir(parents=True)
    note_path = note_dir / "Stale_Co.md"
    note_path.write_text(_note_with_sector("sector/banking", "Stale Co"))

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [
            (
                "Stale Co",
                "company",
                "findata/Companies/Banking/Stale_Co.md",
                "StaleValue",
            )
        ],
    )

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?", ("Stale Co",)
    ).fetchone()[0]
    conn.close()
    assert val == "Banking", f"expected Banking, got {val!r}"


def test_sync_tags_skips_unchanged_sectors(tmp_path, monkeypatch):
    """E5a: when the column already matches the note's tag, the UPDATE is a
    no-op (IS NOT ? skips matching rows). Verifies the non-destructive design."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    note_dir = tmp_path / "findata" / "Companies" / "Banking"
    note_dir.mkdir(parents=True)
    (note_dir / "Good_Co.md").write_text(_note_with_sector("sector/banking", "Good Co"))

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [("Good Co", "company", "findata/Companies/Banking/Good_Co.md", "Banking")],
    )

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    # Value unchanged.
    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?", ("Good Co",)
    ).fetchone()[0]
    conn.close()
    assert val == "Banking"


@pytest.mark.parametrize("canonical", sorted(CANONICAL_SECTORS))
def test_sync_tags_maps_all_canonical_sectors(canonical, tmp_path, monkeypatch):
    """E5a: every one of the 42 canonical sectors round-trips correctly:
    PascalCase -> sector/<lowercase> tag -> back to PascalCase column value.
    Guards against a missing or mistyped entry in the reverse map."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    slug = canonical.lower()
    note_dir = tmp_path / "findata" / "Companies" / canonical
    note_dir.mkdir(parents=True)
    safe_name = f"Co_{slug}"
    (note_dir / f"{safe_name}.md").write_text(
        _note_with_sector(f"sector/{slug}", safe_name.replace("_", " "))
    )

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [
            (
                safe_name.replace("_", " "),
                "company",
                f"findata/Companies/{canonical}/{safe_name}.md",
                None,
            )
        ],
    )

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?",
        (safe_name.replace("_", " "),),
    ).fetchone()[0]
    conn.close()
    assert val == canonical, f"slug {slug!r} mapped to {val!r}, expected {canonical!r}"


def test_sync_tags_writes_sector_membership_from_note_tag(tmp_path, monkeypatch):
    """D17 residual (2026-10-27 Zetwerk orphan): the incidence store is
    canonical membership, so a company whose note carries a sector/* tag
    gains its hyperedge incidence at sync — even when sector_classification
    already matches (the column UPDATE no-ops; the membership write must
    not). Edge-level source_ref is preserved: this sweep traverses every
    sector roster and must not restamp edges it didn't author."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    note_dir = tmp_path / "findata" / "Companies" / "Banking"
    note_dir.mkdir(parents=True)
    (note_dir / "Mem_Co.md").write_text(_note_with_sector("sector/banking", "Mem Co"))

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [("Mem Co", "company", "findata/Companies/Banking/Mem_Co.md", "Banking")],
    )
    # A pre-existing roster authored by derive — the sweep must not restamp it.
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO hyper_edges (edge_type, label, source_ref) "
        "VALUES ('sector', 'Banking', 'derive:hyperedges:part_of')"
    )
    conn.commit()
    conn.close()

    assert _run_sync(db_path, "--apply") == 0

    conn = sqlite3.connect(db_path)
    inc = conn.execute(
        "SELECT hi.entity_name FROM hyper_incidences hi "
        "JOIN hyper_edges he ON he.id = hi.edge_id "
        "WHERE he.edge_type='sector' AND he.label='Banking'"
    ).fetchall()
    ref = conn.execute(
        "SELECT source_ref FROM hyper_edges WHERE edge_type='sector' AND label='Banking'"
    ).fetchone()[0]
    n = conn.execute(
        "SELECT json_extract(properties, '$.n_members') FROM hyper_edges "
        "WHERE edge_type='sector' AND label='Banking'"
    ).fetchone()[0]
    conn.close()
    assert inc == [("Mem Co",)]
    assert ref == "derive:hyperedges:part_of", "bulk sweep must not restamp rosters"
    assert n == 1

    # Idempotent: a second sync adds nothing.
    assert _run_sync(db_path, "--apply") == 0
    conn = sqlite3.connect(db_path)
    cnt = conn.execute(
        "SELECT COUNT(*) FROM hyper_incidences hi "
        "JOIN hyper_edges he ON he.id = hi.edge_id "
        "WHERE he.edge_type='sector' AND he.label='Banking'"
    ).fetchone()[0]
    conn.close()
    assert cnt == 1


def test_sync_tags_leaves_entities_without_notes_unchanged(tmp_path, monkeypatch):
    """E5a: entities with no file_path (e.g. sector-entities themselves) keep
    their existing sector_classification — non-destructive on missing notes."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    db_path = tmp_path / "test.db"
    # A sector-entity with no file_path and a pre-existing column value.
    _seed_db(db_path, [("Banking", "sector", None, None)])

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?", ("Banking",)
    ).fetchone()[0]
    conn.close()
    # Unchanged — no note to derive from.
    assert val is None


def test_sync_tags_skips_sector_entities_with_self_referential_tag(tmp_path, monkeypatch):
    """E5a: sector_classification is only derived for COMPANIES. A sector
    entity whose note carries a sector/<self> tag (e.g. the Automotive sector
    note tags itself sector/automotive) must NOT get sector_classification
    populated — the field classifies companies into sectors, not sectors into
    themselves. Without this guard, every sector entity ends up with a self-
    referential sector_classification, inflating sector member counts."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    # A sector note that tags itself sector/automotive (as the real notes do).
    note_dir = tmp_path / "findata" / "Sectors"
    note_dir.mkdir(parents=True)
    (note_dir / "Automotive.md").write_text(
        "---\n"
        "title: Automotive\n"
        "type: sector\n"
        "tags:\n"
        "- entity_type/sector\n"
        "- sector/automotive\n"
        "---\n"
        "# Automotive\n\n"
        "Sector overview line one.\n"
        "Sector overview line two.\n"
    )

    db_path = tmp_path / "test.db"
    # Sector entity with a file_path and NULL sector_classification.
    _seed_db(
        db_path,
        [("Automotive", "sector", "findata/Sectors/Automotive.md", None)],
    )

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    conn = sqlite3.connect(db_path)
    val = conn.execute(
        "SELECT sector_classification FROM entities WHERE name = ?",
        ("Automotive",),
    ).fetchone()[0]
    conn.close()
    # Still NULL — the company guard prevented self-referential population.
    assert val is None, f"sector entity got sector_classification={val!r}"


# --------------------------------------------------------------------------- #
# C1 regression guard (D3, 2026-07-30)                                        #
# --------------------------------------------------------------------------- #
# findata_corpus_audit.md C1: the geography/business_model/risk_investment/
# investment_theme namespaces were read from YAML but silently DROPPED by
# sync_tags.py's ALLOWED_CATEGORIES allowlist — ~3,100 tags invisible to every
# entity_tags query. This test pins that all four namespaces are admitted, so a
# future narrowing of ALLOWED_CATEGORIES fails loudly here instead of recurring
# silently for months (as C1 did).

_DROPPED_NAMESPACE_TAGS = [
    "risk_investment/growth",
    "business_model/b2b",
    "geography/india",
    "investment_theme/renewable_energy",
]


def test_sync_tags_admits_previously_dropped_namespaces(tmp_path, monkeypatch):
    """D3/C1: tags in the four previously-dropped namespaces must be mirrored
    into entity_tags, not dropped by ALLOWED_CATEGORIES."""
    monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)

    note_dir = tmp_path / "findata" / "Companies" / "Renewables"
    note_dir.mkdir(parents=True)
    note_path = note_dir / "Tagged_Co.md"
    # Build a note carrying one tag from each previously-dropped namespace.
    tag_lines = "\n".join(f"- {t}" for t in _DROPPED_NAMESPACE_TAGS)
    note_path.write_text(
        "---\n"
        "title: Tagged Co\n"
        "type: company\n"
        "tags:\n"
        "- entity_type/company\n"
        "- sector/renewables\n"
        f"{tag_lines}\n"
        "---\n"
        "# Tagged Co\n\n"
        "Line one of real content.\n"
        "Line two of real content.\n"
    )

    db_path = tmp_path / "test.db"
    _seed_db(
        db_path,
        [("Tagged Co", "company", "findata/Companies/Renewables/Tagged_Co.md", None)],
    )

    rc = _run_sync(db_path, "--apply")
    assert rc == 0

    conn = sqlite3.connect(db_path)
    synced = {
        row[0]
        for row in conn.execute("SELECT tag FROM entity_tags WHERE entity_name = ?", ("Tagged Co",))
    }
    conn.close()

    missing = [t for t in _DROPPED_NAMESPACE_TAGS if t not in synced]
    assert not missing, (
        f"ALLOWED_CATEGORIES dropped these tags (C1 regression): {missing}. Got: {sorted(synced)}"
    )


def test_sync_tags_allowed_categories_covers_all_four_d3_namespaces():
    """D3/C1: static guard. If someone narrows ALLOWED_CATEGORIES, this fails
    at import time of the test rather than after a silent data loss."""
    for ns in ("geography", "business_model", "risk_investment", "investment_theme"):
        assert ns in sync_tags.ALLOWED_CATEGORIES, (
            f"{ns!r} missing from ALLOWED_CATEGORIES — re-introduces C1 tag-drop"
        )


# ---------------------------------------------------------------------------
# allowed_tags — direct unit tests
# ---------------------------------------------------------------------------
def test_allowed_tags_filters_disallowed_category():
    """Tags without a known category prefix are excluded."""
    tags = ["entity_type/company", "random/thing", "sector/India"]
    result = sync_tags.allowed_tags(tags)
    assert "entity_type/company" in result
    assert "sector/India" in result
    assert "random/thing" not in result


def test_allowed_tags_requires_slash():
    """Tags without a slash are excluded even if category is known."""
    tags = ["entity_type", "sector/India"]
    result = sync_tags.allowed_tags(tags)
    assert "entity_type" not in result
    assert "sector/India" in result


def test_allowed_tags_strips_whitespace():
    """Leading/trailing whitespace is stripped."""
    tags = ["  entity_type/company  ", "  market_cap/Large"]
    result = sync_tags.allowed_tags(tags)
    assert "entity_type/company" in result
    assert "market_cap/Large" in result


def test_allowed_tags_empty_input():
    """Empty list returns empty list."""
    assert sync_tags.allowed_tags([]) == []


def test_allowed_tags_all_valid():
    """All valid tags pass through."""
    tags = [
        "entity_type/company",
        "sector/Banking",
        "market_cap/Large",
        "geography/India",
    ]
    result = sync_tags.allowed_tags(tags)
    assert len(result) == 4


# --- note_tags (newsletter_notes_adoption S4) --------------------------------


def _newsletter_note(tags: list[str]) -> str:
    tag_lines = "\n".join(f"- {t}" for t in tags)
    return f"---\ntype: newsletter\ntags:\n{tag_lines}\n---\n# Ed\nbody\n"


class TestNoteTags:
    def test_rebuilt_from_source_trees(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        chatter = tmp_path / "findata" / "The_Chatter"
        chatter.mkdir(parents=True)
        (chatter / "Ed_One.md").write_text(
            _newsletter_note(["series/the_chatter", "publisher/zerodha", "company/x_co"])
        )
        (chatter / "image_map.md").write_text("chrome\n")  # skipped

        db_path = tmp_path / "test.db"
        _seed_db(db_path, [])
        assert _run_sync(db_path, "--apply") == 0

        rows = sqlite3.connect(db_path).execute("SELECT tag FROM note_tags ORDER BY tag").fetchall()
        assert rows == [
            ("company/x_co",),
            ("publisher/zerodha",),
            ("series/the_chatter",),
        ]

    def test_only_whitelisted_namespaces_mirrored(self, tmp_path, monkeypatch):
        # entity_type/company is valid YAML on any note, but note_tags
        # mirrors only the source vocabulary (series/publisher/company).
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        chatter = tmp_path / "findata" / "The_Chatter"
        chatter.mkdir(parents=True)
        (chatter / "Ed.md").write_text(
            _newsletter_note(["series/the_chatter", "entity_type/company", "mystery/tag"])
        )
        db_path = tmp_path / "test.db"
        _seed_db(db_path, [])
        _run_sync(db_path, "--apply")
        rows = sqlite3.connect(db_path).execute("SELECT tag FROM note_tags").fetchall()
        assert rows == [("series/the_chatter",)]

    def test_full_rebuild_drops_stale_rows(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        chatter = tmp_path / "findata" / "The_Chatter"
        chatter.mkdir(parents=True)
        note = chatter / "Ed.md"
        note.write_text(_newsletter_note(["series/the_chatter"]))
        db_path = tmp_path / "test.db"
        _seed_db(db_path, [])
        _run_sync(db_path, "--apply")
        # Tag removed from the note -> next sync must drop the row.
        note.write_text(_newsletter_note(["publisher/zerodha"]))
        _run_sync(db_path, "--apply")
        rows = sqlite3.connect(db_path).execute("SELECT tag FROM note_tags").fetchall()
        assert rows == [("publisher/zerodha",)]


# --------------------------------------------------------------------------- #
# Country layer C2: company geography vocabulary whitelist (A3 activation)     #
# --------------------------------------------------------------------------- #
class TestCompanyGeoWhitelist:
    def test_company_slop_dropped(self):
        assert sync_tags.company_geo_violations(
            "company", ["geography/india", "geography/global"]
        ) == ["geography/global"]
        assert sync_tags.company_geo_violations("company", ["geography/domestic_focused"]) == [
            "geography/domestic_focused"
        ]

    def test_company_country_values_pass(self):
        assert (
            sync_tags.company_geo_violations("company", ["geography/india", "geography/uk"]) == []
        )
        assert (
            sync_tags.company_geo_violations("company", ["geography/usa", "sector/banking"]) == []
        )

    def test_sector_notes_exempt(self):
        """Sector geography tags describe coverage — global is legitimate there."""
        assert sync_tags.company_geo_violations("sector", ["geography/global"]) == []
        assert sync_tags.company_geo_violations("super_sector", ["geography/global"]) == []


# --------------------------------------------------------------------------- #
# D7: authored `subsector:` named-field mirror (company_subsector_authored_lane)
# --------------------------------------------------------------------------- #
class TestAuthoredSubsectorMirror:
    @staticmethod
    def _seed(db_path: Path, note: str, name: str = "Acme", rel: str = "Companies/X/Acme.md"):
        note_path = db_path.parent / rel
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text(note)
        _seed_db(db_path, [(name, "company", rel, None)])

    def test_named_field_mirrors_to_subsector_slug(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        db = tmp_path / "research.db"
        self._seed(
            db,
            "---\ntitle: Acme\ntype: company\nsubsector: Apparel_Retail\n"
            "tags:\n- entity_type/company\n- sector/consumer\n---\n# Acme\n",
        )
        assert _run_sync(db, "--apply") == 0
        conn = sqlite3.connect(db)
        tags = {r[0] for r in conn.execute("select tag from entity_tags where entity_name='Acme'")}
        conn.close()
        assert "subsector/apparel_retail" in tags  # slug mirrors derive normalization

    def test_hand_spacing_normalized(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        db = tmp_path / "research.db"
        self._seed(
            db,
            "---\ntitle: Acme\ntype: company\nsubsector: apparel retail\n"
            "tags:\n- entity_type/company\n---\n# Acme\n",
        )
        assert _run_sync(db, "--apply") == 0
        conn = sqlite3.connect(db)
        tags = {r[0] for r in conn.execute("select tag from entity_tags where entity_name='Acme'")}
        conn.close()
        assert "subsector/apparel_retail" in tags

    def test_absent_and_null_add_no_row(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        db = tmp_path / "research.db"
        self._seed(
            db,
            "---\ntitle: Acme\ntype: company\nsubsector: null\n"
            "tags:\n- entity_type/company\n---\n# Acme\n",
            rel="Companies/X/Acme.md",
        )
        assert _run_sync(db, "--apply") == 0
        conn = sqlite3.connect(db)
        tags = {r[0] for r in conn.execute("select tag from entity_tags where entity_name='Acme'")}
        conn.close()
        assert not any(t.startswith("subsector/") for t in tags)

    def test_non_company_note_ignored(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sync_tags, "_REPO_ROOT", tmp_path)
        db = tmp_path / "research.db"
        note = (
            "---\ntitle: Agri\ntype: sector\nsubsector: Apparel_Retail\n"
            "tags:\n- entity_type/sector\n---\n# Agri\n"
        )
        p = tmp_path / "Sectors/Agri.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(note)
        _seed_db(db, [("Agri", "sector", "Sectors/Agri.md", None)])
        assert _run_sync(db, "--apply") == 0
        conn = sqlite3.connect(db)
        tags = {r[0] for r in conn.execute("select tag from entity_tags where entity_name='Agri'")}
        conn.close()
        assert not any(t.startswith("subsector/") for t in tags)


class TestEnrichFrontmatterPreservesAuthoredField:
    """D7 discipline pin: metrics-rebuild must not drop an operator-authored
    `subsector:` line — `_update_frontmatter` is surgical by design."""

    def test_update_industry_keeps_subsector(self):
        from helpers.maintenance.enrich_from_yfinance import _update_frontmatter

        note = (
            "---\ntitle: Acme\ntype: company\nsector: Consumer\n"
            "industry: Auto Parts\nsubsector: Apparel_Retail\nticker: ACME\n---\n# Acme\n"
        )
        out = _update_frontmatter(note, "Internet Retail")
        assert "subsector: Apparel_Retail" in out
        assert "industry: Internet Retail" in out
        assert "subsector" not in out.replace("subsector: Apparel_Retail", "")


class _CountingDuckDBConn:
    """Delegate to a raw DuckDB connection but count execute() statements.

    ``raw`` makes ``_is_duckdb_conn`` recognise the proxy — the same duck
    type shape the repo's own connection proxies expose.
    """

    def __init__(self, raw) -> None:
        self.raw = raw
        self.statements: list[str] = []
        self.batches: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.statements.append(sql)
        return self.raw.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        self.batches.append(sql)
        return self.raw.executemany(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.raw, name)


def test_duckdb_bulk_insert_is_one_statement_and_duplicate_safe():
    """DuckDB write shape (proposal sync_tags_duckdb_setbased S1): the
    7,431-row tag insert used to be 7,431 executemany statements (13.8 s).
    It must be one INSERT SELECT, with OR IGNORE's duplicate tolerance."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE entity_tags (entity_name VARCHAR, tag VARCHAR, "
        "PRIMARY KEY (entity_name, tag))"
    )
    wrapped = _CountingDuckDBConn(con)
    sync_tags._bulk_insert(
        wrapped,
        "entity_tags",
        ("entity_name", "tag"),
        [("A", "sector/x"), ("A", "sector/x"), ("B", "sector/y")],
    )
    assert con.execute("SELECT entity_name, tag FROM entity_tags ORDER BY 1, 2").fetchall() == [
        ("A", "sector/x"),
        ("B", "sector/y"),
    ]
    assert len(wrapped.statements) == 1
    assert not wrapped.batches
    assert "SELECT DISTINCT" in wrapped.statements[0]


def test_duckdb_sector_sweep_is_one_update_and_skips_matching_rows():
    """DuckDB write shape (S2): 1,216 per-company UPDATEs (8.4 s) must be
    one UPDATE ... FROM, still skipping rows whose value already matches."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE entities (name VARCHAR, sector_classification VARCHAR)")
    con.execute(
        "INSERT INTO entities VALUES ('Alpha', NULL), ('Beta', 'Automotive'), ('Gamma', 'Old')"
    )
    wrapped = _CountingDuckDBConn(con)
    changed = sync_tags._apply_sector_updates(
        wrapped, [("Automotive", "Alpha"), ("Automotive", "Beta"), ("Energy", "Gamma")]
    )
    assert changed == 2  # Beta was already correct — IS DISTINCT FROM guard
    assert con.execute(
        "SELECT name, sector_classification FROM entities ORDER BY name"
    ).fetchall() == [
        ("Alpha", "Automotive"),
        ("Beta", "Automotive"),
        ("Gamma", "Energy"),
    ]
    assert len(wrapped.statements) == 1
    assert not wrapped.batches
    assert "UPDATE entities SET" in wrapped.statements[0]


def test_wire_sector_sweep_takes_plain_per_row_updates(monkeypatch):
    """The quack wire has no UPDATE..FROM plan ("PlanUpdate not
    implemented", 2026-12-17 sync_tags crash on the served store): a wire
    conn must take plain single-table per-row UPDATEs (which the wire
    supports), keeping the IS DISTINCT FROM guard."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE entities (name VARCHAR, sector_classification VARCHAR)")
    con.execute("INSERT INTO entities VALUES ('Alpha', NULL), ('Beta', 'Automotive')")
    monkeypatch.setattr(sync_tags, "on_wire", lambda _conn: True)
    changed = sync_tags._apply_sector_updates(
        con, [("Automotive", "Alpha"), ("Automotive", "Beta")]
    )
    assert changed == 1  # Beta already matched — guard skipped it
    assert con.execute(
        "SELECT name, sector_classification FROM entities ORDER BY name"
    ).fetchall() == [
        ("Alpha", "Automotive"),
        ("Beta", "Automotive"),
    ]


def test_wire_membership_sweep_takes_plain_param_writes(monkeypatch):
    """The wire cannot plan statements against a client-registered
    relation, so on a wire conn the D17 membership sweep must take the
    per-pair SELECT-guard + VALUES INSERT path — and keep the idempotence
    contract (existing incidences are not re-added)."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type VARCHAR, "
        "label VARCHAR, source_ref VARCHAR, properties VARCHAR)"
    )
    con.execute(
        "CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name VARCHAR, "
        "valid_from DATE, valid_to DATE, PRIMARY KEY (edge_id, entity_name))"
    )
    con.execute("INSERT INTO hyper_edges VALUES (1, 'part_of_sector', 'Retail', 'x', '{}')")
    con.execute("INSERT INTO hyper_incidences VALUES (1, 'Alpha', NULL, NULL)")
    monkeypatch.setattr(sync_tags, "on_wire", lambda _conn: True)
    monkeypatch.setattr(sync_tags, "SECTOR_HYPER_TYPE", "part_of_sector")
    added = sync_tags._bulk_put_sector_membership(
        con, [("Retail", "Alpha"), ("Retail", "Beta")]
    )
    assert added == 1  # Alpha exists — skipped; Beta inserted
    rows = con.execute(
        "SELECT entity_name FROM hyper_incidences ORDER BY entity_name"
    ).fetchall()
    assert rows == [("Alpha",), ("Beta",)]


def test_unregister_failure_never_masks_the_write_error():
    """A failing statement aborts the transaction, so the finally-block
    unregister used to raise 'Current transaction is aborted' and bury the
    real error. The cleanup must be best-effort."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE entity_tags (entity_name VARCHAR, tag VARCHAR)")
    wrapped = _CountingDuckDBConn(con)

    class _ExplodingUnregister:
        def __getattr__(self, name):
            return getattr(wrapped, name)

        def register(self, *a, **k):
            return wrapped.register(*a, **k)

        def unregister(self, *a, **k):
            raise RuntimeError("Current transaction is aborted (please ROLLBACK)")

    sync_tags._bulk_insert(
        _ExplodingUnregister(),
        "entity_tags",
        ("entity_name", "tag"),
        [("A", "sector/x")],
    )  # the INSERT error path is what matters; here the happy path must
    # simply survive an unregister that throws
    assert con.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0] == 1


def test_duckdb_membership_sweep_is_batched():
    """D17 sweep (S4): 1,216 per-company edge lookups + incidence INSERTs
    cost 7.57 s on the scratch store; the batch path must issue ONE
    incidence INSERT and keep the idempotence / added-count contract."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type VARCHAR, "
        "label VARCHAR, source_ref VARCHAR, properties VARCHAR)"
    )
    con.execute(
        "CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name VARCHAR, "
        "valid_from DATE, valid_to DATE, PRIMARY KEY (edge_id, entity_name))"
    )
    con.execute(
        "INSERT INTO hyper_edges VALUES (1, ?, 'Automotive', 'x', '{}'), "
        "(2, ?, 'Energy', 'x', '{}')",
        (sync_tags.SECTOR_HYPER_TYPE, sync_tags.SECTOR_HYPER_TYPE),
    )
    con.execute("INSERT INTO hyper_incidences VALUES (1, 'Beta', NULL, NULL)")
    wrapped = _CountingDuckDBConn(con)
    added = sync_tags._bulk_put_sector_membership(
        wrapped,
        [("Automotive", "Alpha"), ("Automotive", "Beta"), ("Energy", "Gamma")],
    )
    assert added == 2
    assert con.execute(
        "SELECT edge_id, entity_name FROM hyper_incidences ORDER BY 1, 2"
    ).fetchall() == [(1, "Alpha"), (1, "Beta"), (2, "Gamma")]
    assert not wrapped.batches
    assert (
        sum(s.startswith("INSERT OR IGNORE INTO hyper_incidences") for s in wrapped.statements) == 1
    )
