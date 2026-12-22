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

    def test_explicit_service_names_are_extracted_from_intentions(self):
        names = service_plan.explicit_service_names([
            "Create a LibraryService with borrowing logic.",
            "Keep the LibraryService cohesive.",
            "Add a separate ReportService later.",
        ])
        self.assertEqual(names, ("LibraryService", "ReportService"))

    def test_capability_prompt_prefers_an_explicit_service_name(self):
        prompt = prompts.capability_services(
            [{"id": "C1", "capability": "Borrow and return books"}],
            [{"id": "R1", "capability": "C1",
              "kind": "business_capability",
              "responsibility": "Borrow and return"}],
            ("BookRepository",), ("Book", "Loan"), (),
            ("LibraryService",),
        )
        self.assertIn("LibraryService", prompt)
        self.assertIn("explicitly name", prompt)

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

    def test_a_service_set_can_cover_several_capabilities(self):
        base = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]},
             {"name": "Product", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Order", "operations": OPERATIONS},
                               {"entity": "Product", "operations": OPERATIONS}]},
        )
        capabilities = [
            {"id": "C1", "capability": "order lifecycle"},
            {"id": "C2", "capability": "stock restoration"},
            {"id": "C3", "capability": "product lookup"},
        ]
        responsibilities = [
            {"id": "R1", "capability": "C1", "responsibility": "cancel order",
             "kind": "business_capability"},
            {"id": "R2", "capability": "C2", "responsibility": "restore stock",
             "kind": "transaction"},
            {"id": "R3", "capability": "C3", "responsibility": "list products",
             "kind": "query"},
        ]
        payload = {
            "services": [{
                "service_name": "OrderService",
                "root_entities": ["Order", "Product"],
                "rationale": "order lifecycle and stock",
                "capabilities": ["C1", "C2"],
            }],
            "non_service_capabilities": [
                {"capability": "C3", "owner": "repository", "rationale": ""},
            ],
        }
        plan = service_plan.apply_capability_services(
            base, capabilities, responsibilities, payload,
            ["Order", "Product"])
        self.assertIn("OrderService", plan.names)
        self.assertIn("order lifecycle", plan.reason("OrderService"))
        self.assertIn("stock restoration", plan.reason("OrderService"))
        self.assertNotIn("ListService", plan.names)

    def test_mechanical_crud_and_query_capability_cannot_form_a_service(self):
        inventory = {"clauses": [
            {"id": "R1", "kind": "capability", "actions": ["create"],
             "objects": ["book", "books"]},
            {"id": "R2", "kind": "capability", "actions": ["search"],
             "objects": ["book", "books", "title"]},
        ]}
        components = {
            "crud_services": [{"entity": "Book", "operations": OPERATIONS}],
            "facade": {"invocation": {"commands": [{
                "name": "Book",
                "subcommands": [
                    {"name": "add", "options": [
                        {"name": "--title"}]},
                    {"name": "search", "options": [
                        {"name": "--title"}]},
                ],
            }]}},
        }
        models = [{"name": "Book", "fields": [
            {"name": "id"}, {"name": "title"}]}]
        capabilities = [{"id": "C1", "clause_ids": ["R1", "R2"],
                         "capability": "manage books"}]
        responsibilities = [{"id": "R1", "capability": "C1",
                             "responsibility": "create and search books",
                             "kind": "business_capability"}]
        mechanical = service_plan.mechanical_capabilities(
            capabilities, inventory, models, components, responsibilities)
        self.assertEqual(mechanical, ("C1",))
        payload = {
            "services": [{
                "service_name": "BookService",
                "root_entities": ["Book"],
                "rationale": "manage books",
                "capabilities": ["C1"],
            }],
            "non_service_capabilities": [],
        }
        decisions = service_plan.normalize_assignments(
            capabilities, payload, mechanical_ids=mechanical)
        self.assertEqual(decisions["services"], [])
        self.assertEqual(
            decisions["non_service_capabilities"][0]["capability"], "C1")
        coverage = service_plan.assignment_coverage(
            capabilities, decisions)
        self.assertEqual(coverage["ratio"], 1.0)

    def test_frozen_service_holder_canonicalizes_a_single_service(self):
        capabilities = [{"id": "C1", "capability": "order product lifecycle"}]
        payload = {
            "services": [{
                "service_name": "OrderProductAndProductService",
                "root_entities": ["OrderProduct", "Product"],
                "rationale": "order product lifecycle",
                "capabilities": ["C1"],
            }],
            "non_service_capabilities": [],
        }
        decisions = service_plan.normalize_assignments(
            capabilities, payload,
            preferred_names=("OrderProductService",))
        self.assertEqual(
            decisions["services"][0]["service_name"], "OrderProductService")

    def test_attribute_only_capability_is_mechanical(self):
        inventory = {"clauses": [{
            "id": "R1", "kind": "capability", "actions": ["have"],
            "objects": ["employee", "name", "email", "age"],
        }]}
        components = {
            "crud_services": [{"entity": "Employee",
                               "operations": OPERATIONS}],
            "facade": {"invocation": {"commands": []}},
        }
        models = [{"name": "Employee", "fields": [
            {"name": "id"}, {"name": "name"}, {"name": "email"},
            {"name": "age"}]}]
        capabilities = [{"id": "C1", "clause_ids": ["R1"],
                         "capability": "employee data"}]
        responsibilities = [{"id": "R1", "capability": "C1",
                             "responsibility": "an employee has fields",
                             "kind": "business_capability"}]
        self.assertEqual(
            service_plan.mechanical_capabilities(
                capabilities, inventory, models, components, responsibilities),
            ("C1",))

    def test_validation_keeps_a_business_service_candidate(self):
        inventory = {"clauses": [{
            "id": "R1", "kind": "capability", "actions": ["create"],
            "objects": ["book"],
        }]}
        components = {
            "crud_services": [{"entity": "Book", "operations": OPERATIONS}],
            "facade": {"invocation": {"commands": []}},
        }
        models = [{"name": "Book", "fields": [{"name": "id"}]}]
        capabilities = [{"id": "C1", "clause_ids": ["R1"],
                         "capability": "manage books"}]
        responsibilities = [{"id": "R1", "capability": "C1",
                             "responsibility": "ensure ISBN is unique",
                             "kind": "validation"}]
        self.assertEqual(
            service_plan.mechanical_capabilities(
                capabilities, inventory, models, components, responsibilities),
            ())

    def test_a_validation_capability_can_be_a_service(self):
        base = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Order", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_capability_services(
            base,
            [{"id": "C1", "capability": "fraud detection"}],
            [{"id": "R1", "capability": "C1",
              "responsibility": "detect fraudulent orders",
              "kind": "validation"}],
            {"services": [{
                "service_name": "FraudDetectionService",
                "root_entities": ["Order"],
                "rationale": "domain fraud policy",
                "capabilities": ["C1"],
            }], "non_service_capabilities": []},
            ["Order"],
        )
        self.assertIn("FraudDetectionService", plan.names)

    def test_capabilities_can_share_a_multi_root_service(self):
        base = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]},
             {"name": "Product", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Order", "operations": OPERATIONS},
                               {"entity": "Product", "operations": OPERATIONS}]},
        )
        capabilities = [
            {"id": "C1", "capability": "order lifecycle"},
            {"id": "C2", "capability": "stock consistency"},
        ]
        responsibilities = [
            {"id": "R1", "capability": "C1", "responsibility": "cancel order",
             "kind": "business_capability"},
            {"id": "R2", "capability": "C2",
             "responsibility": "restore stock on cancellation",
             "kind": "transaction"},
        ]
        decisions = [
            {"capability": "C1", "owner": "service",
             "service_name": "OrderService",
             "root_entities": ["Order", "Product"],
             "rationale": "order lifecycle with stock restoration"},
            {"capability": "C2", "owner": "service",
             "service_name": "OrderService",
             "root_entities": ["Order", "Product"],
             "rationale": "stock is part of the order cancellation workflow"},
        ]
        plan = service_plan.apply_capability_decisions(
            base, capabilities, responsibilities, decisions,
            ["Order", "Product"])
        self.assertIn("OrderService", plan.names)
        self.assertIn("order lifecycle", plan.reason("OrderService"))
        self.assertIn("stock consistency", plan.reason("OrderService"))

    def test_capability_validation_service_is_not_banned_by_category(self):
        base = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Order", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_capability_decisions(
            base,
            [{"id": "C1", "capability": "fraud detection"}],
            [{"id": "R1", "capability": "C1",
              "responsibility": "detect fraudulent orders",
              "kind": "validation"}],
            [{"capability": "C1", "owner": "service",
              "service_name": "FraudDetectionService",
              "root_entities": ["Order"],
              "rationale": "domain fraud policy"}],
            ["Order"],
        )
        self.assertIn("FraudDetectionService", plan.names)

    def test_service_owners_are_added_only_for_service_decisions(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        responsibilities = [
            {"id": "R1", "responsibility": "create books",
             "kind": "business_capability"},
            {"id": "R2", "responsibility": "borrow and return books",
             "kind": "business_capability"},
            {"id": "R3", "responsibility": "validate input",
             "kind": "validation"},
        ]
        decisions = [
            {"responsibility": "R1", "owner": "repository",
             "service_name": None, "root_entities": ["Book"]},
            {"responsibility": "R2", "owner": "service",
             "service_name": "BorrowingService", "root_entities": ["Book"],
             "rationale": "borrow and return books"},
            {"responsibility": "R3", "owner": "none",
             "service_name": None, "root_entities": []},
        ]
        plan = service_plan.apply_service_decisions(
            base, responsibilities, decisions, ["Book"])
        self.assertIn("BorrowingService", plan.names)
        self.assertNotIn("R1", plan.names)
        self.assertEqual(plan.reason("BorrowingService"),
                         "borrow and return books")

    def test_repository_and_none_decisions_leave_the_plan_empty(self):
        base = service_plan.derive(
            [{"name": "Task", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Task", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_service_decisions(
            base,
            [{"id": "R1", "responsibility": "create tasks",
              "kind": "business_capability"}],
            [{"responsibility": "R1", "owner": "repository",
              "service_name": None, "root_entities": ["Task"]}],
            ["Task"],
        )
        self.assertEqual(plan.names, ("TaskRepository",))

    def test_a_domain_validation_or_multi_root_service_is_allowed(self):
        base = service_plan.derive(
            [{"name": "Order", "fields": [{"name": "id", "primary_key": True}]},
             {"name": "Product", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Order", "operations": OPERATIONS},
                               {"entity": "Product", "operations": OPERATIONS}]},
        )
        responsibilities = [
            {"id": "R1", "responsibility": "detect fraudulent orders",
             "kind": "validation"},
            {"id": "R2", "responsibility": "cancel order and restore stock",
             "kind": "transaction"},
        ]
        decisions = [
            {"responsibility": "R1", "owner": "service",
             "service_name": "FraudValidationService",
             "root_entities": ["Order"], "rationale": "business fraud policy"},
            {"responsibility": "R2", "owner": "service",
             "service_name": "WorkflowService",
             "root_entities": ["Order", "Product"],
             "rationale": "orchestrates order and stock"},
        ]
        plan = service_plan.apply_service_decisions(
            base, responsibilities, decisions, ["Order", "Product"])
        self.assertIn("FraudValidationService", plan.names)
        self.assertIn("WorkflowService", plan.names)

    def test_model_written_rationales_are_replaced_by_a_deterministic_template(self):
        capabilities = [
            {"id": "C1", "capability": "order lifecycle"},
            {"id": "C2", "capability": "stock query"},
        ]
        responsibilities = [
            {"id": "R1", "capability": "C1",
             "responsibility": "cancel order", "kind": "transaction"},
            {"id": "R2", "capability": "C1",
             "responsibility": "restore stock", "kind": "business_capability"},
            {"id": "R3", "capability": "C2",
             "responsibility": "list product stock", "kind": "query"},
        ]
        payload = {
            "services": [{
                "service_name": "OrderService",
                "root_entities": ["Product", "Order"],
                "rationale": "model prose",
                "capabilities": ["C1"],
            }],
            "non_service_capabilities": [{
                "capability": "C2",
                "owner": "repository",
                "rationale": "model prose C2",
            }],
        }
        result = service_plan.canonicalize_rationales(
            payload, capabilities, responsibilities)
        self.assertTrue(result["services"][0]["rationale"].startswith(
            "OrderService is the planned business service for C1 "
            "(order lifecycle) over root entities Order, Product."))
        self.assertIn(
            "It owns responsibilities R1 (transaction): cancel order; "
            "R2 (business_capability): restore stock.",
            result["services"][0]["rationale"])
        self.assertIn(
            "C2 (stock query) is owned by repository. "
            "Responsibilities: R3 (query): list product stock.",
            result["non_service_capabilities"][0]["rationale"])
        self.assertEqual(payload["services"][0]["rationale"], "model prose")
        again = service_plan.canonicalize_rationales(
            result, capabilities, responsibilities)
        self.assertEqual(again, result)

    def test_a_service_without_rationale_is_rejected(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_service_decisions(
            base,
            [{"id": "R1", "responsibility": "borrow books",
              "kind": "business_capability"}],
            [{"responsibility": "R1", "owner": "service",
              "service_name": "BorrowingService",
              "root_entities": ["Book"], "rationale": ""}],
            ["Book"],
        )
        self.assertEqual(plan.names, ("BookRepository",))

    def test_unknown_service_root_is_rejected(self):
        base = service_plan.derive(
            [{"name": "Book", "fields": [{"name": "id", "primary_key": True}]}],
            {"crud_services": [{"entity": "Book", "operations": OPERATIONS}]},
        )
        plan = service_plan.apply_service_decisions(
            base,
            [{"id": "R1", "responsibility": "borrow books",
              "kind": "business_capability"}],
            [{"responsibility": "R1", "owner": "service",
              "service_name": "BorrowingService",
              "root_entities": ["Ghost"],
              "rationale": "borrow books"}],
            ["Book"],
        )
        self.assertEqual(plan.names, ("BookRepository",))

    def test_responsibility_and_service_decision_grammars_are_valid(self):
        self.assertEqual(grammar_check.check(
            grammar_open.responsibility_plan()), [])
        self.assertEqual(grammar_check.check(
            grammar_open.service_decisions()), [])
        self.assertEqual(grammar_check.check(
            grammar_open.capability_plan()), [])
        self.assertEqual(grammar_check.check(
            grammar_open.capability_responsibilities()), [])
        self.assertEqual(grammar_check.check(
            grammar_open.capability_decisions()), [])
        self.assertEqual(grammar_check.check(
            grammar_open.capability_services()), [])

    def test_service_plan_grammar_uses_responsibility(self):
        text = grammar_open.service_plan()
        self.assertEqual(grammar_check.check(text), [])
        self.assertIn("service-plan-entry", text)
        self.assertIn("responsibility", text)
        self.assertNotIn('"evidence"', text)

    def test_intention_prompt_requires_prompt_grounding(self):
        prompt = prompts.intentions("Manage hotel bookings and prevent overlap.")
        self.assertIn("grounded in words or a clause", prompt)
        self.assertIn("do not add properties", prompt)

    def test_capability_responsibility_prompt_requires_every_capability(self):
        capabilities = [{"id": "C1", "capability": "Manage bookings"}]
        prompt = prompts.capability_responsibilities(
            capabilities, ["R1 [capability]: manage booking"], ("booking add",),
            ["Booking"])
        self.assertIn("exactly one capability id", prompt)
        repair = prompts.capability_responsibilities(
            capabilities, ["R1 [capability]: manage booking"], ("booking add",),
            ["Booking"], feedback=["capability C1 has no responsibility"],
            previous={"responsibilities": []})
        self.assertIn("Previous invalid responsibilities", repair)
        self.assertIn("capability C1 has no responsibility", repair)
        self.assertIn('"responsibilities": []', repair)
        self.assertIn("Return the complete responsibility list again", repair)
        self.assertIn('"evidence": ["R2"]', prompt)
        self.assertIn("never prose", prompt)

    def test_structured_capability_intentions_are_json_in_prompt(self):
        intentions = [{
            "clause_id": "R2", "kind": "capability",
            "verb": "belong", "object": "department",
            "qualifier": "to department", "source": "Employees belong to departments.",
        }]
        prompt = prompts.capability_responsibilities(
            [{"id": "C1", "capability": "manage", "clause_ids": ["R2"]}],
            intentions, ("booking add",), ["Booking"])
        self.assertIn('"clause_id": "R2"', prompt)
        self.assertIn('"verb": "belong"', prompt)
        self.assertIn('"object": "department"', prompt)
        self.assertIn("clauses R2", prompt)
        plan_prompt = prompts.capability_plan(
            intentions, ("booking add",), ["Booking"], actionable_ids=["R2"])
        self.assertIn('"clause_id": "R2"', plan_prompt)
        self.assertIn("misses canonical intention",
                      prompts.capability_responsibilities(
                          [{"id": "C1", "capability": "manage", "clause_ids": ["R2"]}],
                          intentions, ("booking add",), ["Booking"],
                          feedback=["capability C1 misses canonical intention 'belong department'"]))

    def test_capability_prompt_forbids_crud_passthrough(self):
        plan_prompt = prompts.capability_plan(
            ["Manage bookings"], ("booking add",), ["Booking"])
        self.assertIn("Do not make plain create/read/update/delete", plan_prompt)
        services_prompt = prompts.capability_services(
            [{"id": "C1", "capability": "Manage bookings"}],
            [{"id": "R1", "capability": "C1",
              "responsibility": "Manage bookings", "kind": "business_capability"}],
            ["BookingRepository: create, read_one, read_all, update, delete"],
            ["Booking"], ("booking add",))
        self.assertIn("must own at least one non-CRUD", services_prompt)
        self.assertIn("non_service_capabilities", services_prompt)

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
