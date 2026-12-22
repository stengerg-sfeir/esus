"""Canonicalize the application error registry from grounded facts.

The model may name the not-found error per entity, but free-form variation in
descriptions, ordering and invented validation classes made the registry differ
between backends on identical inputs.  Once any not-found error is present the
registry provides one canonical not-found class per data model; other errors
survive only when their name is explicit in the requirements or every
distinctive word is grounded in the requirements or the data model.  Prose is
rendered from a template, never trusted for identity.
"""

from __future__ import annotations

import re

from kernel.consistency.naming import normalize

_ERROR_SUFFIXES = ("Error", "Exception")
_NOT_FOUND_SUFFIXES = ("NotFoundError", "NotFoundException")
_STOPWORDS = frozenset({
    "error", "exception", "not", "found", "missing", "reference", "the", "a",
    "an", "of", "to", "for", "in", "on", "by", "with", "from", "and", "or",
    "is", "are", "be", "as", "at", "it", "its", "this", "that", "when",
    "already", "cannot", "can", "has", "have", "was", "were",
})
_VALIDATION_PREFIXES = ("invalid", "malformed", "bad", "unrecognized", "unexpected")
_NUMERIC_WORDS = frozenset({
    "invalid", "validation", "negative", "positive", "zero", "stock", "price",
    "quantity", "amount", "total", "duplicate", "exists", "exist", "already",
    "format", "shape", "value", "range",
})
_STATE_WORDS = frozenset({
    "state", "status", "transition", "conflict", "cancelled", "canceled",
    "confirmed", "closed", "completed", "active", "inactive", "overdue",
})
_IO_WORDS = frozenset({
    "connection", "database", "sqlite", "file", "io", "disk", "system",
    "network", "os", "filesystem", "permission", "forbidden",
})


def words(name):
    """Distinctive CamelCase/snake_case words of an error name."""
    text = str(name or "").strip()
    for suffix in _ERROR_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return [
        word.lower()
        for word in re.findall(r"[A-Za-z0-9]+", spaced)
        if word
    ]


def human_name(name):
    return " ".join(words(name)) or str(name or "").strip()


def _is_validation(name):
    lowered = str(name or "").strip().lower()
    return lowered.startswith(_VALIDATION_PREFIXES)


def _corpus(requirements, models):
    parts = [str(requirements or "")]
    for model in models or ():
        if not isinstance(model, dict):
            continue
        parts.append(str(model.get("name") or ""))
        for field in model.get("fields") or ():
            if not isinstance(field, dict):
                continue
            parts.append(str(field.get("name") or ""))
            parts.append(str(field.get("type") or ""))
    return normalize(" ".join(parts))


def _grounded(name, corpus):
    tokens = [word for word in words(name) if word not in _STOPWORDS]
    if not tokens:
        return True
    for word in tokens:
        key = normalize(word)
        if key in corpus:
            continue
        if word.endswith("s") and normalize(word[:-1]) in corpus:
            continue
        return False
    return True


def _base(name):
    tokens = set(words(name))
    lowered = "".join(tokens)
    if "notfound" in str(name).lower() or tokens & {"missing"}:
        return "LookupError"
    if tokens & {"permission", "forbidden"}:
        return "PermissionError"
    if tokens & _IO_WORDS:
        return "OSError"
    if tokens & _STATE_WORDS:
        return "RuntimeError"
    if tokens & _NUMERIC_WORDS or _is_validation(name):
        return "ValueError"
    return "RuntimeError"


def _article(text):
    return "an" if str(text or "")[:1].lower() in "aeiou" else "a"


def _not_found_entry(entity):
    human = human_name(entity)
    return {
        "name": f"{entity}NotFoundError",
        "base": "LookupError",
        "scope": "method",
        "description": (
            f"Raised when {_article(human)} {human} is looked up by ID but "
            "not found in the database."
        ),
    }


def _other_entry(name, base=None):
    human = human_name(name)
    base = base or _base(name)
    scope = "global" if base in ("OSError", "PermissionError") else "method"
    description = f"Raised when {human}." if human else "Raised by the application."
    return {
        "name": name,
        "base": base,
        "scope": scope,
        "description": description,
    }


def _not_found_entity(name, models_by_norm):
    text = str(name or "").strip()
    for suffix in _NOT_FOUND_SUFFIXES:
        if text.endswith(suffix):
            prefix = text[: -len(suffix)]
            entity = models_by_norm.get(normalize(prefix))
            if entity is not None:
                return entity
    return None


def canonicalize(payload, models, requirements, log=None, filter_ungrounded=True):
    """Return a canonical error list (or payload dict) from the model output."""
    if isinstance(payload, dict):
        records = payload.get("errors")
    else:
        records = payload
    if not isinstance(records, list):
        return payload
    models = [
        model for model in models or ()
        if isinstance(model, dict) and isinstance(model.get("name"), str)
        and model.get("name").strip()
    ]
    models_by_norm = {normalize(model["name"]): model["name"] for model in models}
    corpus = _corpus(requirements, models)
    explicit = set(re.findall(
        r"\b[A-Z][A-Za-z0-9_]*(?:Error|Exception)\b", str(requirements or "")))
    dropped = []
    any_not_found = any(
        isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and _not_found_entity(item["name"], models_by_norm) is not None
        for item in records
    )
    entries = {}
    if any_not_found:
        for model in models:
            entity = model["name"]
            entry = _not_found_entry(entity)
            entries[normalize(entry["name"])] = entry
    for item in records:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        entity = _not_found_entity(name, models_by_norm)
        if entity is not None:
            entry = _not_found_entry(entity)
            entries[normalize(entry["name"])] = entry
            continue
        if filter_ungrounded and name not in explicit:
            if _is_validation(name):
                dropped.append(name)
                continue
            if not _grounded(name, corpus):
                dropped.append(name)
                continue
        entry = _other_entry(name, item.get("base"))
        entries[normalize(entry["name"])] = entry
    result = sorted(entries.values(), key=lambda item: item["name"].casefold())
    if log is not None and dropped:
        log.write(
            f"[ok] step errors: dropped {len(dropped)} ungrounded error(s): "
            + ", ".join(dropped[:8])
        )
    if isinstance(payload, dict):
        return {**payload, "errors": result}
    return result


def format_registry(errors, models=None):
    """Canonical descriptions/order without dropping or renaming entries."""
    if isinstance(errors, dict):
        records = errors.get("errors")
        wrap = True
    else:
        records = errors
        wrap = False
    if not isinstance(records, list):
        return errors
    models = [
        model for model in models or ()
        if isinstance(model, dict) and isinstance(model.get("name"), str)
        and model.get("name").strip()
    ]
    models_by_norm = {normalize(model["name"]): model["name"] for model in models}
    canonical = {}
    for item in records:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        entity = _not_found_entity(name, models_by_norm)
        if entity is not None:
            entry = _not_found_entry(entity)
        else:
            entry = _other_entry(name, item.get("base"))
        canonical[normalize(entry["name"])] = entry
    result = sorted(canonical.values(), key=lambda item: item["name"].casefold())
    return {**errors, "errors": result} if wrap else result
