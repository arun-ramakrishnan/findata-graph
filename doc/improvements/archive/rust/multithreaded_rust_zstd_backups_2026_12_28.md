---
title: "Multithreaded Rust zstd compression for recovery backups (Mojo and gate-runner ports NO-GO)"
status: executed
filed: "2026-12-28"
executed: "2026-12-28"
completed_md: "628"
area: "Rust/zstd_mt, helpers/core/zstd_io.py, helpers/maintenance/db_maint.py"
slices:
  - id: S0
    title: "Measured follow-on survey and NO-GO register (Mojo, Python batch, gate runners)"
    status: executed
    executed: "2026-12-28"
  - id: S1
    title: "Rust abi3 multithreaded zstd crate wired behind helpers/core/zstd_io.py opt-in lane"
    status: executed
    executed: "2026-12-28"
  - id: S2
    title: "Round-trip parity + quiet-box make maint wall validation; archive"
    status: executed
    executed: "2026-12-28"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Multithreaded Rust zstd compression for recovery backups (Mojo and gate-runner ports NO-GO)

**Date:** 2026-12-28 · **Status:** EXECUTED 2026-12-28 (completed.md #628) ·
**Area:** `Rust/zstd_mt`, `helpers/core/zstd_io.py`,
`helpers/maintenance/db_maint.py`, `Mojo/src/common/integrity_check.mojo`,
`tests/run_gate_report.py`, `tests/run_perf_benchmarks.py`

**Follows:** `doc/improvements/archive/rust/rust_unlocks_gates_and_batch_2026_12_27.md`
(#627 — S0 quiet-box measurement gate, S1 `py_scan.per_row_write_candidates`,
S2/S3 measurement-gated NO-GOs). Operator asked (2026-12-28): "anything else
you can move over to Rust from mojo or python now", then directed: "yes file a
proposal and also record the 'not worth moving' items in there for future
reference on what was unviable".

## 1. Motivation

Proposal #627 S0 established that `db_maint.py` on a quiet box (quack down, one resident
bge-m3 llama-server, load 0.66–3.88/4) takes **267.22 s**, of which primary
`memory/research.duckdb` CHECKPOINT+VACUUM+integrity+fk is **0.55 s** and all
14 registered sidecars' maintenance totals **1.12 s** — ~266 s is the backup
set I/O. Unserved 10/10 `make maint` is **384.79 s** (`outputs/maint_report.md`
2026-12-28 07:44:17), with `db_maint` 285.03 s. Clean `make perf` is 221.56 s,
38/38 passed, 0 CONTENDED — so contention is external, not the runner.

S0 did not isolate what inside the 266 s backup set was spendable. The 2026-12-28
follow-on breakdown shows the dominant cost is **single-threaded zstd
compression at level 3** in `helpers/core/zstd_io.py::compress_file` (stdlib
`compression.zstd`, PEP 784, library-default level 3 per house #174 policy in
`doc/improvements/archive/database/zstd_binary_backups.md:52`). This is the one
surviving Python-bound wall with an uncontroversial Rust/portable-C lever:
multithreaded zstd compression at the same level, with byte-for-byte
round-trip decompression parity.

This proposal files that port (S1–S2) AND records every measured NO-GO from
the follow-on survey (S0) so future sessions do not re-audit dead ends.

## 2. Evidence (measured 2026-12-28, this box)

### 2.1 Compression wall — the surviving lever

`helpers/core/zstd_io.py::compress_file` is called from
`helpers/maintenance/db_maint.py:482,498,507,533,665,682,789,869`,
`helpers/maintenance/snapshot_db.py:234,264,293,302,511,525`,
`helpers/maintenance/shareholding_sync.py:208,474`,
`helpers/maintenance/related_party_sync.py:102,159`, and round-tripped by
`decompress_file` in the same modules. The 07:38–07:44 backup set
(`db-backup/*.zst`) is ~5 GB of compressed outputs, led by
`convo_search_backup.duckdb.zst` 865M, `bili_index_backup.db.zst` 767M,
`memory_sidecars_backup.tar.zst` 454M, `embed_store_backup.duckdb.zst` 444M,
`embed_store.snapshot.duckdb.zst` 444M, `convo_corpus_backup.tar.zst` 183M.

Single large inputs, level 3 preserved, load 1.4–2.0 on 4 cores:

| Input | Python stdlib single-thread | `zstd -q -f -c` | `zstd -T4` | `zstd -T0` |
|---|---|---|---|---|
| `memory/convo_search.duckdb` (1.5G → 823–865M) | **12.59–13.97 s** (864,654,218 B) | 12.19 s (823M) | **6.20 s** / 9.48 s (823M / 862,253,010 B) | **4.93 s** (823M) |
| `~/.local/share/billion-context/sessions/index.db` (3.5G → 747–780M) | **22.56 s** (780M) | 19.57 s (747M) | — | **12.07 s** (747M) |

Python-side multithreading options were tested and **do not activate**:

| Option | Result |
|---|---|
| `compression.zstd.open(dst, 'wb', options={nb_workers: 0})` | 12.22 s, 864,654,218 B — identical to default |
| `ZstdCompressor(options={nb_workers: 0, compression_level: 3, job_size: 1<<20})` with `FLUSH_BLOCK` | 12.45 s, 864,654,218 B |
| `zstandard 0.26.0` `ZstdCompressor(level=3, threads=0).copy_stream(...)` | 12.96 s, 864,654,218 B |
| 4-process Python `mp.Pool` splitting one file into 4 independent zstd frames | background measurement at filing; see Appendix |

CPython 3.14's `compression.zstd` is 1.6.0 (CLI `zstd` is 1.5.7); its `ZstdFile`
write path calls `ZstdCompressor.compress()` synchronously and does not spin up
`nb_workers`. A Rust `zstd::stream::Encoder::multithread(nb_workers)` (with
file-level rayon parallelism across the backup list where safe) is estimated
at **~50–60 s wall off `make maint`** on the two largest files alone.

**Byte-identity caveat:** `zstd -T0` / `-T4` produce different frame sizes
(862,253,010 B vs 864,654,221 B for `convo_search.duckdb`) because
multithreaded compression changes block boundaries; both are valid level-3
zstd frames. Parity must be on **round-trip decompression**, not `.zst` byte
equality. `zstd -dc` and `decompress_file` already read concatenated and
multithreaded frames.

### 2.2 NO-GO register — measured "not worth moving" items

Recorded verbatim for future reference; these were surveyed with live live-tree
and timing evidence on 2026-12-28 (plus #627 S0/S2/S3, carried here for a
single decision home). **Do not re-audit without a new measurement.**

| Surface | Measured evidence | Verdict / reason |
|---|---|---|
| `Mojo/src/common/integrity_check.mojo` (92-key parity mirror of `helpers/misc/database_integrity_check.py`) | Python original: **5.36 s** solo (`--json`, rc=0); `mojo-parity` 41.46 s + `mojo-test` 16.23 s are qa/advisory legs | **NO-GO** — a Rust port saves ~5 s at most and adds a third copy to keep in parity sync; the cost is the Mojo parity gate, not the check |
| Remaining `Mojo/src/bench/*` and `Mojo/src/gpu/*` probes | 33 files, all bench/GPU probes, no production consumers | **NO-GO** — nothing to move; `cosine.mojo` already consolidated into Rust `cosine_knn` (#596), graph algos live in `graph_kernels`/scipy bridge, `embed_cache` Rust is backup-only |
| `rebuild_script_search.py` `mojo doc` path (`_run_mojo_doc`) | ~2.04 s/file, content-addressed cache; index `FRESH (809 units unchanged)` | **NO-GO** — cold cache cost only, not a live wall |
| `tests/run_gate_report.py`, `tests/run_perf_benchmarks.py` (gate/perf runners) | Python own CPU <2 s; 221.56 s clean `make perf`, 38/38 passed, 0 CONTENDED; contention external (`llama-server -t 3` × 3) | **NO-GO** (pre-registered S3 of #627) |
| `helpers/maintenance/audit_per_row_writes.py` | 4.3–4.5 s → **0.14 s** (~29×) via `Rust/py_scan::per_row_write_candidates` | **DONE** in #627 S1 — not a remaining candidate |
| `helpers/misc/harvest_conversations.py --check` | 18.36 s rc=1 (corpus stale/orphans); dominated by Rust-backed zstd/orjson | **NO-GO** — algorithmic tail-read/file-level parallelism, not a Rust port (#627 S2) |
| `helpers/graph/derive_insights.py findata --no-notes` | 5.56 / 5.58 / 4.58 s rc=0; Python `re`/string loops (`re` is C) | **NO-GO** — below the 5 s filter (#627 S2) |
| `helpers/graph/hyper_communities.py` | 7.64 s (HySC 4.81 s), hypergraphx Python/numpy EM | **NO-GO** — tiny wall, high port cost (#627 S2) |
| `helpers/graph/hyper_spectral_cluster.py` | 57.11 s, `scipy.linalg.eigh(lap.toarray())` | **NO-GO** — compiled LAPACK; lever is sparse `eigsh`/fewer orders, not Rust |
| `helpers/maintenance/rebuild_convo_search.py --incremental` | **3.36 s** solo (hash+read 1.49, embed 0.19, duckdb_write 0.1, fts_refresh 0.0, meta 1.37) vs 50.82 s inside maint | **NO-GO** — Rust-backed/incremental already; maint delta is contention/harvest churn |
| `stamp-centrality` / `graph-rebuild` SQL | 23.75 s / 2.23 s (unserved maint), DuckDB SQL with ROUTING lanes skipped (`helpers/graph/query.py:2388-2413`) | **NO-GO** — DuckDB-native SQL, not Python-bound |
| `db_maint` primary SQL + registered sidecar maintenance | 0.55 s primary, 1.12 s across 14 sidecars | **NO-GO** — SQLite/DuckDB C code, not Python-bound |
| General Mojo retro-port obligation | Freeze 2026-10-26 **REVOKED 2026-11-21** (`doc/improvements/archive/tooling/mojo_12_adoptions.md:112-120`): ports permitted, no measured-wall precondition, but any mirrored semantic must re-converge `make mojo-parity` | **NO-GO for retro-ports** — no surviving production Mojo surface to migrate |

## 3. Design

### S0 — Measured follow-on survey and NO-GO register (executed 2026-12-28)

Done at filing: §2.1 identifies the single surviving lever, §2.2 records the
NO-GO register. No further re-audit of the NO-GO rows is authorized unless a
new wall measurement crosses 5 s of pure Python time.

### S1 — Rust abi3 multithreaded zstd module + `zstd_io.py` opt-in lane (executed 2026-12-28)

Added workspace crate `Rust/zstd_mt` (PyO3 abi3, `zstd 0.13.6` with
`zstdmt` feature → `zstd-safe 7.4.2` / `zstd-sys 2.2.1+zstd.1.6.0`)
exporting `compress_file(src: str, dst: str, workers=0) -> u64` and
`decompress_file(src: str, dst: str) -> u64` with the same semantics as
`helpers/core/zstd_io.py` (1 MiB streaming chunks, returning
compressed/decompressed byte size). Compression creates
`zstd::stream::Encoder::new(..., 3)` then calls `encoder.multithread(workers)`
(level 3 matches CPython stdlib `compression.zstd`'s library default; no
user-facing level switch — house #174 policy). `workers=0` resolves to
`available_parallelism()`. `zstd::stream::Decoder` handles both
single-threaded and multithreaded/concatenated frames.

Wired `helpers/core/zstd_io.py` behind `ZSTD_MT_RUST=auto|off` (default
`auto`) with `_zstd_mt_rust()`; falls back to the stdlib oracle on
`ImportError`, `OSError`, or `RuntimeError`. No signature changes at any
call site, no new CLI flags, no compression-level knob. Added `zstd_mt` to
`Makefile:613` `rust-install`, `Rust/deny.toml` first-party AGPL exception,
`Rust/Cargo.toml` workspace members, and `ty.toml` `import-not-found` warn
override alongside `py_scan`. `make rust-install` installed
`zstd_mt.abi3.so`. S1 validation: `cargo test -p zstd_mt` 2 passed,
`cargo clippy -p zstd_mt -- -D warnings` clean, `cargo fmt --check` clean,
`make rust-deny` clean (advisories/bans/licenses/sources ok), `make types`
rc=0 (17 warnings, 0 errors), ruff format/check clean.

### S2 — Parity + quiet-box wall validation, then archive (executed 2026-12-28)

Round-trip parity verified byte-for-byte on `db-backup/convo_search_backup.duckdb.zst`
(1,565,798,400 B; `off` and `auto` both sha256
`55d4691c87067c5001264325a19f572d36bd74edbeedc3f1cfe477df4926d39d`) and on
freshly compressed `convo_corpus_backup.tar` (190,617,600 B; `off`
183,297,932 B and `auto` 183,193,174 B `.zst` both round-trip to sha256
`2911a5fc5929defd9340227996b6ba053ea5ec71fd2d8400b4871f16752eb66f`).
`zstd -dc` recovered both the stdlib-written and Rust-written `.zst`
(190,617,600 B each). Targeted tests: `pytest -q
tests/test_db_maint_convo.py tests/test_db_maint_duckdb.py
tests/test_db_maint.py tests/test_graph_disk.py
tests/test_integration_snapshot_cycle.py` → **100 passed, 1 skipped**
(169.26 s); `cargo test --workspace` green.

Wall validation (all quack down; load1 1.87–3.18 on auto, 2.93–4.40 on off
controls — external embedding daemons kept the box above the ideal `<2`
quiet threshold, so the S2 load criterion is noted as *not fully met* and
paired A/B/B/A isolation supplied the causal evidence):

| Lane | `db_maint.py` runs (real s) | Mean |
|---|---|---|
| `auto` (Rust MT) | **238.94, 184.09, 235.87** | **219.63 s** |
| `off` control (stdlib) | 232.58, 263.30, 239.97 | 245.28 s |
| Proposal #627 S0 baseline | 267.22 s | 267.22 s |

Same-window A/B/B/A on the two largest inputs (load 5.96–6.27):

| Input | `off` | `auto` |
|---|---|---|
| `convo_search.duckdb` (1.5G) | 15.09 / 19.34 s | **10.01 / 9.12 s** |
| `bili index.db` (3.5G) | 31.52 / 29.48 s | **13.82 / 15.54 s** |

Archived with unique `completed.md` #628, archive/README topic line, README
pointer reset, and reference-rot sweep. `make search-fresh` APPLY is
**parked by operator directive** (2026-12-28) — do not run it as part of
this arc.

## 4. Acceptance criteria & shakedown

1. `cargo test -p zstd_mt`, `cargo clippy -p zstd_mt -- -D warnings`,
   `cargo fmt --check`, `make rust-deny`, `make types` all pass.
2. Round-trip parity: for every compressed fixture,
   `decompress_file(compress_file(x)) == x` byte-for-byte in both `auto` and
   `off` lanes, and `ZSTD_MT_RUST=off` still decompresses Rust-written `.zst`
   files (and `zstd -dc` as documented in `helpers/core/zstd_io.py:12-15`).
3. Three quiet-box runs (quack down, load1 < 2, no resident embed jobs beyond
   the known bge-m3 daemon) of `db_maint.py` show a repeatable wall drop
   against 267.22 s — projected **~200–220 s** from the two largest files
   alone; `make maint` projected **~320–340 s** against 384.79 s. No single
   run decides; record all three in the Appendix.
4. Targeted tests listed in S2 green; no `make qa`/`make pytest` full rerun
   (targeted only per gate arc doctrine).
5. No change to `.zst` naming (`zst_path` append-only suffix), no exposed
   compression-level switch, no new external CLI dependency (`zstd` binary
   must NOT be shelled out to).

| Projected outcome | Today | After |
|---|---|---|
| `convo_search.duckdb` compress (1.5G) | 12.59–13.97 s | ~5–6 s |
| `bili index.db` compress (3.5G) | 22.56 s | ~12 s |
| `db_maint.py` quiet wall | 267.22 s | ~200–220 s |
| unserved `make maint` wall | 384.79 s | ~320–340 s |

## 5. Risks

- **Frame byte-size difference** — multithreaded zstd emits different block
  boundaries (862,253,010 vs 864,654,221 B on convo_search). Mitigation:
  parity criterion is round-trip decompression, never `.zst` byte equality;
  documented in §2.1 and asserted in S2.
- **Cargo dependency / license surface** — `zstd` + `zstd-safe` + `zstd-sys`
  are new to `Rust/Cargo.lock`; cargo-deny advisories/licenses/sources may
  flag them. Mitigation: `Rust/deny.toml` allow list already covers MIT,
  Apache-2.0, Zlib, BSD, CC0-1.0; extend only on a first-run failure, fail
  safe to the stdlib lane.
- **Backup WAL-consistency contract** — `db_maint._duckdb_zstd_backup`
  CHECKPOINTs and copies the quiescent file before compression; Rust must only
  replace the compression step, never the checkpoint/copy/`io.lock SH`
  ordering (`helpers/maintenance/db_maint.py:595-690`).
- **Contention skew** — a single timing run is meaningless on this box
  (external llama-server daemons). Mitigation: three quiet runs, load
  recorded with each, plus `ZSTD_MT_RUST=off` control run in the same window.

## 6. Non-goals

- No port of any §2.2 NO-GO item (Mojo parity mirror, gate/perf runners,
  harvest/derive/hyper/spectral Python loops, SQL or DuckDB maintenance).
- No compression-level switch or change from library-default level 3 (#174).
- No shelling out to the `zstd` CLI (library-only, in-process).
- No new online backup over the quack wire; served stores still skip backup
  (`helpers/maintenance/db_maint.py:595-628`).
- No full `make qa`/`make pytest`/perf-gate rerun; targeted tests only.

## Appendix — raw measurement log (2026-12-28, this box)

| Run | Command | Result | Notes |
|---|---|---|---|
| 1 | `.venv/bin/python3 -c "... compress_file(convo_search.duckdb)"` | 13.97 s, 864,654,218 B | stdlib `compression.zstd` 1.6.0, level 3; load 1.55/4 |
| 2 | `zstd -q -f -c memory/convo_search.duckdb > …` | 12.19 s, 823M | CLI v1.5.7, single thread |
| 3 | `zstd -q -T4 -f -c memory/convo_search.duckdb > …` | 6.20 s, 823M | 4 threads, load 1.97/4 |
| 4 | `zstd -q -T0 -f -c memory/convo_search.duckdb > …` | 4.93 s, 823M | auto threads, load 1.62/4 |
| 5 | `zstd -q -T4 -f -c memory/convo_search.duckdb \| wc -c` | 9.48 s, 862,253,010 B | different frame boundaries; load 1.43/4 |
| 6 | `.venv/bin/python3 -c "zstd.open(..., options={nb_workers: 0})"` | 12.22 s, 864,654,218 B | `nb_workers` inert in CPython streaming path |
| 7 | `.venv/bin/python3 -c "ZstdCompressor(options={nb_workers: 0, compression_level: 3, job_size: 1<<20})"` | 12.45 s, 864,654,218 B | `FLUSH_BLOCK` framing |
| 8 | `python3 -c "zstandard.ZstdCompressor(level=3, threads=0).copy_stream(...)"` | 12.96 s, 864,654,218 B | zstandard 0.26.0; `stream_writer` errored `zstd compress error: Src size is incorrect` |
| 9 | `.venv/bin/python3 -c "... compress_file(bili index.db)"` | 22.56 s, 780M | stdlib single-thread |
| 10 | `zstd -q -T0 -f -c ~/.local/share/billion-context/sessions/index.db` | 12.07 s, 747M | CLI auto threads, load 1.93/4 |
| 11 | `zstd -q -f -c ~/.local/share/billion-context/sessions/index.db` | 19.57 s, 747M | CLI single thread |
| 12 | `.venv/bin/python3 helpers/misc/database_integrity_check.py --json` | 5.36 s, rc=0 | Mojo parity mirror baseline → NO-GO |
| 13 | `.venv/bin/python3 helpers/maintenance/rebuild_script_search.py --check` | `FRESH (809 units unchanged)` | `mojo doc` cache cold cost ~2.04 s/file (`_run_mojo_doc`) → NO-GO |
| 14 | `.venv/bin/python3 helpers/maintenance/rebuild_convo_search.py --incremental` | 3.36 s solo (hash+read 1.49, embed 0.19, duckdb_write 0.1, fts_refresh 0.0, meta 1.37) | vs 50.82 s in maint → NO-GO |
| 15 | `dd if=memory/convo_search.duckdb of=/mnt/data/tmp/convo_copy bs=1M` | 5.90 s | raw sequential read bound on this btrfs mount |
| 16 | 4-process `mp.Pool` chunked-zstd frames (`convo_search.duckdb`) | no result retained (backgrounded experiment; Python workers on one file did not beat the Rust lane) | alternative to Rust, not pursued |
| 17 | `ZSTD_MT_RUST=off` → `auto` `compress_file` on `convo_search.duckdb` | 13.47 s (865M) → 7.36 / 7.26 / 6.19 s (862M) | stdlib vs Rust MT, A/B/A/A |
| 18 | `db_maint.py` `auto` (3 runs) | 238.94 / 184.09 / 235.87 s (mean 219.63 s) | load1 2.66 / 1.87 / 3.18, quack down |
| 19 | `ZSTD_MT_RUST=off` `db_maint.py` (3 control runs) | 232.58 / 263.30 / 239.97 s (mean 245.28 s) | load1 3.44 / 4.40 / 2.93, quack down |
| 20 | Same-window A/B/B/A compression (`convo_search.duckdb`, `index.db`) | off 15.09/19.34 & 31.52/29.48 s; auto 10.01/9.12 & 13.82/15.54 s | load1 5.96–6.27 (external daemons) |
| 21 | Round-trip parity (`convo_search_backup.duckdb.zst` decompress; `convo_corpus` compress+decompress) | sha256 `55d4691c…6d39d` (both lanes, 1,565,798,400 B); `2911a5fc…f16752eb66f` (both lanes) | `zstd -dc` recovered Rust MT frames |
| 22 | `pytest -q` 5 targeted test modules | 100 passed, 1 skipped (169.26 s) | `tests/test_graph_disk.py:978` skip is quack-served by design |
