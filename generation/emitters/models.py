"""models.py, errors.py and package init emitters."""

import ast
import re

from kernel import codegen

from generation.constants import HEADER_IMPORTS
from generation.context import _field_enum, fields_of


def emit_init(ctx, stats):
    technology = ((ctx.get("components") or {}).get("facade") or {}).get("technology")
    backend = str(technology or "argparse").strip().lower()
    lines = ['"""Generated program. Do not edit by hand: regenerate with `generator.py`."""',
             "",
             f"# Source documents: {stats['source']}",
             f"# Methods: {stats['implemented']} implemented, {stats['stubs']} stubs "
             "(each stub names its work order in its docstring).",
             f"# CLI backend: {backend}.",
             ""]
    return "\n".join(lines) + "\n"


def _field_default(ctx, field):
    """The field's default from the model, else the requirements' own words.

    Extraction records types, keys and foreign keys but not default values;
    requirements such as "available_copies (default 1)" and "is_active
    (default True)" are still authoritative. Only a literal directly attached
    to the field name is accepted, so an unrelated "default" sentence cannot
    leak into the model.
    """
    if isinstance(field, dict) and "default" in field:
        return field.get("default")
    name = field.get("name") if isinstance(field, dict) else None
    if not isinstance(name, str) or not name:
        return None
    text = ctx.get("requirements") or ""
    if not text:
        return None
    literal = (
        r"(true|false|none|null|'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|"
        r"-?\d+(?:\.\d+)?)"
    )
    patterns = (
        # The requirements' own list spelling: `available_copies (default 1)`.
        r"\b" + re.escape(name) + r"\b\s*\([^)\n]*?"
        r"\bdefaults?(?:\s+to)?\s*[:=]?\s*" + literal + r"\s*\)",
        # The prose spelling: `available_copies defaults to 1`.
        r"\b" + re.escape(name) + r"\b\s+(?:defaults?(?:\s+to)?|"
        r"has\s+a\s+default(?:\s+of)?)\s*[:=]?\s*" + literal + r"\b",
    )
    match = next((re.search(pattern, text, re.IGNORECASE)
                  for pattern in patterns
                  if re.search(pattern, text, re.IGNORECASE)), None)
    if not match:
        return None
    token = match.group(1).strip()
    lowered = token.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in ("none", "null"):
        return None
    if token[:1] in ("'", '"') and token[-1:] == token[:1]:
        return ast.literal_eval(token)
    try:
        return ast.literal_eval(token)
    except (SyntaxError, ValueError):
        return None


def emit_models(ctx):
    lines = ['"""Data models. The store assigns integer primary keys on insert,',
             'and updates merge only non-None values. Explicit application defaults',
             'from the requirements are preserved on the dataclasses."""',
             "", HEADER_IMPORTS.strip(), ""]
    for model in ctx["models"]:
        cls = codegen.sanitize(model["name"], "Model")
        lines += ["", "", "@dataclass", f"class {cls}:"]
        fields = fields_of(ctx, model["name"])
        if not fields:
            lines.append("    pass")
            continue
        for name, field in fields:
            pytype = codegen.map_type(field.get("type"), ctx["entity_names"])
            # A documented value set is part of the field's type. The
            # invariant is the only place the vocabulary is written down,
            # so read it there instead of leaving the field as a bare
            # `str` that accepts any spelling.
            values = _field_enum(ctx, model["name"], name)
            if values:
                pytype = "Literal[" + ", ".join(repr(v) for v in values) + "]"
            if field.get("nullable"):
                pytype = f"Optional[{pytype}]"
            default = _field_default(ctx, field)
            lines.append(f"    {codegen.sanitize(name)}: {pytype} = {default!r}")
    return "\n".join(lines) + "\n"


def emit_errors(ctx):
    lines = ['"""Application errors, one class per registered failure."""', ""]
    if not ctx["errors"]:
        lines += ["", "class AppError(Exception):", '    """Fallback when no errors were registered."""', ""]
        return "\n".join(lines) + "\n"
    for error in ctx["errors"]:
        cls = codegen.sanitize(error["name"], "AppError")
        base = error.get("base") if isinstance(error.get("base"), str) and error["base"].strip() else "Exception"
        description = (error.get("description") or "").strip()
        lines += ["", "", f"class {cls}({codegen.sanitize(base, 'Exception')}):"]
        lines.append(f'    """{description}"""' if description else "    pass")
    return "\n".join(lines) + "\n"
