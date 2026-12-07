"""Case binding uses extraction only for invocation, never for expectations."""

import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kernel.oracle import binder  # noqa: E402


DOCS = {
    "models": [
        {"name": "Order", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "status", "type": "string"}]},
        {"name": "Product", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "stock_quantity", "type": "int"}]},
    ],
    "services": [{"service_name": "OrderService", "methods": [{
        "name": "cancel_order",
        "params": [{"name": "order_id", "type": "int"}]}]}],
    "repos": [],
}


def case(**overrides):
    value = {
        "id": "cancel",
        "source": "Cancelling a confirmed order releases its stock.",
        "given": {"order": {"status": "confirmed"}},
        "when": {"action": "cancel_order", "args": ["order.id"]},
        "then": {"state": {"order.status": "cancelled"}},
        "status": "confirmed",
    }
    value.update(overrides)
    return value


class OracleBinderTests(unittest.TestCase):
    def test_a_service_case_becomes_the_existing_scenario_shape(self):
        scenario, reason = binder.bind_case(case(), DOCS)
        self.assertIsNone(reason)
        self.assertEqual(scenario["setup"][0]["entity"], "Order")
        self.assertEqual(scenario["when"]["service"], "OrderService")
        self.assertEqual(scenario["when"]["args"], {"order_id": {"ref": "order.id"}})
        self.assertEqual(scenario["expect"]["fields"],
                         {"order.status": "cancelled"})

    def test_named_service_args_become_kwargs(self):
        scenario, reason = binder.bind_case(
            case(when={"action": "cancel_order", "args": ["order_id=1"]}),
            DOCS)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {"order_id": 1})

    def test_a_cli_path_binds_to_the_generated_surface(self):
        docs = dict(DOCS)
        docs["components"] = {"facade": {"invocation": {"commands": [{
            "name": "order", "subcommands": [{"name": "cancel", "options": []}]
        }]}}}
        scenario, reason = binder.bind_case(
            case(when={"action": "order cancel", "args": ["--order-id=1"]}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["cli"],
                         ["order", "cancel", "--order-id=1"])

    def test_a_cli_program_name_is_stripped_before_the_command(self):
        docs = dict(DOCS)
        docs["components"] = {"facade": {"invocation": {"commands": [{
            "name": "order", "subcommands": [{"name": "cancel", "options": []}]
        }]}}}
        scenario, reason = binder.bind_case(
            case(when={"cli": ["library", "order", "cancel",
                               "--order-id=1"]}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["cli"],
                         ["order", "cancel", "--order-id=1"])

    def test_filter_pairs_map_field_labels_to_parameters(self):
        method = {"name": "filter_products", "params": [
            {"name": "category", "type": "str"},
            {"name": "below_quantity", "type": "int"}]}
        self.assertEqual(
            binder._filter_args(method, "filter_products",
                                ["category", "Electronics"]),
            {"category": "Electronics"})
        self.assertEqual(
            binder._filter_args(method, "filter_products",
                                ["threshold", 5]),
            {"below_quantity": 5})

    def test_a_search_name_label_maps_to_the_query_parameter(self):
        method = {"name": "search_products", "params": [
            {"name": "query", "type": "str"}]}
        self.assertEqual(
            binder._filter_args(method, "search_products",
                                ["name", "Laptop"]),
            {"query": "Laptop"})

    def test_sort_order_alias_maps_to_the_direction_parameter(self):
        method = {"name": "sort_products", "params": [
            {"name": "sort_by", "type": "str"},
            {"name": "direction", "type": "str"}]}
        self.assertEqual(
            binder._filter_args(method, "list_products",
                                {"sort_by": "name", "order": "asc"}),
            {"sort_by": "name", "direction": "asc"})

    def test_a_create_case_does_not_bind_to_sort_because_the_source_mentions_it(self):
        docs = {
            "services": [],
            "repos": [{
                "interface_name": "ProductRepository",
                "methods": [
                    {"name": "create", "params": [
                        {"name": "name", "type": "str"},
                        {"name": "price", "type": "float"},
                        {"name": "quantity", "type": "int"}]},
                    {"name": "sort_products", "params": [
                        {"name": "sort_by", "type": "str"},
                        {"name": "direction", "type": "str"}]},
                    {"name": "update", "params": [
                        {"name": "product_id", "type": "int"},
                        {"name": "price", "type": "float"}]},
                ],
            }],
        }
        bound, reason = binder._method(docs, case(
            source="Provide CRUD operations and list products sorted by name.",
            when={"action": "create_product",
                  "args": ["Laptop", 999.99, 10]}))
        self.assertIsNone(reason)
        self.assertEqual(bound[1]["name"], "create")
        bound, reason = binder._method(docs, case(
            source="Provide CRUD operations and list products sorted by name.",
            when={"action": "update_product",
                  "args": ["Laptop", 1299.99]}))
        self.assertIsNone(reason)
        self.assertEqual(bound[1]["name"], "update")

    def test_a_parent_reference_maps_to_the_department_key(self):
        method = {"name": "read_all", "params": [
            {"name": "department_id", "type": "int"}]}
        self.assertEqual(
            binder._filter_args(method, "list_employees",
                                [{"ref": "department.name"}]),
            {"department_id": {"ref": "department.id"}})

    def test_an_update_fk_value_seeds_the_target_row(self):
        docs = {
            "models": [
                {"name": "Department", "fields": [
                    {"name": "department_id", "type": "int",
                     "primary_key": True}]},
                {"name": "Employee", "fields": [
                    {"name": "employee_id", "type": "int",
                     "primary_key": True},
                    {"name": "department_id", "type": "int",
                     "foreign_key": {"target_entity": "Department",
                                     "target_field": "department_id"}}]},
            ],
            "services": [], "repos": [],
        }
        setup = [{"entity": "Employee", "as": "employee",
                  "values": {"employee_id": 101, "department_id": 1}}]
        case_value = {"then": {"state": {"employee.department_id": 2}}}
        method = {"name": "update", "params": [
            {"name": "employee_id", "type": "int"},
            {"name": "department_id", "type": "int"}]}
        setup = binder._complete_update_fk_targets(
            case_value, docs, setup, method)
        self.assertTrue(any(
            step.get("entity") == "Department"
            and step.get("values", {}).get("department_id") == 2
            for step in setup))

    def test_a_create_drops_a_generated_id_argument(self):
        method = {"name": "create", "params": [
            {"name": "name", "type": "str"}]}
        self.assertEqual(
            binder._complete_create_args(
                method, {"id": 101, "name": "John Doe"}, []),
            {"name": "John Doe"})

    def test_a_prompt_today_assertion_replaces_a_stale_date_literal(self):
        docs = {
            "requirements": "Returning sets `return_date` to today.",
            "models": [{"name": "Loan", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "return_date", "type": "date"}]}],
            "services": [{"service_name": "LibraryService", "methods": [{
                "name": "return_book",
                "params": [{"name": "loan_id", "type": "int"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "return_book", "args": ["1"]},
                 given={"loan": {"id": 1, "return_date": None}},
                 then={"state": {"loan.return_date": "2023-10-20"}}),
            docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["fields"]["loan.return_date"],
                         datetime.date.today().isoformat())

    def test_cli_flag_arguments_become_service_kwargs(self):
        self.assertEqual(
            binder._service_args(["--category=1", "--low-only"], []),
            {"category": 1, "low_only": True})

    def test_an_assign_action_binds_to_the_update_foreign_key(self):
        docs = {
            "models": [
                {"name": "StorageUnit", "fields": [
                    {"name": "id", "type": "int", "primary_key": True}]},
                {"name": "Batch", "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "storage_unit_id", "type": "int",
                     "foreign_key": {"target_entity": "StorageUnit",
                                     "target_field": "id"}}]},
            ],
            "repos": [{"interface_name": "BatchRepository",
                       "entity": "Batch", "methods": [{
                           "name": "update", "params": [
                               {"name": "id", "type": "int"},
                               {"name": "storage_unit_id", "type": "int"}]}]}],
            "services": [],
        }
        setup = [
            {"entity": "Batch", "as": "batch", "values": {"id": 1}},
            {"entity": "StorageUnit", "as": "unit",
             "values": {"id": 1}},
        ]
        scenario = binder._special_action_scenario(
            {"when": {"action": "assign_batch_to_storage_unit"}}, docs, setup)
        self.assertEqual(scenario["method"], "update")
        self.assertEqual(scenario["args"],
                         {"id": {"ref": "batch.id"},
                          "storage_unit_id": {"ref": "unit.id"}})

    def test_assign_aliases_with_numeric_suffixes_pick_source_and_target(self):
        docs = {
            "models": [
                {"name": "StorageUnit", "fields": [
                    {"name": "id", "type": "int", "primary_key": True}]},
                {"name": "Batch", "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "storage_unit_id", "type": "int",
                     "foreign_key": {"target_entity": "StorageUnit",
                                     "target_field": "id"}}]},
            ],
            "repos": [{"interface_name": "BatchRepository",
                       "entity": "Batch", "methods": [{
                           "name": "update", "params": [
                               {"name": "id", "type": "int"},
                               {"name": "storage_unit_id", "type": "int"}]}]}],
            "services": [],
        }
        setup = [
            {"entity": "StorageUnit", "as": "storage_unit",
             "values": {"id": 1}},
            {"entity": "Batch", "as": "batch_1", "values": {"id": 1}},
            {"entity": "Batch", "as": "batch_2", "values": {"id": 2}},
        ]
        scenario = binder._special_action_scenario(
            {"when": {"action": "assign_batch_to_storage_unit"}}, docs, setup)
        self.assertEqual(scenario["args"]["id"], {"ref": "batch_1.id"})
        self.assertEqual(scenario["args"]["storage_unit_id"],
                         {"ref": "storage_unit.id"})

    def test_an_approve_action_binds_to_the_status_update(self):
        docs = {
            "models": [{"name": "Allocation", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "status", "type": "string"}]}],
            "repos": [{"interface_name": "AllocationRepository",
                       "entity": "Allocation", "methods": [{
                           "name": "update", "params": [
                               {"name": "id", "type": "int"},
                               {"name": "status", "type": "str"}]}]}],
            "services": [],
        }
        setup = [{"entity": "Allocation", "as": "allocation",
                  "values": {"id": 1}}]
        scenario = binder._special_action_scenario(
            {"when": {"action": "approve_allocation"}}, docs, setup)
        self.assertEqual(scenario["args"],
                         {"id": {"ref": "allocation.id"},
                          "status": "approved"})

    def test_a_setup_comparison_invariant_fills_the_pricing_pair(self):
        docs = {
            "models": [{"name": "Batch", "fields": [
                {"name": "unit_cost", "type": "float"},
                {"name": "internal_transfer_price", "type": "float"}]}],
            "invariants": [{"text": "Internal transfer price must always be "
                                    "strictly greater than unit cost"}],
        }
        setup = [{"entity": "Batch", "as": "batch", "values": {}}]
        binder._satisfy_setup_invariants(setup, docs)
        values = setup[0]["values"]
        self.assertGreater(values["internal_transfer_price"],
                           values["unit_cost"])

    def test_a_parent_field_moves_from_the_child_to_the_parent(self):
        docs = {
            "models": [
                {"name": "Category", "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "reorder_threshold", "type": "int"}]},
                {"name": "Product", "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "category_id", "type": "int",
                     "foreign_key": {"target_entity": "Category",
                                     "target_field": "id"}}]},
            ],
        }
        setup = [
            {"entity": "Category", "as": "category", "values": {"id": 1}},
            {"entity": "Product", "as": "product",
             "values": {"reorder_threshold": 3}},
        ]
        binder._move_related_setup_fields(setup, docs)
        self.assertNotIn("reorder_threshold", setup[1]["values"])
        self.assertEqual(setup[0]["values"]["reorder_threshold"], 3)

    def test_a_service_beats_a_repository_entry_in_the_contract_list(self):
        docs = dict(DOCS)
        docs["services"] = [
            {"service_name": "OrderService", "methods": [{
                "name": "cancel_order", "params": []}]},
            {"service_name": "OrderRepository", "methods": [{
                "name": "cancel_order", "params": []}]},
        ]
        docs["repos"] = [{"interface_name": "OrderRepository", "methods": [{
            "name": "cancel_order", "params": []}]}]
        scenario, reason = binder.bind_case(case(), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["service"], "OrderService")

    def test_missing_related_setup_is_unbound_for_a_success_case(self):
        docs = {
            "models": [
                {"name": "Customer", "fields": [
                    {"name": "id", "primary_key": True}]},
                {"name": "Order", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "customer_id", "foreign_key": {
                        "target_entity": "Customer", "target_field": "id"}}]},
            ],
            "services": [{"service_name": "OrderService", "methods": [{
                "name": "create_order", "params": []}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_order"}, then={}, given={
                "order": {"status": "confirmed", "customer_id": 1}}), docs)
        self.assertIsNone(reason)
        self.assertIn("Customer", {step["entity"] for step in scenario["setup"]})
        scenario, reason = binder.bind_case(
            case(when={"action": "create_order"}, given={
                "customer": {"id": 1},
                "order": {"status": "confirmed",
                          "customer_id": {"ref": "customer.id"}}},
                 then={"rows": {"Order": 1}}), docs)
        self.assertIsNone(reason)
        self.assertIsNotNone(scenario)

    def test_an_expected_error_may_use_a_missing_relation(self):
        docs = {
            "models": [
                {"name": "Customer", "fields": [
                    {"name": "id", "primary_key": True}]},
                {"name": "Order", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "customer_id", "foreign_key": {
                        "target_entity": "Customer", "target_field": "id"}}]},
            ],
            "services": [{"service_name": "OrderService", "methods": [{
                "name": "cancel_order", "params": []}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(given={"order": {"status": "confirmed", "customer_id": 99}},
                 then={"error": "OrderNotFoundError"}), docs)
        self.assertIsNone(reason)
        self.assertIsNotNone(scenario)

    def test_a_create_uses_the_seeded_fields_as_kwargs(self):
        docs = {
            "models": [{"name": "Employee", "fields": [
                {"name": "employee_id", "primary_key": True},
                {"name": "name"}, {"name": "email"},
                {"name": "age"}, {"name": "salary"}]}],
            "services": [{"service_name": "EmployeeService", "methods": [{
                "name": "create_employee", "params": [
                    {"name": "name"}, {"name": "email"},
                    {"name": "age"}, {"name": "salary"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_employee",
                       "args": ["alice@example.com"]},
                 given={"employee": {"name": "Alice", "email": "alice@example.com",
                                     "age": 30, "salary": 1000}},
                 then={}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {
            "name": "Alice", "email": "alice@example.com",
            "age": 30, "salary": 1000})

    def test_an_update_with_a_key_reference_is_bound(self):
        docs = {
            "models": [{"name": "Contact", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "email"}, {"name": "phone"}]}],
            "services": [{"service_name": "ContactService", "methods": [{
                "name": "update", "params": [
                    {"name": "id"}, {"name": "email"}, {"name": "phone"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update", "args": ["contact.id"]},
                 given={"contact": {"email": "alice@example.com"}},
                 then={}), docs)
        self.assertIsNone(reason)
        self.assertIsNotNone(scenario)

    def test_a_key_reference_is_not_an_object_payload(self):
        scenario, reason = binder.bind_case(
            case(when={"action": "cancel_order",
                       "args": [{"ref": "order.id"}]}), DOCS)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         {"order_id": {"ref": "order.id"}})

    def test_an_invalid_id_error_does_not_require_a_missing_row(self):
        docs = {
            "models": [
                {"name": "Book", "fields": [
                    {"name": "id", "primary_key": True}]},
                {"name": "Loan", "fields": [
                    {"name": "id", "primary_key": True}]},
            ],
            "services": [{"service_name": "LibraryService", "methods": [{
                "name": "borrow_book",
                "params": [{"name": "book_id", "type": "int"}],
                "raises": ["InvalidLoanBookIDError"]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "borrow_book", "args": ["book.id"]},
                 given={"book": {"id": 1}}, then={}), docs)
        self.assertIsNone(reason)
        self.assertIsNotNone(scenario)

    def test_a_model_full_name_resolves_from_a_head_noun_alias(self):
        docs = {
            "models": [{"name": "StorageLocation", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "zone_name"}]}],
            "services": [],
            "repos": [{"interface_name": "StorageLocationRepository",
                       "methods": [{"name": "read_all", "params": [],
                                    "return_type": "List[StorageLocation]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_locations", "args": []},
                 given={"location": {"zone_name": "Cellar"}},
                 then={"rows": {"StorageLocation": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["setup"][0]["entity"], "StorageLocation")

    def test_action_alignment_resolves_a_more_specific_method(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "primary_key": True}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "bulk_update_stock",
                "params": [{"name": "product_ids", "type": "str"},
                           {"name": "stock_quantity", "type": "int"}],
                "return_type": "None"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "bulk_update_product_stock",
                       "args": ["1,2", 3]},
                 given={"product": {"product_id": 1}},
                 then={}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["method"], "bulk_update_stock")

    def test_a_bulk_collection_parameter_rejects_scalar_refs(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "primary_key": True}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "bulk_update_stock",
                "params": [{"name": "product_ids", "type": "str"},
                           {"name": "stock_quantity", "type": "int"}],
                "return_type": "None"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "bulk_update_stock",
                       "args": [{"ref": "product.product_id"}, 3]},
                 given={"product": {"product_id": 1}},
                 then={}), docs)
        self.assertIsNone(scenario)
        self.assertIn("scalar collection", reason)

    def test_a_filter_action_maps_its_literal_to_the_named_parameter(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "name"}, {"name": "category"}]}],
            "services": [{"service_name": "ProductService", "methods": [{
                "name": "search_products",
                "params": [{"name": "name"}, {"name": "category"}],
                "return_type": "List[Product]"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "filter_by_category",
                       "args": ["Electronics"]},
                 given={"product": {"category": "Electronics"}},
                 then={"rows": {"Product": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         {"category": "Electronics"})

    def test_filter_prefixes_map_price_and_quantity_to_min_max_params(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "price"}, {"name": "quantity"}]}],
            "services": [{"service_name": "ProductService", "methods": [{
                "name": "search_products",
                "params": [{"name": "max_price"}, {"name": "min_quantity"}],
                "return_type": "List[Product]"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "search_products",
                       "args": {"price": 1000, "quantity": 5}},
                 given={"product": {"price": 1000, "quantity": 5}},
                 then={"rows": {"Product": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         {"max_price": 1000, "min_quantity": 5})

    def test_a_delete_binds_a_generic_primary_key(self):
        docs = {
            "models": [{"name": "Note", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "title"}, {"name": "content"}]}],
            "services": [],
            "repos": [{"interface_name": "NoteRepository", "methods": [{
                "name": "delete", "params": [
                    {"name": "id"}, {"name": "title"},
                    {"name": "content"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "delete", "args": ["Meeting Notes"]},
                 given={"note": {"title": "Meeting Notes"}},
                 then={"rows": {"Note": 0}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         {"id": {"ref": "note.id"}})

    def test_relationship_ids_come_from_seeded_entities(self):
        docs = {
            "models": [
                {"name": "Book", "fields": [
                    {"name": "book_id", "primary_key": True},
                    {"name": "title"}]},
                {"name": "Member", "fields": [
                    {"name": "member_id", "primary_key": True}]},
            ],
            "services": [{"service_name": "BorrowService", "methods": [{
                "name": "borrow_book",
                "params": [{"name": "book_id"}, {"name": "member_id"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "borrow_book",
                       "args": ["book.title", "member.id"]},
                 given={"book": {"title": "Book"}, "member": {}},
                 then={}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {
            "book_id": {"ref": "book.id"},
            "member_id": {"ref": "member.id"},
        })

    def test_update_uses_setup_lookup_and_explicit_changes(self):
        docs = {
            "models": [{"name": "Contact", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "name"}, {"name": "email"}, {"name": "phone"}]}],
            "services": [{"service_name": "ContactService", "methods": [{
                "name": "update", "params": [
                    {"name": "id"}, {"name": "name"},
                    {"name": "email"}, {"name": "phone"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update",
                       "args": ["alice@example.com", "phone", "555-5678"]},
                 given={"contact": {"name": "Alice",
                                     "email": "alice@example.com",
                                     "phone": "555-1234"}},
                 then={}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"]["phone"], "555-5678")
        self.assertEqual(scenario["when"]["args"]["email"], "alice@example.com")
        self.assertEqual(scenario["when"]["args"]["id"], {"ref": "contact.id"})

    def test_flat_update_args_supply_changed_values(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "primary_key": True},
                {"name": "name"}, {"name": "category"},
                {"name": "price"}, {"name": "quantity"}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "update", "params": [
                    {"name": "product_id"}, {"name": "name"},
                    {"name": "category"}, {"name": "price"},
                    {"name": "quantity"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update_product",
                       "args": ["Mouse", "electronics", 25.0, 15]},
                 given={"product": {"name": "Mouse", "category": "electronics",
                                     "price": 25.0, "quantity": 5}},
                 then={"state": {"product.quantity": 15}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"]["quantity"], 15)
        self.assertEqual(scenario["when"]["args"]["product_id"],
                         {"ref": "product.id"})

    def test_a_create_without_its_target_row_is_checked_from_the_holder(self):
        docs = {
            "models": [
                {"name": "User", "fields": [
                    {"name": "user_id", "primary_key": True},
                    {"name": "role"}]},
                {"name": "Order", "fields": [
                    {"name": "order_id", "primary_key": True},
                    {"name": "user_id", "nullable": False},
                    {"name": "order_date", "nullable": False},
                    {"name": "status", "nullable": False}]},
            ],
            "services": [{"service_name": "OrderService", "methods": [{
                "name": "create_order", "params": [
                    {"name": "user_id"}, {"name": "order_date"},
                    {"name": "status"}], "return_type": "None"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_order", "args": ["user.id"]},
                 given={"user": {"user_id": 1, "role": "normal_user"}},
                 then={"rows": {"Order": 1}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("Order.order_date", reason)

    def test_an_update_that_supplies_no_new_value_is_normalized(self):
        docs = {
            "models": [{"name": "Project", "fields": [
                {"name": "project_id", "primary_key": True},
                {"name": "description"}]}],
            "services": [],
            "repos": [{"interface_name": "ProjectRepository", "methods": [{
                "name": "update", "params": [
                    {"name": "project_id"}, {"name": "description"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update_project",
                       "args": ["project.id", "project.description"]},
                 given={"project": {"description": "An existing project"}},
                 then={"state": {
                     "project.description": "An updated description"}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["fields"], {})

    def test_a_create_target_is_payload_not_an_existing_row(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True}, {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "create", "params": [{"name": "name"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_product", "args": ["Mouse"]},
                 given={"product": {"name": "Mouse"}},
                 then={"rows": {"Product": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["setup"][0]["seed"], False)
        self.assertEqual(scenario["result"],
                         {"alias": "product", "entity": "Product"})
        self.assertEqual(scenario["expect"]["rows"], {"Product": 1})

    def test_row_counts_are_deltas_and_entity_aliases_are_canonical(self):
        docs = {
            "models": [
                {"name": "Customer", "fields": [
                    {"name": "customer_id", "primary_key": True},
                    {"name": "email"}]},
                {"name": "AuditLog", "fields": [
                    {"name": "id", "primary_key": True}]},
            ],
            "services": [{"service_name": "CustomerService", "methods": [{
                "name": "update_customer", "params": [
                    {"name": "customer_id"}, {"name": "email"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update_customer",
                       "args": ["customer.id", "new@example.com"]},
                 given={"customer": {"email": "old@example.com"}},
                 then={"state": {"customer.id": 1},
                       "rows": {"Customer": 1, "Audit": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"],
                         {"Customer": 0, "AuditLog": 1})
        self.assertEqual(scenario["expect"]["fields"],
                         {"customer.customer_id": 1})

    def test_a_natural_key_update_uses_the_seeded_key_value(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "primary_key": True},
                {"name": "sku"}, {"name": "stock_quantity"}]}],
            "services": [{"service_name": "ProductService", "methods": [{
                "name": "update_product",
                "params": [{"name": "sku"},
                           {"name": "stock_quantity"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update_product",
                       "args": ["SKU001", "stock_quantity", 15]},
                 given={"product": {"sku": "SKU001",
                                    "stock_quantity": 10}},
                 then={"state": {"product.stock_quantity": 15}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"]["sku"], "SKU001")
        self.assertEqual(scenario["when"]["args"]["stock_quantity"], 15)

    def test_complete_action_maps_to_the_boolean_update_field(self):
        docs = {
            "models": [{"name": "Task", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "description"},
                {"name": "is_completed"}]}],
            "services": [],
            "repos": [{"interface_name": "TaskRepository", "methods": [{
                "name": "update",
                "params": [{"name": "id"},
                           {"name": "is_completed"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "complete_task", "args": ["task.id"]},
                 given={"task": {"description": "read"}},
                 then={"state": {}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["method"], "update")
        self.assertIs(scenario["when"]["args"]["is_completed"], True)

    def test_an_expected_pricing_error_keeps_the_invalid_price(self):
        setup = [
            {"entity": "Wine", "as": "wine",
             "values": {"cost_price": 15.0, "selling_price": 14.0,
                        "stock_quantity": 10}},
        ]
        repaired = binder._expand_storage_capacity(
            setup, {"then": {"error": "InvalidPricingException"}})
        self.assertEqual(
            repaired[0]["values"]["selling_price"], 14.0)

    def test_a_real_cancel_method_is_not_rewritten_to_a_status_update(self):
        docs = {
            "models": [{"name": "Order", "fields": [
                {"name": "order_id", "primary_key": True},
                {"name": "status"}]}],
            "services": [],
            "repos": [{"interface_name": "OrderRepository", "methods": [
                {"name": "cancel_order", "params": [
                    {"name": "order_id", "type": "int"}]},
                {"name": "update", "params": [
                    {"name": "order_id", "type": "int"},
                    {"name": "status", "type": "str"}]},
            ]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "cancel_order", "args": ["order.id"]},
                 given={"order": {"status": "pending"}},
                 then={"state": {"order.status": "cancelled"}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["method"], "cancel_order")

    def test_multiple_product_setup_creates_one_order_line_per_product(self):
        docs = {
            "models": [
                {"name": "Order", "fields": [
                    {"name": "order_id", "primary_key": True},
                    {"name": "status"}]},
                {"name": "Product", "fields": [
                    {"name": "product_id", "primary_key": True},
                    {"name": "stock_quantity"}]},
                {"name": "OrderProduct", "fields": [
                    {"name": "order_product_id", "primary_key": True},
                    {"name": "order_id"}, {"name": "product_id"},
                    {"name": "quantity"}]},
            ],
            "services": [],
            "repos": [{"interface_name": "OrderRepository", "methods": [
                {"name": "cancel_order", "params": [
                    {"name": "order_id", "type": "int"}]},
            ]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "cancel_order", "args": ["order.id"]},
                 given={"order": {"status": "pending"},
                        "product_1": {"stock_quantity": 1},
                        "product_2": {"stock_quantity": 2}},
                 then={"state": {"order.status": "cancelled",
                                 "product_1.stock_quantity": 8,
                                 "product_2.stock_quantity": 9}}), docs)
        self.assertIsNone(reason)
        lines = [step for step in scenario["setup"]
                 if step.get("entity") == "OrderProduct"]
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            [line["values"]["product_id"]["ref"] for line in lines],
            ["product_1.id", "product_2.id"])
        self.assertEqual([line["values"]["quantity"] for line in lines],
                         [7, 7])

    def test_a_create_row_count_is_a_delta_despite_existing_rows(self):
        docs = {
            "models": [{"name": "Reservation", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "room_id"}, {"name": "start_time"}]}],
            "services": [{"service_name": "ReservationService", "methods": [{
                "name": "create_reservation",
                "params": [{"name": "room_id"},
                           {"name": "start_time"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_reservation",
                       "args": ["reservation.room_id",
                                "reservation.start_time"]},
                 given={"reservation": {"room_id": 1,
                                        "start_time": "2024-01-01"},
                        "reservation_2": {"room_id": 1,
                                          "start_time": "2024-01-02"}},
                 then={"rows": {"Reservation": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"], {"Reservation": 1})

    def test_an_undeclared_expected_field_is_unbound(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "stock_quantity"}]}],
            "services": [{"service_name": "ProductService", "methods": [{
                "name": "update", "params": [{"name": "id"}]}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update", "args": ["product.id"]},
                 given={"product": {"stock_quantity": 5}},
                 then={"state": {"product.nonexistent": 7}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("not declared", reason)

    def test_a_list_with_a_row_reference_prefers_the_filter_method(self):
        docs = {
            "models": [
                {"name": "Employee", "fields": [
                    {"name": "employee_id", "primary_key": True},
                    {"name": "department_id"}]},
                {"name": "Department", "fields": [
                    {"name": "department_id", "primary_key": True}]},
            ],
            "services": [],
            "repos": [{"interface_name": "EmployeeRepository", "methods": [
                {"name": "read_all_employees", "params": [],
                 "return_type": "List[Employee]"},
                {"name": "get_employees_by_department_id",
                 "params": [{"name": "department_id"}],
                 "return_type": "List[Employee]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_employees",
                       "args": ["department.id"]},
                 given={"department": {"department_id": 1}},
                 then={"rows": {"Employee": 0}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["method"],
                         "get_employees_by_department_id")

    def test_a_plural_list_action_binds_to_read_all(self):
        docs = {
            "models": [{"name": "Project", "fields": [
                {"name": "project_id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProjectRepository", "methods": [{
                "name": "read_all", "params": [],
                "return_type": "List[Project]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_projects", "args": []},
                 given={"project": {"name": "P"}},
                 then={"rows": {"Project": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["method"], "read_all")

    def test_a_list_without_a_mutation_cannot_expect_fewer_rows(self):
        docs = {
            "models": [{"name": "Project", "fields": [
                {"name": "project_id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProjectRepository", "methods": [{
                "name": "read_all", "params": [],
                "return_type": "List[Project]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_projects", "args": []},
                 given={"project": {"name": "P"}},
                 then={"rows": {"Project": 0}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("performs no delete or filter", reason)

    def test_a_list_cannot_expect_more_rows_than_its_setup(self):
        docs = {
            "models": [{"name": "Project", "fields": [
                {"name": "project_id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProjectRepository", "methods": [{
                "name": "read_all", "params": [],
                "return_type": "List[Project]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_projects", "args": ["1", "10"]},
                 given={"project": {"name": "P"}},
                 then={"rows": {"Project": 10}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("more rows than its setup", reason)

    def test_a_list_rows_expectation_compares_the_returned_count(self):
        docs = {
            "models": [{"name": "Project", "fields": [
                {"name": "project_id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProjectRepository", "methods": [{
                "name": "read_all", "params": [],
                "return_type": "List[Project]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_projects", "args": []},
                 given={"project": {"name": "P"}},
                 then={"rows": {"Project": 1}}), docs)
        self.assertIsNone(reason)
        self.assertTrue(scenario["rows_as_result"])

    def test_a_bare_author_alias_becomes_the_foreign_key(self):
        docs = {
            "models": [
                {"name": "Author", "fields": [
                    {"name": "author_id", "primary_key": True},
                    {"name": "name"}]},
                {"name": "Book", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "author_id"}]},
            ],
            "services": [],
            "repos": [{"interface_name": "BookRepository", "methods": [{
                "name": "read_all", "params": [
                    {"name": "author_id"}],
                "return_type": "List[Book]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_books", "args": ["author"]},
                 given={"author": {"name": "A"},
                        "book": {"title": "B"}},
                 then={"rows": {"Book": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         {"author_id": {"ref": "author.id"}})

    def test_a_parameter_name_used_as_a_literal_is_unbound(self):
        docs = {
            "models": [{"name": "Book", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "title"}]}],
            "services": [{"service_name": "LibraryService", "methods": [{
                "name": "search_books",
                "params": [{"name": "query"}],
                "return_type": "List[Book]"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "search_books", "args": ["query"]},
                 given={"book": {"title": "T"}},
                 then={"rows": {"Book": 1}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("parameter name 'query'", reason)

    def test_numeric_literal_arguments_follow_the_parameter_types(self):
        docs = {
            "models": [{"name": "Account", "fields": [
                {"name": "account_id", "primary_key": True}]},
                       {"name": "Customer", "fields": [
                {"name": "customer_id", "primary_key": True}]}],
            "services": [{"service_name": "AccountService", "methods": [{
                "name": "withdraw", "params": [
                    {"name": "amount", "type": "int"}],
                "return_type": "None"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "withdraw", "args": ["5"]},
                 given={"customer": {"customer_id": 1}},
                 then={"rows": {"Account": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], [5])

    def test_delete_state_on_a_hard_deleted_row_is_normalized(self):
        docs = {
            "models": [{"name": "Customer", "fields": [
                {"name": "customer_id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "CustomerRepository", "methods": [{
                "name": "delete", "params": [
                    {"name": "customer_id", "type": "int"}],
                "return_type": "None"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "delete_customer", "args": ["1"]},
                 given={"customer": {"customer_id": 1}},
                 then={"state": {"customer.name": "x"},
                       "rows": {"Customer": 0}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["fields"], {})

    def test_a_standalone_app_case_binds_with_empty_setup(self):
        docs = {"models": [], "services": [], "repos": []}
        scenario, reason = binder.bind_case(
            case(given={}, when={"app": True, "args": ["2", "+", "3"]},
                 then={"stdout_contains": "5", "exit_code": 0}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["setup"], [])
        self.assertEqual(scenario["when"]["args"], ["2", "+", "3"])
        self.assertEqual(scenario["expect"]["stdout_contains"], "5")

    def test_a_contradictory_zero_row_filter_case_is_repaired(self):
        docs = {
            "models": [
                {"name": "Category", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "reorder_threshold"}]},
                {"name": "Product", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "category_id"},
                    {"name": "stock_qty"}]},
            ],
            "services": [{"service_name": "InventoryService", "methods": [{
                "name": "list_products", "params": [
                    {"name": "category_id"}, {"name": "low_only"}],
                "return_type": "List[Product]"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_products", "args": [1, True]},
                 given={"category": {"id": 1, "reorder_threshold": 10},
                        "product": {"category_id": 1, "stock_qty": 3}},
                 then={"rows": {"Product": 0}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"], {"Product": 1})
        self.assertIn("product_other", {step["as"] for step in scenario["setup"]})

    def test_a_contradictory_author_filter_case_is_repaired(self):
        docs = {
            "models": [
                {"name": "Book", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "author_id"}]},
            ],
            "services": [],
            "repos": [{"interface_name": "BookRepository", "methods": [{
                "name": "read_all", "params": [{"name": "author_id"}],
                "return_type": "List[Book]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_books", "args": ["author_id=1"]},
                 given={"book": {"author_id": 1}},
                 then={"rows": {"Book": 0}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"], {"Book": 1})
        self.assertIn("book_other", {step["as"] for step in scenario["setup"]})

    def test_a_boolean_only_flag_maps_to_the_active_filter(self):
        docs = {
            "models": [{"name": "Member", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "is_active"}]}],
            "services": [],
            "repos": [{"interface_name": "MemberRepository", "methods": [{
                "name": "read_all", "params": [{"name": "is_active"}],
                "return_type": "List[Member]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_members", "args": ["active_only"]},
                 given={"member": {"is_active": True}},
                 then={"rows": {"Member": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {"is_active": True})

    def test_a_source_flag_maps_a_literal_to_the_named_parameter(self):
        docs = {
            "models": [
                {"name": "Book", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "title"},
                    {"name": "author_id", "type": "int"}]}],
            "services": [],
            "repos": [{"interface_name": "BookRepository", "methods": [{
                "name": "read_all",
                "params": [{"name": "title"},
                           {"name": "author_id", "type": "int"}],
                "return_type": "List[Book]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(source="library book list [--author]",
                 when={"action": "list_books", "args": ["1"]},
                 given={"book": {"title": "B", "author_id": 1}},
                 then={"rows": {"Book": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {"author_id": 1})

    def test_a_boolean_source_flag_maps_true_to_the_active_filter(self):
        docs = {
            "models": [{"name": "Member", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "membership_date"},
                {"name": "is_active", "type": "bool"}]}],
            "services": [],
            "repos": [{"interface_name": "MemberRepository", "methods": [{
                "name": "read_all",
                "params": [{"name": "membership_date"},
                           {"name": "is_active", "type": "bool"}],
                "return_type": "List[Member]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(source="library member list [--active-only]",
                 when={"action": "list_members", "args": ["true"]},
                 given={"member": {"membership_date": "2023-01-15",
                                   "is_active": True}},
                 then={"rows": {"Member": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {"is_active": True})

    def test_a_search_row_expectation_is_corrected_to_the_matching_rows(self):
        docs = {
            "models": [{"name": "Book", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "title"}]}],
            "services": [{"service_name": "LibraryService", "methods": [{
                "name": "search_books",
                "params": [{"name": "query"}],
                "return_type": "List[Book]"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(source="library book search --query",
                 when={"action": "search_books", "args": ["Gatsby"]},
                 given={"book": {"title": "The Great Gatsby"},
                        "book_2": {"title": "1984"}},
                 then={"rows": {"Book": 2}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"], {"Book": 1})

    def test_a_second_page_expectation_is_the_remaining_rows(self):
        docs = {
            "models": [{"name": "Customer", "fields": [
                {"name": "id", "primary_key": True}]}],
            "services": [],
            "repos": [{"interface_name": "CustomerRepository", "methods": [{
                "name": "read_all_paginated",
                "params": [{"name": "page_number", "type": "int"},
                           {"name": "page_size", "type": "int"}],
                "return_type": "List[Customer]"}]}],
        }
        given = {f"customer_{number}": {"id": number}
                 for number in range(1, 6)}
        scenario, reason = binder.bind_case(
            case(source="Provide a paginated listing operation.",
                 when={"action": "read_all_paginated", "args": ["2", "3"]},
                 given=given,
                 then={"rows": {"Customer": 3}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["rows"], {"Customer": 2})

    def test_a_sort_direction_without_a_sort_field_is_under_specified(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "name"}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "read_all", "params": [{"name": "name"}],
                "return_type": "List[Product]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_products", "args": ["asc"]},
                 given={"product": {"name": "Laptop"}},
                 then={"rows": {"Product": 1}}), docs)
        self.assertIsNone(scenario)
        self.assertIn("no sort field", reason)

    def test_order_item_fixture_is_added_for_order_cancellation(self):
        docs = {
            "models": [
                {"name": "Order", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "status"}]},
                {"name": "Product", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "stock_quantity"}]},
                {"name": "OrderItem", "fields": [
                    {"name": "id", "primary_key": True},
                    {"name": "order_id"}, {"name": "product_id"},
                    {"name": "quantity"}]},
            ],
            "services": [{"service_name": "OrderService", "methods": [{
                "name": "cancel_order", "params": [{"name": "order_id"}],
                "return_type": "None"}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "cancel_order", "args": ["order.id"]},
                 given={"order": {"status": "confirmed", "product_id": 1,
                                  "reserved_stock": 3},
                        "product": {"id": 1, "stock_quantity": 10}},
                 then={"state": {"product.stock_quantity": 13},
                       "rows": {"Order": 1}}), docs)
        self.assertIsNone(reason)
        self.assertIn("OrderItem", {step["entity"] for step in scenario["setup"]})

    def test_an_unknown_action_is_unbound(self):
        scenario, reason = binder.bind_case(
            case(when={"action": "invented_action"}), DOCS)
        self.assertIsNone(scenario)
        self.assertIn("no generated method", reason)

    def test_a_state_alias_binds_to_the_models_status_field(self):
        docs = {
            "models": [{"name": "Order", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "status"}]}],
            "services": [{"service_name": "OrderService", "methods": [{
                "name": "cancel_order", "params": []}]}],
            "repos": [],
        }
        scenario, reason = binder.bind_case(
            case(given={"order": {"state": "confirmed"}},
                 then={"state": {"order.state": "cancelled"}}), docs)
        self.assertIsNone(reason)
        # The worker resolves state/status at execution time; the case keeps
        # the prompt's spelling and the binder does not rewrite the expectation.
        self.assertEqual(scenario["expect"]["fields"],
                         {"order.state": "cancelled"})

    def test_a_flat_update_uses_the_row_key_and_changes(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "primary_key": True},
                {"name": "name"}, {"name": "stock_quantity"}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "update", "params": [
                    {"name": "product_id", "type": "int"},
                    {"name": "name", "type": "str"},
                    {"name": "stock_quantity", "type": "int"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "update_product",
                       "args": ["1", "Gadget", "5"]},
                 given={"product": {"name": "Old", "stock_quantity": 3}},
                 then={"state": {"product.stock_quantity": 5}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"], {
            "product_id": {"ref": "product.id"},
            "name": "Gadget",
            "stock_quantity": 5,
        })

    def test_a_parent_is_seeded_before_the_child_that_references_it(self):
        docs = {
            "models": [
                {"name": "Project", "fields": [
                    {"name": "project_id", "primary_key": True},
                    {"name": "name"}]},
                {"name": "Task", "fields": [
                    {"name": "task_id", "primary_key": True},
                    {"name": "title"},
                    {"name": "project_id", "foreign_key": {
                        "target_entity": "Project",
                        "target_field": "project_id"}}]},
            ],
            "services": [],
            "repos": [{"interface_name": "TaskRepository", "methods": [{
                "name": "read_all", "params": []}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "list_tasks", "args": []},
                 given={"task": {"title": "T", "project_id": 1}},
                 then={"rows": {"Task": 1}}), docs)
        self.assertIsNone(reason)
        entities = [step["entity"] for step in scenario["setup"]]
        self.assertLess(entities.index("Project"), entities.index("Task"))

    def test_a_create_uses_the_asserted_value_as_its_payload(self):
        docs = {
            "models": [{"name": "Task", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "description"}]}],
            "services": [],
            "repos": [{"interface_name": "TaskRepository", "methods": [{
                "name": "create",
                "params": [{"name": "description"}]}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "create_task", "args": []},
                 given={"task": {"description": "placeholder"}},
                 then={"state": {"task.description": "Write documentation"},
                       "rows": {"Task": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"]["description"],
                         "Write documentation")

    def test_a_bare_filter_name_uses_the_seeded_value(self):
        docs = {
            "models": [{"name": "Product", "fields": [
                {"name": "id", "primary_key": True},
                {"name": "name"}, {"name": "category"},
                {"name": "price"}, {"name": "quantity"}]}],
            "services": [],
            "repos": [{"interface_name": "ProductRepository", "methods": [{
                "name": "find_all_with_filters",
                "params": [{"name": "name"}, {"name": "category"},
                           {"name": "max_price"}, {"name": "min_quantity"}],
                "return_type": "List[Product]"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "filter",
                       "args": ["name", "category", "max_price",
                                "min_quantity"]},
                 given={"product": {"name": "Mouse", "category": "Electronics",
                                    "price": 50, "quantity": 5}},
                 then={"rows": {"Product": 1}}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["when"]["args"],
                         ["Mouse", "Electronics", 50, 5])

    def test_a_result_expectation_is_carried_to_the_scenario(self):
        docs = {
            "models": [{"name": "Order", "fields": [
                {"name": "order_id", "primary_key": True}]}],
            "services": [],
            "repos": [{"interface_name": "OrderRepository", "methods": [{
                "name": "calculate_total_order_amount",
                "params": [{"name": "order_id", "type": "int"}],
                "return_type": "float"}]}],
        }
        scenario, reason = binder.bind_case(
            case(when={"action": "calculate_total_order_amount",
                       "args": ["1"]},
                 given={"order": {"order_id": 1}},
                 then={"result": 100.0}), docs)
        self.assertIsNone(reason)
        self.assertEqual(scenario["expect"]["result"], 100.0)


if __name__ == "__main__":
    unittest.main()
