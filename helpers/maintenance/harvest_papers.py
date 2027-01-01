#!/usr/bin/env python3
"""Harvest paper metadata into the local literature archive (arXiv / OpenAlex).

This is the ONLY network-writing entry point of the literature grounding
surface.  It stores one normalized JSON file per work under
``memory/data/literature/<source>/<source_id>.json``; the search sidecar is
rebuilt offline from that archive by ``rebuild_paper_search.py``.

Usage:
    python3 helpers/maintenance/harvest_papers.py --source arxiv \
        --query 'retrieval augmented generation' --limit 5
    python3 helpers/maintenance/harvest_papers.py --source openalex \
        --query 'retrieval augmented generation' --limit 5
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

LITERATURE_DIR = _REPO_ROOT / "memory" / "data" / "literature"
USER_AGENT = "findata-graph/1.0 (local literature grounding; paper harvest)"
DEFAULT_TIMEOUT = 30
DEFAULT_RETRIES = 3

_WS = re.compile(r"\s+")
_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")


def _clean(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _request(url: str, *, timeout: int = DEFAULT_TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def get_text(url: str, *, timeout: int = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES) -> str:
    """Fetch a text URL with a small bounded retry ladder (network only)."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            return _request(url, timeout=timeout).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001  # network failure -> retry, then surface
            last = exc
            if attempt + 1 < retries:
                time.sleep(2**attempt)
    raise RuntimeError(f"fetch failed after {retries} attempts: {url}: {last}")


def get_json(url: str, *, timeout: int = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES):
    return json.loads(get_text(url, timeout=timeout, retries=retries))


def _arxiv_versionless(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id.strip())


def parse_arxiv(xml_text: str) -> list[dict]:
    """Parse an arXiv Atom API response into normalized work records."""
    root = ET.fromstring(xml_text)  # noqa: S314  # arXiv Atom API is trusted fetch-side (keyless GET); defusedxml absent
    out: list[dict] = []
    for entry in root.findall(f"{_ATOM}entry"):
        raw_url = _clean(entry.findtext(f"{_ATOM}id") or "")
        m = re.search(r"arxiv\.org/abs/([^/?#]+)", raw_url)
        arxiv_full = m.group(1) if m else raw_url.rsplit("/", 1)[-1]
        arxiv_id = _arxiv_versionless(arxiv_full)
        if not arxiv_id:
            continue
        title = _clean(entry.findtext(f"{_ATOM}title"))
        abstract = _clean(entry.findtext(f"{_ATOM}summary"))
        authors = [
            _clean(a.findtext(f"{_ATOM}name"))
            for a in entry.findall(f"{_ATOM}author")
            if _clean(a.findtext(f"{_ATOM}name"))
        ]
        published = _clean(entry.findtext(f"{_ATOM}published"))
        doi = _clean(entry.findtext(f"{_ARXIV}doi"))
        out.append(
            {
                "work_id": f"arxiv:{arxiv_id}",
                "title": title,
                "abstract": abstract,
                "authors": authors,
                "venue": "arXiv",
                "year": int(published[:4]) if published[:4].isdigit() else None,
                "doi": doi or None,
                "arxiv_id": arxiv_id,
                "pmid": None,
                "openalex_id": None,
                "url": raw_url or f"https://arxiv.org/abs/{arxiv_id}",
                "source": "arxiv",
                "fetched_at": _now(),
            }
        )
    return out


def _openalex_abstract(inverted: dict | None) -> str:
    if not inverted:
        return ""
    positions: list[tuple[int, str]] = []
    for word, indexes in inverted.items():
        for idx in indexes or []:
            positions.append((int(idx), word))
    positions.sort()
    return _clean(" ".join(word for _i, word in positions))


def _strip_url_id(value: str | None, prefix: str) -> str | None:
    if not value:
        return None
    value = value.strip()
    if value.lower().startswith(prefix):
        value = value[len(prefix) :]
    return value.strip("/") or None


def parse_openalex(payload: dict) -> list[dict]:
    """Parse an OpenAlex ``/works`` response into normalized work records."""
    out: list[dict] = []
    for r in payload.get("results") or []:
        openalex_full = _strip_url_id(r.get("id"), "https://openalex.org/")
        openalex_id = openalex_full or None
        doi = _strip_url_id(r.get("doi"), "https://doi.org/")
        ids = r.get("ids") or {}
        pmid = _strip_url_id(ids.get("pmid"), "https://pubmed.ncbi.nlm.nih.gov/")
        title = _clean(r.get("display_name") or r.get("title"))
        if not title:
            continue
        if doi:
            work_id = f"doi:{doi.lower()}"
        elif openalex_id:
            work_id = f"openalex:{openalex_id}"
        else:
            continue
        authors = [
            _clean(((a or {}).get("author") or {}).get("display_name"))
            for a in (r.get("authorships") or [])
        ]
        authors = [a for a in authors if a]
        primary = (r.get("primary_location") or {}).get("source") or {}
        url = (
            (r.get("primary_location") or {}).get("landing_page_url")
            or r.get("id")
            or f"https://openalex.org/{openalex_id or ''}"
        )
        out.append(
            {
                "work_id": work_id,
                "title": title,
                "abstract": _openalex_abstract(r.get("abstract_inverted_index")),
                "authors": authors,
                "venue": _clean(primary.get("display_name")),
                "year": r.get("publication_year"),
                "doi": doi,
                "arxiv_id": None,
                "pmid": pmid,
                "openalex_id": openalex_id,
                "url": url,
                "source": "openalex",
                "fetched_at": _now(),
            }
        )
    return out


def arxiv_url(query: str, limit: int) -> str:
    q = urllib.parse.quote(query)
    return (
        f"https://export.arxiv.org/api/query?search_query=all:{q}&start=0&max_results={int(limit)}"
    )


def openalex_url(query: str, limit: int) -> str:
    params = {"search": query, "per-page": str(int(limit))}
    mailto = os.environ.get("OPENALEX_MAILTO", "").strip()
    api_key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if mailto:
        params["mailto"] = mailto
    if api_key:
        params["api_key"] = api_key
    return "https://api.openalex.org/works?" + urllib.parse.urlencode(params)


def archive_filename(record: dict) -> str:
    ident = record.get("work_id", "unknown").split(":", 1)[-1]
    safe = _SAFE_ID.sub("_", ident).strip("._") or "unknown"
    return f"{safe}.json"


def arxiv_id_url(arxiv_id: str) -> str:
    return "https://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(arxiv_id)


def openalex_id_url(kind: str, ref_id: str) -> str:
    if kind == "doi":
        return "https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(
            ref_id, safe="/:;()._-"
        )
    return f"https://api.openalex.org/works/{kind}:" + urllib.parse.quote(ref_id, safe="")


def harvest_by_id(
    kind: str,
    ref_id: str,
    out_dir: Path | None = None,
    *,
    fetch_text=None,
) -> list[dict]:
    """Fetch one identifier (arxiv / doi / pmid) via keyless APIs."""
    fetch = fetch_text or get_text
    kind = (kind or "").strip().lower()
    ref_id = (ref_id or "").strip()
    if kind == "arxiv":
        recs = parse_arxiv(fetch(arxiv_id_url(ref_id)))
    elif kind in ("doi", "pmid"):
        payload = json.loads(fetch(openalex_id_url(kind, ref_id)))
        recs = parse_openalex({"results": [payload]})
    else:
        raise ValueError(f"unknown paper reference kind {kind!r}")
    write_archive(recs, out_dir)
    return recs


def unresolved_paper_refs(db_path: Path | None = None) -> list[tuple[str, str]]:
    """Distinct unresolved (ref_kind, ref_id) rows from run_memory."""
    from helpers.maintenance import rebuild_run_memory as rrm

    path = Path(db_path) if db_path is not None else rrm.RUN_MEMORY_DB
    if not path.exists():
        return []
    try:
        con = rrm.connect_run_memory_db(path, read_only=True)
    except Exception:  # noqa: S110
        return []
    try:
        return [
            (str(k), str(i))
            for k, i in con.execute(
                "SELECT DISTINCT ref_kind, ref_id FROM convo_paper_refs "
                "WHERE work_id IS NULL ORDER BY ref_kind, ref_id"
            ).fetchall()
        ]
    except Exception:  # noqa: S110
        return []
    finally:
        con.close()


def write_archive(records: list[dict], out_dir: Path | None = None) -> list[Path]:
    """Write one normalized JSON per work; returns written paths."""
    root = Path(out_dir) if out_dir is not None else LITERATURE_DIR
    written: list[Path] = []
    for rec in records:
        source = rec.get("source") or "unknown"
        target = root / source / archive_filename(rec)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        written.append(target)
    return written


def harvest(
    source: str,
    query: str,
    limit: int = 5,
    out_dir: Path | None = None,
    *,
    fetch_text=None,
) -> list[dict]:
    """Fetch and archive records for one source/query."""
    fetch = fetch_text or get_text
    source = (source or "").strip().lower()
    if source == "arxiv":
        records = parse_arxiv(fetch(arxiv_url(query, limit)))
    elif source == "openalex":
        records = parse_openalex(json.loads(fetch(openalex_url(query, limit))))
    else:
        raise ValueError(f"unknown paper source {source!r} (known: arxiv, openalex)")
    records = records[:limit]
    write_archive(records, out_dir)
    return records


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--source", default="arxiv", choices=("arxiv", "openalex"))
    p.add_argument("--query", default=None, help="search query (required unless --resolve)")
    p.add_argument("--limit", type=int, default=5, help="records to fetch (default 5)")
    p.add_argument("--out", default=None, help="archive directory (default memory/data/literature)")
    p.add_argument(
        "--resolve",
        action="store_true",
        help="fetch unresolved paper ids recorded in memory/run_memory.duckdb",
    )
    p.add_argument("--run-memory-db", default=None, help="run_memory path for --resolve")
    args = p.parse_args(argv)
    if args.limit < 1:
        p.error("--limit must be >= 1")
    out_dir = Path(args.out) if args.out else None
    if args.resolve:
        refs = unresolved_paper_refs(Path(args.run_memory_db) if args.run_memory_db else None)
        if not refs:
            print("no unresolved paper references")
            return 0
        failed = 0
        for kind, ref_id in refs:
            try:
                recs = harvest_by_id(kind, ref_id, out_dir)
            except Exception as exc:  # noqa: BLE001  # CLI boundary: one bad id must not stop the sweep
                failed += 1
                print(f"ERROR: {kind}:{ref_id}: {exc}", file=sys.stderr)
                continue
            for rec in recs:
                print(f"{rec['work_id']}  {rec.get('year') or ''}  {rec.get('title')}")
        print(f"resolved {len(refs) - failed}/{len(refs)} reference id(s)")
        return 0 if failed == 0 else 1
    if not args.query:
        p.error("--query is required unless --resolve is given")
    try:
        records = harvest(args.source, args.query, args.limit, out_dir)
    except Exception as exc:  # noqa: BLE001  # CLI boundary
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for rec in records:
        print(f"{rec['work_id']}  {rec.get('year') or ''}  {rec.get('title')}")
    print(f"wrote {len(records)} record(s) to {args.out or LITERATURE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
