#!/usr/bin/env python3
"""Lint/format gates — python footprint via ruff, Mojo footprint via `mojo format`,
Rust footprint via `cargo fmt --check`.

Makes the two style gates pytest-visible so they run under the ``make qa``
pytest leg, and adds the one property the raw ``make lint`` invocation cannot
express: NOTHING in the tracked tree escapes the linter.

1. ``test_ruff_python_footprint_clean`` — ``ruff check .`` passes (the exact
   ``make lint`` command; E/F real-bug rules only, per pyproject.toml).
2. ``test_ruff_sees_every_tracked_python_file`` — every ``git ls-files
   '*.py'`` file is passed to ruff EXPLICITLY. Ruff respects .gitignore and
   its built-in exclude list on directory walks, but files named on the
   command line are linted regardless (``--force-exclude`` is NOT set), so an
   tracked file that had fallen into an excluded directory would fail here.
   That exclusion-blind-spot class is exactly how the doc/local hardlink
   surprise happened for the search indexes (#184/#185) — this pins the
   lint equivalent shut. The Mojo harness Python (Mojo/bench/*.py) is part
   of this set, so the Mojo footprint's Python is linted like any other.
3. ``test_mojo_format_footprint_clean`` — byte-identical `mojo format`
   copy-check over Mojo/src/** + Mojo/tests/**. This toolchain's
   ``mojo format`` has no ``--check`` flag, so the gate formats a COPY in
   tmp_path and diffs — the tree is never mutated by the test. One-time
   normalization landed 2026-08-30 (``make mojo-format``); the gate keeps it
   canonical. Vendored Mojo (Mojo/vendor/) is third-party code and is
   deliberately NOT gated.

Perf/wall-clock budgets deliberately do NOT live here: the 2026-08-14
history in test_performance.py stands — wall-clock belongs to the make
runners (``make perf`` for Python, ``make mojo-bench`` for Mojo legs,
which gate measured time per leg since 2026-08-30). Only complexity-class
scaling assertions belong in pytest.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RUFF = REPO_ROOT / ".venv" / "bin" / "ruff"
MOJO = REPO_ROOT / ".venv" / "bin" / "mojo"
GIT = shutil.which("git")
VENDOR = REPO_ROOT / "Mojo" / "vendor"


def _mojo_sources() -> list[Path]:
    """Mojo/src/*/*.mojo (both packages) + Mojo/tests/*.mojo, sorted."""
    return sorted(
        set((REPO_ROOT / "Mojo").glob("src/*/*.mojo"))
        | set((REPO_ROOT / "Mojo").glob("tests/*.mojo"))
    )


# ---------------------------------------------------------------------------
# 1 + 2 — ruff over the python footprint
# ---------------------------------------------------------------------------
def test_ruff_python_footprint_clean():
    """`ruff check .` (the make lint command) passes from the repo root."""
    r = subprocess.run(  # noqa: S603  # repo-local venv binary, no shell
        [str(RUFF), "check", "."],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert r.returncode == 0, f"ruff found violations:\n{r.stdout}\n{r.stderr}"


def test_ruff_format_footprint_clean():
    """`ruff format --check .` passes — Python formatting is canonical
    (corpus_uniformity S7b; native --check, no copy-diff needed). Width
    comes from [tool.ruff] line-length = 100; the fixer is `make format`."""
    r = subprocess.run(  # noqa: S603  # repo-local venv binary, no shell
        [str(RUFF), "format", "--check", "."],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert r.returncode == 0, f"ruff format would change files (run: make format):\n{r.stdout}"


def test_ruff_sees_every_tracked_python_file():
    """Every git-tracked .py file is ruff-clean when named explicitly.

    Explicit paths bypass ruff's gitignore/built-in exclusions, so this is
    the no-blind-spots guarantee: a tracked file inside an excluded dir
    (or ignored via a future .gitignore pattern) still gets linted — and
    must still pass.
    """
    assert GIT, "git not found on PATH — probe broken?"
    out = subprocess.run(  # noqa: S603
        [GIT, "ls-files", "--", "*.py"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    )
    tracked = [REPO_ROOT / line for line in out.stdout.splitlines() if line]
    assert tracked, "git ls-files returned no python files — probe broken?"
    missing = [str(p) for p in tracked if not p.is_file()]
    assert not missing, f"tracked but absent from worktree: {missing}"
    r = subprocess.run(  # noqa: S603
        [str(RUFF), "check", "--no-cache", *map(str, tracked)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert r.returncode == 0, (
        f"ruff flagged {len(tracked)} explicitly-named tracked files:\n{r.stdout}\n{r.stderr}"
    )


# ---------------------------------------------------------------------------
# 3 — mojo format over the Mojo footprint
# ---------------------------------------------------------------------------
def test_mojo_format_footprint_clean(tmp_path):
    """`mojo format` on a COPY is byte-identical to every Mojo source.

    The toolchain has no `--check`, so: copy each source into tmp_path,
    format the copies in one invocation, compare bytes. Failure output
    names the divergent files and the fix command.
    """
    assert MOJO.is_file(), "mojo toolchain missing at .venv/bin/mojo"

    sources = _mojo_sources()
    assert sources, "no Mojo sources found — glob broken?"

    copies: list[Path] = []
    for src in sources:
        rel = src.relative_to(REPO_ROOT)
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copies.append(dst)

    r = subprocess.run(  # noqa: S603
        [str(MOJO), "format", *map(str, copies)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert r.returncode == 0, f"mojo format failed:\n{r.stdout}\n{r.stderr}"

    diverged = [
        src.relative_to(REPO_ROOT).as_posix()
        for src, copy in zip(sources, copies)
        if src.read_bytes() != copy.read_bytes()
    ]
    assert not diverged, (
        "mojo format would change these files (run: make mojo-format):\n  " + "\n  ".join(diverged)
    )


# ---------------------------------------------------------------------------
# 4 — cargo fmt over the Rust footprint
# ---------------------------------------------------------------------------
def test_rust_format_footprint_clean():
    """`cargo fmt --check --all` over the Rust/ workspace.

    rustfmt HAS a native --check (unlike `mojo format`), so this is a
    direct read-only probe: fix is `make rust-format`. SKIPs cleanly without
    cargo or the rustfmt component (frozen-toolchain machines keep qa
    green) — the component is declared in Rust/rust-toolchain.toml.
    """
    cargo = shutil.which("cargo") or Path.home() / ".cargo" / "bin" / "cargo"
    if not Path(cargo).is_file():
        pytest.skip("cargo not installed — Rust/ footprint ungated")
    r = subprocess.run(  # noqa: S603  # resolved binary, no shell
        [str(cargo), "fmt", "--check", "--all"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT / "Rust",
        check=False,
    )
    if r.returncode != 0 and "is not installed for the toolchain" in (r.stderr or ""):
        pytest.skip(f"rustfmt component missing: {r.stderr.strip()[:200]}")
    assert r.returncode == 0, (
        f"cargo fmt would change files (run: make rust-format):\n{r.stdout}\n{r.stderr}"
    )


# ---------------------------------------------------------------------------
# 5 — rustdoc warnings over the Rust footprint
# ---------------------------------------------------------------------------
def test_rust_doc_footprint_clean():
    """`cargo doc --workspace --no-deps` with `RUSTDOCFLAGS=-D warnings`.

    Catches broken intra-doc links and rustdoc/code-block drift that the
    compile-only gates miss (rust_compiler_tools S1). Read-only probe (writes
    target/doc only); fix is `make rust-doc`. SKIPs cleanly without cargo
    (frozen-toolchain machines keep qa green).
    """
    cargo = shutil.which("cargo") or Path.home() / ".cargo" / "bin" / "cargo"
    if not Path(cargo).is_file():
        pytest.skip("cargo not installed — Rust/ docs ungated")
    env = os.environ.copy()
    env["RUSTDOCFLAGS"] = "-D warnings"
    r = subprocess.run(  # noqa: S603  # resolved binary, no shell
        [str(cargo), "doc", "--workspace", "--no-deps"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT / "Rust",
        env=env,
        check=False,
    )
    assert r.returncode == 0, f"rustdoc warnings (run: make rust-doc):\n{r.stdout}\n{r.stderr}"
