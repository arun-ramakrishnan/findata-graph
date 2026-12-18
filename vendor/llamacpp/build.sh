#!/usr/bin/env bash
# Build the UNIFIED llama-server (vendor/llamacpp — llamacpp_unified_server_build).
#
# One binary serves both server legs:
#   - embgemma  (:8732, models/embeddinggemma-2-Q8_0.gguf)  — needs llama.cpp
#     arch support for gemma-embedding2 (PR #30054, first builds b11457)
#   - teleocr   (:8731, models/NaviDC-OCR-Q4_K_M.gguf + mmproj) — needs the
#     vendored qwen2vl head_dim patch (upstream unfixed as of the pin date)
#
# Recipe: fetch llama.cpp at the PINNED commit, apply the patch, CPU AVX2
# build (GGML_NATIVE=ON — the measured-good scratch shape), install the
# binary + its .so set into models/llamacpp/bin/ (gitignored, like the
# GGUFs). Provenance duty: after a re-pin, update PROVENANCE.md (commit,
# sha256 set, dual-load verdict — BOTH models must load, that is the gate).
#
# The source checkout + build tree live under models/llamacpp/src/ — DURABLE
# machine-local storage, never $TMPDIR: a TMPDIR sweep once took the build
# dir's RUNPATH-baked solibs with it and every server leg died (see
# PROVENANCE.md, 2026-11-08 RUNPATH repair). models/ is gitignored, so the
# checkout never touches git status.
#
# Env overrides: LLAMACPP_SRC_DIR (source checkout; default durable under
# models/llamacpp/src), LLAMACPP_OUT (default models/llamacpp/bin relative
# to this script's repo).
set -euo pipefail

PINNED_COMMIT=e922afc6eaafefa3aafe1ef5a806643171b46841  # 2026-12-18 (master, post-v1.2.0); qwen2vl head_dim patch still required (git apply --check verified 2026-12-19)
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCH="$HERE/patches/qwen2vl_head_dim.patch"
SRC_DIR="${LLAMACPP_SRC_DIR:-"$HERE/../../models/llamacpp/src/llama.cpp"}"
OUT="${LLAMACPP_OUT:-"$HERE/../../models/llamacpp/bin"}"

echo "== llamacpp-build: pin $PINNED_COMMIT"
if [ ! -d "$SRC_DIR/.git" ]; then
    mkdir -p "$(dirname "$SRC_DIR")"
    git clone https://github.com/ggml-org/llama.cpp "$SRC_DIR"
fi
git -C "$SRC_DIR" fetch --depth 1 origin "$PINNED_COMMIT"
git -C "$SRC_DIR" checkout --force FETCH_HEAD
test "$(git -C "$SRC_DIR" rev-parse HEAD)" = "$PINNED_COMMIT" || {
    echo "FATAL: fetched HEAD is not the pinned commit" >&2; exit 1; }

echo "== applying $(basename "$PATCH")"
git -C "$SRC_DIR" apply --check "$PATCH"   # fails loudly if upstream drifted
git -C "$SRC_DIR" apply "$PATCH"

echo "== cmake + build (CPU AVX2, GGML_NATIVE=ON)"
# BUILD_RPATH_USE_ORIGIN: make intra-build-tree rpaths $ORIGIN-relative so
# the installed copies survive TMPDIR sweeps — without this the binaries
# baked $SRC_DIR/build/bin as RUNPATH and died the day that scratch dir
# was cleaned (every leg down until patchelf --set-rpath '$ORIGIN').
cmake -S "$SRC_DIR" -B "$SRC_DIR/build" -DGGML_NATIVE=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_BUILD_RPATH_USE_ORIGIN=ON
cmake --build "$SRC_DIR/build" --config Release -j"$(nproc)"

echo "== install to $OUT"
mkdir -p "$OUT"
# llama-server is a thin launcher: it needs libllama-server-impl.so, which
# itself pulls libllama-common.so — copy the WHOLE .so set (through -L so
# symlinks resolve) or the launcher dies with exit 127 at first start. The
# 2026-10-30 cutover shipped only the libllama/libggml glob and missed
# server-impl + common + mtmd exactly this way.
cp -L "$SRC_DIR/build/bin/llama-server" "$OUT/llama-server"
# Full-replace: drop EVERY old-version lib from OUT first — a reused
# SRC_DIR/build keeps stale 0.x artifacts (git checkout --force does not
# clean build/), and glob-copying over them resurrects fossil versions.
rm -f "$OUT"/libllama*.so* "$OUT"/libggml*.so* "$OUT"/libmtmd*.so*
cp -L "$SRC_DIR"/build/bin/libllama-server-impl.so* \
   "$SRC_DIR"/build/bin/libllama-common.so* \
   "$SRC_DIR"/build/bin/libllama.so* \
   "$SRC_DIR"/build/bin/libggml*.so* \
   "$SRC_DIR"/build/bin/libmtmd.so* "$OUT/"

echo "== sha256 (record in PROVENANCE.md on re-pin)"
( cd "$OUT" && sha256sum llama-server libllama.so.0.* 2>/dev/null || sha256sum llama-server )
echo "== DONE: $OUT/llama-server — dual-load verdict + sha go into PROVENANCE.md"
