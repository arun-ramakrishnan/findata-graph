//! py_scan: Rust helpers for scanning the repo's own Python sources.
//!
//! Proposal python_rust_duckdb_expansion S4. The first export replaces the
//! Python `ast.parse` + statement-walk in
//! `helpers/maintenance/rebuild_script_search.py::_extract_py_unit`:
//!
//! - `parse_py_units(paths: list[str]) -> list[option[tuple]]` where each
//!   non-None item is `(parse_ok, module_docstring, top_level_defs, imports)`:
//!   - `parse_ok` is False when the source has a syntax error (the Python
//!     caller degrades to a filename-derived row, exactly like its old
//!     `SyntaxError` branch);
//!   - `module_docstring` is the RAW string value of the leading module
//!     docstring (no `inspect.cleandoc`; the caller applies it so the
//!     `ast.get_docstring(clean=True)` semantics stay in one Python place);
//!   - `top_level_defs` are top-level `def`/`async def`/`class` names;
//!   - `imports` are the dotted candidates from `import a.b` and
//!     `from a.b import c` statements at any statement nesting depth
//!     (statement lists only, mirroring `_iter_statements`).
//!   - a `None` item means the file could not be read (OSError), which the
//!     caller treats as absent, not as a syntax error.
//!
//! Parsing uses `ruff_python_parser`, which parses the repo's Python 3.14
//! syntax (including PEP 758 `except A, B:`) and is 10x+ faster than
//! CPython's `ast.parse` + Python-level walk.

#![deny(unsafe_op_in_unsafe_fn)]

use pyo3::prelude::*;
use rayon::prelude::*;
use ruff_python_ast::visitor::{self, Visitor};
use ruff_python_ast::{Expr, Stmt};
use ruff_text_size::Ranged;

/// Visit every statement in the statement lists reachable from `body`,
/// descending only through compound-statement bodies (mirrors
/// `rebuild_script_search._iter_statements`: body/orelse/finalbody,
/// handlers, cases; never expressions).
fn walk_statements<'a>(body: &'a [Stmt], out: &mut impl FnMut(&'a Stmt)) {
    for stmt in body {
        out(stmt);
        match stmt {
            Stmt::FunctionDef(inner) => walk_statements(&inner.body, out),
            Stmt::ClassDef(inner) => walk_statements(&inner.body, out),
            Stmt::For(inner) => {
                walk_statements(&inner.body, out);
                walk_statements(&inner.orelse, out);
            }
            Stmt::While(inner) => {
                walk_statements(&inner.body, out);
                walk_statements(&inner.orelse, out);
            }
            Stmt::If(inner) => {
                walk_statements(&inner.body, out);
                for clause in &inner.elif_else_clauses {
                    walk_statements(&clause.body, out);
                }
            }
            Stmt::With(inner) => walk_statements(&inner.body, out),
            Stmt::Match(inner) => {
                for case in &inner.cases {
                    walk_statements(&case.body, out);
                }
            }
            Stmt::Try(inner) => {
                walk_statements(&inner.body, out);
                for handler in &inner.handlers {
                    let ruff_python_ast::ExceptHandler::ExceptHandler(h) = handler;
                    walk_statements(&h.body, out);
                }
                walk_statements(&inner.orelse, out);
                walk_statements(&inner.finalbody, out);
            }
            _ => {}
        }
    }
}

/// Raw docstring + top-level defs + dotted import candidates for one source
/// string. Returns `(parse_ok, docstring, defs, imports)`.
pub fn analyze_source(src: &str) -> (bool, Option<String>, Vec<String>, Vec<String>) {
    let parsed = match ruff_python_parser::parse_module(src) {
        Ok(p) => p,
        Err(_) => return (false, None, Vec::new(), Vec::new()),
    };
    let module = parsed.syntax();
    let body = &module.body;

    let docstring = body.first().and_then(|stmt| match stmt {
        Stmt::Expr(expr) => match expr.value.as_ref() {
            Expr::StringLiteral(s) => Some(s.value.to_str().to_string()),
            _ => None,
        },
        _ => None,
    });

    let mut defs: Vec<String> = Vec::new();
    for stmt in body.iter() {
        match stmt {
            Stmt::FunctionDef(f) => defs.push(f.name.to_string()),
            Stmt::ClassDef(c) => defs.push(c.name.to_string()),
            _ => {}
        }
    }

    let mut imports: Vec<String> = Vec::new();
    walk_statements(body, &mut |stmt| match stmt {
        Stmt::Import(imp) => {
            for alias in &imp.names {
                imports.push(alias.name.to_string());
            }
        }
        Stmt::ImportFrom(imp) => {
            if let (0, Some(module)) = (imp.level, &imp.module) {
                let m = module.to_string();
                for alias in &imp.names {
                    imports.push(format!("{m}.{}", alias.name));
                }
                imports.push(m);
            }
        }
        _ => {}
    });
    imports.sort();
    imports.dedup();

    (true, docstring, defs, imports)
}

type UnitRow = (bool, Option<String>, Vec<String>, Vec<String>);

fn analyze_path(path: &str) -> Option<UnitRow> {
    let bytes = std::fs::read(path).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    // Python's Path.read_text uses universal newlines; mirror it before parsing.
    let normalized = if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text.into_owned()
    };
    Some(analyze_source(&normalized))
}

/// `py_scan.parse_py_units(paths: list[str]) -> list[None | (parse_ok,
/// docstring, defs, imports)]`, preserving input order.
#[pyfunction]
fn parse_py_units(py: Python<'_>, paths: Vec<String>) -> PyResult<Vec<Option<UnitRow>>> {
    let out: Vec<Option<UnitRow>> =
        py.detach(|| paths.par_iter().map(|p| analyze_path(p)).collect());
    Ok(out)
}

/// `py_scan.analyze_py_source(src: str) -> (parse_ok, docstring, defs, imports)`.
#[pyfunction]
fn analyze_py_source(src: &str) -> UnitRow {
    analyze_source(src)
}

fn slash_path(path: &str, root: &str) -> String {
    match std::path::Path::new(path).strip_prefix(root) {
        Ok(rel) => rel.to_string_lossy().replace('\\', "/"),
        Err(_) => path.replace('\\', "/"),
    }
}

/// `py_scan.python_syntax_errors(paths: list[str], root: str) -> list[str]`.
///
/// Compiles each path with ruff_python_parser (the same parser `check_python_syntax`
/// uses as its oracle) and returns `"<rel>: <error>"` per failing file, in input order.
#[pyfunction]
fn python_syntax_errors(py: Python<'_>, paths: Vec<String>, root: String) -> PyResult<Vec<String>> {
    let out: Vec<Vec<String>> = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return Vec::new(),
                };
                let text = String::from_utf8_lossy(&bytes);
                match ruff_python_parser::parse_module(&text) {
                    Ok(_) => Vec::new(),
                    Err(err) => vec![format!("{}: {err}", slash_path(path, &root))],
                }
            })
            .collect()
    });
    Ok(out.into_iter().flatten().collect())
}

struct JsonLoadsVisitor {
    idents: Vec<String>,
    has_call: bool,
}

impl<'a> Visitor<'a> for JsonLoadsVisitor {
    fn visit_expr(&mut self, expr: &'a Expr) {
        match expr {
            Expr::Call(_) => self.has_call = true,
            Expr::Name(name) => self.idents.push(name.id.to_string()),
            Expr::Attribute(attr) => self.idents.push(attr.attr.to_string()),
            _ => {}
        }
        visitor::walk_expr(self, expr);
    }
}

fn line_of(src: &str, offset: usize) -> usize {
    src[..offset].bytes().filter(|&b| b == b'\n').count() + 1
}

/// `py_scan.embedding_decode_findings(paths, root, allowlist_prefixes)`.
///
/// Port of `static_checks._flag_json_loads_on_embedding_receivers` + the
/// per-file allowlist/read handling of `check_embedding_decode_chokepoint`.
/// Returns the exact failure strings in candidate-file order.
#[pyfunction]
fn embedding_decode_findings(
    py: Python<'_>,
    paths: Vec<String>,
    root: String,
    allowlist_prefixes: Vec<String>,
) -> PyResult<Vec<String>> {
    let out: Vec<Vec<String>> = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let mut findings: Vec<String> = Vec::new();
                let rel = slash_path(path, &root);
                if allowlist_prefixes.iter().any(|p| rel.starts_with(p)) {
                    return findings;
                }
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return findings,
                };
                let src = match String::from_utf8(bytes) {
                    Ok(s) => s,
                    Err(_) => return findings,
                };
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return findings,
                };
                for stmt in parsed.syntax().body.iter() {
                    let mut checker = EmbeddingChecker {
                        src: &src,
                        rel: &rel,
                        findings: &mut findings,
                    };
                    checker.visit_stmt(stmt);
                }
                findings
            })
            .collect()
    });
    let mut all: Vec<String> = Vec::new();
    for mut group in out {
        all.append(&mut group);
    }
    Ok(all)
}

struct EmbeddingChecker<'a> {
    src: &'a str,
    rel: &'a str,
    findings: &'a mut Vec<String>,
}

impl<'a> Visitor<'a> for EmbeddingChecker<'_> {
    fn visit_expr(&mut self, expr: &'a Expr) {
        if let Expr::Call(call) = expr {
            if let Expr::Attribute(func) = call.func.as_ref() {
                if func.attr.as_str() == "loads" {
                    if let Expr::Name(mod_name) = func.value.as_ref() {
                        if matches!(mod_name.id.as_str(), "json" | "jsonio") {
                            if let Some(arg) = call.arguments.args.first() {
                                let mut shape = JsonLoadsVisitor {
                                    idents: Vec::new(),
                                    has_call: false,
                                };
                                shape.visit_expr(arg);
                                if !shape.has_call
                                    && shape.idents.iter().any(|i| {
                                        let low = i.to_lowercase();
                                        low.contains("emb") || low.contains("vec")
                                    })
                                {
                                    let range = arg.range();
                                    let receiver =
                                        &self.src[range.start().to_usize()..range.end().to_usize()];
                                    let lineno = line_of(self.src, range.start().to_usize());
                                    self.findings.push(format!(
                                        "{}:{}: json/jsonio.loads({}) on an emb/vec receiver — decode via helpers.core.vec_codec.load_vec (BLOB-tolerant)",
                                        self.rel, lineno, receiver
                                    ));
                                }
                            }
                        }
                    }
                }
            }
        }
        visitor::walk_expr(self, expr);
    }
}

struct SortVisitor<'a> {
    src: &'a str,
    rel: &'a str,
    findings: &'a mut Vec<String>,
}

impl<'a> SortVisitor<'_> {
    fn check_call(&mut self, call: &'a ruff_python_ast::ExprCall) {
        let is_sorted = match call.func.as_ref() {
            Expr::Name(name) => name.id.as_str() == "sorted",
            Expr::Attribute(attr) => attr.attr.as_str() == "sorted",
            _ => false,
        };
        if !is_sorted {
            return;
        }
        let Some(first) = call.arguments.args.first() else {
            return;
        };
        let Expr::Call(items_call) = first else {
            return;
        };
        let is_items = matches!(
            items_call.func.as_ref(),
            Expr::Attribute(attr) if attr.attr.as_str() == "items"
        ) && items_call.arguments.args.is_empty()
            && items_call.arguments.keywords.is_empty();
        if !is_items {
            return;
        }
        let Some(key_kw) = call
            .arguments
            .keywords
            .iter()
            .find(|kw| kw.arg.as_ref().is_some_and(|a| a.as_str() == "key"))
        else {
            return;
        };
        let Expr::Lambda(lambda) = &key_kw.value else {
            return;
        };
        let body = lambda.body.as_ref();
        let lineno = line_of(self.src, call.range().start().to_usize());
        match body {
            Expr::UnaryOp(op) if matches!(op.op, ruff_python_ast::UnaryOp::USub) => {
                self.findings.push(format!(
                    "{}:{}: sorted(<dict>.items(), key=…) with a bare negated field ties render in PYTHONHASHSEED order — add a name tiebreak: key=lambda kv: (-kv[1], kv[0])",
                    self.rel, lineno
                ));
            }
            Expr::Tuple(_) => {}
            Expr::Subscript(sub) if is_zero_constant(sub.slice.as_ref()) => {}
            _ => {
                let descending = call.arguments.keywords.iter().any(|kw| {
                    kw.arg.as_ref().is_some_and(|a| a.as_str() == "reverse")
                        && reverse_literal_is_true(&kw.value)
                });
                let hint = if descending {
                    "key=lambda kv: (-kv[1], kv[0])"
                } else {
                    "key=lambda kv: (kv[1], kv[0])"
                };
                self.findings.push(format!(
                    "{}:{}: sorted(<dict>.items(), key=…) with a single value field ({}) ties render in PYTHONHASHSEED order — add a name tiebreak: {}",
                    self.rel,
                    lineno,
                    if descending { "descending" } else { "ascending" },
                    hint
                ));
            }
        }
    }
}

fn is_zero_constant(expr: &Expr) -> bool {
    match expr {
        Expr::NumberLiteral(n) => match &n.value {
            ruff_python_ast::Number::Int(i) => i.to_string() == "0",
            _ => false,
        },
        Expr::BooleanLiteral(b) => !b.value, // Python: False == 0
        _ => false,
    }
}

/// Mirror `getattr(kw.value, "value", True) is True`: True literal yes,
/// other literals no, non-literals default True.
fn reverse_literal_is_true(expr: &Expr) -> bool {
    match expr {
        Expr::BooleanLiteral(b) => b.value,
        Expr::NumberLiteral(_)
        | Expr::StringLiteral(_)
        | Expr::BytesLiteral(_)
        | Expr::EllipsisLiteral(_)
        | Expr::NoneLiteral(_) => false,
        _ => true,
    }
}

impl<'a> Visitor<'a> for SortVisitor<'_> {
    fn visit_expr(&mut self, expr: &'a Expr) {
        if let Expr::Call(call) = expr {
            self.check_call(call);
        }
        visitor::walk_expr(self, expr);
    }
}

/// `py_scan.bare_negated_sort_findings(paths, root) -> list[str]`.
///
/// Port of `static_checks.check_bare_negated_sort_keys` (same messages,
/// source order per file, candidate-file order preserved).
#[pyfunction]
fn bare_negated_sort_findings(
    py: Python<'_>,
    paths: Vec<String>,
    root: String,
) -> PyResult<Vec<String>> {
    let out: Vec<Vec<String>> = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let mut findings: Vec<String> = Vec::new();
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return findings,
                };
                let src = String::from_utf8_lossy(&bytes);
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return findings,
                };
                let rel = slash_path(path, &root);
                for stmt in parsed.syntax().body.iter() {
                    let mut v = SortVisitor {
                        src: &src,
                        rel: &rel,
                        findings: &mut findings,
                    };
                    v.visit_stmt(stmt);
                }
                findings
            })
            .collect()
    });
    let mut all = Vec::new();
    for mut group in out {
        all.append(&mut group);
    }
    Ok(all)
}

struct DuckdbCollector<'a> {
    src: &'a str,
    mod_aliases: std::collections::HashSet<String>,
    fn_aliases: std::collections::HashSet<String>,
    cap_vars: Vec<(String, usize)>,
}

fn expr_func_name(expr: &Expr) -> Option<&str> {
    match expr {
        Expr::Name(name) => Some(name.id.as_str()),
        Expr::Attribute(attr) => Some(attr.attr.as_str()),
        _ => None,
    }
}

fn is_cap_helper(name: &str) -> bool {
    matches!(name, "memory_cap_config" | "connect_kwargs")
}

impl<'a> Visitor<'a> for DuckdbCollector<'_> {
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::Import(imp) => {
                for alias in &imp.names {
                    if alias.name.as_str() == "duckdb" {
                        let name = match &alias.asname {
                            Some(a) => a.to_string(),
                            None => alias.name.to_string(),
                        };
                        self.mod_aliases.insert(name);
                    }
                }
            }
            Stmt::ImportFrom(imp) => {
                if imp.module.as_ref().is_some_and(|m| m.as_str() == "duckdb") {
                    for alias in &imp.names {
                        if alias.name.as_str() == "connect" {
                            let name = match &alias.asname {
                                Some(a) => a.to_string(),
                                None => alias.name.to_string(),
                            };
                            self.fn_aliases.insert(name);
                        }
                    }
                }
            }
            Stmt::Assign(assign) => {
                if let Expr::Call(call) = assign.value.as_ref() {
                    if expr_func_name(call.func.as_ref()).is_some_and(is_cap_helper) {
                        let line = line_of(self.src, assign.range().start().to_usize());
                        for target in &assign.targets {
                            if let Expr::Name(name) = target {
                                self.cap_vars.push((name.id.to_string(), line));
                            }
                        }
                    }
                }
            }
            _ => {}
        }
        visitor::walk_stmt(self, stmt);
    }
}

struct CapSubcallFinder<'a> {
    root: &'a Expr,
    found: bool,
}

impl<'a> Visitor<'a> for CapSubcallFinder<'_> {
    fn visit_expr(&mut self, expr: &'a Expr) {
        if self.found {
            return;
        }
        if let Expr::Call(call) = expr {
            if !std::ptr::eq(expr, self.root)
                && expr_func_name(call.func.as_ref()).is_some_and(is_cap_helper)
            {
                self.found = true;
                return;
            }
        }
        visitor::walk_expr(self, expr);
    }
}

fn inline_cap_literal(call: &ruff_python_ast::ExprCall) -> Option<&str> {
    for kw in &call.arguments.keywords {
        if kw.arg.as_ref().map(|a| a.as_str()) != Some("config") {
            continue;
        }
        let Expr::Dict(dict) = &kw.value else {
            continue;
        };
        for item in &dict.items {
            let Some(Expr::StringLiteral(key)) = item.key.as_ref() else {
                continue;
            };
            if key.value.to_str() != "memory_limit" {
                continue;
            }
            if let Expr::StringLiteral(value) = &item.value {
                return Some(value.value.to_str());
            }
        }
    }
    None
}

struct DuckdbCallChecker<'a> {
    src: &'a str,
    limit: &'a str,
    mod_aliases: &'a std::collections::HashSet<String>,
    fn_aliases: &'a std::collections::HashSet<String>,
    cap_vars: &'a [(String, usize)],
    hits: Vec<usize>,
}

impl<'a> DuckdbCallChecker<'a> {
    fn check(&mut self, expr: &'a Expr, call: &'a ruff_python_ast::ExprCall) {
        let func = call.func.as_ref();
        let is_target = match func {
            Expr::Attribute(attr) => {
                attr.attr.as_str() == "connect"
                    && matches!(
                        attr.value.as_ref(),
                        Expr::Name(name) if self.mod_aliases.contains(name.id.as_str())
                    )
            }
            Expr::Name(name) => self.fn_aliases.contains(name.id.as_str()),
            _ => false,
        };
        if !is_target {
            return;
        }
        let mut finder = CapSubcallFinder {
            root: expr,
            found: false,
        };
        finder.visit_expr(expr);
        let mut capped = finder.found;
        let lineno = line_of(self.src, call.range().start().to_usize());
        if !capped {
            capped = call.arguments.keywords.iter().any(|kw| {
                kw.arg.is_none()
                    && matches!(
                        &kw.value,
                        Expr::Name(name) if self.cap_vars.iter().any(|(n, line)| n == name.id.as_str() && *line <= lineno)
                    )
            });
        }
        if !capped {
            capped = inline_cap_literal(call) == Some(self.limit);
        }
        if !capped {
            self.hits.push(lineno);
        }
    }
}

impl<'a> Visitor<'a> for DuckdbCallChecker<'a> {
    fn visit_expr(&mut self, expr: &'a Expr) {
        if let Expr::Call(call) = expr {
            self.check(expr, call);
        }
        visitor::walk_expr(self, expr);
    }
}

/// `py_scan.duckdb_cap_violations(paths, root, limit, allowlist) -> list[str]`.
///
/// Port of `static_checks._duckdb_cap_file_violations` over a candidate file
/// list; returns `"<rel>:<line>"` in file order and source-line order within
/// each file (duplicates preserved), skipping allowlisted rel paths.
#[pyfunction]
fn duckdb_cap_violations(
    py: Python<'_>,
    paths: Vec<String>,
    root: String,
    limit: String,
    allowlist: Vec<String>,
) -> PyResult<Vec<String>> {
    let out: Vec<Vec<String>> = py.detach(|| {
        paths
            .iter()
            .map(|path| {
                let rel = slash_path(path, &root);
                if allowlist.iter().any(|a| a == &rel) {
                    return Vec::new();
                }
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return Vec::new(),
                };
                let src = match String::from_utf8(bytes) {
                    Ok(s) => s,
                    Err(_) => return Vec::new(),
                };
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return Vec::new(),
                };
                let mut collector = DuckdbCollector {
                    src: &src,
                    mod_aliases: std::collections::HashSet::new(),
                    fn_aliases: std::collections::HashSet::new(),
                    cap_vars: Vec::new(),
                };
                for stmt in parsed.syntax().body.iter() {
                    collector.visit_stmt(stmt);
                }
                let mut checker = DuckdbCallChecker {
                    src: &src,
                    limit: &limit,
                    mod_aliases: &collector.mod_aliases,
                    fn_aliases: &collector.fn_aliases,
                    cap_vars: &collector.cap_vars,
                    hits: Vec::new(),
                };
                for stmt in parsed.syntax().body.iter() {
                    checker.visit_stmt(stmt);
                }
                // Python keeps duplicate line entries (sorted(file_hits));
                // duplicates only arise from two uncapped calls on one line.
                checker.hits.sort_unstable();
                checker
                    .hits
                    .into_iter()
                    .map(|l| format!("{rel}:{l}"))
                    .collect()
            })
            .collect()
    });
    let mut all = Vec::new();
    for mut group in out {
        all.append(&mut group);
    }
    Ok(all)
}

struct ZstdVisitor<'a> {
    src: &'a str,
    rel: &'a str,
    fn_ranges: &'a [(usize, usize, String)],
    doc_lines: &'a std::collections::HashSet<usize>,
    findings: &'a mut Vec<(String, String)>,
}

impl ZstdVisitor<'_> {
    fn fn_of(&self, offset: usize) -> String {
        let mut best: Option<(usize, &str)> = None;
        for (start, end, name) in self.fn_ranges {
            if *start <= offset && offset < *end && best.is_none_or(|(s, _)| *start > s) {
                best = Some((*start, name.as_str()));
            }
        }
        best.map(|(_, n)| n.to_string())
            .unwrap_or_else(|| "<module>".to_string())
    }

    fn push(&mut self, offset: usize, desc: &str) {
        let key = format!("{}:{}", self.rel, self.fn_of(offset));
        self.findings.push((key, desc.to_string()));
    }
}

impl<'a> Visitor<'a> for ZstdVisitor<'_> {
    fn visit_expr(&mut self, expr: &'a Expr) {
        match expr {
            Expr::StringLiteral(s) => {
                let line = line_of(self.src, expr.range().start().to_usize());
                if !self.doc_lines.contains(&line) {
                    let text = s.value.to_str().to_uppercase();
                    if text.contains("COPY") && text.contains("PARQUET") && !text.contains("ZSTD") {
                        self.push(
                            expr.range().start().to_usize(),
                            "DuckDB COPY ... TO '*.parquet' without COMPRESSION ZSTD",
                        );
                    }
                }
            }
            Expr::FString(f) => {
                let mut text = String::new();
                for lit in f.value.literals() {
                    text.push_str(lit.value.as_ref());
                }
                for el in f.value.elements() {
                    if let ruff_python_ast::InterpolatedStringElement::Literal(lit) = el {
                        text.push_str(lit.value.as_ref());
                    }
                }
                let upper = text.to_uppercase();
                if upper.contains("COPY") && upper.contains("PARQUET") && !upper.contains("ZSTD") {
                    self.push(
                        expr.range().start().to_usize(),
                        "DuckDB COPY ... TO '*.parquet' without COMPRESSION ZSTD",
                    );
                }
            }
            Expr::Call(call) => {
                let name = match call.func.as_ref() {
                    Expr::Attribute(attr) => Some(attr.attr.as_str()),
                    Expr::Name(name) => Some(name.id.as_str()),
                    _ => None,
                };
                if matches!(name, Some("write_table" | "to_parquet")) {
                    let has_zstd = call.arguments.keywords.iter().any(|kw| {
                        kw.arg.as_ref().is_some_and(|a| a.as_str() == "compression")
                            && matches!(
                                &kw.value,
                                Expr::StringLiteral(s)
                                    if s.value.to_str().eq_ignore_ascii_case("zstd")
                            )
                    });
                    if !has_zstd {
                        self.push(
                            expr.range().start().to_usize(),
                            "parquet write without compression='zstd'",
                        );
                    }
                }
            }
            _ => {}
        }
        visitor::walk_expr(self, expr);
    }
}

fn is_constant_expr(expr: &Expr) -> bool {
    matches!(
        expr,
        Expr::StringLiteral(_)
            | Expr::BytesLiteral(_)
            | Expr::NumberLiteral(_)
            | Expr::BooleanLiteral(_)
            | Expr::NoneLiteral(_)
            | Expr::EllipsisLiteral(_)
    )
}

fn leading_constant_line(body: &[Stmt], src: &str) -> Option<usize> {
    match body.first() {
        Some(Stmt::Expr(expr)) if is_constant_expr(&expr.value) => {
            Some(line_of(src, expr.value.range().start().to_usize()))
        }
        _ => None,
    }
}

struct ScopeCollector<'a> {
    src: &'a str,
    fn_ranges: Vec<(usize, usize, String)>,
    doc_lines: std::collections::HashSet<usize>,
}

impl<'a> Visitor<'a> for ScopeCollector<'_> {
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(f) => {
                self.fn_ranges.push((
                    f.range.start().to_usize(),
                    f.range.end().to_usize(),
                    f.name.to_string(),
                ));
                if let Some(line) = leading_constant_line(&f.body, self.src) {
                    self.doc_lines.insert(line);
                }
            }
            Stmt::ClassDef(c) => {
                if let Some(line) = leading_constant_line(&c.body, self.src) {
                    self.doc_lines.insert(line);
                }
            }
            _ => {}
        }
        visitor::walk_stmt(self, stmt);
    }
}

/// `py_scan.scan_zstd_findings(paths, rels) -> list[(site_key, description)]`.
///
/// Port of `data_format_checks.scan_zstd_violations`'s per-file scan. The
/// caller supplies `rels` so its monkeypatchable `_rel` remains authoritative.
/// Returns findings in scan order; the caller applies `setdefault`.
#[pyfunction]
fn scan_zstd_findings(
    py: Python<'_>,
    paths: Vec<String>,
    rels: Vec<String>,
) -> PyResult<Vec<(String, String)>> {
    if paths.len() != rels.len() {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "paths and rels must have the same length",
        ));
    }
    let per_file: Vec<Vec<(String, String)>> = py.detach(|| {
        paths
            .par_iter()
            .zip(rels.par_iter())
            .map(|(path, rel)| {
                let mut findings: Vec<(String, String)> = Vec::new();
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return findings,
                };
                let src = match String::from_utf8(bytes) {
                    Ok(s) => s,
                    Err(_) => return findings,
                };
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return findings,
                };
                let mut docs = std::collections::HashSet::new();
                if let Some(line) = leading_constant_line(parsed.syntax().body.as_ref(), &src) {
                    docs.insert(line);
                }
                let mut collector = ScopeCollector {
                    src: &src,
                    fn_ranges: Vec::new(),
                    doc_lines: docs,
                };
                for stmt in parsed.syntax().body.iter() {
                    collector.visit_stmt(stmt);
                }
                let mut visitor = ZstdVisitor {
                    src: &src,
                    rel,
                    fn_ranges: &collector.fn_ranges,
                    doc_lines: &collector.doc_lines,
                    findings: &mut findings,
                };
                for stmt in parsed.syntax().body.iter() {
                    visitor.visit_stmt(stmt);
                }
                findings
            })
            .collect()
    });
    let mut all = Vec::new();
    for mut group in per_file {
        all.append(&mut group);
    }
    Ok(all)
}

struct LoopHit {
    lineno: usize,
    free: String,
}

fn all_store_names(node: &Stmt) -> std::collections::HashSet<String> {
    struct StoreCollector(std::collections::HashSet<String>);
    impl<'a> Visitor<'a> for StoreCollector {
        fn visit_expr(&mut self, expr: &'a Expr) {
            if let Expr::Name(n) = expr {
                if matches!(n.ctx, ruff_python_ast::ExprContext::Store) {
                    self.0.insert(n.id.to_string());
                }
            }
            visitor::walk_expr(self, expr);
        }
    }
    let mut c = StoreCollector(std::collections::HashSet::new());
    c.visit_stmt(node);
    c.0
}

fn all_name_reads(expr: &Expr) -> std::collections::HashSet<String> {
    struct NameCollector(std::collections::HashSet<String>);
    impl<'a> Visitor<'a> for NameCollector {
        fn visit_expr(&mut self, node: &'a Expr) {
            if let Expr::Name(n) = node {
                self.0.insert(n.id.to_string());
            }
            visitor::walk_expr(self, node);
        }
    }
    let mut c = NameCollector(std::collections::HashSet::new());
    c.visit_expr(expr);
    c.0
}

fn for_target_names(f: &ruff_python_ast::StmtFor) -> std::collections::HashSet<String> {
    struct TargetCollector(std::collections::HashSet<String>);
    impl<'a> Visitor<'a> for TargetCollector {
        fn visit_expr(&mut self, expr: &'a Expr) {
            if let Expr::Name(n) = expr {
                self.0.insert(n.id.to_string());
            }
            visitor::walk_expr(self, expr);
        }
    }
    let mut c = TargetCollector(std::collections::HashSet::new());
    c.visit_expr(&f.target);
    c.0
}

fn is_loop_invariant_call(call: &ruff_python_ast::ExprCall) -> bool {
    match call.func.as_ref() {
        Expr::Name(n) => matches!(n.id.as_str(), "set" | "frozenset"),
        Expr::Attribute(a) => {
            a.attr.as_str() == "split"
                || (a.attr.as_str() == "compile"
                    && matches!(a.value.as_ref(), Expr::Name(n) if n.id.as_str() == "re"))
        }
        _ => false,
    }
}

fn call_operand_names(call: &ruff_python_ast::ExprCall) -> std::collections::HashSet<String> {
    let mut names = std::collections::HashSet::new();
    for arg in &call.arguments.args {
        names.extend(all_name_reads(arg));
    }
    for kw in &call.arguments.keywords {
        names.extend(all_name_reads(&kw.value));
    }
    let skip_receiver = match call.func.as_ref() {
        Expr::Attribute(a) => {
            a.attr.as_str() == "compile"
                && matches!(a.value.as_ref(), Expr::Name(n) if n.id.as_str() == "re")
        }
        _ => false,
    };
    // For Name-callable forms (`set(...)`, `frozenset(...)`) the callable is a
    // namespace, not data — Python's _call_operand_names only appends the
    // receiver for Attribute calls (`x.split()`, `re.compile(...)`).
    if matches!(call.func.as_ref(), Expr::Attribute(_)) && !skip_receiver {
        names.extend(all_name_reads(call.func.as_ref()));
    }
    names
}

struct LoopBodyScanner<'a, 'b> {
    bound: &'b std::collections::HashSet<String>,
    hits: &'a mut Vec<LoopHit>,
    src: &'a str,
}

impl<'a, 'b> Visitor<'a> for LoopBodyScanner<'a, 'b> {
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(_) | Stmt::ClassDef(_) | Stmt::TypeAlias(_) | Stmt::Match(_) => {}
            Stmt::For(f) => {
                let mut inner = self.bound.clone();
                for s in &f.body {
                    inner.extend(all_store_names(s));
                }
                inner.extend(for_target_names(f));
                let mut sub = LoopBodyScanner {
                    bound: &inner,
                    hits: self.hits,
                    src: self.src,
                };
                for s in &f.body {
                    sub.visit_stmt(s);
                }
            }
            _ => visitor::walk_stmt(self, stmt),
        }
    }

    fn visit_expr(&mut self, expr: &'a Expr) {
        if matches!(expr, Expr::Lambda(_)) {
            return;
        }
        if let Expr::Call(call) = expr {
            if is_loop_invariant_call(call) {
                let operands = call_operand_names(call);
                if !operands.is_empty() && operands.is_disjoint(self.bound) {
                    let mut sorted: Vec<String> = operands.into_iter().collect();
                    sorted.sort();
                    self.hits.push(LoopHit {
                        lineno: line_of(self.src, call.range().start().to_usize()),
                        free: sorted.join(", "),
                    });
                }
            }
        }
        visitor::walk_expr(self, expr);
    }
}

fn scan_loop_body(
    items: &[Stmt],
    bound: &std::collections::HashSet<String>,
    hits: &mut Vec<LoopHit>,
    src: &str,
) {
    let mut scanner = LoopBodyScanner { bound, hits, src };
    for node in items {
        scanner.visit_stmt(node);
    }
}

fn scan_scope(items: &[Stmt], hits: &mut Vec<LoopHit>, src: &str) {
    for node in items {
        match node {
            Stmt::FunctionDef(f) => scan_scope(&f.body, hits, src),
            Stmt::For(f) => {
                let mut bound = std::collections::HashSet::new();
                for s in &f.body {
                    bound.extend(all_store_names(s));
                }
                bound.extend(for_target_names(f));
                scan_loop_body(&f.body, &bound, hits, src);
            }
            Stmt::ClassDef(c) => scan_scope(&c.body, hits, src),
            Stmt::If(f) => {
                scan_scope(&f.body, hits, src);
                for clause in &f.elif_else_clauses {
                    scan_scope(&clause.body, hits, src);
                }
            }
            Stmt::While(f) => {
                scan_scope(&f.body, hits, src);
                scan_scope(&f.orelse, hits, src);
            }
            Stmt::With(f) => scan_scope(&f.body, hits, src),
            Stmt::Try(f) => {
                scan_scope(&f.body, hits, src);
                for h in &f.handlers {
                    let ruff_python_ast::ExceptHandler::ExceptHandler(h) = h;
                    scan_scope(&h.body, hits, src);
                }
                scan_scope(&f.orelse, hits, src);
                scan_scope(&f.finalbody, hits, src);
            }
            Stmt::Match(f) => {
                for case in &f.cases {
                    scan_scope(&case.body, hits, src);
                }
            }
            _ => {}
        }
    }
}

/// `py_scan.loop_invariant_findings(paths, root) -> list[str]`.
///
/// Port of `static_checks.check_loop_invariant_recomputation` (advisory).
#[pyfunction]
fn loop_invariant_findings(
    py: Python<'_>,
    paths: Vec<String>,
    root: String,
) -> PyResult<Vec<String>> {
    let per_file: Vec<Vec<String>> = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let mut out: Vec<String> = Vec::new();
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return out,
                };
                let src = String::from_utf8_lossy(&bytes);
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return out,
                };
                let mut hits = Vec::new();
                scan_scope(parsed.syntax().body.as_ref(), &mut hits, &src);
                let rel = slash_path(path, &root);
                let mut seen: std::collections::HashSet<(usize, String)> =
                    std::collections::HashSet::new();
                for h in hits {
                    if seen.insert((h.lineno, h.free.clone())) {
                        out.push(format!(
                            "{rel}:{}: loop-invariant recompute (set()/split()/re.compile() on {}) inside a for-loop",
                            h.lineno, h.free
                        ));
                    }
                }
                out
            })
            .collect()
    });
    let mut all = Vec::new();
    for mut group in per_file {
        all.append(&mut group);
    }
    Ok(all)
}

fn has_noqa_directive(line: &str) -> bool {
    let bytes = line.as_bytes();
    for i in 0..bytes.len() {
        if bytes[i] != b'#' {
            continue;
        }
        let mut j = i + 1;
        while j < bytes.len() && bytes[j].is_ascii_whitespace() {
            j += 1;
        }
        if line[j..].starts_with("noqa") {
            let after = j + 4;
            if !line[after..]
                .chars()
                .next()
                .is_some_and(|c| c.is_alphanumeric() || c == '_')
            {
                return true;
            }
        }
    }
    false
}

fn sql_exec_method(func: &Expr) -> Option<&'static str> {
    let name = match func {
        Expr::Name(n) => n.id.as_str(),
        Expr::Attribute(a) => a.attr.as_str(),
        _ => return None,
    };
    match name {
        "execute" => Some("execute"),
        "executemany" => Some("executemany"),
        "executescript" => Some("executescript"),
        _ => None,
    }
}

/// `py_scan.sql_literal_noqa_findings(paths, rels) -> list[str]`.
///
/// Port of `static_checks._sql_literal_noqa_findings` + `_noqa_inside_string_tokens`.
#[pyfunction]
fn sql_literal_noqa_findings(
    py: Python<'_>,
    paths: Vec<String>,
    rels: Vec<String>,
) -> PyResult<Vec<String>> {
    if paths.len() != rels.len() {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "paths and rels must have the same length",
        ));
    }
    let per_file: Vec<Vec<String>> = py.detach(|| {
        paths
            .par_iter()
            .zip(rels.par_iter())
            .map(|(path, rel)| {
                let mut findings: Vec<String> = Vec::new();
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return findings,
                };
                let src = String::from_utf8_lossy(&bytes);
                if !src.contains("noqa") || !src.contains('(') {
                    return findings;
                }
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return findings,
                };
                let tokens: Vec<_> = parsed
                    .tokens()
                    .iter()
                    .filter(|t| {
                        matches!(
                            t.kind(),
                            ruff_python_ast::token::TokenKind::String
                                | ruff_python_ast::token::TokenKind::FStringMiddle
                                | ruff_python_ast::token::TokenKind::TStringMiddle
                        )
                    })
                    .collect();
                struct CallVisitor<'a, 'b> {
                    src: &'a str,
                    rel: &'a str,
                    tokens: &'a [&'a ruff_python_ast::token::Token],
                    findings: &'a mut Vec<String>,
                    _marker: std::marker::PhantomData<&'b ()>,
                }
                impl<'a> Visitor<'a> for CallVisitor<'a, '_> {
                    fn visit_expr(&mut self, expr: &'a Expr) {
                        if let Expr::Call(call) = expr {
                            if let Some(method) = sql_exec_method(call.func.as_ref()) {
                                let args: Vec<&Expr> = call
                                    .arguments
                                    .args
                                    .iter()
                                    .chain(call.arguments.keywords.iter().map(|kw| &kw.value))
                                    .collect();
                                for arg in args {
                                    let range = arg.range();
                                    let lo = range.start().to_usize();
                                    let hi = range.end().to_usize();
                                    for tok in self.tokens {
                                        let start = tok.start().to_usize();
                                        let end = tok.end().to_usize();
                                        if start < lo || end > hi {
                                            continue;
                                        }
                                        let text = &self.src[start..end];
                                        if !text.contains("# noqa") {
                                            continue;
                                        }
                                        let first_line = line_of(self.src, start);
                                        for (off, line) in text.split('\n').enumerate() {
                                            if has_noqa_directive(line) {
                                                self.findings.push(format!(
                                                    "{}:{}: `# noqa` inside a string literal passed to {}() — it becomes query text (SQL engines reject it), not a suppression; move it after the closing quotes",
                                                    self.rel,
                                                    first_line + off,
                                                    method
                                                ));
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        visitor::walk_expr(self, expr);
                    }
                }
                let mut visitor = CallVisitor {
                    src: &src,
                    rel,
                    tokens: &tokens,
                    findings: &mut findings,
                    _marker: std::marker::PhantomData,
                };
                for stmt in parsed.syntax().body.iter() {
                    visitor.visit_stmt(stmt);
                }
                findings
            })
            .collect()
    });
    let mut all = Vec::new();
    for mut group in per_file {
        all.append(&mut group);
    }
    Ok(all)
}

/// `py_scan.sql_string_literals(paths) -> list[list[(value, lineno)]]`.
///
/// Port of `static_checks._sql_string_literals`: str literal constants in
/// source order, docstrings excluded, with 1-based starting line numbers.
#[pyfunction]
fn sql_string_literals(py: Python<'_>, paths: Vec<String>) -> PyResult<Vec<Vec<(String, usize)>>> {
    let per_file: Vec<Vec<(String, usize)>> = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let mut out: Vec<(String, usize)> = Vec::new();
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return out,
                };
                let src = String::from_utf8_lossy(&bytes);
                let parsed = match ruff_python_parser::parse_module(&src) {
                    Ok(p) => p,
                    Err(_) => return out,
                };
                let mut doc_lines = std::collections::HashSet::new();
                if let Some(line) =
                    leading_constant_line(parsed.syntax().body.as_ref(), &src)
                {
                    doc_lines.insert(line);
                }
                let mut collector = ScopeCollector {
                    src: &src,
                    fn_ranges: Vec::new(),
                    doc_lines,
                };
                for stmt in parsed.syntax().body.iter() {
                    collector.visit_stmt(stmt);
                }
                struct LiteralVisitor<'a> {
                    src: &'a str,
                    doc_lines: &'a std::collections::HashSet<usize>,
                    out: &'a mut Vec<(String, usize)>,
                }
                impl<'a> Visitor<'a> for LiteralVisitor<'_> {
                    fn visit_expr(&mut self, expr: &'a Expr) {
                        match expr {
                            Expr::StringLiteral(s) => {
                                let line = line_of(self.src, expr.range().start().to_usize());
                                if !self.doc_lines.contains(&line) {
                                    self.out.push((s.value.to_str().to_string(), line));
                                }
                            }
                            Expr::FString(f) => {
                                for part in f.value.iter() {
                                    match part {
                                        ruff_python_ast::FStringPartRef::Literal(s) => {
                                            let line = line_of(
                                                self.src,
                                                s.range.start().to_usize(),
                                            );
                                            if !self.doc_lines.contains(&line) {
                                                self.out
                                                    .push((s.value.to_string(), line));
                                            }
                                        }
                                        ruff_python_ast::FStringPartRef::FString(fs) => {
                                            for el in &fs.elements {
                                                if let ruff_python_ast::InterpolatedStringElement::Literal(
                                                    lit,
                                                ) = el
                                                {
                                                    let line = line_of(
                                                        self.src,
                                                        lit.range.start().to_usize(),
                                                    );
                                                    if !self.doc_lines.contains(&line) {
                                                        self.out.push((
                                                            lit.value.to_string(),
                                                            line,
                                                        ));
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            _ => {}
                        }
                        visitor::walk_expr(self, expr);
                    }
                }
                let mut visitor = LiteralVisitor {
                    src: &src,
                    doc_lines: &collector.doc_lines,
                    out: &mut out,
                };
                for stmt in parsed.syntax().body.iter() {
                    visitor.visit_stmt(stmt);
                }
                out
            })
            .collect()
    });
    Ok(per_file)
}

fn has_residue_candidate(src: &str) -> bool {
    use regex::Regex;
    use std::sync::LazyLock;
    static DEFECT_RES: LazyLock<[Regex; 3]> = LazyLock::new(|| {
        [
            Regex::new(r"(?i)\b(?:min|max)\s*\([^()]*,[^()]*\)").unwrap(),
            Regex::new(r"(?i)\bIS\s+NOT\s+(?:\?|:\w+|\$\d+)").unwrap(),
            Regex::new(r"(?i)defer_foreign_keys").unwrap(),
        ]
    });
    static FRAGMENT_RE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)(?:min|max|IS\s+NOT|defer_)").unwrap());
    if DEFECT_RES.iter().any(|rx| rx.is_match(src)) {
        return true;
    }
    let parsed = match ruff_python_parser::parse_module(src) {
        Ok(p) => p,
        Err(_) => return true,
    };
    let mut pending = String::new();
    let mut f_stack: Vec<String> = Vec::new();
    for tok in parsed.tokens().iter() {
        let kind = tok.kind();
        let is_piece = matches!(
            kind,
            ruff_python_ast::token::TokenKind::String
                | ruff_python_ast::token::TokenKind::FStringMiddle
                | ruff_python_ast::token::TokenKind::TStringMiddle
                | ruff_python_ast::token::TokenKind::FStringStart
                | ruff_python_ast::token::TokenKind::FStringEnd
                | ruff_python_ast::token::TokenKind::TStringStart
                | ruff_python_ast::token::TokenKind::TStringEnd
        );
        if !is_piece {
            // Python's _RUN_FILLER_TOKENS: NL, COMMENT, INDENT, DEDENT
            if !matches!(
                kind,
                ruff_python_ast::token::TokenKind::NonLogicalNewline
                    | ruff_python_ast::token::TokenKind::Comment
                    | ruff_python_ast::token::TokenKind::Indent
                    | ruff_python_ast::token::TokenKind::Dedent
            ) {
                pending.clear();
            }
            continue;
        }
        let text = &src[tok.start().to_usize()..tok.end().to_usize()];
        let piece: Option<String> = match kind {
            ruff_python_ast::token::TokenKind::FStringStart
            | ruff_python_ast::token::TokenKind::TStringStart
            | ruff_python_ast::token::TokenKind::FStringEnd
            | ruff_python_ast::token::TokenKind::TStringEnd => Some(String::new()),
            ruff_python_ast::token::TokenKind::String => decode_string_token(text),
            _ => decode_fstring_middle(text, f_stack.last().map_or("", |s| s.as_str())),
        };
        if matches!(
            kind,
            ruff_python_ast::token::TokenKind::FStringStart
                | ruff_python_ast::token::TokenKind::TStringStart
        ) {
            let prefix_len = text.len()
                - text
                    .trim_start_matches(|c: char| c.is_ascii_alphabetic())
                    .len();
            f_stack.push(text[..prefix_len].to_ascii_lowercase());
        } else if matches!(
            kind,
            ruff_python_ast::token::TokenKind::FStringEnd
                | ruff_python_ast::token::TokenKind::TStringEnd
        ) {
            f_stack.pop();
        }
        let Some(piece) = piece else {
            return true; // unmodelled shape: ast.parse stays the authority
        };
        pending.push_str(&piece);
        if FRAGMENT_RE.is_match(&pending) && DEFECT_RES.iter().any(|rx| rx.is_match(&pending)) {
            return true;
        }
    }
    false
}

fn decode_simple_escapes(body: &str) -> Option<String> {
    let mut out = String::with_capacity(body.len());
    let mut chars = body.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next()? {
            '\\' => out.push('\\'),
            '\'' => out.push('\''),
            '"' => out.push('"'),
            'a' => out.push('\x07'),
            'b' => out.push('\x08'),
            'f' => out.push('\x0c'),
            'n' => out.push('\n'),
            'r' => out.push('\r'),
            't' => out.push('\t'),
            'v' => out.push('\x0b'),
            '\n' => {}
            'x' => {
                let hex: String = chars.by_ref().take(2).collect();
                out.push(char::from_u32(u32::from_str_radix(&hex, 16).ok()?)?);
            }
            'u' => {
                let hex: String = chars.by_ref().take(4).collect();
                out.push(char::from_u32(u32::from_str_radix(&hex, 16).ok()?)?);
            }
            'U' => {
                let hex: String = chars.by_ref().take(8).collect();
                out.push(char::from_u32(u32::from_str_radix(&hex, 16).ok()?)?);
            }
            '0'..='7' => {
                let mut oct = String::from("");
                for _ in 0..3 {
                    if chars.peek().is_some_and(|c| ('0'..='7').contains(c)) {
                        oct.push(chars.next().unwrap());
                    } else {
                        break;
                    }
                }
                out.push(char::from_u32(u32::from_str_radix(&oct, 8).ok()?)?);
            }
            'N' => return None, // Unicode name lookup: conservatively a candidate
            _ => return None,   // unknown escape: conservatively a candidate
        }
    }
    Some(out)
}

fn decode_string_token(text: &str) -> Option<String> {
    let prefix_len = text.len()
        - text
            .trim_start_matches(|c: char| c.is_ascii_alphabetic())
            .len();
    let letters = text[..prefix_len].to_ascii_lowercase();
    if letters.contains('f') || letters.contains('t') {
        return None;
    }
    if letters.contains('b') {
        return Some(String::new());
    }
    let rest = &text[prefix_len..];
    let quote = if rest.starts_with("\"\"\"") || rest.starts_with("'''") {
        &rest[..3]
    } else {
        &rest[..1]
    };
    let body = &rest[quote.len()..rest.len() - quote.len()];
    if letters.contains('r') || !body.contains('\\') {
        Some(body.to_string())
    } else {
        decode_simple_escapes(body)
    }
}

fn decode_fstring_middle(text: &str, prefix: &str) -> Option<String> {
    if prefix.contains('r') || !text.contains('\\') {
        Some(text.to_string())
    } else {
        decode_simple_escapes(text)
    }
}

// ---- per-row write census (audit_per_row_writes.py port) ----

type WriteHit = (String, usize, usize, String, String, String, String, String);

#[derive(Clone, Copy, PartialEq)]
enum EngineCtx {
    Duck,
    Sqlite,
}

fn sql_of_expr(expr: &Expr) -> Option<String> {
    match expr {
        Expr::StringLiteral(s) => Some(s.value.to_str().to_string()),
        Expr::FString(f) => {
            let mut out = String::new();
            for part in f.value.iter() {
                match part {
                    ruff_python_ast::FStringPartRef::Literal(s) => {
                        out.push_str(s.value.as_ref());
                    }
                    ruff_python_ast::FStringPartRef::FString(fs) => {
                        for el in &fs.elements {
                            match el {
                                ruff_python_ast::InterpolatedStringElement::Literal(lit) => {
                                    out.push_str(lit.value.as_ref());
                                }
                                _ => out.push_str("{}"),
                            }
                        }
                    }
                }
            }
            Some(out)
        }
        _ => None,
    }
}

fn write_verb(sql: &str) -> Option<String> {
    let t = sql.trim_start();
    for verb in ["INSERT", "UPDATE", "DELETE", "MERGE", "REPLACE"] {
        if t.len() >= verb.len() && t[..verb.len()].eq_ignore_ascii_case(verb) {
            let next = t[verb.len()..].chars().next();
            if next.is_none_or(|c| !c.is_alphanumeric() && c != '_') {
                return Some(verb.to_string());
            }
        }
    }
    None
}

fn dotted_name(expr: &Expr) -> Option<String> {
    match expr {
        Expr::Name(n) => Some(n.id.to_string()),
        Expr::Attribute(a) => {
            dotted_name(a.value.as_ref()).map(|base| format!("{base}.{}", a.attr))
        }
        _ => None,
    }
}

fn conn_text(expr: &Expr, src: &str) -> String {
    let text = dotted_name(expr).unwrap_or_else(|| {
        let range = expr.range();
        src[range.start().to_usize()..range.end().to_usize()]
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
    });
    text.chars().take(30).collect()
}

fn mentions_engine_guard(expr: &Expr) -> bool {
    struct GuardVisitor(bool);
    impl<'a> Visitor<'a> for GuardVisitor {
        fn visit_expr(&mut self, expr: &'a Expr) {
            match expr {
                Expr::Name(n) if n.id.as_str() == "is_duckdb_conn" => self.0 = true,
                Expr::Attribute(a) if a.attr.as_str() == "is_duckdb_conn" => self.0 = true,
                _ => {}
            }
            visitor::walk_expr(self, expr);
        }
    }
    let mut v = GuardVisitor(false);
    v.visit_expr(expr);
    v.0
}

struct WriteCensus<'a> {
    src: &'a str,
    rel: &'a str,
    loops: Vec<(usize, String)>,
    engines: Vec<Option<EngineCtx>>,
    out: Vec<WriteHit>,
}

impl WriteCensus<'_> {
    fn engine(&self) -> Option<EngineCtx> {
        self.engines.last().copied().flatten()
    }
    fn engine_str(&self) -> &'static str {
        match self.engine() {
            Some(EngineCtx::Duck) => "duckdb",
            Some(EngineCtx::Sqlite) => "sqlite",
            None => "",
        }
    }
}

impl<'a> Visitor<'a> for WriteCensus<'_> {
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::For(_) | Stmt::While(_) => {
                let kind = match stmt {
                    Stmt::For(f) if f.is_async => "AsyncFor",
                    Stmt::For(_) => "For",
                    _ => "While",
                }
                .to_string();
                self.loops
                    .push((line_of(self.src, stmt.range().start().to_usize()), kind));
                visitor::walk_stmt(self, stmt);
                self.loops.pop();
            }
            Stmt::If(s) => {
                let guard = mentions_engine_guard(&s.test);
                let outer = self.engine();
                self.engines
                    .push(if guard { Some(EngineCtx::Duck) } else { outer });
                self.visit_expr(&s.test);
                self.engines.pop();
                self.engines
                    .push(if guard { Some(EngineCtx::Duck) } else { outer });
                for st in &s.body {
                    self.visit_stmt(st);
                }
                self.engines.pop();
                let mut else_engine = if guard {
                    Some(EngineCtx::Sqlite)
                } else {
                    outer
                };
                for clause in &s.elif_else_clauses {
                    let clause_guard = clause.test.as_ref().is_some_and(mentions_engine_guard);
                    if let Some(test) = &clause.test {
                        self.engines.push(if clause_guard {
                            Some(EngineCtx::Duck)
                        } else {
                            else_engine
                        });
                        self.visit_expr(test);
                        self.engines.pop();
                    }
                    self.engines.push(if clause_guard {
                        Some(EngineCtx::Duck)
                    } else {
                        else_engine
                    });
                    for st in &clause.body {
                        self.visit_stmt(st);
                    }
                    self.engines.pop();
                    if clause_guard {
                        else_engine = Some(EngineCtx::Sqlite);
                    }
                }
            }
            _ => visitor::walk_stmt(self, stmt),
        }
    }

    fn visit_expr(&mut self, expr: &'a Expr) {
        if let Expr::Call(call) = expr {
            if let Expr::Attribute(func) = call.func.as_ref() {
                let name = func.attr.as_str();
                if name == "execute" || name == "executemany" {
                    if let Some((loop_line, kind)) = self.loops.last().cloned() {
                        if let Some(first) = call.arguments.args.first() {
                            if let Some(sql) = sql_of_expr(first) {
                                if let Some(verb) = write_verb(&sql) {
                                    let engine = self.engine_str().to_string();
                                    if !(engine == "duckdb"
                                        && sql.to_uppercase().contains("UNNEST"))
                                    {
                                        let line =
                                            line_of(self.src, expr.range().start().to_usize());
                                        let conn = conn_text(func.value.as_ref(), self.src);
                                        self.out.push((
                                            self.rel.to_string(),
                                            line,
                                            loop_line,
                                            kind,
                                            name.to_string(),
                                            verb,
                                            conn,
                                            engine,
                                        ));
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        visitor::walk_expr(self, expr);
    }
}

fn per_row_write_candidates_for_source(src: &str, rel: &str) -> Vec<WriteHit> {
    let parsed = match ruff_python_parser::parse_module(src) {
        Ok(p) => p,
        Err(_) => return Vec::new(),
    };
    let mut walker = WriteCensus {
        src,
        rel,
        loops: Vec::new(),
        engines: vec![None],
        out: Vec::new(),
    };
    for stmt in parsed.syntax().body.iter() {
        walker.visit_stmt(stmt);
    }
    walker.out
}

/// `py_scan.per_row_write_candidates(paths, root) -> list[list[tuple]]`.
///
/// Port of `audit_per_row_writes.census`: one hit tuple per write
/// `execute`/`executemany` inside a loop, attributed to the innermost
/// enclosing loop (mirroring `_loop_write_hits` + `_inside_nested_loop`).
#[pyfunction]
fn per_row_write_candidates(
    py: Python<'_>,
    paths: Vec<String>,
    root: String,
) -> PyResult<Vec<Vec<WriteHit>>> {
    let out = py.detach(|| {
        paths
            .par_iter()
            .map(|path| {
                let bytes = match std::fs::read(path) {
                    Ok(b) => b,
                    Err(_) => return Vec::new(),
                };
                let src = String::from_utf8_lossy(&bytes);
                let rel = slash_path(path, &root);
                per_row_write_candidates_for_source(&src, &rel)
            })
            .collect()
    });
    Ok(out)
}

/// `py_scan.residue_candidates(paths) -> list[bool]`.
///
/// Port of `static_checks._raw_source_has_residue_candidate` (the token-level
/// sound prefilter for the sqlite-residue leg). A True means "ast.parse and
/// check"; False is the sound claim that no string constant can match.
#[pyfunction]
fn residue_candidates(py: Python<'_>, paths: Vec<String>) -> PyResult<Vec<bool>> {
    Ok(py.detach(|| {
        paths
            .par_iter()
            .map(|path| match std::fs::read(path) {
                Ok(bytes) => has_residue_candidate(&String::from_utf8_lossy(&bytes)),
                Err(_) => false,
            })
            .collect()
    }))
}

#[pymodule]
fn py_scan(m: &Bound<'_, pyo3::types::PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(parse_py_units, m)?)?;
    m.add_function(wrap_pyfunction!(analyze_py_source, m)?)?;
    m.add_function(wrap_pyfunction!(python_syntax_errors, m)?)?;
    m.add_function(wrap_pyfunction!(embedding_decode_findings, m)?)?;
    m.add_function(wrap_pyfunction!(bare_negated_sort_findings, m)?)?;
    m.add_function(wrap_pyfunction!(duckdb_cap_violations, m)?)?;
    m.add_function(wrap_pyfunction!(scan_zstd_findings, m)?)?;
    m.add_function(wrap_pyfunction!(loop_invariant_findings, m)?)?;
    m.add_function(wrap_pyfunction!(sql_literal_noqa_findings, m)?)?;
    m.add_function(wrap_pyfunction!(sql_string_literals, m)?)?;
    m.add_function(wrap_pyfunction!(residue_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(per_row_write_candidates, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{
        analyze_source, has_noqa_directive, has_residue_candidate,
        per_row_write_candidates_for_source,
    };

    #[test]
    fn docstring_defs_imports_smoke() {
        let src = "\"\"\"Module purpose.\n\nMore detail.\n\"\"\"\n\nimport os\nfrom helpers.core import db\nfrom . import local\n\nclass Foo:\n    def nested(self):\n        from inner.pkg import thing\n\ndef bar():\n    return 1\n\nasync def baz():\n    pass\n";
        let (ok, doc, defs, imports) = analyze_source(src);
        assert!(ok);
        assert_eq!(doc.as_deref(), Some("Module purpose.\n\nMore detail.\n"));
        assert_eq!(defs, vec!["Foo", "bar", "baz"]);
        assert_eq!(
            imports,
            vec![
                "helpers.core",
                "helpers.core.db",
                "inner.pkg",
                "inner.pkg.thing",
                "os",
            ]
        );
    }

    #[test]
    fn syntax_error_degrades_to_none_fields() {
        let (ok, doc, defs, imports) = analyze_source("def broken(:\n");
        assert!(!ok);
        assert!(doc.is_none());
        assert!(defs.is_empty());
        assert!(imports.is_empty());
    }

    #[test]
    fn non_string_first_statement_has_no_docstring() {
        let (ok, doc, _, _) = analyze_source("x = 1\n'not a docstring'\n");
        assert!(ok);
        assert!(doc.is_none());
    }

    #[test]
    fn residue_prefilter_decodes_escapes_and_adjacent_literals() {
        assert!(has_residue_candidate("SQL = 'SELECT min(a, b) FROM t'\n"));
        assert!(has_residue_candidate(
            r#"SQL = "SELECT \x6din(a, b) FROM t""#
        ));
        assert!(has_residue_candidate(
            "SQL = 'DELETE FROM t WHERE x IS NOT ' '?'\n"
        ));
        assert!(!has_residue_candidate(
            "SQL = 'SELECT * FROM t WHERE x IS NOT NULL'\n"
        ));
        assert!(!has_residue_candidate("x = 1\n"));
    }

    #[test]
    fn per_row_writes_innermost_loop_and_engine_guard() {
        let src = "def f(items, con):\n    for it in items:\n        con.execute('INSERT INTO t VALUES (?)')\n        for sub in it:\n            con.execute(f'DELETE FROM t WHERE id = {sub}')\n        if is_duckdb_conn(con):\n            con.execute('INSERT INTO t SELECT * FROM UNNEST(?)')\n            con.executemany('UPDATE t SET x = ?')\n        else:\n            con.execute('UPDATE t SET y = ?')\n        con.execute('SELECT 1')\n    con.execute('INSERT INTO t VALUES (?)')\n";
        let hits = per_row_write_candidates_for_source(src, "helpers/x.py");
        let got: Vec<(usize, usize, &str, &str, &str, &str)> = hits
            .iter()
            .map(|h| {
                (
                    h.1,
                    h.2,
                    h.3.as_str(),
                    h.4.as_str(),
                    h.5.as_str(),
                    h.7.as_str(),
                )
            })
            .collect();
        assert_eq!(
            got,
            vec![
                (3, 2, "For", "execute", "INSERT", ""),
                (5, 4, "For", "execute", "DELETE", ""),
                (8, 2, "For", "executemany", "UPDATE", "duckdb"),
                (10, 2, "For", "execute", "UPDATE", "sqlite"),
            ]
        );
        assert!(hits.iter().all(|h| h.6 == "con"));
    }

    #[test]
    fn has_noqa_directive_matches_house_shape() {
        assert!(has_noqa_directive("SELECT 1  # noqa: S608"));
        assert!(has_noqa_directive("#   noqa\n"));
        assert!(!has_noqa_directive("# noqaish"));
        assert!(!has_noqa_directive("noqa"));
    }
}
