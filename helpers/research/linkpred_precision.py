#!/usr/bin/env python3
"""Link-prediction precision vs realized `acquired` edges (S4).

Scores the FROZEN candidate snapshot
(``bench_data/alpha_research/linkpred_snapshot.parquet``, pre-registered
in ``doc/local/evaluations/linkpred_precision_prereg.md``) against
``acquired`` edges realized AFTER each candidate generation's
``computed_at``. Circular pairs — deals already in the graph when the
candidates were computed — are excluded by construction and never
counted as hits.

Read-only; report-only. Re-run at each recompute-graph cycle's close
per the pre-registration's decision rule.

``--source hyper_link_prediction`` (polyadic_adoption S4) scores the
PERSISTED hyper candidate lists (``helpers/graph/hyper_predict.py
--apply``) against the same realized deals — a separate, UNREGISTERED
arm: never log it as the pre-registered test. The instrument and its
thresholds are frozen; this flag only selects which persisted list is
read. ``--require-events N`` turns a run with too few scoreable events
into a non-zero exit instead of an empty table that reads like a result.

Usage:
    python3 helpers/research/linkpred_precision.py score
    python3 helpers/research/linkpred_precision.py score \\
        --source hyper_link_prediction --require-events 1
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.core.duckdb_shared import memory_cap_config  # noqa: E402

SNAPSHOT = _REPO_ROOT / "bench_data" / "alpha_research" / "linkpred_snapshot.parquet"
PREREG = _REPO_ROOT / "doc" / "local" / "evaluations" / "linkpred_precision_prereg.md"
KS = (10, 25, 50)
SOURCES = ("link_prediction", "hyper_link_prediction")
HYPER_METRIC = "hyper_link_prediction"


def realized_deals(con) -> list[tuple[str, str, str]]:
    """(acquirer, target, deal_date) — every dated acquired edge."""
    return [
        (r["source"], r["target"], r["valid_from"])
        for r in con.execute(
            "SELECT source, target, valid_from FROM graph_edges "
            "WHERE edge_type = 'acquired' AND valid_from IS NOT NULL ORDER BY valid_from"
        ).fetchall()
    ]


def _stats_lines(scored: int, hits: dict[int, int], base_rate: float) -> list[str]:
    """Significance layer (algorithms_adoption_sweep S2): exact binomial
    P(X ≥ hits) per horizon against the candidate base rate, plus BH FDR
    across the three horizon p-values. Underpowered at small N by design
    (the pre-reg's ≥10-deal floor stands) — the numbers are recorded,
    never interpreted below that floor."""
    from scipy import stats as st

    lines: list[str] = []
    pvals: list[float] = []
    for k in KS:
        p = float(st.binomtest(hits[k], scored, p=base_rate, alternative="greater").pvalue)
        pvals.append(p)
        lines.append(f"  p (binomial ≥ base {base_rate:.4f}) @{k}: {p:.4f}")
    fdr = st.false_discovery_control(pvals, method="bh")
    lines.append(
        f"  BH-adjusted (over @{KS[0]}/@{KS[1]}/@{KS[2]}): " + " ".join(f"{p:.4f}" for p in fdr)
    )
    return lines


def _as_date(value) -> date | None:
    """Coerce a date/datetime/ISO string to a ``date`` (None when absent)."""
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


def _scored_deals(
    deals: list[tuple[str, str, str]],
    cand: dict[str, tuple[str, list[str]]],
) -> tuple[int, dict[int, int], int, int]:
    """Score realized deals against the acquirer's frozen candidate lists.

    Circular deals (deal date <= generation date — in-graph, not a
    prediction) and acquirers with no candidate row are counted as
    exclusions, not scored; the prereg's exclusion ledger.
    """
    scored = 0
    hits = {k: 0 for k in KS}
    skipped_circular = 0
    skipped_no_row = 0
    for acq, tgt, deal_date in deals:
        # the acquirer's candidate list is the predictive surface
        row = cand.get(acq)
        if row is None:
            skipped_no_row += 1
            continue
        gen_date, names = row
        # Normalize both sides to a date: the parquet carries computed_at
        # as a TIMESTAMP (datetime) while graph_edges.valid_from arrives as
        # a date/str depending on the engine (doc/local sweep 2026-12-03:
        # date <= str raised TypeError).
        gen_date = _as_date(gen_date)
        deal_d = _as_date(deal_date)
        if gen_date is None or deal_d is None:
            skipped_no_row += 1
            continue
        if deal_d <= gen_date:
            skipped_circular += 1
            continue
        scored += 1
        for k in KS:
            if tgt in names[:k]:
                hits[k] += 1
    return scored, hits, skipped_circular, skipped_no_row


def _hyper_candidates(con) -> dict[str, tuple[str, list[str]]]:
    """Persisted ``hyper_link_prediction`` candidate lists, keyed by node.

    Same ``{node: (generation date, [names])}`` shape as the frozen
    snapshot arm, so ``_scored_deals`` runs unchanged: ``computed_at`` is
    the generation date the circularity exclusion compares deal dates
    against, and the stored candidate order (score desc — the producer's
    ``hyper_predict._apply``) is the ranked list. Malformed rows are
    skipped, never guessed. The producer's PERSISTED list is what is
    scored; the scorer recomputes nothing (polyadic_adoption S4).
    """
    cand: dict[str, tuple[str, list[str]]] = {}
    for r in con.execute(
        "SELECT entity_name, computed_at, value FROM graph_analytics "
        "WHERE metric = ? ORDER BY computed_at DESC",
        (HYPER_METRIC,),
    ).fetchall():
        try:
            parsed = json.loads(r[2])
        except TypeError, ValueError:
            continue
        cands = parsed.get("candidates") if isinstance(parsed, dict) else None
        if not isinstance(cands, list):
            continue
        names = [c["name"] for c in cands if isinstance(c, dict) and isinstance(c.get("name"), str)]
        cand.setdefault(r[0], (r[1], names))
    return cand


def score(source: str = "link_prediction", *, require_events: int | None = None) -> int:
    import duckdb

    con = connect(read_only=True)
    duck = duckdb.connect(**memory_cap_config())
    try:
        cand: dict[str, tuple[str, list[str]]] = {}
        if source == HYPER_METRIC:
            cand = _hyper_candidates(con)
            print(f"candidate source: {HYPER_METRIC} (separate, unregistered arm)")
        else:
            duck.execute(
                f"CREATE VIEW snap AS SELECT * FROM read_parquet('{SNAPSHOT}')"  # noqa: S608  constant path
            )
            for r in duck.execute(
                "SELECT entity_name, computed_at, candidates FROM snap ORDER BY computed_at DESC"
            ).fetchall():
                # keep the NEWEST generation per entity (later generations
                # supersede; the pre-registration keys on row computed_at)
                cand.setdefault(r[0], (r[1], [c["name"] for c in json.loads(r[2])]))
        deals = realized_deals(con)
        universe = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        base_rate = (
            sum(len(names) for _g, names in cand.values()) / (len(cand) * universe)
            if cand and universe
            else 0.0
        )
        scored, hits, skipped_circular, skipped_no_row = _scored_deals(deals, cand)
        print(f"realized deals since snapshot generations: {scored}")
        print(f"  excluded as circular (deal <= generation date): {skipped_circular}")
        print(f"  excluded (no candidate row for acquirer): {skipped_no_row}")
        print(f"  candidate base rate (mean list / universe {universe}): {base_rate:.4f}")
        if require_events is not None and scored < require_events:
            # The guard replaces the precision table: an under-powered run
            # says so and exits non-zero instead of printing 0/0 = — three
            # times (polyadic_adoption S4).
            print(
                f"\n--require-events {require_events}: only {scored} scoreable event(s) — "
                "no precision table; exiting non-zero (3)."
            )
            return 3
        for k in KS:
            pct = f"{hits[k] / scored * 100:.1f}%" if scored else "—"
            print(f"  precision@{k}: {hits[k]}/{scored} = {pct}")
        if scored and base_rate > 0:
            for line in _stats_lines(scored, hits, base_rate):
                print(line)
        if scored == 0:
            if source == HYPER_METRIC:
                print(
                    "\nNothing measurable yet for the hyper arm — it is NOT the "
                    "pre-registered hypothesis; log it as a separate arm, never as "
                    "the pre-registered test."
                )
            else:
                print(
                    "\nNothing measurable yet — the pre-registration's outcome log "
                    f"({PREREG.relative_to(_REPO_ROOT)}) records this run; re-run "
                    "at each recompute-graph cycle's close."
                )
        return 0
    finally:
        duck.close()
        con.close()


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("command", choices=["score"], help="score the frozen snapshot vs realized deals")
    p.add_argument(
        "--source",
        choices=SOURCES,
        default="link_prediction",
        help=(
            "candidate lists to score: the frozen snapshot (pre-registered) or "
            "the persisted hyper_link_prediction rows (separate, unregistered arm)"
        ),
    )
    p.add_argument(
        "--require-events",
        type=int,
        metavar="N",
        default=None,
        help=(
            "exit non-zero (3) instead of printing a precision table when "
            "fewer than N events are scoreable"
        ),
    )
    args = p.parse_args(argv)
    if args.source == "link_prediction" and not SNAPSHOT.exists():
        print(f"no snapshot at {SNAPSHOT} — freeze one first", file=sys.stderr)
        return 1
    return score(args.source, require_events=args.require_events)


if __name__ == "__main__":
    raise SystemExit(_cli())
