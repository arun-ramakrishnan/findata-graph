---
type: newsletter
title: Ownership DAG, supplier concentration and group reconciliation — cross-sectional cut 2026-12-11
tags:
- series/misc
generated:
  by: process:manual_analysis
  at: '2026-12-11T10:20:00Z'
stale_after: '2027-06-08'
---
# Ownership DAG, supplier concentration and group reconciliation — 2026-12-11

Cross-sectional read of the three analyses queued in
`doc/improvements/archive/graph/graph_reality_refresh_valid_from_durability.md`
(the dated-RPT durability arc). Dating depth is 3 half-years — everything
below is a snapshot, not a trend.

## 1. Ownership DAG (ultimate_parent, 32,035 rows)

Depth histogram (whole table): 0×23,572 / 1×4,891 / 2×2,330 / 3×859 /
4×264 / 5×89 / 6×20 / 7×8 / 8×1 / 9×1. root_kind: self-root 23,570,
chain-root 6,857, cycle-member 1,086, cycle-guard 522. Multi-parent
children: 0 (one apex per child by construction).

**The listed universe gets almost nothing from this table.** Of 10,562
entities carrying a ticker: self-root 10,326 (97.8 %), chain-root 199,
cycle-member 37; depth 0×10,328 / 1×193 / 2×31 / 3×9 / 4×1. Spot
checks say the gap is real, not a name-join artifact: SBIN, HDFC Bank
and ITC are all self-rooted (no Government of India, no bank-holding
chain), and where the table does resolve a listed chain it can be
wrong — Tata Motors resolves to "Fiat India Automobiles" at depth 2
(cycle-member; a Fiat–Tata JV misparse). The extract is a global-MNC
ownership web; Indian promoter structures live in the `promoted_by`
(3,628 edges) and group/family lanes instead.

Verdict: keep listed-side ownership analytics OFF `ultimate_parent`;
if listed apex coverage is wanted, it needs an India-focused extract.

## 2. Supplier concentration (supplier_to, 18,272 edges)

628 portfolios (distinct source_ref; per-filer extracts — top is
vigil:rpt:RELIANCE with 526 edges, then MOTHERSON 282, DLF 271,
ADANIPORTS 267). Skew: top-10 portfolios 15.2 %, top-50 44.2 %,
top-109 63.9 %, top-344 92.5 % of edges.

**Buyer-power HHI is not measurable on this data.** 9,782 buyers, of
which 9,094 (93.0 %) have exactly ONE disclosed supplier; median
per-buyer HHI = 1.000 (p25 = p75 = 1.000); only 1,303 buyers have ≥2
suppliers. The disclosure graph is sparsity, not procurement.

The measurable concentration axis is **supplier breadth** (distinct
buyers supplied): Reliance Industries 316, DLF 176, Samvardhana
Motherson 164, TCS 152, Indian Hotels 149, JSW Energy 145, Siemens
143, Tata Communications 142, Tata Steel 139, Tata Motors PV 138,
Adani Ports 136, Honeywell Automation 130. All weights are 1.0 —
every edge is a single mention, so breadth ranking is mention-count
ranking; the shared-supplier link prediction stays HOLD (prereg
waiting on realized outcomes, 5 of ≥20).

## 3. Group reconciliation (517 same_group components)

`helpers/maintenance/group_discovery_inventory.py` (read-only):
517 components — size median 5, p90 40, max 515 (Adani, density 0.013,
top_refs ADANIGREEN/ADANIPORTS/ADANIENSOL); 145 components ≤2, 184 ≥10.
Next: Tata 408 (family_hit 162), M&M/Railways 376, Hitachi Energy 310
(family_hit 0), JSW 288.

The three sources really are three different things:

- `group` hyperedges: 671, one per FILER (`vigil:rpt:<TICKER>`) —
  per-filer related-party rosters, not families (up from the 602
  filer sets counted 2026-12-05; ingest grew it).
- same_group components: merged families. They over-merge sometimes —
  the JSW component carries merge_flags `['Aditya Birla', 'JSW']`
  (two curated families inside one component), and chatter typos ride
  along ("KONKON RAIL CORPORATION" inside the M&M/Railways component).
- the curated family/MNC sets cover the Indian giants (Tata family
  hit 162/408 members) but miss pure-MNC rosters entirely (Hitachi
  Energy 310 members, family_hit 0).

Practical read: for family questions use the curated sets plus the
inventory's `family_hit_count`/`merge_flags` columns; for filer-scoped
questions use the hyperedge rosters; never treat a same_group
component as a family without checking merge_flags.
