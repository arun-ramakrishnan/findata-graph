---
title: "NL-to-SQL certified attributes — persist coverage, name reusable SQL, grow the bank, catalog the terms"
status: "proposed"
filed: "2026-11-29"
executed: null
completed_md: null
area: "helpers/misc/answerability_probe.py + helpers/misc/answerability_router.py + helpers/core/sql_attributes.py"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json -->
# NL-to-SQL certified attributes — persist coverage, name reusable SQL, grow the bank, catalog the terms

**Date:** 2026-11-29 · **Status:** PROPOSED ·
**Area:** `helpers/misc/answerability_probe.py`, `helpers/misc/answerability_router.py`,
`helpers/misc/answerability_questions.json`, `helpers/core/sql_attributes.py`,
`Makefile`, `outputs/answerability_coverage.*`

## 1. Motivation

The ontology NL front door shipped 2026-11-29 (`helpers/misc/answerability_router.py`):
it routes free text to a certified bank entry and replays that entry's SQL or
metric lookup. It deliberately never generates SQL, so its capability is exactly
the 47-entry bank (`helpers/misc/answerability_questions.json`: 20 `metric_value`,
27 `sql`, all 27 SQL parameter blocks unique — measured 2026-11-29).

Two gaps remain, both named in `doc/local/evaluations/auto_ontology_assessment.md:133-156`:

- **No persisted coverage artifact.** `answerability_probe.py` prints its per-intent
  table and exits; nothing lands in `outputs/`, so drift between runs is invisible.
- **No named attribute layer.** Bank SQL repeats the same joins/expressions inline
  (e.g. `SELECT entity_name FROM sqlite__entity_identifiers WHERE identifier_value = ...`),
  and the assessment's proposed names (`latest_market_cap_tag`,
  `stake_pct_normalized`, `supply_chokepoint_score`) do not exist in `helpers/` or
  `tests/` (rg, 2026-11-29). Views DO exist (`company_metrics_ruled` at
  `helpers/maintenance/migrate_to_graph_edges.py:322`, `relations` at `:384`,
  analytics auto-mount at `helpers/maintenance/analytics/query.py:28`), but there is
  **zero `CREATE MACRO`** in `helpers/` — the reusable-expression layer is missing,
  not the view substrate.

The menu was ranked by risk and reversibility: persist first (no SQL semantics
change), then name reusable SQL (read-only), then grow the bank behind operator
attestation, then catalog terms (largest, needs rulings). Bounded LLM SQL
generation is a non-goal — the Auto Ontology pattern was rejected in the prior
trial (`convo_query` pointer
`memory/data/harness/dsh/conversations/session-d7afe1ba-5dec-4779-90c3-4ac2e06a4ed8.parquet:session-d7afe1ba-5dec-4779-90c3-4ac2e06a4ed8:2772#0`:
Auto Ontology no adoption, Ossie no format adoption).

## 2. Evidence (measured 2026-11-29, this box)

| Item | Value | Source |
|---|---|---|
| bank entries | 47 (20 `metric_value`, 27 `sql`) | `jq` over `answerability_questions.json` |
| unique SQL params | 27 / 27 | `jq` |
| router ambiguity guard | `MIN_SCORE=0.45`, `AMBIGUITY_MARGIN=0.04` | `helpers/misc/answerability_router.py` |
| probe CLI output flags | `--json`, `--intent`, `--parity`, `--fail-on`; **no `--out`** | `answerability_probe.py:790` |
| named attributes in code | 0 (`latest_market_cap_tag`, `stake_pct_normalized`, `supply_chokepoint_score`) | `rg` |
| `CREATE MACRO` in helpers | 0 | `rg 'CREATE (OR REPLACE )?(VIEW|MACRO)' helpers --glob '*.py'` |
| views today | `company_metrics_ruled`, `relations`, analytics `<side>__<name>` | `migrate_to_graph_edges.py:322,384`; `analytics/query.py:28` |

`outputs/*_report.md` is the gate-report corpus (`helpers/misc/gate_query.py:4`;
explicit `_REPORTS` list in `helpers/misc/search_tui.py:1490`). The coverage
artifact must therefore NOT use a `*_report.md` name — it would either be ignored
by the explicit list or invite accidental gate indexing. Chosen names:
`outputs/answerability_coverage.md` and `outputs/answerability_coverage.json`.

## 3. Design

### S1 — Persist the coverage artifact

- Add `--out PATH` (markdown) and `--out-json PATH` (machine report) to
  `helpers/misc/answerability_probe.py`; both write from the SAME probe run so
  markdown and JSON cannot disagree.
- Markdown gets a provenance header (generated-at UTC, question-set version,
  bank version/count, source, totals); body is the existing per-intent table plus
  drifted/empty/errored sections.
- Add `make answerability-coverage` (one probe run, both files); keep stdout
  behaviour unchanged.
- Targeted tests: a fake report writes both files; `--out` parent dirs are created;
  `--json` + `--out` still emit JSON on stdout; no gate-index pollution
  (name does not end in `_report.md`).

### S2 — Certified SQL attribute registry

- New `helpers/core/sql_attributes.py`: 5–10 named, read-only DuckDB expressions
  over the existing views (`company_metrics_ruled`, `relations`, analytics
  `<side>__<name>`), exposed as `CREATE OR REPLACE MACRO` (scalar) or
  `CREATE OR REPLACE VIEW` (row-shaped) installed by one `install(con)` call.
- First candidates (names from the assessment, semantics pinned by tests):
  `latest_market_cap_tag`, `stake_pct_normalized`, `supply_chokepoint_score`,
  plus identity/grain helpers the 27 bank SQL blocks repeat.
- Bank entries gain an optional `attribute` field: when present the router resolves
  it through `sql_attributes` instead of replaying raw SQL; `params.sql` stays
  supported for backward compatibility.
- Snapshot + live parity: the same attribute answer must match on
  `connect_snapshots()` and the live store; pin with targeted tests.
- No roster/crosswalk/hierarchy/extractor semantics change (read-only expressions),
  so no ontology-eval-gate run is required; still run `--parity` in tests.

### S3 — Bank expansion behind operator attestation

- Add `draft: true` support to bank entries: `probe_all`/router must refuse drafts
  (status `draft`, never `answered`) until the operator attests the pin.
- Add 5–10 candidate entries per thin intent (nary/events/control/insight), each
  filed draft with its SQL, params, expected pin and grain; operator attests by
  removing `draft` in a reviewed change.
- Drift triage: `--fail-on drifted` already exists; S3 wires the persisted
  artifact's drifted list into the triage note rather than a new gate.

### S4 — Semantic term catalog

- Map curated vocabularies (`helpers/core/vocab.py`) to
  `term → table/column/filter/grain` in one doc + machine-readable table; no
  runtime SQL generation.
- Requires operator rulings on: certification owner, derived-metric list, PII
  roster, exit criteria. S4 is doc/registry only; it does not widen the router.

Order: S1 → S2 → S3 → S4. S1 is independent; S2 unblocks S3's `attribute` entries;
S4 consumes S2's names.

## 4. Acceptance criteria & shakedown

1. S1: `make answerability-coverage` writes both files; a second run overwrites
   with a newer generated-at and the same question/bank counts; `--json` stdout
   still parses.
2. S2: `pytest tests/test_sql_attributes.py` green; every installed macro/view is
   read-only and answers identically on snapshot and live store; the 27 existing
   bank SQL entries still answer with unchanged pins.
3. S3: draft entries are never `answered`; attesting one flips it to `answered`
   with its pin; no drift introduced in existing entries.
4. S4: every catalog row names a real column/view and an owner; no SQL is generated.
5. Targeted tests only during the arc; full gates on the operator's explicit go.
6. Tree left dirty for operator staging; no `stg`/commit lifecycle ops.

| Projected outcome | Today | After |
|---|---|---|
| persisted coverage | none (stdout only) | `outputs/answerability_coverage.{md,json}` |
| reusable SQL names | 0 | 5–10 certified attributes |
| bank entries | 47 | 47 + attested additions |
| NL→SQL generation | none by design | none (unchanged) |

## 5. Risks

- **Attribute drift** — a macro changes meaning silently; mitigation: each
  attribute gets a pin test and snapshot/live parity.
- **Bank bloat with weak pins** — mitigation: `draft: true` + operator attestation;
  drafts never answer.
- **Artifact mistaken for a gate** — mitigation: non-`_report.md` names; probe
  remains informational (`--fail-on none` default).
- **Semantics creep into rosters/extractors** — mitigation: S2 is read-only
  expressions over existing views; any such change would need its own proposal
  and the ontology eval gate.

## 6. Non-goals

- No LLM/network SQL generation, no Postgres/NIM/MCP (Path B constraint).
- No writes to the live store; no new graph rebuilds.
- No change to the frozen ontology question set or the eval gate.
- No re-baselining of existing bank pins.
