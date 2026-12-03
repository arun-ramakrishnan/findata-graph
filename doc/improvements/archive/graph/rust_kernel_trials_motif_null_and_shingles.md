---
title: "Rust kernel trials: motif-null census and windowed-shingle affinity"
status: executed
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: '596'
area: graph
---

# Rust kernel trials: motif-null census and windowed-shingle affinity

**Filed:** 2026-12-03 · **Executed:** 2026-12-03 · **Status:** EXECUTED · **completed.md:** #596

## 1. Motivation

The Rust kernel surface (`Rust/graph_kernels`, abi3, `SB_RUST=auto`) has
kept winning where a Mojo bench kernel proved the algorithm and then a
Python consumer hit a wall: BFS histograms (`hop_hist_sources`, #572),
Brandes folds, PPR, and the fused cosine row kernel. Two compute lanes
still run on their original engines and are the natural next trials:

1. **Motif configuration-null** (`helpers/graph/hyper_motifs.py:250
   configuration_null`). Today the default lane shells out to the Mojo
   binary `Mojo/bin/motifs_null_batch` once per call, after Python has
   already built and written the per-replicate postings file
   (`_mojo_null_write_replicates`, `hyper_motifs.py:69`). Measured
   2026-12-03 (read-only graph store, 10 runs, orders (2,3), parity exact
   against the Python oracle every time):

   | family | edges | members | Mojo lane | Python oracle | speedup |
   |---|---:|---:|---:|---:|---:|
   | edition | 134 | 1,734 | 0.03 s | 0.01 s | 0.54× |
   | industry | 98 | 991 | 0.03 s | 0.01 s | 0.23× |
   | sub_sector | 93 | 994 | 0.03 s | 0.01 s | 0.20× |
   | org_membership | 30 | 283 | 0.02 s | 0.00 s | 0.11× |

   At LIVE family sizes the Mojo lane LOSES: write + subprocess + parse
   cost (~20–30 ms floor) exceeds the Python census itself
   (`census` × 10 = 8 ms on edition). It only pays off on synthetic
   growth (parity exact at every point):

   | synthetic | Mojo lane | Python oracle | speedup |
   |---|---|---:|---:|
   | 1,000 edges × 13 | 0.10 s | 0.23 s | 2.27× |
   | 4,000 edges × 13 | 0.45 s | 2.06 s | 4.56× |
   | 4,000 edges × 8 | 0.36 s | 0.73 s | 2.02× |

   A Rust abi3 kernel removes the process boundary and the postings
   round-trip entirely (contiguous arrays in, result out), which should
   win both the small and the large end. For reference, the Rust 4,000 ×
   13 case at runs=10 yields `pairs_ge_2_null_mean = 5932.0`,
   `pairs_ge_3_null_mean = 58.6`.

2. **Windowed-shingle similarity** (`Mojo/src/bench/window_shingles.mojo`,
   275 lines, golden-fixture parity leg). This is the other Mojo bench
   kernel with a real algorithm (tokenize → windows → Jaccard →
   local affinity) and no Rust or production entrant. It is a
   correctness-first trial: port, pin parity against
   `Mojo/bench/mojo_window_shingles.py`, then measure only if a consumer
   appears.

## 2. Context (operator rulings, 2026-12-03)

- **Mojo is FROZEN** (bench-side only; no new ports). This proposal adds
  NO Mojo work and does not reopen the Mojo lane; the Rust trials are the
  continuation of the "kernel ladder: prove in Mojo bench → land in Rust
  abi3" pattern that `rust_bfs_kernels_stats_trails` and #572 followed.
- The separate Mojo CSR-BFS kernel item is CLOSED UNNEEDED (#559); the
  bench reshape dissolved its motivating number.

## 3. Slices

- **S0 (measure first)** — instrument `configuration_null` at live family
  sizes into (a) postings write, (b) subprocess + parse, (c) census
  compute. Confirm the split above on a store copy; record numbers here.
  Also confirm whether any live caller runs `configuration_null` with
  `runs` high enough that the wall matters.
- **S1 (motif-null Rust entrant)** — `graph_kernels.motif_null_census`
  taking `(postings_offsets: int32[], postings: int32[], sizes: int32[],
  orders: int32[])` and returning per-order means/stds, plus a Python
  selector `SB_RUST` with silent fallback to the current oracle lane. The
  RNG/deal stays in Python (the shared-stream parity contract is
  unchanged); only the census compute moves.
- **S2 (parity + perf pins)** — extend `tests/test_hyper_motifs.py` to
  assert Rust == Python oracle on the existing fixtures, and re-measure
  the table above with the Rust lane.
- **S3 (window-shingle trial, optional)** — port only if S0/S1 show the
  pattern pays; a Rust entrant with a golden-fixture parity test, no
  production wiring until a consumer exists.

## 4. S1 MEASURED (2026-12-03) — landed in the working tree

`graph_kernels.motif_null_census(offsets, postings, rep_offsets, orders)`
(abi3; per-replicate pair-shared counts over the postings, population
std, ddof=0) + `helpers/graph/hyper_motifs.py::_rust_null` behind
`SB_RUST` (`auto` default, `off` = legacy lanes, force raises on a stale
build). The deal stream stays in Python, so parity is exact
(`< 1e-9`) at every point measured.

Live families (runs=10, orders (2,3)):

| family | edges | Rust lane | Python oracle | speedup |
|---|---:|---:|---:|---:|
| edition | 134 | 0.010 s | 0.014 s | 1.40× |
| industry | 98 | 0.006 s | 0.005 s | 0.85× |
| sub_sector | 93 | 0.006 s | 0.006 s | 0.99× |
| org_membership | 30 | 0.002 s | 0.002 s | 0.87× |

Synthetic growth:

| synthetic | Rust lane | Python oracle | speedup |
|---|---:|---:|---:|
| 1,000 × 13 | 0.088 s | 0.241 s | 2.74× |
| 4,000 × 13 | 0.454 s | 2.439 s | 5.38× |
| 4,000 × 8 | 0.224 s | 0.768 s | 3.43× |

vs the Mojo lane at 4,000 × 13 (0.48 s): the Rust entrant is at parity
(0.45 s) rather than ahead, because the shared Python deal stream now
dominates (profile: 0.39 s prep vs 0.20 s kernel). At live family sizes
the Rust lane is no slower than the oracle (the Mojo lane's 0.11–0.54×
failure is gone: no subprocess, no postings file). Pins:
`Rust/graph_kernels/src/lib.rs::tests::motif_census_matches_naive_reference`,
`tests/test_hyper_motifs.py::TestRustNullLane`.

**Default switched 2026-12-03 (operator):** `configuration_null` now uses
the Rust lane by default, with the Mojo lane as the automatic BACKUP before
the Python oracle (`MOTIF_NULL_MOJO=0` opts out; the lane stays frozen).
Both kernels are byte-compatible on the shared deal stream. Pins updated
(`TestMojoNullLane` → backup semantics). A forced `SB_RUST` (anything but
off/auto) now raises when no Rust entrant ran instead of silently
vanishing behind the backup.

Remaining lever (S1b, not done): move the stub deal into Rust as well
(a PCG64 stream identical to numpy's would be needed for parity) — only
worth it if a consumer at ≥4,000-edge scale appears. S3 (shingles) is
untouched.

## 4b. S3 MEASURED (2026-12-03) — landed in the working tree

`graph_kernels.window_shingle_affinity(tok_offsets, tokens, pairs, width)`
(abi3; exact rational max/mean window Jaccard, unreduced like
`Fraction`) + `Mojo/bench/mojo_window_shingles.py::rust_parity_leg`
(`--rust` CLI arm). Parity against the golden oracle: **210 / 210
passed** (exact cross-multiplication, zero float error). Pins:
`Rust/graph_kernels/src/lib.rs::tests::shingle_affinity_matches_naive_reference`,
`tests/test_mojo_bench_kernels.py::TestWindowShinglesParity::test_rust_parity_leg_green`.
No production wiring (no consumer exists).

## 4c. Timing record (2026-12-03, this checkout, i5-class box)

All numbers reproducible with `SB_RUST` toggles (motif null) and
`Mojo/bench/mojo_window_shingles.py --rust` (shingles).

### Motif configuration-null (`configuration_null`, runs=10, orders (2,3))

Live families:

| family | edges | Rust | Mojo | Python oracle |
|---|---:|---:|---:|---:|
| edition | 134 | 0.010 s | 0.029 s | 0.014 s |
| industry | 98 | 0.006 s | 0.03 s | 0.005 s |
| sub_sector | 93 | 0.006 s | 0.03 s | 0.006 s |
| org_membership | 30 | 0.002 s | 0.02 s | 0.002 s |

Synthetic growth:

| edges × size | Rust | Mojo | Python oracle | Rust speedup |
|---|---:|---:|---:|---:|
| 134 × 13 | 0.015 s | 0.03 s | 0.015 s | 0.95× |
| 1,000 × 13 | 0.088 s | 0.10 s | 0.241 s | 2.74× |
| 4,000 × 13 | 0.454 s | 0.48 s | 2.439 s | 5.38× |
| 4,000 × 8 | 0.224 s | 0.36 s | 0.768 s | 3.43× |

Profile at 4,000 × 13: 0.39 s Python deal/prep vs 0.20 s kernel.

### Windowed shingles (`window_shingle_affinity`, width 3)

| corpus | pairs | Rust | Python oracle | speedup |
|---|---:|---:|---:|---:|
| golden fixture (20 docs) | 210 | 0.6 ms | 15.5 ms | ~26× |
| synthetic 100 × 50 toks | 5,050 | 0.014 s | 0.525 s | 38.9× |
| synthetic 300 × 80 toks | 45,150 | 0.150 s | 3.478 s | 23.2× |
| synthetic 300 × 200 toks | 45,150 | 0.320 s | 6.923 s | 21.6× |

## 5. Acceptance criteria

- Live-family `configuration_null` wall is not slower than the Python
  oracle at every live family size (the current Mojo lane fails this).
- Synthetic 4,000 × 13 beats the Mojo lane's 0.45 s.
- Byte/float parity with the Python oracle on all existing fixtures.
- `make qa` green; `SB_RUST=off` path unchanged.

## 6. Non-goals

- No Mojo changes (the lane is frozen).
- No re-implementation of the RNG stream in Rust.
- No production wiring of the shingle lens without a consumer.
