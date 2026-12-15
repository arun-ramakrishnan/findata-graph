#!/usr/bin/env python3
"""Certified SQL attributes — named, read-only expressions over the graph views.

Path B of ``doc/local/evaluations/auto_ontology_assessment.md`` (§8.3): the
bank's 27 SQL entries repeat the same joins/expressions inline, and the
assessment's proposed names (``latest_market_cap_tag``,
``stake_pct_normalized``, ``supply_chokepoint_score``) do not exist in code.
This module is the missing reusable-expression layer: each attribute is a
DuckDB scalar or table macro over the store's existing tables, installed in
one call so a bank entry (or an analyst) can name the operation instead of
re-deriving it.

Two properties keep the layer honest:

* **Read-only.** Every body is a SELECT; nothing writes, creates tables, or
  touches provenance columns.
* **Prefix-aware.** The same attribute must answer on the Parquet snapshot
  (views mounted as ``<side>__<name>``) and on the live store (bare table
  names). ``install(con, prefix="sqlite__")`` renders the snapshot form,
  ``install(con)`` the live form; the SQL text is otherwise identical.

The registry is deliberately small and mechanical. An attribute earns its
name by being reused verbatim, not by being clever; pins are the bank's job,
not this module's.

One wrinkle is the quack wire. A table macro can be *defined* on a wire
connection but not *called*: the unqualified call is shipped to the server
as text (and the server has no such macro), while a ``temp.main.``-qualified
call binds the client-side macro into a plan that mixes a local object with
the store, where DuckDB 2.0 allows a single streaming scan. So
:func:`query` returns a table attribute's body there instead
(:func:`wire_statement`) — a statement naming only store tables is sent to
the server whole, where neither limit applies. Scalar attributes and every
file-mode connection keep the macro call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import duckdb

from helpers.core import duckdb_shared as _ds

# Scalar attributes return one value; table attributes return rows.
SCALAR = "scalar"
TABLE = "table"


@dataclass(frozen=True)
class Attribute:
    """One certified expression.

    ``params`` are the macro argument names (also the bank entry's
    ``params.args`` order). ``body`` is a SELECT with ``{p}`` standing for
    the store prefix (``""`` live, ``"sqlite__"`` snapshot).
    """

    name: str
    kind: str
    params: tuple[str, ...]
    body: str
    description: str

    @property
    def signature(self) -> str:
        return f"{self.name}({', '.join(self.params)})"

    def render(self, prefix: str = "") -> str:
        return self.body.replace("{p}", prefix)


ATTRIBUTES: tuple[Attribute, ...] = (
    Attribute(
        name="entity_by_identifier",
        kind=SCALAR,
        params=("ident_value",),
        body=(
            "SELECT entity_name FROM {p}entity_identifiers "
            "WHERE identifier_value = ident_value ORDER BY 1 LIMIT 1"
        ),
        description="Entity name for an ISIN/FIGI/CIN-style identifier value.",
    ),
    Attribute(
        name="edge_neighbors",
        kind=TABLE,
        params=("src", "etype"),
        body=(
            "SELECT target FROM {p}graph_edges "
            "WHERE source = src AND edge_type = etype ORDER BY target"
        ),
        description="Outbound neighbours of one entity for one edge type.",
    ),
    Attribute(
        name="edge_inbound",
        kind=TABLE,
        params=("dst", "etype"),
        body=(
            "SELECT source FROM {p}graph_edges "
            "WHERE target = dst AND edge_type = etype ORDER BY source"
        ),
        description="Inbound neighbours of one entity for one edge type.",
    ),
    Attribute(
        name="hyperedge_members",
        kind=TABLE,
        params=("etype", "elabel"),
        body=(
            "SELECT DISTINCT hi.entity_name "
            "FROM {p}hyper_incidences hi "
            "JOIN {p}hyper_edges he ON he.id = hi.edge_id "
            "WHERE he.edge_type = etype AND he.label = elabel ORDER BY 1"
        ),
        description="Distinct member entities of one labelled hyperedge.",
    ),
    Attribute(
        name="hyperedge_label_census",
        kind=TABLE,
        params=("etype",),
        body=("SELECT label FROM {p}hyper_edges WHERE edge_type = etype ORDER BY label"),
        description="Every label carried by one hyperedge type.",
    ),
    Attribute(
        name="co_members",
        kind=TABLE,
        params=("entity_name", "min_k"),
        body=(
            "SELECT i2.entity_name AS peer, he.edge_type, he.label, "
            "COUNT(DISTINCT i2.edge_id) AS shared_h "
            "FROM {p}hyper_incidences i1 "
            "JOIN {p}hyper_incidences i2 ON i2.edge_id = i1.edge_id "
            "AND i2.entity_name <> i1.entity_name "
            "JOIN {p}hyper_edges he ON he.id = i1.edge_id "
            "JOIN (SELECT edge_id, COUNT(*) AS n FROM {p}hyper_incidences GROUP BY 1) sz "
            "ON sz.edge_id = i1.edge_id "
            "WHERE i1.entity_name = entity_name AND sz.n >= min_k "
            "GROUP BY 1, 2, 3 ORDER BY shared_h DESC, peer, he.edge_type, he.label"
        ),
        description="Peers sharing a hyperedge with an entity (edges of size >= min_k).",
    ),
    Attribute(
        name="shared_hyperedges",
        kind=TABLE,
        params=("entity_a", "entity_b"),
        body=(
            "SELECT he.edge_type, he.label, sz.n AS size "
            "FROM {p}hyper_incidences ia "
            "JOIN {p}hyper_incidences ib ON ib.edge_id = ia.edge_id "
            "JOIN {p}hyper_edges he ON he.id = ia.edge_id "
            "JOIN (SELECT edge_id, COUNT(*) AS n FROM {p}hyper_incidences GROUP BY 1) sz "
            "ON sz.edge_id = ia.edge_id "
            "WHERE ia.entity_name = entity_a AND ib.entity_name = entity_b "
            "ORDER BY size DESC, he.edge_type, he.label"
        ),
        description="Labelled hyperedges containing both entities (with their size).",
    ),
    Attribute(
        name="hyperedge_profile",
        kind=TABLE,
        params=("etype", "elabel"),
        body=(
            "SELECT hi.entity_name, hi.role, hi.valid_from "
            "FROM {p}hyper_incidences hi "
            "JOIN {p}hyper_edges he ON he.id = hi.edge_id "
            "WHERE he.edge_type = etype AND he.label = elabel ORDER BY hi.entity_name"
        ),
        description="One row per incidence of a labelled hyperedge: member, role, valid_from.",
    ),
    Attribute(
        name="metric_lookup",
        kind=TABLE,
        params=("metric", "entity_name", "top_k"),
        body=(
            "WITH ask AS (SELECT metric AS want_metric, entity_name AS want_entity, top_k AS want_k), "
            "pop AS (SELECT ga.entity_name, ga.metric, ga.value, ga.computed_at, "
            "ROW_NUMBER() OVER (PARTITION BY ga.metric ORDER BY "
            "TRY_CAST(json_extract_string(ga.value, '$.value') AS DOUBLE) DESC NULLS LAST, "
            "ga.entity_name) AS rank "
            "FROM {p}graph_analytics ga JOIN ask ON ask.want_metric = ga.metric) "
            "SELECT pop.entity_name, pop.metric, pop.value, pop.rank, pop.computed_at "
            "FROM pop JOIN ask ON TRUE "
            "WHERE (ask.want_entity IS NULL OR pop.entity_name = ask.want_entity) "
            "AND (ask.want_entity IS NOT NULL OR pop.rank <= ask.want_k) ORDER BY pop.rank"
        ),
        description="Ranked graph_analytics value for one entity, or top_k rows when entity_name IS NULL.",
    ),
    Attribute(
        name="hyper_neighbors",
        kind=TABLE,
        params=("entity_name", "min_k"),
        body=(
            "SELECT he.edge_type, he.label, sz.n AS size "
            "FROM {p}hyper_incidences hi "
            "JOIN {p}hyper_edges he ON he.id = hi.edge_id "
            "JOIN (SELECT edge_id, COUNT(*) AS n FROM {p}hyper_incidences GROUP BY 1) sz "
            "ON sz.edge_id = hi.edge_id "
            "WHERE hi.entity_name = entity_name AND sz.n >= min_k "
            "ORDER BY sz.n DESC, he.edge_type, he.label"
        ),
        description="Every hyperedge touching an entity (size >= min_k): type, label, size.",
    ),
    Attribute(
        name="event_counterparties",
        kind=TABLE,
        params=("entity_name", "etype"),
        body=(
            "SELECT DISTINCT counterparty_entity FROM {p}events "
            "WHERE entity = entity_name AND event_type = etype "
            "AND counterparty_entity IS NOT NULL ORDER BY 1"
        ),
        description="Counterparties of one entity's events of one type.",
    ),
    Attribute(
        name="ultimate_parent_of",
        kind=SCALAR,
        params=("company_name",),
        body=(
            "SELECT ultimate_parent FROM {p}ultimate_parent "
            "WHERE company = company_name ORDER BY 1 LIMIT 1"
        ),
        description="Ultimate-parent name for a company (control chain).",
    ),
    Attribute(
        name="latest_market_cap_tag",
        kind=SCALAR,
        params=("entity_name",),
        body=(
            "SELECT value_num FROM {p}company_metrics "
            "WHERE entity = entity_name AND metric_label = 'market_capitalization' "
            "ORDER BY as_of_edition DESC NULLS LAST, created_at DESC, id DESC LIMIT 1"
        ),
        description="Latest captured market-capitalization value for an entity.",
    ),
    Attribute(
        name="stake_pct_normalized",
        kind=SCALAR,
        params=("value_num", "unit"),
        body=(
            "SELECT CASE WHEN unit = 'percent' THEN value_num "
            "WHEN unit = 'bps' THEN value_num / 100.0 ELSE value_num END"
        ),
        description="Normalize a stake/percentage figure to percent units.",
    ),
    Attribute(
        name="supply_chokepoint_score",
        kind=SCALAR,
        params=("supplier_name",),
        body=(
            "SELECT competitor_dyads FROM {p}supply_chokepoints "
            "WHERE supplier = supplier_name ORDER BY 1 LIMIT 1"
        ),
        description="Chokepoint score (competitor-dyad count) for a supplier.",
    ),
)

_BY_NAME = {attr.name: attr for attr in ATTRIBUTES}


def get(name: str) -> Attribute:
    """Look up one attribute; unknown names are a usage error."""
    try:
        return _BY_NAME[name]
    except KeyError:
        raise KeyError(f"unknown SQL attribute {name!r} (known: {sorted(_BY_NAME)})") from None


def install(con: duckdb.DuckDBPyConnection, *, prefix: str = "", temp: bool = True) -> list[str]:
    """Install every attribute on ``con``; returns the installed signatures.

    ``prefix`` is the store's table prefix: ``""`` for the live store,
    ``"sqlite__"`` for the Parquet snapshot's mounted views. ``temp=True``
    (the default) creates session macros — required on the probe's read-only
    snapshot connection, and sufficient everywhere else since callers install
    per connection. Re-running is safe (``CREATE OR REPLACE``).
    """
    installed: list[str] = []
    scope = "TEMP " if temp else ""
    for attr in ATTRIBUTES:
        if attr.kind == TABLE:
            definition = f"TABLE {attr.render(prefix)}"
        else:
            definition = f"({attr.render(prefix)})"
        sql = (
            f"CREATE OR REPLACE {scope}MACRO {attr.name}({', '.join(attr.params)}) AS {definition}"
        )
        con.execute(sql)  # noqa: S608  # name/params/body are module constants
        installed.append(attr.signature)
    return installed


def describe() -> str:
    """Markdown table for docs and `--explain`-style output."""
    lines = ["| attribute | kind | description |", "|---|---|---|"]
    for attr in ATTRIBUTES:
        lines.append(f"| `{attr.signature}` | {attr.kind} | {attr.description} |")
    return "\n".join(lines)


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _verbatim_end(body: str, i: int) -> int:
    """Index just past the quoted string/identifier or the comment at ``i``."""
    quote = body[i]
    if quote in "'\"":
        j = i + 1
        while j < len(body):
            if body[j] != quote:
                j += 1
            elif body[j + 1 : j + 2] == quote:
                j += 2  # doubled quote: literal content, not a terminator
            else:
                return j + 1
        return len(body)
    if quote == "-":  # -- line comment
        nl = body.find("\n", i + 2)
        return len(body) if nl == -1 else nl + 1
    end = body.find("*/", i + 2)  # /* block comment
    return len(body) if end == -1 else end + 2


def wire_statement(attr: Attribute, args: list[Any], prefix: str = "") -> tuple[str, list[Any]]:
    """A table attribute's body as a statement that names only store tables.

    This is the form :func:`query` returns on a quack-wire connection, where
    the macro call cannot run (two limits, both live-reproduced 2026-12-16 on
    the served research store):

    * an unqualified ``SELECT * FROM co_members(...)`` is shipped to the
      server as text, and the server has no client-side macro —
      ``Catalog Error: Table Function with name co_members does not exist``;
    * a ``temp.main.co_members(...)`` call does bind, but the plan then mixes
      a client-side macro with the store and DuckDB 2.0 allows one streaming
      scan there — every multi-table body dies with ``Multiple streaming
      scans or streaming scans + CTAS / insert in the same query are not
      currently supported``.

    A statement that names only store tables is sent to the server whole,
    where neither limit applies (the same joins run as plain SQL — a 59M-row
    self-join counted in 0.08 s). So the certified body is returned as-is,
    with each parameter *reference* replaced by a ``?`` placeholder. A
    reference is a bare identifier naming a parameter — DuckDB's own
    macro-substitution rule — so table-qualified columns (``i1.entity_name``)
    and string literals are left alone; ``bound`` follows the placeholders in
    order of appearance. Nothing is spliced: the wire layer renders bound
    parameters as literals through ``sql_lit`` on the way out, as it does for
    every statement (``WireConnection.execute``).
    """
    body = attr.render(prefix)
    wanted = {name.lower(): k for k, name in enumerate(attr.params)}
    out: list[str] = []
    bound: list[Any] = []
    i, n = 0, len(body)
    while i < n:
        if body.startswith(("'", '"', "--", "/*"), i):
            j = _verbatim_end(body, i)
            out.append(body[i:j])
            i = j
            continue
        m = _IDENT.match(body, i)
        if m is not None:
            word = m.group(0)
            k = wanted.get(word.lower())
            if (
                k is not None
                and (i == 0 or body[i - 1] != ".")
                and not body.startswith("(", m.end())
            ):
                out.append("?")
                bound.append(args[k])
            else:
                out.append(word)
            i = m.end()
            continue
        out.append(body[i])
        i += 1
    return "".join(out), bound


def query(
    attr: Attribute, args: list[Any], *, con: duckdb.DuckDBPyConnection | None = None
) -> tuple[str, list[Any]]:
    """Build the SELECT for one attribute call (params are bound, not spliced).

    ``con`` is the connection the call will run on. Pass it whenever the
    connection may be the quack wire: a table attribute comes back as its
    body there (:func:`wire_statement`). Without it — and for every scalar
    attribute and every file-mode connection — the call is the macro form
    ``sa.install`` created.
    """
    if len(args) != len(attr.params):
        raise ValueError(f"{attr.name} takes {len(attr.params)} argument(s), got {len(args)}")
    if con is not None and attr.kind == TABLE and _ds.on_wire(con):
        return wire_statement(attr, args)
    placeholders = ", ".join("?" for _ in attr.params)
    if attr.kind == TABLE:
        return f"SELECT * FROM {attr.name}({placeholders})", list(args)  # noqa: S608  # name is a module constant
    return f"SELECT {attr.name}({placeholders})", list(args)  # noqa: S608  # name is a module constant
