"""Hermetic tests for the edition pair-presence + newsletter completeness
check (edition_pair_check — overlap_duplicates_and_pair_presence S2/S3).

No live store, no Reports/ read, no PDF parsing: loaders monkeypatched,
file-name resolution tested as pure functions (house convention).
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import pytest  # noqa: E402

import helpers.research.edition_pair_check as ep  # noqa: E402

EDITIONS = {
    "edition:Eternal Swiggy IHCL": {"Eternal", "Swiggy", "IHCL"},
    "edition:HDFC Groww Havells": {"HDFC", "Groww", "Havells", "Yes Bank"},
    "edition:Milky Mist Bluestone": {"Milky Mist Dairy Food", "Bluestone"},
}


def test_pair_editions_finds_container():
    hits = ep.pair_editions(["HDFC", "Yes Bank"], EDITIONS)
    assert hits == ["edition:HDFC Groww Havells"]


def test_pair_editions_absent_returns_empty():
    assert ep.pair_editions(["HDFC", "Swiggy"], EDITIONS) == []
    assert ep.pair_editions([], EDITIONS) == []


def test_missing_entities_flags_unknown():
    assert ep.missing_entities(["HDFC", "Nope Corp"], EDITIONS) == ["Nope Corp"]
    assert ep.missing_entities(["HDFC"], EDITIONS) == []


def test_parse_pdf_tokens_drops_digits():
    assert ep.parse_pdf_tokens("KEI_Ind_Cochin_Ship") == ["KEI", "Ind", "Cochin", "Ship"]
    assert ep.parse_pdf_tokens("RBI_2026_3M_Blue") == [
        "RBI",
        "3M",
        "Blue",
    ]  # '3M' alphanumeric, kept; '2026' dropped


def test_resolve_token_tiers():
    names = ["Yes Bank", "HDFC Bank", "Shiprocket"]
    assert ep.resolve_token("shiprocket", names) == {
        "token": "shiprocket",
        "status": "exact",
        "entity": "Shiprocket",
    }
    got = ep.resolve_token("HDFC", names)
    assert got["status"] == "substring" and got["entity"] == "HDFC Bank"
    amb = ep.resolve_token("Bank", names)
    assert amb["status"] == "ambiguous" and len(amb["candidates"]) == 2
    assert ep.resolve_token("Zzz", names) == {"token": "Zzz", "status": "unresolved"}


def test_pdf_verdict_label_match_tier0():
    """Tier 0: the stem names an edition verbatim (norm-key equal) ->
    processed without token heuristics (measured live 2026-11-30:
    31/32 Reports/ PDFs resolve this way)."""
    v = ep.pdf_verdict("Eternal_Swiggy_IHCL", EDITIONS)
    assert v["verdict"] == "processed"
    assert v["matched_by"] == "label"
    assert v["editions"] == ["edition:Eternal Swiggy IHCL"]


def test_pdf_verdict_token_path_processed_and_unprocessed():
    ed = {
        "edition:Yes Bank Colgate": {"Yes Bank", "Colgate"},
        "edition:Nokia Corp Notes": {"Nokia Corp"},
    }
    v = ep.pdf_verdict("Colgate_Yes_Bank", ed)  # reordered stem: no label match
    assert v["verdict"] == "processed" and "matched_by" not in v
    v2 = ep.pdf_verdict("Yes_Bank_Nokia", ed)
    assert v2["verdict"] == "unprocessed"


def test_pdf_verdict_ambiguous_token_is_unresolvable():
    ed = {
        "edition:Yes Bank Colgate": {"Yes Bank", "Colgate"},
        "edition:HDFC Bank Thing": {"HDFC Bank", "Thing"},
    }
    v = ep.pdf_verdict("Bank_Colgate", ed)
    assert v["verdict"] == "unresolvable"
    assert v["resolutions"][0]["status"] == "ambiguous"


def test_cli_entities_present_and_absent(capsys, monkeypatch):
    monkeypatch.setattr(ep, "load_editions", lambda: EDITIONS)
    assert ep._cli(["--entities", "HDFC,Yes Bank"]) == 0
    assert "edition:HDFC Groww Havells" in capsys.readouterr().out
    assert ep._cli(["--entities", "HDFC,Swiggy"]) == 1
    assert "no edition pairs" in capsys.readouterr().out


def test_cli_pairs_file_round_trip(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ep, "load_editions", lambda: EDITIONS)
    pf = tmp_path / "pairs.csv"
    pf.write_text("entity1,entity2\nHDFC,Yes Bank\nHDFC,Swiggy\n", encoding="utf-8")
    rc = ep._cli(["--pairs-file", str(pf)])
    assert rc == 1  # one ABSENT row
    out = capsys.readouterr().out
    assert "PAIRED" in out and "ABSENT" in out


def test_cli_completeness_tmp_reports(tmp_path, capsys, monkeypatch):
    """--completeness over a tmp reports dir (fake .pdf stems — no PDF
    parsing, no live store)."""
    monkeypatch.setattr(ep, "load_editions", lambda: EDITIONS)
    reports = tmp_path / "Reports"
    reports.mkdir()
    (reports / "Eternal_Swiggy_IHCL.pdf").touch()  # tier-0 label match
    (reports / "Nokia_Colgate.pdf").touch()  # token path: Nokia unresolved -> unresolvable
    rc = ep._cli(["--completeness", "--reports-dir", str(reports)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "1/2 processed" in out
    assert "Eternal_Swiggy_IHCL: processed" in out
    assert "Nokia_Colgate: unresolvable" in out


def test_cli_completeness_missing_dir(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ep, "load_editions", lambda: EDITIONS)
    assert ep._cli(["--completeness", "--reports-dir", str(tmp_path / "nope")]) == 2


def test_cli_requires_a_mode():
    with pytest.raises(SystemExit):
        ep._cli([])
