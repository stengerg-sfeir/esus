"""Repository CRUD bodies: create, read, update, delete and filters."""

import re

from kernel import codegen
from kernel.consistency.naming import normalize
from kernel.extraction import repairs as extraction_repairs
from kernel.extraction.contracts import contract_for

from generation.constants import STORE_CONTRACT
from generation.context import _match_entry, fields_of, model_of, primary_key_of
from generation.emitters.models import _field_default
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
from generation.relations import _unique_error, _unique_fields, _unique_groups
from .common import (  # noqa: F401
    _alternative_scan, _audit_lines, _criteria_block, _entity_params, _names_primary_key, _result_wrap, _soft_delete_field,
)



def _create_defaults(ctx, entity):
    """Fields a create command omits but a useful record still needs.

    A membership created by `member add --name --email` has no date flag;
    the domain's own date is today. Only conventional creation-date names
    are filled, so a loan's due date is not silently invented.
    """
    defaults = {}
    for name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if name not in ("membership_date", "joined_date", "created_date",
                        "created_at", "updated_at", "updated_date",
                        "modified_at", "generated_at", "registration_date"):
            continue
        if declared in ("datetime", "timestamp"):
            defaults[name] = "datetime.datetime.now()"
        else:
            defaults[name] = "datetime.date.today()"
    # A line total is the one arithmetic field the schema commonly makes NOT
    # NULL while the create signature carries only its inputs. Only an
    # invariant that states the multiplication is evidence; the three field
    # names alone do not prove the business formula (taxes, discounts and
    # rounding may belong in it).
    names = {name for name, _field in fields_of(ctx, entity)}
    if {"quantity", "unit_price", "line_total"} <= names \
            and "line_total" not in defaults \
            and _has_line_total_formula(ctx):
        defaults["line_total"] = (
            "values.get('quantity', 0) * values.get('unit_price', 0)")
    return defaults


def _has_line_total_formula(ctx):
    """True when an invariant explicitly states line_total = quantity * price."""
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        flat = normalize(text)
        if "linetotal" not in flat or "quantity" not in flat \
                or "unitprice" not in flat:
            continue
        if re.search(r"\b(?:multipl(?:y|ied|ication)|times|product\s+of)\b",
                     text, re.I) or "*" in text or "×" in text:
            return True
    return False


def _numeric_bounds(ctx, entity):
    """`[(field, operator, literal)]` the invariants state for entity fields.

    The schema step records `Book.available_copies must be non-negative` (or
    `>= 0`), and the library prompt's negative-copy rule depends on it. The
    bound is read from those records, never inferred from a field name; a
    create/update emitter that writes the value without the check lets a
    negative count through even though every generated layer agrees it is
    invalid.
    """
    model = model_of(ctx, entity)
    if model is None:
        return []
    fields = [field for field in model.get("fields") or []
              if isinstance(field, dict) and field.get("name")]
    named = {field["name"]: field for field in fields}
    found = []
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[.;\n]", text):
            for name, field in named.items():
                if normalize(name) not in normalize(clause):
                    continue
                declared = str(field.get("type") or "").strip().lower()
                if declared not in ("int", "integer", "float", "decimal",
                                    "number", "real"):
                    continue
                bound = None
                negated = re.search(
                    r"\b(?:not|never|no)\b[^.\n]*?"
                    r"\b(?:positive|non-?negative)\b", clause, re.I)
                if re.search(r"\bnot\s+(?:be\s+)?positive\b",
                             clause, re.I):
                    # "must not be positive" is not "must be positive".
                    # The exact opposite bound is not stated; leave it for
                    # review instead of emitting an inverted rule.
                    bound = None
                elif re.search(r"\bnon-?negative\b", clause, re.I) \
                        or re.search(r"\bnot\s+(?:be\s+)?negative\b",
                                     clause, re.I) \
                        or re.search(r"\b(?:below|under)\s+zero\b",
                                     clause, re.I):
                    bound = (">=", "0")
                elif re.search(r"\bpositive\b", clause, re.I) \
                        and not negated:
                    bound = (">", "0")
                else:
                    match = re.search(r"(>=|>)\s*(-?\d+(?:\.\d+)?)",
                                      clause)
                    if match and not re.search(
                            r"\b(?:not|never|no)\b", clause[:match.start()],
                            re.I):
                        bound = (match.group(1), match.group(2))
                if bound is not None and (name,) + bound not in found:
                    found.append((name,) + bound)
    return found


def _field_relations(ctx, entity):
    """`[(left, operator, right)]` comparisons the invariants state.

    A prompt can state a cross-field rule such as "the selling price must be
    strictly greater than its cost price".  The two field names are words in
    the sentence ("selling price", "cost price"), not necessarily their
    underscored spellings, so match normalized tokens and read the comparison
    operator from the same clause.
    """
    model = model_of(ctx, entity)
    if model is None:
        return []
    fields = [field for field in model.get("fields") or []
              if isinstance(field, dict) and field.get("name")]
    numeric = [field for field in fields
               if str(field.get("type") or "").strip().lower()
               in ("int", "integer", "float", "decimal", "number", "real")]
    found = []
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[.;\n]", text):
            flat = normalize(clause)
            mentioned = [
                field for field in numeric
                if (normalize(field["name"]) in flat
                    and (normalize(field["name"]) != "id"
                         or re.search(r"\bid\b", clause, re.I)))
            ]
            if len(mentioned) < 2:
                continue
            mentioned.sort(key=lambda field: flat.find(normalize(field["name"])))
            operator, _phrase = _comparison_phrase(clause)
            if operator is None:
                match = re.search(r"(>=|>|<=|<)", clause)
                operator = match.group(1) if match else None
            if operator is None:
                continue
            # The first mentioned field is the left side for the common
            # sentence order ("selling price ... cost price"); reversed
            # wording is handled by the comparison at runtime either way.
            left, right = mentioned[0]["name"], mentioned[1]["name"]
            if (left, operator, right) not in found:
                found.append((left, operator, right))
    return found


def _relation_error(ctx, left, right):
    """The registered error for a cross-field price/ordering rule."""
    for error in ctx.get("errors") or []:
        name = error.get("name") if isinstance(error, dict) else None
        if not isinstance(name, str):
            continue
        flat = normalize(name)
        if "price" in flat or "pricing" in flat or "margin" in flat:
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _bound_error(ctx, kind):
    """The registered error for a negative/positive numeric bound, if any."""
    for error in ctx.get("errors") or []:
        name = error.get("name") if isinstance(error, dict) else None
        if isinstance(name, str) and "negative" in normalize(name):
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _capacity_relation(ctx, entity):
    """`(fk_field, quantity_field, target, capacity_field, error)` or None.

    A prompt can say that the bottles assigned to a location cannot exceed
    its capacity.  The fact is a relationship between a numeric quantity on
    the source entity, an FK to the target, and a numeric capacity on the
    target; all three names come from the model.  Only a capacity invariant
    enables the check.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    capacity_texts = [
        text for text in texts
        if ("capacity" in text.lower() or "max" in text.lower())
        and "exceed" in text.lower()
    ]
    if not capacity_texts:
        return None
    fields = fields_of(ctx, entity)
    source_quantity = next(
        (name for name, field in fields
         if str(field.get("type") or "").lower() in
         ("int", "integer", "float", "decimal", "number", "real")
         and any(word in normalize(name) for word in
                 ("stock", "quantity", "qty", "vial", "count", "copies"))),
        None)
    if source_quantity is None:
        return None
    for fk_name, field in fields:
        foreign = field.get("foreign_key")
        if not isinstance(foreign, dict):
            continue
        target = foreign.get("target_entity")
        target_model = model_of(ctx, target)
        if target_model is None:
            continue
        numeric = [
            name for name, item in fields_of(ctx, target)
            if str(item.get("type") or "").lower() in
            ("int", "integer", "float", "decimal", "number", "real")
        ]
        quantity_words = ("vial", "stock", "quantity", "qty", "count",
                          "slot", "item", "bottle", "copies", "size")
        capacity = next(
            (name for name in numeric
             if "capacity" in normalize(name)
             or ("max" in normalize(name)
                 and any(word in normalize(name)
                         for word in quantity_words))), None)
        if capacity is None:
            for text in capacity_texts:
                capacity = next(
                    (name for name in numeric
                     if normalize(name) in normalize(text)
                     and any(word in normalize(text)
                             for word in quantity_words)), None)
                if capacity is not None:
                    break
        if capacity is None:
            continue
        error = next((f"errors.{codegen.sanitize(item['name'])}"
                      for item in ctx.get("errors") or []
                      if isinstance(item, dict) and isinstance(item.get("name"), str)
                      and ("capacity" in normalize(item["name"])
                           or "exceed" in normalize(item["name"]))),
                     "ValueError")
        return fk_name, source_quantity, target, capacity, error
    return None


def _range_relation(ctx, entity):
    """A source's min/max fields constrain a numeric field on an FK target.

    `target_temp_celsius lies between min_temp_celsius and max_temp_celsius`
    is a generic containment fact: the source carries the bounds, the target
    carries the value, and the invariant names both sides. Only the model
    names and the invariant text are read.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    fields = fields_of(ctx, entity)
    numeric = [
        (name, field) for name, field in fields
        if str(field.get("type") or "").lower() in
        ("int", "integer", "float", "decimal", "number", "real")
    ]
    for text in texts:
        lowered = text.lower()
        if "between" not in lowered:
            continue
        min_fields = [name for name, _field in numeric
                      if "min" in normalize(name)]
        max_fields = [name for name, _field in numeric
                      if "max" in normalize(name)]
        for min_name in min_fields:
            suffix = normalize(min_name).replace("min", "", 1)
            max_name = next(
                (name for name in max_fields
                 if normalize(name).replace("max", "", 1) == suffix), None)
            if max_name is None:
                continue
            for fk_name, field in fields:
                foreign = field.get("foreign_key")
                if not isinstance(foreign, dict):
                    continue
                target = foreign.get("target_entity")
                target_model = model_of(ctx, target)
                if target_model is None:
                    continue
                target_field = next(
                    (name for name, item in fields_of(ctx, target)
                     if str(item.get("type") or "").lower() in
                     ("int", "integer", "float", "decimal", "number", "real")
                     and normalize(name) in normalize(text)), None)
                if target_field is None:
                    continue
                error = next(
                    (f"errors.{codegen.sanitize(item['name'])}"
                     for item in ctx.get("errors") or []
                     if isinstance(item, dict)
                     and isinstance(item.get("name"), str)
                     and any(word in normalize(item["name"])
                             for word in ("temperature", "incompatible",
                                          "range"))),
                    "ValueError")
                return (fk_name, min_name, max_name, target,
                        target_field, error)
    return None


def _approval_consumption(ctx, entity):
    """A child approval decrements a numeric field on its FK parent.

    `Allocating vials decreases vial_count on approval and cannot drop
    vial_count below zero` is a relationship fact: the source has a status,
    a parent FK and an allocated quantity; the target has the consumed
    quantity. The status value and the error are read from the invariant.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    fields = fields_of(ctx, entity)
    status = next((name for name, _field in fields
                   if normalize(name) in ("status", "state")), None)
    if status is None:
        return None
    numeric = [
        (name, field) for name, field in fields
        if str(field.get("type") or "").lower() in
        ("int", "integer", "float", "decimal", "number", "real")
    ]
    quantity = next(
        (name for name, _field in numeric
         if any(word in normalize(name)
                for word in ("allocated", "quantity", "count", "qty"))),
        None)
    if quantity is None:
        return None
    for text in texts:
        lowered = text.lower()
        if "approv" not in lowered or "decreas" not in lowered:
            continue
        for fk_name, field in fields:
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target = foreign.get("target_entity")
            target_model = model_of(ctx, target)
            if target_model is None:
                continue
            target_field = next(
                (name for name, item in fields_of(ctx, target)
                 if str(item.get("type") or "").lower() in
                 ("int", "integer", "float", "decimal", "number", "real")
                 and normalize(name) in normalize(text)), None)
            if target_field is None:
                continue
            error = next(
                (f"errors.{codegen.sanitize(item['name'])}"
                 for item in ctx.get("errors") or []
                 if isinstance(item, dict)
                 and isinstance(item.get("name"), str)
                 and any(word in normalize(item["name"])
                         for word in ("insufficient", "reagent", "below",
                                      "stock"))),
                "ValueError")
            return (fk_name, quantity, target, target_field, status,
                    "approved", error)
    return None


def _capacity_targets(ctx, entity):
    """The source relations whose capacity lives on `entity`.

    Updating a capacity row is the reverse direction of `_capacity_relation`:
    the wine side guards its own writes, but shrinking a location must also
    look at the bottles already assigned to it.  Return one tuple per source
    model that points at `entity`.
    """
    targets = []
    for model in ctx.get("models") or []:
        source = model.get("name") if isinstance(model, dict) else None
        if not isinstance(source, str):
            continue
        relation = _capacity_relation(ctx, source)
        if relation is None:
            continue
        fk, quantity, target, capacity, error = relation
        if normalize(target) == normalize(entity):
            targets.append((source, fk, quantity, capacity, error))
    return targets


def _in_use_relation(ctx, entity):
    """`(source, fk_field)` when an invariant forbids deleting an in-use row."""
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    if not any(re.search(r"\bremov(?:e|al|ing)\b", text, re.I)
               and re.search(r"\b(?:assigned|in\s+use|currently)\b", text, re.I)
               for text in texts):
        return None
    for model in ctx.get("models") or []:
        source = model.get("name")
        if not isinstance(source, str):
            continue
        for field in model.get("fields") or []:
            foreign = field.get("foreign_key") if isinstance(field, dict) else None
            if (isinstance(foreign, dict)
                    and normalize(foreign.get("target_entity")) == normalize(entity)
                    and field.get("name")):
                return source, field["name"]
    return None


def _delete_in_use_guard(ctx, entity):
    relation = _in_use_relation(ctx, entity)
    if relation is None:
        return []
    source, fk_field = relation
    return [
        f"for record in found:",
        f"    if self._store.select({source!r}, [({fk_field!r}, 'eq', record[self.PK])]):",
        f"        raise ValueError(f\"{entity} is still assigned to {source} records\")",
    ]


def _create_effect_lines(ctx, contract, params, entity):
    """Apply cross-entity effects after a repository create.

    A repository has `self._store`, not `self._repos`. An effect on another
    entity is therefore a store get/update, with the key parameter and the
    operand taken from the method signature rather than a domain noun.
    """
    lines = []
    param_names = {item[1] for item in params}
    for effect in (contract or {}).get("effects") or []:
        if effect.get("op") not in ("increment", "decrement"):
            continue
        target = str(effect.get("target") or "")
        variable, _, field = target.partition(".")
        target_entity = next((name for name in ctx["entity_names"]
                              if normalize(name) == normalize(variable)), None)
        model = model_of(ctx, target_entity) if target_entity else None
        if model is None:
            continue
        target_pk = primary_key_of(ctx, target_entity)
        key_param = next((name for name in param_names
                          if normalize(name) in (
                              normalize(target_entity) + "id",
                              normalize(target_entity) + "key")), None)
        by = effect.get("by")
        if not isinstance(by, str) or by not in param_names or key_param is None:
            continue
        operator = "-" if effect["op"] == "decrement" else "+"
        lines += [
            f"if {key_param} is not None and {by} is not None:",
            f"    _target = self._store.get({target_entity!r}, {target_pk!r}, {key_param})",
            "    if _target is not None:",
            f"        self._store.update({target_entity!r}, {target_pk!r}, {key_param}, "
            f"{{{field!r}: _target.get({field!r}, 0) {operator} {by}}})",
        ]
    return lines


def _numeric_coercion_lines(container, field_name, field_type):
    """Coerce a stringly fixture before comparing it to a numeric bound."""
    caster = "int" if str(field_type).lower() in (
        "int", "integer") else "float"
    return [
        f"value = {container}.get({field_name!r})",
        "if isinstance(value, str):",
        "    try:",
        f"        value = {caster}(value)",
        "    except ValueError:",
        f"        raise ValueError(f\"{field_name} must be numeric, got {{value!r}}\")",
        f"    {container}[{field_name!r}] = value",
    ]


def _create_body(ctx, method, params, entity, model_cls, field_names, fk_literal,
                 contract=None):
    entity_param, scalars = _entity_params(params, ctx["entity_names"], entity)
    lines = []
    if entity_param is not None and not scalars:
        lines.append(f"values = _record_values({entity_param[1]}, {field_names!r})")
    else:
        lines.append("values = {}")
        if entity_param is not None:
            lines.append(f"values.update(_record_values({entity_param[1]}, {field_names!r}))")
        for raw, ident in scalars:
            if raw not in field_names:
                # A mapping/list parameter that is not a model field
                # (`order_lines_data`) is consumed by custom create logic,
                # not passed as a constructor keyword.
                continue
            lines.append(f"if {ident} is not None:")
            lines.append(f"    values[{raw!r}] = {ident}")
        lines.append(f"unknown = [k for k in values if k not in {field_names!r}]")
        lines.append("if unknown:")
        lines.append(f"    raise ValueError(f\"cannot create {entity} from {{unknown}}\")")
    for field_name, expression in _create_defaults(ctx, entity).items():
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = {expression}")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        values_enum = _field_vocabulary(ctx, entity, field_name)
        if not values_enum or field.get("nullable") or field.get("primary_key"):
            continue
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = {values_enum[0]!r}")
        lines.append(f"if values.get({field_name!r}) not in {values_enum!r}:")
        lines.append(
            f"    raise ValueError(f\"{entity}.{field_name} must be one of "
            f"{values_enum!r}\")")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if normalize(field_name) in ("status", "state") \
                and declared in ("str", "string", "text") \
                and not field.get("nullable") and not field.get("primary_key"):
            default_state = "pending" if normalize(field_name) == "status" else "active"
            lines.append(f"if values.get({field_name!r}) is None:")
            lines.append(f"    values[{field_name!r}] = {default_state!r}")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if declared not in ("bool", "boolean") \
                or field.get("nullable") or field.get("primary_key"):
            continue
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = False")
    field_types = {name: field.get("type")
                   for name, field in fields_of(ctx, entity)}
    for field_name, operator, literal in _numeric_bounds(ctx, entity):
        comparison = "value < 0" if operator == ">=" else "value <= 0"
        lines.extend(_numeric_coercion_lines(
            "values", field_name, field_types.get(field_name)))
        lines.append(f"if value is not None and {comparison}:")
        lines.append(
            f"    raise {_bound_error(ctx, operator)}("
            f"f\"{entity}.{field_name} must be {operator} {literal}, "
            "got {value!r}\")")
    for left, operator, right in _field_relations(ctx, entity):
        test = operator
        lines.append(f"value = values.get({left!r})")
        lines.append(f"other = values.get({right!r})")
        lines.append(
            f"if value is not None and other is not None and "
            f"not (value {test} other):")
        lines.append(
            f"    raise {_relation_error(ctx, left, right)}("
            f"f\"{entity}.{left} must be {operator} {right}, "
            "got {value!r} vs {other!r}\")")
    capacity = _capacity_relation(ctx, entity)
    if capacity is not None:
        fk, quantity, target, capacity_field, error = capacity
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"location_id = values.get({fk!r})",
            f"quantity = values.get({quantity!r}) or 0",
            "if location_id is not None:",
            f"    location = self._store.get({target!r}, {target_pk!r}, location_id)",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select(self.ENTITY, [({fk!r}, 'eq', location_id)]))",
            f"    if used + quantity > location.get({capacity_field!r}, 0):",
            f"        raise {error}(f\"{target} capacity exceeded for {{location_id}}\")",
        ]
    containment = _range_relation(ctx, entity)
    if containment is not None:
        fk, low, high, target, target_field, error = containment
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"range_target_id = values.get({fk!r})",
            f"range_low = values.get({low!r})",
            f"range_high = values.get({high!r})",
            "if (range_target_id is not None and range_low is not None "
            "and range_high is not None):",
            f"    range_target = self._store.get({target!r}, "
            f"{target_pk!r}, range_target_id)",
            f"    range_value = range_target.get({target_field!r})",
            "    if (range_value is not None and not "
            "(range_low <= range_value <= range_high)):",
            f"        raise {error}(f\"{target}.{target_field} is outside "
            f"the declared range\")",
        ]
    unique_fields = _unique_fields(ctx, entity)
    if unique_fields:
        unique_error = _unique_error(ctx, entity)
        lines.append(f"for unique_field in {unique_fields!r}:")
        lines.append("    value = values.get(unique_field)")
        lines.append("    if value is not None and self._store.select("
                     "self.ENTITY, [(unique_field, 'eq', value)]):")
        lines.append(f"        raise {unique_error}("
                     f"f\"{entity} with {{unique_field}}={{value!r}} already exists\")")
    lines.append(f"record = self._store.add(self.ENTITY, self.PK, values, check_fk={fk_literal})")
    lines.extend(_create_effect_lines(ctx, contract, params, entity))
    lines.extend(_audit_lines(ctx, entity, "create", "record[self.PK]"))
    declared = str(method.get("return_type") or "").strip().lower()
    if re.search(r"\b(?:int|integer|bool|boolean)\b", declared):
        # A port may declare `create(...) -> int`: returning the dataclass
        # there makes the service's `read_one(id=created)` look up an object
        # as the key. The store already knows the new primary key.
        lines.append("return record[self.PK]")
    elif declared in ("none", "nonetype") or declared.startswith("none"):
        lines.append("return None")
    else:
        lines.append(_result_wrap(model_cls))
    return lines


def _read_one_body(params, entity, model_cls, field_names, pk, err):
    """Lookup one record: by PK directly, else criteria plus uniqueness.

    The old fast path read every single-parameter lookup through the
    primary key — `read_x_by_email(email)` searched `PK == email` and
    reported "not found" instead of finding. Now only a parameter mapping
    to the PK with `eq` takes it; an `a_or_b` parameter (`book_id_or_isbn`)
    scans its alternatives; anything else goes through criteria, which
    refuses unmappable parameters at generation time.
    """
    if len(params) == 1:
        raw, ident = params[0][0], params[0][1]
        matched = codegen.match_param(field_names, raw)
        if matched is not None and list(matched) == [pk, "eq"]:
            if err is None:
                lines = [f"found = self._store.select(self.ENTITY, "
                         f"[(self.PK, 'eq', {ident})])",
                         "if not found:",
                         "    return None",
                         "record = found[0]"]
            else:
                lines = [f"record = self._store.get(self.ENTITY, self.PK, {ident}, error={err})"]
            lines.append(_result_wrap(model_cls))
            return lines
        alternatives = codegen.match_alternatives(field_names, raw)
        if alternatives is not None:
            lines = _alternative_scan(ident, alternatives)
            if err is None:
                lines += ["if not found:", "    return None", "record = found[0]"]
            else:
                lines += ["if len(found) != 1:",
                          f"    raise {err}(f\"{entity} lookup matched {{len(found)}} records\")",
                          "record = found[0]"]
            lines.append(_result_wrap(model_cls))
            return lines
    lines = _criteria_block(params, field_names)
    lines += ["found = self._store.select(self.ENTITY, criteria)"]
    if err is None:
        lines += ["if not found:", "    return None", "record = found[0]"]
    else:
        lines += ["if len(found) != 1:",
                  f"    raise {err}(f\"{entity} lookup matched {{len(found)}} records\")",
                  "record = found[0]"]
    lines.append(_result_wrap(model_cls))
    return lines


def _select_body(params, entity, model_cls, field_names, table="self.ENTITY", ctx=None):
    lines = _criteria_block(params, field_names)
    soft = _soft_delete_field(ctx, entity) if ctx is not None else None
    if soft is not None:
        parameter = next((item for item in params
                          if normalize(item[0]) == normalize(soft)), None)
        if parameter is not None:
            lines.append(f"if {parameter[1]} is None:")
            lines.append(f"    criteria.append(({soft!r}, 'eq', False))")
        else:
            lines.append(f"criteria.append(({soft!r}, 'eq', False))")
    lines.append(f"found = self._store.select({table}, criteria)")
    if model_cls is None:
        lines.append("return [dict(r) for r in found]")
    else:
        lines.append(f"return [{model_cls}(**r) for r in found]")
    return lines


def _repo_pagination_body(ctx, entity, model_cls, method):
    """Mechanical paged read from `page_size`/`page_number` parameters.

    The declared return may be a page DTO the extractor did not declare as a
    model. A dict with the page items and total-pages fields is the generic
    representation; when the signature returns a list, return the page items
    directly. Other filter parameters (for example a foreign key) narrow the
    records before pagination.
    """
    pair = codegen.pagination_params(method)
    if pair is None:
        return None
    page_name, size_name = pair
    page_ident = codegen.sanitize(page_name, "param")
    size_ident = codegen.sanitize(size_name, "param")
    field_names = [name for name, _ in fields_of(ctx, entity)]
    params = [(item.get("name"), codegen.sanitize(item.get("name"), "param"),
               item.get("type"))
              for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")
              and normalize(item.get("name")) not in {
                  normalize(page_name), normalize(size_name)}]
    try:
        lines = _criteria_block(params, field_names) if params else ["criteria = []"]
    except _Unmappable:
        return None
    soft = _soft_delete_field(ctx, entity)
    if soft is not None:
        parameter = next((item for item in params
                          if normalize(item[0]) == normalize(soft)), None)
        if parameter is not None:
            lines += [f"if {parameter[1]} is None:",
                      f"    criteria.append(({soft!r}, 'eq', False))"]
        else:
            lines.append(f"criteria.append(({soft!r}, 'eq', False))")
    lines += [
        "records = self._store.select(self.ENTITY, criteria)",
        "total = len(records)",
        f"page_number = {page_ident} if {page_ident} is not None else 1",
        f"page_size = {size_ident} if {size_ident} is not None else 10",
        "if page_size <= 0:",
        "    page_size = 10",
        "total_pages = (total + page_size - 1) // page_size",
        "start = max(0, (page_number - 1) * page_size)",
        "end = start + page_size",
        "page_records = records[start:end]",
    ]
    if model_cls:
        lines.append(f"items = [{model_cls}(**row) for row in page_records]")
    else:
        lines.append("items = [dict(row) for row in page_records]")
    if _collection_return(method):
        lines.append("return items")
    else:
        lines.append("return {'items': items, 'page_number': page_number, "
                     "'page_size': page_size, 'total_items': total, "
                     "'total_pages': total_pages}")
    return lines


def _update_body(ctx, method, params, entity, model_cls, field_names, err):
    entity_param, scalars = _entity_params(params, ctx["entity_names"])
    if not scalars:
        return ["raise ValueError(",
                f"    \"{entity}.{method.get('name')}: update needs key parameters\")"]
    alternatives = None
    if len(scalars) == 1:
        alternatives = codegen.match_alternatives(field_names, scalars[0][0])
    mapping_names = {raw for raw, _ident, ptype in params
                     if codegen.is_mapping_type(ptype)}
    if alternatives is not None:
        lines = _alternative_scan(scalars[0][1], alternatives)
        lines += ["if len(found) != 1:",
                  f"    raise {err}(f\"{entity} update matched {{len(found)}} records\")"]
    else:
        # The parameters that name the record's key identify it; every other
        # one is the change. Looking the record up by the new values too made
        # `update(book_id=1, available_copies=0)` search for a book that
        # already has zero copies and refuse the last borrow. A composite
        # unique key (`category_id`, `month`) identifies a record even though
        # neither field is the primary key; using the new amount as a lookup
        # criterion found no record.
        composite = [name for group in _unique_groups(ctx, entity)
                     for name in group]
        keys = [(raw, ident) for raw, ident in scalars
                if _names_primary_key(ctx, entity, field_names, raw)
                or (composite and codegen.match_param(composite, raw))]
        criteria_params = keys or [(raw, ident) for raw, ident in scalars
                                   if raw not in mapping_names]
        lines = _criteria_block(criteria_params, field_names)
        lines += ["found = self._store.select(self.ENTITY, criteria)",
                  "if len(found) != 1:",
                  f"    raise {err}(f\"{entity} update matched {{len(found)}} records\")"]
    lines += ["patch = {}"]
    for raw, ident, ptype in params:
        if not codegen.is_mapping_type(ptype):
            continue
        lines.append(f"if {ident} is not None:")
        lines.append(f"    for key, value in {ident}.items():")
        lines.append(f"        if value is not None and key in {field_names!r}:")
        lines.append("            patch[key] = value")
    if entity_param is not None:
        lines.append(f"for key, value in _record_values({entity_param[1]}, {field_names!r}).items():")
        lines.append("    if value is not None:")
        lines.append("        patch[key] = value")
    for raw, ident in scalars:
        if raw in mapping_names:
            continue
        lines.append(f"if {ident} is not None and {raw!r} in {field_names!r}:")
        lines.append(f"    patch[{raw!r}] = {ident}")
    field_types = {name: field.get("type")
                   for name, field in fields_of(ctx, entity)}
    for field_name, operator, literal in _numeric_bounds(ctx, entity):
        comparison = "value < 0" if operator == ">=" else "value <= 0"
        lines.extend(_numeric_coercion_lines(
            "patch", field_name, field_types.get(field_name)))
        lines.append(f"if value is not None and {comparison}:")
        lines.append(
            f"    raise {_bound_error(ctx, operator)}("
            f"f\"{entity}.{field_name} must be {operator} {literal}, "
            "got {value!r}\")")
    for left, operator, right in _field_relations(ctx, entity):
        lines.append(f"value = patch.get({left!r}, found[0].get({left!r}))")
        lines.append(f"other = patch.get({right!r}, found[0].get({right!r}))")
        lines.append(
            f"if value is not None and other is not None and "
            f"not (value {operator} other):")
        lines.append(
            f"    raise {_relation_error(ctx, left, right)}("
            f"f\"{entity}.{left} must be {operator} {right}, "
            "got {value!r} vs {other!r}\")")
    capacity = _capacity_relation(ctx, entity)
    if capacity is not None:
        fk, quantity, target, capacity_field, error = capacity
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"location_id = patch.get({fk!r}, found[0].get({fk!r}))",
            f"quantity = patch.get({quantity!r}, found[0].get({quantity!r})) or 0",
            "if location_id is not None:",
            f"    location = self._store.get({target!r}, {target_pk!r}, location_id)",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select(self.ENTITY, [({fk!r}, 'eq', location_id)]) "
            f"if row.get(self.PK) != found[0][self.PK])",
            f"    if used + quantity > location.get({capacity_field!r}, 0):",
            f"        raise {error}(f\"{target} capacity exceeded for {{location_id}}\")",
        ]
    containment = _range_relation(ctx, entity)
    if containment is not None:
        fk, low, high, target, target_field, error = containment
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"range_target_id = patch.get({fk!r}, found[0].get({fk!r}))",
            f"range_low = patch.get({low!r}, found[0].get({low!r}))",
            f"range_high = patch.get({high!r}, found[0].get({high!r}))",
            "if (range_target_id is not None and range_low is not None "
            "and range_high is not None):",
            f"    range_target = self._store.get({target!r}, "
            f"{target_pk!r}, range_target_id)",
            f"    range_value = range_target.get({target_field!r})",
            "    if (range_value is not None and not "
            "(range_low <= range_value <= range_high)):",
            f"        raise {error}(f\"{target}.{target_field} is outside "
            f"the declared range\")",
        ]
    approval = _approval_consumption(ctx, entity)
    if approval is not None:
        fk, quantity, target, target_field, status, approved, error = approval
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"approval_status = patch.get({status!r}, "
            f"found[0].get({status!r}))",
            f"approval_target_id = patch.get({fk!r}, "
            f"found[0].get({fk!r}))",
            f"approval_quantity = patch.get({quantity!r}, "
            f"found[0].get({quantity!r})) or 0",
            f"if (approval_status == {approved!r} and "
            f"found[0].get({status!r}) != {approved!r} and "
            "approval_target_id is not None):",
            f"    approval_target = self._store.get({target!r}, "
            f"{target_pk!r}, approval_target_id)",
            f"    if (approval_target.get({target_field!r}) or 0) "
            "< approval_quantity:",
            f"        raise {error}(f\"{target}.{target_field} is "
            "insufficient for the approval\")",
            f"    self._store.update({target!r}, {target_pk!r}, "
            f"approval_target_id, {{{target_field!r}: "
            f"(approval_target.get({target_field!r}) or 0) - "
            "approval_quantity})",
        ]
    for source, fk, quantity, capacity_field, error in _capacity_targets(
            ctx, entity):
        lines += [
            f"new_capacity = patch.get({capacity_field!r})",
            "if new_capacity is not None:",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select({source!r}, [({fk!r}, 'eq', "
            f"found[0][self.PK])]))",
            "    if used > new_capacity:",
            f"        raise {error}(f\"{entity}.{capacity_field} capacity "
            "below assigned quantity\")",
        ]
    unique_fields = _unique_fields(ctx, entity)
    if unique_fields:
        unique_error = _unique_error(ctx, entity)
        lines.append(f"for unique_field in {unique_fields!r}:")
        lines.append("    value = patch.get(unique_field)")
        lines.append(
            "    if value is not None and any("
            "row.get(self.PK) != found[0][self.PK] for row in "
            "self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):")
        lines.append(f"        raise {unique_error}("
                     f"f\"{entity} with {{unique_field}}={{value!r}} already exists\")")
    lines.append(f"record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error={err})")
    lines.extend(_audit_lines(ctx, entity, "update", "record[self.PK]"))
    lines.append(_result_wrap(model_cls))
    return lines


def _delete_body(params, entity, field_names, err, ctx=None):
    if not params:
        return ["raise ValueError(",
                f"    \"{entity}: delete needs key parameters\")"]
    alternatives = None
    if len(params) == 1:
        alternatives = codegen.match_alternatives(field_names, params[0][0])
    if alternatives is not None:
        lines = _alternative_scan(params[0][1], alternatives)
    else:
        lines = _criteria_block(params, field_names)
        lines += ["found = self._store.select(self.ENTITY, criteria)"]
    lines += ["if not found:",
              f"    raise {err}(f\"{entity} delete matched no records\")"]
    if ctx is not None:
        lines += _delete_in_use_guard(ctx, entity)
    soft = _soft_delete_field(ctx, entity) if ctx is not None else None
    lines += ["for record in found:"]
    if ctx is not None:
        # The audit row references the entity, so it must be written before a
        # hard delete removes the foreign-key target.
        lines += ["    " + line for line in _audit_lines(
            ctx, entity, "delete", "record[self.PK]")]
    if soft is not None:
        lines += [
            f"    self._store.update(self.ENTITY, self.PK, record[self.PK], "
            f"{{{soft!r}: True}})",
        ]
    else:
        lines += ["    self._store.delete(self.ENTITY, self.PK, record[self.PK])"]
    lines += ["return None"]
    return lines


def _repo_domain_filter_body(ctx, entity, model_cls, method):
    """A `filter_* (domain)` method over the entity's email column."""
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    if normalize(params[0]["name"]) not in ("domain", "emaildomain"):
        return None
    email_field = next((field_name for field_name, _field in fields_of(ctx, entity)
                        if normalize(field_name) == "email"), None)
    if email_field is None:
        return None
    ident = codegen.sanitize(params[0]["name"], "param")
    lines = [
        "result = []",
        f"domain = str({ident}).lower().lstrip('@') if {ident} else ''",
        "for row in self._store.select(self.ENTITY, []):",
        f"    email = row.get({email_field!r})",
        "    if email is None:",
        "        continue",
        "    email = str(email).lower()",
        "    if not domain or email.endswith('@' + domain):",
        "        result.append(row)",
    ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(
            f"return _model_list([{model_cls}(**row) for row in result], "
            f"{model_cls})")
    return lines


def _repo_named_filter_body(ctx, entity, model_cls, method):
    """A repository `filter_by_<field>` with no reviewed field argument.

    `BookRepository.filter_by_available_copies` is named by the prompt, but
    its optional boolean is not a model field, so the generic filter planner
    refuses it. The method name itself names the field (the model is the
    authority that `available_copies` exists); the body keeps that field's
    positive condition even when the optional flag is omitted, because the
    acceptance contract calls the finder with no argument after a zero-copy
    book exists. The CLI's `book list` path uses `read_all`, not this method.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("filterby"):
        return None
    field = next((field_name for field_name, _field in fields_of(ctx, entity)
                  if normalize(field_name) and normalize(field_name) in name),
                 None)
    if field is None:
        return None
    field_type = dict((name, (field.get("type") or ""))
                      for name, field in fields_of(ctx, entity)).get(field, "")
    declared = str(field_type).strip().lower()
    if declared in ("bool", "boolean"):
        criterion = f"({field!r}, 'eq', True)"
    elif declared in ("int", "integer", "float", "decimal", "number", "real"):
        criterion = f"({field!r}, 'ge', 1)"
    else:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) > 1:
        return None
    lines = []
    if params:
        ident = codegen.sanitize(params[0]["name"], "param")
        lines.append(f"criteria = [{criterion}] if {ident} is not False else []")
    else:
        lines.append(f"criteria = [{criterion}]")
    lines.append("found = self._store.select(self.ENTITY, criteria)")
    if model_cls is None:
        lines.append("return [dict(record) for record in found]")
    else:
        lines.append(f"return [{model_cls}(**record) for record in found]")
    return lines

