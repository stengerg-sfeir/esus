"""Store and date criteria complaints."""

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




def _date_assignment_complaints(tree):
    """Reject an integer expression stored as a date.

    `due_date=book.published_year + 10` compiles and then fails at the first
    `.isoformat()`; a date field accepts a date, a datetime, an ISO string or
    `None`, and arithmetic only makes sense with `datetime.timedelta`.
    """
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            name = keyword.arg or ""
            if not (name.endswith(("_date", "_time"))
                    or name in ("date", "time")):
                continue
            value = keyword.value
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            bad = (isinstance(value, ast.Constant)
                   and isinstance(value.value, (int, float)))
            if isinstance(value, ast.BinOp):
                timedelta = any(
                    isinstance(inner, ast.Attribute)
                    and inner.attr == "timedelta"
                    for inner in ast.walk(value))
                bad = bad or not timedelta
            if bad:
                found.append(
                    f"sets `{name}` from an arithmetic expression that is not "
                    "a date; use a date/datetime or `datetime.timedelta`")
    return found


def _store_operator_complaints(tree):
    """Reject a `select` operator the store does not implement.

    Criteria reach `select` as a literal list or through a name the body
    fills first (`criteria.append(('return_date', 'is', None))`); both are
    read, because a live body used the unsupported `is` that way and the
    store raised `unknown operator` at run time.
    """
    supported = set(config.STORE_CONTRACT.criteria_operators)
    allowed = ", ".join(f"`{name}`" for name in
                        config.STORE_CONTRACT.criteria_operators)
    items, names = [], set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "select"):
            continue
        owner = node.func.value
        if not (isinstance(owner, ast.Attribute) and owner.attr == "_store"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "self"):
            continue
        if len(node.args) < 2:
            continue
        criteria = node.args[1]
        if isinstance(criteria, (ast.List, ast.Tuple)):
            items.extend(criteria.elts)
        elif isinstance(criteria, ast.Name):
            names.add(criteria.id)
    if names:
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id in names \
                    and isinstance(node.value, (ast.List, ast.Tuple)):
                items.extend(node.value.elts)
            elif isinstance(node, ast.AugAssign) \
                    and isinstance(node.target, ast.Name) \
                    and node.target.id in names \
                    and isinstance(node.value, (ast.List, ast.Tuple)):
                items.extend(node.value.elts)
            elif isinstance(node, ast.Call) \
                    and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id in names and node.args:
                if node.func.attr in ("append", "insert"):
                    items.append(node.args[-1])
                elif node.func.attr == "extend" \
                        and isinstance(node.args[0], (ast.List, ast.Tuple)):
                    items.extend(node.args[0].elts)
    found = []
    for item in items:
        if not (isinstance(item, (ast.Tuple, ast.List))
                and len(item.elts) >= 2):
            continue
        operator = item.elts[1]
        if isinstance(operator, ast.Constant) \
                and isinstance(operator.value, str) \
                and operator.value not in supported:
            message = (f"calls `self._store.select` with operator "
                       f"`{operator.value}`; the store supports only "
                       f"{allowed}")
            if operator.value in _OPERATOR_SYNONYMS:
                message += (f"; write `{_OPERATOR_SYNONYMS[operator.value]}` "
                            "(a null test is `eq` with `None`)"
                            if _OPERATOR_SYNONYMS[operator.value] == "eq"
                            else f"; write "
                                 f"`{_OPERATOR_SYNONYMS[operator.value]}`")
            if message not in found:
                found.append(message)
    return found

