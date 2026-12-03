#!/usr/bin/env python3
"""Dating source map for the prediction-grade hyperedge families.

Why this exists: `hyper_edges.valid_from` is populated on only 1 of 926
edges across the five target families (census 2026-12-03, live store), so
the temporal split in the predict bank has almost nothing to hold out.
`derive_hyperedges.py` already computes `valid_from` facets, but its
restamp path SKIPS the UPDATE when the edge has incidences
(`derive_hyperedges.py:2054-2075`, "referenced by incidences") — every
target family has incidences, so a backfill needs its own dating path.

This module is the DATING SOURCE MAP only (proposal S1 of
`doc/improvements/archive/graph/hyper_edge_dating.md`): for each family, an
ordered list of sources with a fallback, resolved read-only against the
live store. Nothing here writes.

Precision contract: a date is stored as the first instant the source
justifies (year → YYYY-01-01, month → YYYY-MM-01, exact day → the day),
and the precision is reported beside it, mirroring `events.date_precision`
(D-O2: `events` remains the canonical temporal spine). An undated source
leaves the edge NULL and is reported with its reason, never guessed.

Family → ordered sources (first hit wins):

- ``edition``      label → source note → its printed masthead issue date;
                   fallback the note's git add date, then
                   ``quotes.as_of_edition`` → the same note index.
- ``event``        ``events.event_date`` (precision preserved); fallback
                   ``events.as_of_edition`` → the edition path.
- ``jv``           incidence member pair → ``events`` (entity,
                   counterparty_entity) pair → earliest ``event_date``.
- ``merger`` /     corporate record by edge label (``_CORPORATE_RECORD_DATES``):
  ``demerger``     the scheme's effective date from NCLT orders and exchange
                   notices. The journal (``findata/Misc/_pending_triage_
                   decisions.jsonl``) is gitignored, has no tracked history
                   and its rows carry no date field, so it is not a source.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from helpers.core import edition_index  # noqa: E402
from helpers.maintenance.date_edges import parse_issue_date  # noqa: E402

# Family → ordered source names, for the report and for docs.
SOURCE_MAP: dict[str, tuple[str, ...]] = {
    "edition": ("edition_note_printed_issue_date", "quotes_as_of_edition"),
    "event": ("events_event_date", "events_as_of_edition"),
    "jv": ("events_pair_event_date",),
    "merger": ("corporate_record_effective_date",),
    "demerger": ("corporate_record_effective_date",),
}

# Corporate-record dates for the merger/demerger hyperedges, one entry per
# edge label. The journal row carries no date and the journal is gitignored
# with no tracked history, so the date comes from the filings: NCLT scheme
# orders, exchange notices and the scheme's effective date. ``precision`` is
# always "day" (a scheme's effective date is a calendar day).
#
# Each entry: label → (ISO date, kind, evidence). ``kind`` names WHICH date
# it is, because a scheme carries several (board approval, appointed date,
# effective date, record date) and they are years apart.
_CORPORATE_RECORD_DATES: dict[str, tuple[str | None, str, str]] = {
    # LTI + Mindtree → LTIMindtree. Scheme effective 2022-11-14 (NCLT Mumbai
    # 2022-09-19, Bengaluru 2022-11-04/11-10; Form INC-28 filed with RoC
    # 2022-11-14; renamed LTIMindtree 2022-11-15; appointed date 2022-04-01).
    "LTM": ("2022-11-14", "effective_date", "NCLT scheme order + Form INC-28"),
    # Bajaj Electricals → Bajel Projects demerger. NCLT Mumbai order
    # 2023-06-08; effective date 2023-09-01; record date 2023-09-14;
    # appointed date 2022-04-01. Listed 2023-12-19.
    "Bajel Projects": (
        "2023-09-01",
        "effective_date",
        "NCLT Mumbai order 2023-06-08 + BSE notice 20230908-60",
    ),
    # Motherson Sumi Wiring India demerger (composite scheme: the Domestic
    # Wiring Harness undertaking of Motherson Sumi Systems → MSWIL plus the
    # SAMIL amalgamation). NCLT Mumbai order 2021-12-22; demerger effective
    # 2022-01-05; record date 2022-01-17; appointed date 2021-04-01; listed
    # 2022-03-28. The scheme treats 2022-01-05 as "Effective Date 1".
    "Motherson Sumi Wiring India": (
        "2022-01-05",
        "effective_date",
        "NCLT Mumbai order 2021-12-22 + company effective-date notice",
    ),
    # Devyani International + Sapphire Foods India. NOT effective as of
    # 2026-12-03 (CCI clearance 2026-10-30, NSE/BSE observation letters
    # 2026-11-30, first motion to NCLT Chandigarh 2026-12-01; target
    # completion end of FY2027). The appointed date is used for now by
    # operator direction (2026-12-03) even though it is an accounting date,
    # not the day the merger happened; revisit when the scheme takes effect.
    "merger: Devyani International + Sapphire Foods India": (
        "2026-04-01",
        "appointed_date",
        "scheme appointed date (not yet effective as of 2026-12-03)",
    ),
    # Clix Capital + Lakshmi Vilas Bank. The Clix amalgamation was only an
    # LOI (June 2020) and was abandoned after the September 2020 board
    # shake-up; LVB was amalgamated into DBS Bank India in its place,
    # effective 2020-11-27 (scheme sanctioned 2020-11-25). The date recorded
    # is the corporate event that actually happened to LVB.
    "merger: Clix Capital + Lakshmi Vilas Bank": (
        "2020-11-27",
        "effective_date",
        "LVB→DBS Bank India amalgamation (Clix deal abandoned)",
    ),
}

TARGET_FAMILIES: tuple[str, ...] = tuple(SOURCE_MAP)

_JOURNAL_PATH = "findata/Misc/_pending_triage_decisions.jsonl"
_EVENT_LABEL_RE = re.compile(r"^[^:]+:(\d+)$")


@dataclass
class Dating:
    """One edge's resolved date (or the reason it stays undated)."""

    edge_id: int
    edge_type: str
    label: str
    valid_from: date | None = None
    precision: str | None = None  # "day" | "month" | "year"
    source: str | None = None
    reason: str | None = None

    @property
    def dated(self) -> bool:
        return self.valid_from is not None


@dataclass
class DatingCensus:
    """Per-family dating outcomes, dated and undated reasons tallied."""

    rows: list[Dating] = field(default_factory=list)

    def summary(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for row in self.rows:
            fam = out.setdefault(row.edge_type, {"edges": 0, "dated": 0})
            fam["edges"] += 1
            if row.dated:
                fam["dated"] += 1
            else:
                key = f"undated:{row.reason or 'unknown'}"
                fam[key] = fam.get(key, 0) + 1
        return dict(sorted(out.items()))


def _precision_of(d: date) -> str:
    if (d.month, d.day) == (1, 1):
        return "year"
    if d.day == 1:
        return "month"
    return "day"


def _date_from_iso(value: object) -> date | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    text = str(isoformat() if isoformat else value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _edition_date(
    edition: str | None,
    index: dict[str, Path],
    memo: dict[str, Path | None],
) -> date | None:
    """A note's date: its printed masthead issue date.

    The masthead is the edition's OWN date (``date_edges.parse_issue_date``,
    scanned over the full note body here since the source is a single note).
    A note that prints no date stays undated: git add date is NOT a fallback,
    because 80+ Chatter notes share one backfill commit (2026-08-15).
    """
    if not edition:
        return None
    note = edition_index.resolve_edition_string(edition, index, memo)
    if note is None:
        return None
    try:
        printed = parse_issue_date(
            note.read_text(encoding="utf-8", errors="replace"), scan_lines=None
        )
    except OSError:
        printed = None
    return _date_from_iso(printed) if printed else None


def _as_of_edition_match(conn, label: str, strings: list[str] | None = None) -> str | None:
    """The quotes.as_of_edition string that names this edition label.

    Edition labels are note titles; as_of_edition holds the newsletter's
    own edition string. Exact first, then containment (label inside the
    string) for labels long enough to be unambiguous.
    """
    if strings is None:
        try:
            strings = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT as_of_edition FROM quotes WHERE as_of_edition IS NOT NULL"
                )
            ]
        except Exception:  # noqa: BLE001  # quotes absent on minimal fixtures
            return None
    low = (label or "").lower()
    return next((s for s in strings if s == label), None) or next(
        (s for s in strings if low and low in s.lower() and len(low) > 8), None
    )


def _prop(conn, edge_id: int, key: str):
    """One property value from hyper_edges.properties (DuckDB or SQLite)."""
    try:
        return conn.execute(
            "SELECT CAST(properties -> ? AS VARCHAR) FROM hyper_edges WHERE id = ?",
            [key, edge_id],
        ).fetchone()[0]
    except Exception:  # SQLite has no JSON operator: parse the blob
        raw = conn.execute(
            "SELECT properties FROM hyper_edges WHERE id = ?", (edge_id,)
        ).fetchone()[0]
        return json.loads(raw).get(key)


def collect(  # noqa: C901  # tiered dating-source ladder, one branch per tier
    conn,
    *,
    families: Iterable[str] = TARGET_FAMILIES,
    vault: Path = Path("findata"),
    repo_root: Path | None = None,
) -> DatingCensus:
    """Resolve one date per edge in ``families`` (read-only census)."""
    index = edition_index.source_note_index(vault)
    memo: dict[str, Path | None] = {}
    census = DatingCensus()

    events: dict[int, tuple[date | None, str | None, str | None]] = {}
    for eid, event_date, precision, as_of in conn.execute(
        "SELECT id, event_date, date_precision, as_of_edition FROM events"
    ):
        events[int(eid)] = (
            _date_from_iso(event_date),
            precision,
            as_of,
        )
    jv_pairs: dict[frozenset[str], list[date]] = {}
    for ent, counterparty, event_date in conn.execute(
        "SELECT entity, counterparty_entity, event_date FROM events WHERE event_type = 'jv'"
    ):
        if ent and counterparty:
            d = _date_from_iso(event_date)
            if d is not None:
                jv_pairs.setdefault(frozenset((ent.lower(), counterparty.lower())), []).append(d)

    wanted = set(families)
    for edge_id, edge_type, label in conn.execute(
        "SELECT id, edge_type, label FROM hyper_edges ORDER BY id"
    ):
        if edge_type not in wanted:
            continue
        row = Dating(edge_id=int(edge_id), edge_type=edge_type, label=label)
        if edge_type == "edition":
            d = _edition_date(label, index, memo)
            if d:
                row.valid_from, row.source = d, "edition_note_printed_issue_date"
            else:
                match = _as_of_edition_match(conn, label)
                d = _edition_date(match, index, memo)
                if d:
                    row.valid_from, row.source = d, "quotes_as_of_edition"
                else:
                    row.reason = "edition unresolved"
        elif edge_type == "event":
            m = _EVENT_LABEL_RE.match(label or "")
            ev = events.get(int(m.group(1))) if m else None
            if ev is None:
                row.reason = "no events row"
            elif ev[0] is not None:
                row.valid_from, row.precision = ev[0], ev[1] or _precision_of(ev[0])
                row.source = "events_event_date"
            else:
                d = _edition_date(ev[2], index, memo)
                if d:
                    row.valid_from, row.precision = d, "day"
                    row.source = "events_as_of_edition"
                else:
                    row.reason = "no event_date or as_of_edition"
        elif edge_type == "jv":
            members = [
                r[0].lower()
                for r in conn.execute(
                    "SELECT entity_name FROM hyper_incidences WHERE edge_id = ?",
                    [edge_id],
                )
            ]
            dates = jv_pairs.get(frozenset(members))
            if dates:
                row.valid_from = min(dates)
                row.precision = "day"
                row.source = "events_pair_event_date"
            else:
                row.reason = "no dated events pair"
        else:  # merger / demerger
            record = _CORPORATE_RECORD_DATES.get(label or "")
            if record and record[0]:
                iso, kind, _evidence = record
                row.valid_from, row.precision = _date_from_iso(iso), "day"
                row.source = f"corporate_record_{kind}"
            elif record:
                row.reason = record[1]
            else:
                row.reason = "no corporate record"
        if row.valid_from is not None and row.precision is None:
            row.precision = _precision_of(row.valid_from)
        census.rows.append(row)
    return census


def format_summary(summary: dict[str, dict[str, int]]) -> str:
    """One line per family: dated/edges plus the undated reasons."""
    lines = []
    for fam, counts in summary.items():
        reasons = ", ".join(
            f"{k.split(':', 1)[1]}={v}" for k, v in counts.items() if k.startswith("undated:")
        )
        line = f"{fam}: dated {counts['dated']}/{counts['edges']}"
        if reasons:
            line += f" ({reasons})"
        lines.append(line)
    return "\n".join(lines)


# Census floor (S0, 2026-12-03; re-based on the printed-date-only census):
# a family below it regressed its source map. jv/merger/demerger had no
# dated edges and no reachable source at census time, so only the two
# dated families carry a floor. Edition dropped 144 → 115 when the git
# add-date fallback was removed (80+ notes share one backfill commit).
CENSUS_FLOOR: dict[str, int] = {"edition": 110, "event": 30}


def check_floor(summary: dict[str, dict[str, int]]) -> list[str]:
    """Families below their census floor (empty = OK)."""
    return [
        f"{fam}: dated {summary[fam]['dated']} < floor {floor}"
        for fam, floor in CENSUS_FLOOR.items()
        if fam in summary and summary[fam]["dated"] < floor
    ]


def main(argv: list[str] | None = None) -> int:
    """Read-only census: per-family dated counts and undated reasons."""
    import argparse

    from helpers.core.db import DEFAULT_DB_PATH, connect

    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--family",
        action="append",
        choices=list(TARGET_FAMILIES),
        help="Limit to one family (repeatable); default all five.",
    )
    p.add_argument("--verbose", "-v", action="store_true", help="Print every edge.")
    p.add_argument("--vault", default="findata", help="Vault root (default findata).")
    p.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Store path.")
    p.add_argument(
        "--check-floor",
        action="store_true",
        help="Exit 1 when a dated family falls below its census floor (live probe).",
    )
    args = p.parse_args(argv)
    conn = connect(args.db, read_only=True)
    try:
        census = collect(
            conn,
            families=tuple(args.family) if args.family else TARGET_FAMILIES,
            vault=Path(args.vault),
        )
    finally:
        conn.close()
    summary = census.summary()
    print(format_summary(summary))
    if args.verbose:
        for row in census.rows:
            detail = row.source or row.reason or "?"
            print(f"  {row.edge_type}:{row.edge_id} {row.label} -> {row.valid_from} ({detail})")
    if args.check_floor:
        violations = check_floor(summary)
        for line in violations:
            print(f"FLOOR VIOLATION {line}")
        return 1 if violations else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
