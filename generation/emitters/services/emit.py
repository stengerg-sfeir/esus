"""Service emitter: one service class per port plus wrapper wiring."""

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
    _program_body, _read_one_target, _service_filter_plan, _service_filter_uses_dates,
)
from .crud import (  # noqa: F401
    _realized_delegate, _rename_target, _service_cancel_stock_delegate, _service_crud_wrapper, _service_delegate, _service_filter_body, _service_mapping_update_body, _service_plain_list_filter_body, _service_standard_read_body,
)
from .guards import (  # noqa: F401
    _service_capacity_guard_body, _service_guard_body, _service_guard_plan, _service_validate_borrow_body, _service_validate_collection_body, _service_validate_stock_body,
)
from .queries import (  # noqa: F401
    _service_aggregate_body, _service_availability_body, _service_available_list_body, _service_borrow_status_body, _service_count_all_body, _service_count_report_body, _service_detect_recurring_body, _service_export_csv_body, _service_export_json_body, _service_low_stock_body, _service_overdue_body, _service_related_filter_body, _service_relational_search_body, _service_search_all_fields_body, _service_search_delegate_body, _service_search_multi_body, _service_stock_report_body, _service_stock_value_body, _service_utilization_body,
)
from .workflows import (  # noqa: F401
    _service_assign_body, _service_assign_capacity_body, _service_borrow_body, _service_confirm_stock_body, _service_create_from_fields_body, _service_external_fallback_body, _service_field_read_body, _service_field_update_body, _service_natural_key_crud_body, _service_negative_stock_body, _service_notification_body, _service_order_report_body, _service_simple_order_body, _service_order_with_items_body, _service_place_order_body, _service_price_guard_body, _service_record_payment_body, _service_return_book_body, _service_stock_collection_body, _service_transition_body, _service_update_status_body,
)



def emit_services(ctx, repo_index, stats):
    """Service classes: same-name delegation or documented stubs."""
    port_names = {normalize(r.get("interface_name") or "") for r in ctx["repositories"]}
    date_filters = _service_filter_uses_dates(ctx, port_names)
    lines = ['"""Services. A method with the same name as a repository method delegates',
             "to it; anything else raises NotImplementedError with its work order.",
             '"""',
             "",
             "from typing import Any, Dict, List, Optional, Tuple, Union",
             "",
             "import calendar",
             "import csv",
             "import datetime",
             "import json",
             "",
             "import models",
             "import errors",
             "from store import match_criterion",
             "",
             "",
             "def _holds(actual, operator, expected):",
             '    """Twin of `store._holds`: the operators filter composition reuses."""',
             '    if operator == "eq":',
             "        return actual == expected",
             '    if operator == "ge":',
             "        return actual is not None and actual >= expected",
             '    if operator == "le":',
             "        return actual is not None and actual <= expected",
             '    if operator == "gt":',
             "        return actual is not None and actual > expected",
             '    if operator == "lt":',
             "        return actual is not None and actual < expected",
             '    raise ValueError(f"unknown operator {operator!r}")',
             ""]
    lines += ["",
              "def _as_date(value):",
              '    """Accept an ISO string or a date object; return a date or None."""',
              "    if value is None or isinstance(value, datetime.date):",
              "        return value",
              "    return datetime.date.fromisoformat(str(value))",
              ""]
    if date_filters:
        lines += ["",
                  "def _filter_value(value):",
                  '    """Dates compare as ISO text, the form the store keeps."""',
                  '    return value.isoformat() if hasattr(value, "isoformat") else value',
                  ""]
    emitted = set()
    atomic_extra = {}
    for service in ctx["services"]:
        name = service.get("service_name")
        if normalize(name) in port_names \
                or normalize(name).endswith("repository"):
            # A repository contract is implemented by repositories.py. When
            # persistence is skipped there is no port name to compare, but
            # the `*Repository` suffix still identifies the same layer.
            continue
        cls = codegen.sanitize(name, "Service")
        emitted.add(cls)
        lines += ["", "", f"class {cls}:",
                  "",
                  "    def __init__(self, repos):",
                  "        self._repos = repos",
                  ""]
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, detail = codegen.plan_method(
                method, _match_entry(ctx, name, method["name"]), ctx["entity_names"])
            fname = codegen.sanitize(method["name"], "method")
            declaration, params = _signature(method, ctx["entity_names"])
            returns = _return_of(method, ctx["entity_names"])
            program = (ctx.get("programs") or {}).get(
                (name, method["name"]))
            if isinstance(program, dict):
                program_body = _program_body(ctx, program)
                if program_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              '[reviewed program]"""']
                    lines.extend("        " + line if line else ""
                                 for line in program_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "reviewed program")
                    continue
            # A recognized state verb has a mechanical body. A compiled
            # contract must not replace it with a weaker assignment (the old
            # confirm contract appended `'confirmed'` to the current state).
            transition = _service_transition_body(ctx, name, method, params)
            if transition is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical state transition]"""']
                lines.extend("        " + line if line else ""
                             for line in transition)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "state transition")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            order_report = _service_order_report_body(
                ctx, method, params, returns)
            if order_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical order report]"""']
                lines.extend("        " + line if line else ""
                             for line in order_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "order report")
                continue
            payment = _service_record_payment_body(
                ctx, name, method, params, returns)
            if payment is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical payment]"""']
                lines.extend("        " + line if line else ""
                             for line in payment)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "payment")
                continue
            fallback = _service_external_fallback_body(
                ctx, method, params, returns)
            if fallback is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical external fallback]"""']
                lines.extend("        " + line if line else ""
                             for line in fallback)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "external fallback")
                continue
            natural_key = _service_natural_key_crud_body(
                ctx, name, method, params, returns)
            if natural_key is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical natural-key CRUD]"""']
                lines.extend("        " + line if line else ""
                             for line in natural_key)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "natural-key CRUD")
                continue
            early_field_update = _service_field_update_body(
                ctx, name, method, params, returns)
            if early_field_update is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical field update]"""']
                lines.extend("        " + line if line else ""
                             for line in early_field_update)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "field update")
                continue
            contract = contract_for(
                ctx.get("contracts") or [], name, method["name"])
            compiled, compile_reason = contract_compiler.compile_contract(
                contract, method, ctx)
            if compiled is not None:
                compiled_body = _program_body(ctx, compiled)
                if compiled_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[closed contract: {compile_reason}]"""']
                    lines.extend("        " + line if line else ""
                                 for line in compiled_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "closed-contract", True,
                            compile_reason)
                    continue
            validate_collection = _service_validate_collection_body(
                ctx, name, method, params, returns)
            if validate_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical collection validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "collection validation")
                continue
            return_book = _service_return_book_body(
                ctx, name, method, params, returns)
            if return_book is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical return]"""']
                lines.extend("        " + line if line else ""
                             for line in return_book)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "return book")
                continue
            capacity_guard = _service_capacity_guard_body(
                ctx, name, method, params, returns)
            if capacity_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical capacity guard]"""']
                lines.extend("        " + line if line else ""
                             for line in capacity_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "capacity guard")
                continue
            notification = _service_notification_body(method, params, returns)
            if notification is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical notification log]"""']
                lines.extend("        " + line if line else ""
                             for line in notification)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "notification log")
                continue
            simple_order = _service_simple_order_body(
                ctx, method, params, returns)
            if simple_order is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical simple order]"""']
                lines.extend("        " + line if line else ""
                             for line in simple_order)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "simple order")
                continue
            order_items = _service_order_with_items_body(
                ctx, method, params, returns)
            if order_items is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical order with items]"""']
                lines.extend("        " + line if line else ""
                             for line in order_items)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "order with items")
                continue
            place_order = _service_place_order_body(ctx, method, params, returns)
            if place_order is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical order placement]"""']
                lines.extend("        " + line if line else "" for line in place_order)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "order placement")
                # Placement writes an order, its lines and product stock;
                # wrap it in the store transaction like a multi-write contract.
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            availability = _service_availability_body(
                ctx, name, method, params, returns)
            if availability is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability check]"""']
                lines.extend("        " + line if line else ""
                             for line in availability)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability check")
                continue
            validate_borrow = _service_validate_borrow_body(
                ctx, name, method, params, returns)
            if validate_borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow validation")
                continue
            stock_collection = _service_stock_collection_body(
                ctx, name, method, params, returns)
            if stock_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock update]"""']
                lines.extend("        " + line if line else ""
                             for line in stock_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock update")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            borrow = _service_borrow_body(ctx, name, method, params, returns)
            if borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow + availability]"""']
                lines.extend("        " + line if line else "" for line in borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            validate_stock = _service_validate_stock_body(
                ctx, name, method, params, returns)
            if validate_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock validation")
                continue
            confirm_stock = _service_confirm_stock_body(
                ctx, name, method, params)
            if confirm_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical confirm + stock reservation]"""']
                lines.extend("        " + line if line else ""
                             for line in confirm_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "confirm stock reservation")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            create_fields = _service_create_from_fields_body(
                ctx, name, method, params, returns)
            if create_fields is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical create from fields]"""']
                lines.extend("        " + line if line else ""
                             for line in create_fields)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "create from fields")
                continue
            wrapper = _service_crud_wrapper(
                ctx, name, method, params, returns)
            if wrapper is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CRUD wrapper]"""']
                lines.extend("        " + line if line else "" for line in wrapper)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mechanical CRUD wrapper")
                continue
            count_report = _service_count_report_body(
                ctx, method, params, returns)
            if count_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count report]"""']
                lines.extend("        " + line if line else "" for line in count_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count report")
                continue
            stock_report = _service_stock_report_body(
                ctx, method, params, returns)
            if stock_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock report]"""']
                lines.extend("        " + line if line else "" for line in stock_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock report")
                continue
            plan = (ctx.get("method_plans") or {}).get((name, method["name"]))
            if plan and plan.get("strategy") == "mechanical" \
                    and str(plan.get("pattern") or "").startswith("AGGREGATE"):
                body = _service_aggregate_body(ctx, name, method, plan)
                if body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[{plan.get("pattern")} via extraction plan]"""']
                    lines.extend("        " + line if line else "" for line in body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "mechanical", True,
                            f"plan:{plan.get('pattern')}")
                    continue
            low_stock_body = _service_low_stock_body(
                ctx, method, params, returns, name)
            if low_stock_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical low-stock filter]"""']
                lines.extend("        " + line if line else ""
                             for line in low_stock_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "low-stock filter")
                continue
            stock_value = _service_stock_value_body(ctx, method, params, returns)
            if stock_value is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the stock-value aggregate]"""']
                lines.extend("        " + line if line else "" for line in stock_value)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock value delegation")
                continue
            mapping_update = _service_mapping_update_body(
                ctx, name, method, params)
            if mapping_update is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the mapping to the repository update]"""']
                lines.extend("        " + line if line else "" for line in mapping_update)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mapping update")
                continue
            export_csv = _service_export_csv_body(ctx, name, method, params, returns)
            if export_csv is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CSV export]"""']
                lines.extend("        " + line if line else "" for line in export_csv)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "csv export")
                continue
            export_json = _service_export_json_body(
                ctx, name, method, params, returns)
            if export_json is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical JSON export]"""']
                lines.extend("        " + line if line else ""
                             for line in export_json)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "json export")
                continue
            recurring = _service_detect_recurring_body(
                ctx, name, method, params, returns)
            if recurring is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical recurring detection]"""']
                lines.extend("        " + line if line else "" for line in recurring)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "recurring detection")
                continue
            overdue = _service_overdue_body(ctx, method, params, returns)
            if overdue is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical overdue read]"""']
                lines.extend("        " + line if line else "" for line in overdue)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "overdue read")
                continue
            count_all = _service_count_all_body(ctx, name, method, params)
            if count_all is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count]"""']
                lines.extend("        " + line if line else ""
                             for line in count_all)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count all")
                continue
            borrow_status = _service_borrow_status_body(
                ctx, name, method, params)
            if borrow_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow status]"""']
                lines.extend("        " + line if line else ""
                             for line in borrow_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow status")
                continue
            update_status = _service_update_status_body(
                ctx, name, method, params)
            if update_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical status update]"""']
                lines.extend("        " + line if line else ""
                             for line in update_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "status update")
                continue
            field_update = _service_field_update_body(
                ctx, name, method, params, returns)
            if field_update is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical field update]"""']
                lines.extend("        " + line if line else ""
                             for line in field_update)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "field update")
                continue
            field_read = _service_field_read_body(
                ctx, name, method, params, returns)
            if field_read is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical field read]"""']
                lines.extend("        " + line if line else ""
                             for line in field_read)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "field read")
                continue
            available_list = _service_available_list_body(
                ctx, method, params, returns)
            if available_list is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability list]"""']
                lines.extend("        " + line if line else ""
                             for line in available_list)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability list")
                continue
            relational_search = _service_relational_search_body(
                ctx, method, params, returns)
            if relational_search is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical relational search]"""']
                lines.extend("        " + line if line else ""
                             for line in relational_search)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "relational search")
                continue
            search_delegate = _service_search_delegate_body(
                ctx, method, params, returns)
            if search_delegate is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the repository search]"""']
                lines.extend("        " + line if line else "" for line in search_delegate)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "search delegation")
                continue
            search_multi = _service_search_multi_body(
                ctx, method, params, returns)
            if search_multi is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical multi-filter search]"""']
                lines.extend("        " + line if line else ""
                             for line in search_multi)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "multi-filter search")
                continue
            search_all = _service_search_all_fields_body(
                ctx, method, params, returns)
            if search_all is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical all-field search]"""']
                lines.extend("        " + line if line else ""
                             for line in search_all)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "all-field search")
                continue
            plain_filter = _service_plain_list_filter_body(
                ctx, method, params, returns)
            if plain_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the list filter to read_all]"""']
                lines.extend("        " + line if line else "" for line in plain_filter)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "plain list filter")
                continue
            negative_stock = _service_negative_stock_body(
                ctx, name, method, params, returns)
            if negative_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical non-negative stock guard]"""']
                lines.extend("        " + line if line else "" for line in negative_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "negative stock guard")
                continue
            price_guard = _service_price_guard_body(
                ctx, name, method, params, returns)
            if price_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical price comparison guard]"""']
                lines.extend("        " + line if line else "" for line in price_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "price guard")
                continue
            utilization = _service_utilization_body(
                ctx, name, method, params, returns)
            if utilization is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical utilization]"""']
                lines.extend("        " + line if line else "" for line in utilization)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "utilization")
                continue
            related_body = _service_related_filter_body(ctx, method, params)
            if related_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[filters through one relation]"""']
                lines.extend("        " + line if line else ""
                             for line in related_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "related filter")
                continue
            assign_capacity = _service_assign_capacity_body(
                ctx, name, method, params, returns)
            if assign_capacity is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical assignment with capacity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_capacity)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign capacity")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            assign_body = _service_assign_body(
                ctx, name, method, params, returns)
            if assign_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[assigns a record to its related entity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign relation")
                continue
            standard_read = _service_standard_read_body(
                ctx, method, params, returns)
            if standard_read is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical standard read]"""']
                lines.extend("        " + line if line else ""
                             for line in standard_read)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "standard read")
                continue
            delegate = _service_delegate(ctx, method, repo_index)
            cancel_delegate = _service_cancel_stock_delegate(
                ctx, method, params, delegate)
            if cancel_delegate is not None:
                target_cls, tname = cancel_delegate
                call = ", ".join(ident for _, ident, _ in params)
                prefix = "return " if normalize(returns) not in (
                    "none", "nonetype", "void", "") else ""
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          f'[delegates to {target_cls}.{tname} — cancel/restore]"""',
                          f"        {prefix}self._repos[{target_cls!r}].{tname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        f"delegate-cancel:{target_cls}.{tname}")
                continue
            if delegate is not None and strategy.startswith("crud:"):
                target_cls, target_method = delegate
                target_params = {
                    normalize(param.get("name")) for param in
                    target_method.get("params") or []
                    if isinstance(param, dict) and param.get("name")
                }
                selected = [
                    (raw, ident) for raw, ident, _kind in params
                    if normalize(raw) in target_params
                ]
                call = ", ".join(ident for _raw, ident in selected)
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} [delegates to {target_cls}.{fname}]"""',
                          f"        return self._repos[{target_cls!r}].{fname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True, "delegate")
                continue
            if strategy.startswith("crud:"):
                renamed = _rename_target(
                    ctx, method,
                    [normalize(raw) for raw, _, _ in params],
                    normalize(returns))
                if renamed is None and strategy == "crud:read_one":
                    renamed = _read_one_target(
                        ctx, method,
                        [normalize(raw) for raw, _, _ in params],
                        normalize(returns))
                if renamed is not None:
                    target_cls, target_method = renamed
                    tname = codegen.sanitize(target_method["name"], "method")
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — renamed from {fname}]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True, "rename")
                    continue
                if strategy in ("crud:filter", "crud:read_all"):
                    composed = _service_filter_plan(ctx, method, params)
                    if composed is not None:
                        repo_cls, read_all, entity, field_names, field_types = composed
                        try:
                            body = _service_filter_body(
                                fname, declaration, returns, method, repo_cls,
                                read_all, entity, field_names, field_types,
                                params, detail)
                        except _Unmappable as stuck:
                            body = None
                            detail = (f"parameter {stuck.param!r} maps to "
                                      "no field")
                        if body is not None:
                            lines += body
                            stats["implemented"] += 1
                            _record(stats, name, method["name"], strategy, True,
                                    f"compose:{repo_cls}.{read_all}")
                            continue
            record = ctx.get("slots", {}).get((name, method["name"]))
            plan = _service_guard_plan(
                ctx, name, method,
                record.get("slots", {}) if isinstance(record, dict) else {})
            if plan is not None:
                body = _service_guard_body(
                    fname, declaration, returns, method, plan, detail)
                if body is not None:
                    lines += body
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "guard")
                    continue
            if delegate is not None:
                realized = _realized_delegate(ctx, name, method, params,
                                              returns, delegate)
                if realized is not None:
                    target_cls, tname = realized
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — pattern realized by target]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            f"delegate-realized:{target_cls}.{tname}")
                    continue
                where = f" [same-name repo method on {delegate[0]} is {detail}]"
            elif strategy.startswith("crud:"):
                where = " [no same-name repository method to delegate to]"
            else:
                where = f" [{detail}]"
            lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                      f'        """{_docstring(method.get("description"))}{where}"""',
                      "        raise NotImplementedError(",
                      f'            "{cls}.{fname}: {detail}")']
            stats["stubs"] += 1
            stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
            _record(stats, name, method["name"], strategy, False, detail)
    atomic = {holder: list(names) for holder, names in atomic_extra.items()}
    for contract in ctx.get("contracts") or []:
        if not isinstance(contract, dict):
            continue
        writes = (len(contract.get("effects") or [])
                  + len(contract.get("creates") or []))
        holder = codegen.sanitize(contract.get("holder"), "Service")
        method = codegen.sanitize(contract.get("method"), "method")
        if writes > 1 and holder in emitted and method:
            atomic.setdefault(holder, []).append(method)
    if atomic:
        lines += [
            "", "",
            "def _atomic(method):",
            '    """Run a multi-write service method in one store transaction."""',
            "    def wrapper(self, *args, **kwargs):",
            "        store = None",
            "        for repo in self._repos.values():",
            "            store = getattr(repo, '_store', None)",
            "            if store is not None:",
            "                break",
            "        if store is None or not hasattr(store, 'transaction'):",
            "            return method(self, *args, **kwargs)",
            "        with store.transaction():",
            "            return method(self, *args, **kwargs)",
            "    wrapper.__name__ = method.__name__",
            "    wrapper.__doc__ = method.__doc__",
            "    wrapper.__wrapped__ = method",
            "    return wrapper",
        ]
        for holder in sorted(atomic):
            lines += ["", "", f"for _name in {atomic[holder]!r}:"]
            lines += [f"    if hasattr({holder}, _name):"]
            lines += [f"        setattr({holder}, _name, "
                      f"_atomic(getattr({holder}, _name)))"]
    return "\n".join(lines) + "\n"

