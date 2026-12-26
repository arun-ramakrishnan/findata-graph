"""Unit tests for helpers/research/metric_value.py (S4)."""

import pytest

from helpers.research.metric_value import parse_metric_value


def test_plain_and_comma_numbers():
    assert parse_metric_value("10.1") == {
        "kind": "number",
        "value": 10.1,
        "low": None,
        "mid": None,
        "high": None,
        "is_range": False,
        "unit_hint": None,
        "parse_error": None,
    }
    assert parse_metric_value("-0.33")["value"] == -0.33
    assert parse_metric_value("1,000")["value"] == 1000.0
    assert parse_metric_value("1,23,456.5")["value"] == 123456.5


def test_percent_and_ranges():
    p = parse_metric_value("9.9%")
    assert (p["kind"], p["value"], p["unit_hint"]) == ("percent", 9.9, "percent")
    assert parse_metric_value("-18.5%")["value"] == -18.5
    for raw, low, high in [
        ("6-8%", 6.0, 8.0),
        ("40 – 45%", 40.0, 45.0),
        ("10 to 12%", 10.0, 12.0),
        ("0.4 to 5%", 0.4, 5.0),
        ("10-15 basis points", 10.0, 15.0),
        ("20 to 30 bps", 20.0, 30.0),
    ]:
        r = parse_metric_value(raw)
        assert r["kind"] == "range", raw
        assert r["is_range"] is True
        assert (r["low"], r["high"]) == (low, high), raw
        assert r["value"] == r["mid"] == (low + high) / 2
        assert r["parse_error"] is None
    bad = parse_metric_value("2000 to 37.4%")
    assert bad["kind"] == "unparsed"
    assert bad["value"] is None and bad["parse_error"] == "range_inverted"


def test_currency_formats_convert_to_base_currency():
    inr_cases = {
        "₹885,078 Cr": 885078 * 1e7,
        "₹144,280 Cr": 144280 * 1e7,
        "₹ 1.96 lakh": 1.96e5,
        "Rs.22,000 Crores": 22000 * 1e7,
        "INR120 crores": 120 * 1e7,
        "₹23 bn": 23e9,
        "₹0.00045 Cr": 0.00045 * 1e7,
    }
    for raw, value in inr_cases.items():
        r = parse_metric_value(raw)
        assert (r["kind"], r["unit_hint"]) == ("currency", "inr"), raw
        assert r["value"] == pytest.approx(value), raw
    usd_cases = {
        "$1.2 billion": 1.2e9,
        "$ 400 million": 400e6,
        "$0.87Bn": 0.87e9,
        "$1billion": 1e9,
        "$2.5 bn": 2.5e9,
        "$2.75 billion": 2.75e9,
        "$600 mn": 600e6,
        "$24Bn": 24e9,
        "USD 25.57 billion": 25.57e9,
    }
    for raw, value in usd_cases.items():
        r = parse_metric_value(raw)
        assert (r["kind"], r["unit_hint"]) == ("currency", "usd"), raw
        assert r["value"] == pytest.approx(value), raw


def test_bps_multiple_power_and_failures():
    bps = parse_metric_value("100 basis points")
    assert (bps["kind"], bps["value"], bps["unit_hint"]) == ("bps", 100.0, "bps")
    assert parse_metric_value("120bps")["value"] == 120.0
    assert parse_metric_value("1.4x")["kind"] == "multiple"
    assert parse_metric_value("1,200 MW")["value"] == 1200.0
    assert parse_metric_value("10 GW")["unit_hint"] == "gw"
    assert parse_metric_value("over 50% of global output")["kind"] == "unparsed"
    assert parse_metric_value("not-a-number")["parse_error"] == "unrecognized_format"
    null = parse_metric_value(None)
    assert (null["kind"], null["value"], null["parse_error"]) == (
        "null",
        None,
        "null_value",
    )
    assert parse_metric_value("")["kind"] == "null"
