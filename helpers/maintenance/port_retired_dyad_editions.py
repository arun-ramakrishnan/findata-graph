#!/usr/bin/env python3
"""Port retired-dyad edition memberships into co_mention_editions.

edition_title_variant_fold (2026-11-30) found 75 stale-spelling edition
hyperedges whose 237 memberships exist nowhere in the current derivation:
they were captured by the retired co_mentioned_in dyad extractor, and the
S5 newsletter staging lane (derive_co_mentions -> co_mention_editions)
never produced them, so re-home-aware convergence KEPT them (deleting a
membership is a content decision, not a dedup). This script makes them
re-derivable: each orphan member is staged under the FOLDED display title
of its edition (the space-form label the collector emits), with
source_ref 'derive:co_mentioned:retired_dyad_port'. The next
derive_hyperedges --families edition then re-homes and prunes the stale
spelling through the normal convergence path.

Labels with no resolvable title (the '<edition title>' placeholder) are
reported, never ported. Append-only (INSERT OR IGNORE); idempotent.

Usage:
    python3 helpers/maintenance/port_retired_dyad_editions.py
    python3 helpers/maintenance/port_retired_dyad_editions.py --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.graph import derive_hyperedges as dh  # noqa: E402

NEWSLETTER = "The_Chatter"  # the only newsletter the staging lane carries
SOURCE_REF = "derive:co_mentioned:retired_dyad_port"


def port_plan(conn) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Return ([(edition_title, entity_name, stored_label)], [unportable]).

    edition_title is the display label the collector will emit for the
    edition; for an edition that exists only as an underscore label the
    underscore-to-space spelling is used (that is the slug form's
    origin). Everything is derived from collect_hyperedges so the plan is
    exactly what the next derive will re-home.
    """
    hyper, _ = dh.collect_hyperedges(conn)
    wanted = hyper.get("edition", {})
    wanted_by_key: dict[str, tuple[str, set[str]]] = {}
    for label, members in wanted.items():
        wanted_by_key.setdefault(dh.edition_fold_key(label), (label, set(members)))
    stored: dict[str, set[str]] = {}
    for label, member in conn.execute(
        "SELECT h.label, i.entity_name FROM hyper_edges h "
        "JOIN hyper_incidences i ON i.edge_id = h.id "
        "WHERE h.edge_type = 'edition'"
    ):
        stored.setdefault(label, set()).add(member)
    rows: list[tuple[str, str, str]] = []
    unportable: list[str] = []
    for label in sorted(set(stored) - set(wanted)):
        target = wanted_by_key.get(dh.edition_fold_key(label))
        lost = stored[label] - target[1] if target else set(stored[label])
        if not lost:
            continue  # fully re-homed; plain convergence drops it
        if target:
            title = target[0]
        elif "_" in label and any(ch.isalnum() for ch in label):
            title = label.replace("_", " ")
        else:
            unportable.append(label)
            continue
        rows.extend((title, member, label) for member in sorted(lost))
    return rows, unportable


def port(conn, *, dry_run: bool) -> int:
    rows, unportable = port_plan(conn)
    staged = {
        (r[0], r[1])
        for r in conn.execute(
            "SELECT edition_title, entity_name FROM co_mention_editions"
        ).fetchall()
    }
    fresh = [r for r in rows if (r[0], r[1]) not in staged]
    labels = sorted({r[2] for r in rows})
    print(
        f"port plan: {len(fresh)} membership(s) over {len(labels)} stale spelling(s)"
        f" ({len(rows) - len(fresh)} already staged)"
    )
    for label in labels[:10]:
        n = sum(1 for r in fresh if r[2] == label)
        if n:
            title = next(r[0] for r in rows if r[2] == label)
            print(f"  {label!r} -> {title!r}: {n}")
    if len(labels) > 10:
        print(f"  ... {len(labels) - 10} more")
    if unportable:
        print(f"not portable (no resolvable title): {unportable}")
    if dry_run or not fresh:
        return 0
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO co_mention_editions "
            "(edition_title, entity_name, newsletter, source_ref) "
            "VALUES (?, ?, ?, ?)",
            [(t, m, NEWSLETTER, SOURCE_REF) for t, m, _ in fresh],
        )
    after = conn.execute(
        "SELECT COUNT(*) FROM co_mention_editions WHERE source_ref = ?", (SOURCE_REF,)
    ).fetchone()[0]
    print(f"APPLY: staged {after} ported membership(s) under {SOURCE_REF}")
    print("next: python3 helpers/graph/derive_hyperedges.py --families edition --apply")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--apply", action="store_true", help="write staging rows (default: plan only)")
    args = p.parse_args(argv)
    conn = connect()
    try:
        return port(conn, dry_run=not args.apply)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
