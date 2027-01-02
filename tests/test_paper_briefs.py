"""Tests for paper brief generation (S4)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json

OUT = ROOT / "findata" / "References" / "Papers"
SCHEMA = ROOT / "doc" / "okf" / "frontmatter.paper.v1.json"


def test_one_note_per_paper():
    papers_count = 22
    notes = sorted(OUT.glob("*.md"))
    assert len(notes) == papers_count, f"expected {papers_count} notes, got {len(notes)}"


def test_frontmatter_validates():
    try:
        import jsonschema
    except ImportError:
        return
    schema = json.loads(SCHEMA.read_text())
    from helpers.validators.frontmatter_schema import parse_frontmatter

    for p in sorted(OUT.glob("*.md")):
        fm = parse_frontmatter(p)
        assert fm is not None, f"no frontmatter in {p.name}"
        jsonschema.validate(fm, schema)


def test_no_dead_wikilinks():
    for p in sorted(OUT.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        # no [[...]] wikilinks emitted
        assert "[[" not in text, f"wikilink found in {p.name}"


def test_regenerate_byte_stable(tmp_path):
    import subprocess

    # snapshot one file
    sample = sorted(OUT.glob("*.md"))[0]
    import os

    env = dict(os.environ)
    env["PAPER_BRIEFS_STAMP"] = "2027-01-01T00:00:00+00:00"
    subprocess.run(
        [sys.executable, str(ROOT / "helpers" / "misc" / "paper_briefs.py"), "--apply"],
        check=True,
        cwd=str(ROOT),
        env=env,
    )
    first = sample.read_text(encoding="utf-8")
    subprocess.run(
        [sys.executable, str(ROOT / "helpers" / "misc" / "paper_briefs.py"), "--apply"],
        check=True,
        cwd=str(ROOT),
        env=env,
    )
    second = sample.read_text(encoding="utf-8")
    assert first == second
