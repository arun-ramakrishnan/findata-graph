#!/usr/bin/env python3
"""Exchange listing sync + IPO intake lane (D19, hyper_lane_wiring.md).

One command over all lanes, parallel by default (2026-12-04): each lane runs
on its own fetch worker, stages its master rows to a scratch file under
``FETCH_SCRATCH/<lane>.json`` (written in EVERY mode, so a stall, kill or
later ``--apply-only`` never costs a re-fetch), and hands the lane to ONE
in-process writer thread — the only ``sources.duckdb`` opener — which folds
each lane the moment it arrives (operator design m01836: "designated thread
to do db write and all data fetch can pass file path to it with data"). A
slow lane (sse pages at 2s with retries) therefore never holds another
lane's store write; ``--jobs 1`` serializes the fetch workers. The default is
4 workers; ``--jobs 0`` widens that to one worker per lane. A failed
fetch falls back to the lane's previous scratch rows (STALE-FALLBACK,
review-only). Fold dedupes on exchange/symbol/segment, diffs new symbols
against the store (the IPO detector), flags vanished symbols (renames and
delistings — review, never automatic), seeds stubs for confirmed rows, and
writes a review worklist.

Lanes (stability register in doc/design/data_sources.md):
- hkex/szse/sse/twse/wiki: stable endpoints, scriptable
- tmx/krx: operator-delivered masters (ingest-file style, see --tmx-file/--krx-file)
- jpx: pinned official `data_e.xlsx` monthly master (JPX TSE-listed issues)
- India (BSE/NSE): repin pending (BhavCopy monthly is the candidate)

The first run stamps every pre-existing row fetched_at=2026-09-15 (the
D16 fold date); later runs stamp only rows they fold.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from queue import Queue
from typing import Any, Literal, overload

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import duckdb  # noqa: E402
from helpers.core.duckdb_shared import memory_cap_config, write_txn  # noqa: E402
from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db import connect  # noqa: E402  (post-bootstrap: entry point, lazy-import convention)
from helpers.misc.duckdb_lock import connect_with_lock_retry  # noqa: E402  (post-bootstrap)

DB = REPO / "memory" / "data" / "sources.duckdb"
WORKLIST = REPO / "memory" / "data" / "ipo_worklist.csv"
FETCH_SCRATCH = (
    Path(os.environ.get("TMPDIR", "/mnt/data/tmp/opencode"))
    / "findata-graph"
    / "exchange_fetch_scratch"
)
BACKFILL_DATE = "2026-09-15"  # D16 fold date for pre-existing rows
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

Row = dict  # keys: symbol, name, segment, isin?, industry?, exchange


@overload
def _get(
    url: str,
    referer: str | None = ...,
    binary: Literal[False] = ...,
    timeout: int = ...,
    impersonate: str | None = ...,
) -> str: ...
@overload
def _get(
    url: str,
    referer: str | None = ...,
    binary: Literal[True] = ...,
    timeout: int = ...,
    impersonate: str | None = ...,
) -> bytes: ...
def _get(
    url: str,
    referer: str | None = None,
    binary: bool = False,
    timeout: int = 60,
    impersonate: str | None = None,
) -> bytes | str:
    hdr = dict(UA)
    if referer:
        hdr["Referer"] = referer
    if impersonate:
        # TLS-impersonating client for edges that fingerprint beyond headers
        # (BSE api 403s every plain-urllib/curl shape, header set included).
        from curl_cffi import requests as cffi_requests  # noqa: PLC0415  (lane-local import)

        resp = cffi_requests.get(  # noqa: S310  # https-only lane endpoints
            url, headers=hdr, impersonate=impersonate, timeout=timeout
        )
        resp.raise_for_status()
        raw = resp.content
        return raw if binary else raw.decode("utf-8", "replace")
    req = urllib.request.Request(url, headers=hdr)  # noqa: S310  # https-only lane endpoints (no file:/custom schemes)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  # https-only lane endpoints (no file:/custom schemes)
        raw = r.read()
    return raw if binary else raw.decode("utf-8", "replace")


def clean_name(nm: str) -> str:
    """entities CHECK-safe name (no Pvt/Private/Ltd/Limited tails)."""
    nm = re.sub(r"\bPvt\.?\b", " ", nm or "", flags=re.I)
    nm = re.sub(r"\bPrivate\b", " ", nm, flags=re.I)
    while True:
        nm2 = re.sub(r"[\s.]*(Ltd|Limited)[.]?\s*$", "", nm.strip(), flags=re.I)
        if nm2 == nm:
            break
        nm = nm2
    return re.sub(r"\s{2,}", " ", nm).strip(" .,-")


def normalized_name(nm: str) -> str:
    """Vault convention: underscore form, case preserved, [A-Za-z0-9_]
    only — punctuation runs collapse to a single '_' and edge underscores
    are trimmed (the integrity check's normalization contract; listing
    names with "(ITP)"/"&"/"-" must not leak punctuation, 2026-09-16)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", (nm or "").strip()).strip("_")


# ---------------------------------------------------------------- parsers


def _xlsx_rows_from_bytes(data: bytes) -> list[list[str]]:
    """Minimal xlsx reader (HKEX): sharedStrings + sheet1, namespace-safe."""
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        fh.write(data)
        tmp = Path(fh.name)
    try:
        z = zipfile.ZipFile(tmp)
        ss = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        shared = [
            re.sub(r"<[^>]+>", "", m)
            for m in re.findall(r"<(?:\w+:)?si>(.*?)</(?:\w+:)?si>", ss, re.S)
        ]
        s = z.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")
        rows: list[list[str]] = []
        for rr in re.findall(r"<(?:\w+:)?row[^>]*>(.*?)</(?:\w+:)?row>", s, re.S):
            vals = []
            for cell in re.findall(r"<(?:\w+:)?c\b[^>]*?(?:/>|>.*?</(?:\w+:)?c>)", rr, re.S):
                t = re.search(r't="(\w+)"', cell)
                v = re.search(r"<(?:\w+:)?v>(.*?)</(?:\w+:)?v>", cell, re.S)
                if v is None:
                    vals.append("")
                elif t and t.group(1) == "s":
                    vals.append(shared[int(v.group(1))])
                else:
                    vals.append(v.group(1))
            rows.append(vals)
        return rows
    finally:
        tmp.unlink(missing_ok=True)


def parse_hkex_xlsx(data: bytes) -> list[Row]:
    """HKEX ListOfSecurities: equities only (Category == 'Equity', col 2)."""
    out: list[Row] = []
    for r in _xlsx_rows_from_bytes(data)[1:]:
        if len(r) < 3 or (r[2] or "").strip().lower() != "equity":
            continue
        sym, nm = (r[0] or "").strip(), (r[1] or "").strip()
        sub = (r[3] if len(r) > 3 else "") or ""
        seg = "gem" if "gem" in sub.lower() else "main"
        if sym and nm:
            out.append(
                {
                    "exchange": "HKEX",
                    "symbol": sym,
                    "name": nm,
                    "segment": seg,
                    "asset_type": "equity",
                }
            )
    return out


def fetch_hkex() -> list[Row]:
    url = (
        "https://www.hkex.com.hk/eng/services/trading/securities/"
        "securitieslists/ListOfSecurities.xlsx"
    )
    return parse_hkex_xlsx(_get(url, binary=True))


SZSE_APIS = (
    "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON"
    "&CATALOGID=1110&TABKEY=tab1&PAGENO={page}&random=0.1",
    "https://szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON"
    "&CATALOGID=1110&TABKEY=tab1&PAGENO={page}&random=0.1",
    "http://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON"
    "&CATALOGID=1110&TABKEY=tab1&PAGENO={page}&random=0.1",
)


def _fetch_szse_page(page: int) -> str:
    """Try official host, www-less mirror, then http mirror; short backoff."""
    last: OSError | None = None
    for attempt, template in enumerate(SZSE_APIS):
        try:
            return _get(
                template.format(page=page),
                referer="https://www.szse.cn/markets/stock/list/index.html",
                timeout=60,
            )
        except OSError as e:
            last = e
            if attempt + 1 < len(SZSE_APIS):
                time.sleep(1.5 * (attempt + 1))
    raise last or OSError("SZSE: no mirror yielded a response")


def fetch_szse() -> list[Row]:
    """SZSE JSON API, paged; board Chinese label -> main/sme/chinext."""
    rows: list[Row] = []
    page = 1
    while page <= 200:
        j = jsonio.loads(_fetch_szse_page(page))
        data = (j[0].get("data") or []) if j else []
        if not data:
            break
        for r in data:
            # API fields: agdm=code, agjc=name (HTML <a><u>…</u></a>), bk=board
            code = (r.get("agdm") or "").strip()
            nm = re.sub(r"<[^>]+>", "", r.get("agjc") or "").strip()
            board = r.get("bk") or ""
            if not code or not nm:
                continue
            seg = "sme" if "中小板" in board else "chinext" if "创业板" in board else "main"
            rows.append(
                {
                    "exchange": "SZSE",
                    "symbol": code,
                    "name": nm,
                    "segment": seg,
                    "asset_type": "equity",
                }
            )
        page += 1
        time.sleep(0.4)
    return rows


def fetch_sse() -> list[Row]:
    """SSE JSONP query, paged; main board + star (科创) board. SLOW MODE:
    2s pacing + per-page retry with backoff — the endpoint throttles
    aggressive clients into 60s+ stalls (verified 2026-09-16)."""
    base = (
        "http://query.sse.com.cn/sseQuery/commonQuery.do?"
        "jsonCallBack=jsonpCallback123&isPagination=true"
        "&sqlId=COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L"
        "&STOCK_TYPE=1&pageHelp.cacheSize=1&pageHelp.beginPage={p}"
        "&pageHelp.pageSize=25&pageHelp.pageNo={p}&pageHelp.endPage={p}"
    )
    rows: list[Row] = []
    for p in range(1, 201):
        t = ""
        for attempt in (1, 2, 3):
            try:
                t = _get(base.format(p=p), referer="http://www.sse.com.cn/", timeout=120)
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(10 * attempt)  # backoff: 10s, 20s
        m = re.search(r"jsonpCallback123\((.*)\)\s*$", t, re.S)
        j = jsonio.loads(m.group(1)) if m else {}
        res = j.get("result") or []
        if not res:
            break
        for r in res:
            # fields: A_STOCK_CODE / FULL_NAME_IN_ENGLISH / COMPANY_ABBR_EN /
            # LIST_BOARD ('1' = main board, other values = STAR 科创板).
            # D16 convention: symbols carry .SS; full English names preferred
            code = (
                r.get("A_STOCK_CODE") or r.get("SECURITY_CODE_A") or r.get("SECURITY_CODE") or ""
            ).strip()
            nm = (
                r.get("FULL_NAME_IN_ENGLISH")
                or r.get("COMPANY_ABBR_EN")
                or r.get("COMPANY_ABBR")
                or ""
            ).strip()
            if not code or not nm:
                continue
            seg = "main" if (r.get("LIST_BOARD") or "1") == "1" else "star"
            rows.append(
                {
                    "exchange": "SSE",
                    "symbol": code + ".SS",
                    "name": nm,
                    "segment": seg,
                    "asset_type": "equity",
                }
            )
        if p % 10 == 0:
            print(f"[sse] page {p} rows {len(rows)}", flush=True)
        time.sleep(2.0)
    return rows


def fetch_twse() -> list[Row]:
    """TWSE ISIN page: Page param is IGNORED (whole universe per fetch)."""
    url = (
        "https://isin.twse.com.tw/isin/e_class_main.jsp?owncode=&stockname="
        "&code3=&code=&market=1&industry=&Page=1&Language=en"
    )
    t = _get(url)
    keep = ("Stocks", "Real Estate Investment Trust (REIT)", "TDR")
    out: list[Row] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        c = [
            re.sub(r"<[^>]+>", "", x).strip()
            for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        ]
        if len(c) >= 6 and re.match(r"^TW[A-Z0-9]{10}$", c[1] or "") and c[5] in keep:
            seg = "tdr" if c[5] == "TDR" else ("reit" if "REIT" in c[5] else "main")
            out.append(
                {
                    "exchange": "TWSE",
                    "symbol": (c[2] or "").strip(),
                    "name": (c[3] or "").strip(),
                    "isin": c[1],
                    "segment": seg,
                    "asset_type": "equity",
                }
            )
    return out


def pick_wiki_table(html: str) -> tuple[list[str], list[str]] | None:
    """Pick wikitables whose header row contains ticker/symbol/code —
    year-history tables are decoys."""
    for tb in re.findall(r"<table[^>]*wikitable[^>]*>(.*?)</table>", html, re.S):
        trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tb, re.S)
        if not trs:
            continue
        hdr = [
            re.sub(r"<[^>]+>", "", x).strip().lower()
            for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", trs[0], re.S)
        ]
        if any(h in ("ticker", "symbol", "code", "stock code") for h in hdr):
            return hdr, trs
    return None


def parse_wiki_table(html: str) -> list[tuple[str, str]]:
    """(ticker, company) pairs: ticker column by header name, company
    column by first header containing company/name."""
    picked = pick_wiki_table(html)
    if not picked:
        return []
    hdr, trs = picked
    ti = next(
        (i for i, h in enumerate(hdr) if h in ("ticker", "symbol", "code", "stock code")),
        0,
    )
    ni = next((i for i, h in enumerate(hdr) if "company" in h or "name" in h), None)
    out = []
    for r in trs[1:]:
        c = [
            re.sub(r"<[^>]+>", "", x).strip()
            for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)
        ]
        if len(c) <= max(ti, ni or 0) or not c[ti]:
            continue
        out.append((c[ti], c[ni] if ni is not None else c[ti]))
    return out


WIKI_LANES = {
    "FTSE_100_Index": ("LSE", "ftse100"),
    "DAX": ("XETRA", "dax40"),
    "CAC_40": ("EURONEXT", "cac40"),
    "S&P/TSX_60": ("TSX", "tsx60"),
}


JPX_SOURCE_PAGE = "https://www.jpx.co.jp/english/markets/statistics-equities/misc/01.html"
# Official monthly TSE-listed-issuer master. `data_j.xlsx` is the Japanese
# twin; `data_e.xlsx` uses stable English column names. Attachment id is pinned
# intentionally — the `.xls` URL and `latest.xlsx` are not part of the contract.
JPX_XLSX_URL = (
    "https://www.jpx.co.jp/english/markets/statistics-equities/misc/"
    "tvdivq0000001vg2-att/data_e.xlsx"
)


def fetch_jpx() -> list[Row]:
    """JPX official monthly `data_e.xlsx`: TSE listed-issuer master.

    `Local Code` is read as a string; Japanese codes can be alphanumeric and
    five-digit. Symbol in `exchange_listings` is the raw local code (matches
    current TSE rows); `ticker` is `<code>.T`. ETFs/ETNs are stored as
    `asset_type='other'` and never seed company entities. `Effective Date`
    is data as-of, not a download timestamp.
    """
    import openpyxl

    raw = _get(JPX_XLSX_URL, referer=JPX_SOURCE_PAGE, binary=True)
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        ws = wb.active
        out: list[Row] = []
        for r in ws.iter_rows(min_row=2, values_only=True):
            if len(r) < 6:
                continue
            code = (str(r[1]).strip() if r[1] is not None else "").strip()
            name = (str(r[2]).strip() if r[2] is not None else "").strip()
            section = (str(r[3]).strip() if r[3] is not None else "").strip()
            industry = (str(r[5]).strip() if r[5] is not None else "").strip()
            if not code or code == "-" or not name:
                continue
            section_upper = section.upper()
            is_other = any(
                token in section_upper
                for token in (
                    "ETF",
                    "ETN",
                    "REIT",
                    "VENTURE",
                    "FUND",
                    "EQUITY CONTRIBUTION",
                )
            )
            out.append(
                {
                    "exchange": "TSE",
                    "symbol": code,
                    "name": name,
                    "isin": None,
                    "industry": industry if industry != "-" else None,
                    "segment": section or "main",
                    "asset_type": "other" if is_other else "equity",
                    "ticker": code + ".T",
                }
            )
        return out
    finally:
        wb.close()


def fetch_wiki() -> list[Row]:
    rows: list[Row] = []
    for page, (exch, seg) in WIKI_LANES.items():
        url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(page, safe="/")
        try:
            html = _get(url)
        except Exception as e:  # noqa: BLE001 - lane isolation
            print(f"[wiki] {page}: fetch failed {str(e)[:60]}", flush=True)
            continue
        for tick, name in parse_wiki_table(html):
            suffix = ".TO" if exch == "TSX" else ""
            rows.append(
                {
                    "exchange": exch,
                    "symbol": tick + suffix,
                    "name": name,
                    "segment": seg,
                    "asset_type": "equity",
                }
            )
    return rows


def ingest_tmx(paths: list[Path]) -> list[Row]:
    """TMX operator xlsx: header at row 10, columns shift per board sheet;
    ETP/Closed-End/Fund/Structured/Trust sectors filtered (purity)."""
    import openpyxl

    sheets = [(0, 2, 3, 6, 7, "tsx", ".TO"), (1, 3, 4, 8, 9, "tsxv", ".V")]
    drop = ("ETP", "Closed-End", "Fund", "Structured", "Trust")
    out: list[Row] = []
    for path in paths:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for si, nc, tc, sc, _uc, seg, sfx in sheets:
            if si >= len(wb.sheetnames):
                continue
            ws = wb[wb.sheetnames[si]]
            for r in ws.iter_rows(min_row=11, values_only=True):
                name = (r[nc] or "").strip() if len(r) > nc else ""
                tick = (r[tc] or "").strip() if len(r) > tc else ""
                sector = (r[sc] or "").strip() if len(r) > sc else ""
                if not name or not tick:
                    continue
                if any(d.lower() in sector.lower() for d in drop):
                    continue
                out.append(
                    {
                        "exchange": "TSX",
                        "symbol": tick + sfx,
                        "name": name,
                        "industry": sector,
                        "segment": seg,
                        "asset_type": "equity",
                    }
                )
        wb.close()
    return out


def fetch_krx200() -> list[Row]:
    """KOSPI 200 constituents from Wikipedia (operator-approved 200-row lane).

    The table is company-first; ``parse_wiki_table`` picks the ticker column
    by header name, so no symbol/name inversion (2026-09-15 trap). Codes are
    local symbols (mostly six digits, sometimes alphanumeric such as
    ``0126Z0``); yfinance uses ``.KS``, so store that ticker.
    This is a curated 200-name index lane, not the full KRX universe (which
    needs ``openapi.krx.co.kr`` credentials).
    """
    html = _get("https://en.wikipedia.org/wiki/KOSPI_200")
    out: list[Row] = []
    for code, name in parse_wiki_table(html):
        code = code.strip()
        if not code:
            continue
        out.append(
            {
                "exchange": "KRX",
                "symbol": code,
                "name": name.strip(),
                "ticker": code + ".KS",
                "segment": "kospi200",
                "asset_type": "equity",
            }
        )
    return out


def ingest_krx(path: Path) -> list[Row]:
    """Operator-curated KRX json ([{symbol|ticker, name|company, sector?}])."""
    return [
        {
            "exchange": "KRX",
            "symbol": (r.get("symbol") or r.get("ticker") or "").strip(),
            "name": (r.get("name") or r.get("company") or "").strip(),
            "industry": r.get("sector"),
            "segment": "kospi",
            "asset_type": "equity",
        }
        for r in jsonio.loads(path.read_text())
    ]


def fetch_nse() -> list[Row]:
    """NSE masters: EQUITY_L.csv (mainboard) + the SME list.

    Main board: ``content/equities/EQUITY_L.csv`` (SYMBOL/NAME/SERIES/
    ISIN); series EQ/BE/BZ -> main. SME: ``/emerge/corporates/content/
    SME_EQUITY_L.csv`` (the plain ``content/equities/SME_EQUITY_L.csv``
    path only serves a header stub); series SM/ST -> sme. Names keep
    their Ltd/Limited form (store convention). The SME fetch is not
    optional: skipping it would silently mark every stored sme row
    ``gone`` on the next fold, so the lane refuses to fold without it.
    """
    import csv as _csv
    import io

    def _parse(text: str) -> list[Row]:
        out: list[Row] = []
        for _r in _csv.DictReader(io.StringIO(text)):
            r = {k.strip(): v for k, v in _r.items()}  # header has stray spaces
            sym = (r.get("SYMBOL") or "").strip()
            nm = (r.get("NAME OF COMPANY") or r.get("NAME_OF_COMPANY") or "").strip()
            series = (r.get("SERIES") or "").strip().upper()
            isin = (r.get("ISIN NUMBER") or r.get("ISIN_NUMBER") or "").strip()
            if not sym or not nm or not isin.startswith("IN"):
                continue
            seg = "sme" if series in ("SM", "YM", "ST", "SX") else "main"
            out.append(
                {
                    "exchange": "NSE",
                    "symbol": sym,
                    "name": nm,
                    "isin": isin,
                    "segment": seg,
                    "asset_type": "equity",
                    "ticker": sym + ".NS",
                }
            )
        return out

    b = _get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", binary=True)
    text = b.decode("utf-8-sig", "replace") if isinstance(b, bytes) else b
    out = _parse(text)
    try:
        sb = _get(
            "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv",
            binary=True,
        )
    except Exception as exc:  # noqa: BLE001 - surface the lane failure
        raise RuntimeError(
            "NSE SME master unavailable — refusing to fold NSE without sme rows"
        ) from exc
    stext = sb.decode("utf-8-sig", "replace") if isinstance(sb, bytes) else sb
    sme = [r for r in _parse(stext) if r["segment"] == "sme"]
    if not sme:
        raise RuntimeError(
            "NSE SME master returned no sme rows — refusing to fold NSE without sme rows"
        )
    return out + sme


def fetch_bse() -> list[Row]:
    """BSE ListofScripData JSON, Equity segment, ALL statuses (store
    breadth). SME scrips are not distinguishable in this API — the store
    keeps its D14 sme rows and new SME listings fold as main (the NSE
    lane carries series-accurate sme). Delisted/suspended rows fold but
    never flag gone (active flag)."""
    b = _get(
        "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?"
        "Group=&Scripcode=&industry=&segment=Equity",
        binary=True,
        referer="https://www.bseindia.com/",
        impersonate="chrome",
    )
    data = jsonio.loads(b if isinstance(b, str) else b.decode("utf-8", "replace"))
    out: list[Row] = []
    for r in data:
        if str(r.get("Segment") or "") not in ("Equity", ""):
            continue  # skip PreferenceShares etc.
        if str(r.get("Status") or "") != "Active":
            continue  # delisted/suspended history adds noise, never listings
        sym = str(r.get("SCRIP_CD") or "").strip()
        nm = (r.get("Scrip_Name") or "").strip()
        isin = (r.get("ISIN_NUMBER") or "").strip()
        if not sym or not nm or not isin.startswith("IN"):
            continue
        out.append(
            {
                "exchange": "BSE",
                "symbol": sym,
                "name": nm,
                "isin": isin,
                "segment": "main",
                "asset_type": "equity",
                "ticker": sym + ".BO",
                "active": str(r.get("Status") or "") == "Active",
            }
        )
    return out


_OTHER_EXCH = {"A": "NYSEAMER", "N": "NYSE", "P": "NYSEARCA", "Z": "BATS", "V": "IEX"}


def fetch_us() -> list[Row]:
    """US masters via the nasdaqtrader FTP symboldirectory (the HTTP
    symdir paths are walled): nasdaqlisted.txt + otherlisted.txt. Test
    issues and ETFs excluded (universe purity, TSX-rule parity)."""
    out: list[Row] = []

    def _pipe(data: bytes) -> list[dict]:
        lines = data.decode("utf-8", "replace").splitlines()
        hdr = [h.strip() for h in lines[0].split("|")]
        return [
            dict(zip(hdr, ln.split("|")))
            for ln in lines[1:]
            if ln.strip() and not ln.startswith("File Creation Time")
        ]

    # https SymDir mirror — probe-verified byte-identical to the ftp://
    # original (sha256 match, 2026-10-11 review of e37eb7db0..c27db5496).
    with urllib.request.urlopen(
        "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", timeout=120
    ) as r:
        nas = _pipe(r.read())
    for r in nas:
        if (r.get("Test Issue") or "").strip() != "N":
            continue
        if (r.get("ETF") or "").strip() == "Y" or (r.get("NextShares") or "").strip() == "Y":
            continue
        sym = (r.get("Symbol") or "").strip()
        nm = (r.get("Security Name") or "").strip()
        if not sym or not nm:
            continue
        out.append(
            {
                "exchange": "NASDAQ",
                "symbol": sym,
                "name": nm,
                "segment": "main",
                "asset_type": "equity",
                "ticker": sym,
            }
        )
    with urllib.request.urlopen(
        "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", timeout=120
    ) as r:
        oth = _pipe(r.read())
    for r in oth:
        if (r.get("Test Issue") or "").strip() != "N":
            continue
        if (r.get("ETF") or "").strip() == "Y":
            continue
        sym = (r.get("ACT Symbol") or r.get("Symbol") or "").strip()
        nm = (r.get("Security Name") or "").strip()
        exch = _OTHER_EXCH.get((r.get("Exchange") or "").strip())
        if not sym or not nm or not exch:
            continue
        out.append(
            {
                "exchange": exch,
                "symbol": sym,
                "name": nm,
                "segment": "main",
                "asset_type": "equity",
                "ticker": sym,
            }
        )
    return out


LANES: dict[str, Callable[[], list[Row]]] = {
    "hkex": fetch_hkex,
    "szse": fetch_szse,
    "sse": fetch_sse,
    "twse": fetch_twse,
    "wiki": fetch_wiki,
    "jpx": fetch_jpx,
    "nse": fetch_nse,
    "bse": fetch_bse,
    "us": fetch_us,
    "krx200": fetch_krx200,
}

# Incremental-by-default (operator ruling 2026-09-16: bulk re-fetching
# risks upstream blocks). A lane whose rows were all fetched within its
# max age is skipped entirely; --force refetches, --max-age-days N
# overrides the default for every lane in one run.
LANE_MAX_AGE_DAYS = {"nse": 25, "bse": 25}
DEFAULT_MAX_AGE_DAYS = 80
LANE_EXCHANGES = {
    "hkex": ["HKEX"],
    "szse": ["SZSE"],
    "sse": ["SSE"],
    "twse": ["TWSE"],
    "jpx": ["TSE"],
    "nse": ["NSE"],
    "bse": ["BSE"],
    "us": ["NASDAQ", "NYSE", "NYSEAMER", "NYSEARCA", "BATS"],
    "krx200": ["KRX"],
}
LANE_SEGMENTS = {  # wiki spans 4 exchanges; TSX also fed by tmx lane
    "wiki": [
        ("LSE", "ftse100"),
        ("XETRA", "dax40"),
        ("EURONEXT", "cac40"),
        ("TSX", "tsx60"),
    ],
    "krx200": [("KRX", "kospi200")],
}


def lane_fresh(con: duckdb.DuckDBPyConnection, lane: str, max_age: int) -> bool:
    """True when every exchange(/segment) the lane writes has a
    ``fetched_at`` within ``max_age`` days (missing data = not fresh)."""
    cutoff = date.today() - timedelta(days=max_age)
    pairs = LANE_SEGMENTS.get(lane)
    fallback = LANE_EXCHANGES.get(lane, [lane.upper()])
    probes: list[tuple[str, str | None]] = (
        [(e, seg) for e, seg in pairs] if pairs else [(e, None) for e in fallback]
    )
    for exch, seg in probes:
        if seg is None:
            row = con.execute(
                "select max(fetched_at) from exchange_listings where exchange = ?",
                [exch],
            ).fetchone()
        else:
            row = con.execute(
                "select max(fetched_at) from exchange_listings where exchange = ? and segment = ?",
                [exch, seg],
            ).fetchone()
        if not row or not row[0] or row[0] < cutoff:
            return False
    return True


# ------------------------------------------------------------------ store


def _connect() -> duckdb.DuckDBPyConnection:
    con = connect_with_lock_retry(lambda: duckdb.connect(str(DB), **memory_cap_config()))
    cols = [r[0] for r in con.execute("describe exchange_listings").fetchall()]
    if "fetched_at" not in cols:
        con.execute("alter table exchange_listings add column fetched_at date")
        con.execute(
            "update exchange_listings set fetched_at = ? where fetched_at is null",
            [BACKFILL_DATE],
        )
    return con


def fold(
    con: duckdb.DuckDBPyConnection, rows: list[Row], run_date: str, apply: bool
) -> tuple[list[Row], list[Row]]:
    """Diff vs store, then insert new rows idempotently. Returns
    (new_rows, gone_rows) — gone = store symbols absent from the master
    (rename/delisting flags, review-only)."""
    if not rows:
        return [], []
    new_rows: list[Row] = []
    gone_rows: list[Row] = []
    by_exch: dict[str, list[Row]] = {}
    for r in rows:
        by_exch.setdefault(r["exchange"], []).append(r)
    for exch, grp in by_exch.items():
        sub_new, sub_gone = _fold_one(con, grp, run_date, apply)
        new_rows += sub_new
        gone_rows += sub_gone
    return new_rows, gone_rows


def _fold_one(
    con: duckdb.DuckDBPyConnection, rows: list[Row], run_date: str, apply: bool
) -> tuple[list[Row], list[Row]]:
    exch = rows[0]["exchange"]
    segs = sorted({r["segment"] for r in rows})
    seg_sql = " and segment in (" + ",".join("?" * len(segs)) + ")"
    # The dedupe key space is EVERY stored row of the fetched segments — a
    # fetched symbol never inserts a second row beside a stored one.
    store = con.execute(
        "select symbol, segment from exchange_listings where exchange = ?" + seg_sql,  # noqa: S608  # placeholders only — constant SQL + ? segments
        [exch, *segs],
    ).fetchall()
    store_keys = {(exch, s, g) for s, g in store}
    fetched = {(r["exchange"], r["symbol"], r["segment"]) for r in rows}
    new_rows = [r for r in rows if (r["exchange"], r["symbol"], r["segment"]) not in store_keys]
    # Fold guard (S8): only rows of the fetched asset classes can go `gone` —
    # the equity master must not flag the D16 debt/G-sec backfill rows that
    # still share segment `main` (7,862 spurious `gone` on 2026-12-04).
    atypes = sorted({r.get("asset_type") or "equity" for r in rows})
    typed_sql = (  # noqa: S608  # placeholders only — constant SQL + ? segments / asset types
        "select symbol, segment from exchange_listings where exchange = ?"
        + seg_sql
        + " and (asset_type in ("
        + ",".join("?" * len(atypes))
        + ") or asset_type is null)"
    )
    typed = con.execute(typed_sql, [exch, *segs, *atypes]).fetchall()
    gone = sorted({(exch, s, g) for s, g in typed} - fetched)
    if apply and new_rows:
        # One transaction for the batch (write_txn): steady-state runs fold
        # a handful of rows, but a full re-fold replays the ~52k-row table —
        # per-row autocommit costs one fsync per statement there — and a
        # mid-batch failure must not leave a partial fold behind. The insert
        # itself is one set-based statement (UNNEST; sql_duckdb_perf_audit
        # addendum measured ~950x vs per-row, write_path_setbased_completion
        # S2).
        with write_txn(con):
            cols = list(
                zip(
                    *(
                        (
                            r.get("isin"),
                            r.get("name"),
                            r.get("industry"),
                            r.get("asset_type", "equity"),
                            r["exchange"],
                            r["segment"],
                            r["symbol"],
                            run_date,
                        )
                        for r in new_rows
                    ),
                    strict=True,
                )
            )
            con.execute(
                "insert into exchange_listings (isin, name, industry, asset_type,"
                " exchange, segment, symbol, fetched_at) "
                "select unnest(?::varchar[]), unnest(?::varchar[]), unnest(?::varchar[]),"
                " unnest(?::varchar[]), unnest(?::varchar[]), unnest(?::varchar[]),"
                " unnest(?::varchar[]), unnest(?::date[])",
                cols,
            )
    # Existing keys are REFRESHED, never left at first-seen metadata: the
    # 2026-09-15 D16 backfill stamped ~1.8k NSE rows with pseudo-ISINs
    # ('NSE:<SYMBOL>') and an insert-only fold carried them (and every rename)
    # forever (2026-12-04, company_ticker_exchange_normalisation S9). A
    # null/blank master value never clobbers a stored one.
    if apply and len(rows) > len(new_rows):
        all_cols = list(
            zip(
                *(
                    (
                        r["symbol"],
                        r["segment"],
                        r.get("isin") or "",
                        r.get("name") or "",
                        r.get("industry") or "",
                    )
                    for r in rows
                ),
                strict=True,
            )
        )
        changed = con.execute(
            "update exchange_listings set"
            " isin = coalesce(nullif(v.isin, ''), exchange_listings.isin),"
            " name = coalesce(nullif(v.name, ''), exchange_listings.name),"
            " industry = coalesce(nullif(v.industry, ''), exchange_listings.industry),"
            " fetched_at = ?::date"
            " from (select unnest(?::varchar[]) symbol, unnest(?::varchar[]) segment,"
            " unnest(?::varchar[]) isin, unnest(?::varchar[]) name,"
            " unnest(?::varchar[]) industry) v"
            " where exchange_listings.exchange = ? and exchange_listings.segment = v.segment"
            " and exchange_listings.symbol = v.symbol",
            [run_date, *all_cols, exch],
        ).fetchone()
        print(f"[{exch}] refreshed={changed[0] if changed else 'n/a'} existing rows", flush=True)
    return new_rows, [{"exchange": e, "symbol": s, "segment": g} for e, s, g in gone]


#: NSE/BSE symbol series that name an INSTRUMENT carried on an equity master,
#: not a company: rights entitlements (-RE), partly-paid / warrants rows
#: (-WQ, -PP), InvIT / REIT units (-IV, -RR). Seeding them minted
#: "SML Mahindra Limited-RE" as a company (2026-12-04,
#: company_ticker_exchange_normalisation S5).
INSTRUMENT_SERIES = frozenset({"RE", "WQ", "PP", "IV", "RR"})


def is_instrument_series(symbol: str) -> bool:
    """True for ``<SYMBOL>-<series>`` rows whose series is an instrument."""
    head, sep, tail = symbol.rpartition("-")
    return bool(head) and bool(sep) and tail.upper() in INSTRUMENT_SERIES


def _escape_like(text: str) -> str:
    """Escape ``\\``, ``%`` and ``_`` for a ``LIKE … ESCAPE '\\'`` pattern."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def listed_carrier(cur: Any, ticker: str, isin: str = "") -> str | None:
    """The entity that already IS this listing, else ``None`` (D19 follow-up).

    ISIN is the decisive key and ``entity_identifiers`` already holds it for
    every verified/note-backed company (6,017 distinct ISINs live 2026-12-08);
    the ``exchange_listings`` master carries one on only 12,911 of 44,471
    equity rows, hence the fallback. The fallback compares the ticker
    **base**, because canonicals carry exchange-suffixed Yahoo tickers
    (``PCBL.NS``, written by S1/ticker_hygiene) while a listing lane hands
    over the bare trading symbol (``PCBL``) — the old verbatim compare read
    those as different companies and minted a second stub (``PCBL Chemical``,
    folded 2026-12-08, ``d14_stub_ticker_and_industry_convergence.md`` §7).
    """
    if isin:
        try:
            hit = cur.execute(
                "select entity_name from entity_identifiers"
                " where identifier_type = 'isin' and identifier_value = ?",
                (isin,),
            ).fetchone()
        except sqlite3.Error:  # minimal fixtures / older stores lack the table
            hit = None
        if hit:
            return hit[0]
    tk = (ticker or "").strip().upper()
    if not tk:
        return None
    base, _sep, _suffix = tk.partition(".")
    hit = cur.execute(
        "select name from entities where entity_type = 'company'"
        " and ticker is not null and (upper(ticker) = ? or upper(ticker) = ?"
        " or upper(ticker) like ? escape '\\')",
        (tk, base, _escape_like(base) + ".%"),
    ).fetchone()
    return hit[0] if hit else None


def seed_stubs(
    new_rows: list[Row], apply: bool, con: sqlite3.Connection | None = None
) -> list[tuple[str, str]]:
    """D14 seeder (promoted): CHECK-safe entity stubs, INSERT OR IGNORE.
    Rejects (CHECK/normalization) are skipped to the worklist, not fatal —
    the sqlite-legacy engine raises sqlite3.IntegrityError, the DuckDB
    research store duckdb.ConstraintException; both are caught below."""
    made: list[tuple[str, str]] = []
    if not new_rows:
        return made
    own = con is None
    con = con or connect(REPO / "memory" / "research.db")
    cur = con.cursor()
    for r in new_rows:
        if r.get("asset_type", "equity") != "equity" or is_instrument_series(r["symbol"]):
            continue
        nm = clean_name(r.get("name") or "")
        if not nm or len(nm) < 3:
            continue
        try:
            # lanes without an explicit ticker (wiki/hkex/szse/twse/sse)
            # seed the exchange symbol as ticker — never NULL (NULL-ticker
            # stubs collided with the SSE junk-cleanup signature 2026-09-16)
            tk = r.get("ticker") or r["symbol"]
            # D19 dedupe guard: an entity that already IS this listing is the
            # same listed company (NSE/BSE name variants, note rows, a rename
            # under a different spelling) — never seed a second stub for it
            # (duplicate-ticker bug class, 2026-09-16). ISIN decides when the
            # row carries one; the ticker-base fallback catches bare trading
            # symbols facing suffixed canonical tickers (D19 follow-up
            # 2026-12-08 — see listed_carrier).
            if tk and listed_carrier(cur, tk, r.get("isin") or ""):
                continue
            cur.execute(
                "insert or ignore into entities (name, ticker, normalized_name,"
                " entity_type) values (?,?,?,?)",
                # CJK-only registry names (SZSE/SSE listings without a Latin
                # form) slug to "" under the [A-Za-z0-9_] filter — fall back
                # to the ticker slug so the normalization contract (every
                # entity carries a non-empty normalized_name) holds. The
                # ticker is unique per listing (D19 guard), and ticker-as-
                # slug has precedent (2 pre-existing rows).
                (nm, tk, normalized_name(nm) or normalized_name(tk), "company"),
            )
            if cur.rowcount:
                made.append((nm, r.get("ticker") or r["symbol"]))
        except sqlite3.IntegrityError, duckdb.ConstraintException:
            # The canonical research store is the DuckDB proxy: INSERT OR
            # IGNORE swallows UNIQUE conflicts, but a CHECK violation raises
            # duckdb.ConstraintException — sqlite3.IntegrityError alone
            # never fired on the live path, turning a "skipped to worklist"
            # rejection into a fatal run. Engine-neutral catch (2026-11-28).
            continue
    con.commit()
    if own:
        con.close()
    return made


def write_worklist(new_rows: list[Row], gone: list[Row], seeded: list[tuple[str, str]]) -> None:
    """Merge with the previous worklist — a per-run overwrite clobbered
    the TSX60 evidence during the 2026-09-16 SSE re-run. Old rows whose
    key is not superseded by this run stay (review continuity)."""
    WORKLIST.parent.mkdir(parents=True, exist_ok=True)
    seed_map = {n: t for n, t in seeded}
    fresh = []
    for r in new_rows:
        nm = clean_name(r.get("name") or "")
        fresh.append(
            [
                r["exchange"],
                r["symbol"],
                r.get("name", ""),
                r["segment"],
                "new",
                seed_map.get(nm, ""),
            ]
        )
    for r in gone:
        fresh.append([r["exchange"], r["symbol"], "", r["segment"], "gone-review", ""])
    fresh_keys = {(r[0], r[1], r[3], r[4]) for r in fresh}
    kept = []
    if WORKLIST.exists():
        with WORKLIST.open(newline="") as fh:
            rd = csv.reader(fh)
            next(rd, None)
            for row in rd:
                if len(row) == 6 and (row[0], row[1], row[3], row[4]) not in fresh_keys:
                    kept.append(row)
    with WORKLIST.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["exchange", "symbol", "name", "segment", "status", "seeded_entity"])
        w.writerows(fresh + kept)


def _scratch_path(lane: str) -> Path:
    return FETCH_SCRATCH / f"{lane}.json"


def _fetch_lane(lane: str, args: argparse.Namespace) -> tuple[list[Row], bool]:
    """Fetch one lane's master. Returns ``(rows, failed)``; on failure the
    lane's previous scratch file is the stale fallback (review-only rows)."""
    try:
        if lane == "tmx":
            rows = ingest_tmx(args.tmx_file) if args.tmx_file else []
        elif lane == "krx":
            rows = ingest_krx(args.krx_file) if args.krx_file else []
        else:
            rows = LANES[lane]()
    except OSError as e:
        print(f"[{lane}] FETCH-FAILED: {str(e)[:80]}", flush=True)
        rows = []
        scratch = _scratch_path(lane)
        if scratch.exists():
            try:
                rows = json.loads(scratch.read_text())
                print(f"[{lane}] STALE-FALLBACK: {len(rows)} rows from {scratch}", flush=True)
            except OSError, ValueError:
                rows = []
        return rows, True
    return rows, False


def _stage_lane(lane: str, rows: list[Row], failed: bool) -> None:
    """Hand-off artifact: the lane's rows land in its scratch file (tmp +
    rename, so the writer never reads a half-written file). Every mode
    stages, so a later stall, kill or ``--apply-only`` never re-fetches. A
    failed fetch that found nothing never clobbers a good scratch with ``[]``."""
    if failed and not rows:
        return
    scratch = _scratch_path(lane)
    tmp = scratch.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows))
    os.replace(tmp, scratch)
    print(f"[{lane}] fetched={len(rows)} rows -> {scratch}", flush=True)


def _fetch_worker(lane: str, args: argparse.Namespace, inbox: Queue) -> None:
    """Fetch -> stage -> hand the lane to the writer thread. Never opens the
    store. An unexpected exception travels to the writer as itself, so one
    lane's bug still lets every other lane apply."""
    try:
        rows, failed = _fetch_lane(lane, args)
        _stage_lane(lane, rows, failed)
    except Exception as e:  # noqa: BLE001  # forwarded, re-raised on the main thread
        inbox.put(e)
        return
    inbox.put(lane)


def _apply_staged(lane: str, run_date: str, apply: bool, sink: dict[str, list[Row]]) -> None:
    """WRITER THREAD ONLY: read the lane's scratch file and fold it into
    ``sources.duckdb``. ``sink`` accumulates (new, gone) for the stub seeding
    and worklist that run once, after every lane is in."""
    scratch = _scratch_path(lane)
    rows = jsonio.loads(scratch.read_text()) if scratch.is_file() else []
    try:
        con = _connect()
        try:
            new, gone = fold(con, rows, run_date, apply)
        finally:
            con.close()
    except OSError as e:  # store failures never block other lanes
        print(f"[{lane}] FAILED: {str(e)[:80]}", flush=True)
        sink["gone"].append(
            {"exchange": lane, "symbol": "", "segment": "", "status": "lane-failed"}
        )
        return
    sink["new"] += new
    sink["gone"] += gone
    print(f"[{lane}] applied={len(rows)} new={len(new)} gone={len(gone)}", flush=True)


def _writer(inbox: Queue, expected: int, run_date: str, apply: bool) -> dict[str, list]:
    """The designated writer: consumes ``expected`` hand-offs (a lane name,
    or an exception from a fetch worker) and applies each the moment it
    arrives. Returns the (new, gone, errors) sink."""
    sink: dict[str, list] = {"new": [], "gone": [], "errors": []}
    for _ in range(expected):
        item = inbox.get()
        if isinstance(item, BaseException):
            sink["errors"].append(item)
            continue
        _apply_staged(str(item), run_date, apply, sink)
    return sink


def main() -> int:  # noqa: C901  # arg-dispatch main (flag-per-lane CLI; exit codes: 0 ok, 2 usage)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "lanes",
        nargs="*",
        choices=sorted(LANES) + ["tmx", "krx"],
        help="lanes to run (default: all scriptable)",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="write store + seed stubs (default: dry-run)",
    )
    ap.add_argument(
        "--fetch-only",
        action="store_true",
        help="fetch exchange masters, stage rows to scratch JSON (no store writes); pairs with --apply-only",
    )
    ap.add_argument(
        "--apply-only",
        action="store_true",
        help="apply staged exchange rows (no fetch); pairs with --fetch-only",
    )
    ap.add_argument(
        "--tmx-file",
        type=Path,
        action="append",
        default=[],
        help="TMX xlsx path (tmx lane)",
    )
    ap.add_argument("--krx-file", type=Path, help="KRX json path (krx lane)")
    ap.add_argument("--no-seed", action="store_true", help="skip stub seeding (store refresh only)")
    ap.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help="freshness override for every lane (default: nse/bse 25d, rest 80d)",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="refetch even when a lane is fresh (bypass incremental default)",
    )
    ap.add_argument(
        "--jobs",
        type=int,
        default=4,
        help="fetch workers (default: 4); each lane is folded into the store as "
        "soon as ITS fetch finishes (0 = one worker per lane, 1 = sequential fetch)",
    )
    args = ap.parse_args()

    if args.fetch_only and args.apply_only:
        print("[exchange_sync] --fetch-only and --apply-only are mutually exclusive")
        return 2

    FETCH_SCRATCH.mkdir(parents=True, exist_ok=True)

    lanes = args.lanes or sorted(LANES)
    run_date = time.strftime("%Y-%m-%d")
    sink: dict[str, list] = {"new": [], "gone": [], "errors": []}
    seeded: list[tuple[str, str]] = []

    # --------------------------------------------------------------- #
    # Apply-only: no fetch, the writer drains the staged lanes        #
    # --------------------------------------------------------------- #
    if args.apply_only:
        for lane in lanes:
            _apply_staged(lane, run_date, args.apply, sink)
        all_new, all_gone = sink["new"], sink["gone"]
    else:
        # ------------------------------------------------------------ #
        # Fetch phase — one worker per lane, none touches the store     #
        # ------------------------------------------------------------ #
        if not args.force:
            probe = [ln for ln in lanes if ln not in ("tmx", "krx")]
            fresh_lanes: set[str] = set()
            if probe:
                con = _connect()
                try:
                    for lane in probe:
                        max_age = (
                            args.max_age_days
                            if args.max_age_days is not None
                            else LANE_MAX_AGE_DAYS.get(lane, DEFAULT_MAX_AGE_DAYS)
                        )
                        if lane_fresh(con, lane, max_age):
                            fresh_lanes.add(lane)
                            print(
                                f"[{lane}] skipped (fetched within {max_age}d — incremental default, --force refetches)",
                                flush=True,
                            )
                finally:
                    con.close()
            lanes = [ln for ln in lanes if ln not in fresh_lanes]

        inbox: Queue = Queue()
        n_staged = len(lanes)
        # The writer starts first and applies each lane the moment its
        # scratch file lands — a slow lane never holds another lane's write.
        holder: dict[str, dict[str, list[Row]]] = {}

        def run_writer() -> None:
            holder["sink"] = _writer(inbox, n_staged, run_date, args.apply)

        writer = None if args.fetch_only else threading.Thread(target=run_writer, name="writer")
        if writer:
            writer.start()
        workers = args.jobs if args.jobs > 0 else max(n_staged, 1)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="lane") as ex:
            for lane in lanes:
                ex.submit(_fetch_worker, lane, args, inbox)
        if writer:
            writer.join()
            sink = holder["sink"]
        if args.fetch_only:
            print(f"[FETCH-ONLY] staged {n_staged} lanes -> {FETCH_SCRATCH}")
            return 0
        if sink["errors"]:
            err = sink["errors"][0]
            raise err if isinstance(err, BaseException) else RuntimeError(str(err))
        all_new, all_gone = sink["new"], sink["gone"]

    if args.apply and not args.no_seed:
        seeded = seed_stubs(all_new, apply=True)
        print(f"stubs seeded: {len(seeded)}")
        for n, t in seeded[:10]:
            print(f"  + {n} ({t})")
    elif all_new and not args.apply:
        print(f"DRY-RUN: {len(all_new)} new rows not written (use --apply)")
    elif all_new and args.no_seed:
        print(f"store-only: {len(all_new)} rows folded, stub seeding skipped")
    write_worklist(all_new, all_gone, seeded)
    if seeded:
        print("hooks: mca_cin_resolve.py ogd (Indian stubs) | enrich_from_yfinance (labels)")
    return 0


if __name__ == "__main__":
    main()
