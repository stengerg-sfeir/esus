"""Canonical intentions keyed by the deterministic clause inventory.

Unlike the legacy ``canonical_intentions`` pass, this pass never discovers its
own target list.  The targets are the stable ``R`` clauses.  A clause may
produce several records when it contains several independent actions, but a
record cannot leave its clause and two different clauses cannot be merged.
"""

from __future__ import annotations

from kernel.consistency.naming import normalize
from kernel.extraction import linguistics, specification
from kernel.extraction.intentions import _supported


def _actionable(inventory):
    return [
        clause for clause in (inventory.get("clauses") or ())
        if isinstance(clause, dict)
        and clause.get("kind") in ("capability", "constraint")
        and clause.get("id")
    ]


def candidates(inventory):
    """Build candidate records for each actionable clause."""
    records = []
    for clause in _actionable(inventory):
        source = clause.get("source") or ""
        parsed = linguistics.parse_requirements(source)
        record = parsed[0] if parsed else {"objects": [], "qualifiers": []}
        actions = specification.clause_actions(source)
        if not actions:
            actions = sorted(set(record.get("verbs") or ()))
        records.append({
            "id": clause["id"],
            "raw": source,
            "source": source,
            "sources": [source],
            "verbs": actions,
            "objects": sorted(set(record.get("objects") or ())),
            "qualifiers": sorted(set(record.get("qualifiers") or ())),
        })
    return records


def _clause_order(inventory):
    return {
        clause.get("id"): index
        for index, clause in enumerate(inventory.get("clauses") or ())
        if isinstance(clause, dict) and clause.get("id")
    }


def canonicalize_records(inventory, records):
    """Stable, de-duplicated order and ids for clause-keyed records."""
    order = _clause_order(inventory)
    unique = []
    seen = set()
    for item in records or ():
        if not isinstance(item, dict):
            continue
        key = (
            item.get("clause_id"),
            normalize(item.get("verb")),
            normalize(item.get("object")),
            normalize(item.get("qualifier")),
            item.get("source"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    canonical = sorted(
        unique,
        key=lambda item: (
            order.get(item.get("clause_id"), 10**9),
            normalize(item.get("verb")),
            normalize(item.get("object")),
            normalize(item.get("qualifier")),
        ),
    )
    for index, item in enumerate(canonical, start=1):
        item["id"] = f"I{index}"
    return canonical


def validate_clause_intentions(inventory, payload, requirements, log=None):
    """Return ``(grounded_records, rejected_records)``.

    Every actionable clause must be represented.  A record is anchored to its
    own clause source, so a cross-clause merge cannot survive validation.
    """
    clauses = {
        clause.get("id"): clause for clause in inventory.get("clauses") or ()
        if isinstance(clause, dict) and clause.get("id")
    }
    expected = {
        clause_id for clause_id, clause in clauses.items()
        if clause.get("kind") in ("capability", "constraint")
    }
    if isinstance(payload, dict):
        records = payload.get("clause_intentions")
    else:
        records = payload
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] clause intentions: no usable record list")
        return [], [{"reason": "no usable record list"}]
    text = str(requirements or "")
    accepted = []
    rejected = []
    covered = set()
    seen = set()
    for item in records:
        if not isinstance(item, dict):
            rejected.append({"reason": "record is not an object"})
            continue
        clause_id = str(item.get("clause_id") or "").strip()
        clause = clauses.get(clause_id)
        if clause is None:
            rejected.append({
                "clause_id": clause_id,
                "reason": "unknown clause id",
            })
            continue
        clause_source = str(clause.get("source") or "")
        source = str(item.get("source") or "").strip()
        verb = str(item.get("verb") or "").strip()
        obj = str(item.get("object") or "").strip()
        qualifier = str(item.get("qualifier") or "").strip()
        if not verb or not obj:
            rejected.append({
                "clause_id": clause_id,
                "reason": "missing verb or object",
            })
            continue
        # Anchor the record to the clause, even when the model supplied a
        # smaller exact span.  This is what prevents one clause from claiming
        # another clause's action.
        grounded = None
        candidate_sources = [source] if source else []
        candidate_sources.append(clause_source)
        for candidate in candidate_sources:
            if candidate and candidate in text \
                    and _supported(verb, _tokens(candidate)) \
                    and _supported(obj, _tokens(candidate)):
                grounded = candidate
                break
        if grounded is None or grounded not in clause_source:
            rejected.append({
                "clause_id": clause_id, "verb": verb, "object": obj,
                "source": source,
                "reason": "verb or object is not grounded in the clause source",
            })
            continue
        # Prefer the full clause source when it supports the record: it is the
        # stable unit and the source of truth for downstream coverage.
        if _supported(verb, _tokens(clause_source)) \
                and _supported(obj, _tokens(clause_source)):
            grounded = clause_source
        source_tokens = _tokens(grounded)
        if qualifier and not _supported(qualifier, source_tokens):
            qualifier = ""
        verb = linguistics.canonical_phrase(verb)
        obj = linguistics.canonical_phrase(obj)
        qualifier = linguistics.canonical_phrase(qualifier)
        key = (clause_id, normalize(verb), normalize(obj),
               normalize(qualifier))
        if key in seen:
            continue
        seen.add(key)
        accepted.append({
            "clause_id": clause_id,
            "verb": verb,
            "object": obj,
            "qualifier": qualifier,
            "source": grounded,
        })
        covered.add(clause_id)
    verbs_by_clause = {}
    for record in accepted:
        verbs_by_clause.setdefault(record["clause_id"], set()).add(
            normalize(record["verb"]))
    for clause_id in sorted(expected):
        clause = clauses[clause_id]
        expected_actions = {
            normalize(linguistics.canonical_phrase(action))
            for action in specification.clause_actions(
                clause.get("source") or "")
        }
        missing_actions = expected_actions - verbs_by_clause.get(clause_id, set())
        if missing_actions:
            rejected.append({
                "clause_id": clause_id,
                "source": clause.get("source"),
                "reason": (
                    "clause actions are not covered: "
                    + ", ".join(sorted(missing_actions))),
            })
            covered.discard(clause_id)
    canonical = canonicalize_records(inventory, accepted)
    for clause_id in sorted(expected - covered):
        clause = clauses[clause_id]
        rejected.append({
            "clause_id": clause_id,
            "source": clause.get("source"),
            "reason": "clause is not covered by any canonical intention",
        })
    if log is not None:
        for item in rejected:
            log.write(
                f"[!] clause intentions: rejected {item.get('clause_id')} — "
                f"{item.get('reason')}")
        log.write(
            f"[ok] clause intentions: {len(canonical)} grounded record(s); "
            f"covered {len(covered)}/{len(expected)} actionable clause(s)")
    return canonical, rejected


def action_gaps(inventory, records):
    """Clauses whose top-level actions are not all represented."""
    verbs = {}
    for record in records or ():
        if isinstance(record, dict) and record.get("clause_id"):
            verbs.setdefault(record["clause_id"], set()).add(
                normalize(record.get("verb")))
    gaps = {}
    for clause in inventory.get("clauses") or ():
        if not isinstance(clause, dict):
            continue
        if clause.get("kind") not in ("capability", "constraint"):
            continue
        expected = {
            normalize(linguistics.canonical_phrase(action))
            for action in specification.clause_actions(
                clause.get("source") or "")
        }
        missing = expected - verbs.get(clause.get("id"), set())
        if missing:
            gaps[clause.get("id")] = sorted(missing)
    return gaps


def coverage(inventory, records):
    expected = {
        clause.get("id") for clause in inventory.get("clauses") or ()
        if isinstance(clause, dict)
        and clause.get("kind") in ("capability", "constraint")
    }
    covered = {
        item.get("clause_id") for item in records or ()
        if isinstance(item, dict) and item.get("clause_id")
    }
    gaps = action_gaps(inventory, records)
    expected_actions = 0
    missing_actions = 0
    for clause in inventory.get("clauses") or ():
        if not isinstance(clause, dict):
            continue
        if clause.get("kind") not in ("capability", "constraint"):
            continue
        expected_actions += len(specification.clause_actions(
            clause.get("source") or ""))
        missing_actions += len(gaps.get(clause.get("id"), ()))
    return {
        "expected": len(expected),
        "covered": len(expected & covered),
        "ratio": (len(expected & covered) / len(expected)) if expected else 1.0,
        "actions_expected": expected_actions,
        "actions_missing": missing_actions,
        "action_ratio": (
            (expected_actions - missing_actions) / expected_actions
            if expected_actions else 1.0
        ),
    }


def _tokens(value):
    return linguistics.content_tokens(value)
