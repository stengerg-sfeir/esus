"""The body check orchestrator."""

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

from .calls import (  # noqa: F401
    _entity_create_usage_complaints, _keyword_call_complaints, _positional_dict_complaints, _repository_call_complaints, _scalar_return_complaints,
)
from .common import (  # noqa: F401
    _raised_name,
)
from .contracts import (  # noqa: F401
    _contract_complaints,
)
from .refusals import (  # noqa: F401
    _state_transition_complaints, _store_call_complaints,
)
from .repository import (  # noqa: F401
    _block_chain, _in_nested_function, _permits_post_write_raise, _raised_by_repository,
)
from .store import (  # noqa: F401
    _date_assignment_complaints, _store_operator_complaints,
)



def _body_complaints(body, info, module_text, references_text, files,
                     requirement="", contract=None, judge=None):
    """The contract violations the refusal regexes cannot see.

    The prompt's API section is a contract: it lists each model's fields,
    the module's own names, the imports a body may gain and each method's
    declared return type. A body that breaks one of those facts compiles
    and still cannot work — a live body read a field the model lacks,
    another indexed `dict.keys()[i]`, another never used a parameter, and
    two returned the wrong dataclass. A repository read carries its type
    too; changes to a read instance must reach an `update_*` call or the
    store keeps the old record. Those checks are domain-neutral.

    The same function checks the human-confirmed method contract when one
    is present: the named fields are written, the named create/write calls
    exist, the named error is raised, and a forbidden field-to-field
    assignment does not appear. The domain names all come from the record;
    this module only knows effects, calls, raises and fields. The generic
    create-before-raise and update-before-create checks remain independent
    of any contract because they describe a safe write order for every
    application. Each complaint names the fact, so the repair ask can quote
    it and the second answer can be a correction instead of a guess.
    """
    params = _stub_params(info)
    source = ("def _wrapped(" + ", ".join(["self"] + params) + "):\n") \
        + "\n".join(("    " + line if line.strip() else "")
                    for line in body)
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [f"the body does not compile ({error.msg})"]
    module_names = _module_bindings(module_text)
    bound, loads = {}, {}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                names.append(node.id)
            elif isinstance(node.ctx, ast.Load):
                loads[node.id] = min(loads.get(node.id, 10 ** 9),
                                     node.lineno)
        elif isinstance(node, (ast.Lambda, ast.FunctionDef,
                               ast.AsyncFunctionDef)):
            args = node.args
            names += [arg.arg for arg in (*args.posonlyargs, *args.args,
                                          *args.kwonlyargs)]
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                               ast.GeneratorExp)):
            # A comprehension binds its targets before its first use: in a
            # dict comprehension the key expression is read while the
            # `for` clause that binds the name is further down, so the
            # target counts as bound where the comprehension starts.
            for generator in node.generators:
                names += _target_names(generator.target)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            names += [item.optional_vars.id for item in node.items
                      if isinstance(item.optional_vars, ast.Name)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names += [alias.asname or alias.name.split(".")[0]
                      for alias in node.names]
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.append(node.name)
        for name in names:
            bound[name] = min(bound.get(name, 10 ** 9), node.lineno)
    known = (set(params) | {"self"} | module_names | set(BODY_IMPORTS)
             | set(bound) | set(dir(builtins)))
    found = []
    found.extend(_store_call_complaints(tree, info, module_text, files))
    found.extend(_state_transition_complaints(tree, info, files))
    text = "\n".join(body)
    unresolved_comment = re.compile(
        r"\b(?:TODO|FIXME|XXX)\b"
        r"|\b(?:this|that|the call|the result|the expression)\s+"
        r"(?:is|was)\s+(?:incorrect|wrong|invalid)\b"
        r"|\b(?:wrong|incorrect)\s+(?:field|method|call|value|result)\b"
        r"|\b(?:should be fixed|needs? to be fixed|must be corrected)\b",
        re.I)
    try:
        comments = [token.string for token in tokenize.generate_tokens(
            io.StringIO(source).readline) if token.type == tokenize.COMMENT]
    except (IndentationError, tokenize.TokenError):
        comments = []  # the parser above already reports malformed bodies
    for comment in comments:
        if unresolved_comment.search(comment):
            found.append(
                "contains an unresolved reasoning comment; resolve the note "
                "in code or remove it before accepting the body")
            break
    terminal = (ast.Return, ast.Raise, ast.Break, ast.Continue)
    lines = source.splitlines()
    for node in ast.walk(tree):
        for attribute in ("body", "orelse", "finalbody"):
            block = getattr(node, attribute, None)
            if not isinstance(block, list):
                continue
            for position, statement in enumerate(block[:-1]):
                if not isinstance(statement, terminal):
                    continue
                following = block[position + 1]
                snippet = ""
                if 0 < following.lineno <= len(lines):
                    snippet = lines[following.lineno - 1].strip()[:60]
                found.append(
                    f"has code after `{type(statement).__name__.lower()}`"
                    + (f" (`{snippet}`)" if snippet else "")
                    + " that can never run; check the indentation of the "
                    "lines after it")
                break
    if re.search(r"\.(?:keys|values|items)\(\)\s*\[", text):
        found.append("indexes a dict view (`dict.keys()[i]` is not "
                     "subscriptable); wrap it in `list(...)` or iterate")
    for name in sorted(set(loads) - known):
        found.append(f"uses `{name}`, which neither the module nor the "
                     "body binds")
    returns_bool = _return_annotation(info).strip().lower() in (
        "bool", "boolean", "bool | none", "optional[bool]")
    for param in params:
        if param not in loads and not (returns_bool
                                        and _stub_parameter_optional(info, param)):
            # A boolean validation body may legitimately ignore optional
            # metadata (`description`, audit timestamps) while checking the
            # fields it was written for. A required input, or an optional input
            # of a method that returns a value, is still a contract miss.
            found.append(f"parameter `{param}` is never used in the body")
    fields = _field_map(files.get("models.py") or "")
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    owner_returns, returns = _method_returns(
        module_text, references_text or "")
    typed, sequence_typed, read_names = {}, {}, set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        name = node.targets[0].id
        func = node.value.func
        cls = None
        sequence_cls = None
        if (isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "models"
                and func.attr in fields):
            cls = func.attr
        elif isinstance(func, ast.Attribute):
            store_call = (
                isinstance(func.value, ast.Attribute)
                and func.value.attr == "_store"
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "self")
            owner = _call_owner(func.value, info.get("cls"))
            annotation = (None if store_call
                          else owner_returns.get((owner, func.attr))
                          if owner else None)
            if annotation is None and not store_call:
                # A bare method-name fallback is only safe for a repository
                # call. `record = self._store.update(...)` returns a dict, but
                # the fallback mapped it to whichever repository happens to
                # define `update` and then refused the earlier
                # `record.get(...)` as a missing model field.
                annotation = returns.get(func.attr)
            cls = _direct_model(annotation or "")
            sequence_cls = (
                _first_model(annotation or "")
                if re.search(r"\b(?:List|list|Set|set|Tuple|tuple|Iterable|"
                             r"Iterator|Sequence)\s*\[", annotation or "")
                else None)
            if cls and not (func.attr in ("create", "update")
                            or func.attr.startswith(("create_", "update_"))):
                read_names.add(name)
        if cls:
            typed[name] = cls
        elif sequence_cls:
            sequence_typed[name] = sequence_cls

    def expression_model(expression):
        """The model class carried by an object or iterable expression."""
        if isinstance(expression, ast.Name):
            return typed.get(expression.id) or sequence_typed.get(expression.id)
        if isinstance(expression, (ast.ListComp, ast.SetComp,
                                   ast.GeneratorExp)):
            return expression_model(expression.elt)
        if isinstance(expression, ast.Call):
            func = expression.func
            if (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "models"
                    and func.attr in fields):
                return func.attr
            if isinstance(func, ast.Attribute):
                if (isinstance(func.value, ast.Attribute)
                        and func.value.attr == "_store"
                        and isinstance(func.value.value, ast.Name)
                        and func.value.value.id == "self"):
                    return None
                owner = _call_owner(func.value, info.get("cls"))
                annotation = owner_returns.get((owner, func.attr)) if owner else None
                if annotation is None:
                    annotation = returns.get(func.attr)
                return _first_model(annotation or "")
        return None

    # Retain the element model for local list/set/generator comprehensions so
    # ``set(matches)`` is checked just like ``set(book for book in books)``.
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, (ast.ListComp, ast.SetComp,
                                            ast.GeneratorExp))):
            continue
        model = expression_model(node.value.elt)
        if model:
            sequence_typed[node.targets[0].id] = model

    # A list filled with `.append(models.X(...))` carries X too: the live
    # search body built `results` that way and deduplicated it with
    # `dict.fromkeys(results)`, which hashes every model.
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and isinstance(node.func.value, ast.Name) and node.args):
            model = expression_model(node.args[0])
            if model:
                sequence_typed.setdefault(node.func.value.id, model)

    def comprehension_model(comprehension, member):
        """The model a comprehension member carries: a loop variable takes
        the element model of what it iterates."""
        if isinstance(member, ast.Name):
            for generator_ in comprehension.generators:
                if isinstance(generator_.target, ast.Name) \
                        and generator_.target.id == member.id:
                    return expression_model(generator_.iter)
        return expression_model(member)

    advice = ("; use a stable key such as the model ID and return the model "
              "objects")
    for node in ast.walk(tree):
        label = None
        if isinstance(node, ast.Call) and node.args:
            func = node.func
            if isinstance(func, ast.Name) and func.id in ("set", "frozenset"):
                label = f"{func.id}()"
            elif (isinstance(func, ast.Attribute) and func.attr == "fromkeys"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in ("dict", "OrderedDict")):
                label = f"{func.value.id}.fromkeys()"
            if label:
                model = expression_model(node.args[0])
                if model:
                    found.append(
                        f"uses {label} to deduplicate mutable `{model}` "
                        f"models" + advice)
        elif isinstance(node, (ast.SetComp, ast.DictComp)):
            member = node.elt if isinstance(node, ast.SetComp) else node.key
            model = comprehension_model(node, member)
            if model:
                found.append(
                    (f"builds a set of mutable `{model}` models"
                     if isinstance(node, ast.SetComp)
                     else f"keys a dict by mutable `{model}` models")
                    + advice)
    declared_annotation = _return_annotation(info)
    declared_model = _declared_return(info)
    declared_collection = bool(re.search(
        r"\b(?:List|list|Set|set|Tuple|tuple|Iterable|Iterator|Sequence)\s*\[",
        declared_annotation))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        value = node.value
        if declared_collection and isinstance(value, ast.Name) \
                and value.id in typed:
            found.append(
                f"returns one `{typed[value.id]}` from a method declared "
                f"`-> {declared_annotation}`; the return annotation requires "
                "a collection")
        elif declared_collection and isinstance(value, ast.Call):
            func = value.func
            annotation = None
            if (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "models"
                    and func.attr in fields):
                annotation = f"models.{func.attr}"
            elif isinstance(func, ast.Attribute):
                owner = _call_owner(func.value, info.get("cls"))
                annotation = owner_returns.get((owner, func.attr)) if owner else None
                if annotation is None:
                    annotation = returns.get(func.attr)
            if annotation and _direct_model(annotation):
                found.append(
                    f"returns one `{_direct_model(annotation)}` from a method "
                    f"declared `-> {declared_annotation}`; the return "
                    "annotation requires a collection")
        elif (not declared_collection and declared_model
              and isinstance(value, (ast.List, ast.Tuple, ast.Set,
                                     ast.ListComp, ast.SetComp,
                                     ast.GeneratorExp))):
            found.append(
                f"returns a collection from a method declared `-> "
                f"{declared_annotation}`; the return annotation requires "
                f"one `{declared_model}` or None")
        elif (not declared_collection and declared_model
              and isinstance(value, ast.Name)
              and value.id in sequence_typed):
            found.append(
                f"returns a collection of `{sequence_typed[value.id]}` from a "
                f"method declared `-> {declared_annotation}`; the return "
                f"annotation requires one `{declared_model}` or None")
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) \
                and isinstance(node.value, ast.Name):
            cls = typed.get(node.value.id)
            if cls and node.attr not in fields[cls] \
                    and (node.value.id, node.attr) not in seen:
                seen.add((node.value.id, node.attr))
                found.append(
                    f"`{node.value.id}.{node.attr}`: {cls} has no field "
                    f"`{node.attr}` (fields: {', '.join(fields[cls])})")
    found.extend(_date_assignment_complaints(tree))
    mutations = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if (isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in typed):
                mutations.setdefault(target.value.id, target.attr)
    updated = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and (node.func.attr == "update"
                     or node.func.attr.startswith("update_"))):
            continue
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            for inner in ast.walk(arg):
                if isinstance(inner, ast.Name) and inner.id in mutations:
                    updated.add(inner.id)
    for name in sorted(mutations):
        if name in read_names and name not in updated:
            found.append(
                f"`{name}.{mutations[name]}` is changed, but `{name}` is "
                "never passed to an update_* method; a dataclass is a copy, "
                "so the change is lost")
    if info.get("file") == "services.py" \
            and not (contract or {}).get("derives"):
        untyped_mutations = []
        for node in ast.walk(tree):
            targets = node.targets if isinstance(node, ast.Assign) \
                else [node.target] if isinstance(node, ast.AugAssign) else []
            for target in targets:
                if (isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id != "self"):
                    untyped_mutations.append(
                        f"{target.value.id}.{target.attr}")
        update_calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and (node.func.attr == "update"
                 or node.func.attr.startswith("update_"))]
        if untyped_mutations and not update_calls:
            found.append(
                f"changes `{untyped_mutations[0]}` in memory but never calls "
                "a repository update; a dataclass change is not saved")
    writes = [node for node in ast.walk(tree)
              if (isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute)
                  and (node.func.attr == "create"
                       or node.func.attr.startswith("create_"))
                  and not _in_nested_function(node, parents))]
    raises = [node for node in ast.walk(tree)
              if isinstance(node, ast.Raise)
              and not _in_nested_function(node, parents)]
    for write in writes:
        chain = _block_chain(write, parents)
        if not chain:
            continue
        for raised in raises:
            if raised.lineno < write.lineno \
                    and _permits_post_write_raise(requirement, contract,
                                                  _raised_name(raised)) \
                    and not _raised_by_repository(files, _raised_name(raised)) \
                    and _block_chain(raised, parents)[:len(chain)] == chain:
                found.append(
                    f"the requirement says the check runs after the insert, "
                    f"but `raise {_raised_name(raised)}(...)` runs before "
                    f"`{write.func.attr}(...)`; create the record first, then "
                    "check — the stored record is the intended outcome")
                continue
            if raised.lineno <= write.lineno:
                continue
            if _block_chain(raised, parents)[:len(chain)] != chain:
                continue
            if _permits_post_write_raise(requirement, contract,
                                         _raised_name(raised)) \
                    or _raised_by_repository(files, _raised_name(raised)):
                continue
            found.append(
                f"`{write.func.attr}(...)` runs before `raise "
                f"{_raised_name(raised)}(...)`; the record is stored even "
                "when the operation is refused — validate first, create, "
                "then update; do not move the update ahead of the create")
    updates = [node for node in ast.walk(tree)
               if (isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute)
                   and node.func.attr.startswith("update_")
                   and not _in_nested_function(node, parents))]
    for update in updates:
        chain = _block_chain(update, parents)
        if not chain:
            continue
        for create in writes:
            if create.lineno <= update.lineno:
                continue
            if _block_chain(create, parents)[:len(chain)] != chain:
                continue
            found.append(
                f"`{update.func.attr}(...)` runs before "
                f"`{create.func.attr}(...)`; if the create fails, the "
                "change is kept without the new record — create first, "
                "then update")
    for name in sorted(loads):
        if name in params or name == "self" or name in module_names \
                or name in BODY_IMPORTS:
            continue
        if name in bound and loads[name] < bound[name]:
            found.append(f"reads `{name}` (line {loads[name]}) before it "
                         f"is assigned (line {bound[name]})")
    declared = _declared_return(info)
    if declared:
        annotation = _return_annotation(info)
        value_returns = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Return) and node.value is not None
            and not (isinstance(node.value, ast.Constant)
                     and node.value.value is None)]
        yields = [node for node in ast.walk(tree)
                  if isinstance(node, (ast.Yield, ast.YieldFrom))]
        if yields and not re.search(
                r"\b(?:Iterator|Generator|Iterable)\b", annotation):
            found.append(
                f"the body uses `yield`, but the method is declared "
                f"`-> {annotation}`; a generator function does not return "
                "that value")
        elif not value_returns:
            found.append(
                f"the method is declared `-> {annotation}`, but the body "
                "never returns a value")
        reported = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Return) \
                    or not isinstance(node.value, ast.Name):
                continue
            name = node.value.id
            for assign in ast.walk(tree):
                if not (isinstance(assign, ast.Assign)
                        and len(assign.targets) == 1
                        and isinstance(assign.targets[0], ast.Name)
                        and assign.targets[0].id == name
                        and isinstance(assign.value, ast.Call)):
                    continue
                func = assign.value.func
                method = func.attr if isinstance(func, ast.Attribute) else ""
                owner = (_call_owner(func.value, info.get("cls"))
                         if isinstance(func, ast.Attribute) else None)
                annotation = (owner_returns.get((owner, method))
                              if owner else None)
                if annotation is None:
                    annotation = returns.get(method, "")
                actual = _first_model(annotation)
                if actual and actual != declared:
                    key = (name, method, actual)
                    if key not in reported:
                        reported.add(key)
                        found.append(
                            f"returns `{name}` from `{method}(...)` "
                            f"(a {actual}) but the method is declared "
                            f"`-> models.{declared}`")
                    break
    found.extend(_contract_complaints(
        tree, contract, judge, "\n".join(body)))
    found += _keyword_call_complaints(tree, references_text)
    found += _positional_dict_complaints(tree, references_text)
    found += _scalar_return_complaints(tree, references_text)
    found += _repository_call_complaints(tree, references_text)
    found += _entity_create_usage_complaints(tree, references_text)
    found += _store_operator_complaints(tree)
    return found

