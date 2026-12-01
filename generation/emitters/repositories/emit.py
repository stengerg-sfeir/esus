"""Repository emitter: one class per persistence port."""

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
    _fk_checks, _query_entity, _read_one_names_entity_error, _repo_sort_body,
)
from .crud import (  # noqa: F401
    _create_body, _delete_body, _read_one_body, _repo_domain_filter_body, _repo_named_filter_body, _repo_pagination_body, _select_body, _update_body,
)
from .queries import (  # noqa: F401
    _repo_association_body, _repo_containment_filter_body, _repo_count_by_field_body, _repo_log_operation_body, _repo_low_stock_body, _repo_named_boolean_filter_body, _repo_period_sum_body, _repo_related_collection_body, _repo_relation_lookup_body, _repo_stock_summary_body, _repo_stock_value_body, _repo_text_search_body, _repo_top_categories_body, _repo_top_selling_body, _repo_two_hop_filter_body, _repo_utilization_body,
)
from .slots import (  # noqa: F401
    _repo_slot_body,
)
from .stock import (  # noqa: F401
    _repo_cancel_stock_body, _repo_capacity_check_body, _repo_check_stock_body, _repo_mark_state_body,
)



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

