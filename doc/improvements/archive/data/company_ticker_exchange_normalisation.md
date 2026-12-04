---
title: "Normalise the company ticker and exchange layer — NSE-preferred note tickers, listed_in coverage, identifier hygiene, absent listings, index refresh"
status: executed
filed: "2026-12-04"
executed: "2026-12-04"
completed_md: "604"
area: "data"
slices:
  - id: S1
    title: "Note-backed .BO tickers -> NSE-preferred .NS where the company is NSE-listed, with the ISIN backfilled"
    status: executed
    executed: "2026-12-04"
  - id: S2
    title: "listed_in edges for the stub universe (5,160 Indian tickered companies carry none)"
    status: executed
    executed: "2026-12-04"
  - id: S3
    title: "Empty-string tickers ('') -> NULL, real tickers where the company is listed"
    status: executed
    executed: "2026-12-04"
  - id: S4
    title: "Duplicate ticker FORBESCO.BO across two Forbes and Company rows — resolve to one entity"
    status: executed
    executed: "2026-12-04"
  - id: S5
    title: "Seed stubs for NSE-listed companies absent from the universe"
    status: executed
    executed: "2026-12-04"
  - id: S6
    title: "Refresh listed_on_index edges from index_constituents (as_of 2026-09-18 -> 2026-11-14)"
    status: executed
    executed: "2026-12-04"
  - id: S7
    title: "Note-backed companies without a ticker — verify and fill the listed ones"
    status: executed
    executed: "2026-12-04"
  - id: S8
    title: "Re-segment BSE debt/G-sec backfill rows out of segment 'main'; keep the equity fold clean"
    status: executed
    executed: "2026-12-04"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->
# Normalise the company ticker and exchange layer

**Date:** 2026-12-04 · **Status:** PROPOSED ·
**Area:** `memory/research.duckdb` (`entities`, `entity_identifiers`,
`graph_edges`), `findata/Companies/**` frontmatter `ticker`,
`memory/data/sources.duckdb::exchange_listings`,
`memory/data/sources.duckdb::index_constituents`

## 1. Motivation

A company / ticker / exchange sweep on 2026-12-04 (operator request, after the
demerger arc) found the exchange layer sound at the source level but thin and
inconsistent where it meets the entity store: authored notes carry BSE
tickers for NSE-listed companies, most stubs have no exchange edge, and a
handful of rows violate the store's own tickers-are-NULL-when-absent contract.
`doc/procedures/markdown_parse.md` Stage 3 rules **"Prefer NSE (`.NS`) over
BSE (`.BO`) — NSE is the canonical Indian listing in this KB"**; the note
corpus does not follow it.

## 2. Evidence (measured 2026-12-04, this box)

Universe: `entities` 29,581 companies (10,466 with a ticker, 1,223 with an
authored note); last exchange refresh 2026-11-27.

| # | Finding | Result | Slice |
|---|---|---|---|
| 1 | note-backed companies with a `.BO` ticker | 136 of 1,223 | S1 |
| 1 | …of which NSE-listed (same symbol on the NSE equity master) | 124 | S1 |
| 1 | note-backed `.BO` with NO `isin` identifier | 125; 119 have an NSE ISIN available | S1 |
| 2 | Indian tickered companies (`.NS`/`.BO`) with a `listed_in` (country) edge | 850 of 6,010 (5,160 without); `derive_countries` is wired into neither `maint.py` nor `exchange_sync.py` | S2 |
| 3 | `ticker = ''` (empty string, not NULL) | 16 rows incl. Google, Mastercard, Anthropic, Mindtree, Larsen & Toubro Infotech | S3 |
| 4 | one ticker on two entity rows | `FORBESCO.BO` = "Forbes and Company" and "Forbes & Company" | S4 |
| 5 | NSE equity names with no entity by normalised name or ticker | 18 of 63 unlinked (the other 45 resolve by name) | S5 |
| 6 | `listed_on_index` edge stamp vs source fetch | edges `as_of 2026-09-18`; `index_constituents` fetched 2026-11-14, 58 indices, 8,161 index/ISIN pairs | S6 |
| 7 | note-backed companies with no ticker | 122; most genuinely unlisted, a handful of misses (Piramal Enterprises, NSE, Forbes Enviro Solutions, Greenleaf Envirotech, Jupiter Alloys & Steel India, Oswal Woollen Mills) | S7 |
| 8 | BSE/main rows absent from the equity master, flagged `gone` by the 2026-12-04 refresh | 7,862 — 7,858 of them 2026-09-15 D16-backfill GOI/G-sec + debt rows stamped `segment='main'` (e.g. `800145 '7.95% GOI 2032'`); zero ISIN overlap with the kept 5,132 equity scrips | S8 |
| — | NSE equity ISINs unlinked to any identifier | 542, but only 63 have neither an identifier nor a ticker match | S5 |

## 3. Design

Slices are independently landable; S1 → S2 → S3 share one script
(`helpers/maintenance/ticker_normalise.py`, dry-run by default, `--apply`
writes) because they touch the same rows and the same validators.

- **S1** — for each note-backed `.BO` entity whose symbol is on the NSE
  equity master: set `entities.ticker` to `<SYM>.NS` and the note frontmatter
  `ticker` to match, and add the NSE `isin` identifier (`namespace='NSE'`)
  where absent. BSE-only names keep `.BO`. Conflict guard: a different entity
  already holding `<SYM>.NS` blocks the move and is reported.
- **S2** (REWORKED 2026-12-04, operator ruling: "company -> country looks
  wrong; it shud be company->xchange") — the listing layer is split in two,
  both ticker-suffix derived (`helpers/core/countries.py`):
  `listed_in` = `company -> exchange` (`entity_type='exchange'`, full venue
  name — "National Stock Exchange", "Nasdaq" …; the short names NSE / BSE /
  Euronext already belong to listed operator companies) and the country
  layer moves to `home_country` (`company -> country`, the HOME market).
  The 930 stored `listed_in` country rows are retyped in place, never
  dropped. The 5,160 gap is every stub seeded since the last
  `make derive-countries`: the lane is in neither
  `helpers/maintenance/maint.py` nor `exchange_sync.py`, so each
  stub-seeding refresh widens it. The producer now rides `make maint`
  (before the graph cache rebuild, which projects its edges) and the
  refresh-chain tail; S6's `derive_indices` rides the same two places.
  `index_sync` (network) stays refresh-chain only. Venue hubs join
  `listed_on_index` in the chain / PPR exclusions so the new dense
  affiliation layer cannot carry reachability.
- **S3** — `UPDATE entities SET ticker = NULL WHERE ticker = ''`; then
  attempt a real ticker for the listed ones through the existing
  `fold_identifiers` / name match; the rest stay NULL.
- **S4** — inspect the two Forbes rows (note paths, identifiers, edges);
  keep the row whose `file_path` resolves, merge identifiers, and remove the
  duplicate only after the merge is verified. Operator-gated if both rows
  carry authored content.
- **S5** — seed stubs for the 18 absent NSE names through
  `exchange_sync.py`'s seeding contract (no note, ticker + ISIN), never an
  ad-hoc insert.
- **S6** — `helpers/maintenance/index_sync.py` refresh + re-run
  `helpers/graph/derive_indices.py` over `index_constituents`; report added
  / removed pairs per index. Same unwired-lane root cause as S2 (it is only
  in the manual `make derive-indices`).
- **S7** — per-name verification (exchange master first, web second);
  fills only where the listing is confirmed. Unlisted names are recorded as
  verified-unlisted in the proposal's execution log, not tickered.
- **S8** — one re-segmentation `UPDATE` on `exchange_listings`
  (`exchange='BSE' AND segment='main' AND fetched_at='2026-09-15' AND
  (symbol LIKE '800%' OR asset_type != 'equity')` — the GOI/G-sec and debt
  rows the D16 backfill stamped as `main`) to a `debt`/`gsec` segment, then
  teach `fetch_bse`'s fold comparison to ignore non-equity segments so the
  equity master stops re-flagging them `gone` on every refresh (7,862 spurious
  `gone` rows in the 2026-12-04 refresh worklist; zero ISIN overlap with the
  kept 5,132 equity scrips, so the equity side itself is sound).

## 4. Acceptance criteria & shakedown

1. S1: `SELECT COUNT(*) FROM entities WHERE file_path IS NOT NULL AND ticker LIKE '%.BO'` drops from 136 to ≤ 12 (the BSE-only set), and every moved entity carries an `isin` row.
2. S1/S3: `verify_notes.py` exit 0, `database_integrity_check.py` exit 0, `frontmatter_schema` 0 fatal — the note `ticker` and `entities.ticker` agree character-for-character.
3. S2 (as reworked): 0 tickered companies with a mapped suffix lack a `home_country` edge and lack a `listed_in` edge (unmapped suffixes and plain US tickers excepted — they go to `findata/Misc/country_worklist.json`); no stored `listed_in` row ends at a country; rerun is a no-op (0 new edges); a stub-seeding refresh that runs the follow-up chain leaves 0 tickered companies without a home edge.
4. S3: `SELECT COUNT(*) FROM entities WHERE ticker = ''` = 0.
5. S4: `SELECT ticker FROM entities WHERE ticker IS NOT NULL GROUP BY 1 HAVING COUNT(*) > 1` = 0 rows.
6. S5: the 18 names each resolve through `company_query resolve <name>`.
7. S6: `listed_on_index` edges carry `as_of 2026-11-14`; diff vs the 2026-09-18 set is printed and archived in the execution log.
8. S8: after re-segmentation + fold guard, a BSE refresh reports `gone` ≤ ~40 (real equity delistings since the previous master) instead of 7,862; the debt rows keep their identities (count unchanged, only `segment` moves).
9. Eval gate: `helpers/misc/ontology_eval_gate.py` between dry-run and apply — zero regressions (rosters / edges are query-visible).
10. `make static-checks` exit 0; `make snapshot-check` exit 0 after the final `make maint`.

## 5. Risks

- **Ticker move breaks a price series** — `price_sync` keys on the ticker;
  `.BO` → `.NS` changes the Yahoo key. Mitigation: report the moved set and
  run `price_join.py census` before and after.
- **Wrong NSE twin** (same symbol, different company) — mitigation: require
  a symbol match on the NSE equity master AND a name check; conflicts go to a
  review list, not the apply set.
- **Index re-derivation drops stale-but-wanted edges** — the diff is printed
  before apply; removals beyond the index's own churn are a stop condition.
- **Live refresh contention** — the 2026-12-04 `exchange_sync --force
  --apply` refresh runs first; S1–S7 writes wait for it to finish. (S8's
  `UPDATE` likewise waits for the refresh + the `--apply-only` seed pass to
  drain; it touches only `sources.duckdb::exchange_listings.segment`.)

## 6. Non-goals

- KRX full universe, TMX operator master, BhavCopy monthly, HKEX daily CSV
  (deferred by operator 2026-11-27 in `exchange_ticker_data_update`).
- Foreign-exchange ticker realignment beyond the `''` → NULL repair.
- Rename queue processing (`entity_rename_pass`).

## Appendix — raw measurement log

| Run | Command | Result | Notes |
|---|---|---|---|
| 2026-12-04 | live scans over `memory/research.duckdb` + `memory/data/sources.duckdb` (ATTACH read-only) | table in §2 | scripts under `$TMPDIR/opencode/scans/company_scan*.py` |
| 2026-12-04 | `master_query.py "ticker exchange entity identifier company store enhancement proposal"` | pointed at `doc/improvements/archive/pipeline/exchange_ticker_data_update.md` §8 for the prior arc's open items | |

## 7. Execution log — 2026-12-04 (S1–S7 applied; S8 dry-run only)

Store backups before the writes:
`/mnt/data/tmp/opencode/exchange_backup_20261204T1945/` (S1–S7) and
`…T1957/` (S2), each `research.duckdb` + `sources.duckdb`. The run was
rehearsed first on a byte-copy (`tn_rehearsal/`) through four passes.

**Prerequisite repair (found while planning S1).** `exchange_sync._fold_one`
was INSERT-ONLY, so 1,835 NSE + 1,128 BSE rows from the 2026-09-15 backfill
still carried pseudo-ISINs (`NSE:<SYMBOL>`) that `fold_identifiers` had
registered as real `isin` rows. Fixes: a refresh branch in `_fold_one`
(blank master values never clobber stored ones), an asset-type fold guard,
an `_is_isin` filter in `load_exchange_listings`, and a new S9 slice that
removed 1,359 pseudo-ISIN registry rows. Re-applying the staged lanes
refreshed 15,527 rows and the spurious BSE `gone` fell 7,862 → 226.
`seed_stubs` now skips instrument series (rights/RE-like suffixes).

| Slice | Applied | Outcome |
|---|---|---|
| S4 | 8 folds | stub twins folded into their note-backed rows (EaseMyTrip, Fredun, Thomas Scott, Forbes, Anthropic, MUFG, Sankyu…); 38 rows repointed; plan + ledger `findata/Misc/_name_merge_plan_ticker_norm*` |
| S1 | 92 moves + 6 converge | note-backed `.BO` 136 → 43; 6 numeric-form notes converged on the entity's alphabetic ticker (the price-sidecar form) |
| S2 | reworked | `listed_in` = company → exchange: 22 `exchange` entities, 10,139 edges; `home_country` 10,490 edges (930 legacy rows retyped in place); rerun is a no-op |
| S3 | 16 rows | 7 filled, 9 set NULL (verified unlisted / brand); `ticker=''` = 0 |
| S5 | 13 fill / 4 repoint / 2 seed | Kalpataru + Midwest seeded via the exchange-sync contract; `SML Mahindra Limited-RE` deleted |
| S6 | refreshed | `listed_on_index` 6,622 → 6,645 (23 added, 0 removed); 38 unmapped constituents in `index_worklist.json` |
| S7 | partial | 9 verified unlisted; 3 listed-but-blocked; India web verification owed |
| S8 | NOT applied | dry-run: 7,637 rows → cp 868 / debt 5,365 / mf 258 / gsec 1,127 / other 7 / pref 12 |

**Wiring.** `derive_countries` and `derive_indices` now run in `make maint`
(before the graph cache rebuild) and at the end of the refresh chain's
apply phase, so the coverage gap cannot reopen.

**Acceptance, honestly.** S3 ✔, S4 ✔ (dup tickers 0), S5 ✔, S6 ✔,
eval gate ✔ (239 questions; two declared improvements rebaselined,
v22), `make static-checks` ✔, `make snapshot-check` ✔ after `make maint`.
S1's "≤ 12" is NOT met: 42 of the 43 residual names (NSDL, JWIL, Tanfac,
Sequent…) are absent from today's NSE master because every NSE SME
endpoint returned 404 or an empty file — a master-coverage gap, not
evidence of "BSE only". Follow-up: restore the SME fetch. The 43rd is
HEG, held for an operator identity decision (`HEG.BO` vs `HEGRAPHITE.NS`
after the 2026-09 demerger).

**Known residue (not touched).** 119 untickered note-backed entities
unverified; 86 old `.BO` tickers hold 14,237 weekly price rows and the new
`.NS` tickers none; 21 pre-existing note≠entity ticker mismatches on
`.NS`/foreign names; 351 plain US tickers get a country but no venue edge;
10 unmapped dotted suffixes (`.W/.U/.R`) in `country_worklist.json`;
Larsen & Toubro Infotech is a former name of LTIMindtree (rename-fold
owed); test-fixture rows leaked into the live exchange store
(`DUMMYHEG`, `DUMMYINGL1/2`, `DUMMYINXGN`, `DUMMYTRVN` + entity
`Dummy HEG`).

### Addendum — 2026-12-04 (S8 applied; HEG resolved; price sidecar relabeled)

**HEG (operator approval).** `HEG` → `HEGRAPHITE.NS` (BSE 544896,
INE0Y9J01020) via S5's repoint; the empty `HEG Graphite` stub was folded
into it (8th S4 fold). Note backmatter now carries `ticker: HEGRAPHITE.NS`
and the NSE isin row is registered. The bare NSE `HEG` row (stale
2026-09-15, now HEGAM) was never used.

**S8 applied.** 7,636 BSE rows re-segmented (`segment` = asset class:
debt 5,365 / gsec 1,127 / cp 868 / mf 258 / other 6 / pref 12). A fresh
BSE fetch + fold-guard re-apply reports `gone` 7,862 → **226**, all of
them real main-equity rows absent from today's master (222 stale
2026-09-15 backfill names, 4 since 2026-11-27; zero debt/gsec rows
flagged). Direct-run parity: `ticker_normalise.py --slices S8 --apply`
+ `exchange_sync.py --apply-only --apply` (bse lane) — rc 0, no new
stubs, no duplicate keys.

**Price sidecar relabeled.** `memory/data/price_history_weekly.parquet`
rows for the 97 old tickers were moved to their new symbols (mostly
`.BO` → `.NS`; the 4 S5 repoints; HEG). ~14k rows moved; three symbols
collided with pre-existing `.NS` series (EASEMYTRIP, THOMASCOTT,
FREDUN) — 533 duplicate (symbol, date) rows were collapsed keeping the
original series, and 0 duplicates remain. `price_sync.py coverage`:
2,104,406 rows, 9,335 symbols, median 261 weeks/symbol.

**Post-apply validation (all green).** eval gate ACCEPT (239 q, 0
reasons, pre-HEG copy as parent); `make maint` 10/10 in a quack-stop
window (graph-rebuild + stamp-centrality ran offline); `make snapshot-check`
0 mismatches; `database_integrity_check` rc 0 (100% validation, 0
normalization/row-count errors); `verify_notes` rc 0; frontmatter_schema
0 fatal/0 advisory; `make static-checks` rc 0; md-lint clean; search
indexes fresh; targeted suites 128 passed.

**NSE SME master wired (2026-12-04).** `exchange_sync.fetch_nse()` now
also fetches `/emerge/corporates/content/SME_EQUITY_L.csv` (the legacy
`content/equities/SME_EQUITY_L.csv` path serves only a header stub) and
folds series SM/ST as `segment='sme'`; the lane refuses to fold without an
SME response (otherwise every stored sme row would be flagged `gone`).
Live NSE re-apply: applied 3,223 (main 2,641 + sme 583), new 60, gone 35
(33 stale main + 2 sme), stubs seeded 58; `fold_identifiers --apply`
registered 3,176 direct ISINs. Verification of the 44 `bse_only` residuals
against BOTH masters: 0 have any NSE row (main or sme) — 32 confirmed
BSE-active today (main equity rows fetched 2026-12-04), 5 are
InvIT/REITs (EMBASSY, MINDSPACE, INDIGRID, BIRET, PGINVIT) tradable on
NSE only under series-suffix symbols (`-RR`/`-IV`) and kept `.BO` by
design, and the rest are delisted/merged (AKZOINDIA, Gati, Sequent) or
naming-artifact misses (NSDL confirmed at 544467; Tanfac * SBVCL need
plural-tolerant matching). Residual `.BO` is therefore genuine, not a
coverage artifact.

**TSF Group / Kelvin resolved (2026-12-04, open-items close).** Web
verification identified TSF Investments Limited (NSE TSFINV, ISIN
INE202Z01029; formerly Sundaram Finance Holdings Ltd, renamed
2026-10-16) as the group's listed core-investment company, and Kelvin as
a private never-listed target (istlein U74999MH2007PTC174783, 51.33% owned
by Fabtech Technologies Cleanrooms Ltd). Applied as the 15th/16th folds:
`TSF Group -> TSF Investments` (15 rows repointed; note moved to
`TSF_Investments.md`; dangling `events.counterparty` + embeddings cleaned;
final `make maint` 10/10 re-stamped the cache — integrity rc 0, snapshot
rc 0). Kelvin marked verified-unlisted (no ticker; evidence recorded in
note + `VERIFIED_TICKERS`).

### Addendum — 2026-12-05 (re-audit after the archive; S5 tail filled)

The proposal was archived on 2026-12-04 with S7 marked executed but logged
"partial". A 2026-12-05 re-audit (dry run of `ticker_normalise.py`) found the
frontmatter honest for everything else and exactly two open items:

- **S9 was already applied** (it exists only in the execution-log prose, not
  in the slice list): `entity_identifiers` holds 0 `NSE:`/`BSE:` pseudo-ISIN
  rows.
- **S7's owed India web verification was done** by the 2026-12-04 close-out
  subagent batches: 118 note-backed names are recorded verified-unlisted,
  0 unverified, 0 duplicates.
- **S5 still had 2 fills** (`PAPADMALJI` Papadmalji Agro Foods Ltd
  INE1V7901010, `QLINE` Q-Line Biotech Ltd INE1G2W01011, both NSE SME).
  Applied: `PAPADMALJI.NS`, `QLINE.NS`; both ISINs registered. Papadmalji has
  no note; `Q_Line_Biotech.md` had its `listed: false` dropped and its ticker
  written.
- **QLINE contradiction resolved:** the 2026-12-04 web pass had called
  Q-Line Biotech private/unlisted, but the NSE SME master lists it and the
  note itself said "Listed on NSE SME (ticker not yet captured)". The master
  won; the `VERIFIED_TICKERS` entry moved from unlisted to a `.NS` fill, with
  a regression pin in `tests/test_ticker_normalise.py`. `make
  derive-countries` then inserted the 2 `home_country` + 2 `listed_in`
  edges.

Re-run after the fix: S1 move 0 (42 genuine BSE-only/InvIT/delisted
residuals), S3/S4/S5/S9 all no-ops, S7 fill 0 / unlisted 118 / unverified 0.
Nothing is pending; the archive stands.
