"""POST /api/graph/refresh is a write endpoint: it must refuse foreign origins.

The endpoint rebuilds the graph cache (drops + recreates materialised
tables). It carries no auth and the Flask host defaults to 127.0.0.1, but a
browser page on any origin can fire a cross-site POST at
http://127.0.0.1:5200/api/graph/refresh (simple-request CSRF: no preflight,
no readable response needed). The route therefore rejects a request whose
Origin (or Referer fallback) is not this app's own origin, while leaving
same-origin/curl-style callers (no Origin header) unchanged.
"""

from __future__ import annotations

import pytest

FOREIGN = "https://evil.example"


@pytest.fixture
def refresh_spy(monkeypatch):
    """Replace the rebuild with a spy so the guard is tested, not the rebuild."""
    import app as A

    calls = []

    def _fake_rebuild(*a, **k):
        calls.append((a, k))

    monkeypatch.setattr("helpers.graph.query.rebuild", _fake_rebuild)
    monkeypatch.setattr(A, "_reset_graph_connection", lambda: None)
    return calls


def _post(client, **headers):
    return client.post("/api/graph/refresh", headers=headers)


def test_foreign_origin_post_is_refused(bare_client, refresh_spy):
    r = _post(bare_client, Origin=FOREIGN)
    assert r.status_code == 403
    assert refresh_spy == []


def test_foreign_referer_post_is_refused(bare_client, refresh_spy):
    r = _post(bare_client, Referer=f"{FOREIGN}/page")
    assert r.status_code == 403
    assert refresh_spy == []


def test_no_origin_caller_is_allowed(bare_client, refresh_spy):
    """curl / CLI callers send no Origin; they keep working."""
    r = _post(bare_client)
    assert r.status_code != 403
    assert len(refresh_spy) == 1


def test_same_origin_post_is_allowed(bare_client, refresh_spy):
    # the test client's Host is "localhost", so that is the app's own origin
    r = _post(bare_client, Origin="http://localhost")
    assert r.status_code != 403
    assert len(refresh_spy) == 1
