#!/usr/bin/env python3
"""Tests for helpers/maintenance/maint.py — the routine maintenance orchestrator.

These are pure unit tests against the orchestrator's plan/structure. No
subprocess spawning, no live DB. The actual maintenance steps (db_maint,
snapshot_db, query rebuild) have their own test coverage; here we only
pin the orchestrator's wiring — including the qa-style run report
(`outputs/maint_report.md`: summary table always, failed-step tails on abort).
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]

from helpers.maintenance import maint  # noqa: E402


@pytest.fixture(autouse=True)
def _tmp_report(tmp_path, monkeypatch):
    """Every main() call in this module appends to a REPORT under tmp_path —
    never the real outputs/maint_report.md."""
    monkeypatch.setattr(maint, "REPORT_PATH", tmp_path / "maint_report.md")


def _is_convo_step(cmd: list[str]) -> bool:
    """The two advisory convo steps — matched by script name, because
    'harvest_conversations.py' does not contain the substring 'convo'."""
    return any("conversations.py" in str(a) or "_convo_search.py" in str(a) for a in cmd)


class _FakeProc:
    """Minimal Popen stand-in for maint._run_step: stdout iterator + wait."""

    def __init__(self, rc: int, lines: list[str] | None = None):
        self._rc = rc
        self.stdout = iter(lines or [f"(fake step rc={rc})\n"])

    def wait(self) -> int:
        return self._rc


# --------------------------------------------------------------------------- #
# TestPlan — pin the orchestrator's structure                                 #
# --------------------------------------------------------------------------- #
class TestPlan:
    """Pin the step labels + commands so reordering is a deliberate
    test update, not a silent regression."""

    def test_pre_full_has_eight_steps(self):
        # PRE_FULL (--full only, BEFORE db_maint's recovery backup): pure
        # index rebuilds + the provenance/concept/identifier convergers
        # whose output should land INSIDE the backup. okf-backfill must
        # precede derive-cited-in (it converges the sources[] the latter
        # projects); seed-concepts/identifiers are self-ensure DDL +
        # deterministic projections (ontology_convention_stack S2/S3);
        # seed-nic2008 converges the vocabulary table from the tracked
        # seed JSON (nic2008_seed_table S1 — same family, canonical-only).
        assert len(maint.PRE_FULL_STEPS) == 8
        labels = [label for label, _ in maint.PRE_FULL_STEPS]
        assert labels == [
            "sync-tags (rebuild entity_tags from note YAML)",
            "okf-backfill (converge machine-owned sources[] provenance from note bodies)",
            "row-provenance (converge agent_id/source_tier from source_ref prefixes)",
            "seed-concepts (converge SKOS schemes/concepts/mappings from tags+taxonomy)",
            "identifiers (ensure entity_identifiers registry + converge CIN facets)",
            "seed-nic2008 (converge nic2008 vocabulary table + concept scheme from seed JSON)",
            "rebuild-note-search (rebuild FTS over findata markdowns)",
            "derive-cited-in (project OKF sources[] into edition entities + cited_in edges)",
        ]

    def test_tier1_has_seven_steps(self):
        # 7 since convo_search (2026-09-27): the conversation corpus + index
        # refresh runs BEFORE db_maint so the recovery copy is fresh, and it
        # is advisory (a live-harness lock must not block the backup).
        # 5 before that: centrality_rebuild_contract (2026-09-23) made
        # stamp-centrality explicit — graph-rebuild is data-only and drops
        # the v_centrality_* tables.
        # 8 since the 2026-10-21 gate-arc expansion: csr-rebuild joins so
        # `make maint` refreshes every derived state the gates check.
        # 9 since star_hyperedge_consumer_wiring S2 (2026-11-08):
        # rederive-hyper re-derives the standing families before the
        # snapshot (SQLite writes must precede the backup) and before
        # graph-rebuild (the cache mirrors fresh shapes same-run).
        # 10 since the 2026-11-08 snapshot-ordering arc: the local DuckDB
        # .zst backup is re-captured AFTER graph-rebuild (step 2 alone left
        # it one rebuild stale, so the qa snapshot_check leg was red after
        # every plain maint).
        assert len(maint.TIER1_STEPS) == 10

    def test_tier1_steps_order(self):
        # The order is load-bearing:
        #   0. convo-fresh + convo-rebuild refresh the conversation
        #      corpus/index so the recovery copy is not one session stale
        #   1. db_maint compacts SQLite first
        #   2. snapshot reflects the compacted state
        #   3. graph-rebuild produces a DuckDB cache matching the snapshot
        #      (data-only since centrality_rebuild_contract)
        #   3b. stamp-centrality re-stamps v_centrality_* on the rebuilt
        #      cache (BFS family costs minutes; never the implicit rebuild)
        #   4. the duckdb parquet mirror re-exports AFTER the rebuild+stamp
        #      (step 2's export predates the rebuilt cache; without step 4
        #      the mirror runs one rebuild stale — snapshot_db --check fails)
        #   5. the local DuckDB .zst backup is re-captured for the SAME
        #      reason one layer down: verify_duckdb_snapshot reads the .zst,
        #      so step 2's copy is stale after every rebuild. The SQLite
        #      .zst keeps its step-2 restore-point position.
        labels = [label for label, _ in maint.TIER1_STEPS]
        assert labels == [
            "convo-fresh (harvest harness sessions into the parquet corpus)",
            "convo-rebuild (incremental pointer/FTS refresh; exact-KNN, no ANN index)",
            "db_maint (VACUUM/ANALYZE/REINDEX/integrity)",
            "rederive-hyper (re-derive standing hyperedge families)",
            "snapshot (refresh versioned snapshots)",
            "graph-rebuild (refresh DuckDB cache)",
            "stamp-centrality (re-stamp v_centrality_* tables)",
            "csr-rebuild (refresh CSR substrate)",
            "snapshot duckdb parquet mirror (post-rebuild)",
            "snapshot duckdb .zst backup (post-rebuild)",
        ]

    def test_tier2_has_twenty_one_steps(self):
        # sync-tags + rebuild-note-search moved to PRE_FULL (2026-08-29):
        # their output must land inside the db_maint recovery backup.
        # derive-hyperedges joined 2026-09-14 (hyper incidence store arc):
        # membership dyads regroup into hyper_edges BEFORE the tail
        # snapshot so the closing capture includes them. The HGX compute
        # lanes joined 2026-09-15 (hyper_lane_wiring): they consume the
        # store derive-hyperedges just refreshed and their graph_analytics
        # upserts land inside the same tail snapshot. The static-checks
        # --full backstop joined 2026-09-21 (dirty_gated_corpus_validation
        # default flip): the qa gate is dirty-gated now, so maint-full
        # revalidates the whole corpus before the tail snapshot. The
        # frontmatter --report twin joined the same day
        # (fastjsonschema_split_track): strict-engine full detail as
        # warnings, never blocking.
        # Plus the 2026-10-16 centrality_rebuild_contract pair:
        # "graph-rebuild (re-stamp after company_embeddings bump)" and
        # "stamp-centrality (re-stamp v_centrality_* after the rebuild)",
        # inserted after rebuild-doc-search so recompute-graph never opens a
        # stale cache (GraphCacheStaleError, advisory graph-algos leg).
        # csr-rebuild joined 2026-10-21 (gate-arc expansion) as the new
        # FINAL step: the tail re-snapshot bumps the generation the CSR
        # manifest records, so the substrate must build after it.
        # hyper-core-periphery joined 2026-12-03 (hyper_core_periphery_port
        # S2): the repo-native core-periphery MLE lane, after the HGX
        # centralities and before the tail snapshot.
        assert len(maint.TIER2_STEPS) == 23

    def test_tier2_steps_order(self):
        # Post-ingest re-derivation: the sector --check gates first
        # (CHECK only — the writes are explicit make targets, housekeeping
        # never mutates notes), then company-embeddings --maint refreshes
        # the derived company_embeddings table over the note text (cached,
        # best-effort, never auto-upgrading); rebuild-doc-search refreshes
        # the doc/ corpus sidecar index (research.db untouched);
        # recompute-graph refreshes graph analytics, then derive-insights
        # scans newsletter concall bodies
        # into the quotes/company_metrics tables ONLY (--no-notes), then
        # derive-events refreshes the events timeline (D7) from note prose
        # rendered by the last standalone derive_insights --apply, then
        # derive-hyperedges regroups membership dyads into hyper_edges,
        # the HGX lanes (hyper_lane_wiring) persist hy-MMSBM communities
        # + ho/s centralities over that fresh store, then static-checks
        # --full revalidates the whole corpus (dirty-gating backstop),
        # frontmatter --report prints the strict-engine full detail as
        # warnings without blocking,
        # and re-snapshot captures the full post-ingest state, then
        # csr-rebuild rebuilds the CSR substrate against the tail
        # snapshot's generation (gate-arc expansion, 2026-10-21).
        labels = [label for label, _ in maint.TIER2_STEPS]
        assert labels == [
            "sync-sector-links --check (gate: sector-note company indexes fresh)",
            "sector-hierarchy --check (gate: taxonomy + super-sector notes fresh)",
            "company-embeddings --maint (cached refresh of company_embeddings)",
            "rebuild-doc-search (refresh doc/ FTS+embeddings sidecar index)",
            "derive-countries (home_country + listed_in edges from exchange tickers)",
            "derive-indices (index entities + listed_on_index edges from the sidecar)",
            "graph-rebuild (re-stamp after company_embeddings bump)",
            "stamp-centrality (re-stamp v_centrality_* after the rebuild)",
            "recompute-graph (refresh analytics in graph_analytics)",
            "derive-insights (capture concall quotes + magnitudes into DB; --no-notes)",
            "sync-coverage-tags (converge edition company tags from quote coverage)",
            "sync-tags (rebuild entity_tags + note_tags after coverage convergence)",
            "fold-identifiers (fold exchange ISIN/CIK into entity_identifiers)",
            "derive-events (refresh events timeline from note prose + edges)",
            "derive-hyperedges (regroup membership dyads into hyper_edges; --roles = S4 facets)",
            "graph-rebuild-h (refresh DuckDB cache h_edge/h_incidence — D4)",
            "hyper-communities (hy-MMSBM overlapping communities → graph_analytics)",
            "hyper-centralities (ho/s lanes → graph_analytics)",
            "hyper-core-periphery (core-periphery MLE → graph_analytics)",
            "static-checks --full (full-corpus validation backstop)",
            "frontmatter full-report (jsonschema advisory, never blocks)",
            "snapshot (re-snapshot to include recomputed analytics + events)",
            "csr-rebuild (refresh CSR substrate after the tail snapshot)",
        ]

    def test_derive_insights_precedes_derive_events(self):
        # Ordering retained for stability: with --no-notes, derive-insights
        # writes only the quotes/company_metrics DB tables (no note prose),
        # and derive-events reads note prose rendered by the last standalone
        # derive_insights --apply — so there is no longer a within-run data
        # dependency. Order kept so a future revert to in-maint-full note-
        # rendering would keep working, and for log readability.
        labels = [label for label, _ in maint.TIER2_STEPS]
        assert labels.index(
            "derive-insights (capture concall quotes + magnitudes into DB; --no-notes)"
        ) < labels.index("derive-events (refresh events timeline from note prose + edges)")

    def test_tier1_db_maint_runs_before_snapshot(self):
        # The key ordering invariant: db_maint must precede snapshot
        # so the snapshot reflects a vacuumed state.
        labels = [label for label, _ in maint.TIER1_STEPS]
        assert labels.index("db_maint (VACUUM/ANALYZE/REINDEX/integrity)") < labels.index(
            "snapshot (refresh versioned snapshots)"
        )

    def test_tier1_snapshot_runs_before_graph_rebuild(self):
        # snapshot must precede graph-rebuild so the cache matches the
        # committed snapshot, not a pre-snapshot SQLite state.
        labels = [label for label, _ in maint.TIER1_STEPS]
        assert labels.index("snapshot (refresh versioned snapshots)") < labels.index(
            "graph-rebuild (refresh DuckDB cache)"
        )

    def test_full_composition_elides_tier1_snapshot(self):
        # --full composes PRE_FULL + TIER1-minus-skip + TIER2: the mid-run
        # snapshot's artifacts are unconditionally overwritten by the TIER2
        # tail snapshot, so exactly ONE snapshot runs at the end
        # (maint_full_single_snapshot.md D1). Plain maint keeps all 5 TIER1
        # steps and never runs PRE_FULL. 21 steps since D4 h_*
        # materialisation joined TIER2 (hgx_first_scaling, 2026-09-16);
        # the post-rebuild duckdb parquet mirror (TIER1 step 5) joins the
        # elision — the tail snapshot re-exports it after TIER2 rebuilds.
        # 25 since centrality_rebuild_contract (2026-09-23) added
        # stamp-centrality to TIER1 — but it JOINS the elision (the
        # TIER2 tail's data-only rebuilds would drop the stamp), so the
        # --full composition count is unchanged; the stamp rides plain
        # maint only.
        skipped = [s for s in maint.TIER1_STEPS if s[0] not in maint.TIER1_FULL_SKIP]
        full = maint.PRE_FULL_STEPS + skipped + maint.TIER2_STEPS
        # 6 since the 2026-11-08 snapshot-ordering arc: the post-rebuild
        # .zst re-capture joins the elision — the TIER2 tail snapshot is a
        # full create that lands after the TIER2 rebuilds.
        assert len(maint.TIER1_FULL_SKIP) == 6
        assert "csr-rebuild (refresh CSR substrate)" in maint.TIER1_FULL_SKIP
        assert "snapshot (refresh versioned snapshots)" in maint.TIER1_FULL_SKIP
        assert "snapshot duckdb parquet mirror (post-rebuild)" in maint.TIER1_FULL_SKIP
        assert "snapshot duckdb .zst backup (post-rebuild)" in maint.TIER1_FULL_SKIP
        assert len(full) == len(maint.PRE_FULL_STEPS) + len(skipped) + len(maint.TIER2_STEPS)
        snapshot_labels = [lab for lab, _ in full if lab.startswith("snapshot")]
        assert snapshot_labels == [
            "snapshot (re-snapshot to include recomputed analytics + events)"
        ]
        # Non-skipped TIER1 order is preserved and still precedes TIER2.
        assert [lab for lab, _ in skipped][:2] == [
            "convo-fresh (harvest harness sessions into the parquet corpus)",
            "convo-rebuild (incremental pointer/FTS refresh; exact-KNN, no ANN index)",
        ]
        assert [lab for lab, _ in skipped][2:] == [
            "db_maint (VACUUM/ANALYZE/REINDEX/integrity)",
            "graph-rebuild (refresh DuckDB cache)",
        ]
        full_labels = [lab for lab, _ in full]
        # PRE_FULL precedes db_maint: the recovery backup captures fresh
        # entity_tags + FTS instead of a one-step-stale index state.
        assert full_labels.index(
            "sync-tags (rebuild entity_tags from note YAML)"
        ) < full_labels.index("db_maint (VACUUM/ANALYZE/REINDEX/integrity)")
        # ... and precedes graph-rebuild: sync-tags' E5a sector_
        # classification UPDATE on entities must land before the DuckDB
        # cache rebuild, not rely on lazy re-materialisation.
        assert full_labels.index(
            "rebuild-note-search (rebuild FTS over findata markdowns)"
        ) < full_labels.index("graph-rebuild (refresh DuckDB cache)")


# --------------------------------------------------------------------------- #
# TestCommands — pin the command shape                                        #
# --------------------------------------------------------------------------- #
class TestCommands:
    """The orchestrator shells out via subprocess; pin the command shape."""

    def test_all_commands_use_sys_executable(self):
        # All commands must spawn children under sys.executable — the same
        # interpreter running the orchestrator (venv or system). A PATH-
        # resolved "python3" crashes with ModuleNotFoundError whenever the
        # parent runs from a venv that isn't on PATH (dotenv et al.).
        for _, cmd in maint.PRE_FULL_STEPS + maint.TIER1_STEPS + maint.TIER2_STEPS:
            assert cmd[0] == sys.executable, f"command doesn't start with sys.executable: {cmd}"

    def test_all_scripts_exist(self):
        # Every referenced script path must exist relative to PROJECT_ROOT.
        # A typo or moved file would silently fail at runtime.
        for label, cmd in maint.PRE_FULL_STEPS + maint.TIER1_STEPS + maint.TIER2_STEPS:
            script = cmd[1]
            path = maint.PROJECT_ROOT / script
            assert path.exists(), f"{label}: script not found: {path}"

    def test_db_maint_command_has_no_flags(self):
        # Default invocation — no --sync-check (that's a separate concern),
        # no --dry-run (the orchestrator handles dry-run at its own level).
        cmd = dict(maint.TIER1_STEPS)["db_maint (VACUUM/ANALYZE/REINDEX/integrity)"]
        assert cmd == [sys.executable, "helpers/maintenance/db_maint.py"]

    def test_snapshot_command_includes_duckdb_by_default(self):
        # snapshot_db.py defaults to --with-duckdb (on), so the orchestrator
        # doesn't need to pass it explicitly. But it also doesn't pass
        # --no-duckdb, which would skip the DuckDB snapshot.
        cmd = dict(maint.TIER1_STEPS)["snapshot (refresh versioned snapshots)"]
        assert "--no-duckdb" not in cmd
        # The default IS with-duckdb, so we don't need to pass it.
        assert cmd == [sys.executable, "helpers/maintenance/snapshot_db.py"]

    def test_recompute_graph_command_uses_apply(self):
        # The whole point of maint-full is to persist analytics.
        cmd = dict(maint.TIER2_STEPS)["recompute-graph (refresh analytics in graph_analytics)"]
        assert "--all" in cmd
        assert "--apply" in cmd

    def test_derive_insights_in_maint_full_is_db_only(self):
        # maint-full must run derive-insights with --no-notes so a housekeeping
        # run never mutates company notes (the placement invariant). Note-
        # rendering lives in the standalone derive_insights --apply path (make is dry-run).
        # Removing --no-notes here reintroduces the profile-stripping class
        # of bug.
        cmd = dict(maint.TIER2_STEPS)[
            "derive-insights (capture concall quotes + magnitudes into DB; --no-notes)"
        ]
        assert "--apply" in cmd
        assert "--no-notes" in cmd


# --------------------------------------------------------------------------- #
# TestDryRun                                                                  #
# --------------------------------------------------------------------------- #
class TestDryRun:
    """--dry-run must show the plan without executing anything."""

    def test_dry_run_returns_zero(self, capsys):
        rc = maint.main(["--dry-run"])
        assert rc == 0

    def test_dry_run_does_not_invoke_subprocess(self, monkeypatch):
        # Spy on subprocess.Popen — it should never be called in dry-run.
        called = {"count": 0}

        def spy_popen(*a, **kw):
            called["count"] += 1
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", spy_popen)
        maint.main(["--dry-run"])
        assert called["count"] == 0, "dry-run must not invoke subprocess"

    def test_dry_run_lists_all_tier1_steps(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="maint"):
            maint.main(["--dry-run"])
        output = caplog.text
        for label, _ in maint.TIER1_STEPS:
            assert label in output, f"tier1 step missing from dry-run output: {label}"

    def test_dry_run_full_lists_all_steps(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="maint"):
            maint.main(["--full", "--dry-run"])
        output = caplog.text
        all_steps = (
            maint.PRE_FULL_STEPS
            + [s for s in maint.TIER1_STEPS if s[0] not in maint.TIER1_FULL_SKIP]
            + maint.TIER2_STEPS
        )
        assert len(all_steps) == (
            len(maint.PRE_FULL_STEPS) + len(all_steps) - len(maint.PRE_FULL_STEPS)
        )  # sanity: built from the lists
        assert all(label in caplog.text for label, _ in all_steps)
        for label, _ in all_steps:
            assert label in output, f"step missing from --full dry-run: {label}"
        assert "snapshot (refresh versioned snapshots)" not in output

    def test_dry_run_plain_maint_omits_pre_full(self, caplog):
        # Plain `make maint` runs ONLY TIER1 — the PRE_FULL re-derivations
        # are post-ingest work and must not leak into the routine path.
        import logging

        with caplog.at_level(logging.INFO, logger="maint"):
            maint.main(["--dry-run"])
        output = caplog.text
        assert "sync-tags (rebuild entity_tags from note YAML)" not in output
        assert "rebuild-note-search (rebuild FTS over findata markdowns)" not in output


# --------------------------------------------------------------------------- #
# TestSubprocessFailure — first-failure-aborts semantics                     #
# --------------------------------------------------------------------------- #
class TestSubprocessFailure:
    """If a step fails, the orchestrator must abort — later steps may
    depend on earlier ones (e.g. snapshot must reflect a vacuumed DB)."""

    def test_first_failure_aborts(self, monkeypatch):
        """A non-advisory failure stops the chain immediately.

        The first two steps are advisory (convo refresh), so the stub fails
        the first NON-advisory call — db_maint — and the chain must stop
        there rather than run the snapshot steps against a broken DB.
        """
        calls: list[str] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd[-1])
            if _is_convo_step(cmd):
                return _FakeProc(0)
            return _FakeProc(1)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        rc = maint.main([])
        assert rc == 1
        assert "db_maint.py" in " ".join(calls), "must abort AT the failing step"
        assert "snapshot_db.py" not in " ".join(calls), "later steps must not run after an abort"

    def test_all_succeed_returns_zero(self, monkeypatch):
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        rc = maint.main([])
        assert rc == 0

    def test_failure_in_full_mode_aborts_before_tier2(self, monkeypatch):
        # In --full the composition is PRE_FULL + TIER1-minus-snapshot +
        # TIER2, so call 1 = sync-tags, call 2 = rebuild-note-search. If
        # call 2 fails, the TIER1 steps and all of TIER2 must not run.
        call_count = {"n": 0}
        invoked_cmds: list[str] = []

        def fake_popen(cmd, *a, **kw):
            call_count["n"] += 1
            invoked_cmds.append(cmd[1])  # script path
            # Fail on the 2nd call (rebuild-note-search).
            return _FakeProc(1 if call_count["n"] == 2 else 0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        rc = maint.main(["--full"])
        assert rc == 1
        # Pre-full step 1 ran; everything after the failure must NOT have.
        assert "helpers/core/sync_tags.py" in invoked_cmds
        assert "helpers/maintenance/db_maint.py" not in invoked_cmds
        assert "helpers/graph/algorithms.py" not in invoked_cmds


def _is_stamp_cmd(cmd: list[str]) -> bool:
    return "stamp-centrality" in cmd and any(str(a).endswith("query.py") for a in cmd)


def _is_rebuild_cmd(cmd: list[str]) -> bool:
    return "rebuild" in cmd and any(str(a).endswith("query.py") for a in cmd)


def _is_doc_search_cmd(cmd: list[str]) -> bool:
    return any("rebuild_doc_search.py" in str(a) for a in cmd)


@pytest.fixture()
def offline(monkeypatch):
    """Hermetic graph store: not quack-served, and the stamp probe answers
    ``state["probe"]`` (True = missing, False = present, None = unreadable)
    instead of reading the real cache."""
    monkeypatch.setattr(maint, "_graph_store_served", lambda: False)
    state = {"probe": True}
    monkeypatch.setattr(maint, "_centrality_stamps_missing", lambda path=None: state["probe"])
    return state


# --------------------------------------------------------------------------- #
# TestExitRestamp — no exit leaves a centrality-less cache behind             #
# --------------------------------------------------------------------------- #
class TestExitRestamp:
    """A data-only rebuild drops v_centrality_*. --full re-stamps once (TIER2
    step 8) and then rebuilds AGAIN at step 16 with no stamp after it, so an
    abort inside the seven-step window — or a clean run whose tail rebuild
    saw an edge/vertex change — left the cache unstamped (2026-12-05: 15 of
    16 steps, 36 of 45 objects). The exit path re-stamps when, and only when,
    the run ends with the stamps dropped."""

    def _last_report(self, mode: str = "maint-full") -> str:
        return maint.REPORT_PATH.read_text().split(f"# make {mode} — maint report")[-1]

    def test_window_helpers_key_on_the_step_name(self):
        assert maint._opens_stamp_window("graph-rebuild (refresh DuckDB cache)")
        assert maint._opens_stamp_window(
            "graph-rebuild-h (refresh DuckDB cache h_edge/h_incidence — D4)"
        )
        assert maint._closes_stamp_window(
            "stamp-centrality (re-stamp v_centrality_* after the rebuild)"
        )
        assert not maint._opens_stamp_window(
            "recompute-graph (refresh analytics in graph_analytics)"
        )
        assert not maint._closes_stamp_window("graph-rebuild (refresh DuckDB cache)")
        assert _is_stamp_cmd(maint._stamp_cmd())  # the recipe's own command

    def test_stamp_probe_reads_the_cache(self, tmp_path):
        import contextlib

        import duckdb

        bare = tmp_path / "bare.duckdb"
        with contextlib.closing(duckdb.connect(str(bare))) as con:
            con.execute("CREATE TABLE v_node (name VARCHAR)")
        assert maint._centrality_stamps_missing(bare) is True  # what a rebuild leaves
        stamped = tmp_path / "stamped.duckdb"
        with contextlib.closing(duckdb.connect(str(stamped))) as con:
            con.execute("CREATE TABLE v_centrality_degree (name VARCHAR, score DOUBLE)")
        assert maint._centrality_stamps_missing(stamped) is False
        # a cache the probe cannot read answers nothing — None, not a verdict
        assert maint._centrality_stamps_missing(tmp_path / "absent.duckdb") is None

    def test_full_mode_abort_inside_the_window_restamps_on_exit(self, monkeypatch, offline):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            return _FakeProc(1 if _is_doc_search_cmd(cmd) else 0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 1  # the abort is still an abort
        assert sum(1 for c in calls if _is_rebuild_cmd(c)) == 1  # only TIER1's rebuild ran
        stamps = [c for c in calls if _is_stamp_cmd(c)]
        assert len(stamps) == 1  # TIER1's own stamp is elided in --full
        assert _is_stamp_cmd(calls[-1]), "the re-stamp is the last thing the run does"
        text = self._last_report()
        assert maint._EXIT_STAMP_LABEL in text
        assert "FAIL (aborted)" in text  # the verdict does not soften

    def test_clean_full_run_restamps_when_the_tail_rebuild_dropped_the_stamps(
        self, monkeypatch, offline
    ):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 0
        # TIER1 + TIER2 step 7 + the TIER2 tail rebuild (step 16)
        assert sum(1 for c in calls if _is_rebuild_cmd(c)) == 3
        assert sum(1 for c in calls if _is_stamp_cmd(c)) == 2  # TIER2 step 8 + the exit re-stamp
        assert _is_stamp_cmd(calls[-1])
        text = self._last_report()
        assert maint._EXIT_STAMP_LABEL in text
        assert "maint PASS" in text

    def test_clean_full_run_skips_the_exit_restamp_when_the_stamps_survived(
        self, monkeypatch, offline
    ):
        # a hyper-only dirty patch keeps the stamps: nothing to redo
        offline["probe"] = False
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 0
        assert sum(1 for c in calls if _is_stamp_cmd(c)) == 1  # TIER2 step 8 only
        assert maint._EXIT_STAMP_LABEL not in self._last_report()

    def test_abort_before_the_rebuild_restamps_nothing(self, monkeypatch, offline):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            if _is_convo_step(cmd):
                return _FakeProc(0)
            return _FakeProc(1)  # db_maint fails, before any rebuild

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1
        assert not any(_is_stamp_cmd(c) for c in calls)

    def test_plain_mode_abort_after_its_stamp_restamps_nothing(self, monkeypatch, offline):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            if _is_convo_step(cmd):
                return _FakeProc(0)
            if any("csr.py" in str(a) for a in cmd):  # the step after TIER1's stamp
                return _FakeProc(1)
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1
        assert sum(1 for c in calls if _is_stamp_cmd(c)) == 1  # the recipe's, none extra

    def test_failed_rebuild_opens_no_window(self, monkeypatch, offline):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            if _is_rebuild_cmd(cmd):
                return _FakeProc(1)  # the swap never happened: nothing was dropped
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1
        assert not any(_is_stamp_cmd(c) for c in calls)

    def test_unreadable_cache_still_restamps(self, monkeypatch, offline):
        # the probe can only VETO: a cache held by a writer (2026-12-05: the
        # quack server restarting) must not silently skip the re-stamp
        offline["probe"] = None
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            return _FakeProc(1 if _is_doc_search_cmd(cmd) else 0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 1
        assert sum(1 for c in calls if _is_stamp_cmd(c)) == 1  # the step record decides

    def test_a_failed_recipe_stamp_is_not_retried(self, monkeypatch, offline):
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            if _is_stamp_cmd(cmd):
                return _FakeProc(1)
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1  # plain mode: TIER1's stamp is the failing step
        assert sum(1 for c in calls if _is_stamp_cmd(c)) == 1  # once, not again on exit

    def test_exit_restamp_is_skipped_not_run_when_the_store_became_served(self, monkeypatch):
        served = {"on": False}
        monkeypatch.setattr(maint, "_graph_store_served", lambda: served["on"])
        calls: list[list[str]] = []

        def fake_popen(cmd, *a, **kw):
            calls.append(cmd)
            if _is_doc_search_cmd(cmd):
                served["on"] = True  # the server comes up mid-run
                return _FakeProc(1)
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 1
        assert not any(_is_stamp_cmd(c) for c in calls)  # a served store refuses the swap
        assert f"{maint._EXIT_STAMP_LABEL} | 0.00 | ⊘ SKIP (served store)" in self._last_report()

    def test_failed_exit_restamp_is_a_reported_failure(self, monkeypatch, offline):
        def fake_popen(cmd, *a, **kw):
            if _is_doc_search_cmd(cmd):
                return _FakeProc(1)
            if _is_stamp_cmd(cmd):
                return _FakeProc(1, ["graph.duckdb is served by the quack server\n"])
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main(["--full"]) == 1
        text = self._last_report()
        assert f"## {maint._EXIT_STAMP_LABEL} (FAILED)" in text
        assert "graph.duckdb is served by the quack server" in text

    def test_dry_run_never_probes_nor_restamps(self, monkeypatch):
        def boom(path=None):
            raise AssertionError("a dry run must not touch the cache")

        monkeypatch.setattr(maint, "_centrality_stamps_missing", boom)
        calls: list[list[str]] = []
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: calls.append(cmd))
        assert maint.main(["--full", "--dry-run"]) == 0
        assert calls == []


# --------------------------------------------------------------------------- #
# TestReport — the qa-style run log (outputs/maint_report.md)                        #
# --------------------------------------------------------------------------- #
class TestReport:
    """Every real run appends a timestamped table to outputs/maint_report.md;
    failed steps additionally leave their captured output tail behind
    (the debugging evidence a bare 'exit 1' never shows). The autouse
    _tmp_report fixture repoints REPORT_PATH at tmp_path."""

    def _read(self) -> str:
        return maint.REPORT_PATH.read_text()

    def test_success_run_appends_table_no_tails(self, monkeypatch):
        # Hermetic: a resident quack server on the box would otherwise skip
        # the two file-lane steps (and rederive-hyper under the wire-unsafe
        # guard) and the N/N count below would read 8/10 (the skip-masking
        # fix made that live state VISIBLE).
        monkeypatch.setattr(maint, "_graph_store_served", lambda: False)
        monkeypatch.setattr(maint, "_research_store_served", lambda: False)
        monkeypatch.setattr(
            maint.subprocess,
            "Popen",
            lambda cmd, *a, **kw: _FakeProc(0, ["all good\n"]),
        )
        assert maint.main([]) == 0
        text = self._read()
        assert "# make maint — maint report" in text
        assert "db_maint (VACUUM/ANALYZE/REINDEX/integrity)" in text
        assert "✓ OK" in text
        assert f"{len(maint.TIER1_STEPS)}/{len(maint.TIER1_STEPS)} steps ok" in text
        assert "PASS" in text
        assert "FAILED" not in text  # successes stay lean: no output tails

    def test_served_store_skips_are_reported_not_ok(self, monkeypatch):
        """The skip-masking fix (pending.md, filed 2026-11-20): file-lane
        steps skipped under the quack-served store must read `⊘ SKIP` in
        the table and break out of the ok count — never `✓ OK` at 0.00s in
        an `N/N steps ok` line (30 of 51 real runs were masked that way)."""
        monkeypatch.setattr(maint, "_graph_store_served", lambda: True)
        monkeypatch.setattr(maint, "_research_store_served", lambda: True)
        monkeypatch.setattr(
            maint.subprocess,
            "Popen",
            lambda cmd, *a, **kw: _FakeProc(0, ["all good\n"]),
        )
        assert maint.main([]) == 0  # a skip is by-design continuation, not failure
        text = self._read().split("# make maint — maint report")[-1]
        n = len(maint.TIER1_STEPS)
        assert (
            text.count("⊘ SKIP (served store)") == 3
        )  # graph-rebuild + stamp-centrality + rederive-hyper
        assert "✓ OK" in text  # the non-file-lane steps really ran
        assert f"{n - 3}/{n} steps ok · 3 skipped (served store)" in text
        assert "maint PASS" in text  # verdict unchanged — but the count is honest

    def test_failed_step_gets_tail_and_fail_row(self, monkeypatch):
        """A non-advisory failure aborts and is reported with its tail.

        The stub fails on the first NON-advisory call, so the two advisory
        convo steps pass and db_maint is the one that aborts the chain.
        """
        state = {"advisory": 0}

        def fake_popen(cmd, *a, **kw):
            if _is_convo_step(cmd):
                state["advisory"] += 1
                return _FakeProc(0)
            return _FakeProc(2, ["step stderr line 1\n", "ERROR: the actual cause\n"])

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1
        # the report file is APPENDED across tests — read only this run
        text = self._read().split("# make maint — maint report")[-1]
        assert "✗ FAIL" in text
        assert f"{state['advisory']}/{state['advisory'] + 1} steps ok" in text
        assert "FAIL (aborted)" in text
        assert "## db_maint (VACUUM/ANALYZE/REINDEX/integrity) (FAILED)" in text
        assert "ERROR: the actual cause" in text  # the tail is the evidence

    def test_advisory_failure_does_not_abort_the_chain(self, monkeypatch):
        """A live-harness lock must not cost the operator the backup."""
        seen: list[str] = []

        def fake_popen(cmd, *a, **kw):
            seen.append(cmd[-1])
            if _is_convo_step(cmd):
                return _FakeProc(1, ["database is locked\n"])
            return _FakeProc(0)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 0, "advisory failure must not fail the run"
        assert "db_maint.py" in " ".join(seen), "db_maint must still run"
        text = self._read().split("# make maint — maint report")[-1]
        assert "WARN (advisory, continued)" in text
        assert "PASS (with advisory warnings)" in text
        assert "FAIL (aborted)" not in text.split("advisory warnings")[-1]

    def test_full_mode_header_says_maint_full(self, monkeypatch):
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        assert maint.main(["--full"]) == 0
        assert "# make maint-full — maint report" in self._read()

    def test_report_appends_across_runs(self, monkeypatch):
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        maint.main([])
        maint.main([])
        text = self._read()
        assert text.count("# make maint — maint report") == 2  # append-only history

    def test_dry_run_writes_no_report(self, monkeypatch):
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        assert maint.main(["--dry-run"]) == 0
        assert not maint.REPORT_PATH.exists()


class TestRetention:
    """gate_output_fidelity S4: a maint run now retains one FULL log per step
    under .artifacts/maint/<run-id>/ and names that dir in the report, so
    `gate_query output --gate maint --leg L` can reach the whole output rather
    than the 60-line tail the report keeps for a red step."""

    def _read(self) -> str:
        return maint.REPORT_PATH.read_text()

    def _fix_run_id(self, monkeypatch, run_id="20260101T000000-000000"):
        monkeypatch.setattr(maint.gate_retain, "run_id_now", lambda: run_id)
        return run_id

    def test_report_names_the_artifact_dir_and_exit(self, monkeypatch, tmp_path):
        run_id = self._fix_run_id(monkeypatch)
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        assert maint.main([]) == 0
        text = self._read().split("# make maint — maint report")[-1]
        # relative to the OUTPUTS root (the report's dir), which is how
        # gate_query resolves it — never absolute, never a bare run dir
        assert f"**Artifacts:** .artifacts/maint/{run_id}" in text
        assert "**Exit:** 0" in text
        # the meta must stay inside the first lines gate_query parses
        assert text.strip().splitlines().index("**Exit:** 0") < 8

    def test_each_step_writes_a_full_log(self, monkeypatch, tmp_path):
        run_id = self._fix_run_id(monkeypatch, "20260101T000001-000000")
        log_dir = tmp_path / ".artifacts" / "maint" / run_id
        long_output = [f"line-{i}\n" for i in range(120)]
        monkeypatch.setattr(
            maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0, long_output)
        )
        assert maint.main([]) == 0
        logs = sorted(log_dir.glob("maint.*.log"))
        assert len(logs) == len(maint.TIER1_STEPS)
        body = logs[0].read_text()
        # every line, not the deque's 400-line cap and not the 60-line tail
        assert "line-0" in body and "line-119" in body

    def test_failed_step_log_keeps_the_whole_output(self, monkeypatch, tmp_path):
        run_id = self._fix_run_id(monkeypatch, "20260101T000002-000000")
        log_dir = tmp_path / ".artifacts" / "maint" / run_id
        noisy = [f"noise-{i}\n" for i in range(100)] + ["FATAL: the real cause\n"]

        def fake_popen(cmd, *a, **kw):
            return _FakeProc(0) if _is_convo_step(cmd) else _FakeProc(2, noisy)

        monkeypatch.setattr(maint.subprocess, "Popen", fake_popen)
        assert maint.main([]) == 1
        failed = [p for p in log_dir.glob("maint.*.log") if "noise-0" in p.read_text()]
        assert len(failed) == 1
        assert "FATAL: the real cause" in failed[0].read_text()
        text = self._read().split("# make maint — maint report")[-1]
        assert "**Exit:** 1" in text

    def test_dry_run_creates_no_artifacts(self, monkeypatch, tmp_path):
        monkeypatch.setattr(maint.subprocess, "Popen", lambda cmd, *a, **kw: _FakeProc(0))
        assert maint.main(["--dry-run"]) == 0
        assert not (tmp_path / ".artifacts").exists()


# --------------------------------------------------------------------------- #
# Convo dead-block tripwire (convo_search_drop_hnsw_numpy_copy_compact S3)     #
# --------------------------------------------------------------------------- #
class TestConvoCompactTripwire:
    """The maint-cycle --compact tripwire: per-run, store-state-driven,
    orchestrator-owned (same idiom as _served_file_lane_skip).

    It APPENDS --compact; it must never remove --incremental, because the
    incremental pass is what refreshes the corpus and a COPY compaction
    would otherwise carry already-stale rows. Only the convo-rebuild cmd
    may change — labels, tuple shape, cmd[0], cmd[1] and every other step
    must survive untouched."""

    @staticmethod
    def _convo_cmd():
        ((label, cmd),) = [s for s in maint.TIER1_STEPS if s[0].split(" (")[0] == "convo-rebuild"]
        return label, list(cmd)

    def _run(self, monkeypatch, anatomy_dict):
        monkeypatch.setattr(
            "helpers.maintenance.duckdb_block_anatomy.anatomy", lambda db: anatomy_dict
        )
        logger = logging.getLogger("test_tripwire")
        steps = [(label, list(cmd)) for label, cmd in maint.TIER1_STEPS]
        return maint._maybe_compact_convo(steps, logger)

    def test_above_trigger_appends_compact(self, monkeypatch):
        # 70% of 3 GB — above both legs of the recalibrated (2026-11-08)
        # trigger max(2 GB, 60% of file).
        hot = {"status": "ok", "file_bytes": 3_000_000_000, "dead_bytes": 2_100_000_000}
        label, _cmd = self._convo_cmd()
        steps = self._run(monkeypatch, hot)
        convo = [s for s in steps if s[0] == label]
        assert len(convo) == 1
        assert "--compact" in convo[0][1]
        # --incremental MUST survive: compaction carries rows, it does not
        # refresh the corpus.
        assert "--incremental" in convo[0][1]

    def test_below_trigger_leaves_step_alone(self, monkeypatch):
        cool = {"status": "ok", "file_bytes": 1_900_032_000, "dead_bytes": 694_000_000}
        label, _cmd = self._convo_cmd()
        steps = self._run(monkeypatch, cool)
        convo = [s for s in steps if s[0] == label]
        assert "--incremental" in convo[0][1]
        assert "--compact" not in convo[0][1]

    def test_unavailable_probe_degrades_to_incremental(self, monkeypatch):
        label, _cmd = self._convo_cmd()
        steps = self._run(monkeypatch, {"status": "unavailable", "reason": "IOException"})
        convo = [s for s in steps if s[0] == label]
        assert "--incremental" in convo[0][1]
        assert "--compact" not in convo[0][1]

    def test_raising_probe_degrades_to_incremental(self, monkeypatch, caplog):
        def boom(db):
            raise RuntimeError("io exploded")

        monkeypatch.setattr("helpers.maintenance.duckdb_block_anatomy.anatomy", boom)
        label, _cmd = self._convo_cmd()
        steps = maint._maybe_compact_convo(
            [(lb, list(c)) for lb, c in maint.TIER1_STEPS], logging.getLogger("test_tripwire")
        )
        convo = [s for s in steps if s[0] == label]
        assert "--incremental" in convo[0][1]
        assert any("compact-tripwire probe failed" in r.message for r in caplog.records)

    def test_already_present_is_idempotent(self, monkeypatch):
        """A human running --compact by hand must not get it twice."""
        hot = {"status": "ok", "file_bytes": 3_000_000_000, "dead_bytes": 2_100_000_000}
        label, _cmd = self._convo_cmd()
        steps = [(lb, list(c)) for lb, c in maint.TIER1_STEPS]
        for i, (lb, c) in enumerate(steps):
            if lb.split(" (")[0] == "convo-rebuild":
                c.append("--compact")
                steps[i] = (lb, c)
        out = self._run(monkeypatch, hot)
        convo = [s for s in out if s[0] == label]
        assert convo[0][1].count("--compact") == 1

    def test_trigger_leaves_every_other_step_untouched(self, monkeypatch):
        hot = {"status": "ok", "file_bytes": 3_000_000_000, "dead_bytes": 2_100_000_000}
        label, _cmd = self._convo_cmd()
        before = [(lb, list(c)) for lb, c in maint.TIER1_STEPS]
        steps = self._run(monkeypatch, hot)
        assert len(steps) == len(before)
        for (bl, bc), (al, ac) in zip(before, steps):
            assert bl == al, "labels never change"
            if bl != label:
                assert bc == ac, f"non-convo step mutated: {bl}"
        # module constants untouched (shallow-copy semantics)
        orig = [c for lb, c in maint.TIER1_STEPS if lb == label][0]
        assert "--incremental" in orig and "--compact" not in orig

    def test_module_constant_lists_unchanged_after_trigger(self, monkeypatch):
        """The trigger must not leak into TIER1_STEPS (the plan log, dry-run
        and every later run read the same module list)."""
        hot = {"status": "ok", "file_bytes": 3_000_000_000, "dead_bytes": 2_100_000_000}
        self._run(monkeypatch, hot)
        assert all("--compact" not in c for _l, c in maint.TIER1_STEPS)
