"""Wiring tests for the HGX compute lanes (hyper_lane_wiring W1).

The lanes became maint-full TIER2 steps — they must never block on a
degenerate store, and their `--apply` write path (via
algorithms.write_analytics) must be pinned: rows appear, re-runs are
idempotent, `computed_at` is never restamped (zero-churn doctrine #147).
Skip paths cover absent tables (fresh DBs), an empty store, and a
guard-exhausted store (the maint-chain fixture shape). The core-periphery
lane (hyper_core_periphery_port S2) carries the same pins.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from helpers.graph import algorithms as alg  # noqa: E402
from helpers.graph import hyper_arrow as ha  # noqa: E402
from helpers.graph import hyper_centralities as hcen  # noqa: E402
from helpers.graph import hyper_communities as hcom  # noqa: E402
from helpers.graph import hyper_core_periphery as hcp  # noqa: E402
from helpers.maintenance.migrate_to_graph_edges import (  # noqa: E402
    ENTITIES_DDL,
    GRAPH_ANALYTICS_DDL,
    HYPER_EDGES_DDL,
    HYPER_INCIDENCES_DDL,
)

CO = ["Alpha", "Beta", "Gamma", "Delta"]


def _build_db(
    path: Path,
    *,
    with_store: bool = True,
    edges: list[tuple[str, str, list[str]]] | None = None,
) -> None:
    """Canonical DDLs + optional hyperedges as (edge_type, label, members).

    Default ``edges`` is a 2-member chain (sector A-B, theme B-C,
    industry C-D): every edge survives the degeneracy guard at n_nodes=4
    (threshold max(2.0, 0.25*4) = 2.0) and the whole graph stays in one
    component.
    """
    if edges is None and with_store:
        edges = [
            ("sector", "Banking", ["Alpha", "Beta"]),
            ("theme", "Digital", ["Beta", "Gamma"]),
            ("industry", "Banks", ["Gamma", "Delta"]),
        ]
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(ENTITIES_DDL)
    conn.execute(GRAPH_ANALYTICS_DDL)
    if with_store:
        conn.execute(HYPER_EDGES_DDL)
        conn.execute(HYPER_INCIDENCES_DDL)
        if edges:
            conn.executemany(
                "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
                [(n,) for n in {m for _, _, ms in edges for m in ms}],
            )
            for edge_type, label, members in edges:
                cur = conn.execute(
                    "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES (?, ?, 'test')",
                    (edge_type, label),
                )
                edge_id = cur.lastrowid
                conn.executemany(
                    "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
                    [(edge_id, m) for m in members],
                )
    conn.commit()
    conn.close()


def _redirect(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
    """Point the lanes' data load AND write_analytics at the tmp DB."""
    monkeypatch.setattr(ha, "DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr(alg, "connect", lambda *a, **k: sqlite3.connect(db_path))


# --- skip paths (never-block) -----------------------------------------------


class TestSkipPaths:
    def test_absent_tables_skip_both_lanes(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "no_store.db"
        _build_db(db, with_store=False)
        _redirect(monkeypatch, db)
        assert hcom._cli([]) == 0
        assert hcen._cli([]) == 0
        out = capsys.readouterr().out
        assert out.count("skipping") == 2

    def test_missing_db_file_skips(self, tmp_path, monkeypatch):
        _redirect(monkeypatch, tmp_path / "never_created.db")
        assert hcom._cli([]) == 0

    def test_empty_store_skips_both_lanes(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "empty_store.db"
        _build_db(db, with_store=True, edges=[])
        _redirect(monkeypatch, db)
        assert hcom._cli([]) == 0
        assert hcen._cli([]) == 0
        assert capsys.readouterr().out.count("skipping") == 2

    def test_guard_exhausted_skips_both_lanes(self, tmp_path, monkeypatch, capsys):
        # singleton-only store: the probe passes (1 hyperedge) but the
        # degeneracy guard drops everything — the maint chain must not die
        db = tmp_path / "singleton.db"
        _build_db(db, edges=[("sector", "Lonely", ["Alpha"])])
        _redirect(monkeypatch, db)
        assert hcom._cli([]) == 0
        assert hcen._cli([]) == 0
        out = capsys.readouterr().out
        assert out.count("degeneracy guard") == 2


# --- --apply write path (was unpinned) --------------------------------------


class TestApplyWritePath:
    def test_communities_apply_writes_idempotent_no_restamp(self, tmp_path, monkeypatch):
        db = tmp_path / "apply.db"
        _build_db(db)
        _redirect(monkeypatch, db)

        assert hcom._cli(["--apply"]) == 0
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT entity_name, value FROM graph_analytics "
            "WHERE metric = 'hypermmsbm_community' ORDER BY entity_name"
        ).fetchall()
        assert len(rows) == 4  # every company in the incidence store
        # sentinel stamp: a re-run must converge value WITHOUT touching it
        conn.execute(
            "UPDATE graph_analytics SET computed_at = '2000-01-01 00:00:00' "
            "WHERE metric = 'hypermmsbm_community'"
        )
        conn.commit()
        conn.close()

        assert hcom._cli(["--apply"]) == 0  # idempotent re-run
        conn = sqlite3.connect(db)
        rows2 = conn.execute(
            "SELECT entity_name, value FROM graph_analytics "
            "WHERE metric = 'hypermmsbm_community' ORDER BY entity_name"
        ).fetchall()
        stamps = conn.execute(
            "SELECT DISTINCT computed_at FROM graph_analytics WHERE metric = 'hypermmsbm_community'"
        ).fetchall()
        conn.close()
        assert rows2 == rows  # seeded fit: values identical
        assert stamps == [("2000-01-01 00:00:00",)]  # upsert never restamps

    def test_centralities_apply_writes_core_lanes(self, tmp_path, monkeypatch):
        db = tmp_path / "cen.db"
        _build_db(db)
        _redirect(monkeypatch, db)

        assert hcen._cli(["--apply"]) == 0
        conn = sqlite3.connect(db)
        counts = dict(
            conn.execute("SELECT metric, COUNT(*) FROM graph_analytics GROUP BY 1").fetchall()
        )
        conn.close()
        assert counts["ho_pagerank"] == 4
        assert counts["s_betweenness"] == 4
        assert counts["s_closeness"] == 4
        # uniform 2-member edges: the eigen trio runs too (S15 gate)
        assert {"eigen_cec", "eigen_zec", "eigen_hec"} <= set(counts)

    def test_centralities_apply_prunes_dropped_entities(self, tmp_path, monkeypatch):
        """graph_analytics_integrity S1/S4 via the centralities lane: the
        stored population of ho_pagerank / s_betweenness / s_closeness is
        exactly the incoming keys, so --apply must prune rows for entities
        that left the incidence population. Plain UPSERT stranded 115
        orphans and made hyper-fresh-check DRIFTED (2026-12-15); the
        sibling lanes already pass replace_population=True.
        """
        db = tmp_path / "cen_prune.db"
        _build_db(db)
        _redirect(monkeypatch, db)

        assert hcen._cli(["--apply"]) == 0
        # an entity known to the entity table but absent from the incidence
        # population, carrying a stranded metric row (FK-honest orphan)
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO entities (name, entity_type) VALUES ('Ghost', 'company')")
        conn.execute(
            "INSERT INTO graph_analytics (entity_name, metric, value) "
            "VALUES ('Ghost', 'ho_pagerank', '0.5')"
        )
        conn.commit()
        conn.close()

        assert hcen._cli(["--apply"]) == 0  # re-run over the same store
        conn = sqlite3.connect(db)
        names = [
            r[0]
            for r in conn.execute(
                "SELECT entity_name FROM graph_analytics WHERE metric = 'ho_pagerank'"
            ).fetchall()
        ]
        conn.close()
        assert "Ghost" not in names, "dropped entity must be pruned by the replace-on-write"
        assert sorted(names) == sorted(CO)

    def test_dry_run_writes_nothing(self, tmp_path, monkeypatch):
        db = tmp_path / "dry.db"
        _build_db(db)
        _redirect(monkeypatch, db)
        assert hcom._cli([]) == 0
        assert hcen._cli([]) == 0
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM graph_analytics").fetchone()[0] == 0
        conn.close()

    def test_hysc_folded_into_communities_apply(self, tmp_path, monkeypatch):
        # HySC rides hyper_communities --apply (folded invocation): on a
        # store with >= HYSC_K entities, both hypermmsbm_community and
        # hysc_community are written; idempotent re-run converges values
        # without touching computed_at (same write-path pin as hy-MMSBM).
        db = tmp_path / "hysc_folded_apply.db"
        n = 30
        entities = [f"C{i}" for i in range(n)]
        edges = [("sector", f"S{i}", [entities[i], entities[i + 1]]) for i in range(n - 1)]
        _build_db(db, edges=edges)
        _redirect(monkeypatch, db)

        assert hcom._cli(["--apply"]) == 0
        conn = sqlite3.connect(db)
        counts = dict(
            conn.execute("SELECT metric, COUNT(*) FROM graph_analytics GROUP BY 1").fetchall()
        )
        conn.close()
        assert counts["hypermmsbm_community"] == n
        assert counts["hysc_community"] == n

        conn = sqlite3.connect(db)
        conn.execute("UPDATE graph_analytics SET computed_at = '2000-01-01 00:00:00'")
        conn.commit()
        conn.close()

        assert hcom._cli(["--apply"]) == 0  # idempotent re-run
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT entity_name, value FROM graph_analytics "
            "WHERE metric = 'hysc_community' ORDER BY entity_name"
        ).fetchall()
        stamps = conn.execute(
            "SELECT DISTINCT computed_at FROM graph_analytics WHERE metric = 'hysc_community'"
        ).fetchall()
        conn.close()
        assert len(rows) == n
        assert stamps == [("2000-01-01 00:00:00",)]  # upsert never restamps


# --- core-periphery lane (hyper_core_periphery_port S2) ----------------------
#
# The ported lane (helpers/graph/hyper_core_periphery.py, repo-native fit in
# core_periphery_mle) is a maint-full TIER2 step like the two above — same
# never-block precheck, same write_analytics path, same pins.


class TestCorePeripheryLane:
    def test_absent_tables_skip(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "hcp_no_store.db"
        _build_db(db, with_store=False)
        _redirect(monkeypatch, db)
        assert hcp._cli([]) == 0
        assert "skipping" in capsys.readouterr().out

    def test_missing_db_file_skips(self, tmp_path, monkeypatch):
        _redirect(monkeypatch, tmp_path / "hcp_never_created.db")
        assert hcp._cli([]) == 0

    def test_empty_store_skips(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "hcp_empty.db"
        _build_db(db, with_store=True, edges=[])
        _redirect(monkeypatch, db)
        assert hcp._cli([]) == 0
        assert "skipping" in capsys.readouterr().out

    def test_guard_exhausted_skips(self, tmp_path, monkeypatch, capsys):
        # singleton-only store: the probe passes but the degeneracy guard
        # drops everything — the maint chain must not die
        db = tmp_path / "hcp_singleton.db"
        _build_db(db, edges=[("sector", "Lonely", ["Alpha"])])
        _redirect(monkeypatch, db)
        assert hcp._cli([]) == 0
        assert "degeneracy guard" in capsys.readouterr().out

    def test_dry_run_reports_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "hcp_dry.db"
        _build_db(db)
        _redirect(monkeypatch, db)
        assert hcp._cli(["--n-iter", "50"]) == 0
        out = capsys.readouterr().out
        assert "fit: 4 nodes" in out
        assert "top-10 coreness:" in out
        assert "DRY-RUN" in out
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM graph_analytics").fetchone()[0] == 0
        conn.close()

    def test_apply_writes_idempotent_no_restamp(self, tmp_path, monkeypatch):
        db = tmp_path / "hcp_apply.db"
        _build_db(db)
        _redirect(monkeypatch, db)

        assert hcp._cli(["--apply"]) == 0  # lane defaults: seed 42, n_iter 1000
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT entity_name, value FROM graph_analytics "
            "WHERE metric = 'core_periphery' ORDER BY entity_name"
        ).fetchall()
        # sentinel stamp: a re-run must converge value WITHOUT touching it
        conn.execute(
            "UPDATE graph_analytics SET computed_at = '2000-01-01 00:00:00' "
            "WHERE metric = 'core_periphery'"
        )
        conn.commit()
        conn.close()

        assert sorted(name for name, _ in rows) == sorted(CO)  # every company in the store
        payloads = [json.loads(value) for _, value in rows]
        assert all(0.0 <= p["value"] <= 1.0 for p in payloads)
        assert max(p["value"] for p in payloads) == pytest.approx(1.0)
        assert {p["seed"] for p in payloads} == {42}
        assert {p["n_iter"] for p in payloads} == {1000}

        assert hcp._cli(["--apply"]) == 0  # idempotent re-run
        conn = sqlite3.connect(db)
        rows2 = conn.execute(
            "SELECT entity_name, value FROM graph_analytics "
            "WHERE metric = 'core_periphery' ORDER BY entity_name"
        ).fetchall()
        stamps = conn.execute(
            "SELECT DISTINCT computed_at FROM graph_analytics WHERE metric = 'core_periphery'"
        ).fetchall()
        conn.close()
        assert rows2 == rows  # seeded fit: values identical
        assert stamps == [("2000-01-01 00:00:00",)]  # upsert never restamps

    def test_cli_flags_reach_the_payload(self, tmp_path, monkeypatch):
        db = tmp_path / "hcp_flags.db"
        _build_db(db)
        _redirect(monkeypatch, db)
        assert hcp._cli(["--apply", "--seed", "7", "--n-iter", "25", "--greedy-start"]) == 0
        conn = sqlite3.connect(db)
        payloads = [
            json.loads(value)
            for (value,) in conn.execute(
                "SELECT value FROM graph_analytics WHERE metric = 'core_periphery'"
            )
        ]
        conn.close()
        assert len(payloads) == 4
        assert {p["seed"] for p in payloads} == {7}
        assert {p["n_iter"] for p in payloads} == {25}
