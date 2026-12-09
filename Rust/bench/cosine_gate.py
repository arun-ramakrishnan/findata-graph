#!/usr/bin/env python3
"""Perf leg: the Rust cosine kernel must still earn its place.

This gate covers two shape classes:

* the live production script-search shape (717 rows x 512 dimensions), where
  the Rust backend must remain at least 1.3x faster than the numpy backend and
  at least 5x faster than the pure-Python reference; and
* the live-note shape (19,356 rows x 512 dimensions) plus scale shapes at
  250,000 / 1,000,000 rows x 384 dimensions, where Rust loses to BLAS.
  Those shapes carry a 0.70x floor: the point is to pin today's honest
  gap and catch a regression, not to pretend Rust wins them. The 500,000
  middle point was dropped 2026-11-19: the measured ratio is flat
  (0.18-0.20x) across scales, so 250k and 1M bracket the regime and the
  middle row added ~1.7s of leg time with no additional signal.

WHY THE SCALE FLOOR IS 0.70 AND NOT 0.14. A regression gate needs the floor
to sit inside a non-empty window: it must exceed half the widest healthy
ratio (so a deliberate 2x Rust slowdown lands below it) and stay under the
narrowest healthy ratio (so a healthy build never trips it). The window is
(max_healthy / 2, min_healthy], and what makes it usable is a NARROW healthy
band, not a low floor.

Rayon thread count is what widens or narrows that band. Measured on the 4-core
powersave reference box, medians across fresh processes:

  Rayon 1, SCALAR inner loop (pre-S1, 2026-11-25):
            live-note 0.170-0.218, 250k 0.187-0.201, 1000k 0.185-0.243
            -> window (0.122, 0.170], usable.
  Rayon 1, FUSED AVX2+FMA inner loop (S1, LANDED 2026-11-25, 3 fresh runs):
            live-note 0.84-0.87, 250k 0.92-0.96, 1000k 0.91-0.95
            -> window (0.48, 0.84], floor 0.70. The kernel reached parity
            with BLAS at scale, so the floor was re-pinned by the window
            rule (the old 0.14 would only have caught a ~6x slowdown).
            The production leg kept its absolute bar: 717x512 moved
            0.83 -> 0.44 ms (1.87x vs the scalar loop), ratio 2.8x ->
            5.1-5.3x numpy, rust/pure 48x -> 90x.
  Rayon 4:  live-note 0.422-0.615, 250k 0.521-0.768, 1000k 0.557-0.737
            -> window (0.384, 0.422], ~9% wide, one noisy round from empty.
            (Pre-S1 numbers; not re-measured post-S1.)

With more Rayon workers the Rust lane gains speed but the band widens enough
that a floor passing an idle box fails a busy one, and one catching a 2x
slowdown fails an idle one: the earlier 0.40x floor sat inside that band and
failed healthy builds on 5 of 5 runs. Pinning Rayon to one thread keeps the
measurement a KERNEL comparison, which is both the honest question ("is the
Rust inner loop competitive?") and the stable one. It is not, however, a
single-core run: at 5k rows and above the caller hands the 1,024-row chunks
to ONE Rayon worker thread and waits for it (measured 2026-12-09 per call:
caller 0.06-0.6 ms of CPU, worker 3.0-4.1 ms). Every Rust call therefore
pays a thread hand-off whose runqueue wait grows when the box is loaded,
while the numpy call runs on the calling thread and pays nothing of the kind.

HOW A SCALE SHAPE IS SCORED (2026-12-09, engineering_hunt_2026_12_09 S1).
The reported ratio is min(numpy wall) / min(Rust wall) — the ratio of each
backend's BEST time over the rounds. It replaced the median of five
per-round ratios, which turned red on a loaded box with the same binary:
three batteries read 0.61-0.65x, and under three synthetic CPU hogs the
median-of-5 read 0.58x / 0.68x / 0.65x on three of four runs while the
per-backend best read 0.82-0.89x on all four — inside the quiet-box band
(0.78-0.88x). The median of 30 rounds still red on two of the four. A stall
can only make a time LARGER, so a per-backend best cannot be inflated by a
stalled round; it can only read low when a backend never gets one clean
draw, and that direction is the safe one for a regression gate. The median
of the per-round ratios stays in the detail line for transparency.

The earlier best-of-five was a different estimator and stays rejected: the
best ROUND ratio latches onto a round where the fast lane stalled and reads
HIGH, hiding a regression. (Checked again 2026-12-09: the minimum of the
per-round ratios ranged 0.65-0.81x over twelve healthy runs.)

WARM-UP AND ORDER. The reference box runs intel_pstate `powersave`: after
an idle gap of 50 ms or more the core sits at 1000-1800 MHz, and the first
few Rust calls are slow (after a 1 s sleep: 5.4-6.0 ms each, settling by
call six). Each shape therefore warms both backends with their own kernel —
a Python spin does not warm the path — for WARMUP_MIN_CALLS calls at least,
up to WARMUP_MS of its own time or WARMUP_MAX_CALLS, and alternates which
backend goes first each round so neither is always the first mover. Rounds
run from SCALE_ROUNDS_MIN up to SCALE_ROUNDS_MAX while the loop is inside
ROUNDS_TIME_BUDGET_MS: the 3 ms live-note shape gets the maximum, the
37-140 ms scale shapes the minimum (a preemption of a few ms is a small
share of a long call, and one call outlasts the ramp).

TOP-1 PARITY IS COMPARED BY SCORE, NOT ID. The cheap scale fixture tiles a
4,096-row base and rotates each tile to keep rows distinct. Similarities still
cluster within a few float32 ulps at the top, so row ids can legitimately swap
between a Rust and a BLAS accumulation order. Asserting id equality there would
make the gate flaky without testing anything: what matters is that the kernel
returns a row carrying the maximal similarity, which the score check pins at
1e-5 (the production shape, where the top row is unique, keeps the exact
full-ranking comparison through the production entry point).

A machine without the build (no `cosine_knn` abi3 module) SKIPs with exit 0
and a `SKIP:` line on STDOUT — the perf runner's skip contract
(tests/run_perf_benchmarks.py matches `^SKIP:` on stdout and records the leg
SKIPPED; until 2026-12-09 the line went to stderr as "SKIP cosine_gate: ..."
and the runner scored the leg as a fast OK). The hard pin lives in qa:
`SCRIPT_KNN_STRICT=1` turns the importorskip in
`tests/test_cosine_knn_backends.py` into a failure, so a vanished `.so`
still fails the gate on boxes that carry the production backend.
`make rust-test` has the same shape since 2026-11-24: the qa harness sets
`RUST_TEST_STRICT=1`, so a missing cargo fails that leg instead of skipping.

Usage: .venv/bin/python3 Rust/bench/cosine_gate.py
Exit codes: 0 within bars (or SKIP), 1 a bar was breached.
"""

from __future__ import annotations

import importlib
import os
import re
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

# Pin before numpy imports its BLAS backend and Rust initialises Rayon. This
# script is its own perf-leg process, so the setting cannot leak into unrelated
# tests or benchmark legs. One BLAS thread and one Rayon worker keep the
# comparison on one worker's kernel: that is the regime whose healthy band is
# narrow enough to hold a feasible floor (see the module docstring — and note
# the caller still hands the chunks to that one worker).
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["RAYON_NUM_THREADS"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

PROD_ROWS = 717  # memory/script_search.db row count at the 512-d re-embed
PROD_DIM = 512  # embeddinggemma-2-q8_512
PROD_QUERIES = 60  # enough to beat timer noise, cheap enough for a perf budget
PROD_ROUNDS = 5  # odd; the median round is the reported one
PURE_QUERIES = 5  # the pure loop is ~40x slower; 5 is plenty to time it

# Production bars: Rust must beat the production alternatives there.
MIN_VS_NUMPY = 1.3
MIN_VS_PURE = 5.0

# Scale/live bars: the S1 fused kernel sits at parity with BLAS, so pin the
# floor of that healthy band. 0.70 sits inside the feasible window
# (0.48, 0.84] measured post-S1 under the single-worker pin; see the module
# docstring for the algebra and the pre-S1 history.
MIN_SCALE_VS_NUMPY = 0.70
# Two similarities within this distance are the same answer on the scale
# shapes (float32 accumulation order differs between Rust and BLAS).
SCALE_SCORE_TOL = 1e-5

# Scale-shape protocol (see the module docstring): kernel warm-up, then
# alternating rounds inside a time budget. The budget, not the cap, stops the
# 37-140 ms scale shapes at the minimum; the live-note shape reaches the cap.
WARMUP_MIN_CALLS = 2
WARMUP_MAX_CALLS = 12
WARMUP_MS = 40.0
# Contention guard (engineering_hunt_2026_12_09 S1). PSI `cpu some` avg10 is the
# share of the wall some task waited on a CPU. Calibration 2026-12-09 (paired
# quiet/loaded probes, bench_data/engineering_hunt_20261209/): a quiet box reads
# 2.5-5.6%; both recorded ratio reds (0.65x, 0.61x) came at >= ~36% (12-08
# recorded 35.9%, 12-09 had swap in use), while synthetic 1-6 CPU hogs and a
# 3 GiB touched allocation never pushed the ratio below 0.73 -- so the reds
# track real pressure the probes cannot reproduce, and the line stays
# conservative rather than fitted to synthetic data. Above the line the scale
# shapes are not judged at all: the leg declares itself SKIPPED (stdout,
# exit 0) instead of recording a ratio that belongs to the box. The healthy
# band is 0.78-0.96x against a 0.70x floor, so the margin is thin even quiet.
# Override with COSINE_GATE_PSI_LIMIT for a deliberate run.
PSI_SOME_LIMIT = 40.0
PSI_PATH = Path("/proc/pressure/cpu")
SCALE_ROUNDS_MIN = 5
SCALE_ROUNDS_MAX = 20
ROUNDS_TIME_BUDGET_MS = 250.0
# A FAIL above this share of wall spent above each backend's own best time is
# reported with a contention note: the box, not the kernel, is the first suspect.
ABOVE_BEST_NOTE = 0.10

LIVE_ROWS = 19_356
LIVE_DIM = 512
SCALE_DIM = 384
# 250k and 1M bracket the flat loss regime; the 500k middle point added
# leg time without new signal (see module docstring).
SCALE_ROWS = (250_000, 1_000_000)


@dataclass
class ShapeResult:
    label: str
    rows: int
    dim: int
    rust_ms: float
    numpy_ms: float
    ratio: float
    bar: float
    ok: bool
    detail: str = ""
    median_ratio: float = 0.0
    above_best: float = 0.0
    rounds: int = 0
    top1_match: bool = True


def _sentinel() -> tuple[list[int], list[bytes], list[list[float]], np.ndarray]:
    """Deterministic stand-in for the live script-search index."""
    rng = np.random.default_rng(20261027)
    matrix = rng.standard_normal((PROD_ROWS, PROD_DIM), dtype=np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    rids = list(range(PROD_ROWS))
    blobs = [row.tobytes() for row in matrix]
    vecs = [row.tolist() for row in matrix]
    return rids, blobs, vecs, matrix


def _timed(fn: Callable[[], object], n: int) -> float:
    """Per-query ms for n back-to-back calls of fn."""
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t0) / n * 1000.0


def _production_shape() -> tuple[ShapeResult, float, list[str]]:
    """Measure the production full-ranking entry point with all three backends."""
    from helpers.maintenance.rebuild_script_search import _cosine_rank_rows

    rids, blobs, vecs, matrix = _sentinel()
    q_list = matrix[0].tolist()

    def leg(backend: str) -> Callable[[], object]:
        """One query through the production entry point, as this backend sees it."""
        if backend == "pure":  # the reference loop takes lists, not blobs
            return lambda: _cosine_rank_rows(q_list, rids, vecs)
        return lambda: _cosine_rank_rows(q_list, rids, vecs, blobs=blobs)

    rust, numpy, pure = leg("rust"), leg("numpy"), leg("pure")
    # Warm each backend once (lazy backend init / first-touch page faults land
    # here, not in the measured rounds).
    for backend, fn in (("rust", rust), ("numpy", numpy), ("pure", pure)):
        os.environ["SCRIPT_KNN"] = backend
        fn()

    # Interleave rounds so a governor or cache drift hits all backends alike.
    numpy_ratios, pure_ratios = [], []
    rust_samples, numpy_samples, pure_samples = [], [], []
    for _ in range(PROD_ROUNDS):
        os.environ["SCRIPT_KNN"] = "rust"
        r = _timed(rust, PROD_QUERIES)
        os.environ["SCRIPT_KNN"] = "numpy"
        n_ = _timed(numpy, PROD_QUERIES)
        os.environ["SCRIPT_KNN"] = "pure"
        p = _timed(pure, PURE_QUERIES)
        rust_samples.append(r)
        numpy_samples.append(n_)
        pure_samples.append(p)
        numpy_ratios.append(n_ / r)
        pure_ratios.append(p / r)
    os.environ.pop("SCRIPT_KNN", None)

    rust_ms = statistics.median(rust_samples)
    numpy_ms = statistics.median(numpy_samples)
    pure_ms = statistics.median(pure_samples)
    vs_numpy = statistics.median(numpy_ratios)
    vs_pure = statistics.median(pure_ratios)
    ok = vs_numpy >= MIN_VS_NUMPY and vs_pure >= MIN_VS_PURE
    result = ShapeResult(
        label="production",
        rows=PROD_ROWS,
        dim=PROD_DIM,
        rust_ms=rust_ms,
        numpy_ms=numpy_ms,
        ratio=vs_numpy,
        bar=MIN_VS_NUMPY,
        ok=ok,
    )
    detail = [
        f"production pure {pure_ms:.3f} ms/query; rust/pure {vs_pure:.2f}x "
        f"(bar >= {MIN_VS_PURE:.1f}x, rounds "
        f"{min(pure_ratios):.2f}-{max(pure_ratios):.2f})"
    ]
    if vs_pure < MIN_VS_PURE:
        detail.append("FAIL rust/pure below its production bar")
    return result, vs_pure, detail


def _normalised_random(rows: int, dim: int, seed: int) -> np.ndarray:
    """Build a deterministic normalised matrix without a costly Python loop."""
    rng = np.random.default_rng(seed)
    matrix = rng.standard_normal((rows, dim), dtype=np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.ascontiguousarray(matrix)


def _one_call(fn: Callable[[], object]) -> float:
    """Wall ms of one call."""
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


def _warm_up(backends: tuple[Callable[[], object], ...]) -> list[int]:
    """Un-timed kernel calls per backend: the cold-core ramp lands here.

    Each backend runs until it has spent WARMUP_MS of its own time, with at
    least WARMUP_MIN_CALLS and at most WARMUP_MAX_CALLS calls. Returns the
    call count per backend.
    """
    calls: list[int] = []
    for fn in backends:
        spent, n = 0.0, 0
        while n < WARMUP_MIN_CALLS or (spent < WARMUP_MS and n < WARMUP_MAX_CALLS):
            spent += _one_call(fn)
            n += 1
        calls.append(n)
    return calls


def _rounds(
    rust: Callable[[], object], numpy: Callable[[], object]
) -> tuple[list[float], list[float]]:
    """Alternating timed rounds: (Rust walls, numpy walls) in ms.

    The first mover alternates every round, so the hand-off and the scheduler
    hit both backends alike. Rounds run to SCALE_ROUNDS_MIN, then on up to
    SCALE_ROUNDS_MAX while the loop is inside ROUNDS_TIME_BUDGET_MS.
    """
    rust_wall: list[float] = []
    numpy_wall: list[float] = []
    spent = 0.0
    while True:
        rust_first = len(rust_wall) % 2 == 0
        first, second = (rust, numpy) if rust_first else (numpy, rust)
        a, b = _one_call(first), _one_call(second)
        r, n = (a, b) if rust_first else (b, a)
        rust_wall.append(r)
        numpy_wall.append(n)
        spent += a + b
        if len(rust_wall) >= SCALE_ROUNDS_MAX:
            break
        if len(rust_wall) >= SCALE_ROUNDS_MIN and spent >= ROUNDS_TIME_BUDGET_MS:
            break
    return rust_wall, numpy_wall


def _psi_some_avg10() -> float | None:
    """PSI `cpu some` avg10 (percent), or None when the kernel has no PSI.

    `some` counts any task waiting on a runqueue, which is exactly the
    pressure the Rust caller->worker hand-off pays and the single-threaded
    numpy call does not: a loaded box widens the gap between the backends
    without either kernel changing.
    """
    try:
        text = PSI_PATH.read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("some "):
            for key, val in re.findall(r"(avg\d+)=([\d.]+)", line):
                if key == "avg10":
                    return float(val)
    return None


def _contended() -> str | None:
    """A SKIP reason when the box is too loaded to judge a ratio, else None."""
    try:
        limit = float(os.environ.get("COSINE_GATE_PSI_LIMIT", PSI_SOME_LIMIT))
    except ValueError:
        limit = PSI_SOME_LIMIT
    psi = _psi_some_avg10()
    if psi is None:
        return None  # no PSI on this kernel: nothing to read, judge as before
    if psi > limit:
        return (
            f"cpu PSI some avg10 {psi:.1f}% > {limit:.0f}% - the box is "
            "contended, not the kernel (re-measure when idle; "
            "COSINE_GATE_PSI_LIMIT overrides)"
        )
    return None


def _measure_scale_shape(
    cosine_knn: object,
    label: str,
    matrix: np.ndarray,
) -> ShapeResult:
    """Compare Rust top-1 with numpy matrix @ query on one normalised matrix."""
    # An INDEPENDENT query, not matrix[0]. The scale matrices are a tiled base
    # rotated per row, so querying with row 0 puts several rows at similarity
    # 1.0 within float32 ulps and the winning id stops being well defined.
    query = _normalised_random(1, matrix.shape[1], 20261120)[0].copy()
    rust_knn = cosine_knn.knn  # type: ignore[attr-defined]

    # k=10 matches the measurement that established the loss regime. Only the
    # first result is compared with numpy, but the kernel pays the same top-k
    # work as that benchmark.
    rust_top = rust_knn(query, matrix, 10)[0]
    rust_top1 = int(rust_top[0])
    scores = matrix @ query
    numpy_top1 = int(np.argmax(scores))

    # Compare SCORES, not ids: near-ties mean the winning id depends on the
    # accumulation order. What must hold is that Rust returns a row carrying
    # the maximal similarity.
    score_delta = abs(float(rust_top[1]) - float(scores[numpy_top1]))
    top1_match = score_delta <= SCALE_SCORE_TOL

    rust = partial(rust_knn, query, matrix, 10)
    numpy = partial(np.matmul, matrix, query)
    warm = _warm_up((rust, numpy))
    rust_wall, numpy_wall = _rounds(rust, numpy)
    round_ratios = [n / r for r, n in zip(rust_wall, numpy_wall, strict=True)]

    # RATIO OF EACH BACKEND'S BEST TIME, not the median of the per-round
    # ratios: a stalled round can only make a time larger, so it cannot lift
    # this ratio, whereas a stall in the middle rounds moves the median (see
    # the module docstring for the measurements).
    rust_ms = min(rust_wall)
    numpy_ms = min(numpy_wall)
    ratio = numpy_ms / rust_ms
    # Share of the measured wall above each backend's own best time: what
    # preemption, hand-off waits and memory contention added.
    total = sum(rust_wall) + sum(numpy_wall)
    above_best = 1.0 - (rust_ms * len(rust_wall) + numpy_ms * len(numpy_wall)) / total
    ok = top1_match and ratio >= MIN_SCALE_VS_NUMPY
    detail = (
        f"best {ratio:.2f}x (rust {rust_ms:.2f} / numpy {numpy_ms:.2f} ms), "
        f"median-of-rounds {statistics.median(round_ratios):.2f}x, rounds "
        f"{min(round_ratios):.2f}-{max(round_ratios):.2f} over {len(round_ratios)} "
        f"(warm {warm[0]}/{warm[1]}, above-best {above_best:.0%}); "
        f"top1 rust={rust_top1} numpy={numpy_top1} "
        f"score_delta={score_delta:.1e} match={top1_match}"
    )
    return ShapeResult(
        label=label,
        rows=matrix.shape[0],
        dim=matrix.shape[1],
        rust_ms=rust_ms,
        numpy_ms=numpy_ms,
        ratio=ratio,
        bar=MIN_SCALE_VS_NUMPY,
        ok=ok,
        detail=detail,
        median_ratio=statistics.median(round_ratios),
        above_best=above_best,
        rounds=len(round_ratios),
        top1_match=top1_match,
    )


def _scale_shapes(cosine_knn: object) -> list[ShapeResult]:
    """Measure the live-note shape and the two loss-regime scale shapes."""
    results: list[ShapeResult] = []

    live = _normalised_random(LIVE_ROWS, LIVE_DIM, 20261118)
    results.append(_measure_scale_shape(cosine_knn, "live-note", live))
    del live

    # One large contiguous allocation supplies all three prefixes. A tiled
    # random base keeps construction to a few seconds and remains deterministic.
    # Rotate the first two coordinates by a unique tiny angle for every row so
    # repeated base rows cannot tie at score 1.0. The rotation preserves each
    # row's norm, so matrix @ query remains the same cosine operation.
    base = _normalised_random(4096, SCALE_DIM, 20261119)
    large = np.ascontiguousarray(np.tile(base, (245, 1)))
    angles = np.arange(large.shape[0], dtype=np.float32) * 1e-6
    first = large[:, 0].copy()
    second = large[:, 1].copy()
    large[:, 0] = first * np.cos(angles) - second * np.sin(angles)
    large[:, 1] = first * np.sin(angles) + second * np.cos(angles)
    for rows in SCALE_ROWS:
        results.append(_measure_scale_shape(cosine_knn, f"scale-{rows // 1000}k", large[:rows]))
    return results


def _print_table(results: list[ShapeResult], details: list[str]) -> None:
    print(
        f"{'shape':<18} {'rows':>10} {'dim':>5} "
        f"{'rust ms':>10} {'numpy ms':>10} {'rust/numpy':>12} "
        f"{'bar':>10} {'result':>7}"
    )
    for result in results:
        print(
            f"{result.label:<18} {result.rows:>10,} {result.dim:>5} "
            f"{result.rust_ms:>10.3f} {result.numpy_ms:>10.3f} "
            f"{result.ratio:>11.2f}x {result.bar:>9.2f}x "
            f"{'PASS' if result.ok else 'FAIL':>7}"
        )
    for detail in details:
        print(f"  {detail}")
    # Every scale shape's detail rides the leg log (outputs/.artifacts/perf/
    # <run>/perf.cosine_knn_ratios.log): best vs median, the round spread and
    # how far the rounds sat above each backend's best time are what separate
    # a kernel regression from a loaded box.
    for result in results:
        if result.detail:
            print(f"  {result.label}: {result.detail}")


def _fail_reason(result: ShapeResult) -> str:
    """The FAIL line's reason for one shape, with load attribution."""
    if result.label == "production":
        return "rust/numpy below the production bar"
    reason = "rust/numpy below the scale floor"
    if not result.top1_match:
        reason += " or top-1 mismatch"
    if result.above_best >= ABOVE_BEST_NOTE:
        reason += (
            f" [{result.above_best:.0%} of the wall sat above each backend's "
            "best time - contended box? re-measure when idle]"
        )
    return reason


def main() -> int:
    try:
        cosine_knn = importlib.import_module("cosine_knn")
    except ImportError:
        # STDOUT and the runner's `SKIP:` spelling: tests/run_perf_benchmarks.py
        # records the leg SKIPPED only when it finds this line on stdout.
        print(
            "SKIP: cosine_gate - the cosine_knn abi3 module is not built on this "
            "box (make rust-install); qa's SCRIPT_KNN_STRICT=1 is the hard pin"
        )
        return 0

    production, _vs_pure, details = _production_shape()
    results = [production]
    contended = _contended()
    if contended is not None:
        # The production shape keeps its absolute bar (Rust is 5x faster there,
        # so a loaded box cannot flip it); the scale ratios are the ones a busy
        # box poisons, so they are declared skipped rather than judged.
        print(f"SKIP: cosine_gate scale shapes - {contended}")
        _print_table(results, details)
        return 0 if production.ok else _report_failures(results)
    results.extend(_scale_shapes(cosine_knn))
    _print_table(results, details)
    return _report_failures(results)


def _report_failures(results: list[ShapeResult]) -> int:
    failures = [result for result in results if not result.ok]
    for result in failures:
        print(
            f"FAIL {result.label}: {_fail_reason(result)} "
            f"({result.ratio:.2f}x, bar >= {result.bar:.2f}x)",
            file=sys.stderr,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
