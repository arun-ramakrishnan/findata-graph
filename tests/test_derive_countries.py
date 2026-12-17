#!/usr/bin/env python3
"""Tests for helpers/graph/derive_countries.py (country layer C1).

Two edge layers off one signal (S2 rework 2026-12-04):
  * ``home_country``  company -> country  (the home market)
  * ``listed_in``     company -> exchange (the listing venue)

Mirroring test_derive_themes:
  * classify_ticker / classify_venue / derive_rows are pure over ticker
    strings + a seeded DB — these pin the CONSERVATION contract: unmapped
    dotted suffixes and no-ticker companies are never guessed (worklist),
    the audited ADR/OTC overrides never land in the usa bucket, and a
    plain symbol never gets a venue edge.
  * create_*_entities / apply_edges / retype_legacy_country_edges hit a
    temp SQLite DB — these pin idempotency (INSERT OR IGNORE), the
    country/exchange entity contract and the one-shot retype of the
    pre-rework company -> country ``listed_in`` rows.
"""

from __future__ import annotations

import json
import sqlite3

from helpers.graph import derive_countries as dc  # noqa: E402
from tests.schema import EDGES_12COL, ENTITIES_8COL, ENTITY_TAGS  # noqa: E402


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript("".join([ENTITIES_8COL, EDGES_12COL, ENTITY_TAGS]))
    return conn


def _seed(conn: sqlite3.Connection, rows: list[tuple[str, str | None]]) -> None:
    conn.executemany(
        "INSERT INTO entities (name, entity_type, ticker) VALUES (?, 'company', ?)",
        rows,
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# Ticker classification (no DB)                                               #
# --------------------------------------------------------------------------- #
class TestClassifyTicker:
    def test_india_suffixes(self):
        for t in ("RELIANCE.NS", "BEL.BO", "X.NSE", "Y.BSE"):
            assert dc.classify_ticker(t) == ("india", f"suffix:{t[t.rfind('.') :]}"), t

    def test_foreign_suffixes(self):
        assert dc.classify_ticker("005930.KS")[0] == "south_korea"
        assert dc.classify_ticker("060230.KQ")[0] == "south_korea"  # KOSDAQ
        assert dc.classify_ticker("4188.T")[0] == "japan"
        assert dc.classify_ticker("2356.TW")[0] == "taiwan"
        assert dc.classify_ticker("HEI.DE")[0] == "germany"
        assert dc.classify_ticker("1810.HK")[0] == "hong_kong"

    def test_plain_default_is_usa(self):
        assert dc.classify_ticker("WMT") == ("usa", "plain:default")
        assert dc.classify_ticker("NVDA") == ("usa", "plain:default")

    def test_plain_adr_overrides(self):
        """The audited ADR/OTC lines must NOT default to usa."""
        for t, country in [
            ("DEO", "uk"),
            ("GSK", "uk"),
            ("UL", "uk"),
            ("BABA", "china"),
            ("BIDU", "china"),
            ("NVS", "switzerland"),
            ("SNY", "france"),
            ("TTE", "france"),
            ("JTEKY", "japan"),
            ("SLF", "canada"),
            ("VLVLY", "sweden"),
            ("VFS", "vietnam"),
        ]:
            assert dc.classify_ticker(t) == (country, "plain:override"), t

    def test_unmapped_dotted_suffix_is_never_guessed(self):
        assert dc.classify_ticker("FOO.ZZ") == (None, "unmapped_suffix")

    def test_every_mapped_suffix_names_one_venue(self):
        """The two maps share a key set: a home market always has a venue."""
        assert set(dc.TICKER_SUFFIX_TO_EXCHANGE) == set(dc.TICKER_SUFFIX_TO_COUNTRY)


class TestClassifyVenue:
    def test_suffix_routes_to_the_exchange(self):
        assert dc.classify_venue("TCS.NS") == ("National Stock Exchange", "suffix:.NS")
        assert dc.classify_venue("BEL.BO") == ("Bombay Stock Exchange", "suffix:.BO")
        assert dc.classify_venue("6758.T") == ("Tokyo Stock Exchange", "suffix:.T")
        assert dc.classify_venue("005930.KS") == ("Korea Exchange", "suffix:.KS")
        assert dc.classify_venue("060230.KQ") == ("KOSDAQ", "suffix:.KQ")
        assert dc.classify_venue("RY.TO") == ("Toronto Stock Exchange", "suffix:.TO")

    def test_plain_ticker_has_no_venue(self):
        """A plain symbol trades in the US, but the symbol does not say
        which venue — never guessed."""
        assert dc.classify_venue("WMT") == (None, "plain_ticker")

    def test_no_ticker_and_unmapped(self):
        assert dc.classify_venue(None) == (None, "no_ticker")
        assert dc.classify_venue("") == (None, "no_ticker")
        assert dc.classify_venue("FOO.ZZ") == (None, "unmapped_suffix")

    def test_venues_are_never_the_operating_companies(self):
        """NSE / BSE / Euronext are listed operators (companies); the
        venue rows are named after the exchanges."""
        assert not dc.EXCHANGE_VOCABULARY & {"NSE", "BSE", "Euronext"}
        expected = set(dc.TICKER_SUFFIX_TO_EXCHANGE.values()) | set(
            dc.MASTER_EXCHANGE_NAMES.values()
        )
        assert dc.EXCHANGE_VOCABULARY == expected
        # the master names are venues, never the operating companies either
        assert not dc.EXCHANGE_VOCABULARY & {"Nasdaq Inc", "NYSE", "Intercontinental Exchange"}

    def test_no_ticker(self):
        assert dc.classify_ticker(None) == (None, "no_ticker")
        assert dc.classify_ticker("") == (None, "no_ticker")
        assert dc.classify_ticker("   ") == (None, "no_ticker")


# --------------------------------------------------------------------------- #
# Derivation (seeded DB)                                                      #
# --------------------------------------------------------------------------- #
class TestDeriveRows:
    def test_partition_edges_and_worklist(self):
        conn = _conn()
        try:
            _seed(
                conn,
                [
                    ("Tata Consultancy Services", "TCS.NS"),
                    ("Walmart", "WMT"),
                    ("Diageo plc", "DEO"),
                    ("Unlisted PSU Co", None),
                ],
            )
            home, venue, worklist, counts = dc.derive_rows(conn)
            assert counts == {"india": 1, "usa": 1, "uk": 1}
            assert len(home) == 3
            targets = {e[0]: e[1] for e in home}
            assert targets["Tata Consultancy Services"] == "india"
            assert targets["Walmart"] == "usa"
            assert targets["Diageo plc"] == "uk"  # override, not usa
            # venue layer: the suffixed ticker only (plain symbols have none)
            assert [(e[0], e[1]) for e in venue] == [
                ("Tata Consultancy Services", "National Stock Exchange")
            ]
            assert venue[0][2] == {"ticker": "TCS.NS", "via": "suffix:.NS"}
            assert venue[0][3] == dc.SOURCE_REF
            # The no-ticker company is worklisted, never guessed.
            assert [w["name"] for w in worklist] == ["Unlisted PSU Co"]
            assert worklist[0]["reason"] == "no_ticker"
        finally:
            conn.close()

    def test_worklist_carries_geography_tag_hint(self):
        conn = _conn()
        try:
            _seed(conn, [("Unlisted PSU Co", None)])
            conn.execute(
                "INSERT INTO entity_tags (entity_name, tag) "
                "VALUES ('Unlisted PSU Co', 'geography/india')"
            )
            conn.commit()
            _, _, worklist, _ = dc.derive_rows(conn)
            assert worklist[0]["geography_tag"] == "geography/india"
        finally:
            conn.close()

    def test_edge_properties_carry_ticker_and_via(self):
        conn = _conn()
        try:
            _seed(conn, [("Walmart", "WMT")])
            home, venue, _, _ = dc.derive_rows(conn)
            assert home[0][2] == {"ticker": "WMT", "via": "plain:default"}
            assert home[0][3] == dc.HOME_SOURCE_REF
            assert venue == []  # no venue edge for a plain symbol
        finally:
            conn.close()

    def test_plain_symbol_venue_from_master(self, monkeypatch):
        """The master says which venue a plain US symbol trades on (R1)."""
        monkeypatch.setattr(dc, "master_symbol_venues", lambda conn: {"WMT": "NYSE"})
        conn = _conn()
        try:
            _seed(conn, [("Walmart", "WMT")])
            _, venue, worklist, _ = dc.derive_rows(conn)
            assert venue == [
                (
                    "Walmart",
                    "New York Stock Exchange",
                    {"ticker": "WMT", "via": "plain:master"},
                    dc.SOURCE_REF,
                )
            ]
            assert worklist == []
        finally:
            conn.close()

    def test_instrument_series_resolves_through_base(self, monkeypatch):
        """A warrant/unit/rights series inherits its base symbol's venue (R2)."""
        monkeypatch.setattr(
            dc, "master_symbol_venues", lambda conn: {"PORT": "NYSE", "NSTR": "NYSEAMER"}
        )
        conn = _conn()
        try:
            _seed(
                conn,
                [
                    ("Southport warrants", "PORT.W"),
                    ("NorthStar warrants", "NSTR.W"),
                    ("Mystery units", "ZZZZ.U"),
                ],
            )
            home, venue, worklist, _ = dc.derive_rows(conn)
            v = {e[0]: (e[1], e[2]["via"]) for e in venue}
            assert v["Southport warrants"] == ("New York Stock Exchange", "instrument:.W:master")
            assert v["NorthStar warrants"] == ("NYSE American", "instrument:.W:master")
            assert {e[0]: e[1] for e in home}["Southport warrants"] == "usa"
            assert [w["name"] for w in worklist] == ["Mystery units"]
            assert worklist[0]["reason"] == "instrument_suffix_no_base"
        finally:
            conn.close()


# --------------------------------------------------------------------------- #
# DB-backed: entity creation + idempotent edge apply                          #
# --------------------------------------------------------------------------- #
class TestApplyAndIdempotency:
    def test_create_country_entities_idempotent(self):
        conn = _conn()
        try:
            n1 = dc.create_country_entities(conn, ["india", "usa"], apply=True)
            assert n1 == 2
            n2 = dc.create_country_entities(conn, ["india", "usa"], apply=True)
            assert n2 == 0
            kinds = conn.execute(
                "SELECT name FROM entities WHERE entity_type='country' ORDER BY name"
            ).fetchall()
            assert [k[0] for k in kinds] == ["india", "usa"]
        finally:
            conn.close()

    def test_create_exchange_entities_idempotent(self):
        conn = _conn()
        try:
            venues = ["National Stock Exchange", "Tokyo Stock Exchange"]
            assert dc.create_exchange_entities(conn, venues, apply=True) == 2
            assert dc.create_exchange_entities(conn, venues, apply=True) == 0
            assert dc.create_exchange_entities(conn, venues, apply=False) == 2  # dry-run count
            rows = conn.execute(
                "SELECT name, entity_type, file_path FROM entities"
                " WHERE entity_type='exchange' ORDER BY name"
            ).fetchall()
            assert rows == [
                ("National Stock Exchange", "exchange", None),
                ("Tokyo Stock Exchange", "exchange", None),
            ]
        finally:
            conn.close()

    def test_retype_moves_only_the_legacy_country_rows(self):
        conn = _conn()
        try:
            conn.executemany(
                "INSERT INTO graph_edges (source, target, edge_type, source_ref) VALUES (?, ?, ?, ?)",
                [
                    ("TCS", "india", "listed_in", dc.LEGACY_SOURCE_REF),  # pre-rework
                    ("WMT", "usa", "listed_in", dc.LEGACY_SOURCE_REF),  # pre-rework
                    ("TCS", "National Stock Exchange", "listed_in", dc.SOURCE_REF),  # venue
                ],
            )
            conn.commit()
            assert dc.retype_legacy_country_edges(conn, apply=False) == 2  # dry-run count
            assert dc.retype_legacy_country_edges(conn, apply=True) == 2
            assert dc.retype_legacy_country_edges(conn, apply=True) == 0  # idempotent
            rows = conn.execute(
                "SELECT source, target, edge_type FROM graph_edges ORDER BY edge_type, source"
            ).fetchall()
            assert rows == [
                ("TCS", "india", "home_country"),
                ("WMT", "usa", "home_country"),
                ("TCS", "National Stock Exchange", "listed_in"),
            ]
        finally:
            conn.close()

    def test_apply_edges_then_rerun_inserts_no_duplicates(self):
        conn = _conn()
        try:
            dc.create_country_entities(conn, ["india"], apply=True)
            edges = [
                (
                    "TCS",
                    "india",
                    {"ticker": "TCS.NS", "via": "suffix:.NS"},
                    dc.HOME_SOURCE_REF,
                )
            ]
            n1 = dc.apply_typed_edges(
                edges, edge_type=dc.HOME_EDGE_TYPE, symmetric=0, conn=conn, dry_run=False
            )
            assert n1 == 1
            n2 = dc.apply_typed_edges(
                edges, edge_type=dc.HOME_EDGE_TYPE, symmetric=0, conn=conn, dry_run=False
            )
            assert n2 == 0
            count = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type='home_country'"
            ).fetchone()[0]
            assert count == 1
        finally:
            conn.close()

    def test_dry_run_writes_nothing(self):
        conn = _conn()
        try:
            edges = [("TCS", "india", {}, "test")]
            n = dc.apply_typed_edges(
                edges, edge_type=dc.HOME_EDGE_TYPE, symmetric=0, conn=conn, dry_run=True
            )
            assert n == 1
            count = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE edge_type='home_country'"
            ).fetchone()[0]
            assert count == 0
        finally:
            conn.close()


# --------------------------------------------------------------------------- #
# Worklist write                                                              #
# --------------------------------------------------------------------------- #
def test_write_worklist(tmp_path):
    path = tmp_path / "country_worklist.json"
    worklist = [
        {
            "name": "B",
            "ticker": None,
            "sector": None,
            "geography_tag": None,
            "reason": "no_ticker",
        },
        {
            "name": "A",
            "ticker": "FOO.ZZ",
            "sector": None,
            "geography_tag": None,
            "reason": "unmapped_suffix",
        },
    ]
    n = dc.write_worklist(worklist, path)
    assert n == 2
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["count"] == 2
    assert [c["name"] for c in data["companies"]] == ["A", "B"]  # sorted
    assert data["companies"][0]["reason"] == "unmapped_suffix"


def test_default_worklist_path_follows_the_module_constant(tmp_path, monkeypatch):
    """No explicit path -> ``WORKLIST`` as it is NOW, not as it was at
    import: the hermetic maint chain repoints the constant and must not
    touch the tracked vault file (qa rewrote it on every run)."""
    redirected = tmp_path / "sandbox" / "country_worklist.json"
    monkeypatch.setattr(dc, "WORKLIST", redirected)
    n = dc.write_worklist([{"name": "B", "reason": "no_ticker"}])
    assert n == 1
    assert redirected.is_file()


class TestWorklistParking:
    """review-kit S4: parked companies are suppressed on export."""

    def test_write_worklist_filters_parked(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dc, "PARKING_JOURNAL", tmp_path / "wp" / "countries" / "journal.jsonl")
        from helpers.core.review_kit import park_items

        park_items(dc.PARKING_JOURNAL, ["Unlisted PSU Co"], key_field="name")
        out = tmp_path / "wl.json"
        n = dc.write_worklist(
            [
                {"name": "Unlisted PSU Co", "reason": "no_ticker"},
                {"name": "Other Co", "reason": "unmapped_suffix"},
            ],
            out,
        )
        assert n == 1
        payload = json.loads(out.read_text())
        assert [w["name"] for w in payload["companies"]] == ["Other Co"]
        assert payload["count"] == 1 and payload["parked"] == 1
