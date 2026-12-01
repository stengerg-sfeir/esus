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
from . import config

from .checks import _signature_parameters
from .parser import _class_names


def _public_methods(methods):
    """Declared methods a body may call (no dunder lifecycle hooks)."""
    return [name for name in methods
            if not (name.startswith("__") and name.endswith("__"))]


def _repository_primary_key(references_text, repo):
    """The `PK` class attribute a repository declares, or `id`."""
    inside = False
    for line in (references_text or "").splitlines():
        if re.match(rf"^class {re.escape(repo)}\b", line):
            inside = True
            continue
        if inside and re.match(r"^class \w", line):
            break
        if inside:
            match = re.match(r"\s+PK\s*=\s*['\"](\w+)['\"]", line)
            if match:
                return match.group(1)
    return "id"


def _repository_returns(references_text):
    """`{(class, method): return annotation}` from the repositories source."""
    returns = {}
    try:
        tree = ast.parse(references_text or "")
    except SyntaxError:
        return returns
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                returns[(node.name, item.name)] = (
                    ast.unparse(item.returns) if item.returns else "")
    return returns


def _model_for_local(name, files):
    """The model class a local variable name denotes, when unambiguous."""
    classes = sorted(_class_names(files.get("models.py") or ""))
    wanted = normalize(name)
    for cls in classes:
        flat = normalize(cls)
        if flat == wanted or flat + "s" == wanted or wanted + "s" == flat:
            return cls
    return None


def _repository_for_model(model, signatures):
    """The repository class whose entity name matches `model`."""
    for owner in sorted({owner for owner, _method in signatures}):
        base = re.sub(r"Repository$", "", owner)
        if model and normalize(base) == normalize(model):
            return owner
    return None


def _lookup_replacement(signatures, repo, keyword):
    """A declared read/find method on `repo` that accepts `keyword`."""
    candidates = []
    for (owner, method), params in signatures.items():
        if owner != repo or method == "read_one":
            continue
        if method.startswith(("create", "delete", "update")):
            continue
        if params is not None and keyword not in params:
            continue
        score = 0
        if method == "read_all":
            score += 5
        if keyword in method:
            score += 3
        if method.startswith(("read", "find", "get", "list", "search")):
            score += 2
        candidates.append((score, method, params))
    if not candidates:
        return None
    _score, method, params = sorted(candidates,
                                    key=lambda item: (-item[0], item[1]))[0]
    return method, params


def _first_record_usage(repo, method, returns):
    """How to use a declared finder's result: a record or a list."""
    annotation = returns.get((repo, method), "")
    if re.search(r"\b(?:list|List|Sequence|Iterable|set|Set|tuple|Tuple)\b",
                 annotation):
        return "keep `records[0] if records else None` from the returned list"
    return "use the record it returns"


def _persistence_hint(object_name, field, signatures, references_text, files):
    """A concrete repository call that would save one changed field."""
    model = _model_for_local(object_name, files)
    repo = _repository_for_model(model, signatures) if model else None
    if repo is None:
        return None
    methods = _public_methods(sorted({method for (owner, method) in signatures
                                      if owner == repo}))
    update = next((method for method in methods
                   if method == "update" or method.startswith("update_")),
                  None)
    primary = _repository_primary_key(references_text, repo)
    if update is None:
        # No declared write can save the change. A hint that merely lists
        # the other methods invited a live answer to call `create` instead
        # and duplicate the record; leaving the stub is the honest result.
        return None
    params = signatures.get((repo, update))
    if params is not None and field not in params:
        return (f"`{repo}.{update}` declares "
                f"{', '.join(f'`{p}`' for p in params)}; it does not declare "
                f"`{field}`. Use a declared field instead of "
                f"`{object_name}.{field}`.")
    return (f"`{object_name}.{field} = ...` only changes a dataclass copy. "
            f"Save it with `self._repos['{repo}'].{update}("
            f"{primary}={object_name}.{primary}, {field}=<new value>)`.")


def _hints_for_complaint(complaint, signatures, references_text, files):
    """Concrete corrections derived from the declared repository API."""
    if not signatures:
        return []
    methods_by_repo = {}
    for repo, method in signatures:
        methods_by_repo.setdefault(repo, set()).add(method)
    for repo in methods_by_repo:
        methods_by_repo[repo] = set(_public_methods(methods_by_repo[repo]))
    returns = _repository_returns(references_text)
    hints = []

    match = re.search(
        r"passes keyword `([^`]+)` to `(\w+)\.(\w+)`, whose declared "
        r"parameter is", complaint)
    if match:
        keyword, repo, method = match.groups()
        params = signatures.get((repo, method))
        if method == "update" or method.startswith("update_"):
            primary = _repository_primary_key(references_text, repo)
            if params is None or primary in params:
                record = re.sub(r"_id$", "", keyword) or "record"
                hints.append(
                    f"`{repo}.{method}` does not declare `{keyword}`. It "
                    f"takes the primary key as `{primary}`; call "
                    f"`self._repos['{repo}'].{method}("
                    f"{primary}={record}.{primary}, <field>=<value>)` with "
                    "the field keywords it declares.")
                return hints
        replacement = _lookup_replacement(signatures, repo, keyword)
        if replacement:
            name, _params = replacement
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. Look the "
                f"record up with `self._repos['{repo}'].{name}("
                f"{keyword}={keyword})`, then "
                f"{_first_record_usage(repo, name, returns)}.")
            return hints
        if (repo, "read_all") in signatures:
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. Read every "
                f"row with `self._repos['{repo}'].read_all()` and keep the "
                f"first record whose `{keyword}` field equals `{keyword}`, "
                "filtering in Python.")
        else:
            declared = ", ".join(f"`{name}`" for name in
                                 sorted(methods_by_repo.get(repo, ())))
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. `{repo}` "
                f"declares only {declared}; there is no declared finder for "
                f"`{keyword}`.")
        return hints

    match = re.search(
        r"calls `(\w+)\.(\w+)\(\.\.\.\)`, but ", complaint)
    if match:
        repo, method = match.groups()
        if method.startswith(("update", "save", "delete", "create")):
            # A missing write method has no safe substitute. Listing the
            # other methods here made a live answer call `create` to stand
            # in for an update and duplicate the record; keep the stub.
            return hints
        declared = sorted(methods_by_repo.get(repo, ()))
        if declared:
            reads = [name for name in declared
                     if name.startswith(("read", "find", "get", "list",
                                         "search"))
                     and re.search(r"\b(?:list|List|Sequence|Iterable|set|Set|"
                                   r"tuple|Tuple)\b",
                                   returns.get((repo, name), ""))]
            hint = (f"`{repo}` declares only "
                    + ", ".join(f"`{name}`" for name in declared)
                    + f". Do not call `{method}`.")
            if reads:
                hint += (" Use a declared collection read ("
                         + ", ".join(f"`{name}`" for name in reads)
                         + ") and filter its result in Python.")
            else:
                hint += " There is no declared collection finder on this repository."
            hints.append(hint)
        else:
            hints.append(f"`{repo}` declares no method `{method}`; use only "
                         "the methods the module shows.")
        return hints

    match = re.search(
        r"`(\w+)\.(\w+)` is changed, but `\w+` is never passed to an "
        r"update_\* method", complaint) \
        or re.search(
            r"changes `(\w+)\.(\w+)` in memory but never calls a repository "
            r"update", complaint) \
        or re.search(
            r"the confirmed contract changes `(\w+)\.(\w+)`, but the body "
            r"never writes", complaint)
    if match:
        hint = _persistence_hint(match.group(1), match.group(2),
                                 signatures, references_text, files)
        if hint:
            hints.append(hint)
        return hints

    match = re.search(
        r"raises `(\w+)` but not when (.+?) is false; the confirmed "
        r"contract requires that branch", complaint)
    if match:
        error, condition = match.groups()
        condition = condition.replace("`", "")
        error_names = _class_names(files.get("errors.py") or "")
        raised = f"errors.{error}" if error in error_names else error
        hints.append(
            f"Add the contract guard before any create/update: "
            f"`if not ({condition}): raise {raised}(...)`.")
        return hints

    match = re.search(
        r"`create\(\.\.\.\)` runs before `raise (\w+)\(\.\.\.\)`", complaint)
    if match:
        raise_name = match.group(1)
        error_names = _class_names(files.get("errors.py") or "")
        raised = f"errors.{raise_name}" if raise_name in error_names \
            else raise_name
        hints.append(
            "Move the guard before `create`: test the blocked condition "
            f"first, raise `{raised}` when it holds, and call `create` only "
            "after the guard passes.")
        return hints

    return hints


def _repair_hints(complaints, info, references_text, files):
    """Concrete corrections for the exact refusals, from the declared API.

    The repair ask already quotes what was wrong. A small model still has to
    infer the replacement call from that negative statement, and a live run
    repeated `read_one(tracking_code=...)` twice. These hints name the
    declared method and keyword that do work; they add no acceptance rule,
    so the next answer is judged by the same checks.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    hints, seen = [], set()
    for complaint in complaints or ():
        for hint in _hints_for_complaint(str(complaint), signatures,
                                         references_text, files):
            if hint not in seen:
                seen.add(hint)
                hints.append(hint)
    return hints[:6]

