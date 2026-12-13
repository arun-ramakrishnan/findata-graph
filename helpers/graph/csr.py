#!/usr/bin/env python3
"""CSR substrate — vault_scaling Phase B-A (build-early, gated promotion).

Frozen binary layout (vault_scaling.md §5 B-A):
    csr_offsets.bin    (N+1 × int32 LE)   row offsets into neighbors
    csr_neighbors.bin  (M × int32 LE)     neighbor ids, both directions,
                                          each row's slice sorted ascending
    csr_names.json     (N names, sorted = deterministic ids)
    csr_manifest.json  {schema_version, nodes, directed_rows, edges,
                         checksum, generation, built_at}

Determinism: node ids are the SORTED endpoint names (scipy_bridge
720e38ff discipline); neighbors sorted ascending per row; checksum
covers both binaries — two builds over the same edge set are
byte-identical (the manifest's built_at is the only differing byte).

Staleness: the manifest carries the SQLite ``db_meta.generation`` at
build time; :func:`load` compares it against the live generation and
reports ``fresh=False`` on drift — callers fall back to the DuckDB path
loudly, never silently (vault_scaling fallback doctrine). This module
is structure-only: edge labels/weights/as-of stay on the DuckDB path
until a filtered workload proves hot (B-A non-goal).

Caching: :func:`try_shortest_path` memoises the derived substrate (mmaps,
names, name -> id) per (out_dir, live generation). The generation is
re-read on every call and is the cache key, so the gate above is
unchanged — drift misses the cache and falls back exactly as before
(:func:`clear_cache` drops it explicitly for tests and post-rebuild
callers).

Int32 holds while N, M < 2³¹ (live: N=22,054, M=114,782; the recorded
growth path past that is shard-by-node-range, never a silent widen).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

import numpy as np

SCHEMA_VERSION = 1
log = logging.getLogger(__name__)

DEFAULT_OUT_DIR = Path(__file__).resolve().parents[2] / "memory" / "csr"

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from helpers.core import jsonio  # noqa: E402  (orjson parse cutover; dumps stay stdlib per db_scaling_tuning §6.3 criteria)
from helpers.core.db_engine import research_store_connect  # noqa: E402  # needs the shim above; S6 cutover: the research store routes by the engine selector (sibling redirect gated to the research store)
from helpers.graph.edge_projection import pairs  # noqa: E402  # needs the shim above

# Module-side substrate cache, keyed on (out_dir, live SQLite generation).
# The lane used to re-parse csr_names.json and rebuild the 22k-entry
# name -> id map on EVERY call (~7.2 ms measured), which erased the whole
# point of the fast path: end-to-end was 9.15 ms vs 11.6 ms SQL (1.27x),
# not the 0.08-0.26 ms kernel-vs-SQL figure the commit advertised.
#
# Freshness is NOT cached: the live db_meta.generation is re-read on every
# call and is the cache key, so a rebuild lands on a different key and the
# stale entry is never served (drift -> fresh=False -> SQL fallback, the
# same loud fallback doctrine the manifest gate already enforces). Only the
# derived artefacts (mmaps + names + pos) are memoised.
# The lane's heal proof (_restamp) reads the research store; the store
# resolves through the selector-aware door (wire-served included).
_DEFAULT_RESEARCH_DB = _PROJECT_ROOT / "memory" / "research.duckdb"

_CACHE: dict[
    tuple[str, str | None],
    tuple[dict, np.ndarray, np.ndarray, list[str], dict[str, int]],
] = {}
_CACHE_MAX = 4


def clear_cache() -> None:
    """Drop the memoised substrate (tests, and any post-rebuild caller)."""
    _CACHE.clear()


def _read_edges(db_path: str | Path) -> list[tuple[str, str]]:
    con = research_store_connect(db_path, read_only=True, row_factory=None)
    try:
        # edge_projection: the retired part_of/has_company pair is projected
        # back out of the canonical sector hyperedges (2026-10-19), so the
        # CSR substrate keeps sector hops (and sector-only companies).
        return pairs(con)
    finally:
        con.close()


def _live_generation(db_path: str | Path) -> str | None:
    con = research_store_connect(db_path, read_only=True, row_factory=None)
    try:
        row = con.execute("SELECT value FROM db_meta WHERE key='generation'").fetchone()
        return None if row is None else str(row[0])
    except Exception:  # noqa: BLE001  # pre-migration db -> no generation
        return None
    finally:
        con.close()


def build(db_path: str | Path, out_dir: str | Path = DEFAULT_OUT_DIR) -> dict:
    """Build the CSR bins + manifest from ``graph_edges``; idempotent.

    Deterministic: sorted node ids, sorted neighbor slices, fixed dtypes.
    Returns the manifest dict that was written.
    """
    names, offsets_bin, neighbors_bin, checksum, n_edges, generation = _substrate(db_path)
    clear_cache()  # the bins below are rewritten under any live memmap
    manifest = _manifest(
        nodes=len(names),
        directed_rows=len(neighbors_bin) // 4,
        edges=n_edges,
        checksum=checksum,
        generation=generation,
    )
    _write(out_dir, names, offsets_bin, neighbors_bin, manifest, rewrite_bins=True)
    return manifest


def _substrate(db_path: str | Path) -> tuple[list[str], bytes, bytes, str, int, str | None]:
    """The deterministic substrate in memory: ``(names, offsets_bin,
    neighbors_bin, checksum, n_edges, live generation)``. Shared by
    :func:`build` and :func:`_restamp` so both hash the same bytes."""
    edges = _read_edges(db_path)
    names = sorted({s for s, _ in edges} | {t for _, t in edges})
    pos = {n: i for i, n in enumerate(names)}
    n = len(names)
    r = np.fromiter((pos[s] for s, _ in edges), dtype=np.int64, count=len(edges))
    c = np.fromiter((pos[t] for _, t in edges), dtype=np.int64, count=len(edges))
    both_r = np.concatenate([r, c])
    both_c = np.concatenate([c, r])
    order = np.lexsort((both_c, both_r))  # row-major, neighbors ascending
    both_r, both_c = both_r[order], both_c[order]
    offsets = np.zeros(n + 1, dtype=np.int32)
    np.add.at(offsets, both_r + 1, 1)
    np.cumsum(offsets, out=offsets)
    offsets_bin = offsets.tobytes()
    neighbors_bin = both_c.astype(np.int32).tobytes()
    checksum = hashlib.sha256(offsets_bin + neighbors_bin).hexdigest()
    generation = _live_generation(db_path)
    return names, offsets_bin, neighbors_bin, checksum, len(edges), generation


def _manifest(
    *, nodes: int, directed_rows: int, edges: int, checksum: str, generation: str | None
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "nodes": nodes,
        "directed_rows": directed_rows,
        "edges": edges,
        "checksum": checksum,
        "generation": generation,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _write(
    out: str | Path,
    names: list[str],
    offsets_bin: bytes,
    neighbors_bin: bytes,
    manifest: dict,
    *,
    rewrite_bins: bool,
) -> None:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    # S4/M1 (range review): stage to tmp + os.replace. In-place truncate+write
    # under a live memmap reader risks SIGBUS, and a kill mid-write left torn
    # bins that the serving path (which never verified) happily served. The
    # manifest goes LAST as the commit point: a crash mid-swap leaves new bins
    # + old manifest, which the now-default checksum in load() detects.
    stage: list[tuple[Path, Path, bytes]] = [
        *(
            [
                (out / "csr_offsets.bin", out / ".csr_offsets.bin.tmp", offsets_bin),
                (out / "csr_neighbors.bin", out / ".csr_neighbors.bin.tmp", neighbors_bin),
                (
                    out / "csr_names.json",
                    out / ".csr_names.json.tmp",
                    json.dumps(names, ensure_ascii=False).encode("utf-8"),
                ),
            ]
            if rewrite_bins
            else []
        ),
        (
            out / "csr_manifest.json",
            out / ".csr_manifest.json.tmp",
            (json.dumps(manifest, indent=1) + "\n").encode("utf-8"),
        ),
    ]
    for _dest, tpath, payload in stage:
        tpath.write_bytes(payload)
    for dest, tpath, _payload in stage:
        os.replace(tpath, dest)


def load(
    out_dir: str | Path = DEFAULT_OUT_DIR,
    *,
    db_path: str | Path | None = None,
    verify_checksum: bool = True,
) -> tuple[dict, np.ndarray, np.ndarray, list[str], bool]:
    """Load the CSR (mmap) + manifest; report freshness.

    Returns ``(manifest, offsets, neighbors, names, fresh)``. ``fresh``
    is False when the manifest is missing/corrupt, the checksum fails
    (verified BY DEFAULT since range-review S4: the serving lane passes
    no flag, and a swap interrupted between bin replaces leaves new bins
    + old manifest that must never read as fresh), or the live SQLite
    generation has drifted past the manifest's — callers fall back to
    the DuckDB path on ``not fresh`` and say so.
    """
    out = Path(out_dir)
    try:
        manifest = jsonio.loads((out / "csr_manifest.json").read_text())
        offsets = np.memmap(out / "csr_offsets.bin", dtype=np.int32, mode="r")
        neighbors = np.memmap(out / "csr_neighbors.bin", dtype=np.int32, mode="r")
        names = jsonio.loads((out / "csr_names.json").read_text())
    except OSError, jsonio.JSONDecodeError:
        return {}, np.array([]), np.array([]), [], False
    if verify_checksum:
        digest = hashlib.sha256(
            (out / "csr_offsets.bin").read_bytes() + (out / "csr_neighbors.bin").read_bytes()
        ).hexdigest()
        if digest != manifest.get("checksum"):
            return manifest, offsets, neighbors, names, False
    fresh = True
    if db_path is not None:
        live = _live_generation(db_path)
        fresh = live is not None and live == manifest.get("generation")
    return manifest, offsets, neighbors, names, fresh


def _claim_parents(
    frontier: list[int],
    offsets: np.ndarray,
    neighbors: np.ndarray,
    parent: np.ndarray,
) -> dict[int, int]:
    """MIN-claimant discovery for one BFS level (see ``bfs_path``).

    Each newly discovered node claims the MINIMUM discoverer id in this
    level — the recorded vault_scaling B-B rule; first-claim order was
    retracted. Collecting the whole level's claims BEFORE any is written
    to ``parent`` is what makes the outcome depend only on the parent
    tree rather than on scan order.
    """
    claims: dict[int, int] = {}
    # Vectorised (2026-12-13): one gather for the whole level. The
    # per-element loop paid a memmap scalar read per incidence -- 364,618
    # of them to exhaust the live component (~220 ms wall), while this
    # reads each slice once (~ms). Same rule: among unvisited targets the
    # minimum discoverer wins, independent of frontier order.
    f = np.asarray(frontier, dtype=np.int64)
    lo = np.asarray(offsets[f], dtype=np.int64)
    lens = np.asarray(offsets[f + 1], dtype=np.int64) - lo
    total = int(lens.sum())
    if total == 0:
        return claims
    starts = np.repeat(lo, lens)
    within = np.arange(total, dtype=np.int64) - np.repeat(
        np.concatenate(([0], np.cumsum(lens)[:-1])), lens
    )
    v_all = np.asarray(neighbors[starts + within], dtype=np.int64)
    u_all = np.repeat(f, lens)
    unvisited = parent[v_all] == -1
    v_all, u_all = v_all[unvisited], u_all[unvisited]
    if v_all.size == 0:
        return claims
    order = np.lexsort((u_all, v_all))
    v_all, u_all = v_all[order], u_all[order]
    first = np.empty(v_all.size, dtype=bool)
    first[0] = True
    if v_all.size > 1:
        first[1:] = v_all[1:] != v_all[:-1]
    claims = dict(zip(v_all[first].tolist(), u_all[first].tolist(), strict=True))
    return claims


def _walk_to_src(parent: np.ndarray, node: int, src: int) -> list[int]:
    """Predecessor walk from ``node`` back to ``src``, then reversed."""
    path = [node]
    while path[-1] != src:
        path.append(int(parent[path[-1]]))
    path.reverse()
    return path


def bfs_path(
    offsets: np.ndarray,
    neighbors: np.ndarray,
    src: int,
    dst: int,
    max_hops: int | None = None,
) -> list[int] | None:
    """Reference level-BFS over the CSR (parity oracle for the Mojo lane).

    Returns the node-id path ``[src, ..., dst]`` or None when unreachable
    (or farther than ``max_hops``). The per-level parent rule
    (MIN-claimant) lives in :func:`_claim_parents`; the path therefore
    depends only on the parent tree, making the engine lanes (Python
    top-down, Mojo bottom-up) exactly parity-equal. Deterministic run to
    run: neighbor scans are ascending-sorted.
    """
    n = len(offsets) - 1
    if not (0 <= src < n and 0 <= dst < n):
        return None
    if src == dst:
        return [src]
    parent = np.full(n, -1, dtype=np.int64)
    parent[src] = src
    frontier = [src]
    level = 0
    while frontier and (max_hops is None or level < max_hops):
        claims = _claim_parents(frontier, offsets, neighbors, parent)
        if not claims:
            return None
        if dst in claims:
            parent[dst] = claims[dst]
            return _walk_to_src(parent, dst, src)
        for v, u in claims.items():
            parent[v] = u
        frontier = sorted(claims)
        level += 1
    return None


def _hit_fresh(manifest: dict, db_path: str | Path | None, live_gen: str | None) -> bool:
    """Cache-hit freshness: mirror load()'s rule exactly. With no db_path
    there is no generation to compare, so the manifest check is skipped
    (the DuckDB _build_meta gate in try_shortest_path still applies).
    Deriving this differently from the miss path silently degraded every
    warm call to the SQL fallback while the cold call used the lane."""
    if db_path is None:
        return True
    return live_gen is not None and live_gen == manifest.get("generation")


def _cache_lookup(
    cache_key: tuple[str, str | None],
    out: Path,
    db_path: str | Path | None,
    live_gen: str | None,
) -> tuple[dict, np.ndarray, np.ndarray, list[str], dict[str, int]] | None:
    """Cache hit or load, with pos derived and the entry stored on a fresh
    miss. Returns None when the substrate is stale or empty — the caller
    falls back to the SQL path. A stale HIT must not reload: it returns
    None directly, the same single-load semantics as the pre-split body."""
    cached = _CACHE.get(cache_key)
    if cached is not None:
        manifest, offsets, neighbors, names, pos = cached
        if not _hit_fresh(manifest, db_path, live_gen):
            return None
        return manifest, offsets, neighbors, names, pos
    manifest, offsets, neighbors, names, fresh = load(out, db_path=db_path)
    pos: dict[str, int] = {}
    if fresh and names:
        pos = {n: i for i, n in enumerate(names)}
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[cache_key] = (manifest, offsets, neighbors, names, pos)
    if not fresh or not names:
        return None
    return manifest, offsets, neighbors, names, pos


_STALE_ANNOUNCED: set[tuple[str, str | None]] = set()


def _announce_stale(cache_key: tuple[str, str | None], generation: str | None) -> None:
    """Say so, once per (out_dir, generation): the module docstring promises
    a LOUD fallback and the lane used to go quiet for a whole day."""
    if cache_key in _STALE_ANNOUNCED:
        return
    _STALE_ANNOUNCED.add(cache_key)
    log.warning(
        "csr lane: substrate STALE (manifest gen=%s) -- SQL fallback on every unfiltered "
        "shortest path; run make csr-rebuild",
        generation,
    )


def _connection_generation(duckdb_con) -> str | None:
    """The graph cache's own ``_build_meta.generation`` -- the only store
    key available on the production call shape (``db_path=None``)."""
    try:
        row = duckdb_con.execute(
            "SELECT value FROM _build_meta WHERE key = 'generation'"
        ).fetchone()
    except Exception:  # noqa: BLE001  # tmp-fixture con -> no key, no heal
        return None
    return None if row is None else str(row[0])


def _generation_ok(duckdb_con, manifest: dict) -> bool:
    """The DuckDB-side safety gate: this connection must have been built
    from the same edge set the CSR manifest was."""
    try:
        row = duckdb_con.execute(
            "SELECT value FROM _build_meta WHERE key = 'generation'"
        ).fetchone()
    except Exception:  # noqa: BLE001  # cold/odd con -> SQL path
        return False
    if row is None or str(row[0]) != str(manifest.get("generation")):
        return False
    return True


# One restamp attempt and one stale notice per (out_dir, target generation):
# the proof reads the whole edge set (~0.4 s live), so a substrate that
# stays stale must not pay it on every call, and the log must not flood.
_RESTAMP_TRIED: set[tuple[str, str | None]] = set()


def _restamp(out: Path, db_path: str | Path, generation: str | None) -> bool:
    """Re-key the manifest to ``generation`` when the edge set is provably
    unchanged; True when the manifest was rewritten.

    Why (2026-12-13): freshness is keyed on the store-wide
    ``db_meta.generation``, but the substrate is a function of the edge
    set only. A company-embedding refresh (``embeddings.py`` B4 bump)
    moved 1145758 -> 1145759 without touching one edge and stranded the
    lane on the SQL BFS (~55 ms/hop vs ~10 ms) until someone ran
    ``make csr-rebuild``. The checksum covers offsets + neighbors, which
    are a pure function of the endpoint names and edge multiset, so an
    equal checksum is an equal substrate and only the key needs moving.

    Proof chain, all three or no write: the bins on disk still hash to
    the manifest's checksum (not torn); the live edge set hashes to the
    same checksum (no edge changed); the live generation is still the
    target (the store did not move again under the read). A racing full
    rebuild interleaves to new bins + this manifest, which ``load``
    rejects on the checksum -- stale again, never wrong -- and the next
    call re-proves it.
    """
    key = (str(out), generation)
    if key in _RESTAMP_TRIED:
        return False
    _RESTAMP_TRIED.add(key)
    try:
        manifest = jsonio.loads((out / "csr_manifest.json").read_text())
        disk = manifest.get("checksum")
        if disk is None or manifest.get("schema_version") != SCHEMA_VERSION:
            return False
        bins = (out / "csr_offsets.bin").read_bytes() + (out / "csr_neighbors.bin").read_bytes()
        if hashlib.sha256(bins).hexdigest() != disk:
            return False
        _names, _ob, _nb, checksum, n_edges, live = _substrate(db_path)
        if checksum != disk or live != generation:
            return False
        clear_cache()  # the memoised entry still carries the old key
        _write(
            out,
            [],
            b"",
            b"",
            _manifest(
                nodes=manifest["nodes"],
                directed_rows=manifest["directed_rows"],
                edges=n_edges,
                checksum=checksum,
                generation=generation,
            ),
            rewrite_bins=False,
        )
    except Exception:  # noqa: BLE001  # advisory lane; the SQL fallback never blocks
        return False
    log.warning(
        "csr lane: generation moved %s -> %s with an UNCHANGED edge set -- manifest restamped "
        "(no rebuild needed); make csr-check is green again",
        manifest.get("generation"),
        generation,
    )
    return True


def try_shortest_path(
    duckdb_con,
    src: str,
    dst: str,
    max_hops: int = 5,
    out_dir: str | Path = DEFAULT_OUT_DIR,
    db_path: str | Path | None = None,
) -> tuple[list[tuple[str, int]] | None, bool]:
    """CSR lane for ``query.shortest_path`` — unfiltered queries only.

    Safety gate: the lane activates only when the DuckDB connection's own
    ``_build_meta.generation`` matches the CSR manifest's generation —
    i.e. this connection was built from the same edge set the CSR was.
    A tmp-fixture connection (or any other store) fails the match and
    the caller falls back to the SQL path, so tests and cross-store calls
    can never read another graph's CSR.

    Returns ``(result, fresh)``: ``result`` is the
    ``[(name, hop_index)]`` path (or None = unreachable within hops),
    ``fresh`` False means "lane did not apply" — fall back to SQL.
    """
    out = Path(out_dir)
    # Freshness is re-read every call and is the cache key (see _CACHE), so
    # a rebuild lands on a fresh key and the stale substrate is never served.
    live_gen = _live_generation(db_path) if db_path is not None else None
    cache_key = (str(out), live_gen)
    # The one store key available on each call shape: the live generation
    # when a db_path was given, else the connection's own _build_meta value.
    target = live_gen if live_gen is not None else _connection_generation(duckdb_con)
    entry: tuple[dict, np.ndarray, np.ndarray, list[str], dict[str, int]] | None = None
    for attempt in range(2):
        entry = _cache_lookup(cache_key, out, db_path, live_gen)
        if entry is not None and _generation_ok(duckdb_con, entry[0]):
            break
        # Stranded by a non-edge writer: heal when the edge set is provably
        # unchanged (see _restamp), else fall back once per generation.
        # A memoised entry is dropped on the way out -- nothing stays keyed
        # on a generation this connection cannot vouch for.
        _CACHE.pop(cache_key, None)
        if attempt or target is None or not _restamp(out, db_path or _DEFAULT_RESEARCH_DB, target):
            _announce_stale(cache_key, entry[0].get("generation") if entry else target)
            return None, False
    assert entry is not None  # noqa: S101  # cache-hit narrowing invariant (type refinement)
    manifest, offsets, neighbors, names, pos = entry
    if src == dst:
        # CSR universe is edge ENDPOINTS, so a known-but-edgeless entity is
        # absent from ``pos`` and would read as "unreachable". The SQL path
        # pins src == dst -> [(src, 0)] for any name known to v_node, so
        # resolve it there first and match the contract (csr_lane_remediation
        # S3; the old comment here claimed SQL parity that did not hold).
        known = duckdb_con.execute("SELECT 1 FROM v_node WHERE name = ?", [src]).fetchone()
        return ([(src, 0)], True) if known is not None else (None, True)
    if src not in pos or dst not in pos:
        # edge-endpoint universe: a name with no edges cannot lie on any
        # path — genuinely unreachable, exactly what the SQL BFS returns.
        return None, True
    path = bfs_path(offsets, neighbors, pos[src], pos[dst], max_hops=max_hops)
    if path is None:
        return None, True
    return [(names[i], hop) for hop, i in enumerate(path)], True


def _verify_existing(args) -> int:
    """Truthful verification of the artifacts already on disk (range review M2).

    Checksum + live generation of what EXISTS, with the failure mode
    named; exit 1 on any mismatch. Never builds.
    """
    out = Path(args.out)
    manifest, _off, _nbr, _names, fresh = load(out, db_path=args.db, verify_checksum=True)
    if not manifest:
        print(f"verify: FAIL — artifacts missing or corrupt at {out}")
        return 1
    digest = hashlib.sha256(
        (out / "csr_offsets.bin").read_bytes() + (out / "csr_neighbors.bin").read_bytes()
    ).hexdigest()
    if digest != manifest.get("checksum"):
        print("verify: FAIL — checksum mismatch (torn or corrupted bins)")
        return 1
    if not fresh:
        live = _live_generation(args.db)
        print(f"verify: FAIL — stale (manifest gen={manifest.get('generation')} live gen={live})")
        return 1
    print(f"verify: checksum OK, fresh (gen={manifest.get('generation')})")
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Build the CSR substrate (vault_scaling B-A)")
    ap.add_argument("--db", default="memory/research.duckdb")
    ap.add_argument("--out", default=str(DEFAULT_OUT_DIR))
    ap.add_argument(
        "--verify",
        action="store_true",
        help="verify EXISTING artifacts (checksum + generation); exit 1 on mismatch — never builds",
    )
    ap.add_argument("--check", action="store_true", help="report freshness; exit 1 if stale")
    args = ap.parse_args(argv)
    if args.check:
        out = Path(args.out)
        try:
            manifest = jsonio.loads((out / "csr_manifest.json").read_text())
        except OSError, jsonio.JSONDecodeError:
            print(f"CSR: manifest missing or corrupt at {out}")
            return 1
        live = _live_generation(args.db)
        if live is None or str(manifest.get("generation")) != str(live):
            print(f"CSR: stale — manifest gen={manifest.get('generation')} live gen={live}")
            return 1
        print(f"CSR: fresh (gen={live})")
        return 0
    if args.verify:
        # S4/M2 (range review): verify EXISTING state — the old
        # build-then-load was tautological (it verified the artifacts it
        # had just written and its success message was unconditional,
        # so the verify leg could never fail).
        return _verify_existing(args)
    t0 = time.perf_counter()
    manifest = build(args.db, args.out)
    t1 = time.perf_counter()
    print(
        f"CSR: nodes={manifest['nodes']:,} directed_rows={manifest['directed_rows']:,} "
        f"edges={manifest['edges']:,} generation={manifest['generation']} "
        f"build={t1 - t0:.2f}s -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
