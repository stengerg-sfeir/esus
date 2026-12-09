"""Canonical intention records with deterministic grounding checks."""

from __future__ import annotations

from kernel.consistency.naming import normalize
from kernel.extraction import linguistics


def _tokens(text):
    return linguistics.content_tokens(text)


def _supported(value, source_tokens):
    wanted = _tokens(value)
    return bool(wanted) and wanted <= source_tokens


def _supporting_source(text, verb, obj, qualifier=""):
    """The shortest exact prompt span containing the record's own words."""
    wanted = _tokens(verb) | _tokens(obj) | _tokens(qualifier)
    if not wanted or not wanted <= _tokens(text):
        return None
    for sentence in linguistics.sentences(text):
        if wanted <= _tokens(sentence):
            return sentence
    # The intent may span two adjacent sentences ("hotel" in the first,
    # "rooms" in the second). The complete requirements are still an exact,
    # prompt-grounded span.
    return text.strip()


def validate_canonical_intentions(raw_intentions, payload, requirements,
                                   log=None):
    """Return `(grounded_records, rejected_records)` with raw-id coverage."""
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("canonical_intentions")
    else:
        records = None
    raw_list = list(raw_intentions or ())
    expected = {f"A{index}": text for index, text in enumerate(raw_list, 1)}
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] canonical intentions: no usable record list")
        return [], [{"reason": "no usable record list"}]
    text = str(requirements or "")
    by_key = {}
    rejected = []
    covered = set()
    for item in records:
        if not isinstance(item, dict):
            rejected.append({"reason": "record is not an object"})
            continue
        raw_ids = item.get("raw_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            rejected.append({
                "reason": "record has no raw_ids",
                "source": item.get("source"),
            })
            continue
        raw_ids = [str(value).strip() for value in raw_ids if str(value).strip()]
        unknown_ids = [value for value in raw_ids if value not in expected]
        if unknown_ids or not raw_ids:
            rejected.append({
                "reason": f"unknown raw_ids {unknown_ids!r}",
                "source": item.get("source"),
            })
            continue
        source = str(item.get("source") or "").strip()
        verb = str(item.get("verb") or "").strip()
        obj = str(item.get("object") or "").strip()
        qualifier = str(item.get("qualifier") or "").strip()
        if not source or not verb or not obj:
            rejected.append({
                "raw_ids": raw_ids, "verb": verb, "object": obj,
                "source": source,
                "reason": "missing verb, object or source"})
            continue
        grounded = source if source in text else None
        if grounded is None or not _supported(verb, _tokens(grounded)) \
                or not _supported(obj, _tokens(grounded)):
            grounded = _supporting_source(text, verb, obj, qualifier)
        if grounded is None:
            rejected.append({
                "raw_ids": raw_ids, "verb": verb, "object": obj,
                "source": source,
                "reason": "no exact prompt span supports verb/object"})
            continue
        source = grounded
        source_tokens = _tokens(source)
        if not _supported(verb, source_tokens) or not _supported(
                obj, source_tokens):
            rejected.append({
                "raw_ids": raw_ids, "verb": verb, "object": obj,
                "source": source,
                "reason": "verb or object is not present in the source span"})
            continue
        if qualifier and not _supported(qualifier, source_tokens):
            qualifier = ""
        verb = linguistics.canonical_phrase(verb)
        obj = linguistics.canonical_phrase(obj)
        qualifier = linguistics.canonical_phrase(qualifier)
        key = (normalize(verb), normalize(obj), normalize(qualifier),
               source)
        record = by_key.get(key)
        if record is None:
            record = {
                "raw_ids": [],
                "verb": verb,
                "object": obj,
                "qualifier": qualifier,
                "source": source,
            }
            by_key[key] = record
        record["raw_ids"] = sorted(set(record["raw_ids"]) | set(raw_ids))
        covered.update(raw_ids)
    canonical = sorted(
        by_key.values(),
        key=lambda item: (
            normalize(item["verb"]),
            normalize(item["object"]),
            normalize(item["qualifier"]),
            item["source"],
        ),
    )
    for index, item in enumerate(canonical, start=1):
        item["id"] = f"I{index}"
    for raw_id, raw_text in expected.items():
        if raw_id not in covered:
            rejected.append({
                "raw_id": raw_id,
                "raw": raw_text,
                "reason": "raw intention is not covered by any record",
            })
    if log is not None:
        for item in rejected:
            log.write(
                f"[!] canonical intentions: rejected "
                f"{item.get('raw_ids') or item.get('raw_id') or '?'} — "
                f"{item.get('reason')}")
        log.write(
            f"[ok] canonical intentions: {len(canonical)} grounded record(s); "
            f"covered {len(covered)}/{len(expected)} raw intention(s)")
    return canonical, rejected

def apply_canonical_intentions(raw_intentions, payload, requirements, log=None):
    """Validate the normalizer output and keep only grounded records."""
    canonical, _rejected = validate_canonical_intentions(
        raw_intentions, payload, requirements, log)
    return canonical
