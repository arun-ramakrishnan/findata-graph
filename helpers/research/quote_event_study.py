#!/usr/bin/env python3
"""S5 — quote-dated event study (report-only trial, no served metric).

Pre-registered in ``doc/local/evaluations/quote_dating_event_study.md``.
Events are dated ``quotes`` rows (``valid_from``, `printed_issue_date`);
the entry bar is the FIRST weekly price bar STRICTLY AFTER the event
date (structural lookahead guard), with forward raw and sector-abnormal
returns at 4/13/26 weeks. Undated quote rows stay excluded, never
imputed. The survivorship caveat is printed on every report header.

Usage::

    python3 helpers/research/quote_event_study.py run
    python3 helpers/research/quote_event_study.py run --require-n 30
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from bisect import bisect_right
from datetime import date, datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.maintenance.price_sync import OUT_PATH  # noqa: E402
from helpers.research import event_study as es  # noqa: E402
from helpers.research.price_join import SURVIVORSHIP_CAVEAT  # noqa: E402

HORIZONS_DEFAULT = es.HORIZONS_DEFAULT
MIN_PRIMARY_N = 30
PRIMARY_HORIZON = 13
STRATA = ("source_tier", "speaker_role", "quote_kind")

_EXEC_RE = re.compile(
    r"(?i)\b(?:CEO|CFO|COO|CTO|CMD|MD|Chairman|Chairwoman|"
    r"Managing Director|Chief .* Officer|Executive Director)\b"
)


def _as_date(value: Any) -> date | None:
    """Coerce date/datetime/ISO string to a date (bar dates are parquet strings)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _speaker_role(title: Any) -> str:
    if title and _EXEC_RE.search(str(title)):
        return "executive"
    return "other_or_missing"


def _quote_kind(properties: Any) -> str:
    if not properties:
        return "untyped"
    try:
        parsed = json.loads(properties) if isinstance(properties, str) else properties
    except TypeError, ValueError:
        return "other_typed"
    if not isinstance(parsed, dict):
        return "other_typed"
    kind = parsed.get("kind")
    if not isinstance(kind, str) or not kind:
        return "untyped"
    if kind in ("sector_commentary", "catch_all"):
        return kind
    return "other_typed"


def load_quote_events(con) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Dated quote rows as event dicts + total/dated/undated counts."""
    rows = con.execute(
        "SELECT id, entity, source_tier, speaker_title, properties, valid_from "
        "FROM quotes WHERE valid_from IS NOT NULL ORDER BY valid_from, id"
    ).fetchall()
    events = [
        {
            "id": r["id"],
            "subject": r["entity"],
            "date": r["valid_from"],
            "source_tier": r["source_tier"] or "missing",
            "speaker_role": _speaker_role(r["speaker_title"]),
            "quote_kind": _quote_kind(r["properties"]),
        }
        for r in rows
    ]
    total = con.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
    undated = con.execute("SELECT COUNT(*) FROM quotes WHERE valid_from IS NULL").fetchone()[0]
    return events, {
        "total": int(total),
        "dated": len(events),
        "undated": int(undated),
    }


def _new_bucket(horizons: tuple[int, ...]) -> dict[int, dict[str, Any]]:
    return {h: {"raw": [], "abnormal": [], "censored": 0, "no_price": 0} for h in horizons}


def _summarize(per_h: dict[int, dict[str, Any]], horizons: tuple[int, ...]) -> list[dict]:
    rows: list[dict] = []
    for h in horizons:
        d = per_h[h]
        raw = d["raw"]
        abnormal = d["abnormal"]
        n = len(abnormal)
        sig = es._significance(abnormal, sum(1 for x in abnormal if x > 0), n)
        rows.append(
            {
                "horizon_weeks": h,
                "n": n,
                "censored": d["censored"],
                "no_price_data": d["no_price"],
                "median_raw": round(statistics.median(raw), 4) if raw else None,
                "pct_raw_positive": round(sum(1 for x in raw if x > 0) / n * 100, 1) if n else None,
                "median_abnormal": round(statistics.median(abnormal), 4) if abnormal else None,
                "pct_abnormal_positive": round(sum(1 for x in abnormal if x > 0) / n * 100, 1)
                if n
                else None,
                **sig,
            }
        )
    return rows


def study_quotes(
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    horizons: tuple[int, ...] = HORIZONS_DEFAULT,
) -> dict[str, Any]:
    """Run the strict-after-entry quote event study.

    Every event date maps to the first price bar with date strictly
    greater than the event date for both subject and sector peers.
    Events are quote rows (clustering disclosed in the report).
    """
    per_h: dict[int, dict[str, Any]] = {
        h: {"raw": [], "abnormal": [], "censored": 0, "no_price": 0} for h in horizons
    }
    strata: dict[str, dict[str, dict[int, dict[str, Any]]]] = {group: {} for group in STRATA}
    strata_event_counts: dict[str, dict[str, int]] = {group: {} for group in STRATA}
    bar_dates: dict[str, list[date]] = {}
    for sym, bars in prices.items():
        bar_dates[sym] = [d for b in bars if (d := _as_date(b[0])) is not None]

    for event in events:
        subject = event["subject"]
        ev_date = _as_date(event["date"])
        strat_values = {g: event.get(g, "missing") for g in STRATA}
        for g, value in strat_values.items():
            strata_event_counts[g][value] = strata_event_counts[g].get(value, 0) + 1
            strata[g].setdefault(value, _new_bucket(horizons))

        ticker = tickers.get(subject)
        bars = prices.get(ticker) if ticker else None
        if not bars or ev_date is None:
            for h in horizons:
                per_h[h]["no_price"] += 1
            for g, value in strat_values.items():
                for h in horizons:
                    strata[g][value][h]["no_price"] += 1
            continue

        idx = bisect_right(bar_dates[ticker], ev_date)
        if idx >= len(bars):
            for h in horizons:
                per_h[h]["censored"] += 1
            for g, value in strat_values.items():
                for h in horizons:
                    strata[g][value][h]["censored"] += 1
            continue

        peer_returns: dict[int, list[float]] = {h: [] for h in horizons}
        for peer in peers.get(subject, set()):
            pticker = tickers.get(peer)
            pbars = prices.get(pticker) if pticker else None
            if not pbars:
                continue
            pidx = bisect_right(bar_dates[pticker], ev_date)
            if pidx >= len(pbars):
                continue
            for h in horizons:
                pr = es._forward_return(pbars, pidx, h)
                if pr is not None:
                    peer_returns[h].append(pr)

        for h in horizons:
            raw = es._forward_return(bars, idx, h)
            if raw is None or not peer_returns[h]:
                per_h[h]["censored"] += 1
                for g, value in strat_values.items():
                    strata[g][value][h]["censored"] += 1
                continue
            abnormal = raw - statistics.median(peer_returns[h])
            per_h[h]["raw"].append(raw)
            per_h[h]["abnormal"].append(abnormal)
            for g, value in strat_values.items():
                strata[g][value][h]["raw"].append(raw)
                strata[g][value][h]["abnormal"].append(abnormal)

    return {
        "n_events": len(events),
        "rows": _summarize(per_h, horizons),
        "strata": {
            g: {
                value: {
                    "n_events": strata_event_counts[g][value],
                    "rows": _summarize(bucket, horizons),
                }
                for value, bucket in sorted(strata[g].items())
            }
            for g in STRATA
        },
    }


def decide(rows: list[dict[str, Any]]) -> str:
    """Apply the pre-registered primary 13-week decision rule."""
    row = next((r for r in rows if r["horizon_weeks"] == PRIMARY_HORIZON), None)
    if row is None:
        return "NO PRE-REGISTERED SIGNAL (parked) — 13w horizon absent"
    n = row["n"]
    p = row["p_wilcoxon"]
    ci = row["ci90"]
    excludes_zero = bool(ci and (ci[0] > 0 or ci[1] < 0))
    if n >= MIN_PRIMARY_N and p is not None and p < 0.05 and excludes_zero:
        direction = "positive" if (row["median_abnormal"] or 0) > 0 else "negative"
        return f"SIGNAL PRESENT ({direction}) — report-only; follow-up proposal required"
    return "NO PRE-REGISTERED SIGNAL (parked) — report-only"


def run_study(
    con=None,
    prices_path: Path = OUT_PATH,
    horizons: tuple[int, ...] = HORIZONS_DEFAULT,
) -> dict[str, Any]:
    """Load live/shared inputs read-only and run the quote study."""
    own_con = con is None
    if own_con:
        con = connect(read_only=True)
    try:
        events, counts = load_quote_events(con)
        tickers = es.entity_tickers(con)
        peers = es.sector_peers(con)
    finally:
        if own_con:
            con.close()
    prices = es.load_prices(prices_path)
    result = study_quotes(events, tickers, prices, peers, horizons=horizons)
    result["counts"] = counts
    result["decide"] = decide(result["rows"])
    return result


def _fmt(value: Any, fmt: str = "+.4f") -> str:
    if value is None:
        return "—"
    if isinstance(value, tuple):
        return f"[{value[0]:+.4f}, {value[1]:+.4f}]"
    if isinstance(value, float):
        return format(value, fmt)
    return str(value)


def format_report(result: dict[str, Any]) -> str:
    """Markdown report header + full-sample and stratified tables."""
    c = result["counts"]
    lines = [
        f"> **Caveat:** {SURVIVORSHIP_CAVEAT}",
        "",
        f"- Events: {c['dated']} dated quote rows; undated excluded "
        f"(never imputed): {c['undated']} of {c['total']} total quote rows; "
        "no undated comparison attempted.",
        "- Lookahead guard: entry = first weekly bar STRICTLY after "
        "`quotes.valid_from`; horizon return = `close[entry+h] / "
        "close[entry] - 1`; sector-abnormal = raw minus median sector-peer "
        "forward return; horizons = 4, 13, 26 weeks.",
        "",
        "## Full dated sample",
        "",
        "| h(wk) | N | censored | no_px | med_raw | %raw+ | med_abn | %abn+ | p_wilcoxon | p_sign | ci90 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in result["rows"]:
        lines.append(
            f"| {r['horizon_weeks']} | {r['n']} | {r['censored']} | "
            f"{r['no_price_data']} | {_fmt(r['median_raw'])} | "
            f"{_fmt(r['pct_raw_positive'], '.1f')} | {_fmt(r['median_abnormal'])} | "
            f"{_fmt(r['pct_abnormal_positive'], '.1f')} | "
            f"{_fmt(r['p_wilcoxon'], '.4f')} | {_fmt(r['p_sign'], '.4f')} | "
            f"{_fmt(r['ci90'])} |"
        )
    for group in STRATA:
        lines.extend(
            [
                "",
                f"## Stratified by `{group}` (descriptive only)",
                "",
                "| stratum | h(wk) | events | N | censored | no_px | med_raw | med_abn | p_wilcoxon |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for value, bucket in result["strata"][group].items():
            for r in bucket["rows"]:
                lines.append(
                    f"| {value} | {r['horizon_weeks']} | {bucket['n_events']} | "
                    f"{r['n']} | {r['censored']} | {r['no_price_data']} | "
                    f"{_fmt(r['median_raw'])} | {_fmt(r['median_abnormal'])} | "
                    f"{_fmt(r['p_wilcoxon'], '.4f')} |"
                )
    lines.extend(["", f"**Verdict:** {result['decide']}"])
    return "\n".join(lines)


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["run"], help="run quote-dated event study")
    parser.add_argument("--prices", type=Path, default=OUT_PATH)
    parser.add_argument("--horizons", default=",".join(str(h) for h in HORIZONS_DEFAULT))
    parser.add_argument("--require-n", type=int, default=None)
    args = parser.parse_args(argv)
    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    result = run_study(prices_path=args.prices, horizons=horizons)
    print(format_report(result))
    primary = next((r for r in result["rows"] if r["horizon_weeks"] == 13), None)
    if args.require_n is not None and (primary is None or primary["n"] < args.require_n):
        print(
            f"--require-n {args.require_n}: only "
            f"{primary['n'] if primary else 0} scoreable 13w event(s); exiting 3."
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
