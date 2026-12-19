"""OKF concept-note prototype (helpers/misc/okf_concepts.py).

Contract: the emitted note set is a pure function of the ontology registries
(one note per registry value, deterministic bytes), validates against
doc/okf/frontmatter.concept.v1.json, and the drift check is two-directional
(missing and extra notes both fail).
"""

from __future__ import annotations

from pathlib import Path

from helpers.misc.okf_concepts import (
    check_concept_notes,
    concept_registry,
    emit_concept_notes,
    note_path,
)
from helpers.validators.frontmatter_schema import (
    parse_frontmatter,
    validate_frontmatter,
)

_NOTE_DATE = "2026-12-19"


def _emit(tmp_path: Path) -> Path:
    out = tmp_path / "okf_concepts"
    emit_concept_notes(out, note_date=_NOTE_DATE)
    return out


def test_registry_is_nonempty():
    registry = concept_registry()
    assert set(registry) == {
        "edge_type",
        "hyperedge_type",
        "event_type",
        "concept_scheme",
    }
    for scheme, concepts in registry.items():
        assert concepts, scheme
        for concept, spec in concepts.items():
            assert concept
            assert "::" in spec.source_ref
            assert isinstance(spec.mapped_store, tuple)


def test_emit_then_check_clean(tmp_path):
    out = _emit(tmp_path)
    assert check_concept_notes(out) == []


def test_note_count_ties_to_rosters(tmp_path):
    out = _emit(tmp_path)
    registry = concept_registry()
    expected = sum(len(concepts) for concepts in registry.values())
    assert len(list(out.rglob("*.md"))) == expected


def test_check_detects_missing(tmp_path):
    out = _emit(tmp_path)
    path = note_path(out, "edge_type", "competes_with")
    path.unlink()
    failures = check_concept_notes(out)
    assert any("missing registry concept edge_type/competes_with" in f for f in failures)


def test_check_detects_extra(tmp_path):
    out = _emit(tmp_path)
    bogus = out / "edge_type" / "not_a_real_edge.md"
    bogus.write_text(
        "---\n"
        "title: Not A Real Edge\n"
        "type: concept\n"
        "scheme: edge_type\n"
        "concept: not_a_real_edge\n"
        "normalized_name: not_a_real_edge\n"
        "permalink: /concepts/edge_type/not_a_real_edge\n"
        "tags: [ontology/concept, scheme/edge_type]\n"
        "created: 2026-12-19\n"
        "last_modified: 2026-12-19\n"
        "source_ref: test\n"
        "---\n\n# Not A Real Edge\n",
        encoding="utf-8",
    )
    failures = check_concept_notes(out)
    assert any("not in the ontology registries" in f for f in failures)


def test_check_detects_invalid_frontmatter(tmp_path):
    out = _emit(tmp_path)
    path = note_path(out, "edge_type", "competes_with")
    path.write_text("---\nfoo: bar\n---\n\n# broken\n", encoding="utf-8")
    failures = check_concept_notes(out)
    assert any("competes_with" in f for f in failures)
    assert any("missing registry concept edge_type/competes_with" in f for f in failures)


def test_emit_is_deterministic(tmp_path):
    first = _emit(tmp_path / "a")
    second = _emit(tmp_path / "b")
    files_first = sorted(p.relative_to(first) for p in first.rglob("*.md"))
    files_second = sorted(p.relative_to(second) for p in second.rglob("*.md"))
    assert files_first == files_second
    for rel in files_first:
        assert (first / rel).read_bytes() == (second / rel).read_bytes()


def test_emit_prunes_stale(tmp_path):
    out = _emit(tmp_path)
    stale = out / "edge_type" / "stale_concept.md"
    stale.write_text("---\nfoo: bar\n---\n", encoding="utf-8")
    emit_concept_notes(out, note_date=_NOTE_DATE)
    assert not stale.exists()


def test_notes_validate_against_schema(tmp_path):
    out = _emit(tmp_path)
    for path in sorted(out.rglob("*.md")):
        frontmatter = parse_frontmatter(path)
        assert frontmatter is not None, path
        assert validate_frontmatter(frontmatter, "concept") == [], path
