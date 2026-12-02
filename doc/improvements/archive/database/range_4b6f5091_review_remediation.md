---
title: "range 4b6f50912..424994921 review: medium remediation slices"
status: deferred
filed: "2026-12-02"
executed: "2026-12-02"
completed_md: "595"
area: "helpers/maintenance/{shareholding_sync,related_party_sync}.py, helpers/graph/{layout,extract_relations,pattern_gate}.py, helpers/core/{db_engine,duckdb_shared}.py, helpers/misc/database_integrity_check.py, helpers/maintenance/enrich_relations.py, tests/"
slices:
  - id: "S1"
    title: "restore the graph_edges UNIQUE(source,target,edge_type) contract"
    status: "executed"
    executed: "2026-12-02"
  - id: "S2"
    title: "layout sidecar cache: compare stored engine to the resolved lane"
    status: "executed"
    executed: "2026-12-02"
  - id: "S3"
    title: "db_engine cross-catalog ghosting: table_catalog = current_database()"
    status: "executed"
    executed: "2026-12-02"
  - id: "S4"
    title: "revive check_dangling_agent_ids (qualify the outer agent_id)"
    status: "executed"
    executed: "2026-12-02"
  - id: "S5"
    title: "layout numpy fallback self-cell zeroing regression"
    status: "executed"
    executed: "2026-12-02"
  - id: "S6"
    title: "DuckDBRow.__getitem__ KeyError -> IndexError parity"
    status: "executed"
    executed: "2026-12-02"
  - id: "S7"
    title: "resolve_path honors FINDATA_RESEARCH_DB_PATH under auto"
    status: "executed"
    executed: "2026-12-02"
  - id: "S8"
    title: "materialize Iterable[Edge] once in _insert_edge_batch_duckdb"
    status: "executed"
    executed: "2026-12-02"
  - id: "S9"
    title: "_persist_gf_metrics_duckdb: one transaction for DELETE+INSERT"
    status: "executed"
    executed: "2026-12-02"
  - id: "S10"
    title: "pattern_gate _flush: skip duplicate terminal group"
    status: "executed"
    executed: "2026-12-02"
  - id: "S11"
    title: "vec_search mirror micro-findings (best-effort lane)"
    status: "deferred"
    executed: null
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->

# range 4b6f50912..424994921 review — medium remediation slices

**Date:** 2026-12-02 · **Status:** PROPOSED ·
**Area:** graph-edge writers + schema contract, layout cache/fallback, db_engine
structural introspection, integrity checks, DuckDBRow/pattern_gate sharp edges

## 1. Motivation

The 2026-12-02 three-leg review of the landed range `4b6f50912..424994921`
(delegation + goldfish ×3 lenses + scan; verdict
`outputs/reviews/review_verdict_4b6f5091..42499492.md`, ledger row legs
delegation+goldfish+scan) surfaced 5 Medium + 6 Low findings, 0 blockers.
Every Medium is the same species: **fixture blindness** — a test pins the
wrong lane, the wrong engine, the wrong schema, or an unqualified column,
so a real defect ships green. None is visible to any current gate leg.
No slice touches rosters, crosswalks, hierarchies, or extractor rules —
no eval-gate bullet required; every slice carries a mutation-check test
(a fix is not closed until its test is proven red on the bug).

## 2. The finding set (Medium only; Low slices in §4)

| # | Sev | Where (HEAD) | Defect |
|---|---|---|---|
| E3 | MED | live `graph_edges` DDL + writers (`shareholding_sync.py:940-959`, `extract_relations.py:2875/:2917`, `related_party_sync.py:914,:932,:1132,:1366,:1395,:1540`, `_edge_writer.py:101`, `enrich_relations.py:583/:1067/:1801`, `build_sector_hierarchy.py:638`, `triage_pending_relations.py:1254`, `migrate_to_graph_edges.py:503`) | The live store carries `PRIMARY KEY(id)` + 3 non-unique indexes only — the `UNIQUE(source, target, edge_type)` the writers' comments and `ON CONFLICT` targets assume never survived the DuckDB rebuild. `apply_candidates` crashes on next run (`BinderException: The specified columns as conflict target are not referenced by a UNIQUE/PRIMARY KEY CONSTRAINT or INDEX`, reproduced on a live-DDL clone); `INSERT OR IGNORE` degenerates to plain INSERT (rerun → 2 rows). Live data still clean (0 dup groups / 86,964 edges) — a landmine, not yet a corpse. Test gap: `tests/test_shareholding_sync.py` runs `apply_candidates` sqlite-only (:182, :736). |
| E1 | MED | `helpers/graph/layout.py:402` vs `:414` (861f7f197) | Sidecar staleness check compares the STORED `engine` to the numpy constant `ENGINE` while the writer stores the RESOLVED lane (`fa2-anchored-rust` by default) → cache never hits on the product-default lane (probe: second `load_or_compute_positions` returns `recomputed=True`, ~9.12 s instead of ~instant; the advertised 10.9× win silently lost). Invisible: the cache-hit test pins `LAYOUT_RUST=off`. |
| F1 | MED | `helpers/core/db_engine.py:510, :583, :695` | `table_info`/`table_exists`/`quick_check` filter `information_schema` on `table_name` only — with the sqlite mirror ATTACHed, columns return twice and `table_exists` stays true after a duck-side DROP. Gates every structural check in `database_integrity_check.py` + `ontology_eval_gate.py:158, :247-248` (false-green class). |
| E2 | MED | `helpers/misc/database_integrity_check.py:980` (7eb62a2fe) | Unqualified `agent_id` in the NOT EXISTS binds to the inner scope ⇒ `pa.agent_id = pa.agent_id` ⇒ `check_dangling_agent_ids` can never report an orphan (probe: real method `orphaned: 0` on a seeded ghost; qualified SQL returns 1 on both engines). |
| #1 | MED | `helpers/graph/layout.py:310, :332` (861f7f197) | Numpy fallback zeroes `(lo+i, i)` instead of `(lo+i, lo+i)` when unanchored (`cols = rows` replaced the base's `np.arange(lo, hi)`); bites 256 < n ≤ 1024 on the fallback engine (probe max\|diff\| 8 @n=300, 61 @n=1024; Rust default unaffected). Parity fixture `_seeded_graph(n=220)` never enters the regime. |

## 3. Slices — Medium

### S1 — restore the graph_edges UNIQUE contract (E3)

**Mechanism DECIDED (operator, 2026-12-02): (a) restore the constraint** in
the rebuild DDL — the constraint IS the contract; writer-side workarounds
(option (b), anti-join upserts) are rejected.

(a) **Restore the constraint** in the rebuild DDL
(`UNIQUE(source, target, edge_type)`; note the 86,964-row rebuild and the
570b1a3c8 FK-drop rebuild choreography) — restores the documented
one-interval-per-pair semantics AND makes every existing
`ON CONFLICT`/`INSERT OR IGNORE` site behave as written.

(b) **Constraint-agnostic writers** — anti-join UPDATE + `INSERT … SELECT …
WHERE NOT EXISTS` in the five writer families above; keeps the schema as-is
but leaves the interval contract unenforced for future writers.

Preference: (a) — the constraint is the contract; writer-side workarounds
must be re-discovered by every new writer forever. Either way, an
**S1 contract test rides along** (not option (b) — a distinct artifact):
one live-DDL clone test — clone `graph_edges` from
`duckdb_tables().sql` + the sequence DDL (not a hand-declared fixture),
run `apply_candidates` and `_insert_edge_batch_duckdb` twice, assert
idempotent (no duplicate rows, no exception). This test would have gone
red on landing day. The clone naturally pins the `variant_typeof(properties)
= 'VARCHAR'` storage shape (86,964/86,964 live) that `reopen_current`'s
JSON-set path silently depends on. Mutation: revert the writer fix (or
drop the constraint) → clone test RED.

**Status: LANDED 2026-12-02 (option (a)).**
`helpers/maintenance/ensure_graph_edges_unique.py` (idempotent one-txn
rebuild; preconditions abort on dup groups / agent_id FK orphans / column
drift; F1-safe introspection via `duckdb_constraints()` + `PRAGMA
table_info`); integrity gate `check_graph_edges_unique` registered
(error severity) in `helpers/misc/database_integrity_check.py`; contract
tests `tests/test_graph_edges_unique_contract.py` (36/36 incl.
shareholding lane; mutation teeth: pre-contract apply raises
`duckdb.BinderException`, pre-contract edge batch duplicates). Live store
migrated: 86,964 rows preserved, constraint + `ge_type_idx`/`ge_target_idx`/
`ge_valid_idx` verified, 0 dup groups; integrity check green on the live
store. Collateral cutover drift intentionally NOT restored here (out of
S1 scope): the source/target → entities FKs and the
CHECK (source != target) / json_valid(properties) CHECKs.

### S2 — layout sidecar cache: compare stored engine to the resolved lane (E1)

`layout.py:402`: stale check reads the sidecar's `engine` field but must
compare against the RESOLVED lane (`_fa2_kernel_lane()[0]`), i.e. the same
value `:414` writes — not the `ENGINE` constant. Accept: under
`LAYOUT_RUST` unset (default), second `load_or_compute_positions` with an
unchanged edge set returns `recomputed=False`. Teeth: cache-hit test moves
to the DEFAULT lane (the current test pins `LAYOUT_RUST=off`, which is why
this shipped); mutation (revert to `ENGINE` compare) → RED.

### S3 — db_engine cross-catalog ghosting (F1)

`table_info` (:510), `table_exists` (:583) and `quick_check` (:695) gain
`table_catalog = current_database()` in their `information_schema`
filters. Accept: with a mirror ATTACHed as `fin`, `table_info` returns
each column once; after a duck-side `DROP TABLE`, `table_exists` is False.
Teeth: the probe promoted to a test (ATTACH-mirror fixture); mutation
(remove the catalog predicate) → RED. This de-false-greens every
structural check in `database_integrity_check.py` +
`ontology_eval_gate.py`.

### S4 — revive check_dangling_agent_ids (E2)

Qualify the outer reference (`a.agent_id = pa.agent_id`) at
`database_integrity_check.py:980`. Accept: a seeded ghost agent row
reports `orphaned: 1` via the real method on BOTH engines. Teeth:
seeded-ghost test; mutation (revert to unqualified) → RED.

### S5 — layout numpy fallback self-cell zeroing (#1)

Restore per-chunk absolute indices when unanchored:
`cols = np.searchsorted(anchor_idx, np.arange(lo, hi)) if anchored else
np.arange(lo, hi)` (or keep `rows` and offset the zeroing by `lo`) at
`layout.py:310`, so `:332` zeroes `(lo+i, lo+i)`. Accept: n=300 numpy
solve matches the Rust kernel to float tolerance (probe harness already
computes max\|diff\|). Teeth: parity fixture at n=300 (in-regime:
256 < n ≤ 1024, numpy engine pinned); mutation (revert to `rows`) → RED.

## 4. Slices — Low tier

| # | Where | Defect | Fix shape |
|---|---|---|---|
| S6 | `helpers/core/db_engine.py:72` | `DuckDBRow.__getitem__` raises `KeyError` where `sqlite3.Row` raises `IndexError` — drop-in parity sharp edge, no live caller today. | Raise `IndexError` for out-of-range integer access (keep `KeyError` for string keys, matching both prototypes); one parity test. |
| S7 | `helpers/core/db_engine.py:365` | `resolve_path` ignores `FINDATA_RESEARCH_DB_PATH` under `auto` for pathless calls (`opt_in` at :362 treats auto≡duckdb). | Route the env override ahead of the auto branch; test pins override-wins-under-auto. |
| S8 | `helpers/graph/extract_relations.py:2893` | `_insert_edge_batch_duckdb` re-iterates `Iterable[Edge]` in the per-row fallback (:2902/:2934); a generator caller would silently insert nothing on fallback (both current callers pass lists). | Materialize `edges = list(edges)` at entry; test with a generator + forced fallback. |
| S9 | `helpers/maintenance/enrich_relations.py:2404, :2413` | `_persist_gf_metrics_duckdb` runs DELETE and INSERT in two transactions (sqlite path :2504 uses one) — crash between them leaves re-pointed-but-uninserted metrics; next refresh self-heals. | Wrap both in one `with conn:`; test asserts rollback keeps old rows when the INSERT fails. |
| S10 | `helpers/graph/pattern_gate.py:186` | Terminal `_flush` without clear emits duplicate/prefix groups on nested subpatterns (`((ab))c → ({'ab'},{'ab'},{'abc'})`) — sound, burns `MAX_GROUPS` slots. | Skip in `_flush` when `groups and groups[-1] == {lit}` (a bare `run.clear()` would forfeit the intended `(ab)+c → 'abc'` fusion); pin both behaviors. |
| S11 | `helpers/core/vec_search.py` mirror (post-reorg path; was `helpers/graph/`) | Double probe fetch, whole-sidecar copy per delta, benign TOCTOU, `fp + "#"` prefix deletes. | **DEFERRED — NOT WORTH IT (operator no-go 2026-12-02).** All four are Low, best-effort by design, no data-truth risk (`outputs/reviews/review_report_4b6f5091..42499492_delegation.md:22-23`); Cluster D census found no live retire candidate in this lane. Only real residue is the stale HNSW docstring at `helpers/core/vec_search.py:11`, which is a doc fix, not a slice. |

## 5. Sequencing and gates

S1 first (live-store contract; the operator ruling on (a)-vs-(b) is the
only open decision). S2+S5 share `layout.py` and land together.
S3/S4 are independent one-liners + teeth. S6–S10 are mechanical and ride
any patch. Targeted tests only per-fix (never `make pytest`); full gates
quartet ONCE over the batch on the operator's explicit go per
`doc/procedures/gates.md`.

## 6. Non-goals

- **YAGNI census — deferred to its own discussion (operator, 2026-12-02).**
  The zoom-out lens's cleanup inventory (swap-scaffolding residue, zero-caller
  Rust/Mojo exports, unwired answerability stack, tracked-JSON bloat) lives in
  `outputs/reviews/review_goldfish_range_4b6f509_4249949_zoomout.md` and is
  NOT carried as slices here.
- No live-data repair: live `graph_edges` is currently clean (0 duplicate
  groups / 86,964 edges) — re-verify at fix time, repair only if the count
  moved.
- Scan-leg tooling gaps (`# nosemgrep` anchor mechanics, `NOQA_MAP` holes) are
  recorded in the verdict's tooling notes, not slices here.

## 7. YAGNI census — discussion points (deferred; operator ask 2026-12-02)

Recorded as DISCUSSION INPUT only — no slices, no gates, not in scope for this
proposal's fix arc. Source: the zoom-out goldfish lens
(`outputs/reviews/review_goldfish_range_4b6f509_4249949_zoomout.md`,
host-salvaged). State below re-verified against HEAD `632e128b4` (the
2026-12-02 stack reorg RELOCATED several of these modules — helpers/graph →
helpers/misc + helpers/core; Mojo sources consolidated under `Mojo/src/` —
so every caller count needs a re-run before acting on any row):

- **Swap scaffolding** (post-cutover residue): `swap_convert.py`,
  `swap_fk_gate.py`, `swap_prep_census.py`, `build_route_p4` — re-verified
  0-live-caller / unconditional-`return 0` / canonical-direct path on
  2026-12-02. `swap_rewrite_flows.py` (helpers/misc/) is LIVE (rename_entity,
  name_dedup, derive_co_mentions, sync_tags) and must NOT be swept.
  **Cluster A retirement EXECUTED 2026-12-02** (operator: "clean/retire
  everything cited in A"): `helpers/misc/swap_prep_census.py` deleted +
  advisory `swap-prep-census` step removed from `tests/run_gate_report.py`;
  `helpers/maintenance/build_route_p4.py` deleted + allowlist/comment refs
  dropped; `helpers/misc/swap_convert.py` deleted + its 3 test files
  (`tests/test_swap_convert.py`, `tests/test_fuzz_swap_convert.py`,
  `tests/test_integration_swap_chain.py`) removed + `S608` allowlist entries
  dropped (`helpers/validators/static_checks.py`, `tests/test_static_checks.py`,
  `pyproject.toml`); `swap_fk_gate.py` pre-cutover convert/cache branch pruned
  (`_fresh`/`_sqlite_tables`/`_rebuild`, `$SWAP_CONVERTED_DUCKDB`, scratch cache;
  `_select_store` = explicit or canonical-direct `memory/research.duckdb`;
  dead `S608` ignore dropped). `swap_rewrite_flows.py` untouched.
  NOT deleted: `memory/embed_store.db` 528M legacy anchor, FK-orphan
  ×3 / `db_meta.generation` ×2 duplication (needs separate ruling; operator
  said no data-file deletion without confirmation).
- **Rust zero-callers**: cosine_knn `knn_batch` + `cosine_similarity_simd_py`
  (a permanent perf-gate leg defends a ~0.4 ms bar for one caller);
  graph_kernels `core_bfs_sources_batch` (docstring cites the retired
  l1_closeness.py) + `personalized_pagerank_vec`.
- **Mojo sprawl**: 45 non-test src .mojo + 31 built binaries; window_shingles
  stack acknowledged built "to invent a consumer"; a2_topk_batch parked
  (sparse numpy ~8× faster at n=4000); bfs_bipartite_all_batch = a fourth
  BFS lane; integrity_check.mojo exists to serve the qa parity gate.
- **Unwired-but-shipped graph modules**: ppr_edge_attribution.py (read-only
  Q3 harness), hyper_core_periphery.py (docstring-admitted probe).
- **Answerability stack** (now `helpers/misc/answerability_{probe,router}.py`
  + `helpers/core/nl_term_catalog.py` + sql_attributes): ~3.6k LOC, 0 callers
  in the product surfaces at census time — re-check post-reorg.
- **Tracked-JSON bloat**: `findata/Misc/country_worklist.json` (~134k lines /
  2.9M), `nic_worklist.json` (~9.7k), scratch `_name_merge_plan_*` jsonl
  family; group_discovery_reference.json relocated in the reorg (re-verify).
- **Zero-caller maintenance scripts**: mnc_arm_probe, jv_dyad_census,
  backfill_sidecar_temporal, home_orphaned_companies, bhavcopy_repin,
  hyperedge_cooccurrence_lens, psu_dyad_pass, mnc_dyad_pass
  (edition_pair_check not found post-reorg — relocate-or-drop decision).
- **fuzzy_duckdb** (helpers/core/): DOCUMENTED MEASURED-NOT-ADOPTED parity
  instrument — keep until the ~250k-entity revisit trigger.

### Cluster D census — 2026-12-02 (operator-chosen first YAGNI lane)

Read-only census of the **never-started** zoom-out Cluster D: search/FTS/vec
duplication, validators/gates, and static_checks bloat. No deletions, no gates,
no make targets that write, no stgit/git lifecycle ops. Method: query CLIs +
`ripwire --callers` + `rg`; caller counts are **floors** (imports/duck-typed
calls undercount — one confirmed miss: `rebuild_note_search.stored_embed_dims`
is imported by `app.py:930,957` despite `in=0` in the orient lens). All lines
below are re-verified on the 2026-12-02 tree, not inherited from the dead fish.

**Gate surface (verified).** `tests/run_gate_report.py`: qa 18 steps
(`:209-343`), advisory 27 (`:377-526`), integration 1 (`:343-375`);
`maint`/`perf`/`integrity`/`verify` are deliberately NOT in `GATES`
(`doc/procedures/gates.md:116-136`). Parked by doctrine — do **not** chase:
`convo-fresh-check` (`:497`, `gates.md:330-335`, red 10/10 recent advisory runs),
perf timing (`gates.md:61-72,323-327`), `gate-timing-watch`
(`:453`; run 5016 fired on `maint/stamp-centrality 6.0s→12.0s (2.00x)` with the
report's own loaded-box confound). The standing integration leg was retired
2026-11-09 (qa 3520 vs integration 3529 set difference EMPTY, ~141 s for zero
coverage); keep the named manual entry only. `script-search-check` (`:455`) and
`doc-search-check` (`:459`) are expected-noise freshness legs
(`gates.md:28-32`), not dead weight. Report-only always-0 legs (`perf-smoke`
`:475`, `write-census` `:481`) are legitimate advisory; watch legs
(`:440,:452,:453`) are advisory-only by design.

**Retire-candidates (validators/gates).** `swap-prep-census`
(`helpers/misc/swap_prep_census.py` returns 0 unconditionally; was wired at
`tests/run_gate_report.py:487`) pinned pre-swap `38/24/22`, printed
post-cutover `34/17/7` + four `rg` scans. `swap_fk_gate.py` kept the
unreachable convert/CTAS cache branch. `build_route_p4.py` printed "already
deleted (P4 executed 2026-11-21)" + 0 code callers. `swap_convert.py` is
Cluster A. **`swap_rewrite_flows.py` is live — keep.**
**EXECUTED 2026-12-02** per Cluster A authorization: `swap-prep-census`
step + script removed; `swap_fk_gate.py` pruned to canonical-direct;
`build_route_p4.py` + `swap_convert.py` removed.

**Duplicates needing a ruling, not deletion.** **EXECUTED 2026-12-02** (operator go): the three were not copies but three mechanisms with different coverage — hand-written per-check SQL (this checker), the 22-edge manifest scanner (`swap_fk_integrity.scan_orphans`), and the 7-edge declared-constraint scan (`db_engine.foreign_key_check`; name-keyed edges are not declared FKs). Fix: `dangling_predicate` / `edge_by_column` in `swap_fk_integrity.py` are now the one definition of "dangling"; the six orphan checks here read their edges from the manifest (an unregistered table.column raises `KeyError`), and the `DESCRIBE`/`PRAGMA` hand-roll is `db_engine.column_names()`. Live after: 0 orphans on all six. `db_meta.generation`: the static copy was DELETED — it was a silent no-op (it short-circuited on `memory/research.db`, retired at the DuckDB swap; the earlier "NOT a no-op" correction below read the short-circuit's `[]` as a pass); `check_db_meta` here is the surviving superset. Same guard bug repaired on `check_orphan_markdown_files` (`_live_store_exists`). The two test-only helpers `check_stray_artifacts` and `check_yaml_frontmatter` are DELETED with their tests. Original record: FK-orphan invariant ×3:
`helpers/misc/database_integrity_check.py:467,837,857,875,893,906,951,1012,1042`
(hand-rolled, blocking qa) vs `helpers/maintenance/db_maint.py:1107` and
`helpers/misc/swap_fk_gate.py:158,165` (both `swap_fk_integrity.scan_orphans`);
plus `database_integrity_check.py:972-975` hand-rolls `DESCRIBE`/`PRAGMA` where
`db_engine.column_names()` exists. `db_meta.generation` / `user_version` ×2:
`helpers/validators/static_checks.py:1552-1585` and
`helpers/misc/database_integrity_check.py:2376-2400` — both live, deduplicate
the call, never the assertion. Frontmatter/YAML ×3 is an intentional
consolidation (`static_checks.py:860-868`), KEEP.

**static_checks (3,149 L; `CHECKS` at `:3004-3060`).** Genuine bloat is only
two unregistered, test-only helpers: `check_stray_artifacts` (`:418`, docstring
"kept for backward compatibility" at `:421-423`, logic inlined at `:496`) and
`check_yaml_frontmatter` (`:547`, superseded by `:860`/`:892`). Everything else
is doctrine, a parity instrument, or an advisory drift guard: dead-C901 noqas
(`:1885`, mirror over a suppression-stripped copy; `tests/test_parity_harness.py:158,178`),
noqa-in-SQL (`:2214`), SQLite residue ban (`:2532`, permanent because the
sqlite fallback lacks `least`/`greatest`), DuckDB cap (`:1387`), embedding
decode chokepoint (`:1504`), negated sort keys (`:1994`), SQL dialect traps
(`:2701`), coverage ledger (`:2802`, default ledger
`doc/security/coverage-ledger.json`), route skeleton (`:2831`, test gap).
Host correction: `check_db_meta_generation` is NOT a no-op — live probe
`.venv/bin/python3 -c "from helpers.validators.static_checks import check_db_meta_generation; print(check_db_meta_generation())"`
→ `[]` on `research.duckdb` (sqlite_master compatibility view + engine-aware
`get_user_version`, `:1564-1578`). Zero `HNSW`/`sqlite-vec`/`window_shingles`
tokens in the file; semgrep's 171→0 adjudicated false positives
(`review_verdict_4b6f5091..42499492.md:31-35`) live in `review_scan.py`, not
here. Targeted recheck `ruff check --select S,UP,C901 .` found 6 current
advisory errors: `helpers/maintenance/ensure_graph_edges_unique.py:184` S608,
`helpers/maintenance/name_token_candidates.py:566` S608,
`helpers/validators/static_checks.py:2617` C901 `_sql_dialect_trap_findings`
(16>10), and S105 at `tests/test_name_token_candidates.py:159,160,161`. The
prior arc's `hyper_communities.py` C901 noqa no longer fires. NOT fixed here.

**search/FTS/vec.** All live choke points KEEP: `helpers/core/vec_search.py`
`_reader:265`, `_write_mirror:416`, `vec_available:561` (7 callers),
`knn_similarities:635` (15), `sync_vec_table:696` (16); `helpers/core/vss_index.py:313,371,421`;
`helpers/core/embed_cache.py:549` (21); `helpers/core/gemma_embedder.py:*`;
`helpers/graph/embeddings.py:283,323,453`. Per-lane FTS top-k ladders
(`rebuild_{doc,script,memory,git}_search.py`, `helpers/misc/note_query.py:172`)
and per-lane query-vector resolvers are schema-specific duplicates **by
design** (11–22 prod callers each); `helpers/maintenance/db_maint.py:144`
`SIDECAR_DUCKDB` is the single declared estate owner. Needs-ruling:
`vec_search.stored_dims:335` (4 callers, all tests; app uses
`rebuild_note_search.stored_embed_dims`), duplicate vector-literal builder
`vec_search.py:390` vs `helpers/graph/query.py:4862`, `stored_embed_dims` ×5
across rebuild lanes, and inline RRF `app.py:1113` (`k=60`) vs
`helpers/core/rank_fusion.py:70 rrf_two_leg`. `helpers/misc/convo_query.py:330
warm_matrix` has 0 callers (rg: def + comments at `:597,:746`) — retire-candidate.
Stale docstring `vec_search.py:11` still claims a persistent HNSW index while
`_create_schema:399-411` is index-free by measurement (2026-11-22); the live
graph HNSW at `helpers/graph/query.py:2532` (2 callers) is a different thing and
must NOT be swept. Parity instruments KEEP: Mojo `row_cosine`
(`Mojo/src/common/cosine.mojo:21`), Rust `cosine_knn` backends
(`Rust/cosine_knn/src/lib.rs:37,106,173,395,429`), `helpers/bench/fts_duckdb_parity.py:233`,
`helpers/misc/embed_eval.py:211,235`.

**Census verdict:** no code touched. Cluster D's actual candidate stack is
small — `warm_matrix`, two static_checks test-only helpers, the post-cutover
swap scaffolding, and two duplicate-check rulings. Everything else is
load-bearing, intentional duplication, or a parked/advisory instrument. Next
step is an operator ruling on which candidates to retire or wire; full gates
remain on explicit go only.

## Appendix — probe log (2026-12-02, this box)

| Probe | Command shape | Result |
|---|---|---|
| E3 crash | `$TMPDIR/verify_s1_s2.py` (live-DDL clone + `apply_candidates`) | `BinderException: The specified columns as conflict target are not referenced by a UNIQUE/PRIMARY KEY CONSTRAINT or INDEX` |
| E3 dup | same clone + `_insert_edge_batch_duckdb` ×2 | `(1,0,0) (1,0,0)`, 2 rows for one edge |
| E3 live | `duckdb_constraints`/`duckdb_indexes` + dup-group count on `memory/research.duckdb` | PK(id) only, 3 non-unique indexes, 0 dup groups / 86,964 edges, `variant_typeof(properties)='VARCHAR'` ×86,964 |
| E1 cache | `/mnt/data/tmp/probe_layout_cache.py` | auto lane, 2nd call `recomputed=True` (~9.12 s) |
| #1 self-cell | `/mnt/data/tmp/probe_layout_selfcell.py` | max\|diff\| 8 @n=300, 61 @n=1024, worst idx ≥256 |
| F1 ghost | `/mnt/data/tmp/probe_table_info.py` | columns doubled under ATTACH; `table_exists` true after DROP |
| E2 dead check | `/mnt/data/tmp/probe_dangling_agent_ids.py` | real method `orphaned: 0` on ghost; qualified SQL 1 both engines |
