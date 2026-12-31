"""
Tests for helpers/maintenance/harvest_papers.py,
helpers/maintenance/rebuild_paper_search.py and helpers/misc/paper_query.py.
Hermetic: tmp archive + sidecar, fake embedder, no network.
"""

import json

import pytest

from helpers.maintenance import harvest_papers as hp
from helpers.maintenance import rebuild_paper_search as rps
from helpers.misc import paper_query


pytestmark = [pytest.mark.integration]

_ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2506.06962v3</id>
    <title>AR-RAG: Autoregressive Retrieval Augmentation</title>
    <summary>We introduce retrieval augmentation for image generation.</summary>
    <published>2025-06-14T00:40:34Z</published>
    <author><name>A. Author</name></author>
    <author><name>B. Author</name></author>
  </entry>
</feed>
"""

_OPENALEX = {
    "results": [
        {
            "id": "https://openalex.org/W4389519118",
            "display_name": "Active Retrieval Augmented Generation",
            "doi": "https://doi.org/10.18653/v1/2023.emnlp-main.495",
            "publication_year": 2023,
            "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/12345"},
            "authorships": [{"author": {"display_name": "C. Author"}}],
            "primary_location": {
                "landing_page_url": "https://example.org/paper",
                "source": {"display_name": "EMNLP"},
            },
            "abstract_inverted_index": {"Retrieval": [0], "helps": [1], "generation": [2]},
        }
    ]
}


def _rec(work_id: str, title: str, abstract: str, **extra) -> dict:
    rec = {
        "work_id": work_id,
        "title": title,
        "abstract": abstract,
        "authors": ["A. Author"],
        "venue": "arXiv",
        "year": 2025,
        "doi": None,
        "arxiv_id": None,
        "pmid": None,
        "openalex_id": None,
        "url": f"https://example.org/{work_id}",
        "source": "arxiv",
        "fetched_at": "2026-12-31T00:00:00+00:00",
    }
    rec.update(extra)
    return rec


def _fake_vec(text: str) -> list[float]:
    low = text.lower()
    if "cache" in low:
        return [1.0, 0.0, 0.0, 0.0]
    if "graph" in low:
        return [0.0, 1.0, 0.0, 0.0]
    return [0.0, 0.0, 1.0, 0.0]


@pytest.fixture
def fake_embed(monkeypatch):
    monkeypatch.setattr(rps, "resolve_paper_embedder", lambda: (_fake_vec, 4, "fake-4"))
    monkeypatch.setattr(rps, "query_embedder", lambda model=None: (_fake_vec, 4))


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    archive = tmp_path / "literature"
    db = tmp_path / "papers.duckdb"
    monkeypatch.setattr(rps, "LITERATURE_DIR", archive)
    monkeypatch.setattr(rps, "PAPER_DB", db)
    hp.write_archive(
        [
            _rec(
                "arxiv:2506.06962",
                "Retrieval Cache",
                "cache warming for retrieval",
                arxiv_id="2506.06962",
            ),
            _rec(
                "arxiv:2506.00001",
                "Graph Kernels",
                "graph kernels for spectral clustering",
                arxiv_id="2506.00001",
            ),
        ],
        archive,
    )
    return archive, db


def test_parse_arxiv_extracts_fields():
    recs = hp.parse_arxiv(_ARXIV_XML)
    assert len(recs) == 1
    r = recs[0]
    assert r["work_id"] == "arxiv:2506.06962"
    assert r["title"].startswith("AR-RAG")
    assert r["authors"] == ["A. Author", "B. Author"]
    assert r["year"] == 2025


def test_parse_openalex_extracts_abstract_and_ids():
    recs = hp.parse_openalex(_OPENALEX)
    assert len(recs) == 1
    r = recs[0]
    assert r["work_id"] == "doi:10.18653/v1/2023.emnlp-main.495"
    assert r["abstract"] == "Retrieval helps generation"
    assert r["pmid"] == "12345"
    assert r["venue"] == "EMNLP"


def test_harvest_writes_archive_without_network(tmp_path):
    recs = hp.harvest(
        "arxiv",
        "retrieval",
        limit=1,
        out_dir=tmp_path,
        fetch_text=lambda url: _ARXIV_XML,
    )
    assert len(recs) == 1
    files = list((tmp_path / "arxiv").glob("*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text())["work_id"] == "arxiv:2506.06962"


def test_harvest_by_id_arxiv_and_doi(tmp_path):
    recs = hp.harvest_by_id("arxiv", "2506.06962", tmp_path, fetch_text=lambda url: _ARXIV_XML)
    assert recs[0]["work_id"] == "arxiv:2506.06962"
    recs = hp.harvest_by_id(
        "doi",
        "10.18653/v1/2023.emnlp-main.495",
        tmp_path,
        fetch_text=lambda url: json.dumps(_OPENALEX["results"][0]),
    )
    assert recs[0]["work_id"] == "doi:10.18653/v1/2023.emnlp-main.495"


def test_rebuild_check_then_apply_then_fresh(seeded, fake_embed):
    _archive, db = seeded
    before = rps.rebuild(db, write=False)
    assert before["index_stale"] is True
    applied = rps.rebuild(db)
    assert applied["index_stale"] is False
    assert applied["total_papers"] == 2
    after = rps.rebuild(db, write=False)
    assert after["index_stale"] is False


def test_rebuild_is_offline_and_stale_detects_archive_change(seeded, fake_embed, monkeypatch):
    archive, db = seeded
    rps.rebuild(db)
    monkeypatch.setattr(
        hp,
        "get_text",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network forbidden")),
    )
    rps.rebuild(db)
    hp.write_archive(
        [_rec("arxiv:2506.00002", "New Paper", "new abstract", arxiv_id="2506.00002")], archive
    )
    assert rps.rebuild(db, write=False)["index_stale"] is True


def test_search_papers_hybrid_and_bm25(seeded, fake_embed):
    _archive, db = seeded
    rps.rebuild(db)
    con = rps.connect_paper_db(db, read_only=True)
    try:
        out = rps.search_papers(con, "cache", limit=5)
        assert out["mode"] == "hybrid"
        assert out["results"][0]["work_id"] == "arxiv:2506.06962"
        assert "<mark>" in out["results"][0]["snippet"]
        bm = rps.search_papers(con, "graph", limit=5, hybrid=False)
        assert bm["mode"] == "bm25"
        assert [r["work_id"] for r in bm["results"]] == ["arxiv:2506.00001"]
        assert rps.search_papers(con, "zzz_never_matches", limit=5, hybrid=False)["results"] == []
    finally:
        con.close()


def test_query_cli_json_and_missing_index(seeded, fake_embed, capsys):
    _archive, db = seeded
    rps.rebuild(db)
    rc = paper_query.main(["cache", "--db", str(db), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["work_id"] == "arxiv:2506.06962"
    assert payload["mode"] == "hybrid"


def test_query_cli_missing_index_hint(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "missing.duckdb"
    monkeypatch.setattr(rps, "PAPER_DB", missing)
    rc = paper_query.main(["cache", "--db", str(missing)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "harvest_papers.py" in err and "rebuild_paper_search.py" in err


def test_master_query_papers_leg(seeded, fake_embed):
    from helpers.misc import master_query as mq

    _archive, db = seeded
    rps.rebuild(db)
    hits, status = mq._run_papers("cache", 5)
    assert "hits" in status
    assert hits[0].path == "paper:arxiv:2506.06962"
    assert hits[0].lane == "papers"
