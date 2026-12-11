"""Normalize capability plans against the deterministic clause inventory.

A capability plan is useful only when it can be traced back to the clauses it
implements.  This module gives every capability, technical concern and explicit
exclusion a ``clause_ids`` list, rejects unknown ids, and measures whether every
actionable clause is covered exactly once.
"""

from __future__ import annotations

from kernel.extraction import specification


def _clauses(inventory):
    return {
        clause.get("id"): clause
        for clause in inventory.get("clauses") or ()
        if isinstance(clause, dict) and clause.get("id")
    }


def _actionable(inventory):
    return {
        clause.get("id")
        for clause in inventory.get("clauses") or ()
        if isinstance(clause, dict)
        and clause.get("kind") in ("capability", "constraint")
    }


def _ids(value):
    if isinstance(value, str):
        value = [value]
    values = []
    for item in value or ():
        text = str(item).strip()
        if text and text not in values:
            values.append(text)
    return values


def normalize(payload, inventory, log=None):
    """Return ``(normalized_body, issues)`` with clause coverage."""
    if isinstance(payload, dict):
        body = payload
        if "capability_plan" in body and isinstance(
                body.get("capability_plan"), dict):
            body = body["capability_plan"]
    else:
        body = {}
    clauses = _clauses(inventory)
    actionable = _actionable(inventory)
    issues = []
    seen = set()

    def clause_ids_for(record, label):
        clause_ids = _ids(record.get("clause_ids"))
        if not clause_ids:
            issues.append(f"{label}: missing clause_ids")
            return []
        unknown = [value for value in clause_ids if value not in clauses]
        if unknown:
            issues.append(f"{label}: unknown clause_ids {unknown!r}")
            return []
        invalid = [
            value for value in clause_ids
            if clauses[value].get("kind") not in ("capability", "constraint")
        ]
        if invalid:
            issues.append(f"{label}: non-actionable clause_ids {invalid!r}")
            return []
        repeated = [value for value in clause_ids if value in seen]
        if repeated:
            issues.append(
                f"{label}: clause ids already covered {repeated!r}")
            return []
        return clause_ids

    capabilities = []
    for record in body.get("capabilities") or ():
        if not isinstance(record, dict):
            continue
        text = str(record.get("capability") or "").strip()
        clause_ids = clause_ids_for(record, f"capability {record.get('id')}")
        if not text or not clause_ids:
            if not text:
                issues.append(f"capability {record.get('id')}: empty text")
            continue
        seen.update(clause_ids)
        capabilities.append({
            "id": record.get("id"),
            "clause_ids": clause_ids,
            "capability": text,
            "evidence": str(record.get("evidence") or ""),
        })

    technical = []
    for record in body.get("technical_concerns") or ():
        if not isinstance(record, dict):
            continue
        text = str(record.get("concern") or "").strip()
        clause_ids = clause_ids_for(
            record, f"technical concern {record.get('id')}")
        if not text or not clause_ids:
            if not text:
                issues.append(
                    f"technical concern {record.get('id')}: empty text")
            continue
        seen.update(clause_ids)
        technical.append({
            "id": record.get("id"),
            "clause_ids": clause_ids,
            "concern": text,
            "kind": str(record.get("kind") or "other"),
            "evidence": str(record.get("evidence") or ""),
            "handled_by": str(record.get("handled_by") or ""),
        })

    excluded = []
    for record in body.get("excluded_clauses") or ():
        if not isinstance(record, dict):
            continue
        clause_ids = _ids(record.get("clause_ids") or record.get("clause_id"))
        if not clause_ids:
            issues.append("excluded clause: missing clause id")
            continue
        unknown = [value for value in clause_ids if value not in clauses]
        if unknown:
            issues.append(f"excluded clause: unknown ids {unknown!r}")
            continue
        repeated = [value for value in clause_ids if value in seen]
        if repeated:
            issues.append(
                f"excluded clause: ids already covered {repeated!r}")
            continue
        owner = str(record.get("owner") or "unknown").strip().lower()
        reason = str(record.get("reason") or "").strip()
        if owner not in ("repository", "technical", "none", "unknown"):
            issues.append(f"excluded clause: invalid owner {owner!r}")
            owner = "unknown"
        if not reason:
            issues.append("excluded clause: missing reason")
            continue
        seen.update(clause_ids)
        excluded.append({
            "clause_ids": clause_ids,
            "owner": owner,
            "reason": reason,
        })

    order = {
        clause_id: index
        for index, clause_id in enumerate(clauses)
    }

    def first_clause(record):
        return min(
            (order.get(value, 10**9) for value in record["clause_ids"]),
            default=10**9,
        )

    capabilities.sort(key=lambda item: (
        first_clause(item), item["capability"].casefold()))
    technical.sort(key=lambda item: (
        first_clause(item), item["concern"].casefold()))
    excluded.sort(key=lambda item: (
        min(order.get(value, 10**9) for value in item["clause_ids"]),
        item["reason"].casefold()))
    for index, item in enumerate(capabilities, start=1):
        item["id"] = f"C{index}"
    for index, item in enumerate(technical, start=1):
        item["id"] = f"T{index}"

    missing = sorted(
        actionable - seen,
        key=lambda value: order.get(value, 10**9),
    )
    for clause_id in missing:
        issues.append(f"actionable clause {clause_id} is not covered")
    covered = len(actionable & seen)
    coverage = {
        "expected": len(actionable),
        "covered": covered,
        "missing": missing,
        "ratio": (covered / len(actionable)) if actionable else 1.0,
    }
    normalized = {
        "capabilities": capabilities,
        "technical_concerns": technical,
        "excluded_clauses": excluded,
        "coverage": coverage,
    }
    if log is not None:
        for issue in issues:
            log.write(f"[!] capability plan: {issue}")
        log.write(
            f"[ok] capability plan: covered {covered}/{len(actionable)} "
            "actionable clause(s)")
    return normalized, issues
