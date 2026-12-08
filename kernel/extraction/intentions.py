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
    """Return `(grounded_records, rejected_records)`."""
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("canonical_intentions")
    else:
        records = None
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] canonical intentions: no usable record list")
        return [], [{"reason": "no usable record list"}]
    text = str(requirements or "")
    canonical = []
    rejected = []
    seen = set()
    for item in records:
        if not isinstance(item, dict):
            rejected.append({"reason": "record is not an object"})
            continue
        source = str(item.get("source") or "").strip()
        verb = str(item.get("verb") or "").strip()
        obj = str(item.get("object") or "").strip()
        qualifier = str(item.get("qualifier") or "").strip()
        if not source or not verb or not obj:
            rejected.append({
                "verb": verb, "object": obj, "source": source,
                "reason": "missing verb, object or source"})
            continue
        grounded = source if source in text else None
        if grounded is None or not _supported(verb, _tokens(grounded)) \
                or not _supported(obj, _tokens(grounded)):
            grounded = _supporting_source(text, verb, obj, qualifier)
        if grounded is None:
            rejected.append({
                "verb": verb, "object": obj, "source": source,
                "reason": "no exact prompt span supports verb/object"})
            continue
        source = grounded
        source_tokens = _tokens(source)
        if not _supported(verb, source_tokens) or not _supported(
                obj, source_tokens):
            rejected.append({
                "verb": verb, "object": obj, "source": source,
                "reason": "verb or object is not present in the source span"})
            continue
        if qualifier and not _supported(qualifier, source_tokens):
            qualifier = ""
        key = (normalize(verb), normalize(obj), normalize(qualifier))
        if key in seen:
            continue
        seen.add(key)
        canonical.append({
            "verb": linguistics.canonical_phrase(verb),
            "object": linguistics.canonical_phrase(obj),
            "qualifier": linguistics.canonical_phrase(qualifier),
            "source": source,
        })
    canonical.sort(
        key=lambda item: (
            normalize(item["verb"]),
            normalize(item["object"]),
            normalize(item["qualifier"]),
            item["source"],
        )
    )
    for index, item in enumerate(canonical, start=1):
        item["id"] = f"I{index}"
    if log is not None:
        for item in rejected:
            log.write(
                f"[!] canonical intentions: rejected "
                f"{item.get('verb')!r}/{item.get('object')!r} — "
                f"{item.get('reason')}")
        log.write(
            f"[ok] canonical intentions: {len(canonical)} grounded record(s) "
            f"from {len(raw_intentions or [])} raw intention(s)")
    return canonical, rejected


def apply_canonical_intentions(raw_intentions, payload, requirements, log=None):
    """Validate the normalizer output and keep only grounded records."""
    canonical, _rejected = validate_canonical_intentions(
        raw_intentions, payload, requirements, log)
    return canonical
