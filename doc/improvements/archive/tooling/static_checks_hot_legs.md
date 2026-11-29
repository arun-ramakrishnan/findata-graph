---
title: "static_checks: C901 sweep tokenised once, residue prefilter made sound"
status: "executed"
filed: "2026-11-30"
executed: "2026-11-30"
completed_md: "583"
area: "helpers/validators/static_checks.py, tests/test_parity_harness.py, tests/test_static_checks.py, tests/run_perf_benchmarks.py"
---

# static_checks: C901 sweep tokenised once, residue prefilter made sound

Origin: `wall_time_reclaim` (#581) S6 — "static_checks parse reuse,
measure per-check first". The measurement corrected the premise, so the
work is filed here instead of as an addendum to the archived proposal.

## Premise correction

The survey claim was "the corpus is re-parsed per check; a parse-once
cache reclaims 5-7 s". Both halves are wrong:

- #575's per-process cache already removed the cross-check re-parse.
- The 8.57 s attributed to `check_dead_c901_noqa` was a cProfile-inflated
  figure.

Unprofiled first-pass wall per check, fresh process each repeat, quiet
box (load1 1.00, 5 repeats):

| check | median | share |
|---|---|---|
| Dead C901 noqas | 2.708 s | 56.2% |
| SQLite residue idioms | 1.846 s | 38.3% |
| Coverage ledger | 0.168 s | 3.5% |
| other 23 checks combined | ~0.15 s | 3% |

Leg wall 5.20 s. Honest ceiling for this arc: about 2.1 s per run.

## Evidence

- **E1 — where the C901 sweep spends its 2.7 s.** `rglob("*.py")` lists
  12,916 paths in 0.186 s and discards 12,187 of them (SKIP_DIRS is
  filtered after listing, not pruned). `_suppression_targets_for_root`
  tokenizes all 729 kept files: 1.439 s, of which 0.706 s goes to the
  616 files whose text has no `C901` substring and so cannot hold a
  suppression. `_def_lines` (ast.parse) over the 98 targets — 110,307
  lines, the largest files in the repo — is 1.106 s. The ruff subprocess
  is 0.080 s; the temp mirror 0.057 s.
- **E2 — def lines from tokens match the AST.** A name -> def-line table
  built from `def` NAME tokens equals `_def_lines` on 729/729 repo files
  (321,798 lines) and on 10/12 synthetic cases. The two diffs are
  unparsable inputs (`async` / `def` on separate lines; a comment between
  `def` and the name), where the AST path returns `{}` via SyntaxError.
  Over the 98 targets the token table costs 0.517 s against 1.310 s — and
  those files are already tokenized to find their suppressions, so
  collecting def lines in that pass costs close to nothing.
- **E3 — the residue leg has no safe in-process win.** 295 helper files;
  70 pass the raw-source regex and all 70 also pass the token prefilter,
  so running the token pass first removes no AST work. The token loop is
  0.561 s (225 files); the AST path about 1.2 s (70 files).
- **E4 — the residue prefilter is not sound.** Its contract is "a file
  whose decoded string tokens contain none of the defect patterns cannot
  yield a finding, so `ast.parse` can be skipped". The AST pass reports a
  finding that the prefilter suppresses for:
  - **h1** a fragment-free token in a concatenation run is quote-stripped,
    not decoded — `'SQL = "SELECT 1 WHERE a IS NOT " "\\x3f"'`
  - **h2** an encoded keyword in a fragment-free token —
    `'SQL = "SELECT \\x6dax(a, b) FROM t"'`
  - **h3** `FSTRING_MIDDLE` is regex-checked raw —
    `f"SELECT 1 WHERE a IS NOT \x3f"`
  - **h4** a field-less f-string merges with adjacent pieces into one
    Constant (`f"IS NOT " "?"` -> `'IS NOT ?'`), but the prefilter resets
    its run at every FSTRING token
  - **h5** `TSTRING_*` tokens (PEP 750) are never inspected, while the
    AST pass reports their Constant parts

  h1-h3 reproduce end-to-end: prefilter False, 0 findings today, 1 from
  the AST loop. All five need escape encoding or 3.12+ string syntax, so
  an accidental regrowth through them is unlikely — but the leg is
  blocking, and these are exactly the shapes a generated or obfuscated
  literal takes.

## Slices

- **S1 — C901 byte prefilter and pruned walk.** Walk with `os.walk`,
  pruning SKIP_DIRS instead of listing them. Skip a file when its bytes
  contain neither `C901` nor a NUL byte: a suppression comment must carry
  the substring, and NUL bytes mark a non-ASCII-compatible source encoding
  where the test would not apply. Expected −0.9 s.
- **S2 — def lines from the one tokenize pass.** `_c901_scan(path)`
  returns (suppression comments, def lines) from a single pass;
  `_c901_comment_lines` becomes its first element. `check_dead_c901_noqa`
  reads def lines from the scan and no longer calls `_def_lines`.
  `_def_lines` stays as the AST oracle for the parity test. Expected
  −1.3 s.
- **S3 — residue prefilter made sound.** One run of adjacent string
  pieces that does not break at FSTRING/TSTRING boundaries; a STRING token
  is decoded (literal_eval) when it has a fragment or a backslash; a
  non-raw f/t-string middle with a backslash is decoded, or treated as a
  candidate when it cannot be; t-string middles are inspected.
- **S4 — budget.** `static_checks` 14.0 s is quiet-box x2 of the 7.08 s
  pre-arc wall. Re-set it to quiet-box x2 of the measured post-arc wall.

## Acceptance

- S1/S2: `check_dead_c901_noqa` advisory output on the live tree is
  unchanged line for line (98 files swept, 190 functions over threshold,
  no drift notes). Parity test: scan def lines == `_def_lines` for every
  live target, plus the synthetic cases.
- S1/S2 behaviour change, recorded: for a target that does not parse, def
  lines now come from tokens instead of `{}`, so a suppression on a real
  `def` line reads "stale" rather than "misplaced". Advisory wording only;
  the blocking "Python syntax" check owns the parse failure.
- S3: a differential fuzz (seeded) asserts `AST pass reports a finding`
  implies `prefilter says candidate`, over random piece/escape/quote
  combinations; seeded-bad tests pin h1-h5; the seven existing residue
  tests stay green; AST truth over all 295 live helper files is 0
  findings, so the fix changes nothing on the tree today.
- Timing: per-check medians before/after from the same script.

## Dead ends (measured, not attempted)

- Cross-check AST cache — nothing left to dedupe (premise correction).
- Token pass before the AST pass in the residue leg — E3.
- Residue token-loop micro-optimisation — about 0.1 s; not worth touching
  a blocking leg for.
- Dirty-scoping the two legs — both are whole-tree properties and run
  full even under `--dirty`; gating them on the dirty set is a policy
  call, not a perf fix.

## Parked

- A cross-run, content-addressed cache for the two legs (key sha256 of
  source bytes). Larger payoff — repeated `--dirty` runs would drop to
  well under a second — but it puts mutable state under a validator, and
  the perf leg would then time a warm cache. Operator decision.

## Execution record (2026-11-30, S1-S4 executed)

All slices landed; frontmatter stays `proposed` until archive.

- **S1.** `_pruned_py_files` (os.walk, SKIP_DIRS pruned in `dirnames[:]`,
  yielded sorted) and `_may_c901` byte prefilter (`b"C901"` or NUL;
  unreadable files stay candidates for `_c901_scan`'s error path). Target
  leg 1.625 s (0.186 rglob + 1.439 tokenize) -> 0.645-0.717 s over five
  fresh processes. Target set identical: 98 = 98.
- **S2.** `_c901_scan(path)` -> (suppression comments, def lines) from one
  `tokenize.tokenize` pass; `check_dead_c901_noqa` reads both tables from
  it; `_def_lines` stays as the AST oracle (parity 729/729 live files).
  Check first pass 2.708 -> 0.75-0.94 s. Advisory output line-for-line
  unchanged ("c901-swept 98 file(s); 190 function(s) over threshold", no
  drift notes, 0 blankets). Def-line detail the probe missed: `async` and
  its `def` are one logical line in valid source, so NEWLINE correctly is
  NOT a filler token; for unparsable source the token table reports the
  def NAME's own line.
- **S3.** The prefilter is now sound. One run of adjacent pieces spanning
  FSTRING/TSTRING START/MIDDLE/END; prefix stack for nested f-strings;
  pieces decoded by a hand-written unescape (`\xHH`, octal, `\u/\U`,
  `\N{NAME}`, simple escapes, backslash-newline join; unknown escapes stay
  as written — CPython's own rule; malformed input answers candidate).
  **h6, found while implementing:** the fragment trigger read single
  pieces, so a pattern whose fragment straddled two literals
  (`"SELECT mi" "n(a, b)"`, an f-string middle cut at a `\N{...}`) was
  invisible; the trigger now reads the whole open run. Differential fuzz,
  seed 20261130: the old prefilter missed 143 of 412 truth-positive cases
  (135 of them escape/concat/f/t-only, i.e. invisible to a raw-source
  scan); the landed version misses 0, with 0 count mismatches, across
  8 seeds x 20k generated sources (58,838 valid cases, 7,863
  truth-positive). Decoder parity vs `ast.literal_eval` over the whole
  repo: 119,997 str STRING tokens + 267 bytes + 16,258 f/t middles, 0
  mismatches. Whole tree: 295/295 helper files normal == forced, 0
  AST-truth findings (no behaviour change on the live tree). Cost is
  unchanged (prefilter 0.77 s, 70 candidates, 225 skipped), and the leg
  end-to-end still needs it: no-prefilter 2.459 s vs 1.862 s median over
  9 fresh processes each — E3's "reorder" dead end stands, the prefilter
  itself earns its keep (~0.6 s).
- **S4.** `static_checks` budget 14.0 -> 7.0 s (leg wall 7.08 -> 3.48-3.69
  at load1 1.9-2.5; 2x the observed minimum).
- Tests: tests/test_parity_harness.py +4 (scan/oracle parity on a synthetic
  tree, unparsable-source def lines, token-error path, walk pruning +
  NUL/dangling-symlink targeting); tests/test_static_checks.py +13 (11
  seeded-bad h1-h6 cases, the escape-only cost guard, the 3,000-case
  seeded corpus). 168 pass in the two files; ruff (incl. isolated C901 on
  the module), ty, `make static-checks` green.
