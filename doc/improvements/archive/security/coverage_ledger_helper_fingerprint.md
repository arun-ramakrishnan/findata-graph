---
title: "Coverage-ledger fingerprints over route helpers — stale-review detection for logic that lives outside the handler"
status: executed
filed: "2026-12-04"
executed: "2026-12-04"
completed_md: "603"
area: "security"
slices:
  - id: H1
    title: "Helper closure — record the named helpers each ledger row's fingerprint covers"
    status: executed
    executed: "2026-12-04"
  - id: H2
    title: "Transitive staleness — a change in a covered helper marks its rows STALE"
    status: executed
    executed: "2026-12-04"
  - id: H3
    title: "One-shot ledger re-review for the rows the closure newly covers"
    status: executed
    executed: "2026-12-04"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Coverage-ledger fingerprints over route helpers — stale-review detection for logic that lives outside the handler

**Date:** 2026-12-04 · **Status:** EXECUTED ·
**Area:** `helpers/validators/coverage_ledger.py` (`route_inventory`, `_gap_records`, `seed`), `doc/security/coverage-ledger.json`, `tests/test_coverage_ledger.py`

## 1. Motivation

The security coverage ledger pins, per (surface, attack class), a fingerprint of the route **handler's** source (`route_inventory`, `coverage_ledger.py:224`: `ast.get_source_segment` of the decorated function) and the date it was reviewed. A handler edit makes the row STALE; a helper edit does not.

That gap was hit on 2026-12-04 (polyadic_adoption S3): `_company_neighbors_bundle` in `app.py` gained two annotation fields read from the research store — new SQL, a new query parameter — and `/api/graph/neighbors/<path:name>` stayed green because its handler `api_graph_neighbors` only dispatches to the helper. The change was reviewed by hand and noted on the four rows, but nothing forced it. The same shape holds for most of `app.py`: the handlers are thin, the query logic is one call away.

Measured at filing: 180 ledger rows over 39 routes; 5 surfaces went stale in the polyadic arc, all through handler edits.

## 2. Design

One arc, three slices; H2 depends on H1.

### H1 — Helper closure

Extend each ledger row with `helpers`: the sorted list of module-level function names the handler calls directly (AST `Call` walk of the handler source, resolved against names defined in `app.py`). `seed` fills it for existing rows; the fingerprint becomes the hash of the handler source concatenated with each listed helper's source, in list order.

*Alternatives.* (a) Full transitive closure (helpers of helpers) — lost because most second-level calls land in `helpers/graph/query.py`, which would stale nearly every row on any query change; one level is the thin-handler case that actually failed. (b) Fingerprint the whole module — lost for the same reason at larger cost.

### H2 — Transitive staleness

`_gap_records` compares the combined fingerprint, so a helper edit marks every row listing that helper STALE with the helper's name in the message. `route_inventory` reports the per-route helper list so the message can say which helper moved.

*Alternatives.* (a) A separate "helper changed" warning class — lost because a warning that does not fail `--strict` is the status quo.

### H3 — One-shot re-review

H1 and H2 will mark rows stale on landing wherever a listed helper has changed since its row's `reviewed` date. That backlog is real debt, not noise: it is reviewed once, row by row, before the extension is switched to fatal. Until then H2 runs as a warning.

## 3. Acceptance criteria

1. `tests/test_coverage_ledger.py`: a helper-only edit flips its rows to STALE and names the helper; a handler-only edit still does; an unrelated function edit does not.
2. `seed` writes `helpers` for every row and stays idempotent on a second run.
3. `python3 -m helpers.validators.static_checks` exits 0 once the H3 re-review is recorded.
4. No row's verdict changes as a result of the tooling; verdicts move only through `apply --decisions`.

## 4. Risks

- **Stale backlog on landing.** Potentially most of the 180 rows. Mitigation: H3 runs as a warning until the review is done, and the review is the operator's.
- **False stability.** A helper reached only through a local import inside the handler is still missed; H1 records what the AST can see and the row's `method` field says so.

## 5. Non-goals

- No change to verdict taxonomy, review procedure, or the route skeleton check.
- No fingerprints for `helpers/` modules beyond the direct-call list.
- No new ledger rows.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-04 | `coverage_ledger.py check` after polyadic S1/S3 | 20 STALE rows on 5 surfaces, 0 on `/api/graph/neighbors/<path:name>` | all through handler edits; the neighbors change was in `_company_neighbors_bundle` |
| 2026-12-04 | `coverage_ledger.py seed` | updated 20 fingerprints; 180 rows | ledger size at filing |

## Execution log

Landed 2026-12-04 in `helpers/validators/coverage_ledger.py` (`route_inventory`, `check`, `plan`, `seed`), `tests/test_coverage_ledger.py` (+8 tests).

- H1: `route_inventory` records `helpers` (sorted module-level function names the handler calls directly, AST `Call` walk resolved against top-level `app.py` defs) and `helpers_fingerprint` (sha256 over the concatenated helper sources, or `""` when none). The handler `fingerprint` is unchanged, so existing rows are not flagged stale by the extension itself.
- H2: `check` warns (errors under `--strict`) `HELPER CHANGED <surface> / <class> — helper(s) [<names>] (source) changed since review <date>; re-review` when a recorded helper fingerprint diverges; rows without the keys warn `HELPER CLOSURE UNRECORDED … — run seed after re-review`. `plan` prints both as `HELPER CHANGED` / `HELPER CLOSURE UNRECORDED` lines; the work-queue count is unchanged. A change inside a helper's body (same helper list) is labelled `(source)`; added/removed helpers list the names.
- H3: operator go (2026-12-04) to run `seed` on the real ledger — baselined all 180 rows on current sources (156 app rows now carry `helpers`; the 4 remaining app rows are the non-route `get_graph_connection()` singleton surface, which no route covers; 24 non-app rows untouched by design). Post-seed `check`: `rc 0`, clean, 39/39 routes covered, 0 stale / 0 orphaned.
- Tests: 72 passed (`tests/test_coverage_ledger.py`); acceptance 1–4 verified: helper-only edit flips rows and names the helper, handler-only edit still flips, an unrelated `_unused` function edit does not; `seed` idempotent; `static_checks` exit 0; verdicts unchanged (seed only writes helper metadata).
- Proposal `doc/improvements/archive/security/coverage_ledger_helper_fingerprint.md`, completed.md #603.
