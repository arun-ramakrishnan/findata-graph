---
title: "Expanded-edge follow-on — mint coalition/event families, canonicalise group roles, widen the communities default"
status: executed
filed: "2026-12-06"
executed: "2026-12-06"
completed_md: "610"
area: "graph"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). On
     archival, flip status/executed/completed_md in the same change. -->
# Expanded-edge follow-on — mint coalition/event families, canonicalise group roles, widen the communities default

**Date:** 2026-12-06 · **Status:** EXECUTED ·
**Area:** `helpers/graph/`, `helpers/maintenance/`, `doc/design/`,
`doc/improvements/`

**Follows:** `doc/improvements/archive/graph/expanded_edge_insight_trials.md`
(filed 2026-12-06; trials outcome reports in
`bench_data/expanded_edge_trials/`). Trial slices T2, T3, T4 and T5 came back
GO; T1 was NO-GO and T6 was a recorded limitation (since resolved — see §2).

## 1. Motivation

The six-slice trial arc measured what the recent company-edge expansion
actually unlocks. Four slices earned a follow-on:

- **T2** — 6,876 candidate promoter-coalition sets from the S7 typed-role dyads
  (`promoted_by`, `controlled_by_kmp`, `associate_of`, `same_group`) plus
  `fold_registry`; only 59/6,876 (0.86%) reproduce an existing `group` set at
  Jaccard ≥0.9 (mean 0.157) → **genuinely new structure**, not a `group`
  re-skin.
- **T3** — 144 clean k≥3 event/JV candidate sets formed by grouping
  `jv_with`/`acquired`/`demerger` dyads on shared `source_ref`, against only 8
  k≥3 rows in `event_participants` today → **n-ary mass now exists**.
- **T4** — `group` free-text roles: 640 distinct values over 14,965 rows,
  folding to 346 by typo/identity rules; 10 of 15 families carry no roles at
  all → **a stable canonical vocabulary is derivable**.
- **T5** — full-universe hy-MMSBM communities, recorded as infeasible at 601 s
  timeout (`graph_reality_s9_closeout.md:59`), now finish in **1.3–1.6 s** even
  at `K=16, n_iter=10` → **the recorded infeasibility is falsified**.

T6's re-stamp probe returned `None` because the quack server held a hard DuckDB
lock; with `make quack-stop` the probe reads positively
(`stamps_missing=False`, 0.12 s / 0.03 s), and quack was restarted healthy.
No change is needed in `maint.py` S10.

This arc **applies** the four GO results. All four slices are independently
landable; order matters only in that S3's store writes should follow S1/S2's
family registration.

## 2. Evidence (measured 2026-12-06, this box; reports in `bench_data/expanded_edge_trials/`)

| Slice / configuration | Result | Verdict |
|---|---|---|
| T2 — coalition sets vs `group` | 6,876 sets, 0.86% at J≥0.9, mean 0.157; sizes 2–229 (mean 7.56) | GO — new structure |
| T3 — k≥3 source_ref sets | 274 candidate sets, 144 clean k≥3 (after excluding 2 corpus-wide newsletter refs), max 92; `event_participants` k≥3 = 8 | GO — writer warranted |
| T4 — group role map | 640 → 346 distinct values; `fellow subsid*` fold to 8,600 rows; 10/15 families zero roles | GO — stable map, apply proposal-only |
| T5 — communities K=4/8/16 | 1.28–1.57 s (two runs), 3,487 kept hyperedges / 20,301 nodes, rc=0, blocks = K | GO — infeasibility falsified |
| T5 — prior record | 601 s timeout at L1, full-scale killed (`graph_reality_s9_closeout.md:59`) | contradicted by T5 |
| T6 — re-stamp probe (quack live) | `None`, 0.006–0.08 s — hard DuckDB lock | limitation, not a verdict |
| T6 — probe after `make quack-stop` | `False` (stamps present), 0.12 s / 0.03 s | resolved; no `maint.py` change |

Row-load at T5/T6 runs: 1.39–1.93 (4 cores). Timing slices ran ≥2×. No store
writes occurred in the trial arc (`git status` clean except the filed
proposal); these are the measurements the four apply-slices below rest on.

## 3. Design

The house rule "wire when a named consumer asks" and the adoption doctrine
("adoption is a consumer problem, not a storage problem",
`polyadic_adoption_assessment.md:17-19`) are satisfied: each slice below names
its consumer (coalition/control questions, JV participant questions, role
facet reads, community block assignment). The registration, roster, gate and
schema-doc patterns follow the `merger_demerger_hyperedges` precedent
(`doc/improvements/archive/graph/merger_demerger_hyperedges.md:73-116`,
29-file commit `bbd727b04f`).

**S1 — `promoter_coalition` family + writer (T2).**
Register a 16th family in `helpers/graph/hyperedge_types.py:69-87`
`HYPEREDGE_TYPES` and the `<!-- roster: hyperedge_types -->` block at
`doc/design/ontology.md:181-199` **in the same change** (two-way roster check:
`static_checks.py::check_ontology_doc_rosters`, `:2695-2723`). Add a derive
module `helpers/graph/derive_coalition_hyperedges.py` following
`derive_merger_hyperedges.py:1-51,300-381`: own family outright, `--apply`
replaces (owner-convergent), dry-run default, never mints entities,
`source_ref = derive:coalition_hyperedges`, registered agent. Build sets from
the T2 recipe: S7 typed-role dyad endpoints + `same_group` + `fold_registry`
(`helpers/core/entity_identity.py:267`), `label = coalition:<stable-hash>`,
distinct prefix to avoid colliding with `group:vigil:rpt:*` and curated
`family:`/`mnc:` labels (`derive_hyperedges.py:1443-1500`). Store
`source_ref`, `valid_from` (DATE, precision per `hyper_dating.py:17-36`;
undated stays NULL) and `properties.n_members`. Add tests mirroring
`tests/test_star_family_registry.py`, `tests/test_merger_hyperedges.py` and
`tests/test_integration_hyper_family_chain.py:113-153` (dry-run writes
nothing, apply, 0/0 idempotency), update `doc/design/db_schema.md:445-471`
census + family-universe. **Eval gate mandatory** (query-visible set
membership): add new pins over the frozen question set, run
`ontology_eval_gate.py --parent pre.db --candidate post.db` between dry-run
and apply, declare first-apply pins with `--expect-improve`
(`name_token_family_seed_lane.md:131-138` precedent), then rebaseline.

**S2 — `event_deal` k≥3 family + writer (T3).**
Register a 17th family alongside S1 (same roster/gate pattern). New derive
module groups `jv_with`/`acquired`/`demerger` dyads by `(edge_type,
source_ref)` into participant sets, folds aliases, drops k<3, and excludes the
two corpus-wide refs found in the trial (`derive:relations:The_Chatter`,
`derive:relations:Points_And_Figures`) — shared-document artifacts, not deals.
Distinct labels and prefix, separate from `derive_hyperedges.py`'s event
family (which is deliberately one hyperedge per event row, **not**
source_ref-grouped — `:1676-1680`; this proposal does not touch that lane).
Same writer/gate/schema/test pattern as S1; eval gate with declared improvements.

**S3 — canonical `group` role vocabulary (T4).**
Land `helpers/maintenance/hyper_role_census.py` as the read-only review
artifact (deferred by `polyadic_adoption_and_identity.md:108`), then apply a
`GROUP_ROLE_MAP` constant (convention: `EVENT_ROLE_BY_TYPE`,
`MERGER_ROLE_BY_TYPE`) folding the 640 values to 346. Apply via
`apply_hyperedges` convergence (`derive_hyperedges.py:2300,2305`) or a
dedicated role-only Upsert; keep the raw value in `properties` and normalise
only the `role` column (`polyadic_adoption_and_identity.md:136`). **Known gap:**
the eval gate's `_SHAPES` (`ontology_eval_gate.py:344-357`) has no role-reading
shape — `hyperedge_members` answers names, not `hi.role` — so a pure role fold
would report UNCHANGED. S3 therefore **first adds a role-reading SHAPE to the
gate runner + tests** (`ontology-gate.md:83-89`, refusal test
`tests/test_ontology_eval_gate.py:319-333`), then adds pins over the new shape
and runs the gate. No map is applied until the gate accepts. Integrity check
`check_hyperedge_types` (`:826-867`) may need a role-roster extension for the
new canonical values; keep it consistent with `MERGER_ROLE_BY_TYPE`.

**S4 — widen `hyper_communities` default to `FULL_SOURCES` (T5).**
Change `helpers/graph/hyper_communities.py:68`
`DEFAULT_SOURCES = FULL_SOURCES` and rewrite the now-false infeasibility
comments at `:69-73` and module doc `:26-31`; the `--sources` default/help at
`:279-282` follows automatically. Update the hand-kept copy
`helpers/bench/hyper_community_probe.py:184` `LIVE_DEFAULT_SOURCES`. Validators
`hyper_freshness.py:67` and `graph_scale_watch.py:102` already derive from
`FULL_SOURCES`, and tests `tests/test_hyper_freshness.py:181-188` /
`tests/test_graph_scale_watch.py:541-547` widen automatically. Keep `country`
out of default scope (`graph_design.md:597` D21 standing rule). Supersede the
infeasibility records: `graph_reality_s9_closeout.md:59-67,:80`,
`graph_design.md:597` D21, and this arc's source proposal T5 section. This is a
lane default, not a stored-result change: no eval gate bullet (the stored
community population is only rewritten when the `--apply` path runs on the
operator's go, which is a separate decision).

**Alternatives considered.** (a) Fold coalition/event sets into the existing
`group`/`event` families — lost: T2 measured only 0.86% overlap (they are not
groups) and `derive_hyperedges.py:1676-1680` deliberately keeps events
per-row; a new family preserves provenance. (b) Apply the role map by exact
string equality only — lost: misses the typo variants T4 exposed. (c) Keep the
bounded 4-family community default on the recorded 601 s — lost: T5 falsified
it twice with maintenance-class wall times.

## 4. Acceptance criteria & shakedown

1. Each slice exits 0 with its report/artifact under
   `bench_data/expanded_edge_trials/`; `static_checks.py --dirty`,
   `database_integrity_check` and `make qa` stay green (full gates once per arc
   on the operator's go, per `doc/procedures/gates.md`).
2. `git status` and `snapshot-check` before/after each `--apply` show only the
   intended family population change; no dyad, entity or unrelated family
   drift. Dry-run writes nothing (idempotency 0/0 on re-apply).
3. New-family registry appears in `HYPEREDGE_TYPES`, the ontology roster block,
   `db_schema.md` census, and is accepted by `check_hyperedge_types` and
   `static_checks.py::check_ontology_doc_rosters` in both directions.
4. **Eval-gate bullets (mandatory for S1, S2, S3 — query-visible set
   membership and roles):** run
   `helpers/misc/ontology_eval_gate.py --parent <pre>.db --candidate <post>.db`
   over `helpers/misc/ontology_questions.json` (v22, 239 questions) between
   dry-run and canonical apply — zero regressions, no undeclared changes,
   declared improvements materialize (`ontology_governance S2`). S3 first adds
   a role-reading SHAPE to the gate runner + tests; a pure role fold that
   reports UNCHANGED is not an ACCEPT.
5. S4 timing runs twice with load recorded (never one run); the `--sources`
   default reports the 14-family FULL_SOURCES set and `country` stays out of
   scope. No eval gate needed for the default flip (no stored result moves).

| Projected outcome | Today | After |
|---|---|---|
| Coalition sets | 0 stored; dyads only | 16th family, ~6.8k candidate sets |
| k≥3 deal sets | 8 in `event_participants` | 17th family, ~144 clean k≥3 sets |
| `group` roles | 640 distinct values | 346 canonical, raw preserved in properties |
| Communities default | 4 taxonomy families (recorded 601 s) | FULL_SOURCES (measured 1.3–1.6 s) |

## 5. Risks

- **New families widen validator lane scopes** — `test_hyper_freshness.py:188`
  and `test_graph_scale_watch.py:547` pin scopes to the union of lane
  defaults. No change to `FULL_SOURCES` is planned (S1/S2 families stay out of
  default scope until a consumer asks); the two tests must still pass. Add the
  families to scope only in a conscious follow-on.
- **Role fold is query-visible and the gate has no role shape** — mitigated by
  S3 adding the SHAPE first; do not apply the map on an UNCHANGED gate.
- **source_ref grouping creates giant artifact sets** — T3 excluded the two
  corpus-wide refs; the writer must apply the same exclusion and a k≥3 floor.
- **D21 country exclusion** — S4 keeps `country` out of FULL_SOURCES; the
  giant-star EM-collapse failure mode remains guarded.

## 6. Non-goals

- No PPR projection changes (T1 was NO-GO; new role types stay out of the
  8-type projection).
- No `maint.py` S10 change (T6 resolved as a lock artifact; probe already
  reads positively when the cache is unheld).
- No schema-version bump (family registry is a code registry, not a DDL
  change — `hyperedge_types.py:4-7`).
- No change to `derive_hyperedges.py`'s per-event-row family or to
  `country` out of default scope.
- No full gates, commit, patch or archive operations by the agent — operator
  owns those per `doc/procedures/gates.md` and the patch-lifecycle rule.

## Appendix — raw measurement log

| Run | Command / artifact | Result | Notes |
|---|---|---|---|
| T2 | `bench_data/expanded_edge_trials/t2_coalition_sets.json` | 6,876 sets; 59 at J≥0.9; mean 0.157 | wall 8.59 s; 198 folds |
| T3 | `bench_data/expanded_edge_trials/t3_event_sets.json` | 274 sets; 144 clean k≥3; max 92 | wall 0.17 s; excluded 2 newsletter refs |
| T4 | `bench_data/expanded_edge_trials/t4_role_census.json` | 640 → 346 values; 14,965 rows | wall 0.15 s; 10/15 families zero roles |
| T5 run 1 | `.smoke_tmp/t5_trial.py` (now `${TMPDIR}/expanded_edge_trials/`) | K=4 1.61 s, K=8 1.44 s, K=16 1.48 s | load ~1.4; all rc0 |
| T5 run 2 | same | K=4 1.28 s, K=8 1.37 s, K=16 1.48 s, K=8/10 1.37 s, K=16/10 1.57 s | total 7.76 s; load ~1.9 |
| T6 | `bench_data/expanded_edge_trials/t6_restamp_lane_budget.json` | quack-live `None`; quack-stopped `False` (0.12/0.03 s) | quack restarted healthy |
