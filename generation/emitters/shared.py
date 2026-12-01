"""Shared emitter helpers: signatures, records and error lookup."""

import re

from kernel import codegen
from kernel.consistency.naming import normalize

from generation.context import _match_entry, fields_of


def _record(stats, holder, method, strategy, implemented, how):
    """One row for the coverage meter: every method, mechanical or stub."""
    stats.setdefault("methods", []).append({
        "holder": holder, "method": method, "strategy": strategy,
        "implemented": implemented, "how": how,
    })


def _docstring(text):
    return (text or "").strip().replace('"""', '"')


def _signature(method, entity_names):
    """`(declaration, [(raw_name, ident, raw_type)])`, all defaulting to None."""
    parts = []
    params = []
    for param in method.get("params") or []:
        if not isinstance(param, dict):
            continue
        raw = param.get("name") if isinstance(param.get("name"), str) else ""
        ident = codegen.sanitize(raw, "param")
        ptype = param.get("type")
        params.append((raw, ident, ptype))
        parts.append(f"{ident}: {_qualify(codegen.map_type(ptype, entity_names), entity_names)} = None")
    return ", ".join(parts), params


def _return_of(method, entity_names):
    return _qualify(codegen.map_type(method.get("return_type"), entity_names), entity_names)


def _qualify(pytype, entity_names):
    """Prefix bare entity references with `models.` so annotations resolve.

    References may already be qualified (`wine.Wine`, the spelling gui's
    contracts use): the head is replaced, never prefixed twice, because
    `models.wine.Wine` resolves against nothing. The class name is the same
    `sanitize` call `emit_models` uses, so the two cannot disagree.
    """
    if not isinstance(pytype, str) or not entity_names:
        return pytype
    names = sorted({n for n in entity_names if isinstance(n, str)}, key=len, reverse=True)
    if not names:
        return pytype
    pattern = re.compile(
        r"(?<![\w.])(" + "|".join(re.escape(n) for n in names) + r")(\.[\w]+)?\b")

    def _replace(match):
        return "models." + codegen.sanitize(match.group(1), "Model")

    return pattern.sub(_replace, pytype)


def _registered_error(ctx, entity):
    """A registered `*NotFound*`/`*Missing*` class mentioning the entity, or None."""
    wanted = normalize(entity or "")
    exact = {
        wanted + "notfounderror",
        wanted + "missingerror",
        wanted + "notfoundexception",
        wanted + "missingexception",
    }
    for error in ctx["errors"]:
        name = error["name"]
        flat = normalize(name)
        if flat in exact:
            return name
    for error in ctx["errors"]:
        name = error["name"]
        flat = normalize(name)
        if wanted and wanted in flat and ("notfound" in flat or "missing" in flat):
            return name
    return None


def method_error(ctx, method, entity):
    """The error expression for a lookup failure: the method's own first."""
    raises = [r for r in (method.get("raises") or []) if isinstance(r, str)]
    registered = {e["name"] for e in ctx["errors"]}
    raises = [r for r in raises if r in registered]
    wanted = normalize(entity or "")
    for name in raises:
        if wanted and wanted in normalize(name):
            return f"errors.{codegen.sanitize(name)}"
    if raises:
        return f"errors.{codegen.sanitize(raises[0])}"
    entity_error = _registered_error(ctx, entity)
    if entity_error:
        return f"errors.{codegen.sanitize(entity_error)}"
    return "LookupError"


def _verb_tokens(name):
    """Lowercased `_`/`-`-separated tokens of a method name."""
    return [token for token in re.split(r"[_-]+", str(name or "").lower()) if token]


def _name_tokens(name):
    """Lowercased tokens of a camelCase, snake_case or kebab-case name."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or ""))
    return [token for token in re.split(r"[^a-z0-9]+", spaced.lower())
            if token]


def _comparison_phrase(text):
    """`(operator, phrase)` for a documented numeric comparison, or `(None, None)`.

    Negated forms are parsed before their positive counterparts: "must not be
    greater than" is `<=`, not `>`. "Not greater than" and "no more than" are
    the same constraint; "not less than" and "at least" are `>=`.
    """
    patterns = (
        (r"\b(?:not\s+(?:be\s+)?greater\s+than|"
         r"no\s+(?:more|greater)\s+than|at\s+most)\b", "<="),
        (r"\b(?:not\s+(?:be\s+)?less\s+than|"
         r"no\s+less\s+than|at\s+least)\b", ">="),
        (r"\b(?:strictly\s+)?greater\s+than\b", ">"),
        (r"\b(?:strictly\s+)?less\s+than\b", "<"),
    )
    for pattern, operator in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return operator, match.group(0)
    return None, None


def _error_named(ctx, *hints):
    """A registered error whose normalized name mentions one of the hints."""
    for error in ctx.get("errors") or []:
        if not isinstance(error, dict) or not isinstance(error.get("name"), str):
            continue
        lowered = normalize(error["name"])
        if any(hint in lowered for hint in hints):
            return f"errors.{codegen.sanitize(error['name'])}"
    return None


def _is_date_type(declared):
    return str(declared or "").strip().lower() in ("date", "datetime", "timestamp")


class _Unmappable(Exception):
    """A criteria parameter no field satisfies.

    A body built from it would raise ValueError on every call — not a
    mechanical reading. Emission catches this and writes a stub instead.
    """

    def __init__(self, param):
        super().__init__(param)
        self.param = param

