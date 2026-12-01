"""Repository stock and capacity bodies."""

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



def _product_foreign_key(fields):
    """The field that points at a Product, not a join row's own key.

    A join model with a surrogate key (`order_product_id`) has a column whose
    name also ends in `productid`.  Prefer the declared foreign key; fall back
    to an unkeyed `*_product_id` column only when no FK metadata exists.
    """
    preferred = next(
        (field for field in fields
         if isinstance(field, dict)
         and isinstance(field.get("foreign_key"), dict)
         and normalize(field["foreign_key"].get("target_entity") or "")
         == "product"),
        None)
    if preferred is not None:
        return preferred
    return next(
        (field for field in fields
         if isinstance(field, dict) and not field.get("primary_key")
         and normalize(field.get("name") or "").endswith("productid")),
        None)


def _cancel_stock_plan(ctx, entity, method):
    """The model graph for a cancel operation that restores child stock.

    Returns the child model, its parent/product fields, the product model and
    stock field, or None when the graph does not prove that shape.
    """
    if "cancel" not in normalize(method.get("name") or ""):
        return None
    parent_model = model_of(ctx, entity)
    if parent_model is None:
        return None
    status_field = next((field.get("name") for field in parent_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in ("status", "state")),
                        None)
    if status_field is None:
        return None
    child = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [field for field in candidate.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        parent_fk = next((field for field in fields
                          if (isinstance(field.get("foreign_key"), dict)
                              and normalize(field["foreign_key"].get("target_entity") or "")
                              == normalize(entity))
                          or normalize(field.get("name") or "") == normalize(entity) + "id"), None)
        product_fk = _product_foreign_key(fields)
        quantity = next((field for field in fields
                         if normalize(field.get("name") or "") == "quantity"), None)
        if parent_fk and product_fk and quantity:
            child = candidate
            product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
                if isinstance(product_fk.get("foreign_key"), dict) else product_fk["name"][:-3]
            product = next((model for model in ctx.get("models") or []
                            if isinstance(model, dict)
                            and normalize(model.get("name") or "") == normalize(product_name or "")),
                           None)
            if product is None:
                continue
            stock = next((field.get("name") for field in product.get("fields") or []
                          if isinstance(field, dict)
                          and "stock" in normalize(field.get("name") or "")), None)
            if stock is None:
                continue
            return {
                "child": child["name"],
                "parent_fk": parent_fk["name"],
                "product_fk": product_fk["name"],
                "quantity": quantity["name"],
                "product": product["name"],
                "product_pk": primary_key_of(ctx, product["name"]),
                "stock": stock,
                "status": status_field,
            }
    return None


def _repo_cancel_stock_body(ctx, entity, model_cls, method):
    """Cancel a parent and restore each child line's product stock."""
    plan = _cancel_stock_plan(ctx, entity, method)
    if plan is None:
        return None
    params = [(param.get("name"), codegen.sanitize(param.get("name"), "param"))
              for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    key_param = params[0][1]
    parent_error = _registered_error(ctx, entity)
    product_error = _registered_error(ctx, plan["product"])
    parent = codegen.sanitize(entity, "entity")
    update_parent = (f"self._store.update(self.ENTITY, self.PK, {key_param}, "
                     f"{{{plan['status']!r}: 'cancelled'}})")
    if parent_error:
        get_parent = (f"self._store.get(self.ENTITY, self.PK, {key_param}, "
                      f"error=errors.{codegen.sanitize(parent_error)})")
    else:
        get_parent = f"self._store.get(self.ENTITY, self.PK, {key_param})"
    if product_error:
        get_product = (f"self._store.get({plan['product']!r}, {plan['product_pk']!r}, "
                       f"product_id, error=errors.{codegen.sanitize(product_error)})")
    else:
        get_product = (f"self._store.get({plan['product']!r}, "
                       f"{plan['product_pk']!r}, product_id)")
    lines = [
        f"{parent} = {get_parent}",
        f"if {parent} is None:",
        f"    raise errors.{codegen.sanitize(parent_error)}" if parent_error
        else "    return None",
        update_parent,
        f"lines = self._store.select({plan['child']!r}, "
        f"[({plan['parent_fk']!r}, 'eq', {key_param})])",
        "for line in lines:",
        f"    product_id = line.get({plan['product_fk']!r})",
        f"    quantity = line.get({plan['quantity']!r})",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = {get_product}",
        "    if product is None:",
        "        continue",
        f"    stock = product.get({plan['stock']!r}, 0) + quantity",
        f"    self._store.update({plan['product']!r}, {plan['product_pk']!r}, "
        f"product_id, {{{plan['stock']!r}: stock}})",
    ]
    if normalize(method.get("return_type") or "") in ("bool", "boolean"):
        lines.append("return True")
    return lines


def _repo_check_stock_body(ctx, entity, model_cls, method):
    """Check a product-id collection for positive stock.

    The same method is reached from a CLI with a comma-separated string and
    from a service with a list of ids. Accept both shapes instead of letting
    the model choose one and call `.split()` on the other.
    """
    name = normalize(method.get("name") or "")
    if "check" not in name or "stock" not in name:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1 or not normalize(params[0].get("name") or "").endswith("ids"):
        return None
    stock = next((name for name, field in fields_of(ctx, entity)
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    if stock is None:
        return None
    ids = codegen.sanitize(params[0].get("name"), "ids")
    product_error = _registered_error(ctx, entity) or "ProductNotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and "stock" in normalize(error.get("name") or "")
                        and "quantity" in normalize(error.get("description") or "")),
                       "ProductStockQuantityError")
    return [
        f"if isinstance({ids}, str):",
        f"    {ids} = [item for item in {ids}.split(',') if item.strip()]",
        f"for product_id in {ids} or []:",
        f"    product = self._store.get(self.ENTITY, self.PK, int(product_id), "
        f"error=errors.{codegen.sanitize(product_error)})",
        f"    if product.get({stock!r}) is None:",
        f"        raise errors.{codegen.sanitize(stock_error)}("
        f"f\"Product with id {{product_id}} has no stock quantity\")",
        f"    if product.get({stock!r}) <= 0:",
        f"        raise errors.{codegen.sanitize(stock_error)}("
        f"f\"Product with id {{product_id}} has insufficient stock quantity\")",
    ]


def _repo_mark_state_body(ctx, entity, method):
    """Set an entity's status/boolean field for a state-action method."""
    name = normalize(method.get("name") or "")
    parts = str(method.get("name") or "").lower().split("_")
    verb = parts[0] if parts else ""
    target = entity
    # A cancel that must restore stock has a more specific mechanical body;
    # leaving it here would emit only the status write and silently drop the
    # restoration the prompt names.
    if _cancel_stock_plan(ctx, target, method) is not None:
        return None
    field = None
    value = None
    if name.startswith("mark") and "as" in name:
        if "as" not in parts:
            return None
        state = "_".join(parts[parts.index("as") + 1:]).strip()
        target_name = "_".join(parts[1:parts.index("as")])
        target = next((item for item in ctx.get("entity_names") or []
                       if normalize(item) == normalize(target_name)), None)
        if not target or not state:
            return None
        model = model_of(ctx, target) or {}
        field = next((item.get("name") for item in model.get("fields") or []
                      if isinstance(item, dict)
                      and normalize(item.get("name") or "") in (
                          "status", "state", "availablestatus",
                          "availabilitystatus")), None)
        if not field:
            return None
        status_field = next((item for item in model.get("fields") or []
                             if isinstance(item, dict)
                             and item.get("name") == field), {})
        if str(status_field.get("type") or "").lower() in ("bool", "boolean"):
            value = str(state).lower() in ("available", "active", "true",
                                           "yes", "published")
        else:
            value = state
    elif verb in extraction_repairs._PROSE_STATE_ACTIONS:
        mapping = extraction_repairs._PROSE_STATE_ACTIONS[verb]
        field = next((field_name for field_name, _field in fields_of(ctx, target)
                      if normalize(field_name) in mapping), None)
        if field is None:
            return None
        value = mapping[normalize(field)]
    else:
        return None
    pk = primary_key_of(ctx, target)
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params:
        return None
    key = codegen.sanitize(params[0], "key")
    returns = normalize(method.get("return_type") or "")
    tail = "return True" if "bool" in returns else "return None"
    return [
        f"record = self._store.get({target!r}, {pk!r}, {key})",
        "if record is None:",
        f"    {tail}",
        f"self._store.update({target!r}, {pk!r}, record.get({pk!r}), "
        f"{{{field!r}: {value!r}}})",
        tail,
    ]


def _repo_capacity_check_body(ctx, entity, method):
    """Count child rows against a parent's capacity field."""
    name = normalize(method.get("name") or "")
    if "capacity" not in name or "check" not in name:
        return None
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if len(params) != 1:
        return None
    relation = next(((field_name, field) for field_name, field in fields_of(ctx, entity)
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if relation is None:
        return None
    fk_name, fk_field = relation
    parent = fk_field["foreign_key"]["target_entity"]
    parent_model = model_of(ctx, parent) or {}
    capacity = next((field.get("name") for field in parent_model.get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    if not capacity:
        return None
    parent_pk = primary_key_of(ctx, parent)
    key = codegen.sanitize(params[0], "key")
    return [
        f"event = self._store.get({parent!r}, {parent_pk!r}, {key})",
        "if event is None:",
        "    return False",
        f"used = len(self._store.select(self.ENTITY, [({fk_name!r}, 'eq', {key})]))",
        f"return used < (event.get({capacity!r}) or 0)",
    ]

