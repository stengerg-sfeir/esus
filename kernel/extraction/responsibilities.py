"""Normalize responsibilities against the capability ids they belong to."""

from __future__ import annotations

from kernel.consistency.naming import normalize as name_normalize
from kernel.extraction import linguistics

KINDS = frozenset({
    "business_capability", "query", "validation",
    "error_handling", "transaction", "unknown",
})


def _supported(value, text):
    """Whether all tokens of a canonical phrase occur in a responsibility."""
    forms = linguistics.token_forms(str(value or ""))
    tokens = linguistics.content_tokens(str(text or ""))
    return bool(forms) and all(part & tokens for part in forms)


def _expected_intents(capabilities, intentions):
    """Canonical (verb, object) pairs each capability must account for."""
    by_clause = {}
    for item in intentions or ():
        if not isinstance(item, dict):
            continue
        clause_id = str(item.get("clause_id") or "").strip()
        verb = str(item.get("verb") or "").strip()
        obj = str(item.get("object") or "").strip()
        if clause_id and verb and obj:
            by_clause.setdefault(clause_id, []).append((verb, obj))
    expected = {}
    for capability in capabilities or ():
        if not isinstance(capability, dict):
            continue
        identifier = str(capability.get("id") or "").strip()
        clause_ids = capability.get("clause_ids") or ()
        if not identifier or not clause_ids:
            continue
        pairs = []
        seen = set()
        for clause_id in clause_ids:
            for pair in by_clause.get(str(clause_id), ()):
                if pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)
        if pairs:
            expected[identifier] = pairs
    return expected


def _capabilities(capabilities):
    return {
        item.get("id"): item for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    }


def _clause_ids(value):
    if isinstance(value, str):
        value = [value]
    result = []
    for item in value or ():
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _clause_order(value):
    digits = value[1:] if value.startswith("R") else ""
    if digits.isdigit():
        return (0, int(digits), value)
    return (1, 0, value)


def _statement(value):
    text = str(value or "").strip()
    return text[:-1].rstrip() if text.endswith(".") else text


def _evidence(item, identifier, known):
    raw = item.get("evidence")
    if not isinstance(raw, list):
        return [], [
            f"responsibility {identifier} evidence must be a list of clause ids"
        ]
    cited = _clause_ids(raw)
    if not cited:
        return [], [
            f"responsibility {identifier} has no evidence clause ids"
        ]
    issues = []
    unknown = [value for value in cited if value not in known]
    if unknown:
        issues.append(
            f"responsibility {identifier} cites unknown clause ids "
            f"{unknown!r}")
    valid = sorted(
        (value for value in cited if value in known), key=_clause_order)
    if not valid:
        issues.append(
            f"responsibility {identifier} has no known evidence clause ids")
    return valid, issues


def normalize(payload, capabilities, log=None, intentions=None):
    """Return ``(body, issues)`` with one or more responsibilities per capability."""
    caps = _capabilities(capabilities)
    known = {
        clause_id
        for capability in caps.values()
        for clause_id in _clause_ids(capability.get("clause_ids"))
    }
    for item in intentions or ():
        if isinstance(item, dict) and item.get("clause_id"):
            clause_id = str(item["clause_id"]).strip()
            if clause_id:
                known.add(clause_id)
    if isinstance(payload, dict):
        records = payload.get("responsibilities")
    else:
        records = payload
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] responsibilities: no usable list")
        return {"responsibilities": [], "coverage": {
            "expected": len(caps), "covered": 0,
            "missing": sorted(caps), "ratio": 0.0 if caps else 1.0,
        }}, ["no usable responsibility list"]
    accepted = []
    issues = []
    seen_ids = set()
    covered = set()
    for item in records:
        if not isinstance(item, dict):
            issues.append("responsibility is not an object")
            continue
        identifier = str(item.get("id") or "").strip()
        capability = str(item.get("capability") or "").strip()
        text = _statement(item.get("responsibility"))
        kind = str(item.get("kind") or "unknown").strip()
        if not identifier or not text:
            issues.append("responsibility has no id or text")
            continue
        if identifier in seen_ids:
            issues.append(f"duplicate responsibility id {identifier}")
            continue
        if capability not in caps:
            issues.append(
                f"responsibility {identifier} names unknown capability "
                f"{capability!r}")
            continue
        if kind not in KINDS:
            issues.append(
                f"responsibility {identifier} has invalid kind {kind!r}")
            kind = "unknown"
        evidence, evidence_issues = _evidence(item, identifier, known)
        issues.extend(evidence_issues)
        seen_ids.add(identifier)
        covered.add(capability)
        accepted.append({
            "id": identifier,
            "capability": capability,
            "responsibility": text,
            "kind": kind,
            "evidence": evidence,
        })
    accepted.sort(key=lambda item: (
        list(caps).index(item["capability"])
        if item["capability"] in caps else 10**9,
        name_normalize(item["responsibility"]),
    ))
    for index, item in enumerate(accepted, start=1):
        item["id"] = f"R{index}"
    missing = sorted(
        (capability for capability in caps if capability not in covered),
        key=lambda value: list(caps).index(value),
    )
    for capability in missing:
        issues.append(f"capability {capability} has no responsibility")
    expected = _expected_intents(capabilities, intentions)
    if expected:
        by_capability = {}
        for item in accepted:
            by_capability.setdefault(item["capability"], []).append(
                item["responsibility"])
        for capability, pairs in expected.items():
            texts = by_capability.get(capability) or ()
            for verb, obj in pairs:
                if any(_supported(verb, text) and _supported(obj, text)
                       for text in texts):
                    continue
                issues.append(
                    f"capability {capability} misses canonical intention "
                    f"{verb} {obj!r}")
    coverage = {
        "expected": len(caps),
        "covered": len(caps) - len(missing),
        "missing": missing,
        "ratio": ((len(caps) - len(missing)) / len(caps)) if caps else 1.0,
    }
    if log is not None:
        for issue in issues:
            log.write(f"[!] responsibilities: {issue}")
        log.write(
            f"[ok] responsibilities: covered "
            f"{coverage['covered']}/{coverage['expected']} capability(ies)")
    return {"responsibilities": accepted, "coverage": coverage}, issues
