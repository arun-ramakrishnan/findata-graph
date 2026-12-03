---
title: "Certified SQL macros for the hyper layer — set questions answerable in DuckDB"
status: executed
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: "601"
area: "helpers/core/sql_attributes.py, helpers/core/nl_term_catalog.py, helpers/misc/answerability_probe.py, tests/test_sql_attributes.py"
slices:
  - id: S1
    title: "Five hyper macros: co_members, shared_hyperedges, hyperedge_profile, metric_lookup, hyper_neighbors"
    status: executed
    executed: "2026-12-03"
  - id: S2
    title: "Term catalog entries + reference doc + answerability bank rows"
    status: executed
    executed: "2026-12-03"
  - id: S3
    title: "Teeth: test_sql_attributes.py cases + live-store answerability probe pin"
    status: executed
    executed: "2026-12-03"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Certified SQL macros for the hyper layer

**Date:** 2026-12-03 · **Status:** EXECUTED 2026-12-03 ·
**Area:** `helpers/core/sql_attributes.py`, `helpers/core/nl_term_catalog.py`,
`helpers/misc/answerability_probe.py`, `tests/test_sql_attributes.py`

Operator direction 2026-12-03: the SQL layer of the polyadic work is looked
at separately from the CLI/gate programme
(`hyper_cli_gate_adoption.md`). This is that slice, filed as its own
proposal so the two can move (or stall) independently.

## 1. Background — what exists and what cannot be asked

`sql_attributes.py` is the certified-expression layer: 10 DuckDB macros,
each a read-only SELECT installed per session via `install(con)`
(`sql_attributes.py:177`, `CREATE OR REPLACE TEMP MACRO`), prefix-aware so
the same body answers on the live store (bare tables) and the Parquet
snapshot (`{p}` → `sqlite__`); `tests/test_sql_attributes.py` pins them;
`nl_term_catalog.py` maps 35 natural-language terms onto them and
`answerability_probe.py` answers the 239-question bank
(`ontology_questions.json` v21) through them.

Exactly two macros touch the hyper layer today
(`sql_attributes.py:94-116`):

- `hyperedge_members(etype, elabel)` — distinct members of ONE labelled
  hyperedge;
- `hyperedge_label_census(etype)` — every label of one hyperedge type.

So the live census in `doc/local/evaluations/polyadic_adoption_assessment.md`
(4,130 hyperedges, 57,254 incidences, `subsidiary`+`supply` = 61%, 931
members of size 1–2) is invisible to set questions: "who shares a portfolio
with X", "which hyperedges span both A and B", "what role does Y hold
inside group Z", "what is X's core-periphery rank" — none is answerable in
SQL without re-deriving the joins inline, which is exactly what this
registry exists to prevent (`sql_attributes.py` docstring: "An attribute
earns its name by being reused verbatim").

## 2. Slices

### S1 — Five macros (small–medium)

All TABLE macros unless noted, all read-only SELECTs, `{p}`-prefixed like
every sibling:

- `co_members(entity_name, min_k)` — entities sharing at least one
  hyperedge with `entity_name`, restricted to hyperedges of size ≥ `min_k`
  (so the 931 non-set members opt out); output `peer, edge_type, label,
  shared_h` ordered by `shared_h` desc. This is the SQL twin of the
  co-supply lens (`co_supply.py`) generalized to every family.
- `shared_hyperedges(entity_a, entity_b)` — the labelled hyperedges
  containing both, output `edge_type, label, size` (answer to "how are A
  and B connected besides dyads").
- `hyperedge_profile(etype, elabel)` — one row per incidence:
  `entity_name, role, valid_from` (the `hyper_incidences.role` /
  `valid_from` columns — populated only in `event` today, but the macro
  must not pretend they do not exist).
- `metric_lookup(metric, entity_name, top_k)` — SCALAR/TABLE hybrid: the
  `graph_analytics` value + rank of `entity_name` within `metric`'s
  population, or the top-`top_k` rows when `entity_name IS NULL`. Makes the
  22 stored metrics (incl. `core_periphery`, landed #598) askable from
  SQL without touching `app.py`.
- `hyper_neighbors(entity_name, min_k)` — every hyperedge touching
  `entity_name` whose size ≥ `min_k`, output `edge_type, label, size` —
  the SQL twin of the `/api/graph/hyper/neighbors` route
  (`app.py:3412`), so the CLI can answer neighbourhood questions with a
  `duckdb` one-liner instead of a running server.

### S2 — Catalog, docs, bank rows (small)

- `nl_term_catalog.py` entries for each macro ("co-members of", "shares a
  hyperedge with", "role of X in", "rank of X by") + `validate()` green +
  `doc/reference/nl_term_catalog.md` rows.
- A handful of new questions in `ontology_questions.json` ONLY if the
  operator wants the bank to pin them — the ontology eval gate is a
  DB-copy set-diff, so bank growth is a visible, own-cost decision, not a
  silent side effect.

### S3 — Teeth (small)

- `tests/test_sql_attributes.py`: per macro — shape, ordering, prefix form
  (snapshot views on a scratch duckdb), min_k filter excluding k<3, NULL
  handling in `metric_lookup`, and `hyper_neighbors` returning the same
  membership rows as the `/api/graph/hyper/neighbors` handler on a shared
  fixture (SQL and route agree).
- One live-store probe pin (read-only, opt-in `live` marker, the existing
  pattern): `co_members('HDFC Bank', 3)` returns banks/financials, and
  `shared_hyperedges` of two known same-group companies is non-empty.
- No gate step, no `app.py` change — this proposal does not touch the API
  or the gate.

## 3. Risks and non-goals

- `graph_analytics` is a derived cache: `metric_lookup` answers with the
  stored rows and must surface `computed_at` so staleness is visible in the
  result, not hidden.
- The macros stay un-opinionated about degenerate members; `min_k` is the
  caller's choice, defaults live in the term catalog entries, not the SQL.
- No write path, no new table, no producer change — dating hyperedges is
  S6 of `hyper_cli_gate_adoption.md`, not this.
- Not verified: whether the probe bank's question format can express
  top-k/rank shapes at all; if not, `metric_lookup` serves analysts and
  the CLI (via `duckdb -c`) and skips the bank.

## 4. Resolution (executed 2026-12-03)

- **S1:** all five macros landed in `helpers/core/sql_attributes.py`
  (`co_members`, `shared_hyperedges`, `hyperedge_profile`, `metric_lookup`,
  `hyper_neighbors`), `{p}`-prefixed and read-only like every sibling.
  `metric_lookup` ranks on `TRY_CAST(json_extract_string(value, '$.value') AS
  DOUBLE)` because `graph_analytics.value` is a JSON document
  (`{"value": …, "seed": …}`) and text ordering would misrank it; the row
  also returns `computed_at` so staleness is visible.
- **S2:** `nl_term_catalog` picks the five up automatically (it is built from
  `ATTRIBUTES`); `validate()` returns `[]`; `doc/reference/nl_term_catalog.md`
  rows added (15 SQL attributes). No bank rows added: the probe bank has no
  `attribute` shape entries and operator sign-off is required for new pins
  (ruling R2) — deferred, as the proposal allowed.
- **S3:** `tests/test_sql_attributes.py` → 17 tests: the 10→15 registry pin,
  ordering/min_k/NULL semantics on the snapshot, a `metric_lookup` rank test
  (numeric not lexical), SQL-vs-route agreement for
  `/api/graph/hyper/neighbors`, and an opt-in `live` pin on the real store.
- No gate step, no `app.py` change, no new table.
