"""Tests for the c901_complexity_debt S1 tooling.

Two pieces: the advisory dead-suppression sweep in static_checks, and the
byte-parity harness that a C901 extraction is supposed to be verified with.
The harness tests deliberately include a determinism-detection case, because
a harness that can only ever report PASS is indistinguishable from no
harness at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.misc import parity_harness as ph  # noqa: E402
from helpers.validators import static_checks as sc  # noqa: E402

# --- directive classification --------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        "# noqa: C901",
        "# noqa: E501, C901",
        "# type: ignore  # noqa: C901",
        "# ruff: noqa: C901",
    ],
)
def test_real_directives_are_recognised(text):
    assert sc._is_c901_directive(text) or sc._C901_FILE_NOQA_RE.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "# noqa: E501",
        "# noqa anchor moved to the def line (ruff-format split)",
        "# A ``# noqa: C901`` is a claim that a function is too complex",
        "# C901 complexity debt lives in the c901_complexity_debt proposal",
    ],
)
def test_prose_and_other_rules_are_not_c901_suppressions(text):
    assert not sc._is_c901_directive(text)
    assert not sc._C901_FILE_NOQA_RE.search(text)


def test_docstring_mention_is_not_a_suppression(tmp_path):
    """A noqa named inside a string is documentation, not a suppression."""
    f = tmp_path / "m.py"
    f.write_text('def f():\n    """See # noqa: C901 for why this is suppressed."""\n    return 1\n')
    assert sc._c901_comment_lines(f) == {}


def test_strip_neutralises_but_keeps_file_valid():
    src = "def f(a, b):  # noqa: C901\n    if a:\n        return b\n    return a\n"
    comments = {1: "# noqa: C901"}
    out = sc._strip_c901(src, comments)
    assert "noqa" not in out
    compile(out, "m.py", "exec")


def test_def_lines_maps_function_names():
    defs = sc._def_lines("def a():\n    pass\n\n\ndef b():\n    pass\n")
    assert defs == {"a": {1}, "b": {5}}


def test_c901_scan_def_lines_match_the_ast_oracle(tmp_path):
    """static_checks_hot_legs S2: the sweep reads its def lines off the same
    token pass as the suppressions; `_def_lines` (ast) is the oracle."""
    src = (
        "import x\n"  # 1
        "class C:\n"  # 2
        "    # a comment\n"  # 3
        "    async def m(self):  # noqa: C901\n"  # 4
        "        pass\n"  # 5
        "\n"  # 6
        "    @property\n"  # 7
        "    def p(self):\n"  # 8
        "        return 1\n"  # 9
        "\n"  # 10
        "\n"  # 11
        "async def top():\n"  # 12
        "    pass\n"  # 13
        "\n"  # 14
        "\n"  # 15
        "def same():\n"  # 16
        "    pass\n"  # 17
        "\n"  # 18
        "\n"  # 19
        "def same():\n"  # 20
        "    pass\n"  # 21
        "\n"  # 22
        "\n"  # 23
        'async_note = "async"  # noqa: E501\n'  # 24
    )
    f = tmp_path / "m.py"
    f.write_text(src)
    comments, defs = sc._c901_scan(f)
    assert comments == {4: "# noqa: C901"}
    assert defs == {"m": {4}, "p": {8}, "top": {12}, "same": {16, 20}}
    assert defs == sc._def_lines(src)


def test_c901_scan_def_lines_where_the_ast_cannot_parse(tmp_path):
    """Recorded behaviour change: for source that does not compile the AST
    oracle returns ``{}`` and the token table does not. The blocking
    "Python syntax" check owns the parse failure."""
    f = tmp_path / "broken.py"
    f.write_text("async\ndef f(): pass\n")
    assert sc._def_lines(f.read_text()) == {}
    # the token table reports the def NAME's own line (the `async` keyword
    # belongs to another logical line the parser rejects)
    assert sc._c901_scan(f) == ({}, {"f": {2}})


def test_c901_scan_token_error_reads_as_no_suppression(tmp_path):
    """Any tokenize failure is "no suppression", as before S2."""
    f = tmp_path / "unterminated.py"
    f.write_text('x = "abc\n')
    assert sc._c901_scan(f) == ({}, {})


def test_suppression_targets_prune_skip_dirs_and_prefilter(tmp_path, monkeypatch):
    """static_checks_hot_legs S1: SKIP_DIRS subtrees are never walked, a file
    with no ``C901`` text is not tokenised, and a NUL-byte file (a
    non-ASCII-compatible source encoding, where those bytes are interleaved
    with zeros) is still offered to the scanner — tokenize then rejects it,
    same as it always did."""
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "hidden.py").write_text("# noqa: C901\n")
    (tmp_path / "plain.py").write_text("x = 1  # noqa: E501\n")
    (tmp_path / "target.py").write_text("def f():  # noqa: C901\n    pass\n")
    (tmp_path / "wide.py").write_bytes("# noqa: C901\nx = 1\n".encode("utf-16"))
    (tmp_path / "dangling.py").symlink_to(tmp_path / "missing.py")
    tokenised: list[Path] = []
    real = sc._c901_scan

    def _spy(path: Path):
        tokenised.append(path)
        return real(path)

    monkeypatch.setattr(sc, "_c901_scan", _spy)
    targets = sc._suppression_targets_for_root(tmp_path)
    assert [p.name for p in targets] == ["target.py"]
    assert sorted(p.name for p in tokenised) == ["dangling.py", "target.py", "wide.py"]


# --- the sweep ------------------------------------------------------------- #


def test_sweep_is_advisory_only_on_the_real_tree():
    """Never fatal, and it must actually say it swept something."""
    fatal, advisory = sc.check_dead_c901_noqa()
    assert fatal == []
    assert any("c901-swept" in line for line in advisory)


def test_sweep_flags_misplaced_and_stale(tmp_path, monkeypatch):
    """A misplaced anchor and a stale anchor must both be reported."""
    f = tmp_path / "m.py"
    f.write_text(
        "def complex_thing(\n"
        "    a,  # noqa: C901\n"
        "    b,\n"
        "):\n"
        "    return a\n"
        "\n"
        "\n"
        "def simple_thing():  # noqa: C901\n"
        "    return 1\n"
    )
    monkeypatch.setattr(sc, "REPO_ROOT", tmp_path)
    fatal, advisory = sc.check_dead_c901_noqa()
    assert fatal == []
    blob = "\n".join(advisory)
    assert "misplaced" in blob
    assert "stale" in blob and "simple_thing" in blob


# --- the parity harness ---------------------------------------------------- #


def test_first_diff_points_at_the_offending_line():
    assert "line 2" in ph._first_diff("a\nb\nc", "a\nZ\nc")
    assert "length differs" in ph._first_diff("a\nb", "a\nb\nc")


def test_baseline_module_exposes_the_same_file_path():
    """A fixture reading __file__ must not see a phantom difference."""
    # _load_baseline registers the exec'd module under the REAL import name
    # (required for the py3.14 dataclass restore). In-process callers pass
    # restore_after=True so the registration is undone after the call. The
    # live module may legitimately already be in sys.modules (another test
    # imported it) — the contract is that sys.modules never holds the
    # BASELINE object, so assert identity, not absence.
    mod = ph._load_baseline("HEAD", "helpers/graph/csr.py", "helpers.graph.csr", restore_after=True)
    assert mod.__file__ == str(ph.REPO_ROOT / "helpers/graph/csr.py")
    assert callable(mod.bfs_path)
    assert ph.sys.modules.get("helpers.graph.csr") is not mod


def test_registered_fixture_is_byte_identical_to_head():
    ok, report = ph.compare(ph.REGISTRY["bfs_path"], "HEAD", (0, 7))
    assert ok, "\n".join(report)


def test_batch_worker_matches_the_per_render_spawns():
    """scc_cycle_truth S5: one batch spawn per (side, seed) must render the
    same bytes the per-fixture spawns do — the speedup is only bankable if
    sharing interpreter state changes nothing."""
    names = ["bfs_path", "_resolve_ladder"]
    for side in ("baseline", "live"):
        for seed in (0, 7):
            batched = ph._run_batch(names, side, "HEAD", seed)
            for name in names:
                solo = ph._run_side(ph.REGISTRY[name], side, "HEAD", seed)
                assert batched[name] == solo, f"{name}/{side}/seed={seed} differs under batching"


def test_batch_main_run_keeps_the_report_shape():
    """The batched default run prints the same PASS/DIVERGED + PARITY lines
    as the per-fixture loop did (the canary test greps these)."""
    import contextlib
    import io

    assert ph.main(["bfs_path", "--seeds", "0"]) == 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ph.main(["bfs_path", "--seeds", "0"])
    lines = buf.getvalue().splitlines()
    assert any(line == "bfs_path: PASS" for line in lines)
    assert any("PARITY ok" in line for line in lines)


def test_harness_reports_a_seed_dependent_render_as_determinism():
    """Output that varies with PYTHONHASHSEED is flagged, not passed off as parity."""
    ok, report = ph.compare(ph.REGISTRY["_canary_hash_order"], "HEAD", (0, 1, 7))
    assert ok, "a seed-dependent render is not a parity failure"
    assert any("DETERMINISM" in line for line in report)


def test_harness_fails_on_a_working_tree_that_differs():
    """Parity must be able to go red -- else the check is vacuous."""
    ok, report = ph.compare(ph.REGISTRY["_canary_divergence"], "HEAD", (0,))
    assert not ok
    assert any("PARITY MISMATCH" in line for line in report)
    assert any("TAMPERED-WORKING-TREE" in line for line in report)


def test_canaries_are_excluded_from_a_default_run(capsys):
    """A default run must exclude canaries BY ROSTER, not merely exit 0.

    F6: `main([]) == 0` holds even when canaries fail (they are simply not
    in the default name list), so the old assertion proved nothing. Assert
    the printed run actually names every non-canary fixture and no canary.
    """
    assert ph.main([]) == 0
    out = capsys.readouterr().out
    canaries = {n for n, f in ph.REGISTRY.items() if f.canary}
    expected = {n for n, f in ph.REGISTRY.items() if not f.canary}
    run = {line.split(":")[0] for line in out.splitlines() if line.endswith(("PASS", "DIVERGED"))}
    assert expected <= run, f"default run skipped fixtures: {sorted(expected - run)}"
    assert not (run & canaries), f"canaries leaked into default run: {sorted(run & canaries)}"
    # the closing count must reflect the non-canary roster exactly
    assert f"{len(expected)}/{len(expected)} fixture(s) byte-identical" in out


def test_divergence_warns_by_default_and_only_gates_under_strict(capsys):
    """The house ruling: parity warns, it does not assert. --strict opts into gating."""
    assert ph.main(["_canary_divergence", "--seeds", "0"]) == 0
    err = capsys.readouterr().err
    assert "WARNING" in err and "diverged" in err

    assert ph.main(["_canary_divergence", "--seeds", "0", "--strict"]) == 1


def test_unknown_fixture_is_rejected():
    assert ph.main(["no_such_fixture"]) == 2
