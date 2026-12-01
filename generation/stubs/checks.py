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

from .config import BODY_IMPORTS, _OPERATOR_SYNONYMS, _STATE_VERBS
from .config import BODY_IMPORTS, _OPERATOR_SYNONYMS, _STATE_VERBS
from .parser import _call_owner, _declared_return, _direct_model, _field_map, _first_model, _method_returns, _method_signatures, _module_bindings, _return_annotation, _stub_method, _stub_parameter_optional, _stub_params, _target_names
from .prompt import _class_constants, _schema_primary_keys, _store_signatures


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


def _last_name(value):
    """The final segment of a contract reference (`Repo.update_x` -> `update_x`)."""
    return str(value).rsplit(".", 1)[-1]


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


def _raise_names(tree):
    """Exception names raised anywhere in the body."""
    return {_raised_name(node) for node in ast.walk(tree)
            if isinstance(node, ast.Raise)}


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

