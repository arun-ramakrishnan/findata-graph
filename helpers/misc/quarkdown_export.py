#!/usr/bin/env python3
"""Quarkdown export presets — canonical Markdown stays, Quarkdown converts.

Additive conversion layer (proposal
doc/improvements/archive/tooling/quarkdown_export_presets.md, 2026-12-31):
vault/doc sources are never written. Selected notes are copied into a
generated Quarkdown project under outputs/quarkdown/<preset>-<slug>/,
preprocessed (frontmatter stripped, Obsidian wikilinks/embeds resolved
to subdocument links / copied assets), and compiled with the installed
Quarkdown binary (2.8.0 at /opt/quarkdown, /usr/local/bin/quarkdown
wrapper; `quarkdown doctor` diagnoses the install).

Presets:
  company  one findata note -> paged PDF
  sector   every note under findata/Companies/<Sector>/ -> paged PDF
           dossier (root index page links each company subdoc)
  pack     explicit file list (e.g. doc/procedures/*.md) -> plain PDF
  docs     explicit file list or a sector -> docs-type HTML site with
           Quarkdown's built-in client-side search

Usage:
    python3 helpers/misc/quarkdown_export.py company \
        --note findata/Companies/Metals/Ratnamani_Metals_Tubes.md
    python3 helpers/misc/quarkdown_export.py sector --sector Fertilizer
    python3 helpers/misc/quarkdown_export.py pack \
        --files doc/procedures/gates.md doc/procedures/search.md
    python3 helpers/misc/quarkdown_export.py docs --sector Metals --no-compile

Exit codes: 0 success, 1 usage/io error or compile failure.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
# entry-point bootstrap: this file runs as `python3 helpers/misc/...`,
# where the repo root is NOT on sys.path (static_checks guards the ordering).
sys.path.insert(0, str(REPO_ROOT))

from helpers.core import frontmatter as fm  # noqa: E402

VAULT_ROOT = REPO_ROOT / "findata"
COMPANIES_ROOT = VAULT_ROOT / "Companies"
DEFAULT_OUT_ROOT = REPO_ROOT / "outputs" / "quarkdown"
QUARKDOWN_FALLBACK = Path("/usr/local/bin/quarkdown")

# preset -> (doctype, color theme, layout theme, pdf?)
PRESETS: dict[str, tuple[str, str, str, bool]] = {
    "company": ("paged", "paperwhite", "latex", True),
    "sector": ("paged", "paperwhite", "latex", True),
    "pack": ("plain", "paperwhite", "focus", True),
    "docs": ("docs", "galactic", "hyperlegible", False),
}

_WIKILINK_RE = re.compile(r"(!?)\[\[([^\]|#]+)(?:#([^\]\|]*))?(?:\|([^\]]*))?\]\]")
_MD_LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_FN_CALL_RE = re.compile(r"^\.[A-Za-z][\w-]*\s*\{")
_FENCE_RE = re.compile(r"^```")
_IMAGE_SUFFIXES = {".jpeg", ".jpg", ".png", ".gif", ".webp", ".svg"}


@dataclass
class VaultIndex:
    """Title/normalized-name/stem -> vault paths, plus image basename map."""

    by_key: dict[str, set[Path]] = field(default_factory=dict)
    images_by_basename: dict[str, list[Path]] = field(default_factory=dict)

    def resolve_note(self, target: str) -> tuple[Path | None, str]:
        """(path, status) — status is ok|ambiguous|dead."""
        keys = {target, target.replace("_", " "), target.replace(" ", "_")}
        found: set[Path] = set()
        for k in keys:
            found |= self.by_key.get(k, set())
        if len(found) == 1:
            return next(iter(found)), "ok"
        if len(found) > 1:
            return None, "ambiguous"
        return None, "dead"

    def resolve_image(self, target: str, source_dir: Path) -> Path | None:
        cleaned = target.strip().lstrip("/")
        for cand in (source_dir / cleaned, VAULT_ROOT / cleaned):
            if cand.is_file():
                return cand
        hits = self.images_by_basename.get(Path(cleaned).name, [])
        return hits[0] if len(hits) == 1 else None


@dataclass
class RewriteStats:
    wikilinks_resolved: int = 0
    wikilinks_dead: int = 0
    wikilinks_ambiguous: int = 0
    wikilinks_not_included: int = 0
    embeds_resolved: int = 0
    embeds_missing: int = 0
    fn_calls_escaped: int = 0


def _index_keys(meta: dict, path: Path) -> list[str]:
    keys: list[str] = []
    for field_name in ("normalized_name", "title"):
        val = meta.get(field_name)
        if isinstance(val, str) and val.strip():
            keys.append(val.strip())
    keys.append(path.stem)
    keys.append(path.stem.replace("_", " "))
    return keys


def build_vault_index(vault_root: Path = VAULT_ROOT) -> VaultIndex:
    """Scan the vault once: note keys from frontmatter/stem, image basenames."""
    idx = VaultIndex()
    for p in sorted(vault_root.rglob("*.md")):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        _dash, yaml_body, _rest = fm.split_frontmatter(text)
        meta: dict = {}
        if yaml_body.strip():
            try:
                loaded = fm.yaml_safe_load(yaml_body)
            except Exception:  # noqa: BLE001  # malformed FM: stem/title keys still index
                loaded = None
            if isinstance(loaded, dict):
                meta = loaded
        for k in _index_keys(meta, p):
            idx.by_key.setdefault(k, set()).add(p)
    for p in vault_root.rglob("*"):
        if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES:
            idx.images_by_basename.setdefault(p.name, []).append(p)
    return idx


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "export"


def _clean_qd_arg(text: str) -> str:
    """Title/tag text destined for a .qd function argument: no braces."""
    return " ".join(text.replace("{", "").replace("}", "").split())


def _note_header(meta: dict, body: str, path: Path) -> tuple[str, str]:
    """(title, quarkdown header block) for one prepared subdoc."""
    title = meta.get("title") if isinstance(meta.get("title"), str) else None
    if not title:
        m = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = m.group(1).strip() if m else path.stem.replace("_", " ")
    lines = [f".docname {{{_clean_qd_arg(title)}}}"]
    tags = meta.get("tags")
    if isinstance(tags, list) and tags:
        clean = [_clean_qd_arg(str(t)) for t in tags if str(t).strip()]
        if clean:
            lines.append(".dockeywords")
            lines.extend(f"    - {t}" for t in clean)
    return title, "\n".join(lines) + "\n\n"


class _AssetCopier:
    """Copies embed/linked assets into <project>/assets/ once per basename."""

    def __init__(self, assets_dir: Path):
        self.assets_dir = assets_dir
        self.copied: dict[str, Path] = {}  # basename -> dest

    def copy(self, src: Path, prepared_from: Path) -> str:
        """Copy src into assets; return path relative to prepared_from's dir."""
        dest = self.assets_dir / src.name
        if dest.is_file() and dest.read_bytes() != src.read_bytes():
            suffix = hashlib.md5(src.read_bytes()).hexdigest()[:6]
            dest = self.assets_dir / f"{src.stem}-{suffix}{src.suffix}"
        if not dest.is_file():
            self.assets_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        self.copied[src.name] = dest
        return Path(os.path.relpath(dest, prepared_from.parent)).as_posix()


def rewrite_body(
    body: str,
    source_path: Path,
    prepared_path: Path,
    index: VaultIndex,
    included: dict[Path, Path],
    assets: _AssetCopier,
    stats: RewriteStats,
) -> str:
    """Resolve wikilinks/embeds/md links for one note destined at prepared_path.

    included maps absolute source path -> prepared path (project-relative).
    Links to notes outside the export set degrade to their plain label so
    the generated project never references a missing subdocument.
    """

    def _wikilink_sub(m: re.Match) -> str:
        bang, target, anchor, label = m.group(1), m.group(2).strip(), m.group(3), m.group(4)
        target = target.strip()
        if bang:
            img = index.resolve_image(target, source_path.parent)
            if img is None:
                stats.embeds_missing += 1
                return f"*(missing image: {Path(target).name})*"
            stats.embeds_resolved += 1
            rel = assets.copy(img, prepared_path)
            return f"![]({rel})"
        resolved, status = index.resolve_note(target)
        display = (label or target).strip()
        if status == "ambiguous":
            stats.wikilinks_ambiguous += 1
            return display
        if resolved is None:
            stats.wikilinks_dead += 1
            return display
        if resolved not in included:
            stats.wikilinks_not_included += 1
            return display
        stats.wikilinks_resolved += 1
        rel = Path(os.path.relpath(included[resolved], prepared_path.parent)).as_posix()
        if anchor:
            rel += "#" + _slugify(anchor)
        return f"[{display}]({rel})"

    text = _WIKILINK_RE.sub(_wikilink_sub, body)

    def _md_sub(m: re.Match) -> str:
        bang, label, href = m.group(1), m.group(2), m.group(3).strip()
        if re.match(r"^(https?://|mailto:|#)", href) or (
            bang and href.startswith(("../", "assets/"))
        ):
            # external/anchor, or an image link this module just generated above
            return m.group(0)
        path_part, _, anchor = href.partition("#")
        if not path_part:
            return m.group(0)
        if bang:
            img = index.resolve_image(path_part, source_path.parent)
            if img is None:
                stats.embeds_missing += 1
                return f"*(missing image: {Path(path_part).name})*"
            stats.embeds_resolved += 1
            return f"![{label}]({assets.copy(img, prepared_path)})"
        if path_part.endswith(".md"):
            cand = (source_path.parent / path_part).resolve()
            if cand in included:
                rel = Path(os.path.relpath(included[cand], prepared_path.parent)).as_posix()
                if anchor:
                    rel += "#" + anchor
                return f"[{label}]({rel})"
            return label
        return m.group(0)

    text = _MD_LINK_RE.sub(_md_sub, text)

    # Escape lines that Quarkdown would read as function calls (outside fences).
    out: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence and _FN_CALL_RE.match(line):
            line = "\\" + line
            stats.fn_calls_escaped += 1
        out.append(line)
    return "\n".join(out)


@dataclass
class PreparedProject:
    root_qd: Path
    project_dir: Path
    sources: list[Path]
    titles: dict[Path, str]
    stats: RewriteStats


def _prepared_rel(source: Path) -> Path:
    """Project-relative prepared path mirroring the repo-relative source."""
    rel = source.resolve().relative_to(REPO_ROOT.resolve())
    return Path("src") / rel.with_suffix(".qd")


def prepare_project(
    preset: str,
    sources: list[Path],
    out_root: Path,
    *,
    index: VaultIndex | None = None,
    root_title: str | None = None,
) -> PreparedProject:
    """Write the generated Quarkdown project; return its layout + stats."""
    doctype, color, layout, _pdf = PRESETS[preset]
    index = index or build_vault_index()
    slug = _slugify(root_title or (sources[0].stem if sources else preset))
    project_dir = out_root / f"{preset}-{slug}" / "project"
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)

    included: dict[Path, Path] = {s.resolve(): project_dir / _prepared_rel(s) for s in sources}
    assets = _AssetCopier(project_dir / "assets")
    stats = RewriteStats()
    titles: dict[Path, str] = {}

    for src in sources:
        text = src.read_text(encoding="utf-8", errors="replace")
        _dash, yaml_body, body = fm.split_frontmatter(text)
        # split_frontmatter's rest can still lead with the closing --- line
        # (substring-offset quirk); drop it so it never renders as a rule.
        body = re.sub(r"^\s*---\s*\n", "", body, count=1)
        meta: dict = {}
        if yaml_body.strip():
            try:
                loaded = fm.yaml_safe_load(yaml_body)
            except Exception:  # noqa: BLE001  # malformed FM must not abort an export
                loaded = None
            if isinstance(loaded, dict):
                meta = loaded
        title, header = _note_header(meta, body, src)
        titles[src] = title
        prepared_rel = included[src.resolve()]
        prepared_abs = project_dir / prepared_rel
        prepared_abs.parent.mkdir(parents=True, exist_ok=True)
        rewritten = rewrite_body(body, src.resolve(), prepared_abs, index, included, assets, stats)
        prepared_abs.write_text(header + rewritten, encoding="utf-8")

    title = root_title or (titles[sources[0]] if len(sources) == 1 else f"{preset} dossier")
    clean_title = _clean_qd_arg(title)
    link_lines = [
        f"- [{_clean_qd_arg(titles[src])}]"
        f"({Path(os.path.relpath(included[src.resolve()], project_dir)).as_posix()})"
        for src in sources
    ]
    if preset == "docs":
        # The docs template include unconditionally pulls _setup.qd and
        # _nav.qd from the project root (lib/qd/docs.qd); generate both,
        # following `quarkdown create --type docs` (wiki: document-types,
        # shared-setup). Theme lives in _setup.qd so every subdoc gets it.
        root_lines = [
            f".docname {{{clean_title}}}",
            ".include {docs}",
            "",
            f"# {clean_title}",
            "",
            *link_lines,
        ]
        (project_dir / "_setup.qd").write_text(
            f".theme {{{color}}} layout:{{{layout}}}\n\n"
            f".ifnot {{.docname::equals {{{clean_title}}}}}\n"
            f"    .htmloptions title:{{.docname | {clean_title}}}\n",
            encoding="utf-8",
        )
        (project_dir / "_nav.qd").write_text(
            f"###! {clean_title}\n\n" + "\n".join(link_lines) + "\n", encoding="utf-8"
        )
    else:
        # paged/plain templates carry no _setup/_nav and no .include {docs};
        # including docs here renders missing-file include errors into
        # every output page (measured on the Fertilizer dossier).
        root_lines = [
            f".docname {{{clean_title}}}",
            f".doctype {{{doctype}}}",
            f".theme {{{color}}} layout:{{{layout}}}",
            "",
            f"# {clean_title}",
            "",
            *link_lines,
        ]
    root_qd = project_dir / "main.qd"
    root_qd.write_text("\n".join(root_lines) + "\n", encoding="utf-8")
    return PreparedProject(root_qd, project_dir, sources, titles, stats)


def compile_project(prepared: PreparedProject, *, pdf: bool, out_dir: Path) -> tuple[int, str]:
    """Run quarkdown compile; return (rc, combined log tail)."""
    binary = shutil.which("quarkdown") or str(QUARKDOWN_FALLBACK)
    argv = [binary, "compile", str(prepared.root_qd), "-o", str(out_dir), "--clean"]
    if pdf:
        argv.append("--pdf")
    argv.append("--timeout=600")
    proc = subprocess.run(  # noqa: S603  # argv built from constants + prepared paths
        argv, capture_output=True, text=True, timeout=900, check=False
    )
    log = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, log[-4000:]


def _sector_sources(sector: str) -> list[Path]:
    sector_dir = COMPANIES_ROOT / sector
    if not sector_dir.is_dir():
        available = ", ".join(sorted(p.name for p in COMPANIES_ROOT.iterdir() if p.is_dir()))
        raise SystemExit(f"sector not found: {sector_dir}\navailable: {available}")
    return sorted(sector_dir.glob("*.md"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="preset", required=True)
    for name in ("company", "sector", "pack", "docs"):
        sp = sub.add_parser(name)
        sp.add_argument("--note", type=Path, help="company preset: the one vault note")
        sp.add_argument("--sector", help="sector preset/docs: Companies/<Sector> directory name")
        sp.add_argument(
            "--files", nargs="+", type=Path, help="pack/docs preset: explicit .md files"
        )
        sp.add_argument("--title", help="root document title (default: derived)")
        sp.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
        sp.add_argument("--no-compile", action="store_true", help="prepare only, do not compile")
        sp.add_argument("--no-pdf", action="store_true", help="compile HTML even for PDF presets")
    args = ap.parse_args(argv)

    if args.preset == "company":
        if not args.note:
            ap.error("company preset needs --note")
        sources = [args.note]
    elif args.files:
        sources = args.files
    elif args.sector:
        sources = _sector_sources(args.sector)
    else:
        ap.error(f"{args.preset} preset needs --note, --sector, or --files")
    for s in sources:
        if not s.is_file():
            print(f"error: source not found: {s}", file=sys.stderr)
            return 1

    _doctype, _color, _layout, preset_pdf = PRESETS[args.preset]
    pdf = preset_pdf and not args.no_pdf
    root_title = args.title
    if not root_title and args.preset == "sector" and args.sector:
        root_title = f"{args.sector.replace('_', ' ')} sector dossier"
    if not root_title and args.preset == "docs" and args.sector:
        root_title = f"{args.sector.replace('_', ' ')} sector docs"

    prepared = prepare_project(args.preset, sources, args.out_root, root_title=root_title)
    st = prepared.stats
    print(
        f"prepared {len(sources)} note(s) -> {prepared.project_dir}\n"
        f"  wikilinks: {st.wikilinks_resolved} resolved, {st.wikilinks_dead} dead, "
        f"{st.wikilinks_ambiguous} ambiguous, {st.wikilinks_not_included} not-in-export\n"
        f"  embeds: {st.embeds_resolved} resolved, {st.embeds_missing} missing; "
        f"function-call lines escaped: {st.fn_calls_escaped}"
    )
    if args.no_compile:
        print("  (--no-compile: project prepared, nothing compiled)")
        return 0

    out_dir = prepared.project_dir.parent / "out"
    rc, log = compile_project(prepared, pdf=pdf, out_dir=out_dir)
    unresolved = log.count("Cannot resolve")
    include_errors = log.count("Cannot call function include")
    print(
        f"quarkdown compile rc={rc} (unresolved-link log lines: {unresolved}, "
        f"include errors: {include_errors}) -> {out_dir}"
    )
    if include_errors:
        # Quarkdown logs include failures but still exits 0 — and renders
        # the error text into the output. Never ship that silently.
        print(log, file=sys.stderr)
        return 1
    if rc != 0:
        print(log, file=sys.stderr)
        return 1
    outputs = sorted(p for p in out_dir.rglob("*") if p.is_file())
    for p in outputs[:8]:
        print(f"  {p} ({p.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
