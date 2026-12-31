#!/usr/bin/env python3
"""Query the paper_search sidecar (local literature grounding).

Usage:
    python3 helpers/misc/paper_query.py "retrieval augmented generation"
    python3 helpers/misc/paper_query.py "graph kernels" --limit 10 --json
    python3 helpers/misc/paper_query.py "transformers" --bm25

A stale index still answers with a stderr warning; a missing index exits 1
with the harvest/rebuild commands.

Exit codes: 0 answered (possibly empty), 1 index missing, 2 usage error.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.maintenance import rebuild_paper_search as rps  # noqa: E402

_MARK = re.compile(r"</?mark>")
_WS = re.compile(r"\s+")


def _plain_snippet(snippet: str, cap: int = 240) -> str:
    text = _WS.sub(" ", _MARK.sub("", snippet or "")).strip()
    return text[: cap - 1] + "…" if len(text) > cap else text


def _render_paper_hits(hits: list[dict]) -> None:
    for hit in hits:
        year = hit.get("year") or ""
        authors = hit.get("authors") or ""
        if len(authors) > 70:
            authors = authors[:69] + "…"
        print(f"{hit['work_id']}  [{hit['score']}]  {year}  {hit['title']}")
        meta = " · ".join(x for x in (authors, hit.get("venue") or "", hit.get("url") or "") if x)
        if meta:
            print(f"    {meta}")
        snip = _plain_snippet(hit.get("snippet") or "")
        if snip:
            print(f"    {snip}")


def main(argv: list[str] | None = None) -> int:
    from helpers.maintenance import rebuild_common as rbc

    return rbc.run_query_cli(
        argv,
        rbc.QueryCliSpec(
            description="Query the paper_search literature index (local archive).",
            default_db=lambda: rps.PAPER_DB,
            db_flag_help="paper_search duckdb path (default: memory/papers.duckdb)",
            connect_fn=rps.connect_paper_db,
            connect_read_only=True,
            ready_fn=rps.paper_index_ready,
            not_built_msg=(
                "paper_search index not built. Run:\n"
                "  python3 helpers/maintenance/harvest_papers.py --source arxiv "
                "--query '<topic>' --limit 5\n"
                "  python3 helpers/maintenance/rebuild_paper_search.py"
            ),
            stale_fn=rps.paper_index_stale,
            stale_warning=(
                "WARNING: the literature archive changed since the last index — "
                "results may be outdated. Refresh: "
                "python3 helpers/maintenance/rebuild_paper_search.py"
            ),
            search_fn=rps.search_papers,
            render_hits=_render_paper_hits,
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
