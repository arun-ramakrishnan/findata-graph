"""Quote edition dating (v18) + the hyper_dating printed-masthead source.

The Chatter note prints its issue date on the first page; every quote
from that edition carries it. These tests pin:
  - `_edition_date_fields`: printed date first, git add date fallback,
    undated stays undated (never guessed);
  - `backfill_quote_dates`: ALTER-adds the columns, stamps only undated
    rows, idempotent, reports undated editions.
"""

from __future__ import annotations

import sqlite3

from helpers.graph import derive_insights as di
from helpers.maintenance import backfill_quote_dates as bqd


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.execute(
        "CREATE TABLE quotes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT, quote_text TEXT, "
        "as_of_edition TEXT, source_ref TEXT, properties TEXT)"
    )
    return c


def _vault(tmp_path, dates: dict[str, str]):
    chatter = tmp_path / "findata" / "The_Chatter"
    chatter.mkdir(parents=True)
    for stem, masthead in dates.items():
        body = f"# {stem.replace('_', ' ')}\n\n" + (f"{masthead}\n\n" if masthead else "")
        (chatter / f"{stem}.md").write_text(body + "body\n", encoding="utf-8")
    return tmp_path / "findata"


def test_edition_date_fields_uses_printed_date(tmp_path):
    vault = _vault(tmp_path, {"Threads_in_the_Data": "ZERODHA MAR 27,2026"})
    got = di._edition_date_fields("Threads in the Data", di.source_note_index(vault), {})
    assert got == ("2026-03-27", "day", "printed_issue_date")


def test_edition_date_fields_never_borrows_git_add_date(tmp_path):
    """80+ notes share one backfill commit: an undated note stays undated."""
    vault = _vault(tmp_path, {"Undated_Edition": ""})
    got = di._edition_date_fields("Undated Edition", di.source_note_index(vault), {})
    assert got == (None, None, None)


def test_edition_date_fields_honest_miss(tmp_path):
    vault = _vault(tmp_path, {})
    assert di._edition_date_fields("Missing Edition", di.source_note_index(vault), {}) == (
        None,
        None,
        None,
    )
    assert di._edition_date_fields(None, {}, {}) == (None, None, None)


def test_backfill_adds_columns_and_stamps_only_undated_rows(tmp_path, monkeypatch):
    vault = _vault(
        tmp_path,
        {"Threads_in_the_Data": "ZERODHA MAR 27,2026", "Undated_Edition": ""},
    )
    c = _conn()
    c.executemany(
        "INSERT INTO quotes (entity, quote_text, as_of_edition, source_ref) VALUES (?,?,?,?)",
        [
            ("Marico", "q1", "Threads in the Data", "r1"),
            ("Marico", "q2", "Threads in the Data", "r2"),
            ("DLF", "q3", "Undated Edition", "r3"),
        ],
    )
    added = bqd.ensure_date_columns(c)
    assert set(added) == {"valid_from", "valid_to", "date_precision", "date_source"}
    stats = bqd.backfill(c, vault=vault, apply=True)
    assert stats == {"editions": 2, "dated_editions": 1, "rows": 2, "undated_rows": 1}
    rows = c.execute(
        "SELECT quote_text, valid_from, date_precision, date_source FROM quotes ORDER BY id"
    ).fetchall()
    assert rows[0] == ("q1", "2026-03-27", "day", "printed_issue_date")
    assert rows[1] == ("q2", "2026-03-27", "day", "printed_issue_date")
    assert rows[2] == ("q3", None, None, None)  # never guessed
    # idempotent: a second pass has nothing undated to touch
    assert bqd.backfill(c, vault=vault, apply=True)["rows"] == 0


def test_backfill_dry_run_writes_nothing(tmp_path, monkeypatch):
    vault = _vault(tmp_path, {"Threads_in_the_Data": "ZERODHA MAR 27,2026"})
    c = _conn()
    bqd.ensure_date_columns(c)
    c.execute(
        "INSERT INTO quotes (entity, quote_text, as_of_edition, source_ref) VALUES (?,?,?,?)",
        ("Marico", "q1", "Threads in the Data", "r1"),
    )
    stats = bqd.backfill(c, vault=vault, apply=False)
    assert stats["rows"] == 1
    assert c.execute("SELECT valid_from FROM quotes").fetchone()[0] is None
