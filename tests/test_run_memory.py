"""
Tests for helpers/maintenance/rebuild_run_memory.py and
helpers/misc/run_query.py. Hermetic: tmp parquet + tmp gate_runs DB + tmp
run_memory sidecar; no network and no subprocess execution.
"""

import json

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from helpers.maintenance import rebuild_run_memory as rrm
from helpers.misc import run_query


pytestmark = [pytest.mark.integration]


def _make_fixture_parquet(root):
    conv = root / "memory" / "data" / "harness" / "opencode" / "conversations"
    conv.mkdir(parents=True)
    rows = [
        (
            "p1",
            "m1",
            "s1",
            "2026-12-01 10:00:00+00",
            "user",
            "u",
            "u",
            "text",
            "See arXiv:2506.06962 and doi 10.1234/abcd.5678 and PMID: 12345",
            "{}",
        ),
        (
            "p2",
            "m2",
            "s1",
            "2026-12-01 10:00:05+00",
            "assistant",
            "a",
            "u",
            "tool",
            "Exit code 1\n1 failed",
            json.dumps(
                {
                    "status": "completed",
                    "tool": "bash",
                    "input": "{'command': 'pytest tests/test_x.py'}",
                }
            ),
        ),
        (
            "p3",
            "m3",
            "s1",
            "2026-12-01 10:00:06+00",
            "assistant",
            "a",
            "u",
            "tool",
            "Exit code 0\nok",
            json.dumps(
                {
                    "status": "completed",
                    "tool": "bash",
                    "input": "{'command': 'echo ok'}",
                }
            ),
        ),
        (
            "p4",
            "m4",
            "s1",
            "2026-12-01 10:00:07+00",
            "assistant",
            "a",
            "u",
            "tool",
            "file.txt",
            json.dumps(
                {
                    "status": "completed",
                    "tool": "bash",
                    "input": "{'command': 'ls'}",
                }
            ),
        ),
    ]
    table = pa.table(
        {
            "part_id": [r[0] for r in rows],
            "message_id": [r[1] for r in rows],
            "session_id": [r[2] for r in rows],
            "ts": [r[3] for r in rows],
            "role": [r[4] for r in rows],
            "agent": [r[5] for r in rows],
            "model": [r[6] for r in rows],
            "part_type": [r[7] for r in rows],
            "text": [r[8] for r in rows],
            "meta": [r[9] for r in rows],
        }
    )
    pq.write_table(table, conv / "s1.parquet")


def _make_gate_db(path):
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE runs(run_id INTEGER, src_rel VARCHAR, wt VARCHAR, gate VARCHAR, "
        "started_at TIMESTAMP, generated_at TIMESTAMP, elapsed_s DOUBLE, exit_code INTEGER, "
        "commit_sha VARCHAR, summary VARCHAR, complete BOOLEAN)"
    )
    con.execute(
        "INSERT INTO runs VALUES (1, 'qa_report.md', '', 'qa', TIMESTAMP '2026-12-01 10:00:00', "
        "TIMESTAMP '2026-12-01 10:02:00', 120.0, 0, 'abc123', '8/8 passed', true)"
    )
    con.execute(
        "INSERT INTO runs VALUES (2, 'perf_report.md', '', 'perf', TIMESTAMP '2026-12-01 11:00:00', "
        "TIMESTAMP '2026-12-01 11:01:00', 60.0, 1, 'abc123', '30/31 passed', true)"
    )
    con.close()


@pytest.fixture
def run_env(tmp_path, monkeypatch):
    _make_fixture_parquet(tmp_path)
    gate = tmp_path / "gate_runs.duckdb"
    _make_gate_db(gate)
    monkeypatch.setattr(
        rrm,
        "CORPUS_DIR_GLOB",
        str(tmp_path / "memory" / "data" / "harness" / "*" / "conversations" / "*.parquet"),
    )
    monkeypatch.setattr(rrm, "PAPER_ARCHIVE_DIR", tmp_path / "literature")
    monkeypatch.setattr(rrm, "GATE_RUNS_DB", gate)
    monkeypatch.setattr(
        rrm,
        "_paper_alias_map",
        lambda paper_db=None: {("arxiv", "2506.06962"): "arxiv:2506.06962"},
    )
    db = tmp_path / "run_memory.duckdb"
    return db


def test_extract_exit_code_explicit_only():
    assert rrm.extract_exit_code("Exit code 0\nok") == 0
    assert rrm.extract_exit_code("Process exited with status 2") == 2
    assert rrm.extract_exit_code("Command exited with code 7") == 7
    assert rrm.extract_exit_code("nothing explicit here") is None
    assert rrm.extract_exit_code("Exit code 1 ... retry ... Exit code 0") == 0


def test_extract_paper_refs_dedupes_and_snippets():
    text = "See arXiv:2506.06962v2, arXiv:2506.06962, DOI 10.1234/abcd.5678, PMID: 12345."
    refs = rrm.extract_paper_refs(text)
    kinds = {(k, rid) for k, rid, _s in refs}
    assert ("arxiv", "2506.06962") in kinds
    assert ("doi", "10.1234/abcd.5678") in kinds
    assert ("pmid", "12345") in kinds
    assert sum(1 for k, rid, _ in refs if (k, rid) == ("arxiv", "2506.06962")) == 1


def test_extract_command_handles_input_dict_and_code():
    assert (
        rrm.extract_command({"tool": "bash", "input": "{'command': 'pytest -q', 'timeout': 10}"})
        == "pytest -q"
    )
    meta = {
        "tool": "run_code",
        "input": json.dumps(
            {"code": 'const r = await tools.bash({ command: "pwd", description: "x" });'}
        ),
    }
    assert rrm.extract_command(meta) == "pwd"
    assert rrm.extract_command({"tool": "read", "input": "{'filePath': 'x'}"}) is None


def test_rebuild_statuses_and_idempotence(run_env):
    db = run_env
    before = rrm.rebuild(db, write=False)
    assert before["index_stale"] is True
    applied = rrm.rebuild(db)
    assert applied["index_stale"] is False
    assert applied["paper_refs"] == 3
    assert applied["runs"] >= 5  # 3 convo tool calls + 2 gate runs
    again = rrm.rebuild(db)
    assert again["runs"] == applied["runs"]
    assert rrm.rebuild(db, write=False)["index_stale"] is False

    fails = rrm.search_runs(db, status="fail")
    assert any(r["command"] == "pytest tests/test_x.py" and r["exit_code"] == 1 for r in fails)
    assert any(r["run_id"].startswith("gate:") for r in fails)

    success = rrm.search_runs(db, status="success")
    assert any(r["command"] == "echo ok" and r["exit_code"] == 0 for r in success)

    unknown = rrm.search_runs(db, status="unknown")
    assert any(r["command"] == "ls" and r["exit_code"] is None for r in unknown)

    gate = [r for r in rrm.search_runs(db, kind="gate:qa") if r["harness"] == "gate_runs"]
    assert gate and gate[0]["artifact_paths_json"] == '["outputs/qa_report.md"]'
    assert gate[0]["metrics_json"]
    assert gate[0]["status"] == "success"


def test_paper_refs_resolve_and_filter(run_env):
    db = run_env
    rrm.rebuild(db)
    refs = rrm.paper_refs_for("arXiv:2506.06962", db_path=db)
    assert len(refs) == 1
    assert refs[0]["status"] == "resolved"
    assert refs[0]["work_id"] == "arxiv:2506.06962"
    assert rrm.paper_refs_for("10.1234/abcd.5678", db_path=db)[0]["status"] == "unresolved"


def test_run_query_cli_json_and_stats(run_env, capsys):
    db = run_env
    rrm.rebuild(db)
    rc = run_query.main(["--db", str(db), "--status", "fail", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "lexical"
    assert payload["results"]
    assert all(r["status"] == "fail" for r in payload["results"])

    rc = run_query.main(["--db", str(db), "--stats", "--json"])
    assert rc == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["total"] >= 5
    assert {r["status"] for r in stats["by_status"]} >= {"success", "fail", "unknown"}


def test_run_query_cli_missing_index(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "missing.duckdb"
    monkeypatch.setattr(rrm, "RUN_MEMORY_DB", missing)
    rc = run_query.main(["--db", str(missing)])
    assert rc == 1
    assert "rebuild_run_memory.py" in capsys.readouterr().err


def test_master_query_runs_leg(run_env, monkeypatch):
    from helpers.misc import master_query as mq

    db = run_env
    rrm.rebuild(db)
    monkeypatch.setattr(rrm, "RUN_MEMORY_DB", db)
    hits, status = mq._run_runs("pytest", 5)
    assert status.startswith("1 hits")
    assert hits[0].path.startswith("run:")
    assert hits[0].lane == "runs"
