"""Repository query bodies: searches, aggregates and reports."""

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
    simple_int = normalize(method.get("return_type") or "") in (
        "int", "integer")
    if not params and ("total" in name or simple_int):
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


_BOOLEAN_FIELD_STOPWORDS = frozenset({"a", "an", "has", "is", "the", "was"})

_BOOLEAN_NEGATIONS = ("un", "not", "non")
