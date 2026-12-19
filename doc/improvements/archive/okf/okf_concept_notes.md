---
title: "OKF concept notes — ontology rosters rendered as OKF"
status: executed
filed: "2026-12-19"
executed: "2026-12-19"
completed_md: "621"
area: "helpers/misc"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json -->

# OKF concept notes — ontology rosters rendered as OKF

**Date:** 2026-12-19 · **Status:** EXECUTED ·
**Area:** helpers/misc (new `okf_concepts.py`), doc/okf (new concept
schema + regenerated key doc), helpers/validators (schema registration +
static check), Makefile

## 1. TL;DR

Render every value of the ontology code registries as one OKF
Markdown note (`memory/okf_concepts/<scheme>/<concept>.md`) and gate the
rendering against the registries in both directions. `doc/design/ontology.md`
stays the normative master; the note set is a machine-readable OKF
rendering for agents, never a second source of truth. 55 notes emitted
(23 edge types, 17 hyperedge families, 4 event types, 11 concept
schemes); no store truth moved, no DB access added.

## 2. Motivation

- OKF is the repository's interchange format and `doc/design/ontology.md`
  is prose: an agent consuming the vault can read company/sector notes but
  has no per-concept surface for the vocabulary (edge types, hyperedge
  families, event types, schemes).
- The 2026-12-19 Unity Catalog assessment
  (`doc/local/engineering/unity_catalog_assessment.md`, machine-local)
  identified their typed pages (Class/Property/Relationship mapped to
  assets) as the one ontology part adaptable to our OKF/ontology system;
  their runtime, access control and curation workflow were rejected.
- The roster-drift static check already guarantees the doc matches the
  code registries, so a generated note set can reuse the same registries
  without introducing a third vocabulary.

## 3. Design

- **Schema** `doc/okf/frontmatter.concept.v1.json`: `type: concept`,
  `scheme` (edge_type / hyperedge_type / event_type / concept_scheme),
  `concept`, `normalized_name`, `permalink` `/concepts/<scheme>/<concept>`,
  `tags` (`ontology/concept`, `scheme/<scheme>`), `source_ref`
  (`<module>::<symbol>`), optional `mapped_store`, SKOS-shaped
  `broader`/`narrower`/`related`/`synonyms`, and the shared OKF keys
  (`generated`, `verified`, `sources`, `status`, `stale_after`).
  `additionalProperties: false`, like every note schema.
- **Generator** `helpers/misc/okf_concepts.py`: `concept_registry()`
  reads `_KNOWN_EDGE_TYPES`, `HYPEREDGE_TYPES`, `CANONICAL_EVENT_TYPES`
  and `_TAG_NAMESPACES` + `_EXTRA_SCHEMES` with the same local-import
  discipline as `roster_registry_sources` (import cycles).
  `emit_concept_notes()` writes deterministically and prunes stale notes;
  `check_concept_notes()` fails on missing, extra, duplicate or
  schema-invalid notes. Dry-run default, `--apply` emits.
- **Wiring**: `"concept"` registered in `SCHEMA_FILES` (validator +
  `--emit-doc`); `check_okf_concept_notes` added to `static_checks` CHECKS
  (silent skip while `memory/okf_concepts` is absent, since `memory/` is
  gitignored and operator-local); `make okf-concepts` (check), `APPLY=1`
  emits.

## 4. Slices

- **S1** schema + generator + two-way check + 9 tests
  (`tests/test_okf_concepts.py`).
- **S2** validator registration, static-check wiring, Make target
  (help echo + `.PHONY`), regenerated `doc/okf/frontmatter_keys.md`.

## 5. Evidence

- `make okf-concepts APPLY=1` → 55 notes; `make okf-concepts` → clean;
  `check_okf_concept_notes()` → clean.
- 84 passed (`tests/test_frontmatter_schema.py` +
  `tests/test_okf_concepts.py`); 16 passed for the Makefile-help and
  ontology-roster selection; ruff check/format clean; markdown lint
  clean; search indexes re-applied and converged.

## 6. Deliberate non-goals

- `entity_type` is not emitted: that roster is documented-only and has no
  shared code constant (joining follows when one exports cleanly).
- No Turtle/OWL export: a repo sweep found no named consumer, and
  `doc/local/engineering/ossie_semantics.md` already ruled on the
  interchange question.
- No Unity Ontology machinery ported (RDF-as-truth, access-control
  domains, draft/publish UI, MCP endpoint).
- The note set never carries magnitudes or replaces
  `doc/design/ontology.md`.

## 7. Sister project

`/home/arun/Research/sanathanam` carries its own OKF ontology
(`doc/okf/ontology.md`, registries in `helpers/validators/ontology.py`,
roster blocks gated by its static check 8) with the same
conventions-not-runtimes posture. Its roster blocks are backticked comma
lists while findata-graph's are bullet lists, so a shared emitter would
need a per-project roster parser; registries stay per-project. No code
change there in this proposal.

## 8. Rollback

Delete `helpers/misc/okf_concepts.py`, `tests/test_okf_concepts.py`,
`doc/okf/frontmatter.concept.v1.json`, the `SCHEMA_FILES` entry, the
static-check entry and the Make target, then regenerate
`doc/okf/frontmatter_keys.md`. `memory/okf_concepts/` is regenerable at
any time.
