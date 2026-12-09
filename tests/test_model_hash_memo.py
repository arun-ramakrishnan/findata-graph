"""Stat-signature memo for the pinned model-hash checks (S1, 2026-12-10).

The memo is an optimisation with a documented threat model (a same-size-
same-mtime swap is accepted); these tests pin the mechanics: a hit skips
the hash, ANY stat/pin change misses, corruption degrades to a miss (and
is healed by the next remember), and remember() never raises even when
the target dir is unwritable."""

import hashlib
import json
import os
import time

from helpers.core import model_hash_memo as MH


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestStatMatches:
    def test_miss_then_hit_roundtrip(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        assert MH.stat_matches(f, pin) is False  # no memo yet
        MH.remember(f, pin)
        assert MH.stat_matches(f, pin) is True

    def test_mtime_change_misses(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        MH.remember(f, pin)
        st = f.stat()
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert MH.stat_matches(f, pin) is False

    def test_size_change_misses(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        MH.remember(f, pin)
        f.write_bytes(b"artifact bytes and more")
        assert MH.stat_matches(f, pin) is False

    def test_pin_change_misses(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        MH.remember(f, _sha(f))
        assert MH.stat_matches(f, "0" * 64) is False

    def test_corrupt_memo_degrades_to_miss_and_heals(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        MH.remember(f, pin)
        MH._memo_path(f).write_text("{not json", encoding="utf-8")
        assert MH.stat_matches(f, pin) is False
        MH.remember(f, pin)  # next successful verification heals it
        assert MH.stat_matches(f, pin) is True

    def test_missing_file_misses(self, tmp_path):
        assert MH.stat_matches(tmp_path / "absent.gguf", "0" * 64) is False


class TestRememberBestEffort:
    def test_unwritable_dir_never_raises(self, tmp_path):
        d = tmp_path / "ro"
        d.mkdir()
        f = d / "model.gguf"
        f.write_bytes(b"x")
        os.chmod(d, 0o500)
        try:
            MH.remember(f, "0" * 64)  # must not raise
        finally:
            os.chmod(d, 0o700)
        assert MH.stat_matches(f, "0" * 64) is False  # nothing was recorded

    def test_memo_file_is_an_entry_map(self, tmp_path):
        f = tmp_path / "m.gguf"
        f.write_bytes(b"zz")
        MH.remember(f, _sha(f))
        data = json.loads(MH._memo_path(f).read_text(encoding="utf-8"))
        assert set(data) == {"m.gguf"}
        assert data["m.gguf"]["sha256"] == _sha(f)
        assert data["m.gguf"]["size"] == 2
        assert isinstance(data["m.gguf"]["verified_at"], float)


class TestTrustWindow:
    """Operator ruling 2026-12-11: entries older than 24 h miss (a full
    hash re-verifies at least daily, so at-rest corruption that keeps size
    and mtime cannot hide forever). The clock is frozen via MH._now."""

    def test_entry_within_the_window_hits(self, tmp_path, monkeypatch):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        real_now = time.time()
        monkeypatch.setattr(MH, "_now", lambda: real_now)
        MH.remember(f, pin)
        monkeypatch.setattr(MH, "_now", lambda: real_now + 23.5 * 3600)
        assert MH.stat_matches(f, pin) is True

    def test_aged_entry_misses_then_reverification_heals(self, tmp_path, monkeypatch):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        real_now = time.time()
        monkeypatch.setattr(MH, "_now", lambda: real_now)
        MH.remember(f, pin)
        monkeypatch.setattr(MH, "_now", lambda: real_now + 25 * 3600)
        assert MH.stat_matches(f, pin) is False  # aged out: caller hashes fully...
        MH.remember(f, pin)  # ...and the re-verification rewrites the stamp
        assert MH.stat_matches(f, pin) is True

    def test_legacy_entry_without_timestamp_misses(self, tmp_path):
        f = tmp_path / "model.gguf"
        f.write_bytes(b"artifact bytes")
        pin = _sha(f)
        MH.remember(f, pin)
        data = json.loads(MH._memo_path(f).read_text(encoding="utf-8"))
        del data["model.gguf"]["verified_at"]  # a pre-ruling memo on disk
        MH._memo_path(f).write_text(json.dumps(data), encoding="utf-8")
        assert MH.stat_matches(f, pin) is False
