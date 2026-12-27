#!/usr/bin/env python3
"""Census: per-row WRITE execute() inside loops in helpers/ (AST-based).

Targets the class the perf-audit addendum measured at ~20 ms/row over the
quack wire proxy (sql_duckdb_perf_audit.md:506-509): a loop whose body
issues con.execute(<INSERT|UPDATE|DELETE|MERGE|REPLACE ...>) once per row.
executemany is a batch and is reported separately, not flagged.

This is the repo-resident form of the #577 (§6) follow-up rule: every raw
``duckdb.connect`` bulk writer must run inside ``write_txn`` (or one
explicit transaction); the census re-runs in seconds and names the sites a
reviewer must check. It is ADVISORY — always exits 0, never a gate. The
kind-of-transaction is not inferred here (a site may be safely wrapped by
a caller); the report is the checklist.

Usage::

    .venv/bin/python3 helpers/maintenance/audit_per_row_writes.py
    .venv/bin/python3 helpers/maintenance/audit_per_row_writes.py --json
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]

WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.I)
EXEC = {"execute", "executemany"}
ENGINE_GUARD = re.compile(r"\bis_duckdb_conn\b")

PY_SCAN_RUST_VAR = "PY_SCAN_RUST"


def _py_scan_lane() -> str:
    """``"off"`` / ``"auto"`` / ``"force"`` for the Rust Python-source scanner."""
    raw = os.environ.get(PY_SCAN_RUST_VAR, "").strip().lower()
    if raw in ("0", "off", "false", "no", "python"):
        return "off"
    if raw in ("", "auto"):
        return "auto"
    return "force"


def _py_scan_kernel():
    """`py_scan` module when installed, else None (or loud in force mode)."""
    mode = _py_scan_lane()
    if mode == "off":
        return None
    try:
        import py_scan
    except ImportError:
        if mode == "force":
            raise RuntimeError(f"{PY_SCAN_RUST_VAR} is set but py_scan is not installed") from None
        return None
    return py_scan


def sql_of(call: ast.Call) -> str | None:
    """First-arg SQL text when it is a plain or f-string literal."""
    if not call.args:
        return None
    a = call.args[0]
    if isinstance(a, ast.Constant) and isinstance(a.value, str):
        return a.value
    if isinstance(a, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}"
            for v in a.values
        )
    return None


def loop_nodes(tree: ast.AST):
    for n in ast.walk(tree):
        if isinstance(n, ast.For | ast.While | ast.AsyncFor):
            yield n


_HIT_KEYS = ("file", "line", "loop_line", "kind", "call", "verb", "conn", "engine")


def census() -> tuple[list[dict], list[dict]]:
    hits: list[dict] = []
    files = sorted(_REPO_ROOT.joinpath("helpers").rglob("*.py"))
    kernel = _py_scan_kernel()
    if kernel is not None and hasattr(kernel, "per_row_write_candidates"):
        for row in kernel.per_row_write_candidates([str(p) for p in files], str(_REPO_ROOT)):
            for hit in row:
                hits.append(dict(zip(_HIT_KEYS, hit, strict=True)))
    else:
        for py in files:
            try:
                src = py.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(src)
            except OSError, SyntaxError:
                continue
            parents = _parent_map(tree)
            for loop in loop_nodes(tree):
                hits.extend(_loop_write_hits(py, loop, parents))
    # One deterministic order for both lanes (the Python walk is BFS-ordered;
    # the Rust walk is source-ordered): the text report re-sorts anyway.
    hits.sort(
        key=lambda h: (
            h["file"],
            h["line"],
            h["loop_line"],
            h["kind"],
            h["call"],
            h["verb"],
            h["conn"],
            h["engine"],
        )
    )
    per_row = [h for h in hits if h["call"] == "execute"]
    batched = [h for h in hits if h["call"] == "executemany"]
    return per_row, batched


def _loop_write_hits(py: Path, loop: ast.AST, parents: dict[int, ast.AST]) -> list[dict]:
    hits: list[dict] = []
    for node in ast.walk(loop):
        if node is not loop and isinstance(node, ast.For | ast.While | ast.AsyncFor):
            continue
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr in EXEC):
            continue
        sql = sql_of(node)
        if sql is None or not WRITE.search(sql):
            continue
        if _inside_nested_loop(loop, node):
            continue
        verb = WRITE.search(sql).group(1).upper()  # ty: ignore[missing-union-attribute]  # WRITE.search pre-filtered above
        engine = _engine_guard(node, parents)
        # A loop whose body is a single UNNEST batch is set-based (one
        # statement per layer/partition, not per row) — not a per-row site.
        if engine == "duckdb" and "UNNEST" in sql.upper():
            continue
        hits.append(
            {
                "file": str(py.relative_to(_REPO_ROOT)),
                "line": node.lineno,
                "loop_line": loop.lineno,  # ty: ignore[missing-attribute]  # loop_nodes() yields For/While only
                "kind": type(loop).__name__,
                "call": f.attr,
                "verb": verb,
                "conn": ast.unparse(f.value)[:30]
                if isinstance(f := node.func, ast.Attribute)
                else "",
                "engine": engine,
            }
        )
    return hits


def _parent_map(root: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for p in ast.walk(root):
        for c in ast.iter_child_nodes(p):
            parents[id(c)] = p
    return parents


def _engine_guard(node: ast.AST, parents: dict[int, ast.AST]) -> str:
    """Branch engine of a write under an `is_duckdb_conn` guard.

    Returns "duckdb" when the write sits in the guarded branch (set-based
    path), "sqlite" when it sits in the `else` fallback (per-row loop kept
    for non-DuckDB connections), or "" when no engine guard surrounds it.
    """
    cur = node
    while cur is not None:
        p = parents.get(id(cur))
        if p is None:
            break
        if isinstance(p, ast.If) and ENGINE_GUARD.search(ast.unparse(p.test)):
            return "sqlite" if any(x is cur for x in p.orelse) else "duckdb"
        cur = p
    return ""


def _inside_nested_loop(loop: ast.AST, node: ast.AST) -> bool:
    for inner in ast.walk(loop):
        if inner is not loop and isinstance(inner, ast.For | ast.While | ast.AsyncFor):
            if any(x is node for x in ast.walk(inner)):
                return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit JSON instead of the text report")
    args = ap.parse_args()

    per_row, batched = census()
    if args.json:
        print(
            json.dumps(
                {
                    "per_row_count": len(per_row),
                    "per_row_files": len({h["file"] for h in per_row}),
                    "batched_count": len(batched),
                    "sqlite_fallback_count": sum(1 for h in per_row if h["engine"] == "sqlite"),
                    "duckdb_guard_count": sum(1 for h in per_row if h["engine"] == "duckdb"),
                    "per_row_sites": per_row,
                },
                indent=2,
            )
        )
        return 0

    n_sqlite = sum(1 for h in per_row if h["engine"] == "sqlite")
    n_duckdb = sum(1 for h in per_row if h["engine"] == "duckdb")
    print(
        f"per-row write execute() in loops: {len(per_row)} sites in {len({h['file'] for h in per_row})} files"
    )
    print(
        f"  engine-guarded: {n_duckdb} duckdb-branch (set-based sibling), {n_sqlite} sqlite-fallback"
    )
    print(f"executemany(write) in loops (batched): {len(batched)} sites")
    print()
    by_file: dict[str, list] = {}
    for h in per_row:
        by_file.setdefault(h["file"], []).append(h)
    for f, hs in sorted(by_file.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        print(f"{len(hs):3d}  {f}")
        for h in sorted(hs, key=lambda h: h["line"]):
            tag = f" [{h['engine']}]" if h["engine"] else ""
            print(f"       :{h['line']:<5} {h['kind']:<5} {h['verb']:<6} conn={h['conn']}{tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
