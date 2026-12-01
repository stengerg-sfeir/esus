"""Shared service facts, lookup helpers and program interpretation."""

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


def _tokens_for_report(name):
    return [token for token in re.split(r"[_-]+", str(name or "").lower()) if token]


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

