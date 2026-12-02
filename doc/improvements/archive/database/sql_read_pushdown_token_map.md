---
title: "SQL read pushdown for the name-token candidate map + RPT disclosure collapse — pure-regexp SQL arm behind an auto backend"
status: executed
filed: "2026-12-02"
executed: "2026-12-02"
completed_md: "593"
area: "helpers/maintenance/name_token_candidates.py (set-based SQL arm + backend=auto), helpers/graph/derive_hyperedges.py (collect_rpt_disclosure_sets SQL collapse)"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). Born
     archived (skylake_igpu_eval precedent): filed and concluded the same
     day, so the file lands directly in archive/ with executed
     frontmatter. -->
# SQL read pushdown for the name-token candidate map + RPT disclosure collapse — pure-regexp SQL arm behind an auto backend

**Date:** filed 2026-12-02 · executed 2026-12-02 · **Status:** EXECUTED (completed.md entry 593) ·
**Area:** `helpers/maintenance/name_token_candidates.py` (new set-based
SQL arm + `backend="auto"|"py"|"sql"`), `helpers/graph/derive_hyperedges.py`
(`collect_rpt_disclosure_sets` SQL collapse), `tests/test_name_token_candidates.py`.

> **Record:** filed and concluded the same day (2026-12-02) from a
> paired-trial arc the operator steered live: probe which algo read
> loops have SQL headroom, wire the winners, then flip the token-map
> arm from a parity-first hybrid to a PURE-regexp SQL tokenizer on the
> operator's ruling (unicode folding variance accepted; ASCII exact).
> All of sections 2–3 landed; the size gate of section 5 was built and
> removed the same day on a second operator ruling.
>
> **Follows:** the algorithms assessment survey (doc/local/evaluations/
> algorithms_assessment.md §9, completed.md entry 494) which left fuzzy
> pushdown measured-not-adopted and recorded the SQL wins since landed
> (FTS rank-in-SQL, write-path set-based sweep, graph-lane HNSW); the
> pattern literal gates arc (completed.md entry 592) — same doctrine of
> measuring before touching, and the same Turkish-İ fold map appearing
> on the regex side of the fence; the write-path txn arc (completed.md
> entry 577) which already made writes set-based — this arc is the read
> frontier of the same question: can more algo processing be driven via
> SQL.

## 1. The measured problem

The name-matching lane (`helpers/maintenance/name_token_candidates.py`)
built its token-inverted map and candidate pair enumeration as a
per-name Python loop over `tokenize()`. On the live store that loop
owns ~97 ms at the default universe (1,213 embedded company names) and
~408 ms at the wide `all_companies` universe (29,568 names), and the
loop was hash-order-dependent in its pair claim until this arc (see
section 2). The question (operator, 2026-12-02): "can we drive more
algo processing via SQL" — the write side had already gone set-based,
the read side still had per-row loops.

> **Measured (2026-12-02, quiet box, live memory/research.duckdb
> read-only, paired trials):**
>
> - Token-map SQL feasibility (df band 2..5, rarest-token claim, hit
>   join): SQL-to-Python wall ratio 0.80x at 1,213 names → 1.58x at
>   5k → 2.21x at 10k → 2.80x at 15k → 2.87x at 29,568 names. Crossover
>   ≈ 2–3k names; parity within 0.1% on that trial's tokenizer.
> - RPT disclosure collapse (`collect_rpt_disclosure_sets` in
>   derive_hyperedges): the per-ref Python loop cost 182 ms against a
>   set-based SQL collapse at 186 ms — never hot, but the loop shape
>   (and its sqlite-style `for ... in conn.execute` iteration, illegal
>   on a raw DuckDBPyConnection) was the last per-row read in a hot
>   write-adjacent path.
> - Probed and left alone: events participants
>   (`derive_hyperedges.py:781`) — 1.9–2.8 ms total, no headroom;
>   speaker census grouping — policy-laden, 24.6 ms, no wall; vector
>   similarity self-join for near_duplicate_notes — SQL LOST to numpy
>   GEMM by 4.71 s (the survey's standing negative); no live sampling
>   sites exist for `USING SAMPLE`.
> - Bulk VARIANT reads over graph_edges (61,644 rows with a
>   properties payload): full fetchall 124 ms vs count-only 41 ms vs
>   grouped census 43 ms — census/aggregate consumers should stay
>   fully in SQL, transfer is 2/3 of the wall.

## 2. What landed — the token-map SQL arm

`generate_candidates` gained `backend="auto"|"py"|"sql"`. The SQL arm
is ONE statement (plus two small registered tables), pure-regexp
tokenizer per the operator's flip ruling:

- Unicode split: `regexp_replace(lower(name), '[^\p{L}\p{N}]+', ' ', 'g')`
  then `string_split_regex` on spaces — the RE2 analogue of Python's
  `isalnum` splitting (the first trial's ASCII class `[^a-z0-9]`
  over-split every accented name and diverged wholesale: 9,356 of
  11,839 wide rows; the `\p` classes are what make a pure-SQL tokenizer
  viable at all).
- Alpha-only tokens of length > 2 (`regexp_full_match(tok, '\p{L}+')`),
  stopword drop against a registered Arrow table of the module's
  STOPWORDS (+ NOISE_STOPWORDS under `strict`).
- df band `HAVING count(*) BETWEEN 2 AND max_df`; pair enumeration via
  postings self-join on SQL-lowered keys `a.k < b.k`; unique-pair claim
  = rarest token via a QUALIFY row_number window ordered by (df, token)
  — the same deterministic rule the Python loop iterates by (the py
  arm's `by_token` walk was sorted this arc; it used to claim pairs in
  hash order via set iteration).
- Existing-edge hit: LEFT JOIN against a both-orders edge-key subquery
  built IN-SQL — `trim(source, chars)` + `lower()`, UNION-deduped,
  mirroring `load_existing_pairs`' strip/falsy/self filters. An earlier
  shape shipped the 81,146-row edge set to Python and registered it via
  Arrow: 247 ms load + 284 ms register, i.e. the transfer cost 2x the
  eventual statement. Folding happens in SQL on both sides (pair keys
  and edge keys), so the arm is internally consistent by construction.
- The df-band token count for stats rides the same statement as a
  1-row CROSS JOIN against the df CTE (CTEs are not addressable after
  execution; a second pass would re-pay the tokenizer).

Backend law (operator ruling 2026-12-02, second): auto routes EVERY
DuckDB connection to the SQL arm and sqlite to the Python loop — no
size threshold. A first-cut gate (`_SQL_MIN_NAMES = 5_000`, routing
small universes to py because a cold connection adds ~300 ms one-time
first-statement cost) was built and removed the same hour: the operator
ruled the cold cost is tiny and per-connection, not per-call, so SQL
everywhere wins. `is_duckdb_conn` discriminates the engines (true for
raw duckdb conns AND the `_DuckDBConn` funnel wrapper that
`helpers.core.db.connect` returns for `.duckdb` paths — production
`main()` reaches the SQL arm through it, and the wrapper exposes no
`register`, so Arrow registration goes through `getattr(conn, "raw",
conn)`).

Python arm determinism fix (kept regardless of backend): the
`by_token` walk is sorted by (df, token) so the pair claim is the
rarest token — the docstring always said so but set iteration made it
hash-order-dependent.

## 3. What landed — the RPT disclosure collapse

`collect_rpt_disclosure_sets` (derive_hyperedges) now computes its
(ref, relationship) pair set and (ref, member, rel) vote counts in two
set-based statements: DISTINCT source/target JSON unnest for pairs,
GROUP BY with count(*) over a UNION ALL of both member directions for
votes. Byte-identical live output (602 groups, 14,969 roles, count
multimaps 1,974 → 1,892 pre/post collapse — same multiset, different
iteration order); wall-neutral by measurement (182 → 186 ms, the loop
was never hot). The value is shape, not speed: the last per-row read
loop in the hyperedge path becomes declarative SQL, and the quoted
`json_extract` render is kept because `normalise_relationship`'s
contract consumes the quoted form.

## 4. The parity ruling — accepted unicode folding variance

DuckDB's `lower()` is RE2 simple case folding (Turkish İ folds to
plain `i`, one codepoint); Python's `.lower()` is the full mapping
(İ → `i` + combining dot U+0307, and `isalnum` SPLITS at the combining
dot, so Python tokenizes `İmalat` as `i`+`malat` where DuckDB sees
`imalat`). The operator ruled the variance acceptable (2026-12-02,
"flip to pure regexp"): the default universe is ASCII and stays exact;
unicode universes may produce different candidates per arm, each
internally consistent.

> **Measured (2026-12-02, live wide universe, 11,839 rows):**
>
> - py-only 7 rows, sql-only 10 rows — every tokenizer divergence
>   involves folding-sensitive unicode (İ/ş/ı names: Turkish A.Ş
>   suffixes, Bilgisayar/İmalat pairs); hits identical at 850/850;
>   totals differ only by those rows.
> - The 2 rows that looked ASCII (`TOYODA GOSEI CO` vs `Toyoda Gosei
>   Co`) are the pre-existing display-variant churn: `load_company_names`
>   keeps whichever case-variant the per-call DISTINCT order surfaces
>   first, documented in the module docstring, unrelated to the
>   tokenizer.
> - `test_unicode_re2_divergence_pinned` pins the exact shape on an
>   İpek fixture where the arms find DIFFERENT candidates from the
>   same input (Python pairs via `pek`, SQL via `ipek`), so a future
>   regexp tweak cannot silently re-diverge elsewhere or re-converge.

## 5. Rejected on measurement

- Hybrid postings arm (shared `tokenize()` registered via Arrow, SQL
  owns the joins): parity-exact by construction but the Python postings
  build dominates — wide wall 408 → 407 ms, default 97 → 170 ms. It
  was the first landing of the arc and was superseded by the flip the
  same day; its registered-CTE lesson survives (a base-table column is
  invisible to later CTEs unless re-projected).
- CASE-swapped single-scan hit join (one graph_edges scan emitting both
  orders via CASE): 830 ms flat vs 172 ms for the two-scan UNION —
  putting CASE expressions in join keys collapses the DuckDB hash
  join. Two scans of a cheap filter beat one scan with an opaque key.
- Size-gated auto routing: built (`_SQL_MIN_NAMES = 5_000`), removed
  same day per operator ruling (section 2).
- A `btrim`-based edge filter: btrim does not exist on DuckDB
  (Postgres-ism); the two-arg `trim(x, chars)` is the equivalent.

## 6. Execution record

> **Walls (2026-12-02, live store through the production funnel
> wrapper):**
>
> - Wide universe 29,568 names: py 440–477 ms, SQL 239–270 ms warm =
>   1.7–1.85x; bare-conn trial best case 2.87x (its harness excluded
>   the names load both arms pay).
> - Default universe 1,213 names: py 139 ms, SQL 151 ms warm ≈ parity;
>   cold connection 505 ms once per connection (~300 ms first-statement
>   pipeline cost), accepted per ruling.
> - RPT collapse: 182 → 186 ms (neutral, shape win).

Verification: `tests/test_name_token_candidates.py` 12/12 (backend
parity on fixtures, rarest-token claim determinism, sqlite fallback via
`test_sqlite_backend_auto_falls_back_to_py`, unicode parity on the
converging İçecek fixture, the divergence pin), `test_fuzz_name_tokens`
10/10, hyperedge suites 24/24, ruff check + format clean.
`make search-fresh` converged (APPLY then plain rc=0). Doctrine
recorded in memory (algorithms-sweep-2026-11.md): pure-regexp flip law,
funnel-wrapper register law, CASE-in-join-keys law, mirror-edge UNION
dedupe (a raw both-orders register emitted the exact-dup pair twice and
a parity test caught it), fetchall-not-iteration on raw DuckDB conns.

Open follow-on (not scheduled): the SQL arm makes per-call cost cheap
enough that batch consumers could hold ONE connection across shards —
the cold-start tax only bites per-connection, so connect-per-call
callers would re-pay it; no current caller does.
