#!/usr/bin/env python3
"""Compare legacy extract_arch output against the clean-room reference corpus.

This is a semantic audit, not a byte diff.  The reference leaves decisions open
and uses its own vocabulary; this script projects the legacy documents into a
comparable shape, checks explicit model/contract coverage, flags fields that
the legacy pipeline has no structured place for, and writes a review sheet for
each open decision.

It intentionally never decides which decision option the reference should
prefer.  It reports what the legacy output can and cannot demonstrate.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kernel.consistency.naming import normalize  # noqa: E402

STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when",
    "for", "to", "of", "in", "on", "at", "by", "with", "from", "as", "is",
    "are", "be", "been", "being", "was", "were", "must", "should", "can",
    "could", "will", "would", "may", "might", "shall", "it", "its", "this",
    "that", "these", "those", "their", "there", "they", "you", "your", "we",
    "our", "any", "all", "each", "every", "some", "such", "than", "so",
    "not", "no", "yes", "only", "also", "into", "is", "to", "must", "have",
    "has", "had", "do", "does", "did", "make", "makes", "made", "be",
})

VERB_CLASSES = {
    "add": "create", "insert": "create", "new": "create",
    "get": "read", "list": "read", "find": "read", "fetch": "read",
    "retrieve": "read", "load": "read", "show": "read",
    "search": "search", "filter": "search", "query": "search",
    "edit": "update", "modify": "update",
    "remove": "delete", "destroy": "delete",
    "generate": "generate",
}


def tokens(value: Any) -> list[str]:
    """Lower-case identifier/text tokens with simple singularisation."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value or ""))
    words = re.findall(r"[a-z0-9]+", text.lower())
    result = []
    for word in words:
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif (word.endswith("s") and len(word) > 3
              and not word.endswith(("ss", "us", "is"))):
            word = word[:-1]
        result.append(word)
    return result


def norm_key(value: Any) -> str:
    return "".join(tokens(value))


def significant_tokens(value: Any) -> set[str]:
    return {word for word in tokens(value)
            if word not in STOPWORDS and len(word) > 1}


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def load_legacy(directory: Path) -> dict:
    """Load the structured legacy documents into a compact legacy model."""
    docs = {}
    for path in directory.glob("*.json"):
        docs[path.name] = read_json(path, {})
    data_models = _list(_dict(docs.get("data_models.json", {})).get("data_models"))
    components = _dict(_dict(docs.get("components.json", {})).get("components"))
    service_doc = _dict(docs.get("service_contracts.json", {}).get("service_contracts"))
    # service_contracts.json is a list in old runs and possibly a dict in some.
    if not service_doc and isinstance(docs.get("service_contracts.json"), dict):
        raw = docs["service_contracts.json"]
        service_contracts = _list(raw.get("service_contracts") or raw.get("services"))
    else:
        service_contracts = _list(docs.get("service_contracts.json", {}).get("service_contracts")
                                  if isinstance(docs.get("service_contracts.json"), dict)
                                  else [])
    ports = _dict(_dict(docs.get("persistence_ports.json", {})).get("persistence_ports"))
    repositories = _list(ports.get("repositories"))
    method_contracts = _list(_dict(docs.get("method_contracts.json", {})).get("method_contracts"))
    invariants = _list(_dict(docs.get("invariants.json", {})).get("invariants"))
    errors = _list(_dict(docs.get("errors.json", {})).get("errors"))
    adapters = _list(_dict(docs.get("interaction_adapters.json", {})).get("interaction_adapters"))

    entities: dict[str, dict] = {}
    fields_by_entity: dict[str, dict[str, dict]] = {}
    relations = []
    for model in data_models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        name = str(model["name"])
        key = norm_key(name)
        fields = {}
        for field in _list(model.get("fields")):
            if not isinstance(field, dict) or not field.get("name"):
                continue
            fname = str(field["name"])
            f = {
                "name": fname,
                "type": field.get("type"),
                "required": not bool(field.get("nullable", True)),
                "nullable": bool(field.get("nullable", False)),
                "unique": bool(field.get("unique", False)),
                "primary_key": bool(field.get("primary_key", False)),
                "foreign_key": field.get("foreign_key"),
            }
            fields[norm_key(fname)] = f
            fk = field.get("foreign_key")
            if isinstance(fk, dict) and fk.get("target_entity"):
                relations.append({
                    "from": name,
                    "field": fname,
                    "to": str(fk["target_entity"]),
                    "cardinality": fk.get("relationship"),
                })
        entities[key] = {"name": name, "fields": fields, "source": model}
        fields_by_entity[key] = fields

    legacy_ops = []
    seen = set()
    for holder in service_contracts:
        if not isinstance(holder, dict):
            continue
        hname = holder.get("service_name") or holder.get("name") or ""
        for method in _list(holder.get("methods")):
            if not isinstance(method, dict) or not method.get("name"):
                continue
            marker = (str(hname), str(method["name"]))
            if marker in seen:
                continue
            seen.add(marker)
            legacy_ops.append({
                "holder": str(hname),
                "method": str(method["name"]),
                "role": "repository" if "repository" in str(hname).lower() else "service",
                "params": _list(method.get("params")),
                "returns": method.get("return_type"),
                "raises": _list(method.get("raises")),
                "description": method.get("description") or "",
            })
    for holder in repositories:
        if not isinstance(holder, dict):
            continue
        hname = holder.get("interface_name") or holder.get("name") or ""
        for method in _list(holder.get("methods")):
            if not isinstance(method, dict) or not method.get("name"):
                continue
            marker = (str(hname), str(method["name"]))
            if marker in seen:
                continue
            seen.add(marker)
            legacy_ops.append({
                "holder": str(hname),
                "method": str(method["name"]),
                "role": "repository",
                "params": _list(method.get("params")),
                "returns": method.get("return_type") or method.get("returns"),
                "raises": _list(method.get("raises")),
                "description": method.get("description") or "",
            })

    # Index method contracts by normalized (holder, method).
    contract_by_key = {}
    for contract in method_contracts:
        if not isinstance(contract, dict):
            continue
        key = (norm_key(contract.get("holder")), norm_key(contract.get("method")))
        contract_by_key.setdefault(key, []).append(contract)

    return {
        "directory": str(directory),
        "docs": docs,
        "data_models": data_models,
        "entities": entities,
        "relations": relations,
        "components": components,
        "service_contracts": service_contracts,
        "ports": ports,
        "repositories": repositories,
        "legacy_ops": legacy_ops,
        "method_contracts": method_contracts,
        "contract_by_key": contract_by_key,
        "invariants": invariants,
        "errors": errors,
        "adapters": adapters,
    }


def entity_lookup(legacy: dict, entity_name: str) -> tuple[str | None, dict | None]:
    key = norm_key(entity_name)
    if key in legacy["entities"]:
        return key, legacy["entities"][key]
    # tolerate a plural/singular variant if normalisation missed it
    for other_key, entity in legacy["entities"].items():
        if other_key == key:
            return other_key, entity
    return None, None


def field_matches(ref_field: dict, legacy_field: dict, entity_ref: str = "") -> bool:
    rname = norm_key(ref_field.get("name"))
    lname = norm_key(legacy_field.get("name"))
    if rname == lname:
        return True
    if ref_field.get("primary_key") and legacy_field.get("primary_key"):
        return True
    if rname == "id" and legacy_field.get("primary_key"):
        return True
    if ref_field.get("primary_key") and lname == "id":
        return True
    if ref_field.get("primary_key") and lname == norm_key(entity_ref) + "id":
        return True
    return False


def op_canonical_tokens(name: str, holder: str = "") -> set[str]:
    """Canonical token set for an operation or legacy holder.method."""
    raw = tokens(name)
    out = set()
    for word in raw:
        if word in STOPWORDS or word in {"all", "one", "by", "for"}:
            continue
        out.add(VERB_CLASSES.get(word, word))
    for word in tokens(holder):
        if word in {"repository", "service", "manager", "handler", "repo",
                    "controller", "adapter"}:
            continue
        if word in STOPWORDS:
            continue
        out.add(VERB_CLASSES.get(word, word))
    return out


def match_legacy_operations(ref_op: dict, legacy_ops: list[dict]) -> list[dict]:
    ref_tokens = op_canonical_tokens(str(ref_op.get("name") or ""))
    if not ref_tokens:
        return []
    exact = []
    for op in legacy_ops:
        legacy_tokens = op_canonical_tokens(op["method"], op["holder"])
        if ref_tokens <= legacy_tokens:
            exact.append(op)
    return exact


def contract_matches(legacy: dict, ref_op: dict) -> list[tuple[dict, dict | None]]:
    """Return matched legacy ops paired with their method-contract if present."""
    matches = match_legacy_operations(ref_op, legacy["legacy_ops"])
    result = []
    for op in matches:
        key = (norm_key(op["holder"]), norm_key(op["method"]))
        contracts = legacy["contract_by_key"].get(key) or []
        if contracts:
            result.append((op, contracts[0]))
        else:
            result.append((op, None))
    return result


def _is_crud_method(name: str) -> bool:
    return norm_key(name) in {
        "create", "readall", "readone", "read", "list", "update",
        "delete", "remove", "readallproducts", "read",
    }


def _effect_target_key(target: Any) -> str:
    return norm_key(str(target or "").split(".")[-1])


def _effect_entity_key(target: Any) -> str:
    head = str(target or "").split(".")[0]
    return norm_key(head)


def _effect_op_match(ref_op: str, legacy_op: str) -> bool:
    a, b = str(ref_op or ""), str(legacy_op or "")
    if a == b:
        return True
    if a in {"restore", "increment"} and b in {"restore", "increment"}:
        return True
    return False


def check_operation_contract(ref_op: dict, legacy: dict) -> dict:
    matched = contract_matches(legacy, ref_op)
    if not matched:
        ref_tokens = op_canonical_tokens(str(ref_op.get("name") or ""))
        if ("manage" in ref_tokens or "handle" in ref_tokens):
            return {
                "status": "decision_dependent",
                "matched_legacy": [],
                "contract_record": False,
                "gaps": ["vague_operation_resolved_by_decision"],
            }
        if "transition" in ref_tokens or "process" in ref_tokens:
            return {
                "status": "needs_review",
                "matched_legacy": [],
                "contract_record": False,
                "gaps": ["operation_requires_semantic_mapping"],
            }
        return {
            "status": "missing",
            "matched_legacy": [],
            "contract_record": False,
            "gaps": [],
        }
    matched_names = [f'{m["holder"]}.{m["method"]}' for m, _ in matched]
    structured = any(c is not None for _, c in matched)
    contracts = [c for _, c in matched if c is not None]
    gaps = []
    effects = _list(ref_op.get("effects"))
    preconditions = _list(ref_op.get("preconditions"))
    errors = _list(ref_op.get("errors"))
    atomicity = ref_op.get("atomicity")
    if atomicity == "required":
        # No legacy extraction document carries an atomicity contract field.
        gaps.append("atomicity_required_not_structured")

    crud_implicit = any(_is_crud_method(m["method"]) for m, _ in matched)
    if effects:
        uncovered = []
        for effect in effects:
            eop = str(effect.get("op") or "")
            etarget = _effect_target_key(effect.get("target"))
            covered = False
            for contract in contracts:
                for le in _list(contract.get("effects")):
                    if not isinstance(le, dict):
                        continue
                    legacy_target = le.get("target")
                    if (_effect_op_match(eop, str(le.get("op") or ""))
                            and (not etarget
                                 or etarget == _effect_target_key(legacy_target)
                                 or etarget == _effect_entity_key(legacy_target)
                                 or etarget == norm_key(str(effect.get("target") or "")))):
                        covered = True
                for created in _list(contract.get("creates")):
                    if isinstance(created, dict) and eop == "create":
                        cls = str(created.get("class") or created.get("target") or "")
                        if not etarget or etarget == _effect_target_key(cls):
                            covered = True
            if eop == "create" and crud_implicit:
                covered = True
            if eop in {"set", "delete"} and crud_implicit:
                covered = True
            if not covered:
                uncovered.append(effect.get("target") or eop)
        if uncovered:
            gaps.append("effects_not_structured: " + ", ".join(map(str, uncovered)))
    if preconditions and not any(_list(c.get("preconditions")) for c in contracts):
        gaps.append("preconditions_not_structured")
    explicit_errors = [str(e.get("error_name")) for e in errors
                       if isinstance(e, dict) and e.get("error_name")]
    if explicit_errors:
        legacy_raises = {str(x) for matched_op, _contract in matched
                         for x in _list(matched_op.get("raises"))}
        registry = {str(e.get("name")) for e in legacy["errors"]
                    if isinstance(e, dict) and e.get("name")}
        missing = [name for name in explicit_errors
                   if name not in legacy_raises and name not in registry]
        if missing:
            gaps.append("explicit_errors_missing: " + ", ".join(missing))
    if (ref_op.get("reads") or ref_op.get("writes")) and not structured and not crud_implicit:
        gaps.append("reads_writes_not_structured")
    return {
        "status": "matched_with_gaps" if gaps else "matched",
        "matched_legacy": matched_names,
        "contract_record": structured,
        "gaps": gaps,
    }


def resolve_entity_aliases(ref: dict, legacy: dict) -> dict[str, str]:
    """Infer probable legacy aliases for missing reference entities.

    Only used when the exact name is missing and the relation target signature
    plus field names make one extra legacy entity an unambiguous structural
    equivalent (for example OrderLine <-> OrderItem or OrderItem <-> OrderProduct).
    """
    ref_entities = {str(e.get("name")): e for e in _list(ref["model"].get("entities"))}
    ref_found = {name for name in ref_entities if entity_lookup(legacy, name)[1] is not None}
    legacy_names = {e["name"] for e in legacy["entities"].values()}
    extra = [name for name in legacy_names
             if norm_key(name) not in {norm_key(n) for n in ref_entities}]
    aliases = {}
    for name in ref_entities:
        if name in ref_found:
            continue
        ref_targets = {
            norm_key(r.get("to"))
            for r in _list(ref["model"].get("relations"))
            if norm_key(r.get("from")) == norm_key(name)
        }
        ref_fields = {
            norm_key(f.get("name"))
            for f in _list(ref_entities[name].get("fields"))
        }
        candidates = []
        for candidate in extra:
            leg_targets = {
                norm_key(r.get("to"))
                for r in legacy["relations"]
                if norm_key(r.get("from")) == norm_key(candidate)
            }
            lentity = legacy["entities"][norm_key(candidate)]
            leg_fields = set(lentity["fields"].keys())
            if ref_targets and ref_targets != leg_targets:
                continue
            overlap = len(ref_fields & leg_fields)
            if overlap < min(2, len(ref_fields)):
                continue
            candidates.append((overlap, candidate))
        if len(candidates) == 1:
            aliases[name] = candidates[0][1]
    return aliases


def check_model(ref: dict, legacy: dict) -> dict:
    entity_status = []
    field_status = []
    matched_entities = {}
    matched_fields = {}
    aliases = resolve_entity_aliases(ref, legacy)
    for entity in _list(ref["model"].get("entities")):
        name = str(entity.get("name") or "")
        lkey, lentity = entity_lookup(legacy, name)
        if lentity is None and name in aliases:
            lkey, lentity = entity_lookup(legacy, aliases[name])
        found = lentity is not None
        entity_status.append({"name": name, "origin": entity.get("origin"),
                              "present": found, "legacy_name": lentity["name"] if lentity else None,
                              "aliased": bool(lentity and lentity["name"] != name)})
        matched_entities[name] = found
        lfields = lentity["fields"] if lentity else {}
        used_legacy_fields = set()
        for field in _list(entity.get("fields")):
            fname = str(field.get("name") or "")
            matches = [lf for lf in lfields.values()
                       if field_matches(field, lf, name)]
            present = bool(matches)
            if present:
                used_legacy_fields.update(id(m) for m in matches)
            status = {
                "entity": name,
                "field": fname,
                "origin": field.get("origin"),
                "decision_ref": field.get("decision_ref"),
                "present": present,
                "legacy_names": [m["name"] for m in matches],
            }
            field_status.append(status)
            matched_fields[f"{name}.{fname}"] = status
        if lentity:
            extras = [lf["name"] for lf in lentity["fields"].values()
                      if id(lf) not in used_legacy_fields]
        else:
            extras = []
        if extras:
            entity_status[-1]["extra_fields"] = extras
    resolved_legacy_names = {
        norm_key((e.get("legacy_name") or e.get("name")))
        for e in entity_status if e.get("present")
    }
    extra_entities = [e["name"] for e in legacy["entities"].values()
                      if norm_key(e["name"]) not in resolved_legacy_names]

    relation_status = []
    legacy_relations = legacy["relations"]
    matched_legacy_rel = set()
    for rel in _list(ref["model"].get("relations")):
        from_name = str(rel.get("from") or "")
        to_name = str(rel.get("to") or "")
        fkey, fentity = entity_lookup(legacy, aliases.get(from_name, from_name))
        tkey, tentity = entity_lookup(legacy, aliases.get(to_name, to_name))
        found = False
        match_index = None
        for index, lrel in enumerate(legacy_relations):
            if not fentity or not tentity:
                continue
            if norm_key(lrel["from"]) != norm_key(fentity["name"]):
                continue
            if norm_key(lrel["to"]) != norm_key(tentity["name"]):
                continue
            # the field name can differ for a primary key alias; compare by token
            if norm_key(lrel["field"]) == norm_key(rel.get("field")):
                found = True
                match_index = index
                break
            ref_field = rel.get("field")
            if ref_field and norm_key(lrel["field"]) == norm_key(ref_field):
                found = True
                match_index = index
                break
        if found and match_index is not None:
            matched_legacy_rel.add(match_index)
        relation_status.append({
            "from": rel.get("from"), "field": rel.get("field"), "to": rel.get("to"),
            "cardinality": rel.get("cardinality"), "present": found,
            "legacy": legacy_relations[match_index] if found and match_index is not None else None,
        })
    extra_relations = [r for i, r in enumerate(legacy_relations)
                       if i not in matched_legacy_rel]

    enum_status = []
    for enum in _list(ref["model"].get("enums")):
        entity_name = str(enum.get("entity") or "")
        fkey, fentity = entity_lookup(legacy, entity_name)
        field_name = str(enum.get("field") or "")
        legacy_field = None
        if fentity:
            legacy_field = fentity["fields"].get(norm_key(field_name))
        present_field = legacy_field is not None
        enum_status.append({
            "name": enum.get("name"), "entity": entity_name, "field": field_name,
            "values": enum.get("values") or [], "field_present": present_field,
            "values_structured": False,
            "status": "field_present_values_not_structured" if present_field else "missing",
        })

    return {
        "entity_status": entity_status,
        "entity_aliases": aliases,
        "field_status": field_status,
        "matched_fields": matched_fields,
        "matched_entities": matched_entities,
        "extra_entities": extra_entities,
        "relations": relation_status,
        "extra_relations": extra_relations,
        "enums": enum_status,
        "enum_support": "not_represented_in_legacy_schema",
    }


def check_invariants(ref: dict, legacy: dict) -> list[dict]:
    legacy_rules = [str(i.get("text") or "") for i in legacy["invariants"]
                    if isinstance(i, dict) and i.get("kind") == "rule"]
    result = []
    for inv in _list(ref.get("invariants")):
        statement = str(inv.get("statement") or "")
        rt = significant_tokens(statement)
        best_text, best_score = "", 0.0
        for text in legacy_rules:
            lt = significant_tokens(text)
            if not rt:
                continue
            score = len(rt & lt) / len(rt)
            if score > best_score:
                best_score, best_text = score, text
        result.append({
            "id": inv.get("id"), "statement": statement,
            "origin": inv.get("origin"),
            "status": "heuristic_match" if best_score >= 0.45 else "unverified",
            "score": round(best_score, 2), "best_legacy_rule": best_text[:300],
        })
    return result


STRUCTURED_DOCS = (
    "components.json", "data_models.json", "service_contracts.json",
    "persistence_ports.json", "method_contracts.json", "invariants.json",
    "errors.json", "interaction_adapters.json", "pattern_matches.json",
)
PROSE_DOCS = (
    "intentions.json", "clause_intentions.json", "canonical_intentions.json",
    "intent_candidates.json", "responsibilities.json", "capability_plan.json",
    "capability_services.json", "specification_audit.json",
)


def _search_docs(legacy: dict, needles: list[str], docs: tuple[str, ...]) -> bool:
    for name in docs:
        if name not in legacy["docs"]:
            continue
        text = json.dumps(legacy["docs"][name], ensure_ascii=False).lower()
        if any(n.lower() in text for n in needles):
            return True
    return False


def check_constraints(ref: dict, legacy: dict) -> list[dict]:
    components = legacy["components"]
    facade = _dict(_dict(components.get("facade")))
    persistence = _dict(_dict(components.get("persistence")))
    result = []
    for constraint in _list(ref.get("constraints")):
        kind = str(constraint.get("kind") or "")
        statement = str(constraint.get("statement") or "")
        low = statement.lower()
        status = "unverified"
        evidence = ""
        if kind == "runtime":
            needles = ["3.12"] if "3.12" in low else ["python"]
            if _search_docs(legacy, needles, STRUCTURED_DOCS):
                status = "matched"
                evidence = "found in structured docs"
            elif _search_docs(legacy, needles, PROSE_DOCS):
                status = "prose_only"
                evidence = "found only in prose/audit docs"
            else:
                status = "missing"
        elif kind == "persistence":
            needles = ["sqlite"] if "sqlite" in low else [w for w in tokens(statement) if w not in STOPWORDS]
            tech = str(persistence.get("technology") or "").lower()
            if any(n in tech for n in needles) or _search_docs(legacy, needles, STRUCTURED_DOCS):
                status = "matched"
                evidence = f"persistence technology={tech or 'unset'}"
            elif _search_docs(legacy, needles, PROSE_DOCS):
                status = "prose_only"
            else:
                status = "missing"
        elif kind == "interface":
            required = None
            if "cli" in low or "command line" in low or "command-line" in low:
                required = "cli"
            elif "gui" in low or "desktop" in low or "graphical" in low:
                required = "gui"
            elif "api" in low or "http" in low:
                required = "api"
            actual = str(facade.get("type") or "").lower()
            inv = _dict(facade.get("invocation"))
            commands = _list(inv.get("commands"))
            if required and required == actual:
                status = "matched"
                evidence = f"facade type={actual}"
            elif required and required == "cli" and commands:
                status = "matched"
                evidence = "CLI commands present"
            elif required and actual:
                status = "mismatch"
                evidence = f"required={required}, facade type={actual}"
            elif _search_docs(legacy, [low], PROSE_DOCS):
                status = "prose_only"
            else:
                status = "manual_review"
                evidence = f"facade type={actual or 'unknown'}"
        elif kind in {"architecture", "quality"}:
            # The legacy schema has no explicit constraint document; record
            # observable structural facts for a human review rather than
            # pretending a lexical match is a contract match.
            observed = {
                "service_layer": bool(legacy["service_contracts"]),
                "repository_layer": bool(legacy["repositories"]),
                "facade": bool(facade),
                "persistence": bool(persistence),
                "errors": len(legacy["errors"]),
                "method_contracts": len(legacy["method_contracts"]),
            }
            status = "manual_review"
            evidence = json.dumps(observed, sort_keys=True)
        else:
            if _search_docs(legacy, [low], STRUCTURED_DOCS):
                status = "matched"
            elif _search_docs(legacy, [low], PROSE_DOCS):
                status = "prose_only"
            else:
                status = "missing"
        result.append({
            "id": constraint.get("id"), "kind": kind,
            "statement": statement,
            "origin": constraint.get("origin"),
            "status": status, "evidence": evidence,
        })
    return result


def _constraint_lookup(results: list[dict]) -> dict[str, dict]:
    return {str(item.get("id")): item for item in results}


def check_obligations(ref: dict, model: dict, operations: dict,
                      invariants: list[dict], constraints: list[dict]) -> list[dict]:
    inv_by_id = {str(i.get("id")): i for i in invariants}
    con_by_id = _constraint_lookup(constraints)
    decisions = {str(d.get("id")) for d in _list(ref.get("decisions"))}
    out = []
    for obligation in _list(ref.get("obligations")):
        missing = []
        open_decisions = []
        unverified = []
        for raw_ref in _list(obligation.get("realized_by")):
            if ":" not in str(raw_ref):
                continue
            kind, value = str(raw_ref).split(":", 1)
            if kind == "entity":
                entry = next((e for e in model["entity_status"] if e["name"] == value), None)
                if entry and not entry["present"]:
                    missing.append(raw_ref)
                elif not entry:
                    unverified.append(raw_ref)
            elif kind == "field":
                f = model["matched_fields"].get(value)
                if f is None:
                    # a field reference can be to a candidate/reference field not
                    # listed in the reconciled map if the name differs; leave for review
                    unverified.append(raw_ref)
                elif not f["present"]:
                    if f.get("origin") == "candidate" or f.get("decision_ref"):
                        open_decisions.append(raw_ref)
                    else:
                        missing.append(raw_ref)
            elif kind == "relation":
                target = str(value).split("->", 1)
                if len(target) != 2:
                    unverified.append(raw_ref)
                else:
                    wanted_from, wanted_to = norm_key(target[0]), norm_key(target[1])
                    found = any(
                        r.get("present")
                        and norm_key(r.get("from")) == wanted_from
                        and norm_key(r.get("to")) == wanted_to
                        for r in model["relations"]
                    )
                    if not found:
                        missing.append(raw_ref)
            elif kind == "enum":
                entry = next((e for e in model["enums"] if e.get("name") == value), None)
                if entry is None or entry.get("status") == "missing":
                    missing.append(raw_ref)
                else:
                    unverified.append(raw_ref)
            elif kind == "constraint":
                c = con_by_id.get(value)
                if c is None:
                    unverified.append(raw_ref)
                elif c["status"] == "missing":
                    missing.append(raw_ref)
                elif c["status"] in {"prose_only", "manual_review", "mismatch"}:
                    unverified.append(raw_ref)
            elif kind == "operation":
                op = operations.get(value)
                if op is None or op.get("status") == "missing":
                    missing.append(raw_ref)
                elif op.get("status") in {"decision_dependent", "needs_review"}:
                    unverified.append(raw_ref)
            elif kind == "invariant":
                inv = inv_by_id.get(value)
                if inv is None or inv.get("status") != "verified":
                    # The comparator's token match is only a lead; it never
                    # turns an invariant into a proven match.
                    unverified.append(raw_ref)
            elif kind == "decision":
                if value not in decisions:
                    unverified.append(raw_ref)
                else:
                    open_decisions.append(raw_ref)
            else:
                unverified.append(raw_ref)
        if missing:
            status = "missing"
        elif unverified:
            status = "partial_or_unverified"
        elif open_decisions:
            status = "covered_with_open_decisions"
        else:
            status = "covered"
        out.append({
            "id": obligation.get("id"),
            "quote": obligation.get("quote"),
            "status": status,
            "missing_refs": missing,
            "unverified_refs": unverified,
            "open_decision_refs": open_decisions,
        })
    return out


def canonical_signature(legacy: dict) -> dict:
    """A deterministic, order-insensitive projection used for Mac/pod parity."""
    entities = {}
    for key, entity in legacy["entities"].items():
        entities[entity["name"]] = {
            "fields": sorted(
                ([f["name"], f.get("type"), bool(f.get("required")),
                  bool(f.get("unique")), bool(f.get("primary_key")),
                  _effect_target_key(_dict(f.get("foreign_key")).get("target_entity"))
                  if isinstance(f.get("foreign_key"), dict) else None]
                 for f in entity["fields"].values()),
                key=lambda x: str(x[0])),
        }
    relations = sorted(
        ([r.get("from"), r.get("field"), r.get("to"), r.get("cardinality")]
         for r in legacy["relations"]), key=lambda x: json.dumps(x, sort_keys=True))
    ops = sorted(
        ([op["holder"], op["method"],
          [[p.get("name"), p.get("type"), p.get("required")] for p in _list(op.get("params"))],
          op.get("returns"), _list(op.get("raises"))]
         for op in legacy["legacy_ops"]),
        key=lambda x: json.dumps(x, sort_keys=True))
    contracts = sorted(
        json.dumps(c, sort_keys=True, ensure_ascii=False)
        for c in legacy["method_contracts"])
    invariants = sorted(json.dumps(i, sort_keys=True, ensure_ascii=False)
                        for i in legacy["invariants"])
    errors = sorted(json.dumps(e, sort_keys=True, ensure_ascii=False)
                    for e in legacy["errors"])
    components = json.dumps(legacy["components"], sort_keys=True, ensure_ascii=False)
    return {
        "entities": entities, "relations": relations, "operations": ops,
        "method_contracts": contracts, "invariants": invariants,
        "errors": errors, "components": components,
    }


def parity_summary(mac: dict, pod: dict) -> dict:
    left, right = canonical_signature(mac), canonical_signature(pod)
    changed = [key for key in left if left[key] != right.get(key)]
    return {"identical": not changed, "changed_sections": changed}


def compare_prompt(ref: dict, legacy: dict, pod: dict | None = None) -> dict:
    model = check_model(ref, legacy)
    operations = {}
    for op in _list(ref.get("operations")):
        result = check_operation_contract(op, legacy)
        operations[str(op.get("name"))] = result
    invariants = check_invariants(ref, legacy)
    constraints = check_constraints(ref, legacy)
    obligations = check_obligations(ref, model, operations, invariants, constraints)

    missing_explicit_fields = [
        f for f in model["field_status"]
        if f["origin"] in {"explicit", "derived"} and not f["present"]
    ]
    candidate_fields = [f for f in model["field_status"]
                        if f["origin"] == "candidate"]
    missing_entities = [e for e in model["entity_status"] if not e["present"]]
    missing_operations = [name for name, value in operations.items()
                          if value["status"] == "missing"]
    decision_operations = [name for name, value in operations.items()
                           if value["status"] == "decision_dependent"]
    review_operations = [name for name, value in operations.items()
                         if value["status"] == "needs_review"]
    ops_with_gaps = [name for name, value in operations.items()
                     if value["status"] == "matched_with_gaps"]
    missing_relations = [r for r in model["relations"] if not r["present"]]
    missing_invariants = [i for i in invariants if i["status"] == "unverified"]
    constraints_missing = [c for c in constraints if c["status"] == "missing"]
    constraints_unverified = [c for c in constraints
                              if c["status"] in {"prose_only", "manual_review", "mismatch"}]
    obligations_missing = [o for o in obligations if o["status"] == "missing"]
    obligations_partial = [o for o in obligations if o["status"] == "partial_or_unverified"]
    return {
        "prompt_id": ref.get("prompt_id"),
        "model": model,
        "operations": operations,
        "invariants": invariants,
        "constraints": constraints,
        "obligations": obligations,
        "decision_review": [
            {
                "id": d.get("id"), "question": d.get("question"),
                "context": d.get("context"), "source": d.get("source"),
                "options": d.get("options"), "status": "open_review_required",
            }
            for d in _list(ref.get("decisions"))
        ],
        "summary": {
            "entities_total": len(model["entity_status"]),
            "entities_missing": len(missing_entities),
            "fields_total": len(model["field_status"]),
            "fields_missing_explicit": len(missing_explicit_fields),
            "fields_candidate": len(candidate_fields),
            "relations_total": len(model["relations"]),
            "relations_missing": len(missing_relations),
            "enums_total": len(model["enums"]),
            "operations_total": len(operations),
            "operations_missing": len(missing_operations),
            "operations_decision_dependent": len(decision_operations),
            "operations_needs_review": len(review_operations),
            "operations_with_contract_gaps": len(ops_with_gaps),
            "invariants_total": len(invariants),
            "invariants_unverified": len(missing_invariants),
            "constraints_total": len(constraints),
            "constraints_missing": len(constraints_missing),
            "constraints_unverified": len(constraints_unverified),
            "obligations_total": len(obligations),
            "obligations_missing": len(obligations_missing),
            "obligations_partial": len(obligations_partial),
            "extra_entities": model["extra_entities"],
            "extra_relations": model["extra_relations"],
            "missing_explicit_fields": [f"{f['entity']}.{f['field']}" for f in missing_explicit_fields],
            "missing_operations": missing_operations,
            "decision_dependent_operations": decision_operations,
            "review_operations": review_operations,
            "operations_with_contract_gap_details": ops_with_gaps,
            "missing_invariants": [i["id"] for i in missing_invariants],
            "missing_constraints": [c["id"] for c in constraints_missing],
            "missing_obligations": [o["id"] for o in obligations_missing],
        },
        "parity": parity_summary(legacy, pod) if pod is not None else None,
    }


def reference_paths(reference_root: Path) -> list[tuple[str, Path]]:
    found = []
    for path in sorted(reference_root.glob("*/*.json")):
        try:
            ref = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if ref.get("prompt_id"):
            found.append((str(ref["prompt_id"]), path))
    return found


def prompt_dir_for(root: Path, prompt_id: str) -> Path:
    # validation/prompt_20 -> prompt_20; zeroshot/prompt_x -> prompt_x; initial/prompt_x -> prompt_x
    return root / prompt_id.split("/", 1)[-1]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", help="legacy run directory containing prompt_* directories")
    parser.add_argument("--reference", default=str(ROOT / "reference" / "specs"))
    parser.add_argument("--other-root", default=None,
                        help="second legacy run directory (for example pod) for parity")
    parser.add_argument("--only", default=None,
                        help="comma-separated prompt ids or basenames")
    parser.add_argument("--output", default=None, help="JSON report path")
    args = parser.parse_args(argv)

    root = Path(args.root)
    other_root = Path(args.other_root) if args.other_root else None
    only = {item.strip() for item in args.only.split(",") if item.strip()} if args.only else None
    refs = reference_paths(Path(args.reference))
    report = {"root": str(root), "other_root": str(other_root) if other_root else None,
              "prompts": [], "summary": {}}
    aggregate = {
        "prompts": 0, "obligations_total": 0, "obligations_missing": 0,
        "obligations_partial": 0, "operations_total": 0, "operations_missing": 0,
        "operations_decision_dependent": 0, "operations_needs_review": 0,
        "operations_with_contract_gaps": 0, "entities_missing": 0,
        "fields_missing_explicit": 0, "invariants_unverified": 0,
        "constraints_missing": 0, "constraints_unverified": 0,
        "parity_identical": 0, "parity_checked": 0,
    }
    for prompt_id, path in refs:
        if only and prompt_id not in only and prompt_id.split("/", 1)[-1] not in only:
            continue
        legacy_dir = prompt_dir_for(root, prompt_id)
        if not legacy_dir.is_dir():
            report["prompts"].append({
                "prompt_id": prompt_id, "status": "missing_legacy_dir",
                "legacy_dir": str(legacy_dir),
            })
            continue
        ref = json.loads(path.read_text(encoding="utf-8"))
        legacy = load_legacy(legacy_dir)
        pod = None
        if other_root is not None:
            pod_dir = prompt_dir_for(other_root, prompt_id)
            pod = load_legacy(pod_dir) if pod_dir.is_dir() else None
        result = compare_prompt(ref, legacy, pod)
        result["status"] = "compared"
        report["prompts"].append(result)
        aggregate["prompts"] += 1
        s = result["summary"]
        for key in ("obligations_total", "operations_total"):
            aggregate[key] += s[key]
        for key in ("obligations_missing", "obligations_partial", "operations_missing",
                    "operations_decision_dependent", "operations_needs_review",
                    "operations_with_contract_gaps", "entities_missing",
                    "fields_missing_explicit", "invariants_unverified",
                    "constraints_missing", "constraints_unverified"):
            aggregate[key] += s[key]
        if result.get("parity") is not None:
            aggregate["parity_checked"] += 1
            if result["parity"]["identical"]:
                aggregate["parity_identical"] += 1
    report["summary"] = aggregate
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(json.dumps(aggregate, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
