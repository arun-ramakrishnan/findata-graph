---
title: "Dating the hyperedges — valid_from backfill for the prediction-grade families, with the scoping census"
status: executed
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: "599"
area: "graph"
slices:
  - id: S0
    title: "Scoping census: dated/total per family, resolvable dating sources, the restamp blocker"
    status: executed
    executed: "2026-12-03"
  - id: S1
    title: "Dating source map per family (edition → printed note date; event → event_date/as_of_edition; jv → events; merger/demerger → corporate record)"
    status: executed
    executed: "2026-12-03"
  - id: S2
    title: "Backfill writer with dry-run default + --apply, and the eval-gate bullet"
    status: executed
    executed: "2026-12-03"
  - id: S3
    title: "Teeth: synthetic-store tests + a live dated-fraction probe"
    status: executed
    executed: "2026-12-03"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Dating the hyperedges

**Date:** 2026-12-03 · **Status:** EXECUTED ·
**Area:** `helpers/graph/derive_hyperedges.py`,
`helpers/graph/derive_merger_hyperedges.py`, `helpers/core/edition_index.py`,
`tests/test_hyperedge_validity_window.py`

Implemented in `helpers/graph/hyper_dating.py` (S1 source map, read-only
census), `helpers/graph/backfill_hyper_dates.py` (S2 writer) and
`tests/test_hyper_dating.py` + `tests/test_backfill_hyper_dates.py` (S3
teeth). Makefile: `make hyper-dating-census` and `make hyper-backfill-dates`
(`APPLY=1` writes).

Follow-up to S6 (deferred) of `hyper_cli_gate_adoption.md`. That slice named
the work; this proposal holds the scoping census and the design, because it
is a producer change with an eval-gate bullet, not a CLI wiring.

## 1. Scoping census (2026-12-03, live store, read-only)

`hyper_edges.valid_from` / `hyper_incidences.valid_from` exist in the DDL but
are populated on **1 of 926** edges in the five target families (the one
dated edge is `jv:1708`, 2026-10-03):

| Family | Edges | Incidences | Dated edges | Dated incidences |
|---|---|---|---|---|
| edition | 177 | 1,829 | 0 | 0 |
| event | 732 | 1,474 | 1 | 0 |
| jv | 12 | 24 | 0 | 0 |
| merger | 3 | 7 | 0 | 0 |
| demerger | 2 | 4 | 0 | 0 |

Dating sources, measured per family:

- **edition** — the edge label is the edition title; `edition_index.resolve_edition_string`
  resolves **144 of 177** labels to a source note, and a note's date is its
  git add date (`edition_index.git_add_date`, the accepted basis already used
  for `sources[]` `last_modified`). The staging table `co_mention_editions`
  (1,855 rows) carries no date column (only `created_at`); `quotes.as_of_edition`
  covers 113 distinct editions. So ~144/177 is reachable today, the rest
  needs a title-variant fold or stays undated.
- **event** — labels are `{event_type}:{id}` and all **732/732** join to
  `events.id`. Only **33** events carry `event_date` (date_precision: 661 none,
  25 year, 8 month); **52** carry `as_of_edition` (an edition string, itself
  datable once edition dating lands). The facet collector
  (`collect_event_facets`) covers 1,645 events with a counterparty or
  participants payload, of which 77 are dated.
- **jv** — the family is regrouped from `jv_with` dyads by venture name; the
  `events` table holds 1,576 `jv` rows but only **37** are dated. No direct
  id join exists from the hyperedge to the event row.
- **merger / demerger** — written by `derive_merger_hyperedges.py` from
  `findata/Misc/_pending_triage_decisions.jsonl`. The journal rows carry no
  date field (keys: id, edge_type, decision, constituents, parent, child,
  origin, source, target_mention, …), but the file's git history dates each
  row's addition; `decision_id` in `hyper_edges.properties` links the edge to
  its journal row.

**The blocker.** `derive_hyperedges.py` already computes `valid_from` facets,
but its restamp path is guarded: on DuckDB it SKIPS the UPDATE when the edge
has incidences (`derive_hyperedges.py:2054-2075`, "referenced by incidences").
Every target family has incidences, so the existing path can date only a
newly inserted edge that has none yet. A backfill needs its own UPDATE path
(or a delete-and-reinsert of dated edges), not a re-run of the facet restamp.

## 2. Slices

### S1 — Dating source map (small)

One module-level mapping, documented in code, from family → ordered date
sources with a fallback:

- `edition`: resolved source note → `git_add_date`; fallback `quotes.as_of_edition`
  → the same note index; else undated (reported, not guessed).
- `event`: `events.event_date` when `date_precision` is month/year/none exact;
  else `events.as_of_edition` resolved through the edition path.
- `jv`: match the `jv_with` counterparty pair back to `events` rows (pair
  match, not id) → `event_date`; else undated.
- `merger` / `demerger`: the corporate record for the edge label
  (`_CORPORATE_RECORD_DATES` in `helpers/graph/hyper_dating.py`) → the
  scheme's effective date from NCLT orders and exchange notices. The journal
  is not a source: it is gitignored, has no tracked history, and its rows
  carry no date field.

Precision is preserved, not flattened: a year-precision event date is stored
as the year boundary with `properties.date_precision` copied, never as a
false exact day. This mirrors the `events.date_precision` contract (D-O2:
`events` remains the canonical temporal spine).

**Executed 2026-12-03** in `helpers/graph/hyper_dating.py` (`SOURCE_MAP`,
`collect`, `format_summary`). Live census (read-only):

| Family | Edges | Dated | Source / undated reason |
|---|---|---|---|
| edition | 177 | 144 | note git add date; 33 unresolved labels |
| event | 732 | 43 | 33 `event_date` + 10 via `as_of_edition`; 689 neither |
| jv | 12 | 6 | incidence pair → dated `events` pair; 6 pairs undated |
| merger | 3 | 3 | corporate record; Devyani/Sapphire on its appointed date |
| demerger | 2 | 2 | corporate record (NCLT effective date) |

The merger/demerger dates were filled in after the first apply (2026-12-03,
same day), from the corporate record per the operator's direction
("merger demerger has to be determined via corporate record(xbrl) or web
search or yahoo fin search"): LTM 2022-11-14 (LTI + Mindtree → LTIMindtree),
Clix/LVB 2020-11-27 (the Clix amalgamation was abandoned; LVB was
amalgamated into DBS Bank India), Bajel 2023-09-01, Motherson Sumi Wiring
India 2022-01-05 (both demergers' NCLT effective dates). Devyani/Sapphire is
dated 2026-04-01, its scheme appointed date, on operator direction
("use the appointed date for now if need be") even though the scheme is not
yet effective (target completion end of FY2027) and the appointed date is an
accounting date, not the day the merger happened; its `date_source` stays
`corporate_record_appointed_date` so the distinction survives. Applied on a
disposable copy → ontology eval gate ACCEPT (239 questions, 0 reasons) →
live apply: 4 edges / 9 incidences, then 1 edge / 2 incidences for
Devyani/Sapphire.

Findings that corrected the census design:
- `jv` pair matching (incidence member set vs `events.entity` +
  `counterparty_entity`) resolves **12 of 12** edges, better than the
  venture-name match (6/12); the member pair is the right key.
- `merger` / `demerger` cannot be dated from the journal: the file is
  gitignored AND has no tracked history (`git blame` → "no such path in
  HEAD"), and its rows carry no date field. They are dated from the
  corporate record instead (see the table note above).
- `quotes` has no `edition` column; the fallback matches `as_of_edition`
  strings (exact, then containment), which dates nothing today because
  edition labels are note titles, not the newsletter's edition string.

### S2 — Backfill writer + eval gate (medium)

`helpers/graph/backfill_hyper_dates.py` (or a `--backfill-dates` flag on the
existing lanes): dry-run default prints per-family would-date counts and the
undated reasons; `--apply` writes inside one transaction, updating
`hyper_edges.valid_from` and `hyper_incidences.valid_from` for the dated
edges only (idempotent: `IS DISTINCT FROM`). Acceptance criteria that change
query-visible semantics carry the eval-gate bullet:
`helpers/misc/ontology_eval_gate.py` over the frozen question set between
dry-run and canonical apply.

**Executed 2026-12-03** as `helpers/graph/backfill_hyper_dates.py`
(`apply_dates`, `main`; `make hyper-backfill-dates [APPLY=1]`). Dry-run on
the live store: 193 edges / 1,855 incidences would be dated. Applied to a
disposable copy of the store: 192 edges / 1,853 incidences written, 1
unchanged; a second apply wrote 0 (idempotent). Eval gate over the copy
(`--parent` = pre-apply copy, `--candidate` = applied copy):
**ACCEPT, 239 questions, 0 reasons** (dating changes no member set).
The live store was NOT written (apply to the canonical store is the
operator's call).

### S3 — Teeth (small)

- Synthetic store: each family's date source resolves, an undated source
  leaves the row NULL (never a guessed date), a year-precision date stores
  the year boundary plus the precision property, and a re-run is a no-op.
- Live probe (read-only, opt-in `live` marker): the dated fraction per
  family after apply exceeds the census floor (edition ≥ 140, event ≥ 30),
  and the predict bank's temporal split (`hyper_predict_bank.py`) sees a
  non-empty held-out set for at least one family.

**Executed 2026-12-03**: `tests/test_hyper_dating.py` (5 tests: event
precision, undated reason, jv pair match, journal-absent reason, summary
counts, floor) + `tests/test_backfill_hyper_dates.py` (3 tests: dry-run
writes nothing, apply dates edge + incidences together, second apply no-op).
Live probe `--check-floor` (edition ≥ 140, event ≥ 30) passes on the live
store (144, 43). The predict-bank temporal split check was not run (bank
run is report-only and outside this arc's scope).

## 3. Risks and non-goals

- `valid_from` on an edge is the set's start; a merger's survivor exists
  only after the fact, so `valid_to` semantics stay out of scope (a later
  slice if a consumer needs intervals).
- The edition title ↔ note resolution is fuzzy by design (containment
  fallback); 33 unresolved labels are reported, never force-matched.
- No `events` schema change: the dating reads existing columns only.
- Not verified: whether `jv` pair matching is reliable enough (the venture
  name, not the partners, is the edge label); S1 measures it before S2
  commits to it.

## 4. Decision needed

Which families to date in the first apply. The census suggests edition
(144 edges, a clean source) + event (33 exact dates) as the first pair;
merger/demerger are 5 edges but give the journal a dated shape; jv is
uncertain until S1 measures pair matching.

## 5. Resolution

The question above is settled by the S1 measurements: edition + event + jv
are datable (144 / 43 / 6), and merger/demerger are dated from the
corporate record (4 of 5; Devyani/Sapphire is not yet effective). The writer
dates every resolved family in one pass (197 edges dry-run), so the "which
first" choice is moot for the writer; it only matters if a future apply
wants to limit `--family`.
