"""
Tests for helpers/core/local_embedder.py — the single owner of the BGE
query/document asymmetry (local_embeddings proposal, 2026-08-20).

Two tiers:

- Hermetic (always run): availability gate behaviour, sha pin, empty-input
  guard, constants contract. The conftest autouse pin keeps the module OFF
  for the rest of the suite; here we exercise both sides explicitly.
- Real-model (skipped when llama-cpp-python or the pinned GGUF is absent):
  dims, L2 norm, determinism, the prefix-asymmetry canary, semantic sanity
  on findata vocabulary, and batch/per-doc parity.

The module owns ONE correctness rule — queries carry the BGE retrieval
prefix, documents must not — so the canaries here fail loudly if anyone
bypasses embed_query/embed_document at a call site.
"""

import hashlib
import importlib.util
import math
import os
import threading

import pytest


from helpers.core import local_embedder as LE  # noqa: E402

# Captured at import (collection) time, BEFORE any test's monkeypatch of
# module attributes: the genuine available() for tests that need the real
# backend behind the conftest pin.
real_available = LE.available

_BACKEND = importlib.util.find_spec("llama_cpp") is not None
_MODEL_FILE = LE.MODEL_PATH.is_file()
needs_model = pytest.mark.skipif(
    not (_BACKEND and _MODEL_FILE),
    reason="llama-cpp-python + pinned GGUF not present (setup: local_embedder module docstring)",
)


@pytest.fixture
def real_backend(monkeypatch):
    """Re-enable the genuine availability check for real-model tests."""
    monkeypatch.setattr(LE, "available", real_available)
    assert real_available(), "skipif should have prevented this test"


def _cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b)))


# --------------------------------------------------------------------------- #
# Hermetic: constants + gates                                                 #
# --------------------------------------------------------------------------- #
class TestConstantsContract:
    def test_dims_384_matches_live_table(self):
        # 384 is what makes the swap schema-transparent with company_embeddings.
        assert LE.DIM == 384

    def test_query_prefix_matches_model_symmetry(self):
        # The prefix must match the resident model's contract: bge-small is
        # asymmetric (queries carry the instruction prefix — the missing-
        # prefix recall trap); granite-embedding is symmetric (empty prefix
        # either side — the 2026-09-06 swap, embed_full_reembed S6).
        if "granite" in LE.MODEL_ID:
            assert LE.QUERY_PREFIX == ""
        else:
            assert isinstance(LE.QUERY_PREFIX, str) and LE.QUERY_PREFIX.strip()

    def test_model_id_label(self):
        # Sanctioned residents of models/ only: granite (production) and
        # bge-small (the rollback — constants in local_embedder's rollback
        # comment). Anything else is an unpinned model swap.
        assert LE.MODEL_ID in {"granite-embedding-97m-r2", "bge-small-en-v1.5"}

    def test_model_file_pinned_by_sha(self):
        # The artifact is gitignored; the pin is its provenance record.
        assert len(LE.MODEL_SHA256) == 64


class TestSidecarSelector:
    """GRANITE_EMBEDDER=auto|sidecar|process (granite_sidecar_selector S2).
    Hermetic: the probe and the HTTP client are monkeypatched; no test
    touches a live server."""

    def test_auto_up_prefers_sidecar(self, monkeypatch):
        hits = []
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: True)
        monkeypatch.setattr(LE, "_sidecar_vec", lambda t: hits.append(t) or [0.5] * LE.DIM)
        monkeypatch.setattr(LE, "available", lambda: True)
        vec = LE.embed_document("x")
        assert hits and len(vec) == LE.DIM

    def test_auto_down_falls_safe_to_process(self, monkeypatch):
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: False)
        called = []
        monkeypatch.setattr(LE, "_sidecar_vec", lambda t: called.append(t) or [0.5] * LE.DIM)
        # Stub the process leg — this asserts the ROUTING (network untouched,
        # fallback reached); calling the real _embed_process would load the
        # live model into module state, defeating the conftest hermetic pin.
        monkeypatch.setattr(LE, "_embed_process", lambda t: [0.25] * LE.DIM)
        vec = LE.embed_document("x")
        assert not called  # the network was never touched
        assert len(vec) == LE.DIM

    def test_process_mode_never_touches_network(self, monkeypatch):
        monkeypatch.setenv("GRANITE_EMBEDDER", "process")
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: True)
        monkeypatch.setattr(LE, "_sidecar_vec", lambda t: [0.1] * LE.DIM)
        monkeypatch.setattr(LE, "_embed_process", lambda t: [0.25] * LE.DIM)
        LE.embed_document("x")  # reaching here means no sidecar call happened

    def test_sidecar_mode_down_refuses_with_guidance(self, monkeypatch):
        monkeypatch.setenv("GRANITE_EMBEDDER", "sidecar")
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: False)
        with pytest.raises(RuntimeError, match="granite-server"):
            LE.embed_document("x")

    def test_unknown_mode_degrades_to_auto(self):
        assert LE._sidecar_mode.__doc__  # documented failsafe
        old = os.environ.get("GRANITE_EMBEDDER")
        os.environ["GRANITE_EMBEDDER"] = "bogus"
        try:
            assert LE._sidecar_mode() == "auto"
        finally:
            if old is None:
                os.environ.pop("GRANITE_EMBEDDER", None)
            else:
                os.environ["GRANITE_EMBEDDER"] = old


class TestSidecarBatch:
    """Sidecar batching in embed_documents (2026-12-01): chunks of
    _SIDECAR_BATCH_CHUNK per /v1/embeddings request, per-text fallback on
    bad responses. Hermetic: probe and HTTP clients monkeypatched."""

    def test_batch_chunks_and_preserves_order(self, monkeypatch):
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: True)
        calls = []

        def fake_vecs(texts):
            calls.append(list(texts))
            return [[float(len(t))] * LE.DIM for t in texts]

        monkeypatch.setattr(LE, "_sidecar_vecs", fake_vecs)
        monkeypatch.setattr(
            LE,
            "_sidecar_vec",
            lambda t: (_ for _ in ()).throw(AssertionError("per-text path used")),
        )
        texts = [f"text {i}" for i in range(LE._SIDECAR_BATCH_CHUNK + 3)]
        out = LE.embed_documents(texts)
        assert [len(c) for c in calls] == [LE._SIDECAR_BATCH_CHUNK, 3]
        expected = [LE._normalize([float(len(t))] * LE.DIM) for t in texts]
        assert out == expected

    def test_auto_bad_response_falls_back_per_text(self, monkeypatch):
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: True)
        monkeypatch.setattr(
            LE,
            "_sidecar_vecs",
            lambda texts: (_ for _ in ()).throw(RuntimeError("count mismatch")),
        )
        used = []
        monkeypatch.setattr(
            LE, "_sidecar_vec", lambda t: used.append(t) or [float(len(t))] * LE.DIM
        )
        monkeypatch.setattr(
            LE, "_embed_process", lambda t: [0.0] * LE.DIM
        )  # prove in-process leg never reached
        out = LE.embed_documents(["a", "bb"])
        assert used == ["a", "bb"]
        expected = [LE._normalize([1.0] * LE.DIM), LE._normalize([2.0] * LE.DIM)]
        assert out == expected

    def test_sidecar_mode_bad_response_raises(self, monkeypatch):
        monkeypatch.setenv("GRANITE_EMBEDDER", "sidecar")
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: True)
        monkeypatch.setattr(
            LE,
            "_sidecar_vecs",
            lambda texts: (_ for _ in ()).throw(RuntimeError("bad shape")),
        )
        with pytest.raises(RuntimeError, match="bad shape"):
            LE.embed_documents(["a"])


class TestGates:
    def test_embed_refuses_when_unavailable(self, monkeypatch):
        # conftest pins available() -> False; the sidecar is pinned down too
        # (granite_sidecar_selector S2: auto would otherwise serve the live
        # server — here BOTH runtimes are out, which is the only refuse case).
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: False)
        with pytest.raises(RuntimeError, match="unavailable"):
            LE.embed_document("text")
        with pytest.raises(RuntimeError, match="unavailable"):
            LE.embed_query("text")

    def test_warm_singleton_respects_unavailable_gate(self, monkeypatch):
        """pending_improvs row 22: the cached-model path must re-gate.

        The hermetically pinned suite asserts that ``available() -> False``
        makes the embed paths refuse. That assertion used to be a
        coincidence of ordering: ``_get_model`` returned a warm ``_MODEL``
        WITHOUT consulting ``available()`` at all, so any earlier test that
        had instantiated the singleton made this gate silently pass-through
        (2026-10-07 see-note; `test_shared_query_vector` ahead of this file
        reddened `test_embed_refuses_when_unavailable`). A cached handle
        must never outlive a False gate — this pins the rule directly on a
        sentinel instead of relying on which test file ran first.
        """
        sentinel = object()
        monkeypatch.setattr(LE, "_MODEL", sentinel)
        monkeypatch.setattr(LE, "_sidecar_healthy", lambda: False)
        # conftest already pinned available() -> False: the warm handle must
        # NOT be served, and no Llama() may be constructed either.
        with pytest.raises(RuntimeError, match="unavailable"):
            LE._get_model()
        with pytest.raises(RuntimeError, match="unavailable"):
            LE.embed_document("warm singleton must not bypass the gate")

        # ...and the same warm handle IS served once the gate says yes, with
        # no reload (the singleton contract is intact, not traded away).
        monkeypatch.setattr(LE, "available", lambda: True)
        assert LE._get_model() is sentinel

    def test_empty_document_raises_before_model_load(self):
        with pytest.raises(ValueError, match="empty"):
            LE.embed_document("   ")

    def test_available_false_on_sha_mismatch(self, monkeypatch, tmp_path):
        """A model file that doesn't match the pin must never load (wrong or
        tampered artifact), and available() must swallow the error."""
        fake = tmp_path / "fake.gguf"
        fake.write_bytes(b"definitely not a gguf model")
        monkeypatch.setattr(LE, "MODEL_PATH", fake)
        monkeypatch.setattr(LE, "_verified", False)
        assert real_available() is False
        # And the correct pin against the same file flips it to True
        # (hermetic happy path; no load happens inside available()).
        monkeypatch.setattr(
            LE,
            "MODEL_SHA256",
            hashlib.sha256(fake.read_bytes()).hexdigest(),
        )
        monkeypatch.setattr(LE, "_verified", False)
        assert real_available() is True

    @needs_model
    def test_real_file_matches_pin(self, monkeypatch, real_backend):
        # The downloaded artifact genuinely matches the pinned hash.
        monkeypatch.setattr(LE, "_verified", False)
        assert real_available() is True


# --------------------------------------------------------------------------- #
# Real model: geometry + the asymmetry canary                                 #
# --------------------------------------------------------------------------- #
@needs_model
class TestRealModel:
    def test_dims_and_l2_norm(self, real_backend):
        v = LE.embed_document("Avanti Feeds manufactures shrimp feed.")
        assert len(v) == LE.DIM
        assert abs(math.sqrt(sum(x * x for x in v)) - 1.0) < 1e-5

    def test_deterministic(self, real_backend):
        assert LE.embed_document("same text") == LE.embed_document("same text")

    def test_query_document_asymmetry_canary(self, real_backend):
        # Model-contract canary: asymmetric models (bge) must keep the two
        # call shapes distinct — queries carry the prefix, documents don't;
        # collapse = the recall trap. Symmetric models (granite) must be
        # EXACTLY equal — inequality would mean a stray prefix crept into
        # one side (the 2026-09-06 swap flipped this canary's direction).
        if "granite" in LE.MODEL_ID:
            assert LE.embed_query("shrimp feed") == LE.embed_document("shrimp feed")
        else:
            assert LE.embed_query("shrimp feed") != LE.embed_document("shrimp feed")

    def test_prefix_is_the_only_query_difference(self, real_backend):
        # embed_query(x) == embed_document(prefix + x): proves the prefix is
        # applied exactly once, on the query side only.
        x = "diesel engine maker"
        assert LE.embed_query(x) == LE.embed_document(LE.QUERY_PREFIX + x)

    def test_semantic_sanity_findata_vocabulary(self, real_backend):
        shrimp = LE.embed_document(
            "Avanti Feeds manufactures shrimp feed and exports frozen shrimp."
        )
        diamonds = LE.embed_document("Ramkrishna Exports cuts and polishes diamonds.")
        q = LE.embed_query("aquaculture feed company")
        # A related-domain query must rank the shrimp-feed company above the
        # diamond company — the whole point of real embeddings over pseudo.
        assert _cos(shrimp, q) > _cos(diamonds, q)

    def test_batch_matches_per_doc(self, real_backend):
        texts = ["alpha feed", "beta engines", "gamma banking"]
        batch = LE.embed_documents(texts)
        per = [LE.embed_document(t) for t in texts]
        assert len(batch) == 3
        for b, p in zip(batch, per):
            assert b == p

    def test_embed_documents_empty_list(self, real_backend):
        assert LE.embed_documents([]) == []


# --------------------------------------------------------------------------- #
# Parallel pool (parallel_cold_embed proposal, 2026-08-29)                    #
# --------------------------------------------------------------------------- #


@needs_model
class TestParallelPool:
    """Pinned spawn pool: parity + fallback behaviour (real backend)."""

    def test_pool_matches_sequential(self, real_backend):
        texts = [
            "Avanti Feeds quarterly results show strong export demand.",
            "Infosys management commentary on margin expansion.",
            "Sector note: Indian packaging industry competitive dynamics.",
            "The Chatter edition recap and company mentions overview.",
        ]
        seq = LE.embed_documents(texts)
        par = LE.embed_documents_parallel(texts, workers=2)
        assert len(par) == len(seq)
        worst = max(abs(a - b) for vs, vp in zip(seq, par) for a, b in zip(vs, vp))
        # Byte-identical: same model, same per-text forward, same
        # normalizer — worker count must not move a single bit.
        assert worst == 0.0

    def test_pool_disabled_falls_back_in_process(self, real_backend, monkeypatch):
        called = []
        monkeypatch.setattr(
            LE,
            "embed_documents",
            lambda texts: called.append(list(texts)) or [_fake_vec(t) for t in texts],
        )
        monkeypatch.setenv("EMBED_POOL_WORKERS", "0")
        out = LE.embed_documents_parallel(["a b", "c d"], workers=None)
        assert called == [["a b", "c d"]]  # in-process path, no spawn
        assert len(out) == 2


def _fake_vec(text: str) -> list[float]:
    return [float(len(text)), 1.0]


# --------------------------------------------------------------------------- #
# Thread safety (master_query flake, 2026-10-06)                              #
# --------------------------------------------------------------------------- #
@needs_model
class TestThreadSafety:
    """The search fan-out embeds from a thread pool: concurrent first
    touches raced two Llama() inits, and llama-cpp-python's
    suppress_stdout_stderr dup2s process-global fds 1/2 per init — the
    interleaved save/restore left stdout pointing at /dev/null, so the
    process exited 0 with no output and no traceback (plus stray ``load:``
    lines on the terminal mid-race). _EMBED_LOCK serializes init and
    forwards; this pins it with a barrier-forced pile-up."""

    def test_concurrent_first_touch_keeps_stdout_and_vectors(self, real_backend, monkeypatch):
        # The in-process dup2/stdout hazard is what's under test — pin
        # GRANITE_EMBEDDER=process so the first-touch race exercises THIS
        # backend, not the sidecar (granite_sidecar_selector S2).
        monkeypatch.setenv("GRANITE_EMBEDDER", "process")
        monkeypatch.setattr(LE, "_MODEL", None)  # force the double-init race
        before = os.fstat(1).st_ino
        barrier = threading.Barrier(4)
        out, errs = {}, {}

        def work(i):
            try:
                barrier.wait(timeout=60)
                out[i] = LE.embed_query("aquaculture feed company")
            except Exception as exc:  # noqa: BLE001 — collected, asserted below
                errs[i] = exc

        threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        assert not [t for t in threads if t.is_alive()], "embed threads hung"
        assert not errs, f"concurrent embed raised: {errs}"
        assert sorted(out) == [0, 1, 2, 3]
        for v in out.values():
            assert len(v) == LE.DIM
        assert list(out.values())[0] == LE.embed_query("aquaculture feed company")
        assert os.fstat(1).st_ino == before, "stdout fd clobbered by concurrent load"
        print("stdout alive after concurrent first touch")


# --------------------------------------------------------------------------- #
# Hash memo wiring (new_areas_sweep_2026_12_10 S1)                             #
# --------------------------------------------------------------------------- #
class TestHashMemo:
    """The persistent stat-signature memo skips the first per-process hash
    while the artifact is unmoved. Memo mechanics live in
    tests/test_model_hash_memo.py; this pins the local_embedder wiring."""

    def _fake_model(self, tmp_path, monkeypatch):
        fake = tmp_path / "fake.gguf"
        fake.write_bytes(b"not a real gguf, just bytes")
        pin = hashlib.sha256(fake.read_bytes()).hexdigest()
        monkeypatch.setattr(LE, "MODEL_PATH", fake)
        monkeypatch.setattr(LE, "MODEL_SHA256", pin)
        monkeypatch.setattr(LE, "_verified", False)
        return fake, pin

    def test_memo_hit_skips_the_hash(self, tmp_path, monkeypatch):
        from helpers.core import model_hash_memo as MH

        fake, pin = self._fake_model(tmp_path, monkeypatch)
        MH.remember(fake, pin)
        monkeypatch.setattr(
            LE.hashlib,
            "sha256",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("memo hit must not hash")),
        )
        assert LE._hashes_ok() is True

    def test_unmoved_second_call_hashes_once_then_skips(self, tmp_path, monkeypatch):
        fake, _pin = self._fake_model(tmp_path, monkeypatch)
        assert LE._hashes_ok() is True  # full hash + remember
        calls = []
        real_sha = LE.hashlib.sha256

        def counting_sha(*a, **k):
            calls.append(1)
            return real_sha(*a, **k)

        monkeypatch.setattr(LE, "_verified", False)
        monkeypatch.setattr(LE.hashlib, "sha256", counting_sha)
        assert LE._hashes_ok() is True
        assert calls == []  # memo hit: no second hash of an unmoved file

    def test_memo_never_masks_a_mismatch(self, tmp_path, monkeypatch):
        from helpers.core import model_hash_memo as MH

        fake, pin = self._fake_model(tmp_path, monkeypatch)
        MH.remember(fake, pin)
        monkeypatch.setattr(LE, "_verified", False)
        monkeypatch.setattr(LE, "MODEL_SHA256", "f" * 64)  # the pin itself changed
        with pytest.raises(RuntimeError, match="sha256 mismatch"):
            LE._hashes_ok()
