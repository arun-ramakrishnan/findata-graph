#!/usr/bin/env python3
"""Routine maintenance orchestrator for the FinData DBs.

Chains the maintenance steps in the right order, in THREE blocks:

  PRE_FULL (``--full`` only, BEFORE the recovery backup) — pure index
  rebuilds + provenance convergers whose output must land INSIDE the
  db_maint recovery copy:

    0a. ``sync_tags.py``           — rebuild entity_tags from note YAML.
                                     Also E5a-derives entities.sector_
                                     classification from sector/* tags:
                                     running it before graph-rebuild means
                                     the DuckDB cache is rebuilt from the
                                     post-sync state instead of lazily
                                     re-materialising on next connect.
    0b. ``backfill_okf_provenance.py --apply`` — converge machine-owned
                                     frontmatter provenance (``sources[]``
                                     + ``stale_after``) from note bodies.
                                     Hand-written edition blocks (the
                                     Stage-5 curation layer) have no
                                     writer that splices sources[] — this
                                     converger is what keeps them
                                     citation-fresh; idempotent no-op
                                     once converged. Bodies/rosters/
                                     chatter blocks are never touched
                                     (the note-mutation carve-out covers
                                     ONLY the machine-owned provenance
                                     keys).
    0c. ``rebuild_note_search.py`` — rebuild FTS over findata markdowns
                                     (after 0b so indexes see converged
                                     titles).
    0d. ``derive_cited_in.py --apply`` — project OKF ``sources[]`` into
                                     edition entities + ``cited_in``
                                     edges (INSERT OR IGNORE / UNIQUE-
                                     constrained: guaranteed no-op
                                     between ingests). Reads the
                                     sources[] converged by 0b. Writes
                                     entities + graph_edges, so it must
                                     precede TIER1 graph-rebuild — the
                                     paired DuckDB rebuild the placement
                                     rule requires happens in the same
                                     run (before 2026-09-04 it only
                                     existed as the never-run manual
                                     ``make derive-cited-in-rebuild``).

    All four are full rebuilds / deterministic projections of already-
    stamped state, so keeping them outside the backup's protection costs
    nothing (a corrupt run is fixed by rerunning the step) — while the
    backup captures fresh indexes instead of a one-step-stale FTS.

  TIER1 (``make maint``; always-safe housekeeping):

    0. ``harvest_conversations.py`` + ``rebuild_convo_search.py
       --incremental`` — refresh the harness conversation corpus and its
       pointer index so the recovery copy below captures a fresh one
       rather than one trailing the live opencode session. ADVISORY: a
       locked harness db or a live rebuild logs a warning and the chain
       continues, because the index is rebuildable from the corpus while
       the backup is not.
    1. ``db_maint.py``     — VACUUM/ANALYZE/REINDEX/integrity on SQLite +
                             CHECKPOINT/VACUUM on the DuckDB cache.
                             Produces ``db-backup/*_backup.*.zst``: the
                             POST-index-refresh / PRE-data-derivation /
                             pre-VACUUM recovery point, kept distinct
                             from the versioned snapshot below. The
                             data-writing derivations (analytics,
                             quotes/company_metrics, events) deliberately
                             run AFTER it — the backup is their restore
                             point, so a corrupting derivation never
                             flows into the recovery copy.
    2. ``snapshot_db.py``  — refresh ``db-backup/research.snapshot.duckdb.zst`` +
                             ``db-backup/graph.snapshot.duckdb.zst`` (the
                             git-tracked versioned snapshots, post-mutation) +
                             the corpus-cache twin ``corpus.snapshot.db.zst``
                             (private note bodies — snapshot-excluded, so
                             db-backup is its only copy).
    3. ``query.py rebuild`` — rebuild the DuckDB cache from the just-
                             snapshotted SQLite so the cache matches. Data-only since the
                             centrality_rebuild_contract — step 3b's stamp
                             below re-stamps v_centrality_*.
    3b. ``snapshot_db.py --parquet-duckdb-only`` — re-export the duckdb
                             parquet mirror AFTER the rebuild (step 2's
                             export predates it; without this the mirror
                             is one rebuild stale).

  In ``--full`` mode step 2 is ELIDED (TIER1_FULL_SKIP): the TIER2 tail
  re-snapshots everything (step 10), so the mid-run snapshot's artifacts
  would be unconditionally overwritten — its only value is crash-safety,
  which ``db_maint``'s pre-mutation ``db-backup/`` copies already cover.

  TIER2 (``--full`` only; post-ingest re-derivation):
    4. ``sync_sector_wikilinks.py --check`` — GATE only: abort when sector-
                             note company indexes are stale; the WRITE is the
                             explicit ``make sync-sector-links`` (housekeeping
                             never mutates notes).
    4b. ``build_sector_hierarchy.py --check`` — GATE only: abort on taxonomy
                             coverage errors or drifted Child Sectors (auto) /
                             up-link regions; the WRITE (which also writes
                             entities + belongs_to edges) is the explicit
                             ``--apply`` run.
    5. ``embeddings.py --maint`` — cached refresh of ``company_embeddings``
                             over the note text (Q3 sidecar cache; GC of
                             deleted companies). Best-effort: exits 0 with
                             a WARNING (no writes) when the local embedder
                             is unavailable or the table isn't bge-populated
                             — never an auto-upgrade.
    6. ``rebuild_doc_search.py`` — refresh the doc/ corpus sidecar index
                             (FTS + embeddings; research.db untouched, and
                             the step takes its own last-good backup).
    7. ``algorithms.py --all --apply`` — refresh pagerank/betweenness/louvain.
    8. ``derive_insights.py findata --apply --no-notes`` — scan newsletter concall
                           bodies; capture quotes + magnitudes into the
                           quotes/company_metrics tables ONLY (DB-write).
                           Note-rendering (``## The Chatter`` / ``## Key Figures``
                           blocks) is deliberately OFF here so a housekeeping
                           run never mutates notes — run ``derive_insights.py
                           findata --apply`` standalone (make derive-insights
                           is only the dry-run preview) to render/refresh
                           those blocks.
                           derive-events (step 9) reads note prose rendered by
                           the last standalone apply, so this
                           step and step 9 are no longer within-run coupled.
    9. ``derive_events.py --apply`` — refresh the events timeline (D7) from the
                           newly-synced note prose + existing edges.
 10. ``snapshot_db.py``  — the single snapshot of a --full run: commits the
                           vacuumed DBs, the recomputed analytics and the
                           refreshed events in one pass.

Plain ``make maint`` runs ONLY TIER1: PRE_FULL and TIER2 are post-ingest
re-derivations (the placement invariant — a derivation step belongs in
maint-full iff it writes only SQLite tables, NOT entities/graph_edges,
which need a paired DuckDB rebuild). Between ingests both PRE_FULL steps
are guaranteed no-ops, so plain maint never pays for them.

Each step is a separate subprocess so its CLI logging is preserved and
a failure in one step doesn't corrupt another's state. Step output
streams live to the console AND is captured: every real run appends a
timestamped summary table — plus the tail of any failed step's output —
to ``outputs/maint_report.md`` (same append-only philosophy
as the gate reports in tests/run_gate_report.py → outputs/qa_report.md), so a
bare "step failed with exit 1" always leaves the step's own stderr
behind for post-mortem. ``--dry-run`` writes no report.

Order rationale: PRE_FULL index refreshes land before the backup so the
recovery copy carries fresh indexes; db_maint compacts SQLite before
the snapshot (plain mode: step 2; --full: step 10) so it reflects the
compacted state, and graph-rebuild (step 3) produces a DuckDB cache
whose content the final --full snapshot re-commits. If snapshot ran
before db_maint, the snapshot would have un-vacuumed free pages; if
graph-rebuild ran first, the cache would be stale after the snapshot.

Usage:
  python3 helpers/maintenance/maint.py            # tier 1 (always-safe)
  python3 helpers/maintenance/maint.py --full     # tier 1 + post-ingest cleanup
  python3 helpers/maintenance/maint.py --dry-run  # show plan, do nothing
  make maint                                      # equivalent
  make maint-full                                 # equivalent to --full
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))  # bootstrap for helpers.* imports  # noqa: E402

from helpers.misc import gate_retain  # noqa: E402

try:
    from helpers.core.corpus import Corpus  # S1b shared walk  # noqa: E402

    _HAS_CORPUS = True
except ImportError:  # pragma: no cover
    Corpus = None  # type: ignore[assignment]
    _HAS_CORPUS = False

# Append-only run log (gitignored, like the gate reports). Module-level
# and monkeypatchable so tests never touch the real file.
REPORT_PATH = PROJECT_ROOT / "outputs" / "maint_report.md"
_TAIL_LINES = 60  # lines appended to the report per failed step
_CAPTURE_LINES = 400  # rolling in-memory cap while streaming

# Per-run artifact dir (outputs/.artifacts/maint/<run-id>): the report keeps
# 60 tail lines per FAILED step, which was all `gate_query output` could ever
# reach — every maint run indexed as artifact_state='not_collected'. One full
# log per step fixes that; None = retention off (tests, import-only use).
_ARTIFACT_KEEP_RUNS = 40
_RUN_LOG_DIR: Path | None = None
_RUN_ID: str | None = None


def _graph_store_served() -> bool:
    """True when memory/graph.duckdb is attached to the local quack
    server. Lazy import + blanket except: a broken duckdb_shared must
    never take the maint chain down."""
    try:
        from helpers.core.duckdb_shared import is_served

        return is_served(PROJECT_ROOT / "memory" / "graph.duckdb")
    except Exception:  # pragma: no cover — defensive
        return False


def _research_store_served() -> bool:
    """True when memory/research.duckdb is attached to the local quack
    server (same lazy-import + blanket-extract contract as above)."""
    try:
        from helpers.core.duckdb_shared import is_served

        return is_served(PROJECT_ROOT / "memory" / "research.duckdb")
    except Exception:  # pragma: no cover — defensive
        return False


# TIER1 steps that are file-lane only: they end in _rebuild_via_swap
# (fresh build + os.replace) and a quack-served store refuses them by
# design (split-brain guard, query.py assert_not_served). Stamp-centrality
# looked wire-capable but its CLI is fresh=True + restamp — a swap too.
_FILE_LANE_STEPS = ("graph-rebuild", "stamp-centrality")

# Steps that WRITE the research duckdb and are unsafe in wire mode even
# though they are not file-lane swaps: the research tables carry out-of-band
# nextval() id defaults (hyper_edges/graph_edges/quotes/events/
# company_metrics), and a wire client resolves the default's sequence name
# against its OWN current catalog — never the attached store — so INSERT/UPDATE
# binding fails with "Sequence with name ... does not exist" (2026-12-15 maint
# run). File mode (quack stopped) resolves the default in the file's own
# catalog and works, so the step skips with the quack-stop remediation instead.
_WIRED_UNSAFE_STEPS = ("rederive-hyper",)


def _served_wire_unsafe_skip(label: str, logger: logging.Logger) -> _StepResult | None:
    """Skip result for research-writing steps while the store is quack-served.

    Mirrors ``_served_file_lane_skip``: the step would crash on wire-mode
    sequence-default resolution (see _WIRED_UNSAFE_STEPS), so skipping with
    the remediation beats aborting the whole chain.
    """
    if label.split(" (")[0] not in _WIRED_UNSAFE_STEPS or not _research_store_served():
        return None
    reason = (
        "skipped: memory/research.duckdb is served by the quack server and this "
        "writer binds nextval() id defaults that wire mode cannot resolve; "
        "stop it (`make quack-stop`) for the offline run"
    )
    logger.warning("skipping %s — %s", label, reason.removeprefix("skipped: "))
    # Retain the reason under this step's log name too: a skipped step reads
    # as OK in the index, and "no log at all" would look like a retention gap.
    if _RUN_LOG_DIR is not None and _RUN_ID is not None:
        gate_retain.write_step_log(
            gate_retain.step_log_path(
                gate_retain.artifacts_root_for(REPORT_PATH), "maint", _RUN_ID, label
            ),
            label,
            f"{reason}\n",
        )
    return _StepResult(label, 0, 0.0, [reason], skip_reason="served store")


def _served_file_lane_skip(label: str, logger: logging.Logger) -> _StepResult | None:
    """Skip result for file-lane steps while the graph store is quack-served.

    The rebuild lane is file-lane only (fresh build + ``os.replace`` swap) and
    refuses a quack-served store by design (split-brain guard). Skipping with
    the remediation beats aborting the whole chain (2026-10-22).
    """
    if label.split(" (")[0] not in _FILE_LANE_STEPS or not _graph_store_served():
        return None
    reason = (
        "skipped: memory/graph.duckdb is served by the quack server; "
        "stop it (`make quack-stop`) for the offline rebuild"
    )
    logger.warning("skipping %s — %s", label, reason.removeprefix("skipped: "))
    # Retain the reason under this step's log name too: a skipped step reads
    # as OK in the index, and "no log at all" would look like a retention gap.
    if _RUN_LOG_DIR is not None and _RUN_ID is not None:
        gate_retain.write_step_log(
            gate_retain.step_log_path(
                gate_retain.artifacts_root_for(REPORT_PATH), "maint", _RUN_ID, label
            ),
            label,
            f"{reason}\n",
        )
    return _StepResult(label, 0, 0.0, [reason], skip_reason="served store")


# The data-only rebuild drops v_centrality_* (centrality_rebuild_contract)
# and the re-stamp is its own step. --full mode elides the TIER1 stamp
# (TIER1_FULL_SKIP), re-stamps once at TIER2 step 8, then rebuilds AGAIN at
# step 16 (graph-rebuild-h runs the same `query.py rebuild`) with no stamp
# after it — so an abort inside the seven-step window, or a clean run whose
# tail rebuild saw an edge/vertex change, both ended with a centrality-less
# cache that would "re-warm on the next plain maint" (skipped whenever the
# store is quack-served). 2026-12-05: run 4 passed 15 of 16 and left 36 of
# 45 objects. main() tracks the pair and, when the run ends with the stamps
# dropped, runs the stamp once on the way out.
_REBUILD_STEP_PREFIX = "graph-rebuild"
_STAMP_STEP = "stamp-centrality"
_EXIT_STAMP_LABEL = "stamp-centrality (exit re-stamp: a rebuild ran, no stamp followed)"


def _closes_stamp_window(label: str) -> bool:
    """True for the step that re-stamps v_centrality_* (label, not position)."""
    return label.split(" (")[0] == _STAMP_STEP


def _opens_stamp_window(label: str) -> bool:
    """True for every data-only rebuild step — graph-rebuild and -h."""
    return label.split(" (")[0].startswith(_REBUILD_STEP_PREFIX)


def _stamp_cmd() -> list[str]:
    """The recipe's own stamp-centrality command — never a second copy."""
    return next(cmd for label, cmd in TIER1_STEPS if _closes_stamp_window(label))


def _centrality_stamps_missing(path: Path | None = None) -> bool | None:
    """True when the graph cache holds no ``v_centrality_*`` table — the
    state a data-only rebuild leaves; False when it finds one; None when the
    cache cannot be probed (absent, held by a writer, unreadable). None is
    NOT a verdict: the caller then decides on its own step record."""
    try:
        import duckdb

        from helpers.core.duckdb_shared import memory_cap_config

        with contextlib.closing(
            duckdb.connect(
                str(path or PROJECT_ROOT / "memory" / "graph.duckdb"),
                read_only=True,
                **memory_cap_config(),
            )
        ) as con:
            row = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_name LIKE 'v_centrality_%'"
            ).fetchone()
            n = row[0] if row else 0
    except Exception:  # noqa: BLE001  # a held or absent cache answers nothing
        return None
    return n == 0


def _failed_advisory_step(label: str, result: _StepResult, logger: logging.Logger) -> bool:
    """True for a failed advisory step — warn and let the chain continue.

    Losing a fresh convo index is recoverable (rebuild from the corpus);
    losing the backup is not, so only advisory steps tolerate failure.
    """
    if result.rc == 0 or label not in _ADVISORY_STEPS:
        return False
    logger.warning("advisory step failed, continuing: %s (rc=%d)", label, result.rc)
    return True


# Dead-block tripwire for the convo store (proposal
# convo_search_drop_hnsw_numpy_copy_compact S3). The incremental rebuild's
# in-place DELETE+reinsert used to strand dead blocks DuckDB never returned
# (measured: one incremental pass re-bloated the store by ~650 MB). With
# the HNSW index retired that churn is block-NEUTRAL (2026-11-09 probes:
# delete+reinsert waves, native-FTS recreate, mass UPDATE and mass DELETE
# all left the file flat at 2.1% dead), so this is now a REGRESSION
# tripwire rather than a routine compactor: it fires if a future write
# path or re-added ANN index starts stranding blocks again.
#
# The action is ``--compact`` APPENDED, never a replacement: --incremental
# must still run to refresh the corpus (a COPY compaction carries rows
# that are already stale). One cycle then does incremental-then-compact.
# Read-only probe, advisory degrade — a failed probe keeps the cheap path.
CONVO_DB = PROJECT_ROOT / "memory" / "convo_search.duckdb"


def _maybe_compact_convo(
    steps: list[tuple[str, list[str]]], logger: logging.Logger
) -> list[tuple[str, list[str]]]:
    """Append ``--compact`` to the convo-rebuild step when dead blocks justify it.

    Per-run, store-state-driven decision living in the orchestrator — the
    same idiom as ``_served_file_lane_skip``. The label, tuple shape,
    cmd[0] and cmd[1] stay untouched (tests/test_maint.py pins them); only
    a flag is appended. Probe failure degrades to no-compact with a warning.
    """
    try:
        from helpers.maintenance.duckdb_block_anatomy import (
            above_swap_trigger,
            anatomy,
            summarize,
        )

        a = anatomy(CONVO_DB)
        if not above_swap_trigger(a):
            return steps
        for i, (label, cmd) in enumerate(steps):
            if label.split(" (")[0] != "convo-rebuild":
                continue
            cmd = list(cmd)
            if "--compact" in cmd:
                return steps
            cmd.append("--compact")
            steps[i] = (label, cmd)
            logger.warning(
                "convo-rebuild will --compact after its incremental pass this cycle: "
                "dead blocks %s ≥ trigger (max(2 GB, 60%% of file)) — proposal "
                "convo_search_drop_hnsw_numpy_copy_compact S3",
                summarize(a),
            )
            break
    except Exception as exc:  # advisory degrade — never break the chain
        logger.warning(
            "convo compact-tripwire probe failed (%s); keeping --incremental",
            type(exc).__name__,
        )
    return steps


# (label, command). Each step is a list suitable for subprocess.run.
# Commands use repo-root-relative paths so the cwd is explicit.
#
# PRE_FULL (--full only, BEFORE db_maint's recovery backup): pure index
# rebuilds + the provenance convergers whose output should land INSIDE
# the backup. A corrupt run here is fixed by rerunning the step, so
# nothing is lost by keeping it outside the backup's protection.
# sync-tags additionally E5a-UPDATEs entities.sector_classification —
# running it before graph-rebuild keeps the DuckDB cache consistent (it
# used to run AFTER graph-rebuild and relied on lazy re-materialisation).
# okf-backfill converges MACHINE-OWNED frontmatter provenance keys
# (sources[]/stale_after) from note bodies — the one sanctioned note
# mutation inside maint-full (housekeeping otherwise never mutates
# notes: bodies, rosters and chatter blocks stay untouchable; without
# this converger, every hand-written Stage-5 edition block rots its
# citations until someone remembers the manual backfill). derive-cited-in
# writes entities + graph_edges but is a deterministic projection of the
# (now-converged) sources[] frontmatter (no-op between ingests), so it
# earns the same slot — it precedes graph-rebuild, which is the paired
# DuckDB rebuild the placement rule demands. Plain `make maint` never
# runs these: post-ingest re-derivations, guaranteed no-ops between
# ingests.
PRE_FULL_STEPS: list[tuple[str, list[str]]] = [
    (
        "sync-tags (rebuild entity_tags from note YAML)",
        [sys.executable, "helpers/core/sync_tags.py", "--corpus", "--apply"],
    ),
    (
        "okf-backfill (converge machine-owned sources[] provenance from note bodies)",
        [sys.executable, "helpers/misc/backfill_okf_provenance.py", "--apply"],
    ),
    (
        "row-provenance (converge agent_id/source_tier from source_ref prefixes)",
        [sys.executable, "helpers/misc/backfill_row_provenance.py", "--apply"],
    ),
    (
        "seed-concepts (converge SKOS schemes/concepts/mappings from tags+taxonomy)",
        [sys.executable, "helpers/misc/seed_concepts.py", "--apply"],
    ),
    (
        "identifiers (ensure entity_identifiers registry + converge CIN facets)",
        [sys.executable, "helpers/misc/backfill_identifiers.py", "--apply"],
    ),
    (
        "seed-nic2008 (converge nic2008 vocabulary table + concept scheme from seed JSON)",
        [sys.executable, "helpers/misc/seed_nic2008.py", "converge", "--apply"],
    ),
    (
        "rebuild-note-search (rebuild FTS over findata markdowns)",
        [sys.executable, "helpers/maintenance/rebuild_note_search.py"],
    ),
    (
        "derive-cited-in (project OKF sources[] into edition entities + cited_in edges)",
        [sys.executable, "helpers/graph/derive_cited_in.py", "--corpus", "--apply"],
    ),
]

# Steps whose failure is a WARNING, not an abort. The chain stops on the
# first failure so later steps never run against a broken predecessor — but
# these two read LIVE external stores (the harness dbs, and a DuckDB that a
# running rebuild may hold), so a transient lock must not cost you the
# backup. Label-keyed on purpose: the step tuples stay (label, cmd) so the
# ordering assertions in tests/test_maint.py keep their shape.
_ADVISORY_STEPS: frozenset[str] = frozenset(
    {
        "convo-fresh (harvest harness sessions into the parquet corpus)",
        "convo-rebuild (incremental pointer/FTS refresh; exact-KNN, no ANN index)",
    }
)


TIER1_STEPS: list[tuple[str, list[str]]] = [
    # Conversation corpus + pointer index refresh, BEFORE db_maint so the
    # recovery copy captures a freshly-harvested index rather than one that
    # trails the live opencode session (the sources are LIVE stores, so this
    # is a no-op only in the pathological case). Both steps are ADVISORY
    # (see _ADVISORY_STEPS): a locked harness db or a live rebuild must not
    # block the backup — the corpus is the source of truth and the index is
    # rebuildable from it, whereas the backup is the thing you cannot
    # recreate after the fact. Costs ~15 s (harvest 12 s + incremental
    # re-index of the active session).
    (
        "convo-fresh (harvest harness sessions into the parquet corpus)",
        [sys.executable, "helpers/maintenance/harvest_conversations.py"],
    ),
    (
        "convo-rebuild (incremental pointer/FTS refresh; exact-KNN, no ANN index)",
        [
            sys.executable,
            "helpers/maintenance/rebuild_convo_search.py",
            "--incremental",
        ],
    ),
    (
        "db_maint (VACUUM/ANALYZE/REINDEX/integrity)",
        [sys.executable, "helpers/maintenance/db_maint.py"],
    ),
    # rederive-hyper (star_hyperedge_consumer_wiring S2, 2026-11-08):
    # re-derive the standing hyperedge families BEFORE the snapshot (the
    # first placement put this SQLite writer after `snapshot` and the qa
    # snapshot_check leg rightly failed on the drift) and BEFORE
    # graph-rebuild, so the cache's h_edge mirror picks the fresh shapes
    # up in the SAME maint run. The three families are fully derived —
    # the threshold families ride delete-then-insert, so the step is
    # idempotent. Named rederive-* to stay clear of `make recompute-hyper`
    # (the HGX metrics lane over the DEFAULT families — a different op).
    (
        "rederive-hyper (re-derive standing hyperedge families)",
        [
            sys.executable,
            "helpers/graph/derive_hyperedges.py",
            "--apply",
            "--families",
            "index,subsidiary,supply",
        ],
    ),
    (
        "snapshot (refresh versioned snapshots)",
        [sys.executable, "helpers/maintenance/snapshot_db.py"],
    ),
    (
        "graph-rebuild (refresh DuckDB cache)",
        [sys.executable, "helpers/graph/query.py", "rebuild"],
    ),
    (
        "stamp-centrality (re-stamp v_centrality_* tables)",
        [sys.executable, "helpers/graph/query.py", "stamp-centrality"],
    ),
    # CSR substrate refresh: the manifest carries the source generation, so
    # any DB write orphans it (advisory's csr-fresh-check fails). Reads
    # memory/research.db only — independent of the DuckDB cache — but sits
    # after the graph steps to group derived-state rebuilds. Wired 2026-10-21
    # after the arc found the manifest 4 generations stale mid-gate.
    (
        "csr-rebuild (refresh CSR substrate)",
        [
            sys.executable,
            "helpers/graph/csr.py",
            "--db",
            "memory/research.duckdb",
            "--out",
            "memory/csr",
        ],
    ),
    # graph-rebuild refreshes memory/graph.duckdb AFTER step 2 exported the
    # duckdb parquet mirror — without this tail step the mirror runs one
    # rebuild stale and snapshot_db.py --check fails after any graph
    # mutation (2026-09-19, ind_coding close-out). The .zst backups keep
    # their documented step-2 position (restore-point semantics).
    (
        "snapshot duckdb parquet mirror (post-rebuild)",
        [sys.executable, "helpers/maintenance/snapshot_db.py", "--parquet-duckdb-only"],
    ),
    # The .zst BACKUP has the same one-rebuild-stale defect as the parquet
    # mirror above: step 2 captures db-backup/graph.snapshot.duckdb.zst
    # BEFORE graph-rebuild rewrites the cache, so every plain-mode maint
    # left the restore copy trailing the live store and the qa
    # snapshot_check leg red ("DuckDB generation: snapshot=... source=...
    # -> MISMATCH (stale snapshot)", recurring since 2026-10-31). Re-capture
    # ONLY the local DuckDB .zst here, after the rebuild + stamp, so the
    # recovery copy matches the store. The SQLite .zst keeps its step-2
    # position (its restore-point semantics are deliberate) — this step
    # never touches it.
    (
        "snapshot duckdb .zst backup (post-rebuild)",
        [sys.executable, "helpers/maintenance/snapshot_db.py", "--duckdb-snapshot-only"],
    ),
]

TIER2_STEPS: list[tuple[str, list[str]]] = [
    # sync-sector-links CHECKS only (2026-08-19): the write mutates sector
    # notes, so it is an explicit `make sync-sector-links` — housekeeping
    # never mutates notes. The check gates: stale sector indexes abort
    # maint-full with the exact remediation in the step's own output.
    (
        "sync-sector-links --check (gate: sector-note company indexes fresh)",
        [sys.executable, "helpers/maintenance/sync_sector_wikilinks.py", "--check"],
    ),
    # Same doctrine for the hierarchy notes: taxonomy + Child Sectors (auto)
    # regions + sector up-links are CHECKED here; the write (which also
    # writes entities/belongs_to edges) is the explicit --apply run.
    (
        "sector-hierarchy --check (gate: taxonomy + super-sector notes fresh)",
        [sys.executable, "helpers/maintenance/build_sector_hierarchy.py", "--check"],
    ),
    # company_embeddings refresh (2026-08-21, company_embeddings_maint
    # proposal): cached populate + GC of deleted companies — both this and
    # rebuild-note-search refresh derived indexes over note text, and notes
    # are not rewritten later in the stack. Best-effort by
    # contract: --maint exits 0 with a WARNING when the local embedder is
    # unavailable or the table isn't bge-populated — maint never
    # auto-upgrades company embeddings (the upgrade is the user-held apply,
    # doc/procedures/embeddings.md). Warm no-change cycles cost reads +
    # hashes only (Q3 sidecar cache). v_embeddings.parquet drift after a
    # run that changed vectors is handled by the existing snapshot regen
    # flow (step 10 re-snapshots; DuckDB materialises on connect()).
    #
    # CORRECTION 2026-10-16 — this step DID need a paired graph rebuild, and
    # the old comment said the opposite ("SQLite-only … no entities/
    # graph_edges writes -> no paired graph rebuild"), which is what let the
    # ordering bug survive. The reasoning was per-table; the staleness signal
    # is not. company_embeddings is invisible to the entities/graph_edges
    # generation triggers (helpers/core/db.py:428-436), so this writer bumps
    # db_meta.generation BY HAND (helpers/graph/embeddings.py:395) whenever a
    # row changed or GC removed rows — and _build_meta carries an
    # fp:embeddings fingerprint, so the DuckDB projection really did change.
    # Because that bump lands AFTER TIER1's graph-rebuild, recompute-graph's
    # read_only open raised GraphCacheStaleError. The paired
    # graph-rebuild + stamp-centrality now sit immediately before
    # recompute-graph below; keep them adjacent to their first consumer.
    (
        "company-embeddings --maint (cached refresh of company_embeddings)",
        [sys.executable, "helpers/graph/embeddings.py", "--maint"],
    ),
    # rebuild-doc-search (2026-08-23, doc_search_embeddings proposal):
    # refresh the FTS5 + embeddings index over the repo's own doc/ corpus
    # (section-level chunks; the agent-queryable knowledge index). Sidecar-
    # only (memory/doc_search.db — gitignored, never snapshotted, and
    # deliberately NOT in research.db so doc/local/ privacy is structural,
    # never manifest-dependent). Writes no research.db tables, no
    # entities/graph_edges, no notes — maint-full-eligible per the placement
    # invariant. Pseudo-embedding fallback keeps this green on machines
    # without the model; warm cycles are reads + hashes (the shared
    # embed-cache discipline).
    (
        "rebuild-doc-search (refresh doc/ FTS+embeddings sidecar index)",
        [sys.executable, "helpers/maintenance/rebuild_doc_search.py"],
    ),
    # Paired graph rebuild before the cache's first analytics consumer.
    # company-embeddings --maint (above) bumps db_meta.generation BY HAND
    # (helpers/graph/embeddings.py:395 — company_embeddings is invisible to
    # the entities/graph_edges generation triggers, and _build_meta carries
    # an fp:embeddings fingerprint, so the projection really did change).
    # That bump lands AFTER this pass's step-12 graph-rebuild, so
    # recompute-graph's read_only=True open hit a stale cache and raised
    # GraphCacheStaleError (helpers/graph/query.py:514) — 2026-10-16.
    # The bump is correct; only the ORDER was wrong. Re-stamping here costs
    # the ~2s the embeddings docstring already budgets, and keeps the
    # documented step-2 restore-point position (snapshot -> graph-rebuild ->
    # parquet mirror) intact — relocating step 12 into TIER2 would make that
    # parquet mirror snapshot a pre-embeddings cache.
    # NOT `rebuild=True` at the consumer: GraphCacheStaleError is a
    # deliberate contract (query.py:453-462) — a read-only open must not
    # silently rebuild, that serialised every RO caller behind a full build
    # on the build.lock (graph_rebuild_fast_path S2). algorithms.py also
    # backs standalone `make recompute-graph`, which should keep failing
    # loudly with the named remedy. Same paired-rebuild idiom as
    # graph-rebuild-h below (D4), for the same reason.
    # listing layers (ticker/exchange normalisation S2/S6, 2026-12-04): both
    # producers were manual-only, so every stub-seeding refresh widened the
    # home_country / listed_in gap and left listed_on_index on a stale
    # vintage. They read entities.ticker / the constituents sidecar only, so
    # they run BEFORE the graph cache rebuild that projects their edges.
    (
        "derive-countries (home_country + listed_in edges from exchange tickers)",
        [sys.executable, "helpers/graph/derive_countries.py", "--apply"],
    ),
    (
        "derive-indices (index entities + listed_on_index edges from the sidecar)",
        [sys.executable, "helpers/graph/derive_indices.py", "--apply"],
    ),
    (
        "graph-rebuild (re-stamp after company_embeddings bump)",
        [sys.executable, "helpers/graph/query.py", "rebuild"],
    ),
    # Its mandatory partner: query.py rebuild DROPS v_centrality_* and does
    # not re-stamp them ("destructive op: ... v_centrality_* dropped, not
    # re-stamped"). algorithms.py only READS those tables
    # (_cached_central_scores) and never creates them, so without this the
    # recipe would leave the centrality cache empty and every metric would
    # recompute from cold on the next consumer. Same rebuild->stamp pairing
    # as TIER1 steps graph-rebuild/stamp-centrality (:291/:293).
    (
        "stamp-centrality (re-stamp v_centrality_* after the rebuild)",
        [sys.executable, "helpers/graph/query.py", "stamp-centrality"],
    ),
    (
        "recompute-graph (refresh analytics in graph_analytics)",
        [sys.executable, "helpers/graph/algorithms.py", "--all", "--apply"],
    ),
    # D7 — refresh the events timeline (acquisition/jv/guidance/management_
    # change) from the newly-synced notes. SQLite-only (no graph-rebuild
    # needed), so it sits before the final re-snapshot so the snapshot
    # captures the new event rows. derive-themes is deliberately NOT here:
    # it writes theme entities + edges that the DuckDB cache must rebuild to
    # pick up, so it stays a separate `make derive-themes` + `make graph-
    # rebuild` pair (run that after a corpus-wide theme pass, not per-ingest).
    #
    # derive-insights runs --no-notes here: it scans newsletter sources and
    # writes ONLY the quotes/company_metrics tables (SQLite-only, no note
    # mutation). derive-events reads NOTE prose (## The Chatter / analyst
    # bullets) rendered by the last STANDALONE apply
    # (`derive_insights.py findata --apply [--stale-only]`; `make
    # derive-insights` is only the dry-run preview), not
    # this step's DB rows — so freshly-captured chatter enters the events
    # timeline one apply cycle later. Keeping note-rendering
    # out of maint-full means a housekeeping run can never mutate notes (the
    # maint-full placement invariant); order retained for stability.
    (
        "derive-insights (capture concall quotes + magnitudes into DB; --no-notes)",
        [
            sys.executable,
            "helpers/graph/derive_insights.py",
            "findata",
            "--corpus",
            "--apply",
            "--no-notes",
        ],
    ),
    (
        "sync-coverage-tags (converge edition company tags from quote coverage)",
        [sys.executable, "helpers/maintenance/sync_coverage_tags.py", "--apply"],
    ),
    (
        "sync-tags (rebuild entity_tags + note_tags after coverage convergence)",
        [sys.executable, "helpers/core/sync_tags.py", "--corpus", "--apply"],
    ),
    (
        "fold-identifiers (fold exchange ISIN/CIK into entity_identifiers)",
        [sys.executable, "helpers/maintenance/fold_identifiers.py", "--apply"],
    ),
    (
        "derive-events (refresh events timeline from note prose + edges)",
        [sys.executable, "helpers/graph/derive_events.py", "--corpus", "--apply"],
    ),
    # hypergraph incidence backfill (hypergraph_incidence_hyx, 2026-09-13):
    # regroups the membership dyads (exposed_to/home_country/same_group —
    # sector is CANONICAL since the part_of/has_company retirement,
    # 2026-10-19, and is not derived; edition joined them via the S5
    # co_mentioned_in retirement — the family unions the
    # co_mention_editions staging table + quotes, not dyads) into
    # hyper_edges/hyper_incidences AFTER every upstream edge producer has run.
    # Idempotent (UNIQUE keys) — a warm no-change cycle
    # inserts 0 rows. SQLite-only write — but since D4 (hgx_first_scaling,
    # 2026-09-16) the DuckDB cache MATERIALIZES the star store (h_edge/
    # h_incidence), so the paired graph-rebuild-h step right below refreshes
    # it inside the run; the tail snapshot then exports the h_* parquet.
    (
        "derive-hyperedges (regroup membership dyads into hyper_edges; --roles = S4 facets)",
        [sys.executable, "helpers/graph/derive_hyperedges.py", "--apply", "--roles"],
    ),
    (
        "graph-rebuild-h (refresh DuckDB cache h_edge/h_incidence — D4)",
        [sys.executable, "helpers/graph/query.py", "rebuild"],
    ),
    # HGX compute lanes (hyper_lane_wiring, 2026-09-15): consume the
    # incidence store the previous step just refreshed, write graph_analytics
    # via the algorithms.write_analytics upsert (seeded fits → warm cycles
    # converge byte-stable values, zero snapshot churn), and land BEFORE the
    # tail snapshot so the metrics are captured. Never-blocking on a
    # degenerate store (W1 skip) — genuine compute errors still fail loudly.
    (
        "hyper-communities (hy-MMSBM overlapping communities → graph_analytics)",
        [sys.executable, "helpers/graph/hyper_communities.py", "--apply"],
    ),
    (
        "hyper-centralities (ho/s lanes → graph_analytics)",
        [sys.executable, "helpers/graph/hyper_centralities.py", "--apply"],
    ),
    # hyper_core_periphery_port S2 (2026-12-03): repo-native core-periphery
    # MLE (≈21 s at the lane default n_iter=1000 on the live store, vs ≈465 s
    # extrapolated for the upstream fit it replaced). Seeded fit → warm
    # cycles converge byte-stable values; same never-block precheck.
    (
        "hyper-core-periphery (core-periphery MLE → graph_analytics)",
        [sys.executable, "helpers/graph/hyper_core_periphery.py", "--apply"],
    ),
    # Full-corpus validation backstop (dirty_gated_corpus_validation §5,
    # default-flipped 2026-09-21): the qa gate is dirty-gated by default,
    # so a break in a clean file would otherwise surface nowhere
    # automatically. --full opts out of gating; placed before the tail
    # snapshot so a failing corpus aborts before it gets snapshotted.
    (
        "static-checks --full (full-corpus validation backstop)",
        [sys.executable, "helpers/validators/static_checks.py", "--full"],
    ),
    # Advisory full-report twin (fastjsonschema_split_track): the backstop
    # above runs the fast engine (fail-fast — same file set flagged, but
    # first error only). This step re-runs the schema sweep with the
    # strict engine and prints ALL violations as warnings, exit 0 always:
    # full detail surfaces every ingest without blocking it.
    (
        "frontmatter full-report (jsonschema advisory, never blocks)",
        [sys.executable, "helpers/validators/frontmatter_schema.py", "--report"],
    ),
    (
        "snapshot (re-snapshot to include recomputed analytics + events)",
        [sys.executable, "helpers/maintenance/snapshot_db.py"],
    ),
    # CSR refresh rides the very tail: the manifest carries the source
    # generation, and the re-snapshot above bumps it — a mid-run CSR build
    # (TIER1's csr-rebuild is FULL_SKIPped) would end the run stale again.
    # Wired 2026-10-21 with the TIER1 step (gate-arc expansion).
    (
        "csr-rebuild (refresh CSR substrate after the tail snapshot)",
        [
            sys.executable,
            "helpers/graph/csr.py",
            "--db",
            "memory/research.duckdb",
            "--out",
            "memory/csr",
        ],
    ),
]
# NOTE: sync-sector-links used to WRITE here (regenerating the auto company
# index in sector notes). Since 2026-08-19 maint-full only CHECKS it; the
# write is the explicit `make sync-sector-links` (it mutates notes, and a
# housekeeping run must never mutate notes — same rule that keeps
# derive-insights note-rendering out of TIER2).

# TIER1 step labels dropped from the --full composition: their artifacts
# are unconditionally overwritten by the TIER2 tail snapshot, so running
# them mid-run is ~19 s of wasted work (maint_full_single_snapshot.md).
# Plain `make maint` keeps every TIER1 step (always-safe semantics).
TIER1_FULL_SKIP: frozenset[str] = frozenset(
    {
        "snapshot (refresh versioned snapshots)",
        # 3b joins the elision in --full: the TIER2 tail re-snapshots
        # (step 10) AFTER its own graph rebuilds, so a mid-run mirror
        # export would be unconditionally overwritten anyway.
        "snapshot duckdb parquet mirror (post-rebuild)",
        # The post-rebuild .zst re-capture joins for the same reason: the
        # TIER2 tail snapshot is a full create (binary + parquet) that
        # lands after the TIER2 rebuilds, so a mid-run capture is
        # unconditionally overwritten — same class as the mirror above.
        "snapshot duckdb .zst backup (post-rebuild)",
        # rederive-hyper joins too (star_hyperedge_consumer_wiring S2):
        # the TIER2 lane runs the FULL derive_hyperedges --apply (all
        # families) before its own graph rebuild + tail snapshot — a
        # filtered mid-run re-derivation is seconds of work the tail
        # supersedes.
        "rederive-hyper (re-derive standing hyperedge families)",
        # stamp-centrality joins too (centrality_rebuild_contract): the
        # TIER2 graph rebuilds are data-only and DROP v_centrality_* —
        # a mid-run stamp would be seconds of work the tail erases
        # (post-diet cost: ~3 s measured 2026-09-26; the ~6 min figure
        # predates the scipy_routing_dispatch lane skips). The stamp
        # re-warms on the next plain maint / stamp-centrality run — or on
        # THIS run's exit path when the tail rebuild dropped it
        # (_EXIT_STAMP_LABEL).
        "stamp-centrality (re-stamp v_centrality_* tables)",
        # csr-rebuild joins too: the TIER2 tail re-snapshots (bumping the
        # source generation the CSR manifest records) and then rebuilds the
        # substrate itself as the new final step — a mid-run build would be
        # overwritten stale by definition.
        "csr-rebuild (refresh CSR substrate)",
    }
)


@dataclass
class _StepResult:
    label: str
    rc: int
    seconds: float
    tail: list[str] = field(default_factory=list)
    # Non-None on an rc==0 result that did NOT actually run its command
    # (the served-store file-lane skip). The table and summary must
    # distinguish these from a real OK — a 0.00 s "✓ OK" for a step that
    # never executed masked 30 of 51 real maint runs (pending.md
    # skip-masking ticket, 2026-11-20).
    skip_reason: str | None = None


def _run_step(label: str, cmd: list[str], dry_run: bool, logger: logging.Logger) -> _StepResult:
    """Run one maintenance step: stream its output live to the console
    while keeping a rolling tail for the run report. Returns the result
    (rc 0, no output for a skipped dry-run step)."""
    logger.info("=" * 60)
    logger.info(label)
    logger.info("$ %s", " ".join(cmd))
    if dry_run:
        logger.info("(dry-run; skipping)")
        return _StepResult(label, 0, 0.0)
    capture: deque[str] = deque(maxlen=_CAPTURE_LINES)
    log_path = (
        gate_retain.step_log_path(
            gate_retain.artifacts_root_for(REPORT_PATH), "maint", _RUN_ID, label
        )
        if _RUN_LOG_DIR is not None and _RUN_ID is not None
        else None
    )
    t0 = time.perf_counter()
    proc = subprocess.Popen(  # noqa: S603  # list-form call; shell=False (default); args are TIER*_STEPS constants
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None  # noqa: S101  # type narrowing only — stdout=PIPE guarantees a stream
    # Full stdout goes to the retained log; the console still streams live and
    # the deque still feeds the report's failed-step section.
    log_handle = (
        open(log_path, "w")  # noqa: SIM115  # one handle per step, closed below
        if log_path is not None
        else None
    )
    if log_handle is not None:
        log_handle.write(f"{label}: {' '.join(cmd)}\n")
    try:
        for raw in proc.stdout:
            sys.stdout.write(raw)
            sys.stdout.flush()
            capture.append(raw.rstrip("\n"))
            if log_handle is not None:
                log_handle.write(raw)
    finally:
        if log_handle is not None:
            log_handle.close()
    rc = proc.wait()
    if rc != 0:
        logger.error("step failed with exit %d: %s", rc, label)
    return _StepResult(label, rc, time.perf_counter() - t0, list(capture))


def _step_status(r: _StepResult) -> str:
    """`✓ OK` / `⊘ SKIP (reason)` / `✗ FAIL` / `✗ WARN (advisory, continued)`
    — one definition, so the console table and the markdown report can
    never disagree."""
    if r.rc == 0:
        if r.skip_reason is not None:
            return f"⊘ SKIP ({r.skip_reason})"
        return "✓ OK"
    if r.label in _ADVISORY_STEPS:
        return "✗ WARN (advisory, continued)"
    return "✗ FAIL"


def _verdict(results: list[_StepResult]) -> str:
    """PASS / PASS-with-advisory-warnings / FAIL — an advisory step that
    failed did not stop the chain, so it must not read as an abort."""
    if all(r.rc == 0 for r in results):
        return "PASS"
    if any(r.rc != 0 and r.label not in _ADVISORY_STEPS for r in results):
        return "FAIL (aborted)"
    return "PASS (with advisory warnings)"


def _table_lines(results: list[_StepResult]) -> list[str]:
    """Perf-style summary table (console + report). Labels longer than
    the 56-char column widen the whole table instead of overflowing it
    and shifting the Time/Status columns (the long --check gate labels
    used to garble the report)."""
    width = max(56, max((len(r.label) for r in results), default=0))
    lines = ["", "Step" + " " * (width - 2) + "Time (s)   Status", "-" * (width + 32)]
    for r in results:
        flag, _, status = _step_status(r).partition(" ")
        lines.append(f"  {r.label:.<{width}s} {r.seconds:8.2f}   {flag} {status}")
    lines.append("-" * (width + 44))
    ok = sum(1 for r in results if r.rc == 0 and r.skip_reason is None)
    skipped = [r for r in results if r.skip_reason is not None]
    if all(r.rc == 0 for r in results):
        verdict = "PASS"
    elif any(r.rc != 0 and r.label not in _ADVISORY_STEPS for r in results):
        verdict = "FAIL (aborted)"
    else:
        verdict = "PASS (with advisory warnings)"
    count = f"  {ok}/{len(results)} steps ok"
    if skipped:
        # A skip is not an OK: the summary must never read "10/10 steps ok"
        # when the graph steps no-op'd under the served store (the
        # skip-masking defect — a green line that hid an unstamped cache).
        reasons = sorted({r.skip_reason for r in skipped if r.skip_reason})
        count += f" · {len(skipped)} skipped ({', '.join(reasons)})"
    lines.append(f"{count}  ·  maint {verdict}")
    return lines


def _write_report(
    results: list[_StepResult],
    full: bool,
    *,
    started: str | None = None,
    elapsed: float | None = None,
    artifact_dir: str | None = None,
) -> None:
    """Append one markdown run record: `# make <mode>` header +
    `| step | time | status |` table, then a `## <step> (FAILED)` section
    per failed step (outputs/qa_report.md philosophy — successes stay lean,
    failures keep their evidence)."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    started_str = f"  ·  **Started:** {started}  ·  **Elapsed:** {elapsed:.1f}s" if started else ""
    mode = "maint-full" if full else "maint"
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    artifacts_str = f"  ·  **Artifacts:** {artifact_dir}" if artifact_dir else ""
    exit_code = 0 if all(r.rc == 0 or r.label in _ADVISORY_STEPS for r in results) else 1
    with open(REPORT_PATH, "a") as f:
        f.write(f"# make {mode} — maint report\n\n")
        f.write(
            f"**Generated:** {ts}{started_str}  ·  **Python:** {sys.version.split()[0]}"
            f"{artifacts_str}\n"
        )
        # gate_query reads **Exit:** from the block's first lines, before the
        # step table — the verdict lives in the table footer, too far down.
        f.write(f"**Exit:** {exit_code}\n\n")
        f.write("| Step | Time (s) | Status |\n")
        f.write("|---|---|---|\n")
        for r in results:
            f.write(f"| {r.label} | {r.seconds:.2f} | {_step_status(r)} |\n")
        ok = sum(1 for r in results if r.rc == 0 and r.skip_reason is None)
        skipped = [r for r in results if r.skip_reason is not None]
        verdict = _verdict(results)
        count = f"{ok}/{len(results)} steps ok"
        if skipped:
            reasons = sorted({r.skip_reason for r in skipped if r.skip_reason})
            count += f" · {len(skipped)} skipped ({', '.join(reasons)})"
        f.write(f"| **{count}** | | **maint {verdict}** |\n\n")
        for r in results:
            if r.rc == 0:
                continue
            tail_header = "ADVISORY (chain continued)" if r.label in _ADVISORY_STEPS else "FAILED"
            f.write(f"## {r.label} ({tail_header})\n\n")
            f.write("\n".join(r.tail[-_TAIL_LINES:]) + "\n\n")


def _prewarm_corpus(args, logger) -> None:
    """S1b: pre-warm the Corpus cache once (0.02s vs 0.37s walk)."""
    if not (args.full and _HAS_CORPUS and Corpus is not None):
        return
    try:
        assert Corpus is not None  # noqa: S101  # ty narrow
        # workers=1 is faster for 1243 small files on this box (see perf_skills §15)
        Corpus.load("findata", workers=1, use_cache=True)
    except Exception as e:
        logger.debug("corpus pre-warm failed: %s", e)


def _select_steps(args) -> list:
    """Steps for this run: PRE_FULL + TIER1 (minus skips) + TIER2, or TIER1."""
    if args.full:
        return (
            list(PRE_FULL_STEPS)
            + [s for s in TIER1_STEPS if s[0] not in TIER1_FULL_SKIP]
            + list(TIER2_STEPS)
        )
    return list(TIER1_STEPS)


def _retain_run_artifacts() -> str | None:
    """Prune older maint run dirs and return this run's relative artifact
    path for the report's `**Artifacts:**` line (None when retention is off)."""
    if _RUN_LOG_DIR is None:
        return None
    root = gate_retain.artifacts_root_for(REPORT_PATH)
    gate_retain.prune_old_runs(root, "maint", _ARTIFACT_KEEP_RUNS)
    return gate_retain.artifact_meta_value(REPORT_PATH.parent, _RUN_LOG_DIR)


def main(argv: list[str] | None = None) -> int:  # noqa: C901  # maintenance command dispatcher (one branch per subcommand)
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--full",
        action="store_true",
        help="also run PRE_FULL index refresh (sync-tags, note-search) + "
        "TIER2 re-derivations (sector gates, embeddings, doc-search, "
        "analytics, insights, events) + re-snapshot (post-ingest cleanup)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="show the plan, do nothing",
    )
    p.add_argument("--log", default="INFO", help="Logging level.")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log.upper(), logging.INFO),
        format=LOG_FORMAT,
    )
    logger = logging.getLogger("maint")
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.perf_counter()

    # Retention is set up BEFORE the plan runs so a step that crashes the
    # chain still leaves its completed predecessors' logs behind.
    global _RUN_LOG_DIR, _RUN_ID
    if not args.dry_run:
        _RUN_ID = gate_retain.run_id_now()
        _RUN_LOG_DIR = gate_retain.run_dir(
            gate_retain.artifacts_root_for(REPORT_PATH), "maint", _RUN_ID
        )
    else:
        # A dry run has no run id — reset any stale globals from an earlier
        # main() in the same process, or retained-log writers (e.g.
        # _served_file_lane_skip's skip log) fire on the previous run's id
        # and create .artifacts during a dry run (qa 4141 regression).
        _RUN_ID = None
        _RUN_LOG_DIR = None

    _prewarm_corpus(args, logger)
    steps = _select_steps(args)
    steps = _maybe_compact_convo(steps, logger)

    logger.info(
        "Maintenance plan (%d steps%s):",
        len(steps),
        " --full" if args.full else "",
    )
    for i, (label, _) in enumerate(steps, 1):
        logger.info("  %d. %s", i, label)

    failures = 0
    results: list[_StepResult] = []
    stamp_pending = False  # a data-only rebuild ran; no re-stamp since
    stamp_failed = False  # the recipe's own stamp step failed: do not retry it
    for label, cmd in steps:
        skipped = _served_file_lane_skip(label, logger)
        if skipped is not None:
            results.append(skipped)
            continue
        skipped = _served_wire_unsafe_skip(label, logger)
        if skipped is not None:
            results.append(skipped)
            continue
        result = _run_step(label, cmd, args.dry_run, logger)
        results.append(result)
        if result.rc == 0:
            if _opens_stamp_window(label):
                stamp_pending = True
            elif _closes_stamp_window(label):
                stamp_pending = False
        elif _closes_stamp_window(label):
            stamp_failed = True
        if _failed_advisory_step(label, result, logger):
            continue
        if result.rc != 0:
            failures += 1
            # Stop on first failure — later steps may depend on earlier
            # ones (e.g. snapshot must reflect a vacuumed DB; graph-rebuild
            # must match the snapshot).
            logger.error("aborting — step failed: %s", label)
            break

    if stamp_pending and not stamp_failed and not args.dry_run:
        # The chain ended with a rebuild no stamp followed. The probe can
        # only VETO — skip when it positively finds the stamps (a hyper-only
        # patch keeps them); a cache it cannot read leaves the step record
        # to decide, so no exit leaves a centrality-less cache behind.
        skipped = _served_file_lane_skip(_EXIT_STAMP_LABEL, logger)
        if skipped is not None:
            results.append(skipped)
        elif _centrality_stamps_missing() is False:
            logger.info("centrality stamps survived the last rebuild — no exit re-stamp")
        else:
            logger.info("the last rebuild dropped the centrality stamps — re-stamping on exit")
            result = _run_step(_EXIT_STAMP_LABEL, _stamp_cmd(), False, logger)
            results.append(result)
            if result.rc != 0:
                failures += 1
                logger.error("exit re-stamp failed — run `make stamp-centrality`")

    if not args.dry_run:
        print("\n".join(_table_lines(results)))
        _write_report(
            results,
            args.full,
            started=started,
            elapsed=time.perf_counter() - t0,
            artifact_dir=_retain_run_artifacts(),
        )
        print(f"appended to {REPORT_PATH.name}")

    if failures:
        logger.error("✗ maintenance failed (%d step(s) failed)", failures)
        return 1
    logger.info("✓ maintenance complete (%d steps)", len(steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
