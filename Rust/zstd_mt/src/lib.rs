//! zstd_mt: multithreaded streaming zstd compression for recovery backups.
//!
//! Proposal multithreaded_rust_zstd_backups_2026_12_28 S1. Drop-in Rust
//! backend for `helpers/core/zstd_io.py::compress_file` /
//! `decompress_file`, wired behind `ZSTD_MT_RUST=auto|off`.
//!
//! Compression uses libzstd's multithreaded streaming encoder at level 3,
//! matching CPython's `compression.zstd` library default (house #174 policy:
//! no user-facing level switch — `doc/improvements/archive/database/
//! zstd_binary_backups.md` §2). Multithreading changes block boundaries,
//! so parity with the stdlib lane is round-trip decompression, never
//! `.zst` byte equality.
//!
//! `zstd::stream::read::Decoder` decompresses both single-threaded and
//! multithreaded frames (including concatenated frames); CPython's stdlib
//! `compression.zstd` and the `zstd -dc` CLI do the same.

#![deny(unsafe_op_in_unsafe_fn)]

use std::fs::File;
use std::io::{self, BufReader, BufWriter, Write};
use std::path::Path;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;

const BUF: usize = 1 << 20; // 1 MiB streaming chunks (matches helpers/core/zstd_io.py)

fn resolve_workers(workers: i32) -> io::Result<u32> {
    if workers > 0 {
        return Ok(workers as u32);
    }
    let n = std::thread::available_parallelism()
        .map(|v| v.get() as u32)
        .unwrap_or(1);
    Ok(n.max(1))
}

/// Compress `src` into `dst` with a multithreaded zstd encoder at level 3;
/// returns the compressed byte count. `workers <= 0` = available parallelism.
fn compress_file_impl(src: &Path, dst: &Path, workers: u32) -> io::Result<u64> {
    let fin = File::open(src)?;
    let fout = File::create(dst)?;
    let mut encoder = zstd::stream::Encoder::new(BufWriter::with_capacity(BUF, fout), 3)?;
    // Level 3 = CPython stdlib `compression.zstd`'s library default
    // (house #174 policy: no user-facing level switch).
    encoder.multithread(workers)?;
    io::copy(&mut BufReader::with_capacity(BUF, fin), &mut encoder)?;
    let fout = encoder.finish()?;
    Ok(fout.into_inner()?.metadata()?.len())
}

/// Stream-decompress `src` into `dst`; returns the decompressed byte count.
fn decompress_file_impl(src: &Path, dst: &Path) -> io::Result<u64> {
    let fin = File::open(src)?;
    let fout = File::create(dst)?;
    let mut decoder = zstd::stream::Decoder::new(BufReader::with_capacity(BUF, fin))?;
    let mut out = BufWriter::with_capacity(BUF, fout);
    let n = io::copy(&mut decoder, &mut out)?;
    out.flush()?;
    Ok(n)
}

#[pyfunction]
#[pyo3(signature = (src, dst, workers=0))]
fn compress_file(src: &str, dst: &str, workers: i32) -> PyResult<u64> {
    let workers = resolve_workers(workers).map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
    compress_file_impl(Path::new(src), Path::new(dst), workers)
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

#[pyfunction]
fn decompress_file(src: &str, dst: &str) -> PyResult<u64> {
    decompress_file_impl(Path::new(src), Path::new(dst))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

#[pymodule]
fn zstd_mt(m: &Bound<'_, pyo3::types::PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(compress_file, m)?)?;
    m.add_function(wrap_pyfunction!(decompress_file, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_multithreaded() {
        let dir = std::env::temp_dir().join(format!("zstd_mt_test_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join("in.bin");
        let zst = dir.join("in.bin.zst");
        let out = dir.join("out.bin");
        let payload: Vec<u8> = (0..(3 << 20)).map(|i| (i % 251) as u8).collect();
        std::fs::write(&src, &payload).unwrap();
        let compressed = compress_file_impl(&src, &zst, 2).unwrap();
        assert!(compressed > 0 && compressed < payload.len() as u64);
        let restored = decompress_file_impl(&zst, &out).unwrap();
        assert_eq!(restored, payload.len() as u64);
        assert_eq!(std::fs::read(&out).unwrap(), payload);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn resolve_workers_defaults_to_positive() {
        assert_eq!(resolve_workers(3).unwrap(), 3);
        assert!(resolve_workers(0).unwrap() >= 1);
    }
}
