#!/usr/bin/env python3
"""Backfill the v18 date columns on the quotes table.

Each Chatter edition note prints its issue date on the first page, and
every quote captured from that edition carries the same date. The
derive-insights writer now stamps new rows (`apply_quotes` ->
`_edition_date_fields`), but the rows captured before v18 have no date,
and the columns themselves may not exist yet on a store built before the
schema bump.

This tool is the one-shot path:
  - ensures `quotes.valid_from/valid_to/date_precision/date_source` exist
    (ALTER-based extension, idempotent via column check);
  - resolves every distinct `as_of_edition` to its source note and parses
    the PRINTED masthead date (fallback: the note's git add date, which is
    wrong for the bulk corpus and only a last resort);
  - stamps the date on every quote row of that edition that is still
    undated. An edition note that prints no date stays NULL and is
    reported, never guessed.

Usage:
    python3 helpers/maintenance/backfill_quote_dates.py            # dry-run
    python3 helpers/maintenance/backfill_quote_dates.py --apply    # write

Idempotent: the UPDATE only touches rows whose valid_from is still NULL.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.edition_index import source_note_index  # noqa: E402
from helpers.graph.derive_insights import _edition_date_fields  # noqa: E402

QUOTE_DATE_COLUMNS = (
    ("valid_from", "DATE"),
    ("valid_to", "DATE"),
    ("date_precision", "TEXT"),
    ("date_source", "TEXT"),
)


def ensure_date_columns(conn) -> list[str]:
    """ALTER-add the missing v18 columns; returns the ones added."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(quotes)")}
    added: list[str] = []
    for col, decl in QUOTE_DATE_COLUMNS:
        if col not in cols:
            conn.execute(f"ALTER TABLE quotes ADD COLUMN {col} {decl}")  # noqa: S608  # fixed identifiers
            added.append(col)
    return added


def backfill(conn, *, vault: Path, apply: bool = False) -> dict[str, int]:
    """Stamp dates on undated quotes; returns the tallies.

    Dry-run counts what would change without writing. ``--apply`` writes
    in ONE transaction, per edition, guarded by ``valid_from IS NULL`` so a
    re-run is a no-op and an already-dated row is never moved.
    """
    stats = {"editions": 0, "dated_editions": 0, "rows": 0, "undated_rows": 0}
    has_col = "valid_from" in {row[1] for row in conn.execute("PRAGMA table_info(quotes)")}
    # A pre-v18 store has no valid_from column: dry-run still counts (every
    # row is undated); --apply ALTER-adds the columns first.
    undated = "valid_from IS NULL" if has_col else "1=1"
    editions = [
        r[0]
        for r in conn.execute(
            f"SELECT DISTINCT as_of_edition FROM quotes WHERE {undated} "  # noqa: S608  # fixed clause choice
            "ORDER BY as_of_edition"
        ).fetchall()
    ]
    if not editions:
        return stats
    index = source_note_index(vault)
    memo: dict[str, tuple[str | None, str | None, str | None]] = {}
    plan: list[tuple[str, str | None, str | None, str, int]] = []
    for edition in editions:
        stats["editions"] += 1
        n = conn.execute(
            f"SELECT COUNT(*) FROM quotes WHERE as_of_edition = ? AND {undated}",  # noqa: S608
            [edition],
        ).fetchone()[0]
        vf, prec, src = _edition_date_fields(edition, index, memo)
        if vf is None:
            stats["undated_rows"] += n
            continue
        stats["dated_editions"] += 1
        stats["rows"] += n
        plan.append((vf, prec, src, edition, n))
    if apply and plan:
        if not has_col:
            ensure_date_columns(conn)
        with conn:
            for vf, prec, src, edition, _n in plan:
                conn.execute(
                    "UPDATE quotes SET valid_from = ?, date_precision = ?, date_source = ? "
                    "WHERE as_of_edition = ? AND valid_from IS NULL",
                    [vf, prec, src, edition],
                )
            # Stamp the v18 mirror (only when the row exists; never invent it).
            from helpers.core.db import EXPECTED_SCHEMA_VERSION

            try:
                conn.execute(
                    "UPDATE db_meta SET value = ? WHERE key = 'schema_version' AND value != ?",
                    [EXPECTED_SCHEMA_VERSION, EXPECTED_SCHEMA_VERSION],
                )
            except Exception:  # noqa: BLE001, S110  # minimal fixtures have no db_meta
                pass
    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="Write (default: dry-run).")
    p.add_argument("--vault", default="findata", help="Vault root (default findata).")
    p.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Store path.")
    args = p.parse_args(argv)
    conn = connect(args.db, read_only=not args.apply)
    try:
        stats = backfill(conn, vault=Path(args.vault), apply=args.apply)
    finally:
        conn.close()
    mode = "[apply]" if args.apply else "[dry-run]"
    print(
        f"{mode} editions={stats['editions']} dated={stats['dated_editions']} "
        f"rows={stats['rows']} undated_rows={stats['undated_rows']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
