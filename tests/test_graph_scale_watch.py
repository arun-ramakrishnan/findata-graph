"""Tests for helpers/validators/graph_scale_watch.py — the T1 tripwire.

doc/local/perf/graph_scaling.md §T1 watch promises "the advisory tripwire on
e_all_und rows" as the Phase B activation watcher. These tests pin the four
contract branches: OK, WARN (50% of T1), FIRE (exit 1 at T1), and the two
SKIP paths (missing DB, missing e_all_und) that keep a cold or rebuilding
cache from reding the advisory gate. Thresholds are monkeypatched so no test
inserts a million rows.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
graph_scale_watch = importlib.import_module("helpers.validators.graph_scale_watch")


def test_gate_leg_rebuild_window_real_writer_stays_green_degraded(
    tmp_path: Path,
) -> None:
    """Wall 5 S3 gate leg: run the watcher CLI as a subprocess while a real
    writer holds the DuckDB file (so open_read_only genuinely fails) and the
    graph rebuild's build.lock is held exclusively. Expect exit 0 and a
    DEGRADED line — the advisory gate stays green during a rebuild, never
    reds on a busy store."""
    import subprocess

    # A real DuckDB writer holds the file RW in-process.
    db = tmp_path / "graph.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE e_all_und (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO e_all_und SELECT i, i + 1 FROM range(?) t(i)", [10])
    con.execute("CREATE TABLE e_dir (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO e_dir SELECT i, i + 1 FROM range(?) t(i)", [5])
    # hold the write lock (do not close)

    # Build-lock holder: exclusive, dropped after the CLI run.
    lock = Path(str(db) + ".build.lock")
    holder = """
import fcntl, sys, time
lf = open(sys.argv[1], "w")
fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(float(sys.argv[2]))
fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
lf.close()
"""
    proc = subprocess.Popen(
        # 8.0s window: the watcher burns ~1.6s in the S1 retry ladder before
        # probing the build.lock, and an xdist-loaded gate adds scheduling
        # delay — 2.0s raced the probe and flaked SKIP at gate 3402.
        [sys.executable, "-c", holder, str(lock), "8.0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
        run = subprocess.run(
            [sys.executable, "helpers/validators/graph_scale_watch.py", "--check", "--db", str(db)],
            capture_output=True,
            text=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=60,
        )
        assert run.returncode == 0, run.stderr
        assert "DEGRADED" in run.stdout
        assert "parquet mirror" in run.stdout
        assert "SKIP" not in run.stdout
    finally:
        proc.wait(timeout=30)
        con.close()


def test_degrades_to_parquet_mirror_during_rebuild_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Wall 5 S2: when the funnel open raises a transient lock error AND a
    rebuild window is detected, the watcher DEGRADES to the parquet mirror
    rather than SKIPing — the advisory gate stays green."""
    import duckdb as _ddb

    def fake_open_read_only(_db):
        raise _ddb.Error("IO Error: Could not set lock on file: Conflicting lock is held")

    import helpers.misc.duckdb_lock as dlock

    monkeypatch.setattr(dlock, "open_read_only", fake_open_read_only)
    monkeypatch.setattr(dlock, "is_rebuild_in_progress", lambda _db: True)

    # A live DB must exist for the pre-check.
    db = _mk_db(tmp_path, doubled=10, directed=5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0, "degraded mode is advisory — never a gate failure"
    assert "DEGRADED" in out
    assert "parquet mirror" in out


def _mk_db(tmp_path: Path, doubled: int, directed: int | None = None) -> Path:
    db = tmp_path / "graph.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE e_all_und (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO e_all_und SELECT i, i + 1 FROM range(?) t(i)", [doubled])
    if directed is not None:
        con.execute("CREATE TABLE e_dir (a INTEGER, b INTEGER)")
        con.execute("INSERT INTO e_dir SELECT i, i + 1 FROM range(?) t(i)", [directed])
    con.close()
    return db


def _mk_mirror_con(rows: int, directed: int, inc_rows: list[tuple[int, int]]):
    """An in-memory snapshots-mirror con with the duckdb__* tables the
    watcher's degraded path reads (graph_scale_watch._mirror_axes).
    ``inc_rows`` are (edge_id, entity) pairs — the h_incidence shape."""
    con = duckdb.connect()
    con.execute("CREATE TABLE duckdb__e_all_und (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO duckdb__e_all_und SELECT i, i + 1 FROM range(?) t(i)", [rows])
    con.execute("CREATE TABLE duckdb__e_dir (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO duckdb__e_dir SELECT i, i + 1 FROM range(?) t(i)", [directed])
    con.execute("CREATE TABLE duckdb__h_incidence (edge_id INTEGER, entity INTEGER)")
    for edge_id, entity in inc_rows:
        con.execute("INSERT INTO duckdb__h_incidence VALUES (?, ?)", [edge_id, entity])
    return con


def test_degraded_mirror_data_flows_not_just_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Goldfish-trial tooth: the degraded path must surface the MIRROR'S
    data, not just the DEGRADED banner. The mirror fixture deliberately
    carries counts DIFFERENT from the live db (7/3/5 vs the db's 10/5), so
    asserting the printed numbers proves the values came through the
    mirror read, not the vacuous banner path. Mutation contract: corrupt
    the mirror fixture (empty tables) and the count assertions below go
    red — a stale/empty mirror can no longer pass unnoticed."""
    import helpers.misc.duckdb_lock as dlock
    import helpers.maintenance.analytics.query as anquery

    def fake_open_read_only(_db):
        raise duckdb.Error("IO Error: Could not set lock on file: Conflicting lock is held")

    monkeypatch.setattr(dlock, "open_read_only", fake_open_read_only)
    monkeypatch.setattr(dlock, "is_rebuild_in_progress", lambda _db: True)

    mirror = _mk_mirror_con(rows=7, directed=3, inc_rows=[(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)])
    monkeypatch.setattr(anquery, "connect_snapshots", lambda: mirror)

    # Live db exists (pre-check) with DIFFERENT counts than the mirror.
    db = _mk_db(tmp_path, doubled=10, directed=5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "DEGRADED" in out and "parquet mirror" in out
    # The dyadic line must carry the MIRROR counts (7/3), not the db's 10/5.
    assert "e_all_und=7 doubled rows (directed=3)" in out
    # The hyper line must carry the mirror's incidence axes: inc=5,
    # max_edge=3, clique tax=C(3,2)+C(2,2)=4.
    assert "h_incidence=5" in out
    assert "(max hyperedge=3, clique tax=4 dyads)" in out


def test_degraded_empty_mirror_reports_zeroes_not_banner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The stale-fixture mutation, pinned: an EMPTY mirror is reported as
    zeroes (visible in output) — never silently swallowed by the banner.
    If the data path breaks and zeroes stop flowing, this goes red."""
    import helpers.misc.duckdb_lock as dlock
    import helpers.maintenance.analytics.query as anquery

    def fake_open_read_only(_db):
        raise duckdb.Error("IO Error: Could not set lock on file: Conflicting lock is held")

    monkeypatch.setattr(dlock, "open_read_only", fake_open_read_only)
    monkeypatch.setattr(dlock, "is_rebuild_in_progress", lambda _db: True)

    mirror = _mk_mirror_con(rows=0, directed=0, inc_rows=[])
    monkeypatch.setattr(anquery, "connect_snapshots", lambda: mirror)

    db = _mk_db(tmp_path, doubled=10, directed=5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "DEGRADED" in out
    assert "e_all_und=0 doubled rows (directed=0)" in out


def _run(tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch, warn: int, fire: int) -> int:
    monkeypatch.setattr(graph_scale_watch, "WARN_ROWS", warn)
    monkeypatch.setattr(graph_scale_watch, "T1_ROWS", fire)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    return rc  # caller asserts on return; output asserted separately


def test_ok_below_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=100, directed=50)
    rc = _run(tmp_path, db, monkeypatch, warn=500, fire=1000)
    out = capsys.readouterr().out
    assert rc == 0
    assert "OK" in out
    assert "e_all_und=100" in out
    assert "0.10 of T1" in out


def test_warn_at_half_of_t1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=600, directed=300)
    rc = _run(tmp_path, db, monkeypatch, warn=500, fire=1000)
    out = capsys.readouterr().out
    assert rc == 0
    assert "WARN" in out
    assert "record the growth" in out


def test_fire_at_t1_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=1000, directed=500)
    rc = _run(tmp_path, db, monkeypatch, warn=500, fire=1000)
    out = capsys.readouterr().out
    assert rc == 1
    assert "FIRE" in out
    assert "Phase B" in out


def test_skip_when_db_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _run(tmp_path, tmp_path / "absent.duckdb", monkeypatch, warn=500, fire=1000)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SKIP" in out


def test_skip_when_e_all_und_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "graph.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE other (a INTEGER)")
    con.close()
    rc = _run(tmp_path, db, monkeypatch, warn=500, fire=1000)
    out = capsys.readouterr().out
    assert rc == 0
    assert "not built yet" in out


def test_live_thresholds_match_doctrine() -> None:
    """The shipped constants must equal the recorded doctrine, not drift."""
    assert graph_scale_watch.T1_ROWS == 1_000_000
    assert graph_scale_watch.WARN_ROWS == 500_000


# --- chains-cap watch (longest_chains_cap_policy S3) -------------------------


def _mk_research(tmp_path: Path, edge_touched: int, index_only: int = 0) -> Path:
    """Tiny SQLite store: `edge_touched` entities on real edges +
    `index_only` entities on listed_on_index edges ONLY (must not count)."""
    import sqlite3

    db = tmp_path / "research.db"
    con = sqlite3.connect(str(db))
    con.executescript(
        "CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT);"
        "CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT,"
        " edge_type TEXT, weight REAL DEFAULT 1.0);"
    )
    names = [f"e{i}" for i in range(edge_touched + index_only)]
    con.executemany(
        "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
        ((n,) for n in names),
    )
    for i in range(edge_touched - 1):
        con.execute(
            "INSERT INTO graph_edges (source, target, edge_type) VALUES (?, ?, 'supplier_to')",
            (names[i], names[i + 1]),
        )
    for i in range(index_only):
        con.execute(
            "INSERT INTO graph_edges (source, target, edge_type) VALUES (?, ?, 'listed_on_index')",
            (names[edge_touched + i], names[0]),
        )
    con.commit()
    con.close()
    return db


def test_chains_cap_sampled_line_above_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=10, directed=5)
    research = _mk_research(tmp_path, edge_touched=7)
    monkeypatch.setattr(graph_scale_watch, "CHAIN_CAP", 5)
    monkeypatch.setattr(graph_scale_watch, "_kernel_exact_chains", lambda: False)
    rc = graph_scale_watch.main(["--check", "--db", str(db), "--research-db", str(research)])
    out = capsys.readouterr().out
    assert rc == 0, "sampled mode is sanctioned — never a gate failure"
    assert "chains-cap-watch: SAMPLED" in out
    assert "LOWER BOUNDS" in out
    assert "1.4x" in out  # 7/5


def test_chains_cap_kernel_line_above_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With graph_kernels the cap does not bind — do not advertise SAMPLED."""
    db = _mk_db(tmp_path, doubled=10, directed=5)
    research = _mk_research(tmp_path, edge_touched=7)
    monkeypatch.setattr(graph_scale_watch, "CHAIN_CAP", 5)
    monkeypatch.setattr(graph_scale_watch, "_kernel_exact_chains", lambda: True)
    rc = graph_scale_watch.main(["--check", "--db", str(db), "--research-db", str(research)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "chains-cap-watch: EXACT" in out
    assert "graph_kernels" in out
    assert "SAMPLED" not in out
    assert "1.4x" in out  # 7/5


def test_chains_cap_exact_line_below_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=10, directed=5)
    research = _mk_research(tmp_path, edge_touched=4)
    monkeypatch.setattr(graph_scale_watch, "CHAIN_CAP", 5)
    rc = graph_scale_watch.main(["--check", "--db", str(db), "--research-db", str(research)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "chains-cap-watch: exact" in out


def test_chains_cap_index_only_entities_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """listed_on_index-only entities are NOT edge-touched (the stats.py
    universe rule) — 4 real + 3 index-only must read n=4, not n=7."""
    db = _mk_db(tmp_path, doubled=10, directed=5)
    research = _mk_research(tmp_path, edge_touched=4, index_only=3)
    monkeypatch.setattr(graph_scale_watch, "CHAIN_CAP", 5)
    graph_scale_watch.main(["--check", "--db", str(db), "--research-db", str(research)])
    out = capsys.readouterr().out
    assert "chains-cap-watch: exact" in out  # 4 <= 5 — the index-only 3 did not count


def test_chains_cap_skip_missing_research(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=10, directed=5)
    monkeypatch.setattr(graph_scale_watch, "CHAIN_CAP", 5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "nope.db")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "chains-cap-watch: SKIP" in out


def test_chains_cap_constant_matches_stats() -> None:
    """No drift: the watcher trips on the SAME constant the diagnostic
    defaults to (imported, not duplicated)."""
    from helpers.graph.stats import CHAIN_CAP

    assert graph_scale_watch.CHAIN_CAP == CHAIN_CAP == 6000


# --- hyper-scale watch (2026-11-02 re-anchor) ---------------------------------


def _mk_hyper_db(
    tmp_path: Path,
    groups: tuple[int, ...],
    doubled: int = 10,
    directed: int = 5,
) -> Path:
    """Cache with the dyadic tables AND h_incidence (edge_id -> members)."""
    db = _mk_db(tmp_path, doubled=doubled, directed=directed)
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE h_incidence (edge_id INTEGER, entity_name VARCHAR)")
    con.executemany(
        "INSERT INTO h_incidence VALUES (?, ?)",
        [(e, f"e{e}_n{i}") for e, m in enumerate(groups) for i in range(m)],
    )
    con.close()
    return db


def test_hyper_ok_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_hyper_db(tmp_path, groups=(2, 2, 3))  # 7 incidences, max 3, tax C(2,2)x2 + C(3,2) = 5
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "hyper-scale-watch: h_incidence=7" in out
    assert "max hyperedge=3" in out
    assert "clique tax=5 dyads" in out
    assert "OK" in out


def test_hyper_warn_at_bench_posture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_hyper_db(tmp_path, groups=(3, 3))  # 6 incidences
    monkeypatch.setattr(graph_scale_watch, "H_INCIDENCE_WARN", 5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0, "WARN is advisory — never a gate failure"
    assert "WARN" in out
    assert "re-anchor hyper_scale_bench" in out


def test_hyper_fire_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_hyper_db(tmp_path, groups=(3, 3))
    monkeypatch.setattr(graph_scale_watch, "H_INCIDENCE_FIRE", 5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 1, "h_incidence FIRE is the only exit-1 hyper axis"
    assert "FIRE" in out
    assert "hyper Phase B" in out


def test_hyper_skip_when_tables_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_db(tmp_path, doubled=10, directed=5)  # no h_incidence
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "hyper-scale-watch: SKIP" in out
    assert "h_incidence not built yet" in out


def test_hyper_clique_tax_warn_at_oom_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_hyper_db(tmp_path, groups=(3, 3))  # tax = 6
    monkeypatch.setattr(graph_scale_watch, "CLIQUE_TAX_WARN", 5)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0, "clique tax reports the wall's approach — never a gate failure"
    assert "OOM anchor" in out
    assert "bipartite-louvain lane" in out


def test_hyper_max_edge_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _mk_hyper_db(tmp_path, groups=(3, 1))
    monkeypatch.setattr(graph_scale_watch, "MAX_HYPEREDGE_WARN", 2)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "max hyperedge 3 >= 2" in out
    assert "max_k" in out


def test_dyadic_fire_does_not_mask_hyper_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sections are independent: a dyadic T1 FIRE must not skip the hyper axes."""
    db = _mk_hyper_db(tmp_path, groups=(2, 2))
    monkeypatch.setattr(graph_scale_watch, "T1_ROWS", 5)  # doubled=10 >= 5 -> dyadic FIRE
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 1
    assert "FIRE" in out
    assert "hyper-scale-watch: h_incidence=4" in out


def test_live_hyper_thresholds_match_doctrine() -> None:
    """Shipped hyper constants must equal the recorded anchors, not drift."""
    assert graph_scale_watch.H_INCIDENCE_WARN == 120_000  # 12-11 re-anchor: verified bench point
    assert graph_scale_watch.H_INCIDENCE_FIRE == 250_000
    assert graph_scale_watch.MAX_HYPEREDGE_WARN == 1_000  # unknown-family floor only
    assert graph_scale_watch.FAMILY_MAX_SLACK == 1.25
    assert graph_scale_watch.FAMILY_MAX_COST_FLOOR == 64
    assert graph_scale_watch.FAMILY_MAX_BASELINE["index"] == 1_006
    assert graph_scale_watch.CLIQUE_TAX_WARN == 3_400_000


def _mk_hyper_family_db(tmp_path: Path, families: dict[str, tuple[int, ...]]) -> Path:
    """Cache whose hyperedges carry a family (``h_edge.edge_type``), so the
    watcher can split all-family counts from the lane scope."""
    db = _mk_db(tmp_path, doubled=10, directed=5)
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE h_edge (id BIGINT, edge_type VARCHAR)")
    con.execute("CREATE TABLE h_incidence (edge_id BIGINT, entity_name VARCHAR)")
    eid = 0
    for family, groups in families.items():
        for m in groups:
            con.execute("INSERT INTO h_edge VALUES (?, ?)", [eid, family])
            # One insert-select per hyperedge, inside one transaction: without
            # the transaction DuckDB auto-commits per row and the 1,006-member
            # index baseline alone cost ~6.4 s.
            con.execute("INSERT INTO h_incidence SELECT ?, 'n' || i FROM range(?) t(i)", [eid, m])
            eid += 1
    con.close()
    return db


def test_hyper_giant_outside_lane_scope_does_not_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A giant in an opt-in family (country/india, 6,016 members live) is a
    property of the data, not a lane-budget signal: the WARNs decide on the
    lane scope and the all-family number still prints."""
    monkeypatch.setattr(graph_scale_watch, "MAX_HYPEREDGE_WARN", 5)
    monkeypatch.setattr(graph_scale_watch, "CLIQUE_TAX_WARN", 20)
    db = _mk_hyper_family_db(tmp_path, {"country": (50,), "sector": (3,)})
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "max hyperedge=50 all families, 3 in lane scope" in out
    assert "clique tax=1,228 / 3 dyads" in out
    assert "WARN" not in out


def test_hyper_giant_inside_lane_scope_still_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A lane family grown past its own baseline (×1.25 slack, ≥64 floor)
    still warns — the per-family threshold decides, not the flat 1,000."""
    monkeypatch.setattr(graph_scale_watch, "FAMILY_MAX_BASELINE", {"sector": 60})
    db = _mk_hyper_family_db(tmp_path, {"sector": (80,), "country": (2,)})
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0, "report-only — never a gate failure"
    assert "max hyperedge over family baseline" in out
    assert "sector 80 >= threshold 75" in out
    assert "(max hyperedge=80 all families, 80 in lane scope" in out


def test_family_baseline_at_expected_size_is_quiet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """index at its 1,006 baseline (the Nifty 1000 edge) must NOT warn —
    the permanent false positive the per-family baseline exists to end."""
    db = _mk_hyper_family_db(tmp_path, {"index": (1_006,), "sector": (3,)})
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "WARN" not in out
    assert "1,006 in lane scope" in out


def test_family_threshold_decisions(capsys: pytest.CaptureFixture[str]) -> None:
    """Direct threshold reads: slack multiplication, the 64-member cost
    floor, and the unknown-family fallback to the flat MAX_HYPEREDGE_WARN."""
    # grown index: 1,006 baseline × 1.25 → 1,257
    rc = graph_scale_watch._hyper_line(200_000, 1_300, 1, 1_300, 1, {"index": 1_300})
    assert "index 1,300 >= threshold 1,257" in capsys.readouterr().out
    assert rc == 0
    # cost floor: event baseline 4 → threshold max(5, 64) = 64
    graph_scale_watch._hyper_line(1_000, 63, 1, 63, 1, {"event": 63})
    assert "WARN" not in capsys.readouterr().out
    graph_scale_watch._hyper_line(1_000, 64, 1, 64, 1, {"event": 64})
    assert "event 64 >= threshold 64" in capsys.readouterr().out
    # family the baseline does not know → flat MAX_HYPEREDGE_WARN floor
    graph_scale_watch._hyper_line(1_000, 900, 1, 900, 1, {"brand_new": 900})
    assert "WARN" not in capsys.readouterr().out
    graph_scale_watch._hyper_line(1_000, 1_200, 1, 1_200, 1, {"brand_new": 1_200})
    assert "brand_new 1,200 >= threshold 1,000" in capsys.readouterr().out


def test_family_max_none_keeps_flat_path(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compat: without per-family maxima (join failed / no h_edge) the flat
    in-scope check stays exactly as it was."""
    monkeypatch.setattr(graph_scale_watch, "MAX_HYPEREDGE_WARN", 5)
    graph_scale_watch._hyper_line(1_000, 50, 1, 50, 1, None)
    out = capsys.readouterr().out
    assert "max hyperedge 50 >= 5 in lane scope" in out


def test_lane_scope_matches_hyper_lane_defaults() -> None:
    """The scope is the union of the lanes' own DEFAULT_SOURCES — never a
    second hand-kept list."""
    from helpers.graph.hyper_communities import DEFAULT_SOURCES as communities
    from helpers.graph.hyper_core_periphery import DEFAULT_SOURCES as core_periphery

    assert set(graph_scale_watch.LANE_SCOPE_FAMILIES) == set(communities) | set(core_periphery)


def _mk_layout_db(tmp_path: Path, nodes: int) -> Path:
    db = _mk_hyper_db(tmp_path, groups=(2,))
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE v_node (id BIGINT)")
    con.execute("INSERT INTO v_node SELECT i FROM range(?)" + " t(i)", [nodes])  # noqa: S608  # constant literal concat
    con.close()
    return db


def test_layout_ceiling_warns_near_the_refusal_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(graph_scale_watch, "LAYOUT_MAX_NODES", 100)
    db = _mk_layout_db(tmp_path, nodes=90)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0, "report-only — never a gate failure"
    assert "layout-ceiling-watch: v_node=90 of 100 (90%)" in out
    assert "layout-ceiling-watch: v_node=90 of 100 (90%) WARN" in out


def test_layout_ceiling_ok_below_fraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(graph_scale_watch, "LAYOUT_MAX_NODES", 100)
    db = _mk_layout_db(tmp_path, nodes=64)
    rc = graph_scale_watch.main(
        ["--check", "--db", str(db), "--research-db", str(tmp_path / "no-research.duckdb")]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "layout-ceiling-watch: v_node=64 of 100 (64%) OK" in out


def test_layout_ceiling_constant_matches_layout() -> None:
    """The watcher anchors on the NUMPY lane's ceiling (scale_ladder S5:
    layout ceilings are now engine-aware — rust resolves 150k in code —
    but the watch line stays the conservative live-scale anchor, so its
    80% WARN keeps firing before the numpy-era wall, engine-agnostic)."""
    from helpers.graph import layout

    assert graph_scale_watch.LAYOUT_MAX_NODES == layout._MAX_NODES_NUMPY
    assert graph_scale_watch.LAYOUT_WARN_FRACTION == 0.8
