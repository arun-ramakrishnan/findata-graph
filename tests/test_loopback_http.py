"""Loopback no-proxy urllib shim (new_areas_sweep_2026_12_10 S3).

Session envs inject http(s)_proxy / all_proxy WITHOUT no_proxy, so a plain
urlopen to a loopback sidecar traverses the proxy (health probes +31 ms
p50; a proxied health timeout can flip the sidecar selector to the
in-process model load). These tests pin the shim behaviourally: under a
hostile proxy env, urlopen_loopback still reaches a local server, and the
embedder clients route through it."""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from helpers.core import gemma_embedder as GE
from helpers.core import local_embedder as LE
from helpers.core.loopback_http import urlopen_loopback

# Captured at import (before any autouse fixture pins these modules down),
# mirroring test_local_embedder's real_available pattern.
real_sidecar_healthy = LE._sidecar_healthy
real_preflight = GE.preflight


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok", "data": [{"id": "test-model-768"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.do_GET()

    def log_message(self, format, *args):  # noqa: N802  (stdlib handler signature)
        pass


@pytest.fixture
def loopback_server(monkeypatch):
    """A real 127.0.0.1 server PLUS a hostile proxy env pointing at a
    black hole (nothing listens on :1) — a proxied request cannot succeed,
    so any green assertion here went direct."""
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    srv = HTTPServer(("127.0.0.1", 0), _Ok)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()


class TestShimBypassesProxy:
    def test_get_reaches_loopback_under_hostile_proxy(self, loopback_server):
        with urlopen_loopback(f"http://127.0.0.1:{loopback_server}/health", timeout=2) as r:
            assert json.load(r)["status"] == "ok"

    def test_post_reaches_loopback_under_hostile_proxy(self, loopback_server):
        req = urllib.request.Request(
            f"http://127.0.0.1:{loopback_server}/v1/embeddings",
            b"{}",
            {"Content-Type": "application/json"},
        )
        with urlopen_loopback(req, timeout=2) as r:
            assert json.load(r)["data"][0]["id"] == "test-model-768"


class TestEmbeddersRouteThroughShim:
    def test_granite_health_uses_shim(self, loopback_server, monkeypatch):
        seen = []

        def fake_urlopen(req, timeout):
            seen.append((getattr(req, "full_url", req), timeout))
            return urlopen_loopback(req, timeout=timeout)

        monkeypatch.setattr(LE, "_sidecar_healthy", real_sidecar_healthy)
        monkeypatch.setattr(LE, "urlopen_loopback", fake_urlopen)
        monkeypatch.setattr(LE, "_SIDECAR_PORT", loopback_server)
        assert LE._sidecar_healthy() is True
        assert seen and "127.0.0.1" in seen[0][0] and seen[0][1] == 0.5

    def test_gemma_preflight_uses_shim(self, loopback_server, monkeypatch):
        seen = []

        def fake_urlopen(req, timeout):
            seen.append(getattr(req, "full_url", req))
            return urlopen_loopback(req, timeout=timeout)

        monkeypatch.setattr(GE, "preflight", real_preflight)
        monkeypatch.setattr(GE, "urlopen_loopback", fake_urlopen)
        model_id = GE.preflight(port=loopback_server)
        assert "test-model-768" in model_id
        assert len(seen) == 2  # /health then /v1/models
