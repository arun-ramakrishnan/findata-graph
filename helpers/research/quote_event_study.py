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
import hashlib
import json
import re
import statistics
import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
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
SEED = 42
BOOTSTRAP_RESAMPLES = 2000
PERMUTATION_RESAMPLES = 10000
TYPED_KINDS = ("catch_all", "sector_commentary")
CONFIRM_CUTOFF = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
CONFIRM_MANIFEST = (
    _REPO_ROOT / "bench_data" / "alpha_research" / "quote_dated_followup_manifest.json"
)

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


def study_quotes(  # noqa: C901  # event-level event-study pipeline with peer/cutoff/strata branches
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

        idx = bisect_right(bar_dates.get(ticker, []), ev_date)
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
            pidx = bisect_right(bar_dates.get(pticker, []), ev_date)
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


# -- follow-up S5 Q1/Q2: deduplicated, entity-clustered replication ---------


def dedupe_events(
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Collapse quote rows to distinct ``(entity, valid_from)`` clusters.

    Keeps per-cluster row counts/IDs for disclosure; the first row's
    metadata is retained only for descriptive strata (not primary Q1).
    """
    groups: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    order: list[tuple[str, Any]] = []
    for ev in events:
        key = (ev["subject"], _as_date(ev["date"]))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(ev)
    dedup: list[dict[str, Any]] = []
    sizes: list[int] = []
    for key in order:
        group = groups[key]
        sizes.append(len(group))
        first = dict(group[0])
        first["date"] = key[1]
        first["quote_count"] = len(group)
        first["quote_ids"] = [g.get("id") for g in group]
        dedup.append(first)
    meta = {
        "input_rows": len(events),
        "clusters": len(dedup),
        "duplicate_rows": len(events) - len(dedup),
        "max_rows_per_cluster": max(sizes, default=0),
        "min_rows_per_cluster": min(sizes, default=0),
        "mean_rows_per_cluster": round(len(events) / len(dedup), 3) if dedup else 0.0,
    }
    return dedup, meta


def collect_outcomes(  # noqa: C901  # per-horizon + peer-return outcome accumulation
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    horizons: tuple[int, ...] = HORIZONS_DEFAULT,
    *,
    date_shift_weeks: int = 0,
) -> dict[int, dict[str, Any]]:
    """Collect raw/abnormal single-event returns under the strict bar guard.

    ``date_shift_weeks`` shifts the event date before applying the first
    bar strictly after it (negative = pre-event placebo). Returns per
    horizon raw, abnormal, ``(entity, abnormal)`` pairs and exclusion
    counts; no aggregation loss of entity identity.
    """
    per_h: dict[int, dict[str, Any]] = {
        h: {
            "raw": [],
            "abnormal": [],
            "entity_abnormal": [],
            "censored": 0,
            "no_price": 0,
        }
        for h in horizons
    }
    bar_dates: dict[str, list[date]] = {}
    for sym, bars in prices.items():
        bar_dates[sym] = [d for b in bars if (d := _as_date(b[0])) is not None]
    shift = timedelta(weeks=date_shift_weeks)
    for event in events:
        subject = event["subject"]
        ev_date = _as_date(event["date"])
        if ev_date is not None and date_shift_weeks:
            ev_date = ev_date + shift
        ticker = tickers.get(subject)
        bars = prices.get(ticker) if ticker else None
        if not bars or ev_date is None:
            for h in horizons:
                per_h[h]["no_price"] += 1
            continue
        idx = bisect_right(bar_dates.get(ticker, []), ev_date)
        if idx >= len(bars):
            for h in horizons:
                per_h[h]["censored"] += 1
            continue
        peer_returns: dict[int, list[float]] = {h: [] for h in horizons}
        for peer in peers.get(subject, set()):
            pticker = tickers.get(peer)
            pbars = prices.get(pticker) if pticker else None
            if not pbars:
                continue
            pidx = bisect_right(bar_dates.get(pticker, []), ev_date)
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
                continue
            abnormal = raw - statistics.median(peer_returns[h])
            per_h[h]["raw"].append(raw)
            per_h[h]["abnormal"].append(abnormal)
            per_h[h]["entity_abnormal"].append((subject, abnormal))
    return per_h


def _row_from_outcomes(d: dict[str, Any], horizon: int) -> dict[str, Any]:
    raw = d["raw"]
    abnormal = d["abnormal"]
    n = len(abnormal)
    pos = sum(1 for x in abnormal if x > 0)
    sig = es._significance(abnormal, pos, n)
    return {
        "horizon_weeks": horizon,
        "n": n,
        "censored": d["censored"],
        "no_price_data": d["no_price"],
        "median_raw": round(statistics.median(raw), 4) if raw else None,
        "pct_raw_positive": round(sum(1 for x in raw if x > 0) / n * 100, 1) if n else None,
        "median_abnormal": round(statistics.median(abnormal), 4) if abnormal else None,
        "pct_abnormal_positive": round(pos / n * 100, 1) if n else None,
        **sig,
    }


def entity_cluster_stats(
    pairs: list[tuple[str, float]],
    *,
    seed: int = SEED,
    n_boot: int = BOOTSTRAP_RESAMPLES,
    n_perm: int = PERMUTATION_RESAMPLES,
) -> dict[str, Any]:
    """Entity-block bootstrap 90% CI and entity sign-flip permutation p."""
    if not pairs:
        return {
            "median": None,
            "ci90": None,
            "p_perm": None,
            "n": 0,
            "n_entities": 0,
        }
    import numpy as np

    entities = sorted({e for e, _ in pairs})
    ent_idx = {e: i for i, e in enumerate(entities)}
    vals = np.asarray([v for _, v in pairs], dtype=float)
    idx = np.asarray([ent_idx[e] for e, _ in pairs], dtype=np.int64)
    n_entities = len(entities)
    obs = float(np.median(vals))

    rng = np.random.default_rng(seed)
    boot = np.empty(n_boot)
    for i in range(n_boot):
        chosen = rng.integers(0, n_entities, size=n_entities)
        counts = np.bincount(chosen, minlength=n_entities)
        reps = counts[idx]
        boot[i] = np.median(np.repeat(vals, reps))
    lo, hi = np.quantile(boot, [0.05, 0.95])

    rngp = np.random.default_rng(seed)
    perm = np.empty(n_perm)
    for i in range(n_perm):
        signs = rngp.integers(0, 2, size=n_entities).astype(float) * 2.0 - 1.0
        perm[i] = np.median(vals * signs[idx])
    exceed = int(np.count_nonzero(np.abs(perm) >= abs(obs)))
    p = (1 + exceed) / (n_perm + 1)
    return {
        "median": round(obs, 6),
        "ci90": (round(float(lo), 6), round(float(hi), 6)),
        "p_perm": round(p, 6),
        "n": len(vals),
        "n_entities": n_entities,
    }


def _evaluate_event_set(
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    horizons: tuple[int, ...],
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    outcomes = collect_outcomes(events, tickers, prices, peers, horizons=horizons)
    rows: list[dict[str, Any]] = []
    for h in horizons:
        d = outcomes[h]
        row = _row_from_outcomes(d, h)
        cluster = entity_cluster_stats(d["entity_abnormal"])
        row.update(
            {
                "n_entities": cluster["n_entities"],
                "cluster_ci90": cluster["ci90"],
                "p_entity": cluster["p_perm"],
            }
        )
        rows.append(row)
    return rows, outcomes


def evaluate_q1(
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    horizons: tuple[int, ...] = HORIZONS_DEFAULT,
) -> dict[str, Any]:
    """Run full-row and deduplicated event sets and Q1 pass decision."""
    dedup, meta = dedupe_events(events)
    full_rows, _ = _evaluate_event_set(events, tickers, prices, peers, horizons)
    dedup_rows, dedup_outcomes = _evaluate_event_set(dedup, tickers, prices, peers, horizons)
    primary = next((r for r in dedup_rows if r["horizon_weeks"] == PRIMARY_HORIZON), None)
    ci = primary["cluster_ci90"] if primary else None
    support = bool(
        primary
        and primary["median_abnormal"] is not None
        and primary["median_abnormal"] > 0
        and ci is not None
        and ci[0] > 0
        and primary["p_entity"] is not None
        and primary["p_entity"] < 0.05
    )
    return {
        "full": full_rows,
        "dedup": dedup_rows,
        "dedup_events": dedup,
        "dedup_outcomes": dedup_outcomes,
        "meta": meta,
        "primary": primary,
        "pass": support,
    }


def evaluate_placebos(
    dedup_events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
) -> list[dict[str, Any]]:
    """Pre-event placebo windows at -4w/h4 and -13w/h13 on Q1 events."""
    rows: list[dict[str, Any]] = []
    for weeks, horizon in ((4, 4), (13, 13)):
        outcomes = collect_outcomes(
            dedup_events,
            tickers,
            prices,
            peers,
            horizons=(horizon,),
            date_shift_weeks=-weeks,
        )
        d = outcomes[horizon]
        row = _row_from_outcomes(d, horizon)
        cluster = entity_cluster_stats(d["entity_abnormal"])
        ci = cluster["ci90"]
        row.update(
            {
                "window_weeks": weeks,
                "date_shift_weeks": -weeks,
                "n_entities": cluster["n_entities"],
                "cluster_ci90": ci,
                "p_entity": cluster["p_perm"],
                "same_sign_significant": bool(
                    row["median_abnormal"] is not None
                    and row["median_abnormal"] > 0
                    and ci is not None
                    and ci[0] > 0
                ),
            }
        )
        rows.append(row)
    return rows


def loeo_diagnostics(pairs: list[tuple[str, float]]) -> dict[str, Any]:
    """Leave-one-entity-out medians and sign-flip count."""
    if not pairs:
        return {
            "overall_median": None,
            "n_entities": 0,
            "flips": [],
            "min_excluding_median": None,
            "max_excluding_median": None,
            "pass": False,
        }
    overall = statistics.median(v for _, v in pairs)
    entities = sorted({e for e, _ in pairs})
    flips: list[dict[str, Any]] = []
    excluding: list[float] = []
    for entity in entities:
        rest = [v for e, v in pairs if e != entity]
        med = statistics.median(rest) if rest else None
        if med is not None:
            excluding.append(med)
        if overall > 0:
            flip = med is None or med <= 0
        elif overall < 0:
            flip = med is None or med >= 0
        else:
            flip = True
        if flip:
            flips.append(
                {"entity": entity, "excluding_median": round(med, 4) if med is not None else None}
            )
    return {
        "overall_median": round(overall, 4),
        "n_entities": len(entities),
        "flips": flips,
        "min_excluding_median": round(min(excluding), 4) if excluding else None,
        "max_excluding_median": round(max(excluding), 4) if excluding else None,
        "pass": bool(overall > 0 and not flips),
    }


def top_contributors(pairs: list[tuple[str, float]], *, top: int = 5) -> dict[str, Any]:
    """Top entities by event count and net abnormal sum + max share."""
    if not pairs:
        return {"by_count": [], "by_sum": [], "max_entity_share": None}
    by_entity: dict[str, list[float]] = defaultdict(list)
    for entity, value in pairs:
        by_entity[entity].append(value)
    n = len(pairs)
    stats: list[dict[str, Any]] = [
        {
            "entity": entity,
            "count": len(vals),
            "share": round(len(vals) / n, 4),
            "median_abnormal": round(statistics.median(vals), 4),
            "sum_abnormal": round(sum(vals), 4),
        }
        for entity, vals in by_entity.items()
    ]
    by_count = sorted(stats, key=lambda s: (-s["count"], s["entity"]))[:top]
    by_sum = sorted(stats, key=lambda s: (-s["sum_abnormal"], s["entity"]))[:top]
    return {
        "by_count": by_count,
        "by_sum": by_sum,
        "max_entity_share": max(s["share"] for s in stats),
    }


def coverage_audit(events: list[dict[str, Any]], con, sources=None) -> list[dict[str, Any]]:  # noqa: C901  # multi-store typed-entity coverage audit
    """Explain typed `catch_all`/`sector_commentary` zero-ticker rows."""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for ev in events:
        kind = ev.get("quote_kind")
        if kind not in TYPED_KINDS:
            continue
        key = (kind, ev["subject"])
        rec = grouped.setdefault(key, {"quote_rows": 0, "clusters": set()})
        rec["quote_rows"] += 1
        rec["clusters"].add(_as_date(ev["date"]))
    names = sorted({entity for _kind, entity in grouped})
    ent_meta: dict[str, dict[str, Any]] = {}
    identifiers: dict[str, list[tuple[str, str]]] = defaultdict(list)
    resolution: dict[str, str] = {}
    if names:
        ph = ",".join("?" for _ in names)
        try:
            for r in con.execute(
                f"SELECT name, entity_type, ticker, cin, normalized_name FROM entities "  # noqa: S608  # ?-bound IN builder
                f"WHERE name IN ({ph})",
                names,
            ).fetchall():
                ent_meta[r["name"]] = {
                    "entity_type": r["entity_type"],
                    "ticker": r["ticker"],
                    "cin": r["cin"],
                    "normalized_name": r["normalized_name"],
                }
        except Exception:  # noqa: BLE001, S110  # audit degrades, never crashes
            pass
        try:
            for r in con.execute(
                f"SELECT entity_name, identifier_type, identifier_value FROM entity_identifiers "  # noqa: S608  # ?-bound IN builder
                f"WHERE entity_name IN ({ph})",
                names,
            ).fetchall():
                identifiers[r["entity_name"]].append(
                    (str(r["identifier_type"]), str(r["identifier_value"]))
                )
        except Exception:  # noqa: BLE001, S110  # audit degrades, never crashes
            pass
        try:
            for r in con.execute(
                f"SELECT entity_name, status FROM entity_resolution_status "  # noqa: S608  # ?-bound IN builder
                f"WHERE entity_name IN ({ph})",
                names,
            ).fetchall():
                resolution[r["entity_name"]] = str(r["status"])
        except Exception:  # noqa: BLE001, S110  # audit degrades, never crashes
            pass

    listing_isin: dict[str, list[str]] = defaultdict(list)
    listing_name: dict[str, list[str]] = defaultdict(list)
    if sources is not None and names:
        try:
            if sources.has("sources", "exchange_listings"):
                isins = sorted(
                    {
                        value
                        for rows in identifiers.values()
                        for itype, value in rows
                        if itype.lower() == "isin"
                    }
                )
                if isins:
                    ph = ",".join("?" for _ in isins)
                    for r in sources.fetch(
                        "sources",
                        "exchange_listings",
                        f"SELECT isin, exchange, symbol FROM {{t}} WHERE isin IN ({ph})",  # noqa: S608  # ?-bound IN builder
                        isins,
                    ):
                        listing_isin[str(r[0])].append(f"{r[1]}:{r[2]}")
                norm_names = sorted({name.strip().upper() for name in names})
                ph = ",".join("?" for _ in norm_names)
                for r in sources.fetch(
                    "sources",
                    "exchange_listings",
                    f"SELECT name, exchange, symbol FROM {{t}} WHERE UPPER(TRIM(name)) IN ({ph})",  # noqa: S608  # ?-bound IN builder
                    norm_names,
                ):
                    listing_name[str(r[0]).strip().upper()].append(f"{r[1]}:{r[2]}")
        except Exception:  # noqa: BLE001, S110  # audit degrades, never crashes
            pass

    rows: list[dict[str, Any]] = []
    for (kind, entity), rec in sorted(grouped.items()):
        meta = ent_meta.get(entity, {})
        id_rows = identifiers.get(entity, [])
        isin_matches = sorted(
            {
                m
                for itype, value in id_rows
                if itype.lower() == "isin"
                for m in listing_isin.get(value, [])
            }
        )
        name_matches = sorted(set(listing_name.get(entity.strip().upper(), [])))
        rows.append(
            {
                "kind": kind,
                "entity": entity,
                "quote_rows": rec["quote_rows"],
                "clusters": len(rec["clusters"]),
                "entity_type": meta.get("entity_type"),
                "ticker": meta.get("ticker"),
                "cin": meta.get("cin"),
                "normalized_name": meta.get("normalized_name"),
                "identifier_count": len(id_rows),
                "resolution_status": resolution.get(entity),
                "isin_listing_matches": len(isin_matches),
                "name_listing_matches": len(name_matches),
            }
        )
    return rows


def evaluate_q2(
    q1: dict[str, Any],
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    con,
    sources=None,
) -> dict[str, Any]:
    """Run pre-event placebos, LOEO/top diagnostics, coverage audit."""
    dedup_events = q1["dedup_events"]
    placebos = evaluate_placebos(dedup_events, tickers, prices, peers)
    pairs = q1["dedup_outcomes"][PRIMARY_HORIZON]["entity_abnormal"]
    loeo = loeo_diagnostics(pairs)
    top = top_contributors(pairs)
    coverage = coverage_audit(events, con, sources)
    placebo_pass = not any(p["same_sign_significant"] for p in placebos)
    return {
        "placebos": placebos,
        "loeo": loeo,
        "top": top,
        "coverage": coverage,
        "placebo_pass": placebo_pass,
        "loeo_pass": bool(loeo["pass"]),
        "pass": bool(placebo_pass and loeo["pass"]),
    }


def run_followup(
    prices_path: Path = OUT_PATH,
    horizons: tuple[int, ...] = HORIZONS_DEFAULT,
    con=None,
    sources=None,
) -> dict[str, Any]:
    """Read-only Q1/Q2 follow-up; Q3 eligibility is reported, not run."""
    own_con = con is None
    if own_con:
        con = connect(read_only=True)
    own_sources = False
    try:
        events, counts = load_quote_events(con)
        tickers = es.entity_tickers(con)
        peers = es.sector_peers(con)
        prices = es.load_prices(prices_path)
        q1 = evaluate_q1(events, tickers, prices, peers, horizons)
        if sources is None:
            from helpers.research.company_query import Sources

            sources = Sources()
            own_sources = True
        q2 = evaluate_q2(q1, events, tickers, prices, peers, con, sources)
    finally:
        if own_sources and sources is not None:
            sources.close()
        if own_con:
            con.close()
    return {
        "counts": counts,
        "meta": q1["meta"],
        "q1": q1,
        "q2": q2,
        "q1_pass": bool(q1["pass"]),
        "q2_pass": bool(q2["pass"]),
        "q3_eligible": bool(q1["pass"] and q2["pass"]),
    }


def format_followup_report(result: dict[str, Any]) -> str:
    """Markdown follow-up Q1/Q2 report (caveat on every header)."""
    c = result["counts"]
    meta = result["meta"]
    q1 = result["q1"]
    q2 = result["q2"]
    lines = [
        f"> **Caveat:** {SURVIVORSHIP_CAVEAT}",
        "",
        f"- Dated quote rows: {c['dated']}; undated excluded (never "
        f"imputed): {c['undated']} of {c['total']} total quote rows.",
        f"- Dedup collapse: {meta['input_rows']} dated rows -> "
        f"{meta['clusters']} distinct `(entity, valid_from)` clusters; "
        f"{meta['duplicate_rows']} duplicate rows; max "
        f"{meta['max_rows_per_cluster']} rows/pair, mean "
        f"{meta['mean_rows_per_cluster']:.3f}.",
        "- Formula: entry = first weekly bar STRICTLY after the (shifted) "
        "event date; forward return `close[entry+h]/close[entry]-1`; "
        "sector-abnormal = raw minus median canonical-sector peer return. "
        "All source_tier=derive (no cross-tier comparison).",
        "",
        "## Q1 — full-row vs deduplicated (horizons 4/13/26w)",
        "",
        "| set | h | N | censored | no_px | med_raw | med_abn | row CI90 | row p | entities | entity CI90 | entity p |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, rows in (("full-row", q1["full"]), ("dedup entity/date", q1["dedup"])):
        for r in rows:
            lines.append(
                f"| {label} | {r['horizon_weeks']} | {r['n']} | {r['censored']} | "
                f"{r['no_price_data']} | {_fmt(r['median_raw'])} | "
                f"{_fmt(r['median_abnormal'])} | {_fmt(r['ci90'])} | "
                f"{_fmt(r['p_wilcoxon'], '.4f')} | {r['n_entities']} | "
                f"{_fmt(r['cluster_ci90'])} | {_fmt(r['p_entity'], '.4f')} |"
            )
    p13 = q1["primary"]
    lines.extend(
        [
            "",
            f"**Q1 decision:** {'PASS' if result['q1_pass'] else 'FAIL'} — "
            f"dedup 13w median_abn={_fmt(p13['median_abnormal'] if p13 else None)}, "
            f"entity CI90={_fmt(p13['cluster_ci90'] if p13 else None)}, "
            f"entity p={_fmt(p13['p_entity'] if p13 else None, '.4f')}; "
            "pass requires median > 0, CI lower > 0, p < 0.05.",
            "",
            "## Q2 — pre-event placebo windows (dedup events)",
            "",
            "| shift | h | N | censored | no_px | med_raw | med_abn | row CI90 | entity CI90 | entity p | same-sign sig? |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    for r in q2["placebos"]:
        lines.append(
            f"| valid_from-{r['window_weeks']}w | {r['horizon_weeks']} | {r['n']} | "
            f"{r['censored']} | {r['no_price_data']} | {_fmt(r['median_raw'])} | "
            f"{_fmt(r['median_abnormal'])} | {_fmt(r['ci90'])} | "
            f"{_fmt(r['cluster_ci90'])} | {_fmt(r['p_entity'], '.4f')} | "
            f"{'YES' if r['same_sign_significant'] else 'no'} |"
        )
    lo = q2["loeo"]
    lines.extend(
        [
            "",
            "### Leave-one-entity-out (Q1 dedup 13w abnormal)",
            "",
            f"- overall median={_fmt(lo['overall_median'])}, entities={lo['n_entities']}, "
            f"excluding-median range=[{_fmt(lo['min_excluding_median'])}, "
            f"{_fmt(lo['max_excluding_median'])}], sign-flips={len(lo['flips'])}; "
            f"{'PASS' if q2['loeo_pass'] else 'FAIL'}.",
        ]
    )
    if lo["flips"]:
        sample = ", ".join(
            f"{f['entity']} ({_fmt(f['excluding_median'])})" for f in lo["flips"][:8]
        )
        lines.append(f"- flips (first 8): {sample}")
    top = q2["top"]
    lines.extend(
        [
            "",
            "### Top-contributor concentration (Q1 dedup 13w)",
            "",
            f"- max single-entity event share: {_fmt(top['max_entity_share'], '.4f')}",
            "- top by count: "
            + "; ".join(
                f"{s['entity']} n={s['count']} ({s['share']:.2%}) med={_fmt(s['median_abnormal'])}"
                for s in top["by_count"]
            ),
            "- top by net abnormal sum: "
            + "; ".join(
                f"{s['entity']} sum={_fmt(s['sum_abnormal'])} n={s['count']}" for s in top["by_sum"]
            ),
            "",
            "### Typed quote-kind coverage audit (no new ingestion)",
            "",
            "| kind | entity | rows | clusters | entity_type | ticker | cin | identifiers | resolution | isin listings | name listings |",
            "|---|---|---:|---:|---|---|---|---:|---|---:|---:|",
        ]
    )
    for r in q2["coverage"]:
        lines.append(
            f"| {r['kind']} | {r['entity']} | {r['quote_rows']} | {r['clusters']} | "
            f"{r['entity_type'] or '—'} | {r['ticker'] or '—'} | {r['cin'] or '—'} | "
            f"{r['identifier_count']} | {r['resolution_status'] or '—'} | "
            f"{r['isin_listing_matches']} | {r['name_listing_matches']} |"
        )
    lines.extend(
        [
            "",
            f"**Q2 decision:** {'PASS' if result['q2_pass'] else 'FAIL'} — "
            f"placebo_pass={q2['placebo_pass']}, loeo_pass={q2['loeo_pass']}.",
            "",
            f"**Q3 eligibility:** {'ELIGIBLE — freeze manifest / maturity guard next' if result['q3_eligible'] else 'STOP — NO-GO before Q3 (Q1 or Q2 failed)'}.",
        ]
    )
    return "\n".join(lines)


MANIFEST_SCHEMA = "quote_dated_followup_manifest.v1"


def _ids_dates_hash(rows: list[tuple[Any, Any, Any]]) -> tuple[str, int, int]:
    """Deterministic SHA256 over sorted ``[id, entity, ISO(valid_from)]``."""
    normalized = [
        [
            int(qid),
            str(entity),
            (d.isoformat() if (d := _as_date(vf)) is not None else None),
        ]
        for qid, entity, vf in sorted(rows, key=lambda r: int(r[0]))
    ]
    digest = hashlib.sha256(
        json.dumps(normalized, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    max_id = max((int(row[0]) for row in rows), default=0)
    return digest, len(normalized), max_id


def build_confirm_manifest(con) -> dict[str, Any]:
    """Freeze the deterministic Q3 manifest from the quote store (no outcomes)."""
    rows = con.execute("SELECT id, entity, valid_from FROM quotes ORDER BY id").fetchall()
    digest, count, max_id = _ids_dates_hash(rows)
    return {
        "schema": MANIFEST_SCHEMA,
        "proposal": "quote_dated_followup_2026_12_26",
        "frozen_on": "2026-12-27",
        "cutoff_utc": CONFIRM_CUTOFF.isoformat(),
        "selection_rule": {
            "table": "quotes",
            "valid_from_after_date": "2026-12-26",
            "id_gt": max_id,
            "dedup": "distinct (entity, valid_from); metadata from first id; retain quote_count",
            "undated": "excluded",
        },
        "baseline_quote_snapshot": {
            "rows": count,
            "max_quote_id": max_id,
            "ids_dates_sha256": digest,
            "hash_payload": (
                "sha256(json([[id, entity, ISO(valid_from|null)], ...] "
                "sorted by id) compact separators)"
            ),
        },
        "returns": {
            "weekly_price_source": "memory/data/price_history_weekly.parquet",
            "entry_rule": "first weekly bar with date strictly greater than valid_from",
            "return_formula": "close[entry_idx + h] / close[entry_idx] - 1",
            "primary_horizon_weeks": PRIMARY_HORIZON,
            "sector_abnormal": (
                "subject raw return minus median raw return of canonical "
                "sector peers over the same strict entry/horizon"
            ),
        },
        "thresholds": {
            "min_primary_n": MIN_PRIMARY_N,
            "median_abnormal_gt": 0.0,
            "entity_cluster_ci90_lower_gt": 0.0,
            "entity_sign_flip_p_lt": 0.05,
            "seed": SEED,
            "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
            "permutation_resamples": PERMUTATION_RESAMPLES,
        },
    }


def _manifest_json_bytes(manifest: dict[str, Any]) -> bytes:
    return (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")


def write_confirm_manifest(con, path: Path = CONFIRM_MANIFEST) -> tuple[dict[str, Any], str]:
    """Write manifest once (deterministic JSON); never overwrite an existing one."""
    path = Path(path)
    if path.exists():
        manifest = json.loads(path.read_text(encoding="utf-8"))
    else:
        manifest = build_confirm_manifest(con)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_manifest_json_bytes(manifest))
    digest = hashlib.sha256(_manifest_json_bytes(manifest)).hexdigest()
    return manifest, digest


def verify_manifest_baseline(con, manifest: dict[str, Any]) -> bool:
    """Re-hash frozen baseline quote rows (id <= max) — fail closed if altered."""
    base = manifest["baseline_quote_snapshot"]
    max_id = int(base["max_quote_id"])
    rows = con.execute(
        "SELECT id, entity, valid_from FROM quotes WHERE id <= ? ORDER BY id",
        [max_id],
    ).fetchall()
    digest, count, seen_max = _ids_dates_hash(rows)
    return count == base["rows"] and seen_max == max_id and digest == base["ids_dates_sha256"]


def oos_cohort(
    events: list[dict[str, Any]], manifest: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply frozen selection rule: id > frozen max and valid_from after cutoff date."""
    rule = manifest["selection_rule"]
    max_id = int(rule["id_gt"])
    cutoff_date = date.fromisoformat(rule["valid_from_after_date"])
    selected: list[dict[str, Any]] = []
    for ev in events:
        qid = ev.get("id")
        ev_date = _as_date(ev.get("date"))
        if qid is None or int(qid) <= max_id:
            continue
        if ev_date is None or ev_date <= cutoff_date:
            continue
        selected.append(ev)
    dedup, meta = dedupe_events(selected)
    meta = {"cohort_rows": len(selected), **meta}
    return dedup, meta


def count_matured_events(
    events: list[dict[str, Any]],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    *,
    horizon: int = PRIMARY_HORIZON,
) -> int:
    """Count subjects with a 13w subject bar and at least one peer bar (no returns)."""
    bar_dates: dict[str, list[date]] = {}
    for sym, bars in prices.items():
        bar_dates[sym] = [d for b in bars if (d := _as_date(b[0])) is not None]
    matured = 0
    for ev in events:
        subject = ev["subject"]
        ev_date = _as_date(ev.get("date"))
        ticker = tickers.get(subject)
        bars = prices.get(ticker) if ticker else None
        if not bars or ev_date is None:
            continue
        idx = bisect_right(bar_dates.get(ticker, []), ev_date)
        if idx + horizon >= len(bars):
            continue
        peers_ok = False
        for peer in peers.get(subject, set()):
            pticker = tickers.get(peer)
            pbars = prices.get(pticker) if pticker else None
            if not pbars:
                continue
            pidx = bisect_right(bar_dates.get(pticker, []), ev_date)
            if pidx + horizon < len(pbars):
                peers_ok = True
                break
        if peers_ok:
            matured += 1
    return matured


def confirm_status(
    con,
    manifest: dict[str, Any],
    tickers: dict[str, str],
    prices: dict[str, list[tuple[Any, float, float]]],
    peers: dict[str, set[str]],
    *,
    require_matured: int = MIN_PRIMARY_N,
) -> dict[str, Any]:
    """Maturity-only guard: no forward-return values are computed or shown."""
    baseline_ok = verify_manifest_baseline(con, manifest)
    events, counts = load_quote_events(con)
    cohort, meta = oos_cohort(events, manifest)
    matured = count_matured_events(cohort, tickers, prices, peers)
    if not baseline_ok:
        exit_code = 4
    elif matured < require_matured:
        exit_code = 3
    else:
        exit_code = 0
    return {
        "baseline_ok": baseline_ok,
        "counts": counts,
        "cohort_meta": meta,
        "matured": matured,
        "require_matured": require_matured,
        "exit_code": exit_code,
    }


def format_confirm_status(
    status: dict[str, Any], manifest: dict[str, Any], manifest_digest: str
) -> str:
    """Markdown scaffold status; never prints any return or outcome value."""
    base = manifest["baseline_quote_snapshot"]
    rule = manifest["selection_rule"]
    lines = [
        f"> **Caveat:** {SURVIVORSHIP_CAVEAT}",
        "",
        f"- Manifest: `{CONFIRM_MANIFEST}` sha256={manifest_digest}",
        f"- Frozen cutoff: {manifest['cutoff_utc']}; baseline rows="
        f"{base['rows']}, max_quote_id={base['max_quote_id']}, "
        f"hash={'OK' if status['baseline_ok'] else 'MISMATCH'}",
        f"- OOS selection rule: id > {rule['id_gt']} AND valid_from > "
        f"{rule['valid_from_after_date']} (dedup entity/date)",
        f"- OOS cohort: rows={status['cohort_meta']['cohort_rows']}, "
        f"clusters={status['cohort_meta']['clusters']}, "
        f"matured_13w={status['matured']}, required={status['require_matured']}",
    ]
    if status["exit_code"] == 4:
        lines.append(
            "**Guard:** baseline quote hash MISMATCH — refusing (exit 4); no outcomes computed."
        )
    elif status["exit_code"] == 3:
        lines.append(
            "**Guard:** insufficient matured out-of-sample events — exit 3; "
            "no outcome evaluation performed (scaffold only)."
        )
    else:
        lines.append(
            "**Guard:** maturity threshold met — exit 0; outcome evaluation "
            "intentionally not implemented (Q3 deferred scaffold)."
        )
    return "\n".join(lines)


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "command",
        choices=["run", "followup", "manifest", "confirm"],
        help=(
            "run S5 event study, Q1/Q2 follow-up, freeze Q3 manifest, "
            "or check Q3 maturity guard (no outcome evaluation)"
        ),
    )
    parser.add_argument("--prices", type=Path, default=OUT_PATH)
    parser.add_argument("--manifest", type=Path, default=CONFIRM_MANIFEST)
    parser.add_argument("--horizons", default=",".join(str(h) for h in HORIZONS_DEFAULT))
    parser.add_argument("--require-n", type=int, default=None)
    parser.add_argument(
        "--require-matured",
        type=int,
        default=MIN_PRIMARY_N,
        help="exit 3 until this many matured 13w out-of-sample events exist",
    )
    args = parser.parse_args(argv)
    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    if args.command == "manifest":
        con = connect(read_only=True)
        try:
            manifest, digest = write_confirm_manifest(con, args.manifest)
        finally:
            con.close()
        print(f"manifest: {args.manifest}")
        print(f"manifest_sha256: {digest}")
        print(
            f"baseline_rows={manifest['baseline_quote_snapshot']['rows']} "
            f"max_quote_id={manifest['baseline_quote_snapshot']['max_quote_id']} "
            f"ids_dates_sha256={manifest['baseline_quote_snapshot']['ids_dates_sha256']}"
        )
        return 0
    if args.command == "confirm":
        con = connect(read_only=True)
        try:
            manifest, digest = write_confirm_manifest(con, args.manifest)
            tickers = es.entity_tickers(con)
            peers = es.sector_peers(con)
            prices = es.load_prices(args.prices)
            status = confirm_status(
                con,
                manifest,
                tickers,
                prices,
                peers,
                require_matured=args.require_matured,
            )
        finally:
            con.close()
        print(format_confirm_status(status, manifest, digest))
        return status["exit_code"]
    if args.command == "followup":
        followup = run_followup(prices_path=args.prices, horizons=horizons)
        print(format_followup_report(followup))
        return 0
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
