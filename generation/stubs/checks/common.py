"""Shared AST facts for stub-body checks: names, values and guards."""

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




def _last_name(value):
    """The final segment of a contract reference (`Repo.update_x` -> `update_x`)."""
    return str(value).rsplit(".", 1)[-1]


def _is_degenerate_answer(text):
    """True when a body answer collapsed into a short repetition.

    A looping model can fill the whole budget with one token, token sequence or
    line. Such an answer is never a body; keeping the stub is safer than
    splicing it. The thresholds are deliberately high so normal code is not
    flagged.
    """
    if not isinstance(text, str) or not text.strip():
        return False
    tail = text[-512:]
    if len(tail) >= 128 and len(set(tail)) == 1:
        return True
    tokens = re.findall(r"\S+", tail)
    if len(tokens) >= 24 and len(set(tokens[-24:])) == 1:
        return True
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return len(lines) >= 12 and len(set(lines[-12:])) == 1


def _target_names_of(target):
    """Field names a store target writes: an attribute or a string subscript."""
    if isinstance(target, (ast.Tuple, ast.List)):
        names = set()
        for item in target.elts:
            names |= _target_names_of(item)
        return names
    if isinstance(target, ast.Attribute):
        return {target.attr}
    if isinstance(target, ast.Subscript) \
            and isinstance(target.slice, ast.Constant) \
            and isinstance(target.slice.value, str):
        return {target.slice.value}
    return set()


def _assignment(node):
    """`(targets, value)` for an assignment, ann-assignment or aug-assignment."""
    if isinstance(node, ast.Assign):
        return node.targets, node.value
    if isinstance(node, ast.AugAssign):
        return [node.target], node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [node.target], node.value
    return [], None


def _mapping_items(node, tree):
    """`(key, value)` pairs of a dict literal or a local dict variable."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                yield key.value, value
        return
    if isinstance(node, ast.Name):
        for text in _assigned_values(tree, node.id):
            try:
                value = ast.parse(text, mode="eval").body
            except SyntaxError:
                continue
            yield from _mapping_items(value, tree)


def _field_writes(tree, field):
    """Every write of `field`, with the expression assigned or passed.

    A service saves through the repository API, so `update(return_date=...)`
    is a write exactly as `loan.return_date = ...` is; both shapes carry the
    value the contract checks need to see. A repository path may also build a
    patch mapping (`patch = {'stock': value}`) and pass it to
    `store.update(..., patch)`; the mapping key is the write.
    """
    writes = []
    for node in ast.walk(tree):
        targets, value = _assignment(node)
        if any(field in _target_names_of(target) for target in targets):
            writes.append((node, value))
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == field:
                    writes.append((node, keyword.value))
            for argument in node.args:
                for key, mapped in _mapping_items(argument, tree):
                    if key == field:
                        writes.append((node, mapped))
    return writes


def _mentions_field(node, field):
    """True when an expression reads `field` as an attribute or string key.

    Store records are dicts, so `record.get("stock_quantity")` is the
    documented read shape just as `record.stock_quantity` is for a model.
    Only the `.get`/`setdefault`/`pop` key counts; a bare string constant
    elsewhere (a log message) is not a field read.
    """
    if node is None:
        return False
    for inner in ast.walk(node):
        if field in _target_names_of(inner):
            return True
        if (isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr in ("get", "setdefault", "pop")
                and inner.args
                and isinstance(inner.args[0], ast.Constant)
                and inner.args[0].value == field):
            return True
    return False


def _mentions_field_resolved(tree, node, field, seen=None):
    """Like `_mentions_field`, following simple local assignments.

    A correct body often writes `current = wine.stock_quantity`, computes
    `new = current + quantity`, then assigns `wine.stock_quantity = new`.
    The contract is about the field, not the spelling of the local variable,
    so follow a Name back to its assigned expression before judging the
    increment.
    """
    if node is None:
        return False
    if _mentions_field(node, field):
        return True
    seen = set() if seen is None else seen
    if isinstance(node, ast.Name):
        if node.id in seen:
            return False
        seen = set(seen)
        seen.add(node.id)
        for value in _assigned_values(tree, node.id):
            try:
                inner = ast.parse(value, mode="eval").body
            except SyntaxError:
                continue
            if _mentions_field_resolved(tree, inner, field, seen):
                return True
    if isinstance(node, ast.BinOp):
        return (_mentions_field_resolved(tree, node.left, field, seen)
                or _mentions_field_resolved(tree, node.right, field, seen))
    return False


def _resolved_binops(tree, node, seen=None):
    """BinOps assigned to `node`, following simple local names."""
    if isinstance(node, ast.BinOp):
        return [node]
    if not isinstance(node, ast.Name):
        return []
    seen = set() if seen is None else seen
    if node.id in seen:
        return []
    seen = set(seen)
    seen.add(node.id)
    found = []
    for value in _assigned_values(tree, node.id):
        try:
            inner = ast.parse(value, mode="eval").body
        except SyntaxError:
            continue
        found.extend(_resolved_binops(tree, inner, seen))
    return found


def _contract_literal(value):
    """`(expected, checkable)` for a contract effect value.

    Contract values may be quoted Python literals (`'confirmed'`), bare
    string literals (`returned`) or parameter names (`new_role`). The proof
    still has to find one of those forms on the assigned RHS, never merely a
    matching word elsewhere in the body.
    """
    if value is None:
        return None, False
    if not isinstance(value, str):
        return value, True
    text = value.strip()
    if not text:
        return None, False
    try:
        return ast.literal_eval(text), True
    except (ValueError, SyntaxError):
        return text, True


def _target_expression(node, target):
    """Render `node` with the target object prefix removed.

    A contract value can name the field alone (`not is_active`) while the body
    names it through the target object (`not member.is_active`). Both prove
    the same assignment; an access through a different object does not.
    """
    owner = field = ""
    if isinstance(target, str) and "." in target:
        owner, field = target.rsplit(".", 1)
    try:
        expression = ast.parse(ast.unparse(node), mode="eval").body
    except (SyntaxError, ValueError):
        return None
    if owner:
        class Strip(ast.NodeTransformer):
            def visit_Attribute(self, attribute):
                self.generic_visit(attribute)
                if ast.unparse(attribute) == target:
                    return ast.copy_location(
                        ast.Name(id=field, ctx=ast.Load()), attribute)
                return attribute
        expression = Strip().visit(expression)
        ast.fix_missing_locations(expression)
    return ast.dump(expression, include_attributes=False)


def _rhs_has_literal(node, expected, target=""):
    """True when an assigned RHS is literally `expected` or names it."""
    if isinstance(expected, str):
        if isinstance(node, ast.Name) and node.id == expected:
            return True
        actual = _target_expression(node, target)
        wanted = _target_expression(ast.parse(expected, mode="eval"), target) \
            if _is_expression(expected) else None
        if actual is not None and actual == wanted:
            return True
    try:
        return ast.literal_eval(node) == expected
    except (ValueError, SyntaxError):
        return False


def _is_expression(text):
    try:
        ast.parse(text, mode="eval")
        return True
    except (SyntaxError, ValueError):
        return False


def _read_call_matches(call, read):
    """True when a call reads the entity/repository named by a contract read."""
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return False
    method = normalize(call.func.attr)
    if method.startswith(("create", "update", "delete", "remove")):
        return False
    entity = str(read.get("entity") or "")
    repository = str(read.get("repository") or "")
    owner = call.func.value
    repo_name = _repo_name(owner)
    if repository and repo_name == repository:
        return True
    if isinstance(owner, ast.Attribute) and owner.attr == "_store":
        if not call.args or not isinstance(call.args[0], ast.Constant):
            return False
        return call.args[0].value == entity
    return False


def _read_usage(tree, read):
    """`(read_found, field_found)` from the actual read-to-field dataflow.

    A contract read is proven only when a repository/store read is assigned
    (or iterated), and the demanded field is accessed on that alias. A string
    constant such as `"name"` in a log is not a read.
    """
    aliases = set()
    read_found = False
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
            elif isinstance(node, (ast.For, ast.comprehension)):
                targets = [node.target]
                value = node.iter
            else:
                continue
            if value is None:
                continue
            matches = _read_call_matches(value, read) \
                or (isinstance(value, ast.Name) and value.id in aliases)
            if matches:
                read_found = read_found or _read_call_matches(value, read)
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in aliases:
                        aliases.add(target.id)
                        changed = True
    read_found = read_found or any(
        _read_call_matches(node, read) for node in ast.walk(tree))
    field = str(read.get("field") or "")

    def direct_read(node):
        return _read_call_matches(node, read)

    def call_uses_field(call):
        for keyword in call.keywords:
            if keyword.arg == field:
                return True
        for argument in call.args:
            for inner in ast.walk(argument):
                if isinstance(inner, ast.Constant) and inner.value == field:
                    return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and direct_read(node) \
                and call_uses_field(node):
            return True, True
        if isinstance(node, ast.Attribute) and node.attr == field:
            if isinstance(node.value, ast.Name) and node.value.id in aliases:
                return read_found, True
            if direct_read(node.value):
                return True, True
        if isinstance(node, ast.Subscript):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value == field:
                if isinstance(node.value, ast.Name) and node.value.id in aliases:
                    return read_found, True
                if direct_read(node.value):
                    return True, True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "getattr" and len(node.args) >= 2:
            target, name = node.args[0], node.args[1]
            if isinstance(name, ast.Constant) and name.value == field \
                    and isinstance(target, ast.Name) and target.id in aliases:
                return read_found, True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in aliases and node.args \
                and isinstance(node.args[0], ast.Constant) \
                and node.args[0].value == field:
            return read_found, True
    return read_found, False


def _call_names(tree):
    """Method names called anywhere in the body (`update_book`, `now`, ...)."""
    return {node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)}


def _signature_parameters(references_text):
    """`{(class, method): [parameter, ...]}` from repository source OR lines.

    `fill_stubs` passes the repositories module for its return types, while
    the prompt and tests may pass the shorter `Class.method(...)` lines.
    Accept both shapes so a keyword check uses the same signatures the body
    was shown.
    """
    mapping = {}
    cls = None
    for line in (references_text or "").splitlines():
        stripped = line.strip()
        match = re.match(r"^class (\w+)", stripped)
        if match:
            cls = match.group(1)
            continue
        dotted = re.match(r"^(\w+)\.(\w+)\((.*)\)(?:\s*->.*)?$",
                          stripped)
        method = re.match(r"^def (\w+)\((.*)\)(?:\s*->.*)?:$", stripped)
        if dotted:
            owner, name, params_text = (
                dotted.group(1), dotted.group(2), dotted.group(3))
        elif method and cls:
            owner, name, params_text = (
                cls, method.group(1), method.group(2))
        else:
            continue
        if "**" in params_text:
            mapping[(owner, name)] = None
            continue
        try:
            node = ast.parse("def _f(" + params_text + "):\n    pass\n").body[0]
        except SyntaxError:
            continue
        params = [arg.arg for arg in (*node.args.posonlyargs,
                                      *node.args.args,
                                      *node.args.kwonlyargs)
                  if arg.arg not in ("self", "cls")]
        if node.args.vararg:
            params.append(node.args.vararg.arg)
        if node.args.kwarg:
            params.append(node.args.kwarg.arg)
        mapping[(owner, name)] = params
    return mapping


def _repo_name(node):
    """The repository name in `self._repos['BookRepository']`, or None."""
    if not isinstance(node, ast.Subscript):
        return None
    owner = node.value
    if not (isinstance(owner, ast.Attribute)
            and owner.attr == "_repos"
            and isinstance(owner.value, ast.Name)
            and owner.value.id == "self"):
        return None
    key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


def _assigned_values(tree, target):
    """The expressions a body assigns to `target`, in source order."""
    values = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if node.value is None:
            continue
        value = ast.unparse(node.value)
        for item in targets:
            if ast.unparse(item) == target:
                values.append(value)
    return values


def _with_assignment(node, target, value):
    """A copy of `node` with the assigned field replaced by its value."""
    class Replace(ast.NodeTransformer):
        def visit_Attribute(self, item):
            if ast.unparse(item) == target:
                return ast.parse(value, mode="eval").body
            return self.generic_visit(item)
    return Replace().visit(ast.parse(ast.unparse(node), mode="eval").body)


def _expression(text):
    """A contract's condition as an AST expression, or None when it is prose."""
    try:
        return ast.parse(str(text), mode="eval").body
    except (SyntaxError, ValueError):
        return None


def _same_expression(left, right):
    """True when two parsed conditions are structurally identical."""
    return (left is not None and right is not None
            and ast.dump(left, include_attributes=False)
            == ast.dump(right, include_attributes=False))


def _alias_expression(node):
    """Render an expression with attribute roots replaced by one alias.

    `event.status == 'pending'` and `registration.status == 'pending'` are
    the same guard over two local names. Only the root of an attribute chain
    is erased; field paths, operators and literals still have to match.
    """
    if node is None:
        return None

    class Alias(ast.NodeTransformer):
        def visit_Attribute(self, attribute):
            self.generic_visit(attribute)
            root = attribute
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                replacement = ast.Name(id="_alias", ctx=ast.Load())
                base = replacement
                chain = []
                current = attribute
                while isinstance(current, ast.Attribute):
                    chain.append(current.attr)
                    current = current.value
                for attr in reversed(chain):
                    base = ast.Attribute(value=base, attr=attr,
                                         ctx=ast.Load())
                return ast.copy_location(base, attribute)
            return attribute

    try:
        tree = ast.parse(ast.unparse(node), mode="eval").body
        return ast.dump(Alias().visit(tree), include_attributes=False)
    except (SyntaxError, ValueError):
        return None


def _same_expression_ignoring_alias(left, right):
    """True when two conditions differ only by their local object names."""
    alias_left, alias_right = _alias_expression(left), _alias_expression(right)
    return alias_left is not None and alias_left == alias_right


def _negated_expression(node):
    """The condition's negation, flipping comparisons instead of wrapping."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return node.operand
    if isinstance(node, ast.Compare) and len(node.ops) == 1 \
            and len(node.comparators) == 1:
        opposite = {
            ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
            ast.Gt: ast.LtE, ast.LtE: ast.Gt,
            ast.GtE: ast.Lt, ast.Lt: ast.GtE,
        }.get(type(node.ops[0]))
        if opposite is not None:
            return ast.Compare(left=node.left, ops=[opposite()],
                               comparators=[node.comparators[0]])
    return ast.UnaryOp(op=ast.Not(), operand=node)


def _guard_expression(node):
    """A branch condition in positive form: `not a == b` is `a != b`."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _negated_expression(node.operand)
    return node


def _raise_guards(tree, error):
    """The conditions under which a body directly raises `error`."""
    return [guard for guard, _line in _raise_guard_positions(tree, error)]


def _raise_guard_positions(tree, error):
    """`(condition, raise_line)` for every direct raise of `error`."""
    guards = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        for statement in node.body:
            if isinstance(statement, ast.Raise) \
                    and _raised_name(statement) == error:
                guards.append((_guard_expression(node.test),
                               statement.lineno))
        for statement in node.orelse:
            if isinstance(statement, ast.Raise) \
                    and _raised_name(statement) == error:
                guards.append((_negated_expression(node.test),
                               statement.lineno))
    return guards


def _raise_names(tree):
    """Exception names raised anywhere in the body."""
    return {_raised_name(node) for node in ast.walk(tree)
            if isinstance(node, ast.Raise)}


def _raised_name(node):
    """The exception name in a raise statement, for the complaint."""
    exc = node.exc
    if isinstance(exc, ast.Call):
        exc = exc.func
    if isinstance(exc, ast.Attribute):
        return exc.attr
    if isinstance(exc, ast.Name):
        return exc.id
    return "an exception"

