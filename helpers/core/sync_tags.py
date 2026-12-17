#!/usr/bin/env python3
# ruff: noqa: S101, S110, UP037
"""
Sync note tags into the SQLite `entity_tags` table (normalized, searchable).

The markdown notes under findata/ are the single source of truth for tags. This
helper rebuilds `entity_tags` (one row per entity x tag) from each note's YAML
front matter so tags can be queried in SQL without scanning the filesystem.

Only these categories are mirrored (see project decision):
    entity_type/   sector/   market_cap/   subsector/   holding_company/

Design:
- Full rebuild each run (DELETE + reinsert) -> idempotent, self-correcting,
  no stale rows from deleted entities.
- Entity -> note joined via entities.file_path (the sync contract, see
  doc/design/architecture.md §5). Notes whose entity has no resolvable file_path are
  skipped and reported — except the legitimately fileless types
  (sub_sector/theme/institution/country, see FILELESS_ENTITY_TYPES), which are
  silently skipped like database_integrity_check.py does.
- The `enhanced_tags` TEXT column on entities has been retired in favour of
  this normalized table.
- E5a: sector_classification is also derived from the note's sector/* tag,
  making notes the single source of truth for sector. The PascalCase column
  value is derived from the lowercase tag slug via the canonical sector set
  (helpers/validators/static_checks.py). Rows already matching are skipped
  (IS NOT), so a no-op sync writes nothing.

Usage:
    python3 helpers/core/sync_tags.py            # rebuild, exit 0 on success
    python3 helpers/core/sync_tags.py --db PATH  # alternate DB
    python3 helpers/core/sync_tags.py --report   # print per-category breakdown

Exit codes: 0 success, 1 DB not found / fatal error.
"""

import argparse
import sys
from pathlib import Path

# Repo root: helpers/core/sync_tags.py -> parents[2]. Must be on sys.path
# BEFORE the `from helpers.core.db import connect` below so the script works
# when invoked as a subprocess (make sync-tags, maint.py --full) the same way
# it works under pytest's import.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
DUCKDB_DEFAULT_PATH = _REPO_ROOT / "memory" / "research.duckdb"

from helpers.core.countries import COUNTRY_VOCABULARY  # noqa: E402
from helpers.core.db import connect  # noqa: E402
from helpers.core.duckdb_shared import on_wire  # noqa: E402
from helpers.core.vec_search import _is_duckdb_conn  # noqa: E402
from helpers.graph.sector_membership import SECTOR_HYPER_TYPE  # noqa: E402
from helpers.validators.static_checks import CANONICAL_SECTORS  # noqa: E402
from helpers.core.frontmatter import (  # noqa: E402
    extract_tags as split_front_matter,
    split_frontmatter,
    yaml_safe_load,
)

try:
    from helpers.core.corpus import Corpus  # noqa: E402  # S1b shared walk

    _HAS_CORPUS = True
except ImportError:  # pragma: no cover
    Corpus = None  # type: ignore[assignment]
    _HAS_CORPUS = False

# Only these tag categories are mirrored into the DB.
# HISTORY: originally entity_type/sector/market_cap/subsector, plus
# holding_company (the one purpose-built namespace beyond the original 4, for
# the "show me holding companies" / "exclude pure holding shells" query use
# case). The four C1 namespaces below — geography/business_model/risk_investment
# /investment_theme — were long DEFERRED (no concrete query use case when
# ALLOWED_CATEGORIES was first written), which silently dropped ~3,100 tags that
# the notes carried in YAML (findata_corpus_audit.md C1). They are now admitted
# (2026-07-30, D3): they carry real classification signal, and investment_theme
# in particular underpins the D4 cross-sector theme layer. Verify_notes now
# WARNS on values outside the known-good set per namespace, so adding a
# namespace here does not invite uncontrolled sprawl.
ALLOWED_CATEGORIES = (
    "entity_type",
    "sector",
    "market_cap",
    "subsector",
    "holding_company",
    "geography",
    "business_model",
    "risk_investment",
    "investment_theme",
)

# Entity types that are legitimately fileless — the same exemption as
# database_integrity_check.py: sub_sectors are intra-sector facets with no
# dedicated note (M4), themes are cross-sector nodes whose membership lives
# in exposed_to edges, not markdown (D4), institutions come from the
# yfinance holders pass (E5), and indices are constituent-set nodes derived
# from the sidecar (index-membership fill). An empty file_path on these
# types is by design, so they are skipped without a warning.
FILELESS_ENTITY_TYPES = ("sub_sector", "theme", "institution", "country", "exchange", "index")

# Reverse map: lowercase sector slug (as it appears in `sector/*` tags) -> the
# canonical PascalCase form stored in entities.sector_classification. Tags are
# guaranteed lowercase + canonical by check_tag_canonicalization(), so this is
# an unambiguous bijection (Bundle E5a — notes are the single source of truth,
# and sector_classification is derived from the note tag, not written
# independently).
_SECTOR_SLUG_TO_CANONICAL = {s.lower(): s for s in CANONICAL_SECTORS}


def allowed_tags(tags):
    out = []
    for t in tags:
        t = t.strip()
        cat = t.split("/", 1)[0]
        if cat in ALLOWED_CATEGORIES and "/" in t:
            out.append(t)
    return out


def _authored_subsector(text: str) -> str | None:
    """D7: read the named ``subsector:`` frontmatter field -> tag slug.

    Company notes only. The slug mirrors the derive-side normalization
    (lowercase, spaces/hyphens -> underscores — helpers/graph/
    derive_hyperedges.py `_norm_subsector`); authored-canonical discipline
    (value must be an existing sub_sector entity) is enforced in the
    derive lane's worklist, not here.
    """
    _dashes, yaml_body, _rest = split_frontmatter(text)
    if not yaml_body:
        return None
    try:
        fields = yaml_safe_load(yaml_body) or {}
    except Exception:  # noqa: BLE001, S112 — malformed YAML must not kill the sync
        return None
    value = fields.get("subsector") if isinstance(fields, dict) else None
    if not value or not isinstance(value, str):
        return None
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def company_geo_violations(entity_type: str, tags: list[str]) -> list[str]:
    """geography/* tags a COMPANY note may not carry (A3 activation).

    Company geography is the ticker-derived home-market vocabulary (the
    listed_in target set, helpers/core/countries.py). Sector/super-sector
    notes are EXEMPT — their geography tags describe coverage and
    legitimately include global (31 india / 15 global rows, zero slop,
    measured 2026-09-09). Violating tags are dropped from the mirror and
    warned, so slop can never re-enter entity_tags through a new note.
    """
    if entity_type != "company":
        return []
    return [
        t
        for t in tags
        if t.startswith("geography/") and t.split("/", 1)[1] not in COUNTRY_VOCABULARY
    ]


# Source-note tag namespaces mirrored into note_tags (newsletter_notes_
# adoption.md S4). Separate whitelist from ALLOWED_CATEGORIES: these describe
# newsletter EDITION notes (series/publisher, company/ coverage later). Since
# the OKF edition backfill (2026-08-19) editions DO have entity rows
# (entity_type='edition'), but their tags stay in note_tags — an edition with
# zero entity_tags rows is expected, not drift.
NOTE_TAG_CATEGORIES = ("series", "publisher", "company")


def _bulk_insert(conn, table: str, cols: tuple[str, str], rows: list[tuple[str, str]]) -> None:
    """INSERT OR IGNORE semantics in ONE statement on DuckDB.

    DuckDB's python ``executemany`` executes the prepared statement once
    per row (~1.9 ms each on a PK-indexed table — the sync_tags perf leg
    spent 13.8 s on 7,431 tag inserts; proposal
    sync_tags_duckdb_setbased). Register the rows as an Arrow relation
    and insert set-wise: SELECT DISTINCT carries INSERT OR IGNORE's
    duplicate tolerance without interpolating SQL literals. SQLite keeps
    ``executemany`` — per-statement overhead is microseconds there.
    """
    if not rows:
        return
    if not _is_duckdb_conn(conn):
        conn.executemany(
            f"INSERT OR IGNORE INTO {table} ({cols[0]}, {cols[1]}) VALUES (?, ?)",  # noqa: S608  # table/cols are call-site literals (entity_tags/note_tags)
            rows,
        )
        return
    import pyarrow as pa  # lazy: only the DuckDB research store needs it

    # helpers.core.db.connect returns a _DuckDBConn PROXY exposing .raw;
    # register/unregister live on the raw connection, not on the proxy.
    raw = getattr(conn, "raw", conn)
    rel = pa.table({cols[0]: [r[0] for r in rows], cols[1]: [r[1] for r in rows]})
    raw.register("_sync_tags_bulk", rel)
    try:
        conn.execute(
            f"INSERT INTO {table} ({cols[0]}, {cols[1]}) "  # noqa: S608  # table/cols are call-site literals
            f"SELECT DISTINCT {cols[0]}, {cols[1]} FROM _sync_tags_bulk"  # noqa: S608  # same literals
        )
    finally:
        try:
            raw.unregister("_sync_tags_bulk")
        except Exception:  # noqa: S110  # cleanup best-effort; never mask the write error
            pass


def _apply_sector_updates(conn, sector_updates: list[tuple[str, str]]) -> int:
    """Derive entities.sector_classification in ONE UPDATE on DuckDB.

    Same IS DISTINCT FROM guard as the old per-row sweep: already-matching
    rows are untouched. DuckDB wire connections report rowcount -1 for
    UPDATE — clamp to 0 as the old code did. SQLite keeps ``executemany``.

    Quack-wire exception (2026-12-17): the wire has no plan for
    ``UPDATE ... FROM`` (``PlanUpdate not implemented`` — same family as
    its PlanDelete limit), so a served store takes plain per-row UPDATEs
    with inlined params instead; the batch is pre-filtered mismatches,
    tens of rows, milliseconds.
    """
    if not sector_updates:
        return 0
    updates = list(dict.fromkeys(sector_updates))  # first wins, like the sweep
    if not _is_duckdb_conn(conn):
        cur = conn.cursor()
        cur.executemany(
            "UPDATE entities SET sector_classification = ? "
            "WHERE name = ? AND sector_classification IS DISTINCT FROM ?",
            [(canonical, name, canonical) for canonical, name in updates],
        )
        return max(cur.rowcount or 0, 0)
    if on_wire(conn):
        changed = 0
        for canonical, name in updates:
            cur = conn.execute(
                "UPDATE entities SET sector_classification = ? "
                "WHERE name = ? AND sector_classification IS DISTINCT FROM ?",
                (canonical, name, canonical),
            )
            changed += max(cur.rowcount or 0, 0)
        return changed

    import pyarrow as pa  # lazy: only the DuckDB research store needs it

    raw = getattr(conn, "raw", conn)
    rel = pa.table(
        {
            "canonical": [canonical for canonical, _ in updates],
            "name": [name for _, name in updates],
        }
    )
    raw.register("_sync_tags_sector", rel)
    try:
        cur = conn.execute(
            "UPDATE entities SET sector_classification = s.canonical "
            "FROM _sync_tags_sector s "
            "WHERE entities.name = s.name "
            "AND entities.sector_classification IS DISTINCT FROM s.canonical"
        )
    finally:
        try:
            raw.unregister("_sync_tags_sector")
        except Exception:  # noqa: S110  # cleanup best-effort; never mask the write error
            pass
    return max(cur.rowcount or 0, 0)


def _bulk_put_sector_membership(conn, pairs: list[tuple[str, str]]) -> int:
    """Set-based D17 sweep: the same contract as one
    ``put_sector_membership(..., preserve_source_ref=True)`` per pair, but
    O(1) statements on DuckDB.

    The per-company loop is 1,216 x (edge SELECT + incidence INSERT) —
    7.57 s on the scratch store, the whole residual after S1/S2 (proposal
    sync_tags_duckdb_setbased S4). SQLite keeps the old loop; its tests
    pin that path.
    """
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        return 0
    if not _is_duckdb_conn(conn):
        from helpers.graph.sector_membership import put_sector_membership

        added = 0
        for canonical, name in pairs:
            if put_sector_membership(
                conn,
                name,
                canonical,
                source_ref="sync_tags",
                preserve_source_ref=True,
            ):
                added += 1
        return added

    if on_wire(conn):
        # The wire cannot plan statements referencing a client-registered
        # relation (same family as its PlanUpdate/PlanDelete limits), so
        # the registered-Arrow set-based path below is out. pairs are
        # pre-filtered to real tag additions (tens of rows): resolve each
        # edge id, skip existing incidences via SELECT, INSERT VALUES for
        # the rest — plain param statements only.
        from helpers.graph.sector_membership import _refresh_member_count

        edges = {
            label: int(edge_id)
            for label, edge_id in conn.execute(
                "SELECT label, id FROM hyper_edges WHERE edge_type = ?",
                (SECTOR_HYPER_TYPE,),
            ).fetchall()
        }
        for label in sorted({canonical for canonical, _ in pairs} - edges.keys()):
            conn.execute(
                "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES (?, ?, ?)",
                (SECTOR_HYPER_TYPE, label, "sector_membership"),
            )
        edges = {
            label: int(edge_id)
            for label, edge_id in conn.execute(
                "SELECT label, id FROM hyper_edges WHERE edge_type = ?",
                (SECTOR_HYPER_TYPE,),
            ).fetchall()
        }
        added = 0
        touched: set[int] = set()
        for canonical, name in pairs:
            edge_id = edges.get(canonical)
            if edge_id is None:
                continue
            hit = conn.execute(
                "SELECT 1 FROM hyper_incidences WHERE edge_id = ? AND entity_name = ? LIMIT 1",
                (edge_id, name),
            ).fetchone()
            if hit:
                continue
            conn.execute(
                "INSERT INTO hyper_incidences (edge_id, entity_name, valid_from, valid_to) "
                "VALUES (?, ?, NULL, NULL)",
                (edge_id, name),
            )
            added += 1
            touched.add(edge_id)
        for edge_id in sorted(touched):  # steady state is none — rare restamp
            _refresh_member_count(conn, edge_id)
        return added

    import pyarrow as pa  # lazy: only the DuckDB research store needs it

    raw = getattr(conn, "raw", conn)
    rel = pa.table({"canonical": [c for c, _ in pairs], "name": [n for _, n in pairs]})
    edges = {
        label: int(edge_id)
        for label, edge_id in conn.execute(
            "SELECT label, id FROM hyper_edges WHERE edge_type = ?",
            (SECTOR_HYPER_TYPE,),
        ).fetchall()
    }
    missing = sorted({canonical for canonical, _ in pairs} - edges.keys())
    if missing:
        conn.executemany(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES (?, ?, ?)",
            [(SECTOR_HYPER_TYPE, label, "sector_membership") for label in missing],
        )
        edges.update(
            (label, int(edge_id))
            for label, edge_id in conn.execute(
                "SELECT label, id FROM hyper_edges WHERE edge_type = ?",
                (SECTOR_HYPER_TYPE,),
            ).fetchall()
        )
    raw.register("_sync_tags_membership", rel)
    try:
        new_pairs = conn.execute(
            "SELECT p.canonical, p.name FROM _sync_tags_membership p "
            "JOIN hyper_edges he ON he.label = p.canonical "
            "AND he.edge_type = ? "
            "WHERE NOT EXISTS (SELECT 1 FROM hyper_incidences hi "
            "WHERE hi.edge_id = he.id AND hi.entity_name = p.name)",
            (SECTOR_HYPER_TYPE,),
        ).fetchall()
        # INSERT OR IGNORE keeps the loop's idempotence; one statement for
        # all companies instead of one per company.
        conn.execute(
            "INSERT OR IGNORE INTO hyper_incidences "
            "(edge_id, entity_name, valid_from, valid_to) "
            "SELECT he.id, p.name, NULL, NULL FROM _sync_tags_membership p "
            "JOIN hyper_edges he ON he.label = p.canonical "
            "AND he.edge_type = ?",
            (SECTOR_HYPER_TYPE,),
        )
    finally:
        try:
            raw.unregister("_sync_tags_membership")
        except Exception:  # noqa: S110  # cleanup best-effort; never mask the write error
            pass
    if new_pairs:
        # Mirror put_sector_membership's n_members restamp for edges that
        # actually gained rows (rare — steady state is 0 new incidences).
        from helpers.graph.sector_membership import _refresh_member_count

        for edge_id in sorted({edges[canonical] for canonical, _ in new_pairs}):
            _refresh_member_count(conn, edge_id)
    return len(new_pairs)


def rebuild_note_tags(conn, root: Path | None = None) -> tuple[int, int]:
    """Rebuild ``note_tags`` (note_path x tag) from the source trees.

    Full rebuild (DELETE + reinsert) mirroring entity_tags: the notes' YAML
    is the single source of truth. Trees are the DIR_TO_TYPE entries typed
    ``newsletter`` (helpers/validators/frontmatter_schema.py) — a future
    source tree registers there and is picked up here automatically.
    Chrome (image maps, images/) is skipped like everywhere else. Returns
    (notes_with_tags, tag_rows_inserted).
    """
    root = Path(root or _REPO_ROOT)
    from helpers.validators.frontmatter_schema import DIR_TO_TYPE

    trees = sorted(d for d, t in DIR_TO_TYPE.items() if t == "newsletter")
    bulk: list[tuple[str, str]] = []
    for d in trees:
        tree_dir = root / "findata" / d
        if not tree_dir.is_dir():
            continue
        for p in sorted(tree_dir.rglob("*.md")):
            if p.name == "image_map.md" or "images" in p.parts:
                continue
            tags = split_front_matter(p.read_text(encoding="utf-8", errors="replace"))
            for t in tags:
                t = t.strip()
                if t.split("/", 1)[0] in NOTE_TAG_CATEGORIES and "/" in t:
                    bulk.append((p.relative_to(root).as_posix(), t))
    with conn:
        conn.execute("DELETE FROM note_tags")
        _bulk_insert(conn, "note_tags", ("note_path", "tag"), bulk)
    return len({n for n, _ in bulk}), len(bulk)


def _sync_from_corpus(  # noqa: C901
    corpus, conn
) -> tuple[
    list[tuple[str, str]],
    list[str],
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str]],
]:
    """S1b fast path: bulk + sector_updates from a pre-loaded Corpus (no re-walk)."""
    by_path = corpus.by_path()
    rows = conn.execute(
        "SELECT name, file_path, entity_type FROM entities ORDER BY name"
    ).fetchall()
    bulk: list[tuple[str, str]] = []
    no_tags: list[str] = []
    missing_files: list[tuple[str, str]] = []
    unknown_sectors: list[tuple[str, str]] = []
    sector_updates: list[tuple[str, str]] = []
    geo_slop_rows: list[tuple[str, str]] = []
    for name, file_path, entity_type in rows:
        if not file_path:
            if entity_type not in FILELESS_ENTITY_TYPES:
                missing_files.append((name, "(empty path)"))
            continue
        # Corpus may be relative (findata/...) or absolute; DB is repo-relative, try both + suffix fallback
        note = by_path.get(Path(file_path)) or by_path.get(_REPO_ROOT / file_path)
        if note is None:
            # suffix fallback for cache with opposite root form
            for kk, vv in by_path.items():
                if kk.as_posix().endswith(file_path) or Path(file_path).as_posix() == kk.as_posix():
                    note = vv
                    break
            if note is None:
                missing_files.append((name, file_path))
                continue
        tags = allowed_tags(split_front_matter(note.text))
        if entity_type == "company":
            authored = _authored_subsector(note.text)
            if authored:
                tags.append(f"subsector/{authored}")  # D7 named-field mirror
        uniq = list(dict.fromkeys(tags))
        slop = company_geo_violations(entity_type, uniq)
        if slop:
            uniq = [t for t in uniq if t not in slop]
            geo_slop_rows.extend((name, t) for t in slop)
        if not uniq:
            if entity_type != "edition":
                no_tags.append(name)
            continue
        for t in uniq:
            bulk.append((name, t))
        # sector_classification E5a same as walk path — companies only.
        # A sector entity tags itself with its own sector (sector/automotive
        # on the Automotive sector note); writing that as membership made the
        # sector a member of its own hyperedge (42 self-incidences, caught by
        # integrity's sector_membership_endpoint_bad).
        if entity_type == "company":
            for t in uniq:
                if t.startswith("sector/"):
                    slug = t.split("/", 1)[1]
                    canon = _SECTOR_SLUG_TO_CANONICAL.get(slug)
                    if canon:
                        sector_updates.append((canon, name))
                    else:
                        unknown_sectors.append((name, t))
                    break
    return bulk, no_tags, missing_files, sector_updates, unknown_sectors, geo_slop_rows


def _print_warnings(  # noqa: C901
    missing_files: list[tuple[str, str]],
    no_tags: list[str],
    unknown_sectors: list[tuple[str, str]],
    geo_slop: list[tuple[str, str]] | None = None,
) -> None:
    """Shared scan-quality warnings — printed in both dry-run and apply modes."""
    if geo_slop:
        print(
            f"  [warn] {len(geo_slop)} non-vocabulary company geography tags dropped:",
            file=sys.stderr,
        )
        for n, tag in geo_slop[:20]:
            print(f"    - {n}: {tag}", file=sys.stderr)
        if len(geo_slop) > 20:
            print(f"    ... ({len(geo_slop) - 20} more)", file=sys.stderr)
    if missing_files:
        print(
            f"  [warn] {len(missing_files)} entities with unresolvable file_path:",
            file=sys.stderr,
        )
        for n, fp in missing_files[:20]:
            print(f"    - {n}: {fp}", file=sys.stderr)
        if len(missing_files) > 20:
            print(f"    ... ({len(missing_files) - 20} more)", file=sys.stderr)
    if no_tags:
        print(
            f"  [warn] {len(no_tags)} entities with no matching tags:",
            file=sys.stderr,
        )
        for n in no_tags[:20]:
            print(f"    - {n}", file=sys.stderr)
        if len(no_tags) > 20:
            print(f"    ... ({len(no_tags) - 20} more)", file=sys.stderr)
    if unknown_sectors:
        print(
            f"  [warn] {len(unknown_sectors)} entities with non-canonical sector tags:",
            file=sys.stderr,
        )
        for n, tag in unknown_sectors[:20]:
            print(f"    - {n}: {tag}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    ap = argparse.ArgumentParser(description="Sync note tags -> entity_tags table.")
    ap.add_argument(
        "--db",
        default=None,
        help="research store path (default: the live canonical store).",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="write entity_tags/note_tags + sector_classification (default: dry-run report)",
    )
    ap.add_argument(
        "--report", action="store_true", help="Print per-category breakdown after sync."
    )
    ap.add_argument(
        "--corpus",
        action="store_true",
        help="S1b: use helpers.core.corpus one walk+pool cache (shared across maint --full) instead of per-entity re-read.",
    )
    args = ap.parse_args(argv)

    db_path = Path(args.db) if args.db else DUCKDB_DEFAULT_PATH
    if not db_path.is_absolute():
        db_path = _REPO_ROOT / db_path
    if not db_path.exists():
        # build-route P4 deleted the SQLite host; resolve the DuckDB sibling.
        if db_path.suffix.lower() == ".db" and db_path.with_suffix(".duckdb").exists():
            db_path = db_path.with_suffix(".duckdb")
        else:
            print(f"ERROR: database not found: {db_path}", file=sys.stderr)
            return 1

    conn = connect(db_path)  # FK ON + WAL via canonical helper
    try:
        # Ensure table exists. SQLite keeps PK + FK with both cascades
        # (legacy donor); DuckDB parse-rejects CASCADE/SET NULL and the
        # canonical duckdb store has zero FK constraints, so the DuckDB
        # DDL carries no FK at all (cascade semantics are re-enacted in
        # code via swap_rewrite_flows).
        if _is_duckdb_conn(conn):
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entity_tags (
                    entity_name TEXT NOT NULL,
                    tag         TEXT NOT NULL,
                    PRIMARY KEY (entity_name, tag)
                );
                CREATE INDEX IF NOT EXISTS idx_entity_tags_tag ON entity_tags(tag);
                CREATE TABLE IF NOT EXISTS note_tags (
                    note_path TEXT NOT NULL,
                    tag       TEXT NOT NULL,
                    PRIMARY KEY (note_path, tag)
                );
                CREATE INDEX IF NOT EXISTS idx_note_tags_tag ON note_tags(tag);
                """
            )
        else:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entity_tags (
                    entity_name TEXT NOT NULL,
                    tag         TEXT NOT NULL,
                    PRIMARY KEY (entity_name, tag),
                    FOREIGN KEY (entity_name) REFERENCES entities(name)
                        ON DELETE CASCADE ON UPDATE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_entity_tags_tag ON entity_tags(tag);
                CREATE TABLE IF NOT EXISTS note_tags (
                    note_path TEXT NOT NULL,
                    tag       TEXT NOT NULL,
                    PRIMARY KEY (note_path, tag)
                );
                CREATE INDEX IF NOT EXISTS idx_note_tags_tag ON note_tags(tag);
                """
            )

        # S1b corpus fast path — one walk+pool shared across maint --full
        if args.corpus and _HAS_CORPUS:
            assert Corpus is not None  # ty: narrow  # noqa: S101  # ty narrow for Corpus | None
            corpus = Corpus.load(_REPO_ROOT / "findata", workers=4)
            (
                bulk,
                no_tags,
                missing_files,
                sector_updates,
                unknown_sectors,
                geo_slop_rows,
            ) = _sync_from_corpus(corpus, conn)
            # _sync_from_corpus counts bulk directly; seen_entities is len of bulk distinct handled there
            seen_entities = len({e for e, _ in bulk})
            # rebuild_note_tags still needs its own walk (newsletter trees) — keep existing call below
        else:
            rows = conn.execute(
                "SELECT name, file_path, entity_type FROM entities ORDER BY name"
            ).fetchall()

            missing_files = []
            no_tags = []
            unknown_sectors = []
            bulk = []
            sector_updates = []  # (canonical_pascalcase, name) for E5a
            geo_slop_rows = []  # (name, tag) company geography outside the vocabulary
            seen_entities = 0
            for name, file_path, entity_type in rows:
                if not file_path:
                    if entity_type not in FILELESS_ENTITY_TYPES:
                        missing_files.append((name, "(empty path)"))
                    continue
                fp = _REPO_ROOT / file_path
                if not fp.exists():
                    missing_files.append((name, file_path))
                    continue
                try:
                    text = fp.read_text(encoding="utf-8")
                except Exception as e:
                    missing_files.append((name, f"{file_path} (read error: {e})"))
                    continue
                tags = allowed_tags(split_front_matter(text))
                if entity_type == "company":
                    authored = _authored_subsector(text)
                    if authored:
                        tags.append(f"subsector/{authored}")  # D7 named-field mirror
                # dedupe while preserving order
                seen = set()
                uniq = []
                for t in tags:
                    if t not in seen:
                        seen.add(t)
                        uniq.append(t)
                slop = company_geo_violations(entity_type, uniq)
                if slop:
                    uniq = [t for t in uniq if t not in slop]
                    geo_slop_rows.extend((name, t) for t in slop)
                if not uniq:
                    # Edition notes carry only series/publisher/company tags,
                    # which rebuild_note_tags mirrors into note_tags — zero
                    # entity_tags rows is expected for them.
                    if entity_type != "edition":
                        no_tags.append(name)
                    continue
                seen_entities += 1
                for t in uniq:
                    bulk.append((name, t))

                # Derive sector_classification from the note's sector/* tag (E5a).
                # Notes are the single source of truth; the column becomes fully
                # derived from the tag, eliminating drift between the two stores.
                # Only applies to companies — sector_classification classifies
                # companies into sectors, so a sector entity tagging itself
                # (sector/automotive on the Automotive sector note) is ignored.
                if entity_type == "company":
                    sector_tag = next((t for t in uniq if t.startswith("sector/")), None)
                    if sector_tag:
                        slug = sector_tag.split("/", 1)[1]
                        canonical = _SECTOR_SLUG_TO_CANONICAL.get(slug)
                        if canonical:
                            sector_updates.append((canonical, name))
                        else:
                            unknown_sectors.append((name, sector_tag))

        if args.apply:
            # Full rebuild inside a transaction.
            with conn:
                conn.execute("DELETE FROM entity_tags")
                _bulk_insert(conn, "entity_tags", ("entity_name", "tag"), bulk)
                # E5a: derive sector_classification from the note's sector/* tag so
                # the column and the tag table stay in sync. IS DISTINCT FROM
                # (not !=) handles NULL correctly AND skips rows where the value
                # already matches — a no-op sync writes nothing. Entities without a
                # sector tag keep their existing value (non-destructive). DuckDB
                # parse-rejects plain `IS NOT <expr>` (only IS [NOT] NULL /
                # IS [NOT] DISTINCT FROM are valid); IS DISTINCT FROM is the
                # engine-neutral spelling with identical semantics (SQLite >= 3.39).
                sector_changed = _apply_sector_updates(conn, sector_updates)
                # D17 residual (2026-10-27 Zetwerk orphan): the incidence
                # store is canonical membership, but only create_entity /
                # move_sector used to write it — a note gaining its sector
                # via tags alone (stub upgrade, retag) orphaned in
                # check_orphan_companies until a hand repair.
                # preserve_source_ref: this sweep traverses every sector
                # roster and must not restamp edges it didn't author.
                membership_added = _bulk_put_sector_membership(conn, sector_updates)

            inserted = conn.execute("SELECT COUNT(*) FROM entity_tags").fetchone()[0]
            total_entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]

            # Source newsletter trees -> note_tags (S4; separate mirror from
            # entity_tags — editions have no entity rows).
            nt_notes, nt_tags = rebuild_note_tags(conn)

            print(
                f"sync_tags: {inserted} tags across {seen_entities} entities "
                f"(of {total_entities} total)."
            )
            print(f"note_tags: {nt_tags} tags across {nt_notes} source notes.")
            if sector_changed:
                print(
                    f"  sector_classification: {sector_changed} row(s) updated from note sector/* tags."
                )
            if membership_added:
                print(
                    f"  sector_membership: {membership_added} incidence(s) added "
                    "from note sector/* tags."
                )
        else:
            print(
                f"DRY-RUN: would rebuild entity_tags with {len(bulk)} rows across "
                f"{seen_entities} entities; sector_classification updates: "
                f"{len(sector_updates)}; note_tags rebuild deferred. Pass --apply to write."
            )
            if args.report:
                print("\n=== per-category breakdown (projected) ===")
                cats: dict[str, int] = {}
                sectors: dict[str, int] = {}
                for _, t in bulk:
                    cat = t.split("/", 1)[0] if "/" in t else ""
                    cats[cat] = cats.get(cat, 0) + 1
                    if t.startswith("sector/"):
                        sectors[t] = sectors.get(t, 0) + 1
                for cat, cnt in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0])):
                    print(f"  {cat:14s} {cnt:5d}")
                print("\n=== top sectors (projected) ===")
                for tag, cnt in sorted(sectors.items(), key=lambda kv: (-kv[1], kv[0]))[:12]:
                    print(f"  {cnt:4d}  {tag}")
            _print_warnings(missing_files, no_tags, unknown_sectors, geo_slop_rows)
            return 0

        _print_warnings(missing_files, no_tags, unknown_sectors, geo_slop_rows)

        if args.report:
            print("\n=== per-category breakdown ===")
            for cat, cnt in conn.execute(
                "SELECT substr(tag,1,instr(tag,'/')-1) AS cat, COUNT(*) "
                "FROM entity_tags GROUP BY cat ORDER BY 2 DESC"
            ):
                print(f"  {cat:14s} {cnt:5d}")
            print("\n=== top sectors ===")
            # GLOB (not LIKE) so the existing idx_entity_tags_tag (BINARY) is
            # used as a range search; LIKE 'sector/%' would fall back to a
            # SCAN. All sector tags are inserted lowercase by this script, so
            # the case-sensitivity of GLOB is a non-issue here.
            for tag, cnt in conn.execute(
                "SELECT tag, COUNT(*) FROM entity_tags WHERE tag GLOB 'sector/*' "
                "GROUP BY tag ORDER BY 2 DESC LIMIT 12"
            ):
                print(f"  {cnt:4d}  {tag}")
    finally:
        conn.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
