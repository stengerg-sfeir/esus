"""Service emitter and mechanical service body patterns."""

import ast
import re

from kernel import codegen, contract_compiler, tie_rules
from kernel.consistency.naming import normalize
from kernel.extraction.contracts import contract_for

from generation.constants import GUARD_PATTERNS, STORE_CONTRACT
from generation.context import (
    _field_enum, _match_entry, fields_of, model_of, primary_key_of,
)
from generation.emitters.models import _field_default
from generation.emitters.repositories import (
    _cancel_stock_plan, _create_defaults, _entity_params, _numeric_coercion_lines,
    _product_foreign_key, _result_wrap,
)
from generation.emitters.shared import (
    _Unmappable, _comparison_phrase, _docstring, _error_named, _is_date_type,
    _name_tokens, _qualify, _record, _registered_error, _return_of,
    _signature, _verb_tokens, method_error,
)
from generation.patterns.slots import (
    _collection_return, _complete_slots, _field_vocabulary, _required_slots,
    _slot_date_role, _slot_fk_param, _slot_pattern, _slots_usable,
    SERVICE_BUDGET_SLOTS, SLOT_REQUIREMENTS,
)


SERVICE_CRUD_BLOCK_WORDS = (
    "budget", "exceed", "overage", "balance", "insufficient", "capacity",
    "guard", "pricing", "discount", "tax",
)


RENAME_FAMILIES = ({"get", "read"}, {"add", "create"}, {"update", "edit"},
                   {"delete", "remove"}, {"list", "read_all"})


def _declared_primary_key(ctx, entity):
    """The model's declared primary-key field, or None (no `id` fallback)."""
    model = model_of(ctx, entity)
    if not isinstance(model, dict):
        return None
    field = next((item for item in model.get("fields") or []
                  if isinstance(item, dict) and item.get("primary_key")
                  and item.get("name")), None)
    return field["name"] if field else None


def _standard_read_repo(ctx, method, params):
    """`(repo_class, repo_method, entity)` for a standard read-by-id wrapper."""
    name = normalize(method.get("name") or "")
    if not name.startswith("read") or not name.endswith("byid"):
        return None
    if len(params) != 1:
        return None
    service_params = sorted(normalize(item[0]) for item in params)
    for repo in ctx["repositories"]:
        entity = repo.get("entity")
        if not isinstance(entity, str) or normalize(entity) not in name:
            continue
        cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, cls, candidate["name"]),
                ctx["entity_names"])
            if strategy != "crud:read_one":
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if len(candidate_params) != 1 or candidate_params != service_params:
                continue
            return cls, candidate, entity
    return None


def _service_standard_read_body(ctx, method, params, returns):
    """Mechanical `read_<entity>_by_id` delegation, even across return spelling."""
    # The exact-name read-one path below already handles matching signatures;
    # this fallback exists only for the mechanically completed wrapper whose
    # optional return (`Entity | None`) differs from the repository's `Entity`.
    params_norm = [normalize(item[0]) for item in params]
    if _read_one_target(ctx, method, params_norm, normalize(returns)) is not None:
        return None
    target = _standard_read_repo(ctx, method, params)
    if target is None:
        return None
    repo_cls, repo_method, entity = target
    rname = codegen.sanitize(repo_method["name"], "method")
    arg = params[0][1]
    call = f"self._repos[{repo_cls!r}].{rname}({arg})"
    optional = bool(re.search(r"\bNone\b", returns or ""))
    if not optional:
        return [f"return {call}"]
    error = method_error(ctx, repo_method, entity)
    if error == "LookupError":
        return [f"return {call}"]
    return [
        "try:",
        f"    return {call}",
        f"except {error}:",
        "    return None",
    ]


def _preexisting_fk_messages(ctx, entity, contract):
    """True when every precondition is only an FK existence the repo checks."""
    preconditions = contract.get("preconditions") or []
    if not preconditions:
        return True
    model = model_of(ctx, entity)
    if model is None:
        return False
    fk_targets = {
        normalize(field["foreign_key"].get("target_entity"))
        for _name, field in fields_of(ctx, entity)
        if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict)
    }
    registered = {normalize(error.get("name"))
                  for error in ctx.get("errors") or []
                  if isinstance(error, dict) and error.get("name")}
    for item in preconditions:
        if not isinstance(item, dict):
            return False
        check = str(item.get("check") or "").strip()
        match = re.fullmatch(r"([A-Za-z_]\w*)\s+exists", check)
        if match is None:
            return False
        target = normalize(match.group(1))
        error = normalize(item.get("error") or "")
        if target not in fk_targets or error not in registered:
            return False
    return True


def _repair_is_input_validation(record):
    """True when a repair record only asks for required-value validation."""
    complaints = record.get("complaints") if isinstance(record, dict) else None
    if not complaints:
        return False
    allowed = ("required", "is none", "valueerror", "read_all", "duplicate",
               "missing", "empty")
    return all(any(word in str(item).lower() for word in allowed)
               for item in complaints)


def _service_crud_wrapper(ctx, service_name, method, params, returns):
    """Body for a plain `<verb>_<entity>` create/update/delete wrapper.

    This is the contract the model does not need to write: a service method
    named exactly after one entity's CRUD verb, whose parameters map one-for-one
    to that repository method, and whose description names no extra rule.  It
    returns None for anything less certain.
    """
    name = method.get("name") or ""
    tokens = _verb_tokens(name)
    if len(tokens) < 2 or tokens[0] not in ("create", "add", "update", "delete",
                                            "remove"):
        return None
    if len(tokens) > 2 and not (tokens[0] == "update"
                                and tokens[2] in ("stock", "quantity", "count")):
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) == normalize(tokens[1])), None)
    if entity is None:
        return None
    description = str(method.get("description") or "").lower()
    if any(word in description for word in SERVICE_CRUD_BLOCK_WORDS):
        return None
    kind = codegen.classify_crud(name)
    if kind not in ("create", "update", "delete"):
        return None
    repair = (ctx.get("method_repairs") or {}).get((service_name, name))
    if repair is not None and not (
            kind == "create" and _repair_is_input_validation(repair)):
        return None
    contract = contract_for(ctx.get("contracts") or [], service_name, name)
    if isinstance(contract, dict):
        if contract.get("effects") or contract.get("reads") \
                or contract.get("derives"):
            return None
        if not _preexisting_fk_messages(ctx, entity, contract):
            return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    target = next((item for item in repo.get("methods") or []
                   if isinstance(item, dict) and item.get("name")
                   and codegen.classify_crud(item["name"]) == kind), None)
    if target is None:
        return None
    target_params = [item.get("name") for item in target.get("params") or []
                     if isinstance(item, dict) and item.get("name")]
    mapped = []
    used = set()
    for raw, ident, _ptype in params:
        key = _service_param_target(raw, entity, target_params)
        if key is None or key in used:
            return None
        used.add(key)
        mapped.append((key, ident))
    model = model_of(ctx, entity)
    fields = fields_of(ctx, entity) if model else []
    required = {}
    if kind == "create":
        required = {normalize(name): name for name, field in fields
                    if isinstance(field, dict) and not field.get("primary_key")
                    and not field.get("nullable")}
        supplied = {normalize(key) for key, _ in mapped}
        if set(required) - supplied:
            return None
    else:
        primary = primary_key_of(ctx, entity)
        if normalize(primary) not in {normalize(key) for key, _ in mapped}:
            return None
    holder = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    repo_method = codegen.sanitize(target["name"], "method")
    args = ", ".join(f"{codegen.sanitize(key, 'kw')}={ident}"
                     for key, ident in mapped)
    call = f"self._repos[{holder!r}].{repo_method}({args})"
    lines = []
    if kind == "create":
        missing = [ident for key, ident in mapped
                   if normalize(key) in {normalize(item) for item in required}]
        if missing:
            check = " or ".join(f"{item} is None" for item in missing)
            lines += [f"if {check}:", "    raise ValueError('missing required field')"]
    if normalize(returns) in ("none", "nonetype", "void", ""):
        lines.append(call)
    else:
        lines.append(f"return {call}")
    return lines


def _service_param_target(raw, entity, target_params):
    """The repository parameter a service parameter feeds, or None."""
    wanted = normalize(raw)
    exact = [name for name in target_params if normalize(name) == wanted]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    entity_prefix = normalize(entity)
    rest = wanted[len(entity_prefix):] if wanted.startswith(entity_prefix) else ""
    if rest:
        matches = [name for name in target_params if normalize(name) == rest]
        if len(matches) == 1:
            return matches[0]
    if wanted.startswith("new") and len(wanted) > 3:
        rest = wanted[3:]
        matches = [name for name in target_params if normalize(name) == rest]
        if len(matches) == 1:
            return matches[0]
    return None


def _service_delegate(ctx, method, repo_index):
    """The `(repo_class, repo_method)` of the same normalized name, or None.

    Several repositories may declare one name; the one whose entity the method
    names wins, else ports order decides — recorded in a comment beside the call.
    """
    candidates = repo_index.get(normalize(method.get("name") or ""), [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    haystack = normalize(method.get("name") or "")
    for cls, candidate in candidates:
        _ = candidate
        entity_hit = next((r.get("entity") or "" for r in ctx["repositories"]
                           if codegen.sanitize(r.get("interface_name") or r.get("entity")) == cls), "")
        if entity_hit and normalize(entity_hit) in haystack:
            return (cls, candidate)
    return sorted(candidates, key=lambda item: item[0])[0]


def _rename_target(ctx, method, param_names, returns):
    """`(repo_class, repo_method)` for the same call under a neighboring verb.

    Same normalized parameters and same normalized return type, and a
    mechanical target — delegating past a guard or into a stub would move
    the refusal, not implement the method. The same-name path owns exact
    matches; this only fires across neighboring verbs.
    """
    want = _verb_tokens(method.get("name"))
    if not want:
        return None
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        cls = codegen.sanitize(holder, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            got = _verb_tokens(candidate["name"])
            if len(got) != len(want) or got == want:
                continue
            if got[0] == want[0]:
                if got[1:] != want[1:]:
                    continue
            elif not any({got[0], want[0]} <= family for family in RENAME_FAMILIES) \
                    or got[1:] != want[1:]:
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if not strategy.startswith("crud:"):
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if candidate_params != sorted(param_names):
                continue
            if normalize(_return_of(candidate, ctx["entity_names"])) != returns:
                continue
            return (cls, candidate)
    return None


def _read_one_target(ctx, method, param_names, returns):
    """`(repo_class, repo_method)` that already reads one record by key.

    A service `read_book_by_id(book_id) -> Book | None` is the repository's
    `read_one(book_id)` under another name; the verbs differ in shape
    (`read_one` has no noun), so `_rename_target` cannot pair them. Same
    normalized parameters and return type, and a mechanical read-one target:
    delegating into a guard or a stub would move the refusal, not implement
    the method.
    """
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        cls = codegen.sanitize(holder, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if strategy != "crud:read_one":
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if candidate_params != sorted(param_names):
                continue
            if normalize(_return_of(candidate, ctx["entity_names"])) != returns:
                continue
            return (cls, candidate)
    return None


def _service_cancel_stock_delegate(ctx, method, params, delegate):
    """Same-name delegation for a mechanically emitted cancel/restore body."""
    if delegate is None:
        return None
    target_cls, target = delegate
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and (item.get("interface_name") or item.get("entity")) == target_cls),
                None)
    entity = repo.get("entity") if isinstance(repo, dict) else None
    if entity is None or _cancel_stock_plan(ctx, entity, target) is None:
        return None
    wanted = sorted(normalize(raw) for raw, _, _ in params)
    have = sorted(normalize(param.get("name") or "")
                  for param in target.get("params") or []
                  if isinstance(param, dict) and param.get("name"))
    if wanted != have:
        return None
    return target_cls, target.get("name")


def _realized_delegate(ctx, service_name, method, params, returns, delegate):
    """Same-name delegation past a non-mechanical service plan — when safe.

    Fires only when the old same-name rule did not: the service plan is not
    crud (typically a slotted pattern like an aggregate), but the target is
    mechanical with identical parameters and returns. Guard-patterned
    services never delegate: the check must run, so the stub stands.
    """
    if delegate is None:
        return None
    target_cls, target = delegate
    holder = next((r.get("interface_name") or r.get("entity")
                   for r in ctx["repositories"]
                   if any(m is target for m in (r.get("methods") or []))), None)
    tstrategy, _ = codegen.plan_method(
        target, _match_entry(ctx, holder, target.get("name")), ctx["entity_names"])
    if not tstrategy.startswith("crud:"):
        # A slot-answered aggregate or threshold is mechanical too: the
        # emitter writes it from the recorded slots, so delegating to it is
        # delegating to running code, not to a refusal.
        pattern, slots = _slot_pattern(ctx, holder, target)
        if pattern is None or not _slots_usable(pattern, slots, target, True):
            return None
    tparams = sorted(normalize(p.get("name") or "")
                     for p in target.get("params") or [] if isinstance(p, dict))
    if tparams != sorted(normalize(raw) for raw, _, _ in params):
        return None
    if normalize(_return_of(target, ctx["entity_names"])) != normalize(returns):
        return None
    entry = _match_entry(ctx, service_name, method.get("name"))
    if isinstance(entry, dict):
        kind, payload = tie_rules.effective_directive(entry)
        if kind == "pattern" and payload in GUARD_PATTERNS:
            return None
    return (target_cls, codegen.sanitize(target.get("name"), "method"))


def _service_filter_plan(ctx, method, params):
    """`(repo_cls, read_all, entity, fields, detail)` for a service filter.

    A FILTER_BY_FIELD — or read_all-shaped — service with mappable parameters
    runs over the entity's read-all: the criteria are the kernel's own field
    matching, so the body filters exactly as the repository would. Parameterless
    reads compose to a straight pass-through. Anything else (no list entity
    in the return, an entity-typed parameter, an unmappable parameter, no
    read-all repository) is None — a stub, not a guess.
    """
    returns = (method.get("return_type") or "")
    words = {normalize(token)
             for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" not in words:
        return None
    entity = next((name for name in ctx["entity_names"]
                   if isinstance(name, str) and normalize(name) in words
                   and normalize(name) not in ("list", "dict", "optional", "none")),
                  None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    field_names = [name for name, _ in fields_of(ctx, entity)] if model else []
    if not field_names:
        return None
    field_types = {name: (field.get("type") or "")
                   for name, field in fields_of(ctx, entity)}
    for raw, _, ptype in params:
        if codegen.is_entity_type(ptype, ctx["entity_names"]):
            return None
        if codegen.match_param(field_names, raw) is None:
            return None
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if strategy == "crud:read_all":
                return (codegen.sanitize(holder, "Repository"),
                        codegen.sanitize(candidate["name"], "method"),
                        entity, field_names, field_types)
    return None


def _service_overdue_body(ctx, method, params, returns):
    """Active records whose due date is before today."""
    name = normalize(method.get("name") or "")
    if "overdue" not in name or params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    due = next((field_name for field_name, field in fields
                if isinstance(field, dict) and "due" in normalize(field_name)), None)
    returned = next((field_name for field_name, field in fields
                     if isinstance(field, dict)
                     and "return" in normalize(field_name)), None)
    status = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and normalize(field_name) in ("status", "state")), None)
    if due is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item.get("name") for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    var = codegen.sanitize(entity.lower(), "row")
    due_attr = codegen.sanitize(due, "attr")
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "today = datetime.date.today()",
        "result = []",
        f"for {var} in records:",
        f"    if {var}.{due_attr} is None or {var}.{due_attr} >= today:",
        "        continue",
    ]
    if returned is not None:
        lines += [f"    if {var}.{codegen.sanitize(returned, 'attr')} is not None:",
                  "        continue"]
    if status is not None:
        lines.append(f"    {var}.{codegen.sanitize(status, 'attr')} = 'overdue'")
    lines += ["    result.append(" + var + ")", "return result"]
    return lines


def _service_count_all_body(ctx, service_name, method, params):
    """Count every record when a method is `count_<entity>` with no filter."""
    name = normalize(method.get("name") or "")
    if "count" not in name or params:
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if repo is None:
        return None
    read_all = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_all"), None)
    if read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return len(self._repos[{repo_cls!r}]."
            f"{codegen.sanitize(read_all['name'], 'method')}())"]


def _service_borrow_status_body(ctx, service_name, method, params):
    """Return a book's borrow/availability status by its key."""
    name = normalize(method.get("name") or "")
    if "borrow" not in name or "status" not in name or len(params) != 1:
        return None
    ident = params[0][1]
    stem = normalize(params[0][0])[:-2] if normalize(params[0][0]).endswith("id") \
        else normalize(params[0][0])
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) == stem), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    read_one = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    if read_one is None:
        return None
    pk = primary_key_of(ctx, entity)
    borrow = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and "borrow" in normalize(field.get("name") or "")), None)
    available = next((field.get("name") for field in model.get("fields") or []
                      if isinstance(field, dict)
                      and "available" in normalize(field.get("name") or "")), None)
    if borrow is None and available is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    value = (f"getattr(record, {borrow!r}, None)" if borrow
             else f"'borrowed' if getattr(record, {available!r}, False) is False "
                  f"else 'available'")
    return [
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one['name'], 'method')}({codegen.sanitize(pk, 'param')}={ident})",
        "if record is None:",
        "    return None",
        f"return {value}",
    ]


def _service_update_status_body(ctx, service_name, method, params):
    """Set a status/availability field from an explicit status argument."""
    name = normalize(method.get("name") or "")
    if "status" not in name or len(params) != 2:
        return None
    id_param = next(((raw, ident) for raw, ident, _kind in params
                     if normalize(raw).endswith("id")), None)
    value_param = next(((raw, ident) for raw, ident, _kind in params
                        if not normalize(raw).endswith("id")), None)
    if id_param is None or value_param is None:
        return None
    base = normalize(service_name or "")
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in base), None)
    if entity is None:
        stem = normalize(id_param[0])[:-2]
        entity = next((item for item in ctx.get("entity_names") or []
                       if normalize(item) == stem), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and normalize(field.get("name") or "") in
                   ("status", "state", "availablestatus", "isavailable")), None)
    if status is None:
        return None
    status_type = str(next((field.get("type") for field in model.get("fields") or []
                            if isinstance(field, dict)
                            and field.get("name") == status), "")).lower()
    read_one = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    update = next((m for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and codegen.classify_crud(m.get("name") or "") == "update"), None)
    if read_one is None or update is None:
        return None
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    value = value_param[1]
    if status_type in ("bool", "boolean"):
        target = f"{value}.lower() in ('available', 'active', 'true', 'returned', 'enabled', '1')"
    else:
        target = value
    return [
        f"{value} = {value}",
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one['name'], 'method')}({codegen.sanitize(pk, 'param')}={id_param[1]})",
        "if record is None:",
        f"    raise {('errors.' + codegen.sanitize(_registered_error(ctx, entity))) if _registered_error(ctx, entity) else 'ValueError'}(f'{entity} not found')",
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={id_param[1]}, {codegen.sanitize(status, 'kw')}={target})",
        "return",
    ]


def _service_available_list_body(ctx, method, params, returns):
    """List the records whose availability field is true / stock is positive."""
    name = normalize(method.get("name") or "")
    if "available" not in name or params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    preferred = next((method for method in repo.get("methods") or []
                      if isinstance(method, dict)
                      and "available" in normalize(method.get("name") or "")), None)
    if preferred is not None:
        return [f"return self._repos[{repo_cls!r}]."
                f"{codegen.sanitize(preferred['name'], 'method')}()"]
    read_all = next((method for method in repo.get("methods") or []
                     if isinstance(method, dict)
                     and codegen.classify_crud(method.get("name") or "") == "read_all"), None)
    if read_all is None:
        return None
    field = next((name for name, item in fields_of(ctx, entity)
                  if isinstance(item, dict)
                  and ("available" in normalize(name)
                       or "stock" in normalize(name))), None)
    if field is None:
        return None
    truth = "is True" if str(
        dict(fields_of(ctx, entity)).get(field, {}).get("type") or "").lower() in (
            "bool", "boolean") else "> 0"
    return [
        f"records = self._repos[{repo_cls!r}]."
        f"{codegen.sanitize(read_all['name'], 'method')}()",
        "return [record for record in records "
        f"if getattr(record, {field!r}, None) {truth}]",
    ]


def _service_search_delegate_body(ctx, method, params, returns):
    """Delegate a list search to the matching repository search."""
    name = normalize(method.get("name") or "")
    if "search" not in name or len(params) != 1:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    target = next((item.get("name") for item in repo.get("methods") or []
                   if isinstance(item, dict) and "search" in normalize(item.get("name") or "")), None)
    if target is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return self._repos[{repo_cls!r}].{codegen.sanitize(target, 'method')}"
            f"({codegen.sanitize(params[0][0], 'param')})"]


def _service_search_multi_body(ctx, method, params, returns):
    """Search a list through the repository method that covers most filters.

    `SearchService.search_invoices(customer_id, generated_after,
    generated_before)` has no same-name repository method, but
    `InvoiceRepository.find_invoices_by_customer` covers the customer and the
    returned model carries `generated_at` for the remaining range.
    """
    name = normalize(method.get("name") or "")
    if "search" not in name or not params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repository = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "")
                       == normalize(entity)), None)
    if repository is None:
        return None
    service_params = {normalize(raw): (raw, ident)
                      for raw, ident, _kind in params}
    best = None
    for candidate in repository.get("methods") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        if codegen.classify_crud(candidate.get("name") or "") in (
                "create", "update", "delete"):
            continue
        # A list-returning service cannot call a finder that returns one
        # model: `for record in book` raises TypeError.
        if "list" in normalize(returns) \
                and "list" not in normalize(candidate.get("return_type") or ""):
            continue
        candidate_params = [param.get("name")
                            for param in candidate.get("params") or []
                            if isinstance(param, dict) and param.get("name")]
        covered = [name for name in candidate_params
                   if normalize(name) in service_params]
        if candidate_params and not covered:
            continue
        score = len(covered)
        if best is None or score > best[0]:
            best = (score, candidate, candidate_params, covered)
    if best is None:
        return None
    _score, candidate, candidate_params, covered = best
    call_args = ", ".join(
        f"{codegen.sanitize(param, 'kw')}={service_params[normalize(param)][1]}"
        for param in candidate_params if normalize(param) in service_params)
    repo_cls = codegen.sanitize(
        repository.get("interface_name") or entity, "Repository")
    lines = [
        f"records = self._repos[{repo_cls!r}]."
        f"{codegen.sanitize(candidate['name'], 'method')}({call_args})",
        "result = []",
        "for record in records:",
    ]
    fields = [name for name, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")]
    for raw, ident, _kind in params:
        if normalize(raw) in {normalize(name) for name in covered}:
            continue
        base = re.sub(r"_(?:after|before|from|to|start|end)$", "", raw,
                      flags=re.IGNORECASE)
        field = next(
            (name for name in fields
             if normalize(base) in normalize(name)
             or normalize(name).startswith(normalize(base))), None)
        if field is None:
            return None
        closing = re.search(r"_(?:before|to|end)$", raw, re.IGNORECASE)
        operator = "<=" if closing else ">="
        lines += [
            f"    if {ident} is not None and getattr(record, {field!r}, None) "
            f"is not None and not (getattr(record, {field!r}) {operator} {ident}):",
            "        continue",
        ]
    lines += ["    result.append(record)", "return result"]
    return lines


def _model_param_field(ctx, entity, raw):
    """The model field a service parameter names, allowing `new_` prefixes."""
    fields = [name for name, _field in fields_of(ctx, entity)]
    wanted = normalize(raw)
    exact = [name for name in fields if normalize(name) == wanted]
    if len(exact) == 1:
        return exact[0]
    for prefix in ("new", "updated", "current"):
        if wanted.startswith(prefix) and len(wanted) > len(prefix):
            rest = wanted[len(prefix):]
            matches = [name for name in fields if normalize(name) == rest]
            if len(matches) == 1:
                return matches[0]
    matches = [name for name in fields
               if wanted in normalize(name) or normalize(name) in wanted]
    return matches[0] if len(matches) == 1 else None


def _service_negative_stock_body(ctx, service_name, method, params, returns):
    """A bool guard rejecting a negative value written to a stock field."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    text = (normalize(method.get("name") or "") + " "
            + normalize(method.get("description") or ""))
    if "stock" not in text or "negative" not in text:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    numeric = [item for item in params
               if str(item[2]).lower() in ("int", "integer", "float", "decimal")]
    matches = [(item, _model_param_field(ctx, entity, item[0])) for item in numeric]
    matches = [(item, field) for item, field in matches
               if field and "stock" in normalize(field)]
    if len(matches) != 1:
        return None
    (raw, ident, _ptype), field = matches[0]
    error = _error_named(ctx, "negativestock", "negative", "stock")
    if error is None:
        return None
    return [
        f"if {ident} is not None and {ident} < 0:",
        f"    raise {error}({field + ' must be non-negative'!r})",
        "return True",
    ]


def _service_price_guard_body(ctx, service_name, method, params, returns):
    """A bool guard comparing two numeric model fields named in the description."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    description = str(method.get("description") or "").lower()
    operator, comparator = _comparison_phrase(description)
    if comparator is None:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    numeric = []
    for item in params:
        if str(item[2]).lower() not in ("int", "integer", "float", "decimal"):
            continue
        field = _model_param_field(ctx, entity, item[0])
        if field is None:
            continue
        phrase = normalize(field).replace("_", " ")
        position = description.find(field.replace("_", " "))
        if position < 0:
            position = description.find(normalize(field))
        if position >= 0:
            numeric.append((position, item, field))
    if len(numeric) != 2:
        return None
    numeric.sort()
    if numeric[0][0] >= description.find(comparator):
        return None
    if numeric[1][0] <= description.find(comparator):
        return None
    left, right = numeric[0][1], numeric[1][1]
    error = _error_named(ctx, "pricing", "price", "invalidpricing")
    if error is None:
        return None
    return [
        f"if not ({left[1]} {operator} {right[1]}):",
        f"    raise {error}('invalid price comparison')",
        "return True",
    ]


def _service_utilization_body(ctx, service_name, method, params, returns):
    """A percentage from a parent capacity and the sum of its children's stock."""
    if normalize(returns) not in ("float", "number", "decimal"):
        return None
    if "utilization" not in normalize(method.get("name") or ""):
        return None
    if len(params) != 1:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if _param_for_entity([params[0][0]], item)), None)
    if entity is None:
        return None
    parent_fields = fields_of(ctx, entity)
    capacity = next((name for name, field in parent_fields
                     if isinstance(field, dict)
                     and ("capacity" in normalize(name)
                          or "limit" in normalize(name))), None)
    if capacity is None:
        return None
    child = next((name for name in ctx["entity_names"]
                  if normalize(name) != normalize(entity)
                  and any(isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(entity)
                          for _n, field in fields_of(ctx, name))), None)
    if child is None:
        return None
    fk = next((name for name, field in fields_of(ctx, child)
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity"))
               == normalize(entity)), None)
    stock = next((name for name, field in fields_of(ctx, child)
                  if isinstance(field, dict) and "stock" in normalize(name)), None)
    if fk is None or stock is None:
        return None
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(entity)), None)
    child_repo = next((item for item in ctx["repositories"]
                       if normalize(item.get("entity")) == normalize(child)), None)
    if parent_repo is None or child_repo is None:
        return None
    read_parent = next((item.get("name") for item in parent_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_one"),
                       None)
    read_children = next((item.get("name") for item in child_repo.get("methods") or []
                          if isinstance(item, dict)
                          and codegen.classify_crud(item.get("name") or "") == "read_all"),
                         None)
    if read_parent is None or read_children is None:
        return None
    parent_cls = codegen.sanitize(parent_repo.get("interface_name") or entity, "Repository")
    child_cls = codegen.sanitize(child_repo.get("interface_name") or child, "Repository")
    pk = codegen.sanitize(primary_key_of(ctx, entity), "attr")
    param = codegen.sanitize(params[0][0], "param")
    return [
        f"record = self._repos[{parent_cls!r}].{codegen.sanitize(read_parent, 'method')}({param})",
        f"used = sum(item.{codegen.sanitize(stock, 'attr')} or 0 "
        f"for item in self._repos[{child_cls!r}].{codegen.sanitize(read_children, 'method')}() "
        f"if item.{codegen.sanitize(fk, 'attr')} == getattr(record, {pk!r}))",
        f"capacity = getattr(record, {codegen.sanitize(capacity, 'attr')!r}, 0) or 0",
        "if not capacity:",
        "    return 0.0",
        "return float(used) / capacity * 100.0",
    ]


def _service_plain_list_filter_body(ctx, method, params, returns):
    """Delegate a list-shaped filter to the entity repository's read_all."""
    raw_returns = method.get("return_type") or returns
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", raw_returns or "")}
    if "list" not in words or not params:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_params = [item.get("name") for item in read_all.get("params") or []
                   if isinstance(item, dict) and item.get("name")]
    args = []
    for raw, ident, _ptype in params:
        target = next((item for item in repo_params
                       if normalize(item) == normalize(raw)), None)
        if target is None:
            return None
        args.append(f"{codegen.sanitize(target, 'kw')}={ident}")
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return self._repos[{repo_cls!r}].{codegen.sanitize(read_all.get('name'), 'method')}"
            f"({', '.join(args)})"]


def _entity_for_service(ctx, service_name):
    """The declared entity a service/repository name is built around.

    `ExpenseService` is exact; `WineInventoryService` contains `Wine`, so the
    longest declared entity name contained in the service name wins.  No
    domain-specific service spelling is assumed.
    """
    base = re.sub(r"(?:Service|Repository)$", "", str(service_name or ""))
    exact = next((item for item in ctx["entity_names"]
                  if normalize(item) == normalize(base)), None)
    if exact is not None:
        return exact
    contained = [item for item in ctx["entity_names"]
                 if normalize(item) and normalize(item) in normalize(base)]
    return max(contained, key=lambda item: len(normalize(item)), default=None)


def _service_export_csv_body(ctx, service_name, method, params, returns):
    """CSV export of the date-filtered records of the service's entity."""
    name = normalize(method.get("name") or "")
    if "export" not in name or "csv" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    model = model_of(ctx, entity) if entity else None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)         if entity else None
    if model is None or repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    field_names = [field_name for field_name, _field in fields_of(ctx, entity)]
    date_field = next((field_name for field_name, field in fields_of(ctx, entity)
                       if isinstance(field, dict)
                       and str(field.get("type") or "").lower()
                       in ("date", "datetime")), None)
    path_param = next((item for item in params
                       if any(word in normalize(item[0])
                              for word in ("file", "output", "path"))), None)
    if path_param is None:
        path_param = next((item for item in params
                           if str(item[2]).lower() in ("str", "string", "text")),
                          None)
    date_params = [item for item in params if item is not path_param]
    start = next((item for item in date_params
                  if any(word in normalize(item[0])
                         for word in ("start", "from"))), None)
    end = next((item for item in date_params
                if any(word in normalize(item[0])
                       for word in ("end", "to"))), None)
    path_expr = (codegen.sanitize(path_param[0], "param") if path_param
                 else repr(f"{normalize(entity) or 'export'}.csv"))
    row_values = []
    for field_name in field_names:
        field = next((item for name_, item in fields_of(ctx, entity)
                      if name_ == field_name), {})
        attr = f"record.{codegen.sanitize(field_name, 'attr')}"
        if str(field.get("type") or "").lower() in (
                "str", "string", "text", "date", "datetime"):
            attr = f"'' if {attr} is None else {attr}"
        row_values.append(attr)
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
    ]
    if date_field is not None:
        if start is not None:
            ident = codegen.sanitize(start[0], "param")
            lines.append(f"start = str({ident})[:10] if {ident} is not None else ''")
        else:
            lines.append("start = ''")
        if end is not None:
            ident = codegen.sanitize(end[0], "param")
            lines.append(f"end = str({ident})[:10] if {ident} is not None else ''")
        else:
            lines.append("end = ''")
        lines += [
            "filtered = []",
            "for record in records:",
            f"    date = str(getattr(record, {date_field!r}, None) or '')[:10]",
            "    if start and date < start:",
            "        continue",
            "    if end and date > end:",
            "        continue",
            "    filtered.append(record)",
        ]
    else:
        lines.append("filtered = records")
    lines += [
        f"with open({path_expr}, 'w', newline='', encoding='utf-8') as handle:",
        "    writer = csv.writer(handle)",
        f"    writer.writerow({field_names!r})",
        "    for record in filtered:",
        f"        writer.writerow([{', '.join(row_values)}])",
    ]
    return lines


def _service_export_json_body(ctx, service_name, method, params, returns):
    """JSON export of all records of the service's entity."""
    name = normalize(method.get("name") or "")
    if "export" not in name or "json" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    model = model_of(ctx, entity) if entity else None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if model is None or repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    field_names = [field_name for field_name, _field in fields_of(ctx, entity)]
    path_param = next((item for item in params
                       if any(word in normalize(item[0])
                              for word in ("file", "output", "path"))), None)
    path_expr = (codegen.sanitize(path_param[0], "param") if path_param
                 else repr(f"{normalize(entity) or 'export'}.json"))
    return [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "rows = []",
        "for record in records:",
        "    rows.append({",
        *[f"        {field_name!r}: getattr(record, {field_name!r}, None),"
          for field_name in field_names],
        "    })",
        f"with open({path_expr}, 'w', encoding='utf-8') as handle:",
        "    json.dump(rows, handle, indent=2, default=str)",
    ]


def _service_detect_recurring_body(ctx, service_name, method, params, returns):
    """Mark groups of same amount/related-record present in more than one month."""
    name = normalize(method.get("name") or "")
    if "recurring" not in name or "detect" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name)
                        or "price" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict)
                 and ("date" in normalize(field_name)
                      or "period" in normalize(field_name))), None)
    relation = next((field_name for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)), None)
    recurring = next((field_name for field_name, field in fields
                      if isinstance(field, dict)
                      and "recurr" in normalize(field_name)), None)
    if amount is None or date is None or recurring is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    update = next((item.get("name") for item in repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"),
                  None)
    if read_all is None or update is None:
        return None
    key_parts = [f"record.{codegen.sanitize(amount, 'attr')}"]
    if relation is not None:
        key_parts.append(f"record.{codegen.sanitize(relation, 'attr')}")
    month_attr = codegen.sanitize(date, "attr")
    flag_attr = codegen.sanitize(recurring, "kw")
    return [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "groups = {}",
        "for record in records:",
        f"    key = ({', '.join(key_parts)}{',' if len(key_parts) == 1 else ''})",
        "    groups.setdefault(key, []).append(record)",
        "result = []",
        "for group in groups.values():",
        f"    months = {{str(getattr(item, {date!r}, None) or '')[:7] for item in group}}",
        "    if len(months) <= 1:",
        "        continue",
        "    for item in group:",
        f"        result.append(self._repos[{repo_cls!r}].{codegen.sanitize(update, 'method')}(item.{codegen.sanitize(primary_key_of(ctx, entity), 'attr')}, {flag_attr}=True))",
        "return result",
    ]


def _service_stock_value_body(ctx, method, params, returns):
    """Delegate a stock-value report to its repository aggregate."""
    name = normalize(method.get("name") or "")
    if params or "stock" not in name or "value" not in name:
        return None
    candidates = []
    for repo in ctx["repositories"]:
        for target in repo.get("methods") or []:
            if not isinstance(target, dict):
                continue
            target_name = normalize(target.get("name") or "")
            if "stock" in target_name and "value" in target_name:
                candidates.append((repo, target))
    if len(candidates) != 1:
        return None
    repo, target = candidates[0]
    holder = codegen.sanitize(repo.get("interface_name") or repo.get("entity"), "Repository")
    return [f"return self._repos[{holder!r}].{codegen.sanitize(target['name'], 'method')}()"]


def _service_mapping_update_body(ctx, service_name, method, params):
    """An update taking one dict, delegated to the repository's update."""
    if codegen.classify_crud(method.get("name") or "") != "update":
        return None
    if (service_name, method.get("name")) in (ctx.get("method_repairs") or {}):
        return None
    description = str(method.get("description") or "").lower()
    if any(word in description for word in SERVICE_CRUD_BLOCK_WORDS):
        return None
    mapping = next((item for item in params
                    if codegen.is_mapping_type(item[2])), None)
    key = next((item for item in params if item is not mapping), None)
    if mapping is None or key is None:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    target = next((item for item in (repo or {}).get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if repo is None or target is None:
        return None
    holder = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    key_name = codegen.sanitize(key[0], "param")
    data_name = codegen.sanitize(mapping[0], "param")
    target_params = [item.get("name") for item in target.get("params") or []
                     if isinstance(item, dict) and item.get("name")]
    key_target = next((item for item in target_params
                       if normalize(item) == normalize(key[0])), None)
    if key_target is None:
        return None
    extras = [item for item in target_params if item != key_target]
    call_args = [f"{codegen.sanitize(key_target, 'kw')}={key_name}"]
    call_args += [f"{codegen.sanitize(item, 'kw')}={data_name}.get({item!r})"
                  for item in extras]
    return [
        f"if {data_name} is None:",
        "    return",
        f"self._repos[{holder!r}].{codegen.sanitize(target['name'], 'method')}"
        f"({', '.join(call_args)})",
    ]


def _service_filter_uses_dates(ctx, port_names):
    """Whether any filter-composition body compares a date-typed field.

    The service twin of `_holds` compares raw values; a dataclass read
    carries `datetime.date`, while a CLI argument is ISO text, so a date
    criterion would raise `TypeError`. The module gets a small normaliser
    only when such a body exists, which keeps programs without date filters
    byte-identical.
    """
    for service in ctx["services"]:
        if normalize(service.get("service_name")) in port_names:
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            _declaration, params = _signature(method, ctx["entity_names"])
            plan = _service_filter_plan(ctx, method, params)
            if plan is None:
                continue
            field_names, field_types = plan[3], plan[4]
            for raw, _ident, _ptype in params:
                matched = codegen.match_param(field_names, raw)
                if matched and _is_date_type(field_types.get(matched[0])):
                    return True
    return False


def _service_validate_collection_body(ctx, service_name, method, params, returns):
    """Return required-field errors for an imported collection."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "list" not in normalize(returns) or not any(
            word in text for word in ("validat", "import")):
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    if model is None:
        return None
    required = [
        field["name"] for field in model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
        and not field.get("primary_key")
        and field.get("nullable") is False
        and not normalize(field.get("name") or "").endswith("at")
    ]
    collection = next((ident for raw, ident, _kind in params
                       if "data" in normalize(raw) or "items" in normalize(raw)),
                      None)
    if collection is None:
        return None
    lines = ["errors = []"]
    lines += [f"for item in {collection} or []:",
              "    if not isinstance(item, dict):",
              "        errors.append('item must be an object')",
              "        continue"]
    for field in required:
        lines += [f"    if not item.get({field!r}):",
                  f"        errors.append({f'{entity}.{field} is required'!r})"]
    lines.append("return errors")
    return lines


def _service_validate_stock_body(ctx, service_name, method, params, returns):
    """Validate a collection of child lines against each product's stock."""
    name = normalize(method.get("name") or "")
    if not (name.startswith("validate") and "stock" in name):
        return None
    if normalize(returns) not in ("bool", "boolean"):
        return None
    collection = None
    for raw, ident, kind in params:
        if "list" in str(kind or "").lower() or "items" in normalize(raw):
            collection = (raw, ident, kind)
            break
    if collection is None:
        return None
    raw, ident, kind = collection
    tokens = {normalize(token) for token in
              re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(kind or ""))}
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in tokens), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    if model is None:
        return None
    fields = {normalize(field.get("name")): field for _n, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")}
    product_fk = None
    for field in fields.values():
        foreign = field.get("foreign_key") if isinstance(field, dict) else None
        target = foreign.get("target_entity") if isinstance(foreign, dict) else None
        target_model = model_of(ctx, target) if target else None
        if target_model is not None and any(
                "stock" in normalize(item.get("name") or "")
                for item in target_model.get("fields") or []
                if isinstance(item, dict)):
            product_fk = field
            break
    quantity = fields.get("quantity")
    if product_fk is None or quantity is None:
        return None
    product_entity = product_fk["foreign_key"].get("target_entity")
    product_model = model_of(ctx, product_entity)
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "")
                         == normalize(product_entity)), None)
    if product_model is None or product_repo is None:
        return None
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    read = next((item.get("name") for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"),
                None)
    if stock is None or read is None:
        return None
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_entity, "Repository")
    product_key = product_fk.get("name")
    qty_key = quantity.get("name")
    lines = [f"for item in {ident} or []:",
             f"    product_id = item.get({product_key!r}) if isinstance(item, dict) else getattr(item, {product_key!r}, None)",
             f"    quantity = item.get({qty_key!r}) if isinstance(item, dict) else getattr(item, {qty_key!r}, None)",
             "    if product_id is None or quantity is None:",
             "        return False",
             f"    product = self._repos[{product_cls!r}].{read}(product_id)",
             "    if product is None:",
             "        return False",
             f"    if getattr(product, {codegen.sanitize(stock, 'attr')!r}) is None or getattr(product, {codegen.sanitize(stock, 'attr')!r}) < quantity:",
             "        return False",
             "return True"]
    return lines


def _service_stock_collection_body(ctx, service_name, method, params, returns):
    """Apply a JSON/list of product quantities to stock.

    Some prose surfaces expose a batch `stock` action whose payload is a JSON
    string (`--order-items`) rather than typed child rows. Parse that payload,
    require enough stock, and decrement each product. An empty list is a valid
    no-op.
    """
    name = normalize(method.get("name") or "")
    if "stock" not in name or name.startswith(("validate", "update", "check")):
        return None
    if normalize(returns) not in ("none", "void", "nonetype", ""):
        return None
    payload = None
    for raw, ident, kind in params:
        if "items" in normalize(raw) or "lines" in normalize(raw):
            payload = (raw, ident, kind)
            break
    if payload is None:
        return None
    _raw, ident, kind = payload
    product_entity = next((item for item in ctx.get("entity_names") or []
                           if any("stock" in normalize(field.get("name") or "")
                                  for field in (model_of(ctx, item) or {}).get("fields") or []
                                  if isinstance(field, dict))), None)
    product_model = model_of(ctx, product_entity) if product_entity else None
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if normalize(repo.get("entity") or "")
                         == normalize(product_entity or "")), None)
    if product_model is None or product_repo is None:
        return None
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    read = next((item.get("name") for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"),
                None)
    update = next((item.get("name") for item in product_repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"),
                  None)
    if stock is None or read is None or update is None:
        return None
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_entity, "Repository")
    update_params = [item.get("name") for item in
                     (next((method_item for method_item in product_repo.get("methods") or []
                            if isinstance(method_item, dict)
                            and method_item.get("name") == update), {})
                      .get("params") or [])
                     if isinstance(item, dict) and item.get("name")]
    pk_name = update_params[0] if update_params else "id"
    error = next((error_item.get("name") for error_item in ctx.get("errors") or []
                  if isinstance(error_item, dict)
                  and ("stock" in normalize(error_item.get("name") or "")
                       or "insufficient" in normalize(error_item.get("name") or ""))),
                 "ValueError")
    is_list = "list" in str(kind or "").lower()
    lines = []
    if is_list:
        lines.append(f"items = {ident} or []")
    else:
        lines += [f"items = {ident} or '[]'",
                  "items = json.loads(items) if isinstance(items, str) else items"]
    lines += [
        "for item in items:",
        "    if not isinstance(item, dict):",
        "        continue",
        "    product_id = item.get('product_id')",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = self._repos[{product_cls!r}].{read}(product_id)",
        "    if product is None:",
        f"        raise errors.{codegen.sanitize(error)}",
        f"    available = getattr(product, {codegen.sanitize(stock, 'attr')!r}, None)",
        "    if available is None or available < quantity:",
        f"        raise errors.{codegen.sanitize(error)}",
        f"    self._repos[{product_cls!r}].{update}({codegen.sanitize(pk_name, 'kw')}=product_id, {codegen.sanitize(stock, 'kw')}=available - quantity)",
        "return None",
    ]
    return lines


def _canonical_read_one(repo):
    """The repository's key read, preferring `read_one` over a named finder."""
    methods = [item for item in (repo or {}).get("methods") or []
               if isinstance(item, dict) and item.get("name")]
    preferred = next((item["name"] for item in methods
                      if normalize(item["name"]) in
                      ("readone", "readonebyid", "getbyid", "findbyid")),
                     None)
    if preferred is not None:
        return preferred
    return next((item["name"] for item in methods
                 if codegen.classify_crud(item["name"]) == "read_one"), None)


def _service_availability_body(ctx, service_name, method, params, returns):
    """Answer `is_<entity>_available` from the entity's availability field."""
    name = normalize(method.get("name") or "")
    if normalize(returns) not in ("bool", "boolean") or "available" not in name:
        return None
    if len(params) != 1:
        return None
    raw, ident, _kind = params[0]
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    token = normalize(raw[:-3] if raw.endswith("_id") else raw)
    entity = next((item for key, item in entities.items()
                   if key == token or token in key), None)
    if entity is None:
        base = normalize(service_name or "")
        for suffix in ("service", "manager"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        entity = entities.get(base)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    field = next((item for item in model.get("fields") or []
                  if isinstance(item, dict)
                  and ("available" in normalize(item.get("name") or "")
                       or "borrowed" in normalize(item.get("name") or ""))),
                 None)
    read = _canonical_read_one(repo)
    if field is None or read is None:
        return None
    repo_cls = codegen.sanitize(
        repo.get("interface_name") or entity, "Repository")
    attr = codegen.sanitize(field.get("name"), "attr")
    kind = str(field.get("type") or "").lower()
    if kind in ("int", "integer", "float", "double", "decimal", "money"):
        value = f"(getattr(record, {attr!r}, None) or 0) > 0"
    elif kind in ("bool", "boolean"):
        value = f"bool(getattr(record, {attr!r}, False))"
    else:
        value = (f"str(getattr(record, {attr!r}, '')).lower() in "
                 "('available', 'true', 'yes', 'active')")
    return [
        f"record = self._repos[{repo_cls!r}].{read}({ident})",
        "if record is None:",
        "    return False",
        f"return {value}",
    ]


def _service_validate_borrow_body(ctx, service_name, method, params, returns):
    """Validate a borrow request from book availability and member existence."""
    name = normalize(method.get("name") or "")
    if not name.startswith("validate") or "borrow" not in name:
        return None
    if normalize(returns) not in ("bool", "boolean"):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    book_ident = next((ident for raw, ident, _kind in params
                       if "book" in normalize(raw)), None)
    member_ident = next((ident for raw, ident, _kind in params
                         if "member" in normalize(raw)), None)
    if book_ident is None:
        return None
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    book_entity = next((item for key, item in entities.items()
                        if "book" in key or "item" in key), None)
    member_entity = next((item for key, item in entities.items()
                          if "member" in key), None)
    if book_entity is None:
        return None
    book_model = model_of(ctx, book_entity)
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book_entity)),
                     None)
    if book_model is None or book_repo is None:
        return None
    read_book = _canonical_read_one(book_repo)
    available = next((field.get("name") for field in book_model.get("fields") or []
                      if isinstance(field, dict)
                      and str(field.get("type") or "").lower() in ("bool", "boolean")
                      and ("available" in normalize(field.get("name") or "")
                           or "borrowed" in normalize(field.get("name") or ""))),
                     None)
    if read_book is None or available is None:
        return None
    book_cls = codegen.sanitize(
        book_repo.get("interface_name") or book_entity, "Repository")
    lines = [
        f"book = self._repos[{book_cls!r}].{read_book}({book_ident})",
        "if book is None:",
        "    return False",
        f"if not getattr(book, {codegen.sanitize(available, 'attr')!r}, False):",
        "    return False",
    ]
    if member_ident is not None and member_entity is not None:
        member_repo = next((repo for repo in ctx.get("repositories") or []
                            if normalize(repo.get("entity") or "")
                            == normalize(member_entity)), None)
        read_member = _canonical_read_one(member_repo)
        if read_member is not None:
            member_cls = codegen.sanitize(
                member_repo.get("interface_name") or member_entity, "Repository")
            lines += [
                f"member = self._repos[{member_cls!r}].{read_member}({member_ident})",
                "if member is None:",
                "    return False",
            ]
    lines.append("return True")
    return lines


def _service_borrow_body(ctx, service_name, method, params, returns):
    """Borrow a book: create the loan row and mark the book unavailable."""
    name = normalize(method.get("name") or "")
    if not (name.startswith("borrow") or "borrow" in name):
        return None
    if normalize(returns) not in ("none", "void", "nonetype", ""):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    member_ident = next((ident for raw, ident, _kind in params
                         if "member" in normalize(raw)), None)
    book_ident = next((ident for raw, ident, _kind in params
                       if "book" in normalize(raw)), None)
    if member_ident is None or book_ident is None:
        return None
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    member_entity = next((item for key, item in entities.items()
                          if "member" in key), None)
    book_entity = next((item for key, item in entities.items()
                        if "book" in key or "item" in key), None)
    record_entity = next((item for key, item in entities.items()
                          if "borrow" in key or "loan" in key), None)
    if member_entity is None or book_entity is None or record_entity is None:
        return None
    book_model = model_of(ctx, book_entity)
    record_model = model_of(ctx, record_entity)
    if book_model is None or record_model is None:
        return None
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book_entity)),
                     None)
    member_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(member_entity)),
                       None)
    record_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(record_entity)),
                       None)
    if book_repo is None or member_repo is None or record_repo is None:
        return None
    read_member = _canonical_read_one(member_repo)
    read_book = _canonical_read_one(book_repo)
    create_record = next((item.get("name") for item in record_repo.get("methods") or []
                          if isinstance(item, dict)
                          and codegen.classify_crud(item.get("name") or "") == "create"),
                         None)
    update_book = next((item.get("name") for item in book_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "update"),
                       None)
    if None in (read_member, read_book, create_record, update_book):
        return None
    available = next((field.get("name") for field in book_model.get("fields") or []
                      if isinstance(field, dict)
                      and normalize(field.get("name") or "") in
                      ("availablestatus", "available", "isavailable", "status")), None)
    if available is None:
        return None
    book_fields = {normalize(field.get("name")): field.get("name")
                   for field in record_model.get("fields") or []
                   if isinstance(field, dict) and field.get("name")}
    book_key = next((value for key, value in book_fields.items()
                     if "book" in key or key == "itemid"), None)
    member_key = next((value for key, value in book_fields.items()
                       if "member" in key), None)
    date_key = next((value for key, value in book_fields.items()
                     if "borrow" in key and ("date" in key or "at" in key)), None)
    if book_key is None or member_key is None:
        return None
    member_repo_cls = codegen.sanitize(
        member_repo.get("interface_name") or member_entity, "Repository")
    book_repo_cls = codegen.sanitize(
        book_repo.get("interface_name") or book_entity, "Repository")
    record_repo_cls = codegen.sanitize(
        record_repo.get("interface_name") or record_entity, "Repository")
    member_error = _registered_error(ctx, member_entity) or "ValueError"
    book_error = _registered_error(ctx, book_entity) or "ValueError"
    create_args = [f"{codegen.sanitize(member_key, 'kw')}={member_ident}",
                   f"{codegen.sanitize(book_key, 'kw')}={book_ident}"]
    if date_key:
        create_args.append(f"{codegen.sanitize(date_key, 'kw')}=datetime.datetime.now()")
    lines = [
        f"member = self._repos[{member_repo_cls!r}].{read_member}({member_ident})",
        "if member is None:",
        f"    raise errors.{codegen.sanitize(member_error)}",
        f"book = self._repos[{book_repo_cls!r}].{read_book}({book_ident})",
        "if book is None:",
        f"    raise errors.{codegen.sanitize(book_error)}",
        f"if not book.{codegen.sanitize(available, 'attr')}:",
        f"    raise errors.{codegen.sanitize(book_error)}",
        f"self._repos[{record_repo_cls!r}].{create_record}({', '.join(create_args)})",
        f"self._repos[{book_repo_cls!r}].{update_book}({codegen.sanitize(book_key, 'kw')}={book_ident}, {codegen.sanitize(available, 'kw')}=False)",
        "return None",
    ]
    return lines


def _service_return_book_body(ctx, service_name, method, params, returns):
    """Return a borrowed book: close the active record and make it available."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "return" not in text or "book" not in text:
        return None
    book = next((name for name in ctx.get("entity_names") or []
                 if any(isinstance(field, dict)
                        and ("available" in normalize(field.get("name") or "")
                             or "status" in normalize(field.get("name") or ""))
                        for field in (model_of(ctx, name) or {}).get("fields") or [])),
                None)
    if book is None:
        return None
    record = next((name for name in ctx.get("entity_names") or []
                   if name != book and any(
                       isinstance(field.get("foreign_key"), dict)
                       and normalize(field["foreign_key"].get("target_entity") or "")
                       == normalize(book)
                       for field in (model_of(ctx, name) or {}).get("fields") or [])
                   and any(normalize(field.get("name") or "") in (
                       "isreturned", "returndate") for field in
                       (model_of(ctx, name) or {}).get("fields") or [])), None)
    if record is None:
        return None
    record_model = model_of(ctx, record) or {}
    book_model = model_of(ctx, book) or {}
    record_pk = primary_key_of(ctx, record)
    book_pk = primary_key_of(ctx, book)
    returned = next((field["name"] for field in record_model.get("fields") or []
                     if isinstance(field, dict)
                     and normalize(field.get("name") or "") == "isreturned"), None)
    return_date = next((field["name"] for field in record_model.get("fields") or []
                        if isinstance(field, dict)
                        and normalize(field.get("name") or "") in
                        ("returndate", "returneddate")), None)
    available_field = next((field for field in book_model.get("fields") or []
                            if isinstance(field, dict)
                            and "available" in normalize(field.get("name") or "")),
                           None)
    available = available_field.get("name") if available_field else None
    if not available or not (returned or return_date):
        return None
    available_numeric = str(available_field.get("type") or "").lower() in (
        "int", "integer", "float", "double", "decimal", "money")
    return_field = next((field for field in record_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in
                         ("returndate", "returneddate")), None)
    return_is_date = str((return_field or {}).get("type") or "").lower() == "date"
    now_expr = ("datetime.date.today()" if return_is_date
                else "datetime.datetime.now()")
    status_field = next((field.get("name")
                         for field in record_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in
                         ("status", "state")), None)
    record_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(record)), None)
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book)), None)
    if record_repo is None or book_repo is None:
        return None
    read_all = next((m.get("name") for m in record_repo.get("methods") or []
                     if isinstance(m, dict) and normalize(m.get("name") or "") == "readall"), None)
    update_record = next((m.get("name") for m in record_repo.get("methods") or []
                          if isinstance(m, dict) and normalize(m.get("name") or "") == "update"), None)
    update_book = next((m.get("name") for m in book_repo.get("methods") or []
                        if isinstance(m, dict) and normalize(m.get("name") or "") == "update"), None)
    if not read_all or not update_record or not update_book:
        return None
    book_read = _canonical_read_one(book_repo)
    if available_numeric and book_read is None:
        return None
    record_holder = codegen.sanitize(record_repo.get("interface_name") or record, "Repository")
    book_holder = codegen.sanitize(book_repo.get("interface_name") or book, "Repository")
    names = {normalize(raw): ident for raw, ident, _kind in params}
    book_param = next((ident for raw, ident in names.items() if raw.endswith("bookid")), None)
    member_param = next((ident for raw, ident in names.items() if raw.endswith("memberid")), None)
    borrow_param = next((ident for raw, ident in names.items()
                         if raw.endswith(("borrowid", "recordid", "loanid",
                                           "borrowrecordid"))), None)
    if not book_param and borrow_param:
        read_one = _canonical_read_one(record_repo)
        book_fk = next((field.get("name")
                        for field in record_model.get("fields") or []
                        if isinstance(field, dict)
                        and isinstance(field.get("foreign_key"), dict)
                        and normalize(field["foreign_key"].get("target_entity") or "")
                        == normalize(book)), None)
        if read_one is None or book_fk is None or book_read is None:
            return None
        record_error = _registered_error(ctx, record)
        error = (f"errors.{codegen.sanitize(record_error)}"
                 if record_error else "ValueError")
        patch = []
        if return_date:
            patch.append(f"{return_date}={now_expr}")
        if returned:
            patch.append(f"{returned}=True")
        if status_field:
            patch.append(f"{status_field}='returned'")
        lines = [
            f"record = self._repos[{record_holder!r}].{read_one}({borrow_param})",
            "if record is None:",
            f"    raise {error}",
            f"self._repos[{record_holder!r}].{update_record}({record_pk}=record.{record_pk}, {', '.join(patch)})",
        ]
        if available_numeric:
            lines += [
                f"book = self._repos[{book_holder!r}].{book_read}(record.{book_fk})",
                "if book is None:",
                f"    raise ValueError('book not found')",
                f"self._repos[{book_holder!r}].{update_book}({book_pk}=record.{book_fk}, {available}=book.{available} + 1)",
            ]
        else:
            lines.append(
                f"self._repos[{book_holder!r}].{update_book}({book_pk}=record.{book_fk}, {available}=True)")
        lines.append("return")
        return lines
    if not book_param:
        return None
    criteria = f"{book_param}={book_param}" + (f", {member_param}={member_param}" if member_param else "")
    if returned:
        condition = f"getattr(record, {returned!r}, None)"
        changes = [f"{returned}=True"]
        if return_date:
            changes.append(f"{return_date}={now_expr}")
    else:
        condition = f"getattr(record, {return_date!r}, None) is not None"
        changes = [f"{return_date}={now_expr}"]
    if status_field:
        changes.append(f"{status_field}='returned'")
    error = "errors.BorrowRecordNotFoundError" if any(
        isinstance(item, dict) and "BorrowRecord" in str(item.get("name") or "")
        for item in ctx.get("errors") or []) else "ValueError"
    lines = [
        f"records = self._repos[{record_holder!r}].{read_all}({criteria})",
        "for record in records:",
        f"    if {condition}:",
        "        continue",
        f"    self._repos[{record_holder!r}].{update_record}({record_pk}=record.{record_pk}, {', '.join(changes)})",
    ]
    if available_numeric:
        lines += [
            f"    book = self._repos[{book_holder!r}].{book_read}({book_param})",
            "    if book is None:",
            "        continue",
            f"    self._repos[{book_holder!r}].{update_book}({book_pk}={book_param}, {available}=book.{available} + 1)",
        ]
    else:
        lines.append(
            f"    self._repos[{book_holder!r}].{update_book}({book_pk}={book_param}, {available}=True)")
    lines += [
        "    return",
        f"raise {error}('borrow record not found')",
    ]
    return lines


def _service_capacity_guard_body(ctx, service_name, method, params, returns):
    """A bool guard rejecting a child addition over a parent capacity."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "capacity" not in text:
        return None
    parent = None
    parent_id = None
    for raw, ident, _kind in params:
        base = normalize(raw)
        if not base.endswith("id"):
            continue
        candidate = next((name for name in ctx.get("entity_names") or []
                          if normalize(name) == base[:-2]
                          or normalize(name).endswith(base[:-2])
                          or normalize(name) in base), None)
        if candidate and any("capacity" in normalize(field.get("name") or "")
                             for field in (model_of(ctx, candidate) or {}).get("fields") or []):
            parent, parent_id = candidate, ident
            break
    if parent is None:
        return None
    child = next((name for name in ctx.get("entity_names") or []
                  if name != parent
                  and any(isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity") or "")
                          == normalize(parent)
                          for field in (model_of(ctx, name) or {}).get("fields") or [])
                  and any("stock" in normalize(field.get("name") or "")
                          or "quantity" in normalize(field.get("name") or "")
                          for field in (model_of(ctx, name) or {}).get("fields") or [])),
                 None)
    parent_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(parent)), None)
    child_repo = next((repo for repo in ctx.get("repositories") or []
                       if normalize(repo.get("entity") or "") == normalize(child)), None)
    if child is None or parent_repo is None or child_repo is None:
        return None
    capacity = next((field["name"] for field in
                     (model_of(ctx, parent) or {}).get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    quantity = next((field["name"] for field in
                     (model_of(ctx, child) or {}).get("fields") or []
                     if isinstance(field, dict)
                     and ("stock" in normalize(field.get("name") or "")
                          or "quantity" in normalize(field.get("name") or ""))), None)
    fk = next((field["name"] for field in (model_of(ctx, child) or {}).get("fields") or []
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity") or "")
               == normalize(parent)), None)
    if not capacity or not quantity or not fk:
        return None
    error = _error_named(ctx, "overcapacity", "capacity", "location")
    error_expr = error or "ValueError"
    parent_holder = codegen.sanitize(parent_repo.get("interface_name") or parent, "Repository")
    child_holder = codegen.sanitize(child_repo.get("interface_name") or child, "Repository")
    child_read = next((m.get("name") for m in child_repo.get("methods") or []
                       if isinstance(m, dict) and normalize(m.get("name") or "") == "readall"), None)
    parent_read = next((m.get("name") for m in parent_repo.get("methods") or []
                        if isinstance(m, dict) and normalize(m.get("name") or "") == "readone"), None)
    if not child_read or not parent_read:
        return None
    return [
        f"location = self._repos[{parent_holder!r}].{parent_read}({parent_id})",
        "if location is None:",
        f"    raise {error_expr}('location not found')",
        f"wines = self._repos[{child_holder!r}].{child_read}({fk}={parent_id})",
        f"used = sum((item.{quantity} or 0) for item in wines)",
        f"if used + 1 > location.{capacity}:",
        f"    raise {error_expr}('storage location capacity exceeded')",
        "return True",
    ]


def _service_notification_body(method, params, returns):
    """Log a notification for a side-effect method the prompt asks to log."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "notif" not in text or normalize(returns) not in (
            "none", "void", "", "nonetype"):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    recipient = next((ident for raw, ident in names.items()
                      if "recipient" in raw or raw in ("to", "email")), None)
    message = next((ident for raw, ident in names.items()
                    if "message" in raw or "body" in raw or "text" in raw), None)
    if recipient and message:
        return [
            f"message = f\"Notification to {{{recipient}}}: "
            f"{{{message}}}\"",
            "print(message)",
        ]
    if recipient:
        return [f"print(f\"Notification sent to {{{recipient}}}\")"]
    if message:
        return [f"print(f\"Notification: {{{message}}}\")"]
    return ['print("Notification sent")']


def _service_confirm_stock_body(ctx, service_name, method, params):
    """Confirm an existing order, reserve child-line stock, create its invoice.

    The graph is the rule: a parent with `status`, a child carrying the
    parent key + product key + quantity, a product with a stock field, and an
    invoice repository when the contract creates one.  Every call name comes
    from the extracted repositories.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("confirm"):
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    pk = _declared_primary_key(ctx, entity)
    repository = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or pk is None or repository is None:
        return None
    read = next((item for item in repository.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"), None)
    update = next((item for item in repository.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and (normalize(field.get("name") or "") in ("status", "state")
                        or normalize(field.get("name") or "").endswith("status"))), None)
    child = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [field for field in candidate.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        parent_fk = next((field for field in fields
                          if isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity") or "")
                          == normalize(entity)), None)
        product_fk = _product_foreign_key(fields)
        quantity = next((field for field in fields
                         if normalize(field.get("name") or "") == "quantity"), None)
        if parent_fk and product_fk and quantity:
            child = (candidate, parent_fk, product_fk, quantity)
            break
    if child is None:
        return None
    child_model, parent_fk, product_fk, quantity_field = child
    child_repo = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "")
                       == normalize(child_model["name"])), None)
    product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
        if isinstance(product_fk.get("foreign_key"), dict) else None
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "")
                         == normalize(product_name or "")), None)
    product_model = model_of(ctx, product_name)
    if child_repo is None or product_repo is None or product_model is None:
        return None
    product_pk = _declared_primary_key(ctx, product_name)
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    product_read = next((item for item in product_repo.get("methods") or []
                         if isinstance(item, dict)
                         and normalize(item.get("name") or "") in
                         ("readone", "getbyid", "findbyid")), None) \
        or next((item for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and normalize(item.get("name") or "").startswith("readone")), None)
    product_update = next((item for item in product_repo.get("methods") or []
                           if isinstance(item, dict)
                           and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if not product_pk or not stock or product_read is None or product_update is None:
        return None
    list_method = next(
        (item for item in child_repo.get("methods") or []
         if isinstance(item, dict)
         and ("by" + normalize(entity) + "id") in normalize(item.get("name") or "")),
        None) or next((item for item in child_repo.get("methods") or []
                       if isinstance(item, dict)
                       and codegen.classify_crud(item.get("name") or "") == "read_all"), None)
    if list_method is None:
        return None
    key = next((p.get("name") for p in method.get("params") or []
                if isinstance(p, dict) and normalize(p.get("name") or "").endswith("id")),
               None)
    if key is None:
        return None
    def exact_error(name):
        wanted = normalize(name + "NotFoundError")
        return next((error.get("name") for error in ctx.get("errors") or []
                     if isinstance(error, dict)
                     and normalize(error.get("name") or "") == wanted), None)

    parent_error = exact_error(entity) or f"{entity}NotFoundError"
    product_error = exact_error(product_name) or f"{product_name}NotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and ("stock" in normalize(error.get("name") or "")
                             or "insufficient" in normalize(error.get("name") or ""))),
                       "InsufficientStockError")
    child_cls = codegen.sanitize(child_repo.get("interface_name") or child_model["name"],
                                 "Repository")
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_name, "Repository")
    list_params = [p.get("name") for p in list_method.get("params") or []
                   if isinstance(p, dict) and p.get("name")]
    list_call = (f"self._repos[{child_cls!r}]."
                 f"{codegen.sanitize(list_method['name'], 'method')}("
                 f"{codegen.sanitize(list_params[0], 'param')}={codegen.sanitize(key, 'param')})"
                 if list_params else
                 f"self._repos[{child_cls!r}]."
                 f"{codegen.sanitize(list_method['name'], 'method')}()")
    lines = [
        f"{entity.lower()} = self._repos[{codegen.sanitize(repository.get('interface_name') or entity, 'Repository')!r}].{codegen.sanitize(read['name'], 'method')}({codegen.sanitize(key, 'param')})",
        f"if {entity.lower()} is None:",
        f"    raise errors.{codegen.sanitize(parent_error)}",
        f"lines = {list_call}",
        "total = 0",
        "for line in lines:",
        f"    product = self._repos[{product_cls!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=line.{codegen.sanitize(product_fk['name'], 'attr')})",
        f"    if product is None:",
        f"        raise errors.{codegen.sanitize(product_error)}",
        f"    if product.{codegen.sanitize(stock, 'attr')} < line.{codegen.sanitize(quantity_field['name'], 'attr')}:",
        f"        raise errors.{codegen.sanitize(stock_error)}",
        f"    self._repos[{product_cls!r}].{codegen.sanitize(product_update['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=product.{codegen.sanitize(product_pk, 'attr')}, {codegen.sanitize(stock, 'kw')}=product.{codegen.sanitize(stock, 'attr')} - line.{codegen.sanitize(quantity_field['name'], 'attr')})",
        f"    total += line.{codegen.sanitize(quantity_field['name'], 'attr')} * getattr(line, 'unit_price', 0)",
    ]
    update_kwargs = []
    if status:
        update_kwargs.append(f"{codegen.sanitize(status, 'kw')}='confirmed'")
    for field in model.get("fields") or []:
        if isinstance(field, dict) and normalize(field.get("name") or "") == "confirmedat":
            update_kwargs.append(f"{codegen.sanitize(field['name'], 'kw')}=datetime.datetime.now()")
    if update_kwargs:
        lines.append(
            f"self._repos[{codegen.sanitize(repository.get('interface_name') or entity, 'Repository')!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={entity.lower()}.{codegen.sanitize(pk, 'attr')}, {', '.join(update_kwargs)})")
    invoice = next((repo for repo in ctx.get("repositories") or []
                    if isinstance(repo, dict)
                    and normalize(repo.get("entity") or "") == "invoice"), None)
    if invoice is not None:
        invoice_create = next((item for item in invoice.get("methods") or []
                               if isinstance(item, dict)
                               and codegen.classify_crud(item.get("name") or "") == "create"), None)
        if invoice_create is not None:
            invoice_cls = codegen.sanitize(
                invoice.get("interface_name") or "InvoiceRepository", "Repository")
            invoice_params = {
                normalize(p.get("name")): p.get("name")
                for p in invoice_create.get("params") or []
                if isinstance(p, dict) and p.get("name")}
            call = []
            for key_name, param_name in invoice_params.items():
                if key_name == normalize(entity) + "id":
                    value = (f"{entity.lower()}."
                             f"{codegen.sanitize(pk, 'attr')}")
                elif any(token in key_name for token in
                         ("date", "time", "generated", "created")):
                    value = "datetime.datetime.now()"
                elif any(token in key_name for token in
                         ("total", "amount", "price", "value")):
                    value = "total"
                else:
                    continue
                call.append(f"{codegen.sanitize(param_name, 'kw')}={value}")
            lines.append(
                f"self._repos[{invoice_cls!r}].{codegen.sanitize(invoice_create['name'], 'method')}({', '.join(call)})")
    return lines


def _transition_precondition_lines(ctx, service_name, method, entity, status):
    """Guard a transition with a contract's documented source state."""
    contract = contract_for(ctx.get("contracts") or [], service_name,
                            method.get("name"))
    if not isinstance(contract, dict):
        return []
    lines = []
    for precondition in contract.get("preconditions") or []:
        if not isinstance(precondition, dict):
            continue
        if precondition.get("raise_when") != "false":
            continue
        check = str(precondition.get("check") or "")
        match = re.search(
            r"[A-Za-z_]\w*\.([A-Za-z_]\w*)\s*==\s*['\"]([^'\"]+)['\"]",
            check)
        if match is None or normalize(match.group(1)) != normalize(status):
            continue
        error = str(precondition.get("error") or "ValueError")
        if error in ("ValueError", "TypeError", "Exception"):
            raise_line = f"raise {error}({check!r})"
        else:
            raise_line = f"raise errors.{codegen.sanitize(error)}({check!r})"
        lines += [
            f"if not ({entity.lower()}.{status} == {match.group(2)!r}):",
            f"    {raise_line}",
        ]
    return lines


def _service_transition_body(ctx, service_name, method, params):
    """Set a status field for cancel/ship and restore stock on cancel."""
    name = normalize(method.get("name") or "")
    verb = next((word for word in ("cancel", "ship", "close", "reopen",
                                   "approve", "reject", "confirm")
                 if name.startswith(word)), None)
    if verb is None:
        return None
    # Confirming with child lines and stock has its own reservation body; let
    # that run instead of replacing it with a plain status write.
    if verb == "confirm" and _service_confirm_stock_body(
            ctx, service_name, method, params) is not None:
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    read = next((m for m in repo.get("methods") or []
                 if isinstance(m, dict)
                 and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    update = next((m for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and codegen.classify_crud(m.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and (normalize(field.get("name") or "") in ("status", "state")
                        or normalize(field.get("name") or "").endswith("status"))), None)
    if status is None:
        return None
    key = next((p.get("name") for p in method.get("params") or []
                if isinstance(p, dict) and normalize(p.get("name") or "").endswith("id")),
               None)
    if key is None:
        return None
    target = {"cancel": "cancelled", "ship": "shipped", "close": "closed",
              "reopen": "open", "approve": "approved",
              "reject": "rejected", "confirm": "confirmed"}[verb]
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    update_kwargs = [f"{codegen.sanitize(status, 'kw')}={target!r}"]
    stamp = next((field.get("name") for field in model.get("fields") or []
                  if isinstance(field, dict)
                  and normalize(field.get("name") or "")
                  == normalize(target) + "at"), None)
    if stamp:
        update_kwargs.append(
            f"{codegen.sanitize(stamp, 'kw')}=datetime.datetime.now()")
    lines = [
        f"{entity.lower()} = self._repos[{repo_cls!r}].{codegen.sanitize(read['name'], 'method')}({codegen.sanitize(key, 'param')})",
        f"if {entity.lower()} is None:",
        f"    raise {('errors.' + codegen.sanitize(_registered_error(ctx, entity))) if _registered_error(ctx, entity) else 'ValueError'}(f'{entity} not found')",
    ]
    lines.extend(_transition_precondition_lines(
        ctx, service_name, method, entity, status))
    if verb == "cancel":
        child = None
        for candidate in ctx.get("models") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            fields = [field for field in candidate.get("fields") or []
                      if isinstance(field, dict) and field.get("name")]
            parent_fk = next((field for field in fields
                              if isinstance(field.get("foreign_key"), dict)
                              and normalize(field["foreign_key"].get("target_entity") or "")
                              == normalize(entity)), None)
            product_fk = _product_foreign_key(fields)
            quantity = next((field for field in fields
                             if normalize(field.get("name") or "") == "quantity"), None)
            if parent_fk and product_fk and quantity:
                child = (candidate, parent_fk, product_fk, quantity)
                break
        if child is not None:
            child_model, parent_fk, product_fk, quantity_field = child
            child_repo = next((repo for repo in ctx.get("repositories") or []
                               if isinstance(repo, dict)
                               and normalize(repo.get("entity") or "")
                               == normalize(child_model["name"])), None)
            product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
                if isinstance(product_fk.get("foreign_key"), dict) else None
            product_repo = next((repo for repo in ctx.get("repositories") or []
                                 if isinstance(repo, dict)
                                 and normalize(repo.get("entity") or "")
                                 == normalize(product_name or "")), None)
            product_model = model_of(ctx, product_name)
            if child_repo and product_repo and product_model:
                stock = next((field.get("name")
                              for field in product_model.get("fields") or []
                              if isinstance(field, dict)
                              and "stock" in normalize(field.get("name") or "")), None)
                product_pk = _declared_primary_key(ctx, product_name)
                product_read = next(
                    (m for m in product_repo.get("methods") or []
                     if isinstance(m, dict)
                     and normalize(m.get("name") or "") in
                     ("readone", "getbyid", "findbyid", "readbyid")), None) \
                    or next((m for m in product_repo.get("methods") or []
                             if isinstance(m, dict)
                             and codegen.classify_crud(m.get("name") or "") ==
                             "read_one"
                             and "stock" not in normalize(m.get("name") or "")),
                            None)
                product_update = next((m for m in product_repo.get("methods") or []
                                       if isinstance(m, dict)
                                       and codegen.classify_crud(m.get("name") or "") == "update"), None)
                list_method = next((m for m in child_repo.get("methods") or []
                                    if isinstance(m, dict)
                                    and ("by" + normalize(entity) + "id")
                                    in normalize(m.get("name") or "")), None) \
                    or next((m for m in child_repo.get("methods") or []
                             if isinstance(m, dict)
                             and codegen.classify_crud(m.get("name") or "") == "read_all"), None)
                if stock and product_pk and product_read and product_update and list_method:
                    child_cls = codegen.sanitize(
                        child_repo.get("interface_name") or child_model["name"],
                        "Repository")
                    product_cls = codegen.sanitize(
                        product_repo.get("interface_name") or product_name,
                        "Repository")
                    list_params = [p.get("name") for p in list_method.get("params") or []
                                   if isinstance(p, dict) and p.get("name")]
                    call = (f"self._repos[{child_cls!r}]."
                            f"{codegen.sanitize(list_method['name'], 'method')}("
                            f"{codegen.sanitize(list_params[0], 'param')}={codegen.sanitize(key, 'param')})"
                            if list_params else
                            f"self._repos[{child_cls!r}]."
                            f"{codegen.sanitize(list_method['name'], 'method')}()")
                    lines += [
                        f"for line in {call}:",
                        f"    product = self._repos[{product_cls!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=line.{codegen.sanitize(product_fk['name'], 'attr')})",
                        "    if product is None:",
                        "        continue",
                        f"    self._repos[{product_cls!r}].{codegen.sanitize(product_update['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=product.{codegen.sanitize(product_pk, 'attr')}, {codegen.sanitize(stock, 'kw')}=product.{codegen.sanitize(stock, 'attr')} + line.{codegen.sanitize(quantity_field['name'], 'attr')})",
                    ]
    lines.append(
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={entity.lower()}.{codegen.sanitize(pk, 'attr')}, {', '.join(update_kwargs)})")
    return lines


def _service_place_order_body(ctx, method, params, returns):
    """Mechanical order placement: validate, create parent/lines, decrement stock.

    This is the recurring shape of `place_order(customer_id, order_items)`.
    Every name below comes from the extracted model/repository graph; if a
    required relation or stock field is absent, the method stays a stub.
    """
    return_text = method.get("return_type") or returns or ""
    if "place" not in normalize(method.get("name") or "") \
            or "order" not in normalize(str(return_text)):
        return None
    entity_names = ctx.get("entity_names") or []
    order = next((name for name in entity_names
                  if normalize(name) in normalize(str(return_text))), None)
    if order is None:
        return None
    order_model = model_of(ctx, order)
    order_pk = _declared_primary_key(ctx, order)
    order_repo = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "") == normalize(order)), None)
    if order_model is None or order_repo is None or order_pk is None:
        return None
    create_order = next((m for m in order_repo.get("methods") or []
                         if isinstance(m, dict)
                         and normalize(m.get("name") or "") == "create"), None)
    if create_order is None:
        return None
    customer = next((name for name in entity_names
                     if any(normalize(p.get("name") or "") == normalize(name) + "id"
                            or normalize(p.get("name") or "") == normalize(name)
                            for p in method.get("params") or []
                            if isinstance(p, dict))), None)
    if customer is None:
        return None
    customer_repo = next((repo for repo in ctx.get("repositories") or []
                          if isinstance(repo, dict)
                          and normalize(repo.get("entity") or "") == normalize(customer)), None)
    if customer_repo is None:
        return None
    customer_read = next((m for m in customer_repo.get("methods") or []
                          if isinstance(m, dict)
                          and normalize(m.get("name") or "") == "readone"), None)
    if customer_read is None:
        return None
    line_model = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [f for f in candidate.get("fields") or [] if isinstance(f, dict)]
        if any(isinstance(f.get("foreign_key"), dict)
               and normalize(f["foreign_key"].get("target_entity") or "") == normalize(order)
               for f in fields) and _product_foreign_key(fields) is not None \
                and any(normalize(f.get("name") or "") == "quantity" for f in fields):
            line_model = candidate
            break
    if line_model is None:
        return None
    line_pk = _declared_primary_key(ctx, line_model["name"])
    line_repo = next((repo for repo in ctx.get("repositories") or []
                      if isinstance(repo, dict)
                      and normalize(repo.get("entity") or "") == normalize(line_model["name"])), None)
    if line_repo is None or line_pk is None:
        return None
    create_line = next((m for m in line_repo.get("methods") or []
                        if isinstance(m, dict)
                        and normalize(m.get("name") or "") == "create"), None)
    if create_line is None:
        return None
    product_fk = _product_foreign_key(line_model.get("fields") or [])
    product_name = None
    if product_fk and isinstance(product_fk.get("foreign_key"), dict):
        product_name = product_fk["foreign_key"].get("target_entity")
    if product_name is None:
        return None
    product_model = model_of(ctx, product_name)
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "") == normalize(product_name)), None)
    product_pk = _declared_primary_key(ctx, product_name)
    if product_model is None or product_repo is None or product_pk is None:
        return None
    stock = next((name for name, field in fields_of(ctx, product_name)
                  if isinstance(field, dict) and "stock" in normalize(name)), None)
    if stock is None:
        return None
    product_read = next((m for m in product_repo.get("methods") or []
                         if isinstance(m, dict)
                         and normalize(m.get("name") or "") == "readone"), None)
    product_update = next((m for m in product_repo.get("methods") or []
                           if isinstance(m, dict)
                           and normalize(m.get("name") or "") == "update"), None)
    if product_read is None or product_update is None:
        return None
    customer_param = next((p.get("name") for p in method.get("params") or []
                           if isinstance(p, dict)
                           and (normalize(p.get("name") or "") == normalize(customer) + "id"
                                or normalize(p.get("name") or "") == normalize(customer))), None)
    items_param = next((p.get("name") for p in method.get("params") or []
                        if isinstance(p, dict)
                        and "item" in normalize(p.get("name") or "")), None)
    if customer_param is None or items_param is None:
        return None
    customer_read_params = [p.get("name") for p in customer_read.get("params") or []
                            if isinstance(p, dict) and p.get("name")]
    if not customer_read_params:
        return None
    order_create_params = {p.get("name") for p in create_order.get("params") or []
                           if isinstance(p, dict) and p.get("name")}
    line_create_params = {p.get("name") for p in create_line.get("params") or []
                          if isinstance(p, dict) and p.get("name")}
    product_read_params = [p.get("name") for p in product_read.get("params") or []
                           if isinstance(p, dict) and p.get("name")]
    product_update_params = {p.get("name") for p in product_update.get("params") or []
                             if isinstance(p, dict) and p.get("name")}
    if not product_read_params:
        return None
    customer_error = _registered_error(ctx, customer) or "CustomerNotFoundError"
    product_error = _registered_error(ctx, product_name) or "ProductNotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and ("stock" in normalize(error.get("name") or "")
                             or "insufficient" in normalize(error.get("name") or ""))),
                       "InsufficientStockError")
    order_call = [
        f"{codegen.sanitize(k, 'kw')}={codegen.sanitize(customer_param, 'param')}"
        for k in order_create_params if normalize(k) == normalize(customer) + "id"]
    if any(normalize(k) in ("orderdate", "createdat", "date") for k in order_create_params):
        date_key = next(k for k in order_create_params
                        if normalize(k) in ("orderdate", "createdat", "date"))
        order_call.append(f"{codegen.sanitize(date_key, 'kw')}=datetime.datetime.now()")
    lines = [
        f"{codegen.sanitize(customer_param, 'param')} = {codegen.sanitize(customer_param, 'param')}",
        f"{codegen.sanitize(customer, 'customer')} = self._repos[{codegen.sanitize(customer_repo.get('interface_name') or customer, 'Repository')!r}].{codegen.sanitize(customer_read['name'], 'method')}({codegen.sanitize(customer_read_params[0], 'param')}={codegen.sanitize(customer_param, 'param')})",
        f"if {codegen.sanitize(customer, 'customer')} is None:",
        f"    raise errors.{codegen.sanitize(customer_error)}",
        f"items = {codegen.sanitize(items_param, 'param')} or []",
        "for item in items:",
        f"    product_id = item.get({product_fk['name']!r})",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_read_params[0], 'param')}=product_id)",
        f"    if product is None:",
        f"        raise errors.{codegen.sanitize(product_error)}",
        f"    if product.{stock} is None or product.{stock} < quantity:",
        f"        raise errors.{codegen.sanitize(stock_error)}",
        f"order = self._repos[{codegen.sanitize(order_repo.get('interface_name') or order, 'Repository')!r}].{codegen.sanitize(create_order['name'], 'method')}({', '.join(order_call)})",
        "for item in items:",
        f"    product_id = item.get({product_fk['name']!r})",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    self._repos[{codegen.sanitize(line_repo.get('interface_name') or line_model['name'], 'Repository')!r}].{codegen.sanitize(create_line['name'], 'method')}(" + ", ".join(
            f"{codegen.sanitize(k, 'kw')}=" + (
                f"order.{codegen.sanitize(order_pk, 'param')}"
                if normalize(k) == normalize(order) + "id"
                else "product_id" if normalize(k) == normalize(product_fk["name"])
                else "quantity")
            for k in line_create_params
            if normalize(k) in (normalize(order) + "id", normalize(product_fk["name"]), "quantity")) + ")",
        f"    product = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_read_params[0], 'param')}=product_id)",
        f"    self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_update['name'], 'method')}(" + ", ".join(
            [f"{codegen.sanitize(k, 'kw')}=product_id" for k in product_update_params if normalize(k) == normalize(product_pk)] + [f"{codegen.sanitize(stock, 'kw')}=product.{stock} - quantity"] ) + ")",
        "return order",
    ]
    # Remove a leading no-op assignment for readability.
    if lines and lines[0].count(" = ") == 1 and lines[0].split(" = ")[0] == lines[0].split(" = ")[1]:
        lines = lines[1:]
    return lines


def _service_aggregate_body(ctx, service_name, method, plan):
    """A service-level aggregate from an extraction-side plan."""
    entity = plan.get("entity")
    slots = plan.get("slots") or {}
    repo = next((item for item in ctx["repositories"]
                 if item.get("entity") == entity), None)
    if repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity,
                               "Repository")
    read_all = next((item for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    target = slots.get("target_field")
    date_field = slots.get("date_field")
    fk_field = slots.get("fk_field")
    if not target or not date_field:
        return None
    params = [p.get("name") for p in method.get("params") or []
              if isinstance(p, dict) and p.get("name")]
    fk_param = fk_field if fk_field in params else None
    start = next((p for p in params if "start" in p.lower()
                  or p.lower().startswith("from")), None)
    end = next((p for p in params if "end" in p.lower()
                or p.lower().startswith("to")), None)
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all['name'], 'method')}()",
        "total = 0",
        "by_key = {}",
        "for record in records:",
    ]
    indent = "    "
    if fk_param:
        lines += [f"{indent}if {fk_param} is not None and "
                  f"record.{fk_field} != {fk_param}:",
                  f"{indent}    continue"]
    if start:
        lines += [f"{indent}when = str(record.{date_field} or '')[:10]",
                  f"{indent}if {start} is not None and when < str({start})[:10]:",
                  f"{indent}    continue"]
    if end:
        lines += [f"{indent}when = str(record.{date_field} or '')[:10]",
                  f"{indent}if {end} is not None and when > str({end})[:10]:",
                  f"{indent}    continue"]
    lines += [f"{indent}value = record.{target} or 0",
              f"{indent}total += value",
              f"{indent}key = record.{fk_field}" if fk_field else f"{indent}key = None",
              f"{indent}by_key[key] = by_key.get(key, 0) + value"]
    returns = normalize(method.get("return_type") or "")
    if "dict" in returns or "mapping" in returns:
        lines.append("return {'total_spending': total, 'category_spending': by_key}")
    elif "list" in returns:
        return None
    else:
        lines.append("return total")
    return lines


def emit_services(ctx, repo_index, stats):
    """Service classes: same-name delegation or documented stubs."""
    port_names = {normalize(r.get("interface_name") or "") for r in ctx["repositories"]}
    date_filters = _service_filter_uses_dates(ctx, port_names)
    lines = ['"""Services. A method with the same name as a repository method delegates',
             "to it; anything else raises NotImplementedError with its work order.",
             '"""',
             "",
             "from typing import Any, Dict, List, Optional, Tuple, Union",
             "",
             "import calendar",
             "import csv",
             "import datetime",
             "import json",
             "",
             "import models",
             "import errors",
             "from store import match_criterion",
             "",
             "",
             "def _holds(actual, operator, expected):",
             '    """Twin of `store._holds`: the operators filter composition reuses."""',
             '    if operator == "eq":',
             "        return actual == expected",
             '    if operator == "ge":',
             "        return actual is not None and actual >= expected",
             '    if operator == "le":',
             "        return actual is not None and actual <= expected",
             '    if operator == "gt":',
             "        return actual is not None and actual > expected",
             '    if operator == "lt":',
             "        return actual is not None and actual < expected",
             '    raise ValueError(f"unknown operator {operator!r}")',
             ""]
    lines += ["",
              "def _as_date(value):",
              '    """Accept an ISO string or a date object; return a date or None."""',
              "    if value is None or isinstance(value, datetime.date):",
              "        return value",
              "    return datetime.date.fromisoformat(str(value))",
              ""]
    if date_filters:
        lines += ["",
                  "def _filter_value(value):",
                  '    """Dates compare as ISO text, the form the store keeps."""',
                  '    return value.isoformat() if hasattr(value, "isoformat") else value',
                  ""]
    emitted = set()
    atomic_extra = {}
    for service in ctx["services"]:
        name = service.get("service_name")
        if normalize(name) in port_names \
                or normalize(name).endswith("repository"):
            # A repository contract is implemented by repositories.py. When
            # persistence is skipped there is no port name to compare, but
            # the `*Repository` suffix still identifies the same layer.
            continue
        cls = codegen.sanitize(name, "Service")
        emitted.add(cls)
        lines += ["", "", f"class {cls}:",
                  "",
                  "    def __init__(self, repos):",
                  "        self._repos = repos",
                  ""]
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, detail = codegen.plan_method(
                method, _match_entry(ctx, name, method["name"]), ctx["entity_names"])
            fname = codegen.sanitize(method["name"], "method")
            declaration, params = _signature(method, ctx["entity_names"])
            returns = _return_of(method, ctx["entity_names"])
            program = (ctx.get("programs") or {}).get(
                (name, method["name"]))
            if isinstance(program, dict):
                program_body = _program_body(ctx, program)
                if program_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              '[reviewed program]"""']
                    lines.extend("        " + line if line else ""
                                 for line in program_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "reviewed program")
                    continue
            # A recognized state verb has a mechanical body. A compiled
            # contract must not replace it with a weaker assignment (the old
            # confirm contract appended `'confirmed'` to the current state).
            transition = _service_transition_body(ctx, name, method, params)
            if transition is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical state transition]"""']
                lines.extend("        " + line if line else ""
                             for line in transition)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "state transition")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            contract = contract_for(
                ctx.get("contracts") or [], name, method["name"])
            compiled, compile_reason = contract_compiler.compile_contract(
                contract, method, ctx)
            if compiled is not None:
                compiled_body = _program_body(ctx, compiled)
                if compiled_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[closed contract: {compile_reason}]"""']
                    lines.extend("        " + line if line else ""
                                 for line in compiled_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "closed-contract", True,
                            compile_reason)
                    continue
            validate_collection = _service_validate_collection_body(
                ctx, name, method, params, returns)
            if validate_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical collection validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "collection validation")
                continue
            return_book = _service_return_book_body(
                ctx, name, method, params, returns)
            if return_book is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical return]"""']
                lines.extend("        " + line if line else ""
                             for line in return_book)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "return book")
                continue
            capacity_guard = _service_capacity_guard_body(
                ctx, name, method, params, returns)
            if capacity_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical capacity guard]"""']
                lines.extend("        " + line if line else ""
                             for line in capacity_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "capacity guard")
                continue
            notification = _service_notification_body(method, params, returns)
            if notification is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical notification log]"""']
                lines.extend("        " + line if line else ""
                             for line in notification)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "notification log")
                continue
            place_order = _service_place_order_body(ctx, method, params, returns)
            if place_order is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical order placement]"""']
                lines.extend("        " + line if line else "" for line in place_order)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "order placement")
                # Placement writes an order, its lines and product stock;
                # wrap it in the store transaction like a multi-write contract.
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            availability = _service_availability_body(
                ctx, name, method, params, returns)
            if availability is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability check]"""']
                lines.extend("        " + line if line else ""
                             for line in availability)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability check")
                continue
            validate_borrow = _service_validate_borrow_body(
                ctx, name, method, params, returns)
            if validate_borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow validation")
                continue
            stock_collection = _service_stock_collection_body(
                ctx, name, method, params, returns)
            if stock_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock update]"""']
                lines.extend("        " + line if line else ""
                             for line in stock_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock update")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            borrow = _service_borrow_body(ctx, name, method, params, returns)
            if borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow + availability]"""']
                lines.extend("        " + line if line else "" for line in borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            validate_stock = _service_validate_stock_body(
                ctx, name, method, params, returns)
            if validate_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock validation")
                continue
            confirm_stock = _service_confirm_stock_body(
                ctx, name, method, params)
            if confirm_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical confirm + stock reservation]"""']
                lines.extend("        " + line if line else ""
                             for line in confirm_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "confirm stock reservation")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            wrapper = _service_crud_wrapper(
                ctx, name, method, params, returns)
            if wrapper is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CRUD wrapper]"""']
                lines.extend("        " + line if line else "" for line in wrapper)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mechanical CRUD wrapper")
                continue
            count_report = _service_count_report_body(
                ctx, method, params, returns)
            if count_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count report]"""']
                lines.extend("        " + line if line else "" for line in count_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count report")
                continue
            stock_report = _service_stock_report_body(
                ctx, method, params, returns)
            if stock_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock report]"""']
                lines.extend("        " + line if line else "" for line in stock_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock report")
                continue
            plan = (ctx.get("method_plans") or {}).get((name, method["name"]))
            if plan and plan.get("strategy") == "mechanical" \
                    and str(plan.get("pattern") or "").startswith("AGGREGATE"):
                body = _service_aggregate_body(ctx, name, method, plan)
                if body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[{plan.get("pattern")} via extraction plan]"""']
                    lines.extend("        " + line if line else "" for line in body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "mechanical", True,
                            f"plan:{plan.get('pattern')}")
                    continue
            low_stock_body = _service_low_stock_body(
                ctx, method, params, returns, name)
            if low_stock_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical low-stock filter]"""']
                lines.extend("        " + line if line else ""
                             for line in low_stock_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "low-stock filter")
                continue
            stock_value = _service_stock_value_body(ctx, method, params, returns)
            if stock_value is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the stock-value aggregate]"""']
                lines.extend("        " + line if line else "" for line in stock_value)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock value delegation")
                continue
            mapping_update = _service_mapping_update_body(
                ctx, name, method, params)
            if mapping_update is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the mapping to the repository update]"""']
                lines.extend("        " + line if line else "" for line in mapping_update)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mapping update")
                continue
            export_csv = _service_export_csv_body(ctx, name, method, params, returns)
            if export_csv is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CSV export]"""']
                lines.extend("        " + line if line else "" for line in export_csv)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "csv export")
                continue
            export_json = _service_export_json_body(
                ctx, name, method, params, returns)
            if export_json is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical JSON export]"""']
                lines.extend("        " + line if line else ""
                             for line in export_json)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "json export")
                continue
            recurring = _service_detect_recurring_body(
                ctx, name, method, params, returns)
            if recurring is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical recurring detection]"""']
                lines.extend("        " + line if line else "" for line in recurring)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "recurring detection")
                continue
            overdue = _service_overdue_body(ctx, method, params, returns)
            if overdue is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical overdue read]"""']
                lines.extend("        " + line if line else "" for line in overdue)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "overdue read")
                continue
            count_all = _service_count_all_body(ctx, name, method, params)
            if count_all is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count]"""']
                lines.extend("        " + line if line else ""
                             for line in count_all)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count all")
                continue
            borrow_status = _service_borrow_status_body(
                ctx, name, method, params)
            if borrow_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow status]"""']
                lines.extend("        " + line if line else ""
                             for line in borrow_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow status")
                continue
            update_status = _service_update_status_body(
                ctx, name, method, params)
            if update_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical status update]"""']
                lines.extend("        " + line if line else ""
                             for line in update_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "status update")
                continue
            available_list = _service_available_list_body(
                ctx, method, params, returns)
            if available_list is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability list]"""']
                lines.extend("        " + line if line else ""
                             for line in available_list)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability list")
                continue
            search_delegate = _service_search_delegate_body(
                ctx, method, params, returns)
            if search_delegate is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the repository search]"""']
                lines.extend("        " + line if line else "" for line in search_delegate)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "search delegation")
                continue
            search_multi = _service_search_multi_body(
                ctx, method, params, returns)
            if search_multi is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical multi-filter search]"""']
                lines.extend("        " + line if line else ""
                             for line in search_multi)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "multi-filter search")
                continue
            plain_filter = _service_plain_list_filter_body(
                ctx, method, params, returns)
            if plain_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the list filter to read_all]"""']
                lines.extend("        " + line if line else "" for line in plain_filter)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "plain list filter")
                continue
            negative_stock = _service_negative_stock_body(
                ctx, name, method, params, returns)
            if negative_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical non-negative stock guard]"""']
                lines.extend("        " + line if line else "" for line in negative_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "negative stock guard")
                continue
            price_guard = _service_price_guard_body(
                ctx, name, method, params, returns)
            if price_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical price comparison guard]"""']
                lines.extend("        " + line if line else "" for line in price_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "price guard")
                continue
            utilization = _service_utilization_body(
                ctx, name, method, params, returns)
            if utilization is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical utilization]"""']
                lines.extend("        " + line if line else "" for line in utilization)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "utilization")
                continue
            related_body = _service_related_filter_body(ctx, method, params)
            if related_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[filters through one relation]"""']
                lines.extend("        " + line if line else ""
                             for line in related_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "related filter")
                continue
            assign_capacity = _service_assign_capacity_body(
                ctx, name, method, params, returns)
            if assign_capacity is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical assignment with capacity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_capacity)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign capacity")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            assign_body = _service_assign_body(
                ctx, name, method, params, returns)
            if assign_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[assigns a record to its related entity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign relation")
                continue
            standard_read = _service_standard_read_body(
                ctx, method, params, returns)
            if standard_read is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical standard read]"""']
                lines.extend("        " + line if line else ""
                             for line in standard_read)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "standard read")
                continue
            delegate = _service_delegate(ctx, method, repo_index)
            cancel_delegate = _service_cancel_stock_delegate(
                ctx, method, params, delegate)
            if cancel_delegate is not None:
                target_cls, tname = cancel_delegate
                call = ", ".join(ident for _, ident, _ in params)
                prefix = "return " if normalize(returns) not in (
                    "none", "nonetype", "void", "") else ""
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          f'[delegates to {target_cls}.{tname} — cancel/restore]"""',
                          f"        {prefix}self._repos[{target_cls!r}].{tname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        f"delegate-cancel:{target_cls}.{tname}")
                continue
            if delegate is not None and strategy.startswith("crud:"):
                target_cls, _ = delegate
                call = ", ".join(ident for _, ident, _ in params)
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} [delegates to {target_cls}.{fname}]"""',
                          f"        return self._repos[{target_cls!r}].{fname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True, "delegate")
                continue
            if strategy.startswith("crud:"):
                renamed = _rename_target(
                    ctx, method,
                    [normalize(raw) for raw, _, _ in params],
                    normalize(returns))
                if renamed is None and strategy == "crud:read_one":
                    renamed = _read_one_target(
                        ctx, method,
                        [normalize(raw) for raw, _, _ in params],
                        normalize(returns))
                if renamed is not None:
                    target_cls, target_method = renamed
                    tname = codegen.sanitize(target_method["name"], "method")
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — renamed from {fname}]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True, "rename")
                    continue
                if strategy in ("crud:filter", "crud:read_all"):
                    composed = _service_filter_plan(ctx, method, params)
                    if composed is not None:
                        repo_cls, read_all, entity, field_names, field_types = composed
                        try:
                            body = _service_filter_body(
                                fname, declaration, returns, method, repo_cls,
                                read_all, entity, field_names, field_types,
                                params, detail)
                        except _Unmappable as stuck:
                            body = None
                            detail = (f"parameter {stuck.param!r} maps to "
                                      "no field")
                        if body is not None:
                            lines += body
                            stats["implemented"] += 1
                            _record(stats, name, method["name"], strategy, True,
                                    f"compose:{repo_cls}.{read_all}")
                            continue
            record = ctx.get("slots", {}).get((name, method["name"]))
            plan = _service_guard_plan(
                ctx, name, method,
                record.get("slots", {}) if isinstance(record, dict) else {})
            if plan is not None:
                body = _service_guard_body(
                    fname, declaration, returns, method, plan, detail)
                if body is not None:
                    lines += body
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "guard")
                    continue
            if delegate is not None:
                realized = _realized_delegate(ctx, name, method, params,
                                              returns, delegate)
                if realized is not None:
                    target_cls, tname = realized
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — pattern realized by target]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            f"delegate-realized:{target_cls}.{tname}")
                    continue
                where = f" [same-name repo method on {delegate[0]} is {detail}]"
            elif strategy.startswith("crud:"):
                where = " [no same-name repository method to delegate to]"
            else:
                where = f" [{detail}]"
            lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                      f'        """{_docstring(method.get("description"))}{where}"""',
                      "        raise NotImplementedError(",
                      f'            "{cls}.{fname}: {detail}")']
            stats["stubs"] += 1
            stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
            _record(stats, name, method["name"], strategy, False, detail)
    atomic = {holder: list(names) for holder, names in atomic_extra.items()}
    for contract in ctx.get("contracts") or []:
        if not isinstance(contract, dict):
            continue
        writes = (len(contract.get("effects") or [])
                  + len(contract.get("creates") or []))
        holder = codegen.sanitize(contract.get("holder"), "Service")
        method = codegen.sanitize(contract.get("method"), "method")
        if writes > 1 and holder in emitted and method:
            atomic.setdefault(holder, []).append(method)
    if atomic:
        lines += [
            "", "",
            "def _atomic(method):",
            '    """Run a multi-write service method in one store transaction."""',
            "    def wrapper(self, *args, **kwargs):",
            "        store = None",
            "        for repo in self._repos.values():",
            "            store = getattr(repo, '_store', None)",
            "            if store is not None:",
            "                break",
            "        if store is None or not hasattr(store, 'transaction'):",
            "            return method(self, *args, **kwargs)",
            "        with store.transaction():",
            "            return method(self, *args, **kwargs)",
            "    wrapper.__name__ = method.__name__",
            "    wrapper.__doc__ = method.__doc__",
            "    wrapper.__wrapped__ = method",
            "    return wrapper",
        ]
        for holder in sorted(atomic):
            lines += ["", "", f"for _name in {atomic[holder]!r}:"]
            lines += [f"    if hasattr({holder}, _name):"]
            lines += [f"        setattr({holder}, _name, "
                      f"_atomic(getattr({holder}, _name)))"]
    return "\n".join(lines) + "\n"


def _program_expr(value):
    """A reviewed program expression, validated as a Python expression."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        ast.parse(value, mode="eval")
    except SyntaxError:
        return None
    return value


def _program_error(ctx, name):
    """`errors.Name` for a registered error, or `ValueError`."""
    if not isinstance(name, str) or not name:
        return "ValueError"
    registered = {item.get("name") for item in ctx.get("errors") or []
                  if isinstance(item, dict)}
    if name in registered:
        return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _program_call(repo, method, args):
    rendered = ", ".join(_program_expr(arg) or "None" for arg in args or [])
    return f"self._repos[{repo!r}].{codegen.sanitize(method, 'method')}({rendered})"


def _program_steps(ctx, steps, indent=0):
    """Lines for a reviewed declarative service program, or None."""
    pad = " " * indent
    lines = []
    for step in steps or []:
        if not isinstance(step, dict):
            return None
        op = str(step.get("op") or "").strip().lower()
        repo = step.get("repo")
        method = step.get("method")
        if op in ("read", "query", "call", "create", "update"):
            if not isinstance(repo, str) or not isinstance(method, str):
                return None
        if op == "read":
            target = step.get("as")
            expr = _program_expr(step.get("expr")) if step.get("expr") else None
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args) or not isinstance(target, str):
                return None
            call = _program_call(repo, method, args)
            if expr:
                call = f"{expr} if {expr} is not None else {call}"
            lines.append(f"{pad}{target} = {call}")
            error = step.get("error")
            if error:
                message = step.get("message") or f"{target} not found"
                lines.append(f"{pad}if {target} is None:")
                lines.append(f"{pad}    raise {_program_error(ctx, error)}({message!r})")
            continue
        if op == "query":
            target = step.get("as")
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args) or not isinstance(target, str):
                return None
            lines.append(f"{pad}{target} = {_program_call(repo, method, args)}")
            continue
        if op == "check":
            condition = _program_expr(step.get("condition"))
            if condition is None:
                return None
            error = _program_error(ctx, step.get("error"))
            message = step.get("message") or condition
            lines.append(f"{pad}if {condition}:")
            lines.append(f"{pad}    raise {error}({message!r})")
            continue
        if op == "assign":
            name = step.get("name")
            expr = _program_expr(step.get("expr"))
            if not isinstance(name, str) or expr is None:
                return None
            lines.append(f"{pad}{name} = {expr}")
            continue
        if op == "add":
            name = step.get("name")
            expr = _program_expr(step.get("expr"))
            if not isinstance(name, str) or expr is None:
                return None
            lines.append(f"{pad}{name} += {expr}")
            continue
        if op == "for_each":
            collection = _program_expr(step.get("collection"))
            name = step.get("as")
            if collection is None or not isinstance(name, str):
                return None
            nested = _program_steps(ctx, step.get("steps") or [], indent + 4)
            if nested is None:
                return None
            lines.append(f"{pad}for {name} in {collection}:")
            lines.extend(nested or [f"{pad}    pass"])
            continue
        if op == "update":
            args = [_program_expr(arg) for arg in step.get("args") or []]
            fields = step.get("fields") or {}
            if any(arg is None for arg in args) or not isinstance(fields, dict):
                return None
            rendered_fields = []
            for key, value in fields.items():
                expr = _program_expr(value)
                if expr is None:
                    return None
                rendered_fields.append(f"{codegen.sanitize(key, 'kw')}={expr}")
            lines.append(
                f"{pad}{_program_call(repo, method, args)}" if not rendered_fields
                else f"{pad}self._repos[{repo!r}].{codegen.sanitize(method, 'method')}"
                     f"({', '.join([*(_program_expr(arg) for arg in args or []), *rendered_fields])})")
            continue
        if op == "create":
            fields = step.get("fields") or {}
            if not isinstance(fields, dict):
                return None
            rendered = []
            for key, value in fields.items():
                expr = _program_expr(value)
                if expr is None:
                    return None
                rendered.append(f"{codegen.sanitize(key, 'kw')}={expr}")
            lines.append(
                f"{pad}self._repos[{repo!r}].{codegen.sanitize(method, 'method')}"
                f"({', '.join(rendered)})")
            continue
        if op == "call":
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args):
                return None
            lines.append(f"{pad}{_program_call(repo, method, args)}")
            continue
        if op == "return":
            expr = _program_expr(step.get("expr"))
            lines.append(f"{pad}return {expr if expr is not None else 'None'}")
            continue
        if op == "raise":
            error = _program_error(ctx, step.get("error"))
            message = step.get("message") or "refused"
            lines.append(f"{pad}raise {error}({message!r})")
            continue
        return None
    return lines


def _program_body(ctx, program):
    """A body from one reviewed declarative program, with no domain nouns."""
    lines = _program_steps(ctx, program.get("steps") or [])
    if lines is None:
        return None
    # Validate the expressions and generated body as one unit.
    source = "def _body():\n" + "\n".join(
        "    " + line if line.strip() else "" for line in lines)
    try:
        compile(source, "service_program", "exec")
    except SyntaxError:
        return None
    return lines


def _service_low_stock_body(ctx, method, params, returns, service_name=None):
    """A list/report of products below their category's reorder threshold.

    The data model carries the whole rule: the product's stock field, its
    category FK, and the category's threshold field.  The model kept writing
    the `low_only=False` branch as "not None", which returned only low-stock
    products for a false flag; deriving the body from the fields removes that
    whole class of prompt-dependent error.
    """
    name = normalize(method.get("name") or "")
    raw_params = [item[0] if isinstance(item, tuple) else item.get("name")
                  for item in params if item]
    low_param = next((raw for raw in raw_params
                      if "low" in normalize(raw)), None)
    if "low" not in name and low_param is None:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        # A service may type a report as `list[dict]` even though the body is
        # a scan over one entity.  The method name and its description name
        # the entity the same way the prompt does; use that evidence rather
        # than falling back to an unguarded LLM body.
        text = normalize(
            str(method.get("name") or "") + " "
            + str(method.get("description") or ""))
        candidates = [item for item in ctx["entity_names"]
                      if normalize(item) in text]
        # A low-stock sentence mentions both the product and its category.
        # The entity being scanned is the one that owns the stock field.
        stocked = [item for item in candidates
                   if any("stock" in normalize(field_name)
                          for field_name, _field in fields_of(ctx, item))]
        if len(stocked) == 1:
            entity = stocked[0]
        elif len(candidates) == 1:
            entity = candidates[0]
    if entity is None and service_name:
        base = normalize(service_name)
        for suffix in ("service", "repository"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        entity = next((item for item in ctx["entity_names"]
                       if normalize(item) == base), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    stock = next((name for name, field in fields
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    relation = next(((name, field) for name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if stock is None or relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    threshold = next((name for name, field in fields_of(ctx, parent)
                      if isinstance(field, dict)
                      and ("threshold" in normalize(name)
                           or "reorder" in normalize(name))), None)
    if threshold is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(parent)), None)
    if repo is None or parent_repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    parent_cls = codegen.sanitize(
        parent_repo.get("interface_name") or parent, "Repository")
    read_all = next((item["name"] for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    parent_read = next((item["name"] for item in parent_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_all"),
                       None)
    if read_all is None or parent_read is None:
        return None
    category_param = next((raw for raw in raw_params
                           if normalize(raw) == normalize(relation_name)), None)
    repo_params = {item.get("name") for item in
                   (next(method for method in repo.get("methods") or []
                         if isinstance(method, dict)
                         and method.get("name") == read_all).get("params") or [])
                   if isinstance(item, dict)}
    category_arg = (f"{codegen.sanitize(category_param, 'param')}="
                    f"{codegen.sanitize(category_param, 'param')}"
                    if category_param and relation_name in repo_params else "")
    base = f"self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}({category_arg})"
    parent_pk = primary_key_of(ctx, parent)
    product_fk = codegen.sanitize(relation_name, "attr")
    stock_attr = codegen.sanitize(stock, "attr")
    threshold_attr = codegen.sanitize(threshold, "attr")
    parent_pk_attr = codegen.sanitize(parent_pk, "attr")
    lines = [f"products = {base}"]
    if low_param is not None:
        low = codegen.sanitize(low_param, "param")
        lines.append(f"if {low} is not True:")
        lines.append("    return products")
    lines += [
        f"categories = self._repos[{parent_cls!r}].{codegen.sanitize(parent_read, 'method')}()",
        f"thresholds = {{row.{parent_pk_attr}: row.{threshold_attr} for row in categories}}",
        "result = []",
        "for product in products:",
        f"    if product.{product_fk} is None:",
        "        continue",
        f"    threshold = thresholds.get(product.{product_fk})",
        "    if threshold is not None and product." + f"{stock_attr} < threshold:",
        "        result.append(product)",
        "return result",
    ]
    return lines


def _service_count_report_body(ctx, method, params, returns):
    """A `{status: count}` report over one entity field."""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    if "dict" not in words or "list" in words or params:
        return None
    name_tokens = _tokens_for_report(method.get("name") or "")
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in name_tokens), None)
    if entity is None:
        return None
    fields = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    field = next((fields[token] for token in name_tokens if token in fields), None)
    if field is None:
        return None
    values = _field_vocabulary(ctx, entity, field)
    if not values:
        match = re.search(r"status(?:es)?\s*:\s*(.+)",
                          method.get("description") or "", re.IGNORECASE)
        if match:
            values = [value.strip(" `'\"") for value in re.split(
                r",|\bor\b", match.group(1)) if value.strip(" `'\"")]
    if not values:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item["name"] for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    attr = codegen.sanitize(field, "attr")
    var = codegen.sanitize(entity.lower(), "row")
    return [
        f"counts = {{{', '.join(repr(value) + ': 0' for value in values)}}}",
        f"for {var} in self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}():",
        f"    key = {var}.{attr}",
        "    if key in counts:",
        "        counts[key] += 1",
        "return counts",
    ]


def _tokens_for_report(name):
    return [token for token in re.split(r"[_-]+", str(name or "").lower()) if token]


def _service_stock_report_body(ctx, method, params, returns):
    """A list of product rows carrying their category name."""
    name = normalize(method.get("name") or "")
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    if params or "list" not in words or "stock" not in name or "report" not in name:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                        if isinstance(field, dict)
                        and normalize(field_name) == "name"), None)
    if parent_name is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(parent)), None)
    read_all = next((item["name"] for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    parent_read = next((item["name"] for item in (parent_repo or {}).get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_all"),
                       None)
    if repo is None or parent_repo is None or read_all is None or parent_read is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    parent_cls = codegen.sanitize(
        parent_repo.get("interface_name") or parent, "Repository")
    parent_pk = codegen.sanitize(primary_key_of(ctx, parent), "attr")
    rows = {}
    for field_name, _field in fields:
        rows[field_name] = f"'{field_name}': {codegen.sanitize(entity.lower(), 'row')}.{codegen.sanitize(field_name, 'attr')}"
    rows[f"{normalize(parent)}_name"] = (
        f"'{normalize(parent)}_name': names.get("
        f"{codegen.sanitize(entity.lower(), 'row')}.{codegen.sanitize(relation_name, 'attr')})")
    var = codegen.sanitize(entity.lower(), "row")
    return [
        f"rows = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        f"parents = self._repos[{parent_cls!r}].{codegen.sanitize(parent_read, 'method')}()",
        f"names = {{row.{parent_pk}: row.{codegen.sanitize(parent_name, 'attr')} for row in parents}}",
        "result = []",
        f"for {var} in rows:",
        "    result.append({" + ", ".join(rows.values()) + "})",
        "return result",
    ]


def _service_related_filter_body(ctx, method, params):
    """Filter a list through one intermediate relation (Invoice -> Order -> Customer).

    A service method such as `search_invoices_by_customer(customer_id)` has no
    direct FK from Invoice to Customer; the path is one hop through Order.
    The model graph is the authority, so this emits a read-all plus an id set
    instead of inventing a field or delegating to a wrong repository.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith(("search", "find", "list", "get")):
        return None
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return None
    target = next((entity for entity in ctx["entity_names"]
                   if normalize(entity) in normalize(returns)), None)
    if target is None or len(params) != 1:
        return None
    raw = params[0][0] if isinstance(params[0], tuple) else params[0].get("name")
    if not isinstance(raw, str) or not raw.endswith("_id"):
        return None
    related = next((entity for entity in ctx["entity_names"]
                    if normalize(entity) == normalize(raw[:-3])), None)
    if related is None or normalize(target) == normalize(related):
        return None
    target_model = model_of(ctx, target)
    if target_model is None:
        return None
    target_fks = [field for field in target_model.get("fields") or []
                  if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict)]
    if any(normalize(field["foreign_key"].get("target_entity")) == normalize(related)
           for field in target_fks):
        return None  # the normal filter planner handles a direct FK
    for field in target_fks:
        middle = field["foreign_key"].get("target_entity")
        middle_model = model_of(ctx, middle)
        if middle_model is None:
            continue
        middle_related = next(
            (item["name"] for item in middle_model.get("fields") or []
             if isinstance(item, dict) and isinstance(item.get("foreign_key"), dict)
             and normalize(item["foreign_key"].get("target_entity")) == normalize(related)),
            None)
        if middle_related is None:
            continue
        target_repo = next((item for item in ctx["repositories"]
                            if normalize(item.get("entity")) == normalize(target)), None)
        middle_repo = next((item for item in ctx["repositories"]
                            if normalize(item.get("entity")) == normalize(middle)), None)
        if target_repo is None or middle_repo is None:
            continue
        t_cls = target_repo.get("interface_name") or f"{target}Repository"
        m_cls = middle_repo.get("interface_name") or f"{middle}Repository"
        t_read = next((item["name"] for item in target_repo.get("methods") or []
                       if isinstance(item, dict) and normalize(item.get("name") or "") == "readall"), None)
        m_read = next((item["name"] for item in middle_repo.get("methods") or []
                       if isinstance(item, dict) and normalize(item.get("name") or "") == "readall"), None)
        if not t_read or not m_read:
            continue
        param = codegen.sanitize(raw, "param")
        return [
            f"middle = [row for row in self._repos[{m_cls!r}].{codegen.sanitize(m_read, 'method')}() if row.{codegen.sanitize(middle_related, 'attr')} == {param}]",
            "middle_ids = {row." + codegen.sanitize(primary_key_of(ctx, middle), 'attr') + " for row in middle}",
            f"return [row for row in self._repos[{t_cls!r}].{codegen.sanitize(t_read, 'method')}() if row.{codegen.sanitize(field['name'], 'attr')} in middle_ids]",
        ]
    return None


def _param_for_entity(raw_params, entity):
    """The parameter whose tokens name the entity, when exactly one does."""
    tokens = set(_name_tokens(entity))
    matches = []
    for raw in raw_params:
        if not isinstance(raw, str):
            continue
        overlap = tokens & set(_name_tokens(raw))
        if overlap:
            matches.append((len(overlap), raw))
    if not matches:
        return None
    matches.sort(key=lambda item: -item[0])
    if len(matches) > 1 and matches[1][0] == matches[0][0]:
        return None
    return matches[0][1]


def _service_assign_capacity_body(ctx, service_name, method, params, returns):
    """Assign a source row to a capacity-limited target through a join model.

    The GUI prompt's WineStorageAssignment is a join model with one foreign key
    to each side; the service operation checks the target's capacity and then
    creates the assignment. This is the join-model twin of the FK-move
    `assign_<entity>_to_<target>` body.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("assign") or len(params) != 2:
        return None
    param_names = [normalize(raw) for raw, _ident, _kind in params]
    source = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) and normalize(item) in param_names[0]), None)
    target = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) and normalize(item) in param_names[1]), None)
    if source is None or target is None or source == target:
        return None
    association = None
    for model in ctx.get("models") or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fks = [field for field in model.get("fields") or []
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)]
        targets = {normalize(field["foreign_key"].get("target_entity") or "")
                   for field in fks}
        if normalize(source) in targets and normalize(target) in targets:
            association = model
            break
    if association is None:
        return None
    target_model = model_of(ctx, target)
    if target_model is None:
        return None
    capacity = next((field.get("name") for field in target_model.get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    association_repo = next((repo for repo in ctx.get("repositories") or []
                             if normalize(repo.get("entity") or "")
                             == normalize(association["name"])), None)
    if capacity is None or association_repo is None:
        return None
    create = next((method_item for method_item in association_repo.get("methods") or []
                   if isinstance(method_item, dict)
                   and codegen.classify_crud(method_item.get("name") or "") == "create"),
                  None)
    read_all = next((method_item for method_item in association_repo.get("methods") or []
                     if isinstance(method_item, dict)
                     and codegen.classify_crud(method_item.get("name") or "") == "read_all"),
                    None)
    if create is None or read_all is None:
        return None
    target_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(target)),
                       None)
    target_read = next((item.get("name") for item in (target_repo or {}).get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_one"),
                       None)
    if target_repo is None or target_read is None:
        return None
    association_cls = codegen.sanitize(
        association_repo.get("interface_name") or association["name"], "Repository")
    target_cls = codegen.sanitize(
        target_repo.get("interface_name") or target, "Repository")
    target_fk = next((field.get("name") for field in association.get("fields") or []
                      if isinstance(field, dict)
                      and isinstance(field.get("foreign_key"), dict)
                      and normalize(field["foreign_key"].get("target_entity") or "")
                      == normalize(target)), None)
    source_fk = next((field.get("name") for field in association.get("fields") or []
                      if isinstance(field, dict)
                      and isinstance(field.get("foreign_key"), dict)
                      and normalize(field["foreign_key"].get("target_entity") or "")
                      == normalize(source)), None)
    if target_fk is None or source_fk is None:
        return None
    target_ident = params[1][1]
    source_ident = params[0][1]
    read_params = [item.get("name") for item in read_all.get("params") or []
                   if isinstance(item, dict) and item.get("name")]
    list_call = (f"self._repos[{association_cls!r}].{read_all['name']}"
                 f"({codegen.sanitize(read_params[0], 'param')}={target_ident})"
                 if read_params else
                 f"self._repos[{association_cls!r}].{read_all['name']}()")
    error = next((error_item.get("name") for error_item in ctx.get("errors") or []
                  if isinstance(error_item, dict)
                  and ("capacity" in normalize(error_item.get("name") or "")
                       or "overcapacity" in normalize(error_item.get("name") or ""))),
                 "ValueError")
    lines = [
        f"location = self._repos[{target_cls!r}].{target_read}({target_ident})",
        "if location is None:",
        f"    raise errors.{codegen.sanitize(error)}",
        f"used = len({list_call})",
        f"if used >= getattr(location, {codegen.sanitize(capacity, 'attr')!r}, 0):",
        f"    raise errors.{codegen.sanitize(error)}",
        f"self._repos[{association_cls!r}].{create['name']}("
        f"{codegen.sanitize(source_fk, 'kw')}={source_ident}, "
        f"{codegen.sanitize(target_fk, 'kw')}={target_ident})",
        "return True" if normalize(returns) in ("bool", "boolean") else "return None",
    ]
    return lines


def _service_assign_body(ctx, service_name, method, params, returns):
    """A `assign_<entity>_to_<target>` service method that moves a record.

    The GUI prompt's wine-to-storage-location operation is a foreign-key move
    with no domain-specific arithmetic.  The source repository supplies the
    read and update; the target id is the second parameter.  Repository update
    guards (capacity) still run underneath.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("assign"):
        return None
    if len(params) < 2:
        return None
    raw_params = [item[0] if isinstance(item, tuple) else item.get("name")
                  for item in params if item]
    source = target = None
    for raw in raw_params:
        if not isinstance(raw, str):
            continue
        token = normalize(raw[:-3] if raw.endswith("_id") else raw)
        entity = next((item for item in ctx["entity_names"]
                       if normalize(item) == token
                       or token in normalize(item)), None)
        if entity is not None and source is None:
            source = entity
        elif entity is not None and target is None and entity != source:
            target = entity
    if source is None or target is None:
        return None
    source_model = model_of(ctx, source)
    if source_model is None:
        return None
    fk = next((field_name for field_name, field in fields_of(ctx, source)
               if isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity"))
               == normalize(target)), None)
    if fk is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(source)), None)
    if repo is None:
        return None
    repo_cls = repo.get("interface_name") or f"{source}Repository"
    read = next((m["name"] for m in repo.get("methods") or []
                 if isinstance(m, dict)
                 and normalize(m.get("name") or "").startswith("readone")), None)
    update = next((m["name"] for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and normalize(m.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    target_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(target)),
                       None)
    if target_repo is None:
        return None
    target_cls = target_repo.get("interface_name") or f"{target}Repository"
    target_read = next((m["name"] for m in target_repo.get("methods") or []
                        if isinstance(m, dict)
                        and normalize(m.get("name") or "").startswith("readone")),
                       None)
    if target_read is None:
        return None
    source_param = _param_for_entity(raw_params, source)
    target_param = _param_for_entity(raw_params, target)
    if source_param is None or target_param is None:
        return None
    not_found = next((f"errors.{codegen.sanitize(item['name'])}"
                      for item in ctx.get("errors") or []
                      if isinstance(item, dict) and isinstance(item.get("name"), str)
                      and normalize(source) in normalize(item["name"])
                      and "notfound" in normalize(item["name"])), None)
    target_not_found = next((f"errors.{codegen.sanitize(item['name'])}"
                             for item in ctx.get("errors") or []
                             if isinstance(item, dict) and isinstance(item.get("name"), str)
                             and normalize(target) in normalize(item["name"])
                             and "notfound" in normalize(item["name"])), None)
    pk = primary_key_of(ctx, source)
    source_ident = codegen.sanitize(source_param, "param")
    target_ident = codegen.sanitize(target_param, "param")
    lines = [
        f"if {target_ident} is None:",
        f"    raise {target_not_found or 'ValueError'}("
        f"{target_param + ' is required'!r})",
        f"self._repos[{target_cls!r}].{codegen.sanitize(target_read, 'method')}"
        f"({target_ident})",
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read, 'method')}"
        f"({source_ident})",
        "if record is None:",
        f"    raise {not_found or 'LookupError'}(f\"{source} not found\")",
        f"record.{codegen.sanitize(fk, 'attr')} = {target_ident}",
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update, 'method')}"
        f"(record.{codegen.sanitize(pk, 'attr')}, "
        f"{codegen.sanitize(fk, 'kw')}={target_ident})",
    ]
    declared = str(method.get("return_type") or "").strip().lower()
    if "bool" in declared:
        lines.append("return True")
    elif "none" not in declared:
        lines.append("return record")
    return lines


def _service_filter_body(fname, declaration, returns, method, repo_cls,
                         read_all, entity, field_names, field_types, params,
                         detail):
    """A service filter over the entity's read-all, with kernel criteria.

    The criteria are the kernel's own field matching (`match_param`),
    resolved at generation time — the body filters exactly as the
    repository would, and a parameter no field satisfies refuses
    (`_Unmappable`) instead of emitting a body that raises when called.
    A date criterion compares the dataclass's date with a CLI string, so
    both sides go through `_filter_value`, the module's ISO normaliser.
    """
    lines = [
        "",
        f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
        f'        """{_docstring(method.get("description"))} '
        f'[composes {repo_cls}.{read_all} over {detail}]"""',
        f"        records = self._repos[{repo_cls!r}].{read_all}()",
        "        criteria = []",
    ]
    date_criteria = False
    for raw, ident, _ in params:
        matched = codegen.match_param(field_names, raw)
        if matched is None:
            raise _Unmappable(raw)
        if _is_date_type(field_types.get(matched[0])):
            date_criteria = True
        lines.append(f"        if {ident} is not None:")
        lines.append(f"            criteria.append(({matched[0]!r}, "
                     f"{matched[1]!r}, {ident}))")
    lines += [
        "        out = []",
        "        for record in records:",
        "            row = record if isinstance(record, dict) else vars(record)",
    ]
    if date_criteria:
        lines += [
            "            if all(_holds(_filter_value(row.get(field)), operator,",
            "                          _filter_value(value))",
            "                   for field, operator, value in criteria):",
        ]
    else:
        lines += [
            "            if all(_holds(row.get(field), operator, value)",
            "                   for field, operator, value in criteria):",
        ]
    lines += [
        "                out.append(record)",
        "        return out",
    ]
    return lines


def _guard_entity_param(ctx, method):
    """The single record the guard acts on: `(raw, ident, entity)`, or None.

    A budget guard wraps one record (add this expense); anything else — no
    record, several records, extra scalar arguments — is update/exclusion
    semantics no template covers, so a stub.
    """
    found = [(p.get("name"), codegen.sanitize(p.get("name"), "param"), ptype)
             for p in method.get("params") or [] if isinstance(p, dict)
             for ptype in [p.get("type")] if codegen.is_entity_type(ptype, ctx["entity_names"])]
    params = [p for p in method.get("params") or [] if isinstance(p, dict)]
    if len(found) != 1 or len(params) != 1:
        return None
    return found[0]


def _mechanical_creates(ctx, entity):
    """`[(repo_cls, method)]` crud:create methods for one entity, in order."""
    out = []
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]),
                ctx["entity_names"])
            if strategy == "crud:create":
                out.append((cls, method))
    return out


def _usable_aggregates(ctx, entity):
    """`[(repo_cls, method)]` slot-answered aggregates over one entity."""
    out = []
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            pattern, slots = _slot_pattern(ctx, holder, method)
            if pattern is not None and pattern.startswith("AGGREGATE") \
                    and _slots_usable(pattern, slots, method, True):
                out.append((cls, method))
    return out


def _aggregate_feed(ctx, entity, date_field, method):
    """How an aggregate's parameters are fed, or None when one cannot be.

    An fk parameter takes the same-named entity field; `month`/`year` take
    the date field's `YYYY-MM` prefix; `start`/`end` take that month's
    bounds. Anything else is unfeedable — the aggregate answers a different
    question than the guard asks. Kinds: `field`, `month`, `start`, `end`.
    """
    feed = {}
    for param in method.get("params") or []:
        if not isinstance(param, dict) or not param.get("name"):
            return None
        raw = param["name"]
        if any(normalize(raw) == normalize(name)
               for name, _ in fields_of(ctx, entity)):
            feed[raw] = ("field", next(
                name for name, _ in fields_of(ctx, entity)
                if normalize(name) == normalize(raw)))
        elif normalize(raw) in ("month", "year"):
            feed[raw] = ("month",)
        else:
            tokens = codegen.canon_tokens(raw)
            if tokens[:1] == ["start"]:
                feed[raw] = ("start",)
            elif tokens[:1] == ["end"]:
                feed[raw] = ("end",)
            else:
                return None
    return feed


def _service_guard_plan(ctx, service_name, method, slots):
    """A resolved budget-guard composition, or None.

    Every reference answers from the recorded slots and is re-verified
    here — a renamed method, a dropped aggregate, a hand-written record —
    so a stale answer degrades to a stub at generation time, never to a
    body wired to the wrong call.
    """
    entry = _match_entry(ctx, service_name, method.get("name"))
    pattern = None
    if isinstance(entry, dict):
        kind, payload = tie_rules.effective_directive(entry)
        if kind == "pattern" and payload == "BUDGET_OVERFLOW_GUARD":
            pattern = payload
    if pattern is None:
        return None
    if not _complete_slots(pattern, slots, False):
        return None
    acted = _guard_entity_param(ctx, method)
    if acted is None:
        return None
    _, entity_ident, entity = acted
    entity_name = next((n for n in ctx["entity_names"]
                        if codegen.is_entity_type(entity, [n])), None)
    if entity_name is None:
        return None
    creates = {m["name"]: (c, m) for c, m in _mechanical_creates(ctx, entity_name)}
    if slots.get("create_method") not in creates:
        return None
    create_cls, create_method = creates[slots["create_method"]]
    aggregates = {}
    for agg_cls, agg_method in _usable_aggregates(ctx, entity_name):
        feed = _aggregate_feed(ctx, entity_name, slots.get("date_field"),
                               agg_method)
        if feed is not None:
            aggregates[agg_method["name"]] = (agg_cls, agg_method, feed)
    if slots.get("aggregate_method") not in aggregates:
        return None
    agg_cls, agg_method, feed = aggregates[slots["aggregate_method"]]
    budget = _resolve_budget_read(ctx, entity_name, slots.get("budget_method"),
                                  slots.get("date_field"))
    if budget is None:
        return None
    budget_cls, budget_method, budget_entity, budget_feed, budget_kind = budget
    limit_field = slots.get("limit_field")
    if not any(name == limit_field or normalize(name) == normalize(limit_field)
               for name, _ in fields_of(ctx, budget_entity)):
        return None
    errors = {e["name"] for e in ctx["errors"]
              if isinstance(e, dict) and e.get("name")}
    if slots.get("error") not in errors:
        return None
    budget_errors = []
    for candidate in (method_error(ctx, budget_method, budget_entity),
                      "LookupError"):
        if candidate not in budget_errors:
            budget_errors.append(candidate)
    amount_field = slots.get("amount_field")
    if not any(name == amount_field or normalize(name) == normalize(amount_field)
               for name, _ in fields_of(ctx, entity_name)):
        return None
    date_field = slots.get("date_field")
    if not any(name == date_field or normalize(name) == normalize(date_field)
               for name, _ in fields_of(ctx, entity_name)):
        return None
    return {
        "entity": entity_name, "entity_ident": entity_ident,
        "create_cls": create_cls, "create_method": create_method,
        "agg_cls": agg_cls, "agg_method": agg_method, "feed": feed,
        "budget_cls": budget_cls, "budget_method": budget_method,
        "budget_entity": budget_entity, "budget_feed": budget_feed,
        "budget_kind": budget_kind, "budget_errors": budget_errors,
        "amount_field": amount_field, "date_field": date_field,
        "limit_field": limit_field, "error": slots["error"],
    }


def _feed_scopes(feed, ctx, entity_name):
    """True when a budget feed constrains more than identity.

    A feed matching only the guarded entity's primary key
    (`read_budget_by_id` fed `expense.id`) looks up one arbitrary record
    by a cross-entity id collision — scoped in form, unscoped in fact.
    At least one feed entry must name a non-key field.
    """
    key_names = {normalize(name) for name, field in fields_of(ctx, entity_name)
                 if isinstance(field, dict) and field.get("primary_key")}
    for kind, field in feed.values():
        if kind == "field" and normalize(field) not in key_names:
            return True
        if kind in ("month", "start", "end"):
            return True
    return False


def _resolve_budget_read(ctx, entity_name, method_name, date_field):
    """`(cls, method, budget_entity, feed, kind)` for a recorded budget read.

    The read returns one budget record (`kind="one"`) or a list to pick
    from (`kind="many"`); a missing record means no limit either way. Its
    parameters must all feed from the guarded entity (same name, or the
    month from the date field), and at least one must — an unscoped read
    cannot serve a scoped guard. The read itself must be mechanical
    (crud or usable slots): the guard refuses to build on a refusal.
    """
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or method.get("name") != method_name:
                continue
            returns = (method.get("return_type") or "")
            words = {normalize(token) for token in
                     re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
            budget_entity = next(
                (n for n in ctx["entity_names"]
                 if isinstance(n, str) and normalize(n) in words
                 and normalize(n) not in ("dict", "optional", "none")),
                None)
            if budget_entity is None:
                return None
            strategy, _ = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]),
                ctx["entity_names"])
            mechanical = strategy.startswith("crud:")
            if not mechanical:
                pattern, slots = _slot_pattern(ctx, holder, method)
                mechanical = pattern is not None and _slots_usable(
                    pattern, slots, method, True)
            if not mechanical:
                return None
            feed = _aggregate_feed(ctx, entity_name, date_field, method)
            if not feed:
                return None
            if not _feed_scopes(feed, ctx, entity_name):
                return None
            kind = "many" if "list" in words else "one"
            return (codegen.sanitize(holder, "Repository"), method,
                    budget_entity, feed, kind)
    return None


def _service_guard_body(fname, declaration, returns, method, plan, detail):
    """Check-then-act: scope the month, total it, compare the limit, create."""
    entity_ident = plan["entity_ident"]

    def call_args(feed, params):
        """One call-site expression per parameter, in signature order."""
        args = []
        for param in params:
            if not isinstance(param, dict):
                continue
            kind = feed.get(param.get("name"), (None,))[0]
            if kind == "field":
                args.append(f"record.get({feed[param['name']][1]!r})")
            elif kind == "month":
                args.append("month")
            elif kind == "start":
                args.append("month_start")
            elif kind == "end":
                args.append("month_end")
            else:
                return None
        return args

    agg = plan["agg_method"]
    agg_args = call_args(plan["feed"],
                         [p for p in agg.get("params") or [] if isinstance(p, dict)])
    budget = plan["budget_method"]
    budget_args = call_args(
        plan["budget_feed"],
        [p for p in budget.get("params") or [] if isinstance(p, dict)])
    if agg_args is None or budget_args is None:
        return None
    create = plan["create_method"]
    needs_bounds = any(kind in ("start", "end")
                       for kind, *_ in list(plan["feed"].values())
                       + list(plan["budget_feed"].values()))
    lines = [
        "",
        f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
        f'        """{_docstring(method.get("description"))} '
        f'[budget guard over {plan["agg_cls"]}.{agg["name"]}]"""',
        f"        record = {entity_ident} if isinstance({entity_ident}, dict) "
        f"else vars({entity_ident})",
        f"        month = str(record.get({plan['date_field']!r}) or '')[:7]",
        f"        if not month:",
        f"            raise ValueError("
        f"f\"budget guard needs {plan['date_field']}: without it the expense "
        f"cannot be scoped to a month\")",
    ]
    if needs_bounds:
        lines += [
            "        year, mon = [int(part) for part in month.split('-')]",
            "        month_start = f\"{year:04d}-{mon:02d}-01\"",
            "        month_end = f\"{year:04d}-{mon:02d}-{calendar.monthrange(year, mon)[1]:02d}\"",
        ]
    lines += [
        f"        current = self._repos[{plan['agg_cls']!r}]."
        f"{codegen.sanitize(agg['name'], 'method')}({', '.join(agg_args)})",
    ]
    budget_call = (
        f"self._repos[{plan['budget_cls']!r}]."
        f"{codegen.sanitize(budget['name'], 'method')}({', '.join(budget_args)})"
    )
    if plan["budget_kind"] == "many":
        lines += [
            f"        rows = {budget_call}",
            f"        if len(rows) > 1:",
            f"            raise ValueError("
            f"f\"several budgets match this scope\")",
            f"        budget = rows[0] if rows else None",
        ]
    else:
        caught = ", ".join(plan["budget_errors"])
        lines += [
            f"        try:",
            f"            budget = {budget_call}",
            f"        except ({caught}):",
            f"            budget = None  # no budget record: no limit to exceed",
        ]
    lines += [
        f"        if budget is not None:",
        f"            limit = budget.get({plan['limit_field']!r}) "
        f"if isinstance(budget, dict) else getattr(budget, {plan['limit_field']!r}, None)",
        f"            new_amount = record.get({plan['amount_field']!r}) or 0",
        f"            if limit is not None and current + new_amount > limit:",
        f"                raise errors.{codegen.sanitize(plan['error'])}("
        f"f\"exceeds budget limit of {{limit}}\")",
        f"        return self._repos[{plan['create_cls']!r}]."
        f"{codegen.sanitize(create['name'], 'method')}({entity_ident})",
    ]
    return lines

