#!/usr/bin/env python3
"""graph_rebuild_fast_path — per-input dirty tracking (S1) + stale fail-fast (S2).

Hermetic unit tests over a seeded sqlite DB (conftest's unit schema): the
copy-then-patch rebuild lane, the fingerprint stamping, the dependency
closure, and the stale read-only posture. Disk-level behaviour (swap
atomicity, io_lock nesting) stays covered by tests/test_graph_disk.py.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from tests.conftest import (  # noqa: E402
    _UNIT_ALL_EDGES,
    _UNIT_EDGES,
    _UNIT_ENTITIES,
    _UNIT_PROJECTED,
    _UNIT_SCHEMA,
    _UNIT_TAGS,
)

import helpers.graph.query as q  # noqa: E402


@pytest.fixture()
def unit_db(tmp_path: Path) -> Path:
    db = tmp_path / "unit.db"
    con = sqlite3.connect(str(db))
    con.executescript(_UNIT_SCHEMA)
    # db_meta is production-only (helpers.core.db); the unit schema omits it.
    con.execute("CREATE TABLE db_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.executemany(
        "INSERT INTO entities "
        "(name, entity_type, file_path, sector_classification, ticker) "
        "VALUES (?,?,?,?,?)",
        _UNIT_ENTITIES,
    )
    con.executemany("INSERT INTO entity_tags (entity_name, tag) VALUES (?,?)", _UNIT_TAGS)
    con.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?,?,?,?)",
        _UNIT_EDGES,
    )
    con.executemany(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?,?,?,?)",
        [(1, "sector", "Banking", "seed"), (2, "sector", "Technology", "seed")],
    )
    con.executemany(
        "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?,?)",
        [(1, "HDFC Bank"), (1, "ICICI Bank"), (2, "Infosys"), (2, "No Ticker Co")],
    )
    con.execute("INSERT INTO db_meta (key, value) VALUES ('generation', '100')")
    con.commit()
    con.close()
    return db


@pytest.fixture()
def build_spy(monkeypatch):
    """Count every materialise-unit call so tests can assert skip/rebuild."""
    calls: dict = {
        "edge_tables": [],
        "v_nodes": 0,
        "substrate": 0,
        "hyper": 0,
        "embeddings": 0,
        "note": 0,
    }
    real_edge = q._materialise_edge_table

    def spy_edge(con, etype, spec):
        calls["edge_tables"].append(etype)
        real_edge(con, etype, spec)

    monkeypatch.setattr(q, "_materialise_edge_table", spy_edge)
    for name, key in (
        ("_materialise_v_nodes", "v_nodes"),
        ("_materialise_walk_substrate", "substrate"),
        ("_materialise_hyper", "hyper"),
        ("_materialise_embeddings", "embeddings"),
        ("_materialise_note_embeddings", "note"),
    ):
        real = getattr(q, name)

        def make(real=real, key=key):
            def spy(con, *a, **kw):
                calls[key] += 1
                return real(con, *a, **kw)

            return spy

        monkeypatch.setattr(q, name, make())

    # _materialise_vertices delegates to the two spied halves in the full path
    monkeypatch.setattr(
        q,
        "_materialise_vertices",
        lambda con: (q._materialise_v_nodes(con), q._materialise_embeddings(con)),
    )
    return calls


def _reset_spy(spy: dict) -> None:
    """Zero the counters after the seeding connect — the tests assert on
    what the REBUILD under observation did, not the cold build."""
    for k in spy:
        spy[k] = [] if k == "edge_tables" else 0


def _bump_generation(db: Path) -> None:
    con = sqlite3.connect(str(db))
    con.execute(
        "UPDATE db_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key='generation'"
    )
    con.commit()
    con.close()


def _meta(db: Path, key: str) -> str | None:
    con = duckdb.connect(str(db.with_suffix(".duckdb")), read_only=True)
    try:
        r = con.execute("SELECT value FROM _build_meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    finally:
        con.close()


# --------------------------------------------------------------------------- #
# S1 — fingerprint stamping + copy-then-patch
# --------------------------------------------------------------------------- #
class TestFingerprintStamping:
    def test_full_build_stamps_fingerprints(self, unit_db):
        con = q.connect(unit_db)
        con.close()
        con = duckdb.connect(str(unit_db.with_suffix(".duckdb")), read_only=True)
        try:
            keys = dict(
                con.execute("SELECT key, value FROM _build_meta WHERE key LIKE 'fp:%'").fetchall()
            )
        finally:
            con.close()
        assert "fp:edges:@all" in keys
        assert keys["fp:edges:@all"].split(":")[0] == str(len(_UNIT_EDGES))
        assert "fp:vertices" in keys and "fp:hyper" in keys
        assert keys["fp:embeddings"] == "absent"  # unit db has no company_embeddings


class TestDirtyTracking:
    def test_noop_rebuild_skips_every_table(self, unit_db, build_spy):
        con = q.connect(unit_db)
        con.close()
        _reset_spy(build_spy)
        _bump_generation(unit_db)  # a non-graph sqlite write staled the cache
        q.rebuild(unit_db)
        assert build_spy == {
            "edge_tables": [],
            "v_nodes": 0,
            "substrate": 0,
            "hyper": 0,
            "embeddings": 0,
            "note": 0,
        }
        # the cache is fresh again without a single CTAS
        assert _meta(unit_db, "generation") == "101"

    def test_single_edge_type_write_rebuilds_only_dependents(self, unit_db, build_spy):
        con = q.connect(unit_db)
        con.close()
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
            "VALUES ('HDFC Bank', 'Infosys', 'jv_with', 't')"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert build_spy["edge_tables"] == ["jv_with"]
        assert build_spy["substrate"] == 1  # e_dir/e_all_und cover ALL edge types
        assert build_spy["v_nodes"] == 0
        assert build_spy["hyper"] == 0
        # and the new edge is served
        con = q.connect(unit_db, read_only=True)
        try:
            n = con.execute("SELECT COUNT(*) FROM e_jv").fetchone()
            assert n is not None
            n = n[0]
        finally:
            con.close()
        assert n == 1

    def test_mutated_edge_row_picked_up(self, unit_db, build_spy):
        con = q.connect(unit_db)
        con.close()
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute("UPDATE graph_edges SET source_ref='mutated' WHERE edge_type='competes_with'")
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert build_spy["edge_tables"] == ["competes_with"]

    def test_entity_change_patches_vertices_only_under_stable_ids(self, unit_db, build_spy):
        """S2 (scale_ladder_2026_12_11): with the id registry, a +1-entity
        apply stops paying the full closure — v_node gains one row
        (max+1), projections refresh, and every id-keyed arm stays.
        """
        con = q.connect(unit_db)
        ids_before = dict(con.execute("SELECT name, id FROM v_node ORDER BY id").fetchall())
        max_before = max(ids_before.values())
        con.close()
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO entities (name, entity_type, file_path, sector_classification) "
            "VALUES ('Axis Bank', 'company', 'findata/Companies/Banking/Axis_Bank.md', 'Banking')"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        # the stable patch: v_node changed WITHOUT the positional rebuild
        assert build_spy["v_nodes"] == 0
        assert build_spy["edge_tables"] == []
        assert build_spy["substrate"] == 0
        assert build_spy["embeddings"] == 0
        assert build_spy["hyper"] == 0
        con = q.connect(unit_db, read_only=True)
        try:
            ids_after = dict(con.execute("SELECT name, id FROM v_node").fetchall())
            axis_id = ids_after["Axis Bank"]
            assert axis_id == max_before + 1  # sequence continues, name-ordered among inserts
            for name, oid in ids_before.items():
                assert ids_after[name] == oid  # survivors frozen
            assert _meta(unit_db, "id_registry") == "v1"
            reg = dict(con.execute("SELECT name, id FROM v_id_registry").fetchall())
            assert reg["Axis Bank"] == axis_id
            assert reg["HDFC Bank"] == ids_before["HDFC Bank"]
            # projections refreshed with the new row
            n = con.execute("SELECT COUNT(*) FROM v_company WHERE name='Axis Bank'").fetchone()
            assert n is not None and n[0] == 1
        finally:
            con.close()

    def test_attribute_change_keeps_id(self, unit_db, build_spy):
        con = q.connect(unit_db)
        old_id = con.execute("SELECT id FROM v_node WHERE name='HDFC Bank'").fetchone()[0]
        con.close()
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "UPDATE entities SET sector_classification='Private Banks' WHERE name='HDFC Bank'"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert build_spy["v_nodes"] == 0
        assert build_spy["edge_tables"] == []
        con = q.connect(unit_db, read_only=True)
        try:
            row = con.execute(
                "SELECT id, sector_classification FROM v_node WHERE name='HDFC Bank'"
            ).fetchone()
        finally:
            con.close()
        assert row is not None
        assert row[0] == old_id  # SAME id across an attribute rewrite
        assert row[1] == "Private Banks"

    def test_delete_entity_retires_id_without_reuse(self, unit_db, build_spy):
        con = q.connect(unit_db)
        victim = con.execute("SELECT name, id FROM v_node WHERE name='No Ticker Co'").fetchone()
        con.close()
        assert victim is not None
        victim_name, victim_id = victim[0], victim[1]
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute("DELETE FROM entities WHERE name=?", (victim_name,))
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        con = q.connect(unit_db, read_only=True)
        try:
            gone = con.execute(
                "SELECT COUNT(*) FROM v_node WHERE name=?", (victim_name,)
            ).fetchone()
            reg_gone = con.execute(
                "SELECT COUNT(*) FROM v_id_registry WHERE name=?", (victim_name,)
            ).fetchone()
        finally:
            con.close()
        assert gone is not None and gone[0] == 0
        assert reg_gone is not None and reg_gone[0] == 0
        # a subsequent insert continues the sequence — the hole is NOT
        # reused (fresh read-only con: the old one holds the pre-swap file)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO entities (name, entity_type, file_path, sector_classification) "
            "VALUES ('Late Bank', 'company', 'findata/Companies/Banking/Late_Bank.md', 'Banking')"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        con = q.connect(unit_db, read_only=True)
        try:
            late_id = con.execute("SELECT id FROM v_node WHERE name='Late Bank'").fetchone()
        finally:
            con.close()
        assert late_id is not None
        assert late_id[0] > victim_id  # strictly past the retired id

    def test_positional_fallback_when_registry_dropped(self, unit_db, build_spy):
        """Registry absent = pre-S2 cache: the full positional closure
        runs, and adoption re-arms the stable path for the NEXT patch.
        """
        con = q.connect(unit_db)
        con.close()
        raw = duckdb.connect(str(unit_db.with_suffix(".duckdb")))
        raw.execute("DROP TABLE IF EXISTS v_id_registry")
        raw.execute("DELETE FROM _build_meta WHERE key='id_registry'")
        raw.close()
        _reset_spy(build_spy)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO entities (name, entity_type, file_path, sector_classification) "
            "VALUES ('Axis Bank', 'company', 'findata/Companies/Banking/Axis_Bank.md', 'Banking')"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        # positional closure: ids were row_number()-shifted, everything follows
        assert build_spy["v_nodes"] == 1
        assert len(build_spy["edge_tables"]) == len(q.EDGE_REGISTRY)
        assert build_spy["substrate"] == 1
        assert build_spy["embeddings"] == 1
        # adoption: the positional result is now the stable baseline
        assert _meta(unit_db, "id_registry") == "v1"
        con = q.connect(unit_db, read_only=True)
        try:
            n = con.execute("SELECT COUNT(*) FROM v_id_registry").fetchone()
            vn = con.execute("SELECT COUNT(*) FROM v_node").fetchone()
        finally:
            con.close()
        assert n is not None and vn is not None and n[0] == vn[0]

    def test_patch_fallback_without_fingerprints(self, unit_db, build_spy):
        con = q.connect(unit_db)
        con.close()
        raw = duckdb.connect(str(unit_db.with_suffix(".duckdb")))
        raw.execute("DELETE FROM _build_meta WHERE key LIKE 'fp:%'")
        raw.close()
        _reset_spy(build_spy)
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        # full build: every unit rebuilt, fingerprints re-stamped for next time
        assert build_spy["v_nodes"] == 1
        assert len(build_spy["edge_tables"]) == len(q.EDGE_REGISTRY)
        assert _meta(unit_db, "fp:edges:@all") is not None


# --------------------------------------------------------------------------- #
# S2 — stale fail-fast on the read-only lane
# --------------------------------------------------------------------------- #
class TestStaleFailFast:
    def test_stale_read_only_fails_fast(self, unit_db, monkeypatch):
        monkeypatch.delenv("GRAPH_STALE_REBUILD", raising=False)
        con = q.connect(unit_db)
        con.close()
        _bump_generation(unit_db)
        with pytest.raises(q.GraphCacheStaleError, match="make graph-rebuild"):
            q.connect(unit_db, read_only=True)
        # the cache file survives (the operator can `make graph-rebuild`,
        # which patches it — no full rebuild is forced by the failed open)
        assert unit_db.with_suffix(".duckdb").exists()

    def test_stale_read_only_inline_escape(self, unit_db, monkeypatch):
        monkeypatch.setenv("GRAPH_STALE_REBUILD", "inline")
        con = q.connect(unit_db)
        con.close()
        _bump_generation(unit_db)
        con = q.connect(unit_db, read_only=True)  # today's behaviour restored
        con.close()
        assert _meta(unit_db, "generation") == "101"

    def test_cold_read_only_still_builds(self, unit_db, monkeypatch):
        monkeypatch.delenv("GRAPH_STALE_REBUILD", raising=False)
        con = q.connect(unit_db, read_only=True)  # no cache file yet
        con.close()
        assert _meta(unit_db, "schema_version") == q._SCHEMA_VERSION


# --------------------------------------------------------------------------- #
# S3 — single-scan fold: parity witness
# --------------------------------------------------------------------------- #
class TestSingleScanParity:
    """The fold to _edge_resolved must preserve the per-table JOIN semantics
    exactly. The oracle here is the PRE-FOLD semantics — name→id resolution
    against v_node with per-kind filters — enumerated independently of the
    fold machinery."""

    def test_edge_tables_match_name_join_oracle(self, unit_db):
        con = q.connect(unit_db)
        con.close()
        dcon = duckdb.connect(str(unit_db.with_suffix(".duckdb")), read_only=True)
        try:
            ids = dict(dcon.execute("SELECT name, id FROM v_node").fetchall())
            seed_by_type: dict[str, list[tuple[str, str, str]]] = {}
            for src, tgt, et, ref in _UNIT_EDGES:
                seed_by_type.setdefault(et, []).append((src, tgt, ref))
            # part_of/has_company retirement (2026-10-19): the pair is
            # projected out of the canonical sector hyperedges, not seeded as
            # dyads — the oracle must expect the projected set instead.
            for src, tgt, et, ref in _UNIT_PROJECTED:
                seed_by_type.setdefault(et, []).append((src, tgt, ref))
            for et, spec in q.EDGE_REGISTRY.items():
                rows = dcon.execute(
                    f"SELECT * FROM {spec['table']}"  # noqa: S608  # rides the EDGE_REGISTRY constant
                ).fetchall()
                expected = [
                    (ids[src], ids[tgt], 1.0, "{}", ref, None, None)
                    for src, tgt, ref in seed_by_type.get(et, [])
                ]
                assert sorted(rows) == sorted(expected), et
            n_all = dcon.execute("SELECT COUNT(*) FROM e_all_und").fetchone()[0]
            assert n_all == 2 * len(_UNIT_ALL_EDGES)
        finally:
            dcon.close()

    def test_kind_filter_drops_cross_kind_endpoints(self, unit_db):
        # The fold's risk point: _edge_resolved resolves BOTH endpoints
        # against ALL of v_node; the per-table kind filter must reproduce
        # the old projection-table JOIN (which bound companies only). A
        # company->sector row typed competes_with must DROP, not bind the
        # sector's id.
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref) "
            "VALUES ('Banking', 'HDFC Bank', 'competes_with', 'x')"
        )
        s.commit()
        s.close()
        con = q.connect(unit_db)
        con.close()
        dcon = duckdb.connect(str(unit_db.with_suffix(".duckdb")), read_only=True)
        try:
            n = dcon.execute("SELECT COUNT(*) FROM e_competes").fetchone()[0]
        finally:
            dcon.close()
        assert n == 1  # only HDFC Bank -> ICICI Bank survives

    def test_witness_has_teeth(self, unit_db):
        # mutation sensitivity: the row comparator must be able to FAIL —
        # two different edge tables' content is not equal
        con = q.connect(unit_db)
        con.close()
        dcon = duckdb.connect(str(unit_db.with_suffix(".duckdb")), read_only=True)
        try:
            belongs = sorted(dcon.execute("SELECT * FROM e_belongs").fetchall())
            has = sorted(dcon.execute("SELECT * FROM e_has").fetchall())
        finally:
            dcon.close()
        assert belongs != has


# --------------------------------------------------------------------------- #
# S6a/S6b — rebuild skip knob + HNSW recreation skip (new_areas_sweep)
# --------------------------------------------------------------------------- #
class TestRebuildSkipKnob:
    """GRAPH_REBUILD=skip turns rebuild() into a no-op that still clears
    the in-process query cache — newsletter apply-tests assert SQLite-side
    effects, not cache contents (S6a, 2026-12-11)."""

    def test_skip_env_makes_rebuild_a_noop(self, unit_db, monkeypatch):
        con = q.connect(unit_db)
        con.close()
        _bump_generation(unit_db)  # stale the cache: a real rebuild would patch it
        cleared: list[int] = []
        monkeypatch.setattr(q, "clear_graph_cache", lambda: cleared.append(1))
        monkeypatch.setenv("GRAPH_REBUILD", "skip")
        q.rebuild(unit_db)
        assert cleared == [1]  # the in-process cache is still invalidated
        # the cache file was not touched (a real rebuild would stamp 101)
        assert _meta(unit_db, "generation") == "100"

    def test_other_values_do_not_skip(self, unit_db, build_spy, monkeypatch):
        monkeypatch.setenv("GRAPH_REBUILD", "0")  # only the literal 'skip' skips
        con = q.connect(unit_db)
        con.close()
        _reset_spy(build_spy)
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert _meta(unit_db, "generation") == "101"


class TestHnswIndexSkip:
    """The patch lane skips HNSW recreation when no vector input changed
    AND the indexes are still in the catalog; anything else recreates
    (idempotent) — S6b, 2026-12-11."""

    def test_noop_patch_skips_hnsw_recreation(self, unit_db, monkeypatch):
        con = q.connect(unit_db)
        con.close()
        calls: list[str] = []
        monkeypatch.setattr(q, "_create_hnsw_indexes", lambda _con: calls.append("hnsw"))
        monkeypatch.setattr(q, "_hnsw_indexes_present", lambda _con: True)
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert calls == []

    def test_missing_indexes_fall_back_to_recreation(self, unit_db, monkeypatch):
        con = q.connect(unit_db)
        con.close()
        calls: list[str] = []
        monkeypatch.setattr(q, "_create_hnsw_indexes", lambda _con: calls.append("hnsw"))
        monkeypatch.setattr(q, "_hnsw_indexes_present", lambda _con: False)
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert calls == ["hnsw"]

    def test_entity_insert_no_longer_recreates_hnsw(self, unit_db, monkeypatch):
        """S2 narrowing: under the stable-id registry an entity change
        leaves v_embeddings/v_note_embeddings bit-identical, so it no
        longer counts as vector input (the pre-S2 coupling is gone)."""
        con = q.connect(unit_db)
        con.close()
        calls: list[str] = []
        monkeypatch.setattr(q, "_create_hnsw_indexes", lambda _con: calls.append("hnsw"))
        monkeypatch.setattr(q, "_hnsw_indexes_present", lambda _con: True)
        s = sqlite3.connect(str(unit_db))
        s.execute(
            "INSERT INTO entities (name, entity_type, file_path, sector_classification) "
            "VALUES ('Axis Bank', 'company', 'findata/Companies/Banking/Axis_Bank.md', 'Banking')"
        )
        s.commit()
        s.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert calls == []

    def test_true_vector_dirty_still_forces_recreation(self, unit_db, monkeypatch):
        real_compute = q._compute_input_fingerprints

        def poisoned(con):
            fps = real_compute(con)
            fps["note_embeddings"] = "forced-dirty"
            return fps

        monkeypatch.setattr(q, "_compute_input_fingerprints", poisoned)
        monkeypatch.setattr(q, "_materialise_note_embeddings", lambda _con: None)
        monkeypatch.setattr(q, "_hnsw_indexes_present", lambda _con: True)
        calls: list[str] = []
        monkeypatch.setattr(q, "_create_hnsw_indexes", lambda _con: calls.append("hnsw"))
        con = q.connect(unit_db)
        con.close()
        _bump_generation(unit_db)
        q.rebuild(unit_db)
        assert calls == ["hnsw"]  # a real vector-input delta recreates

    def test_presence_helper_on_a_fresh_store_has_no_indexes(self, unit_db):
        con = q.connect(unit_db)
        con.close()
        dcon = duckdb.connect(str(unit_db.with_suffix(".duckdb")), read_only=True)
        try:
            assert q._hnsw_indexes_present(dcon) is False
        finally:
            dcon.close()


class TestHnswIndexRecord:
    """index_and_read_path_reclaim S1: the build records what the catalog
    holds for the two HNSW indexes. Real indexes on a tiny in-memory
    connection — TestHnswIndexSkip above monkeypatches both helpers away,
    so no test had ever created one."""

    @pytest.fixture()
    def vec_con(self):
        con = duckdb.connect(":memory:")
        con.execute("LOAD vss")
        for table, col, _idx in q._HNSW_SPECS:
            con.execute(f"CREATE TABLE {table} (name VARCHAR, {col} FLOAT[8])")
            con.execute(
                f"INSERT INTO {table} VALUES ('a', [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]::FLOAT[8])"  # noqa: S608  # test fixture table/col constants
            )
        yield con
        con.close()

    def test_created_indexes_stamp_ok(self, vec_con):
        outcomes = q._create_hnsw_indexes(vec_con)
        assert outcomes == {"v_embeddings": "ok", "v_note_embeddings": "ok"}
        assert q._hnsw_indexes_present(vec_con) is True
        assert q._stamp_hnsw_indexes(vec_con, outcomes) == "ok"
        row = vec_con.execute("SELECT value FROM _build_meta WHERE key='hnsw_indexes'").fetchone()
        assert row == ("ok",)

    def test_forced_create_failure_is_recorded_not_swallowed(self, vec_con, capfd):
        """A VIEW named like the table passes every skip check and fails
        only at CREATE INDEX — the path that used to end in a stderr line."""
        vec_con.execute("DROP TABLE v_embeddings")
        vec_con.execute(
            "CREATE VIEW v_embeddings AS "
            "SELECT name, emb::FLOAT[8] AS embedding FROM v_note_embeddings"
        )
        outcomes = q._create_hnsw_indexes(vec_con)
        assert outcomes == {"v_embeddings": "failed:BinderException", "v_note_embeddings": "ok"}
        assert "WARNING: HNSW index on v_embeddings skipped" in capfd.readouterr().err
        assert q._stamp_hnsw_indexes(vec_con, outcomes) == "v_embeddings=failed:BinderException"

    def test_skip_reasons_are_named(self, vec_con):
        vec_con.execute("DROP TABLE v_embeddings")
        vec_con.execute("DELETE FROM v_note_embeddings")
        assert q._create_hnsw_indexes(vec_con) == {
            "v_embeddings": "missing",
            "v_note_embeddings": "empty",
        }
        vec_con.execute("DROP TABLE v_note_embeddings")
        vec_con.execute(
            "CREATE TABLE v_note_embeddings (name VARCHAR, emb DOUBLE[8])"
        )  # not FLOAT[N]
        vec_con.execute(
            "INSERT INTO v_note_embeddings VALUES ('a', [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])"
        )
        assert q._create_hnsw_indexes(vec_con) == {
            "v_embeddings": "missing",
            "v_note_embeddings": "not-float",
        }

    def test_a_variable_size_list_is_refused_at_create_and_recorded(self, vec_con, capfd):
        """FLOAT[] passes the fixed-size guard (its type name also starts
        with ``FLOAT[``), so the refusal surfaces at CREATE INDEX."""
        vec_con.execute("DROP TABLE v_note_embeddings")
        vec_con.execute("CREATE TABLE v_note_embeddings (name VARCHAR, emb FLOAT[])")
        vec_con.execute("INSERT INTO v_note_embeddings VALUES ('a', [1.0, 0.0])")
        assert q._create_hnsw_indexes(vec_con)["v_note_embeddings"] == "failed:BinderException"
        assert "HNSW index keys must be of type FLOAT[N]" in capfd.readouterr().err

    def test_an_index_nobody_reported_skipping_reads_as_lost(self, vec_con):
        q._create_hnsw_indexes(vec_con)
        vec_con.execute("DROP INDEX idx_v_note_embeddings_emb")
        assert q._stamp_hnsw_indexes(vec_con) == "v_note_embeddings=lost"
        # a lane that believes it succeeded still reads the catalog
        assert (
            q._stamp_hnsw_indexes(vec_con, {"v_note_embeddings": "ok"}) == "v_note_embeddings=lost"
        )

    def test_persistence_pragma_failure_is_stamped(self, vec_con, capfd):
        """S8 (index_and_read_path_reclaim): a pragma failure means the
        indexes created here would not survive a reopen — recorded in the
        same outcome map, not just stderr. The happy path keeps stamping
        plain ``ok`` (no persistence component), so the format the
        writer-lane replay asserts is unchanged. A proxy, not
        monkeypatch: raw DuckDBPyConnection attributes are read-only."""

        class _NoPersistenceSet:
            def __init__(self, real):
                self._real = real

            def execute(self, sql, *a, **k):
                if "hnsw_enable_experimental_persistence" in sql:
                    raise duckdb.InvalidInputException("set blocked")
                return self._real.execute(sql, *a, **k)

        con = _NoPersistenceSet(vec_con)
        outcomes = q._create_hnsw_indexes(con)
        assert outcomes["persistence"] == "failed:InvalidInputException"
        assert outcomes["v_embeddings"] == "ok" and outcomes["v_note_embeddings"] == "ok"
        assert "WARNING: could not enable hnsw experimental persistence" in capfd.readouterr().err
        # the stamp reads the catalog through the same con; the indexes
        # exist in-process, so the persistence component carries the verdict
        assert q._stamp_hnsw_indexes(con, outcomes) == "persistence=failed:InvalidInputException"

    def test_both_writer_lanes_stamp_the_cache(self, unit_db):
        con = q.connect(unit_db)
        con.close()
        full = _meta(unit_db, "hnsw_indexes")
        # the unit store carries no vectors: the record says so, not "ok"
        assert full == "v_embeddings=empty;v_note_embeddings=empty"
        _bump_generation(unit_db)
        q.rebuild(unit_db)  # the patch lane stamps too
        assert _meta(unit_db, "hnsw_indexes") == full
