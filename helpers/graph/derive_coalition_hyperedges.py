#!/usr/bin/env python3
"""Derive the ``promoter_coalition`` hyperedge family (expanded_edge_followon S1).

A promoter coalition is an n-ary fact the dyadic graph cannot hold: the set
of companies gathered around one company through the typed control/role
dyads (``promoted_by``, ``controlled_by_kmp``, ``associate_of``) plus
``same_group``. The trial (T2, ``bench_data/expanded_edge_trials/
t2_coalition_sets.json``) built per-company 1-hop candidate sets over those
dyads, folded aliases via ``fold_registry``, and measured only 59/6,876
(0.86%) reproducing an existing ``group`` set at Jaccard >= 0.9 (mean
0.157) — genuinely new structure, not a ``group`` re-skin.

This lane OWNS the family outright, so ``--apply`` replaces it wholesale —
sets the dyads no longer support are dropped (shrinkage converges). The
dyadic graph is untouched: no ``graph_edges`` row is written, created, or
removed here. Member names must already exist in ``entities`` — this lane
does not mint companies; an unresolved name is reported, not written.

Member roles (new_areas_sweep S12, 2026-12-11): the incidence role
carries the gathering relation with documented precedence
(``promoted_by`` → ``promoter``, ``controlled_by_kmp`` →
``kmp_controller``, ``associate_of`` → ``associate``, ``same_group`` →
``group_peer`` — ``COALITION_ROLE_PRECEDENCE`` in
``hyperedge_types``); every relation that gathered a member stays in
its ``properties.relations`` list, so no information is lost.

Provenance: source_ref ``derive:coalition_hyperedges`` maps to the
``derive_coalition_hyperedges`` agent. Dry-run is the default;
``--apply`` writes inside one transaction.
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
from helpers.graph.hyperedge_types import (  # noqa: E402
    COALITION_ROLE_PRECEDENCE,
    PROMOTER_COALITION_TYPE,
)
from helpers.graph.incidence_batch import (  # noqa: E402
    bulk_replace_hyper_incidences,
    delete_hyper_edges,
)
from helpers.core.vec_search import _is_duckdb_conn  # noqa: E402

COALITION_TYPE = PROMOTER_COALITION_TYPE
SOURCE_REF = "derive:coalition_hyperedges"
AGENT_ID = "derive_coalition_hyperedges"
AGENT_NAME = "derive_coalition_hyperedges (expanded_edge_followon S1)"
AGENT_SCRIPT = "helpers/graph/derive_coalition_hyperedges.py"
AGENT_VERSION = "typed-roles"
AGENT_AS_OF = "2026-12-11"
SOURCE_TIER = "derive"

ROLE_TYPES = ("promoted_by", "controlled_by_kmp", "associate_of", "same_group")


def _coalition_label(members: list[str], anchor: str) -> str:
    """Stable label: ``coalition:<12-hex>`` over the anchor and sorted members.

    The member set alone is NOT unique: many companies sit in the same
    1-hop set (346 of 5,927 live labels collided, one 65 times), and the
    SQLite restore axis enforces ``UNIQUE(edge_type, label)``. The anchor
    makes the label a key of the fact.
    """
    digest = hashlib.sha256("\n".join([anchor, *sorted(members)]).encode("utf-8")).hexdigest()[:12]
    return f"coalition:{digest}"


def _type_members(
    company: str, members: list[str], gathered: dict[str, set[str]], skipped: list[dict]
) -> list[tuple[str, str, list[str]]] | None:
    """``(member, role, relations)`` per member, role typed by
    ``COALITION_ROLE_PRECEDENCE``; None (after recording the skip) when a
    member arrives through no known gathering relation."""
    typed: list[tuple[str, str, list[str]]] = []
    for m in members:
        rels = sorted(gathered[m])
        role = next((r for d, r in COALITION_ROLE_PRECEDENCE if d in gathered[m]), None)
        if role is None:
            # Defensive: every member arrives through one of the four
            # dyad types, so this is unreachable today — skip loudly
            # rather than mint a fact with a role the vocabulary
            # (and the integrity gate) does not know.
            skipped.append(
                {"company": company, "member": m, "reason": "no known gathering relation"}
            )
            return None
        typed.append((m, role, rels))
    return typed


def collect(conn) -> dict:
    """Dyads -> coalition sets, plus the skip/unresolved reasons.

    Returns ``{"facts": [...], "skipped": [...], "unresolved": [...]}``.
    ``facts`` entries carry ``edge_type``, ``label``, ``members``
    (``(name, role)`` pairs, role typed by ``COALITION_ROLE_PRECEDENCE``)
    and ``properties`` (each member keeps every gathering relation in
    ``relations`` — the incidence role is only the strongest one).
    """
    known = {name for (name,) in conn.execute("SELECT name FROM entities")}
    try:
        folds = fold_registry()
    except Exception:  # noqa: BLE001 — fold file absent on a fresh tree
        folds = {}

    def canon(name: str) -> str:
        return folds.get(name_key(name), name)

    rows = conn.execute(
        "SELECT source, target, edge_type FROM graph_edges WHERE edge_type IN "
        "('promoted_by','controlled_by_kmp','associate_of','same_group')"
    ).fetchall()
    cand: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for src, tgt, et in rows:
        cand[src][tgt].add(et)
        cand[tgt][src].add(et)

    facts: list[dict] = []
    skipped: list[dict] = []
    unresolved: list[dict] = []
    for company, neighbours in cand.items():
        anchor = canon(company)
        gathered: dict[str, set[str]] = defaultdict(set)
        for m, ets in neighbours.items():
            cm = canon(m)
            if cm != anchor:
                gathered[cm].update(ets)
        members = sorted(gathered)
        if len(members) < 2:
            skipped.append({"company": company, "reason": "fewer than 2 members"})
            continue
        missing = [m for m in members if m not in known]
        if missing:
            unresolved.append({"company": company, "names": missing})
            continue
        typed = _type_members(company, members, gathered, skipped)
        if typed is None:
            continue
        props = {
            "n_members": len(members),
            "members": [{"name": m, "role": role, "relations": rels} for m, role, rels in typed],
            "anchor": canon(company),
            "dyad_types": sorted({et for s, t, et in rows if s == company or t == company}),
        }
        facts.append(
            {
                "edge_type": COALITION_TYPE,
                "label": _coalition_label(members, canon(company)),
                "members": [(m, role) for m, role, _rels in typed],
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
        (COALITION_TYPE,),
    ).fetchall():
        existing[(edge_type, label)] = int(eid)
    stats, dropped = _diff_stats(conn, existing, facts)
    if dry_run:
        return stats
    if not facts and not dropped:
        # No-op runs must be true no-ops: registering the agent row on an
        # empty apply would dirty the DB (and trip the ontology gate's
        # provenance questions) without producing anything.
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
        print(f"promoter_coalition: facts={stats['facts']} members={stats['members']}")
        print(
            f"  {'[dry-run]' if not apply else '[apply]'} new_edges={stats['new_edges']} "
            f"dropped_edges={len(stats['dropped_edges'])} "
            f"new_incidences={stats['new_incidences']}"
        )
        if collected["skipped"]:
            print(f"  skipped={len(collected['skipped'])} (fewer than 2 members)")
        if collected["unresolved"]:
            print(
                f"  unresolved={len(collected['unresolved'])} "
                "(member names missing from entities — not written)"
            )
            for item in collected["unresolved"][:10]:
                print(f"    - {item['company']}: {', '.join(item['names'][:5])}")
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
