"""Unit tests for helpers/maintenance/ticker_normalise.py.

The S1–S9 slices share one script because they touch the same rows; these
tests pin the routing decisions on a tiny in-memory store (no live
``memory/`` access — hermeticity watch) and the note-rewrite conventions
(unquoted ``ticker:``, ``listed: false`` dropped on fill).
"""

from __future__ import annotations

import sqlite3

import pytest

from helpers.maintenance import ticker_normalise as tn


def _row(exchange: str, symbol: str, name: str, isin: str | None = None) -> dict:
    return {
        "exchange": exchange,
        "symbol": symbol,
        "name": name,
        "isin": isin,
        "segment": "main",
        "asset_type": "equity",
        "fetched_at": "2026-12-04",
    }


@pytest.fixture()
def con():
    c = sqlite3.connect(":memory:")
    c.execute(
        "create table entities(name text primary key, entity_type text, ticker text,"
        " file_path text)"
    )
    c.execute(
        "create table entity_identifiers(entity_name text, identifier_type text,"
        " identifier_value text)"
    )
    yield c
    c.close()


def _company(con, name, ticker, isin=None, path="note.md"):
    con.execute("insert into entities values (?, 'company', ?, ?)", (name, ticker, path))
    if isin:
        con.execute("insert into entity_identifiers values (?, 'isin', ?)", (name, isin))


class TestHelpers:
    def test_slug_stem_and_ratio(self):
        assert tn.slug("L&T Infotech Ltd.") == "l t infotech ltd"
        assert tn.stem("Greenleaf Envirotech") == tn.stem("Greenleaf Envirotech Ltd.")
        assert tn.name_ratio("Trident Techlabs", "Trident Techlabs Limited") == 1.0
        assert 0.8 < tn.name_ratio("Kaveri Seeds", "kaveri seed co") < 1.0
        assert tn.name_ratio("", "x") == 0.0

    def test_qline_verified_listed_on_nse_sme(self):
        # The 2026-12-04 web pass called Q-Line Biotech private; the NSE SME
        # master has QLINE (INE1G2W01011) and the note itself said "Listed on
        # NSE SME (ticker not yet captured)". The master wins a web guess.
        assert tn.VERIFIED_TICKERS["Q-Line Biotech"][0] == "QLINE.NS"

    def test_yahoo_ticker_conventions(self):
        assert tn.yahoo_ticker("NSE", "TCS") == "TCS.NS"
        assert tn.yahoo_ticker("BSE", "532540") == "532540.BO"
        assert tn.yahoo_ticker("NASDAQ", "ANT") == "ANT"  # US tickers are bare
        assert tn.yahoo_ticker("KRX", "004800.KS") == "004800.KS"
        assert tn.yahoo_ticker("TTSE", "AMCL") is None  # no Yahoo suffix


class TestPlanS1:
    def _masters(self, *nse, bse=()):
        return {"NSE": list(nse), "BSE": list(bse)}

    def test_move_by_symbol(self, con):
        _company(con, "Kaveri Seed Company", "KSCL.BO")
        plan = tn.plan_s1(con, self._masters(_row("NSE", "KSCL", "Kaveri Seed Co.")))
        assert [r["new"] for r in plan["move"]] == ["KSCL.NS"]
        assert plan["move"][0]["via"] == "symbol"
        assert not plan["review"] and not plan["conflict"]

    def test_review_on_symbol_only_name_mismatch(self, con):
        _company(con, "Some Unrelated Firm", "CYBERMEDIA.BO")
        plan = tn.plan_s1(
            con, self._masters(_row("NSE", "CYBERMEDIA", "Cyber Media (India) Limited"))
        )
        assert not plan["move"]
        assert plan["review"][0]["reason"] == "symbol-only match fails the name check"

    def test_bse_only_when_no_nse_twin(self, con):
        _company(con, "NSDL", "NSDL.BO")
        plan = tn.plan_s1(con, self._masters())
        assert [r["name"] for r in plan["bse_only"]] == ["NSDL"]

    def test_conflict_when_new_ticker_held_by_another_entity(self, con):
        _company(con, "Fredun Pharma", "FREDUN.BO")
        _company(con, "Fredun Pharmaceuticals", "FREDUN.NS", isin="INE194R01017")
        plan = tn.plan_s1(con, self._masters(_row("NSE", "FREDUN", "Fredun Pharmaceuticals")))
        assert not plan["move"]
        assert "already held by Fredun Pharmaceuticals" in plan["conflict"][0]["reason"]

    def test_route_by_entity_isin_beats_symbol(self, con):
        _company(con, "Hy Tech Engineers", "544891.BO", isin="INE0J9O01015")
        masters = self._masters(_row("NSE", "HTEL", "Hy-Tech Engineers", "INE0J9O01015"))
        plan = tn.plan_s1(con, masters)
        assert plan["move"][0]["new"] == "HTEL.NS"
        assert plan["move"][0]["via"] == "isin:entity"

    def test_route_by_bse_master_isin(self, con):
        _company(con, "Gandhi Special Tubes", "513108.BO")
        masters = self._masters(
            _row("NSE", "GANDHITUBE", "Gandhi Special Tubes Ltd.", "INE485A01012"),
            bse=(_row("BSE", "513108", "Gandhi Special Tubes Ltd.", "INE485A01012"),),
        )
        plan = tn.plan_s1(con, masters)
        assert plan["move"][0]["via"] == "isin:bse-master"

    def test_converge_lists_notes_that_disagree_on_staying_listings(self, con):
        _company(con, "NSDL", "NSDL.BO")
        plan = tn.plan_s1(con, self._masters())
        # no note on disk -> note_ticker None != the entity ticker
        assert [r["target"] for r in plan["converge"]] == ["NSDL.BO"]


class TestNoteRewrite:
    def _note(self, tmp_path, ticker_line, extra="listed: false\n") -> object:
        p = tmp_path / "Note.md"
        p.write_text(
            f"---\ntitle: X\n{ticker_line}\n{extra}last_modified: '2026-01-01'\n---\nbody\n",
            encoding="utf-8",
        )
        return p

    def test_fill_from_null_drops_listed_false_and_bumps_date(self, tmp_path):
        p = self._note(tmp_path, "ticker: null")
        assert tn._rewrite_note_ticker(str(p), "HEROMOTORS.NS", "2026-12-04") is True
        text = p.read_text(encoding="utf-8")
        assert "ticker: HEROMOTORS.NS\n" in text  # unquoted: corpus convention
        assert "listed:" not in text
        assert "last_modified: '2026-12-04'" in text
        assert tn._note_ticker(str(p)) == "HEROMOTORS.NS"

    def test_old_value_must_match(self, tmp_path):
        p = self._note(tmp_path, "ticker: OLD.BO")
        assert tn._rewrite_note_ticker(str(p), "NEW.NS", "2026-12-04", old="OTHER.BO") is False
        assert tn._rewrite_note_ticker(str(p), "NEW.NS", "2026-12-04", old="OLD.BO") is True

    def test_keeps_listed_true(self, tmp_path):
        p = self._note(tmp_path, "ticker: null", extra="listed: true\n")
        assert tn._rewrite_note_ticker(str(p), "X.NS", "2026-12-04") is True
        assert "listed: true" in p.read_text(encoding="utf-8")
