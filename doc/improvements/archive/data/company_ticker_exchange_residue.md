---
title: "Company ticker/exchange residue — US venue edges, instrument-series suffixes, index stubs, note tickers"
status: executed
filed: "2026-12-05"
executed: "2026-12-05"
completed_md: "605"
area: "helpers/graph/derive_countries.py, helpers/core/countries.py, helpers/maintenance/exchange_sync.py, helpers/graph/derive_indices.py, findata/Companies/**"
slices:
  - id: R1
    title: "US venue edges for plain US tickers from the exchange master"
    status: executed
    executed: "2026-12-05"
  - id: R2
    title: "Instrument-series suffixes (.W/.U/.R) resolve to their base symbol's venue"
    status: executed
    executed: "2026-12-05"
  - id: R3
    title: "Seed stubs for the unmapped index constituents and refresh listed_on_index"
    status: executed
    executed: "2026-12-05"
  - id: R4
    title: "Reconcile note frontmatter tickers with their entity's ticker"
    status: executed
    executed: "2026-12-05"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Company ticker/exchange residue

**Date:** 2026-12-05 · **Status:** PROPOSED ·
**Area:** `helpers/graph/derive_countries.py`, `helpers/core/countries.py`,
`helpers/maintenance/exchange_sync.py`, `helpers/graph/derive_indices.py`,
`findata/Companies/**`

**Follows:** `company_ticker_exchange_normalisation` (archive/data/, #604).

## 1. Background

Proposal #604 normalised the ticker/exchange layer and was archived after a
2026-12-05 re-audit closed its last S5 fills. Four residue lines were recorded in its
archive record as "not touched"; this proposal gives each one a slice with a
measured, viable fix. Census re-measured 2026-12-05 on the live store
(`memory/research.duckdb`) with `memory/data/sources.duckdb` attached
read-only.

| # | Residue | Measured now | Slice |
|---|---|---|---|
| 1 | plain (dotless) US tickers with a `home_country` but no `listed_in` venue | 352 companies; `sources.duckdb` resolves 266 (NASDAQ 179, NYSE 78, NYSEAMER 9); 86 unresolved | R1 |
| 2 | unmapped dotted suffixes `.W/.U/.R` in `country_worklist.json` | 10 entities (`HYAC.W/U`, `NSTR.W`, `NTH.W`, `NMZ.R`, `PNAQ.R`, `QSPC.W`, `SKYD.W`, `PORT.W/U`); every base symbol resolves (NYSE / NYSE American) | R2 |
| 3 | unmapped index constituents | `findata/Misc/index_worklist.json`: 21 entries, all `no_entity` (NIFTY SME EMERGE); 17 ISINs are in `exchange_listings` | R3 |
| 4 | note frontmatter ticker ≠ entity ticker | 3 notes: `Gujarat_Energy.md` `GUJGASLTD.NS` vs entity `GUJENERGY.NS`; `Shiprocket.md` `544871.BO` vs `SHIPROCKET.NS`; `Sandhar_Technologies.md` `541163.BO` vs `SANDHAR.NS` | R4 |

Why they matter: the venue layer is what PPR reachability and "who is listed
where" questions read; an instrument series filed as a venue-less company
pollutes company counts; an index constituent with no entity is silently
missing from `listed_on_index`; and a note that disagrees with its entity
makes the ticker trail unauditable.

## 2. Slices

### R1 — US venue edges for plain US tickers (small)

`classify_venue` (`helpers/core/countries.py:172`) returns no venue for a
plain symbol by design ("the ticker alone does not say which venue"). The
exchange master DOES say. Add a read-only symbol → venue lookup (the
`sources.duckdb` `exchange_listings` table, the same source `exchange_sync`
folds) as a fallback in `derive_countries`, and add the resolved US venues to
`EXCHANGE_VOCABULARY` / `TICKER_SUFFIX_TO_EXCHANGE`'s target set: `Nasdaq`,
`New York Stock Exchange`, `NYSE American` (names follow the existing
"venue, never the operating company" rule). Unresolved symbols stay in the
worklist with a reason that says the master has no row (never guessed).

Acceptance: 266 new `listed_in` edges, 0 removed; the 86 unresolved are the
same before and after; eval gate ACCEPT with the new edges declared.

### R2 — Instrument-series suffixes (small)

`.W` (warrant), `.U` (unit), `.R` (rights) are instrument-type suffixes, not
exchange suffixes. Resolve the BASE symbol (`PORT.W` → `PORT`): first against
the base entity's ticker in the store, then against the exchange master. The
series entity inherits the base's venue (and country) and keeps its own
ticker. A base that resolves nowhere stays worklisted
(`instrument_suffix_no_base`) — never guessed.

Acceptance: all 10 resolve (9 NYSE, 1 NYSE American); re-run is a no-op; no
`.W/.U/.R` left in the worklist.

### R3 — Unmapped index constituents (small)

`index_sync` writes `findata/Misc/index_worklist.json`; 17 of the 21
`no_entity` constituents have a real ISIN in `exchange_listings`. Seed stubs
for them through `exchange_sync.seed_stubs` (the seeding contract: ticker +
ISIN, no note), then re-run `derive_indices` and report added/removed
`listed_on_index` pairs per index. The 4 without a master row stay
worklisted.

Acceptance: `listed_on_index` grows by the seeded pairs; no removed pair;
`index_worklist.json` shrinks to the 4 master-less constituents.

### R4 — Note tickers (small)

All three notes predate the entity's NSE-preferred ticker: Gujarat Gas was
renamed Gujarat Energy Limited (NSE `GUJENERGY`, ISIN INE844O01030);
Shiprocket and Sandhar carry BSE numeric codes while the entity holds the NSE
symbol. Rewrite each note's `ticker:` to the entity's value with the existing
`_rewrite_note_ticker` convention (NSE wins, `last_modified` bumped) and add a
static test pinning note ticker == entity ticker for every note-backed
company, so the drift cannot reopen silently.

Acceptance: 0 mismatches; the new pin is green; the notes' bodies still
resolve their sources.

## 3. Risks and non-goals

- R1/R2 change `listed_in` edges → ontology eval gate required (a
  query-visible semantics change); run it on a copy before the live apply.
- US venue names are a vocabulary decision: adding `Nasdaq` / `New York Stock
  Exchange` / `NYSE American` entities is idempotent, but renaming later
  would be a migration.
- Not in scope: the 86 master-less plain tickers (mostly ADRs and numeric
  foreign codes without a suffix) and the 4 master-less index constituents;
  they stay worklisted and visible.
- No write to `exchange_listings` itself; `sources.duckdb` is read-only here.

## 4. Resolution (executed 2026-12-05)

- **R1:** `helpers/core/countries.py` gained `MASTER_EXCHANGE_NAMES`
  (`NASDAQ` → Nasdaq, `NYSE` → New York Stock Exchange, `NYSEAMER` →
  NYSE American) and `MASTER_EXCHANGE_COUNTRIES`; `derive_countries` gained
  `master_symbol_venues()` (a read-only attach of `sources.duckdb`, empty on
  unit fixtures) and uses it for plain symbols. 266 venue edges; the 86
  master-less symbols stay in `country_worklist.json`.
- **R2:** `INSTRUMENT_SUFFIXES = {".W", ".U", ".R"}`; a series resolves its
  base symbol through the base entity's ticker first, then the master.
  All 10 resolved: 10 `home_country` + 10 `listed_in` edges.
- **R3:** `derive_indices._symbol_key` strips the NSE SME series marker
  (`AERON-SM.NS` → `AERON`, the stored Yahoo form the price sidecar keys
  on); `index_sync._valid_isin` (shape + Luhn) drops the `DUMMYINXGN`
  fixture rows, whose 11 `index_constituents` rows were deleted from the
  source store; the missing `G.M. Breweries` stub was seeded through
  `exchange_sync.seed_stubs`. `derive_indices --apply` worklist 21 → 0,
  17 `listed_on_index` edges inserted.
- **R4:** the three stale notes rewritten to the entity ticker
  (`Gujarat_Energy.md` → `GUJENERGY.NS`, `Shiprocket.md` → `SHIPROCKET.NS`,
  `Sandhar_Technologies.md` → `SANDHAR.NS`); a new error-level
  `check_note_ticker_sync` in `helpers/misc/database_integrity_check.py`
  pins note ticker == entity ticker (null on either side is unknown, not a
  conflict).
- **Gate:** `ontology_eval_gate --parent <copy> --candidate <applied copy>`
  → ACCEPT (239 questions, 0 reasons). Live apply: 3 exchange entities,
  14 `home_country` + 280 `listed_in` edges. Graph cache rebuilt; targeted
  tests green.
