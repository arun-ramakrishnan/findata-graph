"""gate_query tests — synthetic corpus round-trips (gate_run_search S3).

Every case builds a tmp outputs/ tree (GATE_QUERY_ROOT env), writes
report blocks in the exact house format (search_tui regexes parse them),
and drives the CLI functions directly.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from types import SimpleNamespace

from helpers.misc import gate_query as gq
from tests import conftest as test_conftest


@pytest.fixture()
def corpus(tmp_path, monkeypatch):
    root = tmp_path / "outputs"
    root.mkdir()
    monkeypatch.setenv("GATE_QUERY_ROOT", str(root))
    monkeypatch.setenv("GATE_QUERY_DB", str(root / "gate_runs.duckdb"))
    monkeypatch.setattr(gq, "ROOT", root)
    monkeypatch.setattr(gq, "DB_PATH", root / "gate_runs.duckdb")
    return root


def test_connect_migrates_existing_test_facts(corpus):
    con = gq.duckdb.connect(str(corpus / "gate_runs.duckdb"))
    con.execute(
        """CREATE TABLE test_facts (
            run_id INTEGER NOT NULL,
            leg TEXT NOT NULL,
            node_id TEXT NOT NULL,
            file TEXT,
            outcome TEXT NOT NULL,
            seconds DOUBLE,
            phase TEXT,
            markers_json TEXT,
            file_line INTEGER,
            err_head TEXT,
            err_blob TEXT,
            error_fingerprint TEXT,
            worker TEXT,
            artifact_schema TEXT NOT NULL
        )"""
    )
    con.close()
    con = gq.connect()
    columns = {row[1] for row in con.execute("PRAGMA table_info('test_facts')").fetchall()}
    assert "phase_seconds_json" in columns
    con.close()


GATE_BLOCK = """# make qa — gate report

**Generated:** {gen}  ·  **Started:** {start}  ·  **Elapsed:** {elapsed}s  ·  **Python:** 3.14.0{extra}

**Exit:** {exit}

| Step | Time (s) | Status |
|---|---|---|
| lint | 0.50 | ✓ OK |
| pytest | 42.00 | {pyst} |
{extra_rows}| **{nok}/{nsteps} passed** | | **gate {verdict}** |

## pytest (OK)

pytest tail
{fail_section}"""

PERF_BLOCK = """# make perf — benchmark report

**Generated:** {gen}  ·  **Started:** {start}  ·  **Ended:** {gen}  ·  **Elapsed:** 10.0s  ·  **Python:** 3.14.0

| Benchmark | Time (s) | Budget | Status |
|---|---|---|---|
| graph_l1_centrality | 2.50 | 5.0s | ✓ OK |
| graph_l1_betweenness | {bt} | 8.0s | ✓ OK |
"""

JUNIT = """<testsuites><testsuite tests="2" failures="1">
  <testcase classname="tests.test_x" name="test_ok" time="0.10"/>
  <testcase classname="tests.test_x" name="test_bad" time="1.50">
    <failure message="assert 1 == 2">assert 1 == 2
 + where 1 = f()</failure>
  </testcase>
</testsuite></testsuites>"""

JUNIT_HISTORY_A = """<testsuites><testsuite tests="3" failures="1">
  <testcase classname="tests.test_history" name="test_stable" time="1.0">
    <properties><property name="pytest.mark.integration" value=""/></properties>
  </testcase>
  <testcase classname="tests.test_history" name="test_fail" time="2.0">
    <failure message="assert 1 == 2">old failure</failure>
  </testcase>
  <testcase classname="tests.test_history" name="test_removed" time="1.0"/>
</testsuite></testsuites>"""

JUNIT_HISTORY_B = """<testsuites><testsuite tests="3" failures="1">
  <testcase classname="tests.test_history" name="test_stable" time="3.0">
    <properties><property name="pytest.mark.integration" value=""/></properties>
  </testcase>
  <testcase classname="tests.test_history" name="test_fail" time="2.0"/>
  <testcase classname="tests.test_history" name="test_added" time="4.0">
    <failure message="new failure">new failure</failure>
  </testcase>
</testsuite></testsuites>"""

JUNIT_FACTS = """<testsuites><testsuite tests="5" failures="2" errors="1">
  <testcase classname="tests.test_facts" name="test_pass" time="0.10">
    <properties>
      <property name="pytest.mark.live" value=""/>
      <property name="worker" value="gw2"/>
      <property name="line" value="42"/>
    </properties>
  </testcase>
  <testcase classname="tests.test_facts" name="test_fail_a" time="1.50">
    <failure message="assert 1 == 2">/tmp/pytest-of-a/test.txt line 10 after 0.1s</failure>
  </testcase>
  <testcase classname="tests.test_facts" name="test_fail_b" time="1.50">
    <failure message="assert 1 == 2">/tmp/pytest-of-b/test.txt line 10 after 0.2s</failure>
  </testcase>
  <testcase classname="tests.test_facts" name="test_skip" time="0.01">
    <skipped message="skip"/>
  </testcase>
  <testcase classname="tests.test_facts" name="test_error" time="0.20">
    <error message="boom">ValueError: boom</error>
  </testcase>
</testsuite></testsuites>"""

JUNIT_CLASS_BASED = """<testsuites><testsuite tests="1" failures="0">
  <testcase classname="tests.test_facts.TestThing" name="test_it" time="0.10">
    <properties><property name="pytest.mark.integration" value=""/></properties>
  </testcase>
</testsuite></testsuites>"""


def one(con, sql: str, params: list | None = None):
    """fetchone() with a non-None guard (ty-clean single-row reads)."""
    row = con.execute(sql, params or []).fetchone()
    assert row is not None
    return row


def _write(path: Path, text: str, mode: str = "a") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode) as f:
        f.write(text)
    # deterministic mtimes so junit window checks behave
    st = path.stat()
    os.utime(path, (time.time(), st.st_mtime))


def _gate_block(gen: str, start: str, *, fail: bool = False, exit_code: int | None = None) -> str:
    return GATE_BLOCK.format(
        gen=gen,
        start=start,
        elapsed=12.5,
        extra="  ·  **Commit:** abc1234" if exit_code is not None else "",
        exit=exit_code if exit_code is not None else (1 if fail else 0),
        fail_section="\n## static_checks (FAILED)\n\n✗ 4 static-check failure(s)\n" if fail else "",
        pyst="✗ FAIL" if fail else "✓ OK",
        extra_rows="" if not fail else "| static_checks | 0.40 | ✗ FAIL |\n",
        nok="1" if fail else "2",
        nsteps="3" if fail else "2",
        verdict="FAIL" if fail else "PASS",
    )


def test_refresh_upserts_legacy_parse_state_without_primary_key(corpus, capsys):
    """Outputs-compression era DBs have a parse_state table with no src_rel
    PK (CREATE TABLE IF NOT EXISTS can't retrofit one). DuckDB then rejects
    INSERT OR REPLACE; refresh must upsert via explicit DELETE+INSERT so the
    main debugging tool survives the legacy schema."""
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-11-19 10:00:00", "2026-11-19 09:59:50"))
    dbp = corpus / "gate_runs.duckdb"
    con = gq.duckdb.connect(str(dbp))
    con.execute(
        "CREATE TABLE parse_state(src_rel VARCHAR, parse_offset UBIGINT, "
        "size UBIGINT, mtime_ns BIGINT, updated_at TIMESTAMP)"
    )
    # prime a stale row under the legacy (no-PK) schema
    con.execute(
        "INSERT INTO parse_state VALUES (?, 0, 0, 0, ?)",
        ["qa_report.md", datetime.now()],
    )
    con.close()  # SCHEMA's CREATE IF NOT EXISTS must NOT add a PK here
    assert gq.main(["refresh"]) == 0
    con = gq.connect()
    rows = con.execute(
        "SELECT src_rel, parse_offset FROM parse_state WHERE src_rel = ?",
        ["qa_report.md"],
    ).fetchall()
    assert len(rows) == 1 and rows[0][1] > 0  # replaced, not duplicated
    con.close()


def _wipe_schema(con) -> None:
    """Recreate every report table via CTAS — the exact constraint-less
    shape the live index came back with on 2026-11-19 (no PKs, no column
    defaults, NOT NULL gone: INSERT ... RETURNING run_id then yields NULL)."""
    for table in (*gq._HEAL_TABLES, "parse_state"):
        # CTAS keeps rows + column types but drops PKs, defaults and NOT
        # NULL — the live wipe's exact shape.
        con.execute(f"CREATE TABLE _wipe_{table} AS SELECT * FROM {table}")  # noqa: S608
        con.execute(f"DROP TABLE {table}")  # noqa: S608
        con.execute(f"ALTER TABLE _wipe_{table} RENAME TO {table}")  # noqa: S608


def test_schema_defects_detect_the_constraint_wipe(corpus):
    con = gq.connect()
    assert gq._index_schema_defects(con) == []
    _wipe_schema(con)
    defects = gq._index_schema_defects(con)
    assert "runs lost its PRIMARY KEY on ('run_id',)" in defects
    assert "runs.run_id lost its DEFAULT nextval('run_seq')" in defects
    assert "runs.run_id lost NOT NULL" in defects
    assert "legs.run_id lost NOT NULL" in defects
    # parse_state's missing PK is deliberately tolerated (DELETE+INSERT upsert)
    assert not any("parse_state" in d for d in defects)
    row = con.execute(
        "INSERT INTO runs (src_rel, wt, gate, started_at, generated_at, header_offset, "
        "nbytes, complete) VALUES ('qa_report.md', '', 'qa', now(), now(), 0, 10, TRUE) "
        "RETURNING run_id"
    ).fetchone()
    assert row[0] is None  # the defect that blinded recent/failures
    con.close()


def test_refresh_full_heals_a_constraint_wiped_index(corpus, capsys):
    """A keyed run, the wipe, a NULL-keyed run ingested under it, one more
    appended run: `refresh --full` preserves the keyed id and its legs,
    re-indexes the NULL era from the reports, restarts run_seq past the
    preserved max, and new inserts key again."""
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    con = gq.connect()
    assert gq.refresh(con)["runs"] == 1
    assert one(con, "SELECT run_id FROM runs")[0] == 1
    _wipe_schema(con)
    # ingesting under the wiped schema lands NULL-keyed rows (the live bug)
    _write(rep, _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50"))
    assert gq.refresh(con)["runs"] == 1
    assert one(con, "SELECT count(*) FROM runs WHERE run_id IS NULL")[0] == 1
    # one more appended block, still un-ingested
    _write(rep, _gate_block("2026-09-23 12:00:00", "2026-09-23 11:59:50"))
    con.close()
    # plain refresh refuses to append more NULL-keyed rows...
    assert gq.main(["refresh"]) == 0
    assert "refusing to index into the constraint-less schema" in capsys.readouterr().out
    # ...and --full heals: keyed run preserved, NULL era re-indexed
    assert gq.main(["refresh", "--full"]) == 0
    assert "healed:" in capsys.readouterr().out
    con = gq.connect()
    assert gq._index_schema_defects(con) == []
    rows = con.execute("SELECT run_id, started_at FROM runs ORDER BY run_id").fetchall()
    assert [(r[0], str(r[1])) for r in rows] == [
        (1, "2026-09-23 09:59:50"),
        (2, "2026-09-23 10:59:50"),
        (3, "2026-09-23 11:59:50"),
    ]
    assert one(con, "SELECT count(*) FROM legs")[0] == 6  # 2 legs per run
    # inserts key again and continue past the preserved max
    new_id = con.execute(
        "INSERT INTO runs (src_rel, wt, gate, started_at, generated_at, header_offset, "
        "nbytes, complete) VALUES ('qa_report.md', '', 'qa', now(), now(), 0, 10, TRUE) "
        "RETURNING run_id"
    ).fetchone()[0]
    assert new_id == 4
    backups = list(corpus.glob("gate_runs.duckdb.pre-heal-*.bak"))
    assert len(backups) == 1 and backups[0].stat().st_size > 0
    con.close()


def test_refresh_latest_incremental(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    con = gq.connect()
    counts = gq.refresh(con)
    assert counts["runs"] == 1
    # re-refresh: nothing new
    assert gq.refresh(con)["runs"] == 0
    # append a second run: only new bytes parsed
    _write(rep, _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50"))
    assert gq.refresh(con)["runs"] == 1
    runs = con.execute("SELECT generated_at FROM runs ORDER BY started_at").fetchall()
    assert len(runs) == 2
    con.close()


def test_refresh_check_reports_drift_without_writing(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    con = gq.connect()
    # fresh index: file not yet indexed -> drift reported, nothing written
    counts = gq.refresh(con, check=True)
    assert counts["changed_files"] == 1
    assert counts["new_files"] == 1
    assert counts["changed_bytes"] == rep.stat().st_size
    assert one(con, "SELECT COUNT(*) FROM runs")[0] == 0
    parse_row = con.execute("SELECT COUNT(*) FROM parse_state").fetchone()
    assert parse_row is not None and parse_row[0] == 0
    # apply, then check: up to date
    assert gq.refresh(con)["runs"] == 1
    counts = gq.refresh(con, check=True)
    assert counts["changed_files"] == 0
    assert gq._refresh_check_message(counts).startswith("gate index up to date")
    # appended bytes re-flag drift with the byte delta
    first_len = rep.stat().st_size
    _write(rep, _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50"))
    counts = gq.refresh(con, check=True)
    assert counts["changed_files"] == 1 and counts["new_files"] == 0
    assert counts["changed_bytes"] == rep.stat().st_size - first_len
    con.close()


def test_refresh_check_full_counts_everything(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    con = gq.connect()
    assert gq.refresh(con)["runs"] == 1
    counts = gq.refresh(con, check=True, full=True)
    assert counts["changed_files"] == 1
    assert counts["changed_bytes"] == rep.stat().st_size
    con.close()


def test_main_refresh_check_exit_codes(corpus, capsys):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    # drift -> exit 1, message names the drifted file state
    assert gq.main(["refresh", "--check"]) == 1
    out = capsys.readouterr().out
    assert "drifted" in out and "not yet indexed" in out
    # apply -> exit 0; re-check -> exit 0, up to date
    assert gq.main(["refresh"]) == 0
    assert gq.main(["refresh", "--check"]) == 0
    assert "gate index up to date" in capsys.readouterr().out


def test_pending_tail_not_indexed(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    _write(rep, "# make qa — gate report\n\n**Generated:** partial")  # no table yet
    con = gq.connect()
    counts = gq.refresh(con)
    assert counts["runs"] == 1 and counts["skipped_pending"] == 1
    n = one(con, "SELECT COUNT(*) FROM runs")[0]
    assert n == 1
    con.close()


def test_refresh_reports_parser_errors(corpus, monkeypatch):
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"),
    )
    monkeypatch.setattr(gq, "_parse_block", lambda *_: None)
    con = gq.connect()
    counts = gq.refresh(con)
    assert counts["runs"] == 0 and counts["parse_errors"] == 1
    con.close()


def test_main_warns_when_report_tail_is_pending(corpus, capsys):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    _write(rep, "# make qa — gate report\n\n**Generated:** partial")

    assert gq.main(["latest"]) == 0
    captured = capsys.readouterr()
    assert "incomplete trailing run" in captured.err
    assert "09:59:50" in captured.out


def test_latest_and_failures(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"))
    _write(
        rep,
        _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50", fail=True, exit_code=1),
    )
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(wt="", gate="qa", run=None, json=False)
    digest = gq.cmd_latest(con, args)
    assert "10:59:50" in digest and "FAIL" in digest
    args2 = SimpleNamespace(
        wt="",
        gate="qa",
        run=None,
        json=False,
        full=False,
        brief=False,
        limit=20,
        any_run=False,
    )
    fails = gq.cmd_failures(con, args2)
    assert "LEG FAIL: pytest" in fails and "LEG FAIL: static_checks" in fails
    con.close()


def test_warning_lines_are_indexed_as_warn_artifacts(corpus):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = _gate_block(now, now) + (
        "\n## ty-tests (OK)\n\n"
        "helpers/example.py:12:5: warning[unresolved] advisory diagnostic\n"
        "WARNING: retained advisory warning\n"
        "UserWarning: deprecated fixture\n"
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    records = json.loads(
        gq.cmd_artifacts(
            con,
            SimpleNamespace(
                run=None,
                kind=None,
                status="warn",
                gate="qa",
                wt="",
                last=10,
                json=True,
            ),
        )
    )
    assert len(records) == 3
    assert {record["message"] for record in records} == {
        "helpers/example.py:12:5: warning[unresolved] advisory diagnostic",
        "WARNING: retained advisory warning",
        "UserWarning: deprecated fixture",
    }
    digest = gq.cmd_latest(con, SimpleNamespace(wt="", gate="qa", run=None, json=False))
    assert "warnings: 3" in digest
    recent = gq.cmd_recent(con, SimpleNamespace(wt="", gate="qa", last=10, tests=False))
    assert "warnings=3" in recent
    con.close()


def test_junit_ingestion_and_fallback(corpus):
    rep = corpus / "qa_report.md"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(rep, _gate_block(now, now, fail=True))
    junit_dir = corpus / ".junit"
    _write(junit_dir / "qa.junit.xml", JUNIT)
    # junit mtime now; make the run window cover it by regenerating the
    # report's Generated from NOW (parser allows [start-120s, gen+300s])
    con = gq.connect()
    gq.refresh(con)
    rows = con.execute(
        "SELECT node_id, outcome FROM test_facts WHERE outcome != 'passed'"
    ).fetchall()
    assert ("tests/test_x.py::test_bad", "failed") in rows
    # -ra fallback line from the report text also lands (legacy blocks)
    con.close()


def test_test_metadata_writer_emits_phases_and_markers(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    manifest = tmp_path / "qa.metadata.json"
    config = SimpleNamespace(getoption=lambda name: str(manifest))
    session = SimpleNamespace(config=config)
    monkeypatch.setattr(test_conftest, "_test_metadata_items", {})
    monkeypatch.setattr(test_conftest, "_test_metadata_reports", {})
    node_id = "tests/test_x.py::test_a"
    monkeypatch.setitem(
        test_conftest._test_metadata_items,
        node_id,
        {
            "node_id": node_id,
            "file": "tests/test_x.py",
            "file_line": 12,
            "markers": ["live"],
        },
    )
    monkeypatch.setitem(
        test_conftest._test_metadata_reports,
        node_id,
        {"call": {"seconds": 0.25, "outcome": "passed"}},
    )
    test_conftest._write_test_metadata(session)
    payload = json.loads(manifest.read_text())
    assert payload["schema"] == "test-metadata.v1"
    assert payload["tests"][0]["markers"] == ["live"]
    assert payload["tests"][0]["phases"]["call"]["seconds"] == 0.25


def test_test_metadata_writer_filters_unexecuted_xdist_items(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    manifest = tmp_path / "qa.metadata.json"
    config = SimpleNamespace(getoption=lambda name: str(manifest))
    session = SimpleNamespace(config=config)
    monkeypatch.setattr(test_conftest, "_test_metadata_items", {})
    monkeypatch.setattr(test_conftest, "_test_metadata_reports", {})
    monkeypatch.setitem(
        test_conftest._test_metadata_items,
        "tests/test_x.py::test_run",
        {
            "node_id": "tests/test_x.py::test_run",
            "file": "tests/test_x.py",
            "file_line": 1,
            "markers": [],
        },
    )
    monkeypatch.setitem(
        test_conftest._test_metadata_items,
        "tests/test_x.py::test_other_worker",
        {
            "node_id": "tests/test_x.py::test_other_worker",
            "file": "tests/test_x.py",
            "file_line": 2,
            "markers": [],
        },
    )
    monkeypatch.setitem(
        test_conftest._test_metadata_reports,
        "tests/test_x.py::test_run",
        {"call": {"seconds": 0.1, "outcome": "passed"}},
    )
    test_conftest._write_test_metadata(session)
    worker_path = tmp_path / "qa.metadata.gw0.json"
    payload = json.loads(worker_path.read_text())
    assert payload["worker"] == "gw0"
    assert [item["node_id"] for item in payload["tests"]] == ["tests/test_x.py::test_run"]


def test_junit_facts_normalize_metadata_and_fingerprints(corpus):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(corpus / "qa_report.md", _gate_block(now, now, fail=True))
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT_FACTS)
    _write(
        corpus / ".junit" / "qa.metadata.json",
        json.dumps(
            {
                "schema": "test-metadata.v1",
                "worker": "gw2",
                "tests": [
                    {
                        "node_id": "tests/test_facts.py::test_pass",
                        "file": "tests/test_facts.py",
                        "file_line": 42,
                        "markers": ["live"],
                        "phases": {
                            "setup": {"seconds": 0.01, "outcome": "passed"},
                            "call": {"seconds": 0.09, "outcome": "passed"},
                        },
                        "worker": "gw2",
                    }
                ],
            }
        ),
    )
    con = gq.connect()
    gq.refresh(con)
    rows = con.execute(
        "SELECT node_id, file, outcome, phase, phase_seconds_json, markers_json, file_line, "
        "worker, error_fingerprint, artifact_schema FROM test_facts ORDER BY node_id"
    ).fetchall()
    assert len(rows) == 5
    passed = next(row for row in rows if row[0].endswith("::test_pass"))
    assert passed[1] == "tests/test_facts.py"
    assert passed[2] == "passed"
    assert passed[3] == "total"
    assert json.loads(passed[4])["call"]["seconds"] == 0.09
    assert passed[5] == '["live"]'
    assert passed[6] == 42
    assert passed[7] == "gw2"
    assert passed[9] == gq.TEST_ARTIFACT_SCHEMA
    failed = [row for row in rows if row[0].endswith(("::test_fail_a", "::test_fail_b"))]
    assert failed[0][8] == failed[1][8]
    assert all(row[8] for row in failed)
    assert one(con, "SELECT artifact_schema FROM runs")[0] == gq.TEST_ARTIFACT_SCHEMA
    con.close()


def test_junit_facts_read_zstd_sidecars(corpus):
    """gate_artifact_sidecar_zstd S2: retained sidecars arrive as
    <gate>.metadata.json.zst; the reader must decompress them and enrich
    test_facts exactly like the plain form (markers, worker, file_line,
    phases). A corrupt frame is skipped like a JSONDecodeError, never a
    refresh crash."""
    from compression.zstd import compress

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(corpus / "qa_report.md", _gate_block(now, now, fail=True))
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT_FACTS)
    payload = json.dumps(
        {
            "schema": "test-metadata.v1",
            "worker": "gw3",
            "tests": [
                {
                    "node_id": "tests/test_facts.py::test_pass",
                    "file": "tests/test_facts.py",
                    "file_line": 42,
                    "markers": ["live"],
                    "phases": {
                        "setup": {"seconds": 0.01, "outcome": "passed"},
                        "call": {"seconds": 0.09, "outcome": "passed"},
                    },
                    "worker": "gw3",
                }
            ],
        }
    )
    (corpus / ".junit" / "qa.metadata.json.zst").write_bytes(compress(payload.encode()))
    # garbage frame: must be skipped, not fatal
    (corpus / ".junit" / "qa.metadata.gw9.json.zst").write_bytes(b"not a zstd frame")
    con = gq.connect()
    gq.refresh(con)
    row = one(
        con,
        "SELECT file, markers_json, file_line, worker FROM test_facts "
        "WHERE node_id = 'tests/test_facts.py::test_pass'",
    )
    # worker comes from the junit property (gw2) — props take precedence over
    # the sidecar; markers/file_line exist ONLY in the sidecar, so they are
    # the proof the .zst form was read.
    assert row == ("tests/test_facts.py", '["live"]', 42, "gw2")
    con.close()


def test_retained_zstd_junit_rebuilds_test_facts(corpus):
    """gate_artifact_sidecar_zstd S5: retained junit arrives as
    <gate>.junit.xml.zst; _retained_artifact_junit must feed the .zst path
    into runs.junit_path and _junit_facts must parse it (with the .zst
    sidecar enrichment) exactly like the plain form."""
    from compression.zstd import compress

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/qa/run-zst"
    retained = corpus / artifact_dir
    retained.mkdir(parents=True, exist_ok=True)
    (retained / "qa.junit.xml.zst").write_bytes(compress(JUNIT_FACTS.encode()))
    payload = json.dumps(
        {
            "schema": "test-metadata.v1",
            "worker": "gw1",
            "tests": [
                {
                    "node_id": "tests/test_facts.py::test_pass",
                    "file": "tests/test_facts.py",
                    "file_line": 42,
                    "markers": ["integration"],
                    "phases": {"call": {"seconds": 0.1, "outcome": "passed"}},
                    "worker": "gw1",
                }
            ],
        }
    )
    (retained / "qa.metadata.json.zst").write_bytes(compress(payload.encode()))
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    row = one(con, "SELECT artifact_state, junit_path FROM runs")
    assert row[0] == "retained"
    assert row[1].endswith("qa.junit.xml.zst")
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == 5
    fact = one(
        con,
        "SELECT file, markers_json, file_line FROM test_facts "
        "WHERE node_id = 'tests/test_facts.py::test_pass'",
    )
    # markers are the UNION of junit properties (live) and sidecar
    # markers (integration) — gate_query.py merges both, sorted.
    assert fact == ("tests/test_facts.py", '["integration","live"]', 42)
    con.close()


def test_output_verb_reads_zstd_step_log(corpus):
    """gate_artifact_sidecar_zstd S6: retained step logs arrive as
    <gate>.<label>.log.zst; cmd_output must list, resolve, and serve them
    byte-identically to the plain form (plain logs stay readable)."""
    from compression.zstd import compress

    now = datetime.now().strftime(gq._TS_FMT)
    artifact_dir = ".artifacts/qa/run-out"
    retained = corpus / artifact_dir
    retained.mkdir(parents=True, exist_ok=True)
    log_lines = ["collected 3 items", *[f"noise-{i}" for i in range(50)], "FAILED tests/test_x.py"]
    (retained / "qa.pytest.log.zst").write_bytes(compress(("\n".join(log_lines) + "\n").encode()))
    block = _gate_block(now, now, fail=True).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    base = SimpleNamespace(run=None, gate="qa", wt="", leg="pytest", grep=None, tail=5)
    out = gq.cmd_output(con, base)
    assert "qa.pytest.log.zst: 52 line(s)" in out
    assert "FAILED tests/test_x.py" in out and "noise-0" not in out
    base.tail = 0
    assert "noise-0" in gq.cmd_output(con, base)
    base.grep = "failed"
    assert "1 of 52 line(s) matching 'failed'" in gq.cmd_output(con, base)
    # unknown leg names what IS retained instead of failing silently
    base.leg, base.grep = "type_check", None
    assert "retained legs: pytest" in gq.cmd_output(con, base)
    # no --leg lists the retained set (both suffixes)
    base.leg = None
    assert "qa.pytest.log.zst" in gq.cmd_output(con, base)
    con.close()


def test_junit_node_id_rebuilds_class_segments_as_node_ids():
    """JUnit flattens the dotted path; only module segments become paths.

    Regression guard for the 2026-11-09 finding: treating every dot as a
    path separator fabricated tests/test_x/TestThing.py for every
    class-based test (821 of 1007 indexed files, 3527 of 5838 rows),
    which silently disabled --marker filtering (118 of 783 integration
    tests matched) and per-file history.
    """
    assert gq._junit_node_id("tests.test_x", "test_plain") == "tests/test_x.py::test_plain"
    assert (
        gq._junit_node_id("tests.test_x.TestThing", "test_it")
        == "tests/test_x.py::TestThing::test_it"
    )
    assert (
        gq._junit_node_id("tests.test_pkg.test_x.TestOuter.TestInner", "test_deep")
        == "tests/test_pkg/test_x.py::TestOuter::TestInner::test_deep"
    )
    assert (
        gq._junit_node_id("tests.test_query_helpers.TestLabelToTable", "test_belongs_to")
        == "tests/test_query_helpers.py::TestLabelToTable::test_belongs_to"
    )
    # Parametrised ids carry the bracket suffix in name; it must survive.
    assert (
        gq._junit_node_id("tests.test_ranges.TestParseRange", "test_accepts[45min-expected7]")
        == "tests/test_ranges.py::TestParseRange::test_accepts[45min-expected7]"
    )
    # Empty classname -> the bare name (pytest can emit it).
    assert gq._junit_node_id("", "test_bare") == "test_bare"


def test_retained_worktree_artifact_rebuilds_test_facts(corpus):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/qa/run-1"
    wt_root = corpus / "wt" / "graph_algos"
    retained = wt_root / artifact_dir
    _write(retained / "qa.junit.xml", JUNIT_FACTS)
    _write(
        retained / "qa.metadata.json",
        json.dumps(
            {
                "schema": "test-metadata.v1",
                "worker": "gw1",
                "tests": [
                    {
                        "node_id": "tests/test_facts.py::test_pass",
                        "file": "tests/test_facts.py",
                        "file_line": 42,
                        "markers": ["integration"],
                        "phases": {"call": {"seconds": 0.1, "outcome": "passed"}},
                        "worker": "gw1",
                    }
                ],
            }
        ),
    )
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}  ·  **Worktree:** graph_algos",
    )
    _write(wt_root / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    row = one(
        con,
        "SELECT wt, artifact_dir, artifact_state, junit_path FROM runs",
    )
    assert row[:3] == ("graph_algos", artifact_dir, "retained")
    assert str(retained / "qa.junit.xml") in row[3]
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == 5
    digest = gq.cmd_latest(con, SimpleNamespace(wt="graph_algos", gate="qa", run=None, json=False))
    assert "artifacts: retained" in digest
    assert "junit=" in digest and "qa.junit.xml" in digest
    con.execute("DELETE FROM test_facts")
    gq.refresh(con, full=True)
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == 5
    con.close()


def test_connect_clears_junit_paths_of_deleted_copies(corpus):
    """Per-run junit copies are not retained (2026-11-29): a runs row whose
    junit_path names a deleted copy must not keep advertising it. The facts
    stay; artifact_state is recomputed from what the dir still holds."""
    from compression.zstd import compress

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/qa/run-gone"
    retained = corpus / artifact_dir
    retained.mkdir(parents=True, exist_ok=True)
    (retained / "qa.junit.xml.zst").write_bytes(compress(JUNIT_FACTS.encode()))
    (retained / "qa.pytest.log.zst").write_bytes(compress(b"line\n"))
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    facts_before = one(con, "SELECT COUNT(*) FROM test_facts")[0]
    row = one(con, "SELECT artifact_state, junit_path FROM runs")
    assert row[0] == "retained" and row[1].endswith("qa.junit.xml.zst")
    con.close()
    (retained / "qa.junit.xml.zst").unlink()
    con = gq.connect()
    assert one(con, "SELECT artifact_state, junit_path FROM runs") == ("logs", None)
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == facts_before
    out = gq.cmd_latest(
        con,
        SimpleNamespace(run=None, gate="qa", wt="", json=False, brief=False, full=False, limit=10),
    )
    assert "junit=" not in out
    assert gq._heal_dead_junit_paths(con) == 0  # idempotent
    con.close()


def test_reparse_without_junit_carries_facts_forward(corpus):
    """Per-run junit copies are not retained any more (operator ruling
    2026-11-29), so a full re-parse cannot reach the junit of an old run.
    The facts indexed when the run happened must survive the re-parse under
    the new run_id instead of being dropped and re-derived as degraded
    -ra text rows."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/qa/run-carry"
    _write(corpus / artifact_dir / "qa.junit.xml", JUNIT_CLASS_BASED)
    block = _gate_block(now, now, fail=True).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    before = one(con, "SELECT run_id, COUNT(*) FROM test_facts GROUP BY run_id")
    assert before[1] > 0
    # the per-run copy is gone and the block is re-parsed from scratch
    (corpus / artifact_dir / "qa.junit.xml").unlink()
    gq.refresh(con, full=True)
    after = one(con, "SELECT run_id, COUNT(*) FROM test_facts GROUP BY run_id")
    assert after[1] == before[1]
    assert one(con, "SELECT COUNT(*) FROM runs")[0] == 1
    assert (
        one(con, "SELECT COUNT(*) FROM test_facts WHERE artifact_schema = 'test-facts.text-ra'")[0]
        == 0
    )
    con.close()


def test_missing_retained_artifact_is_explicit(corpus):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        "**Python:** 3.14.0  ·  **Artifacts:** .artifacts/qa/missing",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    assert one(con, "SELECT artifact_state FROM runs")[0] == "missing"
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == 0
    con.close()


def test_corrupt_retained_artifact_is_explicit(corpus):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/qa/corrupt"
    _write(corpus / artifact_dir / "qa.junit.xml", "<testsuites>")
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    assert one(con, "SELECT artifact_state FROM runs")[0] == "corrupt"
    assert one(con, "SELECT COUNT(*) FROM test_facts")[0] == 0
    con.close()


def test_junit_suppresses_fallback_dupes(corpus):
    rep = corpus / "qa_report.md"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # block contains a -ra FAILED line AND junit covers the same failure
    block = _gate_block(now, now, fail=True) + "FAILED tests/test_x.py::test_bad - assert 1 == 2\n"
    _write(rep, block)
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT)
    con = gq.connect()
    gq.refresh(con)
    rows = con.execute(
        "SELECT outcome, COUNT(*) FROM test_facts WHERE node_id = 'tests/test_x.py::test_bad' GROUP BY outcome"
    ).fetchall()
    assert rows == [("failed", 1)]  # junit once, fallback suppressed
    con.close()


def test_timing_history(corpus):
    rep = corpus / "perf_report.md"
    for i, (gen, bt) in enumerate(
        [("2026-09-23 10:00:00", "3.00"), ("2026-09-23 11:00:00", "4.00")]
    ):
        _write(rep, PERF_BLOCK.format(gen=gen, start=gen, bt=bt))
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(leg="graph_l1_betweenness", last=10)
    out = gq.cmd_timing(con, args)
    assert "4.00s" in out and "median" in out and "budget 8.0s" in out
    con.close()


def test_compare_and_historical_test_queries(corpus):
    now = datetime.now()
    gen_a = (now - timedelta(minutes=2)).strftime(gq._TS_FMT)
    gen_b = (now - timedelta(minutes=1)).strftime(gq._TS_FMT)
    retained_a = corpus / ".artifacts" / "qa" / "run-a"
    retained_b = corpus / ".artifacts" / "qa" / "run-b"
    _write(retained_a / "qa.junit.xml", JUNIT_HISTORY_A)
    _write(retained_b / "qa.junit.xml", JUNIT_HISTORY_B)
    block_a = _gate_block(gen_a, gen_a).replace(
        "**Python:** 3.14.0",
        "**Python:** 3.14.0  ·  **Artifacts:** .artifacts/qa/run-a",
    )
    block_b = (
        _gate_block(gen_b, gen_b)
        .replace(
            "**Python:** 3.14.0",
            "**Python:** 3.14.0  ·  **Artifacts:** .artifacts/qa/run-b",
        )
        .replace("| pytest | 42.00 | ✓ OK |", "| pytest | 63.00 | ✓ OK |")
    )
    _write(corpus / "qa_report.md", block_a + block_b)
    con = gq.connect()
    gq.refresh(con)
    run_a, run_b = con.execute("SELECT run_id FROM runs ORDER BY started_at").fetchall()
    payload = json.loads(
        gq.cmd_compare(
            con,
            SimpleNamespace(run_a=run_a[0], run_b=run_b[0], gate="qa", json=True),
        )
    )
    assert payload["legs"]["changed"][0]["delta_s"] == 21.0
    assert payload["tests"]["failed_added"] == ["tests/test_history.py::test_added"]
    assert payload["tests"]["failed_removed"] == ["tests/test_history.py::test_fail"]
    assert payload["tests"]["outcome_changes"][0]["node_id"] == "tests/test_history.py::test_fail"
    assert "outcome changes" in gq.cmd_compare(
        con,
        SimpleNamespace(run_a=run_a[0], run_b=run_b[0], gate="qa", json=False),
    )
    legacy = json.loads(
        gq.cmd_tests(
            con, SimpleNamespace(run=run_a[0], outcome="all", json=True, limit=50, group_by=None)
        )
    )
    assert len(legacy) == 3
    history_args = SimpleNamespace(
        run=None,
        node="tests/test_history.py::test_stable",
        marker=None,
        slowest=False,
        last=10,
        gate="qa",
        wt="",
        json=True,
        outcome="all",
    )
    history = json.loads(gq.cmd_tests(con, history_args))
    assert [row["outcome"] for row in history] == ["passed", "passed"]
    assert history[0]["markers"] == ["integration"]
    history_args.node = None
    history_args.marker = "integration"
    marker_rows = json.loads(gq.cmd_tests(con, history_args))
    assert len(marker_rows) == 2
    history_args.marker = None
    history_args.slowest = True
    history_args.json = False
    slowest = gq.cmd_tests(con, history_args)
    assert "serial testcase seconds (not wall time)" in slowest
    con.close()


def test_failure_clusters_use_normalized_fingerprints(corpus):
    now = datetime.now()
    gen_a = (now - timedelta(minutes=2)).strftime(gq._TS_FMT)
    gen_b = (now - timedelta(minutes=1)).strftime(gq._TS_FMT)
    for run, generated in (("run-a", gen_a), ("run-b", gen_b)):
        _write(corpus / ".artifacts" / "qa" / run / "qa.junit.xml", JUNIT_FACTS)
        block = _gate_block(generated, generated).replace(
            "**Python:** 3.14.0",
            f"**Python:** 3.14.0  ·  **Artifacts:** .artifacts/qa/{run}",
        )
        _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    clusters = json.loads(
        gq.cmd_clusters(
            con,
            SimpleNamespace(fingerprint=None, last=10, json=True),
        )
    )
    failure_cluster = next(
        cluster for cluster in clusters if len(cluster["affected_node_ids"]) == 2
    )
    assert failure_cluster["run_count"] == 2
    assert failure_cluster["distinct_commits"] == 1
    assert len(failure_cluster["sources"]) == 2
    assert all(source["junit"] for source in failure_cluster["sources"])
    selected = json.loads(
        gq.cmd_clusters(
            con,
            SimpleNamespace(fingerprint=failure_cluster["fingerprint"], last=10, json=True),
        )
    )
    assert len(selected) == 1
    assert "normalized failure cluster" in gq.cmd_clusters(
        con,
        SimpleNamespace(fingerprint=None, last=10, json=False),
    )
    con.close()


def test_timing_reports_budget_stats_and_serial_phases(corpus):
    now = datetime.now().strftime(gq._TS_FMT)
    retained = corpus / ".artifacts" / "qa" / "run-1"
    _write(retained / "qa.junit.xml", JUNIT_FACTS)
    _write(
        retained / "qa.metadata.json",
        json.dumps(
            {
                "schema": "test-metadata.v1",
                "tests": [
                    {
                        "node_id": "tests/test_facts.py::test_pass",
                        "phases": {
                            "setup": {"seconds": 0.2, "outcome": "passed"},
                            "call": {"seconds": 0.3, "outcome": "passed"},
                            "teardown": {"seconds": 0.1, "outcome": "passed"},
                        },
                    }
                ],
            }
        ),
    )
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        "**Python:** 3.14.0  ·  **Artifacts:** .artifacts/qa/run-1",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    out = gq.cmd_timing(
        con,
        SimpleNamespace(
            leg="pytest",
            last=10,
            pass_only=False,
            critical_path=True,
        ),
    )
    assert "stats:" in out and "p25" in out and "p75" in out
    assert "test phases (serial testcase seconds; not wall time)" in out
    assert "critical-path candidates" in out
    con.close()


def test_generic_artifact_records_include_report_legs_and_manifest(corpus):
    now = datetime.now().strftime(gq._TS_FMT)
    artifact_dir = ".artifacts/qa/run-1"
    retained = corpus / artifact_dir
    _write(
        retained / "ruff.json",
        json.dumps(
            [
                {
                    "filename": "helpers/example.py",
                    "code": "F401",
                    "message": "unused import",
                    "severity": "error",
                }
            ]
        ),
    )
    _write(
        retained / "ty.json",
        json.dumps({"diagnostics": [{"path": "app.py", "message": "unknown type"}]}),
    )
    _write(
        retained / "gate-artifacts.json",
        json.dumps(
            {
                "schema": gq.ARTIFACT_SCHEMA,
                "artifacts": [
                    {
                        "kind": "ruff",
                        "target": "helpers/example.py",
                        "status": "warn",
                        "message": "optional diagnostic",
                        "metadata": {"adapter": "test"},
                    }
                ],
            }
        ),
    )
    block = _gate_block(now, now, fail=True).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    rows = con.execute(
        "SELECT kind, target, status, schema, source_rel FROM artifacts ORDER BY kind, target"
    ).fetchall()
    assert (
        "integrity",
        "static_checks",
        "fail",
        gq.ARTIFACT_SCHEMA,
        "qa_report.md",
    ) in rows
    assert (
        "ruff",
        "helpers/example.py",
        "warn",
        gq.ARTIFACT_SCHEMA,
        str(retained / "gate-artifacts.json"),
    ) in rows
    assert (
        "ruff",
        "helpers/example.py",
        "fail",
        "ruff-json.v1",
        str(retained / "ruff.json"),
    ) in rows
    assert (
        "ty",
        "app.py",
        "fail",
        "ty-json.v1",
        str(retained / "ty.json"),
    ) in rows
    args = SimpleNamespace(
        run=None,
        kind=None,
        status=None,
        gate="qa",
        wt="",
        last=10,
        json=True,
    )
    records = json.loads(gq.cmd_artifacts(con, args))
    assert len(records) == 5
    assert {record["metadata"].get("adapter") for record in records} == {
        "gate-report-leg",
        "test",
        "ruff-json",
        "ty-json",
    }
    args.json = False
    assert "artifact record" in gq.cmd_artifacts(con, args)
    con.close()


def test_integrity_err_head_keeps_summary_without_detail():
    # RELATIONS reports its whole failure on the summary line ("-> errors=42")
    # with no detail lines; a detail-only head recorded NULL for a real FAIL
    # (95 of 230 indexed integrity FAIL legs, 2026-11-09).
    from helpers.misc import search_tui as st

    rows = st._parse_integrity_chunk(
        [
            "## RELATIONS (ERROR-level; gate-failing)",
            "total=60543 type_mismatch=42 -> errors=42",
            "",
            "## DUCKDB CACHE CONSISTENCY (ERROR-level; gate-failing)",
            "drift=0 row_mismatches=2 -> errors=2",
            "  - e_belongs: duckdb=1212 sqlite=1254",
        ]
    )
    assert gq._integrity_err_head(rows, "RELATIONS") == (
        "total=60543 type_mismatch=42 -> errors=42"
    )
    duckdb = gq._integrity_err_head(rows, "DUCKDB CACHE CONSISTENCY")
    assert duckdb is not None
    assert duckdb.startswith("drift=0 row_mismatches=2")
    assert "e_belongs" in duckdb  # detail lines still follow the summary
    assert gq._integrity_err_head(rows, "ABSENT CHECK") is None


def test_output_verb_reads_retained_step_log(corpus):
    # gate_output_fidelity S3: a failing leg's complete stdout is retained
    # beside the junit, so gate_query serves it instead of the reader
    # re-running the leg (different tree, load average, perf verdict).
    now = datetime.now().strftime(gq._TS_FMT)
    artifact_dir = ".artifacts/qa/run-out"
    retained = corpus / artifact_dir
    log_lines = ["collected 3 items", *[f"noise-{i}" for i in range(50)], "FAILED tests/test_x.py"]
    _write(retained / "qa.pytest.log", "\n".join(log_lines) + "\n")
    block = _gate_block(now, now, fail=True).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    base = SimpleNamespace(run=None, gate="qa", wt="", leg="pytest", grep=None, tail=5)
    out = gq.cmd_output(con, base)
    # default tail is a window, not the whole log
    assert "qa.pytest.log: 52 line(s)" in out
    assert "FAILED tests/test_x.py" in out and "noise-0" not in out
    base.tail = 0
    assert "noise-0" in gq.cmd_output(con, base)
    base.grep = "failed"
    assert "1 of 52 line(s) matching 'failed'" in gq.cmd_output(con, base)
    # unknown leg names what IS retained instead of failing silently
    base.leg, base.grep = "type_check", None
    assert "retained legs: pytest" in gq.cmd_output(con, base)
    # no --leg lists the retained set
    base.leg = None
    assert "qa.pytest.log" in gq.cmd_output(con, base)
    con.close()


def test_output_verb_without_artifacts(corpus):
    now = datetime.now().strftime(gq._TS_FMT)
    _write(corpus / "qa_report.md", _gate_block(now, now, fail=True))
    con = gq.connect()
    gq.refresh(con)
    out = gq.cmd_output(
        con, SimpleNamespace(run=None, gate="qa", wt="", leg="pytest", grep=None, tail=10)
    )
    assert "no retained artifact directory" in out
    con.close()


def test_native_artifact_adapters_cover_remaining_formats(corpus):
    now = datetime.now().strftime(gq._TS_FMT)
    artifact_dir = ".artifacts/qa/run-native"
    retained = corpus / artifact_dir
    _write(
        retained / "coverage.json",
        json.dumps({"totals": {"percent": 80, "fail_under": 90}}),
    )
    _write(retained / "coverage.xml", "<coverage>")
    _write(
        retained / "perf.json",
        json.dumps(
            {
                "benchmarks": [
                    {"name": "small", "seconds": 1, "budget_s": 2},
                    {"name": "slow", "seconds": 3, "budget_s": 2},
                ]
            }
        ),
    )
    _write(
        retained / "integrity.json",
        json.dumps({"checks": [{"name": "foreign_keys", "ok": False, "summary": "orphan row"}]}),
    )
    _write(
        retained / "security.sarif",
        json.dumps(
            {
                "runs": [
                    {
                        "results": [
                            {
                                "ruleId": "SQL001",
                                "uri": "app.py",
                                "message": {"text": "unsafe query"},
                            }
                        ]
                    }
                ]
            }
        ),
    )
    _write(retained / "secret-scan.json", "[]")
    _write(
        retained / "frontend.json",
        json.dumps(
            {"diagnostics": [{"file": "app.ts", "message": "implicit any", "severity": "warning"}]}
        ),
    )
    block = _gate_block(now, now).replace(
        "**Python:** 3.14.0",
        f"**Python:** 3.14.0  ·  **Artifacts:** {artifact_dir}",
    )
    _write(corpus / "qa_report.md", block)
    con = gq.connect()
    gq.refresh(con)
    rows = con.execute(
        "SELECT kind, target, status, schema, duration_s FROM artifacts ORDER BY kind, target"
    ).fetchall()
    assert ("coverage", "total", "fail", "coverage-json.v1", None) in rows
    assert ("perf", "small", "pass", "perf-json.v1", 1.0) in rows
    assert ("perf", "slow", "fail", "perf-json.v1", 3.0) in rows
    assert ("integrity", "foreign_keys", "fail", "integrity-json.v1", None) in rows
    assert ("security", "app.py", "fail", "sarif.v1", None) in rows
    assert ("security", "security", "pass", "secret-scan-json.v1", None) in rows
    assert ("frontend", "app.ts", "warn", "frontend-json.v1", None) in rows
    assert not any(row[3] == "coverage-xml.v1" for row in rows)
    assert len(rows) == 8
    con.close()


def test_rotation_archive_and_readback(corpus):
    rep = corpus / "qa_report.md"
    gens = [f"2026-09-23 {h:02d}:00:00" for h in range(8)]
    for g in gens:
        _write(rep, _gate_block(g, g))
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(apply=False, keep_runs=4, max_mb=0.000001)  # force plan
    plan = gq.cmd_rotate(con, args)
    assert "ROTATION PLAN" in plan
    args.apply = True
    gq.cmd_rotate(con, args)
    # live file keeps last 4 runs; archive holds the first 4
    live = rep.read_text()
    assert (
        "2026-09-23 03:00:00" not in live
        and "2026-09-23 04:00:00" in live
        and "2026-09-23 07:00:00" in live
    )
    archs = list((corpus / "archives").rglob("*.zst"))
    assert len(archs) == 1
    from compression.zstd import decompress

    raw = decompress(archs[0].read_bytes()).decode()
    assert "2026-09-23 00:00:00" in raw and "2026-09-23 03:00:00" in raw
    # index still answers: 8 runs total, archived ones flagged
    n = one(con, "SELECT COUNT(*) FROM runs")[0]
    n_arch = one(con, "SELECT COUNT(*) FROM runs WHERE arch_path IS NOT NULL")[0]
    assert n == 8 and n_arch == 4
    # incremental refresh after rotation: no dupes, no re-parse
    counts = gq.refresh(con)
    assert counts["runs"] == 0
    assert one(con, "SELECT COUNT(*) FROM runs")[0] == 8
    con.close()


def test_rotation_rebases_live_offsets(corpus):
    """Surviving header_offsets must shift by the archived prefix.

    Regression (2026-11-19): the first rotation rebased parse_state but not
    the live runs rows, so every later rotation cut further past the tail.
    On outputs/database_integrity_report.md the drift accumulated to 34 MB
    and the final cut (header_offset 172,135,656 vs a 154,375,253-byte
    file) archived the WHOLE report and truncated it to 0 bytes.
    """
    rep = corpus / "qa_report.md"
    gens = [f"2026-09-23 {h:02d}:00:00" for h in range(20)]
    for g in gens:
        _write(rep, _gate_block(g, g))
    con = gq.connect()
    gq.refresh(con)
    size_before = rep.stat().st_size
    gq.cmd_rotate(con, SimpleNamespace(apply=True, keep_runs=6, max_mb=0.000001))
    size_after = rep.stat().st_size
    assert 0 < size_after < size_before, "rotation must keep a non-empty tail"
    live = con.execute(
        "SELECT run_id, header_offset FROM runs WHERE arch_path IS NULL ORDER BY header_offset"
    ).fetchall()
    assert len(live) == 6
    assert all(off < size_after for _, off in live)
    raw = rep.read_bytes()
    for run_id, off in live:
        nbytes = one(con, "SELECT nbytes FROM runs WHERE run_id = ?", (run_id,))[0]
        block = raw[off : off + nbytes].decode()
        assert "make qa" in block, f"run {run_id} offset {off} points at no block head"
    # a second rotation must not compound drift
    gq.cmd_rotate(con, SimpleNamespace(apply=True, keep_runs=4, max_mb=0.000001))
    size_after2 = rep.stat().st_size
    assert size_after2 > 0
    live2 = con.execute(
        "SELECT header_offset FROM runs WHERE arch_path IS NULL ORDER BY header_offset"
    ).fetchall()
    assert all(off < size_after2 for (off,) in live2)
    con.close()


def test_rotation_never_archives_whole_file(corpus):
    """A cut at/after EOF must be refused, not silently swallow the file.

    The pre-fix path called f.read(prefix_end) with prefix_end past EOF,
    which returns the ENTIRE file: it was archived and the live report was
    rewritten with an empty tail.
    """
    rep = corpus / "qa_report.md"
    gens = [f"2026-09-23 {h:02d}:00:00" for h in range(8)]
    for g in gens:
        _write(rep, _gate_block(g, g))
    con = gq.connect()
    gq.refresh(con)
    con.execute("UPDATE runs SET header_offset = header_offset + 1000000")
    size_before = rep.stat().st_size
    out = gq.cmd_rotate(con, SimpleNamespace(apply=True, keep_runs=4, max_mb=0.000001))
    assert rep.stat().st_size == size_before, "file must be untouched when the cut is bogus"
    assert "nothing to rotate" in out
    con.close()


def test_worktree_copy_namespacing(corpus):
    wt_rep = corpus / "wt" / "graph_algos" / "qa_report.md"
    _write(wt_rep, _gate_block("2026-09-23 12:00:00", "2026-09-23 11:59:50"))
    con = gq.connect()
    gq.refresh(con)
    r = con.execute("SELECT wt, gate FROM runs").fetchone()
    assert r == ("graph_algos", "qa")
    con.close()


def test_enriched_meta_parsed(corpus):
    rep = corpus / "qa_report.md"
    _write(rep, _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50", exit_code=1))
    con = gq.connect()
    gq.refresh(con)
    commit, exit_code = one(con, "SELECT commit_sha, exit_code FROM runs")
    assert commit == "abc1234" and exit_code == 1
    con.close()


def test_default_gate_is_qa_and_all_escapes(corpus):
    # a NEWER perf run must not shadow the newest QA run (default gate: qa)
    _write(
        corpus / "perf_report.md",
        PERF_BLOCK.format(gen="2026-09-23 12:00:00", start="2026-09-23 12:00:00", bt="3.5"),
    )
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"),
    )
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(wt="", run=None, json=False)
    args.gate = "qa"
    assert "qa" in gq.cmd_latest(con, args)
    args.gate = "all"
    assert "perf" in gq.cmd_latest(con, args)
    con.close()


def test_recent_failures_cross_run(corpus):
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"),
    )
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50", fail=True),
    )
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(wt="", gate="qa", run=None, json=False)
    args.full, args.brief, args.limit, args.any_run = False, False, 20, False
    args.recent = 10
    out = gq.cmd_failures(con, args)
    assert "1 of the last 2 qa runs failed" in out
    assert "run 2" in out and "static_checks" in out and "pytest" in out
    con.close()


def test_legacy_exit_backfill_and_leg_err_head(corpus):
    rep = corpus / "qa_report.md"
    block = _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50", fail=True)
    legacy = block.replace("**Exit:** 1\n\n", "")  # pre-enrichment block
    assert "**Exit:**" not in legacy
    _write(rep, legacy)
    con = gq.connect()
    gq.refresh(con)
    (exit_code,) = one(con, "SELECT exit_code FROM runs")
    assert exit_code == 1  # derived from the gate FAIL verdict row
    (err_head,) = one(con, "SELECT err_head FROM legs WHERE leg = 'static_checks'")
    assert err_head and "static-check failure" in err_head
    con.close()


def test_wt_alias_visible_in_help(capsys):
    with pytest.raises(SystemExit) as e:
        gq.main(["latest", "--help"])
    assert e.value.code == 0
    out = " ".join(capsys.readouterr().out.split())  # argparse wraps lines
    assert "-wt" in out and "--wt" in out and "both work" in out


@pytest.mark.parametrize(
    "argv", [["recent", "--last", "-5"], ["timing", "--leg", "x", "--last", "-1"]]
)
def test_negative_last_is_a_usage_error_not_a_binder_error(argv, capsys):
    # a negative --last used to reach `LIMIT ?` and die in the DuckDB binder
    with pytest.raises(SystemExit) as e:
        gq.main(argv)
    assert e.value.code == 2
    assert "must be >= 0" in capsys.readouterr().err


def test_wt_single_dash_alias(corpus, capsys, monkeypatch):
    _write(
        corpus / "wt" / "graph_algos" / "qa_report.md",
        _gate_block("2026-09-23 12:00:00", "2026-09-23 11:59:50"),
    )
    monkeypatch.chdir(corpus.parent)
    assert gq.main(["latest", "-wt", "graph_algos"]) == 0
    out = capsys.readouterr().out
    assert "qa@graph_algos" in out and "11:59:50" in out


def test_recent_history_view(corpus):
    # pass run, fail run, pass run — all three listed, newest first
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"),
    )
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 11:00:00", "2026-09-23 10:59:50", fail=True),
    )
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 12:00:00", "2026-09-23 11:59:50"),
    )
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(wt="", gate="qa", last=10, tests=True)
    out = gq.cmd_recent(con, args)
    assert out.count("PASS") == 2 and out.count("FAIL") == 1
    assert "legs: pytest, static_checks" in out
    args2 = SimpleNamespace(wt="", gate="qa", last=10, tests=False)
    out2 = gq.cmd_recent(con, args2)
    assert "tests:" not in out2 and "FAIL" in out2
    con.close()


def test_latest_gate_all_shows_every_gate(corpus):
    _write(
        corpus / "qa_report.md",
        _gate_block("2026-09-23 10:00:00", "2026-09-23 09:59:50"),
    )
    _write(
        corpus / "perf_report.md",
        PERF_BLOCK.format(gen="2026-09-23 11:00:00", start="2026-09-23 11:00:00", bt="3.5"),
    )
    con = gq.connect()
    gq.refresh(con)
    args = SimpleNamespace(wt="", run=None, json=False, gate="all")
    out = gq.cmd_latest(con, args)
    assert "newest run per gate:" in out and "qa" in out and "perf" in out
    con.close()


def test_cli_end_to_end(corpus, capsys, monkeypatch):
    rep = corpus / "perf_report.md"
    _write(
        rep,
        PERF_BLOCK.format(gen="2026-09-23 10:00:00", start="2026-09-23 10:00:00", bt="3.5"),
    )
    monkeypatch.chdir(corpus.parent)
    assert gq.main(["latest", "--gate", "perf"]) == 0
    assert "graph_l1_betweenness" in capsys.readouterr().out
    assert gq.main(["timing", "--leg", "graph_l1_betweenness"]) == 0
    capsys.readouterr()


JUNIT_SLOWEST = """<testsuites><testsuite tests="3" failures="0">
  <testcase classname="tests.test_order" name="test_fast" time="0.01"/>
  <testcase classname="tests.test_order" name="test_mid" time="1.10"/>
  <testcase classname="tests.test_order" name="test_heavy" time="3.25"/>
</testsuite></testsuites>"""


def test_tests_slowest_ranks_descending(corpus):
    """`tests --run N --slowest` must rank seconds DESC (gate_wall_time_reclaim
    S5). The legacy --run branch had no ORDER BY, so it returned pytest
    execution order — the FASTEST tests first — and a timing analysis reading
    the default sort reported the opposite of the truth (found 2026-10-01:
    run 1155's 92.25s critical-path test was invisible under 0.01s rows)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(corpus / "qa_report.md", _gate_block(now, now))
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT_SLOWEST)
    con = gq.connect()
    gq.refresh(con)
    run_row = con.execute("SELECT MAX(run_id) FROM test_facts").fetchone()
    assert run_row is not None
    run_id = run_row[0]
    out = gq.cmd_tests(
        con,
        SimpleNamespace(
            run=run_id, outcome="all", slowest=True, json=False, limit=50, group_by=None
        ),
    )
    header, *lines = out.splitlines()
    assert "showing 3 of 3 row(s)" in header
    secs = [float(line.split("(")[1].rstrip("s)")) for line in lines]
    assert secs == [3.25, 1.10, 0.01]
    con.close()


def test_filter_clause_registry_has_allowed_keys():
    # The registry is the sole allowlist for WHERE-clause filter fragments in
    # this module; the allowed key list is part of the published surface.
    assert gq._filter_clause is not None
    assert gq._FILTER_CLAUSES == {
        "notfail_notskip": (
            " AND {table}.status NOT LIKE '%FAIL%' AND {table}.status NOT LIKE '%SKIP%'"
        ),
    }
    assert gq._FILTER_CLAUSE_TABLES == ("b", "l", "r", "a", "tf")


def test_filter_clause_unknown_key_raises_keyerror():
    # Mutation test: a fragment key not in the allowlist must fail loudly.
    with pytest.raises(KeyError):
        gq._filter_clause("b", "notanallowlistedkey")


def test_filter_clause_unknown_table_raises_keyerror():
    # Mutation test: a table alias not in the allowlist must fail loudly.
    with pytest.raises(KeyError):
        gq._filter_clause("x", "notfail_notskip")


def test_filter_clause_regression_matches_legacy_clause():
    # The registry must reproduce exactly the literal clauses the old ternaries
    # emitted, so the pass_only branch is behaviorally unchanged.
    ok = gq._filter_clause("b", "notfail_notskip")
    assert ok == " AND b.status NOT LIKE '%FAIL%' AND b.status NOT LIKE '%SKIP%'"
    ok_l = gq._filter_clause("l", "notfail_notskip")
    assert ok_l == " AND l.status NOT LIKE '%FAIL%' AND l.status NOT LIKE '%SKIP%'"
    assert gq._filter_clause("r", "notfail_notskip") == (
        " AND r.status NOT LIKE '%FAIL%' AND r.status NOT LIKE '%SKIP%'"
    )


def test_cmd_timing_pass_only_uses_registry_filter(corpus):
    # Regression / integration: pass_only must keep only non-failing bench rows,
    # exercising the registry accessor and the two-legged cmd_timing fallback.
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rep = corpus / "perf_report.md"
    _write(rep, PERF_BLOCK.format(gen=now, start=now, bt="3.00"))
    _write(
        rep,
        PERF_BLOCK.format(gen=now, start=now, bt="4.00").replace("✓ OK", "✗ FAIL"),
    )
    con = gq.connect()
    gq.refresh(con)

    args = SimpleNamespace(leg="graph_l1_betweenness", last=10)
    out_all = gq.cmd_timing(con, args)
    assert "3.00s" in out_all and "4.00s" in out_all
    assert "no history for" not in out_all

    args_pass = SimpleNamespace(leg="graph_l1_betweenness", last=10, pass_only=True)
    out_pass = gq.cmd_timing(con, args_pass)
    assert "3.00s" in out_pass
    assert "4.00s" not in out_pass
    assert "no history for" not in out_pass
    con.close()


# ── gate_output_fidelity S4: the non-runner lanes ───────────────────────
# perf / maint / integrity / verify never ride run_gate_report, so before
# 2026-11-09 they retained NOTHING: every perf run indexed as
# artifact_state='not_collected' and `gate_query output` could not reach a
# single leg. These pin the layout + the index plumbing.


_INTEGRITY_BLOCK = """# FinData Knowledge Graph — Database Integrity Report

**Generated:** {gen}  ·  **Database:** `memory/research.db`  ·  **Ended:** {gen}  ·  **Elapsed:** 9.0s  ·  **Artifacts:** {artifacts}

## RELATIONS (ERROR-level; gate-failing)
total=1 orphaned=0 -> errors=0

## NOTE TAGS (ERROR-level; gate-failing)
total=2 stale=0 -> errors=0
"""

_VERIFY_BLOCK = """# FinData Knowledge Graph — Notes Verification Report

**Generated:** {gen}  ·  **Started:** {gen}  ·  **Elapsed:** 1.0s  ·  **Project Root:** `/repo`  ·  **Artifacts:** {artifacts}

| Metric | Value |
|---|---|
| Total Files Checked | 3 |
| Errors | 1 |
| Warnings | 0 |

## ERRORS (gate-failing)

### yaml_structure (1)
- a.md: boom

## Verdict

⚠️  Found 1 errors that need attention.
"""


PERF_BLOCK_WITH_ARTIFACTS = """# make perf — benchmark report

**Generated:** {gen}  ·  **Started:** {gen}  ·  **Ended:** {gen}  ·  **Elapsed:** 10.0s  ·  **Python:** 3.14.0  ·  **Artifacts:** {artifacts}
**Exit:** 1

| Benchmark | Time (s) | Budget | Status |
|---|---|---|---|
| graph_l1_centrality | 2.50 | 5.0s | ✓ OK |
| derive_events | 3.23 | 3.0s | ✗ FAIL(budget) |

## derive_events (FAILED)

status: OVER_BUDGET
companies_scanned 396
"""


def test_perf_run_with_logs_only_is_not_missing(corpus):
    """A perf run retains per-leg logs and NO junit. Reading that as
    'missing' claimed data loss that was not there; the state is 'logs'."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/perf/20260101T000000-000000"
    _write(
        corpus / artifact_dir / "perf.derive_events.log",
        "--- derive_events: python3 helpers/graph/derive_events.py\ncompanies_scanned 396\n",
    )
    _write(
        corpus / "perf_report.md",
        PERF_BLOCK_WITH_ARTIFACTS.format(gen=now, artifacts=artifact_dir),
    )
    con = gq.connect()
    gq.refresh(con)
    state = one(con, "SELECT artifact_state FROM runs")[0]
    assert state == "logs", state
    out = gq.cmd_output(
        con,
        SimpleNamespace(run=None, gate="perf", wt="", leg="derive_events", grep=None, tail=0),
    )
    assert "perf.derive_events.log" in out
    assert "companies_scanned 396" in out
    con.close()


def test_output_verb_lists_perf_legs(corpus):
    """--leg omitted names every retained log — the discovery path a
    perf-only lane needs, since it never writes a junit."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    artifact_dir = ".artifacts/perf/20260101T000001-000000"
    _write(corpus / artifact_dir / "perf.derive_events.log", "x\n")
    _write(corpus / artifact_dir / "perf.doc_query.log", "y\n")
    _write(
        corpus / "perf_report.md",
        PERF_BLOCK_WITH_ARTIFACTS.format(gen=now, artifacts=artifact_dir),
    )
    con = gq.connect()
    gq.refresh(con)
    out = gq.cmd_output(
        con, SimpleNamespace(run=None, gate="perf", wt="", leg=None, grep=None, tail=10)
    )
    assert "perf.derive_events.log" in out and "perf.doc_query.log" in out
    con.close()


def test_integrity_and_verify_store_their_artifact_dir(corpus):
    """integrity/verify wrote their own reports and stored artifact_dir NULL,
    so 791 + 529 indexed runs could never reach a retained log."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    integrity_dir = ".artifacts/integrity/20260101T000002-000000"
    _write(corpus / integrity_dir / "integrity.RELATIONS.log", "total=1 -> errors=0\n")
    _write(
        corpus / "database_integrity_report.md",
        _INTEGRITY_BLOCK.format(gen=now.replace(" ", "T"), artifacts=integrity_dir),
    )
    verify_dir = ".artifacts/verify/20260101T000003-000000"
    _write(corpus / verify_dir / "verify.yaml_structure.log", "- a.md: boom\n")
    _write(
        corpus / "verify_notes_report.md",
        _VERIFY_BLOCK.format(gen=now, artifacts=verify_dir),
    )
    con = gq.connect()
    gq.refresh(con)
    rows = dict(
        con.execute("SELECT gate, artifact_state FROM runs").fetchall(),
    )
    assert rows["integrity"] == "logs", rows
    assert rows["verify"] == "logs", rows
    dirs = dict(con.execute("SELECT gate, artifact_dir FROM runs").fetchall())
    assert dirs["integrity"] == integrity_dir
    assert dirs["verify"] == verify_dir
    con.close()


def test_connect_drops_legacy_tests_table_and_keeps_text_rows(corpus):
    """Single per-test store (gate_query_single_facts_table S1). The legacy
    `tests` table duplicated junit rows already in `test_facts`; its only
    unique rows are -ra text-parsed failures for runs without junit. Those
    must be carried over before the table is dropped, and the drop must be
    idempotent."""
    db = str(corpus / "gate_runs.duckdb")
    con = gq.duckdb.connect(db)
    con.execute(gq.SCHEMA)
    con.execute(
        "CREATE TABLE tests (run_id INTEGER, leg TEXT, node_id TEXT, outcome TEXT, seconds DOUBLE, err_head TEXT, err_blob TEXT)"
    )
    con.execute(
        "INSERT INTO runs (src_rel, gate, started_at, header_offset) VALUES ('qa_report.md', 'qa', now(), 0)"
    )
    run_id = one(con, "SELECT run_id FROM runs")[0]
    con.execute(
        "INSERT INTO test_facts (run_id, leg, node_id, file, outcome, artifact_schema) VALUES (?, 'pytest', 'tests/test_x.py::test_ok', 'tests/test_x.py', 'passed', 'test-facts.v1')",
        [run_id],
    )
    # one row already duplicated in test_facts, one that only `tests` holds
    con.execute(
        "INSERT INTO tests VALUES (?, 'pytest', 'tests/test_x.py::test_ok', 'passed', 0.1, '', '')",
        [run_id],
    )
    con.execute(
        "INSERT INTO tests VALUES (?, 'pytest', 'tests/test_x.py::test_bad', 'failed', NULL, 'FAILED tests/test_x.py::test_bad - assert 1 == 2', NULL)",
        [run_id],
    )
    con.close()

    con = gq.connect()
    tables = {
        row[0]
        for row in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()
    }
    assert "tests" not in tables
    rows = con.execute(
        "SELECT node_id, outcome, file, seconds, artifact_schema FROM test_facts ORDER BY node_id"
    ).fetchall()
    assert rows == [
        ("tests/test_x.py::test_bad", "failed", None, None, "test-facts.text-ra"),
        ("tests/test_x.py::test_ok", "passed", "tests/test_x.py", None, "test-facts.v1"),
    ]
    con.close()
    # second connect is a no-op
    con = gq.connect()
    assert one(con, "SELECT count(*) FROM test_facts")[0] == 2
    con.close()


def test_text_fallback_failures_land_in_test_facts(corpus):
    """A run without junit still reports its -ra failures through the
    `latest` outcome counts and `failures`."""
    rep = corpus / "qa_report.md"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(
        rep, _gate_block(now, now, fail=True) + "FAILED tests/test_x.py::test_bad - assert 1 == 2\n"
    )
    con = gq.connect()
    gq.refresh(con)
    run_id = one(con, "SELECT run_id FROM runs")[0]
    assert one(
        con,
        "SELECT outcome, artifact_schema FROM test_facts WHERE run_id = ? AND outcome != 'passed'",
        [run_id],
    ) == ("failed", "test-facts.text-ra")
    assert "1 failed" in gq.cmd_latest(con, SimpleNamespace(gate="qa", wt="", run=None, json=False))
    out = gq.cmd_tests(
        con,
        SimpleNamespace(
            run=run_id, outcome="all", slowest=False, json=False, limit=50, group_by=None
        ),
    )
    assert "showing 1 of 1 row(s)" in out
    assert "FAILED  tests/test_x.py::test_bad" in out
    con.close()


def test_tests_run_shows_total_and_honours_limit(corpus):
    """`tests --run N` must state how many of the run's rows it shows; the
    old branch capped at 200 rows in execution order without saying so."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(corpus / "qa_report.md", _gate_block(now, now))
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT_SLOWEST)
    con = gq.connect()
    gq.refresh(con)
    run_id = one(con, "SELECT run_id FROM test_facts")[0]
    out = gq.cmd_tests(
        con,
        SimpleNamespace(
            run=run_id, outcome="all", slowest=False, json=False, limit=2, group_by=None
        ),
    )
    header, *lines = out.splitlines()
    assert "showing 2 of 3 row(s)" in header
    assert "3 passed" in header
    assert [line.split("::")[-1].split(" ")[0] for line in lines] == ["test_heavy", "test_mid"]
    rows = json.loads(
        gq.cmd_tests(
            con,
            SimpleNamespace(
                run=run_id, outcome="all", slowest=False, json=True, limit=0, group_by=None
            ),
        )
    )
    assert [row["node_id"] for row in rows] == [
        "tests/test_order.py::test_heavy",
        "tests/test_order.py::test_mid",
        "tests/test_order.py::test_fast",
    ]
    assert rows[0]["seconds"] == 3.25
    assert (
        gq.cmd_tests(
            con,
            SimpleNamespace(
                run=run_id + 1, outcome="all", slowest=False, json=False, limit=50, group_by=None
            ),
        )
        == f"run {run_id + 1} not indexed"
    )
    con.close()


JUNIT_GROUPS = """<testsuites><testsuite tests="4" failures="1">
  <testcase classname="tests.test_a.TestOne" name="test_heavy" time="4.0">
    <properties><property name="worker" value="gw1"/></properties>
  </testcase>
  <testcase classname="tests.test_a.TestOne" name="test_light" time="1.0">
    <properties><property name="worker" value="gw0"/></properties>
  </testcase>
  <testcase classname="tests.test_b" name="test_mid" time="2.0">
    <properties><property name="worker" value="gw1"/></properties>
  </testcase>
  <testcase classname="tests.test_b" name="test_bad" time="0.5">
    <failure message="assert 1 == 2">boom</failure>
    <properties><property name="worker" value="gw0"/></properties>
  </testcase>
</testsuite></testsuites>"""


def _groups(con, run_id, key, **extra):
    fields = {
        "run": run_id,
        "outcome": "all",
        "slowest": False,
        "json": True,
        "limit": 50,
        "group_by": key,
        "last": 10,
        "gate": None,
        "wt": "",
    }
    fields.update(extra)
    args = SimpleNamespace(**fields)
    return json.loads(gq.cmd_tests(con, args)) if fields["json"] else gq.cmd_tests(con, args)


def test_tests_group_by_file_class_worker(corpus):
    """--group-by aggregates serial seconds per file, class or worker,
    slowest group first (gate_query_single_facts_table S4)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(corpus / "qa_report.md", _gate_block(now, now))
    _write(corpus / ".junit" / "qa.junit.xml", JUNIT_GROUPS)
    con = gq.connect()
    gq.refresh(con)
    run_id = one(con, "SELECT run_id FROM test_facts")[0]
    by_file = _groups(con, run_id, "file")
    assert [(g["group"], g["tests"], g["seconds"], g["failed"]) for g in by_file] == [
        ("tests/test_a.py", 2, 5.0, 0),
        ("tests/test_b.py", 2, 2.5, 1),
    ]
    by_class = _groups(con, run_id, "class")
    assert [g["group"] for g in by_class] == ["TestOne", "(module)"]
    assert by_class[0]["tests"] == 2 and by_class[1]["tests"] == 2
    by_worker = _groups(con, run_id, "worker")
    assert [(g["group"], g["tests"], g["seconds"]) for g in by_worker] == [
        ("gw1", 2, 6.0),
        ("gw0", 2, 1.5),
    ]
    limited = _groups(con, run_id, "file", limit=1, json=False)
    assert "1 of 2 group(s), 4 row(s)" in limited
    assert limited.splitlines()[2].endswith("tests/test_a.py")
    # outcome filter narrows the rows before grouping
    failed_only = _groups(con, run_id, "file", outcome="failed")
    assert [(g["group"], g["tests"]) for g in failed_only] == [("tests/test_b.py", 1)]
    # no --run: the most recent --last runs of the gate
    across = _groups(con, None, "file", last=1, gate="qa")
    assert sum(g["tests"] for g in across) == 4
    con.close()


# --------------------------------------------------------------------------- #
# S9 (sql_read_path_followups_2026_12_12) — auto-rotation on APPLY refresh
# --------------------------------------------------------------------------- #
def _seed_runs(rep, n):
    """n gate blocks with DISTINCT timestamps (day rolls every 24)."""
    for h in range(n):
        g = f"2026-09-{1 + h // 24:02d} {h % 24:02d}:00:00"
        _write(rep, _gate_block(g, g))


def test_auto_rotate_below_ceiling_is_a_no_op(corpus):
    rep = corpus / "qa_report.md"
    _seed_runs(rep, 40)
    size = rep.stat().st_size
    con = gq.connect()
    out = gq.cmd_refresh(con, SimpleNamespace(check=False, full=False))
    assert "AUTO-ROTATED" not in out
    assert rep.stat().st_size == size
    assert not (corpus / "archives").exists()
    con.close()


def test_auto_rotate_past_ceiling_on_apply_refresh(corpus, monkeypatch):
    """A report past the runaway ceiling is rotated by the APPLY refresh
    itself, through the manual rotate path: last 30 runs stay live, the
    prefix is archived, and the incremental index follows (a second
    refresh re-parses nothing and the run count is unchanged)."""
    monkeypatch.setenv("GATE_QUERY_AUTO_ROTATE_MB", "0.000001")
    rep = corpus / "database_integrity_report.md"
    _seed_runs(rep, 40)
    size = rep.stat().st_size
    con = gq.connect()
    out = gq.cmd_refresh(con, SimpleNamespace(check=False, full=False))
    assert "AUTO-ROTATED" in out and "database_integrity_report.md" in out
    assert 0 < rep.stat().st_size < size
    live = rep.read_text()
    assert "2026-09-01 00:00:00" not in live  # run 0 archived
    assert "2026-09-02 10:00:00" in live and "2026-09-02 15:00:00" in live  # runs 34, 39
    archs = list((corpus / "archives").rglob("*.zst"))
    assert len(archs) == 1
    n_live = one(con, "SELECT COUNT(*) FROM runs WHERE arch_path IS NULL")[0]
    n_arch = one(con, "SELECT COUNT(*) FROM runs WHERE arch_path IS NOT NULL")[0]
    assert (n_live, n_arch) == (30, 10)
    # the index follows: survivors' offsets point inside the new file
    size_after = rep.stat().st_size
    raw = rep.read_bytes()
    for run_id, off in con.execute(
        "SELECT run_id, header_offset FROM runs WHERE arch_path IS NULL"
    ).fetchall():
        assert 0 <= off < size_after
        assert b"make qa" in raw[off : off + 400]
    counts = gq.refresh(con)
    assert counts["runs"] == 0
    assert one(con, "SELECT COUNT(*) FROM runs")[0] == 40
    con.close()


def test_auto_rotate_never_fires_on_check(corpus, monkeypatch):
    monkeypatch.setenv("GATE_QUERY_AUTO_ROTATE_MB", "0.000001")
    rep = corpus / "qa_report.md"
    _seed_runs(rep, 40)
    con = gq.connect()
    gq.refresh(con)
    size = rep.stat().st_size
    gq.cmd_refresh(con, SimpleNamespace(check=True, full=False))
    assert rep.stat().st_size == size
    assert not (corpus / "archives").exists()
    con.close()


def test_auto_rotate_disabled_by_env(corpus, monkeypatch):
    monkeypatch.setenv("GATE_QUERY_AUTO_ROTATE_MB", "0.000001")
    monkeypatch.setenv("GATE_QUERY_NO_AUTO_ROTATE", "1")
    rep = corpus / "qa_report.md"
    _seed_runs(rep, 40)
    size = rep.stat().st_size
    con = gq.connect()
    out = gq.cmd_refresh(con, SimpleNamespace(check=False, full=False))
    assert "AUTO-ROTATED" not in out
    assert rep.stat().st_size == size
    con.close()


def test_auto_rotate_skipped_while_a_gate_lane_is_alive(corpus, monkeypatch):
    """A lane mid-append would lose its tail to an in-place rewrite."""
    import os

    monkeypatch.setenv("GATE_QUERY_AUTO_ROTATE_MB", "0.000001")
    rep = corpus / "qa_report.md"
    _seed_runs(rep, 40)
    size = rep.stat().st_size
    (corpus / ".gate_active").write_text(json.dumps({"pid": os.getpid(), "lane": "qa"}))
    con = gq.connect()
    out = gq.cmd_refresh(con, SimpleNamespace(check=False, full=False))
    assert "AUTO-ROTATED" not in out
    assert "auto-rotate skipped" in out and "gate lane qa active" in out
    assert rep.stat().st_size == size
    assert not (corpus / "archives").exists()
    con.close()


def test_auto_rotate_ignores_a_dead_lanes_stale_heartbeat(corpus, monkeypatch):
    import os

    monkeypatch.setenv("GATE_QUERY_AUTO_ROTATE_MB", "0.000001")
    rep = corpus / "qa_report.md"
    _seed_runs(rep, 40)
    # a pid that cannot be live: pid 2**22-1 (above any pid_max on this box)
    dead = 2**22 - 1
    try:
        os.kill(dead, 0)
    except OSError:
        pass
    else:
        pytest.skip("pid {dead} is live on this box")
    (corpus / ".gate_active").write_text(json.dumps({"pid": dead, "lane": "qa"}))
    con = gq.connect()
    out = gq.cmd_refresh(con, SimpleNamespace(check=False, full=False))
    assert "AUTO-ROTATED" in out
    con.close()
