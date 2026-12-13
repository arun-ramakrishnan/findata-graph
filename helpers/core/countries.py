#!/usr/bin/env python3
"""Country vocabulary + ticker→home-market / venue classification.

Single source for the geography vocabulary shared by derive_countries
(entities + home_country / listed_in edges), geo_converge (note
convergence), sync_tags (company geography whitelist), verify_notes
(known-good tag values), and parse_newsletter (tag seeding at note
creation). A value enters the vocabulary only via a ticker mapping or an
audited ADR/OTC override — which is why the module is the home_country
target set by construction.

Two layers off one signal (the exchange ticker suffix):

* ``home_country`` / geography:<value> — the HOME market (primary listing
  country), not the ADR venue. Sector notes are exempt — their
  geography/* tags describe COVERAGE and may legitimately say global
  (C2 scope: company notes only).
* ``listed_in`` — the VENUE: company -> exchange entity
  (:data:`TICKER_SUFFIX_TO_EXCHANGE`), reworked 2026-12-04 from the old
  company -> country reading (operator ruling: a listing is on an
  exchange; the country is a property of that exchange).
"""

from __future__ import annotations

# Exchange-suffix -> home market. Closed map: a dotted ticker whose suffix
# is absent here is NEVER guessed (worklisted, reason unmapped_suffix).
TICKER_SUFFIX_TO_COUNTRY: dict[str, str] = {
    ".NS": "india",
    ".BO": "india",
    ".NSE": "india",
    ".BSE": "india",
    ".KS": "south_korea",
    ".KQ": "south_korea",
    ".SG": "singapore",
    ".PA": "france",
    ".TW": "taiwan",
    ".MI": "italy",
    ".HK": "hong_kong",
    ".SS": "china",
    ".SR": "saudi_arabia",
    # 2026-12-04 (ticker/exchange normalisation S2): the dotted suffixes
    # live in the store that were still worklisted as unmapped — each one
    # names a single national venue, so the home market is not a guess.
    ".TO": "canada",
    ".L": "uk",
    ".SW": "switzerland",
    ".BK": "thailand",
    ".SI": "singapore",
    ".VN": "vietnam",
    ".AS": "netherlands",
    ".CO": "denmark",
    ".SZ": "china",
    ".T": "japan",
    ".HE": "finland",
    ".DE": "germany",
}

# Exchange-suffix -> venue. The target set of listed_in edges (company ->
# exchange, entity_type='exchange'). Keys are exactly the country map's:
# every mapped suffix names one venue. A venue row is named after the
# exchange itself, never its operating company — "National Stock
# Exchange" / "Bombay Stock Exchange" / "Euronext Paris" sit beside the
# listed operators NSE / BSE / Euronext, which stay companies.
TICKER_SUFFIX_TO_EXCHANGE: dict[str, str] = {
    ".NS": "National Stock Exchange",
    ".NSE": "National Stock Exchange",
    ".BO": "Bombay Stock Exchange",
    ".BSE": "Bombay Stock Exchange",
    ".T": "Tokyo Stock Exchange",
    ".HK": "Hong Kong Stock Exchange",
    ".SS": "Shanghai Stock Exchange",
    ".SZ": "Shenzhen Stock Exchange",
    ".KS": "Korea Exchange",
    ".KQ": "KOSDAQ",
    ".SG": "Singapore Exchange",
    ".SI": "Singapore Exchange",
    ".PA": "Euronext Paris",
    ".AS": "Euronext Amsterdam",
    ".MI": "Borsa Italiana",
    ".DE": "Xetra",
    ".L": "London Stock Exchange",
    ".TO": "Toronto Stock Exchange",
    ".SW": "SIX Swiss Exchange",
    ".CO": "Nasdaq Copenhagen",
    ".HE": "Nasdaq Helsinki",
    ".SR": "Saudi Exchange",
    ".TW": "Taiwan Stock Exchange",
    ".BK": "Stock Exchange of Thailand",
    ".VN": "Ho Chi Minh Stock Exchange",
}
assert set(TICKER_SUFFIX_TO_EXCHANGE) == set(TICKER_SUFFIX_TO_COUNTRY)  # noqa: S101  # module-import invariant, not runtime input validation

# Exchange-master codes -> venue entity name. The master says WHICH venue a
# plain (dotless) US symbol trades on; the map stays closed like the suffix
# map: an unlisted code is worklisted, never guessed. Only codes vouched for
# by a master row (and reviewed) live here.
MASTER_EXCHANGE_NAMES: dict[str, str] = {
    "NASDAQ": "Nasdaq",
    "NYSE": "New York Stock Exchange",
    "NYSEAMER": "NYSE American",
}
MASTER_EXCHANGE_COUNTRIES: dict[str, str] = {
    "NASDAQ": "usa",
    "NYSE": "usa",
    "NYSEAMER": "usa",
}
# Instrument-type suffixes: a warrant / unit / rights series of the SAME
# company, not a venue or a country. Resolved through the base symbol.
INSTRUMENT_SUFFIXES = frozenset({".W", ".U", ".R"})

# Plain (dotless) symbols default to the US listing — EXCEPT the audited
# foreign ADR/OTC lines, whose home market is elsewhere (2026-09-09 audit
# of all 64 plain symbols in the DB; Yahoo ADR/OTC names — mostly the
# 5-letter -Y/-F endings — are OTC lines of foreign primary listings).
# Adding a symbol here is a curation decision; the ticker trail lands in
# edge properties so every assignment is auditable after the fact.
PLAIN_TICKER_OVERRIDES: dict[str, str] = {
    "AZN": "uk",
    "BABA": "china",
    "BIDU": "china",
    "BIRK": "austria",
    "DEO": "uk",
    "GSK": "uk",
    "HCMLY": "switzerland",
    "HKHHY": "netherlands",
    "HLN": "uk",
    "INVZ": "israel",
    "JTEKY": "japan",
    "KUBTY": "japan",
    "NVS": "switzerland",
    "PUK": "uk",
    "SCBFF": "uk",
    "SFFYF": "netherlands",
    "SLF": "canada",
    "SNY": "france",
    "SZKMY": "japan",
    "TTE": "france",
    "UL": "uk",
    "VFS": "vietnam",
    "VLVLY": "sweden",
}

# The full country vocabulary: every value the ticker mapper can emit.
# This is the whitelist sync_tags enforces for company geography/* tags
# and the target set of home_country edges.

# Every venue the suffix map can emit: the listed_in target set.
EXCHANGE_VOCABULARY = frozenset(TICKER_SUFFIX_TO_EXCHANGE.values()) | frozenset(
    MASTER_EXCHANGE_NAMES.values()
)
COUNTRY_VOCABULARY = (
    frozenset(TICKER_SUFFIX_TO_COUNTRY.values())
    | frozenset(PLAIN_TICKER_OVERRIDES.values())
    | {"usa"}
)

# Company-note geography tag values that are NOT countries, and their
# convergence fate (geo_converge C2):
#   * regional qualifiers fold into india (they were only ever applied to
#     India-focused companies in this corpus);
#   * vague scope values are dropped outright (the geography key is a
#     single-valued home market; multi-market is a listed_in question).
# Sector notes never carry these (measured 2026-09-09) and keep their
# coverage-style geography/india + geography/global tags untouched.
REGIONAL_TO_INDIA = frozenset({"domestic_focused", "pan_india", "north_india", "west_india"})
DROPPED_GEOGRAPHY_VALUES = frozenset({"global", "international", "south_asia"})


def classify_ticker(ticker: str | None) -> tuple[str | None, str]:
    """(country | None, via) for one ticker symbol.

    via is one of 'suffix:<suf>' | 'plain:override' | 'plain:default' |
    'no_ticker' | 'unmapped_suffix' — recorded in edge properties so the
    assignment trail is auditable after the fact.
    """
    t = (ticker or "").strip()
    if not t:
        return None, "no_ticker"
    if "." in t:
        suffix = t[t.rfind(".") :].upper()
        country = TICKER_SUFFIX_TO_COUNTRY.get(suffix)
        if country:
            return country, f"suffix:{suffix}"
        return None, "unmapped_suffix"
    country = PLAIN_TICKER_OVERRIDES.get(t.upper())
    if country:
        return country, "plain:override"
    return "usa", "plain:default"


def classify_venue(ticker: str | None) -> tuple[str | None, str]:
    """(exchange | None, via) for one ticker symbol — the listed_in target.

    via is ``suffix:<suf>`` when the suffix names a venue, else
    ``no_ticker`` / ``plain_ticker`` / ``unmapped_suffix``. A plain
    (dotless) symbol trades in the US but the ticker alone does not say
    WHICH venue — never guessed; the listing row is the place for that.
    """
    t = (ticker or "").strip()
    if not t:
        return None, "no_ticker"
    if "." not in t:
        return None, "plain_ticker"
    suffix = t[t.rfind(".") :].upper()
    venue = TICKER_SUFFIX_TO_EXCHANGE.get(suffix)
    if venue:
        return venue, f"suffix:{suffix}"
    return None, "unmapped_suffix"
