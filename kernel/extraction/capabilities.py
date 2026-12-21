"""Normalize capability plans against the deterministic clause inventory.

A capability plan is useful only when it can be traced back to the clauses it
implements.  This module gives every capability, technical concern and explicit
exclusion a ``clause_ids`` list, rejects unknown ids, and measures whether every
actionable clause is covered exactly once.
"""

from __future__ import annotations

from kernel.consistency.naming import normalize as name_normalize
from kernel.extraction import linguistics, specification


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


def _object_terms(source):
    parsed = linguistics.parse_requirements(source)
    record = parsed[0] if parsed else {}
    terms = set()
    for value in record.get("objects") or ():
        terms.update(
            name_normalize(token)
            for token in linguistics.content_tokens(str(value))
            if name_normalize(token)
        )
    return terms


def _capability_components(inventory):
    """Group capability clauses that share a salient object.

    This is deterministic and intentionally conservative: only clauses already
    classified as capabilities participate.  Constraints and quality clauses
    keep their technical/excluded classification.
    """
    clauses = [
        clause for clause in inventory.get("clauses") or ()
        if isinstance(clause, dict) and clause.get("kind") == "capability"
    ]
    parent = {clause["id"]: clause["id"] for clause in clauses}

    def find(value):
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    terms = {
        clause["id"]: _object_terms(clause.get("source") or "")
        for clause in clauses
    }
    for index, left in enumerate(clauses):
        for right in clauses[index + 1:]:
            if terms[left["id"]] & terms[right["id"]]:
                union(left["id"], right["id"])
    # A clause split inside one sentence is a continuation, not an
    # independent capability.  Join it to the preceding capability clause
    # from the same sentence before component grouping.
    previous_by_sentence = {}
    for clause in clauses:
        source = str(clause.get("source") or "")
        sentence = str(clause.get("sentence") or source)
        previous = previous_by_sentence.get(sentence)
        if (previous and source and source != sentence
                and sentence.find(source) > 0):
            union(previous, clause["id"])
        previous_by_sentence[sentence] = clause["id"]
    groups = {}
    for clause in clauses:
        groups.setdefault(find(clause["id"]), []).append(clause["id"])
    return {
        clause_id: tuple(sorted(component, key=lambda value: (
            list(parent).index(value), value)))
        for component in groups.values()
        for clause_id in component
    }


def _canonical_label(clause_ids, clauses):
    """The capability label is a deterministic view of its clauses.

    Keeping the model's prose here would preserve the backend difference the
    clause layer just removed.  The source text is exact, stable, and already
    the authority for the capability.
    """
    sources = [
        str(clauses[clause_id].get("source") or "")
        for clause_id in clause_ids if clause_id in clauses
    ]
    return " | ".join(source for source in sources if source)


def _canonicalize_groups(capabilities):
    """Merge/split capability records so one component has one record."""
    grouped = {}
    for record in capabilities:
        component = record.get("_component")
        if component is None:
            component = tuple(record["clause_ids"])
        existing = grouped.get(component)
        if existing is None:
            grouped[component] = {
                **record,
                "clause_ids": list(record["clause_ids"]),
            }
        else:
            existing["clause_ids"] = sorted(
                set(existing["clause_ids"]) | set(record["clause_ids"]))
    return list(grouped.values())


def normalize(payload, inventory, log=None, complete_missing=False):
    """Return ``(normalized_body, issues)`` with clause coverage.

    With ``complete_missing`` the clause inventory's actionable kinds are
    authoritative: capability and constraint clauses the model omitted are
    still placed deterministically so coverage cannot depend on generation
    luck.  The default keeps the historical strict coverage report for callers
    that are inspecting a raw plan.
    """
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

    def clause_ids_for(record, label, allowed):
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
            if clauses[value].get("kind") not in allowed
        ]
        if invalid:
            issues.append(
                f"{label}: clause_ids with invalid kind {invalid!r}")
            return []
        repeated = [value for value in clause_ids if value in seen]
        if repeated:
            issues.append(
                f"{label}: clause ids already covered {repeated!r}")
            return []
        return clause_ids

    # A mixed capability/constraint record must not erase its valid capability
    # and its constraints.  Split the record deterministically: keep the
    # capability-kind ids in the capability, and route the remaining actionable
    # ids to the concern/exclusion stages that own them.
    declared_technical = set()
    for record in body.get("technical_concerns") or ():
        if isinstance(record, dict):
            declared_technical.update(_ids(record.get("clause_ids")))
    declared_excluded = set()
    for record in body.get("excluded_clauses") or ():
        if isinstance(record, dict):
            declared_excluded.update(
                _ids(record.get("clause_ids") or record.get("clause_id")))
    rescued_technical = []
    rescued_excluded = []

    capabilities = []
    for record in body.get("capabilities") or ():
        if not isinstance(record, dict):
            continue
        label = f"capability {record.get('id')}"
        text = str(record.get("capability") or "").strip()
        raw_ids = _ids(record.get("clause_ids"))
        if not raw_ids:
            issues.append(f"{label}: missing clause_ids")
            continue
        unknown = [value for value in raw_ids if value not in clauses]
        if unknown:
            issues.append(f"{label}: unknown clause_ids {unknown!r}")
            raw_ids = [value for value in raw_ids if value in clauses]
        capability_ids = [
            value for value in raw_ids
            if clauses[value].get("kind") == "capability"
        ]
        constraints = [
            value for value in raw_ids
            if clauses[value].get("kind") == "constraint"
        ]
        other_invalid = [
            value for value in raw_ids
            if value not in capability_ids and value not in constraints
        ]
        repeated = [value for value in capability_ids if value in seen]
        if repeated:
            issues.append(f"{label}: clause ids already covered {repeated!r}")
            capability_ids = [
                value for value in capability_ids if value not in seen
            ]
        if constraints:
            new_constraints = [
                value for value in constraints
                if value not in declared_technical
                and value not in declared_excluded
                and value not in seen
            ]
            if new_constraints:
                rescued_technical.append({
                    "id": None,
                    "clause_ids": new_constraints,
                    "concern": " | ".join(
                        clauses[value].get("source") or ""
                        for value in new_constraints),
                    "kind": "validation",
                    "evidence": "constraint clause(s) split from capability",
                    "handled_by": "business policy",
                })
        if other_invalid:
            new_excluded = [
                value for value in other_invalid
                if value not in declared_excluded and value not in seen
            ]
            if new_excluded:
                rescued_excluded.append({
                    "clause_ids": new_excluded,
                    "owner": "none",
                    "reason": "non-actionable clause split from capability",
                })
        if not text:
            issues.append(f"{label}: empty text")
        if not capability_ids:
            continue
        seen.update(capability_ids)
        capabilities.append({
            "id": record.get("id"),
            "clause_ids": capability_ids,
            "capability": text,
            "evidence": str(record.get("evidence") or ""),
        })

    body = dict(body)
    if rescued_technical:
        body["technical_concerns"] = list(
            body.get("technical_concerns") or ()) + rescued_technical
    if rescued_excluded:
        body["excluded_clauses"] = list(
            body.get("excluded_clauses") or ()) + rescued_excluded

    technical = []
    for record in body.get("technical_concerns") or ():
        if not isinstance(record, dict):
            continue
        text = str(record.get("concern") or "").strip()
        clause_ids = clause_ids_for(
            record, f"technical concern {record.get('id')}",
            {"capability", "constraint"})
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

    # A constraint is a technical/policy concern, never a capability.  If the
    # model put it in excluded_clauses, make the classification deterministic:
    # constraints become technical concerns, while non-constraint exclusions
    # (CRUD/quality) remain exclusions.
    constraint_ids = {
        clause_id for clause_id, clause in clauses.items()
        if clause.get("kind") == "constraint"
    }
    converted = []
    remaining_excluded = []
    for record in excluded:
        constrained = [
            value for value in record["clause_ids"]
            if value in constraint_ids
        ]
        rest = [
            value for value in record["clause_ids"]
            if value not in constraint_ids
        ]
        if constrained:
            converted.append({
                "id": None,
                "clause_ids": constrained,
                "concern": " | ".join(
                    clauses[value].get("source") or ""
                    for value in constrained),
                "kind": "validation",
                "evidence": "constraint clause(s)",
                "handled_by": "business policy",
            })
        if rest:
            remaining_excluded.append({**record, "clause_ids": rest})
    technical.extend(converted)
    excluded = remaining_excluded

    # A model may put the continuation of a capability sentence in
    # excluded_clauses/technical_concerns while another backend keeps it in
    # the capability.  A continuation clause belongs to the preceding
    # capability in the same sentence; move it back deterministically.
    continuation = {}
    previous_by_sentence = {}
    for clause_id, clause in clauses.items():
        if clause.get("kind") != "capability":
            continue
        source = str(clause.get("source") or "")
        sentence = str(clause.get("sentence") or source)
        previous = previous_by_sentence.get(sentence)
        if (previous and source and source != sentence
                and sentence.find(source) > 0):
            continuation[clause_id] = previous
        previous_by_sentence[sentence] = clause_id
    capability_by_clause = {
        value: record for record in capabilities
        for value in record["clause_ids"]
    }
    for clause_id, previous in continuation.items():
        if clause_id in capability_by_clause:
            continue
        target = capability_by_clause.get(previous)
        if target is None:
            continue
        moved = False
        cleaned_excluded = []
        for record in excluded:
            if clause_id in record["clause_ids"] and not moved:
                target["clause_ids"].append(clause_id)
                target["clause_ids"] = sorted(
                    set(target["clause_ids"]),
                    key=lambda value: list(clauses).index(value)
                    if value in clauses else 10**9,
                )
                capability_by_clause[clause_id] = target
                moved = True
                record = {
                    **record,
                    "clause_ids": [
                        value for value in record["clause_ids"]
                        if value != clause_id
                    ],
                }
                if not record["clause_ids"]:
                    continue
            cleaned_excluded.append(record)
        excluded = cleaned_excluded
        cleaned_technical = []
        for record in technical:
            if clause_id in record["clause_ids"] and not moved:
                target["clause_ids"].append(clause_id)
                target["clause_ids"] = sorted(
                    set(target["clause_ids"]),
                    key=lambda value: list(clauses).index(value)
                    if value in clauses else 10**9,
                )
                capability_by_clause[clause_id] = target
                moved = True
                record = {
                    **record,
                    "clause_ids": [
                        value for value in record["clause_ids"]
                        if value != clause_id
                    ],
                }
                if not record["clause_ids"]:
                    continue
            cleaned_technical.append(record)
        technical = cleaned_technical

    # If a continuation clause is kept as a capability, its parent clause in
    # the same sentence belongs to the same capability even when the model
    # placed the parent in excluded/technical.
    for child, parent in continuation.items():
        target = capability_by_clause.get(child)
        if target is None or parent in capability_by_clause:
            continue
        moved = False
        for field in ("excluded", "technical"):
            records = excluded if field == "excluded" else technical
            kept = []
            for record in records:
                if parent in record["clause_ids"] and not moved:
                    target["clause_ids"].append(parent)
                    target["clause_ids"] = sorted(
                        set(target["clause_ids"]),
                        key=lambda value: list(clauses).index(value)
                        if value in clauses else 10**9,
                    )
                    capability_by_clause[parent] = target
                    moved = True
                    record = {
                        **record,
                        "clause_ids": [
                            value for value in record["clause_ids"]
                            if value != parent
                        ],
                    }
                    if not record["clause_ids"]:
                        continue
                kept.append(record)
            if field == "excluded":
                excluded = kept
            else:
                technical = kept

    for child, parent in continuation.items():
        if (clauses.get(parent, {}).get("kind") != "capability"
                or clauses.get(child, {}).get("kind") != "capability"):
            continue
        if parent in capability_by_clause or child in capability_by_clause:
            continue
        for field in ("excluded", "technical"):
            records = excluded if field == "excluded" else technical
            kept = []
            for record in records:
                remaining = [
                    value for value in record["clause_ids"]
                    if value not in (parent, child)
                ]
                if remaining:
                    kept.append({**record, "clause_ids": remaining})
            if field == "excluded":
                excluded = kept
            else:
                technical = kept
        record = {
            "id": None,
            "clause_ids": [parent, child],
            "capability": "",
            "evidence": "sentence continuation",
        }
        capabilities.append(record)
        capability_by_clause[parent] = record
        capability_by_clause[child] = record

    # A partial capability clause with no object is a numbered-list fragment
    # (for example `2.` from a requirements list), not a capability.  Exclude
    # it deterministically instead of letting a model create empty C2/C3 items.
    incomplete_ids = {
        clause_id for clause_id, clause in clauses.items()
        if clause.get("kind") == "capability"
        and clause.get("status") != "complete"
    }
    if incomplete_ids:
        def strip_incomplete(records):
            kept = []
            for record in records:
                remaining = [
                    value for value in record["clause_ids"]
                    if value not in incomplete_ids
                ]
                if remaining:
                    kept.append({**record, "clause_ids": remaining})
            return kept

        capabilities = strip_incomplete(capabilities)
        technical = strip_incomplete(technical)
        excluded = strip_incomplete(excluded)
        excluded.append({
            "clause_ids": sorted(
                incomplete_ids,
                key=lambda value: list(clauses).index(value)
                if value in clauses else 10**9),
            "owner": "none",
            "reason": "non-actionable incomplete capability clause",
        })
        seen.update(incomplete_ids)

    # Plain CRUD is a repository instruction, never a business capability and
    # never a technical concern.  Move every clause that explicitly names CRUD
    # to the repository exclusion, splitting it out of a mixed record.
    crud_ids = {
        clause_id for clause_id, clause in clauses.items()
        if any(
            "crud" in {
                name_normalize(value)
                for value in linguistics.content_tokens(str(obj))
            }
            for obj in (clause.get("objects") or ())
        )
    }
    if crud_ids:
        already_excluded = {
            value for record in excluded for value in record["clause_ids"]
        }
        moved_crud = set()

        def move_crud(removed):
            new = [
                value for value in removed
                if value not in already_excluded
                and value not in moved_crud
            ]
            if new:
                moved_crud.update(new)
                excluded.append({
                    "clause_ids": new,
                    "owner": "repository",
                    "reason": "CRUD operations belong to the repository",
                })

        remaining = []
        for record in capabilities:
            kept = [
                value for value in record["clause_ids"]
                if value not in crud_ids
            ]
            removed = [
                value for value in record["clause_ids"]
                if value in crud_ids
            ]
            move_crud(removed)
            if kept:
                remaining.append({**record, "clause_ids": kept})
        capabilities = remaining
        remaining_technical = []
        for record in technical:
            kept = [
                value for value in record["clause_ids"]
                if value not in crud_ids
            ]
            removed = [
                value for value in record["clause_ids"]
                if value in crud_ids
            ]
            move_crud(removed)
            if kept:
                remaining_technical.append({**record, "clause_ids": kept})
        technical = remaining_technical

    # Persistence is a technical concern, never a business capability.  A
    # clause that names persistence explicitly is moved out of capabilities
    # even when a model classified it as one.
    persistence_ids = {
        clause_id for clause_id, clause in clauses.items()
        if any(
            "persistence" in {
                name_normalize(value)
                for value in linguistics.content_tokens(str(obj))
            }
            for obj in (clause.get("objects") or ())
        )
        or "between executions" in str(clause.get("source") or "").lower()
    }
    if persistence_ids:
        def strip_persistence(records):
            kept = []
            for record in records:
                remaining = [
                    value for value in record["clause_ids"]
                    if value not in persistence_ids
                ]
                if remaining:
                    kept.append({**record, "clause_ids": remaining})
            return kept

        capabilities = strip_persistence(capabilities)
        technical = strip_persistence(technical)
        excluded = strip_persistence(excluded)
        for clause_id in sorted(
                persistence_ids,
                key=lambda value: list(clauses).index(value)):
            technical.append({
                "id": None,
                "clause_ids": [clause_id],
                "concern": str(clauses[clause_id].get("source") or ""),
                "kind": "persistence",
                "evidence": "persistence clause",
                "handled_by": "repository",
            })

    # The clause inventory's kind is authoritative for capability-kind
    # clauses.  If the model filed such a clause under technical_concerns,
    # bring it back to the capability path so it joins (or forms) its
    # deterministic capability component.  Persistence is the deterministic
    # exception and stays in technical_concerns.
    kept_technical = []
    for record in technical:
        record_kind = str(record.get("kind") or "other").strip().lower()
        if record_kind == "persistence" or all(
                value in persistence_ids for value in record["clause_ids"]):
            kept_technical.append(record)
            continue
        moved = [
            value for value in record["clause_ids"]
            if clauses.get(value, {}).get("kind") == "capability"
            and value not in persistence_ids
        ]
        kept = [
            value for value in record["clause_ids"]
            if value not in moved
        ]
        if moved:
            capabilities.append({
                "id": None,
                "clause_ids": moved,
                "capability": "",
                "evidence": "capability clause moved from technical concern",
            })
        if kept:
            kept_technical.append({**record, "clause_ids": kept})
    technical = kept_technical

    # Context and quality clauses are never actionable.  Keep their exclusion
    # representation deterministic across backends instead of depending on
    # whether a model happened to emit an `excluded_clauses` entry for them.
    excluded_ids = {
        value for record in excluded for value in record["clause_ids"]
    }
    for clause_id, clause in clauses.items():
        if clause.get("kind") not in ("context", "quality"):
            continue
        if clause_id in seen or clause_id in excluded_ids:
            continue
        excluded.append({
            "clause_ids": [clause_id],
            "owner": "none",
            "reason": "non-actionable context or quality clause",
        })
        seen.add(clause_id)

    # Actionable clause kinds are authoritative. With complete_missing the
    # pipeline fills omitted constraint or capability clauses deterministically
    # instead of leaving a model omission as an uncovered hole.
    if complete_missing:
        for clause_id, clause in clauses.items():
            if clause_id in seen:
                continue
            kind = clause.get("kind")
            if kind == "constraint":
                technical.append({
                    "id": None,
                    "clause_ids": [clause_id],
                    "concern": str(clause.get("source") or ""),
                    "kind": "validation",
                    "evidence": "constraint clause(s)",
                    "handled_by": "business policy",
                })
                seen.add(clause_id)
            elif kind == "capability":
                capabilities.append({
                    "id": None,
                    "clause_ids": [clause_id],
                    "capability": "",
                    "evidence": "capability clause",
                })
                seen.add(clause_id)

    # Technical concerns are canonicalized per clause.  Whether the model
    # grouped several constraints into one concern is a presentation choice;
    # one record per covered clause keeps the plan comparable across backends.
    split_technical = []
    for record in technical:
        clause_ids = list(record.get("clause_ids") or ())
        if len(clause_ids) <= 1:
            split_technical.append(record)
            continue
        for clause_id in clause_ids:
            split_technical.append({**record, "clause_ids": [clause_id]})
    technical = split_technical

    order = {
        clause_id: index
        for index, clause_id in enumerate(clauses)
    }

    components = _capability_components(inventory)
    split = []
    for record in capabilities:
        by_component = {}
        for clause_id in record["clause_ids"]:
            component = components.get(clause_id, (clause_id,))
            by_component.setdefault(component, []).append(clause_id)
        for component, clause_ids in by_component.items():
            split.append({
                **record,
                "clause_ids": sorted(clause_ids),
                "_component": component,
            })
    capabilities = _canonicalize_groups(split)
    for record in capabilities:
        record.pop("_component", None)
        record["capability"] = _canonical_label(
            record["clause_ids"], clauses)
        record["evidence"] = "clauses: " + ", ".join(record["clause_ids"])

    for record in technical:
        record["concern"] = _canonical_label(
            record["clause_ids"], clauses)
    for record in excluded:
        kinds = {
            clauses[value].get("kind")
            for value in record["clause_ids"] if value in clauses
        }
        if kinds and kinds <= {"context", "quality"}:
            record["owner"] = "none"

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
