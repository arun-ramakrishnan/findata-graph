#!/usr/bin/env python3
"""NL front door over the operator-attested answerability question bank.

The bank (``helpers/misc/answerability_questions.json``) already carries
NL text -> shape/params -> pinned answer, and the probe plus the ontology
eval gate already know how to answer each shape against the live store.
What was missing is the front door: given a *new* NL question, find the
bank entry that certifies it and return that entry's answer instead of
free-form SQL. This module adds only routing; it never invents a query
or re-baselines a pin.

Routing is deterministic and auditable (no LLM, no network):

1. normalised exact match on the bank question text;
2. token Jaccard + containment over the stopword-stripped text;
3. a decisive win (top score >= ``MIN_SCORE`` and clear of the runner-up)
   resolves to that entry; ties and low scores return ``ambiguous`` /
   ``unresolved`` with the candidates for the operator to inspect.

Every answer comes back with its bank id, match kind, score, pin and
status (``answered`` / ``drifted`` / ``empty`` / ``negative``), so a
 routed question is as reviewable as a probe record. The SQL shape is
reused from the probe's read-only live runner; all other shapes go
through the ontology eval gate.

Usage:
    python3 helpers/misc/answerability_router.py "What was Reliance Industries' consolidated EBITDA for FY27Q1, in crore?"
    python3 helpers/misc/answerability_router.py "..." --json --explain
    python3 helpers/misc/answerability_router.py "..." --no-live
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:  # noqa: E402
    sys.path.insert(0, str(_REPO_ROOT))

from helpers.core import jsonio  # noqa: E402
from helpers.misc.answerability_probe import (  # noqa: E402
    DEFAULT_BANK,
    STATUS_ANSWERED,
    classify,
)

MIN_SCORE = 0.45
AMBIGUITY_MARGIN = 0.04

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "did",
        "do",
        "does",
        "for",
        "from",
        "give",
        "i",
        "in",
        "is",
        "it",
        "me",
        "of",
        "on",
        "please",
        "s",
        "same",
        "show",
        "tell",
        "that",
        "the",
        "to",
        "was",
        "were",
        "what",
        "which",
        "who",
        "with",
    }
)
_TOKEN = re.compile(r"[^a-z0-9]+")


def normalise(text: str) -> str:
    """Case/punctuation-insensitive comparison key for bank question text."""
    return " ".join(_TOKEN.sub(" ", str(text).lower()).split())


def tokenise(text: str) -> set[str]:
    """Content tokens: normalised text minus the closed stopword roster."""
    return {t for t in normalise(text).split() if t not in _STOPWORDS}


def _score(query: set[str], candidate: set[str]) -> float:
    if not query or not candidate:
        return 0.0
    overlap = len(query & candidate)
    jaccard = overlap / len(query | candidate)
    containment = overlap / len(query)
    return 0.6 * jaccard + 0.4 * containment


def load_bank(path: Path | str | None = None) -> dict:
    """Load the question bank; a missing file is a usage error, not silence."""
    bank_path = Path(path) if path is not None else DEFAULT_BANK
    doc = jsonio.loads(bank_path.read_text(encoding="utf-8"))
    questions = doc.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError(f"{bank_path}: no questions in bank")
    return doc


def route(question: str, questions: list[dict]) -> dict:
    """Resolve NL text to one bank entry (or explain why it cannot)."""
    key = normalise(question)
    if not key:
        return {"status": "unresolved", "reason": "empty question", "candidates": []}
    for entry in questions:
        if normalise(entry.get("question", "")) == key:
            return {
                "status": "resolved",
                "entry": entry,
                "match": "exact",
                "score": 1.0,
                "candidates": [],
            }

    query = tokenise(question)
    ranked = sorted(
        ((_score(query, tokenise(e.get("question", ""))), e) for e in questions),
        key=lambda pair: pair[0],
        reverse=True,
    )
    top_score, top = ranked[0]
    runner_up = ranked[1][0] if len(ranked) > 1 else 0.0
    candidates = [{"id": e.get("id"), "score": round(s, 4)} for s, e in ranked[:5] if s > 0]
    if top_score < MIN_SCORE:
        return {
            "status": "unresolved",
            "reason": f"best score {top_score:.3f} < {MIN_SCORE}",
            "candidates": candidates,
        }
    if top_score - runner_up < AMBIGUITY_MARGIN:
        return {
            "status": "ambiguous",
            "reason": f"top {top_score:.3f}, runner-up {runner_up:.3f}",
            "candidates": candidates,
        }
    return {
        "status": "resolved",
        "entry": top,
        "match": "fuzzy",
        "score": round(top_score, 4),
        "candidates": candidates,
    }


def answer(
    question: str,
    *,
    bank_path: Path | str | None = None,
    bank: dict | None = None,
    conn: Any | None = None,
    answer_fn: Callable[[Any, dict], list[str]] | None = None,
) -> dict:
    """Route a question and answer it through the certified shape runner.

    ``conn`` / ``answer_fn`` are injection seams for tests; production
    opens a read-only live store and reuses the ontology eval gate (or the
    probe's read-only SQL runner for the ``sql`` shape).
    """
    doc = bank if bank is not None else load_bank(bank_path)
    routed = route(question, doc["questions"])
    result = {
        "question": question,
        "bank_version": doc.get("version"),
        "status": routed["status"],
        "reason": routed.get("reason"),
        "match": routed.get("match"),
        "score": routed.get("score"),
        "candidates": routed.get("candidates", []),
    }
    if routed["status"] != "resolved":
        return result

    entry = routed["entry"]
    result.update(
        {
            "id": entry.get("id"),
            "intent": entry.get("intent"),
            "shape": entry.get("shape"),
            "pin": entry.get("expected"),
            "grain": entry.get("grain"),
        }
    )
    if entry.get("draft"):
        result["status"] = "draft"
        result["reason"] = "draft: operator has not attested this question's pin"
        result["answer"] = []
        return result
    owns_conn = conn is None
    if owns_conn:
        from helpers.core.db import connect  # noqa: PLC0415

        conn = connect(read_only=True)
    try:
        if answer_fn is not None:
            rows = answer_fn(conn, entry)
        elif entry.get("shape") == "sql":
            from helpers.misc.answerability_probe import (  # noqa: PLC0415
                _answer_sql_live,
            )

            rows = _answer_sql_live(conn, entry.get("params") or {})
        elif entry.get("shape") == "attribute":
            from helpers.misc.answerability_probe import (  # noqa: PLC0415
                _answer_attribute_live,
            )

            rows = _answer_attribute_live(conn, entry.get("params") or {})
        else:
            from helpers.misc.ontology_eval_gate import (  # noqa: PLC0415
                answer_question as answer_live,
            )

            rows = answer_live(conn, entry)
    except Exception as exc:  # noqa: BLE001 - shape runners raise many types
        result["status"] = "errored"
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["answer"] = []
        return result
    finally:
        if owns_conn and conn is not None:
            conn.close()

    result["answer"] = [str(row) for row in rows]
    result["status"] = classify(rows, entry.get("expected"))
    if result["status"] == STATUS_ANSWERED and not rows:
        result["status"] = "empty"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question", nargs="+", help="NL question to route")
    parser.add_argument("--bank", help="question bank JSON (default: the git-tracked bank)")
    parser.add_argument("--json", action="store_true", help="emit the full record as JSON")
    parser.add_argument("--explain", action="store_true", help="show runner-up candidates")
    parser.add_argument("--no-live", action="store_true", help="route only, do not query the store")
    args = parser.parse_args(argv)

    question = " ".join(args.question)
    try:
        result = (
            answer(question, bank_path=args.bank, conn=None)
            if not args.no_live
            else {
                "question": question,
                "status": route(question, load_bank(args.bank)["questions"])["status"],
            }
        )
    except (OSError, ValueError) as exc:
        print(f"answerability-router: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, default=str))
        return 0
    print(f"{result['status']}: {result['question']}")
    if result.get("id"):
        print(f"  {result['id']}  intent={result.get('intent')}  match={result.get('match')}")
    if result.get("answer"):
        for row in result["answer"]:
            print(f"  {row}")
    if result.get("pin") is not None and result.get("answer") is not None:
        print(f"  pin={result['pin']}")
    if result.get("error"):
        print(f"  error={result['error']}")
    if args.explain and result.get("candidates"):
        print("  candidates: " + ", ".join(f"{c['id']}={c['score']}" for c in result["candidates"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
