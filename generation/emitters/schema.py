"""Schema emitter: models and invariants as a Python literal."""

import pprint
import re

from generation.context import fields_of
from generation.emitters.models import _field_default
from generation.relations import _unique_fields, _unique_groups


def emit_schema(ctx):
    """The database schema, generated from models and invariants.

    It is a plain Python literal so the generated program stays dependency-
    free. Unique flags follow the invariants when they are precise enough;
    explicit application defaults come from the requirements (the extraction
    format has no default slot).
    """
    schema = {}
    for model in ctx["models"]:
        entity = model["name"]
        fields = fields_of(ctx, entity)
        primary_key = next((name for name, field in fields
                            if field.get("primary_key")), "id")
        unique_fields = set(_unique_fields(ctx, entity))
        entries = []
        for name, field in fields:
            foreign = field.get("foreign_key")
            entries.append({
                "name": name,
                "type": field.get("type"),
                "primary_key": name == primary_key,
                "nullable": bool(field.get("nullable"))
                            and name != primary_key,
                "unique": name in unique_fields or name == primary_key,
                "foreign_key": foreign if isinstance(foreign, dict) else None,
                "default": _field_default(ctx, field),
            })
        schema[entity] = {"primary_key": primary_key, "fields": entries}
        groups = _unique_groups(ctx, entity)
        if groups:
            schema[entity]["unique_together"] = [list(group) for group in groups]
    return "SCHEMA = " + pprint.pformat(schema, width=110,
                                       sort_dicts=False) + "\n"


def _defer_annotations(text):
    """Make emitted annotations lazy without qualifying every model class.

    Type hints are not executable behavior, but a generated repository or
    service can name a UUID or a request shape that has no sibling import.
    `from __future__ import annotations` keeps those hints as strings and
    prevents import-time NameError from an otherwise runnable program.
    """
    if "from __future__ import annotations" in text:
        return text
    match = re.match(r"\A(\s*(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?''')\s*\n)",
                     text)
    insert = match.end() if match else 0
    return text[:insert] + "from __future__ import annotations\n\n" + text[insert:]
