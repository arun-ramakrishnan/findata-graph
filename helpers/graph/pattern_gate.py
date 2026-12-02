#!/usr/bin/env python3
"""Mechanically derived literal gates for the extract_relations PATTERNS sweep.

Each entry in the PATTERNS table (helpers/graph/extract_relations.py) is a
compiled regex swept over every section body with ``finditer``; profiling
(2026-12-01 perf arc) showed that sweep owning ~11 s of a 14.5 s serial
extract over the Companies corpus. Literal ``str.find`` scanning is ~16x
cheaper than regex over the same corpus, so this module derives, straight
from each pattern's sre parse tree, up to three AND-groups of literals such
that EVERY match must contain at least one literal from EACH group.

A body whose haystack misses any group cannot match the pattern, so the
sweep can skip that (pattern, body) pair without running ``finditer``. The
condition is NECESSARY by construction — a skipped pair can never have
produced a match — and a body that passes the gate simply falls through to
the unchanged finditer, so extraction semantics are preserved by
construction, not by tuning. Parity is pinned by tests/test_pattern_gate.py
(walker units + engine-probe) and the live A/B guard over the Companies
corpus.

Soundness rules the tree walker follows:

- LITERAL runs accumulate (ASCII only, len >= 2 after lowercasing); any
  character class (IN), ANY, backreference or other variable-width node
  ends the current run.
- BRANCH starts a new group: a match takes exactly one alternative, so the
  group is the union of every alternative's first-group literals. We merge
  positionally up to ``min`` depth across alternatives; an alternative that
  yields nothing makes the branch contribute nothing (conservative).
- Optional spans (``{0,n}`` / ``*`` / ``?``) contribute nothing; mandatory
  repeats (mn >= 1) contribute what the sub-pattern proves (its first
  occurrence is mandatory).
- Zero-width nodes (AT, asserts, FLAGS) are skipped.
- A SUBPATTERN that changes flags (``(?-i:...)``) has different case
  semantics — its contents are skipped, the surrounding run is flushed
  first. A flag-neutral SUBPATTERN is transparent (inline text), so the run
  flows through it.
- Anything unanalyzable — a non-ASCII LITERAL (case folding of non-ASCII
  literal chars is multi-char and outside this scheme), an unknown
  SUBPATTERN shape — ABORTS the path: the run is flushed AND CLEARED and
  ``False`` propagates, so literals after the abort never join a stale run
  (a concatenation spanning an unanalyzable node would not be a contiguous
  literal of the pattern). Groups derived before the abort are still
  mandatory prefixes of the path and survive; groups after it are simply
  not derived (conservative).

Case-folding exactness: the PATTERNS compile with ``re.IGNORECASE``, so a
literal matches through exotic folds. FOLD below is the COMPLETE map of
non-ASCII codepoints that CPython's re engine (?i)-matches to an ASCII
letter — probed from the engine itself over the full range (2026-12-01,
22.2 s one-off); tests/test_pattern_gate.py re-probes the cased codepoints
on every run so the table stays pinned to the running stdlib. With
``hay = body.translate(FOLD).lower()``, an ASCII-literal ``in hay`` is
exactly equivalent to the engine's IGNORECASE literal match.
"""

from __future__ import annotations

import re
from re import _constants as sre_c  # ty: ignore[missing-module-member]  # private stdlib parse-tree ops; no public API
from re import _parser as sre_parse  # ty: ignore[missing-module-member]  # private stdlib regex parser; no public API

# Non-ASCII codepoints the re engine folds TO an ASCII letter under
# IGNORECASE (engine-probed; see module docstring and the re-probe test).
FOLD: dict[int, str] = {0x130: "i", 0x131: "i", 0x17F: "s", 0x212A: "k"}

# Gate shape limits (measured config of the 2026-12-01 prototype: 2.43x
# pattern-scan phase over Companies, 0 extraction mismatches).
MAX_GROUPS = 3
MIN_LITERAL_LEN = 2

_REPEAT_OPS = (sre_c.MAX_REPEAT, sre_c.MIN_REPEAT, sre_c.POSSESSIVE_REPEAT)
# FLAGS existed through 3.13 (inline global-flag op); 3.14 applies leading
# (?i) at parse time and no longer emits it — guard for portability.
_zero_width = [sre_c.AT, sre_c.ASSERT, sre_c.ASSERT_NOT]
if hasattr(sre_c, "FLAGS"):
    _zero_width.append(sre_c.FLAGS)
_ZERO_WIDTH_OPS = tuple(_zero_width)


def gate_hay(body: str) -> str:
    """Case-fold ``body`` so ASCII-literal ``in`` checks are (?i)-exact.

    translate(FOLD) first so the exotic folds the re engine honors (İ/ı→i,
    ſ→s, K→k) survive .lower(); .lower() alone would map İ to a two-char
    sequence and ı to itself.
    """
    return body.translate(FOLD).lower()


def gate_blocked(gate: tuple[frozenset[str], ...], hay: str) -> bool:
    """True when ``hay`` misses at least one AND-group (pattern can't match)."""
    return any(not any(lit in hay for lit in grp) for grp in gate)


def derive_gate(pattern: re.Pattern) -> tuple[frozenset[str], ...] | None:
    """Derive the AND-group literal gate for a compiled pattern, or None.

    Patterns that are not re.IGNORECASE are ungated (their literals match
    case-sensitively, which the folded haystack cannot decide).
    """
    if not pattern.flags & re.IGNORECASE:
        return None
    groups: list[set[str]] = []
    # An aborted path (False return) keeps its earlier groups: they are
    # mandatory prefixes of everything the pattern can still match.
    _walk(sre_parse.parse(pattern.pattern), groups, [])
    return tuple(frozenset(g) for g in groups) or None


def _walk(code: list, groups: list[set[str]], run: list[str]) -> bool:  # noqa: C901
    """Accumulate AND-groups; ``run`` is the literal currently being built.

    Returns False when the path hit something unanalyzable (the caller
    stops; groups derived so far remain valid). True when fully analyzed.
    """
    for op, av in code:
        if op in _ZERO_WIDTH_OPS:
            continue
        if op is sre_c.LITERAL:
            ch = chr(av)
            if not ch.isascii():
                _flush(groups, run)
                run.clear()
                return False
            run.append(ch)
            continue
        if op is sre_c.BRANCH:
            _flush(groups, run)
            run.clear()
            alts = [_derive_groups(alt) for alt in av[1]]
            # Merge positionally up to min depth; ONE unprovable alternative
            # makes the branch contribute nothing (conservative).
            good = [a for a in alts if a is not None]
            if len(good) == len(alts):
                depth = min(len(a) for a in good)
                for i in range(depth):
                    if len(groups) >= MAX_GROUPS:
                        break  # cap full: walking on is harmless, _flush gates too
                    merged: set[str] = set()
                    for a in good:
                        merged |= a[i]
                    groups.append(merged)
            continue  # unanalyzable branch contributes nothing (conservative)
        if op in _REPEAT_OPS:
            mn, _mx, sub = av
            if mn == 0:
                # Optional span: what follows is NOT concatenatable with what
                # precedes it. `tie[-\s]?up` must gate {tie} and {up} — the
                # fused "tieup" (old behavior: run accumulated across the
                # skip) is a substring of NO match and wrongly blocked the
                # tie-up jv_with shape; `colou?r` gated as "colour" and
                # blocked "color" the same way.
                _flush(groups, run)
                run.clear()
                continue
            _flush(groups, run)
            run.clear()
            if not _walk(sub, groups, run):
                return False
            continue
        if op is sre_c.SUBPATTERN:
            if len(av) == 3:  # legacy shape (group, flags, sub)
                _g, fl, sub = av
                changed = bool(fl)
            elif len(av) == 4:  # 3.11+ shape (group, add_flags, del_flags, sub)
                _g, add, dele, sub = av
                changed = bool(add) or bool(dele)
            else:
                _flush(groups, run)
                run.clear()
                return False
            if changed:
                # (?-i:...) and friends: different case semantics inside;
                # skip the contents, keep the surrounding run separate.
                _flush(groups, run)
                run.clear()
                continue
            if not _walk(sub, groups, run):
                return False
            continue  # flag-neutral group: run flows through unchanged
        # IN / ANY / CATEGORY / GROUPREF / GROUPREF_EXISTS / anything else:
        # variable-width — ends the run.
        _flush(groups, run)
        run.clear()
    _flush(groups, run)
    return True


def _flush(groups: list[set[str]], run: list[str]) -> None:
    if len(groups) >= MAX_GROUPS:
        return
    lit = "".join(run).lower()
    if len(lit) >= MIN_LITERAL_LEN:
        # S10: nested/terminal flushes on the SAME run emit a duplicate
        # {lit} group (e.g. `((ab))c` → {ab},{ab},{abc}), burning MAX_GROUPS
        # slots. Keep the last one only; a bare `run.clear()` here would
        # forfeit the intended `(ab)+c → 'abc'` fusion.
        if groups and groups[-1] == {lit}:
            return
        groups.append({lit})


def _derive_groups(code: list) -> list[set[str]] | None:
    """Groups one BRANCH alternative proves (None when it proves nothing)."""
    groups: list[set[str]] = []
    _walk(code, groups, [])
    return groups or None
