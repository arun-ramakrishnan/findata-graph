"""Quarkdown export preprocessor — hermetic unit tests (no binary needed).

Covers the proposal acceptance surface: frontmatter strip + header
injection, wikilink resolution by normalized_name/title/stem, dead and
ambiguous degradation, embed rewrite + missing-asset placeholder, and
the --no-compile prepare path end to end on a tiny tmp vault.
"""

from __future__ import annotations

from pathlib import Path

from helpers.misc import quarkdown_export as qe


def _note(path: Path, title: str, body: str, *, normalized: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    norm = normalized or title.replace(" ", "_")
    text = (
        "---\n"
        f"title: {title}\n"
        "type: company\n"
        f"normalized_name: {norm}\n"
        "permalink: /companies/x\n"
        "tags:\n"
        "- sector/metals\n"
        "---\n"
        f"# {title}\n\n{body}\n"
    )
    path.write_text(text, encoding="utf-8")
    return path


def _vault(tmp_path: Path):
    """Tiny repo-shaped tree: two included notes, one outsider, one dup title."""
    repo = tmp_path / "repo"
    vault = repo / "findata" / "Companies" / "Metals"
    (vault / "images").mkdir(parents=True)
    (vault / "images" / "chart.jpeg").write_bytes(b"\xff\xd8fake-jpeg")
    a = _note(
        vault / "Alpha_Steel.md",
        "Alpha Steel",
        "Peers: [[Beta_Pipes]] and [[Beta Pipes|Beta label]] and [[Ghost Co]].\n"
        "Chart: ![[images/chart.jpeg]] and ![[images/missing.jpeg]].\n"
        "See [[Beta Pipes#Key Figures]].\n"
        ".notacall {x} at line start\n"
        "```\n.code {kept}\n```\n",
    )
    b = _note(vault / "Beta_Pipes.md", "Beta Pipes", "Beta body. [[Alpha Steel]]\n")
    outsider = _note(
        repo / "findata" / "Companies" / "Energy" / "Gamma_Energy.md",
        "Gamma Energy",
        "Gamma body.\n",
    )
    dup1 = _note(vault / "Dup_One.md", "Dup Title", "one\n")
    dup2 = _note(repo / "findata" / "Companies" / "Energy" / "Dup_Two.md", "Dup Title", "two\n")
    # Alpha also links the outsider + the ambiguous dup (appended post-hoc)
    a.write_text(
        a.read_text(encoding="utf-8") + "Outsider: [[Gamma Energy]]. Dup: [[Dup Title]].\n",
        encoding="utf-8",
    )
    index = qe.build_vault_index(repo / "findata")
    return repo, index, [a, b], outsider, [dup1, dup2]


def _prepared_paths(project_dir: Path, sources: list[Path]) -> dict[Path, Path]:
    return {s.resolve(): project_dir / qe._prepared_rel(s) for s in sources}


def test_rewrite_resolves_all_link_forms(tmp_path, monkeypatch):
    repo, index, sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    monkeypatch.setattr(qe, "VAULT_ROOT", repo / "findata")
    included = _prepared_paths(tmp_path / "project", sources)
    assets = qe._AssetCopier(tmp_path / "project" / "assets")
    stats = qe.RewriteStats()
    body = (sources[0]).read_text(encoding="utf-8").split("---\n", 2)[2]
    out = qe.rewrite_body(
        body,
        sources[0].resolve(),
        included[sources[0].resolve()],
        index,
        included,
        assets,
        stats,
    )
    # normalized_name + title + label forms all resolve to the Beta subdoc
    assert out.count("Beta_Pipes.qd") == 3
    assert "[Beta label]" in out
    assert "[Beta Pipes](Beta_Pipes.qd#key-figures)" in out
    # dead / outsider / ambiguous degrade to plain labels, never links
    assert "[[Ghost Co]]" not in out and "Ghost Co" in out
    assert "[Gamma Energy]" not in out and "Gamma Energy" in out
    assert "Dup Title" in out and "Dup_Two.qd" not in out and "Dup_One.qd" not in out
    # embed resolved to a copied asset; missing embed is a placeholder
    assert "![](../" in out and "chart.jpeg" in out
    assert "missing image: missing.jpeg" in out
    # function-call-shaped line escaped, fenced twin untouched
    assert "\\.notacall {x}" in out
    assert "\n.code {kept}\n" in out
    assert stats.wikilinks_resolved == 3
    assert stats.wikilinks_dead == 1
    assert stats.wikilinks_ambiguous == 1
    assert stats.wikilinks_not_included == 1
    assert stats.embeds_resolved == 1 and stats.embeds_missing == 1
    assert stats.fn_calls_escaped == 1
    assert (tmp_path / "project" / "assets" / "chart.jpeg").is_file()


def test_prepare_project_end_to_end_no_compile(tmp_path, monkeypatch):
    repo, _index, sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    monkeypatch.setattr(qe, "VAULT_ROOT", repo / "findata")
    index = qe.build_vault_index(repo / "findata")
    prepared = qe.prepare_project(
        "sector", sources, tmp_path / "out", index=index, root_title="Metals dossier"
    )
    root = prepared.root_qd.read_text(encoding="utf-8")
    assert ".doctype {paged}" in root
    assert ".theme {paperwhite} layout:{latex}" in root
    # paged roots must NOT pull the docs template: it unconditionally
    # includes _setup.qd/_nav.qd, whose absence renders error text
    # into every page (Fertilizer dossier, measured 2026-12-31).
    assert ".include {docs}" not in root
    assert not (prepared.project_dir / "_setup.qd").exists()
    assert not (prepared.project_dir / "_nav.qd").exists()
    assert "- [Alpha Steel](src/findata/Companies/Metals/Alpha_Steel.qd)" in root
    assert "- [Beta Pipes](src/findata/Companies/Metals/Beta_Pipes.qd)" in root

    alpha = (prepared.project_dir / "src/findata/Companies/Metals/Alpha_Steel.qd").read_text(
        encoding="utf-8"
    )
    assert alpha.startswith(".docname {Alpha Steel}")
    assert ".dockeywords" in alpha and "sector/metals" in alpha
    assert "permalink:" not in alpha  # frontmatter stripped, no leakage
    assert "normalized_name:" not in alpha
    assert prepared.titles[sources[0]] == "Alpha Steel"
    # canonical sources untouched
    assert "permalink:" in sources[0].read_text(encoding="utf-8")


def test_prepare_docs_preset_generates_setup_and_nav(tmp_path, monkeypatch):
    repo, _index, sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    monkeypatch.setattr(qe, "VAULT_ROOT", repo / "findata")
    index = qe.build_vault_index(repo / "findata")
    prepared = qe.prepare_project(
        "docs", sources, tmp_path / "out", index=index, root_title="Metals docs"
    )
    root = prepared.root_qd.read_text(encoding="utf-8")
    assert ".include {docs}" in root
    assert ".doctype {docs}" not in root  # docs.qd sets it
    setup = (prepared.project_dir / "_setup.qd").read_text(encoding="utf-8")
    assert ".theme {galactic} layout:{hyperlegible}" in setup
    nav = (prepared.project_dir / "_nav.qd").read_text(encoding="utf-8")
    assert nav.startswith("###! Metals docs")
    assert "- [Alpha Steel](src/findata/Companies/Metals/Alpha_Steel.qd)" in nav
    assert "- [Beta Pipes](src/findata/Companies/Metals/Beta_Pipes.qd)" in nav


def test_header_title_fallback_and_brace_scrub():
    title, header = qe._note_header({}, "# Heading {One}\n\nbody", Path("x_y.md"))
    assert title == "Heading {One}"
    assert ".docname {Heading One}" in header


def test_md_link_rewrite(tmp_path, monkeypatch):
    repo, index, sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    monkeypatch.setattr(qe, "VAULT_ROOT", repo / "findata")
    included = _prepared_paths(tmp_path / "project", sources)
    stats = qe.RewriteStats()
    body = (
        "[Beta](Beta_Pipes.md) [Web](https://example.com/x.md) "
        "[Out](../Energy/Gamma_Energy.md) [Anchor](#local)\n"
    )
    out = qe.rewrite_body(
        body,
        sources[0].resolve(),
        included[sources[0].resolve()],
        index,
        included,
        qe._AssetCopier(tmp_path / "assets"),
        stats,
    )
    assert "[Beta](Beta_Pipes.qd)" in out
    assert "[Web](https://example.com/x.md)" in out
    assert "[Out]" not in out and "Out" in out  # out-of-export md link degrades
    assert "[Anchor](#local)" in out


def _fake_report() -> dict:
    return {
        "target": "Alpha Steel",
        "ticker": "ALPHA.NS",
        "rosters": {
            "family": [
                {
                    "label": "AlphaFam",
                    "members": [{"name": "Alpha Steel"}, {"name": "Beta Pipes"}],
                }
            ],
            "ownership": {
                "apexes": ["Alpha Steel"],
                "members": [
                    {"name": "Alpha Steel", "depth": 0, "ticker": "ALPHA.NS"},
                    {"name": "Beta Pipes", "depth": 1, "ticker": "BETA.NS"},
                    {"name": "Deep Subsidiary", "depth": 3, "ticker": "DEEP.NS"},
                    {"name": "Gamma Energy", "depth": 1},
                ],
            },
            "disclosed": {"members": [{"name": "Alpha Steel"}, {"name": "Beta Pipes"}]},
        },
    }


def test_manifest_bounds_depth_and_joins_notes(tmp_path, monkeypatch):
    repo, index, _sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    man = qe.manifest_from_report(_fake_report(), index, max_depth=1)
    assert man["counts"] == {"family": 2, "ownership": 4, "disclosed": 2}
    names = [m["name"] for m in man["members"]]
    assert names == ["Alpha Steel", "Beta Pipes", "Gamma Energy"]
    by_name = {m["name"]: m for m in man["members"]}
    assert by_name["Alpha Steel"]["note"].endswith("Alpha_Steel.md")
    assert by_name["Beta Pipes"]["note"].endswith("Beta_Pipes.md")
    assert by_name["Beta Pipes"]["listed"] is True
    assert by_name["Gamma Energy"]["note"] is not None
    assert man["roster_only"] == []


def test_manifest_listed_and_notes_only(tmp_path, monkeypatch):
    repo, index, _sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    report = _fake_report()
    report["rosters"]["ownership"]["members"][3] = {"name": "Shell Co", "depth": 1}
    man = qe.manifest_from_report(report, index, max_depth=1, listed_only=True)
    assert [m["name"] for m in man["members"]] == ["Alpha Steel", "Beta Pipes"]
    man2 = qe.manifest_from_report(report, index, max_depth=1, notes_only=True)
    assert "Shell Co" not in {m["name"] for m in man2["members"]}
    assert man2["roster_only"] == ["Shell Co"]
    man3 = qe.manifest_from_report(report, index, max_depth=1)
    assert man3["roster_only"] == ["Shell Co"]


def test_prepare_group_roster_section(tmp_path, monkeypatch):
    repo, _index, sources, _outsider, _dups = _vault(tmp_path)
    monkeypatch.setattr(qe, "REPO_ROOT", repo)
    monkeypatch.setattr(qe, "VAULT_ROOT", repo / "findata")
    index = qe.build_vault_index(repo / "findata")
    prepared = qe.prepare_project(
        "group",
        sources,
        tmp_path / "out",
        index=index,
        root_title="Alpha group dossier",
        roster_only=["Shell Co"],
    )
    root = prepared.root_qd.read_text(encoding="utf-8")
    assert ".doctype {paged}" in root
    assert "## Roster — no vault note" in root
    assert "- Shell Co" in root
