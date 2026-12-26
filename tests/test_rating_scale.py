"""Unit tests for helpers/research/rating_scale.py (S3)."""

from helpers.research.rating_scale import (
    LONG_TERM_SCALE,
    LONG_TERM_SCORE,
    SHORT_TERM_SCALE,
    SHORT_TERM_SCORE,
    parse_rating,
)


def test_long_term_scale_is_strictly_ordered_best_to_worst():
    assert len(LONG_TERM_SCALE) == 22
    scores = [LONG_TERM_SCORE[r] for r in reversed(LONG_TERM_SCALE)]
    assert scores == sorted(scores, reverse=True)
    assert (
        LONG_TERM_SCORE["AAA"]
        > LONG_TERM_SCORE["AA+"]
        > LONG_TERM_SCORE["AA"]
        > LONG_TERM_SCORE["D"]
    )


def test_short_term_scale_is_separate_and_ordered():
    assert SHORT_TERM_SCALE[-1] == "A1+"
    assert SHORT_TERM_SCORE["A1+"] > SHORT_TERM_SCORE["A1"] > SHORT_TERM_SCORE["A2+"]
    assert SHORT_TERM_SCORE["A2+"] > SHORT_TERM_SCORE["A2"] > SHORT_TERM_SCORE["A3+"]
    assert SHORT_TERM_SCORE["A3+"] > SHORT_TERM_SCORE["A3"] > SHORT_TERM_SCORE["A4+"]
    assert SHORT_TERM_SCORE["A4+"] > SHORT_TERM_SCORE["A4"] > SHORT_TERM_SCORE["D"]


def test_every_agency_prefix_variant_and_descriptor():
    cases = [
        ("CRISIL AA+", "long_term", "AA+"),
        ("CRISIL AAA", "long_term", "AAA"),
        ("CrisilAAA", "long_term", "AAA"),
        ("CRISILAA-/Stable", "long_term", "AA-"),
        ("CRISIL AA+ (CE)", "long_term", "AA+"),
        ("CARE AA Minus", "long_term", "AA-"),
        ("CARE AA+", "long_term", "AA+"),
        ("CARE A THREE PLUS", "short_term", "A3+"),
        ("Care A+", "long_term", "A+"),
        ("CARE A-", "long_term", "A-"),
        ("CARE AAA(CE)", "long_term", "AAA"),
        ("[ICRA] AAA", "long_term", "AAA"),
        ("ICRA AA+", "long_term", "AA+"),
        ("[ICRA]A1+", "short_term", "A1+"),
        ("IND AA", "long_term", "AA"),
        ("IND/A+", "long_term", "A+"),
        ("INDAA", "long_term", "AA"),
        ("INDAAA", "long_term", "AAA"),
        ("INDIA AAA", "long_term", "AAA"),
        ("INDRA AAA", "long_term", "AAA"),
        ("BWR AA+", "long_term", "AA+"),
        ("BWRnBBB-/Negative", "long_term", "BBB-"),
        ("ACUITE A-", "long_term", "A-"),
        ("Acuite AA-", "long_term", "AA-"),
        ("ACUITE PP-MLD BBB+", "long_term", "BBB+"),
        ("ACUITE  PP-MLD  A", "long_term", "A"),
        ("ACUITE A1 +", "short_term", "A1+"),
        ("IVR AA+", "long_term", "AA+"),
        ("IVR/AA", "long_term", "AA"),
        ("IVR A1+", "short_term", "A1+"),
        ("PP-MLD AAA", "long_term", "AAA"),
        ("PPMLD [ICRA] AA", "long_term", "AA"),
        ("CARE PP MLD A-", "long_term", "A-"),
        ("Provisional IND AAA", "long_term", "AAA"),
        ("Long Term Issuer Default Ratings (xgs) B+(xgs)", "long_term", "B+"),
        ("Long Term Care A-", "long_term", "A-"),
        ("Long Term IDR BBB-", "long_term", "BBB-"),
        ("Government Support bbb-", "long_term", "BBB-"),
        ("Fixed Deposit -BBB-", "long_term", "BBB-"),
        ("Certificates of Deposit -A3", "short_term", "A3"),
        ("Long Term Rating- CRISIL AA-/Stable", "long_term", "AA-"),
        ("Short Term Rating- CRISIL A1+/Stable", "short_term", "A1+"),
        ("A Positive", "long_term", "A"),
        ("A-(CE)#/Stable", "long_term", "A-"),
        ("IND AA-/Stable/IND A1+", "long_term", "AA-"),
        ("AAA (Stable)/[ICRA]A1+; Assigned", "long_term", "AAA"),
        ("Long term  CRISIL A and Short term CRISIL A1", "long_term", "A"),
    ]
    for raw, scale, rating in cases:
        got = parse_rating(raw)
        assert (got["scale"], got["rating"]) == (scale, rating), raw
        assert got["notch"] == (
            LONG_TERM_SCORE[rating] if scale == "long_term" else SHORT_TERM_SCORE[rating]
        ), raw
        assert got["reason"] is None
        assert got["raw"] == raw


def test_short_term_scale_covers_every_a_level():
    expected = {
        "A1+": SHORT_TERM_SCORE["A1+"],
        "A1": SHORT_TERM_SCORE["A1"],
        "A2+": SHORT_TERM_SCORE["A2+"],
        "A2": SHORT_TERM_SCORE["A2"],
        "A3+": SHORT_TERM_SCORE["A3+"],
        "A3": SHORT_TERM_SCORE["A3"],
        "A4+": SHORT_TERM_SCORE["A4+"],
        "A4": SHORT_TERM_SCORE["A4"],
    }
    for sym, notch in expected.items():
        got = parse_rating(f"CARE {sym}")
        assert (got["scale"], got["rating"], got["notch"]) == ("short_term", sym, notch)
        assert parse_rating(f"CRISIL {sym}")["rating"] == sym
        assert parse_rating(f"[ICRA]{sym}")["rating"] == sym


def test_unparsed_buckets_never_guess_a_notch():
    cases = {
        None: "missing",
        "": "missing",
        "-": "not_applicable",
        "NA": "not_applicable",
        "Withdrawn": "withdrawn",
        "WD": "withdrawn",
        "WDn(Paid innfull)": "withdrawn",
        "AAA Withdrawn": "withdrawn",
        "Rating withdrawn upon maturity of instrument": "withdrawn",
        "[ICRA] AAA (Stable); nWithdrawn": "withdrawn",
        "Crisil ESG 62": "non_credit_rating",
        "Crisil Core ESG 66": "non_credit_rating",
        "CareEdge - ESG 1+": "non_credit_rating",
        "Long Term Rating": "no_rating_token",
        "Bank loannfacilities": "no_rating_token",
        "Short Term Bank Loan Facilities": "no_rating_token",
        "Issuer Rating": "no_rating_token",
        "CARE AA+n(Double A Plus)": "no_rating_token",
        "Short Term IDR F3": "unrecognized_token",
        "Viability b+": "no_rating_token",
        "IND AA+t": "no_rating_token",
    }
    for raw, reason in cases.items():
        got = parse_rating(raw)
        assert got["scale"] is None, raw
        assert got["rating"] is None, raw
        assert got["notch"] is None, raw
        assert got["reason"] == reason, raw
