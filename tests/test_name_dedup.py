"""Entity-name dedup tests (entity_name_dedup proposal S1/S2/S4).

Toy-graph fixture: variant clusters, a listed entity, a footnote
variant, an exact-duplicate pair for the collapse accounting. Every
function takes an injected connection — the live census path uses the
house connect; tests never touch memory/research.db.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from helpers.graph import name_dedup as nd
from helpers.core import entity_identity as ei


@pytest.fixture()
def con(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(tmp_path / "g.db")
    conn.execute(
        "CREATE TABLE entities ("
        " name TEXT PRIMARY KEY, entity_type TEXT NOT NULL,"
        " normalized_name TEXT, file_path TEXT)"
    )
    conn.execute(
        "CREATE TABLE graph_edges ("
        " id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES entities(name),"
        " target TEXT NOT NULL REFERENCES entities(name), edge_type TEXT,"
        " weight REAL, properties TEXT, valid_from TEXT, valid_to TEXT,"
        " source_ref TEXT, symmetric INTEGER, created_at TEXT,"
        " agent_id TEXT, source_tier TEXT)"
    )
    conn.execute("PRAGMA foreign_keys=ON")
    entities = [
        ("Cholamandalam FH", "company", "Cholamandalam_FH", None),
        ("E.I.D.Parry (India)", "company", "EIDParry_India", None),
        ("E.I.D.PARRY (INDIA)", "company", "EIDPARRY_INDIA", None),
        ("E.I.D. Parry (India)", "company", "EID_Parry_India", None),
        ("HDFC Bank", "company", "HDFC_Bank", None),
        ("HDFC Bank**", "company", "HDFC_Bank", None),
        ("HDFC Bank*", "company", "HDFC_Bank", None),
        ("Acme", "company", "Acme", None),
        ("Beta", "company", "Beta", None),
        ("HDFC Securities", "company", "HDFC_Securities", None),
        ("NIFTY 50", "index", "NIFTY_50", None),
        ("NIFTY 100", "index", "NIFTY_100", None),
        ("somewhere", "other", "somewhere", None),
    ]
    conn.executemany("INSERT INTO entities VALUES (?, ?, ?, ?)", entities)
    rows = [
        # Chola/Parry shape: relation scattered across 3 Parry variants
        ("Cholamandalam FH", "E.I.D.Parry (India)", "supplier_to", "vigil:rpt:A", 0),
        ("Cholamandalam FH", "E.I.D.PARRY (INDIA)", "same_group", "vigil:rpt:A", 1),
        ("Cholamandalam FH", "E.I.D. Parry (India)", "same_group", "vigil:rpt:B", 1),
        # listed entity + footnote variant of it (footnote must not win)
        ("HDFC Bank", "NIFTY 50", "listed_on_index", "derive:indices", 0),
        ("HDFC Bank**", "NIFTY 50", "listed_on_index", "derive:indices", 0),
        ("HDFC Bank*", "somewhere", "same_group", "vigil:rpt:C", 1),
        # exact-duplicate pair for the S2 collapse accounting
        ("Acme", "Beta", "jv_with", "extract:x", 0),
        ("Acme", "Beta", "jv_with", "extract:x", 0),
        # distinct entities that must NEVER cluster
        ("HDFC Bank", "HDFC Securities", "competes_with", "hand", 1),
    ]
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref, symmetric)"
        " VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    yield conn
    conn.close()


def test_normalise_folds_case_punct_footnotes():
    assert nd.normalise("E.I.D.PARRY (INDIA)") == nd.normalise("e.i.d. parry india")
    assert nd.normalise("BNP Paribas Bank**") == nd.normalise("BNP Paribas Bank")
    # camelCase splits (the resolver's compound-join rule, now shared):
    # "IndianOil" == "Indian Oil" — glued compounds fold
    assert nd.normalise("IndianOil - Adani Gas") == "indian oil adani gas"
    assert nd.normalise("NetwebTechnologiesIndia") == nd.normalise("Netweb Technologies India")
    assert nd.normalise("McDonald's") == nd.normalise("McDonalds")  # apostrophe
    assert nd.normalise("Systèmes") == nd.normalise("Systemes")  # de-accent
    # deliberately NOT fuzzy: these stay apart
    assert nd.normalise("HDFC Bank") != nd.normalise("HDFC Securities")


def test_canonical_rule_listing_beats_degree_footnote_never_wins(con):
    names, degree, listed = nd._load_graph(con)
    parry = [n for n in names if "Parry" in n or "PARRY" in n]
    canon = nd.canonical_of(sorted(parry), degree, listed)
    # no listed hit in the cluster -> highest degree wins ("E.I.D.Parry
    # (India)" carries 2 rows); footnote forms are ineligible anyway
    assert canon in {"E.I.D.Parry (India)", "E.I.D.PARRY (INDIA)"}
    assert not nd.is_footnote_variant(canon)
    # a listed name beats a higher-degree non-listed sibling
    cluster = ["HDFC Bank*", "HDFC Bank**", "HDFC Bank"]
    assert nd.canonical_of(cluster, degree, listed) == "HDFC Bank"


def test_census_clusters_and_report_only_transpositions(con):
    cen = nd.census(con)
    keys = {c["key"] for c in cen["clusters"]}
    # name_key_letter_run_collapse S1: the 'e i d' letter run joins to 'eid'.
    assert "eid parry india" in keys
    hdfc = next(c for c in cen["clusters"] if c["key"] == "hdfc bank")
    assert hdfc["listed_hit"] is True
    assert hdfc["canonical"] == "HDFC Bank"
    # distinct entities are not a cluster
    assert "hdfc securities" not in keys
    # every reported cluster has a footnote-free canonical
    assert all(not nd.is_footnote_variant(c["canonical"]) for c in cen["clusters"])


def test_plan_write_and_apply(con, tmp_path: Path):
    plan = tmp_path / "plan.txt"
    cen = nd.census(con)
    cen["transpositions"] = []
    nd.write_plan(cen, plan)
    text = plan.read_text(encoding="utf-8")
    assert "-> fold" in text and "DRY-RUN artifact" in text
    # gated: no --yes, no write
    with pytest.raises(SystemExit, match="gated"):
        nd.apply_plan(con, plan, yes=False)
    res = nd.apply_plan(con, plan, yes=True)
    assert res["zero_loss_ok"] is True
    # all Parry variants folded to one canonical name
    left = {
        r[0]
        for r in con.execute(
            "SELECT target FROM graph_edges WHERE target LIKE '%Parry%' OR target LIKE '%PARRY%'"
        ).fetchall()
    }
    assert len(left) == 1
    # the exact-duplicate Acme/Beta pair collapsed to one row
    n = con.execute(
        "SELECT COUNT(*) FROM graph_edges WHERE source='Acme' AND target='Beta'"
    ).fetchone()[0]
    assert n == 1 and res["duplicate_rows_removed"] >= 1
    # registry fold: variant entity rows are gone, canonicals remain
    assert res["entities_folded"] >= 3  # two Parry variants + HDFC footnotes
    assert con.execute("SELECT COUNT(*) FROM entities WHERE name LIKE '%parry%'").fetchone()[0] == 1
    assert (
        con.execute("SELECT COUNT(*) FROM entities WHERE name LIKE 'HDFC Bank%'").fetchone()[0] == 1
    )
    # post-apply census: the folded clusters are gone
    assert all("parry" not in c["key"] for c in nd.census(con)["clusters"])


def test_apply_extends_ledger_and_survives_replan(con, tmp_path: Path):
    """S2 EXTENDS the append-only fold ledger — never replaces it.

    2026-10-16 ruling. ``--plan`` regenerates the plan artifact after a
    merge and empties it to headers, which would otherwise silently drop
    the fold map every writer consults (``entity_identity.fold_registry``
    promises a signed fold routes old spellings to the canonical
    *forever*). The ledger is the durable half."""
    plan = tmp_path / "plan.txt"
    ledger = tmp_path / "fold_ledger.jsonl"
    cen = nd.census(con)
    cen["transpositions"] = []
    nd.write_plan(cen, plan)
    res = nd.apply_plan(con, plan, yes=True, ledger_path=ledger)
    assert res["fold_ledger_appended"] == res["variants_folded"] > 0
    assert Path(res["fold_ledger"]) == ledger
    recorded = {
        json.loads(line)["variant"]
        for line in ledger.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert any("arry" in v for v in recorded)

    # The post-merge state: regenerating the plan empties it to headers.
    nd.write_plan(nd.census(con), plan)
    assert "-> fold" not in plan.read_text(encoding="utf-8")

    # The plan half alone is now empty; the ledger half still resolves.
    assert ei.fold_registry(plan, tmp_path / "missing.jsonl") == {}
    folds = ei.fold_registry(plan, ledger)
    assert any("parry" in k for k in folds), folds

    # Idempotent: an empty (regenerated) plan appends nothing.
    before = ledger.read_text(encoding="utf-8")
    nd.apply_plan(con, plan, yes=True, ledger_path=ledger)
    assert ledger.read_text(encoding="utf-8") == before


def test_person_clusters_excluded_and_listed_exempt(con):
    """Person clusters (S1 filter) never merge; a LISTED company with
    person-shaped spelling is exempt from the exclusion."""
    conn = con
    persons = [
        "D. Sivanandhan",
        "D Sivanandhan",
        "Mr Amrutlal K Bharadia",
        "Mr Amrutlal K. Bharadia",
    ]
    smiths = ["A. O. Smith India", "A O Smith India"]
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company', 'x', NULL)",
        [(n,) for n in persons + smiths],
    )
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref, symmetric)"
        " VALUES (?, 'Beta', 'same_group', 'vigil:x', 1)",
        [(n,) for n in persons + smiths],
    )
    conn.commit()
    cen = nd.census(conn)
    keys = {c["key"] for c in cen["clusters"]}
    assert "d sivanandhan" not in keys  # excluded as a person cluster
    assert {pc["key"] for pc in cen["person_clusters"]} >= {"d sivanandhan"}
    # listed exemption: the A. O. Smith cluster stays mergeable
    # S1: 'a o' letter run joins to 'ao'.
    assert "ao smith india" in keys


def test_apply_skips_person_rows_from_stale_plan(con, tmp_path: Path):
    """A pre-filter plan that still carries person folds is defused: the
    S2 apply re-checks the person shape and skips those rows."""
    plan = tmp_path / "plan.txt"
    plan.write_text(
        "== D. Sivanandhan  (key: d sivanandhan; edge rows 2)\n"
        "   D. Sivanandhan\n"
        "   D Sivanandhan  -> fold\n"
    )
    plan.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "D. Sivanandhan", "variants": ["D Sivanandhan"]}) + "\n"
    )
    res = nd.apply_plan(con, plan, yes=True)
    assert res["variants_folded"] == 0  # person rows skipped


def test_apply_collides_into_canonical(con, tmp_path: Path):
    """Both spellings already carry an edge to the same third party:
    the colliding variant row collapses into the canonical row instead
    of tripping UNIQUE(source, target, edge_type)."""
    conn = con
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company', 'x', NULL)",
        [("ThirdCo",), ("Acme Industries Ltd",), ("Acme Industries Limited",)],
    )
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref, symmetric)"
        " VALUES (?, 'ThirdCo', 'supplier_to', ?, 0)",
        [("Acme Industries Ltd", "vigil:1"), ("Acme Industries Limited", "vigil:2")],
    )
    conn.commit()
    plan = tmp_path / "plan.txt"
    plan.write_text(
        "== Acme Industries Ltd  (key: acme industries ltd; edge rows 2)\n"
        "   Acme Industries Ltd\n"
        "   Acme Industries Limited  -> fold\n"
    )
    plan.with_suffix(".jsonl").write_text(
        json.dumps(
            {
                "canonical": "Acme Industries Ltd",
                "variants": ["Acme Industries Limited"],
            }
        )
        + "\n"
    )
    res = nd.apply_plan(conn, plan, yes=True)
    assert res["zero_loss_ok"] is True
    assert res["collapsing_duplicates"] >= 1
    n = conn.execute(
        "SELECT COUNT(*) FROM graph_edges WHERE target='ThirdCo' AND edge_type='supplier_to'"
    ).fetchone()[0]
    assert n == 1  # one relation, canonical spelling
    names = {
        r[0]
        for r in conn.execute("SELECT source FROM graph_edges WHERE target='ThirdCo'").fetchall()
    }
    assert names == {"Acme Industries Ltd"}


def test_check_gate_baseline(con, tmp_path: Path):
    base = tmp_path / "baseline.txt"
    cen_count = nd.census(con)["n_clusters"]
    base.write_text(str(cen_count) + "\n")
    assert nd.check(con, base) == 0  # at baseline
    base.write_text(str(cen_count - 1) + "\n")
    assert nd.check(con, base) == 1  # growth above baseline fails
    base.unlink()
    assert nd.check(con, base) == 0  # no baseline -> informational only


def test_apply_refuses_missing_plan(con, tmp_path: Path):
    with pytest.raises(SystemExit, match="missing"):
        nd.apply_plan(con, tmp_path / "nope.txt", yes=True)


def test_apply_refuses_cross_entity_type_fold(tmp_path: Path):
    """name_key_letter_run_collapse §4 acceptance #3: zero cross-type merges,
    enforced by an assertion (not by operator review). A signed plan that
    would fold a company spelling onto an index spelling must be refused
    wholesale before any write."""
    conn = sqlite3.connect(tmp_path / "g.db")
    conn.execute(
        "CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT NOT NULL,"
        " normalized_name TEXT, file_path TEXT)"
    )
    conn.execute(
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT NOT NULL,"
        " target TEXT NOT NULL, edge_type TEXT, source_ref TEXT, symmetric INTEGER)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?, ?, 'x', NULL)",
        [("RR KABEL", "company"), ("RR Kabel", "index")],
    )
    conn.commit()
    plan = tmp_path / "cross_type_plan.jsonl"
    plan.write_text(
        json.dumps(
            {
                "canonical": "RR Kabel",
                "variants": ["RR KABEL"],
                "key": "rr kabel",
                "listed_hit": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    plan.with_suffix(".txt").write_text("# cross-type plan\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="cross-entity_type fold refused"):
        nd.apply_plan(conn, plan, yes=True)
    # nothing written
    assert conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2
    conn.close()


def test_apply_repoints_every_fk_child_before_deleting(tmp_path: Path):
    """The 2026-11-16 defect: ``apply_plan`` re-pointed ``graph_edges`` and
    ``hyper_incidences``, then deleted the variant entity — but every OTHER
    foreign key onto ``entities(name)`` is ON DELETE CASCADE (or SET NULL),
    so authored rows died with the row.

    Measured on the live store while planning the RPT-spelling fold: the
    duplicate-name groups would have taken 16 ``events`` /
    ``event_participants`` rows and 7 ``speaker_identity`` links silently.
    The fold must move every reference to the canonical instead."""
    conn = sqlite3.connect(tmp_path / "fk.db")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY,"
        " source TEXT REFERENCES entities(name) ON DELETE CASCADE,"
        " target TEXT REFERENCES entities(name) ON DELETE CASCADE, edge_type TEXT,"
        " source_ref TEXT, symmetric INTEGER)"
    )
    conn.execute(
        "CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT"
        " REFERENCES entities(name) ON DELETE CASCADE, role TEXT)"
    )
    # the four shapes that actually bite: authored, cascade-deleted, no re-point
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, entity TEXT"
        " REFERENCES entities(name) ON DELETE CASCADE,"
        " counterparty_entity TEXT REFERENCES entities(name) ON DELETE SET NULL)"
    )
    conn.execute(
        "CREATE TABLE event_participants (event_id INTEGER, participant TEXT"
        " REFERENCES entities(name) ON DELETE CASCADE, role TEXT)"
    )
    conn.execute(
        "CREATE TABLE speaker_identity (alias_name TEXT UNIQUE,"
        " canonical_name TEXT, person_name TEXT REFERENCES entities(name) ON DELETE SET NULL)"
    )
    conn.execute(
        "CREATE TABLE entity_tags (entity_name TEXT REFERENCES entities(name)"
        " ON DELETE CASCADE, tag TEXT, UNIQUE(entity_name, tag))"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company')",
        [("Acme Ltd",), ("Acme Limited",), ("ThirdCo",)],
    )
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type) VALUES (?, 'ThirdCo', 'supplier_to')",
        [("Acme Ltd",), ("Acme Limited",)],
    )
    # authored rows hanging off the VARIANT — these are what the fold loses
    conn.execute(
        "INSERT INTO events (entity, counterparty_entity) VALUES ('Acme Limited', 'Acme Limited')"
    )
    conn.execute("INSERT INTO event_participants VALUES (1, 'Acme Limited', 'subject')")
    conn.execute(
        "INSERT INTO speaker_identity VALUES ('Acme Ltd (speaker)', 'Acme Limited', 'Acme Limited')"
    )
    conn.executemany(
        "INSERT INTO entity_tags VALUES (?, 'rpt')", [("Acme Ltd",), ("Acme Limited",)]
    )
    conn.commit()

    plan = tmp_path / "plan.txt"
    plan.write_text(
        "== Acme Ltd  (key: acme ltd; edge rows 2)\n   Acme Ltd\n   Acme Limited  -> fold\n"
    )
    plan.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "Acme Ltd", "variants": ["Acme Limited"]}) + "\n"
    )
    res = nd.apply_plan(conn, plan, yes=True)

    # nothing authored was lost
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM event_participants").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM speaker_identity").fetchone()[0] == 1
    # ...and every one of them now points at the canonical spelling
    assert conn.execute("SELECT entity FROM events").fetchone()[0] == "Acme Ltd"
    assert conn.execute("SELECT counterparty_entity FROM events").fetchone()[0] == "Acme Ltd"
    assert conn.execute("SELECT participant FROM event_participants").fetchone()[0] == "Acme Ltd"
    assert conn.execute("SELECT person_name FROM speaker_identity").fetchone()[0] == "Acme Ltd"
    # the UNIQUE(entity_name, tag) collision collapsed instead of exploding
    assert conn.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0] == 1
    assert res["refs_collapsed"] == 1
    assert res["refs_repointed"]["events.entity"] == 1
    assert res["entities_folded"] == 1
    # the variant row is gone
    assert (
        conn.execute("SELECT COUNT(*) FROM entities WHERE name='Acme Limited'").fetchone()[0] == 0
    )
    conn.close()


def test_apply_repoints_derived_tables_without_fk(tmp_path: Path):
    """The FK-less half (S1/S3 of derived_name_columns_guard): derived cohort
    tables hold entity names as bare TEXT with no FK, so nothing re-points them
    and nothing cascades. Before 2026-11-17 they were left pointing at a
    deleted entity — silently — and the FK-based integrity check could not see
    it. ``competitive_overlap`` is the worst case: a 3-column PK, so a re-point
    can collide on EITHER moving column."""
    conn = sqlite3.connect(tmp_path / "derived.db")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT,"
        " edge_type TEXT, source_ref TEXT, symmetric INTEGER)"
    )
    conn.execute(
        "CREATE TABLE hidden_connections (a TEXT NOT NULL, b TEXT NOT NULL,"
        " shared_count INTEGER, PRIMARY KEY (a, b))"
    )
    conn.execute(
        "CREATE TABLE competitive_overlap (a TEXT NOT NULL, b TEXT NOT NULL,"
        " c TEXT NOT NULL, PRIMARY KEY (a, b, c))"
    )
    conn.execute(
        "CREATE TABLE supply_chokepoints (supplier TEXT PRIMARY KEY, competitors_served INTEGER)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company')",
        [("Acme Ltd",), ("Acme Limited",), ("OtherCo",)],
    )
    conn.execute("INSERT INTO hidden_connections VALUES ('Acme Limited', 'OtherCo', 2)")
    conn.execute("INSERT INTO supply_chokepoints VALUES ('Acme Limited', 3)")
    # variant-side and canonical-side triangle that BECOMES identical after the
    # fold: ('Acme Limited','OtherCo','ThirdCo') -> ('Acme Ltd','OtherCo','ThirdCo')
    conn.execute("INSERT INTO competitive_overlap VALUES ('Acme Ltd', 'OtherCo', 'ThirdCo')")
    conn.execute("INSERT INTO competitive_overlap VALUES ('Acme Limited', 'OtherCo', 'ThirdCo')")
    conn.commit()

    plan = tmp_path / "plan.txt"
    plan.write_text(
        "== Acme Ltd  (key: acme ltd; edge rows 0)\n   Acme Ltd\n   Acme Limited  -> fold\n"
    )
    plan.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "Acme Ltd", "variants": ["Acme Limited"]}) + "\n"
    )
    res = nd.apply_plan(conn, plan, yes=True)

    # re-pointed, not orphaned
    assert conn.execute("SELECT a FROM hidden_connections").fetchone()[0] == "Acme Ltd"
    assert conn.execute("SELECT supplier FROM supply_chokepoints").fetchone()[0] == "Acme Ltd"
    # the 3-column PK collision collapsed to the canonical row instead of raising
    rows = conn.execute("SELECT a, b, c FROM competitive_overlap").fetchall()
    assert rows == [("Acme Ltd", "OtherCo", "ThirdCo")]
    assert res["refs_repointed"]["hidden_connections.a"] == 1
    assert res["refs_repointed"]["supply_chokepoints.supplier"] == 1
    assert (
        conn.execute("SELECT COUNT(*) FROM entities WHERE name='Acme Limited'").fetchone()[0] == 0
    )
    conn.close()


def test_fold_stamps_touched_cohorts_as_repointed(tmp_path: Path):
    """S3: a re-point is not a re-derivation. The patched cohorts must be
    marked ``repointed`` so nothing downstream claims they were recomputed —
    2026-11-16 measured 41,319 repointed vs 41,328 re-derived."""
    from helpers.graph.derive_relational_insights import (  # noqa: PLC0415
        MODE_REPOINTED,
        cohort_meta,
    )

    conn = sqlite3.connect(tmp_path / "stamp.db")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT,"
        " edge_type TEXT, source_ref TEXT, symmetric INTEGER)"
    )
    conn.execute(
        "CREATE TABLE hidden_connections (a TEXT NOT NULL, b TEXT NOT NULL,"
        " shared_count INTEGER, PRIMARY KEY (a, b))"
    )
    # untouched cohort — must NOT be stamped
    conn.execute(
        "CREATE TABLE supply_chokepoints (supplier TEXT PRIMARY KEY, competitors_served INTEGER)"
    )
    conn.execute(
        "CREATE TABLE derived_cohort_meta (table_name TEXT PRIMARY KEY, mode TEXT NOT NULL,"
        " entities_fingerprint TEXT NOT NULL, stamped_at DATETIME NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company')",
        [("Acme Ltd",), ("Acme Limited",), ("OtherCo",)],
    )
    conn.execute("INSERT INTO hidden_connections VALUES ('Acme Limited', 'OtherCo', 2)")
    conn.execute("INSERT INTO supply_chokepoints VALUES ('Untouched Co', 1)")
    conn.commit()

    plan = tmp_path / "plan.txt"
    plan.write_text(
        "== Acme Ltd  (key: acme ltd; edge rows 0)\n   Acme Ltd\n   Acme Limited  -> fold\n"
    )
    plan.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "Acme Ltd", "variants": ["Acme Limited"]}) + "\n"
    )
    nd.apply_plan(conn, plan, yes=True)

    meta = cohort_meta(conn)
    assert meta["hidden_connections"][0] == MODE_REPOINTED
    assert "supply_chokepoints" not in meta, "an untouched cohort must not be stamped"
    # the fingerprint tracks the entity set the patched rows now name
    assert meta["hidden_connections"][1]
    conn.close()


def test_ledger_records_only_variants_that_actually_folded(tmp_path: Path):
    """A rehearsal (``apply_plan`` against a byte-copy) wrote a repo-tracked
    ledger asserting 12 folds that never happened; because the append is
    idempotent, the REAL run then appended nothing and the audit trail lied.

    Two guards, both asserted here: (1) a variant whose entity SURVIVED is
    never recorded; (2) a repo-tracked ledger is refused for a non-live DB.
    """
    conn = sqlite3.connect(tmp_path / "g.db")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT,"
        " edge_type TEXT, source_ref TEXT, symmetric INTEGER)"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?, 'company')",
        [("Acme Ltd",), ("Acme Limited",), ("ThirdCo",)],
    )
    conn.execute(
        "INSERT INTO graph_edges (source, target, edge_type) VALUES"
        " ('Acme Limited', 'ThirdCo', 'supplier_to')"
    )
    conn.commit()

    plan = tmp_path / "plan.txt"
    plan.write_text("== Acme Ltd\n   Acme Ltd\n   Acme Limited  -> fold\n")
    plan.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "Acme Ltd", "variants": ["Acme Limited"]}) + "\n"
    )
    ledger = tmp_path / "ledger.jsonl"
    res = nd.apply_plan(conn, plan, yes=True, ledger_path=ledger)
    assert res["entities_folded"] == 1
    assert res["fold_ledger_appended"] == 1
    assert res["entities_retained_names"] == []

    # (1) a variant that could not be deleted is reported, not recorded
    conn.execute("INSERT INTO entities VALUES ('Acme Limited', 'company')")
    # a NO ACTION child the fold does not know about keeps the row alive
    conn.execute("CREATE TABLE stranger (entity TEXT REFERENCES entities(name))")
    conn.execute("INSERT INTO stranger VALUES ('Acme Limited')")
    conn.commit()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    plan2 = tmp_path / "plan2.txt"
    plan2.write_text("== Acme Ltd\n   Acme Ltd\n   Acme Limited  -> fold\n")
    plan2.with_suffix(".jsonl").write_text(
        json.dumps({"canonical": "Acme Ltd", "variants": ["Acme Limited"]}) + "\n"
    )
    ledger2 = tmp_path / "ledger2.jsonl"
    res2 = nd.apply_plan(conn, plan2, yes=True, ledger_path=ledger2)
    assert res2["entities_folded"] == 0
    assert res2["entities_retained_names"] == ["Acme Limited"]
    assert res2["fold_ledger_appended"] == 0
    assert not ledger2.exists() or ledger2.read_text(encoding="utf-8") == ""
    conn.close()


def test_repo_ledger_refused_for_non_live_db(tmp_path: Path):
    """The durable ledger only accepts the store it describes."""
    conn = sqlite3.connect(tmp_path / "copy.db")
    allowed, why = nd._ledger_write_allowed(conn, nd.LEDGER_PATH)
    assert allowed is False
    assert "repo-tracked" in why
    # a ledger outside the repo is always writable
    allowed, _ = nd._ledger_write_allowed(conn, tmp_path / "l.jsonl")
    assert allowed is True
    # in-memory has no file to point at
    mem = sqlite3.connect(":memory:")
    allowed, why = nd._ledger_write_allowed(mem, tmp_path / "l.jsonl")
    assert allowed is False and "in-memory" in why
    conn.close()
    mem.close()


@pytest.mark.live
class TestRefoldCoverage:
    """A new foreign key onto ``entities(name)`` without a ``_REFOLD_COLUMNS``
    entry turns the next fold into silent data loss. This guard makes that
    a gate failure instead."""

    def test_every_entity_fk_has_a_refold_entry(self):
        from helpers.core.db import connect  # noqa: E402, PLC0415

        con = connect(read_only=True)  # live readers; RW collides with xdist peers
        try:
            children = nd.entity_fk_children(con)
        finally:
            con.close()
        covered = {(table, column) for table, column, _ in nd._REFOLD_COLUMNS}
        # graph_edges and hyper_incidences have DEDICATED re-point loops in
        # apply_plan (they carry the relation payload + intra-variant
        # self-loop and UNIQUE(source, target, edge_type) consolidation), so
        # they are not _REFOLD_COLUMNS entries by design.
        covered |= {("graph_edges", "source"), ("graph_edges", "target")}
        covered |= {("hyper_incidences", "entity_name")}
        assert not (children - covered), (
            "FK children of entities(name) missing a _REFOLD_COLUMNS re-point entry"
            f" (apply_plan would cascade-delete them): {sorted(children - covered)}"
        )


@pytest.mark.live
class TestDerivedNameCoverage:
    """The FK-less half of the same guard: a derived table holding entity names
    as bare TEXT cannot be protected by CASCADE, so a rename leaves it silently
    mixed and the FK-based integrity check cannot see it. Lives on the live
    store only — the toy fixtures have none of these tables."""

    def test_enumeration_matches_declared_registry(self):
        from helpers.core.db import connect  # noqa: E402, PLC0415

        con = connect(read_only=True)  # live readers; RW collides with xdist peers
        try:
            found = nd.derived_name_columns(con)
        finally:
            con.close()
        declared = set(nd._DERIVED_NAME_COLUMNS)
        assert found == declared, (
            "derived_name_columns() and _DERIVED_NAME_COLUMNS disagree — a new"
            " entity-name column appeared without a registry entry (silent rename"
            f" drift) or a stale entry survived: {sorted(found ^ declared)}"
        )

    def test_every_derived_column_is_declared_refoldable(self):
        """S1's whole point: the registry must not be a second list that drifts
        from ``_REFOLD_COLUMNS``. Every non-``hyper_edges.label`` derived column
        has to be re-pointable by the fold, or the next rename desyncs it."""
        refoldable = {(table, column) for table, column, _ in nd._REFOLD_COLUMNS}
        missing = {
            pair
            for pair in nd._DERIVED_NAME_COLUMNS
            if pair not in refoldable and pair != ("hyper_edges", "label")
        }
        assert not missing, (
            "_DERIVED_NAME_COLUMNS carries columns _REFOLD_COLUMNS cannot re-point,"
            f" so a fold would desync them: {sorted(missing)}"
        )

    def test_hyperedge_label_family_split_is_exhaustive(self):
        """Every live hyperedge family must be classified — entity-label or
        free-text. An unclassified family would make ``hyper_edges.label`` a
        coin flip for S4's dangling-name check."""
        from helpers.core.db import connect  # noqa: E402, PLC0415
        from helpers.graph.hyperedge_types import HYPEREDGE_TYPES  # noqa: E402, PLC0415

        con = connect(read_only=True)  # live readers; RW collides with xdist peers
        try:
            live = {r[0] for r in con.execute("SELECT DISTINCT edge_type FROM hyper_edges")}
        finally:
            con.close()
        known = set(HYPEREDGE_TYPES)
        assert live <= known, (
            f"live hyperedge families outside the registry: {sorted(live - known)}"
        )
        assert nd._HYPEREDGE_ENTITY_LABEL_FAMILIES <= known, (
            f"_HYPEREDGE_ENTITY_LABEL_FAMILIES names unknown families: {sorted(nd._HYPEREDGE_ENTITY_LABEL_FAMILIES - known)}"
        )
        # The split is exhaustive by construction (live ⊆ known, entity set ⊆
        # known): everything live is in exactly one of entity-label / free-text.
        unsplit = (
            live
            - nd._HYPEREDGE_ENTITY_LABEL_FAMILIES
            - (known - nd._HYPEREDGE_ENTITY_LABEL_FAMILIES)
        )
        assert not unsplit, f"live families classified as neither: {sorted(unsplit)}"


@pytest.mark.live
class TestS2FoldLedgerInvariants:
    """S2 guard (polyadic_capture_edge_fidelity): the live fold ledger's
    own invariants — the exact analog of the alias-table invariants
    (test_fuzz_relations_aliases): a bad fold row (self-fold, dangling
    canonical, variant still present as an entity) silently breaks
    resolution or resurrects the variant. Skips without the live store.

    The census SCORING is presentation-only (scratch tooling, report
    never written back) — these invariants are the write-path guard:
    everything in the ledger got there through the gated
    ``apply_plan(--yes)`` on signed plan artifacts, operator-ruled.
    """

    LEDGER = nd.LEDGER_PATH

    @pytest.fixture(autouse=True)
    def _need_live(self):
        if not self.LEDGER.exists():
            pytest.skip("live fold ledger not present")

    def _rows(self):
        return [
            json.loads(line)
            for line in self.LEDGER.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_no_self_folds_or_dangling_canonicals(self):

        rows = self._rows()
        assert rows, "fold ledger empty"
        for row in rows:
            variant, canonical = row["variant"], row["canonical"]
            assert variant != canonical, f"self-fold: {variant!r}"
            assert canonical and canonical.strip() == canonical

    def test_ledger_scope_and_variants_gone(self):
        """Ledger scope, refined 2026-11-12 after the strict-key strike
        over-reached: two fold classes are legal.

        - STRICT-KEY: case/punct/footnote variants (normalise-equal).
        - CANONICAL (NSE-certified): kind='canonical' rows from the
          canonical_census lane — the variant and canonical share the
          loader loose key and an NSE listing certified the cluster;
          scope-checked by loose-key equality, not normalise equality.
        - TICKER-DISAMBIGUATOR ALIAS: the only delta is a parenthetical
          ticker ('Life Insurance Corporation of India' -> '... (LIC)',
          'Punjab National Bank' -> '... (PNB)'). These route a bare
          institutional name to its own entity and are LOAD-BEARING: the
          2026-11-03 noncompany drop (same_group with an insurer endpoint)
          only fires when the loader resolves the bare name to the
          institution-typed entity. Striking them silently mints company
          duplicates and un-drops insurer pairs at the next refresh.

        What was struck and stays out: PARENT-COLLAPSES ('HCL Technologies
        UK' -> 'HCL Technologies', 'Glenmark Pharmaceuticals Europe' ->
        'Glenmark Pharmaceuticals') — distinct legal entities the 2026-11-07
        supply batch folded by prefix; the replay re-mints them from raw
        filings and the FK cascade behind hyper_incidences.entity_name
        destroyed their memberships.

        Mechanical invariant here: every row paren-strip-normalises equal
        (this excludes every prefix-collapse), the parenthetical when
        present is a ticker-shaped token, no variant survives as a
        referenced entity, every canonical lives. Known mechanical blind
        spot, documented rather than regexed: a country-code paren on an
        otherwise-equal base ('Tata Communications (UK)') would pass the
        shape check — those rows are prefix-collapses caught by the census
        review, never by this test."""
        import re

        from helpers.core.db import connect  # noqa: E402, PLC0415
        from helpers.graph.name_dedup import normalise  # noqa: E402, PLC0415

        paren = re.compile(r"\s*\(([A-Z][A-Z0-9]{0,9})\)\s*$")

        def scope_ok(variant: str, canonical: str) -> bool:
            if normalise(variant) == normalise(canonical):
                return True  # strict-key class
            # LIVE-RESOLVED class: the variant's alias row points at the
            # canonical in entity_identifiers (the fold's own durable record,
            # e.g. a legal rename PCBL Chemical -> Phillips Carbon Black).
            aliased = con.execute(
                "SELECT 1 FROM entity_identifiers WHERE identifier_type = 'alias'"
                " AND identifier_value = ? AND entity_name = ?",
                (variant, canonical),
            ).fetchone()
            if aliased is not None:
                return True
            from helpers.maintenance.related_party_sync import (  # noqa: E402, PLC0415
                _loose_key,
            )

            if _loose_key(variant) == _loose_key(canonical):
                return True  # canonical class (NSE-certified loose-key cluster)
            v, c = paren.sub("", variant), paren.sub("", canonical)
            hit_v, hit_c = paren.search(variant), paren.search(canonical)
            return bool(hit_v or hit_c) and normalise(v) == normalise(c)

        con = connect(read_only=True)  # live readers; RW collides with xdist peers
        try:
            rows = self._rows()
            assert len(rows) >= 100, f"ledger core shrank: {len(rows)}"
            for row in rows:
                variant, canonical = row["variant"], row["canonical"]
                if row.get("kind") == "alias" and row.get("ruled_by"):
                    continue  # operator-ruled alias (bench_data/name_alias_triage), exempt
                if row.get("kind") == "canonical":
                    assert scope_ok(variant, canonical), (
                        f"canonical row lost its loose-key certification: "
                        f"{variant!r} -> {canonical!r}"
                    )
                    continue  # NSE-certified cluster; variant refs checked below anyway
                assert scope_ok(variant, canonical), (
                    f"out-of-scope fold: {variant!r} -> {canonical!r}"
                )
                if row.get("kind") == "alias":
                    continue  # ruled alias: variant entity is gone by design (the ruling folded it)
                refs = con.execute(
                    "SELECT (SELECT COUNT(*) FROM graph_edges WHERE source = ? OR target = ?)"
                    " + (SELECT COUNT(*) FROM hyper_incidences WHERE entity_name = ?)",
                    (variant, variant, variant),
                ).fetchone()[0]
                assert refs == 0, f"folded variant still referenced: {variant!r} ({refs} refs)"
                assert (
                    con.execute("SELECT 1 FROM entities WHERE name = ?", (canonical,)).fetchone()
                    is not None
                ), f"dangling canonical: {canonical!r}"
        finally:
            con.close()


class TestCanonicalResolution:
    """canonical_name_resolution S1: loose-key clusters, NSE-certified
    winners, and the safe/review/reject variant classifier."""

    @pytest.fixture()
    def canon_con(self, tmp_path: Path) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(tmp_path / "c.db")
        conn.execute(
            "CREATE TABLE entities ("
            " name TEXT PRIMARY KEY, entity_type TEXT NOT NULL,"
            " normalized_name TEXT, file_path TEXT)"
        )
        conn.execute(
            "CREATE TABLE graph_edges ("
            " id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES entities(name),"
            " target TEXT NOT NULL REFERENCES entities(name), edge_type TEXT,"
            " weight REAL, properties TEXT, valid_from TEXT, valid_to TEXT,"
            " source_ref TEXT, symmetric INTEGER, created_at TEXT,"
            " agent_id TEXT, source_tier TEXT)"
        )
        conn.execute("CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT)")
        conn.execute("PRAGMA foreign_keys=ON")
        ents = [
            ("Tata Power", "company"),
            ("THE TATA POWER COMPANY", "company"),
            ("Tata Power Company", "company"),
            ("Nifty Bank", "index"),
            ("Nifty Private Bank", "index"),
            ("Wipro", "company"),
            ("Wipro Inc", "company"),
            ("MRF", "company"),
            ("MRF Corp", "company"),
            ("SBI Life Insurance Company", "company"),
            ("Sbi Life Insurance Co. Ltd", "institution"),
        ]
        conn.executemany("INSERT INTO entities (name, entity_type) VALUES (?, ?)", ents)
        edges = [
            ("Tata Power", "Nifty Bank", "listed_on_index"),
            ("THE TATA POWER COMPANY", "Nifty Bank", "listed_on_index"),
            ("Tata Power Company", "Nifty Bank", "listed_on_index"),
            ("Wipro", "Tata Power", "competes_with"),
            ("Wipro Inc", "Tata Power", "competes_with"),
            ("MRF", "Nifty Bank", "listed_on_index"),
            ("MRF Corp", "Nifty Bank", "listed_on_index"),
        ]
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type) VALUES (?, ?, ?)", edges
        )
        conn.executemany(
            "INSERT INTO hyper_incidences VALUES (?, ?)", [(1, "Wipro Inc"), (1, "Wipro")]
        )
        conn.commit()
        yield conn
        conn.close()

    def test_legal_tail_variants_fold_to_the_ref_leader(self, canon_con):
        cc = nd.canonical_census(canon_con, nse_names=["Tata Power Limited"])
        plan = {p["canonical"]: p for p in cc["plan"]}
        assert "Tata Power" in plan
        assert sorted(plan["Tata Power"]["variants"]) == [
            "THE TATA POWER COMPANY",
            "Tata Power Company",
        ]
        assert plan["Tata Power"]["refs_moved"] == 2

    def test_private_only_differences_reject(self, canon_con):
        cc = nd.canonical_census(canon_con, nse_names=["Nifty Bank", "Nifty Private Bank"])
        assert nd._diff_class("Nifty Private Bank", "Nifty Bank") == "reject"
        by_key = {r["key"]: r for r in cc["review"]}
        assert "NIFTY_BANK" in by_key
        assert by_key["NIFTY_BANK"]["reject"] == ["Nifty Private Bank"]
        assert all(p["canonical"] != "Nifty Bank" for p in cc["plan"])

    def test_private_limited_unit_is_safe(self):
        assert nd._diff_class("X Private Limited", "X") == "safe"
        assert nd._diff_class("X Pvt Ltd", "X Limited") == "safe"

    def test_foreign_form_is_rejected(self):
        assert nd._diff_class("Wipro Inc", "Wipro") == "reject"
        assert (
            nd._diff_class("Sun Pharmaceutical Industries, Inc", "Sun Pharmaceutical Industries")
            == "reject"
        )

    def test_corp_difference_is_review(self, canon_con):
        cc = nd.canonical_census(canon_con, nse_names=["MRF Limited", "Bosch Limited"])
        assert nd._diff_class("MRF Corp", "MRF") == "review"
        by_key = {r["key"]: r for r in cc["review"]}
        assert "MRF" in by_key
        assert by_key["MRF"]["review"] == ["MRF Corp"]
        assert all(p["canonical"] != "MRF" for p in cc["plan"])

    def test_mixed_entity_type_cluster_is_review_only(self, canon_con):
        cc = nd.canonical_census(canon_con, nse_names=["SBI Life Insurance Company Limited"])
        by_key = {r["key"]: r for r in cc["review"]}
        assert "SBI_LIFE_INSURANCE" in by_key
        assert by_key["SBI_LIFE_INSURANCE"]["entity_types"] == ["company", "institution"]
        assert all(p["canonical"] != "SBI Life Insurance Company" for p in cc["plan"])

    def test_unlisted_clusters_never_fold(self, canon_con):
        cc = nd.canonical_census(canon_con, nse_names=[])
        assert cc["plan"] == []
        assert len(cc["unlisted"]) == 5  # TATA_POWER, MRF, NIFTY_BANK, WIPRO, SBI clusters

    def test_write_canonical_plan_artifacts(self, canon_con, tmp_path: Path):
        cc = nd.canonical_census(canon_con, nse_names=["Tata Power Limited"])
        path = tmp_path / "canon_plan.txt"
        nd.write_canonical_plan(cc, path)
        rows = [
            json.loads(row)
            for row in path.with_suffix(".jsonl").read_text().splitlines()
            if row.strip()
        ]
        assert rows == [
            {
                "canonical": "Tata Power",
                "variants": ["THE TATA POWER COMPANY", "Tata Power Company"],
                "key": "TATA_POWER",
                "listed_hit": True,
            }
        ]
        txt = path.read_text()
        assert "-> fold" in txt and "REVIEW" in txt
