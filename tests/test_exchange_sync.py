"""Tests for helpers/maintenance/exchange_sync.py (D19)."""

import argparse
import datetime
import io
import json
import sqlite3
import sys
import zipfile

import duckdb
import openpyxl
import pytest

from helpers.maintenance import exchange_sync as xs


DEF = (
    "create table exchange_listings (isin varchar, name varchar, industry varchar,"
    " asset_type varchar, exchange varchar, segment varchar, symbol varchar,"
    " fetched_at date)"
)


def make_con():
    con = duckdb.connect(":memory:")
    con.execute(DEF)
    return con


def test_clean_name_strips_suffixes():
    assert xs.clean_name("Reliance Industries Ltd.") == "Reliance Industries"
    assert xs.clean_name("Foo Pvt. Ltd") == "Foo"
    assert xs.clean_name("Foo Private Limited") == "Foo"
    assert xs.clean_name("Bar (I) Limited") == "Bar (I)"
    assert xs.clean_name("") == ""


def test_normalized_name_underscore_form():
    assert xs.normalized_name("Bajaj Finserv") == "Bajaj_Finserv"
    assert xs.normalized_name("Arrowstreet Capital, Limited Partnership") == (
        "Arrowstreet_Capital_Limited_Partnership"
    )
    # D19 (2026-09-16): listing names must not leak punctuation — the
    # integrity check's normalization contract ([A-Za-z0-9_] only).
    assert xs.normalized_name("Adhiraj Distributors Ltd (ITP)") == ("Adhiraj_Distributors_Ltd_ITP")
    assert xs.normalized_name("ICICI Prudential Nifty EV & New Age Automotive ETF") == (
        "ICICI_Prudential_Nifty_EV_New_Age_Automotive_ETF"
    )
    assert xs.normalized_name("iSIF Hybrid Long-Short Fund - Growth") == (
        "iSIF_Hybrid_Long_Short_Fund_Growth"
    )
    assert xs.normalized_name("Dummy India Glycols ltd. 1") == "Dummy_India_Glycols_ltd_1"


def test_fold_new_and_idempotent():
    con = make_con()
    rows = [
        {
            "exchange": "LSE",
            "symbol": "AZN",
            "name": "AstraZeneca",
            "segment": "ftse100",
            "asset_type": "equity",
        }
    ]
    new, gone = xs.fold(con, rows, "2026-09-16", apply=True)
    assert len(new) == 1 and gone == []
    new2, _ = xs.fold(con, rows, "2026-09-16", apply=True)
    assert new2 == []  # idempotent
    n, stamp = con.execute("select count(*), max(fetched_at) from exchange_listings").fetchone()
    assert n == 1 and str(stamp) == "2026-09-16"


def test_fold_refreshes_existing_row_metadata():
    # S9 (2026-12-04): an insert-only fold carried the D16 backfill's
    # pseudo-ISINs ('NSE:<SYMBOL>') forever — a later fetch must refresh them.
    con = make_con()
    con.execute(
        "insert into exchange_listings values ('NSE:AZN', 'Astra Zeneca', null, 'equity',"
        " 'LSE', 'ftse100', 'AZN', '2026-09-15')"
    )
    rows = [
        {
            "exchange": "LSE",
            "symbol": "AZN",
            "isin": "GB0009895292",
            "name": "AstraZeneca",
            "industry": "pharma",
            "segment": "ftse100",
            "asset_type": "equity",
        }
    ]
    new, gone = xs.fold(con, rows, "2026-12-04", apply=True)
    assert new == [] and gone == []
    isin, name, ind, stamp = con.execute(
        "select isin, name, industry, fetched_at from exchange_listings"
    ).fetchone()
    assert (isin, name, ind) == ("GB0009895292", "AstraZeneca", "pharma")
    assert str(stamp) == "2026-12-04"


def test_fold_blank_master_values_do_not_clobber():
    con = make_con()
    con.execute(
        "insert into exchange_listings values ('GB0009895292', 'AstraZeneca', 'pharma',"
        " 'equity', 'LSE', 'ftse100', 'AZN', '2026-09-15')"
    )
    rows = [{"exchange": "LSE", "symbol": "AZN", "segment": "ftse100", "asset_type": "equity"}]
    xs.fold(con, rows, "2026-12-04", apply=True)
    isin, name, ind = con.execute("select isin, name, industry from exchange_listings").fetchone()
    assert (isin, name, ind) == ("GB0009895292", "AstraZeneca", "pharma")


def test_fold_guard_ignores_other_asset_types():
    # S8: the equity master must neither flag debt rows sharing the segment
    # `gone` nor insert a duplicate beside a stored row of another asset class
    # (2026-12-04: the first guard draft doubled BSE 750942 other/equity).
    con = make_con()
    con.execute(
        "insert into exchange_listings values (null, '7.95% GOI 2032', null, 'debt',"
        " 'BSE', 'main', '800123', '2026-09-15')"
    )
    con.execute(
        "insert into exchange_listings values ('INE680A20011', 'Old Co', null, 'other',"
        " 'BSE', 'main', '750942', '2026-09-15')"
    )
    rows = [
        {"exchange": "BSE", "symbol": "RELIANCE", "segment": "main", "asset_type": "equity"},
        {
            "exchange": "BSE",
            "symbol": "750942",
            "name": "New Co",
            "segment": "main",
            "asset_type": "equity",
        },
    ]
    new, gone = xs.fold(con, rows, "2026-12-04", apply=True)
    assert [r["symbol"] for r in new] == ["RELIANCE"] and gone == []
    assert con.execute("select count(*) from exchange_listings").fetchone()[0] == 3


def test_fold_flags_gone_symbols():
    con = make_con()
    con.execute(
        "insert into exchange_listings values (null, \u0027Old Co\u0027, null, \u0027equity\u0027, \u0027LSE\u0027, \u0027ftse100\u0027, \u0027OLD\u0027, null)"
    )
    rows = [
        {
            "exchange": "LSE",
            "symbol": "AZN",
            "name": "AstraZeneca",
            "segment": "ftse100",
            "asset_type": "equity",
        }
    ]
    new, gone = xs.fold(con, rows, "2026-09-16", apply=True)
    assert len(new) == 1
    assert gone == [{"exchange": "LSE", "symbol": "OLD", "segment": "ftse100"}]


WIKI_HTML = """<html><body>
<table class="wikitable"><tr><th>Year</th><th>Close</th></tr>
<tr><td>2024</td><td>8,000</td></tr></table>
<table class="wikitable"><tr><th>Company</th><th>Ticker</th></tr>
<tr><td>Shell plc</td><td>SHEL</td></tr>
<tr><td>AstraZeneca</td><td>AZN</td></tr></table>
</body></html>"""


def test_pick_wiki_table_ignores_history_decoy():
    result = xs.pick_wiki_table(WIKI_HTML)
    assert result is not None  # None only when no wikitable exists
    hdr, trs = result
    assert hdr[0] == "company" and len(trs) == 3


def test_parse_wiki_table_pairs():
    pairs = xs.parse_wiki_table(WIKI_HTML)
    assert ("SHEL", "Shell plc") in pairs and ("AZN", "AstraZeneca") in pairs


def _mini_xlsx() -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "xl/sharedStrings.xml",
            "<sst><si><t>Stock Code</t></si><si><t>Name</t></si>"
            "<si><t>Equity</t></si><si><t>00700</t></si>"
            "<si><t>Tencent</t></si><si><t>Debt</t></si></sst>",
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<ws><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c>'
            '<c t="s"><v>2</v></c></row>'
            '<row><c t="s"><v>3</v></c><c t="s"><v>4</v></c>'
            '<c t="s"><v>2</v></c></row>'
            '<row><c t="s"><v>3</v></c><c t="s"><v>4</v></c>'
            '<c t="s"><v>5</v></c></row></ws>',
        )
    return buf.getvalue()


def test_parse_hkex_filters_non_equity():
    rows = xs.parse_hkex_xlsx(_mini_xlsx())
    assert len(rows) == 1
    assert rows[0]["symbol"] == "00700" and rows[0]["name"] == "Tencent"
    assert rows[0]["exchange"] == "HKEX"


def test_seed_stubs_dedupe_and_skip_short():
    con = sqlite3.connect(":memory:")
    con.execute(
        "create table entities (name text primary key, ticker text,"
        " normalized_name text, entity_type text)"
    )
    rows = [
        {
            "exchange": "LSE",
            "symbol": "AZN",
            "name": "AstraZeneca plc",
            "segment": "ftse100",
        },
        {"exchange": "LSE", "symbol": "X", "name": "AB", "segment": "ftse100"},
    ]
    made = xs.seed_stubs(rows, apply=True, con=con)
    assert made == [("AstraZeneca plc", "AZN")]  # plc kept, 2-char skipped
    made2 = xs.seed_stubs(rows, apply=True, con=con)
    assert made2 == []  # insert-or-ignore dedupe


def _stub_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute(
        "create table entities (name text primary key, ticker text,"
        " normalized_name text, entity_type text)"
    )
    return con


def test_seed_stubs_ticker_base_matches_suffixed_canonical():
    """D19 follow-up: canonicals hold `PCBL.NS`, listing lanes hand `PCBL`.

    The verbatim compare let the stub through — 2026-12-08 fold evidence.
    """
    con = _stub_con()
    con.execute(
        "insert into entities values (?,?,?,?)",
        ("Phillips Carbon Black", "PCBL.NS", "Phillips_Carbon_Black", "company"),
    )
    rows = [
        {
            "exchange": "BSE",
            "symbol": "506590",
            "ticker": "PCBL.BO",
            "name": "PCBL Chemical Ltd",
            "segment": "main",
        }
    ]
    assert xs.seed_stubs(rows, apply=True, con=con) == []
    assert con.execute("select count(*) from entities").fetchone() == (1,)


def test_seed_stubs_isin_wins_when_ticker_differs():
    con = _stub_con()
    con.execute(
        "create table entity_identifiers (entity_name text, identifier_type text,"
        " identifier_value text)"
    )
    con.execute(
        "insert into entity_identifiers values (?,?,?)",
        ("Phillips Carbon Black", "isin", "INE602A01031"),
    )
    rows = [
        {
            "exchange": "BSE",
            "symbol": "506590",
            "name": "Some Renamed Chemicals Ltd",
            "isin": "INE602A01031",
            "segment": "main",
        }
    ]
    assert xs.seed_stubs(rows, apply=True, con=con) == []


def test_seed_stubs_missing_identifier_table_still_mints():
    """Minimal fixtures carry no entity_identifiers — the ISIN leg is silent."""
    con = _stub_con()
    rows = [{"exchange": "LSE", "symbol": "AZN", "name": "AstraZeneca plc", "segment": "ftse100"}]
    assert xs.seed_stubs(rows, apply=True, con=con) == [("AstraZeneca plc", "AZN")]


def test_seed_stubs_ticker_base_like_metachars_are_literal():
    """`A_B` must not LIKE-match `AB.NS` — the base is escaped."""
    con = _stub_con()
    con.execute("insert into entities values (?,?,?,?)", ("AB Ltd", "AB.NS", "AB_Ltd", "company"))
    rows = [{"exchange": "X", "symbol": "A_B", "name": "A B Holdings", "segment": "main"}]
    assert xs.seed_stubs(rows, apply=True, con=con) == [("A B Holdings", "A_B")]


def test_seed_stubs_skips_duckdb_constraint_rejection():
    """The DuckDB research store raises duckdb.ConstraintException for the
    violations INSERT OR IGNORE does not cover — the skip-to-worklist
    contract must hold there too (the handler used to catch only
    sqlite3.IntegrityError, which never fires on the live path)."""

    class _DeadCur:
        rowcount = 0

        def execute(self, sql, *args):
            if sql.lstrip().lower().startswith("insert"):
                raise duckdb.ConstraintException("CHECK violation")
            return self

        def fetchone(self):
            return None

    class _FakeCon:
        def cursor(self):
            return _DeadCur()

        def commit(self):
            pass

    rows = [{"exchange": "LSE", "symbol": "AZN", "name": "AstraZeneca plc", "segment": "ftse100"}]
    assert xs.seed_stubs(rows, apply=True, con=_FakeCon()) == []


def test_write_worklist(tmp_path, monkeypatch):
    monkeypatch.setattr(xs, "WORKLIST", tmp_path / "wl.csv")
    xs.write_worklist(
        [
            {
                "exchange": "NSE",
                "symbol": "NEW.NS",
                "name": "New IPO Ltd",
                "segment": "main",
            }
        ],
        [{"exchange": "NSE", "symbol": "OLD.NS", "segment": "main"}],
        [("New IPO", "NEW.NS")],
    )
    lines = (tmp_path / "wl.csv").read_text().strip().splitlines()
    assert lines[0].startswith("exchange,symbol,name")
    assert any("gone-review" in ln for ln in lines)
    assert any(ln.split(",")[2] == "New IPO Ltd" for ln in lines)


def test_fold_gone_scoped_to_fetched_segments():
    """wiki tsx60 fetch must not flag tsx/tsxv full-master rows as gone."""
    con = make_con()
    con.execute(
        "insert into exchange_listings values (null, 'Big Miner', null,"
        " 'equity', 'TSX', 'tsx', 'BM.TO', null)"
    )
    con.execute(
        "insert into exchange_listings values (null, 'Index Co', null,"
        " 'equity', 'TSX', 'tsx60', 'IDX.TO', null)"
    )
    rows = [
        {
            "exchange": "TSX",
            "symbol": "NEW.TO",
            "name": "New Co",
            "segment": "tsx60",
            "asset_type": "equity",
        }
    ]
    new, gone = xs.fold(con, rows, "2026-09-16", apply=True)
    assert len(new) == 1
    assert gone == [{"exchange": "TSX", "symbol": "IDX.TO", "segment": "tsx60"}]


@pytest.fixture
def pin_today(monkeypatch):
    """Pin date.today: the freshness fixtures carry fixed 2026-09-16 stamps."""

    class _Pin(datetime.date):
        @classmethod
        def today(cls):
            return datetime.date(2026, 9, 16)

    monkeypatch.setattr(xs, "date", _Pin)


def test_lane_fresh_per_exchange(pin_today):
    con = make_con()
    # sse never fetched -> not fresh
    assert xs.lane_fresh(con, "sse", 80) is False
    con.execute(
        "insert into exchange_listings values (null, 'x', null, 'equity', 'SSE', 'main', '600000.SS', '2026-09-16')"
    )
    assert xs.lane_fresh(con, "sse", 80) is True
    # 2026-09-01 fetch is stale under a 7-day window on 2026-09-16 (relative to date.today())
    con.execute("update exchange_listings set fetched_at = date '2020-01-01'")
    assert xs.lane_fresh(con, "sse", 7) is False


def test_lane_fresh_all_exchanges_must_be_fresh(pin_today):
    con = make_con()
    con.execute(
        "insert into exchange_listings values (null, 'a', null, 'equity', 'NASDAQ', 'main', 'AAPL', '2026-09-16')"
    )
    assert xs.lane_fresh(con, "us", 80) is False  # NYSE et al missing
    for exch, sym in (
        ("NYSE", "BAC"),
        ("NYSEAMER", "FUN"),
        ("NYSEARCA", "SPY"),
        ("BATS", "ONEQ"),
    ):
        con.execute(
            "insert into exchange_listings values (null, 'x', null, 'equity', ?, 'main', ?, '2026-09-16')",
            [exch, sym],
        )
    assert xs.lane_fresh(con, "us", 80) is True


def test_lane_fresh_wiki_segment_scoped(pin_today):
    con = make_con()
    # TSX rows exist but under the tmx segment, NOT tsx60 -> wiki not fresh
    con.execute(
        "insert into exchange_listings values (null, 'b', null, 'etp', 'TSX', 'etp', 'XXX', '2026-09-16')"
    )
    assert xs.lane_fresh(con, "wiki", 80) is False
    for exch, seg in (
        ("LSE", "ftse100"),
        ("XETRA", "dax40"),
        ("EURONEXT", "cac40"),
        ("TSX", "tsx60"),
    ):
        con.execute(
            "insert into exchange_listings values (null, 'x', null, 'equity', ?, ?, 'Y', '2026-09-16')",
            [exch, seg],
        )
    assert xs.lane_fresh(con, "wiki", 80) is True


def test_get_sends_full_browser_header_set(monkeypatch):
    """S3 header upgrade: _get() must send the browser-grade set (UA +
    Accept/Accept-Language + Sec-Fetch trio) and layer Referer per call."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["headers"] = dict(req.headers)
        seen["timeout"] = timeout

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"[]"

        return _Resp()

    monkeypatch.setattr(xs.urllib.request, "urlopen", fake_urlopen)
    out = xs._get("https://example.test/api", referer="https://www.example.test/", binary=True)
    assert out == b"[]"
    h = {k.lower(): v for k, v in seen["headers"].items()}
    assert h["user-agent"].startswith("Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    assert "Chrome/" in h["user-agent"]
    assert h["accept"] == "*/*"
    assert h["accept-language"] == "en-US,en;q=0.9"
    assert h["sec-fetch-dest"] == "empty"
    assert h["sec-fetch-mode"] == "cors"
    assert h["sec-fetch-site"] == "same-site"
    assert h["referer"] == "https://www.example.test/"
    assert seen["timeout"] == 60


def test_get_impersonate_routes_through_curl_cffi(monkeypatch):
    """BSE lane: impersonate= switches the transport (the api edge 403s
    plain urllib regardless of headers) and keeps headers + referer."""
    seen = {}

    class _Resp:
        content = b'[{"a": 1}]'

        def raise_for_status(self):
            seen["raised"] = True

    def fake_get(url, headers=None, impersonate=None, timeout=None):
        seen.update(url=url, headers=dict(headers or {}), imp=impersonate, timeout=timeout)
        return _Resp()

    monkeypatch.setattr("curl_cffi.requests.get", fake_get)

    def no_urlopen(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("plain urlopen used for an impersonated lane")

    monkeypatch.setattr(xs.urllib.request, "urlopen", no_urlopen)
    out = xs._get(
        "https://example.test/api",
        referer="https://www.example.test/",
        binary=True,
        impersonate="chrome",
    )
    assert out == b'[{"a": 1}]'
    assert seen["imp"] == "chrome"
    assert seen["url"] == "https://example.test/api"
    assert seen["timeout"] == 60
    h = {k.lower(): v for k, v in seen["headers"].items()}
    assert h["user-agent"].startswith("Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    assert h["sec-fetch-site"] == "same-site"
    assert h["referer"] == "https://www.example.test/"
    assert seen["raised"] is True


def test_fetch_bse_requests_impersonated_transport(monkeypatch):
    seen = {}

    def fake_get(url, referer=None, binary=False, timeout=60, impersonate=None):
        seen.update(imp=impersonate, binary=binary, referer=referer)
        return json.dumps(
            [
                {
                    "Segment": "Equity",
                    "Status": "Active",
                    "SCRIP_CD": "500325",
                    "Scrip_Name": "Reliance Industries Ltd",
                    "ISIN_NUMBER": "INE002A01018",
                },
                {"Segment": "Equity", "Status": "Suspended", "SCRIP_CD": "1", "Scrip_Name": "x"},
            ]
        ).encode()

    monkeypatch.setattr(xs, "_get", fake_get)
    rows = xs.fetch_bse()
    assert seen["imp"] == "chrome"
    assert seen["binary"] is True
    assert [r["ticker"] for r in rows] == ["500325.BO"]
    assert rows[0]["isin"] == "INE002A01018"


def test_fetch_jpx_pinned_monthly_master(monkeypatch):
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(
        [
            "Effective Date",
            "Local Code",
            "Name (English)",
            "Section/Products",
            "33 Sector(Code)",
            "33 Sector(name)",
            "17 Sector(Code)",
            "17 Sector(name)",
            "Size Code (New Index Series)",
            "Size (New Index Series)",
        ]
    )
    ws.append(
        [
            20261031,
            1301,
            "KYOKUYO CO.,LTD.",
            "Prime Market (Domestic)",
            50,
            "Fishery, Agriculture and Forestry",
            1,
            "FOODS",
            6,
            "TOPIX Small 1",
        ]
    )
    ws.append(
        [20261031, "130A", "Alpha Code Co.", "Growth Market", "0101", "X", "01", "Y", "-", "-"]
    )
    ws.append([20261031, 1305, "iFreeETF TOPIX", "ETFs/ ETNs", "-", "-", "-", "-", "-", "-"])
    wb.save(buf)
    raw = buf.getvalue()

    seen: dict[str, object] = {}

    def fake_get(url, referer=None, binary=False, timeout=60):
        seen["url"] = url
        seen["referer"] = referer
        seen["binary"] = binary
        return raw

    monkeypatch.setattr(xs, "_get", fake_get)
    out = xs.fetch_jpx()

    assert seen["url"] == xs.JPX_XLSX_URL
    assert seen["referer"] == xs.JPX_SOURCE_PAGE
    assert seen["binary"] is True
    assert xs.JPX_XLSX_URL.endswith("/data_e.xlsx")
    assert len(out) == 3
    assert out[2]["asset_type"] == "other"  # ETFs stored, not seeded
    first = out[0]
    assert first["exchange"] == "TSE"
    assert first["symbol"] == "1301"
    assert first["ticker"] == "1301.T"
    assert first["name"] == "KYOKUYO CO.,LTD."
    assert first["segment"] == "Prime Market (Domestic)"
    assert first["industry"] == "Fishery, Agriculture and Forestry"
    assert first["asset_type"] == "equity"
    assert first["isin"] is None
    assert out[1]["symbol"] == "130A"  # alphanumeric codes stay strings
    assert out[1]["segment"] == "Growth Market"
    assert "jpx" in xs.LANES
    assert xs.LANE_EXCHANGES["jpx"] == ["TSE"]


# ---------------------------------------------------------------- parallel
# Lanes fetch in parallel; each stages its rows to a scratch file and hands
# the lane to ONE writer thread, which folds it the moment it arrives.


def _parallel_harness(monkeypatch, tmp_path, lanes, fold_impl=None):
    """Point exchange_sync at a scratch dir + an in-memory store, replace the
    lane table, and spy on ``_connect`` (store opens) and ``fold``."""
    import threading
    import time

    calls: dict[str, list] = {"connect": [], "fold": []}
    con = make_con()
    lock = threading.Lock()

    def connect():
        with lock:
            calls["connect"].append((threading.current_thread().name, time.monotonic()))
        return con

    def fold(c, rows, run_date, apply):
        with lock:
            calls["fold"].append((threading.current_thread().name, time.monotonic()))
        if fold_impl is not None:
            return fold_impl(c, rows, run_date, apply)
        return list(rows), []

    monkeypatch.setattr(xs, "FETCH_SCRATCH", tmp_path / "scratch")
    monkeypatch.setattr(xs, "LANES", lanes)
    monkeypatch.setattr(xs, "_connect", connect)
    monkeypatch.setattr(xs, "fold", fold)
    monkeypatch.setattr(xs, "write_worklist", lambda *a: None)
    return calls


def _row(exchange: str, symbol: str) -> dict:
    return {
        "exchange": exchange,
        "symbol": symbol,
        "name": f"{symbol} Co",
        "segment": "",
        "asset_type": "equity",
    }


def test_lanes_fetch_concurrently_and_apply_per_lane(monkeypatch, tmp_path):
    """Two lanes that each wait for the other (a barrier) can only finish if
    the fetches overlap; the fast lane is folded BEFORE the slow one lands."""
    import threading

    barrier = threading.Barrier(2, timeout=10)
    folded_when_slow_fetched: list[str] = []

    def slow():
        barrier.wait()
        threading.Event().wait(0.4)  # slow lane is still fetching…
        folded_when_slow_fetched.append("slow-fetch-done")
        return [_row("SSE", "600000")]

    def fast():
        barrier.wait()
        return [_row("NSE", "FAST")]

    calls = _parallel_harness(
        monkeypatch,
        tmp_path,
        {"slow": slow, "fast": fast},
        fold_impl=lambda c, rows, d, a: (
            folded_when_slow_fetched.append(f"fold:{rows[0]['exchange']}"),
            (list(rows), []),
        )[1],
    )
    monkeypatch.setattr(sys, "argv", ["exchange_sync", "slow", "fast", "--force"])
    assert xs.main() == 0
    # fetches overlapped (neither blocked on the other) and order is per lane
    assert folded_when_slow_fetched == ["fold:NSE", "slow-fetch-done", "fold:SSE"]
    assert [c[0] for c in calls["connect"]] == ["writer", "writer"]  # one store owner
    assert (tmp_path / "scratch" / "slow.json").is_file()
    assert (tmp_path / "scratch" / "fast.json").is_file()


def test_fetch_only_never_opens_the_store(monkeypatch, tmp_path):
    calls = _parallel_harness(
        monkeypatch, tmp_path, {"a": lambda: [_row("X", "A")], "b": lambda: [_row("Y", "B")]}
    )
    monkeypatch.setattr(sys, "argv", ["exchange_sync", "a", "b", "--force", "--fetch-only"])
    assert xs.main() == 0
    assert calls["connect"] == [] and calls["fold"] == []
    staged = sorted(p.name for p in (tmp_path / "scratch").glob("*.json"))
    assert staged == ["a.json", "b.json"]


def test_apply_only_folds_staged_scratch_without_fetching(monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "a.json").write_text(json.dumps([_row("X", "A")]))
    fetched: list[str] = []
    calls = _parallel_harness(monkeypatch, tmp_path, {"a": lambda: fetched.append("a") or []})
    monkeypatch.setattr(sys, "argv", ["exchange_sync", "a", "--apply-only"])
    assert xs.main() == 0
    assert fetched == [] and len(calls["fold"]) == 1
    assert calls["connect"][0][0] == "MainThread"  # apply-only runs inline


def test_fetch_worker_bug_does_not_block_other_lanes_apply(monkeypatch, tmp_path):
    def boom():
        raise ValueError("parser bug")

    calls = _parallel_harness(
        monkeypatch, tmp_path, {"bad": boom, "good": lambda: [_row("X", "G")]}
    )
    monkeypatch.setattr(sys, "argv", ["exchange_sync", "bad", "good", "--force"])
    with pytest.raises(ValueError, match="parser bug"):
        xs.main()
    assert len(calls["fold"]) == 1  # the healthy lane was still applied


def test_failed_empty_fetch_keeps_previous_scratch(monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "sse.json").write_text(json.dumps([_row("SSE", "OLD")]))

    def down():
        raise OSError("timed out")

    # LANES must be pinned BEFORE _fetch_lane — otherwise the REAL sse lane
    # runs (200 pages at 2s pacing = a multi-minute live network fetch).
    monkeypatch.setattr(xs, "LANES", {"sse": down})
    monkeypatch.setattr(xs, "FETCH_SCRATCH", scratch)
    assert xs._fetch_lane("sse", argparse.Namespace(tmx_file=[], krx_file=None)) == (
        [_row("SSE", "OLD")],
        True,
    )
    xs._stage_lane("sse", [], True)
    assert json.loads((scratch / "sse.json").read_text()) == [_row("SSE", "OLD")]


def test_stage_lane_writes_atomically_and_in_every_mode(monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()  # main() does FETCH_SCRATCH.mkdir; unit tests do their own
    monkeypatch.setattr(xs, "FETCH_SCRATCH", scratch)
    xs._stage_lane("nse", [_row("NSE", "X")], failed=False)
    assert json.loads((scratch / "nse.json").read_text()) == [_row("NSE", "X")]
    assert not list(scratch.glob("*.tmp"))  # tmp + rename leaves no partial file


def test_seed_stubs_skips_instrument_series(tmp_path):
    # S5 (2026-12-04): a rights entitlement on the equity master is not a
    # company — seeding it minted "SML Mahindra Limited-RE".
    assert xs.is_instrument_series("SMLMAH-RE") is True
    assert xs.is_instrument_series("EMBASSY-RR") is True
    assert xs.is_instrument_series("KLBRENG-B") is False
    assert xs.is_instrument_series("RELIANCE") is False
    con = make_con()
    con.execute(
        "create table entities (name varchar primary key, ticker varchar, normalized_name"
        " varchar, entity_type varchar)"
    )
    rows = [
        {
            "exchange": "NSE",
            "symbol": "SMLMAH-RE",
            "name": "SML Mahindra Limited-RE",
            "segment": "main",
            "asset_type": "equity",
        },
        {
            "exchange": "NSE",
            "symbol": "ACME",
            "name": "Acme Limited",
            "segment": "main",
            "asset_type": "equity",
        },
    ]
    made = xs.seed_stubs(rows, apply=True, con=con)
    assert made == [("Acme", "ACME")]


def test_fetch_nse_loads_main_and_sme_masters(monkeypatch):
    """The SME list lives at /emerge/corporates/content/ (the legacy
    path serves a header stub); both files must fold. A failed/empty SME
    fetch must refuse the whole lane (silent skip would mark stored sme
    rows ``gone``)."""
    MAIN = (
        "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
        "TCS,Tata Consultancy Services Limited,EQ,25-Aug-04,10,1,INE467B01029,1\n"
        "RELIANCE,Reliance Industries Limited,EQ,05-Dec-95,10,1,INE002A01018,10\n"
    )
    SME = (
        "SYMBOL,NAME_OF_COMPANY,SERIES,DATE_OF_LISTING,PAID_UP_VALUE,ISIN_NUMBER,FACE_VALUE,\n"
        "CMRSL,Cyber Media Research & Services Limited,SM,10-Oct-22,10,INE075Z01011,10,\n"
        "GREENLEAF,Greenleaf Envirotech Limited,SM,09-Oct-25,10,INE0PLX01017,10,\n"
        "WATRANA,Watrana Rentals Limited,ST,27-Nov-26,10,INE11NS01011,10,\n"
    )

    def fake_get(url, referer=None, binary=False, timeout=60, impersonate=None):
        if url.endswith("/content/equities/EQUITY_L.csv"):
            return MAIN.encode()
        if url.endswith("/emerge/corporates/content/SME_EQUITY_L.csv"):
            return SME.encode()
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(xs, "_get", fake_get)
    rows = xs.fetch_nse()
    assert [r["symbol"] for r in rows] == ["TCS", "RELIANCE", "CMRSL", "GREENLEAF", "WATRANA"]
    segs = {r["segment"] for r in rows}
    assert segs == {"main", "sme"}
    assert rows[2]["isin"] == "INE075Z01011"
    assert rows[3]["ticker"] == "GREENLEAF.NS"


def test_fetch_nse_refuses_lane_on_empty_sme_master(monkeypatch):
    def fake_get(url, referer=None, binary=False, timeout=60, impersonate=None):
        if url.endswith("/content/equities/EQUITY_L.csv"):
            return (
                "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
                "TCS,Tata Consultancy Services Limited,EQ,25-Aug-04,10,1,INE467B01029,1\n"
            ).encode()
        if url.endswith("/emerge/corporates/content/SME_EQUITY_L.csv"):
            return b"SYMBOL,NAME_OF_COMPANY,SERIES,DATE_OF_LISTING,PAID_UP_VALUE,ISIN_NUMBER,FACE_VALUE,\n"
        raise AssertionError("unexpected url")

    monkeypatch.setattr(xs, "_get", fake_get)
    with pytest.raises(RuntimeError, match="no sme rows"):
        xs.fetch_nse()
