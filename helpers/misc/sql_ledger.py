#!/usr/bin/env python3
"""Statement-level SQL ledger for one child process (S8,
sql_read_path_followups_2026_12_12) — the repo home of the hunt's
bench-side ``sqlprof.py`` prototype (artifacts:
``bench_data/sql_read_path_2026_12/``), generalized to cover every
surface SQL can take in this repo.

``install()`` hooks:

  * ``helpers.core.db_engine._DuckDBConn.execute`` / ``executemany`` and
    ``_DuckDBCursor.fetchall`` / ``fetchone`` / ``__iter__`` — the funnel
    proxy and the raw connection it wraps; fetch walls + rows are
    attributed back to the statement that produced the cursor.
  * ``helpers.core.duckdb_shared.WireConnection.execute`` — quack-wire
    statements, previously invisible to the ledger (suggestions' 249 ms
    of wire SQL read as 0). executemany is NOT hooked: its real body
    loops ``self.execute``, so every row already lands in the execute
    hook.
  * ``duckdb.connect`` and ``sqlite3.connect`` — open wall for both;
    ``sqlite3.connect`` additionally wraps its return in a delegate
    recorder (sqlite has no funnel proxy to double-count). The duckdb
    return is NOT wrapped: it feeds ``_DuckDBConn`` via
    ``connect_funnel``, and a recorder underneath the funnel-class hooks
    would record every statement twice. The raw duckdb connection
    surface IS ``_DuckDBConn``, already hooked.

Reporting rule (the F8 lesson): **a zero means NOT INSTRUMENTED, never
0.** ``report_line()`` and the console dump print ``NOT INSTRUMENTED``
when no statement was recorded through any hooked surface, so a blind
leg is never mistaken for a leg that ran no SQL.

Exit: JSON ledger to ``$SQL_LEDGER_OUT``
(``{"wall_s", "stmts", "opens", "instrumented"}``) and a console top-N
by total wall. Run a target under the ledger::

    python -m helpers.misc.sql_ledger <script.py> [args...]

Per-row hook overhead is ~2 perf_counter reads + 1 add — far below the
DuckDBRow construction it sits next to; totals are wall, not cpu.
"""

from __future__ import annotations

import atexit
import collections
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIP = {
    "db_engine.py",
    "db.py",
    "duckdb_lock.py",
    "duckdb_shared.py",
    "sql_ledger.py",
}

STMTS: dict[tuple, dict] = {}
OPENS: dict[str, dict] = collections.defaultdict(lambda: {"n": 0, "s": 0.0})
T0 = time.perf_counter()
_INSTALLED = False
_ORIGINALS: dict[str, Any] = {}


def _caller(depth: int) -> str:
    f = sys._getframe(depth)
    while f is not None:
        fn = f.f_code.co_filename
        base = os.path.basename(fn)
        if base not in _SKIP and "site-packages" not in fn and not fn.startswith("<"):
            try:
                rel = os.path.relpath(fn, str(_REPO_ROOT))
            except ValueError:
                rel = fn
            return f"{rel}:{f.f_lineno}:{f.f_code.co_name}"
        f = f.f_back
    return "?"


def _norm(sql: str) -> str:
    return " ".join(str(sql).split())[:160]


def _rec(sql: str, who: str) -> dict:
    key = (who, _norm(sql))
    r = STMTS.get(key)
    if r is None:
        r = STMTS[key] = {
            "who": who,
            "sql": _norm(sql),
            "n": 0,
            "exec_s": 0.0,
            "fetch_s": 0.0,
            "rows": 0,
        }
    return r


def report_line() -> str:
    """``NOT INSTRUMENTED`` when the ledger saw no statement (F8 rule:
    print the label, never a zero). Empty string when instrumented."""
    return "" if STMTS else "NOT INSTRUMENTED"


def dump(out_path: str | None = None, top: int = 40, quiet: bool = False) -> dict:
    """Write/print the ledger. Returns the payload that was written."""
    wall = time.perf_counter() - T0
    stmts = sorted(STMTS.values(), key=lambda r: -(r["exec_s"] + r["fetch_s"]))
    for r in stmts:
        r["total_s"] = r["exec_s"] + r["fetch_s"]
        r.pop("_done", None)
    opens = sorted(({"who": k, **v} for k, v in OPENS.items()), key=lambda r: -float(r["s"]))
    payload = {"wall_s": wall, "stmts": stmts, "opens": opens, "instrumented": bool(stmts)}
    out = out_path or os.environ.get("SQL_LEDGER_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1)
    if quiet:
        return payload
    if not stmts:
        print(
            f"\n[sql_ledger] wall {wall:.3f} s — NOT INSTRUMENTED (no statement "
            "recorded through any hooked surface)"
        )
        return payload
    tot = sum(r["total_s"] for r in stmts)
    n = sum(r["n"] for r in stmts)
    rows = sum(r["rows"] for r in stmts)
    print(
        f"\n[sql_ledger] wall {wall:.3f} s | stmts {n} | sql+fetch {tot:.3f} s "
        f"| rows {rows:,} | opens {sum(int(o['n']) for o in opens)} / {sum(float(o['s']) for o in opens):.3f} s"
    )
    print(f"{'total_s':>8} {'exec_s':>7} {'fetch_s':>7} {'n':>5} {'rows':>8}  who  ::  sql")
    for r in stmts[:top]:
        print(
            f"{r['total_s']:8.3f} {r['exec_s']:7.3f} {r['fetch_s']:7.3f} "
            f"{r['n']:5d} {r['rows']:8,d}  {r['who']}  ::  {r['sql'][:120]}"
        )
    if opens:
        print("-- opens")
        for o in opens[:12]:
            print(f"{o['s']:8.3f} s x{o['n']:<3d} {o.get('target', '')[:40]:40s} {o['who']}")
    return payload


class _CursorRecorder:
    """Delegate over a native cursor: fetch walls attributed to the
    recorded statement that produced it."""

    def __init__(self, cur: Any, rec: dict) -> None:
        self._cur = cur
        self._rec = rec

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)

    def fetchall(self):
        t0 = time.perf_counter()
        rows = self._cur.fetchall()
        self._rec["fetch_s"] += time.perf_counter() - t0
        self._rec["rows"] += len(rows)
        return rows

    def fetchone(self):
        t0 = time.perf_counter()
        row = self._cur.fetchone()
        self._rec["fetch_s"] += time.perf_counter() - t0
        if row is None:
            self._rec["_done"] = True
        elif not self._rec.get("_done"):
            self._rec["rows"] += 1
        return row

    def __iter__(self):
        t0 = time.perf_counter()
        rows = list(self._cur)
        self._rec["fetch_s"] += time.perf_counter() - t0
        self._rec["rows"] += len(rows)
        return iter(rows)


class _ConnRecorder:
    """Delegate over a NATIVE connection (duckdb/sqlite) that records
    statement walls. ``__getattr__`` keeps the wrapper interchangeable
    with the real connection for callers."""

    def __init__(self, con: Any, surface: str) -> None:
        self._con = con
        self._surface = surface

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)

    def execute(self, sql: str, *a: Any, **k: Any):
        t0 = time.perf_counter()
        res = self._con.execute(sql, *a, **k)
        rec = _rec(sql, f"{self._surface} {_caller(2)}")
        rec["n"] += 1
        rec["exec_s"] += time.perf_counter() - t0
        return _CursorRecorder(res, rec) if res is not None and res is not self._con else res

    def executemany(self, sql: str, *a: Any, **k: Any):
        t0 = time.perf_counter()
        res = self._con.executemany(sql, *a, **k)
        rec = _rec("MANY " + str(sql), f"{self._surface} {_caller(2)}")
        rec["n"] += 1
        rec["exec_s"] += time.perf_counter() - t0
        return res

    def cursor(self) -> _CursorRecorder:
        return _CursorRecorder(self._con.cursor(), _rec("", f"{self._surface} {_caller(2)}"))


def _hook_funnel_conn(E) -> tuple:
    """Wrap the funnel ``_DuckDBConn`` execute/executemany; returns the
    originals for ``uninstall()``. Each cursor leaves with the record it
    belongs to (``_lgr``) and a first-fetch flag (``_lg_first``)."""
    x_exec, x_many = E._DuckDBConn.execute, E._DuckDBConn.executemany

    def execute(self, sql, parameters=()):
        t0 = time.perf_counter()
        cur = x_exec(self, sql, parameters)
        rec = _rec(sql, _caller(2))
        rec["n"] += 1
        rec["exec_s"] += time.perf_counter() - t0
        cur._lgr = rec  # runtime tag, read back via getattr
        cur._lg_first = True
        return cur

    def executemany(self, sql, parameters=()):
        t0 = time.perf_counter()
        cur = x_many(self, sql, parameters)
        rec = _rec("MANY " + str(sql), _caller(2))
        rec["n"] += 1
        rec["exec_s"] += time.perf_counter() - t0
        cur._lgr = rec
        cur._lg_first = True
        return cur

    E._DuckDBConn.execute = execute
    E._DuckDBConn.executemany = executemany
    return x_exec, x_many


def _hook_funnel_cursor(E) -> tuple:
    """Wrap the funnel ``_DuckDBCursor`` fetches; returns the originals."""
    c_all, c_one, c_iter = (
        E._DuckDBCursor.fetchall,
        E._DuckDBCursor.fetchone,
        E._DuckDBCursor.__iter__,
    )

    def fetchall(self):
        t0 = time.perf_counter()
        rows = c_all(self)
        rec = getattr(self, "_lgr", None)
        if rec is not None:
            rec["fetch_s"] += time.perf_counter() - t0
            rec["rows"] += len(rows)
        return rows

    def fetchone(self):
        t0 = time.perf_counter()
        row = c_one(self)
        rec = getattr(self, "_lgr", None)
        if rec is not None:
            rec["fetch_s"] += time.perf_counter() - t0
            if row is None:
                rec["_done"] = True
            elif not rec.get("_done"):
                rec["rows"] += 1
        return row

    def __iter__(self):
        t0 = time.perf_counter()
        rows = list(c_iter(self))
        rec = getattr(self, "_lgr", None)
        if rec is not None:
            rec["fetch_s"] += time.perf_counter() - t0
            rec["rows"] += len(rows)
        return iter(rows)

    E._DuckDBCursor.fetchall = fetchall
    E._DuckDBCursor.fetchone = fetchone
    E._DuckDBCursor.__iter__ = __iter__
    return c_all, c_one, c_iter


def _hook_funnel(E) -> None:
    """Wrap the funnel ``_DuckDBConn`` execute/executemany and the cursor fetches."""
    _ORIGINALS["funnel"] = _hook_funnel_conn(E) + _hook_funnel_cursor(E)


def _hook_wire(DS) -> None:
    """Wrap the quack-wire ``WireConnection.execute`` when the wire class exists."""
    # --- quack-wire statements (F8: previously invisible) ---
    # execute only: the real executemany LOOPS self.execute, so each row
    # already lands in the execute hook — hooking executemany too would
    # double-count the wall.
    if hasattr(DS, "WireConnection"):
        x_wexec = DS.WireConnection.execute
        _ORIGINALS["wire"] = (x_wexec,)

        def wire_execute(self, sql, parameters=None, **kwargs):
            t0 = time.perf_counter()
            res = x_wexec(self, sql, parameters, **kwargs)
            rec = _rec(sql, f"wire {_caller(2)}")
            rec["n"] += 1
            rec["exec_s"] += time.perf_counter() - t0
            return res

        DS.WireConnection.execute = wire_execute


def _hook_connects(duckdb, sqlite3) -> None:
    """Record opens; sqlite conns additionally wrapped in a recorder."""
    # --- opens; sqlite conns additionally wrapped in a recorder ---
    # duckdb.connect records OPENS ONLY (prototype parity): its native
    # return feeds _DuckDBConn via connect_funnel, and a recorder wrapper
    # underneath would double-count every funnel statement (funnel-class
    # hook + native-recorder hook on the same SQL). The raw duckdb
    # connection surface IS the funnel proxy's _DuckDBConn, already
    # hooked above. sqlite has no such overlap — sqlite3.connect returns
    # a plain connection the funnel never wraps, so its statements are
    # invisible without the recorder.
    x_connect = duckdb.connect
    x_sqlite_connect = sqlite3.connect
    _ORIGINALS["connect"] = (x_connect, x_sqlite_connect)

    def connect(*a, **k):
        t0 = time.perf_counter()
        con = x_connect(*a, **k)
        o = OPENS[_caller(2)]
        o["n"] += 1
        o["s"] += time.perf_counter() - t0
        o.setdefault("target", str(a[0] if a else k.get("database", "?")))
        return con

    def sqlite_connect(*a, **k):
        t0 = time.perf_counter()
        con = x_sqlite_connect(*a, **k)
        o = OPENS[_caller(2)]
        o["n"] += 1
        o["s"] += time.perf_counter() - t0
        o.setdefault("target", str(a[0] if a else k.get("database", "?")))
        return _ConnRecorder(con, "sqlite")

    duckdb.connect = connect
    sqlite3.connect = sqlite_connect


def install(top: int = 40, quiet: bool = False, register_atexit: bool = True) -> None:
    """Hook every SQL surface. Idempotent: a second install() is a no-op
    (tests install/uninstall around fixtures)."""
    global _INSTALLED
    if _INSTALLED:
        return
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from helpers.core import db_engine as E
    from helpers.core import duckdb_shared as DS

    import duckdb

    # --- funnel duckdb classes (proxy + the raw conn it wraps) ---
    _hook_funnel(E)
    # --- quack-wire statements (F8: previously invisible) ---
    _hook_wire(DS)

    # --- opens; sqlite conns additionally wrapped in a recorder ---
    _hook_connects(duckdb, sqlite3)

    _INSTALLED = True
    if register_atexit:

        def _at_dump() -> None:
            dump(top=top, quiet=quiet)

        atexit.register(_at_dump)


def uninstall() -> None:
    """Restore every hooked surface (tests use this; not process-safe
    past a dump() — the ledger is meant to live for one child run)."""
    global _INSTALLED
    if not _INSTALLED:
        return
    from helpers.core import db_engine as E
    from helpers.core import duckdb_shared as DS

    import duckdb

    x_exec, x_many, c_all, c_one, c_iter = _ORIGINALS["funnel"]
    E._DuckDBConn.execute = x_exec
    E._DuckDBConn.executemany = x_many
    E._DuckDBCursor.fetchall = c_all
    E._DuckDBCursor.fetchone = c_one
    E._DuckDBCursor.__iter__ = c_iter
    if "wire" in _ORIGINALS:
        (x_wexec,) = _ORIGINALS["wire"]
        DS.WireConnection.execute = x_wexec
    x_connect, x_sqlite_connect = _ORIGINALS["connect"]
    duckdb.connect = x_connect
    sqlite3.connect = x_sqlite_connect
    _INSTALLED = False


def main(argv: list[str] | None = None) -> int:
    """Run a target script under the ledger: ``python -m
    helpers.misc.sql_ledger <script.py> [args...]``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    target, *rest = argv
    # no atexit dump: the finally below owns the single dump (a second
    # registration printed every ledger twice).
    install(register_atexit=False)
    sys.argv = [target, *rest]
    import runpy

    try:
        runpy.run_path(target, run_name="__main__")
    finally:
        dump()
    return 0


if __name__ == "__main__":
    sys.exit(main())
