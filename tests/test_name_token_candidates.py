"""Tests for helpers/maintenance/name_token_candidates.py (S1)."""

import duckdb

from helpers.maintenance import name_token_candidates as ntc


def make_con(with_entities: bool = False, extra_embedded: list[str] | None = None):
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE company_embeddings (company_name varchar, embedding blob, model varchar, created_at timestamp)"
    )
    companies = [
        "Tata Motors",
        "Tata Steel",
        "Tata Chemicals",
        "Mahindra & Mahindra",
        "Mahindra CIE",
        "Reliance Industries",
        "Adani Enterprises",
        "Adani Power",
        "Godrej Consumer",
        "Godrej Properties",
        "Titan",
        "Trent",
    ]
    if extra_embedded:
        companies += extra_embedded
    for name in companies:
        con.execute(
            "INSERT INTO company_embeddings VALUES (?, NULL, 'test', now())",
            [name],
        )
    if with_entities:
        con.execute("CREATE TABLE entities (name varchar, entity_type varchar)")
        for name in companies:
            con.execute("INSERT INTO entities VALUES (?, 'company')", [name])
        con.execute("INSERT INTO entities VALUES ('Tata Toys', 'company')")
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    edges = [
        ("Tata Motors", "Tata Steel", "same_group"),
        ("Tata Steel", "Tata Motors", "same_group"),  # reversed duplicate
        ("Mahindra & Mahindra", "Mahindra CIE", "subsidiary_of"),
        ("Adani Enterprises", "Adani Power", "jv_with"),
        ("Reliance Industries", "Tata Steel", "supplier_to"),  # not checked
    ]
    for src, tgt, typ in edges:
        con.execute("INSERT INTO graph_edges VALUES (?, ?, ?)", [src, tgt, typ])
    return con


def test_tokenize_filters_grammar_and_short():
    assert ntc.tokenize("The of a and") == []
    assert ntc.tokenize("Tata Group") == ["tata", "group"]  # group not default-stopped
    assert ntc.tokenize("A-1 Motors") == ["motors"]  # len<=2 dropped
    assert ntc.tokenize("Mahindra & Mahindra") == ["mahindra"]  # dedupe


def test_noise_stopwords_only_under_strict():
    assert "bank" in ntc.NOISE_STOPWORDS
    assert "limited" in ntc.NOISE_STOPWORDS
    assert "bank" not in ntc.STOPWORDS
    assert ntc.tokenize("HDFC Bank Limited") == ["hdfc", "bank", "limited"]
    assert ntc.tokenize("HDFC Bank Limited", strict=True) == ["hdfc"]


def test_generate_candidates_deterministic():
    con = make_con()
    rows1, stats1 = ntc.generate_candidates(con)
    rows2, stats2 = ntc.generate_candidates(con)
    assert rows1 == rows2
    assert stats1 == stats2
    assert stats1["total"] == 6
    assert stats1["hits"] == 3
    assert stats1["new"] == 3
    assert stats1["precision"] == 0.5


def test_candidate_rows_content():
    con = make_con()
    rows, _ = ntc.generate_candidates(con)
    by_pair = {tuple(sorted((r["source"], r["target"]), key=str.lower)): r for r in rows}
    assert ("Tata Motors", "Tata Steel") in by_pair
    assert by_pair[("Tata Motors", "Tata Steel")]["hit"] is True
    assert by_pair[("Tata Chemicals", "Tata Motors")]["hit"] is False
    assert by_pair[("Mahindra & Mahindra", "Mahindra CIE")]["hit"] is True
    assert by_pair[("Adani Enterprises", "Adani Power")]["hit"] is True
    assert by_pair[("Godrej Consumer", "Godrej Properties")]["hit"] is False
    # rarest-token annotation: tata pair carries token tata df 3
    expected_annot = "tata"
    assert by_pair[("Tata Motors", "Tata Steel")]["token"] == expected_annot
    assert by_pair[("Tata Motors", "Tata Steel")]["df"] == 3
    # supplier_to is not a checked relation -> Reliance pair absent entirely
    assert all("Reliance Industries" not in (r["source"], r["target"]) for r in rows)


def test_df_cap_enforced():
    con = make_con()
    rows, stats = ntc.generate_candidates(con, max_df=2)
    # tata (df 3) drops; mahindra/adani/godrej (df 2) stay
    assert stats["total"] == 3
    assert all(r["df"] <= 2 for r in rows)


def test_all_companies_widens_universe():
    con = make_con(with_entities=True)
    rows, stats = ntc.generate_candidates(con)
    # default universe: embedded only -> tata df 3
    assert stats["companies"] == 12
    assert stats["total"] == 6
    rows_all, stats_all = ntc.generate_candidates(con, all_companies=True)
    # + 'Tata Toys' in entities -> tata df 4 -> C(4,2)=6 tata pairs
    assert stats_all["companies"] == 13
    assert stats_all["total"] == 6 + 3  # tata +2 pairs, others same
    assert any(
        tuple(sorted((r["source"], r["target"]), key=str.lower)) == ("Tata Motors", "Tata Toys")
        for r in rows_all
    )


def test_empty_corpus():
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE company_embeddings (company_name varchar, embedding blob, model varchar, created_at timestamp)"
    )
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    rows, stats = ntc.generate_candidates(con)
    assert rows == []
    assert stats["total"] == 0
    assert stats["precision"] == 0.0


def test_backend_parity_on_fixture():
    """py and sql arms emit identical rows+stats on the shared fixture."""
    con = make_con()
    py_rows, py_stats = ntc.generate_candidates(con, backend="py")
    sql_rows, sql_stats = ntc.generate_candidates(con, backend="sql")
    assert py_rows == sql_rows
    assert py_stats == sql_stats
    # auto on a duckdb conn routes to the SQL arm
    auto_rows, auto_stats = ntc.generate_candidates(con)
    assert auto_rows == sql_rows
    assert auto_stats == sql_stats


def test_rarest_token_claim_is_deterministic():
    """A pair sharing several tokens is claimed by the (df, token) minimum.

    Pins the deterministic claim rule both arms iterate by (the Python
    loop's by_token walk is sorted (df, token) since 2026-12-02; dict
    insertion order used to decide it via hash-order).
    """
    con = make_con(extra_embedded=["Alpha Beta Corp", "Alpha Beta Ltd", "Alpha Ltd"])
    by_backend = {}
    for backend in ("py", "sql"):
        rows, _ = ntc.generate_candidates(con, backend=backend)
        by_pair = {tuple(sorted((r["source"], r["target"]), key=str.lower)): r for r in rows}
        by_backend[backend] = by_pair
        assert by_pair[("Alpha Beta Corp", "Alpha Beta Ltd")]["token"] == "beta"  # df 2  # noqa: S105  # fixture tokens, not credentials
        assert by_pair[("Alpha Beta Corp", "Alpha Ltd")]["token"] == "alpha"  # only share  # noqa: S105  # fixture tokens, not credentials
        assert by_pair[("Alpha Beta Ltd", "Alpha Ltd")]["token"] == "ltd"  # df 2 < 3  # noqa: S105  # fixture tokens, not credentials
    assert by_backend["py"] == by_backend["sql"]


def test_sqlite_backend_auto_falls_back_to_py():
    """sqlite conns have no SQL arm — auto must fall back to the loop."""
    import sqlite3  # noqa: PLC0415

    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE company_embeddings "
        "(company_name varchar, embedding blob, model varchar, created_at timestamp)"
    )
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    for name in [
        "Tata Motors",
        "Tata Steel",
        "Tata Chemicals",
        "Mahindra & Mahindra",
        "Mahindra CIE",
        "Reliance Industries",
        "Adani Enterprises",
        "Adani Power",
        "Godrej Consumer",
        "Godrej Properties",
        "Titan",
        "Trent",
    ]:
        con.execute(
            "INSERT INTO company_embeddings VALUES (?, NULL, 'test', CURRENT_TIMESTAMP)",
            [name],
        )
    for src, tgt, typ in [
        ("Tata Motors", "Tata Steel", "same_group"),
        ("Mahindra & Mahindra", "Mahindra CIE", "subsidiary_of"),
        ("Adani Enterprises", "Adani Power", "jv_with"),
    ]:
        con.execute("INSERT INTO graph_edges VALUES (?, ?, ?)", [src, tgt, typ])
    rows, stats = ntc.generate_candidates(con)
    assert stats["total"] == 6
    assert stats["hits"] == 3
    assert stats["precision"] == 0.5
    assert {r["source"] for r in rows if r["hit"]} >= {"Tata Motors", "Mahindra & Mahindra"}


def test_unicode_names_parity():
    """Unicode names ride the shared tokenizer — exact parity, both arms.

    The regexp-in-SQL variant this backend replaced diverged here (RE2
    simple lower() vs Python full case-folding: Turkish İ etc.).
    """
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE company_embeddings "
        "(company_name varchar, embedding blob, model varchar, created_at timestamp)"
    )
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    for name in [
        "Anadolu Efes İçecek",
        "Anadolu Efes Biracılık ve Malt",
        "Société Générale",
        "Société Générale Securities",
        "Tata Motors",
        "Tata Steel",
    ]:
        con.execute(
            "INSERT INTO company_embeddings VALUES (?, NULL, 'test', now())",
            [name],
        )
    rows_py, stats_py = ntc.generate_candidates(con, backend="py")
    rows_sql, stats_sql = ntc.generate_candidates(con, backend="sql")
    assert rows_py == rows_sql
    assert stats_py == stats_sql
    assert stats_py["companies"] == 6
    assert int(stats_py["total"]) > 0  # stats values are heterogeneous (int counts + float ratios)


def test_unicode_re2_divergence_pinned():
    """The pure-SQL regexp arm's accepted divergence, pinned.

    Operator ruling 2026-12-02: the SQL arm folds with RE2's simple
    ``lower()`` (İ → plain ``i``, one codepoint), the Python arm with
    full case-folding (İ → ``i`` + combining dot, which ``isalnum``
    then SPLITS, leaving ``pek``). On a universe where ``ipek`` forms a
    df≥2 band, the arms discover DIFFERENT candidates from the same
    input — Python pairs ``İpek Yatirim`` with ``Pek Singapore`` through
    ``pek``, SQL pairs ``Ipek Portfoy`` with ``İpek Yatirim`` through
    ``ipek``. Both arms stay internally consistent (fold, band, and
    claim all use the same rule); ASCII universes are unaffected. This
    pins the exact shape so a future regexp tweak cannot silently
    re-converge or re-diverge elsewhere.
    """
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE company_embeddings "
        "(company_name varchar, embedding blob, model varchar, created_at timestamp)"
    )
    con.execute("CREATE TABLE graph_edges (source varchar, target varchar, edge_type varchar)")
    for name in ["İpek Yatirim", "Ipek Portfoy", "Pek Singapore"]:
        con.execute(
            "INSERT INTO company_embeddings VALUES (?, NULL, 'test', now())",
            [name],
        )
    rows_py, stats_py = ntc.generate_candidates(con, backend="py")
    rows_sql, stats_sql = ntc.generate_candidates(con, backend="sql")
    assert [(r["source"], r["target"], r["token"]) for r in rows_py] == [
        ("İpek Yatirim", "Pek Singapore", "pek")
    ]
    assert [(r["source"], r["target"], r["token"]) for r in rows_sql] == [
        ("Ipek Portfoy", "İpek Yatirim", "ipek")
    ]
    assert stats_py["total"] == 1 and stats_sql["total"] == 1
