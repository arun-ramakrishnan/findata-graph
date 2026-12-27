#!/usr/bin/env python3
"""Typed parser for company_metrics value strings (S4).

Observed live formats: plain numerics, Indian/US currency magnitudes
(``₹885,078 Cr``, ``$1.2 billion``, ``INR120 crores``, ``₹1.96 lakh``),
percents (``9.9%``), ranges (``6-8%``, ``40 – 45%``, ``10 to 12%``),
basis points (``100 bps`` / ``100 basis points``), multiples (``1.4x``)
and power (``1,200 MW`` / ``10 GW``). Anything else is returned with
``kind="unparsed"`` and a ``parse_error`` — callers keep the row and
count the failure, never drop or coerce it.
"""

from __future__ import annotations

import re

_RANGE_RE = re.compile(
    r"^([+-]?\d+(?:\.\d+)?)\s*%?\s*(?:-|to)\s*([+-]?\d+(?:\.\d+)?)\s*"
    r"(%|bps|basis\s*points?)?$",
    re.IGNORECASE,
)
_CURRENCY_RE = re.compile(
    r"^(?P<cur>₹|rs\.?|inr|us\$|\$|usd)\s*"
    r"(?P<num>[+-]?\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)\s*"
    r"(?P<unit>crores?|cr|lakhs?|lacs?|trillions?|billions?|bn|b|millions?|mn|m|"
    r"thousands?|k)?\.?$",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*%$")
_BPS_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*(bps|basis\s*points?)$", re.IGNORECASE)
_MULTIPLE_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*[xX]$")
_POWER_RE = re.compile(r"^([+-]?[\d,]+(?:\.\d+)?)\s*(GW|GWH|MW|MWH|KW)$", re.IGNORECASE)
_PLAIN_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?$")
_CURRENCY_SCALE = {
    "crore": 1e7,
    "crores": 1e7,
    "cr": 1e7,
    "lakh": 1e5,
    "lakhs": 1e5,
    "lac": 1e5,
    "lacs": 1e5,
    "million": 1e6,
    "millions": 1e6,
    "mn": 1e6,
    "m": 1e6,
    "billion": 1e9,
    "billions": 1e9,
    "bn": 1e9,
    "b": 1e9,
    "trillion": 1e12,
    "trillions": 1e12,
    "thousand": 1e3,
    "thousands": 1e3,
    "k": 1e3,
}


def _unparsed(raw: str | None, reason: str) -> dict:
    return {
        "kind": "unparsed",
        "value": None,
        "low": None,
        "mid": None,
        "high": None,
        "is_range": False,
        "unit_hint": None,
        "parse_error": reason,
    }


def _parsed(kind: str, value: float, unit_hint: str | None, **extra: object) -> dict:
    out = {
        "kind": kind,
        "value": value,
        "low": None,
        "mid": None,
        "high": None,
        "is_range": False,
        "unit_hint": unit_hint,
        "parse_error": None,
    }
    out.update(extra)
    return out


def parse_metric_value(raw: str | None) -> dict:
    """Parse one metric ``value_raw`` string into a typed record.

    Keys: ``kind`` (null/unparsed/number/currency/percent/bps/multiple/
    power/range), ``value`` (canonical number: mid for ranges; currency
    normalized to base INR/USD units), ``low``/``mid``/``high`` +
    ``is_range`` for ranges, ``unit_hint`` and ``parse_error``.
    """
    if raw is None or not str(raw).strip():
        return {
            "kind": "null",
            "value": None,
            "low": None,
            "mid": None,
            "high": None,
            "is_range": False,
            "unit_hint": None,
            "parse_error": "null_value",
        }
    txt = str(raw).strip().replace("–", "-").replace("—", "-")
    m = _RANGE_RE.match(txt)
    if m:
        low, high = float(m.group(1)), float(m.group(2))
        suffix = (m.group(3) or "").lower()
        unit_hint = "percent" if suffix.startswith("%") else "bps" if suffix else None
        if high < low:
            return _unparsed(raw, "range_inverted")
        mid = (low + high) / 2.0
        return _parsed(
            "range",
            mid,
            unit_hint,
            low=low,
            mid=mid,
            high=high,
            is_range=True,
        )
    m = _CURRENCY_RE.match(txt)
    if m:
        cur = m.group("cur").lower()
        scale = _CURRENCY_SCALE.get((m.group("unit") or "").lower(), 1.0)
        value = float(m.group("num").replace(",", "")) * scale
        unit_hint = "usd" if cur in {"$", "us$", "usd"} else "inr"
        return _parsed("currency", value, unit_hint)
    m = _PERCENT_RE.match(txt)
    if m:
        return _parsed("percent", float(m.group(1)), "percent")
    m = _BPS_RE.match(txt)
    if m:
        return _parsed("bps", float(m.group(1)), "bps")
    m = _MULTIPLE_RE.match(txt)
    if m:
        return _parsed("multiple", float(m.group(1)), "x")
    m = _POWER_RE.match(txt)
    if m:
        return _parsed("power", float(m.group(1).replace(",", "")), m.group(2).lower())
    m = _PLAIN_RE.match(txt)
    if m:
        return _parsed("number", float(txt.replace(",", "")), None)
    return _unparsed(raw, "unrecognized_format")
