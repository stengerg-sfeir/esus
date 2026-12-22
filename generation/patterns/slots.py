"""Pattern slots, vocabularies and collection-return facts."""

import re

from kernel import codegen, tie_rules
from kernel.consistency.naming import normalize

from generation.constants import SLOT_PATTERNS
from generation.context import _field_enum, _match_entry, fields_of, model_of
from generation.emitters.shared import _is_date_type


def _field_vocabulary(ctx, entity, field_name):
    """A field's documented `must be one of` values, with or without brackets.

    Invariants write `Loan.status must be one of 'active', 'returned'` and
    `Expense.payment_method must be one of 'cash', 'card', 'transfer'`; a
    create body can default a missing non-null value to the first and refuse
    a spelling outside the set. The bracket form is accepted too.  A status
    vocabulary can also be stated in prose (`Orders can be pending, confirmed,
    shipped or cancelled`); read that as the same record rather than making
    the transition emitter know any status word.
    """
    wanted = f"{entity}.{field_name}"
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        match = re.search(
            rf"\b{re.escape(wanted)}\b[^.]*?must be one of\s*(.+?)(?:\.\s|\.$|$)",
            text, re.IGNORECASE)
        if not match:
            continue
        values = re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))
        if values:
            return values
    if normalize(field_name) not in ("status", "state"):
        return []
    requirements = ctx.get("requirements") or ""
    if not isinstance(requirements, str):
        return []
    noun = re.escape(entity)
    match = re.search(
        rf"\b{noun}s?\b[^.]*?\b(?:can be|may be|is one of)\s+([^.;]+)",
        requirements, re.IGNORECASE)
    if not match:
        return []
    values = [value.strip(" `'\"") for value in re.split(
        r",|\bor\b", match.group(1)) if value.strip(" `'\"")]
    # A prose continuation (`orders can be cancelled, cancelling an order...`)
    # is not a status vocabulary. Only short identifier-like values qualify.
    if all(re.fullmatch(r"[A-Za-z0-9_.-]+", value) for value in values):
        return values
    return []


def _collection_return(method):
    """True when the declared return type is a list of something."""
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return False
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    return "list" in words


def _infer_aggregate_slots(ctx, holder, method, pattern):
    """Deterministic slots for a simple, uniquely shaped repository aggregate.

    A total over one numeric field filtered by one FK (or one date range) has
    no real choice left.  Fill it when the action word names the aggregate
    function; leave ambiguous aggregates as review questions.
    """
    entity = next((item.get("entity") for item in ctx.get("repositories") or []
                   if item.get("interface_name") == holder), None)
    if not entity:
        return {}
    fields = [field for _name, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")]
    numeric = [
        field["name"] for field in fields
        if str(field.get("type") or "").lower() in (
            "int", "integer", "float", "decimal", "number")
        and not field.get("primary_key")
        and not isinstance(field.get("foreign_key"), dict)
    ]
    if not numeric:
        return {}
    raw_text = (f"{method.get('name') or ''} "
                f"{method.get('description') or ''}").lower()
    words = set(re.findall(r"[a-z0-9]+", raw_text.replace("_", " ")))
    if len(numeric) == 1:
        target_field = numeric[0]
    else:
        def stem(word):
            return word[:-1] if len(word) > 3 and word.endswith("s") else word

        text_stems = {stem(word) for word in words}
        scored = []
        for name in numeric:
            spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
            field_words = {
                stem(word.lower())
                for word in re.findall(r"[A-Za-z0-9]+", spaced)
            }
            score = len(field_words & text_stems)
            if score:
                scored.append((score, name))
        scored.sort(key=lambda item: -item[0])
        if not scored or (len(scored) > 1
                          and scored[0][0] == scored[1][0]):
            return {}
        target_field = scored[0][1]
    func = next((
        name for name, hints in (
            ("COUNT", ("count", "counts")),
            ("AVG", ("average", "averages", "avg", "mean")),
            ("MIN", ("minimum", "min")),
            ("MAX", ("maximum", "max")),
            ("SUM", ("total", "totals", "sum", "sums")),
        ) if any(hint in words for hint in hints)
    ), None)
    if func is None:
        return {}
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    fk_fields = {
        normalize(field["name"]) for field in fields
        if isinstance(field.get("foreign_key"), dict)
    }
    fk_params = [param for param in params
                 if normalize(param) in fk_fields]
    if len(fk_params) > 1:
        return {}
    slots = {
        "target_field": target_field,
        "aggregate_func": func,
    }
    if fk_params:
        slots["fk_field"] = fk_params[0]
    if pattern == "AGGREGATE_BY_FK_AND_DATE":
        dates = [field["name"] for field in fields
                 if _is_date_type(str(field.get("type") or ""))]
        if len(dates) != 1:
            return {}
        slots["date_field"] = dates[0]
    return slots


def _slot_pattern(ctx, holder, method):
    """The slottable pattern id for a method, or None (with its slots).

    A parameterless list-returning method whose filter-ish pattern currently
    stubs is offered the synthetic FILTER_CRITERION question instead:
    `find_active_members` cannot read `is_active` off its name, but a human
    can say which field equals which documented value.
    """
    entry = _match_entry(ctx, holder, method.get("name"))
    if not isinstance(entry, dict):
        return None, {}
    kind, payload = tie_rules.effective_directive(entry)
    if (kind == "rule" and payload == "signature-pagination"
            and not method.get("params") and _collection_return(method)):
        # The rule only decides pagination versus a plain filter. With no
        # parameter at all there is still no field to filter on, so the
        # method is a stub, not a filter: offer the synthetic criterion
        # question instead of leaving it silently unusable. Without this,
        # a rule-resolved `find_active_members` never gets asked, and the
        # surface review can only offer the inverse `find_inactive_members`.
        kind, payload = "pattern", "FILTER_BY_FIELD"
    if kind == "pattern" and payload in ("READ_ALL", "FILTER_BY_FIELD",
                                         "FILTER_WITH_PAGINATION"):
        strategy, _ = codegen.plan_method(method, entry, ctx["entity_names"])
        if (strategy == "stub" and not method.get("params")
                and _collection_return(method)):
            payload = "FILTER_CRITERION"
    if (kind == "pattern" and payload == "AGGREGATE_BY_FK_AND_DATE"):
        # A total over all rows has no date slice when the entity and the
        # signature expose no date at all; the date pattern then offers no
        # review question.  Fall back to the same aggregate without the date
        # role, which is exactly the operation the contract describes.
        entity = next((item.get("entity") for item in ctx.get("repositories") or []
                       if item.get("interface_name") == holder), None)
        has_date = any(_is_date_type(field.get("type"))
                       for _name, field in fields_of(ctx, entity))
        has_date_param = any(_is_date_type(param.get("type"))
                             for param in method.get("params") or []
                             if isinstance(param, dict))
        if (not has_date and not has_date_param
                and normalize(method.get("name") or "").startswith(
                    ("gettotal", "total", "sum"))):
            # A plain grand total has no date slice; other date-shaped
            # aggregates (counts grouped by a field, utilization rates) are
            # not this operation and stay with the normal planner.
            payload = "AGGREGATE_BY_FK"
    if kind != "pattern" or payload not in SLOT_PATTERNS:
        return None, {}
    record = ctx.get("slots", {}).get((holder, method.get("name")))
    if isinstance(record, dict) and isinstance(record.get("slots"), dict):
        return payload, record["slots"]
    if payload.startswith("AGGREGATE"):
        inferred = _infer_aggregate_slots(ctx, holder, method, payload)
        if inferred:
            return payload, inferred
    return payload, {}


def _required_slots(pattern, slots, is_repo=True):
    """Required slots: catalog minus the optional fk slice, minus the target
    under COUNT, service guards naming their full cast instead."""
    if pattern == "BUDGET_OVERFLOW_GUARD" and not is_repo:
        return list(SERVICE_BUDGET_SLOTS)
    required = [slot for slot in SLOT_REQUIREMENTS.get(pattern, ())
                if slot != "fk_field"]
    if pattern.startswith("AGGREGATE") and slots.get("aggregate_func") == "COUNT":
        required = [slot for slot in required if slot != "target_field"]
    return required


def _complete_slots(pattern, slots, is_repo=True):
    """True when every required slot is answered (COUNT needs no target).

    `fk_field` is never required: it scopes the aggregate only when a
    parameter feeds it (a monthly total takes no fk argument), so the review
    asks it solely when a matching parameter exists — otherwise the record
    simply carries no slice.
    """
    return all(slots.get(slot) not in (None, "")
               for slot in _required_slots(pattern, slots, is_repo))


def _slots_usable(pattern, slots, method, is_repo=True):
    """True when recorded slots are well-formed enough to emit from.

    Completeness is not enough: a hand-written record could name an unknown
    func, a threshold that is neither `today` nor a parameter, or an fk no
    argument supplies — and the emitter would write a body that fails at
    runtime. Anything off here is a stub, exactly as if the question were
    still open. Service guards resolve their cast in `_service_guard_plan`
    instead; here only their shapes are checked.
    """
    if not _complete_slots(pattern, slots, is_repo):
        return False
    if not all(isinstance(slots.get(slot), str)
               for slot in _required_slots(pattern, slots, is_repo)):
        return False
    params = {p.get("name") for p in method.get("params") or []
              if isinstance(p, dict) and isinstance(p.get("name"), str)}
    if pattern.startswith("AGGREGATE"):
        if slots.get("aggregate_func") not in ("SUM", "COUNT", "AVG", "MIN", "MAX"):
            return False
        if slots.get("fk_field") and slots["fk_field"] not in params \
                and normalize(slots["fk_field"]) not in {normalize(p) for p in params}:
            return False
        return True
    if pattern == "THRESHOLD_SCAN":
        if slots.get("operator") not in ("<", "<=", ">", ">=", "="):
            return False
        threshold = slots.get("threshold")
        return threshold == "today" or threshold in params
    # BUDGET_OVERFLOW_GUARD: cross-method references resolve in the plan
    # (`_service_guard_plan`) and the repo check body; here only shapes.
    return True


def _slot_fk_param(method, fk_field):
    """The parameter feeding the fk filter, or None when the method takes none."""
    if not fk_field:
        return None
    for param in method.get("params") or []:
        if isinstance(param, dict) and normalize(param.get("name") or "") == normalize(fk_field):
            return param.get("name")
    return None


def _slot_date_role(method):
    """How the signature carries dates: `("range", start, end)`,
    `("prefix", param)` or None — param names verified, never assumed."""
    names = [p.get("name") for p in method.get("params") or []
             if isinstance(p, dict) and isinstance(p.get("name"), str)]
    canon = {name: codegen.canon_tokens(name) for name in names}
    starts = [name for name, tokens in canon.items() if tokens[:1] == ["start"]]
    ends = [name for name, tokens in canon.items() if tokens[:1] == ["end"]]
    if starts and ends:
        return ("range", starts[0], ends[0])
    for name in names:
        if normalize(name) in ("month", "year"):
            return ("prefix", name)
    return None


SLOT_REQUIREMENTS = {
    "AGGREGATE_BY_FK": ("fk_field", "target_field", "aggregate_func"),
    "AGGREGATE_BY_FK_AND_DATE": ("fk_field", "date_field", "target_field",
                                 "aggregate_func"),
    "THRESHOLD_SCAN": ("comparison_field", "operator", "threshold"),
    "BUDGET_OVERFLOW_GUARD": ("limit_field", "target_field", "date_field",
                              "spend_entity"),
    "FILTER_CRITERION": ("criterion_field", "criterion_value"),
}


SERVICE_BUDGET_SLOTS = ("create_method", "aggregate_method", "budget_method",
                        "amount_field", "date_field", "limit_field", "error")



def _criterion_values(ctx, entity, field_name):
    """Literal candidates for an equality criterion on a model field, or [].

    Boolean fields read True/False; a string field must carry a documented
    value set — a status word with no vocabulary would be invented, not
    read. Fields of any other type offer nothing.
    """
    model = model_of(ctx, entity)
    if model is None or not isinstance(field_name, str) or not field_name:
        return []
    for field in model.get("fields") or []:
        if not isinstance(field, dict):
            continue
        if normalize(field.get("name") or "") != normalize(field_name):
            continue
        ftype = str(field.get("type") or "").strip().lower()
        if ftype in ("boolean", "bool"):
            return ["True", "False"]
        if ftype in ("str", "string", "text"):
            # Invariants write both `must be one of ['a', 'b']` and the
            # bracket-less `must be one of 'a', 'b'`; the review needs the
            # value set either way.  The bracket-only reader missed the
            # library's `Loan.status` vocabulary and left `find_active_loans`
            # unasked.
            return _field_vocabulary(ctx, entity, field.get("name") or field_name)
        return []
    return []

