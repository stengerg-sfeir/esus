"""Contract checks: preconditions, guards, reads and writes."""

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
    _assigned_values, _call_names, _contract_literal, _expression, _field_writes, _last_name, _mentions_field, _mentions_field_resolved, _negated_expression, _raise_guard_positions, _raise_guards, _raise_names, _read_usage, _repo_name, _resolved_binops, _rhs_has_literal, _same_expression, _same_expression_ignoring_alias, _with_assignment,
)



def _precondition_match(precondition, tree):
    """The parts of a parseable precondition, or None.

    Returns `(error, check, expected, opposite, target, assigned)`: the
    exception name, the contract expression, the guard that satisfies it,
    the inverted guard, the field being compared (when it is an ordering
    comparison), and the values the body assigns to that field.
    """
    error = _last_name(precondition.get("error") or "")
    raise_when = precondition.get("raise_when")
    check = _expression(precondition.get("check") or "")
    if not error or check is None or raise_when not in ("true", "false"):
        return None
    expected = check if raise_when == "true" \
        else _negated_expression(check)
    opposite = _negated_expression(check) if raise_when == "true" else check
    target = None
    if isinstance(check, ast.Compare) and len(check.ops) == 1 \
            and isinstance(check.ops[0], (ast.Gt, ast.Lt, ast.GtE, ast.LtE)):
        target = ast.unparse(check.left)
    assigned = _assigned_values(tree, target) if target else []
    return error, check, expected, opposite, target, assigned


def _guard_satisfies(guard, expected, target, assigned):
    """True when `guard` is the contract condition, allowing the assigned
    temporary (`now > due` for `field = now; field > due`)."""
    if _same_expression(guard, expected) \
            or _same_expression_ignoring_alias(guard, expected):
        return True
    if target is None:
        return False
    return any(_same_expression(guard, _with_assignment(expected, target, value))
               or _same_expression_ignoring_alias(
                   guard, _with_assignment(expected, target, value))
               for value in assigned)


def _raise_when_complaints(tree, precondition, judge=None, body_text=""):
    """Check a comparison's polarity, when the contract states its trigger.

    `raise_when` says whether the named error fires when the condition is
    true or when it is false. A precondition such as `loan is returned`
    usually fires on true; a precondition such as `copies > 0` fires on
    false. Without that bit the same record can be rendered backwards, and
    a body can raise the right error at the wrong time while passing every
    name-and-call check.
    """
    match = _precondition_match(precondition, tree)
    if match is None:
        return []
    error, check, expected, opposite, target, assigned = match
    guards = _raise_guards(tree, error)
    if not guards:
        if _last_name(error) in _raise_names(tree):
            return [
                f"raises `{error}` without a recognized conditional guard; "
                f"the confirmed contract requires the raise when "
                f"`{precondition['check']}` is {precondition['raise_when']}"
            ]
        return []
    if any(_guard_satisfies(guard, expected, target, assigned)
           for guard in guards):
        return []
    if any(_same_expression(guard, opposite) for guard in guards):
        return [
            f"raises `{error}` when `{precondition['check']}` is "
            f"{'false' if precondition['raise_when'] == 'true' else 'true'}; "
            f"the confirmed contract raises it when the condition is "
            f"{precondition['raise_when']}"]
    # A guard that is not the contract's text may still mean the same thing
    # (a loop for `any(...)`, a local for a repeated read). Alias-equivalent
    # conditions are accepted structurally. Anything else is refused; the
    # body-writing model is never used as its own judge. An external,
    # independent `judge` may be supplied by the caller if one exists.
    reason = None
    if judge is not None:
        equivalent, reason = judge(precondition, body_text)
        if equivalent:
            return []
    return [
        f"raises `{error}` but not when `{precondition['check']}` is "
        f"{precondition['raise_when']}; the confirmed contract requires "
        "that branch"
        + (f" (equivalence check: {reason})" if reason else "")]


def _precondition_order_complaints(tree, contract):
    """Reject a check that runs after the write its value depends on.

    A live return body put the late-return check after `update_loan(...)`,
    so a refused return still saved the loan and incremented the copies.
    A precondition is checked before the write, even when it compares a
    value the body is about to assign.
    """
    assigned_targets = {effect.get("target") for effect in
                        (contract.get("effects") or [])
                        if effect.get("op") == "set" and effect.get("target")}
    writes = {}
    for effect in contract.get("effects") or []:
        if effect.get("write") and effect.get("target"):
            writes.setdefault(effect["target"], set()).add(
                _last_name(effect["write"]))
    found = []
    for precondition in contract.get("preconditions") or []:
        match = _precondition_match(precondition, tree)
        if match is None:
            continue
        error, _check, expected, _opposite, target, assigned = match
        if target is None or target not in assigned_targets:
            continue
        guard_lines = [
            line for guard, line in _raise_guard_positions(tree, error)
            if _guard_satisfies(guard, expected, target, assigned)]
        if not guard_lines:
            continue
        names = writes.get(target) or set()
        if not names:
            continue
        call_lines = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute):
                name = node.func.attr
            elif isinstance(node.func, ast.Name):
                name = node.func.id
            else:
                continue
            if name in names:
                call_lines.append(node.lineno)
        if call_lines and min(guard_lines) > min(call_lines):
            found.append(
                f"checks `{precondition['check']}` after calling "
                f"`{sorted(names)[0]}(...)`; a precondition must be checked "
                "before the write")
    return found


def _call_target_count(tree, call):
    """How many calls target the exact `Repository.method` in a contract."""
    parts = str(call).split(".")
    repo_name, method_name = ((parts[-2], parts[-1]) if len(parts) >= 2
                              else (None, _last_name(call)))
    count = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == method_name):
            continue
        if repo_name is None or _repo_name(node.func.value) == repo_name:
            count += 1
    return count


def _contract_complaints(tree, contract, judge=None, body_text=""):
    """Check the human-confirmed method contract, using only its vocabulary.

    Every target, call, error and field below comes from the record. This
    function has no `copies`, `return_date`, `stock_qty` or `book` in it; the
    same checks serve a library return and a factory consumption.
    """
    if not isinstance(contract, dict):
        return []
    found = []
    text = ast.unparse(tree)
    calls = _call_names(tree)
    raises = _raise_names(tree)

    for effect in contract.get("effects") or []:
        target = effect.get("target") or ""
        field = _last_name(target)
        writes = _field_writes(tree, field)
        if not writes:
            found.append(
                f"the confirmed contract changes `{target}`, but the body "
                f"never writes `{field}`")
            continue
        op = effect.get("op")
        if op in ("increment", "decrement"):
            wanted = ast.Add if op == "increment" else ast.Sub
            matched = False
            for node, value in writes:
                if isinstance(node, ast.AugAssign) \
                        and isinstance(node.op, wanted):
                    matched = True
                    break
                for expression in _resolved_binops(tree, value):
                    if isinstance(expression.op, wanted) \
                            and (_mentions_field_resolved(
                                tree, expression.left, field)
                                 or _mentions_field_resolved(
                                     tree, expression.right, field)):
                        matched = True
                        break
                if matched:
                    break
            if not matched:
                found.append(
                    f"the confirmed contract says {op} `{target}`, but the "
                    f"body does not {op} `{field}`")
        if effect.get("write"):
            write = _last_name(effect["write"])
            if write not in calls:
                found.append(
                    f"the confirmed contract saves `{target}` with "
                    f"`{effect['write']}(...)`, but the body never calls "
                    f"`{write}`")
        if effect.get("op") == "set" and str(effect.get("value", "")).lower() \
                == "now" and not ({"now", "today", "utcnow"} & calls):
            found.append(
                f"the confirmed contract sets `{target}` to `now`, but the "
                "body never reads the current time")
        if effect.get("op") == "set":
            value = effect.get("value")
            expected, checkable = _contract_literal(value)
            checkable = checkable and str(value).lower() != "now"
            if checkable and not any(
                    _rhs_has_literal(rhs, expected, target)
                    for _node, rhs in writes):
                found.append(
                    f"the confirmed contract sets `{target}` to `{value}`, "
                    "but the body does not use that value")

    for create in contract.get("creates") or []:
        call = create.get("call")
        if call:
            times = _call_target_count(tree, call)
            if times == 0:
                found.append(
                    f"the confirmed contract creates `{create.get('class') or 'a record'}` "
                    f"through `{call}(...)`, but the body never calls "
                    f"`{call}`")
            elif times > 1:
                found.append(
                    f"the confirmed contract creates one "
                    f"`{create.get('class') or 'record'}` through "
                    f"`{call}(...)`, but the body calls "
                    f"`{call}` {times} times")

    for precondition in contract.get("preconditions") or []:
        error = precondition.get("error")
        if error and _last_name(error) not in raises:
            found.append(
                f"the confirmed contract requires `{precondition.get('check')}` "
                f"to raise `{error}`, but the body never raises it")
        if error and precondition.get("raise_when") in ("true", "false"):
            found.extend(_raise_when_complaints(
                tree, precondition, judge, body_text))

    found.extend(_precondition_order_complaints(tree, contract))

    constants = {node.value for node in ast.walk(tree)
                 if isinstance(node, ast.Constant)
                 and isinstance(node.value, str)}
    attributes = {node.attr for node in ast.walk(tree)
                  if isinstance(node, ast.Attribute)}
    for read in contract.get("reads") or []:
        entity, field = read.get("entity") or "", read.get("field") or ""
        read_found, field_found = _read_usage(tree, read)
        if not read_found:
            found.append(
                f"the confirmed contract reads `{entity}.{field}`, but the "
                f"body never reads `{entity}`")
        elif not field_found:
            found.append(
                f"the confirmed contract reads `{entity}.{field}`, but the "
                f"body never uses its `{field}`")

    keywords = {keyword.arg for node in ast.walk(tree)
                if isinstance(node, ast.Call) for keyword in node.keywords
                if keyword.arg}
    for derive in contract.get("derives") or []:
        target, value = derive.get("target") or "", derive.get("value")
        field = _last_name(target)
        # The value is carried by an assignment, a keyword (`replace(...,
        # status='overdue')`) or a mapping key; the literal must appear too.
        if not (str(value) in constants
                and (field in attributes or field in constants
                     or field in keywords)):
            found.append(
                f"the confirmed contract derives `{target}` = {value!r} on "
                "the returned records, but the body never sets it")
        saves = sorted(name for name in calls if name.startswith("update"))
        if saves:
            found.append(
                f"the confirmed contract derives `{target}` in memory only, "
                f"but the body calls `{saves[0]}`, which saves it")

    for rule in contract.get("forbid") or []:
        target, reads = rule.get("target") or "", rule.get("reads") or ""
        target_field, read_field = _last_name(target), _last_name(reads)
        for _node, value in _field_writes(tree, target_field):
            if _mentions_field(value, read_field):
                found.append(
                    rule.get("message")
                    or f"`{target}` is set from `{reads}`; the confirmed "
                       "contract forbids it")
                break
    return found

