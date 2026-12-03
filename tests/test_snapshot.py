"""
Tier 3: correctness of the load-bearing maintenance script snapshot_db.py.

Uses the script's own functions against a throwaway DB (not the live one) to
prove create -> verify -> restore round-trips data faithfully.
"""

from compression import zstd  # stdlib PEP 784
import sqlite3
from pathlib import Path

import pytest

from helpers.maintenance.snapshot_db import create_snapshot, verify_snapshot


def _make_db(path: Path, n_entities: int = 5) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE entities (name TEXT PRIMARY KEY, x TEXT);"
        "CREATE TABLE relations (id INTEGER PRIMARY KEY, src TEXT, dst TEXT);"
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?,?)", [(f"e{i}", "v") for i in range(n_entities)]
    )
    conn.executemany("INSERT INTO relations (src,dst) VALUES (?,?)", [("e0", "e1"), ("e1", "e2")])
    conn.commit()
    conn.close()


def _logger():
    import logging

    return logging.getLogger("test_snapshot")


def test_snapshot_creates_zstd_and_roundtrips(tmp_path):
    db = tmp_path / "src.db"
    snap = tmp_path / "out.db.zst"
    _make_db(db, n_entities=7)

    info = create_snapshot(db, snap, _logger())
    assert snap.exists()
    assert info["compressed_bytes"] < info["source_bytes"]  # actually compressed
    # zstd magic header (0x28 B5 2F FD)
    assert snap.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"

    v = verify_snapshot(snap, db, _logger())
    assert v["match"] is True
    assert v["integrity"] == "ok"
    assert v["entities"] == 7
    assert v["relations"] == 2


def test_verify_detects_staleness(tmp_path):
    """A snapshot taken before extra rows are added must no longer match."""
    db = tmp_path / "src.db"
    snap = tmp_path / "out.db.zst"
    _make_db(db, n_entities=3)
    create_snapshot(db, snap, _logger())

    # Mutate the source after snapshotting.
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO entities VALUES (?,?)", [("extra1", "v"), ("extra2", "v")])
    conn.commit()
    conn.close()

    v = verify_snapshot(snap, db, _logger())
    assert v["match"] is False
    assert v["entities"] == 3  # snapshot still has 3
    assert v["source_entities"] == 5  # live now has 5


def test_restore_via_zstd_matches_source(tmp_path):
    """Restore path documented in the script: zstd -dc -> db, then compare counts."""
    db = tmp_path / "src.db"
    snap = tmp_path / "out.db.zst"
    restored = tmp_path / "restored.db"
    _make_db(db, n_entities=4)
    create_snapshot(db, snap, _logger())

    with zstd.open(snap, "rb") as fin, open(restored, "wb") as fout:
        fout.write(fin.read())

    rconn = sqlite3.connect(restored)
    ents = rconn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    rels = rconn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
    rconn.close()
    assert ents == 4 and rels == 2


# ---------------------------------------------------------------------------
# Parquet snapshot tests (Bundle L1)
# ---------------------------------------------------------------------------

import pyarrow.parquet as pq


def _make_db_with_data(path: Path) -> None:
    """Create a SQLite DB with multiple tables for Parquet export testing."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE entities (name TEXT PRIMARY KEY, entity_type TEXT, ticker TEXT);
        CREATE TABLE graph_edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT, edge_type TEXT, weight REAL);
        CREATE TABLE events (id INTEGER PRIMARY KEY, entity TEXT, event_type TEXT, event_date DATE);
        CREATE TABLE db_meta (key TEXT, value TEXT);
        CREATE VIRTUAL TABLE note_search USING fts5(name, content);
        """
    )
    conn.executemany(
        "INSERT INTO entities VALUES (?,?,?)",
        [
            ("Reliance", "company", "RELIANCE.NS"),
            ("TCS", "company", "TCS.NS"),
            ("Nifty50", "index", None),
        ],
    )
    conn.executemany(
        "INSERT INTO graph_edges (source, target, edge_type, weight) VALUES (?,?,?,?)",
        [("Reliance", "TCS", "co_mentioned_in", 1.0)],
    )
    conn.execute("INSERT INTO events VALUES (1, 'Reliance', 'earnings', '2026-01-15')")
    conn.execute("INSERT INTO db_meta VALUES ('version', '8')")
    conn.execute("INSERT INTO note_search (name, content) VALUES ('Reliance', 'oil and gas giant')")
    conn.commit()
    conn.close()


def test_parquet_sqlite_export_roundtrips(tmp_path):
    """SQLite tables export to Parquet and row counts match on read-back."""
    from helpers.maintenance.snapshot_db import export_parquet_sqlite

    db = tmp_path / "src.db"
    out_dir = tmp_path / "parquet" / "sqlite"
    _make_db_with_data(db)

    result = export_parquet_sqlite(db, out_dir, _logger())
    assert not result.get("skipped")
    assert "entities" in result["tables"]
    assert "note_search" not in result["tables"]  # FTS5 excluded

    # Read back and verify counts
    entities_pq = pq.read_table(out_dir / "entities.parquet")
    assert entities_pq.num_rows == 3
    edges_pq = pq.read_table(out_dir / "graph_edges.parquet")
    assert edges_pq.num_rows == 1
    events_pq = pq.read_table(out_dir / "events.parquet")
    assert events_pq.num_rows == 1
    meta_pq = pq.read_table(out_dir / "db_meta.parquet")
    assert meta_pq.num_rows == 1


def test_parquet_sqlite_excludes_fts5_shadow_tables(tmp_path):
    """FTS5 derived shadow tables (_data/_idx/_docsize/_config) must not be
    exported; the content shadow (_content) is kept so restore can rebuild
    the index via ``('rebuild')``."""
    from helpers.maintenance.snapshot_db import _list_sqlite_tables

    db = tmp_path / "src.db"
    _make_db_with_data(db)

    con = sqlite3.connect(db)
    tables = _list_sqlite_tables(con)
    con.close()
    assert "note_search" not in tables  # virtual table itself
    assert "note_search_content" in tables  # content shadow — needed for rebuild
    assert "note_search_data" not in tables  # derived shadow
    assert "note_search_idx" not in tables  # derived shadow
    assert "note_search_docsize" not in tables  # derived shadow
    assert "note_search_config" not in tables  # derived shadow
    assert "entities" in tables


def test_parquet_verify_detects_mismatch(tmp_path):
    """Verify flags when source has more rows than the Parquet snapshot."""
    from helpers.maintenance.snapshot_db import (
        export_parquet_sqlite,
        verify_parquet_snapshot,
    )

    db = tmp_path / "src.db"
    parquet_base = tmp_path / "parquet"
    _make_db_with_data(db)

    export_parquet_sqlite(db, parquet_base / "sqlite", _logger())

    # Add rows to source after snapshot
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO entities VALUES (?,?,?)",
        [("Extra1", "company", "X.NS"), ("Extra2", "company", "Y.NS")],
    )
    conn.commit()
    conn.close()

    result = verify_parquet_snapshot(parquet_base, None, db, _logger())
    assert result["match"] is False
    assert len(result["mismatches"]) > 0
    # Should mention entities mismatch
    assert any("entities" in m for m in result["mismatches"])


def test_parquet_verify_passes_on_match(tmp_path):
    """Verify passes when Parquet matches source."""
    from helpers.maintenance.snapshot_db import (
        export_parquet_sqlite,
        verify_parquet_snapshot,
    )

    db = tmp_path / "src.db"
    parquet_base = tmp_path / "parquet"
    _make_db_with_data(db)

    export_parquet_sqlite(db, parquet_base / "sqlite", _logger())
    result = verify_parquet_snapshot(parquet_base, None, db, _logger())
    assert result["match"] is True
    assert result["tables_checked"] >= 4  # entities, edges, events, db_meta
    assert result["mismatches"] == []


def test_parquet_pandas_readability(tmp_path):
    """Exported Parquet must be readable by pandas (the key portability goal)."""
    from helpers.maintenance.snapshot_db import export_parquet_sqlite

    db = tmp_path / "src.db"
    out_dir = tmp_path / "parquet" / "sqlite"
    _make_db_with_data(db)

    export_parquet_sqlite(db, out_dir, _logger())

    import pandas as pd

    df = pd.read_parquet(out_dir / "entities.parquet")
    assert len(df) == 3
    assert "name" in df.columns
    assert "ticker" in df.columns
    assert (
        df.iloc[0]["name"] == "Nifty50"
    )  # parquet now deterministically sorted by non-BLOB columns
    import pandas as pd

    assert pd.isna(df.iloc[0]["ticker"])


def test_parquet_missing_db_returns_skipped(tmp_path):
    """Export should gracefully skip if the source DB does not exist."""
    from helpers.maintenance.snapshot_db import export_parquet_sqlite

    result = export_parquet_sqlite(tmp_path / "nonexistent.db", tmp_path / "out", _logger())
    assert result.get("skipped") is True


def test_parquet_duckdb_export_order_deterministic(tmp_path):
    """maint_full_zero_churn F4: export bytes must be a pure function of
    content. A physical row reorder (what a graph rebuild does) must not
    churn the blob — previously COPY (SELECT * FROM t) leaked physical
    order into the parquet bytes (e_belongs/e_has, 2026-08-22 audit)."""
    import duckdb

    from helpers.maintenance.snapshot_db import export_parquet_duckdb

    db = tmp_path / "graph.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "CREATE TABLE e_belongs (company_name INT, sector_name INT, "
        "weight VARCHAR, properties VARCHAR, source_ref VARCHAR, "
        "valid_from VARCHAR, valid_to VARCHAR)"
    )
    # Insert deliberately out of key order.
    con.executemany(
        "INSERT INTO e_belongs VALUES (?, ?, '1.0', '{}', 'seed', NULL, NULL)",
        [(5, 100), (1, 100), (3, 100)],
    )
    con.commit()
    con.close()

    out1 = tmp_path / "snap1" / "duckdb"
    out2 = tmp_path / "snap2" / "duckdb"
    export_parquet_duckdb(db, out1, _logger())

    # Simulate a rebuild: same content, different physical order.
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE t AS SELECT * FROM e_belongs ORDER BY company_name DESC")
    con.execute("DROP TABLE e_belongs")
    con.execute("ALTER TABLE t RENAME TO e_belongs")
    con.close()

    export_parquet_duckdb(db, out2, _logger())

    a = (out1 / "e_belongs.parquet").read_bytes()
    b = (out2 / "e_belongs.parquet").read_bytes()
    assert a == b
    # And the export is in canonical (column) order, not insertion order.
    rel = (
        duckdb.connect()
        .execute(
            f"SELECT company_name FROM read_parquet('{out1 / 'e_belongs.parquet'}')"  # noqa: S608  # tmp_path-constant identifier
        )
        .fetchall()
    )
    assert [r[0] for r in rel] == [1, 3, 5]


# ---------------------------------------------------------------------------
# bulk_data_lanes S1/S2/S4 — native-arrow export/restore fidelity
# ---------------------------------------------------------------------------


def test_parquet_nullable_int_roundtrips_as_int64(tmp_path):
    """A NULLable INTEGER column must survive the snapshot as int64 with
    real nulls (pandas read_sql promoted it to float64/NaN — 1 became
    1.0 REAL on restore) and restore back to SQLite INTEGER storage."""
    from helpers.maintenance.snapshot_db import (
        export_parquet_sqlite,
        restore_sqlite_from_parquet,
    )

    db = tmp_path / "src.db"
    out_dir = tmp_path / "parquet" / "sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE kints (id INTEGER PRIMARY KEY, k INTEGER)")
    conn.executemany("INSERT INTO kints (id, k) VALUES (?,?)", [(1, 1), (2, None), (3, 2)])
    conn.commit()
    conn.close()

    export_parquet_sqlite(db, out_dir, _logger())
    schema = pq.read_schema(out_dir / "kints.parquet")
    assert str(schema.field("k").type) == "int64"  # not float64
    assert schema.field("k").nullable

    target = tmp_path / "restored.db"
    restore_sqlite_from_parquet(out_dir, target, _logger())
    rconn = sqlite3.connect(target)
    got = rconn.execute("SELECT id, typeof(k) FROM kints ORDER BY id").fetchall()
    rconn.close()
    assert got == [(1, "integer"), (2, "null"), (3, "integer")]


def test_restore_refuses_bracket_escape_column(tmp_path):
    """SNAP-1 twin (SQLite restore): a parquet column name carrying a
    bracket escape must be refused by the column whitelist before any SQL
    is built.

    Probe result (2026-12-03, sqlite 3.50.4 / py 3.14): even a crafted
    `]`-containing name cannot execute injected SQL through the restore
    INSERT, because sqlite3.executemany rejects multi-statement strings
    ("You can only execute one statement at a time") and the injected tail
    stays inside the statement's tail comment. The guard is still the
    whitelist: `bad_cols` refuses anything not a plain identifier that is a
    real schema column, so restore fails loudly instead of depending on
    the driver's parser.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq
    from helpers.maintenance.snapshot_db import restore_sqlite_from_parquet

    src = tmp_path / "parquet" / "sqlite"
    src.mkdir(parents=True)
    (tmp_path / "parquet" / "_schema.sqlite.sql").write_text("CREATE TABLE t (a TEXT);")
    pq.write_table(pa.table({"a]) SELECT 1; DROP TABLE t; --": ["x"]}), src / "t.parquet")

    with pytest.raises(ValueError, match="UNEXPECTED SNAPSHOT COLUMN"):
        restore_sqlite_from_parquet(src, tmp_path / "restored.db", _logger())


def test_parquet_nan_and_null_double_restore_null(tmp_path):
    """Both NULL and NaN in a REAL column restore to SQLite NULL — the S2
    NaN guard makes the old accidental pandas-laundering + SQLite
    NaN→NULL coercion explicit and deterministic."""
    from helpers.maintenance.snapshot_db import (
        export_parquet_sqlite,
        restore_sqlite_from_parquet,
    )

    db = tmp_path / "src.db"
    out_dir = tmp_path / "parquet" / "sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE dbls (id INTEGER PRIMARY KEY, v REAL)")
    conn.executemany(
        "INSERT INTO dbls (id, v) VALUES (?,?)",
        [(1, None), (2, float("nan")), (3, 1.5)],
    )
    conn.commit()
    conn.close()

    export_parquet_sqlite(db, out_dir, _logger())
    target = tmp_path / "restored.db"
    restore_sqlite_from_parquet(out_dir, target, _logger())
    rconn = sqlite3.connect(target)
    got = rconn.execute("SELECT id, typeof(v), v FROM dbls ORDER BY id").fetchall()
    rconn.close()
    assert got[0] == (1, "null", None)
    assert got[1] == (2, "null", None)  # NaN → NULL, deterministically
    assert got[2] == (3, "real", 1.5)


def test_parquet_export_mixed_storage_class_fails_loud(tmp_path):
    """A TEXT value parked in an INTEGER column must fail the export with
    the typeof() diagnostic (pandas silently re-typed it to object)."""
    import pytest

    from helpers.maintenance.snapshot_db import (
        ParquetExportError,
        export_parquet_sqlite,
    )

    db = tmp_path / "src.db"
    out_dir = tmp_path / "parquet" / "sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE mixed (id INTEGER PRIMARY KEY, v)")
    conn.executemany("INSERT INTO mixed (id, v) VALUES (?,?)", [(1, 5), (2, "text")])
    conn.commit()
    conn.close()

    with pytest.raises(ParquetExportError, match=r"\[mixed\].\[v\].*typeof"):
        export_parquet_sqlite(db, out_dir, _logger())


def test_sources_duckdb_export_restore_roundtrip(tmp_path):
    """D15: sources.duckdb (exchange_listings + mca_cin + views) round-trips
    through the parquet snapshot with its OWN manifest and schema file —
    never through helpers.graph.query.MATERIALISED_TABLES (that manifest
    belongs to graph.duckdb and its drop pass would clobber sources)."""
    import duckdb

    from helpers.maintenance.snapshot_db import (
        SOURCES_TABLES,
        _verify_parquet_duckdb_side,
        export_parquet_duckdb,
        restore_duckdb_from_parquet,
    )

    src = tmp_path / "sources.duckdb"
    con = duckdb.connect(str(src))
    con.execute("CREATE TABLE exchange_listings (isin VARCHAR, name VARCHAR, segment VARCHAR)")
    con.execute(
        "INSERT INTO exchange_listings VALUES ('INE1', 'Alpha', 'sme'), ('INE2', 'Beta', 'main')"
    )
    con.execute("CREATE TABLE mca_cin (entity_name VARCHAR, cin VARCHAR)")
    con.execute("INSERT INTO mca_cin VALUES ('Alpha', 'L00000KA2000PLC000001')")
    con.execute("CREATE TABLE index_constituents (index_name VARCHAR, symbol VARCHAR, as_of DATE)")
    con.execute("INSERT INTO index_constituents VALUES ('Nifty 50', 'RELIANCE', '2026-09-18')")
    con.execute("CREATE VIEW vw_sme AS SELECT * FROM exchange_listings WHERE segment = 'sme'")
    con.close()

    pq_root = tmp_path / "parquet"
    pq_dir = pq_root / "sources"
    export_parquet_duckdb(
        src,
        pq_dir,
        _logger(),
        manifest=SOURCES_TABLES,
        schema_filename="_schema.sources.sql",
    )
    assert (pq_root / "_schema.sources.sql").exists()
    assert {p.name for p in pq_dir.glob("*.parquet")} == {
        "exchange_listings.parquet",
        "mca_cin.parquet",
        "index_constituents.parquet",
    }

    # verify side: row counts match live vs snapshot tree
    res = _verify_parquet_duckdb_side(pq_root, src, _logger(), subdir="sources")
    assert res["tables_checked"] == 3 and res["mismatches"] == []

    # restore into a FRESH target: schema (tables + view) replays, rows load
    tgt = tmp_path / "restored.duckdb"
    out = restore_duckdb_from_parquet(pq_dir, tgt, _logger(), schema_filename="_schema.sources.sql")
    assert out["tables"] == {
        "exchange_listings": 2,
        "mca_cin": 1,
        "index_constituents": 1,
    }
    rc = duckdb.connect(str(tgt), read_only=True)
    vw_row = rc.execute("SELECT COUNT(*) FROM vw_sme").fetchone()
    assert vw_row is not None and vw_row[0] == 1
    rc.close()
