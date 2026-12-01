---
title: "Pattern literal gates for the extract_relations body scan + DuckDBRow O(1) column access"
status: executed
filed: "2026-12-01"
executed: "2026-12-01"
completed_md: "592"
area: "helpers/graph/extract_relations.py (PATTERNS literal-gate prefilter) + new helpers/graph/pattern_gate.py + helpers/core/db_engine.py (DuckDBRow shared column map)"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Pattern literal gates for the extract_relations body scan + DuckDBRow O(1) column access

**Date:** filed 2026-12-01 · executed 2026-12-01 · **Status:** EXECUTED (completed.md #592) ·
**Area:** `helpers/graph/extract_relations.py` (PATTERNS literal-gate
prefilter), a new `helpers/graph/pattern_gate.py` (gate derivation),
`helpers/core/db_engine.py` (`DuckDBRow` shared column map).

> **Follows:** the SQL/DuckDB/Quack performance audit (completed.md
> #570) and `wall_time_reclaim` (#581) — same doctrine: hot loops
> measured before touched, closed items stay closed. This arc comes
> from the 2026-12-01 cProfile sweep of the derive legs. The
> extract_relations body scan is CPU-bound regex, not queue/IPC-bound
> (pool results pickle 0.16 MB, pool exit ~12 ms; each worker spends
> ~5.2 s inside `_extract_batch`), so the win must come out of the
> finditer cost itself.

## 1. The measured finding

> **Measured (2026-12-01, quiet box, read-only probes):**
>
> - Serial `_extract_batch` over the 1,221 Companies notes
>   (12,870,325 chars): 14.5 s, of which `_process_pattern_matches`
>   (helpers/graph/extract_relations.py:2531) owns 10.96 s — the
>   33-entry PATTERNS finditer sweep. Pooled (3 workers) wall: 7.82 s.
> - Per-pattern finditer over the same bodies: supplier_to 0.772 s +
>   0.699 s (two entries), subsidiary_of 0.652 s, competes_with
>   0.492 s, jv_with 0.437 s + 0.409 s — all-pattern total 10.86 s
>   (~0.85 µs/char). A combined literal-anchor `str.find` sweep over
>   the same corpus costs 0.668 s: literal scanning is ~16x cheaper
>   than regex.
> - derive_insights render loops: `DuckDBRow.__getitem__`
>   (helpers/core/db_engine.py:72) called 706,979 times, 0.854 s —
>   `self._cols.index(key)` is O(cols) per name access
>   (`render_metrics_notes` row loops via `_metrics_from_db`;
>   `r["entity"]` at helpers/graph/derive_insights.py:4429).

Prototype (scratch probe, 2026-12-01): mechanically derived
per-pattern mandatory-literal gates skip the finditer when the
literals cannot all be present. Pattern-scan phase over the same
1,221 bodies: 11.06 s → 4.55 s (**2.43x**), extraction output
byte-identical (**0 mismatches**), 10,128 of 40,293 pattern×body
pairs (25%) skipped outright.

## 2. S1 — literal gates for the PATTERNS body scan

**Mechanism.** For each PATTERNS entry
(helpers/graph/extract_relations.py:722-1206), walk the compiled
pattern's sre parse tree and derive ≤3 literal GROUPS such that every
match must contain ≥1 literal from EACH group:

- `LITERAL` runs accumulate (ASCII only, len ≥ 2);
- `BRANCH` starts a new group — the group unions every alternative's
  literals (a match takes exactly one alternative, so any of them
  satisfies the group). Example: subsidiary_of gates on
  {subsidiary} AND {of}; rated_by on {crisil, icra} AND
  {upgrade, downgrade, affirm, rating, assign} — unlocking only
  6–8 of 1,221 bodies;
- optional spans (`MAX_REPEAT`/`MIN_REPEAT` with mn == 0) contribute
  nothing;
- zero-width nodes (`AT`, asserts) are skipped;
- anything not provably mandatory — flag-changing `SUBPATTERN` spans
  like `(?-i:)`, non-ASCII literals, no qualifying group — leaves the
  pattern UNGATED (never skipped).

A body passes the gate iff every group has ≥1 literal present in the
haystack. That is a NECESSARY condition by construction, so a gated
skip can never drop a real match; a gate that passes merely falls
through to the unchanged finditer.

**Case-folding exactness.** PATTERNS compile with `re.IGNORECASE`, so
a literal matches through exotic folds. A full-range engine probe
(all codepoints 0x80–0x10FFFF, `re.fullmatch(escape(letter), chr(cp),
re.IGNORECASE)`, 22.2 s one-off) shows the ONLY non-ASCII codepoints
the engine folds to ASCII letters are İ/ı → i (U+0130/U+0131),
ſ → s (U+017F), and the Kelvin sign K → k (U+212A). So
`hay = body.translate(FOLD).lower()` (FOLD = those four codepoints)
makes an ASCII-literal `in hay` EXACTLY equivalent to the engine's
IGNORECASE literal match. A test re-probes the engine over the cased
codepoints (the uncased remainder is covered by the one-off full
probe) so the table stays pinned to the stdlib's actual behavior.

**Integration.** A new `helpers/graph/pattern_gate.py` holds FOLD, the
translate table, the tree walker, and `compile_gate(groups)`.
`extract_relations.py` derives gates once at import (a PATTERN_GATES
list parallel to PATTERNS); `_process_pattern_matches` computes the
haystack once per body and skips patterns whose gate fails, before
finditer. One live pattern (the case-sensitive supplier_to variant)
derives no gate and stays ungated by design.

> **Dead ends recorded (2026-12-01 probes):**
>
> - Naive windowing — hand-picked anchor literals, ±200-char windows,
>   per-window finditer: 8/33 patterns MISMATCHED extractions
>   (hand-read anchors were wrong — regulated_by matches "SEBI has
>   directed …", which 'directed by' misses) and the total was SLOWER
>   (22.85 s vs 10.1 s) — window slicing adds scans. Gates must be
>   body-level and mechanically derived.
> - v1 single-group gates: parity held but only 1.10x — an isascii
>   fast path never fired (every Companies body carries ₹/– and is
>   non-ASCII), and stopping at the first BRANCH gated weak unions:
>   customer_of gated on {key, major, largest, biggest, primary}
>   (1,192/1,221 unlocked) while the strong post-branch literal
>   'customer' went unused. AND-groups + the FOLD translate fixed
>   both.

**Acceptance.**

- Hermetic: walker unit tests (BRANCH union, optional spans,
  case-sensitivity abort, non-ASCII abort, short-literal abort,
  group cap); FOLD engine re-probe test.
- Live: gated-vs-ungated extraction parity over the Companies corpus
  as a `pytest -m live` guard, with a test-side switch to disable
  gates so the A/B run is meaningful (the prototype's 0-mismatch run
  becomes a standing test).
- Timing: re-measure the pooled Companies run and the
  extract_relations leg (the leg's three newsletter trees have
  shorter bodies; its 8.0 s budget is not at risk either way — the
  win is on full-vault targets).
- Semantics: extractor behavior unchanged (parity by construction);
  the ontology eval gate is not required for a semantics-preserving
  skip but can run once as belt-and-braces on the operator's call.

## 3. S2 — DuckDBRow O(1) column access

`DuckDBRow` (helpers/core/db_engine.py:53) is a tuple subclass whose
`__getitem__` (db_engine.py:72) does `self._cols.index(key)` — O(cols)
per name access, paid 706,979 times (0.854 s) in one derive_insights
render run, and similarly in every fetch consumer. Rows are born in
exactly four sites, all in `_DuckDBCursor.fetchone`/`fetchall`
(helpers/core/db_engine.py:110-116 and :118-125); there are no other
constructors or references in the tree.

Change: the cursor builds ONE `{col: idx}` map per result set
(`setdefault` — first occurrence wins on duplicate names, matching
`.index`), rows share that map; `__getitem__` becomes a dict lookup;
`keys()` returns the ordered names. No call-site changes anywhere
else.

**Acceptance.** Hermetic unit tests: name access, int access, KeyError
on unknown names, duplicate-column first-match, `keys()` order, plus a
before/after per-access micro-benchmark row. derive_insights leg
re-measured; every other row consumer inherits the win unchanged.

## 4. Rejected on measurement (2026-12-01)

- **derive_insights frontmatter parse-once (apparent ~1.6 s):**
  `_load_frontmatter` ran 2,979 times in the CLI profile, but a
  scan-only probe shows ZERO parses during scan — they are all
  render-path, one parse per (note × pass) across the chatter /
  Key Figures / peers passes. In `--apply` mode each pass WRITES (the
  splice assigns `fm["sources"]`, bumps `generated.at`), so the next
  pass MUST re-parse; only dry-run re-parses are redundant. A
  cross-pass cache would tune the dry-run benchmark, not the apply
  workload — rejected.
- **Integrity-leg row wrap:** `database_integrity_check` spends only
  ~0.4 s in row fetchall. S2 targets the render paths; the integrity
  leg's own row cost stays immaterial.

## 5. Queued slices (baselines recorded 2026-12-01; go after S2)

### S3 — `EntityResolver.__init__` hoist/memoize

Baselines: 1.34 s of the 6.07 s post-S1 serial Companies run — 29,919
`name_key` calls 1.07 s, `_camel_split` 0.31 s, 716,933 genexpr steps
0.25 s (helpers/graph/extract_relations.py:443); 1.37 s inside the
derive_events CLI profile; ~0.47 s per pooled worker build (×3 workers).
Post-S1 it is the top extract_relations item (~22% of serial).

Shape: audit construction sites first (per-batch vs per-file; pooled
workers each rebuild). Candidate moves: hoist to a pool initializer,
memoize `name_key`, precompute camel splits. Acceptance: resolved
identities byte-identical, serial + pooled re-measure, derive_events leg
(budget 5.0) re-measured.

### S4 — derive_events window scans (gate-machinery reuse) — evaluated NO-GO

Baselines: `_windows_lowered` 1.80 s, `_iter_bullets` 1.64 s
(helpers/graph/derive_events.py:445), 401,170 `re.search` calls
1.225 s; leg median 3.47 s (run 4985), budget 5.0; CLI profile 5.35 s
(cProfile-inflated).

Shape: enumerate the scan regexes, derive literal gates with the S1
`pattern_gate.derive_gate` machinery (already engine-exact), and share
window/sentence scans where two passes walk the same text. Acceptance:
derive_events leg ×3, gated-vs-ungated parity on a live sample.

Verdict: **NO-GO, measured 2026-12-01 — see the S4 eval record in §6.**
The inventory found the expensive paths already hand-prefiltered (the
2026-09-01 `fy`/`cy`, `_MGMT_VERB_TOKENS`, `acqui`/`purchas`,
`_CONSORTIUM_HINT_TOKENS` gates); the only ungated high-volume work is
the sense-gate pair at derive_events.py:476, and gating it is net
negative — the S1 arithmetic (gate probe ~1 µs replacing ~850 µs
finditer on 10 KB bodies) runs the wrong way on µs-scale lines.

## 6. Execution record

**S1 LANDED 2026-12-01** (operator go same day): `helpers/graph/pattern_gate.py`
new; `extract_relations.py` derives `PATTERN_GATES` at import and gates
`_process_pattern_matches` (hay once per body). Measured (same box as §1):

| run | before | after | ratio |
|---|---|---|---|
| serial `_extract_batch`, Companies (1,221 files) | 14.5 s | 6.07 s | 2.39x |
| pooled Companies (3 workers) | 7.12 s | 2.50 s | 2.85x |
| `extract_relations` perf leg (newsletters) | 3.79 s | 2.57 s | 1.47x |

(The leg's trees have short bodies, so its ratio is the floor — dense
full-vault targets get the prototype's 2.43x pattern-scan ratio.)
Budget headroom: leg 8.0 s.

Parity: `tests/test_pattern_gate.py` 14 hermetic tests (walker units,
stale-run regression, FLAGS-op py3.14 guard, group cap, FOLD engine
re-probe 0.43 s, `gate_hay` exactness vs engine, table invariants,
synthetic-note gated-vs-ungated ×4) + `test_live_companies_gated_parity`
(`pytest -m live`): gated == ungated structurally over all 1,221
Companies files, 19.7 s.

Implementation deltas vs the prototype, caught during landing:

- The BRANCH merge appended merged groups without checking MAX_GROUPS —
  the 4-group `rated_by` by-form gate violated the cap (never a parity
  risk: every merged group is individually necessary, so it was only a
  gate-cost overshoot). Cap now checked before each append.
- py3.14 no longer emits the FLAGS opcode from `sre_parse` — the
  zero-width set guards it with `hasattr`.
- The engine-equivalence contract holds only for ASCII literals (the
  engine matches `ſk` case-insensitively but `gate_hay` folds it to
  `sk`); the non-ASCII abort is what enforces that scope, and the
  exactness test pins it.

**S2 LANDED 2026-12-01** (operator go same day): `_DuckDBCursor` builds
one first-occurrence `{col: idx}` map per result set (`setdefault` —
duplicate names keep the `.index` first-match semantics); rows carry
`_cols` plus the shared `_map`; `__getitem__` is a dict hit; `keys()`
unchanged (full tuple, duplicate columns intact). No call-site changes
anywhere. Tests: 3 new hermetic (map shared per result set + no stale
leak across executes, KeyError-from-None, duplicate first-match +
full-tuple keys); contract suites green — test_db_engine +
test_fuzz_db_engine 34 passed, derive_insights render-path 62 passed,
swap-flow 5 passed, ty clean.

Measured (timeit, lambda-corrected): name access 364 → 242 ns/call on a
7-col row (**1.5x**); 24-col mixed-position access 569 → 262 ns
(**2.2x** — the win scales with column count, since it removes an
O(cols) scan). Honest leg-level expectation: the profile's 0.854 s /
706,979 accesses was cProfile-inflated (~4.7x per-call overhead); the
unprofiled delta is ~0.09–0.22 s on the derive_insights leg — within leg
noise. Leg ×3 on the day: 9.60/9.66/9.74 s vs the 8.40 s run-4985
clean-box median, while the extract_relations control leg read
3.44/2.80 s vs its own 2.57 s S1 median on the same hot box (+9–34%
inflation) — leg-level judgment waits for the next clean perf run; the
per-access win is box-independent and inherited by every fetch consumer.

**S4 evaluated 2026-12-01 — NO-GO (read-only A/B, no code change).**
`derive_gate` handled the shapes cleanly: `_ACQUISITION_SENSE_RE` → 2
AND-groups ({takes over, took over, acquire, acquired, acquisition,
purchase, purchased, buy, bought} AND {arm, business, unit, contract,
stake, asset}); `_MODE_SENSE_RE` → 3 groups ({evolv, shift, transition,
transform, pivot} AND {from, into, to} AND {model, business, strategy,
carrier, operation}); `_FORWARD_RE`/`_CONSORTIUM_HINT_RE` derive 1-group
unions; `_PCT_RE`/`_MONEY_OR_KEYWORD_RE` derive None (digit classes /
₹-class — no usable literal). Live A/B over the full Companies corpus
(`extract_from_prose`, counting vs gate-checked wrappers):
parity PASS (471 events structurally identical); 158,656 ACQ + 158,534
MODE searches, **99.8% gated away** — but wall 2.85 s → 3.00/3.09 s
(**0.951x, net negative**). Cost structure: the sense regexes are
µs-scale alternations on short lines (~0.8 µs/call unprofiled — the
profiled 3 µs/401K figure is cProfile-inflated ~4x), while the probe
pays `translate(FOLD).lower()` per line plus 9–13 `str.find` group scans
that all miss on non-matching lines. S1's win came from gate probe ~1 µs
replacing ~850 µs finditer on 10 KB bodies × 33 patterns; derive_events'
expensive paths already carry 2026-09-01 hand prefilters (`fy`/`cy`,
`_MGMT_VERB_TOKENS`, `acqui`/`purchas`, `_CONSORTIUM_HINT_TOKENS`), and
the residue is cheaper than its own gate. Doctrine: literal gates pay on
(long-body × many-pattern) scans, not on short-line sparse alternations.

**S1 fixup 2026-12-01 — gate parity bug (walker fused literals across an
optional REPEAT), found and fixed.** Caught by
`tests/test_extract_relations_extraction.py::TestInstitutionLanes::
test_pattern_scoped_regulator_not_a_company_edge` ("tie-up with RBI"
expects an unresolved jv_with) — reproduces at the S1 commit with the S3
diff stashed, so it shipped with S1, not S3. Mechanism: `_walk` skipped
an optional `MAX_REPEAT/MIN_REPEAT` (mn == 0) with a bare `continue`,
letting the pending run concatenate across it — `tie[-\s]?up` gated as
the fused literal **"tieup"**, a substring of NO match ("tie-up" ≠
"tieup"), so real matches were wrongly blocked; `colou?r` gated as
"colour" and blocked "color" the same way. The union alternatives in the
tie-up jv_with gate ({tieup, in, strategic, partnership, alliance}) hid
the bug for the branch's other alternatives, and the live Companies
corpus happened to contain no "tie-up"-shaped jv mention — the synthetic
test caught what the corpus could not. Fix (`helpers/graph/pattern_gate.py`,
REPEAT mn==0 branch): flush + clear the pending run before skipping the
optional span. Gates become permissive-or-equal (splitting a fused run
into positional groups weakens the requirement; MAX_GROUPS cap still
drops trailing groups). Gate diff across all 33 PATTERNS: **exactly one
changed** (jv_with tie-up: old {tieup, …}/{…} → {tie, in, strategic,
partnership, alliance}/{up, partnership, with, alliance}); 32/33
bit-identical. Verification: `test_pattern_gate.py` 16/16 incl. new
hermetic regression `test_optional_separator_not_fused_into_adjacent_
literals` (both shapes) and the live Companies gated-vs-ungated parity
re-run; `test_extract_relations_extraction.py` 57/57; ruff/ty/format
clean. Lesson: corpus parity proves soundness only over the corpus it
sweeps — optional-separator shapes need a hermetic test of their own.
