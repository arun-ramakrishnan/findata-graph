#!/usr/bin/env python3
"""Derive the ``quotes`` + ``company_metrics`` tables — the concall-body
capture layer that ``parse_newsletter.py`` defers to a manual Stage 4.

THE GAP
-------
``parse_newsletter.py:extract_companies`` reads only each company's section
*heading* line (`## Marico Ltd. | Large Cap | FMCG`). The entire concall body
— paraphrase bullets, verbatim quotes, ``— Name, Title`` attributions,
₹/%/bps figures — is never parsed. Stage 4 (``emit_worklist``) emits a
``{name, section_line}`` JSON pointer and defers all insight extraction to a
human/agent ("lift 3-5 bullets + 1 quote"). Result: only ~23% of company
notes carry any newsletter-derived content. This module is the deterministic
first pass that closes that gap.

WHAT IT CAPTURES
----------------
Two tables, one shared concall segmenter:

  * ``quotes`` — every verbatim executive quote with its speaker name + title
    + the paraphrase that preceded it. Speakers are plain string attributes
    (NOT entities) — this honors the D6 deferral (free-text rosters aren't
    structured enough for first-class person nodes); a quote row is the
    cheaper attribution carrier.
  * ``company_metrics`` — financial magnitudes (₹X crore / X% / X bps /
    $X bn / X GW) with verbatim provenance + best-effort ``metric_label``.
    The narrow capture arm of D1 (deferred full metrics layer); the
    newsletters are the recurring source that made D1's deferral moot.

THE STRUCTURE IT PARSES (verified across the 78-file The_Chatter corpus)
-----------------------------------------------------------------------
Each company section looks like::

    ## Marico Ltd. | Large Cap | FMCG
    <one-line business descriptor>

    ## [Concall]

    <paraphrase paragraph — the editor's 1-2 line summary>

    "<verbatim executive quote, often multi-line but one logical paragraph>"

    <attribution line — one of these observed forms:
        ## — Saugata Gupta, MD & CEO
        — Saugata Gupta, MD & CEO
        -Saugata Gupta, MD & CEO
        Badal Bagri, Group CFO            (bare; most common)
        - Suvankar Sen (MD & CEO)         (title in parens)
        - Mohit Malhotra                  (name only)
        ## Management, Executive          (anonymous/role-only)
    >

    <next paraphrase paragraph> ... (repeats)

The unit is (paraphrase → quote → attribution). The segmenter anchors on the
opening ``"`` of a quote and walks lines to the matching closing ``"``; the
attribution is the first non-blank, non-quote, non-OCR-garble line after.

WHAT IT WRITES BACK TO NOTES
----------------------------
For each company, the most recent edition's quotes are rendered into an
auto-managed ``## The Chatter — <edition>`` block in the company note, using
the established sentinel-marker convention (sync_sector_wikilinks.py):

    <!-- BEGIN auto chatter block (derive_insights.py) -->
    ## The Chatter — <edition>
    ...
    <!-- END auto chatter block -->

**Curation-safety rule (the critical correctness property):** if the note
already has a ``## The Chatter — <edition>`` heading that is NOT
sentinel-wrapped (i.e. hand/agent-written), the auto block for that edition
is SKIPPED — human work is never clobbered. Only sentinel-wrapped auto blocks
are refreshed on re-run.

NO LLM. Mirrors the derive_* / extract_relations.py conservative-deterministic
design (derive_themes.py:10 cites "no LLM dependency" as a design principle).

USAGE
-----
    python3 helpers/graph/derive_insights.py                 # dry-run
    python3 helpers/graph/derive_insights.py findata/The_Chatter/Marico_DLF_BSE.md
    python3 helpers/graph/derive_insights.py findata --apply  # write DB + notes
    python3 helpers/graph/derive_insights.py --verbose        # list every quote
    python3 helpers/graph/derive_insights.py findata --apply --stale-only
        # okf_activation I: render only notes whose evidence moved (a
        # sources[].last_modified newer than generated.at, or no sources
        # yet); the rest are skipped without reads/rewrites.
"""

from __future__ import annotations

import argparse

import datetime as _dt
import sqlite3
import json
import html
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# sys.path bootstrap so this works both as `python3 helpers/graph/...` (the
# Makefile form) and as a package import. Mirrors derive_events.py:54-56.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from helpers.core.corpus import Corpus  # S1b shared walk

    _HAS_CORPUS = True
except ImportError:  # pragma: no cover
    Corpus = None  # type: ignore[assignment]
    _HAS_CORPUS = False

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db import connect  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn, positional_rows  # noqa: E402
from helpers.core.stable_write import (  # noqa: E402
    ReplaceResult,
    stable_prefix_diff,
    stable_prefix_replace,
)
from helpers.core.edition_index import (  # noqa: E402
    _body,
    edition_source_entry,
    is_concall_header,
    merged_sources,
    resolve_edition_string,
    source_note_index,
)
from helpers.maintenance.date_edges import parse_issue_date  # noqa: E402
from helpers.core.frontmatter import (  # noqa: E402
    bump_generated,
    render_frontmatter,
    split_frontmatter,
    stringify_dates,
    yaml_safe_load,
)

# --------------------------------------------------------------------------- #
# Constants                                                                   #
# --------------------------------------------------------------------------- #
PROJECT_ROOT = _REPO_ROOT
COMPANIES_DIR = PROJECT_ROOT / "findata" / "Companies"
DB_PATH = PROJECT_ROOT / "memory" / "research.db"

# source_ref prefixes — the LIKE 'derive:quotes:%' / 'derive:metrics:%' scope
# in apply_quotes()/apply_metrics()'s stable replace clears derived rows on
# re-run while keeping id/created_at of content-identical rows (idempotency
# contract; manual:/migration: rows preserved). Mirror of derive_events.py:73.
QUOTES_PREFIX = "derive:quotes:"
METRICS_PREFIX = "derive:metrics:"

# Sentinel markers around the auto chatter block in company notes. Mirrors the
# sync_sector_wikilinks.py:60-61 convention (paired HTML comments, regex-replace
# for idempotency, curated sections outside the markers are never touched).
_BEGIN = "<!-- BEGIN auto chatter block (derive_insights.py) -->"

# OKF v0.2 actor string for the generated/stale_after bump on every auto
# block rewrite (okf_adoption.md §2.3). v-suffixed per the actor convention.
_OKF_ACTOR = "derive_insights.py/v1"
_END = "<!-- END auto chatter block -->"


def _iso_date(value) -> _dt.date | None:
    """Date part of an ISO string ('2026-08-15' or '2026-08-15T…Z'), or None."""
    if not isinstance(value, str):
        return None
    try:
        return _dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


# Sentinel for the shared frontmatter parse (S2, scan_render_vss_microperf):
# _UNSET = "not supplied — parse yourself"; None = "parsed, no usable
# frontmatter" (a meaningful outcome — no opener, bad YAML, non-dict).
_UNSET: object = object()


def _load_frontmatter(text: str) -> dict | None:
    """Split + yaml-parse a note's frontmatter once; None when unusable.

    Shared by the --stale-only gate and the sources splice so each note
    pays one parse per render block instead of two. INVARIANT: the block
    replace/insert ops between gate and splice never write into the
    frontmatter region (pinned by
    test_block_ops_preserve_frontmatter_bytes), so a dict parsed before
    them is still current at splice time. _splice_sources takes
    ownership of a supplied dict (it assigns fm["sources"]) — the gate
    always runs first, so sharing is safe in both render paths.
    """
    opener, fm_text, _ = split_frontmatter(text)
    if not opener:
        return None
    try:
        fm = yaml_safe_load(fm_text)
    except yaml.YAMLError:
        return None
    return fm if isinstance(fm, dict) else None


_FM_MEMO: dict[tuple[str, int, int], tuple[str, dict | None]] = {}


def _load_frontmatter_path(path: Path, text: str) -> dict | None:
    """``_load_frontmatter`` memoised per ``(path, mtime_ns, size)`` (S11,
    sql_read_path_followups_2026_12_12).

    The three render passes (chatter, key figures, peers) each parse the
    same note's frontmatter — 2 parses per note at the current corpus,
    ≈0.5 ms each. A hit ALSO requires the cached text to equal ``text``:
    the stat key only narrows the lookup, so a write landing inside one
    mtime tick can never serve a pre-write parse.

    The returned dict is SHARED (like the ``_gate_fm`` snapshot it feeds):
    ``_splice_sources`` copies before it assigns ``sources``; callers that
    mutate must do the same.
    """
    try:
        st = os.stat(path)
    except OSError:
        return _load_frontmatter(text)
    key = (str(path), st.st_mtime_ns, st.st_size)
    hit = _FM_MEMO.get(key)
    if hit is not None and hit[0] == text:
        return hit[1]
    fm = _load_frontmatter(text)
    _FM_MEMO[key] = (text, fm)
    return fm


def _stale_only_skip(
    text: str,
    scanned_stems: frozenset[str] = frozenset(),
    *,
    fm: dict | None | object = _UNSET,
) -> bool | None:
    """``--stale-only`` gate (okf_activation I). True=skip, False=render,
    None=no evidence (render anyway — safe default, accepted Q3).

    Skip iff the note was last rendered by THIS tool (``generated.by ==
    _OKF_ACTOR``; a ``process:okf_backfill`` stamp does NOT count — the
    first --stale-only run after the backfill re-renders every sourced
    note, then only notes whose ``sources[].last_modified`` moved past
    ``generated.at`` re-render after that) AND sources[] is non-empty AND
    no source is newer than the render date. Blocks can only change if
    quotes changed; quotes can only change if an edition changed; the
    edition's git add-date IS ``sources[].last_modified``.

    Gate amendment (okf_sources_maintenance §3.2b): ``scanned_stems`` are
    the source-note stems behind the editions THIS run scanned for the
    note. Any stem absent from sources[] forces a render — the splice that
    would add it only runs at render time, so skipping here would lock the
    note out forever while its evidence keeps moving.

    ``fm``: shared parse from _load_frontmatter (S2) — _UNSET parses
    internally (all other callers + tests keep today's behavior).
    """
    if fm is _UNSET:
        fm = _load_frontmatter(text)
    if not isinstance(fm, dict):
        return None
    gen = fm.get("generated")
    if not (isinstance(gen, dict) and gen.get("by") == _OKF_ACTOR):
        return None
    at = _iso_date(gen.get("at"))
    if at is None:
        return None
    srcs = fm.get("sources")
    if not isinstance(srcs, list) or not srcs:
        return None
    ids = {s.get("id") for s in srcs if isinstance(s, dict)}
    if any(stem not in ids for stem in scanned_stems):
        return False
    dates = [
        d
        for d in (_iso_date(s.get("last_modified")) for s in srcs if isinstance(s, dict))
        if d is not None
    ]
    if not dates:
        return None
    return max(dates) <= at


_GATE_FM_SNAPSHOT: dict[str, dict] = {}
"""Per-run pre-write frontmatter for the ``--stale-only`` gate (S5).

Both render passes gate on ``max(sources[].last_modified) <= generated.at``.
The chatter pass bumps ``generated.at`` (and splices sources) when it writes,
so a Key-Figures pass running afterwards **in the same invocation** re-reads a
note whose stamp it just moved and gates it — measured 2026-10-03: the dry-run
promised "9 key-figures notes would write" and the apply wrote 0.

Snapshotting the frontmatter the FIRST time a path is evaluated makes both
passes decide on the same evidence state. Only the gate reads the snapshot;
rendering always works on the current text, so pass 2 still sees pass 1's
block and never clobbers it.
"""


def _gate_fm(path, text: str, fm: dict | None) -> dict | None:
    """Frontmatter to gate on for ``path``: the pre-write snapshot if we have one."""
    key = str(path)
    if key not in _GATE_FM_SNAPSHOT:
        _GATE_FM_SNAPSHOT[key] = fm if isinstance(fm, dict) else {}
    return _GATE_FM_SNAPSHOT[key] or None


def _reset_gate_snapshot() -> None:
    """Clear the per-run snapshot.

    ``_cli`` calls this once per invocation, so the two render passes of one
    run share a snapshot. A caller that drives the renderers directly (tests,
    library use) is running TWO runs and must call this between them,
    otherwise the second run gates on the first run's pre-write state.
    """
    _GATE_FM_SNAPSHOT.clear()
    # S11: the frontmatter memo is per-run for the same reason — a second
    # run in this process must parse the text as it is now.
    _FM_MEMO.clear()


def _scanned_stems(editions, index: dict, memo: dict[str, str | None]) -> frozenset[str]:
    """Scanned edition free-text keys -> source-note stems (§3.2b input).

    Unmatchable editions (legacy free-text, "Yahoo Finance", ...) resolve
    to nothing and are ignored — the gate only trusts stems the index can
    see. ``memo`` is per-renderer-run: one edition key recurs across
    dozens of company notes.
    """
    stems: set[str] = set()
    for e in editions:
        if not e:
            continue
        if e not in memo:
            p = resolve_edition_string(e, index)
            memo[e] = p.stem if p is not None else None
        stem = memo[e]
        if stem:
            stems.add(stem)
    return frozenset(stems)


def _splice_sources(
    text: str,
    index: dict,
    vault: Path,
    extra_stems: frozenset[str] = frozenset(),
    memo: dict | None = None,
    *,
    fm: dict | None | object = _UNSET,
) -> tuple[str, bool]:
    """Merge edition entries into frontmatter ``sources[]`` (§3.2a).

    Body-driven via :func:`merged_sources` — auto-block ``## <series> —
    <edition>`` headings and ``*Source: …*`` footers resolve exactly like
    the OKF backfill's one-off pass. ``extra_stems`` covers evidence with
    no body footprint (key-figures metrics never name their editions).
    Existing entries are kept verbatim (Q2), no cap (Q3); never invents
    frontmatter and never touches a note with nothing to add. Returns
    ``(new_text, changed)``. ``memo`` caches edition-string resolution
    across calls (one edition key recurs across dozens of notes).
    ``fm``: shared parse from _load_frontmatter (S2) — takes ownership
    (assigns fm["sources"]); _UNSET parses internally.
    """
    if fm is _UNSET:
        fm = _load_frontmatter(text)
    if not isinstance(fm, dict):
        return (text, False)
    fm = dict(fm)  # S11: the parse may be a shared memo entry — never assign into it
    merged = merged_sources(fm, text, index, vault, memo)
    have = {e.get("id") for e in merged if isinstance(e, dict)}
    for stem in sorted(extra_stems - have):
        p = resolve_edition_string(stem, index, memo)
        if p is not None and p.stem == stem:
            merged.append(edition_source_entry(p, vault))
    if not merged or merged == fm.get("sources"):
        return (text, False)
    fm["sources"] = merged
    return (render_frontmatter(stringify_dates(fm)) + _body(text), True)


# The H1 of an edition's `## The Chatter — <edition>` block. The capture group
# is the edition title (used by the curation-safety check to detect an existing
# hand-written block for the same edition).
_CHATTER_HEADING_RE = re.compile(r"^## The Chatter — (.+?)\s*$", re.MULTILINE)

# Frontmatter strip (quotes/metrics live in prose, not YAML). Same regex shape
# as derive_events.py:83.
_FM_RE = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)


# =========================================================================== #
# STAGE 1 — segment + extract                                                  #
# =========================================================================== #
# --- company-section heading detection -------------------------------------
# Reuse parse_newsletter's proven heading shape: `#{1,3} <name> [| Cap | Sector]`.
# We don't import extract_companies directly because it yields canonical names
# (Ltd stripped) and we need both the raw heading text AND the line range; the
# canonicalization is applied once at emit time via the same SUFFIX_RE.
_CAP_TOKENS = (
    "large cap",
    "mid cap",
    "small cap",
    "micro cap",
    "nano cap",
    "mega cap",
    "unlisted",
)
# P3 perf: compiled hot-path regexes (were inline re.search/re.match per call).
_CONCALL_HEADING_RE = re.compile(r"^##\s*\[Concall\]\s*$", re.MULTILINE)
_CONCALL_SUBHEADING_RE = re.compile(r"^#{2,}\s*\[?Concall\]?\s*$", re.I)
# _unit_of patterns (called per-metric, ~5K times):
_U_CRORE_RE = re.compile(r"crore|\bcr\b")
_U_BN_RE = re.compile(r"\bbn\b|billion")
_U_MN_RE = re.compile(r"\bmn\b|million")
_U_GW_RE = re.compile(r"\bgw\b")
_U_MW_RE = re.compile(r"\bmw\b")
_CAP_CUT = re.compile(r"(?<!\s)\s+(?:large|larg|mid|small|micro|nano|mega)\s*cap", re.I)
SUFFIX_RE = re.compile(r"(?<!\s)\s+(Limited|Ltd\.?|Private|Pvt\.?|Inc\.?|Corp\.?)$", re.I)
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.MULTILINE)
# P3 perf: compiled heading classifiers for iter_company_sections (were inline
# re.match per heading per file — 2834 section yields × 3-4 calls each).
_ATTR_DASH_RE = re.compile(r"^(##\s+)?[-–—]\s")
_ATTR_DASH_CAP_RE = re.compile(r"^(##\s+)?[-–—][A-Z]")
_ROLE_HEADING_RE = re.compile(r"^(management|executive|leadership|board)\b")
# Also pre-compiled for _canonicalize (was inline re.sub per call).
_WS_CANON_RE = re.compile(r"\s+")
# S7 hoists: these ran as inline `re.sub` per metric value / heading. The
# whitespace one was a genuine duplicate of `_WS_CANON_RE` above.
_VAL_DASH_RE = re.compile(r"[\u2013\u2014\u002d]")
_VAL_RANGE_RE = re.compile(r"\s*-\s*")
_VAL_PCT_RE = re.compile(r"\s*%\s*")
_BARE_LEAD_RE = re.compile(r"^[.\-\u2013\u2014\[\s]+")
_BARE_TRAIL_RE = re.compile(r"[\]\s]+$")
_TRAIL_SEP_RE = re.compile(r"[\s,;]+$")
_PIPE_I_RE = re.compile(r"\s+I$")
_PAREN_STRIP_RE = re.compile(r"\s*\([^)]*\)\s*")
_AMP_RE = re.compile(r"\s*&\s*")
_AND_RE = re.compile(r"\s+and\s+")
_HEADING_HASH_RE = re.compile(r"^\s*#+\s*")
_SUFFIX2_RE = re.compile(r"(?<!\s)\s+(Limited|Ltd\.?|Private|Pvt\.?)$", re.I)
# H1 title extraction in _edition_title (was inline re.match per newsletter).
_H1_TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
# derive_insights_perf proposal (2026-09-05): hoisted per-file compiles
# (were inline string patterns / re.compile per file — ~6500 _compile
# calls per stale-only run). Semantics unchanged: compiled patterns
# behave identically to the string forms in re module functions.
_NUM_RE = re.compile(r"[\d,]+(?:\.\d+)?")
_INSERT_HEADING_RE = re.compile(
    r"^## (The Chatter|Key Insights|Management Insights|Newsletter synthesis)",
    re.MULTILINE,
)
_AUTO_BLOCK_RE = re.compile(re.escape(_BEGIN) + r".*?" + re.escape(_END) + r"\n?", re.DOTALL)
# _kf_insertion_point heading priority: loop order is semantic (Financial
# first even if Company Overview sorts earlier), so keep the tuple order —
# just precompiled.
_KF_SECTION_RES = (
    re.compile(r"^## Financial", re.MULTILINE),
    re.compile(r"^## Key Metrics", re.MULTILINE),
    re.compile(r"^## Company Overview", re.MULTILINE),
)
_H2_RE = re.compile(r"^## ", re.MULTILINE)
_CHATTER_H2_RE = re.compile(r"^## The Chatter", re.MULTILINE)


@dataclass
class Quote:
    """A derived quote row (mirrors the quotes table columns)."""

    entity: str
    quote_text: str
    paraphrase: str | None = None
    speaker_name: str | None = None
    speaker_title: str | None = None
    as_of_edition: str | None = None
    source_ref: str = QUOTES_PREFIX
    properties: dict = field(default_factory=dict)
    # v18 dating (quote_edition_dating): filled at the write boundary from
    # the edition note's printed masthead date; never parsed from the quote.
    valid_from: str | None = None
    valid_to: str | None = None
    date_precision: str | None = None
    date_source: str | None = None


@dataclass
class Metric:
    """A derived company_metrics row."""

    entity: str
    value_raw: str
    metric_label: str | None = None
    value_num: float | None = None
    unit: str | None = None
    period: str | None = None
    as_of_edition: str | None = None
    source_quote: str | None = None
    source_ref: str = METRICS_PREFIX
    properties: dict = field(default_factory=dict)


@dataclass
class CompanySection:
    """A company's concall body slice + its canonical name."""

    canonical_name: str
    heading_line: int  # 1-based line of the heading in the source file
    body: str  # the section's text (heading through next heading)


def _canonicalize(raw: str) -> str:
    """Strip legal suffixes + collapse whitespace -> the entities.name shape.

    Mirrors parse_newsletter.py:242-249 (SUFFIX_RE + Ltd/Private strip).
    """
    name = raw.split("|")[0].strip()
    cut = _CAP_CUT.search(name)
    if cut:
        name = name[: cut.start()].strip()
    name = _WS_CANON_RE.sub(" ", name).strip()
    canonical = SUFFIX_RE.sub("", name).strip()
    canonical = _SUFFIX2_RE.sub("", canonical).strip()
    return canonical


def _canonical_metric_value(value_raw: str) -> str:
    """Deterministic collapse key for a metric's VALUE (S1).

    NFKC normalization, dash folding (en/em/hyphen -> single hyphen),
    whitespace collapse, comma stripping, trailing/leading parens and
    commas trimmed. The key groups rows into collapse clusters; the
    cluster is REPORTED rather than dropped — a collapse is an audit trail,
    not a deletion (see the S1 risk: never collapse by value alone).
    """
    import unicodedata

    v = unicodedata.normalize("NFKC", str(value_raw))
    v = _VAL_DASH_RE.sub("-", v)  # dash folding
    v = _WS_CANON_RE.sub(" ", v).strip()  # whitespace collapse (shared const)
    v = _VAL_RANGE_RE.sub("-", v)  # range form: fold spaces around the hyphen
    v = _VAL_PCT_RE.sub("%", v)  # attach percent sign
    v = v.strip("(),")  # parens/trailing comma trim
    v = v.replace(",", "")  # comma stripping
    return v


def _collapse_metrics(
    metrics: list[Metric],
) -> tuple[list[tuple[tuple[str, str, str], int]], list[Metric]]:
    """Deterministic duplicate-fact collapse (S1).

    Key: ``(entity, edition, canonical_value)`` where ``canonical_value``
    is NFKC + dash-folding + whitespace/commas stripped. Keep the first
    occurrence, count the rest; Duplicates are reported, never dropped.
    """
    collapsed: dict[tuple[str, str, str], int] = {}
    seen: set[tuple[str, str, str]] = set()
    clusters: list[tuple[tuple[str, str, str], int]] = []
    retained: list[Metric] = []
    for m in metrics:
        v_can = _canonical_metric_value(m.value_raw)
        key = (m.entity, m.as_of_edition or "", v_can)
        if key in seen:
            collapsed[key] = collapsed.get(key, 0) + 1
            continue
        seen.add(key)
        retained.append(m)
    clusters = sorted((key, 1 + collapsed.get(key, 0)) for key in seen)
    return clusters, retained


def _skip_guard(
    retained: list[Metric],
    stem_paths: dict[str, Path],
) -> tuple[list[Metric], list[str]]:
    """S2 skip guard: keep a row only if its full sentence lives in its
    EDITION file; otherwise skip (counted) — never silently dropped and
    never sent to a carrier.

    thin_tail S2 correction (2026-10-28): the first implementation verified
    against the ENTITY's company note instead of the edition. Notes carry a
    quote SELECTION (attributed quotes only), so 57% of scanned magnitudes
    (2,226 / 3,878 distinct, census 2026-10-28) failed as ``no full quote``
    and stayed skipped — 169 of 520 magnitude-producing entities had zero
    captured rows. The design doc (derive_insights_apply_gate.md S2) always
    said "in the edition": the row's ``source_ref`` names the edition stem,
    and the newsletter file IS the durable provenance. Company notes keep
    their render-side role (only retained rows can surface as Key Figures).
    """
    kept: list[Metric] = []
    skipped: list[str] = []
    text_cache: dict[str, str] = {}
    for m in retained:
        stem = (m.source_ref or "").removeprefix(METRICS_PREFIX).rsplit(":", 1)[0]
        edition_file = stem_paths.get(stem)
        if edition_file is None or not edition_file.exists():
            skipped.append(
                f"{m.entity} @ {m.as_of_edition}: {m.value_raw!r} (edition file missing)"
            )
            continue
        if stem not in text_cache:
            text_cache[stem] = edition_file.read_text(encoding="utf-8", errors="replace")
        sq = (m.source_quote or "").strip().strip('"').strip("'")
        if not sq or sq not in text_cache[stem]:
            skipped.append(f"{m.entity} @ {m.as_of_edition}: {m.value_raw!r} (no full quote)")
            continue
        kept.append(m)
    return kept, skipped


# --- S1 heading family (quote_capture_coverage proposal, 2026-09-07) --------

# --- S1 heading family (quote_capture_coverage proposal, 2026-09-07) --------
# Shared predicates: ONE source of truth for iter_company_sections,
# extract_quotes (paraphrase cut), and the S0 coverage audit (which imports
# these instead of keeping drift-prone copies).
_BARE_MARKER_WORDS = {
    "concall",
    "transcript",
    "presentation",
    "presenstation",
    "presentaton",
    "presntation",
    "interview",
    "recording",
    "call recording",
    "earnings call",
    "exchange filing",
    "reference",
    "coverage",
    "call transcript",
    "remarks",
    "q&a",
    "transcripts",
}
# Speaker headings: `Name, Title` with a role-word in the tail
# ("Philipp Schindler, SVP and CBO, Google"; "Mary Abraham, General Manager
# of ..."). Trial-validated: bare name-comma-title WITHOUT a role tail is
# NOT a speaker heading (it swallows pipe-artifact company headings like
# "Virgin Galactic Holdings, Inc. I International").
_SPEAKER_NCT_RE = re.compile(r"^[A-Z][\w.'\-]+(?: [A-Z][\w.'\-]+)+, (.+)$")
_SPEAKER_ROLE_RE = re.compile(
    r"\b(ceo|cfo|coo|cto|svp|evp|vp|president|chief|chairman|chairperson|"
    r"director|founder|head|analyst|economist|strategist|officer|partner|"
    r"manager|managing|md)\b",
    re.I,
)
# Prose sub-headings: preposition/article-led or lowercase-led
# ("On European Revival Despite Weak Earnings"; "the UK and UAE.").
_PROSE_START = {
    "on",
    "in",
    "despite",
    "while",
    "with",
    "for",
    "the",
    "a",
    "as",
    "amid",
    "from",
    "why",
    "how",
    "what",
    "when",
    "across",
    "after",
    "before",
    "over",
    "under",
    "between",
    "inside",
    "during",
    "introducing",
}


def _is_marker_heading(raw: str) -> bool:
    """True for the converter's marker headings: fully bracket-wrapped
    (``[Transcript]``, ``[Transcript & Interview]`` with escape variants,
    converter typos) or a
    bare marker word (``Concall``, ``.Concall``, ``Recording``). Case- and
    punctuation-tolerant (mangled trailing ``]``)."""
    r = raw.strip()
    if r.startswith("[") and r.endswith("]") and len(r) >= 2:
        return True
    # Fast path (perf: called once per heading per boundary walk; the two
    # regex subs below dominated the scan profile). Plain headings with no
    # lead/trail marker punctuation skip straight to the set probe.
    if r[0] not in ".-\u2013\u2014[ \t" and r[-1] not in "] \t":
        return r.lower() in _BARE_MARKER_WORDS
    bare = _BARE_LEAD_RE.sub("", r)
    bare = _BARE_TRAIL_RE.sub("", bare).lower()
    return bare in _BARE_MARKER_WORDS


def _is_speaker_heading(raw: str) -> bool:
    """True for no-dash speaker-name headings: `Name, <role-tail>`."""
    m = _SPEAKER_NCT_RE.match(raw.strip())
    return bool(m and _SPEAKER_ROLE_RE.search(m.group(1)))


def _is_prose_heading(raw: str) -> bool:
    """True for prose sub-headings (preposition/article-led or lowercase-led)."""
    r = raw.strip()
    words = r.split()
    if not words:
        return False
    return words[0].lower() in _PROSE_START or (r[:1].islower() and not r[:1].isdigit())


def _is_non_structural_heading(raw: str, lower: str) -> bool:
    """Check if a heading is non-structural (marker, speaker, prose, attribution,
    role heading, or newsletter chrome)."""
    if _is_marker_heading(raw) or _is_speaker_heading(raw) or _is_prose_heading(raw):
        return True
    if _ATTR_DASH_RE.match(raw) or _ATTR_DASH_CAP_RE.match(raw):
        return True
    if _ROLE_HEADING_RE.match(lower):
        return True
    if lower.startswith(
        (
            "comment",
            "discussion",
            "don't",
            "share this",
            "subscribe",
            "about ",
            "welcome",
        )
    ):
        return True
    return False


def _classify_bare_heading(raw: str, known_bare: set[str] | None) -> str | None:
    """Classify a bare heading (no cap token/pipe) as a known company name
    (g4sec Class C) or None for sector."""
    if known_bare:
        bare = _canonicalize(raw)
        if (
            bare
            and len(bare) >= 3
            and bare.lower() in known_bare
            and bare.lower() not in _JUNK_CANONICALS
        ):
            return bare
    return None


def _classify_bare_heading_qualifier(raw: str, known_bare: set[str] | None) -> str | None:
    """Bare heading whose qualifier-stripped tail hits a known name
    ("Xiaomi Corporation" -> "xiaomi"; 2026-11-30 arc: the entity is
    named "Xiaomi" and _canonicalize does not strip "Corporation").
    Returns the FULL canonical so the S2 qualifier tier resolves the
    section to the company."""
    if not known_bare:
        return None
    bare = _canonicalize(raw)
    if not bare or len(bare) < 3:
        return None
    tokens = bare.split()
    while tokens and tokens[-1].lower() in _QUALIFIER_TOKENS:
        tokens.pop()
    if not tokens or " ".join(tokens).lower() == bare.lower():
        return None
    if " ".join(tokens).lower() in known_bare:
        return bare
    return None


def _structural_boundaries(
    content: str, known_bare: set[str] | None = None
) -> list[tuple[int, int, str | None, str]]:
    """Classify headings into STRUCTURAL boundaries (S4 refactor: shared by
    the company and sector iterators — one classifier, zero drift).

    ``known_bare`` (g4sec Class C, 2026-09-07): lowercased company names +
    vetted alias keys. When set, a bare heading with no cap token/pipe that
    EXACTLY matches a known name (`# Google`, `# SBI`) routes as a company
    region instead of falling to the sector bucket. Exact-name routing only
    — fuzzy never applies. Callers that walk regions (company, sector,
    edition-note iterators) MUST pass the same set so boundaries agree.

    Returns ``(start, idx, canonical | None, raw)`` in document order.
    A structural heading either carries a cap token/pipe (company) or is a
    bare sector word (FMCG, Real Estate, …). The S1 non-structural family
    (markers, `## — Attribution`, `## Management`, speaker headings, prose
    sub-headings) and newsletter chrome never appear here. P3 perf: the
    first pass caches classification so the walk pass doesn't recompute.
    """
    matches = list(_HEADING_RE.finditer(content))
    structural: list[tuple[int, int, str | None, str]] = []
    for idx, m in enumerate(matches):
        raw = m.group(2).strip()
        lower = raw.lower()
        has_cap = any(tok in lower for tok in _CAP_TOKENS)
        has_pipe = "|" in raw
        if not (has_cap or has_pipe):
            # g4sec Class C (2026-11-30 Disney/Xiaomi follow-up): a bare
            # heading that names a KNOWN company is structural-company
            # even when a chrome heuristic would claim it ("The Walt
            # Disney Company" is article-led so the prose gate would eat
            # it; "Xiaomi Corporation" needs the qualifier-stripped
            # match). Chrome markers never hit the known-name set, so the
            # marker/speaker/prose gates below stay in charge of all
            # non-company headings.
            bare = _classify_bare_heading(raw, known_bare)
            if bare is None:
                bare = _classify_bare_heading_qualifier(raw, known_bare)
            if bare is not None:
                structural.append((m.start(), idx, bare, raw))
                continue
        if _is_non_structural_heading(raw, lower):
            continue
        if not (has_cap or has_pipe):
            bare = _classify_bare_heading(raw, known_bare)
            structural.append((m.start(), idx, bare, raw))
            continue
        canonical = _canonicalize(raw)
        if not canonical or len(canonical) < 3:
            continue
        if canonical.lower() in _JUNK_CANONICALS:
            continue
        structural.append((m.start(), idx, canonical, raw))
    return structural


def _line_starts(content: str, positions: list[int]) -> list[int]:
    """1-based line number for each byte offset in ``positions`` (ascending).

    S4 (quadratic_regex_sweep_and_cleanups): the callers used to run
    ``content.count("\\n", 0, start) + 1`` once per heading, rescanning the
    document prefix each time. Counting each gap once is the same C-level
    ``str.count`` but every character is scanned at most once in total.
    """
    out: list[int] = []
    line = 1
    prev = 0
    for pos in positions:
        line += content.count("\n", prev, pos)
        out.append(line)
        prev = pos
    return out


def iter_company_sections(
    content: str, known_bare: set[str] | None = None, boundaries: list | None = None
):
    """Yield ``CompanySection`` for each company heading in a newsletter.

    Slices each section's body from its heading line to the next COMPANY or
    SECTOR heading — NOT every heading (see :func:`_structural_boundaries`).
    """
    structural = (
        boundaries if boundaries is not None else _structural_boundaries(content, known_bare)
    )
    company = [(si, s) for si, s in enumerate(structural) if s[2] is not None]
    lines = _line_starts(content, [s[0] for _si, s in company])
    # Walk the structural headings; each company's body runs to the next
    # structural heading (company or sector), or EOF.
    for (si, (start, _idx, canonical, _raw)), heading_line in zip(company, lines):
        if canonical is None:
            continue  # company filters s[2] is not None; guard keeps ty's narrowing

        end = structural[si + 1][0] if si + 1 < len(structural) else len(content)
        yield CompanySection(
            canonical_name=canonical,
            heading_line=heading_line,
            body=content[start:end],
        )


# --- S4 sector capture (quote_capture_coverage, 2026-09-07) ------------------
# Frozen mirror of helpers/validators/static_checks.py::CANONICAL_SECTORS
# (drift-pinned by tests/test_quote_capture_s4.py) — a lazy import here would
# couple the hot scan path to the validator module.
_CANONICAL_SECTORS = {
    "Agriculture",
    "Automotive",
    "Aviation",
    "Banking",
    "Building_Materials",
    "Capital_Markets",
    "Chemicals",
    "Consumer",
    "Defense",
    "Diagnostics",
    "Diversified",
    "Education_Training",
    "Electronics",
    "EMS_Manufacturing",
    "Energy",
    "Engineering_Capital_Goods",
    "Fertilizer",
    "Financial_Services",
    "Fintech_Payments",
    "FMCG",
    "Healthcare",
    "Hospitals",
    "Housing_Finance",
    "Infrastructure",
    "Insurance",
    "International",
    "Logistics",
    "Media_Entertainment",
    "Metals",
    "Mining",
    "NBFC",
    "Packaging",
    "Pharma",
    "Railways",
    "Real_Estate",
    "Renewables",
    "Retail",
    "Semiconductors",
    "Technology",
    "Telecommunications",
    "Textiles",
    "Travel",
}
_SECTOR_BY_LOWER = {s.lower(): s for s in _CANONICAL_SECTORS}
# Synonym map (S4 tier 2): seeded from the S0/S4 unmatched-sector lists;
# the audit re-emits unmatched sector headings every run so the map cannot
# silently rot. Keys are normalized (lower, single-spaced, unescaped).
_SECTOR_SYNONYMS = {
    "software": "Technology",
    "software services": "Technology",
    "it": "Technology",
    "ai computing": "Technology",
    "technology conglomerate": "Technology",
    "cloud services & cybersecurity": "Technology",
    "electronics & semiconductors": "Electronics",
    "electronics and semiconductors": "Electronics",
    "e-commerce": "Retail",
    "e commerce": "Retail",
    "consumer packaged goods": "FMCG",
    "chemical & material conglomerate": "Chemicals",
    "tourism & hospitality": "Travel",
    "tourism and hospitality": "Travel",
    "media & entertainment": "Media_Entertainment",
    "engineering & capital goods": "Engineering_Capital_Goods",
    "capital goods": "Engineering_Capital_Goods",
    "telecom": "Telecommunications",
    "real estate": "Real_Estate",
    "housing": "Housing_Finance",
    "global": "International",
    "oil & gas": "Energy",
    "auto components": "Automotive",
    "automobile": "Automotive",
    "cement": "Building_Materials",
    "banks": "Banking",
    "regulator": "Banking",
    "diversified conglomerate": "Diversified",
    "consumer discretionary": "Consumer",
    "consumer staples": "Consumer",
    "aviation & travel": "Travel",
}
_CATCH_ALL_ENTITY = "Quotes"  # 10th super-sector (2026-09-07): quote catch-all


def _resolve_sector(raw: str) -> tuple[str, str]:
    """Route a sector heading: canonical exact -> synonym -> catch-all.

    Returns ``(entity, kind)`` with kind ∈ {sector_commentary, catch_all}.
    No force-fit: unmatched headings land in the Quotes catch-all with the
    raw heading preserved in properties for triage.
    """
    key = _WS_CANON_RE.sub(" ", html.unescape(raw).strip()).lower()
    if key in _SECTOR_BY_LOWER:
        return _SECTOR_BY_LOWER[key], "sector_commentary"
    syn = _SECTOR_SYNONYMS.get(key)
    if syn is not None:
        return syn, "sector_commentary"
    return _CATCH_ALL_ENTITY, "catch_all"


def iter_sector_sections(
    content: str, known_bare: set[str] | None = None, boundaries: list | None = None
):
    """Yield ``(CompanySection, raw_heading, kind)`` for sector regions (S4).

    ``known_bare`` MUST match the set passed to :func:`iter_company_sections`
    (both slice from the same boundary list — a bare company heading routed
    company-side must not also open a sector region).

    Boundary rule (pinned): a sector body runs from its heading to the next
    company OR sector heading. The S1 marker family never splits regions
    (markers are non-structural). The section's canonical_name is the routed
    entity (canonical sector, synonym target, or the Quotes catch-all); the
    raw heading travels to the caller for ``properties.heading``.
    """
    structural = (
        boundaries if boundaries is not None else _structural_boundaries(content, known_bare)
    )
    sector = [(si, s) for si, s in enumerate(structural) if s[2] is None]
    lines = _line_starts(content, [s[0] for _si, s in sector])
    for (si, (start, _idx, _canonical, raw)), heading_line in zip(sector, lines):
        end = structural[si + 1][0] if si + 1 < len(structural) else len(content)
        entity, kind = _resolve_sector(raw)
        # Provenance heading is unescaped for humans (&amp; -> &); the
        # classification copy above stays byte-faithful for parity.
        yield (
            CompanySection(
                canonical_name=entity,
                heading_line=heading_line,
                body=content[start:end],
            ),
            html.unescape(raw).strip(),
            kind,
        )


def ensure_quotes_catchall(conn) -> dict:
    """Create the Quotes catch-all entity + super-sector note (S4/S5).

    Super-sector home (user decision 2026-09-07): the entity rides the
    super_sector level — findata/Super_Sectors/Quotes.md — so taxonomy,
    directory-structure and note-schema checks all treat it with zero
    special cases. Empty member list in build_sector_hierarchy's
    SUPER_SECTORS. Idempotent; re-types a legacy 'sector' row in place.
    """
    row = conn.execute("SELECT name FROM entities WHERE name = ?", (_CATCH_ALL_ENTITY,)).fetchone()
    created = {"entity": False, "note": False}
    note_rel = "findata/Super_Sectors/Quotes.md"
    if row is None:
        conn.execute(
            "INSERT INTO entities (name, entity_type, file_path) VALUES (?, 'super_sector', ?)",
            (_CATCH_ALL_ENTITY, note_rel),
        )
        created["entity"] = True
    else:
        # Legacy rows (pre-2026-09-07) were entity_type='sector' at
        # findata/Misc/Quotes.md — re-type + re-home in place. Only touch
        # the row when it actually differs: DuckDB 2.x refuses ANY update
        # on a table referenced by FKs (entities is referenced by
        # graph_edges/hyper_incidences/quotes/...), so a unconditional
        # idempotent restamp crashes on the converged row (measured
        # 2026-11-22, the two-edition ingest sitting).
        cur_row = conn.execute(
            "SELECT entity_type, file_path FROM entities WHERE name = ?",
            (_CATCH_ALL_ENTITY,),
        ).fetchone()
        if cur_row and (cur_row[0] != "super_sector" or cur_row[1] != note_rel):
            conn.execute(
                "UPDATE entities SET entity_type='super_sector', file_path=? WHERE name=?",
                (note_rel, _CATCH_ALL_ENTITY),
            )
    today = _dt.date.today().isoformat()
    note = PROJECT_ROOT / "findata" / "Super_Sectors" / "Quotes.md"
    if not note.exists():
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            "---\n"
            "title: Quotes\n"
            "type: super_sector\n"
            "normalized_name: Quotes\n"
            f"file_path: {note_rel}\n"
            "permalink: /super_sectors/quotes\n"
            "tags:\n"
            "- entity_type/super_sector\n"
            "- super_sector/quotes\n"
            f"created: '{today}'\n"
            f"last_modified: '{today}'\n"
            "---\n"
            "# Quotes\n\n"
            "Catch-all capture surface (quote_capture_coverage S4): sector-context "
            "commentary that routes to no canonical sector lands here as sentinel auto "
            "blocks with full provenance (edition + raw heading) — triage = read, "
            "decide the real home, stub/alias, re-run.\n\n"
            "## Newsletter synthesis — Quotes (multi-edition)\n"
        )
        created["note"] = True
    return created


def iter_edition_note_section(
    content: str,
    stem: str,
    known_bare: set[str] | None = None,
    boundaries: list | None = None,
):
    """Yield the preamble (pre-first-heading) region as an edition-note
    section (S4/G5): masthead commentary routes to the edition entity,
    table-only (no render). Yields nothing when the preamble has no
    quote-shaped openings' worth of content (empty check left to caller).
    """
    bounds = boundaries if boundaries is not None else _structural_boundaries(content, known_bare)
    first = bounds[0][0] if bounds else len(content)
    if first == 0:
        return
    # quote_extractor_hardening S2: the preamble slice includes the YAML
    # frontmatter; strip it so paraphrase accumulation can't fold
    # `type:`/`title:` metadata into captured units (seen in quotes.id
    # 24698's paraphrase).
    body = _FM_RE.sub("", content[:first], count=1).strip()
    if not body:
        return
    yield CompanySection(stem, 1, body)


# --- quote/attribution extraction ------------------------------------------
# Attribution line shapes observed in the corpus (see module docstring + the
# attribution survey: ~80% of quotes have an attribution within 2 lines).
# Forms, in descending frequency:
#   Badal Bagri, Group CFO                  (bare Name, Title)
#   — Saugata Gupta, MD & CEO               (em-dash / hyphen prefix)
#   -Saugata Gupta, MD & CEO                (hyphen, no space)
#   ## — Saugata Gupta, MD & CEO            (markdown heading + dash)
#   - Suvankar Sen (MD & CEO)               (title in parens)
#   - Mohit Malhotra                        (name only)
#   ## Management, Executive                (anonymous/role-only — no quote speaker)
# The name is 2-4 capitalized tokens; tolerant of single-letter initials
# (K. / T. V. / K — Indian names like "K Krithivasan" lead with an initial).
_NAME = r"[A-Z][\w.\-]*(?:\s+[A-Z][\w.\-]*){0,4}"
# Match the attribution line; capture group 1 = name, 2 = title-after-comma,
# 3 = title-in-parens. Anchored to line start; tolerates leading dash/heading.
_ATTR_RE = re.compile(r"^(?:##\s+)?[-–—]?\s*(" + _NAME + r")\s*(?:,\s*(.+?)|\s*\((.+?)\))?\s*$")
# Generic role headings that look like attributions but carry no person —
# these mark the quote as anonymous (speaker stays NULL). Checked BEFORE the
# non-attribution filter so `## Management, Executive` is recognized as an
# anonymous attribution, not rejected as a generic heading.
_ROLE_ONLY_RE = re.compile(
    r"^(?:##\s+)?[-–—]?\s*(Management|Executive[s]?|Leadership|Board|"
    r"Company Representative|Management,.+|Spokesperson)\s*$",
    re.I,
)
# Lines that are NOT attributions — prose, the next quote, OCR garble, section
# breaks. Used to decide when to stop scanning for an attribution after a quote.
# NOTE: a `## — Name, Title` attribution HEADING must not be rejected here, so
# the `#{2,}` alternative is scoped to headings WITHOUT a leading dash (a bare
# `## FMCG` sector heading IS a non-attribution; `## — Saugata Gupta` is not).
# `## Management` is handled by _ROLE_ONLY_RE (checked first).
_NOT_ATTR_RE = re.compile(
    r'^(?:"|##(?!\s*[-–—])|#{3,}|---|\*Source|!\[\[|<|http|www\.)',
    re.I,
)


def _parse_attribution(line: str) -> tuple[str | None, str | None] | None:
    """Parse an attribution line into ``(name, title)``.

    Returns ``(name, title)`` (either may be None), or ``None`` if the line is
    not an attribution. Role-only headings (``## Management, Executive``) return
    ``(None, None)`` — they signal "anonymous quote" rather than no attribution.
    """
    s = line.strip()
    if not s or len(s) > 100:
        return None
    # Role-only / anonymous: signal "anonymous quote" explicitly. Checked
    # BEFORE the non-attribution filter so `## Management, Executive` isn't
    # rejected as a generic heading.
    if _ROLE_ONLY_RE.match(s):
        return (None, None)
    if _NOT_ATTR_RE.match(s):
        return None
    m = _ATTR_RE.match(s)
    if not m:
        return None
    name = m.group(1).strip()
    title = (m.group(2) or m.group(3) or "").strip() or None
    # Require >=2 name tokens (reject single-word false hits like "Revenue,").
    # BUT allow a single-letter-initial + surname shape ("K Krithivasan").
    parts = name.split()
    if len(parts) < 2:
        return None
    # Reject obvious prose that slipped through ("The company said...").
    first = parts[0].lower()
    if first in {
        "the",
        "this",
        "these",
        "those",
        "we",
        "our",
        "while",
        "after",
        "before",
        "following",
        "despite",
        "according",
    }:
        return None
    return (name, title)


def _find_attribution(lines: list[str], start: int) -> tuple[int, tuple | None]:
    """Find the attribution line after a closing quote.

    Walks forward from ``start`` (the index AFTER the closing-quote line),
    skipping blanks. Returns ``(index, attribution)`` where attribution is
    ``(name, title)`` or ``(None, None)`` (anonymous), or ``(-1, None)`` if no
    attribution-shaped line is found before the next quote/heading/prose.
    """
    for j in range(start, min(start + 3, len(lines))):
        nj = lines[j].strip()
        if not nj:
            continue
        attr = _parse_attribution(nj)
        if attr is not None:
            return (j, attr)
        # Hit a non-attribution line (next quote / heading / prose) — stop.
        return (-1, None)
    return (-1, None)


def _attrish_line(s: str) -> bool:
    """S3: does this line terminate a runaway quote as an attribution?"""
    if not s or len(s) > 100:
        return False
    if _ATTR_DASH_RE.match(s) or _ATTR_DASH_CAP_RE.match(s):
        return True
    return _parse_attribution(s) is not None


_LEADING_MARKER_RE = re.compile(r"^(?:[-*>]\s*)+")

# Local-engine (pdf_conv_md.py/pymupdf4llm) editions italicize every
# physical line, so a quote arrives as `_"first line_` … `_closing line."_`
# with the attribution as `_— Speaker, Title_`, and they use typographic
# quotes (`“…”`) where Paddle-era notes use ASCII `"`. One outer emphasis
# pair is unwrapped and curly quotes normalized to ASCII per line before
# the quote walker, so both engines feed it the same shapes. `___`
# horizontal rules are excluded (skip-listed below, not emphasis).
_LINE_EMPH_RE = re.compile(r"^\s*_(.+)_\s*$")
_CURLY_QUOTES = {"“": '"', "”": '"', "„": '"', "‟": '"'}


def _close_quote_same_line(open_line: str, stripped: str) -> tuple[list[str], bool, tuple | None]:
    """Try to close the quote on the same line. Returns (quote_lines, closed, close_attr)."""
    if stripped.endswith('"') and len(stripped) > 1 and stripped.count('"') == 2:
        return [open_line], True, None
    if open_line.count('"') >= 2:
        p = open_line.rfind('"')
        rest = open_line[p + 1 :].strip()
        # quote_extractor_hardening S1: an empty tail closes only at even
        # quote parity — a line ending on an EMBEDDED quoted phrase (odd
        # parity: opener + one embedded pair, e.g. PDF line-wrap landing
        # "no-regrets, low-risk" at a line end) is a wrap artifact, not the
        # closer; closing there truncated the run to its first physical
        # line and lost the attribution (quotes.id 24674). An attrish tail
        # still closes at any parity — inline attribution is the S3b
        # signal, not a closer.
        if _attrish_line(rest) or (not rest and open_line.count('"') % 2 == 0):
            close_attr = None
            if rest:
                close_attr = _parse_attribution(rest.lstrip("-–—").strip()) or _parse_attribution(
                    rest
                )
            return [open_line[: p + 1]], True, close_attr
    return [open_line], False, None


def _close_quote_inline_attr(
    open_line: str, quote_lines: list[str], close_attr: tuple | None
) -> tuple[list[str], bool, tuple | None]:
    """S3b (g4sec Class A): inline attribution tail with a lost closing quote."""
    if close_attr is not None:
        return quote_lines, False, close_attr
    dash = max(open_line.rfind("—"), open_line.rfind("–"), open_line.rfind(" - "))
    if dash > 40:
        tail = open_line[dash:].strip().lstrip("-–— ").rstrip('"').strip()
        if tail and len(tail) <= 60:
            parsed = _parse_attribution(tail)
            if parsed is not None:
                return [open_line[:dash].rstrip(" -–—").rstrip('"')], True, parsed
    return quote_lines, False, close_attr


def _close_quote_multiline(
    lines: list[str], quote_lines: list[str], i: int
) -> tuple[list[str], bool, int | None, tuple | None, int]:
    """Close a quote run across multiple lines."""
    j = i + 1
    closed = False
    resume_at: int | None = None
    close_attr: tuple | None = None
    # quote_extractor_hardening S1: cumulative straight-quote count across
    # the run (opener included). Embedded phrase-quoted spans keep parity
    # odd past a line-ending `"`; only the true closer flips it even.
    parity = sum(ln.count('"') for ln in quote_lines)
    while j < len(lines):
        nxt = lines[j].rstrip()
        ns = nxt.strip()
        if _attrish_line(ns):
            closed = True
            close_attr = _parse_attribution(ns.lstrip("-–—").strip()) or _parse_attribution(ns)
            break
        if (ns.startswith('"') and len(ns) > 20) or ns in ("---", "***", "___"):
            resume_at = j
            break
        quote_lines.append(nxt)
        parity += ns.count('"')
        if nxt.endswith('"') and parity % 2 == 0:
            closed = True
            break
        j += 1
    return quote_lines, closed, resume_at, close_attr, j


def _close_quote_run(
    lines: list[str], open_line: str, i: int
) -> tuple[list[str], bool, int | None, tuple | None, int]:
    """Close a quote run starting at line i. Returns (quote_lines, closed,
    resume_at, close_attr, j)."""
    stripped = lines[i].strip()
    quote_lines, closed, close_attr = _close_quote_same_line(open_line, stripped)
    if not closed:
        quote_lines, closed, close_attr = _close_quote_inline_attr(
            open_line, quote_lines, close_attr
        )
    if not closed:
        quote_lines, closed, resume_at, close_attr, j = _close_quote_multiline(
            lines, quote_lines, i
        )
    else:
        resume_at = None
        j = i
    return quote_lines, closed, resume_at, close_attr, j


def _create_quote(
    section: CompanySection,
    edition_title: str,
    source_stem: str,
    quote_text: str,
    paraphrase: str | None,
    speaker_name: str | None,
    speaker_title: str | None,
) -> Quote:
    """Create a Quote from extracted components. person_name_dedup S6:
    the speaker name resolves through the person identity home (signed
    fold → Quotes corpus display) — attribution spellings converge
    instead of accreting."""
    if speaker_name:
        from helpers.core.entity_identity import resolve_speaker

        speaker_name = resolve_speaker(speaker_name)
    return Quote(
        entity=section.canonical_name,
        quote_text=quote_text,
        paraphrase=paraphrase,
        speaker_name=speaker_name,
        speaker_title=speaker_title,
        as_of_edition=edition_title,
        source_ref=f"{QUOTES_PREFIX}{source_stem}:{section.heading_line}",
    )


def _is_quote_open(lines: list[str], i: int, open_line: str) -> bool:
    """Check if a line opens a quote (is_open or short_with_attr)."""
    # quote_extractor_hardening S2: a line carrying exactly ONE balanced
    # quoted span with prose continuing after the close (non-attrish tail)
    # is a mid-sentence quotation inside chrome/masthead prose ("The
    # Chatter" format to better serve ...), not a verbatim-block opener —
    # it once opened a junk unit attributed to the edition entity
    # (quotes.id 24698). One-line quotes with inline attributions keep
    # opening (attrish tail).
    if open_line.count('"') == 2:
        tail = open_line[open_line.rfind('"') + 1 :].strip()
        if tail and not _attrish_line(tail):
            return False
    is_open = open_line.startswith('"') and len(open_line) > 40
    if is_open:
        return True
    if open_line.startswith('"') and len(open_line) > 20:
        _, attr_probe = _find_attribution(lines, i + 1)
        return attr_probe is not None
    return False


def _accumulate_paraphrase(paraphrase_lines: list[str], stripped: str) -> None:
    """Accumulate paraphrase text from a non-quote line."""
    acc = _LEADING_MARKER_RE.sub("", stripped) or stripped
    if acc and not acc.startswith(("!", "<", "http", "www.")):
        if acc not in ("---", "***", "___"):
            if not _CONCALL_SUBHEADING_RE.match(acc):
                paraphrase_lines.append(acc)


def _extract_quotes_from_lines(
    lines: list[str],
    section: CompanySection,
    edition_title: str,
    source_stem: str,
) -> list[Quote]:
    """Walk lines and extract every (paraphrase → quote → attribution) unit.

    Restricted to the marker block if present (skip the business descriptor).
    """
    quotes: list[Quote] = []
    paraphrase_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        open_line = _LEADING_MARKER_RE.sub("", stripped)
        if _is_quote_open(lines, i, open_line):
            quote_lines, closed, resume_at, close_attr, j = _close_quote_run(lines, open_line, i)
            quote_text = "\n".join(quote_lines).strip().strip('"').strip()
            paraphrase = "\n".join(paraphrase_lines).strip() or None
            if paraphrase:
                paraphrase = _PARAPHRASE_WS_RE.sub(" ", paraphrase)
            if close_attr is not None:
                attr = close_attr
                attr_idx = j
            elif resume_at is not None:
                attr_idx, attr = -1, None
            else:
                attr_idx, attr = _find_attribution(lines, j + 1)
            if attr is not None:
                speaker_name, speaker_title = attr
            else:
                speaker_name, speaker_title = None, None
            if len(quote_text) < 30 and speaker_name is None and speaker_title is None:
                paraphrase_lines = []
                i = j + 1
                continue
            quotes.append(
                _create_quote(
                    section,
                    edition_title,
                    source_stem,
                    quote_text,
                    paraphrase,
                    speaker_name,
                    speaker_title,
                )
            )
            i = (
                resume_at
                if resume_at is not None
                else ((attr_idx + 1) if attr_idx >= 0 else (j + 1))
            )
            paraphrase_lines = []
        else:
            _accumulate_paraphrase(paraphrase_lines, stripped)
            i += 1
    return quotes


def extract_quotes(
    section: CompanySection,
    edition_title: str,
    source_stem: str,
) -> list[Quote]:
    """Extract every (paraphrase → quote → attribution) unit from a section.

    Algorithm: walk lines; when a verbatim quote opens (line starts with ``"``),
    accumulate until the matching closing ``"``. The text between the previous
    quote (or section start) and this quote is the paraphrase. The attribution
    is found via ``_find_attribution`` immediately after the closing quote.
    """
    body = section.body
    for hm in _HEADING_RE.finditer(body):
        if _is_marker_heading(hm.group(2).strip()):
            body = body[hm.end() :]
            break

    lines = body.splitlines()
    for idx, ln in enumerate(lines):
        if ln.strip() != "___":
            m = _LINE_EMPH_RE.match(ln)
            if m:
                ln = m.group(1)
        if any(c in ln for c in _CURLY_QUOTES):
            for curly, ascii_q in _CURLY_QUOTES.items():
                ln = ln.replace(curly, ascii_q)
        lines[idx] = ln
    return _extract_quotes_from_lines(lines, section, edition_title, source_stem)


# --- magnitude extraction --------------------------------------------------
# Reuse the proven precision-guard shape from backfill_magnitudes.py: require a
# money/percent unit (kills bare `₹4,400` revenue fragments) and reject
# non-financial contexts (employees, count of stores, etc.).
# Standalone money: ₹/Rs./INR followed by digits + a unit word. The corpus
# uses both the ₹ symbol and the "Rs." / "INR" prefix; both must match. Note
# `Rs.2,75,972` has no space between the period and the digit, so the space
# after the prefix is optional (rs\.?\s*).
_INR_RE = re.compile(
    r"(?:₹\s?|rs\.?\s*|inr\s*)[\d,]+(?:\.\d+)?\s*"
    r"(?:crore[s]?|cr\b|lakh[s]?|bn\b|mn\b|billion|million)",
    re.I,
)
_USD_RE = re.compile(
    r"(?:usd\s|\$)\s?[\d,]+(?:\.\d+)?\s*(?:bn\b|mn\b|billion|million)",
    re.I,
)
# Range patterns (AVAIL-2 fix, near_duplicates-family): the range separator
# MUST stay an alternation `(?:[-–]|to)` and never a bracket class containing a
# space. A class like `[-–to ]` shares the space char with the flanking `\s*`,
# so a space run splits between the three quantifiers in O(m^2) ways and the two
# numeric anchors turn that cubic — measured ~8x per doubling before the fix (4
# s on a 1.6 KB line, ~500 s at 8 KB), reachable from any corpus document. The
# regression guard is tests/test_fuzz_regex.py (an adversarial input that takes
# ~10 s on the old class and ~1 ms here), NOT a sentence length cap: the corpus
# carries real metrics in sentences up to 3.2 KB, so any cap that bounds a cubic
# also drops real values — that trade is rejected by the eval gate.
_PCT_RE = re.compile(r"\b\d[\d,]*(?:\.\d+)?\s*(?:[-–]|to)\s*\d+(?:\.\d+)?\s*%|\b\d+(?:\.\d+)?\s*%")
_BPS_RE = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:[-–]|to)\s*\d+\s*(?:bps|basis points)|\b\d+(?:\.\d+)?\s*(?:bps|basis points)",
    re.I,
)
_GW_MW_RE = re.compile(r"\b\d[\d,]*(?:\.\d+)?\s*(?:gw|mw)\b", re.I)
# Multiples (5.3x debt-to-equity, 2.0x net debt/EBITDA). Only captured when a
# ratio context word is within ~25 chars — the bare "Nx" in prose is too often
# figurative ("100x demand", "10x productivity", "3x more productive") to
# capture unconditionally. The context gate keeps the financial-ratio uses.
_MULTIPLE_CONTEXT_RE = re.compile(
    r"(?:debt|ebitda|equity|turnover|multiple|times|ratio|cover|lever(?:age|ed)?)",
    re.I,
)
_MULTIPLE_RE = re.compile(r"\b\d+(?:\.\d+)?x\b")  # matched, then context-gated

# P3 perf: compiled patterns used in hot loops (were inline re.search/re.split
# per call — 50K+ invocations in extract_metrics alone).
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_PARAPHRASE_WS_RE = re.compile(r"\s+")
# Pre-compiled label classifiers for _label_from_window (were inline re.search).
_L_MARGIN = re.compile(r"\bmargin[s]?\b|\bebitda\b|\boperating margin\b")
_L_EBITDA = re.compile(r"\bebitda\b")
_L_REVENUE = re.compile(r"\brevenue\b|\bturnover\b|\bnet sales\b|\btopline\b|\btop line\b")
_L_PROFIT = re.compile(r"\bprofit\b|\bpat\b|\bnet income\b|\bearnings\b")
_L_CAPEX = re.compile(r"\bcapex\b|\bcapital expenditure\b|\bspend\b|\bsanctioned\b")
_L_AUM = re.compile(r"\baum\b|assets under management")
_L_ORDER = re.compile(r"\border book\b|\border-book\b|\border pipeline\b|\bbid pipeline\b")
_L_GROWTH = re.compile(r"\bgrowth\b|\byoy\b|\bcagr\b")
_L_MKT_SHARE = re.compile(r"\bmarket share\b")
_L_STAKE = re.compile(r"\bstake\b")
_L_DEBT = re.compile(r"\bdebt\b|\bborrowings?\b|\bnet debt\b")
_L_MARKET_CAP = re.compile(r"\bmarket cap\b|\bmarket capitalization\b")
# thin_tail S2.4 (2026-10-28): census of NULL-label source sentences —
# 1,634 recovered rows carried a recognizable noun the vocabulary missed
# ("RPO of X GW", "investment of INR X crore", "attrition was around X%",
# "operating capacity of X", "penetration closer to X%"). Census-backed
# additions; anything still unmatched stays NULL by design (#308 contract:
# the empty-NULL set is the "genuinely unlabeled" population).
_L_CAPACITY = re.compile(r"\bcapacit(?:y|ies)\b|\bcapa\b|\bgw\b|\bmw\b")
_L_INVESTMENT = re.compile(r"\binvest(?:ments?|ing|ed)?\b")
_L_RETURNS = re.compile(r"\broce\b|\broe\b|\breturn on\b|\broi\b")
_L_VOLUME = re.compile(r"\bvolume[s]?\b")
_L_ATTRITION = re.compile(r"\battrition\b")
_L_PENETRATION = re.compile(r"\bpenetration\b")
_L_UTILIZATION = re.compile(r"\butilization\b|\butilisation\b")
_L_DIVIDEND = re.compile(r"\bdividend[s]?\b")
_L_RPO = re.compile(r"\brpo\b")
_L_REALISATION = re.compile(r"\brealization\b|\brealisation\b")
# thin_tail D3 census round 2 (2026-10-29): re-run over the residual NULL set
# (1,946 rows = 1,875 prose + 71 HTML-table quotes; the HTML lane is tracked
# separately in the archived proposal §3b D3). Nine more census-backed nouns;
# credit_cost was censused and REJECTED — "provision coverage ratio stands a
# healthy 75%, with credit cost at 47 bps" parks the neighbor's noun in the
# figure's post-window, so the regex cannot bind honestly.
_L_NIM = re.compile(r"\bnims?\b|\bnet interest margin\b")
_L_BOOKINGS = re.compile(r"\bbookings?\b")
_L_TCV = re.compile(r"\b(?:tcv|total contract value|deal wins?)\b")
_L_LOAN_BOOK = re.compile(r"\bloan books?\b")
_L_CAPITAL_RAISE = re.compile(r"\bqip\b|\brais\w+[^.]{0,30}(?:equity|capital|funds?)\b")
_L_ARR = re.compile(r"\barr\b")
_L_GTV = re.compile(r"\bgtv\b")
_L_CD_RATIO = re.compile(r"\bcd ratio\b")
_L_SUM_ASSURED = re.compile(r"\bsum assured\b")

# Period tokens (FY / quarter / month-year) — reuse the derive_events shape.
_FY_RE = re.compile(r"\b(?:Q[1-4]\s*)?FY\s?\d{2,4}\b|\bQ[1-4]\s*CY\s?\d{2,4}\b", re.I)
_MONTH_YEAR_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(20\d{2})\b",
    re.I,
)

# Non-financial contexts to reject (precision guard: these are counts/employees,
# not money magnitudes — the dominant false-positive class in the corpus).
_NON_FINANCIAL_CONTEXT = re.compile(
    r"\b(employees?|stores?|outlets?|branches?|customers?|users?|subscribers?|"
    r"people|passengers?|units?|vehicles?|cars?|two-wheelers?|"
    r"stores opened|cities|countries|lives|beds|mw installed|screens?)\b",
    re.I,
)


_METRIC_LABEL_PATTERNS: list[tuple[re.Pattern, str]] = [
    (_L_REVENUE, "revenue"),
    (_L_PROFIT, "profit"),
    (_L_CAPEX, "capex"),
    (_L_AUM, "aum"),
    (_L_ORDER, "order_book"),
    (_L_GROWTH, "growth"),
    (_L_MKT_SHARE, "market_share"),
    (_L_MARKET_CAP, "market_capitalization"),
    (_L_STAKE, "stake"),
    (_L_DEBT, "debt"),
    (_L_CAPACITY, "capacity"),
    (_L_INVESTMENT, "investment"),
    (_L_RETURNS, "returns"),
    (_L_VOLUME, "volume"),
    (_L_ATTRITION, "attrition"),
    (_L_PENETRATION, "penetration"),
    (_L_UTILIZATION, "utilization"),
    (_L_DIVIDEND, "dividend"),
    (_L_RPO, "rpo"),
    (_L_REALISATION, "realisation"),
    (_L_NIM, "nim"),
    (_L_BOOKINGS, "bookings"),
    (_L_TCV, "tcv"),
    (_L_LOAN_BOOK, "loan_book"),
    (_L_CAPITAL_RAISE, "capital_raise"),
    (_L_ARR, "arr"),
    (_L_GTV, "gtv"),
    (_L_CD_RATIO, "cd_ratio"),
    (_L_SUM_ASSURED, "sum_assured"),
]


# S2 (quadratic_regex_sweep_and_cleanups): literal prefilter for
# _label_from_window. The ordered loop must stay as-is — it encodes list
# PRIORITY, and one joined alternation would switch to leftmost-match
# priority ("growth in order book" currently labels order_book; a joined
# alternation would label growth). So we keep the order and just ask once
# "could ANY classifier match?" with plain substring scans, which are ~26x
# cheaper than a 30-branch regex on a 26-char window.
#
# Each tuple holds one literal that EVERY match of that pattern must
# contain (a necessary condition, so a miss here is a guaranteed miss).
# The import-time check below turns "someone added a pattern and forgot the
# table" into a loud failure instead of a silently-narrowed prefilter.
_LABEL_PREFILTER: dict[re.Pattern, tuple[str, ...]] = {
    _L_MARGIN: ("margin", "ebitda"),
    _L_REVENUE: ("revenue", "turnover", "sales", "topline", "top line"),
    _L_PROFIT: ("profit", "pat", "income", "earnings"),
    _L_CAPEX: ("capex", "expenditure", "spend", "sanctioned"),
    _L_AUM: ("aum", "management"),
    _L_ORDER: ("order", "pipeline"),
    _L_GROWTH: ("growth", "yoy", "cagr"),
    _L_MKT_SHARE: ("market share",),
    _L_STAKE: ("stake",),
    _L_DEBT: ("debt", "borrowing"),
    _L_MARKET_CAP: ("market cap", "capitalization"),
    _L_CAPACITY: ("capacit", "capa", "gw", "mw"),
    _L_INVESTMENT: ("invest",),
    _L_RETURNS: ("roce", "roe", "return on", "roi"),
    _L_VOLUME: ("volume",),
    _L_ATTRITION: ("attrition",),
    _L_PENETRATION: ("penetration",),
    _L_UTILIZATION: ("utiliz", "utilis"),
    _L_DIVIDEND: ("dividend",),
    _L_RPO: ("rpo",),
    _L_REALISATION: ("realiz", "realis"),
    _L_NIM: ("nim", "interest margin"),
    _L_BOOKINGS: ("booking",),
    _L_TCV: ("tcv", "contract value", "deal win"),
    _L_LOAN_BOOK: ("loan book",),
    _L_CAPITAL_RAISE: ("qip", "rais"),
    _L_ARR: ("arr",),
    _L_GTV: ("gtv",),
    _L_CD_RATIO: ("cd ratio",),
    _L_SUM_ASSURED: ("sum assured",),
}

_LABEL_PREFILTER_TOKENS: tuple[str, ...] = tuple(
    dict.fromkeys(
        token
        for pat in (_L_MARGIN, *[pat for pat, _label in _METRIC_LABEL_PATTERNS])
        for token in _LABEL_PREFILTER.get(pat, ())
    )
)

_MISSING_PREFILTER = [
    pat.pattern
    for pat in (_L_MARGIN, *[pat for pat, _label in _METRIC_LABEL_PATTERNS])
    if not _LABEL_PREFILTER.get(pat)
]
if _MISSING_PREFILTER:  # pragma: no cover - guards future pattern additions
    raise RuntimeError(
        "derive_insights: _LABEL_PREFILTER needs a necessary literal for every "
        f"metric-label pattern; missing: {_MISSING_PREFILTER}"
    )


def _label_from_window(w: str) -> str | None:
    """Classify a lowered text window to a metric label. Returns None if no
    metric noun is present."""
    for token in _LABEL_PREFILTER_TOKENS:
        if token in w:
            break
    else:
        return None
    if _L_MARGIN.search(w):
        return "ebitda_margin" if _L_EBITDA.search(w) else "margin"
    for pat, label in _METRIC_LABEL_PATTERNS:
        if pat.search(w):
            return label
    return None


# Forward-tense markers for the guidance fallback (S4 census: 512 NULL rows
# carry these; the figure is a forward-looking quantity with no metric noun).
_FORWARD_LOOK_RE = re.compile(
    r"\b(?:expect\w*|target\w*|plan\w*|aim\w*|forecast\w*|project\w*|"
    r"estimat\w*|anticipat\w*|poised|going forward|should|would|will)\b",
    re.I,
)


def _classify_metric(sentence: str, value_raw: str, figure_pos: int) -> str | None:
    """Best-effort metric_label from the context AROUND the figure.

    The metric noun usually PRECEDES its figure in English ("Revenue grew
    23%", "EBITDA margin expanded 140bps"), so we classify from the preceding
    ~30 chars first and only fall back to a following window if that's empty.
    This keeps "Revenue grew 23% and EBITDA margin..." from mislabeling the
    23% as ebitda_margin. The verbatim ``source_quote`` is the ground truth;
    ``metric_label`` is a nullable convenience for grouping.
    """
    low = sentence.lower()
    is_guidance = "guidance" in low
    # Prefer the preceding window (noun before the number).
    pre_start = max(0, figure_pos - 30)
    pre = sentence[pre_start:figure_pos].lower()
    label = _label_from_window(pre)
    if label:
        return f"guidance_{label}" if is_guidance else label
    # Fall back to a small following window ("X% margin", "X% growth").
    post_end = min(len(sentence), figure_pos + len(value_raw) + 25)
    post = sentence[figure_pos:post_end].lower()
    label = _label_from_window(post)
    if label:
        return f"guidance_{label}" if is_guidance else label
    # Guidance-style figures with no identifiable metric noun still get a
    # recognizable label rather than NULL (thin_tail S4, 2026-10-29: the
    # fallback now covers the forward-TENSE marker set — "is expected",
    # "projected", "target by FY28", "will" — not just the literal word
    # "guidance"; the classifier docstring always promised guidance-STYLE).
    # The empty-NULL contract for genuinely unlabeled rows is preserved:
    # present-tense sentences with no metric noun stay NULL.
    if is_guidance or _FORWARD_LOOK_RE.search(low):
        return "guidance"
    return None


def _parse_value_num(value_raw: str, unit: str | None) -> float | None:
    """Extract a comparable numeric from a magnitude string (range lower bound)."""
    nums = _NUM_RE.findall(value_raw.replace("–", "-"))
    if not nums:
        return None
    try:
        return float(nums[0].replace(",", ""))
    except ValueError:
        return None


def _unit_of(value_raw: str) -> str | None:
    v = value_raw.lower()
    if _U_CRORE_RE.search(v):
        return "crore"
    if "lakh" in v:
        return "lakh"
    if "bps" in v or "basis point" in v:
        return "bps"
    if "%" in v:
        return "percent"
    if _U_BN_RE.search(v) and ("$" in v or "usd" in v):
        return "bn_usd"
    if _U_MN_RE.search(v) and ("$" in v or "usd" in v):
        return "mn_usd"
    if _U_GW_RE.search(v):
        return "gw"
    if _U_MW_RE.search(v):
        return "mw"
    if v.endswith("x"):
        return "x"
    return None


def _create_metric(
    section: CompanySection,
    edition_title: str,
    source_stem: str,
    sentence: str,
    value_raw: str,
    m: re.Match,
) -> Metric:
    """Create a Metric from a matched financial figure."""
    unit = _unit_of(value_raw)
    period_m = _FY_RE.search(sentence) or _MONTH_YEAR_RE.search(sentence)
    period = period_m.group(0).strip() if period_m else None
    return Metric(
        entity=section.canonical_name,
        value_raw=value_raw,
        metric_label=_classify_metric(sentence, value_raw, m.start()),
        value_num=_parse_value_num(value_raw, unit),
        unit=unit,
        period=period,
        as_of_edition=edition_title,
        source_quote=sentence,
        source_ref=f"{METRICS_PREFIX}{source_stem}:{section.heading_line}",
    )


def _extract_metrics_from_sentence(
    section: CompanySection,
    edition_title: str,
    source_stem: str,
    sentence: str,
    seen_spans: set[tuple[str, str]],
) -> list[Metric]:
    """Extract metrics from a single sentence."""
    metrics: list[Metric] = []
    for pat in (_INR_RE, _USD_RE, _BPS_RE, _PCT_RE, _GW_MW_RE, _MULTIPLE_RE):
        for m in pat.finditer(sentence):
            value_raw = m.group(0).strip()
            if pat is _MULTIPLE_RE:
                ctx_start = max(0, m.start() - 25)
                ctx_end = min(len(sentence), m.end() + 25)
                if not _MULTIPLE_CONTEXT_RE.search(sentence[ctx_start:ctx_end]):
                    continue
            key = (value_raw, sentence[:60])
            if key in seen_spans:
                continue
            seen_spans.add(key)
            metrics.append(
                _create_metric(section, edition_title, source_stem, sentence, value_raw, m)
            )
    return metrics


def extract_metrics(
    section: CompanySection,
    edition_title: str,
    source_stem: str,
) -> list[Metric]:
    """Extract financial magnitudes from a section's concall prose.

    Scans each quote + paraphrase for ₹/$/INR/USD + unit, %, bps, GW/MW, and
    multiples. Applies the non-financial-context reject filter (employees,
    stores, units) to kill the dominant false-positive class.
    """
    metrics: list[Metric] = []
    body = section.body
    concall_m = _CONCALL_HEADING_RE.search(body)
    if concall_m:
        body = body[concall_m.end() :]
    seen_spans: set[tuple[str, str]] = set()
    for line in body.splitlines():
        line = line.strip()
        if not line or len(line) < 15:
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            sentence = sentence.strip()
            if len(sentence) < 12:
                continue
            if _NON_FINANCIAL_CONTEXT.search(sentence):
                continue
            metrics.extend(
                _extract_metrics_from_sentence(
                    section, edition_title, source_stem, sentence, seen_spans
                )
            )
    return metrics


# =========================================================================== #
# STAGE 2 — edition title + entity resolution                                 #
# =========================================================================== #
def _edition_title(stem: str, content: str) -> str:
    """Derive the edition title for ``as_of_edition`` + the note heading.

    Prefers the newsletter's H1 (the documented convention, markdown_parse.md);
    falls back to the filename stem with underscores/spaces normalized.

    concall_title_edition_normalisation D8: an H1 in the ``[Company | Cap |
    Sector]`` concall-header shape (or one that just repeats the stem) is NOT
    an edition title — return the stem itself, the canonical key that
    resolves exactly. Keeps diseased H1s out of the edition display-title
    surface and out of verbatim-straggler range.
    """
    body = _FM_RE.sub("", content, count=1)
    h1 = _H1_TITLE_RE.match(body)
    if h1:
        title = h1.group(1).strip()
        # Drop a trailing edition tag if the H1 is just the newsletter name.
        if is_concall_header(title) or title == stem:
            return stem
        if 3 <= len(title) <= 80:
            return title
    return stem.replace("_", " ").strip()


def _resolve_entities(conn, sections: list[CompanySection]) -> dict[str, str]:
    """Map each section's canonical_name -> the actual entities.name row.

    The parser canonicalizes headings (strips Ltd/Limited); the DB may hold the
    entity under a slightly different name. Resolve case-insensitively, then by
    normalized_name, so quotes/metrics land on the right entity row.
    """
    if not sections:
        return {}
    names = {s.canonical_name for s in sections}
    # Exact (case-insensitive) match.
    placeholders = ",".join("?" for _ in names)
    rows = conn.execute(
        f"SELECT name FROM entities WHERE name COLLATE NOCASE IN ({placeholders}) "  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
        f"AND entity_type='company'",
        tuple(names),
    ).fetchall()
    resolved: dict[str, str] = {}
    matched_db_names = {r["name"] for r in rows}
    # Build a case-insensitive lookup from canonical -> db name.
    db_by_lower = {n.lower(): n for n in matched_db_names}
    for cn in names:
        if cn.lower() in db_by_lower:
            resolved[cn] = db_by_lower[cn.lower()]
    # Resolve the rest via normalized_name (the entities-table sync key).
    unresolved = names - set(resolved.keys())
    if unresolved:
        placeholders = ",".join("?" for _ in unresolved)
        rows = conn.execute(
            f"SELECT normalized_name, name FROM entities "  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            f"WHERE normalized_name COLLATE NOCASE IN ({placeholders}) "
            f"AND entity_type='company'",
            tuple(unresolved),
        ).fetchall()
        norm_to_name = {(r["normalized_name"] or "").lower(): r["name"] for r in rows}
        for cn in list(unresolved):
            if cn.lower() in norm_to_name:
                resolved[cn] = norm_to_name[cn.lower()]
    return resolved


# =========================================================================== #
# STAGE 3 — persist                                                            #
# =========================================================================== #
def _edition_stem(edition: str | None, index: dict | None, memo: dict[str, str]) -> str | None:
    """Canonical edition STEM for a display-title ``as_of_edition`` value.

    No index (tests / direct callers) or unresolvable title -> the value is
    stored verbatim (the honest-miss discipline of the OKF backfill).
    """
    if edition is None or index is None:
        return edition
    cached = memo.get(edition)
    if cached is not None:
        return cached
    p = resolve_edition_string(edition, index)
    stem = p.stem if p is not None else edition
    memo[edition] = stem
    return stem


def _edition_date_fields(
    edition: str | None,
    index: dict | None,
    memo: dict[str, tuple[str | None, str | None, str | None]],
) -> tuple[str | None, str | None, str | None]:
    """(valid_from, date_precision, date_source) for an edition title.

    The edition note's PRINTED masthead issue date is the edition's own
    date (``date_edges.parse_issue_date`` over the full note body). A note
    that prints no date stays undated (None, None, None): the git add date
    is NOT a fallback, because 80+ Chatter notes share one backfill commit
    (2026-08-15) and borrowing it would date a whole corpus wrong.
    """
    if edition is None:
        return None, None, None
    cached = memo.get(edition)
    if cached is not None:
        return cached
    out: tuple[str | None, str | None, str | None] = (None, None, None)
    note = resolve_edition_string(edition, index) if index is not None else None
    if note is not None:
        try:
            printed = parse_issue_date(
                note.read_text(encoding="utf-8", errors="replace"), scan_lines=None
            )
        except OSError:
            printed = None
        if printed:
            out = (printed, _precision_of_iso(printed), "printed_issue_date")
    memo[edition] = out
    return out


def _precision_of_iso(iso: str) -> str:
    """day|month|year from an ISO date's shape (mirrors events.date_precision)."""
    if iso[5:10] == "01-01":
        return "year"
    if iso[8:10] == "01":
        return "month"
    return "day"


_INSERT_QUOTE_SQL = """
INSERT INTO quotes
    (entity, quote_text, paraphrase, speaker_name, speaker_title,
     as_of_edition, source_ref, properties,
     valid_from, valid_to, date_precision, date_source)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_INSERT_METRIC_SQL = """
INSERT INTO company_metrics
    (entity, metric_label, value_raw, value_num, unit, period,
     as_of_edition, source_quote, source_ref, properties)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_QUOTE_CONTENT_COLS = (
    "entity",
    "quote_text",
    "paraphrase",
    "speaker_name",
    "speaker_title",
    "as_of_edition",
    "source_ref",
    "properties",
    "valid_from",
    "valid_to",
    "date_precision",
    "date_source",
)
_METRIC_CONTENT_COLS = (
    "entity",
    "metric_label",
    "value_raw",
    "value_num",
    "unit",
    "period",
    "as_of_edition",
    "source_quote",
    "source_ref",
    "properties",
)


def _stable_prefix_replace(
    conn,
    table: str,
    prefix: str,
    cols: tuple[str, ...],
    insert_sql: str,
    new_rows: list[tuple],
) -> ReplaceResult:
    """Prefix-scoped replace preserving id/created_at of unchanged rows.

    Thin alias of ``helpers.core.stable_write.stable_prefix_replace``
    (extracted 2026-08-22 when derive_events adopted the same contract);
    kept as a private name so the apply_quotes/apply_metrics call sites
    and their tests are untouched. Returns the ``ReplaceResult`` breakdown
    (inserted / kept / deleted); the dry-run counterpart is
    ``stable_prefix_diff``.
    """
    return stable_prefix_replace(conn, table, prefix, cols, insert_sql, new_rows)


def apply_quotes(
    quotes: list[Quote], *, conn=None, dry_run: bool = True, index: dict | None = None
) -> ReplaceResult:
    """Persist quotes — prefix-scoped stable replace of derived rows.

    Hand-seeded rows (``manual:`` / other prefixes) are preserved, and a
    re-apply with unchanged content keeps every row's id and created_at
    (see ``_stable_prefix_replace``). With ``index`` (edition_index
    norm-key map), the stored ``as_of_edition`` is the canonical edition
    STEM (okf_activation F0 — joinable to ``entities.name`` /
    ``sources[].id``); unresolvable titles are stored verbatim (honest
    miss). The in-memory field keeps the display title — render headings
    key on it.

    Returns the ``ReplaceResult`` breakdown. In ``dry_run`` the diff is
    computed read-only against the table (same content match, no writes),
    so a converged scan reports ``(0, N, 0)`` instead of pretending every
    scanned row would be written.
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    stem_memo: dict[str, str] = {}
    # S4 dedup: an edition may repeat a quote across regions (summary +
    # transcript, two catch-all headings) — the table's UNIQUE(entity,
    # quote_text, as_of_edition) is the arbiter; keep the first occurrence.
    seen: set[tuple[str, str, str | None]] = set()
    uniq: list[Quote] = []
    for q in quotes:
        key = (q.entity, q.quote_text, q.as_of_edition)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(q)
    quotes = uniq
    date_memo: dict[str, tuple[str | None, str | None, str | None]] = {}
    rows: list[tuple] = []
    for q in quotes:
        # v18: the quote inherits its edition note's date unless the caller
        # already stamped one (an explicit date always wins).
        if q.valid_from is None:
            vf, prec, src = _edition_date_fields(q.as_of_edition, index, date_memo)
        else:
            vf, prec, src = q.valid_from, q.date_precision, q.date_source
        rows.append(
            (
                q.entity,
                q.quote_text,
                q.paraphrase,
                q.speaker_name,
                q.speaker_title,
                _edition_stem(q.as_of_edition, index, stem_memo),
                q.source_ref,
                json.dumps(q.properties, ensure_ascii=False, sort_keys=True),
                vf,
                q.valid_to,
                prec,
                src,
            )
        )
    new_rows = rows
    try:
        if dry_run:
            return stable_prefix_diff(conn, "quotes", QUOTES_PREFIX, _QUOTE_CONTENT_COLS, new_rows)
        with conn:
            return _stable_prefix_replace(
                conn,
                "quotes",
                QUOTES_PREFIX,
                _QUOTE_CONTENT_COLS,
                _INSERT_QUOTE_SQL,
                new_rows,
            )
    finally:
        if own_conn:
            conn.close()


def apply_metrics(
    metrics: list[Metric], *, conn=None, dry_run: bool = True, index: dict | None = None
) -> ReplaceResult:
    """Persist company_metrics — prefix-scoped stable replace of derived
    rows (same contract as ``apply_quotes``)."""
    own_conn = conn is None
    if own_conn:
        conn = connect()
    stem_memo: dict[str, str] = {}
    new_rows = [
        (
            m.entity,
            m.metric_label,
            m.value_raw,
            m.value_num,
            m.unit,
            m.period,
            _edition_stem(m.as_of_edition, index, stem_memo),
            m.source_quote,
            m.source_ref,
            json.dumps(m.properties, ensure_ascii=False, sort_keys=True),
        )
        for m in metrics
    ]
    try:
        if dry_run:
            return stable_prefix_diff(
                conn, "company_metrics", METRICS_PREFIX, _METRIC_CONTENT_COLS, new_rows
            )
        with conn:
            return _stable_prefix_replace(
                conn,
                "company_metrics",
                METRICS_PREFIX,
                _METRIC_CONTENT_COLS,
                _INSERT_METRIC_SQL,
                new_rows,
            )
    finally:
        if own_conn:
            conn.close()


# =========================================================================== #
# STAGE 4 — render auto blocks into company notes                             #
# =========================================================================== #
def render_chatter_block(
    edition: str,
    quotes: list[Quote],
    index: dict | None = None,
    memo: dict | None = None,
) -> str:
    """Render the auto ``## The Chatter — <edition>`` markdown block.

    Shape mirrors the documented edition block (markdown_parse.md:310) so it
    renders identically to a human-written block; the sentinel HTML comments
    are invisible in Obsidian.

    With ``index`` (edition_index map), each quote attribution carries a
    per-claim footnote (okf_readside N1): ``— Name, Title [^chatter-<stem>]``
    plus one definition inside the block —
    ``[^chatter-<stem>]: <edition title> — [[<stem>]]``. IDs are
    ``chatter-``-namespaced so hand-written footnotes can never collide; an
    unresolvable edition gets NO footnotes (honest miss, same discipline as
    the sources splice). ``memo`` is the shared resolve_edition_string cache.
    """
    stem: str | None = None
    if index is not None:
        p = resolve_edition_string(edition, index, memo)
        if p is not None:
            stem = p.stem
    footnote = f" [^chatter-{stem}]" if stem else ""
    display = _normalize_chatter_edition(edition)
    lines = [_BEGIN, "", f"## The Chatter — {display}", ""]
    lines.append(
        f"<!-- Auto-generated by derive_insights.py from the {display} concall. "
        f"Edit the paraphrase/quote selection by replacing this block with a "
        f"hand-written `## The Chatter — {display}` section (this sentinel-"
        f"wrapped block is refreshed on each `--apply` run of this script). -->"
    )
    lines.append("")
    # Render hygiene (derive_insights_render_hygiene S1): section-context
    # markers orient triage once per distinct heading — not once per quote.
    # No single-heading skip: for sector/catch-all rows the marker is the
    # only provenance (quote_capture_s4 TestSectorRender pins this) — even
    # a lone heading carries information the block heading lacks.
    emitted_headings: set[str] = set()
    for q in quotes:
        # S4 provenance: sector/catch-all rows carry their raw source
        # heading so triage = read the note, decide the real home.
        sec_heading = q.properties.get("heading") if q.properties else None
        if sec_heading and sec_heading not in emitted_headings:
            # MD037 guard: literal asterisks in heading text would pair with
            # the emphasis wrap (catch-all key-figure lines carry `Label:**`).
            safe_heading = sec_heading.replace("*", "")
            lines.append(f"- *[{safe_heading}]*")
            lines.append("")
            emitted_headings.add(sec_heading)
        if q.paraphrase:
            # Ellipsis INSIDE the emphasis: the [:140] cut can land on a
            # space, and `text **…` detaches the closing marker (broken
            # emphasis, md-lint MD037); `text…**` always closes cleanly.
            p_text = q.paraphrase[:140].rstrip()
            p_text = p_text.replace("*", "\\*")  # inner `**` breaks the wrap
            # Render hygiene (S2): a paraphrase captured from a markdown
            # subheading would render as a live heading inside the bullet.
            p_text = p_text.lstrip("#").lstrip()
            if p_text:
                lines.append(f"- **{p_text}…**" if len(q.paraphrase) > 140 else f"- **{p_text}**")
                lines.append("")
        # Quote block (Obsidian blockquote).
        quote_display = q.quote_text if len(q.quote_text) <= 280 else (q.quote_text[:277] + "…")
        lines.append(f'> "{quote_display}"')
        if q.speaker_name or q.speaker_title:
            parts = [p for p in (q.speaker_name, q.speaker_title) if p]
            lines.append(f"> — {', '.join(parts)}{footnote}")
        lines.append("")
    if stem:
        lines.append(f"[^chatter-{stem}]: {edition} — [[{stem}]]")
        lines.append("")
    lines.append(f"*Source: The Chatter — {display}*")
    lines.extend(["", _END, ""])
    return "\n".join(lines)


def _auto_region_spans(text: str) -> list[tuple[int, int]]:
    """Maximal (start, end) spans of top-level auto-block regions.

    Stack-walks the BEGIN/END markers (mirrors
    enrich_from_yfinance._auto_region_spans) — a non-greedy regex pairs the
    outer BEGIN with the FIRST inner END whenever regions nest, which is
    how insertion points kept landing inside sibling regions.
    """
    spans: list[tuple[int, int]] = []
    stack: list[int] = []
    for m in _AUTO_MARKER_RE.finditer(text):
        if m.group(1) == "BEGIN":
            stack.append(m.start())
        elif stack:
            start = stack.pop()
            if not stack:  # outermost pair closed
                spans.append((start, m.end()))
        # END without BEGIN: corrupted note — ignore that marker
    return spans


def _outside_auto_regions(text: str, pos: int) -> int:
    """``pos`` moved before any auto-block region that contains it.

    Insertion points keyed on headings (``## The Chatter`` …) regularly
    resolve to a heading INSIDE an existing sentinel region — inserting
    there splits the region's BEGIN from its heading and stacks degenerate
    markers (2026-08-19: 66 notes). Inserting before the whole region
    keeps every block intact and adjacent.
    """
    for start, end in _auto_region_spans(text):
        if start <= pos < end:
            return start
    return pos


def _find_insertion_point(text: str) -> int:
    """Where to insert the auto chatter block in a company note.

    Before the first existing curated `## The Chatter` / `## Key Insights` /
    `## Management Insights` / `## Newsletter synthesis` heading if present
    (keeps the auto block adjacent to related content); otherwise at end.
    The position is bumped OUT of any auto region — a heading match inside
    a sibling region must not split it.
    """
    m = _INSERT_HEADING_RE.search(text)
    if m:
        return _outside_auto_regions(text, m.start())
    return len(text)


def _existing_hand_block_for_edition(text: str, edition: str) -> bool:
    """True iff a NON-sentinel `## The Chatter — <edition>` heading exists.

    The curation-safety gate: a hand/agent-written block for this edition means
    we skip the auto block entirely (never clobber human work).
    """
    # Strip sentinel-wrapped auto blocks first, then look for the heading.
    stripped = _AUTO_BLOCK_RE.sub("", text)
    m = _CHATTER_HEADING_RE.search(stripped)
    if not m:
        return False
    return m.group(1).strip().lower() == edition.strip().lower()


class _ChatterPlan:
    """Per-note chatter block plan (S2): the O(note) work runs ONCE.

    Builds a span map ``edition -> (start, end)`` from a single
    ``_AUTO_BLOCK_RE.finditer`` over the note plus a once-computed
    hand-written-heading gate (the same
    ``_AUTO_BLOCK_RE.sub`` + ``_CHATTER_HEADING_RE.search`` semantics as
    ``_existing_hand_block_for_edition`` — evaluated a single time because
    sentinel-interior mutations cannot change the stripped text). Each
    ``apply`` then acts on the in-memory text with O(block) work — no
    repeated whole-note regex passes.

    After a mutating splice the span map is invalidated and lazily
    rebuilt on the next apply ("moved" editions are rare).
    """

    def __init__(self, text: str):
        self.text = text
        self._hand_editions = self._build_hand_editions(text)
        self._spans: dict[str, tuple[int, int]] | None = None
        self._scan()

    @staticmethod
    def _build_hand_editions(text: str) -> frozenset[str]:
        # thin_tail S5: normalize like every other edition comparison — a
        # hand-written doubled heading ("— The Chatter: X") must cover the
        # raw edition string the same way the auto-span match does.
        stripped = _AUTO_BLOCK_RE.sub("", text)
        return frozenset(
            _normalize_chatter_edition(m.group(1)).strip().lower()
            for m in _CHATTER_HEADING_RE.finditer(stripped)
        )

    def _scan(self) -> None:
        spans: dict[str, tuple[int, int]] = {}
        for m in _AUTO_BLOCK_RE.finditer(self.text):
            ed = _edition_of_block(m.group(0))
            if ed is not None:
                spans[_normalize_chatter_edition(ed).strip().lower()] = (
                    m.start(),
                    m.end(),
                )
        self._spans = spans

    def _invalidate(self) -> None:
        self._spans = None

    def apply(self, edition: str, new_block: str) -> tuple[str, bool]:
        """Apply one edition's chatter render to self.text.

        Returns ``(new_text, changed)`` with the same contract as
        ``_replace_or_insert_block`` (curation-safety first, then
        refresh-or-insert with nested-block rescue).
        """
        norm = _normalize_chatter_edition(edition).strip().lower()
        if norm in self._hand_editions:
            return (self.text, False)
        spans = self._spans
        if spans is None:
            self._scan()
            spans = self._spans
            if spans is None:
                spans = {}
        span = spans.get(norm)
        if span is not None:
            s, e = span
            if self.text[s:e] == new_block:
                # Byte-identical idempotency guard — now block-local.
                return (self.text, False)
            # Differing block: rescue any foreign auto-blocks nested inside.
            rescued = _extract_nested_blocks(self.text[s:e])
            if rescued is None:
                return (self.text, False)  # unbalanced sentinels — never risk content
            replacement = (
                ("\n\n".join(b.rstrip() for b in rescued) + "\n\n" + new_block)
                if rescued
                else new_block
            )
            self.text = self.text[:s] + replacement + self.text[e:]
            self._invalidate()
            return (self.text, True)
        # No auto block for this edition: insert a new one (same semantics
        # as _replace_or_insert_block — other editions' blocks are never
        # evicted).
        idx = _find_insertion_point(self.text)
        prefix = self.text[:idx]
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n" if prefix.endswith("\n") else "\n\n"
        self.text = prefix + new_block + self.text[idx:]
        self._invalidate()
        return (self.text, True)


# thin_tail S5 (2026-10-29): editions whose H1 title itself began with
# "The Chatter:" produced doubled headings ("## The Chatter — The Chatter: X"
# — 660 in the corpus census). Normalization strips the redundant prefix from
# the DISPLAY only; the raw edition string stays the as_of_edition key, so
# both the renderer and the block-match comparison normalize before compare.
_CHATTER_PREFIX_RE = re.compile(r"^the chatter\s*[:\u2014-]\s*", re.IGNORECASE)


def _normalize_chatter_edition(edition: str) -> str:
    """Display form of an edition title: leading "The Chatter:" stripped."""
    return _CHATTER_PREFIX_RE.sub("", edition, count=1)


def _edition_of_block(blk: str) -> str | None:
    """The edition title of an auto-block's ``## The Chatter — <edition>`` heading.

    Shared by ``_replace_or_insert_block`` and ``_ChatterPlan``. ``None``
    when the block has no (parseable) chatter heading.
    """
    hm = _CHATTER_HEADING_RE.search(blk)
    return hm.group(1).strip() if hm else None


def _replace_or_insert_block(text: str, edition: str, new_block: str) -> tuple[str, bool]:
    """Refresh the sentinel-wrapped block for ``edition`` or insert a new one.

    Returns ``(new_text, changed)``. If a hand-written block for this edition
    exists, returns ``(text, False)`` (curation-safety: do not clobber).
    Replacing an existing chatter region first RESCUES any foreign
    auto-blocks nested inside it (key-figures / yfinance profile) and
    re-places them before this block — see :func:`_extract_nested_blocks`;
    unbalanced nested sentinels skip the replacement rather than risk
    destroying content.
    """
    if _existing_hand_block_for_edition(text, edition):
        return (text, False)
    # Replace any existing sentinel-wrapped block whose heading matches this
    # edition (refresh on re-run). The DOTALL match spans the whole block.
    pattern = _AUTO_BLOCK_RE

    def _swap(m) -> tuple[str, bool]:
        rescued = _extract_nested_blocks(m.group(0))
        if rescued is None:
            return (text, False)  # unbalanced sentinels — never risk content
        replacement = (
            ("\n\n".join(b.rstrip() for b in rescued) + "\n\n" + new_block)
            if rescued
            else new_block
        )
        new_text = text[: m.start()] + replacement + text[m.end() :]
        if new_text == text:
            # Byte-identical re-render (idempotency guard #139): the note's
            # block already matches what the current renderer produces.
            return (text, False)
        return (new_text, True)

    matches = list(pattern.finditer(text))
    for m in matches:
        # Edition compare is strip/case-normalised like the hand-block gate
        # above: the heading regex's ``(.+?)\s*$`` captures the EMPTY string
        # for an all-whitespace edition char (\x85 NEL is Unicode \s), so a
        # raw == here made the renderer re-insert a fresh block on EVERY run
        # (unbounded duplication; found by test_fuzz_derive_insights_regions
        # 2026-08-22).
        ed_of_blk = _edition_of_block(m.group(0))
        if (
            ed_of_blk is not None
            and _normalize_chatter_edition(ed_of_blk).strip().lower()
            == _normalize_chatter_edition(edition).strip().lower()
        ):
            return _swap(m)
    # No auto block for THIS edition: insert a new one. Other editions'
    # auto blocks are NEVER evicted (a note accumulates one block per
    # scanned edition) — the old matches[0] swap made the last-rendered
    # edition destroy a sibling's block whenever a note had quotes from
    # 2+ editions, silently dropping that edition's chatter AND starving
    # the sources splice, so --stale-only re-forced the render forever
    # (2026-08-19: the 31-note non-convergence). Repeated runs stay
    # idempotent: each edition replaces only its own block.
    idx = _find_insertion_point(text)
    prefix = text[:idx]
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n" if prefix.endswith("\n") else "\n\n"
    new_text = prefix + new_block + text[idx:]
    return (new_text, True)


def _markers_balanced(text: str) -> bool:
    """Equal BEGIN/END auto-marker counts (the cheap degenerate-structure
    invariant — stacked BEGINs with orphaned bodies keep counts equal, but
    a COUNT break always means the render mangled regions)."""
    kinds = [m.group(1) for m in _AUTO_MARKER_RE.finditer(text)]
    return kinds.count("BEGIN") == kinds.count("END")


def _balanced_or_skipped(original: str, new: str, name: str) -> bool:
    """Belt-and-suspenders write gate (2026-08-19): refuse a render that
    would break the auto-marker balance of a previously-balanced note."""
    if _markers_balanced(original) and not _markers_balanced(new):
        print(
            f"WARNING: {name}: render would leave unbalanced auto "
            f"markers — write skipped, note left unchanged.",
            file=sys.stderr,
        )
        return False
    return True


def _by_path(
    path_by_entity: dict[str, str],
    items_by_entity: dict,
) -> dict[str, list]:
    """Regroup per-entity data by note path; preserves entity insertion order.

    ``items_by_entity`` maps entity_name -> per-entity payload (dict of
    editions for chatter, list of metrics for key-figures).  Returns
    ``{file_path: [(entity, payload), ...]}`` with entities in iteration
    order of ``items_by_entity``.  Entities with no ``file_path`` are
    silently dropped (same as the old per-entity loop's ``continue``).
    """
    out: dict[str, list] = {}
    for entity, payload in items_by_entity.items():
        fp = path_by_entity.get(entity)
        if fp:
            out.setdefault(fp, []).append((entity, payload))
    return out


def _paths_by_entity(conn, entities: list[str]) -> dict[str, str]:
    """entity -> repo-relative note path (shared by both note renderers).

    Containment (snapshot_restore_sql_injection S4): ``file_path`` is a DB
    string that becomes a read+write filesystem join in the renderers; a
    row whose resolved path escapes the vault is skipped loudly.
    """
    if not entities:
        return {}
    placeholders = ",".join("?" for _ in entities)
    rows = positional_rows(
        conn.execute(
            f"SELECT name, file_path FROM entities WHERE name IN ({placeholders}) "  # noqa: S608  # parameterized; interpolated parts are `?`-clauses / schema-constant identifiers
            f"AND file_path IS NOT NULL",
            tuple(entities),
        )
    )
    vault = (PROJECT_ROOT / "findata").resolve()
    paths: dict[str, str] = {}
    for r in rows:
        name, rel = r[0], r[1]
        if not (PROJECT_ROOT / rel).resolve().is_relative_to(vault):
            print(
                f"WARNING: skipping {name!r}: entities.file_path "
                f"{rel!r} resolves outside findata/ (tampered row?)",
                file=sys.stderr,
            )
            continue
        paths[name] = rel
    return paths


def render_notes(  # noqa: C901
    quotes_by_entity_edition: dict,
    *,
    dry_run: bool = True,
    conn=None,
    stale_only: bool = False,
    index: dict | None = None,
) -> tuple[int, int, int]:
    """Render auto chatter blocks into company notes.

    ``quotes_by_entity_edition`` maps ``(entity_name, edition)`` -> list[Quote].
    Notes are grouped by file path; shared notes (e.g. the catch-all
    Quotes.md) are read / gated / spliced / written once.  For each
    entity-group, refreshes every edition block that has quotes, then
    splices newly referenced editions into frontmatter ``sources[]``
    (okf_sources_maintenance §3.2a). The splice runs even when every block
    is byte-identical — a note whose only delta is new sources gets the
    repair write (and its ``stale_after`` recompute) rather than forcing a
    full re-render on every subsequent run. Returns ``(written, skipped,
    gated)`` — notes written/would-write (block and/or sources change),
    edition blocks skipped because a hand-written block for that edition
    was preserved, and notes gated out by ``stale_only``.

    ``index`` is the edition_index norm-key -> source-note map; built from
    ``PROJECT_ROOT/findata`` when omitted.
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    written = 0
    skipped = 0
    gated = 0
    try:
        # Resolve entity -> file_path once.
        path_by_entity = _paths_by_entity(conn, list({e for e, _ in quotes_by_entity_edition}))
        if not path_by_entity:
            return (0, 0, 0)
        vault = PROJECT_ROOT / "findata"
        if index is None:
            index = source_note_index(vault)
        stem_memo: dict[str, str | None] = {}
        res_memo: dict[str, Path | None] = {}

        # Group quotes by entity, then regroup by note path.
        # Shared notes (e.g. the catch-all Quotes.md) are read / gated /
        # spliced / written once instead of once per entity.
        by_entity: dict[str, dict[str, list[Quote]]] = {}
        for (entity, edition), qs in quotes_by_entity_edition.items():
            by_entity.setdefault(entity, {})[edition] = qs
        by_path = _by_path(path_by_entity, by_entity)

        for file_path, entities in by_path.items():
            p = PROJECT_ROOT / file_path
            if not p.exists():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            original_text = text
            # One frontmatter parse per note, shared by gate + splice
            # (invariant: block ops below never touch the FM region).
            fm_once = _load_frontmatter_path(p, text)
            # --stale-only gate: one decision per NOTE (covers all its
            # edition blocks — the evidence basis is note-level sources[]).
            # Merged stems across all entities sharing this path match the
            # apply-mode end state (§3.2b).
            merged_stems: set[str] = set()
            for _, edict in entities:
                merged_stems.update(_scanned_stems(edict, index, stem_memo))
            gated_candidate = stale_only and (
                _stale_only_skip(text, frozenset(merged_stems), fm=_gate_fm(p, text, fm_once))
                is True
            )
            # Render ALL editions that have quotes (one auto block per
            # edition scanned, so a note accumulates its edition history).
            # Entities apply sequentially on the same text — preserves
            # today's last-entity-wins semantics for shared notes byte-for-byte.
            # S2: the per-note block plan does the O(note) work ONCE
            # (span map + hand-block gate); each edition's apply is O(block).
            plan = _ChatterPlan(text)
            text_changed = False
            for _, edict in entities:
                for edition, qs in edict.items():
                    if not qs:
                        continue
                    # Dedup identical quotes within the edition (same quote_text).
                    seen: set[str] = set()
                    unique = []
                    for q in qs:
                        if q.quote_text in seen:
                            continue
                        seen.add(q.quote_text)
                        unique.append(q)
                    new_block = render_chatter_block(edition, unique, index, res_memo)
                    text, changed = plan.apply(edition, new_block)
                    if changed:
                        text_changed = True
                    else:
                        skipped += 1
            text = plan.text
            # Splice sources[] even when no block changed (convergence: a
            # gated-clean note with new evidence absorbs it here, once).
            # fm_once is still current: block ops never touch FM.
            text, sources_changed = _splice_sources(text, index, vault, memo=res_memo, fm=fm_once)
            if not (text_changed or sources_changed):
                if gated_candidate:
                    gated += 1
                continue
            if not _balanced_or_skipped(original_text, text, p.name):
                skipped += 1
                continue
            if dry_run:
                written += 1
            else:
                # OKF: the note changed -> bump generated/stale_after in the
                # note's frontmatter (bump recomputes stale_after from the
                # spliced sources; preserves verified + all other keys; no-op
                # when the note has no frontmatter).
                text = bump_generated(text, _OKF_ACTOR)
                if not text.endswith("\n"):
                    text += "\n"  # notes terminate with a newline (md-lint MD047)
                p.write_text(text, encoding="utf-8")
                written += 1
    finally:
        if own_conn:
            conn.close()
    return (written, skipped, gated)


# --- Key Figures (auto) block ---------------------------------------------
# A second sentinel-wrapped section per company note that surfaces the captured
# financial magnitudes. Separate sentinels from the chatter block so the two
# refresh independently. Like the chatter block, it never touches curated
# `## Financial Performance` / `## Key Metrics` sections (different heading).
_KF_BEGIN = "<!-- BEGIN auto key figures (derive_insights.py) -->"
_KF_END = "<!-- END auto key figures -->"
_KF_HEADING = "## Key Figures (auto)"
_KF_PATTERN = re.compile(re.escape(_KF_BEGIN) + r".*?" + re.escape(_KF_END) + r"\n?", re.DOTALL)

# Foreign auto-blocks can collide into a sibling renderer's sentinel region:
# enrich_from_yfinance shares the "after ## Company Overview" insertion anchor
# with both renderers, and the two derive_insights insertion heuristics can
# interleave so the key-figures region sits INSIDE the chatter sentinels. A
# naive BEGIN→END substitution then destroys everything nested in the region —
# the 2026-08-10 profile-stripping incident (KF side) and the 2026-08-19
# incident where the chatter renderer deleted the KF block + profile from 58
# notes (the metrics pass re-inserted an identical KF block, so only the
# profile was visibly lost). Both _replace_or_insert_* paths now rescue nested
# foreign blocks via _extract_nested_blocks before replacing a region.
_AUTO_MARKER_RE = re.compile(r"<!--\s*(BEGIN|END)\s+auto\b.*?-->", re.DOTALL)


def _extract_nested_blocks(region: str) -> list[str] | None:
    """Maximal complete auto-blocks nested inside one sentinel region.

    ``region`` is a renderer's full BEGIN→END span (own markers included).
    A stack walk pairs the markers; blocks closed while the region's own
    BEGIN is still open are direct children, returned verbatim with their
    own nested content intact (deeper pairs are contained in a returned
    span — never returned separately, never duplicated). Returns None when
    the nested markers are unbalanced: the caller must then skip the
    replacement rather than risk destroying content.
    """
    stack: list[int] = []
    blocks: list[str] = []
    for m in _AUTO_MARKER_RE.finditer(region):
        if m.group(1) == "BEGIN":
            stack.append(m.start())
        elif stack:
            start = stack.pop()
            if len(stack) == 1:  # direct child of the outermost region
                blocks.append(region[start : m.end()])
        else:
            return None  # END without BEGIN — unbalanced
    if stack:
        return None  # unclosed BEGIN
    return blocks


# Display order for metric labels (most-informative first); unmapped labels
# append alphabetically. value_raw is the display string.
_LABEL_ORDER = [
    "revenue",
    "profit",
    "ebitda_margin",
    "margin",
    "growth",
    "capex",
    "order_book",
    "aum",
    "debt",
    "market_share",
    "stake",
]


def render_key_figures_block(metrics: list[Metric]) -> str:
    """Render the auto ``## Key Figures (auto)`` markdown block.

    Groups the metrics by ``metric_label`` and dedups near-identical values
    within a label. Each line shows the value + period (if any). The block is
    a compact snapshot — the verbatim ``source_quote`` on each row is the
    ground truth for query/analytics; this block is the human-readable view.
    """
    # Group by label; None-labeled figures go under "(other)".
    by_label: dict[str, list[Metric]] = {}
    for m in metrics:
        key = m.metric_label or "(other)"
        by_label.setdefault(key, []).append(m)

    def _label_sort_key(lbl: str) -> tuple[int, str]:
        try:
            return (0, f"{_LABEL_ORDER.index(lbl):02d}")
        except ValueError:
            return (1, lbl)

    lines = [_KF_BEGIN, "", _KF_HEADING, ""]
    lines.append(
        f"<!-- Auto-generated by derive_insights.py from concall magnitudes. "
        f"{len(metrics)} figure(s) across {len(by_label)} metric(s). Refreshed "
        f"on each `--apply` run of this script; do not edit by hand. -->"
    )
    lines.append("")
    if not by_label:
        lines.append("_(No financial magnitudes captured yet.)_")
    else:
        for label in sorted(by_label.keys(), key=_label_sort_key):
            ms = by_label[label]
            # Dedup by value_raw (keep the first; they're often restated).
            seen_vals: set[str] = set()
            for m in ms:
                if m.value_raw in seen_vals:
                    continue
                seen_vals.add(m.value_raw)
                period = f" ({m.period})" if m.period else ""
                lines.append(f"- **{label}**: {m.value_raw}{period}")
    lines.extend(["", _KF_END, ""])
    return "\n".join(lines)


def _kf_insertion_point(text: str) -> int:
    """Where to insert the Key Figures block. After the Company Overview /
    Financial Information sections if present (adjacent to related content);
    otherwise before the first `## The Chatter` block, else at end. The
    position is bumped OUT of any auto region — this fallback is the
    original cause of the KF-nested-inside-chatter layouts (inserting
    "before the first ## The Chatter" landed inside the chatter region,
    between its BEGIN and its heading)."""
    for rx in _KF_SECTION_RES:
        m = rx.search(text)
        if m:
            # Insert right AFTER this heading's section — find the next heading.
            nxt = _H2_RE.search(text[m.end() :])
            return _outside_auto_regions(text, m.end() + (nxt.start() if nxt else 0))
    m = _CHATTER_H2_RE.search(text)
    if m:
        return _outside_auto_regions(text, m.start())
    return len(text)


def _replace_or_insert_kf(text: str, new_block: str) -> tuple[str, bool]:
    """Refresh the sentinel-wrapped Key Figures block or insert a new one.

    A foreign auto-block nested inside the key-figures region (the known
    collision with enrich_from_yfinance's company-profile block, which shares
    the "after ## Company Overview" insertion anchor) is rescued and re-placed
    immediately before the BEGIN marker, so refreshing the figures never
    deletes a sibling auto-section. The rescue is idempotent: once the foreign
    block sits outside the region it is no longer matched here. Unbalanced
    nested sentinels skip the replacement (see _extract_nested_blocks).
    """
    m = _KF_PATTERN.search(text)
    if m:
        rescued = _extract_nested_blocks(m.group(0))
        if rescued is None:
            return (text, False)  # unbalanced sentinels — never risk content
        if rescued:
            replacement = "\n\n".join(b.rstrip() for b in rescued) + "\n\n" + new_block
        else:
            replacement = new_block
        replaced = text[: m.start()] + replacement + text[m.end() :]
        return (replaced, replaced != text)
    idx = _kf_insertion_point(text)
    prefix = text[:idx]
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n" if prefix.endswith("\n") else "\n\n"
    new_text = prefix + new_block + text[idx:]
    return (new_text, True)


class _KfPlan:
    """Per-note Key Figures block plan (S2): search once, block-local work.

    The KF block is single per note; the span (or None) is computed once and
    re-searched only after a mutating splice. Same rescue / insert semantics
    as ``_replace_or_insert_kf``; the byte-identical guard is block-local,
    so a shared note does not pay a whole-note compare per entity.
    """

    def __init__(self, text: str):
        self.text = text
        self._span: tuple[int, int] | None = None
        self._searched = False
        self._scan()

    def _scan(self) -> None:
        m = _KF_PATTERN.search(self.text)
        self._span = (m.start(), m.end()) if m else None
        self._searched = True

    def apply(self, new_block: str) -> tuple[str, bool]:
        """Apply one entity's KF render to self.text; (text, changed)."""
        if not self._searched:
            self._scan()
        span = self._span
        if span is not None:
            s, e = span
            if self.text[s:e] == new_block:
                # Byte-identical idempotency guard — block-local.
                return (self.text, False)
            rescued = _extract_nested_blocks(self.text[s:e])
            if rescued is None:
                return (self.text, False)  # unbalanced sentinels — never risk content
            replacement = (
                ("\n\n".join(b.rstrip() for b in rescued) + "\n\n" + new_block)
                if rescued
                else new_block
            )
            self.text = self.text[:s] + replacement + self.text[e:]
            self._searched = False
            return (self.text, True)
        idx = _kf_insertion_point(self.text)
        prefix = self.text[:idx]
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n" if prefix.endswith("\n") else "\n\n"
        self.text = prefix + new_block + self.text[idx:]
        self._searched = False
        return (self.text, True)


# --- Peers (auto) block — thin_tail S3.3 ------------------------------------
# A third sentinel-wrapped section surfacing relational context from
# graph_edges: competes_with (yfinance industry KNN, the business relation)
# ranked first, then semantic_peer (embedding cosine, clearly labeled —
# vector-neighbors ≠ business relation, relation_enrichment_sources §4.3).
# Evidence is DB-side (graph_edges), so the same gate rule as Key Figures
# applies: render whenever the block would actually change.
_PEERS_BEGIN = "<!-- BEGIN auto peers (derive_insights.py) -->"
_PEERS_END = "<!-- END auto peers -->"
_PEERS_HEADING = "## Peers (auto)"
_PEERS_PATTERN = re.compile(
    re.escape(_PEERS_BEGIN) + r".*?" + re.escape(_PEERS_END) + r"\n?", re.DOTALL
)
_PEERS_MAX = 8
_PEERS_SECTION_RES = _KF_SECTION_RES  # same insertion anchors as Key Figures


def render_peers_block(peers: list[tuple[str, str, float]]) -> str:
    """Render the auto ``## Peers (auto)`` markdown block.

    ``peers`` is ``[(display_name, kind, score)]`` with kind in
    ``("peer", "semantic")``, pre-ranked by the caller. Wikilinks use the
    entity display name (same convention as the sector rosters).
    """
    lines = [_PEERS_BEGIN, "", _PEERS_HEADING, ""]
    lines.append(
        "<!-- Auto-generated by derive_insights.py from graph_edges "
        "(competes_with = yfinance industry KNN; semantic_peer = embedding "
        "cosine, similarity not a business relation). Refreshed on each "
        "`--apply` run of this script; do not edit by hand. -->"
    )
    lines.append("")
    if not peers:
        lines.append("_(No peer relations captured yet.)_")
    else:
        for name, kind, score in peers:
            if kind == "peer":
                lines.append(f"- [[{name}]] — industry peer")
            elif kind == "holder":
                # institutions are not note-backed (no wikilink target)
                lines.append(f"- **{name}** — holds {score * 100:.1f}%")
            else:
                lines.append(f"- [[{name}]] — semantic {score:.2f}")
    lines.extend(["", _PEERS_END, ""])
    return "\n".join(lines)


def _peers_insertion_point(text: str) -> int:
    """Insert after the Key Figures block if present (keeps the auto-block
    band ordered: profile → figures → peers → chatter), else the KF anchors,
    else before the first chatter block, else at end. Always outside auto
    regions — the KF-nested-in-chatter incident class."""
    m = _KF_PATTERN.search(text)
    if m:
        return _outside_auto_regions(text, m.end())
    for rx in _PEERS_SECTION_RES:
        m = rx.search(text)
        if m:
            nxt = _H2_RE.search(text[m.end() :])
            return _outside_auto_regions(text, m.end() + (nxt.start() if nxt else 0))
    m = _CHATTER_H2_RE.search(text)
    if m:
        return _outside_auto_regions(text, m.start())
    return len(text)


class _PeersPlan:
    """Per-note Peers block plan — same search-once/rescue semantics as
    :class:`_KfPlan`, keyed on the peers sentinels."""

    def __init__(self, text: str):
        self.text = text

    def apply(self, new_block: str) -> tuple[str, bool]:
        m = _PEERS_PATTERN.search(self.text)
        if m:
            if self.text[m.start() : m.end()] == new_block:
                return (self.text, False)  # byte-identical idempotency guard
            rescued = _extract_nested_blocks(m.group(0))
            if rescued is None:
                return (self.text, False)  # unbalanced sentinels — never risk content
            replacement = (
                ("\n\n".join(b.rstrip() for b in rescued) + "\n\n" + new_block)
                if rescued
                else new_block
            )
            self.text = self.text[: m.start()] + replacement + self.text[m.end() :]
            return (self.text, True)
        idx = _peers_insertion_point(self.text)
        prefix = self.text[:idx]
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n" if prefix.endswith("\n") else "\n\n"
        self.text = prefix + new_block + self.text[idx:]
        return (self.text, True)


def _display_names(conn) -> dict[str, str]:
    """Display-name resolution: name itself + space-folded normalized_name."""
    names: dict[str, str] = {}
    for r in positional_rows(conn.execute("SELECT name, normalized_name FROM entities")):
        name, norm = r
        if name:
            names[name] = name
        if norm:
            names.setdefault(norm.replace("_", " "), name or norm)
    return names


def _peer_candidates(
    r, names: dict[str, str], *, scored: bool = False
) -> list[tuple[str, str, str, float]]:
    """One graph_edge row -> ``(holder_entity, mate_entity, kind, score)`` list.

    invested_in is directed institution→company: only the company end sees
    the holder (score = pctHeld fraction; weight is the 3.0/1.0 stake band).
    The symmetric peer types index BOTH ends (score = weight, or the cosine
    property for semantic_peer).

    ``scored=True`` rows come from the DuckDB face of :func:`_peers_from_db`
    (sql_lint_fuzz D): column 5 is the SQL-projected score key (``$.pctHeld``
    / ``$.cosine``) instead of the raw properties VARIANT — the json parse
    runs vectorised in DuckDB (pipeline 133→42ms @14.6k rows, 3.21×).
    NULL score_key falls back exactly like a missing property key; a
    present-but-null ``pctHeld`` used to raise ``float(None)`` and now
    defaults 0.0 on both faces (malformed-row divergence only).
    """
    s, t = r[0], r[1]
    if s == t:
        return []
    if scored:
        sk = r[4]
        if r[2] == "invested_in":
            return [(t, s, "holder", float(sk) if sk is not None else 0.0)]
        kind = "peer" if r[2] == "competes_with" else "semantic"
        score = float(sk) if sk is not None and kind == "semantic" else float(r[3] or 0.0)
        return [(a, b, kind, score) for a, b in ((s, t), (t, s))]
    try:
        props = jsonio.loads(r[4]) if r[4] else {}
    except TypeError, ValueError:
        props = {}
    if r[2] == "invested_in":
        return [(t, s, "holder", float(props.get("pctHeld", 0.0)))]
    kind = "peer" if r[2] == "competes_with" else "semantic"
    score = float(props.get("cosine", r[3] or 0.0)) if kind == "semantic" else float(r[3] or 0.0)
    return [(a, b, kind, score) for a, b in ((s, t), (t, s))]


def _peers_from_db(conn) -> dict[str, list[tuple[str, str, float]]]:
    """Load peer relations for every entity from graph_edges.

    Returns ``entity -> [(display_name, kind, score)]`` ranked: competes_with
    by weight desc first (business relation), then ``invested_in`` holders
    (score = pctHeld fraction, institution → company, directed so only the
    company end is indexed), then semantic_peer by cosine desc. A pair holding
    BOTH peer types shows once as the business relation. Capped at
    ``_PEERS_MAX`` per entity. Display names resolve through ``entities``;
    institutions are note-less and render as plain text (thin_tail S3.4).
    """
    names = _display_names(conn)
    scored = is_duckdb_conn(conn)
    if scored:
        # sql_lint_fuzz D: the score key (pctHeld / cosine) is projected in
        # SQL — vectorised json_extract_string replaces a per-row json parse
        # in Python (pipeline 133→42ms @14.6k rows). The sqlite rollback
        # face keeps the raw-properties path (no json_extract_string there).
        sql = (
            "SELECT source, target, edge_type, weight, "
            "CASE WHEN edge_type = 'invested_in' THEN "
            "json_extract_string(properties, '$.pctHeld') "
            "WHEN edge_type = 'semantic_peer' THEN "
            "json_extract_string(properties, '$.cosine') END AS score_key "
            "FROM graph_edges "
            "WHERE edge_type IN ('competes_with', 'semantic_peer', 'invested_in')"
        )
    else:
        sql = (
            "SELECT source, target, edge_type, weight, properties FROM graph_edges "
            "WHERE edge_type IN ('competes_with', 'semantic_peer', 'invested_in')"
        )
    try:
        rows = positional_rows(conn.execute(sql))
    except sqlite3.OperationalError:
        # DB predating the relation layer (test fixtures, early stores) —
        # no peer evidence, render nothing.
        return {}
    best: dict[str, dict[str, tuple[str, str, float]]] = {}
    for r in rows:
        for holder, mate, kind, score in _peer_candidates(r, names, scored=scored):
            display = names.get(mate, mate)
            cand = (display, kind, score)
            cur = best.setdefault(holder, {}).get(mate)
            # competes_with dominates; within a kind keep the higher score
            if (
                cur is None
                or (kind == "peer" and cur[1] != "peer")
                or (kind == cur[1] and score > cur[2])
            ):
                best[holder][mate] = cand
    out: dict[str, list[tuple[str, str, float]]] = {}
    for entity, mates in best.items():
        rank = {"peer": 0, "holder": 1, "semantic": 2}
        ranked = sorted(
            mates.values(),
            key=lambda c: (rank[c[1]], -c[2], c[0]),
        )
        out[entity] = ranked[:_PEERS_MAX]
    return out


def _render_one_peers_note(
    p: Path,
    entities: list[str],
    *,
    peers_by_entity: dict[str, list[tuple[str, str, float]]],
    dry_run: bool,
    stale_only: bool,
) -> str:
    """Render one note's Peers block; ``"written"/"gated"/"skip"``.

    Same gate rule as the Key-Figures pass: the edition-dates gate runs
    AFTER the plan and only when nothing would change (graph_edges evidence
    is invisible to it).
    """
    text = p.read_text(encoding="utf-8", errors="replace")
    fm_once = _load_frontmatter_path(p, text)
    original_text = text
    plan = _PeersPlan(text)
    changed = False
    for entity in entities:
        new_block = render_peers_block(peers_by_entity[entity])
        text, block_changed = plan.apply(new_block)
        if block_changed:
            changed = True
    text = plan.text
    if (
        stale_only
        and not changed
        and (_stale_only_skip(text, frozenset(), fm=_gate_fm(p, text, fm_once)) is True)
    ):
        return "gated"
    if not changed or not _balanced_or_skipped(original_text, text, p.name):
        return "skip"
    if dry_run:
        return "written"
    text = bump_generated(text, _OKF_ACTOR)
    if not text.endswith("\n"):
        text += "\n"  # notes terminate with a newline (md-lint MD047)
    p.write_text(text, encoding="utf-8")
    return "written"


def render_peers_notes(
    peers_by_entity: dict[str, list[tuple[str, str, float]]],
    *,
    dry_run: bool = True,
    conn=None,
    stale_only: bool = False,
) -> tuple[int, int]:
    """Render the auto ``## Peers (auto)`` block into each company note.

    Mirrors :func:`render_metrics_notes`: one read/plan/write per note,
    byte-identical guard, ``--stale-only`` gate evaluated AFTER the plan and
    only when nothing would change (graph_edges evidence is invisible to the
    edition-dates gate). Returns ``(written, gated)``.
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    written = gated = 0
    try:
        path_by_entity = _paths_by_entity(conn, list(peers_by_entity.keys()))
        if not path_by_entity:
            return (0, 0)
        by_path: dict[str, list[str]] = {}
        for entity, rel in path_by_entity.items():
            if peers_by_entity.get(entity):
                by_path.setdefault(rel, []).append(entity)
        for rel, entities in sorted(by_path.items()):
            p = PROJECT_ROOT / rel
            if not p.exists():
                continue
            outcome = _render_one_peers_note(
                p,
                entities,
                peers_by_entity=peers_by_entity,
                dry_run=dry_run,
                stale_only=stale_only,
            )
            if outcome == "written":
                written += 1
            elif outcome == "gated":
                gated += 1
        return (written, gated)
    finally:
        if own_conn:
            conn.close()


def _render_metric_note(
    p: Path,
    entities: list[tuple[str, list]],
    *,
    dry_run: bool,
    stale_only: bool,
    index: dict,
    vault: Path,
    stem_memo: dict[str, str | None],
    res_memo: dict[str, Path | None],
) -> str:
    """Render key-figures blocks for one or more entities on a shared note.

    ``entities`` is a list of ``(entity_name, list[Metric])`` in
    insertion order (same entity order as the old per-entity loop).
    One read, one frontmatter parse, one KF block per entity (applied
    sequentially on the same text — last-entity-wins KF content for
    shared notes byte-for-byte), one sources splice, one write.

    The ``--stale-only`` edition-dates gate runs AFTER the KF plan and
    only when nothing would change: the gate models edition movement
    (``sources[]``), but KF evidence also arrives through
    ``company_metrics`` rows written by other writers
    (``enrich_from_yfinance``) with no edition footprint — a KF block
    that would actually change IS evidence movement, so it renders even
    under ``--stale-only`` (thin_tail S1a). The idempotency guard keeps
    byte-identical re-renders from counting as changes, so gated-clean
    notes neither churn nor block.

    Returns ``"written"`` (written or would-write), ``"gated"`` (stale_only
    evidence gate) or ``"skip"`` (no change / unbalanced rewrite).
    """
    text = p.read_text(encoding="utf-8", errors="replace")
    # Merged stems across all entities for this path — matches the
    # apply-mode end state.
    merged_stems: set[str] = set()
    for _, ms in entities:
        merged_stems.update(_scanned_stems({m.as_of_edition for m in ms}, index, stem_memo))
    fm_once = _load_frontmatter_path(p, text)
    original_text = text
    # S2: the KF plan searches the note once; entities apply block-locally
    # on the same text (last-entity-wins KF content byte-for-byte).
    plan = _KfPlan(text)
    changed = False
    for _, ms in entities:
        new_block = render_key_figures_block(ms)
        text, block_changed = plan.apply(new_block)
        if block_changed:
            changed = True
    text = plan.text
    if (
        stale_only
        and not changed
        and (_stale_only_skip(text, frozenset(merged_stems), fm=_gate_fm(p, text, fm_once)) is True)
    ):
        return "gated"
    text, sources_changed = _splice_sources(
        text,
        index,
        vault,
        extra_stems=frozenset(merged_stems),
        memo=res_memo,
        fm=fm_once,
    )
    if not (changed or sources_changed) or not _balanced_or_skipped(original_text, text, p.name):
        return "skip"
    if dry_run:
        return "written"
    # OKF: same bump as the chatter block (single generated key per note —
    # last writer wins, which is the freshest derive).
    text = bump_generated(text, _OKF_ACTOR)
    if not text.endswith("\n"):
        text += "\n"  # notes terminate with a newline (md-lint MD047)
    p.write_text(text, encoding="utf-8")
    return "written"


def render_metrics_notes(
    metrics_by_entity: dict,
    *,
    dry_run: bool = True,
    conn=None,
    stale_only: bool = False,
    index: dict | None = None,
) -> tuple[int, int]:
    """Render the auto ``## Key Figures (auto)`` block into each company note.

    ``metrics_by_entity`` maps ``entity_name`` -> list[Metric]. Returns
    ``(written, gated)`` — notes written/would-write (key-figures block
    and/or sources splice) and notes gated out by ``stale_only`` (same
    note-level evidence gate as render_notes).  Shared notes are read /
    gated / spliced / written once; entities apply sequentially on the
    same text (last-entity-wins KF block content for shared notes
    byte-for-byte).  The block itself carries no edition reference, so the
    scanned editions reach the gate directly and the splice adds them as
    extra stems — without that, a metrics-only note could never satisfy the
    gate and would re-render on every run.
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    written = 0
    gated = 0
    try:
        path_by_entity = _paths_by_entity(conn, list(metrics_by_entity.keys()))
        if not path_by_entity:
            return (0, 0)
        vault = PROJECT_ROOT / "findata"
        if index is None:
            index = source_note_index(vault)
        stem_memo: dict[str, str | None] = {}
        res_memo: dict[str, Path | None] = {}
        by_path = _by_path(path_by_entity, metrics_by_entity)
        for file_path, entities in by_path.items():
            p = PROJECT_ROOT / file_path
            if not p.exists():
                continue
            entities = [(e, ms) for e, ms in entities if ms]
            if not entities:
                continue
            outcome = _render_metric_note(
                p,
                entities,
                dry_run=dry_run,
                stale_only=stale_only,
                index=index,
                vault=vault,
                stem_memo=stem_memo,
                res_memo=res_memo,
            )
            if outcome == "gated":
                gated += 1
            elif outcome == "written":
                written += 1
    finally:
        if own_conn:
            conn.close()
    return (written, gated)


def _metrics_from_db(conn, entities: list[str]) -> dict[str, list[Metric]]:
    """Load persisted ``company_metrics`` rows for ``entities`` -> render map.

    The scan pass only ever sees metrics collected from the editions it
    read; rows written by other writers (``enrich_from_yfinance``) exist
    only in the DB and were invisible to the Key-Figures render — the
    thin-tail backfill's S1a gap. The DB is the union (scan rows are
    persisted there too), so manifest entities render from DB truth only;
    callers must drop any scan-collected entry for the same entity before
    merging to avoid double-counting.
    """
    if not entities:
        return {}
    out: dict[str, list[Metric]] = {}
    placeholders = ",".join("?" for _ in entities)
    rows = positional_rows(
        conn.execute(
            f"SELECT entity, metric_label, value_raw, value_num, unit, period, "  # noqa: S608  # parameterized; interpolated part is a `?`-clause
            f"as_of_edition, source_quote FROM company_metrics "
            f"WHERE entity IN ({placeholders}) ORDER BY id",
            tuple(entities),
        )
    )
    for r in rows:
        out.setdefault(r[0], []).append(
            Metric(
                entity=r[0],
                metric_label=r[1],
                value_raw=r[2],
                value_num=r[3],
                unit=r[4],
                period=r[5],
                as_of_edition=r[6],
                source_quote=r[7],
            )
        )
    return out


def _kf_manifest_entities(path: str, conn=None) -> list[str]:
    """Read a ``--kf-manifest`` file: one entity name or note path per line.

    ``#`` comments and blank lines skipped. Lines containing ``/`` are
    treated as repo-relative note paths and resolved through
    ``entities.file_path``; anything else is an exact ``entities.name``.
    Unknown entries are reported and dropped. Pass ``conn`` to reuse a
    connection (tests); default opens its own read connection.
    """
    names: list[str] = []
    path_like: list[str] = []
    for ln in (PROJECT_ROOT / path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        (path_like if "/" in ln else names).append(ln)
    own_conn = conn is None
    if own_conn:
        conn = connect()
    try:
        for ln in path_like:
            row = conn.execute("SELECT name FROM entities WHERE file_path = ?", (ln,)).fetchone()
            if row is None:
                print(
                    f"WARNING: kf-manifest path {ln!r}: no entity row — dropped.",
                    file=sys.stderr,
                )
                continue
            names.append(row["name"])
        if names:
            placeholders = ",".join("?" for _ in names)
            known = {
                r["name"]
                for r in conn.execute(
                    f"SELECT name FROM entities WHERE name IN ({placeholders})",  # noqa: S608  # parameterized; interpolated part is a `?`-clause
                    tuple(names),
                ).fetchall()
            }
            for n in names:
                if n not in known:
                    print(
                        f"WARNING: kf-manifest entity {n!r}: unknown — dropped.",
                        file=sys.stderr,
                    )
            names = [n for n in names if n in known]
    finally:
        if own_conn:
            conn.close()
    return names


# =========================================================================== #
# Orchestration                                                               #
# =========================================================================== #
def _expand_paths(target: str) -> list[Path]:
    """Resolve a CLI target (file / dir / glob) to a list of newsletter .md files."""
    p = Path(target)
    if p.is_file():
        return [p]
    if p.is_dir():
        return sorted(p.rglob("*.md"))
    # Treat as glob.
    return sorted(PROJECT_ROOT.glob(target))


# Newsletter chrome to skip (non-content). Mirrors the parse_newsletter skip set.
_NEWSLETTER_CHROME_NAMES = {"image_map", "images"}

# Content trees scanned when the target is the whole vault (findata).
_NEWSLETTER_TREES = ("The_Chatter", "Points_And_Figures", "The_PlotLines")


class _ResolverMap(dict):
    """dict subclass carrying one-off ladder caches (`_fz_index`, `_qv_index`)
    as instance attributes; plain dicts can't hold attrs and fall back to the
    uncached O(N) path."""

    _fz_index: dict | None
    _qv_index: dict | None


def _build_resolver_map(conn) -> dict[str, str]:
    """One DB round-trip: company name + normalized_name -> canonical db name (lowercased keys)."""
    rows = positional_rows(
        conn.execute("SELECT name, normalized_name FROM entities WHERE entity_type='company'")
    )
    m = _ResolverMap()
    m._fz_index = None
    m._qv_index = None
    for r in rows:
        name = r[0]
        norm = r[1]
        if name:
            m[name.lower()] = name
        if norm and norm.lower() not in m:
            m[norm.lower()] = name
            m[norm.replace("_", " ").lower()] = name
    return m


# --- S2 resolver ladder (quote_capture_coverage, 2026-09-07) -----------------
# Deterministic tiers over the section canonical; fuzzy NEVER auto-applies —
# misses surface as ranked suggestions for the tracked worklist instead.
_MD_ESCAPE_RE = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")
_JUNK_CANONICALS = {"initiatives"}
_QUALIFIER_TOKENS = {
    "corporation",
    "group",
    "company",
    "ventures",
    "limited",
    "ltd",
    "india",
    "international",
    "enterprise",
    "enterprises",
    "holdings",
    "co",
    "corp",
    "inc",
    "plc",
    "ag",
}
# Vetted abbreviations (proposal S2 tier: aliases validated against the
# entities table by tests/test_quote_capture_s2.py — the relations-domain
# alias file is NOT reused: `premier`/`micron` collisions live there).
_QUOTE_ALIASES = {
    "sail": "Steel Authority of India",
    "tcs": "Tata Consultancy Services",
    "paytm": "One 97 Communications PayTM",
    "nykaa": "FSN E-Commerce",
    "amazon.com": "Amazon",
    "iex": "Indian Energy Exchange",
    "hudco": "Housing and Urban Development Corporation",
}
_QUOTES_ALIASES_PATH = PROJECT_ROOT / "findata" / "Misc" / "quote_aliases.json"


def _md_unescape(s: str) -> str:
    """CommonMark ASCII-punctuation backslash escapes -> literal chars."""
    return _MD_ESCAPE_RE.sub(r"\1", s)


def _ascii_fold(s: str) -> str:
    """Deterministic diacritic fold (Nestlé -> Nestle, L'Oréal -> L'Oreal)."""
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _candidate_keys(name: str) -> tuple[str, list[str], list[str]]:
    """Deterministic normalizations of one canonical, grouped by tier.

    Returns ``(exact_key, unescape_keys, strip_keys)`` — the ladder tries
    groups in order so a strip hit is never mislabeled an unescape hit.
    """
    exact = _ascii_fold(name).lower().strip()
    base = _md_unescape(name)
    base = base.replace("\u2019", "'").replace("\u2018", "'")  # curly apostrophes
    base = html.unescape(base)  # &amp; -> & (heading-level entities)
    seen = {exact}
    t2: list[str] = []
    t3: list[str] = []

    def add(lst: list[str], k: str) -> None:
        k = _ascii_fold(k).lower().strip()
        if k and k not in seen:
            seen.add(k)
            lst.append(k)

    add(t2, base)
    add(t2, base.replace("'", ""))  # Divi's -> Divis
    stripped = _TRAIL_SEP_RE.sub("", base)  # trailing separator artifact
    add(t3, stripped)
    pipe_i = _PIPE_I_RE.sub("", base)  # converter pipe-artifact: `Voltas I`
    add(t3, pipe_i)
    paren = _PAREN_STRIP_RE.sub(" ", base).strip()  # `(India)`-style
    add(t3, paren)
    return exact, t2, t3


def _qualifier_variants(key: str, resolver_map: dict[str, str]) -> list[str]:
    """Query-side trailing-qualifier strips (Titan Company -> titan),
    then entity-side qualifier extensions (Mitsubishi Chemical ->
    Mitsubishi Chemical Group; unique hit only, ambiguity -> no resolve).

    Entity-side scan is bucketed by first token (built once per resolver_map):
    ``ent_key.startswith(key + " ")`` implies first-token equality, so only
    the query's bucket can match. Matches carry their original insertion index
    and are appended in that order, preserving the exact output order callers
    rely on (``_resolve_qualifier_tier`` consumes ``[:2]`` / ``[2:]``).
    """
    words = key.split()
    out = []
    for _ in range(2):  # up to two successive strips (… Company Ltd)
        if len(words) > 1 and words[-1] in _QUALIFIER_TOKENS:
            words = words[:-1]
            out.append(" ".join(words))
        else:
            break
    # entity-side: `query <qualifier>` keys (unique hit enforced by caller)
    index = getattr(resolver_map, "_qv_index", None)
    if index is None:
        index = {}
        for i, ent_key in enumerate(resolver_map):
            first = ent_key.split(" ", 1)[0]
            index.setdefault(first, []).append((i, ent_key))
        try:
            if isinstance(resolver_map, _ResolverMap):
                resolver_map._qv_index = index
        except AttributeError:
            pass  # foreign plain dict: recompute per call (uncached)
    hits = []
    first = key.split(" ", 1)[0]
    for i, ent_key in index.get(first, ()):
        if ent_key.startswith(key + " ") and ent_key[len(key) + 1 :] in _QUALIFIER_TOKENS:
            hits.append((i, ent_key))
    hits.sort()
    out.extend(ent_key for _, ent_key in hits)
    return out


def _symbol_variants(key: str) -> list[str]:
    """`&` <-> `and` fold, both directions (post-unescape)."""
    out = []
    if "&" in key:
        out.append(_AMP_RE.sub(" and ", key))
    if " and " in key:
        out.append(_AND_RE.sub(" & ", key))
    return out


# --- person/role catch-all tier (2026-09-08, chairman-quotes directive) ----
# A company-shaped heading that names a PERSON — `### SEBI Chairman | …`,
# `Brad Setser`, `Dr. Rohit Chandra` — resolves in no company tier. The S2
# terminus dropped those quotes to the G2 worklist; the Quotes catch-all is
# their home instead (user directive: chairman/regulator quotes are recorded
# on Quotes.md). Fires ONLY after every tier misses, so a name that resolves
# anywhere is untouched; a company-shaped name misrouted here stays
# recoverable — rows carry the raw heading and land on the same triage
# surface as sector catch-all rows.
_PERSON_ROLE_WORDS = frozenset(
    w.lower()
    for w in (
        "Chairman",
        "Chairperson",
        "Vice",
        "Deputy",
        "Governor",
        "Minister",
        "Secretary",
        "Economist",
        "President",
        "Director",
        "Commissioner",
    )
)
_PERSON_HONORIFICS = frozenset({"dr", "dr.", "shri", "smt", "mr", "mr.", "mrs", "ms", "ms."})
# Tokens that mark a Titlecase name as a company/brand shape even when the
# rest looks personal — a heading carrying any of these stays on the
# worklist, never the catch-all.
_COMPANYISH_TOKENS = frozenset(
    w.lower()
    for w in (
        "Limited",
        "Ltd",
        "PLC",
        "Private",
        "Pvt",
        "Company",
        "Corporation",
        "Corp",
        "Industries",
        "Industrial",
        "Technologies",
        "Technology",
        "Tech",
        "Enterprises",
        "Holdings",
        "Group",
        "Solutions",
        "Services",
        "Systems",
        "Labs",
        "Laboratories",
        "Chemicals",
        "Pharma",
        "Pharmaceuticals",
        "Steel",
        "Cement",
        "Power",
        "Energy",
        "Motors",
        "Auto",
        "Automotive",
        "Bank",
        "Banking",
        "Insurance",
        "Finance",
        "Financial",
        "Capital",
        "Markets",
        "Retail",
        "Hospitals",
        "Healthcare",
        "Foods",
        "Ventures",
        "Developers",
        "Constructions",
        "Engineering",
        "Electronics",
        "Electricals",
        "Telecom",
        "Textiles",
        "Refinery",
        "Aviation",
        "Airlines",
        "Logistics",
        "Media",
        "Entertainment",
        "Realty",
        "India",
        "Bharat",
        "Hindustan",
        "Bharati",
        "Global",
        "International",
        "National",
    )
)
_NAME_TOKEN_RE = re.compile(r"^[A-Z][A-Za-z.'\u2019-]*$")


def _person_role_heading(name: str) -> bool:
    """True when a company-shaped canonical names a person, not a business.

    Two shapes, either suffices: a role title (`SEBI Chairman`, `RBI Deputy
    Governor` — any role word) or a personal-name shape (2–4 tokens, each an
    honorific or a Capitalized name token, no company-indicative token, no
    digits or `&`). Single-token names stay on the worklist — a lone
    Titlecase word is more likely a brand (`Lenskart`) than a person.
    """
    tokens = name.split()
    if not tokens:
        return False
    lowered = [t.lower() for t in tokens]
    if any(t in _PERSON_ROLE_WORDS for t in lowered):
        return True
    if not 2 <= len(tokens) <= 4:
        return False
    saw_name = False
    for tok, low in zip(tokens, lowered):
        if low in _COMPANYISH_TOKENS:
            return False
        if low in _PERSON_HONORIFICS:
            continue
        if not _NAME_TOKEN_RE.match(tok):
            return False  # digits, lowercase words, `&`, punctuation junk
        saw_name = True
    return saw_name


_MERGED_ALIASES_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}
"""mtime/size-keyed cache for :func:`_merged_quote_aliases` (perf: it is
read once per note scan and once per T6 ladder miss — thousands of times
per derive run). Re-reads whenever the file changes; a different
(monkeypatched) ``_QUOTES_ALIASES_PATH`` is a different cache key."""


def _merged_quote_aliases() -> dict[str, str]:
    """Pinned aliases + user-approved `Misc/quote_aliases.json` (S7 flow:
    triage_pending_quotes.py writes it from annotated decisions)."""
    try:
        st = _QUOTES_ALIASES_PATH.stat()
        key = (str(_QUOTES_ALIASES_PATH), st.st_mtime_ns, st.st_size)
        cached = _MERGED_ALIASES_CACHE.get(key)
        if cached is not None:
            return dict(cached)
        user = jsonio.loads(_QUOTES_ALIASES_PATH.read_text())
    except FileNotFoundError, jsonio.JSONDecodeError:
        return dict(_QUOTE_ALIASES)
    merged = dict(_QUOTE_ALIASES)
    for k, v in user.items():
        merged[str(k).lower()] = str(v)
    _MERGED_ALIASES_CACHE.clear()  # single-entry policy: newest file state
    _MERGED_ALIASES_CACHE[key] = merged
    return dict(merged)


def _resolve_exact_tiers(
    exact: str, t2_keys: list[str], t3_keys: list[str], resolver_map: dict[str, str]
) -> tuple[str | None, str]:
    """T1-T3: exact, unescape/fold, structural strips."""
    if exact in resolver_map:
        return resolver_map[exact], "exact"
    for k in t2_keys:
        if k in resolver_map:
            return resolver_map[k], "unescape"
    for k in t3_keys:
        if k in resolver_map:
            return resolver_map[k], "strip"
    return None, ""


def _resolve_qualifier_tier(
    exact: str, t2_keys: list[str], t3_keys: list[str], resolver_map: dict[str, str]
) -> tuple[str | None, str, list[str]]:
    """T4 qualifier strips (query-side) + entity-side extensions.

    Entity-side only on a UNIQUE hit (multi-hit = ambiguity, never guessed).
    Returns (entity, tier, suggestions) — suggestions non-empty only on
    multi-hit ambiguity.
    """
    for k in (exact, *t2_keys, *t3_keys):
        q_hits = [v for v in _qualifier_variants(k, resolver_map)[:2] if v in resolver_map]
        if len(q_hits) == 1:
            return resolver_map[q_hits[0]], "qualifier", []
        e_hits = [v for v in _qualifier_variants(k, resolver_map)[2:] if v in resolver_map]
        if len(e_hits) == 1:
            return resolver_map[e_hits[0]], "qualifier", []
        if len(e_hits) > 1:
            return None, "miss", sorted({resolver_map[v] for v in e_hits})
    return None, "", []


def _resolve_symbol_tier(
    exact: str, t2_keys: list[str], t3_keys: list[str], resolver_map: dict[str, str]
) -> tuple[str | None, str]:
    """T5 symbol fold (& <-> and), both directions."""
    for k in (exact, *t2_keys, *t3_keys):
        for v in _symbol_variants(k):
            if v in resolver_map:
                return resolver_map[v], "symbol"
    return None, ""


def _resolve_alias_tier(
    exact: str, t2_keys: list[str], t3_keys: list[str], resolver_map: dict[str, str]
) -> tuple[str | None, str]:
    """T6 vetted aliases (exact long-form/abbrev mappings) + user-approved
    file aliases (triage_pending_quotes output)."""
    alias_map = _merged_quote_aliases()
    for k in (exact, *t2_keys, *t3_keys):
        if k in alias_map and alias_map[k].lower() in resolver_map:
            return resolver_map[alias_map[k].lower()], "alias"
    return None, ""


def _fuzzy_suggestions(name: str, resolver_map: dict[str, str]) -> list[str]:  # noqa: C901  # one ranking walk (token index -> jaccard -> sort); splitting scatters the scoring order
    """Miss -> ranked fuzzy suggestions (token-set jaccard), never applied.

    Inverted token index, built once per resolver_map: candidates = union of
    posting lists over query tokens. Any key with jac >= 0.5 shares at least
    one token with the query, so the candidate set is a superset of all
    scorers — skipping non-candidates cannot change the result. The final
    sort is by (jac, ent) in the original order-independent (ties by reverse-
    lexicographic ent), so suggestions are identical.
    """
    exact = _ascii_fold(name).lower().strip()
    qwords = set(exact.replace("&", " ").split())
    if not qwords:
        return []
    index = getattr(resolver_map, "_fz_index", None)
    if index is None:
        index = {}
        for i, (ent_key, ent) in enumerate(resolver_map.items()):
            ewords = frozenset(ent_key.replace("&", " ").split())
            if not ewords:
                continue
            for tok in ewords:
                index.setdefault(tok, []).append((i, ent, ewords))
        try:
            if isinstance(resolver_map, _ResolverMap):
                resolver_map._fz_index = index
        except AttributeError:
            pass  # foreign plain dict: recompute per call (uncached)
    scored = []
    seen = set()
    for tok in qwords:
        for i, ent, ewords in index.get(tok, ()):
            if i in seen:
                continue
            seen.add(i)
            jac = len(qwords & ewords) / len(qwords | ewords)
            if jac >= 0.5:
                scored.append((jac, ent))
    scored.sort(reverse=True)
    suggestions = []
    for _, ent in scored[:3]:
        if ent not in suggestions:
            suggestions.append(ent)
    return suggestions


def _resolve_ladder(name: str, resolver_map: dict[str, str]) -> tuple[str | None, str, list[str]]:
    """Resolve a section canonical via the S2 tier ladder.

    Returns ``(entity, tier, suggestions)``. ``tier`` names the winning tier
    (exact/unescape/strip/qualifier/symbol/alias) or ``miss``. Suggestions
    are ranked fuzzy candidates for the worklist — never auto-applied.
    """
    exact, t2_keys, t3_keys = _candidate_keys(name)
    entity, tier = _resolve_exact_tiers(exact, t2_keys, t3_keys, resolver_map)
    if entity is not None:
        return entity, tier, []
    entity, tier, sugg = _resolve_qualifier_tier(exact, t2_keys, t3_keys, resolver_map)
    if entity is not None or sugg:
        return entity, tier, sugg
    entity, tier = _resolve_symbol_tier(exact, t2_keys, t3_keys, resolver_map)
    if entity is not None:
        return entity, tier, []
    entity, tier = _resolve_alias_tier(exact, t2_keys, t3_keys, resolver_map)
    if entity is not None:
        return entity, tier, []
    return None, "miss", _fuzzy_suggestions(name, resolver_map)


def _extract_sections(
    sections: list[CompanySection],
    edition: str,
    stem: str,
    resolver_map: dict[str, str],
) -> tuple[list[Quote], list[Metric]]:
    """Resolve section names against the map, then extract quotes + metrics.

    Shared core of every scan path (file read, corpus text, pool worker),
    rewrites ``section.canonical_name`` in place to the resolved db name.
    A company-shaped heading that names a person and resolves in no tier
    routes to the Quotes catch-all (quotes only, no metrics — non-company
    entities follow sector discipline) with the raw heading stamped as
    provenance, mirroring ``iter_sector_sections`` rows.
    """
    quotes: list[Quote] = []
    metrics: list[Metric] = []
    for section in sections:
        entity_name, _tier, _sugg = _resolve_ladder(section.canonical_name, resolver_map)
        if not entity_name:
            if not _person_role_heading(section.canonical_name):
                continue  # S2 terminus: worklist/audit visibility, never silent capture
            raw_heading = _HEADING_HASH_RE.sub("", section.body.split("\n", 1)[0]).strip()
            section.canonical_name = _CATCH_ALL_ENTITY
            for q in extract_quotes(section, edition, stem):
                q.properties["kind"] = "catch_all"
                q.properties["heading"] = raw_heading
                quotes.append(q)
            continue
        section.canonical_name = entity_name
        quotes.extend(extract_quotes(section, edition, stem))
        metrics.extend(extract_metrics(section, edition, stem))
    return quotes, metrics


def _scan_one_file(md: Path, resolver_map: dict[str, str]) -> tuple[list[Quote], list[Metric]]:
    """Scan a single newsletter file (thread-safe; no DB)."""
    if md.name == "image_map.md" or md.parent.name in _NEWSLETTER_CHROME_NAMES:
        return [], []
    content = md.read_text(encoding="utf-8", errors="replace")
    stem = md.stem
    edition = _edition_title(stem, content)
    return _scan_content(content, stem, edition, resolver_map)


def _scan_content(
    content: str, stem: str, edition: str, resolver_map: dict[str, str]
) -> tuple[list[Quote], list[Metric]]:
    """Company + sector + edition-note extraction for one note's text.

    S4: sector regions route through `_resolve_sector` (canonical/synonym/
    catch-all) with ``properties.kind`` ∈ {sector_commentary, catch_all};
    masthead commentary routes to the edition entity as ``edition_note``
    (table-only, never rendered). Company rows carry no kind (the reports'
    join keys on entities.entity_type; no mass backfill churn)."""
    quotes: list[Quote] = []
    metrics: list[Metric] = []
    # g4sec Class C: one known-name set (company names + vetted aliases,
    # lowercased) shared by every iterator — boundaries must agree.
    alias_map = _merged_quote_aliases()
    known_bare = set(resolver_map) | set(alias_map)
    # One boundary walk per note, shared by all three iterators (perf: the
    # walk is O(content) and identical for each iterator's purposes — the
    # g4sec contract is that every iterator sees the SAME boundary set).
    bounds = _structural_boundaries(content, known_bare)
    sections = list(iter_company_sections(content, known_bare, bounds))
    if sections:
        q_batch, m_batch = _extract_sections(sections, edition, stem, resolver_map)
        quotes.extend(q_batch)
        metrics.extend(m_batch)
    for sec, raw, kind in iter_sector_sections(content, known_bare, bounds):
        for q in extract_quotes(sec, edition, stem):
            q.properties["kind"] = kind
            q.properties["heading"] = raw
            quotes.append(q)
    for sec in iter_edition_note_section(content, stem, known_bare, bounds):
        for q in extract_quotes(sec, edition, stem):
            q.properties["kind"] = "edition_note"
            quotes.append(q)
    return quotes, metrics


def scan(
    target: str,
    conn,
    corpus: Corpus | None = None,
    workers: int = 1,
) -> tuple[list[Quote], list[Metric]]:
    """Scan one or more newsletter files; return ``(quotes, metrics)``.

    ``workers``: process fan-out for the per-file scan (default: serial =
    1; ``--workers N`` opts into the process pool). The pool shards
    only the file-reading + regex phase — ``_scan_one_file`` is pure
    (docstring: thread-safe, no DB) and ``ex.map`` preserves input order,
    so aggregation is deterministic. Small targets (< 8 files) always run
    serial: fork startup exceeds the win.

    Serial is the default as of 2026-11-19: at the current 131-file corpus
    the pool costs more than it saves on the live box — measured 30.8 s
    pooled (default and ``--workers 4``) vs 7.9 s serial (7.2 s CPU),
    consistently since the 2026-11-12 window (perf leg 15.5–36.3 s vs the
    9.0 s budget). The fork+import+IPC overhead of spinning the pool
    dominates a scan whose whole CPU cost is ~7 s; the pool only pays on a
    corpus several times larger.
    """
    # S1a single-DB-query: was N queries (one per file via _resolve_entities), now 1.
    # S1b corpus: when corpus is given (maint --full --corpus), iterate over pre-parsed notes instead of re-walking.
    resolver_map = _build_resolver_map(conn)
    if corpus is not None:
        return _scan_corpus(corpus, target, resolver_map, workers=workers)
    paths = [
        p
        for p in _expand_paths(target)
        if p.name != "image_map.md" and p.parent.name not in _NEWSLETTER_CHROME_NAMES
    ]
    if target == "findata":
        # Whole-vault target scans the three NEWSLETTER trees only (mirror of
        # _corpus_paths): Companies/Sectors/Quotes notes are render surfaces,
        # not sources — scanning them re-extracts rendered blocks as new
        # quotes (S3 blockquote tolerance made that a live feedback loop).
        paths = [p for p in paths if any(t in p.parts for t in _NEWSLETTER_TREES)]
    if not paths:
        return [], []
    n_workers = int(workers or 1)
    if n_workers <= 1 or len(paths) < 8:
        return _scan_serial(paths, resolver_map)
    return _scan_parallel(paths, resolver_map, n_workers)


def _corpus_paths(corpus: Corpus, target: str) -> list[Path]:
    """Select corpus notes for ``target`` (S1b path selection).

    Whole-vault target (``findata``) means the three newsletter trees;
    anything else is an exact path set.
    """
    # The module-level Corpus alias is Optional (optional dep); scan()
    # narrows before dispatch — a None reaching here is a caller bug.
    if corpus is None:
        raise ValueError("_corpus_paths requires a loaded Corpus")
    target_paths = set(_expand_paths(target))
    whole_vault = str(target) == "findata" or (
        len(target_paths) == 1 and target_paths.pop().as_posix() == "findata"
    )
    if whole_vault:
        # Whole-vault target: the three newsletter trees ONLY — mirror of the
        # plain-path filter in scan(). The corpus walk returns every findata
        # note; without this filter it would re-extract the rendered chatter
        # (S3) / key-figures blocks from Companies/Sectors notes as fresh
        # quotes+metrics — the exact live feedback loop scan() is built to
        # avoid (and the reason vault arrives at 8,186 quotes while
        # "corpus" saw 33,730).
        return [
            Path(n.path)
            for n in corpus.notes
            if n.path.name != "image_map.md"
            and n.path.parent.name not in _NEWSLETTER_CHROME_NAMES
            and any(t in n.path.parts for t in _NEWSLETTER_TREES)
        ]
    target_set = {Path(t).as_posix() for t in _expand_paths(target)}
    return [Path(n.path) for n in corpus.notes if n.path.as_posix() in target_set]


def _scan_corpus(
    corpus: Corpus,
    target: str,
    resolver_map: dict[str, str],
    workers: int | None = None,
) -> tuple[list[Quote], list[Metric]]:
    """Corpus fast path (S1b): scan pre-parsed notes, no file re-reads.

    Filters to the three newsletter trees for the whole-vault target
    (mirror of the plain-path filter). For the common multi-file case it
    farms the in-memory texts across the same process pool as
    ``_scan_parallel`` (stride-sharded, re-interleaved to path order) so
    the shared walk is a speedup rather than a serial regression; files
    missing from the corpus parse fall back to ``_scan_one_file``.
    """
    if corpus is None:  # Optional module alias — scan() narrows first
        raise ValueError("_scan_corpus requires a loaded Corpus")
    paths = _corpus_paths(corpus, target)
    by_path_text = {n.path.as_posix(): n.text for n in corpus.notes}
    items = [
        (p.as_posix(), by_path_text[p.as_posix()]) for p in paths if p.as_posix() in by_path_text
    ]

    import os as _os

    n_workers = min(4, _os.cpu_count() or 1) if workers is None else workers
    if n_workers > 1 and len(items) >= 8:
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool

        from helpers.graph._insights_worker import _scan_text_chunk_arg as _worker_arg

        chunks = [items[i::n_workers] for i in range(n_workers)]
        try:
            with ProcessPoolExecutor(max_workers=n_workers) as ex:
                by_path: dict[str, tuple[list[dict], list[dict]]] = {}
                for chunk_out in ex.map(_worker_arg, [(c, resolver_map) for c in chunks]):
                    for fp, q_dicts, m_dicts in chunk_out:
                        by_path[fp] = (q_dicts, m_dicts)
            quotes: list[Quote] = []
            metrics: list[Metric] = []
            for md in paths:
                if md.as_posix() not in by_path:  # not in the corpus parse — file read
                    q_batch, m_batch = _scan_one_file(md, resolver_map)
                    quotes.extend(q_batch)
                    metrics.extend(m_batch)
                    continue
                q_dicts, m_dicts = by_path[md.as_posix()]
                quotes.extend(Quote(**d) for d in q_dicts)
                metrics.extend(Metric(**d) for d in m_dicts)
            return quotes, metrics
        except BrokenProcessPool:
            print(
                "WARNING: ProcessPoolExecutor crashed, falling back to serial",
                file=sys.stderr,
            )
    quotes: list[Quote] = []
    metrics: list[Metric] = []
    for md in paths:
        text = by_path_text.get(md.as_posix())
        if text is None:  # not in the corpus parse — fall back to a file read
            q_batch, m_batch = _scan_one_file(md, resolver_map)
            quotes.extend(q_batch)
            metrics.extend(m_batch)
            continue
        stem = md.stem
        q_batch, m_batch = _scan_content(text, stem, _edition_title(stem, text), resolver_map)
        quotes.extend(q_batch)
        metrics.extend(m_batch)
    return quotes, metrics


def _scan_parallel(
    paths: list[Path], resolver_map: dict[str, str], n_workers: int
) -> tuple[list[Quote], list[Metric]]:
    """Parallel map phase (S3b): stride-shard files across workers so the
    resolver map pickles once per worker, not once per file. S1b rule:
    target `helpers.graph._insights_worker` (always importable), never a
    `__main__` attribute, or ForkServer children fail AttributeError."""
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool

    from helpers.graph._insights_worker import _scan_chunk_arg as _worker_arg

    chunks = [([str(p) for p in paths[i::n_workers]], resolver_map) for i in range(n_workers)]
    try:
        with ProcessPoolExecutor(max_workers=n_workers) as ex:
            # Re-interleave stride chunks into path order: identical to
            # serial down to row order (render + apply stay deterministic).
            by_path: dict[str, tuple[list[dict], list[dict]]] = {}
            for chunk_out in ex.map(_worker_arg, chunks):
                for fp, q_dicts, m_dicts in chunk_out:
                    by_path[fp] = (q_dicts, m_dicts)
            quotes: list[Quote] = []
            metrics: list[Metric] = []
            for md in paths:
                q_dicts, m_dicts = by_path[str(md)]
                quotes.extend(Quote(**d) for d in q_dicts)
                metrics.extend(Metric(**d) for d in m_dicts)
            return quotes, metrics
    except BrokenProcessPool:
        print(
            "WARNING: ProcessPoolExecutor crashed, falling back to serial",
            file=sys.stderr,
        )
        return _scan_serial(paths, resolver_map)


def _scan_serial(
    paths: list[Path], resolver_map: dict[str, str]
) -> tuple[list[Quote], list[Metric]]:
    """Serial per-file scan (pool fallback + small-target fast path)."""
    quotes: list[Quote] = []
    metrics: list[Metric] = []
    for md in paths:
        q_batch, m_batch = _scan_one_file(md, resolver_map)
        quotes.extend(q_batch)
        metrics.extend(m_batch)
    return quotes, metrics


def _cli(argv: list[str] | None = None) -> int:  # noqa: C901
    p = argparse.ArgumentParser(
        description="Derive the quotes + company_metrics tables (the concall-body "
        "capture layer) from newsletter prose, and render auto "
        "`## The Chatter — <edition>` blocks into company notes.",
    )
    p.add_argument(
        "target",
        nargs="?",
        default="findata",
        help="Newsletter .md file, directory, or glob (default: findata). "
        "Sectors/Companies subfolders are skipped (no concall sections).",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="Write quote/metric rows + render note blocks (default: dry-run).",
    )
    p.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print every quote + metric in addition to the summary.",
    )
    p.add_argument(
        "--no-notes",
        action="store_true",
        help="Skip the note-rendering pass (DB write only).",
    )
    p.add_argument(
        "--stale-only",
        action="store_true",
        help="Render only notes whose evidence moved: skip notes whose "
        "generated.by is this tool AND max(sources[].last_modified) "
        "<= generated.at AND every scanned edition is already in "
        "sources[]. Notes without sources always render; rendered "
        "notes also get newly referenced editions spliced into "
        "sources[]. The first run after an OKF backfill re-renders "
        "all sourced notes (backfill stamps are not render stamps).",
    )
    p.add_argument(
        "--corpus",
        action="store_true",
        help="S1b: use helpers.core.corpus shared walk (maint --full) — one walk for all derivations.",
    )
    p.add_argument(
        "--kf-manifest",
        metavar="FILE",
        default=None,
        help="Render Key-Figures blocks for the listed entities from the "
        "PERSISTED company_metrics table (one entity name or note path "
        "per line, '#' comments). The scan pass only sees metrics "
        "collected from the editions it read, so DB rows written by "
        "other writers (enrich_from_yfinance) never rendered — this "
        "backfills exactly those notes. Manifest entities render from "
        "DB truth; normal scan-based rendering is unchanged.",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Process fan-out for the per-file scan (default: serial; N>1 "
        "opts into the process pool — measured slower than serial at the "
        "current corpus size, 30.8 s pooled vs 7.9 s serial, 2026-11-19). "
        "Small targets (< 8 files) run "
        "serial regardless.",
    )
    args = p.parse_args(argv)
    # S5: one gate snapshot per invocation (never carried across runs).
    _reset_gate_snapshot()

    conn = connect()
    try:
        # S1b: when --corpus, share one walk across maint --full
        if args.corpus and _HAS_CORPUS:
            try:
                # For Corpus, target is findata newsletters; load full findata and filter in scan via corpus param
                _corpus = Corpus.load("findata", workers=1, use_cache=True)  # ty: ignore[missing-union-attribute]
                quotes, metrics = scan(args.target, conn, corpus=_corpus, workers=args.workers)
            except Exception:
                quotes, metrics = scan(args.target, conn, workers=args.workers)
        else:
            quotes, metrics = scan(args.target, conn, workers=args.workers)

        # --- S1/S2/S3/S4: pre-write hygiene and gate (markdown_parse S2 slice) ---
        by_speaker: dict[str, int] = {}
        for q in quotes:
            key = q.speaker_name or "(anonymous)"
            by_speaker[key] = by_speaker.get(key, 0) + 1
        entities_with_quotes = {q.entity for q in quotes}

        # S1/S2: deterministic duplicate-fact collapse + skip guard (S2 of
        # markdown_parse_procedure_audit).
        N = len(metrics)
        collapsed_clusters, distinct = _collapse_metrics(metrics)
        # S2 provenance contract: verify each row's sentence against the
        # EDITION file it was scanned from (stem encoded in source_ref).
        stem_paths = {p.stem: p for p in _expand_paths(args.target)}
        retained, skipped = _skip_guard(distinct, stem_paths)
        C = sum(c - 1 for _, c in collapsed_clusters if c > 1)
        K = len(skipped)
        R = len(retained)

        entities_with_metrics = {m.entity for m in retained}

        # Summary.
        print(
            f"quotes={len(quotes)} metrics={N} -> {R} rows for apply "
            f"({C} collapsed, {K} skipped) "
            f"entities_quotes={len(entities_with_quotes)} "
            f"entities_metrics={len(entities_with_metrics)} "
            f"({'apply' if args.apply else 'dry-run'})",
            file=sys.stderr,
        )
        if quotes:
            attributed = sum(1 for q in quotes if q.speaker_name)
            print(
                f"  quotes_attributed={attributed} "
                f"({100 * attributed / len(quotes):.0f}%) "
                f"distinct_speakers={len(by_speaker)}",
                file=sys.stderr,
            )
        if retained:
            by_unit: dict[str, int] = {}
            for m in retained:
                by_unit[m.unit or "(none)"] = by_unit.get(m.unit or "(none)", 0) + 1
            print(f"  metrics_by_unit: {by_unit}", file=sys.stderr)

        # --- S3 decision brief (pre-write gate) ---
        brief_lines: list[str] = []
        brief_lines.append(f"derive-insights gate — {N} metric rows scanned")
        brief_lines.append(f"  distinct facts: {R} ({N} - {C} collapsed - {K} skipped)")
        brief_lines.append(f"  mechanical remainder: {R} rows pass unchanged to apply_metrics")
        brief_lines.append(
            "  write gate: no row is dropped by model verdict; retained rows await the operator"
        )
        if collapsed_clusters:
            brief_lines.append(f"  collapsed: {C} rows across {len(collapsed_clusters)} clusters:")
            for key, count in sorted(
                collapsed_clusters, key=lambda t: (-t[1], t[0][0], t[0][1], t[0][2])
            ):
                entity, edition, v_can = key
                brief_lines.append(f"    {v_can} x{count} (entity={entity}, edition={edition!r})")
        if skipped:
            brief_lines.append(f"  skipped: {K} (no full quote):")
            for s in skipped[:20]:
                brief_lines.append(f"    - {s}")
            if len(skipped) > 20:
                brief_lines.append(f"    ... and {len(skipped) - 20} more")
        brief_lines.append("")
        brief_lines.append("No judgment reaches the write; the brief is advisory only.")

        # S4: optional advisory enrichment — mercury-decide:free per retained
        # metric. Only when TYPED_JUDGMENT=1; advisory only, never drops a row.
        shortlist: list[tuple[Metric, tj.CallResult]] = []
        if os.environ.get("TYPED_JUDGMENT"):
            try:
                from helpers.core import typed_judgment as tj

                tol = 0.2
                for m in retained:
                    state = (
                        f"Edition {m.as_of_edition or ''} for {m.entity}: "
                        f'source quote = "{m.source_quote or ""}"'
                    )

                    q1 = tj.noul(
                        "is this a standalone recordable business metric, or a passing mention? (noul = P(standalone metric))",
                        {
                            "standalone": "recordable business metric",
                            "passing": "passing mention",
                        },
                    )
                    q2 = tj.choice(
                        "what kind of metric is this?",
                        {
                            "capacity": "capacity",
                            "margin": "margin",
                            "growth": "growth",
                            "share": "share",
                            "cost": "cost",
                            "guidance": "guidance",
                            "other": "other",
                        },
                    )
                    verdict = tj.ask(
                        state,
                        {"q1": q1, "q2": q2},
                        "inception/mercury-decide:free",
                        use_cache=True,
                    )
                    if verdict.error is None and "q1" in verdict.answers:
                        shortlist.append((m, verdict))
            except Exception as exc:  # never let a carrier fail the write
                brief_lines.append(f"  [S4 advisory skipped: {exc}]")
        brief_lines.append("")
        brief_lines.append("  ranked shortlist (worst first, |P(standalone)-0.5| <= 0.2, top=3):")
        tol = 0.2

        def _ambiguity(v: tj.CallResult) -> float | None:
            p = v.answers.get("q1", {}).get("noul")
            return abs(float(p) - 0.5) if p is not None else None

        if shortlist:
            scored = sorted(
                shortlist,
                key=lambda t: (_ambiguity(t[1]) or 1.0, t[0].entity, t[0].value_raw),
            )
            shown = 0
            for m, v in scored:
                a = _ambiguity(v)
                if a is None or a > tol:
                    break
                shown += 1
                p = v.answers.get("q1", {}).get("noul")
                brief_lines.append(f"### {m.entity} @ {m.as_of_edition} ({m.value_raw}):")
                verdict_line = (
                    "the carrier is ambivalent — you decide"
                    if a <= tol
                    else "the carrier is confident — advisory only"
                )
                brief_lines.append(verdict_line)
                brief_lines.append("")
                brief_lines.append(
                    f"QUESTION: is {m.value_raw} a standalone recordable business metric, or a passing mention?"
                )
                brief_lines.append("")
                brief_lines.append("WHAT THE CARRIER SAYS (advisory only):")
                brief_lines.append(
                    f"  - inception/mercury-decide:free: {tj.describe_answer({'noul': p})}"
                )
                brief_lines.append("")
                brief_lines.append("The carrier does not get a vote on the write.")
                brief_lines.append("")
            if shown < len(scored):
                brief_lines.append(f"    ... and {len(scored) - shown} more borderline rows")
        elif shortlist:
            brief_lines.append("    (none within 0.2 of the boundary)")
        else:
            brief_lines.append("    (S4 disabled: set TYPED_JUDGMENT=1)")
        brief_lines.append("")
        brief_lines.append("  the same brief is written to outputs/derive_insights.md below.")
        print("\n".join(brief_lines))

        # Write the gate brief to outputs/ (the unattended maint-full path
        # has no human — write the block as the audit expects).
        try:
            outputs_dir = PROJECT_ROOT / "outputs"
            outputs_dir.mkdir(exist_ok=True)
            (outputs_dir / "derive_insights.md").write_text(
                "\n".join(brief_lines), encoding="utf-8"
            )
        except OSError as exc:
            print(
                f"  [brief: could not write {outputs_dir}/derive_insights.md: {exc}]",
                file=sys.stderr,
            )

        # S1/S2: dedupe + skip guard have now narrowed the stream; all
        # downstream apply/render passes run on the retained set.
        metrics = retained

        # One edition index for the whole run: normalizes as_of_edition to
        # stems at the write boundary + the render-side splice machinery.
        index = source_note_index(PROJECT_ROOT / "findata")
        if args.apply:
            # S4: the Quotes catch-all entity must exist before catch-all
            # quote rows insert (quotes.entity FKs to entities).
            created = ensure_quotes_catchall(conn)
            if any(created.values()):
                print(f"catch-all: created {created}.", file=sys.stderr)
            # S4/G5: edition entities for edition_note rows are
            # pipeline-mechanical (parse_newsletter creates them at ingest);
            # a missing one is an ingest gap — create it so masthead rows
            # are captured, not dropped.
            known = {r[0] for r in conn.execute("SELECT name FROM entities").fetchall()}
            # derive_cited_in stub-collision guard by normalized_name (the
            # quote's entity may be a real company whose *display name* differs
            # from the stem — never mint an edition that collides with it).
            owned = {
                r[0]
                for r in conn.execute(
                    "SELECT normalized_name FROM entities "
                    "WHERE entity_type != 'edition' AND normalized_name IS NOT NULL"
                ).fetchall()
            }
            for q in quotes:
                if (
                    q.properties.get("kind") != "edition_note"
                    or q.entity in known
                    or q.entity in owned
                ):
                    continue
                note_path = None
                for tree in _NEWSLETTER_TREES:
                    cand = PROJECT_ROOT / "findata" / tree / f"{q.entity}.md"
                    if cand.exists():
                        note_path = f"findata/{tree}/{q.entity}.md"
                        break
                conn.execute(
                    "INSERT INTO entities (name, entity_type, normalized_name, file_path) "
                    "VALUES (?, 'edition', ?, ?)",
                    (q.entity, q.entity, note_path),
                )
                known.add(q.entity)
                print(f"edition entity created: {q.entity} ({note_path})", file=sys.stderr)
            conn.commit()
        q_res = apply_quotes(quotes, conn=conn, dry_run=not args.apply, index=index)
        m_res = apply_metrics(metrics, conn=conn, dry_run=not args.apply, index=index)
        action = "persist" if args.apply else "would persist"
        print(
            f"quotes {action}: {q_res.inserted} new, "
            f"{q_res.kept} unchanged, {q_res.deleted} stale.",
            file=sys.stderr,
        )
        print(
            f"metrics {action}: {m_res.inserted} new, "
            f"{m_res.kept} unchanged, {m_res.deleted} stale.",
            file=sys.stderr,
        )

        # Note rendering: chatter blocks (quotes) + key-figures blocks (metrics).
        if not args.no_notes:
            by_entity_edition: dict[tuple[str, str | None], list[Quote]] = {}
            for q in quotes:
                # S4: edition_note rows are table-only (masthead commentary
                # already lives in the edition note upstream) — never rendered.
                if q.properties.get("kind") == "edition_note":
                    continue
                key = (q.entity, q.as_of_edition)
                bucket = by_entity_edition.get(key)
                if bucket is None:
                    bucket: list[Quote] = []
                    by_entity_edition[key] = bucket
                bucket.append(q)
            # Reuse the run-level index built above the apply calls (the
            # splice + gate-amendment machinery resolves edition strings
            # through it).
            written, skipped, gated = render_notes(
                by_entity_edition,
                dry_run=not args.apply,
                conn=conn,
                stale_only=args.stale_only,
                index=index,
            )
            n_action = "wrote" if args.apply else "would write"
            print(
                f"{written} notes {n_action} (chatter block and/or sources "
                f"splice; {skipped} edition blocks skipped — hand-written "
                f"block preserved"
                + (f"; {gated} notes gated by --stale-only" if args.stale_only else "")
                + ").",
                file=sys.stderr,
            )
            # Key Figures (auto) blocks from metrics. Evidence is the UNION:
            # scan-collected rows (accurate for this run's dry-run preview,
            # not yet persisted) for entities the scan touched, plus every
            # PERSISTED row in company_metrics for entities it didn't —
            # rows written by other writers (enrich_from_yfinance) carry no
            # edition footprint and were invisible to the scan-only map
            # (thin_tail S1a: 477 entities held metrics without a render).
            metrics_by_entity: dict[str, list[Metric]] = {}
            for m in metrics:
                metrics_by_entity.setdefault(m.entity, []).append(m)
            db_entities = [
                r[0]
                for r in positional_rows(
                    conn.execute("SELECT DISTINCT entity FROM company_metrics")
                )
                if r[0] not in metrics_by_entity
            ]
            for i in range(0, len(db_entities), 500):
                metrics_by_entity.update(_metrics_from_db(conn, db_entities[i : i + 500]))
            if args.kf_manifest:
                mf_entities = _kf_manifest_entities(args.kf_manifest)
                if mf_entities:
                    # Manifest entities render from DB truth only — their
                    # scan-collected rows are already persisted there, so
                    # keeping the scan entry would double-count.
                    for e in mf_entities:
                        metrics_by_entity.pop(e, None)
                    metrics_by_entity.update(_metrics_from_db(conn, mf_entities))
                    print(
                        f"kf-manifest: {len(mf_entities)} entities seeded from company_metrics.",
                        file=sys.stderr,
                    )
            kf_written, kf_gated = render_metrics_notes(
                metrics_by_entity,
                dry_run=not args.apply,
                conn=conn,
                stale_only=args.stale_only,
                index=index,
            )
            print(
                f"{kf_written} key-figures notes {n_action}"
                + (f" ({kf_gated} notes gated by --stale-only)" if args.stale_only else "")
                + ".",
                file=sys.stderr,
            )
            # Peers (auto) blocks from graph_edges (thin_tail S3.3): DB-side
            # evidence like Key Figures — competes_with + semantic_peer.
            peers_by_entity = _peers_from_db(conn)
            pw, pg = render_peers_notes(
                peers_by_entity,
                dry_run=not args.apply,
                conn=conn,
                stale_only=args.stale_only,
            )
            print(
                f"{pw} peers notes {n_action}"
                + (f" ({pg} notes gated by --stale-only)" if args.stale_only else "")
                + ".",
                file=sys.stderr,
            )

        if args.verbose:
            for q in sorted(quotes, key=lambda x: (x.entity, x.as_of_edition or "")):
                spk = f"{q.speaker_name} ({q.speaker_title})" if q.speaker_name else "(anon)"
                print(f"[Q] {q.entity} | {q.as_of_edition} | {spk} | {q.quote_text[:90]}…")
            for m in sorted(metrics, key=lambda x: (x.entity, x.as_of_edition or "")):
                print(
                    f"[M] {m.entity} | {m.as_of_edition} | {m.metric_label} | "
                    f"{m.value_raw} | {m.unit} | {(m.source_quote or '')[:70]}"
                )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
