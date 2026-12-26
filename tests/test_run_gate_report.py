"""Unit tests for the gate-report runner (tests/run_gate_report.py).

Exercises the runner mechanics against fake steps only — the real gates
(``make qa`` / ``make integration`` / ``make advisory``) stay manual runs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

import pytest

from tests import run_gate_report as rgr


def _fake_result(step: rgr.Step, rc: int, tail: list[str] | None = None) -> rgr.Result:
    return rgr.Result(step, seconds=0.01, rc=rc, tail=tail or ["fake-tail-line"])


def test_run_step_streams_and_captures(capsys):
    ok = rgr.Step("echo-ok", (sys.executable, "-c", "print('streamed-line')"))
    result = rgr.run_step(ok)
    assert result.rc == 0
    assert "streamed-line" in result.tail
    assert "streamed-line" in capsys.readouterr().out  # streamed live, not just captured

    bad = rgr.Step("echo-fail", (sys.executable, "-c", "import sys; sys.exit(3)"))
    assert rgr.run_step(bad).rc == 3


def test_run_step_streams_full_output_to_log(tmp_path, monkeypatch, capsys):
    # gate_output_fidelity S3: the in-memory capture is capped (_CAPTURE_LINES)
    # but the log beside the junit keeps every line, which is what a failure
    # investigation needs.
    live = tmp_path / ".junit"
    live.mkdir()
    monkeypatch.setattr(rgr, "_JUNIT_DIR", live)
    monkeypatch.setattr(rgr, "_CURRENT_GATE", "qa")
    script = "import sys; [print(f'line-{i}') for i in range(500)]"
    step = rgr.Step("chatty", (sys.executable, "-c", script))

    result = rgr.run_step(step)

    assert result.rc == 0
    assert len(result.tail) == rgr._CAPTURE_LINES  # in-memory cap still applies
    log = rgr.step_log_path("qa", "chatty")
    assert log == live / "qa.chatty.log"
    lines = log.read_text().splitlines()
    assert lines[0].startswith("--- chatty: ")  # header echoes the command
    assert "line-0" in lines and "line-499" in lines  # nothing truncated
    assert "line-499" in capsys.readouterr().out  # still streamed live


def test_run_step_without_gate_skips_log(tmp_path, monkeypatch):
    # run_step is also called directly (tests, ad-hoc); without a published
    # gate name it must not invent a log path.
    live = tmp_path / ".junit"
    live.mkdir()
    monkeypatch.setattr(rgr, "_JUNIT_DIR", live)
    monkeypatch.setattr(rgr, "_CURRENT_GATE", None)
    step = rgr.Step("plain", (sys.executable, "-c", "print('hi')"))
    assert rgr.run_step(step).rc == 0
    assert list(live.iterdir()) == []


def test_sequential_gate_runs_each_step(monkeypatch):
    # 2026-08-25: run-all semantics — a failing step does NOT stop later
    # steps (was make's abort-at-first-failure; replaced by user directive).
    failing = rgr.Step("first", ("true",))
    second = rgr.Step("second", ("true",))
    calls: list[str] = []

    def fake_run_step(step):
        calls.append(step.label)
        return _fake_result(step, rc=1 if step.label == "first" else 0)

    monkeypatch.setattr(rgr, "run_step", fake_run_step)
    results = rgr.run_gate(rgr.Gate(steps=(failing, second)), jobs=1)

    assert calls == ["first", "second"]  # both ran
    assert results[1].rc == 0 and not results[1].skipped
    assert not rgr.overall_ok(results)  # gate still fails on step 1


def test_keep_going_and_nonblocking(monkeypatch):
    ty = rgr.Step("ty-tests", ("ty",), nonblocking=True)
    others = tuple(rgr.Step(f"s{i}", ("true",)) for i in range(3))

    def fake_run_step(step):
        # every step fails; a keep-going gate still runs them all
        return _fake_result(step, rc=1)

    monkeypatch.setattr(rgr, "run_step", fake_run_step)
    results = rgr.run_gate(rgr.Gate(steps=(ty, *others)))

    assert all(not r.skipped for r in results)  # make -k semantics: nothing skipped
    assert not rgr.overall_ok(results)  # blocking failures fail the gate

    # flip ONLY the non-gating step to fail + the rest to pass: gate passes
    results[1:] = [_fake_result(r.step, rc=0) for r in results[1:]]
    assert rgr.overall_ok(results)  # ty-tests rc=1 does not block (was || true)


def test_report_contents(tmp_path):
    # 2026-08-25: EVERY step's tail is logged (user directive — a passing
    # live-invariants run's warnings must reach outputs/advisory_report.md).
    ok_pytest = rgr.Step("pytest", ("pytest",))
    ok_plain = rgr.Step("lint", ("ruff",))
    failed = rgr.Step("deptry", ("deptry",))
    results = [
        _fake_result(ok_pytest, 0, tail=["ra-summary-line"]),
        _fake_result(ok_plain, 0, tail=["plain-ok-tail"]),
        _fake_result(failed, 1, tail=["boom-line"]),
        rgr.Result(rgr.Step("skipped", ("x",)), skipped=True),
    ]
    report = tmp_path / "qa_report.md"
    rgr.write_report(report, "qa", results, artifact_dir=".artifacts/qa/run-1")
    text = report.read_text()

    assert "# make qa " in text
    assert "✓ OK" in text and "✗ FAIL" in text and "⌀ SKIP" in text
    assert "**gate FAIL**" in text
    assert "ra-summary-line" in text  # passing pytest tail kept
    assert "plain-ok-tail" in text  # passing plain step tail kept too
    assert "boom-line" in text  # failing step tail kept
    assert "FAILED" in text and "(OK)" in text  # per-step status markers
    assert "| Step | Time (s) | Status |" in text
    assert "**Artifacts:** .artifacts/qa/run-1" in text


def test_retain_test_artifacts_copies_current_run_files(tmp_path, monkeypatch):
    live = tmp_path / ".junit"
    artifacts = tmp_path / ".artifacts"
    monkeypatch.setattr(rgr, "OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(rgr, "_JUNIT_DIR", live)
    monkeypatch.setattr(rgr, "_ARTIFACT_ROOT", artifacts)
    live.mkdir()
    (live / "qa.junit.xml").write_text("<testsuites/>")
    (live / "qa.metadata.json").write_text('{"schema":"test-metadata.v1"}')
    (live / "qa.metadata.gw0.json").write_text('{"schema":"test-metadata.v1"}')
    (live / "qa.gate-artifacts.json").write_text('{"schema":"gate-artifact.v1","artifacts":[]}')
    native_names = (
        "coverage.json",
        "coverage.xml",
        "eslint.json",
        "frontend.json",
        "integrity.json",
        "perf.json",
        "perf.jsonl",
        "prettier.json",
        "ruff.json",
        "secret-scan.json",
        "security.sarif",
        "snapshot.json",
        "tsc.json",
        "ty.json",
    )
    for name in native_names:
        (live / f"qa.{name}").write_text("{}")
    (live / "qa.pytest.log").write_text("fullline\n")
    relative = rgr.retain_test_artifacts("qa", "run-1", datetime.now())
    retained = artifacts / "qa" / "run-1"
    assert relative == ".artifacts/qa/run-1"
    assert sorted(path.name for path in retained.iterdir()) == sorted(
        [
            "gate-artifacts.json",
            "qa.pytest.log.zst",
            *native_names,
        ]
    )
    # gate_artifact_sidecar_zstd S1/S6: step logs are retained compressed
    # and must round-trip byte-identical, with the source mtime preserved.
    # The junit XML and the metadata sidecars are NOT retained any more
    # (operator ruling 2026-11-29): their per-test facts live in the
    # gate_query index (test_facts), written by index_run() at run end.
    from compression.zstd import decompress

    assert decompress((retained / "qa.pytest.log.zst").read_bytes()) == b"fullline\n"
    assert (retained / "qa.pytest.log.zst").stat().st_mtime == (
        live / "qa.pytest.log"
    ).stat().st_mtime
    assert not list(retained.glob("*.junit*")) and not list(retained.glob("*.metadata*"))


def test_index_run_is_skipped_for_a_foreign_outputs_root(tmp_path, monkeypatch, capsys):
    # Tests point OUTPUTS_ROOT at a tmp dir; the gate index belongs to the
    # real outputs tree, so index_run() must not touch it from there.
    monkeypatch.setattr(rgr, "OUTPUTS_ROOT", tmp_path)

    assert rgr.index_run() is None
    assert capsys.readouterr().err == ""


def test_retain_test_artifacts_without_junit_keeps_step_logs(tmp_path, monkeypatch):
    # gate_output_fidelity S3: a junit-less gate (perf) retained NOTHING
    # before this — the run dir was never created, so the index had no
    # artifact path and no err_head for its failed legs (366 of 721).
    live = tmp_path / ".junit"
    artifacts = tmp_path / ".artifacts"
    monkeypatch.setattr(rgr, "OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(rgr, "_JUNIT_DIR", live)
    monkeypatch.setattr(rgr, "_ARTIFACT_ROOT", artifacts)
    live.mkdir()
    (live / "perf.bench_one.log").write_text("TIMING ROW\n")

    relative = rgr.retain_test_artifacts("perf", "run-1", datetime.now())

    assert relative == ".artifacts/perf/run-1"
    assert sorted(p.name for p in (artifacts / "perf" / "run-1").iterdir()) == [
        "perf.bench_one.log.zst"
    ]


def test_retain_test_artifacts_returns_none_when_nothing_is_fresh(tmp_path, monkeypatch):
    live = tmp_path / ".junit"
    artifacts = tmp_path / ".artifacts"
    monkeypatch.setattr(rgr, "OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(rgr, "_JUNIT_DIR", live)
    monkeypatch.setattr(rgr, "_ARTIFACT_ROOT", artifacts)
    live.mkdir()
    (live / "qa.pytest.log").write_text("stale run\n")
    old = datetime.now().timestamp() - 3600
    os.utime(live / "qa.pytest.log", (old, old))

    assert rgr.retain_test_artifacts("qa", "run-old", datetime.now()) is None
    assert not artifacts.exists()


def test_main_rejects_unknown_gate(capsys):
    assert rgr.main(["bogus"]) == 2
    assert "usage:" in capsys.readouterr().err


# ----- parallel mode (--jobs; 2026-08-25) ---------------------------------- #

_SLOW = (sys.executable, "-c", "import time; time.sleep(1.5)")


def test_parallel_runs_steps_concurrently(monkeypatch):
    # two 1.5s steps under jobs=2 must finish in < 2.5s (sequential: 3s)
    import time as _t

    gate = rgr.Gate(steps=(rgr.Step("slow1", _SLOW), rgr.Step("slow2", _SLOW)))
    t0 = _t.perf_counter()
    results = rgr.run_gate(gate, jobs=2)
    wall = _t.perf_counter() - t0
    assert all(r.rc == 0 for r in results)
    assert wall < 2.5, f"parallel gate took {wall:.2f}s (no speedup)"


def test_parallel_results_keep_gate_order():
    gate = rgr.Gate(
        steps=tuple(rgr.Step(f"s{i}", (sys.executable, "-c", f"print({i})")) for i in range(4))
    )
    results = rgr.run_gate(gate, jobs=4)
    assert [r.step.label for r in results] == ["s0", "s1", "s2", "s3"]


def test_run_all_semantics_no_abort_on_failure():
    # 2026-08-25 directive: run everything; failures surface at the end.
    # boom fails instantly; slow steps still run and are reported.
    boom_cmd = (sys.executable, "-c", "import sys; sys.exit(1)")
    gate = rgr.Gate(
        steps=(
            rgr.Step("boom", boom_cmd),
            rgr.Step("slow1", _SLOW),
            rgr.Step("slow2", _SLOW),
        )
    )
    results = rgr.run_gate(gate, jobs=3)
    by_label = {r.step.label: r for r in results}
    assert by_label["boom"].rc == 1  # failure recorded
    assert by_label["slow1"].rc == 0  # but later steps RAN
    assert by_label["slow2"].rc == 0
    assert not rgr.overall_ok(results)  # gate still fails overall
    # parallel: total wall ~= max(step) ~= 1.5s, not sum(3s)
    assert results and all(not r.skipped for r in results)


def test_sequential_run_all_too(monkeypatch):
    # jobs=1 also runs every step (no abort-at-first-failure anymore)
    calls: list[str] = []

    def fake(step, *, jobs=1, out_lock=None):
        calls.append(step.label)
        rc = 1 if step.label == "first-fails" else 0
        return rgr.Result(step, seconds=0.01, rc=rc, tail=["x"])

    monkeypatch.setattr(rgr, "run_step", fake)
    gate = rgr.Gate(
        steps=(
            rgr.Step("first-fails", ("x",)),
            rgr.Step("second", ("x",)),
            rgr.Step("third", ("x",)),
        )
    )
    results = rgr.run_gate(gate, jobs=1)
    assert calls == ["first-fails", "second", "third"]
    assert not rgr.overall_ok(results)


def test_jobs_resolution_cli_makeflags_default(monkeypatch):
    # CLI flag wins over everything
    assert rgr.resolve_jobs(8) == 8
    # MAKEFLAGS -jN beats the default
    monkeypatch.setenv("MAKEFLAGS", "-j6 --jobserver-auth=3,4")
    assert rgr.resolve_jobs(None) == 6
    # bare make -j (jobserver, no count) -> every core
    monkeypatch.setenv("MAKEFLAGS", "R --jobserver-auth=3,4")
    assert rgr.resolve_jobs(None) == (rgr.os.cpu_count() or 4)
    # no override -> default 4
    monkeypatch.delenv("MAKEFLAGS", raising=False)
    assert rgr.resolve_jobs(None) == 4
    # MAKEFLAGS present but no -j (plain make) -> default 4
    monkeypatch.setenv("MAKEFLAGS", "R")
    assert rgr.resolve_jobs(None) == 4


def test_parallel_pytest_steps_get_private_cache_dirs(capsys):
    # jobs=2 + a pytest arg: the runner appends -o cache_dir=.pytest_cache/<label>
    step = rgr.Step("pytest-x", (sys.executable, "-m", "pytest", "--version"))
    res = rgr.run_step(step, jobs=2)
    assert res.rc == 0
    # header echoes the injected flag (proof of isolation)
    assert "cache_dir=.pytest_cache/pytest-x" in capsys.readouterr().out
    # sequential mode never injects
    capsys.readouterr()
    rgr.run_step(step, jobs=1)
    assert "cache_dir=" not in capsys.readouterr().out


def test_report_header_records_jobs(tmp_path):
    step = rgr.Step("s", ("x",))
    res = rgr.Result(step, seconds=0.01, rc=0, tail=["l"])
    report = tmp_path / "g_report.txt"
    rgr.write_report(report, "advisory", [res], jobs=4)
    text = report.read_text()
    assert "jobs=4" in text.splitlines()[2]  # meta line
    rgr.write_report(report, "advisory", [res], jobs=1)
    # sequential runs keep the historical header (no jobs marker)
    text2 = report.read_text()
    blocks = [b for b in text2.split("# make advisory") if b.strip()]
    last_block = blocks[-1] if blocks else ""
    assert "jobs=" not in last_block


def test_concurrent_report_blocks_never_interleave(tmp_path):
    # Two gate runners appending to the SAME report file concurrently
    # (advisory's nested integration sub-runner vs a parallel
    # `make integration`). Without the flock, two open("a") writers
    # interleave mid-line; with it, whole blocks serialize. flock
    # conflicts apply across separate open()s even in one process.
    import threading

    report = tmp_path / "integration_report.md"

    def block(marker: str, n: int) -> rgr.Result:
        step = rgr.Step(f"{marker}-step", ("x",))
        return rgr.Result(step, seconds=0.1, rc=0, tail=[f"{marker}{i:04d}" for i in range(n)])

    barrier = threading.Barrier(2)
    errs: list[Exception] = []

    def writer(marker: str) -> None:
        try:
            barrier.wait(timeout=5)  # maximize the race window
            rgr.write_report(report, "probe", [block(marker, 120)], jobs=4)
        except Exception as e:  # pragma: no cover - surfaced via assert
            errs.append(e)

    ths = [threading.Thread(target=writer, args=(m,)) for m in ("A", "B")]
    for th in ths:
        th.start()
    for th in ths:
        th.join(timeout=10)
    assert not errs

    lines = report.read_text().splitlines()
    headers = [ln for ln in lines if ln.startswith("# make probe")]
    assert len(headers) == 2  # two complete blocks
    # every KEPT tail line survived whole: the report keeps the last
    # _TAIL_LINES (60) of a 120-line capture — the cap itself is part of
    # the contract under test (whole lines, no mid-line interleave).
    for m in ("A", "B"):
        assert f"{m}0059" not in lines  # beyond the tail cap: dropped
        for i in range(60, 120):
            assert f"{m}{i:04d}" in lines
    # and no line mixes the two blocks' content
    assert not [ln for ln in lines if "A" in ln and "B" in ln]


def test_ty_tests_step_logs_every_diagnostic():
    # 2026-08-26 logging fix: full-format ty diagnostics are ~10-14 lines
    # each, so the 60-line report tail only showed the last ~5 of a burst
    # ("Found 91 diagnostics" era). The gate step must run the target in
    # CONCISE format (1 line/diagnostic) with a raised tail budget.
    step = [s for s in rgr.GATES["advisory"].steps if s.label == "ty-tests"][0]
    assert "TYPES_TESTS_FMT=concise" in step.args
    assert step.tail_lines == rgr._TY_TESTS_TAIL_LINES
    assert rgr._TY_TESTS_TAIL_LINES > rgr._TAIL_LINES


def test_write_report_honors_step_tail_lines(tmp_path):
    step = rgr.Step("digest-step", ("x",), tail_lines=3)
    res = rgr.Result(step, seconds=0.1, rc=0, tail=[f"line{i}" for i in range(10)])
    rgr.write_report(tmp_path / "r.txt", "probe", [res])
    out = (tmp_path / "r.txt").read_text()
    assert "## digest-step (OK)" in out
    assert "line9" in out and "line6" not in out  # keeps the LAST 3 only


def test_advisory_gate_includes_search_freshness_checks():
    # 2026-08-26: the three search indexes (doc/, script metadata, note
    # embeddings) flag STALE as advisory steps — granular parallel rows,
    # one per index (user ran these manually before). Removing them from
    # the gate silently resurrects the manual ritual — this guards that.
    labels = [s.label for s in rgr.GATES["advisory"].steps]
    assert "doc-search-check" in labels
    assert "script-search-check" in labels
    assert "note-search-check" in labels


def test_advisory_gate_includes_hyper_pins():
    # hyper_cli_gate_adoption S2/S3 (2026-12-03): the hyper freshness pin and
    # the two hyper QA pins start in the advisory gate (the csr-fresh path).
    # Removing them silently un-wires the hyper programme from gate runs.
    labels = [s.label for s in rgr.GATES["advisory"].steps]
    assert "hyper-fresh-check" in labels
    assert "hyper-spectral-check" in labels
    assert "hyper-core-periphery-check" in labels


def test_advisory_gate_includes_rust_dependency_audits():
    # 2026-12-26 (rust_analyzers follow-up): cargo-geiger (unsafe-surface
    # audit, report-only) and cargo-machete (unused-dep scan) are advisory
    # legs beside rust-clippy/rust-deny — never blocking qa. They SKIP rc-0
    # without their binaries, so pinning their presence guards against
    # silent un-wiring.
    advisory = [s.label for s in rgr.GATES["advisory"].steps]
    qa = [s.label for s in rgr.GATES["qa"].steps]
    for label in ("rust-geiger", "rust-machete"):
        assert label in advisory
        assert label not in qa


def test_advisory_live_invariants_is_exclusive():
    # wall_time_reclaim S5 (2026-11-29): the live suite's 4 xdist workers
    # co-running with the short legs on 4 cores inflated its hot tests 3-6x
    # (test_refresh_resets_connection 87s core → 280-385s in-gate, runs
    # 4797-4872). qa's pytest leg took exclusive sequencing in
    # gate_wall_time_reclaim S1 (2026-10-01) for the identical reason —
    # the live leg must keep it, or the inflation silently returns.
    step = [s for s in rgr.GATES["advisory"].steps if s.label == "live-invariants"][0]
    assert step.exclusive


def test_qa_gate_includes_markdown_lint():
    # 2026-09-01 (markdown_lint_adoption S5): the markdown gate was
    # PROMOTED from advisory into the blocking qa steps once the corpus
    # went green (S1–S4). It must stay in qa so markdown linting can
    # never silently drop out of the blocking surface again.
    step = [s for s in rgr.GATES["qa"].steps if s.label == "md-lint"][0]
    assert "md-lint" in step.args  # ("make", "md-lint"); make is which()-resolved
    assert not step.nonblocking  # a blocking lint, like ruff's "lint" row
    assert "md-lint" not in [s.label for s in rgr.GATES["advisory"].steps]  # qa owns it now


def test_qa_gate_includes_rust_and_mojo_tests():
    # 2026-11-24 (test_coverage_gap_sweep_nov24 S1): `cargo test` and the
    # Mojo suites were advisory legs, so a failing Rust/Mojo unit test could
    # never fail the blocking gate. Both are PROMOTED to qa (the md-lint
    # precedent) and must stay there — and must leave advisory, or the same
    # leg would run twice per advisory run.
    qa = {s.label: s for s in rgr.GATES["qa"].steps}
    assert "rust-test" in qa["rust-test"].args  # ("make", "rust-test"); make is which()-resolved
    assert qa["mojo-test"].args == (rgr._MAKE, "-f", "Makefile.mojo", "mojo-test")
    for label in ("rust-test", "mojo-test"):
        assert not qa[label].nonblocking  # blocking, like the "lint" row
        assert not qa[label].exclusive  # cheap legs (~9 s / ~8 s) co-run in the front phase
        assert label not in [s.label for s in rgr.GATES["advisory"].steps]  # qa owns them now
    # Placement: AFTER mojo-parity, the front phase's long pole (71–92 s
    # green, qa runs 4619/4621/4622). Steps are submitted FIFO, so a step
    # listed earlier never waits on a later one: mojo-parity still starts in
    # the same wave as before and the two new legs fill its shadow instead
    # of delaying it.
    labels = [s.label for s in rgr.GATES["qa"].steps]
    assert labels.index("mojo-parity") < labels.index("rust-test") < labels.index("mojo-test")


def test_qa_harness_pins_rust_test_strict(tmp_path, monkeypatch):
    # A qa leg that SKIPs rc-0 is a silent pass. `make rust-test` prints
    # "SKIP rust-test: cargo not installed" and exits 0 by default, so the qa
    # harness must ask for the strict branch (RUST_TEST_STRICT=1 — the
    # SCRIPT_KNN_STRICT pattern); advisory and direct runs keep the skip.
    seen: list[dict[str, str]] = []

    def fake_run_gate(gate, jobs=1):
        seen.append(dict(os.environ))
        return []

    # main() stays hermetic: the live-gate marker, the report append and the
    # artifact prune all hang off OUTPUTS_ROOT / _JUNIT_DIR / _ARTIFACT_ROOT.
    # _HEARTBEAT too — the entry guard reads the module constant, not the
    # (rebound) OUTPUTS_ROOT, and a real gate running concurrently in this
    # tree must not flip this test to rc 2.
    monkeypatch.setattr(rgr, "run_gate", fake_run_gate)
    monkeypatch.setattr(rgr, "_publish_heartbeat", lambda lane, run_id: None)
    for const in ("OUTPUTS_ROOT", "_JUNIT_DIR", "_ARTIFACT_ROOT"):
        monkeypatch.setattr(rgr, const, tmp_path)
    # _HEARTBEAT is a FILE path, not a directory — the entry guard reads it
    # directly, and a real gate running concurrently in this tree must not
    # flip this test to rc 2.
    monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
    # Advisory first: the pin is a process-global os.environ.setdefault, so
    # a qa run in the SAME process would leak it into any later gate (each
    # gate is its own process in practice — see the advisory: / qa: recipes).
    # Under the real qa battery THIS pytest leg inherits all three pins from
    # the harness process env — strip them so the advisory call proves the
    # harness itself adds nothing outside qa.
    for var in ("RUST_TEST_STRICT", "GRAPH_KERNELS_STRICT", "SCRIPT_KNN_STRICT"):
        monkeypatch.delenv(var, raising=False)
    assert rgr.main(["advisory"]) == 0
    assert "RUST_TEST_STRICT" not in seen[-1]  # advisory no longer runs cargo test
    assert "GRAPH_KERNELS_STRICT" not in seen[-1]  # kernel pins skip outside qa

    assert rgr.main(["qa"]) == 0
    assert seen[-1]["RUST_TEST_STRICT"] == "1"
    assert seen[-1]["SCRIPT_KNN_STRICT"] == "1"  # the precedent rides along
    assert seen[-1]["GRAPH_KERNELS_STRICT"] == "1"  # missing/stale .so pin (T1)


# --- entry guard: a live sibling gate runner refuses the start ------------
# (2026-12-11 advisory 5212/5213: the killed run's surviving legs overlapped
# the rerun and tripled its early leg walls; both legs were at baseline when
# re-run in isolation, so the poison was concurrency, not code.)


def _write_heartbeat(tmp_path, payload) -> object:
    marker = tmp_path / ".gate_active"
    marker.write_text(json.dumps(payload))
    return marker


def test_active_runner_live_sibling_returns_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
    payload = {"lane": "qa", "pid": os.getpid(), "started": "s"}
    _write_heartbeat(tmp_path, payload)
    # the pytest process's own cmdline does not name the runner — pin the
    # disambiguator so the LIVE branch is what is under test here
    monkeypatch.setattr(rgr, "_cmdline_names_runner", lambda pid: True)
    assert rgr._active_runner() == payload
    assert (tmp_path / ".gate_active").exists()  # live marker is left standing


def test_active_runner_recycled_pid_is_stale(tmp_path, monkeypatch):
    # live pid whose cmdline is NOT this runner == pid reuse: must not wedge.
    # The pytest process itself CANNOT play this role — this file's own name
    # contains "run_gate_report" as a substring, so the real cmdline check
    # matches it. A plain sleeper is the honest unrelated process.
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
        _write_heartbeat(tmp_path, {"lane": "qa", "pid": proc.pid, "started": "s"})
        assert rgr._active_runner() is None
        assert not (tmp_path / ".gate_active").exists()  # stale marker cleared
    finally:
        proc.kill()
        proc.wait()


def test_active_runner_dead_pid_is_stale(tmp_path, monkeypatch):
    # a REAL exited process: spawn + reap, so the pid is guaranteed dead
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    pid = proc.pid
    proc.wait()
    monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
    _write_heartbeat(tmp_path, {"lane": "qa", "pid": pid, "started": "s"})
    assert rgr._active_runner() is None
    assert not (tmp_path / ".gate_active").exists()


def test_active_runner_unreadable_marker_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
    (tmp_path / ".gate_active").write_text("not json at all")
    assert rgr._active_runner() is None
    assert (tmp_path / ".gate_active").exists()  # cannot parse -> cannot judge -> keep


def test_main_refuses_when_runner_active(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rgr, "_HEARTBEAT", tmp_path / ".gate_active")
    monkeypatch.setattr(rgr, "_active_runner", lambda: {"lane": "qa", "pid": 123, "started": "s"})
    ran: list[str] = []
    monkeypatch.setattr(rgr, "run_gate", lambda gate, jobs=1: ran.append(gate) or [])
    rc = rgr.main(["qa"])
    assert rc == 2
    assert ran == []  # refused BEFORE any leg runs
    err = capsys.readouterr().err
    assert "refusing to start" in err and "pid 123" in err


def test_exclusive_step_runs_after_pool_drains(tmp_path):
    """Exclusive steps (the suite-scale legs) run alone after every shared
    step finishes — they own the cores instead of bidding for them
    (gate_wall_time_reclaim S1 revised, 2026-10-01). The shared step writes
    its done-marker at +0.5s; the exclusive step checks for it at +0.3s of
    ITS OWN lifetime — if the two ever overlapped, the marker would not
    exist yet and the exclusive step would exit 1."""
    done = tmp_path / "shared_done"
    shared = (
        sys.executable,
        "-c",
        f"import time, pathlib; time.sleep(0.5); pathlib.Path({str(done)!r}).write_text('1')",
    )
    excl = (
        sys.executable,
        "-c",
        f"import time, pathlib, sys; time.sleep(0.3); sys.exit(0 if pathlib.Path({str(done)!r}).exists() else 1)",
    )
    gate = rgr.Gate(
        steps=(
            rgr.Step("shared", shared),
            rgr.Step("excl", excl, exclusive=True),
        )
    )
    results = rgr.run_gate(gate, jobs=4)
    by_label = {r.step.label: r for r in results}
    assert by_label["shared"].rc == 0
    assert by_label["excl"].rc == 0, "exclusive step overlapped the shared step"


class TestPromotedLegsCannotPassWithoutRunning:
    """2026-11-24 (test_coverage_gap_sweep_nov24 S1): rust-test and mojo-test
    are BLOCKING qa legs now, so every way they could go green WITHOUT
    running a test is a hole. These execute the real make recipes with the
    toolchain hidden (PATH=/usr/bin:/bin + HOME=<tmp>: cargo lives in
    ~/.cargo/bin). Each branch exits before any compiler starts, so a call
    costs ~50 ms and touches nothing in the tree."""

    @pytest.fixture(autouse=True)
    def _make_present_and_cargo_hidden(self):
        if not shutil.which("make"):
            pytest.skip("make not installed")
        if shutil.which("cargo", path="/usr/bin:/bin"):
            pytest.skip(
                "cargo is on the system PATH here; the hidden-toolchain probe cannot hide it"
            )

    @staticmethod
    def _make(tmp_path, args: list[str], *, strict: str | None = None) -> str:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "MAKEFLAGS": ""}
        if strict is not None:
            env["RUST_TEST_STRICT"] = strict
        proc = subprocess.run(
            [rgr._MAKE, *args],
            cwd=rgr.REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return f"rc={proc.returncode}\n{proc.stdout}{proc.stderr}"

    def test_rust_test_keeps_its_skip_on_a_direct_run(self, tmp_path):
        out = self._make(tmp_path, ["rust-test"])
        assert "rc=0\n" in out, out
        assert "SKIP rust-test: cargo not installed" in out

    def test_rust_test_fails_without_cargo_under_the_qa_pin(self, tmp_path):
        out = self._make(tmp_path, ["rust-test"], strict="1")
        assert not out.startswith("rc=0\n"), out
        assert "FAIL rust-test: cargo not installed" in out
        assert "SKIP rust-test" not in out  # a skip is not what qa asked for

    def test_mojo_test_fails_on_an_empty_roster(self, tmp_path):
        # MOJO_TESTS is a cwd-relative wildcard: expanded to nothing it used
        # to print "✓ Mojo tests passed (0 files)" and exit 0. The guard
        # fires before the mojo binary is looked up, so hiding it is moot.
        out = self._make(tmp_path, ["-f", "Makefile.mojo", "mojo-test", "MOJO_TESTS="])
        assert not out.startswith("rc=0\n"), out
        assert "FAIL mojo-test: no Mojo/tests/*.mojo found" in out
