#!/usr/bin/env python3
"""Evaluate the paper_search and run_memory retrieval legs.

Reads the frozen question banks:
  * helpers/research/paper_eval_questions.json
  * helpers/research/run_memory_eval_questions.json

Reports Recall@5, MRR, and latency (median/p95 over repeated queries) for
paper_search lexical-only vs hybrid, and for run_memory lexical search.

Usage:
    python3 helpers/research/eval_memory_legs.py
    python3 helpers/research/eval_memory_legs.py --repeats 3 --json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.maintenance import rebuild_paper_search as rps  # noqa: E402
from helpers.maintenance import rebuild_run_memory as rrm  # noqa: E402

PAPER_BANK = _REPO_ROOT / "helpers" / "research" / "paper_eval_questions.json"
RUN_BANK = _REPO_ROOT / "helpers" / "research" / "run_memory_eval_questions.json"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct * len(ordered)) - 1))
    return ordered[idx]


def _rank_of(expected: list[str], haystacks: list[str]) -> int | None:
    wanted = [str(e).lower() for e in expected if str(e).strip()]
    for i, hay in enumerate(haystacks, 1):
        low = hay.lower()
        if any(w in low for w in wanted):
            return i
    return None


def eval_papers(db_path: Path, bank_path: Path, repeats: int) -> dict:
    bank = json.loads(bank_path.read_text(encoding="utf-8"))
    queries = bank.get("queries") or []
    con = rps.connect_paper_db(db_path, read_only=True)
    try:
        modes = ("bm25", "hybrid")
        out: dict = {"bank": str(bank_path), "db": str(db_path), "queries": len(queries)}
        for mode in modes:
            recalls: list[float] = []
            reciprocal: list[float] = []
            latencies: list[float] = []
            misses: list[dict] = []
            for _rep in range(max(1, repeats)):
                for item in queries:
                    q = item["q"]
                    t0 = time.perf_counter()
                    res = rps.search_papers(con, q, limit=5, hybrid=(mode == "hybrid"))
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                    if _rep != 0:
                        continue
                    hays = [
                        f"{r.get('work_id', '')} {r.get('title', '')}"
                        for r in res.get("results", [])[:5]
                    ]
                    rank = _rank_of(item.get("expected") or [], hays)
                    recalls.append(1.0 if rank else 0.0)
                    reciprocal.append(1.0 / rank if rank else 0.0)
                    if not rank:
                        misses.append({"q": q, "expected": item.get("expected")})
            out[mode] = {
                "recall_at_5": round(statistics.mean(recalls), 4) if recalls else 0.0,
                "mrr": round(statistics.mean(reciprocal), 4) if reciprocal else 0.0,
                "latency_median_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
                "latency_p95_ms": round(_percentile(latencies, 0.95), 2),
                "repeats": max(1, repeats),
                "misses": misses,
            }
        return out
    finally:
        con.close()


def eval_runs(db_path: Path, bank_path: Path, repeats: int) -> dict:
    bank = json.loads(bank_path.read_text(encoding="utf-8"))
    queries = bank.get("queries") or []
    recalls: list[float] = []
    reciprocal: list[float] = []
    latencies: list[float] = []
    misses: list[dict] = []
    for rep in range(max(1, repeats)):
        for item in queries:
            q = item["q"]
            t0 = time.perf_counter()
            rows = rrm.search_runs(db_path, q, limit=5)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            if rep != 0:
                continue
            hays = [
                f"{r.get('command', '')} {r.get('kind', '')} {r.get('outcome_summary', '')}"
                for r in rows
            ]
            rank = _rank_of(item.get("expected") or [], hays)
            recalls.append(1.0 if rank else 0.0)
            reciprocal.append(1.0 / rank if rank else 0.0)
            if not rank:
                misses.append({"q": q, "expected": item.get("expected")})
    return {
        "bank": str(bank_path),
        "db": str(db_path),
        "queries": len(queries),
        "recall_at_5": round(statistics.mean(recalls), 4) if recalls else 0.0,
        "mrr": round(statistics.mean(reciprocal), 4) if reciprocal else 0.0,
        "latency_median_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
        "latency_p95_ms": round(_percentile(latencies, 0.95), 2),
        "repeats": max(1, repeats),
        "misses": misses,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--paper-db", default=str(rps.PAPER_DB))
    p.add_argument("--run-db", default=str(rrm.RUN_MEMORY_DB))
    p.add_argument("--paper-bank", default=str(PAPER_BANK))
    p.add_argument("--run-bank", default=str(RUN_BANK))
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--json", action="store_true", dest="as_json")
    args = p.parse_args(argv)

    papers = eval_papers(Path(args.paper_db), Path(args.paper_bank), args.repeats)
    runs = eval_runs(Path(args.run_db), Path(args.run_bank), args.repeats)
    payload = {"papers": papers, "runs": runs}
    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        print("## papers")
        for mode in ("bm25", "hybrid"):
            m = papers[mode]
            print(
                f"{mode:6s} recall@5={m['recall_at_5']:.4f} mrr={m['mrr']:.4f} "
                f"median={m['latency_median_ms']:.2f}ms p95={m['latency_p95_ms']:.2f}ms"
            )
        print("## runs")
        print(
            f"lexical recall@5={runs['recall_at_5']:.4f} mrr={runs['mrr']:.4f} "
            f"median={runs['latency_median_ms']:.2f}ms p95={runs['latency_p95_ms']:.2f}ms"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
