"""Human arbitration for ambiguous or incomplete specification clauses.

The LLM may propose interpretations, but it must not silently pick one when two
grounded readings lead to different capabilities.  This module stores the
questions and the answers beside the documents, keyed by the requirements hash,
so one decision applies to every later run of the same prompt.

The kinds are deliberately separate:

* ``missing``   — the clause lacks information; the answer is new information
                  or an explicit assumption, not a multiple-choice pick;
* ``ambiguity`` — several grounded readings exist; the answer selects one;
* ``contradiction`` — two explicit requirements cannot both hold; the answer
                  chooses the rule that wins (or rejects the specification).
"""

from __future__ import annotations

import json
from pathlib import Path

from kernel.extraction.decisions import requirements_sha

SPEC_DECISIONS_NAME = "spec_decisions.json"
SPEC_DECISIONS_KEY = "spec_decisions"
QUESTION_KINDS = frozenset({"missing", "ambiguity", "contradiction"})
USER = "user"


def question_key(kind, clause_ids):
    """Stable identity independent of the model's chosen question wording."""
    return f"{kind}:" + ",".join(str(value) for value in clause_ids)


def question(identifier, kind, clause_ids, prompt, options=(), evidence=""):
    """Build one review question with stable ids and grounded options.

    Ambiguity questions need at least two options; a missing-information
    question normally has none because its answer is free text; a contradiction
    may have options (``keep R1`` / ``keep R2``) or be answered by rejecting the
    specification.
    """
    if kind not in QUESTION_KINDS:
        raise ValueError(f"unknown specification question kind {kind!r}")
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("a specification question needs an id")
    if not isinstance(clause_ids, (list, tuple)) or not clause_ids:
        raise ValueError("a specification question needs at least one clause id")
    normalized_options = []
    for option in options or ():
        if not isinstance(option, dict):
            continue
        option_id = str(option.get("id") or "").strip()
        if not option_id:
            continue
        normalized_options.append({
            "id": option_id,
            "label": str(option.get("label") or option_id),
            "source": str(option.get("source") or ""),
            "impact": str(option.get("impact") or ""),
        })
    if kind == "ambiguity" and len(normalized_options) < 2:
        raise ValueError("an ambiguity question needs at least two options")
    normalized_ids = sorted(str(value) for value in clause_ids)
    return {
        "id": identifier.strip(),
        "key": question_key(kind, normalized_ids),
        "kind": kind,
        "clause_ids": normalized_ids,
        "question": str(prompt or ""),
        "options": normalized_options,
        "evidence": str(evidence or ""),
        "answer": None,
        "decision": None,
    }


def missing_question(identifier, clause, prompt, evidence=""):
    """A structural gap detected by the deterministic inventory."""
    return question(
        identifier,
        "missing",
        [clause.get("id")],
        prompt,
        evidence=evidence or clause.get("source", ""),
    )


def structural_questions(inventory):
    """Questions for the structural gaps the inventory can prove.

    Semantic sufficiency and contradictions are not decided here: an inventory
    marked ``structural_only`` must not pretend it knows them.  These questions
    are only for a visibly missing action or object.
    """
    questions = []
    clauses = (inventory.get("clauses") if isinstance(inventory, dict) else ())
    for clause in clauses or ():
        if not isinstance(clause, dict) or clause.get("status") == "complete":
            continue
        missing = clause.get("missing") or ()
        if missing == ["object"]:
            prompt = "Which object does this capability act on?"
        else:
            prompt = "Which action and object does this clause describe?"
        questions.append(missing_question(
            f"Q{len(questions) + 1}", clause, prompt))
    return questions


def decision(question_record, chosen, rationale="", decided_by=USER,
             requirements_text=None):
    """A decision record for one question, stamped with the prompt hash."""
    if not isinstance(question_record, dict):
        raise ValueError("a decision needs a question record")
    identifier = question_record.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("the question has no id")
    chosen_text = str(chosen or "").strip()
    if not chosen_text:
        raise ValueError("a decision needs a chosen answer")
    options = {
        option.get("id") for option in question_record.get("options") or ()
        if isinstance(option, dict)
    }
    if (question_record.get("kind") == "ambiguity"
            and options and chosen_text not in options):
        raise ValueError(
            f"chosen option {chosen_text!r} is not one of {sorted(options)!r}")
    return {
        "question_id": identifier,
        "question_key": question_record.get("key") or question_key(
            question_record.get("kind"), question_record.get("clause_ids") or ()),
        "kind": question_record.get("kind"),
        "clause_ids": list(question_record.get("clause_ids") or ()),
        "chosen": chosen_text,
        "candidates": sorted(options),
        "rationale": str(rationale or ""),
        "decided_by": decided_by,
        "requirements_sha": requirements_sha(requirements_text),
    }


def validate_questions(payload, inventory, requirements, log=None):
    """Validate a model's review questions against the fixed clause inventory.

    A question may only name known ``R`` ids.  Ambiguities need two candidates,
    contradictions need two clauses, and every option that cites a source must
    cite an exact fragment of the requirements.  Question wording may vary
    between backends; the stable ``question_key`` is the kind plus the sorted
    clause ids, not the wording.
    """
    clauses = (inventory.get("clauses") if isinstance(inventory, dict) else ())
    by_id = {
        clause.get("id"): clause for clause in clauses or ()
        if isinstance(clause, dict) and clause.get("id")
    }
    if isinstance(payload, dict):
        records = payload.get("spec_questions")
        if records is None:
            records = payload.get("review_questions")
    else:
        records = payload
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] specification questions: no usable review_questions list")
        return [], [{"reason": "no usable review_questions list"}]
    accepted = []
    by_key = {}
    rejected = []
    text = str(requirements or "")
    for item in records:
        if not isinstance(item, dict):
            rejected.append({"reason": "question is not an object"})
            continue
        kind = str(item.get("kind") or "").strip()
        clause_ids = [
            str(value).strip() for value in item.get("clause_ids") or ()
            if str(value).strip()
        ]
        clause_ids = sorted(set(clause_ids))
        prompt = str(item.get("question") or "").strip()
        if kind not in QUESTION_KINDS:
            rejected.append({"reason": f"unknown question kind {kind!r}"})
            continue
        if not clause_ids or any(value not in by_id for value in clause_ids):
            rejected.append({
                "clause_ids": clause_ids,
                "reason": "question names an unknown clause id",
            })
            continue
        if not prompt:
            rejected.append({"clause_ids": clause_ids,
                             "reason": "question is empty"})
            continue
        if kind == "contradiction" and len(clause_ids) < 2:
            rejected.append({
                "clause_ids": clause_ids,
                "reason": "a contradiction needs at least two clauses",
            })
            continue
        clause_kinds = {
            by_id[clause_id].get("kind") for clause_id in clause_ids
        }
        if clause_kinds <= {"context", "quality"}:
            rejected.append({
                "clause_ids": clause_ids,
                "reason": "context or quality clauses do not need design arbitration",
            })
            continue
        if kind == "missing" and clause_kinds <= {"constraint", "context", "quality"}:
            rejected.append({
                "clause_ids": clause_ids,
                "reason": "an explicit constraint does not need a missing-detail question",
            })
            continue
        if kind == "contradiction" and clause_kinds == {
                "capability", "constraint"}:
            rejected.append({
                "clause_ids": clause_ids,
                "reason": (
                    "a rule limiting a capability is not a contradiction; "
                    "ask the capability question instead"),
            })
            continue
        options = []
        for raw_option in item.get("options") or ():
            if not isinstance(raw_option, dict):
                continue
            option = {
                "id": str(raw_option.get("id") or "").strip(),
                "label": str(raw_option.get("label") or "").strip(),
                "source": str(raw_option.get("source") or "").strip(),
                "impact": str(raw_option.get("impact") or "").strip(),
            }
            if not option["id"] or not option["label"]:
                continue
            if option["source"] and option["source"] not in text:
                rejected.append({
                    "clause_ids": clause_ids,
                    "option": option["id"],
                    "reason": "option source is not an exact requirements span",
                })
                continue
            if not option["source"]:
                option["source"] = by_id[clause_ids[0]].get("source", "")
            options.append(option)
        if kind == "ambiguity" and len({
                option["label"] for option in options}) < 2:
            rejected.append({
                "clause_ids": clause_ids,
                "reason": "an ambiguity needs two distinct grounded options",
            })
            continue
        key = question_key(kind, clause_ids)
        if key in by_key:
            existing = by_key[key]
            known = {option["label"] for option in existing["options"]}
            existing["options"].extend(
                option for option in options
                if option["label"] not in known)
            continue
        record = question(
            f"Q{len(by_key) + 1}", kind, clause_ids, prompt,
            options=options,
            evidence=str(item.get("evidence") or ""),
        )
        by_key[key] = record
    accepted = sorted(
        by_key.values(),
        key=lambda item: (
            min(
                (list(by_id).index(clause_id)
                 for clause_id in item["clause_ids"]),
                default=0),
            item["kind"],
            item["key"],
        ),
    )
    for index, item in enumerate(accepted, start=1):
        item["id"] = f"Q{index}"
    if log is not None:
        for item in rejected:
            log.write(
                f"[!] specification questions: rejected "
                f"{item.get('clause_ids') or '?'} — {item.get('reason')}")
        log.write(
            f"[ok] specification questions: {len(accepted)} valid question(s)")
    return accepted, rejected


def load_spec_decisions(output_dir):
    """Read the recorded specification decisions, or [] when unavailable."""
    try:
        payload = json.loads(
            (Path(output_dir) / SPEC_DECISIONS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    records = payload.get(SPEC_DECISIONS_KEY)
    return [item for item in records or () if isinstance(item, dict)]


def save_spec_decisions(output_dir, decisions):
    """Write the specification decisions beside the documents."""
    path = Path(output_dir) / SPEC_DECISIONS_NAME
    payload = {SPEC_DECISIONS_KEY: list(decisions or ())}
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def apply_spec_decisions(questions, decisions, requirements_text=None, log=None):
    """Attach matching, current decisions to their questions.

    A decision is current only when its requirements hash matches.  A prompt
    edit therefore reopens the question instead of silently applying an answer
    to a changed clause.
    """
    current = requirements_sha(requirements_text)
    chosen = {}
    for record in decisions or ():
        if not isinstance(record, dict):
            continue
        question_key_value = record.get("question_key")
        question_id = record.get("question_id")
        identifier = question_key_value or question_id
        if not isinstance(identifier, str) or not identifier:
            continue
        stamped = record.get("requirements_sha")
        if current is not None and stamped != current:
            if log is not None:
                log.write(
                    f"[!] specification review: decision for {identifier} "
                    "predates a prompt change — reopened")
            continue
        chosen[identifier] = record
        if isinstance(question_id, str) and question_id:
            chosen.setdefault(question_id, record)
    applied = []
    for item in questions or ():
        if not isinstance(item, dict):
            applied.append(item)
            continue
        identifier = item.get("key") or item.get("id")
        record = chosen.get(identifier)
        if record is None:
            applied.append(dict(item))
            continue
        applied.append({
            **item,
            "answer": record.get("chosen"),
            "decision": record,
        })
    return applied


def open_questions(questions):
    """Questions that still have no user answer."""
    return [
        item for item in questions or ()
        if isinstance(item, dict) and not item.get("answer")
    ]
