"""Worklist ticker fill (2026-12-17): existing entities' DB tickers must
reach the enhancement worklist. _missing_ticker_items ("no ticker on
file — manual lookup before listing claims") used to fire on any company
that was neither an exchange-seeded stub nor created this run — Indian
Bank (INDIANB.NS), Karnataka Bank (KTKBANK.NS) and Hero Motors
(HEROMOTORS.NS) were all false-flagged on the Nykaa edition because
`tickers` never consulted the entities table for existing rows."""

from __future__ import annotations

import duckdb
import pytest

from helpers.core import parse_newsletter as pn


@pytest.fixture()
def conn():
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE entities (name VARCHAR, ticker VARCHAR, "
        "entity_type VARCHAR, file_path VARCHAR)"
    )
    con.execute(
        "INSERT INTO entities VALUES "
        "('Indian Bank', 'INDIANB.NS', 'company', 'findata/Companies/Banking/Indian_Bank.md'), "
        "('Karnataka Bank', 'KTKBANK.NS', 'company', 'findata/Companies/Banking/Karnataka_Bank.md'), "
        "('Hero Motors', NULL, 'company', 'findata/Companies/Automotive/Hero_Motors.md')"
    )
    return con


def test_existing_entity_tickers_fill_from_db(conn):
    tickers = pn._fill_db_tickers(
        conn,
        [("Indian Bank", 3, "Banking"), ("Karnataka Bank", 5, "Banking")],
        {},
    )
    assert tickers["Indian Bank"] == "INDIANB.NS"
    assert tickers["Karnataka Bank"] == "KTKBANK.NS"


def test_no_ticker_stays_absent_so_listed_missing_fires(conn):
    tickers = pn._fill_db_tickers(conn, [("Hero Motors", 7, "Auto Ancillary")], {})
    assert tickers.get("Hero Motors") is None
    items = pn._missing_ticker_items([], [("Hero Motors", 7, "Auto Ancillary")], set(), tickers)
    assert [i["name"] for i in items] == ["Hero Motors"]


def test_fill_never_clobbers_caller_entries(conn):
    tickers = pn._fill_db_tickers(conn, [("Indian Bank", 3, "Banking")], {})
    tickers["Indian Bank"] = "MANUALLY.PINNED"
    pn._fill_db_tickers(conn, [("Indian Bank", 3, "Banking")], tickers)
    assert tickers["Indian Bank"] == "MANUALLY.PINNED"
