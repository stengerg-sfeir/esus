"""Body normalisers: repository returns, store calls and keywords."""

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



def _qualify_error_names(body, error_names):
    """Write a known error class as `errors.Name` when the model left it bare.

    The generated service modules import `errors`; a body that raises
    `MemberNotFoundError` instead of `errors.MemberNotFoundError` compiles but
    fails the module-name check, and a small model repeats it on repair asks.
    Qualifying the class is mechanical: only names declared in `errors.py`
    are touched, and an already qualified `errors.Name` is left alone.
    """
    if not body or not error_names:
        return list(body)
    pattern = re.compile(
        r"(?<![\w.])(" + "|".join(re.escape(name)
                                  for name in sorted(error_names, key=len,
                                                     reverse=True))
        + r")\b")
    return [pattern.sub(r"errors.\1", line) for line in body]


def _normalise_repository_returns(body, info, filename):
    """Honour a repository's declared list return with model objects.

    A live library search body appended raw store dictionaries and then
    called `dict.fromkeys(results)`, which raises `TypeError: unhashable
    type: 'dict'` before the method can return. Another filter returned the
    store's dictionaries directly for its no-argument branch. The declared
    return is `list[models.X]`, so the mechanical repair wraps every return
    in `_model_list`, which converts dictionaries and deduplicates by id.
    Only repository list returns are touched; service bodies keep their own
    contract and are not second-guessed here.
    """
    if filename != "repositories.py" or not body:
        return list(body)
    annotation = _return_annotation(info)
    model_name = _declared_return(info)
    if not model_name or not re.search(
            r"\b(?:list|List|Sequence|Iterable|Set|set|Tuple|tuple)\s*\[",
            annotation):
        return list(body)
    source = textwrap.dedent("\n".join(body))
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return list(body)

    class Rewrite(ast.NodeTransformer):
        def visit_Call(self, node):
            node = self.generic_visit(node)
            func = node.func
            if (isinstance(func, ast.Attribute)
                    and func.attr == "fromkeys"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in ("dict", "OrderedDict")
                    and node.args):
                # The result is normalized and deduplicated by `_model_list`;
                # evaluating `dict.fromkeys` first is what raises on a dict.
                return node.args[0]
            return node

        def visit_Return(self, node):
            node = self.generic_visit(node)
            value = node.value
            if value is None or (isinstance(value, ast.Constant)
                                 and value.value is None):
                return node
            if (isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "_model_list"):
                return node
            replacement = ast.Call(
                func=ast.Name(id="_model_list", ctx=ast.Load()),
                args=[value, ast.Attribute(
                    value=ast.Name(id="models", ctx=ast.Load()),
                    attr=model_name, ctx=ast.Load())],
                keywords=[])
            return ast.Return(value=replacement)

    try:
        rewritten = ast.fix_missing_locations(Rewrite().visit(tree))
        text = ast.unparse(rewritten)
        compile("def _body():\n" + textwrap.indent(text, "    "),
                "repositories.py", "exec")
    except (SyntaxError, ValueError):
        return list(body)
    return text.splitlines()


def _normalise_store_calls(body):
    """Supply the missing record key in a three-argument `Store.update`.

    `Store.update(entity, pk_name, key, values, error=None)` needs both the
    key and the changed values.  A live body wrote
    `self._store.update("Book", self.PK, book)` after mutating the record
    dict; the third argument is the values, and the key is that record's own
    primary-key value.  Only a name assigned from a store read/write is
    rewritten, because that value is a record dict the store can key.
    """
    if not body:
        return list(body)
    source = textwrap.dedent("\n".join(body))
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return list(body)
    records = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if (isinstance(func, ast.Attribute)
                and func.attr in ("get", "add")
                and isinstance(func.value, ast.Attribute)
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "self"
                and func.value.attr == "_store"):
            records.add(node.targets[0].id)

    class Rewrite(ast.NodeTransformer):
        changed = False

        def visit_Call(self, node):
            node = self.generic_visit(node)
            func = node.func
            if not (isinstance(func, ast.Attribute)
                    and func.attr == "update"
                    and isinstance(func.value, ast.Attribute)
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == "self"
                    and func.value.attr == "_store"
                    and len(node.args) == 3
                    and not node.keywords):
                return node
            values = node.args[2]
            if not (isinstance(values, ast.Name) and values.id in records):
                return node
            node.args = [node.args[0], node.args[1],
                         ast.Subscript(value=values,
                                       slice=node.args[1],
                                       ctx=ast.Load()),
                         values]
            self.changed = True
            return node

    rewrite = Rewrite()
    try:
        rewritten = ast.fix_missing_locations(rewrite.visit(tree))
        if not rewrite.changed:
            return list(body)
        text = ast.unparse(rewritten)
        compile("def _body():\n" + textwrap.indent(text, "    "),
                "repositories.py", "exec")
    except (SyntaxError, ValueError):
        return list(body)
    return text.splitlines()


def _normalise_create_return_usage(body, references_text):
    """Use the created record's key when a body treats the record as an id.

    `order_id = OrderRepository.create(...)` returns the `Order` dataclass in
    the generated repository, not an integer. A later
    `read_one(id=order_id)` or `OrderItemRepository.create(order_id=order_id)`
    therefore needs `order_id.id`. The rewrite is syntax-driven and only
    applies to variables assigned directly from a repository `create`.
    """
    if not body:
        return list(body)
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3).strip()
    if not returns:
        return list(body)
    wrapped = "def _body(self):\n" + "\n".join(
        ("    " + line) if line.strip() else "" for line in body)
    try:
        tree = ast.parse(wrapped)
    except SyntaxError:
        return list(body)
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
        if not declared or declared.lower() in ("none", "nontype", "int", "str",
                                                "bool", "float", "uuid"):
            continue
        created[node.targets[0].id] = True
    if not created:
        return list(body)

    class Rewrite(ast.NodeTransformer):
        def visit_Call(self, node):
            node = self.generic_visit(node)
            if not (isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_one", "update", "delete",
                                            "create")):
                return node
            for keyword in node.keywords:
                if (keyword.arg == "id" or (keyword.arg or "").endswith("_id")) \
                        and isinstance(keyword.value, ast.Name) \
                        and keyword.value.id in created:
                    keyword.value = ast.Attribute(
                        value=keyword.value, attr="id", ctx=ast.Load())
            if node.func.attr in ("read_one", "update", "delete"):
                for index, arg in enumerate(node.args):
                    if isinstance(arg, ast.Name) and arg.id in created:
                        node.args[index] = ast.Attribute(
                            value=arg, attr="id", ctx=ast.Load())
            return node

    try:
        rewritten = ast.fix_missing_locations(Rewrite().visit(tree))
        text = ast.unparse(rewritten)
        lines = text.splitlines()[1:]
        return [line[4:] if line.startswith("    ") else line for line in lines]
    except (SyntaxError, ValueError):
        return list(body)


def _add_collection_creates(body, contract, method, files):
    """Complete a service body that creates a parent but omits its collection.

    The contract names the related create; the method signature names the
    collection; the parent create assignment in the body supplies the key.
    The inserted loop is generic: it forwards each item's own fields and
    overrides only the parent foreign key.
    """
    if not body or not isinstance(contract, dict):
        return list(body)
    creates = contract.get("creates") or []
    if len(creates) < 2:
        return list(body)
    param_names = ([p.get("name") for p in method.get("params") or []
                    if isinstance(p, dict)] if isinstance(method, dict)
                   else [])
    if not param_names:
        param_names = _stub_params(method if isinstance(method, dict) else {})
    target = collection = None
    for candidate in creates:
        if not (isinstance(candidate, dict) and candidate.get("call")
                and candidate.get("class")):
            continue
        candidate_name = candidate["class"]
        candidate_collection = next(
            (name for name in param_names
             if isinstance(name, str) and name.endswith("s")
             and normalize(name)[:-1] == normalize(candidate_name)),
            None)
        if candidate_collection:
            target, collection = candidate, candidate_collection
            break
    if target is None or collection is None:
        return list(body)
    target_class = target["class"]
    call_parts = target["call"].split(".")
    if len(call_parts) < 2:
        return list(body)
    target_repo, target_method = call_parts[-2], call_parts[-1]
    source = textwrap.dedent("\n".join(body))
    try:
        function = ast.parse("def _body(self):\n" + textwrap.indent(source, "    ")).body[0]
    except SyntaxError:
        return list(body)
    parent = None
    for statement in function.body:
        if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and isinstance(statement.value, ast.Call)
                and isinstance(statement.value.func, ast.Attribute)
                and statement.value.func.attr == "create"):
            continue
        parent = (statement.targets[0].id, ast.unparse(statement.value.func.value))
        break
    if parent is None:
        return list(body)
    parent_var, parent_receiver = parent
    parent_entity = ""
    match = re.search(r"['\"](\w+)Repository['\"]", parent_receiver)
    if match:
        parent_entity = match.group(1)
    fk = f"{parent_entity.lower()}_id" if parent_entity else "id"
    # Only forward keys that the related model declares; the generated create
    # would reject an unknown keyword.
    model_text = files.get("models.py") or ""
    fields = []
    for line in model_text.splitlines():
        if line.startswith(f"class {target_class}"):
            fields = []
        elif line.startswith("class "):
            fields = None
        elif fields is not None:
            match = re.match(r"    (\w+):", line)
            if match:
                fields.append(match.group(1))
    for name in list(fields or []):
        if name == fk:
            fields.remove(name)
    loop_text = (
        f"for item in {collection} or []:\n"
        f"    payload = dict(item)\n"
        f"    payload[{fk!r}] = {parent_var}.id\n"
        f"    self._repos[{target_repo!r}].{target_method}(**payload)")
    loop = ast.parse(loop_text).body
    new_body = []
    inserted = False
    for statement in function.body:
        new_body.append(statement)
        if (not inserted and isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == parent_var):
            new_body.extend(loop)
            inserted = True
    if not inserted:
        return list(body)
    function.body = new_body
    try:
        text = ast.unparse(function)
        lines = text.splitlines()[1:]
        return [line[4:] if line.startswith("    ") else line for line in lines]
    except (SyntaxError, ValueError):
        return list(body)


def _normalise_repository_keywords(body, references_text):
    """Pass a repository call's values positionally when its keywords are
    unambiguous aliases of the declared parameters.

    A live `borrow_book` answer wrote `read_one_book(book_id=book_id)` for
    a signature `(book_id_or_isbn)` and repeated it on every repair ask,
    even with the exact positional call quoted back: the local parameter
    and the model field are both `book_id`, so the keyword looks right to
    the model. The mapping is mechanical and unique, and passing the value
    positionally is always safe. A call whose keywords map ambiguously is
    left for `_keyword_call_complaints` to refuse.

    Returns the possibly rewritten body and the `Class.method` labels whose
    call was rewritten, so the run can say what it changed.
    """
    signatures = _signature_parameters(references_text)
    if not signatures or not body:
        return list(body), []
    wrapped = "def _body():\n" + "\n".join(
        ("    " + line) if line.strip() else "" for line in body)
    try:
        tree = ast.parse(wrapped)
    except SyntaxError:
        return list(body), []
    edits, labels = [], []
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
        if params is None or not node.keywords or node.args:
            continue
        if all(keyword.arg in params for keyword in node.keywords):
            continue
        replacement = _positional_call(node, params)
        if replacement is None:
            continue
        if node.lineno != node.end_lineno:
            # A multi-line call may contain comments; rewriting it would
            # discard them. Leave it to the complaint instead.
            continue
        edits.append((node, replacement))
        labels.append(f"{repo}.{method.attr}")
    rewritten = list(body)
    for node, replacement in sorted(
            edits, key=lambda item: (item[0].lineno, item[0].col_offset),
            reverse=True):
        index = node.lineno - 2
        if not 0 <= index < len(rewritten):
            continue
        line = rewritten[index]
        start, end = node.col_offset - 4, node.end_col_offset - 4
        if start < 0 or end > len(line):
            continue
        rewritten[index] = line[:start] + replacement + line[end:]
    return rewritten, labels


def _keyword_parameter(name, params, used):
    """The declared parameter a wrong keyword most likely means.

    A live service body wrote `read_one_book(book_id=loan.book_id)` and
    `update_book(book_id=loan.book_id, book=book)` for signatures
    `(book_id_or_isbn, book)`. The complaint can then quote the exact
    positional call instead of only naming the mismatch, which is what
    the small model followed on the single-parameter method.
    """
    for param in params:
        if param == name and param not in used:
            return param
    prefixed = [param for param in params
                if param not in used and param.startswith(name + "_")]
    if len(prefixed) == 1:
        return prefixed[0]
    extended = [param for param in params
                if param not in used and name.startswith(param + "_")]
    if len(extended) == 1:
        return extended[0]
    name_tokens = set(name.split("_"))
    shared = [param for param in params
              if param not in used
              and name_tokens & set(param.split("_"))]
    return shared[0] if len(shared) == 1 else None


def _positional_call(node, params):
    """The same repository call with every keyword passed positionally.

    `node` must have keywords only (no positional arguments) and every
    keyword must map to one declared parameter. A call that already uses a
    declared keyword is left alone; the caller decides whether it needs a
    rewrite.
    """
    used = set()
    values = {}
    for keyword in node.keywords:
        if keyword.arg is None:
            return None
        matched = _keyword_parameter(keyword.arg, params, used)
        if matched is None:
            return None
        used.add(matched)
        values[matched] = ast.unparse(keyword.value)
    ordered = [values[param] for param in params if param in values]
    return (f"{ast.unparse(node.func)}(" + ", ".join(ordered) + ")")

