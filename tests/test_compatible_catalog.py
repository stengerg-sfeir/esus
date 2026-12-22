"""Only return-shape-compatible patterns are offered to the classifier."""

import unittest
from unittest import mock

from kernel.extraction import classification
from kernel.pattern_shapes import rejection_reason


class _Log:
    def __init__(self):
        self.lines = []

    def write(self, message):
        self.lines.append(message)


class CompatibleCatalogTests(unittest.TestCase):
    def test_list_return_offers_only_collection_patterns(self):
        documents = {
            "data_models": [{"name": "Employee", "fields": [
                {"name": "id", "type": "int", "primary_key": True}]}],
            "service_contracts": [{
                "service_name": "DepartmentEmployeeService",
                "methods": [{
                    "name": "list_employees_by_department",
                    "description": "Lists employees in a department.",
                    "params": [{"name": "department_id", "type": "int"}],
                    "return_type": "list[Employee]",
                }],
            }],
        }
        seen = {}

        def fake_classifier(llm, text, catalog):
            seen["catalog"] = catalog
            return {
                "target_text": text,
                "domain": "REPO_QUERY",
                "pattern_id": "FILTER_BY_FIELD",
                "confidence": 0.99,
                "step1_probabilities": {"REPO_QUERY": 1.0},
                "step2_probabilities": {"FILTER_BY_FIELD": 0.99},
            }

        with mock.patch.object(
            classification, "classify_requirement_2step", fake_classifier
        ):
            matches = classification.classify_documents(
                object(), documents, _Log())
        offered = seen["catalog"]["REPO_QUERY"]
        names = [entry["pattern_id"] for entry in offered]
        self.assertNotIn("AGGREGATE_BY_FK_AND_DATE", names)
        self.assertNotIn("READ_ALL", names)
        self.assertNotIn("FILTER_WITH_PAGINATION", names)
        self.assertIn("FILTER_BY_FIELD", names)
        for name in names:
            self.assertIsNone(
                rejection_reason(name, "list[Employee]"), name)
        match = next(item for item in matches
                     if item["source"].endswith("list_employees_by_department"))
        self.assertEqual(match["pattern_id"], "FILTER_BY_FIELD")
        self.assertEqual(match["decision"], "decided")

    def test_scalar_aggregate_only_keeps_fields_the_model_supports(self):
        documents = {
            "data_models": [{"name": "InvoiceLine", "fields": [
                {"name": "line_id", "type": "int", "primary_key": True},
                {"name": "invoice_id", "type": "int", "foreign_key": {
                    "target_entity": "Invoice", "target_field": "id"}},
                {"name": "quantity", "type": "int"},
                {"name": "line_total", "type": "decimal"},
            ]}],
            "persistence_ports": {"repositories": [{
                "entity": "InvoiceLine",
                "interface_name": "InvoiceLineRepository",
                "methods": [],
            }]},
            "service_contracts": [{
                "service_name": "InvoiceLineRepository",
                "methods": [{
                    "name": "calculate_total_amount",
                    "description": "The invoice total is calculated from its lines.",
                    "params": [{"name": "invoice_id", "type": "int"}],
                    "return_type": "float",
                }],
            }],
        }
        seen = {}

        def fake_classifier(llm, text, catalog):
            seen["catalog"] = catalog
            return {
                "target_text": text,
                "domain": "REPO_QUERY",
                "pattern_id": "AGGREGATE_BY_FK",
                "confidence": 0.99,
                "step1_probabilities": {"REPO_QUERY": 1.0},
                "step2_probabilities": {"AGGREGATE_BY_FK": 0.99},
            }

        with mock.patch.object(
            classification, "classify_requirement_2step", fake_classifier
        ):
            matches = classification.classify_documents(
                object(), documents, _Log())
        names = [entry["pattern_id"]
                 for entry in seen["catalog"]["REPO_QUERY"]]
        self.assertEqual(names, ["AGGREGATE_BY_FK"])
        match = next(item for item in matches
                     if item["source"].endswith("calculate_total_amount"))
        self.assertEqual(match["pattern_id"], "AGGREGATE_BY_FK")


if __name__ == "__main__":
    unittest.main()
