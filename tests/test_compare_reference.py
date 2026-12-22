"""Tests for the clean-room reference comparator."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import compare_reference as comparator  # noqa: E402


def write(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class CompareReferenceTests(unittest.TestCase):
    def test_matching_entity_field_and_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "data_models.json", {"data_models": [{
                "name": "Product",
                "fields": [
                    {"name": "product_id", "type": "int", "primary_key": True,
                     "nullable": False, "unique": True, "foreign_key": None},
                    {"name": "name", "type": "string", "primary_key": False,
                     "nullable": False, "unique": False, "foreign_key": None},
                ],
            }]})
            write(root / "service_contracts.json", {"service_contracts": [{
                "service_name": "ProductRepository",
                "methods": [{"name": "create", "params": [{"name": "name"}],
                             "return_type": "Product", "raises": []}],
            }]})
            legacy = comparator.load_legacy(root)
            ref = {
                "prompt_id": "validation/example",
                "model": {
                    "entities": [{"name": "Product", "origin": "explicit", "fields": [
                        {"name": "id", "type": "int", "origin": "derived",
                         "primary_key": True, "decision_ref": None},
                        {"name": "name", "type": "string", "origin": "explicit",
                         "primary_key": False, "decision_ref": None},
                    ]}],
                    "relations": [], "enums": [],
                },
                "constraints": [], "invariants": [], "decisions": [],
                "operations": [{
                    "name": "create_product", "kind": "command",
                    "origin": "derived", "signature": {"inputs": [], "returns": "Product"},
                    "preconditions": [], "effects": [
                        {"target": "Product", "op": "create", "fields": {"name": "name"}}
                    ], "errors": [], "atomicity": "not_stated",
                    "reads": [], "writes": ["Product"],
                }],
                "obligations": [{
                    "id": "O1", "quote": "Products can be created.",
                    "meaning": "Create products", "realized_by": [
                        "entity:Product", "field:Product.name", "operation:create_product"
                    ], "test": "create a product",
                }],
            }
            result = comparator.compare_prompt(ref, legacy)
            self.assertEqual(result["summary"]["entities_missing"], 0)
            self.assertEqual(result["summary"]["fields_missing_explicit"], 0)
            self.assertEqual(result["summary"]["operations_missing"], 0)
            self.assertEqual(result["summary"]["obligations_missing"], 0)

    def test_missing_operation_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "data_models.json", {"data_models": []})
            write(root / "service_contracts.json", {"service_contracts": []})
            legacy = comparator.load_legacy(root)
            ref = {
                "prompt_id": "validation/example",
                "model": {"entities": [], "relations": [], "enums": []},
                "constraints": [], "invariants": [], "decisions": [],
                "operations": [{
                    "name": "delete_product", "kind": "command",
                    "origin": "explicit", "signature": {"inputs": [], "returns": "boolean"},
                    "preconditions": [], "effects": [], "errors": [],
                    "atomicity": "not_stated", "reads": [], "writes": [],
                }],
                "obligations": [{
                    "id": "O1", "quote": "Delete products.", "meaning": "Delete products",
                    "realized_by": ["operation:delete_product"], "test": "delete a product",
                }],
            }
            result = comparator.compare_prompt(ref, legacy)
            self.assertEqual(result["summary"]["operations_missing"], 1)
            self.assertEqual(result["summary"]["obligations_missing"], 1)

    def test_structural_entity_alias_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "data_models.json", {"data_models": [
                {"name": "Order", "fields": [
                    {"name": "order_id", "type": "int", "primary_key": True,
                     "nullable": False, "unique": True, "foreign_key": None},
                ]},
                {"name": "Product", "fields": [
                    {"name": "product_id", "type": "int", "primary_key": True,
                     "nullable": False, "unique": True, "foreign_key": None},
                ]},
                {"name": "OrderItem", "fields": [
                    {"name": "order_item_id", "type": "int", "primary_key": True,
                     "nullable": False, "unique": True, "foreign_key": None},
                    {"name": "order_id", "type": "int", "primary_key": False,
                     "nullable": False, "unique": False,
                     "foreign_key": {"target_entity": "Order", "target_field": "order_id"}},
                    {"name": "product_id", "type": "int", "primary_key": False,
                     "nullable": False, "unique": False,
                     "foreign_key": {"target_entity": "Product", "target_field": "product_id"}},
                    {"name": "quantity", "type": "int", "primary_key": False,
                     "nullable": False, "unique": False, "foreign_key": None},
                ]},
            ]})
            write(root / "service_contracts.json", {"service_contracts": []})
            legacy = comparator.load_legacy(root)
            ref = {
                "prompt_id": "validation/example",
                "model": {
                    "entities": [{
                        "name": "OrderLine", "origin": "derived", "fields": [
                            {"name": "id", "type": "int", "origin": "derived",
                             "primary_key": True, "decision_ref": None},
                            {"name": "order_id", "type": "int", "origin": "derived",
                             "primary_key": False, "decision_ref": None},
                            {"name": "product_id", "type": "int", "origin": "derived",
                             "primary_key": False, "decision_ref": None},
                            {"name": "quantity", "type": "int", "origin": "explicit",
                             "primary_key": False, "decision_ref": None},
                        ],
                    }],
                    "relations": [
                        {"from": "OrderLine", "field": "order_id", "to": "Order",
                         "cardinality": "many_to_one"},
                        {"from": "OrderLine", "field": "product_id", "to": "Product",
                         "cardinality": "many_to_one"},
                    ], "enums": [],
                },
                "constraints": [], "invariants": [], "decisions": [],
                "operations": [], "obligations": [],
            }
            result = comparator.compare_prompt(ref, legacy)
            self.assertEqual(result["model"]["entity_aliases"].get("OrderLine"), "OrderItem")
            self.assertEqual(result["summary"]["entities_missing"], 0)
            self.assertNotIn("OrderItem", result["summary"]["extra_entities"])


if __name__ == "__main__":
    unittest.main()
