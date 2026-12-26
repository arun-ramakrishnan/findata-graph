"""Tests for the /api/graph/* Flask endpoints — split from the original
test_api_graph.py for navigability.

Unit tests (SQLite-only, run in `make qa`) for the /api/graph/* Flask endpoints: /stats, _resolve_entity_or_404 + 404 split, ETag/cache headers, /shortest param validation, _normalise_as_of, /refresh, and the graph-connection lazy-init / thread-safety guards.

Shared schema + seed + unit_client fixture live in tests/conftest.py.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import OrderedDict

import pytest

import app as A  # noqa: F401 — monkeypatched by unit_client
from tests.conftest import (  # noqa: E402
    _UNIT_ALL_EDGES,
)
from tests.conftest import seeded_graph_sqlite_db as _seeded_sqlite_db


# ----- /api/graph/stats (SQLite-only, runs in QA) ------------------------- #


class TestGraphStats:
    def test_stats_response_shape(self, unit_client):
        r = unit_client.get("/api/graph/stats")
        assert r.status_code == 200
        data = r.get_json()
        # Top-level keys present.
        assert set(data) == {
            "entities",
            "edges",
            "hygiene",
            "sectors",
            "staleness",
            "structure",
            "structure_exact",
        }
        # entities sub-shape: 4 companies + 2 sectors (Banking, Technology).
        assert data["entities"]["total"] == 6
        assert data["entities"]["by_type"]["company"] == 4
        assert data["entities"]["by_type"]["sector"] == 2
        # edges sub-shape: total + by_type mapping.
        # 2026-10-19: sector membership has no graph_edges rows any more —
        # the endpoint projects the pair back out of the incidence store, so
        # the reader-facing total is stored dyads + projected membership.
        assert data["edges"]["total"] == len(_UNIT_ALL_EDGES)
        # 4 part_of (HDFC, ICICI, Infosys, No Ticker Co → their sectors),
        # 4 has_company (the symmetric other direction).
        assert data["edges"]["by_type"]["part_of"] == 4
        assert data["edges"]["by_type"]["has_company"] == 4
        assert data["edges"]["by_type"]["competes_with"] == 1
        assert data["edges"]["by_type"]["subsidiary_of"] == 1
        # hygiene counters — the seeded DB has 1 company with no ticker and
        # zero orphans / self-loops / orphan edges.
        assert data["hygiene"]["no_ticker"] == 1
        assert data["hygiene"]["orphan_companies"] == 0
        assert data["hygiene"]["self_loops"] == 0
        assert data["hygiene"]["orphan_edges"] == 0
        assert data["hygiene"]["conflicting_market_cap"] == 0

    def test_stats_staleness_fresh_when_no_analytics(self, unit_client):
        """F8: no graph_analytics rows → most_recent_analytics is NULL → not
        stale (nothing to compare against; mirrors stats.py:148 guard)."""
        data = unit_client.get("/api/graph/stats").get_json()
        assert data["staleness"]["stale"] is False
        assert data["staleness"]["most_recent_analytics_compute"] is None

    def test_stats_staleness_fresh_when_analytics_at_or_after_entities(self, tmp_path):
        """F8: analytics computed after the last entity update → not stale."""
        with _seeded_sqlite_db(tmp_path) as client:
            # Stamp one entity's last_updated to yesterday and analytics to now.
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute("UPDATE entities SET last_updated = '2026-01-01' WHERE name = 'HDFC Bank'")
            conn.execute(
                "INSERT INTO graph_analytics(entity_name, metric, value, computed_at) "
                "VALUES ('HDFC Bank', 'pagerank', '0.5', '2026-06-01 12:00:00')"
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/stats").get_json()
        assert data["staleness"]["stale"] is False
        assert data["staleness"]["most_recent_entity_update"] == "2026-01-01"
        assert data["staleness"]["most_recent_analytics_compute"] == "2026-06-01 12:00:00"

    def test_stats_staleness_flagged_when_entity_newer_than_analytics(self, tmp_path):
        """F8: an entity updated after the last analytics compute → stale=True.

        This is the signal operators need to run `make recompute-graph`."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            # Analytics computed June 1; entity updated June 2 (later day).
            conn.execute("UPDATE entities SET last_updated = '2026-06-02' WHERE name = 'HDFC Bank'")
            conn.execute(
                "INSERT INTO graph_analytics(entity_name, metric, value, computed_at) "
                "VALUES ('HDFC Bank', 'pagerank', '0.5', '2026-06-01 12:00:00')"
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/stats").get_json()
        assert data["staleness"]["stale"] is True
        assert data["staleness"]["most_recent_entity_update"] == "2026-06-02"
        assert data["staleness"]["most_recent_analytics_compute"] == "2026-06-01 12:00:00"

    @pytest.mark.onager  # structure block needs the onager LOAD (2.0 park, #427)
    def test_stats_structure_block_values(self, unit_client):
        """Phase 2: Onager structural metrics over the seeded graph.

        6 nodes (4 companies + 2 sectors), 6 unique undirected edges
        (has_company Banking->HDFC dedups against HDFC->Banking part_of).
        Connected: diameter 4 (HDFC Bank <-> No Ticker Co via ICICI/Infosys/
        Technology), radius 2 (Infosys is everyone's nearest hub), APL
        31/15. One triangle (HDFC Bank-ICICI Bank-Banking); transitivity
        3/7; mean local clustering 7/18."""
        data = unit_client.get("/api/graph/stats").get_json()
        m = data["structure"]
        assert m is not None
        assert m["density"] == pytest.approx(0.4)
        assert m["diameter"] == 4
        assert m["radius"] == 2
        assert m["avg_path_length"] == pytest.approx(31.0 / 15.0)
        assert m["triangles"] == 1
        assert m["transitivity"] == pytest.approx(3.0 / 7.0)
        assert m["avg_clustering"] == pytest.approx(7.0 / 18.0)
        assort = m["assortativity"]
        assert assort is not None and -1.0 <= assort <= 1.0

    def test_stats_structure_none_when_graph_layer_fails(self, unit_client, monkeypatch):
        """Degrade gracefully: a broken graph layer yields structure=null
        while the SQLite-side payload stays intact (200 + full shape)."""

        def _boom():
            raise RuntimeError("graph layer down")

        monkeypatch.setattr(A, "get_graph_connection", _boom)
        r = unit_client.get("/api/graph/stats")
        assert r.status_code == 200
        data = r.get_json()
        assert data["structure"] is None
        assert data["entities"]["total"] == 6

    def test_stats_structure_served_from_stamp_without_kernel(self, unit_client, monkeypatch):
        """I4 fast lane: when v_graph_structure answers, the structure block
        comes from the stamp and the Onager kernel is never called."""
        from helpers.graph import algorithms as alg

        class _StampCon:
            def execute(self, sql, *_a, **_k):
                assert "v_graph_structure" in sql
                return self

            def fetchall(self):
                return [(m, float(i)) for i, m in enumerate(A._STATS_STRUCTURE_KEYS)]

        def _boom(*_a, **_k):
            raise AssertionError("graph_metrics must not run when the stamp answers")

        monkeypatch.setattr(A, "get_graph_connection", lambda: _StampCon())
        monkeypatch.setattr(alg, "graph_metrics", _boom)
        data = unit_client.get("/api/graph/stats").get_json()
        assert data["structure"] == {m: float(i) for i, m in enumerate(A._STATS_STRUCTURE_KEYS)}
        assert data["structure_exact"] == {
            m: float(i) for i, m in enumerate(A._STATS_STRUCTURE_KEYS)
        }

    def test_stats_sectors_distribution(self, unit_client):
        r = unit_client.get("/api/graph/stats")
        data = r.get_json()
        # Two company-bearing sectors: Banking (2) and Technology (2).
        assert data["sectors"]["count"] == 2
        sizes = {s["sector"]: s["n"] for s in data["sectors"]["top"]}
        assert sizes["Banking"] == 2
        assert sizes["Technology"] == 2
        # min/max/mean over [2, 2] is all 2.
        assert data["sectors"]["size_distribution"]["min"] == 2
        assert data["sectors"]["size_distribution"]["max"] == 2
        assert data["sectors"]["size_distribution"]["mean"] == 2.0


class TestGraphStatsConflictingMarketCap:
    """C6: the graph-health CTE must surface conflicting_market_cap — companies
    with >1 distinct market_cap tag. This is the runtime tripwire for the
    latent A1/A2 divergence (SQLite vs DuckDB market_cap derivation)."""

    def test_zero_conflicts_in_clean_seeded_db(self, unit_client):
        data = unit_client.get("/api/graph/stats").get_json()
        assert data["hygiene"]["conflicting_market_cap"] == 0

    def test_detects_conflict_when_company_has_two_cap_tags(self, tmp_path):
        """Inject a second market_cap tag on a company and verify the counter
        catches it."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            # HDFC Bank already has market_cap/large_cap; add mid_cap conflict.
            conn.execute(
                "INSERT INTO entity_tags (entity_name, tag) "
                "VALUES ('HDFC Bank', 'market_cap/mid_cap')"
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/stats").get_json()
        assert data["hygiene"]["conflicting_market_cap"] == 1

    def test_multiple_conflicting_companies_count_separately(self, tmp_path):
        """Two companies with conflicting caps should both be counted."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            # HDFC Bank already has large_cap; add mid_cap.
            conn.execute(
                "INSERT INTO entity_tags (entity_name, tag) "
                "VALUES ('HDFC Bank', 'market_cap/mid_cap')"
            )
            # Infosys already has large_cap; add small_cap.
            conn.execute(
                "INSERT INTO entity_tags (entity_name, tag) "
                "VALUES ('Infosys', 'market_cap/small_cap')"
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/stats").get_json()
        assert data["hygiene"]["conflicting_market_cap"] == 2


# ----- C-series analytical endpoints (SQLite-only) ------------------------- #


class TestCoMentions:
    """C1: /api/graph/co-mentions"""

    def test_response_shape_empty(self, unit_client):
        """Seeded DB has no co_mentioned_in edges → empty ranked list."""
        r = unit_client.get("/api/graph/co-mentions")
        assert r.status_code == 200
        data = r.get_json()
        assert set(data) == {"ranked"}
        assert data["ranked"] == []

    def test_returns_ranked_with_counts(self, tmp_path):
        """Inject co_mentioned_in edges and verify ranking.

        A′ materialisation resolves BOTH e_comention endpoints against
        v_company (registry kind company,company — production co-mentions
        are company↔company pairs), so the fixture seeds company pairs.
        Ranked counts each entity's a_name AND b_name participations, so
        the reverse-orientation row lifts ICICI to 2.
        """
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            # S5 (co_mentioned_in retirement): the dyads are gone — seed the
            # canonical edition family instead. e_comention is ONE row per
            # pair, so participation = distinct partners. The conftest seed's
            # Edition Alpha already pairs HDFC↔ICICI↔Infosys; U2 adds
            # HDFC↔Peer Co → HDFC 3 > ICICI 2 = Infosys 2 > Peer 1.
            conn.execute(
                "INSERT INTO entities (name, entity_type, file_path) "
                "VALUES ('Peer Co', 'company', 'findata/Companies/X/Peer.md')"
            )
            conn.executemany(
                "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?,?,?,?)",
                [(901, "edition", "Edition U1", "seed"), (902, "edition", "Edition U2", "seed")],
            )
            conn.executemany(
                "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
                [
                    (901, "HDFC Bank"),
                    (901, "ICICI Bank"),
                    (901, "Infosys"),
                    (902, "HDFC Bank"),
                    (902, "Peer Co"),
                ],
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/co-mentions").get_json()
        assert len(data["ranked"]) == 4
        assert data["ranked"][0] == {"entity": "HDFC Bank", "co_mentions": 3}
        assert data["ranked"][1] == {"entity": "ICICI Bank", "co_mentions": 2}
        assert data["ranked"][2] == {"entity": "Infosys", "co_mentions": 2}

    def test_top_param_limits_results(self, tmp_path):
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            # A′ endpoint resolution: both sides must be company entities
            # (e_comention resolves against v_company). Ring pairs keep
            # every Co at 2 participations → 10 ranked rows.
            conn.executemany(
                "INSERT INTO entities (name, entity_type, file_path) VALUES (?,?,?)",
                [(f"Co{i}", "company", f"findata/Companies/X/Co{i}.md") for i in range(10)],
            )
            # S5: ring via the edition family — one edition per ring edge,
            # every Co at 2 distinct partners → 10 ranked rows.
            conn.executemany(
                "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?,?,?,?)",
                [(1000 + i, "edition", f"Ring Edition {i}", "seed") for i in range(10)],
            )
            conn.executemany(
                "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
                [(1000 + i, f"Co{i}") for i in range(10)]
                + [(1000 + i, f"Co{(i + 1) % 10}") for i in range(10)],
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/co-mentions?top=3").get_json()
        assert len(data["ranked"]) == 3

    def test_bad_top_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/co-mentions?top=abc")
        assert r.status_code == 400


class TestCrossSectorBridges:
    """C3: /api/graph/bridges"""

    def test_response_shape_empty(self, unit_client):
        """Seeded DB has no jv_with/acquired edges → empty bridges list."""
        r = unit_client.get("/api/graph/bridges")
        assert r.status_code == 200
        data = r.get_json()
        assert set(data) == {"bridges"}
        assert data["bridges"] == []

    def test_detects_cross_sector_bridge(self, tmp_path):
        """Inject acquired edge between companies in different sectors."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
                ("HDFC Bank", "Infosys", "acquired", "seed"),
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/bridges").get_json()
        assert len(data["bridges"]) == 1
        bridge = data["bridges"][0]
        assert bridge["edge_type"] == "acquired"
        assert bridge["sector_a"] == "Banking"
        assert bridge["sector_b"] == "Technology"
        assert bridge["count"] == 1

    def test_same_sector_not_a_bridge(self, tmp_path):
        """Edge within the same sector should not appear."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
                ("HDFC Bank", "ICICI Bank", "acquired", "seed"),
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/bridges").get_json()
        assert data["bridges"] == []


class TestEdgesByYear:
    """C4: /api/graph/edges-by-year"""

    def test_response_shape_empty(self, unit_client):
        """Seeded DB has no dated edges → empty timeline."""
        r = unit_client.get("/api/graph/edges-by-year")
        assert r.status_code == 200
        data = r.get_json()
        assert set(data) == {"timeline"}
        assert data["timeline"] == []

    def test_returns_chronological_timeline(self, tmp_path):
        """Inject dated edges and verify year/edge_type/count rows."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            conn.executemany(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref, valid_from) "
                "VALUES (?,?,?,?,?)",
                [
                    ("HDFC Bank", "ICICI Bank", "acquired", "seed", "2023-06-01"),
                    ("HDFC Bank", "Infosys", "jv_with", "seed", "2024-01-15"),
                    ("ICICI Bank", "Infosys", "acquired", "seed", "2023-11-30"),
                ],
            )
            conn.commit()
            conn.close()
            data = client.get("/api/graph/edges-by-year").get_json()
        assert len(data["timeline"]) == 2
        assert data["timeline"][0] == {
            "year": "2023",
            "edge_type": "acquired",
            "count": 2,
        }
        assert data["timeline"][1] == {
            "year": "2024",
            "edge_type": "jv_with",
            "count": 1,
        }

    def test_undated_edges_excluded(self, tmp_path):
        """Edges with NULL valid_from should not appear in the timeline."""
        with _seeded_sqlite_db(tmp_path) as client:
            db_path = tmp_path / "unit_graph.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref, valid_from) "
                "VALUES (?,?,?,?,?)",
                ("HDFC Bank", "ICICI Bank", "acquired", "seed", "2025-01-01"),
            )
            # part_of edges have NULL valid_from (already in seed) — should be excluded
            conn.commit()
            conn.close()
            data = client.get("/api/graph/edges-by-year").get_json()
        assert len(data["timeline"]) == 1
        assert data["timeline"][0]["year"] == "2025"


# ----- _resolve_entity_or_404 + JSON 404 split (runs in QA) --------------- #


class TestResolveAnd404:
    def test_peers_unknown_company_returns_json_404(self, unit_client):
        # The resolver 404s before any DuckDB call — exercises both the
        # resolver and the JSON 404 errorhandler under /api/.
        r = unit_client.get("/api/graph/peers/Nonexistent")
        assert r.status_code == 404
        assert r.is_json
        assert "Nonexistent" in r.get_json()["error"]

    def test_peers_case_insensitive_resolver(self, unit_client, monkeypatch):
        # The resolver returns the canonical name regardless of URL casing.
        # We don't actually invoke DuckDB here (no graph_con wired); we just
        # check the canonical-name plumbing by stubbing peers().
        import helpers.graph.query as q

        seen = {}

        def fake_peers(con, company):
            seen["company"] = company
            return []

        # Patch where the route imports it from (inside the function body the
        # import is `from helpers.graph.query import peers`, so patching the
        # source module is sufficient).
        monkeypatch.setattr(q, "peers", fake_peers)
        # Also wire get_graph_connection to a dummy so no real DuckDB is hit.
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/peers/hdfc%20bank")
        assert r.status_code == 200
        assert r.get_json()["company"] == "HDFC Bank"
        assert seen["company"] == "HDFC Bank"

    def test_non_api_404_returns_html(self, unit_client):
        # Outside /api/, the new errorhandler must keep returning HTML so the
        # browser's address-bar navigation doesn't suddenly serve JSON. Pick
        # a path that doesn't match any registered route (note: /entity/<path>
        # is registered and always 200s, so it won't trigger a 404).
        r = unit_client.get("/this-route-does-not-exist-anywhere")
        assert r.status_code == 404
        assert not r.is_json
        assert b"<html" in r.data.lower()

    def test_api_404_returns_json(self, unit_client):
        # A path under /api/ that doesn't match any route → JSON 404.
        r = unit_client.get("/api/nonexistent")
        assert r.status_code == 404
        assert r.is_json
        assert "error" in r.get_json()


# ----- /api/graph/semantic/<name> (VSS, deferred N5 item) ------------------ #


class TestGraphSemantic:
    """GET /api/graph/semantic/<name> — vector-similarity neighbours.

    The route resolves the entity case-insensitively (404 if unknown), then
    delegates to ``helpers.graph.query.semantic_neighbors``. DuckDB is stubbed
    so the tests run under `make qa` (no live embeddings required)."""

    def test_semantic_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}

        def fake_semantic(con, company, k=10, metric="cosine", cross_sector=False):
            seen.update(company=company, k=k, metric=metric, cross_sector=cross_sector)
            return [("Infosys", "Technology", 0.9), ("TCS", "Technology", 0.85)]

        monkeypatch.setattr(q, "semantic_neighbors", fake_semantic)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/semantic/hdfc%20bank?k=2&metric=cosine")
        assert r.status_code == 200
        data = r.get_json()
        assert data["company"] == "HDFC Bank"  # canonical name
        assert data["k"] == 2
        assert data["metric"] == "cosine"
        assert data["cross_sector"] is False
        assert data["neighbors"] == [
            {"name": "Infosys", "sector": "Technology", "similarity": 0.9},
            {"name": "TCS", "sector": "Technology", "similarity": 0.85},
        ]
        assert seen["company"] == "HDFC Bank"
        assert seen["k"] == 2

    def test_semantic_cross_sector_flag(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}
        monkeypatch.setattr(
            q,
            "semantic_neighbors",
            lambda con, company, k=10, metric="cosine", cross_sector=False: (
                seen.update(cross_sector=cross_sector),
                [],
            )[1],
        )
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        unit_client.get("/api/graph/semantic/HDFC%20Bank?cross_sector=true")
        assert seen["cross_sector"] is True

    def test_semantic_unknown_company_404(self, unit_client):
        r = unit_client.get("/api/graph/semantic/Nonexistent")
        assert r.status_code == 404
        assert r.is_json
        assert "Nonexistent" in r.get_json()["error"]

    def test_semantic_bad_k_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/semantic/HDFC%20Bank?k=abc")
        assert r.status_code == 400

    def test_semantic_negative_k_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/semantic/HDFC%20Bank?k=-1")
        assert r.status_code == 400

    def test_semantic_bad_metric_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/semantic/HDFC%20Bank?metric=bogus")
        assert r.status_code == 400

    def test_semantic_empty_neighbors_not_error(self, unit_client, monkeypatch):
        """No embeddings / no neighbours → 200 with an empty list (mirrors the
        CLI's no-results behaviour), not a 500."""
        import helpers.graph.query as q

        monkeypatch.setattr(q, "semantic_neighbors", lambda *a, **k: [])
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/semantic/HDFC%20Bank")
        assert r.status_code == 200
        assert r.get_json()["neighbors"] == []


class TestGraphSimilarNotes:
    """GET /api/graph/similar/<path:note_path> — sql_capability_unlocks A4.

    Read-only GET over helpers.graph.query.similar_notes (v_note_embeddings
    KNN). 404 for an unknown/unembedded note; a findata-relative path gets
    the findata/ prefix added; k/doc_type validated."""

    def test_similar_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}

        def fake_similar(con, file_path, k=10, doc_type=None):
            seen.update(file_path=file_path, k=k, doc_type=doc_type)
            return [("findata/Companies/Banking/ICICI_Bank.md", "ICICI Bank", 0.93)]

        monkeypatch.setattr(q, "similar_notes", fake_similar)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get(
            "/api/graph/similar/Companies/Banking/Hdfc_Bank.md?k=1&doc_type=company"
        )
        assert r.status_code == 200
        data = r.get_json()
        # findata/ prefix added when the caller passes a vault-relative path.
        assert data["note"] == "findata/Companies/Banking/Hdfc_Bank.md"
        assert data["k"] == 1
        assert data["doc_type"] == "company"
        assert data["neighbors"] == [
            {
                "file_path": "findata/Companies/Banking/ICICI_Bank.md",
                "title": "ICICI Bank",
                "similarity": 0.93,
            }
        ]
        assert seen["file_path"] == "findata/Companies/Banking/Hdfc_Bank.md"
        assert seen["k"] == 1

    def test_similar_prefixed_path_unchanged(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}
        monkeypatch.setattr(
            q,
            "similar_notes",
            lambda con, fp, k=10, doc_type=None: (seen.update(file_path=fp), [])[1],
        )
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/similar/findata/Sectors/Banking.md")
        assert r.status_code == 200
        assert seen["file_path"] == "findata/Sectors/Banking.md"

    def test_similar_unknown_note_404(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        monkeypatch.setattr(q, "similar_notes", lambda *a, **k: None)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/similar/Companies/Nope.md")
        assert r.status_code == 404
        assert "no embedded note" in r.get_json()["error"]

    def test_similar_bad_k_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/similar/Companies/X.md?k=abc")
        assert r.status_code == 400

    def test_similar_negative_k_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/similar/Companies/X.md?k=-1")
        assert r.status_code == 400


class TestGraphEditionCompanies:
    """GET /api/graph/edition_companies — sql_capability_unlocks A4.

    Read-only GET over helpers.graph.query.edition_companies (edge-free
    reverse of cited_in). 400 without ?edition=, 404 unresolvable."""

    def test_edition_companies_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}

        def fake_edition(con, edition, k=10):
            seen.update(edition=edition, k=k)
            return [
                (
                    "findata/Companies/Defense/Bharat_Electronics.md",
                    "Bharat_Electronics",
                    0.84,
                )
            ]

        monkeypatch.setattr(q, "edition_companies", fake_edition)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/edition_companies?edition=BEL_HUL_Tata_Capital&k=5")
        assert r.status_code == 200
        data = r.get_json()
        assert data["edition"] == "BEL_HUL_Tata_Capital"
        assert data["k"] == 5
        assert data["companies"] == [
            {
                "file_path": "findata/Companies/Defense/Bharat_Electronics.md",
                "title": "Bharat_Electronics",
                "similarity": 0.84,
            }
        ]
        assert seen["k"] == 5

    def test_edition_required_400(self, unit_client):
        r = unit_client.get("/api/graph/edition_companies")
        assert r.status_code == 400
        assert "edition" in r.get_json()["error"]

    def test_edition_unresolvable_404(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        monkeypatch.setattr(q, "edition_companies", lambda *a, **k: None)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/edition_companies?edition=Nope")
        assert r.status_code == 404

    def test_edition_bad_k_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/edition_companies?edition=X&k=abc")
        assert r.status_code == 400


# ----- /api/graph/* cache headers (C4, SQLite-only) ----------------------- #


class TestGraphCacheHeaders:
    """C4: GET /api/graph/* responses carry an ETag (from _build_meta.built_at)
    and Cache-Control: no-cache, with a 304 short-circuit on If-None-Match.

    Pure unit tests — monkeypatch _graph_build_etag so they don't need the
    live DuckDB cache, and use /api/graph/stats (SQLite-only) so they run
    under `make qa`.
    """

    def test_graph_response_has_etag_and_cache_control(self, unit_client, monkeypatch):
        """A GET /api/graph/* 200 carries both Cache-Control: no-cache and an
        ETag derived from the cache build time."""
        monkeypatch.setattr(A, "_graph_build_etag", lambda: 'W/"graph-2026-07-22"')
        r = unit_client.get("/api/graph/stats")
        assert r.status_code == 200
        assert r.headers["Cache-Control"] == "no-cache"
        assert r.headers["ETag"] == 'W/"graph-2026-07-22"'

    def test_graph_304_on_if_none_match(self, unit_client, monkeypatch):
        """When the client sends If-None-Match equal to the current ETag, the
        server returns 304 with an empty body (per RFC 7232 §4.1)."""
        etag = 'W/"graph-2026-07-22"'
        monkeypatch.setattr(A, "_graph_build_etag", lambda: etag)
        r = unit_client.get("/api/graph/stats", headers={"If-None-Match": etag})
        assert r.status_code == 304
        assert len(r.get_data()) == 0
        # The 304 still echoes the ETag + Cache-Control for the client.
        assert r.headers["ETag"] == etag
        assert r.headers["Cache-Control"] == "no-cache"

    def test_etag_invalidated_on_refresh(self, unit_client, monkeypatch):
        """POST /api/graph/refresh clears the cached ETag so the next response
        derives a fresh one from the rebuilt cache's built_at. Without this, a
        refresh would keep serving the old ETag and clients could get stale
        304s against pre-refresh data."""
        # Simulate the build time advancing across a refresh: the first call
        # returns the old build date, and after _reset_graph_connection() runs
        # (as /api/graph/refresh does), the next call returns the new date.
        state = {"built": "2026-07-22"}
        monkeypatch.setattr(A, "_graph_etag", None)

        def fake_etag():
            # Reads the live global; _reset_graph_connection clears it.
            global_seen = getattr(A, "_graph_etag", None)
            if global_seen is None:
                # Re-derive (simulating the fresh built_at read).
                A._graph_etag = f'W/"graph-{state["built"]}"'
            return A._graph_etag

        monkeypatch.setattr(A, "_graph_build_etag", fake_etag)

        # First response: old build.
        r1 = unit_client.get("/api/graph/stats")
        etag1 = r1.headers["ETag"]
        assert "2026-07-22" in etag1

        # refresh: bumps built_at + clears the cached ETag. We don't have a
        # live DuckDB to rebuild, so drive _reset_graph_connection directly
        # (it's what /api/graph/refresh calls after rebuild succeeds) and bump
        # the simulated build time.
        A._reset_graph_connection()
        state["built"] = "2026-08-01"

        r2 = unit_client.get("/api/graph/stats")
        etag2 = r2.headers["ETag"]
        assert etag2 != etag1, "ETag must change after refresh invalidation"
        assert "2026-08-01" in etag2

    def test_non_graph_route_not_cached(self, unit_client, monkeypatch):
        """The ETag hook is scoped to /api/graph/* — non-graph routes must not
        get an ETag or Cache-Control header."""
        monkeypatch.setattr(A, "_graph_build_etag", lambda: 'W/"graph-2026-07-22"')
        r = unit_client.get("/api/stats")
        assert r.status_code == 200
        assert "ETag" not in r.headers
        assert "Cache-Control" not in r.headers

    def test_graph_route_skips_etag_when_unavailable(self, unit_client, monkeypatch):
        """If _graph_build_etag returns None (cold cache / DuckDB unavailable),
        the hook still sets Cache-Control but omits the ETag — caching never
        breaks the request."""
        monkeypatch.setattr(A, "_graph_build_etag", lambda: None)
        r = unit_client.get("/api/graph/stats")
        assert r.status_code == 200
        assert r.headers["Cache-Control"] == "no-cache"
        assert "ETag" not in r.headers


# ----- /api/graph/shortest param validation (SQLite-only) ----------------- #


class TestShortestParamValidation:
    def test_missing_a_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/shortest?b=HDFC%20Bank")
        assert r.status_code == 400
        assert "'a' and 'b'" in r.get_json()["error"]

    def test_missing_b_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/shortest?a=HDFC%20Bank")
        assert r.status_code == 400
        assert "'a' and 'b'" in r.get_json()["error"]

    def test_unknown_entity_returns_404(self, unit_client):
        r = unit_client.get("/api/graph/shortest?a=HDFC%20Bank&b=Nonexistent")
        assert r.status_code == 404
        assert "Nonexistent" in r.get_json()["error"]

    def test_bad_max_hops_returns_400(self, unit_client, monkeypatch):
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())
        r = unit_client.get("/api/graph/shortest?a=HDFC%20Bank&b=ICICI%20Bank&max_hops=banana")
        assert r.status_code == 400
        assert "max_hops" in r.get_json()["error"]

    def test_out_of_range_max_hops_returns_400(self, unit_client, monkeypatch):
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())
        r = unit_client.get("/api/graph/shortest?a=HDFC%20Bank&b=ICICI%20Bank&max_hops=99")
        assert r.status_code == 400

    def test_max_hops_boundary_eight_ok_nine_400(self, unit_client, monkeypatch):
        """sql_capability_unlocks B3: the cap is the graph diameter (8).
        9 is rejected with the diameter rationale in the message; 8 passes
        validation (any later failure is a connection concern, not the
        max_hops 400 — the monkeypatched connection makes it 500)."""
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())
        r = unit_client.get("/api/graph/shortest?a=HDFC%20Bank&b=ICICI%20Bank&max_hops=9")
        assert r.status_code == 400
        assert "between 1 and 8" in r.get_json()["error"]
        r8 = unit_client.get("/api/graph/shortest?a=HDFC%20Bank&b=ICICI%20Bank&max_hops=8")
        assert r8.status_code != 400


# ----- _normalise_as_of + as_of validation (pure unit, runs in QA) -------- #


class TestAsOfNormaliser:
    def test_year_only(self):
        from helpers.graph.query import _normalise_as_of

        assert _normalise_as_of("2023") == "2023-01-01"

    def test_year_month(self):
        from helpers.graph.query import _normalise_as_of

        assert _normalise_as_of("2023-06") == "2023-06-01"

    def test_full_date(self):
        from helpers.graph.query import _normalise_as_of

        assert _normalise_as_of("2023-06-15") == "2023-06-15"

    def test_none_and_empty(self):
        from helpers.graph.query import _normalise_as_of

        assert _normalise_as_of(None) is None
        assert _normalise_as_of("") is None
        assert _normalise_as_of("   ") is None

    def test_bad_shape_raises(self):
        from helpers.graph.query import _normalise_as_of

        for bad in ["banana", "202", "20230", "2023-6", "2023-06-1", "abcd-06-15"]:
            with pytest.raises(ValueError):
                _normalise_as_of(bad)

    def test_predicate_empty_when_no_as_of(self):
        from helpers.graph.query import _as_of_predicate

        assert _as_of_predicate(None) == ""
        assert _as_of_predicate("") == ""

    def test_predicate_contains_iso(self):
        from helpers.graph.query import _as_of_predicate

        pred = _as_of_predicate("2023")
        assert "2023-01-01" in pred
        assert "valid_from IS NULL" in pred
        assert "valid_to IS NULL" in pred

    def test_route_rejects_bad_as_of_with_json_400(self, unit_client):
        # Pins both the validation AND the JSON-vs-HTML 400 split.
        r = unit_client.get("/api/graph/neighbors/HDFC%20Bank?as_of=banana")
        assert r.status_code == 400
        assert r.is_json
        assert "as_of must be" in r.get_json()["error"]


# ----- /api/graph/refresh ------------------------------------------------- #


class TestGraphRefresh:
    def test_refresh_resets_cached_connection(self, unit_client, monkeypatch):
        # Seed the cache with a sentinel, call refresh, then verify the next
        # get_graph_connection call no longer returns the sentinel. The sentinel
        # is a bare object() with no .close() — _reset_graph_connection guards
        # the close with getattr(_, "close", None), which is exactly why this
        # unit test doesn't need a fake-connection stub.
        sentinel = object()
        monkeypatch.setattr(A, "_graph_con", sentinel, raising=False)
        # Sanity: cache is populated.
        assert A.get_graph_connection() is sentinel

        r = unit_client.post("/api/graph/refresh")
        assert r.status_code == 200
        assert r.get_json()["status"] == "ok"

        # After refresh, the cache is cleared. The next get_graph_connection
        # would try to actually open DuckDB; we don't want that in a unit test,
        # so we just verify the cached sentinel was discarded.
        assert A._graph_con is None
        assert A._graph_con_error is None

    def test_refresh_closes_real_connection(self, unit_client, monkeypatch):
        """A1: refresh must call .close() on the cached DuckDB connection
        before nulling it, so the file lock is released for the rebuild
        (DuckDB single-writer contract, doc/design/graph_design.md §8)."""
        closed = {"n": 0}

        class FakeCon:
            def close(self):
                closed["n"] += 1

        monkeypatch.setattr(A, "_graph_con", FakeCon(), raising=False)
        r = unit_client.post("/api/graph/refresh")
        assert r.status_code == 200
        assert closed["n"] == 1, "cached connection must be closed on refresh"

    def test_refresh_returns_500_on_rebuild_failure(self, unit_client, monkeypatch):
        """A2: rebuild failure must surface as HTTP 500 with the error in the
        body, not a false 200 + status:ok. The connection is still reset."""
        import helpers.graph.query as q

        def boom(*a, **kw):
            raise RuntimeError("rebuild blew up")

        monkeypatch.setattr(q, "rebuild", boom)
        r = unit_client.post("/api/graph/refresh")
        assert r.status_code == 500
        body = r.get_json()
        assert body["status"] == "error"
        assert "rebuild blew up" in body["message"]
        # Connection was reset before the rebuild attempt.
        assert A._graph_con is None


# ----- lazy-init guard ---------------------------------------------------- #


class TestGraphConnectionGuard:
    def test_failure_cached_within_ttl(self, unit_client, monkeypatch):
        """If connect() raises, the exception is cached and re-raised on
        subsequent calls WITHOUT re-invoking connect() — but only while the
        cache is within _GRAPH_ERROR_TTL. Pins the fast-fail-during-burst
        half of A3; test_cached_error_expires_after_ttl pins the other."""
        import helpers.graph.query as q

        calls = {"n": 0}

        def boom(*a, **kw):
            calls["n"] += 1
            raise RuntimeError("synthetic connect failure")

        monkeypatch.setattr(q, "connect", boom)
        # Reset the cache so our patched connect() gets called.
        monkeypatch.setattr(A, "_graph_con", None, raising=False)
        monkeypatch.setattr(A, "_graph_con_error", None, raising=False)
        monkeypatch.setattr(A, "_graph_error_at", None, raising=False)

        with pytest.raises(RuntimeError, match="synthetic"):
            A.get_graph_connection()
        with pytest.raises(RuntimeError, match="synthetic"):
            A.get_graph_connection()
        # Second call must NOT have re-invoked connect — cached error is fresh.
        assert calls["n"] == 1

    def test_cached_error_expires_after_ttl(self, unit_client, monkeypatch):
        """A3: once the cached error is older than _GRAPH_ERROR_TTL, the next
        call retries connect() instead of re-raising the stale error. This is
        what lets a transient blip (mid-copy file, momentary lock) auto-recover
        without an operator hitting /api/graph/refresh."""
        import helpers.graph.query as q

        calls = {"n": 0}

        def boom_then_ok(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient")
            return object()  # second call succeeds

        monkeypatch.setattr(q, "connect", boom_then_ok)
        monkeypatch.setattr(A, "_graph_con", None, raising=False)
        monkeypatch.setattr(A, "_graph_con_error", None, raising=False)
        monkeypatch.setattr(A, "_graph_error_at", None, raising=False)

        with pytest.raises(RuntimeError, match="transient"):
            A.get_graph_connection()  # caches the error
        assert calls["n"] == 1

        # Push the cached-error timestamp past TTL so get_graph_connection
        # treats it as stale and retries.
        stale = time.monotonic() - A._GRAPH_ERROR_TTL - 1
        monkeypatch.setattr(A, "_graph_error_at", stale, raising=False)

        con = A.get_graph_connection()  # retries, succeeds
        assert con is not None
        assert calls["n"] == 2


# ----- thread-safety (A4) ------------------------------------------------- #


class TestGraphConnectionThreadSafety:
    """A4: _graph_lock serializes init/reset of _graph_con so two Flask worker
    threads can't both call connect() or race a refresh's null against a
    query's read."""

    def test_concurrent_init_calls_connect_once(self, unit_client, monkeypatch):
        """Five threads racing lazy-init: connect() invoked exactly once and
        every thread sees the same connection object."""
        import helpers.graph.query as q

        calls = {"n": 0}

        def slow_connect(*a, **kw):
            calls["n"] += 1
            time.sleep(0.05)  # widen the race window
            return object()

        monkeypatch.setattr(q, "connect", slow_connect)
        monkeypatch.setattr(A, "_graph_con", None, raising=False)
        monkeypatch.setattr(A, "_graph_con_error", None, raising=False)
        monkeypatch.setattr(A, "_graph_error_at", None, raising=False)

        results: list = []
        errors: list = []

        def worker():
            try:
                results.append(A.get_graph_connection())
            except Exception as e:  # pragma: no cover - surfaced via assert
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"workers raised: {errors}"
        assert calls["n"] == 1, "connect() must be called exactly once under contention"
        assert all(r is results[0] for r in results), "all threads must share the single connection"


# ----- query.connect seam late binding ------------------------------------- #


class TestGraphQuerySeamLateBinding:
    """algorithms/suggest_relations must resolve helpers.graph.query.connect
    at CALL time. seeded_graph_sqlite_db (tests/conftest.py) patches
    q.connect hermetically while the /api routes run; a route that FIRST
    imports algorithms mid-fixture used to capture the patched mock via
    early `from ... import connect` binding — teardown restored q.connect
    but the stale reference raised FileNotFoundError out of graph_metrics()
    for every later consumer (the 2026-08-30 test_graph_stats interference).
    """

    def test_algorithms_duckdb_connect_follows_module_patch(self, monkeypatch):
        import helpers.graph.algorithms as alg
        import helpers.graph.query as q

        monkeypatch.setattr(q, "connect", lambda *a, **kw: "PATCHED-CONN")
        assert alg.duckdb_connect(read_only=True) == "PATCHED-CONN"

    def test_suggest_relations_reaches_connect_through_module(self):
        import helpers.graph.query as q
        import helpers.graph.suggest_relations as sr

        assert sr._graph_query is q


# ----- /api/graph/cloud (whole-graph force cloud) --------------------------- #


class TestGraphCloud:
    def test_cloud_response_shape(self, unit_client):
        r = unit_client.get("/api/graph/cloud")
        assert r.status_code == 200
        data = r.get_json()
        assert set(data) == {
            "nodes",
            "edges",
            "relationship_types",
            "total_nodes",
            "total_edges",
        }
        # Seed: 6 entities; stored dyads + the projected sector pair.
        assert data["total_edges"] == len(_UNIT_ALL_EDGES)
        # Every edge endpoint is present as a node; no duplicates.
        node_ids = [n["id"] for n in data["nodes"]]
        assert len(node_ids) == len(set(node_ids))
        assert set(node_ids) == {
            "HDFC Bank",
            "ICICI Bank",
            "Infosys",
            "No Ticker Co",
            "Banking",
            "Technology",
        }
        # Nodes carry entity_type for colouring.
        by_id = {n["id"]: n for n in data["nodes"]}
        assert by_id["HDFC Bank"]["entity_type"] == "company"
        assert by_id["Banking"]["entity_type"] == "sector"

    def test_cloud_edges_match_seed(self, unit_client):
        data = unit_client.get("/api/graph/cloud").get_json()
        edge_tuples = {(e["source"], e["target"], e["edge_type"]) for e in data["edges"]}
        assert edge_tuples == {(s, t, et) for s, t, et, _ in _UNIT_ALL_EDGES}

    def test_cloud_relationship_types_summary(self, unit_client):
        data = unit_client.get("/api/graph/cloud").get_json()
        types = {t["edge_type"]: t for t in data["relationship_types"]}
        # Ordered by count desc: part_of/has_company (4 each), then 1 each.
        assert data["relationship_types"][0]["edge_type"] in ("part_of", "has_company")
        assert types["part_of"]["count"] == 4
        assert types["part_of"]["symmetric"] is False
        assert types["part_of"]["semantics"]  # non-empty human description
        # Symmetric relationships flagged for arrow-less rendering.
        assert types["competes_with"]["symmetric"] is True
        assert types["competes_with"]["count"] == 1

    def test_cloud_edge_type_filter_isolates(self, unit_client):
        data = unit_client.get("/api/graph/cloud?edge_type=competes_with").get_json()
        assert data["total_edges"] == 1
        assert data["edges"][0]["edge_type"] == "competes_with"
        # Only incident nodes (HDFC Bank, ICICI Bank) remain.
        node_ids = {n["id"] for n in data["nodes"]}
        assert node_ids == {"HDFC Bank", "ICICI Bank"}

    def test_cloud_edge_type_filter_unknown_returns_empty(self, unit_client):
        data = unit_client.get("/api/graph/cloud?edge_type=zzz").get_json()
        assert data["total_edges"] == 0
        assert data["nodes"] == []
        assert data["edges"] == []
        # Summary card still reflects the whole corpus (incl. the projected pair).
        assert {t["edge_type"] for t in data["relationship_types"]} == {
            e[2] for e in _UNIT_ALL_EDGES
        }

    def test_cloud_unknown_entity_type_defaults_to_unknown(self, unit_client):
        """Nodes with no entities row still render (colour = 'unknown')."""
        data = unit_client.get("/api/graph/cloud").get_json()
        assert all(n["entity_type"] for n in data["nodes"])

    def test_s3_orjson_body_contract(self, unit_client):
        """S3 (sql_read_path_followups_2026_12_12): the body is serialized
        by jsonio.dumps_bytes(sort_keys=True) — same parsed body, same
        (sorted at every level) key order and same content type as the
        stdlib jsonify form, with no exotic types orjson would coerce
        differently."""
        import json as _json

        r = unit_client.get("/api/graph/cloud")
        assert r.status_code == 200
        assert r.content_type == "application/json"

        def _check(pairs):
            keys = [k for k, _ in pairs]
            assert keys == sorted(keys), f"unsorted keys: {keys[:4]}"
            return dict(pairs)

        data = _json.loads(r.data, object_pairs_hook=_check)
        # Deep-equal to the stdlib form of the same payload: the values are
        # all JSON-native (str/int/bool/list/dict), so stdlib and orjson
        # must parse to the identical object.
        canonical = _json.loads(_json.dumps(data, sort_keys=True))
        assert data == canonical

        def _no_exotic(v):
            if isinstance(v, dict):
                return all(_no_exotic(x) for x in v.values())
            if isinstance(v, list):
                return all(_no_exotic(x) for x in v)
            return isinstance(v, (str, int, float, bool)) or v is None

        assert _no_exotic(data)


# ----- /api/graph/cloud: unknown semantics fallback ------------------------ #


class TestGraphCloudEdgeSemantics:
    def test_custom_edge_type_gets_default_semantics(self, tmp_path):
        """An edge_type not in _EDGE_SEMANTICS still gets a sensible default
        (custom/derived) rather than crashing."""
        import sqlite3
        from tests.conftest import seeded_graph_sqlite_db

        with seeded_graph_sqlite_db(tmp_path) as c:
            conn = sqlite3.connect(str(tmp_path / "unit_graph.db"))
            conn.execute(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
                ("HDFC Bank", "Infosys", "custom_link", "test"),
            )
            conn.commit()
            conn.close()
            data = c.get("/api/graph/cloud").get_json()
            types = {t["edge_type"]: t for t in data["relationship_types"]}
            assert types["custom_link"]["symmetric"] is False
            assert "custom" in types["custom_link"]["semantics"]


# ----- /api/graph/near-duplicates (graph_docs_ui_redesign S1) -------------- #


class TestGraphNearDuplicates:
    """GET /api/graph/near-duplicates — read-only GET over
    helpers.graph.query.near_duplicate_notes (pairwise cosine self-join over
    v_note_embeddings). Validation mirrors the sibling clamp conventions."""

    def test_near_duplicates_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}

        def fake_pairs(con, min_sim=0.9, doc_type="company", limit=100):
            seen.update(min_sim=min_sim, doc_type=doc_type, limit=limit)
            return [("findata/Companies/A.md", "findata/Companies/B.md", "A", "B", 0.942)]

        monkeypatch.setattr(q, "near_duplicate_notes", fake_pairs)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/near-duplicates?min_sim=0.92&limit=50")
        assert r.status_code == 200
        data = r.get_json()
        assert data["min_sim"] == 0.92
        assert data["doc_type"] == "company"  # default applied
        assert data["pairs"] == [
            {
                "path_a": "findata/Companies/A.md",
                "path_b": "findata/Companies/B.md",
                "title_a": "A",
                "title_b": "B",
                "similarity": 0.942,
            }
        ]
        assert seen["limit"] == 50

    def test_near_duplicates_doc_type_passthrough(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        seen = {}
        monkeypatch.setattr(
            q,
            "near_duplicate_notes",
            lambda con, min_sim=0.9, doc_type="company", limit=100: (
                seen.update(doc_type=doc_type) or []
            ),
        )
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/near-duplicates?doc_type=chatter")
        assert r.status_code == 200
        assert seen["doc_type"] == "chatter"

    def test_near_duplicates_empty_result_is_200(self, unit_client, monkeypatch):
        import helpers.graph.query as q

        monkeypatch.setattr(q, "near_duplicate_notes", lambda *a, **k: [])
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/near-duplicates")
        assert r.status_code == 200
        assert r.get_json()["pairs"] == []

    def test_near_duplicates_bad_min_sim_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/near-duplicates?min_sim=abc")
        assert r.status_code == 400
        r = unit_client.get("/api/graph/near-duplicates?min_sim=1.5")
        assert r.status_code == 400
        r = unit_client.get("/api/graph/near-duplicates?min_sim=0")
        assert r.status_code == 400

    def test_near_duplicates_bad_limit_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/near-duplicates?limit=abc")
        assert r.status_code == 400
        r = unit_client.get("/api/graph/near-duplicates?limit=0")
        assert r.status_code == 400
        r = unit_client.get("/api/graph/near-duplicates?limit=501")
        assert r.status_code == 400


# ----- /api/graph/suggestions (graph_docs_ui_redesign S1) ------------------ #


class TestGraphSuggestions:
    """GET /api/graph/suggestions — read-only projection over
    helpers.graph.suggest_relations. The sidecar append
    (append_suggestions -> findata/_pending_relations.txt) is NEVER reachable
    from this endpoint (all-writes-explicit doctrine); the stub asserts the
    wrapper is called with the connection only."""

    def test_suggestions_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.suggest_relations as sr

        seen = {}

        class FakeSuggestion:
            source, target = "CEAT", "Apollo Tyres"
            score, method, edition = 0.61, "jaccard", "link-prediction/jaccard/x"

        def fake_suggest(
            con,
            *,
            method="jaccard",
            top=25,
            min_score=0.3,
            companies_only=True,
            existing_pairs=None,
        ):
            seen.update(
                method=method,
                top=top,
                min_score=min_score,
                companies_only=companies_only,
            )
            return [FakeSuggestion()]

        monkeypatch.setattr(sr, "suggest_relations", fake_suggest)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/suggestions?top=5&min_score=0.4&method=adamic-adar")
        assert r.status_code == 200
        data = r.get_json()
        assert data["method"] == "adamic-adar"
        assert data["top"] == 5
        assert data["suggestions"] == [
            {
                "source": "CEAT",
                "target": "Apollo Tyres",
                "score": 0.61,
                "edition": "link-prediction/jaccard/x",
            }
        ]
        assert seen == {
            "method": "adamic-adar",
            "top": 5,
            "min_score": 0.4,
            "companies_only": True,
        }

    def test_suggestions_companies_only_off(self, unit_client, monkeypatch):
        import helpers.graph.suggest_relations as sr

        seen = {}
        monkeypatch.setattr(sr, "suggest_relations", lambda con, **kw: seen.update(kw) or [])
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())

        r = unit_client.get("/api/graph/suggestions?companies_only=0")
        assert r.status_code == 200
        assert seen["companies_only"] is False

    def test_suggestions_bad_method_returns_400(self, unit_client):
        r = unit_client.get("/api/graph/suggestions?method=bogus")
        assert r.status_code == 400
        assert "valid_methods" in r.get_json()

    def test_suggestions_bad_top_or_score_returns_400(self, unit_client):
        assert unit_client.get("/api/graph/suggestions?top=0").status_code == 400
        assert unit_client.get("/api/graph/suggestions?top=101").status_code == 400
        assert unit_client.get("/api/graph/suggestions?min_score=2").status_code == 400


# ----- /api/analytics/<name> (graph_docs_ui_redesign S1) ------------------- #


class TestAnalyticsReportEndpoint:
    """GET /api/analytics/<name> — read-only wrap of analytics.fetch over
    the git-tracked Parquet snapshot."""

    def test_analytics_response_shape(self, unit_client, monkeypatch):
        import helpers.graph.analytics as an

        from helpers.graph.analytics import Report

        captured = {}

        def fake_fetch(name, root=None):
            captured["name"] = name
            return Report(title="T", headers=["a", "b"], rows=[["1", "2"]], note="n")

        monkeypatch.setattr(an, "fetch", fake_fetch)

        r = unit_client.get("/api/analytics/top-entities")
        assert r.status_code == 200
        data = r.get_json()
        assert captured["name"] == "top-entities"
        assert data == {
            "title": "T",
            "headers": ["a", "b"],
            "rows": [["1", "2"]],
            "note": "n",
        }

    def test_analytics_composite_temporal_shape(self, unit_client, monkeypatch):
        import helpers.graph.analytics as an

        from helpers.graph.analytics import Report

        two = [
            Report(title="T1", headers=["a"], rows=[["1"]], note="n1"),
            Report(title="T2", headers=["b"], rows=[["2"]], note="n2"),
        ]
        monkeypatch.setattr(an, "fetch", lambda name, root=None: two)

        r = unit_client.get("/api/analytics/temporal")
        assert r.status_code == 200
        data = r.get_json()
        assert data["titles"] == ["T1", "T2"]
        assert data["reports"][1] == {
            "title": "T2",
            "headers": ["b"],
            "rows": [["2"]],
            "note": "n2",
        }
        # composite response carries ONLY the composite shape (no flat keys)
        assert set(data) == {"titles", "reports"}

    def test_analytics_unknown_report_404(self, unit_client):
        r = unit_client.get("/api/analytics/bogus")
        assert r.status_code == 404
        body = r.get_json()
        assert "bogus" in body["error"]
        assert "top-entities" in body["valid_reports"]

    def test_analytics_missing_snapshots_503(self, unit_client, monkeypatch):
        import helpers.graph.analytics as an

        def fake_fetch(name, root=None):
            raise FileNotFoundError("snapshot tree not found")

        monkeypatch.setattr(an, "fetch", fake_fetch)

        r = unit_client.get("/api/analytics/summary")
        assert r.status_code == 503


class TestHyperAPI:
    """S2c (hgx_first_scaling): hyper structure/edge/neighbors endpoints."""

    def test_structure_shape(self, unit_client):
        r = unit_client.get("/api/graph/hyper/structure")
        assert r.status_code == 200
        d = r.get_json()
        assert d["n_hyperedges"] == 2 and d["n_incidences"] == 4
        assert d["families"] == [{"edge_type": "sector", "n": 2}]
        assert {t["label"] for t in d["top"]} == {"Banking", "Technology"}
        assert d["blocks"] is None  # no hypermmsbm_community rows seeded

    def test_edge_members_hit_and_404(self, unit_client):
        r = unit_client.get("/api/graph/hyper/edge/sector/Banking")
        assert r.status_code == 200
        d = r.get_json()
        assert [m["name"] for m in d["members"]] == ["HDFC Bank", "ICICI Bank"]
        r404 = unit_client.get("/api/graph/hyper/edge/sector/Nope")
        assert r404.status_code == 404

    def test_neighbors_hyperedges_and_co_members(self, unit_client):
        r = unit_client.get("/api/graph/hyper/neighbors/HDFC Bank")
        assert r.status_code == 200
        d = r.get_json()
        assert d["entity"] == "HDFC Bank"
        assert d["hyperedges"] == [{"edge_type": "sector", "label": "Banking", "role": None}]
        assert d["co_members"] == [{"name": "ICICI Bank", "shared": 1}]
        # Unknown entity resolves through the shared 404 helper.
        r404 = unit_client.get("/api/graph/hyper/neighbors/Does Not Exist")
        assert r404.status_code == 404


# hyper_trail consumer (polyadic adoption arc, 2026-12-26): the trail
# endpoint's contract — hop limits, min_k guard, absence semantics. The
# seeded unit DB has two disjoint sector sets (Banking: HDFC Bank + ICICI
# Bank; Technology: Infosys + No Ticker Co); the endpoint's trail engine
# reads the live DuckDB h_incidence cache, so patch its pair loader to the
# same seeded pairs for hermetic isolation.
_SEEDED_TRAIL_PAIRS = [
    ("__HYPER__1", "HDFC Bank"),
    ("__HYPER__1", "ICICI Bank"),
    ("__HYPER__2", "Infosys"),
    ("__HYPER__2", "No Ticker Co"),
]


@pytest.fixture
def trail_pairs(monkeypatch):
    from helpers.graph import hyper_trails as ht

    def _pairs(con=None, *, min_k: int = 1):
        sizes: dict[str, int] = {}
        for hub, _ in _SEEDED_TRAIL_PAIRS:
            sizes[hub] = sizes.get(hub, 0) + 1
        return [(h, e) for h, e in _SEEDED_TRAIL_PAIRS if sizes[h] >= min_k]

    monkeypatch.setattr(ht, "_load_pairs", _pairs)
    return ht


class TestHyperTrail:
    def test_trail_hops_within_limit(self, unit_client, trail_pairs):
        r = unit_client.get("/api/graph/hyper/trail/HDFC Bank?hops=1")
        assert r.status_code == 200
        d = r.get_json()
        assert d["source"] == "HDFC Bank"
        assert d["limit"] == 1
        assert d["hops"] == {"ICICI Bank": 1}  # share the seeded Banking set
        assert all(h <= 1 for h in d["hops"].values())

    def test_hops_clamp_400(self, unit_client, trail_pairs):
        assert unit_client.get("/api/graph/hyper/trail/HDFC Bank?hops=0").status_code == 400
        assert unit_client.get("/api/graph/hyper/trail/HDFC Bank?hops=9").status_code == 400
        assert unit_client.get("/api/graph/hyper/trail/HDFC Bank?hops=x").status_code == 400

    def test_unreachable_targets_absent(self, unit_client, trail_pairs):
        r = unit_client.get("/api/graph/hyper/trail/HDFC Bank?hops=3")
        d = r.get_json()
        # Technology set is a disjoint component: unreachable, never 0-hoped.
        assert d["hops"] == {"ICICI Bank": 1}
        assert "Infosys" not in d["hops"]

    def test_min_k_drops_small_sets(self, unit_client, trail_pairs):
        r = unit_client.get("/api/graph/hyper/trail/HDFC Bank?min_k=5")
        assert r.status_code == 200
        d = r.get_json()
        # Both seeded sets have size 2, dropped by the shared set_view guard.
        assert d["hops"] == {}
        assert unit_client.get("/api/graph/hyper/trail/HDFC Bank?min_k=0").status_code == 400

    def test_unknown_entity_404(self, unit_client, trail_pairs):
        r = unit_client.get("/api/graph/hyper/trail/Does Not Exist")
        assert r.status_code == 404


# polyadic_adoption S1: the three hyper routes' bodies BEFORE `min_k` existed,
# captured from the seeded store (3 consecutive requests each) — a pin on the
# pre-change bytes, not a round-trip of the current code.
_HYPER_GOLDEN = {
    "/api/graph/hyper/structure": (
        b'{"blocks":null,"families":[{"edge_type":"sector","n":2}],"n_hyperedges":2,'
        b'"n_incidences":4,"top":[{"edge_type":"sector","label":"Banking","members":2},'
        b'{"edge_type":"sector","label":"Technology","members":2}]}\n'
    ),
    "/api/graph/hyper/edge/sector/Banking": (
        b'{"edge_type":"sector","label":"Banking","members":[{"name":"HDFC Bank","role":null,'
        b'"valid_from":null},{"name":"ICICI Bank","role":null,"valid_from":null}]}\n'
    ),
    "/api/graph/hyper/neighbors/HDFC Bank": (
        b'{"co_members":[{"name":"ICICI Bank","shared":1}],"entity":"HDFC Bank",'
        b'"hyperedges":[{"edge_type":"sector","label":"Banking","role":null}]}\n'
    ),
}


class TestHyperMinK:
    """polyadic_adoption S1: ``?min_k=`` on the three hyper routes, routed
    through the shared ``set_view`` guard; the drop is reported, never
    silent. Omitted / ``1`` = the pre-change payload byte-for-byte."""

    @pytest.mark.parametrize("url", sorted(_HYPER_GOLDEN))
    def test_default_payload_byte_for_byte_three_requests(self, unit_client, url):
        golden = _HYPER_GOLDEN[url]
        for _ in range(3):
            assert unit_client.get(url).data == golden
            assert unit_client.get(url + "?min_k=1").data == golden

    @pytest.mark.parametrize("url", sorted(_HYPER_GOLDEN))
    def test_invalid_min_k_is_400(self, unit_client, url):
        for bad in ("abc", "0", "-1", "1.5"):
            r = unit_client.get(f"{url}?min_k={bad}")
            assert r.status_code == 400, (url, bad)
            assert "min_k" in r.get_data(as_text=True)

    def test_min_k_filters_and_reports_dropped(self, tmp_path):
        """One genuine set (3 members) next to the seeded 2-member edges:
        ``min_k=3`` keeps the set, drops the dyads, and says how many."""
        with _seeded_sqlite_db(tmp_path) as client:
            conn = sqlite3.connect(str(tmp_path / "unit_graph.db"))
            conn.execute(
                "INSERT INTO hyper_edges (id, edge_type, label, source_ref)"
                " VALUES (3, 'theme', 'Digital', 'seed')"
            )
            conn.executemany(
                "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (3, ?, ?)",
                [("HDFC Bank", "leader"), ("ICICI Bank", None), ("Infosys", None)],
            )
            conn.commit()
            conn.close()

            base = client.get("/api/graph/hyper/structure").get_json()
            assert base["n_hyperedges"] == 3 and base["n_incidences"] == 7

            d = client.get("/api/graph/hyper/structure?min_k=3").get_json()
            assert d["min_k"] == 3 and d["dropped"] == 2
            assert d["n_hyperedges"] == 1 and d["n_incidences"] == 3
            assert d["families"] == [{"edge_type": "theme", "n": 1}]
            assert d["top"] == [{"edge_type": "theme", "label": "Digital", "members": 3}]
            assert d["blocks"] is None
            assert d["n_hyperedges"] + d["dropped"] == base["n_hyperedges"]
            # nothing below the threshold at k=2: both dyads kept
            d2 = client.get("/api/graph/hyper/structure?min_k=2").get_json()
            assert (d2["n_hyperedges"], d2["dropped"], d2["n_incidences"]) == (3, 0, 7)

            kept = client.get("/api/graph/hyper/edge/theme/Digital?min_k=3").get_json()
            assert kept["dropped"] == 0 and kept["min_k"] == 3
            assert [m["name"] for m in kept["members"]] == ["HDFC Bank", "ICICI Bank", "Infosys"]
            assert kept["members"][0] == {"name": "HDFC Bank", "role": "leader", "valid_from": None}
            # a dropped hyperedge is REPORTED, not silently shrunk to its top members
            dropped = client.get("/api/graph/hyper/edge/sector/Banking?min_k=3").get_json()
            assert dropped == {
                "edge_type": "sector",
                "label": "Banking",
                "members": [],
                "min_k": 3,
                "dropped": 1,
            }
            edge2 = client.get("/api/graph/hyper/edge/sector/Banking?min_k=2").get_json()
            assert edge2["dropped"] == 0 and len(edge2["members"]) == 2

            n = client.get("/api/graph/hyper/neighbors/HDFC Bank?min_k=3").get_json()
            assert n["dropped"] == 1  # Banking (2 members) went; Digital stayed
            assert n["hyperedges"] == [{"edge_type": "theme", "label": "Digital", "role": "leader"}]
            assert n["co_members"] == [
                {"name": "ICICI Bank", "shared": 1},
                {"name": "Infosys", "shared": 1},
            ]
            assert n["min_k"] == 3
            # default view: both hyperedges, ICICI Bank shared both
            n1 = client.get("/api/graph/hyper/neighbors/HDFC Bank").get_json()
            assert len(n1["hyperedges"]) == 2
            assert n1["co_members"][0] == {"name": "ICICI Bank", "shared": 2}
            assert "dropped" not in n1 and "min_k" not in n1


class TestHyperFeatures:
    """polyadic_adoption S3: ``core_periphery`` + ``shared_hyperedges`` as
    payload annotations. peers/neighbors need the graph cache, so their
    wiring is live-tested (test_api_graph_live.py); the helpers are pinned
    here on the seeded SQLite store."""

    @staticmethod
    def _seed_coreness(tmp_path, name="HDFC Bank"):
        conn = sqlite3.connect(str(tmp_path / "unit_graph.db"))
        conn.execute(
            "INSERT INTO graph_analytics (entity_name, metric, value, computed_at)"
            " VALUES (?, 'core_periphery', ?, '2026-06-01 12:00:00')",
            (name, json.dumps({"value": 0.83, "seed": 42, "n_iter": 7})),
        )
        conn.commit()
        conn.close()

    def test_features_from_seeded_store(self, tmp_path):
        with _seeded_sqlite_db(tmp_path) as _client:
            self._seed_coreness(tmp_path)
            f = A._hyper_features("HDFC Bank", ["ICICI Bank", "Infosys"])
            # HDFC Bank shares only sector:Banking (2 members) with ICICI Bank
            assert f == {"core_periphery": 0.83, "shared_hyperedges": {"ICICI Bank": 1}}
            # set-only view: a 2-member hyperedge is not a shared set
            f3 = A._hyper_features("HDFC Bank", ["ICICI Bank"], min_k=3)
            assert f3 == {"core_periphery": 0.83, "shared_hyperedges": {}}
            # the focal company is never its own co-member
            f0 = A._hyper_features("HDFC Bank", ["HDFC Bank", "ICICI Bank"])
            assert f0["shared_hyperedges"] == {"ICICI Bank": 1}
            # no metric row for the focal company → None; its shared set still counts
            # (No Ticker Co sits in sector:Technology with Infosys)
            assert A._hyper_features("No Ticker Co", ["Infosys"]) == {
                "core_periphery": None,
                "shared_hyperedges": {"Infosys": 1},
            }

    def test_features_degrade_never_raise(self, tmp_path, monkeypatch):
        with _seeded_sqlite_db(tmp_path) as _client:
            self._seed_coreness(tmp_path)
            # no star store → the scalar still ships, the map is empty
            monkeypatch.setattr(A, "_hyper_present", lambda conn: False)
            assert A._hyper_features("HDFC Bank", ["ICICI Bank"]) == {
                "core_periphery": 0.83,
                "shared_hyperedges": {},
            }

            # a broken research store yields the neutral shape, not a 500
            def boom(conn, name):
                raise RuntimeError("store gone")

            monkeypatch.setattr(A, "_core_periphery_of", boom)
            assert A._hyper_features("HDFC Bank", ["ICICI Bank"]) == {
                "core_periphery": None,
                "shared_hyperedges": {},
            }

    def test_bundle_names_all_arms(self):
        bundle = {
            "sector": "Automotive",
            "peers": ["MRF", "Apollo Tyres"],
            "jv_partners": [{"partner": "JK Tornel", "venture": "x"}, {"partner": ""}],
            "group_siblings": ["Tata Chemicals"],
            "acquired": [{"name": "Camso", "year": 2023}],
            "subsidiary_of": None,
            "suppliers": ["S"],
            "customers": ["C"],
        }
        assert A._bundle_names(bundle) == [
            "MRF",
            "Apollo Tyres",
            "Tata Chemicals",
            "S",
            "C",
            "JK Tornel",
            "Camso",
        ]


# ----- S5 (index_and_read_path_reclaim_2026_12_15): /api/graph/hyper/path -- #
# Exposes helpers.graph.metapath.hyper_path over the seeded SQLite star
# store. Hermetic by patching metapath.DB_PATH (the route passes the path
# explicitly at call time, so the patch reaches the function) — the
# route never touches the app's graph/research doors.


class TestHyperPath:
    @staticmethod
    def _patch_store(monkeypatch, tmp_path):
        from helpers.graph import metapath

        monkeypatch.setattr(metapath, "DB_PATH", tmp_path / "unit_graph.db")
        metapath._HYPER_CACHE.clear()
        return metapath

    def test_distance1_payload_equals_function_dict(self, unit_client, monkeypatch, tmp_path):
        mp = self._patch_store(monkeypatch, tmp_path)
        # db_path explicitly: the default binds at def time, so a bare call
        # would read the production store, not the patched fixture.
        expected = mp.hyper_path("HDFC Bank", "ICICI Bank", db_path=mp.DB_PATH)
        assert expected is not None and expected["s_distance"] == 1
        # jsonify renders the function's `shared` tuples as JSON arrays —
        # compare across the JSON boundary, not object identity.
        expected = json.loads(json.dumps(expected))
        r = unit_client.get("/api/graph/hyper/path?a=HDFC Bank&b=ICICI Bank")
        assert r.status_code == 200
        assert r.get_json() == {"path": expected}

    def test_unreachable_pair_is_path_null(self, unit_client, monkeypatch, tmp_path):
        mp = self._patch_store(monkeypatch, tmp_path)
        # Banking vs Technology members: no shared hyperedge, no bridge
        # within the default ceiling — the function answers None itself.
        assert mp.hyper_path("HDFC Bank", "Infosys", db_path=mp.DB_PATH) is None
        r = unit_client.get("/api/graph/hyper/path?a=HDFC Bank&b=Infosys")
        assert r.status_code == 200
        assert r.get_json() == {"path": None}

    def test_zero_hop_self_pair(self, unit_client, monkeypatch, tmp_path):
        self._patch_store(monkeypatch, tmp_path)
        r = unit_client.get("/api/graph/hyper/path?a=Infosys&b=Infosys")
        assert r.status_code == 200
        body = r.get_json()["path"]
        assert body["s_distance"] == 0 and body["walk"] == ["Infosys"]

    def test_max_hops_ceiling_changes_the_answer(self, unit_client, monkeypatch, tmp_path):
        mp = self._patch_store(monkeypatch, tmp_path)
        expected = json.loads(
            json.dumps(mp.hyper_path("HDFC Bank", "ICICI Bank", max_hops=1, db_path=mp.DB_PATH))
        )
        assert expected["s_distance"] == 1
        r = unit_client.get("/api/graph/hyper/path?a=HDFC Bank&b=ICICI Bank&max_hops=1")
        assert r.status_code == 200
        assert r.get_json() == {"path": expected}

    def test_missing_params_are_400(self, unit_client, monkeypatch, tmp_path):
        self._patch_store(monkeypatch, tmp_path)
        for qs in ("", "a=HDFC Bank", "b=ICICI Bank", "a=&b=ICICI Bank"):
            r = unit_client.get(f"/api/graph/hyper/path?{qs}")
            assert r.status_code == 400, qs
            assert "missing required parameter" in r.get_data(as_text=True)

    def test_bad_max_hops_is_400(self, unit_client, monkeypatch, tmp_path):
        self._patch_store(monkeypatch, tmp_path)
        for bad in ("abc", "0", "-1", "5", "1.5"):
            r = unit_client.get(f"/api/graph/hyper/path?a=HDFC Bank&b=ICICI Bank&max_hops={bad}")
            assert r.status_code == 400, bad
            assert "max_hops" in r.get_data(as_text=True)


# ----- AVAIL-1: near-duplicates memo + corpus ceiling --------------------- #
# (doc/improvements/archive/security/near_duplicates_api_compute_cap.md) The
# unauthenticated O(n^2) self-join is memoized per cache generation and
# refused over a corpus ceiling. Pure unit tests — _graph_build_etag, the
# candidate count, and the join itself are all monkeypatched, so no live
# DuckDB cache is needed.


class TestNearDuplicatesAVAIL1:
    def _wire(self, monkeypatch, count):
        """Point the endpoint at a counting stub join; return the call counter."""
        import helpers.graph.query as qm

        monkeypatch.setattr(A, "get_graph_connection", lambda: object())
        monkeypatch.setattr(A, "_graph_build_etag", lambda: 'W/"graph-2026-07-22"')
        monkeypatch.setattr(A, "_graph_near_dup_path_count", lambda con, dt: count)
        A._graph_near_dup_cache.clear()
        calls = {"n": 0}

        def counting_join(con, min_sim, doc_type, limit):
            calls["n"] += 1
            return [("a.md", "b.md", "A", "B", min_sim)]

        monkeypatch.setattr(qm, "near_duplicate_notes", counting_join)
        return calls

    def test_compute_once_within_a_generation(self, unit_client, monkeypatch):
        """Identical params within one cache generation hit the join once."""
        calls = self._wire(monkeypatch, count=5)
        r1 = unit_client.get("/api/graph/near-duplicates?min_sim=0.9&limit=50")
        r2 = unit_client.get("/api/graph/near-duplicates?min_sim=0.9&limit=50")
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.get_json() == r2.get_json()
        assert calls["n"] == 1, "identical params must compute once, not per request"

    def test_corpus_ceiling_returns_503_without_computing(self, unit_client, monkeypatch):
        """Over the ceiling the endpoint refuses rather than stalling, and the
        join never runs."""
        calls = self._wire(monkeypatch, count=20_000)
        r = unit_client.get("/api/graph/near-duplicates")
        assert r.status_code == 503
        body = r.get_json()
        assert "too large" in body["error"]
        assert "20,000" in body["error"]
        assert body["pairs"] is None
        assert calls["n"] == 0, "the join must never run over the ceiling"

    def test_memo_invalidated_by_reset(self, unit_client, monkeypatch):
        """A refresh (via _reset_graph_connection, the same hook) drops the
        memo so the next request recomputes."""
        calls = self._wire(monkeypatch, count=5)
        unit_client.get("/api/graph/near-duplicates?min_sim=0.9")
        assert calls["n"] == 1
        A._reset_graph_connection()
        r = unit_client.get("/api/graph/near-duplicates?min_sim=0.9")
        assert r.status_code == 200
        assert calls["n"] == 2, "a reset must invalidate the memo"

    def test_lru_bound_caps_memo_growth(self, unit_client, monkeypatch):
        """min_sim is client-controlled: distinct keys must evict, not
        accumulate — an unbounded memo would trade a CPU hazard for memory."""
        self._wire(monkeypatch, count=5)
        n = A._NEAR_DUP_CACHE_MAX + 10
        for i in range(n):
            unit_client.get(f"/api/graph/near-duplicates?min_sim={0.5 + i / 10_000}")
        assert len(A._graph_near_dup_cache) <= A._NEAR_DUP_CACHE_MAX


# ----- CONC-1: per-request connections ------------------------------------- #
# (doc/improvements/archive/security/conc1_graph_connection_isolation.md) The old
# process-wide singleton cross-returned rows between concurrent requests
# (63 wrong + 126 errors / 3,000). Requests must now each get their own
# connection; the direct-call (no request context) singleton path is
# preserved for tests and non-request callers.


class TestGraphConnectionPerRequest:
    def test_requests_get_distinct_connections(self, unit_client, monkeypatch):
        """CONC-1 (perf_followon item 2 restatement): a lease is exclusive —
        within one request every call returns the same connection, and a
        second borrower can never lease a connection that is checked out.
        SEQUENTIAL requests may reuse the pooled connection (that reuse is
        the amortisation); concurrent sharing is what the singleton got
        wrong. Concurrency exclusivity is pinned by
        TestGraphConnectionPool.test_concurrent_borrows_never_share_a_connection.
        """
        made = []

        class FakeCon:
            def execute(self, *_a, **_k):  # pool probe
                return self

            def fetchone(self):
                return (1,)

        def fake_open():
            con = FakeCon()  # unique per call
            made.append(con)
            return con

        monkeypatch.setattr(A, "_open_graph_connection", fake_open)
        monkeypatch.setattr(A, "_graph_pool", [])
        with A.app.test_request_context("/api/graph/stats"):
            c1 = A.get_graph_connection()
            # Within one request, repeated calls reuse the same connection.
            assert A.get_graph_connection() is c1
            # While c1 is leased, nobody else can borrow it: the pool is empty.
            assert A._pool_borrow() is None, "a checked-out lease must not be re-loaned"
        # Sequential request: the parked lease is handed back out (reuse).
        with A.app.test_request_context("/api/graph/stats"):
            c2 = A.get_graph_connection()
        assert c2 is c1 and len(made) == 1, "sequential reuse is the amortisation"

    def test_direct_call_path_keeps_the_singleton(self, unit_client, monkeypatch):
        """Outside a request context (tests, CLI), the singleton path is
        unchanged — existing non-request callers keep their semantics."""
        sentinel = object()
        monkeypatch.setattr(A, "_graph_con", sentinel, raising=False)
        # No request context: returns the singleton, never calls the opener.
        assert A.get_graph_connection() is sentinel

    def test_teardown_pools_a_healthy_connection_and_drain_closes_it(
        self, unit_client, monkeypatch
    ):
        """Teardown returns a healthy connection to the idle pool (perf_followon
        item 2); the close is owned by the pool — TTL expiry, cap overflow,
        or the refresh drain — not by the request."""
        closed = {"n": 0}

        class FakeCon:
            def close(self):
                closed["n"] += 1

            def execute(self, *_a, **_k):
                return self

            def fetchone(self):
                return (1,)

        monkeypatch.setattr(A, "_open_graph_connection", lambda: FakeCon())
        monkeypatch.setattr(A, "_graph_pool", [])
        with A.app.test_request_context("/api/graph/stats"):
            con = A.get_graph_connection()
            assert isinstance(con, FakeCon)
        # Context exited -> teardown ran, and the connection was PARKED, not closed.
        assert closed["n"] == 0, "a healthy connection must not be closed at teardown"
        assert len(A._graph_pool) == 1 and A._graph_pool[0][0] is con
        A._pool_drain()
        assert closed["n"] == 1, "the refresh drain closes every pooled connection"
        assert A._graph_pool == []


class TestGraphConnectionPool:
    """perf_followon item 2 (2026-11-24): the per-worker lease pool.

    CONC-1 stays intact — a pooled connection is handed to at most ONE
    borrower at a time; the pool only amortises the per-request open
    (served-store secret/ATTACH + extension loads + warmth probes).
    """

    def _fake_con(self, closed, *, dead=False):
        class FakeCon:
            def close(self):
                closed["n"] += 1

            def execute(self, *_a, **_k):
                if dead:
                    raise RuntimeError("connection is closed")
                return self

            def fetchone(self):
                return (1,)

        return FakeCon()

    def test_second_borrow_reuses_the_pooled_connection(self, unit_client, monkeypatch):
        """A sequential second request re-uses the parked connection instead
        of paying the open again."""
        opens = {"n": 0}
        monkeypatch.setattr(A, "_graph_pool", [])

        def _open():
            opens["n"] += 1
            return self._fake_con(closed={"n": 0})

        monkeypatch.setattr(A, "_open_graph_connection", _open)
        with A.app.test_request_context("/api/graph/stats"):
            first = A.get_graph_connection()
        with A.app.test_request_context("/api/graph/stats"):
            second = A.get_graph_connection()
        assert second is first
        assert opens["n"] == 1, "the second request must not reopen"

    def test_concurrent_borrows_never_share_a_connection(self, unit_client, monkeypatch):
        """CONC-1: a pooled entry is handed out exactly once — the second
        concurrent borrower finds the pool empty and opens its own."""
        monkeypatch.setattr(A, "_graph_pool", [])
        con = self._fake_con(closed={"n": 0})
        A._graph_pool.append((con, time.monotonic()))
        first = A._pool_borrow()
        assert first is con
        assert A._graph_pool == []
        assert A._pool_borrow() is None, "nothing left to share"

    def test_idle_ttl_entry_is_closed_not_reused(self, unit_client, monkeypatch):
        """Entries parked longer than the idle TTL are closed at borrow — the
        pool keeps releasing DuckDB read locks promptly for a rebuild."""
        closed = {"n": 0}
        con = self._fake_con(closed)
        monkeypatch.setattr(A, "_graph_pool", [(con, time.monotonic() - 6.0)])
        assert A._pool_borrow() is None
        assert closed["n"] == 1, "the idle entry must be closed, not served"

    def test_dead_entry_is_skipped_and_a_live_one_is_served(self, unit_client, monkeypatch):
        """A probe-failing entry (closed behind our back) is closed and
        dropped; the walk continues to the next entry."""
        dead_closed, live_closed = {"n": 0}, {"n": 0}
        dead = self._fake_con(dead_closed, dead=True)
        live = self._fake_con(live_closed)
        # pop() takes the NEWEST entry, so the dead one must be appended last.
        monkeypatch.setattr(A, "_graph_pool", [(live, time.monotonic()), (dead, time.monotonic())])
        borrowed = A._pool_borrow()
        assert borrowed is live
        assert dead_closed["n"] == 1 and live_closed["n"] == 0
        assert A._graph_pool == []

    def test_refresh_drains_the_pool(self, unit_client, monkeypatch):
        """POST /api/graph/refresh (via _reset_graph_connection) closes every
        pooled connection so a post-refresh request cannot serve pre-refresh
        data and the rebuild's read-write open is not blocked."""
        closed = {"n": 0}
        con = self._fake_con(closed)
        monkeypatch.setattr(A, "_graph_con", None, raising=False)
        monkeypatch.setattr(A, "_graph_pool", [(con, time.monotonic())])
        A._reset_graph_connection()
        assert closed["n"] == 1 and A._graph_pool == []

    def test_cap_overflow_closes_the_oldest(self, unit_client, monkeypatch):
        """Returning beyond the cap closes the OLDEST entry, so warm recency
        survives a burst wider than the cap."""
        closed = {"n": 0}
        monkeypatch.setattr(A, "_graph_pool", [])
        cons = [self._fake_con(closed) for _ in range(A._GRAPH_POOL_CAP + 1)]
        for con in cons:
            A._pool_return(con)
        assert len(A._graph_pool) == A._GRAPH_POOL_CAP
        assert closed["n"] == 1
        assert A._graph_pool[0][0] is cons[1], "the oldest (cons[0]) was closed"
        assert A._graph_pool[-1][0] is cons[-1]


# ----- S4: one research connection per request (sql_read_path_followups_2026_12_12) ----- #


def _s4_seed(db_path) -> None:
    """Unit-store seed for the lease tests: entities, tags, dyads and two
    sector hyperedges — same rows the conftest unit fixture carries."""
    import sqlite3

    from tests.conftest import _UNIT_EDGES, _UNIT_ENTITIES, _UNIT_SCHEMA, _UNIT_TAGS

    conn = sqlite3.connect(str(db_path))
    conn.executescript(_UNIT_SCHEMA)
    conn.executemany(
        "INSERT INTO entities "
        "(name, entity_type, file_path, sector_classification, ticker) "
        "VALUES (?,?,?,?,?)",
        _UNIT_ENTITIES,
    )
    conn.executemany("INSERT INTO entity_tags (entity_name, tag) VALUES (?,?)", _UNIT_TAGS)
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
        _UNIT_EDGES,
    )
    conn.executemany(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?,?,?,?)",
        [(1, "sector", "Banking", "seed"), (2, "sector", "Technology", "seed")],
    )
    conn.executemany(
        "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
        [(1, "HDFC Bank"), (1, "ICICI Bank"), (2, "Infosys"), (2, "No Ticker Co")],
    )
    conn.commit()
    conn.close()


def _s4_counting_funnel(db_path, stats: dict):
    """A ``connect_funnel`` stand-in counting opens per class: lease opens
    are the calls whose immediate caller frame is ``app.get_db_connection``;
    everything else (the graph-cache staleness probe via
    ``research_store_connect``) counts as ``other``, with its OWN close
    counter — leak assertions compare closes to opens PER CLASS, never
    netted across the two."""
    import sys

    class _CloseCounting:
        def __init__(self, inner, key):
            self._inner = inner
            self._key = key

        def close(self):
            stats[f"closed_{self._key}"] += 1
            self._inner.close()

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def _counting_funnel(*args, **kwargs):
        frame = sys._getframe(1)
        key = "other"
        if frame.f_code.co_name == "get_db_connection" and frame.f_code.co_filename.endswith(
            "app.py"
        ):
            stats["lease"] += 1
            key = "lease"
        else:
            stats["other"] += 1
        c = sqlite3.connect(str(db_path))
        c.row_factory = sqlite3.Row
        return _CloseCounting(c, key)

    return _counting_funnel


def _s4_hermetic_layer(monkeypatch, db_path) -> None:
    """Hermetic graph layer — same shape as the conftest unit fixture
    (query.connect wrapped onto the temp db; rebuild patched; the generation
    lookup redirected so nothing opens production stores)."""
    import helpers.graph.query as _q

    from tests.conftest import _generation_redirect

    _real_q_connect = _q.connect
    _real_q_rebuild = _q.rebuild
    _real_q_fresh_rebuild = _q.fresh_rebuild
    generation_bindings, real_generation, fixture_generation = _generation_redirect(_q)

    def _mock_q_connect(*args, **kwargs):
        kwargs.pop("db_path", None)
        return _real_q_connect(db_path, *args, **kwargs)

    def _mock_rebuild(_db_path=db_path, *, fresh=False):
        _q.clear_graph_cache()
        c = _real_q_connect(db_path, rebuild=True, fresh=fresh)
        c.close()

    monkeypatch.setattr(_q, "connect", _mock_q_connect)
    monkeypatch.setattr(_q, "rebuild", _mock_rebuild)
    monkeypatch.setattr(_q, "fresh_rebuild", _mock_rebuild)
    for mod, _binding in generation_bindings:
        monkeypatch.setattr(mod, "_current_generation_for_cache", fixture_generation)


class TestS4ResearchConnLease:
    """S4 (sql_read_path_followups_2026_12_12): the app's research-store
    connection is leased once per request onto flask.g and closed by the
    teardown hook, so helpers in the same request share it instead of each
    calling connect_funnel (the F4 finding: /api/graph/neighbors opened the
    store 3x per request; five measured routes opened it 2-3x).

    This does NOT reuse ``unit_client``: that fixture replaces
    ``A.get_db_connection`` wholesale, which bypasses the g-lease machinery
    the slice adds. Instead it patches the funnel the real
    ``get_db_connection`` imports at call time (helpers.core.db_engine),
    handing out fresh Row-factory sqlite conns to the same temp seed, and
    counts opens by the immediate caller frame.
    """

    ROUTES = (
        "/api/graph/neighbors/HDFC Bank",
        "/api/graph/hyper/neighbors/HDFC Bank",
        "/api/graph/peers/HDFC Bank",
        "/api/sectors",
        "/api/entity/HDFC Bank",
    )

    @pytest.fixture()
    def s4_client(self, tmp_path, monkeypatch):

        import helpers.core.db_engine as dbe

        db_path = tmp_path / "s4_lease.db"
        _s4_seed(db_path)

        # Counting funnel: lease opens are the calls whose immediate caller
        # frame is app.get_db_connection; everything else (the graph-cache
        # staleness probe via research_store_connect) is counted separately,
        # with its OWN close counter — the leak assertions below compare
        # closes to opens PER CLASS, never netted across the two.
        stats = {"lease": 0, "other": 0, "closed_lease": 0, "closed_other": 0}

        class _CloseCounting:
            def __init__(self, inner, key):
                self._inner = inner
                self._key = key

            def close(self):
                stats[f"closed_{self._key}"] += 1
                self._inner.close()

            def __getattr__(self, name):
                return getattr(self._inner, name)

        monkeypatch.setattr(dbe, "connect_funnel", _s4_counting_funnel(db_path, stats))

        # Hermetic graph layer — same shape as the conftest unit fixture
        # (query.connect wrapped onto the temp db; rebuild patched; the
        # generation lookup redirected so nothing opens production stores).
        _s4_hermetic_layer(monkeypatch, db_path)
        try:
            A._reset_graph_connection()
        except Exception:  # noqa: S110  # defensive
            pass

        yield A.app.test_client(), stats

        try:
            A._reset_graph_connection()
        except Exception:  # noqa: S110  # defensive
            pass

    def test_one_lease_per_request_on_five_routes(self, s4_client):
        client, stats = s4_client
        for path in self.ROUTES:
            stats.update(lease=0, other=0, closed_lease=0, closed_other=0)
            r = client.get(path)
            assert r.status_code == 200, f"{path} -> {r.status_code}"
            assert stats["lease"] == 1, (
                f"{path}: expected exactly one research open, saw {stats['lease']} "
                f"(other funnel opens: {stats['other']})"
            )
            assert stats["closed_lease"] == stats["lease"], (
                f"{path}: teardown closed {stats['closed_lease']} of {stats['lease']} leased conns"
            )

    def test_no_lease_leak_over_200_requests(self, s4_client):
        client, stats = s4_client
        for _ in range(200):
            assert client.get("/api/graph/neighbors/HDFC Bank").status_code == 200
        assert stats["lease"] == 200
        assert stats["closed_lease"] == stats["lease"], "teardown must close every leased conn"


# ----- S5/S6: generation-keyed header memos (sql_read_path_followups_2026_12_12) ----- #


class TestS5S6HeaderMemos:
    """S5/S6 (sql_read_path_followups_2026_12_12): the suggestions projection
    and the stats header are pure functions of the store + request params,
    so both are memoized keyed on the generation stamp + params with a short
    TTL backstop, and cleared by _reset_graph_connection() (the primitive
    the POST /api/graph/refresh route invokes — so a refresh invalidates).
    Acceptance item 5: a memo hit returns a payload equal to the uncached
    one; a refresh request invalidates; the TTL expires."""

    @staticmethod
    def _fake_suggestions(monkeypatch):
        import helpers.graph.suggest_relations as sr

        calls = {"n": 0}

        class FakeSuggestion:
            source, target = "CEAT", "Apollo Tyres"
            score, method, edition = 0.61, "jaccard", "link-prediction/jaccard/x"

        def fake_suggest(con, **kw):
            calls["n"] += 1
            return [FakeSuggestion()]

        monkeypatch.setattr(sr, "suggest_relations", fake_suggest)
        monkeypatch.setattr(A, "get_graph_connection", lambda: object())
        return calls

    @staticmethod
    def _counting_stats_header(monkeypatch):
        calls = {"n": 0}
        real = A._compute_stats_header

        def counting(conn):
            calls["n"] += 1
            return real(conn)

        monkeypatch.setattr(A, "_compute_stats_header", counting)
        return calls

    def test_s5_memo_hit_and_param_isolation(self, unit_client, monkeypatch):
        calls = self._fake_suggestions(monkeypatch)
        r1 = unit_client.get("/api/graph/suggestions?top=5")
        r2 = unit_client.get("/api/graph/suggestions?top=5")
        assert r1.status_code == r2.status_code == 200
        assert calls["n"] == 1, "the second identical request must be a memo hit"
        assert r1.data == r2.data, "a memo hit returns the uncached payload"
        r3 = unit_client.get("/api/graph/suggestions?top=7")
        assert r3.status_code == 200
        assert calls["n"] == 2, "different params are a different memo key"

    def test_s5_refresh_invalidates(self, unit_client, monkeypatch):
        calls = self._fake_suggestions(monkeypatch)
        assert unit_client.get("/api/graph/suggestions?top=5").status_code == 200
        assert calls["n"] == 1
        r = unit_client.post("/api/graph/refresh")
        assert r.status_code == 200, r.get_json()
        assert unit_client.get("/api/graph/suggestions?top=5").status_code == 200
        assert calls["n"] == 2, "a refresh request must invalidate the memo"

    def test_s6_memo_hit_payload_equal(self, unit_client, monkeypatch):
        calls = self._counting_stats_header(monkeypatch)
        r1 = unit_client.get("/api/graph/stats")
        r2 = unit_client.get("/api/graph/stats")
        assert r1.status_code == r2.status_code == 200
        assert calls["n"] == 1, "the second request must be a memo hit"
        assert r1.data == r2.data, "a memo hit returns the uncached payload"

    def test_s6_ttl_expires(self, unit_client, monkeypatch):
        monkeypatch.setattr(A, "_HEADER_MEMO_TTL_S", 30.0)

        # Drive the clock the route reads (app.py's `time`) instead of
        # sleeping: a fixture request can easily outlast a sub-second TTL,
        # so wall-clock gaps are not deterministic here.
        class _Clock:
            def __init__(self, mod):
                self._mod = mod
                self.offset = 0.0

            def monotonic(self):
                return self._mod.monotonic() + self.offset

            def __getattr__(self, name):
                return getattr(self._mod, name)

        clock = _Clock(time)
        monkeypatch.setattr(A, "time", clock)
        calls = self._counting_stats_header(monkeypatch)
        assert unit_client.get("/api/graph/stats").status_code == 200
        assert calls["n"] == 1
        assert unit_client.get("/api/graph/stats").status_code == 200
        assert calls["n"] == 1, "inside the TTL the entry stays a hit"
        clock.offset = 31.0
        assert unit_client.get("/api/graph/stats").status_code == 200
        assert calls["n"] == 2, "past the TTL the entry expires and recomputes"

    def test_s6_refresh_invalidates(self, unit_client, monkeypatch):
        calls = self._counting_stats_header(monkeypatch)
        assert unit_client.get("/api/graph/stats").status_code == 200
        assert calls["n"] == 1
        r = unit_client.post("/api/graph/refresh")
        assert r.status_code == 200, r.get_json()
        assert unit_client.get("/api/graph/stats").status_code == 200
        assert calls["n"] == 2, "a refresh request must invalidate the memo"


# ----- /api/graph/personalized-pagerank request memo ---------------------- #
# (index_and_read_path_reclaim_2026_12_15 S2)


class TestPersonalizedPagerankMemo:
    """Repeat requests answer from the generation-keyed memo; every axis
    that can change the result forces a recompute; the LRU cap evicts."""

    RESULT = {"Zeta Corp": 0.4, "Alpha Corp": 1.0, "Mid Corp": 0.5}

    @pytest.fixture(autouse=True)
    def _memo_env(self, monkeypatch):
        self.calls: list[dict] = []
        self.generation = "g1"
        monkeypatch.setattr(A, "_PPR_RESULT_MEMO", OrderedDict())
        monkeypatch.setattr(A, "_PPR_RESULT_MEMO_MAX", 2)
        monkeypatch.setattr(A, "_memo_generation", lambda con: self.generation)
        import helpers.graph.algorithms as alg

        def fake_compute(metric, **kwargs):
            assert metric == "pagerank_personalized"
            self.calls.append(kwargs)
            return dict(self.RESULT)

        monkeypatch.setattr(alg, "compute", fake_compute)
        yield

    def _get(self, client, seed="A", query=""):
        r = client.get(f"/api/graph/personalized-pagerank?seed={seed}{query}")
        assert r.status_code == 200, (seed, query, r.get_data(as_text=True)[:300])
        return r

    def test_repeat_answers_from_the_memo(self, unit_client):
        r1 = self._get(unit_client).get_json()
        r2 = self._get(unit_client).get_json()
        assert r1["source"] == "compute" and r2["source"] == "memo"
        assert set(r1) == {"seed", "alpha", "sector", "source", "n", "results"}
        assert r1["results"] == r2["results"] and r1["n"] == r2["n"] == 3
        assert len(self.calls) == 1

    def test_result_axes_recompute_and_rehit(self, unit_client):
        assert self._get(unit_client, query="&alpha=0.85").get_json()["source"] == "compute"
        assert self._get(unit_client, query="&alpha=0.9").get_json()["source"] == "compute"
        assert self._get(unit_client, query="&alpha=0.85").get_json()["source"] == "memo"
        assert self._get(unit_client, query="&sector=1").get_json()["source"] == "compute"
        assert self._get(unit_client, query="&sector=1").get_json()["source"] == "memo"
        assert len(self.calls) == 3
        assert [c["alpha"] for c in self.calls] == [0.85, 0.9, 0.85]
        assert [c["sector_scope"] for c in self.calls] == [False, False, True]

    def test_generation_bump_forces_recompute(self, unit_client):
        assert self._get(unit_client).get_json()["source"] == "compute"
        assert self._get(unit_client).get_json()["source"] == "memo"
        self.generation = "g2"
        r3 = self._get(unit_client).get_json()
        assert r3["source"] == "compute"
        assert len(self.calls) == 2

    def test_missing_generation_never_caches(self, unit_client):
        self.generation = None
        assert self._get(unit_client).get_json()["source"] == "compute"
        assert self._get(unit_client).get_json()["source"] == "compute"
        assert len(self.calls) == 2
        assert len(A._PPR_RESULT_MEMO) == 0

    def test_lru_cap_evicts_oldest(self, unit_client):
        for seed in ("A", "B", "C"):
            assert self._get(unit_client, seed=seed).get_json()["source"] == "compute"
        assert len(A._PPR_RESULT_MEMO) == 2
        # A was the oldest entry: evicted by the cap of 2.
        assert self._get(unit_client, seed="A").get_json()["source"] == "compute"
        assert len(self.calls) == 4

    def test_top_slices_share_one_cached_entry(self, unit_client):
        r1 = self._get(unit_client, query="&top=1").get_json()
        r2 = self._get(unit_client, query="&top=3").get_json()
        assert r1["source"] == "compute" and r2["source"] == "memo"
        assert r1["results"][0] == r2["results"][0]
        assert r1["n"] == r2["n"] == 3 and len(r2["results"]) == 3
        assert len(self.calls) == 1
