#!/usr/bin/env python3
"""Generate OKF paper brief notes under findata/References/Papers/.

Default dry-run prints the plan; --apply writes (and regenerates) the notes.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, UTC
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect as connect_research  # noqa: E402  (repo-root sys.path bootstrap above)
from helpers.maintenance.rebuild_paper_search import (  # noqa: E402
    PAPER_DB,
    connect_paper_db,
)

OUT_DIR = _REPO_ROOT / "findata" / "References" / "Papers"
GENERATED_BY = "helpers/misc/paper_briefs.py/trial-1"
STAMP = os.environ.get("PAPER_BRIEFS_STAMP")


def _slug(title: str, work_id: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (title or work_id).lower()).strip("-")
    return s[:60] or re.sub(r"[^a-z0-9]+", "-", work_id.lower()).strip("-")


def _load_papers():
    con = connect_paper_db(PAPER_DB, read_only=True)
    try:
        rows = con.execute(
            "SELECT work_id, title, abstract, authors, year, venue, doi, "
            "arxiv_id, pmid, openalex_id, url, raw_path, source FROM papers"
        ).fetchall()
        cols = [d[0] for d in con.description]
    finally:
        con.close()
    return [dict(zip(cols, r)) for r in rows]


def _paper_topics(work_id: str):
    # read studies edges from research store
    try:
        con = connect_research()
    except Exception:
        return []
    try:
        rows = con.execute(
            "SELECT target FROM graph_edges WHERE source=? AND edge_type='studies'",
            (f"paper:{work_id}",),
        ).fetchall()
        return [r[0].split(":", 1)[1] for r in rows]
    finally:
        try:
            con.close()
        except Exception:  # noqa: S110  # best-effort close of the research store
            pass


def _convo_refs(work_id: str):
    try:
        import duckdb
        from helpers.core.duckdb_shared import memory_cap_config

        con = duckdb.connect(
            str(_REPO_ROOT / "memory" / "run_memory.duckdb"), read_only=True, **memory_cap_config()
        )
        rows = con.execute(
            "SELECT ref_id, part_id, snippet, status FROM convo_paper_refs WHERE work_id=?",
            (work_id,),
        ).fetchall()
        con.close()
        return rows
    except Exception:
        return []


def _runs_for_paper(work_id: str):
    # best-effort: runs whose outcome mentions the work_id
    try:
        import duckdb
        from helpers.core.duckdb_shared import memory_cap_config

        con = duckdb.connect(
            str(_REPO_ROOT / "memory" / "run_memory.duckdb"), read_only=True, **memory_cap_config()
        )
        rows = con.execute(
            "SELECT run_id, kind, command, status, commit_sha FROM runs "
            "WHERE outcome_summary LIKE ? LIMIT 5",
            (f"%{work_id}%",),
        ).fetchall()
        con.close()
        return rows
    except Exception:
        return []


def _render(paper: dict) -> tuple[str, str]:  # noqa: C901  # flat section builder; one branch per section family
    work_id = paper["work_id"]
    title = paper.get("title") or work_id
    year = paper.get("year")
    slug = _slug(title, work_id)
    fname = f"{year or 'nd'}-{slug}.md" if year else f"nd-{slug}.md"
    today = datetime.now(UTC).date().isoformat()
    now = STAMP or datetime.now(UTC).isoformat()
    topics = _paper_topics(work_id)
    identifiers = {}
    for kind, col in (
        ("doi", "doi"),
        ("arxiv", "arxiv_id"),
        ("pmid", "pmid"),
        ("openalex", "openalex_id"),
    ):
        if paper.get(col):
            identifiers[kind] = paper[col]

    tags = ["entity_type/paper"]
    for t in topics:
        tags.append(f"topic/{t}")

    fm = {
        "title": title,
        "type": "paper",
        "paper_id": work_id,
        "tags": tags,
        "created": today,
        "last_modified": today,
        "generated": {"by": GENERATED_BY, "at": now},
        "sources": [
            {
                "id": "archive",
                "resource": paper.get("raw_path") or "",
                "title": "harvested archive JSON",
            },
        ],
    }
    if paper.get("doi"):
        fm["doi"] = paper["doi"]
    if paper.get("arxiv_id"):
        fm["arxiv_id"] = paper["arxiv_id"]
    if paper.get("pmid"):
        fm["pmid"] = paper["pmid"]
    if paper.get("openalex_id"):
        fm["openalex_id"] = paper["openalex_id"]
    if paper.get("authors"):
        fm["authors"] = [a.strip() for a in str(paper["authors"]).split(",") if a.strip()]
    if paper.get("year"):
        fm["year"] = paper["year"]
    if paper.get("venue"):
        fm["venue"] = paper["venue"]
    if paper.get("url"):
        fm["url"] = paper["url"]
    fm["permalink"] = f"/references/papers/{slug}"

    import yaml

    fm_text = yaml.safe_dump(
        fm, sort_keys=False, allow_unicode=True, default_flow_style=False
    ).strip()

    # Body
    lines = []
    lines.append("---")
    lines.append(fm_text)
    lines.append("---")
    lines.append("")
    lines.append(f"# {title}")
    lines.append("")
    cite = []
    if paper.get("authors"):
        cite.append(str(paper["authors"]))
    if paper.get("year"):
        cite.append(str(paper["year"]))
    if paper.get("venue"):
        cite.append(str(paper["venue"]))
    if cite:
        lines.append(" — ".join(cite) + ".")
    ids = []
    if paper.get("doi"):
        ids.append(f"DOI: {paper['doi']}")
    if paper.get("arxiv_id"):
        ids.append(f"arXiv: {paper['arxiv_id']}")
    if paper.get("pmid"):
        ids.append(f"PMID: {paper['pmid']}")
    if paper.get("openalex_id"):
        ids.append(f"OpenAlex: {paper['openalex_id']}")
    if paper.get("url"):
        ids.append(f"[link]({paper['url']})")
    if ids:
        lines.append(" ".join(ids))
    lines.append("")

    lines.append("## Abstract")
    lines.append("")
    abstract = (paper.get("abstract") or "").strip()
    lines.append(abstract if abstract else "_(no abstract)_")
    lines.append("")

    lines.append("## Topics")
    lines.append("")
    if topics:
        for t in topics:
            lines.append(f"- {t}")
    else:
        lines.append("_(no curated topic matched)_")
    lines.append("")

    lines.append("## Graph")
    lines.append("")
    lines.append(f"- paper node: `paper:{work_id}`")
    lines.append(f"- studies edges: {len(topics)}")
    if identifiers:
        lines.append("- identifiers: " + ", ".join(f"{k}={v}" for k, v in identifiers.items()))
    lines.append("")

    lines.append("## Discussed in")
    lines.append("")
    refs = _convo_refs(work_id)
    if refs:
        for r in refs:
            lines.append(f"- `{r[1]}` ({r[3]}) — {(r[2] or '')[:120]}")
    else:
        lines.append("_(no conversation references)_")
    lines.append("")

    lines.append("## Runs")
    lines.append("")
    runs = _runs_for_paper(work_id)
    if runs:
        for r in runs:
            lines.append(f"- {r[0]} ({r[3]}) — {r[2]}")
    else:
        lines.append("_(no matching runs)_")
    lines.append("")

    lines.append("## Sources")
    lines.append("")
    if paper.get("raw_path"):
        lines.append(f"- archive: `{paper['raw_path']}`")
    if paper.get("url"):
        lines.append(f"- url: {paper['url']}")
    lines.append(f"- harvested via: {paper.get('source') or 'unknown'}")
    lines.append("")

    content = "\n".join(lines)
    return fname, content


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate paper brief notes (dry-run default).")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    papers = _load_papers()
    written = 0
    for p in papers:
        fname, content = _render(p)
        target = OUT_DIR / fname
        if args.apply:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written += 1
        else:
            print(f"would write: {target.relative_to(_REPO_ROOT)}")
    if args.apply:
        print(f"wrote {written} notes to {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
