#!/usr/bin/env python3
"""Edition pair-presence + newsletter completeness check (proposal
overlap_duplicates_and_pair_presence S2/S3).

The recurring operator ask, wired: "does any edition pair tickers
A+B?" — the newsletter-triage question (convo opencode
ses_f70a5d9adffeG4D9m4Qa5zRRFs, 2026-09-17: a Reports/ PDF is
unprocessed when no edition contains its ticker set). Reads the live
edition family through hyper_arrow; report-only; exit codes script the
answer (0 = paired/processed, 1 = absent).

Usage:
    python3 helpers/research/edition_pair_check.py --entities 'HDFC Bank,ICICI Bank'
    python3 helpers/research/edition_pair_check.py --pairs-file pairs.csv
    python3 helpers/research/edition_pair_check.py --completeness
    python3 helpers/research/edition_pair_check.py --completeness --reports-dir Reports
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from helpers.core.edition_index import norm_key  # noqa: E402
from helpers.graph import hyper_arrow as ha  # noqa: E402


def _label_key(label: str) -> str:
    """norm_key of the label minus its '<edge_type>:' prefix (the
    incidence_dict key shape)."""
    rest = label.split(":", 1)[1] if ":" in label else label
    return norm_key(rest)


def load_editions() -> dict[str, set[str]]:
    """label -> member set, straight from the live store. No guards: a
    pair-presence lookup wants every edition, singletons included."""
    tbl = ha.load_incidence_arrow(["edition"])
    return {label: set(members) for label, members in ha.incidence_dict(tbl).items()}


def pair_editions(entities: list[str], editions: dict[str, set[str]]) -> list[str]:
    """Labels of editions whose member set contains EVERY named entity."""
    want = {e for e in entities if e}
    if not want:
        return []
    return sorted(label for label, members in editions.items() if want <= members)


def missing_entities(entities: list[str], editions: dict[str, set[str]]) -> list[str]:
    """Named entities that are a member of no edition (typo guard)."""
    universe = {m for members in editions.values() for m in members}
    return sorted({e for e in entities if e and e not in universe})


def parse_pdf_tokens(stem: str) -> list[str]:
    """'KEI_Ind_Cochin_Ship' -> ['KEI', 'Ind', 'Cochin', 'Ship'].
    Digit-only tokens are dropped (years / volume numbers, not tickers)."""
    return [t for t in stem.split("_") if t and not t.isdigit()]


def resolve_token(token: str, names: list[str]) -> dict[str, Any]:
    """One filename token -> entity: exact (case-fold) match, else a
    UNIQUE substring match; ambiguous and unresolved are REPORTED, never
    guessed (proposal §Risks)."""
    exact = [n for n in names if n.casefold() == token.casefold()]
    if len(exact) == 1:
        return {"token": token, "status": "exact", "entity": exact[0]}
    if len(exact) > 1:
        return {"token": token, "status": "ambiguous", "candidates": exact}
    sub = [n for n in names if token.casefold() in n.casefold()]
    if len(sub) == 1:
        return {"token": token, "status": "substring", "entity": sub[0]}
    if len(sub) > 1:
        return {"token": token, "status": "ambiguous", "candidates": sorted(sub)[:5]}
    return {"token": token, "status": "unresolved"}


def pdf_verdict(
    stem: str, editions: dict[str, set[str]], *, resolver=resolve_token
) -> dict[str, Any]:
    """One Reports/ PDF -> processed / unprocessed / unresolvable.
    Processed iff some edition contains EVERY resolved token's entity;
    any ambiguous/unresolved token degrades to 'unresolvable'."""
    tokens = parse_pdf_tokens(stem)
    # tier 0: a verbatim edition for this filename (norm-key equal) answers
    # the triage question without any token heuristics (measured 2026-11-30:
    # most Reports/ stems name their edition verbatim)
    label_hits = sorted(lbl for lbl in editions if _label_key(lbl) == norm_key(stem))
    if label_hits:
        return {
            "pdf": stem,
            "tokens": tokens,
            "resolutions": [],
            "verdict": "processed",
            "editions": label_hits,
            "matched_by": "label",
        }
    names = sorted({m for members in editions.values() for m in members})
    resolutions = [resolver(t, names) for t in tokens]
    out: dict[str, Any] = {
        "pdf": stem,
        "tokens": tokens,
        "resolutions": resolutions,
    }
    if any(r["status"] in ("ambiguous", "unresolved") for r in resolutions):
        out["verdict"] = "unresolvable"
        return out
    resolved = [r["entity"] for r in resolutions]
    hits = pair_editions(resolved, editions)
    out["verdict"] = "processed" if hits else "unprocessed"
    out["editions"] = hits
    return out


def _print_pair_verdict(ents: list[str], hits: list[str], editions: dict[str, set[str]]) -> None:
    if hits:
        print(f"{len(hits)} edition(s) pair {ents}:")
        for lbl in hits:
            print(f"  {lbl} (n={len(editions[lbl])})")
    else:
        print(f"no edition pairs {ents}")


def _run_entities_mode(entity_arg: str, editions: dict[str, set[str]]) -> int:
    """--entities: report editions containing ALL named entities."""
    ents = [e.strip() for e in entity_arg.split(",") if e.strip()]
    missing = missing_entities(ents, editions)
    if missing:
        print(f"unmatched entities (member of no edition): {missing}", file=sys.stderr)
    hits = pair_editions(ents, editions)
    _print_pair_verdict(ents, hits, editions)
    return 0 if hits else 1


def _run_pairs_file_mode(path: str, editions: dict[str, set[str]]) -> int:
    """--pairs-file: per-row PAIRED/ABSENT verdict; rc 1 when any pair is absent."""
    import csv

    with Path(path).open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if rows and [c.strip().lower() for c in rows[0]][:2] == ["entity1", "entity2"]:
        rows = rows[1:]
    rc = 0
    for row in rows:
        ents = [c.strip() for c in row[:2] if c.strip()]
        if len(ents) < 2:
            continue
        hits = pair_editions(ents, editions)
        print(f"{ents}: {'PAIRED' if hits else 'ABSENT'}" + (f" -> {hits}" if hits else ""))
        if not hits:
            rc = 1
    return rc


def _run_completeness_mode(reports_dir: str, editions: dict[str, set[str]]) -> int:
    """--completeness: Reports/ PDFs vs editions, one verdict line per PDF."""
    reports = Path(reports_dir)
    if not reports.is_dir():
        print(f"reports dir not found: {reports}", file=sys.stderr)
        return 2
    pdfs = sorted(p.stem for p in reports.glob("*.pdf"))
    if not pdfs:
        print(f"no PDFs under {reports}")
        return 0
    processed = 0
    for stem in pdfs:
        v = pdf_verdict(stem, editions)
        parts = []
        for r in v["resolutions"]:
            part = f"{r['token']}:{r['status']}"
            if r.get("entity"):
                part += f"->{r['entity']}"
            parts.append(part)
        line = f"{v['pdf']}: {v['verdict']} [{'; '.join(parts)}]"
        if v.get("editions"):
            line += f" -> {v['editions']}"
        print(line)
        if v["verdict"] == "processed":
            processed += 1
    print(f"\n{processed}/{len(pdfs)} processed")
    return 0


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--entities",
        help="comma list of entity names; report editions containing ALL",
    )
    ap.add_argument(
        "--pairs-file",
        metavar="PATH",
        help="CSV (entity1,entity2 header optional); per-pair PAIRED/ABSENT verdict",
    )
    ap.add_argument(
        "--completeness",
        action="store_true",
        help="list Reports/ PDFs vs editions (S3 completeness check)",
    )
    ap.add_argument(
        "--reports-dir",
        default="Reports",
        help="PDF directory for --completeness (default: Reports/)",
    )
    args = ap.parse_args(argv)
    if not (args.entities or args.pairs_file or args.completeness):
        ap.error("one of --entities / --pairs-file / --completeness is required")

    editions = load_editions()

    if args.entities:
        return _run_entities_mode(args.entities, editions)

    if args.pairs_file:
        return _run_pairs_file_mode(args.pairs_file, editions)

    return _run_completeness_mode(args.reports_dir, editions)


if __name__ == "__main__":
    raise SystemExit(_cli())
