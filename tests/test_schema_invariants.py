"""Schema invariants come from the model, rules from the model only when needed.

Step C used to ask the small model for field facts already present in
`data_models.json`. These tests pin the mechanical set and the merge that keeps
the model's rules without duplicating a schema line.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import schema_invariants  # noqa: E402


DOCUMENTS = {
    "data_models": [{
        "name": "Budget",
        "fields": [
            {"name": "id", "type": "int", "primary_key": True,
             "nullable": False, "unique": True},
            {"name": "category_id", "type": "int", "nullable": False,
             "foreign_key": {"target_entity": "Category",
                             "target_field": "id"}},
            {"name": "month", "type": "string", "nullable": False},
            {"name": "amount_limit_cents", "type": "int", "nullable": False},
            {"name": "note", "type": "string", "nullable": True},
        ],
    }],
}

REQUIREMENTS = (
    "A budget is unique for a category and month: "
    "UNIQUE(category_id, month). amount_limit_cents must be non-negative."
)


class SchemaInvariantTests(unittest.TestCase):
    def test_field_facts_are_rendered_once(self):
        entries = schema_invariants.schema_invariants(DOCUMENTS, REQUIREMENTS)
        texts = [entry["text"] for entry in entries]
        self.assertIn(
            "Budget.id must be an auto-incremented integer primary key "
            "with default value None", texts)
        self.assertIn("Budget.category_id must reference an existing Category.id",
                      texts)
        self.assertIn("Budget.month must not be null", texts)
        self.assertIn("Budget.note must be a string", texts)
        self.assertNotIn("Budget.note must not be null", texts)
        self.assertTrue(all(entry["kind"] == "schema" for entry in entries))
        self.assertEqual(len(texts), len(set(texts)))

    def test_composite_unique_and_numeric_bound_are_read_from_requirements(self):
        entries = schema_invariants.schema_invariants(DOCUMENTS, REQUIREMENTS)
        texts = [entry["text"] for entry in entries]
        self.assertIn(
            "Budget must have a unique constraint on (category_id, month)", texts)
        self.assertIn("Budget.amount_limit_cents must be non-negative", texts)

    def test_a_negated_positive_bound_is_not_inverted(self):
        self.assertIsNone(schema_invariants._numeric_bound(
            "Product", "price", "price must not be positive"))
        self.assertEqual(
            schema_invariants._numeric_bound(
                "Product", "price", "price must be positive"),
            ("positive", "1"))

    def test_inferred_uniqueness_is_not_a_schema_fact(self):
        documents = {"data_models": [{"name": "Contact", "fields": [
            {"name": "email", "type": "string", "unique": True,
             "unique_status": "inferred"}]}]}
        texts = [entry["text"] for entry in
                 schema_invariants.schema_invariants(documents, "")]
        self.assertNotIn("Contact.email must be unique", texts)

    def test_explicit_uniqueness_stays_a_schema_fact(self):
        documents = {"data_models": [{"name": "Contact", "fields": [
            {"name": "email", "type": "string", "unique": True,
             "unique_status": "explicit"}]}]}
        texts = [entry["text"] for entry in
                 schema_invariants.schema_invariants(documents, "")]
        self.assertIn("Contact.email must be unique", texts)

    def test_a_slash_vocabulary_becomes_a_schema_invariant(self):
        documents = {"data_models": [{"name": "Expense", "fields": [
            {"name": "payment_method", "type": "string", "nullable": False}]}]}
        entries = schema_invariants.schema_invariants(
            documents, "payment_method (cash/card/transfer)")
        self.assertIn(
            "Expense.payment_method must be one of 'cash', 'card', 'transfer'",
            [entry["text"] for entry in entries])

    def test_merge_puts_schema_first_and_drops_exact_duplicates(self):
        schema = [{"text": "Budget.month must not be null", "kind": "schema"}]
        merged = schema_invariants.merge_invariants(schema, [
            {"text": "Budget.month must not be null", "kind": "rule"},
            {"text": "A budget may not exceed its limit", "kind": "rule"},
        ])
        self.assertEqual([item["kind"] for item in merged],
                         ["schema", "rule"])
        self.assertEqual(merged[0]["text"], "Budget.month must not be null")

    def test_rule_prose_is_canonicalized_from_model_fields(self):
        models = [{"name": "InvoiceLine", "fields": [
            {"name": "line_id", "type": "int", "primary_key": True},
            {"name": "invoice_id", "type": "int",
             "foreign_key": {"target_entity": "Invoice", "target_field": "id"}},
            {"name": "product_id", "type": "int",
             "foreign_key": {"target_entity": "Product", "target_field": "id"}},
            {"name": "quantity", "type": "int"},
            {"name": "line_total", "type": "decimal"},
        ]}, {"name": "Invoice", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "customer_id", "type": "int",
             "foreign_key": {"target_entity": "Customer", "target_field": "id"}},
            {"name": "total_amount", "type": "decimal", "status": "deduced"},
        ]}, {"name": "Product", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
            {"name": "price", "type": "decimal"},
        ]}, {"name": "Customer", "fields": [
            {"name": "id", "type": "int", "primary_key": True},
        ]}]
        documents = {"data_models": models}
        requirements = (
            "An invoice belongs to a customer and contains multiple invoice "
            "lines. Each line references a product and quantity. The invoice "
            "total must be calculated from its lines."
        )
        mac = [
            "An invoice must reference a valid customer via customer_id.",
            "Each invoice line must have a positive quantity.",
            "Each invoice line must reference a valid product by product_id.",
            "The line_total of an invoice line must equal the product price "
            "multiplied by the quantity of that line.",
            "The total_amount of an invoice must equal the sum of the "
            "line_total values of all invoice lines associated with that invoice.",
        ]
        pod = [
            "An invoice must reference a customer through the customer_id field.",
            "Each invoice line must have a positive quantity.",
            "Each invoice line must reference a product that exists in the "
            "Product entity.",
            "The issue_date of an invoice must be a valid date in the past or present.",
            "The line total of an invoice line must equal the product price "
            "multiplied by the quantity.",
            "The total amount of an invoice must equal the sum of the line "
            "totals of its invoice lines.",
        ]
        left = schema_invariants.canonicalize_rules(mac, documents, requirements)
        right = schema_invariants.canonicalize_rules(pod, documents, requirements)
        self.assertEqual(left, right)
        texts = [item["text"] for item in left]
        self.assertIn("Invoice.total_amount must equal the sum of "
                      "InvoiceLine.line_total.", texts)
        self.assertIn("InvoiceLine.line_total must equal Product.price "
                      "multiplied by InvoiceLine.quantity.", texts)
        self.assertIn("InvoiceLine.quantity must be positive.", texts)
        self.assertFalse(any("issue_date" in text for text in texts))


if __name__ == "__main__":
    unittest.main()
