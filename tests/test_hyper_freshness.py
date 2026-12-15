"""Teeth for the hyper-freshness pin (hyper_cli_gate_adoption S2/S5).

Synthetic stores only (the ``_build_db`` redirect pattern): the validator's
verdicts are pinned independently of the live store, which drifts.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.validators import hyper_freshness as hf  # noqa: E402

EDGES = [
    ("sector", "Banking", ["Alpha", "Beta", "Gamma"]),
    ("theme", "Digital", ["Beta", "Gamma"]),
]
POPULATION = {"Alpha", "Beta", "Gamma"}


def _store(
    path: Path,
    *,
    metrics: dict[str, list[str]] | None = None,
    created: dict[str, str] | None = None,
    computed_at: str | dict[str, str] = "2026-12-03T00:00:00",
) -> None:
    """Hyper incidence store + a graph_analytics carrying ``metrics``.

    Default: every hyper metric present over the full population (green).
    ``created`` stamps each hyperedge label's ``created_at``, turning the
    hyperedge-change rule on (a bare ``hyper_edges`` skips it). ``computed_at``
    is one stamp for every metric or a per-metric map.
    """
    if metrics is None:
        metrics = {m: sorted(POPULATION) for m in hf.HYPER_METRICS}
    conn = connect(path)
    conn.execute(
        "CREATE TABLE hyper_edges (id BIGINT, edge_type VARCHAR, label VARCHAR, weight DOUBLE"
        + (", created_at VARCHAR)" if created is not None else ")")
    )
    conn.execute(
        "CREATE TABLE hyper_incidences (edge_id BIGINT, entity_name VARCHAR, weight DOUBLE)"
    )
    conn.execute(
        "CREATE TABLE graph_analytics (metric VARCHAR, entity_name VARCHAR, value VARCHAR, "
        "computed_at VARCHAR)"
    )
    for i, (edge_type, label, members) in enumerate(EDGES, start=1):
        if created is not None:
            conn.execute(
                "INSERT INTO hyper_edges VALUES (?, ?, ?, NULL, ?)",
                (i, edge_type, label, created[label]),
            )
        else:
            conn.execute("INSERT INTO hyper_edges VALUES (?, ?, ?, NULL)", (i, edge_type, label))
        for m in members:
            conn.execute("INSERT INTO hyper_incidences VALUES (?, ?, NULL)", (i, m))
    for metric, names in metrics.items():
        stamp = computed_at[metric] if isinstance(computed_at, dict) else computed_at
        for name in names:
            conn.execute(
                "INSERT INTO graph_analytics VALUES (?, ?, '{}', ?)", (metric, name, stamp)
            )
    conn.close()


def test_all_metrics_present_is_green(tmp_path: Path):
    store = tmp_path / "fresh.duckdb"
    _store(store)
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 0
    assert "OK" in lines[0]


def test_missing_metric_fails(tmp_path: Path):
    store = tmp_path / "missing.duckdb"
    _store(store, metrics={"core_periphery": ["Alpha"]})
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    body = "\n".join(lines)
    assert "MISSING" in body
    assert "make recompute-hyper" in body


def test_population_drift_fails(tmp_path: Path):
    store = tmp_path / "drift.duckdb"
    metrics = {m: sorted(POPULATION) for m in hf.HYPER_METRICS}
    metrics["core_periphery"] = sorted(POPULATION | {"Gone Co"})
    _store(store, metrics=metrics)
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    body = "\n".join(lines)
    assert "DRIFTED" in body and "Gone Co" in body
    assert "make recompute-hyper" in body


def test_metric_smaller_than_population_is_ok(tmp_path: Path):
    # Singletons/giants/off-component nodes are dropped by design, so a
    # metric over a SUBSET of the population must not fail.
    store = tmp_path / "subset.duckdb"
    _store(store, metrics={m: ["Beta"] for m in hf.HYPER_METRICS})
    rc, _ = hf.check_hyper_freshness(store)
    assert rc == 0


def test_empty_graph_analytics_fails(tmp_path: Path):
    store = tmp_path / "empty.duckdb"
    _store(store, metrics={})
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    assert "\n".join(lines).count("MISSING") == len(hf.HYPER_METRICS)


def test_absent_store_fails_without_creating_it(tmp_path: Path):
    store = tmp_path / "absent.duckdb"
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    assert "absent" in lines[0]
    assert not store.exists()


#: The live shape on 2026-12-05: one family re-derived on Dec 4 after every
#: lane's last run.
REDERIVED = {"Banking": "2026-09-13 09:15:11", "Digital": "2026-12-04 22:03:24"}


def test_metrics_older_than_the_newest_hyperedge_fail(tmp_path: Path):
    # presence + entity-subset alone passed this store; the metrics describe
    # a hypergraph that no longer exists
    store = tmp_path / "stale.duckdb"
    _store(store, created=REDERIVED, computed_at="2026-12-03 18:20:32")
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    body = "\n".join(lines)
    assert body.count("STALE") == len(hf.HYPER_METRICS)
    assert "1 hyperedge(s) minted after it: theme +1" in body  # the family, named
    assert "make recompute-hyper" in body


def test_metrics_run_after_the_newest_hyperedge_are_ok(tmp_path: Path):
    store = tmp_path / "after.duckdb"
    _store(store, created=REDERIVED, computed_at="2026-12-04 22:03:24")  # same second counts
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 0
    assert "newest in-scope hyperedge 2026-12-04 22:03" in "\n".join(lines)


def test_only_the_lanes_that_ran_before_the_change_are_stale(tmp_path: Path):
    # recomputing one lane clears that lane's verdict and no other
    store = tmp_path / "one.duckdb"
    fresh = "2026-12-04 22:03:25"
    _store(
        store,
        created=REDERIVED,
        computed_at={m: fresh for m in hf.HYPER_METRICS}
        | {"core_periphery": "2026-12-03 18:20:32"},
    )
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 1
    body = "\n".join(lines)
    assert body.count("STALE") == 1
    assert "core_periphery" in body.split("STALE")[0].splitlines()[-1]
    assert "last run 2026-12-03 18:20" in body
    assert body.count(" OK (") == len(hf.HYPER_METRICS) - 1


def test_unparseable_stamps_never_fail(tmp_path: Path):
    # a stamp the parser cannot read is missing evidence, not a verdict
    store = tmp_path / "junk.duckdb"
    _store(store, created={"Banking": "13-Sep-2026", "Digital": ""}, computed_at="not a date")
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 0
    assert "newest hyperedge" not in "\n".join(lines)


def test_scope_matches_the_lane_defaults():
    """The freshness scope is the union of the three lanes' DEFAULT_SOURCES —
    a lane that widens its default must widen the check consciously."""
    from helpers.graph.hyper_centralities import FULL_SOURCES as C
    from helpers.graph.hyper_communities import DEFAULT_SOURCES as M
    from helpers.graph.hyper_core_periphery import DEFAULT_SOURCES as P

    assert set(hf.SCOPE_FAMILIES) == set(M) | set(C) | set(P)


def test_out_of_scope_mints_do_not_flag(tmp_path: Path):
    """2026-12-05: maint's S0 prune re-minted 2,138 subsidiary/supply rows
    after every lane — out-of-scope families cannot stale the taxonomy-scope
    metrics. 2026-12-06 (D21 full-universe default): supply/subsidiary are
    now IN scope — the only out-of-scope family left is country (the
    measured-degenerate giant star no default lane reads)."""
    store = tmp_path / "scope.duckdb"
    metrics = {m: sorted(POPULATION) for m in hf.HYPER_METRICS}
    # in-scope families minted well before the metric runs: only the
    # out-of-scope country mint is late
    _store(
        store,
        metrics=metrics,
        created={"Banking": "2026-09-13 09:15:11", "Digital": "2026-09-13 09:15:11"},
        computed_at="2026-12-03 18:20:32",
    )
    conn = __import__("duckdb").connect(str(store))
    conn.execute(
        "INSERT INTO hyper_edges VALUES (9, 'country', 'India', 1.0, '2026-12-05 11:34:31')"
    )
    conn.close()
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 0  # country is not in SCOPE_FAMILIES
    assert not any("STALE" in ln for ln in lines)


def test_sql_in_lists_match_the_constants():
    """The scope reads spell their IN-lists in the SQL text (the quack wire
    binds scalars only); each list must stay equal to the constant it mirrors."""
    import re

    metrics = set(re.findall(r"'([a-z_]+)'", hf._METRIC_ROWS_SQL))
    families = set(re.findall(r"'([a-z_]+)'", hf._SCOPE_MINTS_SQL))
    assert metrics == set(hf.HYPER_METRICS)
    assert families == set(hf.SCOPE_FAMILIES)


def _run_stamps(store: Path) -> dict[str, str]:
    conn = connect(store)
    try:
        return dict(conn.execute("SELECT key, value FROM db_meta").fetchall())
    finally:
        conn.close()


def _analytics_store(store: Path) -> None:
    """graph_analytics with the computed_at DEFAULT + db_meta — the two
    tables ``write_analytics`` touches."""
    conn = connect(store)
    conn.execute(
        "CREATE TABLE graph_analytics (entity_name VARCHAR, metric VARCHAR, value VARCHAR, "
        "computed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (metric, entity_name))"
    )
    conn.execute("CREATE TABLE db_meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    conn.close()


def test_write_analytics_records_a_run_stamp_even_when_no_value_changes(tmp_path: Path):
    from helpers.graph.algorithms import write_analytics

    store = tmp_path / "runs.duckdb"
    _analytics_store(store)
    # explicit conn: the default would open the PRODUCTION research store
    conn = connect(store)
    values = {"Alpha": {"value": 0.5}, "Beta": {"value": 0.25}}
    write_analytics("ho_pagerank", values, conn, replace_population=True)
    before = _run_stamps(store)
    assert set(before) == {"analytics_run:ho_pagerank"}
    first = dict(conn.execute("SELECT entity_name, computed_at FROM graph_analytics").fetchall())
    # the recompute that reproduces every value: rows untouched, run advanced
    write_analytics("ho_pagerank", values, conn, replace_population=True)
    assert (
        dict(conn.execute("SELECT entity_name, computed_at FROM graph_analytics").fetchall())
        == first
    )
    conn.close()
    after = _run_stamps(store)
    assert after["analytics_run:ho_pagerank"] > before["analytics_run:ho_pagerank"]


def test_write_analytics_without_db_meta_still_writes(tmp_path: Path):
    from helpers.graph.algorithms import write_analytics

    store = tmp_path / "nodm.duckdb"
    _analytics_store(store)
    conn = connect(store)
    conn.execute("DROP TABLE db_meta")  # prune the bookkeeping table
    n = write_analytics("ho_pagerank", {"Alpha": {"value": 0.5}}, conn)
    assert n == 1
    assert conn.execute("SELECT count(*) FROM graph_analytics").fetchone()[0] == 1
    conn.close()


def test_run_stamp_clears_stale_when_the_recompute_changed_no_value(tmp_path: Path):
    # the 2026-12-16 live shape: every metric older than the newest
    # hyperedge, recompute reproduced all values -> computed_at never moved
    store = tmp_path / "rerun.duckdb"
    _store(store, created=REDERIVED, computed_at="2026-12-03 18:20:32")
    assert hf.check_hyper_freshness(store)[0] == 1
    conn = connect(store)
    conn.execute("CREATE TABLE db_meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    for metric in hf.HYPER_METRICS:
        conn.execute(
            "INSERT INTO db_meta VALUES (?, ?)", (f"analytics_run:{metric}", "2026-12-06 09:00:00")
        )
    conn.close()
    rc, lines = hf.check_hyper_freshness(store)
    assert rc == 0, lines
    assert "every metric ran after it" in "\n".join(lines)


def test_a_run_stamp_older_than_the_rows_never_moves_last_run_backwards(tmp_path: Path):
    store = tmp_path / "older.duckdb"
    # rows ran AFTER the mints (green); an older run stamp must not re-flag
    _store(store, created=REDERIVED, computed_at="2026-12-04 22:03:24")
    conn = connect(store)
    conn.execute("CREATE TABLE db_meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    for metric in hf.HYPER_METRICS:
        conn.execute(
            "INSERT INTO db_meta VALUES (?, ?)", (f"analytics_run:{metric}", "2026-12-01 00:00:00")
        )
    conn.close()
    assert hf.check_hyper_freshness(store)[0] == 0
