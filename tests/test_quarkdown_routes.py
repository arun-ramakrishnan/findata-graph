"""Quarkdown web serving (quarkdown_web_serving_group_dossiers S1/S2).

Hermetic Flask-client tests: seeded mini entities DB, tmp note + tmp
artifact root, fake PDF generator thread. No real quarkdown compile,
no live-store reads.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import app as appmod
from helpers.misc import quarkdown_export as qe
from tests.helpers import flask_test_client  # noqa: E402
from tests.schema import ENTITIES_4COL  # noqa: E402


@contextmanager
def _client(tmp_path: Path):
    db_path = tmp_path / "graph.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(ENTITIES_4COL)
    conn.execute(
        "INSERT INTO entities (name, entity_type, sector_classification, file_path) "
        "VALUES ('Alpha Steel', 'company', 'Metals', 'Alpha_Steel.md')"
    )
    conn.commit()
    conn.close()
    with flask_test_client(db_path, connect_fn=lambda: sqlite3.connect(str(db_path))) as client:
        yield client


@pytest.fixture
def pdf_env(tmp_path, monkeypatch):
    note = tmp_path / "Alpha_Steel.md"
    note.write_text("---\ntitle: Alpha Steel\n---\n# Alpha Steel\n\nBody.\n", encoding="utf-8")
    monkeypatch.setattr(appmod, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "_QUARKDOWN_OUT_ROOT", tmp_path / "out")
    return note


def test_entity_pdf_404_without_note(tmp_path, pdf_env):
    with _client(tmp_path) as client:
        r = client.get("/api/entity/Nope/Missing.md/pdf")
        assert r.status_code == 404


def test_entity_pdf_pending_then_ready(tmp_path, pdf_env, monkeypatch):
    def fake_generate(note, cache_dir, marker, digest):
        try:
            pdf_dir = cache_dir / "out" / "alpha-steel"
            pdf_dir.mkdir(parents=True, exist_ok=True)
            pdf = pdf_dir / "Alpha_Steel.pdf"
            pdf.write_bytes(b"%PDF-fake")
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(
                json.dumps(
                    {
                        "pdf": pdf.relative_to(cache_dir).as_posix(),
                        "hash": digest,
                        "out": str(pdf_dir),
                    }
                ),
                encoding="utf-8",
            )
        finally:
            with appmod._PDF_LOCK:
                appmod._PDF_INFLIGHT.discard(digest)

    monkeypatch.setattr(appmod, "_generate_company_pdf", fake_generate)
    with _client(tmp_path) as client:
        r = client.get("/api/entity/Alpha_Steel.md/pdf")
        assert r.status_code == 202
        assert r.get_json()["pending"] is True
        deadline = time.time() + 5
        ready = None
        while time.time() < deadline:
            ready = client.get("/api/entity/Alpha_Steel.md/pdf")
            if ready.status_code == 200:
                break
            time.sleep(0.02)
        assert ready is not None and ready.status_code == 200
        assert ready.data == b"%PDF-fake"
        assert ready.mimetype == "application/pdf"


def test_dossier_manifest_route(tmp_path, monkeypatch):
    fake = {
        "seed": "Reliance Industries",
        "ticker": "RELIANCE.NS",
        "counts": {"family": 67, "ownership": 260, "disclosed": 266},
        "members": [],
        "roster_only": [],
    }
    monkeypatch.setattr(
        qe, "resolve_group_members", lambda seed, **kw: {**fake, "depth": kw.get("max_depth")}
    )
    with _client(tmp_path) as client:
        r = client.get("/api/dossiers/RELIANCE.NS?depth=1")
        assert r.status_code == 200
        body = r.get_json()
        assert body["seed"] == "Reliance Industries"
        assert body["depth"] == 1
        assert body["counts"]["ownership"] == 260


def test_dossier_manifest_unresolved_seed_404(tmp_path, monkeypatch):
    def boom(seed, **kw):
        raise LookupError(seed)

    monkeypatch.setattr(qe, "resolve_group_members", boom)
    with _client(tmp_path) as client:
        r = client.get("/api/dossiers/NOPE")
        assert r.status_code == 404


def test_group_page_renders(tmp_path):
    with _client(tmp_path) as client:
        r = client.get("/group/RELIANCE.NS")
        assert r.status_code == 200
        assert "Group dossier" in r.get_data(as_text=True)


def test_docs_site_serves_compiled_tree(tmp_path, monkeypatch):
    site = tmp_path / "docs-site"
    site.mkdir()
    (site / "index.html").write_text("<html>docs home</html>", encoding="utf-8")
    sub = site / "guide"
    sub.mkdir()
    (sub / "intro.html").write_text("<html>intro</html>", encoding="utf-8")
    monkeypatch.setattr(appmod, "_DOCS_SITE_ROOT", site)
    with _client(tmp_path) as client:
        r = client.get("/docs-site/")
        assert r.status_code == 200
        assert "docs home" in r.get_data(as_text=True)
        r = client.get("/docs-site/guide/intro.html")
        assert r.status_code == 200
        assert "intro" in r.get_data(as_text=True)
        assert client.get("/docs-site/nope.html").status_code == 404


def test_docs_site_absent_is_json_404(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "_DOCS_SITE_ROOT", tmp_path / "missing-site")
    with _client(tmp_path) as client:
        r = client.get("/docs-site/")
        assert r.status_code == 404
        assert "docs-site missing" in r.get_json()["error"]
