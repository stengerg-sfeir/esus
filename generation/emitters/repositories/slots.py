"""Repository bodies emitted from answered pattern slots."""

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



def _repo_slot_body(ctx, entity, model_cls, field_types, method, pattern, slots):
    """An aggregate, threshold, or budget-check body from answered slots."""
    fname = method.get("name") if isinstance(method.get("name"), str) else "?"
    if pattern.startswith("AGGREGATE"):
        model = next((item for item in ctx.get("models") or []
                  if isinstance(item, dict) and item.get("name") == entity), None)
        return _repo_aggregate_body(
            ctx, entity, model_cls, method, fname, slots, model)
    if pattern == "THRESHOLD_SCAN":
        return _repo_threshold_body(entity, model_cls, field_types, method,
                                    fname, slots)
    if pattern == "BUDGET_OVERFLOW_GUARD":
        return _repo_budget_check_body(ctx, entity, method, fname, slots)
    if pattern == "FILTER_CRITERION":
        return _repo_criterion_body(ctx, entity, model_cls, field_types,
                                    method, fname, slots)
    return None


def _repo_aggregate_body(ctx, entity, model_cls, method, fname, slots, model=None):
    """SUM/COUNT/AVG/MIN/MAX over records matching the fk and date slices.

    A mapping return is a grouping aggregate, not a scalar total. The old
    emitter ignored the declared `Dict[...]` return and returned one number,
    so a body iterating its result crashed on `int.items()`. Group by the
    method's named dimension when it has one, by the date prefix for a
    summary, and by the first foreign key otherwise.

    A repository method on a parent entity can aggregate a child model's
    numeric field through the foreign key (StorageUnit totals ReagentBatch
    vial_count). When the answered target field is not on the repository
    entity, resolve the one related child model carrying that field and the
    foreign key, and select from that child table instead.
    """
    func = slots.get("aggregate_func")
    target = slots.get("target_field")
    source_entity = entity
    source_model = model
    own_fields = {
        field.get("name")
        for field in ((model or {}).get("fields") or [])
        if isinstance(field, dict) and field.get("name")
    }
    if target and target not in own_fields:
        children = []
        for candidate in ctx.get("models") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            fields = [field for field in candidate.get("fields") or []
                      if isinstance(field, dict) and field.get("name")]
            names = {field["name"] for field in fields}
            if target not in names:
                continue
            fk_matches_entity = any(
                isinstance(field.get("foreign_key"), dict)
                and normalize(field["foreign_key"].get("target_entity") or "")
                == normalize(entity)
                and (normalize(field.get("name") or "")
                     == normalize(slots.get("fk_field") or "")
                     or normalize(field["foreign_key"].get("target_entity") or "")
                     == normalize(entity))
                for field in fields)
            if not fk_matches_entity:
                continue
            # When a specific fk slot names this child's field, prefer it.
            exact_fk = any(
                normalize(field.get("name") or "")
                == normalize(slots.get("fk_field") or "")
                for field in fields)
            children.append((exact_fk, candidate))
        if len(children) == 1 or (
                children and sum(1 for exact, _ in children if exact) == 1):
            chosen = next(candidate for exact, candidate in children
                          if exact) if len(children) > 1 else children[0][1]
            source_entity = chosen["name"]
            source_model = chosen
    if target and source_model is not None and not any(
            isinstance(field, dict) and field.get("name") == target
            for field in source_model.get("fields") or []):
        return None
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
                candidates = [field.get("name") for field in ((source_model or {}).get("fields") or [])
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
            group_field = next((field.get("name") for field in ((source_model or {}).get("fields") or [])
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
    lines.append(f"for record in self._store.select({source_entity!r}, []):")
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

