---
title: "ownership: SCC cycle truth in ultimate_parent, batched relation walks, honest cycle probes"
status: "executed"
filed: "2026-11-30"
executed: "2026-11-30"
completed_md: "585"
area: "helpers/graph/derive_relational_insights.py, helpers/graph/context_pack.py, helpers/research/company_query.py, helpers/misc/database_integrity_check.py, helpers/misc/parity_harness.py"
---

# ownership: SCC cycle truth in ultimate_parent, batched relation walks, honest cycle probes

Origin: "see if SCC and batched oracle can be applied to other components
in our repo" (2026-11-30), after the graph_traversal arc proved the SCC
pin pattern. Five slices; every number below was measured on the live
store the same day, read-only, load1 1.2–3.0.

## Evidence

- **E1 — the ultimate_parent cycle guard mislabels and under-reports.**
  `derive_ultimate_parent` (helpers/graph/derive_relational_insights.py:135
  `_closure`) walks ONE deterministic min-claimant chain and flags
  `cycle-guard` on revisit. SCC (`scipy connected_components`,
  connection="strong") over the same parent map (ownership_parents():
  0.857 s load, 8,436 nodes / 15,783 edges = subsidiary_of 15,727 +
  acquired 56) finds 131 components with ≥ 2 members, **1,101 companies
  truly on cycles** (largest 140). Against SCC truth, the walk's 1,537
  `cycle-guard` rows are: 729 on a cycle, **808 merely upstream of one**
  (same label, conflated), and **372 on-cycle companies are NOT flagged**
  — the min-claimant pick exits the loop through an extra parent and
  reports a confident wrong apex (sample: 'AIA GHANA - GHANA', 'Aditya
  Birla ARC', 'Aditya Birla Money', 'Aditya Birla Sun Life Insurance
  Company'). 2,526 multi-parent nodes are where the pick decides.
- **E2 — the context pack silently states unreliable apexes.**
  helpers/graph/context_pack.py:340-359 `_deep_control` reads `root_kind`
  into `_kind` and never uses it: all 1,537 cycle-guard rows render as
  "- ultimate parent: {path[-1]} (depth d; chain: …)" in LLM context
  packs, and the 372 unflagged get a wrong apex with no marker at all.
  Consumer 2: helpers/research/company_query.py:1149-1178
  `_ownership_roster` (flags `root_kind == 'cycle-guard'`; prints
  "cycle-guard: ownership paths unreliable here" :1677-1678).
  Tests pinning the string: tests/test_derive_relational_insights.py:152
  and :184-189 (CycX/CycY mutual → both "cycle-guard");
  tests/test_company_query.py:171 fixture row and :531-535.
- **E3 — SCC cost is negligible.** scipy SCC over the live edge list:
  0.2–0.5 ms per label (subsidiary_of 17,359 rows → 145 comps ≥ 2 /
  1,160 on-cycle; same_group 24,733 → 9 / 171; supplier_to 18,293 → 326
  / 4,490; invested_in, competes_with, jv_with → 0 cyclic). Edge fetch
  for all 87k graph_edges rows: 0.118 s. SCC meaning is
  relation-specific: ownership loops are real structure/data-quality
  (e.g. 'Apollo Tyres' ↔ 'Apollo Tyres Cooperatief U.A'; the 146-member
  blob mixes jurisdiction variants 'Applied Value Technologies Inc / B V
  / Pte'); supplier two-way trade is normal (326 comps, largest 1,186 —
  NOT a "cycle" feature); same_group loops are an edge-direction
  artifact (only 9 pairs stored both ways).
- **E4 — `_relation_walk` is a per-node N+1 over the quack wire.**
  helpers/research/company_query.py:1238-1261 walks the frontier one
  node at a time; `_relation_edges` (:1264-1327) issues one query per
  frontier node (~7–8 ms round trip). Measured: Wipro subsidiaries d=2 →
  **146 queries, 1.113 s** (1,364 edges); Motherson Technology Services
  parents d=2 → 135 q, 0.951 s; Motherson Air Travel Agencies parents
  d=2 → 102 q, 0.737 s; subsidiaries d=3 → 71 q, 0.531 s.
  `group_report` (:1330-1363) runs a walk per requested relation, so one
  `group` report costs hundreds of round trips.
- **E5 — the belongs_to integrity probe is blind past depth 10.**
  helpers/misc/database_integrity_check.py:1233-1243 counts cycles with
  a recursive walk bounded `w.depth < 10`. Running the query verbatim on
  synthetic rings: ring of 3 → 9, ring of 10 → 10, **ring of 11 → 0,
  ring of 12 → 0, ring of 40 → 0** (count inflation from multiple laps
  is harmless — the value feeds an error total — but any loop ≥ 11 hops
  passes clean). The live taxonomy is 3 fixed levels / 185 belongs_to
  edges, so nothing live can form such a loop today: hardening, not a
  live bug.
- **E6 — parity-harness batching measured end-to-end, this time.**
  Unlike the BFS-oracle batching (parked after measuring a wash), this
  batch shares interpreter startup + imports — pure overhead, nothing
  short-circuited. Prototype on the production path (`compare`'s exact
  loop, 42 × `_run_side` spawns = 7 fixtures × 2 sides × seeds (0,1,7)):
  **9.00 s → 3.79 s (2.37×), all 42 renders byte-identical across
  modes**, quiet box load 1.17. Renders shrink from 42 spawns to 6 (one
  per (side, seed); PYTHONHASHSEED is read at interpreter startup, so
  batching within (side, seed) preserves the hash-order pinning exactly).
  qa context: the canary test measured 9.29 s standalone / 17.10 s
  contended (run 4871); the saving is ~5.2 s of serial worker time.

## Slices

- **S1 — SCC truth in `derive_ultimate_parent`.** One SCC pass over the
  in-memory parent dict after `ownership_parents()`; store the loop
  component (size + members) and split the root kind: `cycle-member`
  (company is in an SCC ≥ 2) vs `cycle-guard` (chain flows into a loop,
  upstream only). Fixes E1's 372 misses and the 808 conflation. DDL
  :89 `root_kind TEXT NOT NULL` gains values; context_pack `_deep_control`
  honours the kind (warn line instead of a bare apex) — E2. Update the
  pinning tests (E2 list); the CycX/CycY case stays `cycle-member`.
- **S2 — ownership circular-structure line in `company_query group`.**
  `_ownership_roster` / render print one summary line for members of an
  ownership loop ("circular ownership: N members in the same loop") read
  from S1's materialisation — no SCC recomputation in the query surface.
  Ownership only (E3: supplier/same_group loops are noise/artifact).
- **S3 — frontier-batched `_relation_walk`.** One query per (relation,
  depth level) with the frontier as an IN-list (≈ depth queries per walk
  instead of per node): Wipro d=2 → ~3 queries instead of 146. Keep
  edge order deterministic (order by name/source_ref) and preserve the
  cap + `cycle` marker semantics (E4).
- **S4 — honest belongs_to cycle probe.** Path-tracked walk (stop on
  revisit, no depth bound) or bounded-by-node-count; plus one seeded
  12-node-ring test asserting cycles > 0 (E5).
- **S5 — parity-harness batch worker.** Add a batch worker mode to
  helpers/misc/parity_harness.py; `compare()` issues one spawn per
  (side, seed) rendering the fixture roster in-process; keep `_run_side`
  for single renders. Numbers in E6; acceptance = byte-identical renders
  vs the current path (the prototype already demonstrates this) + the
  existing canary tests unchanged.

## Out of scope

- supplier_to / same_group circular sections (E3: no signal);
- product shortest-path batching (single-pair by design);
- BFS CTE oracle batching (measured wash, parked in
  graph_traversal_test_lanes.md).

## Validation plan

Targeted tests only per slice (house rule); full battery on the user's
go at arc end. S1: derive_relational_insights + context_pack + a seeded
SCC fixture asserting the 372 class (on-cycle but min-claimant exits).
S3: company_query walk tests + wire round-trip count. S4: seeded ring
fixture. S5: prototype A/B re-run as a test.

## Execution record (2026-11-30, S1–S5 executed)

**S1 — SCC truth in `derive_ultimate_parent`.** `_cycle_loops(parents)`
(helpers/graph/derive_relational_insights.py) computes strongly connected
components (scipy, directed) over the child→parent map; `derive_ultimate_parent`
classifies a row `cycle-member` when its SCC has ≥ 2 members, materialising
the sorted loop into the new `loop_members TEXT` column (appended LAST in
the DDL; `ensure_tables` widens an existing table via
`ALTER TABLE … ADD COLUMN loop_members TEXT`). The deterministic
`_closure` walk keeps its `cycle-guard` label for basins (rows that flow
INTO a loop but sit outside it) — with S1's split the two classes stop
being conflated: live census over the parent map (8,436 nodes / 15,783
edges, `ownership_parents()` 0.857 s) yields **chain-root 6,527 /
cycle-member 1,101 (131 comps, largest 140) / cycle-guard 808** — the 372
on-cycle companies the walk used to miss now carry the member label, and
the 808 basins keep cycle-guard without a loop roster.
`context_pack._deep_control` now renders members as
`- ownership loop: N companies mutually reachable (e.g. …) — no reliable
ultimate parent` and marks cycle-guard chains with
`; chain enters an ownership loop — apex unreliable`.
Tests: tests/test_derive_relational_insights.py 23 passed (fixture gains
C1Loop/C2Loop/AExitRoot/BasinKid; min-claimant exit pins the 372 class),
tests/test_context_pack.py 29 passed (Loop Peer fixture; loop line vs
apex line both asserted).

**S2 — ownership loop roster in `company_query`.** `_ownership_roster`
reads `loop_members`, flags `cycle_guard` for BOTH loop labels, and
returns `loop: {"size": N, "members": [...]}` for a cycle-member company;
`render_group` prints
`circular ownership: N members in the same loop (…)`. Tests:
tests/test_company_query.py 70 passed (Loop Ltd fixture through the
resolver tiers — an entities row, not just v_node; loop roster + the
cycle-guard-basin negative both pinned).

**S3 — frontier-batched `_relation_walk`.** The walk now expands one
depth LEVEL per query: `_relation_edges(src, node_names: list[str],
relation)` issues a single chunked IN-list query per relation
(`_IN_CHUNK = 500`, `{ph}` substituted before `src.fetch`, params =
chunk × placeholder count) and returns `{node: [(other, source_ref)]}`;
expansion order and the visited/cycle/truncated semantics are unchanged.
Measured on the live wire (read-only, load ~1.2): **Wipro subsidiaries
d=2: 146 queries 1.113 s → 2 walk queries, 0.033–0.070 s** (~16–34×);
Motherson Technology Services subs d=2 37→2, parents d=2 135→2, d=3
71→3; edge-count parity exact on all nine survey walks
(254/591/236/341/1364/879/384/0/0), truncated=False everywhere.

**S4 — path-tracked belongs_to probe.** The hierarchy cycle count in
helpers/misc/database_integrity_check.py now walks with the visited PATH
(`walk(src, cur, path, depth)`, revisit guard
`instr(w.path, '>' || r.target || '>') = 0 AND w.depth < 64`, closing
edge allowed because the source sits at path position 0) and counts
`COUNT(DISTINCT src) WHERE cur = src` — a per-source Boolean with no
multi-lap inflation. Old → new on synthetic rings: 3: 9→3, 9: 9→9, 10:
10→10, **11: 0→11, 12: 0→12, 40: 0→40**; clean forest → 0.
tests/test_validators.py `test_hierarchy_long_ring_flagged` seeds a
12-ring; 8 hierarchy tests green.

**S5 — parity harness batch worker.** `main` renders the whole roster
through `_run_batch` (one seed-pinned subprocess per (side, seed),
`--worker-batch` + `_BATCH_MARKER` JSON payload; imports may print noise,
the parent parses from the LAST marker) and judges through the shared
`_judge_fixture` so the report logic cannot drift; `compare()` keeps the
per-render `_run_side` path for single fixtures. Measured end to end:
**default roster 9.00 s → 4.56 s** (42 spawns → 6), all renders
byte-identical; tests/test_parity_harness.py 27 passed (batch-vs-solo
byte-identity + report-shape pins).

**Arc validation.** 216 tests green across the five touched test files
(45 s); ruff check + format clean on all touched files; ty clean;
static_checks --dirty ✓ (3 advisory); verify_notes --frontmatter --dirty
0 errors; markdownlint --full rc=0. Full battery awaits the user's go;
archive (completed.md number, README move) after the battery.
