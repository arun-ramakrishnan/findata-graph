"""Pattern literal gates (pattern_literal_gates.md S1) — walker units,
engine-probed FOLD exactness, and gated-vs-ungated extraction parity.

The gate is a NECESSARY condition by construction (helpers/graph/pattern_gate.py
module docstring carries the soundness argument); these tests pin the
construction itself: what the tree walker derives, that the fold map is
exactly the engine's (?i) behavior, and that gates never change extraction
output — hermetically on synthetic notes, and live over findata/Companies.
"""

from __future__ import annotations

import re
from pathlib import Path
from string import ascii_letters

import pytest

from helpers.graph import extract_relations as ER
from helpers.graph.pattern_gate import FOLD, derive_gate, gate_blocked, gate_hay

REPO_ROOT = Path(__file__).resolve().parents[1]

IC = re.IGNORECASE


# --------------------------------------------------------------------------- #
# Tree walker: what a pattern's gate is                                        #
# --------------------------------------------------------------------------- #


def test_branch_union_and_second_group():
    # rated_by shape: {crisil, icra} AND {upgrade, ...} — a match takes ONE
    # alternative from each branch, so the group is the union.
    pat = re.compile(r"\b(CRISIL|ICRA)\s+(upgrade[sd]?|downgrade[sd]?|assign(?:ed|s)?)\b", IC)
    gate = derive_gate(pat)
    assert gate == (frozenset({"crisil", "icra"}), frozenset({"upgrade", "downgrade", "assign"}))
    hay = gate_hay("CRISIL downgrades the notes")
    assert not gate_blocked(gate, hay)
    assert gate_blocked(gate, gate_hay("Moody's downgrades the notes"))
    assert gate_blocked(gate, gate_hay("ICRA affirms the rating"))  # second group missing


def test_optional_span_contributes_nothing():
    pat = re.compile(r"acquired\s+(?:a\s+)?stake\s+(?:worth\s+)?in", IC)
    gate = derive_gate(pat)
    assert gate == (frozenset({"acquired"}), frozenset({"stake"}), frozenset({"in"}))
    assert not gate_blocked(gate, gate_hay("acquired a stake in"))


def test_optional_separator_not_fused_into_adjacent_literals():
    # Regression: the walker used to accumulate the run across an optional
    # REPEAT, gating `tie[-\s]?up` as the fused literal "tieup" — a substring
    # of NO match ("tie-up" != "tieup") — and wrongly blocked real matches.
    pat = re.compile(r"\btie[\-\s]?up(?:ped|ping)?\s+with\b", IC)
    gate = derive_gate(pat)
    assert gate == (frozenset({"tie"}), frozenset({"up"}), frozenset({"with"}))
    assert not gate_blocked(gate, gate_hay("The company announced a tie-up with RBI."))
    assert not gate_blocked(gate, gate_hay("they tie up with the bank"))
    assert gate_blocked(gate, gate_hay("an unrelated sentence about pricing"))
    # Same shape with the optional inside a letter run: colou?r splits the
    # run at the optional — {colo} (trailing lone "r" drops, MIN_LITERAL_LEN)
    # — so "color" stays reachable; the old fused "colour" blocked it.
    pat2 = re.compile(r"colou?r\s+coding\b", IC)
    gate2 = derive_gate(pat2)
    assert gate2 == (frozenset({"colo"}), frozenset({"coding"}))
    assert not gate_blocked(gate2, gate_hay("color coding on the walls"))
    assert not gate_blocked(gate2, gate_hay("colour coding on the walls"))


def test_terminal_flush_does_not_duplicate_last_group():
    """S10: nested flag-neutral subpatterns re-flush the same run; the
    duplicate {ab} burns a MAX_GROUPS slot. The `(ab)+c` fusion must stay."""
    for pattern in (r"((ab))c", r"(ab)+c"):
        assert derive_gate(re.compile(pattern, IC)) == (
            frozenset({"ab"}),
            frozenset({"abc"}),
        )


def test_case_sensitive_pattern_ungated():
    assert derive_gate(re.compile(r"Acquired")) is None


def test_flag_changed_subpattern_skips_contents():
    # (?-i:XYZ) has different case semantics: contents skipped, surrounding
    # literals still gated.
    pat = re.compile(r"supplier\s+(?-i:XYZ)\s+limited", IC)
    assert derive_gate(pat) == (frozenset({"supplier"}), frozenset({"limited"}))


def test_short_literals_dropped():
    # 'a' (len 1) is below MIN_LITERAL_LEN and never becomes a group.
    pat = re.compile(r"a\s+supplier\s+to", IC)
    assert derive_gate(pat) == (frozenset({"supplier"}), frozenset({"to"}))


def test_group_cap_three():
    # rating|credit-rating + verbs + by + CRISIL|ICRA proves four groups
    # positionally; the gate keeps at most MAX_GROUPS.
    pat = re.compile(
        r"\b(?:rating|credit\s+rating)\s+(?:upgrade|downgrade|revision|affirmation)"
        r"\s+(?:to\s+[A-Za-z+.\-]+\s+)?by\s+(CRISIL|ICRA)\b",
        IC,
    )
    gate = derive_gate(pat)
    assert gate is not None and len(gate) <= 3


def test_non_ascii_abort_leaves_no_stale_run():
    # REGRESSION (prototype trap): a literal after a non-ASCII literal must
    # NOT join the pre-abort run — the concatenation is not a contiguous
    # literal of the pattern, and gating on it would drop real matches.
    pat = re.compile(r"fooİbar-baz", IC)
    gate = derive_gate(pat)
    assert gate == (
        frozenset(
            {"foo"},
        ),
    )
    body = "A fooİbar-baz happened"
    hay = gate_hay(body)  # İ folds to i: "a fooibar-baz happened"
    assert not gate_blocked(gate, hay)
    assert re.search(pat, body)  # so the fall-through finditer does match


def test_gate_hay_exact_vs_engine():
    # For ASCII literals, `lit in gate_hay(body)` must equal the engine's
    # IGNORECASE search — including through the exotic folds and NOT through
    # ligatures. (Non-ASCII literals are outside the contract: the walker
    # aborts on them precisely because translate+lower is not equivalent
    # for them — e.g. the engine matches "ſk" case-insensitively but hay
    # holds "sk".) Bodies carry ſ (U+017F), K (U+212A Kelvin), İ/ı, ﬀ, ₹.
    bodies = [
        "Nairobi ſhipping K",
        "İzmir ısparta route",
        "an ﬀ ligature stays",
        "₹100 – ſK deal",
        "plain ASCII body",
    ]
    literals = ["sk", "ki", "izmir", "isparta", "ff", "plain ascii"]
    for body in bodies:
        hay = gate_hay(body)
        for lit in literals:
            assert (lit in hay) == bool(re.search(re.escape(lit), body, IC)), (body, lit)


def test_fold_map_is_exactly_the_engine():
    # Re-probe the running stdlib over every CASED non-ASCII codepoint (a
    # char can only (?i)-match an ASCII letter if it is cased): the set of
    # matching letters must be exactly {FOLD[cp].lower(), FOLD[cp].upper()}
    # for cp in FOLD and empty otherwise. (The uncased remainder was covered
    # by the one-off full-range probe, 2026-12-01.)
    for cp in range(0x80, 0x110000):
        ch = chr(cp)
        if ch.lower() == ch and ch.upper() == ch:
            continue
        matching = {letter for letter in ascii_letters if re.fullmatch(re.escape(letter), ch, IC)}
        if cp in FOLD:
            assert matching == {FOLD[cp].lower(), FOLD[cp].upper()}, (hex(cp), matching)
        else:
            assert not matching, (hex(cp), matching)


# --------------------------------------------------------------------------- #
# The live PATTERNS table's derived gates                                      #
# --------------------------------------------------------------------------- #


def test_pattern_gates_table_invariants():
    assert len(ER.PATTERN_GATES) == len(ER.PATTERNS)
    n_gated = 0
    for (pat, _et, _s, _d), gate in zip(ER.PATTERNS, ER.PATTERN_GATES, strict=True):
        if gate is None:
            assert not pat.flags & re.IGNORECASE  # only case-sensitive patterns are ungated
            continue
        n_gated += 1
        assert 1 <= len(gate) <= 3
        for grp in gate:
            assert grp
            for lit in grp:
                assert lit == lit.lower() and lit.isascii() and len(lit) >= 2
    assert n_gated == len(ER.PATTERNS) - 1  # the case-sensitive supplier_to variant


# --------------------------------------------------------------------------- #
# Extraction parity: gates change speed, never output                          #
# --------------------------------------------------------------------------- #

_NOTES = [
    # jv_with (three variants incl. the G1.1 synonym branch)
    "HDFC Bank ties up with Microsoft for cloud services.\n"
    "Infosys announces a joint venture between Infosys and Siemens.\n"
    "Tata Motors in partnership with Uber for EV fleet.\n",
    # acquired (forward + by/from reverse + acquisition of stake branch)
    "HDFC Bank acquired 51% stake in TinyTech for ₹100 cr.\n"
    "Small Bank acquired from Big Hold in a secondary sale.\n"
    "The acquisition of equity holding in AgriCo completed.\n",
    # subsidiary_of + competes_with + rated_by + regulated_by
    "AgriCo is a wholly owned subsidiary of Tata Sons.\n"
    "Infosys competes with peers like Wipro and HCL Tech.\n"
    "CRISIL upgraded the rating of AgriCo.\n"
    "SEBI has directed the company to refile papers.\n",
    # customer_of: weak first branch + strong post-branch literal
    "Its major customers include Railways and Defence.\n",
]


def _extract(content: str):
    resolver = ER.EntityResolver(
        [
            "HDFC Bank",
            "Microsoft",
            "Infosys",
            "Siemens",
            "Tata Motors",
            "Uber",
            "TinyTech",
            "Small Bank",
            "Big Hold",
            "AgriCo",
            "Tata Sons",
            "Wipro",
            "HCL Tech",
            "CRISIL",
            "SEBI",
            "Railways",
            "Defence",
        ],
    )
    return ER.extract_relations(
        content,
        edition_title="gate parity probe",
        newsletter_type="The_Chatter",
        resolver=resolver,
        doc_type="newsletter",
        return_groups=True,
    )


@pytest.mark.parametrize("content", _NOTES, ids=["jv", "acquired", "mixed", "customer_of"])
def test_extract_relations_gated_vs_ungated_synthetic(content, monkeypatch):
    gated = _extract(content)
    monkeypatch.setattr(ER, "PATTERN_GATES", [None] * len(ER.PATTERNS))
    assert _extract(content) == gated


# --------------------------------------------------------------------------- #
# Live: full Companies corpus A/B (the prototype's 0-mismatch run, standing)   #
# --------------------------------------------------------------------------- #


@pytest.mark.live
def test_live_companies_gated_parity(monkeypatch):
    """_extract_batch over findata/Companies: gates on == gates off."""
    companies = REPO_ROOT / "findata" / "Companies"
    if not companies.is_dir():
        pytest.skip("findata/Companies not present in this checkout")
    paths = sorted(str(p) for p in companies.rglob("*.md"))
    assert paths, "Companies corpus is empty"
    entity_names = [Path(p).stem.replace("_", " ") for p in paths]

    gated, _gated_stats = ER._extract_batch(paths, entity_names)
    monkeypatch.setattr(ER, "PATTERN_GATES", [None] * len(ER.PATTERNS))
    ungated, _ungated_stats = ER._extract_batch(paths, entity_names)
    assert gated == ungated
