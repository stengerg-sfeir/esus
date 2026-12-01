"""Model relationship facts: unique fields and composite groups."""

import re

from kernel import codegen

from kernel.consistency.naming import normalize

from generation.context import fields_of


def _unique_fields(ctx, entity):
    """Non-key fields the schema makes unique.

    The invariants are more precise than the model flags: an extraction can
    mark a descriptive field (`Book.title`) unique while the requirements
    only make `isbn` unique. When the invariants name unique fields for the
    entity, they win; otherwise the model's `unique` flags are the fallback.
    A field recorded as inferred or rejected is excluded: a model guess is
    review evidence, not a requirement. A field in a composite key
    (`UNIQUE(category_id, month)`) is not unique
    on its own, so it is removed from the per-field list; the table-level
    constraint lives in `_unique_groups`.
    """
    by_name = {name: field for name, field in fields_of(ctx, entity)}
    fields = [name for name, field in by_name.items()
              if not field.get("primary_key")]
    grouped = {name for group in _unique_groups(ctx, entity) for name in group}

    def enforced(name):
        # A model guess recorded as `inferred` is evidence for review, not a
        # requirement. Only explicit/confirmed constraints reach the schema
        # and the create/update guards.
        return by_name.get(name, {}).get("unique_status") not in (
            "inferred", "rejected")

    invariant_fields = set()
    wanted = normalize(entity)
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str) or "unique" not in text.lower():
            continue
        for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b", text):
            if normalize(match.group(1)) == wanted:
                invariant_fields.add(match.group(2))
    if invariant_fields:
        # An explicit model `unique: false` is a declared fact, not a missing
        # guess; an invariant that contradicts it is extraction noise.  A
        # missing flag (None) leaves the invariant in charge, which is how the
        # requirements' own uniqueness statements reach the schema.
        return [name for name in fields
                if name in invariant_fields
                and by_name[name].get("unique") is not False
                and enforced(name)]
    return [name for name in fields
            if by_name[name].get("unique") and not by_name[name].get("primary_key")
            and name not in grouped and enforced(name)]


def _unique_groups(ctx, entity):
    """The composite unique keys the documents give an entity.

    A budget is unique per category and month, not by month alone. The
    extraction records that fact either as `UNIQUE(category_id, month)` in
    the requirements or as an invariant ("a unique combination of ..."), and
    the model's per-field `unique` flag cannot express the difference. Only
    groups whose every member is a field of this entity count.
    """
    names = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    if not names:
        return []
    groups = []

    def add(tokens):
        resolved = []
        for token in tokens:
            field = names.get(normalize(token))
            if field is None:
                return
            if field not in resolved:
                resolved.append(field)
        if len(resolved) >= 2 and tuple(resolved) not in groups:
            groups.append(tuple(resolved))

    texts = []
    wanted = normalize(entity)
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if isinstance(text, str) and "unique" in text.lower():
            texts.append(text)
    texts.append(ctx.get("requirements") or "")
    for text in texts:
        for match in re.finditer(r"UNIQUE\s*\(([^)]*)\)", text, re.IGNORECASE):
            add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
        for match in re.finditer(
                r"unique\s+constraint\s+(?:on|over|for)\s*\(([^)]*)\)",
                text, re.IGNORECASE):
            add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
        for pattern in (
                r"unique\s+combination\s+of\s+([^.;\n]+)",
                r"unique(?:\s+together)?\s+(?:on|over|for)\s+([^.;\n]+)",
                r"([A-Za-z_][A-Za-z0-9_]*(?:\s*(?:,|and)\s*[A-Za-z_][A-Za-z0-9_]*)+)"
                r"\s+must\s+be\s+unique\s+together"):
            for match in re.finditer(pattern, text, re.IGNORECASE):
                clause = match.group(1)
                if pattern.startswith("([A-Za-z_]") and wanted \
                        and wanted not in normalize(text):
                    continue
                add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", clause))
    return groups


def _unique_error(ctx, entity):
    wanted = normalize(entity)
    for error in ctx["errors"]:
        name = error.get("name")
        if not isinstance(name, str):
            continue
        flat = normalize(name)
        if wanted and wanted in flat and (
                "alreadyexists" in flat or flat.endswith("existserror")
                or "duplicate" in flat):
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"

