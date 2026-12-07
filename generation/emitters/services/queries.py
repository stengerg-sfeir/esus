"""Read-only service bodies: reports, searches, exports and aggregates."""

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
    _canonical_read_one, _entity_for_service, _param_for_entity, _tokens_for_report,
)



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


def _service_relational_search_body(ctx, method, params, returns):
    """Search a list by a repository filter, a parent customer, or a date range."""
    name = normalize(method.get("name") or "")
    if "search" not in name or not params or "list" not in normalize(returns):
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    target = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in words), None)
    if target is None:
        mentions = [
            (normalize(name).find(normalize(item)), item)
            for item in ctx.get("entity_names") or []
            if normalize(item) and normalize(item) in normalize(name)
        ]
        mentions = [item for item in mentions if item[0] >= 0]
        if mentions:
            target = min(mentions, key=lambda item: item[0])[1]
    if target is None:
        return None
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(target)),
                None)
    if repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or target, "Repository")
    service_params = {normalize(raw): ident for raw, ident, _kind in params}
    # Exact repository filter with the same parameters.
    for candidate in repo.get("methods") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        if codegen.classify_crud(candidate.get("name") or "") in (
                "create", "update", "delete"):
            continue
        if "list" not in normalize(candidate.get("return_type") or ""):
            continue
        candidate_params = {
            normalize(param.get("name")): param.get("name")
            for param in candidate.get("params") or []
            if isinstance(param, dict) and param.get("name")
        }
        if set(service_params) <= set(candidate_params):
            args = ", ".join(
                f"{codegen.sanitize(candidate_params[key], 'kw')}={ident}"
                for key, ident in service_params.items())
            return [f"return self._repos[{repo_cls!r}]."
                    f"{codegen.sanitize(candidate['name'], 'method')}({args})"]
    # Date range over the target's own date field.
    if len(params) == 2:
        date_field = next((field_name for field_name, field in fields_of(ctx, target)
                           if isinstance(field, dict)
                           and "date" in normalize(field_name)), None)
        read_all = next((item.get("name") for item in repo.get("methods") or []
                         if isinstance(item, dict)
                         and normalize(item.get("name") or "") in (
                             "readall", "listall")), None)
        if date_field and read_all:
            start, end = params[0][1], params[1][1]
            return [
                f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
                "result = []",
                "for record in records:",
                f"    value = getattr(record, {date_field!r}, None)",
                "    if value is None:",
                "        continue",
                "    text = str(value)[:10]",
                f"    if {start} is not None and text < str({start})[:10]:",
                "        continue",
                f"    if {end} is not None and text > str({end})[:10]:",
                "        continue",
                "    result.append(record)",
                "return result",
            ]
    # Parent chain: invoices by customer via orders.
    customer_param = next((ident for key, ident in service_params.items()
                           if key == "customerid"), None)
    if customer_param is None:
        return None
    parent = None
    parent_fk = None
    for field_name, field in fields_of(ctx, target):
        if not isinstance(field, dict) or not isinstance(field.get("foreign_key"), dict):
            continue
        candidate = normalize(field["foreign_key"].get("target_entity") or "")
        if candidate in {normalize(item) for item in ctx.get("entity_names") or []}:
            parent = next(item for item in ctx["entity_names"]
                          if normalize(item) == candidate)
            parent_fk = field_name
            break
    if parent is None:
        return None
    parent_repo = next((item for item in ctx.get("repositories") or []
                        if isinstance(item, dict)
                        and normalize(item.get("entity") or "") == normalize(parent)), None)
    if parent_repo is None:
        return None
    parent_read = next(
        (item.get("name") for item in parent_repo.get("methods") or []
         if isinstance(item, dict)
         and normalize(item.get("name") or "") in (
             "findbycustomerid", "getordersbycustomerid", "readbycustomerid")),
        None)
    child_read = next(
        (item.get("name") for item in repo.get("methods") or []
         if isinstance(item, dict)
         and normalize(item.get("name") or "") in (
             "findbyorderid", "getinvoicesbyorderid", "readbyorderid")),
        None)
    if parent_read is None or child_read is None:
        return None
    parent_pk = primary_key_of(ctx, parent)
    parent_cls = codegen.sanitize(
        parent_repo.get("interface_name") or parent, "Repository")
    lines = [
        f"parents = self._repos[{parent_cls!r}].{codegen.sanitize(parent_read, 'method')}({customer_param})",
        "result = []",
        "for parent in parents:",
        f"    child = self._repos[{repo_cls!r}].{codegen.sanitize(child_read, 'method')}(parent.{parent_pk})",
        "    if child is None:",
        "        continue",
        "    if isinstance(child, list):",
        "        result.extend(child)",
        "    else:",
        "        result.append(child)",
        "return result",
    ]
    return lines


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


def _service_search_all_fields_body(ctx, method, params, returns):
    """Search every declared text field when no repository finder covers it.

    A product-search requirement does not necessarily name the searched
    attribute (`search products` with a SKU in the fixture). The model fields
    are still authoritative: a query matches any text field, while an
    explicit parameter such as `category` filters its same-named field.
    """
    name = normalize(method.get("name") or "")
    if "search" not in name or not params or "list" not in normalize(returns):
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in words), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(entity)),
                None)
    read_all = next(
        (item.get("name") for item in (repo or {}).get("methods") or []
         if isinstance(item, dict)
         and codegen.classify_crud(item.get("name") or "") == "read_all"),
        None)
    if model is None or repo is None or read_all is None:
        return None
    fields = {
        normalize(field.get("name")): field.get("name")
        for field in model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
    }
    text_fields = [
        field.get("name") for field in model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
        and str(field.get("type") or "").lower() in
        ("str", "string", "text", "varchar")
    ]
    if not text_fields:
        return None
    mapped = []
    for raw, ident, _kind in params:
        key = normalize(raw)
        if key in ("query", "searchterm", "keyword", "term", "text"):
            mapped.append((ident, None))
            continue
        field = fields.get(key)
        if field is None:
            candidates = [raw_name for norm, raw_name in fields.items()
                          if norm.endswith(key) or key.endswith(norm)]
            if len(candidates) != 1:
                return None
            field = candidates[0]
        mapped.append((ident, field))
    repo_cls = codegen.sanitize(
        repo.get("interface_name") or entity, "Repository")
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "result = []",
        "for record in records:",
        "    row = record if isinstance(record, dict) else vars(record)",
    ]
    for ident, field in mapped:
        if field is None:
            checks = " or ".join(
                f"({ident}.casefold() in str(row.get({name!r}) or '').casefold())"
                for name in text_fields)
            lines += [
                f"    if {ident} is not None and not ({checks}):",
                "        continue",
            ]
        else:
            lines += [
                f"    if {ident} is not None and str(row.get({field!r})) != str({ident}):",
                "        continue",
            ]
    lines += ["    result.append(record)", "return result"]
    return lines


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

