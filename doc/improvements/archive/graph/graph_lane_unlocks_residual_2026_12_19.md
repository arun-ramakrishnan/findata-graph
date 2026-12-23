---
title: "Graph lane unlocks residual: wire the MST backbone resilience consumer, close the group/index records, and sweep the parked operator calls"
status: executed
filed: "2026-12-19"
executed: "2026-12-24"
completed_md: "623"
area: "Makefile, helpers/graph/l1_mst.py, helpers/graph/stats.py, tests/test_l1_mst.py, Rust/embed_cache, tests/run_perf_benchmarks.py, doc/design/ontology.md"
slices:
  - id: S1
    title: "Wire the MST backbone resilience census into consumer surfaces (Makefile + optional stats line)"
    status: executed
    executed: "2026-12-19"
  - id: S2
    title: "Record the group-convergence and index-centrality decisions as closed (no new code expected)"
    status: executed
    executed: "2026-12-19"
  - id: S3
    title: "Delete the zero-caller Rust trial binaries (operator call)"
    status: executed
    executed: "2026-12-19"
  - id: S4
    title: "db_engine_2k perf leg: measure and decide keep-vs-drop (operator call)"
    status: executed
    executed: "2026-12-24"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Graph lane unlocks residual: wire the MST backbone resilience consumer, close the group/index records, and sweep the parked operator calls

**Date:** 2026-12-19 · **Status:** EXECUTED (S1–S3 on 2026-12-19; S4 on 2026-12-24) · completed.md #623 ·
**Area:** `Makefile`, `helpers/graph/l1_mst.py`, `helpers/graph/stats.py`,
`tests/test_l1_mst.py`, `Rust/embed_cache`, `tests/run_perf_benchmarks.py`,
`doc/design/ontology.md`
**Follows:** `doc/improvements/archive/graph/graph_lane_unlocks.md` (#460),
`doc/improvements/archive/graph/mst_backbone_wiring.md` (#458)

## 1. Motivation

A `doc/local` + `pending.md` unlock sweep on 2026-12-19 (the
`master_query` / `doc_query` / `company_query` pass) re-checked the three
lanes `graph_lane_unlocks` (#460) left behind: the MST backbone, the
`group` convergence pass, and the `index` centrality slot. Two of the
three are already done on the live tree, and the third is done at the
algorithm layer but has no consumer outside the CLI. The sweep also
surfaced two parked operator calls in `pending.md` (Coverage-sweep entry
569) that are cheap to resolve now.

Measured 2026-12-19 on this box:

| # | Item | Live state |
|---|---|---|
| U1 | MST backbone resilience (`l1_mst.py --format resilience`) | IMPLEMENTED + TESTED (`tests/test_l1_mst.py::test_resilience_crossreferences_forest`), but reachable ONLY via direct CLI. #460's S4 measured 82.7% of forest edges as true bridges (15,664/18,937) and the wiring proposal (#458) wired the MST itself (`make graph-mst`, stats.py section) but not the resilience mode. |
| U2 | `group` convergence | IMPLEMENTED (`prune_stale_group_edges` + `compact_group_membership`, `derive_hyperedges.py`), live since #460 S2 (1 stale of 507 dropped). `doc/design/ontology.md:355-358` still says "the event family has one; `group` does not" — a stale limitation note. |
| U3 | `index` centrality slot | DECIDED and recorded (`doc/design/ontology.md:220-228`): stays OPT-IN; `make hyper-star-centrality` runs `--sources index,subsidiary,supply` deliberately. No work remains beyond the record. |
| U4 | Zero-caller Rust bins | `Rust/embed_cache/src/bin/sha_s2.rs`, `Rust/embed_cache/src/bin/trial.rs`, `Rust/cosine_knn/src/bin/trial.rs` declared in their `Cargo.toml`s with no production caller (grep over `Makefile`/`helpers/`/`tests/` is empty). `pending.md` (Coverage-sweep #569 item 2) marks deletion as an operator call. |
| U5 | `db_engine_2k` perf leg | Added 2026-11-25 beside `db_engine_10k` (`tests/run_perf_benchmarks.py`, budget 25.0; 2000 rows ≈ 12.7 s measured). Operator can drop the 10k leg if the run is too long (`pending.md` #569 item 1). |

## 2. Design

### S1 — MST backbone resilience consumer wiring (the real slice)

Mirror `mst_backbone_wiring.md` (#458) exactly, one level down:

- **Makefile**: `graph-mst-resilience` target running
  `python3 helpers/graph/l1_mst.py mst-backbone --format resilience`.
  Three-line rule applies: the target, the alphabetical `@echo` help line
  (between `graph-mst` and `graph-rebuild`), and the `.PHONY` entry.
  `TestMakefileHelpCompleteness` (`tests/test_static_checks.py`) enforces
  the echo-line order and `.PHONY`.
- **stats.py (optional, advisory)**: NOT taken. Measured 2026-12-19:
  `--format resilience --top 5` is 3.1 s wall end to end (the projection
  loads twice, per the docstring), against the MST section's ~360–390 ms
  whole call in a `graph-stats` run that already totals seconds. Kept
  CLI-only; revisit only if `resilience()` is reworked to load once.
- **No algorithmic change**: `resilience()` and `find_bridges()` stay as
  they are; the existing toy test (path + triangle) already pins the
  cross-reference semantics.
- **Acceptance**: `make graph-mst-resilience` prints nodes, components,
  forest edges, full-graph bridges, backbone bridges + percentage, the
  per-component table and the bridge pair list; `TestMakefileHelpCompleteness`
  green; `pytest tests/test_l1_mst.py` green.

  **Measured 2026-12-19 (live):** nodes 24,376 | components 155 |
  forest edges 24,221 | full-graph bridges 12,214 | backbone ties that
  are true bridges 12,214 (50.4% of forest; the #460 reading was 82.7%
  at the smaller 2026-10-31 graph). Main component: 21,694 nodes with
  10,488 bridges. Makefile help gate: 2 passed.

### S2 — Close the group/index records (documentation)

- `doc/design/ontology.md:355-358`: replace the "group does not [have a
  convergence pass]" limitation with the as-built record
  (`prune_stale_group_edges` for whole-label staleness +
  `compact_group_membership` for member-level staleness, landed #460 S2;
  `family:*`/`mnc:*` seeds exempt from compaction).
- `doc/improvements/pending.md`: annotate the #460 entry so the three
  lanes read closed-or-opted-in with their live numbers (MST: 24,376
  nodes / 155 components / 24,221 forest edges / total weight 26,672.920,
  0.006 s scipy leg, measured 2026-12-19; matching: 1,141/6,770; index:
  OPT-IN per ontology.md §`index`).
- **Acceptance**: md-lint clean; no semantic code change.

### S3 — Delete the zero-caller Rust trial binaries (operator call)

- `Rust/embed_cache/src/bin/sha_s2.rs`, `Rust/embed_cache/src/bin/trial.rs`,
  `Rust/cosine_knn/src/bin/trial.rs` + their `[[bin]]` entries in the two
  `Cargo.toml`s + `Cargo.lock` refresh.
- Verified 2026-12-19: zero references outside the `Cargo.toml` declarations
  (`grep -rn "sha_s2\|trial" Makefile helpers/ tests/` → nothing).
- **Acceptance**: `cargo build --workspace` and `cargo test --workspace`
  green after removal; no other bin lost.
- **Operator call**: if any of these is a keep-for-forensics bench,
  say so and it stays; otherwise deletion.

  **EXECUTED 2026-12-19 (operator go).** The three `.rs` files deleted
  (the empty `Rust/cosine_knn/src/bin/` removed; `embed-cache-lookup.rs`
  kept), `[[bin]]` entries dropped from `Rust/embed_cache/Cargo.toml` and
  `Rust/cosine_knn/Cargo.toml`, `Cargo.lock` unchanged (no dependency was
  bin-only). The name sweep found and fixed live doc references:
  `Rust/cosine_knn/src/lib.rs:71` (trial.rs pointer), `Rust/cosine_knn/README.md`
  (trial-harness bullet), `Rust/embed_cache/README.md` (trial/sha_s2 bullets
  + the sha_s2 build example → embed-cache-lookup; the S2 parity-trial note
  now says the harness was removed). Validation: `cargo check -p embed_cache
  -p cosine_knn --all-targets` clean (3.76 s); `cargo test -p embed_cache
  -p cosine_knn` → cosine_knn 11 unit + 8 property, embed_cache 11, all
  passed. Full-workspace test not re-run (box busy with the multi-hour embed
  workflow; the two touched crates are green in isolation).

### S4 — `db_engine_2k` perf leg: measure and decide (operator call)

- Run the perf leg once on a quiet box (`make perf` or the targeted leg),
  record the 2k and 10k wall times, and decide: keep both, drop 10k, or
  drop 2k as redundant.
- **Acceptance**: a recorded number pair in `pending.md`; the benchmark
  file edited only on the operator's pick.
- **PARKED 2026-12-19**: the operator is running a multi-hour embed
  workflow; timing on a loaded box would be noise. Resume on a quiet box.
- **EXECUTED 2026-12-24**: measured with
  `helpers/bench/db_engine_write_bench.py` on box load ~3.4
  (executemany / bulk_rewrite):
  `db_engine_10k` 5.3697 / 5.7994 / 5.5619 s · 0.4266 / 0.3287 / 0.2981 s;
  `db_engine_2k` 1.1586 / 1.1982 / 1.1260 s · 0.2623 / 0.2506 / 0.2607 s.
  Decision: **drop `db_engine_2k`** as redundant (same script and code path;
  the 10k leg has lower relative noise and catches the per-row autocommit
  class at ~70 s vs ~14 s). `tests/run_perf_benchmarks.py` keeps
  `db_engine_10k` with its 12.0 s budget; the numbers are recorded in
  `pending.md`.

## 3. Acceptance criteria & shakedown

1. **S1**: `make graph-mst-resilience` runs and prints the full census;
   Makefile help gate green; `test_l1_mst.py` green; `graph-stats` wall
   recorded before/after if the stats line lands.
2. **S2**: md-lint clean; the ontology limitation note now states the
   as-built convergence passes.
3. **S3**: `cargo test --workspace` green after deletion (operator go).
4. **S4**: the 2k-vs-10k numbers recorded (operator go).

Targeted suites only per the arc rule (`doc/procedures/gates.md`): no
full gate; the touched Makefile target is covered by the help gate.

## 4. Non-goals

- No change to `resilience()` or the bridge algorithm.
- No addition of `index` to any default centrality scope.
- No `graph_analytics` writes.
- No resurrection of the motif census (U5 of #460 stays rejected: the
  2026-11-20 measurement of 1,258,775 3-node motifs with 17.0% cross-edge
  multiplicity is period-panel duplication, and the clique-expansion
  trigger fired 2026-11-30 with no signal).
