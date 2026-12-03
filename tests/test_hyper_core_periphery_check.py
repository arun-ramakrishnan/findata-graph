"""Teeth for the core-periphery QA pin (hyper_cli_gate_adoption S3/S5).

Fast path only: the planted-core fixture and the seed-sensitivity teeth.
``--live`` refits the whole store (≈20 s) and is deliberately never in the gate.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from helpers.validators import hyper_core_periphery_check as hcp  # noqa: E402


def test_fast_path_passes():
    rc, lines = hcp.check_fast_path()
    assert rc == 0
    assert "OK" in lines[0]


def test_planted_core_margin_is_real():
    # The margin the validator claims (min core > max periphery) must hold
    # by a wide band, not a hair: a hair-thin margin would flake on a seed.
    inc, core, periph = hcp._planted()
    from helpers.graph.core_periphery_mle import core_periphery_mle

    got = core_periphery_mle(inc, n_iter=hcp.N_ITER, seed=hcp.SEED)
    assert min(got[c] for c in core) - max(got[p] for p in periph) > 0.2


def test_two_seeds_differ():
    from helpers.graph.core_periphery_mle import core_periphery_mle

    inc, _, _ = hcp._planted()
    a = core_periphery_mle(inc, n_iter=hcp.N_ITER, seed=hcp.SEED)
    b = core_periphery_mle(inc, n_iter=hcp.N_ITER, seed=hcp.SEED + 1000)
    assert a != b
