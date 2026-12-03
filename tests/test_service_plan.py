"""The service plan keeps mechanics to repositories and asks the model for business services."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import grammar_check, grammar_open, prompts, service_plan  # noqa: E402

OPERATIONS = ["create", "read_one", "read_all", "update", "delete"]


def task_components():
    return {
        "crud_services": [{"entity": "Task", "operations": OPERATIONS}],
        "facade": {
            "type": "cli",
            "invocation": {
                "commands": [{
                    "name": "Task",
                    "subcommands": [
                        {"name": "add"},
                        {"name": "delete"},
                        {"name": "export"},
                        {"name": "import"},
                        {"name": "update"},
                    ],
                }],
            },
        },
    }


class ServicePlanTests(unittest.TestCase):
    def test_prompt_19_shape_is_repositories_only(self):
        plan = service_plan.derive(
            [{"name": "Task", "fields": [{"name": "task_id", "primary_key": True}]}],
            task_components(),
        )
        self.assertIsNotNone(plan)
        self.assertEqual(plan.names, ("TaskRepository",))
        self.assertNotIn("TaskService", plan.names)
        self.assertNotIn("TaskValidationService", plan.names)

    def test_commands_do_not_create_services(self):
        plan = service_plan.derive(
            [{"name": "Product",
              "fields": [{"name": "id", "primary_key": True}]}],
            {
                "crud_services": [{"entity": "Product",
                                   "operations": OPERATIONS}],
                "facade": {"invocation": {"commands": [
                    {"name": "product",
                     "subcommands": [{"name": "add"},
                                     {"name": "restock"},
                                     {"name": "report low-stock"}]},
                    {"name": "search"},
                    {"name": "sell"},
                ]}},
            },
        )
        self.assertIsNotNone(plan)
        self.assertEqual(plan.names, ("ProductRepository",))
        self.assertNotIn("ProductService", plan.names)
        self.assertNotIn("SearchService", plan.names)
        self.assertNotIn("SellService", plan.names)

    def test_existing_adapter_and_persistence_interfaces_are_kept(self):
        plan = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {
                "crud_services": [{"entity": "Book", "operations": OPERATIONS}],
                "facade": {"invocation": {"commands": []}},
            },
            adapters=[{"target_service": "LibraryService"}],
            persistence_ports={"repositories": [
                {"interface_name": "ArchiveRepository"}]},
        )
        self.assertIn("LibraryService", plan.names)
        self.assertIn("ArchiveRepository", plan.names)
        self.assertIn("BookRepository", plan.names)

    def test_no_entities_has_no_plan(self):
        self.assertIsNone(service_plan.derive([], {"crud_services": []}))

    def test_grammar_accepts_only_the_planned_names(self):
        text = grammar_open.service_contracts(("TaskRepository", "TaskService"))
        self.assertEqual(grammar_check.check(text), [])
        self.assertIn("planned-service-name", text)
        self.assertNotIn("TaskValidationService", text)
        self.assertIn("TaskService", text)

    def test_no_plan_keeps_the_open_name_rule(self):
        text = grammar_open.service_contracts()
        self.assertEqual(grammar_check.check(text), [])
        self.assertIn("service-name", text)
        self.assertNotIn("planned-service-name", text)

    def test_model_plan_adds_a_business_service_with_a_responsibility(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_model_plan(
            base,
            [{"service_name": "BorrowingService",
              "responsibility": "Borrow and return books"}],
        )
        self.assertIn("BorrowingService", plan.names)
        self.assertIn("model plan: Borrow and return books",
                      plan.reason("BorrowingService"))

    def test_model_plan_drops_unknown_mechanical_and_duplicate_responsibilities(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_model_plan(
            base,
            [
                {"service_name": "BookRepository",
                 "responsibility": "Book storage"},
                {"service_name": "BookService", "responsibility": "unknown"},
                {"service_name": "BorrowingService",
                 "responsibility": "Borrow and return books"},
                {"service_name": "LendingService",
                 "responsibility": "Borrow and return books"},
                {"service_name": "EmptyService", "responsibility": ""},
            ],
        )
        self.assertEqual(plan.names, ("BookRepository", "BorrowingService"))
        self.assertEqual(plan.reason("BorrowingService"),
                         "model plan: Borrow and return books")

    def test_a_service_explicitly_named_by_an_intention_is_added(self):
        base = service_plan.derive(
            [{"name": "Product",
              "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Product", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_explicit_services(
            base,
            ["Develop an InventoryService for stock operations."],
        )
        self.assertIn("InventoryService", plan.names)
        self.assertIn("intention 1", plan.reason("InventoryService"))

    def test_commands_alone_do_not_add_an_explicit_service(self):
        base = service_plan.derive(
            [{"name": "Product",
              "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Product", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_explicit_services(
            base,
            ["Restock products and report low stock."],
        )
        self.assertEqual(plan.names, ("ProductRepository",))

    def test_service_plan_grammar_uses_responsibility(self):
        text = grammar_open.service_plan()
        self.assertEqual(grammar_check.check(text), [])
        self.assertIn("service-plan-entry", text)
        self.assertIn("responsibility", text)
        self.assertNotIn('"evidence"', text)

    def test_plan_prompt_contains_repositories_intentions_and_commands(self):
        prompt = prompts.service_plan(
            ("BookRepository",),
            ["Borrow and return books", "Track overdue loans"],
            ("book search", "borrow"),
        )
        self.assertIn("BookRepository", prompt)
        self.assertIn("Borrow and return books", prompt)
        self.assertIn("book search", prompt)
        self.assertIn("responsibility", prompt)
        self.assertIn("Commands to cover", prompt)

    def test_command_leaves_are_structured(self):
        self.assertEqual(
            service_plan.command_leaves(task_components()),
            ("Task add", "Task delete", "Task export",
             "Task import", "Task update"),
        )

    def test_prompt_block_lists_only_the_plan(self):
        block = prompts.service_plan_block(
            ("TaskRepository", "BorrowingService"),
            (("BorrowingService", "Borrow and return books"),),
        )
        self.assertIn("TaskRepository", block)
        self.assertIn("BorrowingService", block)
        self.assertIn("Borrow and return books", block)
        self.assertNotIn("TaskValidationService", block)


if __name__ == "__main__":
    unittest.main()
