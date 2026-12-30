---
title: "Quarkdown export presets — canonical Markdown stays, Quarkdown converts"
status: executed
filed: "2026-12-31"
executed: 2026-12-31
completed_md: "630"
area: "helpers/misc/quarkdown_export.py (new), outputs/quarkdown/ (generated)"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Quarkdown export presets — canonical Markdown stays, Quarkdown converts

**Date:** 2026-12-31 · **Status:** EXECUTED ·
**Area:** `helpers/misc/quarkdown_export.py` (new), generated projects under
gitignored `outputs/quarkdown/`

> **Documentation discipline (operator, 2026-12-31):** Quarkdown
> documentation lives at <https://quarkdown.com/wiki>. Treat it as the
> sole source of truth; do not answer from prior knowledge. Start by
> fetching the index at <https://quarkdown.com/wiki/llms.txt>, which
> lists every page's `.md` URL directly; from that index, fetch only
> the relevant pages.

## 1. Motivation

Operator go 2026-12-31: keep the original Markdown workflow (Obsidian-style
vault in `findata/**`, `doc/**` procedures/proposals, OKF frontmatter,
md-lint, note_search/doc_search indexes) exactly as-is, and exploit
Quarkdown (installed 2.8.0 at `/opt/quarkdown`, wrapper
`/usr/local/bin/quarkdown`) as a downstream converter to PDF and other
formats. Today there is no supported path from a vault note to a
presentable PDF: the Flask UI renders notes in-app only, and hand-converting
a dossier means manual copy-editing that drifts from the canonical source.

## 2. Evidence (measured 2026-12-31, this box)

| Configuration | Result | Verdict |
|---|---|---|
| `quarkdown compile gates.md --pdf` (raw, no frontmatter) | rc=0, 299K PDF | works as-is for FM-free docs |
| Docs project: raw company note + `gates.md` as subdocs | subdocs emitted; YAML frontmatter renders as visible body text; 8 `[[wikilinks]]` literal | preprocessing mandatory, compiler fine |
| Corpus census | `findata/` 1,418 md / 30.6 MB (1,221 Companies); `doc/` 600 md / 10.4 MB; wikilinks in 1,382 vault files; 1,408 jpeg assets; `^\.` lines in only 19 files | transform problem, not renderer problem |

Quarkdown (CommonMark/GFM + functions, `.doctype` plain/paged/slides/docs,
client-side search for docs) compiles our prose fine — the two measured
defects are exactly the vault dialect features (YAML frontmatter, Obsidian
wikilinks/embeds), both with deterministic preprocessor fixes using
structures the repo already owns. Ruled out: writing `.qd` sources in the
vault (breaks FM schema pairing, template declaration guard, note_search
walker, md-lint) and replacing the Flask note UI (in-app reading works).

## 3. Design

New `helpers/misc/quarkdown_export.py` prepares a *copy* of selected notes
in a generated Quarkdown project and compiles it. Sources never written.

- **S1 — preprocessor.** Per note: strip frontmatter via
  `helpers/core/frontmatter.py`, capture title/tags/ticker; resolve
  `[[Target]]` / `[[Target|label]]` via a vault index (normalized_name,
  then title, then filename stem) to subdoc links, dead links degrade to
  the plain label; resolve `![[images/x.jpeg]]` to a copied asset path,
  missing assets become a bracketed placeholder (never a broken build);
  inject header (`.docname`, `.dockeywords`, preset `.doctype`/theme).
  `--no-compile` stops after preparation (unit-testable surface).
- **S2 — presets (built this arc).** `company` (one note → paged PDF),
  `sector` (all notes under `findata/Companies/<Sector>/` → paged PDF
  dossier, root index linking each subdoc), `pack` (explicit file list →
  plain PDF), `docs` (docs-type HTML with built-in search). Outputs in
  gitignored `outputs/quarkdown/<preset>-<slug>/`.
- **S3 — atoms evaluated, none depended on yet.** Atoms are reusable
  bundles included as `.include {@atoms/name:ver}` (immutable versions;
  downloaded into project `@atoms/` on first compile). Catalog measured
  2026-12-31: 9 atoms — `simple-paper{,-blocks}`, `simple-cv` (templates),
  `hand-drawn-mermaid`, `kanban`, `vintage-slides`, `siunitx`,
  `authors-frontmatter` (publication author blocks, not YAML parsing —
  marginal here), `cowsay` (toy). The one we want later is
  `hand-drawn-mermaid` for group org charts (S4), behind explicit
  `--allow package-install`, vendored into the generated tree.
- **S4 — group-company dossiers (FURTHER WORK, §5).** Parent/subsidiary
  dossiers need bounded roster resolution, not a directory listing.

## 4. Acceptance criteria & shakedown

1. `.venv/bin/python3 -m pytest tests/test_quarkdown_export.py` passes:
   frontmatter strip + header injection, wikilink resolution by
   normalized_name/title/stem, dead-link degradation, embed rewrite,
   missing-asset placeholder. No Quarkdown binary needed (`--no-compile`).
2. Sector dossier builds end-to-end: chosen sector preset produces a PDF
   under `outputs/quarkdown/` rc=0, non-trivial size/pages, root links
   every company subdoc.
3. Canonical workflow untouched: `git status` zero changes under
   `findata/` and `doc/` sources apart from this proposal + new
   helper/tests; `make md-lint` clean.
4. Targeted gates only (tooling, not a qa leg): `ruff check`,
   `ruff format --check` on new files, new test file, `make static-checks`.

| Projected outcome | Today | After |
|---|---|---|
| Vault note → shareable PDF | manual copy-edit, drifts | one command, re-derivable |
| Sector dossier | hand-assembled | generated, links intact |
| Canonical sources modified | — | 0 files (git status) |

## 5. Group dossiers — further-work design (S4, not this arc)

Measured 2026-12-31 via `company_query group RELIANCE.NS`: family roster
67, ownership subtree 260, disclosed related-party set 266 — most members
have no vault note (1,221 company notes total). Design:

- **Seed + bounds.** `--group <key> --depth N --listed-only
  --notes-only`: resolve seed via `company_query resolve`, walk ownership
  (`e_subsidiary` / ultimate-parent projection) parent→children to depth
  N, intersect with note-bearing entities (normalized_name join).
  Note-less members appear only in a roster table, never as subdocs.
- **Ordering.** Apex first, BFS by depth, name tie-break; visited-set
  cycle cut (ownership data is not guaranteed acyclic).
- **Structure.** Paged PDF: roster/cover page (apex, counts, bounded
  tree), one subdoc per noted member (S1 handles intra-group links),
  closing roster table of note-less members.
- **Diagram (optional, S3 atom).** `hand-drawn-mermaid` org chart of the
  bounded tree on the roster page, behind `--diagram`.
- **Open questions:** roster-source precedence when family/ownership/
  disclosed disagree (recommend ownership as spine, disclosed as
  annotation); depth/size caps; whether unlisted note-less members are
  listed at all.

## 6. Risks

- **Frontmatter leakage** — strip via canonical `frontmatter.py` parser;
  unit test asserts no `permalink:` in prepared copies.
- **Wikilink mis-resolution** — duplicate titles/stems; resolution order
  normalized_name → title → stem, ambiguity degrades to plain label,
  counted in the run report.
- **Paged-layout overflow** — wide auto Key-Figures tables; sector
  spot-check is an acceptance criterion, table styles are preset-level.
- **Atom reproducibility (S3/S4)** — download on first compile; pin
  immutable versions, vendor `@atoms/`, explicit `--allow` only.
- **Version drift** — machine-local binary 2.8.0; record in helper
  docstring, `quarkdown doctor` diagnoses.

## 7. Non-goals

- No `.qd` or other source changes inside `findata/**` or `doc/**`
  (this proposal excepted); vault stays writer-owned Markdown.
- No replacement of Flask UI / search indexes / `static/` pipeline.
- No whole-vault PDF (1,418 notes is a docs-HTML shape, later step);
  no qa/advisory leg for exports.
- Group dossiers designed (§5), not built this arc.

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-31 | `quarkdown compile gates.md --pdf` | rc=0, 299K | smoke |
| 2026-12-31 | docs spike: raw Ratnamani note subdoc | emitted; FM visible, 8 `[[…]]` literal | defects above |
| 2026-12-31 | corpus census | findata 1,418 md/30.6MB; doc 600/10.4MB; wikilink files 1,382; jpegs 1,408 | box-local |
| 2026-12-31 | `company_query group RELIANCE.NS` | family 67, ownership 260, disclosed 266 | S4 bounds |
| 2026-12-31 | atoms catalog | 9 atoms, all 1.0.0 | studio.quarkdown.com/atoms |
