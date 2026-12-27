#!/usr/bin/env python3
"""Canonical credit-rating scale parser (S3).

Pure functions, no I/O. Maps stored agency rating strings to two ordinal
scales:

- ``long_term``: AAA > AA+ > AA > AA- > A+ ... > C > D (22 notches)
- ``short_term``: A1+ > A1 > A2+ > A2 > A3+ > A3 > A4+ > A4 > D (9)

Agency prefixes (CRISIL, CARE, ICRA/[ICRA], IND, INDIA/INDRA typos,
BWR/BWRn, ACUITE, IVR, PP-MLD qualifiers), leading instrument descriptors
(Long Term / Short Term / Provisional / Government Support / Fixed
Deposit / Certificates of Deposit / IDR ...) and suffix outlooks are
stripped before matching the leading rating token. Anything that does not
match a known scale, plus withdrawn/non-credit/empty strings, lands in an
explicit unparsed bucket with a reason — never guessed to a notch.
"""

from __future__ import annotations

import re

# worst -> best; score = index + 1 (higher = stronger)
LONG_TERM_SCALE: tuple[str, ...] = (
    "D",
    "C",
    "CC",
    "CCC-",
    "CCC",
    "CCC+",
    "B-",
    "B",
    "B+",
    "BB-",
    "BB",
    "BB+",
    "BBB-",
    "BBB",
    "BBB+",
    "A-",
    "A",
    "A+",
    "AA-",
    "AA",
    "AA+",
    "AAA",
)
SHORT_TERM_SCALE: tuple[str, ...] = (
    "D",
    "A4",
    "A4+",
    "A3",
    "A3+",
    "A2",
    "A2+",
    "A1",
    "A1+",
)
LONG_TERM_SCORE: dict[str, int] = {r: i + 1 for i, r in enumerate(LONG_TERM_SCALE)}
SHORT_TERM_SCORE: dict[str, int] = {r: i + 1 for i, r in enumerate(SHORT_TERM_SCALE)}
SCORE_TO_RATING: dict[str, dict[int, str]] = {
    "long_term": {v: k for k, v in LONG_TERM_SCORE.items()},
    "short_term": {v: k for k, v in SHORT_TERM_SCORE.items()},
}

_PREFIX_WORDS = (
    # agency / rating-provider prefixes (longest first where overlapping)
    r"CRISIL",
    r"CARE\s*EDGE",
    r"CARE",
    r"\[ICRA\]|ICRA",
    r"INDIA\s+RATINGS",
    r"INFOMERICS(?:\s+VALUATION\s+AND\s+RATINGS)?",
    r"INDRA",
    r"INDIA",
    r"IND",
    r"BWRn?",
    r"ACUITE",
    r"ACUTE",
    r"IVR",
    # instrument/qualifier prefixes
    r"PP\s*-?\s*MLD",
    r"LONG\s*-?\s*TERM",
    r"SHORT\s*-?\s*TERM",
    r"MEDIUM\s*-?\s*TERM",
    r"PROVISIONAL",
    r"GOVERNMENT\s+SUPPORT",
    r"ISSUER",
    r"DEFAULT",
    r"RATINGS?",
    r"BANK\s+LOAN\s+FACILITIES",
    r"BANK\s+FACILITIES",
    r"FIXED\s+DEPOSIT",
    r"CERTIFICATES?\s+OF\s+DEPOSIT",
    r"IDR",
    r"TERM",
)
_PREFIX_RE = re.compile(
    r"^(?:(?:" + "|".join(_PREFIX_WORDS) + r")\b\s*[/\-:;.,]?\s*)", re.IGNORECASE
)
# glued forms where prefix touches the rating token (CRISILAA, INDAA, PPMLD[ICRA]AA)
_GLUED_PREFIX_RE = re.compile(
    r"^(?:(?:CRISIL|CARE|INDRA|INDIA|IND|BWRn?|ACUITE|ACUTE|IVR|\[ICRA\]|ICRA|PPMLD|PP-MLD))",
    re.IGNORECASE,
)
_LEAD_PUNCT_RE = re.compile(r"^[\s\-–—:;,.()\[\]'\"#/]+")
_PAREN_PREFIX_RE = re.compile(r"^\([^)]*\)\s*")
_SHORT_TOKEN_RE = re.compile(r"^(A[1-4]\+?)(?![A-Za-z0-9+\-])", re.IGNORECASE)
_LONG_TOKEN_RE = re.compile(
    r"^(AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|CCC[+-]?|CC|C|D)(?![A-Za-z0-9+\-])",
    re.IGNORECASE,
)
_WORD_MINUS_RE = re.compile(r"^(AAA|AA|A|BBB|BB|B|CCC|CC|C)\s+(PLUS|MINUS)\b", re.I)
_WORD_NUM_RE = re.compile(r"^A\s+(ONE|TWO|THREE|FOUR)\s*(PLUS|MINUS)?\b", re.I)
_SPACE_SIGN_RE = re.compile(r"^(A[1-4])\s+([+-])(?![A-Za-z0-9])", re.I)
_WITHDRAWN_RE = re.compile(r"WITHDRAW|\bWD(?=N\b|\b)", re.I)
_ESG_RE = re.compile(r"\bESG\b", re.I)
_NUMBER_WORDS = {"ONE": "1", "TWO": "2", "THREE": "3", "FOUR": "4"}


def _clean(raw: str) -> str:
    s = raw.strip()
    for _ in range(20):
        prev = s
        s = _PAREN_PREFIX_RE.sub("", s)
        s = _LEAD_PUNCT_RE.sub("", s)
        m = _PREFIX_RE.match(s)
        if m:
            s = s[m.end() :]
            continue
        m = _GLUED_PREFIX_RE.match(s)
        if m:
            s = s[m.end() :]
            continue
        # only strip a glued prefix when it leaves a plausible rating lead
        if s == prev:
            break
    return s.strip()


def _unparsed(raw: str | None, reason: str) -> dict:
    return {
        "raw": raw,
        "scale": None,
        "rating": None,
        "notch": None,
        "reason": reason,
    }


def parse_rating(raw: str | None) -> dict:  # noqa: C901  # ordinal scale parser over 22-notch + 9-notch grammars
    """Parse one stored rating string.

    Returns ``{"raw", "scale", "rating", "notch", "reason"}``. ``scale`` is
    ``"long_term"``/``"short_term"`` and ``rating``/``notch`` set when
    parsed; otherwise ``scale``/``rating``/``notch`` are None and
    ``reason`` names the unparsed bucket.
    """
    if raw is None or not str(raw).strip():
        return _unparsed(raw, "missing")
    txt = str(raw).strip()
    if _WITHDRAWN_RE.search(txt):
        return _unparsed(raw, "withdrawn")
    if _ESG_RE.search(txt):
        return _unparsed(raw, "non_credit_rating")
    if txt.upper() in {"-", "NA", "N/A", "N.A."}:
        return _unparsed(raw, "not_applicable")

    s = _clean(txt)
    # normalize word signs / word-number short-term ratings / spaced signs
    m = _WORD_MINUS_RE.match(s)
    if m:
        s = m.group(1) + ("+" if m.group(2).upper() == "PLUS" else "-") + s[m.end() :]
    m = _WORD_NUM_RE.match(s)
    if m and m.group(2):
        s = f"A{_NUMBER_WORDS[m.group(1).upper()]}{'+' if m.group(2).upper() == 'PLUS' else '-'}{s[m.end() :]}"
    m = _SPACE_SIGN_RE.match(s)
    if m:
        s = m.group(1) + m.group(2) + s[m.end() :]

    m = _SHORT_TOKEN_RE.match(s)
    if m:
        rating = m.group(1).upper()
        if rating in SHORT_TERM_SCORE:
            return {
                "raw": raw,
                "scale": "short_term",
                "rating": rating,
                "notch": SHORT_TERM_SCORE[rating],
                "reason": None,
            }
    m = _LONG_TOKEN_RE.match(s)
    if m:
        rating = m.group(1).upper()
        if rating in LONG_TERM_SCORE:
            return {
                "raw": raw,
                "scale": "long_term",
                "rating": rating,
                "notch": LONG_TERM_SCORE[rating],
                "reason": None,
            }
    if any(ch.isdigit() for ch in s[:2]) and s[:1].upper() in {"A", "F"}:
        return _unparsed(raw, "unrecognized_token")
    if not s:
        return _unparsed(raw, "no_rating_token")
    return _unparsed(raw, "no_rating_token")
