#!/usr/bin/env python3
"""Phase 1 migration: relations → graph_edges.

Idempotent. Safe to re-run. Run once on a snapshot-protected DB:

    python3 helpers/maintenance/migrate_to_graph_edges.py

What it does (all in one SQLite transaction):
  0. Ensures `entities` exists with the canonical schema (name-suffix CHECK,
     all 10 columns, 4 production indexes). IF NOT EXISTS = no-op on live DB.
  1. Creates `graph_edges` table if missing (per doc/design/graph_design.md §4).
  2. Creates `graph_analytics` table if missing.
  3. Backfills `graph_edges` from `relations` (idempotent via INSERT OR IGNORE).
  4. Replaces the legacy `relations` TABLE with a VIEW backed by graph_edges.
     All existing readers (snapshot_db, database_integrity_check, doc snippets)
     keep working unchanged because the view exposes the same column names:
     source, target, relation_type.
  5. Sanity-checks row counts and prints a summary.

Notes:
- Legacy writers (parse_newsletter, move_sector) must be migrated separately
  to write to graph_edges directly. Until then, any INSERT INTO relations
  will fail because the view is read-only.
- WAL mode + PRAGMA foreign_keys = ON are set via the central connect() helper.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db import connect, ensure_db_meta  # noqa: E402

DB_PATH = PROJECT_ROOT / "memory" / "research.db"

# --- E1: canonical entities DDL ----------------------------------------------
# The live entities table was built out-of-band and grew via ALTER TABLE ADD
# COLUMN; the name-suffix CHECK existed only in the .db file + doc/design/db_schema.md,
# never in source. This is the single canonical definition — a from-scratch
# rebuild now reproduces the production schema exactly (verified against the
# live DB: 8 columns, same order, same CHECK). CREATE TABLE IF NOT EXISTS
# makes migrate() a no-op on the existing table.
#
# Bundle C2 (2026-07-28): market_cap and index_membership were DROPPED.
# market_cap was a stale TEXT column disagreeing with the market_cap/* tag
# for 126 companies (the tag is the source of truth, derived from note YAML
# via sync_tags.py E5a logic). index_membership was 99.4% empty. Both are
# sourced from entity_tags on read now (see market_cap_sql() in db.py).
ENTITIES_DDL = """
CREATE TABLE IF NOT EXISTS entities (
    name                  TEXT PRIMARY KEY NOT NULL,
    entity_type           TEXT NOT NULL,
    created_at            DATETIME DEFAULT CURRENT_TIMESTAMP,
    file_path             TEXT,
    last_updated          DATETIME,
    normalized_name       TEXT,
    sector_classification TEXT,
    ticker                TEXT,
    -- Bundle M4: the company-name-suffix guard (reject 'Foo Pvt Ltd' /
    -- 'Foo Private Limited' etc.) is scoped to entity_type='company' only.
    -- It was a blanket CHECK that wrongly rejected legitimate taxonomy
    -- names containing 'Private' — e.g. the 'Private_Sector' sub_sector
    -- under Banking. Sectors/super_sectors/sub_sectors are curated and
    -- don't carry the Ltd/Pvt suffix noise the guard exists to catch.
    -- Placed last (standard table-constraint position) so SQLite parses it
    -- as a table-level CHECK, not an inline column constraint.
    CHECK (entity_type != 'company'
           OR (name NOT LIKE '%Limited'
               AND name NOT LIKE '%Ltd'
               AND name NOT LIKE '%Ltd.'
               AND name NOT LIKE '%Pvt%'
               AND name NOT LIKE '%Private%'))
);
"""

# The four production indexes on entities (in addition to the NOCASE resolver
# index below). These had no source DDL either; centralizing them here so a
# fresh build is index-complete without a manual step.
ENTITIES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_entities_sector_classification "
    "ON entities(sector_classification);",
    "CREATE INDEX IF NOT EXISTS idx_entities_normalized_name ON entities(normalized_name);",
    "CREATE INDEX IF NOT EXISTS idx_entities_entity_type ON entities(entity_type);",
    # Bundle Q1: file_path lookup is the hot path for /api/entity/<path>
    # and derive_co_mentions. Without this index both did a full SCAN of
    # entities (verified via EXPLAIN QUERY PLAN). The OR-form query in
    # api_entity_detail is also rewritten to a UNION of two indexed SELECTs.
    "CREATE INDEX IF NOT EXISTS idx_entities_file_path ON entities(file_path);",
]

GRAPH_EDGES_DDL = """
CREATE TABLE IF NOT EXISTS graph_edges (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    target      TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    edge_type   TEXT NOT NULL,
    weight      REAL NOT NULL DEFAULT 1.0,
    properties  TEXT NOT NULL DEFAULT '{}',
    valid_from  DATE,
    valid_to    DATE,
    source_ref  TEXT NOT NULL,
    symmetric   INTEGER NOT NULL DEFAULT 0,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, target, edge_type),
    CHECK (source != target),
    CHECK (json_valid(properties))
);
"""

GRAPH_EDGES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ge_type_idx   ON graph_edges(edge_type);",
    # NOTE: no ge_source_idx. A standalone index on graph_edges(source) is
    # redundant with sqlite_autoindex_graph_edges_1 — the UNIQUE(source,target,
    # edge_type) constraint's auto-index, which leads with `source` in BINARY
    # collation. EXPLAIN QUERY PLAN confirms the planner uses the auto-index for
    # a source-only filter whether or not ge_source_idx exists (verified against
    # memory/research.db, 2026-08-04). Keeping it just doubled the write cost on
    # every edge insert. If you ever need a NON-BINARY source index (e.g.
    # COLLATE NOCASE), that would be a genuinely different index and should be
    # added explicitly — but none of the hot queries need it today.
    "CREATE INDEX IF NOT EXISTS ge_target_idx ON graph_edges(target);",
    "CREATE INDEX IF NOT EXISTS ge_valid_idx  ON graph_edges(valid_from, valid_to);",
]

# --- Hypergraph incidence layer (hypergraph_incidence_hyx proposal,
# 2026-09-13; source memo doc/local/evaluations/hyper_graph_assessment.md
# §6.3/§9.4). Star expansion is storage truth: a set-valued fact (a sector's
# member companies, an edition's co-mentioned set, a promoter group) is ONE
# hyper_edges row + n hyper_incidences rows. The dyadic graph_edges store is
# untouched — clique projections stay derive-time views over the same data.
# Columns are HIF-lossless: weight exists at BOTH granularities (per-edge and
# per-incidence) and direction carries HIF's head/tail for directed
# hypergraphs (§9.4 schema-parity catch). `label` is the hyperedge's own name
# (the category, edition title, or group name); UNIQUE(edge_type, label) is
# the idempotency key backfills key into, mirroring graph_edges'
# UNIQUE(source, target, edge_type).
HYPER_EDGES_DDL = """
CREATE TABLE IF NOT EXISTS hyper_edges (
    id          INTEGER PRIMARY KEY,
    edge_type   TEXT NOT NULL,        -- sector|theme|country|group|edition|...
    label       TEXT NOT NULL,        -- the hyperedge's own name (category/edition/group)
    weight      REAL NOT NULL DEFAULT 1.0,
    valid_from  DATE,
    valid_to    DATE,
    source_ref  TEXT NOT NULL,
    properties  TEXT NOT NULL DEFAULT '{}',
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(edge_type, label),
    CHECK (json_valid(properties))
);
"""

HYPER_EDGES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS he_type_idx ON hyper_edges(edge_type);",
]

# One row per (hyperedge, member) incidence. FK CASCADE on both sides matches
# graph_edges: incidences auto-vanish when the hyperedge or the entity dies.
# role/valid_from/valid_to (ontology_convention_stack S4): participant-level
# n-ary facets — role names the member's part in the set (event roles:
# acquirer/target/partner; NULL = unlabeled membership), the validity window
# scopes WHEN this member held that role. Existing DBs gain them via the
# guarded ALTERs in derive_hyperedges.ensure_incidence_facets (same order).
HYPER_INCIDENCES_DDL = """
CREATE TABLE IF NOT EXISTS hyper_incidences (
    edge_id     INTEGER NOT NULL
                  REFERENCES hyper_edges(id) ON DELETE CASCADE ON UPDATE CASCADE,
    entity_name TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    weight      REAL,                  -- per-incidence weight (HIF granularity 2)
    direction   TEXT,                  -- 'head'|'tail' for directed hypergraphs; NULL = undirected
    role        TEXT,                  -- participant role (S4 n-ary facets); NULL = unlabeled
    valid_from  DATE,                  -- participant-level validity window (S4); NULL = unbounded
    valid_to    DATE,
    PRIMARY KEY (edge_id, entity_name),
    CHECK (direction IS NULL OR direction IN ('head', 'tail'))
);
"""

HYPER_INCIDENCES_INDEXES = [
    # Reverse lookup: "which hyperedges is entity X in" without a full scan.
    "CREATE INDEX IF NOT EXISTS hi_entity_idx ON hyper_incidences(entity_name);",
]

# D7 — temporal spine. Events are TIMESTAMPED HAPPENINGS (acquisitions, JVs,
# guidance, management changes) that give every company a timeline. They are
# instances (many per company), so they are a typed TABLE, not graph vertices
# (mirroring graph_analytics: a derived analytic store FK-> entities, never
# mirrored to DuckDB). Today only `acquired` carries valid_from; this table
# generalises the date to every event type and adds guidance/management_change,
# which have no representation at all. The `as_of_edition` column is the
# newsletter-edition provenance the roadmap proposed. FK CASCADE matches the
# siblings (events auto-vanish when an entity is deleted).
EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY,
    entity         TEXT NOT NULL
                     REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    event_type     TEXT NOT NULL,        -- acquisition|jv|guidance|management_change
    event_date     DATE,                 -- normalized + sortable (YYYY-MM-DD); nullable
    period         TEXT,                 -- raw token preserved: "FY27","Q1FY26","Mar 2026"
    date_precision TEXT,                 -- day|month|quarter|year|none (granularity of event_date)
    magnitude      TEXT,                 -- "Rs 708 cr AUM" | "10-12%" | "58.96% stake"
    counterparty   TEXT,                 -- "Akzo Nobel India" (acq/jv); NULL for guidance/mgmt
    -- S9 (hypergraph_incidence_hyx, 2026-09-13): the resolved FK twin of
    -- counterparty. Measured: 110/110 counterparty values match
    -- entities.name EXACTLY, so this is pure integrity regain. SET NULL on
    -- delete (an event survives its counterparty vanishing), CASCADE on
    -- update (rename_entity flows keep it in step).
    counterparty_entity TEXT
                     REFERENCES entities(name) ON UPDATE CASCADE ON DELETE SET NULL,
    source_quote   TEXT,                 -- verbatim audit trail (provenance)
    as_of_edition  TEXT,                 -- sourcing newsletter edition
    source_ref     TEXT NOT NULL,        -- "derive:events:..." | "manual:..." | "migration:..."
    properties     TEXT NOT NULL DEFAULT '{}',
    created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (json_valid(properties))
);
"""

EVENTS_INDEXES = [
    # Timeline query: WHERE entity=? [AND event_type=?] ORDER BY event_date.
    "CREATE INDEX IF NOT EXISTS idx_events_entity_type ON events(entity, event_type);",
    "CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date);",
    "CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);",
]

# Case-insensitive index on entities.name. Every /api/graph/<name> request
# resolves the path segment via `WHERE name = ? COLLATE NOCASE`; without this
# index SQLite falls back to a SCAN of the entities PRIMARY KEY (verified via
# EXPLAIN QUERY PLAN). With it, the resolver becomes a SEARCH. Idempotent.
ENTITIES_NAME_NOCASE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_entities_name_nocase ON entities(name COLLATE NOCASE);"
)

# Quotes — verbatim executive quotes lifted from newsletter concall sections.
# The body of each company's `## [Concall]` block carries paraphrase + quote +
# `— Name, Title` attribution units; `parse_newsletter.py` only reads the
# heading line and defers all body extraction to a manual Stage 4. This table
# is the deterministic capture layer: the `derive_insights.py` pass walks each
# concall section, extracts every quote with its speaker + paraphrase, and
# writes it here. Speakers are plain string attributes (NOT entities) — this
# honors the D6 deferral (free-text rosters aren't structured enough to be
# first-class person nodes); a quote row is the cheaper attribution carrier.
# FK CASCADE matches the siblings. source_ref prefix `derive:quotes:` is the
# DELETE-then-INSERT idempotency key (mirror of derive_events.py).
QUOTES_DDL = """
CREATE TABLE IF NOT EXISTS quotes (
    id            INTEGER PRIMARY KEY,
    entity        TEXT NOT NULL
                     REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    quote_text    TEXT NOT NULL,
    paraphrase    TEXT,
    speaker_name  TEXT,
    speaker_title TEXT,
    as_of_edition TEXT,                 -- edition_title the quote appeared in
    source_ref    TEXT NOT NULL,        -- "derive:quotes:<newsletter_stem>:<line>"
    properties    TEXT NOT NULL DEFAULT '{}',
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    valid_from    DATE,                 -- the edition's printed issue date (v18); NULL = note prints none
    valid_to      DATE,                 -- reserved: a quote has no observed end
    date_precision TEXT,                -- day|month|year (mirrors events.date_precision)
    date_source   TEXT,                 -- printed_issue_date|git_add_date|...
    UNIQUE(entity, quote_text, as_of_edition),
    CHECK (json_valid(properties))
);
"""

# v18 column additions (ALTER for stores built before them; IF NOT EXISTS
# makes re-runs a no-op). SQLite has no ADD COLUMN IF NOT EXISTS, so the
# migration applier checks table_info first (migrate()'s ALTER guard).
QUOTES_DATE_COLUMNS = (
    ("valid_from", "DATE"),
    ("valid_to", "DATE"),
    ("date_precision", "TEXT"),
    ("date_source", "TEXT"),
)

QUOTES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_quotes_entity_edition ON quotes(entity, as_of_edition);",
    "CREATE INDEX IF NOT EXISTS idx_quotes_speaker ON quotes(speaker_name);",
]

# Company metrics — financial magnitudes (₹/%/bps/$bn/GW) lifted from concall
# prose. The newsletters are dense with figures ("₹2,75,972 crore revenue",
# "140-150 bps EBITDA expansion", "$400 mn bond"); before this table they
# surfaced only as guidance-event `%` or acquisition deal-value. This is the
# narrow capture arm of D1 (the deferred full metrics/time-series layer): it
# stores the figure + its verbatim provenance + a best-effort metric_label,
# but does NOT build the cross-edition tracking view D1 envisioned. The
# newsletters are the recurring source that made D1's deferral rationale moot.
COMPANY_METRICS_DDL = """
CREATE TABLE IF NOT EXISTS company_metrics (
    id            INTEGER PRIMARY KEY,
    entity        TEXT NOT NULL
                     REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    metric_label  TEXT,                 -- revenue|ebitda_margin|capex|aum|growth|...
    value_raw     TEXT NOT NULL,        -- "₹2,75,972 crore" | "140-150 bps" | "10%"
    value_num     REAL,                 -- parsed numeric (range lower bound)
    unit          TEXT,                 -- crore|lakh|bps|percent|bn_usd|gw|mw|x
    period        TEXT,                 -- "Q1 FY27" | "FY28" | "full year" (best-effort)
    as_of_edition TEXT,
    source_quote  TEXT,                 -- verbatim line it came from (provenance)
    source_ref    TEXT NOT NULL,        -- "derive:metrics:<newsletter_stem>:<line>"
    properties    TEXT NOT NULL DEFAULT '{}',
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    agent_id      TEXT,                 -- provenance agent (register in provenance_agents first)
    source_tier   TEXT,                 -- external|derive|regulator|manual|migration
    consolidated  INTEGER,             -- 1|0|NULL — scope flag promoted from properties
                                        -- (grain proposal §3.1; backfilled, ingest writes it)
    CHECK (json_valid(properties))
);
"""

COMPANY_METRICS_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_metrics_entity_label ON company_metrics(entity, metric_label);",
    "CREATE INDEX IF NOT EXISTS idx_metrics_edition ON company_metrics(as_of_edition);",
]

# Certified grain view (proposal archive/database/company_metrics_grain_and_bank §3.1,
# operator ruling A1 2026-11-11: both scopes kept, keyed by consolidated).
# One row per (entity, metric_label, period, consolidated) — the latest filing
# within scope, ties broken by the newest id. Rows with a NULL key part (period
# or metric_label) pass through unfiltered. The filing timestamp is the
# 14-digit day-first stamp in the NSE source_ref suffix ('_DDMMYYYYHHMMSS_WEB.xml'),
# reordered to YYYYMMDDHHMMSS so plain string comparison is chronological;
# rows without one (yfinance/derive) sort last within their partition.
# Read-time certification only — the raw table stays append-only (write-time
# dedup was rejected: it destroys provenance).
COMPANY_METRICS_RULED_VIEW_DDL = """
CREATE VIEW IF NOT EXISTS company_metrics_ruled AS
SELECT * FROM company_metrics WHERE period IS NULL OR metric_label IS NULL
UNION ALL
SELECT * FROM company_metrics WHERE id IN (
    SELECT id FROM (
        SELECT id, ROW_NUMBER() OVER (
            PARTITION BY entity, metric_label, period, consolidated
            ORDER BY CASE WHEN source_ref GLOB '*_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_WEB.xml'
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

GRAPH_ANALYTICS_DDL = """
CREATE TABLE IF NOT EXISTS graph_analytics (
    entity_name TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    metric      TEXT NOT NULL,
    value       TEXT NOT NULL,
    computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- PK column order is metric-first (Bundle P3, 2026-07-27). Every hot query
    -- is `WHERE metric = ? [ORDER BY entity_name]` (/api/graph/metrics/<metric>,
    -- /api/graph/analytics/<metric>); metric-first turns a full SCAN into a
    -- prefix SEARCH and satisfies the ORDER BY for free. No query filters by
    -- entity_name alone (the resolver filters by entity first, then metric),
    -- so the previous (entity_name, metric) order served no access pattern.
    -- Safe to reverse: all consumers use named-column access; the only upsert
    -- is INSERT OR REPLACE (column-order-agnostic); DuckDB never reads this
    -- table. The live DB is brought into conformance by rebuild_schema.py.
    PRIMARY KEY (metric, entity_name)
);
"""

PPR_RESULTS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS ppr_results (
    seed        TEXT NOT NULL,
    entity      TEXT NOT NULL REFERENCES entities(name) ON DELETE CASCADE,
    score       REAL NOT NULL,
    alpha       REAL NOT NULL DEFAULT 0.85,
    computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- PK seed-first (ppr_results_table §2): every hot query is
    -- `WHERE seed = ? ORDER BY score DESC`. Mirrors the Bundle-P3
    -- metric-first argument for graph_analytics.
    PRIMARY KEY (seed, entity)
);
"""

PPR_RESULTS_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_ppr_results_seed_rank ON ppr_results(seed, score DESC);
"""

# Two-statement bundle kept for rebuild_schema.py consumers that execute
# statements one at a time via executescript-style splitting.
PPR_RESULTS_DDL = PPR_RESULTS_TABLE_DDL + PPR_RESULTS_INDEX_DDL

RELATIONS_VIEW_DDL = """
CREATE VIEW IF NOT EXISTS relations AS
    SELECT source, target, edge_type AS relation_type
    FROM graph_edges
"""


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _view_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _object_kind(conn, name: str) -> str | None:
    row = conn.execute("SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
    return row[0] if row else None


def migrate(verbose: bool = True) -> dict:  # noqa: C901
    """Run the migration. Returns a stats dict."""
    conn = connect(DB_PATH)
    stats: dict = {}
    try:
        conn.execute("BEGIN")
        n_relations_before = (
            conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
            if _table_exists(conn, "relations")
            else 0
        )

        # 0. entities table + production indexes. Must precede graph_edges and
        #    graph_analytics (both FK-reference entities(name)). IF NOT EXISTS
        #    makes this a no-op on the live DB; the value is on fresh builds /
        #    rebuilds (Bundle E1).
        conn.execute(ENTITIES_DDL)
        for idx in ENTITIES_INDEXES:
            conn.execute(idx)

        # 1. graph_edges table
        conn.execute(GRAPH_EDGES_DDL)
        for idx in GRAPH_EDGES_INDEXES:
            conn.execute(idx)

        # 1b. Case-insensitive index on entities.name so the COLLATE NOCASE
        #     resolver used by every /api/graph/<name> request searches instead
        #     of scans. (Bundle C2.)
        conn.execute(ENTITIES_NAME_NOCASE_INDEX)

        # 2. graph_analytics table
        conn.execute(GRAPH_ANALYTICS_DDL)

        # 2a-ppr. ppr_results (ppr_results_table §2): seed-keyed PPR
        #     results. IF NOT EXISTS makes this a no-op on existing DBs;
        #     fresh builds land it with the rest. sqlite3 executes one
        #     statement per call — table and index separately.
        conn.execute(PPR_RESULTS_TABLE_DDL)
        conn.execute(PPR_RESULTS_INDEX_DDL)

        # 2b. events table (D7 — temporal spine). IF NOT EXISTS makes this a
        #     no-op on existing DBs; the value is on fresh builds. FK->entities.
        conn.execute(EVENTS_DDL)
        for idx in EVENTS_INDEXES:
            conn.execute(idx)

        # 2c. quotes + company_metrics (derive_insights capture layer). Both
        #     IF NOT EXISTS -> no-op on existing DBs; created on fresh builds
        #     or when migrate() runs against a pre-quotes DB. FK->entities.
        conn.execute(QUOTES_DDL)
        for idx in QUOTES_INDEXES:
            conn.execute(idx)
        # 2c-date. quotes date columns (v18, quote_edition_dating): ALTER-based
        #     like every live-table extension; idempotent via column check.
        q_cols = {r[1] for r in conn.execute("PRAGMA table_info(quotes)")}
        for col, decl in QUOTES_DATE_COLUMNS:
            if col not in q_cols:
                conn.execute(f"ALTER TABLE quotes ADD COLUMN {col} {decl}")  # noqa: S608 -- fixed identifier names
        conn.execute(COMPANY_METRICS_DDL)
        for idx in COMPANY_METRICS_INDEXES:
            conn.execute(idx)

        # 2c-grain. company_metrics.consolidated — ALTER-based promotion from
        #     the properties JSON (grain proposal §3.1); idempotent via column
        #     check. The backfill re-runs harmlessly; ingest writes the column
        #     directly going forward. Then the certified-grain view.
        cm_cols = {r[1] for r in conn.execute("PRAGMA table_info(company_metrics)")}
        if "consolidated" not in cm_cols:
            conn.execute("ALTER TABLE company_metrics ADD COLUMN consolidated INTEGER")
        conn.execute(
            "UPDATE company_metrics SET consolidated = json_extract(properties, '$.consolidated') "
            "WHERE consolidated IS NULL AND json_extract(properties, '$.consolidated') IS NOT NULL"
        )
        conn.execute(COMPANY_METRICS_RULED_VIEW_DDL)

        # 2d. hyper_edges + hyper_incidences (hypergraph incidence layer,
        #     hypergraph_incidence_hyx proposal 2026-09-13). IF NOT EXISTS ->
        #     no-op on existing DBs; created on fresh builds / first migrate.
        #     hyper_edges must precede hyper_incidences (FK target).
        conn.execute(HYPER_EDGES_DDL)
        for idx in HYPER_EDGES_INDEXES:
            conn.execute(idx)
        conn.execute(HYPER_INCIDENCES_DDL)
        for idx in HYPER_INCIDENCES_INDEXES:
            conn.execute(idx)

        # 2e. S9: events.counterparty_entity — ALTER-based (CREATE IF NOT
        #     EXISTS cannot extend a live table); idempotent via column check.
        ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
        if "counterparty_entity" not in ev_cols:
            conn.execute(
                "ALTER TABLE events ADD COLUMN counterparty_entity TEXT "
                "REFERENCES entities(name) ON UPDATE CASCADE ON DELETE SET NULL"
            )

        # 3. Backfill from legacy relations table (if it still exists as a table)
        backfilled = 0
        if _table_exists(conn, "relations"):
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO graph_edges
                    (source, target, edge_type, weight, properties, source_ref, symmetric)
                SELECT source, target, relation_type, 1.0, '{}',
                       'migration:relations', 0
                FROM relations
                """
            )
            backfilled = cur.rowcount or 0

        # 4. Replace legacy relations TABLE with a VIEW (idempotent)
        #    Drop the table only if it still exists as a table.
        if _table_exists(conn, "relations"):
            conn.execute("DROP TABLE relations")
        conn.execute("DROP VIEW IF EXISTS relations")
        conn.execute(RELATIONS_VIEW_DDL)

        conn.commit()

        # 5. Stats
        stats["relations_rows_before"] = n_relations_before
        stats["graph_edges_backfilled"] = backfilled
        stats["graph_edges_total"] = conn.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
        stats["relations_view_rows"] = conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
        stats["object_kind_relations"] = _object_kind(conn, "relations")
        stats["object_kind_graph_edges"] = _object_kind(conn, "graph_edges")
        stats["object_kind_graph_analytics"] = _object_kind(conn, "graph_analytics")
        stats["object_kind_events"] = _object_kind(conn, "events")
        stats["object_kind_hyper_edges"] = _object_kind(conn, "hyper_edges")
        stats["object_kind_hyper_incidences"] = _object_kind(conn, "hyper_incidences")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    if verbose:
        # 6. Version markers (ppr_results_table §4): user_version /
        #    schema_version → EXPECTED. ensure_db_meta is the documented
        #    one-shot migration (idempotent: re-seeds db_meta, re-creates
        #    the generation triggers, sets PRAGMA user_version). Runs after
        #    the main transaction so its own commit cannot half-land the
        #    DDL; a failure here leaves the tables created and the bump
        #    retryable by re-running this script.
        ensure_db_meta(connect(DB_PATH))
        print("== relations → graph_edges migration ==")
        for k, v in stats.items():
            print(f"  {k:32} {v}")
    return stats


if __name__ == "__main__":
    migrate()
