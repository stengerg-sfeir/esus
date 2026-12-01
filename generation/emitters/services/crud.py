"""Service CRUD wrappers, delegation and filter bodies."""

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
from .common import (  # noqa: F401
    _preexisting_fk_messages, _read_one_target, _repair_is_input_validation, _service_param_target, _standard_read_repo,
)
from .common import RENAME_FAMILIES, SERVICE_CRUD_BLOCK_WORDS  # noqa: F401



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

