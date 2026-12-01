"""Shared repository helpers: records, criteria, audit and ordering."""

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


def _names_primary_key(ctx, entity, field_names, param):
    """True when `param` resolves to the entity's primary-key field."""
    primary = {name for name, field in fields_of(ctx, entity)
               if field.get("primary_key")}
    matched = codegen.match_param(field_names, param)
    return bool(matched) and matched[0] in primary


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

