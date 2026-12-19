"""Family ordering in the bili_sessions table (order_by_lineage)."""

from __future__ import annotations

from helpers.analytics.bili_sessions import order_by_lineage


def _row(sid: str, last_seen: str, parent: str = "") -> dict:
    return {"session": sid, "last_seen": last_seen, "parent": parent}


def test_child_moves_after_its_parent():
    rows = [
        _row("child", "2026-12-20T10:00:00Z", "parent"),
        _row("other", "2026-12-20T09:00:00Z"),
        _row("parent", "2026-12-19T10:00:00Z"),
    ]
    assert [r["session"] for r in order_by_lineage(rows)] == ["parent", "child", "other"]


def test_chain_renders_root_first():
    rows = [
        _row("leaf", "2026-12-20T12:00:00Z", "mid"),
        _row("mid", "2026-12-20T11:00:00Z", "root"),
        _row("root", "2026-12-20T10:00:00Z"),
    ]
    assert [r["session"] for r in order_by_lineage(rows)] == ["root", "mid", "leaf"]


def test_siblings_keep_time_order():
    rows = [
        _row("child_b", "2026-12-20T12:00:00Z", "parent"),
        _row("child_a", "2026-12-20T11:00:00Z", "parent"),
        _row("parent", "2026-12-20T10:00:00Z"),
    ]
    assert [r["session"] for r in order_by_lineage(rows)] == [
        "parent",
        "child_b",
        "child_a",
    ]


def test_absent_parent_leaves_row_alone():
    rows = [
        _row("orphan_child", "2026-12-20T10:00:00Z", "hidden_parent"),
        _row("other", "2026-12-20T09:00:00Z"),
    ]
    assert [r["session"] for r in order_by_lineage(rows)] == ["orphan_child", "other"]


def test_cycle_terminates_and_keeps_every_row_once():
    rows = [
        _row("a", "2026-12-20T10:00:00Z", "b"),
        _row("b", "2026-12-20T09:00:00Z", "a"),
    ]
    out = order_by_lineage(rows)
    assert sorted(r["session"] for r in out) == ["a", "b"]


def test_parent_of_argument_wins_over_row_field():
    rows = [_row("child", "2026-12-20T10:00:00Z"), _row("parent", "2026-12-20T09:00:00Z")]
    out = order_by_lineage(rows, {"child": "parent"})
    assert [r["session"] for r in out] == ["parent", "child"]


def test_prefixed_parent_id_still_resolves():
    rows = [
        _row("child", "2026-12-20T10:00:00Z", "session-parent"),
        _row("parent", "2026-12-20T09:00:00Z"),
    ]
    out = order_by_lineage(rows)
    assert [r["session"] for r in out] == ["parent", "child"]


def test_every_row_survives_exactly_once():
    rows = [
        _row("c1", "2026-12-20T12:00:00Z", "p1"),
        _row("p2", "2026-12-20T11:00:00Z"),
        _row("c2", "2026-12-20T10:00:00Z", "p1"),
        _row("p1", "2026-12-20T09:00:00Z", "p2"),
        _row("c3", "2026-12-20T08:00:00Z", "c1"),
    ]
    out = order_by_lineage(rows)
    ids = [r["session"] for r in out]
    assert len(ids) == len(set(ids)) == len(rows)
    for child, parent in (("c1", "p1"), ("c2", "p1"), ("c3", "c1"), ("p1", "p2")):
        assert ids.index(parent) < ids.index(child), (parent, child, ids)
