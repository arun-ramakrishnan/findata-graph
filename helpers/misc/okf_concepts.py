#!/usr/bin/env python3
"""Render the ontology rosters as OKF ``concept`` notes (prototype).

One Markdown note per registry value, grouped by scheme::

    memory/okf_concepts/edge_type/competes_with.md
    memory/okf_concepts/hyperedge_type/group.md
    memory/okf_concepts/event_type/acquisition.md
    memory/okf_concepts/concept_scheme/sector.md

The registries stay authoritative (``doc/design/ontology.md`` is the master
reference); this note set is a machine-readable OKF rendering for agents,
never a second source of truth. Drift is checked in both directions: every
registry value must have exactly one valid note, and no note may name a
value the registries no longer carry.

Dry-run by default (check); ``--apply`` emits and prunes stale notes::

    python3 helpers/misc/okf_concepts.py            # check memory/okf_concepts
    python3 helpers/misc/okf_concepts.py --apply    # emit + prune
    python3 helpers/misc/okf_concepts.py --out DIR --check

The concept frontmatter contract is ``doc/okf/frontmatter.concept.v1.json``.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core.frontmatter import render_frontmatter  # noqa: E402
from helpers.validators.frontmatter_schema import (  # noqa: E402
    parse_frontmatter,
    validate_frontmatter,
)

DEFAULT_OUT = _REPO_ROOT / "memory" / "okf_concepts"
PRODUCER = "helpers/misc/okf_concepts.py/v1"


@dataclass(frozen=True)
class ConceptSpec:
    """Where one registry value is declared and where it is realized."""

    source_ref: str
    mapped_store: tuple[str, ...] = ()


def concept_registry() -> dict[str, dict[str, ConceptSpec]]:
    """Scheme -> {concept: spec}, read from the code registries.

    Mirrors ``roster_registry_sources`` in static_checks: local imports keep
    the known import cycles (database_integrity_check <-> static_checks)
    from firing at module load.
    """
    from helpers.graph.hyperedge_types import HYPEREDGE_TYPES
    from helpers.misc.database_integrity_check import _KNOWN_EDGE_TYPES
    from helpers.misc.seed_concepts import _EXTRA_SCHEMES, _TAG_NAMESPACES
    from helpers.validators.static_checks import CANONICAL_EVENT_TYPES

    edge_spec = ConceptSpec(
        "helpers/misc/database_integrity_check.py::_KNOWN_EDGE_TYPES",
        ("graph_edges",),
    )
    hyper_spec = ConceptSpec(
        "helpers/graph/hyperedge_types.py::HYPEREDGE_TYPES",
        ("hyper_edges", "hyper_incidences"),
    )
    event_spec = ConceptSpec(
        "helpers/validators/static_checks.py::CANONICAL_EVENT_TYPES",
        ("events",),
    )
    tag_spec = ConceptSpec(
        "helpers/misc/seed_concepts.py::_TAG_NAMESPACES",
        ("concept_schemes", "concepts"),
    )
    extra_spec = ConceptSpec(
        "helpers/misc/seed_concepts.py::_EXTRA_SCHEMES",
        ("concept_schemes", "concepts"),
    )
    registry = {
        "edge_type": dict.fromkeys(_KNOWN_EDGE_TYPES, edge_spec),
        "hyperedge_type": dict.fromkeys(HYPEREDGE_TYPES, hyper_spec),
        "event_type": dict.fromkeys(CANONICAL_EVENT_TYPES, event_spec),
        "concept_scheme": {
            **dict.fromkeys(_TAG_NAMESPACES, tag_spec),
            **dict.fromkeys(_EXTRA_SCHEMES, extra_spec),
        },
    }
    return {scheme: dict(sorted(concepts.items())) for scheme, concepts in sorted(registry.items())}


def _title(concept: str) -> str:
    return " ".join(word.capitalize() for word in concept.split("_"))


def render_concept_note(
    scheme: str,
    concept: str,
    spec: ConceptSpec,
    *,
    note_date: str,
) -> str:
    """Render one concept note (frontmatter + deterministic body)."""
    title = _title(concept)
    frontmatter: dict = {
        "title": title,
        "type": "concept",
        "scheme": scheme,
        "concept": concept,
        "normalized_name": concept,
        "permalink": f"/concepts/{scheme}/{concept}",
        "tags": ["ontology/concept", f"scheme/{scheme}"],
        "created": note_date,
        "last_modified": note_date,
        "source_ref": spec.source_ref,
    }
    if spec.mapped_store:
        frontmatter["mapped_store"] = list(spec.mapped_store)
    body = (
        f"\n# {title}\n\n"
        f"Generated concept note for `{scheme}` / `{concept}`.\n\n"
        f"The authoritative registry is `{spec.source_ref}`; this note is a\n"
        "machine-readable OKF rendering, never a second source of truth.\n"
    )
    return render_frontmatter(frontmatter) + body


def note_path(out_dir: Path, scheme: str, concept: str) -> Path:
    return Path(out_dir) / scheme / f"{concept}.md"


def emit_concept_notes(out_dir: Path, *, note_date: str) -> list[Path]:
    """Write every concept note and prune stale ones; returns written paths."""
    out_dir = Path(out_dir)
    registry = concept_registry()
    written: list[Path] = []
    expected: set[Path] = set()
    for scheme, concepts in registry.items():
        for concept, spec in concepts.items():
            path = note_path(out_dir, scheme, concept)
            expected.add(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            text = render_concept_note(scheme, concept, spec, note_date=note_date)
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")
            written.append(path)
    for path in sorted(out_dir.rglob("*.md")):
        if path not in expected:
            path.unlink()
    return written


def check_concept_notes(out_dir: Path) -> list[str]:
    """Validate the emitted note set against the registries (both directions).

    An absent directory is a silent skip: the note set is operator-local
    (memory/ is gitignored), so a fresh clone has nothing to check.
    """
    out_dir = Path(out_dir)
    if not out_dir.is_dir():
        return []
    expected = {
        (scheme, concept) for scheme, concepts in concept_registry().items() for concept in concepts
    }
    failures: list[str] = []
    found: dict[tuple[object, object], Path] = {}
    for path in sorted(out_dir.rglob("*.md")):
        frontmatter = parse_frontmatter(path)
        if frontmatter is None:
            failures.append(f"{path}: missing or unparseable frontmatter")
            continue
        for violation in validate_frontmatter(frontmatter, "concept"):
            failures.append(f"{path}: {violation}")
        key = (frontmatter.get("scheme"), frontmatter.get("concept"))
        if key in found:
            failures.append(f"{path}: duplicate concept {key[0]}/{key[1]} (also {found[key]})")
            continue
        found[key] = path
        if key not in expected:
            failures.append(f"{path}: concept {key[0]}/{key[1]} not in the ontology registries")
    for scheme, concept in sorted(expected - set(found)):
        failures.append(
            f"{note_path(out_dir, scheme, concept)}: missing registry concept {scheme}/{concept}"
        )
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"concept-note directory (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="ISO date stamped into created/last_modified (default: today)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="emit + prune notes (default is a read-only check)",
    )
    args = parser.parse_args(argv)
    note_date = args.date or datetime.date.today().isoformat()
    if args.apply:
        written = emit_concept_notes(args.out, note_date=note_date)
        print(f"emitted {len(written)} concept notes under {args.out}")
        return 0
    failures = check_concept_notes(args.out)
    if failures:
        for failure in failures:
            print(failure)
        print(f"{len(failures)} concept-note violation(s) in {args.out}")
        return 1
    print(f"concept notes clean: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
