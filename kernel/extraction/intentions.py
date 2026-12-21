"""Canonical intention records with deterministic grounding checks."""

from __future__ import annotations

from kernel.consistency.naming import normalize
from kernel.extraction import linguistics, specification


def _tokens(text):
    return linguistics.content_tokens(text)


def _supported(value, source_tokens):
    forms = linguistics.token_forms(value)
    return bool(forms) and all(
        form & source_tokens for form in forms)


def _supporting_source(text, verb, obj, qualifier=""):
    """The shortest exact prompt span containing the record's own words."""
    parts = [part for part in (verb, obj, qualifier) if part]
    if not parts or not all(
            _supported(part, _tokens(text)) for part in parts):
        return None
    for sentence in linguistics.sentences(text):
        if all(_supported(part, _tokens(sentence)) for part in parts):
            return sentence
    # The intent may span two adjacent sentences ("hotel" in the first,
    # "rooms" in the second). The complete requirements are still an exact,
    # prompt-grounded span.
    return text.strip()


def _raw_key(text):
    """Comparable text for deciding whether two raw intentions are duplicates."""
    return " ".join(str(text or "").casefold().split())


def _raw_position(value, raw_text):
    """Where a candidate value first occurs in the raw intention."""
    raw_forms = linguistics.token_forms(raw_text)
    forms = linguistics.token_forms(value)
    wanted = forms[0] if forms else set()
    for index, raw_forms_for_token in enumerate(raw_forms):
        if wanted & raw_forms_for_token:
            return index
    return len(raw_forms)


def grounded_fallback(raw_id, raw_text, requirements, candidates):
    """Build a source-only record when the normalizer cannot ground a raw one.

    Sparse requirements sometimes name a capability only as a noun ("order
    cancellation", "stock restoration").  The normalizer keeps repeating the
    raw verb (`cancel`, `restore`), which is absent from the requirements, and
    the record is rightly rejected.  The fallback keeps the source's own verb
    and a core object that occurs in both the raw intention and that source.
    It is used only after the focused repair failed, and the caller logs it.
    """
    candidate = next(
        (item for item in candidates or ()
         if item.get("id") == raw_id), None)
    if candidate is None:
        return None
    raw_tokens = _tokens(raw_text)
    action_tokens = {
        normalize(linguistics.canonical_phrase(action))
        for action in linguistics.actions(raw_text)
    }
    objects = [
        obj for obj in candidate.get("objects") or ()
        if _supported(obj, raw_tokens)
        and normalize(linguistics.canonical_phrase(obj)) not in action_tokens
    ]
    if not objects:
        return None
    objects.sort(key=lambda obj: (
        _raw_position(obj, raw_text),
        len(normalize(obj)),
        normalize(obj),
    ))
    obj = objects[0]
    context_sources = {
        str(clause.get("source") or "").strip()
        for clause in (specification.audit(requirements).get("clauses") or ())
        if isinstance(clause, dict)
        and clause.get("kind") == "context"
        and clause.get("source")
    }
    sources = [
        source for source in linguistics.sentences(requirements)
        if source.strip() not in context_sources
    ]
    best = None
    for source in sources:
        if not source or not _supported(obj, _tokens(source)):
            continue
        verbs = [
            verb for verb in candidate.get("verbs") or ()
            if _supported(verb, _tokens(source))
        ]
        if not verbs:
            continue
        score = (
            len(raw_tokens & _tokens(source)),
            len(source),
        )
        if best is None or score > best[0]:
            best = (score, source, verbs[0])
    if best is None:
        for source in candidate.get("sources") or [candidate.get("source")]:
            if not source or source.strip() in context_sources:
                continue
            if not source or not _supported(obj, _tokens(source)):
                continue
            verbs = [
                verb for verb in candidate.get("verbs") or ()
                if _supported(verb, _tokens(source))
            ]
            if verbs:
                best = ((0, len(source)), source, verbs[0])
                break
    if best is None:
        return None
    _, source, verb = best
    payload = {
        "canonical_intentions": [{
            "raw_ids": [raw_id],
            "verb": verb,
            "object": obj,
            "qualifier": "",
            "source": source,
        }]
    }
    records, _rejected = validate_canonical_intentions(
        {raw_id: raw_text}, payload, requirements, require_raw_verb=False)
    return records[0] if records else None


def canonicalize_records(records):
    """Give canonical records stable order and ids after validation/repair."""
    canonical = sorted(
        records,
        key=lambda item: (
            normalize(item.get("verb")),
            normalize(item.get("object")),
            normalize(item.get("qualifier")),
            item.get("source") or "",
            tuple(item.get("raw_ids") or ()),
        ),
    )
    for index, item in enumerate(canonical, start=1):
        item["id"] = f"I{index}"
    return canonical


def validate_canonical_intentions(raw_intentions, payload, requirements,
                                   log=None, require_raw_verb=True):
    """Return `(grounded_records, rejected_records)` with raw-id coverage.

    One raw intention produces exactly one canonical record.  A model that
    merges `manage bookings`, `manage guests` and `manage hotel rooms` into one
    `manage room` record has not preserved the intentions, even though its
    raw-id list is complete.  Distinct raw texts therefore may not share a
    record; only exact duplicate raw texts may, and each raw id may occur in
    only one record.
    """
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("canonical_intentions")
    else:
        records = None
    if isinstance(raw_intentions, dict):
        expected = {
            str(raw_id): str(raw_text)
            for raw_id, raw_text in raw_intentions.items()
        }
    else:
        expected = {
            f"A{index}": str(text)
            for index, text in enumerate(raw_intentions or (), 1)
        }
    if not isinstance(records, list):
        if log is not None:
            log.write("[!] canonical intentions: no usable record list")
        return [], [{"reason": "no usable record list"}]
    text = str(requirements or "")
    accepted = []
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
        if len(raw_ids) != len(set(raw_ids)):
            rejected.append({
                "raw_ids": raw_ids,
                "source": item.get("source"),
                "reason": "a raw id is repeated inside one record",
            })
            continue
        keys = {_raw_key(expected[raw_id]) for raw_id in raw_ids}
        if len(keys) > 1:
            rejected.append({
                "raw_ids": raw_ids,
                "source": item.get("source"),
                "reason": (
                    "merged distinct raw intentions; return one canonical "
                    "record per raw intention"),
            })
            continue
        repeated = sorted(covered.intersection(raw_ids))
        if repeated:
            rejected.append({
                "raw_ids": raw_ids,
                "source": item.get("source"),
                "reason": (
                    f"raw intention(s) {repeated!r} already covered by "
                    "another record"),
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
        # The verb must also belong to the raw intention.  Without this,
        # a context clause (`Create a Python application`) supplies `create`
        # for a raw `delete employees` intention while the object still occurs
        # in that raw text, turning one action into another.
        if require_raw_verb and not any(
                _supported(verb, _tokens(expected[raw_id]))
                for raw_id in raw_ids):
            rejected.append({
                "raw_ids": raw_ids, "verb": verb, "object": obj,
                "source": source,
                "reason": (
                    "verb is not present in the raw intention; do not take "
                    "it from another source span"),
            })
            continue
        # The object must also belong to the raw intention.  This is what
        # catches a merge that the source alone cannot catch: `manage rooms`
        # is grounded in the requirements but is not an intention about guests
        # or bookings.
        if not any(_supported(obj, _tokens(expected[raw_id]))
                   for raw_id in raw_ids):
            rejected.append({
                "raw_ids": raw_ids, "verb": verb, "object": obj,
                "source": source,
                "reason": (
                    "object is not present in the raw intention; do not "
                    "generalize it"),
            })
            continue
        if qualifier and not _supported(qualifier, source_tokens):
            qualifier = ""
        verb = linguistics.canonical_phrase(verb)
        obj = linguistics.canonical_phrase(obj)
        qualifier = linguistics.canonical_phrase(qualifier)
        accepted.append({
            "raw_ids": sorted(raw_ids),
            "verb": verb,
            "object": obj,
            "qualifier": qualifier,
            "source": source,
        })
        covered.update(raw_ids)
    canonical = canonicalize_records(accepted)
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
