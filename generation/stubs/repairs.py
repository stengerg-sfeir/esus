"""Stub subsystem module.

Split by responsibility; the package re-exports the public surface.
"""

from __future__ import annotations

import ast
import builtins
import datetime
import io
import json
import os
import re
import sys
import textwrap
import tokenize

from kernel import codegen
from kernel.consistency.naming import normalize
from kernel.extraction import runner
from kernel.extraction.contracts import contract_for

from ..constants import (
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from ..context import primary_key_of
from . import config



def repair_invented_state_guards(files, ctx):
    """Remove a state guard only when a human-confirmed contract says so.

    A missing or inferred contract is not evidence that a guard is invented;
    it may simply be an incomplete extraction. Preserve the guard unless a
    contract for the same holder/method was reviewed by a human and declares
    no preconditions at all. A reviewed contract with any precondition keeps
    the guard as well.
    """
    contracts = ctx.get("contracts") or []
    trusted = set()
    declared = set()
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        key = (str(contract.get("holder") or ""),
               str(contract.get("method") or ""))
        if str(contract.get("decided_by") or "").lower() in (
                "user", "human", "reviewed", "confirmed"):
            trusted.add(key)
        if any(isinstance(item, dict) and item.get("check")
               for item in contract.get("preconditions") or []):
            declared.add(key)
    pattern = re.compile(
        r"(?m)^(?P<indent>[ \t]*)if\s+\w+\.(?:status|state)\s*!=\s*"
        r"(['\"]).*?\2\s*:\s*\n"
        r"(?P=indent)[ \t]+raise\s+errors\.[A-Za-z_][A-Za-z0-9_]*[^\n]*\n")
    for filename in ("services.py", "repositories.py"):
        text = files.get(filename)
        if not isinstance(text, str):
            continue

        def repl(match):
            current_holder = None
            current_method = None
            for line in text[:match.start()].splitlines():
                stripped = line.strip()
                if stripped.startswith("class "):
                    current_holder = stripped[6:].split("(")[0].strip().rstrip(":")
                    current_method = None
                elif stripped.startswith("def ") and "(" in stripped:
                    current_method = stripped[4:].split("(")[0].strip()
            key = (current_holder, current_method)
            if key not in trusted or key in declared:
                return match.group(0)
            return ""

        updated = pattern.sub(repl, text)
        if updated != text:
            files[filename] = updated
    return files


def repair_related_primary_keys(files, ctx):
    """Use the related model's PK when a repository body says `self.PK`.

    An LLM body occasionally writes `self._store.get('Category', self.PK, ...)`
    while `self.PK` belongs to the current repository.  The model graph has the
    related primary key; substitute it rather than leaving a lookup that only
    works when both entities happen to use `id`.
    """
    text = files.get("repositories.py")
    if not isinstance(text, str):
        return files, []
    pattern = re.compile(
        r"self\._store\.get\((['\"])([A-Za-z_][A-Za-z0-9_]*)\1\s*,\s*self\.PK\s*,")
    repaired = []
    def replace(match):
        entity = match.group(2)
        primary = primary_key_of(ctx, entity)
        if not primary or normalize(primary) == "pk":
            return match.group(0)
        repaired.append(f"{entity}.{primary}")
        return f"self._store.get({match.group(1)}{entity}{match.group(1)}, {primary!r},"
    text = pattern.sub(replace, text)
    if repaired:
        files["repositories.py"] = text
    return files, repaired


def repair_service_dates(files):
    """Make generated service date parsing accept dates and ISO strings."""
    text = files.get("services.py")
    if not isinstance(text, str):
        return files
    marker = "__ESUS_AS_DATE_IMPL__"
    text = text.replace(
        "return datetime.date.fromisoformat(str(value))",
        f"return {marker}(str(value))")
    text = text.replace("datetime.date.fromisoformat(", "_as_date(")
    text = text.replace(f"{marker}(", "datetime.date.fromisoformat(")
    # A model body often slices a date field directly (`expense_date[:7]`)
    # after `_as_date` has already turned the CLI value into a date object.
    text = re.sub(
        r"(\b[A-Za-z_]\w*\.\w*(?:date|_at))\s*\[",
        lambda match: f"str({match.group(1)})[", text)
    # The same body may compare a string date to a date-typed parameter.
    text = re.sub(
        r"(\b\w+_date_str)\s*([<>]=?)\s*(start_date|end_date|from_date|to_date)\b",
        lambda match: (f"{match.group(1)} {match.group(2)} "
                       f"str({match.group(3)})[:10]"), text)
    files["services.py"] = text
    return files


def normalize_state_spellings(files, ctx):
    """Use the spelling the documents use for a state literal.

    Model-written bodies sometimes mix `canceled` and `cancelled` even when
    the error/invariant text chooses one. Only string literals are changed,
    and only when one spelling is present in the requirements/error/invariant
    text.
    """
    document_text = " ".join([
        str(ctx.get("requirements") or ""),
        " ".join(str(item.get("description") or "")
                 for item in ctx.get("errors") or [] if isinstance(item, dict)),
        " ".join(str(item.get("text") or "")
                 for item in ctx.get("invariants") or [] if isinstance(item, dict)),
    ]).lower()
    replacements = {}
    for variants in (("canceled", "cancelled"),
                     ("cancelation", "cancellation")):
        present = [variant for variant in variants
                   if re.search(rf"\b{re.escape(variant)}\b", document_text)]
        # Conflicting vocabularies are not resolved by picking one; leave the
        # text untouched for review instead of rewriting half the documents.
        if len(present) == 1:
            chosen = present[0]
            for variant in variants:
                if variant != chosen:
                    replacements[variant] = chosen
    if not replacements:
        return files
    for filename, text in list(files.items()):
        if not isinstance(text, str) or not filename.endswith(".py"):
            continue
        for old, new in replacements.items():
            text = text.replace(f'"{old}"', f'"{new}"')
            text = text.replace(f"'{old}'", f"'{new}'")
        files[filename] = text
    return files

