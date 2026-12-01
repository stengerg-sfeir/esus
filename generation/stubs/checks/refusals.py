"""First-pass refusals: empty bodies, imports and store calls."""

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




def _body_refusal(body, module_names, store_names, model_names=frozenset(),
                  error_names=frozenset()):
    """Why this answer may not replace a stub, or None when it may.

    Compilation is checked by the caller; this catches the ways a
    compiling body still cannot work: the model kept the refusal, imported
    a module outside the prompt's allowed list, or invented an API surface
    the module, store, models or errors never defined (`self.helper`,
    `self._store.frobnicate`, `models.date_today`,
    `errors.BookUnavailableError`).
    """
    if not body or all(not line.strip() for line in body):
        return "the model returned nothing"
    text = "\n".join(body)
    if "NotImplementedError" in text:
        return "the model kept it unimplemented"
    for match in re.finditer(r"^\s*(?:from\s+([\w.]+)|import\s+([\w.]+))",
                             text, re.M):
        module = (match.group(1) or match.group(2)).split(".")[0]
        if module not in BODY_IMPORTS:
            return (f"imports `{module}`, which is not one of the modules "
                    "the prompt allows")
    unknown = sorted({name for name in re.findall(r"self\.(\w+)", text)
                      if name not in module_names})
    if unknown:
        return f"calls self.{unknown[0]}, which the module does not define"
    invented = sorted({name for name in re.findall(r"self\._store\.(\w+)", text)
                       if name not in store_names})
    if invented:
        return (f"calls self._store.{invented[0]}, which the store does not "
                "define")
    invented = sorted({name for name in re.findall(r"\bmodels\.(\w+)", text)
                       if name not in model_names})
    if invented:
        return f"calls models.{invented[0]}, which models.py does not define"
    invented = sorted({name for name in re.findall(r"\berrors\.(\w+)", text)
                       if name not in error_names})
    if invented:
        return f"calls errors.{invented[0]}, which errors.py does not define"
    return None


def _store_call_complaints(tree, info, module_text, files):
    """Reject a store call the generated `Store` cannot execute.

    A live `close_loan` body called `self._store.update("Book", self.PK,
    book)`: `update` also needs the record key and the changed values, and a
    Book's key is `id`, not the Loan repository's `self.PK`.  Both are
    signature facts from the generated modules, not domain guesses.
    """
    signatures = _store_signatures(files.get("store.py") or "")
    if not signatures:
        return []
    current = _class_constants(module_text, info.get("cls"))
    primary_keys = _schema_primary_keys(files)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id == "self"
                and node.func.value.attr == "_store"):
            continue
        name = node.func.attr
        signature = signatures.get(name)
        if signature is None:
            continue
        provided = len(node.args)
        keywords = {keyword.arg for keyword in node.keywords
                    if keyword.arg is not None}
        starred = any(keyword.arg is None for keyword in node.keywords)
        missing = [param for index, param in enumerate(signature["names"])
                   if index >= provided and index < signature["required"]
                   and param not in keywords]
        if missing and not starred:
            found.append(
                f"calls `self._store.{signature['display']}` but supplies "
                f"{provided} positional argument(s); missing "
                f"{', '.join(missing)}")
            continue
        if not signature["varargs"] and not starred \
                and provided > signature["total"]:
            found.append(
                f"calls `self._store.{signature['display']}` with {provided} "
                f"positional arguments; it accepts at most {signature['total']}")
            continue
        if name not in ("get", "update", "delete") or not node.args:
            continue
        entity_arg = node.args[0]
        if not (isinstance(entity_arg, ast.Constant)
                and isinstance(entity_arg.value, str)):
            continue
        entity = entity_arg.value
        target_key = primary_keys.get(entity)
        if not target_key:
            continue
        pk_arg = node.args[1] if len(node.args) > 1 else next(
            (keyword.value for keyword in node.keywords
             if keyword.arg == "pk_name"), None)
        pk_value = None
        if isinstance(pk_arg, ast.Constant) and isinstance(pk_arg.value, str):
            pk_value = pk_arg.value
        elif (isinstance(pk_arg, ast.Attribute)
              and isinstance(pk_arg.value, ast.Name)
              and pk_arg.value.id == "self"):
            pk_value = current.get(pk_arg.attr)
        if pk_value is not None and pk_value != target_key:
            found.append(
                f"uses {pk_value!r} as the key field for {entity!r}, whose "
                f"primary key is {target_key!r}; use {target_key!r}")
    return found


def _state_transition_complaints(tree, info, files):
    """A state-verb service body must store the entity's new state.

    `confirm_order` reserves stock and creates an invoice, but a live body
    stopped there and left the order pending.  The method name states a
    transition and the model has a status field, so the missing write is a
    contract violation, not a domain guess.  The body may store it through a
    repository `update(..., status=...)`, a directly named update method, or
    a field assignment; only a body with none of those is refused.
    """
    if info.get("file") != "services.py":
        return []
    name = _stub_method(info)
    tokens = [token for token in re.split(r"[^a-z0-9]+", name.lower())
              if token]
    verb = next((token for token in tokens if token in _STATE_VERBS), None)
    if verb is None:
        return []
    noun = "".join(token for token in tokens
                   if token != verb and token not in ("by", "id", "the"))
    fields = _field_map(files.get("models.py") or "")
    model = None
    for cls in fields:
        flat = normalize(cls)
        if flat and (normalize(noun).endswith(flat) or flat in normalize(noun)):
            if model is None or len(flat) > len(normalize(model)):
                model = cls
    if model is None:
        return []
    state_field = next((field for field in fields[model]
                        if normalize(field) in ("status", "state")), None)
    if state_field is None:
        return []
    wanted = normalize(state_field)
    updated = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Attribute)
                        and normalize(target.attr) == wanted):
                    updated = True
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if normalize(func.attr) in (
                f"update{wanted}", f"set{wanted}", f"change{wanted}"):
            updated = True
        if func.attr != "update":
            continue
        if any(keyword.arg and normalize(keyword.arg) == wanted
               for keyword in node.keywords):
            updated = True
    if updated:
        return []
    expected = _STATE_VERBS[verb]
    return [f"the method name says `{verb}`, so `{model}.{state_field}` must "
            f"become `{expected!r}`, but the body never stores "
            f"`{state_field}`; add the repository update after the other "
            "writes"]

