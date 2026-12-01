"""Validation and guard-plan service bodies."""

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
    _aggregate_feed, _canonical_read_one, _entity_for_service, _guard_entity_param, _mechanical_creates, _resolve_budget_read, _usable_aggregates,
)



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

