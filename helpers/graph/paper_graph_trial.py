#!/usr/bin/env python3
"""Bounded trial: paper + research_topic graph nodes (paper_graph_trial).

Default dry-run; --apply writes through helpers.core.db.connect().
Rollback: see proposal paper_graph_nodes_prov_briefs_trial_2027_01_01.md §6.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, UTC
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import connect  # noqa: E402  (repo-root sys.path bootstrap above)
from helpers.maintenance.rebuild_paper_search import (  # noqa: E402
    PAPER_DB,
    connect_paper_db,
)

AGENT_ID = "derive_paper_graph_trial"
AGENT_NAME = "derive_paper_graph_trial (paper graph trial S2/S3)"
AGENT_SCRIPT = "helpers/graph/paper_graph_trial.py"
AGENT_VERSION = "trial-1"
AGENT_AS_OF = "2027-01-01"
SOURCE_TIER = "derive"

TOPICS_PATH = Path(__file__).resolve().parent / "paper_topics.json"


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:60] or "paper"


def _ensure_agent(conn) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO provenance_agents "
        "(agent_id, name, version, repo_ref, script, command, as_of) "
        "VALUES (?, ?, ?, NULL, ?, NULL, ?)",
        (AGENT_ID, AGENT_NAME, AGENT_VERSION, AGENT_SCRIPT, AGENT_AS_OF),
    )


def _load_papers():
    con = connect_paper_db(PAPER_DB, read_only=True)
    try:
        rows = con.execute(
            "SELECT work_id, title, abstract, authors, year, venue, doi, "
            "arxiv_id, pmid, openalex_id, url, raw_path FROM papers"
        ).fetchall()
        cols = [d[0] for d in con.description]
    finally:
        con.close()
    return [dict(zip(cols, r)) for r in rows]


def _load_topics():
    return json.loads(TOPICS_PATH.read_text(encoding="utf-8"))


def _paper_node(work_id: str) -> str:
    return f"paper:{work_id}"


def _topic_node(topic_id: str) -> str:
    return f"topic:{topic_id}"


def _topics_for_paper(paper: dict, topics: list[dict]) -> list[str]:
    text = f"{paper.get('title') or ''} {paper.get('abstract') or ''}".lower()
    hits = []
    for t in topics:
        for pat in t["patterns"]:
            if pat.lower() in text:
                hits.append(t["topic_id"])
                break
    return hits


def _identifiers(paper: dict) -> list[tuple[str, str]]:
    out = []
    for kind, col in (
        ("doi", "doi"),
        ("arxiv", "arxiv_id"),
        ("pmid", "pmid"),
        ("openalex", "openalex_id"),
    ):
        v = paper.get(col)
        if v:
            out.append((kind, str(v)))
    return out


def plan(papers, topics):
    topic_nodes = set()
    edges = []  # (paper_node, topic_node, topic_id)
    paper_identifiers = {}  # paper_node -> list[(kind, value)]
    for p in papers:
        pn = _paper_node(p["work_id"])
        paper_identifiers[pn] = _identifiers(p)
        for tid in _topics_for_paper(p, topics):
            topic_nodes.add(tid)
            edges.append((pn, _topic_node(tid), tid))
    return topic_nodes, edges, paper_identifiers


def apply(papers, topics, *, dry_run: bool = True) -> dict:
    topic_nodes, edges, paper_identifiers = plan(papers, topics)
    now = datetime.now(UTC).isoformat()
    today = datetime.now(UTC).date().isoformat()
    stats = {
        "papers": len(papers),
        "paper_nodes": len(papers),
        "topic_nodes": len(topic_nodes),
        "identifier_rows": sum(len(v) for v in paper_identifiers.values()),
        "studies_edges": len(edges),
        "edges_by_topic": {},
        "skipped_papers": [p["work_id"] for p in papers if not _topics_for_paper(p, topics)],
    }
    for _, _, tid in edges:
        stats["edges_by_topic"][tid] = stats["edges_by_topic"].get(tid, 0) + 1

    if dry_run:
        return stats

    conn = connect()
    try:
        _ensure_agent(conn)
        # Scoped full-replace of this agent's studies edges
        conn.execute(
            "DELETE FROM graph_edges WHERE agent_id = ? AND edge_type = 'studies'", (AGENT_ID,)
        )
        # Mint paper entities
        for p in papers:
            pn = _paper_node(p["work_id"])
            conn.execute(
                "INSERT INTO entities (name, entity_type, created_at, file_path, last_updated, normalized_name) "
                "VALUES (?, 'paper', ?, ?, ?, ?) "
                "ON CONFLICT (name) DO UPDATE SET last_updated=excluded.last_updated, file_path=excluded.file_path",
                (pn, now, p.get("raw_path"), now, _slug(p.get("title") or p["work_id"])),
            )
        # Mint topic entities
        for tid in topic_nodes:
            tn = _topic_node(tid)
            conn.execute(
                "INSERT INTO entities (name, entity_type, created_at, file_path, last_updated, normalized_name) "
                "VALUES (?, 'research_topic', ?, NULL, ?, ?) "
                "ON CONFLICT (name) DO UPDATE SET last_updated=excluded.last_updated",
                (tn, now, now, tid),
            )
        # Identifiers (full replace for this trial's source_ref prefix)
        conn.execute("DELETE FROM entity_identifiers WHERE source_ref LIKE 'paper:%'")
        for p in papers:
            pn = _paper_node(p["work_id"])
            for kind, val in paper_identifiers[pn]:
                conn.execute(
                    "INSERT INTO entity_identifiers (entity_name, identifier_type, identifier_value, "
                    "namespace, source_ref, valid_from) VALUES (?, ?, ?, 'literature', ?, ?)",
                    (pn, kind, val, pn, now),
                )
        # Studies edges
        for pn, tn, tid in edges:
            props = json.dumps(
                {
                    "match": "curated_keyword",
                    "topic": tid,
                    "evidence": tid,
                    "matcher_version": "trial-1",
                    "paper_work_id": pn.split(":", 1)[1],
                    "run_id": None,
                }
            )
            conn.execute(
                "INSERT INTO graph_edges (source, target, edge_type, weight, properties, "
                'valid_from, source_ref, "symmetric", created_at, agent_id, source_tier) '
                "VALUES (?, ?, 'studies', 1.0, ?, ?, ?, FALSE, ?, ?, ?)",
                (pn, tn, props, today, pn, now, AGENT_ID, SOURCE_TIER),
            )
        conn.commit()
    finally:
        conn.close()
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Paper graph trial writer (dry-run default).")
    ap.add_argument("--apply", action="store_true", help="write through helpers.core.db.connect()")
    ap.add_argument("--topics", type=Path, default=TOPICS_PATH)
    args = ap.parse_args(argv)
    topics = json.loads(args.topics.read_text(encoding="utf-8"))
    papers = _load_papers()
    stats = apply(papers, topics, dry_run=not args.apply)
    print(json.dumps(stats, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
