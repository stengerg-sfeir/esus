"""Stable keys and frozen decisions for downstream method/pattern artifacts.

The extraction spec is stable, but method contracts and pattern classification
can still be regenerated differently on Mac and CUDA.  This module gives those
artifacts a platform-independent key and stores accepted answers in one
prompt-stamped sidecar.  A decision is reused until the requirements change.
"""

from __future__ import annotations

import json
from pathlib import Path

from kernel.consistency.naming import normalize
from kernel.extraction.contracts import normalize_contract
from kernel.extraction.decisions import requirements_sha

DOWNSTREAM_DECISIONS_NAME = "downstream_decisions.json"
DOWNSTREAM_DECISIONS_KEY = "downstream_decisions"
KINDS = ("method_contract", "method_slot", "pattern_match", "service_owner")


def contract_key(record):
    """Stable identity of a method contract."""
    if not isinstance(record, dict):
        return ""
    return ".".join([
        normalize(record.get("holder")),
        normalize(record.get("method")),
    ])


def pattern_key(entry):
    """Stable identity of a pattern match, preferably its contract source."""
    if not isinstance(entry, dict):
        return ""
    source = str(entry.get("source") or "").strip()
    if source.lower().startswith("contract:"):
        body = source.split(":", 1)[1]
        holder, separator, method = body.partition(".")
        if separator:
            return (
                "contract:" + normalize(holder) + "."
                + normalize(method)
            )
    if source:
        return normalize(source)
    return "text:" + normalize(entry.get("text"))


def normalize_contracts(records):
    """Canonical, de-duplicated method contracts."""
    by_key = {}
    for raw in records or ():
        record = normalize_contract(raw)
        if record is None:
            continue
        key = contract_key(record)
        if key and key not in by_key:
            by_key[key] = record
    return [by_key[key] for key in sorted(by_key)]


def normalize_patterns(records):
    """Canonical, de-duplicated pattern matches."""
    by_key = {}
    for raw in records or ():
        if not isinstance(raw, dict):
            continue
        key = pattern_key(raw)
        if key and key not in by_key:
            by_key[key] = dict(raw)
    return [by_key[key] for key in sorted(by_key)]


def load_decisions(output_dir, requirements_text=None):
    """Current frozen decisions, or [] when missing/stale."""
    try:
        payload = json.loads(
            (Path(output_dir) / DOWNSTREAM_DECISIONS_NAME).read_text(
                encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    current = requirements_sha(requirements_text)
    records = []
    for item in payload.get(DOWNSTREAM_DECISIONS_KEY) or ():
        if not isinstance(item, dict):
            continue
        if current is not None and item.get("requirements_sha") != current:
            continue
        if item.get("kind") in KINDS and item.get("key"):
            records.append(item)
    return records


def save_decisions(output_dir, decisions):
    path = Path(output_dir) / DOWNSTREAM_DECISIONS_NAME
    path.write_text(json.dumps({
        DOWNSTREAM_DECISIONS_KEY: list(decisions or ())},
        indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8")
    return path


def freeze(output_dir, decisions, kind, key, value, requirements_text=None,
           decided_by="user"):
    """Add or replace one frozen decision and return the full list."""
    if kind not in KINDS:
        raise ValueError(f"unknown downstream decision kind {kind!r}")
    record = {
        "kind": kind,
        "key": str(key),
        "value": value,
        "decided_by": decided_by,
        "requirements_sha": requirements_sha(requirements_text),
    }
    current = [
        item for item in decisions or ()
        if not (item.get("kind") == kind and item.get("key") == record["key"])
    ]
    current.append(record)
    save_decisions(output_dir, current)
    return current


def apply_contracts(contracts, decisions):
    frozen = {
        item["key"]: item.get("value")
        for item in decisions or ()
        if item.get("kind") == "method_contract"
    }
    result = []
    seen = set()
    for raw in contracts or ():
        record = normalize_contract(raw)
        if record is None:
            continue
        key = contract_key(record)
        value = frozen.get(key)
        if isinstance(value, dict):
            record = normalize_contract(value) or record
        result.append(record)
        seen.add(key)
    for key, value in frozen.items():
        if key not in seen and isinstance(value, dict):
            record = normalize_contract(value)
            if record is not None:
                result.append(record)
    return normalize_contracts(result)


def apply_slots(records, decisions):
    """Overlay frozen slot answers on a method-slots list."""
    frozen = {
        item["key"]: item.get("value")
        for item in decisions or ()
        if item.get("kind") == "method_slot"
    }
    by_key = {}
    for raw in records or ():
        if not isinstance(raw, dict):
            continue
        key = contract_key(raw)
        if not key:
            continue
        value = frozen.get(key)
        by_key[key] = dict(value) if isinstance(value, dict) else dict(raw)
    for key, value in frozen.items():
        if key not in by_key and isinstance(value, dict):
            by_key[key] = dict(value)
    return [by_key[key] for key in sorted(by_key)]


def apply_patterns(matches, decisions):
    frozen = {
        item["key"]: item.get("value")
        for item in decisions or ()
        if item.get("kind") == "pattern_match"
    }
    result = []
    for raw in matches or ():
        if not isinstance(raw, dict):
            continue
        record = dict(raw)
        value = frozen.get(pattern_key(record))
        if isinstance(value, dict):
            record.update(value)
            record["decision"] = "decided"
            record["decided_by"] = "user"
        result.append(record)
    return normalize_patterns(result)
