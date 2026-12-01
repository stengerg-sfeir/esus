"""Call-shape complaints: keywords, positional dicts and scalar returns."""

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
    _repo_name, _signature_parameters,
)
from .normalisers import (  # noqa: F401
    _keyword_parameter,
)



def _entity_create_usage_complaints(tree, references_text):
    """Reject an entity returned by `create` used as a scalar id.

    Repositories return the created model; a body that assigns
    `order_id = OrderRepository.create(...)` then calls
    `read_one(id=order_id)` has mistaken the record for its key. The signatures
    come from the generated repositories module, so this is independent of the
    domain and of the method name.
    """
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3).strip()
    if not returns:
        return []
    scalar = re.compile(
        r"^(?:int|bool|float|str|None|NoneType|UUID|Any|dict|list\[)"
        r"(?:\s*\|.*)?$", re.IGNORECASE)
    created = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if not isinstance(func, ast.Attribute):
            continue
        repo = _repo_name(func.value)
        if repo is None:
            continue
        declared = returns.get((repo, func.attr))
        if not declared or scalar.match(declared):
            continue
        created[node.targets[0].id] = f"{repo}.{func.attr}"
    found = []
    for name, call in created.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "id" or (keyword.arg or "").endswith("_id"):
                    if isinstance(keyword.value, ast.Name) and keyword.value.id == name:
                        found.append(
                            f"`{name}` is assigned from `{call}`, which returns "
                            "an entity, but is passed as an id; read the created "
                            f"record's key (`{name}.id` or its declared primary key)")
                        break
            if found and found[-1].startswith(f"`{name}`"):
                break
        # A positional id into a repository read/update/delete is the same
        # mistake without a keyword to inspect.
        if any(item.startswith(f"`{name}`") for item in found):
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_one", "update", "delete")):
                continue
            if any(isinstance(arg, ast.Name) and arg.id == name
                   for arg in node.args):
                found.append(
                    f"`{name}` is assigned from `{call}`, which returns an "
                    f"entity, but is passed as an id to `{node.func.attr}`; "
                    f"use `{name}.id` or its declared primary key")
                break
    return found


def _keyword_call_complaints(tree, references_text):
    """Reject a repository keyword the repository signature does not define."""
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None:
            continue
        params = signatures.get((repo, method.attr))
        if params is None:
            continue
        for keyword in node.keywords:
            if keyword.arg is None or keyword.arg in params:
                continue
            declared = ("none: it takes no parameters" if not params
                        else f"`{params[0]}`" if len(params) == 1
                        else "one of " + ", ".join(
                            f"`{name}`" for name in params))
            suggestion = ""
            if not node.args:
                used = set()
                ordered = []
                for item in node.keywords:
                    matched = (None if item.arg is None
                               else _keyword_parameter(item.arg, params, used))
                    if matched is None:
                        ordered = None
                        break
                    used.add(matched)
                    ordered.append(ast.unparse(item.value))
                if ordered:
                    suggestion = (
                        f"; write `{ast.unparse(node.func)}("
                        + ", ".join(ordered) + ")`")
            found.append(
                f"passes keyword `{keyword.arg}` to `{repo}.{method.attr}`, "
                f"whose declared parameter is {declared}; pass the value "
                f"positionally or use the declared keyword{suggestion}")
            break
    return found


def _positional_dict_complaints(tree, references_text):
    """Reject a field dict passed into a scalar repository parameter.

    A method that declares scalar parameters does not take a field dict;
    only a method that declares a mapping (`update(id, data)`) does.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    mapping_names = {"data", "updates", "values", "patch", "fields"}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None:
            continue
        params = signatures.get((repo, method.attr))
        if params is None:
            continue
        for index, argument in enumerate(node.args):
            if not isinstance(argument, ast.Dict):
                continue
            if index < len(params) and params[index] in mapping_names:
                continue
            target = params[index] if index < len(params) else "an extra parameter"
            found.append(
                f"passes a dict positionally to `{repo}.{method.attr}(...)`, "
                f"where parameter {index + 1} is `{target}`; pass the field "
                "as a keyword instead")
            break
    return found


def _scalar_return_complaints(tree, references_text):
    """Reject a scalar repository result treated as a record.

    A repository `create(...) -> int` returns the new id. A body that
    assigns it to a record variable and reads its fields crashes; the
    record must be read back first.
    """
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(
            r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3)
    if not returns:
        return []
    scalar = re.compile(
        r"^(?:int|bool|float|str|None|NoneType)"
        r"(?:\s*\|\s*(?:None|NoneType))?$")
    assigned = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        value = node.value
        if not (isinstance(target, ast.Name) and isinstance(value, ast.Call)):
            continue
        func = value.func
        if not isinstance(func, ast.Attribute):
            continue
        repo = _repo_name(func.value)
        if repo is None:
            continue
        declared = returns.get((repo, func.attr))
        if declared and scalar.match(declared):
            assigned[target.id] = f"{repo}.{func.attr}"
    found = []
    for name, call in assigned.items():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == name):
                found.append(
                    f"assigns `{name} = {call}(...)`, which returns "
                    "a scalar (the new id), then reads "
                    f"`{name}.{node.attr}` as if it were a record; read it "
                    "back with `read_one` first")
                break
    return found


def _repository_call_complaints(tree, references_text):
    """Reject a method called on a repository that does not define it.

    A service body guessed a repository finder that did not exist
    while the method is declared on `CategoryRepository`; the call reads
    fine and fails only when reached. The module's own repository
    signatures are the only authority.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    owners = {}
    for repo, method in signatures:
        owners.setdefault(method, set()).add(repo)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None or (repo, method.attr) in signatures:
            continue
        elsewhere = sorted(owners.get(method.attr, set()) - {repo})
        if elsewhere:
            found.append(
                f"calls `{repo}.{method.attr}(...)`, but {repo} does not "
                f"define `{method.attr}`; it is declared on "
                + " or ".join(f"`{name}`" for name in elsewhere))
        else:
            found.append(
                f"calls `{repo}.{method.attr}(...)`, but no repository "
                "declares that method")
    return found

