#!/usr/bin/env python3
"""S6 — report-only IDF / BM25 hyper-peer reranking probe.

Pre-registered in ``doc/local/evaluations/hyper_peer_rerank_prereg.md``.
Reads the prediction-grade hypergraph incidence from the research store,
freezes per-node top-50 candidate lists for four hyper scoring methods,
and scores them plus the frozen ``link_prediction`` baseline against
realized ``acquired`` edges after a common generation cutoff. Never
writes served metrics or mutates the store.

Usage::

    python3 helpers/research/hyper_peer_probe.py build
    python3 helpers/research/hyper_peer_probe.py score
    python3 helpers/research/hyper_peer_probe.py score --require-events 10
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import UTC, date, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.graph.hyper_predict import PREDICTION_FAMILIES  # noqa: E402
from helpers.research import linkpred_precision as lp  # noqa: E402

PROBE_SNAPSHOT = _REPO_ROOT / "bench_data" / "alpha_research" / "hyper_peer_probe_snapshot.parquet"
BASELINE_SNAPSHOT = lp.SNAPSHOT
PREREG = _REPO_ROOT / "doc" / "local" / "evaluations" / "hyper_peer_rerank_prereg.md"
KS = lp.KS
METHODS = ("hyper_raw_shared", "hyper_jaccard", "hyper_idf", "hyper_bm25")
TOP_K = 50
BM25_K1 = 1.2
BM25_B = 0.75
MIN_EVENTS = 10


def _as_datetime(value: Any) -> datetime | None:
    """Best-effort UTC datetime used only for the common probe cutoff."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.fromisoformat(text[:10])
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _stamp_key(value: Any) -> datetime:
    """Orderable key for a snapshot ``computed_at``; unparseable stamps
    sort before every real date instead of raising on None comparison."""
    return _as_datetime(value) or datetime.min.replace(tzinfo=UTC)


def load_incidence(con) -> dict[int, set[str]]:
    """Prediction-grade hyperedges -> set of member entity names."""
    placeholders = ",".join("?" for _ in PREDICTION_FAMILIES)
    rows = con.execute(
        "SELECT he.id, hi.entity_name FROM hyper_edges he "  # noqa: S608  # ?-bound IN builder
        "JOIN hyper_incidences hi ON hi.edge_id = he.id "
        f"WHERE he.edge_type IN ({placeholders})",
        list(PREDICTION_FAMILIES),
    ).fetchall()
    edges: dict[int, set[str]] = defaultdict(set)
    for eid, name in rows:
        if name:
            edges[eid].add(name)
    return dict(edges)


def score_hypergraph(
    edges: dict[int, set[str]],
    *,
    top_k: int = TOP_K,
    k1: float = BM25_K1,
    bm25_b: float = BM25_B,
) -> dict[str, dict[str, list[tuple[str, float]]]]:
    """Compute ranked hyper-peer candidate lists for all four methods.

    Formulas are frozen in ``hyper_peer_rerank_prereg.md``: raw shared
    count, Jaccard, hyperedge-size IDF (`Σ 1 / ln(1 + |e|)`), and
    directed BM25 (query=node, document=candidate, binary incidence tf,
    document length = number of incident hyperedges).
    """
    node_edges: dict[str, set[int]] = defaultdict(set)
    pair_edges: dict[tuple[str, str], list[int]] = defaultdict(list)
    clean_edges: dict[int, set[str]] = {}
    for eid, members in edges.items():
        members = {m for m in members if m}
        if len(members) < 2:
            continue
        clean_edges[eid] = members
        for m in members:
            node_edges[m].add(eid)
        for a, b in combinations(sorted(members), 2):
            pair_edges[(a, b)].append(eid)

    out: dict[str, dict[str, list[tuple[str, float]]]] = {m: defaultdict(list) for m in METHODS}
    n_nodes = len(node_edges)
    if not n_nodes or not pair_edges:
        return {}

    avgdl = sum(len(es) for es in node_edges.values()) / n_nodes
    simple_idf = {eid: 1.0 / math.log(1.0 + len(ms)) for eid, ms in clean_edges.items()}
    bm25_idf = {
        eid: math.log(1.0 + (n_nodes - len(ms) + 0.5) / (len(ms) + 0.5))
        for eid, ms in clean_edges.items()
    }

    def _bm25_factor(doc_len: int) -> float:
        denom = 1.0 + k1 * (1.0 - bm25_b + bm25_b * (doc_len / avgdl))
        return (k1 + 1.0) / denom if denom else 0.0

    for (a, bnode), eids in pair_edges.items():
        shared = len(eids)
        union = len(node_edges[a]) + len(node_edges[bnode]) - shared
        jaccard = shared / union if union else 0.0
        idf = sum(simple_idf[e] for e in eids)
        bm25_base = sum(bm25_idf[e] for e in eids)
        raw_ab = float(shared)

        out["hyper_raw_shared"][a].append((bnode, raw_ab))
        out["hyper_raw_shared"][bnode].append((a, raw_ab))
        out["hyper_jaccard"][a].append((bnode, jaccard))
        out["hyper_jaccard"][bnode].append((a, jaccard))
        out["hyper_idf"][a].append((bnode, idf))
        out["hyper_idf"][bnode].append((a, idf))
        out["hyper_bm25"][a].append((bnode, bm25_base * _bm25_factor(len(node_edges[bnode]))))
        out["hyper_bm25"][bnode].append((a, bm25_base * _bm25_factor(len(node_edges[a]))))

    capped: dict[str, dict[str, list[tuple[str, float]]]] = {}
    for method, by_node in out.items():
        capped[method] = {}
        for node, ranked in by_node.items():
            ranked.sort(key=lambda item: (-item[1], item[0]))
            capped[method][node] = ranked[:top_k]
    return capped


def write_probe_snapshot(
    scores: dict[str, dict[str, list[tuple[str, float]]]],
    path: Path,
    computed_at: str,
) -> None:
    """Write the frozen long-format hyper probe candidate snapshot."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows: list[dict[str, Any]] = []
    for method in METHODS:
        for node in sorted(scores.get(method, {})):
            candidates = scores[method][node]
            rows.append(
                {
                    "method": method,
                    "entity_name": node,
                    "computed_at": computed_at,
                    "candidates": json.dumps(
                        [{"name": n, "score": float(s)} for n, s in candidates],
                        separators=(",", ":"),
                    ),
                }
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [
                ("method", pa.string()),
                ("entity_name", pa.string()),
                ("computed_at", pa.string()),
                ("candidates", pa.string()),
            ]
        ),
    )
    pq.write_table(table, path, compression="zstd")


def read_probe_snapshot(
    path: Path = PROBE_SNAPSHOT,
) -> dict[str, dict[str, tuple[str, list[tuple[str, float]]]]]:
    """Read the frozen probe snapshot: method -> node -> (date, [(name, score)])."""
    import pyarrow.parquet as pq

    out: dict[str, dict[str, tuple[str, list[tuple[str, float]]]]] = {m: {} for m in METHODS}
    for row in pq.read_table(path).to_pylist():
        method = row.get("method")
        if method not in out:
            continue
        parsed = json.loads(row["candidates"])
        candidates = [
            (str(c["name"]), float(c["score"]))
            for c in parsed
            if isinstance(c, dict) and isinstance(c.get("name"), str)
        ]
        node = row["entity_name"]
        stamp = str(row.get("computed_at") or "")
        prev = out[method].get(node)
        if prev is None or _stamp_key(stamp) >= _stamp_key(prev[0]):
            out[method][node] = (stamp, candidates)
    return out


def read_baseline_snapshot(
    path: Path = BASELINE_SNAPSHOT,
) -> dict[str, tuple[str, list[tuple[str, float]]]]:
    """Read the frozen ``link_prediction`` snapshot (newest row per node)."""
    import pyarrow.parquet as pq

    out: dict[str, tuple[str, list[tuple[str, float]]]] = {}
    for row in pq.read_table(
        path, columns=["entity_name", "computed_at", "candidates"]
    ).to_pylist():
        parsed = json.loads(row["candidates"])
        candidates = [
            (str(c["name"]), float(c.get("score", 0.0)))
            for c in parsed
            if isinstance(c, dict) and isinstance(c.get("name"), str)
        ]
        node = row["entity_name"]
        stamp = str(row.get("computed_at") or "")
        prev = out.get(node)
        if prev is None or _stamp_key(stamp) >= _stamp_key(prev[0]):
            out[node] = (stamp, candidates)
    return out


def auc_events(
    cand: dict[str, tuple[str, list[tuple[str, float]]]],
    deals: list[tuple[str, str, Any]],
    cutoff: str,
) -> tuple[float | None, int]:
    """Mean per-event ROC-AUC over the acquirer's candidate lists.

    Ties count 0.5; a target absent from the candidate list scores -inf
    (AUC contribution 0). Events with no negative candidate entries are
    excluded; returns (mean_auc or None, usable_event_count).
    """
    cutoff_d = lp._as_date(cutoff)
    values: list[float] = []
    for acq, tgt, deal_date in deals:
        row = cand.get(acq)
        if row is None:
            continue
        deal_d = lp._as_date(deal_date)
        if cutoff_d is None or deal_d is None or deal_d <= cutoff_d:
            continue
        named = row[1]
        negatives = [score for name, score in named if name != tgt]
        if not negatives:
            continue
        pos = next((score for name, score in named if name == tgt), float("-inf"))
        wins = sum(1 for score in negatives if score < pos)
        ties = sum(1 for score in negatives if score == pos)
        values.append((wins + 0.5 * ties) / len(negatives))
    if not values:
        return None, 0
    return sum(values) / len(values), len(values)


def evaluate_arm(
    method: str,
    cand: dict[str, tuple[str, list[tuple[str, float]]]],
    deals: list[tuple[str, str, Any]],
    universe: int,
    common_cutoff: str,
) -> dict[str, Any]:
    """Score one arm against deals after ``common_cutoff`` (frozen scorer)."""
    names_only = {
        node: (common_cutoff, [name for name, _score in entries])
        for node, (_stamp, entries) in cand.items()
    }
    scored, hits, circular, no_row = lp._scored_deals(deals, names_only)
    base_rate = (
        sum(len(entries) for _stamp, entries in cand.values()) / (len(cand) * universe)
        if cand and universe
        else 0.0
    )
    auc, auc_events_n = auc_events(cand, deals, common_cutoff)
    precision: dict[int, float | None] = {k: (hits[k] / scored if scored else None) for k in KS}
    return {
        "method": method,
        "events": scored,
        "circular": circular,
        "no_row": no_row,
        "hits": hits,
        "precision": precision,
        "auc": auc,
        "auc_events": auc_events_n,
        "base_rate": base_rate,
        "rows": len(cand),
        "mean_list": (
            sum(len(entries) for _stamp, entries in cand.values()) / len(cand) if cand else 0.0
        ),
    }


def decide(results: dict[str, dict[str, Any]]) -> str:
    """Apply the pre-registered HOLD / KEEP / NO-GO decision rule."""
    base = results["link_prediction"]
    n = base["events"]
    if n < MIN_EVENTS:
        return (
            f"HOLD — underpowered: {n} scoreable realized deal(s) < {MIN_EVENTS}; "
            "no wiring, report-only"
        )
    eligible: list[str] = []
    for method in ("hyper_idf", "hyper_bm25"):
        row = results[method]
        p25 = row["precision"][25]
        base_p25 = base["precision"][25]
        meets_p = (
            p25 is not None
            and base_p25 is not None
            and p25 > base_p25
            and p25 >= 2.0 * row["base_rate"]
        )
        meets_auc = row["auc"] is not None and base["auc"] is not None and row["auc"] > base["auc"]
        if meets_p and meets_auc:
            eligible.append(method)
    if eligible:
        return "KEEP-eligible: " + ", ".join(eligible) + " — follow-up wiring slice only"
    return "NO-GO — keep report-only/parked"


def run_score(
    probe_snapshot: Path = PROBE_SNAPSHOT,
    baseline_snapshot: Path = BASELINE_SNAPSHOT,
) -> tuple[dict[str, dict[str, Any]], str, int]:
    """Load snapshots, score every arm, return (results, cutoff, universe)."""
    baseline = read_baseline_snapshot(baseline_snapshot)
    probe = read_probe_snapshot(probe_snapshot)
    all_stamps = [stamp for stamp, _ in baseline.values()]
    for method in METHODS:
        for stamp, _entries in probe.get(method, {}).values():
            all_stamps.append(stamp)
    parsed = [dt for s in all_stamps if (dt := _as_datetime(s)) is not None]
    if not parsed:
        raise ValueError("no computed_at timestamps in snapshots")
    cutoff_dt = max(parsed)
    common_cutoff = cutoff_dt.isoformat()
    con = connect(read_only=True)
    try:
        deals = lp.realized_deals(con)
        universe = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    finally:
        con.close()
    results: dict[str, dict[str, Any]] = {
        "link_prediction": evaluate_arm("link_prediction", baseline, deals, universe, common_cutoff)
    }
    for method in METHODS:
        results[method] = evaluate_arm(
            method, probe.get(method, {}), deals, universe, common_cutoff
        )
    return results, common_cutoff, universe


def _fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _fmt_auc(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def format_results(results: dict[str, dict[str, Any]], common_cutoff: str, universe: int) -> str:
    lines = [
        f"common generation cutoff: {common_cutoff}",
        f"entity universe: {universe}",
        "",
        "| Arm | Events | Precision@10 | @25 | @50 | AUC | Base rate | List rows | Mean list | Circular | No row |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for method in ("link_prediction", *METHODS):
        r = results[method]
        lines.append(
            f"| {method} | {r['events']} | {_fmt_pct(r['precision'][10])} | "
            f"{_fmt_pct(r['precision'][25])} | {_fmt_pct(r['precision'][50])} | "
            f"{_fmt_auc(r['auc'])} | {r['base_rate']:.4f} | {r['rows']} | "
            f"{r['mean_list']:.1f} | {r['circular']} | {r['no_row']} |"
        )
    lines.append("")
    lines.append(f"verdict: {decide(results)}")
    return "\n".join(lines)


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="freeze prediction-grade hyper candidate lists")
    build.add_argument("--out", type=Path, default=PROBE_SNAPSHOT)
    build.add_argument("--as-of", default=None)
    score = sub.add_parser("score", help="score frozen probe arms vs baseline")
    score.add_argument("--snapshot", type=Path, default=PROBE_SNAPSHOT)
    score.add_argument("--baseline", type=Path, default=BASELINE_SNAPSHOT)
    score.add_argument("--require-events", type=int, default=None)
    args = parser.parse_args(argv)

    if args.command == "build":
        computed_at = args.as_of or datetime.now(UTC).isoformat(timespec="seconds")
        con = connect(read_only=True)
        try:
            edges = load_incidence(con)
        finally:
            con.close()
        scores = score_hypergraph(edges)
        write_probe_snapshot(scores, args.out, computed_at)
        print(f"froze probe snapshot: {args.out}")
        print(
            f"prediction-grade hyperedges={len(edges)} nodes={len(scores.get('hyper_idf', {}))} "
            f"computed_at={computed_at}"
        )
        for method in METHODS:
            rows = scores.get(method, {})
            sizes = [len(v) for v in rows.values()]
            print(
                f"  {method}: nodes={len(rows)} max_list={max(sizes, default=0)} "
                f"mean_list={(sum(sizes) / len(sizes)) if sizes else 0:.1f}"
            )
        return 0

    results, cut, universe = run_score(args.snapshot, args.baseline)
    print(format_results(results, cut, universe))
    if (
        args.require_events is not None
        and results["link_prediction"]["events"] < args.require_events
    ):
        print(
            f"--require-events {args.require_events}: only "
            f"{results['link_prediction']['events']} scoreable event(s); exiting 3."
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
