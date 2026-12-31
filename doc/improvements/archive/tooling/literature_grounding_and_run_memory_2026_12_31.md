---
title: "Literature grounding and run memory — a paper corpus leg and a local experiment ledger over the convo corpus"
status: executed
filed: "2026-12-31"
executed: "2026-12-31"
completed_md: "632"
area: "helpers/misc/master_query.py, helpers/misc/paper_query.py (new), helpers/misc/run_query.py (new), helpers/maintenance/harvest_papers.py (new), helpers/maintenance/rebuild_paper_search.py (new), helpers/maintenance/rebuild_run_memory.py (new), helpers/maintenance/rebuild_convo_search.py, memory/papers.duckdb, memory/run_memory.duckdb"
---

<!-- schema: doc/okf/frontmatter.proposal.v1.json — the bold-line header
     below STAYS for human readers; the block above is the
     machine-checkable status (static_checks: Proposal lifecycle). -->

# Literature grounding and run memory — a paper corpus leg and a local experiment ledger over the convo corpus

**Date:** 2026-12-31 · **Status:** EXECUTED 2026-12-31 ·
**Area:** `helpers/misc/master_query.py`, `helpers/misc/paper_query.py` (new),
`helpers/misc/run_query.py` (new), `helpers/maintenance/harvest_papers.py` (new),
`helpers/maintenance/rebuild_paper_search.py` (new),
`helpers/maintenance/rebuild_run_memory.py` (new),
`helpers/maintenance/rebuild_convo_search.py`, `memory/papers.duckdb`,
`memory/run_memory.duckdb`

## 1. Motivation

On 2026-12-31 the operator asked for an evaluation of
[alphaXiv/OpenResearch](https://github.com/alphaXiv/OpenResearch) and for
the parts worth integrating into findata-graph. Two parts are interesting
and directly relevant to how this repo works:

1. **Literature grounding** — the agent can search and read papers, and cite
   them, as a first-class source instead of treating literature as free-form
   prose inside a conversation.
2. **Run memory** — every experiment leaves a durable, queryable record
   (command, outcome, evidence, artifacts) so a later session can ask "did we
   already try this, and what happened?" instead of re-deriving it.

The operator explicitly ruled out the remote-compute half: experiments here
already run locally as trial runs, and this repo must not grow SSH / Slurm /
Kubernetes / Modal execution drivers. The proposal therefore covers only
grounding and memory.

Today findata-graph has neither capability as a first-class surface:

- `helpers/misc/master_query.py` has
  `DEFAULT_LEGS = ("docs", "notes", "scripts", "memory", "convo", "git", "gates")`
  (`master_query.py:89`) and optional `company`, `maint`, `code`, `literal`
  legs (`master_query.py:90-102`) — no paper leg.
- The conversation corpus is a strong raw source (`memory/data/harness/*/conversations/*.parquet`
  → `memory/convo_search.duckdb`), and gate runs have their own store
  (`outputs/gate_runs.duckdb`), but there is no derived record of
  experiments or paper references. A paper citation in an answer is
  invisible to search, and a failed experiment's command/outcome can only be
  found by re-reading conversations.
- `helpers/misc/schema_dump.py` discovers every `memory/*.db` / `memory/*.duckdb`
  sidecar and dumps its DDL under `schema/<engine>/`, so new local sidecars
  fit the existing maintenance contract rather than needing a new store.

## 2. Evidence (measured 2026-12-31, this box)

| Surface | Measured fact | Implication |
|---|---|---|
| `helpers/misc/master_query.py` | `DEFAULT_LEGS = ("docs", "notes", "scripts", "memory", "convo", "git", "gates")` at line 89; `ALL_LEGS` adds `company`, `maint`, `code`, `literal` at lines 90-102 | Paper and run legs are additive; can start opt-in, then promote by evaluation |
| `helpers/maintenance/rebuild_convo_search.py` | reads harness conversation parquet files (`HARNESSES = ["opencode", "prime-rlm", "zcode", "dsh", "proxy"]`); `EMBED_DIMS = 384` at line 53; hybrid BM25 + cosine RRF with `TOOL_PRIOR = 0.45` | Convo messages are already local; paper refs and run extractions can be rebuilt from them without touching live harness stores |
| `helpers/maintenance/rebuild_doc_search.py` | doc leg is hybrid FTS + embedding, using `helpers/core/gemma_embedder.py` and model-stamped cache guards | A paper-chunk index should reuse the same embedding cache/stamp pattern, not mix dimensions |
| OpenResearch `crates/account/src/papers.rs` | OpenAlex `https://api.openalex.org`, bioRxiv `https://api.biorxiv.org`, PubMed `https://eutils.ncbi.nlm.nih.gov/entrez/eutils` | Keyless paper discovery/metadata is available; arXiv API is also keyless |
| OpenResearch `crates/account/src/alphaxiv.rs` | alphaXiv MCP base `/mcp/v1` (anonymous `/mcp/v1/anonymous`), keyword/embedding search tools | alphaXiv is optional; it is not required for the first slices |
| OpenResearch `shipped-prompts/skills/orx-lit-review/references/sources.md` | documents keyword/embedding/OpenAlex/bioRxiv/PubMed source matrix (bioRxiv discovery via OpenAlex source filter; PubMed overlaps OpenAlex) | Use arXiv + OpenAlex as the S1 core; add others only when measured useful |
| Live arXiv probe | `https://export.arxiv.org/api/query?...` returns Atom XML with entries | arXiv harvest is feasible keyless |
| Live PubMed probe | `esearch.fcgi?db=pubmed&term=retrieval+augmented+generation&retmode=json` returned `count: "2054"` | PubMed adapter is feasible keyless |
| Live OpenAlex probe | `https://api.openalex.org/works?search=retrieval%20augmented%20generation&per-page=1` returned `count: 290056`, first result `Active Retrieval Augmented Generation` (2023) | OpenAlex harvest is feasible keyless (polite pool key optional) |
| Live bioRxiv probe | `/details/biorxiv/10.1101/2020.01.01.123456/na/json` returned `{"messages":[{"status":"no posts found"}], "collection":[]}` | Endpoint is reachable; matching by DOI is straightforward when a DOI exists |
| `helpers/misc/schema_dump.py` | scans all `memory/*.db` and `memory/*.duckdb` sidecars into `schema/<engine>/` | New sidecars need DDL dumps and must stay in `memory/` (gitignored) |
| `helpers/misc/quarkdown_export.py` | existing presets (`company`, `sector`, `pack`, `docs`) produce Markdown/PDF artifacts | Optional grounding briefs can reuse this exporter instead of inventing a report path |

**What the numbers mean:** the external sources are reachable without keys,
and the repo already has the local corpus, embedding cache, lock helper,
schema-dump contract, and Markdown export path needed to build both surfaces.
The missing pieces are the paper archive/search sidecar and the derived
conversation/run ledger.

## 3. Design

Both new stores are **local sidecars under `memory/`**, rebuilt from raw
inputs, never the vault or `memory/research.db`. Query paths are read-only.
Network access happens only in an explicit harvest command; rebuild and query
must work offline from the raw archive.

### Data model

**Literature archive and sidecar**

- Raw archive: one JSON file per work under
  `memory/data/literature/<source>/<source_id>.json` (e.g. `arxiv/2506.06962v3.json`,
  `openalex/W4389519118.json`), plus optional PDF/extracted text under
  `memory/data/literature/files/<sha256>.{pdf,txt}` when a full-text flag is
  used. The archive is the durable source of truth; the sidecar is disposable.
- Sidecar: `memory/papers.duckdb` with:
  - `works(work_id PK, title, abstract, authors_json, venue, year, doi,
    arxiv_id, pmid, openalex_id, url, source, fetched_at, raw_path,
    content_hash)`
  - `paper_ids(work_id, source, source_id, PRIMARY KEY(source, source_id))`
    for alias resolution (DOI / arXiv / PMID / OpenAlex).
  - `paper_sections(work_id, section_no, heading, text, token_count)` and
    `paper_embeddings(work_id, section_no, model, dims, vector)` (or reuse
    the repo's standard embedding table shape).
  - FTS index on title + abstract + section text.
- `work_id` is deterministic from the best available identifier
  (`doi:<doi>` → `arxiv:<id>` → `pmid:<id>` → `openalex:<id>`); alias rows
  let any identifier resolve to the same work.

**Conversation ↔ paper links**

- Raw input: existing harness conversation parquet files already used by
  `rebuild_convo_search.py` (plus the pointer mapping in
  `memory/convo_search.duckdb`).
- Derived table in `memory/run_memory.duckdb`:
  `convo_paper_refs(ref_kind, ref_id, work_id, harness, session_id,
  message_ref, role, snippet, status, extracted_at)`, where `ref_kind` is
  `arxiv` / `doi` / `pmid` / `openalex`, `status` is `resolved` /
  `unresolved`.
- Extraction is deterministic and offline: regexes over user/assistant
  message text (and optionally tool citations with `role='tool'`), with the
  matched snippet and message ref preserved. `rebuild_run_memory.py` never
  performs network fetches; unknown refs stay `unresolved` until an explicit
  `harvest_papers.py --resolve` run.
- New query: `convo_query.py --paper <id>` filters the convo pointer index
  through `convo_paper_refs` and prints the usual pointer + snippet shape;
  `master_query.py` can annotate convo/git hits with linked paper ids.

**Local run / experiment ledger**

- Derived table(s) in `memory/run_memory.duckdb`:
  - `runs(run_id PK, kind, command, cwd, started_at, ended_at, exit_code,
    status, harness, session_id, message_ref, commit_sha, outcome_summary,
    artifact_paths_json, metrics_json, content_hash)`
  - `run_metrics(run_id, name, value, unit)`
  - `run_events(run_id, event_no, kind, text)` for ordered evidence/output
    excerpts.
- Sources, in priority order:
  1. `outputs/gate_runs.duckdb` `test_facts` (already the canonical gate/perf
     test record) — imported as kind `gate_test` / `perf_test` with run id,
     status, duration, and report path.
  2. Tool calls in conversation parquet: command + recorded exit status.
     `status` is `success` only when an explicit exit code 0 (or explicit
     success marker) is present, `fail` only for a non-zero exit code or an
     explicit failure marker, otherwise `unknown`. Never infer success from
     absence of an error string.
  3. `bench_data/**` and `outputs/*_report.md` artifacts referenced by a run,
     recorded as paths (existence checked at query time, not copied).
- `run_id` is a hash of `(harness, session_id, message_ref, normalized_command)`
  so rebuilds are idempotent; repeated identical commands remain distinct runs
  grouped by `command_hash`.
- New CLI `helpers/misc/run_query.py`: `--text`, `--command`, `--kind`,
  `--status success|fail|unknown`, `--since`, `--session`, `--similar`,
  `--stats`, `--json`. No execution: it only reads the ledger.

### Slices (independently landable, in order)

- **S1 — Paper archive, paper search sidecar, `paper_query.py`, and
  `papers` master-query leg.** Add
  `helpers/maintenance/harvest_papers.py` (arXiv Atom + OpenAlex works,
  keyless defaults, polite User-Agent, retry/backoff, raw JSON archive,
  `--resolve` for unresolved ids) and
  `helpers/maintenance/rebuild_paper_search.py` (offline rebuild from the
  archive; FTS + embedding; `--check` freshness stamp; atomic replace under
  `helpers/misc/duckdb_lock.py`). Add `helpers/misc/paper_query.py` with
  hybrid FTS + embedding ranking (RRF, same shape as other `*_query.py`
  CLIs) and `--json`. Register `papers` in `master_query.ALL_LEGS` and the
  TUI lane map; keep it out of `DEFAULT_LEGS` until S4 measures latency and
  quality.
- **S2 — Conversation ↔ paper references.** Add deterministic reference
  extraction to `rebuild_run_memory.py` (new) over the same convo parquet
  inputs as `rebuild_convo_search.py`; populate `convo_paper_refs`; add
  `convo_query.py --paper <id>`; annotate master-query hits. No network in
  rebuild. Unblocks every later paper↔session join.
- **S3 — Local run/experiment ledger + `runs` leg.** Add the run tables,
  extraction from `outputs/gate_runs.duckdb` and conversation tool calls,
  `helpers/misc/run_query.py`, and a `runs` master-query leg (opt-in first).
  No remote compute, no command execution; the ledger records only what was
  already run locally.
- **S4 — Evaluation gate and default promotion.** Build an evaluation bank
  (`helpers/research/paper_eval_questions.json` and
  `helpers/research/run_memory_eval_questions.json` or equivalent) with
  known paper/run targets; measure FTS-only vs hybrid Recall@5/MRR and
  latency over repeated runs; only promote `papers`/`runs` into
  `DEFAULT_LEGS` and `search_tui` default lanes if Recall/MRR improve and
  master-query smoke latency stays within an agreed budget.
- **S5 (optional) — Grounded evidence briefs.** A `paper_query.py --brief`
  (or `--export`) path that emits a Markdown/Quarkdown brief containing a
  paper's metadata/abstract, linked conversation pointers, and linked runs;
  reuse `helpers/misc/quarkdown_export.py` with a `research` preset instead
  of a new renderer.

### Embedding and freshness contract

- Paper sections use the same embedding provider/stamp pattern as the doc leg
  (`helpers/core/gemma_embedder.py`); the sidecar records model + dims and
  refuses to silently mix a gemma-stamped index with another model
  (`guard_gemma_stamp` doctrine). If embeddings are unavailable, the paper
  query runs FTS-only and says so in the result envelope, never a silent
  fallback.
- Rebuilds follow the existing sidecar pattern: `--check` returns 1 on stale
  input, `APPLY` replaces atomically under the DuckDB lock, and queries warn
  when stale.
- `schema_dump.py --check` must match the new DDL under
  `schema/duckdb/papers.sql` and `schema/duckdb/run_memory.sql`.

## 4. Acceptance criteria & shakedown

1. **S1 archive + query:**
   - `python3 helpers/maintenance/harvest_papers.py --source arxiv --query 'retrieval augmented generation' --limit 3`
     creates three JSON files under `memory/data/literature/arxiv/` and exits 0;
   - `python3 helpers/maintenance/rebuild_paper_search.py --check` exits 1
     before apply, exits 0 after apply, and exits 0 with network disabled
     (recording that proves the rebuild is offline);
   - `python3 helpers/misc/paper_query.py 'retrieval augmented generation' --limit 3 --json`
     returns valid JSON with title/year/identifiers/url for every hit;
   - `python3 helpers/misc/master_query.py 'retrieval augmented generation' --legs papers`
     renders a papers section; default legs are unchanged until S4;
   - `python3 helpers/misc/schema_dump.py --check` exits 0 with
     `schema/duckdb/papers.sql` present.
2. **S2 conversation links:**
   - a hermetic fixture conversation containing one arXiv id, one DOI and
     one PMID extracts exactly three rows with role/snippet/message_ref and
     no network calls (HTTP mocked to fail if called);
   - `python3 helpers/misc/convo_query.py --paper arXiv:<id> --json` returns
     the expected pointer(s);
   - an unknown id produces an `unresolved` row, never a dropped row or a
     network fetch during rebuild.
3. **S3 run ledger:**
   - fixture tool messages with explicit exit codes 0 and 1, plus a message
     with no exit code, yield `success`, `fail`, and `unknown` respectively,
     with no duplicate rows across two rebuilds;
   - gate/perf rows imported from `outputs/gate_runs.duckdb` have non-null
     status/duration and point at the source report;
   - `python3 helpers/misc/run_query.py --status fail --json` and
     `python3 helpers/misc/master_query.py 'gate arc' --legs runs` return
     the expected rows; extraction asserts it never spawns a subprocess.
4. **S4 eval gate:**
   - eval bank has at least 20 queries per surface (paper and run) with
     expected targets; report Recall@5, MRR, median and p95 latency over 3
     repeats for FTS-only vs hybrid;
   - promotion criterion: no regression in existing master-query smoke
     queries, hybrid Recall@5/MRR recorded (promote only on measured gain);
   - final checks: targeted
     `pytest tests/test_paper_query.py tests/test_run_memory.py tests/test_convo_paper_refs.py`,
     `ruff check`, `ruff format --check`, `markdownlint`, and
     `make search-fresh` (`--check` rc=0 after apply).
5. **S5 brief (if landed):** one paper with linked convo and run produces a
   Markdown brief whose file paths and query commands are re-openable;
   `tests/test_paper_brief.py` passes; no existing exporter preset changes
   output bytes.

| Projected outcome | Today | After |
|---|---|---|
| external literature search | absent from findata-graph | keyless arXiv + OpenAlex harvest, offline archive, hybrid paper leg |
| paper citation traceability | paper ids only as free text inside convo | `convo_paper_refs` rows linking paper ids to message pointers |
| experiment memory | scattered across convo parquet, `outputs/gate_runs.duckdb`, `bench_data/` | one rebuildable `run_memory.duckdb` ledger queried by `run_query.py` / `master_query --legs runs` |
| remote compute | none desired | unchanged: no remote execution, local trial runs only |

## 5. Risks

- **External API availability and rate limits** — arXiv/OpenAlex are keyless
  but rate-limited; harvest uses polite User-Agent, retry/backoff, and caches
  raw JSON. Query and rebuild work offline from the archive. OpenAlex's free
  key/polite pool is optional via env, never required.
- **Embedding model mismatch** — reusing the existing gemma stamp and dims
  guard prevents a 384-d convo vector from being compared with paper vectors;
  FTS-only must be explicit in the envelope.
- **False paper references in conversations** — restrict extraction to
  matched identifier patterns in text, store snippet + role + message ref,
  keep unresolved rows visible, and allow disabling tool-role extraction.
  Never auto-fetch during rebuild.
- **Run status misclassification** — missing exit codes become `unknown`, not
  success; fixtures pin the three-way mapping; gate runs come from
  `outputs/gate_runs.duckdb` rather than re-parsing logs.
- **DuckDB single-writer / rebuild races** — all sidecar writes use
  `helpers/misc/duckdb_lock.py` and atomic replacement; reads never take the
  writer path; never write directly into the live `convo_search.duckdb`
  while a rebuild is running.
- **Scope creep into experiment execution** — this proposal only indexes past
  local runs; no subprocess execution, no SSH/Slurm/K8s/Modal, no desktop
  app.
- **Default-leg latency regression** — papers and runs stay out of
  `DEFAULT_LEGS` until S4 measures latency and quality; no silent slowdown of
  the seven existing legs.

## 6. Non-goals

- No remote-compute orchestration, job submission, or cluster integration.
- No replacement of `doc_search`, `note_search`, `script_search`,
  `memory_search`, `convo_search`, or `gate_query`; the new legs are additive.
- No writes to the `findata/` vault or `memory/research.db`; all new data is
  in gitignored `memory/` sidecars and raw archives.
- No full-text PDF harvesting by default (metadata/abstract first; optional
  textual extraction later through the existing `helpers/pdf/` engines).
- No web UI or desktop app changes in these slices.
- No mandatory alphaXiv, PubMed, or bioRxiv adapters in S1; arXiv + OpenAlex
  are the core, and the source adapter interface leaves room for them.
- No copying of OpenResearch code into findata-graph; only API/source facts
  were studied (OpenResearch is MIT, but the implementation here is native).

## Appendix — raw probe log

Run on 2026-12-31 from `/home/arun/Research/findata-graph`:

```text
$ curl -sS --max-time 20 'https://export.arxiv.org/api/query?search_query=all:retrieval%20augmented%20generation&start=0&max_results=1'
<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
  <id>https://arxiv.org/api/1rvngebNM3p8rGBn+fopJOvtnnY</id>
  <title>arXiv Query: search_query=all:retrieval OR all:augmented OR all:generation&amp;id_list=&amp;start=0&amp;max_results=1</title>
  ...
  <entry>
    <id>http://arxiv.org/abs/2506.06962v3</id>
    <title>AR-RAG: Autoregressive Retrieval Augmentation for Image Generation</title>
```

```text
$ curl -sS --max-time 20 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=retrieval+augmented+generation&retmode=json&retmax=1'
{"header":{"type":"esearch","version":"0.3"},"esearchresult":{"count":"2054","retmax":"1","retstart":"0","idlist":["43259385"],...
```

```text
$ curl -sS --max-time 20 'https://api.openalex.org/works?search=retrieval%20augmented%20generation&per-page=1'
{'notice': 'No API key, so this request shares one free daily budget ($0.10) with everyone on your network\'s IP address. ...', 'count': 290056, 'db_response_time_ms': 83, 'page': 1, 'per_page': 1, ...}
https://openalex.org/W4389519118 Active Retrieval Augmented Generation 2023 https://doi.org/10.18653/v1/2023.emnlp-main.495
```

```text
$ curl -sS --max-time 20 'https://api.biorxiv.org/details/biorxiv/10.1101/2020.01.01.123456/na/json'
{"messages":[{"status":"no posts found"}], "collection":[]}
```
