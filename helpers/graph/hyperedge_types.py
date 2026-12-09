#!/usr/bin/env python3
"""The hyperedge-type vocabulary (merger_demerger_hyperedges S1).

``hyper_edges.edge_type`` carries NO DDL CHECK (schema/sqlite/research.sql:
the table is ``UNIQUE(edge_type, label)`` and nothing more) — a new family
is a CODE registry, not a migration, so the schema version does NOT move
when a family is added. The registry is gated twice:

* ``helpers/validators/static_checks.py::roster_registry_sources`` exposes
  ``hyperedge_types``; the ontology-doc gate then requires the
  ``<!-- roster: hyperedge_types -->`` block in ``doc/design/ontology.md``
  §2.5 to equal this registry in BOTH directions (doc ⇄ code).
* ``helpers/misc/database_integrity_check.py::check_hyperedge_types``
  fails the integrity gate when a live ``hyper_edges`` row carries a type
  outside the registry, and when a merger/demerger incidence carries a
  role outside its family vocabulary.

Ten families were live on 2026-10-21 (event 1133, edition 222, industry
119, sub_sector 110, sector 42, org_membership 34, country 21, theme 12,
group 9, jv 6). Two join here — both n-ary, both written only by
``helpers/graph/derive_merger_hyperedges.py``:

``index``
    Index membership (hgx_over_dyads S2, 2026-10-30): the 57 ``listed_on_index``
    targets regrouped star-style — members are the listed companies, label the
    index name (116× compression over the 6,615 dyads; 753 members in ≥2
    indexes). Written by ``derive_hyperedges``; the 8 largest indexes exceed
    the community-fit giant threshold and stay centrality/query-only.

``subsidiary``
    Parent-company subsidiary portfolios (hgx_over_dyads S4, 2026-10-31;
    k≥3 threshold actually applied 2026-11-08 by
    star_hyperedge_consumer_wiring S0 — before that the regroup was
    unfiltered and the store carried 738 threshold-less portfolios):
    the 386 parents with ≥3 subsidiaries regrouped star-style — members are
    the subsidiaries, label the parent (7,559 ``subsidiary_of`` dyads,
    largest portfolio 228). Written by ``derive_hyperedges``; re-derived by
    the ``rederive-hyper`` maint step (TIER1).

``supply``
    Buyer supply portfolios (hgx_over_dyads S4, 2026-10-31; k≥3 applied
    2026-11-08, same arc — before: 8,605 unfiltered, avg 2.0 members):
    the 683 buyers with ≥3 suppliers regrouped star-style — members are
    the suppliers, label the buyer (17,164 ``supplier_to`` dyads, largest
    portfolio 222). Written by ``derive_hyperedges``; re-derived by the
    ``rederive-hyper`` maint step (TIER1). Consumers: context packs via
    ``_HYPER_FAMILIES``; centrality lanes opt-in (S3).

``merger``
    A + B (+ …) → survivor C.  The survivor is a MEMBER, not a second
    dyad: the old shape ("A merged with B") forced the fact into a
    dyadic ``acquired`` edge, which cannot carry the entity that exists
    after the merger.  Roles: ``constituent`` (each merged party),
    ``resultant`` (the survivor).

``demerger``
    parent → child (the company that was spun out).  Roles: ``parent``
    (the company that split), ``resultant`` (the spun-off child).

Roles live on ``hyper_incidences.role`` — they are NOT part of the
``event_roles`` roster in the ontology doc (different lane, different
vocabulary, same discipline as ``org_membership``'s promoter/holder).
"""

from __future__ import annotations

#: Every hyperedge family the store may carry.  Gated against
#: doc/design/ontology.md §2.5 and against the live rows.
#: S1 (expanded_edge_followon): promoter_coalition — per-company 1-hop sets
#: over the typed control dyads + same_group (T2: 6,876 sets, 0.86% group
#: overlap); written only by derive_coalition_hyperedges.py.
#: S2 (expanded_edge_followon): event_deal — k>=3 participant sets grouped
#: by (edge_type, source_ref) (T3: 144 clean sets); written only by
#: derive_event_deal_hyperedges.py.
HYPEREDGE_TYPES: frozenset[str] = frozenset(
    {
        "country",
        "demerger",
        "edition",
        "event",
        "event_deal",
        "group",
        "index",
        "industry",
        "jv",
        "merger",
        "org_membership",
        "promoter_coalition",
        "sector",
        "sub_sector",
        "subsidiary",
        "supply",
        "theme",
    }
)

#: The n-ary families owned by ``derive_merger_hyperedges``.
MERGER_HYPEREDGE_TYPES: frozenset[str] = frozenset({"merger", "demerger"})

#: The n-ary family owned by ``derive_coalition_hyperedges`` (S1).
PROMOTER_COALITION_TYPE = "promoter_coalition"

#: Role precedence for the coalition family (new_areas_sweep S12,
#: 2026-12-11): a member can be gathered by several of the four control
#: dyads; the incidence role is the strongest control relation FIRST in
#: this order, and every relation that gathered the member stays in its
#: ``properties.relations`` list (raw values kept — the expanded_edge
#: S3 discipline). The closed vocabulary also gates the integrity check
#: (``check_hyperedge_types``), same as the merger roles.
COALITION_ROLE_PRECEDENCE: tuple[tuple[str, str], ...] = (
    ("promoted_by", "promoter"),
    ("controlled_by_kmp", "kmp_controller"),
    ("associate_of", "associate"),
    ("same_group", "group_peer"),
)

#: The closed coalition role vocabulary (precedence values only).
COALITION_ROLES: frozenset[str] = frozenset(role for _, role in COALITION_ROLE_PRECEDENCE)

#: The n-ary family owned by ``derive_event_deal_hyperedges`` (S2).
EVENT_DEAL_TYPE = "event_deal"

#: Role vocabulary per merger family.  ``constituent``/``resultant``/
#: ``parent`` are per-family roles; they are NOT event roles.
MERGER_ROLE_BY_TYPE: dict[str, tuple[str, ...]] = {
    "merger": ("constituent", "resultant"),
    "demerger": ("parent", "resultant"),
}


def roles_for(edge_type: str) -> tuple[str, ...]:
    """Roles the given merger family may write ('' when not a merger family)."""
    return MERGER_ROLE_BY_TYPE.get(edge_type, ())
