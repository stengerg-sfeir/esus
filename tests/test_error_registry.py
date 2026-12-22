"""Canonical error names and templates disable backend prose drift."""

import unittest

from kernel.extraction import error_registry


MODELS = [
    {"name": "Customer", "fields": [
        {"name": "id", "type": "int", "primary_key": True}]},
    {"name": "Invoice", "fields": [
        {"name": "id", "type": "int", "primary_key": True}]},
    {"name": "InvoiceLine", "fields": [
        {"name": "line_id", "type": "int", "primary_key": True}]},
    {"name": "Product", "fields": [
        {"name": "id", "type": "int", "primary_key": True}]},
]
REQUIREMENTS = (
    "An invoice belongs to a customer and contains multiple invoice lines. "
    "Each line references a product and quantity."
)


class ErrorRegistryTests(unittest.TestCase):
    def test_mac_and_pod_registries_canonicalize_to_the_same_errors(self):
        mac = [
            {"name": "CustomerNotFoundError", "base": "LookupError",
             "scope": "method", "description": "old wording"},
            {"name": "InvoiceLineNotFoundError", "base": "LookupError",
             "scope": "method", "description": "old wording"},
            {"name": "InvoiceNotFoundError", "base": "LookupError",
             "scope": "method", "description": "old wording"},
            {"name": "ProductNotFoundError", "base": "LookupError",
             "scope": "method", "description": "old wording"},
        ]
        pod = [
            {"name": "CustomerNotFoundError", "base": "LookupError",
             "scope": "method", "description": "other wording"},
            {"name": "DuplicateInvoiceLineError", "base": "ValueError",
             "scope": "method", "description": "invented"},
            {"name": "InvoiceNotFoundError", "base": "LookupError",
             "scope": "method", "description": "other wording"},
            {"name": "ProductNotFoundError", "base": "LookupError",
             "scope": "method", "description": "other wording"},
        ]
        left = error_registry.canonicalize(mac, MODELS, REQUIREMENTS)
        right = error_registry.canonicalize(pod, MODELS, REQUIREMENTS)
        self.assertEqual(left, right)
        names = [item["name"] for item in left]
        self.assertEqual(names, [
            "CustomerNotFoundError", "InvoiceLineNotFoundError",
            "InvoiceNotFoundError", "ProductNotFoundError",
        ])
        self.assertNotIn("DuplicateInvoiceLineError", names)
        self.assertTrue(all(item["description"].endswith(".") for item in left))

    def test_explicit_and_grounded_non_not_found_errors_survive(self):
        requirements = (
            "InvoiceLine.quantity must be positive. "
            "Raise InvalidQuantityError when the quantity is invalid."
        )
        output = error_registry.canonicalize([
            {"name": "CustomerNotFoundError"},
            {"name": "InvalidQuantityError", "base": "ValueError"},
            {"name": "UnrelatedWidgetError", "base": "ValueError"},
        ], MODELS, requirements)
        names = [item["name"] for item in output]
        self.assertIn("InvalidQuantityError", names)
        self.assertNotIn("UnrelatedWidgetError", names)

    def test_empty_registry_stays_empty(self):
        self.assertEqual(
            error_registry.canonicalize([], MODELS, REQUIREMENTS), [])


if __name__ == "__main__":
    unittest.main()
