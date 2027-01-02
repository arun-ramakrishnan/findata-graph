#!/usr/bin/env python3
"""
Database Integrity Checking for Knowledge Graph Verification System

This script implements the first requirement: Database Integrity Checking
- Query all entities and identify those with missing or invalid file paths
- Validate file paths against actual filesystem existence
- Generate comprehensive reports on data integrity status
- Support both companies and sectors entity types
"""

import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

# Repo root: helpers/misc/database_integrity_check.py -> parents[2]
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _sibling_worktree_roots(base_path: Path) -> list[Path]:
    """Sibling git-worktree/checkout roots of `base_path`, excluding it."""
    try:
        import subprocess

        out = subprocess.run(  # noqa: S603  # literal git argv; base_path is this repo's worktree
            ["git", "-C", str(base_path), "worktree", "list", "--porcelain"],  # noqa: S607  # literal 'git' resolved from PATH
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except Exception:  # noqa: BLE001
        return []
    roots: list[Path] = []
    this = base_path.resolve()
    for line in out.splitlines():
        if line.startswith("worktree "):
            p = Path(line.removeprefix("worktree ").strip())
            try:
                if p.resolve() != this:
                    roots.append(p)
            except OSError:
                continue
    return roots


# The event-type vocabulary (D7). Imported at module level so this file is
# self-contained when run as a subprocess (the static check requires any
# helpers.* import to be preceded by a sys.path bootstrap).
from helpers.validators.static_checks import CANONICAL_EVENT_TYPES  # noqa: E402
from helpers.core.frontmatter import extract_tags as _note_yaml_tags  # noqa: E402
from helpers.misc import gate_retain  # noqa: E402
from helpers.misc.swap_fk_integrity import dangling_predicate, edge_by_column  # noqa: E402

# Edge types whose rows are PROJECTED into the DuckDB cache from the
# canonical sector hyperedges instead of read from graph_edges
# (part_of/has_company retirement, 2026-10-19). Cache reconciliation
# compares e_belongs/e_has against the incidence store, not against a
# graph_edges count that is now structurally zero.
_PROJECTED_MEMBERSHIP_TYPES: tuple[str, ...] = ("part_of", "has_company")

# Canonical edge-type allowlist. Must match EDGE_REGISTRY keys in
# helpers/graph/query.py MINUS the projected pair above — the registry also
# carries projection entries, so the two are not equal any more (the
# ontology-doc roster gate compares against THIS tuple, which is the
# vocabulary of STORED types).
# The relations view (now unfiltered — see migrate_to_graph_edges.py
# RELATIONS_VIEW_DDL) exposes all edge types, so check_relations() validates
# graph_edges.edge_type against this set. Keep in sync if a new edge type is
# registered.
_KNOWN_EDGE_TYPES: tuple[str, ...] = (
    # part_of/has_company RETIRED 2026-10-19 (partof_hascompany_retirement):
    # the dyad pair moved to the canonical sector-hyperedge incidence store.
    # The DuckDB cache still projects e_belongs/e_has from it, so the pair
    # remains a valid cache label — but it is no longer a stored edge type.
    "competes_with",
    "jv_with",
    "same_group",
    "associate_of",
    "promoted_by",
    "controlled_by_kmp",
    "supplier_to",
    "customer_of",
    "acquired",
    "subsidiary_of",
    "co_mentioned_in",
    "belongs_to",  # Bundle M4: sector hierarchy (sector->super_sector, sub_sector->sector)
    "exposed_to",  # D4: cross-sector theme membership (company -> theme)
    "cited_in",  # okf_activation P: OKF provenance (company/sector -> edition)
    "semantic_peer",  # E3: embedding cosine neighbours (Relations 2.0)
    "invested_in",  # E5: institution -> company holders (Relations 2.0)
    "home_country",  # Country layer C1: company -> country (ticker-derived home market)
    "listed_in",  # Listing venue (C1 rework): company -> exchange (ticker-derived)
    "listed_on_index",  # Index-membership fill: company -> index (NSE constituent-derived)
    "rated_by",  # Country layer I2: company -> rating agency (company)
    "regulated_by",  # Country layer I2: company -> institution (RBI/SEBI)
    "approved_by",  # Country layer I2: company -> institution (RBI/SEBI)
    "penalized_by",  # Country layer I2: company -> institution (RBI/SEBI)
    "studies",  # literature trial lane: paper -> research_topic (paper_graph_trial)
)


# --------------------------------------------------------------------------- #
# Check registry — the single declaration of what the checker validates.      #
# Adding a check is now a one-line edit here (a new Check row), not four      #
# coordinated edits across check_integrity() + print_report() +               #
# write_report_file() + main().                                               #
#                                                                             #
#   name     : results-dict key (results[name] = method()'s return dict).     #
#   method   : name of the check_<x> method on DatabaseIntegrityChecker.      #
#   severity : 'error' (gate-failing — counted toward the exit code) or       #
#              'warning' (advisory — reported, never fails the gate).         #
#   label    : human-readable heading for the printed/written report.         #
#                                                                             #
# The file_path/entity validation (the original check, run inline in          #
# check_integrity over get_all_entities()) is NOT in the registry — it has    #
# bespoke aggregation logic (by_entity_type, validation_rate, etc.) that      #
# doesn't fit the uniform check_<x>()->dict shape. Everything else is.        #
# --------------------------------------------------------------------------- #
# Retained per-check logs are bounded like the gate runner's (.artifacts/ is
# gitignored); 40 runs is ~2 weeks of daily runs, enough to compare.
_ARTIFACT_KEEP_RUNS = 40
# The writers stamp each gate-failing section with "-> errors=N"; reading the
# counter back out keeps the sidecar and the rendered report from disagreeing.
_ERRORS_RE = re.compile(r"->\s*errors=(\d+)")
_NAME_OK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]*$")


def _dangling(table: str, column: str, alias: str) -> str:
    """SQL boolean for ``alias``: ``alias."column"`` references a missing parent.

    The edge comes from the FK manifest (``swap_fk_integrity.load_edges``),
    so this checker and the swap scanner can never disagree about what the
    research store's references are; an unregistered (table, column) raises.
    """
    return dangling_predicate(edge_by_column(table, column), alias)


@dataclass(frozen=True)
class Check:
    name: str
    method: str
    severity: str  # "error" | "warning"
    label: str


_CHECKS: tuple[Check, ...] = (
    Check("relations", "check_relations", "error", "Relations"),
    Check("entity_tags", "check_entity_tags", "error", "Entity Tags"),
    Check("note_tags", "check_note_tags", "error", "Note Tags (source trees)"),
    Check("events", "check_events", "error", "Events"),
    Check("hyperedge_types", "check_hyperedge_types", "error", "Hyperedge Types"),
    Check("quotes", "check_quotes", "error", "Quotes"),
    Check("company_metrics", "check_company_metrics", "error", "Company Metrics"),
    Check("orphan_companies", "check_orphan_companies", "error", "Orphan Companies"),
    Check("hierarchy", "check_hierarchy", "error", "Sector Hierarchy"),
    Check(
        "market_cap_conflicts",
        "check_market_cap_conflicts",
        "error",
        "Market Cap Tag Conflicts",
    ),
    Check(
        "cache_consistency",
        "check_cache_consistency",
        "error",
        "DuckDB Cache Consistency",
    ),
    Check("normalization", "check_normalization", "error", "Normalization"),
    Check(
        "duplicate_tickers",
        "check_duplicate_tickers",
        "error",
        "Semantic Uniqueness (duplicate tickers)",
    ),
    Check(
        "note_ticker_sync",
        "check_note_ticker_sync",
        "error",
        "Note Ticker Sync",
    ),
    Check(
        "fuzzy_duplicates",
        "check_fuzzy_duplicate_names",
        "warning",
        "Fuzzy Name Similarity",
    ),
    Check(
        "validity_window",
        "check_validity_window",
        "warning",
        "Edge Validity Window Coverage",
    ),
    Check(
        "provenance_coverage",
        "check_provenance_coverage",
        "warning",
        "Row Provenance Coverage",
    ),
    Check("concepts", "check_concepts", "warning", "SKOS Concepts"),
    Check(
        "derived_names",
        "check_derived_names",
        "error",
        "Derived Name Columns (FK-less)",
    ),
    Check(
        "orphan_incidences",
        "check_orphan_incidences",
        "error",
        "Orphan Hyperedge Incidences",
    ),
    Check("orphan_graph_edges", "check_orphan_graph_edges", "error", "Orphan Graph Edges"),
    Check(
        "orphan_event_participants",
        "check_orphan_event_participants",
        "error",
        "Orphan Event Participants",
    ),
    Check("orphan_ppr_results", "check_orphan_ppr_results", "error", "Orphan PPR Results"),
    Check(
        "orphan_spine_refs",
        "check_orphan_spine_refs",
        "error",
        "Orphan Spine References (FK-less)",
    ),
    Check(
        "dangling_agent_ids",
        "check_dangling_agent_ids",
        "warning",
        "Dangling agent_id Rows",
    ),
    Check(
        "graph_edges_unique",
        "check_graph_edges_unique",
        "error",
        "Graph Edges UNIQUE(source, target, edge_type) Contract",
    ),
    Check("identifiers", "check_identifiers", "warning", "Identifiers (CIN + registry)"),
    Check("cin_nic2008", "check_cin_nic2008", "warning", "CIN nic5 <-> NIC-2008 (vintage)"),
    Check("graph_summary", "check_graph_summary", "warning", "Graph Summary"),
    Check("db_meta", "check_db_meta", "error", "DB Meta (generation + user_version)"),
    Check(
        "index_prune_plan",
        "check_index_prune_plan",
        "warning",
        "Index Membership Prune Plan",
    ),
)


def _identifier_format_ok(identifier_type: str, value: str) -> bool:
    value = value.strip().upper()
    if identifier_type == "cik":
        return bool(re.fullmatch(r"\d{1,10}", value))
    if identifier_type == "lei":
        return bool(re.fullmatch(r"[A-Z0-9]{20}", value))
    if identifier_type == "llpin":
        from helpers.core.cin import LLPIN_RE

        return bool(LLPIN_RE.fullmatch(value))
    if identifier_type != "isin":
        return True
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", value):
        return False
    digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in value)
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _registry_hygiene(cur: sqlite3.Cursor) -> dict[str, int]:
    format_errors = 0
    null_hygiene = 0
    for identifier_type, value in cur.execute(
        "SELECT identifier_type, identifier_value FROM entity_identifiers"
    ):
        if value is None or not value.strip():
            null_hygiene += 1
        elif not _identifier_format_ok(identifier_type, value):
            format_errors += 1
    window_overlap = cur.execute(
        "SELECT COUNT(*) FROM entity_identifiers a "
        "JOIN entity_identifiers b ON a.entity_name=b.entity_name "
        "AND a.identifier_type=b.identifier_type AND a.rowid < b.rowid "
        "WHERE a.valid_from IS NOT NULL AND a.valid_to IS NOT NULL "
        "AND b.valid_from IS NOT NULL AND b.valid_to IS NOT NULL "
        "AND a.valid_from <= b.valid_to AND a.valid_to >= b.valid_from"
    ).fetchone()[0]
    return {
        "format_errors": format_errors,
        "window_overlap": window_overlap,
        "null_hygiene": null_hygiene,
    }


from helpers.core import db_engine  # noqa: E402  # engine-agnostic introspection (S4)
from helpers.core.db_engine import positional_rows  # noqa: E402  # S7 unwrap


class DatabaseIntegrityChecker:
    def __init__(
        self,
        db_path: str | None = None,
        base_path: str | None = None,
        other_roots: list[str] | None = None,
    ):
        # Derive from repo root by default so the script is portable; allow
        # explicit overrides for tests / alternate layouts.
        self.db_path = db_path or str(_REPO_ROOT / "memory" / "research.db")
        self.base_path = Path(base_path) if base_path else _REPO_ROOT
        self.findata_path = self.base_path / "findata"
        self.other_roots: list[Path] = (
            [Path(p) for p in other_roots]
            if other_roots is not None
            else _sibling_worktree_roots(self.base_path)
        )
        self._conn: Any = None  # sqlite3.Connection | _DuckDBConn (S4 funnel)

    def get_connection(self) -> Any:
        """Get a shared database connection.

        Memoized on the instance so a single integrity-check run reuses
        one connection (avoids ~5-10ms setup cost per query for WAL + FK
        pragma). Call close() at the end of the run.

        S4 (duckdb_research_swap_execution): routed through the engine
        funnel — a ``*.duckdb`` store path opens the DuckDB branch (the
        introspection calls below are engine-agnostic); everything else
        stays the historical SQLite path byte-identical.
        """
        if self._conn is not None:
            return self._conn
        # BUILD-route (P4): the SQLite research host is deleted; resolve to
        # the converted .duckdb sibling when the .db path no longer exists.
        # A 0-byte file counts as ABSENT: sqlite3 open-create semantics (a
        # missed resolution upstream, or the sqlite_scanner ATTACH below
        # racing a deleted store) can mint an empty research.db, and taking
        # it as present would read an empty store (S6 residue, 2026-11-28).
        if not os.path.exists(self.db_path) or os.path.getsize(self.db_path) == 0:
            _path = Path(self.db_path)
            if _path.suffix.lower() == ".db":
                _sibling = _path.with_suffix(".duckdb")
                if _sibling.exists():
                    self.db_path = str(_sibling)
            if not os.path.exists(self.db_path) or os.path.getsize(self.db_path) == 0:
                raise FileNotFoundError(f"Database not found: {self.db_path}")
        # P0: route through central helper so FK/WAL/busy_timeout are canonical.
        # read_only: this checker only SELECTs, and on a DuckDB store a
        # writable handle is an exclusive PROCESS lock for the whole run.
        # The qa gate runs the store-reading legs concurrently, so the
        # writable default took schema-check, group-growth-check,
        # family-label-coverage and snapshot_check down with
        # "Could not set lock on file ... research.duckdb" in every run
        # since the research store moved to DuckDB (qa runs 4622-4755;
        # fixed 2026-11-24, test_coverage_gap_sweep_nov24 gate_fixes).
        self._conn = db_engine.connect_funnel(self.db_path, read_only=True)
        return self._conn

    def close(self) -> None:
        """Close the memoized connection if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def get_all_entities(self) -> list[dict]:
        """Query all entities from the database"""
        conn = self.get_connection()
        cursor = conn.cursor()

        query = """
        SELECT name, entity_type, file_path, normalized_name, sector_classification, ticker
        FROM entities
        ORDER BY entity_type, name
        """

        cursor.execute(query)
        columns = [description[0] for description in cursor.description]
        entities = []

        for row in positional_rows(cursor):
            entity = dict(zip(columns, row))
            entities.append(entity)

        return entities

    def validate_file_path(self, file_path: str, entity_type: str = "") -> tuple[bool, str]:
        """
        Validate if file path exists and follows correct format
        Returns: (is_valid, validation_message)
        """
        if not file_path:
            return False, "Empty file path"

        # Convert to absolute path
        full_path = self.base_path / file_path

        # Check if file exists
        if not full_path.exists():
            # S7: trees share one memory/research.db but per-tree findata/
            # corpora, so a missing-file row is almost always a tree-visibility
            # artifact, not a missing note. Name the tree that HAS it.
            for sibling in self.other_roots:
                if (sibling / file_path).exists():
                    return False, (
                        f"File does not exist in this tree: {full_path} (present in {sibling})"
                    )
            return False, f"File does not exist: {full_path}"

        # Check if it's a markdown file
        if not file_path.endswith(".md"):
            return False, f"Not a markdown file: {file_path}"

        # Check directory structure compliance (entity-type-aware; Bundle M4)
        if not self._check_directory_structure(file_path, entity_type):
            return False, f"Invalid directory structure: {file_path}"

        # Check filename format. Editions are exempt: their filenames come
        # from the OCR conversion pipeline, not the entity-naming convention
        # (5 live stems legitimately break PascalCase, e.g. "Bets and
        # blueprints.md" — okf_activation P).
        if entity_type != "edition" and not self._check_filename_format(file_path):
            return False, f"Invalid filename format: {file_path}"

        return True, "Valid"

    def _check_directory_structure(self, file_path: str, entity_type: str = "") -> bool:
        """Check if file path follows correct directory structure.

        Per entity_type:
          - company       -> findata/Companies/{Sector}/{Entity}.md
          - sector        -> findata/Sectors/{Entity}.md (subdirs ok)
          - super_sector  -> findata/Super_Sectors/{Entity}.md (Bundle M4)
          - sub_sector    -> no note expected (facets; exempt from this check)
          - edition       -> findata/{The_Chatter|The_PlotLines|Points_And_
                             Figures}/{Edition}.md (okf_activation P)
        """
        # Bundle M4: sub_sectors are intra-sector facets (Iron and Steel,
        # Airlines, ...) with no dedicated note — file_path is legitimately
        # NULL. They are validated as path-exempt in check_entities(), so
        # reaching here with one is unexpected, but accept any path.
        # E5: institutions (institution -> company holders) are likewise noteless.
        if entity_type in ("sub_sector", "institution"):
            return True
        if file_path.startswith("findata/Companies/"):
            parts = file_path.split("/")
            return len(parts) == 4  # findata, Companies, {Sector}, {Entity}.md
        elif file_path.startswith("findata/Sectors/"):
            parts = file_path.split("/")
            return len(parts) >= 3  # findata, Sectors, {Entity}.md (or subdirs)
        elif file_path.startswith("findata/Super_Sectors/"):
            parts = file_path.split("/")
            return len(parts) == 3  # findata, Super_Sectors, {Entity}.md
        elif entity_type == "edition" and file_path.startswith(
            (
                "findata/The_Chatter/",
                "findata/The_PlotLines/",
                "findata/Points_And_Figures/",
            )
        ):
            parts = file_path.split("/")
            return len(parts) == 3  # findata, {tree}, {Edition}.md
        return False

    def _check_filename_format(self, file_path: str) -> bool:
        """Check if filename follows EntityName.md format with PascalCase and underscores"""
        filename = os.path.basename(file_path)
        name_without_ext = filename.replace(".md", "")
        if not name_without_ext:
            return False
        # Allow leading digit for brand names that legitimately start with a number
        # (e.g. 360_ONE_WAM). Other constraints (no special chars, etc.) still apply.
        return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9_]*$", name_without_ext))

    # ------------------------------------------------------------------ #
    # Relations integrity                                                #
    # ------------------------------------------------------------------ #
    def check_relations(self) -> dict:
        """
        Integrity of the relations table.

        Relation model (doc/design/db_schema.md). part_of/has_company
        retirement (2026-10-19): sector membership is canonical in the
        sector hyperedges, so the pair's symmetric-integrity checks are
        replaced by an endpoint-type check on the incidence store (a
        single row cannot disagree with its own reverse). All ERROR-level
        here; the live graph is pristine, so any nonzero value is a real
        regression.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        # Tolerate a DB that has no relations table/view yet (fresh / partial).
        # NB: since the graph_edges migration, `relations` is a VIEW over
        # graph_edges, so we accept either kind.
        if not db_engine.table_exists(cur, "relations", kind="any"):
            return {
                "total": 0,
                "unknown_type": 0,
                "self_loops": 0,
                "orphaned": 0,
                "type_mismatch": 0,
                "sector_membership_endpoint_bad": 0,
                "circular": 0,
                "sidecar_temporal_missing": 0,
                "sidecar_temporal_orphaned": 0,
                "errors": 0,
            }

        def one(sql: str, params: tuple = ()) -> int:
            return cur.execute(sql, params).fetchone()[0]

        total = one("SELECT COUNT(*) FROM relations")
        # Validate every edge_type in graph_edges (via the unfiltered relations
        # view) against the canonical allowlist. Catches typo'd edge types that
        # would otherwise silently hide from every typed lookup.
        placeholders = ",".join("?" for _ in _KNOWN_EDGE_TYPES)
        unknown_type = cur.execute(
            f"SELECT COUNT(*) FROM relations WHERE relation_type NOT IN ({placeholders})",  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            _KNOWN_EDGE_TYPES,
        ).fetchone()[0]
        self_loops = one("SELECT COUNT(*) FROM relations WHERE source = target")
        orphaned = one(
            "SELECT COUNT(*) FROM relations r WHERE r.source NOT IN (SELECT name FROM entities)"
            " OR r.target NOT IN (SELECT name FROM entities)"
        )

        # part_of/has_company retirement (2026-10-19): membership is
        # CANONICAL in the sector hyperedges. The old symmetric-pair checks
        # (po_src_bad/po_tgt_bad/hc_*/po_no_hc/hc_no_po) are gone with the
        # dyads; their replacement is the endpoint-type check below, which
        # is strictly stronger (a single incidence row cannot disagree with
        # its own reverse). A stray part_of/has_company row in graph_edges
        # now surfaces as unknown_type (removed from the roster).
        sec_inc_bad = 0
        if db_engine.table_exists(cur, "hyper_incidences", kind="table"):
            sec_inc_bad = one(
                "SELECT COUNT(*) FROM hyper_incidences hi "
                "JOIN hyper_edges he ON he.id = hi.edge_id "
                "JOIN entities e ON e.name = hi.entity_name "
                "WHERE he.edge_type = 'sector' AND e.entity_type != 'company'"
            )
            sec_inc_bad += one(
                "SELECT COUNT(*) FROM hyper_edges he JOIN entities e ON e.name = he.label "
                "WHERE he.edge_type = 'sector' AND e.entity_type != 'sector'"
            )

        # related_party_groups_vigil (2026-09-22, completed.md #268): the
        # VIGIL relation lanes are stored two-way by design — supplier_to
        # explicitly ("two-way, amounts in properties"), and real-world
        # cross-holdings legitimately produce A<->B subsidiary_of pairs.
        # Both directions of these types are the SAME fact, not a bug, so
        # they are exempted from the circular count (which pre-VIGIL meant
        # a corrupted insertion). The exempted count stays visible below.
        _TWO_WAY_TYPES = (
            "supplier_to",
            "subsidiary_of",
            "same_group",
            "jv_with",
            # S7c typed RPT roles: each filer declares its own direction, so a
            # pair both sides declare (A<->B) is two real disclosures, not a
            # corrupted insertion. They stay visible as the exempt count.
            "associate_of",
            "promoted_by",
            "controlled_by_kmp",
        )
        _two_way_ph = ", ".join("?" for _ in _TWO_WAY_TYPES)
        circular = one(
            "SELECT COUNT(*) FROM relations r1 WHERE r1.source < r1.target "  # noqa: S608  # constant list, parameterized
            f"AND r1.relation_type NOT IN ({_two_way_ph}) AND EXISTS "
            "(SELECT 1 FROM relations r2 WHERE r2.source=r1.target AND r2.target=r1.source "
            "AND r2.relation_type=r1.relation_type)",
            _TWO_WAY_TYPES,
        )
        two_way_exempt = one(
            "SELECT COUNT(*) FROM relations r1 WHERE r1.source < r1.target "  # noqa: S608  # constant list, parameterized
            f"AND r1.relation_type IN ({_two_way_ph}) AND EXISTS "
            "(SELECT 1 FROM relations r2 WHERE r2.source=r1.target AND r2.target=r1.source "
            "AND r2.relation_type=r1.relation_type)",
            _TWO_WAY_TYPES,
        )

        # Bundle M4: `belongs_to` endpoint-type check. The hierarchy edge
        # connects sector->super_sector and sub_sector->sector. A belongs_to
        # row whose source isn't a sector/sub_sector or whose target isn't a
        # super_sector/sector is a taxonomy error (e.g. a company mistakenly
        # linked to a super-sector). Unlike part_of, belongs_to has NO reverse
        # edge (the hierarchy is queried downward), so there is no
        # belongs_to_without_reverse check.
        bt_src_bad = one(
            "SELECT COUNT(*) FROM relations r JOIN entities e ON r.source=e.name "
            "WHERE r.relation_type='belongs_to' AND e.entity_type NOT IN ('sector','sub_sector')"
        )
        bt_tgt_bad = one(
            "SELECT COUNT(*) FROM relations r JOIN entities e ON r.target=e.name "
            "WHERE r.relation_type='belongs_to' AND e.entity_type NOT IN ('super_sector','sector')"
        )

        # D4: `exposed_to` endpoint-type check. The cross-sector theme edge
        # connects company -> theme. An exposed_to row whose source isn't a
        # company or whose target isn't a theme is a taxonomy error (e.g. a
        # sector mistakenly exposed to a theme). Like belongs_to, exposed_to is
        # directed with no reverse edge (theme membership is queried from the
        # theme outward), so there is no reverse-pair check.
        et_src_bad = one(
            "SELECT COUNT(*) FROM relations r JOIN entities e ON r.source=e.name "
            "WHERE r.relation_type='exposed_to' AND e.entity_type!='company'"
        )
        et_tgt_bad = one(
            "SELECT COUNT(*) FROM relations r JOIN entities e ON r.target=e.name "
            "WHERE r.relation_type='exposed_to' AND e.entity_type!='theme'"
        )

        # S3 (polyadic_capture_edge_fidelity): a sidecar-promoted edge must
        # carry the temporal anchor its human-audited sidecar declared. The
        # promotion writer maps sidecar as_of -> valid_from (ISO dates) or
        # properties.as_of (prose dates) and copies confidence, so a promoted
        # row with neither is a regression in the write path. Rows whose
        # sidecar file has since been deleted are permanently underivable and
        # are counted separately, report-only. graph_edges is queried directly
        # because the relations view projects only source/target/relation_type.
        sidecar_missing = 0
        sidecar_orphaned = 0
        if db_engine.table_exists(cur, "graph_edges", kind="table"):
            # S4: on DuckDB graph_edges.valid_from is a typed DATE column —
            # the SQLite empty-string class cannot exist there and comparing
            # to '' raises a ConversionException, so the predicate is
            # engine-conditional (the live SQLite store has 0 '' rows; the
            # clause only ever guarded malformed legacy rows).
            empty_valid_from = (
                "valid_from IS NULL"
                if db_engine.is_duckdb_conn(cur)
                else "valid_from IS NULL OR valid_from = ''"
            )
            stale = cur.execute(
                "SELECT source_ref, CASE WHEN properties IS NULL "  # noqa: S608  # interpolated parts are schema-constant literals ({empty_valid_from} is the engine-conditional constant, both branches literal)
                "OR NOT json_valid(properties) THEN NULL "
                "ELSE json_extract(properties, '$.as_of') END "
                f"FROM graph_edges WHERE source_ref LIKE 'promote:sidecar:%' "
                f"AND ({empty_valid_from})"
            ).fetchall()
            relations_dir = self.base_path / "findata" / "Misc" / "_relations"
            for source_ref, as_of_prop in stale:
                slug = source_ref.split("promote:sidecar:", 1)[1]
                if as_of_prop is not None:
                    continue
                if (relations_dir / slug).exists():
                    sidecar_missing += 1
                else:
                    sidecar_orphaned += 1

        # Cross-period supplier_to mutuals (star_hyperedge_consumer_wiring
        # S0-hygiene, 2026-11-08): a same-source_ref pair stored in BOTH
        # orientations is legitimate ONLY as same-period two-way emission
        # (related_party_sync symmetric-emission S2). A mutual whose two
        # rows carry DISJOINT period_end values is the artifact class
        # prune_symmetric_artifacts collapses. REPORT-ONLY, not in errors:
        # the prune skips mutuals whose filer symbol no longer resolves
        # (294 at the 2026-11-08 run — resolver-lane material), so a
        # nonzero count here measures cleanup headroom, not a gate
        # failure. Mutuals with a missing period on either side are
        # un-decidable (conservative keep) and not counted.
        xperiod_mutual = 0
        if db_engine.table_exists(cur, "graph_edges", kind="table"):
            xperiod_mutual = one(
                """
                SELECT COUNT(*) FROM graph_edges e1
                JOIN graph_edges e2
                  ON e1.source = e2.target AND e1.target = e2.source
                 AND e1.edge_type = e2.edge_type AND e1.source_ref = e2.source_ref
                WHERE e1.edge_type = 'supplier_to' AND e1.source < e2.source
                  AND json_extract(e1.properties, '$.period_end') IS NOT NULL
                  AND json_extract(e2.properties, '$.period_end') IS NOT NULL
                  AND json_extract(e1.properties, '$.period_end')
                      != json_extract(e2.properties, '$.period_end')
                """
            )

        errors = (
            unknown_type
            + self_loops
            + orphaned
            + sec_inc_bad
            + circular
            + bt_src_bad
            + bt_tgt_bad
            + et_src_bad
            + et_tgt_bad
            + sidecar_missing
        )
        return {
            "total": total,
            "unknown_type": unknown_type,
            "self_loops": self_loops,
            "orphaned": orphaned,
            "type_mismatch": (sec_inc_bad + bt_src_bad + bt_tgt_bad + et_src_bad + et_tgt_bad),
            "sector_membership_endpoint_bad": sec_inc_bad,
            "belongs_to_endpoint_bad": bt_src_bad + bt_tgt_bad,
            "exposed_to_endpoint_bad": et_src_bad + et_tgt_bad,
            "circular": circular,
            "circular_two_way_exempt": two_way_exempt,
            "sidecar_temporal_missing": sidecar_missing,
            "sidecar_temporal_orphaned": sidecar_orphaned,
            "xperiod_mutual": xperiod_mutual,
            "errors": errors,
        }

    def check_entity_tags(self) -> dict:
        """Integrity of the ``entity_tags`` table (Bundle R1).

        Checks for orphaned tags — rows whose ``entity_name`` doesn't exist
        in ``entities``. Such rows arise if FK enforcement is OFF during a
        rename/delete (the ON DELETE CASCADE that should clean them up never
        fires). ``sync_tags`` rebuilds the whole table each run so drift is
        self-healing, but between syncs this check surfaces the leak.

        All ERROR-level here: the live table has 0 orphans (FK enforcement
        is ON via connect()), so any nonzero value is a real regression.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        # Tolerate a DB that has no entity_tags table yet (fresh / partial).
        if not db_engine.table_exists(cur, "entity_tags", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}

        total = cur.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM entity_tags WHERE entity_name NOT IN (SELECT name FROM entities)"
        ).fetchone()[0]
        return {
            "total": total,
            "orphaned": orphaned,
            "errors": orphaned,
        }

    def check_note_tags(self) -> dict:
        """Integrity of the ``note_tags`` table (newsletter_notes_adoption S4).

        ``note_tags`` mirrors the source newsletter notes' YAML tags (no FK
        — editions have no entity rows), so drift = rows whose note is gone
        or whose YAML no longer carries the tag. sync_tags full-rebuilds the
        table each run; between syncs this check surfaces the leak. Tolerates
        a DB without the table (pre-S4 snapshots).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "note_tags", kind="table"):
            return {"total": 0, "stale": 0, "errors": 0}

        rows = cur.execute("SELECT note_path, tag FROM note_tags").fetchall()
        stale = 0
        for note_path, tag in rows:
            p = self.base_path / note_path
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                stale += 1
                continue
            if tag not in _note_yaml_tags(text):
                stale += 1
        return {
            "total": len(rows),
            "stale": stale,
            "errors": stale,
        }

    def check_events(self) -> dict:
        """Integrity of the ``events`` table (D7 — temporal spine).

        Validates four ERROR-level conditions:
          - unknown event_type (outside CANONICAL_EVENT_TYPES — the controlled
            vocabulary; prevents free-text sprawl, mirroring the edge-type guard)
          - orphaned entity (events.entity with no matching entities.name — a
            real regression; FK CASCADE should prevent this, so any nonzero
            value means FK was OFF during a rename/delete)
          - malformed properties JSON (the CHECK(json_valid) constraint should
            block this at insert, but a pre-constraint DB could hold bad rows)

        date_precision/event_date consistency is advisory only (undated events
        are legitimate — many management changes and some guidance have no
        absolute date) so it is NOT in the error sum. Tolerates a DB that has
        no events table yet (fresh / pre-D7), returning zeros.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "events", kind="table"):
            return {
                "total": 0,
                "unknown_type": 0,
                "orphaned": 0,
                "bad_properties": 0,
                "errors": 0,
            }

        total = cur.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        # Build the type allowlist inline (CANONICAL_EVENT_TYPES is a frozenset
        # of bare strings; quote each for the IN clause).
        type_list = ",".join(f"'{t}'" for t in sorted(CANONICAL_EVENT_TYPES))
        unknown_type = cur.execute(
            f"SELECT COUNT(*) FROM events WHERE event_type NOT IN ({type_list})"  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
        ).fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM events WHERE entity NOT IN (SELECT name FROM entities)"
        ).fetchone()[0]
        bad_properties = cur.execute(
            "SELECT COUNT(*) FROM events WHERE json_valid(properties) = 0"
        ).fetchone()[0]
        errors = unknown_type + orphaned + bad_properties
        return {
            "total": total,
            "unknown_type": unknown_type,
            "orphaned": orphaned,
            "bad_properties": bad_properties,
            "errors": errors,
        }

    def check_hyperedge_types(self) -> dict:
        """Hyperedge family vocabulary + merger-family roles (S1 gate).

        ``hyper_edges.edge_type`` carries NO DDL CHECK — the vocabulary is
        code-side (``helpers/graph/hyperedge_types.py``) and doc-gated by
        the ontology roster check.  Two ERROR-level conditions here:
          - unknown family (a row whose edge_type is outside the registry
            — the live store may not invent families the code does not know)
          - bad role (a merger/demerger/coalition incidence whose role is
            outside the family vocabulary, or missing)

        Tolerates a DB with no hyper_edges / hyper_incidences table yet
        (fresh / pre-incidence restore), returning zeros.
        """
        from helpers.graph.hyperedge_types import (
            COALITION_ROLES,
            HYPEREDGE_TYPES,
            MERGER_ROLE_BY_TYPE,
            PROMOTER_COALITION_TYPE,
        )

        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "hyper_edges", kind="table"):
            return {"total": 0, "unknown_type": 0, "bad_role": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0]
        type_list = ",".join(f"'{t}'" for t in sorted(HYPEREDGE_TYPES))
        unknown_type = cur.execute(
            f"SELECT COUNT(*) FROM hyper_edges WHERE edge_type NOT IN ({type_list})"  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
        ).fetchone()[0]
        bad_role = 0
        if db_engine.table_exists(cur, "hyper_incidences", kind="table"):
            role_vocab: dict[str, tuple[str, ...]] = {
                **MERGER_ROLE_BY_TYPE,
                PROMOTER_COALITION_TYPE: tuple(sorted(COALITION_ROLES)),
            }
            for etype, roles in role_vocab.items():
                role_list = ",".join(f"'{r}'" for r in roles)
                bad_role += cur.execute(
                    "SELECT COUNT(*) FROM hyper_incidences hi "  # noqa: S608  — etype/roles are code constants
                    "JOIN hyper_edges he ON he.id = hi.edge_id "
                    f"WHERE he.edge_type = '{etype}' "
                    f"AND (hi.role IS NULL OR hi.role NOT IN ({role_list}))"
                ).fetchone()[0]
        errors = unknown_type + bad_role
        return {
            "total": total,
            "unknown_type": unknown_type,
            "bad_role": bad_role,
            "errors": errors,
        }

    def check_orphan_incidences(self) -> dict:
        """hyper_incidences rows whose edge_id or entity_name dangles.

        First-party replacement for the FK CASCADE that the SQLite store
        enforced and the canonical DuckDB store does not carry: an
        incidence referencing a missing hyperedge or a missing entity is a
        silent-orphan leak signal. Tolerates missing tables (zeros).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "hyper_incidences", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM hyper_incidences").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM hyper_incidences hi "  # noqa: S608  # interpolated parts are manifest-declared identifiers via dangling_predicate (quoted, never input)
            f"WHERE {_dangling('hyper_incidences', 'edge_id', 'hi')} "
            f"OR {_dangling('hyper_incidences', 'entity_name', 'hi')}"
        ).fetchone()[0]
        return {"total": total, "orphaned": orphaned, "errors": orphaned}

    def check_orphan_graph_edges(self) -> dict:
        """graph_edges rows with a dangling source/target entity name.

        Mirrors the SQLite DDL (source/target → entities(name) CASCADE);
        the canonical store has no FK, so this scan is load-bearing.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "graph_edges", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM graph_edges ge "  # noqa: S608  # interpolated parts are manifest-declared identifiers via dangling_predicate (quoted, never input)
            f"WHERE {_dangling('graph_edges', 'source', 'ge')} "
            f"OR {_dangling('graph_edges', 'target', 'ge')}"
        ).fetchone()[0]
        return {"total": total, "orphaned": orphaned, "errors": orphaned}

    def check_orphan_event_participants(self) -> dict:
        """event_participants rows with a dangling event_id or participant.

        Mirrors the SQLite DDL (event_id → events(id) CASCADE, participant →
        entities(name) CASCADE).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "event_participants", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM event_participants").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM event_participants ep "  # noqa: S608  # interpolated parts are manifest-declared identifiers via dangling_predicate (quoted, never input)
            f"WHERE {_dangling('event_participants', 'event_id', 'ep')} "
            f"OR {_dangling('event_participants', 'participant', 'ep')}"
        ).fetchone()[0]
        return {"total": total, "orphaned": orphaned, "errors": orphaned}

    def check_orphan_ppr_results(self) -> dict:
        """ppr_results rows whose entity dangles (DDL: CASCADE-delete only)."""
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "ppr_results", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM ppr_results").fetchone()[0]
        orphaned = cur.execute(
            f"SELECT COUNT(*) FROM ppr_results p WHERE {_dangling('ppr_results', 'entity', 'p')}"  # noqa: S608  # interpolated part is a manifest-declared identifier via dangling_predicate (quoted, never input)
        ).fetchone()[0]
        return {"total": total, "orphaned": orphaned, "errors": orphaned}

    def check_orphan_spine_refs(self) -> dict:
        """Dangling entity names in the five spine columns the FK-drop left
        unguarded (fk_referenced_row_immutability S3).

        The 2026-11-23 migration removed the DuckDB constraining FKs onto
        ``entities(name)`` (DuckDB 2.x refuses any UPDATE/DELETE of a
        referenced row, including non-key updates). Ten of the fifteen
        dropped entity-side columns keep dedicated ERROR backstops
        (check_events / check_quotes / check_company_metrics /
        check_entity_tags / check_orphan_*); these five had none — their
        FK was the only guard — so this scan replaces it. The fold
        machinery re-points them via ``name_dedup._REFOLD_COLUMNS``, and
        the sqlite donor still carries the FKs (trivially green there).

        ERROR severity: live counts were 0 at the drop, so nonzero is a
        real orphan. Tolerates missing tables (zeros).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        targets = (
            ("co_mention_editions", "entity_name"),
            ("entity_identifiers", "entity_name"),
            ("graph_analytics", "entity_name"),
            ("graph_analytics_contract", "entity_name"),
            ("speaker_identity", "person_name"),
        )
        by_column: dict[str, int] = {}
        for table, column in targets:
            if not db_engine.table_exists(cur, table, kind="table"):
                by_column[f"{table}.{column}"] = 0
                continue
            by_column[f"{table}.{column}"] = cur.execute(
                f'SELECT COUNT(*) FROM "{table}" x '  # noqa: S608  # table/column from the module-constant target list, never input
                f"WHERE {_dangling(table, column, 'x')}"
            ).fetchone()[0]
        orphaned = sum(by_column.values())
        return {
            "total": len(targets),
            "by_column": by_column,
            "orphaned": orphaned,
            "errors": orphaned,
        }

    def check_dangling_agent_ids(self) -> dict:
        """Fact rows whose agent_id references an unknown provenance_agents row.

        The SQLite schema declared agent_id → provenance_agents(agent_id)
        ON DELETE SET NULL; the canonical store has no FK, so a deleted
        agent would leave dangling ids. No live agent deletion exists today,
        hence warning severity.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "provenance_agents", kind="table"):
            return {"total": 0, "orphaned": 0, "errors": 0}
        fact_tables = [
            "graph_edges",
            "events",
            "quotes",
            "company_metrics",
            "hyper_edges",
            "hyper_incidences",
            "rpt_transactions",
            "credit_ratings",
        ]
        total = 0
        orphaned = 0
        for table in fact_tables:
            if not db_engine.table_exists(cur, table, kind="table"):
                continue
            if "agent_id" not in db_engine.column_names(cur, table):
                continue
            n = cur.execute(
                f'SELECT COUNT(*) FROM "{table}" a WHERE a.agent_id IS NOT NULL '  # noqa: S608  # table name is a fixed schema constant
                "AND NOT EXISTS (SELECT 1 FROM provenance_agents pa WHERE pa.agent_id = a.agent_id)"
            ).fetchone()[0]
            total += 1
            orphaned += n
        return {"total": total, "orphaned": orphaned, "errors": orphaned}

    def check_graph_edges_unique(self) -> dict:
        """E3 contract tooth: graph_edges must carry UNIQUE(source, target, edge_type).

        The DuckDB cutover rebuild shipped the table without it, so
        ``ON CONFLICT(source, target, edge_type)`` upserts crash and
        ``INSERT OR IGNORE`` writers duplicate on rerun (range review E3;
        proposal range_4b6f5091_review_remediation S1 — fix:
        helpers.maintenance.ensure_graph_edges_unique). Engine-specific
        introspection only: information_schema has the cross-catalog
        ghosting bug (finding F1).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "graph_edges", kind="table"):
            return {"total": 0, "unique_present": True, "errors": 0}
        from helpers.maintenance.ensure_graph_edges_unique import unique_present  # noqa: PLC0415

        present = unique_present(cur)
        return {"total": 1, "unique_present": present, "errors": 0 if present else 1}

    def check_quotes(self) -> dict:
        """Integrity of the ``quotes`` table (derive_insights capture layer).

        Two ERROR-level conditions (no controlled vocabulary here — speakers
        and paraphrases are free text):
          - orphaned entity (quotes.entity with no matching entities.name;
            FK CASCADE should prevent this, so nonzero = FK was off during a
            rename/delete)
          - malformed properties JSON (the CHECK constraint blocks at insert
            but a pre-constraint DB could hold bad rows)
        Tolerates a DB that has no quotes table yet (fresh / pre-derive-insights).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "quotes", kind="table"):
            return {"total": 0, "orphaned": 0, "bad_properties": 0, "errors": 0}
        total = cur.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM quotes WHERE entity NOT IN (SELECT name FROM entities)"
        ).fetchone()[0]
        bad_properties = cur.execute(
            "SELECT COUNT(*) FROM quotes WHERE json_valid(properties) = 0"
        ).fetchone()[0]
        return {
            "total": total,
            "orphaned": orphaned,
            "bad_properties": bad_properties,
            "errors": orphaned + bad_properties,
        }

    def check_company_metrics(self) -> dict:
        """Integrity of the ``company_metrics`` table (derive_insights arm 2).

        Same shape as check_quotes: orphan + bad-properties only (metric_label
        and unit are free-text best-effort fields, not a controlled vocab).

        Grain audit (advisory — proposal archive/database/company_metrics_grain_and_bank
        §3.1, ruling A1): ``ruled``/``collapsed`` describe the certified view
        ``company_metrics_ruled`` (one row per complete key, latest filing
        within scope); ``null_keys`` counts rows outside the grain key;
        ``key_conflicts`` counts complete-key groups whose older refilings the
        latest-filing rule discards. None of these gate — they describe the
        collapse the ruling accepts. Zeroed on a pre-grain store (no
        ``consolidated`` column / no view yet).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "company_metrics", kind="table"):
            return {
                "total": 0,
                "orphaned": 0,
                "bad_properties": 0,
                "errors": 0,
                "ruled": 0,
                "collapsed": 0,
                "null_keys": 0,
                "key_conflicts": 0,
            }
        total = cur.execute("SELECT COUNT(*) FROM company_metrics").fetchone()[0]
        orphaned = cur.execute(
            "SELECT COUNT(*) FROM company_metrics WHERE entity NOT IN (SELECT name FROM entities)"
        ).fetchone()[0]
        bad_properties = cur.execute(
            "SELECT COUNT(*) FROM company_metrics WHERE json_valid(properties) = 0"
        ).fetchone()[0]
        grain = {"ruled": 0, "collapsed": 0, "null_keys": 0, "key_conflicts": 0}
        cols = {r["name"] for r in db_engine.table_info(cur, "company_metrics")}
        if "consolidated" in cols:
            grain["null_keys"] = cur.execute(
                "SELECT COUNT(*) FROM company_metrics WHERE period IS NULL OR metric_label IS NULL"
            ).fetchone()[0]
            grain["key_conflicts"] = cur.execute(
                "SELECT COUNT(*) FROM (SELECT entity, metric_label, period, consolidated "
                "FROM company_metrics WHERE period IS NOT NULL AND metric_label IS NOT NULL "
                "GROUP BY 1, 2, 3, 4 HAVING COUNT(DISTINCT value_num) > 1)"
            ).fetchone()[0]
            if db_engine.table_exists(cur, "company_metrics_ruled", kind="view"):
                grain["ruled"] = cur.execute(
                    "SELECT COUNT(*) FROM company_metrics_ruled"
                ).fetchone()[0]
                grain["collapsed"] = total - grain["ruled"]
        return {
            "total": total,
            "orphaned": orphaned,
            "bad_properties": bad_properties,
            "errors": orphaned + bad_properties,
            **grain,
        }

    def check_orphan_companies(self) -> dict:
        """Companies with no sector membership — not attached to any sector
        (Bundle R2).

        Mirrors the ``/api/graph/stats`` hygiene counter (app.py): a company
        ``e`` is orphaned iff it has no sector membership. part_of/has_company
        retirement (2026-10-19): membership is canonical in the sector
        hyperedges, so the predicate reads
        ``hyper_incidences``/``hyper_edges`` — the ``part_of`` dyad no
        longer exists to read. Falls back to the ``relations`` predicate
        only when the incidence store is absent (a pre-retirement restore).

        A nonzero value means a company slipped through
        parse_newsletter without a sector assignment, or a ``part_of`` edge
        was deleted between syncs. ERROR-level so the maintenance gate
        catches the regression before it surfaces in the UI.
        D19 (2026-09-16): listings-derived companies (pathless + ticker'd)
        are exempt — sectorless by design until a note exists.
        VIGIL (2026-09-22, completed.md #268): relation-homed counter-party
        companies (pathless, tickerless, but an edge endpoint) join the
        exemption — subsidiary_of/same_group/jv_with/supplier_to is their
        home. The junk signature (pathless, tickerless, edgeless) stays
        counted; note-backed companies must keep their part_of home.
        S7c (2026-12-05): hyperedge-homed counter-parties (pathless,
        tickerless, but an incidence of a non-sector hyperedge such as the
        RPT ``group``/``subsidiary`` families) are the same class as the
        VIGIL row-homed ones and join the exemption: the incidence IS their
        home. The junk signature (pathless, tickerless, and no edge and no
        hyperedge) still counts.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        # Tolerate a DB that has no relations table/view yet (fresh / partial).
        if not db_engine.table_exists(cur, "relations", kind="any"):
            return {"total_companies": 0, "orphan_companies": 0, "errors": 0}
        # D19 exchange intake: listings-derived companies (ticker present,
        # no backing note) are sectorless BY DESIGN until a note exists —
        # the same fileless class the file_path exemption covers. They are
        # excluded from the orphan count; the junk signature (no ticker, no
        # path) still counts.
        has_incidence_store = db_engine.table_exists(cur, "hyper_incidences", kind="table")
        membership_predicate = (
            "EXISTS (SELECT 1 FROM hyper_incidences hi "
            "JOIN hyper_edges he ON he.id = hi.edge_id "
            "WHERE he.edge_type='sector' AND hi.entity_name = e.name)"
            if has_incidence_store
            else "EXISTS (SELECT 1 FROM relations r "
            "WHERE r.relation_type='part_of' AND r.source=e.name)"
        )
        # Relation-homed is TWO equality EXISTS joined by OR — never one
        # EXISTS over ``r.source = e.name OR r.target = e.name``. Logically
        # identical, but DuckDB cannot decorrelate the disjunctive form and
        # re-evaluates the ``relations`` view per entity chunk: 9.6 s of the
        # integrity_check leg on the live store (2026-11-28), one statement at
        # 63% of the leg's profile. Split, each EXISTS becomes a semi-join and
        # the whole statement runs in ~40 ms (same counts, live + perturbed).
        relation_homed = (
            "(EXISTS (SELECT 1 FROM relations r WHERE r.source = e.name) "
            "OR EXISTS (SELECT 1 FROM relations r WHERE r.target = e.name))"
        )
        # Hyperedge-homed is the same equality EXISTS shape (semi-join):
        # an incidence of any hyperedge is a home (S7c docstring above).
        hyper_homed = (
            "EXISTS (SELECT 1 FROM hyper_incidences hi WHERE hi.entity_name = e.name)"
            if has_incidence_store
            else "FALSE"
        )
        row = cur.execute(
            "SELECT "  # noqa: S608  # membership_predicate / relation_homed are module-constant branches, not user input
            "(SELECT COUNT(*) FROM entities WHERE entity_type='company') AS total, "
            "(SELECT COUNT(*) FROM entities e WHERE e.entity_type='company' AND NOT "
            f"{membership_predicate} "
            "AND NOT (e.file_path IS NULL AND e.ticker IS NOT NULL AND e.ticker <> '') "
            f"AND NOT (e.file_path IS NULL AND e.ticker IS NULL AND {relation_homed}) "
            f"AND NOT (e.file_path IS NULL AND e.ticker IS NULL AND {hyper_homed})) "
            "AS orphans"
        ).fetchone()
        total, orphans = row[0], row[1]
        return {
            "total_companies": total,
            "orphan_companies": orphans,
            "errors": orphans,
        }

    # ------------------------------------------------------------------ #
    # Sector-hierarchy integrity (Bundle M4)                             #
    # ------------------------------------------------------------------ #
    def check_hierarchy(self) -> dict:
        """Completeness + structure of the 3-level sector hierarchy:
        ``super_sector -> sector -> sub_sector`` via the ``belongs_to`` edge.

        This is the graph-structural counterpart to the file-based checks.
        sub_sectors are noteless facets (file_path is NULL by design), so
        their integrity is purely relational — verified here, not in
        verify_notes.py. super_sectors/sectors have notes (checked there),
        but their *hierarchy membership* is checked here.

        All ERROR-level (live data is pristine). Queried via the ``relations``
        view (same pattern as check_relations / check_orphan_companies) so it
        works against the production view AND test fixtures that materialise
        ``relations`` as a table.

        NOTE: endpoint-TYPE errors (a belongs_to whose source isn't a
        sector/sub_sector, or whose target isn't a super_sector/sector) are
        already caught by ``bt_src_bad``/``bt_tgt_bad`` in check_relations —
        do NOT re-add them here (would double-count). This method focuses on
        the gap: completeness (orphans), structure (multi-parent, cycle),
        and taxonomy-drift (DB vs the curated source-of-truth in
        build_sector_hierarchy.SUPER_SECTORS / SUB_CATEGORIES).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        # Tolerate a DB that has no relations table/view yet (fresh / partial).
        if not db_engine.table_exists(cur, "relations", kind="any"):
            return {
                "total_belongs_to": 0,
                "sub_sector_orphans": 0,
                "sector_orphans": 0,
                "super_sector_orphans": 0,
                "multi_parent": 0,
                "cycles": 0,
                "taxonomy_drift": 0,
                "errors": 0,
            }

        def one(sql: str) -> int:
            return cur.execute(sql).fetchone()[0]

        total = one("SELECT COUNT(*) FROM relations WHERE relation_type='belongs_to'")

        # Orphans: entities at each level with no hierarchy edge.
        # sub_sector with no outgoing belongs_to (-> sector).
        sub_orphans = one(
            "SELECT COUNT(*) FROM entities e WHERE e.entity_type='sub_sector' "
            "AND NOT EXISTS (SELECT 1 FROM relations r "
            "WHERE r.relation_type='belongs_to' AND r.source=e.name)"
        )
        # sector with no outgoing belongs_to to a super_sector.
        sec_orphans = one(
            "SELECT COUNT(*) FROM entities e WHERE e.entity_type='sector' "
            "AND NOT EXISTS (SELECT 1 FROM relations r "
            "JOIN entities t ON t.name=r.target AND t.entity_type='super_sector' "
            "WHERE r.relation_type='belongs_to' AND r.source=e.name)"
        )
        # super_sector with no incoming belongs_to. A super whose curated
        # SUPER_SECTORS member list is EMPTY is childless by curation (the
        # "Quotes" quote-catch-all super, 2026-09-07) — not broken wiring —
        # so it is excluded here by taxonomy data, not by name.
        from helpers.maintenance.build_sector_hierarchy import SUPER_SECTORS

        childless_ok = {_n for _n, _m in SUPER_SECTORS.items() if not _m}
        _ss_rows = cur.execute(
            "SELECT e.name FROM entities e WHERE e.entity_type='super_sector' "
            "AND NOT EXISTS (SELECT 1 FROM relations r "
            "WHERE r.relation_type='belongs_to' AND r.target=e.name)"
        ).fetchall()
        ss_orphans = sum(1 for (_nm,) in _ss_rows if _nm not in childless_ok)

        # Multi-parent: a sector/sub_sector linked to >1 distinct parent.
        # The UNIQUE(source,target,edge_type) constraint does NOT prevent a
        # sector having two different super_sector targets — this catches it.
        multi_parent = one(
            "SELECT COUNT(*) FROM ("
            "  SELECT r.source FROM relations r "
            "  WHERE r.relation_type='belongs_to' "
            "  GROUP BY r.source HAVING COUNT(DISTINCT r.target) > 1"
            ")"
        )

        # Cycle: a belongs_to chain that returns to its start (A->B->A).
        # The hierarchy is a strict forest (3 fixed levels), so any cycle is
        # a structural corruption. Path-tracked recursive CTE (scc_cycle_truth
        # S4): the old form counted only `src = cur` rows under a depth<10
        # bound, so a ring longer than 10 hops passed clean (measured: a
        # ring of 11 scored 0). Revisit-detection on the visited PATH sees a
        # ring of any size in ≤ ring-length+1 levels, and the count stays a
        # per-source Boolean — no multi-lap inflation.
        cycles = one(
            "WITH RECURSIVE walk(src, cur, path, depth) AS ("
            "  SELECT r.source, r.target, r.source || '>' || r.target, 1 "
            "    FROM relations r WHERE r.relation_type='belongs_to'"
            "  UNION ALL"
            "  SELECT w.src, r.target, w.path || '>' || r.target, w.depth+1 "
            "    FROM walk w "
            "  JOIN relations r ON r.source=w.cur "
            "  WHERE r.relation_type='belongs_to' "
            "    AND instr(w.path, '>' || r.target || '>') = 0 "
            "    AND w.depth < 64"
            ")"
            "SELECT COUNT(DISTINCT src) FROM walk WHERE cur = src"
        )

        # Taxonomy drift: the curated source-of-truth
        # (build_sector_hierarchy.SUPER_SECTORS / SUB_CATEGORIES) vs the live
        # belongs_to edges. Flags drift in EITHER direction — a DB edge the
        # taxonomy doesn't list, or a taxonomy mapping absent from the DB.
        taxonomy_drift = self._check_taxonomy_drift(cur)

        errors = sub_orphans + sec_orphans + ss_orphans + multi_parent + cycles + taxonomy_drift
        return {
            "total_belongs_to": total,
            "sub_sector_orphans": sub_orphans,
            "sector_orphans": sec_orphans,
            "super_sector_orphans": ss_orphans,
            "multi_parent": multi_parent,
            "cycles": cycles,
            "taxonomy_drift": taxonomy_drift,
            "errors": errors,
        }

    @staticmethod
    def _check_taxonomy_drift(cur: sqlite3.Cursor) -> int:
        """Count disagreements between the curated taxonomy (the
        SUPER_SECTORS / SUB_CATEGORIES dicts in build_sector_hierarchy.py —
        the single source of truth authored by the curator) and the live
        belongs_to edges in the DB.

        A mapping is a (child, parent) pair. We compare the taxonomy's set
        against the DB's set; the symmetric difference is drift. Names are
        normalized the same way build_sector_hierarchy does it (spaces ->
        underscores) so ``Consumer Discretionary`` matches both forms.

        Returns 0 when taxonomy and DB agree. Tolerates the dicts being
        absent (returns 0) so a partial checkout / refactor doesn't break
        the gate.
        """
        try:
            # Lazy import: avoids a hard dep on the maintenance module at
            # checker-import time (and its transitive helpers.core.db).
            from helpers.maintenance.build_sector_hierarchy import (
                SUPER_SECTORS,
                SUB_CATEGORIES,
            )
        except Exception:
            return 0

        def norm(s: str) -> str:
            return s.replace(" ", "_")

        # Build the expected (child->parent) set from the taxonomy dicts.
        expected: set[tuple[str, str]] = set()
        for ss, members in SUPER_SECTORS.items():
            for m in members:
                expected.add((norm(m), norm(ss)))
        for sector, subs in SUB_CATEGORIES.items():
            for sub in subs:
                expected.add((norm(sub), norm(sector)))

        # Build the live set from the DB (belongs_to edges only).
        live: set[tuple[str, str]] = {
            (r[0], r[1])
            for r in cur.execute(
                "SELECT source, target FROM relations WHERE relation_type='belongs_to'"
            ).fetchall()
        }

        # Symmetric difference = in one set but not the other.
        return len(expected.symmetric_difference(live))

    # ------------------------------------------------------------------ #
    # Normalization integrity                                            #
    # ------------------------------------------------------------------ #
    def check_normalization(self) -> dict:
        """
        normalized_name integrity.

        ERROR (gate-failing; data currently clean): missing, duplicate,
        bad format (PascalCase, no '__', no trailing '_').
        WARNING (advisory; real pre-existing drift): normalized_name does not
        match the file_path basename; orphaned files (on disk, not in DB).
        """
        # Allow leading digit for brand names that legitimately start with a number
        name_ok = _NAME_OK_RE
        conn = self.get_connection()
        cur = conn.cursor()

        missing = cur.execute(
            "SELECT COUNT(*) FROM entities WHERE normalized_name IS NULL OR normalized_name = ''"
        ).fetchone()[0]

        # Uniqueness is an ERROR for NOTE-BACKED entities (the contract that
        # was clean pre-VIGIL). Fileless intake entities (VIGIL counter-party
        # variants, 423 groups 2026-09-23 — "BNP Paribas" legal-spelling
        # variants) move to ADVISORY: their names are upstream registry
        # spellings, converging them is a curation task
        # (related_party_sync normalize-then-create), not a gate regression.
        duplicates = {
            r[0]: r[1]
            for r in cur.execute(
                "SELECT normalized_name, COUNT(*) c FROM entities "
                "WHERE file_path IS NOT NULL "
                "GROUP BY normalized_name HAVING c > 1"
            ).fetchall()
        }
        fileless_duplicate_groups = cur.execute(
            "SELECT COUNT(*) FROM (SELECT normalized_name FROM entities "
            "WHERE file_path IS NULL GROUP BY normalized_name HAVING COUNT(*) > 1)"
        ).fetchone()[0]

        bad_format = []
        file_mismatches = []  # WARNING
        for name, nn, fp, etype in positional_rows(
            cur.execute("SELECT name, normalized_name, file_path, entity_type FROM entities")
        ):
            nn = nn or ""
            # Editions follow the OCR filename convention, not the entity-
            # naming one (5 live stems legitimately break PascalCase — same
            # rationale as the filename exemption in validate_file_path).
            # Paper trial nodes follow the brief-note URL-slug convention
            # (kebab-case; paper_graph_nodes_prov_briefs_trial S2 sets
            # normalized_name = slug, matching References/Papers/<slug>.md
            # and the /references/papers/<slug> permalink), so the
            # underscore/PascalCase entity regex does not apply to them.
            if (
                nn
                and etype not in ("edition", "paper")
                and (not name_ok.match(nn) or "__" in nn or nn.endswith("_"))
            ):
                bad_format.append({"name": name, "normalized_name": nn})
            stem = Path(fp).stem if fp else ""
            if nn and stem and nn != stem:
                file_mismatches.append({"name": name, "normalized_name": nn, "file_stem": stem})

        # Orphaned files: on disk but no entity by normalized_name (WARNING)
        nn_set = {
            r[0]
            for r in self._query(
                "SELECT normalized_name FROM entities WHERE normalized_name IS NOT NULL"
            )
        }
        orphaned_files = []
        for vault in ("findata/Companies", "findata/Sectors"):
            vd = self.base_path / vault
            if not vd.exists():
                continue
            for md in vd.rglob("*.md"):
                if md.stem not in nn_set:
                    orphaned_files.append(str(md.relative_to(self.base_path)))

        return {
            "missing": missing,
            "duplicates": duplicates,
            "fileless_duplicate_groups": fileless_duplicate_groups,
            "bad_format": bad_format,
            "errors": missing + len(duplicates) + len(bad_format),
            "file_mismatches": file_mismatches,
            "orphaned_files": orphaned_files,
            "warnings": len(file_mismatches) + len(orphaned_files) + fileless_duplicate_groups,
        }

    def check_duplicate_tickers(self) -> dict:
        """
        Semantic-uniqueness check: companies sharing the same non-null ticker
        are almost always the same underlying entity recorded twice (the
        Groww/Billionbrains, IRCTC, Gujarat Gas class of bug). Treated as an
        ERROR (gate-failing) because file_path/normalized_name sync can be
        perfect while two rows still point at one listed company.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        rows = positional_rows(
            cur.execute(
                "SELECT ticker, name FROM entities "
                "WHERE entity_type = 'company' AND ticker IS NOT NULL AND ticker <> '' "
                "ORDER BY ticker, name"
            )
        )

        groups: dict[str, list[str]] = {}
        for ticker, name in rows:
            groups.setdefault(ticker, []).append(name)
        duplicates = {
            t: ns
            for t, ns in groups.items()
            if len(ns) > 1
            and not all(
                frozenset([a, b]) in self._TICKER_DUP_SUPPRESSED for a in ns for b in ns if a != b
            )
        }
        return {
            "duplicate_ticker_groups": duplicates,
            "errors": len(duplicates),
        }

    def check_note_ticker_sync(self) -> dict:
        """ERROR: a note-backed company's frontmatter ticker must equal the
        entity's ticker.

        The store is the resolved value (NSE-preferred, master-verified);
        a note that disagrees makes the ticker trail unauditable and sends
        readers to the wrong scrip. Only the frontmatter block is read, and
        only when BOTH sides are non-empty (a null on either side is
        "unknown", not a conflict). Measured 2026-12-05: 3 stale notes
        (Gujarat Energy, Shiprocket, Sandhar), all reconciled.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT name, ticker, file_path FROM entities "
            "WHERE entity_type = 'company' AND ticker IS NOT NULL AND ticker <> '' "
            "AND file_path IS NOT NULL"
        ).fetchall()
        mismatches: list[dict] = []
        for name, ticker, file_path in rows:
            p = self.base_path / file_path
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parts = text.split("---", 2)
            if len(parts) < 3 or parts[0].strip():
                continue  # no frontmatter block
            m = re.search(r"(?m)^ticker:[ \t]*['\"]?([^'\"\n#]+?)['\"]?[ \t]*(?:#.*)?$", parts[1])
            if not m:
                continue
            note_ticker = m.group(1).strip()
            if note_ticker.lower() in ("", "null", "none", "~"):
                continue  # unknown on the note side is not a conflict
            if note_ticker.lower() != ticker.lower():
                mismatches.append(
                    {"name": name, "entity": ticker, "note": note_ticker, "path": file_path}
                )
        return {"mismatches": mismatches, "errors": len(mismatches)}

    # ------------------------------------------------------------------ #
    # Confirmed-intentional ticker sharing (parent + brand-note pairs —    #
    # both notes legitimately frontmatter the same listed ticker).        #
    # Mirrors _FUZZY_SUPPRESSED: add entries here after review.           #
    # 2026-09-16: Alphabet (listed parent) + Google (brand note) — both    #
    # writer-owned notes since 2026-08-15, GOOGL by design.               #
    # ------------------------------------------------------------------ #
    _TICKER_DUP_SUPPRESSED: set[frozenset[str]] = {
        frozenset({"Alphabet", "Google"}),
        frozenset({"Forbes & Company", "Forbes and Company"}),
    }

    # --- tokenization helpers shared by the fuzzy-name check ---------------
    _STOPWORDS = {
        "the",
        "of",
        "and",
        "ltd",
        "limited",
        "private",
        "pvt",
        "india",
        "industries",
        "company",
        "corporation",
        "enterprise",
        "group",
        "holdings",
    }
    # Compiled tokenizer for _meaningful_tokens (one pass, same tokens as
    # re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()).
    _MEANINGFUL_TOKEN_RE = re.compile(r"[a-z0-9]+")

    # Generic words that are NOT distinctive on their own. A fuzzy name match
    # must share at least one token NOT in this set, so two unrelated companies
    # sharing only "life insurance" / "power gas" don't false-match.
    _GENERIC_WORDS = {
        "life",
        "insurance",
        "financial",
        "finance",
        "bank",
        "banking",
        "power",
        "gas",
        "oil",
        "energy",
        "capital",
        "markets",
        "global",
        "technologies",
        "solutions",
        "services",
        "trading",
        # Common geographic / group prefixes shared by many DISTINCT Indian
        # companies (Indian Bank vs Indian Overseas Bank; Shree Cement vs
        # Shree Digvijay Cement; Bajaj Finance vs Bajaj Housing Finance).
        "indian",
        "shree",
        "bajaj",
        "national",
        "union",
        "hospitality",
        "housing",
        "pharma",
        "overseas",
        "south",
        "north",
        "east",
        "west",
    }

    # ------------------------------------------------------------------ #
    # Fuzzy-name pairs that have been triaged and confirmed as distinct   #
    # (parent/subsidiary or genuinely separate companies).  Each entry is #
    # a frozenset of the two entity names.  Add new entries here after    #
    # reviewing a fuzzy-similarity report.                                #
    # ------------------------------------------------------------------ #
    _FUZZY_SUPPRESSED: set[frozenset[str]] = {
        frozenset({"Shree Cement", "Shree Digvijay Cement"}),
        frozenset({"PTC Industries", "PTC India"}),
        frozenset({"JTEKT India", "JTEKT"}),
        frozenset({"Sanofi India", "Sanofi"}),
        frozenset({"Hyundai Motor India", "Hyundai Motor Company"}),
        frozenset({"Carraro India", "Carraro Group"}),
        frozenset({"Colgate Palmolive India", "Colgate-Palmolive Company"}),
        frozenset({"3M India", "3M Company"}),
    }

    @staticmethod
    def _meaningful_tokens(name: str | None) -> set[str]:
        # _MEANINGFUL_TOKEN_RE yields the same tokens as the previous
        # re.sub(r"[^a-z0-9 ]", " ", ...).split() form (maximal [a-z0-9]+ runs)
        # in one pass instead of two.
        return {
            t
            for t in DatabaseIntegrityChecker._MEANINGFUL_TOKEN_RE.findall((name or "").lower())
            if t and t not in DatabaseIntegrityChecker._STOPWORDS
        }

    def _fuzzy_names_match(self, tokens_i: frozenset[str], tokens_j: frozenset[str]) -> bool:
        """Return True if two token sets represent a fuzzy-name match.

        Token sets are built as frozensets in ``check_fuzzy_duplicate_names``
        (shared via ``_meaningful_tokens``), so accept the immutable set type
        at the boundary instead of forcing a lossy copy at each call site.
        """
        shared = tokens_i & tokens_j
        # Single-token exact match (e.g. 'Hindalco' == 'Hindalco').
        if len(tokens_i) == 1 and len(tokens_j) == 1 and shared:
            return True
        # Subset match with >= 2 shared distinctive tokens.
        return bool(
            len(tokens_i) >= 2
            and len(shared) >= 2
            and (shared == tokens_i or shared == tokens_j)
            and (shared - self._GENERIC_WORDS)
        )

    @staticmethod
    def _share_ticker(ti: str | None, tj: str | None) -> bool:
        """Return True if both tickers are present and equal."""
        return bool(ti and tj and ti == tj)

    def _fuzzy_token_cache(self, rows: list) -> list[tuple[str, str | None, frozenset[str]]]:
        """Token sets memoised by name (duplicate renderings are common)
        — 2026-11-21 lint-audit split out of check_fuzzy_duplicate_names
        for the C901 budget."""
        memo: dict[str, frozenset[str]] = {}
        token_cache: list[tuple[str, str | None, frozenset[str]]] = []
        for ni, ti in rows:
            tokens = memo.get(ni)
            if tokens is None:
                tokens = frozenset(self._meaningful_tokens(ni))
                memo[ni] = tokens
            token_cache.append((ni, ti, tokens))
        return token_cache

    def _fuzzy_row_superset(self, ci: frozenset[str], postings: dict) -> frozenset[int]:
        """supersets[i] for one row: rows carrying EVERY token of `ci` —
        smallest-postings-first intersection (2026-11-21 lint-audit split)."""
        if len(ci) < 2 or not (ci - self._GENERIC_WORDS):
            # A single token (handled by the exact-set index) or a token
            # set with no distinctive token can never satisfy the rule.
            return frozenset()
        sets = sorted((postings[t] for t in ci), key=len)
        cur = set(sets[0])
        for other in sets[1:]:
            if not cur:
                break
            cur.intersection_update(other)
        return frozenset(cur)

    def _fuzzy_supersets(
        self, token_cache: list[tuple[str, str | None, frozenset[str]]]
    ) -> tuple[dict, dict, list[frozenset[int]], dict[int, list[int]]]:
        """Token indexes + the superset relation + its transpose.

        The fuzzy rule accepts a pair only when one token set is a SUBSET of
        the other and the two share >= 2 tokens, at least one of them not
        generic. So the only relation worth computing is "row j carries
        EVERY token of row i" (one set intersection over the postings):

            supersets[i] = {j : tokens(j) is a superset of tokens(i)}

        It serves both directions — supersets[i] gives the rows whose tokens
        CONTAIN tokens(i), and its transpose gives the rows whose tokens are
        CONTAINED BY tokens(i). The old scan unioned every token posting
        (every row sharing ONE token) and then re-tested each candidate,
        which cost ~3.8 s over 25,200 companies; the relation above costs
        ~0.3 s and yields exactly the matching candidates. (2026-11-21
        lint-audit split; returns by_token_set, postings, supersets,
        subset_rows.)
        """
        from collections import defaultdict

        # Two indexes over the token sets:
        #   by_token_set — rows whose token set is EXACTLY a given set
        #   postings     — token -> rows carrying it
        by_token_set: dict[frozenset[str], list[int]] = defaultdict(list)
        postings: dict[str, set[int]] = defaultdict(set)
        for idx, (_, _, tokens) in enumerate(token_cache):
            if not tokens:
                continue
            by_token_set[tokens].append(idx)
            for t in tokens:
                postings[t].add(idx)

        supersets = [self._fuzzy_row_superset(ci, postings) for _, _, ci in token_cache]

        # Transpose: rows whose token set is a subset of row i's.
        subset_rows: dict[int, list[int]] = defaultdict(list)
        for j, sj in enumerate(supersets):
            for i in sj:
                if i != j:
                    subset_rows[i].append(j)
        return by_token_set, postings, supersets, subset_rows

    def _fuzzy_collect_pairs(
        self,
        token_cache: list[tuple[str, str | None, frozenset[str]]],
        by_token_set: dict,
        supersets: list[frozenset[int]],
        subset_rows: dict[int, list[int]],
    ) -> list[dict]:
        """Scan candidate pairs per the rule, honoring _FUZZY_SUPPRESSED
        (2026-11-21 lint-audit split)."""
        pairs = []
        seen_pairs: set[frozenset[str]] = set()
        for i, (ni, ti, ci) in enumerate(token_cache):
            if not ci:
                continue
            if len(ci) == 1:
                # Single-token exact match ('Hindalco' == 'Hindalco').
                candidates = by_token_set.get(ci, ())
            else:
                candidates = set(supersets[i])
                candidates.update(subset_rows.get(i, ()))
            for j in sorted(candidates):
                if j <= i:
                    continue
                nj, tj, cj = token_cache[j]
                dominated = (
                    self._share_ticker(ti, tj) or not cj or not self._fuzzy_names_match(ci, cj)
                )
                if dominated:
                    continue
                pair_key = frozenset({ni, nj})
                if pair_key in self._FUZZY_SUPPRESSED or pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                pairs.append({"name_a": ni, "name_b": nj})
        return pairs

    def check_fuzzy_duplicate_names(self) -> dict:
        """
        Advisory (WARNING, never gate-failing): pairs of company entities whose
        NAMES suggest they may be the same underlying company recorded twice
        under different renderings — e.g. 'Hindalco' vs 'Hindalco Industries',
        'Apollo Hospitals' vs 'Apollo Hospitals Enterprise'. This catches the
        class of duplication that a strict duplicate-ticker check cannot see
        (same company filed under two different tickers, or one under a ticker
        and one unlisted).

        Not treated as an error: name similarity is genuinely ambiguous and a
        human should confirm before merging. Surfaced for review only.

        Excludes pairs that already share a ticker (those are flagged as errors
        by check_duplicate_tickers and would be double-counted here).

        Resolved pairs (triaged as distinct companies / parent-subsidiary / merged)
        are suppressed via ``_FUZZY_SUPPRESSED`` so they don't re-appear after review.
        """
        conn = self.get_connection()
        rows = positional_rows(
            conn.execute("SELECT name, ticker FROM entities WHERE entity_type = 'company'")
        )

        token_cache = self._fuzzy_token_cache(rows)
        by_token_set, _postings, supersets, subset_rows = self._fuzzy_supersets(token_cache)
        pairs = self._fuzzy_collect_pairs(token_cache, by_token_set, supersets, subset_rows)
        return {
            "fuzzy_duplicate_pairs": pairs,
            "warnings": len(pairs),
            "errors": 0,  # advisory — never gate-failing
        }

    # ------------------------------------------------------------------ #
    # Graph summary (advisory reporting — folded from helpers/graph/stats.py)
    # ------------------------------------------------------------------ #
    def check_graph_summary(self) -> dict:
        """Advisory snapshot of the graph's shape: entity counts by type,
        edge counts by type, sector-size distribution, and market-cap
        distribution. Pure reporting — no errors, never gate-failing.

        This is the structured counterpart to helpers/graph/stats.py's
        human-readable printout. stats.py now renders FROM this dict (one
        source of truth) instead of re-querying SQLite.
        """
        conn = self.get_connection()
        cur = conn.cursor()

        entity_counts = {
            r[0]: r[1]
            for r in cur.execute(
                "SELECT entity_type, COUNT(*) FROM entities GROUP BY entity_type ORDER BY 2 DESC"
            ).fetchall()
        }

        edge_counts = (
            {
                r[0]: r[1]
                for r in cur.execute(
                    "SELECT edge_type, COUNT(*) AS n FROM graph_edges "
                    "GROUP BY edge_type ORDER BY n DESC"
                ).fetchall()
            }
            if db_engine.table_exists(cur, "graph_edges", kind="table")
            else {}
        )

        # Sector-size distribution (companies per sector_classification).
        # S6: name tie-break — the legacy parity pair read different engines
        # (sqlite anchor vs duckdb canonical) and DuckDB's
        # parallel GROUP BY flips equal-count order between runs; without
        # the tie-break graph_summary.smallest/largest flip-flop the
        # golden parity.
        sector_sizes = cur.execute(
            "SELECT sector_classification, COUNT(*) AS n FROM entities "
            "WHERE entity_type='company' AND sector_classification IS NOT NULL "
            "GROUP BY sector_classification ORDER BY n DESC, sector_classification ASC"
        ).fetchall()
        sizes = [n for _, n in sector_sizes]
        if sizes:
            size_summary = {
                "sector_count": len(sector_sizes),
                "min": min(sizes),
                "median": sorted(sizes)[len(sizes) // 2],
                "max": max(sizes),
                "mean": round(sum(sizes) / len(sizes), 1),
            }
        else:
            size_summary = {
                "sector_count": 0,
                "min": 0,
                "median": 0,
                "max": 0,
                "mean": 0,
            }
        largest = [{"sector": s, "n": n} for s, n in sector_sizes[:10]]
        smallest = [{"sector": s, "n": n} for s, n in sector_sizes[-5:]]

        # Market-cap distribution (from entity_tags — the source of truth
        # since the entities.market_cap column was dropped, Bundle C2).
        cap_counts = (
            cur.execute(
                "SELECT substr(t.tag, length('market_cap/')+1) AS cap, COUNT(*) AS n "
                "FROM entities e "
                "LEFT JOIN entity_tags t ON t.entity_name = e.name "
                "AND t.tag LIKE 'market_cap/%' "
                "WHERE e.entity_type='company' "
                "GROUP BY cap ORDER BY n DESC, cap ASC"
            ).fetchall()
            if db_engine.table_exists(cur, "entity_tags", kind="table")
            else []
        )
        market_cap = [{"tier": (c or "(unset)"), "n": n} for c, n in cap_counts]

        return {
            "entity_counts": entity_counts,
            "edge_counts": edge_counts,
            "sector_size_summary": size_summary,
            "largest_sectors": largest,
            "smallest_sectors": smallest,
            "market_cap_distribution": market_cap,
            "errors": 0,
            "warnings": 0,
        }

    # ------------------------------------------------------------------ #
    # Market-cap tag conflicts (data quality)
    # ------------------------------------------------------------------ #
    def check_market_cap_conflicts(self) -> dict:
        """Entities carrying MORE THAN ONE ``market_cap/*`` tag.

        This is a genuine data error, not a style issue: the DuckDB
        materialization (``_materialise_vertices`` in helpers/graph/query.py)
        picks ``MIN(tag)`` to avoid vertex fan-out, which silently resolves
        to the alphabetically-FIRST (most-optimistic) tier. So a company
        tagged both ``large_cap`` and ``mid_cap`` shows as ``large_cap`` in
        every consumer (sector_members, the /api/graph/sector endpoint, the
        market-cap distribution). See findata_corpus_audit.md C2-FIX.

        ERROR-level: the live graph was clean as of the 2026-08-05 dedupe
        (helpers/maintenance/dedupe_market_cap_tags.py), so any nonzero value
        is a regression — a note acquired a second market_cap tag and the
        silent MIN() tiebreak is hiding the wrong value again.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "entity_tags", kind="table"):
            return {"conflicts": [], "errors": 0}

        conflicts = [
            {"entity": r[0], "tags": r[1].split(",")}
            for r in cur.execute(
                "SELECT entity_name, GROUP_CONCAT(tag, ',') "
                "FROM entity_tags WHERE tag LIKE 'market_cap/%' "
                "GROUP BY entity_name HAVING COUNT(*) > 1 "
                "ORDER BY entity_name"
            ).fetchall()
        ]
        return {"conflicts": conflicts, "errors": len(conflicts)}

    # ------------------------------------------------------------------ #
    # Edge validity-window coverage (advisory)
    # ------------------------------------------------------------------ #
    def check_derived_names(self) -> dict:
        """Dangling entity names in FK-less derived columns (S4).

        Derived cohort tables store entity names as bare ``TEXT`` with no
        foreign key, so SQLite does not stop a row from naming an entity that
        no longer exists, and ``check_*`` sections built on
        ``PRAGMA foreign_key_list`` cannot see the column at all. On
        2026-11-16 a fold left ``hidden_connections`` mixed between old and
        new spellings — 9 pairs adrift, green integrity check.

        The column registry is the one ``helpers/graph/name_dedup``
        enumerates (``derived_name_columns``), so this check and the fold
        re-point path share a single source of truth instead of drifting
        into two lists.

        ``hyper_edges.label`` is scoped to the entity-label families only —
        ``event``/``group``/``edition``/``industry``/``merger`` carry free
        text by design (2,089 live rows), and counting those as dangling
        would make the section permanently red and therefore ignored.

        ERROR severity: all nine columns measured 0 dangling on 2026-11-17,
        so a nonzero count is a real desync rather than a convention.
        Tolerates a DB without the derived tables (fresh / partial restore).
        """
        from helpers.graph.name_dedup import (  # noqa: PLC0415
            _HYPEREDGE_ENTITY_LABEL_FAMILIES,
            derived_name_columns,
        )

        conn = self.get_connection()
        cur = conn.cursor()
        try:
            columns = sorted(derived_name_columns(conn))
        except Exception:  # noqa: BLE001  # a pre-schema restore: report nothing rather than crash the gate
            return {"checked_columns": 0, "dangling": 0, "by_column": {}, "errors": 0}
        fam_list = ",".join(f"'{f}'" for f in sorted(_HYPEREDGE_ENTITY_LABEL_FAMILIES))
        by_column: dict[str, int] = {}
        for table, column in columns:
            where = f'x."{column}" IS NOT NULL'
            if table == "hyper_edges":
                where += f" AND x.edge_type IN ({fam_list})"
            by_column[f"{table}.{column}"] = cur.execute(
                f'SELECT COUNT(*) FROM "{table}" x WHERE {where} '  # noqa: S608  # table/column from the closed name_dedup registry, never input; fam_list is a module vocabulary
                f'AND NOT EXISTS (SELECT 1 FROM entities e WHERE e.name = x."{column}")'
            ).fetchone()[0]
        dangling = sum(by_column.values())
        # S2/S3: a cohort patched by a fold is not a re-derived cohort. Surface
        # it here rather than failing — 'repointed' is a legitimate state whose
        # counts may differ from a true re-derivation (41,319 vs 41,328 on
        # 2026-11-16), and the remedy is `make derive-relational-insights`.
        from helpers.graph.derive_relational_insights import (  # noqa: PLC0415
            MODE_REPOINTED,
            cohort_meta,
        )

        stale = sorted(
            t for t, (mode, *_rest) in cohort_meta(conn).items() if mode == MODE_REPOINTED
        )
        return {
            "checked_columns": len(columns),
            "dangling": dangling,
            "by_column": by_column,
            "repointed_cohorts": stale,
            "errors": dangling,
        }

    def check_concepts(self) -> dict:
        """SKOS concept hygiene (ontology_convention_stack S2): acyclicity
        of ``broader_id``, dangling references, duplicate pref_labels
        within a scheme, and schemes with no concepts.

        WARNING severity — the tables are a converged projection
        (maint-full PRE_FULL ``seed_concepts``), so a red row means the
        SOURCE state (tags / taxonomy edges / curated map) drifted, not
        that this check should gate. Tolerates a DB predating S2.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "concepts", kind="table"):
            return {"warnings": 0, "errors": 0, "skipped": 1}

        warnings = 0
        # dangling broader_id (FK-off renames)
        dangling = cur.execute(
            "SELECT COUNT(*) FROM concepts c WHERE c.broader_id IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM concepts p WHERE p.concept_id = c.broader_id)"
        ).fetchone()[0]
        warnings += dangling
        # cycles: walk the broader chain from every row (a few hundred
        # concepts — Python walk is exact and cheap)
        broader = {
            row[0]: row[1]
            for row in cur.execute(
                "SELECT concept_id, broader_id FROM concepts WHERE broader_id IS NOT NULL"
            )
        }
        cyclic = set()
        for start in broader:
            seen = set()
            node = start
            while node is not None and node in broader:
                if node in seen:
                    cyclic.add(start)
                    break
                seen.add(node)
                node = broader[node]
        warnings += len(cyclic)
        # --- lifecycle hygiene (ontology_governance S1; pre-S1 DBs skip) ---
        concept_cols = {row["name"] for row in db_engine.table_info(cur, "concepts")}
        has_mappings = db_engine.table_exists(cur, "concept_mappings", kind="table")
        mapping_cols = (
            {row["name"] for row in db_engine.table_info(cur, "concept_mappings")}
            if has_mappings
            else set()
        )
        has_lifecycle = "status" in concept_cols and "status" in mapping_cols
        # duplicate pref_label within a scheme (case-insensitive: the
        # tag-vs-entity case-variant class the seeder absorbs); among
        # ACTIVE rows only when the lifecycle column exists — duplicate
        # labels across time are the history superseding keeps.
        active_only = "WHERE status='active'" if has_lifecycle else ""
        # S4: COLLATE NOCASE is SQLite-only — DuckDB uses lower() (same
        # case-insensitive grouping for ASCII identifiers); its binder also
        # requires the grouped expression in the SELECT list.
        if db_engine.is_duckdb_conn(cur):
            label_expr = "lower(pref_label) AS pref_label"
            group_expr = "scheme_id, lower(pref_label)"
        else:
            label_expr = "scheme_id, pref_label"
            group_expr = "scheme_id, pref_label COLLATE NOCASE"
        dupes = cur.execute(
            f"SELECT COUNT(*) FROM (SELECT {label_expr} FROM concepts "  # noqa: S608 — interpolated parts are the constant active_only filter + engine branch; no user input
            f"{active_only} "
            f"GROUP BY {group_expr} HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        warnings += dupes
        # schemes with no concepts (roster drift)
        empty_schemes = cur.execute(
            "SELECT COUNT(*) FROM concept_schemes s "
            "WHERE NOT EXISTS (SELECT 1 FROM concepts c WHERE c.scheme_id = s.scheme_id)"
        ).fetchone()[0]
        warnings += empty_schemes
        active_map_superseded = hierarchy_through_superseded = dangling_candidates = 0
        if has_lifecycle:
            # active mappings whose either side resolves to a superseded concept
            active_map_superseded = cur.execute(
                "SELECT COUNT(*) FROM concept_mappings m "
                "JOIN concepts cs ON cs.scheme_id=m.source_scheme "
                "AND cs.concept_code=m.source_concept "
                "JOIN concepts ct ON ct.scheme_id=m.target_scheme "
                "AND ct.concept_code=m.target_concept "
                "WHERE m.status='active' "
                "AND (cs.status='superseded' OR ct.status='superseded')"
            ).fetchone()[0]
            warnings += active_map_superseded
            # active concepts whose broader is superseded (closure routes
            # through a retired node — subtree() would drop the branch)
            hierarchy_through_superseded = cur.execute(
                "SELECT COUNT(*) FROM concepts c JOIN concepts p "
                "ON p.concept_id=c.broader_id "
                "WHERE c.status='active' AND p.status='superseded'"
            ).fetchone()[0]
            warnings += hierarchy_through_superseded
            # candidate mappings referencing a concept that does not exist
            # (stale suggestions — their target was renamed/absorbed away)
            dangling_candidates = cur.execute(
                "SELECT COUNT(*) FROM concept_mappings m WHERE m.status='candidate' AND ("
                "NOT EXISTS (SELECT 1 FROM concepts c WHERE c.scheme_id=m.source_scheme "
                "AND c.concept_code=m.source_concept) "
                "OR NOT EXISTS (SELECT 1 FROM concepts c WHERE c.scheme_id=m.target_scheme "
                "AND c.concept_code=m.target_concept))"
            ).fetchone()[0]
            warnings += dangling_candidates
        return {
            "dangling_broader": dangling,
            "cycles": len(cyclic),
            "duplicate_pref_labels": dupes,
            "empty_schemes": empty_schemes,
            "active_mappings_to_superseded": active_map_superseded,
            "hierarchy_through_superseded": hierarchy_through_superseded,
            "dangling_candidates": dangling_candidates,
            "warnings": warnings,
            "errors": 0,
        }

    def check_cin_nic2008(self) -> dict:
        """cin_nic5 vintage warnings against the vendored NIC-2008 table (S4).

        post-2008 vintage + code absent from nic2008 = data-quality warn
        (the ROC minted a code the table should know); pre-2008 vintage =
        vintage-labeled warn (NIC-87/98/2004 legacy series — D-O6: never
        false-joined, only labeled). Tolerates a DB predating the arc
        (no nic2008 table or facet columns -> skipped).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        has_nic = db_engine.table_exists(cur, "nic2008")
        cols = {row["name"] for row in db_engine.table_info(cur, "entities")}
        if not has_nic or not {"cin_nic5", "cin_year"} <= cols:
            return {"warnings": 0, "errors": 0, "skipped": 1}
        codes = {row[0] for row in cur.execute("SELECT subclass FROM nic2008")}
        absent_post2008 = []
        vintage_pre2008 = 0
        native = 0
        for name, nic5, year in cur.execute(
            "SELECT name, cin_nic5, cin_year FROM entities WHERE cin_nic5 IS NOT NULL"
        ):
            try:
                yr = int(str(year)[:4]) if year else 0
            except ValueError:
                yr = 0
            if nic5 in codes:
                native += 1
            elif yr >= 2008:
                absent_post2008.append((name, nic5, yr))
            else:
                vintage_pre2008 += 1
        return {
            "native_codes": native,
            "absent_post2008": len(absent_post2008),
            "vintage_pre2008": vintage_pre2008,
            "sample_absent": [f"{n} ({c}, {y})" for n, c, y in absent_post2008[:5]],
            "warnings": len(absent_post2008) + vintage_pre2008,
            "errors": 0,
        }

    def check_identifiers(self) -> dict:  # noqa: C901  # one validation ladder per facet family (parse → facets → cross-checks → registry), mirroring check_provenance_coverage's shape
        """Identifier hygiene (ontology_convention_stack S3): CIN format +
        facet drift on entities, tag/ticker cross-checks, and the
        entity_identifiers registry.

        WARNING severity by design (memo §6.6): MCA legacy values
        (unknown ROC/ownership codes, pre-2008 NIC vintages) parse fine
        and are a census signal, not gate failures; the PRE_FULL
        ``identifiers`` converger (backfill_identifiers.py) refreshes
        drifted facets. Tolerates a DB predating S3 (facet columns or
        registry table absent → skipped).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        cols = {row["name"] for row in db_engine.table_info(cur, "entities")}
        if (
            not {
                "cin",
                "cin_listing",
                "cin_nic5",
                "cin_state",
                "cin_year",
                "cin_ownership",
            }
            <= cols
        ):
            return {"warnings": 0, "errors": 0, "skipped": 1}

        from helpers.core.cin import ROC_STATES, parse_cin

        # geography is country-level (geography/india), so any attested
        # ROC state ⇒ an india tag is expected on the entity.
        india_entities: set[str] | None = None
        if db_engine.table_exists(cur, "entity_tags", kind="table"):
            india_entities = {
                row[0]
                for row in cur.execute(
                    "SELECT entity_name FROM entity_tags WHERE tag='geography/india'"
                )
            }

        malformed = 0
        facet_drift = 0
        listed_without_ticker = 0
        ticker_without_listing = 0
        state_geography_mismatch = 0
        warning_kinds: dict[str, int] = {}
        rows = cur.execute(
            "SELECT name, ticker, cin, cin_listing, cin_nic5, cin_state, cin_year, "
            "cin_ownership FROM entities WHERE cin IS NOT NULL AND TRIM(cin) <> ''"
        ).fetchall()
        for name, ticker, cin, listing, nic5, state, year, ownership in rows:
            p = parse_cin(cin)
            if not p.ok:
                malformed += 1
                continue
            for w in p.warnings:
                kind = w.split(":", 1)[0]
                warning_kinds[kind] = warning_kinds.get(kind, 0) + 1
            if (listing, nic5, state, year, ownership) != (
                p.listing,
                p.nic5,
                p.state,
                p.year,
                p.ownership,
            ):
                facet_drift += 1
            if listing == "L" and not (ticker or "").strip():
                listed_without_ticker += 1
            if (ticker or "").strip() and listing is not None and listing != "L":
                ticker_without_listing += 1
            if p.state in ROC_STATES and india_entities is not None and name not in india_entities:
                state_geography_mismatch += 1

        registry: dict[str, int] = {}
        if not db_engine.table_exists(cur, "entity_identifiers", kind="table"):
            registry["skipped"] = 1
        else:
            registry["rows"] = cur.execute("SELECT COUNT(*) FROM entity_identifiers").fetchone()[0]
            registry["dangling_entity"] = cur.execute(
                "SELECT COUNT(*) FROM entity_identifiers i WHERE NOT EXISTS "
                "(SELECT 1 FROM entities e WHERE e.name = i.entity_name)"
            ).fetchone()[0]
            registry["window_inversion"] = cur.execute(
                "SELECT COUNT(*) FROM entity_identifiers WHERE valid_from IS NOT NULL "
                "AND valid_to IS NOT NULL AND valid_from > valid_to"
            ).fetchone()[0]
            registry.update(_registry_hygiene(cur))

        warnings = (
            malformed
            + facet_drift
            + sum(warning_kinds.values())
            + listed_without_ticker
            + ticker_without_listing
            + state_geography_mismatch
            + registry.get("dangling_entity", 0)
            + registry.get("window_inversion", 0)
            + registry.get("format_errors", 0)
            + registry.get("window_overlap", 0)
            + registry.get("null_hygiene", 0)
        )
        return {
            "cin_entities": len(rows),
            "malformed_cin": malformed,
            "facet_drift": facet_drift,
            "warning_kinds": warning_kinds,
            "listed_without_ticker": listed_without_ticker,
            "ticker_without_listing": ticker_without_listing,
            "state_geography_mismatch": state_geography_mismatch,
            # informational: cin_nic5 -> nic2008 concept scheme is a
            # deferred own slice, so NIC codes are not cross-checked yet.
            "nic5_crosscheck": "deferred (nic2008 scheme lands in a later slice)",
            "registry": registry,
            "warnings": warnings,
            "errors": 0,
        }

    def check_provenance_coverage(self) -> dict:
        """Row-level provenance coverage: agent_id + source_tier fill per fact table.

        WARNING severity by design (ontology_convention_stack S1): rows
        land un-converged between maint-full runs — the PRE_FULL
        ``backfill_row_provenance`` converger closes the gap — and
        unmapped source_ref prefixes are a census signal, not a gate
        failure. The check exists to make coverage drift visible each
        ``make qa``, the same role ``check_validity_window`` plays for
        temporal coverage. Tolerates a DB predating S1 (no columns →
        reported as skipped zeros).
        """
        conn = self.get_connection()
        cur = conn.cursor()
        fact_tables = (
            "graph_edges",
            "events",
            "quotes",
            "company_metrics",
            "hyper_edges",
        )
        by_table: dict[str, dict[str, int]] = {}
        unmapped_total = 0
        unmapped_prefixes: dict[str, list[tuple[str, int]]] = {}
        for table in fact_tables:
            if not db_engine.table_exists(cur, table):
                by_table[table] = {"total": 0, "unmapped": 0, "skipped": 1}
                continue
            cols = {row["name"] for row in db_engine.table_info(cur, table)}
            if not {"agent_id", "source_tier"} <= cols:
                by_table[table] = {"total": 0, "unmapped": 0, "skipped": 1}
                continue
            total, no_agent, no_tier = cur.execute(
                f"SELECT COUNT(*), COALESCE(SUM(agent_id IS NULL), 0), "  # noqa: S608  # table from the in-repo fact-table tuple
                f"COALESCE(SUM(source_tier IS NULL), 0) FROM {table}"
            ).fetchone()
            unmapped = max(no_agent, no_tier)
            by_table[table] = {"total": total, "unmapped": unmapped, "skipped": 0}
            unmapped_total += unmapped
            if unmapped:
                unmapped_prefixes[table] = [
                    (row[0], row[1])
                    for row in cur.execute(
                        f"SELECT substr(source_ref, 1, instr(source_ref || ':', ':') - 1), "  # noqa: S608  # table from the in-repo fact-table tuple; LIMIT literal 5
                        f"COUNT(*) FROM {table} "
                        f"WHERE agent_id IS NULL AND source_ref IS NOT NULL "
                        f"GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
                    )
                ]
        return {
            "by_table": by_table,
            "unmapped_prefixes": unmapped_prefixes,
            "unmapped_total": unmapped_total,
            "warnings": unmapped_total,
            "errors": 0,
        }

    def check_validity_window(self) -> dict:
        """Per-edge-type coverage of ``valid_from`` / ``valid_to`` on
        ``graph_edges``.

        A missing ``valid_from`` is often LEGITIMATE (dateless prose,
        undated JVs, structural edges like ``part_of`` that have no time
        dimension), so this is WARNING-level — it never fails the gate. Its
        purpose is to surface coverage drift over time: the
        findata_corpus_audit H2 residual (acquired edges missing valid_from)
        quietly drifted from 7 back up to 21 between audits because nothing
        tracked it. This check makes that drift visible each ``make qa``.

        The ``warnings`` count sums missing ``valid_from`` across the
        "should-be-dated" M&A edge types (``acquired``, ``subsidiary_of``) —
        the ones where a date almost always exists somewhere in the source
        and a gap is most likely a salvage opportunity, not a genuine
        dateless event.
        """
        conn = self.get_connection()
        cur = conn.cursor()
        if not db_engine.table_exists(cur, "graph_edges", kind="table"):
            return {"by_type": {}, "warnings": 0, "errors": 0}

        # Edge types where a missing date is most likely salvageable
        # (acquisitions / corporate actions almost always have a date in
        # the source prose, even if the extractor didn't capture it).
        _SHOULD_BE_DATED = ("acquired", "subsidiary_of")

        by_type = {}
        warning_total = 0
        for etype, total, with_from, with_to in cur.execute(
            # S4: typed DATE columns on DuckDB cannot hold '' — the <> ''
            # guards are SQLite-only; IS NOT NULL alone is equivalent there.
            "SELECT edge_type, COUNT(*), "
            "SUM(CASE WHEN valid_from IS NOT NULL"
            + (" AND valid_from <> ''" if not db_engine.is_duckdb_conn(cur) else "")
            + "         THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN valid_to IS NOT NULL"
            + (" AND valid_to <> ''" if not db_engine.is_duckdb_conn(cur) else "")
            + "         THEN 1 ELSE 0 END) "
            "FROM graph_edges GROUP BY edge_type ORDER BY edge_type"
        ).fetchall():
            missing_from = total - with_from
            by_type[etype] = {
                "total": total,
                "with_valid_from": with_from,
                "missing_valid_from": missing_from,
                "with_valid_to": with_to,
            }
            if etype in _SHOULD_BE_DATED:
                warning_total += missing_from
        # 2026-12-05: an RPT row that still carries its filing period in
        # properties but has no valid_from was re-minted undated — the
        # 2026-11-11 entity-subject replay wiped 33,631 dated rows exactly
        # this way and nothing surfaced it. Re-datable with
        # helpers/maintenance/date_edges.py --apply.
        try:
            undated_rpt = (
                cur.execute(
                    "SELECT COUNT(*) FROM graph_edges WHERE valid_from IS NULL "
                    "AND source_ref LIKE 'vigil:rpt:%' "
                    "AND CAST(properties AS VARCHAR) LIKE '%period_end%'"
                ).fetchone()[0]
                or 0
            )
        except Exception:  # noqa: BLE001  # pre-provenance fixture store: no source_ref/properties columns
            undated_rpt = 0
        return {
            "by_type": by_type,
            "undated_rpt_rows": undated_rpt,
            "warnings": warning_total + undated_rpt,
            "errors": 0,
        }

    def check_index_prune_plan(self) -> dict:
        """ADVISORY: would `derive_indices --prune-absent` actually write anything?

        Guards the same class of defect as the gc_embed_cache dead-row report:
        a plan of N candidates that the writer silently skips, or closes with no
        date, looks identical to a successful prune from the CLI rowcount alone.
        Read-only — it re-derives the plan via
        :func:`helpers.graph.derive_indices.plan_close` against the current
        sidecar, then classifies each candidate by the `valid_to` already on
        the row. Warnings never fail a gate (`exit_code` counts errors only).
        """
        try:
            from helpers.graph.derive_indices import (  # noqa: E402
                DEFAULT_MAX_CLOSE,
                audit_prune_plan,
                load_constituents,
                plan_close,
                plan_revival,
            )

            constituents = load_constituents()
            candidates = plan_close(constituents, conn=self.get_connection())
            audit = audit_prune_plan(candidates, conn=self.get_connection())
        except Exception as exc:  # noqa: BLE001 — advisory, never a gate
            return {
                "warnings": 1,
                "errors": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }

        revival = 0
        try:
            revival = len(plan_revival(constituents, conn=self.get_connection()))
        except Exception:  # noqa: BLE001,S110 — a dead revival lane is not fatal
            revival = 0

        by_index = dict(audit.by_index)
        if len(audit.by_index) > 12:
            by_index = dict(sorted(audit.by_index.items(), key=lambda kv: (-kv[1][0], kv[0]))[:12])
        warnings = list(audit.warnings)
        if revival:
            warnings.append(
                f"{revival} closed listed_on_index edge(s) are asserted by the current "
                "sidecar but reopen_current has no CLI caller — they stay closed"
            )
        return {
            "candidates": audit.candidates,
            "would_write": audit.would_write,
            "already_closed": audit.already_closed,
            "dateless": audit.dateless,
            "by_date": dict(audit.by_date),
            "by_index": by_index,
            "revival": revival,
            "max_close": DEFAULT_MAX_CLOSE,
            "warnings": warnings,
            "errors": 0,
        }

    # ------------------------------------------------------------------ #
    # Cross-store cache consistency (DuckDB cache vs SQLite source-of-truth)
    # ------------------------------------------------------------------ #
    def check_db_meta(self) -> dict:
        """P0: verify db_meta.generation exists + user_version == expected.

        Errors:
          - missing db_meta table or generation row (needs migration)
          - non-integer generation
          - PRAGMA user_version != EXPECTED_USER_VERSION (7)
          - schema_version in db_meta != helpers.core.db.EXPECTED_SCHEMA_VERSION
        """
        conn = self.get_connection()
        errors = 0
        reasons: list[str] = []
        # db_meta existence
        has_meta = db_engine.table_exists(conn, "db_meta")
        if not has_meta:
            return {
                "errors": 1,
                "warnings": 0,
                "reasons": ["db_meta table missing (run ensure_db_meta migration)"],
            }
        row = conn.execute("SELECT value FROM db_meta WHERE key='generation'").fetchone()
        if row is None or row[0] is None:
            errors += 1
            reasons.append("db_meta.generation missing")
        else:
            try:
                int(row[0])
            except ValueError, TypeError:
                errors += 1
                reasons.append(f"generation not an int: {row[0]!r}")
        # user_version
        try:
            from helpers.core.db import EXPECTED_USER_VERSION

            uv = db_engine.schema_version(conn)
            # schema_version returns None when db_meta is absent (both
            # engines) — that is a version mismatch, not a crash.
            if uv is None or int(uv) != EXPECTED_USER_VERSION:
                errors += 1
                reasons.append(f"user_version {uv} != expected {EXPECTED_USER_VERSION}")
        except Exception as e:
            errors += 1
            reasons.append(f"user_version check failed: {e}")
        # schema_version mirror (advisory but treated as error if drift)
        try:
            from helpers.core.db import EXPECTED_SCHEMA_VERSION

            r2 = conn.execute("SELECT value FROM db_meta WHERE key='schema_version'").fetchone()
            if r2 is None or r2[0] != EXPECTED_SCHEMA_VERSION:
                errors += 1
                reasons.append(
                    f"db_meta.schema_version {r2[0] if r2 else None!r} != {EXPECTED_SCHEMA_VERSION!r}"
                )
        except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
            pass
        return {
            "errors": errors,
            "warnings": 0,
            "reasons": reasons,
            "generation": row[0] if row else None,
        }

    def check_cache_consistency(self) -> dict:
        """Reconcile the DuckDB materialized graph cache
        (``memory/graph.duckdb``) against SQLite.

        The DuckDB file is a read-derived cache of SQLite; after any SQLite
        writer (``parse_newsletter --apply``, ``derive-relations``) the cache
        goes stale and must be refreshed via ``make graph-rebuild`` or the
        Refresh button. There is no auto-detection (see doc/design/graph_design.md
        §18) — THIS check is the programmatic staleness detector, comple-
        menting the UI's Refresh button.

        Checks (only when the cache file is present):
          - schema_version drift: ``_build_meta.schema_version`` in the cache
            vs ``helpers.graph.query._SCHEMA_VERSION`` in the code. A mismatch
            means the materialization SHAPE changed and the cache would serve
            a structurally-wrong graph. ERROR.
          - row-count reconciliation: for each materialized table (v_node,
            each e_* in EDGE_REGISTRY, e_belongs_to, e_exposed_to), compare
            the DuckDB row count to the equivalent SQLite count. A mismatch
            means the cache is stale (a SQLite write happened without a
            rebuild). ERROR.

        DuckDB-optional: if the cache file is absent, or the duckdb extension
        can't be loaded, the check returns ``{skipped: True, ...}`` as a
        WARNING (not an error) — the app rebuilds on demand, and CI may run
        without DuckDB installed. The gate only fails on a PRESENT-but-drifted
        cache. ``duckdb`` is imported lazily here so the checker's SQLite-only
        checks (and tests) don't gain a hard DuckDB dependency.
        """
        duckdb_path = self.base_path / "memory" / "graph.duckdb"
        if not duckdb_path.exists():
            return {
                "skipped": True,
                "reason": "cache file absent",
                "errors": 0,
                "warnings": 1,
            }

        from importlib.util import find_spec

        if find_spec("duckdb") is None:
            return {
                "skipped": True,
                "reason": "duckdb not installed",
                "errors": 0,
                "warnings": 1,
            }

        try:
            from helpers.misc.duckdb_lock import open_read_only

            # Slice B funnel: wire-routes when the store is served (the
            # resident quack server holds the live inode; its reader path
            # is the wire attach, and a raw file-mode open then collides
            # with the server's lock — "cache unreadable" was really
            # "unroutable"). Unserved: the shared-lock + retry ladder.
            con = open_read_only(duckdb_path)
        except Exception as e:
            # Corrupted / unreadable cache — treat as a drift ERROR (the
            # app would also fail to read it). Fresh-rebuild fixes it.
            return {
                "skipped": False,
                "errors": 1,
                "warnings": 0,
                "row_mismatches": [],
                "reason": f"cache unreadable: {e}",
            }

        try:
            return self._reconcile_cache(con)
        finally:
            con.close()

    def _expected_projected_count(self, etype: str) -> int:
        """SQLite-side expectation for a PROJECTED edge table.

        ``e_belongs``/``e_has`` are built from the canonical sector
        hyperedges (part_of/has_company retirement, 2026-10-19), so their
        row count tracks incidences, not ``graph_edges``. Both projected
        directions have exactly one row per incidence.

        Falls back to the legacy ``graph_edges`` count when the incidence
        store is absent (a pre-retirement restore, where the dyads are the
        only source and the cache is still built from them).
        """
        conn = self.get_connection()
        if not db_engine.table_exists(conn, "hyper_incidences", kind="table"):
            return conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type=?", (etype,)
            ).fetchone()[0]
        return conn.execute(
            "SELECT COUNT(*) FROM hyper_incidences hi "
            "JOIN hyper_edges he ON he.id = hi.edge_id WHERE he.edge_type='sector'"
        ).fetchone()[0]

    def _expected_edge_count(self, etype: str, spec: dict) -> int:
        """SQLite-side expectation for a materialized edge table.

        Raw ``graph_edges`` count — EXCEPT for specs carrying kind
        keys: the materializer (``helpers/graph/query.py::
        _materialise_edges``) filters BOTH endpoints to those entity
        kinds, so rows with out-of-family endpoints (e.g. person-typed
        subsidiary parents) live in SQLite but are ABSENT from the
        mirror by design. The expectation must apply the same filter or
        every such row reads as cache staleness.

        Two spec shapes carry kinds, and both filter the same way the
        CTAS does: plural ``src_kinds``/``dst_kinds`` (VIGIL relation
        lanes, 2026-09-22) and the singular ``src_kind``/``dst_kind``
        of the registry default branch (2026-11-03: 5 institution-
        endpoint ``same_group`` rows made the cache check fail on a
        freshly rebuilt cache). ``invested_in`` is special-cased in the
        materializer to admit company/person holders despite its
        singular institution src_kind, so its expectation keeps those
        materializer kind sets too.
        """
        conn = self.get_connection()
        if etype == "invested_in":
            src_kinds = "institution,company,person"
            dst_kinds = "company"
        else:
            src_kinds = spec.get("src_kinds") or spec.get("src_kind")
            dst_kinds = spec.get("dst_kinds") or spec.get("dst_kind")
        if not src_kinds or not dst_kinds:
            return conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type=?", (etype,)
            ).fetchone()[0]
        sk = ", ".join(f"'{k.strip()}'" for k in src_kinds.split(","))
        dk = ", ".join(f"'{k.strip()}'" for k in dst_kinds.split(","))
        return conn.execute(
            "SELECT COUNT(*) FROM graph_edges e "  # noqa: S608  kinds from the EDGE_REGISTRY spec, not user input
            "JOIN entities es ON es.name = e.source "
            "JOIN entities et ON et.name = e.target "
            f"WHERE e.edge_type=? AND es.entity_type IN ({sk}) "
            f"AND et.entity_type IN ({dk})",
            (etype,),
        ).fetchone()[0]

    def _expected_edge_counts(self, specs: dict[str, dict]) -> dict[str, int]:
        """Batched counterpart of :meth:`_expected_edge_count` (S7,
        sql_read_path_followups_2026_12_12): one GROUP BY covers every
        plain edge_type and one query per DISTINCT (src,dst) kind pair
        covers the kind-filtered ones — instead of one query per edge type
        (11 lookups ≈ 193 ms on the live store). Counts are identical to
        the per-type method; entities.name is keyed so the joins cannot
        fan out. etypes with zero rows are absent from the dict — callers
        read ``.get(etype, 0)``.
        """
        conn = self.get_connection()
        plain: list[str] = []
        pairs: dict[tuple[str, str], list[str]] = {}
        for etype, spec in specs.items():
            if etype == "invested_in":
                sk, dk = "institution,company,person", "company"
            else:
                sk = spec.get("src_kinds") or spec.get("src_kind") or ""
                dk = spec.get("dst_kinds") or spec.get("dst_kind") or ""
            if not sk or not dk:
                plain.append(etype)
            else:
                pairs.setdefault((sk, dk), []).append(etype)
        out: dict[str, int] = {}
        if plain:
            ph = ", ".join("?" * len(plain))
            rows = positional_rows(
                conn.execute(
                    f"SELECT edge_type, COUNT(*) FROM graph_edges "  # noqa: S608  `?` placeholders only
                    f"WHERE edge_type IN ({ph}) GROUP BY edge_type",
                    plain,
                )
            )
            out.update({r[0]: r[1] for r in rows})
        for (sk, dk), etypes in pairs.items():
            skl = ", ".join(f"'{k.strip()}'" for k in sk.split(","))
            dkl = ", ".join(f"'{k.strip()}'" for k in dk.split(","))
            ph = ", ".join("?" * len(etypes))
            rows = positional_rows(
                conn.execute(
                    "SELECT e.edge_type, COUNT(*) FROM graph_edges e "  # noqa: S608  kinds from the EDGE_REGISTRY spec, not user input
                    "JOIN entities es ON es.name = e.source "
                    "JOIN entities et ON et.name = e.target "
                    f"WHERE e.edge_type IN ({ph}) "
                    f"AND es.entity_type IN ({skl}) AND et.entity_type IN ({dkl}) "
                    "GROUP BY e.edge_type",
                    etypes,
                )
            )
            out.update({r[0]: r[1] for r in rows})
        return out

    def _expected_comention_count(self) -> int:
        """SQLite-side expectation for the ``e_comention`` compatibility
        projection (S5 co_mentioned_in retirement, 2026-11-07).

        The dyads are retired from ``graph_edges`` (9,638 → 0 rows); the
        cache table is projected from the canonical edition family
        (newsletter co-mentions ∪ quote participation) — ONE aggregated
        row per unordered company pair sharing ≥1 edition
        (``helpers/graph/query.py::_materialise_co_mention``). The
        expectation must mirror that projection or the projection
        itself reads as cache staleness (e_comention duckdb=11315 vs
        sqlite=0 was exactly that false positive).

        Absent hyper store → 0: the materializer's absent-store posture
        is an empty table, so the expectation must be empty too (the
        sector projection falls back to dyads instead because ITS cache
        build does; this one does not).
        """
        conn = self.get_connection()
        if not db_engine.table_exists(conn, "hyper_incidences", kind="table"):
            return 0
        return conn.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT DISTINCT hi1.entity_name AS a, hi2.entity_name AS b"
            "  FROM hyper_edges he"
            "  JOIN hyper_incidences hi1 ON hi1.edge_id = he.id"
            "  JOIN hyper_incidences hi2 ON hi2.edge_id = he.id"
            "   AND hi2.entity_name > hi1.entity_name"
            "  JOIN entities ea ON ea.name = hi1.entity_name"
            "   AND ea.entity_type = 'company'"
            "  JOIN entities eb ON eb.name = hi2.entity_name"
            "   AND eb.entity_type = 'company'"
            "  WHERE he.edge_type = 'edition'"
            ")"
        ).fetchone()[0]

    def _reconcile_cache(self, duck_con) -> dict:  # noqa: C901
        """Compare the open DuckDB connection against SQLite. Factored out
        of check_cache_consistency for testability (a test can pass a fake
        DuckDB connection without touching the filesystem)."""
        from helpers.graph.query import _SCHEMA_VERSION, EDGE_REGISTRY

        warnings = 0
        # --- schema_version drift (ERROR) ---
        try:
            r = duck_con.execute(
                "SELECT value FROM _build_meta WHERE key='schema_version'"
            ).fetchone()
            cache_sv = r[0] if r else None
        except Exception:
            cache_sv = None  # no _build_meta table → cold/invalid cache
        sv_drift = 1 if cache_sv != _SCHEMA_VERSION else 0

        # --- row-count reconciliation (ERROR) ---
        # For each materialized edge table, the DuckDB count must equal the
        # SQLite count for that edge_type. v_node must equal the count of
        # the 5 entity kinds. We attach SQLite read-only to the SAME DuckDB
        # connection so both stores are queryable in one SQL statement.
        try:
            duck_con.execute(f"ATTACH '{self.db_path}' AS fin (TYPE sqlite, READ_ONLY);")
        except Exception:  # noqa: S110  # best-effort; ignore failure (cleanup/optional read)
            # Already attached (e.g. warm cache opened by connect()) — fine.
            pass

        mismatches: list = []

        # v_node: one row per entity of the modeled kinds (the same list as
        # _materialise_vertices in helpers/graph/query.py — currently 6,
        # editions joined via okf_activation P).
        try:
            duck_n = duck_con.execute("SELECT COUNT(*) FROM v_node").fetchone()[0]
        except Exception:
            duck_n = None
        sqlite_n = (
            self.get_connection()
            .execute(
                "SELECT COUNT(*) FROM entities WHERE entity_type IN "
                "('company','sector','super_sector','sub_sector','theme','edition',"
                "'institution','country','exchange','index','person')"
            )
            .fetchone()[0]
        )
        if duck_n is None or duck_n != sqlite_n:
            mismatches.append({"table": "v_node", "duckdb": duck_n, "sqlite": sqlite_n})

        # Each EDGE_REGISTRY edge table: DuckDB e_<x> count vs SQLite
        # graph_edges WHERE edge_type='<key>'. Expectations are batched
        # (S7, sql_read_path_followups_2026_12_12): one GROUP BY + one
        # query per distinct kind pair, not one lookup per edge type.
        ge_present = db_engine.table_exists(self.get_connection(), "graph_edges")
        expected_edge_counts = self._expected_edge_counts(EDGE_REGISTRY) if ge_present else {}
        for etype, spec in EDGE_REGISTRY.items():
            try:
                dn = duck_con.execute(
                    f"SELECT COUNT(*) FROM {spec['table']}"  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
                ).fetchone()[0]
            except Exception:
                dn = None
            sn = (
                self._expected_projected_count(etype)
                if etype in _PROJECTED_MEMBERSHIP_TYPES
                else (
                    self._expected_comention_count()
                    if etype == "co_mentioned_in"
                    else expected_edge_counts.get(etype, 0)
                )
            )
            if dn is None or dn != sn:
                mismatches.append(
                    {
                        "table": spec["table"],
                        "edge_type": etype,
                        "duckdb": dn,
                        "sqlite": sn,
                    }
                )

        # e_belongs_to + e_exposed_to (declared outside EDGE_REGISTRY).
        for tbl, etype in (
            ("e_belongs_to", "belongs_to"),
            ("e_exposed_to", "exposed_to"),
        ):
            try:
                dn = duck_con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            except Exception:
                dn = None
            sn = (
                self.get_connection()
                .execute("SELECT COUNT(*) FROM graph_edges WHERE edge_type=?", (etype,))
                .fetchone()[0]
                if ge_present
                else 0
            )
            if dn is None or dn != sn:
                mismatches.append({"table": tbl, "edge_type": etype, "duckdb": dn, "sqlite": sn})

        errors = sv_drift + len(mismatches)
        return {
            "skipped": False,
            "schema_version": cache_sv,
            "expected_schema_version": _SCHEMA_VERSION,
            "schema_version_drift": sv_drift,
            "row_mismatches": mismatches,
            "errors": errors,
            "warnings": warnings,
        }

    def _query(self, sql: str):
        conn = self.get_connection()
        return positional_rows(conn.execute(sql))

    @staticmethod
    def _path_exempt(
        entity_type: str,
        ticker: str | None,
        name: str,
        rel_homed: set[str],
        sector_homed: set[str] | None = None,
    ) -> bool:
        """Fileless-but-valid classes (rationale: exemption comment in check_integrity)."""
        return bool(
            entity_type
            in ("sub_sector", "theme", "institution", "country", "exchange", "index", "person")
            or (entity_type == "company" and ticker)
            or name in rel_homed
            or (entity_type == "company" and sector_homed is not None and name in sector_homed)
        )

    def check_integrity(self) -> dict:  # noqa: C901
        """
        Perform comprehensive integrity check
        Returns dictionary with detailed results
        """
        print("🔍 Starting Database Integrity Check...")
        print(f"📊 Database: {self.db_path}")
        print(f"📁 Base Path: {self.base_path}")
        print()

        entities = self.get_all_entities()

        results = {
            "timestamp": datetime.now().isoformat(),
            "total_entities": len(entities),
            "valid_entities": 0,
            "invalid_entities": 0,
            "missing_file_paths": 0,
            "file_not_found": 0,
            "invalid_structure": 0,
            "invalid_filename": 0,
            "by_entity_type": {},
            "invalid_entities_list": [],
            "summary": {},
        }

        # Initialize entity type counters
        for entity in entities:
            entity_type = entity["entity_type"]
            if entity_type not in results["by_entity_type"]:
                results["by_entity_type"][entity_type] = {
                    "total": 0,
                    "valid": 0,
                    "invalid": 0,
                    "missing_paths": 0,
                }

        # related_party_groups_vigil (2026-09-22): ~25K counter-party
        # companies carry no note and no ticker — their home is a RELATION
        # (subsidiary_of/same_group/jv_with/supplier_to/rated_by), not a
        # file. Bulk-load the relation-homed name set once; membership
        # makes such a company valid-without-note below. The junk
        # signature (no path, no ticker, NO relation) stays invalid.
        _cur_h = self.get_connection().cursor()
        if not db_engine.table_exists(_cur_h, "relations", kind="any"):
            _rel_homed = set()  # fresh/partial DB (test fixtures): no relation homes
        else:
            _rel_homed = {
                row[0]
                for row in positional_rows(
                    _cur_h.execute(
                        "SELECT DISTINCT source FROM relations UNION SELECT DISTINCT target FROM relations"  # noqa: S608  # fixed projection, no interpolation
                    )
                )
            }

        # Sector-homed companies (2026-11-13 orphan homing): a company whose
        # home is a SECTOR hyperedge incidence (hyper_incidences ⨝ hyper_edges
        # with edge_type='sector') carries no note and no ticker — its home is
        # the incidence, not a file. Same fileless class as the relation-homed
        # companies above; mirrors check_orphan_companies, which already treats
        # sector incidence as the canonical company home.
        if not (
            db_engine.table_exists(_cur_h, "hyper_edges")
            and db_engine.table_exists(_cur_h, "hyper_incidences")
        ):
            _sector_homed = set()  # fresh/partial DB (test fixtures): no sector homes
        else:
            _sector_homed = {
                row[0]
                for row in positional_rows(
                    _cur_h.execute(
                        "SELECT DISTINCT hi.entity_name FROM hyper_incidences hi "
                        "JOIN hyper_edges he ON he.id = hi.edge_id WHERE he.edge_type='sector'"  # noqa: S608  # fixed projection, no interpolation
                    )
                )
            }
        print("📋 Analyzing entities...")
        for i, entity in enumerate(entities, 1):
            if i % 100 == 0:
                print(f"   Processed {i}/{len(entities)} entities...")

            entity_type = entity["entity_type"]
            results["by_entity_type"][entity_type]["total"] += 1

            file_path = entity.get("file_path", "")
            normalized_name = entity.get("normalized_name", "")

            # Bundle M4: sub_sectors are intra-sector facets (e.g. "Iron and
            # Steel", "Airlines") with no dedicated note — file_path is
            # legitimately NULL by design. They are valid without a path, so
            # they don't count against missing_file_paths / validation_rate.
            # companies and sectors are expected to have notes.
            # D4: theme entities are cross-sector nodes (China+1, PLI, ...) that
            # are likewise legitimately fileless — they have no backing note
            # (membership is via the exposed_to edge, not a markdown file). So
            # they share the sub_sector exemption.
            # Country layer C1: country + exchange entities are bare structural
            # rows (home_country / listed_in endpoints, derived from exchange
            # tickers) — the same fileless class.
            # Index-membership fill: index entities are constituent-set nodes
            # (listed_on_index endpoints, derived from the NSE sidecar) — the
            # same fileless class.
            # D19 exchange intake: companies seeded from exchange_listings
            # (ticker present, no backing note) are listings-derived rows —
            # file_path is legitimately NULL for them, same fileless class.
            # Scope: company + ticker. VIGIL (2026-09-22) extends the class
            # to relation-homed companies (subsidiaries/JVs/suppliers with
            # no note and no ticker). The junk signature (company, no path,
            # no ticker, no relation) stays counted as invalid.
            # Persons (2026-10-26): the vault holds company/sector notes —
            # no person notes exist by design, so file coverage is not a
            # person metric (edge-less persons are a purge question, not a
            # Sector-homed companies (2026-11-13 orphan homing): companies whose
            # home is a SECTOR hyperedge incidence (hyper_incidences ⨝ hyper_edges
            # with edge_type='sector') carry no note and no ticker — the
            # incidence is the home, not a file. Same fileless class as the
            # relation-homed companies above; check_orphan_companies already
            # treats sector incidence as the canonical company home.

            # unreachable regardless of curation).
            if not file_path and self._path_exempt(
                entity_type,
                entity.get("ticker"),
                entity["name"],
                _rel_homed,
                _sector_homed,
            ):
                results["valid_entities"] += 1
                results["by_entity_type"][entity_type]["valid"] += 1
                continue

            # Check for missing file path
            if not file_path:
                results["missing_file_paths"] += 1
                results["invalid_entities"] += 1
                results["by_entity_type"][entity_type]["missing_paths"] += 1
                results["by_entity_type"][entity_type]["invalid"] += 1

                results["invalid_entities_list"].append(
                    {
                        "name": entity["name"],
                        "entity_type": entity_type,
                        "issue": "Missing file path",
                        "file_path": file_path,
                        "normalized_name": normalized_name,
                    }
                )
                continue

            # Validate file path (entity_type-aware; Bundle M4)
            is_valid, message = self.validate_file_path(file_path, entity_type)

            if is_valid:
                results["valid_entities"] += 1
                results["by_entity_type"][entity_type]["valid"] += 1
            else:
                results["invalid_entities"] += 1
                results["by_entity_type"][entity_type]["invalid"] += 1

                # Categorize the issue
                if "does not exist" in message:
                    results["file_not_found"] += 1
                    issue_type = "File not found"
                elif "Invalid directory structure" in message:
                    results["invalid_structure"] += 1
                    issue_type = "Invalid directory structure"
                elif "Invalid filename format" in message:
                    results["invalid_filename"] += 1
                    issue_type = "Invalid filename format"
                else:
                    issue_type = "Other"

                results["invalid_entities_list"].append(
                    {
                        "name": entity["name"],
                        "entity_type": entity_type,
                        "issue": issue_type,
                        "details": message,
                        "file_path": file_path,
                        "normalized_name": normalized_name,
                    }
                )

        # Calculate summary metrics
        total = results["total_entities"]
        results["summary"] = {
            "validation_rate": round((results["valid_entities"] / total) * 100, 2)
            if total > 0
            else 0,
            "coverage_rate": round(((total - results["missing_file_paths"]) / total) * 100, 2)
            if total > 0
            else 0,
            "missing_path_rate": round((results["missing_file_paths"] / total) * 100, 2)
            if total > 0
            else 0,
            "file_not_found_rate": round((results["file_not_found"] / total) * 100, 2)
            if total > 0
            else 0,
            "structure_issues_rate": round((results["invalid_structure"] / total) * 100, 2)
            if total > 0
            else 0,
            "filename_issues_rate": round((results["invalid_filename"] / total) * 100, 2)
            if total > 0
            else 0,
        }

        # Run every registered check and merge its result into `results`.
        # The registry (above) is the single source of truth for which
        # checks exist; check_integrity(), the report methods, and main()
        # all iterate _CHECKS so adding a check is one edit, not four.
        for chk in _CHECKS:
            results[chk.name] = getattr(self, chk.method)()

        results["ended"] = datetime.now().isoformat()
        # Both stamps are datetime.now().isoformat() values written in this
        # run (same naive-local encoding); epoch seconds compare cleanly
        # whatever tz component ty infers for fromisoformat.
        ended_dt = datetime.fromisoformat(str(results["ended"]))
        started_dt = datetime.fromisoformat(str(results["timestamp"]))
        results["elapsed_s"] = ended_dt.timestamp() - started_dt.timestamp()

        self.close()  # release the memoized connection
        return results

    @staticmethod
    def exit_code(results: dict) -> int:
        """0/1 by the same registry rule `main()` uses — one definition, so
        the report's `**Exit:**` can never disagree with the process."""
        if results.get("summary", {}).get("validation_rate", 100) < 95:
            return 1
        for chk in _CHECKS:
            if chk.severity != "error":
                continue
            if results.get(chk.name, {}).get("errors", 0):
                return 1
        return 0

    def _retain_section_logs(self, out: Path, results: dict, lines: list[str]) -> str | None:
        """Retain this run's section logs + a `integrity.json` sidecar.

        Called before the meta line is rendered, so the `**Artifacts:**`
        value it returns is the real directory. Retention is best-effort:
        a read-only tree must not fail the gate.
        """
        try:
            root = gate_retain.artifacts_root_for(out)
            run_id = gate_retain.run_id_now()
            log_dir = gate_retain.run_dir(root, "integrity", run_id)
            gate_retain.write_section_logs(log_dir, "integrity", [*lines, ""])
            # Per-section counters are read back OUT of the rendered report,
            # so the sidecar's names match the index's leg labels ("RELATIONS")
            # rather than the registry keys ("relations").
            checks = []
            for name, body in gate_retain.split_sections([*lines, ""]):
                head = body[0] if body else ""
                errors = sum(int(n) for n in _ERRORS_RE.findall("\n".join(body)))
                checks.append(
                    {
                        "name": name,
                        "severity": "error" if "ERROR" in head.upper() else "warning",
                        "errors": errors,
                        "ok": errors == 0,
                    }
                )
            gate_retain.write_json_artifact(
                log_dir / "integrity.json",
                {
                    "schema": "integrity-json.v1",
                    "timestamp": results.get("timestamp"),
                    "exit_code": self.exit_code(results),
                    "checks": checks,
                },
            )
            gate_retain.prune_old_runs(root, "integrity", _ARTIFACT_KEEP_RUNS)
            return gate_retain.artifact_meta_value(out.parent, log_dir)
        except OSError:
            return None

    def write_report_file(self, results: dict):  # noqa: C901
        """
        Persist the full report (including every advisory warning) to disk so
        warnings can be reviewed in detail after the run. Mirrors verify_notes'
        report-file approach. Path: <base_path>/outputs/database_integrity_report.md.

        Each run also retains one FULL log per `## CHECK` section under
        `outputs/.artifacts/integrity/<run-id>/` and stamps that dir in the
        report meta, so `gate_query output --gate integrity --leg RELATIONS`
        serves the check's own evidence instead of re-running the checker.
        """
        out = self.base_path / "outputs" / "database_integrity_report.md"
        rel = results["relations"]
        norm = results["normalization"]
        lines = []
        lines.append("# FinData Knowledge Graph — Database Integrity Report")
        lines.append("")
        _meta = f"**Generated:** {results['timestamp']}  ·  **Database:** `{self.db_path}`"
        if results.get("ended"):
            _meta += (
                f"  ·  **Ended:** {results['ended']}  ·  **Elapsed:** {results['elapsed_s']:.1f}s"
            )
        # Two placeholders: the artifacts value can only be filled once the
        # sections below exist (retention writes one log PER section), and the
        # exit line must stay in the block's first 8 lines where gate_query
        # reads it. Both are filled at the end, just before the file write.
        _meta_idx = len(lines)
        lines.append(_meta)
        _exit_idx = len(lines)
        lines.append("")
        lines.append("")

        lines.append("## RELATIONS (ERROR-level; gate-failing)")
        lines.append(
            f"total={rel['total']} unknown_type={rel['unknown_type']} "
            f"self_loops={rel['self_loops']} orphaned={rel['orphaned']} "
            f"type_mismatch={rel['type_mismatch']} "
            f"sector_membership_endpoint_bad={rel['sector_membership_endpoint_bad']} "
            f"circular={rel['circular']} -> errors={rel['errors']}"
        )
        lines.append("")

        et = results.get("entity_tags", {})
        lines.append("## ENTITY_TAGS (ERROR-level; gate-failing)")
        lines.append(
            f"total={et.get('total', 0)} orphaned={et.get('orphaned', 0)} "
            f"-> errors={et.get('errors', 0)}"
        )
        lines.append("")

        nt = results.get("note_tags", {})
        lines.append("## NOTE TAGS (ERROR-level; gate-failing)")
        lines.append(
            f"total={nt.get('total', 0)} stale={nt.get('stale', 0)} -> errors={nt.get('errors', 0)}"
        )
        lines.append("")

        ev = results.get("events", {})
        lines.append("## EVENTS (ERROR-level; gate-failing)")
        lines.append(
            f"total={ev.get('total', 0)} unknown_type={ev.get('unknown_type', 0)} "
            f"orphaned={ev.get('orphaned', 0)} bad_properties={ev.get('bad_properties', 0)} "
            f"-> errors={ev.get('errors', 0)}"
        )
        lines.append("")

        qu = results.get("quotes", {})
        lines.append("## QUOTES (ERROR-level; gate-failing)")
        lines.append(
            f"total={qu.get('total', 0)} orphaned={qu.get('orphaned', 0)} "
            f"bad_properties={qu.get('bad_properties', 0)} "
            f"-> errors={qu.get('errors', 0)}"
        )
        lines.append("")

        cm = results.get("company_metrics", {})
        lines.append("## COMPANY METRICS (ERROR-level; gate-failing)")
        lines.append(
            f"total={cm.get('total', 0)} orphaned={cm.get('orphaned', 0)} "
            f"bad_properties={cm.get('bad_properties', 0)} "
            f"-> errors={cm.get('errors', 0)}"
        )
        lines.append("")

        oc = results.get("orphan_companies", {})
        lines.append("## ORPHAN COMPANIES (ERROR-level; gate-failing)")
        lines.append(
            f"total_companies={oc.get('total_companies', 0)} "
            f"orphan_companies={oc.get('orphan_companies', 0)} "
            f"-> errors={oc.get('errors', 0)}"
        )
        lines.append("")

        hie = results.get("hierarchy", {})
        lines.append("## SECTOR HIERARCHY (ERROR-level; gate-failing)")
        lines.append(
            f"total_belongs_to={hie.get('total_belongs_to', 0)} "
            f"sub_sector_orphans={hie.get('sub_sector_orphans', 0)} "
            f"sector_orphans={hie.get('sector_orphans', 0)} "
            f"super_sector_orphans={hie.get('super_sector_orphans', 0)} "
            f"multi_parent={hie.get('multi_parent', 0)} "
            f"cycles={hie.get('cycles', 0)} "
            f"taxonomy_drift={hie.get('taxonomy_drift', 0)} "
            f"-> errors={hie.get('errors', 0)}"
        )
        lines.append("")

        mc = results.get("market_cap_conflicts", {})
        lines.append("## MARKET CAP TAG CONFLICTS (ERROR-level; gate-failing)")
        conflicts = mc.get("conflicts", [])
        if conflicts:
            lines.append(f"  {len(conflicts)} entity(ies) with >1 market_cap/* tag:")
            for c in conflicts:
                lines.append(f"    - {c['entity']}: {', '.join(c['tags'])}")
        else:
            lines.append("  none (0 conflicts)")
        lines.append(f"  -> errors={mc.get('errors', 0)}")
        lines.append("")

        cc = results.get("cache_consistency", {})
        lines.append("## DUCKDB CACHE CONSISTENCY (ERROR-level; gate-failing)")
        if cc.get("skipped"):
            lines.append(f"  SKIPPED ({cc.get('reason', '?')}) — warnings={cc.get('warnings', 0)}")
        else:
            lines.append(
                f"schema_version={cc.get('schema_version', '?')} "
                f"(expected {cc.get('expected_schema_version', '?')}) "
                f"drift={cc.get('schema_version_drift', 0)} "
                f"row_mismatches={len(cc.get('row_mismatches', []))} "
                f"-> errors={cc.get('errors', 0)}"
            )
            for m in cc.get("row_mismatches", []):
                lines.append(f"  - {m['table']}: duckdb={m['duckdb']} sqlite={m['sqlite']}")
        lines.append("")

        dm = results.get("db_meta", {})
        lines.append("## DB META (generation + user_version) (ERROR-level; gate-failing)")
        if dm.get("errors", 0):
            for r in dm.get("reasons", []):
                lines.append(f"  ✗ {r}")
            lines.append(f"  -> errors={dm.get('errors', 0)}")
        else:
            lines.append(f"  generation={dm.get('generation', '?')} user_version=OK -> errors=0")
        lines.append("")

        cn = results.get("cin_nic2008", {})
        lines.append("## CIN nic5 <-> NIC-2008 (advisory; nic2008_seed_table S4)")
        lines.append(
            f"native={cn.get('native_codes', 0)} absent_post2008={cn.get('absent_post2008', 0)}"
            f" vintage_pre2008={cn.get('vintage_pre2008', 0)}"
            f" -> warnings={cn.get('warnings', 0)}"
        )
        for s in cn.get("sample_absent", [])[:5]:
            lines.append(f"  - absent post-2008: {s}")
        lines.append("")

        lines.append("## NORMALIZATION ERRORS (gate-failing)")
        lines.append(
            f"missing={norm['missing']} duplicate_groups={len(norm['duplicates'])} "
            f"bad_format={len(norm['bad_format'])} -> errors={norm['errors']}"
        )
        if norm["duplicates"]:
            lines.append("  duplicate normalized_name:")
            for nn, c in norm["duplicates"].items():
                lines.append(f"    - {nn!r}: {c}")
        if norm["bad_format"]:
            lines.append("  bad format (PascalCase/__/trailing):")
            for b in norm["bad_format"]:
                lines.append(f"    - {b['name']}: {b['normalized_name']!r}")
        lines.append("")

        dup = results.get("duplicate_tickers", {})
        lines.append("## SEMANTIC UNIQUENESS (duplicate tickers) (ERROR-level; gate-failing)")
        dup_groups = dup.get("duplicate_ticker_groups", {})
        lines.append(f"duplicate_ticker_groups={len(dup_groups)} -> errors={dup.get('errors', 0)}")
        for ticker, names in dup_groups.items():
            lines.append(f"  - {ticker}: {', '.join(names)}")
        lines.append("")

        dn = results.get("derived_names", {})
        lines.append("## DERIVED NAME COLUMNS (FK-less) (ERROR-level; gate-failing)")
        lines.append(
            f"checked_columns={dn.get('checked_columns', 0)} -> errors={dn.get('errors', 0)}"
        )
        for col, count in sorted((dn.get("by_column") or {}).items()):
            if count:
                lines.append(f"  - {col}: {count} row(s) naming a missing entity")
        for table in dn.get("repointed_cohorts") or []:
            lines.append(
                f"  WARNING {table}: patched by a fold, not re-derived"
                " (run `make derive-relational-insights` to recompute)"
            )
        lines.append("")

        inc = results.get("orphan_incidences", {})
        lines.append("## ORPHAN HYPEREDGE INCIDENCES (ERROR-level; gate-failing)")
        lines.append(
            f"total={inc.get('total', 0)} orphaned={inc.get('orphaned', 0)} -> errors={inc.get('errors', 0)}"
        )
        lines.append("")

        ge = results.get("orphan_graph_edges", {})
        lines.append("## ORPHAN GRAPH EDGES (ERROR-level; gate-failing)")
        lines.append(
            f"total={ge.get('total', 0)} orphaned={ge.get('orphaned', 0)} -> errors={ge.get('errors', 0)}"
        )
        lines.append("")

        ep = results.get("orphan_event_participants", {})
        lines.append("## ORPHAN EVENT PARTICIPANTS (ERROR-level; gate-failing)")
        lines.append(
            f"total={ep.get('total', 0)} orphaned={ep.get('orphaned', 0)} -> errors={ep.get('errors', 0)}"
        )
        lines.append("")

        ppr = results.get("orphan_ppr_results", {})
        lines.append("## ORPHAN PPR RESULTS (ERROR-level; gate-failing)")
        lines.append(
            f"total={ppr.get('total', 0)} orphaned={ppr.get('orphaned', 0)} -> errors={ppr.get('errors', 0)}"
        )
        lines.append("")

        spine = results.get("orphan_spine_refs", {})
        lines.append("## ORPHAN SPINE REFERENCES (ERROR-level; gate-failing)")
        for col, n in (spine.get("by_column") or {}).items():
            lines.append(f"{col}={n}")
        lines.append(f"orphaned={spine.get('orphaned', 0)} -> errors={spine.get('errors', 0)}")
        lines.append("")

        dag = results.get("dangling_agent_ids", {})
        lines.append("## DANGLING agent_id ROWS (advisory; no live agent delete)")
        lines.append(
            f"fact_tables_checked={dag.get('total', 0)} dangling={dag.get('orphaned', 0)} -> errors={dag.get('errors', 0)}"
        )
        lines.append("")

        fuzzy = results.get("fuzzy_duplicates", {})
        lines.append("## FUZZY NAME SIMILARITY (advisory — likely-same-company pairs)")
        fuzzy_pairs = fuzzy.get("fuzzy_duplicate_pairs", [])
        lines.append(f"similar_pairs={len(fuzzy_pairs)} -> warnings={fuzzy.get('warnings', 0)}")
        for pair in fuzzy_pairs:
            lines.append(f"  - {pair['name_a']}  ~=  {pair['name_b']}")
        lines.append("")

        lines.append("## WARNINGS (advisory; do NOT fail the gate)")
        mm = norm["file_mismatches"]
        of = norm["orphaned_files"]
        lines.append(f"### normalized_name != filename ({len(mm)})")
        for m in mm:
            lines.append(
                f"  - {m['name']}: normalized_name={m['normalized_name']!r} file={m['file_stem']!r}"
            )
        lines.append(f"### orphaned files on disk, not in DB ({len(of)})")
        for f in of:
            lines.append(f"  - {f}")
        lines.append("")

        vw = results.get("validity_window", {})
        lines.append("## EDGE VALIDITY WINDOW COVERAGE (advisory)")
        for etype, stats in vw.get("by_type", {}).items():
            lines.append(
                f"  {etype:20} total={stats['total']:4} "
                f"valid_from={stats['with_valid_from']:4} "
                f"(missing {stats['missing_valid_from']}) "
                f"valid_to={stats['with_valid_to']}"
            )
        lines.append("")

        ipp = results.get("index_prune_plan", {})
        lines.append("## INDEX MEMBERSHIP PRUNE PLAN (advisory)")
        if ipp.get("error"):
            lines.append(f"  unavailable: {ipp['error']}")
        else:
            lines.append(
                f"  plan={ipp.get('candidates', 0)} -> "
                f"would_write={ipp.get('would_write', 0)} "
                f"already_closed={ipp.get('already_closed', 0)} "
                f"dateless={ipp.get('dateless', 0)} "
                f"(abort above {ipp.get('max_close', 0)})"
            )
            by_date = ipp.get("by_date") or {}
            if by_date:
                lines.append(
                    "  close dates: " + ", ".join(f"{d}={n}" for d, n in sorted(by_date.items()))
                )
            by_index = ipp.get("by_index") or {}
            for index, (total, dateless, sample, close_on) in sorted(
                by_index.items(), key=lambda kv: (-kv[1][0], kv[0])
            ):
                lines.append(
                    f"  {index:38} {total} edges  close_on={close_on or 'NONE'}"
                    f"  ({dateless} undated)" + ("  e.g. " + ", ".join(sample) if sample else "")
                )
            if ipp.get("revival"):
                lines.append(
                    f"  WARNING {ipp['revival']} closed edge(s) the sidecar re-asserts; "
                    "reopen_current has no CLI caller — they stay closed"
                )
            for warning in ipp.get("warnings") or []:
                lines.append(f"  WARNING {warning}")

        gs = results.get("graph_summary", {})
        lines.append("## GRAPH SUMMARY (advisory; shape snapshot)")
        ec = gs.get("entity_counts", {})
        lines.append("  entity counts: " + ", ".join(f"{k}={v}" for k, v in ec.items()))
        xec = gs.get("edge_counts", {})
        lines.append("  edge counts: " + ", ".join(f"{k}={v}" for k, v in xec.items()))
        ss = gs.get("sector_size_summary", {})
        if ss.get("sector_count", 0):
            lines.append(
                f"  sectors: {ss['sector_count']} "
                f"(min={ss['min']} median={ss['median']} "
                f"max={ss['max']} mean={ss['mean']})"
            )
        mc = gs.get("market_cap_distribution", [])
        if mc:
            lines.append("  market cap: " + ", ".join(f"{m['tier']}={m['n']}" for m in mc))
        lines.append("")

        lines.append("## INVALID ENTITIES (file_path issues)")
        for issue in results.get("invalid_entities_list", []):
            lines.append(f"  - {issue['name']} ({issue['entity_type']}): {issue['issue']}")

        # Retention reads the finished sections, so it runs here — then the
        # placeholders written at the top get the real values.
        _artifacts = self._retain_section_logs(out, results, lines)
        if _artifacts:
            lines[_meta_idx] = f"{_meta}  ·  **Artifacts:** {_artifacts}"
        lines[_exit_idx] = f"**Exit:** {self.exit_code(results)}"

        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return out

    def print_report(self, results: dict):  # noqa: C901
        """Print comprehensive integrity report"""
        print("\n" + "=" * 80)
        print("📊 DATABASE INTEGRITY REPORT")
        print("=" * 80)
        print(f"🕐 Generated: {results['timestamp']}")
        print()

        # Summary
        print("📈 SUMMARY METRICS:")
        print(f"   Total Entities: {results['total_entities']}")
        print(f"   Valid Entities: {results['valid_entities']}")
        print(f"   Invalid Entities: {results['invalid_entities']}")
        print(f"   Validation Rate: {results['summary']['validation_rate']}%")
        print(f"   Coverage Rate: {results['summary']['coverage_rate']}%")
        print(f"   Missing Path Rate: {results['summary']['missing_path_rate']}%")
        print()

        # Issue breakdown
        print("🔍 ISSUE BREAKDOWN:")
        print(f"   Missing File Paths: {results['missing_file_paths']}")
        print(f"   Files Not Found: {results['file_not_found']}")
        print(f"   Invalid Directory Structure: {results['invalid_structure']}")
        print(f"   Invalid Filename Format: {results['invalid_filename']}")
        print()

        # By entity type
        print("📋 BREAKDOWN BY ENTITY TYPE:")
        for entity_type, stats in results["by_entity_type"].items():
            print(f"   {entity_type.title()}:")
            print(f"     Total: {stats['total']}")
            print(f"     Valid: {stats['valid']}")
            print(f"     Invalid: {stats['invalid']}")
            print(f"     Missing Paths: {stats['missing_paths']}")
            if stats["total"] > 0:
                validation_rate = (stats["valid"] / stats["total"]) * 100
                print(f"     Validation Rate: {validation_rate:.2f}%")
            print()

        # Detailed issues (first 20)
        if results["invalid_entities_list"]:
            print("⚠️  DETAILED ISSUES (First 20):")
            for i, issue in enumerate(results["invalid_entities_list"][:20], 1):
                print(f"   {i}. {issue['name']} ({issue['entity_type']})")
                print(f"      Issue: {issue['issue']}")
                if "details" in issue:
                    print(f"      Details: {issue['details']}")
                print(f"      File Path: {issue['file_path']}")
                print()

            if len(results["invalid_entities_list"]) > 20:
                print(f"   ... and {len(results['invalid_entities_list']) - 20} more issues")
                print()

        print("=" * 80)
        print("🔗 RELATIONS INTEGRITY:")
        rel = results.get("relations", {})
        print(f"   Total relations: {rel.get('total', 0)}")
        print(f"   Unknown relation_type: {rel.get('unknown_type', 0)}")
        print(f"   Self-loops (source==target): {rel.get('self_loops', 0)}")
        print(f"   Orphaned (source/target not an entity): {rel.get('orphaned', 0)}")
        print(f"   Type/direction mismatches: {rel.get('type_mismatch', 0)}")
        print(
            f"   Sector membership endpoint-type bad: "
            f"{rel.get('sector_membership_endpoint_bad', 0)}"
        )
        print(f"   Circular (same-type A<->B): {rel.get('circular', 0)}")
        print(
            f"   Two-way relation pairs (exempt, by design): {rel.get('circular_two_way_exempt', 0)}"
        )
        print(f"   Relation errors: {rel.get('errors', 0)}")
        print()

        print("🏷️  ENTITY_TAGS INTEGRITY:")
        et = results.get("entity_tags", {})
        print(f"   Total tags: {et.get('total', 0)}")
        print(f"   Orphaned (entity_name not in entities): {et.get('orphaned', 0)}")
        print(f"   Tag errors: {et.get('errors', 0)}")
        print()

        print("🏷️  NOTE TAGS INTEGRITY:")
        nt = results.get("note_tags", {})
        print(f"   Total tags: {nt.get('total', 0)}")
        print(f"   Stale (note missing or tag dropped): {nt.get('stale', 0)}")
        print(f"   Tag errors: {nt.get('errors', 0)}")
        print()

        print("📅 EVENTS (D7 — temporal spine):")
        ev = results.get("events", {})
        print(f"   Total events: {ev.get('total', 0)}")
        print(f"   Unknown event_type: {ev.get('unknown_type', 0)}")
        print(f"   Orphaned (entity not in entities): {ev.get('orphaned', 0)}")
        print(f"   Bad properties JSON: {ev.get('bad_properties', 0)}")
        print(f"   Event errors: {ev.get('errors', 0)}")
        print()

        print("💬 QUOTES INTEGRITY:")
        qu = results.get("quotes", {})
        print(f"   Total quotes: {qu.get('total', 0)}")
        print(f"   Orphaned (entity not in entities): {qu.get('orphaned', 0)}")
        print(f"   Bad properties JSON: {qu.get('bad_properties', 0)}")
        print(f"   Quote errors: {qu.get('errors', 0)}")
        print()

        print("📊 COMPANY METRICS INTEGRITY:")
        cm = results.get("company_metrics", {})
        print(f"   Total metrics: {cm.get('total', 0)}")
        print(f"   Orphaned (entity not in entities): {cm.get('orphaned', 0)}")
        print(f"   Bad properties JSON: {cm.get('bad_properties', 0)}")
        print(f"   Metric errors: {cm.get('errors', 0)}")
        print()

        print("🏢 ORPHAN COMPANIES:")
        oc = results.get("orphan_companies", {})
        print(f"   Total companies: {oc.get('total_companies', 0)}")
        print(f"   Orphaned (no part_of edge to a sector): {oc.get('orphan_companies', 0)}")
        print(f"   Orphan errors: {oc.get('errors', 0)}")
        print()

        print("🗂️  SECTOR HIERARCHY:")
        hie = results.get("hierarchy", {})
        print(f"   Total belongs_to edges: {hie.get('total_belongs_to', 0)}")
        print(f"   sub_sector orphans (no parent sector): {hie.get('sub_sector_orphans', 0)}")
        print(f"   sector orphans (no parent super_sector): {hie.get('sector_orphans', 0)}")
        print(f"   super_sector orphans (no children): {hie.get('super_sector_orphans', 0)}")
        print(f"   Multi-parent (child with >1 parent): {hie.get('multi_parent', 0)}")
        print(f"   Cycles: {hie.get('cycles', 0)}")
        print(f"   Taxonomy drift (DB vs source-of-truth): {hie.get('taxonomy_drift', 0)}")
        print(f"   Hierarchy errors: {hie.get('errors', 0)}")
        print()

        print("💰 MARKET CAP TAG CONFLICTS:")
        mc = results.get("market_cap_conflicts", {})
        conflicts = mc.get("conflicts", [])
        if conflicts:
            print(f"   {len(conflicts)} entity(ies) with >1 market_cap/* tag:")
            for c in conflicts[:10]:
                print(f"     {c['entity']}: {', '.join(c['tags'])}")
            if len(conflicts) > 10:
                print(f"     ... and {len(conflicts) - 10} more (see report file)")
        else:
            print("   none (0 conflicts)")
        print(f"   Conflicts: {mc.get('errors', 0)}")
        print()

        print("🦆 DUCKDB CACHE CONSISTENCY:")
        cc = results.get("cache_consistency", {})
        if cc.get("skipped"):
            print(f"   SKIPPED — {cc.get('reason', '?')} (advisory)")
        else:
            print(
                f"   schema_version: {cc.get('schema_version', '?')} "
                f"(expected {cc.get('expected_schema_version', '?')})"
            )
            print(f"   schema_version drift: {cc.get('schema_version_drift', 0)}")
            rm = cc.get("row_mismatches", [])
            print(f"   row-count mismatches: {len(rm)}")
            for m in rm:
                print(f"     - {m['table']}: duckdb={m['duckdb']} sqlite={m['sqlite']}")
            print(f"   Cache errors: {cc.get('errors', 0)}")
        print()

        print("🗄️  DB META (generation + user_version):")
        dm = results.get("db_meta", {})
        if dm.get("errors", 0):
            for r in dm.get("reasons", []):
                print(f"   ✗ {r}")
            print(f"   DB meta errors: {dm.get('errors', 0)}")
        else:
            print(f"   generation: {dm.get('generation', '?')}")
            print("   user_version: OK")
            print("   DB meta errors: 0")
        print()

        print("🔤 NORMALIZATION INTEGRITY:")
        norm = results.get("normalization", {})
        print(f"   Missing normalized_name: {norm.get('missing', 0)}")
        print(f"   Duplicate normalized_name groups: {len(norm.get('duplicates', {}))}")
        print(
            f"   ⚠ Fileless duplicate groups (advisory, VIGIL variants): "
            f"{norm.get('fileless_duplicate_groups', 0)}"
        )
        print(f"   Bad format (PascalCase/__/trailing): {len(norm.get('bad_format', []))}")
        print(f"   Normalization errors: {norm.get('errors', 0)}")
        print(
            f"   ⚠ normalized_name != filename: {len(norm.get('file_mismatches', []))} (advisory)"
        )
        print(
            f"   ⚠ Orphaned files (on disk, not in DB): {len(norm.get('orphaned_files', []))} (advisory)"
        )
        print()

        print("🔢 SEMANTIC UNIQUENESS (duplicate tickers):")
        dup = results.get("duplicate_tickers", {})
        dup_groups = dup.get("duplicate_ticker_groups", {})
        print(f"   Duplicate ticker groups: {len(dup_groups)}")
        for ticker, names in dup_groups.items():
            print(f"     {ticker}: {', '.join(names)}")
        print(f"   Uniqueness errors: {dup.get('errors', 0)}")
        print()

        inc = results.get("orphan_incidences", {})
        print("🔗 ORPHAN HYPEREDGE INCIDENCES (ERROR-level; gate-failing):")
        print(f"   Total incidences: {inc.get('total', 0)}")
        print(f"   Orphaned (edge/entity missing): {inc.get('orphaned', 0)}")
        print(f"   Incident errors: {inc.get('errors', 0)}")
        print()

        ge = results.get("orphan_graph_edges", {})
        print("🌐 ORPHAN GRAPH EDGES (ERROR-level; gate-failing):")
        print(f"   Total edges: {ge.get('total', 0)}")
        print(f"   Orphaned (source/target not an entity): {ge.get('orphaned', 0)}")
        print(f"   Graph edge errors: {ge.get('errors', 0)}")
        print()

        ep = results.get("orphan_event_participants", {})
        print("🧑‍🤝‍🧑 ORPHAN EVENT PARTICIPANTS (ERROR-level; gate-failing):")
        print(f"   Total participants: {ep.get('total', 0)}")
        print(f"   Orphaned (event/participant missing): {ep.get('orphaned', 0)}")
        print(f"   Participant errors: {ep.get('errors', 0)}")
        print()

        ppr = results.get("orphan_ppr_results", {})
        print("📋 ORPHAN PPR RESULTS (ERROR-level; gate-failing):")
        print(f"   Total ppr rows: {ppr.get('total', 0)}")
        print(f"   Orphaned (entity missing): {ppr.get('orphaned', 0)}")
        print(f"   PPR errors: {ppr.get('errors', 0)}")
        print()

        spine = results.get("orphan_spine_refs", {})
        print("🕸️  ORPHAN SPINE REFERENCES (ERROR-level; gate-failing):")
        for col, n in (spine.get("by_column") or {}).items():
            print(f"   {col}: {n}")
        print(f"   Orphaned: {spine.get('orphaned', 0)}")
        print(f"   Spine errors: {spine.get('errors', 0)}")
        print()

        dag = results.get("dangling_agent_ids", {})
        print("🏷️  DANGLING agent_id ROWS (advisory; no live agent delete):")
        print(f"   Fact tables checked: {dag.get('total', 0)}")
        print(f"   Dangling rows: {dag.get('orphaned', 0)}")
        print()

        print("🔍 FUZZY NAME SIMILARITY (advisory — likely-same-company pairs):")
        fuzzy = results.get("fuzzy_duplicates", {})
        fuzzy_pairs = fuzzy.get("fuzzy_duplicate_pairs", [])
        print(f"   Similar name pairs: {len(fuzzy_pairs)} (advisory)")
        for p in fuzzy_pairs[:30]:
            print(f"     {p['name_a']}  ~=  {p['name_b']}")
        if len(fuzzy_pairs) > 30:
            print(f"     ... and {len(fuzzy_pairs) - 30} more (see report file)")
        print()

        print("📅 EDGE VALIDITY WINDOW COVERAGE (advisory):")
        vw = results.get("validity_window", {})
        for etype, stats in vw.get("by_type", {}).items():
            print(
                f"   {etype:20} total={stats['total']:4} "
                f"valid_from={stats['with_valid_from']:4} "
                f"(missing {stats['missing_valid_from']})"
            )
        print("✂️  INDEX MEMBERSHIP PRUNE PLAN (advisory):")
        ipp = results.get("index_prune_plan", {})
        if ipp.get("error"):
            print(f"   unavailable: {ipp['error']}")
        else:
            print(
                f"   plan={ipp.get('candidates', 0)} -> "
                f"would_write={ipp.get('would_write', 0)} "
                f"already_closed={ipp.get('already_closed', 0)} "
                f"dateless={ipp.get('dateless', 0)}"
            )
            for d, n in sorted((ipp.get("by_date") or {}).items()):
                print(f"   close date {d}: {n} edges")
            for warning in ipp.get("warnings") or []:
                print(f"   WARNING {warning}")
        print()

        print("📊 GRAPH SUMMARY (advisory; shape snapshot):")
        gs = results.get("graph_summary", {})
        ec = gs.get("entity_counts", {})
        print("   entities: " + ", ".join(f"{k}={v}" for k, v in ec.items()))
        xec = gs.get("edge_counts", {})
        print("   edges: " + ", ".join(f"{k}={v}" for k, v in xec.items()))
        ss = gs.get("sector_size_summary", {})
        if ss.get("sector_count", 0):
            print(
                f"   sectors: {ss['sector_count']} "
                f"(min={ss['min']} median={ss['median']} "
                f"max={ss['max']} mean={ss['mean']})"
            )
        mc = gs.get("market_cap_distribution", [])
        if mc:
            print("   market cap: " + ", ".join(f"{m['tier']}={m['n']}" for m in mc))
        print()

        print("=" * 80)
        print("🎯 RECOMMENDATIONS:")
        if results["missing_file_paths"] > 0:
            print(f"   • Add missing file paths for {results['missing_file_paths']} entities")
        if results["file_not_found"] > 0:
            print(
                f"   • Create missing files or correct paths for {results['file_not_found']} entities"
            )
        if results["invalid_structure"] > 0:
            print(f"   • Fix directory structure for {results['invalid_structure']} entities")
        if results["invalid_filename"] > 0:
            print(
                f"   • Rename files with invalid format for {results['invalid_filename']} entities"
            )
        dup_groups = results.get("duplicate_tickers", {}).get("duplicate_ticker_groups", {})
        if dup_groups:
            print(
                f"   • Resolve {len(dup_groups)} duplicate-ticker group(s) — same listed entity recorded under multiple names"
            )
        fuzzy_pairs = results.get("fuzzy_duplicates", {}).get("fuzzy_duplicate_pairs", [])
        if fuzzy_pairs:
            print(
                f"   • Review {len(fuzzy_pairs)} fuzzy name-similarity pair(s) above — confirm whether they are the same company (advisory)"
            )

        if results["summary"]["validation_rate"] < 95:
            print(
                f"   ⚠️  Current validation rate ({results['summary']['validation_rate']}%) is below target (95%)"
            )
        else:
            print(f"   ✅ Validation rate ({results['summary']['validation_rate']}%) meets target!")

        print("=" * 80)


def main(argv: list[str] | None = None):
    """Main function to run database integrity check.

    Test seam: flag-less tool — argv accepted and ignored."""
    try:
        checker = DatabaseIntegrityChecker()
        results = checker.check_integrity()
        checker.print_report(results)
        report_path = checker.write_report_file(results)
        print(f"\n📝 Full report written to: {report_path}")

        # Exit code is data-driven by the registry: any ERROR-severity
        # check whose result dict reports a nonzero `errors` fails the
        # gate. WARNING-severity checks never fail it. The file_path
        # coverage target (< 95%) is a separate structural gate that
        # predates the registry and stays explicit.
        return checker.exit_code(results)

    except Exception as e:
        print(f"❌ Error during integrity check: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
