"""Contract inference merges into an existing review record, never overwrites."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reviews import review_contracts  # noqa: E402


def context():
    return {
        "models": [
            {"name": "Book", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "available_copies", "type": "int"},
            ]},
            {"name": "Loan", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "status", "type": "string"},
                {"name": "book_id", "type": "int",
                 "foreign_key": {"target_entity": "Book",
                                 "target_field": "id"}},
            ]},
        ],
        "repositories": [{
            "entity": "Book",
            "interface_name": "BookRepository",
            "methods": [
                {"name": "read_one",
                 "params": [{"name": "id", "type": "int"}],
                 "return_type": "Book"},
                {"name": "update"},
            ],
        }, {
            "entity": "Loan",
            "interface_name": "LoanRepository",
            "methods": [
                {"name": "read_one",
                 "params": [{"name": "id", "type": "int"}],
                 "return_type": "Loan"},
                {"name": "update"},
            ],
        }],
        "services": [{
            "service_name": "LibraryService",
            "methods": [{
                "name": "return_book",
                "description": (
                    "Returns a loan, updates status to 'returned', and "
                    "increments the book's available copies."
                ),
                "params": [{"name": "loan_id", "type": "int"}],
            }],
        }],
    }


def status_record():
    return {
        "holder": "LibraryService", "method": "return_book",
        "decided_by": "auto",
        "bindings": [{"name": "loan", "repository": "LoanRepository",
                      "method": "read_one", "args": ["loan_id"]}],
        "effects": [{"target": "loan.status", "op": "set",
                     "value": "'returned'",
                     "write": "LoanRepository.update"}],
    }


class ContractInferenceTests(unittest.TestCase):
    def run_inference(self, records, *, only_existing=True):
        ctx = context()
        with mock.patch.object(
                review_contracts.generator, "load_context", return_value=ctx), \
             mock.patch.object(
                review_contracts.contract_rules, "load_method_contracts",
                return_value=(records, 0)), \
             mock.patch.object(
                review_contracts.contract_rules, "save_method_contracts"
             ) as save:
            changed = review_contracts.add_inferred_stock_effects(
                "unused", only_existing=only_existing)
        return changed, records, save

    def test_an_existing_status_contract_gets_the_increment_merged(self):
        records = [status_record()]
        changed, records, save = self.run_inference(records)
        self.assertEqual(changed, 2)
        effects = records[0]["effects"]
        self.assertIn(
            {"target": "book.available_copies", "op": "increment",
             "by": "1", "write": "BookRepository.update"},
            effects,
        )
        self.assertEqual(effects[0]["target"], "loan.status")
        self.assertIn(
            {"name": "book", "repository": "BookRepository",
             "method": "read_one", "args": ["loan.book_id"]},
            records[0]["bindings"],
        )
        self.assertTrue(save.called)

    def test_the_merge_is_idempotent(self):
        records = [status_record()]
        self.run_inference(records)
        changed, records, save = self.run_inference(records)
        self.assertEqual(changed, 0)
        increments = [effect for effect in records[0]["effects"]
                      if effect.get("target") == "book.available_copies"
                      and effect.get("op") == "increment"]
        self.assertEqual(len(increments), 1)
        self.assertFalse(save.called)

    def test_an_existing_effect_without_its_binding_gets_the_binding(self):
        record = status_record()
        record["effects"].append({
            "target": "book.available_copies", "op": "increment",
            "by": "1", "write": "BookRepository.update"})
        records = [record]
        changed, records, save = self.run_inference(records)
        self.assertEqual(changed, 2)
        self.assertIn(
            {"name": "book", "repository": "BookRepository",
             "method": "read_one", "args": ["loan.book_id"]},
            records[0]["bindings"],
        )
        changed, records, save = self.run_inference(records)
        self.assertEqual(changed, 0)
        self.assertFalse(save.called)

    def test_only_existing_never_creates_an_unreviewed_contract(self):
        changed, records, save = self.run_inference([])
        self.assertEqual(changed, 0)
        self.assertEqual(records, [])
        self.assertFalse(save.called)

    def test_a_collection_member_not_found_stays_open(self):
        ctx = context()
        ctx["entities"] = ["Order", "Product"]
        method = {
            "name": "create_order_with_products",
            "params": [
                {"name": "customer_id", "type": "int"},
                {"name": "products", "type": "list[dict]"},
            ],
        }
        preconditions, open_errors = review_contracts._obvious_preconditions(
            ctx,
            ["CustomerNotFoundError", "ProductNotFoundError"],
            review_contracts._fields(ctx),
            method,
        )
        self.assertEqual([item["error"] for item in preconditions],
                         ["CustomerNotFoundError"])
        self.assertEqual(open_errors, ["ProductNotFoundError"])

    def test_a_global_error_is_not_a_method_precondition(self):
        ctx = context()
        ctx["errors"] = [
            {"name": "DatabaseConnectionError", "scope": "global"},
            {"name": "CustomerNotFoundError", "scope": "method"},
        ]
        method = {"name": "find_customer", "params": [
            {"name": "customer_id", "type": "int"}]}
        preconditions, open_errors = review_contracts._obvious_preconditions(
            ctx,
            ["DatabaseConnectionError", "CustomerNotFoundError"],
            review_contracts._fields(ctx),
            method,
        )
        self.assertEqual([item["error"] for item in preconditions],
                         ["CustomerNotFoundError"])
        self.assertEqual(open_errors, [])

    def test_returns_the_current_stock_level_is_not_a_mutation(self):
        self.assertIsNone(review_contracts._stock_reservation_effect(
            context(), "service",
            "Returns the current stock level of a book."))

    def test_a_read_describing_current_stock_has_no_contract_effect(self):
        self.assertIsNone(review_contracts._stock_reservation_effect(
            context(), "service",
            "Returns the current stock level of a book by its id.", None))

    def test_a_create_targets_the_direct_object_not_a_related_entity(self):
        ctx = {
            "models": [
                {"name": "Order", "fields": [
                    {"name": "order_id", "type": "int", "primary_key": True},
                    {"name": "customer_id", "type": "int"},
                ]},
                {"name": "Product", "fields": [
                    {"name": "product_id", "type": "int", "primary_key": True},
                    {"name": "stock_quantity", "type": "int"},
                ]},
            ],
            "entity_names": ["Order", "Product"],
            "repositories": [
                {"entity": "Order", "interface_name": "OrderRepository",
                 "methods": [{"name": "create"}]},
                {"entity": "Product", "interface_name": "ProductRepository",
                 "methods": [{"name": "create"}]},
            ],
            "errors": [],
        }
        method = {
            "name": "create_order_with_products",
            "description": (
                "Creates a new order with a list of products and quantities."
            ),
            "params": [
                {"name": "customer_id", "type": "int"},
                {"name": "products", "type": "list[dict]"},
            ],
            "return_type": "int",
        }
        proposal = review_contracts._propose(
            ctx, "OrderService", method, "service", "")
        self.assertIsNotNone(proposal)
        self.assertEqual([item["class"] for item in proposal["creates"]],
                         ["Order"])
        self.assertEqual(
            proposal["description"],
            "Creates a new order with a list of products and quantities.")

    def test_an_open_error_does_not_replace_the_method_description(self):
        ctx = context()
        ctx["entity_names"] = ["Book", "Loan"]
        ctx["errors"] = [{
            "name": "InvalidStatusError",
            "description": "Raised when a loan status is invalid.",
        }]
        method = {
            "name": "return_book",
            "description": "Marks the loan returned and updates its status.",
            "params": [{"name": "loan_id", "type": "int"}],
            "raises": ["InvalidStatusError"],
            "return_type": "None",
        }
        proposal = review_contracts._propose(
            ctx, "LibraryService", method, "service", "")
        self.assertIsNotNone(proposal)
        self.assertEqual(
            proposal["description"],
            "Marks the loan returned and updates its status.")

    def test_a_restock_uses_its_quantity_parameter_as_the_amount(self):
        ctx = {
            "models": [{"name": "Product", "fields": [
                {"name": "product_id", "type": "int", "primary_key": True},
                {"name": "stock_qty", "type": "int"},
            ]}],
            "repositories": [{
                "entity": "Product", "interface_name": "ProductRepository",
                "methods": [{"name": "read_one"}, {"name": "update"}],
            }],
        }
        method = {
            "name": "restock",
            "description": (
                "Increases a product's stock quantity by a specified amount."
            ),
            "params": [
                {"name": "id", "type": "int"},
                {"name": "qty", "type": "int"},
            ],
        }
        effect = review_contracts._stock_reservation_effect(
            ctx, "service", method["description"], method)
        self.assertIsNotNone(effect)
        self.assertEqual(effect["by"], "qty")
        ctx["entity_names"] = ["Product"]
        bindings = []
        review_contracts._effect_binding(ctx, method, effect, bindings)
        self.assertEqual(bindings, [{
            "name": "product",
            "repository": "ProductRepository",
            "method": "read_one",
            "args": ["id"],
        }])

    def test_two_stock_counters_are_ambiguous_and_not_guessed(self):
        ctx = context()
        ctx["models"][0]["fields"].append(
            {"name": "reserved_copies", "type": "int"})
        self.assertIsNone(review_contracts._stock_reservation_effect(
            ctx, "service",
            "Returns a loan and increments the book's available copies."))


if __name__ == "__main__":
    unittest.main()
