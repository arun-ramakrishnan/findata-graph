---
title: "Quote edition dating — quotes.valid_from from the Chatter printed masthead"
status: executed
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: "600"
area: "helpers/graph/derive_insights.py, helpers/graph/hyper_dating.py, helpers/maintenance/date_edges.py, helpers/maintenance/backfill_quote_dates.py, helpers/maintenance/migrate_to_graph_edges.py, helpers/core/db.py, schema/duckdb/research.sql"
---

# Quote edition dating (v18)

**Follows:** `hyper_edge_dating` (graph/).

## 1. Problem

`quotes` had no date column. `created_at` is the ingest timestamp (9,182
of 9,228 rows were created 2026-11-30) and `as_of_edition` is only a
note stem, so a quote could not be placed on a timeline without
re-resolving the edition note by hand.

Each Chatter edition note prints its issue date on the first page
(`ZERODHA JUN 05, 2025`, `ZERODHA JAN 30,2026`, bare `SEP 30, 2026`).
That printed date is the edition's OWN date and applies to every quote
captured from it.

## 2. Why not the git add date

80+ Chatter notes were committed in one bulk backfill
(`5ea86511b bulk_notes: converge Chatter edition tags`, 2026-08-15), so
`git add date` returns 2026-08-15 for dated and undated notes alike. It
cannot date the corpus, and borrowing it would mislabel ~8k rows. The
git add date is therefore NOT a fallback anywhere in the dating path
(this also fixed `helpers/graph/hyper_dating.py::_edition_date`, which
had been using it).

## 3. Census (live store, read-only, 2026-12-03)

| measure | value |
|---|---|
| quote rows | 9,228 |
| distinct `as_of_edition` | 113 |
| editions resolving to a note | 113 / 113 |
| editions with a printed masthead date | 90 |
| rows datable from the printed date | 7,556 |
| rows in undated editions | 1,672 (23 notes) |

Top undated notes: `Asian_Paints_NMDC_IndiGo` 193, `TCS_IFB_Gulf_Oil`
166, `Meesho_Marico_Bajaj` 129, `Tata_Steel_LIC` 120,
`HDFC_Groww_Havells` 117, `Infosys_Adani_Power` 102. These print no
date anywhere in the body (verified by scanning the full note, not the
80-line window); a few carry only a PDF-export timestamp deep in the
body, which is NOT trusted as the issue date. They stay NULL and are
counted.

## 4. What was built

- **Schema v18** (`helpers/core/db.py`): `EXPECTED_USER_VERSION = 18`,
  `EXPECTED_SCHEMA_VERSION = "18"`; `quotes` gains `valid_from DATE`,
  `valid_to DATE`, `date_precision TEXT`, `date_source TEXT`.
- **DDL** (`helpers/maintenance/migrate_to_graph_edges.py`): the columns
  are in `QUOTES_DDL` (fresh builds) and ALTER-added by an idempotent
  column check (`QUOTES_DATE_COLUMNS`) on live stores.
- **Writer** (`helpers/graph/derive_insights.py`): `_edition_date_fields`
  resolves the edition stem to its note, parses the printed masthead over
  the full body (`date_edges.parse_issue_date(..., scan_lines=None)`),
  and returns `(valid_from, date_precision, date_source)`;
  `apply_quotes` stamps every row (an explicit `Quote.valid_from` wins)
  and the four columns joined `_QUOTE_CONTENT_COLS`, so dating churn is
  part of the stable-write diff.
- **Backfill** (`helpers/maintenance/backfill_quote_dates.py`): dry-run
  default; `--apply` ALTER-adds missing columns, stamps only rows whose
  `valid_from` is NULL (idempotent), and updates the
  `db_meta.schema_version` mirror to v18.
- **Parser** (`helpers/maintenance/date_edges.py`): `parse_issue_date`
  gained `scan_lines` (`None` = whole text) for single-note callers.
- **Teeth**: `tests/test_quote_edition_dating.py` (printed date, never
  borrows git add date, honest miss, ALTER+stamp, idempotency, dry-run) +
  updated DDL fixtures in `tests/test_derive_insights.py`,
  `tests/test_integration_derive_chain.py`,
  `tests/test_integration_derive_insights_apply.py` and
  `tests/test_research_engine_switch.py`.

## 5. Applied

`python3 helpers/maintenance/backfill_quote_dates.py --apply` on
`memory/research.duckdb` (2026-12-03):

```text
[apply] editions=113 dated=90 rows=7556 undated_rows=1672
```

A second run reports `editions=23 dated=0 rows=0 undated_rows=1672` —
idempotent. `db_meta.schema_version` is now `18`.

## 6. Acceptance

- Every quote from a dated edition carries that edition's printed date;
  an undated edition's quotes stay NULL (never guessed).
- Re-running the backfill changes nothing.
- `date_source` records where a date came from, so a future dating rule
  can be audited row by row.
