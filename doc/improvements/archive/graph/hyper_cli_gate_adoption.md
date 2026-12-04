---
title: "Hyper lanes from the command line and gate runs — shared set filter, freshness pin, QA pins, a CLI consumer"
status: executed
filed: "2026-12-03"
executed: "2026-12-05"
completed_md: "606"
area: "graph"
slices:
  - id: S1
    title: "Shared set view: `set_view()` in hyper_arrow.py + `--min-k` on every hyper lane CLI"
    status: executed
    executed: "2026-12-03"
  - id: S2
    title: "`make hyper-check` freshness pin for the six hyper metrics (advisory leg, qa promotion after burn-in)"
    status: executed
    executed: "2026-12-03"
  - id: S3
    title: "Hyper QA pins as gate steps: `hyper-spectral-check` + new `hyper-core-periphery-check`"
    status: executed
    executed: "2026-12-03"
  - id: S4
    title: "`company_query snapshot` reads the hyper layer: core-periphery rank + shared hyperedges"
    status: executed
    executed: "2026-12-03"
  - id: S5
    title: "Gate-step teeth: tests for the hyper gate steps and validator"
    status: executed
    executed: "2026-12-03"
  - id: S6
    title: "Date the prediction-grade hyperedges (valid_from backfill) — unblocks the predict bank's temporal split"
    status: executed
    executed: "2026-12-05"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Hyper lanes from the command line and gate runs

**Date:** 2026-12-03 · **Status:** PROPOSED ·
**Area:** `helpers/graph/hyper_arrow.py`, `helpers/graph/hyper_*.py`,
`helpers/validators/`, `tests/run_gate_report.py`, `Makefile`,
`helpers/research/company_query.py`

## 1. Background

The core-periphery port (completed.md #598) was the first major hypergraph
arc, and its consumer is an API route. Operator direction 2026-12-03: use
these algorithms more from command-line invokes during gate runs rather
than from the API layer, and record the candidate arcs here.

What the read-only examination
(`doc/local/evaluations/polyadic_adoption_assessment.md`) found that
matters for a CLI-first programme:

- The analysis CLIs exist and are invoked by hand: `hyper_communities.py`,
  `hyper_centralities.py`, `hyper_core_periphery.py` (store writers, via
  `make recompute-hyper`), `hyper_spectral.py`, `hyper_spectral_cluster.py`,
  `hyper_trails.py`, `hyper_predict.py`, `hyper_motifs.py`, `hyper_hif.py`
  (all `argparse` + `__main__`), `helpers/bench/hyper_predict_bank.py`
  (`--sources/--methods/--k/--s`).
- Two of them are already make targets with exit codes, and **neither is a
  gate step**: `make hyper-spectral-check` (`Makefile:750`, exits 1 when
  spectral-vs-sector ARI exceeds 0.15) and `make hyper-predict-bank`
  (`Makefile:754`). `grep` over `tests/run_gate_report.py` finds no `hyper`
  step at all.
- The QA gate has one freshness pin of exactly the wanted shape:
  `Step("csr-fresh", (_MAKE, "csr-check"))` (`tests/run_gate_report.py:340`),
  promoted from advisory once it had burned in.
- 87 one-member and 844 two-member hyperedges sit in the store, and each
  analysis lane re-implements its own degeneracy guard.
- `helpers/research/company_query.py` reads the hyper tables in four places
  (`:431`, `:502`, `:1116`, `:1128`) but nothing about `graph_analytics`.
- `valid_from` is set on 1 of 4,130 hyperedges; the predict bank's temporal
  split has nothing to split on.

## 2. Slices

### S1 — Shared set view + `--min-k` (small)

- `hyper_arrow.set_view(incidence, *, min_k=1) -> dict` drops hyperedges
  with fewer than `min_k` members; one place, one test.
- Every hyper lane CLI gains `--min-k` (default **1**, i.e. today's
  behaviour byte-for-byte) and prints the kept/dropped counts it already
  prints, split by cause.
- The report-only consumers added in S3/S4 default to `--min-k 3`.
- **Not in this slice:** changing the default for the three storing lanes
  (`hypermmsbm_community`, `hysc_community`, `core_periphery`) — that
  rewrites ~3,600 live rows and is its own trigger (first row of §4).

### S2 — `make hyper-check` + gate step (small)

- New `helpers/validators/hyper_freshness.py`: for each of the six hyper
  metrics (`hypermmsbm_community`, `hysc_community`, `ho_pagerank`,
  `s_betweenness`, `s_closeness`, `core_periphery`) report row count,
  `MIN/MAX(computed_at)`, and whether the set of entities matches the
  current incidence population; exit 1 when a metric is missing or its
  population has drifted. Cost target < 1 s (one `GROUP BY metric`).
- Make targets `hyper-check` (exit code) and `hyper-fresh` alias, next to
  `csr-check` (`Makefile:498`).
- Gate: `Step("hyper-fresh", (_MAKE, "hyper-check"))` in the **advisory**
  gate first; promotion to `qa` after two clean gate arcs, same path as
  `csr-fresh`.

### S3 — Hyper QA pins as gate steps (small–medium)

- `make hyper-spectral-check` becomes an advisory gate step (it already
  returns a verdict; only the `Step` and the report row are new).
- New `helpers/validators/hyper_core_periphery_check.py` +
  `make hyper-core-periphery-check`, fast path by default:
  - planted-core fixture (3 core nodes in all 30 edges) → `min(core) >
    max(periphery)` at `n_iter=50`, seed 42 (measured margin 0.987 vs
    0.623, ≈0.1 s);
  - tie-free fixture → exact parity with upstream `< 1e-9` (teeth that the
    port has not drifted from the model);
  - `--live` opt-in: refit and compare payloads against the stored rows
    (≈20 s; same seed must reproduce byte-equal values).
- `make hyper-predict-bank` is **not** proposed as a gate step until S5
  lands — today it cannot run a meaningful temporal split.

### S4 — `company_query snapshot` reads the hyper layer (medium)

- New section in the 14-section report (`company_query.py:1078`
  `snapshot_sections`): `core_periphery` (value, rank among companies,
  payload seed/`n_iter`) from `graph_analytics`, and `shared_hyperedges`
  (top co-member companies over k≥3 hyperedges, per family) from the
  incidence store.
- This is the first CLI consumer of `core_periphery` and of the S1 filter;
  `doc/reference/company_query.md` and the section-count tests move with it.

### S5 — Gate-step teeth (small)

Every gate step added by this proposal gets the same class of teeth the
existing pins have:

- `tests/test_hyper_freshness.py`: the validator's verdicts on synthetic
  stores — all green, one metric missing, population drifted (extra/absent
  entity), empty `graph_analytics` — asserting exit codes and the remediation
  string; a redirect fixture like `_build_db` in `tests/test_hyper_wiring.py`
  is the pattern, no live store.
- Gate wiring pins: `tests/test_run_gate_report.py` asserts `hyper-fresh`
  sits in the advisory gate (and moves to `qa` on promotion, like
  `csr-fresh` did at `tests/run_gate_report.py:340` / `:490`); a
  `Step`-level test proves a failing `hyper-check` fails the run and the
  remediation text lands in the report (the `echo-fail` pattern from
  `test_run_step_*`).
- `tests/test_sql_attributes.py` gains cases for any macro added later;
  the two hyper macros already have coverage there.
- `company_query` section tests (S4): snapshot renders the new sections on
  a synthetic store, and the section census test pins the count.

### S6 — Date the prediction-grade hyperedges (deferred)

Backfill `hyper_edges.valid_from` / `hyper_incidences.valid_from` for
`edition`, `event`, `jv`, `merger`, `demerger` from the edition date, the
event date and the triage journal. Unblocks the temporal split in the
predict bank and any "as of" hyper consumer. Deferred: it is a producer
change with an eval-gate bullet, not a CLI wiring.

**Delivered 2026-12-05 by the separate `hyper_edge_dating` arc**
(archived, completed.md #599): 198 dated hyperedges / 2151 dated
incidences across the edition, event, jv, merger and demerger families.
Merger/demerger dates come from the corporate record (XBRL/web), not the
triage journal, which is gitignored and carries no date.

## 3. Gate budget

| Step | Leg | Cost | Notes |
|---|---|---|---|
| `hyper-fresh` | advisory → qa | < 1 s | read-only |
| `hyper-spectral-check` | advisory | measured at S3 | existing target |
| `hyper-core-periphery-check` | advisory | ≈0.2 s | `--live` never in the gate |

## 4. Triggers

- **Storing lanes default to k≥3** when a consumer shows the 931 non-set
  hyperedges change a stored result (compare `hypermmsbm` block assignment
  and `core_periphery` Spearman at `--min-k 1` vs `3`, report-only first).
- **`hyper-predict-bank` as a gate step** when S6 has dated ≥ 30 edges
  after the snapshot cutoff.
- **Star-family lanes as CLI defaults** (`hyper-star-centrality`) when the
  gate has a consumer for `index/subsidiary/supply` centralities.

## 5. Risks and non-goals

- No API or frontend work in this proposal (operator direction).
- S1's default is deliberately unchanged; nothing stored moves until a
  trigger fires.
- The freshness pin compares against the live store, so, like `csr-check`,
  it is stale after any write until `make recompute-hyper` runs — the
  remediation string is part of the failure message.
- The spectral pin's threshold (0.15) is inherited; this proposal does not
  re-derive it.
- Not verified: the current advisory gate's time budget, and whether
  `hyper_predict_bank.py` runs green on the live store today.

## 6. Resolution (executed 2026-12-03; S6 2026-12-05)

- **S1:** `set_view(incidence, *, min_k=1)` in `helpers/graph/hyper_arrow.py`;
  `--min-k` on the hyper_communities, hyper_centralities,
  hyper_core_periphery, hyper_spectral, hyper_spectral_cluster, hyper_predict,
  hyper_trails and hyper_hif lanes (SQL keep-set for HIF), each printing the
  kept/dropped split by cause; tests in `tests/test_hyper_arrow_live_path.py`.
- **S2:** `helpers/validators/hyper_freshness.py`; `make hyper-check`
  (`hyper-fresh` alias); advisory gate step `hyper-fresh-check`; live verdict
  OK; teeth in `tests/test_hyper_freshness.py`.
- **S3:** `hyper-spectral-check` as an advisory step; new
  `helpers/validators/hyper_core_periphery_check.py` +
  `make hyper-core-periphery-check` (planted core 0.987 vs 0.623 at seed 42,
  seed-sensitivity, `--live` opt-in refit, ≈0.34 s);
  `tests/test_hyper_core_periphery_check.py`.
- **S4:** `company_query snapshot` is now 16 sections: `core_periphery`
  (value/rank/of/seed/n_iter) and `shared_hyperedges` (top co-members over
  k≥3 per family); `doc/reference/company_query.md` updated; live smoke
  HDFC Bank coreness 0.340, rank 977/1233.
- **S5:** `test_advisory_gate_includes_hyper_pins` in
  `tests/test_run_gate_report.py` pins the three hyper steps.
- **S6:** executed by `hyper_edge_dating` (#599) as noted in §2.
- Verification: 193 passed, 1 skipped; ruff check + format clean.
