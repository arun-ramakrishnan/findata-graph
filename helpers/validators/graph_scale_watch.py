#!/usr/bin/env python3
"""Graph scale watch — the T1 tripwire the vault ladder promised.

doc/local/perf/graph_scaling.md (§T1 watch) names "the advisory tripwire on
e_all_und rows" as the watcher that fires Phase B (offline CSR substrate +
mmap query path + Mojo BFS lane). Until 2026-10-18 it was doctrine without
code: nothing read the count, so T1 could arrive silently. This advisory leg
is that watcher.

Thresholds (rows of the doubled undirected projection ``e_all_und``):

- < 500k            OK   — count + distance ratio to T1
- >= 500k (WARN)         — half-way to T1; start recording the growth driver
- >= 1M   (FIRE)         — exit 1: T1 reached, Phase B planning activates
- DB missing / locked    — SKIP line, exit 0 (a concurrent graph rebuild must
  not red the advisory gate; live-invariants owns rebuilds)

Read-only DuckDB open; two COUNT queries, sub-ms at any planned scale.

Chains-cap watch (longest_chains_cap_policy S3, 2026-10-19): a third
section reads the SQLite store and reports the edge-touched universe
against ``stats.CHAIN_CAP`` — below cap: exact; above: SAMPLED advisory
(lower-bound mode is sanctioned, exit stays 0). When the Rust
``graph_kernels`` extension is installed the cap does not bind: the
diagnostic returns exact all-roots stats and the watcher says so instead
of advertising the scipy fallback's sampled mode. Read-only; any read
failure is a SKIP line.

Hyper-scale watch (2026-11-02): the growth record's tail (09-25) saw the
hyper layer at h_edge 1,558 / 8,070 incidences; live is 11,693 / 51,554 —
a 6-7x surge no watcher covered. Three axes now read ``h_incidence`` on
the same handle: incidence count (the star-lane cost driver; WARN at the
100K bench posture, FIRE at 250K — the only exit-1 hyper axis), max
hyperedge cardinality (spectral lanes build operators up to max_k), and
the clique tax Σ C(m,2) (the dyadic-fallback wall the bench measured as
a louvain OOM at ~3.42M dyads). The latter two report only — measured
anchors, not gate lines.

Lane scope + layout ceiling (2026-12-05): the two report-only hyper WARNs
decide on LANE_SCOPE_FAMILIES and print the all-family numbers beside
them. A fourth line reports ``v_node`` against the whole-graph layout
ceiling, WARN at 80%.

Posture refresh (2026-12-11, S8 of new_areas_sweep_2026_12_10): live is
10,571 hyperedges / 117,399 incidences (the 12-05 census pair 4,149 /
106,639 aged out under the 2026-12-08 promoter_coalition re-derive — 6,841
coalition edges landed with the doubling, commit 1fcb2be03) — the
incidence WARN above is
PERMANENT at current data (the 2026-12-08 doubling, driver recorded in
graph_scaling.md: promoter_coalition 50,135 + event_deal 1,367, commit
1fcb2be03). Re-anchored bench posture: star lane at 120,043 incidences /
38,095 nodes builds in 0.24 s, fits K=100 in 7.32 s, peaks at 21 MB —
healthy, no wall; the constant is a re-anchor trigger, not a distress
signal. The lane-scope max-hyperedge WARN is likewise permanent (Nifty
1000 index edge, m=1,006 vs 1,000; the 6,075-member `india` edge does
NOT trip it — country is D21-excluded from FULL_SOURCES). A per-family
baseline instead of the flat 1,000 LANDED 2026-12-11 (S8, operator go):
FAMILY_MAX_BASELINE + _family_threshold below; behavior changed (the
Nifty 1000 index edge no longer trips the WARN).

Usage:
    python3 helpers/validators/graph_scale_watch.py [--check] [--db PATH]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

# Repo root: helpers/validators/graph_scale_watch.py -> parents[2]. House
# bootstrap — needed now that this watcher imports the chains cap from
# helpers.graph.stats (single source of truth, no drift).
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.graph.hyper_communities import FULL_SOURCES  # noqa: E402
from helpers.graph.stats import CHAIN_CAP  # noqa: E402

#: vault_scaling ladder T1 (graph_scaling.md §T1 watch): full BFS >100 ms
#: class, Phase B activation line.
T1_ROWS = 1_000_000

#: 50% of T1 — start recording the growth driver (to date: event density,
#: not note volume — graph_scaling.md §T1 watch).
WARN_ROWS = 500_000

#: Hyper axes, anchored 2026-11-02 on helpers/bench/hyper_scale_bench.py
#: (09-13 baseline re-run) + the live snapshot (51,554 incidences, max
#: hyperedge 850, clique tax 2,453,321 dyads). WARN 100K = the measured
#: bench posture — past it, re-anchor the star lane. FIRE 250K = ~5x live,
#: unmeasured territory — hyper Phase B.
#: Re-anchored 2026-12-11 (S8, operator go): live 117,399 — the WARN was
#: permanently tripped by the 12-08 doubling (driver in graph_scaling.md);
#: the 12-11 bench at 120,043 incidences / 38,095 nodes measured build
#: 0.21 s, fit100 5.36 s, peak 21 MB — the verified healthy anchor. WARN
#: re-anchored 100K -> 120K; live 117,399 sits below it again. FIRE 250K
#: unchanged (unmeasured).
H_INCIDENCE_WARN = 120_000
H_INCIDENCE_FIRE = 250_000

#: Per-family expected max hyperedge size (12-11 live census of the
#: cache, lane-scope families; operator go same day). The flat 1,000
#: WARN was PERMANENTLY tripped by the Nifty 1000 index edge (m=1,006,
#: legitimately ~1,000-wide) ever since #610 S4 put index in scope — a
#: family against its own baseline fires only on real growth instead.
#: Slack absorbs organic growth; the cost floor keeps tiny families
#: (event=4, jv=2) from warning on noise — the guard exists because
#: spectral/community lanes build operators up to max_k, and a <64-edge
#: star is not a cost event. A family absent from the table (new
#: source) keeps the flat MAX_HYPEREDGE_WARN floor. Re-anchor the
#: baselines at the next graph-reality refresh.
FAMILY_MAX_BASELINE = {
    "index": 1_006,
    "group": 276,
    "promoter_coalition": 229,
    "supply": 211,
    "subsidiary": 185,
    "sector": 107,
    "event_deal": 92,
    "theme": 89,
    "industry": 52,
    "sub_sector": 51,
    "edition": 36,
    "org_membership": 32,
    "event": 4,
    "jv": 2,
    "merger": 2,
    "demerger": 2,
}
FAMILY_MAX_SLACK = 1.25
FAMILY_MAX_COST_FLOOR = 64

#: Max hyperedge cardinality floor for families the baseline table does
#: not know (a brand-new source family). Known families decide against
#: FAMILY_MAX_BASELINE instead. Report-only.
MAX_HYPEREDGE_WARN = 1_000


def _family_threshold(family: str) -> int:
    """WARN threshold for one family's max hyperedge size."""
    base = FAMILY_MAX_BASELINE.get(family)
    if base is None:
        return MAX_HYPEREDGE_WARN
    return max(int(base * FAMILY_MAX_SLACK), FAMILY_MAX_COST_FLOOR)


#: Clique tax Σ C(m,2) — the dyadic-fallback wall. hyper_scale_bench
#: 09-13: louvain completed at 2.85M dyads (142.7 s) and DID NOT COMPLETE
#: at 3.42M (>440 s, OOM on the 14 GB box). Report-only: staying
#: hyper-native is already decided; this records the wall's approach.
#: 12-11 live: 29.55M all families / 2.82M in lane scope — OK in scope
#: (88 % of the tax is the 23 D21-excluded country giants).
CLIQUE_TAX_WARN = 3_400_000

#: Lane scope (2026-12-05, widened by #610 S4): FULL_SOURCES — the 14
#: D21 families (country excluded as the measured-degenerate giant
#: star). The two report-only WARNs decide on THIS scope, and
#: all-family numbers still print beside them. History: this comment
#: used to claim the scope was the union of the lanes' DEFAULT_SOURCES
#: with opt-in giants "carrying their own guards" — the #610 S4
#: widening made FULL_SOURCES the code truth and that story stale; the
#: Nifty 1000 index edge used to trip the max-hyperedge WARN every run
#: until the per-family baselines LANDED 2026-12-11
#: (FAMILY_MAX_BASELINE × FAMILY_MAX_SLACK, floor FAMILY_MAX_COST_FLOOR
#: — see those constants; the flat MAX_HYPEREDGE_WARN remains the
#: unknown-family fallback).
LANE_SCOPE_FAMILIES = FULL_SOURCES

#: Whole-graph layout ceiling anchor (helpers/graph/layout.py::
#: _MAX_NODES_NUMPY — the numpy ForceAtlas2 lane REFUSES above it, a
#: request-level 503 on /api/graph/cloud; the Rust kernel lane resolves
#: a higher 150k ceiling in code, scale_ladder S5). The watch stays on
#: the conservative numpy anchor: its 80% WARN fires before the
#: numpy-era wall regardless of which engine a refresh resolves.
#: Nothing watched the approach; live is 64% of it.
LAYOUT_MAX_NODES = 50_000
LAYOUT_WARN_FRACTION = 0.8


def _hyper_line(
    inc: int,
    max_edge: int,
    tax: int,
    scope_max: int | None = None,
    scope_tax: int | None = None,
    family_max: dict[str, int] | None = None,
) -> int:
    """Hyper-report lines given the counts (live or mirror). The two
    report-only WARNs decide on the lane-scope values when the cache
    carries family information (scope_max/scope_tax not None) and on the
    all-family values otherwise. Max-hyperedge: with per-family maxima
    (family_max) each lane family decides against its own baseline
    (FAMILY_MAX_BASELINE, 12-11 operator go); without them the flat
    MAX_HYPEREDGE_WARN floor applies, as before. Returns the exit-code
    contribution: 1 only on the h_incidence FIRE."""
    rc = 0
    scoped = scope_max is not None and scope_tax is not None
    if scoped:
        line = (
            f"hyper-scale-watch: h_incidence={inc:,} (max hyperedge={max_edge:,} all "
            f"families, {scope_max:,} in lane scope; clique tax={tax:,} / {scope_tax:,} dyads)"
        )
        dec_max, dec_tax = int(scope_max or 0), int(scope_tax or 0)
    else:
        line = (
            f"hyper-scale-watch: h_incidence={inc:,} "
            f"(max hyperedge={max_edge:,}, clique tax={tax:,} dyads)"
        )
        dec_max, dec_tax = max_edge, tax
    if inc >= H_INCIDENCE_FIRE:
        print(
            f"{line}\n"
            "hyper-scale-watch: FIRE — hyper Phase B: re-anchor "
            "hyper_scale_bench at live shape and budget the star lane "
            "(doc/local/perf/graph_scaling.md)."
        )
        rc = 1
    elif inc >= H_INCIDENCE_WARN:
        print(
            f"{line}\n"
            "hyper-scale-watch: WARN — past the measured 120K-incidence "
            "bench posture; re-anchor hyper_scale_bench and record the "
            "growth driver in graph_scaling.md."
        )
    else:
        print(f"{line} OK")
    if family_max is not None:
        offenders = [
            (family, observed)
            for family, observed in sorted(family_max.items(), key=lambda kv: (-kv[1], kv[0]))
            if observed >= _family_threshold(family)
        ]
        if offenders:
            detail = ", ".join(
                f"{f} {obs:,} >= threshold {_family_threshold(f):,}" for f, obs in offenders
            )
            print(
                f"hyper-scale-watch: WARN — max hyperedge over family baseline "
                f"({detail}; all families {max_edge:,}): "
                "spectral/community lanes build "
                "operators up to max_k; re-check lane budgets before the "
                "next giant-k probe."
            )
    elif dec_max >= MAX_HYPEREDGE_WARN:
        print(
            f"hyper-scale-watch: WARN — max hyperedge {dec_max:,} >= "
            f"{MAX_HYPEREDGE_WARN:,} in lane scope "
            f"({','.join(LANE_SCOPE_FAMILIES)}; all families {max_edge:,}): "
            "spectral/community lanes build "
            "operators up to max_k; re-check lane budgets before the "
            "next giant-k probe."
        )
    if dec_tax >= CLIQUE_TAX_WARN:
        print(
            f"hyper-scale-watch: WARN — clique tax {dec_tax:,} dyads in lane scope "
            f"(all families {tax:,}) at/above "
            "the measured louvain OOM anchor (~3.42M, hyper_scale_bench "
            "09-13): the dyadic projection is the OOM wall, but the "
            "bipartite-louvain lane (helpers/graph/bipartite_communities.py) "
            "reaches ARI parity on the incidence directly (Wall 4 probe "
            "2026-11-02) — prefer it over dyadic community analytics."
        )
    return rc


def _hyper_axes(
    con, inc_table: str = "h_incidence", edge_table: str = "h_edge"
) -> tuple[int, int, int, int | None, int | None, dict[str, int] | None]:
    """(incidences, max hyperedge, clique tax, lane-scope max, lane-scope
    tax, per-family maxima).

    The scope values are None when the cache carries no family information
    for its hyperedges (no ``h_edge`` table, or a join the engine refuses)
    — the caller then decides on the all-family numbers, as before 2026-12-05.
    Raises duckdb.CatalogException when the incidence table itself is absent.
    """
    row = con.execute(f"SELECT COUNT(*) FROM {inc_table}").fetchone()  # noqa: S608  # table names are this module's constants
    inc = int(row[0]) if row and row[0] is not None else 0
    sizes = f"(SELECT edge_id, COUNT(*) AS m FROM {inc_table} GROUP BY edge_id)"  # noqa: S608
    row = con.execute(
        f"SELECT COALESCE(MAX(m), 0), COALESCE(SUM(m * (m - 1) / 2), 0) FROM {sizes}"  # noqa: S608
    ).fetchone()
    max_edge = int(row[0] or 0)
    tax = int(row[1] or 0)
    try:
        per_family = con.execute(
            f"SELECT h.edge_type, MAX(s.m), SUM(s.m * (s.m - 1) / 2) "  # noqa: S608
            f"FROM {sizes} s JOIN {edge_table} h ON h.id = s.edge_id GROUP BY 1"
        ).fetchall()
    except duckdb.Error:
        return inc, max_edge, tax, None, None, None
    scope_max = 0
    scope_tax = 0
    family_max: dict[str, int] = {}
    for family, fam_max, fam_tax in per_family:
        if family in LANE_SCOPE_FAMILIES:
            scope_max = max(scope_max, int(fam_max or 0))
            scope_tax += int(fam_tax or 0)
            family_max[str(family)] = int(fam_max or 0)
    return inc, max_edge, tax, scope_max, scope_tax, family_max


def _hyper_watch(con) -> int:
    """Hyper-layer axes on an open live handle: query, then report via
    _hyper_line (shared with the mirror path). Returns the exit-code
    contribution (1 only on the h_incidence FIRE). Every read failure is
    a SKIP line, never a red (advisory leg).
    """
    try:
        inc, max_edge, tax, scope_max, scope_tax, family_max = _hyper_axes(con)
    except duckdb.CatalogException:
        print("hyper-scale-watch: SKIP — h_incidence not built yet in this cache")
        return 0
    except duckdb.Error as exc:
        print(f"hyper-scale-watch: SKIP — hyper tables unreadable ({exc})")
        return 0
    return _hyper_line(inc, max_edge, tax, scope_max, scope_tax, family_max)


def _layout_line(nodes: int) -> None:
    """Whole-graph layout ceiling — report-only (the solve refuses above
    the ceiling; the line records the approach so the lift is a decision,
    not a 503)."""
    ratio = nodes / LAYOUT_MAX_NODES
    line = f"layout-ceiling-watch: v_node={nodes:,} of {LAYOUT_MAX_NODES:,} ({ratio:.0%})"
    if ratio >= LAYOUT_WARN_FRACTION:
        print(
            f"{line} WARN — at/above {LAYOUT_WARN_FRACTION:.0%} of the ForceAtlas2 "
            "ceiling (helpers/graph/layout.py); size a lift before a refresh 503s."
        )
    else:
        print(f"{line} OK")


def _kernel_exact_chains() -> bool:
    """True when ``graph_kernels`` can serve exact all-roots chain stats.

    The watcher's cap line is only truthful for the scipy fallback: with
    the Rust kernel installed, ``stats.longest_chains`` ignores the cap
    and computes exact stats over every root. Probe the actual callable,
    not just the module, so a stripped build still advertises SAMPLED.
    """
    try:
        import graph_kernels
    except ImportError:
        return False
    return hasattr(graph_kernels, "all_pairs_bfs_stats")


# Lane-member count statements for _edge_touched_count, keyed by
# (graph_edges has edge_type, both hyper tables exist). Every entry is a
# literal: a missing edge_type column keeps every row (the ``''`` predicate
# is always true, as COALESCE(NULL, '') was).
_LANE_MEMBER_SQL: dict[tuple[bool, bool], str] = {
    (True, True): """
        SELECT COUNT(*) FROM entities WHERE name IN (
            SELECT source FROM graph_edges
            WHERE COALESCE(edge_type, '') != 'listed_on_index'
            UNION ALL
            SELECT target FROM graph_edges
            WHERE COALESCE(edge_type, '') != 'listed_on_index'
            UNION ALL
            SELECT hi.entity_name FROM hyper_incidences hi
            JOIN hyper_edges he ON he.id = hi.edge_id WHERE he.edge_type = 'sector'
            UNION ALL
            SELECT label FROM hyper_edges WHERE edge_type = 'sector'
        )
    """,
    (True, False): """
        SELECT COUNT(*) FROM entities WHERE name IN (
            SELECT source FROM graph_edges
            WHERE COALESCE(edge_type, '') != 'listed_on_index'
            UNION ALL
            SELECT target FROM graph_edges
            WHERE COALESCE(edge_type, '') != 'listed_on_index'
        )
    """,
    (False, True): """
        SELECT COUNT(*) FROM entities WHERE name IN (
            SELECT source FROM graph_edges WHERE '' != 'listed_on_index'
            UNION ALL
            SELECT target FROM graph_edges WHERE '' != 'listed_on_index'
            UNION ALL
            SELECT hi.entity_name FROM hyper_incidences hi
            JOIN hyper_edges he ON he.id = hi.edge_id WHERE he.edge_type = 'sector'
            UNION ALL
            SELECT label FROM hyper_edges WHERE edge_type = 'sector'
        )
    """,
    (False, False): """
        SELECT COUNT(*) FROM entities WHERE name IN (
            SELECT source FROM graph_edges WHERE '' != 'listed_on_index'
            UNION ALL
            SELECT target FROM graph_edges WHERE '' != 'listed_on_index'
        )
    """,
}


def _edge_touched_count(db: Path) -> int:
    """Edge-touched universe — the chains-cap denominator. Same SQL as
    ``stats.longest_chains``: entities touched by at least one non-index
    edge (isolated entities add distance-matrix cells, not chains).

    part_of/has_company retirement (2026-10-19): reads through
    ``edge_projection``. ``stats.longest_chains`` measures the DuckDB
    ``e_all_und`` substrate, which projects the retired pair out of the
    canonical sector hyperedges — so a raw ``graph_edges`` read here would
    undercount the denominator by every sector-only company (live: ~200
    companies whose only incident was their sector membership) and could
    report "exact" for a universe the exact lane cannot actually solve.
    """
    from helpers.core.db import connect

    con = connect(db, read_only=True)
    try:
        # The names live in SQL already: feeding the same relation (stored
        # dyads + the projected sector pair, minus the index family) as a
        # subquery replaces a 33,533-element Python IN-list. Measured
        # 2026-12-12: 1,071 ms -> 50 ms live, parity 33,533
        # (sql_rust_duckdb_items_2026_12_11 I1, in-list law L2).
        # Tolerance, same doctrine as edge_projection: narrow fixtures may
        # lack edge_type or the incidence store, so each part is probed.
        from helpers.core import db_engine

        cols = {r["name"] for r in db_engine.table_info(con, "graph_edges")}
        hyper_ok = db_engine.table_exists(con, "hyper_incidences") and db_engine.table_exists(
            con, "hyper_edges"
        )
        # One of four literal statements (_LANE_MEMBER_SQL): nothing is
        # interpolated, so no schema probe can reach the SQL text.
        sql = _LANE_MEMBER_SQL[("edge_type" in cols, hyper_ok)]
        row = con.execute(sql).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    finally:
        con.close()


def _mirror_axes(db: Path) -> tuple[int | None, int, int]:
    """Wall 5 S2: degrade to the parquet snapshot mirror when the live
    store is mid-rebuild (single-writer funnel holds the DuckDB lock).
    Reads the same structure axes from snapshots/parquet/duckdb (the CSR
    path's manifest-gated mirror). Returns (rows, directed, hyper_rc) —
    rows=None only if the mirror itself lacks e_all_und. Never raises for
    a missing mirror: primary None -> caller SKIPs as today. The mirror is
    structure-only and carries the same tables the watcher reads, so the
    counts are comparable (a rebuild is in flight, so the mirror may be
    one generation behind — that is the sanctioned degraded mode).
    """
    from helpers.maintenance.analytics.query import connect_snapshots

    try:
        con = connect_snapshots()
    except Exception:  # noqa: BLE001 — advisory leg: any mirror failure → SKIP
        return None, 0, 0
    try:
        try:
            row = con.execute("SELECT COUNT(*) FROM duckdb__e_all_und").fetchone()
            rows = int(row[0]) if row is not None else 0
        except duckdb.CatalogException:
            return None, 0, 0
        directed = 0
        try:
            row = con.execute("SELECT COUNT(*) FROM duckdb__e_dir").fetchone()
            directed = int(row[0]) if row is not None else 0
        except duckdb.CatalogException:
            pass
        # hyper axes from the mirror — same shape as the live h_incidence
        try:
            inc, max_edge, tax, scope_max, scope_tax, family_max = _hyper_axes(
                con, "duckdb__h_incidence", "duckdb__h_edge"
            )
        except duckdb.CatalogException:
            inc = 0
            max_edge = 0
            tax = 0
            scope_max = scope_tax = None
            family_max = None
        hyper_rc = 0
        if inc > 0 or max_edge > 0 or tax > 0:
            hyper_rc = _hyper_line(inc, max_edge, tax, scope_max, scope_tax, family_max)
        try:
            row = con.execute("SELECT COUNT(*) FROM duckdb__v_node").fetchone()
            nodes = int(row[0] or 0) if row else 0
        except duckdb.CatalogException:
            nodes = 0
        if nodes:
            _layout_line(nodes)
        return rows, directed, hyper_rc
    finally:
        con.close()


def _graph_axes(db: Path) -> tuple[int | None, int, int]:
    """(rows, directed, hyper_rc) over one read-only funnel open.

    The quack-served graph store is file-mode unreadable (duckdb 2.0
    refuses a second reader while the server holds the write lock), so
    route through the read-only funnel: wire attach when served, flock +
    file open otherwise. rows=None when e_all_und is absent (pre-build);
    raises duckdb.CatalogException if the funnel open itself fails and
    duckdb.Error on a transient lock (live-invariants owns rebuilds —
    the watcher must not red the gate on a busy store). Wall 5: when a
    rebuild window is detected (the single-writer funnel holds the
    DuckDB lock) the watcher DEGRADES to the parquet mirror instead of
    SKIPing — the advisory gate stays green, labeled degraded.
    """
    from helpers.misc.duckdb_lock import open_read_only, is_rebuild_in_progress

    try:
        con = open_read_only(db)
    except duckdb.Error:
        if is_rebuild_in_progress(db):
            print(
                "graph-scale-watch: DEGRADED — rebuild window detected; "
                "reading structure axes from the parquet mirror "
                f"(snapshots/parquet/duckdb) for {db}"
            )
            return _mirror_axes(db)
        raise

    try:
        rows: int | None = None  # dyadic section runs only when e_all_und exists
        directed = 0
        try:
            row = con.execute("SELECT COUNT(*) FROM e_all_und").fetchone()
            rows = int(row[0]) if row is not None else 0
            row = con.execute("SELECT COUNT(*) FROM e_dir").fetchone()
            directed = int(row[0]) if row is not None else 0
        except duckdb.CatalogException:
            print(f"graph-scale-watch: SKIP — e_all_und not built yet in {db}")
        # Hyper axes read on the SAME open handle — sub-ms queries; a
        # second funnel open would be pure overhead. Sections are
        # independent: a dyadic FIRE must not mask the hyper axes.
        hyper_rc = _hyper_watch(con)
        try:
            nodes = int(con.execute("SELECT COUNT(*) FROM v_node").fetchone()[0] or 0)
        except duckdb.CatalogException:
            nodes = 0
        if nodes:
            _layout_line(nodes)
        return rows, directed, hyper_rc
    finally:
        con.close()


def _dyadic_line(rows: int, directed: int) -> int:
    """Dyadic growth line; prints OK/WARN/FIRE, returns 1 only on FIRE."""
    ratio = rows / T1_ROWS
    line = (
        f"graph-scale-watch: e_all_und={rows:,} doubled rows "
        f"(directed={directed:,}) — {ratio:.2f} of T1 ({T1_ROWS:,})"
    )
    if rows >= T1_ROWS:
        print(
            f"{line}\n"
            "graph-scale-watch: FIRE — T1 reached; Phase B activates "
            "(offline CSR substrate + mmap query path + Mojo BFS lane; "
            "doc/local/perf/graph_scaling.md §T1 watch). Record the growth driver."
        )
        return 1  # fall through: a dyadic fire must not mask the other axes
    if rows >= WARN_ROWS:
        print(
            f"{line}\n"
            "graph-scale-watch: WARN — past 50% of T1; record the growth "
            "driver in graph_scaling.md §T1 watch."
        )
    else:
        print(f"{line} OK")
    return 0


def _resolve_research_db(research: Path) -> Path:
    """BUILD-route P4: the legacy memory/research.db host is deleted; the
    canonical research store is the .duckdb sibling. Resolve a raw .db
    default to the sibling so the chains-cap watch does not SKIP on a
    migrated tree."""
    if research.suffix.lower() == ".db":
        duck = research.with_suffix(".duckdb")
        if duck.exists():
            return duck
    return research


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--check", action="store_true", help="advisory gate leg mode")
    ap.add_argument("--db", default="memory/graph.duckdb", help="graph cache path")
    ap.add_argument(
        "--research-db",
        default="memory/research.db",
        help="research store for the chains-cap watch (edge-touched count)",
    )
    args = ap.parse_args(argv)

    db = Path(args.db)
    if not db.exists():
        print(f"graph-scale-watch: SKIP — {db} not found")
        return 0
    rc = 0
    try:
        rows, directed, hyper_rc = _graph_axes(db)
    except duckdb.CatalogException:
        print(f"graph-scale-watch: SKIP — e_all_und not built yet in {db}")
        return 0
    except duckdb.Error as exc:
        # A concurrent rebuild holds the write lock; live-invariants owns
        # rebuilds — the watcher must not red the gate on a transient lock.
        print(f"graph-scale-watch: SKIP — {db} unreadable ({exc})")
        return 0

    if rows is not None:
        rc = _dyadic_line(rows, directed)

    # Chains-cap watch (longest_chains_cap_policy S3, 2026-10-19): the
    # exact→sampled crossover is SANCTIONED degraded mode, never a gate
    # failure — this tripwire exists so the next crossover is a
    # notification, not an archaeology find (the 3,000 crossover went
    # live unrecorded and was only caught by a session census).
    research = _resolve_research_db(Path(args.research_db))
    n: int | None = None
    if not research.exists():
        print(f"chains-cap-watch: SKIP — {research} not found")
    else:
        try:
            n = _edge_touched_count(research)
        except Exception as exc:  # noqa: BLE001 — advisory leg: any read failure is a SKIP, not a red
            print(f"chains-cap-watch: SKIP — {research} unreadable ({exc})")
    if n is not None:
        if n > CHAIN_CAP:
            if _kernel_exact_chains():
                print(
                    f"chains-cap-watch: EXACT — edge-touched n={n:,} > cap "
                    f"{CHAIN_CAP:,} ({n / CHAIN_CAP:.1f}x) but graph_kernels "
                    "serves exact all-roots stats; only the pair display uses "
                    "a stride sample above 512 roots."
                )
            else:
                print(
                    f"chains-cap-watch: SAMPLED — edge-touched n={n:,} > cap {CHAIN_CAP:,} "
                    f"({n / CHAIN_CAP:.1f}x): diameter exact via iFUB; distant-pairs "
                    "are stride-sample LOWER BOUNDS (stats.longest_chains). Exact "
                    "numbers on demand: longest_chains(exact=True) (~80 s / ~6 GB, "
                    "scipy_exact_universe)."
                )
        else:
            print(f"chains-cap-watch: exact — edge-touched n={n:,} <= cap {CHAIN_CAP:,}")
    # All sections ran; the worst section wins (FIRE=1, everything else 0).
    return max(rc, hyper_rc)


if __name__ == "__main__":
    sys.exit(main())
