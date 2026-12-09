#!/usr/bin/env python3
"""No-proxy urllib plumbing for loopback llama-server traffic
(new_areas_sweep_2026_12_10 S3).

Session environments inject http(s)_proxy / all_proxy WITHOUT no_proxy
(observed 2026-12-10: the harness env carries 127.0.0.1:18789), so plain
urllib calls to the loopback sidecars traverse the proxy: health probes
pick up latency (p50 75→106 ms measured) and a proxied health timeout can
flip the sidecar selector to the in-process model load (+~335 MiB on the
master_query parent; 3/10 sampled runs on 2026-12-10, 0/30 after this
fix). One shipped precedent already guards this
way — ``teleocr_engine.py`` ``_LOOPBACK_OPENER``; this module is the
shared pattern for the embedder/health clients.

Only loopback hosts belong here; anything routable off-box must keep the
system proxy semantics. :func:`urlopen_loopback` enforces that contract:
a non-loopback target raises ``ValueError`` instead of being fetched
without the proxy.
"""

from __future__ import annotations

import urllib.parse
import urllib.request

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _target_host(req) -> str:
    """Extract the host (without port) from a URL or Request object."""
    if isinstance(req, str):
        parsed = urllib.parse.urlsplit(req)
        host = parsed.hostname
    else:
        # urllib.request.Request (or anything exposing .full_url / .host)
        url = getattr(req, "full_url", None) or getattr(req, "get_full_url", lambda: None)()
        if url is not None:
            host = urllib.parse.urlsplit(url).hostname
        else:
            host = getattr(req, "host", None)
            if isinstance(host, str) and ":" in host:
                host = host.rsplit(":", 1)[0]
    if host is None:
        raise ValueError("urlopen_loopback: could not determine target host")
    return host.lower().strip("[]")


def urlopen_loopback(req, timeout):
    """urlopen() that never consults proxy env — loopback URLs only.

    Raises ``ValueError`` when ``req`` does not target a loopback host, so
    the no-proxy opener can never be used to bypass proxy semantics for
    routable destinations.
    """
    host = _target_host(req)
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"urlopen_loopback refuses non-loopback host {host!r}; "
            "use urllib.request.urlopen for routable destinations"
        )
    return _LOOPBACK_OPENER.open(req, timeout=timeout)
