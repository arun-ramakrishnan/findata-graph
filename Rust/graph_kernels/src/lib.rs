//! graph_kernels: exact BFS statistics over CSR graphs — the graph
//! stats kernel lane (proposal rust_bfs_kernels_stats_trails S1/S2a,
//! filed 2026-11-09).
//!
//! Python API (PyO3 + numpy, zero-copy):
//! - `all_pairs_bfs_stats(indptr: np.int32[n+1], indices: np.int32[nnz])`
//!   `-> (diameter: int, median: float, ties: int, total: int, hist: np.uint64[m])`
//! - `personalized_pagerank(indptr, indices, seed: int, alpha, tol, max_iter)`
//!   `-> np.float64[n]` — S2 prototype: power-iteration PPR, scipy-lane
//!   parity 1.7e-13 on the live projection, ~10× faster per seed
//!   (2026-11-14, completed.md #522 follow-up).
//!
//! Semantics — byte-for-byte the numbers `helpers/graph/stats.py`
//! derives from a full scipy all-pairs matrix (`_chain_dist_stats`):
//! - `hist[d]` counts ORDERED pairs (a, b), a != b, with dist(a, b) = d
//!   under BFS over out-neighbours only; callers pass symmetric CSR for
//!   undirected graphs (same orientation contract as the incumbent
//!   frontier BFS in stats.py).
//! - self-distance zeros and unreachable pairs contribute nothing;
//! - median = mean of order statistics k1 = (total-1)//2 and
//!   k2 = total//2 over the integer vals>0 population — np.median of
//!   the same multiset;
//! - diameter = max d with `hist[d]` > 0 (0 when no edges), ties =
//!   `hist[diameter]`, total = hist.sum() (all ordered, i.e. NOT halved;
//!   callers halve for canonical a<b counting where their mode does).
//!
//! Performance (i5-6500, 4C/4T, 2026-11-09 survey): live ALL projection
//! n=19,130 / nnz=73,676 exact all-pairs = 1.16 s vs 37.6 s incumbent
//! (scipy shortest_path sampling + iFUB per component); scratch = one
//! i32 dist + two u32 frontier buffers per worker (~0.3 MB across 4
//! threads) vs the sampled path's 1.75 GB dist+pred materialisation.
//!
//! Histogram sizing is a pinned lesson (tests/properties.rs): the
//! distance histogram must be m.max(2) slots — a path graph reaches
//! distance m-1, and the first survey probe draft's fixed 64-slot
//! histogram panicked at exactly m=64 ("index out of bounds: the len is
//! 64 but the index is 64"), a shape the live graph (diameter 13) can
//! never expose. Structural families, not live data, catch this class.
//!
//! The abi3 .so is box-local (target-cpu=native arrives via
//! Rust/.cargo/config.toml build.rustflags); `make rust-install` copies
//! it into venv site-packages. Python callers degrade to the incumbent
//! lane on ImportError (selector pattern, cosine_knn S4).

// Explicit `unsafe {}` blocks inside `unsafe fn` are required by this lint;
// every SIMD intrinsic call below states its precondition locally.
#![deny(unsafe_op_in_unsafe_fn)]

use numpy::{IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use rayon::prelude::*;

/// Roots below this run the sequential loop — rayon pool handoff costs
/// more than the sweeps at toy sizes (tests, unit graphs).
pub const PARALLEL_THRESHOLD: usize = 1_024;
/// Roots per rayon task; each task owns scratch (stamp + two frontiers).
const ROOT_CHUNK: usize = 256;

/// Per-sweep scratch for `bfs_hist`: the epoch stamp array plus the two
/// frontier buffers. One struct so the sweep signature stays under
/// clippy's argument ceiling and the caller owns exactly one lifetime.
pub struct BfsScratch {
    stamp: Vec<u32>,
    frontier: Vec<u32>,
    next: Vec<u32>,
    epoch: u32,
}

impl BfsScratch {
    fn new(m: usize) -> Self {
        Self {
            stamp: vec![0u32; m],
            frontier: Vec::with_capacity(m),
            next: Vec::with_capacity(m),
            epoch: 0,
        }
    }

    /// Advance to the next root's epoch, re-zeroing the stamps only at
    /// u32::MAX wrap (never in practice) so a stale stamp cannot
    /// false-match a fresh epoch.
    fn next_root(&mut self) {
        self.epoch = self.epoch.wrapping_add(1);
        if self.epoch == 0 {
            self.stamp.fill(0);
            self.epoch = 1;
        }
    }
}

/// One BFS sweep from `src`, folding per-distance ordered-pair counts
/// into `hist`. Visit marking is by `scratch.epoch` (the caller advances
/// it per root), so there is NO per-root O(m) reset — the old
/// `dist.fill(-1)` per root cost ~5–6% wall on the 22.3k-node all-pairs
/// bench (6 interleaved rounds, 2026-11-14) and the stored depth was
/// never read (the histogram folds `next.len()` per level). Duplicate CSR
/// entries and self-loops are harmless — the stamp!=epoch visit check
/// sees each node once. Stamps arrive zeroed (0 = never-visited).
///
/// Scratch travels as one `&mut` (`BfsScratch`) rather than four loose
/// params: clippy's too_many_arguments fired at 8/7 when `epoch` joined
/// the signature, and the four buffers are one lifetime anyway.
fn bfs_hist(
    indptr: &[i32],
    indices: &[i32],
    src: usize,
    scratch: &mut BfsScratch,
    hist: &mut [u64],
) {
    let epoch = scratch.epoch;
    scratch.stamp[src] = epoch;
    scratch.frontier.clear();
    scratch.frontier.push(src as u32);
    let mut level: usize = 0;
    while !scratch.frontier.is_empty() {
        level += 1;
        if level >= hist.len() {
            // Unreachable on well-formed CSR (max distance is m-1 and
            // hist is sized m.max(2)); guard rather than trust callers.
            break;
        }
        for &v in scratch.frontier.iter() {
            let lo = indptr[v as usize] as usize;
            let hi = indptr[v as usize + 1] as usize;
            for &nb in &indices[lo..hi] {
                let nn = nb as usize;
                if scratch.stamp[nn] != epoch {
                    scratch.stamp[nn] = epoch;
                    scratch.next.push(nb as u32);
                }
            }
        }
        hist[level] += scratch.next.len() as u64;
        std::mem::swap(&mut scratch.frontier, &mut scratch.next);
        scratch.next.clear();
    }
}

/// Sequential all-pairs sweep — the reference lane and the small-graph
/// path. Exposed so tests pin seq/par bit-identity above threshold.
pub fn all_pairs_hist_seq(indptr: &[i32], indices: &[i32]) -> Vec<u64> {
    let m = indptr.len() - 1;
    let hist_len = m.max(2);
    let mut hist = vec![0u64; hist_len];
    let mut scratch = BfsScratch::new(m);
    for src in 0..m {
        scratch.next_root();
        bfs_hist(indptr, indices, src, &mut scratch, &mut hist);
    }
    hist
}

/// Exact all-pairs distance histogram over every root. Sequential below
/// `PARALLEL_THRESHOLD` (or `force_parallel` for tests pinning seq/par
/// parity); otherwise rayon over root chunks, each folding a chunk-local
/// histogram that is summed once at the end — sum order differs from the
/// sequential loop but u64 addition is associative/commutative, so the
/// histogram is bit-identical either way.
pub fn all_pairs_hist(indptr: &[i32], indices: &[i32], force_parallel: bool) -> Vec<u64> {
    let m = indptr.len() - 1;
    let hist_len = m.max(2);
    if !force_parallel && m < PARALLEL_THRESHOLD {
        all_pairs_hist_seq(indptr, indices)
    } else {
        let chunks = m.div_ceil(ROOT_CHUNK);
        let local: Vec<Vec<u64>> = (0..chunks)
            .into_par_iter()
            .map(|ci| {
                let mut local = vec![0u64; hist_len];
                let mut scratch = BfsScratch::new(m);
                let lo = ci * ROOT_CHUNK;
                let hi = (lo + ROOT_CHUNK).min(m);
                for src in lo..hi {
                    scratch.next_root();
                    bfs_hist(indptr, indices, src, &mut scratch, &mut local);
                }
                local
            })
            .collect();
        let mut hist = vec![0u64; hist_len];
        for h in &local {
            for (g, v) in hist.iter_mut().zip(h.iter()) {
                *g += v;
            }
        }
        hist
    }
}

/// (diameter, median, ties at diameter, total) from an ordered-pair
/// histogram — the `_chain_dist_stats` reductions, zero-copy callers
/// notwithstanding.
pub fn stats_from_hist(hist: &[u64]) -> (i64, f64, u64, u64) {
    let total: u64 = hist.iter().sum();
    if total == 0 {
        return (0, 0.0, 0, 0);
    }
    let diameter = hist.iter().rposition(|&c| c > 0).unwrap_or(0) as i64;
    // np.median over the integer population: mean of order statistics
    // k1 = (total-1)//2 and k2 = total//2 (0-based).
    let order_stat = |k: u64| -> i64 {
        let mut acc: u64 = 0;
        for (d, &c) in hist.iter().enumerate() {
            acc += c;
            if acc > k {
                return d as i64;
            }
        }
        diameter // defensive; unreachable when k < total
    };
    let k1 = (total - 1) / 2;
    let k2 = total / 2;
    let median = (order_stat(k1) as f64 + order_stat(k2) as f64) / 2.0;
    (diameter, median, hist[diameter as usize], total)
}

/// Exact all-pairs BFS statistics over an int32 CSR graph.
///
/// `indptr` (n+1, non-decreasing, last == len(indices)) and `indices`
/// (neighbour lists, out-direction; duplicates and self-loops ignored)
/// arrive zero-copy through the buffer protocol. Returns
/// (diameter, median, ties at diameter, total ordered pairs, hist) with
/// the semantics documented at the crate root.
#[pyfunction]
#[allow(clippy::type_complexity)] // 5-tuple of Python scalars + one array — the API shape
fn all_pairs_bfs_stats<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
) -> PyResult<(i64, f64, u64, u64, Bound<'py, PyArray1<u64>>)> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    let (diameter, median, ties, total, hist) = py.detach(|| {
        let hist = all_pairs_hist(ip, ix, false);
        let stats = stats_from_hist(&hist);
        (stats.0, stats.1, stats.2, stats.3, hist)
    });
    Ok((diameter, median, ties, total, hist.into_pyarray(py)))
}

/// Per-source LIMITED BFS hop histograms over entity nodes (the
/// hyper_trails lane). For each source: frontier BFS capped at
/// `limit` bipartite steps; entities (node ids < `n_entities`)
/// reached at EVEN distance L in 2..=limit increment hist[L/2] — hops
/// are L/2, the source itself (distance 0) is excluded, and mid-hop
/// hub endpoints (odd distances) are never counted. Mirrors
/// `_trail_bfs` in helpers/graph/hyper_trails.py exactly.
///
/// Returns (reachable per source, flat row-major histograms of width
/// limit/2 + 1). Sources are independent → rayon over them; one
/// batched call replaces per-source subprocess or scipy passes (the
/// Wall-2 Mojo lesson). Visits are marked by a zeroed stamp array
/// (S6): the old `dist` vec was write-only in this loop (depth lives
/// in `level`), and a thread-local epoch-stamp variant measured 5%
/// SLOWER than per-source alloc + zero fill at every scale tested
/// (22k/100k/300k nodes) — the memset is not the bottleneck, so the
/// stamp is allocated per source like the dist was.
pub fn limited_bfs_hists(
    indptr: &[i32],
    indices: &[i32],
    sources: &[i32],
    n_entities: usize,
    limit: usize,
) -> (Vec<u32>, Vec<u64>) {
    let m = indptr.len() - 1;
    let width = limit / 2 + 1;
    let rows: Vec<(u32, Vec<u64>)> = sources
        .par_iter()
        .map(|&src| {
            let src = src as usize;
            let mut row = vec![0u64; width];
            let mut row_reach: u32 = 0;
            // Stamp marks visits (0 = unvisited); depth is `level`, so
            // no per-node dist store is needed. Per-source alloc, like
            // the dist it replaces — TLS/epoch reuse measured slower.
            let mut stamp = vec![0u32; m];
            let mut frontier: Vec<u32> = Vec::with_capacity(m);
            let mut next: Vec<u32> = Vec::with_capacity(m);
            stamp[src] = 1;
            frontier.push(src as u32);
            let mut level: usize = 0;
            while !frontier.is_empty() && level < limit {
                next.clear();
                for &v in &frontier {
                    let lo = indptr[v as usize] as usize;
                    let hi = indptr[v as usize + 1] as usize;
                    for &w in &indices[lo..hi] {
                        let wu = w as usize;
                        if stamp[wu] == 0 {
                            stamp[wu] = 1;
                            next.push(w as u32);
                        }
                    }
                }
                level += 1;
                if level.is_multiple_of(2) {
                    let h = level / 2;
                    for &w in &next {
                        if (w as usize) < n_entities {
                            row[h] += 1;
                            row_reach += 1;
                        }
                    }
                }
                std::mem::swap(&mut frontier, &mut next);
            }
            (row_reach, row)
        })
        .collect();
    let reach: Vec<u32> = rows.iter().map(|r| r.0).collect();
    // One memcpy of the whole histogram block (rows are contiguous
    // after collect) instead of three copies + per-row cloning.
    let mut hists = vec![0u64; rows.len() * width];
    for (i, r) in rows.iter().enumerate() {
        hists[i * width..(i + 1) * width].copy_from_slice(&r.1);
    }
    (reach, hists)
}

/// Batched limited-BFS trail histograms (S3, rust_bfs_kernels_stats_trails).
///
/// One call computes every source's (reachable entities, hop histogram)
/// inside the kernel — rayon across sources, scratch per source. Width
/// of each histogram row is limit/2 + 1 (hop 0 is always empty: the
/// source is excluded). Raises ValueError on malformed CSR, sources out
/// of range, n_entities > n, or negative limit.
#[pyfunction]
#[allow(clippy::type_complexity)] // numpy-bound 2-tuple return — the API shape
fn limited_bfs_sources<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    sources: PyReadonlyArray1<'py, i32>,
    n_entities: i64,
    limit: i64,
) -> PyResult<(Bound<'py, PyArray1<u32>>, Bound<'py, PyArray2<u64>>)> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    let srcs: &[i32] = sources.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if n_entities < 0 || n_entities as usize > n {
        return Err(PyValueError::new_err("n_entities must be in 0..=n"));
    }
    if limit < 0 {
        return Err(PyValueError::new_err("limit must be non-negative"));
    }
    if srcs.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("sources out of range"));
    }
    let (reach, hists) =
        py.detach(|| limited_bfs_hists(ip, ix, srcs, n_entities as usize, limit as usize));
    let width = limit as usize / 2 + 1;
    // Zero-copy return: move the flat buffer into the ndarray backing
    // store (no Vec<Vec>, no memcpy — from_owned_array reuses the Vec).
    let n_src = srcs.len();
    let arr = ndarray::Array2::from_shape_vec((n_src, width), hists)
        .map_err(|e| PyValueError::new_err(format!("hist shape: {e}")))?;
    Ok((reach.into_pyarray(py), PyArray2::from_owned_array(py, arr)))
}

/// Personalized PageRank on CSR — S2 prototype (power iteration).
///
/// Mirrors the scipy exact lane `personalized_pagerank_scores`
/// (`helpers/graph/scipy_bridge.py`): `P = D^-1 A` row-stochastic over
/// the BINARY adjacency (this kernel takes only topology — unweighted
/// CSR, same contract as the BFS entries), dangling rows teleport to
/// `seed`, teleport vector `v` one-hot on `seed`. Iterates
/// `x' = alpha * P^T x + (1-alpha) v` from `x0 = v` until the L1 delta
/// drops below `tol` or `max_iter` is hit; sums stay 1 by construction.
/// Duplicates in a CSR row are summed consistently (they inflate both
/// the row's entries and its degree), self-loops are just entries.
/// Validation mirrors `limited_bfs_sources`; ValueError on malformed
/// CSR, out-of-range seed, alpha outside (0, 1), tol <= 0,
/// max_iter < 1. Returns float64 scores (len n).
#[pyfunction]
fn personalized_pagerank<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    seed: i64,
    alpha: f64,
    tol: f64,
    max_iter: i64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if !(alpha > 0.0 && alpha < 1.0) {
        return Err(PyValueError::new_err("alpha must be in (0, 1)"));
    }
    if tol <= 0.0 {
        return Err(PyValueError::new_err("tol must be positive"));
    }
    if max_iter < 1 {
        return Err(PyValueError::new_err("max_iter must be >= 1"));
    }
    if seed < 0 || seed as usize >= n {
        return Err(PyValueError::new_err("seed out of range"));
    }
    let seed = seed as usize;
    let x = py.detach(|| ppr_power_iterate_seed(ip, ix, seed, alpha, tol, max_iter as usize));
    Ok(ndarray::Array1::from(x).into_pyarray(py))
}

/// Personalized PageRank with a SET teleport vector (S5, 2026-11-14).
///
/// Same math as `personalized_pagerank` but the teleport distribution
/// `v` is arbitrary (normalized to sum 1 here — zeros allowed, negative
/// entries rejected). Dangling rows redistribute their mass ∝ `v`, the
/// natural generalization of the one-hot lane (P[d, :] = v), which
/// reduces to P[d, seed] = 1 when v is one-hot. Use: "the relational
/// neighborhood of every entity a note/document mentions" — the note
/// picks where teleport mass lands without polluting the walk.
#[pyfunction]
fn personalized_pagerank_vec<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    teleport: PyReadonlyArray1<'py, f64>,
    alpha: f64,
    tol: f64,
    max_iter: i64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    let v: &[f64] = teleport.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&x| x < 0 || x as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if !(alpha > 0.0 && alpha < 1.0) {
        return Err(PyValueError::new_err("alpha must be in (0, 1)"));
    }
    if tol <= 0.0 {
        return Err(PyValueError::new_err("tol must be positive"));
    }
    if max_iter < 1 {
        return Err(PyValueError::new_err("max_iter must be >= 1"));
    }
    if v.len() != n {
        return Err(PyValueError::new_err(
            "teleport length must equal the node count",
        ));
    }
    if v.iter().any(|&x| !x.is_finite() || x < 0.0) {
        return Err(PyValueError::new_err(
            "teleport entries must be finite and non-negative",
        ));
    }
    let vsum: f64 = v.iter().sum();
    if vsum <= 0.0 {
        return Err(PyValueError::new_err("teleport must have positive mass"));
    }
    let v: Vec<f64> = v.iter().map(|&x| x / vsum).collect();
    let x = py.detach(|| ppr_power_iterate(ip, ix, &v, alpha, tol, max_iter as usize));
    Ok(ndarray::Array1::from(x).into_pyarray(py))
}

/// Batched one-hot PPR (S1, 2026-11-14) — rayon across seeds, one
/// solve per row, zero-copy (k, n) float64 return.
///
/// Row i is the `personalized_pagerank` solution for `seeds[i]` — the
/// multi-seed sweep primitive (sector scans, population batches,
/// ppr_results refresh). Result is k*n float64s; the call refuses
/// k*n > 2^28 (~2 GB) — chunk population sweeps (n ~20k → k <= 8,000
/// per call) instead of raising the cap.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn personalized_pagerank_batch<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    seeds: PyReadonlyArray1<'py, i32>,
    alpha: f64,
    tol: f64,
    max_iter: i64,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    let srcs: &[i32] = seeds.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&x| x < 0 || x as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if !(alpha > 0.0 && alpha < 1.0) {
        return Err(PyValueError::new_err("alpha must be in (0, 1)"));
    }
    if tol <= 0.0 {
        return Err(PyValueError::new_err("tol must be positive"));
    }
    if max_iter < 1 {
        return Err(PyValueError::new_err("max_iter must be >= 1"));
    }
    if srcs.iter().any(|&s| s < 0 || s as usize >= n) {
        return Err(PyValueError::new_err("seeds out of range"));
    }
    let k = srcs.len();
    if (k as u64) * (n as u64) > 1u64 << 28 {
        return Err(PyValueError::new_err(format!(
            "result {k}x{n} exceeds the 2^28-cell cap — chunk the batch"
        )));
    }
    let rows: Vec<Vec<f64>> = py.detach(|| {
        srcs.par_iter()
            .map(|&s| ppr_power_iterate_seed(ip, ix, s as usize, alpha, tol, max_iter as usize))
            .collect()
    });
    let flat: Vec<f64> = rows.into_iter().flatten().collect();
    let arr = ndarray::Array2::from_shape_vec((k, n), flat)
        .map_err(|e| PyValueError::new_err(format!("batch shape: {e}")))?;
    Ok(PyArray2::from_owned_array(py, arr))
}

/// One-hot convenience over the vector core.
fn ppr_power_iterate_seed(
    ip: &[i32],
    ix: &[i32],
    seed: usize,
    alpha: f64,
    tol: f64,
    max_iter: usize,
) -> Vec<f64> {
    let n = ip.len() - 1;
    let mut v = vec![0.0f64; n];
    v[seed] = 1.0;
    ppr_power_iterate(ip, ix, &v, alpha, tol, max_iter)
}

/// Power-iteration core over an arbitrary teleport vector (pure,
/// testable without Python). `v` must be normalized (sum 1).
fn ppr_power_iterate(
    ip: &[i32],
    ix: &[i32],
    v: &[f64],
    alpha: f64,
    tol: f64,
    max_iter: usize,
) -> Vec<f64> {
    let n = ip.len() - 1;
    // Row degrees of the binary adjacency; dangling rows redistribute.
    let deg: Vec<f64> = ip.windows(2).map(|w| (w[1] - w[0]) as f64).collect();
    let mut x = v.to_vec();
    let mut nx = vec![0.0f64; n];
    let base = 1.0 - alpha;
    for _ in 0..max_iter {
        nx.fill(0.0);
        // nx = P^T x, scattered row-wise; dangling row i sends x[i]
        // back ∝ the teleport vector (P[i, :] = v) — reduces to the
        // one-hot lane's P[i, seed] = 1 when v is one-hot.
        let mut dangling_mass = 0.0f64;
        for (i, &xi) in x.iter().enumerate() {
            if xi == 0.0 {
                continue;
            }
            if deg[i] == 0.0 {
                dangling_mass += xi;
            } else {
                let inv = 1.0 / deg[i];
                let lo = ip[i] as usize;
                let hi = ip[i + 1] as usize;
                for &j in &ix[lo..hi] {
                    nx[j as usize] += xi * inv;
                }
            }
        }
        if dangling_mass > 0.0 {
            for (j, slot) in nx.iter_mut().enumerate() {
                *slot += dangling_mass * v[j];
            }
        }
        let mut delta = 0.0;
        for (j, slot) in x.iter_mut().enumerate() {
            let nv = alpha * nx[j] + base * v[j];
            delta += (nv - *slot).abs();
            *slot = nv;
        }
        if delta < tol {
            break;
        }
    }
    x
}

// --------------------------------------------------------------------- //
// L1 fold kernels: Brandes core fold + core BFS distances
// (proposals rust_betweenness_kernel / rust_closeness_kernel, executed
// 2026-11-18). Both port ONLY the BFS-shaped work; the Python lanes keep
// the peel/tree decomposition and every score assembly.
// --------------------------------------------------------------------- //

/// Sources per rayon task for the L1 kernels; each task owns a scratch
/// struct plus three local accumulators (n f64 each).
const SOURCE_CHUNK: usize = 256;

/// The four read-only inputs every Brandes fold call needs: the full
/// projection CSR (both directions), the per-attachment tree weight
/// `kw`, and the 0/1 core mask that restricts the BFS to the 2-core.
struct BrandesGraph<'a> {
    indptr: &'a [i32],
    indices: &'a [i32],
    kw: &'a [f64],
    is_core: &'a [u8],
}

/// Per-source scratch for [`brandes_source_fold`]: path counts, the two
/// dependency accumulators, the frontier buffers and the reverse-level
/// edge lists. Everything a source touches is recorded in `touched`, so
/// the reset is O(visited) instead of O(n) — a 22k-node `fill` per
/// source would dominate the fold at 11k sources.
struct BrandesScratch {
    dist: Vec<i32>,
    sigma: Vec<f64>,
    delta_u: Vec<f64>,
    delta_k: Vec<f64>,
    touched: Vec<u32>,
    frontier: Vec<u32>,
    next: Vec<u32>,
    edges: Vec<(u32, u32)>,
    level_bounds: Vec<usize>,
}

impl BrandesScratch {
    fn new(n: usize) -> Self {
        Self {
            dist: vec![-1; n],
            sigma: vec![0.0; n],
            delta_u: vec![0.0; n],
            delta_k: vec![0.0; n],
            touched: Vec::with_capacity(n),
            frontier: Vec::with_capacity(n),
            next: Vec::with_capacity(n),
            edges: Vec::new(),
            level_bounds: Vec::new(),
        }
    }

    fn clear(&mut self) {
        for &x in &self.touched {
            let i = x as usize;
            self.dist[i] = -1;
            self.sigma[i] = 0.0;
            self.delta_u[i] = 0.0;
            self.delta_k[i] = 0.0;
        }
        self.touched.clear();
        self.frontier.clear();
        self.next.clear();
        self.edges.clear();
        self.level_bounds.clear();
    }
}

/// One source's two-accumulator Brandes fold over the CORE-INDUCED graph.
///
/// Mirrors `helpers/graph/l1_betweenness.py::_brandes_source` op-for-op
/// (pinned by the parity harness and `tests/properties.rs`): level-
/// synchronous BFS whose expansion keeps only neighbours with
/// `is_core[w] != 0`, `sigma` accumulated in CSR/edge order, then the
/// reverse-level dependency fold for both accumulators. Writes
/// `delta_u`/`delta_k` (zeroed on entry by [`BrandesScratch::clear`]) and
/// returns `kk_world` — the sum of `kw` over reachable attachments other
/// than the source, which the caller weights by `kw[s]` at `v = s`.
///
/// Edge order is load-bearing, not incidental: `np.bincount` sums each
/// bin in input order, so the level edge list is built frontier-order ×
/// CSR-neighbour-order and the dependency fold re-sums each `v` group in
/// that same order. With `force_parallel = false` the results are
/// therefore bit-identical to the numpy lane at `jobs = 1`.
fn brandes_source_fold(g: &BrandesGraph<'_>, s: usize, sc: &mut BrandesScratch) -> f64 {
    let indptr = g.indptr;
    let indices = g.indices;
    let kw = g.kw;
    let is_core = g.is_core;
    sc.clear();
    sc.dist[s] = 0;
    sc.sigma[s] = 1.0;
    sc.touched.push(s as u32);
    sc.frontier.push(s as u32);
    let mut level: i32 = 0;
    loop {
        level += 1;
        let start = sc.edges.len();
        sc.next.clear();
        for &v in &sc.frontier {
            let lo = indptr[v as usize] as usize;
            let hi = indptr[v as usize + 1] as usize;
            for &w in &indices[lo..hi] {
                let wu = w as usize;
                // numpy: keep = is_core[w_arr]; newly = dist[w_arr] < 0,
                // both evaluated before this level's dist update.
                if is_core[wu] != 0 && sc.dist[wu] < 0 {
                    sc.edges.push((v, w as u32));
                    sc.next.push(w as u32);
                }
            }
        }
        if sc.edges.len() == start {
            break;
        }
        // numpy's fresh = np.flatnonzero(...) is ASCENDING node id; the
        // next level's edge order (np.repeat over the frontier) depends
        // on it.
        sc.next.sort_unstable();
        sc.next.dedup();
        for &w in &sc.next {
            let i = w as usize;
            sc.dist[i] = level;
            sc.sigma[i] = 0.0;
            sc.touched.push(w);
        }
        for &(v, w) in &sc.edges[start..] {
            sc.sigma[w as usize] += sc.sigma[v as usize];
        }
        sc.level_bounds.push(sc.edges.len());
        std::mem::swap(&mut sc.frontier, &mut sc.next);
    }
    for li in (0..sc.level_bounds.len()).rev() {
        let lo = if li == 0 { 0 } else { sc.level_bounds[li - 1] };
        let hi = sc.level_bounds[li];
        let edges = &sc.edges[lo..hi];
        let mut i = 0usize;
        while i < edges.len() {
            let v = edges[i].0 as usize;
            let sv = sc.sigma[v];
            let mut su = 0.0f64;
            let mut sk = 0.0f64;
            while i < edges.len() && edges[i].0 as usize == v {
                let w = edges[i].1 as usize;
                let ratio = sv / sc.sigma[w];
                su += ratio * (1.0 + sc.delta_u[w]);
                sk += ratio * (kw[w] + sc.delta_k[w]);
                i += 1;
            }
            sc.delta_u[v] += su;
            sc.delta_k[v] += sk;
        }
    }
    // reach = dist >= 0 minus the source itself; kw is an integer
    // attachment count, so this sum is exact in any order.
    let mut kk_world = 0.0f64;
    for &x in &sc.touched {
        let i = x as usize;
        if i != s {
            kk_world += kw[i];
            if kw[i] > 0.0 {
                sc.delta_k[i] += kw[i];
            }
        }
    }
    kk_world
}

/// Fold one source chunk into the three accumulators (`_brandes_chunk`).
/// Accumulation runs over `touched` only: every untouched `delta_*` slot
/// is exactly 0.0, so `x + 0.0` is a no-op and the per-element order of
/// the (one add per source) accumulation is preserved.
fn brandes_chunk(
    g: &BrandesGraph<'_>,
    sources: &[i32],
    u_out: &mut [f64],
    tu_out: &mut [f64],
    kk_out: &mut [f64],
) {
    let kw = g.kw;
    let n = g.indptr.len() - 1;
    let mut sc = BrandesScratch::new(n);
    for &s in sources {
        let s = s as usize;
        let kk_world = brandes_source_fold(g, s, &mut sc);
        // Standard Brandes never credits the source's own dependency
        // entry; KK's source-side self term comes from kk_world instead.
        sc.delta_u[s] = 0.0;
        sc.delta_k[s] = 0.0;
        for &x in &sc.touched {
            let i = x as usize;
            u_out[i] += sc.delta_u[i];
            tu_out[i] += sc.delta_k[i];
        }
        let k_s = kw[s];
        if k_s > 0.0 {
            for &x in &sc.touched {
                let i = x as usize;
                kk_out[i] += k_s * sc.delta_k[i];
            }
            kk_out[s] += k_s * kk_world;
        }
    }
}

/// Two-accumulator Brandes over every source in `sources`.
///
/// `U`/`TU`/`KK` follow the Python lane's disjoint unordered coverage
/// (U halved and KK halved on assembly; TU not). Sequential below
/// `PARALLEL_THRESHOLD` (or `force_parallel` for tests pinning seq/par
/// parity); otherwise rayon over `SOURCE_CHUNK` source chunks, each with
/// its own scratch + accumulators, summed once in chunk order.
pub fn brandes_fold(
    indptr: &[i32],
    indices: &[i32],
    kw: &[f64],
    is_core: &[u8],
    sources: &[i32],
    force_parallel: bool,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let g = BrandesGraph {
        indptr,
        indices,
        kw,
        is_core,
    };
    let n = indptr.len() - 1;
    if !force_parallel && sources.len() < PARALLEL_THRESHOLD {
        let mut u = vec![0.0; n];
        let mut tu = vec![0.0; n];
        let mut kk = vec![0.0; n];
        brandes_chunk(&g, sources, &mut u, &mut tu, &mut kk);
        return (u, tu, kk);
    }
    let parts: Vec<(Vec<f64>, Vec<f64>, Vec<f64>)> = sources
        .chunks(SOURCE_CHUNK)
        .collect::<Vec<_>>()
        .par_iter()
        .map(|chunk| {
            let mut u = vec![0.0; n];
            let mut tu = vec![0.0; n];
            let mut kk = vec![0.0; n];
            brandes_chunk(&g, chunk, &mut u, &mut tu, &mut kk);
            (u, tu, kk)
        })
        .collect();
    let mut u = vec![0.0; n];
    let mut tu = vec![0.0; n];
    let mut kk = vec![0.0; n];
    for (pu, ptu, pkk) in parts {
        for i in 0..n {
            u[i] += pu[i];
            tu[i] += ptu[i];
            kk[i] += pkk[i];
        }
    }
    (u, tu, kk)
}

/// BFS distances from `src` over the core-induced CSR, `-1` unreachable.
/// Mirrors `helpers/graph/l1_closeness.py::core_bfs` (integer distances,
/// so the two lanes agree exactly).
fn core_bfs_into(
    indptr: &[i32],
    indices: &[i32],
    src: usize,
    dist: &mut [i32],
    frontier: &mut Vec<u32>,
    next: &mut Vec<u32>,
) {
    dist.fill(-1);
    dist[src] = 0;
    frontier.clear();
    frontier.push(src as u32);
    let mut level: i32 = 0;
    while !frontier.is_empty() {
        level += 1;
        next.clear();
        for &v in frontier.iter() {
            let lo = indptr[v as usize] as usize;
            let hi = indptr[v as usize + 1] as usize;
            for &w in &indices[lo..hi] {
                let wu = w as usize;
                if dist[wu] < 0 {
                    dist[wu] = level;
                    next.push(w as u32);
                }
            }
        }
        std::mem::swap(frontier, next);
    }
}

/// Batched core BFS distances: one row per source, row width = n.
///
/// Sources are independent → rayon over them (`par_chunks_mut` writes the
/// flat row-major output in place, no per-row Vec to collect).
pub fn core_bfs_distances(indptr: &[i32], indices: &[i32], sources: &[i32]) -> Vec<i32> {
    let n = indptr.len() - 1;
    let mut out = vec![-1i32; sources.len() * n];
    out.par_chunks_mut(n)
        .zip(sources.par_iter())
        .for_each(|(row, &s)| {
            let mut frontier: Vec<u32> = Vec::with_capacity(n);
            let mut next: Vec<u32> = Vec::with_capacity(n);
            core_bfs_into(indptr, indices, s as usize, row, &mut frontier, &mut next);
        });
    out
}

/// One BFS from `src`, folding per-hop frontier sizes into `hist`, where
/// `hist[h - 1]` counts nodes at hop `h`. Returns the eccentricity (max
/// hop that gained nodes; 0 when nothing is reachable). `dist`/`hist`
/// must be `len(n)` (hop ≤ n-1, so one row is always enough); the caller
/// resets `hist[0..level]` before the next source (`level` may exceed the
/// returned ecc by one — the empty final level also touches the bucket).
fn hop_hist_into(
    indptr: &[i32],
    indices: &[i32],
    src: usize,
    dist: &mut [i32],
    hist: &mut [u64],
    frontier: &mut Vec<u32>,
    next: &mut Vec<u32>,
) -> u32 {
    dist.fill(-1);
    dist[src] = 0;
    frontier.clear();
    frontier.push(src as u32);
    let mut level: usize = 0;
    while !frontier.is_empty() {
        level += 1;
        next.clear();
        for &v in frontier.iter() {
            let lo = indptr[v as usize] as usize;
            let hi = indptr[v as usize + 1] as usize;
            for &w in &indices[lo..hi] {
                let wu = w as usize;
                if dist[wu] < 0 {
                    dist[wu] = level as i32;
                    next.push(w as u32);
                }
            }
        }
        hist[level - 1] += next.len() as u64;
        std::mem::swap(frontier, next);
    }
    (level - 1) as u32
}

/// Per-source fold results from one chunk of sources: `hist` holds the
/// rows concatenated, each trimmed to its own eccentricity (bucket `b` of
/// a row counts hop `b + 1`).
struct HopHistChunk {
    reach: Vec<u64>,
    sum_d: Vec<u64>,
    ecc: Vec<u32>,
    hist: Vec<u64>,
}

const HOP_CHUNK: usize = 256;

/// Batched per-source BFS hop-histogram fold — the all-universe stamp
/// reduction moved into the BFS (proposal rust_simd_cosine_hop_histogram
/// S2). One pass over the graph per source; no distance row is ever
/// materialized. Returns `(reach, sum_d, ecc, hist_flat, width)`:
/// per source `reach` counts reachable nodes (self excluded), `sum_d` is
/// the exact integer distance sum over those pairs, `ecc` the max hop,
/// and `hist_flat` is the row-major `[sources.len(), width]` histogram —
/// bucket `b` of a row counts hop `b + 1`, rows shorter than `width`
/// zero-padded. `width` is the global max eccentricity (0 when no source
/// reaches anything). Exact integers only; Python keeps the float
/// formulas (`cnt @ (1.0 / hops)`, WF closeness) so each has one
/// definition.
pub fn hop_hist_fold(
    indptr: &[i32],
    indices: &[i32],
    sources: &[i32],
) -> (Vec<u64>, Vec<u64>, Vec<u32>, Vec<u64>, usize) {
    let k = sources.len();
    let parts: Vec<HopHistChunk> = sources
        .par_chunks(HOP_CHUNK)
        .map(|chunk| {
            let n = indptr.len() - 1;
            let mut dist = vec![-1i32; n];
            let mut scratch = vec![0u64; n];
            let mut frontier: Vec<u32> = Vec::with_capacity(n);
            let mut next: Vec<u32> = Vec::with_capacity(n);
            let mut out = HopHistChunk {
                reach: Vec::with_capacity(chunk.len()),
                sum_d: Vec::with_capacity(chunk.len()),
                ecc: Vec::with_capacity(chunk.len()),
                hist: Vec::new(),
            };
            for &s in chunk {
                let ecc = hop_hist_into(
                    indptr,
                    indices,
                    s as usize,
                    &mut dist,
                    &mut scratch,
                    &mut frontier,
                    &mut next,
                );
                let e_us = ecc as usize;
                let reach: u64 = scratch[..e_us].iter().sum();
                let sum_d: u64 = scratch[..e_us]
                    .iter()
                    .enumerate()
                    .map(|(h, c)| ((h + 1) as u64) * c)
                    .sum();
                out.reach.push(reach);
                out.sum_d.push(sum_d);
                out.ecc.push(ecc);
                out.hist.extend_from_slice(&scratch[..e_us]);
                for x in &mut scratch[..e_us] {
                    *x = 0;
                }
            }
            out
        })
        .collect();
    let mut reach = Vec::with_capacity(k);
    let mut sum_d = Vec::with_capacity(k);
    let mut ecc = Vec::with_capacity(k);
    let mut hist_all = Vec::new();
    for p in parts {
        reach.extend_from_slice(&p.reach);
        sum_d.extend_from_slice(&p.sum_d);
        ecc.extend_from_slice(&p.ecc);
        hist_all.extend_from_slice(&p.hist);
    }
    let width = ecc.iter().copied().max().unwrap_or(0) as usize;
    let mut hist_flat = vec![0u64; k * width];
    let mut off = 0usize;
    for (i, &e) in ecc.iter().enumerate() {
        let e_us = e as usize;
        hist_flat[i * width..i * width + e_us].copy_from_slice(&hist_all[off..off + e_us]);
        off += e_us;
    }
    (reach, sum_d, ecc, hist_flat, width)
}

/// Two-accumulator Brandes fold over a batch of core sources.
///
/// `indptr`/`indices` are the FULL projection CSR (both directions) and
/// `is_core` (0/1, one entry per node) restricts the BFS to the 2-core,
/// exactly like the numpy lane. `kw` is the per-attachment tree weight.
/// Returns `(U, TU, KK)`, each `float64[n]`, to be assembled by the
/// caller as `U/2 + TU + KK/2`. `force_parallel=True` runs the rayon lane
/// even for small batches (tests pin seq/par parity).
#[pyfunction]
#[pyo3(signature = (indptr, indices, kw, is_core, sources, force_parallel=false))]
#[allow(clippy::type_complexity)] // 3 numpy arrays — the API shape
fn brandes_fold_sources<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    kw: PyReadonlyArray1<'py, f64>,
    is_core: PyReadonlyArray1<'py, u8>,
    sources: PyReadonlyArray1<'py, i32>,
    force_parallel: bool,
) -> PyResult<(
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
)> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    let kwv: &[f64] = kw.as_slice()?;
    let icv: &[u8] = is_core.as_slice()?;
    let srcs: &[i32] = sources.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if kwv.len() != n {
        return Err(PyValueError::new_err("kw must have one entry per node"));
    }
    if icv.len() != n {
        return Err(PyValueError::new_err(
            "is_core must have one entry per node",
        ));
    }
    if srcs.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("sources out of range"));
    }
    let (u, tu, kk) = py.detach(|| brandes_fold(ip, ix, kwv, icv, srcs, force_parallel));
    Ok((
        ndarray::Array1::from(u).into_pyarray(py),
        ndarray::Array1::from(tu).into_pyarray(py),
        ndarray::Array1::from(kk).into_pyarray(py),
    ))
}

/// Return shape of `hop_hist_sources`: per-source `(reach, sum_d, ecc)`
/// plus the row-major hop histogram — exact integers only.
type HopHistArrays<'py> = (
    Bound<'py, PyArray1<u64>>,
    Bound<'py, PyArray1<u64>>,
    Bound<'py, PyArray1<u32>>,
    Bound<'py, PyArray2<u64>>,
);

/// Batched per-source BFS hop-histogram fold (see `hop_hist_fold`):
/// `(reach: uint64[k], sum_d: uint64[k], ecc: uint32[k],
/// hist: uint64[k, width])`, exact integers only. The all-universe stamp
/// lane derives the float aggregates in Python so the formulas keep one
/// definition (`helpers/graph/scipy_bridge.py`).
#[pyfunction]
fn hop_hist_sources<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    indices: PyReadonlyArray1<'py, i32>,
    sources: PyReadonlyArray1<'py, i32>,
) -> PyResult<HopHistArrays<'py>> {
    let ip: &[i32] = indptr.as_slice()?;
    let ix: &[i32] = indices.as_slice()?;
    let srcs: &[i32] = sources.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "indptr must carry at least the [0] terminator",
        ));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    let n = ip.len() - 1;
    if *ip.last().unwrap() as usize != ix.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(indices)"));
    }
    if ix.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("indices out of range"));
    }
    if srcs.iter().any(|&v| v < 0 || v as usize >= n) {
        return Err(PyValueError::new_err("sources out of range"));
    }
    let (reach, sum_d, ecc, hist, width) = py.detach(|| hop_hist_fold(ip, ix, srcs));
    let k = srcs.len();
    let reach_arr = ndarray::Array1::from(reach);
    let sum_arr = ndarray::Array1::from(sum_d);
    let ecc_arr = ndarray::Array1::from(ecc);
    let hist_arr = ndarray::Array2::from_shape_vec((k, width), hist)
        .map_err(|e| PyValueError::new_err(format!("hist shape: {e}")))?;
    Ok((
        PyArray1::from_owned_array(py, reach_arr),
        PyArray1::from_owned_array(py, sum_arr),
        PyArray1::from_owned_array(py, ecc_arr),
        PyArray2::from_owned_array(py, hist_arr),
    ))
}

/// Per-order `(mean, population std)` of the cross-edge pair census over
/// `reps` pre-dealt replicates, as a flat `f64[2 * n_orders]`:
/// `[mean_0, std_0, mean_1, std_1, ...]` in the caller's order sequence.
///
/// Contract mirrors `helpers/graph/hyper_motifs.py::configuration_null`'s
/// census half exactly: each replicate is a postings list
/// (`offsets[e]..offsets[e+1]` = the edge ids incident to node `e`);
/// every unordered edge pair sharing a member accumulates +1; a pair with
/// total shared >= k counts toward order k. The RNG/deal stays in Python
/// (the shared-stream parity contract) — this kernel only counts, so its
/// output is bit-identical to the oracle's `pairs_ge_k` per replicate.
///
/// std is POPULATION std (ddof=0), matching `np.array(vals).std()`.
#[pyfunction]
fn motif_null_census<'py>(
    py: Python<'py>,
    offsets: PyReadonlyArray1<'py, i32>,
    postings: PyReadonlyArray1<'py, i32>,
    rep_offsets: PyReadonlyArray1<'py, i32>,
    orders: PyReadonlyArray1<'py, i32>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let offs: &[i32] = offsets.as_slice()?;
    let post: &[i32] = postings.as_slice()?;
    let reps: &[i32] = rep_offsets.as_slice()?;
    let ords: &[i32] = orders.as_slice()?;
    if offs.is_empty() {
        return Err(PyValueError::new_err(
            "offsets must carry at least one terminator",
        ));
    }
    if offs.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("offsets must be non-decreasing"));
    }
    if *offs.last().unwrap() as usize != post.len() {
        return Err(PyValueError::new_err(
            "offsets[-1] must equal len(postings)",
        ));
    }
    if reps.len() < 2 {
        return Err(PyValueError::new_err(
            "rep_offsets needs [start, end] at minimum",
        ));
    }
    if reps.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("rep_offsets must be non-decreasing"));
    }
    if ords.iter().any(|&k| k < 1) {
        return Err(PyValueError::new_err("orders must be >= 1"));
    }
    let max_k = ords.iter().copied().max().unwrap_or(1) as usize;
    let counts = py.detach(|| motif_null_counts(offs, post, reps, max_k));
    let n_reps = reps.len() - 1;
    let mut out = Vec::with_capacity(2 * ords.len());
    for &k in ords {
        let k = k as usize;
        let vals: Vec<f64> = counts.iter().map(|row| row[k - 1] as f64).collect();
        let mean = vals.iter().sum::<f64>() / n_reps.max(1) as f64;
        let var = vals.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / n_reps.max(1) as f64;
        out.push(mean);
        out.push(var.sqrt());
    }
    Ok(PyArray1::from_owned_array(py, ndarray::Array1::from(out)))
}

/// Per-replicate per-order `pairs_ge_k` counts: `counts[rep][k-1]`
/// (`max_k` entries per row; the caller passes the largest requested
/// order, so any order is exact, not a capped tail bucket).
pub fn motif_null_counts(offs: &[i32], post: &[i32], reps: &[i32], max_k: usize) -> Vec<Vec<u32>> {
    let max_k = max_k.max(1);
    let mut out = Vec::with_capacity(reps.len() - 1);
    for w in reps.windows(2) {
        let (lo, hi) = (w[0] as usize, w[1] as usize);
        // pair shared-count map: key = (min_e, max_e) packed u64.
        let mut shared: std::collections::HashMap<u64, u32> = std::collections::HashMap::new();
        for node in lo..hi {
            let a = offs[node] as usize;
            let b = offs[node + 1] as usize;
            for i in a..b {
                for j in (i + 1)..b {
                    let (x, y) = (post[i] as u32, post[j] as u32);
                    let key = if x < y {
                        ((x as u64) << 32) | y as u64
                    } else {
                        ((y as u64) << 32) | x as u64
                    };
                    *shared.entry(key).or_insert(0) += 1;
                }
            }
        }
        // hist[c] = pairs sharing exactly c members (c capped at max_k;
        // a pair sharing more than max_k still counts for every order).
        let mut hist = vec![0u32; max_k + 1];
        for &c in shared.values() {
            hist[(c as usize).min(max_k)] += 1;
        }
        // pairs_ge_k = sum of hist[c] for c >= k (k <= max_k).
        let mut row = vec![0u32; max_k];
        for k in 1..=max_k {
            row[k - 1] = hist[k..].iter().sum();
        }
        out.push(row);
    }
    out
}

/// Windowed-shingle local affinity over aligned windows: for each pair of
/// documents `(a, b)` returns `(max_num, max_den, mean_num, mean_den)` as
/// EXACT reduced rationals, flattened row-major
/// `u64[4 * n_pairs]`.
///
/// Contract mirrors `Mojo/bench/mojo_window_shingles.py` (the golden
/// oracle) exactly: tokens are (already lowercased and) split into
/// contiguous windows of `width` (final window clamped); a window's
/// token multiset is deduped; window Jaccard is `shared / union` over
/// unique tokens (empty union = 0/1); aligned pairs are the first
/// `min(count_a, count_b)` windows. `max` is the max Jaccard, `mean`
/// the mean, both reduced by gcd.
///
/// `tok_offsets`/`tokens` carry the per-doc token arrays (doc d is
/// `tokens[tok_offsets[d]..tok_offsets[d+1]]` as INTEGER token ids, so
/// callers can map strings → ids once); `pairs` lists the `(a, b)`
/// document ids to score, in output order.
#[pyfunction]
fn window_shingle_affinity<'py>(
    py: Python<'py>,
    tok_offsets: PyReadonlyArray1<'py, i32>,
    tokens: PyReadonlyArray1<'py, i32>,
    pairs: PyReadonlyArray2<'py, i32>,
    width: i32,
) -> PyResult<Bound<'py, PyArray1<u64>>> {
    let offs: &[i32] = tok_offsets.as_slice()?;
    let toks: &[i32] = tokens.as_slice()?;
    let pair_view = pairs.as_array();
    if width < 1 {
        return Err(PyValueError::new_err("width must be >= 1"));
    }
    if offs.is_empty() {
        return Err(PyValueError::new_err(
            "tok_offsets must carry at least one terminator",
        ));
    }
    if offs.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("tok_offsets must be non-decreasing"));
    }
    if *offs.last().unwrap() as usize != toks.len() {
        return Err(PyValueError::new_err(
            "tok_offsets[-1] must equal len(tokens)",
        ));
    }
    if pair_view.ncols() != 2 {
        return Err(PyValueError::new_err("pairs must be int32[n, 2]"));
    }
    let n_docs = offs.len() - 1;
    let mut flat_pairs: Vec<(usize, usize)> = Vec::with_capacity(pair_view.nrows());
    for row in pair_view.rows() {
        let (a, b) = (row[0], row[1]);
        if a < 0 || b < 0 || a as usize >= n_docs || b as usize >= n_docs {
            return Err(PyValueError::new_err("pair document id out of range"));
        }
        flat_pairs.push((a as usize, b as usize));
    }
    let width = width as usize;
    let out = py.detach(|| shingle_affinity_rows(offs, toks, &flat_pairs, width));
    Ok(PyArray1::from_owned_array(py, ndarray::Array1::from(out)))
}

/// One window's deduped token list: unique ids in first-seen order.
fn unique_window(toks: &[i32], lo: usize, hi: usize) -> Vec<i32> {
    let mut seen: Vec<i32> = Vec::with_capacity(hi - lo);
    for &t in &toks[lo..hi] {
        if !seen.contains(&t) {
            seen.push(t);
        }
    }
    seen
}

/// Reduced `(num, den)` of `shared/union` for two windows (0/1 on an
/// empty union).
fn window_jaccard(a: &[i32], b: &[i32]) -> (u64, u64) {
    let shared = a.iter().filter(|t| b.contains(t)).count() as u64;
    let union = a.len() as u64 + b.len() as u64 - shared;
    if union == 0 {
        return (0, 1);
    }
    let g = gcd(shared, union);
    (shared / g, union / g)
}

fn gcd(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let t = a % b;
        a = b;
        b = t;
    }
    a
}

fn shingle_affinity_rows(
    offs: &[i32],
    toks: &[i32],
    pairs: &[(usize, usize)],
    width: usize,
) -> Vec<u64> {
    let doc = |d: usize| &toks[offs[d] as usize..offs[d + 1] as usize];
    let mut out = Vec::with_capacity(4 * pairs.len());
    for &(a, b) in pairs {
        let (ta, tb) = (doc(a), doc(b));
        let n_wins = |n: usize| if n == 0 { 0 } else { n.div_ceil(width) };
        let wins = n_wins(ta.len()).min(n_wins(tb.len()));
        if wins == 0 {
            out.extend_from_slice(&[0, 1, 0, 1]);
            continue;
        }
        let mut mx: Option<(u64, u64)> = None;
        let mut sum = (0u64, 1u64);
        for w in 0..wins {
            let (la, ha) = (w * width, ((w + 1) * width).min(ta.len()));
            let (lb, hb) = (w * width, ((w + 1) * width).min(tb.len()));
            let (num, den) = window_jaccard(&unique_window(ta, la, ha), &unique_window(tb, lb, hb));
            // max by cross-multiplication (exact); first value seeds it
            // exactly like Python's max() over the list.
            mx = Some(match mx {
                None => (num, den),
                Some((mn, md)) if num * md > mn * den => (num, den),
                Some(cur) => cur,
            });
            // sum += num/den (unreduced add, reduce at the end)
            sum = (sum.0 * den + num * sum.1, sum.1 * den);
        }
        let (mx_num, mx_den) = mx.unwrap_or((0, 1));
        // mean = sum / wins, reduced
        let mean_den = sum.1 * wins as u64;
        let g = gcd(sum.0, mean_den);
        out.extend_from_slice(&[mx_num, mx_den, sum.0 / g, mean_den / g]);
    }
    out
}

/// AVX2 fast path for the FA2 repulsion scan (x86-64-v3; the abi3 .so is
/// box-local by build.rustflags, guarded at runtime by
/// `is_x86_feature_detected`). Arithmetic order matches the scalar path
/// cell for cell (mul/add only — no FMA contraction), so the two paths
/// produce identical bits; only j is processed 8 lanes at a time and the
/// per-row reduction is a fixed 8-lane pairwise fold (deterministic, and
/// numpy's pairwise reduction differs anyway — see the parity note on
/// the pyfunction).
///
/// `axv`/`ayv`/`sqmv`/`aszv` are the de-interleaved per-anchor columns
/// built once per call. `self_j` is the caller's per-row self column
/// (`usize::MAX` = none); its cell is zeroed after the scan, before the
/// reduction.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
unsafe fn fa2_rows_avx2(
    pos: &[f32],
    axv: &[f32],
    ayv: &[f32],
    sqmv: &[f32],
    aszv: &[f32],
    sizes: &[f32],
    anchors: &[i64],
    anchored: bool,
    lo: usize,
    hi: usize,
    k2: f32,
    k8: f32,
    epsf: f32,
    scratch: &mut [f32],
    fsum: &mut [f32],
    fx: &mut [f32],
    fy: &mut [f32],
) {
    use std::arch::x86_64::*;
    let m = axv.len();
    let n8 = m - (m % 8);
    let neg2 = _mm256_set1_ps(-2.0);
    let one = _mm256_set1_ps(1.0);
    for (ri, i) in (lo..hi).enumerate() {
        let x = pos[2 * i];
        let y = pos[2 * i + 1];
        let rsq = x * x + y * y;
        let si = sizes[i];
        let vx = _mm256_set1_ps(x);
        let vy = _mm256_set1_ps(y);
        let vrsq = _mm256_set1_ps(rsq);
        let vsi = _mm256_set1_ps(si);
        let vk2 = _mm256_set1_ps(k2);
        let vk8 = _mm256_set1_ps(k8);
        let veps = _mm256_set1_ps(epsf);
        let vneg2 = neg2;
        let vone = one;
        for jb in (0..n8).step_by(8) {
            unsafe {
                let ax = _mm256_loadu_ps(axv.as_ptr().add(jb));
                let ay = _mm256_loadu_ps(ayv.as_ptr().add(jb));
                let sm = _mm256_loadu_ps(sqmv.as_ptr().add(jb));
                let d2r = _mm256_add_ps(
                    _mm256_add_ps(
                        _mm256_mul_ps(
                            vneg2,
                            _mm256_add_ps(_mm256_mul_ps(vx, ax), _mm256_mul_ps(vy, ay)),
                        ),
                        sm,
                    ),
                    vrsq,
                );
                let d2 = _mm256_max_ps(d2r, veps);
                let inv = _mm256_div_ps(vone, d2);
                let ss = _mm256_add_ps(vsi, _mm256_loadu_ps(aszv.as_ptr().add(jb)));
                let ov = _mm256_max_ps(_mm256_sub_ps(ss, _mm256_sqrt_ps(d2)), _mm256_setzero_ps());
                let lt = _mm256_cmp_ps(d2, _mm256_mul_ps(ss, ss), _CMP_LT_OS);
                let ovl = _mm256_blendv_ps(_mm256_setzero_ps(), ov, lt);
                let f = _mm256_add_ps(
                    _mm256_mul_ps(vk2, inv),
                    _mm256_mul_ps(_mm256_mul_ps(ovl, vk8), inv),
                );
                _mm256_storeu_ps(scratch.as_mut_ptr().add(jb), f);
            }
        }
        for j in n8..m {
            let ax = axv[j];
            let ay = ayv[j];
            let d2r = (-2.0f32) * (x * ax + y * ay) + sqmv[j] + rsq;
            let d2 = d2r.max(epsf);
            let inv = 1.0f32 / d2;
            let ss = si + aszv[j];
            let ov = (ss - d2.sqrt()).max(0.0f32);
            let ovl = if d2 < ss * ss { ov } else { 0.0f32 };
            scratch[j] = k2 * inv + (ovl * k8) * inv;
        }
        // Self-term: diagonal in unanchored mode, binary search in the
        // sorted anchor subset otherwise. Zeroed AFTER the scan, matching
        // the numpy lane's fixed order (S1 2026-11-29: overlap first, self
        // zero last — the truly-zero self term).
        let self_j = if anchored {
            anchors.binary_search(&(i as i64)).unwrap_or(usize::MAX)
        } else {
            i
        };
        if self_j < m {
            scratch[self_j] = 0.0;
        }
        // 8-lane accumulators, then a fixed pairwise horizontal fold —
        // deterministic regardless of which worker ran the row.
        let mut accs = _mm256_setzero_ps();
        let mut accx = _mm256_setzero_ps();
        let mut accy = _mm256_setzero_ps();
        for jb in (0..n8).step_by(8) {
            unsafe {
                let f = _mm256_loadu_ps(scratch.as_ptr().add(jb));
                accs = _mm256_add_ps(accs, f);
                accx = _mm256_add_ps(
                    accx,
                    _mm256_mul_ps(f, _mm256_loadu_ps(axv.as_ptr().add(jb))),
                );
                accy = _mm256_add_ps(
                    accy,
                    _mm256_mul_ps(f, _mm256_loadu_ps(ayv.as_ptr().add(jb))),
                );
            }
        }
        let (hs, hx, hy) = unsafe {
            (
                horizontal_sum(accs),
                horizontal_sum(accx),
                horizontal_sum(accy),
            )
        };
        let (mut s, mut ax_acc, mut ay_acc) = (hs, hx, hy);
        for j in n8..m {
            let f = scratch[j];
            s += f;
            ax_acc += f * axv[j];
            ay_acc += f * ayv[j];
        }
        fsum[ri] = s;
        fx[ri] = ax_acc;
        fy[ri] = ay_acc;
    }
}

#[target_feature(enable = "avx2")]
unsafe fn horizontal_sum(v: std::arch::x86_64::__m256) -> f32 {
    use std::arch::x86_64::*;
    let a = _mm256_extractf128_ps(v, 0);
    let b = _mm256_extractf128_ps(v, 1);
    let lo = _mm_add_ps(a, b); // lanes 0..3 + lanes 4..7
    let mut t = [0f32; 4];
    unsafe { _mm_storeu_ps(t.as_mut_ptr(), lo) };
    (t[0] + t[1]) + (t[2] + t[3])
}

/// Fused ForceAtlas2 repulsion for one iteration (wall_time_reclaim S1).
///
/// Replaces the per-chunk numpy loop in `helpers/graph/layout.py`
/// `compute_positions_fa2`: for every node i and every anchor j it
/// computes the inverse-square factor k²/d², zeroes the self term (after
/// the overlap pass — the numpy lane's fixed order), adds the overlap
/// correction where d² < (s_i+s_j)², and folds
/// `force_i = pos_i * Σ_j factor − Σ_j factor * apos_j` (the linear-form
/// repulsion the numpy path derives in its comment block).
///
/// Parity contract (operator ruling 2026-11-29): the 600-iteration solve
/// is chaotic — float32 ulp differences (BLAS-vs-elementwise d²,
/// summation order) grow into per-node jitter — so the engines are NOT
/// bit-identical. What IS pinned: deterministic replay (same inputs ->
/// identical positions, rayon splits rows disjointly and the fold order
/// is fixed), and geometry parity (0.9997 pairwise-distance correlation
/// on the live graph). The sidecar's `engine` field keeps the two lanes'
/// layouts separate.
///
/// `anchor_idx` is the SORTED per-iteration anchor subset (empty slice =
/// unanchored full-repulsion mode, where the self term is the diagonal).
/// The output array must be preallocated (n, 2) float32 and is written
/// row-range disjointly, so the rayon split is deterministic.
#[pyfunction]
#[pyo3(signature = (pos, apos, sizes, asizes, anchor_idx, k, eps, chunk_size))]
#[allow(clippy::too_many_arguments)]
fn fa2_repulsion_force<'py>(
    py: Python<'py>,
    pos: PyReadonlyArray2<'py, f32>,
    apos: PyReadonlyArray2<'py, f32>,
    sizes: PyReadonlyArray1<'py, f32>,
    asizes: PyReadonlyArray1<'py, f32>,
    anchor_idx: PyReadonlyArray1<'py, i64>,
    k: f64,
    eps: f64,
    chunk_size: usize,
) -> PyResult<Bound<'py, PyArray2<f32>>> {
    let pos: &[f32] = pos.as_slice()?;
    let apos: &[f32] = apos.as_slice()?;
    let sizes: &[f32] = sizes.as_slice()?;
    let asizes: &[f32] = asizes.as_slice()?;
    let anchors: &[i64] = anchor_idx.as_slice()?;
    let n = pos.len() / 2;
    if n == 0 {
        return Ok(PyArray2::<f32>::zeros(py, (0, 2), false));
    }
    if pos.len() != 2 * n || !apos.len().is_multiple_of(2) || sizes.len() != n {
        return Err(PyValueError::new_err(
            "fa2: shape mismatch (pos/apos/sizes)",
        ));
    }
    if !apos.is_empty() && asizes.len() != apos.len() / 2 {
        return Err(PyValueError::new_err("fa2: shape mismatch (asizes)"));
    }
    let m = apos.len() / 2;
    let anchored = !anchors.is_empty();
    if anchored && anchors.windows(2).any(|w| w[0] >= w[1]) {
        return Err(PyValueError::new_err(
            "fa2: anchor_idx must be strictly sorted",
        ));
    }
    if !anchored && m != n {
        return Err(PyValueError::new_err(
            "fa2: unanchored mode requires apos == pos",
        ));
    }
    let k2 = (k * k) as f32;
    let k8 = (k * 8.0) as f32;
    let epsf = eps as f32;
    let chunk = chunk_size.max(1);
    // Per-anchor de-interleaved columns — contiguous 8-lane loads for the
    // AVX2 path; the scalar fallback reads them too (same values).
    let mut axv = vec![0f32; m];
    let mut ayv = vec![0f32; m];
    let mut sqmv = vec![0f32; m];
    let mut aszv = vec![0f32; m];
    for j in 0..m {
        let ax = apos[2 * j];
        let ay = apos[2 * j + 1];
        axv[j] = ax;
        ayv[j] = ay;
        sqmv[j] = ax * ax + ay * ay;
        aszv[j] = asizes[j];
    }
    let avx2 = std::arch::is_x86_feature_detected!("avx2");
    // Per-row-chunk force rows. Rows are independent and write disjoint
    // ranges, so parallel == sequential bit-for-bit. Each rayon worker
    // owns its output chunk exclusively (par_chunks_mut).
    let mut out = vec![0f32; 2 * n];
    out.par_chunks_mut(2 * chunk)
        .enumerate()
        .for_each(|(ci, sl)| {
            let lo = ci * chunk;
            let width = sl.len() / 2;
            let hi = lo + width;
            let mut scratch = vec![0f32; m];
            let mut fx = vec![0f32; width];
            let mut fy = vec![0f32; width];
            let mut fsum = vec![0f32; width];
            if avx2 {
                unsafe {
                    fa2_rows_avx2(
                        pos,
                        &axv,
                        &ayv,
                        &sqmv,
                        &aszv,
                        sizes,
                        anchors,
                        anchored,
                        lo,
                        hi,
                        k2,
                        k8,
                        epsf,
                        &mut scratch,
                        &mut fsum,
                        &mut fx,
                        &mut fy,
                    );
                }
            } else {
                fa2_rows_scalar(
                    pos,
                    &axv,
                    &ayv,
                    &sqmv,
                    &aszv,
                    sizes,
                    anchors,
                    anchored,
                    lo,
                    hi,
                    k2,
                    k8,
                    epsf,
                    &mut scratch,
                    &mut fsum,
                    &mut fx,
                    &mut fy,
                );
            }
            for (ri, i) in (lo..hi).enumerate() {
                sl[2 * ri] = pos[2 * i] * fsum[ri] - fx[ri];
                sl[2 * ri + 1] = pos[2 * i + 1] * fsum[ri] - fy[ri];
            }
        });
    let arr = out.into_pyarray(py);
    arr.reshape([n, 2])
}

/// Scalar row scan — the portable fallback (non-x86 or no AVX2). Same
/// arithmetic order as the AVX2 path cell for cell.
#[allow(clippy::too_many_arguments)]
fn fa2_rows_scalar(
    pos: &[f32],
    axv: &[f32],
    ayv: &[f32],
    sqmv: &[f32],
    aszv: &[f32],
    sizes: &[f32],
    anchors: &[i64],
    anchored: bool,
    lo: usize,
    hi: usize,
    k2: f32,
    k8: f32,
    epsf: f32,
    scratch: &mut [f32],
    fsum: &mut [f32],
    fx: &mut [f32],
    fy: &mut [f32],
) {
    let m = axv.len();
    for (ri, i) in (lo..hi).enumerate() {
        let x = pos[2 * i];
        let y = pos[2 * i + 1];
        let rsq = x * x + y * y;
        let si = sizes[i];
        for j in 0..m {
            let d2r = (-2.0f32) * (x * axv[j] + y * ayv[j]) + sqmv[j] + rsq;
            let d2 = d2r.max(epsf);
            let inv = 1.0f32 / d2;
            let ss = si + aszv[j];
            let ov = (ss - d2.sqrt()).max(0.0f32);
            let ovl = if d2 < ss * ss { ov } else { 0.0f32 };
            // numpy order: k²·inv, then += (ov·8k)·inv — kept separate so
            // the non-overlap cells are bit-identical to numpy.
            scratch[j] = k2 * inv + (ovl * k8) * inv;
        }
        let self_j = if anchored {
            anchors.binary_search(&(i as i64)).unwrap_or(usize::MAX)
        } else {
            i
        };
        if self_j < m {
            scratch[self_j] = 0.0;
        }
        let mut s = 0f32;
        let mut ax_acc = 0f32;
        let mut ay_acc = 0f32;
        for j in 0..m {
            let f = scratch[j];
            s += f;
            ax_acc += f * axv[j];
            ay_acc += f * ayv[j];
        }
        fsum[ri] = s;
        fx[ri] = ax_acc;
        fy[ri] = ay_acc;
    }
}

// ---------------------------------------------------------------------------
// Hypergraph core-periphery MLE (proposal python_rust_duckdb_expansion S1)
// ---------------------------------------------------------------------------

/// CPython-compatible MT19937 random source for the core-periphery sweep.
///
/// Reproduces `random.Random(seed)` in CPython: `init_by_array` seeding from
/// little-endian 32-bit words, `getrandbits`, `_randbelow_with_getrandbits`,
/// `shuffle`, and `sample(range(n), 2)` (pool branch for `n <= 21`, set
/// branch above). Exact stream parity keeps the kernel bit-equal to the
/// Python oracle for a fixed seed, so warm maintenance values stay stable.
struct Mt19937 {
    state: [u32; 624],
    index: usize,
}

impl Mt19937 {
    fn new(seed: u64) -> Self {
        let mut rng = Self {
            state: [0u32; 624],
            index: 0,
        };
        let mut key: Vec<u32> = Vec::new();
        let mut v = seed;
        if v == 0 {
            key.push(0);
        } else {
            while v > 0 {
                key.push((v & 0xffff_ffff) as u32);
                v >>= 32;
            }
        }
        rng.init_by_array(&key);
        rng
    }

    fn init_genrand(&mut self, s: u32) {
        self.state[0] = s;
        for i in 1..624 {
            self.state[i] = 1_812_433_253u32
                .wrapping_mul(self.state[i - 1] ^ (self.state[i - 1] >> 30))
                .wrapping_add(i as u32);
        }
        self.index = 624;
    }

    fn init_by_array(&mut self, key: &[u32]) {
        self.init_genrand(19_650_218);
        let key_len = key.len().max(1);
        let n = 624usize;
        let mut i = 1usize;
        let mut j = 0usize;
        let mut k = n.max(key_len);
        while k > 0 {
            self.state[i] = (self.state[i]
                ^ ((self.state[i - 1] ^ (self.state[i - 1] >> 30)).wrapping_mul(1_664_525)))
            .wrapping_add(key[j])
            .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= n {
                self.state[0] = self.state[n - 1];
                i = 1;
            }
            if j >= key_len {
                j = 0;
            }
            k -= 1;
        }
        k = n - 1;
        while k > 0 {
            self.state[i] = (self.state[i]
                ^ ((self.state[i - 1] ^ (self.state[i - 1] >> 30)).wrapping_mul(1_566_083_941)))
            .wrapping_sub(i as u32);
            i += 1;
            if i >= n {
                self.state[0] = self.state[n - 1];
                i = 1;
            }
            k -= 1;
        }
        self.state[0] = 0x8000_0000;
    }

    fn next_u32(&mut self) -> u32 {
        if self.index >= 624 {
            for kk in 0..624 {
                let y = (self.state[kk] & 0x8000_0000) | (self.state[(kk + 1) % 624] & 0x7fff_ffff);
                let mut next = self.state[(kk + 397) % 624] ^ (y >> 1);
                if y & 1 != 0 {
                    next ^= 0x9908_b0df;
                }
                self.state[kk] = next;
            }
            self.index = 0;
        }
        let mut y = self.state[self.index];
        self.index += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^= y >> 18;
        y
    }

    fn getrandbits(&mut self, k: u32) -> u32 {
        if k == 0 {
            return 0;
        }
        self.next_u32() >> (32 - k)
    }

    fn randbelow(&mut self, n: u32) -> u32 {
        let k = 32 - n.leading_zeros();
        let mut r = self.getrandbits(k);
        while r >= n {
            r = self.getrandbits(k);
        }
        r
    }

    fn shuffle(&mut self, x: &mut [usize]) {
        for i in (1..x.len()).rev() {
            let j = self.randbelow((i + 1) as u32) as usize;
            x.swap(i, j);
        }
    }

    /// `random.Random.sample(range(n), 2)`: CPython's `sample` uses a
    /// 21-slot pool for small populations and a rejection set above that.
    fn sample_two(&mut self, n: usize) -> (usize, usize) {
        const SETSIZE: usize = 21;
        if n <= SETSIZE {
            let mut pool: Vec<usize> = (0..n).collect();
            let j0 = self.randbelow(n as u32) as usize;
            let first = pool[j0];
            pool[j0] = pool[n - 1];
            let j1 = self.randbelow((n - 1) as u32) as usize;
            (first, pool[j1])
        } else {
            let first = self.randbelow(n as u32);
            let mut second = self.randbelow(n as u32);
            while second == first {
                second = self.randbelow(n as u32);
            }
            (first as usize, second as usize)
        }
    }
}

/// `transition_values` from `helpers/graph/core_periphery_mle.py`: piecewise
/// linear coreness profile over ranks 1..=n_nodes.
fn core_periphery_transition(n_nodes: usize, a: f64, b: f64) -> Vec<f64> {
    let n = n_nodes as f64;
    let breakpoint = (b * n).floor();
    let one_minus_a = 1.0 - a;
    let mut local = vec![0.0f64; n_nodes];
    for (i, slot) in local.iter_mut().enumerate() {
        let rank = (i + 1) as f64;
        let second =
            ((rank - breakpoint) * one_minus_a) / (2.0 * (n - breakpoint)) + (1.0 + a) / 2.0;
        *slot = if breakpoint > 0.0 && rank <= breakpoint {
            (rank * one_minus_a) / (2.0 * breakpoint)
        } else {
            second
        };
    }
    local
}

/// Pure-Rust core-periphery MLE sweep.
///
/// `indptr`/`members` are the hyperedge CSR over node ids `0..n_nodes`,
/// `ab` holds `n_iter` pairs of `(a, b)` uniforms drawn in Python by the
/// caller's `np.random.default_rng(seed)` (preserving the numpy PCG64
/// stream), and `seed` seeds the CPython-compatible MT19937 stream used by
/// `shuffle` and `sample`. Returns per-node coreness normalised by the
/// maximum. Mirrors `helpers/graph/core_periphery_mle.py::core_periphery_mle`.
#[allow(clippy::too_many_arguments)]
pub fn core_periphery_sweep(
    indptr: &[i32],
    members: &[i32],
    n_nodes: usize,
    n_iter: usize,
    seed: u64,
    ab: &[f64],
    greedy_start: bool,
) -> Vec<f64> {
    let n_edges = indptr.len().saturating_sub(1);
    let mut degree = vec![0usize; n_nodes];
    let mut switch_mass = vec![0.0f64; n_nodes];
    for e in 0..n_edges {
        let lo = indptr[e] as usize;
        let hi = indptr[e + 1] as usize;
        let len = hi - lo;
        if len == 0 {
            continue;
        }
        let share = 1.0 / len as f64;
        for &m in &members[lo..hi] {
            let node = m as usize;
            degree[node] += 1;
            switch_mass[node] += share;
        }
    }
    let deg_arr: Vec<f64> = degree.iter().map(|&d| d as f64).collect();
    let greedy_order = if greedy_start {
        let mut pairs: Vec<(usize, usize)> = (0..n_nodes).map(|n| (degree[n], n)).collect();
        pairs.sort_unstable();
        let mut order = vec![0usize; n_nodes];
        for (rank, (_, node)) in pairs.into_iter().enumerate() {
            order[node] = rank;
        }
        Some(order)
    } else {
        None
    };

    let mut rng = Mt19937::new(seed);
    let mut cs = vec![0.0f64; n_nodes];
    let num_switch = n_nodes * 10;
    for it in 0..n_iter {
        let a = ab[2 * it];
        let b = ab[2 * it + 1];
        let local = core_periphery_transition(n_nodes, a, b);
        let mut order = match &greedy_order {
            Some(o) => o.clone(),
            None => {
                let mut o: Vec<usize> = (0..n_nodes).collect();
                rng.shuffle(&mut o);
                o
            }
        };
        let mut quality = 0.0f64;
        for i in 0..n_nodes {
            quality += deg_arr[i] * local[order[i]];
        }
        for _ in 0..num_switch {
            let (i, j) = rng.sample_two(n_nodes);
            let rank_i = order[i];
            let rank_j = order[j];
            let delta = (local[rank_j] - local[rank_i]) * (switch_mass[i] - switch_mass[j]);
            if delta >= 0.0 {
                order[i] = rank_j;
                order[j] = rank_i;
                quality += delta;
            }
        }
        for i in 0..n_nodes {
            cs[i] += local[order[i]] * quality;
        }
    }
    let max = cs.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let scale = 1.0 / max;
    for v in &mut cs {
        *v *= scale;
    }
    cs
}

/// `graph_kernels.core_periphery_mle(indptr, members, ab, n_nodes, seed, greedy_start=False)`
/// -> `np.float64[n_nodes]`. `ab` is `float64[n_iter, 2]` generated by the
/// caller from `np.random.default_rng(seed)` so the numpy PCG64 stream is
/// unchanged; the MT19937 stream for shuffle/sample is reproduced in-crate.
#[pyfunction]
#[pyo3(signature = (indptr, members, ab, n_nodes, seed, greedy_start=false))]
fn core_periphery_mle<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i32>,
    members: PyReadonlyArray1<'py, i32>,
    ab: PyReadonlyArray2<'py, f64>,
    n_nodes: usize,
    seed: u64,
    greedy_start: bool,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let ip: &[i32] = indptr.as_slice()?;
    let mem: &[i32] = members.as_slice()?;
    if n_nodes < 2 {
        return Err(PyValueError::new_err(
            "core_periphery_mle needs at least two nodes",
        ));
    }
    if ip.len() < 2 {
        return Err(PyValueError::new_err(
            "core_periphery_mle needs at least one hyperedge",
        ));
    }
    if ip[0] != 0 {
        return Err(PyValueError::new_err("indptr[0] must be 0"));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("indptr must be non-decreasing"));
    }
    if *ip.last().unwrap() as usize != mem.len() {
        return Err(PyValueError::new_err("indptr[-1] must equal len(members)"));
    }
    if mem.iter().any(|&v| v < 0 || v as usize >= n_nodes) {
        return Err(PyValueError::new_err("members out of range"));
    }
    let ab_shape = ab.as_array();
    if ab_shape.ncols() != 2 {
        return Err(PyValueError::new_err("ab must have shape (n_iter, 2)"));
    }
    let n_iter = ab_shape.nrows();
    if n_iter < 1 {
        return Err(PyValueError::new_err("n_iter must be >= 1"));
    }
    let ab_slice: &[f64] = ab.as_slice()?;
    let out =
        py.detach(|| core_periphery_sweep(ip, mem, n_nodes, n_iter, seed, ab_slice, greedy_start));
    Ok(ndarray::Array1::from(out).into_pyarray(py))
}

/// Pure-Rust incidence-form power iteration for the weighted higher-order
/// walk in `helpers/graph/hyper_centralities.py::stationary_pi`.
///
/// `indptr`/`members`/`weights` are the hyperedge incidence CSR over nodes
/// `0..n_nodes`. For each hyperedge `e`, `s_e − 1 = (indptr[e+1] −
/// indptr[e]) − 1`. The row-normalised transition matrix is
/// `T = diag(1/row_sums) · M` with `M = W diag(s_e − 1) Wᵀ` and its
/// diagonal zeroed, and the iteration is `pi <- Tᵀ pi = M diag(1/row_sums)
/// pi`. The `M` product is evaluated in O(incidences) as:
///   `y = pi / row_sums`
///   `t_e = Σ_{i ∈ e} w[e,i] y_i`
///   `(M y)_i = Σ_{e ∋ i} (s_e − 1) w[e,i] t_e − diag_i y_i`
/// with `diag_i = Σ_{e ∋ i} (s_e − 1) w[e,i]²`.
///
/// Returns the L1 error message when a node has no outgoing mass.
pub fn stationary_pi_incidence(
    indptr: &[i32],
    members: &[i32],
    weights: &[f64],
    n_nodes: usize,
    max_iter: usize,
    tol: f64,
) -> Result<Vec<f64>, String> {
    if n_nodes == 0 {
        return Ok(Vec::new());
    }
    let n_edges = indptr.len().saturating_sub(1);
    let mut row_sums = vec![0.0f64; n_nodes];
    let mut diag = vec![0.0f64; n_nodes];
    for e in 0..n_edges {
        let lo = indptr[e] as usize;
        let hi = indptr[e + 1] as usize;
        let mut total = 0.0f64;
        for &w in &weights[lo..hi] {
            total += w;
        }
        let factor = (hi - lo).saturating_sub(1) as f64;
        for k in lo..hi {
            let node = members[k] as usize;
            let w = weights[k];
            row_sums[node] += factor * w * total;
            diag[node] += factor * w * w;
        }
    }
    for i in 0..n_nodes {
        row_sums[i] -= diag[i];
        if row_sums[i] == 0.0 {
            return Err("walk undefined: a node has no outgoing mass".to_string());
        }
    }

    let mut pi = vec![1.0 / n_nodes as f64; n_nodes];
    let mut y = vec![0.0f64; n_nodes];
    let mut t = vec![0.0f64; n_edges];
    let mut z = vec![0.0f64; n_nodes];
    for _ in 0..max_iter {
        for i in 0..n_nodes {
            y[i] = pi[i] / row_sums[i];
        }
        for e in 0..n_edges {
            let lo = indptr[e] as usize;
            let hi = indptr[e + 1] as usize;
            let mut acc = 0.0f64;
            for k in lo..hi {
                acc += weights[k] * y[members[k] as usize];
            }
            t[e] = acc;
        }
        z.fill(0.0);
        for e in 0..n_edges {
            let lo = indptr[e] as usize;
            let hi = indptr[e + 1] as usize;
            let factor = (hi - lo).saturating_sub(1) as f64 * t[e];
            for k in lo..hi {
                z[members[k] as usize] += weights[k] * factor;
            }
        }
        let mut diff = 0.0f64;
        for i in 0..n_nodes {
            let nxt = z[i] - diag[i] * y[i];
            diff += (nxt - pi[i]).abs();
            pi[i] = nxt;
        }
        if diff < tol {
            break;
        }
    }
    Ok(pi)
}

/// `graph_kernels.hyper_stationary_pi(edge_indptr, edge_members, edge_weights,
/// n_nodes, max_iter=10_000, tol=1e-12)` -> `np.float64[n_nodes]`.
#[pyfunction]
#[pyo3(signature = (edge_indptr, edge_members, edge_weights, n_nodes, max_iter=10_000, tol=1e-12))]
fn hyper_stationary_pi<'py>(
    py: Python<'py>,
    edge_indptr: PyReadonlyArray1<'py, i32>,
    edge_members: PyReadonlyArray1<'py, i32>,
    edge_weights: PyReadonlyArray1<'py, f64>,
    n_nodes: usize,
    max_iter: usize,
    tol: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let ip: &[i32] = edge_indptr.as_slice()?;
    let mem: &[i32] = edge_members.as_slice()?;
    let wt: &[f64] = edge_weights.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "edge_indptr must carry at least the [0] terminator",
        ));
    }
    if ip[0] != 0 {
        return Err(PyValueError::new_err("edge_indptr[0] must be 0"));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("edge_indptr must be non-decreasing"));
    }
    if *ip.last().unwrap() as usize != mem.len() {
        return Err(PyValueError::new_err(
            "edge_indptr[-1] must equal len(edge_members)",
        ));
    }
    if mem.len() != wt.len() {
        return Err(PyValueError::new_err(
            "edge_weights must have one entry per edge member",
        ));
    }
    if mem.iter().any(|&v| v < 0 || v as usize >= n_nodes) {
        return Err(PyValueError::new_err("edge members out of range"));
    }
    let out = py
        .detach(|| stationary_pi_incidence(ip, mem, wt, n_nodes, max_iter, tol))
        .map_err(PyValueError::new_err)?;
    Ok(ndarray::Array1::from(out).into_pyarray(py))
}

/// Build the s-line graph CSR over hyperedges (line-graph node = hyperedge
/// id): pair `(i, j)` is an edge iff `i` and `j` share at least `min_shared`
/// members. Matches `hypergraphx.representations.projections.line_graph`
/// (which only considers pairs incident to a shared node, hence the
/// effective threshold is `max(s, 1)`).
fn build_s_line_graph(
    indptr: &[i32],
    members: &[i32],
    n_nodes: usize,
    s: usize,
) -> (Vec<i32>, Vec<i32>) {
    let n_edges = indptr.len().saturating_sub(1);
    if n_edges == 0 {
        return (vec![0], Vec::new());
    }
    let min_shared = s.max(1);
    // node -> incident hyperedge ids (CSR)
    let mut node_deg = vec![0usize; n_nodes];
    for &m in members {
        node_deg[m as usize] += 1;
    }
    let mut node_indptr = vec![0usize; n_nodes + 1];
    for i in 0..n_nodes {
        node_indptr[i + 1] = node_indptr[i] + node_deg[i];
    }
    let mut node_edges = vec![0i32; members.len()];
    let mut fill = node_indptr.clone();
    for e in 0..n_edges {
        for &m in &members[indptr[e] as usize..indptr[e + 1] as usize] {
            let ni = m as usize;
            node_edges[fill[ni]] = e as i32;
            fill[ni] += 1;
        }
    }
    // Every pair of hyperedges sharing a node is a candidate; count shared
    // nodes by sorting packed (min,max) keys.
    let mut pair_keys: Vec<u64> = Vec::new();
    for ni in 0..n_nodes {
        let lo = node_indptr[ni];
        let hi = node_indptr[ni + 1];
        for a in lo..hi {
            let ea = node_edges[a] as u64;
            for &eb_raw in &node_edges[(a + 1)..hi] {
                let eb = eb_raw as u64;
                let (u, v) = if ea < eb { (ea, eb) } else { (eb, ea) };
                pair_keys.push((u << 32) | v);
            }
        }
    }
    pair_keys.sort_unstable();
    let mut line_deg = vec![0usize; n_edges];
    let mut line_pairs: Vec<(usize, usize)> = Vec::new();
    let mut i = 0usize;
    while i < pair_keys.len() {
        let key = pair_keys[i];
        let mut j = i + 1;
        while j < pair_keys.len() && pair_keys[j] == key {
            j += 1;
        }
        if j - i >= min_shared {
            let u = (key >> 32) as usize;
            let v = (key & 0xffff_ffff) as usize;
            line_deg[u] += 1;
            line_deg[v] += 1;
            line_pairs.push((u, v));
        }
        i = j;
    }
    let mut out_indptr = vec![0i32; n_edges + 1];
    for k in 0..n_edges {
        out_indptr[k + 1] = out_indptr[k] + line_deg[k] as i32;
    }
    let mut out_indices = vec![0i32; out_indptr[n_edges] as usize];
    let mut pos: Vec<i32> = out_indptr[..n_edges].to_vec();
    for (u, v) in line_pairs {
        out_indices[pos[u] as usize] = v as i32;
        pos[u] += 1;
        out_indices[pos[v] as usize] = u as i32;
        pos[v] += 1;
    }
    (out_indptr, out_indices)
}

/// Unweighted Brandes betweenness matching
/// `networkx.betweenness_centrality(G, normalized=True, endpoints=False)` on an
/// undirected graph.
pub fn brandes_unweighted(indptr: &[i32], indices: &[i32], n: usize) -> Vec<f64> {
    let mut betw = vec![0.0f64; n];
    if n < 3 {
        return betw;
    }
    let mut dist = vec![-1i32; n];
    let mut sigma = vec![0.0f64; n];
    let mut delta = vec![0.0f64; n];
    let mut queue: Vec<usize> = Vec::with_capacity(n);
    for s in 0..n {
        dist.fill(-1);
        sigma.fill(0.0);
        delta.fill(0.0);
        queue.clear();
        dist[s] = 0;
        sigma[s] = 1.0;
        queue.push(s);
        let mut head = 0usize;
        while head < queue.len() {
            let v = queue[head];
            head += 1;
            let dv = dist[v];
            for &w_raw in &indices[indptr[v] as usize..indptr[v + 1] as usize] {
                let w = w_raw as usize;
                if dist[w] < 0 {
                    dist[w] = dv + 1;
                    queue.push(w);
                }
                if dist[w] == dv + 1 {
                    sigma[w] += sigma[v];
                }
            }
        }
        for &w in queue.iter().rev() {
            let coeff = (1.0 + delta[w]) / sigma[w];
            let dw = dist[w];
            for &v_raw in &indices[indptr[w] as usize..indptr[w + 1] as usize] {
                let v = v_raw as usize;
                if dist[v] == dw - 1 {
                    delta[v] += sigma[v] * coeff;
                }
            }
            if w != s {
                betw[w] += delta[w];
            }
        }
    }
    let nf = n as f64;
    let scale = 1.0 / ((nf - 1.0) * (nf - 2.0));
    for v in &mut betw {
        *v *= scale;
    }
    betw
}

/// Unweighted closeness matching
/// `networkx.closeness_centrality(G, wf_improved=True)` on an undirected graph.
pub fn closeness_unweighted(indptr: &[i32], indices: &[i32], n: usize) -> Vec<f64> {
    let mut out = vec![0.0f64; n];
    if n <= 1 {
        return out;
    }
    let mut dist = vec![-1i32; n];
    let mut queue: Vec<usize> = Vec::with_capacity(n);
    for s in 0..n {
        dist.fill(-1);
        queue.clear();
        dist[s] = 0;
        queue.push(s);
        let mut head = 0usize;
        let mut total: i64 = 0;
        while head < queue.len() {
            let v = queue[head];
            head += 1;
            let dv = dist[v];
            for &w_raw in &indices[indptr[v] as usize..indptr[v + 1] as usize] {
                let w = w_raw as usize;
                if dist[w] < 0 {
                    dist[w] = dv + 1;
                    total += (dv + 1) as i64;
                    queue.push(w);
                }
            }
        }
        if total > 0 {
            let reachable = (queue.len() - 1) as f64;
            out[s] = (reachable / total as f64) * (reachable / (n as f64 - 1.0));
        }
    }
    out
}

/// Pure-Rust s-walk centralities: returns `(betweenness, closeness)` per
/// hyperedge, over the s-line graph of the hyperedge incidence CSR. Mirrors
/// the `hypergraphx` `s_betweenness`/`s_closeness` lanes used by
/// `helpers/graph/hyper_centralities.py::compute_centralities`.
pub fn hyper_s_walk_scores(
    indptr: &[i32],
    members: &[i32],
    n_nodes: usize,
    s: usize,
) -> (Vec<f64>, Vec<f64>) {
    let n_edges = indptr.len().saturating_sub(1);
    let (lg_indptr, lg_indices) = build_s_line_graph(indptr, members, n_nodes, s);
    let betw = brandes_unweighted(&lg_indptr, &lg_indices, n_edges);
    let close = closeness_unweighted(&lg_indptr, &lg_indices, n_edges);
    (betw, close)
}

/// `graph_kernels.hyper_s_walk_centralities(edge_indptr, edge_members, n_nodes,
/// s=1)` -> `(betweenness np.float64[n_edges], closeness np.float64[n_edges])`.
#[pyfunction]
#[pyo3(signature = (edge_indptr, edge_members, n_nodes, s=1))]
#[allow(clippy::type_complexity)] // two numpy arrays — the API shape
fn hyper_s_walk_centralities<'py>(
    py: Python<'py>,
    edge_indptr: PyReadonlyArray1<'py, i32>,
    edge_members: PyReadonlyArray1<'py, i32>,
    n_nodes: usize,
    s: usize,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let ip: &[i32] = edge_indptr.as_slice()?;
    let mem: &[i32] = edge_members.as_slice()?;
    if ip.is_empty() {
        return Err(PyValueError::new_err(
            "edge_indptr must carry at least the [0] terminator",
        ));
    }
    if ip[0] != 0 {
        return Err(PyValueError::new_err("edge_indptr[0] must be 0"));
    }
    if ip.windows(2).any(|w| w[0] > w[1]) {
        return Err(PyValueError::new_err("edge_indptr must be non-decreasing"));
    }
    if *ip.last().unwrap() as usize != mem.len() {
        return Err(PyValueError::new_err(
            "edge_indptr[-1] must equal len(edge_members)",
        ));
    }
    if mem.iter().any(|&v| v < 0 || v as usize >= n_nodes) {
        return Err(PyValueError::new_err("edge members out of range"));
    }
    let (betw, close) = py.detach(|| hyper_s_walk_scores(ip, mem, n_nodes, s));
    Ok((
        ndarray::Array1::from(betw).into_pyarray(py),
        ndarray::Array1::from(close).into_pyarray(py),
    ))
}

#[pymodule]
fn graph_kernels(m: &Bound<'_, pyo3::types::PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(all_pairs_bfs_stats, m)?)?;
    m.add_function(wrap_pyfunction!(limited_bfs_sources, m)?)?;
    m.add_function(wrap_pyfunction!(personalized_pagerank, m)?)?;
    m.add_function(wrap_pyfunction!(personalized_pagerank_vec, m)?)?;
    m.add_function(wrap_pyfunction!(personalized_pagerank_batch, m)?)?;
    m.add_function(wrap_pyfunction!(brandes_fold_sources, m)?)?;
    m.add_function(wrap_pyfunction!(hop_hist_sources, m)?)?;
    m.add_function(wrap_pyfunction!(fa2_repulsion_force, m)?)?;
    m.add_function(wrap_pyfunction!(motif_null_census, m)?)?;
    m.add_function(wrap_pyfunction!(window_shingle_affinity, m)?)?;
    m.add_function(wrap_pyfunction!(core_periphery_mle, m)?)?;
    m.add_function(wrap_pyfunction!(hyper_stationary_pi, m)?)?;
    m.add_function(wrap_pyfunction!(hyper_s_walk_centralities, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{
        all_pairs_hist, all_pairs_hist_seq, gcd, hop_hist_fold, motif_null_counts,
        shingle_affinity_rows, stats_from_hist,
    };

    /// Naive per-replicate pairs_ge_k reference: enumerate every edge pair,
    /// count shared members by direct set intersection.
    fn ref_motif_counts(reps: &[Vec<Vec<u32>>], max_k: usize) -> Vec<Vec<u32>> {
        reps.iter()
            .map(|edges| {
                let mut row = vec![0u32; max_k];
                for i in 0..edges.len() {
                    for j in (i + 1)..edges.len() {
                        let a: std::collections::HashSet<u32> = edges[i].iter().copied().collect();
                        let b: std::collections::HashSet<u32> = edges[j].iter().copied().collect();
                        let shared = a.intersection(&b).count();
                        for k in 1..=max_k {
                            if shared >= k {
                                row[k - 1] += 1;
                            }
                        }
                    }
                }
                row
            })
            .collect()
    }

    /// Pack one replicate's edge list into (offsets, postings).
    fn pack_reps(reps: &[Vec<Vec<u32>>]) -> (Vec<i32>, Vec<i32>, Vec<i32>) {
        let mut offsets = vec![0i32];
        let mut postings: Vec<i32> = Vec::new();
        let mut rep_offsets = vec![0i32];
        for edges in reps {
            let max_node = edges
                .iter()
                .flat_map(|e| e.iter())
                .copied()
                .max()
                .map(|m| m as usize + 1)
                .unwrap_or(0);
            for node in 0..max_node {
                for (eid, e) in edges.iter().enumerate() {
                    if e.contains(&(node as u32)) {
                        postings.push(eid as i32);
                    }
                }
                offsets.push(postings.len() as i32);
            }
            rep_offsets.push(offsets.len() as i32 - 1);
        }
        (offsets, postings, rep_offsets)
    }

    #[test]
    fn motif_census_matches_naive_reference() {
        // Two replicates with overlap structure at every shared level.
        let reps = vec![
            vec![vec![0, 1, 2], vec![1, 2, 3], vec![2, 3, 4], vec![0, 4, 5]],
            vec![vec![7, 8], vec![8, 9, 10], vec![7, 9], vec![10, 11, 12]],
        ];
        let (offs, post, rep_offs) = pack_reps(&reps);
        let got = motif_null_counts(&offs, &post, &rep_offs, 8);
        let want = ref_motif_counts(&reps, 8);
        assert_eq!(got, want);
    }

    /// Naive windowed-shingle reference: Vec windows, HashSet Jaccard,
    /// f64-free rational max/mean via cross-multiplication.
    fn ref_shingles(docs: &[Vec<i32>], a: usize, b: usize, width: usize) -> (u64, u64, u64, u64) {
        let wins = |n: usize| if n == 0 { 0 } else { n.div_ceil(width) };
        let (ta, tb) = (&docs[a], &docs[b]);
        let n = wins(ta.len()).min(wins(tb.len()));
        if n == 0 {
            return (0, 1, 0, 1);
        }
        let mut vals: Vec<(u64, u64)> = Vec::new();
        for w in 0..n {
            let (la, ha) = (w * width, ((w + 1) * width).min(ta.len()));
            let (lb, hb) = (w * width, ((w + 1) * width).min(tb.len()));
            let sa: std::collections::HashSet<i32> = ta[la..ha].iter().copied().collect();
            let sb: std::collections::HashSet<i32> = tb[lb..hb].iter().copied().collect();
            let shared = sa.intersection(&sb).count() as u64;
            let union = sa.len() as u64 + sb.len() as u64 - shared;
            vals.push(if union == 0 { (0, 1) } else { (shared, union) });
        }
        let mut mx = vals[0];
        for &(n, d) in &vals[1..] {
            if n * mx.1 > mx.0 * d {
                mx = (n, d);
            }
        }
        // mean = sum(vals)/len, kept unreduced except a final gcd
        let mut sum = (0u64, 1u64);
        for &(n, d) in &vals {
            sum = (sum.0 * d + n * sum.1, sum.1 * d);
        }
        let mean_den = sum.1 * vals.len() as u64;
        let g = gcd(sum.0, mean_den);
        (mx.0, mx.1, sum.0 / g, mean_den / g)
    }

    #[test]
    fn shingle_affinity_matches_naive_reference() {
        let docs: Vec<Vec<i32>> = vec![
            vec![1, 2, 3, 4, 5, 6],
            vec![1, 2, 3, 9, 9, 9],
            vec![],
            vec![7],
            vec![1, 2, 3, 4],
            vec![4, 3, 2, 1, 1, 2],
        ];
        let mut offs = vec![0i32];
        let mut toks = Vec::new();
        for d in &docs {
            toks.extend(d);
            offs.push(toks.len() as i32);
        }
        let mut pairs = Vec::new();
        for i in 0..docs.len() {
            for j in i..docs.len() {
                pairs.push((i, j));
            }
        }
        let flat_pairs: Vec<(usize, usize)> = pairs.clone();
        let got = shingle_affinity_rows(&offs, &toks, &flat_pairs, 3);
        for (idx, &(i, j)) in pairs.iter().enumerate() {
            let (w_max_n, w_max_d, w_mean_n, w_mean_d) = ref_shingles(&docs, i, j, 3);
            let got_row = &got[4 * idx..4 * idx + 4];
            // The kernel keeps window Jaccards unreduced (like Python's
            // Fraction); the reference does too, so compare by value.
            let eq = |a: (u64, u64), b: (u64, u64)| a.0 * b.1 == b.0 * a.1;
            assert!(
                eq((got_row[0], got_row[1]), (w_max_n, w_max_d)),
                "max mismatch for ({i},{j}): got {:?} want {:?}",
                &got_row[0..2],
                (w_max_n, w_max_d)
            );
            assert!(
                eq((got_row[2], got_row[3]), (w_mean_n, w_mean_d)),
                "mean mismatch for ({i},{j}): got {:?} want {:?}",
                &got_row[2..4],
                (w_mean_n, w_mean_d)
            );
        }
    }

    #[test]
    fn motif_census_empty_and_singleton() {
        let (offs, post, rep_offs) = pack_reps(&[vec![vec![1, 2]]]);
        let got = motif_null_counts(&offs, &post, &rep_offs, 8);
        assert!(got[0].iter().all(|&c| c == 0));
    }

    fn path_csr(n: usize) -> (Vec<i32>, Vec<i32>) {
        // undirected path 0-1-...-(n-1)
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for v in 0..n {
            if v > 0 {
                ix.push((v - 1) as i32);
            }
            if v + 1 < n {
                ix.push((v + 1) as i32);
            }
            ip.push(ix.len() as i32);
        }
        (ip, ix)
    }

    #[test]
    fn path_graph_reaches_distance_m_minus_one() {
        // The histogram-panic regression: n = 65 exceeds the survey
        // draft's 64-slot histogram; sizing is m.max(2) now.
        let (ip, ix) = path_csr(65);
        let hist = all_pairs_hist(&ip, &ix, false);
        let (d, med, ties, total) = stats_from_hist(&hist);
        assert_eq!(d, 64);
        assert_eq!(ties, 2); // the two endpoints
                             // median over the vals>0 multiset (hist[d] = 2*(65-d), total
                             // 4160): order stats 2079/2080 land at d=19 (cum(18)=1998,
                             // cum(19)=2090) — np.median of the same multiset, not the
                             // midpoint of the distance range.
        assert_eq!(med, 19.0);
        assert_eq!(total, 65 * 64);
    }

    #[test]
    fn empty_and_singleton_shapes() {
        // no edges, 5 isolates: total 0 everywhere, diameter 0
        let ip = vec![0i32; 6];
        let hist = all_pairs_hist(&ip, &[], false);
        assert_eq!(stats_from_hist(&hist), (0, 0.0, 0, 0));
        // single node
        let ip = vec![0i32, 0];
        let hist = all_pairs_hist(&ip, &[], false);
        assert_eq!(stats_from_hist(&hist), (0, 0.0, 0, 0));
    }

    #[test]
    fn star_graph_ordered_pair_counts() {
        // center 0, leaves 1..=n-1: hist[1] = 2*(n-1) ordered,
        // hist[2] = (n-1)*(n-2) ordered
        let n = 10usize;
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for l in 1..n {
            ix.push(l as i32);
        }
        ip.push(ix.len() as i32);
        for _ in 1..n {
            ix.push(0);
            ip.push(ix.len() as i32);
        }
        let hist = all_pairs_hist(&ip, &ix, false);
        assert_eq!(hist[1], (2 * (n - 1)) as u64);
        assert_eq!(hist[2], ((n - 1) * (n - 2)) as u64);
        let (d, _med, ties, total) = stats_from_hist(&hist);
        assert_eq!(d, 2);
        assert_eq!(ties as usize, (n - 1) * (n - 2));
        assert_eq!(total as usize, n * (n - 1));
    }

    #[test]
    fn parallel_matches_sequential_on_path() {
        // path length above PARALLEL_THRESHOLD, forced both ways
        let (ip, ix) = path_csr(1_100);
        let seq = all_pairs_hist_seq(&ip, &ix); // forced seq despite m > threshold
        let par = all_pairs_hist(&ip, &ix, true);
        assert_eq!(seq, par);
    }

    /// Independent reference for the trail lane: VecDeque BFS, full dist
    /// array, filter at the end — the scipy dijkstra semantics (limit,
    /// even distances only, entities only, self excluded) re-derived.
    fn ref_limited(
        indptr: &[i32],
        indices: &[i32],
        src: usize,
        n_e: usize,
        limit: usize,
    ) -> (u32, Vec<u64>) {
        let m = indptr.len() - 1;
        let width = limit / 2 + 1;
        let mut dist = vec![-1i32; m];
        let mut q = std::collections::VecDeque::new();
        dist[src] = 0;
        q.push_back(src);
        while let Some(v) = q.pop_front() {
            let d = dist[v];
            if d as usize >= limit {
                continue; // do not expand past the limit boundary
            }
            let lo = indptr[v] as usize;
            let hi = indptr[v + 1] as usize;
            for &w in &indices[lo..hi] {
                let wu = w as usize;
                if dist[wu] == -1 {
                    dist[wu] = d + 1;
                    q.push_back(w as usize);
                }
            }
        }
        let mut row = vec![0u64; width];
        let mut reach = 0u32;
        for (u, &d) in dist.iter().enumerate() {
            if d > 0 && d % 2 == 0 && u < n_e {
                row[d as usize / 2] += 1;
                reach += 1;
            }
        }
        (reach, row)
    }

    /// Entity-hub-entity-hub-...-entity chain: k entities + (k-1) hubs,
    /// hubs numbered after the entities. The classic trail shape.
    fn bipartite_chain(k: usize) -> (Vec<i32>, Vec<i32>, usize) {
        let n_e = k;
        let n = k + (k - 1);
        let mut adj: Vec<Vec<i32>> = vec![Vec::new(); n];
        for i in 0..k - 1 {
            let hub = n_e + i;
            adj[i].push(hub as i32);
            adj[hub].push(i as i32);
            adj[i + 1].push(hub as i32);
            adj[hub].push((i + 1) as i32);
        }
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for a in &adj {
            ix.extend_from_slice(a);
            ip.push(ix.len() as i32);
        }
        (ip, ix, n_e)
    }

    #[test]
    fn trail_hists_match_reference_across_limits() {
        let (ip, ix, n_e) = bipartite_chain(6);
        for limit in [0usize, 1, 2, 3, 4, 5, 10, 40] {
            let width = limit / 2 + 1;
            let sources: Vec<i32> = (0..n_e as i32).collect();
            let (reach, hists) = super::limited_bfs_hists(&ip, &ix, &sources, n_e, limit);
            for (si, &s) in sources.iter().enumerate() {
                let (r_ref, row_ref) = ref_limited(&ip, &ix, s as usize, n_e, limit);
                assert_eq!(reach[si], r_ref, "limit {limit} source {si}");
                let row = &hists[si * width..(si + 1) * width];
                assert_eq!(row, &row_ref[..], "limit {limit} source {si}");
            }
        }
    }

    #[test]
    fn trail_hists_limit_one_and_zero_empty() {
        // limit 1: one expansion to the hub level (odd, uncounted) —
        // parity with scipy limit=1: no even-distance entity inside.
        let (ip, ix, n_e) = bipartite_chain(6);
        let sources: Vec<i32> = vec![0, 3, 5];
        let (reach, hists) = super::limited_bfs_hists(&ip, &ix, &sources, n_e, 1);
        assert!(reach.iter().all(|&r| r == 0));
        assert!(hists.iter().all(|&h| h == 0));
        let (reach0, hists0) = super::limited_bfs_hists(&ip, &ix, &sources, n_e, 0);
        assert!(reach0.iter().all(|&r| r == 0));
        assert_eq!(hists0.len(), sources.len()); // width 1, all zeros
    }

    #[test]
    fn hop_hist_fold_matches_hand_checked_graphs() {
        // path 0-1-2-3-4: source 0 ecc 4 reach 4 sum_d 10, row [1,1,1,1];
        // source 2 ecc 2 reach 4 sum_d 6, row [2,2,0,0] (width is global)
        let (ip, ix) = path_csr(5);
        let (reach, sum_d, ecc, hist, width) = hop_hist_fold(&ip, &ix, &[0, 2]);
        assert_eq!(reach, [4, 4]);
        assert_eq!(sum_d, [10, 6]);
        assert_eq!(ecc, [4, 2]);
        assert_eq!(width, 4);
        assert_eq!(hist, [1, 1, 1, 1, 2, 2, 0, 0]);

        // two isolates: nothing reachable anywhere → width 0, empty hist
        let ip = vec![0i32, 0, 0];
        let (reach, sum_d, ecc, hist, width) = hop_hist_fold(&ip, &[], &[0, 1]);
        assert_eq!(reach, [0, 0]);
        assert_eq!(sum_d, [0, 0]);
        assert_eq!(ecc, [0, 0]);
        assert_eq!(width, 0);
        assert!(hist.is_empty());

        // star, center 0: source 0 → reach n-1, sum_d n-1, ecc 1;
        // leaf → reach n-1, sum_d 1 + 2*(n-2), ecc 2
        let n = 10usize;
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for l in 1..n {
            ix.push(l as i32);
        }
        ip.push(ix.len() as i32);
        for _ in 1..n {
            ix.push(0);
            ip.push(ix.len() as i32);
        }
        let (reach, sum_d, ecc, hist, width) = hop_hist_fold(&ip, &ix, &[0, 1]);
        assert_eq!(reach, [(n - 1) as u64, (n - 1) as u64]);
        assert_eq!(sum_d, [(n - 1) as u64, 1 + 2 * ((n - 2) as u64)]);
        assert_eq!(ecc, [1, 2]);
        assert_eq!(width, 2);
        // center row [hop1 = 9]; leaf row [hop1 = 1 (the center), hop2 = 8]
        assert_eq!(hist, [(n - 1) as u64, 0, 1, (n - 2) as u64]);
    }

    #[test]
    fn hop_hist_fold_agrees_with_core_bfs_rows() {
        // every source, path graph: the fold must agree with an independent
        // recount over the core_bfs_distances rows (same BFS, two reductions)
        let (ip, ix) = path_csr(33);
        let sources: Vec<i32> = (0..33).collect();
        let rows = super::core_bfs_distances(&ip, &ix, &sources);
        let (reach, sum_d, ecc, hist, width) = hop_hist_fold(&ip, &ix, &sources);
        for (i, row) in rows.chunks(33).enumerate() {
            let mut counted = vec![0u64; width];
            for &d in row {
                if d > 0 {
                    counted[d as usize - 1] += 1;
                }
            }
            assert_eq!(reach[i], counted.iter().sum::<u64>());
            assert_eq!(
                sum_d[i],
                counted
                    .iter()
                    .enumerate()
                    .map(|(h, c)| ((h + 1) as u64) * c)
                    .sum::<u64>()
            );
            assert_eq!(
                ecc[i],
                counted
                    .iter()
                    .rposition(|c| *c > 0)
                    .map_or(0, |p| (p + 1) as u32)
            );
            assert_eq!(&hist[i * width..(i + 1) * width], &counted[..]);
        }
    }
}

#[cfg(test)]
mod ppr_tests {
    use super::ppr_power_iterate_seed;

    fn csr(adj: &[&[usize]]) -> (Vec<i32>, Vec<i32>) {
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for a in adj {
            ix.extend(a.iter().map(|&v| v as i32));
            ip.push(ix.len() as i32);
        }
        (ip, ix)
    }

    #[test]
    fn ppr_sums_to_one_and_converges() {
        // undirected triangle + isolated node 3 (dangling)
        let (ip, ix) = csr(&[&[1, 2], &[0, 2], &[0, 1], &[]]);
        let x = ppr_power_iterate_seed(&ip, &ix, 0, 0.85, 1e-12, 500);
        let s: f64 = x.iter().sum();
        assert!((s - 1.0).abs() < 1e-9, "sum {s}");
        assert!(x.iter().all(|&v| v >= 0.0 && v.is_finite()));
        // dangling node 3's mass teleports back to seed 0: the exact
        // solution has x[3] = 0 (nothing flows INTO a dangling node).
        assert!(x[3].abs() < 1e-11, "dangling score {}", x[3]);
    }

    #[test]
    fn ppr_star_seed_concentrates() {
        // star: hub 0 connected to leaves 1..5, seed at hub
        let (ip, ix) = csr(&[&[1, 2, 3, 4, 5], &[0], &[0], &[0], &[0], &[0]]);
        let x = ppr_power_iterate_seed(&ip, &ix, 0, 0.85, 1e-12, 500);
        // symmetric: leaves all tie
        for w in x[1..6].windows(2) {
            assert!((w[0] - w[1]).abs() < 1e-12, "leaf tie {x:?}");
        }
        assert!(x[0] > x[1], "hub {} > leaf {}", x[0], x[1]);
    }

    #[test]
    fn ppr_two_components_isolated() {
        // edges 0-1 and 2-3, no link between: mass from seed 0 never
        // reaches {2,3}
        let (ip, ix) = csr(&[&[1], &[0], &[3], &[2]]);
        let x = ppr_power_iterate_seed(&ip, &ix, 0, 0.85, 1e-12, 500);
        assert!(x[2].abs() < 1e-11 && x[3].abs() < 1e-11);
        assert!(x[0] + x[1] > 0.999999);
    }
}

#[cfg(test)]
mod ppr_vec_tests {
    use super::{ppr_power_iterate, ppr_power_iterate_seed};

    fn csr(adj: &[&[usize]]) -> (Vec<i32>, Vec<i32>) {
        let mut ip = vec![0i32];
        let mut ix = Vec::new();
        for a in adj {
            ix.extend(a.iter().map(|&v| v as i32));
            ip.push(ix.len() as i32);
        }
        (ip, ix)
    }

    #[test]
    fn ppr_linear_in_teleport_vector_no_dangling() {
        // On a dangling-free graph P is v-independent, so PPR is linear
        // in v: x(v) = sum_i v_i * x(e_i). (With dangling rows the
        // operator itself depends on v — redistribution ∝ v — and
        // linearity does NOT hold; that convention is forced by
        // one-hot scipy parity.)
        let (ip, ix) = csr(&[&[1, 2], &[0, 3], &[0, 3], &[1, 2]]);
        let n = ip.len() - 1;
        let ones: Vec<Vec<f64>> = (0..n)
            .map(|s| ppr_power_iterate_seed(&ip, &ix, s, 0.85, 1e-13, 2000))
            .collect();
        let w = [0.30, 0.0, 0.45, 0.25];
        let mut v = vec![0.0; n];
        v.copy_from_slice(&w);
        let x = ppr_power_iterate(&ip, &ix, &v, 0.85, 1e-13, 2000);
        for j in 0..n {
            let want: f64 = w.iter().zip(&ones).map(|(&wi, o)| wi * o[j]).sum();
            assert!(
                (x[j] - want).abs() < 1e-9,
                "node {j}: vec {} vs linear mix {}",
                x[j],
                want
            );
        }
    }

    #[test]
    fn ppr_dangling_set_teleport_splits_mass() {
        // Star 0 -> {1, 2}; 1 and 2 dangle, returning mass ∝ v.
        // Flipping the teleport order must flip x[0]/x[1] dominance —
        // the observable of ∝-v redistribution (uniform redistribution
        // would break one-hot scipy parity, so it is not an option).
        let (ip, ix) = csr(&[&[1, 2], &[], &[]]);
        let v_a = [0.6, 0.4, 0.0];
        let v_b = [0.4, 0.6, 0.0];
        let xa = ppr_power_iterate(&ip, &ix, &v_a, 0.85, 1e-13, 2000);
        let xb = ppr_power_iterate(&ip, &ix, &v_b, 0.85, 1e-13, 2000);
        for x in [&xa, &xb] {
            assert!((x.iter().sum::<f64>() - 1.0).abs() < 1e-9, "{x:?}");
        }
        // Hand-solved fixed point for v_a: a = 0.6/1.51, c = 0.425a
        // (node 0 -> {1,2} even split; 1, 2 dangle back ∝ v).
        assert!((xa[0] - 0.6 / 1.51).abs() < 1e-9, "xa[0]={}", xa[0]);
        assert!(
            (xa[2] - 0.425 * (0.6 / 1.51)).abs() < 1e-9,
            "xa[2]={}",
            xa[2]
        );
        // Scores move with their teleport share.
        assert!(xa[0] > xb[0] && xa[1] < xb[1], "{xa:?} vs {xb:?}");
    }

    #[test]
    fn ppr_one_hot_path_unchanged() {
        // The refactored core must reproduce the original one-hot
        // semantics exactly on a graph with dangling nodes.
        let (ip, ix) = csr(&[&[1, 2], &[0, 2], &[0, 1], &[]]);
        let x = ppr_power_iterate_seed(&ip, &ix, 0, 0.85, 1e-12, 500);
        let s: f64 = x.iter().sum();
        assert!((s - 1.0).abs() < 1e-9);
        assert!(x[3].abs() < 1e-11, "dangling score {}", x[3]);
        assert!(x[0] > x[1], "{x:?}");
        assert!((x[1] - x[2]).abs() < 1e-12, "triangle symmetric {x:?}");
        // one-hot v through the vec core: identical numbers.
        let mut v = vec![0.0; 4];
        v[0] = 1.0;
        let xv = ppr_power_iterate(&ip, &ix, &v, 0.85, 1e-12, 500);
        for j in 0..4 {
            assert!((x[j] - xv[j]).abs() < 1e-14, "node {j}");
        }
    }
}

#[cfg(test)]
mod cp_tests {
    use super::{core_periphery_sweep, Mt19937};

    #[test]
    fn mt19937_matches_cpython_seeds() {
        // Values generated by Python 3.14: [random.Random(seed).getrandbits(32) for _ in range(3)]
        let cases: [(u64, [u32; 3]); 5] = [
            (0, [3626764237, 1654615998, 3255389356]),
            (5, [2675342405, 1097127993, 3185950873]),
            (42, [2746317213, 478163327, 107420369]),
            (4_294_967_296, [485306839, 1508871100, 1794561286]),
            (1_099_511_627_783, [2635837658, 3209733218, 3500038837]),
        ];
        for (seed, want) in cases {
            let mut rng = Mt19937::new(seed);
            let got = [rng.next_u32(), rng.next_u32(), rng.next_u32()];
            assert_eq!(got, want, "seed {seed}");
        }
    }

    #[test]
    fn shuffle_and_sample_match_cpython() {
        // n=4 exercises the sample pool branch (n <= 21); n=30 the set branch.
        let mut rng = Mt19937::new(42);
        let mut o: Vec<usize> = (0..4).collect();
        rng.shuffle(&mut o);
        assert_eq!(o, vec![2, 1, 3, 0]);
        let got: Vec<(usize, usize)> = (0..5).map(|_| rng.sample_two(4)).collect();
        assert_eq!(got, vec![(1, 0), (1, 2), (0, 2), (0, 2), (3, 0)]);

        let mut rng = Mt19937::new(42);
        let mut o: Vec<usize> = (0..30).collect();
        rng.shuffle(&mut o);
        assert_eq!(o[..12], [19, 14, 10, 26, 22, 6, 5, 12, 11, 15, 9, 25]);
        let got: Vec<(usize, usize)> = (0..5).map(|_| rng.sample_two(30)).collect();
        assert_eq!(got, vec![(18, 8), (25, 27), (0, 24), (25, 5), (22, 13)]);
    }

    fn ab_for(n_iter: usize) -> Vec<f64> {
        // Same stream as np.random.default_rng(42): two uniform(0, 1) draws
        // per sweep; the first 10 values are generated in Python and pinned.
        let base = [
            0.7739560485559633,
            0.4388784397520523,
            0.8585979199113825,
            0.6973680290593639,
            0.09417734788764953,
            0.9756223516367559,
            0.761139701990353,
            0.7860643052769538,
            0.12811363267554587,
            0.45038593789556713,
        ];
        (0..n_iter * 2).map(|i| base[i % base.len()]).collect()
    }

    #[test]
    fn core_periphery_matches_python_oracle() {
        // Python oracle (seed=7, n_iter=6; ab from default_rng(7) is
        // generated in the Python parity test) is the authoritative check.
        // Here pin shape and normalization on a small chain.
        // edges: {0,1,2}, {2,3,4}, {0,3}
        let ip = [0i32, 3, 6, 8];
        let mem = [0i32, 1, 2, 2, 3, 4, 0, 3];
        let ab = ab_for(2);
        let got = core_periphery_sweep(&ip, &mem, 5, 2, 42, &ab, false);
        assert_eq!(got.len(), 5);
        let max = got.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        assert!((max - 1.0).abs() < 1e-15, "max {max}");
        assert!(got.iter().all(|&v| (0.0..=1.0).contains(&v)));
        let again = core_periphery_sweep(&ip, &mem, 5, 2, 42, &ab, false);
        assert_eq!(got, again);
        // greedy_start is a distinct deterministic path
        let greedy = core_periphery_sweep(&ip, &mem, 5, 2, 42, &ab, true);
        assert_eq!(greedy.len(), 5);
        assert!((greedy.iter().copied().fold(f64::NEG_INFINITY, f64::max) - 1.0).abs() < 1e-15);
    }
}

#[cfg(test)]
mod pi_tests {
    use super::stationary_pi_incidence;

    #[test]
    fn incidence_form_matches_dense_reference() {
        // edges: {0,1,2} weights (2,1,3), {2,3} weights (1,1), {0,3} weights (1,2)
        let edges: Vec<(Vec<usize>, Vec<f64>)> = vec![
            (vec![0, 1, 2], vec![2.0, 1.0, 3.0]),
            (vec![2, 3], vec![1.0, 1.0]),
            (vec![0, 3], vec![1.0, 2.0]),
        ];
        let n = 4usize;
        let mut ip = vec![0i32];
        let mut mem: Vec<i32> = Vec::new();
        let mut wt: Vec<f64> = Vec::new();
        for (nodes, weights) in &edges {
            for (&node, &w) in nodes.iter().zip(weights) {
                mem.push(node as i32);
                wt.push(w);
            }
            ip.push(mem.len() as i32);
        }
        let got = stationary_pi_incidence(&ip, &mem, &wt, n, 50, 0.0).unwrap();

        // Dense reference: M = W diag(s_e-1) W^T, zero diagonal; T = D^-1 M;
        // iterate pi <- T^T pi (identical to the Python oracle).
        let mut m = vec![vec![0.0f64; n]; n];
        for (nodes, weights) in &edges {
            let factor = (nodes.len() - 1) as f64;
            for i in 0..nodes.len() {
                for j in 0..nodes.len() {
                    if nodes[i] != nodes[j] {
                        m[nodes[i]][nodes[j]] += weights[i] * weights[j] * factor;
                    }
                }
            }
        }
        let row_sums: Vec<f64> = (0..n).map(|i| m[i].iter().sum()).collect();
        let mut pi = vec![1.0 / n as f64; n];
        for _ in 0..50 {
            let y: Vec<f64> = (0..n).map(|i| pi[i] / row_sums[i]).collect();
            let mut nxt = vec![0.0f64; n];
            for i in 0..n {
                for j in 0..n {
                    nxt[i] += m[j][i] * y[j];
                }
            }
            pi = nxt;
        }
        let diff = got
            .iter()
            .zip(&pi)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f64, f64::max);
        assert!(diff < 1e-12, "max diff {diff}");
    }

    #[test]
    fn zero_outgoing_mass_is_an_error() {
        // A singleton hyperedge has no pair terms -> row sum 0.
        let ip = [0i32, 1];
        let mem = [0i32];
        let wt = [1.0f64];
        assert_eq!(
            stationary_pi_incidence(&ip, &mem, &wt, 1, 10, 1e-12).unwrap_err(),
            "walk undefined: a node has no outgoing mass"
        );
    }
}

#[cfg(test)]
mod s_walk_tests {
    use super::{
        brandes_unweighted, build_s_line_graph, closeness_unweighted, hyper_s_walk_scores,
    };

    #[test]
    fn line_graph_and_centralities_on_a_path() {
        // e0={0,1,2}, e1={1,2,3}, e2={3,4}
        // s=1 -> line graph path e0-e1-e2
        let ip = [0i32, 3, 6, 8];
        let mem = [0i32, 1, 2, 1, 2, 3, 3, 4];
        let (lg_ip, lg_ix) = build_s_line_graph(&ip, &mem, 5, 1);
        assert_eq!(lg_ip, vec![0, 1, 3, 4]);
        assert_eq!(lg_ix, vec![1, 0, 2, 1]);
        let betw = brandes_unweighted(&lg_ip, &lg_ix, 3);
        assert!((betw[0]).abs() < 1e-15);
        assert!((betw[1] - 1.0).abs() < 1e-15);
        assert!((betw[2]).abs() < 1e-15);
        let close = closeness_unweighted(&lg_ip, &lg_ix, 3);
        assert!((close[0] - 2.0 / 3.0).abs() < 1e-15);
        assert!((close[1] - 1.0).abs() < 1e-15);
        assert!((close[2] - 2.0 / 3.0).abs() < 1e-15);

        // s=2 -> only e0-e1 (shared {1,2}), e2 isolated
        let (lg_ip2, lg_ix2) = build_s_line_graph(&ip, &mem, 5, 2);
        assert_eq!(lg_ip2, vec![0, 1, 2, 2]);
        assert_eq!(lg_ix2, vec![1, 0]);
        let (betw2, close2) = hyper_s_walk_scores(&ip, &mem, 5, 2);
        assert!(betw2.iter().all(|&v| v.abs() < 1e-15));
        assert!((close2[0] - 0.5).abs() < 1e-15);
        assert!((close2[1] - 0.5).abs() < 1e-15);
        assert!((close2[2]).abs() < 1e-15);
    }
}
