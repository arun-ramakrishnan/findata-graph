#!/usr/bin/env python3
"""promoter_coalition / event_deal hyperedge families (expanded_edge_followon S1+S2).

Pins the contract measured in the T2/T3 trials and dry-run in the S1/S2
writers:

* the families are CODE-side (``helpers/graph/hyperedge_types.py``)
  because ``hyper_edges.edge_type`` carries no DDL CHECK — a family is a
  registry entry, not a migration (S1 registers ``promoter_coalition``,
  S2 registers ``event_deal``);
* ``promoter_coalition`` sets gather the companies around one anchor
  through the typed control dyads (``promoted_by`` /
  ``controlled_by_kmp`` / ``associate_of``) plus ``same_group`` — T2
  measured 6,876 sets with only 0.86% reproducing a ``group`` set;
* ``event_deal`` sets group ``jv_with`` / ``acquired`` / ``demerger``
  dyads by ``(edge_type, source_ref)`` with a k>=3 floor and the two
  corpus-wide newsletter refs excluded — T3 measured 144 clean sets;
* both lanes never mint entities (unresolved names are reported, not
  written), own their family outright (shrinkage converges), and never
  write a ``graph_edges`` row.
"""

from __future__ import annotations

import pytest

from helpers.core.db import connect
from helpers.graph.derive_coalition_hyperedges import (
    AGENT_ID as COALITION_AGENT_ID,
)
from helpers.graph.derive_coalition_hyperedges import (
    SOURCE_REF as COALITION_SOURCE_REF,
)
from helpers.graph.derive_coalition_hyperedges import (
    apply_derivation as apply_coalition,
)
from helpers.graph.derive_coalition_hyperedges import (
    collect as collect_coalition,
)
from helpers.graph.derive_event_deal_hyperedges import (
    AGENT_ID as DEAL_AGENT_ID,
)
from helpers.graph.derive_event_deal_hyperedges import (
    SOURCE_REF as DEAL_SOURCE_REF,
)
from helpers.graph.derive_event_deal_hyperedges import (
    apply_derivation as apply_deal,
)
from helpers.graph.derive_event_deal_hyperedges import (
    collect as collect_deal,
)
from helpers.graph.hyperedge_types import (
    COALITION_ROLE_PRECEDENCE,
    COALITION_ROLES,
    EVENT_DEAL_TYPE,
    HYPEREDGE_TYPES,
    PROMOTER_COALITION_TYPE,
)
from helpers.misc.database_integrity_check import DatabaseIntegrityChecker

_DDL = """
CREATE TABLE entities (
    name TEXT PRIMARY KEY,
    entity_type TEXT,
    file_path TEXT,
    sector_classification TEXT,
    ticker TEXT,
    last_updated DATETIME
);
CREATE TABLE graph_edges (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    properties TEXT NOT NULL DEFAULT '{}',
    valid_from DATE,
    valid_to DATE,
    source_ref TEXT NOT NULL,
    symmetric INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, target, edge_type)
);
CREATE TABLE hyper_edges (
    id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL,
    label TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    valid_from DATE,
    valid_to DATE,
    source_ref TEXT NOT NULL,
    properties TEXT NOT NULL DEFAULT '{}',
    agent_id TEXT REFERENCES provenance_agents(agent_id),
    source_tier TEXT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(edge_type, label),
    CHECK (json_valid(properties))
);
CREATE TABLE hyper_incidences (
    edge_id INTEGER NOT NULL REFERENCES hyper_edges(id) ON DELETE CASCADE,
    entity_name TEXT NOT NULL REFERENCES entities(name),
    weight REAL,
    direction TEXT,
    role TEXT,
    valid_from DATE,
    valid_to DATE,
    PRIMARY KEY (edge_id, entity_name)
);
CREATE TABLE provenance_agents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    repo_ref TEXT,
    script TEXT,
    command TEXT,
    as_of TEXT NOT NULL
);
"""

_ENTITIES = [
    ("Anchor Co", "company"),
    ("Alpha Ltd", "company"),
    ("Beta Ltd", "company"),
    ("Gamma Ltd", "company"),
    ("Delta Ltd", "company"),
    ("Epsilon Ltd", "company"),
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "research.db"
    con = connect(path)
    try:
        con.executescript(_DDL)
        con.executemany("INSERT INTO entities (name, entity_type) VALUES (?, ?)", _ENTITIES)
        con.commit()
    finally:
        con.close()
    return path


def _dyads(con, rows):
    con.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?, ?, ?, ?)",
        rows,
    )
    con.commit()


# --------------------------------------------------------------------------- #
# S1 — the vocabulary                                                          #
# --------------------------------------------------------------------------- #
def test_registry_carries_the_two_families():
    assert {PROMOTER_COALITION_TYPE, EVENT_DEAL_TYPE} <= HYPEREDGE_TYPES
    assert PROMOTER_COALITION_TYPE == "promoter_coalition"
    assert EVENT_DEAL_TYPE == "event_deal"


def test_coalition_role_precedence_vocabulary():
    """S12: the closed role vocabulary + strongest-control-first order."""
    assert COALITION_ROLES == frozenset({"promoter", "kmp_controller", "associate", "group_peer"})
    assert [d for d, _ in COALITION_ROLE_PRECEDENCE] == [
        "promoted_by",
        "controlled_by_kmp",
        "associate_of",
        "same_group",
    ]


def test_coalition_role_precedence_multi_relation_member(db):
    """A member gathered by several dyads takes the strongest role and
    keeps every gathering relation in properties.relations."""
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "same_group", "r:1"),
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:2"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:3"),
                ("Anchor Co", "Beta Ltd", "associate_of", "r:4"),
            ],
        )
        out = collect_coalition(con)
    finally:
        con.close()
    assert len(out["facts"]) == 1
    fact = out["facts"][0]
    roles = dict(fact["members"])
    assert roles == {"Alpha Ltd": "promoter", "Beta Ltd": "associate"}
    rels = {m["name"]: sorted(m["relations"]) for m in fact["properties"]["members"]}
    assert rels["Alpha Ltd"] == ["promoted_by", "same_group"]
    assert rels["Beta Ltd"] == ["associate_of", "same_group"]


def test_coalition_role_mix_is_typed_not_all_member(db):
    """S12 census assertion: over a graph with all four dyad types the
    derived role mix spans the vocabulary — never 100 % member."""
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "controlled_by_kmp", "r:2"),
                ("Anchor Co", "Gamma Ltd", "associate_of", "r:3"),
                ("Anchor Co", "Delta Ltd", "same_group", "r:4"),
                ("Epsilon Ltd", "Alpha Ltd", "promoted_by", "r:5"),
                ("Epsilon Ltd", "Gamma Ltd", "promoted_by", "r:6"),
            ],
        )
        out = collect_coalition(con)
    finally:
        con.close()
    seen = {role for fact in out["facts"] for _, role in fact["members"]}
    assert seen == {"promoter", "kmp_controller", "associate", "group_peer"}
    assert "member" not in seen


# --------------------------------------------------------------------------- #
# S1 — the coalition lane                                                      #
# --------------------------------------------------------------------------- #
def test_coalition_collect_builds_anchor_sets(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "controlled_by_kmp", "r:2"),
                ("Anchor Co", "Gamma Ltd", "associate_of", "r:3"),
                ("Anchor Co", "Delta Ltd", "same_group", "r:4"),
                # dyads only reach pairs alone — skipped (fewer than 2 members)
                ("Epsilon Ltd", "Alpha Ltd", "same_group", "r:5"),
            ],
        )
        out = collect_coalition(con)
    finally:
        con.close()
    assert len(out["facts"]) == 2
    by_anchor = {f["properties"]["anchor"]: f for f in out["facts"]}
    fact = by_anchor["Anchor Co"]
    assert fact["edge_type"] == "promoter_coalition"
    assert fact["label"].startswith("coalition:")
    assert sorted(n for n, _ in fact["members"]) == [
        "Alpha Ltd",
        "Beta Ltd",
        "Delta Ltd",
        "Gamma Ltd",
    ]
    # S12 typed roles: the incidence role carries the gathering relation
    # (precedence), the raw relations stay in properties.
    roles = dict(fact["members"])
    assert roles == {
        "Alpha Ltd": "promoter",
        "Beta Ltd": "kmp_controller",
        "Gamma Ltd": "associate",
        "Delta Ltd": "group_peer",
    }
    assert fact["properties"]["n_members"] == 4
    rels = {m["name"]: m["relations"] for m in fact["properties"]["members"]}
    assert rels["Alpha Ltd"] == ["promoted_by"]
    assert rels["Delta Ltd"] == ["same_group"]


def test_coalition_labels_are_unique_per_anchor_member_set(db):
    """The member set alone repeats across anchors; the label must not.

    ``hyper_edges`` is UNIQUE(edge_type, label) on the SQLite restore axis,
    so two facts sharing a member set (here via the same two neighbours)
    must still get distinct labels."""
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
                ("Other Anchor", "Alpha Ltd", "promoted_by", "r:3"),
                ("Other Anchor", "Beta Ltd", "same_group", "r:4"),
            ],
        )
        facts = collect_coalition(con)["facts"]
    finally:
        con.close()
    labels = [f["label"] for f in facts]
    assert len(labels) == len(set(labels)) == 2
    assert {tuple(sorted(n for n, _ in f["members"])) for f in facts} == {("Alpha Ltd", "Beta Ltd")}


def test_coalition_never_mints_entities(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
                ("Anchor Co", "Ghost Co", "same_group", "r:3"),
            ],
        )
        out = collect_coalition(con)
    finally:
        con.close()
    assert out["facts"] == []
    assert out["unresolved"][0]["names"] == ["Ghost Co"]


def test_coalition_dry_run_writes_nothing(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
            ],
        )
        stats = apply_coalition(con, collect_coalition(con)["facts"], dry_run=True)
        assert stats["facts"] == 1
        assert stats["new_edges"] == 1
        assert con.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0] == 0
    finally:
        con.close()


def test_coalition_apply_writes_members_and_no_dyads(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
            ],
        )
        n_before = con.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
        apply_coalition(con, collect_coalition(con)["facts"], dry_run=False)
        con.commit()
        edge = con.execute(
            "SELECT label, source_ref, agent_id, source_tier FROM hyper_edges "
            "WHERE edge_type = 'promoter_coalition'"
        ).fetchone()
        assert edge[0].startswith("coalition:")
        assert edge[1] == COALITION_SOURCE_REF
        assert edge[2] == COALITION_AGENT_ID
        assert edge[3] == "derive"
        assert con.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0] == n_before
    finally:
        con.close()


def test_coalition_apply_is_idempotent_and_shrinkage_converges(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
            ],
        )
        for _ in range(2):
            apply_coalition(con, collect_coalition(con)["facts"], dry_run=False)
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0] == 1
        con.execute("DELETE FROM graph_edges WHERE target = 'Beta Ltd'")
        con.commit()
        stats = apply_coalition(con, collect_coalition(con)["facts"], dry_run=False)
        con.commit()
        assert stats["dropped_edges"] != []
        assert con.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0] == 0
    finally:
        con.close()


# --------------------------------------------------------------------------- #
# S2 — the deal lane                                                           #
# --------------------------------------------------------------------------- #
def test_deal_collect_groups_by_source_ref_with_k3_floor(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Alpha Ltd", "Beta Ltd", "jv_with", "deal:1"),
                ("Alpha Ltd", "Gamma Ltd", "jv_with", "deal:1"),
                ("Alpha Ltd", "Delta Ltd", "acquired", "deal:2"),
                ("Alpha Ltd", "Beta Ltd", "acquired", "deal:pair"),
            ],
        )
        out = collect_deal(con)
    finally:
        con.close()
    assert len(out["facts"]) == 1
    fact = out["facts"][0]
    assert fact["edge_type"] == "event_deal"
    assert fact["label"].startswith("deal:jv_with:")
    assert sorted(n for n, _ in fact["members"]) == ["Alpha Ltd", "Beta Ltd", "Gamma Ltd"]
    assert fact["properties"]["dyad_type"] == "jv_with"


def test_deal_collect_excludes_corpus_wide_refs(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Alpha Ltd", "Beta Ltd", "jv_with", "derive:relations:The_Chatter"),
                ("Alpha Ltd", "Gamma Ltd", "jv_with", "derive:relations:The_Chatter"),
                ("Alpha Ltd", "Delta Ltd", "jv_with", "derive:relations:The_Chatter"),
            ],
        )
        out = collect_deal(con)
    finally:
        con.close()
    assert out["facts"] == []
    assert out["skipped"][0]["reason"] == "corpus-wide ref"


def test_deal_dry_run_apply_idempotent(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Alpha Ltd", "Beta Ltd", "jv_with", "deal:1"),
                ("Alpha Ltd", "Gamma Ltd", "jv_with", "deal:1"),
            ],
        )
        stats = apply_deal(con, collect_deal(con)["facts"], dry_run=True)
        assert stats["facts"] == 1
        assert con.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0] == 0
        for _ in range(2):
            apply_deal(con, collect_deal(con)["facts"], dry_run=False)
        con.commit()
        edge = con.execute(
            "SELECT label, source_ref, agent_id FROM hyper_edges WHERE edge_type = 'event_deal'"
        ).fetchone()
        assert edge[1] == DEAL_SOURCE_REF
        assert edge[2] == DEAL_AGENT_ID
        assert con.execute("SELECT COUNT(*) FROM hyper_incidences").fetchone()[0] == 3
    finally:
        con.close()


# --------------------------------------------------------------------------- #
# the gates that read the vocabulary                                           #
# --------------------------------------------------------------------------- #
def test_integrity_check_passes_on_clean_new_family_rows(db):
    con = connect(db)
    try:
        _dyads(
            con,
            [
                ("Anchor Co", "Alpha Ltd", "promoted_by", "r:1"),
                ("Anchor Co", "Beta Ltd", "same_group", "r:2"),
                ("Gamma Ltd", "Delta Ltd", "jv_with", "deal:9"),
                ("Gamma Ltd", "Alpha Ltd", "jv_with", "deal:9"),
            ],
        )
        apply_coalition(con, collect_coalition(con)["facts"], dry_run=False)
        apply_deal(con, collect_deal(con)["facts"], dry_run=False)
        con.commit()
    finally:
        con.close()
    checker = DatabaseIntegrityChecker(db_path=str(db))
    try:
        result = checker.check_hyperedge_types()
    finally:
        checker.close()
    assert result["unknown_type"] == 0
    assert result["errors"] == 0
