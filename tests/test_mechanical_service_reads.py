"""Mechanical service bodies for simple reads and status setters."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from generation.emitters.services.workflows import (
    _service_field_read_body,
    _service_update_status_body,
)


def product_context():
    return {
        "entity_names": ["Product"],
        "models": [{
            "name": "Product",
            "fields": [
                {"name": "product_id", "type": "int", "primary_key": True},
                {"name": "name", "type": "string"},
                {"name": "price", "type": "decimal"},
                {"name": "stock_quantity", "type": "int"},
            ],
        }],
        "repositories": [{
            "entity": "Product",
            "interface_name": "ProductRepository",
            "methods": [{
                "name": "find_product_by_id",
                "params": [{"name": "product_id", "type": "int"}],
                "return_type": "dict",
            }],
        }],
    }


def order_context():
    return {
        "mappings": {},
        "errors": [],
        "entity_names": ["Customer", "Order"],
        "models": [
            {"name": "Customer", "fields": [
                {"name": "customer_id", "type": "int", "primary_key": True},
                {"name": "name", "type": "string"},
            ]},
            {"name": "Order", "fields": [
                {"name": "order_id", "type": "int", "primary_key": True},
                {"name": "status", "type": "string"},
            ]},
        ],
        "repositories": [
            {"entity": "Customer", "interface_name": "CustomerRepository",
             "methods": [
                 {"name": "read_one"},
                 {"name": "update"},
             ]},
            {"entity": "Order", "interface_name": "OrderRepository",
             "methods": [
                 {"name": "read_one"},
                 {"name": "update"},
             ]},
        ],
    }


class MechanicalServiceReadTests(unittest.TestCase):
    def test_a_single_field_read_is_mechanically_delegated(self):
        ctx = product_context()
        params = [("product_id", "product_id", "int")]
        body = _service_field_read_body(
            ctx, "InventoryService",
            {"name": "get_product_stock_status",
             "description": "Returns the current stock level of a product."},
            params, "int")
        self.assertIsNotNone(body)
        text = "\n".join(body)
        self.assertIn("ProductRepository", text)
        self.assertIn("find_product_by_id(product_id)", text)
        self.assertIn("'stock_quantity'", text)
        self.assertNotIn("'price'", text)

    def test_a_composite_service_name_does_not_pick_the_wrong_entity(self):
        ctx = order_context()
        params = [("order_id", "order_id", "int"),
                  ("status", "status", "str")]
        body = _service_update_status_body(
            ctx, "CustomerOrderService",
            {"name": "update_order_status",
             "description": "Updates an order's status."},
            params)
        self.assertIsNotNone(body)
        text = "\n".join(body)
        self.assertIn("'OrderRepository'", text)
        self.assertNotIn("'CustomerRepository'", text)
        self.assertIn("status=status", text)


if __name__ == "__main__":
    unittest.main()
