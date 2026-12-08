"""Tests for helpers/core/sql_attributes.py — the certified SQL attribute layer.

The layer is a *named expression* registry (Path B of
``doc/local/evaluations/auto_ontology_assessment.md`` §8.3). These tests pin
three properties the bank and router rely on:

* every attribute is read-only and returns the same rows on snapshot and live;
* the snapshot connection is read-only, so macros must be TEMP;
* unknown names and wrong arities fail loudly instead of inventing SQL.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402
import pytest  # noqa: E402

from helpers.core import sql_attributes as sa  # noqa: E402
from helpers.misc import answerability_probe as probe  # noqa: E402
from tests._live_store import live_store_path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def snapshot_con():
    con = probe.connect_snapshots(REPO_ROOT)
    yield con
    con.close()


@pytest.fixture(scope="module")
def live_con():
    con = duckdb.connect(str(live_store_path()), read_only=True)
    yield con
    con.close()


# --------------------------------------------------------------------------- #
# Registry shape                                                                #
# --------------------------------------------------------------------------- #
class TestRegistry:
    def test_fifteen_read_only_select_attributes(self):
        assert len(sa.ATTRIBUTES) == 15
        for attr in sa.ATTRIBUTES:
            assert attr.kind in (sa.SCALAR, sa.TABLE)
            # a read-only body is a bare SELECT or a CTE (WITH … SELECT)
            assert attr.body.strip().upper().startswith(("SELECT", "WITH"))
            assert "DELETE" not in attr.body.upper()
            assert "UPDATE" not in attr.body.upper()
            assert "INSERT" not in attr.body.upper()

    def test_get_and_signature(self):
        assert sa.get("entity_by_identifier").signature == "entity_by_identifier(ident_value)"

    def test_unknown_name_lists_known_names(self):
        with pytest.raises(KeyError, match="unknown SQL attribute"):
            sa.get("not_an_attribute")

    def test_describe_is_a_markdown_table(self):
        text = sa.describe()
        assert text.startswith("| attribute | kind | description |")
        for attr in sa.ATTRIBUTES:
            assert f"`{attr.signature}`" in text

    def test_query_binds_arguments_with_placeholders(self):
        sql, bound = sa.query(sa.get("entity_by_identifier"), ["INE002A01018"])
        assert sql == "SELECT entity_by_identifier(?)"
        assert bound == ["INE002A01018"]

    def test_query_rejects_wrong_arity(self):
        with pytest.raises(ValueError, match="takes 1 argument"):
            sa.query(sa.get("entity_by_identifier"), [])


# --------------------------------------------------------------------------- #
# Snapshot side                                                                 #
# --------------------------------------------------------------------------- #
class TestSnapshot:
    def test_install_is_temp_and_idempotent_on_read_only_connection(self, snapshot_con):
        assert len(sa.install(snapshot_con, prefix="sqlite__")) == 15
        assert len(sa.install(snapshot_con, prefix="sqlite__")) == 15

    def test_entity_by_identifier(self, snapshot_con):
        sa.install(snapshot_con, prefix="sqlite__")
        sql, bound = sa.query(sa.get("entity_by_identifier"), ["INE002A01018"])
        assert snapshot_con.execute(sql, bound).fetchall() == [("Reliance Industries",)]

    def test_hyperedge_members(self, snapshot_con):
        sa.install(snapshot_con, prefix="sqlite__")
        sql, bound = sa.query(sa.get("hyperedge_members"), ["sector", "Financial_Services"])
        rows = snapshot_con.execute(sql, bound).fetchall()
        assert len(rows) == 14
        assert "360 ONE WAM" in [r[0] for r in rows]

    def test_unknown_identifier_is_empty(self, snapshot_con):
        sa.install(snapshot_con, prefix="sqlite__")
        sql, bound = sa.query(sa.get("entity_by_identifier"), ["NO-SUCH-ID"])
        rows = snapshot_con.execute(sql, bound).fetchall()
        assert [row[0] for row in rows if row[0] is not None] == []

    def test_probe_answers_attribute_shape(self, snapshot_con):
        answer = probe.answer_question(
            snapshot_con,
            {
                "shape": "attribute",
                "params": {
                    "attribute": "entity_by_identifier",
                    "args": ["INE002A01018"],
                },
            },
        )
        assert answer == ["Reliance Industries"]

    def test_hyper_macros_on_snapshot(self, snapshot_con):
        sa.install(snapshot_con, prefix="sqlite__")
        co = sa.query(sa.get("co_members"), ["HDFC Bank", 3])
        rows = snapshot_con.execute(*co).fetchall()
        assert rows and all(r[3] >= 1 for r in rows)
        # ordering: shared_h desc, then peer
        assert [(r[3], r[0]) for r in rows] == sorted(
            [(r[3], r[0]) for r in rows], key=lambda t: (-t[0], t[1])
        )
        # min_k filter: k=2 edges only, so a k=3-restricted run drops rows
        assert len(
            snapshot_con.execute(*sa.query(sa.get("hyper_neighbors"), ["HDFC Bank", 3])).fetchall()
        ) <= len(
            snapshot_con.execute(*sa.query(sa.get("hyper_neighbors"), ["HDFC Bank", 2])).fetchall()
        )
        shared = snapshot_con.execute(
            *sa.query(sa.get("shared_hyperedges"), ["Reliance Industries", "Jio Platforms"])
        ).fetchall()
        assert shared and all(r[2] >= 1 for r in shared)
        profile = snapshot_con.execute(
            *sa.query(sa.get("hyperedge_profile"), ["sector", "Financial_Services"])
        ).fetchall()
        assert len(profile) == 14 and {r[1] for r in profile} == {None}

    def test_metric_lookup_entity_and_top_k(self, snapshot_con):
        sa.install(snapshot_con, prefix="sqlite__")
        rows = snapshot_con.execute(
            *sa.query(sa.get("metric_lookup"), ["degree_centrality", "Reliance Industries", 5])
        ).fetchall()
        # rank re-pinned 2 -> 6 -> 1 (2026-12-08 gate arc): the snapshot's
        # degree_centrality ordering moved under Reliance as the graph grew;
        # the property under test is that the entity filter returns exactly
        # one row whose rank is its value-order position, not the number.
        assert len(rows) == 1 and rows[0][0] == "Reliance Industries" and rows[0][3] == 1
        top = snapshot_con.execute(
            *sa.query(sa.get("metric_lookup"), ["degree_centrality", None, 3])
        ).fetchall()
        assert [r[3] for r in top] == [1, 2, 3]
        # ranking reads value->>'$.value', not the JSON text (string order would
        # put '0.038…' above '0.019…' but also '0.9…' below '0.038…')
        values = [float(r[2].split()[1].rstrip("}")) for r in top]
        assert values == sorted(values, reverse=True)
        assert (
            snapshot_con.execute(
                *sa.query(sa.get("metric_lookup"), ["no_such_metric", None, 3])
            ).fetchall()
            == []
        )

    def test_probe_rejects_missing_attribute_name(self, snapshot_con):
        with pytest.raises(probe.ProbeError, match="params.attribute"):
            probe.answer_question(snapshot_con, {"shape": "attribute", "params": {}})


# --------------------------------------------------------------------------- #
# Live parity                                                                   #
# --------------------------------------------------------------------------- #
class TestLiveParity:
    def test_entity_by_identifier_snapshot_and_live_agree(self, snapshot_con, live_con):
        sa.install(snapshot_con, prefix="sqlite__")
        sa.install(live_con)
        sql, bound = sa.query(sa.get("entity_by_identifier"), ["INE002A01018"])
        assert (
            snapshot_con.execute(sql, bound).fetchall() == live_con.execute(sql, bound).fetchall()
        )


# --------------------------------------------------------------------------- #
# Hyper-layer macros against the API route                                     #
# --------------------------------------------------------------------------- #
class TestHyperMacros:
    def test_neighbors_agree_with_api_route(self, unit_client, tmp_path):
        """SQL macro and /api/graph/hyper/neighbors read the same seeded rows."""
        from helpers.core import sql_attributes

        response = unit_client.get("/api/graph/hyper/neighbors/HDFC Bank")
        assert response.status_code == 200
        route = response.get_json()

        db = next(tmp_path.glob("*.db"))
        con = duckdb.connect()
        con.execute(f"ATTACH '{db}' AS seed (TYPE sqlite, READ_ONLY)")
        con.execute("CREATE TABLE hyper_edges AS SELECT * FROM seed.hyper_edges")
        con.execute("CREATE TABLE hyper_incidences AS SELECT * FROM seed.hyper_incidences")
        con.execute("DETACH seed")
        con.execute(
            "CREATE OR REPLACE TEMP MACRO hyper_neighbors(entity_name, min_k) AS TABLE "
            + sql_attributes.get("hyper_neighbors").render("")
        )
        edges = con.execute(
            *sql_attributes.query(sql_attributes.get("hyper_neighbors"), ["HDFC Bank", 1])
        ).fetchall()
        con.close()
        assert [(r[0], r[1]) for r in edges] == [
            (e["edge_type"], e["label"]) for e in route["hyperedges"]
        ]

    @pytest.mark.live
    def test_live_store_hyper_macros(self, live_con):
        """Opt-in live pin: the macros answer real questions on the store."""
        sa.install(live_con)
        co = live_con.execute(*sa.query(sa.get("co_members"), ["HDFC Bank", 3])).fetchall()
        assert co and {"HDFC Bank", "ICICI Bank"} & {r[0] for r in co}
        shared = live_con.execute(
            *sa.query(sa.get("shared_hyperedges"), ["Reliance Industries", "Jio Platforms"])
        ).fetchall()
        assert shared
        top = live_con.execute(
            *sa.query(sa.get("metric_lookup"), ["core_periphery", None, 5])
        ).fetchall()
        assert [r[3] for r in top] == [1, 2, 3, 4, 5]
        assert all(r[4] is not None for r in top)  # computed_at surfaces staleness
