import pytest
from helpers.graph.graph_fallbacks import _apply_weight_transform

AGG = {(0, 1): 1.0, (1, 2): 0.5, (2, 3): 100.0, (3, 4): 3.0}


def test_identity_is_a_noop():
    assert _apply_weight_transform(dict(AGG), "identity") == AGG


def test_log1p_matches_numpy_and_compresses_spread():
    import math

    out = _apply_weight_transform(dict(AGG), "log1p")
    assert out[(2, 3)] == pytest.approx(math.log1p(100.0))
    assert out[(2, 3)] / out[(1, 2)] < AGG[(2, 3)] / AGG[(1, 2)]


def test_minmax_maps_to_unit_interval():
    out = _apply_weight_transform(dict(AGG), "minmax")
    assert min(out.values()) == 0.0 and max(out.values()) == 1.0


def test_rank_preserves_order():
    out = _apply_weight_transform(dict(AGG), "rank")
    assert out[(2, 3)] == 1.0 and out[(1, 2)] == pytest.approx(0.25)


def test_unknown_transform_raises():
    with pytest.raises(ValueError):
        _apply_weight_transform(dict(AGG), "bogus")
