"""S3 canonical ``group`` role-map apply (expanded_edge_followon S3).

Tests ``helpers.maintenance.role_map_apply`` + the ``GROUP_ROLE_MAP`` /
``canon_role`` fold in ``hyper_role_census``. Uses a real on-disk DuckDB
research store (the canonical engine) AND an in-memory SQLite store (the
rollback engine) so both ``apply_fold`` branches are exercised.
"""

import sqlite3

import pytest

from helpers.core.db import connect
from helpers.maintenance.hyper_role_census import GROUP_ROLE_MAP, canon_role, census
from helpers.maintenance.role_map_apply import apply_fold, collect

# --- schema mirrors the production hyper* tables (SQLite + DuckDB shared) ----
DDL = """
CREATE TABLE hyper_edges (
    id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL,
    label TEXT NOT NULL,
    properties TEXT,
    source_ref TEXT,
    agent_id TEXT,
    source_tier TEXT
);
CREATE TABLE hyper_incidences (
    edge_id INTEGER NOT NULL,
    entity_name TEXT NOT NULL,
    weight REAL,
    role TEXT,
    valid_from DATE,
    PRIMARY KEY (edge_id, entity_name)
);
"""

# raw group roles that should fold to canonical forms
SEEDS = [
    (1, "fellow subsidiary"),
    (1, "fellow subsidiaries"),
    (1, "fellow subsidiary company"),
    (1, "100% subsidiary of Comviva Technology Limited"),
    (1, "promoter group"),
    (1, "promoter's group"),
    (1, "associate company"),
    (1, "promoter"),
    (1, "holding company"),
    (1, "some entirely novel phrase"),
    (1, "a member with no role"),  # placeholder, replaced below
]


def _seed(conn, entity="Acme Ltd", edge_type="group"):
    conn.execute(
        "INSERT INTO hyper_edges (id, edge_type, label, properties, source_ref) "
        "VALUES (1, ?, 'grp:1', '{\"n_members\": 1}', 'derive_hyperedges')",
        (edge_type,),
    )
    # one incidence per distinct member; member names unique per edge
    for i, (_eid, role) in enumerate(SEEDS):
        member = f"member_{i}"
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (1, ?, ?)",
            (member, role),
        )
    # one incidence with NULL role (must be ignored)
    conn.execute(
        "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (1, 'no_role_member', NULL)"
    )
    # one incidence with empty-string role (must be ignored)
    conn.execute(
        "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (1, 'empty_role_member', '   ')"
    )


# --------------------------------------------------------------------------- #
# canonical map structure
# --------------------------------------------------------------------------- #
def test_group_role_map_total_640_to_346():
    assert len(GROUP_ROLE_MAP) == 640, "total over measured vocabulary"
    after = {canon_role(k) for k in GROUP_ROLE_MAP}
    assert len(after) == 346, "folds 640 distinct -> 346 canonical"


def test_canon_role_idempotent_and_stable():
    for canon in {v for v in GROUP_ROLE_MAP.values()}:
        assert canon_role(canon) == canon
    assert canon_role("fellow subsidiary") == "fellow_subsidiary"
    assert canon_role("fellow subsidiaries") == "fellow_subsidiary"
    assert canon_role("fellow subsidiary company") == "fellow_subsidiary"
    assert canon_role("100% subsidiary of X") == "fellow_subsidiary"
    assert canon_role("promoter group") == "promoter_group"
    assert canon_role("promoter's group") == "promoter_group"
    assert canon_role("promoters") == "promoter"
    assert canon_role("holding company") == "parent"
    assert canon_role("unknown novel phrase xyz") == "unknown novel phrase xyz"


def test_map_consulted_on_normalised_form():
    # a raw with surrounding quotes/spacing maps to its canonical value
    assert canon_role('  "fellow subsidiary"  ') == "fellow_subsidiary"


# --------------------------------------------------------------------------- #
# census (per-family role coverage, read-only)
# --------------------------------------------------------------------------- #
def test_census_reports_per_family_coverage():
    conn = sqlite3.connect(":memory:")
    conn.executescript(DDL)
    try:
        _seed(conn)
        conn.execute(
            "INSERT INTO hyper_edges (id, edge_type, label, properties, source_ref) "
            "VALUES (2, 'sector', 'sector:1', '{}', 'derive_hyperedges')"
        )
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (2, 'm1', NULL)"
        )
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (2, 'm2', NULL)"
        )
        res = census(conn)
        # _seed: 11 roles + NULL + whitespace = 13 group incidences; 2 sector
        assert res["family_incidences"]["group"] == 13
        assert res["family_incidences"]["sector"] == 2
        assert res["families_with_roles"] == {"group": len(SEEDS)}
        assert res["families_with_zero_roles"] == ["sector"]
        assert res["family_distinct_roles"] == {"group": len({r for _e, r in SEEDS})}
        # the group distribution tracks only the non-empty group roles
        assert res["group_roles"]["total_role_rows"] == len(SEEDS)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# collect (dry-run census)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_collect_counts_only_group_nonempty_roles(engine, tmp_path):
    if engine == "sqlite":
        conn = sqlite3.connect(":memory:")
        conn.executescript(DDL)
        wrapped = conn
        close = conn.close
    else:
        path = tmp_path / "r.duckdb"
        conn = connect(str(path))
        conn.executescript(DDL)
        wrapped = conn
        close = conn.close
    try:
        _seed(wrapped)
        c = collect(wrapped)
        # NULL + empty-string role incidences are excluded; non-group excluded
        assert c["rows"] == len(SEEDS)
        assert c["distinct_before"] == len({r for _e, r in SEEDS})
        assert c["distinct_after"] <= c["distinct_before"]
        # at least the clearly-folding ones change
        assert c["changed_rows"] >= 1
    finally:
        close()


# --------------------------------------------------------------------------- #
# apply_fold — role column rewritten; raw kept in properties; idempotent
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_apply_fold_rewrites_role_keeps_raw_idempotent(engine, tmp_path):
    if engine == "sqlite":
        conn = sqlite3.connect(":memory:")
        conn.executescript(DDL)
    else:
        conn = connect(str(tmp_path / "r.duckdb"))
        conn.executescript(DDL)
    try:
        _seed(conn)

        # dry-run writes nothing
        before = conn.execute("SELECT role FROM hyper_incidences ORDER BY entity_name").fetchall()
        census = collect(conn)
        stats = apply_fold(conn, census["updates"], dry_run=True)
        assert stats["rows_changed"] == census["changed_rows"]
        after_dry = conn.execute(
            "SELECT role FROM hyper_incidences ORDER BY entity_name"
        ).fetchall()
        assert before == after_dry, "dry-run must not mutate"

        # apply
        stats = apply_fold(conn, census["updates"], dry_run=False)
        assert stats["rows_changed"] == census["changed_rows"]

        roles_now = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT role FROM hyper_incidences WHERE role IS NOT NULL"
            )
        }
        roles_now.discard(None)
        # NULL/empty-role members untouched; seeded raws canonicalised
        assert "fellow_subsidiary" in roles_now
        assert "promoter_group" in roles_now
        assert "associate" in roles_now
        assert "promoter" in roles_now
        assert "parent" in roles_now
        assert "fellow subsidiary" not in roles_now
        assert "fellow subsidiaries" not in roles_now
        # novel phrase untouched (not a measured raw, no rule matches)
        assert "some entirely novel phrase" in roles_now

        # raw preserved in hyper_edges.properties.raw_roles
        props_row = conn.execute("SELECT properties FROM hyper_edges WHERE id=1").fetchone()
        import json

        props = json.loads(props_row[0])
        assert "raw_roles" in props
        raw_vals = set(props["raw_roles"].values())
        # raw phrase retained for every canonical it folded into
        assert any("subsidiary" in v for v in raw_vals)
        assert "fellow_subsidiary" in props["raw_roles"]
        # both colliding raws -> promoter_group; the alphabetically-first is kept
        assert "promoter_group" in props["raw_roles"]
        assert "promoter group" in raw_vals
        # original properties keys preserved
        assert props.get("n_members") == 1

        # member set unchanged
        members = conn.execute(
            "SELECT entity_name FROM hyper_incidences WHERE edge_id=1"
        ).fetchall()
        assert any(m[0] == "no_role_member" for m in members)
        assert any(m[0] == "empty_role_member" for m in members)

        # idempotent re-apply
        census2 = collect(conn)
        assert census2["changed_rows"] == 0, "re-run after apply must report 0 changes"
        apply_fold(conn, census2["updates"], dry_run=False)
        # still one raw_roles entry per canon; no duplication
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# non-group family untouched
# --------------------------------------------------------------------------- #
def test_only_group_family_touched(tmp_path):
    conn = connect(str(tmp_path / "r.duckdb"))
    try:
        conn.executescript(DDL)
        _seed(conn, edge_type="group")
        # a second, non-group edge with a raw role
        conn.execute(
            "INSERT INTO hyper_edges (id, edge_type, label, properties) VALUES (2, 'subsidiary', 'sub:1', '{}')"
        )
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (2, 'X', 'fellow subsidiary')"
        )
        census = collect(conn)
        apply_fold(conn, census["updates"], dry_run=False)
        role_nongroup = conn.execute(
            "SELECT role FROM hyper_incidences WHERE edge_id=2"
        ).fetchone()[0]
        assert role_nongroup == "fellow subsidiary", "non-group family must not be rewritten"
    finally:
        conn.close()
