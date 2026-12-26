#!/usr/bin/env python3
"""Gate runner — runs the qa / integration / advisory gate steps, streams
each step's output live, prints a perf-style summary table, and appends the
run to ``outputs/<gate>_report.md`` (same philosophy as outputs/perf_report.md: append-only
history, one timestamped table per run, plus output tails for analysis).

The step lists and exit-code semantics below mirror the previous inline
Makefile recipes exactly:

- ``qa`` / ``advisory`` / ``integration`` — every step runs regardless of
  failures; the summary table + report tails show ALL failures at the end
  (user directive 2026-08-25: "even for qa, find the failure in the end and
  look at the logs" — replaced make's abort-at-first-failure semantics).
  The advisory ``ty check tests`` line stays non-gating (was ``|| true``).

EVERY step appends its output tail to the report — passing steps included
(user directive 2026-08-25: "all make steps log to output file"; a passing
live-invariants run's warnings used to stream to console and never reach
outputs/advisory_report.md). pytest's ``-ra`` (pytest.ini addopts) additionally
puts the short test summary at the end of its output, inside the tail.

Invoked by ``make qa`` / ``make integration`` / ``make advisory``.  Like
tests/run_perf_benchmarks.py, run it through make (or the venv python
directly) so children resolve to the project venv.

Parallel mode (2026-08-25; user directive — 4 cores): steps run
concurrently in a thread pool, default ``_DEFAULT_JOBS`` (4). Resolution
order: explicit ``--jobs N`` > the user's ``make -j N`` (parsed from
MAKEFLAGS) > default 4. Verified safe for these gates: the DuckDB cache is
WARM during gate runs (no cross-process writes; two concurrent
``query.connect()`` opens on the warm file were tested OK) and SQLite is
ATTACHed READ_ONLY everywhere. Concurrent pytest steps get per-step
``cache_dir`` overrides (``.pytest_cache/<label>``) so they never race on
the shared ``.pytest_cache``. ALL steps always run (no cancellation);
console lines get ``[label]`` prefixes in parallel mode; the report keeps
clean per-step tails, and ``write_report`` appends each whole block under
an exclusive flock — concurrent gate runners on the same report file
(e.g. two concurrent ``make integration`` runners) serialize instead of
interleaving.

Usage::

    python3 tests/run_gate_report.py qa|integration|advisory
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from compression.zstd import compress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Binaries are resolved once, at import (keeps the ruff S607 audit quiet and
# pins the venv binaries when launched through make, whose PATH export the
# runner inherits).
_PY = sys.executable
_RUFF = shutil.which("ruff") or "ruff"
_TY = shutil.which("ty") or "ty"
_DEPTRY = shutil.which("deptry") or "deptry"
_MAKE = shutil.which("make") or "make"


def _git(*args: str) -> str | None:
    """One git query, None on any failure — report metadata must never gate."""
    try:
        out = subprocess.run(  # noqa: S603  # PATH-resolved git, fixed args (house pattern)
            ("git", *args),  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return out.stdout.strip() or None


def _git_worktree_name() -> str:
    """``''`` for the main checkout; ``<name>`` for a linked worktree."""
    git_dir = _git("rev-parse", "--absolute-git-dir")
    common = _git("rev-parse", "--git-common-dir")
    if not git_dir or not common:
        return ""
    git_p, common_p = Path(git_dir).resolve(), Path(common).resolve()
    return "" if git_p == common_p else git_p.name


def _outputs_root() -> Path:
    """outputs/ of the MAIN checkout — a linked worktree files its report
    copies under ``<main>/outputs/wt/<name>/`` (the layout
    search_tui lane 6 and gate_query already enumerate)."""
    wt = _git_worktree_name()
    if not wt:
        return REPO_ROOT / "outputs"
    common_path = _git("rev-parse", "--git-common-dir")
    if common_path is None:
        return REPO_ROOT / "outputs"
    common = Path(common_path).resolve()
    return common.parent / "outputs" / "wt" / wt


OUTPUTS_ROOT = _outputs_root()

# Live-gate marker for run_perf_benchmarks's contention guard: published at
# main() start, removed in its finally. pid-liveness on the reader side
# keeps a crashed lane's stale file from blocking perf forever. main() also
# consumes the same marker as an ENTRY GUARD: a live sibling runner refuses
# the start, because two overlapping gate runs poison each other's leg
# timings (2026-12-11 advisory 5212/5213: a killed run's surviving legs
# were still executing when the rerun started, and its graph-algos /
# perf-smoke walls tripled — both legs reproduce at baseline in isolation).
_HEARTBEAT = OUTPUTS_ROOT / ".gate_active"


def _publish_heartbeat(lane: str, run_id: str) -> None:
    """Announce a running gate lane (see tests/run_perf_benchmarks.py)."""
    _HEARTBEAT.write_text(json.dumps({"lane": lane, "pid": os.getpid(), "started": run_id}))


def _runner_pid_alive(pid: int) -> bool:
    """POSIX liveness probe (signal 0; no signal delivered)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    return True


def _cmdline_names_runner(pid: int) -> bool:
    """Does pid's /proc cmdline look like this runner?

    Guards the liveness probe against PID reuse: a recycled pid running
    something unrelated must not wedge the gate. Unreadable /proc (foreign
    user, zombie) is trusted as alive — probe-first, disambiguate-second.
    """
    try:
        parts = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return True
    return any(b"run_gate_report" in part for part in parts)


def _active_runner() -> dict | None:
    """Payload of a LIVE sibling gate runner, else None.

    A present-but-dead marker (a crashed run's leftover heartbeat) is
    removed here so one stale file cannot wedge every future gate.
    """
    try:
        payload = json.loads(_HEARTBEAT.read_text())
    except FileNotFoundError, ValueError:
        return None  # unreadable marker: can't know, don't delete it
    pid = payload.get("pid")
    if not isinstance(pid, int) or not _runner_pid_alive(pid) or not _cmdline_names_runner(pid):
        _HEARTBEAT.unlink(missing_ok=True)
        return None
    return payload


# gate_run_search S1: per-gate junitxml for pytest legs — machine-ground
# per-test outcomes + durations for the outputs/gate_runs.duckdb index
# (helpers/misc/gate_query.py); xdist merges worker shards into one file.
_JUNIT_DIR = OUTPUTS_ROOT / ".junit"
_JUNIT_DIR.mkdir(parents=True, exist_ok=True)
_ARTIFACT_ROOT = OUTPUTS_ROOT / ".artifacts"
# Bounded like gate_query rotate's default keep policy, and identical to the
# value every OTHER lane already uses (tests/run_perf_benchmarks.py:67,
# helpers/validators/verify_notes.py:45, helpers/misc/database_integrity_check.py:121,
# helpers/maintenance/maint.py:199). This runner had NO prune at all until
# 2026-11-19, which is why exactly the three gates it owns grew unbounded
# (qa 163 run dirs / 405 MB, advisory 133 / 22 MB, integration 73 / 30 MB)
# while perf/maint/integrity/verify each sat at exactly 40.
_ARTIFACT_KEEP_RUNS = 40

_TAIL_LINES = 60  # lines appended to the report per step
# Failing steps get the whole capture: the 60-line budget truncated exactly
# the blocks a reader needs (1,021 of 3,825 indexed FAIL legs carried no
# error text at all, 26.7%; perf 51%, integrity 41%, verify 100% — measured
# 2026-11-09). A PASSING step keeps the cheap tail; nobody reads it.
_FAILED_TAIL_LINES = 400
# ty-tests digest budget: concise diagnostics are 1 line each; 120 covers
# the worst historical burst (91 diagnostics, 2026-08-25) with margin.
_TY_TESTS_TAIL_LINES = 120
_CAPTURE_LINES = 400  # rolling in-memory cap while streaming
# gate_output_fidelity S3: the complete stdout of every step is streamed to
# outputs/.junit/<gate>.<label>.log and copied into the run's artifact dir,
# so a failure is readable from the index instead of by re-running the leg.
_STEP_LOG_SUFFIX = ".log"
_DEFAULT_JOBS = 4  # 4 cores (user directive 2026-08-25); override: --jobs N / make -j N


@dataclass(frozen=True)
class Step:
    label: str
    args: tuple[str, ...]
    nonblocking: bool = False  # recorded, never fails the gate (advisory's ty-tests)
    # Exclusive steps own the cores: in a parallel gate they run AFTER the
    # pool drains, one at a time (gate_wall_time_reclaim, 2026-10-01). The
    # qa pytest leg co-running with the ten short legs measured a ~28s drag
    # (215s gate vs 187s standalone) while the suite itself packs at 3.9x
    # on 4 workers — so the legs that fit inside its shadow are cheap, but
    # the drag is not. Only cheap steps should co-run.
    exclusive: bool = False
    # Per-step report-tail override (None -> _TAIL_LINES). Steps whose
    # output is a diagnostic DIGEST (ty-tests concise: 1 line/diagnostic)
    # raise it so every diagnostic lands in the report, not just the last
    # few (2026-08-26 logging fix; full-format ty diagnostics are ~10-14
    # lines each and drowned the 60-line default tail).
    tail_lines: int | None = None


@dataclass(frozen=True)
class Gate:
    steps: tuple[Step, ...]


@dataclass
class Result:
    step: Step
    seconds: float | None = None
    rc: int | None = None
    tail: list[str] = field(default_factory=list)
    skipped: bool = False

    @property
    def status(self) -> str:
        if self.skipped:
            return "SKIP"
        if self.rc == 0:
            return "OK"
        return "FAIL (non-gating)" if self.step.nonblocking else "FAIL"


GATES: dict[str, Gate] = {
    # Was the `qa:` recipe (abort-at-first-failure) — now run-all
    # (2026-08-25): every step executes; failures surface together in the
    # summary table + report tails.
    "qa": Gate(
        steps=(
            # tmpdir_sanitization S7: reap OUR /tmp residue up front so a
            # near-full tmpfs cannot crash the run that exists to catch
            # problems. Nonblocking (hygiene is never a gate verdict) and the
            # 24h age guard means it cannot race fixtures created this run.
            Step(
                "tmp-sweep",
                (_PY, "helpers/maintenance/tmp_sweep.py", "--apply"),
                nonblocking=True,
            ),
            Step("lint", (_RUFF, "check", ".")),
            # markdown_lint_adoption S5 promotion: markdown joins ruff as a
            # gating linter (S1–S4 took the corpus green; the helper SKIPs
            # rc-0 on node-less boxes so the gate stays safe there).
            Step("md-lint", (_MAKE, "md-lint")),
            Step(
                "types",
                (
                    _TY,
                    "check",
                    "--config-file",
                    "ty.toml",
                    "--exit-zero-on-warning",
                    "helpers",
                    "app.py",
                    "Mojo/",
                ),
            ),
            Step("deptry", (_DEPTRY, ".")),
            Step("static_checks", (_PY, "helpers/validators/static_checks.py")),
            # -n auto, EXCLUSIVE (runs after the cheap legs drain): the suite
            # packs at 3.9x on 4 workers (735s serial / 187s wall, junit
            # 2026-10-01), so capping -n would trade the whole run's
            # parallelism for a ~40s contention window — while co-running
            # the ten short legs inside that window dragged this leg ~28s
            # (215s gate vs 187s standalone). Different axes was the old
            # framing (2026-08-31); the corrected one is sequencing, not
            # worker counts (gate_wall_time_reclaim S1 revised).
            Step(
                "pytest",
                (
                    _PY,
                    "-m",
                    "pytest",
                    "-m",
                    "not live",
                    "-n",
                    "auto",
                    "--junitxml",
                    str(_JUNIT_DIR / "qa.junit.xml"),
                    "--test-metadata-manifest",
                    str(_JUNIT_DIR / "qa.metadata.json"),
                    "tests",
                ),
                exclusive=True,
            ),
            Step("verify_notes", (_PY, "helpers/validators/verify_notes.py")),
            Step("integrity_check", (_PY, "helpers/misc/database_integrity_check.py")),
            # schema drift gate: tracked schema/ DDL vs the live memory/ DBs.
            # Surfaces drift in ~2 s with the exact remediation (make
            # schema-dump) instead of burying it inside the pytest leg
            # (tests/test_schema_drift.py) with no fix hint. Wired 2026-10-21
            # after the feature_evals arc paid for its absence.
            Step("schema-check", (_MAKE, "schema-check")),
            # group_growth_gate: erosion watchdog for the curated-group lane
            # (#514). Runs the inventory inline against the live DB and
            # diffs the tracked reference (helpers/maintenance/
            # group_discovery_reference.json). Fails only on erosion:
            # family-hit loss, removed merge flags, a gone component hosting
            # curated family members, or an empty dyad set. Intended
            # family-structure changes move the reference deliberately
            # (--refresh-reference) in the same change. Growth/new
            # components are reported, never failed.
            Step(
                "group-growth-check",
                (
                    _PY,
                    "helpers/maintenance/group_discovery_growth_monitor.py",
                    "--check",
                    "--db",
                    "memory/research.duckdb",
                ),
            ),
            # tata_seed_coverage_invariant: filer-label maximality guard for
            # complete families (family:Tata). Read-only census; fails only
            # when a vigil:rpt:* label intersects a complete family without
            # being contained in its seed. Non-filer labels are never
            # evaluated; partial labels of non-complete families report
            # only.
            Step(
                "family-label-coverage",
                (
                    _PY,
                    "helpers/maintenance/family_label_coverage_check.py",
                    "--check",
                ),
            ),
            # mojo-parity READDED to qa 2026-11-13 (operator go after the
            # Mojo re-evaluation). The parity leg is the mirroring
            # contract for the second (Mojo) implementation of the
            # integrity check; it was RETIRED 2026-10-26 during the Mojo
            # freeze, then re-converged 92/92 when the lane was
            # re-evaluated (three drift causes fixed in integrity_check.mojo:
            # Forbes duplicate-ticker suppression, company_metrics grain
            # keys, e_comention edition-projection expectation). The make
            # target sets PATH itself; the frozen-binary note is obsolete.
            Step("mojo-parity", (_MAKE, "-f", "Makefile.mojo", "mojo-parity")),
            # rust-test + mojo-test PROMOTED from advisory 2026-11-24
            # (test_coverage_gap_sweep_nov24 S1): both extension crates
            # and the Mojo integrity check sit under production paths, and
            # while these legs were advisory a failing unit test in either
            # could not fail the blocking gate. Placed AFTER mojo-parity on
            # purpose: the parity leg is the front phase's long pole
            # (~72 s, qa run 4619); these two (~9 s / ~8 s, 3-run warm
            # quiet-box medians) run inside its shadow instead of delaying
            # its start. SKIP semantics: rust-test SKIPs rc-0 without cargo
            # unless RUST_TEST_STRICT=1, which main() sets for qa (the
            # SCRIPT_KNN_STRICT pattern) — in this gate a missing cargo
            # FAILS. mojo-test has no skip path: a missing mojo, a failing
            # test, or an empty test roster all exit non-zero.
            Step("rust-test", (_MAKE, "rust-test")),
            Step("mojo-test", (_MAKE, "-f", "Makefile.mojo", "mojo-test")),
            # snapshot_fresh_gate: generation-only freshness first — drift
            # fails here in ~0.3 s with the exact remediation instead of
            # MISMATCH archaeology 7 s into snapshot_check.
            Step("snapshot-fresh", (_PY, "helpers/maintenance/snapshot_db.py", "--quick")),
            Step("snapshot_check", (_PY, "helpers/maintenance/snapshot_db.py", "--check")),
            # csr_freshness_gate (csr_freshness_lane.md #354, promoted to qa
            # 2026-12-01): the CSR substrate carries the source generation in
            # its manifest; any DB write orphans it and shortest_path silently
            # falls back to the SQL recursive-CTE path (~477 ms vs ~1 ms fresh,
            # 500×). Fails here in ~0.3 s with the exact remediation (make csr)
            # instead of a silent per-query regression. Was advisory-only
            # (csr-fresh-check) — promotion makes staleness blocking.
            Step("csr-fresh", (_MAKE, "csr-check")),
        ),
    ),
    "integration": Gate(
        steps=(
            Step(
                "pytest-integration",
                (
                    _PY,
                    "-m",
                    "pytest",
                    "-m",
                    "integration",
                    "-v",
                    "-n",
                    "auto",
                    "--junitxml",
                    str(_JUNIT_DIR / "integration.junit.xml"),
                    "--test-metadata-manifest",
                    str(_JUNIT_DIR / "integration.metadata.json"),
                    "tests",
                ),
            ),
        ),
    ),
    # The advisory recipe: the ty-tests line never blocks (was `|| true`);
    # every step runs even after a failure (all gates are run-all now).
    # ty-tests delegates to the `types-tests` make target — the single
    # source of truth for the extra-search-path flag list + ty.tests.toml
    # config (standalone-invocable after a feature).
    #
    # NO integration step (user directive 2026-08-31, the advisory-side
    # resolution of the old Slice C): qa's `-m "not live"` already runs
    # the 551 integration tests under the GATING gate; re-running them
    # here only doubled execution and its 4 workers stretched
    # live-invariants ~50s → 76-87s. Integration stays explicitly
    # runnable via `make integration`.
    "advisory": Gate(
        steps=(
            # tmpdir_sanitization S7 — see the qa gate's note above.
            Step(
                "tmp-sweep",
                (_PY, "helpers/maintenance/tmp_sweep.py", "--apply"),
                nonblocking=True,
            ),
            Step(
                "ty-tests",
                (_MAKE, "types-tests", "TYPES_TESTS_FMT=concise"),
                nonblocking=True,
                tail_lines=_TY_TESTS_TAIL_LINES,
            ),
            # live-invariants under -n auto (gate_xdist_phase2 Slice A):
            # conftest redirects the default graph cache to a per-worker
            # copy, so the live suite spreads across workers without
            # cross-process DuckDB lock collisions (serial 72.5s -> ~50s).
            # Tests asserting real-cache semantics carry `real_graph_cache`.
            # --dist=loadscope groups by MODULE so a module-scoped fixture
            # (test_graph_stats' stats_render) builds once per worker, not
            # once per test. The older --dist=loadgroup + xdist_group marker
            # is INERT on pytest 9.2.0 + xdist 3.8.0: xdist rewrites
            # item._nodeid but Node.nodeid now returns str(self._id), so the
            # group suffix never reaches LoadGroupScheduling._split_scope and
            # loadgroup degrades to plain load (2026-11-08; measured 111s
            # loadscope vs 240s loadgroup quiet-box, 336s contended gate).
            # EXCLUSIVE (wall_time_reclaim S5, 2026-11-29): the live suite's
            # 4 workers co-running with the short legs on 4 cores inflated
            # its hot tests 3-6x (test_refresh_resets_connection 87s core →
            # 280-385s in-gate across runs 4797-4872). qa's pytest leg took
            # the same exclusive sequencing in gate_wall_time_reclaim S1
            # (2026-10-01) for the identical reason.
            Step(
                "live-invariants",
                (
                    _PY,
                    "-m",
                    "pytest",
                    "-m",
                    "live",
                    "-n",
                    "auto",
                    "--dist=loadscope",
                    "--junitxml",
                    str(_JUNIT_DIR / "advisory.junit.xml"),
                    "--test-metadata-manifest",
                    str(_JUNIT_DIR / "advisory.metadata.json"),
                    "tests",
                ),
                exclusive=True,
            ),
            Step("frontend-check", (_MAKE, "frontend-check")),
            # md-lint was promoted to the qa gate at S5 (markdown_lint_
            # adoption) — like frontend-check it stays Node-gated via its
            # helper, but unlike frontend-check it is now blocking.
            Step("graph-algos", (_MAKE, "graph-algos")),
            Step("analytics", (_MAKE, "analytics")),
            Step("suggest-relations", (_MAKE, "suggest-relations")),
            # T1 tripwire (graph_scaling.md §T1 watch): doctrine promised an
            # e_all_und row watcher for years — wired 2026-10-18. SKIPs
            # (exit 0) on missing/locked DB; FIREs (exit 1) at 1M rows.
            Step(
                "graph-scale-watch",
                (_PY, "helpers/validators/graph_scale_watch.py", "--check"),
            ),
            # Watchers born of the 2026-11-08 gates-layer regression sweep:
            # hermeticity-watch reports non-live tests that touched the live
            # memory/ stores during the last qa run (recorded by the
            # always-on tests/hermeticity_watch.py — the 404 MB clone and
            # the 2.5 GB convo backup both started as write-capable test
            # connects); gate-timing-watch fires on per-leg median drift
            # (>1.5x and >5s, last-5 vs prior-10 runs) so slow creep is
            # visible in-cycle, not weeks later. Both SKIP cleanly without
            # history; promotion to hard-fail on operator go.
            Step("hermeticity-watch", (_PY, "helpers/validators/hermeticity_watch.py")),
            Step("gate-timing-watch", (_PY, "helpers/validators/gate_timing_watch.py")),
            Step(
                "doc-search-check",
                (_PY, "helpers/maintenance/rebuild_doc_search.py", "--check"),
            ),
            Step(
                "script-search-check",
                (_PY, "helpers/maintenance/rebuild_script_search.py", "--check"),
            ),
            Step(
                "note-search-check",
                (_PY, "helpers/maintenance/rebuild_note_search.py", "--check"),
            ),
            Step(
                "memory-search-check",
                (_PY, "helpers/maintenance/rebuild_memory_search.py", "--check"),
            ),
            # perf-smoke (duckdb_watchlist_hardening S1, 2026-11-16):
            # reports per-engine FTS mode (topk/macro) + medians + mirror
            # presence; always exits 0 (advisory) — a silent fallback slide
            # (L2/L3/L4) shows up here instead of unnoticed. Cheap: one
            # RO connect per store, 4 queries × 3 runs.
            Step("perf-smoke", (_PY, "helpers/maintenance/perf_smoke.py")),
            # write-census (write_path_setbased_completion S1/S3,
            # 2026-11-28): advisory AST census of per-row write execute()
            # sites in helpers/ — the reviewer checklist for the #577
            # "every raw bulk writer must run inside write_txn" rule.
            # Always exits 0 (report-only); no writes.
            Step("write-census", (_PY, "helpers/maintenance/audit_per_row_writes.py")),
            # swap-fk-integrity (duckdb_research_swap_steps.md Step 4
            # wiring, landed post-archive 2026-11-17): FK-orphan scan of
            # the canonical research store via the Step-4 checker.
            # Post-cutover the canonical is DuckDB and is scanned directly;
            # the legacy convert/cache lanes were retired 2026-12-02.
            # Always exits 0 (advisory). See helpers/misc/swap_fk_gate.py.
            Step("swap-fk-integrity", (_PY, "helpers/misc/swap_fk_gate.py")),
            Step("convo-fresh-check", (_MAKE, "convo-fresh")),
            Step("csr-fresh-check", (_MAKE, "csr-check")),
            # hyper-fresh (hyper_cli_gate_adoption S2): the six HGX hyper
            # metrics in graph_analytics must match the incidence population;
            # advisory first, promote to qa after two clean gate arcs (the
            # csr-fresh path). Remediation: make recompute-hyper.
            Step("hyper-fresh-check", (_MAKE, "hyper-check")),
            # hyper QA pins (hyper_cli_gate_adoption S3): the spectral
            # no-signal guard (existing target, already returns a verdict) and
            # the core-periphery fixture pin (fast path only; --live is never
            # in the gate).
            Step("hyper-spectral-check", (_MAKE, "hyper-spectral-check")),
            Step("hyper-core-periphery-check", (_MAKE, "hyper-core-periphery-check")),
            Step("lint-audit", (_RUFF, "check", "--select", "S,UP,C901", ".")),
            # Security + compliance legs (2026-10-21 gate-arc expansion).
            # secret-scan is incremental (state under .git/secret-scan/) so
            # cheap after the first run; cargo-audit SKIPs without the
            # binary (same safe-skip pattern as md-lint without Node);
            # fuzz runs the Hypothesis suites (deterministic seed, -n auto —
            # contends with the pytest-scale legs, expect advisory wall time
            # to grow); license-check verifies AGPL + third-party metadata.
            Step("secret-scan", (_MAKE, "secret-scan")),
            Step("cargo-audit", (_MAKE, "cargo-audit")),
            # Rust legs (rust_language_tooling S2, 2026-10-26): clippy =
            # the lint surface; SKIPs cleanly without cargo. cargo test
            # (rust-test) started advisory-first like this leg and was
            # PROMOTED to qa 2026-11-24 (test_coverage_gap_sweep_nov24 S1)
            # together with mojo-test, so a failing Rust/Mojo unit test
            # can fail the blocking gate. Do not re-add either here.
            Step("rust-clippy", (_MAKE, "rust-clippy")),
            # cargo-deny superset (advisories+bans+licenses+sources over
            # Rust/deny.toml, 2026-11-01): extends cargo-audit on the
            # Rust/ lock; SKIPs without the binary. Vulnerabilities FAIL,
            # warnings-class kinds report-only.
            Step("rust-deny", (_MAKE, "rust-deny")),
            # Rust dependency/unsafe audits (2026-12-26, the two tools the
            # 2026-12-22 rust_analyzers record named as trivial to add):
            # geiger counts the unsafe surface (4 SIMD `unsafe fn`), machete
            # flags unused deps (embed_cache's dead openssl/duckdb). Both
            # SKIP cleanly without their binary; advisory only.
            Step("rust-geiger", (_MAKE, "rust-geiger")),
            Step("rust-machete", (_MAKE, "rust-machete")),
            # mojo-test: restored here 2026-11-21 when the Mojo freeze was
            # revoked, then PROMOTED to qa 2026-11-24 (see the qa gate).
            Step("fuzz", (_MAKE, "fuzz")),
            Step("license-check", (_MAKE, "license-check")),
        ),
    ),
}


# gate_output_fidelity S3: the gate being run, published by main() so
# run_step can name its full-output log without a signature change (every
# runner test monkeypatches run_step with the old three-arg shape).
_CURRENT_GATE: str | None = None


def step_log_path(gate_name: str, label: str) -> Path:
    """Where a step's complete stdout lands: outputs/.junit/<gate>.<label>.log."""
    return _JUNIT_DIR / f"{gate_name}.{label}{_STEP_LOG_SUFFIX}"


def run_step(step: Step, *, jobs: int = 1, out_lock: threading.Lock | None = None) -> Result:
    """Run one gate step: stream its output live, capture a rolling tail.

    jobs > 1: every streamed line is prefixed ``[label]`` under a shared
    writer lock (readable interleaving), and pytest steps get a per-step
    ``cache_dir`` so concurrent pytest processes never race on the shared
    ``.pytest_cache`` (report tails stay unprefixed).

    The COMPLETE stdout is also written to ``outputs/.junit/<gate>.<label>.log``
    while streaming (gate_output_fidelity S3): the in-memory deque cap and
    the report tail budget truncate exactly what a failure investigation
    needs, and ``retain_test_artifacts`` copies that log into the run's
    artifact directory so it outlives the next run.
    """
    args = list(step.args)
    if jobs > 1 and "pytest" in args:
        args += ["-o", f"cache_dir=.pytest_cache/{step.label}"]
    lock = out_lock if out_lock is not None else threading.Lock()
    log_path = step_log_path(_CURRENT_GATE, step.label) if _CURRENT_GATE else None

    def _emit(line: str) -> None:
        with lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    _emit(f"--- {step.label}: {' '.join(args)}")
    capture: deque[str] = deque(maxlen=_CAPTURE_LINES)
    t0 = time.perf_counter()
    proc = subprocess.Popen(  # noqa: S603  # list-form call; shell=False (default); args are GATES constants or runner-derived cache_dir flags
        args,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    log_file = open(log_path, "w") if log_path else None  # noqa: SIM115  # closed in the finally below
    try:
        if log_file is not None:
            log_file.write(f"--- {step.label}: {' '.join(args)}\n")
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            if jobs == 1:
                _emit(line)
            else:
                _emit(f"[{step.label}] {line}")
            capture.append(line)
            if log_file is not None:
                log_file.write(line + "\n")
        rc = proc.wait()
    finally:
        if log_file is not None:
            log_file.close()
    return Result(step, time.perf_counter() - t0, rc, list(capture))


def run_gate(gate: Gate, jobs: int = 1) -> list[Result]:
    """Run the gate's steps sequentially (jobs=1) or concurrently (jobs>1).

    ALL steps always run — no abort-at-first-failure, sequential or
    parallel (user directive 2026-08-25: run everything, find the failures
    at the end in the summary table + report tails). Results are returned
    in gate step order regardless of completion order.

    jobs>1 phases by ``Step.exclusive``: the shared pool drains every
    non-exclusive step first, then exclusive steps (the suite-scale legs)
    run alone — they own the cores instead of bidding for them
    (gate_wall_time_reclaim, 2026-10-01).
    """
    if jobs <= 1:
        return [run_step(s) for s in gate.steps]

    lock = threading.Lock()
    by_step: dict[str, Result] = {}
    front = [s for s in gate.steps if not s.exclusive]
    tail = [s for s in gate.steps if s.exclusive]
    with ThreadPoolExecutor(max_workers=min(jobs, len(gate.steps))) as pool:
        futures: dict[Future, Step] = {
            pool.submit(run_step, s, jobs=jobs, out_lock=lock): s for s in front
        }
        for fut in as_completed(futures):
            by_step[futures[fut].label] = fut.result()
        # Pool drained: exclusive steps run alone, sequentially.
        for s in tail:
            by_step[s.label] = run_step(s, jobs=jobs, out_lock=lock)
    return [by_step[s.label] for s in gate.steps]


def _jobs_from_makeflags() -> int | None:
    """User's ``make -j N`` override, parsed from MAKEFLAGS (else None).

    ``make advisory -j 8`` puts ``-j8`` in MAKEFLAGS; bare ``make -j``
    (unlimited) appears as ``-j`` with no count and ``--jobserver-auth``
    present — treat that as "use every core". Never called directly by
    tests outside a make context (MAKEFLAGS unset → None).
    """
    mf = os.environ.get("MAKEFLAGS", "")
    m = re.search(r"(?:^|\s)-j(\d+)", mf)
    if m and int(m.group(1)) > 0:
        return int(m.group(1))
    if re.search(r"(?:^|\s)-j(?=\s|$)", mf) or "--jobserver-auth" in mf:
        return os.cpu_count() or _DEFAULT_JOBS
    return None


def overall_ok(results: list[Result]) -> bool:
    return all(r.skipped or r.rc == 0 or r.step.nonblocking for r in results)


def table_lines(
    results: list[Result],
    *,
    started: str | None = None,
    ended: str | None = None,
    elapsed: float | None = None,
) -> list[str]:
    lines = ["", "Step                                  Time (s)   Status", "-" * 70]
    for r in results:
        secs = f"{r.seconds:8.2f}" if r.seconds is not None else "       -"
        flag = "✓" if (not r.skipped and r.rc == 0) else ("−" if r.skipped else "✗")
        lines.append(f"  {r.step.label:.<34s} {secs}   {flag} {r.status}")
    lines.append("-" * 70)
    ok = sum(1 for r in results if not r.skipped and r.rc == 0)
    verdict = "PASS" if overall_ok(results) else "FAIL"
    lines.append(f"  {ok}/{len(results)} passed  ·  gate {verdict}")
    if started or ended or elapsed is not None:
        bits = []
        if started:
            bits.append(f"started {started}")
        if ended:
            bits.append(f"ended {ended}")
        if elapsed is not None:
            bits.append(f"elapsed {elapsed:.1f}s")
        lines.append("  " + " · ".join(bits))
    return lines


def _retain_zst(source: Path, destination: Path) -> None:
    """Compress a fresh staging artifact into the run dir (S1/S5/S6).

    Append ``.zst`` (the zstd_io.zst_path convention; library-default level
    per the #174 policy) and keep the source mtime — gate_query's freshness
    windows trust it.
    """
    dst = destination / (source.name + ".zst")
    dst.write_bytes(compress(source.read_bytes()))
    shutil.copystat(source, dst)


def retain_test_artifacts(gate_name: str, run_id: str, started: datetime) -> str | None:
    """Copy this run's machine-readable artifacts into .artifacts/<gate>/<run>/.

    A gate with no junit (perf, which is a benchmark runner; integrity and
    verify, which write their own reports) used to retain NOTHING at all —
    which is why 51% of indexed perf FAIL legs and 41% of integrity ones
    carried no error text (measured 2026-11-09). The per-step stdout logs
    are retained on their own merit, so the run directory is created
    whenever ANY fresh artifact exists.
    """
    junit = _JUNIT_DIR / f"{gate_name}.junit.xml"
    cutoff = started.timestamp() - 2
    fresh_logs = [
        log
        for log in sorted(_JUNIT_DIR.glob(f"{gate_name}.*{_STEP_LOG_SUFFIX}"))
        if log.stat().st_mtime >= cutoff
    ]
    has_junit = junit.exists() and junit.stat().st_mtime >= cutoff
    if not has_junit and not fresh_logs:
        return None
    destination = _ARTIFACT_ROOT / gate_name / run_id
    destination.mkdir(parents=True, exist_ok=True)
    # gate_artifact_sidecar_zstd S1/S6: the per-step logs are retained
    # zstd-compressed as <name>.zst (append-only suffix, the zstd_io.zst_path
    # convention; library-default level per the #174 policy). copystat keeps
    # the source mtime so gate_query's freshness windows stay honest.
    # The junit XML and the pytest metadata sidecars are NOT retained
    # (gate_query_single_facts_table close-out, operator ruling 2026-11-29):
    # their per-test facts are indexed into test_facts by index_run() at the
    # end of this run, so a per-run copy was a second store of the same facts
    # (170 junit + 850 sidecar files, 34.2 MB at keep-40). The live staging
    # files in .junit/ stay — they are the ingestion source.
    manifest = _JUNIT_DIR / f"{gate_name}.gate-artifacts.json"
    if manifest.exists() and manifest.stat().st_mtime >= cutoff:
        shutil.copy2(manifest, destination / "gate-artifacts.json")
    for filename in (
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
    ):
        native = _JUNIT_DIR / f"{gate_name}.{filename}"
        if native.exists() and native.stat().st_mtime >= cutoff:
            shutil.copy2(native, destination / filename)
    # gate_output_fidelity S3: per-step full stdout logs. They are the only
    # complete record of what a failing leg printed — the report tail is
    # capped and the run's own console output is not persisted anywhere.
    for log in fresh_logs:
        _retain_zst(log, destination)
    return str(destination.relative_to(OUTPUTS_ROOT))


def index_run() -> dict | None:
    """Index the run just appended, while its staging junit is still fresh.

    The staging junit (``.junit/<gate>.junit.xml`` + metadata sidecars) is
    the only per-test source now that per-run copies are not retained, and
    the next run of the same gate overwrites it. gate_query reads it only
    inside the run's own time window, so the run must be indexed before that
    happens. Returns None (and never fails the gate) when the gate ran
    against a tree gate_query does not index — tests point OUTPUTS_ROOT at a
    tmp dir — or when the index is busy.
    """
    try:
        _ensure_repo_root_first()
        from helpers.misc import gate_query  # noqa: PLC0415  (import cost paid once per gate run)

        if gate_query.ROOT != OUTPUTS_ROOT:
            return None
        con = gate_query.connect()
        try:
            counts = gate_query.refresh(con)
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001  (indexing is housekeeping, never a gate verdict)
        print(f"WARNING: gate index refresh skipped: {exc!r}", file=sys.stderr)
        return None
    return counts


def _ensure_repo_root_first() -> None:
    """Make ``helpers.<pkg>`` importable from a script launched as tests/….

    ``python3 tests/run_gate_report.py`` puts ``tests/`` on ``sys.path[0]``,
    and ``tests/helpers.py`` is a plain module named ``helpers`` — it
    shadows the repo package, so every ``from helpers.misc import …`` dies
    with ``ModuleNotFoundError("No module named 'helpers.misc'; 'helpers'
    is not a package")``. Caught by run 4925: the end-of-run index refresh
    and the artifact prune both degraded silently (WARNING line only).
    """
    root = str(Path(__file__).resolve().parents[1])
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)
    shadow = sys.modules.get("helpers")
    if shadow is not None and getattr(shadow, "__path__", None) is None:
        del sys.modules["helpers"]


def prune_test_artifacts(gate_name: str) -> list[Path]:
    """Delete all but the newest _ARTIFACT_KEEP_RUNS dirs for this gate.

    Delegates to helpers.misc.gate_retain.prune_old_runs — the same proven
    path perf/verify/integrity/maint already use — rather than growing a
    second deletion implementation. Retention is bounded so a daily gate
    cannot silently fill the disk (measured 2026-11-19: qa alone held 163
    run dirs / 405 MB, all of them past the keep-40 mark every other lane
    enforces).
    """
    try:
        _ensure_repo_root_first()
        from helpers.misc import gate_retain  # noqa: PLC0415
    except ImportError:
        return []  # helpers unavailable: never fail a gate over housekeeping
    try:
        return gate_retain.prune_old_runs(_ARTIFACT_ROOT, gate_name, _ARTIFACT_KEEP_RUNS)
    except OSError:
        return []  # housekeeping must never gate the run


def write_report(
    report_path: Path,
    gate_name: str,
    results: list[Result],
    jobs: int = 1,
    *,
    started: str | None = None,
    elapsed: float | None = None,
    artifact_dir: str | None = None,
) -> None:
    """Append one markdown report block; whole-block under an exclusive flock.

    Parallel-safety (2026-08-25): the in-process report is written once at
    the end from per-step captures, so a single runner can never interleave
    its own block. The flock covers the CROSS-process case — two gate
    runners appending to the same file (e.g. `make advisory`'s nested
    integration sub-runner racing a concurrently-invoked
    `make integration`; both write outputs/integration_report.md). Locking the fd
    serializes whole blocks: a waiter's block starts only after the holder
    closes the file (POSIX flock releases on close).

    Format: markdown — `# make <gate>` header, `| step | time | status |`
    table, `**Verdict:** N/M · gate PASS/FAIL`, `## <step> (STATUS)` per-step
    detail sections. Append mode: each call adds one block (run); TUI
    defaults to the last (most recent) block.
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    jobs_str = f"  jobs={jobs}" if jobs > 1 else ""
    started_str = f"  ·  **Started:** {started}  ·  **Elapsed:** {elapsed:.1f}s" if started else ""
    sha = _git("rev-parse", "--short", "HEAD")
    commit_str = f"  ·  **Commit:** {sha}" if sha else ""
    artifacts_str = f"  ·  **Artifacts:** {artifact_dir}" if artifact_dir else ""
    wt = _git_worktree_name()
    wt_str = f"  ·  **Worktree:** {wt}" if wt else ""
    rc = 0 if overall_ok(results) else 1
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with open(report_path, "a") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            f.write(f"# make {gate_name} — gate report\n\n")
            f.write(
                f"**Generated:** {ts}{started_str}  ·  **Python:** {sys.version.split()[0]}{jobs_str}"
                f"{commit_str}{artifacts_str}{wt_str}\n\n"
            )
            f.write(f"**Exit:** {rc}\n\n")  # gate_run_search: machine-readable verdict
            f.write("| Step | Time (s) | Status |\n")
            f.write("|---|---|---|\n")
            for r in results:
                secs = f"{r.seconds:.2f}" if r.seconds is not None else "—"
                flag = (
                    "✓ OK"
                    if (not r.skipped and r.rc == 0)
                    else ("⌀ SKIP" if r.skipped else "✗ FAIL")
                )
                f.write(f"| {r.step.label} | {secs} | {flag} |\n")
            ok = sum(1 for r in results if not r.skipped and r.rc == 0)
            verdict = "PASS" if overall_ok(results) else "FAIL"
            f.write(f"| **{ok}/{len(results)} passed** | | **gate {verdict}** |\n\n")
            # Console summary — the perf-style pass/fail table the runner
            # prints at the end, kept verbatim in the report too (user
            # directive 2026-09-20: "i dont see that summary output in any
            # of the outputs").
            f.write("```text\n")
            f.write(
                "\n".join(table_lines(results, started=started, ended=ts, elapsed=elapsed)).strip(
                    "\n"
                )
                + "\n"
            )
            f.write("```\n\n")
            for r in results:
                if r.skipped:
                    continue
                why = "FAILED" if r.rc != 0 else "OK"
                keep = r.step.tail_lines or (_FAILED_TAIL_LINES if r.rc != 0 else _TAIL_LINES)
                f.write(f"## {r.step.label} ({why})\n\n")
                f.write("\n".join(r.tail[-min(keep, len(r.tail)) :]) + "\n\n")
            f.flush()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def resolve_jobs(cli_jobs: int | None) -> int:
    """--jobs N > the user's make -j N (MAKEFLAGS) > _DEFAULT_JOBS (4)."""
    if cli_jobs is not None:
        return max(1, cli_jobs)
    return _jobs_from_makeflags() or _DEFAULT_JOBS


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cli_jobs: int | None = None
    rest: list[str] = []
    it = iter(argv)
    for a in it:
        if a == "--jobs":
            try:
                cli_jobs = int(next(it))
            except StopIteration, ValueError:
                print("usage: --jobs N", file=sys.stderr)
                return 2
        else:
            rest.append(a)
    if len(rest) != 1 or rest[0] not in GATES:
        print(
            f"usage: python3 tests/run_gate_report.py {{{'|'.join(GATES)}}} [--jobs N]",
            file=sys.stderr,
        )
        return 2
    name = rest[0]
    global _CURRENT_GATE
    _CURRENT_GATE = name
    if name == "qa":
        # qa hard pin (rust_language_tooling S2): the cosine selector's
        # abi3 backend is production-carrying, so a vanished .so must FAIL
        # the qa importability test, not skip it (gemma-sidecar shape).
        # Direct pytest runs keep the skip.
        os.environ.setdefault("SCRIPT_KNN_STRICT", "1")
        # qa hard pin #2 (test_coverage_gap_sweep_nov24 S1): rust-test is a
        # qa leg now, so "cargo not installed" must FAIL it — the target
        # SKIPs rc-0 by default, which would read as a green Rust lane.
        # Same shape as SCRIPT_KNN_STRICT: direct `make rust-test` keeps the
        # skip for boxes without the toolchain.
        os.environ.setdefault("RUST_TEST_STRICT", "1")
        # qa hard pin #3 (test_coverage_gap_sweep_nov24 §7 T1): a missing or
        # stale graph_kernels .so SKIPS its kernel tests (24 measured on
        # 2026-11-24), so qa would stay green with every Rust-graph pin gone.
        # Same shape again: direct pytest runs keep the skip.
        os.environ.setdefault("GRAPH_KERNELS_STRICT", "1")
    jobs = resolve_jobs(cli_jobs)
    other = _active_runner()
    if other is not None:
        print(
            f"refusing to start: gate '{other.get('lane')}' is already running "
            f"(pid {other.get('pid')}, started {other.get('started')}). Overlapping "
            "gate runs poison each other's leg timings (advisory 5212/5213, "
            "2026-12-11). Wait for it to finish, or kill that pid if it is wedged.",
            file=sys.stderr,
        )
        return 2
    print(f"(gate {name}: jobs={jobs})")
    started_dt = datetime.now()
    started = started_dt.strftime("%Y-%m-%d %H:%M:%S")
    run_id = started_dt.strftime("%Y%m%dT%H%M%S-%f")
    t0 = time.perf_counter()
    _publish_heartbeat(name, run_id)
    try:
        results = run_gate(GATES[name], jobs)
        elapsed = time.perf_counter() - t0
        ended = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print("\n".join(table_lines(results, started=started, ended=ended, elapsed=elapsed)))
        artifact_dir = retain_test_artifacts(name, run_id, started_dt)
        prune_test_artifacts(name)
        report = OUTPUTS_ROOT / f"{name}_report.md"
        write_report(
            report,
            name,
            results,
            jobs,
            started=started,
            elapsed=elapsed,
            artifact_dir=artifact_dir,
        )
        try:
            shown = report.relative_to(REPO_ROOT)
        except ValueError:  # linked-worktree copy lives in the MAIN repo tree
            shown = report
        print(f"appended to {shown}")
        index_run()
    finally:
        _HEARTBEAT.unlink(missing_ok=True)
    return 0 if overall_ok(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
