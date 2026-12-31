---
title: "Quarkdown web serving + group dossiers — PDF artifacts and group pages over the Flask design"
status: executed
filed: "2026-12-31"
executed: "2026-12-31"
completed_md: "631"
area: "app.py (dossier/print routes), frontend/src/entity.ts + views (group card/page), helpers/misc/quarkdown_export.py (group preset), outputs/quarkdown/ (artifacts)"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Quarkdown web serving + group dossiers — PDF artifacts and group pages over the Flask design

**Date:** 2026-12-31 · **Status:** EXECUTED ·
**Area:** `app.py`, `frontend/src/entity.ts` + views,
`helpers/misc/quarkdown_export.py`, `outputs/quarkdown/`

> **Documentation discipline (operator, 2026-12-31):** Quarkdown
> documentation lives at <https://quarkdown.com/wiki>. Treat it as the
> sole source of truth; do not answer from prior knowledge. Start by
> fetching the index at <https://quarkdown.com/wiki/llms.txt>, which
> lists every page's `.md` URL directly; from that index, fetch only
> the relevant pages. (Relevant here: `document-types.md`,
> `pdf-export.md`, `subdocuments.md`, `shared-setup.md`, `themes.md`,
> `packages.md`.)

## 1. Motivation

Arc #630 shipped the Quarkdown conversion layer (preprocessor + company /
sector / pack / docs presets) as a CLI producing artifacts under
gitignored `outputs/quarkdown/`. Nothing in the web design serves those
artifacts: the Flask UI (SPA shells at `/` + `/findata`, standalone
entity pages at `/entity/<path>`) renders note Markdown client-side and
offers no print/PDF path, no shareable static page, and no group view —
even though the neighbors bundle already carries `group_siblings` and
the `subsidiary_of` parent, and the CLI group rosters are measured
(RELIANCE.NS: family 67 / ownership 260 / disclosed 266, most members
without vault notes). This proposal adds the serving half: PDF/print
from entity pages, a group dossier page + manifest API, and the
`group` preset that generates dossier artifacts from one manifest —
without touching the canonical Markdown workflow or the SPA pipeline.

## 2. Evidence (measured 2026-12-31, this box)

| surface | measured fact | implication |
|---|---|---|
| `app.py` routes (41) | shells + JSON APIs only; sole generated-tree serving precedent is `/points_and_figures/images/<filename>` (`send_from_directory`) | dossier/PDF serving follows that precedent |
| `frontend/src/core/markdown.ts` | marked → DOMPurify → sugar-high client pipeline (entity + docs views; wikilinks resolved client-side) | keep it; Quarkdown artifacts are sidecars, not a replacement renderer |
| Quarkdown sector compile (Fertilizer, 3 notes) | rc=0, seconds-scale per PDF; include errors fail the build after the 2026-12-31 fix | per-request synchronous compile is too slow for a button — cache + background generation |
| `company_query group RELIANCE.NS` | family 67, ownership 260, disclosed 266; 1,221 vault company notes total | group dossiers need bounds + a note-less roster table |
| neighbors bundle (`query.py`) | already exposes `group_siblings`, `subsidiary_of`, peers/JV/suppliers | group card is frontend-only data-wise |

## 3. Design

Flask serves *artifacts and manifests*; Quarkdown compiles *offline*
(CLI/maint-time). No compile in the request path.

- **S1 — PDF/print from entity pages.** "Download PDF" on
  `entity_detail.html` + the SPA company view → route serving the
  `company`-preset PDF from `outputs/quarkdown/`, cache-keyed by source
  content hash. On miss: enqueue background generation (same
  `quarkdown_export` prepare/compile functions, imported — not
  shell-outs), serve 202/pending state the button polls. Stale cache
  (source hash moved) regenerates lazily in background, serves stale
  meanwhile with the house stale-flag convention.
- **S2 — group card + dossier manifest + page.** Entity pages gain a
  Group card (apex parent via `subsidiary_of`, family chips, sibling
  count → dossier link) from data already in the neighbors bundle.
  New `GET /api/dossiers/<seed>` returns the manifest (apex, counts
  family/ownership/disclosed, bounded tree, members flagged
  note/roster-only, artifact links). New `/group/<seed>` page renders
  header counts, a bounded ownership tree (depth-bounded, default 2;
  noted members highlighted — reuse the Sigma graph view), and the
  member table (name · ticker · listed · note link · PDF).
- **S3 — `group` preset in `quarkdown_export.py`.** `--group <key>
  --depth N --listed-only --notes-only`: resolve seed via
  `company_query` rosters, walk the ownership spine
  (`e_subsidiary` / ultimate-parent) BFS with name tie-break + visited
  cut, intersect with note-bearing entities (normalized_name join).
  Paged PDF mirror of the S2 page: roster page, one subdoc per noted
  member, closing roster table; optional `@atoms/hand-drawn-mermaid`
  org chart behind `--diagram` (S3 of #630, explicit
  `--allow package-install` flag only).
- **S4 — docs sidecar (optional, after S1–S3 prove out).** Serve a
  generated `docs`-preset site for the `doc/` corpus under
  `/docs-site/` via `send_from_directory`. Search is client-side and
  needs HTTP (wiki: `document-types.md`) — Flask serving satisfies
  that. Generation is a maint/deploy step; `outputs/` stays gitignored.

## 4. Acceptance criteria & shakedown

1. PDF route: requesting a company PDF twice serves the cached artifact
   (second hit does no compile — assert mtime/hash unchanged); a miss
   enqueues generation and the artifact appears without a server
   restart. `pdftotext` of a served PDF contains no
   `Cannot call function include` text.
2. Group page: `/group/RELIANCE.NS` manifest returns finite bounded
   members (depth default 2), counts match the CLI roster numbers
   (67 / 260 / 266 before bounds), every member flagged note vs
   roster-only, zero Quarkdown compiles in the request (assert via log).
3. `group` preset: one bounded group (depth 1, listed+noted) compiles
   rc=0 with the include-error guard green; PDF page count reported.
4. Gates stay green targeted: new routes' tests (hermetic, tmp
   artifact store), `make md-lint`, `make static-checks`, frontend
   build (`make frontend`) only if the SPA bundle changes. No qa leg
   added for Quarkdown (consistent with #630).

| Projected outcome | Today | After |
|---|---|---|
| Note → PDF from the web UI | none (CLI only) | cached artifact, one click |
| Group view (apex/tree/roster) | CLI text rosters only | page + PDF from one manifest |
| Compile in request path | — | 0 (background/cache only) |

## 5. Risks

- **Compile latency in the button path** — mitigated by design (S1
  cache + background), but the pending-state UX needs the house
  toast/poll idiom, not a spinner-blocking request.
- **Cache staleness** — note derivations rewrite vault notes often;
  hash-keyed cache + serve-stale-while-regenerating, never wrong-hash
  serving labelled fresh.
- **Roster disagreement** — family / ownership / disclosed sets differ
  by construction. Mitigation: ownership is the spine, the other two
  are annotations with counts shown; depth/size caps; unlisted
  note-less members listed only when `--listed-only` is off.
- **Artifact deploy** — `outputs/` is gitignored, so a fresh deploy
  serves an empty dossier store until generation runs. Mitigation:
  generation is a documented maint step; routes answer 404/202 honestly
  instead of compiling ad hoc.

## 6. Non-goals

- No replacement of the marked/DOMPurify client pipeline, the
  committed `static/` bundles, or the search indexes.
- No Quarkdown live-preview server in production; no compile ever in
  the request path.
- No whole-vault generated site committed to the repo (generated trees
  stay in `outputs/`).
- Canonical sources unchanged: no `.qd` in `findata/**` or `doc/**`.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-31 | `grep -c "@app.route" app.py` | 41 routes | shells + JSON APIs |
| 2026-12-31 | `company_query group RELIANCE.NS` | family 67, ownership 260, disclosed 266 | S2/S3 bounds |
| 2026-12-31 | Fertilizer sector compile (#630) | rc=0 after include fix; index 1 p, companies 4/8/8 pp | latency basis for S1 cache |
| 2026-12-31 | wiki fetch via `llms.txt` index | `document-types.md`, `pdf-export.md`, `shared-setup.md`, `subdocuments.md`, `themes.md`, `packages.md` | sole-source-of-truth rule above |

## Execution record (2026-12-31)

- **S3 built first** (`helpers/misc/quarkdown_export.py`): `group`
  preset (paged/paperwhite/latex PDF) with `--seed/--depth/
  --listed-only/--notes-only/--manifest-only`. `resolve_group_members`
  reuses `company_query` resolution + `group_report`; the ownership
  roster is the depth-bounded spine, family is the fallback spine,
  members join to vault notes via `VaultIndex`, note-less members
  become a "Roster — no vault note" section in the root document.
  Live check: `group --seed RELIANCE.NS --depth 1 --manifest-only`
  gives counts family 67 / ownership 260 / disclosed 266 with 130
  members at depth <= 1 (125 roster-only).
- **S1 built**: `GET /api/entity/<path>/pdf` in `app.py` serves a
  hash-keyed cached artifact from `outputs/quarkdown/company-pdf/
  <stem>-<sha16>/` (marker `done.json`); a miss enqueues background
  generation (`prepare_project` + `compile_project`, include-error
  log refused) and answers 202 `{pending, hash}`; the entity page
  PDF button (`frontend/src/entity.ts`, header actions in
  `templates/entity_detail.html`) polls and downloads the blob.
  Live check: generated Reliance Industries PDF 524,118 B served
  as application/pdf after one 202.
- **S2 built**: `GET /api/dossiers/<seed>` returns the bounded
  manifest JSON (no compile in the request path); `GET /group/<seed>`
  renders `templates/group.html` (counts, member table with note +
  per-member PDF links, roster-only list); company entity pages get
  a rail Group card linking to it. The SPA company view was left
  untouched (standalone entity page + group page carry S1/S2).
- **S4 built** (operator go 2026-12-31): `/docs-site/` sidecar in
  `app.py` serves the compiled docs-type site from
  `outputs/quarkdown/docs-site/` (compile with the docs preset and
  symlink/point that directory at the emitted `out/<docname>/`
  tree); HTTP serving is what enables the docs built-in search.
  Absent site answers a JSON 404 naming the missing directory.
- **Validation:** `tests/test_quarkdown_routes.py` +
  `tests/test_quarkdown_export.py` 13 passed (hermetic: seeded mini
  DB, tmp artifact root, fake generator); ruff clean; `make
  frontend-check` clean (bundled `static/entity.bundle.js` rebuilt);
  live route smoke above. Generated PDFs stay under gitignored
  `outputs/quarkdown/`.
