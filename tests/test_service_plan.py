"""The service plan closes step E's service names to structured evidence."""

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
    def test_prompt_19_shape_has_only_the_entity_service_and_repository(self):
        plan = service_plan.derive(
            [{"name": "Task", "fields": [{"name": "task_id", "primary_key": True}]}],
            task_components(),
        )
        self.assertIsNotNone(plan)
        self.assertEqual(plan.names, ("TaskRepository",))
        self.assertNotIn("TaskValidationService", plan.names)
        self.assertNotIn("TaskService", plan.names)

    def test_a_command_without_an_entity_keeps_a_custom_service(self):
        plan = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {
                "crud_services": [{"entity": "Book", "operations": OPERATIONS}],
                "facade": {"invocation": {"commands": [
                    {"name": "borrow"},
                    {"name": "return"},
                ]}},
            },
        )
        self.assertIsNotNone(plan)
        self.assertIn("BorrowService", plan.names)
        self.assertIn("ReturnService", plan.names)
        self.assertIn("BookRepository", plan.names)
        self.assertNotIn("BookService", plan.names)

    def test_a_report_command_keeps_a_report_service(self):
        plan = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]}],
            {
                "crud_services": [{"entity": "Order", "operations": OPERATIONS}],
                "facade": {"invocation": {"commands": [{"name": "report"}]}},
            },
        )
        self.assertIn("ReportService", plan.names)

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

    def test_an_unmatched_crud_verb_does_not_create_a_service(self):
        plan = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {
                "crud_services": [{"entity": "Book", "operations": OPERATIONS}],
                "facade": {"invocation": {"commands": [{"name": "add"}]}},
            },
        )
        self.assertIsNotNone(plan)
        self.assertEqual(plan.names, ("BookRepository",))
        self.assertNotIn("AddService", plan.names)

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

    def test_model_plan_adds_a_grounded_custom_service(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_model_plan(
            base,
            [{"service_name": "BorrowingService",
              "evidence": "Borrow and return books"}],
            ["Book"],
        )
        self.assertIn("BorrowingService", plan.names)
        self.assertIn("model plan: Borrow and return books",
                      plan.reason("BorrowingService"))

    def test_model_plan_rejects_helpers_entities_and_repositories(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_model_plan(
            base,
            [
                {"service_name": "BookValidationService", "evidence": "validate"},
                {"service_name": "BookErrorService", "evidence": "errors"},
                {"service_name": "BookService", "evidence": "book crud"},
                {"service_name": "BookRepository", "evidence": "book storage"},
                {"service_name": "BookReportingService", "evidence": "reports"},
                {"service_name": "BookReportingService", "evidence": ""},
            ],
            ["Book"],
        )
        self.assertEqual(plan.names, (
            "BookReportingService", "BookRepository",
        ))

    def test_service_plan_grammar_is_valid(self):
        text = grammar_open.service_plan()
        self.assertEqual(grammar_check.check(text), [])
        self.assertIn("service-plan-entry", text)

    def test_prompt_block_lists_only_the_plan(self):
        block = prompts.service_plan_block(("TaskRepository", "TaskService"))
        self.assertIn("TaskRepository", block)
        self.assertIn("TaskService", block)
        self.assertNotIn("TaskValidationService", block)


if __name__ == "__main__":
    unittest.main()
