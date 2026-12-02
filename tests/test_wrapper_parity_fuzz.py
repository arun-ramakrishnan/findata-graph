"""Wrapper-output parity fuzz (sql_lint_fuzz S2 spike).

Hypothesis-fuzzed seed CONTENT, not predicates: each example extends the
hermetic fixture (tests/fixtures/seed_research_db.py) with extra entities,
market-cap tags, acquired/jv_with edges (dated or not), sector memberships
(including dual membership) and edition participations — then asserts the
C-series read wrappers give IDENTICAL output through both connection faces:

  * the fixture sqlite conn — ``_c_series_ro_conn`` materialises a sibling
    .duckdb from the fixture store and reads there, and
  * an explicit DuckDB conn on ``connect(db, rebuild=True)`` of the same
    mutated seed.

Engine parity is the spike's point: the wrapper semantics already have
independent raw-SQL references in tests/test_sql_query_correctness.py on
hand-picked content; this module generalises the CONTENT axis and pins
that no engine-visible drift appears as content varies. Light invariants
(deterministic ranking, monotone counts) ride along.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.fixtures.seed_research_db import build_seed_db

pytest.importorskip("duckdb")

from helpers.graph.query import (  # noqa: E402
    co_mention_top,
    connect,
    cross_sector_bridges,
    edges_by_year,
)

_EXTRA_COMPANIES = ["Alpha Co", "Beta Ltd", "Gamma Industries", "İpek A.Ş.", "Delta & Sons"]
_SECTORS = ["Energy", "Logistics"]
_EDITION_LABELS = ["Edition Delta", "Edition Epsilon"]
_EDGE_TYPES = ["acquired", "jv_with"]
_CAPS = ["market_cap/large_cap", "market_cap/mid_cap", "market_cap/small_cap"]

_company_st = st.sampled_from(_EXTRA_COMPANIES)
_sector_st = st.sampled_from(_SECTORS)
_cap_st = st.sampled_from(_CAPS)
_seeded_st = st.sampled_from(["Infosys", "HDFC Bank", "ICICI Bank", "Cap Conflict Co"])
_date_st = st.one_of(st.none(), st.dates(min_value=date(2018, 1, 1), max_value=date(2025, 12, 31)))


@st.composite
def _fuzz_content(draw):
    companies = draw(st.lists(_company_st, unique=True, max_size=len(_EXTRA_COMPANIES)))
    every = sorted(set(companies) | {"Infosys", "HDFC Bank"})
    # tags ride the EXTRA pool only — the seed already tags its own companies
    # and (entity, tag) is a PK pair
    tags = sorted(set(draw(st.lists(st.tuples(_company_st, _cap_st), max_size=6))))
    # edges: src from the extra pool, dst may be a seeded company; no
    # self-loops, no (a,b,t)/(b,a,t) double-insert (UNIQUE + mirror law)
    seen: set[tuple[str, str, str]] = set()
    edges = []
    for src, dst, kind in draw(
        st.lists(
            st.tuples(_company_st, st.sampled_from(every), st.sampled_from(_EDGE_TYPES)),
            max_size=8,
        )
    ):
        if src == dst or (src, dst, kind) in seen or (dst, src, kind) in seen:
            continue
        seen.add((src, dst, kind))
        edges.append((src, dst, kind, draw(_date_st)))
    # sector membership: 0-2 sectors per extra company (dual membership welcome)
    membership = [
        (company, sector)
        for company in companies
        for sector in draw(st.lists(_sector_st, max_size=2, unique=True))
    ]
    # edition participations over the joint name pool
    editions = [
        (label, draw(st.lists(_seeded_st | _company_st, unique=True, max_size=6)))
        for label in _EDITION_LABELS
        if draw(st.booleans())
    ]
    return {
        "companies": companies,
        "tags": tags,
        "edges": edges,
        "membership": membership,
        "editions": editions,
    }


def _open_sqlite(db) -> sqlite3.Connection:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    return con


def _apply_content(con: sqlite3.Connection, content) -> None:
    """Insert the fuzz content into the SQLITE seed (the source of truth).

    Plain INSERTs only — everything the C-series wrappers read downstream
    is MATERIALISED from these tables, so the DuckDB side must derive the
    same answers from this content or the parity assert fires.
    """
    if content["companies"]:
        con.executemany(
            "INSERT INTO entities (name, entity_type) VALUES (?, 'company')",
            [(c,) for c in content["companies"]],
        )
    if content["tags"]:
        con.executemany("INSERT INTO entity_tags (entity_name, tag) VALUES (?, ?)", content["tags"])
    sector_ids = {s: 21 + i for i, s in enumerate(_SECTORS)}
    con.executemany(
        "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?, 'sector', ?, 'fuzz')",
        [(eid, s) for s, eid in sector_ids.items()],
    )
    if content["membership"]:
        con.executemany(
            "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
            [(sector_ids[s], c) for c, s in content["membership"]],
        )
    edition_rows = []
    incidence_rows = []
    for i, (label, members) in enumerate(content["editions"]):
        eid = 31 + i
        edition_rows.append((eid, label))
        incidence_rows.extend((eid, m) for m in members)
    if edition_rows:
        con.executemany(
            "INSERT INTO hyper_edges (id, edge_type, label, source_ref) VALUES (?, 'edition', ?, 'fuzz')",
            edition_rows,
        )
    if incidence_rows:
        con.executemany(
            "INSERT INTO hyper_incidences (edge_id, entity_name) VALUES (?, ?)",
            incidence_rows,
        )
    if content["edges"]:
        con.executemany(
            "INSERT INTO graph_edges (source, target, edge_type, source_ref, valid_from) "
            "VALUES (?,?,?,?,?)",
            [
                (s, t, k, "fuzz", None if d is None else d.isoformat())
                for s, t, k, d in content["edges"]
            ],
        )
    con.commit()


def _read_all(conn, n=20):
    return {
        "co_mention_top": co_mention_top(n, conn),
        "cross_sector_bridges": cross_sector_bridges(conn),
        "edges_by_year": edges_by_year(conn),
    }


@settings(
    max_examples=15,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(content=_fuzz_content())
def test_c_series_parity_sqlite_conn_vs_duckdb_conn(tmp_path, content):
    db = build_seed_db(tmp_path / "seed.db")
    scon = _open_sqlite(db)
    try:
        _apply_content(scon, content)
        # 1. The sqlite-conn face: each wrapper materialises its own sibling
        #    .duckdb from the mutated seed and reads there (owned → closed).
        via_sqlite = _read_all(scon)
        # 2. The explicit-duck face: materialise the same seed ourselves and
        #    hand the wrapper the open DuckDB conn. Kept open ONLY after the
        #    sqlite face finished — an open RW duckdb file excludes every
        #    other opener, including the sibling build path.
        dcon = connect(db, rebuild=True)
        try:
            via_duck = _read_all(dcon)
            assert via_sqlite == via_duck
            # 3. Determinism on the duck face: a second read is byte-stable.
            assert _read_all(dcon) == via_duck
            # 4. Light invariant: co-mention counts are sorted desc, names asc
            #    (the wrapper's ORDER BY contract holds for ANY content).
            ranked = via_duck["co_mention_top"]
            keys = [(-r["co_mentions"], r["entity"]) for r in ranked]
            assert keys == sorted(keys)
        finally:
            dcon.close()
    finally:
        scon.close()
