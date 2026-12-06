"""graph_analytics_contract S1 — the served-universe contract table.

Covers the four acceptance surfaces from the proposal:
byte-identical parity (seeded reader == legacy self-read, order
included), unseeded fallback, dry-run writes nothing, FK cascade keeps
the delete/rename self-healing, and seed idempotence.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from helpers.core.db import connect
from helpers.graph import algorithms as alg
from helpers.graph.l1_betweenness import BETWEENNESS_METRIC
from helpers.graph.scipy_bridge import (
    CLOSINESS_METRIC,
    HARMONIC_METRIC,
    contract_sources,
)
from helpers.maintenance.seed_analytics_contract import (
    CONTRACT_DDL,
    SERVED_METRICS,
    grow,
    lane_projection_names,
    prune,
    seed,
)

# PK order (metric, entity_name) means the legacy DISTINCT returns
# entity_name ASC — deliberately insert in a NON-sorted order so the
# parity test proves seq captures legacy ORDER, not insertion order.
_ENTITIES = ["Xavier Corp", "Alpha Ltd", "Midden Co", "Bravo Inc"]
_ANALYTICS = [
    # (entity_name, metric, value)
    ("Xavier Corp", CLOSINESS_METRIC, "0.5"),
    ("Alpha Ltd", CLOSINESS_METRIC, "0.6"),
    ("Midden Co", CLOSINESS_METRIC, "0.7"),
    ("Bravo Inc", CLOSINESS_METRIC, "0.8"),
    ("Alpha Ltd", HARMONIC_METRIC, "0.4"),
    ("Bravo Inc", HARMONIC_METRIC, "0.3"),
    ("Midden Co", BETWEENNESS_METRIC, "0.2"),
]

_FIXTURE_DDL = """
CREATE TABLE entities (
    name TEXT PRIMARY KEY,
    entity_type TEXT,
    file_path TEXT,
    sector_classification TEXT,
    ticker TEXT,
    last_updated DATETIME
);
CREATE TABLE graph_edges (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    properties TEXT NOT NULL DEFAULT '{}',
    valid_from DATE,
    valid_to DATE,
    source_ref TEXT NOT NULL,
    symmetric INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, target, edge_type),
    CHECK (source != target)
);
CREATE TABLE graph_analytics (
    entity_name TEXT NOT NULL
                  REFERENCES entities(name) ON DELETE CASCADE ON UPDATE CASCADE,
    metric      TEXT NOT NULL,
    value       TEXT NOT NULL,
    computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (metric, entity_name)
);
"""


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    db = tmp_path / "research.db"
    con = connect(db)
    try:
        con.executescript(_FIXTURE_DDL)
        con.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            ((n,) for n in _ENTITIES),
        )
        con.execute(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
            "VALUES ('Alpha Ltd', 'Bravo Inc', 'competes_with', 'test')"
        )
        con.executemany(
            "INSERT INTO graph_analytics (entity_name, metric, value) VALUES (?, ?, ?)",
            _ANALYTICS,
        )
        con.commit()
    finally:
        con.close()
    return db


def _legacy(db: Path, metric: str) -> list[str]:
    """The pre-S1 definition, verbatim — what contract_sources must match."""
    con = connect(db, read_only=True, row_factory=None)
    try:
        return [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT entity_name FROM graph_analytics WHERE metric = ?",
                (metric,),
            ).fetchall()
        ]
    finally:
        con.close()


def test_unseeded_falls_back_to_legacy_self_read(db_path):
    """No contract table anywhere → the reader IS the legacy query (byte
    for byte, per served metric). Restore-safe by construction."""
    for metric in SERVED_METRICS:
        assert contract_sources(db_path, metric=metric) == _legacy(db_path, metric)


def test_seed_apply_parity_including_order(db_path):
    """The S1 acceptance: after seeding, the reader returns the legacy
    contract LIST-EQUAL (order included) for every served metric."""
    report = seed(db_path, apply=True)
    for metric in SERVED_METRICS:
        legacy_n, table_n = report[metric]
        assert legacy_n == table_n
        assert contract_sources(db_path, metric=metric) == _legacy(db_path, metric)


def test_seed_dry_run_writes_nothing(db_path):
    report = seed(db_path, apply=False)
    # The report measures the would-be seed...
    assert all(legacy > 0 for legacy, _ in report.values())
    # ...but no table materialized and the reader still falls back.
    con = connect(db_path, read_only=True)
    try:
        assert (
            con.execute(
                "SELECT count(*) FROM sqlite_master WHERE name = 'graph_analytics_contract'"
            ).fetchone()[0]
            == 0
        )
    finally:
        con.close()
    assert contract_sources(db_path, metric=CLOSINESS_METRIC) == _legacy(db_path, CLOSINESS_METRIC)


def test_seed_idempotent_and_seq_stable(db_path):
    """A second --apply changes nothing: same counts, same order — the
    ON CONFLICT DO NOTHING + seq pinning make re-runs no-ops."""
    seed(db_path, apply=True)
    first = {m: contract_sources(db_path, metric=m) for m in SERVED_METRICS}
    seed(db_path, apply=True)
    second = {m: contract_sources(db_path, metric=m) for m in SERVED_METRICS}
    assert first == second


def test_fk_cascade_keeps_self_healing(db_path):
    """The delete/rename healing the self-read inherited from
    graph_analytics' FK now lives in the contract table's own FK: delete
    the entity, the contract row goes with it, the served set shrinks."""
    seed(db_path, apply=True)
    assert "Xavier Corp" in contract_sources(db_path, metric=CLOSINESS_METRIC)
    con = connect(db_path)
    try:
        con.execute("DELETE FROM entities WHERE name = 'Xavier Corp'")
        con.commit()
    finally:
        con.close()
    assert "Xavier Corp" not in contract_sources(db_path, metric=CLOSINESS_METRIC)
    assert contract_sources(db_path, metric=CLOSINESS_METRIC) == _legacy(db_path, CLOSINESS_METRIC)


def test_partial_metric_seeding_falls_back_per_metric(db_path):
    """A table seeded for closeness only must NOT freeze the other
    metrics: each metric falls back independently until its own seed."""
    con = connect(db_path)
    try:
        con.execute(CONTRACT_DDL)
        con.executemany(
            "INSERT INTO graph_analytics_contract (metric, entity_name, seq) VALUES (?, ?, ?)",
            ((CLOSINESS_METRIC, n, i) for i, n in enumerate(_legacy(db_path, CLOSINESS_METRIC))),
        )
        con.commit()
    finally:
        con.close()
    # seeded metric: served from the table
    assert contract_sources(db_path, metric=CLOSINESS_METRIC) == _legacy(db_path, CLOSINESS_METRIC)
    # unseeded metrics: legacy fallback, not an empty freeze
    for metric in (HARMONIC_METRIC, BETWEENNESS_METRIC):
        assert contract_sources(db_path, metric=metric) == _legacy(db_path, metric)


# --------------------------------------------------------------------------- #
# --prune-stranded (2026-12-06): a projection-rule change strands a name
# without deleting the entity, so the FK cascade never fires.
# --------------------------------------------------------------------------- #
# The base fixture already holds Alpha Ltd–Bravo Inc; these two close the
# relation triangle.
_TRIANGLE = [("Bravo Inc", "Midden Co"), ("Midden Co", "Alpha Ltd")]
_TRIANGLE_NAMES = ["Alpha Ltd", "Bravo Inc", "Midden Co"]
_STARS = (
    [(c, "Big Exchange", "listed_in") for c in _TRIANGLE_NAMES]
    + [(c, "Wakanda", "home_country") for c in _TRIANGLE_NAMES]
    + [(c, "IDX", "listed_on_index") for c in _TRIANGLE_NAMES]
)
# Contract order is seq order: the hubs deliberately NOT alphabetical, so
# the prune report is provably in contract order rather than sorted.
_HUB_SEQ = {"IDX": 100, "Wakanda": 101, "Big Exchange": 102}


@pytest.fixture
def hubbed(db_path: Path) -> Path:
    """db_path + the relation triangle, the three membership stars, and
    every name under contract for all three served metrics."""
    seed(db_path, apply=True)
    con = connect(db_path)
    try:
        con.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'place')",
            ((n,) for n in _HUB_SEQ),
        )
        con.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
            "VALUES (?, ?, ?, 'test')",
            [(*e, "competes_with") for e in _TRIANGLE] + _STARS,
        )
        for metric in SERVED_METRICS:
            con.executemany(
                "INSERT INTO graph_analytics_contract (metric, entity_name, seq, origin) "
                "VALUES (?, ?, ?, 'seed') ON CONFLICT (metric, entity_name) DO NOTHING",
                [(metric, n, 10 + i) for i, n in enumerate(_TRIANGLE_NAMES)]
                + [(metric, n, seq) for n, seq in _HUB_SEQ.items()],
            )
            # stale cache twins, as a prior --apply under the old rule left them
            con.executemany(
                "INSERT INTO graph_analytics (entity_name, metric, value) VALUES (?, ?, '0.453')",
                [(n, metric) for n in _HUB_SEQ],
            )
        con.execute(
            "INSERT INTO graph_analytics (entity_name, metric, value) "
            "VALUES ('Wakanda', 'degree_centrality', '7.0')"
        )
        con.commit()
    finally:
        con.close()
    return db_path


def _cache_names(db: Path, metric: str) -> list[str]:
    con = connect(db, read_only=True, row_factory=None)
    try:
        rows = con.execute(
            "SELECT entity_name FROM graph_analytics WHERE metric = ? ORDER BY entity_name",
            (metric,),
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        con.close()


def test_lane_projection_names_follow_each_lane_s_own_rule(hubbed):
    names = lane_projection_names(hubbed)
    # one projection for all three lanes (2026-12-06, S3): every membership
    # star leaves, the index included
    for metric in SERVED_METRICS:
        assert names[metric] == set(_TRIANGLE_NAMES)


def test_prune_dry_run_reports_in_contract_order_and_writes_nothing(hubbed):
    before = {m: contract_sources(hubbed, metric=m) for m in SERVED_METRICS}
    report = prune(hubbed)
    assert report == {
        CLOSINESS_METRIC: ["Xavier Corp", "IDX", "Wakanda", "Big Exchange"],
        HARMONIC_METRIC: ["IDX", "Wakanda", "Big Exchange"],
        BETWEENNESS_METRIC: ["IDX", "Wakanda", "Big Exchange"],
    }
    assert {m: contract_sources(hubbed, metric=m) for m in SERVED_METRICS} == before
    assert {"Xavier Corp", "Wakanda", "Big Exchange", "IDX"} <= set(
        _cache_names(hubbed, CLOSINESS_METRIC)
    )


def test_prune_apply_unblocks_both_lanes_and_clears_cache_twins(hubbed):
    """Before: every run of either lane dies on its first stranded name.
    After: the served set is exactly what each lane can compute."""
    with pytest.raises(KeyError, match="Xavier Corp"):
        alg._run_scipy_lane_pair(hubbed)
    with pytest.raises(KeyError, match="IDX"):
        alg._run_l1b_lane(hubbed)

    prune(hubbed, apply=True)

    assert contract_sources(hubbed, metric=CLOSINESS_METRIC) == _TRIANGLE_NAMES
    # the same name set as closeness: the two lanes share a projection
    assert contract_sources(hubbed, metric=HARMONIC_METRIC) == _TRIANGLE_NAMES
    # contract order = seq: Midden Co's legacy row (seq 0) leads
    assert contract_sources(hubbed, metric=BETWEENNESS_METRIC) == [
        "Midden Co",
        "Alpha Ltd",
        "Bravo Inc",
    ]

    # the relation triangle: one hop to each of the two others
    got = alg._run_scipy_lane_pair(hubbed)
    for metric in (CLOSINESS_METRIC, HARMONIC_METRIC):
        assert set(got[metric]) == set(_TRIANGLE_NAMES)
        want = 1.0 if metric == CLOSINESS_METRIC else 2.0
        assert all(v == pytest.approx(want) for v in got[metric].values())
    fold = alg._run_l1b_lane(hubbed)
    assert set(fold) == set(_TRIANGLE_NAMES)
    assert set(fold.values()) == {0.0}  # a triangle mediates nothing

    # the stranded cache twins go; served rows and other metrics stay
    assert not {"Xavier Corp", "IDX", "Wakanda", "Big Exchange"} & set(
        _cache_names(hubbed, CLOSINESS_METRIC)
    )
    assert not {"IDX", "Wakanda", "Big Exchange"} & set(_cache_names(hubbed, HARMONIC_METRIC))
    assert not {"IDX", "Wakanda", "Big Exchange"} & set(_cache_names(hubbed, BETWEENNESS_METRIC))
    assert "Wakanda" in _cache_names(hubbed, "degree_centrality")
    con = connect(hubbed, read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM entities").fetchone()[0] == 7
    finally:
        con.close()

    assert prune(hubbed, apply=True) == {m: [] for m in SERVED_METRICS}


def test_prune_unseeds_a_fallback_store_without_creating_the_table(db_path):
    """No contract table: the cache rows ARE the contract (legacy self-read),
    so the prune clears exactly the stranded cache rows and materializes
    nothing."""
    report = prune(db_path, apply=True)
    assert {m: sorted(v) for m, v in report.items()} == {
        CLOSINESS_METRIC: ["Midden Co", "Xavier Corp"],
        HARMONIC_METRIC: [],
        BETWEENNESS_METRIC: ["Midden Co"],
    }
    assert contract_sources(db_path, metric=CLOSINESS_METRIC) == ["Alpha Ltd", "Bravo Inc"]
    assert contract_sources(db_path, metric=BETWEENNESS_METRIC) == []
    con = connect(db_path, read_only=True)
    try:
        assert (
            con.execute(
                "SELECT count(*) FROM sqlite_master WHERE name = 'graph_analytics_contract'"
            ).fetchone()[0]
            == 0
        )
    finally:
        con.close()


def test_prune_reads_before_the_write_connection_opens(hubbed, monkeypatch):
    """DuckDB refuses a read-only connection while a read-write one is open
    on the same file (2026-12-06: the first live apply died inside
    contract_sources). The SQLite fixture cannot hit it, so pin the order:
    no reader connect happens while the write connection is open."""
    import helpers.graph.l1_betweenness as lb
    import helpers.graph.scipy_bridge as sb
    import helpers.maintenance.seed_analytics_contract as sac

    write_open: list[int] = []

    def guard(mod, *, writes: bool):
        real = getattr(mod, "connect")

        def connect(*args, **kwargs):
            if kwargs.get("read_only", False):
                assert not write_open, "read-only connect while the write connection is open"
            elif writes:
                write_open.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(mod, "connect", connect)

    guard(sac, writes=True)
    guard(sb, writes=False)
    guard(lb, writes=False)

    report = prune(hubbed, apply=True)
    assert write_open == [1]  # the write path really ran
    assert report[BETWEENNESS_METRIC] == ["IDX", "Wakanda", "Big Exchange"]


# --------------------------------------------------------------------------- #
# --grow (2026-12-06, S4): the served universe follows each lane's projection.
# --------------------------------------------------------------------------- #
_GROWN = ["Delta Co", "Late Co"]  # sorted, as grow appends them


def _add_lane_nodes(db: Path) -> Path:
    """Two companies the lanes can serve but no contract holds."""
    con = connect(db)
    try:
        con.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            ((n,) for n in _GROWN),
        )
        con.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
            "VALUES (?, ?, 'competes_with', 'test')",
            [("Bravo Inc", "Late Co"), ("Late Co", "Delta Co")],
        )
        con.commit()
    finally:
        con.close()
    return db


def _contract_rows(db: Path) -> list[tuple]:
    con = connect(db, read_only=True, row_factory=None)
    try:
        return con.execute(
            "SELECT metric, entity_name, seq, origin FROM graph_analytics_contract "
            "ORDER BY metric, seq"
        ).fetchall()
    finally:
        con.close()


def test_grow_appends_sorted_after_the_seeded_order(db_path):
    seed(db_path, apply=True)
    prune(db_path, apply=True)
    seeded = _contract_rows(db_path)
    _add_lane_nodes(db_path)

    assert grow(db_path) == {
        CLOSINESS_METRIC: _GROWN,
        HARMONIC_METRIC: _GROWN,
        BETWEENNESS_METRIC: ["Alpha Ltd", "Bravo Inc", "Delta Co", "Late Co"],
    }
    assert _contract_rows(db_path) == seeded  # dry-run writes nothing

    grow(db_path, apply=True)
    # prune left Alpha Ltd / Bravo Inc (seq 0, 1 — Midden Co has no edge);
    # the grown names follow in sorted order
    assert contract_sources(db_path, metric=CLOSINESS_METRIC) == [
        "Alpha Ltd",
        "Bravo Inc",
        *_GROWN,
    ]
    rows = _contract_rows(db_path)
    assert [(r[1], r[2], r[3]) for r in rows if r[0] == CLOSINESS_METRIC] == [
        ("Alpha Ltd", 0, "seed"),
        ("Bravo Inc", 1, "seed"),
        ("Delta Co", 2, "grow"),
        ("Late Co", 3, "grow"),
    ]
    # every lane now serves every projection node, in contract order
    for metric, served in (
        (CLOSINESS_METRIC, alg._run_scipy_lane_pair(db_path)[CLOSINESS_METRIC]),
        (HARMONIC_METRIC, alg._run_scipy_lane_pair(db_path)[HARMONIC_METRIC]),
        (BETWEENNESS_METRIC, alg._run_l1b_lane(db_path)),
    ):
        # the fold returns its zero-betweenness rows after the core, so
        # compare sets; the two scipy lanes return contract order
        assert set(served) == set(contract_sources(db_path, metric=metric))
    assert grow(db_path, apply=True) == {m: [] for m in SERVED_METRICS}  # idempotent


def test_grow_apply_refuses_while_a_name_is_stranded(db_path):
    seed(db_path, apply=True)  # Xavier Corp / Midden Co have no lane edge
    assert grow(db_path)  # dry-run still reports
    with pytest.raises(SystemExit, match="stranded"):
        grow(db_path, apply=True)
    assert len(_contract_rows(db_path)) == 7  # the seed's rows, nothing added
    prune(db_path, apply=True)
    added = grow(db_path, apply=True)
    assert added[BETWEENNESS_METRIC] == ["Alpha Ltd", "Bravo Inc"]  # Midden Co was the only row
    assert added[CLOSINESS_METRIC] == [] and added[HARMONIC_METRIC] == []


def test_schema_bump_constants_consistent():
    """The schema stamp rides EXPECTED_USER_VERSION and its db_meta mirror;
    they must move together (integrity_check errors on drift).

    Pins the INVARIANT, not the number: a literal here breaks on every
    legitimate bump (v15 = speaker_identity, person_ontology_spine S2)
    without saying anything the equality below does not already say.
    """
    from helpers.core.db import EXPECTED_SCHEMA_VERSION, EXPECTED_USER_VERSION

    assert EXPECTED_USER_VERSION >= 14  # v14 = graph_analytics_contract floor
    assert EXPECTED_SCHEMA_VERSION == str(EXPECTED_USER_VERSION)


def test_no_stray_sqlite_connection_leak(db_path):
    """The reader opens RO and closes in a finally — hammer it and make
    sure nothing accumulates (sqlite3 handles on tmp dbs can block
    tmp_path cleanup)."""
    for _ in range(5):
        assert isinstance(contract_sources(db_path), list)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.close()  # just prove the file is not exclusively locked
