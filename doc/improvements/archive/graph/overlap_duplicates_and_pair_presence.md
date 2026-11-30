---
title: "overlap QA instruments: family duplicates detector + edition pair-presence / newsletter completeness"
status: "executed"
filed: "2026-11-30"
executed: "2026-11-30"
completed_md: "588"
area: "helpers/graph/hyper_motifs.py, helpers/research/edition_pair_check.py, tests/test_hyper_motifs.py"
---

# overlap QA instruments: family duplicates detector + edition pair-presence / newsletter completeness

Origin: the 2026-11-30 reuse sweep after the edition title-variant fold
(completed.md #586) — "is there a use for this in other parts of the
repo". The overlap census core (pair_shared_counts + relation_of) found
a live data bug as a ONE-OFF script, and harness conversation history
holds a recurring operator ask that pair-presence answers ad hoc. Both
instruments are unbuilt; filed here before implementation (house rule
2026-08-21).

## Evidence (measured 2026-11-30, read-only)

- **E1 — the duplicates detector found a real bug as a one-off; nothing
  wired detects the next one.** An ad-hoc pass of pair_shared_counts +
  relation_of + edition_index.norm_key over edition labels measured:
  107/300 labels were underscore spellings of space-form editions, 99
  collision groups covering 203 edges = 76.2% of edition incidence,
  107/109 collision pairs strict subsets (2 partial-overlap). Fixed the
  same day at derivation (fold + re-home-aware prune + retired-dyad
  port, completed.md #586/#587) — but the detector itself exists only
  in that one-off script and a chat transcript.
- **E2 — pair-presence has a measured recurring consumer.** Newsletter
  triage (convo opencode ses_f70a5d9adffeG4D9m4Qa5zRRFs, 2026-09-17):
  "show me all the unprocessed newsletters in Reports/" was answered by
  pair-presence over editions — "no edition anywhere pairs those
  tickers" x 3 PDFs (HUL_Fortis_Shiprocket, KEI_Ind_Cochin_Ship,
  Solar_Ind_PhonePe_Coforge). Recurred 2026-10-28 (dsh session: "what
  were the last 20 companies processed via our newsletter"). No CLI
  exists; every ask re-derives the query ad hoc.
- **E3 — the deduplicated panel and a real signal now exist.** Post-fold
  edition family: 177 edges (was 301), underscore labels 107 -> 1;
  overlap census ENRICHED k=2 norm_delta +5.45 (was -2.34 — that
  DEPLETED reading was the duplicate artifact) and k=3 +9.33. The
  refined U5 reopen trigger's precondition ("a consumer needs
  motif/overlap QA on a deduplicated panel", graph_lane_unlocks §5) is
  met on the panel side; the consumer side is S2/S3 here.
- **E4 — importer set unchanged.** ripwire callers of pair_shared_counts:
  co_supply.score_pairs (production consumer), census/_cli (internal),
  its own test. No second wired consumer anywhere in the repo.
- **E5 — precedent family, none family-generic.**
  concall_title_edition_normalisation (#236, capture-boundary title
  normalisation — produced edition_index.norm_key, the very function
  the fold wraps), entity_name_dedup (fold registry),
  code_duplication_consolidation (code clones): same disease class on
  three axes; none is an edge-duplicate detector over hyperedge
  families.

## Design

Standalone lanes (house pattern #472): report-only, no store writes, no
query.py slots.

- **S1 — family duplicates detector** (hyper_motifs.py --check): per
  family (DEFAULT_FAMILIES + --sources), three report sections: (a)
  label-collision groups under prefix-stripped norm_key — group size,
  member sets, relation_of verdict per pair; (b) subset-relation pairs
  sharing >= 2 members (nesting/alias candidates; --pairs-out
  compatible); (c) placeholder/unresolvable labels (no alnum after
  fold — the '<edition title>' class). Exit 0 always. Cost bounded by
  the usual load guards (max_k / k2_cap).
- **S2 — edition pair-presence check** (new
  helpers/research/edition_pair_check.py): --entities A,B[,C...] ->
  editions whose member set contains ALL named entities (label +
  n_members + source_ref), scriptable exit code (0 = some edition
  pairs them, 1 = none); --pairs-file batch mode over CSV pairs. Live
  store via hyper_arrow; report-only.
- **S3 — newsletter completeness listing** (edition_pair_check.py
  --completeness [--reports-dir Reports/]): parse PDF filenames named
  by ticker tokens (split on '_'), resolve each token to entities via
  exact/alias/substring with per-token resolution REPORTED (unresolved
  tokens listed, never guessed silently); a PDF is processed iff some
  edition contains its full resolved token set (the 2026-09-17
  semantics). Ambiguous resolution degrades to a per-token detail
  report instead of a verdict.

## Acceptance criteria & shakedown

- Hermetic tests only (house convention): S1 — planted label-variant
  family reports the collision group + subset pair; clean family
  reports none; placeholder label reported. S2 — edition containing
  both entities found; absent pair exits 1; --pairs-file round-trip.
  S3 — filename-token resolution table unit tests (no OCR, no PDF
  parsing, no Reports/ read in tests).
- ruff + md-lint clean; targeted pytest only. No eval-gate bullet
  required: report-only instruments, no query-visible semantics change
  (the gate rule scopes to rosters/crosswalks/hierarchies/extractor
  rules).
- Validation commands: pytest tests/test_hyper_motifs.py
  tests/test_edition_pair_check.py -q; live dry run --check on edition
  (expect 0 collision groups post-fold, 1 placeholder group);
  --entities 'HDFC Bank,ICICI Bank' surfaces the mult-8 motif edition.

## Risks

- Collision false positives: punctuation-only differences can be
  GENUINE distinct editions (measured: 'Tata_Steel_Apollo_Tubes' is a
  real quotes edition; 'The Chatter:' prefix-strip is
  edition-specific). The check reports, never deletes — deletions stay
  operator decisions via the derive-time re-home-aware prune.
- Filename-to-entity resolution is a heuristic (ticker abbreviations
  vs legal names); mitigated by reporting unresolved tokens instead of
  guessing.
- Families over k2_cap raise deliberately (house guard) — the check
  skips them with a named override hint rather than silently pruning.

## Execution Results (2026-11-30 — all three slices)

- **S1 landed** — `hyper_motifs.py --check` (report-only branch, exit 0):
  collision groups under the derivation's `edition_fold_key` (family
  prefix stripped before folding — incidence_dict keys are
  '<edge_type>:<label>'; measured live: the placeholder surfaces as
  'edition:<edition title>'), subset pairs from `pair_shared_counts` +
  `relation_of`, placeholder labels (<>-wrapped or empty fold). Live
  edition family (134 deduped edges): **0 collision group(s) — the #586
  fold held — 19 subset pair(s)** (genuine residual duplicate shapes for
  operator review, e.g. 'edition:Global Chatter: Micron, SpaceX, Palantir
  & More' contained in 'edition:Micron SpaceX Palantir', shared 6),
  **1 placeholder** ('edition:<edition title>').
- **S2 landed** — `edition_pair_check.py --entities 'HDFC Bank,ICICI
  Bank'` → 6 editions, rc 0; absent pairs exit 1 with the
  unmatched-entities warning on stderr; `--pairs-file` CSV batch mode.
- **S3 landed** — `--completeness` over Reports/ (32 PDFs): **31/32
  processed** via the tier-0 label match — added during the live smoke,
  where token heuristics alone resolved only 3/32 (most stems name their
  edition verbatim, so a norm-key label match answers the triage question
  without guessing); the token tier reports per-token resolution and
  never guesses ('SpaceX_Nvidia_Tesla: unprocessed' is the one genuinely
  un-ingested PDF).
- Tests: `TestOverlapCheck` ×4 + `tests/test_edition_pair_check.py` ×13
  (hermetic); adjacent suites (hyper_incidence, family_seeds,
  validity_window, hyper_motifs, derive_co_mentions, co_supply) **158
  passed**; ruff clean. §Acceptance validation commands run as written:
  live `--check` on edition = 0 collision groups + 1 placeholder (the
  predicted post-fold state); `--entities 'HDFC Bank,ICICI Bank'`
  surfaces the editions carrying the mult-8 motif triple.

## Non-goals

- No production motif lane: the #451 NO-GO and the 2026-11-30
  UNCHANGED verdict stand (HGX motif vocabulary has no family signal);
  nothing here computes HGX motifs.
- No changes to fold/prune/derive semantics; no schema changes; no new
  staging tables; no PDF/OCR parsing; no query.py surface; no
  automated deletions.
