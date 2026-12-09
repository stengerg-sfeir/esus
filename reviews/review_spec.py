#!/usr/bin/env python3
"""Ask the requirements author to arbitrate specification questions.

The semantic question proposer only proposes.  This review is where a human
chooses between grounded interpretations, supplies a missing detail, or resolves
a contradiction.  Answers are stored in ``spec_decisions.json`` and keyed by
the stable question key (kind + clause ids), not by the model's question number.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kernel.consistency.loader import load_requirements  # noqa: E402
from kernel.extraction import spec_review  # noqa: E402


def _questions_file(output_dir):
    return Path(output_dir) / "spec_questions.json"


def load_questions(output_dir):
    try:
        payload = json.loads(
            _questions_file(output_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    records = payload.get("spec_questions")
    return [item for item in records or () if isinstance(item, dict)]


def _clause_sources(output_dir):
    try:
        payload = json.loads(
            (Path(output_dir) / "specification_audit.json").read_text(
                encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    audit = payload.get("specification_audit") if isinstance(payload, dict) else None
    clauses = audit.get("clauses") if isinstance(audit, dict) else ()
    return {
        clause.get("id"): clause.get("source")
        for clause in clauses or () if isinstance(clause, dict)
    }


def collect_questions(output_dir):
    """Open questions after applying the decisions already recorded."""
    questions = load_questions(output_dir)
    if not questions:
        return []
    requirements = load_requirements(output_dir) or ""
    decisions = spec_review.load_spec_decisions(output_dir)
    applied = spec_review.apply_spec_decisions(
        questions, decisions, requirements_text=requirements)
    return spec_review.open_questions(applied)


def describe_question(number, total, item, sources, out_fn=print):
    out_fn(f"--- specification question {number}/{total} ---")
    out_fn(f"kind: {item.get('kind')}")
    for clause_id in item.get("clause_ids") or ():
        out_fn(f"{clause_id}: {sources.get(clause_id, '')}")
    out_fn(f"question: {item.get('question')}")
    options = item.get("options") or []
    for index, option in enumerate(options, start=1):
        out_fn(f"  {index}) [{option.get('id')}] {option.get('label')}")
        if option.get("impact"):
            out_fn(f"     impact: {option.get('impact')}")


def ask(item, input_fn=input):
    options = item.get("options") or []
    kind = item.get("kind")
    if kind == "ambiguity":
        answer = input_fn("choose an option number, or skip: ").strip()
        if answer.isdigit():
            index = int(answer) - 1
            if 0 <= index < len(options):
                return options[index].get("id")
        return None
    if kind == "contradiction" and options:
        answer = input_fn(
            "choose an option number, enter the winning clause id, or skip: "
        ).strip()
        if answer.isdigit():
            index = int(answer) - 1
            if 0 <= index < len(options):
                return options[index].get("id")
        return answer or None
    answer = input_fn(
        "answer, or skip: ").strip()
    return answer or None


def run_review(output_dir, input_fn=input, out_fn=print):
    """Ask every open specification question; return (asked, answered)."""
    questions = load_questions(output_dir)
    if not questions:
        out_fn("no specification questions — nothing to decide")
        return 0, 0
    requirements = load_requirements(output_dir) or ""
    decisions = spec_review.load_spec_decisions(output_dir)
    applied = spec_review.apply_spec_decisions(
        questions, decisions, requirements_text=requirements)
    open_items = spec_review.open_questions(applied)
    if not open_items:
        out_fn("all specification questions are already decided")
        return 0, 0
    sources = _clause_sources(output_dir)
    answered = 0
    for number, item in enumerate(open_items, start=1):
        describe_question(number, len(open_items), item, sources, out_fn)
        chosen = ask(item, input_fn)
        if not chosen:
            out_fn("skipped — left open")
            continue
        record = spec_review.decision(
            item, chosen, requirements_text=requirements)
        decisions.append(record)
        spec_review.save_spec_decisions(output_dir, decisions)
        answered += 1
        out_fn(f"recorded: {item.get('key')} = {chosen}")
    out_fn(f"{answered}/{len(open_items)} specification question(s) answered")
    return len(open_items), answered


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: python -m reviews.review_spec OUTPUT_DIR", file=sys.stderr)
        return 2
    run_review(argv[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
