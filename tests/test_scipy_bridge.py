#!/usr/bin/env python3
"""Unit tests for the scipy bridge L1a lane (helpers/graph/scipy_bridge.py).

scipy_graph_bridge S1 = L1's route (d): multi-source dijkstra over the
graph_edges CSR. Runs fully in-repo (.venv has scipy) — no venv gating.
Fixture mirrors the live schema in miniature: a tmp sqlite with
graph_edges + graph_analytics (the duckdb leg of the live stack is not
involved — the bridge is SQLite-only by design). Exception: the
``write_ppr_results`` block at the bottom runs BOTH engines — the writer
is engine-branched and the DuckDB statement must bind.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import duckdb
import numpy as np
import pytest

from helpers.core.db_engine import connect_funnel
from helpers.graph import scipy_bridge as sb
from helpers.graph import algorithms as alg

# component A = {a,b,c} (path), component B = {d,e} (pair).
# distances from a: [0,1,2,inf,inf] — unreachable pairs drop from sums.
_NODES = ["a", "b", "c", "d", "e"]
_EDGES = [("a", "b"), ("b", "c"), ("d", "e")]
_CONTRACT = ["a", "c", "e"]  # deliberately NOT sorted-position order


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    spath = tmp_path / "r.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE graph_edges (source VARCHAR, target VARCHAR, weight REAL)")
    scon.executemany("INSERT INTO graph_edges VALUES (?, ?, 1.0)", _EDGES)
    scon.execute(
        "CREATE TABLE graph_analytics (entity_name VARCHAR, metric VARCHAR, "
        "value VARCHAR, computed_at DATETIME, PRIMARY KEY (metric, entity_name))"
    )
    scon.executemany(
        "INSERT INTO graph_analytics (entity_name, metric, value) VALUES (?, 'closeness_centrality', ?)",
        [(n, "0.0") for n in _CONTRACT],
    )
    scon.commit()
    scon.close()
    return spath


def test_load_projection_deterministic_ids(store):
    A, names = sb.load_projection(store)
    assert names == _NODES  # sorted names = deterministic ids (720e38ff discipline)
    assert A.shape == (5, 5)
    # undirected: both directions present
    assert A[0, 1] == 1 and A[1, 0] == 1 and A[2, 3] == 0


def test_fused_derive_hand_checked():
    # path 0-1-2, source row = distances from node 0: [0, 1, 2]
    D = np.array([[0.0, 1.0, 2.0]])
    clo, harm = sb.fused_derive(D)
    assert clo[0] == pytest.approx(2.0 / 3.0)  # (N-1)/sum_d
    assert harm[0] == pytest.approx(1.5)  # 1/1 + 1/2


def test_fused_derive_unreachable_excluded():
    D = np.array([[0.0, 1.0, np.inf], [1.0, 0.0, np.inf]])
    clo, harm = sb.fused_derive(D)
    assert clo[0] == pytest.approx(2.0)  # (N-1)/sum(reachable) = 2/1
    assert harm[0] == pytest.approx(1.0)
    assert clo[1] == pytest.approx(2.0)
    assert harm[1] == pytest.approx(1.0)


def test_source_positions_contract_order(store):
    """The (d)-spike part-1 shuffle bug: results row i must be contract[i],
    NOT sorted order. Reverse the contract and the positions must follow."""
    A, names = sb.load_projection(store)
    src = sb.source_positions(_CONTRACT, names)
    assert list(src) == [0, 2, 4]  # a=0, c=2, e=4 in contract order
    src_rev = sb.source_positions(list(reversed(_CONTRACT)), names)
    assert list(src_rev) == [4, 2, 0]


def test_source_positions_missing_name_raises(store):
    A, names = sb.load_projection(store)
    with pytest.raises(KeyError):
        sb.source_positions(["a", "ghost"], names)


# jobs=2 fork-splits by design (fork_map CoW); the 3.14 fork-after-threads
# notice is expected here, not a regression signal.
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded.*:DeprecationWarning")
def test_compute_jobs1_matches_jobs2(store):
    A, names = sb.load_projection(store)
    src = sb.source_positions(_CONTRACT, names)
    clo1, harm1 = sb.compute(A, src, jobs=1)
    clo2, harm2 = sb.compute(A, src, jobs=2)
    np.testing.assert_allclose(clo1, clo2)
    np.testing.assert_allclose(harm1, harm2)


def test_values_match_hand_computed(store):
    A, names = sb.load_projection(store)
    src = sb.source_positions(_CONTRACT, names)
    clo, harm = sb.compute(A, src, jobs=1)
    # a: dists [0,1,2,inf,inf] -> clo = 4/3, harm = 1.5
    assert clo[0] == pytest.approx(4.0 / 3.0)
    assert harm[0] == pytest.approx(1.5)
    # e: dists [inf,inf,inf,1,0] -> clo = 4/1, harm = 1.0
    assert clo[2] == pytest.approx(4.0)
    assert harm[2] == pytest.approx(1.0)


def test_cli_end_to_end_apply_vs_dry_run(store, capsys):
    argv = ["closeness-harmonic", "--db", str(store), "--top", "2", "--jobs", "1"]
    # dry-run: no writes
    assert sb.main(argv) == 0
    scon = sqlite3.connect(str(store))
    n_before = scon.execute("SELECT COUNT(*) FROM graph_analytics").fetchone()[0]
    assert n_before == 3  # only the seeded closeness rows

    # apply: 3 closeness + 3 harmonic rows, values json-serialised
    assert sb.main([*argv, "--apply"]) == 0
    rows = scon.execute(
        "SELECT entity_name, metric, value FROM graph_analytics ORDER BY metric, entity_name"
    ).fetchall()
    assert len(rows) == 6
    assert {m for _, m, _ in rows} == {
        "closeness_centrality",
        "harmonic_centrality",
    }
    for _, _, value in rows:
        json.loads(value)  # write_analytics contract: json-serialised values
    # contract order preserved end-to-end: 'a' distances [0,1,2,inf,inf];
    # 4/3 raw, x (2/4)**2 Wasserman-Faust for the 3-node component
    a_clo = json.loads([v for e, m, v in rows if e == "a" and m == "closeness_centrality"][0])
    assert a_clo == pytest.approx(1.0 / 3.0)
    a_harm = json.loads([v for e, m, v in rows if e == "a" and m == "harmonic_centrality"][0])
    assert a_harm == pytest.approx(1.5)
    scon.close()


def test_upsert_on_reapply(store):
    """write_analytics UPSERTs on (metric, entity_name): re-running --apply
    must UPDATE, not duplicate, the contract rows."""
    argv = ["closeness-harmonic", "--db", str(store), "--jobs", "1", "--apply"]
    assert sb.main(argv) == 0
    assert sb.main(argv) == 0
    scon = sqlite3.connect(str(store))
    n = scon.execute("SELECT COUNT(*) FROM graph_analytics").fetchone()[0]
    assert n == 6  # 3 closeness + 3 harmonic, not 12
    scon.close()


def test_routing_command(capsys):
    assert sb.main(["routing"]) == 0
    out = capsys.readouterr().out
    assert "closeness_centrality" in out and "SCIPY" in out


# --------------------------------------------------------------------------- #
# ROUTING dispatch (scipy_routing_dispatch S2) — algorithms.py serves the
# lane for SCIPY-owned metrics on the DB-backed path.
# --------------------------------------------------------------------------- #
def test_routing_table_covers_known_metrics():
    routed = {m for m, o in sb.ROUTING.items() if o == "SCIPY"}
    assert routed == {
        "closeness_centrality",
        "harmonic_centrality",
        sb.YEN_LANE,
        sb.MAXFLOW_LANE,
        sb.PPR_LANE,
    }
    # metric lanes must be dispatchable; the s-t lanes are CLI commands, not metrics
    assert set(sb.ROUTING) <= set(alg._METRIC_DISPATCH) | {
        "link_prediction",
        sb.YEN_LANE,
        sb.MAXFLOW_LANE,
    }
    assert sb.YEN_LANE not in alg._METRIC_DISPATCH
    assert sb.MAXFLOW_LANE not in alg._METRIC_DISPATCH
    assert set(sb.ROUTING.values()) <= {"SCIPY", "ONAGER_DEFAULT", "L1B_FOLD"}


# 2026-12-06 projection rule for the SERVED closeness/harmonic lane: every
# membership star leaves — venue, country (scipy_routing_dispatch, S1) and
# the index (S3, reversing the 2026-10-02 all-edges ruling). Path a-b-c
# plus three membership stars; the surviving lane graph is the path
# itself (IDX hung off a and c only).
_LANE_REL = [("a", "b"), ("b", "c")]
_LANE_STARS = (
    [("a", "IDX", "listed_on_index"), ("c", "IDX", "listed_on_index")]
    + [(n, "NSE", "listed_in") for n in ("a", "b", "c")]
    + [(n, "india", "home_country") for n in ("a", "b", "c")]
)
_LANE_CONTRACT = ["a", "c"]


@pytest.fixture()
def place_store(tmp_path: Path) -> Path:
    spath = tmp_path / "place.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE graph_edges (source VARCHAR, target VARCHAR, edge_type VARCHAR)")
    scon.executemany("INSERT INTO graph_edges VALUES (?, ?, 'competes_with')", _LANE_REL)
    scon.executemany("INSERT INTO graph_edges VALUES (?, ?, ?)", _LANE_STARS)
    scon.execute(
        "CREATE TABLE graph_analytics (entity_name VARCHAR, metric VARCHAR, "
        "value VARCHAR, computed_at DATETIME, PRIMARY KEY (metric, entity_name))"
    )
    for metric in (sb.CLOSINESS_METRIC, sb.HARMONIC_METRIC):
        scon.executemany(
            "INSERT INTO graph_analytics (entity_name, metric, value) VALUES (?, ?, '0.0')",
            [(n, metric) for n in _LANE_CONTRACT],
        )
    scon.commit()
    scon.close()
    return spath


def test_served_lane_drops_every_membership_star(place_store):
    """Place, country and index hubs are all out of the served lane. The
    value pins the projection, not just the name set: on the 4-cycle with
    the index star kept, a scored 0.75; with the place hubs in, 0.833."""
    _, all_names = sb.load_projection(place_store)
    assert {"NSE", "india", "IDX"} <= set(all_names)
    got = alg._run_scipy_lane_pair(place_store)
    for metric in (sb.CLOSINESS_METRIC, sb.HARMONIC_METRIC):
        assert set(got[metric]) == set(_LANE_CONTRACT)
    assert got[sb.CLOSINESS_METRIC]["a"] == pytest.approx(2.0 / 3.0)
    assert got[sb.HARMONIC_METRIC]["c"] == pytest.approx(1.5)


def test_served_lane_scales_closeness_by_reach(place_store):
    """Wasserman-Faust (S4): a row that cannot reach the whole projection
    is scaled by ((r-1)/(N-1))**2; a full-reach row keeps its raw value."""
    A, names = sb.load_centrality_projection(place_store)
    assert names == ["a", "b", "c"]
    src = sb.source_positions(["a"], names)
    raw, _ = sb.compute(A, src, jobs=2)
    assert raw[0] == pytest.approx(2.0 / 3.0)
    scaled, _ = sb.compute(A, src, jobs=2, reach_scaled=True)
    assert scaled[0] == pytest.approx(2.0 / 3.0)


def test_served_lane_fails_loud_on_a_stranded_place_hub(place_store):
    """A contract row for a name the lane can no longer serve is a KeyError
    on every run — never a skipped row, never a stale-served one."""
    scon = sqlite3.connect(str(place_store))
    scon.execute(
        "INSERT INTO graph_analytics (entity_name, metric, value) "
        "VALUES ('india', 'closeness_centrality', '0.453')"
    )
    scon.commit()
    scon.close()
    with pytest.raises(KeyError, match="india"):
        alg._run_scipy_lane_pair(place_store)


def test_load_centrality_projection_default_excludes_every_membership_star(place_store):
    _, names = sb.load_centrality_projection(place_store)
    assert names == ["a", "b", "c"]


def test_cli_stamps_the_served_lane_s_projection(place_store, capsys):
    """The standalone CLI's --apply is a second writer into the contract
    metrics: it must stamp the routed lane's values (2/3 for a on the
    path), never the all-edges ones (0.833 — place hubs in)."""
    argv = [
        "closeness-harmonic",
        "--db",
        str(place_store),
        "--top",
        "1",
        "--jobs",
        "1",
        "--apply",
    ]
    assert sb.main(argv) == 0
    scon = sqlite3.connect(str(place_store))

    def _value(raw: str) -> float:
        # SQLite stamps a bare number; the DuckDB store wraps {"value": x}
        decoded = json.loads(raw)
        return decoded["value"] if isinstance(decoded, dict) else decoded

    rows = dict(
        (m, _value(v))
        for m, v in scon.execute(
            "SELECT metric, value FROM graph_analytics WHERE entity_name = 'a'"
        ).fetchall()
    )
    scon.close()
    assert rows[sb.CLOSINESS_METRIC] == pytest.approx(2.0 / 3.0)
    assert rows[sb.HARMONIC_METRIC] == pytest.approx(1.5)

    # --universe all walks every endpoint of the SAME projection (3 nodes:
    # the membership hubs are not endpoints of it any more)
    capsys.readouterr()
    assert sb.main(["closeness-harmonic", "--db", str(place_store), "--universe", "all"]) == 0
    assert "CSR: n=3 " in capsys.readouterr().err


def test_dispatch_closeness_tmpstore(store):
    got = alg._run_closeness(None, edges=None, db_path=store)
    assert set(got) == set(_CONTRACT)  # contract population, not full graph
    # Wasserman-Faust scaled (2026-12-06): raw (N-1)/sum_d x ((r-1)/(N-1))**2.
    # a: 4/3 x (2/4)**2 = 1/3; the d-e pair: 4.0 x (1/4)**2 = 0.25 — raw it
    # scored 3x the path's ends.
    assert got["a"] == pytest.approx(1.0 / 3.0)
    assert got["c"] == pytest.approx(1.0 / 3.0)
    assert got["e"] == pytest.approx(0.25)


def test_dispatch_harmonic_tmpstore(store):
    got = alg._run_harmonic(None, edges=None, db_path=store)
    assert set(got) == set(_CONTRACT)
    assert got["a"] == pytest.approx(1.5)
    assert got["c"] == pytest.approx(1.5)
    assert got["e"] == pytest.approx(1.0)


def test_dispatch_pair_uses_one_scipy_kernel(store, monkeypatch):
    calls = 0
    real_compute = sb.compute

    def counted_compute(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_compute(*args, **kwargs)

    monkeypatch.setattr(sb, "compute", counted_compute)
    got = alg._run_scipy_lane_pair(store)
    assert calls == 1
    assert got[sb.CLOSINESS_METRIC]["a"] == pytest.approx(1.0 / 3.0)
    assert got[sb.HARMONIC_METRIC]["a"] == pytest.approx(1.5)


def test_dispatch_compute_plumbs_db_path(store):
    got = alg.compute("harmonic_centrality", edges=None, db_path=store)
    assert set(got) == set(_CONTRACT)
    assert got["e"] == pytest.approx(1.0)


def test_dispatch_drift_fails_loud(store):
    scon = sqlite3.connect(str(store))
    scon.execute(
        "INSERT INTO graph_analytics (entity_name, metric, value) VALUES ('ghost', 'closeness_centrality', '0.0')"
    )
    scon.commit()
    scon.close()
    with pytest.raises(KeyError, match="ghost"):
        alg._run_closeness(None, edges=None, db_path=store)


def test_dispatch_empty_projection_fails_loud(tmp_path):
    spath = tmp_path / "empty.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE graph_edges (source VARCHAR, target VARCHAR, weight REAL)")
    scon.execute(
        "CREATE TABLE graph_analytics (entity_name VARCHAR, metric VARCHAR, "
        "value VARCHAR, computed_at DATETIME, PRIMARY KEY (metric, entity_name))"
    )
    scon.execute(
        "INSERT INTO graph_analytics (entity_name, metric, value) VALUES ('a', 'closeness_centrality', '0.0')"
    )
    scon.commit()
    scon.close()
    with pytest.raises(ValueError, match="empty"):
        alg._run_closeness(None, edges=None, db_path=spath)


def test_dispatch_synthetic_edges_stay_onager():
    edges = [(0, 1, 1.0), (1, 2, 1.0), (2, 3, 1.0), (3, 4, 1.0)]
    via_dispatch = alg._run_closeness(None, edges=edges)
    direct = alg.closeness_centrality(None, edges=edges)
    assert via_dispatch == direct  # same Onager path, not the lane
    assert set(via_dispatch) == {0, 1, 2, 3, 4}  # full population, int ids


@pytest.mark.live
def test_dispatch_live_closeness_serving_stack_invariants():
    """Serve-from-cache doctrine (operator ruling 2026-10-11, see the
    betweenness twin in test_l1_betweenness.py): the live assertions are
    the serving-stack invariants — full population, closeness in [0, 1],
    deterministic within a generation. Fresh-exact parity is off-gate
    slow-class; the stamped graph_analytics rows are the durable exact
    record and are deliberately NOT refreshed for lane-served metrics."""
    first = alg._run_closeness(None, edges=None)
    assert len(first) > 1500, "the live centrality universe must be served in full"
    for name, value in first.items():
        assert name, "entity names are non-empty"
        assert 0.0 <= value <= 1.0, f"closeness out of range for {name!r}: {value}"
    second = alg._run_closeness(None, edges=None)
    assert second == first, "serving stack must be deterministic within a generation"


# --------------------------------------------------------------------------- #
# S2 exact-solve lanes (scipy_katz_exact_solve + scipy_eigenvector_eigsh):
# hand oracles, dense-oracle agreement, guard behavior, live parity vs
# FRESH Onager (same generation — never vs persisted rows: lineage is
# not correctness, dispatch proposal §8.1).
# --------------------------------------------------------------------------- #
def _star_csr(n_leaves: int):
    """Star K1,n CSR (center 0, float64, symmetric, no self-loops)."""
    from scipy.sparse import csr_matrix as _csr

    r, c = (
        [0] * n_leaves + list(range(1, n_leaves + 1)),
        list(range(1, n_leaves + 1)) + [0] * n_leaves,
    )
    return _csr(
        (np.ones(2 * n_leaves), (np.array(r), np.array(c))),
        shape=(n_leaves + 1, n_leaves + 1),
    )


def test_katz_star_hand_exact():
    # Proposal §2: star K1,4, beta=1, alpha=0.1 (admissible: radius 0.5):
    # x_c = 1.4/0.96, x_leaf = 1.1458.
    x = sb.katz_scores(_star_csr(4), alpha=0.1, beta=1.0)
    assert x[0] == pytest.approx(1.4 / 0.96)
    assert list(x[1:]) == pytest.approx([1.1 / 0.96] * 4)
    # Dense oracle agreement (acceptance item 3).
    import numpy.linalg as _la

    dense = _la.solve(np.eye(5) - 0.1 * _star_csr(4).toarray(), np.ones(5))
    np.testing.assert_allclose(x, dense, rtol=1e-9)


def test_katz_guard_refuses_beyond_radius():
    # Star K1,4 radius is 0.5: alpha=0.6 must refuse with the bound named.
    with pytest.raises(ValueError, match="0.495"):
        sb.katz_scores(_star_csr(4), alpha=0.6)
    with pytest.raises(ValueError, match="positive"):
        sb.katz_scores(_star_csr(4), alpha=0.0)


def test_katz_near_critical_demo():
    # 200-leaf star: lambda_max = sqrt(200) ~ 14.14, so alpha=0.1 is
    # outside the radius (existing test pins Onager raising "Convergence
    # failed" there) while alpha = 0.9/lambda_max solves exact.
    A = _star_csr(200)
    lam = sb.spectral_radius(A)
    assert lam == pytest.approx(14.1421, rel=1e-3)
    with pytest.raises(ValueError, match="diverges"):
        sb.katz_scores(A, alpha=0.1)
    x = sb.katz_scores(A, alpha=0.9 / lam)
    assert np.all(np.isfinite(x))
    assert x[0] > x[1]  # spread restored (pin would flatten to ~1.0003)


def test_eigenvector_star_matches_eigh():
    # Hand oracle (eigen equation + unit norm): star K1,4 center
    # 1/sqrt(2), leaves 1/sqrt(8) (4*l = 2*c, c^2 + 4*l^2 = 1) + dense
    # oracle (acceptance item 2).
    import numpy.linalg as _la

    A = _star_csr(4)
    v = sb.eigenvector_scores(A)
    assert np.linalg.norm(v) == pytest.approx(1.0)
    assert v[0] == pytest.approx(1 / np.sqrt(2))
    assert list(v[1:]) == pytest.approx([1 / np.sqrt(8)] * 4)
    assert v[0] > 0
    w, vecs = _la.eigh(A.toarray())
    ref = vecs[:, np.argmax(w)]
    ref = ref / np.linalg.norm(ref)
    if ref[np.argmax(np.abs(ref))] < 0:
        ref = -ref
    np.testing.assert_allclose(v, ref, rtol=1e-6)


def test_eigenvector_nonconvergence_raises_loud(monkeypatch):
    from scipy.sparse.linalg import ArpackNoConvergence as _ANC

    def _boom(*a, **k):
        raise _ANC("no-converge", None, None)

    monkeypatch.setattr(sb, "eigsh", _boom)
    with pytest.raises(RuntimeError, match="failed to converge"):
        sb.eigenvector_scores(_star_csr(4))
    with pytest.raises(RuntimeError, match="failed to converge"):
        sb.spectral_radius(_star_csr(4))


@pytest.mark.onager  # pins onager's own "Convergence failed" raise (completed.md #427)
def test_eigenvector_onager_failure_case():
    # P100 slow-mixing path: Onager's fixed 100-iteration loop raises,
    # ARPACK converges (acceptance item 3).
    from helpers.graph import onager as _on

    edges = [(i, i + 1, 1.0) for i in range(100)]
    with pytest.raises(Exception, match="Convergence failed"):
        _on.onager_eigenvector(edges=edges)
    n = 101
    r = list(range(n - 1)) + list(range(1, n))
    c = list(range(1, n)) + list(range(n - 1))
    from scipy.sparse import csr_matrix as _csr

    Ap = _csr((np.ones(2 * (n - 1)), (np.array(r), np.array(c))), shape=(n, n))
    v = sb.eigenvector_scores(Ap)
    assert np.all(np.isfinite(v)) and np.linalg.norm(v) == pytest.approx(1.0)


@pytest.mark.live
def test_exact_lanes_live_parity_vs_fresh():
    # Katz r ~ 1.0 + eigenvector r ~ 1.0 vs fresh Onager (same
    # generation); absolute tolerance (not bit-exact): the C++ stops at
    # its own iteration tolerance (katz maxdiff 7.6e-3 measured).
    A, names = sb.load_centrality_projection()
    xk = sb.katz_scores(A, alpha=1e-4, beta=1.0)
    ve = sb.eigenvector_scores(A)
    mine_k = {names[i]: float(xk[i]) for i in range(len(names))}
    mine_e = {names[i]: float(ve[i]) for i in range(len(names))}
    with alg.bypass_centrality_cache():
        fresh_k = alg.katz_centrality()
        fresh_e = alg.eigenvector_centrality()
    ks = [k for k in mine_k if k in fresh_k]
    xk_a = np.array([mine_k[k] for k in ks])
    yk_a = np.array([fresh_k[k] for k in ks])
    assert float(np.corrcoef(xk_a, yk_a)[0, 1]) > 0.999
    assert float(np.max(np.abs(xk_a - yk_a))) < 0.02
    es = [k for k in mine_e if k in fresh_e]
    xe_a = np.array([mine_e[k] for k in es])
    ye_a = np.array([fresh_e[k] for k in es])
    assert float(np.corrcoef(xe_a, ye_a)[0, 1]) > 0.999


def _exact_store(tmp_path, metric):
    spath = tmp_path / f"{metric}.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE graph_edges (source VARCHAR, target VARCHAR, edge_type VARCHAR)")
    # PPR include-only projection (PPR_INCLUDE_EDGE_TYPES) filters edge
    # types, and the katz/eigenvector projection is a DENY-LIST (cited_in
    # left it 2026-12-06): every lane here needs a relational type.
    edge_type = "competes_with"
    scon.executemany(
        f"INSERT INTO graph_edges VALUES (?, ?, '{edge_type}')",  # noqa: S608  # edge_type is a module-local literal pair
        [("a", "b"), ("b", "c"), ("c", "d")],
    )
    scon.execute(
        "CREATE TABLE graph_analytics (entity_name VARCHAR, metric VARCHAR, "
        "value VARCHAR, computed_at DATETIME, PRIMARY KEY (metric, entity_name))"
    )
    scon.executemany(
        "INSERT INTO graph_analytics (entity_name, metric, value) VALUES (?, ?, '0.0')",
        [(n, metric) for n in ["a", "b", "c", "d"]],
    )
    if metric == "pagerank_personalized":
        # ppr_results_table §2: the PPR lane persists here, not in
        # graph_analytics. Same seed-keyed shape as the canonical DDL
        # (helpers/maintenance/migrate_to_graph_edges.py PPR_RESULTS_TABLE_DDL).
        scon.execute(
            "CREATE TABLE ppr_results (seed TEXT NOT NULL, entity TEXT NOT NULL, "
            "score REAL NOT NULL, alpha REAL NOT NULL DEFAULT 0.85, "
            "computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY (seed, entity))"
        )
    scon.commit()
    scon.close()
    return spath


def test_katz_cli_apply_tmpstore(tmp_path):
    spath = _exact_store(tmp_path, "katz_centrality")
    assert sb.main(["katz", "--db", str(spath), "--top", "2", "--apply"]) == 0
    scon = sqlite3.connect(str(spath))
    rows = scon.execute(
        "SELECT entity_name, value FROM graph_analytics WHERE metric='katz_centrality'"
    ).fetchall()
    scon.close()
    assert len(rows) == 4
    vals = {e: float(v) for e, v in rows}
    assert vals["b"] > vals["a"] > 0  # interior outranks leaf


def test_eigenvector_cli_apply_tmpstore(tmp_path):
    spath = _exact_store(tmp_path, "eigenvector_centrality")
    assert sb.main(["eigenvector", "--db", str(spath), "--top", "2", "--apply"]) == 0
    scon = sqlite3.connect(str(spath))
    n = scon.execute(
        "SELECT COUNT(*) FROM graph_analytics WHERE metric='eigenvector_centrality'"
    ).fetchone()[0]
    scon.close()
    assert n == 4


def test_live_parity_checks_are_classified():
    from tests import test_l1_betweenness

    checks = (
        test_dispatch_live_closeness_serving_stack_invariants,
        test_exact_lanes_live_parity_vs_fresh,
        test_l1_betweenness.test_dispatch_live_betweenness_serving_stack_invariants,
    )
    assert all(
        any(mark.name == "live" for mark in getattr(check, "pytestmark", ())) for check in checks
    )


# --------------------------------------------------------------------------- #
# s-t lanes (scipy_st_lanes_routing_switch): ROUTING switch + wall-clock
# budget guard; toy oracles from the archived Yen / max-flow proposals.
# --------------------------------------------------------------------------- #
def _undirected_csr(n: int, edges: list[tuple[int, int, float]]):
    from scipy.sparse import csr_matrix as _csr

    r = [a for a, _, _ in edges] + [b for _, b, _ in edges]
    c = [b for _, b, _ in edges] + [a for a, _, _ in edges]
    v = [w for _, _, w in edges] * 2
    return _csr((v, (r, c)), shape=(n, n))


def test_s_t_lanes_registered_and_budgeted():
    assert sb.ROUTING[sb.YEN_LANE] == "SCIPY"
    assert sb.ROUTING[sb.MAXFLOW_LANE] == "SCIPY"
    # the s-t lanes carry wall-clock budgets (switch owns lane TIME); the
    # closeness/harmonic lanes keep their `make perf` budgets instead.
    assert {sb.YEN_LANE, sb.MAXFLOW_LANE} <= set(sb.LANE_BUDGETS)
    # budgets only exist for lanes the switch actually owns
    assert set(sb.LANE_BUDGETS) <= {m for m, o in sb.ROUTING.items() if o == "SCIPY"}


def test_yen_toy_oracle():
    # Archived scipy_yen_k_shortest.md §2: 0-1(1),1-2(2),2-4(1),0-3(2),3-2(2),1-3(3)
    names = ["n0", "n1", "n2", "n3", "n4"]
    A = _undirected_csr(5, [(0, 1, 1), (1, 2, 2), (2, 4, 1), (0, 3, 2), (3, 2, 2), (1, 3, 3)])
    paths = sb.yen_paths(A, names, "n0", "n4", k=3, unweighted=False)
    costs = [c for c, _ in paths]
    assert costs == [4.0, 5.0, 7.0]
    assert paths[0][1] == ["n0", "n1", "n2", "n4"]
    assert paths[1][1] == ["n0", "n3", "n2", "n4"]
    assert paths[2][1] == ["n0", "n1", "n3", "n2", "n4"]
    for _, seq in paths:
        assert len(seq) == len(set(seq))  # simple paths
    assert costs == sorted(costs)  # nondecreasing


def test_maxflow_toy_oracle_clrs():
    # Archived scipy_maximum_flow.md §2: maxflow 23 = mincut.
    from scipy.sparse import csr_array

    nodes = ["s", "v1", "v2", "v3", "v4", "t"]
    idx = {n: i for i, n in enumerate(nodes)}
    edges = [
        ("s", "v1", 16),
        ("s", "v2", 13),
        ("v2", "v1", 4),
        ("v1", "v3", 12),
        ("v3", "v2", 9),
        ("v2", "v4", 14),
        ("v4", "v3", 7),
        ("v3", "t", 20),
        ("v4", "t", 4),
    ]
    cap = csr_array(
        (
            np.array([c for _, _, c in edges], dtype=np.int64),
            (
                np.array([idx[a] for a, _, _ in edges]),
                np.array([idx[b] for _, b, _ in edges]),
            ),
        ),
        shape=(6, 6),
    )
    value, cut = sb.max_flow(cap, nodes, "s", "t")
    assert value == 23
    assert sum(c for _, _, c in cut) == 23  # cut capacity == max flow
    assert ("v1", "v3", 12) in cut
    assert ("v4", "v3", 7) in cut
    assert ("v4", "t", 4) in cut


def test_capacity_projection_dedupes_reverse_edges_and_weights(store):
    con = sqlite3.connect(str(store))
    con.executemany(
        "INSERT INTO graph_edges VALUES (?, ?, ?)",
        [
            ("b", "a", 4.0),
            ("b", "a", 2.0),
            ("a", "b", 3.0),
            ("c", "d", 2.6),
        ],
    )
    con.commit()
    con.close()

    weighted, names = sb.load_capacity_projection(store)
    pos = {name: i for i, name in enumerate(names)}
    assert weighted[pos["a"], pos["b"]] == 4
    assert weighted[pos["b"], pos["a"]] == 4
    assert weighted[pos["c"], pos["d"]] == 3

    unit, unit_names = sb.load_capacity_projection(store, unweighted=True)
    unit_pos = {name: i for i, name in enumerate(unit_names)}
    assert unit[unit_pos["a"], unit_pos["b"]] == 1
    assert unit[unit_pos["c"], unit_pos["d"]] == 1


def test_yen_k_and_endpoint_guards():
    A = _undirected_csr(3, [(0, 1, 1), (1, 2, 1)])
    names = ["a", "b", "c"]
    with pytest.raises(ValueError, match="unbounded"):
        sb.yen_paths(A, names, "a", "c", k=sb.YEN_K_MAX + 1)
    with pytest.raises(ValueError, match="differ"):
        sb.yen_paths(A, names, "a", "a", k=1)
    with pytest.raises(KeyError, match="ghost"):
        sb.yen_paths(A, names, "a", "ghost", k=1)


def test_budget_guard_raises(monkeypatch):
    A = _undirected_csr(3, [(0, 1, 1), (1, 2, 1)])
    monkeypatch.setitem(sb.LANE_BUDGETS, sb.YEN_LANE, 0.0)
    with pytest.raises(RuntimeError, match="wall-clock budget"):
        sb.yen_paths(A, ["a", "b", "c"], "a", "c", k=1)


def test_switch_guard_raises(monkeypatch):
    from scipy.sparse import csr_array

    monkeypatch.setitem(sb.ROUTING, sb.MAXFLOW_LANE, "ONAGER_DEFAULT")
    cap = csr_array((np.ones(2, dtype=np.int64), ([0, 1], [1, 2])), shape=(3, 3))
    with pytest.raises(RuntimeError, match="not routed to SCIPY"):
        sb.max_flow(cap, ["a", "b", "c"], "a", "c")


def test_s_t_cli_yen_and_max_flow(store, capsys):
    assert sb.main(["yen", "--db", str(store), "--source", "a", "--sink", "c", "--k", "1"]) == 0
    yen_output = capsys.readouterr().out
    assert "yen a -> c: 1 path(s) (k=1)" in yen_output
    assert "a -> b -> c" in yen_output

    assert sb.main(["max-flow", "--db", str(store), "--source", "a", "--sink", "c"]) == 0
    max_flow_output = capsys.readouterr().out
    assert "max-flow a -> c: value=1" in max_flow_output
    assert "min-cut:" in max_flow_output


def test_s_t_cli_budget_guard(store, monkeypatch):
    monkeypatch.setitem(sb.LANE_BUDGETS, sb.YEN_LANE, 0.0)
    with pytest.raises(RuntimeError, match="wall-clock budget"):
        sb.main(["yen", "--db", str(store), "--source", "a", "--sink", "c", "--k", "1"])


@pytest.mark.live
def test_s_t_lanes_live_under_budget():
    A, names = sb.load_projection()
    paths = sb.yen_paths(A, names, "Infosys", "Wipro", k=5)
    assert paths and paths[0][1] == ["Infosys", "Wipro"]
    cap, cnames = sb.load_capacity_projection()
    value, cut = sb.max_flow(cap, cnames, "Infosys", "Wipro")
    assert value > 0 and cut


# --- scipy_exact_universe: structure lane + all-universe centralities ---


def test_fused_derive_counts_wasserman_faust(store):
    """counts feed the WF factor: full-reach rows scale by 1.0, the
    2-node pair stops exploding (raw clo 4 -> 0.25)."""
    A, names = sb.load_projection(store)
    clo, harm, counts = sb.compute(A, np.arange(A.shape[0]), jobs=1, return_counts=True)
    pos = {n: i for i, n in enumerate(names)}
    assert counts[pos["d"]] == 2
    wf = clo * ((counts - 1.0) / (A.shape[0] - 1)) ** 2
    assert abs(wf[pos["a"]] - 1 / 3) < 1e-12  # r=3, sum=3: (2/4)*(2/3)
    assert abs(wf[pos["d"]] - 0.25) < 1e-12  # raw 4.0 -> 4.0 * (1/4)^2


def test_closeness_harmonic_all_universe_refuses_apply(store):
    with pytest.raises(ValueError, match="refuses --apply"):
        sb.main(
            [
                "closeness-harmonic",
                "--universe",
                "all",
                "--apply",
                "--db",
                str(store),
                "--metrics",
                "closeness",
            ]
        )


def test_closeness_harmonic_all_universe_dryrun(store, capsys):
    rc = sb.main(
        [
            "closeness-harmonic",
            "--universe",
            "all",
            "--db",
            str(store),
            "--metrics",
            "closeness",
            "--top",
            "5",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "sources: 5 (all)" in captured.err
    out = captured.out
    assert "compute-only" in out
    assert "b: 0.500000" in out  # WF top: center of the path component


def _full_universe_oracle(A):
    """Plain-Python oracle for full_universe_stats: per-node hop lists off the
    full distance matrix, harmonic summed with math.fsum."""
    import math

    from scipy.sparse.csgraph import connected_components, dijkstra

    n = A.shape[0]
    D = dijkstra(A, directed=False, unweighted=True)
    n_comp, comp = connected_components(A, directed=False)
    sizes = np.bincount(comp, minlength=n_comp)
    giant = int(sizes.argmax())
    clo, harm, ecc, reach, sums = [], [], [], [], []
    for s in range(n):
        hops = [int(x) for x in D[s] if np.isfinite(x) and x > 0]
        sum_d, r = sum(hops), len(hops)
        clo.append((n - 1) / sum_d * (r / (n - 1)) ** 2 if sum_d else 0.0)
        harm.append(math.fsum(1.0 / h for h in hops))
        ecc.append(max(hops) if hops else 0)
        reach.append(r)
        sums.append(sum_d)
    ecc_a, reach_a = np.array(ecc), np.array(reach)
    total_sum, total_cnt = float(sum(sums)), int(sum(reach))
    ecc_all, giant_rows = ecc_a[reach_a > 0], (comp == giant) & (reach_a > 0)
    return {
        "closeness": np.array(clo),
        "harmonic": np.array(harm),
        "structure": {
            "diameter": int(ecc_all.max()) if ecc_all.size else 0,
            "radius": int(ecc_a[giant_rows].min()) if giant_rows.any() else 0.0,
            "avg_path_length": (total_sum / total_cnt) if total_cnt else 0.0,
            "reachable_pairs": total_cnt,
            "components": int(n_comp),
            "largest_component": int(sizes[giant]),
            **sb._structure_scalars(A),
        },
    }


def test_structure_scalars_bool_input_does_not_saturate():
    """load_projection builds a BOOL CSR; bool matmul saturates at True and
    undercounted triangles on the live stamp (19,785 vs 156,542, 2026-12-12).
    The kernel must cast before multiplying."""
    from scipy.sparse import csr_matrix

    # K4: every one of the 4 nodes sits in all 4 triangles.
    r, c = [], []
    for i in range(4):
        for j in range(4):
            if i != j:
                r.append(i)
                c.append(j)
    A = csr_matrix((np.ones(len(r), dtype=np.bool_), (r, c)), shape=(4, 4))
    got = sb._structure_scalars(A)
    assert got["triangles"] == 4
    assert got["transitivity"] == pytest.approx(1.0)
    assert got["avg_clustering"] == pytest.approx(1.0)


def _componented_csr():
    """54 nodes: a random 40-node core, a 5-cycle (40-44), a 7-node path
    (45-51) and two isolated nodes (52, 53) — built like load_projection."""
    from scipy.sparse import csr_matrix

    rng = np.random.default_rng(7)
    edges = set()
    while len(edges) < 60:
        s, t = (int(x) for x in rng.integers(0, 40, size=2))
        if s != t:
            edges.add((min(s, t), max(s, t)))
    edges |= {(40 + i, 40 + (i + 1) % 5) for i in range(5)}
    edges |= {(45 + i, 46 + i) for i in range(6)}
    r = np.fromiter((s for s, _ in edges), dtype=np.int64, count=len(edges))
    c = np.fromiter((t for _, t in edges), dtype=np.int64, count=len(edges))
    both = np.concatenate([r, c])
    return csr_matrix((np.ones(both.size), (both, np.concatenate([c, r]))), shape=(54, 54))


def test_full_universe_stats_hand_oracle(store):
    """Path a-b-c + pair d-e: WF closeness, raw harmonic and the structure
    scalars by hand (giant-component radius)."""
    A, names = sb.load_projection(store)
    res = sb.full_universe_stats(A, jobs=1)
    pos = {n: i for i, n in enumerate(names)}
    assert res["closeness"][pos["a"]] == pytest.approx(1 / 3, abs=1e-12)
    assert res["closeness"][pos["b"]] == pytest.approx(0.5, abs=1e-12)
    assert res["closeness"][pos["d"]] == pytest.approx(0.25, abs=1e-12)
    assert dict(zip(names, res["harmonic"], strict=True)) == {
        "a": 1.5,
        "b": 2.0,
        "c": 1.5,
        "d": 1.0,
        "e": 1.0,
    }
    assert res["structure"] == {
        "diameter": 2,
        "radius": 1,
        "avg_path_length": 1.25,
        "reachable_pairs": 8,
        "components": 2,  # the path and the pair
        "largest_component": 3,
        # I4 scalars: 3 edges over 5 nodes; no triangles -- every node is a
        # path interior at best with non-adjacent neighbours, so every local
        # coefficient is 0 and the mean is 0 too.
        "density": 0.3,
        "transitivity": 0.0,
        "avg_clustering": 0.0,
        "assortativity": pytest.approx(-0.5),
        "triangles": 0,
    }


def test_full_universe_stats_matches_oracle_across_block_sizes(monkeypatch):
    """The hop-histogram reduction equals the plain oracle whatever the row
    block (one block, ragged tail, one row per block); isolated rows score 0."""
    A = _componented_csr()
    ref = _full_universe_oracle(A)
    for block in (256, 8, 1):  # 54 rows: one block / 6×8+5 / per-row
        monkeypatch.setattr(sb, "_FULL_UNIVERSE_BLOCK", block)
        res = sb.full_universe_stats(A, jobs=1)
        np.testing.assert_allclose(res["closeness"], ref["closeness"], rtol=0, atol=1e-12)
        np.testing.assert_allclose(res["harmonic"], ref["harmonic"], rtol=1e-12)
        assert res["structure"] == ref["structure"]
    # isolated rows score 0; a 5-cycle node sees 1, 1, 2, 2 hops -> 1+1+0.5+0.5
    assert res["closeness"][52:].tolist() == [0.0, 0.0]
    assert res["harmonic"][52:].tolist() == [0.0, 0.0]
    assert res["harmonic"][40:45].tolist() == [3.0] * 5
    # core + cycle + path + two singletons (the random core may split further)
    assert res["structure"]["components"] >= 4
    assert res["structure"]["largest_component"] >= 7


def test_full_universe_stats_empty_graph():
    from scipy.sparse import csr_matrix

    res = sb.full_universe_stats(csr_matrix((0, 0)), jobs=1)
    assert res["closeness"].size == 0 and res["harmonic"].size == 0
    assert res["structure"] == {
        "diameter": 0,
        "radius": 0,
        "avg_path_length": 0.0,
        "reachable_pairs": 0,
        "components": 0,
        "largest_component": 0,
    }


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded.*:DeprecationWarning")
def test_full_universe_stats_jobs2_matches_jobs1(monkeypatch):
    """Shard boundaries (54 -> 27 | 27) and block boundaries inside them."""
    A = _componented_csr()
    monkeypatch.setattr(sb, "_FULL_UNIVERSE_BLOCK", 7)
    one = sb.full_universe_stats(A, jobs=1)
    two = sb.full_universe_stats(A, jobs=2)
    np.testing.assert_array_equal(two["closeness"], one["closeness"])
    np.testing.assert_allclose(two["harmonic"], one["harmonic"], rtol=1e-12)
    assert two["structure"] == one["structure"]


def _hop_hist_lane_available() -> bool:
    try:
        import graph_kernels
    except ImportError:
        return False
    return hasattr(graph_kernels, "hop_hist_sources")


def test_full_universe_kernel_lane_matches_scipy_lane(monkeypatch):
    """SB_RUST auto (kernel) vs off (scipy) on the componented oracle graph.

    Kernel lane = archive/graph/rust_simd_cosine_hop_histogram.md S2: closeness
    and the structure scalars must be EXACT; harmonic goes through the
    histogram dot in both lanes and may differ by float reassociation only
    (pinned rtol=1e-12; measured 1.7e-16 on the live projection).
    """
    if not _hop_hist_lane_available():
        if os.environ.get("GRAPH_KERNELS_STRICT") == "1":
            pytest.fail(
                "graph_kernels lacks hop_hist_sources (stale build) under GRAPH_KERNELS_STRICT=1"
            )
        pytest.skip("graph_kernels.hop_hist_sources not installed")
    A = _componented_csr()
    monkeypatch.setenv("SB_RUST", "off")
    ref = sb.full_universe_stats(A, jobs=1)
    monkeypatch.delenv("SB_RUST", raising=False)  # auto -> kernel
    ker = sb.full_universe_stats(A, jobs=1)
    monkeypatch.setenv("SB_RUST", "force")
    forced = sb.full_universe_stats(A, jobs=1)
    monkeypatch.delenv("SB_RUST", raising=False)
    for lane in (ker, forced):
        np.testing.assert_array_equal(lane["closeness"], ref["closeness"])
        np.testing.assert_allclose(lane["harmonic"], ref["harmonic"], rtol=1e-12)
        assert lane["structure"] == ref["structure"]


def test_full_universe_force_mode_is_loud_without_the_lane(monkeypatch):
    """force + stale/missing extension raises; off stays a silent fallback."""
    A = _componented_csr()
    monkeypatch.setenv("SB_RUST", "off")  # incumbent scipy lane, silent
    res = sb.full_universe_stats(A, jobs=1)
    assert res["structure"]["components"] >= 4
    try:
        import graph_kernels as gk
    except ImportError:
        pytest.skip("graph_kernels not installed")
    monkeypatch.setenv("SB_RUST", "force")
    monkeypatch.delattr(gk, "hop_hist_sources", raising=False)  # stale build
    with pytest.raises(RuntimeError, match="stale build"):
        sb.full_universe_stats(A, jobs=1)
    monkeypatch.setitem(sys.modules, "graph_kernels", None)  # extension gone
    with pytest.raises(RuntimeError, match="not installed"):
        sb.full_universe_stats(A, jobs=1)


# --------------------------------------------------------------------------- #
# Personalized PageRank (scipy exact-solve lane) — proposal
# doc/improvements/archive/graph/scipy_personalized_pagerank.md §4
# --------------------------------------------------------------------------- #
def test_ppr_hand_oracle_ab():
    # Hand oracle (proposal §4.1): a-b path, seed a, alpha=0.85.
    from scipy.sparse import csr_matrix as _csr

    A = _csr(np.array([[0.0, 1.0], [1.0, 0.0]]))
    x = sb.personalized_pagerank_scores(A, ["a", "b"], "a", alpha=0.85)
    # x = (I-a*P^T)^-1 (1-a)v ; P=[[0,1],[1,0]] symmetric
    # => x_a = 0.15/(1-0.85^2) = 0.5405405..., x_b = 0.85 * x_a = 0.4594594...
    assert x[0] == pytest.approx(0.15 / (1 - 0.85**2), rel=1e-9)
    assert x[1] == pytest.approx(0.85 * 0.15 / (1 - 0.85**2), rel=1e-9)
    assert float(x.sum()) == pytest.approx(1.0, abs=1e-9)


def test_ppr_dense_oracle():
    # Dense oracle (§4.2): numpy solve over the same matrix.
    import numpy.linalg as _la

    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    x = sb.personalized_pagerank_scores(A, names, "l1", alpha=0.85)
    # Build P = D^-1 A (symmetric here; row-normalisable).
    deg = A.sum(axis=1).A1 if hasattr(A.sum(axis=1), "A1") else np.asarray(A.sum(axis=1)).ravel()
    P = A.toarray() / deg[:, None]
    v = np.zeros(5)
    v[1] = 1.0
    ref = _la.solve(np.eye(5) - 0.85 * P.T, 0.15 * v)
    np.testing.assert_allclose(x, ref, rtol=1e-6)


def test_ppr_seed_conditioning_and_missing():
    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    x1 = sb.personalized_pagerank_scores(A, names, "l1", alpha=0.85)
    x2 = sb.personalized_pagerank_scores(A, names, "l2", alpha=0.85)
    # Seed mass follows the seed (hub degree trait — the center dominates
    # any leaf seed, but the seeded leaf outscores the other leaves).
    assert not np.allclose(x1, x2)
    assert x1[1] > x1[2] and x2[2] > x2[1]  # seeded leaf > other leaves
    with pytest.raises(KeyError, match="not in the projection"):
        sb.personalized_pagerank_scores(A, names, "nope", alpha=0.85)
    with pytest.raises(ValueError, match=r"alpha must be in \(0, 1\)"):
        sb.personalized_pagerank_scores(A, names, "l1", alpha=1.0)


def test_ppr_kernel_lane_engages_and_weighted_falls_back():
    """S2 kernel lane (2026-11-14): personalized_pagerank_scores prefers
    the Rust power-iteration kernel on binary CSR (parity vs the spsolve
    solve pinned at 1.7e-13 live) and falls back to scipy for weighted
    input — the kernel is topology-only."""
    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    try:
        import graph_kernels as gk
    except ImportError:
        gk = None
    if gk is not None and not hasattr(gk, "personalized_pagerank"):
        gk = None
    if gk is None:
        pytest.skip("graph_kernels extension without personalized_pagerank")
    assert sb._ppr_kernel_lane(A, 1, 0.85) is not None
    ref = sb._ppr_spsolve_lane(A, 1, 0.85)
    xk = sb.personalized_pagerank_scores(A, names, "l1", alpha=0.85)
    np.testing.assert_allclose(xk, ref, atol=1e-10)
    # Uniformly-weighted variant: kernel declines (not binary), scipy
    # normalizes it back to the same P — answers must agree anyway.
    Aw = A.astype(float).copy()
    Aw.data = Aw.data * 2.0
    assert sb._ppr_kernel_lane(Aw, 1, 0.85) is None
    xw = sb.personalized_pagerank_scores(Aw, names, "l1", alpha=0.85)
    np.testing.assert_allclose(xw, ref, atol=1e-9)


def test_ppr_cli_dry_run_and_apply(tmp_path):
    spath = _exact_store(tmp_path, "pagerank_personalized")
    assert sb.main(["pagerank-personalized", "--seed", "a", "--db", str(spath), "--top", "2"]) == 0
    # dry-run wrote nothing: graph_analytics keeps its 4 pre-seeded rows,
    # ppr_results is still empty.
    scon = sqlite3.connect(str(spath))
    n_ga = scon.execute(
        "SELECT COUNT(*) FROM graph_analytics WHERE metric='pagerank_personalized'"
    ).fetchone()[0]
    n0 = scon.execute("SELECT COUNT(*) FROM ppr_results").fetchone()[0]
    scon.close()
    assert n_ga == 4  # _exact_store pre-seeds 4 rows with value '0.0'
    assert n0 == 0
    assert (
        sb.main(
            ["pagerank-personalized", "--seed", "a", "--db", str(spath), "--top", "2", "--apply"]
        )
        == 0
    )
    scon = sqlite3.connect(str(spath))
    rows = scon.execute("SELECT entity, score FROM ppr_results WHERE seed='a'").fetchall()
    n_ga_after = scon.execute(
        "SELECT COUNT(*) FROM graph_analytics WHERE metric='pagerank_personalized'"
    ).fetchone()[0]
    scon.close()
    # ppr_results_table: the PPR lane persists seed-keyed rows in
    # ppr_results; graph_analytics is never touched.
    assert n_ga_after == 4
    vals = {e: float(v) for e, v in rows}
    assert len(vals) == 2  # --top 2 truncation
    assert vals["b"] > vals["a"] > 0  # seed mass decays with path distance
    assert sum(vals.values()) < 1.0  # top-2 slice of a 4-node path


def test_ppr_dispatch_compute(tmp_path):
    # algorithms.compute dispatches the lane (seed required). Needs the
    # include-set edge type: the plain `store` fixture has no edge_type
    # column, so PPR's include-only projection would be empty there.
    spath = _exact_store(tmp_path, "pagerank_personalized")
    res = alg.compute("pagerank_personalized", seed="a", db_path=spath)
    assert res["a"] > res["d"]
    with pytest.raises(ValueError, match="requires a seed"):
        alg.compute("pagerank_personalized", db_path=spath)


def test_ppr_all_ppr_top50_tmpstore(tmp_path, monkeypatch):
    """§3.5 batch scope: 50 India large_cap seeds land in ppr_results,
    one row set per seed; graph_analytics untouched."""
    spath = tmp_path / "top50.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT)")
    scon.execute("CREATE TABLE entity_tags (entity_name TEXT, tag TEXT)")
    scon.execute(
        "CREATE TABLE ppr_results (seed TEXT NOT NULL, entity TEXT NOT NULL, "
        "score REAL NOT NULL, alpha REAL NOT NULL DEFAULT 0.85, "
        "computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "PRIMARY KEY (seed, entity))"
    )
    names = [f"s{i:02d}" for i in range(25)]
    rows = [(names[i], names[i + 1], "competes_with") for i in range(24)]
    rows += [(names[i + 1], names[i], "competes_with") for i in range(24)]
    # 4 tagged seeds (LIMIT 50 keeps them all) with their home_country edges.
    for n in names[:4]:
        rows.append((n, "india", "home_country"))
        scon.execute("INSERT INTO entity_tags VALUES (?, 'market_cap/large_cap')", (n,))
    scon.executemany("INSERT INTO graph_edges VALUES (?, ?, ?)", rows)
    scon.commit()
    scon.close()

    # The batch block builds its projection via the module-level import;
    # point it at the tmp graph (25-node path) instead of the live store.
    import scipy.sparse as _sp

    a = np.zeros((25, 25))
    for i in range(24):
        a[i, i + 1] = 1.0
        a[i + 1, i] = 1.0
    A = _sp.csr_matrix(a)

    def fake_load(db_path=None, *, include_edge_types=None):
        return A, names

    def fake_connect(*_a, **_k):
        return sqlite3.connect(str(spath))

    monkeypatch.setattr(sb, "load_centrality_projection", fake_load)
    monkeypatch.setattr(alg, "connect", fake_connect)

    rc = alg._cli(["--all-ppr-top50", "--apply"])
    assert rc == 0
    scon = sqlite3.connect(str(spath))
    n_rows = scon.execute("SELECT COUNT(*) FROM ppr_results").fetchone()[0]
    n_seeds = scon.execute("SELECT COUNT(DISTINCT seed) FROM ppr_results").fetchone()[0]
    has_ga = scon.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='graph_analytics'"
    ).fetchone()[0]
    scon.close()
    assert rc == 0 and n_seeds == 4
    # top_n = PPR_TOP_DEFAULT (100) > |projection| → all positive rows/seed.
    assert n_rows == 100
    assert has_ga == 0  # batch scope never touches graph_analytics (absent here)


def test_ppr_sector_scope_hybrid(tmp_path):
    """Proposal §5c hybrid per-sector scope: solve on the seed's sector
    cohort UNION its direct relational neighbours. A same-sector node and
    a cross-sector direct neighbour enter; a cross-sector non-neighbour
    stays out (present only in the global solve)."""
    spath = tmp_path / "sector.db"
    scon = sqlite3.connect(str(spath))
    scon.execute("CREATE TABLE entities (name TEXT PRIMARY KEY, sector_classification TEXT)")
    scon.execute("CREATE TABLE graph_edges (source TEXT, target TEXT, edge_type TEXT)")
    scon.execute(
        "CREATE TABLE ppr_results (seed TEXT NOT NULL, entity TEXT NOT NULL, "
        "score REAL NOT NULL, alpha REAL NOT NULL DEFAULT 0.85, "
        "computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "PRIMARY KEY (seed, entity))"
    )
    # a = seed (sector S); b = same sector; x = cross sector, DIRECT
    # neighbour of a; y = cross sector, NO edge to a; z = same sector,
    # linked to b (second hop within cohort).
    rows = [
        ("a", "S"),
        ("b", "S"),
        ("z", "S"),
        ("x", "T"),
        ("y", "T"),
    ]
    scon.executemany("INSERT INTO entities VALUES (?, ?)", rows)
    edges = [
        ("a", "b", "competes_with"),
        ("b", "a", "competes_with"),
        ("a", "x", "supplier_to"),
        ("x", "a", "supplier_to"),
        ("b", "z", "same_group"),
        ("z", "b", "same_group"),
        ("x", "y", "competes_with"),
        ("y", "x", "competes_with"),
    ]
    scon.executemany("INSERT INTO graph_edges VALUES (?, ?, ?)", edges)
    scon.commit()
    scon.close()

    # Sector solve: cohort(a) = {a, b, z} ∪ direct neighbours {x}; y out.
    cohort = sb.sector_cohort(str(spath), "a")
    assert cohort == {"a", "b", "z", "x"}
    # Unknown seed / no-sector-no-neighbours seed → {seed} only.
    assert sb.sector_cohort(str(spath), "ghost") == {"ghost"}

    rc = sb.main(
        ["pagerank-personalized", "--seed", "a", "--sector", "--db", str(spath), "--apply"]
    )
    assert rc == 0
    scon = sqlite3.connect(str(spath))
    got = {r[0] for r in scon.execute("SELECT entity FROM ppr_results WHERE seed='a'")}
    assert "y" not in got  # cross-sector non-neighbour excluded
    assert {"a", "b", "x"} <= got  # seed + same-sector + direct cross-sector
    scon.close()

    # Global solve (no --sector): y enters via the x–y edge.
    rc = sb.main(["pagerank-personalized", "--seed", "a", "--db", str(spath), "--apply"])
    assert rc == 0
    scon = sqlite3.connect(str(spath))
    got_global = {r[0] for r in scon.execute("SELECT entity FROM ppr_results WHERE seed='a'")}
    scon.close()
    assert "y" in got_global
    assert rc == 0


def test_ppr_multi_matches_single_and_missing_seed():
    """S1 batch: scores_multi rows equal the single-seed solves (kernel
    batch or scipy loop, whichever engages), unknown seeds raise KeyError."""
    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    multi = sb.personalized_pagerank_scores_multi(A, names, ["l1", "c"], alpha=0.85)
    single_l1 = sb.personalized_pagerank_scores(A, names, "l1", alpha=0.85)
    single_c = sb.personalized_pagerank_scores(A, names, "c", alpha=0.85)
    np.testing.assert_allclose(multi["l1"], single_l1, atol=1e-10)
    np.testing.assert_allclose(multi["c"], single_c, atol=1e-10)
    with pytest.raises(KeyError, match="not in the projection"):
        sb.personalized_pagerank_scores_multi(A, names, ["l1", "nope"], alpha=0.85)


def test_ppr_alpha_curve_hub_closed_form():
    """Alpha curve (#2 diagnostic): on a star the hub's self-mass has
    the closed form 1/(1+alpha) — leaves return everything (h = a^2 h
    + (1-a) teleport), so the curve pins exact semantics per alpha."""
    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    alphas = (0.5, 0.7, 0.85, 0.95)
    curve = sb.ppr_alpha_curve(A, names, "c", alphas=alphas)
    assert [row["alpha"] for row in curve] == list(alphas)
    for row in curve:
        assert row["self_mass"] == pytest.approx(1.0 / (1.0 + row["alpha"]), rel=1e-6)
        assert row["top_other"] in names and 0.0 < row["top_other_score"] < 1.0


def test_ppr_pair_asymmetry_leaf_pulls_hub():
    """Pair asymmetry (#4): on a star, the leaf's field is ~all hub
    (its only neighbour) while the hub's field spreads across 4 leaves —
    b_to_a > a_to_b and the ratio matches the hand shape."""
    A = _star_csr(4)
    names = ["c", "l1", "l2", "l3", "l4"]
    pair = sb.ppr_pair_asymmetry(A, names, "c", "l1", alpha=0.85)
    assert pair["stronger"] == "l1"
    assert pair["b_to_a"] > pair["a_to_b"] > 0.0
    assert pair["ratio"] == pytest.approx(pair["b_to_a"] / pair["a_to_b"])
    with pytest.raises(KeyError):
        sb.ppr_pair_asymmetry(A, names, "c", "ghost", alpha=0.85)


# ── write_ppr_results: ppr_results seed-keyed UPSERT, both engines ──────────
# Regression (2026-11-28): the pre-fix statement wrote a bare CURRENT_TIMESTAMP
# inside `DO UPDATE SET`, which DuckDB 2.0 binds as a column reference — every
# `--apply` of the PPR lane raised BinderException on the canonical engine, and
# no test reached the writer on DuckDB. DuckDB now takes ONE set-based
# statement; SQLite keeps the per-row loop.

PPR_DDL = (
    "CREATE TABLE ppr_results(seed VARCHAR, entity VARCHAR, score DOUBLE NOT NULL, "
    "alpha DOUBLE DEFAULT(0.85) NOT NULL, "
    "computed_at TIMESTAMP DEFAULT(CURRENT_TIMESTAMP) NOT NULL, "
    "PRIMARY KEY(seed, entity))"
)
_STALE = "2000-01-01 00:00:00"


def _ppr_store(tmp_path: Path, engine: str) -> Path:
    path = tmp_path / ("ppr.db" if engine == "sqlite" else "ppr.duckdb")
    con = sqlite3.connect(str(path)) if engine == "sqlite" else duckdb.connect(str(path))
    con.execute(PPR_DDL)
    con.close()
    return path


def _ppr_rows(con, seed: str) -> dict[str, tuple[float, str]]:
    return {
        entity: (score, str(computed_at))
        for entity, score, computed_at in con.execute(
            "SELECT entity, score, computed_at FROM ppr_results WHERE seed = ? ORDER BY entity",
            (seed,),
        ).fetchall()
    }


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_write_ppr_results_fresh_apply(tmp_path, engine):
    con = connect_funnel(_ppr_store(tmp_path, engine))
    n = sb.write_ppr_results(con, "SEED", {"b": 0.2, "a": 0.1}, alpha=0.85)
    rows = _ppr_rows(con, "SEED")
    assert n == 2
    assert set(rows) == {"a", "b"}
    assert rows["a"][0] == pytest.approx(0.1) and rows["b"][0] == pytest.approx(0.2)
    # stamped by the engine clock, not by the column's stale/sentinel state
    assert all(stamp != _STALE and stamp[:2] == "20" for _, stamp in rows.values())
    assert float(con.execute("SELECT DISTINCT alpha FROM ppr_results").fetchone()[0]) == 0.85
    con.close()


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_write_ppr_results_reapply_is_a_noop(tmp_path, engine):
    """Identical scores + alpha: the DO UPDATE WHERE filters every row, so
    computed_at keeps its old stamp (reruns do not churn the store)."""
    con = connect_funnel(_ppr_store(tmp_path, engine))
    sb.write_ppr_results(con, "SEED", {"a": 0.1, "b": 0.2})
    con.execute("UPDATE ppr_results SET computed_at = ?", (_STALE,))
    assert sb.write_ppr_results(con, "SEED", {"a": 0.1, "b": 0.2}) == 2
    rows = _ppr_rows(con, "SEED")
    assert len(rows) == 2
    assert {stamp for _, stamp in rows.values()} == {_STALE}
    con.close()


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_write_ppr_results_changed_score_restamps(tmp_path, engine):
    con = connect_funnel(_ppr_store(tmp_path, engine))
    sb.write_ppr_results(con, "SEED", {"a": 0.1, "b": 0.2})
    con.execute("UPDATE ppr_results SET computed_at = ?", (_STALE,))
    sb.write_ppr_results(con, "SEED", {"a": 0.9, "b": 0.2})
    rows = _ppr_rows(con, "SEED")
    assert rows["a"][0] == pytest.approx(0.9)
    assert rows["a"][1] != _STALE  # conflict -> update -> restamp
    assert rows["b"][1] == _STALE  # unchanged row is left alone
    assert len(rows) == 2  # PK slots, never append
    con.close()


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_write_ppr_results_replace_drops_stragglers(tmp_path, engine):
    con = connect_funnel(_ppr_store(tmp_path, engine))
    sb.write_ppr_results(con, "SEED", {"a": 0.1, "b": 0.2, "c": 0.3})
    sb.write_ppr_results(con, "SEED", {"a": 0.1, "b": 0.2}, replace=True)
    assert set(_ppr_rows(con, "SEED")) == {"a", "b"}
    sb.write_ppr_results(con, "SEED", {"a": 0.4}, replace=False)
    assert set(_ppr_rows(con, "SEED")) == {"a", "b"}  # UPSERT keeps b
    assert sb.write_ppr_results(con, "SEED", {}, replace=True) == 0
    assert _ppr_rows(con, "SEED") == {}
    con.close()


def test_write_ppr_results_no_bare_current_timestamp_in_do_update():
    """Statement-shape pin behind the binder fix: CURRENT_TIMESTAMP may appear
    in the VALUES / SELECT list only — inside `DO UPDATE SET` DuckDB 2.0 binds
    it as a column reference."""
    for sql in (sb._PPR_UPSERT_ROW_SQL, sb._PPR_UPSERT_SET_SQL):
        head, _, tail = sql.partition("DO UPDATE SET")
        assert tail, sql
        assert "CURRENT_TIMESTAMP" in head.upper()
        assert "CURRENT_TIMESTAMP" not in tail.upper()
        assert "computed_at = excluded.computed_at" in tail
