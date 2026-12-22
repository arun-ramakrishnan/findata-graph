---
title: "Rust compiler tools: rustdoc warning gate, coverage lane, and the Miri/ASan decision"
status: deferred
filed: "2026-12-22"
executed: "2026-12-22"
completed_md: "622"
area: "Makefile, tests/test_lint_gates.py, Rust/graph_kernels/src/lib.rs, doc/local/engineering/rust_analyzers.md"
slices:
  - id: S1
    title: "rustdoc warning gate (make rust-doc + qa pytest leg)"
    status: executed
    executed: "2026-12-22"
  - id: S2
    title: "Coverage lane (make rust-coverage, advisory)"
    status: executed
    executed: "2026-12-22"
  - id: S3
    title: "Miri final take + manual forensic recipe (documented, no gate)"
    status: executed
    executed: "2026-12-22"
  - id: S4
    title: "ASan manual lane recipe (documented; needs nightly, so deferred under the stable-only pin policy)"
    status: deferred
  - id: S5
    title: "TSan park + LVing decline recorded"
    status: executed
    executed: "2026-12-22"
  - id: S6
    title: "Toolchain pin bump 1.99.1 → 1.100.1 (stable; operator go)"
    status: executed
    executed: "2026-12-22"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Rust compiler tools: rustdoc warning gate, coverage lane, and the Miri/ASan decision

**Date:** 2026-12-22 · **Status:** EXECUTED (S4 deferred) ·
**Area:** `Makefile`, `tests/test_lint_gates.py`,
`Rust/graph_kernels/src/lib.rs`, `Rust/rust-toolchain.toml`,
`doc/local/engineering/rust_analyzers.md`
**Follows:** `doc/local/engineering/rust_analyzers.md` (2026-12-22
assessment of TSan / Miri / LVing)

## 1. Motivation

The 2026-12-22 Rust analyzer assessment asked whether we should add a
UB/data-race detector on top of the existing Rust build tools
(`rustfmt` qa gate, `clippy -D warnings`, `cargo-deny`, `cargo-audit`,
`cargo test --workspace`). The assessment concluded that the heavyweight
detectors are mostly a poor fit (Miri cannot see our AVX2 intrinsics;
TSan has no shared-mutable state to find; LVing is a Docker/Neo4j
research stack), but it also exposed two *plain compiler tools* that are
cheap, deterministic and cover real blind spots:

1. **rustdoc warnings are ungated.** Nothing runs `cargo doc`, so broken
   intra-doc links rot silently in the heavily-documented `graph_kernels`.
2. **No coverage measurement.** `cargo-llvm-cov` and the `llvm-tools`
   component are now installed, but nothing reports which lines (in
   particular the `unsafe` SIMD blocks) the tests actually exercise.

This proposal lands those two, records the final Miri decision, and keeps
the sanitizer lanes as documented manual recipes rather than gates.

## 2. Evidence (measured 2026-12-22, this box)

| Configuration | Result | Verdict |
|---|---|---|
| `RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps` (before) | 4 warnings in `Rust/graph_kernels/src/lib.rs`: unresolved links `d` (×2), `diameter`, and `BfsScratch` → private `bfs_hist`; docs failed | gate has real signal — adopt |
| same (after the doc fixes) | clean, docs generated | green |
| `cargo test --workspace --doc` | 0 doc-tests in all three crates | doc-tests add nothing yet |
| `make rust-coverage` (first run) | see §Appendix for the summary line; HTML at `Rust/target/llvm-cov/html/index.html` | advisory lane works |
| `cargo +nightly miri` availability | no miri component for the pinned `1.99.1` toolchain; nightly install required | cannot be a qa leg |
| installed cargo helpers | `cargo-audit`, `cargo-clippy`, `cargo-deny`, `cargo-fmt`, `cargo-llvm-cov`, `cargo-miri`, `cargo-tauri`; `llvm-tools` component installed 2026-12-22 | coverage unblocked |

## 3. Design

### S1 — rustdoc warning gate (executed 2026-12-22)

- **Makefile**: `rust-doc` target
  (`RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps`), the
  alphabetical `@echo` help line, and the `.PHONY` entry
  (`TestMakefileHelpCompleteness` enforces both).
- **qa test**: `tests/test_lint_gates.py::test_rust_doc_footprint_clean`
  runs the same probe and SKIPs cleanly without cargo (frozen-toolchain
  machines stay green), matching the rustfmt gate's shape.
- **Doc fixes**: `Rust/graph_kernels/src/lib.rs` module doc now backticks
  `hist[d]` / `hist[diameter]` (bare `[d]` was parsed as an intra-doc
  link), and `BfsScratch`'s doc names `bfs_hist` as plain code instead of
  a private intra-doc link.
- **Acceptance**: `make rust-doc` clean; `pytest
  tests/test_lint_gates.py::test_rust_doc_footprint_clean` green;
  Makefile help gate green.

### S2 — coverage lane (executed 2026-12-22)

- **Makefile**: `rust-coverage` target
  (`cargo llvm-cov --workspace --html --output-dir target/llvm-cov`),
  advisory only, SKIPs with an install hint when `cargo-llvm-cov` or the
  `llvm-tools` component is missing.
- **Why advisory, not a gate**: coverage is a measurement, not a
  pass/fail property; a threshold would be arbitrary. Its job is to show
  whether the `unsafe` SIMD blocks have driving tests.
- **Caveat (documented)**: the numbers move with test selection and
  toolchain, so compare only like-for-like runs; `llvm-tools-preview`
  must be installed (`rustup component add llvm-tools`).

### S3 — Miri: final take (executed: decision + recipe recorded)

**Not integrated.** Miri is the best of the three candidates at what it
does (aliasing-model / Stacked-or-Tree-Borrows UB), but it cannot see the
code that carries our risk: the AVX2/SSE intrinsic blocks in
`cosine_knn/src/lib.rs` and `graph_kernels/src/lib.rs` are unsupported
under Miri. It also needs a nightly toolchain (the workspace pins
`1.99.1`) and `-C target-cpu=native` friction. What it *would* check is
safe-Rust glue the borrow checker already guards. Keep the manual recipe
in `doc/local/engineering/rust_analyzers.md` for a future UB
investigation; do not wire a target.

### S4 — ASan manual lane (deferred: nightly-only)

ASan covers the concrete OOB class that matters for the `unsafe` slice
loads (`_mm*_loadu_ps` over `&[f32]`), but it needs a nightly toolchain
(`-Zsanitizer`, `-Zbuild-std`). Operator constraint (2026-12-22): pin
upgrades are stable releases only, so this lane is **deferred** until a
nightly is ever installed ad hoc. Recipe (from `Rust/`, with `--target` so
flags do not leak into build scripts, and **without** `JEMALLOC=1`):

```bash
RUSTFLAGS="-Zsanitizer=address" cargo +nightly test -Zbuild-std \
  --target x86_64-unknown-linux-gnu -p cosine_knn -p graph_kernels --lib
```

- **Acceptance**: one clean run on a quiet box, output recorded in
  `rust_analyzers.md`; still a manual lane, never a gate.

### S5 — TSan park + LVing decline (executed: decision recorded)

- **TSan**: parked. The workspace has no shared-mutable state, no
  atomics, no manual threads; rayon's disjoint-range work is data
  parallel. Revisit only if real shared-mutable concurrency appears.
- **LVing**: declined. It is a research CPG over LLVM IR with a
  Docker/Neo4j stack; disproportionate to 3 crates / ~3,435 LOC.

### Jemalloc (documented caveat, not a slice)

The repo's jemalloc is the Makefile `LD_PRELOAD` for Python recipes
(`Makefile:20-31`, `JEMALLOC=1`, `make app-server`), not a Rust
dependency. Sanitizer lanes must run without it (the runtime must own
`malloc`); Miri is unaffected. Operator decision 2026-12-22: leave
Rust-side jemalloc out for now. Recorded in `rust_analyzers.md`.

### S6 — Toolchain pin bump 1.99.1 → 1.100.1 (executed 2026-12-22)

`Rust/rust-toolchain.toml` channel bumped to the newest **stable**
(1.100.1, released 2026-11-25) on operator go; the stable-only policy
means never a nightly pin (so Miri/ASan/TSan stay unreachable, S3/S4).
Validation on 1.100.1: `make rust-format` (no file changes),
`make rust-doc` clean, `make rust-clippy` clean (only pre-existing
manifest notes: `embed_cache/Cargo.toml` lists `duckdb` and `openssl`
as unused deps), `make rust-test` green (11 + 8 + 11 + 17 + 9 tests),
`make rust-coverage` rc=0. `Cargo.lock` unchanged.

## 4. Acceptance criteria & shakedown

1. **S1**: `make rust-doc` clean; the new pytest test green; help gate
   green.
2. **S2**: `make rust-coverage` produces `Rust/target/llvm-cov/html/`;
   SKIP message with the install hint when the tools are absent.
3. **S3/S5**: the decisions and recipes are recorded in
   `doc/local/engineering/rust_analyzers.md`.
4. **S4**: optional; one recorded clean ASan run before it is called done.

Targeted suites only per the arc rule (`doc/procedures/gates.md`):
`pytest tests/test_lint_gates.py tests/test_static_checks.py::TestMakefileHelpCompleteness`.

## 5. Non-goals

- No sanitizer or Miri target in `make qa`.
- No Rust-side jemalloc adoption.
- No `cargo-geiger` / `cargo-machete` / `cargo-udeps` / `cargo-fuzz`
  wiring (geiger and machete are trivial to add later; udeps needs
  nightly; fuzz has no fuzzable boundary yet).
- No AVX2 code rewrite to make it Miri-visible.

## Appendix

`make rust-coverage` summary (2026-12-22, second run on the bumped
1.100.1 pin; `cargo llvm-cov report --summary-only`):

```text
Filename                                  Lines        Cover
cosine_knn/src/lib.rs                         490    70.00% (147 missed)
embed_cache/src/bin/embed-cache-lookup.rs       32     0.00% (32 missed)
embed_cache/src/lib.rs                        192    96.35% (7 missed)
graph_kernels/src/lib.rs                     1804    52.77% (852 missed)
TOTAL                                        2518    58.78% (1038 missed)
```

The earlier 1.99.1 run read TOTAL 61.87% (956/2507 missed) with
`embed_cache` lib at 100%. The delta is instrumentation, not test loss:
LLVM 23 on 1.100.1 maps more regions (4905 vs 4774) and instruments
panic/error paths separately, so compare only like-for-like toolchain
runs. Reading: `embed_cache` (the Rust-native path) is near-fully
covered; `graph_kernels` (~53%) is the actionable gap (parallel BFS/PPR
kernels are exercised, many helpers are not); the `embed-cache-lookup`
bin is 0% because its integration path is driven from the Python tests,
not `cargo test`.
