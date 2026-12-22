"""Deterministic custom repository methods grounded in the model and clauses.

When every capability is owned by a repository (no domain service), the
repository interface is the implementation boundary.  Free-form method names
from the small model diverge by backend, so the interface is derived from facts
already fixed upstream: foreign keys become filtered reads and a clause that
names a numeric field of a related model becomes a deterministic aggregate over
that relation.  No verb or domain word list is consulted; the clause's own
canonical verb, object and qualifier supply the method name and description.
"""

from __future__ import annotations

import re

from kernel.extraction.repository_contracts import _type_name, relation_queries

_NUMERIC_TYPES = frozenset({
    "int", "integer", "float", "double", "decimal", "money", "number",
})


def _words(value):
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or ""))
    return [
        word.lower() for word in re.findall(r"[A-Za-z0-9]+", spaced)
        if word.lower()
    ]


def _snake(value):
    return "_".join(_words(value)) or "value"


def _numeric_type(field):
    kind = str((field or {}).get("type") or "").strip().lower()
    if kind in ("int", "integer"):
        return "int"
    return "float"


def _field_match(model, object_text):
    model_words = set(_words(model.get("name")))
    object_words = _words(object_text)
    if not model_words or not model_words <= set(object_words):
        return None
    extra = [word for word in object_words if word not in model_words]
    if not extra:
        return None
    best = None
    for field in model.get("fields") or ():
        if not isinstance(field, dict) or not field.get("name"):
            continue
        if field.get("primary_key") or field.get("foreign_key"):
            continue
        kind = str(field.get("type") or "").strip().lower()
        if kind not in _NUMERIC_TYPES:
            continue
        words = set(_words(field["name"]))
        score = sum(1 for word in extra if word in words)
        if not score:
            continue
        key = (-score, -len(words), model.get("fields", []).index(field))
        if best is None or key < best[0]:
            best = (key, field)
    return best[1] if best else None


def _target_model(models, object_text):
    object_words = set(_words(object_text))
    matches = [
        model for model in models
        if isinstance(model, dict) and model.get("name")
        and set(_words(model["name"])) <= object_words
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def _source_relation(models, target, intention):
    target_name = str(target.get("name") or "").strip().lower()
    text = " ".join(str(intention.get(key) or "")
                    for key in ("qualifier", "source"))
    text_words = set(_words(text))
    candidates = []
    for index, model in enumerate(models):
        if not isinstance(model, dict) or not model.get("name"):
            continue
        if model.get("name") == target.get("name"):
            continue
        fk = next((
            field for field in model.get("fields") or ()
            if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict)
            and str(field["foreign_key"].get("target_entity") or "").strip().lower()
            == target_name
            and field.get("name")
        ), None)
        if fk is None:
            continue
        overlap = len(set(_words(model["name"])) & text_words)
        if not overlap:
            continue
        candidates.append((-overlap, index, model, fk))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, model, fk = candidates[0]
    return model, fk


def _aggregate_methods(models, intentions):
    planned = {}
    for intention in intentions or ():
        if not isinstance(intention, dict):
            continue
        verb = str(intention.get("verb") or "").strip()
        object_text = str(intention.get("object") or "").strip()
        if not verb or not object_text:
            continue
        target = _target_model(models, object_text)
        if target is None:
            continue
        field = _field_match(target, object_text)
        if field is None:
            continue
        relation = _source_relation(models, target, intention)
        if relation is None:
            continue
        source, fk = relation
        holder = source["name"]
        name = f"{_snake(verb)}_{field['name']}"
        existing = planned.setdefault(holder, [])
        if any(method["name"] == name for method in existing):
            continue
        source_description = str(intention.get("source") or "").strip()
        if not source_description:
            source_description = (
                f"{verb.capitalize()} {field['name'].replace('_', ' ')}.")
        existing.append({
            "name": name,
            "description": source_description,
            "params": [{"name": fk["name"], "type": _type_name(fk)}],
            "return_type": _numeric_type(field),
        })
    return planned


def repositories(models, intentions=()):
    """`{entity: [method, ...]}` for deterministic custom repository methods."""
    models = [
        model for model in models or ()
        if isinstance(model, dict) and model.get("name")
    ]
    planned = {}
    for model in models:
        methods = relation_queries(model["name"], model.get("fields") or ())
        if methods:
            planned[model["name"]] = [
                {
                    "name": method["name"],
                    "description": method["description"],
                    "params": method["params"],
                    "return_type": method["return_type"],
                }
                for method in methods
            ]
    for entity, methods in _aggregate_methods(models, intentions).items():
        bucket = planned.setdefault(entity, [])
        names = {method["name"] for method in bucket}
        for method in methods:
            if method["name"] not in names:
                bucket.append(method)
                names.add(method["name"])
    return planned
