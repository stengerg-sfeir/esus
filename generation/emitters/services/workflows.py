"""Multi-step service bodies: stock, borrow, order and state transitions."""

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
    _canonical_read_one, _declared_primary_key, _entity_for_service, _model_param_field, _param_for_entity, _transition_precondition_lines,
)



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
    # The key parameter is the method's own evidence. A composite service name
    # such as `CustomerOrderService` contains several entities; picking the
    # first one made `update_order_status(order_id, status)` update a Customer.
    # Resolve the entity the id names first, then fall back to the service.
    entity = None
    stem = normalize(id_param[0])[:-2]
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) == stem), None)
    if entity is None:
        entity = _entity_for_service(ctx, service_name)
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


def _service_create_from_fields_body(ctx, service_name, method, params, returns):
    """Create through a repository when the method carries its writable fields."""
    name = normalize(method.get("name") or "")
    if not name.startswith(("add", "create", "new", "register")):
        return None
    mentions = [
        (name.find(normalize(item)), item)
        for item in ctx.get("entity_names") or []
        if normalize(item) and normalize(item) in name
    ]
    mentions = [item for item in mentions if item[0] >= 0]
    entity = min(mentions, key=lambda item: item[0])[1] if mentions else None
    if entity is None:
        entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(entity)),
                None)
    create = next((item for item in (repo or {}).get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "create"),
                  None)
    if model is None or repo is None or create is None:
        return None
    pk = primary_key_of(ctx, entity)
    writable = {normalize(field.get("name")): field.get("name")
                for field in model.get("fields") or []
                if isinstance(field, dict) and field.get("name")
                and not field.get("primary_key")}
    required = {normalize(field.get("name"))
                for field in model.get("fields") or []
                if isinstance(field, dict) and field.get("name")
                and not field.get("primary_key")
                and not field.get("nullable")
                and field.get("default") is None}
    params_by_name = {normalize(raw): ident for raw, ident, _kind in params}
    if not required <= set(params_by_name):
        return None
    args = []
    for key, raw in writable.items():
        if key in params_by_name:
            args.append(f"{codegen.sanitize(raw, 'kw')}={params_by_name[key]}")
    if not args:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    lines = [
        f"result = self._repos[{repo_cls!r}].{codegen.sanitize(create.get('name'), 'method')}({', '.join(args)})",
    ]
    if normalize(returns) in ("none", "nonetype", "void", ""):
        lines.append("return None")
    else:
        lines.append("return result")
    return lines


def _service_natural_key_crud_body(ctx, service_name, method, params, returns):
    """Update/delete by a documented unique field, resolving the real key.

    `update_book(isbn, ...)` and `delete_product(sku)` carry the natural key
    from the prompt; the repository writes by primary key. Read the entity,
    find the row whose unique field equals the argument, then call the
    repository with its key.
    """
    name = normalize(method.get("name") or "")
    verb = next((item for item in ("update", "delete", "remove")
                 if item in name), None)
    if verb is None:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(entity)),
                None)
    if model is None or repo is None:
        return None
    params_by_name = {normalize(raw): ident for raw, ident, _kind in params}
    primary_key = normalize(primary_key_of(ctx, entity))
    if primary_key in params_by_name \
            or normalize(entity) + "id" in params_by_name:
        return None
    unique = next(
        (field for field in model.get("fields") or []
         if isinstance(field, dict) and field.get("name")
         and field.get("unique") and not field.get("primary_key")
         and normalize(field["name"]) in params_by_name), None)
    if unique is None:
        by_match = re.search(
            r"\bby\s+([A-Za-z_][A-Za-z0-9_]*)",
            str(method.get("description") or ""), re.IGNORECASE)
        if by_match:
            wanted = normalize(by_match.group(1))
            unique = next(
                (field for field in model.get("fields") or []
                 if isinstance(field, dict) and field.get("name")
                 and normalize(field["name"]) == wanted
                 and not field.get("primary_key")
                 and normalize(field["name"]) in params_by_name), None)
    if unique is None:
        return None
    unique_name = unique["name"]
    key_ident = params_by_name[normalize(unique_name)]
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and normalize(item.get("name") or "") in (
                         "readall", "listall")), None)
    target = next((item.get("name") for item in repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == (
                       "update" if verb == "update" else "delete")), None)
    if read_all is None or target is None:
        return None
    error = _registered_error(ctx, entity)
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        f"record = next((item for item in records if (item.get({unique_name!r}) "
        f"if isinstance(item, dict) else getattr(item, {unique_name!r}, None)) "
        f"== {key_ident}), None)",
        "if record is None:",
        f"    raise errors.{codegen.sanitize(error)}" if error
        else "    raise ValueError('record not found')",
        f"record_id = record.get({pk!r}) if isinstance(record, dict) else getattr(record, {pk!r})",
    ]
    fields = {normalize(item.get("name")): item.get("name")
              for item in model.get("fields") or []
              if isinstance(item, dict) and item.get("name")}
    if verb == "update":
        update = next((item for item in repo.get("methods") or []
                       if isinstance(item, dict)
                       and normalize(item.get("name") or "") == normalize(target)), None)
        target_params = {
            normalize(item.get("name")) for item in (update or {}).get("params") or []
            if isinstance(item, dict) and item.get("name")
        }
        args = [f"{codegen.sanitize(pk, 'kw')}=record_id"]
        for key, raw in fields.items():
            if key == normalize(pk) or key == normalize(unique_name):
                continue
            if key in params_by_name and key in target_params:
                args.append(f"{codegen.sanitize(raw, 'kw')}={params_by_name[key]}")
        lines.append(
            f"result = self._repos[{repo_cls!r}].{codegen.sanitize(target, 'method')}({', '.join(args)})")
        if normalize(returns) in ("none", "nonetype", "void", ""):
            lines.append("return None")
        else:
            lines.append("return result")
    else:
        lines.append(
            f"self._repos[{repo_cls!r}].{codegen.sanitize(target, 'method')}({codegen.sanitize(pk, 'kw')}=record_id)")
        lines.append("return True" if "bool" in normalize(returns) else "return None")
    return lines


def _service_field_update_body(ctx, service_name, method, params, returns):
    """Set one scalar field of an entity by key from a second parameter."""
    name = normalize(method.get("name") or "")
    if not any(token in name for token in ("update", "set")) \
            or len(params) != 2:
        return None
    id_param = next(((raw, ident) for raw, ident, _kind in params
                     if normalize(raw).endswith("id")), None)
    value_param = next(((raw, ident) for raw, ident, _kind in params
                        if not normalize(raw).endswith("id")), None)
    if id_param is None or value_param is None:
        return None
    key = normalize(id_param[0])
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) == key[:-2]), None)
    entity = entity or _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((item for item in ctx.get("repositories") or []
                 if normalize(item.get("entity") or "") == normalize(entity)), None)
    read_one = _canonical_read_one(repo) if repo else None
    update = next((item.get("name") for item in (repo or {}).get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"),
                  None)
    if model is None or read_one is None or update is None:
        return None
    text = normalize(str(method.get("name") or "") + " "
                     + str(method.get("description") or ""))
    candidates = []
    for field_name, field in fields_of(ctx, entity):
        if not field_name or field.get("primary_key") \
                or isinstance(field.get("foreign_key"), dict):
            continue
        if normalize(field_name).endswith("at") or normalize(field_name) in (
                "createdat", "updatedat", "deletedat"):
            continue
        name_text = normalize(str(method.get("name") or ""))
        tokens = [normalize(token) for token in re.split(
            r"[^A-Za-z0-9]+", field_name) if len(normalize(token)) >= 3]
        if not any(token in name_text for token in tokens) \
                and normalize(field_name) not in name_text:
            continue
        score = (len(normalize(field_name))
                 if normalize(field_name) in name_text else 0)
        score += sum(1 for token in tokens if token in name_text)
        if score:
            candidates.append((score, field_name))
    if not candidates:
        return None
    best = max(candidates, key=lambda item: item[0])
    if sum(1 for item in candidates if item[0] == best[0]) != 1:
        return None
    field_name = best[1]
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    error = _registered_error(ctx, entity)
    validations = []
    field_type = normalize(next(
        (field.get("type") for name, field in fields_of(ctx, entity)
         if name == field_name), ""))
    if field_type in ("int", "integer", "float", "double", "decimal",
                      "number", "money"):
        validations = [
            f"if {value_param[1]} is not None and {value_param[1]} < 0:",
            "    raise ValueError('value must be non-negative')",
        ]
    return [
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one, 'method')}({id_param[1]})",
        "if record is None:",
        f"    raise errors.{codegen.sanitize(error)}" if error
        else "    raise ValueError('record not found')",
        *validations,
        f"result = self._repos[{repo_cls!r}].{codegen.sanitize(update, 'method')}({codegen.sanitize(pk, 'kw')}={id_param[1]}, {codegen.sanitize(field_name, 'kw')}={value_param[1]})",
        "return result" if normalize(returns) not in ("none", "nonetype", "void", "") else "return None",
    ]


def _service_field_read_body(ctx, service_name, method, params, returns):
    """Read one scalar field of an entity by its primary key.

    A capability such as `get_product_stock_status(product_id) -> int` is a
    read, not a contract: the entity comes from the id parameter, the field
    from the method's own name/description, and the repository's `read_one`
    does the lookup. Choosing the field by evidence keeps this generic; a
    method whose words do not identify one field stays a visible stub.
    """
    if len(params) != 1:
        return None
    raw_param, ident, _kind = params[0]
    key = normalize(raw_param)
    if not key.endswith("id"):
        return None
    entity = next(
        (item for item in ctx.get("entity_names") or []
         if normalize(item) == key[:-2]), None)
    entity = entity or _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((item for item in ctx.get("repositories") or []
                 if normalize(item.get("entity") or "") == normalize(entity)),
                None)
    if model is None or repo is None:
        return None
    read_one = next(
        (item for item in repo.get("methods") or []
         if isinstance(item, dict)
         and codegen.classify_crud(item.get("name") or "") == "read_one"),
        None)
    if read_one is None:
        return None
    text = normalize(
        str(method.get("name") or "") + " "
        + str(method.get("description") or ""))
    return_type = normalize(returns)
    if "[" in str(returns) or "list" in return_type or "dict" in return_type:
        return None
    numeric = any(token in return_type for token in (
        "int", "integer", "float", "double", "decimal", "number", "money"))
    boolean = return_type in ("bool", "boolean")
    if not (numeric or boolean or return_type in (
            "str", "string", "date", "datetime")):
        return None
    candidates = []
    for field_name, field in fields_of(ctx, entity):
        if not field_name or field.get("primary_key") \
                or isinstance(field.get("foreign_key"), dict):
            continue
        field_type = normalize(field.get("type"))
        if numeric and field_type not in (
                "int", "integer", "float", "double", "decimal", "number",
                "money"):
            continue
        if boolean and field_type not in ("bool", "boolean"):
            continue
        tokens = [normalize(token) for token in re.split(
            r"[^A-Za-z0-9]+", field_name) if len(normalize(token)) >= 3]
        score = (len(normalize(field_name))
                 if normalize(field_name) in text else 0)
        score += sum(1 for token in tokens if token in text)
        if score:
            candidates.append((score, field_name))
    if not candidates:
        return None
    best = max(candidates, key=lambda item: item[0])
    if sum(1 for item in candidates if item[0] == best[0]) != 1:
        return None
    field_name = best[1]
    call = (f"self._repos[{codegen.sanitize(repo.get('interface_name') or entity, 'Repository')!r}]"
            f".{codegen.sanitize(read_one.get('name'), 'method')}({ident})")
    lines = [
        f"record = {call}",
        "if isinstance(record, dict):",
        f"    value = record.get({field_name!r})",
        "else:",
        f"    value = getattr(record, {field_name!r}, None)",
    ]
    lines.append("return bool(value)" if boolean else "return value")
    return lines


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


def _service_simple_order_body(ctx, method, params, returns):
    """Create an Order whose payload is an items text field, not line rows."""
    name = normalize(method.get("name") or "")
    if not ("order" in name and any(token in name for token in (
            "create", "add"))):
        return None
    entity_names = ctx.get("entity_names") or []
    order = next((item for item in entity_names if normalize(item) == "order"),
                 None)
    if order is None:
        return None
    model = model_of(ctx, order)
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(order)),
                None)
    create = next((item for item in (repo or {}).get("methods") or []
                   if isinstance(item, dict)
                   and normalize(item.get("name") or "") == "create"), None)
    if model is None or repo is None or create is None:
        return None
    order_fields = {
        normalize(field.get("name")): field.get("name")
        for field in model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
    }
    items_field = next((raw for key, raw in order_fields.items()
                        if key in ("items", "orderitems", "lines")), None)
    if items_field is None:
        return None
    params_by_name = {normalize(raw): ident for raw, ident, _kind in params}
    items_ident = next((ident for key, ident in params_by_name.items()
                        if key in ("items", "orderitems", "lines")), None)
    if items_ident is None:
        return None
    customer = next((item for item in entity_names
                     if normalize(item) == "customer"), None)
    if customer is None:
        return None
    customer_model = model_of(ctx, customer)
    customer_repo = next((item for item in ctx.get("repositories") or []
                          if isinstance(item, dict)
                          and normalize(item.get("entity") or "") == normalize(customer)),
                         None)
    if customer_model is None or customer_repo is None:
        return None
    customer_key = next((field.get("name") for field in customer_model.get("fields") or []
                         if isinstance(field, dict) and field.get("primary_key")),
                        None)
    if customer_key is None:
        return None
    customer_fields = {
        normalize(field.get("name")): field.get("name")
        for field in customer_model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
    }
    id_param = next((ident for key, ident in params_by_name.items()
                     if key == normalize(customer) + "id"), None)
    customer_read = next(
        (item for item in customer_repo.get("methods") or []
         if isinstance(item, dict)
         and (normalize(item.get("name") or "") == "readone"
              if id_param else normalize(item.get("name") or "") in (
                  "readall", "listall"))), None)
    if customer_read is None:
        return None
    customer_repo_cls = codegen.sanitize(
        customer_repo.get("interface_name") or customer, "Repository")
    order_repo_cls = codegen.sanitize(
        repo.get("interface_name") or order, "Repository")
    customer_error = _registered_error(ctx, customer) or "ValueError"
    order_args = []
    target_params = {
        normalize(param.get("name")): param.get("name")
        for param in create.get("params") or []
        if isinstance(param, dict) and param.get("name")
    }
    if id_param:
        customer_expr = "customer_record"
        lookup = [
            f"customer_record = self._repos[{customer_repo_cls!r}]."
            f"{codegen.sanitize(customer_read.get('name'), 'method')}({id_param})",
            "if customer_record is None:",
            f"    raise errors.{codegen.sanitize(customer_error)}",
        ]
    else:
        lookup_args = []
        for key, raw in customer_fields.items():
            if key in params_by_name and key in {
                    normalize(param.get("name")) for param in
                    (customer_read or {}).get("params") or []
                    if isinstance(param, dict)}:
                lookup_args.append(f"{codegen.sanitize(raw, 'kw')}={params_by_name[key]}")
        if not lookup_args:
            return None
        lookup = [
            f"customers = self._repos[{customer_repo_cls!r}]."
            f"{codegen.sanitize(customer_read.get('name'), 'method')}({', '.join(lookup_args)})",
            "if not customers:",
            f"    raise errors.{codegen.sanitize(customer_error)}",
            "customer_record = customers[0]",
        ]
        customer_expr = "customer_record"
    for key, raw in target_params.items():
        if key == normalize(customer) + "id":
            order_args.append(
                f"{codegen.sanitize(raw, 'kw')}=getattr({customer_expr}, {customer_key!r})")
        elif key == normalize(items_field):
            order_args.append(
                f"{codegen.sanitize(raw, 'kw')}=(json.dumps({items_ident}) "
                f"if isinstance({items_ident}, list) else str({items_ident}))")
        elif key == "status":
            status = next((ident for key, ident in params_by_name.items()
                           if key == "status"), None)
            order_args.append(
                f"{codegen.sanitize(raw, 'kw')}=({status} or 'pending')"
                if status else f"{codegen.sanitize(raw, 'kw')}='pending'")
    lines = list(lookup)
    lines += [
        f"order = self._repos[{order_repo_cls!r}].{codegen.sanitize(create.get('name'), 'method')}({', '.join(order_args)})",
    ]
    if "order" in normalize(returns):
        lines.append("return order")
    elif "int" in normalize(returns):
        pk = primary_key_of(ctx, order)
        lines += [f"return order.get({pk!r}) if isinstance(order, dict) else getattr(order, {pk!r}, None)"]
    else:
        lines.append("return None")
    return lines



def _service_order_report_body(ctx, method, params, returns):
    """Report an order from the fields its models actually declare."""
    name = normalize(method.get("name") or "")
    if "report" not in name or "order" not in name \
            or "dict" not in normalize(returns):
        return None
    entities = ctx.get("entity_names") or []
    order = next((item for item in entities if normalize(item) == "order"),
                 None)
    lines_entity = next(
        (item for item in entities if normalize(item) == "orderline")
        or (item for item in entities if "orderline" in normalize(item)),
        None)
    if order is None or lines_entity is None:
        return None
    order_repo = next((item for item in ctx.get("repositories") or []
                        if isinstance(item, dict)
                        and normalize(item.get("entity") or "") == normalize(order)), None)
    lines_repo = next((item for item in ctx.get("repositories") or []
                        if isinstance(item, dict)
                        and normalize(item.get("entity") or "") == normalize(lines_entity)), None)
    if order_repo is None or lines_repo is None:
        return None
    read_order = _canonical_read_one(order_repo)
    order_key = next(
        (ident for raw, ident, _kind in params
         if normalize(raw) in ("orderid", normalize(primary_key_of(ctx, order)))),
        None)
    if read_order is None or order_key is None:
        return None
    line_read = next(
        (item for item in lines_repo.get("methods") or []
         if isinstance(item, dict)
         and normalize(item.get("name") or "").startswith(("readall", "listall",
                                                              "find", "get"))),
        None)
    if line_read is None:
        return None
    order_model = model_of(ctx, order) or {}
    lines_model = model_of(ctx, lines_entity) or {}
    order_fields = [field.get("name") for field in order_model.get("fields") or []
                    if isinstance(field, dict) and field.get("name")]
    line_fields = {normalize(field.get("name"))
                   for field in lines_model.get("fields") or []
                   if isinstance(field, dict) and field.get("name")}
    quantity = next((field for field in lines_model.get("fields") or []
                     if isinstance(field, dict)
                     and normalize(field.get("name") or "") == "quantity"), None)
    unit_price = next((field for field in lines_model.get("fields") or []
                       if isinstance(field, dict)
                       and normalize(field.get("name") or "") in
                       ("unitprice", "price")), None)
    if quantity is None:
        return None
    order_pk = primary_key_of(ctx, order)
    lines_param = next(
        (name for name in (line_read.get("params") or [])
         if isinstance(name, dict)
         and normalize(name.get("name") or "") in
         ("orderid", normalize(order_pk))),
        None)
    lines_call = codegen.sanitize(line_read.get("name"), "method")
    order_repo_cls = codegen.sanitize(
        order_repo.get("interface_name") or order, "Repository")
    lines_repo_cls = codegen.sanitize(
        lines_repo.get("interface_name") or lines_entity, "Repository")
    order_error = _registered_error(ctx, order) or "ValueError"
    if lines_param:
        lines_expr = (
            f"self._repos[{lines_repo_cls!r}].{lines_call}"
            f"({codegen.sanitize(lines_param.get('name'), 'kw')}={order_key})")
    else:
        lines_expr = (
            f"[line for line in self._repos[{lines_repo_cls!r}].{lines_call}() "
            f"if getattr(line, {order_pk!r}, None) == getattr(order, {order_pk!r}, None)]")
    body = [
        f"order = self._repos[{order_repo_cls!r}].{codegen.sanitize(read_order, 'method')}({order_key})",
        "if order is None:",
        f"    raise errors.{codegen.sanitize(order_error)}",
        f"order_lines = {lines_expr}",
        "if order_lines is None:",
        "    order_lines = []",
    ]
    if quantity is not None and unit_price is not None:
        body.append(
            "total_quantity = sum((getattr(line, "
            f"{quantity['name']!r}, 0) or 0) for line in order_lines)")
        body.append(
            "total_spent = sum((getattr(line, "
            f"{quantity['name']!r}, 0) or 0) * (getattr(line, "
            f"{unit_price['name']!r}, 0) or 0) for line in order_lines)")
    else:
        body.append("total_quantity = 0")
        body.append("total_spent = 0")
    fields_expr = ", ".join(
        f"{field!r}: getattr(order, {field!r}, None)" for field in order_fields)
    body.append(f"report = {{{fields_expr}}}")
    body.append("report['total_quantity'] = total_quantity")
    body.append("report['total_spent'] = total_spent")
    body.append("return report")
    return body


def _service_record_payment_body(ctx, service_name, method, params, returns):
    """Record a payment row after checking its invoice exists."""
    name = normalize(method.get("name") or "")
    if "payment" not in name or "record" not in name:
        return None
    entity = next((item for item in ctx.get("entity_names") or []
                   if "payment" in normalize(item)), None)
    invoice = next((item for item in ctx.get("entity_names") or []
                    if "invoice" in normalize(item)), None)
    if entity is None or invoice is None:
        return None
    entity_model = model_of(ctx, entity)
    entity_repo = next((item for item in ctx.get("repositories") or []
                        if isinstance(item, dict)
                        and normalize(item.get("entity") or "") == normalize(entity)), None)
    invoice_repo = next((item for item in ctx.get("repositories") or []
                         if isinstance(item, dict)
                         and normalize(item.get("entity") or "") == normalize(invoice)), None)
    if entity_model is None or entity_repo is None or invoice_repo is None:
        return None
    read_invoice = _canonical_read_one(invoice_repo)
    create = next((item for item in entity_repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "create"), None)
    if read_invoice is None or create is None:
        return None
    params_by_name = {normalize(raw): ident for raw, ident, _kind in params}
    fields = {normalize(field.get("name")): field.get("name")
              for field in entity_model.get("fields") or []
              if isinstance(field, dict) and field.get("name")
              and not field.get("primary_key")}
    invoice_key = next((ident for key, ident in params_by_name.items()
                        if key == "invoiceid"), None)
    if invoice_key is None:
        return None
    invoice_repo_cls = codegen.sanitize(invoice_repo.get("interface_name") or invoice, "Repository")
    entity_repo_cls = codegen.sanitize(entity_repo.get("interface_name") or entity, "Repository")
    invoice_error = _registered_error(ctx, invoice)
    args = []
    for key, raw in fields.items():
        if key in params_by_name:
            args.append(f"{codegen.sanitize(raw, 'kw')}={params_by_name[key]}")
    lines = [
        f"invoice = self._repos[{invoice_repo_cls!r}].{codegen.sanitize(read_invoice, 'method')}({invoice_key})",
        "if invoice is None:",
        f"    raise errors.{codegen.sanitize(invoice_error)}" if invoice_error
        else "    raise ValueError('invoice not found')",
        f"payment = self._repos[{entity_repo_cls!r}].{codegen.sanitize(create.get('name'), 'method')}({', '.join(args)})",
    ]
    if normalize(returns) in ("none", "nonetype", "void", ""):
        lines.append("return None")
    else:
        lines.append("return payment")
    return lines


def _service_external_fallback_body(ctx, method, params, returns):
    """Return locally available data when an external lookup degrades."""
    name = normalize(method.get("name") or "")
    if not any(word in name for word in ("retrieve", "fetch", "external")) \
            or "dict" not in normalize(returns) \
            and "mapping" not in normalize(returns):
        return None
    if len(params) != 1:
        return None
    raw, ident, _kind = params[0]
    key = normalize(raw)
    if not key.endswith("id"):
        return None
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) == key[:-2]), None)
    if entity is None:
        # No local model proves the external shape; graceful degradation is
        # still a valid, visible empty record rather than a stub.
        return ["return {}"]
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(entity)), None)
    read_one = _canonical_read_one(repo) if repo else None
    if repo is None or read_one is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one, 'method')}({ident})",
        "if record is None:",
        "    return {}",
        "return record if isinstance(record, dict) else vars(record)",
    ]


def _service_order_with_items_body(ctx, method, params, returns):
    """Create an Order plus its line items from a collection parameter.

    This is the `create_order(customer_id, order_items)` /
    `create_order_with_products(customer_id, products)` shape. The project's
    model graph proves the parent, line and product entities; the body validates
    the customer and stock, creates the order, creates one line per item and
    decrements stock. A JSON string is accepted at the CLI boundary because the
    adapter has one text token for a structured collection.
    """
    name = normalize(method.get("name") or "")
    if not ("order" in name and any(token in name for token in (
            "create", "add"))):
        return None
    return_text = normalize(str(method.get("return_type") or returns or ""))
    entity_names = ctx.get("entity_names") or []
    order = next((item for item in entity_names
                  if normalize(item) == "order"), None)
    if order is None:
        order = next((item for item in entity_names
                      if normalize(item) in normalize(name)), None)
    if order is None:
        return None
    order_model = model_of(ctx, order)
    order_pk = _declared_primary_key(ctx, order)
    order_repo = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "") == normalize(order)), None)
    if order_model is None or order_repo is None or order_pk is None:
        return None
    create_order = next((item for item in order_repo.get("methods") or []
                         if isinstance(item, dict)
                         and normalize(item.get("name") or "") == "create"), None)
    if create_order is None:
        return None
    order_params = {
        normalize(item.get("name")): item.get("name")
        for item in create_order.get("params") or []
        if isinstance(item, dict) and item.get("name")
    }
    customer = next((item for item in entity_names
                     if any(normalize(param.get("name") or "") in (
                         normalize(item) + "id", normalize(item))
                         for param in method.get("params") or []
                         if isinstance(param, dict))), None)
    if customer is None:
        return None
    customer_repo = next((repo for repo in ctx.get("repositories") or []
                          if isinstance(repo, dict)
                          and normalize(repo.get("entity") or "") == normalize(customer)), None)
    customer_read = _canonical_read_one(customer_repo) if customer_repo else None
    customer_read_method = next(
        (item for item in (customer_repo or {}).get("methods") or []
         if isinstance(item, dict) and item.get("name") == customer_read), None)
    if customer_repo is None or customer_read is None or customer_read_method is None:
        return None
    customer_param = next((param.get("name") for param in method.get("params") or []
                           if isinstance(param, dict)
                           and normalize(param.get("name") or "") == normalize(customer) + "id"), None)
    if customer_param is None:
        return None
    items_param = next((param.get("name") for param in method.get("params") or []
                        if isinstance(param, dict)
                        and any(token in normalize(param.get("type") or "")
                                for token in ("list", "dict", "array",
                                              "mapping", "[", "{"))), None)
    if items_param is None:
        return None
    line_model = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [field for field in candidate.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        parent_fk = next((field for field in fields
                          if int(field.get("primary_key") or 0) == 0
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity") or "")
                          == normalize(order)), None)
        product_fk = _product_foreign_key(fields)
        quantity = next((field for field in fields
                         if normalize(field.get("name") or "") == "quantity"), None)
        if parent_fk and product_fk and quantity:
            line_model = candidate
            break
    if line_model is None:
        return None
    line_repo = next((repo for repo in ctx.get("repositories") or []
                      if isinstance(repo, dict)
                      and normalize(repo.get("entity") or "") == normalize(line_model["name"])), None)
    create_line = next((item for item in (line_repo or {}).get("methods") or []
                        if isinstance(item, dict)
                        and normalize(item.get("name") or "") == "create"), None)
    if line_repo is None or create_line is None:
        return None
    line_params = {
        normalize(item.get("name")): item.get("name")
        for item in create_line.get("params") or []
        if isinstance(item, dict) and item.get("name")
    }
    product_fk = _product_foreign_key(line_model.get("fields") or [])
    product_name = ((product_fk or {}).get("foreign_key") or {}).get(
        "target_entity") if isinstance(product_fk, dict) else None
    if product_name is None:
        return None
    product_model = model_of(ctx, product_name)
    product_pk = _declared_primary_key(ctx, product_name)
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "") == normalize(product_name)), None)
    product_read = _canonical_read_one(product_repo) if product_repo else None
    product_read_method = next(
        (item for item in (product_repo or {}).get("methods") or []
         if isinstance(item, dict) and item.get("name") == product_read), None)
    product_update = next((item for item in (product_repo or {}).get("methods") or []
                           if isinstance(item, dict)
                           and codegen.classify_crud(item.get("name") or "") == "update"), None)
    stock = next((field_name for field_name, field in fields_of(ctx, product_name)
                  if isinstance(field, dict)
                  and "stock" in normalize(field_name)), None)
    if None in (product_model, product_pk, product_repo, product_read,
                product_read_method, product_update, stock):
        return None
    price = next((field_name for field_name, field in fields_of(ctx, product_name)
                  if isinstance(field, dict)
                  and "price" in normalize(field_name)), None)
    line_price = next((item for item in line_model.get("fields") or []
                       if isinstance(item, dict)
                       and normalize(item.get("name") or "") in (
                           "unitprice", "price", "lineprice")), None)
    order_date_param = next((param.get("name") for param in method.get("params") or []
                             if isinstance(param, dict)
                             and normalize(param.get("name") or "") == "orderdate"), None)
    status_param = next((param.get("name") for param in method.get("params") or []
                         if isinstance(param, dict)
                         and normalize(param.get("name") or "") == "status"), None)
    total_param = next((param.get("name") for param in method.get("params") or []
                        if isinstance(param, dict)
                        and normalize(param.get("name") or "") in (
                            "totalamount", "total", "amount")), None)
    customer_error = _registered_error(ctx, customer) or "CustomerNotFoundError"
    product_error = _registered_error(ctx, product_name) or "ProductNotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and ("stock" in normalize(error.get("name") or "")
                             or "insufficient" in normalize(error.get("name") or ""))),
                       "InsufficientStockError")
    customer_var = codegen.sanitize(customer, "record").lower()
    product_var = codegen.sanitize(product_name, "record").lower()
    read_param = next(
        (param.get("name") for param in product_read_method.get("params") or []
         if isinstance(param, dict) and param.get("name")), product_pk)
    customer_pk = primary_key_of(ctx, customer)
    customer_read_param = next(
        (param.get("name") for param in customer_read_method.get("params") or []
         if isinstance(param, dict) and param.get("name")), customer_pk)
    order_args = []
    for key, raw in order_params.items():
        if key == normalize(customer) + "id":
            order_args.append(f"{codegen.sanitize(raw, 'kw')}={customer_param}")
        elif key in ("orderdate", "createdat", "date"):
            value = (f"({order_date_param} or datetime.datetime.now())"
                     if order_date_param else "datetime.datetime.now()")
            order_args.append(f"{codegen.sanitize(raw, 'kw')}={value}")
        elif key == "status":
            value = (f"({status_param} or 'pending')"
                     if status_param else "'pending'")
            order_args.append(f"{codegen.sanitize(raw, 'kw')}={value}")
        elif key in ("totalamount", "total", "amount"):
            value = (f"({total_param} or 0)" if total_param else "0")
            order_args.append(f"{codegen.sanitize(raw, 'kw')}={value}")
    item_key = normalize(product_fk.get("name") or "product_id")
    quantity_key = "quantity"
    lines = [
        f"items = {items_param} or []",
        "if isinstance(items, str):",
        "    try:",
        "        items = json.loads(items)",
        "    except (TypeError, ValueError):",
        "        raise ValueError('order items must be a JSON list')",
        "if not isinstance(items, list):",
        "    raise ValueError('order items must be a list')",
        f"{customer_var} = self._repos[{codegen.sanitize(customer_repo.get('interface_name') or customer, 'Repository')!r}].{codegen.sanitize(customer_read, 'method')}({codegen.sanitize(customer_read_param, 'param')}={customer_param})",
        f"if {customer_var} is None:",
        f"    raise errors.{codegen.sanitize(customer_error)}",
        "for item in items:",
        f"    product_id = item.get({product_fk.get('name')!r}) if isinstance(item, dict) else None",
        "    quantity = item.get('quantity') if isinstance(item, dict) else None",
        f"    if product_id is None or quantity is None:",
        f"        raise ValueError('each order item needs {product_fk.get('name')} and quantity')",
        f"    {product_var} = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read, 'method')}({codegen.sanitize(read_param, 'param')}=product_id)",
        f"    if {product_var} is None:",
        f"        raise errors.{codegen.sanitize(product_error)}",
        "    if quantity <= 0:",
        "        raise ValueError('quantity must be positive')",
        f"    product_stock = {product_var}.get({stock!r}) if isinstance({product_var}, dict) else getattr({product_var}, {stock!r}, None)",
        "    if product_stock is not None and product_stock < quantity:",
        f"        raise errors.{codegen.sanitize(stock_error)}",
        f"order = self._repos[{codegen.sanitize(order_repo.get('interface_name') or order, 'Repository')!r}].{codegen.sanitize(create_order.get('name'), 'method')}({', '.join(order_args)})",
        "for item in items:",
        f"    product_id = item.get({product_fk.get('name')!r})",
        "    quantity = item.get('quantity')",
        f"    {product_var} = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read, 'method')}({codegen.sanitize(read_param, 'param')}=product_id)",
    ]
    line_args = []
    for key, raw in line_params.items():
        if key == normalize(order) + "id":
            line_args.append(f"{codegen.sanitize(raw, 'kw')}=order.{order_pk}")
        elif key == item_key:
            line_args.append(f"{codegen.sanitize(raw, 'kw')}=product_id")
        elif key == quantity_key:
            line_args.append(f"{codegen.sanitize(raw, 'kw')}=quantity")
        elif line_price is not None and key == normalize(line_price.get("name")):
            item_price = line_price.get("name")
            fallback = (f"({product_var}.get({price!r}) if isinstance({product_var}, dict) "
                        f"else getattr({product_var}, {price!r}, 0))" if price else "0")
            value = (f"(item.get({item_price!r}) if isinstance(item, dict) "
                     f"and item.get({item_price!r}) is not None else {fallback})")
            line_args.append(f"{codegen.sanitize(raw, 'kw')}={value}")
    lines.append(
        f"    self._repos[{codegen.sanitize(line_repo.get('interface_name') or line_model['name'], 'Repository')!r}].{codegen.sanitize(create_line.get('name'), 'method')}({', '.join(line_args)})")
    lines.append(
        f"    child_stock = {product_var}.get({stock!r}) if isinstance({product_var}, dict) else getattr({product_var}, {stock!r})")
    lines.append(
        f"    self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_update.get('name'), 'method')}({codegen.sanitize(product_pk, 'kw')}=product_id, {codegen.sanitize(stock, 'kw')}=child_stock - quantity)")
    order_id_expr = (f"order.get({order_pk!r}) if isinstance(order, dict) "
                     f"else getattr(order, {order_pk!r}, None)")
    if "int" in return_text and "order" not in return_text:
        lines += [f"order_id = {order_id_expr}", "return order_id"]
    elif "order" in return_text:
        lines.append("return order")
    else:
        lines.append("return None")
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

