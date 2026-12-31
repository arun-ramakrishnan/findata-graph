#!/usr/bin/env python3
"""Query the local run/experiment memory sidecar (run_memory.duckdb).

Usage:
    python3 helpers/misc/run_query.py "agent traces"
    python3 helpers/misc/run_query.py --status fail --json
    python3 helpers/misc/run_query.py --kind gate:qa --since 30d
    python3 helpers/misc/run_query.py --stats
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.maintenance import rebuild_run_memory as rrm  # noqa: E402


def _render_runs(results: list[dict]) -> None:
    for r in results:
        cmd = (r.get("command") or "").replace("\n", " ; ")
        print(f"{r.get('started_at') or '?'}  [{r.get('status')}]  {r.get('kind')}  {cmd[:140]}")
        if r.get("outcome_summary"):
            print(f"    {r['outcome_summary'][:200]}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("query", nargs="?", default="", help="free-text query over run command/outcome")
    p.add_argument("--limit", type=int, default=20, help="max hits (default 20)")
    p.add_argument("--kind", default=None, help="exact run kind (e.g. tool:bash, gate:qa)")
    p.add_argument("--status", default=None, choices=("success", "fail", "unknown"))
    p.add_argument("--since", default=None, help="only runs newer than RANGE (30d/6mo/ISO)")
    p.add_argument("--session", default=None, help="exact session id")
    p.add_argument("--command", default=None, help="substring in command")
    p.add_argument("--db", default=None, help="run_memory duckdb path")
    p.add_argument("--stats", action="store_true", help="aggregate counts by kind/status")
    p.add_argument("--json", action="store_true", dest="as_json", help="JSON output")
    args = p.parse_args(argv)

    db_path = Path(args.db) if args.db else rrm.RUN_MEMORY_DB
    if not db_path.exists():
        print(
            "run_memory index not built. Run:\n  python3 helpers/maintenance/rebuild_run_memory.py",
            file=sys.stderr,
        )
        return 1

    if args.stats:
        stats = rrm.run_stats(db_path)
        if args.as_json:
            print(json.dumps(stats, indent=2))
        else:
            print(f"total runs: {stats['total']}")
            print(
                "by status: " + ", ".join(f"{r['status']}={r['count']}" for r in stats["by_status"])
            )
            for row in stats["by_kind"][:20]:
                print(f"  {row['kind']}  {row['count']}")
        return 0

    results = rrm.search_runs(
        db_path,
        args.query,
        limit=max(1, args.limit),
        kind=args.kind,
        status=args.status,
        since=args.since,
        session=args.session,
        command=args.command,
    )
    if args.as_json:
        print(json.dumps({"mode": "lexical", "results": results}, indent=2))
        return 0
    if not results:
        print(f"(no runs for {args.query!r})", file=sys.stderr)
        return 0
    print(f"# {len(results)} run(s)", file=sys.stderr)
    _render_runs(results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
