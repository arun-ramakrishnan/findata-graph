#!/usr/bin/env python3
"""Semantic term catalog — an inventory of what the certified bank can mean.

S4 of ``doc/improvements/archive/tooling/nl_to_sql_certified_attributes.md``. This
is a *doc/registry*, not a router or SQL generator: each row names a term,
the real table/column/filter/grain that backs it, and who certifies it. It
does not widen the router (``helpers/misc/answerability_router.py``) or add
bank entries — those still require operator-attested pins.

The companion doc is ``doc/reference/nl_term_catalog.md``. ``validate()``
checks that every table named here exists in the committed snapshot, so a
stale catalog fails loudly instead of pointing at a dropped view.
"""

from __future__ import annotations

from dataclasses import dataclass

from helpers.core import vocab
from helpers.core.sql_attributes import ATTRIBUTES


@dataclass(frozen=True)
class Term:
    term: str
    family: str
    table: str
    column: str
    filter: str
    grain: str
    owner: str


def _enum_terms() -> list[Term]:
    sources = (
        ("match_type", "concept_mappings", "match_type", "ontology-governance #244c"),
        ("identifier_type", "entity_identifiers", "identifier_type", "ontology-governance #244c"),
        ("resolution_status", "entity_resolution_status", "status", "ontology-governance #244c"),
        ("terminal_ticker_status", "entity_ticker_status", "status", "ontology-governance #244c"),
        ("source_tier", "company_metrics", "source_tier", "ontology-governance #244c"),
        ("concept_status", "concepts", "status", "ontology-governance #244c"),
    )
    attrs = (
        ("match_type", "MATCH_TYPE_VALUES"),
        ("identifier_type", "IDENTIFIER_TYPE_VALUES"),
        ("resolution_status", "RESOLUTION_STATUS_VALUES"),
        ("terminal_ticker_status", "TERMINAL_TICKER_STATUS_VALUES"),
        ("source_tier", "SOURCE_TIER_VALUES"),
        ("concept_status", "CONCEPT_STATUS_VALUES"),
    )
    terms: list[Term] = []
    for (family, table, column, owner), (_family, const) in zip(sources, attrs):
        values = getattr(vocab, const)
        terms.append(
            Term(
                term=family,
                family="CHECK enum",
                table=table,
                column=column,
                filter=f"{column} IN ({vocab.sql_in(values)})",
                grain="one row per stored value",
                owner=owner,
            )
        )
    return terms


CERTIFIED_METRICS = (
    "q_revenue",
    "q_ebitda",
    "q_basic_eps",
    "q_pat",
    "q_ebit",
    "q_pbt",
    "q_depreciation",
    "q_diluted_eps",
    "market_capitalization",
)


def _metric_terms() -> list[Term]:
    return [
        Term(
            term=label,
            family="certified metric",
            table="company_metrics",
            column="value_num",
            filter=f"metric_label = '{label}'",
            grain="one row per (entity, metric_label, period, consolidated) — latest filing (ruling A1/B1)",
            owner="reporting lane (operator attests pins)",
        )
        for label in CERTIFIED_METRICS
    ]


def _entity_type_terms() -> list[Term]:
    return [
        Term(
            term=f"entity_type:{name}",
            family="entity type",
            table="entities",
            column="entity_type",
            filter=f"entity_type = '{name}'",
            grain="one row per entity",
            owner="ontology doc §2.6 (documented roster)",
        )
        for name in (
            "company",
            "country",
            "edition",
            "index",
            "institution",
            "person",
            "sector",
            "sub_sector",
            "super_sector",
            "theme",
        )
    ]


def _attribute_terms() -> list[Term]:
    return [
        Term(
            term=attr.name,
            family="certified SQL attribute",
            table=f"<installed macro> {attr.signature}",
            column=attr.kind,
            filter="; ".join(attr.params) or "(none)",
            grain="read-only SELECT over the store's existing tables",
            owner="NL-to-SQL proposal S2 (this module's registry)",
        )
        for attr in ATTRIBUTES
    ]


TERMS: tuple[Term, ...] = tuple(
    _enum_terms() + _metric_terms() + _entity_type_terms() + _attribute_terms()
)


def lookup(term: str) -> Term | None:
    """Exact term lookup; unknown terms are None (no guessing)."""
    return next((t for t in TERMS if t.term == term), None)


def validate() -> list[str]:
    """Return terms whose real table is absent from the snapshot.

    Attribute terms are macro names, not tables; they validate against the
    registry they were built from. Everything else names a snapshot view.
    """
    from helpers.misc.answerability_probe import connect_snapshots  # noqa: PLC0415

    con = connect_snapshots()
    try:
        tables = {row[0].removeprefix("sqlite__") for row in con.execute("SHOW TABLES").fetchall()}
    finally:
        con.close()
    missing: list[str] = []
    for t in TERMS:
        if t.family == "certified SQL attribute":
            if lookup(t.term) is None:
                missing.append(t.term)
        elif t.table not in tables:
            missing.append(f"{t.term} ({t.table})")
    return missing
