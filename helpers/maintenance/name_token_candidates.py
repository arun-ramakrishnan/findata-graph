#!/usr/bin/python3
"""Name-token candidate generator for the curated family lane (S1).

Proposal: ``doc/improvements/proposals/graph/name_token_family_seed_lane.md``.

READ-ONLY: this module never writes to any store. It emits a ranked
adjudication report of company pairs sharing a distinctive name token
(stopworded, len>2, document-frequency-capped), each annotated with an
existing-edge check (``same_group`` / ``subsidiary_of`` / ``jv_with``).
The report feeds operator curation of ``helpers/misc/family_seeds.json`` —
it never writes edges itself. Auto-apply is vetoed by the #507 lesson
(auto-derived group edges inflated ``same_group`` 10,373 → 33,270, 3.2×,
destroying real parent claims).

Measured signal (2026-11-12 store): shared distinctive name token = 76×
lift for true ``same_group`` pairs (38.5% vs 0.5% random) vs embedding cosine
4.8× — and vector space is blind on 99.4% of the hard ``subsidiary_of``
edges (≥1 endpoint unembedded). Core queue (df≤5): 554 candidates, 80 hits
(14.4% precision), 474 new.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core import jsonio  # noqa: E402
from helpers.core.db_engine import is_duckdb_conn  # noqa: E402

EDGE_TYPES = ("same_group", "subsidiary_of", "jv_with")
DEFAULT_MAX_DF = 5
EXTENDED_MAX_DF = 25


# Default stopword set — grammar-only, matching the list the 2026-11-12
# measurement ran (554 candidates / 80 hits / 14.4% at df≤5 over the 1,209
# embedded companies). Segment/suffix words are NOT stopped here: the df cap
# already excludes them (bank 49, finance 26, energy 24, power 22, ...) and
# stopping more would silently change the measured evidence.
STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "of",
        "for",
        "to",
        "in",
        "on",
        "with",
        "at",
        "by",
        "from",
        "&",
    }
)

# Second line of defense (proposal §5), applied only under ``--strict``:
# generic corporate suffixes, filing chrome, and segment words — measured as
# noise at any cap. 2026-11-12 census over the embedded universe: 50 such
# tokens carry 2≤df≤5 (laboratories 5, management 5, capital 5, rail 5,
# realty 5, logistics 5, agro 4, precision 4, development 4, packaging 4,
# solar 3, holdings 3, ...); stopping them tightens precision (18.9% instead
# of 14.4%) at the cost of diverging from the recorded evidence numbers.
NOISE_STOPWORDS = frozenset(
    {
        "ltd",
        "limited",
        "pvt",
        "private",
        "corp",
        "corporation",
        "inc",
        "company",
        "companies",
        "group",
        "co",
        "intl",
        "holdings",
        "holding",
        "enterprises",
        "enterprise",
        "ventures",
        "venture",
        "capital",
        "investment",
        "investments",
        "investor",
        "trading",
        "trade",
        "services",
        "service",
        "systems",
        "system",
        "solutions",
        "solution",
        "technologies",
        "technology",
        "tech",
        "global",
        "international",
        "world",
        "worldwide",
        "india",
        "indian",
        "bharat",
        "national",
        "industries",
        "industry",
        "energy",
        "power",
        "finance",
        "financial",
        "bank",
        "banks",
        "insurance",
        "chemicals",
        "chemical",
        "textiles",
        "textile",
        "electronics",
        "electronic",
        "telecom",
        "pharma",
        "pharmaceuticals",
        "health",
        "healthcare",
        "software",
        "network",
        "networks",
        "media",
        "food",
        "foods",
        "consumer",
        "retail",
        "logistics",
        "shipping",
        "transport",
        "transportation",
        "engineering",
        "construction",
        "realty",
        "estate",
        "property",
        "properties",
        "hotel",
        "hotels",
        "resorts",
        "agro",
        "agri",
        "agriculture",
        "mining",
        "minerals",
        "steel",
        "cement",
        "petroleum",
        "refinery",
        "refineries",
        "distribution",
        "distributors",
        "marketing",
        "exports",
        "imports",
        "export",
        "import",
        "mills",
        "mill",
        "fabrics",
        "fabric",
        "polyester",
        "cotton",
        "yarn",
        "paper",
        "packaging",
        "glass",
        "rubber",
        "tires",
        "tyres",
        "paints",
        "paint",
        "valves",
        "bearings",
        "forgings",
        "castings",
        "precision",
        "products",
        "product",
        "beverages",
        "beverage",
        "dairy",
        "sugar",
        "tea",
        "coffee",
        "spices",
        "oils",
        "fertilizers",
        "fertiliser",
        "fertilisers",
        "cables",
        "cable",
        "wires",
        "wire",
        "switchgear",
        "transformers",
        "generators",
        "generation",
        "solar",
        "wind",
        "renewables",
        "renewable",
        "digital",
        "online",
        "infotech",
        "information",
        "computers",
        "computer",
        "mobile",
        "wireless",
        "broadband",
        "satellite",
        "defence",
        "defense",
        "aerospace",
        "aviation",
        "airlines",
        "railways",
        "rail",
        "highway",
        "highways",
        "ports",
        "port",
        "terminals",
        "terminal",
        "shipbuilding",
        "ship",
        "machines",
        "machine",
        "machinery",
        "equipment",
        "components",
        "component",
        "tools",
        "tool",
        "fasteners",
        "hardware",
        "electrical",
        "electric",
        "appliances",
        "appliance",
        "furniture",
        "ceramics",
        "granite",
        "marble",
        "tiles",
        "tile",
        "sanitary",
        "plumbing",
        "urban",
        "overseas",
        "domestic",
        "development",
        "developers",
        "developer",
        "projects",
        "project",
        "assets",
        "asset",
        "management",
        "managers",
        "manager",
        "advisory",
        "consultancy",
        "consultants",
        "consultant",
        "consulting",
        "associates",
        "associate",
        "partners",
        "partner",
        "alliance",
        "alliances",
        "trust",
        "foundation",
        "foundations",
        "society",
        "institute",
        "institutes",
        "academy",
        "university",
        "school",
        "research",
        "laboratories",
        "laboratory",
        "labs",
        "centre",
        "center",
        "centres",
        "centers",
        "division",
        "divisions",
        "unit",
        "units",
        "works",
        "factory",
        "factories",
        "plant",
        "plants",
        "operations",
        "operation",
        "office",
        "offices",
        "branch",
        "branches",
        "subsidiary",
        "subsidiaries",
        "affiliates",
        "affiliate",
        "conglomerate",
        "house",
        "family",
        "families",
        "brand",
        "brands",
        "business",
        "businesses",
        "records",
        "reports",
        "report",
        "bureau",
        "associations",
        "association",
    }
)


def tokenize(name: str, *, strict: bool = False) -> list[str]:
    """Distinctive tokens of a company name (lowercased, len>2, stopworded).

    Punctuation runs become spaces; tokens must be alpha-only (legal
    identifiers/numbers are dropped — they are not family signals). Default
    stopword set is grammar-only (reproduces the recorded evidence);
    ``strict=True`` additionally applies :data:`NOISE_STOPWORDS`.
    """
    stop = STOPWORDS | (NOISE_STOPWORDS if strict else frozenset())
    cleaned = "".join(ch if ch.isalnum() else " " for ch in name.lower())
    seen: set[str] = set()
    out: list[str] = []
    for tok in cleaned.split():
        if len(tok) > 2 and tok.isalpha() and tok not in stop and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def load_company_names(conn, *, all_companies: bool = False) -> list[str]:
    """Distinct company names.

    Default universe = the 1,209 companies in ``company_embeddings`` — the
    exact population the 2026-11-12 measurements were taken over (token
    lift 76×, candidate yield 554/80/14.4% at df≤5). ``all_companies=True``
    widens to every ``entity_type='company'`` name (25.5k) — useful for
    exploring stub/unlisted parents, but the df calculus changes and the
    core queue is no longer bounded.
    """
    if all_companies:
        rows = conn.execute(
            "SELECT DISTINCT name FROM entities WHERE entity_type = 'company'"
        ).fetchall()
    else:
        rows = conn.execute("SELECT DISTINCT company_name FROM company_embeddings").fetchall()
    names: list[str] = []
    seen: set[str] = set()
    for (name,) in rows:
        key = name.strip().lower()
        if name.strip() and key not in seen:
            seen.add(key)
            names.append(name.strip())
    return names


def load_existing_pairs(conn) -> set[tuple[str, str]]:
    """Undirected pair set for same_group/subsidiary_of/jv_with edges."""
    pairs: set[tuple[str, str]] = set()
    for src, tgt in conn.execute(
        "SELECT source, target FROM graph_edges WHERE edge_type IN (?, ?, ?)",
        EDGE_TYPES,
    ).fetchall():
        a, b = sorted((src.strip().lower(), tgt.strip().lower()))
        if a and b and a != b:
            pairs.add((a, b))
    return pairs


def compute_token_df(names: list[str], *, strict: bool = False) -> dict[str, int]:
    """Document frequency per token over the company-name corpus."""
    df: dict[str, int] = {}
    for name in names:
        for tok in set(tokenize(name, strict=strict)):
            df[tok] = df.get(tok, 0) + 1
    return df


def generate_candidates(
    conn,
    *,
    max_df: int = DEFAULT_MAX_DF,
    all_companies: bool = False,
    strict: bool = False,
    backend: str = "auto",
) -> tuple[list[dict], dict[str, int | float | str | bool]]:
    """Read-only candidate generation.

    Returns ``(rows, stats)``: rows are ordered by (df, token, source,
    target); each row has source/target (display names), token (rarest
    shared distinctive token — deterministic in BOTH backends: df-ascending
    with token-ascending tie-break), df, and hit (bool — already connected
    by same_group/subsidiary_of/jv_with). Stats carries total/hits/new and
    precision. Unique pairs only (a pair sharing several tokens is listed
    once, under its rarest token).

    ``backend``: ``"auto"`` (default) routes every DuckDB connection to
    the set-based SQL arm and sqlite to the Python loop (operator ruling
    2026-12-02: take SQL everywhere — even the cold-connection ~300ms
    first-statement cost is accepted; it is one-time per connection, not
    per call). Measured through the production funnel wrapper, live
    store: warm, SQL is ≈parity at the 1.2k default universe (151 vs
    139ms) and 1.7× at the 29.6k ``all_companies`` universe (258 vs
    437ms); the pure-regexp SQL arm accepts RE2-folding variance on
    unicode names (see ``test_unicode_re2_divergence_pinned`` — ASCII
    universes are exact). ``"py"`` / ``"sql"`` force one arm (parity
    tests pin both).

    Backend parity is exact modulo display-variant survival: names that
    differ only by case share a lower key and ``load_company_names``
    keeps whichever variant the per-call ``DISTINCT`` order surfaces
    first — a pre-existing nondeterminism that churns a couple of rows
    on the live corpus even between two Python-arm calls. Pair keys,
    tokens, df and hit are identical across backends on ASCII universes.
    """
    names = load_company_names(conn, all_companies=all_companies)
    if backend == "auto":
        backend = "sql" if is_duckdb_conn(conn) else "py"
    if backend == "sql":
        return _generate_candidates_sql(conn, names=names, max_df=max_df, strict=strict)
    df = compute_token_df(names, strict=strict)
    existing = load_existing_pairs(conn)

    # token -> list of company names carrying it (df-capped); iterated in
    # (df, token) order so the pair claim is the rarest token, matching the
    # SQL arm's QUALIFY rule (dict insertion order was hash-order-dependent)
    by_token: dict[str, list[str]] = defaultdict(list)
    for name in names:
        for tok in set(tokenize(name, strict=strict)):
            if 2 <= df.get(tok, 0) <= max_df:
                by_token[tok].append(name)

    rows: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    for tok, members in sorted(by_token.items(), key=lambda kv: (df[kv[0]], kv[0])):
        members_sorted = sorted(members, key=str.lower)
        for i in range(len(members_sorted)):
            for j in range(i + 1, len(members_sorted)):
                a, b = members_sorted[i], members_sorted[j]
                akey, bkey = a.lower(), b.lower()
                key = (akey, bkey) if akey <= bkey else (bkey, akey)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                hit = key in existing
                rows.append(
                    {
                        "source": a,
                        "target": b,
                        "token": tok,
                        "df": df[tok],
                        "hit": hit,
                    }
                )

    rows.sort(key=lambda r: (r["df"], r["token"], r["source"].lower(), r["target"].lower()))
    total = len(rows)
    hits = sum(1 for r in rows if r["hit"])
    stats = {
        "companies": len(names),
        "tokens": len(by_token),
        "total": total,
        "hits": hits,
        "new": total - hits,
        "precision": round(hits / total, 4) if total else 0.0,
    }
    return rows, stats


# Whitespace set matching Python str.strip() for the realistic edge-name
# cases; the SQL arm folds keys with trim(..., these chars) + lower().
_STRIP_CHARS = " \t\n\r\v\f"


def _generate_candidates_sql(
    conn,
    *,
    names: list[str],
    max_df: int,
    strict: bool,
) -> tuple[list[dict], dict[str, int | float | str | bool]]:
    """Set-based SQL arm of :func:`generate_candidates` (DuckDB conns).

    Pure-regexp tokenizer (operator ruling 2026-12-02: take the wide-
    universe speed, accept RE2 folding variance on unicode names — the
    default ``company_embeddings`` universe is ASCII and stays exact).
    One statement: unicode letter/digit split (``[^\\p{L}\\p{N}]+`` →
    space, the RE2 analogue of ``isalnum``), alpha-only len>2 tokens
    (``\\p{L}+``), stopword drop; df band 2..max_df; pair enumeration via
    postings self-join on SQL-lowered keys; rarest-token claim via
    QUALIFY ``row_number`` ORDER BY (df, token) — the same deterministic
    rule the Python loop iterates by; hit via hash join against a both-
    orders edge-key subquery built IN-SQL (the ~80k-row edge arm never
    transfers to Python), folded with the SAME ``lower()`` as the pair
    keys so the arm is internally consistent. The df-band token count
    rides the statement as a 1-row CROSS JOIN (CTEs are not addressable
    after execution; a second regexp pass would re-pay the tokenizer).
    """
    import pyarrow as pa  # noqa: PLC0415 — only the SQL arm pays

    # Arrow registration needs the NATIVE connection: the funnel wrapper
    # (_DuckDBConn) exposes only execute/executemany/cursor — production
    # main() reaches this arm through it (db.connect routes .duckdb paths
    # to research_store_connect), so register on conn.raw when present.
    native = getattr(conn, "raw", conn)
    stops = STOPWORDS | (NOISE_STOPWORDS if strict else frozenset())
    native.register("_ntc_names", pa.table({"name": pa.array(names, type=pa.string())}))
    native.register("_ntc_stops", pa.table({"stop": pa.array(sorted(stops), type=pa.string())}))

    # Hit set: both orders of every existing edge, strip/falsy/self
    # filters mirroring load_existing_pairs, folded in-SQL. UNION (not
    # ALL) dedupes mirror edges so the LEFT JOIN cannot multiply rows.
    arm_sql = (
        "SELECT lower(trim(source, ?)) AS a, lower(trim(target, ?)) AS b "
        "FROM graph_edges WHERE edge_type IN (?, ?, ?) "
        "AND trim(source, ?) <> '' AND trim(target, ?) <> '' "
        "AND lower(trim(source, ?)) <> lower(trim(target, ?))"
    )
    strip_p = _STRIP_CHARS
    arm_params = [strip_p, strip_p, *EDGE_TYPES, strip_p, strip_p, strip_p, strip_p]
    hit_expr, hit_join = (
        "e.a IS NOT NULL",
        (
            "LEFT JOIN ("
            + arm_sql
            + " UNION "
            + arm_sql.replace(
                "lower(trim(source, ?)) AS a, lower(trim(target, ?)) AS b",
                "lower(trim(target, ?)) AS a, lower(trim(source, ?)) AS b",
            )
            + ") e ON e.a = p.s_k AND e.b = p.t_k"
        ),
    )

    sql = f"""
    WITH toks AS (
        SELECT DISTINCT name, lower(name) AS k, tok FROM (
            SELECT name,
                   unnest(string_split_regex(
                       regexp_replace(lower(name), '[^\\p{{L}}\\p{{N}}]+', ' ', 'g'),
                       ' ')) AS tok
            FROM _ntc_names
        )
        WHERE length(tok) > 2
          AND regexp_full_match(tok, '\\p{{L}}+')
          AND tok NOT IN (SELECT stop FROM _ntc_stops)
    ),
    df AS (
        SELECT tok, count(*) AS n FROM toks GROUP BY tok
        HAVING count(*) BETWEEN 2 AND ?
    ),
    postings AS (
        SELECT t.name, t.k, t.tok, d.n AS df
        FROM toks t JOIN df d USING (tok)
    ),
    pairs AS (
        SELECT a.name AS source, b.name AS target, a.tok AS tok, a.df AS df,
               a.k AS s_k, b.k AS t_k
        FROM postings a JOIN postings b
          ON a.tok = b.tok AND a.k < b.k
        QUALIFY row_number() OVER (
            PARTITION BY a.k, b.k
            ORDER BY a.df, a.tok
        ) = 1
    ),
    band AS (
        SELECT count(*) AS cnt FROM df
    )
    SELECT p.source, p.target, p.tok, p.df, band.cnt, {hit_expr} AS hit
    FROM pairs p CROSS JOIN band {hit_join}
    ORDER BY p.df, p.tok, p.s_k, p.t_k
    """  # noqa: S608  # hit_expr/hit_join are module constants; params are bound ?-placeholders
    fetched = conn.execute(sql, [max_df, *arm_params, *arm_params]).fetchall()
    rows = [
        {"source": source, "target": target, "token": tok, "df": df, "hit": bool(hit)}
        for source, target, tok, df, _band, hit in fetched
    ]
    # band tokens = df-CTE rows; rows empty ⇒ no pairs ⇒ no band tokens
    band_tokens = fetched[0][4] if fetched else 0
    total = len(rows)
    hits = sum(1 for r in rows if r["hit"])
    stats = {
        "companies": len(names),
        "tokens": band_tokens,
        "total": total,
        "hits": hits,
        "new": total - hits,
        "precision": round(hits / total, 4) if total else 0.0,
    }
    return rows, stats


def print_report(
    rows: list[dict], stats: dict[str, int | float | str | bool], *, limit: int = 60
) -> None:
    print(f"companies scanned       : {stats['companies']}")
    print(f"distinctive tokens (2≤df≤{stats.get('max_df', '')}) : {stats['tokens']}")
    print(f"candidate pairs        : {stats['total']}")
    print(f"  hits (already edge)  : {stats['hits']}  ({stats['precision'] * 100:.1f}%)")
    print(f"  new candidates       : {stats['new']}")
    print()
    print(f"{'#':>4}  {'token':<16} {'df':>3}  {'seed':<42} {'target':<42} existing")
    for i, r in enumerate(rows[:limit], 1):
        print(
            f"{i:>4}  {r['token']:<16} {r['df']:>3}  "
            f"{r['source'][:42]:<42} {r['target'][:42]:<42} "
            f"{'HIT' if r['hit'] else ''}"
        )
    if len(rows) > limit:
        print(f"... ({len(rows) - limit} more)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="name_token_candidates",
        description=(
            "Read-only name-token candidate generator for the family lane. "
            "Never writes to any store."
        ),
    )
    ap.add_argument(
        "--db",
        type=Path,
        default=None,
        help=(
            "research store; default = the canonical store via helpers.core.db "
            "(memory/research.duckdb, FINDATA_RESEARCH_DB_PATH honoured)"
        ),
    )
    ap.add_argument("--max-df", type=int, default=DEFAULT_MAX_DF)
    ap.add_argument("--extended", action="store_true", help="df≤25 extended view")
    ap.add_argument(
        "--all-companies",
        action="store_true",
        help="widen universe to every entity_type='company' name (default: the 1,209 embedded companies)",
    )
    ap.add_argument(
        "--strict",
        action="store_true",
        help="also stop NOISE_STOPWORDS (corporate suffixes/segment words; raises precision, diverges from the recorded evidence counts)",
    )
    ap.add_argument("--json", metavar="FILE", help="write full ordered report JSON")
    ap.add_argument("--limit", type=int, default=60)
    args = ap.parse_args(argv)

    max_df = EXTENDED_MAX_DF if args.extended else args.max_df

    if args.db is not None and not args.db.exists():
        print(f"ERROR: database not found: {args.db}", file=sys.stderr)
        return 1
    from helpers.core.db import connect

    # Read-only census: this script never writes the store.
    con = connect(args.db, read_only=True)
    try:
        rows, stats = generate_candidates(
            con,
            max_df=max_df,
            all_companies=args.all_companies,
            strict=args.strict,
        )
    finally:
        con.close()
    stats["max_df"] = max_df
    stats["universe"] = "all companies" if args.all_companies else "embedded (1,209)"
    stats["strict"] = args.strict

    print_report(rows, stats, limit=args.limit)
    if args.json:
        out = {"max_df": max_df, "stats": stats, "candidates": rows}
        Path(args.json).write_text(jsonio.dumps(out, indent=2))
        print(f"\nfull report -> {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
