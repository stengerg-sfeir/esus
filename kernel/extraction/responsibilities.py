"""Normalize responsibilities against the capability ids they belong to."""

from __future__ import annotations

from kernel.consistency.naming import normalize as name_normalize

KINDS = frozenset({
    "business_capability", "query", "validation",
    "error_handling", "transaction", "unknown",
})


def _capabilities(capabilities):
    return {
        item.get("id"): item for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    }


def normalize(payload, capabilities, log=None):
    """Return ``(body, issues)`` with one or more responsibilities per capability."""
    caps = _capabilities(capabilities)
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
        text = str(item.get("responsibility") or "").strip()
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
        seen_ids.add(identifier)
        covered.add(capability)
        accepted.append({
            "id": identifier,
            "capability": capability,
            "responsibility": text,
            "kind": kind,
            "evidence": str(item.get("evidence") or ""),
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
