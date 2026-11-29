"""Tests for helpers/core/nl_term_catalog.py — the S4 semantic inventory.

A catalog row is only useful if the table it names exists and the term maps
to exactly one row. These tests pin both, plus the rule that the catalog is
an inventory (no routing, no SQL generation).
"""

from __future__ import annotations

from helpers.core import nl_term_catalog as catalog


class TestCatalog:
    def test_lookup_exact_and_unknown(self):
        term = catalog.lookup("q_revenue")
        assert term is not None
        assert term.family == "certified metric"
        assert term.column == "value_num"
        assert catalog.lookup("no-such-term") is None

    def test_every_term_has_a_table_and_owner(self):
        assert len(catalog.TERMS) > 30
        for term in catalog.TERMS:
            assert term.term and term.table and term.owner
            assert term.filter and term.grain

    def test_validate_against_snapshot_is_clean(self):
        assert catalog.validate() == []

    def test_enum_rows_cover_vocab_values(self):
        match = catalog.lookup("match_type")
        assert match is not None
        for value in ("exactMatch", "broadMatch", "closeMatch", "narrowMatch"):
            assert value in match.filter
