#!/usr/bin/env python3
"""Derive the ``event_deal`` hyperedge family (expanded_edge_followon S2).

A deal is an n-ary fact the dyadic graph splits apart: the set of
companies joined by one ``jv_with`` / ``acquired`` / ``demerger`` dyad
group sharing a ``source_ref``. The trial (T3, ``bench_data/
expanded_edge_trials/t3_event_sets.json``) grouped those dyads by
``(edge_type, source_ref)``, folded aliases via ``fold_registry``, and
measured 274 candidate sets with 144 clean k>=3 (after excluding the two
corpus-wide newsletter refs) — against only 8 k>=3 rows in
``event_participants`` today.

This lane OWNS the family outright, so ``--apply`` replaces it wholesale.
Corpus-wide refs (``derive:relations:The_Chatter``,
``derive:relations:Points_And_Figures``) are excluded — shared-document
artifacts, not deals — and sets below k=3 are dropped. Member names must
already exist in ``entities``; unresolved names are reported, not written.
Distinct labels (``deal:<type>:<12-hex>``) keep this family separate from
``derive_hyperedges``' per-event-row family (one hyperedge per event row,
not source_ref-grouped — that lane is untouched).

Provenance: source_ref ``derive:event_deal_hyperedges`` maps to the
``derive_event_deal_hyperedges`` agent. Dry-run is the default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.entity_identity import fold_registry, name_key  # noqa: E402
from helpers.core.vec_search import _is_duckdb_conn  # noqa: E402
from helpers.graph.hyperedge_types import EVENT_DEAL_TYPE  # noqa: E402
from helpers.graph.incidence_batch import (  # noqa: E402
    bulk_replace_hyper_incidences,
    delete_hyper_edges,
)

DEAL_TYPE = EVENT_DEAL_TYPE
SOURCE_REF = "derive:event_deal_hyperedges"
AGENT_ID = "derive_event_deal_hyperedges"
AGENT_NAME = "derive_event_deal_hyperedges (expanded_edge_followon S2)"
AGENT_SCRIPT = "helpers/graph/derive_event_deal_hyperedges.py"
AGENT_VERSION = "baseline"
AGENT_AS_OF = "2026-12-06"
SOURCE_TIER = "derive"

DEAL_EDGE_TYPES = ("jv_with", "acquired", "demerger")

#: Shared-document artifacts, not deals — excluded before the k>=3 floor.
EXCLUDED_REFS = frozenset({"derive:relations:The_Chatter", "derive:relations:Points_And_Figures"})

MIN_MEMBERS = 3


def _deal_label(edge_type: str, members: list[str]) -> str:
    """Stable label: ``deal:<type>:<12-hex>`` over the sorted members."""
    digest = hashlib.sha256("\n".join(sorted(members)).encode("utf-8")).hexdigest()[:12]
    return f"deal:{edge_type}:{digest}"


def collect(conn) -> dict:
    """Dyads grouped by (edge_type, source_ref) -> deal sets.

    Returns ``{"facts": [...], "skipped": [...], "unresolved": [...]}``.
    """
    known = {name for (name,) in conn.execute("SELECT name FROM entities")}
    try:
        folds = fold_registry()
    except Exception:  # noqa: BLE001 — fold file absent on a fresh tree
        folds = {}

    def canon(name: str) -> str:
        return folds.get(name_key(name), name)

    rows = conn.execute(
        "SELECT source, target, edge_type, source_ref FROM graph_edges "
        "WHERE edge_type IN ('jv_with','acquired','demerger')"
    ).fetchall()
    sets: dict[tuple[str, str], set[str]] = defaultdict(set)
    for src, tgt, edge_type, ref in rows:
        key = (edge_type, ref or "(no-ref)")
        sets[key].add(canon(src))
        sets[key].add(canon(tgt))

    facts: list[dict] = []
    skipped: list[dict] = []
    unresolved: list[dict] = []
    for (edge_type, ref), members in sets.items():
        if ref in EXCLUDED_REFS:
            skipped.append({"key": [edge_type, ref], "reason": "corpus-wide ref"})
            continue
        if len(members) < MIN_MEMBERS:
            skipped.append({"key": [edge_type, ref], "reason": f"k={len(members)} < 3"})
            continue
        ordered = sorted(members)
        missing = [m for m in ordered if m not in known]
        if missing:
            unresolved.append({"key": [edge_type, ref], "names": missing})
            continue
        props = {
            "n_members": len(ordered),
            "members": [{"name": m, "role": "participant"} for m in ordered],
            "dyad_type": edge_type,
            "dyad_source_ref": ref,
        }
        facts.append(
            {
                "edge_type": DEAL_TYPE,
                "label": _deal_label(edge_type, ordered),
                "members": [(m, "participant") for m in ordered],
                "properties": props,
            }
        )
    facts.sort(key=lambda f: f["label"])
    return {"facts": facts, "skipped": skipped, "unresolved": unresolved}


def _ensure_agent(conn) -> None:
    """Register the writing agent (FK on hyper_edges.agent_id)."""
    conn.execute(
        "INSERT OR IGNORE INTO provenance_agents "
        "(agent_id, name, version, repo_ref, script, command, as_of) "
        "VALUES (?, ?, ?, NULL, ?, NULL, ?)",
        (AGENT_ID, AGENT_NAME, AGENT_VERSION, AGENT_SCRIPT, AGENT_AS_OF),
    )


def _diff_stats(conn, existing: dict, facts: list[dict]) -> tuple[dict, list[tuple[str, str]]]:
    """``(stats, dropped (edge_type, label) keys)`` for replacing the
    family with ``facts``; nothing is written.
    """
    wanted = {(f["edge_type"], f["label"]) for f in facts}
    new_edges = sum(1 for key in wanted if key not in existing)
    dropped = sorted(key for key in existing if key not in wanted)
    new_inc = 0
    for fact in facts:
        key = (fact["edge_type"], fact["label"])
        edge_id = existing.get(key)
        if edge_id is None:
            new_inc += len(fact["members"])
            continue
        have = {
            name
            for (name,) in conn.execute(
                "SELECT entity_name FROM hyper_incidences WHERE edge_id = ?", (edge_id,)
            ).fetchall()
        }
        new_inc += sum(1 for name, _ in fact["members"] if name not in have)
    stats = {
        "facts": len(facts),
        "members": sum(len(f["members"]) for f in facts),
        "new_edges": new_edges,
        "dropped_edges": [f"{t}:{label}" for t, label in dropped],
        "new_incidences": new_inc,
    }
    return stats, dropped


def _write_fact(conn, fact: dict, edge_id, duck: bool, stage: list[tuple]) -> None:
    """Insert or update one hyperedge and queue/replace its incidences.

    DuckDB goes through ``bulk_replace_hyper_incidences`` (staged by the
    caller); other stores rewrite incidences in place.
    """
    edge_type, label = fact["edge_type"], fact["label"]
    props_json = json.dumps(fact["properties"], sort_keys=True)
    if edge_id is None:
        conn.execute(
            "INSERT INTO hyper_edges (edge_type, label, properties, source_ref, "
            "agent_id, source_tier) VALUES (?, ?, ?, ?, ?, ?)",
            (edge_type, label, props_json, SOURCE_REF, AGENT_ID, SOURCE_TIER),
        )
        edge_id = conn.execute(
            "SELECT id FROM hyper_edges WHERE edge_type = ? AND label = ?",
            (edge_type, label),
        ).fetchall()[0][0]
    else:
        conn.execute(
            "UPDATE hyper_edges SET properties = ?, source_ref = ?, agent_id = ?, "
            "source_tier = ? WHERE id = ?",
            (props_json, SOURCE_REF, AGENT_ID, SOURCE_TIER, edge_id),
        )
        if not duck:
            conn.execute("DELETE FROM hyper_incidences WHERE edge_id = ?", (edge_id,))
    if duck:
        stage.extend((edge_type, label, name, None, role, None) for name, role in fact["members"])
    else:
        conn.executemany(
            "INSERT INTO hyper_incidences (edge_id, entity_name, role) VALUES (?, ?, ?)",
            [(edge_id, name, role) for name, role in fact["members"]],
        )


def apply_derivation(conn, facts: list[dict], *, dry_run: bool = True) -> dict:
    """Replace the family with ``facts``; return the change stats."""
    existing: dict[tuple[str, str], int] = {}
    for eid, edge_type, label in conn.execute(
        "SELECT id, edge_type, label FROM hyper_edges WHERE edge_type = ?",
        (DEAL_TYPE,),
    ).fetchall():
        existing[(edge_type, label)] = int(eid)
    stats, dropped = _diff_stats(conn, existing, facts)
    if dry_run:
        return stats
    if not facts and not dropped:
        return stats
    _ensure_agent(conn)
    duck = _is_duckdb_conn(conn)
    stage: list[tuple] = []
    with conn:
        for edge_type, label in dropped:
            delete_hyper_edges(conn, edge_type, label)
        for fact in facts:
            key = (fact["edge_type"], fact["label"])
            _write_fact(conn, fact, existing.get(key), duck, stage)
        if duck:
            bulk_replace_hyper_incidences(conn, stage)
    return stats


def derive(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    apply: bool = False,
) -> dict:
    """Census + apply in one call; the printed report is the sync artifact."""
    conn = connect(db_path)
    try:
        collected = collect(conn)
        stats = apply_derivation(conn, collected["facts"], dry_run=not apply)
        print(f"event_deal: facts={stats['facts']} members={stats['members']}")
        print(
            f"  {'[dry-run]' if not apply else '[apply]'} new_edges={stats['new_edges']} "
            f"dropped_edges={len(stats['dropped_edges'])} "
            f"new_incidences={stats['new_incidences']}"
        )
        if collected["skipped"]:
            print(f"  skipped={len(collected['skipped'])} (k<3 / corpus-wide ref)")
        if collected["unresolved"]:
            print(
                f"  unresolved={len(collected['unresolved'])} "
                "(member names missing from entities — not written)"
            )
        return {**stats, **collected}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="research store path")
    parser.add_argument("--apply", action="store_true", help="write (default: dry-run)")
    args = parser.parse_args(argv)
    derive(args.db, apply=args.apply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
