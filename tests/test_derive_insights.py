#!/usr/bin/env python3
"""Tests for helpers/graph/derive_insights.py — the concall-body capture layer.

Two layers, mirroring test_derive_events.py:
  * The pure extractors (iter_company_sections / extract_quotes /
    extract_metrics / render_chatter_block / _replace_or_insert_block) are
    pure functions over text — these pin the PARSING contract: which lines are
    sections, quotes, attributions, and magnitudes, and which are rejected.
  * apply_quotes / apply_metrics hit a temp SQLite DB — these pin the
    DELETE-then-INSERT idempotency + manual-row preservation contract.

The two headline correctness properties (each has a dedicated test class):
  - CURATION-SAFETY: a hand-written `## The Chatter — <edition>` block is
    NEVER clobbered by the auto block. This is the critical property — the
    auto pass must only fill empty notes, never overwrite human/agent work.
  - ATTRIBUTION COVERAGE: every observed attribution-line form in the corpus
    parses to (name, title). The corpus survey found 7+ forms.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]

from helpers.graph import derive_insights as di  # noqa: E402


# --------------------------------------------------------------------------- #
# Minimal schema for DB-backed tests (entities + quotes + company_metrics).   #
# --------------------------------------------------------------------------- #
from tests.schema import ENTITIES_MINIMAL  # noqa: E402


def _schema_sql():
    return (
        ENTITIES_MINIMAL
        + """
    CREATE TABLE quotes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity TEXT NOT NULL,
        quote_text TEXT NOT NULL,
        paraphrase TEXT,
        speaker_name TEXT,
        speaker_title TEXT,
        as_of_edition TEXT,
        source_ref TEXT NOT NULL,
        properties TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        valid_from TEXT,
        valid_to TEXT,
        date_precision TEXT,
        date_source TEXT,
        UNIQUE(entity, quote_text, as_of_edition)
    );
    CREATE TABLE company_metrics(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity TEXT NOT NULL,
        metric_label TEXT,
        value_raw TEXT NOT NULL,
        value_num REAL,
        unit TEXT,
        period TEXT,
        as_of_edition TEXT,
        source_quote TEXT,
        source_ref TEXT NOT NULL,
        properties TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """
    )


def _connect(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "test_insights.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(_schema_sql())
    return conn


# A representative two-company newsletter fragment with every attribution form.
_SAMPLE_NEWSLETTER = """\
# Marico DLF BSE

Welcome to the 76th edition of The Chatter.

## FMCG

## Marico Ltd. | Large Cap | FMCG

Marico is a leading Indian consumer goods company.

## [Concall]

The flagship Parachute brand achieved a five-year high in volume growth.

"Parachute Rigids delivered 10% volume growth, its strongest performance in the last 20 quarters, and gained more than 400 basis points in volume share, marking a new high."

## — Saugata Gupta, MD & CEO

The company remains committed to its long-term vision.

"With copra prices having corrected by about 35% from peak levels, we expect prices to remain range-bound."

— Saugata Gupta, MD & CEO

Cold-pressed oils offer significantly higher profit margins.

"I believe cold-pressed oil is a category of the future, and therefore we are investing in it."

-Saugata Gupta, MD & CEO

Margin defense is the priority.

"We will try to hold the gross margin percentage at the level of last year."

Badal Bagri, Group CFO

## Real Estate

## DLF | Large Cap | Real Estate

DLF is a real estate development company.

## [Concall]

The flagship ultra-luxury project has been a remarkable success.

"Dahlias has been the biggest success so far over the last eighteen months. We are almost 65% sold."

-Akash Ohri, Managing Director & Chief Business Officer

## Discussion about this post

Leave a comment.
"""


# --------------------------------------------------------------------------- #
# Segmenter                                                                   #
# --------------------------------------------------------------------------- #
class TestSegmenter:
    def test_finds_each_company_section(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        names = [s.canonical_name for s in sections]
        assert "Marico" in names
        assert "DLF" in names

    def test_section_body_spans_concall_subheadings(self):
        """The body must include the [Concall] sub-heading and everything up
        to the next STRUCTURAL heading (sector/company), not break at every
        `##`. This was the original bug: body was 4 lines, missing all quotes."""
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        # The body must contain the verbatim quote text (proves it spans the
        # full concall block, not just the heading + descriptor).
        assert "Parachute Rigids delivered 10% volume growth" in marico.body
        assert "## [Concall]" in marico.body

    def test_canonicalizes_ltd_suffix(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        assert "Ltd" not in marico.canonical_name

    def test_sector_heading_terminates_previous_section(self):
        """A `## FMCG` sector heading is a structural boundary — the previous
        company's body must not run past it into the next company."""
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        # DLF's quote must NOT appear in Marico's body.
        assert "Dahlias has been the biggest success" not in marico.body

    def test_skips_newsletter_chrome(self):
        """`## Discussion about this post` / `## Comments` are chrome, not
        structural boundaries that should appear as phantom sections."""
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        names = [s.canonical_name for s in sections]
        assert "Discussion about this post" not in names


# --------------------------------------------------------------------------- #
# Attribution parsing — every observed form in the corpus                     #
# --------------------------------------------------------------------------- #
class TestAttributionForms:
    """Pin every attribution-line variant found in the corpus survey. Each
    must parse to (name, title); the role-only form returns (None, None)."""

    @pytest.mark.parametrize(
        "line,name,title",
        [
            ("## — Saugata Gupta, MD & CEO", "Saugata Gupta", "MD & CEO"),
            ("— Saugata Gupta, MD & CEO", "Saugata Gupta", "MD & CEO"),
            ("-Saugata Gupta, MD & CEO", "Saugata Gupta", "MD & CEO"),
            ("Badal Bagri, Group CFO", "Badal Bagri", "Group CFO"),
            ("- Akash Ohri, MD & CBO", "Akash Ohri", "MD & CBO"),
            # Title in parens form.
            ("- Suvankar Sen (MD & CEO)", "Suvankar Sen", "MD & CEO"),
            (
                "- George Muthoot (Managing Director)",
                "George Muthoot",
                "Managing Director",
            ),
            # Name-only form (title is None).
            ("- Mohit Malhotra", "Mohit Malhotra", None),
            # Single-letter-initial names.
            ("- K Krithivasan, CEO", "K Krithivasan", "CEO"),
            (
                "- T. V. Chowdary, Managing Director",
                "T. V. Chowdary",
                "Managing Director",
            ),
        ],
    )
    def test_parses_named_attribution(self, line, name, title):
        result = di._parse_attribution(line)
        assert result is not None
        assert result == (name, title)

    def test_role_only_heading_returns_anonymous(self):
        """`## Management, Executive` signals an anonymous quote (speaker
        NULL), not a missing attribution."""
        result = di._parse_attribution("## Management, Executive")
        assert result == (None, None)

    @pytest.mark.parametrize(
        "line",
        [
            "",  # blank
            "The company said it expects growth.",  # prose (lowercase start)
            '"Another verbatim quote here that is long enough to look like a quote."',  # next quote
            "## FMCG",  # bare sector heading (no dash)
            "---",  # section break
            "*Source: The Chatter — Edition",  # source footer
            "![[images/foo.jpeg]]",  # image embed
            "## Real Estate",  # sector heading
        ],
    )
    def test_rejects_non_attribution(self, line):
        assert di._parse_attribution(line) is None

    def test_rejects_prose_starting_with_the(self):
        """`The company announced...` must not be mistaken for an attribution."""
        assert di._parse_attribution("The company announced a new partnership today.") is None


# --------------------------------------------------------------------------- #
# Quote extraction (end-to-end over the sample newsletter)                    #
# --------------------------------------------------------------------------- #
class TestExtractQuotes:
    def test_extracts_all_quotes_with_attribution(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        quotes = di.extract_quotes(marico, "Marico DLF BSE", "Marico_DLF_BSE")
        assert len(quotes) == 4
        # Every quote is attributed (the sample uses 4 different attribution forms).
        assert all(q.speaker_name for q in quotes)
        # The first quote's paraphrase is the line before it.
        assert "five-year high" in (quotes[0].paraphrase or "")

    def test_quote_text_has_no_surrounding_quotes(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        quotes = di.extract_quotes(marico, "Marico DLF BSE", "Marico_DLF_BSE")
        for q in quotes:
            assert not q.quote_text.startswith('"')
            assert not q.quote_text.endswith('"')

    def test_local_engine_italic_wrapped_quotes_extracted(self):
        # pdf_conv_md.py/pymupdf4llm italicizes every physical line and uses
        # typographic quotes, so a quote arrives as `_\u201cfirst line_` ...
        # `_closing line.\u201d_` with a `_— Name, Title_` attribution. The walker
        # must unwrap the emphasis and normalize the quotes before its
        # `"`-anchored matching (Chatter #83 yielded 0 quotes before the fix).
        body = (
            "## [Concall]\n"
            "Price hikes hadn't flowed through in Q1, creating scope for margin recovery.\n"
            "_\u201cIf we compare this with respect to the West Asia conflict impact, the price"
            " action compensated in the first quarter is very less._\n"
            "_In the coming quarters, I think you will see the impact.\u201d_\n"
            "_\u2014 Anand Sultania, Chief Financial Officer_\n"
        )
        section = di.CompanySection("Borosil", 1, body)
        quotes = di.extract_quotes(section, "Borosil Orchid Welspun", "Borosil_Orchid_Welspun")
        assert len(quotes) == 1
        q = quotes[0]
        assert not q.quote_text.startswith(('"', "_", "\u201c"))
        assert not q.quote_text.endswith(('"', "_", "\u201d"))
        assert q.speaker_name == "Anand Sultania"
        assert q.speaker_title == "Chief Financial Officer"
        assert q.paraphrase is not None  # narrow for ty
        assert "margin recovery" in q.paraphrase

    def test_source_ref_carries_stem_and_line(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        marico = next(s for s in sections if s.canonical_name == "Marico")
        quotes = di.extract_quotes(marico, "Marico DLF BSE", "Marico_DLF_BSE")
        for q in quotes:
            assert q.source_ref.startswith("derive:quotes:Marico_DLF_BSE:")
            assert q.source_ref.endswith(str(marico.heading_line))

    def test_dlf_section_quote_attribution(self):
        sections = list(di.iter_company_sections(_SAMPLE_NEWSLETTER))
        dlf = next(s for s in sections if s.canonical_name == "DLF")
        quotes = di.extract_quotes(dlf, "Marico DLF BSE", "Marico_DLF_BSE")
        assert len(quotes) == 1
        assert quotes[0].speaker_name == "Akash Ohri"
        assert "Managing Director" in (quotes[0].speaker_title or "")

    def test_horizontal_rule_in_body_does_not_infinite_loop(self):
        """Regression: a `---` line inside a concall body caused an infinite
        loop (the paraphrase accumulator did `continue` without advancing i).
        Guard with a timeout via a tiny body that would hang under the bug."""
        import signal

        body = (
            "## [Concall]\n\n"
            "A paraphrase line before the rule.\n"
            "---\n"  # this line triggered the infinite loop
            "Another paraphrase after.\n"
            '"A verbatim quote here that is long enough to qualify."\n'
            "- Speaker Name, CEO\n"
        )
        section = di.CompanySection("X", 1, body)

        def handler(signum, frame):
            raise TimeoutError("extract_quotes infinite-looped")

        signal.signal(signal.SIGALRM, handler)
        signal.alarm(3)
        try:
            quotes = di.extract_quotes(section, "Ed", "stem")
        finally:
            signal.alarm(0)
        assert len(quotes) == 1


# --------------------------------------------------------------------------- #
# Metric extraction + precision guards                                        #
# --------------------------------------------------------------------------- #
class TestExtractMetrics:
    def test_extracts_inr_crore_figure(self):
        body = (
            "## [Concall]\n\n"
            "Revenue from operations stood at Rs.2,75,972 crore against "
            "Rs.2,32,855 crore last year."
        )
        section = di.CompanySection("Test Co", 1, body)
        metrics = di.extract_metrics(section, "Ed", "stem")
        assert any(m.value_raw and "crore" in m.value_raw.lower() for m in metrics)
        assert any(m.unit == "crore" for m in metrics)

    def test_extracts_percent_and_bps(self):
        body = (
            "## [Concall]\n\n"
            "EBITDA margin expanded by 30 basis points versus Q1. "
            "We expect full-year EBITDA margin expansion of 140-150 bps."
        )
        section = di.CompanySection("Test Co", 1, body)
        metrics = di.extract_metrics(section, "Ed", "stem")
        units = {m.unit for m in metrics}
        assert "bps" in units

    def test_rejects_non_financial_context(self):
        """Counts of employees/stores/customers are NOT money magnitudes —
        the dominant false-positive class in the corpus."""
        body = (
            "## [Concall]\n\n"
            "We now have 2,50,000 employees across 1,200 stores and 50 million customers."
        )
        section = di.CompanySection("Test Co", 1, body)
        metrics = di.extract_metrics(section, "Ed", "stem")
        # None of the figures should be captured (all are non-financial context).
        for m in metrics:
            assert m.unit not in ("crore", "lakh", "bn_usd", "mn_usd")

    def test_extracts_usd_billion(self):
        body = "## [Concall]\n\nWe raised USD 400 million via a senior unsecured bond offering."
        section = di.CompanySection("Test Co", 1, body)
        metrics = di.extract_metrics(section, "Ed", "stem")
        assert any(m.unit == "mn_usd" for m in metrics)

    def test_classifies_metric_label(self):
        body = "## [Concall]\n\nRevenue grew 23% and EBITDA margin expanded by 140 bps."
        section = di.CompanySection("Test Co", 1, body)
        metrics = di.extract_metrics(section, "Ed", "stem")
        labels = {m.metric_label for m in metrics if m.metric_label}
        assert "revenue" in labels or "growth" in labels
        assert "ebitda_margin" in labels or "margin" in labels


# --------------------------------------------------------------------------- #
# Note rendering — the critical curation-safety property                       #
# --------------------------------------------------------------------------- #
class TestCurationSafety:
    """The most important contract: a hand-written `## The Chatter` block is
    NEVER clobbered. The auto pass fills empty notes; it does not overwrite
    human/agent work."""

    def test_hand_written_block_is_preserved(self):
        """A note with an existing non-sentinel `## The Chatter — X` block for
        edition X must NOT get an auto block for edition X."""
        note = (
            "# Marico\n\n## Company Overview\n...\n\n"
            "## The Chatter — Marico DLF BSE\n\n"
            "**Hand-written bullet:** This was curated by a human.\n\n"
            '> "A quote the agent selected."\n> — Saugata Gupta, MD & CEO\n\n'
            "*Source: The Chatter — Marico DLF BSE*\n"
        )
        quotes = [
            di.Quote(
                entity="Marico",
                quote_text="Parachute Rigids delivered 10% growth.",
                paraphrase="Volume growth highlight.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
            )
        ]
        block = di.render_chatter_block("Marico DLF BSE", quotes)
        new_text, changed = di._replace_or_insert_block(note, "Marico DLF BSE", block)
        assert not changed
        assert "Hand-written bullet" in new_text
        assert di._BEGIN not in new_text

    def test_truncated_paraphrase_closes_emphasis_cleanly(self):
        """The [:140] paraphrase cut must never detach the closing `**` — the
        ellipsis belongs INSIDE the emphasis (`text…**`), else `text **…`
        renders broken emphasis (md-lint MD037; the ` **…` artifact class)."""
        long_paraphrase = "word " * 60  # [:140] cut lands exactly after a space
        q = di.Quote(
            entity="Marico",
            quote_text="quote text",
            paraphrase=long_paraphrase,
            speaker_name="Saugata Gupta",
            speaker_title="MD & CEO",
            as_of_edition="Marico DLF BSE",
        )
        block = di.render_chatter_block("Marico DLF BSE", [q])
        bullets = [ln for ln in block.splitlines() if ln.startswith("- **")]
        assert bullets, "expected a paraphrase bullet in the block"
        for b in bullets:
            assert " **…" not in b
            assert b.rstrip().endswith("…**")

    def test_section_markers_deduped_per_distinct_heading(self):
        """One `- *[Section]*` marker per DISTINCT heading per block — not
        one per quote (render-hygiene S1; the 2026-09-25 flush showed 7
        identical markers in a row). A single heading covering the whole
        block needs no marker at all."""
        shared = dict(heading="SEBI Chairman Address | Reforms")
        quotes = [
            di.Quote(
                entity="X",
                quote_text=f"quote {i}",
                paraphrase=f"point {i}",
                as_of_edition="Ed",
                properties=dict(shared),
            )
            for i in range(3)
        ] + [
            di.Quote(
                entity="X",
                quote_text="other quote",
                paraphrase="other point",
                as_of_edition="Ed",
                properties={"heading": "RBI Address | Macro"},
            )
        ]
        block = di.render_chatter_block("Ed", quotes)
        markers = [ln for ln in block.splitlines() if re.fullmatch(r"- \*\[.*\]\*", ln)]
        assert len(markers) == 2
        assert markers[0] == "- *[SEBI Chairman Address | Reforms]*"
        # Single-heading block keeps its one marker: for sector/catch-all
        # rows the marker is the only provenance (quote_capture_s4 pins).
        solo = di.render_chatter_block("Ed", quotes[:3])
        assert [ln for ln in solo.splitlines() if re.fullmatch(r"- \*\[.*\]\*", ln)] == [
            "- *[SEBI Chairman Address | Reforms]*"
        ]
        # Byte-stable re-render.
        assert di.render_chatter_block("Ed", quotes) == block

    def test_hash_leading_paraphrase_stripped(self):
        """A paraphrase captured from a markdown subheading must not render
        as a live heading inside the bullet (render-hygiene S2; 14 cases
        in the 2026-09-25 flush)."""
        q = di.Quote(
            entity="Marico",
            quote_text="quote text",
            paraphrase="###### Q3 and Q4 FY26 may see a pickup in bank credit",
            as_of_edition="Marico DLF BSE",
        )
        block = di.render_chatter_block("Marico DLF BSE", [q])
        assert not [ln for ln in block.splitlines() if re.match(r"- \*\*#{1,6}\s", ln)]
        assert "- **Q3 and Q4 FY26 may see a pickup in bank credit**" in block
        # All-hashes paraphrase carries no content: no bullet, quote survives.
        q_empty = di.Quote(
            entity="Marico",
            quote_text="quote text",
            paraphrase="###",
            as_of_edition="Marico DLF BSE",
        )
        block_empty = di.render_chatter_block("Marico DLF BSE", [q_empty])
        assert not [ln for ln in block_empty.splitlines() if ln.startswith("- **")]
        assert '"quote text"' in block_empty

    def test_sentinel_wrapped_auto_block_is_refreshed(self):
        """A previously-auto-generated block (sentinel-wrapped) IS replaced on
        re-run — that's the refresh contract."""
        old_block = di.render_chatter_block(
            "Marico DLF BSE",
            [
                di.Quote(
                    entity="Marico",
                    quote_text="OLD quote text here.",
                    as_of_edition="Marico DLF BSE",
                )
            ],
        )
        note = f"# Marico\n\n## Company Overview\n...\n\n{old_block}"
        new_block = di.render_chatter_block(
            "Marico DLF BSE",
            [
                di.Quote(
                    entity="Marico",
                    quote_text="NEW quote text here.",
                    speaker_name="Saugata Gupta",
                    speaker_title="MD & CEO",
                    as_of_edition="Marico DLF BSE",
                )
            ],
        )
        new_text, changed = di._replace_or_insert_block(note, "Marico DLF BSE", new_block)
        assert changed
        assert "NEW quote text" in new_text
        assert "OLD quote text" not in new_text
        # Only one auto block (no stacking).
        assert new_text.count(di._BEGIN) == 1

    def test_all_whitespace_edition_converges(self):
        """Regression (fuzz-found 2026-08-22): an edition string that is
        entirely Unicode whitespace (\\x85 NEL matches \\s) made the
        heading regex capture the EMPTY edition, so the block never
        matched its own render and every --apply inserted a fresh copy —
        unbounded duplication, the non-convergence class of the 2026-08-19
        incident. The edition compare is now strip-normalised like the
        hand-block gate."""
        ed = "\x85"
        block = di.render_chatter_block(
            ed, [di.Quote(entity="Marico", quote_text="q.", as_of_edition=ed)]
        )
        out1, ch1 = di._replace_or_insert_block("# Marico\n", ed, block)
        assert ch1 is True
        out2, ch2 = di._replace_or_insert_block(out1, ed, block)
        assert ch2 is False  # recognised its own block
        assert out2 == out1
        assert out1.count(di._BEGIN) == 1  # no stacking

    def test_different_edition_hand_block_does_not_block_new_auto(self):
        """A hand-written block for edition Y does NOT block an auto block for
        edition X (different editions coexist)."""
        note = (
            "# Marico\n\n## Company Overview\n...\n\n"
            "## The Chatter — Older Edition\n\n**Old curated content.**\n"
        )
        quotes = [
            di.Quote(
                entity="Marico",
                quote_text="New edition quote.",
                as_of_edition="New Edition",
            )
        ]
        block = di.render_chatter_block("New Edition", quotes)
        new_text, changed = di._replace_or_insert_block(note, "New Edition", block)
        assert changed
        assert "Older Edition" in new_text  # hand block preserved
        assert "New Edition" in new_text  # auto block added

    def test_empty_note_gets_auto_block(self):
        """A stub note with no Chatter block gets the auto block appended."""
        note = "# Marico\n\n## Company Overview\nA stub.\n"
        quotes = [
            di.Quote(
                entity="Marico",
                quote_text="A verbatim quote.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
            )
        ]
        block = di.render_chatter_block("Marico DLF BSE", quotes)
        new_text, changed = di._replace_or_insert_block(note, "Marico DLF BSE", block)
        assert changed
        assert "## The Chatter — Marico DLF BSE" in new_text


# --------------------------------------------------------------------------- #
# DB idempotency                                                              #
# --------------------------------------------------------------------------- #
class TestApplyIdempotency:
    def _quotes(self):
        return [
            di.Quote(
                entity="Marico",
                quote_text="Parachute delivered 10% volume growth.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:quotes:Marico_DLF_BSE:45",
            ),
            di.Quote(
                entity="Marico",
                quote_text="Copra prices corrected meaningfully this quarter.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:quotes:Marico_DLF_BSE:45",
            ),
        ]

    def test_dry_run_writes_nothing(self, tmp_path):
        conn = _connect(tmp_path)
        di.apply_quotes(self._quotes(), conn=conn, dry_run=True)
        n = conn.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
        assert n == 0
        conn.close()

    def test_apply_writes_rows(self, tmp_path):
        conn = _connect(tmp_path)
        di.apply_quotes(self._quotes(), conn=conn, dry_run=False)
        n = conn.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
        assert n == 2
        conn.close()

    def test_reapply_replaces_derived_rows(self, tmp_path):
        """DELETE-then-INSERT: a second apply with a different quote set
        replaces the first, doesn't stack."""
        conn = _connect(tmp_path)
        di.apply_quotes(self._quotes(), conn=conn, dry_run=False)
        # Second pass with one different quote.
        second = [
            di.Quote(
                entity="Marico",
                quote_text="A completely new quote this edition.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:quotes:Marico_DLF_BSE:45",
            )
        ]
        di.apply_quotes(second, conn=conn, dry_run=False)
        rows = conn.execute(
            "SELECT quote_text FROM quotes WHERE source_ref LIKE 'derive:quotes:%'"
        ).fetchall()
        texts = {r["quote_text"] for r in rows}
        assert "A completely new quote this edition." in texts
        # The old derived rows are gone (replaced, not stacked).
        assert "Parachute delivered 10% volume growth." not in texts
        conn.close()

    def test_manual_rows_preserved(self, tmp_path):
        """Hand-seeded rows with a non-derive source_ref survive the LIKE
        sweep (the manual:/migration: preservation contract)."""
        conn = _connect(tmp_path)
        conn.execute(
            "INSERT INTO quotes (entity, quote_text, source_ref) "
            "VALUES ('Marico', 'A hand-seeded quote.', 'manual:curated')"
        )
        conn.commit()
        di.apply_quotes(self._quotes(), conn=conn, dry_run=False)
        texts = {r["quote_text"] for r in conn.execute("SELECT quote_text FROM quotes").fetchall()}
        assert "A hand-seeded quote." in texts  # preserved
        conn.close()


# --------------------------------------------------------------------------- #
# CLI: --no-notes (maint-full DB-only contract)                               #
# --------------------------------------------------------------------------- #
class TestCliNoNotes:
    @staticmethod
    def _run(tmp_path, monkeypatch, extra_args):
        """Set up a tmp newsletter + entity DB, spy on the renderers, run _cli.

        Returns (rc, called) where ``called`` records whether each renderer
        was invoked. Each call gets its own fresh connection (``_cli`` closes
        the connection it opens in its ``finally``).
        """
        nl = tmp_path / "nl.md"
        nl.write_text(_SAMPLE_NEWSLETTER)
        db_path = tmp_path / "test_insights.db"
        init = sqlite3.connect(db_path)
        init.row_factory = sqlite3.Row
        init.executescript(_schema_sql())
        init.execute("INSERT INTO entities(name, entity_type) VALUES ('Marico','company')")
        init.commit()
        init.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)

        called = {"notes": False, "metrics": False}

        def _spy_notes(*a, **k):
            called["notes"] = True
            return (0, 0, 0)

        def _spy_metrics(*a, **k):
            called["metrics"] = True
            return (0, 0)

        monkeypatch.setattr(di, "render_notes", _spy_notes)
        monkeypatch.setattr(di, "render_metrics_notes", _spy_metrics)
        rc = di._cli([*extra_args, str(nl)])
        return rc, called

    def test_no_notes_skips_renderers(self, tmp_path, monkeypatch):
        """--no-notes must skip render_notes/render_metrics_notes so a
        housekeeping run never mutates notes (the maint-full contract added
        after the profile-stripping incident)."""
        rc, called = self._run(tmp_path, monkeypatch, ["--apply", "--no-notes"])
        assert rc == 0
        assert called == {"notes": False, "metrics": False}

    def test_renderers_invoked_without_flag(self, tmp_path, monkeypatch):
        """Without --no-notes both renderers run (the standalone path)."""
        rc, called = self._run(tmp_path, monkeypatch, ["--apply"])
        assert rc == 0
        assert called["notes"] is True and called["metrics"] is True


# --------------------------------------------------------------------------- #
# --stale-only (okf_activation I): evidence-gated incremental rendering      #
# --------------------------------------------------------------------------- #
def _note_with_fm(gen_by=None, gen_at=None, sources=None, body="# Marico\n"):
    fm = ["---", "type: company", "title: Marico"]
    if gen_by:
        fm += ["generated:", f"  by: {gen_by}", f"  at: '{gen_at}'"]
    if sources is not None:
        fm.append("sources:")
        for sid, lm in sources:
            fm += [f"- id: {sid}", f"  last_modified: '{lm}'"]
    fm.append("---")
    return "\n".join(fm) + "\n" + body


class TestStaleOnlyGate:
    """_stale_only_skip: True=skip, False=render, None=no evidence."""

    def test_fresh_render_and_older_sources_skips(self):
        t = _note_with_fm("derive_insights.py/v1", "2026-08-16T00:00:00Z", [("Ed1", "2026-08-15")])
        assert di._stale_only_skip(t) is True

    def test_equal_dates_skip(self):
        t = _note_with_fm("derive_insights.py/v1", "2026-08-15T00:00:00Z", [("Ed1", "2026-08-15")])
        assert di._stale_only_skip(t) is True

    def test_newer_source_renders(self):
        t = _note_with_fm("derive_insights.py/v1", "2026-08-10T00:00:00Z", [("Ed1", "2026-08-15")])
        assert di._stale_only_skip(t) is False

    def test_backfill_stamp_is_not_a_render_stamp(self):
        t = _note_with_fm("process:okf_backfill", "2026-08-19T00:00:00Z", [("Ed1", "2026-08-15")])
        assert di._stale_only_skip(t) is None

    def test_no_sources_is_no_evidence(self):
        t = _note_with_fm("derive_insights.py/v1", "2026-08-16T00:00:00Z", sources=[])
        assert di._stale_only_skip(t) is None

    def test_no_frontmatter_is_no_evidence(self):
        assert di._stale_only_skip("# Marico\n") is None


class TestCliStaleOnly:
    @staticmethod
    def _run(tmp_path, monkeypatch, extra_args):
        """tmp newsletter + two company notes (gated + renderable) + entity
        rows with file_paths; PROJECT_ROOT redirected so renders land in
        tmp. Returns (rc, stderr, gated_note, render_note)."""
        nl = tmp_path / "nl.md"
        nl.write_text(_SAMPLE_NEWSLETTER)
        gated = tmp_path / "findata" / "Companies" / "FMCG" / "Marico.md"
        gated.parent.mkdir(parents=True, exist_ok=True)
        gated.write_text(
            _note_with_fm("derive_insights.py/v1", "2026-08-16T00:00:00Z", [("Ed1", "2026-08-15")])
        )
        db_path = tmp_path / "test_insights.db"
        init = sqlite3.connect(db_path)
        init.row_factory = sqlite3.Row
        init.executescript(_schema_sql())
        init.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/FMCG/Marico.md')"
        )
        init.commit()
        init.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        import io
        import contextlib

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = di._cli([*extra_args, str(nl)])
        return rc, err.getvalue(), gated

    def test_stale_only_heals_then_holds_fixed_point(self, tmp_path, monkeypatch):
        """#139: a fresh-stamped note missing its chatter block is DRIFT, not
        fresh — the first --stale-only apply heals it (block + generated
        bump); the second is byte-identical (byte-guard no-op) and gated."""
        rc, err, after = self._run(tmp_path, monkeypatch, ["--apply", "--stale-only"])
        assert rc == 0
        healed = after.read_text()
        assert "BEGIN auto chatter block" in healed  # the heal wrote it
        assert healed != _note_with_fm(  # generated.at advanced
            "derive_insights.py/v1", "2026-08-16T00:00:00Z", [("Ed1", "2026-08-15")]
        )
        (tmp_path / "test_insights.db").unlink()  # helper recreates it
        # Phase 2 bypasses _run (it re-creates the fixture note); rebuild only
        # the DB and re-invoke so the healed note is what runs.
        db_path = tmp_path / "test_insights.db"
        db_path.unlink(missing_ok=True)
        init = sqlite3.connect(db_path)
        init.row_factory = sqlite3.Row
        init.executescript(_schema_sql())
        init.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/FMCG/Marico.md')"
        )
        init.commit()
        init.close()
        import contextlib
        import io as _io

        err2 = _io.StringIO()
        with contextlib.redirect_stderr(err2):
            rc2 = di._cli(["--apply", "--stale-only", str(tmp_path / "nl.md")])
        assert rc2 == 0
        # thin_tail S1a (KF gate bypass) + S2 (edition-contract guard): run 1
        # now retains ALL scan rows — the old note-target guard made run 1
        # retain fewer than run 2 (the apply_gate doc's "not idempotent on
        # its first pass" caveat is dead). Run 2 is the byte-identical fixed
        # point again: chatter gated, KF plan no-change.
        assert after.read_text() == healed  # byte-identical
        assert "0 notes wrote" in err2.getvalue()
        assert "0 key-figures notes wrote" in err2.getvalue()
        assert "gated by --stale-only" in err2.getvalue()

    def test_stale_only_renders_note_with_newer_evidence(self, tmp_path, monkeypatch):
        note = tmp_path / "findata" / "Companies" / "FMCG" / "Marico.md"
        note.parent.mkdir(parents=True)
        # older render than the source edition -> must re-render
        note.write_text(
            _note_with_fm("derive_insights.py/v1", "2026-08-10T00:00:00Z", [("Ed1", "2026-08-15")])
        )
        nl = tmp_path / "nl.md"
        nl.write_text(_SAMPLE_NEWSLETTER)
        db_path = tmp_path / "test_insights.db"
        init = sqlite3.connect(db_path)
        init.row_factory = sqlite3.Row
        init.executescript(_schema_sql())
        init.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/FMCG/Marico.md')"
        )
        init.commit()
        init.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        import io
        import contextlib

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = di._cli(["--apply", "--stale-only", str(nl)])
        assert rc == 0
        text = note.read_text()
        assert di._BEGIN in text  # block rendered
        assert "2026-08-10" not in text  # generated.at re-stamped
        gated = di._stale_only_skip(text)
        assert gated is True  # fixed point: re-run would skip

    def test_default_run_ignores_the_gate(self, tmp_path, monkeypatch):
        """Without --stale-only a fresh note still re-renders (opt-in, Q2)."""
        note = tmp_path / "findata" / "Companies" / "FMCG" / "Marico.md"
        note.parent.mkdir(parents=True)
        note.write_text(
            _note_with_fm("derive_insights.py/v1", "2026-08-16T00:00:00Z", [("Ed1", "2026-08-15")])
        )
        nl = tmp_path / "nl.md"
        nl.write_text(_SAMPLE_NEWSLETTER)
        db_path = tmp_path / "test_insights.db"
        init = sqlite3.connect(db_path)
        init.executescript(_schema_sql())
        init.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/FMCG/Marico.md')"
        )
        init.commit()
        init.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        import io
        import contextlib

        with contextlib.redirect_stderr(io.StringIO()):
            rc = di._cli(["--apply", str(nl)])
        assert rc == 0
        assert di._BEGIN in note.read_text()


# --------------------------------------------------------------------------- #
# sources[] splice + gate amendment (okf_sources_maintenance §3.2):           #
# rendered notes absorb newly scanned editions at render time; the gate       #
# re-opens for a scanned edition missing from sources[].                      #
# --------------------------------------------------------------------------- #
from helpers.core import edition_index as ei  # noqa: E402


def _splice_vault(tmp_path, monkeypatch, *, stems=("My_Edition",)):
    """tmp findata vault (source tree The_Chatter/<stem>.md) with
    PROJECT_ROOT redirected and git_add_date pinned; returns (vault, index)."""
    vault = tmp_path / "findata"
    chatter = vault / "The_Chatter"
    chatter.mkdir(parents=True, exist_ok=True)
    for stem in stems:
        (chatter / f"{stem}.md").write_text(f"# {stem.replace('_', ' ')}\n")
    (vault / "Companies").mkdir(exist_ok=True)
    monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ei, "git_add_date", lambda p: "2026-08-18")
    monkeypatch.setattr(ei, "_GIT_DATE_MEMO", {})
    return vault, ei.source_note_index(vault)


def _fm_sources(text):
    return {s["id"]: s for s in yaml_safe_load(text.split("---")[1]).get("sources", [])}


class TestStaleOnlyTwoPass:
    """S5 regression (measured 2026-10-03): in ONE --stale-only invocation the
    chatter pass bumps generated.at on the notes it writes, so the key-figures
    pass that follows re-reads a note whose stamp it just moved and gates it —
    a dry-run promising "9 key-figures notes would write" applied as 0.

    The gate must therefore be evaluated against the PRE-WRITE frontmatter,
    snapshotted once per run, so both passes decide on the same evidence."""

    def test_key_figures_not_starved_by_the_chatter_pass(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        note = vault / "Companies" / "Marico.md"
        # Fresh stamp, only the OLD edition in sources: both passes must render
        # (the new edition is absent from sources -> forced render).
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
                body="# Marico\n",
            )
        )
        quotes = {("Marico", "My Edition"): [di.Quote(entity="Marico", quote_text="A quote.")]}
        metrics = [
            di.Metric(
                entity="Marico",
                metric_label="revenue",
                value_raw="₹1,000 cr",
                as_of_edition="My Edition",
            )
        ]
        conn = TestSpliceConvergence()._marico_db(tmp_path)
        try:
            di._reset_gate_snapshot()
            cw, _sk, cg = di.render_notes(
                quotes, dry_run=False, conn=conn, stale_only=True, index=index
            )
            # chatter pass wrote and bumped generated.at + spliced sources
            after_chatter = note.read_text()
            kw, kg = di.render_metrics_notes(
                {"Marico": metrics},
                dry_run=False,
                conn=conn,
                stale_only=True,
                index=index,
            )
        finally:
            conn.close()
        assert (cw, cg) == (1, 0), "chatter pass should render the drifted note"
        assert di._BEGIN in after_chatter
        assert (kw, kg) == (1, 0), (
            "key-figures pass must NOT be gated by the chatter pass's own "
            "generated.at bump (S5) — this is the live 2026-10-03 bug"
        )
        final = note.read_text()
        assert di._KF_BEGIN in final or "Key Figures" in final
        assert set(_fm_sources(final)) == {"Old_Edition", "My_Edition"}

    def test_second_run_reaches_the_fixed_point(self, tmp_path, monkeypatch):
        """The snapshot is per-RUN: a later run re-evaluates the gate normally."""
        vault, index = _splice_vault(tmp_path, monkeypatch)
        note = vault / "Companies" / "Marico.md"
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
                body="# Marico\n",
            )
        )
        quotes = {("Marico", "My Edition"): [di.Quote(entity="Marico", quote_text="A quote.")]}
        metrics = [
            di.Metric(
                entity="Marico",
                metric_label="revenue",
                value_raw="₹1,000 cr",
                as_of_edition="My Edition",
            )
        ]
        conn = TestSpliceConvergence()._marico_db(tmp_path)
        try:
            for run in (1, 2):
                di._reset_gate_snapshot()  # one snapshot per run
                di.render_notes(quotes, dry_run=False, conn=conn, stale_only=True, index=index)
                w, g = di.render_metrics_notes(
                    {"Marico": metrics},
                    dry_run=False,
                    conn=conn,
                    stale_only=True,
                    index=index,
                )
                if run == 2:
                    assert (w, g) == (0, 1), "run 2 must gate: evidence did not move"
        finally:
            conn.close()


class TestSpliceSources:
    def test_body_edition_spliced_with_round_trip(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        body = "# Marico\n\n" + di.render_chatter_block(
            "My Edition", [di.Quote(entity="Marico", quote_text="A quote.")]
        )
        text = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("Old_Edition", "2026-08-15")],
            body=body,
        )
        new_text, changed = di._splice_sources(text, index, vault)
        assert changed is True
        srcs = _fm_sources(new_text)
        assert set(srcs) == {"Old_Edition", "My_Edition"}
        assert srcs["My_Edition"]["last_modified"] == "2026-08-18"
        assert srcs["My_Edition"]["resource"] == ("/findata/The_Chatter/My_Edition.md")
        # Frontmatter survives the YAML round-trip; body is byte-identical.
        assert new_text.endswith(body)
        fm = yaml_safe_load(new_text.split("---")[1])
        assert fm["title"] == "Marico"
        assert fm["generated"]["by"] == "derive_insights.py/v1"

    def test_existing_edition_converges_to_canonical(self, tmp_path, monkeypatch):
        # A live-edition entry converges to the canonical builder output
        # (legacy partial entries gain resource/title; titles refresh when
        # the edition note changes). Deleted/uncited editions stay verbatim.
        vault, index = _splice_vault(tmp_path, monkeypatch)
        text = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("My_Edition", "2026-08-15")],
            body="# Marico\n\n## The Chatter — My Edition\n",
        )
        new_text, changed = di._splice_sources(text, index, vault)
        assert changed is True
        assert _fm_sources(new_text)["My_Edition"] == {
            "id": "My_Edition",
            "resource": "/findata/The_Chatter/My_Edition.md",
            "title": "My Edition",
            "last_modified": "2026-08-18",
        }

    def test_converged_edition_is_noop(self, tmp_path, monkeypatch):
        # Idempotence: once the entry matches canonical output, a second
        # splice rewrites nothing (the maint-full converger relies on this).
        vault, index = _splice_vault(tmp_path, monkeypatch)
        text = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("My_Edition", "2026-08-15")],
            body="# Marico\n\n## The Chatter — My Edition\n",
        )
        once, _ = di._splice_sources(text, index, vault)
        twice, changed = di._splice_sources(once, index, vault)
        assert changed is False
        assert twice == once

    def test_no_frontmatter_is_noop(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        new_text, changed = di._splice_sources("# Marico\n", index, vault)
        assert changed is False and new_text == "# Marico\n"

    def test_extra_stems_cover_the_metrics_case(self, tmp_path, monkeypatch):
        """Key-figures blocks never name their editions in the body — the
        scanned stems reach the splice directly (else metrics-only notes
        could never satisfy the gate)."""
        vault, index = _splice_vault(tmp_path, monkeypatch)
        text = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("Old_Edition", "2026-08-15")],
            body="# Marico\n\n## Key Figures (auto)\n",
        )
        new_text, changed = di._splice_sources(
            text, index, vault, extra_stems=frozenset({"My_Edition"})
        )
        assert changed is True
        assert set(_fm_sources(new_text)) == {"Old_Edition", "My_Edition"}

    def test_nothing_to_add_is_noop(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        text = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            sources=[],
            body="# Marico\n",
        )
        new_text, changed = di._splice_sources(text, index, vault)
        assert changed is False and new_text == text


class TestGateAmendment:
    def test_missing_scanned_stem_forces_render(self):
        t = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("Old_Edition", "2026-08-15")],
        )
        assert di._stale_only_skip(t, frozenset({"My_Edition"})) is False

    def test_present_scanned_stem_falls_through_to_dates(self):
        t = _note_with_fm(
            "derive_insights.py/v1",
            "2026-08-16T00:00:00Z",
            [("My_Edition", "2026-08-15")],
        )
        assert di._stale_only_skip(t, frozenset({"My_Edition"})) is True

    def test_scanned_stems_ignores_unresolvable(self, tmp_path, monkeypatch):
        _, index = _splice_vault(tmp_path, monkeypatch)
        memo: dict = {}
        stems = di._scanned_stems(["My Edition", "Totally Unknown Edition", None, ""], index, memo)
        assert stems == frozenset({"My_Edition"})

    def test_scanned_stems_memoizes(self, tmp_path, monkeypatch):
        _, index = _splice_vault(tmp_path, monkeypatch)
        calls = []

        def _spy(cand, idx):
            calls.append(cand)
            return next(v for k, v in idx.items() if k == ei.norm_key("My Edition"))

        monkeypatch.setattr(di, "resolve_edition_string", _spy)
        memo: dict = {}
        di._scanned_stems(["My Edition"], index, memo)
        di._scanned_stems(["My Edition"], index, memo)
        assert calls == ["My Edition"]


class TestSpliceConvergence:
    """End-to-end: the original §1 hole — a note whose sources[] predates a
    newly scanned edition must render, splice, and reach a fixed point."""

    @staticmethod
    def _marico_db(tmp_path):
        conn = _connect(tmp_path)
        conn.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/Marico.md')"
        )
        conn.commit()
        return conn

    _NL = """\
# My Edition

## Marico Ltd. | Large Cap | FMCG

Marico is a consumer goods company.

## [Concall]

"Parachute delivered its strongest volume growth in years."

— Saugata Gupta, MD & CEO
"""

    def test_new_edition_renders_splices_and_converges(self, tmp_path, monkeypatch):
        import contextlib
        import io

        vault, _ = _splice_vault(tmp_path, monkeypatch, stems=("Old_Edition", "My_Edition"))
        note = vault / "Companies" / "Marico.md"
        # Fresh by the DATE leg alone (the pre-§3.2 gate would skip this) —
        # but the scanned edition My_Edition is absent from sources[].
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
            )
        )
        nl = tmp_path / "nl.md"
        nl.write_text(self._NL)
        db_path = tmp_path / "test_insights.db"
        conn = self._marico_db(tmp_path)
        conn.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)
        for _ in range(2):  # run 1 renders+splices; run 2 proves the fixpoint
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                assert di._cli(["--apply", "--stale-only", str(nl)]) == 0
        fixed = note.read_text()
        assert "## The Chatter — My Edition" in fixed
        assert set(_fm_sources(fixed)) == {"Old_Edition", "My_Edition"}
        assert "2026-08-16" not in fixed  # generated.at re-stamped
        # A third run gates out and leaves the note byte-identical.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert di._cli(["--apply", "--stale-only", str(nl)]) == 0
        assert "gated by --stale-only" in err.getvalue()
        assert note.read_text() == fixed

    def test_hand_written_block_still_gets_the_sources_repair_write(self, tmp_path, monkeypatch):
        """Hand-written edition block preserved (skipped) + scanned edition
        missing from sources[]: the splice alone drives the write (the
        convergence requirement — without it the note would force a render
        every run while the block stays hand-curated)."""
        vault, index = _splice_vault(tmp_path, monkeypatch)
        quotes = [di.Quote(entity="Marico", quote_text="A quote.", as_of_edition="My Edition")]
        hand = "## The Chatter — My Edition\n\nA hand-curated synthesis.\n"
        note = vault / "Companies" / "Marico.md"
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
                body="# Marico\n\n" + hand,
            )
        )
        conn = self._marico_db(tmp_path)
        try:
            written, skipped, gated = di.render_notes(
                {("Marico", "My Edition"): quotes},
                dry_run=False,
                conn=conn,
                stale_only=True,
                index=index,
            )
        finally:
            conn.close()
        assert (written, skipped, gated) == (1, 1, 0)
        text = note.read_text()
        assert set(_fm_sources(text)) == {"Old_Edition", "My_Edition"}
        assert hand in text  # hand-written block untouched
        assert di._BEGIN not in text  # no auto block smuggled in

    def test_metrics_only_note_converges(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        ms = [
            di.Metric(
                entity="Marico",
                metric_label="revenue",
                value_raw="₹1,000 cr",
                as_of_edition="My Edition",
            )
        ]
        # KF block pre-rendered byte-identical: only the sources can move.
        kf = di.render_key_figures_block(ms)
        note = vault / "Companies" / "Marico.md"
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
                body="# Marico\n\n" + kf,
            )
        )
        conn = self._marico_db(tmp_path)
        try:
            w1, g1 = di.render_metrics_notes(
                {"Marico": ms}, dry_run=False, conn=conn, stale_only=True, index=index
            )
            fixed = note.read_text()
            # Two runs, so drop the S5 gate snapshot (one per CLI invocation;
            # _cli does this itself) — otherwise run 2 would gate on run 1's
            # pre-write state and render again instead of reaching fixed point.
            di._reset_gate_snapshot()
            w2, g2 = di.render_metrics_notes(
                {"Marico": ms}, dry_run=False, conn=conn, stale_only=True, index=index
            )
        finally:
            conn.close()
        assert (w1, g1) == (1, 0)  # repair write (sources only)
        assert (w2, g2) == (0, 1)  # fixed point: gated
        assert set(_fm_sources(fixed)) == {"Old_Edition", "My_Edition"}
        assert note.read_text() == fixed


# --------------------------------------------------------------------------- #
# Rendered block shape                                                        #
# --------------------------------------------------------------------------- #
class TestRenderBlock:
    def test_block_has_sentinel_markers(self):
        quotes = [
            di.Quote(
                entity="X",
                quote_text="A quote.",
                speaker_name="N",
                speaker_title="T",
                as_of_edition="Ed",
            )
        ]
        block = di.render_chatter_block("Ed", quotes)
        assert di._BEGIN in block
        assert di._END in block
        assert "## The Chatter — Ed" in block

    def test_anonymous_quote_has_no_attribution_line(self):
        quotes = [
            di.Quote(
                entity="X",
                quote_text="An anonymous quote here.",
                speaker_name=None,
                speaker_title=None,
                as_of_edition="Ed",
            )
        ]
        block = di.render_chatter_block("Ed", quotes)
        # The quote block must not carry a "> — Name, Title" attribution line.
        # (The heading "## The Chatter — Ed" legitimately contains an em-dash;
        # we check the blockquote section specifically.)
        quote_section = block.split("> ")[1:]  # lines after the first blockquote
        attribution_lines = [ln for ln in quote_section if ln.startswith("— ")]
        assert attribution_lines == []


# --------------------------------------------------------------------------- #
# Key Figures (auto) block rendering                                          #
# --------------------------------------------------------------------------- #
class TestKeyFiguresBlock:
    def test_block_has_kf_sentinels_and_heading(self):
        metrics = [
            di.Metric(
                entity="X",
                value_raw="₹2,75,972 crore",
                metric_label="revenue",
                unit="crore",
                period="Q1 FY27",
            )
        ]
        block = di.render_key_figures_block(metrics)
        assert di._KF_BEGIN in block
        assert di._KF_END in block
        assert "## Key Figures (auto)" in block
        assert "₹2,75,972 crore" in block
        assert "revenue" in block

    def test_groups_by_label_and_shows_period(self):
        metrics = [
            di.Metric(
                entity="X",
                value_raw="₹2,75,972 crore",
                metric_label="revenue",
                unit="crore",
                period="Q1 FY27",
            ),
            di.Metric(
                entity="X",
                value_raw="10%",
                metric_label="growth",
                unit="percent",
                period="Q1 FY27",
            ),
            di.Metric(
                entity="X",
                value_raw="140 bps",
                metric_label="ebitda_margin",
                unit="bps",
                period=None,
            ),
        ]
        block = di.render_key_figures_block(metrics)
        # Period appears in parens for dated metrics.
        assert "(Q1 FY27)" in block
        # Undated metric has no period suffix.
        assert "140 bps\n" in block or "140 bps" in block

    def test_dedups_identical_values_within_label(self):
        metrics = [
            di.Metric(entity="X", value_raw="₹2,75,972 crore", metric_label="revenue"),
            di.Metric(entity="X", value_raw="₹2,75,972 crore", metric_label="revenue"),  # dup
            di.Metric(entity="X", value_raw="₹2,32,855 crore", metric_label="revenue"),
        ]
        block = di.render_key_figures_block(metrics)
        # The dup appears once; the two distinct values appear.
        assert block.count("₹2,75,972 crore") == 1
        assert "₹2,32,855 crore" in block

    def test_replace_or_insert_kf_is_idempotent(self):
        """Re-running replaces the existing KF block, doesn't stack."""
        note = "# X\n\n## Company Overview\nA stub.\n"
        m1 = [di.Metric(entity="X", value_raw="10%", metric_label="growth")]
        block1 = di.render_key_figures_block(m1)
        note2, _ = di._replace_or_insert_kf(note, block1)
        m2 = [di.Metric(entity="X", value_raw="20%", metric_label="growth")]
        block2 = di.render_key_figures_block(m2)
        note3, changed = di._replace_or_insert_kf(note2, block2)
        assert changed
        assert "20%" in note3
        assert "10%" not in note3
        assert note3.count(di._KF_BEGIN) == 1  # no stacking

    def test_replace_or_insert_kf_rescues_nested_profile_block(self):
        """A foreign auto-block nested inside the KF region (the historical
        enrich/derive insertion collision) must be preserved and moved out,
        not destroyed on refresh. Reproduces the Wockhardt-class stripping bug.
        """
        profile = (
            "<!-- BEGIN auto company profile (enrich_from_yfinance.py) -->\n"
            "\n## Company Profile (yfinance)\n\n- **Industry**: Pharma\n"
            "\n<!-- END auto company profile -->"
        )
        kf_old = di.render_key_figures_block(
            [di.Metric(entity="X", value_raw="10%", metric_label="growth")]
        )
        # Simulate the collision: profile lodged between _KF_BEGIN and heading.
        nested = kf_old.replace(
            f"{di._KF_BEGIN}\n\n{di._KF_HEADING}",
            f"{di._KF_BEGIN}\n\n{profile}\n\n{di._KF_HEADING}",
            1,
        )
        note = f"# X\n\n## Company Overview\nA stub.\n\n{nested}"
        kf_new = di.render_key_figures_block(
            [di.Metric(entity="X", value_raw="20%", metric_label="growth")]
        )
        out, changed = di._replace_or_insert_kf(note, kf_new)
        assert changed
        assert "## Company Profile (yfinance)" in out  # profile preserved
        assert "Pharma" in out
        assert "20%" in out and "10%" not in out  # figure refreshed
        # Profile now sits BEFORE the KF region (rescued out); KF count stable.
        assert out.index("## Company Profile (yfinance)") < out.index(di._KF_BEGIN)
        assert out.count(di._KF_BEGIN) == 1


class TestNestedBlockRescue:
    """2026-08-19 incident: the CHATTER renderer replaced its whole sentinel
    region while the key-figures block (with a nested yfinance profile) sat
    INSIDE it — 58 notes lost their profiles (the metrics pass re-inserted an
    identical KF block, hiding the KF loss from diffs). Both renderers now
    rescue nested foreign auto-blocks via _extract_nested_blocks; unbalanced
    sentinels skip the replacement rather than risk destroying content."""

    @staticmethod
    def _juniper_shape_note():
        """The observed live layout: chatter region encloses the KF region,
        which encloses the profile (Juniper_Hotels pre-image shape)."""
        profile = (
            "<!-- BEGIN auto company profile (enrich_from_yfinance.py) -->\n"
            "\n## Company Profile (yfinance)\n\n- **Industry**: Lodging\n"
            "\n_Source: yfinance | Refreshed: 2026-08-10_\n"
            "<!-- END auto company profile -->"
        )
        kf = f"{di._KF_BEGIN}\n\n{profile}\n\n{di._KF_HEADING}\n\n- **growth**: 9%\n\n{di._KF_END}"
        chatter = (
            f"{di._BEGIN}\n\n{kf}\n\n## The Chatter — Old Edition\n\n"
            f"Old auto content.\n\n"
            f"*Source: The Chatter — Old Edition*\n\n{di._END}"
        )
        return (f"# X Ltd\n\n## Company Overview\nA stub.\n\n{chatter}\n", profile, kf)

    def test_chatter_refresh_rescues_nested_kf_and_profile(self):
        note, profile, _ = self._juniper_shape_note()
        new_block = di.render_chatter_block(
            "Old Edition",
            [di.Quote(entity="X", quote_text="New quote.", as_of_edition="Old Edition")],
        )
        out, changed = di._replace_or_insert_block(note, "Old Edition", new_block)
        assert changed
        assert "Company Profile (yfinance)" in out  # profile preserved
        assert "## Key Figures (auto)" in out  # KF block preserved
        assert "New quote." in out  # chatter refreshed
        assert out.count(di._KF_BEGIN) == 1
        # Both rescued BEFORE the new chatter region, not nested in it.
        assert out.index("## Company Profile (yfinance)") < out.index(di._BEGIN)
        assert out.index(di._KF_BEGIN) < out.index(di._BEGIN)

    def test_chatter_edition_swap_also_rescues(self):
        """The different-edition replacement path (matches[0] swap) must
        rescue too — it rewrites the same region."""
        note, _, _ = self._juniper_shape_note()
        new_block = di.render_chatter_block(
            "Brand New Edition",
            [di.Quote(entity="X", quote_text="Q.", as_of_edition="Brand New Edition")],
        )
        out, changed = di._replace_or_insert_block(note, "Brand New Edition", new_block)
        assert changed
        assert "Company Profile (yfinance)" in out
        assert "## Key Figures (auto)" in out
        assert "Brand New Edition" in out

    def test_unbalanced_nested_sentinels_skip_replacement(self):
        note, _, _ = self._juniper_shape_note()
        # Corrupt the KF region: drop its END marker inside the chatter region.
        broken = note.replace(di._KF_END + "\n\n", "", 1)
        new_block = di.render_chatter_block(
            "Old Edition",
            [di.Quote(entity="X", quote_text="New quote.", as_of_edition="Old Edition")],
        )
        out, changed = di._replace_or_insert_block(broken, "Old Edition", new_block)
        assert changed is False
        assert out == broken  # untouched — never risk destroying content

    def test_extract_nested_blocks_returns_maximal_spans(self):
        """Double nesting yields ONE maximal span (KF with the profile inside),
        never the profile again as a separate block (no duplication)."""
        note, _, _ = self._juniper_shape_note()
        m = re.search(re.escape(di._BEGIN) + r".*?" + re.escape(di._END), note, re.DOTALL)
        assert m is not None  # _juniper_shape_note always nests a chatter block
        region = m.group(0)
        blocks = di._extract_nested_blocks(region)
        assert blocks is not None
        assert len(blocks) == 1
        assert blocks[0].startswith(di._KF_BEGIN)
        assert "Company Profile (yfinance)" in blocks[0]

    def test_extract_nested_blocks_unbalanced_is_none(self):
        # END before any BEGIN, and an unclosed BEGIN, are both unbalanced.
        assert di._extract_nested_blocks("x<!-- END auto other -->y") is None
        assert di._extract_nested_blocks("x<!-- BEGIN auto key figures -->y") is None
        assert di._extract_nested_blocks("no markers") == []


class TestMultiEditionBlocks:
    """2026-08-19 incident #2: the old matches[0] swap made the
    last-rendered edition EVICT a sibling edition's auto block whenever a
    note had quotes from 2+ editions — the edition's chatter was silently
    dropped, the sources splice never saw it, and --stale-only re-forced
    the render on every run (31 notes stuck). A note accumulates one
    block per scanned edition; only an edition's OWN block is replaced."""

    def test_sibling_edition_block_never_evicted(self):
        a = di.render_chatter_block(
            "Edition A",
            [di.Quote(entity="X", quote_text="A quote.", as_of_edition="Edition A")],
        )
        note = f"# X\n\n## Company Overview\nStub.\n\n{a}"
        b = di.render_chatter_block(
            "Edition B",
            [di.Quote(entity="X", quote_text="B quote.", as_of_edition="Edition B")],
        )
        out, changed = di._replace_or_insert_block(note, "Edition B", b)
        assert changed
        assert "A quote." in out and "B quote." in out  # BOTH editions kept
        assert out.count(di._BEGIN) == 2

    def test_multi_edition_render_is_idempotent(self):
        a = di.render_chatter_block(
            "Edition A",
            [di.Quote(entity="X", quote_text="A quote.", as_of_edition="Edition A")],
        )
        b = di.render_chatter_block(
            "Edition B",
            [di.Quote(entity="X", quote_text="B quote.", as_of_edition="Edition B")],
        )
        note = f"# X\n\n## Company Overview\nStub.\n\n{a}"
        _, _ = di._replace_or_insert_block(note, "Edition B", b)
        first = di._replace_or_insert_block(note, "Edition B", b)[0]
        # Re-render both editions: each replaces only its own block.
        again = di._replace_or_insert_block(first, "Edition A", a)[0]
        again = di._replace_or_insert_block(again, "Edition B", b)[0]
        assert again.count(di._BEGIN) == 2
        assert again == di._replace_or_insert_block(again, "Edition A", a)[0]

    def test_multi_edition_note_converges_under_stale_only(self, tmp_path, monkeypatch):
        """End-to-end pin: two editions with quotes -> both blocks render,
        sources[] gains BOTH stems, and the second --stale-only run gates
        the note out byte-identically (the 31-note fixed point)."""
        import contextlib
        import io

        vault, _ = _splice_vault(tmp_path, monkeypatch, stems=("Edition_A", "Edition_B"))
        nl1 = tmp_path / "nl1.md"
        nl1.write_text(
            "# Edition A\n\n## Marico Ltd. | Large Cap | FMCG\n\n"
            "Marico is a consumer goods company.\n\n## [Concall]\n\n"
            '"The first edition delivered strong volume growth."\n\n'
            "— Saugata Gupta, MD & CEO\n"
        )
        nl2 = tmp_path / "nl2.md"
        nl2.write_text(
            "# Edition B\n\n## Marico Ltd. | Large Cap | FMCG\n\n"
            "Marico is a consumer goods company.\n\n## [Concall]\n\n"
            '"The second edition carried an even stronger quarter."\n\n'
            "— Saugata Gupta, MD & CEO\n"
        )
        note = vault / "Companies" / "Marico.md"
        note.write_text(
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("Old_Edition", "2026-08-15")],
            )
        )
        db_path = tmp_path / "test_insights.db"
        init = sqlite3.connect(db_path)
        init.row_factory = sqlite3.Row
        init.executescript(_schema_sql())
        init.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/Marico.md')"
        )
        init.commit()
        init.close()

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        with contextlib.redirect_stderr(io.StringIO()):
            for nl in (nl1, nl2):
                assert di._cli(["--apply", "--stale-only", str(nl)]) == 0
        fixed = note.read_text()
        assert "first edition delivered strong volume growth" in fixed
        assert "second edition carried an even stronger quarter" in fixed
        assert set(_fm_sources(fixed)) == {"Old_Edition", "Edition_A", "Edition_B"}
        with contextlib.redirect_stderr(io.StringIO()):
            for nl in (nl1, nl2):
                assert di._cli(["--apply", "--stale-only", str(nl)]) == 0
        assert note.read_text() == fixed  # converged: byte-identical


class TestInsertionPlacement:
    """2026-08-19 incident #3: insertion points keyed on the first
    `## The Chatter` heading matched headings INSIDE existing auto
    regions, so new blocks were inserted between a region's BEGIN and its
    heading — stacking degenerate BEGIN markers and chaining orphaned
    bodies (66 notes). Both insertion points now bump OUT of any auto
    region; renderers refuse to write a render that breaks marker
    balance."""

    @staticmethod
    def _note_with_auto_and_curated():
        block = di.render_chatter_block(
            "Existing Edition",
            [
                di.Quote(
                    entity="X",
                    quote_text="An existing edition quote line.",
                    as_of_edition="Existing Edition",
                )
            ],
        )
        return (
            f"# X\n\n## Company Overview\nStub.\n\n{block}\n\n"
            "## The Chatter — A Curated Synthesis\n\nHand-written.\n"
        )

    def test_chatter_insert_never_splits_an_existing_region(self):
        note = self._note_with_auto_and_curated()
        new_block = di.render_chatter_block(
            "Different Edition",
            [
                di.Quote(
                    entity="X",
                    quote_text="A different edition quote line.",
                    as_of_edition="Different Edition",
                )
            ],
        )
        out, changed = di._replace_or_insert_block(note, "Different Edition", new_block)
        assert changed
        assert not re.search(r"<!-- BEGIN auto [^\n>]*-->\s*(?:\n\s*)*<!-- BEGIN auto ", out)
        assert out.count(di._BEGIN) == 2
        assert out.count(di._END) == 2
        # Both blocks intact: heading immediately after its own BEGIN.
        first_begin = out.index(di._BEGIN)
        assert out[first_begin + len(di._BEGIN) :].lstrip("\n").startswith("##")

    def test_kf_insertion_point_stays_outside_chatter_region(self):
        """The KF fallback ("before the first ## The Chatter") originally
        landed INSIDE the chatter region — the root of the nested layouts."""
        block = di.render_chatter_block(
            "Edition",
            [
                di.Quote(
                    entity="X",
                    quote_text="An edition quote line here.",
                    as_of_edition="Edition",
                )
            ],
        )
        note = f"# X\n\n## Company Overview\nStub.\n\n{block}"
        idx = di._kf_insertion_point(note)
        region_start = note.index(di._BEGIN)
        region_end = note.index(di._END) + len(di._END)
        # Inside the region's CONTENT is forbidden; at the region start
        # (insert before the whole region) is exactly what we want.
        assert not (region_start < idx < region_end)
        assert idx <= region_start

    def test_render_skips_write_that_breaks_marker_balance(self, tmp_path, monkeypatch, capsys):
        """Belt-and-suspenders: even if a future render bug produces a
        degenerate structure, the note is never written."""
        vault, index = _splice_vault(tmp_path, monkeypatch)
        note = vault / "Companies" / "Marico.md"
        note.write_text(_note_with_fm(body="# Marico\n"))
        conn = sqlite3.connect(tmp_path / "t.db")
        conn.row_factory = sqlite3.Row
        conn.executescript(_schema_sql())
        conn.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/Marico.md')"
        )
        conn.commit()

        _orig_render = di.render_chatter_block

        def _degenerate(edition, quotes, *args, **kwargs):
            return _orig_render(edition, quotes).replace(
                di._END + "\n", "", 1
            )  # drop the END marker

        monkeypatch.setattr(di, "render_chatter_block", _degenerate)
        quotes = [di.Quote(entity="Marico", quote_text="A quote line.", as_of_edition="Edition A")]
        written, skipped, gated = di.render_notes(
            {("Marico", "Edition A"): quotes},
            dry_run=False,
            conn=conn,
            stale_only=False,
            index=index,
        )
        conn.close()
        assert (written, gated) == (0, 0)
        assert "unbalanced auto markers" in capsys.readouterr().err
        assert note.read_text() == _note_with_fm(body="# Marico\n")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ---------------------------------------------------------------------------
# _canonicalize — pure function
# ---------------------------------------------------------------------------
def test_canonicalize_strips_ltd():
    assert di._canonicalize("Infosys Ltd") == "Infosys"


def test_canonicalize_strips_private():
    assert di._canonicalize("ABC Private Limited") == "ABC"


def test_canonicalize_strips_pipe_alias():
    assert di._canonicalize("Reliance|RIL") == "Reliance"


def test_canonicalize_strips_cap_suffix():
    assert di._canonicalize("HDFC Bank Limited") == "HDFC Bank"


def test_canonicalize_collapse_whitespace():
    assert di._canonicalize("  Multiple   Spaces  Ltd  ") == "Multiple Spaces"


# ---------------------------------------------------------------------------
# _parse_attribution — pure function
# ---------------------------------------------------------------------------
def test_parse_attribution_with_title():
    result = di._parse_attribution("Rajesh Kumar, CEO")
    assert result is not None
    assert result[0] == "Rajesh Kumar"
    assert result[1] == "CEO"


def test_parse_attribution_role_only():
    result = di._parse_attribution("## Management, Executive")
    assert result is not None
    assert result == (None, None)


def test_parse_attribution_empty():
    assert di._parse_attribution("") is None


def test_parse_attribution_too_long():
    assert di._parse_attribution("x" * 200) is None


def test_parse_attribution_single_word_rejected():
    assert di._parse_attribution("Revenue,") is None


def test_parse_attribution_prose_rejected():
    assert di._parse_attribution("The company said that") is None


def test_parse_attribution_abbreviated_title():
    result = di._parse_attribution("Jane Smith, MD & CEO")
    assert result is not None
    assert result[0] is not None
    assert "Jane Smith" in result[0]


# ---------------------------------------------------------------------------
# _label_from_window
# ---------------------------------------------------------------------------
def test_label_from_window_revenue():
    assert di._label_from_window("revenue for the quarter") == "revenue"


def test_label_from_window_ebitda_margin():
    assert di._label_from_window("ebitda margin expanded") == "ebitda_margin"


def test_label_from_window_margin():
    assert di._label_from_window("gross margin improved") == "margin"


def test_label_from_window_capex():
    assert di._label_from_window("capex of rs 5000 crore") == "capex"


def test_label_from_window_no_match():
    assert di._label_from_window("random text here") is None


# S2 (quadratic_regex_sweep_and_cleanups): the literal prefilter must be a
# NECESSARY condition — if no token hits, no classifier may match. These pin
# that invariant plus the list-priority order the prefilter must not disturb.
_LABEL_PREFILTER_CASES = [
    ("revenue grew 12%", "revenue"),
    ("turnover rose", "revenue"),
    ("net sales up", "revenue"),
    ("profit after tax", "profit"),
    ("earnings grew", "profit"),
    ("capex of rs 500 crore", "capex"),
    ("assets under management", "aum"),
    ("order book strong", "order_book"),
    ("bid pipeline healthy", "order_book"),
    ("growth of 20%", "growth"),
    ("cagr of 18%", "growth"),
    ("market share at 22%", "market_share"),
    ("stake sale", "stake"),
    ("net debt reduced", "debt"),
    ("borrowings fell", "debt"),
    ("market cap of rs 900 crore", "market_capitalization"),
    ("operating capacity of 5 gw", "capacity"),
    ("investment of inr 200 crore", "investment"),
    # _L_CAPACITY precedes _L_INVESTMENT in _METRIC_LABEL_PATTERNS.
    ("invested in capacity", "capacity"),
    ("roce at 18%", "returns"),
    # _L_GROWTH precedes _L_VOLUME.
    ("volume growth", "growth"),
    ("attrition was around 9%", "attrition"),
    ("penetration closer to 40%", "penetration"),
    ("utilization at 78%", "utilization"),
    ("dividend of rs 5", "dividend"),
    # _L_CAPACITY ("gw") precedes _L_RPO.
    ("rpo of 3 gw", "capacity"),
    ("rpo stood at rs 900 crore", "rpo"),
    ("realisation up 4%", "realisation"),
    ("nim at 3.2%", "nim"),
    ("bookings strong", "bookings"),
    ("tcv of usd 2 bn", "tcv"),
    ("loan book grew", "loan_book"),
    ("qip raised capital", "capital_raise"),
    ("arr crossed", "arr"),
    ("gtv up", "gtv"),
    ("cd ratio at 78%", "cd_ratio"),
    ("sum assured of rs 10 lakh", "sum_assured"),
    ("ebitda margin expanded", "ebitda_margin"),
    ("gross margin improved", "margin"),
]


@pytest.mark.parametrize(("text", "expected"), _LABEL_PREFILTER_CASES)
def test_label_prefilter_never_narrows_a_match(text, expected):
    """A positive classifier hit must survive the prefilter (S2)."""
    assert di._label_from_window(text) == expected


def test_label_prefilter_covers_every_pattern():
    """Every label pattern (and the margin special case) has a necessary
    literal — the import-time guard exists so a new pattern cannot silently
    bypass the prefilter; this pins that the guard actually ran."""
    patterns = [di._L_MARGIN, *(pat for pat, _label in di._METRIC_LABEL_PATTERNS)]
    for pat in patterns:
        assert di._LABEL_PREFILTER.get(pat), f"no prefilter literals for {pat.pattern!r}"
    assert di._MISSING_PREFILTER == []
    assert len(di._METRIC_LABEL_PATTERNS) == 29


def test_label_prefilter_bails_on_unlabelled_window():
    """The common case (82% of live windows) must short-circuit to None."""
    assert di._label_from_window("the company said it expects to") is None
    assert di._label_from_window("") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # _L_REVENUE precedes _L_DEBT in _METRIC_LABEL_PATTERNS.
        ("debt and revenue", "revenue"),
        # _L_ORDER precedes _L_GROWTH.
        ("growth in order book", "order_book"),
        # The margin special case runs before the list.
        ("margin on revenue", "margin"),
    ],
)
def test_label_prefilter_preserves_list_priority(text, expected):
    """The prefilter must not turn the ordered list into leftmost-match."""
    assert di._label_from_window(text) == expected


# ---------------------------------------------------------------------------
# _classify_metric
# ---------------------------------------------------------------------------
def test_classify_metric_preceding():
    label = di._classify_metric("Revenue grew to Rs 5,000 crore", "5,000", 18)
    assert label == "revenue"


def test_classify_metric_following():
    label = di._classify_metric("The figure of 25% margin", "25%", 14)
    assert label == "margin"


def test_classify_metric_no_match():
    label = di._classify_metric("Some random text 42 here", "42", 17)
    assert label is None


def test_classify_metric_hyphenated_order():
    label = di._classify_metric("order-book value of 500 crore", "500", 18)
    assert label == "order_book"


def test_classify_metric_market_cap():
    label = di._classify_metric("market cap of 50000 crore", "50000", 14)
    assert label == "market_capitalization"


def test_classify_metric_guidance_range():
    label = di._classify_metric("Revenue guidance of 8-10% growth", "8-10%", 17)
    assert label == "guidance_revenue"


# ---------------------------------------------------------------------------
# _parse_value_num
# ---------------------------------------------------------------------------
def test_parse_value_num_crore():
    assert di._parse_value_num("Rs 5,000 crore", "crore") == 5000.0


def test_parse_value_num_with_range():
    # Takes first number (lower bound of range)
    assert di._parse_value_num("10-20", "") == 10.0


def test_parse_value_num_empty():
    assert di._parse_value_num("no numbers", "") is None


def test_parse_value_num_decimal():
    assert di._parse_value_num("33.8", "percent") == 33.8


# ---------------------------------------------------------------------------
# _unit_of
# ---------------------------------------------------------------------------
def test_unit_of_crore():
    assert di._unit_of("Rs 5,000 crore") == "crore"


def test_unit_of_percent():
    assert di._unit_of("33.8%") == "percent"


def test_unit_of_bps():
    assert di._unit_of("140 bps") == "bps"


def test_unit_of_lakh():
    assert di._unit_of("Rs 10 lakh") == "lakh"


def test_unit_of_bn_usd():
    assert di._unit_of("$5.2 bn") == "bn_usd"


def test_unit_of_gw():
    assert di._unit_of("2.5 gw") == "gw"


def test_unit_of_mw():
    assert di._unit_of("500 mw") == "mw"


def test_unit_of_x():
    assert di._unit_of("2.5x") == "x"


def test_unit_of_none():
    assert di._unit_of("random text") is None


# ---------------------------------------------------------------------------
# _edition_title
# ---------------------------------------------------------------------------
def test_edition_title_from_stem():
    result = di._edition_title("Newsletter_2024_01_15_Tech", "")
    assert result is not None


# --------------------------------------------------------------------------- #
# OKF v0.2 generated/stale_after bump (okf_adoption.md §2.3)                    #
# --------------------------------------------------------------------------- #
from helpers.core.frontmatter import bump_generated, yaml_safe_load  # noqa: E402

_OKF_NOTE = """---
title: Marico
type: company
sector: FMCG
created: 2025-11-16
verified:
- by: human:user
  at: 2026-08-18T12:00:00Z
tags: [entity_type/company, sector/fmcg]
---

## Company Overview

Marico body.
"""


class TestOkfBumpGenerated:
    def test_generated_and_stale_after_set(self):
        out = bump_generated(_OKF_NOTE, "derive_insights.py/v1", now="2026-08-18T09:00:00Z")
        fm = yaml_safe_load(out.split("\n---\n")[0][4:])
        assert fm["generated"] == {
            "by": "derive_insights.py/v1",
            "at": "2026-08-18T09:00:00Z",
        }
        # no sources -> base = derive date + 180d
        assert fm["stale_after"] == "2027-02-14"

    def test_verified_survives_bump_byte_exact(self):
        out = bump_generated(_OKF_NOTE, "derive_insights.py/v1", now="2026-08-18T09:00:00Z")
        fm = yaml_safe_load(out.split("\n---\n")[0][4:])
        assert fm["verified"] == [{"by": "human:user", "at": "2026-08-18T12:00:00Z"}]

    def test_stale_after_uses_max_source_last_modified(self):
        note = _OKF_NOTE.replace(
            "tags:",
            "sources:\n- id: a\n  resource: /Reports/A.pdf\n"
            "  last_modified: 2026-08-01\n"
            "- id: b\n  resource: /Reports/B.pdf\n"
            "  last_modified: 2026-08-13\ntags:",
        )
        out = bump_generated(note, "x", now="2026-08-18T09:00:00Z")
        fm = yaml_safe_load(out.split("\n---\n")[0][4:])
        assert fm["stale_after"] == "2027-02-09"  # 2026-08-13 + 180

    def test_body_preserved_byte_exact(self):
        out = bump_generated(_OKF_NOTE, "x", now="2026-08-18T09:00:00Z")
        assert out.endswith("---\n\n## Company Overview\n\nMarico body.\n")

    def test_key_order_preserved(self):
        out = bump_generated(_OKF_NOTE, "x", now="2026-08-18T09:00:00Z")
        keys = list(yaml_safe_load(out.split("\n---\n")[0][4:]))
        assert keys[:3] == ["title", "type", "sector"]

    def test_no_frontmatter_unchanged(self):
        assert bump_generated("# bare note\n", "x") == "# bare note\n"

    def test_broken_yaml_unchanged(self):
        bad = "---\ntitle: [unclosed\n---\nbody"
        assert bump_generated(bad, "x") == bad

    def test_idempotent_shape_when_now_fixed(self):
        a = bump_generated(_OKF_NOTE, "x", now="2026-08-18T09:00:00Z")
        b = bump_generated(a, "x", now="2026-08-18T09:00:00Z")
        assert a == b

    def test_schema_clean_after_bump(self):
        from helpers.validators.frontmatter_schema import validate_frontmatter

        out = bump_generated(_OKF_NOTE, "derive_insights.py/v1", now="2026-08-18T09:00:00Z")
        fm = yaml_safe_load(out.split("\n---\n")[0][4:])
        fm.update(
            normalized_name="Marico",
            permalink="/companies/fmcg/marico",
            last_modified="2026-07-07",
            market_cap="large_cap",
            ticker=None,
        )  # required key; null = unlisted
        assert validate_frontmatter(fm, "company") == []


class TestRenderNotesBumpsFrontmatter:
    """render_notes (apply path) bumps generated on every note write."""

    NOTE = _OKF_NOTE

    def _setup(self, tmp_path, monkeypatch):
        # repo-relative file_path under a redirected PROJECT_ROOT — the
        # production contract (absolute or escaping rows are skipped by
        # _paths_by_entity containment since snapshot_restore_sql_injection S4)
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        conn = _connect(tmp_path)
        note = tmp_path / "findata" / "Marico.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(self.NOTE, encoding="utf-8")
        conn.execute(
            "INSERT INTO entities(name, file_path) VALUES (?, ?)",
            ("Marico", "findata/Marico.md"),
        )
        conn.commit()
        return conn, note

    def test_write_bumps_generated(self, tmp_path, monkeypatch):
        conn, note = self._setup(tmp_path, monkeypatch)
        quotes = [
            di.Quote(
                entity="Marico",
                quote_text="q1",
                speaker_name="A",
                speaker_title="B",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:quotes:X:1",
            )
        ]
        try:
            written, _, _ = di.render_notes(
                {("Marico", "Marico DLF BSE"): quotes},
                dry_run=False,
                conn=conn,
            )
            assert written == 1
            fm = yaml_safe_load(note.read_text().split("\n---\n")[0][4:])
            assert fm["generated"]["by"] == di._OKF_ACTOR
            assert fm["verified"] == [{"by": "human:user", "at": "2026-08-18T12:00:00Z"}]
            assert "BEGIN auto chatter block" in note.read_text()
        finally:
            conn.close()

    def test_dry_run_leaves_note_untouched(self, tmp_path, monkeypatch):
        conn, note = self._setup(tmp_path, monkeypatch)
        quotes = [
            di.Quote(
                entity="Marico",
                quote_text="q1",
                speaker_name="A",
                speaker_title="B",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:quotes:X:1",
            )
        ]
        try:
            before = note.read_text()
            di.render_notes({("Marico", "Marico DLF BSE"): quotes}, dry_run=True, conn=conn)
            assert note.read_text() == before  # no generated key yet
        finally:
            conn.close()


class TestAsOfEditionStems:
    """N2 (okf_readside): apply_* normalize as_of_edition to edition STEMS
    at the write boundary when an edition_index is supplied; verbatim
    otherwise (back-compat + honest miss)."""

    def _index(self):
        # Hand-built edition index (norm_key -> Path), mirroring
        # edition_index.source_note_index's shape — no real-vault coupling.
        from helpers.core.edition_index import norm_key

        return {norm_key("Threads in the Data"): Path("findata/The_Chatter/Threads_in_the_Data.md")}

    def _quote(self, edition):
        return di.Quote(
            entity="Marico",
            quote_text="Parachute delivered 10% volume growth this quarter.",
            speaker_name="Saugata Gupta",
            speaker_title="MD & CEO",
            as_of_edition=edition,
            source_ref="derive:quotes:Threads_in_the_Data:12",
        )

    def test_stem_written_when_resolvable(self, tmp_path):
        conn = _connect(tmp_path)
        di.apply_quotes(
            [self._quote("Threads in the Data")],
            conn=conn,
            dry_run=False,
            index=self._index(),
        )
        got = conn.execute("SELECT as_of_edition FROM quotes").fetchone()[0]
        assert got == "Threads_in_the_Data"  # stem, not the title
        conn.close()

    def test_verbatim_when_unresolvable(self, tmp_path):
        conn = _connect(tmp_path)
        di.apply_quotes([self._quote("Blue Star")], conn=conn, dry_run=False, index=self._index())
        got = conn.execute("SELECT as_of_edition FROM quotes").fetchone()[0]
        assert got == "Blue Star"  # honest miss — never guessed
        conn.close()

    def test_verbatim_without_index(self, tmp_path):
        """Back-compat: no index (tests, direct callers) -> title verbatim."""
        conn = _connect(tmp_path)
        di.apply_quotes([self._quote("Threads in the Data")], conn=conn, dry_run=False)
        got = conn.execute("SELECT as_of_edition FROM quotes").fetchone()[0]
        assert got == "Threads in the Data"  # unchanged behavior
        conn.close()


class TestQuoteDating:
    """v18: each quote inherits its edition note's printed masthead date."""

    def _vault(self, tmp_path):
        note = tmp_path / "findata" / "The_Chatter" / "Threads_in_the_Data.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Threads in the Data\n\nZERODHA MAR 27,2026\n\nbody\n", encoding="utf-8")
        return tmp_path / "findata"

    def _index(self):
        from helpers.core.edition_index import norm_key

        return {norm_key("Threads in the Data"): Path("findata/The_Chatter/Threads_in_the_Data.md")}

    def _quote(self, edition="Threads in the Data", **kw):
        return di.Quote(
            entity="Marico",
            quote_text="Parachute delivered 10% volume growth this quarter.",
            as_of_edition=edition,
            source_ref="derive:quotes:Threads_in_the_Data:12",
            **kw,
        )

    def test_printed_date_stamped_on_every_quote_of_the_edition(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._vault(tmp_path)
        conn = _connect(tmp_path)
        di.apply_quotes([self._quote()], conn=conn, dry_run=False, index=self._index())
        row = conn.execute(
            "SELECT valid_from, valid_to, date_precision, date_source FROM quotes"
        ).fetchone()
        assert tuple(row) == ("2026-03-27", None, "day", "printed_issue_date")
        conn.close()

    def test_undated_edition_stays_undated(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        note = tmp_path / "findata" / "The_Chatter" / "Threads_in_the_Data.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Threads in the Data\n\nno date\n", encoding="utf-8")
        conn = _connect(tmp_path)
        di.apply_quotes([self._quote()], conn=conn, dry_run=False, index=self._index())
        row = conn.execute("SELECT valid_from, date_precision, date_source FROM quotes").fetchone()
        assert tuple(row) == (None, None, None)  # never guessed
        conn.close()

    def test_explicit_quote_date_wins(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._vault(tmp_path)
        conn = _connect(tmp_path)
        q = self._quote(valid_from="2026-01-05", date_precision="day", date_source="explicit")
        di.apply_quotes([q], conn=conn, dry_run=False, index=self._index())
        row = conn.execute("SELECT valid_from, date_source FROM quotes").fetchone()
        assert tuple(row) == ("2026-01-05", "explicit")
        conn.close()

    def test_dating_is_idempotent(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._vault(tmp_path)
        conn = _connect(tmp_path)
        di.apply_quotes([self._quote()], conn=conn, dry_run=False, index=self._index())
        res = di.apply_quotes([self._quote()], conn=conn, dry_run=False, index=self._index())
        assert (res.inserted, res.kept, res.deleted) == (0, 1, 0)  # no churn on the second pass
        conn.close()

    def test_metrics_stem_too(self, tmp_path):
        conn = _connect(tmp_path)
        m = di.Metric(
            entity="Marico",
            value_raw="Rs 4,400 crore",
            metric_label="Revenue",
            value_num=4400.0,
            unit="crore",
            period="FY26",
            as_of_edition="Threads in the Data",
            source_quote="revenue grew to Rs 4,400 crore",
            source_ref="derive:metrics:Threads_in_the_Data:12",
        )
        di.apply_metrics([m], conn=conn, dry_run=False, index=self._index())
        got = conn.execute("SELECT as_of_edition FROM company_metrics").fetchone()[0]
        assert got == "Threads_in_the_Data"
        conn.close()


class TestEditionTitleGuard:
    """concall_title_edition_normalisation D8: a diseased H1 (concall
    header shape, or one that just repeats the stem) must not become the
    edition display title — the stem is returned instead (canonical key,
    resolves exactly). Healthy H1s and the missing-H1 fallback are
    pinned unchanged."""

    def test_pipe_header_h1_returns_stem(self):
        content = "# Bharat Electronics Limited | Large Cap | Aerospace & Defence\n\nbody"
        assert di._edition_title("BEL_HUL_Tata_Capital", content) == "BEL_HUL_Tata_Capital"

    def test_tight_pipe_variant_returns_stem(self):
        content = "# Zydus Lifesciences Ltd.|Large Cap| Pharmaceuticals\n\nbody"
        assert di._edition_title("Bosch_Amara_Zydus", content) == "Bosch_Amara_Zydus"

    def test_bare_stem_h1_returns_stem(self):
        content = "# Meesho_Marico_Bajaj\n\nbody"
        assert di._edition_title("Meesho_Marico_Bajaj", content) == "Meesho_Marico_Bajaj"

    def test_healthy_h1_passes_through(self):
        content = "# The Chatter: On Record\n\nbody"
        assert di._edition_title("On_Record", content) == "The Chatter: On Record"

    def test_missing_h1_keeps_stem_space_fallback(self):
        assert di._edition_title("On_Record", "no heading here") == "On Record"


class TestChatterFootnotes:
    """okf_readside N1: per-claim [^chatter-<stem>] footnotes in auto chatter
    blocks, when an edition index is supplied. No index -> legacy output."""

    def _index(self):
        from helpers.core.edition_index import norm_key

        return {norm_key("Threads in the Data"): Path("findata/The_Chatter/Threads_in_the_Data.md")}

    def _quote(self):
        return di.Quote(
            entity="Marico",
            quote_text="Parachute delivered 10% volume growth this quarter.",
            speaker_name="Saugata Gupta",
            speaker_title="MD & CEO",
            as_of_edition="Threads in the Data",
            source_ref="derive:quotes:T:1",
        )

    def test_footnote_on_attribution_plus_definition(self):
        block = di.render_chatter_block("Threads in the Data", [self._quote()], index=self._index())
        assert "> — Saugata Gupta, MD & CEO [^chatter-Threads_in_the_Data]" in block
        assert (
            "[^chatter-Threads_in_the_Data]: Threads in the Data — [[Threads_in_the_Data]]" in block
        )
        # definition sits inside the sentinel (before the Source footer, after END? no:)
        assert block.index("[^chatter-Threads_in_the_Data]:") < block.index("*Source:")

    def test_no_footnote_when_unresolvable(self):
        block = di.render_chatter_block("Blue Star", [self._quote()], index=self._index())
        assert "[^chatter-" not in block  # honest miss, zero footnotes

    def test_no_footnote_without_index(self):
        """Back-compat: the 2-arg form (tests/direct callers) is unchanged."""
        block = di.render_chatter_block("Threads in the Data", [self._quote()])
        assert "[^chatter-" not in block
        assert "> — Saugata Gupta, MD & CEO" in block

    def test_second_render_byte_identical(self):
        q = self._quote()
        a = di.render_chatter_block("Threads in the Data", [q], index=self._index())
        b = di.render_chatter_block("Threads in the Data", [q], index=self._index())
        assert a == b  # deterministic — the --stale-only fixed point holds

    def test_hand_written_footnote_namespace_safe(self):
        """chatter- namespace: a hand footnote id can never collide."""
        block = di.render_chatter_block("Threads in the Data", [self._quote()], index=self._index())
        assert block.count("[^chatter-Threads_in_the_Data]:") == 1


# --------------------------------------------------------------------------- #
# Stable writes: no-op re-apply preserves id + created_at                      #
# --------------------------------------------------------------------------- #


class TestStableWrites:
    """The prefix replace keeps content-identical rows byte-stable.

    A no-op derive cycle used to DELETE+INSERT every row (fresh
    created_at, reshuffled ids) — guaranteeing quotes/company_metrics
    parquet churn in every snapshot. The multiset content match keeps
    unchanged rows untouched.
    """

    def test_reapply_identical_quotes_keeps_ids_and_created_at(self, tmp_path):
        conn = _connect(tmp_path)
        di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=False)
        # Pin old timestamps so a same-second restamp cannot hide a regression.
        conn.execute("UPDATE quotes SET created_at = '2000-01-01 00:00:00'")
        conn.commit()
        before = conn.execute(
            "SELECT id, quote_text, created_at FROM quotes ORDER BY id"
        ).fetchall()
        di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=False)
        after = conn.execute("SELECT id, quote_text, created_at FROM quotes ORDER BY id").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        conn.close()

    def test_reapply_identical_metrics_keeps_ids_and_created_at(self, tmp_path):
        conn = _connect(tmp_path)
        m = [
            di.Metric(
                entity="Marico",
                metric_label="revenue",
                value_raw="₹9,000 crore",
                value_num=9000.0,
                unit="crore",
                period="FY26",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:metrics:Marico_DLF_BSE:45",
            )
        ]
        di.apply_metrics(m, conn=conn, dry_run=False)
        conn.execute("UPDATE company_metrics SET created_at = '2000-01-01 00:00:00'")
        conn.commit()
        before = conn.execute("SELECT id, created_at FROM company_metrics ORDER BY id").fetchall()
        di.apply_metrics(m, conn=conn, dry_run=False)
        after = conn.execute("SELECT id, created_at FROM company_metrics ORDER BY id").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        conn.close()

    def test_changed_row_gets_fresh_id_sibling_kept(self, tmp_path):
        """Content change = delete + fresh insert; the unchanged sibling
        keeps its id (stable anchors for downstream references)."""
        conn = _connect(tmp_path)
        qs = _APPLY_QUOTES()
        di.apply_quotes(qs, conn=conn, dry_run=False)
        kept_id = conn.execute(
            "SELECT id FROM quotes WHERE quote_text = ?", (qs[0].quote_text,)
        ).fetchone()[0]
        changed = [
            qs[0],
            di.Quote(
                entity="Marico",
                quote_text="Rewritten quote text.",
                speaker_name="Saugata Gupta",
                speaker_title="MD & CEO",
                as_of_edition="Marico DLF BSE",
                source_ref=qs[1].source_ref,
            ),
        ]
        di.apply_quotes(changed, conn=conn, dry_run=False)
        still = conn.execute(
            "SELECT id FROM quotes WHERE quote_text = ?", (qs[0].quote_text,)
        ).fetchone()
        assert still is not None and still[0] == kept_id
        texts = {r["quote_text"] for r in conn.execute("SELECT quote_text FROM quotes").fetchall()}
        assert texts == {qs[0].quote_text, "Rewritten quote text."}
        conn.close()

    def test_quotes_dry_run_reports_churn_not_scan(self, tmp_path):
        """Honest counters: dry-run diffs read-only, so a converged scan
        reports (0, N, 0) — the number of rows that would actually turn
        over, never the scan count."""
        conn = _connect(tmp_path)
        first = di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=True)
        assert (first.inserted, first.kept, first.deleted) == (2, 0, 0)
        di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=False)
        dry = di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=True)
        assert (dry.inserted, dry.kept, dry.deleted) == (0, 2, 0)
        applied = di.apply_quotes(_APPLY_QUOTES(), conn=conn, dry_run=False)
        assert (applied.inserted, applied.kept, applied.deleted) == (0, 2, 0)
        conn.close()

    def test_metrics_dry_run_reports_churn_not_scan(self, tmp_path):
        conn = _connect(tmp_path)
        m = [
            di.Metric(
                entity="Marico",
                metric_label="revenue",
                value_raw="₹9,000 crore",
                value_num=9000.0,
                unit="crore",
                period="FY26",
                as_of_edition="Marico DLF BSE",
                source_ref="derive:metrics:Marico_DLF_BSE:45",
            )
        ]
        first = di.apply_metrics(m, conn=conn, dry_run=True)
        assert (first.inserted, first.kept, first.deleted) == (1, 0, 0)
        di.apply_metrics(m, conn=conn, dry_run=False)
        dry = di.apply_metrics(m, conn=conn, dry_run=True)
        assert (dry.inserted, dry.kept, dry.deleted) == (0, 1, 0)
        conn.close()


def _APPLY_QUOTES():
    """Two-quote payload mirroring TestApplyQuotes._quotes."""
    return [
        di.Quote(
            entity="Marico",
            quote_text="Parachute delivered 10% volume growth.",
            speaker_name="Saugata Gupta",
            speaker_title="MD & CEO",
            as_of_edition="Marico DLF BSE",
            source_ref="derive:quotes:Marico_DLF_BSE:45",
        ),
        di.Quote(
            entity="Marico",
            quote_text="Copra prices corrected meaningfully this quarter.",
            speaker_name="Saugata Gupta",
            speaker_title="MD & CEO",
            as_of_edition="Marico DLF BSE",
            source_ref="derive:quotes:Marico_DLF_BSE:45",
        ),
    ]


class TestSectionLineNumbers:
    """S1 (scan_render_vss_microperf): heading_line must equal the old
    bisect-over-newline-offsets computation on every heading shape —
    the bisect oracle is kept here, not in production code."""

    @staticmethod
    def _oracle_lines(content):
        import bisect as _bisect

        nl = [i for i, ch in enumerate(content) if ch == "\n"]
        return {
            m.start(): _bisect.bisect_right(nl, m.start()) + 1
            for m in di._HEADING_RE.finditer(content)
        }

    @staticmethod
    def _company_starts(content):
        oracle = TestSectionLineNumbers._oracle_lines(content)
        out = {}
        for sec in di.iter_company_sections(content):
            # sections are unique per canonical name in these fixtures
            out[sec.canonical_name] = sec.heading_line
        return out, oracle

    def _assert_agrees(self, content):
        secs, oracle = self._company_starts(content)
        assert secs, "fixture produced no company sections"
        # each yielded section's line must match the oracle at the
        # heading position that canonicalizes to its name
        for m in di._HEADING_RE.finditer(content):
            canon = di._canonicalize(m.group(2).strip())
            if canon in secs:
                assert secs[canon] == oracle[m.start()]

    def test_heading_at_pos_zero(self):
        self._assert_agrees("## Marico Ltd | Large Cap\nbody line\n")

    def test_consecutive_headings(self):
        self._assert_agrees(
            "## Marico Ltd | Large Cap\n"
            "## Infosys Ltd | Large Cap\n"
            "body\n"
            "## FMCG\n"
            "## Titan Company | Mid Cap\ntail\n"
        )

    def test_concall_subheadings_stay_inside(self):
        content = (
            "## Marico Ltd | Large Cap\n"
            "## [Concall] Q3\n"
            "## — Saugata Gupta, MD & CEO\n"
            "## Management\n" + "prose\n" * 40 + "## Infosys Ltd | Large Cap\nmore\n"
        )
        self._assert_agrees(content)

    def test_many_sections_long_body(self):
        parts = []
        for i in range(30):
            parts.append(f"## Company{i:02d} Pvt Ltd | Small Cap\n")
            parts.append(f"line one {i}\nline two {i}\nline three {i}\n")
        self._assert_agrees("".join(parts))

    def test_crlf_content(self):
        self._assert_agrees(
            "## Marico Ltd | Large Cap\r\nbody\r\n## FMCG\r\n## Titan Co | Mid Cap\r\n"
        )


class TestSharedFrontmatterParse:
    """S2 (scan_render_vss_microperf): threading an explicit fm parse must
    behave identically to the internal parse on every shape."""

    _SHAPES = [
        "---\ntitle: T\ntype: company\ngenerated:\n  by: derive_insights\n  at: 2026-09-01\nsources:\n- id: E1\n  last_modified: 2026-08-01\n---\n# Marico\n",
        "# Marico\nno frontmatter\n",
        "---\ntitle: [unclosed\n---\n# Marico\n",
        "---\n- just\n- a\n- list\n---\n# Marico\n",
        "---\ntitle: T\n---\n# Marico\n",
    ]

    def test_gate_shared_parse_matches(self):
        for text in self._SHAPES:
            for stems in (frozenset(), frozenset({"E1", "Missing_Stem"})):
                assert di._stale_only_skip(
                    text, stems, fm=di._load_frontmatter(text)
                ) == di._stale_only_skip(text, stems)

    def test_splice_shared_parse_matches(self):
        index = {}
        vault = PROJECT_ROOT / "findata"
        for text in self._SHAPES:
            fm = di._load_frontmatter(text)
            assert di._splice_sources(text, index, vault, fm=fm) == di._splice_sources(
                text, index, vault
            )


class TestS1HeadingFamily:
    """S1 (quote_capture_coverage): marker/speaker/prose family rules.

    Predicates are the single source of truth shared by
    iter_company_sections, extract_quotes, and the S0 audit.
    """

    # ---- predicate unit tests (trial-validated shapes) -------------------
    def test_marker_bracket_family(self):
        for h in (
            "[Transcript]",
            "[Concall]",
            "[Presentation]",
            "[Reference]",
            "[Interview]",
            "[Recording]",
            "[Call recording]",
            "[Exchange Filing]",
            "[Coverage]",
            "[Earnings Call]",
            "[Presenstation]",
            "[Transcript \\& Interview]",
            "[earnings call]",
        ):
            assert di._is_marker_heading(h), h

    def test_marker_bare_words(self):
        for h in (
            "Concall",
            ".Concall",
            "Recording",
            "Interview",
            "Transcript",
            "Earnings call",
            "Interview]",
        ):
            assert di._is_marker_heading(h), h

    def test_marker_rejects_sector_and_company(self):
        for h in (
            "FMCG",
            "Software Services",
            "Acme Ltd | Large Cap | Software",
            "Transcripts of the meeting",
            "Recording artist revenue",
        ):
            assert not di._is_marker_heading(h), h

    def test_speaker_heading_shapes(self):
        for h in (
            "Philipp Schindler, SVP and CBO, Google",
            "Mary Abraham, General Manager of The New India Assurance",
            "Manabu Chikumoto, President & CEO",
            "Matthew Prince, Chief Executive Officer",
            "P. Ramakrishnan, Chief Financial Officer",
            "Dr. Sharvil Patel, Managing Director",
        ):
            assert di._is_speaker_heading(h), h

    def test_speaker_rejects_no_role_tail_and_pipes(self):
        # F8 trial: no-role-tail shapes must stay structural (they are
        # pipe-artifact company headings); pipe headings never reach the rule.
        for h in (
            "Virgin Galactic Holdings, Inc. I International",
            "Short Range Outlook, Oct'24:",
            "Product Lines, Target Markets & Applications",
            "Anya Polytech & Fertilizers | Nano Cap | Fertilizers",
        ):
            assert not di._is_speaker_heading(h), h

    def test_prose_heading_shapes(self):
        for h in (
            "On European Revival Despite Weak Earnings",
            "Despite Industry Pressures, Sagility Continues to Execute",
            "the UK and UAE.",
            "Introducing the new lineup",
        ):
            assert di._is_prose_heading(h), h

    def test_prose_rejects_noun_led_sector(self):
        # Figma-style descriptor headings stay STRUCTURAL (S2's problem).
        for h in (
            "Design & Product Development Platform",
            "FMCG",
            "Engineering & Capital Goods",
            "Retail",
        ):
            assert not di._is_prose_heading(h), h

    # ---- section extension: markers/speakers/prose stop being boundaries --
    NOTE = (
        "# The Chatter: Test\n"
        "\n"
        "## Software\n"
        "blurb\n"
        "\n"
        "## Acme Ltd | Large Cap | Software\n"
        "descriptor\n"
        "## [Transcript]\n"
        '"Transcript quote one is definitely long enough to count here."\n'
        "## Jane Smith, Chief Financial Officer\n"
        '"Speaker-region quote definitely long enough to count as one."\n'
        "## On European Revival Despite Weak Earnings\n"
        '"Prose-region quote definitely long enough to count as one."\n'
        "## Concall\n"
        '"Bare-marker quote definitely long enough to count as one."\n'
        "## Zenith Chemicals | Mid Cap | Chemicals\n"
        '"Zenith quote definitely long enough to count as one here."\n'
    )

    def test_sections_extend_through_family(self):
        sections = list(di.iter_company_sections(self.NOTE))
        # Exactly two company sections; Acme's body runs THROUGH the
        # transcript/speaker/prose/bare-marker headings up to Zenith.
        assert [s.canonical_name for s in sections] == ["Acme", "Zenith Chemicals"]
        acme = sections[0]
        assert "[Transcript]" in acme.body
        assert "Jane Smith" in acme.body
        assert "On European Revival" in acme.body
        assert "## Concall" in acme.body
        assert "Zenith" not in acme.body

    def test_extract_quotes_cuts_at_first_marker(self):
        sections = list(di.iter_company_sections(self.NOTE))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 4  # transcript, speaker, prose, bare-marker
        # Paraphrase cut: the first quote's paraphrase must NOT contain the
        # pre-marker descriptor (first-marker-wins cut).
        assert all("descriptor" not in (q.paraphrase or "") for q in quotes)

    def test_extract_quotes_legacy_concall_cut_unchanged(self):
        note = (
            "## Marico Ltd | Large Cap | FMCG\n"
            "descriptor text\n"
            "## [Concall]\n"
            '"The concall quote that is definitely long enough to count."\n'
            "- Saugata Gupta, MD & CEO\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1
        assert quotes[0].paraphrase is None  # cut at the marker

    # ---- edition-pinned tripwires (real corpus, archify-lesson pattern) ---
    def test_tripwire_nvidia_newest_format(self):
        p = PROJECT_ROOT / "findata/The_Chatter/Nvidia_Samsung_Cloudflare.md"
        if not p.exists():
            pytest.skip("corpus file not present")
        sections = list(di.iter_company_sections(p.read_text(encoding="utf-8", errors="replace")))
        # Trial-validated: 9 company sections, all transcript bodies absorbed.
        assert len(sections) == 9
        cloudflare = next(s for s in sections if s.canonical_name.startswith("Cloudflare"))
        assert "[Transcript]" in cloudflare.body
        assert "Matthew Prince" in cloudflare.body
        assert len(cloudflare.body.splitlines()) > 100

    def test_tripwire_on_record_bare_markers(self):
        p = PROJECT_ROOT / "findata/The_Chatter/On_Record.md"
        if not p.exists():
            pytest.skip("corpus file not present")
        sections = list(di.iter_company_sections(p.read_text(encoding="utf-8", errors="replace")))
        # Bare-marker edition: sections must now extend through ## Concall /
        # ## Recording bodies (pre-S1 this edition yielded stub sections).
        assert len(sections) >= 10
        assert any("Concall" in s.body for s in sections)


class TestS3WalkerTolerance:
    """S3 (quote_capture_coverage): walker tolerance — bullet/blockquote
    strips, sub-40-with-attribution, attribution-anchored splice close.
    New shape tests landed BEFORE the walker change (proposal doctrine);
    the 180-test suite + per-note count guard is the regression gate."""

    def test_bullet_prefixed_quote_captured(self):
        note = (
            "## Acme Ltd | Large Cap | FMCG\n"
            '- "A bullet-prefixed quote line that is long enough to open."\n'
            "- Jane Smith, Chief Financial Officer\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1
        assert quotes[0].quote_text.startswith("A bullet-prefixed")
        assert quotes[0].speaker_name == "Jane Smith"

    def test_blockquote_prefixed_quote_captured(self):
        note = (
            "## Acme Ltd | Large Cap | FMCG\n"
            '> "A blockquote-prefixed quote line long enough to open."\n'
            "— Jane Smith, CFO\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1

    def test_paraphrase_accumulator_stripped(self):
        note = (
            "## Acme Ltd | Large Cap | FMCG\n"
            "- Management flagged margin expansion across divisions.\n"
            '"A quote following a bullet paraphrase is long enough here."\n'
            "- Jane Smith, CFO\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1
        assert quotes[0].paraphrase is not None
        # S3: the bullet marker is stripped from accumulated paraphrase.
        assert "Management flagged margin expansion across divisions." in quotes[0].paraphrase
        assert not quotes[0].paraphrase.startswith("-")

    def test_splice_close_at_attribution_line(self):
        # The Cloudflare merged-quote case: a lost mid-line closer made the
        # walker swallow the NEXT quote. The attribution line must terminate
        # the run and the next opening must start its own quote.
        note = (
            "## Cloudflare, Inc. | Mid Cap | Software\n"
            '"One is microtransactions for requests agents make and here\n'
            'is more accumulated text that keeps going and going on."\n'
            "- Matthew Prince, Chief Executive Officer\n"
            '"Unlike hyperscalers we can run inference much cheaper."\n'
            "- Matthew Prince, Chief Executive Officer\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 2
        assert all(q.speaker_name == "Matthew Prince" for q in quotes)
        # The first quote must NOT contain the swallowed second opening.
        assert "Unlike hyperscalers" not in quotes[0].quote_text

    def test_mid_line_close_with_remainder_attribution(self):
        note = (
            "## Samsung Electronics | Mega Cap | Electronics\n"
            '"Our blended ASP rose by a low-90% range QoQ for DRAM chips." Jaejune Kim, EVP\n'
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1
        assert quotes[0].speaker_name == "Jaejune Kim"

    def test_sub40_admitted_only_with_attribution(self):
        base = "## Acme Ltd | Large Cap | FMCG\n"
        with_attr = base + '"Quarterly revenue grew nicely."\nJane Smith, CFO\n'
        sections = list(di.iter_company_sections(with_attr))
        assert len(di.extract_quotes(sections[0], "ed", "stem")) == 1
        without = base + '"Quarterly revenue grew nicely."\nplain prose line here\n'
        sections2 = list(di.iter_company_sections(without))
        assert len(di.extract_quotes(sections2[0], "ed", "stem")) == 0

    def test_legacy_guards_unchanged(self):
        # Quoted-inner-terms lines and sub-30 no-attr quotes keep legacy shape.
        note = (
            "## Acme Ltd | Large Cap | FMCG\n"
            '"He called it "the platform" and moved on to describe the roadmap."\n'
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1  # single line, unchanged
        note2 = '## Acme Ltd | Large Cap | FMCG\n"Tiny."\nplain prose\n'
        sections2 = list(di.iter_company_sections(note2))
        assert len(di.extract_quotes(sections2[0], "ed", "stem")) == 0


class TestS3bG4secTolerance:
    """S3b (g4sec Class A, 2026-09-07): inline-attribution tails with a lost
    closing quote close on their own line; a new quote opening or a hard
    rule terminates a runaway run UNCLOSED and resumes AT that line — the
    walker never absorbs or skips a subsequent quote opening."""

    def test_inline_attribution_tail_lost_closer(self):
        note = (
            "## NVIDIA Corp | Large Cap | Technology\n"
            '"The CapEx is at $1 trillion and it keeps growing every single quarter — Jensen Huang, President & CEO\n'
            "\n"
            "Prose between the quotes that must never join either row.\n"
            "\n"
            '"This was an extraordinary quarter. Demand has gone parabolic."\n'
            "\n"
            "— Jensen Huang, President & CEO\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 2
        first, second = quotes
        assert first.speaker_name == "Jensen Huang"
        assert "Jensen Huang" not in first.quote_text
        assert first.quote_text.startswith("The CapEx is at")
        assert second.quote_text.startswith("This was an extraordinary")

    def test_consecutive_quote_paragraphs_not_merged(self):
        note = (
            "## Raymond Ltd | Mid Cap | Retail\n"
            '"On the US tariff front we benefit from a substantial differential on garments\n'
            '"Yes, I think very clearly about this FTA we have waited a long time for it"\n'
            "\n"
            "---\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 2
        assert quotes[0].quote_text.startswith("On the US tariff front")
        assert quotes[1].quote_text.startswith("Yes, I think very clearly")

    def test_hrule_terminates_runaway_run(self):
        note = (
            "## Acme Ltd | Mid Cap | FMCG\n"
            '"A runaway quote with no closing mark rambles on and on across the line\n'
            "---\n"
            "Prose after the rule.\n"
        )
        sections = list(di.iter_company_sections(note))
        quotes = di.extract_quotes(sections[0], "ed", "stem")
        assert len(quotes) == 1
        assert quotes[0].quote_text.startswith("A runaway quote")
        assert "Prose after the rule" not in quotes[0].quote_text


class TestS4bBareKnownHeadings:
    """S4b (g4sec Class C, 2026-09-07): a bare heading with no cap token/pipe
    that EXACTLY names a known company/alias routes as a company region
    (resolver-confirmed bare headings); sector/edition iterators agree."""

    def test_bare_known_heading_routes_company(self):
        note = '# Google\n"A quote long enough to open on its own right here."\n'
        assert list(di.iter_company_sections(note)) == []
        sections = list(di.iter_company_sections(note, {"google"}))
        assert len(sections) == 1 and sections[0].canonical_name == "Google"

    def test_sector_iterator_agrees_with_known_set(self):
        note = (
            '# Google\n"A quote long enough to open on its own right here."\n'
            '\n## Retail\n"Another quote that is long enough to open here too."\n'
        )
        sectors_bare = [raw for _s, raw, _k in di.iter_sector_sections(note)]
        assert sectors_bare == ["Google", "Retail"]
        sectors_known = [raw for _s, raw, _k in di.iter_sector_sections(note, {"google"})]
        assert sectors_known == ["Retail"]
        companies = [s.canonical_name for s in di.iter_company_sections(note, {"google"})]
        assert companies == ["Google"]


class TestApplyQuotesDedup:
    def test_duplicate_triples_deduped_keep_first(self, tmp_path, monkeypatch):
        import sqlite3 as _sq

        db = tmp_path / "t.db"
        c = _sq.connect(db)
        c.row_factory = _sq.Row
        c.executescript(
            "CREATE TABLE quotes (id INTEGER PRIMARY KEY, entity TEXT, quote_text TEXT,"
            " paraphrase TEXT, speaker_name TEXT, speaker_title TEXT, as_of_edition TEXT,"
            " source_ref TEXT, properties TEXT, created_at TEXT,"
            " valid_from TEXT, valid_to TEXT, date_precision TEXT, date_source TEXT,"
            " UNIQUE(entity, quote_text, as_of_edition));"
        )
        c.commit()
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        q1 = di.Quote(
            "Quotes",
            "Same text repeated across two regions.",
            "ed",
            source_ref="derive:quotes:S:53",
        )
        q2 = di.Quote(
            "Quotes",
            "Same text repeated across two regions.",
            "ed",
            source_ref="derive:quotes:S:190",
        )
        n = di.apply_quotes([q1, q2], conn=c, dry_run=False)
        c.commit()
        rows = c.execute("SELECT entity, quote_text, source_ref FROM quotes").fetchall()
        assert n.total == 1 and len(rows) == 1
        assert rows[0][2] == "derive:quotes:S:53"  # first occurrence kept
        c.close()


# --------------------------------------------------------------------------- #
# S1/S2/S3/S4: derive_insights apply-gate (markdown_parse_procedure_audit.md
# slices for the derive_insights write path)                                  #
# --------------------------------------------------------------------------- #
_SAMPLE_NOTE = """\
# Marico FMCG

## Marico Ltd. | Large Cap | FMCG

Marico is a consumer goods company.

## [Concall]

"Our EBITDA margin was 12%."

— Saugata Gupta, MD & CEO
"""

# The two concall sentences `scan` lifts metrics out of _SAMPLE_NEWSLETTER.
# Mirrored verbatim into the company note so the S2 skip guard keeps the rows;
# drift here shows up as "skipped: N (no full quote)" in the S3 brief.
_MARICO_QUOTE_SENTENCES = """\
"Parachute Rigids delivered 10% volume growth, its strongest performance in the last 20 quarters, and gained more than 400 basis points in volume share, marking a new high."

"With copra prices having corrected by about 35% from peak levels, we expect prices to remain range-bound."
"""


class TestS1Collapse:
    """S1: deterministic duplicate-fact collapse — same value canonicalizes."""

    def test_collapse_dash_variants(self):
        """1–2% / 1-2% / 1 - 2 % collapse to one distinct fact (count 3)."""
        metrics = [
            di.Metric(entity="A", value_raw="1–2%", metric_label="margin"),
            di.Metric(entity="A", value_raw="1-2%", metric_label="margin"),
            di.Metric(entity="A", value_raw="1 - 2 %", metric_label="margin"),
        ]
        clusters, retained = di._collapse_metrics(metrics)
        assert len(retained) == 1
        assert len(clusters) == 1
        (key, count) = clusters[0]
        assert key == ("A", "", "1-2%")
        assert count == 3

    def test_collapse_commas_and_parens(self):
        """Indian-format commas and wrapped values collapse."""
        metrics = [
            di.Metric(entity="A", value_raw="₹2,75,972 crore", metric_label="revenue"),
            di.Metric(entity="A", value_raw="Rs 275972 crore", metric_label="revenue"),
            di.Metric(entity="A", value_raw="(12%)", metric_label="margin"),
            di.Metric(entity="A", value_raw="12%", metric_label="margin"),
        ]
        clusters, retained = di._collapse_metrics(metrics)
        # currency prefix (Rs vs ₹) is not normalized by the S1 rules
        assert len(retained) == 3
        counts = [c for _, c in sorted(clusters, key=lambda t: t[0][2])]
        assert sorted(counts) == [1, 1, 2]  # 275972 x1, Rs 275972 x1, 12% x2

    def test_whitespace_collapsed(self):
        metrics = [
            di.Metric(entity="A", value_raw="   25%   ", metric_label="x"),
            di.Metric(entity="A", value_raw="25%", metric_label="x"),
            di.Metric(entity="A", value_raw="25%,", metric_label="x"),
        ]
        clusters, retained = di._collapse_metrics(metrics)
        assert len(retained) == 1
        (key, count) = clusters[0]
        assert key[2] == "25%"
        assert count == 3

    def test_key_is_triple_not_value(self):
        """Same value is distinct across edition or entity — value alone is
        never the collapse key."""
        metrics = [
            di.Metric(entity="A", value_raw="25%", metric_label="margin", as_of_edition="E1"),
            di.Metric(entity="A", value_raw="25%", metric_label="growth", as_of_edition="E2"),
            di.Metric(entity="B", value_raw="25%", metric_label="margin", as_of_edition="E1"),
        ]
        clusters, retained = di._collapse_metrics(metrics)
        assert len(retained) == 3
        assert len(clusters) == 3

    def test_empty_input(self):
        clusters, retained = di._collapse_metrics([])
        assert clusters == []
        assert retained == []


class TestS2SkipGuard:
    """S2: skip guard — retain only rows whose full sentence lives in the
    EDITION file (thin_tail S2 correction 2026-10-28: the first
    implementation checked the entity's company NOTE, but notes carry a
    quote selection, so 57% of scanned magnitudes failed and stayed
    skipped; derive_insights_apply_gate.md S2 always said "in the
    edition"). Skipped rows are counted, never silently dropped."""

    def _edition(self, tmp_path, body, stem="E1"):
        ed = tmp_path / "findata" / "The_Chatter" / f"{stem}.md"
        ed.parent.mkdir(parents=True, exist_ok=True)
        ed.write_text(body, encoding="utf-8")
        return {stem: ed}

    def test_retained_when_quote_found_in_edition(self, tmp_path):
        stem_paths = self._edition(tmp_path, "Our EBITDA margin was 12%. Guidance holds.")
        metrics = [
            di.Metric(
                entity="A",
                value_raw="12%",
                metric_label="margin",
                source_quote="Our EBITDA margin was 12%",
                as_of_edition="E1",
                source_ref=f"{di.METRICS_PREFIX}E1:42",
            ),
        ]
        kept, skipped = di._skip_guard(metrics, stem_paths)
        assert kept == metrics
        assert skipped == []

    def test_retained_even_without_company_note(self, tmp_path):
        # The old guard skipped rows for note-less entities (PNB Intl, NSDL);
        # under the edition contract the newsletter IS the provenance.
        stem_paths = self._edition(tmp_path, "Depositories settled 3 crore accounts.")
        metrics = [
            di.Metric(
                entity="National Securities Depository",
                value_raw="3 crore",
                metric_label="volume",
                source_quote="Depositories settled 3 crore accounts",
                as_of_edition="E1",
                source_ref=f"{di.METRICS_PREFIX}E1:7",
            ),
        ]
        kept, skipped = di._skip_guard(metrics, stem_paths)
        assert kept == metrics
        assert skipped == []

    def test_skipped_when_quote_not_in_edition(self, tmp_path):
        stem_paths = self._edition(tmp_path, "The revenue grew 10% year over year.")
        metrics = [
            di.Metric(
                entity="A",
                value_raw="12%",
                metric_label="margin",
                source_quote="Our EBITDA margin was 12%",
                as_of_edition="E1",
                source_ref=f"{di.METRICS_PREFIX}E1:42",
            ),
        ]
        kept, skipped = di._skip_guard(metrics, stem_paths)
        assert kept == []
        assert len(skipped) == 1
        assert "no full quote" in skipped[0]

    def test_skipped_when_edition_file_missing(self, tmp_path):
        metrics = [
            di.Metric(
                entity="A",
                value_raw="12%",
                metric_label="margin",
                source_quote="Our EBITDA margin was 12%",
                as_of_edition="E1",
                source_ref=f"{di.METRICS_PREFIX}E1:42",
            ),
        ]
        kept, skipped = di._skip_guard(metrics, {})
        assert kept == []
        assert any("edition file missing" in s for s in skipped)

    def test_skipped_when_source_quote_missing(self, tmp_path):
        stem_paths = self._edition(tmp_path, "Some body text without figures.")
        metrics = [
            di.Metric(
                entity="A",
                value_raw="12%",
                metric_label="margin",
                source_quote=None,
                as_of_edition="E1",
                source_ref=f"{di.METRICS_PREFIX}E1:42",
            ),
        ]
        kept, skipped = di._skip_guard(metrics, stem_paths)
        assert kept == []
        assert any("no full quote" in s for s in skipped)


class TestS3Brief:
    """S3: decision brief before the write — deterministic counts printed and
    written to outputs/; no row is dropped by the brief."""

    @staticmethod
    def _make_repo(tmp_path, monkeypatch):
        """Hermetic vault: one newsletter under a newsletter tree (what `scan`
        actually reads) plus the company note the skip guard resolves against.

        `_expand_paths("findata")` probes `Path("findata").is_dir()` relative to
        CWD, so patching `di.PROJECT_ROOT` alone leaves the CLI walking the live
        repo. `chdir` is load-bearing here, not hygiene.
        """
        repo = tmp_path / "repo"
        findata = repo / "findata"
        nl = findata / "The_Chatter" / "E1.md"
        nl.parent.mkdir(parents=True)
        nl.write_text(_SAMPLE_NEWSLETTER, encoding="utf-8")
        note = findata / "Companies" / "Marico" / "Marico.md"
        note.parent.mkdir(parents=True)
        # S2 keeps a metric only when its source quote is verbatim in the note.
        note.write_text(
            "# Marico FMCG\n\n## Marico Ltd. | Large Cap | FMCG\n\n"
            + _SAMPLE_NOTE
            + "\n## Concall highlights\n\n"
            + _MARICO_QUOTE_SENTENCES
            + "\n",
            encoding="utf-8",
        )
        db_path = tmp_path / "test_insights.db"
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.executescript(_schema_sql())
        conn.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('Marico','company','findata/Companies/Marico/Marico.md')"
        )
        # DLF is resolvable but its note is absent, so the S2 guard must skip
        # its metric ("note missing") — the brief's skipped: line needs a
        # non-zero count to be exercised at all.
        conn.execute(
            "INSERT INTO entities(name, entity_type, file_path) "
            "VALUES ('DLF','company','findata/Companies/Real_Estate/DLF.md')"
        )
        conn.commit()
        conn.close()
        monkeypatch.chdir(repo)

        def _fresh():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        return repo, db_path, _fresh

    def test_brief_prints_counts(self, tmp_path, monkeypatch):
        repo, db_path, _fresh = self._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = di._cli(["--no-notes"])
        text = out.getvalue()
        assert rc == 0
        assert "derive-insights gate" in text
        assert "distinct facts:" in text
        assert "collapsed:" in text
        # thin_tail S2: under the edition contract every scanned row traces
        # to its edition file, so the fixture brief shows 0 skipped — the
        # detailed skip list is a unit-level surface (TestS2SkipGuard).
        assert "0 skipped)" in text
        assert "no judgment reaches the write" in text.lower()
        assert "outputs/derive_insights.md" in text

    def test_brief_written_to_outputs(self, tmp_path, monkeypatch):
        repo, db_path, _fresh = self._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        di._cli(["--no-notes"])
        assert (repo / "outputs" / "derive_insights.md").exists()

    def test_brief_without_advisory_shows_disabled(self, tmp_path, monkeypatch):
        repo, db_path, _fresh = self._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            di._cli(["--no-notes"])
        text = out.getvalue()
        assert "S4 disabled: set TYPED_JUDGMENT=1" in text

    def test_brief_shortlist_when_advisory_enabled(self, tmp_path, monkeypatch):
        from helpers.core import typed_judgment as tj

        repo, db_path, _fresh = self._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        monkeypatch.setenv("TYPED_JUDGMENT", "1")

        def _fake_ask(*a, **kw):
            return tj.CallResult(
                carrier="inception/mercury-decide:free",
                model="inception/mercury-decide:free",
                answers={
                    "q1": {"noul": 0.45},  # ambiguous: |0.45-0.5| <= 0.2
                    "q2": {"choice": "other", "probabilities": {"other": 0.5}},
                },
                wall_s=0.01,
                context_used_pct=0.0,
                cents=0.0,
                attempts=1,
                cached=False,
            )

        monkeypatch.setattr(tj, "ask", _fake_ask)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = di._cli(["--no-notes"])
        text = out.getvalue()
        assert rc == 0
        assert "ranked shortlist" in text
        assert "the carrier is ambivalent" in text
        assert (
            "the models do not get a vote on the write" in text
            or "does not get a vote on the write" in text
        )


class TestS4Advisory:
    """S4: advisory enrichment — mercury-decide:free screening is opt-in via
    TYPED_JUDGMENT=1, never drops a row, and errors are absorbed."""

    def test_advisory_skipped_when_flag_off(self, tmp_path, monkeypatch):
        repo, db_path, _fresh = TestS3Brief._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        # no TYPED_JUDGMENT set
        assert os.environ.get("TYPED_JUDGMENT") is None
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = di._cli(["--no-notes"])
        assert rc == 0
        assert "S4 disabled" in out.getvalue()

    def test_advisory_error_absorbed(self, tmp_path, monkeypatch):
        from helpers.core import typed_judgment as tj

        repo, db_path, _fresh = TestS3Brief._make_repo(tmp_path, monkeypatch)
        monkeypatch.setattr(di, "connect", _fresh)
        monkeypatch.setattr(di, "render_notes", lambda *a, **k: (0, 0, 0))
        monkeypatch.setattr(di, "render_metrics_notes", lambda *a, **k: (0, 0))
        monkeypatch.setattr(di, "PROJECT_ROOT", repo)
        monkeypatch.setenv("TYPED_JUDGMENT", "1")

        def _flaky_ask(*a, **kw):
            raise RuntimeError("carrier exploded")

        monkeypatch.setattr(tj, "ask", _flaky_ask)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = di._cli(["--no-notes"])
        assert rc == 0, "carrier failure must not break the write"
        assert "S4 advisory skipped" in out.getvalue()


class TestSpeakerResolution:
    """person_name_dedup S6: attribution spellings resolve through the
    person identity home (signed fold → Quotes corpus display form)."""

    def test_known_speaker_resolves_to_corpus_display(self):
        from helpers.core.entity_identity import resolve_speaker

        # corpus display form for the Akash Minda speaker key
        assert resolve_speaker("akash  minda") == "Akash Minda"
        # unknown name passes through untouched
        assert resolve_speaker("Zorb Phantomquill") == "Zorb Phantomquill"
        assert resolve_speaker(None) is None

    def test_extraction_resolves_speaker(self):
        body = (
            "## [Concall]\n"
            "Margin commentary is improving with pricing actions underway.\n"
            "_\u201cThe pricing actions compensated in the first quarter are visible._\n"
            "_In the coming quarters, we expect the impact to continue.\u201d_\n"
            "_\u2014 Akash Minda., Executive Director_\n"
        )
        section = di.CompanySection("Flash Electronics", 1, body)
        quotes = di.extract_quotes(section, "Flash Electronics", "Flash_Electronics")
        assert quotes and quotes[0].speaker_name == "Akash Minda"


class TestKfManifestBackfill:
    """thin_tail S1a: ``--kf-manifest`` seeds the Key-Figures render from
    PERSISTED company_metrics rows — the scan pass only ever saw metrics
    collected from the editions it read, so rows written by other writers
    (enrich_from_yfinance) never rendered."""

    def _seed(self, tmp_path):
        conn = _connect(tmp_path)
        conn.executemany(
            "INSERT INTO entities(name, entity_type, normalized_name, file_path) VALUES (?,?,?,?)",
            [
                ("MRF Ltd", "company", "MRF_Ltd", "findata/Companies/Auto/MRF.md"),
                ("KIOCL", "company", "KIOCL", "findata/Companies/Metals/KIOCL.md"),
            ],
        )
        conn.execute(
            "INSERT INTO company_metrics(entity, metric_label, value_raw, value_num,"
            " unit, period, as_of_edition, source_quote, source_ref)"
            " VALUES ('MRF Ltd','Market Cap','50,000 Cr',500000.0,'Cr','2026-10',"
            "NULL,NULL,'metrics:auto')"
        )
        conn.execute(
            "INSERT INTO company_metrics(entity, metric_label, value_raw, value_num,"
            " unit, period, as_of_edition, source_quote, source_ref)"
            " VALUES ('MRF Ltd','P/E','25.4',25.4,NULL,NULL,'Yahoo Finance',NULL,'metrics:auto')"
        )
        conn.commit()
        return conn

    def test_metrics_from_db_partitions_and_maps_rows(self, tmp_path):
        conn = self._seed(tmp_path)
        got = di._metrics_from_db(conn, ["MRF Ltd", "KIOCL"])
        # KIOCL holds no rows -> absent from the map (render skips it).
        assert set(got) == {"MRF Ltd"}
        assert [m.metric_label for m in got["MRF Ltd"]] == ["Market Cap", "P/E"]
        m = got["MRF Ltd"][0]
        assert m.entity == "MRF Ltd"
        assert m.value_raw == "50,000 Cr"
        assert m.value_num == 500000.0
        assert m.unit == "Cr"
        assert m.as_of_edition is None

    def test_metrics_from_db_empty_entities(self, tmp_path):
        conn = self._seed(tmp_path)
        assert di._metrics_from_db(conn, []) == {}
        assert di._metrics_from_db(conn, ["Ghost Corp"]) == {}

    def test_kf_manifest_parses_names_paths_and_comments(self, tmp_path, monkeypatch):
        conn = self._seed(tmp_path)
        mf = tmp_path / "mf.txt"
        mf.write_text(
            "# thin_tail S1a manifest\n\nMRF Ltd\nfindata/Companies/Metals/KIOCL.md\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        assert di._kf_manifest_entities("mf.txt", conn=conn) == ["MRF Ltd", "KIOCL"]

    def test_kf_manifest_drops_unknown(self, tmp_path, monkeypatch, capsys):
        conn = self._seed(tmp_path)
        mf = tmp_path / "mf.txt"
        mf.write_text("Ghost Corp\nMRF Ltd\n", encoding="utf-8")
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        assert di._kf_manifest_entities("mf.txt", conn=conn) == ["MRF Ltd"]
        assert "Ghost Corp" in capsys.readouterr().err


class TestMetricLabelVocabulary:
    """thin_tail S2.4: census-backed label vocabulary (2026-10-28) — NULL-label
    source sentences carried nouns the old 10-pattern table missed."""

    def _label(self, sentence: str, value_raw: str) -> str | None:
        m = sentence.lower().find(value_raw.lower())
        return di._classify_metric(sentence, value_raw, m)

    def test_capacity_from_census_shapes(self):
        assert (
            self._label("We are adding operating capacity of 2.5 GW by FY27.", "2.5 GW")
            == "capacity"
        )
        assert self._label("Nuclear capa from 2 GW to 4 GW is planned.", "2 GW") == "capacity"

    def test_investment_and_rpo(self):
        assert (
            self._label("This requires investment of INR 1200 crore.", "INR 1200 crore")
            == "investment"
        )
        assert self._label("RPO of 4 GW is unmet currently.", "4 GW") == "rpo"

    def test_services_and_consumer_nouns(self):
        assert self._label("Attrition was around 16% this year.", "16%") == "attrition"
        assert self._label("Penetration closer to 40% is achievable.", "40%") == "penetration"
        assert self._label("Utilization improved to 85% in Q2.", "85%") == "utilization"
        assert self._label("Dividend payout of 30% is maintained.", "30%") == "dividend"
        assert self._label("Realisation improved 8% sequentially.", "8%") == "realisation"

    def test_returns(self):
        assert self._label("ROCE expanded to 18% post deleveraging.", "18%") == "returns"

    def test_genuinely_unlabeled_stays_null(self):
        # #308 contract: empty-NULL set is the genuinely-unlabeled population
        assert self._label("Resolution varies between 30 and 40 percent here.", "30") is None

    def test_guidance_prefix_still_applies(self):
        label = self._label("Capacity guidance for FY27 is 5 GW.", "5 GW")
        assert label == "guidance_capacity"

    def test_d3_round2_bank_and_deal_nouns(self):
        # thin_tail D3 census round 2 (2026-10-29): census-backed additions
        assert self._label("We closed the year with NIMs of around 9.18%.", "9.18%") == "nim"
        assert self._label("NIM as of June was 3.06%.", "3.06%") == "nim"
        assert self._label("We had record bookings of $22 billion.", "$22 billion") == "bookings"
        assert self._label("Large deal wins were strong at $3.6 billion.", "$3.6 billion") == "tcv"
        assert self._label("Total deal wins of $3.794 billion.", "$3.794 billion") == "tcv"

    def test_d3_round2_book_and_raise_nouns(self):
        assert self._label("loan book where 61% of loans are linked.", "61%") == "loan_book"
        assert (
            self._label("We've already raised ₹1,300 crore through a QIP.", "₹1,300 crore")
            == "capital_raise"
        )
        assert (
            self._label("A media company's ARR expanded from $10 million.", "$10 million") == "arr"
        )
        assert self._label("which brings the CD ratio to 81.99%.", "81.99%") == "cd_ratio"
        assert self._label("grew its GTV by 24% year-on-year.", "24%") == "gtv"
        assert self._label("in-force sum assured grew by 16.9%.", "16.9%") == "sum_assured"

    def test_d3_round2_credit_cost_rejected_stays_null(self):
        # censused and REJECTED: "credit cost" parks the neighbor's noun
        # (provision coverage) in the figure's post-window — regex cannot
        # bind honestly; those rows belong to the LLM pass instead.
        assert (
            self._label(
                "provision coverage ratio stands a healthy 75%, with credit cost at 47 bps",
                "75%",
            )
            is None
        )


class TestPeersBlock:
    """thin_tail S3.3: `## Peers (auto)` sentinel block from graph_edges —
    competes_with (business relation) ranks above semantic_peer (embedding
    cosine); same DB-evidence + gate-bypass contract as Key Figures."""

    def _conn(self, tmp_path):
        conn = sqlite3.connect(tmp_path / "peers.db")
        conn.row_factory = sqlite3.Row
        conn.executescript(_schema_sql())
        conn.execute(
            "CREATE TABLE graph_edges(id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " source TEXT, target TEXT, edge_type TEXT, weight REAL, properties TEXT)"
        )
        return conn

    def test_render_peers_block_kinds(self):
        block = di.render_peers_block(
            [("Infosys", "peer", 1.0), ("HCL Technologies", "semantic", 0.86)]
        )
        assert "## Peers (auto)" in block
        assert "- [[Infosys]] — industry peer" in block
        assert "- [[HCL Technologies]] — semantic 0.86" in block
        assert "BEGIN auto peers" in block and "END auto peers" in block

    def test_peers_from_db_ranks_and_indexes_both_endpoints(self, tmp_path):
        conn = self._conn(tmp_path)
        conn.executemany(
            "INSERT INTO entities(name, entity_type, normalized_name, file_path) VALUES (?,?,?,?)",
            [
                ("A Ltd", "company", "A_Ltd", "findata/Companies/X/A_Ltd.md"),
                ("B Ltd", "company", "B_Ltd", "findata/Companies/X/B_Ltd.md"),
            ],
        )
        conn.executemany(
            "INSERT INTO graph_edges(source, target, edge_type, weight, properties) VALUES (?,?,?,?,?)",
            [
                ("A Ltd", "B Ltd", "semantic_peer", 0.5, '{"cosine": 0.9}'),
                ("A Ltd", "B Ltd", "competes_with", 1.0, "{}"),
                ("A Ltd", "A Ltd", "competes_with", 1.0, "{}"),  # self-loop dropped
            ],
        )
        conn.commit()
        got = di._peers_from_db(conn)
        assert set(got) == {"A Ltd", "B Ltd"}
        # competes_with dominates the same pair even with lower recency
        assert got["A Ltd"] == [("B Ltd", "peer", 1.0)]
        assert got["B Ltd"] == [("A Ltd", "peer", 1.0)]

    def test_peers_from_db_missing_table_is_empty(self, tmp_path):
        conn = self._conn(tmp_path)
        conn.execute("DROP TABLE graph_edges")
        conn.commit()
        assert di._peers_from_db(conn) == {}

    def test_peers_from_db_duck_face_matches_sqlite_face(self, tmp_path):
        """sql_lint_fuzz D: the DuckDB face projects the score key in SQL
        (json_extract_string in the SELECT) — its output must equal the
        sqlite rollback face (raw properties parsed in Python)."""
        pytest.importorskip("duckdb")
        from helpers.core.db import connect  # noqa: PLC0415

        scon = self._conn(tmp_path)
        # funnel conn (not raw duckdb.connect) — the production face
        db = tmp_path / "face.duckdb"
        dcon = connect(db)
        # ENTITIES_MINIMAL alone: the sqlite schema's AUTOINCREMENT DDL is
        # not DuckDB dialect, and the peers pass only reads these two tables
        dcon.execute(ENTITIES_MINIMAL)
        dcon.execute(
            "CREATE TABLE graph_edges(source TEXT, target TEXT, edge_type TEXT,"
            " weight DOUBLE, properties TEXT)"  # DOUBLE: REAL is float32 on duck
        )
        people = [
            ("A Ltd", "company", "A_Ltd", "findata/Companies/X/A_Ltd.md"),
            ("B Ltd", "company", "B_Ltd", "findata/Companies/X/B_Ltd.md"),
            ("C Ltd", "company", "C_Ltd", "findata/Companies/X/C_Ltd.md"),
            ("Vanguard Group", "institution", "Vanguard_Group", None),
        ]
        edges = [
            ("A Ltd", "B Ltd", "semantic_peer", 0.5, '{"cosine": 0.9}'),
            ("A Ltd", "B Ltd", "competes_with", 1.0, "{}"),
            ("A Ltd", "C Ltd", "semantic_peer", 0.4, "{}"),  # cosine missing → weight
            ("A Ltd", "A Ltd", "competes_with", 1.0, "{}"),  # self-loop dropped
            ("Vanguard Group", "A Ltd", "invested_in", 3.0, '{"pctHeld": 0.0797}'),
            ("Vanguard Group", "B Ltd", "invested_in", 1.0, "{}"),  # pctHeld missing → 0.0
        ]
        for con in (scon, dcon):
            con.executemany(
                "INSERT INTO entities(name, entity_type, normalized_name, file_path)"
                " VALUES (?,?,?,?)",
                people,
            )
            con.executemany(
                "INSERT INTO graph_edges(source, target, edge_type, weight, properties)"
                " VALUES (?,?,?,?,?)",
                edges,
            )
            con.commit()
        try:
            got_sqlite = di._peers_from_db(scon)
            got_duck = di._peers_from_db(dcon)
            assert got_sqlite == got_duck
            # competes_with dominates; holders rank between peer and semantic
            assert got_duck["A Ltd"][0] == ("B Ltd", "peer", 1.0)
            assert ("Vanguard Group", "holder", pytest.approx(0.0797)) in got_duck["A Ltd"]
            assert got_duck["C Ltd"] == [("A Ltd", "semantic", pytest.approx(0.4))]
        finally:
            scon.close()
            dcon.close()

    def test_render_peers_notes_writes_idempotent_and_gate_bypasses(self, tmp_path, monkeypatch):
        conn = self._conn(tmp_path)
        note = tmp_path / "findata" / "Companies" / "X" / "A_Ltd.md"
        note.parent.mkdir(parents=True)
        # fresh derive stamp + empty sources: the edition gate WOULD skip a
        # note in this state — the DB-evidence bypass must render anyway.
        note.write_text(
            "---\ntype: company\ntitle: A Ltd\ngenerated:\n  by:"
            " derive_insights.py/v1\n  at: '2026-10-28T00:00:00Z'\nsources:\n"
            "- id: E1\n  last_modified: '2026-09-01'\n---\n\n# A Ltd\n",
            encoding="utf-8",
        )
        conn.execute(
            "INSERT INTO entities(name, entity_type, normalized_name, file_path) VALUES"
            " ('A Ltd','company','A_Ltd','findata/Companies/X/A_Ltd.md')"
        )
        conn.execute(
            "INSERT INTO graph_edges(source, target, edge_type, weight, properties) VALUES"
            " ('A Ltd','B Ltd','competes_with',1.0,'{}')"
        )
        conn.commit()
        monkeypatch.setattr(di, "PROJECT_ROOT", tmp_path)
        peers = di._peers_from_db(conn)
        written, gated = di.render_peers_notes(peers, dry_run=False, conn=conn, stale_only=True)
        assert (written, gated) == (1, 0)
        assert "## Peers (auto)" in note.read_text(encoding="utf-8")
        assert "[[B Ltd]] — industry peer" in note.read_text(encoding="utf-8")
        # second run: byte-identical -> no write even under the gate
        written2, gated2 = di.render_peers_notes(peers, dry_run=False, conn=conn, stale_only=True)
        assert (written2, gated2) == (0, 1)

    def test_peers_from_db_holders_directed_and_ranked(self, tmp_path):
        """thin_tail S3.4: invested_in indexes the COMPANY end only; holders
        rank between competes_with and semantic_peer."""
        conn = self._conn(tmp_path)
        conn.executemany(
            "INSERT INTO entities(name, entity_type, normalized_name, file_path) VALUES (?,?,?,?)",
            [
                ("A Ltd", "company", "A_Ltd", "findata/Companies/X/A_Ltd.md"),
                ("B Ltd", "company", "B_Ltd", "findata/Companies/X/B_Ltd.md"),
            ],
        )
        conn.executemany(
            "INSERT INTO graph_edges(source, target, edge_type, weight, properties) VALUES (?,?,?,?,?)",
            [
                ("Vanguard Group", "A Ltd", "invested_in", 3.0, '{"pctHeld": 0.0797}'),
                ("BlackRock", "A Ltd", "invested_in", 1.0, '{"pctHeld": 0.0143}'),
                ("A Ltd", "B Ltd", "semantic_peer", 0.5, '{"cosine": 0.9}'),
            ],
        )
        conn.commit()
        got = di._peers_from_db(conn)
        # company end: holders by pctHeld desc, then semantic
        assert got["A Ltd"] == [
            ("Vanguard Group", "holder", 0.0797),
            ("BlackRock", "holder", 0.0143),
            ("B Ltd", "semantic", 0.9),
        ]
        # institution end NOT indexed (directed)
        assert "Vanguard Group" not in got
        # semantic_peer is symmetric: B Ltd sees A Ltd
        assert got["B Ltd"] == [("A Ltd", "semantic", 0.9)]

    def test_render_peers_block_holder_line(self):
        block = di.render_peers_block([("Vanguard Group", "holder", 0.0797)])
        assert "- **Vanguard Group** — holds 8.0%" in block
        assert "[[Vanguard Group]]" not in block  # note-less: no dead wikilink


class TestGuidanceFallback:
    """thin_tail S4: the guidance fallback covers the forward-TENSE marker
    set, not just the literal word "guidance" (#308: guidance-style rows get
    a recognizable label; genuinely unlabeled rows stay NULL)."""

    def _label(self, sentence: str, value_raw: str) -> str | None:
        m = sentence.lower().find(value_raw.lower())
        return di._classify_metric(sentence, value_raw, m)

    def test_forward_tense_gets_guidance(self):
        assert (
            self._label(
                "Our current expectation is that rates may rise by around 25 basis points this year.",
                "25 basis points",
            )
            == "guidance"
        )
        assert (
            self._label("Revenue is expected to be at approximately 1000 crore.", "1000 crore")
            == "guidance"
        )
        assert (
            self._label("The book size is projected at 10-11% of the backlog.", "10-11%")
            == "guidance"
        )

    def test_noun_in_window_beats_both_fallbacks(self):
        # a metric noun in the window wins over the forward-tense fallback;
        # the guidance_ PREFIX needs the literal word "guidance" in the sentence
        assert self._label("Capacity will reach 5 GW by FY28.", "5 GW") == "capacity"
        assert (
            self._label(
                "We expect margin expansion of 140 basis points next year.",
                "140 basis points",
            )
            == "margin"
        )

    def test_present_tense_without_noun_stays_null(self):
        # #308 contract: the empty-NULL set is the genuinely unlabeled population
        assert self._label("Roughly 60% of the cost base is tied to imports.", "60%") is None
        assert self._label("99.3% collection efficiency was achieved.", "99.3%") is None

    def test_investing_stem_matches(self):
        assert self._label("We'll be investing about 15 to 18 crores.", "18 crores") == "investment"


class TestChatterDisplayNormalization:
    """thin_tail S5: editions whose H1 began with "The Chatter:" produced
    doubled headings ("## The Chatter — The Chatter: X" — 660 in the corpus).
    The DISPLAY strips the redundant prefix; the raw edition stays the
    as_of_edition key, and block matching normalizes both sides so migrated
    headings still converge."""

    def test_render_strips_doubled_prefix(self):
        block = di.render_chatter_block("The Chatter: Making It Work", [])
        assert "## The Chatter — Making It Work" in block
        assert "The Chatter — The Chatter" not in block

    def test_render_keeps_plain_edition(self):
        block = di.render_chatter_block("Making It Work", [])
        assert "## The Chatter — Making It Work" in block

    def test_normalize_idempotent(self):
        assert di._normalize_chatter_edition("The Chatter: X") == "X"
        assert di._normalize_chatter_edition("The Chatter — X") == "X"
        assert di._normalize_chatter_edition("X") == "X"
        assert di._normalize_chatter_edition("The Chatter: The Chatter: X") == "The Chatter: X"

    def test_migrated_heading_still_matches_for_replace(self, tmp_path):
        # A note carrying the MIGRATED (single-prefix) heading must be found
        # by the replace path when the raw edition string arrives again.
        note = tmp_path / "note.md"
        note.write_text(
            "# A\n\n" + di.render_chatter_block("The Chatter: Making It Work", []) + "\n",
            encoding="utf-8",
        )
        text = note.read_text(encoding="utf-8")
        # fresh render of the same edition (raw key) -> byte-identical block
        new_block = di.render_chatter_block("The Chatter: Making It Work", [])
        new_text, changed = di._replace_or_insert_block(
            text, "The Chatter: Making It Work", new_block
        )
        assert not changed  # matched the migrated heading; nothing churned


class TestBackfillLabelReversion:
    """engineering_hunt_2026_12_09 S5b contract: a label written by ANY
    id-keyed backfill (backfill_metric_labels.py, the 2026-10-29 LLM
    carrier pass) does NOT survive the next apply_metrics on unchanged
    input — stable_prefix_replace multiset-matches metric_label as a
    CONTENT column, so the hand-labelled id goes stale and the
    re-inserted row carries the writer's own (NULL) label. Measured live
    2026-12-09: 0 of the 365 carrier-pass ids remain. Any future backfill
    must either go through the writer's classifier or accept reversion."""

    def _row(self, entity="Senco Gold", raw="Rs 1,700 crore"):
        return di.Metric(
            entity=entity,
            value_raw=raw,
            metric_label=None,
            value_num=1700.0,
            unit="crore",
            period="FY26",
            as_of_edition=None,
            source_quote="revenue of Rs 1,700 crore",
            source_ref="derive:metrics:Edition_X:12",
        )

    def test_backfilled_label_reverts_on_reapply(self, tmp_path):
        conn = _connect(tmp_path)
        m = self._row()
        di.apply_metrics([m], conn=conn, dry_run=False)
        row = conn.execute("SELECT id, metric_label FROM company_metrics").fetchone()
        assert row["metric_label"] is None

        # the backfill: id-keyed UPDATE, exactly what
        # backfill_metric_labels.py / the LLM carrier pass did
        conn.execute(
            "UPDATE company_metrics SET metric_label = 'revenue' WHERE id = ?",
            [row["id"]],
        )
        conn.commit()
        assert (
            conn.execute(
                "SELECT metric_label FROM company_metrics WHERE id = ?", [row["id"]]
            ).fetchone()[0]
            == "revenue"
        )

        # unchanged re-derivation: same Metric, new apply pass
        res = di.apply_metrics([m], conn=conn, dry_run=False)
        assert (res.inserted, res.deleted) == (1, 1)  # label diff = delete + re-insert
        after = conn.execute("SELECT id, metric_label FROM company_metrics").fetchone()
        assert after["metric_label"] is None  # reverted, new id
        assert after["id"] != row["id"]
        conn.close()

    def test_writer_matching_label_is_sticky(self, tmp_path):
        # control: when the writer CAN reproduce the label, there is no
        # churn — the id and the label both survive
        conn = _connect(tmp_path)
        m = self._row()
        m.metric_label = "revenue"
        di.apply_metrics([m], conn=conn, dry_run=False)
        row = conn.execute("SELECT id, metric_label FROM company_metrics").fetchone()
        assert row["metric_label"] == "revenue"
        res = di.apply_metrics([m], conn=conn, dry_run=False)
        assert (res.inserted, res.deleted) == (0, 0)
        after = conn.execute("SELECT id, metric_label FROM company_metrics").fetchone()
        assert (after["id"], after["metric_label"]) == (row["id"], "revenue")
        conn.close()

    def test_backfill_docstring_states_the_reversion(self):
        # the docstring must carry the warning so the next operator of the
        # script reads it before running a pass
        import inspect

        import helpers.maintenance.backfill_metric_labels as bfm

        doc = inspect.getdoc(bfm)
        assert doc is not None, "backfill_metric_labels module docstring missing"
        assert "REVERSION WARNING" in doc
        assert "stable_prefix_replace" in doc


class TestFrontmatterMemo:
    """S11 (sql_read_path_followups_2026_12_12): _load_frontmatter_path memoises
    the per-note parse by (path, mtime_ns, size), exact on the text."""

    TEXT = _note_with_fm("derive_insights.py/v1", "2026-08-16T00:00:00Z", [("Ed1", "2026-08-15")])

    def _path(self, tmp_path, text=TEXT):
        p = tmp_path / "Marico.md"
        p.write_text(text, encoding="utf-8")
        di._reset_gate_snapshot()
        return p

    def _counted(self, monkeypatch):
        calls = []
        real = di._load_frontmatter

        def spy(text):
            calls.append(text)
            return real(text)

        monkeypatch.setattr(di, "_load_frontmatter", spy)
        return calls

    def test_second_lookup_is_a_hit(self, tmp_path, monkeypatch):
        p = self._path(tmp_path)
        calls = self._counted(monkeypatch)
        text = p.read_text(encoding="utf-8")
        first = di._load_frontmatter_path(p, text)
        # a fresh, equal string object — the hit path compares content
        second = di._load_frontmatter_path(p, str(text))
        assert second is first
        assert len(calls) == 1

    def test_changed_text_reparses_even_on_an_untouched_stat(self, tmp_path, monkeypatch):
        # the stat key only narrows the lookup: equal stat + different text
        # (a write inside one mtime tick) must never serve the old parse
        p = self._path(tmp_path)
        calls = self._counted(monkeypatch)
        before = os.stat(p)
        before_text = p.read_text(encoding="utf-8")
        di._load_frontmatter_path(p, before_text)
        # same-length rewrite: the size half of the key holds too
        p.write_text(
            _note_with_fm("derive_insights.py/v2", "2026-08-16T00:00:00Z", [("Ed2", "2026-08-15")]),
            encoding="utf-8",
        )
        os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert os.stat(p).st_size == before.st_size
        assert os.stat(p).st_mtime_ns == before.st_mtime_ns
        got = di._load_frontmatter_path(p, p.read_text(encoding="utf-8"))
        assert got["generated"]["by"] == "derive_insights.py/v2"
        assert len(calls) == 2

    def test_new_stat_reparses(self, tmp_path, monkeypatch):
        p = self._path(tmp_path)
        calls = self._counted(monkeypatch)
        text = p.read_text(encoding="utf-8")
        di._load_frontmatter_path(p, text)
        os.utime(p, ns=(1, 1))
        di._load_frontmatter_path(p, text)
        assert len(calls) == 2

    def test_no_frontmatter_is_memoised_as_none(self, tmp_path, monkeypatch):
        p = self._path(tmp_path, "# No frontmatter\n")
        calls = self._counted(monkeypatch)
        assert di._load_frontmatter_path(p, "# No frontmatter\n") is None
        assert di._load_frontmatter_path(p, "# No frontmatter\n") is None
        assert len(calls) == 1

    def test_missing_path_falls_back_to_a_plain_parse(self, tmp_path, monkeypatch):
        di._reset_gate_snapshot()
        calls = self._counted(monkeypatch)
        got = di._load_frontmatter_path(tmp_path / "gone.md", self.TEXT)
        assert got["title"] == "Marico"
        assert len(calls) == 1

    def test_splice_never_mutates_the_memo_entry(self, tmp_path, monkeypatch):
        vault, index = _splice_vault(tmp_path, monkeypatch)
        p = self._path(
            tmp_path,
            _note_with_fm(
                "derive_insights.py/v1",
                "2026-08-16T00:00:00Z",
                [("My_Edition", "2026-08-15")],
                body="# Marico\n\n## The Chatter — My Edition\n",
            ),
        )
        text = p.read_text(encoding="utf-8")
        cached = di._load_frontmatter_path(p, text)
        assert di._splice_sources(text, index, vault, fm=cached)[1] is True
        # the splice assigned sources[] on its own copy
        assert [s["id"] for s in cached["sources"]] == ["My_Edition"]
        assert di._load_frontmatter_path(p, text) is cached

    def test_reset_clears_the_memo(self, tmp_path, monkeypatch):
        p = self._path(tmp_path)
        calls = self._counted(monkeypatch)
        di._load_frontmatter_path(p, p.read_text(encoding="utf-8"))
        di._reset_gate_snapshot()
        di._load_frontmatter_path(p, p.read_text(encoding="utf-8"))
        assert len(calls) == 2

    def test_metrics_from_db_duck_face_reads_positionally(self, tmp_path):
        pytest.importorskip("duckdb")
        from helpers.core.db import connect  # noqa: PLC0415

        dcon = connect(tmp_path / "metrics.duckdb")
        dcon.execute(
            "CREATE TABLE company_metrics(id INTEGER, entity TEXT, metric_label TEXT,"
            " value_raw TEXT, value_num DOUBLE, unit TEXT, period TEXT,"
            " as_of_edition TEXT, source_quote TEXT)"
        )
        dcon.execute(
            "INSERT INTO company_metrics VALUES (1,'MRF Ltd','Market Cap','50,000 Cr',"
            "500000.0,'Cr',NULL,'Q3 FY25','MRF is big')"
        )
        got = di._metrics_from_db(dcon, ["MRF Ltd"])
        (m,) = got["MRF Ltd"]
        assert (m.entity, m.metric_label, m.value_raw, m.value_num) == (
            "MRF Ltd",
            "Market Cap",
            "50,000 Cr",
            500000.0,
        )
        assert (m.unit, m.period, m.as_of_edition, m.source_quote) == (
            "Cr",
            None,
            "Q3 FY25",
            "MRF is big",
        )
