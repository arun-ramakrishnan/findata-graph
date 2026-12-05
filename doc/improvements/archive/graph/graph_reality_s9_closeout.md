---
title: "Graph reality S9 close-out — typed DATE for parsed source columns, full-universe centrality extension, and the Devyani/Sapphire merger date revisit"
status: executed
filed: "2026-12-05"
executed: "2026-12-06"
completed_md: "609"
area: "helpers/maintenance/related_party_sync.py, helpers/core/db.py, helpers/graph/hyper_dating.py, doc/design/*"
---

# Graph reality S9 close-out — typed DATE for parsed source columns, full-universe centrality extension, and the Devyani/Sapphire merger date revisit

**Date:** 2026-12-05 · **Status:** EXECUTED 2026-12-06 (S1 ✅, S2 ✅, S3 blocked — no NCLT date) ·
**Area:** `rpt_transactions` / `credit_ratings` source DDL + replay,
`helpers/graph/{onager.py,query.py}`, `helpers/graph/hyper_dating.py`

## 1. Motivation

`graph_reality_refresh_valid_from_durability` (completed.md #607) landed S1–S8
and S10; S9 was left open by design. Two S9 items need their own arc because
each is a store/DDL change with a replay, not a fix:

1. **Typed DATE for the parsed source columns.** `rpt_transactions.period_end_date_parsed`
   and `broadcast_date_parsed` are ISO VARCHAR (`helpers/maintenance/related_party_sync.py:74`,
   the `_DDL` block). Ordering by the printed column (`ORDER BY ... period_end_date_parsed DESC`,
   `related_party_sync.py:606`) works today only because every value is zero-padded ISO;
   a non-ISO value would sort lexically and silently pick the wrong latest period.
   A real `DATE` makes that a type error instead of a wrong answer.
2. **Full-universe extension (operator ruling D21, 2026-12-05).** The six hyper metrics
   and the three contract centralities currently run on a bounded lane; D21 says the
   analysis runs at full stock-universe / corporate scale. This is a feasibility-first
   arc (measured runs in §5 before any default change).
3. **Devyani/Sapphire merger date revisit** (`hyper_dating._CORPORATE_RECORD_DATES`).
   The merger hyperedge is dated 2026-04-01 from the *appointed date* because the scheme
   was still pending (operator direction, session m01235: "use the appointed date for now
   if need be"). Once the scheme is effective the edge must carry the effective date.

## 2. Evidence (measured 2026-12-05, this box)

| Column | Rows | Non-null | Non-ISO values | Verdict |
|---|---|---|---|---|
| `rpt_transactions.period_end_date_parsed` | 356,473 | 356,473 | 0 | all ISO; cast-safe |
| `rpt_transactions.broadcast_date_parsed` | 356,473 | 309,459 | 0 | all ISO; cast-safe |
| `credit_ratings.date_of_rating` | — | — | 0 | all ISO |
| `credit_ratings.date_of_rating_earlier` | — | — | 0 | all ISO |
| `credit_ratings.broadcast_datetime` | — | — | 13,746 | NOT a date: `26-SEP-2024 20:48:44` form |

The two `_parsed` columns cast cleanly to DATE on every live row, so the migration is a
pure type change with no data repair. The RAW siblings (`period_end_date` = `31-MAR-2026`,
`broadcast_date` = `10-Jul-2025 23:28:06`) stay VARCHAR by design; `credit_ratings.broadcast_datetime`
is a timestamp-with-time and does NOT belong to the DATE change (its non-ISO values are
exactly why it is listed separately).

### S2 full-universe measurements (2026-12-06, this box, dry-run)

| lane (13-family `FULL_SOURCES`, no country) | rc | wall | notes |
|---|---|---|---|
| `hyper_centralities` | 0 | 93 s | 3,563 hyperedges → 3,487 kept (76 singletons, 0 giants, 2,335 off largest component; 1,591 weighted incidences); ho_pagerank / s_betweenness / s_closeness over 20,301 nodes |
| `hyper_core_periphery` | 0 | 305 s | fit 20,301 nodes in 303.7 s; coreness≥0.5: 13,013 / 20,301; top coreness Tata Technologies 1.0000 |
| `hyper_communities` (full scale) | — | killed | infeasible: L1 timed out at 601 s, full-scale run killed (watchdog, 594 MB available); `country` is the measured-degenerate giant star |
| `hyper_communities` (L1/L3 ladder, 2026-12-05) | 0 | 57 s / 319 s | the feasible bounded shape that stays the default |

Ruling (D18(a) — feasible + maintenance-class cost → default): centralities and
core-periphery now default to `FULL_SOURCES` (`helpers/graph/hyper_communities.py`
constant, consumed by `hyper_centralities.py` and `hyper_core_periphery.py`);
communities stays on the 4 taxonomy families. Validator scopes
(`hyper_freshness.SCOPE_FAMILIES`, `graph_scale_watch.LANE_SCOPE_FAMILIES`) derive
from `FULL_SOURCES` so the "lane widened its default" tests widen with it.

## 3. Design

- **S1 (DATE migration).** Change the `_DDL` column types to `DATE` in
  `helpers/maintenance/related_party_sync.py`, add an idempotent ALTER/rebuild block to
  `helpers/maintenance/migrate_to_graph_edges.py` (the same pattern the v18 quote columns
  used), re-import the source parquet, and update the `ORDER BY`/`arg_max` call sites.
  `credit_ratings.broadcast_datetime` is explicitly out of scope (TIMESTAMP, not DATE).
- **S2 (full-universe feasibility, measured only).** Run the six hyper metrics and the
  three contract centralities at full universe, record wall time and memory in §5, and
  only then propose a default change (D21 is the direction, the numbers decide the shape).
  ✅ executed 2026-12-06: measured table in §2; centralities (93 s) and core-periphery
  (305 s) defaulted to `FULL_SOURCES` per D18(a); communities stays bounded (infeasible).
- **S3 (Devyani/Sapphire).** When the NCLT scheme order is effective, replace the appointed
  date in `_CORPORATE_RECORD_DATES` with the effective date, re-run the hyper dating
  backfill for that edge, and note the change in completed.md. Until then this slice stays
  blocked: no date is guessed.

## 4. Acceptance criteria & shakedown

1. ✅ `DESCRIBE rpt_transactions` shows `DATE` for both `_parsed` columns (verified
   2026-12-06); `ORDER BY period_end_date_parsed` returns the same latest-period rows
   as the VARCHAR form — 90,870 latest rows and 19,661 supply pairs compared pre/post:
   0 period/key diffs. (312 intra-period relationship-text flips are a pre-existing
   `row_number` tie instability — two consecutive runs on the same VARCHAR snapshot
   differ on 292 rows — not DATE-caused.)
2. ✅ `database_integrity_check` rc 0; `make snapshot-check` 0 mismatches (79 + 9 + 3
   tables OK). `make qa` is the arc gate, run on the operator's go.
3. ✅ Eval-gate bullet ACCEPT (239/239 questions answered, 0 reasons) — S1 leaves the
   research store untouched; the rpt query-visible surface is unchanged (criterion 1).
4. ✅ S2 measured table in §2; the two feasible lanes ran once each at full scale plus
   the 2026-12-05 L1/L3 ladder repeats (57 s / 319 s rc0) — the infeasible communities
   lane is the never-one that matters, and it failed by timeout, not by budget guess.
5. S3: blocked — no NCLT effective date exists; `hyper_dating.py:97-106` keeps the
   2026-04-01 appointed date. Nothing guessed, nothing changed.

| Projected outcome | Today | After |
|---|---|---|
| Parsed source columns | ISO VARCHAR | DATE ✅ |
| Full-universe centrality | bounded lane | measured (93 s / 305 s), centralities + core-periphery defaulted, communities bounded ✅ |
| Devyani/Sapphire merger edge | 2026-04-01 (appointed) | effective date (blocked — no NCLT date) |

## 5. Risks

- **DATE migration breaks a consumer that compares the column to a string** — grep every
  read first (`related_party_sync.py:606`, `:1222-1230`, `company_query.py:986`), and the
  replay validates against the snapshot. ✅ done: all four read sites are DATE-safe
  (arg_max / MAX / ORDER BY are chronological on DATE); pre/post comparison found
  0 period/key diffs.
- **Full-universe centrality blows the rebuild budget** — it is feasibility-first, nothing
  changes by default until a measured run says it fits. ✅ measured: centralities 93 s,
  core-periphery 305 s — feasible, defaulted per D18(a); communities infeasible, stays
  bounded.
- **Devyani/Sapphire scheme never becomes effective under this name** — the slice stays
  blocked rather than inventing a date.

## 6. Non-goals

`credit_ratings.broadcast_datetime` (a timestamp), the RAW VARCHAR siblings, and any
rebuild default change before its measurement.

## Appendix

Measured type census commands and raw output live in the session log; re-run with
`.venv/bin/python3` over `snapshots/parquet/sources/{rpt_transactions,credit_ratings}.parquet`.
