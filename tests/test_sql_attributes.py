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
    def test_ten_read_only_select_attributes(self):
        assert len(sa.ATTRIBUTES) == 10
        for attr in sa.ATTRIBUTES:
            assert attr.kind in (sa.SCALAR, sa.TABLE)
            assert attr.body.strip().upper().startswith("SELECT")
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
        assert len(sa.install(snapshot_con, prefix="sqlite__")) == 10
        assert len(sa.install(snapshot_con, prefix="sqlite__")) == 10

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
