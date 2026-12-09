"""Unit tests for the contention guard in Rust/bench/cosine_gate.py (S1).

  .venv/bin/python3 -m pytest tests/test_cosine_gate_contention.py

The guard is the SKIP path, so these tests pin its contract: a loaded box
declares the leg skipped on STDOUT (the perf runner's `_SKIP_RE`), never a
ratio; a quiet box (or a kernel without PSI) judges as before; and the
production shape is never skipped, because its absolute bar cannot be
flipped by load.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "cosine_gate_mod", REPO / "Rust" / "bench" / "cosine_gate.py"
)
assert _SPEC is not None and _SPEC.loader is not None
gate = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = gate
_SPEC.loader.exec_module(gate)


@pytest.fixture()
def psi(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Fake /proc/pressure/cpu content; the dict is the mutable knob."""
    box = {
        "text": "some avg10=5.00 avg60=1.00 avg300=1.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
    }

    class _Fake:
        def read_text(self) -> str:
            return box["text"]

    monkeypatch.setattr(gate, "PSI_PATH", _Fake())
    monkeypatch.delenv("COSINE_GATE_PSI_LIMIT", raising=False)
    return box


def test_psi_some_avg10_reads_the_some_line(psi: dict[str, str]) -> None:
    assert gate._psi_some_avg10() == 5.0


def test_psi_some_avg10_none_without_psi(psi: dict[str, str]) -> None:
    psi["text"] = ""

    class _Missing:
        def read_text(self) -> str:
            raise OSError

    gate.PSI_PATH = _Missing()
    assert gate._psi_some_avg10() is None


def test_quiet_box_is_judged(psi: dict[str, str]) -> None:
    psi["text"] = "some avg10=12.50 avg60=3.00 avg300=1.00 total=1\n"
    assert gate._contended() is None


def test_loaded_box_is_skipped(psi: dict[str, str]) -> None:
    psi["text"] = "some avg10=55.00 avg60=40.00 avg300=30.00 total=1\n"
    reason = gate._contended()
    assert reason is not None
    assert "55.0%" in reason
    assert reason.startswith("cpu PSI some avg10")


def test_limit_is_env_overridable(psi: dict[str, str]) -> None:
    psi["text"] = "some avg10=20.00 avg60=1.00 avg300=1.00 total=1\n"
    assert gate._contended() is None
    gate.os.environ["COSINE_GATE_PSI_LIMIT"] = "10"
    try:
        assert gate._contended() is not None
    finally:
        del gate.os.environ["COSINE_GATE_PSI_LIMIT"]


def test_no_psi_never_skips() -> None:
    class _Missing:
        def read_text(self) -> str:
            raise OSError

    original = gate.PSI_PATH
    gate.PSI_PATH = _Missing()
    try:
        assert gate._contended() is None
    finally:
        gate.PSI_PATH = original


def test_skip_line_matches_the_perf_runner_contract(psi: dict[str, str]) -> None:
    """The line the gate prints must be what tests/run_perf_benchmarks.py sees."""
    import re

    psi["text"] = "some avg10=90.00 avg60=1.00 avg300=1.00 total=1\n"
    reason = gate._contended()
    assert reason is not None
    line = f"SKIP: cosine_gate scale shapes - {reason}"
    assert re.compile(r"^SKIP:.*$", re.MULTILINE).search(line)


class _StubKernel:
    """A cosine_knn stand-in: knn returns the exact top-1, at a chosen speed."""

    def __init__(self, sleep_s: float) -> None:
        self._sleep = sleep_s

    def knn(self, query: object, matrix: object, k: int) -> list[tuple[int, float]]:  # noqa: ARG002
        import time

        import numpy as np

        time.sleep(self._sleep)
        scores = np.asarray(matrix).dot(np.asarray(query))
        top = int(scores.argmax())
        return [(top, float(scores[top]))]


@pytest.fixture()
def small_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the round loop short so a negative control runs in milliseconds."""
    monkeypatch.setattr(gate, "WARMUP_MIN_CALLS", 1)
    monkeypatch.setattr(gate, "WARMUP_MAX_CALLS", 1)
    monkeypatch.setattr(gate, "SCALE_ROUNDS_MIN", 2)
    monkeypatch.setattr(gate, "SCALE_ROUNDS_MAX", 2)


# Big enough that the matmul dominates the stub's Python overhead: at 64x8 the
# stub's fixed cost (~60 us) swamps numpy's 1.5 us and no stub can read equal.
_CONTROL_MATRIX = (1_000_000, 8)


def test_equal_speed_stub_passes(small_shape: None) -> None:
    """A stub as fast as numpy must PASS -- the estimator is not biased low."""
    matrix = gate._normalised_random(*_CONTROL_MATRIX, 1)
    result = gate._measure_scale_shape(_StubKernel(0.0), "scale-0k", matrix)
    assert result.top1_match
    assert result.ok, result.detail


def test_slow_stub_fails(small_shape: None) -> None:
    """A stub that sleeps must FAIL -- a real slowdown is still caught."""
    matrix = gate._normalised_random(*_CONTROL_MATRIX, 1)
    result = gate._measure_scale_shape(_StubKernel(0.02), "scale-0k", matrix)
    assert not result.ok
    assert gate._fail_reason(result).startswith("rust/numpy below the scale floor")


def test_contended_box_skips_the_scale_shapes(
    psi: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A loaded box prints the stdout SKIP and exits 0 without judging scales."""
    psi["text"] = "some avg10=90.00 avg60=1.00 avg300=1.00 total=1\n"

    class _PassingProduction:
        ok = True
        label = "production"
        ratio = bar = 5.0
        rows = dim = 1
        rust_ms = numpy_ms = 1.0
        detail = ""
        top1_match = True

    def _no_scales(*_a: object, **_k: object) -> None:
        raise AssertionError("the scale shapes must not run on a contended box")

    monkeypatch.setattr(gate, "_production_shape", lambda: (_PassingProduction(), 5.0, []))
    monkeypatch.setattr(gate, "_scale_shapes", _no_scales)
    kernel = object()
    monkeypatch.setitem(sys.modules, "cosine_knn", kernel)
    rc = gate.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("SKIP: cosine_gate scale shapes - cpu PSI")
