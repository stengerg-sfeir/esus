"""Repository raise and post-write helpers."""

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

from ...constants import (
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from .. import config
from ..config import BODY_IMPORTS, _OPERATOR_SYNONYMS, _STATE_VERBS
from ..parser import (
    _call_owner, _declared_return, _direct_model, _field_map, _first_model,
    _method_returns, _method_signatures, _module_bindings, _return_annotation,
    _stub_method, _stub_parameter_optional, _stub_params, _target_names,
)
from ..prompt import _class_constants, _schema_primary_keys, _store_signatures

from .common import (  # noqa: F401
    _last_name,
)



def _raised_by_repository(files, raised_name):
    """True when a generated repository create can raise this error itself."""
    if not raised_name or not files:
        return False
    repositories = files.get("repositories.py") or ""
    return raised_name in repositories


def _permits_post_write_raise(requirement, contract, raised_name):
    """A requirement that says \"after insertion\" wants the row kept.

    The generic create-before-raise rule protects the usual case: a refused
    operation must not have stored its record. When the requirement itself
    asks for the check after the insert (a budget check that must include the
    new expense), the stored record is the intended outcome, so a raise the
    contract did not declare as a precondition may follow the create.
    """
    if not re.search(
            r"\bafter\s+(?:the\s+)?(?:insert(?:ion)?|creat(?:e|ion)|"
            r"sav(?:e|ing)|add(?:ing)?)\b",
            requirement or "", re.IGNORECASE):
        return False
    errors = {_last_name(item.get("error"))
              for item in (contract or {}).get("preconditions") or []
              if isinstance(item, dict) and item.get("error")}
    if raised_name in errors:
        return False
    # Only the error the clause is about may follow the write. The clause
    # names it in words (`budget exceeded`, `expense not found`); a plain
    # `ValueError` from input validation does not share a word and stays a
    # normal pre-write refusal.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raised_name or "")
    error_tokens = {token for token in re.findall(r"[a-z]{4,}",
                                                   spaced.lower())}
    error_tokens -= {"error", "exception"}
    if not error_tokens:
        return False
    # Read the clause around the after-insert phrase, not the whole
    # requirement. `add_expense` says the *budget* check runs after the insert
    # and also says the *category* must exist before it; the category error is
    # a pre-write refusal even though both words occur in the same requirement.
    for match in re.finditer(
            r"\bafter\s+(?:the\s+)?(?:insert(?:ion)?|creat(?:e|ion)|"
            r"sav(?:e|ing)|add(?:ing)?)\b",
            requirement or "", re.IGNORECASE):
        start = max(0, match.start() - 120)
        end = min(len(requirement), match.end() + 120)
        clause = requirement[start:end].lower()
        if error_tokens & set(re.findall(r"[a-z]{4,}", clause)):
            return True
    return False


def _block_chain(node, parents):
    """The statement blocks that enclose `node`, outermost first.

    A write in an ancestor block runs before a raise in a nested block;
    a write in one branch of an `if` does not run in the other branch.
    The chain keeps that distinction: `(If, body)` and `(If, orelse)`
    differ, so the create in an `else` is not blamed for the raise in the
    `if`.
    """
    chain, child = [], node
    while child in parents:
        parent = parents[child]
        branch = None
        for name in ("body", "orelse", "finalbody"):
            block = getattr(parent, name, None)
            if isinstance(block, list) and child in block:
                branch = name
                break
        if branch is None and child in getattr(parent, "handlers", []):
            branch = "handlers"
        if branch is not None:
            chain.append((id(parent), branch))
        child = parent
    chain.reverse()
    return chain


def _in_nested_function(node, parents):
    """Whether `node` sits inside a function defined within the body."""
    functions, child = 0, node
    while child in parents:
        parent = parents[child]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.Lambda)):
            functions += 1
        child = parent
    return functions > 1

