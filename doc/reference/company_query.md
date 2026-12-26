# Reference: company_query — the company composite CLI

**Date:** 2026-11-28 (proposal `doc/improvements/proposals/company_composite_query.md`)
**Scope:** `helpers/research/company_query.py` — read-only typed-key query
over the company data in the served stores/snapshots (research + sources +
graph domains). This page owns the CLI contract; the proposal owns the
design rationale and the §2 measurements behind every rule.

The composite is NOT a search leg: it is typed-key exact lookup (ticker,
ISIN, FIGI, CIN, taxonomy label, family label, relation grammar, exact or
normalized name) over one query string, per the admission test in
`doc/local/engineering/emeans_algorithm.md` §8 — legs return ranked Hit
lists over the same query; this returns resolved entities. The one piece
that IS a search leg is the opt-in `master_query --legs company` digest
(S5), which is a thin pointer client of the `digest` verb.

## Verbs

```bash
Q=".venv/bin/python3 helpers/research"   # run from repo root
$Q/company_query.py snapshot SBIN.NS                    # 17-section report
$Q/company_query.py snapshot SBIN.NS --format json      # machine shape
$Q/company_query.py snapshot SBIN.NS --fields entity,listings,rpt_summary
$Q/company_query.py group RELIANCE.NS --depth 2         # 3 rosters + relations
$Q/company_query.py group "Tata" --include subsidiaries,acquisitions
$Q/company_query.py bulk Banking --format csv           # one row per member
$Q/company_query.py bulk --index "NIFTY 50" --format jsonl
$Q/company_query.py bulk --tickers-file t.txt           # mixed keys per line
$Q/company_query.py bulk Banking --summary              # one aggregate row per numeric field
$Q/company_query.py digest SBIN.NS --limit 5            # master_query leg backend
$Q/company_query.py resolve "parent of Jio Platforms"   # show the outcome only
$Q/company_query.py "parent of Jio Platforms"           # bare query autoroutes
```

- **snapshot** — the 17 sections (`entity`, `identifiers`, `centrality`,
  `graph_analytics`, `edge_counts`, `supply_chain`, `company_metrics`,
  `listings`, `bhavcopy_recent`, `rpt_summary`, `shareholding_recent`,
  `credit_ratings`, `index_membership`, `mca_cin`, `figi`,
  `core_periphery`, `shared_hyperedges`) in stable order; `--fields`
  selects, absent sections are omitted (never null). `core_periphery` is
  the hyper-layer coreness with its rank among entities carrying the
  metric and the fit's `seed`/`n_iter`; `shared_hyperedges` lists the top
  co-member companies over k≥3 hyperedges, per family; `shareholding_recent`
  reports the latest filings plus a `drift` object (Δ `promoter_pct` /
  `public_pct` over the latest two distinct periods as `*_delta_pp`, or a
  `coverage` note when not computable — never a fabricated 0) and
  `holder_category_hhi` / `holder_category_count` over named holders of the
  latest filing (filings resolve by ticker stem + the entity's ISIN listing
  symbols, since `shp_filings.symbol` mixes tickers and BSE scrip codes);
  `rpt_summary` lists periods newest-first by parsed date with legacy
  `amount_sum`/`counterparties` plus `amount_total`, `n_counterparties`,
  amount-weighted `hhi_amount` / `top1_share` /
  `effective_counterparties`, `relationship_mix` (top 3 by amount) and
  `group_related_share` (relationship contains subsidiary / wholly-owned /
  promoter-group tokens); symbol-level `amount_momentum_qoq` is the
  fractional latest-vs-previous change (or `momentum_coverage`), and
  `amount_to_revenue` divides latest `amount_total` by an exact-period
  `company_metrics_ruled.total_revenue` converted from declared INR units
  (else `amount_to_revenue_coverage`; period/unit null is never guessed).
  `top_counterparties` rank by summed amount with `txns` alongside;
  `credit_ratings` is deduped on `(isin, equity_isin, agency,
  instrument_type, date_of_rating)` and returns `rows_total` /
  `rows_deduped`, one latest `agencies` row per agency (`rating` raw,
  `canonical` scale token, `scale`, `notch`, `date`, `outlook`, `action`),
  `consensus` per `long_term`/`short_term` (`n_agencies`, notch range,
  dispersion = population std-dev, `rating_low`/`rating_high`,
  `unanimous`) plus latest `action_mix`, `transitions` (`12m`/`24m`
  Upgrade/Downgrade counts relative to newest dated rating), `red_flags`
  and `verify_status` counts, and `unparsed_count` / `unparsed_reasons`
  (strings are parsed by `helpers/research/rating_scale.py`: agency
  prefixes stripped, 22-notch long-term AAA..D and separate 9-notch
  short-term A1+..D scales; withdrawn/ESG/missing/no-token strings stay
  unparsed — never coerced to a notch);
  `company_metrics` reads only `company_metrics_ruled` and returns per-label
  rows with parsed typed `value` + `value_kind`/`value_raw`/`unit`/`period`/
  `consolidated` (`helpers/research/metric_value.py`: plain numbers,
  INR/USD currency to base units, percent, bps, `x` multiples, GW/MW power,
  ranges with `value_low`/`value_mid`/`value_high`, `is_range=true`,
  `value=mid`; null/unparsed rows stay with `parse_error` and are counted
  under `_parse_failures`/`_parse_failure_reasons`, `_unlabelled` keeps the
  NULL-label residue count). Peer stats group by
  `(sector, metric_label, consolidated, period, unit)` and each row carries
  `sector_z`, `sector_group_median`, `sector_group_size`, `sector_z_status`
  (`z = (value - median) / (1.4826 * MAD)`; groups below 4 peers or zero
  MAD report `n/a` with the group size); `_sector_relative` declares the
  peer universe/threshold and `_top_deviations` lists the top |z| rows
  (descriptive only, never an alpha score); `bulk --summary` now folds the
  parsed numeric `value`s;
  `supply_chain`
  reads the `supplier_to` edges both ways — as-buyer breadth +
  weight-vector HHI over distinct suppliers, as-supplier reach, top-8
  lists each way, dating coverage and `source_tier`s — with a standing
  caveat: these are chatter-derived mentions, not transaction-verified
  (an entity no such edge touches gets a coverage note). Raw
  `as_buyer_hhi` keeps stored weights (live: all 1.0, so it collapses to
  `1/breadth`); the `weighting: "tier_idf_v1"` companions
  `as_buyer_hhi_weighted`, `as_buyer_effective_breadth` and
  `as_buyer_top1_share` (6-decimal) weight each edge by
  `tier_w(source_tier) * ln(1 + N_buyers / deg_supplier)` with
  `external=1.0`, `manual=1.0`, `derive=0.5` (unknown/NULL = 0.5),
  summed per supplier before HHI. It is a specificity proxy, not audited
  spend; where every supplier has the same tier and degree (e.g. SBIN's
  three deg-1 external suppliers) weighted HHI is uniform `1/breadth` by
  construction.
- **group** — three labeled rosters (`family`, `ownership`, `disclosed`)
  plus BFS-bounded relations (`subsidiaries`, `peers`, `parents`,
  `acquisitions`, `invested`, `jv`; default first two) with cycle flags;
  `--depth` default 2. The ownership roster walks `ultimate_parent` and
  reports apexes, root kinds (`self-root`/`chain-root`/`cycle-guard`) and
  cycle-guard members — never silently truncated.
- **bulk** — one row per member of any resolved set (sector, sub-sector,
  super-sector, family, relation set, index universe). `--index` and
  `--tickers-file` are explicit universes that skip target resolution;
  unresolved members go to stderr with candidates (or the JSON payload's
  `unresolved` key), never dropped silently. `--fields` picks section
  groups; output jsonl (default) / csv / json. `--summary` replaces the
  member rows with one aggregate row per numeric field — `field, count,
  sum, median` — over top-level numeric columns, list-section lengths
  and numeric `company_metrics` values (raw strings like `"1,000 Cr"`
  are skipped, not guessed; a list length of 0 counts — absence is
  data); the JSON envelope adds `members`.
- **digest** — typed-key JSON for the `master_query` company leg; entity
  hit carries a ≤140-char snippet ending in the composite command to run;
  ambiguity emits one hit per candidate prefixed `ambiguous (N)`; no
  match is an honest `0 hits` (exit 0). The envelope names its source
  per domain in `sources` (e.g. `research=live sources=live graph=wire`)
  and carries `warnings` from any degradation.
- **resolve** — print the resolution outcome (kind/key/entities/
  candidates/note) and exit; useful to debug key routing.

A bare first argument that is not a verb autoroutes: relation grammar →
`group`, otherwise `snapshot`.

## Resolution order (first decisive wins)

1. **Identifier shape** — ticker (`X.NS`-style dotted or ALL-CAPS),
   FIGI (`BBG…`, tried before ISIN: BBG strings also satisfy the ISIN
   shape), ISIN (ISO 6166 12-char), CIN (20-char L/U form). A well-formed
   identifier that is not in the store is DECISIVE: error
   `not in store: <type> <value>`, exit 1 — never a silent fall-through
   to fuzzy name matching.
2. **Bare symbol in caps** — ticker stem (`split_part('.', 1)`).
3. **Taxonomy label** — sector / sub_sector / super_sector
   (case- and underscore-insensitive; two-level labels like
   `Energy_Super` resolve to the sector unless `--as super-sector`).
4. **Family label** — `family:<Name>` (case-insensitive; canonical
   casing from the stored label).
5. **Relation grammar** — `X of Y` lead form or `Y <verb>` tail form
   over the verb list above.
6. **Name tiers** — exact → normalized → suffix-stripped → known
   abbreviations are exact-only and live in `EXACT_ABBREVIATIONS`
  (`helpers/research/company_query.py`) — not the shared
  `fuzzy_match.ABBREVIATIONS`, whose substring heuristics would turn a
  short key like `SBI` into a misresolution of `SBI Life`; `L&T`,
  `PNB`), then alias identifier → ranked candidates (listed-first,
   cap 10, exit 1). Fuzzy `word_overlap_match` is never auto-picked:
   it was right for only 18/49 typed names in the §2 measurement.

## Exit codes

`0` resolved (including an honest `0 hits` from digest); `1`
unresolved, ambiguous (candidates rendered) or an unstored index
(`--index`); `2` usage error — an unknown `--fields` name, an unknown
`--include` relation, or an unreadable `--tickers-file`. No typo is a
silent no-op: each lists the valid names on stderr.

## Flags

Every verb takes the same target-selection group — `--ticker`, `--name`,
`--cin`, `--isin`, `--figi`, `--sector`, `--sub-sector`,
`--super-sector` — resolved through the order above; two-level labels
(`Energy_Super`) land on the sector unless `--as super-sector` (or
`sub_sector`) redirects the tier. A bare positional argument autoroutes
through the same resolution instead. Per verb:

- `snapshot` — `--format human|json`; `--fields` comma list of section
  names, validated against the 17 (absent sections omitted, never null;
  applies to both formats, output keeps `SECTION_ORDER`).
- `group` — `--depth` (BFS bound, default 2, cap 2000); `--include`
  comma list of relations (default `subsidiaries,peers`; all six:
  subsidiaries, peers, parents, acquisitions, invested, jv; unknown
  names exit 2); `--format human|json`.
- `bulk` — `--index NAME` / `--tickers-file FILE` (explicit universes:
  skip target resolution entirely; an unstored index exits 1 as
  `not in store`, an unreadable file exits 2; unresolved members
  reported, never dropped); `--fields` section groups (validated,
  unknown exits 2); `--format jsonl|csv|json`; `--summary` (aggregate
  rows replace member rows).
- `digest` — `--limit` (default 4 candidates per ambiguous group).
- `resolve` — no extra flags; prints the outcome JSON and exits.

## Stores and modes

Read-only through `helpers.core.duckdb_lock` entry points only
(`io_lock` shared for readers, `connect_with_lock_retry` ladder on the
live attach; no raw `sqlite3.connect`, no write path). Snapshot
parquet views (`<side>__<table>`) are always mounted; live-first on
top: a store served on the quack wire routes through `connect_shared`
(a wire client — e.g. `memory/graph.duckdb` on its resident server),
an unserved one attaches read-only through the lock ladder, and the
snapshot is the fallback of last resort. Every section reports its
`source_mode` per domain (live / wire / snapshot). Cross-store joins
always ride the domain system (`fetch(domain, table, …)` renders
`{t}`/`{t2}`/`{v}` per mode) — never hard-coded side prefixes.

## Tests

`tests/test_company_query.py` builds the full three-side parquet
snapshot from an in-module fixture spec (no live store contact) and
covers every resolver key and tier, the four outcomes, snapshot
sections, group rosters + cycle, bulk universes + `--summary`
aggregates, digest shapes (incl. the `sources` map), the sources layer
(missing-live fallback, wire routing, wire-failure degradation,
`{t2}` joins), and CLI exit codes. master_query-side leg wiring:
`TestCompanyLeg` in `tests/test_master_query.py`.
