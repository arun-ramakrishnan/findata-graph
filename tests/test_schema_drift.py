"""Blocking schema-drift gate (proposal schema_ddl_review_surface S3).

`schema/<engine>/<db>.sql` is the tracked, reviewable DDL surface dumped
from the live `memory/` DBs. A stale file is a lie in the review surface,
so drift FAILS qa (operator decision — blocking, not advisory) instead of
relying on the advisory `make schema-check` report.

SKIP doctrine: `memory/` is gitignored, so a fresh clone has NO live DBs —
there the gate must skip cleanly, not fail (qa must stay runnable off this
machine). Drift only means anything when the source DBs exist.

SERVED doctrine (TestServedStore): a quack-served duckdb store is read over
the wire, whose catalog is lossy — FOREIGN KEY clauses dropped, view bodies
replaced by quack wrappers. `dump_all` must leave it alone and `check` must
compare the wire-visible projection, so a faithful tracked file stays green
whether the server is up or down.

Mutations: (M1) append a comment line to schema/sqlite/corpus.sql → the
drift test goes red naming the file; restore re-green. (M2) an orphan
tracked file in a scratch out-dir → reported by check(); (M3) drop the
SKIP branch → the gate fails on a machine without memory/ DBs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from helpers.misc import schema_dump as sd

REPO_ROOT = Path(__file__).resolve().parents[1]


def _skip_reason() -> str | None:
    if not sd.MEMORY_DIR.is_dir():
        return "no memory/ DBs on this machine (fresh clone) — drift is undefinable"
    if not sd.source_dbs():
        return "no readable DBs under memory/ — drift is undefinable"
    return None


@pytest.fixture(scope="module")
def _live_dbs_present() -> None:
    reason = _skip_reason()
    if reason:
        pytest.skip(reason)


@pytest.mark.usefixtures("_live_dbs_present")
class TestSchemaDrift:
    def test_tracked_ddl_matches_live_dbs(self):
        drift = sd.check()
        assert not drift, (
            "tracked schema/ DDL is stale vs the live memory/ DBs — run "
            "`make schema-dump` and commit:\n  " + "\n  ".join(drift)
        )

    def test_fts5_companion_tables_are_tracked(self):
        """S7/M5 (range review): the shadow matcher is an engine-keyed
        suffix allowlist — real house companion tables (<virtual>_meta/
        _info/_mojo_doc/_ts_doc) must appear in the rendered DDL, not be
        swallowed by the old `<virtual>_anything` prefix match. The drift
        gate above re-renders the same generator, so only THIS assertion
        can catch a matcher regression."""
        expected_by_db = {
            "script_search": (
                "script_search_meta",
                "script_search_info",
                "script_search_mojo_doc",
                "script_search_ts_doc",
            ),
            "doc_search": ("doc_search_meta", "doc_search_info"),
            "memory_search": ("memory_search_meta", "memory_search_info"),
            "research": ("note_search_meta",),
        }
        checked = 0
        for path, engine in sd.source_dbs():
            if path.stem not in expected_by_db:
                continue
            text = sd.sqlite_ddl(path) if engine == "sqlite" else sd.duckdb_ddl(path)
            present = set(re.findall(r"CREATE TABLE\s+([A-Za-z0-9_]+)", text))
            for companion in expected_by_db[path.stem]:
                if companion not in present:
                    continue  # not a live table on this machine
                checked += 1
                assert re.search(rf"CREATE TABLE {companion}\b", text), (
                    f"{companion} missing from the rendered DDL of {path} — the"
                    " shadow matcher is swallowing a real house table again"
                )
        assert checked >= 8, f"only {checked} companion tables checked; expected the 9 live ones"


class TestCheckOrphans:
    def test_orphan_tracked_file_reported(self, tmp_path):
        """A tracked file with no source DB is drift too (the DB was
        deleted/renamed without cleaning schema/)."""
        orphan = tmp_path / "sqlite" / "ghost.sql"
        orphan.parent.mkdir(parents=True)
        orphan.write_text("-- nobody home\n", encoding="utf-8")
        drift = sd.check(tmp_path)
        assert any("ghost.sql" in line and "orphan" in line for line in drift)

    @pytest.mark.usefixtures("_live_dbs_present")
    def test_missing_file_reported(self, tmp_path):
        """Source present, tracked file absent — the 'forgot to dump' class."""
        sources = sd.source_dbs()
        assert sources, "machine has no live DBs; this test needs one"
        path, engine = sources[0]
        drift = sd.check(tmp_path)
        assert any(
            f"{engine}/{path.stem}.sql" in line.replace("\\", "/").replace(f"{tmp_path}/", "")
            and line.startswith("missing:")
            for line in drift
        )


def _no_read(path):  # pragma: no cover - reaching this is the failure
    raise AssertionError(f"dump_all read a served store over the wire: {path}")


class TestServedStore:
    FAITHFUL = (
        "CREATE TABLE things(id INTEGER, tid INTEGER, "
        "FOREIGN KEY(tid) REFERENCES others(id));\n"
        "CREATE VIEW relations AS SELECT t.id FROM things t WHERE t.id > 1;"
    )
    WIRE = (
        "CREATE TABLE things(id INTEGER, tid INTEGER);\n"
        "CREATE VIEW relations AS SELECT * FROM quack_query_by_name('research',"
        " 'FROM main.relations');"
    )

    @pytest.fixture
    def served(self, monkeypatch):
        """One duckdb source, held by a live quack server, whose wire
        render is WIRE; no real DB is touched."""
        db = sd.MEMORY_DIR / "served_fixture.duckdb"
        monkeypatch.setattr(sd, "source_dbs", lambda: [(db, "duckdb")])
        monkeypatch.setattr(sd, "is_served", lambda path: True)
        monkeypatch.setattr(sd, "duckdb_ddl", lambda path: self.WIRE)
        return db

    def _track(self, out_dir, source, body):
        target = out_dir / "duckdb" / f"{source.stem}.sql"
        target.parent.mkdir(parents=True, exist_ok=True)
        rel = source.relative_to(sd.REPO_ROOT)
        target.write_text(sd.render(str(rel), "duckdb", body), encoding="utf-8")
        return target

    def test_dump_all_leaves_a_served_store_alone(self, served, tmp_path, monkeypatch):
        """M4: drop the served skip and the lossy wire render overwrites
        the faithful tracked file."""
        monkeypatch.setattr(sd, "duckdb_ddl", _no_read)
        tracked = self._track(tmp_path, served, self.FAITHFUL)
        before = tracked.read_text(encoding="utf-8")
        written, skipped = sd.dump_all(tmp_path)
        assert written == [] and skipped == [served]
        assert tracked.read_text(encoding="utf-8") == before

    def test_faithful_tracked_file_passes_on_the_wire(self, served, tmp_path):
        """M5: compare raw bodies on a served store and this fails — the
        FK clause and the real view are simply not wire-visible."""
        self._track(tmp_path, served, self.FAITHFUL)
        assert sd.check(tmp_path) == []

    def test_lossy_tracked_file_also_passes(self, served, tmp_path):
        """The db_sync state: a wire dump tracks a served store cleanly
        until it is redumped in file mode."""
        self._track(tmp_path, served, self.WIRE)
        assert sd.check(tmp_path) == []

    def test_wire_visible_change_is_drift(self, served, tmp_path):
        self._track(tmp_path, served, self.FAITHFUL.split("\n")[0])
        drift = sd.check(tmp_path)
        assert len(drift) == 1
        assert drift[0].startswith("stale:") and "wire-visible projection" in drift[0]

    def test_unserved_stays_a_byte_compare(self, served, tmp_path, monkeypatch):
        """Same files, server down: the lossy render is now stale DDL."""
        monkeypatch.setattr(sd, "is_served", lambda path: False)
        self._track(tmp_path, served, self.FAITHFUL)
        drift = sd.check(tmp_path)
        assert len(drift) == 1
        assert drift[0].startswith("stale:") and "wire-visible projection" not in drift[0]

    def test_wire_projection(self):
        body = (
            "CREATE TABLE a(id INTEGER, b_id INTEGER, "
            'FOREIGN KEY(b_id) REFERENCES "main.b"(id));\n'
            "CREATE OR REPLACE VIEW v AS SELECT 1;\n"
            "CREATE TABLE keep(x INTEGER);\n"
            "CREATE VIEW v2 AS SELECT '; --' AS s;"
        )
        assert sd.wire_projection(body) == (
            "CREATE TABLE a(id INTEGER, b_id INTEGER);\n"
            "CREATE VIEW v AS <body>;\n"
            "CREATE TABLE keep(x INTEGER);\n"
            "CREATE VIEW v2 AS <body>;"
        )
        assert sd.wire_projection(self.WIRE) == sd.wire_projection(self.FAITHFUL)
