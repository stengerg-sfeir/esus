"""Mechanical service bodies for simple reads and status setters."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from generation.emitters.services.queries import _service_search_all_fields_body
from generation.emitters.services.workflows import (
    _service_field_read_body,
    _service_field_update_body,
    _service_order_with_items_body,
    _service_update_status_body,
)


def product_context():
    return {
        "mappings": {},
        "errors": [],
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

    def test_a_field_update_body_writes_the_named_stock_field(self):
        ctx = product_context()
        ctx["repositories"][0]["methods"].append({
            "name": "read_one",
            "params": [{"name": "product_id", "type": "int"}],
            "return_type": "Product",
        })
        ctx["repositories"][0]["methods"].append({"name": "update"})
        body = _service_field_update_body(
            ctx, "InventoryService",
            {"name": "update_product_stock",
             "description": "Updates the stock quantity of a product."},
            [("product_id", "product_id", "int"),
             ("new_stock", "new_stock", "int")], "None")
        self.assertIsNotNone(body)
        text = "\n".join(body)
        self.assertIn("read_one", text)
        self.assertIn("stock_quantity=new_stock", text)

    def test_create_order_with_items_creates_the_parent_and_lines(self):
        from tests.test_order_placement import context as order_context

        ctx = order_context()
        method = {
            "name": "create_order",
            "params": [
                {"name": "customer_id", "type": "int"},
                {"name": "order_items", "type": "list[dict]"},
            ],
            "return_type": "int",
        }
        body = _service_order_with_items_body(
            ctx, method,
            [("customer_id", "customer_id", "int"),
             ("order_items", "order_items", "list[dict]")], "int")
        self.assertIsNotNone(body)
        text = "\n".join(body)
        self.assertIn("json.loads(items)", text)
        self.assertIn("OrderRepository", text)
        self.assertIn("OrderItemRepository", text)
        self.assertIn("return order_id", text)

    def test_search_matches_every_declared_text_field(self):
        ctx = {
            "mappings": {},
            "errors": [],
            "entity_names": ["Product"],
            "models": [{
                "name": "Product",
                "fields": [
                    {"name": "product_id", "type": "int", "primary_key": True},
                    {"name": "sku", "type": "string"},
                    {"name": "name", "type": "string"},
                    {"name": "category", "type": "string"},
                ],
            }],
            "repositories": [{
                "entity": "Product",
                "interface_name": "ProductRepository",
                "methods": [{"name": "read_all", "params": []}],
            }],
        }
        body = _service_search_all_fields_body(
            ctx, {"name": "search_products"},
            [("query", "query", "str"), ("category", "category", "str")],
            "list[Product]")
        self.assertIsNotNone(body)
        text = "\n".join(body)
        self.assertIn("'sku'", text)
        self.assertIn("'name'", text)
        self.assertIn("category", text)
        self.assertIn("casefold", text)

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
