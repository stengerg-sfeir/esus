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
        self.assertIn("FILTER_BY_FIELD", names)
        for name in names:
            self.assertIsNone(
                rejection_reason(name, "list[Employee]"), name)
        match = next(item for item in matches
                     if item["source"].endswith("list_employees_by_department"))
        self.assertEqual(match["pattern_id"], "FILTER_BY_FIELD")
        self.assertEqual(match["decision"], "decided")


if __name__ == "__main__":
    unittest.main()
