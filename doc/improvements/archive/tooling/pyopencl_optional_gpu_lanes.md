---
title: "Optional pyopencl GPU lanes — measured triage of HD 530 reuse"
status: deferred
filed: "2026-12-03"
executed: "2026-12-03"
completed_md: "597"
area: "tooling"
slices:
  - id: S1
    title: "Optional dependency + fail-open selector contract"
    status: deferred
  - id: S2
    title: "Cosine KNN default: Rust abi3 (pyopencl fallback parity)"
    status: deferred
  - id: S3
    title: "Reuse existing OpenCL C kernels from Python (bench-only)"
    status: deferred
  - id: S4
    title: "Lane census and trigger-gated revisit record"
    status: deferred
  - id: S5
    title: "CPU OpenCL device trial on Skylake vector units"
    status: executed
    executed: "2026-12-03"
  - id: S6
    title: "opencl3 Rust backend vs pyopencl fallback harness (ocl rejected)"
    status: deferred
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Optional pyopencl GPU lanes — measured triage of HD 530 reuse

**Date:** 2026-12-03 · **Status:** DEFERRED — ARCHIVED 2026-12-03
(evaluation-only; no production promotion) ·
**Area:** `Mojo/src/gpu/`, `helpers/core/`, `helpers/graph/`,
`helpers/maintenance/rebuild_script_search.py`, `app.py`

## 1. Motivation

User (2026-12-03): "we have been trying for a long time to use our iGPU via
Mojo. But is there a chance to use it via rust/python to enhance
performance." `master_query` / `convo_query` / direct reads found a complete
prior record: the HD 530 was made reachable through a Mojo Level Zero shim,
but every real workload sat below the measured GPU crossover; Rust CPU SIMD
landed the actual production win; pyopencl was measured once (2026-08-31) and
never wired. The user then authorized installing pyopencl into the venv and
asked for a proposal plus an investigation of other lanes.

`uv pip install --python .venv/bin/python pyopencl` resolved
`pyopencl 2026.1.5`, `pytools 2026.1.1`, `siphash24 1.9`; `clinfo` shows
Intel HD Graphics 530, driver 24.35.030872, 24 EUs, 12.79 GiB unified.
This is a **venv-only install** — no tracked dependency or production path
has changed.

## 2. Evidence (measured 2026-12-03, this box, unless dated otherwise)

| Configuration | Result | Verdict |
|---|---|---|
| Cosine KNN, live shape 705×512 f32, k=10, matrix resident, 30 runs | rust abi3 best **0.044 ms** / avg 0.046; numpy 0.303 / 0.319; pyopencl (resident buffers + D2H + argsort) 0.279 / 0.343 | Rust wins ~6× over pyopencl; top-5 indices identical on all three legs |
| Reuse `Mojo/src/gpu/stats_reduce.cl` `reduce_stats` from Python, n=1M f32, resident, 30 runs | OpenCL best **0.958 ms** / avg 1.059; numpy `sum+dot` 0.319 / 0.351; sums −0.697601 vs −0.697571, sumsq 999533.75 vs 999531.31 (float32 reduction order) | Kernel compiles unmodified via pyopencl, but 4 MB input is far below the dispatch floor |
| Historical 1232×384 (`doc/local/perf/perf_skills.md:162-185`, 2026-08-31) | pyopencl kernel-only 0.186–0.187 ms vs numpy 0.269 (~1.4×), e2e 0.24–0.27; 4928×384 1.2×; 8192×384 tied; 4096×768 0.8× | Shape-dependent; benefits only the Python-list fallback (~130 ms), never the native paths |
| Real-corpus roofline (`doc/improvements/archive/tooling/skylake_igpu_eval.md:30-46, 91-97`) | dispatch floor ~1.15 ms; crossover 17–67 MB; honest production bar ≥50 MB; live matrix 25.4 MB, graph 0.59 MB, corpus 24.9 MB | Routing unchanged by measurement; GPU wins big only on ALU-heavy kernels (L3 transcendental 16.5×) and multi-pass residency (1.4–1.5×) |
| Historical Rust SIMD cosine (`doc/improvements/archive/graph/rust_cosine_knn_port.md:88-108`) | live 705×512 pure 33.3 ms → numpy 2.76 → rust abi3 1.12 (30×) at the time of that arc | Rust CPU SIMD is the already-landed leg; pyopencl does not accelerate it |
| CPU OpenCL device availability (2026-12-03) | Operator installed `pocl-opencl-icd` for S5: `Platform #1: Portable Computing Language` / `cpu-haswell-Intel(R) Core(TM) i5-6500 CPU @ 3.20GHz` appeared beside the HD 530. Package then uninstalled (900 MB disk), so CPU device is absent again. Host has AVX2/SSE4.2, no AVX-512 | CPU device was measured (S5 executed, no-go vs rust abi3/numpy); reinstall on demand; see timing ledger and §CPU-angle |
| Rust OpenCL crate (2026-12-03, [docs.rs/opencl3](https://docs.rs/opencl3/latest/opencl3/)) | `opencl3 0.12.4` (Apache-2.0, built on `cl3`, default `dynamic` feature) exposes OpenCL 1.2 objects — Platform/Device/Context, Program/Kernel, Buffer/Image, SVM, CommandQueue/Event — across CPUs and GPUs | No license or API blocker; still needs an ICD and a re-targeted kernel, and inherits the same dispatch-floor gate |
| Mature Rust OpenCL stack (2026-12-03, [github.com/cogciprocate/ocl](https://github.com/cogciprocate/ocl)) | `ocl 0.19.7` (2024-03-27, MIT OR Apache-2.0, 494,791 downloads, 783 stars, 1,438 commits); `ocl-interop 0.1.6` (2023-10-10, GL-context interop, 23,394 downloads, 104 code lines) | **REJECTED** (operator ruling 2026-12-03): less current OpenCL support, dormant interop subcrate, and `cl-sys` link failure on this host; see `doc/local/evaluations/opencl_assessment.md` |

### Timing ledger (all measured 2026-12-03, ms)

| Leg | Backend | Best | Avg | Verdict |
|---|---|---:|---:|---|
| Cosine 705×512, k=10 | rust abi3 | **0.044** | 0.046 | **default** |
| | numpy | 0.303 | 0.319 | baseline |
| | pyopencl GPU | 0.279 | 0.343 | fallback only (~6× slower) |
| | pyopencl PoCL CPU | 0.192–0.230 | 0.232–0.295 | no-go (~4× slower) |
| `reduce_stats`, 1M f32 | numpy `sum+dot` | **0.319** | 0.351 | baseline |
| | pyopencl GPU, kernel-only | 0.902 | 1.023 | no D2H |
| | pyopencl GPU, e2e | 0.958 | 1.059 | incl. D2H partials |
| | opencl3 GPU, kernel-only | — | 1.236 / 1.245 | same kernel, no D2H |
| | pyopencl CPU, kernel-only | 2.999 | 3.687 | no-go (~10× slower) |
| | pyopencl CPU, e2e | 3.046 | 3.709 | no-go |
| | opencl3 CPU, kernel-only | — | 6.936 | no-go |
| JIT compile (PoCL CPU) | cosine | 693 first / 47 cached | — | reported separately |
| | reduce | 212 first / 38 cached | — | reported separately |

All timings are best/avg over 30 runs after 5 warmups; OpenCL kernel
sources are recompiled at runtime from `Mojo/src/gpu/*.cl`.

Sources located by the required query first: `master_query` hits
`doc/local/notes/rust_ports.md:22` (GPU-intensive area census),
`doc/local/perf/perf_skills.md:105,123,162` (OpenCL update + pyopencl
assessment), `doc/improvements/archive/tooling/skylake_igpu_eval.md`;
`convo_query` recovered the 2026-09-20 roofline/zero-copy sessions
(`ses_f41646295ffeAOt7Sb9cit30Bq.parquet`). Direct reads verified
`helpers/maintenance/rebuild_script_search.py:1775-1857`,
`helpers/graph/layout.py:47-49,97-127,260-285,402-422`,
`helpers/graph/scipy_bridge.py:282-358`, `app.py:875,1098-1109`, and
`Mojo/src/gpu/*.cl`.

**Reading of the numbers:** pyopencl is not a Rust accelerator. It is a
separate Python-side OpenCL backend that can only be chosen *instead of* the
Rust/native leg; at every current production shape it is slower. Its only
surviving value is (a) an independent parity oracle and (b) a **fallback**
tier only when native legs are unavailable — operator ruling 2026-12-03:
pyopencl is fallback-only, never a production default.

## 3. Lane census — which lanes can actually use pyopencl

| Lane | Current path | pyopencl fit | Verdict |
|---|---|---|---|
| Cosine/KNN: `rebuild_script_search.py::_cosine_rank_rows:1793`, `app.py:875/1098`, `get_tickers.py`, `enrich_relations.py` | **rust abi3 is the default** → numpy → pure fallback; `vec0` C KNN and DuckDB VSS remain native primaries | pyopencl is compile-ready but slower than rust at live shape; used only when native legs are absent | **S2 pins Rust abi3 as default; pyopencl fallback-only** |
| Reduction: `Mojo/src/gpu/stats_reduce.cl` (`reduce_stats`, `reduce_stats_gs`) | Mojo-only harness over 1M floats (4 MB) | Compiles unmodified under pyopencl (measured); 3× slower than numpy here | **S3 bench/parity only; no production consumer** |
| ALU roofline: `Mojo/src/gpu/roofline_real.cl` (`roofline_l1/l2/l3`) | Experiment kernels; L3 transcendental measured 16.5× GPU at 25 MB | Best theoretical fit, but no production kernel does this math at scale | **Trigger-gated; revisit when an ALU-heavy lane arrives** |
| Resident matrix tuning: `Mojo/src/gpu/tune_real.cl` (`tune_f4/f8/f16/f4_unroll`) | 16,560×384 (25.4 MB), f4@group-64 21.4 GB/s H2D-excluded | Directly reusable from Python; still below floor | **Trigger-gated at >50 MB** |
| FA2 layout repulsion: `helpers/graph/layout.py:97-127,260-285` | Rust `graph_kernels.fa2_repulsion_force` (83.9→7.7 s), numpy fallback | Graph projection 0.59 MB; ~30× below floor | **No** — CPU SIMD already won |
| All-universe closeness/harmonic: `helpers/graph/scipy_bridge.py:282-358` | dijkstra + 256×22.8k float64 block (47 MB), then int32 hop histogram (Rust/SIMD) | Near the size bar but dijkstra dominates; Gen9 FP64 is 1/64 rate | **No** without a new float32 reformulation |
| Hypergraph incidence / motifs | ~0.048 MB incidence store | Orders of magnitude below floor | **No** |
| Embedding inference: `helpers/core/local_embedder.py` | llama.cpp GGUF C++ forward | No OpenCL entry point; machine-local model path | **No** |

### CPU-device angle — measured NO-GO (S5 executed 2026-12-03)

pyopencl and opencl3 target *any* OpenCL device, not just the iGPU. The
operator installed `pocl-opencl-icd`; `clinfo -l` now reports
`Platform #1: Portable Computing Language` /
`cpu-haswell-Intel(R) Core(TM) i5-6500 CPU @ 3.20GHz`, alongside the HD 530.
PoCL compiles OpenCL C kernels to host AVX2/SSE4.2 (no AVX-512 here) — the
same vector family the Rust `graph_kernels`/`cosine_knn` abi3 legs already
use, with JIT + host scheduling stacked on top.

Measured 2026-12-03 (5 warmups, 30 runs, best/avg):

| Leg | PoCL CPU via pyopencl | Incumbent | Verdict |
|---|---|---|---|
| Cosine 705×512 e2e | 0.192 / 0.232 ms (avg range 0.232–0.295) | rust abi3 0.044; numpy 0.303 | ~4× slower than rust → no promotion |
| `reduce_stats` 1M kernel-only | 2.999 / 3.687 ms | numpy `sum+dot` 0.319 / 0.351 | ~10× slower |
| `reduce_stats` 1M e2e | 3.046 / 3.709 ms | numpy 0.319 / 0.351 | no-go |
| `reduce_stats` via opencl3 CPU smoke | 6.936 ms avg | opencl3 GPU 1.245 ms | Rust CPU leg still wins decisively |

JIT compile was 693/212 ms on first build, 47/38 ms cached — reported
separately, never folded into steady-state. S5 is **executed as a measured
no-go**; the CPU-device option stays in the trigger registry, and pyopencl
remains fallback-only. The operator then uninstalled `pocl-opencl-icd`
(900 MB disk), so the CPU device is no longer present; reinstall on demand if
a trigger fires. This is a separate backend from the Rust leg — it cannot
"speed up Rust", it can only compete with it.

### Rust OpenCL via `opencl3` (`ocl` rejected)

User (2026-12-03): "btw we do have Rust OpenCL:
<https://docs.rs/opencl3/latest/opencl3/> ... what stops us from using that",
then "actually i found mature stack here: <https://github.com/cogciprocate/ocl>
— Supports ogl interop and other stable features", then the ruling "so lets
reject ocl repo and use this vs pyopencl". The full comparison is
`doc/local/evaluations/opencl_assessment.md`. Summary:

- **`opencl3 0.12.4` selected** — Apache-2.0, OpenCL 3.0 host API (2.x/3.0
  opt-in via features), dynamic loader via `cl3` (no `-lOpenCL` dev symlink
  required; smoke build + HD 530 run passed), released 2026-10-24.
- **`ocl 0.19.7` rejected** — mature and MIT/Apache-2.0, but OpenCL 1.1/1.2-era
  spec reach, `ocl-interop 0.1.6` is a 104-line subcrate last released
  2023-10-10, and its `cl-sys` link failed here with
  `rust-lld: error: unable to find library -lOpenCL`.
- **ICD is not the blocker** — Ubuntu `intel-opencl-icd` and
  `intel-opencl-icd-legacy` are both installed; `clinfo` reports
  `Platform Version OpenCL 3.0`, `Device Version OpenCL 3.0 NEO`, driver
  `24.35.030872`, `Device OpenCL C Version OpenCL C 1.2`. Host API is 3.0;
  kernel source stays C 1.2, so existing `.cl` kernels compile unmodified.

The earlier note in `doc/local/notes/rust_ports.md:38` ("Mojo GPU kernels ...
not portable to Rust without re-targeting the accelerator") described the
*machine-local Mojo shim*, not an API absence — `opencl3` is the re-targeting
surface. What still binds: the `.cl`/`.spv` kernels must be rebuilt into a
Rust crate rather than loaded by Mojo, a CPU device needs PoCL, and the
~1.15 ms dispatch floor and 50 MB bar decide promotion. The crate would be a
sibling of `Rust/cosine_knn/` and `Rust/graph_kernels/` (`Rust/Cargo.toml:4`
workspace members), following their abi3 PyO3 pattern
(`Rust/cosine_knn/Cargo.toml:16-23`: `crate-type = ["cdylib","rlib"]`,
`pyo3 0.30` with `extension-module`/`abi3-py39`), so Python callers see the
same import-following selector. S6 benchmarks `opencl3` against pyopencl;
GL interop stays parked until a consumer exists.

### Slices

- **S1 — Optional dependency + fail-open selector contract.** Declare
  pyopencl as an optional extra (not a hard `make qa` dependency) and add a
  small `helpers/core/cosine_opencl.py` with an import-following selector
  (`PYOPENCL=auto|off|force`, default off/auto-fallback). Every failure path
  degrades to the existing numpy/pure leg; machines without OpenCL must stay
  green. No production default changes in this slice.
- **S2 — Cosine KNN default: Rust abi3, pyopencl fallback parity.** Pin
  **Rust abi3 as the cosine default** (`vec0` C KNN and DuckDB VSS remain the
  native primaries); add parity tests for `cos_full` against the pure loop
  (`atol 1e-4`, top-k index order) and record the live-shape A/B. pyopencl is
  **fallback-only** (operator ruling 2026-12-03): it never becomes the
  production default, even if a trigger later makes it competitive; it is used
  only when rust/vec0/native legs are unavailable. Today's 0.279/0.343 ms vs
  rust 0.044/0.046 confirms the default/fallback split. The install path is
  the **existing** `make rust-install` (`Makefile:552-557`), which builds
  `Rust/cosine_knn` + `Rust/graph_kernels` and copies their abi3 `.so` files
  into site-packages; `SCRIPT_KNN=auto` selects the module. **No Makefile
  change is part of this proposal** — S2 pins that already-installed lane.
- **S3 — Reuse the existing `.cl` kernels from Python.** Compile
  `Mojo/src/gpu/stats_reduce.cl` and `roofline_real.cl` through pyopencl in a
  bench-only harness; pin sum/sumsq parity and report min/avg over ≥30 runs
  with ≥5 warmups. Do not wire into production.
- **S4 — Lane census and trigger-gated revisit record.** Keep the table
  above as the canonical answer; add revisit triggers to `pending.md`/
  `doc/local/perf/` and require a new proposal for any promotion.
- **S5 — CPU OpenCL device trial (Skylake vector units) — EXECUTED 2026-12-03,
  NO-GO.** Operator installed `pocl-opencl-icd`, the CPU device was enumerated
  and the same 705×512 cosine and 1M reduction legs were run (≥5 warmups,
  ≥30 runs, JIT compile reported separately). Rust abi3 won by ~4× on cosine
  and numpy by ~10× on reduction; no promotion. The operator then
  **uninstalled `pocl-opencl-icd`** (900 MB disk), so the CPU device is absent
  again — reinstall on demand. The verdict stays recorded; no production code
  changed in this slice.
- **S6 — `opencl3` Rust backend vs pyopencl harness (`ocl` rejected).** Add one
  sibling abi3 crate under `Rust/` (mirroring
  `Rust/cosine_knn/Cargo.toml:16-23`) that selects an OpenCL device through
  `opencl3`, compiles the existing `.cl` sources, and exposes the same
  cosine/reduction functions as the CPU SIMD crates. Benchmark GPU (HD 530)
  and — only after S5's ICD approval — CPU devices against both rust abi3 and
  the pyopencl parity harness with the same warmup/run protocol; promote only
  on >1.2× at the live shape. `ocl` is out per the operator ruling; GL sharing
  is out of scope until a consumer appears. No default routing change.

## 4. Acceptance criteria & shakedown

1. `uv pip list | grep pyopencl` and `.venv/bin/python3 -c "import pyopencl as cl; print(cl.get_platforms()[0].get_devices()[0].name)"` → `Intel(R) HD Graphics 530`.
2. `pytest tests/test_cosine_knn_backends.py` plus new parity tests: identical top-k indices to the pure reference, float scores `allclose(atol=1e-4)`.
3. Timing legs report min **and** avg of ≥30 runs after ≥5 warmups; no single-run claims. Current S2/S3 numbers are the baseline, not a promise.
4. Unplug/no-device simulation (`PYOPENCL=force` with import patched to fail) must still leave `make qa` green — fail open, never 500.
5. Targeted tests only until the operator gives the explicit full-gates go (`qa`, `advisory`, `perf` once each); no full-gate reruns.
6. No query-visible semantics change (rosters, crosswalks, hierarchies, extractor rules, identifier resolution) — ontology eval-gate bullet not required.
7. S5 CPU-device timings use the same ≥5 warmup / ≥30-run protocol; the one-time OpenCL JIT compile is reported separately from steady-state so it cannot flatter the result.
8. The S6 `opencl3` crate builds with `cargo build --release` and its abi3 module imports on a box with no ICD without crashing (fail-open); GPU/CPU device selection is explicit, never first-device-default.

| Projected outcome | Today | After |
|---|---|---|
| Optional pyopencl import | venv-only, undeclared | declared optional extra, fail-open selector |
| Cosine production default | rust abi3 (0.044 ms at live shape) | **Rust abi3 pinned as default**; pyopencl fallback-only |
| OpenCL kernel reuse | Mojo/.spv only | Python parity harness for existing `.cl` sources |
| Future GPU promotion | ad-hoc | trigger-gated: ≥33k chunks / >50 MB, ALU-heavy kernel, discrete GPU, graph ≥2M edges |

## 5. Risks

- **Dispatch floor (~1.15 ms)** — every OpenCL pass pays it; mitigated by measuring min/avg at real shapes and never promoting on toy runs.
- **Unified memory cuts both ways** — zero-copy is cheap but CPU+GPU share one DDR bus; heterogeneous splits were refuted (`skylake_igpu_eval.md` E).
- **Gen9 FP64 is 1/64 rate** — keep every candidate float32; the 47 MB float64 scipy block is not a target.
- **Precision drift** — OpenCL `float` accumulators vs Mojo `Float64`/numpy BLAS: pin `atol 1e-4` for cosine, `1e-3` for reductions; reduction order already explains the 3e-5 sum delta.
- **Optional dependency in CI** — import-following selector with try/except; no hard dependency in `pyproject` base install.
- **Machine-local artifacts** — `.spv` binaries need clang-21/llvm-spirv-21; prefer recompiling `.cl` sources from Python, not shipping `.spv`.

## 6. Non-goals

- No llama.cpp/GGUF GPU inference rewrite, no `wgpu`, and **`ocl` is rejected** (operator ruling 2026-12-03; full comparison in `doc/local/evaluations/opencl_assessment.md`). `opencl3` is **not** a non-goal — it is S6; Rust's landed win remains CPU SIMD and the OpenCL crate must beat it to be promoted.
- No production routing change at current corpus/graph scale; no FA2, graph, hypergraph, DuckDB VSS, or `vec0` replacement.
- No Mojo 1.2 toolchain revival, no `.spv` regeneration, no oneDNN-GPU build (Gen9 dropped upstream).
- No full gate run in this proposal's implementation phase unless the operator explicitly orders it.

## Appendix — raw measurement log

| Run | Command / artifact | Result | Notes |
|---|---|---|---|
| 2026-12-03 | `/mnt/data/tmp/bench_pyopencl_vs_rust.py` | numpy 0.303/0.319 ms; rust 0.044/0.046; pyopencl 0.279/0.343; identical top-5 | 705×512 f32, k=10, matrix resident, 5 warmup + 30 measured |
| 2026-12-03 | `/mnt/data/tmp/bench_opencl_reuse.py` | OpenCL `stats_reduce.cl` 0.958/1.059 ms; numpy 0.319/0.351; sums −0.697601/−0.697571 | 1M f32, groups 4096×256, resident buffer |
| 2026-12-03 | `uv pip install --python .venv/bin/python pyopencl` | pyopencl 2026.1.5, pytools 2026.1.1, siphash24 1.9 | venv only; no tracked file changed |
| 2026-12-03 | `master_query "pyopencl GPU iGPU kernel lanes cosine layout centrality"` | `rust_ports.md:22`, `perf_skills.md:105,123`, `skylake_igpu_eval.md` | saved in this proposal §2 sources |
| 2026-08-31 | `doc/local/perf/perf_skills.md:162-185` | kernel 0.186–0.187 vs numpy 0.269 at 1232×384; e2e 0.24–0.27 | prior measurement, not re-derived |
| 2026-09-20 | `doc/improvements/archive/tooling/skylake_igpu_eval.md:30-46,91-97` | floor 1.15 ms; crossover 17–67 MB; routing unchanged | prior measurement, not re-derived |
| 2026-12-03 | `clinfo -l`; `.venv/bin/python3 -c "import pyopencl as cl; ..."` | 1 platform, HD 530 only; `pocl-opencl-icd` candidate `6.0-7build1`, not installed | CPU-device angle pending ICD |
| 2026-12-03 | `/proc/cpuinfo`, `lscpu` | i5-6500; `avx2` + `sse4_2`; no `avx512f` | CPU OpenCL would compile to AVX2/SSE4.2 |
| 2026-12-03 | [docs.rs/opencl3](https://docs.rs/opencl3/latest/opencl3/) + crates.io API | `opencl3 0.12.4`, Apache-2.0, OpenCL 3.0 host API, default `dynamic` | no API/license blocker; `Rust/Cargo.toml:4` workspace + `Rust/cosine_knn/Cargo.toml:16-23` abi3 pattern are the integration shape |
| 2026-12-03 | `doc/local/evaluations/opencl_assessment.md` | decision memo: `opencl3` selected, pyopencl kept as parity harness, `ocl` rejected | includes crate maturity, ICD note, and scratch smoke results |
| 2026-12-03 | `/mnt/data/tmp/opencl_eval/opencl3_smoke/` | `cargo build --release` clean; `Intel(R) HD Graphics 530`; `reduce_stats` kernel-only 1.236 ms avg | `opencl3 = "0.12"`, dynamic loader, no dev symlink needed |
| 2026-12-03 | `/mnt/data/tmp/opencl_eval/ocl_smoke/` | link failure: `rust-lld: error: unable to find library -lOpenCL` | one more reason for the rejection ruling |
| 2026-12-03 | `dpkg -l` (grep intel-opencl); `clinfo` | `intel-opencl-icd` + `intel-opencl-icd-legacy` installed; `Platform Version OpenCL 3.0`, `Device Version OpenCL 3.0 NEO`, `OpenCL C 1.2` | ICD supports OpenCL 3.0 host API; kernel source stays C 1.2 |
| 2026-12-03 (later) | `/mnt/data/tmp/opencode/igpu_pyopencl_d.py` | floor **0.251 ms**; D best 2.333 ms vs numpy 3.07 ms (1.32×) at 19,412×512; relerr ≤5e-06 | post-archival; see Addendum above |
| 2026-12-03 (later) | `/mnt/data/tmp/opencode/igpu_pyopencl_exp.py` | exp 3.711 ms vs numpy 19.03 ms (**5.1×**); copy control 3.573 ms | post-archival; see Addendum above |

## Addendum — dispatch floor re-measured via pyopencl/NEO (2026-12-03, later)

Post-archival probe, same day as the ruling: the ~1.15 ms dispatch floor
carried in §2/§5 came from the 2026-09-20 eval's **Mojo shim L0 path**, not
from the NEO OpenCL surface pyopencl actually uses. Direct re-measurement
(no-op kernel, launch + `event.wait()`, 200 runs after warmup; box load
1.5–2.0, not solo like the 09-20 eval):

| Probe | Result |
|---|---|
| Dispatch floor (pyopencl/NEO, noop launch+sync) | **0.251 ms** — 4.6× cheaper than the banked 1.15 ms |
| D-experiment reproduction: full-buffer f4@group-64 reduce over `note_search_vec` 19,412×512 = 39.8 MB fp32, ×100 passes | GPU best **2.333 ms** (groups=16) vs numpy sum 3.07 ms = **1.32×**, 17.0 GB/s effective, relerr ≤ 5e-06 |
| Transcendental: f4 `exp` over the same matrix | GPU 3.711 ms ≈ copy control 3.573 ms (ALU free at this intensity) vs numpy `np.exp` 19.03 ms = **5.1×** |
| Upload (COPY_HOST_PTR, 39.8 MB) | 15.7 ms one-time |

Reconciliation: this proposal's own pyopencl e2e numbers already implied
~0.25 ms — the cosine e2e 0.279 ms cannot exist under a 1.15 ms floor; the
1.15 ms figure was shim-specific. With floor 0.25 ms and measured bandwidths
(GPU ~17 GB/s, numpy sum ~13 GB/s at 39.8 MB), the **batched-pass crossover
vs numpy recomputes to ~14 MB, not 50 MB** — the 39.8 MB note matrix is
~2.8× past it for multi-pass/batched work. **No ruling flips**: a per-query
path still pays floor + full-matrix read (~2.6 ms at 39.8 MB), so rust abi3
remains the cosine default; pyopencl stays fallback-only; the §3 triggers
stand. The §5 risk row and the 50 MB bar are stale for the NEO-OpenCL
surface — read them with the 0.25 ms figure.

The banked 16.5× transcendental ratio was measured against the 09-20 eval's
Mojo simd32 companion; against numpy's SVML the honest live ratio is 5.1×
(GPU running at copy speed, i.e. ALU-bound work is the lane's real edge).
Scratch scripts (machine-local): `/mnt/data/tmp/opencode/igpu_pyopencl_d.py`,
`/mnt/data/tmp/opencode/igpu_pyopencl_exp.py`.

## Archival disposition (2026-12-03)

Archived as an **evaluation-only** record per operator ruling: the evidence and
decision memo (`doc/local/evaluations/opencl_assessment.md`) are the deliverable;
no production routing, dependency, or Makefile change landed. S5 executed with
a **NO-GO** verdict (PoCL CPU device was measured, then the ICD was uninstalled
for disk); S1–S4 and S6 stay `deferred` behind the revisit triggers in §3 —
reopen only when a candidate clears ≥33k chunks / >50 MB, is ALU-heavy, has a
discrete GPU, or reaches ≥2M graph edges. `opencl3` is the selected Rust
backend **candidate** (S6, unexecuted), `pyopencl` remains a venv-only
fallback/parity harness, and `ocl` is rejected. Rust abi3 stays the cosine
default via the already-landed `make rust-install` (`Makefile:552-557`); no
full gate battery was run. Recorded in `../completed.md` #597.
