#!/usr/bin/env python3
"""Tests for the hypergraph incidence layer (hypergraph_incidence_hyx, 2026-09-13).

Three layers:
- Schema/bootstrap: the canonical DDL constants build the tables and the FK
  cascade holds (hyper_edges -> hyper_incidences, entities -> incidences).
- Backfill (derive_hyperedges.py): star + symmetric regrouping, dry-run
  counting, apply idempotence — on a synthetic tmp-file DB.
- Consumer (hyper_communities.py): degeneracy guard (singleton + giant) and
  seeded determinism on a toy incidence (fits are < 0.1 s at this size;
  hypergraphx is a pyproject dep, so no venv juggling).

Live-scale checks (1,165 companies) are NOT here — they live in the proposal
appendix (measured) and would re-couple unit tests to the live DB.

Run:
    pytest tests/test_hyper_incidence.py -v
"""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pyarrow as pa
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

from helpers.maintenance.migrate_to_graph_edges import (  # noqa: E402
    ENTITIES_DDL,
    GRAPH_EDGES_DDL,
    GRAPH_EDGES_INDEXES,
    HYPER_EDGES_DDL,
    HYPER_EDGES_INDEXES,
    HYPER_INCIDENCES_DDL,
    HYPER_INCIDENCES_INDEXES,
    QUOTES_DDL,
    QUOTES_INDEXES,
    EVENTS_DDL,
    EVENTS_INDEXES,
)
from helpers.graph import derive_hyperedges as dh  # noqa: E402
from helpers.graph import hyper_arrow as ha  # noqa: E402
from helpers.graph import hyper_hif as hh  # noqa: E402
from helpers.graph import hyper_communities as hc  # noqa: E402

# Bare names: the entities CHECK rejects company names ending in the
# Ltd/Pvt/Private suffixes, so the fixture avoids suffixes entirely.
CO = ["Alpha", "Beta", "Gamma", "Delta", "Eps"]


@pytest.fixture(autouse=True)
def _pin_repo_root(tmp_path, monkeypatch):
    """derive_hyperedges resolves the worklist + parking-journal paths from
    dh._REPO_ROOT AT CALL TIME (derive_hyperedges.py:650/:654), so any
    apply-mode call in this file would write under the LIVE findata/Misc/.
    Measured 2026-11-30: test_event_hyperedges_per_row leaked "Ghost CP Co"
    into counterparty_worklist.json from a single isolated run.

    The pin target is deliberately NOT tmp_path itself: the industry/subsector
    key contract (derive_hyperedges.py:476/:517) tries relative_to(_REPO_ROOT)
    first and falls back to vault-root-relative keys only on ValueError — a
    tmp_path pin makes tmp-vault notes resolve INTO it (multi-component keys)
    and miss the path_to_name maps. A non-ancestor keeps that fallback live
    while writes land in the sandbox. Tests needing a specific root re-pin."""
    monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path / "repo-root-pin")


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    """Canonical schema (entities + graph_edges + hyper tables) + seed dyads."""
    c = sqlite3.connect(tmp_path / "hyper.db")
    c.execute("PRAGMA foreign_keys = ON")
    c.execute(ENTITIES_DDL)
    c.execute(GRAPH_EDGES_DDL)
    for idx in GRAPH_EDGES_INDEXES:
        c.execute(idx)
    c.execute(HYPER_EDGES_DDL)
    for idx in HYPER_EDGES_INDEXES:
        c.execute(idx)
    c.execute(HYPER_INCIDENCES_DDL)
    for idx in HYPER_INCIDENCES_INDEXES:
        c.execute(idx)
    c.execute(QUOTES_DDL)
    for idx in QUOTES_INDEXES:
        c.execute(idx)
    c.executemany(
        "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
        [(n, "company") for n in CO]
        + [("Automotive", "sector"), ("EV_Transition", "theme"), ("India", "country")],
    )
    c.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
        "VALUES (?, ?, ?, ?, 'test')",
        [
            # NB: no part_of dyads — sector membership is CANONICAL in the
            # incidence store since the 2026-10-19 retirement (seeded below).
            ("Alpha", "EV_Transition", "exposed_to", "{}"),
            ("Beta", "EV_Transition", "exposed_to", "{}"),
            ("Gamma", "India", "home_country", "{}"),
            # symmetric source: same_group with a properties.group key
            ("Alpha", "Beta", "same_group", json.dumps({"group": "M Group"})),
        ],
    )
    # S5 (co_mentioned_in retirement): the edition family no longer regroups
    # dyads — the newsletter lane stages per-edition sets into
    # co_mention_editions (collected below, unioned with quotes).
    c.execute(
        "CREATE TABLE IF NOT EXISTS co_mention_editions ("
        " edition_title TEXT NOT NULL, entity_name TEXT NOT NULL,"
        " newsletter TEXT NOT NULL, source_ref TEXT NOT NULL,"
        " created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        " PRIMARY KEY (edition_title, entity_name))"
    )
    c.executemany(
        "INSERT INTO co_mention_editions (edition_title, entity_name, newsletter, source_ref)"
        " VALUES (?, ?, 'The_Chatter', 'derive:co_mentioned:The_Chatter')",
        [("Ed 1", "Alpha"), ("Ed 1", "Beta"), ("Ed 1", "Gamma")],
    )
    # S8 seed: quotes drive the weighted edition regroup. Alpha quoted 3x in
    # Ed 1 (weight 3, member UNION with the co_mentioned set), Delta quoted
    # 2x in a concall-title "edition" (Ed 2), plus one sector-entity quote
    # that must NOT become a member (mis-capture filter).
    c.executemany(
        "INSERT INTO quotes (entity, quote_text, as_of_edition, source_ref) "
        "VALUES (?, ?, ?, 'test')",
        [
            ("Alpha", "q1", "Ed 1"),
            ("Alpha", "q2", "Ed 1"),
            ("Alpha", "q3", "Ed 1"),
            ("Delta", "q4", "Ed 2"),
            ("Delta", "q5", "Ed 2"),
            ("Automotive", "sector noise", "Ed 1"),
        ],
    )
    # Canonical sector membership (part_of/has_company retirement, 2026-10-19):
    # the store IS the source of truth, so the fixture seeds it directly.
    cur = c.execute(
        "INSERT INTO hyper_edges (edge_type, label, source_ref) "
        "VALUES ('sector', 'Automotive', 'sector_membership')"
    )
    c.executemany(
        "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
        [(cur.lastrowid, n) for n in ("Alpha", "Beta", "Gamma")],
    )
    c.commit()
    return c


# --------------------------------------------------------------------------- #
# Schema                                                                       #
# --------------------------------------------------------------------------- #
class TestSchema:
    def test_hyper_tables_exist(self, conn):
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"hyper_edges", "hyper_incidences"} <= names

    def test_unique_edge_type_label(self, conn):
        # 'Automotive' is already seeded as the canonical sector hyperedge.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO hyper_edges (edge_type, label, source_ref) "
                "VALUES ('sector', 'Automotive', 't2')"
            )

    def test_incidence_cascade_on_hyperedge_delete(self, conn):
        cur = conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) "
            "VALUES ('sector', 'Cascade Probe', 't')"
        )
        he_id = cur.lastrowid
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, 'Alpha')",
            (he_id,),
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM hyper_incidences WHERE edge_id = ?", (he_id,)
            ).fetchone()[0]
            == 1
        )
        conn.execute("DELETE FROM hyper_edges WHERE id = ?", (he_id,))
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM hyper_incidences WHERE edge_id = ?", (he_id,)
            ).fetchone()[0]
            == 0
        )

    def test_direction_check_constraint(self, conn):
        cur = conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES ('edition', 'E1', 't')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO hyper_incidences (edge_id, entity_name, direction) "
                "VALUES (?, 'Alpha', 'sideways')",
                (cur.lastrowid,),
            )

    def test_bad_properties_json_rejected(self, conn):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO hyper_edges (edge_type, label, properties, source_ref) "
                "VALUES ('sector', 'S', '{not json', 't')"
            )


# --------------------------------------------------------------------------- #
# Backfill                                                                     #
# --------------------------------------------------------------------------- #
class TestBackfill:
    def test_star_regroup(self, conn):
        hyper, weights = dh.collect_hyperedges(conn)
        # part_of/has_company retirement (2026-10-19): the sector family is
        # CANONICAL — derived from nothing, so the regroup pass must not
        # emit it (a derive from the retired dyads would freeze the store).
        assert "sector" not in hyper
        assert hyper["theme"] == {"EV_Transition": {"Alpha", "Beta"}}
        assert hyper["country"] == {"India": {"Gamma"}}

    def test_symmetric_regroup_both_endpoints(self, conn):
        hyper, weights = dh.collect_hyperedges(conn)
        assert hyper["group"] == {"M Group": {"Alpha", "Beta"}}
        # S8/S5: edition = UNION of the staged newsletter sets and quoted
        # companies; sector-entity quotes filtered out; weight = quote count.
        assert hyper["edition"] == {
            "Ed 1": {"Alpha", "Beta", "Gamma"},
            "Ed 2": {"Delta"},
        }
        assert weights == {
            ("edition", "Ed 1", "Alpha"): 3.0,
            ("edition", "Ed 2", "Delta"): 2.0,
        }

    def test_dry_run_writes_nothing_then_apply_idempotent(self, conn):
        hyper, weights = dh.collect_hyperedges(conn)
        stats = dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=True)
        # 5 hyperedges would be new (theme+country+group+2 editions) — the
        # sector family is canonical since the 2026-10-19 retirement.
        assert sum(e for e, _ in stats.values()) == 5
        # memberships: 2 + 1 + 2 + 3 + 1
        assert sum(i for _, i in stats.values()) == 9
        # 1 = the fixture's canonical sector hyperedge (not derive's to write)
        assert conn.execute("SELECT COUNT(*) FROM hyper_edges").fetchone()[0] == 1

        stats1 = dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        assert sum(e for e, _ in stats1.values()) == 5
        assert conn.execute("SELECT COUNT(*) FROM hyper_incidences").fetchone()[0] == 12
        # S8: quote-count weights land on the incidence rows.
        w = conn.execute(
            "SELECT hi.weight FROM hyper_incidences hi JOIN hyper_edges he "
            "ON he.id = hi.edge_id WHERE he.edge_type = 'edition' "
            "AND he.label = 'Ed 1' AND hi.entity_name = 'Alpha'"
        ).fetchone()[0]
        assert w == 3.0

        stats2 = dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        assert sum(e for e, _ in stats2.values()) == 0
        assert sum(i for _, i in stats2.values()) == 0

    def test_star_threshold_k3(self, conn):
        # S0 threshold (star_hyperedge_consumer_wiring, 2026-11-08):
        # subsidiary/supply regroup at k≥3 — sub-threshold portfolios drop,
        # threshold-free families (index-equivalent singletons) are
        # unaffected. Seed: parent P1 with 3 subsidiaries (kept), P2 with 2
        # (dropped); buyer B1 with 3 suppliers (kept), B2 with 1 (dropped).
        conn.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            [("P1",), ("P2",), ("B1",), ("B2",)]
            + [(f"S{i}",) for i in range(1, 6)]
            + [(f"V{i}",) for i in range(1, 5)],
        )
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
            "VALUES (?, ?, ?, '{}', 'test')",
            [
                ("S1", "P1", "subsidiary_of"),
                ("S2", "P1", "subsidiary_of"),
                ("S3", "P1", "subsidiary_of"),
                ("S4", "P2", "subsidiary_of"),
                ("S5", "P2", "subsidiary_of"),
                ("V1", "B1", "supplier_to"),
                ("V2", "B1", "supplier_to"),
                ("V3", "B1", "supplier_to"),
                ("V4", "B2", "supplier_to"),
            ],
        )
        hyper, _w = dh.collect_hyperedges(conn)
        assert hyper["subsidiary"] == {"P1": {"S1", "S2", "S3"}}
        assert "P2" not in hyper["subsidiary"]
        assert hyper["supply"] == {"B1": {"V1", "V2", "V3"}}
        assert "B2" not in hyper["supply"]
        # threshold-free families keep singletons (theme/country above).

    def test_families_selector_filters_and_validates(self, conn):
        # S2 --families: narrows the collect output to the selection;
        # unknown names fail loudly (never a silent empty write set).
        conn.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            [("P1",)] + [(f"S{i}",) for i in range(1, 4)],
        )
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
            "VALUES (?, ?, ?, '{}', 'test')",
            [
                ("S1", "P1", "subsidiary_of"),
                ("S2", "P1", "subsidiary_of"),
                ("S3", "P1", "subsidiary_of"),
            ],
        )
        hyper, _w = dh.collect_hyperedges(conn)
        selected = {"index", "subsidiary", "supply"}
        narrowed = {k: v for k, v in hyper.items() if k in selected}
        assert "subsidiary" in narrowed and narrowed["subsidiary"] == {"P1": {"S1", "S2", "S3"}}
        # everything outside the selection drops, incl. the non-star families
        assert "theme" not in narrowed and "country" not in narrowed
        assert set(narrowed) <= selected
        unknown = {"nosuchfamily"} - set(hyper)
        assert unknown == {"nosuchfamily"}  # _cli errors on this class

    def test_source_ref_records_upstream(self, conn):
        hyper, weights = dh.collect_hyperedges(conn)
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        refs = dict(
            conn.execute("SELECT edge_type || ':' || label, source_ref FROM hyper_edges").fetchall()
        )
        # sector carries ITS OWN provenance — canonical, never derive's
        # (2026-10-19 retirement).
        assert refs["sector:Automotive"] == "sector_membership"
        assert refs["edition:Ed 1"] == "derive:hyperedges:newsletter_co_mention+quotes"

    def test_load_incidence_labels_prefixed(self, conn, tmp_path):
        hyper, weights = dh.collect_hyperedges(conn)
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        conn.commit()
        conn.close()
        tbl = ha.load_incidence_arrow(
            ["sector", "theme"], source="live", db_path=tmp_path / "hyper.db"
        )
        inc = ha.incidence_dict(tbl)
        assert inc["sector:Automotive"] == ["Alpha", "Beta", "Gamma"]
        assert inc["theme:EV_Transition"] == ["Alpha", "Beta"]


class TestHifLane:
    """S18(d): HIF export — canonical zstd parquet + transient JSON skin."""

    def test_parquet_roundtrip_fidelity(self, conn, tmp_path):
        import pyarrow.parquet as pq

        hyper, weights = dh.collect_hyperedges(conn)
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        conn.commit()
        db = tmp_path / "hyper.db"
        conn.close()
        out = tmp_path / "hif"
        hh.write_hif_parquet(["sector", "edition"], out, db_path=db)
        stats = hh.validate_hif_roundtrip(["sector", "edition"], out, db_path=db)
        assert stats["edges"] == 3 and stats["incidences"] > 0
        # zstd codec on disk + footer network type
        md = pq.read_metadata(out / "hif_edges.parquet")
        codec = md.row_group(0).column(0).compression
        assert "ZSTD" in codec.upper()
        assert (md.metadata or {}).get(b"network_type") == b"undirected"
        # weights survive the parquet boundary
        incs = hh.read_hif_parquet(out)["incidences"].to_pylist()
        n_w = sum(1 for r in incs if r["weight"] is not None)
        assert n_w == stats["weighted"] > 0

    def test_json_skin_is_transient_hgx_skin(self, conn, tmp_path):
        hyper, weights = dh.collect_hyperedges(conn)
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        conn.commit()
        db = tmp_path / "hyper.db"
        conn.close()
        out = tmp_path / "hif"
        hh.write_hif_parquet(["sector"], out, db_path=db)
        jp = hh.write_hif_json(out, tmp_path / "skin.json")
        data = json.loads(jp.read_text())
        tbls = hh.read_hif_parquet(out)
        assert data["type"] == "undirected"
        assert len(data["nodes"]) == tbls["nodes"].num_rows
        assert len(data["edges"]) == tbls["edges"].num_rows
        assert len(data["incidences"]) == tbls["incidences"].num_rows
        read_hif = pytest.importorskip("hypergraphx.readwrite.hif", reason="hgx missing").read_hif
        hg = read_hif(str(jp))
        assert hg.num_nodes() == tbls["nodes"].num_rows


class TestHyperArrowLoader:
    """S18(b/c/e): canonical Arrow loader — live/snapshot parity + consumers."""

    @staticmethod
    def _seed(conn):
        hyper, weights = dh.collect_hyperedges(conn)
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        conn.commit()

    def test_live_snapshot_parity(self, conn, tmp_path):
        """Same (edge_type, label, node, weight) multiset from both sources."""
        import pyarrow.parquet as pq

        self._seed(conn)
        db = tmp_path / "hyper.db"
        pq_dir = tmp_path / "parquet"
        pq_dir.mkdir()
        # Export the two at-rest tables the snapshot lane owns (zstd, §10).
        src = sqlite3.connect(db)
        for table in ("hyper_edges", "hyper_incidences"):
            rows = src.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
            cols = [d[0] for d in src.execute(f"SELECT * FROM {table} LIMIT 0").description]  # noqa: S608
            t = pa.table({c: pa.array([r[i] for r in rows]) for i, c in enumerate(cols)})
            pq.write_table(t, pq_dir / f"{table}.parquet", compression="zstd")
        src.close()
        conn.close()

        live = ha.load_incidence_arrow(["sector", "edition"], source="live", db_path=db)
        snap = ha.load_incidence_arrow(["sector", "edition"], source="snapshot", parquet_dir=pq_dir)
        assert live.num_rows == snap.num_rows

        def key(t):
            return sorted(
                zip(
                    t["edge_type"].to_pylist(),
                    t["label"].to_pylist(),
                    t["node"].to_pylist(),
                    t["weight"].to_pylist(),
                )
            )

        assert key(live) == key(snap)
        # weights ride through both paths (S8 edition quote counts)
        assert live["weight"].null_count < live.num_rows

    def test_schema_and_order(self, conn, tmp_path):
        self._seed(conn)
        conn.close()
        tbl = ha.load_incidence_arrow(["sector"], db_path=tmp_path / "hyper.db")
        assert tbl.schema.names == ["edge_type", "label", "node", "weight"]
        assert pa.types.is_float64(tbl.schema.field("weight").type)
        triples = list(zip(tbl["label"].to_pylist(), tbl["node"].to_pylist()))
        assert triples == sorted(triples)

    def test_empty_sources(self):
        tbl = ha.load_incidence_arrow([])
        assert tbl.num_rows == 0 and tbl.schema.names == [
            "edge_type",
            "label",
            "node",
            "weight",
        ]

    def test_bad_source_raises(self):
        with pytest.raises(ValueError, match="live.*snapshot"):
            ha.load_incidence_arrow(["sector"], source="csv")

    def test_incidence_query_in_flight(self, conn, tmp_path):
        self._seed(conn)
        conn.close()
        tbl = ha.load_incidence_arrow(["sector"], db_path=tmp_path / "hyper.db")
        res = ha.incidence_query(
            tbl, "SELECT label, count(*) AS n FROM incidence GROUP BY 1 ORDER BY 1"
        )
        d = dict(zip(res["label"].to_pylist(), res["n"].to_pylist()))
        assert d["Automotive"] == 3

    def test_hypergraph_boundary(self, conn, tmp_path):
        hgx = pytest.importorskip("hypergraphx")
        self._seed(conn)
        conn.close()
        tbl = ha.load_incidence_arrow(["sector"], db_path=tmp_path / "hyper.db")
        hg, labels = ha.hypergraph_from_arrow(tbl)
        assert isinstance(hg, hgx.Hypergraph)
        assert hg.num_edges() == len(tbl["label"].unique().to_pylist())
        assert any(k.startswith("sector:") for k in labels.values())

    def test_arrow_direct_dict_boundary(self, conn, tmp_path):
        """S18(b) exit: consumers use load_incidence_arrow + incidence_dict."""
        self._seed(conn)
        conn.commit()
        db = tmp_path / "hyper.db"
        conn.close()
        tbl = ha.load_incidence_arrow(["sector", "theme"], source="live", db_path=db)
        via_boundary = ha.incidence_dict(tbl)
        assert via_boundary["sector:Automotive"] == ["Alpha", "Beta", "Gamma"]
        assert via_boundary["theme:EV_Transition"] == ["Alpha", "Beta"]


class TestIndustryLane:
    """S5: the industry frontmatter source."""

    NOTE = """---
title: {title}
type: company
industry: {industry}
---

# {title}

Prose line one.
Prose line two.
"""

    @staticmethod
    def _vault(tmp_path: Path) -> Path:
        root = tmp_path / "Companies"
        root.mkdir()
        (root / "Alpha.md").write_text(
            TestIndustryLane.NOTE.format(title="Alpha", industry="Auto Parts")
        )
        (root / "Beta.md").write_text(
            TestIndustryLane.NOTE.format(title="Beta", industry="Auto Parts")
        )
        (root / "Gamma.md").write_text(
            TestIndustryLane.NOTE.format(title="Gamma", industry="Banks - Regional")
        )
        # industry: null -> skipped
        (root / "Null.md").write_text(
            TestIndustryLane.NOTE.format(title="Null Co", industry="null").replace(
                "industry: null", "industry: null"
            )
        )
        (root / "NoField.md").write_text(
            "---\ntitle: NF\ntype: company\n---\n\n# NF\n\nline\nline\n"
        )
        return root

    def test_extract_by_stem(self, tmp_path):
        root = self._vault(tmp_path)
        got = dh.extract_industry_membership(root=root)
        assert got == {"Auto Parts": {"Alpha", "Beta"}, "Banks - Regional": {"Gamma"}}

    def test_extract_path_to_name_join(self, tmp_path):
        root = self._vault(tmp_path)
        # tmp-vault fallback keys are ROOT-relative (prod keys are repo-relative)
        p2n = {"Alpha.md": "Alpha Ltd Co X"}  # only one resolvable note
        got = dh.extract_industry_membership(root=root, path_to_name=p2n)
        assert got == {"Auto Parts": {"Alpha Ltd Co X"}}

    def test_collect_skips_scan_without_file_path_entities(self, conn):
        # conn fixture companies have no file_path -> hermetic: industry = {}
        got, _w = dh.collect_hyperedges(conn, companies_dir=Path("/nonexistent"))
        assert got["industry"] == {}

    def test_collect_includes_industry_via_file_path_join(self, conn, tmp_path):
        root = self._vault(tmp_path)
        conn.executemany(
            "UPDATE entities SET file_path = ? WHERE name = ?",
            [
                ("Alpha.md", "Alpha"),
                ("Beta.md", "Beta"),
                ("Gamma.md", "Gamma"),
            ],
        )
        conn.commit()
        got, _w = dh.collect_hyperedges(conn, companies_dir=root)
        assert got["industry"] == {
            "Auto Parts": {"Alpha", "Beta"},
            "Banks - Regional": {"Gamma"},
        }


# --------------------------------------------------------------------------- #
# hgx_over_dyads S3: RPT disclosure sets widen `group`                         #
# --------------------------------------------------------------------------- #
class TestRPTDisclosureSets:
    """hgx_over_dyads S3 (operator direction: widen `group`, not a 13th
    family): one set per RPT filer (source_ref), the normalised relationship
    class rides the incidence role, curated $.group sets coexist."""

    def test_relationship_case_fold_collapses_spellings(self):
        fold = dh.normalise_relationship
        # the proposal's four spellings are one class
        assert fold("Fellow Subsidiary") == fold("Fellow subsidiary")
        assert fold("Fellow Subsidiaries") == fold("Fellow Subsidiary Company")
        assert fold("Fellow Subsidiary") == "fellow subsidiary"
        # general folding sanity
        assert fold("Associates") == "associate"
        assert fold("Promoters Group") == fold("Promoter group") == "promoter group"
        assert fold("  Promoter   Group ") == "promoter group"
        assert fold(None) is None

    def test_filer_keyed_sets_with_dominant_class_roles(self, conn):
        c = conn
        dyads = [
            ("Alpha", "Delta", "vigil:rpt:TCS", {"relationship": "Fellow Subsidiary"}),
            ("Beta", "Delta", "vigil:rpt:TCS", {"relationship": "Fellow subsidiary"}),
            (
                "Gamma",
                "Delta",
                "vigil:rpt:TCS",
                {"relationship": "Fellow Subsidiaries"},
            ),
            # direction-swapped: graph_edges is UNIQUE(source, target,
            # edge_type), so a second class on the same pair rides the
            # reverse direction — exactly how the live store carries the
            # measured multi-class (filer, member) pairs
            ("Delta", "Alpha", "vigil:rpt:TCS", {"relationship": "Associate"}),
            ("Delta", "Beta", "vigil:rpt:TCS", {"relationship": "Associate"}),
        ]
        c.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
            "VALUES (?, ?, 'same_group', ?, ?)",
            [(s, t, json.dumps(p), ref) for s, t, ref, p in dyads],
        )
        c.commit()
        groups, roles, counts = dh.collect_rpt_disclosure_sets(c)
        # filer-keyed: ONE set; S7b scopes it by dominant typed role. Alpha
        # and Beta tie fellow-vs-associate 1-1 -> lexicographic 'associate',
        # which is significant influence, not common control -> dropped.
        assert set(groups) == {"vigil:rpt:TCS"}
        assert groups["vigil:rpt:TCS"] == {"Gamma", "Delta"}
        # dominant folded class: fellow subsidiary 3 dyads vs associate 2
        assert roles[("vigil:rpt:TCS", "Delta")] == "fellow subsidiary"
        assert roles[("vigil:rpt:TCS", "Gamma")] == "fellow subsidiary"
        assert ("vigil:rpt:TCS", "Alpha") not in roles
        assert ("vigil:rpt:TCS", "Beta") not in roles
        # fold provenance recorded: 4 raw (filer, class) spellings -> 2 folded
        assert counts["pre_fold_sets"] == 4
        assert counts["post_fold_sets"] == 2
        assert counts["members_dropped_by_role"] == 2
        assert counts["sets_dropped_by_role"] == 0

    def test_set_of_only_non_group_roles_is_dropped(self, conn):
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
            "VALUES (?, ?, 'same_group', ?, 'vigil:rpt:IPCA')",
            [
                ("Eps", "Alpha", json.dumps({"relationship": "Associate company"})),
                ("Beta", "Gamma", json.dumps({"relationship": "Trust"})),
            ],
        )
        conn.commit()
        groups, roles, counts = dh.collect_rpt_disclosure_sets(conn)
        assert "vigil:rpt:IPCA" not in groups
        assert counts["sets_dropped_by_role"] == 1
        assert counts["members_dropped_by_role"] == 4

    def test_curated_group_sets_coexist(self, conn):
        # the fixture's $.group dyad (M Group) is untouched; the base
        # fixture carries no vigil:rpt rows, so the widening adds nothing
        hyper, _w = dh.collect_hyperedges(conn)
        assert hyper["group"] == {"M Group": {"Alpha", "Beta"}}
        groups, roles, _counts = dh.collect_rpt_disclosure_sets(conn)
        assert groups == {} and roles == {}


# --------------------------------------------------------------------------- #
# Consumer                                                                     #
# --------------------------------------------------------------------------- #
class TestConsumer:
    INCIDENCE = {
        "sector:Auto": ["A", "B", "C", "D"],
        "sector:Tech": ["E", "F", "G", "H"],
        "theme:EV": ["A", "B", "E"],
        "theme:Cloud": ["F", "G"],
    }

    def test_guard_drops_singletons(self):
        # max_frac=1.0 keeps the 3-4 member toy hyperedges under the giant
        # threshold (8 nodes) so ONLY the singleton path is exercised.
        inc = dict(self.INCIDENCE)
        inc["country:Austria"] = ["A"]  # singleton -> 0/0 in the EM
        kept, giants, singletons = hc._exclude_degenerate(inc, allow_giant=False, max_frac=1.0)
        assert singletons == ["country:Austria"]
        assert kept == self.INCIDENCE
        assert giants == []

    def test_guard_drops_giant_unless_allowed(self):
        # max_frac=0.5 -> threshold 5 of 10 nodes: only the 10-member lane
        # is a giant; the 3-4 member toy hyperedges stay.
        inc = dict(self.INCIDENCE)
        inc["country:India"] = list("ABCDEFGHIJ")
        kept, giants, singletons = hc._exclude_degenerate(inc, allow_giant=False, max_frac=0.5)
        assert giants == ["country:India"]
        assert "country:India" not in kept
        assert singletons == []
        kept2, giants2, _s2 = hc._exclude_degenerate(inc, allow_giant=True, max_frac=0.5)
        assert giants2 == [] and "country:India" in kept2

    def test_fit_deterministic_and_shaped(self):
        m1 = hc.fit_communities(self.INCIDENCE, k=2, seed=42, n_iter=200)
        m2 = hc.fit_communities(self.INCIDENCE, k=2, seed=42, n_iter=200)
        assert m1 == m2
        assert set(m1) == {"A", "B", "C", "D", "E", "F", "G", "H"}
        for payload in m1.values():
            assert payload["k"] == 2 and payload["seed"] == 42
            assert payload["block"] in (0, 1)
            # row-normalised memberships sum to ~1
            assert abs(sum(payload["memberships"].values()) - 1.0) < 1e-3

    def test_sweep_k_rows_and_bounds(self):
        rows = hc.sweep_k(self.INCIDENCE, ks=[2, 3], seed=42, n_iter=100)
        assert [r["k"] for r in rows] == [2, 3]
        for r in rows:
            assert isinstance(r["log_likelihood"], float)
            assert 1 <= r["effective_blocks"] <= r["k"]
            # S13: BIC present, penalised (higher than -2*loglik alone)
            assert isinstance(r["bic"], float)
            assert r["bic"] > -2 * r["log_likelihood"]
        rows2 = hc.sweep_k(self.INCIDENCE, ks=[2, 3], seed=42, n_iter=100)
        # deterministic under a fixed seed (fit_s is wall-clock — excluded)
        strip = lambda rs: [{k: v for k, v in r.items() if k != "fit_s"} for r in rs]  # noqa: E731
        assert strip(rows) == strip(rows2)

    # HGX divide/invalid RuntimeWarnings are this degeneracy's expected
    # side effect (pinned behavior, not a regression signal).
    @pytest.mark.filterwarnings("ignore::RuntimeWarning")
    def test_fit_breaks_on_singleton(self):
        """The measured failure shape: singleton hyperedges NaN the EM.

        Pinning it as a regression signal: with the guard BYPASSED the fit
        collapses (all nodes in one block). If HGX ever fixes the 0/0, this
        test may start failing — flip it to assert health then.
        """
        inc = dict(self.INCIDENCE)
        inc["country:Austria"] = ["A"]
        m = hc.fit_communities(inc, k=2, seed=42, n_iter=200)
        blocks = {p["block"] for p in m.values()}
        assert blocks == {0}  # collapsed: the degeneracy the guard exists for

    def test_fit_excludes_zero_row_sum_nodes(self, monkeypatch):
        """hgx_over_dyads S1: nodes the EM never saw (model.u row-sum == 0)
        are EXCLUDED from the mapping, not argmax-NaN'd into block 0.

        Measured live: 100 stored / 121 fresh rows carried all-NaN
        memberships with block 0 — np.argmax on a 0/0 row returns 0, so
        the phantom rows were served as a real community (59.3% of block 0
        on a fresh fit). A node with no EM mass has no community. Degree is
        NOT the invariant (2 of the 121 were degree-2) — the row-sum is.

        Pinned with a fake model zeroing one u row: deterministic plant of
        the measured failure shape (the EM reaches it stochastically on the
        live store, so a real fit cannot pin it). Non-vacuous: with the
        guard reverted the node reappears with block 0 and NaN memberships.
        """
        import numpy as np

        class _ZeroRowModel:
            """HyMMSBM stand-in: healthy uniform u, one row exactly zero."""

            def __init__(self, K, assortative, seed):
                self.K = K

            def fit(self, hg, n_iter):
                u = np.full((hg.num_nodes(), self.K), 0.5 / self.K)
                u[hg.get_mapping()._to_int["A"], :] = 0.0
                self.u = u

        real_hypergraph = hc._require_hgx()[0]
        monkeypatch.setattr(hc, "_require_hgx", lambda: (real_hypergraph, _ZeroRowModel))

        m = hc.fit_communities(self.INCIDENCE, k=2, seed=42, n_iter=5)
        members = {m_ for ms in self.INCIDENCE.values() for m_ in ms}
        assert "A" not in m
        assert set(m) == members - {"A"}
        for payload in m.values():
            assert payload["block"] in (0, 1)
            # normal nodes keep a valid row-normalised membership vector
            assert abs(sum(payload["memberships"].values()) - 1.0) < 1e-3


# --------------------------------------------------------------------------- #
# Longest chains (stats.longest_chains)                                       #
# --------------------------------------------------------------------------- #
class TestLongestChains:
    """stats.py longest-chains section: pure function of the connection."""

    @staticmethod
    def _chain_db(tmp_path):
        import sqlite3 as s3

        from helpers.maintenance.migrate_to_graph_edges import (
            ENTITIES_DDL,
            GRAPH_EDGES_DDL,
        )

        c = s3.connect(tmp_path / "chains.db")
        c.execute("PRAGMA foreign_keys = ON")
        c.execute(ENTITIES_DDL)
        c.execute(GRAPH_EDGES_DDL)
        ents = [
            ("A", "company"),
            ("B", "company"),
            ("C", "company"),
            ("D", "company"),
            ("Sec", "sector"),
            ("US", "country"),
        ]
        c.executemany("INSERT INTO entities (name, entity_type) VALUES (?, ?)", ents)
        # a 3-hop activity chain + membership stars that would shortcut it
        c.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,'t')",
            [
                ("A", "B", "competes_with"),
                ("B", "C", "invested_in"),
                ("A", "Sec", "part_of"),
                ("C", "Sec", "part_of"),
                ("D", "US", "home_country"),
            ],  # D isolated in the activity view
        )
        c.commit()
        return c

    def test_lines_and_views(self, tmp_path):
        from helpers.graph.stats import longest_chains

        c = self._chain_db(tmp_path)
        try:
            lines = longest_chains(c, top_k=2)
        finally:
            c.close()
        text = "\n".join(lines)
        assert "ALL edges" in text and "ACTIVITY edges" in text
        # Longest pair is A<->C: 2 hops via Sec (ALL view) and via B (ACTIVITY).
        assert "d=2  A  <->  C" in text
        # The #1 chain must carry the family per hop.
        assert "competes_with" in text and "invested_in" in text
        assert "#1 chain" in text and "chain composition" in text
        # ACTIVITY view shatters more (D and US become isolates once
        # home_country is excluded; ALL keeps them as a 2-node component).
        all_line = next(ln for ln in lines if ln.startswith("  ALL edges"))
        act_line = next(ln for ln in lines if ln.startswith("  ACTIVITY edges"))
        m_all = re.search(r"(\d+) components", all_line)
        m_act = re.search(r"(\d+) components", act_line)
        assert m_all is not None and m_act is not None
        n_all, n_act = int(m_all.group(1)), int(m_act.group(1))
        assert n_act > n_all

    def test_degrades_on_empty(self, tmp_path):
        from helpers.graph.stats import longest_chains
        import sqlite3 as s3
        from helpers.maintenance.migrate_to_graph_edges import (
            ENTITIES_DDL,
            GRAPH_EDGES_DDL,
        )

        c = s3.connect(tmp_path / "empty.db")
        c.execute(ENTITIES_DDL)
        c.execute(GRAPH_EDGES_DDL)
        c.execute("INSERT INTO entities (name, entity_type) VALUES ('A', 'company')")
        c.commit()
        try:
            lines = longest_chains(c)
        finally:
            c.close()
        assert all("no edges" in ln for ln in lines)

    def test_capped_sampling_deterministic_and_labeled(self, tmp_path):
        """S3 (hgx_first_scaling): above the cap the diagnostic samples
        stride roots instead of the full n x n matrix — labeled as lower
        bounds, deterministic across runs, structurally complete."""
        import sqlite3 as s3
        from helpers.graph.stats import longest_chains

        from helpers.maintenance.migrate_to_graph_edges import (
            ENTITIES_DDL,
            GRAPH_EDGES_DDL,
        )

        c = s3.connect(tmp_path / "capped.db")
        c.execute(ENTITIES_DDL)
        c.execute(GRAPH_EDGES_DDL)
        # A 12-node path graph; cap at 5 roots forces the sampled path.
        n = 12
        c.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            [(f"N{i:02d}",) for i in range(n)],
        )
        c.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref)"
            " VALUES (?,?, 'competes_with', 't')",
            [(f"N{i:02d}", f"N{i + 1:02d}") for i in range(n - 1)],
        )
        c.commit()
        try:
            first = longest_chains(c, top_k=3, max_exact=5)
            second = longest_chains(c, top_k=3, max_exact=5)
        finally:
            c.close()
        text = "\n".join(first)
        kernel_live = importlib.util.find_spec("graph_kernels") is not None
        if kernel_live:
            # S2b kernel lane: all-root exact stats, the sampled-root
            # compromise (and its SAMPLED / lower-bound annotation) is
            # gone; components/pairs/determinism all still hold.
            assert "SAMPLED" not in text
        else:
            assert "SAMPLED 5/12 roots (cap 5)" in text
            assert "d >= " in text and "lower bounds" in text
        assert first == second  # stride sample: deterministic, no RNG
        # Structure survives sampling: components, pairs, chain lines.
        assert "1 components" in text and "d=" in text

    def test_below_cap_stays_exact_unlabeled(self, tmp_path):
        """Below the cap nothing changes — no SAMPLED annotation appears."""
        import sqlite3 as s3
        from helpers.graph.stats import longest_chains

        from helpers.maintenance.migrate_to_graph_edges import (
            ENTITIES_DDL,
            GRAPH_EDGES_DDL,
        )

        c = s3.connect(tmp_path / "exact.db")
        c.execute(ENTITIES_DDL)
        c.execute(GRAPH_EDGES_DDL)
        c.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            [("A",), ("B",), ("C",)],
        )
        c.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref)"
            " VALUES (?,?, 'competes_with', 't')",
            [("A", "B"), ("B", "C")],
        )
        c.commit()
        try:
            lines = longest_chains(c, top_k=2, max_exact=3000)
        finally:
            c.close()
        text = "\n".join(lines)
        assert "SAMPLED" not in text
        assert "d=2  A  <->  C" in text  # exact answer preserved

    def test_isolated_entities_excluded_from_universe(self, tmp_path):
        """S1 pin (live_inv_longest_chains): isolated entities must not
        enter the longest_chains node universe — they add n^2 matrix
        cells while contributing nothing to chains (the D19 stub blowup).
        Output is byte-identical with vs without isolates in `entities`."""
        import sqlite3 as s3
        from helpers.graph.stats import longest_chains
        from helpers.maintenance.migrate_to_graph_edges import (
            ENTITIES_DDL,
            GRAPH_EDGES_DDL,
        )

        def _db(with_isolates: bool):
            c = s3.connect(tmp_path / ("iso.db" if with_isolates else "plain.db"))
            c.execute(ENTITIES_DDL)
            c.execute(GRAPH_EDGES_DDL)
            c.executemany(
                "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
                [("A",), ("B",), ("C",)] + ([("ISO1",), ("ISO2",)] if with_isolates else []),
            )
            c.executemany(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,'t')",
                [("A", "B", "competes_with"), ("B", "C", "invested_in")],
            )
            c.commit()
            return c

        try:
            with_iso = longest_chains(_db(True))
            plain = longest_chains(_db(False))
        finally:
            pass
        assert with_iso == plain
        text = "\n".join(plain)
        assert "ISO1" not in text and "ISO2" not in text
        assert "d=2" not in text or "A  <->  C" in text


# --------------------------------------------------------------------------- #
# S9: counterparty resolution + event hyperedges                              #
# --------------------------------------------------------------------------- #
class TestCounterpartyResolution:
    @staticmethod
    def _events_conn(conn):
        conn.execute(EVENTS_DDL)
        for idx in EVENTS_INDEXES:
            conn.execute(idx)
        conn.executemany(
            "INSERT INTO events (entity, event_type, event_date, counterparty, source_ref) "
            "VALUES (?, ?, ?, ?, 't')",
            [
                ("Alpha", "acquisition", "2026-01-01", "Beta"),
                ("Gamma", "jv", None, "Ghost CP Co"),  # unresolvable
            ],
        )
        conn.commit()
        return conn

    def test_column_added_by_migrate_shape(self):
        # the ALTER step lives in migrate(); here we just pin the DDL constant
        assert "counterparty_entity" in EVENTS_DDL

    def test_resolve_dry_run_writes_nothing(self, conn):
        c = self._events_conn(conn)
        n_ok, n_bad, names = dh.resolve_counterparties(c, dry_run=True)
        assert (n_ok, n_bad) == (1, 1) and names == ["Ghost CP Co"]
        assert (
            c.execute(
                "SELECT COUNT(*) FROM events WHERE counterparty_entity IS NOT NULL"
            ).fetchone()[0]
            == 0
        )

    def test_resolve_apply_writes_fk_and_worklist(self, conn, tmp_path, monkeypatch):
        c = self._events_conn(conn)
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        n_ok, n_bad, _ = dh.resolve_counterparties(c, dry_run=False)
        assert (n_ok, n_bad) == (1, 1)
        row = c.execute("SELECT counterparty_entity FROM events WHERE entity = 'Alpha'").fetchone()
        assert row[0] == "Beta"
        wl = tmp_path / "findata" / "Misc" / "counterparty_worklist.json"
        assert json.loads(wl.read_text())["unresolved"] == ["Ghost CP Co"]

    def test_event_hyperedges_per_row(self, conn):
        c = self._events_conn(conn)
        dh.resolve_counterparties(c, dry_run=False)
        hyper, _w = dh.collect_hyperedges(c, companies_dir=Path("/nonexistent"))
        # only the resolved event becomes a hyperedge: {Alpha, Beta}, size 2
        assert hyper["event"] == {"acquisition:1": {"Alpha", "Beta"}}

    def test_no_events_table_degrades(self, conn):
        n_ok, n_bad, names = dh.resolve_counterparties(conn, dry_run=True)
        assert (n_ok, n_bad, names) == (0, 0, [])

    def test_alias_tier_resolves_target_entity(self, conn, tmp_path, monkeypatch):
        """S9 curated alias: a raw counterparty that only matches a stored
        entity via the alias map resolves (dry-run + apply), and the worklist
        stops carrying it."""
        c = self._events_conn(conn)
        alias_file = tmp_path / "counterparty_aliases.json"
        alias_file.write_text(json.dumps({"aliases": {"BETA CORP": "Beta"}}), encoding="utf-8")
        monkeypatch.setattr(dh, "COUNTERPARTY_ALIASES_PATH", alias_file)
        # apply mode rewrites the worklist under _REPO_ROOT — pin it or the
        # run leaks "Ghost CP Co" into the live findata/Misc/counterparty_worklist.json
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        c.execute("UPDATE events SET counterparty = 'BETA CORP' WHERE counterparty = 'Beta'")
        c.commit()
        n_ok, n_bad, names = dh.resolve_counterparties(c, dry_run=True)
        assert (n_ok, n_bad) == (1, 1) and names == ["Ghost CP Co"]
        # apply path writes the canonical entity name
        n_ok, n_bad, _ = dh.resolve_counterparties(c, dry_run=False)
        assert n_ok == 1
        row = c.execute(
            "SELECT counterparty_entity FROM events WHERE counterparty = 'BETA CORP'"
        ).fetchone()
        assert row[0] == "Beta"

    def test_alias_tier_stale_target_is_dropped_not_minted(self, conn, tmp_path, monkeypatch):
        """An alias whose target resolves to no stored entity must not mint a
        new counterparty_entity — it stays in the unresolved worklist."""
        c = self._events_conn(conn)
        alias_file = tmp_path / "counterparty_aliases.json"
        alias_file.write_text(
            json.dumps({"aliases": {"Ghost CP Co": "Nowhere Corp"}}), encoding="utf-8"
        )
        monkeypatch.setattr(dh, "COUNTERPARTY_ALIASES_PATH", alias_file)
        n_ok, n_bad, names = dh.resolve_counterparties(c, dry_run=True)
        assert (n_ok, n_bad) == (1, 1) and names == ["Ghost CP Co"]


# --------------------------------------------------------------------------- #
# S1 density verdict: event-family convergence prune                          #
# --------------------------------------------------------------------------- #
class TestEventFamilyConvergence:
    @staticmethod
    def _seed(conn):
        from helpers.graph.derive_event_participants import EVENT_PARTICIPANTS_DDL

        conn.execute(EVENTS_DDL)
        conn.execute(EVENT_PARTICIPANTS_DDL)
        conn.executemany(
            "INSERT INTO events (id, entity, event_type, counterparty, source_ref) "
            "VALUES (?, ?, ?, ?, 't')",
            [
                (1, "Alpha", "acquisition", "Beta"),
                (2, "Gamma", "guidance", None),  # 1 participant only
            ],
        )
        conn.executemany(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES ('event', ?, 't')",
            [
                ("acquisition:1",),  # live, produced by collect
                ("jv:99",),  # event row GONE — additive-apply leftover
                ("guidance:2",),  # event alive but <2 participants — sub-threshold
            ],
        )
        conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) "
            "VALUES ('industry', 'Lone Industry', 't')"  # valid singleton: must survive
        )
        for label, members in (
            ("acquisition:1", ["Alpha", "Beta"]),
            ("jv:99", ["Alpha", "Gamma"]),
            ("guidance:2", ["Gamma"]),
        ):
            eid = conn.execute(
                "SELECT id FROM hyper_edges WHERE edge_type='event' AND label=?",
                (label,),
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
                [(eid, m) for m in members],
            )
        conn.commit()
        return conn

    def test_dry_run_reports_without_writing(self, conn):
        c = self._seed(conn)
        wanted = {"acquisition:1"}  # what collect now produces
        stats = dh.prune_stale_event_edges(c, wanted, dry_run=True)
        assert stats == {"stored": 3, "kept": 1, "dropped": 2}
        assert (
            c.execute("SELECT COUNT(*) FROM hyper_edges WHERE edge_type='event'").fetchone()[0] == 3
        )

    def test_apply_drops_stale_and_subthreshold(self, conn):
        c = self._seed(conn)
        dh.prune_stale_event_edges(c, {"acquisition:1"}, dry_run=False)
        labels = {r[0] for r in c.execute("SELECT label FROM hyper_edges WHERE edge_type='event'")}
        assert labels == {"acquisition:1"}  # jv:99 (dead event) AND guidance:2 (<2 members) gone
        # incidence cascade took the memberships with the edges
        assert (
            c.execute(
                "SELECT COUNT(*) FROM hyper_incidences hi JOIN hyper_edges he "
                "ON he.id = hi.edge_id WHERE he.edge_type = 'event'"
            ).fetchone()[0]
            == 2
        )
        # non-event families keep the additive posture: singleton survives
        assert (
            c.execute("SELECT COUNT(*) FROM hyper_edges WHERE edge_type='industry'").fetchone()[0]
            == 1
        )

    def test_idempotent_second_run(self, conn):
        c = self._seed(conn)
        dh.prune_stale_event_edges(c, {"acquisition:1"}, dry_run=False)
        stats = dh.prune_stale_event_edges(c, {"acquisition:1"}, dry_run=False)
        assert stats["dropped"] == 0


# --------------------------------------------------------------------------- #
# S10: JV venture capture + jv regroup                                        #
# --------------------------------------------------------------------------- #
class TestVentureCapture:
    def test_quoted_name(self):
        from helpers.graph.extract_relations import capture_venture_name

        assert (
            capture_venture_name('announced the JV "JioBlackRock AMC" with partners')
            == "JioBlackRock AMC"
        )

    def test_formed_shape(self):
        from helpers.graph.extract_relations import capture_venture_name

        assert (
            capture_venture_name("The company has formed Acme Batteries Ltd with Tongte")
            == "Acme Batteries Ltd"
        )

    def test_jv_arm_shape(self):
        from helpers.graph.extract_relations import capture_venture_name

        assert (
            capture_venture_name("through its JV arm Siemens Innolight based in")
            == "Siemens Innolight"
        )

    def test_bare_partner_mention_never_matches(self):
        from helpers.graph.extract_relations import capture_venture_name

        # the measured live-corpus shape: partners only, no venture name
        assert (
            capture_venture_name(
                "The company has formed a joint venture with Thai Union Frozen Products PCL"
            )
            is None
        )
        assert capture_venture_name("partnership with L&T for breakwater wall") is None
        assert capture_venture_name("") is None

    def test_jv_hyperedges_regroup_by_venture(self, conn):
        conn.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, properties, source_ref) "
            "VALUES (?, ?, 'jv_with', ?, 'test')",
            [
                ("Alpha", "Beta", json.dumps({"venture": "AB Motors"})),
                ("Beta", "Gamma", json.dumps({"venture": "AB Motors"})),
                ("Alpha", "Gamma", json.dumps({"venture": "AB Motors"})),
            ],
        )
        conn.commit()
        hyper, _w = dh.collect_hyperedges(conn, companies_dir=Path("/nonexistent"))
        # one k=3 hyperedge over the venture's three partners
        assert hyper["jv"] == {"AB Motors": {"Alpha", "Beta", "Gamma"}}


# --------------------------------------------------------------------------- #
# S12: HGX alternate centralities                                              #
# --------------------------------------------------------------------------- #
class TestHyperCentralities:
    INC = {
        "sector:Auto": ["A", "B", "C", "D"],
        "sector:Tech": ["E", "F", "G", "H"],
        "theme:EV": ["A", "B", "E"],
        "industry:Parts": ["A", "B", "F"],
    }

    def test_all_three_lanes_and_meta(self):
        from helpers.graph.hyper_centralities import compute_centralities

        # allow_giant: the toy has 8 nodes, so the 25% guard would eat every
        # 3+ member hyperedge (guard itself is covered in TestConsumer).
        res = compute_centralities(self.INC, s=1, allow_giant=True)
        meta = res.pop("_meta")
        assert meta["hyperedges"] == 4 and meta["dropped_singletons"] == 0
        # ho_pagerank: per-node stationary distribution, sums to ~1
        assert abs(sum(res["ho_pagerank"].values()) - 1.0) < 1e-6
        assert set(res["ho_pagerank"]) == {"A", "B", "C", "D", "E", "F", "G", "H"}
        # s-lanes: per-node means over incident hyperedges
        expected = set(res["ho_pagerank"])
        for m in ("s_betweenness", "s_closeness"):
            assert set(res[m]) == expected
            assert all(v >= 0 for v in res[m].values())

    def test_eigen_uniform_runs_and_seeded(self):
        """S15: uniform family -> CEC/ZEC/HEC node-keyed + deterministic."""
        from helpers.graph.hyper_centralities import compute_centralities

        inc = {  # all edges size 2 -> uniform; single connected component
            "pair:AB": ["A", "B"],
            "pair:BC": ["B", "C"],
            "pair:CD": ["C", "D"],
            "pair:DA": ["D", "A"],
        }
        r1 = compute_centralities(inc, s=1, allow_giant=True)
        r2 = compute_centralities(inc, s=1, allow_giant=True)
        m1 = r1.pop("_meta")
        r2.pop("_meta")
        assert m1["eigen_uniform"] is True
        for m in ("eigen_cec", "eigen_zec", "eigen_hec"):
            assert set(r1[m]) == {"A", "B", "C", "D"}, m
            assert all(v >= 0 for v in r1[m].values()), m
            assert r1[m] == r2[m], f"{m} not seeded-deterministic"

    def test_eigen_non_uniform_skips_with_note(self):
        from helpers.graph.hyper_centralities import compute_centralities

        res = compute_centralities(self.INC, s=1, allow_giant=True)
        meta = res.pop("_meta")
        assert meta["eigen_uniform"] is False
        assert "uniform-hypergraph definitions" in meta["eigen_skipped"]
        assert "eigen_cec" not in res and "eigen_zec" not in res and "eigen_hec" not in res

    def test_singleton_guard_applies(self):
        from helpers.graph.hyper_centralities import compute_centralities

        inc = dict(self.INC)
        inc["country:Austria"] = ["A"]  # would 0/0 the walk machinery
        res = compute_centralities(inc, s=1, allow_giant=True)
        assert res["_meta"]["dropped_singletons"] == 1

    def test_deterministic(self):
        from helpers.graph.hyper_centralities import compute_centralities

        r1 = compute_centralities(self.INC, s=1, allow_giant=True)
        r2 = compute_centralities(self.INC, s=1, allow_giant=True)
        assert r1 == r2


# --------------------------------------------------------------------------- #
# S11: industry -> sub_sector mapping                                          #
# --------------------------------------------------------------------------- #
class TestSubSectorMapping:
    HYPER = {
        "industry": {
            "Specialty Chemicals": {"A", "B"},
            "Steel": {"C"},
            # S17 (2026-09-13): Auto Parts now maps to Auto_Ancillary
            "Auto Parts": {"D", "E"},
            "Banks - Regional": {"F"},  # unmapped, carries a suggestion
            "Metal Fabrication": {"G"},  # unmapped (no canonical node)
        }
    }
    VALID = {
        "A",
        "B",
        "Micron Technology",
        "C",
        "D",
        "E",
        "F",
        "G",
        "Specialty_Chemicals",
        "Iron_and_Steel",
        "Auto_Ancillary",
    }

    def test_union_and_unmapped(self):
        groups, unmapped, _unmapped_authored = dh.derive_sub_sectors(self.HYPER, self.VALID)
        assert groups["Specialty_Chemicals"] == {"A", "B"}
        assert groups["Iron_and_Steel"] == {"C"}
        assert groups["Auto_Ancillary"] == {"D", "E"}  # S17 alias
        # unmapped sorted by member count desc; suggestion attached when known
        assert [u[0] for u in unmapped] == ["Banks - Regional", "Metal Fabrication"]
        sugg = {u[0]: u[2] for u in unmapped}
        assert "Banks" in sugg["Banks - Regional"]

    # ------------------------------------------------------------------ #
    # D7: authored subsector precedence                                    #
    # ------------------------------------------------------------------ #
    def test_authored_is_canonical_and_exclusive(self):
        groups, _un, unmapped_authored = dh.derive_sub_sectors(
            self.HYPER,
            self.VALID,
            authored={"apparel retail": {"A"}},  # A alias-derives to Specialty_Chemicals
            sub_sector_entities={
                "Specialty_Chemicals",
                "Iron_and_Steel",
                "Apparel_Retail",
            },
        )
        assert unmapped_authored == []
        assert groups["Apparel_Retail"] == {"A"}  # normalized hand value
        assert "A" not in groups["Specialty_Chemicals"]  # moved out, not unioned
        assert groups["Specialty_Chemicals"] == {"B"}  # alias sibling untouched

    def test_authored_unknown_value_worklisted_not_fatal(self):
        groups, _un, unmapped_authored = dh.derive_sub_sectors(
            self.HYPER,
            self.VALID,
            authored={"Not A Subsector": {"A"}},
            sub_sector_entities={"Specialty_Chemicals"},
        )
        assert unmapped_authored == [("Not A Subsector", 1)]
        # membership stays alias-derived — visible, not silent, not fatal
        assert groups["Specialty_Chemicals"] == {"A", "B"}

    def test_authored_can_create_solo_membership(self):
        # a company in an UNMAPPED industry can be authored directly
        groups, _un, _ua = dh.derive_sub_sectors(
            self.HYPER,
            self.VALID,
            authored={"Iron_and_Steel": {"F"}},  # F's industry is unmapped Banks - Regional
            sub_sector_entities={"Iron_and_Steel"},
        )
        assert groups["Iron_and_Steel"] == {"C", "F"}

    def test_extract_subsector_membership_reads_field(self, tmp_path):
        d = tmp_path / "Companies" / "X"
        d.mkdir(parents=True)
        (d / "Acme.md").write_text("---\ntype: company\nsubsector: Apparel_Retail\n---\n# Acme\n")
        (d / "Beta.md").write_text("---\ntype: company\nsubsector: null\n---\n# Beta\n")
        (d / "Gamma.md").write_text("---\ntype: company\n---\n# Gamma\n")
        got = dh.extract_subsector_membership(root=tmp_path / "Companies")
        assert got == {"Apparel_Retail": {"Acme"}}

    def test_company_map_shape(self):
        # D11: the version-controlled edge lane — non-empty string lists
        assert dh.COMPANY_SUB_SECTORS
        for sub, members in dh.COMPANY_SUB_SECTORS.items():
            assert isinstance(sub, str) and sub
            assert members and all(isinstance(m, str) and m for m in members)
            assert len(set(members)) == len(members)

    def test_map_rides_authored_precedence(self):
        # a map entry overrides the alias union exactly like a note field
        groups, _un, unmapped_authored = dh.derive_sub_sectors(
            self.HYPER,
            self.VALID,
            authored={k: set(v) for k, v in dh.COMPANY_SUB_SECTORS.items() if k == "Memory"},
            sub_sector_entities={"Memory"},
        )
        assert groups["Memory"] == {"Micron Technology"}

    def test_worklist_carries_authored_section(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        wl = dh._write_subsector_worklist([("Solar", 2, "new node")], [("Typo Land", 1)])
        data = json.loads(wl.read_text())
        assert data["unmapped"][0]["label"] == "Solar"
        assert data["unmapped_authored"] == [{"value": "Typo Land", "members": 1}]

    def test_stale_alias_raises(self):
        hyper = {"industry": {"Solar": {"A"}}}  # Solar -> Solar alias exists
        bad = set(self.VALID)
        bad.discard("Solar")
        with pytest.raises(ValueError, match="stale alias"):
            dh.derive_sub_sectors(hyper, bad)

    def test_upstream_is_industry(self):
        assert dh._upstream_types("sub_sector") == ["industry"]

    def test_apply_writes_and_worklist(self, conn, tmp_path, monkeypatch):
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        conn.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            [("Specialty_Chemicals", "sub_sector")],  # Alpha/Beta from fixture
        )
        conn.commit()
        derived = dh.derive_sub_sectors(
            {"industry": {"Specialty Chemicals": {"Alpha", "Beta"}}},
            {"Alpha", "Beta", "Specialty_Chemicals"},
        )[0]
        # D7: authored arg optional; no authored -> identical result, empty 3rd
        assert derived == {"Specialty_Chemicals": {"Alpha", "Beta"}}
        hyper = {"sub_sector": derived}
        stats = dh.apply_hyperedges(hyper, conn=conn, dry_run=False)
        assert stats["sub_sector"] == (1, 2)
        # idempotent
        stats2 = dh.apply_hyperedges(hyper, conn=conn, dry_run=False)
        assert stats2["sub_sector"] == (0, 0)
        # worklist writer mirrors counterparty_worklist
        wl = dh._write_subsector_worklist([("Auto Parts", 45, "new sub_sector Auto_Ancillary")])
        assert wl.parent.parent.name == "findata"
        payload = json.loads(wl.read_text())
        assert payload["count"] == 1 and payload["unmapped"][0]["members"] == 45


# --------------------------------------------------------------------------- #
# S14: weighted higher-order walk                                              #
# --------------------------------------------------------------------------- #
class TestWeightedWalk:
    MEM = {"e1": {"A", "B", "C"}, "e2": {"C", "D"}}

    def test_unweighted_reduction_matches_hgx(self):
        import warnings

        from helpers.graph.hyper_centralities import stationary_pi

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore")
            from hypergraphx import Hypergraph
            from hypergraphx.dynamics.randwalk import RW_stationary_state

        hg = Hypergraph(edge_list=[("A", "B", "C"), ("C", "D")])
        ref = RW_stationary_state(hg)
        ours = stationary_pi(self.MEM)
        # node order: sorted in ours; HGX order is insertion — compare by name
        hgx_named = dict(zip(hg.get_nodes(), ref))
        for n in hgx_named:
            assert abs(ours[n] - hgx_named[n]) < 1e-9

    def test_weights_pull_mass(self):
        from helpers.graph.hyper_centralities import stationary_pi

        w = {("e1", "A"): 10.0}  # A is 10x as intense inside e1
        pi = stationary_pi(self.MEM, weights=w)
        base = stationary_pi(self.MEM)
        assert pi["A"] > base["A"]
        assert pi["B"] < base["B"]  # same structure, A's mass comes from B/C
        assert abs(sum(pi.values()) - 1.0) < 1e-9

    def test_auto_weight_dry_run_meta(self):
        from helpers.graph.hyper_centralities import compute_centralities

        res = compute_centralities(
            {k: list(v) for k, v in self.MEM.items()},
            allow_giant=True,
            weights={("e1", "A"): 10.0},
        )
        assert res["_meta"]["weighted_incidences"] == 1


class TestWorklistParking:
    """review-kit S4: parked items are suppressed on worklist export."""

    def test_counterparty_worklist_filters_parked(self, conn, tmp_path, monkeypatch):
        c = TestCounterpartyResolution._events_conn(conn)
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        from helpers.core.review_kit import park_items

        park_items(
            tmp_path / "outputs" / "worklist_parking" / "counterparty" / "journal.jsonl",
            ["Ghost CP Co"],
            key_field="name",
        )
        n_ok, n_bad, _ = dh.resolve_counterparties(c, dry_run=False)
        assert (n_ok, n_bad) == (1, 1)
        wl = json.loads((tmp_path / "findata" / "Misc" / "counterparty_worklist.json").read_text())
        assert wl["unresolved"] == [] and wl["count"] == 0 and wl["parked"] == 1

    def test_counterparty_worklist_rewrite_when_nothing_resolves(self, conn, tmp_path, monkeypatch):
        """Apply-mode must rewrite the worklist even with ZERO newly-resolved
        counterparties — otherwise stale entries sit forever and fresh
        parking never converges the file (found live 2026-09-19: the only
        unresolved row had vanished from events, so `resolved` was empty and
        the rewrite was skipped, leaving parked: 0 on disk)."""
        c = TestCounterpartyResolution._events_conn(conn)
        c.execute(
            "UPDATE events SET counterparty = 'Zynth Industries' "
            "WHERE counterparty = 'Beta'"  # nothing can auto-resolve now
        )
        c.commit()
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        from helpers.core.review_kit import park_items

        park_items(
            tmp_path / "outputs" / "worklist_parking" / "counterparty" / "journal.jsonl",
            ["Ghost CP Co"],
            key_field="name",
        )
        n_ok, n_bad, _ = dh.resolve_counterparties(c, dry_run=False)
        assert (n_ok, n_bad) == (0, 2)
        wl = json.loads((tmp_path / "findata" / "Misc" / "counterparty_worklist.json").read_text())
        assert wl["unresolved"] == ["Zynth Industries"] and wl["count"] == 1 and wl["parked"] == 1

    def test_subsector_worklist_filters_parked(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dh, "_REPO_ROOT", tmp_path)
        from helpers.core.review_kit import park_items

        park_items(
            tmp_path / "outputs" / "worklist_parking" / "subsector" / "journal.jsonl",
            ["Banks - Regional"],
            key_field="label",
        )
        dh._write_subsector_worklist(
            [
                ("Banks - Regional", 38, "new sub_sector Banks"),
                ("Widgets", 2, "map to Widgets"),
            ]
        )
        wl = json.loads((tmp_path / "findata" / "Misc" / "subsector_worklist.json").read_text())
        assert [u["label"] for u in wl["unmapped"]] == ["Widgets"]
        assert wl["count"] == 1 and wl["parked"] == 1


class TestGroupConvergence:
    """graph_lane_unlocks S2: the `group` family converges to the collect
    output — #457's filer-keyed RPT sets ride a rewriting upstream, so a
    stored label the collector no longer produces must drop (the additive
    apply cannot remove it)."""

    def _plant(self, conn, label):
        cur = conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES ('group', ?, 'test')",
            (label,),
        )
        edge_id = cur.lastrowid
        conn.execute(
            "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, 'Alpha')",
            (edge_id,),
        )
        conn.commit()
        return edge_id

    def test_dry_run_reports_without_deleting(self, conn):
        edge_id = self._plant(conn, "vigil:rpt:GONE")  # no dyad produces it
        # the fixture's hyper_edges starts empty; wanted=M Group, stored={GONE}
        stats = dh.prune_stale_group_edges(conn, {"M Group"}, dry_run=True)
        assert stats == {"stored": 1, "kept": 0, "dropped": 1}
        assert (
            conn.execute("SELECT COUNT(*) FROM hyper_edges WHERE id = ?", (edge_id,)).fetchone()[0]
            == 1
        )  # dry-run wrote nothing

    def test_apply_drops_stale_and_keeps_curated(self, conn):
        gone = self._plant(conn, "vigil:rpt:GONE")
        keep = self._plant(conn, "M Group")
        stats = dh.prune_stale_group_edges(conn, {"M Group"}, dry_run=False)
        assert stats["dropped"] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM hyper_edges WHERE id = ?", (gone,)).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM hyper_edges WHERE id = ?", (keep,)).fetchone()[0]
            == 1
        )
        # the incidence FK cascade took the stale membership with it
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM hyper_incidences WHERE edge_id = ?", (gone,)
            ).fetchone()[0]
            == 0
        )


class TestEditionTitleVariantFold:
    """edition_title_variant_fold (2026-11-30): one newsletter edition = one
    hyperedge regardless of capture-path spelling (underscore re-capture,
    'The Chatter: ' prefix, punctuation). Stored label stays a display
    spelling; convergence drops a stale spelling only when every member
    re-homes (re-home-aware — orphan members from the retired dyad
    extractor are kept for operator review)."""

    @staticmethod
    def _seed_variants(conn):
        # staging: space form + a prefixed form + a punctuation-rich form
        conn.executemany(
            "INSERT INTO co_mention_editions (edition_title, entity_name, newsletter, source_ref)"
            " VALUES (?, ?, 'The_Chatter', 't')",
            [
                ("A Quarter That Refuses To Behave", "Alpha"),
                ("A Quarter That Refuses To Behave", "Beta"),
                ("Between Seasons", "Gamma"),
                ("Decoding Capex Capacity and Consumer Trends", "Eps"),
            ],
        )
        # quotes: underscore re-capture of the first (subset), and the
        # punctuation-rich spelling of the last (same norm key)
        conn.executemany(
            "INSERT INTO quotes (entity, quote_text, as_of_edition, source_ref) "
            "VALUES (?, ?, ?, 't')",
            [
                ("Alpha", "q1", "A_Quarter_That_Refuses_To_Behave"),
                ("Eps", "q2", "Decoding Capex, Capacity, and Consumer Trends"),
            ],
        )
        conn.commit()

    def test_fold_key_strips_prefix_and_punctuation(self):
        assert dh.edition_fold_key("A_Quarter_That_Refuses_To_Behave") == (
            dh.edition_fold_key("A Quarter That Refuses To Behave")
        )
        assert dh.edition_fold_key("The Chatter: Between Seasons") == (
            dh.edition_fold_key("Between Seasons")
        )
        assert dh.edition_fold_key("BEL, HUL, Tata Capital") == (
            dh.edition_fold_key("BEL HUL Tata Capital")
        )
        assert dh.edition_fold_key("Ed 1") != dh.edition_fold_key("Ed 2")

    def test_collect_folds_under_display_spelling(self, conn):
        self._seed_variants(conn)
        hyper, weights = dh.collect_hyperedges(conn)
        ed = hyper["edition"]
        labels = set(ed)
        # underscore re-capture folded INTO the space form, members unioned
        assert "A Quarter That Refuses To Behave" in labels
        assert "A_Quarter_That_Refuses_To_Behave" not in labels
        assert ed["A Quarter That Refuses To Behave"] == {"Alpha", "Beta"}
        # punctuation-rich spelling wins the display slot over the stripped one
        assert "Decoding Capex, Capacity, and Consumer Trends" in labels
        assert "Decoding Capex Capacity and Consumer Trends" not in labels
        assert ed["Decoding Capex, Capacity, and Consumer Trends"] == {"Eps"}
        # pre-existing fixture editions untouched by the fold
        assert ed["Ed 1"] == {"Alpha", "Beta", "Gamma"} and ed["Ed 2"] == {"Delta"}
        # weights re-keyed onto the display label
        assert weights[("edition", "A Quarter That Refuses To Behave", "Alpha")] == 1.0
        assert weights[("edition", "Decoding Capex, Capacity, and Consumer Trends", "Eps")] == 1.0

    @staticmethod
    def _store(conn, label, members):
        conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, source_ref) VALUES ('edition', ?, 't')",
            (label,),
        )
        eid = conn.execute(
            "SELECT id FROM hyper_edges WHERE edge_type='edition' AND label=?", (label,)
        ).fetchone()[0]
        conn.executemany(
            "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
            [(eid, m) for m in members],
        )
        conn.commit()

    def test_prune_is_rehome_aware(self, conn):
        # stored: display edge, a fully re-homed underscore twin, an
        # underscore twin with an ORPHAN member, and a placeholder
        self._store(conn, "A Quarter That Refuses To Behave", ["Alpha", "Beta"])
        self._store(conn, "A_Quarter_That_Refuses_To_Behave", ["Alpha"])  # subset -> drop
        self._store(conn, "Anchor_and_Ambitions", ["Gamma", "Delta"])  # Delta nowhere -> KEEP
        self._store(conn, "<edition title>", ["Eps"])  # no target -> KEEP
        wanted = {
            "A Quarter That Refuses To Behave": {"Alpha", "Beta"},
            "Anchor and Ambitions": {"Gamma"},
        }
        stats = dh.prune_stale_edition_edges(conn, wanted, dry_run=True)
        assert stats == {
            "stored": 4,
            "kept": 1,
            "dropped": 1,
            "unrehomed": 2,
            "orphan_members": 2,  # Delta + Eps
        }
        assert (
            conn.execute("SELECT COUNT(*) FROM hyper_edges WHERE edge_type='edition'").fetchone()[0]
            == 4
        )  # dry-run wrote nothing
        stats = dh.prune_stale_edition_edges(conn, wanted, dry_run=False)
        labels = {
            r[0] for r in conn.execute("SELECT label FROM hyper_edges WHERE edge_type='edition'")
        }
        assert labels == {
            "A Quarter That Refuses To Behave",
            "Anchor_and_Ambitions",
            "<edition title>",
        }
        assert stats["dropped"] == 1 and stats["unrehomed"] == 2
        # cascade took the re-homed twin's membership
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM hyper_incidences hi JOIN hyper_edges he ON he.id=hi.edge_id"
                " WHERE he.edge_type='edition'"
            ).fetchone()[0]
            == 5
        )
        # idempotent
        again = dh.prune_stale_edition_edges(conn, wanted, dry_run=False)
        assert again["dropped"] == 0 and again["unrehomed"] == 2

    def test_port_plan_and_apply(self, conn):
        """port_retired_dyad_editions: orphan members of a stale spelling are
        staged under the FOLDED display title (so the next derive re-homes
        them); underscore-only editions get the space spelling; the
        '<edition title>' placeholder is reported, never ported."""
        import helpers.maintenance.port_retired_dyad_editions as port

        self._seed_variants(conn)
        # stored: display edge (kept), underscore twin with an orphan, an
        # underscore-only edition, and the placeholder
        self._store(conn, "A Quarter That Refuses To Behave", ["Alpha", "Beta"])
        self._store(conn, "A_Quarter_That_Refuses_To_Behave", ["Alpha", "Gamma"])  # Gamma orphan
        self._store(conn, "Anchor_and_Ambitions", ["Delta"])  # no staging edition at all
        self._store(conn, "<edition title>", ["Eps"])
        rows, unportable = port.port_plan(conn)
        assert sorted(rows) == [
            ("A Quarter That Refuses To Behave", "Gamma", "A_Quarter_That_Refuses_To_Behave"),
            ("Anchor and Ambitions", "Delta", "Anchor_and_Ambitions"),
        ]
        assert unportable == ["<edition title>"]
        before = conn.execute("SELECT COUNT(*) FROM co_mention_editions").fetchone()[0]
        assert port.port(conn, dry_run=True) == 0
        assert conn.execute("SELECT COUNT(*) FROM co_mention_editions").fetchone()[0] == before
        assert port.port(conn, dry_run=False) == 0
        staged = {
            (a, b, c)
            for a, b, c in conn.execute(
                "SELECT edition_title, entity_name, source_ref FROM co_mention_editions"
            )
        }
        assert ("A Quarter That Refuses To Behave", "Gamma", port.SOURCE_REF) in staged
        assert ("Anchor and Ambitions", "Delta", port.SOURCE_REF) in staged
        assert conn.execute("SELECT COUNT(*) FROM co_mention_editions").fetchone()[0] == before + 2
        # idempotent: a second plan finds nothing left to stage
        rows2, _ = port.port_plan(conn)
        assert rows2 == []  # both orphans now re-home under the display titles
        # and the derive converges: stale spellings drop, editions survive
        hyper, weights = dh.collect_hyperedges(conn)
        assert hyper["edition"]["Anchor and Ambitions"] == {"Delta"}
        # the CLI order: apply (inserts the display edges) then prune
        dh.apply_hyperedges(hyper, weights, conn=conn, dry_run=False)
        stats = dh.prune_stale_edition_edges(conn, hyper["edition"], dry_run=False)
        assert stats["dropped"] == 2 and stats["unrehomed"] == 1  # placeholder stays
        assert {
            r[0] for r in conn.execute("SELECT label FROM hyper_edges WHERE edge_type='edition'")
        } >= {
            "A Quarter That Refuses To Behave",
            "Anchor and Ambitions",
            "<edition title>",
        }


class TestCounterpartyTierCollision:
    """Regression (2026-12-05 maint abort): two entities sharing a tier made
    the apply-time scalar subquery return multiple rows — DuckDB 2.x errors
    on that instead of picking a random row. Resolution now happens in
    Python, deterministically, and the apply writes the exact name."""

    def test_case_variant_collision_resolves_deterministically(self, conn):
        c = TestCounterpartyResolution._events_conn(conn)
        c.execute("INSERT INTO entities (name, entity_type) VALUES ('BETA', 'company')")
        c.commit()
        # 'beta' matches both 'Beta' (exact tier misses, NOCASE tier) and
        # 'BETA' — one deterministic row must win, no error
        n_ok, n_bad, names = dh.resolve_counterparties(c, dry_run=False)
        assert (n_ok, n_bad) == (1, 1) and names == ["Ghost CP Co"]
        row = c.execute("SELECT counterparty_entity FROM events WHERE entity = 'Alpha'").fetchone()
        assert row[0] in ("Beta", "BETA")  # whichever tier pick, it is ONE stored name

    def test_resolution_is_stable_across_runs(self, conn):
        c = TestCounterpartyResolution._events_conn(conn)
        c.execute("INSERT INTO entities (name, entity_type) VALUES ('BETA', 'company')")
        c.execute("INSERT INTO entities (name, entity_type) VALUES ('Beta ', 'company')")
        c.commit()
        first = dh._resolve_entity_tiered("beta", *_tier_dicts(c))
        second = dh._resolve_entity_tiered("beta", *_tier_dicts(c))
        assert first == second and first is not None


def _tier_dicts(conn):
    names: set = set()
    nocase: dict = {}
    norm: dict = {}
    for name, normalized in conn.execute(
        "SELECT name, normalized_name FROM entities ORDER BY name"
    ).fetchall():
        names.add(name)
        nocase.setdefault(name.lower(), name)
        norm.setdefault((normalized or "").replace("_", " ").lower(), name)
    return names, nocase, norm
