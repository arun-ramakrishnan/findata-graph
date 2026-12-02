"""Tests for helpers/maintenance/exchange_sync.py (D19)."""

import io
import json
import sqlite3
import zipfile

import duckdb
import openpyxl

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


def test_lane_fresh_per_exchange():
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


def test_lane_fresh_all_exchanges_must_be_fresh():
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


def test_lane_fresh_wiki_segment_scoped():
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
