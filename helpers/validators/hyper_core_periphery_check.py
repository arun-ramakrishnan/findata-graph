#!/usr/bin/env python3
"""Core-periphery QA pin (hyper_cli_gate_adoption S3).

The port has exact-parity teeth in ``tests/test_core_periphery_port.py``; this
validator is the GATE-shape pin: a fast, fixture-only check by default, with
an opt-in ``--live`` refit that compares against the stored rows.

Fast path (default, ≈0.1 s, no store):
  - planted-core fixture (3 core nodes in all 30 edges) must put every core
    node above every periphery node at ``n_iter=50``, seed 42 (the port test's
    measured margin: min core 0.987 vs max periphery 0.623);
  - a second seed must NOT reproduce the same ranking-by-value, proving the
    pin is seed-sensitive rather than a constant the fit returns.

Live path (``--live``, ≈20 s, read-only):
  - refit the stored ``core_periphery`` population from the live incidence
    store with the stored ``seed``/``n_iter`` and compare payloads against
    ``graph_analytics``; a mismatch means the stored rows are stale relative
    to the code or store. Same seed must reproduce the same values.

Exit 1 on any failure; the message names the remediation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from helpers.core.db import DEFAULT_DB_PATH, connect  # noqa: E402
from helpers.core.db_engine import table_exists  # noqa: E402
from helpers.graph.core_periphery_mle import core_periphery_mle  # noqa: E402

METRIC = "core_periphery"
SEED = 42
N_ITER = 50
REMEDIATION = "run `make recompute-hyper` to refresh graph_analytics"


def _planted() -> tuple[dict[str, list[str]], list[str], list[str]]:
    core = [f"Core{k}" for k in range(3)]
    inc = {f"e{k}": core + [f"P{k}"] for k in range(30)}
    return inc, core, [f"P{k}" for k in range(30)]


def check_fast_path() -> tuple[int, list[str]]:
    inc, core, periph = _planted()
    got = core_periphery_mle(inc, n_iter=N_ITER, seed=SEED)
    lines: list[str] = []
    margin_ok = min(got[c] for c in core) > max(got[p] for p in periph)
    if not margin_ok:
        return 1, [
            "hyper-core-periphery: FAIL — planted core did not outrank the periphery "
            f"(min core {min(got[c] for c in core):.3f} <= max periphery "
            f"{max(got[p] for p in periph):.3f}) at seed {SEED}; the port drifted from the model"
        ]
    other = core_periphery_mle(inc, n_iter=N_ITER, seed=SEED + 1000)
    if other == got:
        return 1, [
            "hyper-core-periphery: FAIL — two seeds returned identical values; the pin "
            "is not exercising the fit's seed path"
        ]
    lines.append(
        f"hyper-core-periphery: OK (planted core {min(got[c] for c in core):.3f} > "
        f"max periphery {max(got[p] for p in periph):.3f} at seed {SEED}; seed-sensitive)"
    )
    return 0, lines


def check_live(db_path: str | Path | None = None) -> tuple[int, list[str]]:
    path = Path(db_path) if db_path else DEFAULT_DB_PATH
    if not (path.exists() or path.with_suffix(".duckdb").exists()):
        return 1, [f"hyper-core-periphery: FAIL — research store absent at {path}"]
    conn = connect(path, read_only=True)
    try:
        if not (table_exists(conn, "graph_analytics") and table_exists(conn, "hyper_incidences")):
            return 1, ["hyper-core-periphery: FAIL — graph_analytics or hyper_incidences missing"]
        stored = {
            name: json.loads(raw)
            for name, raw in conn.execute(
                "SELECT entity_name, value FROM graph_analytics WHERE metric = ?", (METRIC,)
            ).fetchall()
        }
        if not stored:
            return 1, [f"hyper-core-periphery: FAIL — no stored {METRIC} rows; {REMEDIATION}"]
        # stored payload: {"value", "seed", "n_iter"} (the lane's scalar shape)
        seed = next(iter(stored.values())).get("seed", SEED)
        n_iter = next(iter(stored.values())).get("n_iter", N_ITER)
        incidence: dict[str, list[str]] = {}
        for edge_type, label, entity in conn.execute(
            "SELECT e.edge_type, e.label, i.entity_name FROM hyper_incidences i "
            "JOIN hyper_edges e ON e.id = i.edge_id ORDER BY e.edge_type, e.label"
        ).fetchall():
            incidence.setdefault(f"{edge_type}:{label}", []).append(entity)
    finally:
        conn.close()
    refit = core_periphery_mle(incidence, n_iter=n_iter, seed=seed)
    drifted = [n for n in stored if n in refit and abs(stored[n]["value"] - refit[n]) > 1e-6]
    if drifted:
        sample = ", ".join(drifted[:5])
        return 1, [
            f"hyper-core-periphery: FAIL — {len(drifted)} stored row(s) disagree with the "
            f"refit at seed={seed}, n_iter={n_iter} (e.g. {sample}); {REMEDIATION}"
        ]
    return 0, [
        f"hyper-core-periphery: OK (live refit at seed={seed}, n_iter={n_iter} reproduces "
        f"{len(stored)} stored rows)"
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--live", action="store_true", help="refit the stored rows (≈20 s; never in the gate)"
    )
    ap.add_argument("--db-path", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    rc, lines = check_live(args.db_path) if args.live else check_fast_path()
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
