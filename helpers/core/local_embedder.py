#!/usr/bin/env python3
"""
Local semantic embedder: bge-small-en-v1.5 via llama.cpp, offline (2026-08-20).

Single source of embedding truth for the three vector surfaces that used to
run on deterministic SHA-256 pseudo-embeddings (see
doc/improvements/archive/database/local_embeddings.md):

- ``helpers/graph/embeddings.py``        — company_embeddings table (index side)
- ``helpers/maintenance/rebuild_note_search.py`` — note_search hybrid ranking
- ``helpers/core/get_tickers.py``        — vss_match entity resolution (query side)

WHY ONE MODULE: bge-small-en-v1.5 is ASYMMETRIC — retrieval queries must
carry an instruction prefix, documents must NOT. An index row embedded with
``embed_document`` is only comparable against a query embedded with
``embed_query``; getting this backwards anywhere silently degrades cosine
scores. Keeping both functions (and the prefix constant) here means the rule
lives in exactly one place and the prefix asymmetry is unit-tested.

Model artifact: ``models/granite-embedding-97M-multilingual-r2-Q8_0.gguf``
(~115MB, gitignored, sha256-pinned below). Fetch once with:

    mkdir -p models && curl -L -o models/granite-embedding-97M-multilingual-r2-Q8_0.gguf \\
        "<MODEL_URL>"

(the bge-small artifact/URL/hash live on below as the documented rollback
constants — the swap note at the artifact pin records why)

No network at index or query time, ever — the only fetch is the manual
download above; ``available()`` verifies the file hash before use.

Callers must gate on ``available()`` (best-effort pattern: a missing model
must never break ``make maint``); the ``embed_*`` functions raise
RuntimeError when the backend is absent so the failure is loud where the
caller chose not to gate.

Sidecar runtime (granite_sidecar_selector, revived 2026-10-08): with the
shared granite llama-server up (``make granite-server``, :8733), embeds
prefer it — one process holds the weights, consumers are loopback HTTP
clients — and the in-process path above remains the failsafe: the
``GRANITE_EMBEDDER=auto|sidecar|process`` selector (default ``auto``)
degrades to this module's local model on ANY sidecar failure, never a
refusal. ``available()`` stays in-process-only, so no surface gains a
hard server dependency.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import sys
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Standalone entry point (python helpers/core/local_embedder.py): resolve the
# repo root BEFORE the helpers.* imports below — they crash from any other cwd.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core import model_hash_memo  # noqa: E402
from helpers.core.loopback_http import urlopen_loopback  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]

# --- Artifact pin -----------------------------------------------------------
# granite-embedding-97m-r2 SWAP (embed_full_reembed S6, user decision
# 2026-09-06): mykor Q8_0 GGUF of IBM granite-embedding-97m-multilingual-r2.
# Won the sectioned deep-content probe 14/15 vs bge's 11/15 at identical
# endpoint latency (27/27 search held; p50 121ms both) — full program in
# doc/improvements/archive/database/embed_full_reembed.md. Accepted costs:
# docs 15/18 (bge 18/18), neighbors 3/10 (bge 5/10).
# ROLLBACK = bge-small: restore the previous constants (CompendiumLabs
# bge-small-en-v1.5-q8_0.gguf, sha ec38e8da…c2f514, QUERY_PREFIX
# "Represent this sentence for searching relevant passages: ", _N_CTX
# 512) + rebuild — every bge vector remains in the (text, model)-keyed
# shared cache, so rollback re-embeds nothing.
MODEL_ID = "granite-embedding-97m-r2"
MODEL_FILE = "granite-embedding-97M-multilingual-r2-Q8_0.gguf"
MODEL_PATH = _REPO_ROOT / "models" / MODEL_FILE
MODEL_SHA256 = "25155b89638e501ac33495fa278d551d7545e1e2f62722a499bba1f064c080f2"
MODEL_URL = (
    "https://huggingface.co/mykor/granite-embedding-97m-multilingual-r2-GGUF/"
    f"resolve/main/{MODEL_FILE}"
)

# granite-embedding-97m-r2: 384 dims — same as bge-small and the live
# company_embeddings table, so the swap is schema-transparent (SQLite
# CHECK, DuckDB FLOAT[] cast, and the snapshot parquet shape unchanged).
DIM = 384

# granite-embedding is SYMMETRIC: no instruction prefix on either side
# (empty string = raw text, the tested shape throughout the A/B program).
QUERY_PREFIX = ""

# granite n_ctx_train = 32768; we run 2048 — the tested shape, covering
# ~90%+ of section bases whole (with the rebuild's 8000-char cap). 32k
# stays a non-goal: quadratic encoder attention on CPU and mean-pooling
# over huge windows lose to more sections (measured, proposal §3.3).
_N_CTX = 2048

# Parallel cold-embed pool (parallel_cold_embed proposal, 2026-08-29).
# Measured on this 4C/4T box: llama.cpp per-doc forwards gain nothing from
# in-process threads (1T == 4T) or sequence packing, but N spawn workers
# each pinned to a distinct core scale ~3.7x (unpinned pools COLLAPSE
# ~24x — ggml-internal; pinning sidesteps it). Pool is spawned only for
# miss-heavy batches; warm cycles (0 misses) never reach it.
_DEFAULT_POOL_WORKERS = 4
_POOL_MIN_TEXTS = 8  # below this the spawn overhead beats the speedup
_SIDECAR_BATCH_CHUNK = 8  # texts per /v1/embeddings request on the batch path

# --- Sidecar runtime (granite_sidecar_selector, revived 2026-10-08) ---------
# One shared granite llama-server (the unified vendored binary, third leg,
# `make granite-server`) can carry every embed workload: one process holds
# the weights (~212 MB RSS measured) and each consumer is a thin loopback
# HTTP client. FAILSAFE-FIRST (operator ruling): GRANITE_EMBEDDER selects
#   auto    (default) probe per call — sidecar when healthy, in-process on
#           ANY failure (down, hung, bad shape, mid-batch death); a surface
#           that works today cannot regress because the server is missing.
#   sidecar hard dependency — failures raise loudly (tests, benchmarks).
#   process never touch the network (today's behavior, escape hatch).
# No demotion guard: the model label is identical across runtimes, so
# stamps and cached (text, model) keys stay valid; cross-runtime vectors
# are near-identity (cos 0.99984 precedent) and retrieval-irrelevant.
_SIDECAR_HOST = os.environ.get("GRANITE_SIDECAR_HOST", "127.0.0.1")
_SIDECAR_PORT = int(os.environ.get("GRANITE_SIDECAR_PORT", "8733"))


def _sidecar_mode() -> str:
    """Resolve GRANITE_EMBEDDER; unknown values degrade to auto (fail-safe)."""
    mode = os.environ.get("GRANITE_EMBEDDER", "auto").strip().lower()
    return mode if mode in ("auto", "sidecar", "process") else "auto"


def _sidecar_healthy() -> bool:
    """Loopback /health probe. Sub-ms when up, immediate refused when down;
    the 0.5s timeout only bounds a hung server (auto then fails safe)."""
    try:
        with urlopen_loopback(  # loopback, host from env — never via proxy (S3)
            f"http://{_SIDECAR_HOST}:{_SIDECAR_PORT}/health", timeout=0.5
        ) as r:
            return json.load(r).get("status") == "ok"
    except Exception:
        return False


def _sidecar_vec(text: str) -> list[float]:
    """One sidecar forward, UNNORMALIZED — mirrors _encode's contract so
    both runtimes share the _normalize call sites byte-for-byte."""
    body = json.dumps({"input": text}).encode()
    req = urllib.request.Request(  # noqa: S310 — loopback, host from env
        f"http://{_SIDECAR_HOST}:{_SIDECAR_PORT}/v1/embeddings",
        body,
        {"Content-Type": "application/json"},
    )
    with urlopen_loopback(req, timeout=120) as r:  # loopback, host from env — never via proxy (S3)
        vec = json.load(r)["data"][0]["embedding"]
    if len(vec) != DIM:
        raise RuntimeError(
            f"granite sidecar returned {len(vec)} dims, expected {DIM} — wrong model on port?"
        )
    return vec


def _sidecar_vecs(texts: list[str]) -> list[list[float]]:
    """One sidecar batch forward, UNNORMALIZED — mirrors _sidecar_vec's
    contract so both runtimes share the _normalize call sites. Unlike the
    in-process Llama multi-input decode (which accumulates every text into
    one decode), the llama-server /v1/embeddings endpoint returns one
    embedding per input; measured 5.94/s batch-of-8 vs 3.46/s serial on
    medium sections (1.72x)."""
    body = json.dumps({"input": texts}).encode()
    req = urllib.request.Request(  # noqa: S310 — loopback, host from env
        f"http://{_SIDECAR_HOST}:{_SIDECAR_PORT}/v1/embeddings",
        body,
        {"Content-Type": "application/json"},
    )
    with urlopen_loopback(req, timeout=120) as r:  # loopback, host from env — never via proxy (S3)
        rows = json.load(r)["data"]
    if len(rows) != len(texts):
        raise RuntimeError(
            f"granite sidecar returned {len(rows)} embeddings for "
            f"{len(texts)} inputs — count mismatch"
        )
    out = []
    for row in rows:
        vec = row["embedding"]
        if len(vec) != DIM:
            raise RuntimeError(
                f"granite sidecar returned {len(vec)} dims, expected {DIM} — wrong model on port?"
            )
        out.append(vec)
    return out


def _sidecar_ready_for(mode: str) -> bool:
    """True when the embed path may use the sidecar in this mode."""
    if mode == "process":
        return False
    healthy = _sidecar_healthy()
    if mode == "sidecar" and not healthy:
        raise RuntimeError(
            f"GRANITE_EMBEDDER=sidecar but no granite llama-server on "
            f"{_SIDECAR_HOST}:{_SIDECAR_PORT} (start it with `make granite-server`)"
        )
    return healthy


# Load-once cache. _verified guards the (one-off, ~0.8s) sha256 check so
# repeated available() calls don't re-hash the 115MB file per process; the
# stat-signature memo (model_hash_memo, S1) also skips the FIRST process
# hash while the artifact is unchanged since its last verification.
_MODEL = None
_verified = False

# Serializes model init AND every create_embedding forward (2026-10-06:
# master_query fans its in-process legs out over threads, and two threads
# entering Llama() together killed the process — silent exit 0, no
# traceback. llama-cpp-python wraps each load in suppress_stdout_stderr,
# which dup2s process-global fds 1/2; interleaved save/restore leaves
# stdout pointing at /dev/null, so all later output vanishes. The Llama
# object itself is not documented thread-safe either, so forwards queue
# here too — never nested, plain Lock is enough).
_EMBED_LOCK = threading.Lock()


def _shutdown_model() -> None:
    """Close the llama.cpp handle during interpreter exit, while llama_cpp
    is still importable. Its destructor intermittently crashes
    ("'NoneType' object is not callable" in free_model) under pytest when
    module globals are cleared before the model is freed."""
    global _MODEL
    model, _MODEL = _MODEL, None
    if model is not None:
        try:
            model.close()
        except Exception:  # noqa: S110  # exit-time best effort
            pass


atexit.register(_shutdown_model)


def _hashes_ok() -> bool:
    global _verified
    if _verified:
        return True
    if model_hash_memo.stat_matches(MODEL_PATH, MODEL_SHA256):  # S1: an
        _verified = True  # unmoved artifact skips even the first per-process hash
        return True
    h = hashlib.sha256()
    with open(MODEL_PATH, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != MODEL_SHA256:
        raise RuntimeError(
            f"{MODEL_PATH} sha256 mismatch: expected {MODEL_SHA256}, got "
            f"{h.hexdigest()} — re-download via the command in the module docstring."
        )
    model_hash_memo.remember(MODEL_PATH, MODEL_SHA256)  # S1
    _verified = True
    return True


def available() -> bool:
    """True when the llama-cpp backend imports AND the pinned model file is
    present with the pinned hash. Never raises — callers use this to gate
    between the real embedder and the pseudo fallback."""
    try:
        import llama_cpp  # noqa: F401  # availability probe only

        return MODEL_PATH.is_file() and _hashes_ok()
    except Exception:
        return False


def _get_model(n_threads: int | None = None):
    """Lazy model singleton. ``n_threads=1`` is the pool-worker shape:
    per-doc forwards are sync-bound past 1 thread (bench 2026-08-29);
    the default (None) keeps llama.cpp's own thread choice for
    single-text/query callers. Double-checked locking: concurrent first
    touches queue on _EMBED_LOCK instead of racing two Llama() inits
    (see _EMBED_LOCK — the race silently eats the process's stdout).

    A CACHED handle is re-gated on available() before it is served. That is
    a coherence rule, not a test convenience: available() is the single gate
    every caller uses to choose between this embedder and the pseudo
    fallback, so a warm singleton must never outlive a False answer. Before
    2026-10-27 the cached path returned the Llama without consulting the
    gate at all, which let the conftest hermetic pin (available -> False for
    every unit test) be bypassed by any earlier live-embedding test —
    suite re-ordering then reddened test_embed_refuses_when_unavailable
    (seen 2026-10-07; pending_improvs row 22). Steady-state cost is one
    stat(): _hashes_ok short-circuits on _verified, so the pinned GGUF is
    never re-hashed here."""
    global _MODEL
    if _MODEL is not None:
        if not available():
            raise RuntimeError(
                f"local embedder unavailable: {MODEL_ID} backend or model file "
                "missing (gate on available() or see local_embedder docstring)"
            )
        return _MODEL
    with _EMBED_LOCK:
        if _MODEL is None:
            if not available():
                raise RuntimeError(
                    f"local embedder unavailable: {MODEL_ID} backend or model file "
                    "missing (gate on available() or see local_embedder docstring)"
                )
            from llama_cpp import Llama

            kwargs: dict = {}
            if n_threads is not None:
                kwargs["n_threads"] = n_threads
            _MODEL = Llama(
                model_path=str(MODEL_PATH),
                embedding=True,
                n_ctx=_N_CTX,
                verbose=False,
                **kwargs,
            )
    return _MODEL


def _encode(model, text: str) -> list[float]:
    """One embedding forward, serialized on _EMBED_LOCK (Llama objects are
    not thread-safe; concurrent forwards from the search fan-out are the
    other half of the 2026-10-06 silent-death report)."""
    with _EMBED_LOCK:
        return model.create_embedding(input=[text])["data"][0]["embedding"]


def _normalize(vec: list[float]) -> list[float]:
    """L2 normalise (unit vectors so cosine == dot in every consumer).
    Shared by every embed path so batch/parallel/serial vectors are
    byte-identical. Zero vector raises — same contract as _embed."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        raise RuntimeError("embedder returned a zero vector")
    return [x / norm for x in vec]


def _embed_process(text: str) -> list[float]:
    """In-process embed: the always-works fallback and `process` mode."""
    model = _get_model()
    vec = _encode(model, text)
    return _normalize(vec)


def _embed(text: str) -> list[float]:
    """Raw embed + L2 normalise, sidecar-first with the failsafe (auto):
    any sidecar failure — down, hung, bad shape, mid-flight death — lands
    on the in-process path, so a missing server can never regress a
    surface that works today. Empty input raises — callers decide fallback."""
    if not text or not text.strip():
        raise ValueError("cannot embed empty text")
    mode = _sidecar_mode()
    if _sidecar_ready_for(mode):
        try:
            return _normalize(_sidecar_vec(text))
        except Exception:
            if mode == "sidecar":
                raise
    return _embed_process(text)


def embed_document(text: str) -> list[float]:
    """Embed an INDEX-side text (company note, FTS doc). No prefix."""
    return _embed(text)


def embed_query(text: str) -> list[float]:
    """Embed a QUERY-side text (search string, Yahoo longName). Carries the
    BGE retrieval prefix — the asymmetry with embed_document is what makes
    bge retrieval work; do not bypass this function at query sites."""
    return _embed(QUERY_PREFIX + text)


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Batch embed_document (index-side bulk refresh).

    PER-TEXT calls (embed_full_reembed S1, 2026-09-06): llama.cpp's
    multi-input create_embedding accumulates every text into ONE decode,
    so heterogeneous section lengths pay near-worst-case compute per
    text — measured 2.74/s batch vs 12.31/s per-text on section texts
    (4.5x). Order and contract unchanged; vectors differ from the old
    batch call by <=1.3e-3 per component (decode-shape numerics — the
    same scale the Q8<->F16 probe settled as ~2 orders below eval
    resolution, so cached batch-era and fresh per-text vectors mix
    fine). The pool path's workers were already per-text.

    SIDECAR BATCHING (2026-12-01): the llama-server /v1/embeddings
    endpoint accepts a list and returns one embedding per input, so the
    sidecar path sends fixed chunks of _SIDECAR_BATCH_CHUNK texts per
    request. The single-shot probe (one HTTP round trip) measured
    1.7x on medium sections, but end-to-end embed_documents through
    the normal sidecar path shows no consistent gain over per-text
    (medium 0.97x, short 1.07x, long 0.92x in the 3-rep matrix) —
    llama-server serializes batch forwards through its single slot
    anyway, so the win is one round trip, not compute. Kept anyway:
    chunks halve the request count, vectors stay equivalent (worst
    per-component diff vs per-text ~2.5e-3, the same decode-shape
    scale as the in-process batch), and a bad chunk falls back to
    per-text sidecar/in-process without failing the batch. In-process
    path stays per-text as before.
    """
    if not texts:
        return []
    mode = _sidecar_mode()
    if _sidecar_ready_for(mode):
        out = []
        for start in range(0, len(texts), _SIDECAR_BATCH_CHUNK):
            chunk = texts[start : start + _SIDECAR_BATCH_CHUNK]
            try:
                raws = _sidecar_vecs(chunk)
            except Exception:
                if mode == "sidecar":
                    raise
                raws = []
                for text in chunk:
                    try:
                        vec = _sidecar_vec(text)
                    except Exception:
                        vec = _encode(_get_model(), text)  # auto failsafe mid-batch
                    raws.append(vec)
            out.extend(_normalize(vec) if any(vec) else vec for vec in raws)
        return out
    model = _get_model()
    out = []
    for text in texts:
        vec = _encode(model, text)
        out.append(_normalize(vec) if any(vec) else vec)
    return out


def _pool_workers(n_texts: int, workers: int | None) -> int:
    """Resolve worker count: 0 = in-process (no pool spawn).

    EMBED_POOL_WORKERS env is the operator knob (0/1 disables); the count
    is clamped to the text count and gated on _POOL_MIN_TEXTS — spawning
    4 workers for 3 docs pays spawn+model-load for nothing.
    """
    if workers is None:
        try:
            workers = int(os.environ.get("EMBED_POOL_WORKERS", _DEFAULT_POOL_WORKERS))
        except ValueError:
            workers = _DEFAULT_POOL_WORKERS
    if workers <= 1 or n_texts < _POOL_MIN_TEXTS:
        return 0
    return max(2, min(workers, n_texts))


def _pool_init(core_queue) -> None:
    """Spawn-worker initializer: claim a distinct core, pin, load model.

    Pin BEFORE the Llama() load — affinity applies to threads created
    after the call, so pinning post-init leaves the compute thread
    floating (bench 2026-08-29: pinned pool 3.7x; unpinned collapses).
    n_threads=1: per-doc forwards are sync-bound past one thread.
    """
    core = core_queue.get()
    try:
        os.sched_setaffinity(0, {core % (os.cpu_count() or 1)})
    except OSError:
        pass  # restricted env: float (still correct, just slower)
    _get_model(n_threads=1)


def _pool_embed_chunk(arg: tuple[int, list[str]]) -> tuple[int, list[list[float]]]:
    """Embed one contiguous chunk; returns (start_index, vectors)."""
    start, texts = arg
    model = _get_model(n_threads=1)
    out = []
    for text in texts:
        vec = model.create_embedding(input=[text])["data"][0]["embedding"]
        out.append(_normalize(vec))
    return start, out


@dataclass(frozen=True)
class PinnedPoolSpec:
    """The per-backend pool hooks for :func:`run_pinned_pool`.

    One concern — how workers boot and chew chunks — bundled so the
    pool plumbing signature stays (chunks, workers, spec). The BGE
    production pool and the bench GGUF probe differ ONLY in these
    three fields.
    """

    initializer: Callable
    initargs: tuple
    chunk_fn: Callable[[tuple[int, list[str]]], tuple[int, list[list[float]]]]


def run_pinned_pool(
    chunks: list[tuple[int, list[str]]],
    *,
    workers: int,
    spec: PinnedPoolSpec,
) -> list[list[float]]:
    """Spawn-pool mechanics for pinned parallel embedding.

    Shared by :func:`embed_documents_parallel` and the bench GGUF probe
    (helpers/bench/embed_pool_probe.py — it loads an alternate model file,
    so its spec differs; the pool plumbing must not). Contract:
    spawn context, core-pinning queue (one distinct core per worker,
    claimed before model load), order-preserving gather, fail-loud
    unfilled-slot guard. ``spec.initializer`` is called as
    ``initializer(core_queue, *spec.initargs)``.
    """
    import multiprocessing as mp

    ncpu = os.cpu_count() or 1
    ctx = mp.get_context("spawn")
    core_queue = ctx.Queue()
    for core in sorted({i % ncpu for i in range(workers)}):
        core_queue.put(core)
    total = chunks[-1][0] + len(chunks[-1][1]) if chunks else 0
    out: list[list[float] | None] = [None] * total
    try:
        with ctx.Pool(
            workers, initializer=spec.initializer, initargs=(core_queue, *spec.initargs)
        ) as pool:
            for start, vecs in pool.map(spec.chunk_fn, chunks):
                for j, vec in enumerate(vecs):
                    out[start + j] = vec
    finally:
        core_queue.close()
        core_queue.join_thread()
    if any(v is None for v in out):
        raise RuntimeError("parallel embed left unfilled slots — chunk bug")
    return [v for v in out if v is not None]


def embed_documents_parallel(texts: list[str], workers: int | None = None) -> list[list[float]]:
    """Batch embed_document via a pinned spawn pool (cold-path only).

    Same contract and output as embed_documents (index side, no BGE
    prefix, L2-normalised, input order preserved, byte-identical
    vectors). Falls back to in-process embed_documents when the pool is
    disabled (EMBED_POOL_WORKERS=0/1) or the batch is tiny. Fail-loud:
    a worker crash surfaces as an exception here — callers decide their
    own degrade policy.

    Sidecar-first: when the shared granite server is up, the spawn pool
    is skipped entirely — the server does its own queueing and N spawn
    workers would each load an in-process model for nothing.
    """
    if not texts:
        return []
    mode = _sidecar_mode()
    if _sidecar_ready_for(mode):
        return embed_documents(texts)
    n = _pool_workers(len(texts), workers)
    if n == 0:
        return embed_documents(texts)

    bounds = [(i * len(texts) // n, (i + 1) * len(texts) // n) for i in range(n)]
    chunks = [(start, texts[start:end]) for start, end in bounds if end > start]
    return run_pinned_pool(
        chunks,
        workers=n,
        spec=PinnedPoolSpec(initializer=_pool_init, initargs=(), chunk_fn=_pool_embed_chunk),
    )


if __name__ == "__main__":
    # Minimal self-check: `python3 helpers/core/local_embedder.py` prints
    # availability + one document/query pair (used in the network-disabled
    # verification run).
    print(f"available: {available()}")
    if available():
        d = embed_document("shrimp feed manufacturer")
        q = embed_query("aquaculture feed company")
        dot = sum(a * b for a, b in zip(d, q))
        print(f"dim={len(d)} doc·query={dot:.3f}")
        sys.exit(0)
    sys.exit(1)
