#!/usr/bin/env python3
"""Dump live DDL from every DB under memory/ into the tracked schema/ tree.

The live schema previously existed only inside gitignored DB files and
Python DDL constants (rebuild_schema.py), so a PR that changed a table
had no reviewable artifact and no linter saw the DDL. This dump makes it
a tracked, reviewable, lintable surface — proposal
doc/improvements/archive/tooling/schema_ddl_review_surface.md.

Layout is schema/<engine>/<db-stem>.sql; the engine directory doubles as
the sqlfluff dialect selector (review_scan maps sqlite/ -> sqlite,
duckdb/ -> duckdb).

Rules that make drift meaningful (a diff is schema intent, not churn):
- classification by MAGIC BYTES, never extension (graph.xdist-shared.duckdb
  is a .duckdb-named scratch copy and is skipped by name anyway);
- deterministic emission: sqlite objects in sqlite_master.rowid order
  (creation order, the stable choice snapshot_db.py already relies on),
  duckdb tables in name order; no timestamps, no volatile stats;
- shadow tables of a virtual table (fts5) are EXCLUDED — the
  CREATE VIRTUAL TABLE statement recreates them; keeping them would
  make the file non-replayable and churn on every rebuild;
- internal sqlite_% objects excluded;
- header comment carries the repo-relative source path and a sha256 of
  the DDL body, so `--check` is a byte compare — EXCEPT on a quack-served
  store: the wire catalog is lossy (FOREIGN KEY clauses dropped, view
  bodies replaced by their quack wrapper), so there `--check` compares the
  wire-visible projection and `make schema-dump` leaves the tracked file
  alone (stop the server first for a faithful dump).

Run via `make schema-dump` (write) / `make schema-check` (drift report).
Advisory on its own; the BLOCKING gate is tests/test_schema_drift.py.

Mutations: (M4) drop the served skip in `dump_all` → the served-store
tests fail (a lossy dump overwrites the faithful tracked file).
(M5) compare raw bodies on a served store → the wire-projection tests
fail (a faithful tracked file reads as stale whenever the server is up).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
# entry-point bootstrap: this file runs as `python3 helpers/misc/schema_dump.py`,
# where the repo root is NOT on sys.path (static_checks guards the ordering).
sys.path.insert(0, str(REPO_ROOT))
from helpers.core.db import connect  # noqa: E402

MEMORY_DIR = REPO_ROOT / "memory"
SCHEMA_DIR = REPO_ROOT / "schema"

SQLITE_MAGIC = b"SQLite format 3\x00"
DUCKDB_MAGIC = b"DUCK"

# A pytest-xdist shared copy is scratch, not an index (same bytes as
# graph.duckdb, different inode). Anything matching is never a source.
SKIP_NAME_PARTS = (".xdist-",)

_SERVED_HINT = (
    "served stores: `make quack-stop` first — a faithful dump (and the full"
    " byte compare) needs file mode; `make quack-start` after."
)


def classify(path: Path) -> str | None:
    """'sqlite' | 'duckdb' | None by magic bytes — never by extension."""
    with path.open("rb") as fh:
        head = fh.read(16)
    if head.startswith(SQLITE_MAGIC):
        return "sqlite"
    if DUCKDB_MAGIC in head:
        return "duckdb"
    return None


def source_dbs() -> list[tuple[Path, str]]:
    """(path, engine) for every live DB under memory/, sorted."""
    out: list[tuple[Path, str]] = []
    if not MEMORY_DIR.is_dir():
        return out
    for p in sorted(MEMORY_DIR.rglob("*")):
        if not p.is_file() or p.suffix not in (".db", ".duckdb"):
            continue
        if any(part in p.name for part in SKIP_NAME_PARTS):
            continue
        engine = classify(p)
        if engine is None:
            continue
        out.append((p, engine))
    return out


def _virtual_modules(con: sqlite3.Connection) -> dict[str, str]:
    """Virtual table name -> module (e.g. 'fts5'), lowercased."""
    rows = con.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql LIKE '%VIRTUAL TABLE%'"
    ).fetchall()
    out: dict[str, str] = {}
    for name, sql in rows:
        m = re.search(r"USING\s+(\w+)", sql or "", re.IGNORECASE)
        out[name] = m.group(1).lower() if m else ""
    return out


# Shadow-table suffixes per virtual-table module. FTS5 creates exactly the
# five. (The sqlite-vec extension's shadow tables were retired with the
# extension, 2026-11-05, duckdb_pure_stack S2: the note_search vector
# mirror is now a DuckDB sidecar, so no SQLite db on the dump surface
# carries vector virtual tables.)
_SHADOW_SUFFIXES: dict[str, frozenset[str]] = {
    "fts5": frozenset({"data", "idx", "content", "docsize", "config"}),
}


def _is_shadow(name: str, virtual_modules: dict[str, str]) -> bool:
    """True for fts5 shadow tables of a virtual table. The CREATE
    VIRTUAL TABLE statement recreates its shadows, so emitting them would
    make the dump non-replayable.

    S7/M5 (range review): suffix allowlist keyed on the virtual table
    module -- NOT the old `<virtual>_anything` prefix match, which
    swallowed real house companion tables (script_search_meta/info/
    mojo_doc/ts_doc, doc_search_meta/info, memory_search_meta/info,
    note_search_meta) from the tracked DDL surface; the drift test
    re-rendered the same generator and could not notice."""
    for virtual, module in virtual_modules.items():
        if not name.startswith(virtual + "_"):
            continue
        rest = name[len(virtual) + 1 :]
        if rest in _SHADOW_SUFFIXES.get(module, frozenset()):
            return True
    return False


def sqlite_ddl(path: Path) -> str:
    """Replayable sqlite DDL: tables (virtual included), indexes, views,
    triggers — creation order — shadows and internals excluded.

    Opens through the house connect(read_only=True) — same mode=ro URI the
    raw open used, so a missing or non-sqlite target fails loudly instead of
    creating a phantom 0-byte db — without needing a static_checks exemption."""
    con = connect(path, read_only=True)
    try:
        virtual_modules = _virtual_modules(con)
        blocks: list[str] = []
        for kind in ("table", "index", "view", "trigger"):
            rows = con.execute(
                "SELECT name, sql FROM sqlite_master WHERE type=? AND sql IS NOT NULL "
                "ORDER BY rowid",
                (kind,),
            ).fetchall()
            for name, sql in rows:
                if name.startswith("sqlite_"):
                    continue
                if kind == "table" and _is_shadow(name, virtual_modules):
                    continue
                if kind in ("index", "trigger") and _is_shadow(name, virtual_modules):
                    continue
                blocks.append(sql.rstrip().rstrip(";") + ";")
        return "\n".join(blocks)
    finally:
        con.close()


def duckdb_ddl(path: Path) -> str:
    """Replayable duckdb DDL: tables then views, name order.

    Opens through the Slice B funnel — a resident quack server holding
    the store excludes every file-mode open (schema-check leg, run 1757).

    FAITHFUL only in file mode. Over the wire the catalog is lossy:
    `duckdb_tables().sql` comes back without its FOREIGN KEY clauses and
    every view is its quack wrapper
    (``CREATE VIEW v AS SELECT * FROM quack_query_by_name(...)``), so a
    wire dump reads like schema intent and is never replayable —
    db_sync (c2f530869) committed such a dump of research.duckdb (six FK
    constraints gone, three views as wrappers). `dump_all` therefore skips
    a served store and `check` compares `wire_projection` there.

    Waits out a bounded long holder: the md-lint leg writes its
    ``md_lint_cache`` sidecar with an exclusive DuckDB lock for the whole
    lint scan, and in a parallel qa battery the two legs collide (run
    4925: "Could not set lock on … md_lint_cache.duckdb"). The extended
    2/10/48 s ladder lets the read land after the lint run instead of
    failing the leg on scheduling."""
    from helpers.misc.duckdb_lock import _EXTENDED_RETRY_DELAYS_S, open_read_only

    con = open_read_only(path, delays=_EXTENDED_RETRY_DELAYS_S)
    try:
        blocks: list[str] = []
        for catalog, name_col in (
            ("duckdb_tables()", "table_name"),
            ("duckdb_views()", "view_name"),
        ):
            rows = con.execute(
                f"SELECT schema_name, {name_col}, sql FROM {catalog} "  # noqa: S608  # both the catalog and the column are fixed constants
                "WHERE internal = false AND sql IS NOT NULL ORDER BY schema_name, 2"
            ).fetchall()
            for _schema, _name, sql in rows:
                blocks.append(sql.rstrip().rstrip(";") + ";")
        return "\n".join(blocks)
    finally:
        con.close()


def is_served(path: Path) -> bool:
    """True when a live quack server holds `path` — then `duckdb_ddl`
    reads the wire, which is a lossy view of the catalog."""
    from helpers.core.duckdb_shared import is_served as _served

    return _served(path)


# What the wire hides: the FOREIGN KEY clause of a CREATE TABLE, and the
# body of a view (it comes back as its quack wrapper).
_FK_CLAUSE = re.compile(r",\s*FOREIGN KEY\s*\([^)]*\)\s*REFERENCES\s+\"?[\w.]+\"?\s*\([^)]*\)")
_VIEW_BODY = re.compile(r"CREATE(?: OR REPLACE)? VIEW\s+([\w.\"]+)\s+AS\b.*?;(?=\n|$)", re.S)


def wire_projection(body: str) -> str:
    """What the wire shows of a DDL body: FOREIGN KEY clauses removed,
    every view body masked to its name. Applied to BOTH sides of a
    served-store compare, so a faithful tracked file and the lossy wire
    render agree on everything the wire can actually show."""
    masked = _VIEW_BODY.sub(lambda m: f"CREATE VIEW {m.group(1)} AS <body>;", body)
    return _FK_CLAUSE.sub("", masked)


def _body_of(rendered: str) -> str:
    """The DDL body under `render`'s four-line header."""
    return "\n".join(rendered.split("\n")[4:]).rstrip("\n")


def render(rel_source: str, engine: str, body: str) -> str:
    digest = hashlib.sha256(body.encode()).hexdigest()[:12]
    header = (
        f"-- LIVE DDL dump — generated by helpers/misc/schema_dump.py; DO NOT EDIT\n"
        f"-- source: {rel_source} ({engine})\n"
        f"-- body sha256: {digest}\n"
        f"-- refresh: make schema-dump\n"
    )
    return header + body + "\n"


def dump_all(out_dir: Path = SCHEMA_DIR) -> tuple[list[Path], list[Path]]:
    """Write every DB's DDL; returns (files written, sources skipped).

    A quack-served duckdb store is skipped, not dumped: the wire render is
    lossy (`duckdb_ddl`), and writing it would replace a faithful tracked
    file with one that has no FOREIGN KEY constraints and wrapper views.
    Its tracked file is left as-is; `make quack-stop` then `make
    schema-dump` gives the faithful dump."""
    written: list[Path] = []
    skipped: list[Path] = []
    for path, engine in source_dbs():
        if engine == "duckdb" and is_served(path):
            print(
                f"  SKIPPED {path.relative_to(REPO_ROOT)} — quack-served; the wire catalog is lossy"
            )
            skipped.append(path)
            continue
        body = sqlite_ddl(path) if engine == "sqlite" else duckdb_ddl(path)
        target = out_dir / engine / f"{path.stem}.sql"
        target.parent.mkdir(parents=True, exist_ok=True)
        rel = path.relative_to(REPO_ROOT)
        target.write_text(render(str(rel), engine, body), encoding="utf-8")
        written.append(target)
    return written, skipped


def check(out_dir: Path = SCHEMA_DIR) -> list[str]:
    """Drift: (a) tracked file vs fresh render, (b) source DB with no
    tracked file. Returns human-readable drift lines; empty = fresh.

    A quack-served duckdb store is compared on `wire_projection` of both
    sides (the wire render is lossy); everything else is a byte compare."""

    def disp(p: Path) -> str:
        # relative to the repo when inside it, absolute otherwise —
        # check() must work on a scratch out-dir too (the drift test's)
        try:
            return str(p.relative_to(REPO_ROOT))
        except ValueError:
            return str(p)

    drift: list[str] = []
    seen: set[Path] = set()
    for path, engine in source_dbs():
        target = out_dir / engine / f"{path.stem}.sql"
        seen.add(target)
        body = sqlite_ddl(path) if engine == "sqlite" else duckdb_ddl(path)
        rel = path.relative_to(REPO_ROOT)
        expected = render(str(rel), engine, body)
        if not target.exists():
            drift.append(f"missing: {disp(target)} (source {rel})")
        elif engine == "duckdb" and is_served(path):
            tracked = _body_of(target.read_text(encoding="utf-8"))
            if wire_projection(tracked) != wire_projection(body):
                drift.append(
                    f"stale: {disp(target)} (source {rel} changed; wire-visible projection)"
                )
        elif target.read_text(encoding="utf-8") != expected:
            drift.append(f"stale: {disp(target)} (source {rel} changed)")
    for tracked in sorted(out_dir.rglob("*.sql")):
        if tracked not in seen:
            drift.append(f"orphan: {disp(tracked)} (no source DB)")
    return drift


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="report drift, write nothing")
    ap.add_argument(
        "--out",
        default=str(SCHEMA_DIR),
        help=f"output tree (default {SCHEMA_DIR})",
    )
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    if not MEMORY_DIR.is_dir():
        print("no memory/ DBs on this machine — nothing to dump (SKIP, not a failure)")
        return 0
    sources = source_dbs()
    if not sources:
        print("no readable DBs under memory/ — nothing to dump (SKIP, not a failure)")
        return 0
    served = [p for p, engine in sources if engine == "duckdb" and is_served(p)]
    if args.check:
        drift = check(out_dir)
        if drift:
            print(f"schema drift ({len(drift)}):")
            for line in drift:
                print(f"  {line}")
            print("refresh with: make schema-dump")
            if served:
                print(_SERVED_HINT)
            return 1
        print(f"schema ok: {len(sources)} DBs match their tracked DDL")
        if served:
            print(
                f"  {len(served)} of them quack-served, compared on the wire-visible"
                " projection (FOREIGN KEY clauses and view bodies are not wire-visible)"
            )
        return 0
    written, skipped = dump_all(out_dir)
    for f in written:
        print(f"  {f.relative_to(REPO_ROOT)}")
    drift = check(out_dir)
    print(
        f"schema-dump: wrote {len(written)} files; drift check: {'clean' if not drift else 'FAILED'}"
    )
    if skipped:
        print(f"  SKIPPED {len(skipped)} quack-served store(s); their tracked DDL is unchanged.")
        print(f"  {_SERVED_HINT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
