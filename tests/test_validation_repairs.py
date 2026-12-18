"""Generic repairs for validation failures."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import adapters_mechanical, pipeline as pipeline_module, repairs  # noqa: E402
from kernel.extraction.pipeline import (  # noqa: E402
    COMPONENTS, PERSISTENCE_PORTS, Pipeline,
)


class AdapterRetryTests(unittest.TestCase):
    def test_surface_repairs_enable_the_mechanical_retry(self):
        components = {"facade": {"invocation": {"commands": []}}}
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True},
            {"name": "customer_id", "type": "int"}]}]
        services = [{"service_name": "OrderService", "methods": [{
            "name": "create_order",
            "params": [{"name": "customer_id", "type": "int"}],
            "return_type": "models.Order"}]}]
        requirements = "`app order add --customer-id`"
        first, _reason = adapters_mechanical.derive_adapters(
            components, services, models, requirements, allow_prose=True)
        self.assertIsNone(first)
        repairs.repair_missing_surface(
            components, requirements, models, None)
        retried, reason = adapters_mechanical.derive_adapters(
            components, services, models, requirements, allow_prose=True)
        self.assertIsNone(reason)
        self.assertEqual(retried[0]["target_service"], "OrderService")
        self.assertEqual(retried[0]["input_fields"][0]["field_name"],
                         "customer_id")


class PersistenceRepairTests(unittest.TestCase):
    def test_none_technology_cannot_require_persistence(self):
        components = {"persistence": {"required": True, "technology": "none"}}
        repairs.repair_persistence_consistency(components)
        self.assertFalse(components["persistence"]["required"])

    def test_sqlite_requirement_is_left_alone(self):
        components = {"persistence": {"required": True, "technology": "sqlite"}}
        repairs.repair_persistence_consistency(components)
        self.assertTrue(components["persistence"]["required"])


class RetrySettlementTests(unittest.TestCase):
    def test_a_sparser_adapter_retry_does_not_replace_the_full_set(self):
        first = [{"action_name": "a"}, {"action_name": "b"}, {"action_name": "c"}]
        second = [{"action_name": "a"}]
        kept, misses = pipeline_module._settle_retry(
            "interaction_adapters", first, ["x", "y"], second, ["x"],
            _Log(), unit="unreachable field(s)", prefer_richer=True)
        self.assertIs(kept, first)
        self.assertEqual(len(misses), 2)

    def test_a_same_size_retry_that_heals_a_miss_is_kept(self):
        first = [{"action_name": "a"}, {"action_name": "b"}]
        second = [{"action_name": "a"}, {"action_name": "b"}]
        kept, misses = pipeline_module._settle_retry(
            "interaction_adapters", first, ["x"], second, [],
            _Log(), unit="unreachable field(s)", prefer_richer=True)
        self.assertIs(kept, second)
        self.assertEqual(misses, [])


class _Log:
    def write(self, text):
        pass


class PersistenceSkipTests(unittest.TestCase):
    def test_skipping_persistence_removes_a_null_ports_document(self):
        pipeline = Pipeline(None, log=_Log())
        pipeline.documents = {
            COMPONENTS: {"persistence": {"required": True,
                                         "technology": "none"}},
            PERSISTENCE_PORTS: None,
        }
        pipeline._step_persistence("")
        self.assertNotIn(PERSISTENCE_PORTS, pipeline.documents)


class UnknownRaiseTests(unittest.TestCase):
    def test_a_validation_raise_not_grounded_is_dropped(self):
        services = [{"service_name": "CategoryService", "methods": [{
            "name": "create_category", "raises": ["InvalidCategoryNameError"]}]}]
        errors, repaired = repairs.repair_unknown_raises(
            [], services, "Create a category.", None)
        self.assertEqual(errors, [])
        self.assertEqual(repaired[0]["methods"][0]["raises"], [])

    def test_a_validation_raise_grounded_by_requirements_is_registered(self):
        services = [{"service_name": "S", "methods": [{
            "name": "m", "raises": ["InvalidInputError"]}]}]
        errors, _ = repairs.repair_unknown_raises(
            [], services, "Reject invalid input.", None)
        self.assertEqual(errors[0]["name"], "InvalidInputError")
        self.assertEqual(errors[0]["base"], "ValueError")

    def test_a_state_raise_is_registered(self):
        services = [{"service_name": "OrderService", "methods": [{
            "name": "ship_order", "raises": ["OrderStateException"]}]}]
        errors, repaired = repairs.repair_unknown_raises(
            [], services, "Order transitions.", None)
        self.assertEqual(errors[0]["name"], "OrderStateException")
        self.assertEqual(errors[0]["base"], "RuntimeError")
        self.assertEqual(repaired[0]["methods"][0]["raises"], ["OrderStateException"])


class ForeignKeyNameTests(unittest.TestCase):
    def test_primary_key_named_relationship_becomes_entity_id(self):
        models = [{"name": "Loan", "fields": [
            {"name": "book_primary_key", "type": "int",
             "foreign_key": {"target_entity": "Book", "target_field": "id"}},
            {"name": "member_primary_key", "type": "int",
             "foreign_key": {"target_entity": "Member", "target_field": "id"}},
        ]}]
        repairs.repair_primary_key_foreign_key_names(models)
        self.assertEqual([field["name"] for field in models[0]["fields"]],
                         ["book_id", "member_id"])

    def test_an_existing_conventional_name_is_not_overwritten(self):
        models = [{"name": "Loan", "fields": [
            {"name": "book_id", "type": "int"},
            {"name": "book_primary_key", "type": "int",
             "foreign_key": {"target_entity": "Book", "target_field": "id"}},
        ]}]
        repairs.repair_primary_key_foreign_key_names(models)
        self.assertEqual(models[0]["fields"][1]["name"], "book_primary_key")


class GenericTypeTests(unittest.TestCase):
    def test_java_generics_become_python_annotations(self):
        services = [{"service_name": "S", "methods": [{
            "name": "list", "params": [{"name": "id", "type": "UUID"}],
            "return_type": "List<Book>"}]}]
        models = [{"name": "Book", "fields": []}]
        repairs.repair_generic_type_spellings(services, models)
        self.assertEqual(services[0]["methods"][0]["return_type"],
                         "list[models.Book]")
        self.assertEqual(services[0]["methods"][0]["params"][0]["type"], "UUID")

    def test_map_generics_use_dict(self):
        services = [{"service_name": "S", "methods": [{
            "name": "count", "params": [], "return_type": "Map<string, int>"}]}]
        repairs.repair_generic_type_spellings(services, [])
        self.assertEqual(services[0]["methods"][0]["return_type"],
                         "dict[str, int]")


class RequiredCreateFieldTests(unittest.TestCase):
    def test_required_fk_fields_are_added_to_a_plain_create(self):
        models = [{"name": "Loan", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "book_id", "type": "int", "nullable": False},
            {"name": "member_id", "type": "int", "nullable": False},
        ]}]
        ports = {"repositories": [{"entity": "Loan", "interface_name": "LoanRepository",
                                   "methods": [{"name": "create", "params": []}]}]}
        repairs.repair_required_create_fields(ports, models)
        self.assertEqual([p["name"] for p in ports["repositories"][0]["methods"][0]["params"]],
                         ["book_id", "member_id"])

    def test_mapping_create_is_left_alone(self):
        models = [{"name": "Loan", "fields": [
            {"name": "book_id", "type": "int", "nullable": False}]}]
        ports = {"repositories": [{"entity": "Loan", "methods": [{
            "name": "create", "params": [{"name": "data", "type": "LoanData"}]}]}]}
        repairs.repair_required_create_fields(ports, models)
        self.assertEqual(len(ports["repositories"][0]["methods"][0]["params"]), 1)

    def test_an_inferred_field_keeps_its_provenance_in_the_port(self):
        models = [{"name": "Loan", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "due_date", "type": "datetime", "nullable": False,
             "status": "inferred from prose"},
        ]}]
        ports = {"repositories": [{"entity": "Loan", "methods": [{
            "name": "create", "params": []}]}]}
        repairs.repair_required_create_fields(ports, models)
        param = ports["repositories"][0]["methods"][0]["params"][-1]
        self.assertEqual(param["name"], "due_date")
        self.assertEqual(param["status"], "inferred from prose")


class EmptyDomainTests(unittest.TestCase):
    def test_an_order_application_gets_an_inferred_model_and_crud(self):
        requirements = ("Create a Python 3.12 order application. When an order "
                        "is confirmed, send a notification.")
        models = repairs.repair_empty_domain([], requirements)
        self.assertEqual(models[0]["name"], "Order")
        self.assertEqual(models[0]["fields"][1]["name"], "status")
        self.assertEqual(models[0]["provenance"], "empty_domain_repair")
        self.assertTrue(models[0]["review_required"])
        components = {"persistence": {"required": False, "technology": "none"},
                      "crud_services": []}
        repairs.repair_empty_domain_components(components, models)
        self.assertEqual(components["crud_services"][0]["entity"], "Order")
        self.assertEqual(components["crud_services"][0]["provenance"],
                         "empty_domain_repair")
        self.assertTrue(components["crud_services"][0]["review_required"])
        self.assertTrue(components["persistence"]["required"])
        self.assertEqual(components["persistence"]["technology"], "sqlite")
        self.assertEqual(components["persistence"]["provenance"],
                         "empty_domain_repair")
        self.assertTrue(components["persistence"]["review_required"])

    def test_a_statement_without_an_application_noun_stays_empty(self):
        self.assertEqual(
            repairs.repair_empty_domain([], "Print hello world."), [])

    def test_an_article_before_the_word_application_is_not_a_domain(self):
        self.assertEqual(repairs.repair_empty_domain(
            [], "Create a Python application that prints Hello. Organize the "
                "application as a package."), [])


class ContractWriteProvenanceTests(unittest.TestCase):
    def test_an_added_update_keeps_its_contract_provenance(self):
        models = [{"name": "Order", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "status", "type": "string"}]}]
        repositories = [{"entity": "Order", "interface_name": "OrderRepository",
                         "methods": []}]
        contracts = [{"holder": "OrderService", "method": "cancel_order",
                      "effects": [{"target": "order.status", "op": "set",
                                   "write": "OrderRepository.update"}]}]
        repairs.repair_contract_write_methods(contracts, repositories, models)
        update = repositories[0]["methods"][0]
        self.assertEqual(update["provenance"], "contract_write")
        self.assertTrue(update["review_required"])

    def test_an_unrelated_entity_gets_no_update(self):
        models = [{"name": "Order", "fields": [
            {"name": "id", "type": "int", "primary_key": True}]},
                  {"name": "Product", "fields": [
            {"name": "id", "type": "int", "primary_key": True}]}]
        repositories = [{"entity": "Order", "interface_name": "OrderRepository",
                         "methods": []},
                        {"entity": "Product", "interface_name": "ProductRepository",
                         "methods": []}]
        contracts = [{"holder": "OrderService", "method": "cancel_order",
                      "effects": [{"target": "order.status", "op": "set",
                                   "write": "OrderRepository.update"}]}]
        repairs.repair_contract_write_methods(contracts, repositories, models)
        self.assertEqual(len(repositories[0]["methods"]), 1)
        self.assertEqual(repositories[1]["methods"], [])


class CapabilityAdapterTests(unittest.TestCase):
    def test_a_search_action_gets_a_filter_method_and_retargets(self):
        models = [{"name": "Product", "fields": [
            {"name": "category", "type": "string"}]}]
        services = [{"service_name": "ProductRepository", "methods": [
            {"name": "read_all", "params": [{"name": "category", "type": "str"}],
             "return_type": "list[Product]"}]}]
        adapters = [{"action_name": "search_products_by_category",
                     "target_service": "ProductRepository",
                     "target_method": "read_all",
                     "input_fields": [{"field_name": "category",
                                       "target_param": "category",
                                       "transform": "DIRECT",
                                       "required": True}]}]
        repairs.repair_capability_adapters(None, services, adapters, models, "")
        method = next(m for m in services[0]["methods"]
                      if m["name"] == "search_products_by_category")
        self.assertEqual(method["return_type"], "list[Product]")
        self.assertEqual(method["provenance"], "capability_adapter")
        self.assertTrue(method["review_required"])
        self.assertEqual(adapters[0]["target_method"],
                         "search_products_by_category")

    def test_a_paginated_listing_gets_a_page_read_and_retargets(self):
        models = [{"name": "Customer", "fields": [
            {"name": "customer_id", "type": "int", "primary_key": True},
            {"name": "first_name", "type": "string"},
            {"name": "last_name", "type": "string"}]}]
        services = [{"service_name": "CustomerRepository", "methods": [{
            "name": "read_all",
            "params": [{"name": "first_name", "type": "str"},
                       {"name": "last_name", "type": "str"}],
            "return_type": "list[Customer]"}]}]
        adapters = [{"action_name": "list_customers_paginated",
                     "target_service": "CustomerRepository",
                     "target_method": "read_all",
                     "input_fields": [
                         {"field_name": "page_number",
                          "target_param": "first_name",
                          "transform": "DIRECT", "required": True},
                         {"field_name": "page_size",
                          "target_param": "last_name",
                          "transform": "DIRECT", "required": True}]}]
        requirements = (
            "Provide CRUD operations and a paginated listing operation. "
            "The caller specifies page number and page size.")
        repairs.repair_capability_adapters(
            None, services, adapters, models, requirements)
        method = next(m for m in services[0]["methods"]
                      if m["name"] == "read_all_paginated")
        self.assertEqual([p["name"] for p in method["params"]],
                         ["page_number", "page_size"])
        self.assertEqual(method["provenance"], "capability_adapter")
        self.assertTrue(method["review_required"])
        self.assertEqual(adapters[0]["target_method"], "read_all_paginated")
        self.assertEqual(
            [f["target_param"] for f in adapters[0]["input_fields"]],
            ["page_number", "page_size"])
        # Idempotent: a second repair adds no duplicate method.
        repairs.repair_capability_adapters(
            None, services, adapters, models, requirements)
        self.assertEqual(
            sum(1 for m in services[0]["methods"]
                if m["name"] == "read_all_paginated"), 1)

    def test_export_and_prose_import_get_a_service_adapter_and_leaf(self):
        models = [{"name": "Contact", "fields": [
            {"name": "first_name", "type": "string"}]}]
        services = [{"service_name": "ContactRepository", "methods": [
            {"name": "read_all", "params": [], "return_type": "list[Contact]"}]}]
        adapters = [{"action_name": "export_contacts_to_csv",
                     "target_service": "ContactRepository",
                     "target_method": "read_all",
                     "input_fields": []}]
        components = {"facade": {"invocation": {"commands": [{
            "name": "Contact", "options": [], "subcommands": [
                {"name": "export", "options": []}]}]}}}
        requirements = ("Provide commands to export all contacts to CSV and "
                        "import contacts from CSV.")
        repairs.repair_capability_adapters(
            components, services, adapters, models, requirements)
        methods = {m["name"] for service in services
                   for m in service.get("methods") or []}
        self.assertIn("export_contacts_to_csv", methods)
        self.assertIn("import_contacts_from_csv", methods)
        imported = next(a for a in adapters
                        if a["action_name"] == "import_contacts_from_csv")
        self.assertEqual(imported["provenance"], "capability_adapter")
        self.assertTrue(imported["review_required"])
        self.assertIn("import", [sub["name"] for sub in
                                 components["facade"]["invocation"]
                                 ["commands"][0]["subcommands"]])
        # Idempotent: a second repair adds no duplicate method or leaf.
        before = len(adapters)
        repairs.repair_capability_adapters(
            components, services, adapters, models, requirements)
        self.assertEqual(len(adapters), before)


    def test_prose_export_and_import_survive_surface_rebuild(self):
        models = [{"name": "Contact", "fields": [
            {"name": "first_name", "type": "string"}]}]
        services = [{"service_name": "ContactRepository", "methods": [
            {"name": "read_all", "params": [], "return_type": "list[Contact]"}]}]
        adapters = []
        components = {"facade": {"invocation": {"commands": [{
            "name": "Contact", "options": [], "subcommands": []}]}}}
        requirements = ("Provide commands to export all contacts to CSV and "
                        "import contacts from CSV.")
        repairs.repair_capability_adapters(
            components, services, adapters, models, requirements)
        repairs.repair_surface_from_adapters(
            components, adapters, models, services, requirements)
        names = [sub["name"] for sub in
                 components["facade"]["invocation"]["commands"][0]["subcommands"]]
        self.assertIn("export", names)
        self.assertIn("import", names)
        methods = {method["name"] for service in services
                   for method in service.get("methods") or []}
        self.assertIn("export_contacts_to_csv", methods)
        self.assertIn("import_contacts_from_csv", methods)


    def test_an_ungrounded_search_or_stock_action_is_removed(self):
        services = [{"service_name": "BookService", "methods": []}]
        adapters = [
            {"action_name": "booksearch", "target_service": "BookService",
             "target_method": "read_all", "input_fields": []},
            {"action_name": "bookstock", "target_service": "BookService",
             "target_method": "read_all", "input_fields": []}]
        models = [{"name": "Book", "fields": [
            {"name": "book_id", "type": "int", "primary_key": True}]}]
        repairs.repair_capability_adapters(
            {"facade": {"invocation": {"commands": []}}},
            services, adapters, models,
            "A book can be borrowed and returned.", None)
        self.assertEqual(adapters, [])
        self.assertEqual(services[0]["methods"], [])

    def test_a_grounded_search_action_is_kept(self):
        services = [{"service_name": "BookService", "methods": []}]
        adapters = [{"action_name": "booksearch",
                     "target_service": "BookService",
                     "target_method": "read_all", "input_fields": []}]
        models = [{"name": "Book", "fields": [
            {"name": "book_id", "type": "int", "primary_key": True}]}]
        repairs.repair_capability_adapters(
            {"facade": {"invocation": {"commands": []}}},
            services, adapters, models,
            "Users can search books.", None)
        self.assertEqual(len(adapters), 1)
        self.assertIn("booksearch",
                      {method["name"] for method in services[0]["methods"]})

    def test_an_ungrounded_export_action_is_removed(self):
        services = [{"service_name": "OrderService", "methods": []}]
        adapters = [{"action_name": "orderexport",
                     "target_service": "OrderService",
                     "target_method": "read_all",
                     "input_fields": []}]
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True}]}]
        repairs.repair_capability_adapters(
            {"facade": {"invocation": {"commands": []}}},
            services, adapters, models, "Manage orders and stock.", None)
        self.assertEqual(adapters, [])
        self.assertEqual(services[0]["methods"], [])

    def test_a_capability_action_reuses_the_existing_method(self):
        """`orderconfirm` must not duplicate `confirm_order`."""
        services = [{"service_name": "OrderService", "methods": [{
            "name": "confirm_order",
            "params": [{"name": "order_id", "type": "int"}],
            "return_type": "None"}]}]
        adapters = [{
            "action_name": "orderconfirm", "target_service": "OrderService",
            "target_method": "read_all",
            "input_fields": [{"field_name": "order_id",
                              "target_param": "order_id"}]}]
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True}]}]
        repairs.repair_capability_adapters(
            {"facade": {"invocation": {"commands": []}}},
            services, adapters, models, "Confirm an order.", None)
        self.assertEqual(adapters[0]["target_method"], "confirm_order")
        self.assertNotIn("orderconfirm",
                         {method["name"] for method in services[0]["methods"]})

    def test_a_monthly_report_capability_reuses_the_month_method(self):
        services = [{"service_name": "ExpenseService", "methods": [
            {"name": "get_monthly_report",
             "params": [{"name": "month", "type": "str"}]},
            {"name": "get_yearly_summary",
             "params": [{"name": "year", "type": "int"}]}]}]
        adapters = [{
            "action_name": "expensereportmonthly",
            "target_service": "ExpenseService",
            "target_method": "read_all",
            "input_fields": [{"field_name": "month", "target_param": "month"}]}]
        models = [{"name": "Expense", "fields": [
            {"name": "expense_id", "type": "int", "primary_key": True}]}]
        repairs.repair_capability_adapters(
            {"facade": {"invocation": {"commands": []}}},
            services, adapters, models, "Report monthly spending.", None)
        self.assertEqual(adapters[0]["target_method"], "get_monthly_report")

    def test_concatenated_capability_actions_survive_surface_rebuild(self):
        """`ordersearch` and `orderconfirm` still name Order search/confirm.

        The capability repair names the method after the action, without
        separators. The rebuild must read that same name; otherwise it drops
        the leaf and the command silently disappears.
        """
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True},
            {"name": "customer_id", "type": "int"}]},
            {"name": "Invoice", "fields": [
                {"name": "invoice_id", "type": "int", "primary_key": True},
                {"name": "order_id", "type": "int"}]}]
        services = [
            {"service_name": "OrderService", "methods": [
                {"name": "create_order", "params": [
                    {"name": "customer_id", "type": "int"}],
                 "return_type": "Order"},
                {"name": "orderconfirm", "params": [
                    {"name": "order_id", "type": "int"}],
                 "return_type": "None"},
                {"name": "ordersearch", "params": [
                    {"name": "customer_id", "type": "int"}],
                 "return_type": "list[dict]"}]},
            {"service_name": "InvoiceService", "methods": [
                {"name": "invoicesearch", "params": [
                    {"name": "customer_id", "type": "int"}],
                 "return_type": "list[dict]"}]}]
        adapters = [
            {"action_name": "orderadd", "target_service": "OrderService",
             "target_method": "create_order", "input_fields": [
                 {"field_name": "customer_id", "target_param": "customer_id",
                  "required": True}]},
            {"action_name": "orderconfirm", "target_service": "OrderService",
             "target_method": "orderconfirm", "input_fields": [
                 {"field_name": "order_id", "target_param": "order_id",
                  "required": True}]},
            {"action_name": "ordersearch", "target_service": "OrderService",
             "target_method": "ordersearch", "input_fields": [
                 {"field_name": "customer_id", "target_param": "customer_id",
                  "required": True}]},
            {"action_name": "invoicesearch", "target_service": "InvoiceService",
             "target_method": "invoicesearch", "input_fields": [
                 {"field_name": "customer_id", "target_param": "customer_id",
                  "required": True}]}]
        components = {"facade": {"type": "cli", "technology": "argparse",
                                 "invocation": {"commands": []}}}
        requirements = ("Customers can search their orders and invoices; "
                        "confirming an order reserves stock.")
        repairs.repair_surface_from_adapters(
            components, adapters, models, services, requirements)
        commands = {command["name"]: command
                    for command in components["facade"]["invocation"]["commands"]}
        self.assertEqual(
            [sub["name"] for sub in commands["Order"]["subcommands"]],
            ["add", "confirm", "search"])
        self.assertEqual(
            [sub["name"] for sub in commands["Invoice"]["subcommands"]],
            ["search"])
        self.assertEqual(
            {adapter["action_name"] for adapter in adapters},
            {"orderadd", "orderconfirm", "ordersearch", "invoicesearch"})

    def test_prose_sort_survives_surface_rebuild_and_it_updates_the_port(self):
        models = [{"name": "Product", "fields": [
            {"name": "product_id", "type": "int", "primary_key": True},
            {"name": "name", "type": "string"},
            {"name": "price", "type": "int"},
            {"name": "quantity", "type": "int"}]}]
        services = [{"service_name": "ProductRepository", "methods": [
            {"name": "read_all", "params": [], "return_type": "list[Product]"}]}]
        ports = {"persistence_ports": {"repositories": [{
            "entity": "Product", "interface_name": "ProductRepository",
            "methods": [{"name": "read_all", "params": [],
                         "return_type": "list[Product]"}]}]}}
        adapters = []
        components = {"facade": {"invocation": {"commands": [{
            "name": "Product", "options": [], "subcommands": []}]}}}
        requirements = ("List products sorted by name, price or quantity, "
                        "in ascending or descending order.")
        repairs.repair_capability_adapters(
            components, services, adapters, models, requirements, None, ports)
        repairs.repair_surface_from_adapters(
            components, adapters, models, services, requirements)
        names = [sub["name"] for sub in
                 components["facade"]["invocation"]["commands"][0]["subcommands"]]
        self.assertIn("sort", names)
        self.assertIn("sort_products",
                      {m["name"] for m in services[0]["methods"]})
        self.assertIn("sort_products",
                      {m["name"] for m in
                       ports["persistence_ports"]["repositories"][0]["methods"]})


class DeleteCapabilityTests(unittest.TestCase):
    def test_a_remove_service_method_adds_delete_to_crud(self):
        components = {"crud_services": [{
            "entity": "StorageLocation",
            "operations": ["create", "read_one", "read_all", "update"]}]}
        services = [{"service_name": "StorageLocationService", "methods": [
            {"name": "remove_storage_location",
             "params": [{"name": "location_id", "type": "int"}]}]}]
        models = [{"name": "StorageLocation", "fields": [
            {"name": "location_id", "type": "int", "primary_key": True}]}]
        repairs.repair_delete_capabilities(
            components, services, models, None)
        self.assertIn("delete",
                      components["crud_services"][0]["operations"])
        self.assertEqual(components["crud_services"][0]["entity"],
                         "StorageLocation")


class ProseServiceMethodTests(unittest.TestCase):
    def test_a_named_service_method_is_added_with_entity_fields_and_errors(self):
        models = [{"name": "Expense", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "amount_cents", "type": "int"},
            {"name": "description", "type": "string"},
            {"name": "expense_date", "type": "date"},
            {"name": "category_id", "type": "int"},
            {"name": "is_recurring", "type": "bool"}]}]
        services = [{"service_name": "ExpenseService", "methods": []}]
        errors = [{"name": "CategoryNotFoundError"},
                  {"name": "ExpenseNotFoundError"},
                  {"name": "BudgetExceededException"}]
        requirements = (
            "**ExpenseService** — business logic:\n"
            "- add_expense: validates category exists, adds expense, checks "
            "if budget exceeded after insertion\n")
        repairs.repair_named_service_methods(
            services, models, errors, requirements)
        method = services[0]["methods"][0]
        self.assertEqual(method["name"], "add_expense")
        self.assertEqual(
            [param["name"] for param in method["params"]],
            ["amount_cents", "description", "expense_date", "category_id",
             "is_recurring"])
        self.assertEqual(method["return_type"], "models.Expense")
        self.assertIn("BudgetExceededException", method["raises"])
        self.assertIn("CategoryNotFoundError", method["raises"])
        self.assertNotIn("ExpenseNotFoundError", method["raises"])


class ArgumentSignatureSubcommandTests(unittest.TestCase):
    def test_signatures_in_subcommand_names_are_normalized(self):
        option = lambda name, kind="str": {
            "name": name, "short": None, "type": kind,
            "required": True, "default": None}
        components = {"facade": {"invocation": {"commands": [
            {"name": "room", "options": [], "subcommands": [
                {"name": "add <str> <str> <float>",
                 "options": [option("--number"), option("--category"),
                             option("--rate", "float")]},
                {"name": "add", "options": [option("--number")]}]},
            {"name": "guest", "options": [], "subcommands": [
                {"name": "register <str> <str>",
                 "options": [option("--name"), option("--email")]}]},
            {"name": "reserve", "options": [], "subcommands": [
                {"name": "<str> <str> <int>",
                 "options": [option("--guest-email"),
                             option("--room-number"),
                             option("--nights", "int")]}]},
            {"name": "checkout", "options": [], "subcommands": [
                {"name": "<int>", "options": [option("--reservation-id", "int")]}]},
        ]}}}
        repairs.repair_argument_signature_subcommands(components, None)
        commands = {item["name"]: item
                    for item in components["facade"]["invocation"]["commands"]}
        self.assertEqual([sub["name"] for sub in commands["room"]["subcommands"]],
                         ["add"])
        self.assertEqual(
            [sub["name"] for sub in commands["guest"]["subcommands"]],
            ["register"])
        self.assertEqual(commands["reserve"]["subcommands"], [])
        self.assertEqual(commands["checkout"]["subcommands"], [])
        self.assertIn("--guest-email",
                      [opt["name"] for opt in commands["reserve"]["options"]])
        self.assertIn("--reservation-id",
                      [opt["name"] for opt in commands["checkout"]["options"]])


class SurfaceReconciliationTests(unittest.TestCase):
    def test_command_lines_add_a_missing_entity_and_its_verb(self):
        models = [
            {"name": "Book", "fields": [
                {"name": "id", "type": "int", "primary_key": True}]},
            {"name": "Author", "fields": [
                {"name": "id", "type": "int", "primary_key": True}]},
        ]
        components = {"persistence": {"required": True},
                      "crud_services": [{"entity": "Book",
                                         "operations": ["create"]}]}
        requirements = ("`library book add --title`\n"
                        "`library author add --name --birth-year`")
        repairs.repair_crud_requirements(components, models, requirements)
        by_entity = {item["entity"]: item
                     for item in components["crud_services"]}
        self.assertIn("Author", by_entity)
        self.assertIn("create", by_entity["Author"]["operations"])
        self.assertIn("read_one", by_entity["Author"]["operations"])

    def test_command_verbs_add_update_and_delete_operations(self):
        models = [{"name": "Budget", "fields": [
            {"name": "id", "type": "int", "primary_key": True}]}]
        components = {"persistence": {"required": True},
                      "crud_services": [{
                          "entity": "Budget",
                          "operations": ["create", "read_one"]}]}
        requirements = ("`budget update --category-id --month`\n"
                        "`budget delete --category-id --month`")
        repairs.repair_crud_requirements(components, models, requirements)
        operations = components["crud_services"][0]["operations"]
        self.assertIn("update", operations)
        self.assertIn("delete", operations)

    def test_a_model_command_group_not_named_by_the_cli_is_dropped(self):
        models = [{"name": name, "fields": [
            {"name": "id", "type": "int", "primary_key": True}]}
            for name in ("Book", "Member", "Author", "Loan")]
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "book", "options": [], "subcommands": [
                {"name": "add", "options": []}]},
            {"name": "Loan", "options": [], "subcommands": [
                {"name": "add", "options": []}]},
        ]}}}
        requirements = ("`library book add --title`\n"
                        "`library member add --name`\n"
                        "`library author add --name`")
        repairs.repair_surface_to_command_lines(
            components, models, requirements)
        names = [command["name"]
                 for command in components["facade"]["invocation"]["commands"]]
        self.assertEqual(names, ["book"])

    def test_a_flat_command_with_no_method_is_dropped(self):
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "history", "options": [], "subcommands": []},
            {"name": "overdue", "options": [], "subcommands": []},
        ]}}}
        services = [{"service_name": "LoanService", "methods": [
            {"name": "get_overdue_loans", "params": []}]}]
        repairs.repair_unbacked_flat_commands(
            components, services, [])
        names = [command["name"]
                 for command in components["facade"]["invocation"]["commands"]]
        self.assertEqual(names, ["overdue"])

    def test_a_surface_flag_is_renamed_to_the_adapter_field_it_abbreviates(self):
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "category", "options": [], "subcommands": [
                {"name": "add", "options": [
                    {"name": "--budget", "type": "int", "required": False}]}]},
        ]}}}
        adapters = [{
            "action_name": "categoryadd",
            "target_service": "CategoryRepository",
            "target_method": "create",
            "input_fields": [{
                "field_name": "monthly_budget",
                "target_param": "monthly_budget",
                "transform": "DIRECT",
                "lookup_entity": None,
                "required": False,
            }],
        }]
        repairs.repair_adapter_surface_fields(components, adapters)
        field = adapters[0]["input_fields"][0]
        self.assertEqual(field["field_name"], "budget")
        self.assertEqual(field["target_param"], "monthly_budget")

    def test_one_action_keeps_the_adapter_named_by_its_target(self):
        adapters = [
            {"action_name": "place_order",
             "target_service": "OrderManagementService",
             "target_method": "validate_order_stock",
             "input_fields": [{"field_name": "order_items"}]},
            {"action_name": "place_order",
             "target_service": "OrderManagementService",
             "target_method": "place_order",
             "input_fields": [{"field_name": "customer_id"},
                              {"field_name": "order_items"}]},
        ]
        kept = repairs.repair_duplicate_action_adapters(adapters)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["target_method"], "place_order")

    def test_a_dead_optional_flag_is_removed_from_a_bound_leaf(self):
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "member", "options": [], "subcommands": [
                {"name": "list", "options": [
                    {"name": "--active-only", "type": "bool",
                     "required": False}]}]},
        ]}}}
        adapters = [{
            "action_name": "librarymemberlist",
            "target_service": "MemberRepository",
            "target_method": "read_all",
            "input_fields": [],
        }]
        repairs.repair_adapter_surface_fields(components, adapters)
        options = components["facade"]["invocation"]["commands"][0][
            "subcommands"][0]["options"]
        self.assertEqual(options, [])


class ProseIdempotenceTests(unittest.TestCase):
    def test_a_prose_bullet_is_not_a_service_method(self):
        models = [{"name": "Loan", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "book_id", "type": "int"},
            {"name": "member_id", "type": "int"}]}]
        services = [{"service_name": "LibraryService", "methods": []}]
        requirements = (
            "**LibraryService** — business logic:\n"
            "- borrow_book(book_id, member_id): borrows a book\n"
            "- Every day a loan is overdue: the fine increases\n")
        repairs.repair_named_service_methods(
            services, models, [], requirements)
        names = [method["name"] for method in services[0]["methods"]]
        self.assertEqual(names, ["borrow_book"])

    def test_an_existing_search_capability_is_not_duplicated(self):
        models = [{"name": "Book", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "title", "type": "string"}]}]
        services = [
            {"service_name": "LibraryService", "methods": [
                {"name": "search_books", "params": [
                    {"name": "query", "type": "str"}],
                 "return_type": "list[Book]"}]},
            {"service_name": "BookRepository", "methods": []},
        ]
        repairs.repair_prose_query_actions(
            services, models, "Users can search books by title.")
        self.assertEqual(services[1]["methods"], [])

    def test_a_narrower_search_method_suppresses_the_bare_one(self):
        models = [{"name": "Book", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "title", "type": "string"}]}]
        services = [{"service_name": "BookRepository", "methods": [
            {"name": "search_by_title", "params": [
                {"name": "title", "type": "str"}],
             "return_type": "list[Book]"}]}]
        repairs.repair_prose_query_actions(
            services, models, "Users can search books by title.")
        self.assertEqual([method["name"] for method in services[0]["methods"]],
                         ["search_by_title"])

    def test_a_state_action_without_a_surface_is_not_added(self):
        models = [{"name": "Book", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "borrow_status", "type": "boolean"}]}]
        services = [{"service_name": "BookRepository", "methods": []}]
        adapters = [{"action_name": "loanadd",
                     "target_method": "create_loan"}]
        repairs.repair_prose_state_actions(
            services, models, "A member can borrow a book.", None, adapters)
        self.assertEqual(services[0]["methods"], [])

    def test_a_prose_ship_action_reaches_the_owning_service_and_repository(self):
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True},
            {"name": "status", "type": "string"}]}]
        services = [
            {"service_name": "OrderService", "methods": [
                {"name": "confirm_order", "params": []},
                {"name": "cancel_order", "params": []}]},
            {"service_name": "OrderRepository", "methods": []},
        ]
        adapters = [
            {"action_name": "orderconfirm", "target_method": "confirm_order"},
            {"action_name": "ordercancel", "target_method": "cancel_order"},
        ]
        repairs.repair_prose_state_actions(
            services, models,
            "Orders can be pending, confirmed, shipped or cancelled.",
            None, adapters)
        service_names = [m["name"] for m in services[0]["methods"]]
        repo_names = [m["name"] for m in services[1]["methods"]]
        self.assertIn("ship_order", service_names)
        self.assertIn("ship_order", repo_names)

    def test_a_state_action_owned_by_a_service_is_not_duplicated(self):
        models = [{"name": "Book", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "borrow_status", "type": "boolean"}]}]
        services = [
            {"service_name": "LoanService", "methods": [
                {"name": "borrow_book", "params": []}]},
            {"service_name": "BookRepository", "methods": []},
        ]
        adapters = [{"action_name": "borrow",
                     "target_method": "borrow_book"}]
        repairs.repair_prose_state_actions(
            services, models, "A member can borrow a book.", None, adapters)
        self.assertEqual(services[1]["methods"], [])


class ProseQueryTests(unittest.TestCase):
    def test_filter_and_low_stock_are_added(self):
        models = [{"name": "Product", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "category", "type": "string"},
            {"name": "quantity", "type": "int"}]}]
        services = [{"service_name": "ProductRepository", "methods": []}]
        requirements = (
            "Users must be able to filter products by category and display "
            "products whose quantity is below a specified threshold. "
            "Provide low-stock reporting.")
        repairs.repair_prose_query_actions(
            services, models, requirements)
        names = {method["name"] for method in services[0]["methods"]}
        self.assertIn("filter_products", names)
        self.assertIn("report_low_stock", names)
        method = next(method for method in services[0]["methods"]
                      if method["name"] == "filter_products")
        self.assertIn("below_quantity",
                      [param["name"] for param in method["params"]])


class JoinModelTests(unittest.TestCase):
    def test_a_many_to_many_join_gets_a_surrogate_key(self):
        models = [
            {"name": "Post", "fields": [
                {"name": "post_id", "type": "int", "primary_key": True}]},
            {"name": "Tag", "fields": [
                {"name": "tag_id", "type": "int", "primary_key": True}]},
            {"name": "PostTag", "fields": [
                {"name": "post_id", "type": "int", "primary_key": True,
                 "unique": True},
                {"name": "tag_id", "type": "int", "foreign_key": {
                    "target_entity": "Tag", "target_field": "tag_id"}}]},
        ]
        repairs.repair_join_models(
            models, "A tag can be associated with multiple posts.")
        join = next(model for model in models if model["name"] == "PostTag")
        self.assertEqual(join["fields"][0]["name"], "post_tag_id")
        self.assertTrue(join["fields"][0]["primary_key"])
        post_id = next(field for field in join["fields"]
                       if field["name"] == "post_id")
        self.assertFalse(post_id["primary_key"])
        self.assertEqual(post_id["foreign_key"]["target_entity"], "Post")


class CapabilityOwnershipTests(unittest.TestCase):
    def test_an_action_cannot_land_on_a_service_that_does_not_own_it(self):
        models = [{"name": "Order", "fields": []}]
        services = [{"service_name": "NotificationService", "methods": [
            {"name": "send_notification", "params": [], "return_type": "None"}]}]
        adapters = [{"action_name": "confirm_order",
                     "target_service": "NotificationService",
                     "target_method": "send_notification",
                     "input_fields": []}]
        repairs.repair_capability_adapters(
            None, services, adapters, models, "")
        self.assertFalse(any(m.get("name") == "confirm_order"
                             for m in services[0]["methods"]))
        self.assertEqual(adapters, [])


class DeterministicAdapterRepairTests(unittest.TestCase):
    def test_an_inferred_create_field_keeps_its_provenance_in_the_adapter(self):
        models = [{"name": "Loan", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "quantity", "type": "int", "nullable": False,
             "status": "inferred from prose"},
        ]}]
        services = [{"service_name": "LoanRepository", "methods": [{
            "name": "create_loan",
            "params": [{"name": "id", "type": "int"},
                       {"name": "quantity", "type": "int"}],
            "return_type": "Loan"}]}]
        adapters = [{"action_name": "loan_add",
                     "target_service": "LoanRepository",
                     "target_method": "create_loan",
                     "input_fields": []}]
        repairs.repair_create_adapter_fields(adapters, services, models)
        field = adapters[0]["input_fields"][-1]
        self.assertEqual(field["field_name"], "quantity")
        self.assertEqual(field["status"], "inferred from prose")

    def test_unknown_lookup_entity_resolves_from_method_name(self):
        adapters = [{"action_name": "product_delete",
                     "target_service": "InventoryService",
                     "target_method": "delete_product", "input_fields": [{
            "field_name": "id", "target_param": "id",
            "transform": "LOOKUP_ID", "lookup_entity": "Inventory",
            "required": True}]}]
        services = [{"service_name": "InventoryService", "methods": [{
            "name": "delete_product",
            "params": [{"name": "id", "type": "int"}]}]}]
        repositories = [{"interface_name": "ProductRepository",
                         "entity": "Product", "methods": []}]
        models = [{"name": "Product", "fields": [{"name": "id"}]}]
        repairs.repair_adapter_lookup_entities(
            adapters, services, repositories, models)
        self.assertEqual(adapters[0]["input_fields"][0]["lookup_entity"],
                         "Product")

    def test_short_relation_lookup_resolves_unique_model_suffix(self):
        adapters = [{"action_name": "reagentbatchdelete",
                     "target_service": "ReagentService",
                     "target_method": "remove_batch", "input_fields": [{
            "field_name": "batch_id", "target_param": "batch_id",
            "transform": "LOOKUP_ID", "lookup_entity": "Batch",
            "required": True}]}]
        services = [{"service_name": "ReagentService", "methods": [{
            "name": "remove_batch",
            "params": [{"name": "batch_id", "type": "int"}]}]}]
        repositories = [{"interface_name": "ReagentBatchRepository",
                         "entity": "ReagentBatch", "methods": []}]
        models = [{"name": "ReagentBatch", "fields": [{"name": "id"}]}]
        repairs.repair_adapter_lookup_entities(
            adapters, services, repositories, models)
        self.assertEqual(adapters[0]["input_fields"][0]["lookup_entity"],
                         "ReagentBatch")

    def test_capability_method_retargets_old_parameters(self):
        adapters = [{"action_name": "expenseexport",
                     "target_service": "ExpenseService",
                     "target_method": "expenseexport", "input_fields": [
            {"field_name": "from_date", "target_param": "start_date"},
            {"field_name": "to_date", "target_param": "end_date"},
            {"field_name": "output", "target_param": "file_path"}]}]
        services = [{"service_name": "ExpenseService", "methods": [{
            "name": "expenseexport", "params": [
                {"name": "from_date", "type": "str"},
                {"name": "to_date", "type": "str"},
                {"name": "output", "type": "str"}]}]}]
        repairs.repair_adapter_targets(adapters, services, None)
        self.assertEqual(
            [field["target_param"]
             for field in adapters[0]["input_fields"]],
            ["from_date", "to_date", "output"])

    def test_aggregate_create_falls_back_to_plain_create(self):
        models = [
            {"name": "Order", "fields": [
                {"name": "order_id", "primary_key": True},
                {"name": "status"}]},
            {"name": "OrderLine", "fields": [
                {"name": "order_line_id", "primary_key": True},
                {"name": "order_id"}, {"name": "product_id"},
                {"name": "quantity"}]},
        ]
        services = [{"service_name": "OrderService", "methods": [{
            "name": "create_order_with_lines",
            "params": [{"name": "order_data", "type": "OrderCreateRequest"},
                       {"name": "order_lines_data",
                        "type": "List[OrderLineCreateRequest]"}],
            "return_type": "models.Order"}]}]
        repositories = [{"interface_name": "OrderRepository",
                         "entity": "Order", "methods": [{
            "name": "create",
            "params": [{"name": "status", "type": "str"}]}]}]
        adapters = [{"action_name": "orderadd",
                     "target_service": "OrderService",
                     "target_method": "create_order_with_lines",
                     "input_fields": [
            {"field_name": "product_id", "target_param": "order_data"},
            {"field_name": "quantity", "target_param": "order_data"}]}]
        repairs.repair_aggregate_create_adapters(
            None, adapters, services, repositories, models)
        self.assertEqual(adapters[0]["target_service"], "OrderRepository")
        self.assertEqual(adapters[0]["target_method"], "create")
        self.assertEqual(adapters[0]["input_fields"], [])

    def test_a_whole_list_field_falls_back_to_plain_create(self):
        """`--cart-items` into `cart_items: list[OrderItem]` is not assemblable."""
        models = [
            {"name": "Order", "fields": [
                {"name": "order_id", "primary_key": True},
                {"name": "customer_id"}]},
            {"name": "OrderItem", "fields": [
                {"name": "order_item_id", "primary_key": True},
                {"name": "order_id"}, {"name": "product_id"}]},
        ]
        services = [{"service_name": "OrderService", "methods": [{
            "name": "create_order_from_cart",
            "params": [{"name": "customer_id", "type": "int"},
                       {"name": "cart_items",
                        "type": "list[models.OrderItem]"}],
            "return_type": "models.Order"}]}]
        repositories = [{"interface_name": "OrderRepository",
                         "entity": "Order", "methods": [{
            "name": "create",
            "params": [{"name": "customer_id", "type": "int"},
                       {"name": "order_date", "type": "datetime.datetime"},
                       {"name": "status", "type": "str"}],
            "return_type": "models.Order"}]}]
        adapters = [{
            "action_name": "orderadd",
            "target_service": "OrderService",
            "target_method": "create_order_from_cart",
            "input_fields": [
                {"field_name": "customer_id", "target_param": "customer_id"},
                {"field_name": "cart_items", "target_param": "cart_items"}]}]
        repairs.repair_aggregate_create_adapters(
            None, adapters, services, repositories, models)
        self.assertEqual(adapters[0]["target_method"], "create")
        self.assertEqual([field["field_name"]
                          for field in adapters[0]["input_fields"]],
                         ["customer_id"])

    def test_aggregate_create_keeps_the_scalar_fields_plain_create_accepts(self):
        models = [
            {"name": "Order", "fields": [
                {"name": "order_id", "primary_key": True},
                {"name": "customer_id"}, {"name": "status"}]},
            {"name": "OrderItem", "fields": [
                {"name": "order_item_id", "primary_key": True},
                {"name": "order_id"}, {"name": "product_id"}]},
        ]
        services = [{"service_name": "OrderRepository", "methods": [{
            "name": "createOrderWithValidation",
            "params": [{"name": "customer_id", "type": "int"},
                       {"name": "orderItems",
                        "type": "list[models.OrderItem]"}],
            "return_type": "models.Order"}]}]
        repositories = [{"interface_name": "OrderRepository",
                         "entity": "Order", "methods": [{
            "name": "create",
            "params": [{"name": "customer_id", "type": "int"},
                       {"name": "order_date", "type": "datetime.datetime"},
                       {"name": "status", "type": "str"}],
            "return_type": "models.Order"}]}]
        adapters = [{
            "action_name": "orderadd",
            "target_service": "OrderRepository",
            "target_method": "createOrderWithValidation",
            "input_fields": [
                {"field_name": "customer_id", "target_param": "customer_id",
                 "transform": "LOOKUP_ID", "required": True},
                {"field_name": "product_ids", "target_param": "orderItems",
                 "transform": "DIRECT", "required": True}]}]
        components = {"facade": {"type": "cli", "invocation": {"commands": [{
            "name": "Order", "options": [], "subcommands": [{
                "name": "add", "options": [
                    {"name": "--customer-id", "type": "int"},
                    {"name": "--product-ids", "type": "int"}]}]}]}}}
        repairs.repair_aggregate_create_adapters(
            components, adapters, services, repositories, models)
        self.assertEqual(adapters[0]["target_method"], "create")
        self.assertEqual(
            [(field["field_name"], field["target_param"])
             for field in adapters[0]["input_fields"]],
            [("customer_id", "customer_id")])
        leaf = components["facade"]["invocation"]["commands"][0]["subcommands"][0]
        self.assertEqual([option["name"] for option in leaf["options"]],
                         ["--customer-id"])


class AdapterIdTransformTests(unittest.TestCase):
    def test_bare_id_derives_lookup_entity_from_repository(self):
        adapters = [{"action_name": "categorydelete",
                     "target_service": "CategoryRepository",
                     "target_method": "delete", "input_fields": [{
            "field_name": "id", "target_param": "id",
            "transform": "DIRECT", "lookup_entity": None, "required": True}]}]
        services = [{"service_name": "CategoryRepository", "methods": [{
            "name": "delete", "params": [{"name": "id", "type": "int"}]}]}]
        repairs.repair_adapter_id_transforms(adapters, services)
        field = adapters[0]["input_fields"][0]
        self.assertEqual(field["transform"], "LOOKUP_ID")
        self.assertEqual(field["lookup_entity"], "Category")

    def test_bare_id_derives_lookup_entity_from_target_param(self):
        adapters = [{"action_name": "categoryget",
                     "target_service": "ExpenseRepository",
                     "target_method": "read_one", "input_fields": [{
            "field_name": "id", "target_param": "category_id",
            "transform": "DIRECT", "lookup_entity": None, "required": True}]}]
        services = [{"service_name": "ExpenseRepository", "methods": [{
            "name": "read_one",
            "params": [{"name": "category_id", "type": "int"}]}]}]
        repairs.repair_adapter_id_transforms(adapters, services)
        self.assertEqual(adapters[0]["input_fields"][0]["lookup_entity"],
                         "Category")


class AdapterTransformTests(unittest.TestCase):
    def test_enum_lookup_on_a_bool_field_becomes_direct(self):
        adapters = [{"action_name": "add", "target_service": "BookRepository",
                     "target_method": "create", "input_fields": [{
            "field_name": "availability_status", "target_param": "availability_status",
            "transform": "ENUM_LOOKUP", "lookup_entity": None, "required": True}]}]
        services = [{"service_name": "BookRepository", "methods": [{
            "name": "create", "params": [{"name": "availability_status", "type": "bool"}]}]}]
        repairs.repair_adapter_transforms(adapters, None, services)
        self.assertEqual(adapters[0]["input_fields"][0]["transform"], "DIRECT")

    def test_bool_to_one_on_a_non_numeric_target_becomes_direct(self):
        adapters = [{"action_name": "create", "target_service": "OrderService",
                     "target_method": "create_order_with_lines", "input_fields": [{
            "field_name": "is_valid", "target_param": "order_data",
            "transform": "BOOL_TO_ONE", "lookup_entity": None, "required": True}]}]
        services = [{"service_name": "OrderService", "methods": [{
            "name": "create_order_with_lines", "params": [{
                "name": "order_data", "type": "OrderCreationData"}]}]}]
        repairs.repair_adapter_transforms(adapters, None, services)
        self.assertEqual(adapters[0]["input_fields"][0]["transform"], "DIRECT")


class SurfaceDriftRepairTests(unittest.TestCase):
    def test_duplicate_flat_crud_commands_yield_to_the_named_group(self):
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "create", "options": [], "subcommands": []},
            {"name": "list", "options": [], "subcommands": []},
            {"name": "update", "options": [], "subcommands": []},
            {"name": "delete", "options": [], "subcommands": []},
            {"name": "Note", "options": [], "subcommands": [
                {"name": "add", "options": []},
                {"name": "list", "options": []},
                {"name": "update", "options": []},
                {"name": "delete", "options": []},
            ]},
        ]}}}
        repairs.repair_duplicate_flat_crud_commands(
            components, "Create a notes application with CRUD.")
        commands = components["facade"]["invocation"]["commands"]
        self.assertEqual([command["name"] for command in commands], ["Note"])

    def test_explicit_flat_command_is_not_removed(self):
        components = {"facade": {"type": "cli", "invocation": {"commands": [
            {"name": "list", "options": [], "subcommands": []},
            {"name": "Note", "options": [], "subcommands": [
                {"name": "add", "options": []},
                {"name": "list", "options": []},
            ]},
        ]}}}
        repairs.repair_duplicate_flat_crud_commands(
            components, "Use `app list --all`.")
        names = [command["name"]
                 for command in components["facade"]["invocation"]["commands"]]
        self.assertEqual(names, ["list", "Note"])

    def test_compound_aggregate_becomes_a_custom_gap(self):
        matches = [{
            "source": "contract:OrderRepository.calculate_total_order_amount",
            "text": ("calculate_total_order_amount(order_id: int) -> float: "
                     "sums the product of quantity and unit price"),
            "pattern_id": "AGGREGATE_BY_FK_AND_DATE",
            "confidence": 0.99,
            "decision": "decided",
        }]
        repaired = repairs.repair_compound_aggregate_patterns(matches)
        self.assertEqual(repaired[0]["pattern_id"], "NO_PATTERN_IN_DOMAIN")
        self.assertEqual(repaired[0]["decision"], "undefined")
        self.assertIn("compound aggregate", repaired[0]["rejection"])

    def test_unknown_verb_in_an_adapter_survives_surface_rebuild(self):
        models = [{"name": "Order", "fields": [
            {"name": "order_id", "type": "int", "primary_key": True}]}]
        services = [{"service_name": "OrderRepository", "methods": [
            {"name": "calculate_total_order_amount",
             "params": [{"name": "order_id", "type": "int"}],
             "return_type": "float"}]}]
        adapters = [{
            "action_name": "calculate_total_order_amount",
            "target_service": "OrderRepository",
            "target_method": "calculate_total_order_amount",
            "input_fields": [{
                "field_name": "order_id", "target_param": "order_id",
                "transform": "DIRECT", "lookup_entity": None,
                "required": True}]}]
        components = {"facade": {"type": "cli", "invocation": {"commands": []}}}
        repairs.repair_surface_from_adapters(
            components, adapters, models, services, "")
        groups = components["facade"]["invocation"]["commands"]
        self.assertEqual(groups[0]["name"], "Order")
        self.assertEqual(groups[0]["subcommands"][0]["name"], "calculate")


class PlannedServiceActionTests(unittest.TestCase):
    def test_requirements_modal_action_materializes_sale_method(self):
        models = [{"name": "Product", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "stock_quantity", "type": "int"}]}]
        services = [{"service_name": "ProductStockService",
                     "methods": []}]
        capability_services = {"services": [{
            "service_name": "ProductStockService",
            "capabilities": ["C1"],
            "root_entities": ["Product"],
        }]}
        services = repairs.repair_planned_service_actions(
            services, models, [], capability_services,
            "Create an inventory application. Users can sell products.")
        method = next(item for item in services[0]["methods"]
                      if item["name"] == "sell_product")
        self.assertEqual([param["name"] for param in method["params"]],
                         ["product_id"])

    def test_canonical_repository_delete_gets_primary_key(self):
        models = [{"name": "Note", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "title", "type": "str"}]}]
        services = [{"service_name": "NoteRepository", "methods": [{
            "name": "delete", "params": [{"name": "title", "type": "str"}]}]}]
        repairs.repair_missing_key_parameters(services, models)
        self.assertEqual(
            [param["name"] for param in services[0]["methods"][0]["params"]],
            ["id", "title"])

    def test_responsibility_action_materializes_planned_service_method(self):
        models = [
            {"name": "Event", "fields": [
                {"name": "id", "type": "int", "primary_key": True}]},
            {"name": "Registration", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "event_id", "type": "int"},
                {"name": "person_name", "type": "str"}]},
        ]
        services = [{
            "service_name": "EventRegistrationService",
            "methods": [{
                "name": "confirm_order", "params": [],
                "return_type": "None"}],
        }]
        responsibilities = [{
            "capability": "C1", "kind": "business_capability",
            "responsibility": "Users should be able to register for events.",
        }]
        capability_services = {"services": [{
            "service_name": "EventRegistrationService",
            "capabilities": ["C1"],
            "root_entities": ["Event", "Registration"],
        }]}
        services = repairs.repair_planned_service_actions(
            services, models, responsibilities, capability_services)
        method = next(
            item for item in services[0]["methods"]
            if item["name"] == "register_for_event")
        self.assertEqual([param["name"] for param in method["params"]],
                         ["event_id", "person_name"])
        self.assertEqual(method["return_type"], "models.Registration")


if __name__ == "__main__":
    unittest.main()
