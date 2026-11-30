#!/usr/bin/env python3
"""Re-attribute catch-all quotes to the entities their sections name.

Parse-time quote capture routes quotes to catch-all entities when the
section heading does not resolve to a stored entity at capture time: the
'Quotes' catch-all (no resolvable entity) and sector catch-alls such as
'Media_Entertainment' (bare heading). When the operator later creates the
entity the section names (stage-2 confirm path, 2026-11-30 Disney/Xiaomi/
Medtronic arc), the captured quotes stay under the catch-all forever and
the real entity's weights/counts under-count.

This tool closes that gap for ONE edition: it maps each catch-all quote's
source_ref line to the nearest edition-note section heading (capture-time
line numbers can drift from the live note by a couple of lines when the
markdown is rewritten, so an exact match is not required - a UNIQUE
heading within a 3-line window wins), resolves the heading to a stored
entity via parse_newsletter's own canonicalisation (the raw heading and
the suffix-stripped canonical, each tried as casefold name and
normalized_name), and rewrites quotes.entity. A sector catch-all banner
(like '# Media & Entertainment' directly above '### The Walt Disney
Company') never wins over a company-resolving heading in the same window.
Quotes already attributed to a company entity are never touched;
ambiguous or unresolved headings are reported, never guessed.

Dry-run by default; --apply writes. After applying, converge downstream:

    python3 helpers/graph/derive_hyperedges.py --families edition --apply
    python3 helpers/graph/derive_insights.py --apply        # sentinel blocks
    make quack-stop && make graph-rebuild && make quack-start
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from helpers.core.db import connect  # noqa: E402
from helpers.core.parse_newsletter import (  # noqa: E402
    _SUFFIX2_RE,
    _WS_RE,
    normalize_name,
)

QUOTES_CATCH_ALL = "Quotes"
HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.MULTILINE)
LINE_WINDOW = 3  # capture-time line drift tolerance (measured: 0 and 2)
_SUFFIX_STRIP_RE = re.compile(
    r"\b(Limited|Ltd|Incorporated|Inc|Corporation|Corp|Company|Co)\b",
    re.IGNORECASE,
)


def canonical_heading(heading: str) -> str:
    """Canonical short name of a section heading, mirroring extract_companies."""
    name = heading.split("|")[0].strip()
    name = _WS_RE.sub(" ", name).strip()
    canonical = _SUFFIX_STRIP_RE.sub("", name)
    canonical = _SUFFIX2_RE.sub("", canonical).strip()
    return _WS_RE.sub(" ", canonical).strip()


def note_headings(note_text: str) -> list[tuple[int, str]]:
    """(1-based line number, heading text) for every markdown heading."""
    offsets = [i for i, ch in enumerate(note_text) if ch == "\n"]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(offsets, pos) + 1

    return [(line_of(m.start()), m.group(2).strip()) for m in HEADING_RE.finditer(note_text)]


def map_lines_to_headings(
    headings: list[tuple[int, str]], lines: set[int]
) -> dict[int, list[tuple[int, str]]]:
    """Each capture line -> window headings ordered nearest-first (may be empty).

    The capture anchor is often the heading itself (a section banner like
    '# Media & Entertainment'); the company section the quotes belong to can
    sit a couple of lines below, so the caller resolves nearest-first and
    prefers a company-resolving heading over a sector catch-all anchor.
    """
    out: dict[int, list[tuple[int, str]]] = {}
    for line in sorted(lines):
        near = sorted(
            (abs(line - hl), hl, h) for hl, h in headings if abs(line - hl) <= LINE_WINDOW
        )
        out[line] = [(hl, h) for _, hl, h in near]
    return out


def resolve_entity(conn, heading: str) -> str | None:
    """Stored entity matching the heading: raw + suffix-stripped canonical,
    each tried as casefold name then normalized_name. None when unresolved."""
    raw = _WS_RE.sub(" ", heading.split("|")[0].strip()).strip()
    canonical = canonical_heading(heading)
    candidates = [raw] if raw == canonical else [raw, canonical]
    for cand in candidates:
        if not cand or len(cand) < 3:
            continue
        row = conn.execute(
            "SELECT name FROM entities WHERE lower(name) = ? LIMIT 1",
            [cand.casefold()],
        ).fetchone()
        if row:
            return row[0]
        norm = normalize_name(cand)
        if norm:
            row = conn.execute(
                "SELECT name FROM entities WHERE normalized_name = ? LIMIT 1", [norm]
            ).fetchone()
            if row:
                return row[0]
    return None


def _is_company(conn, entity: str) -> bool:
    row = conn.execute(
        "SELECT entity_type FROM entities WHERE name = ? LIMIT 1", [entity]
    ).fetchone()
    return bool(row) and row[0] == "company"


def _resolve_cached(conn, cache: dict[int, str | None], hl: int, heading: str) -> str | None:
    """resolve_entity memoised per heading line for one plan() run."""
    if hl not in cache:
        cache[hl] = resolve_entity(conn, heading)
    return cache[hl]


def _capture_lines(rows: list[tuple]) -> set[int]:
    """Line numbers embedded in this edition's quote source_refs."""
    return {int(r[2].rsplit(":", 1)[1]) for r in rows if r[2].rsplit(":", 1)[1].isdigit()}


def _nearest_company_heading(
    conn, cands: list[tuple[int, str]], line: int, cache: dict[int, str | None]
) -> tuple[int, str, bool] | None:
    """Nearest window heading that resolves to a stored company.

    Returns (heading_line, heading_text, tie); tie marks two equidistant
    nearest company headings - the caller must never guess between them.
    None when no window heading resolves to a company.
    """
    dists = [
        (abs(line - hl), hl, h)
        for hl, h in cands
        if (rr := _resolve_cached(conn, cache, hl, h)) is not None and _is_company(conn, rr)
    ]
    if not dists:
        return None
    nearest = min(d for d, _, _ in dists)
    at_nearest = [e for e in dists if e[0] == nearest]
    return at_nearest[0][1], at_nearest[0][2], len(at_nearest) > 1


def plan(conn, *, edition: str, note_path: Path) -> tuple[list[dict], list[dict], list[dict]]:
    """(moves, unresolved, left_in_place) for one edition's catch-all quotes."""
    headings = note_headings(note_path.read_text(encoding="utf-8"))
    rows = conn.execute(
        "SELECT id, entity, source_ref FROM quotes WHERE as_of_edition = ? AND source_ref LIKE ?",
        [edition, f"derive:quotes:{edition}:%"],
    ).fetchall()
    line_map = map_lines_to_headings(headings, _capture_lines(rows))
    heading_entity: dict[int, str | None] = {}

    moves: list[dict] = []
    unresolved: list[dict] = []
    left: list[dict] = []
    for qid, entity, source_ref in rows:
        tail = source_ref.rsplit(":", 1)[1]
        line = int(tail) if tail.isdigit() else None
        if line is None:
            unresolved.append(
                {
                    "id": qid,
                    "entity": entity,
                    "reason": f"source_ref carries no line: {source_ref}",
                }
            )
            continue
        cands = line_map.get(line, [])
        if not cands:
            unresolved.append(
                {
                    "id": qid,
                    "entity": entity,
                    "reason": f"no unique section for source_ref {source_ref}",
                }
            )
            continue
        anchor_hl, anchor_heading = cands[0]
        target = _resolve_cached(conn, heading_entity, anchor_hl, anchor_heading)
        if target is None or not _is_company(conn, target):
            # anchor is a sector catch-all banner or unresolved: prefer the
            # nearest heading within the window that resolves to a company
            nearest = _nearest_company_heading(conn, cands, line, heading_entity)
            if nearest is not None:
                hl, heading, tie = nearest
                if tie:
                    unresolved.append(
                        {
                            "id": qid,
                            "entity": entity,
                            "reason": "two equidistant company headings - never guess",
                        }
                    )
                    continue
                target = _resolve_cached(conn, heading_entity, hl, heading)
        if target is None:
            unresolved.append(
                {
                    "id": qid,
                    "entity": entity,
                    "reason": f"heading '{anchor_heading}' resolves to no stored entity",
                }
            )
            continue
        if entity == target:
            continue  # already correct
        if _is_company(conn, entity):
            left.append({"id": qid, "entity": entity, "heading": anchor_heading})
            continue  # attributed to a real company - never touch
        moves.append(
            {"id": qid, "from": entity, "to": target, "line": line, "heading": anchor_heading}
        )
    return moves, unresolved, left


def apply_moves(conn, moves: list[dict], *, dry_run: bool) -> int:
    if dry_run:
        return 0
    with conn:
        for m in moves:
            row = conn.execute("SELECT properties FROM quotes WHERE id = ?", [m["id"]]).fetchone()
            props = {}
            if row and row[0]:
                try:
                    props = json.loads(row[0])
                except TypeError, ValueError:
                    props = {}
            if not isinstance(props, dict):
                props = {}
            # S21 provenance convention (backfill_quotes_attribution.py:27):
            # every applied row records the original entity + the stage name.
            props["reattributed_from"] = m["from"]
            props["reattribution_stage"] = "edition_heading_window"
            conn.execute(
                "UPDATE quotes SET entity = ?, properties = ? WHERE id = ?",
                [m["to"], json.dumps(props), m["id"]],
            )
    return len(moves)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--edition", required=True, help="as_of_edition value, e.g. SpaceX_Nvidia_Tesla"
    )
    ap.add_argument(
        "--note",
        type=Path,
        default=None,
        help="edition markdown (default findata/The_Chatter/<edition>.md)",
    )
    ap.add_argument("--apply", action="store_true", help="write (default dry-run)")
    args = ap.parse_args(argv)

    note_path = args.note or (_PROJECT_ROOT / "findata" / "The_Chatter" / f"{args.edition}.md")
    if not note_path.exists():
        print(f"edition note not found: {note_path}", file=sys.stderr)
        return 2
    conn = connect()
    moves, unresolved, left = plan(conn, edition=args.edition, note_path=note_path)
    by_target: dict[str, int] = {}
    for m in moves:
        by_target[m["to"]] = by_target.get(m["to"], 0) + 1
    print(f"re-attribution plan: {len(moves)} quote(s) over {len(by_target)} target(s)")
    for target, n in sorted(by_target.items()):
        print(f"  -> {target}: {n}")
    for u in unresolved:
        print(f"  ? id={u['id']} entity={u['entity']}: {u['reason']}")
    for lv in left:
        print(f"  = id={lv['id']} stays under '{lv['entity']}' ({lv['heading']})")
    if args.apply:
        n = apply_moves(conn, moves, dry_run=False)
        print(f"APPLY: moved {n} quote(s)")
        print("next: python3 helpers/graph/derive_hyperedges.py --families edition --apply")
    else:
        print("DRY-RUN (use --apply to write)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
