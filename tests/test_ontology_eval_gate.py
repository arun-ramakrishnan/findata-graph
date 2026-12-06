"""Tests for helpers/misc/ontology_eval_gate.py (ontology_governance S2):
the frozen-question-set set-diff gate — accept rule (zero regressions,
no undeclared changes, declared improvements materialize), draft refusal,
explicit rebaseline, and the CLI exit codes.

Each test builds parent/candidate SQLite copies from one helper fixture
so planted differences are the ONLY differences the gate sees.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from helpers.core.db import connect
from helpers.misc import ontology_eval_gate as gate
from helpers.maintenance.migrate_to_graph_edges import (  # noqa: E402
    COMPANY_METRICS_RULED_VIEW_DDL,
)


def _build_db(path: Path) -> None:
    conn = connect(path)
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, cin TEXT, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE entity_identifiers (entity_name TEXT, identifier_type TEXT, "
        "identifier_value TEXT, namespace TEXT, source_ref TEXT)"
    )
    conn.execute(
        "CREATE TABLE concept_schemes (scheme_id TEXT PRIMARY KEY, label TEXT, "
        "scheme_type TEXT, version TEXT, source_uri TEXT, license TEXT, "
        "attribution TEXT, active INTEGER DEFAULT 1)"
    )
    conn.execute(
        "CREATE TABLE concepts (concept_id TEXT PRIMARY KEY, scheme_id TEXT, "
        "concept_code TEXT, pref_label TEXT, alt_label TEXT, notation TEXT, "
        "broader_id TEXT, scope_note TEXT, source_ref TEXT, "
        "status TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute(
        "CREATE TABLE events (entity TEXT, event_type TEXT, event_date TEXT, "
        "counterparty_entity TEXT, agent_id TEXT)"
    )
    conn.execute(
        "CREATE TABLE concept_mappings (source_scheme TEXT, source_concept TEXT, "
        "target_scheme TEXT, target_concept TEXT, match_type TEXT, source_ref TEXT, "
        "version TEXT, status TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute("CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT)")
    conn.execute("CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type TEXT, label TEXT)")
    conn.execute("CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT, role TEXT)")
    for name, scheme_id, broader in (
        ("Financials", "super_sector", None),
        ("Banking", "sector", "super_sector:Financials"),
        ("Software", "subsector", "sector:Banking"),
    ):
        conn.execute(
            "INSERT INTO concepts (concept_id, scheme_id, concept_code, pref_label, "
            "source_ref, broader_id, status) VALUES (?, ?, ?, ?, 'seed:test', ?, 'active')",
            (f"{scheme_id}:{name}", scheme_id, name, name, broader),
        )
    conn.execute(
        "INSERT INTO entities (name, cin, entity_type) VALUES "
        "('Acme Ltd', 'L00000KA0000PLC000000', 'company'), "
        "('Financials', NULL, 'super_sector')"
    )
    conn.execute(
        "INSERT INTO entity_identifiers VALUES ('Zen Corp', 'lei', 'LEI-ZEN', 'gleif', 'test')"
    )
    conn.execute(
        "INSERT INTO events (entity, event_type, counterparty_entity, agent_id) "
        "VALUES ('Acme Ltd', 'acquisition', 'Target One', 'derive:events')"
    )
    conn.execute(
        "INSERT INTO concept_mappings VALUES ('industry', 'Op Label', 'subsector', "
        "'Software', 'exactMatch', 'manual:t', 'v1', 'active'), "
        "('industry', 'Op Label', 'subsector', 'Ghost', 'closeMatch', 'manual:t', 'v1', 'superseded')"
    )
    conn.execute(
        "INSERT INTO graph_edges (source, target, edge_type) VALUES "
        "('Acme Ltd', 'Financials', 'part_of'), ('Financials', 'Acme Ltd', 'has_company')"
    )
    conn.execute("INSERT INTO hyper_edges (id, edge_type, label) VALUES (1, 'edition', 'Ed. 1')")
    conn.execute(
        "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES "
        "(1, 'Acme Ltd', 'reader'), (1, 'Zen Corp', 'reader')"
    )
    conn.execute(
        "CREATE TABLE company_metrics (id INTEGER PRIMARY KEY, entity TEXT, "
        "metric_label TEXT, value_num REAL, period TEXT, source_ref TEXT, "
        "properties TEXT, consolidated INTEGER)"
    )
    conn.execute(
        "INSERT INTO company_metrics VALUES "
        "(1, 'Acme Ltd', 'q_revenue', 100.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_15072026075004_WEB.xml', "
        "'{\"consolidated\": true}', 1), "
        "(2, 'Acme Ltd', 'q_revenue', 120.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_17072026075004_WEB.xml', "
        "'{\"consolidated\": true}', 1), "
        "(3, 'Acme Ltd', 'q_revenue', 40.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_17072026075004_WEB.xml', "
        "'{\"consolidated\": false}', 0)"
    )
    conn.execute(COMPANY_METRICS_RULED_VIEW_DDL)
    conn.commit()
    conn.close()


def _questions(tmp_path: Path) -> Path:
    data = {
        "version": 3,
        "questions": [
            {
                "id": "subtree-fin",
                "shape": "subtree",
                "params": {"root": "super_sector:Financials"},
                "expected": [],
            },
            {
                "id": "acq-counterparties",
                "shape": "event_counterparties",
                "params": {"entity": "Acme Ltd", "event_type": "acquisition"},
                "expected": [],
            },
            {
                "id": "resolve-lei",
                "shape": "resolve_identifier",
                "params": {"value": "LEI-ZEN"},
                "expected": [],
            },
        ],
    }
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture()
def dbs(tmp_path: Path):
    parent = tmp_path / "parent.db"
    candidate = tmp_path / "candidate.db"
    _build_db(parent)
    _build_db(candidate)
    return parent, candidate


def _mutate(path: Path, sql: str, args: tuple = ()) -> None:
    conn = connect(path)
    conn.execute(sql, args)
    conn.commit()
    conn.close()


class TestAcceptRule:
    def test_no_change_accepts(self, dbs, tmp_path):
        parent, candidate = dbs
        q = _questions(tmp_path)
        accept, results, reasons = gate.evaluate(
            connect(parent),
            connect(candidate),
            json.loads(q.read_text())["questions"],
            set(),
        )
        # NOTE: connections stay open here — evaluate is pure; callers close.
        assert accept and reasons == []
        assert all(r["verdict"] == "unchanged" for r in results)

    def test_improvement_only_with_declaration_accepts(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(
            candidate,
            "INSERT INTO concepts (concept_id, scheme_id, concept_code, pref_label, "
            "source_ref, broader_id, status) VALUES ('subsector:New', 'subsector', "
            "'New', 'New', 'seed:test', 'sector:Banking', 'active')",
        )
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, results, reasons = gate.evaluate(
            connect(parent), connect(candidate), q, {"subtree-fin"}
        )
        assert accept, reasons
        verdicts = {r["id"]: r["verdict"] for r in results}
        assert verdicts["subtree-fin"] == "improved"

    def test_undeclared_change_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(candidate, "DELETE FROM events WHERE counterparty_entity='Target One'")
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, results, reasons = gate.evaluate(connect(parent), connect(candidate), q, set())
        assert not accept
        assert any("undeclared answer change" in r for r in reasons)

    def test_declared_change_that_loses_rows_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(candidate, "DELETE FROM events WHERE counterparty_entity='Target One'")
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, results, reasons = gate.evaluate(
            connect(parent), connect(candidate), q, {"acq-counterparties"}
        )
        assert not accept
        assert any("LOST rows" in r for r in reasons)

    def test_declared_improvement_not_materialized_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, _, reasons = gate.evaluate(connect(parent), connect(candidate), q, {"resolve-lei"})
        assert not accept
        assert any("did not materialize" in r for r in reasons)

    def test_unanswerable_question_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(candidate, "DROP TABLE events")
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, results, _ = gate.evaluate(connect(parent), connect(candidate), q, set())
        assert not accept
        assert any(r["verdict"] == "errored" for r in results)

    def test_unknown_expect_improve_id_raises(self, dbs, tmp_path):
        parent, candidate = dbs
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        with pytest.raises(gate.GateError):
            gate.evaluate(connect(parent), connect(candidate), q, {"nope"})


class TestExpectChange:
    """--expect-change (rpt_attribution §5): a declared re-root both loses
    and gains rows — the change itself is the materialization."""

    def test_declared_re_root_accepts(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(
            candidate,
            "UPDATE entity_identifiers SET entity_name='Acme Ltd' WHERE identifier_value='LEI-ZEN'",
        )
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, results, reasons = gate.evaluate(
            connect(parent),
            connect(candidate),
            q,
            set(),
            frozenset(),
            frozenset({"resolve-lei"}),
        )
        assert accept, reasons
        verdicts = {r["id"]: r["verdict"] for r in results}
        assert verdicts["resolve-lei"] == "improved"

    def test_undeclared_re_root_still_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(
            candidate,
            "UPDATE entity_identifiers SET entity_name='Acme Ltd' WHERE identifier_value='LEI-ZEN'",
        )
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, _, reasons = gate.evaluate(connect(parent), connect(candidate), q, set())
        assert not accept
        assert any("undeclared answer change" in r for r in reasons)

    def test_declared_change_not_materialized_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        accept, _, reasons = gate.evaluate(
            connect(parent), connect(candidate), q, set(), frozenset(), frozenset({"resolve-lei"})
        )
        assert not accept
        assert any("declared change did not materialize" in r for r in reasons)

    def test_unknown_expect_change_id_raises(self, dbs, tmp_path):
        parent, candidate = dbs
        q = json.loads(_questions(tmp_path).read_text())["questions"]
        with pytest.raises(gate.GateError):
            gate.evaluate(
                connect(parent), connect(candidate), q, set(), frozenset(), frozenset({"nope"})
            )

    def test_cli_expect_change_accepts_re_root(self, dbs, tmp_path, capsys):
        parent, candidate = dbs
        _mutate(
            candidate,
            "UPDATE entity_identifiers SET entity_name='Acme Ltd' WHERE identifier_value='LEI-ZEN'",
        )
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(_questions(tmp_path)),
                "--expect-change",
                "resolve-lei",
            ]
        )
        assert rc == 0
        assert "ACCEPT" in capsys.readouterr().out

    def test_cli_overlap_declaration_rc2(self, dbs, tmp_path, capsys):
        parent, candidate = dbs
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(_questions(tmp_path)),
                "--expect-improve",
                "resolve-lei",
                "--expect-change",
                "resolve-lei",
            ]
        )
        assert rc == 2
        assert "overlap" in capsys.readouterr().err


class TestQuestionSet:
    def test_draft_set_refused(self, tmp_path):
        path = tmp_path / "draft.json"
        path.write_text(json.dumps({"draft": True, "questions": []}), encoding="utf-8")
        with pytest.raises(gate.GateError, match="DRAFT"):
            gate.load_questions(path)

    def test_unknown_shape_refused(self, tmp_path):
        path = tmp_path / "q.json"
        path.write_text(
            json.dumps({"questions": [{"id": "x", "shape": "nope", "params": {}}]}),
            encoding="utf-8",
        )
        with pytest.raises(gate.GateError, match="known shape"):
            gate.load_questions(path)


class TestMetricValue:
    """The metric_value shape reads the certified-grain view
    (company_metrics_ruled — grain proposal §3.2)."""

    Q = {
        "id": "metric-acme-qrev",
        "shape": "metric_value",
        "params": {
            "entity": "Acme Ltd",
            "metric_label": "q_revenue",
            "period": "FY27Q1",
            "scope": "consolidated",
        },
    }

    def test_latest_filing_within_scope_wins(self, dbs):
        _parent, candidate = dbs
        assert gate.answer_question(connect(candidate), self.Q) == ["120.0"]

    def test_scope_separation(self, dbs):
        _parent, candidate = dbs
        q = {**self.Q, "params": {**self.Q["params"], "scope": "standalone"}}
        assert gate.answer_question(connect(candidate), q) == ["40.0"]

    def test_absent_view_answers_empty(self, dbs):
        _parent, candidate = dbs
        _mutate(candidate, "DROP VIEW company_metrics_ruled")
        assert gate.answer_question(connect(candidate), self.Q) == []

    def test_missing_params_raise(self, dbs):
        _parent, candidate = dbs
        with pytest.raises(gate.GateError):
            gate.answer_question(connect(candidate), {"shape": "metric_value", "params": {}})
        with pytest.raises(gate.GateError, match="scope"):
            gate.answer_question(
                connect(candidate),
                {
                    "shape": "metric_value",
                    "params": {
                        "entity": "Acme Ltd",
                        "metric_label": "q_revenue",
                        "period": "FY27Q1",
                        "scope": "both",
                    },
                },
            )

    def test_first_apply_is_a_declared_improvement(self, dbs):
        parent, candidate = dbs
        _mutate(parent, "DROP VIEW company_metrics_ruled")
        q = [self.Q]
        accept, _results, reasons = gate.evaluate(connect(parent), connect(candidate), q, set())
        assert not accept and any("undeclared answer change" in r for r in reasons)
        accept, results, reasons = gate.evaluate(
            connect(parent), connect(candidate), q, {"metric-acme-qrev"}
        )
        assert accept, reasons
        assert results[0]["verdict"] == "improved"

    def test_restatement_of_a_pinned_quarter_blocks(self, dbs):
        """A refiling that CHANGES a certified value is a blocking semantic
        change: undeclared it is an undeclared change; declared it LOST the
        pinned row. Restatements need an operator re-pin, not a silent pass."""
        parent, candidate = dbs
        _mutate(
            candidate,
            "INSERT INTO company_metrics VALUES (4, 'Acme Ltd', 'q_revenue', 130.0, 'FY27Q1', "
            "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_19072026075004_WEB.xml', "
            "'{\"consolidated\": true}', 1)",
        )
        q = [self.Q]
        accept, _results, _reasons = gate.evaluate(connect(parent), connect(candidate), q, set())
        assert not accept
        accept, _results, reasons = gate.evaluate(
            connect(parent), connect(candidate), q, {"metric-acme-qrev"}
        )
        assert not accept and any("LOST rows" in r for r in reasons)


class TestMain:
    def test_cli_accept_rc0_with_report(self, dbs, tmp_path, capsys):
        parent, candidate = dbs
        q = _questions(tmp_path)
        report = tmp_path / "report.json"
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(q),
                "--report",
                str(report),
            ]
        )
        assert rc == 0
        assert "ACCEPT" in capsys.readouterr().out
        data = json.loads(report.read_text())
        assert data["protocol"] == "set_diff" and data["accept"] is True

    def test_cli_reject_rc1(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(candidate, "DELETE FROM entity_identifiers")
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(_questions(tmp_path)),
            ]
        )
        assert rc == 1

    def test_cli_missing_parent_rc2(self, dbs, tmp_path):
        _, candidate = dbs
        rc = gate.main(["--candidate", str(candidate), "--questions", str(_questions(tmp_path))])
        assert rc == 2

    def test_shipped_question_set_is_live_and_wellformed(self):
        """The shipped set (derived 2026-09-17 from the live store) loads
        non-draft with unique ids and known shapes — a draft flip back or a
        malformed roster must not slip in silently."""
        from pathlib import Path

        repo = Path(__file__).resolve().parents[1]
        data = gate.load_questions(repo / "helpers/misc/ontology_questions.json")
        ids = [q["id"] for q in data["questions"]]
        assert len(ids) == len(set(ids))
        assert len(ids) >= 20  # proposal §S2: ≥20 questions
        assert all(q["shape"] in gate._SHAPES for q in data["questions"])
        assert set(gate._SHAPES) == {q["shape"] for q in data["questions"]}


class TestRebaseline:
    def test_rebaseline_records_ref_and_bumps_version(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(
            candidate,
            "INSERT INTO concepts (concept_id, scheme_id, concept_code, pref_label, "
            "source_ref, broader_id, status) VALUES ('subsector:New', 'subsector', "
            "'New', 'New', 'seed:test', 'sector:Banking', 'active')",
        )
        q = _questions(tmp_path)
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(q),
                "--expect-improve",
                "subtree-fin",
                "--rebaseline",
                "completed.md #999 (test change)",
            ]
        )
        assert rc == 0
        data = json.loads(q.read_text())
        assert data["version"] == 4
        assert data["rebaselined"]["ref"] == "completed.md #999 (test change)"
        assert "subsector:New" in data["questions"][0]["expected"]

    def test_rebaseline_refused_when_gate_rejects(self, dbs, tmp_path):
        parent, candidate = dbs
        _mutate(candidate, "DELETE FROM events")  # undeclared change → reject
        q = _questions(tmp_path)
        rc = gate.main(
            [
                "--parent",
                str(parent),
                "--candidate",
                str(candidate),
                "--questions",
                str(q),
                "--rebaseline",
                "should-not-land",
            ]
        )
        assert rc == 1
        data = json.loads(q.read_text())
        assert "rebaselined" not in data and data["version"] == 3


class TestShapes:
    """The five doc-driven shapes added for comprehensive coverage (v2)."""

    def test_entities_of_type(self, dbs):
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {"shape": "entities_of_type", "params": {"entity_type": "super_sector"}},
        ) == ["Financials"]

    def test_edge_neighbors(self, dbs):
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {
                "shape": "edge_neighbors",
                "params": {"source": "Acme Ltd", "edge_type": "part_of"},
            },
        ) == ["Financials"]

    def test_hyperedge_members(self, dbs):
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {
                "shape": "hyperedge_members",
                "params": {"edge_type": "edition", "label": "Ed. 1"},
            },
        ) == ["Acme Ltd", "Zen Corp"]

    def test_hyperedge_roles(self, dbs):
        """expanded_edge_followon S3: the role-reading shape pins a role
        fold that moves no member set (hyperedge_members would UNCHANGED)."""
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {"shape": "hyperedge_roles", "params": {"edge_type": "edition"}},
        ) == ["reader"]
        with pytest.raises(gate.GateError, match="hyperedge_roles"):
            gate.answer_question(
                connect(parent), {"shape": "hyperedge_roles", "params": {}}
            )

    def test_concept_mappings_for_active_only(self, dbs):
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {
                "shape": "concept_mappings_for",
                "params": {"source_scheme": "industry", "source_concept": "Op Label"},
            },
        ) == ["subsector:Software:exactMatch"]  # superseded closeMatch excluded

    def test_provenance_agents_for(self, dbs):
        parent, _ = dbs
        assert gate.answer_question(
            connect(parent),
            {"shape": "provenance_agents_for", "params": {"table": "events"}},
        ) == ["derive:events"]

    def test_provenance_agents_rejects_bad_table(self, dbs):
        parent, _ = dbs
        with pytest.raises(gate.GateError):
            gate.answer_question(
                connect(parent),
                {"shape": "provenance_agents_for", "params": {"table": "no;drop"}},
            )
        with pytest.raises(gate.GateError, match="no agent_id"):
            gate.answer_question(
                connect(parent),
                {"shape": "provenance_agents_for", "params": {"table": "graph_edges"}},
            )


class TestR3InsightShapes:
    """graph_relational_depth R3: ultimate_parent_of / insight_counterparts.
    An ABSENT table = pre-R3 store → [] (first apply is a declared
    improvement); populated tables answer sorted row-sets."""

    def test_absent_tables_answer_empty(self, dbs):
        parent, _ = dbs
        conn = connect(parent)
        assert (
            gate.answer_question(
                conn, {"shape": "ultimate_parent_of", "params": {"company": "Acme Ltd"}}
            )
            == []
        )
        assert (
            gate.answer_question(
                conn,
                {
                    "shape": "insight_counterparts",
                    "params": {"kind": "hidden_connections", "subject": "Acme Ltd"},
                },
            )
            == []
        )

    def test_ultimate_parent_lookup(self, tmp_path):
        conn = connect(tmp_path / "r3.db")
        conn.execute("CREATE TABLE ultimate_parent (company TEXT, ultimate_parent TEXT)")
        conn.executemany(
            "INSERT INTO ultimate_parent VALUES (?,?)",
            [("LeafLtd", "ApexLtd"), ("MidLtd", "ApexLtd")],
        )
        assert gate.answer_question(
            conn, {"shape": "ultimate_parent_of", "params": {"company": "LeafLtd"}}
        ) == ["ApexLtd"]
        assert (
            gate.answer_question(
                conn, {"shape": "ultimate_parent_of", "params": {"company": "Nope"}}
            )
            == []
        )
        conn.close()

    def test_insight_counterparts_kinds(self, tmp_path):
        conn = connect(tmp_path / "r3.db")
        conn.execute("CREATE TABLE hidden_connections (a TEXT, b TEXT)")
        conn.execute("CREATE TABLE supply_chokepoints (supplier TEXT, companies TEXT)")
        conn.execute("CREATE TABLE competitive_overlap (a TEXT, b TEXT, c TEXT)")
        conn.execute("INSERT INTO hidden_connections VALUES ('CoP','CoQ'), ('CoP','CoR')")
        conn.execute('INSERT INTO supply_chokepoints VALUES (\'ChokeSup\', \'["C1","C2","C3"]\')')
        conn.execute("INSERT INTO competitive_overlap VALUES ('CoA','CoB','CoC')")
        assert gate.answer_question(
            conn,
            {
                "shape": "insight_counterparts",
                "params": {"kind": "hidden_connections", "subject": "CoP"},
            },
        ) == ["CoQ", "CoR"]
        assert gate.answer_question(
            conn,
            {
                "shape": "insight_counterparts",
                "params": {"kind": "hidden_connections", "subject": "CoQ"},
            },
        ) == ["CoP"]
        assert gate.answer_question(
            conn,
            {
                "shape": "insight_counterparts",
                "params": {"kind": "supply_chokepoints", "subject": "ChokeSup"},
            },
        ) == ["C1", "C2", "C3"]
        assert gate.answer_question(
            conn,
            {
                "shape": "insight_counterparts",
                "params": {"kind": "competitive_overlap", "subject": "CoB"},
            },
        ) == ["CoA", "CoC"]
        conn.close()

    def test_bad_params_raise(self, dbs):
        parent, _ = dbs
        conn = connect(parent)
        with pytest.raises(gate.GateError):
            gate.answer_question(conn, {"shape": "ultimate_parent_of", "params": {}})
        with pytest.raises(gate.GateError):
            gate.answer_question(
                conn,
                {
                    "shape": "insight_counterparts",
                    "params": {"kind": "bogus", "subject": "X"},
                },
            )


_DUCKDB_COMPANY_METRICS_RULED = """
CREATE VIEW company_metrics_ruled AS
SELECT * FROM company_metrics WHERE period IS NULL OR metric_label IS NULL
UNION ALL
SELECT * FROM company_metrics WHERE id IN (
    SELECT id FROM (
        SELECT id, ROW_NUMBER() OVER (
            PARTITION BY entity, metric_label, period, consolidated
            ORDER BY CASE WHEN regexp_matches(source_ref, '_[0-9]{14}_WEB\\.xml$')
                         THEN substr(source_ref, -18, 4) || substr(source_ref, -20, 2)
                              || substr(source_ref, -22, 2) || substr(source_ref, -14, 6)
                         ELSE NULL END DESC,
                     id DESC
        ) AS rn
        FROM company_metrics
        WHERE period IS NOT NULL AND metric_label IS NOT NULL
    ) WHERE rn = 1
)
"""


def _build_duckdb_db(path: Path) -> None:
    """Same logical fixture as _build_db but a converted DuckDB store.

    The certified-grain view is rebuilt with DuckDB-native regex (the
    SQLite GLOB pattern would not parse) — a faithful conversion of
    grain proposal §3.2's selection rule.
    """
    import duckdb

    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, cin TEXT, entity_type TEXT)")
    conn.execute(
        "CREATE TABLE entity_identifiers (entity_name TEXT, identifier_type TEXT, "
        "identifier_value TEXT, namespace TEXT, source_ref TEXT)"
    )
    conn.execute(
        "CREATE TABLE concept_schemes (scheme_id TEXT PRIMARY KEY, label TEXT, "
        "scheme_type TEXT, version TEXT, source_uri TEXT, license TEXT, "
        "attribution TEXT, active INTEGER DEFAULT 1)"
    )
    conn.execute(
        "CREATE TABLE concepts (concept_id TEXT PRIMARY KEY, scheme_id TEXT, "
        "concept_code TEXT, pref_label TEXT, alt_label TEXT, notation TEXT, "
        "broader_id TEXT, scope_note TEXT, source_ref TEXT, "
        "status TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute(
        "CREATE TABLE events (entity TEXT, event_type TEXT, event_date TEXT, "
        "counterparty_entity TEXT, agent_id TEXT)"
    )
    conn.execute(
        "CREATE TABLE concept_mappings (source_scheme TEXT, source_concept TEXT, "
        "target_scheme TEXT, target_concept TEXT, match_type TEXT, source_ref TEXT, "
        "version TEXT, status TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute("CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT)")
    conn.execute("CREATE TABLE hyper_edges (id INTEGER PRIMARY KEY, edge_type TEXT, label TEXT)")
    conn.execute("CREATE TABLE hyper_incidences (edge_id INTEGER, entity_name TEXT, role TEXT)")
    for name, scheme_id, broader in (
        ("Financials", "super_sector", None),
        ("Banking", "sector", "super_sector:Financials"),
        ("Software", "subsector", "sector:Banking"),
    ):
        conn.execute(
            "INSERT INTO concepts (concept_id, scheme_id, concept_code, pref_label, "
            "source_ref, broader_id, status) VALUES (?, ?, ?, ?, 'seed:test', ?, 'active')",
            (f"{scheme_id}:{name}", scheme_id, name, name, broader),
        )
    conn.execute(
        "INSERT INTO entities (name, cin, entity_type) VALUES "
        "('Acme Ltd', 'L00000KA0000PLC000000', 'company'), "
        "('Financials', NULL, 'super_sector')"
    )
    conn.execute(
        "INSERT INTO entity_identifiers VALUES ('Zen Corp', 'lei', 'LEI-ZEN', 'gleif', 'test')"
    )
    conn.execute(
        "INSERT INTO events (entity, event_type, counterparty_entity, agent_id) "
        "VALUES ('Acme Ltd', 'acquisition', 'Target One', 'derive:events')"
    )
    conn.execute(
        "INSERT INTO concept_mappings VALUES ('industry', 'Op Label', 'subsector', "
        "'Software', 'exactMatch', 'manual:t', 'v1', 'active'), "
        "('industry', 'Op Label', 'subsector', 'Ghost', 'closeMatch', 'manual:t', 'v1', 'superseded')"
    )
    conn.execute(
        "INSERT INTO graph_edges (source, target, edge_type) VALUES "
        "('Acme Ltd', 'Financials', 'part_of'), ('Financials', 'Acme Ltd', 'has_company')"
    )
    conn.execute("INSERT INTO hyper_edges (id, edge_type, label) VALUES (1, 'edition', 'Ed. 1')")
    conn.execute(
        "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES "
        "(1, 'Acme Ltd', 'reader'), (1, 'Zen Corp', 'reader')"
    )
    conn.execute(
        "CREATE TABLE company_metrics (id INTEGER PRIMARY KEY, entity TEXT, "
        "metric_label TEXT, value_num REAL, period TEXT, source_ref TEXT, "
        "properties TEXT, consolidated INTEGER)"
    )
    conn.execute(
        "INSERT INTO company_metrics VALUES "
        "(1, 'Acme Ltd', 'q_revenue', 100.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_15072026075004_WEB.xml', "
        "'{\"consolidated\": true}', 1), "
        "(2, 'Acme Ltd', 'q_revenue', 120.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_17072026075004_WEB.xml', "
        "'{\"consolidated\": true}', 1), "
        "(3, 'Acme Ltd', 'q_revenue', 40.0, 'FY27Q1', "
        "'https://nsearchives.nseindia.com/xbrl/INTEGRATED_FILING_INDAS_1_17072026075004_WEB.xml', "
        "'{\"consolidated\": false}', 0)"
    )
    conn.execute(_DUCKDB_COMPANY_METRICS_RULED)
    conn.close()


_DUCKDB_SHAPE_CASES = [
    ("subtree", {"root": "super_sector:Financials"}),
    ("event_counterparties", {"entity": "Acme Ltd", "event_type": "acquisition"}),
    ("resolve_identifier", {"value": "LEI-ZEN"}),
    ("entities_of_type", {"entity_type": "super_sector"}),
    ("edge_neighbors", {"source": "Acme Ltd", "edge_type": "part_of"}),
    ("hyperedge_members", {"edge_type": "edition", "label": "Ed. 1"}),
    ("hyperedge_roles", {"edge_type": "edition"}),
    ("hyperedge_labels", {"edge_type": "edition"}),
    (
        "concept_mappings_for",
        {"source_scheme": "industry", "source_concept": "Op Label"},
    ),
    ("provenance_agents_for", {"table": "events"}),
    (
        "metric_value",
        {
            "entity": "Acme Ltd",
            "metric_label": "q_revenue",
            "period": "FY27Q1",
            "scope": "consolidated",
        },
    ),
    (
        "metric_value",
        {
            "entity": "Acme Ltd",
            "metric_label": "q_revenue",
            "period": "FY27Q1",
            "scope": "standalone",
        },
    ),
    ("ultimate_parent_of", {"company": "Acme Ltd"}),  # absent table -> []
    ("insight_counterparts", {"kind": "hidden_connections", "subject": "Acme Ltd"}),
]


@pytest.fixture()
def duckdb_pair(tmp_path: Path):
    """Parent = the live SQLite store; candidate = the converted DuckDB copy."""
    parent = tmp_path / "parent.db"
    _build_db(parent)
    candidate = tmp_path / "candidate.duckdb"
    _build_duckdb_db(candidate)
    return parent, candidate


class TestDuckDbCandidate:
    """S1 (duckdb_research_swap_execution): the mandatory eval gate must
    answer against a converted DuckDB candidate via connect_funnel with
    byte-identical answers to the SQLite store — the S1/S6 accept rule
    depends on it."""

    def test_every_shape_matches_sqlite(self, duckdb_pair):
        parent, candidate = duckdb_pair
        from helpers.core.db_engine import connect_funnel

        sqlite_conn = connect(parent)
        duck_conn = connect_funnel(candidate)
        try:
            for shape, params in _DUCKDB_SHAPE_CASES:
                question = {"id": f"duck-{shape}", "shape": shape, "params": params}
                assert gate.answer_question(duck_conn, question) == gate.answer_question(
                    sqlite_conn, question
                ), shape
        finally:
            duck_conn.close()
            sqlite_conn.close()

    def test_gate_accepts_duckdb_candidate_end_to_end(self, duckdb_pair, tmp_path, capsys):
        parent, candidate = duckdb_pair
        q = _questions(tmp_path)
        rc = gate.main(
            ["--parent", str(parent), "--candidate", str(candidate), "--questions", str(q)]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "ACCEPT" in out or "accept" in out.lower()

    def test_shadow_sqlite_candidate_parity_on_shipped_set(self, duckdb_pair, tmp_path):
        parent, candidate = duckdb_pair
        from helpers.core.db_engine import connect_funnel

        q = _questions(tmp_path)
        data = json.loads(q.read_text(encoding="utf-8"))
        from helpers.misc.ontology_eval_gate import evaluate

        sqlite_conn = connect(parent)
        duck_conn = connect_funnel(candidate)
        try:
            _accept, sql_results, _reasons = evaluate(
                sqlite_conn, sqlite_conn, data["questions"], set()
            )
            _accept2, duck_results, _reasons2 = evaluate(
                connect(parent), duck_conn, data["questions"], set()
            )
            assert [(r["id"], r["verdict"]) for r in duck_results] == [
                (r["id"], r["verdict"]) for r in sql_results
            ]
        finally:
            sqlite_conn.close()
            duck_conn.close()
