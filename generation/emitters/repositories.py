"""Repository emitter and mechanical repository body patterns."""

import re

from kernel import codegen
from kernel.consistency.naming import normalize

from generation.constants import STORE_CONTRACT
from generation.context import _match_entry, fields_of, model_of, primary_key_of
from generation.emitters.models import _field_default

from kernel.extraction import repairs as extraction_repairs
from kernel.extraction.contracts import contract_for
from generation.emitters.shared import (
    _comparison_phrase, _docstring, _error_named, _is_date_type,
    _name_tokens, _qualify, _record, _registered_error, _return_of,
    _signature, _verb_tokens, method_error, _Unmappable,
)
from generation.patterns.slots import (
    _collection_return, _complete_slots, _field_vocabulary, _required_slots,
    _slot_date_role, _slot_fk_param, _slot_pattern, _slots_usable,
    SERVICE_BUDGET_SLOTS, SLOT_REQUIREMENTS,
)
from generation.relations import _unique_error, _unique_fields, _unique_groups


def emit_repositories(ctx, stats):
    """Repository classes with mechanical bodies."""
    lines = ['"""Repositories over an in-memory Store, one class per persistence port.',
             "",
             "CRUD, reads and filters run for real. Anything else raises",
             "NotImplementedError with its work order — an aggregate or guard body",
             "is specified by its pattern, not invented here.",
             '"""',
             "",
             "from typing import Any, Dict, List, Optional, Tuple, Union",
             "",
             "import datetime",
             "",
             "import models",
             "import errors",
             "from store import Store, match_criterion",
             "",
             "",
             "def _record_values(data, field_names):",
             '    """A dataclass or dict entity argument as a `{field: value}` dict."""',
             "    if data is None:",
             "        return {}",
             "    if isinstance(data, dict):",
             "        return {name: data.get(name) for name in field_names}",
             "    return {name: getattr(data, name, None) for name in field_names}",
             "",
             "",
             "def _model_list(records, model_cls):",
             '    """Model objects from records, deduplicated by stable id."""',
             "    out = []",
             "    seen = set()",
             "    if records is None:",
             "        records = []",
             "    elif isinstance(records, dict) or isinstance(records, (str, bytes)) \\",
             "            or not hasattr(records, '__iter__'):",
             "        records = [records]",
             "    for record in records:",
             "        if isinstance(record, dict):",
             "            key = record.get('id')",
             "            item = model_cls(**record)",
             "        else:",
             "            key = getattr(record, 'id', None)",
             "            item = record",
             "        if key is not None:",
             "            if key in seen:",
             "                continue",
             "            seen.add(key)",
             "        out.append(item)",
             "    return out",
             ""]
    for repo in ctx["repositories"]:
        entity = repo.get("entity")
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        pk = primary_key_of(ctx, entity)
        model_cls = None
        if model_of(ctx, entity):
            model_cls = f"models.{codegen.sanitize(entity, 'Model')}"
        field_names = [name for name, _ in fields_of(ctx, entity)]
        fk_checks = _fk_checks(ctx, entity)
        fk_literal = "[" + ", ".join(
            f'("{f}", "{t}", "{tf}", {e})' for f, t, tf, e in fk_checks) + "]"
        lines += ["", "", f"class {cls}:",
                  f'    ENTITY = "{entity}"',
                  f'    PK = "{pk}"',
                  "",
                  "    def __init__(self, store):",
                  "        self._store = store",
                  ""]
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, detail = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]), ctx["entity_names"])
            fname = codegen.sanitize(method["name"], "method")
            declaration, params = _signature(method, ctx["entity_names"])
            returns = _return_of(method, ctx["entity_names"])
            pattern, slots = _slot_pattern(ctx, holder, method)
            if pattern is not None and _slots_usable(pattern, slots, method, True):
                field_types = {name: (field.get("type") or "")
                               for name, field in fields_of(ctx, entity)}
                body = _repo_slot_body(ctx, entity, model_cls, field_types,
                                       method, pattern, slots)
                if body is not None:
                    slot_detail = ", ".join(
                        f"{slot}={slots[slot]}"
                        for slot in SLOT_REQUIREMENTS.get(pattern, ())
                        if slots.get(slot) not in (None, ""))
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[{pattern} via answered slots: {slot_detail}]"""']
                    lines.extend("        " + line if line else "" for line in body)
                    stats["implemented"] += 1
                    _record(stats, holder, method["name"], strategy, True,
                            f"slots:{pattern}")
                    continue
            paginated = _repo_pagination_body(ctx, entity, model_cls, method)
            if paginated is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical pagination]"""']
                lines.extend("        " + line if line else "" for line in paginated)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "pagination")
                continue
            domain_filter = _repo_domain_filter_body(ctx, entity, model_cls,
                                                     method)
            if domain_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[FILTER_BY_EMAIL_DOMAIN]"""']
                lines.extend("        " + line if line else "" for line in domain_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "email domain filter")
                continue
            named_filter = _repo_named_filter_body(ctx, entity, model_cls,
                                                   method)
            if named_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          f'[FILTER_BY_NAMED_FIELD: {method["name"]}]"""']
                lines.extend("        " + line if line else "" for line in named_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "named field filter")
                continue
            relation_lookup = _repo_relation_lookup_body(
                ctx, entity, model_cls, method)
            if relation_lookup is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[lookup through a named relation]"""']
                lines.extend("        " + line if line else ""
                             for line in relation_lookup)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "relation lookup")
                continue
            two_hop = _repo_two_hop_filter_body(
                ctx, entity, model_cls, method)
            if two_hop is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[filters through one intermediate relation]"""']
                lines.extend("        " + line if line else "" for line in two_hop)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "two-hop filter")
                continue
            text_search = _repo_text_search_body(
                ctx, entity, model_cls, method)
            if text_search is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical text search]"""']
                lines.extend("        " + line if line else "" for line in text_search)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "text search")
                continue
            boolean_filter = _repo_named_boolean_filter_body(
                ctx, entity, model_cls, method, holder)
            if boolean_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical boolean filter]"""']
                lines.extend("        " + line if line else "" for line in boolean_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "boolean filter")
                continue
            top_selling = _repo_top_selling_body(ctx, entity, method)
            if top_selling is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical top-selling report]"""']
                lines.extend("        " + line if line else "" for line in top_selling)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "top-selling report")
                continue
            association = _repo_association_body(ctx, entity, method)
            if association is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical join association]"""']
                lines.extend("        " + line if line else "" for line in association)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "join association")
                continue
            mark_state = _repo_mark_state_body(ctx, entity, method)
            if mark_state is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical named state update]"""']
                lines.extend("        " + line if line else "" for line in mark_state)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "named state update")
                continue
            log_operation = _repo_log_operation_body(
                ctx, entity, model_cls, method)
            if log_operation is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical audit insert]"""']
                lines.extend("        " + line if line else ""
                             for line in log_operation)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "audit insert")
                continue
            capacity_check = _repo_capacity_check_body(ctx, entity, method)
            if capacity_check is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical capacity check]"""']
                lines.extend("        " + line if line else "" for line in capacity_check)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "capacity check")
                continue
            count_by = _repo_count_by_field_body(ctx, entity, method)
            if count_by is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count by field]"""']
                lines.extend("        " + line if line else "" for line in count_by)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "count by field")
                continue
            containment = _repo_containment_filter_body(
                ctx, entity, model_cls, method)
            if containment is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical contained-name filter]"""']
                lines.extend("        " + line if line else "" for line in containment)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "contained-name filter")
                continue
            related = _repo_related_collection_body(
                ctx, entity, model_cls, method)
            if related is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical parent + children]"""']
                lines.extend("        " + line if line else "" for line in related)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "parent + children")
                continue
            check_stock = _repo_check_stock_body(ctx, entity, model_cls, method)
            if check_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock check]"""']
                lines.extend("        " + line if line else "" for line in check_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock check")
                continue
            cancel_stock = _repo_cancel_stock_body(ctx, entity, model_cls, method)
            if cancel_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical cancel with stock restoration]"""']
                lines.extend("        " + line if line else "" for line in cancel_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "cancel stock restoration")
                continue
            low_stock = _repo_low_stock_body(ctx, entity, model_cls, method)
            if low_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical low-stock scan]"""']
                lines.extend("        " + line if line else "" for line in low_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "low-stock scan")
                continue
            stock_summary = _repo_stock_summary_body(ctx, entity, method)
            if stock_summary is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock summary]"""']
                lines.extend("        " + line if line else ""
                             for line in stock_summary)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock summary")
                continue
            stock_value = _repo_stock_value_body(ctx, entity, model_cls, method)
            if stock_value is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock value]"""']
                lines.extend("        " + line if line else "" for line in stock_value)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock value")
                continue
            utilization = _repo_utilization_body(ctx, entity, method)
            if utilization is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical utilization]"""']
                lines.extend("        " + line if line else "" for line in utilization)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "utilization")
                continue
            period_sum = _repo_period_sum_body(ctx, entity, method)
            if period_sum is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical period sum]"""']
                lines.extend("        " + line if line else "" for line in period_sum)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "period sum")
                continue
            top_categories = _repo_top_categories_body(ctx, entity, method)
            if top_categories is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical top categories]"""']
                lines.extend("        " + line if line else "" for line in top_categories)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "top categories")
                continue
            lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:"]
            query_fields, query_model, query_table = field_names, model_cls, "self.ENTITY"
            target = _query_entity(ctx, method, entity)
            if target is not None and strategy in ("crud:read_all", "crud:filter"):
                query_fields = [name for name, _ in fields_of(ctx, target)]
                query_model = f"models.{codegen.sanitize(target, 'Model')}"
                query_table = repr(target)
            try:
                body = _repo_body(ctx, strategy, detail, method, params, entity,
                                  query_model, query_fields, pk, fk_literal,
                                  table=query_table,
                                  contract=contract_for(ctx.get("contracts") or [],
                                                        holder, method["name"]))
            except _Unmappable as stuck:
                detail = f"parameter {stuck.param!r} maps to no field"
                body = None
            if body is None:
                lines += [f'        """{_docstring(method.get("description"))} '
                          f'[{strategy}: {detail}]"""',
                          "        raise NotImplementedError(",
                          f'            "{cls}.{fname}: {strategy}: {detail}")']
                stats["stubs"] += 1
                stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
                _record(stats, holder, method["name"], strategy, False, detail)
                continue
            lines.append(f'        """{_docstring(method.get("description"))} [{strategy}: {detail}]"""')
            lines.extend("        " + line if line else "" for line in body)
            if strategy.startswith("crud:"):
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True, "crud")
            else:
                stats["stubs"] += 1
                stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
                _record(stats, holder, method["name"], strategy, False, detail)
    return "\n".join(lines) + "\n"


def _fk_checks(ctx, entity):
    """`[(field, target_entity, target_field, ErrorOrNone)]` for a model's FKs."""
    checks = []
    for name, field in fields_of(ctx, entity):
        foreign = field.get("foreign_key")
        if not isinstance(foreign, dict) or not foreign.get("target_entity"):
            continue
        err = _registered_error(ctx, foreign["target_entity"])
        checks.append((name, foreign["target_entity"],
                       foreign.get("target_field") or "id",
                       f"errors.{codegen.sanitize(err)}" if err else "None"))
    return checks


def _query_entity(ctx, method, entity):
    """The declared entity a query reads, when it is not this repo's own.

    `AuthorRepository.find_books_by_author -> List[Book]` reads Book: the
    return type names the table, and the borrowed parameters (`author_id`)
    are Book fields. A return type naming several declared entities is
    ambiguous and refuses (None).
    """
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    targets = [name for name in ctx["entity_names"]
               if isinstance(name, str)
               and normalize(name) in words
               and normalize(name) != normalize(entity)]
    if len(targets) != 1:
        return None
    target = targets[0]
    if model_of(ctx, target) is None:
        return None
    return target


def _read_one_names_entity_error(ctx, method, entity):
    """Whether a lookup's declared failure actually belongs to this entity.

    `BudgetRepository.read_one` carried `CategoryNotFoundError` because a
    budget has a category foreign key, but a missing budget is not a missing
    category. With no budget-specific not-found class, the lookup returns
    None; the caller decides (an add_expense with no budget simply has no
    limit).
    """
    if _registered_error(ctx, entity):
        return True
    wanted = normalize(entity or "")
    return any(wanted and wanted in normalize(name)
               for name in method.get("raises") or []
               if isinstance(name, str))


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


def _repo_related_collection_body(ctx, entity, model_cls, method):
    """Return a parent and the child rows that point to it.

    The shape is `get_parent_with_children(parent_id) ->
    tuple[Parent, list[Child]]`; the child FK and both model classes are in
    the model graph, so the body is mechanical.
    """
    returns = str(method.get("return_type") or "")
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns))
    normalized = {normalize(word) for word in words}
    child = next((name for name in ctx.get("entity_names") or []
                  if normalize(name) in normalized
                  and normalize(name) != normalize(entity)), None)
    if child is None or "list" not in returns.lower() \
            or "tuple" not in returns.lower():
        return None
    child_model = model_of(ctx, child)
    if child_model is None:
        return None
    foreign = next((field.get("name") for field in child_model.get("fields") or []
                    if isinstance(field, dict)
                    and isinstance(field.get("foreign_key"), dict)
                    and normalize(field["foreign_key"].get("target_entity") or "")
                    == normalize(entity)), None)
    if foreign is None:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    key = codegen.sanitize(params[0], "param")
    error = _registered_error(ctx, entity)
    parent_error = f"errors.{codegen.sanitize(error)}" if error else "None"
    parent_cls = model_cls or f"models.{codegen.sanitize(entity)}"
    child_cls = f"models.{codegen.sanitize(child)}"
    return [
        f"parent = self._store.get(self.ENTITY, self.PK, {key}, error={parent_error})",
        f"rows = self._store.select({child!r}, [({foreign!r}, 'eq', {key})])",
        f"return ({parent_cls}(**parent), [{child_cls}(**row) for row in rows])",
    ]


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


def _repo_named_boolean_filter_body(ctx, entity, model_cls, method,
                                    holder=None):
    """A list read filtered by the one boolean field its name mentions.

    A recorded criterion answer owns the decision: if the slot body refused
    an ungrounded value, this name-only fallback must not replace the refusal
    with a hardcoded `True`. The name match is word-shaped, not a raw
    substring, so `unflagged` is not read as `flagged`.
    """
    record = ctx.get("slots", {}).get((holder, method.get("name")))
    answered = record.get("slots") if isinstance(record, dict) else None
    if isinstance(answered, dict) and (
            "criterion_field" in answered or "criterion_value" in answered):
        return None
    name = normalize(method.get("name") or "")
    name_tokens = set(_name_tokens(method.get("name") or ""))
    fields = [field for field_name, field in fields_of(ctx, entity)
              if isinstance(field, dict)
              and str(field.get("type") or "").lower() in ("bool", "boolean")]

    def mentions(field_name):
        for token in _name_tokens(field_name):
            if not token or token in _BOOLEAN_FIELD_STOPWORDS:
                continue
            if token in name_tokens:
                return True
            start = 0
            while True:
                index = name.find(token, start)
                if index < 0:
                    break
                prefix = name[:index]
                if not prefix.endswith(_BOOLEAN_NEGATIONS):
                    return True
                start = index + 1
        return False

    matches = [field for field in fields if mentions(field.get("name"))]
    if len(matches) != 1:
        return None
    field = matches[0].get("name")
    rows = f"[({field!r}, 'eq', True)]"
    if model_cls is None:
        return [f"return self._store.select(self.ENTITY, {rows})"]
    return [f"return _model_list(self._store.select(self.ENTITY, {rows}), {model_cls})"]


def _repo_top_selling_body(ctx, entity, method):
    """Top products by total quantity sold, using Sale->Product ids."""
    name = normalize(method.get("name") or "")
    if "top" not in name or not ("sell" in name or "sold" in name):
        return None
    returns = str(method.get("return_type") or "")
    target = next((item for item in ctx.get("entity_names") or []
                   if item and normalize(item) in normalize(returns)), None)
    if not target:
        return None
    sale_fields = {normalize(field.get("name")): field.get("name")
                   for _n, field in fields_of(ctx, entity)
                   if isinstance(field, dict) and field.get("name")}
    product_id = sale_fields.get("productid") or sale_fields.get("product_id")
    quantity = sale_fields.get("quantity")
    if not product_id or not quantity:
        return None
    target_pk = primary_key_of(ctx, target)
    return [
        "totals = {}",
        "for sale in self._store.select(self.ENTITY, []):",
        f"    product_id = sale.get({product_id!r})",
        f"    totals[product_id] = totals.get(product_id, 0) + (sale.get({quantity!r}) or 0)",
        "ordered = sorted(totals, key=lambda key: totals[key], reverse=True)[:10]",
        "products = []",
        "for product_id in ordered:",
        f"    row = self._store.get({target!r}, {target_pk!r}, product_id)",
        "    if row is not None:",
        f"        products.append(models.{codegen.sanitize(target)}(**row))",
        "return products",
    ]


def _repo_association_body(ctx, entity, method):
    """Create a join row for `associate_<a>_with_<b>`."""
    name = normalize(method.get("name") or "")
    if not any(name.startswith(prefix) for prefix in
               ("associate", "attach", "link", "connect")):
        return None
    fks = [field for field_name, field in fields_of(ctx, entity)
           if isinstance(field, dict)
           and isinstance(field.get("foreign_key"), dict)]
    if len(fks) < 2:
        return None
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params:
        return None
    values = []
    check = []
    for field in fks[:2]:
        field_name = field.get("name")
        param = next((item for item in params
                      if normalize(item) == normalize(field_name)), None)
        if param is None:
            param = next((item for item in params
                          if normalize(item).endswith(
                              normalize(field_name).replace("id", ""))),
                         None)
        if param is None:
            continue
        ident = codegen.sanitize(param, "param")
        values.append(f"if {ident} is not None: values[{field_name!r}] = {ident}")
        target = field["foreign_key"].get("target_entity")
        target_pk = field["foreign_key"].get("target_field")
        if target and target_pk:
            check.append((field_name, target, target_pk, None))
    if not values:
        return None
    lines = ["values = {}"]
    lines += values
    lines += [
        f"self._store.add(self.ENTITY, self.PK, values, check_fk={check!r})",
        "return None",
    ]
    return lines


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


def _repo_log_operation_body(ctx, entity, model_cls, method):
    """Insert one audit/log row from a named custom repository method."""
    name = normalize(method.get("name") or "")
    if not any(word in name for word in ("log", "audit", "record")):
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    fields = {name: field for name, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")}
    values = []
    for param in params:
        if param not in fields:
            return None
        values.append(f"{param!r}: {codegen.sanitize(param, 'param')}")
    for field_name, field in fields.items():
        if field_name in params or field.get("primary_key") or field.get("nullable"):
            continue
        if normalize(field_name) in ("timestamp", "createdat", "loggedat"):
            values.append(f"{field_name!r}: datetime.datetime.now()")
        elif _field_default(ctx, field) is not None:
            values.append(f"{field_name!r}: {_field_default(ctx, field)}")
        else:
            return None
    return [
        f"self._store.add(self.ENTITY, self.PK, {{{', '.join(values)}}}, check_fk=[])",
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


def _repo_low_stock_body(ctx, entity, model_cls, method):
    """Products below their category's reorder threshold."""
    name = normalize(method.get("name") or "")
    if "low" not in name or "stock" not in name:
        return None
    if method.get("params"):
        return None
    fields = fields_of(ctx, entity)
    stock = next((field_name for field_name, field in fields
                  if isinstance(field, dict)
                  and any(token in normalize(field_name)
                          for token in ("stock", "quantity", "qty"))),
                 None)
    if stock is None:
        return None
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    threshold = None
    if relation is not None:
        relation_name, relation_field = relation
        parent = relation_field["foreign_key"]["target_entity"]
        threshold = next((field_name for field_name, field in fields_of(ctx, parent)
                          if isinstance(field, dict)
                          and ("threshold" in normalize(field_name)
                               or "reorder" in normalize(field_name))), None)
    if relation is None or threshold is None:
        # No category reorder threshold is declared; use a conservative
        # default rather than refusing the report the prompt asks for.
        lines = [
            "threshold = 10",
            "result = []",
            "for row in self._store.select(self.ENTITY, []):",
            f"    stock = row.get({stock!r})",
            "    if stock is not None and stock < threshold:",
            "        result.append(row)",
        ]
        if model_cls is None:
            lines.append("return result")
        else:
            lines.append(
                f"return _model_list([{model_cls}(**row) for row in result], "
                f"{model_cls})")
        return lines
    parent_pk = primary_key_of(ctx, parent)
    lines = [
        f"parents = self._store.select({parent!r}, [])",
        f"thresholds = {{row[{parent_pk!r}]: row[{threshold!r}] for row in parents}}",
        "result = []",
        "for row in self._store.select(self.ENTITY, []):",
        f"    parent_id = row.get({relation_name!r})",
        "    threshold = thresholds.get(parent_id)",
        f"    stock = row.get({stock!r})",
        "    if stock is not None and threshold is not None and stock < threshold:",
        "        result.append(row)",
    ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in result], {model_cls})")
    return lines


def _repo_stock_summary_body(ctx, entity, method):
    """Total stock quantity, optionally for one product key."""
    name = normalize(method.get("name") or "")
    if "stock" not in name or not any(
            word in name for word in ("summary", "total", "count")):
        return None
    stock = next((name for name, field in fields_of(ctx, entity)
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    if stock is None:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if params:
        key = params[0]
        return [
            f"record = self._store.get(self.ENTITY, self.PK, {codegen.sanitize(key, 'param')})",
            "return (record or {}).get(" + repr(stock) + ", 0)",
        ]
    return [
        "total = 0",
        "for row in self._store.select(self.ENTITY, []):",
        f"    total += row.get({stock!r}) or 0",
        "return total",
    ]


def _repo_stock_value_body(ctx, entity, model_cls, method):
    """Stock value, either per category or as one total."""
    name = normalize(method.get("name") or "")
    if "stock" not in name or "value" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if params and any(normalize(param) not in ("id", "key") for param in params):
        return None
    fields = fields_of(ctx, entity)
    price = next((field_name for field_name, field in fields
                  if isinstance(field, dict)
                  and ("price" in normalize(field_name)
                       or "cost" in normalize(field_name))), None)
    stock = next((field_name for field_name, field in fields
                  if isinstance(field, dict) and "stock" in normalize(field_name)),
                 None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if price is None or stock is None:
        return None
    if relation is None:
        return [
            "total = 0",
            "for row in self._store.select(self.ENTITY, []):",
            f"    total += (row.get({price!r}) or 0) * (row.get({stock!r}) or 0)",
            "return total",
        ]
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_pk = primary_key_of(ctx, parent)
    return [
        f"parents = self._store.select({parent!r}, [])",
        f"values = {{row[{parent_pk!r}]: 0 for row in parents}}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    parent_id = row.get({relation_name!r})",
        "    if parent_id is None:",
        "        continue",
        f"    values[parent_id] = values.get(parent_id, 0) + "
        f"(row.get({price!r}) or 0) * (row.get({stock!r}) or 0)",
        "return values",
    ]


def _repo_text_search_body(ctx, entity, model_cls, method):
    """Case-insensitive substring search over text fields and one relation name."""
    name = normalize(method.get("name") or "")
    if "search" not in name:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", method.get("return_type") or "")}
    if "list" not in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    param = next((item for item in params
                  if str(item.get("type") or "").lower()
                  in ("str", "string", "text")), None)
    if param is None:
        return None
    fields = fields_of(ctx, entity)
    text_fields = [field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and str(field.get("type") or "").lower() in
                   ("str", "string", "text")]
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if not text_fields:
        return None
    ident = codegen.sanitize(param["name"], "param")
    lines = [
        f"if not {ident}:",
        "    return []",
        f"query = str({ident}).lower()",
    ]
    parent_name = None
    if relation is not None:
        relation_name, relation_field = relation
        parent = relation_field["foreign_key"]["target_entity"]
        parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                            if isinstance(field, dict)
                            and normalize(field_name) == "name"), None)
        parent_pk = primary_key_of(ctx, parent)
        if parent_name is not None:
            lines += [
                f"parents = self._store.select({parent!r}, [])",
                f"names = {{row[{parent_pk!r}]: row[{parent_name!r}] for row in parents}}",
            ]
    values = [f"row.get({field_name!r})" for field_name in text_fields]
    if parent_name is not None and relation is not None:
        values.append(f"names.get(row.get({relation[0]!r}))")
    lines += [
        "result = []",
        "for row in self._store.select(self.ENTITY, []):",
        "    values = [" + ", ".join(values) + "]",
        "    if any(value is not None and query in str(value).lower() "
        "for value in values):",
        "        result.append(row)",
    ]
    price_field = next((field_name for field_name, field in fields
                        if isinstance(field, dict)
                        and str(field.get("type") or "").lower() in
                        ("int", "integer", "float", "double", "decimal",
                         "money", "number")
                        and "price" in normalize(field_name)), None)
    if price_field is not None:
        for extra in params:
            if extra is param:
                continue
            key = normalize(extra.get("name") or "")
            ident = codegen.sanitize(extra["name"], "param")
            if "min" in key:
                lines += [
                    f"if {ident} is not None:",
                    f"    result = [row for row in result if "
                    f"(row.get({price_field!r}) or 0) >= {ident}]",
                ]
            elif "max" in key:
                lines += [
                    f"if {ident} is not None:",
                    f"    result = [row for row in result if "
                    f"(row.get({price_field!r}) or 0) <= {ident}]",
                ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in result], {model_cls})")
    return lines


def _repo_count_by_field_body(ctx, entity, method):
    """Count records grouped by one categorical field."""
    name = normalize(method.get("name") or "")
    if "count" not in name:
        return None
    params = [item for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params and "total" in name:
        return ["return len(self._store.select(self.ENTITY, []))"]
    if params and any(normalize(item["name"]) not in ("id", "key") for item in params):
        return None
    fields = {normalize(field_name): field_name for field_name, field in fields_of(ctx, entity)
              if isinstance(field, dict)
              and str(field.get("type") or "").lower() in ("str", "string", "text")}
    field = max(
        (value for value in fields.values()
         if all(token in name for token in _verb_tokens(value))),
        key=len, default=None)
    if field is None:
        return None
    return [
        "counts = {}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    key = row.get({field!r})",
        "    if key is not None:",
        "        counts[key] = counts.get(key, 0) + 1",
        "return counts",
    ]


def _repo_containment_filter_body(ctx, entity, model_cls, method):
    """A list filter whose parameter is uniquely contained in a field name."""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", method.get("return_type") or "")}
    if "list" not in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    wanted = normalize(params[0]["name"])
    exact = [field_name for field_name, field in fields_of(ctx, entity)
             if isinstance(field, dict) and field.get("name")
             and normalize(field_name) == wanted]
    if exact:
        # An exact field match is the filter; a surrogate key containing the
        # same substring (`post_tag_id` for `tag_id`) is not.
        field = exact[0]
    else:
        fields = [field_name for field_name, field in fields_of(ctx, entity)
                  if isinstance(field, dict) and field.get("name")
                  and not field.get("primary_key")
                  and normalize(field_name) != wanted]
        matches = [field_name for field_name in fields
                   if wanted in normalize(field_name)]
        if len(matches) != 1:
            return None
        field = matches[0]
    ident = codegen.sanitize(params[0]["name"], "param")
    lines = ["criteria = []",
             f"if {ident} is not None:",
             f"    criteria.append(({field!r}, 'eq', {ident}))",
             "found = self._store.select(self.ENTITY, criteria)"]
    if model_cls is None:
        lines.append("return found")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in found], {model_cls})")
    return lines


def _repo_utilization_body(ctx, entity, method):
    """Percentage used from a parent capacity and the sum of its children."""
    if "utilization" not in normalize(method.get("name") or ""):
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    fields = fields_of(ctx, entity)
    capacity = next((name for name, field in fields
                     if isinstance(field, dict)
                     and ("capacity" in normalize(name)
                          or "limit" in normalize(name))), None)
    child = next((name for name in ctx["entity_names"]
                  if normalize(name) != normalize(entity)
                  and any(isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(entity)
                          for _n, field in fields_of(ctx, name))), None)
    if capacity is None or child is None:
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
    ident = codegen.sanitize(params[0]["name"], "param")
    pk = primary_key_of(ctx, entity)
    return [
        f"record = self._store.get(self.ENTITY, self.PK, {ident}, "
        f"error={_error_named(ctx, normalize(entity).lower()) or 'LookupError'})",
        f"used = sum(row.get({stock!r}) or 0 for row in "
        f"self._store.select({child!r}, [({fk!r}, 'eq', record[{pk!r}])]))",
        f"capacity = record.get({capacity!r}) or 0",
        "if not capacity:",
        "    return 0.0",
        "return float(used) / capacity * 100.0",
    ]


def _repo_period_sum_body(ctx, entity, method):
    """Monthly-by-category or yearly-by-month spending totals."""
    name = normalize(method.get("name") or "")
    if "spending" not in name and "summary" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict) and "date" in normalize(field_name)), None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)), None)
    if amount is None or date is None:
        return None
    ident = codegen.sanitize(params[0], "param")
    if "monthly" in name and "category" in name and relation is not None:
        relation_name, _ = relation
        return [
            "totals = {}",
            "for row in self._store.select(self.ENTITY, []):",
            f"    date = str(row.get({date!r}) or '')[:10]",
            f"    if not date.startswith(str({ident})):",
            "        continue",
            f"    key = row.get({relation_name!r})",
            "    if key is None:",
            "        continue",
            f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
            "return totals",
        ]
    if "yearly" in name and "summary" in name:
        return [
            "totals = {}",
            "for row in self._store.select(self.ENTITY, []):",
            f"    date = str(row.get({date!r}) or '')[:10]",
            f"    if not date.startswith(str({ident})):",
            "        continue",
            "    key = date[:7]",
            f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
            "return dict(sorted(totals.items()))",
        ]
    return None


def _repo_top_categories_body(ctx, entity, method):
    """Top spending categories for a date range, with category names."""
    name = normalize(method.get("name") or "")
    if "top" not in name or "categor" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 2:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict) and "date" in normalize(field_name)), None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if amount is None or date is None or relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                        if isinstance(field, dict)
                        and normalize(field_name) == "name"), None)
    parent_pk = primary_key_of(ctx, parent)
    if parent_name is None:
        return None
    start, end = (codegen.sanitize(item, "param") for item in params)
    return [
        f"start = str({start})[:10] if {start} is not None else ''",
        f"end = str({end})[:10] if {end} is not None else ''",
        "totals = {}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    date = str(row.get({date!r}) or '')[:10]",
        "    if start and date < start:",
        "        continue",
        "    if end and date > end:",
        "        continue",
        f"    key = row.get({relation_name!r})",
        "    if key is None:",
        "        continue",
        f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
        f"parents = self._store.select({parent!r}, [])",
        f"names = {{row[{parent_pk!r}]: row[{parent_name!r}] for row in parents}}",
        "return sorted([(key, names.get(key), total) "
        "for key, total in totals.items()], key=lambda item: (-item[2], item[0]))",
    ]


def _repo_relation_lookup_body(ctx, entity, model_cls, method):
    """A unique lookup by a related entity's name plus a field of this one.

    `get_product_by_category_and_name(category_name, product_name)` reads the
    Category row by name, then the Product by `category_id` and `name`.  The
    data model carries both steps, so the body is derived, not guessed.
    """
    if codegen.classify_crud(method.get("name") or "") in (
            "create", "update", "delete"):
        return None
    returns = method.get("return_type") or ""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if normalize(entity) not in words or "list" in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    own_fields = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    relation_for = {}
    for name, field in fields_of(ctx, entity):
        if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict):
            target = field["foreign_key"].get("target_entity")
            if target:
                relation_for[normalize(target)] = (name, target)
    criteria = []
    relation_used = False
    for param in params:
        raw = param["name"]
        ident = codegen.sanitize(raw, "param")
        target = next((key for key in relation_for
                       if normalize(raw).startswith(key)), None)
        if target is not None:
            relation_used = True
            fk_name, parent = relation_for[target]
            parent_field = next((field_name for field_name, field in fields_of(ctx, parent)
                                 if isinstance(field, dict)
                                 and normalize(field_name) in normalize(raw)
                                 and normalize(field_name) != normalize(fk_name)), None)
            if parent_field is None:
                parent_field = next((field_name for field_name, field in fields_of(ctx, parent)
                                     if isinstance(field, dict)
                                     and normalize(field_name) == "name"), None)
            parent_pk = primary_key_of(ctx, parent)
            if parent_field is None:
                return None
            criteria.append((fk_name, ident, parent, parent_field, parent_pk))
            continue
        remainder = normalize(raw)
        if remainder.startswith(normalize(entity)):
            remainder = remainder[len(normalize(entity)):]
        own = own_fields.get(remainder)
        if own is None:
            return None
        criteria.append((own, ident, None, None, None))
    if not relation_used or not criteria:
        return None
    lines = ["criteria = []"]
    for field_name, ident, parent, parent_field, parent_pk in criteria:
        lines.append(f"if {ident} is not None:")
        if parent is None:
            lines.append(f"    criteria.append(({field_name!r}, 'eq', {ident}))")
        else:
            lines.append(
                f"    parent_rows = self._store.select({parent!r}, "
                f"[({parent_field!r}, 'eq', {ident})])")
            lines.append("    if not parent_rows:")
            lines.append("        return None")
            lines.append(
                f"    criteria.append(({field_name!r}, 'eq', "
                f"parent_rows[0][{parent_pk!r}]))")
    lines += ["found = self._store.select(self.ENTITY, criteria)",
              "if not found:",
              "    return None"]
    if model_cls is None:
        lines.append("return dict(found[0])")
    else:
        lines.append(f"return {model_cls}(**found[0])")
    return lines


def _repo_two_hop_filter_body(ctx, entity, model_cls, method):
    """A list query that reaches its entity through one intermediate FK.

    `CustomerRepository.find_invoices_by_customer_id` is Invoice -> Order ->
    Customer: the direct filter planner sees `customer_id` on no Invoice field.
    The model graph supplies both hops; the body reads the middle rows, then
    the target rows whose FK meets the middle key.
    """
    returns = method.get("return_type") or ""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" not in words:
        return None
    target = next((name for name in ctx["entity_names"]
                   if normalize(name) in words
                   and normalize(name) != normalize(entity)), None)
    if target is None or model_of(ctx, target) is None:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    related = normalize(params[0]["name"][:-3]) \
        if normalize(params[0]["name"]).endswith("id") else ""
    if not related:
        return None
    related_entity = next((name for name in ctx["entity_names"]
                           if normalize(name) == related), None)
    if related_entity is None:
        return None
    target_fks = [(name, field["foreign_key"].get("target_entity"))
                  for name, field in fields_of(ctx, target)
                  if isinstance(field, dict)
                  and isinstance(field.get("foreign_key"), dict)]
    for target_fk, middle in target_fks:
        if middle is None or normalize(middle) == normalize(related_entity):
            continue
        middle_fk = next((name for name, field in fields_of(ctx, middle)
                          if isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(related_entity)), None)
        if middle_fk is None:
            continue
        middle_pk = primary_key_of(ctx, middle)
        ident = codegen.sanitize(params[0]["name"], "param")
        target_cls = f"models.{codegen.sanitize(target, 'Model')}"
        lines = [
            f"middle_rows = self._store.select({middle!r}, [({middle_fk!r}, 'eq', {ident})])",
            f"middle_ids = {{row[{middle_pk!r}] for row in middle_rows}}",
            f"found = [row for row in self._store.select({target!r}, []) "
            f"if row.get({target_fk!r}) in middle_ids]",
        ]
        if model_cls is None:
            lines.append("return found")
        else:
            lines.append(f"return _model_list([{target_cls}(**row) for row in found], {target_cls})")
        return lines
    return None


def _repo_sort_body(ctx, method, entity, model_cls, field_names, params):
    """A mechanical list action sorted by one declared field."""
    name = normalize(method.get("name") or "")
    if "sort" not in name:
        return None
    if not field_names:
        return None
    sort_param = next((item for item in params
                       if "sort" in normalize(item[0])), None)
    direction_param = next((item for item in params
                            if any(word in normalize(item[0])
                                   for word in ("direction", "order", "desc"))), None)
    if sort_param is None:
        return None
    sort_ident = codegen.sanitize(sort_param[1], "param")
    direction_ident = (codegen.sanitize(direction_param[1], "param")
                       if direction_param is not None else None)
    lines = [
        f"allowed = {field_names!r}",
        f"field = {sort_ident} or {field_names[0]!r}",
        "if field not in allowed:",
        "    raise ValueError(f'cannot sort by {field!r}')",
    ]
    if direction_ident is not None:
        lines.append(f"reverse = str({direction_ident} or 'asc').lower().startswith('desc')")
    else:
        lines.append("reverse = False")
    lines += [
        "records = self._store.select(self.ENTITY, [])",
        f"return [{model_cls}(**row) for row in sorted(" if model_cls
        else "return [dict(row) for row in sorted(",
        "    records, key=lambda row: (row.get(field) is None, row.get(field)),",
        "    reverse=reverse)]",
    ]
    return lines


def _repo_body(ctx, strategy, detail, method, params, entity, model_cls, field_names, pk, fk_literal, table="self.ENTITY", contract=None):
    """The statement list of one repository method."""
    sort_body = _repo_sort_body(ctx, method, entity, model_cls, field_names, params)
    if sort_body is not None:
        return sort_body
    kind = strategy[5:] if strategy.startswith("crud:") else None
    err = method_error(ctx, method, entity)
    if kind == "create":
        return _create_body(ctx, method, params, entity, model_cls, field_names,
                            fk_literal, contract=contract)
    if kind == "read_one":
        lookup_err = err if _read_one_names_entity_error(ctx, method, entity) else None
        return _read_one_body(params, entity, model_cls, field_names, pk, lookup_err)
    if kind in ("read_all", "filter"):
        return _select_body(params, entity, model_cls, field_names, table=table, ctx=ctx)
    if kind == "update":
        return _update_body(ctx, method, params, entity, model_cls, field_names, err)
    if kind == "delete":
        return _delete_body(params, entity, field_names, err, ctx)
    name = method.get("name") if isinstance(method.get("name"), str) else "?"
    return ["raise NotImplementedError(",
            f'    "{entity}.{name}: {strategy}: {detail}")']


def _entity_params(params, entity_names, entity=None):
    """Split `(raw, ident, type)` params into `(entity_param|None, scalars)`."""
    entity_param = None
    scalars = []
    for raw, ident, ptype in params:
        mapping_for_entity = bool(
            entity and (codegen.is_mapping_type(ptype)
                        or codegen.is_dto_type(ptype))
            and normalize(str(ptype or "")).startswith(normalize(entity)))
        if entity_param is None and (
                codegen.is_entity_type(ptype, entity_names) or mapping_for_entity):
            entity_param = (raw, ident)
        else:
            scalars.append((raw, ident))
    return entity_param, scalars


def _result_wrap(model_cls):
    if model_cls is None:
        return "return record"
    return f"return {model_cls}(**record)"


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


def _criteria_block(params, field_names):
    """`criteria = [...]` with every parameter resolved to its field now.

    Parameters come as `(raw, ident[, type])`; `None` values are skipped.
    The mapping is the kernel's own (`match_param`), resolved at generation
    time: a parameter matching no field raises `_Unmappable`, so the caller
    emits a stub instead of a body that raises on every call.
    """
    lines = ["criteria = []"]
    for item in params:
        raw, ident = item[0], item[1]
        matched = codegen.match_param(field_names, raw)
        if matched is None:
            raise _Unmappable(raw)
        lines.append(f"if {ident} is not None:")
        lines.append(f"    criteria.append(({matched[0]!r}, {matched[1]!r}, {ident}))")
    return lines


def _alternative_scan(ident, alternatives):
    """Locate records through any of `ident`'s identity alternatives.

    `book_id_or_isbn` scans `id` and `isbn` and unions the hits; callers
    add their own uniqueness/strictness check on `found`.
    """
    return ["found = []",
            f"if {ident} is not None:",
            f"    for field, operator in {alternatives!r}:",
            f"        found.extend(self._store.select("
            f"self.ENTITY, [(field, operator, {ident})]))"]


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


def _names_primary_key(ctx, entity, field_names, param):
    """True when `param` resolves to the entity's primary-key field."""
    primary = {name for name, field in fields_of(ctx, entity)
               if field.get("primary_key")}
    matched = codegen.match_param(field_names, param)
    return bool(matched) and matched[0] in primary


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


def _soft_delete_field(ctx, entity):
    """The boolean flag that implements a requirements-declared soft delete."""
    text = str((ctx or {}).get("requirements") or "")
    if not re.search(r"soft[\s-]*delete", text, re.IGNORECASE):
        return None
    for name, field in fields_of(ctx, entity):
        if str(field.get("type") or "").lower() not in ("bool", "boolean"):
            continue
        if normalize(name) in ("isdeleted", "deleted", "isarchived", "archived"):
            return name
    return None


def _audit_target(ctx, entity):
    """The audit model and fields for create/update/delete side effects.

    Only a stated audit requirement enables this; the audit model must carry
    a foreign key to the changed entity, an operation field and a timestamp.
    A required field the generated code cannot fill makes the effect
    unrepresentable, so it is skipped rather than producing a failing insert.
    """
    text = str((ctx or {}).get("requirements") or "")
    if not re.search(r"\baudit\b", text, re.IGNORECASE):
        return None
    for model in (ctx or {}).get("models") or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        audit_name = model["name"]
        flat = normalize(audit_name)
        if audit_name == entity or ("audit" not in flat and not flat.endswith("log")):
            continue
        fields = {field.get("name"): field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")}
        foreign = next((name for name, field in fields.items()
                        if isinstance(field.get("foreign_key"), dict)
                        and normalize(field["foreign_key"].get("target_entity") or "")
                        == normalize(entity)), None)
        operation = next((name for name in fields
                          if normalize(name) in ("operation", "action", "event",
                                                 "operationtype")), None)
        timestamp = next((name for name in fields
                          if normalize(name) in ("timestamp", "createdat", "createddate")
                          or str(fields[name].get("type") or "").lower()
                          in ("datetime", "timestamp")), None)
        if foreign is None or operation is None or timestamp is None:
            continue
        filled = {foreign, operation, timestamp}
        required = {name for name, field in fields.items()
                    if not field.get("primary_key")
                    and field.get("nullable") is False
                    and field.get("default") is None}
        if not required <= filled:
            continue
        pk = next((name for name, field in fields.items()
                   if field.get("primary_key")), "id")
        return {"entity": audit_name, "pk": pk, "foreign": foreign,
                "operation": operation, "timestamp": timestamp}
    return None


def _audit_lines(ctx, entity, operation, key_expression):
    target = _audit_target(ctx, entity)
    if target is None:
        return []
    return [
        f"self._store.add({target['entity']!r}, {target['pk']!r}, "
        f"{{{target['operation']!r}: {operation!r}, "
        f"{target['foreign']!r}: {key_expression}, "
        f"{target['timestamp']!r}: datetime.datetime.now()}}, check_fk=[])",
    ]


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


def _repo_slot_body(ctx, entity, model_cls, field_types, method, pattern, slots):
    """An aggregate, threshold, or budget-check body from answered slots."""
    fname = method.get("name") if isinstance(method.get("name"), str) else "?"
    if pattern.startswith("AGGREGATE"):
        model = next((item for item in ctx.get("models") or []
                  if isinstance(item, dict) and item.get("name") == entity), None)
        return _repo_aggregate_body(entity, model_cls, method, fname, slots, model)
    if pattern == "THRESHOLD_SCAN":
        return _repo_threshold_body(entity, model_cls, field_types, method,
                                    fname, slots)
    if pattern == "BUDGET_OVERFLOW_GUARD":
        return _repo_budget_check_body(ctx, entity, method, fname, slots)
    if pattern == "FILTER_CRITERION":
        return _repo_criterion_body(ctx, entity, model_cls, field_types,
                                    method, fname, slots)
    return None


def _repo_criterion_body(ctx, entity, model_cls, field_types, method, fname,
                         slots):
    """A flat equality filter from an answered criterion.

    The literal must be grounded: True/False on a boolean field, or a value
    the invariants document for the field. An unverifiable literal refuses —
    the emitter falls back to the stub rather than inventing the constraint
    the method exists for.
    """
    field = slots.get("criterion_field")
    value = slots.get("criterion_value")
    if not isinstance(field, str) or not isinstance(value, str):
        return None
    ftype = str((field_types or {}).get(field) or "").strip().lower()
    if ftype in ("boolean", "bool"):
        if value not in ("True", "False"):
            return None
        literal = value
    else:
        if value not in _field_vocabulary(ctx, entity, field):
            return None
        literal = repr(value)
    lines = [f"criteria = [({field!r}, 'eq', {literal})]",
             "found = self._store.select(self.ENTITY, criteria)"]
    if model_cls is None:
        lines.append("return [dict(record) for record in found]")
    else:
        lines.append(f"return [{model_cls}(**record) for record in found]")
    return lines


def _repo_budget_check_body(ctx, entity, method, fname, slots):
    """True when the named budget question is true, else False.

    Reads the matching budget record (scope comes from the method's own
    parameters, mapped by name onto budget fields), totals the spending
    entity's scoped records, and compares. The name decides the polarity:
    `check_budget_exceeded` is True when spending is over the limit and
    False when there is no budget; `check_budget_status` is the opposite,
    True while spending stays within the limit. No budget record means no
    limit to exceed, so the exceeded form is False and the within form is
    True. Only `bool` returns are emitted — a status vocabulary would be
    invented — and every parameter must scope something, or the check is
    not this shape.
    """
    returns = normalize(method.get("return_type") or "")
    if returns not in ("bool", "boolean"):
        return None
    name = normalize(fname or "")
    exceeded = any(word in name for word in ("exceed", "overflow", "overbudget"))
    no_budget = "False" if exceeded else "True"
    verdict = (f"spent > limit if limit is not None else False"
               if exceeded else
               f"spent <= limit if limit is not None else True")
    spend_entity = slots.get("spend_entity")
    spend_fields = [name for name, _ in fields_of(ctx, spend_entity)]
    if not spend_fields:
        return None
    date_field = slots.get("date_field")
    target = slots.get("target_field")
    scope_lines = []
    spend_lines = []
    month_idents = []
    budget_fields = [name for name, _ in fields_of(ctx, entity)]
    for param in method.get("params") or []:
        if not isinstance(param, dict) or not param.get("name"):
            return None
        raw = param["name"]
        ident = codegen.sanitize(raw, "param")
        if normalize(raw) in ("month", "year"):
            field = next((name for name in budget_fields
                          if normalize(name) == normalize(raw)), None)
            if field is None:
                return None
            month_idents.append(ident)
            scope_lines.append(f"            if record.get({field!r}) == {ident}")
            spend_lines.append(
                f"    if not str(record.get({date_field!r}) or '').startswith({ident}):")
            spend_lines.append(f"        continue")
        elif any(normalize(raw) == normalize(name) for name in budget_fields):
            field = next(name for name in budget_fields
                         if normalize(name) == normalize(raw))
            scope_lines.append(f"            if record.get({field!r}) == {ident}")
            if any(normalize(raw) == normalize(name) for name in spend_fields):
                sfield = next(name for name in spend_fields
                              if normalize(name) == normalize(raw))
                spend_lines.append(f"    if record.get({sfield!r}) != {ident}:")
                spend_lines.append(f"        continue")
            else:
                return None
        else:
            return None
    lines = [
        f"budgets = self._store.select(self.ENTITY, [])",
        f"match = [record for record in budgets",
    ] + scope_lines + [
        f"]",
        f"if not match:",
        f"    return {no_budget}  # no budget record: no limit to exceed",
        f"limit = match[0].get({slots['limit_field']!r})",
        f"spent = 0",
        f"for record in self._store.select({spend_entity!r}, []):",
    ] + spend_lines + [
        f"    spent += record.get({target!r}) or 0",
        f"return {verdict}",
    ]
    if month_idents:
        guard = [f"if not ({' or '.join(month_idents)}):",
                 f"    raise ValueError(\"budget check needs a month scope: "
                 f"an empty month matches every record\")"]
        lines[0:0] = guard
    return lines


def _repo_aggregate_body(entity, model_cls, method, fname, slots, model=None):
    """SUM/COUNT/AVG/MIN/MAX over records matching the fk and date slices.

    A mapping return is a grouping aggregate, not a scalar total. The old
    emitter ignored the declared `Dict[...]` return and returned one number,
    so a body iterating its result crashed on `int.items()`. Group by the
    method's named dimension when it has one, by the date prefix for a
    summary, and by the first foreign key otherwise.
    """
    func = slots.get("aggregate_func")
    target = slots.get("target_field")
    fk_param = _slot_fk_param(method, slots.get("fk_field"))
    date_role = _slot_date_role(method)
    date_field = slots.get("date_field")
    annotation = str(method.get("return_type") or "")
    grouped = bool(re.search(r"\b(?:Dict|dict|Mapping|Map)\s*\[", annotation))
    group_field = None
    group_prefix = False
    if grouped:
        group_field = slots.get("fk_field")
        if not group_field:
            match = re.search(r"_by_([a-z][a-z0-9_]*)", str(method.get("name") or "").lower())
            if match:
                wanted = match.group(1)
                candidates = [field.get("name") for field in ((model or {}).get("fields") or [])
                              if isinstance(field, dict) and field.get("name")]
                group_field = next((name for name in candidates
                                    if normalize(name) == normalize(wanted)
                                    or normalize(name).startswith(normalize(wanted) + "id")),
                                   None)
        if not group_field and isinstance(date_role, tuple) \
                and date_role[0] == "prefix" \
                and any(word in str(method.get("name") or "").lower()
                        for word in ("summary", "yearly", "monthly", "report")):
            group_prefix = True
        if not group_field and not group_prefix:
            group_field = next((field.get("name") for field in ((model or {}).get("fields") or [])
                                if isinstance(field, dict) and field.get("foreign_key")),
                               None)
    lines = []
    if grouped:
        lines.append("result = {}")
    if not grouped:
        if func == "COUNT":
            lines.append("count = 0")
        elif func == "AVG":
            lines += ["total = 0", "count = 0"]
        elif func in ("MIN", "MAX"):
            lines.append("best = None")
        else:
            lines.append("total = 0")
    lines.append(f"for record in self._store.select(self.ENTITY, []):")
    if fk_param:
        lines.append(f"    if {codegen.sanitize(fk_param, 'param')} is not None and "
                     f"record.get({slots['fk_field']!r}) != {codegen.sanitize(fk_param, 'param')}:")
        lines.append(f"        continue")
    if isinstance(date_role, tuple) and date_role[0] == "range" and date_field:
        _, start_param, end_param = date_role
        start_ident = codegen.sanitize(start_param, "param")
        end_ident = codegen.sanitize(end_param, "param")
        lines.append(f"    if {start_ident} is not None and "
                     f"str(record.get({date_field!r}) or '') < str({start_ident}):")
        lines.append(f"        continue")
        lines.append(f"    if {end_ident} is not None and "
                     f"str(record.get({date_field!r}) or '') > str({end_ident}):")
        lines.append(f"        continue")
    elif isinstance(date_role, tuple) and date_role[0] == "prefix" and date_field:
        param = codegen.sanitize(date_role[1], "param")
        lines.append(f"    if {param} is not None and not "
                     f"str(record.get({date_field!r}) or '').startswith(str({param})):")
        lines.append(f"        continue")
    if grouped:
        if group_prefix:
            key_expr = f"str(record.get({date_field!r}) or '')[:7]"
        else:
            key_expr = f"record.get({group_field!r})"
        if func == "COUNT":
            lines.append(f"    key = {key_expr}")
            lines.append("    result[key] = result.get(key, 0) + 1")
        elif func == "AVG":
            lines.append(f"    key = {key_expr}")
            lines.append(f"    value = record.get({target!r}) or 0")
            lines.append("    total, count = result.get(key, (0, 0))")
            lines.append("    result[key] = (total + value, count + 1)")
        elif func in ("MIN", "MAX"):
            lines.append(f"    key = {key_expr}")
            lines.append(f"    value = record.get({target!r})")
            lines.append(f"    current = result.get(key)")
            if func == "MIN":
                lines.append("    result[key] = value if current is None or (value is not None and value < current) else current")
            else:
                lines.append("    result[key] = value if current is None or (value is not None and value > current) else current")
        else:
            lines.append(f"    key = {key_expr}")
            lines.append(f"    result[key] = result.get(key, 0) + (record.get({target!r}) or 0)")
        if func == "AVG":
            lines.append("return {key: (total / count) if count else 0 for key, (total, count) in result.items()}")
        else:
            lines.append("return result")
    else:
        if func == "COUNT":
            lines.append("    count += 1")
        elif func == "AVG":
            lines.append(f"    total += record.get({target!r}) or 0")
            lines.append("    count += 1")
        elif func == "MIN":
            lines.append(f"    value = record.get({target!r})")
            lines.append("    best = value if best is None or (value is not None and value < best) else best")
        elif func == "MAX":
            lines.append(f"    value = record.get({target!r})")
            lines.append("    best = value if best is None or (value is not None and value > best) else best")
        else:
            lines.append(f"    total += record.get({target!r}) or 0")
        if func == "COUNT":
            lines.append("return count")
        elif func == "AVG":
            lines.append("return (total / count) if count else 0")
        elif func in ("MIN", "MAX"):
            lines.append("return best")
        else:
            lines.append("return total")
    return lines


def _repo_threshold_body(entity, model_cls, field_types, method, fname, slots):
    """Records whose field crosses the threshold: param or today.

    Date-typed fields compare as ISO `YYYY-MM-DD` prefixes (lexicographic
    holds for both date strings and datetimes); anything else compares
    directly. Only `today` and real parameters can be thresholds — a literal
    would be an unreviewed constant, so the review never offers one.
    """
    field = slots.get("comparison_field")
    operator = slots.get("operator")
    threshold = slots.get("threshold")
    ops = {"<": "<", "<=": "<=", ">": ">", ">=": ">=", "=": "=="}
    symbol = ops.get(operator, "<")
    dated = (field_types.get(field) or "").strip().lower() in ("date", "datetime") \
        or threshold == "today"
    lines = []
    if threshold == "today":
        lines.append("bound = datetime.date.today().isoformat()")
    else:
        lines.append(f"bound = {codegen.sanitize(threshold, 'param')}")
    lines.append("out = []")
    lines.append(f"for record in self._store.select(self.ENTITY, []):")
    return_field = next((name for name, type_ in field_types.items()
                         if "return" in normalize(name)
                         and str(type_ or "").lower() in ("date", "datetime")),
                        None)
    if "overdue" in normalize(fname) and return_field is not None:
        # "Overdue" means two predicates: the due date has passed *and* the
        # loan has not been returned. THRESHOLD_SCAN names only the date
        # comparison, so the null-return half is emitted here; without it a
        # returned-but-late record would be reported as still overdue.
        lines.append(f"    if record.get({return_field!r}) is not None:")
        lines.append("        continue")
    if dated:
        lines.append(f"    key = str(record.get({field!r}) or '')[:10]")
        lines.append(f"    hit = key {symbol} str(bound)[:10]")
    else:
        lines.append(f"    value = record.get({field!r})")
        lines.append(f"    hit = value is not None and value {symbol} bound")
    lines.append(f"    if hit:")
    if model_cls is None:
        lines.append(f"        out.append(dict(record))")
    else:
        lines.append(f"        out.append({model_cls}(**record))")
    lines.append("return out")
    return lines


_BOOLEAN_FIELD_STOPWORDS = frozenset({"a", "an", "has", "is", "the", "was"})


_BOOLEAN_NEGATIONS = ("un", "not", "non")

