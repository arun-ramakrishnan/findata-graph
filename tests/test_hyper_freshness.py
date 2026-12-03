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


def _store(path: Path, *, metrics: dict[str, list[str]] | None = None) -> None:
    """Hyper incidence store + a graph_analytics carrying ``metrics``.

    Default: every hyper metric present over the full population (green).
    """
    if metrics is None:
        metrics = {m: sorted(POPULATION) for m in hf.HYPER_METRICS}
    conn = connect(path)
    conn.execute(
        "CREATE TABLE hyper_edges (id BIGINT, edge_type VARCHAR, label VARCHAR, weight DOUBLE)"
    )
    conn.execute(
        "CREATE TABLE hyper_incidences (edge_id BIGINT, entity_name VARCHAR, weight DOUBLE)"
    )
    conn.execute(
        "CREATE TABLE graph_analytics (metric VARCHAR, entity_name VARCHAR, value VARCHAR, "
        "computed_at VARCHAR)"
    )
    for i, (edge_type, label, members) in enumerate(EDGES, start=1):
        conn.execute("INSERT INTO hyper_edges VALUES (?, ?, ?, NULL)", (i, edge_type, label))
        for m in members:
            conn.execute("INSERT INTO hyper_incidences VALUES (?, ?, NULL)", (i, m))
    for metric, names in metrics.items():
        for name in names:
            conn.execute(
                "INSERT INTO graph_analytics VALUES (?, ?, '{}', '2026-12-03T00:00:00')",
                (metric, name),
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
