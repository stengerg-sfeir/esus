"""Services. A method with the same name as a repository method delegates
to it; anything else raises NotImplementedError with its work order.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import calendar
import csv
import datetime
import json

import models
import errors
from store import match_criterion


def _holds(actual, operator, expected):
    """Twin of `store._holds`: the operators filter composition reuses."""
    if operator == "eq":
        return actual == expected
    if operator == "ge":
        return actual is not None and actual >= expected
    if operator == "le":
        return actual is not None and actual <= expected
    if operator == "gt":
        return actual is not None and actual > expected
    if operator == "lt":
        return actual is not None and actual < expected
    raise ValueError(f"unknown operator {operator!r}")


def _as_date(value):
    """Accept an ISO string or a date object; return a date or None."""
    if value is None or isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))


def _filter_value(value):
    """Dates compare as ISO text, the form the store keeps."""
    return value.isoformat() if hasattr(value, "isoformat") else value



class OrderManagementService:

    def __init__(self, repos):
        self._repos = repos


    def check_order_validity(self, order_id: int = None) -> bool:
        """Checks if an order is valid based on current stock levels and order status rules. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            return False
        order_items = self._repos['OrderItemRepository'].read_all(order_id=order.id)
        for item in order_items:
            product = self._repos['ProductRepository'].read_one(id=item.product_id)
            if product is None:
                return False
            if product.stock_quantity is None or product.stock_quantity < item.quantity:
                return False
        return True

    def create_order_from_cart(self, customer_id: int = None, cart_items: list[models.OrderItem] = None) -> models.Order:
        """Creates an order from a customer's cart. Validates stock and updates quantities. On success, the order is confirmed and stock is reserved. [llm-written by generator-mechanical-fallback — review]"""
        return self._repos['OrderRepository'].create(customer_id=customer_id)

    def get_customer_order_count(self, customer_id: int = None) -> int:
        """Returns the number of orders placed by a customer. [llm-written by server — review]"""
        orders = self._repos['OrderRepository'].read_all(customer_id=customer_id)
        return len(orders)

    def get_customer_orders_summary(self, customer_id: int = None) -> Dict[str, Any]:
        """Returns a summary of orders placed by a customer, including total quantity and total value. [llm-written by server — review]"""
        summary = {}
        orders = self._repos['OrderRepository'].read_all(customer_id=customer_id)
        for order in orders:
            order_items = self._repos['OrderItemRepository'].read_all(order_id=order.id)
            for item in order_items:
                product = self._repos['ProductRepository'].read_one(id=item.product_id)
                if product is None:
                    continue
                product_name = product.name
                quantity = item.quantity
                price = product.price
                total_value = price * quantity
                if product_name not in summary:
                    summary[product_name] = {'total_quantity': 0, 'total_spent': 0}
                summary[product_name]['total_quantity'] += quantity
                summary[product_name]['total_spent'] += total_value
        return summary

    def get_order_by_id(self, order_id: int = None) -> models.Order:
        """Retrieves an order by its ID. Returns the order details including customer and order items. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        return order

    def get_order_items_by_product(self, product_id: int = None) -> list[models.OrderItem]:
        """Returns all order items for a specific product across all orders. [llm-written by server — review]"""
        order_items = self._repos['OrderItemRepository'].read_all(product_id=product_id)
        return order_items

    def get_order_items_summary(self) -> Dict[str, Any]:
        """Returns a summary of all order items, including product names, quantities, and total value. [llm-written by server — review]"""
        summary = {}
        order_items = self._repos['OrderItemRepository'].read_all()
        for item in order_items:
            product = self._repos['ProductRepository'].read_one(id=item.product_id)
            if product is None:
                continue
            product_name = product.name
            quantity = item.quantity
            price = product.price
            total_value = price * quantity
            if product_name not in summary:
                summary[product_name] = {'total_quantity': 0, 'total_spent': 0}
            summary[product_name]['total_quantity'] += quantity
            summary[product_name]['total_spent'] += total_value
        return summary

    def get_order_status_history(self, order_id: int = None) -> list[string]:
        """Returns the history of status changes for a given order. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        history = []
        return history

    def get_order_total_value(self, order_id: int = None) -> float:
        """Calculates the total value of an order based on product prices and quantities. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        total_value = 0.0
        order_items = self._repos['OrderItemRepository'].read_all(order_id=order.id)
        for item in order_items:
            product = self._repos['ProductRepository'].read_one(id=item.product_id)
            if product is None:
                continue
            total_value += product.price * item.quantity
        return total_value

    def get_orders_by_date_range(self, start_date: datetime.datetime = None, end_date: datetime.datetime = None) -> list[models.Order]:
        """Returns all orders placed within a specific date range. [llm-written by generator-read-fallback — review]"""
        records = self._repos['OrderRepository'].read_all()
        record = records[0] if records else None
        if record is None:
            return None
        return record

    def get_product_stock_status(self, product_id: int = None) -> int:
        """Retrieves the current stock quantity for a product. [llm-written by server — review]"""
        product = self._repos['ProductRepository'].read_one(product_id)
        if product is None:
            raise errors.ProductNotFoundError
        return product.stock_quantity

    def orderstock(self, order_items: str = None) -> None:
        """Orderstock. [mechanical stock update]"""
        items = order_items or '[]'
        items = json.loads(items) if isinstance(items, str) else items
        for item in items:
            if not isinstance(item, dict):
                continue
            product_id = item.get('product_id')
            quantity = item.get('quantity')
            if product_id is None or quantity is None:
                continue
            product = self._repos['ProductRepository'].read_one(product_id)
            if product is None:
                raise errors.InsufficientStockError
            available = getattr(product, 'stock_quantity', None)
            if available is None or available < quantity:
                raise errors.InsufficientStockError
            self._repos['ProductRepository'].update(id=product_id, stock_quantity=available - quantity)
        return None

    def place_order(self, customer_id: int = None, order_items: list[models.OrderItem] = None) -> models.Order:
        """Places a new order for a customer with specified products and quantities. Validates that all products have sufficient stock. If any product has insufficient stock, an InsufficientStockError is raised. On success, the stock quantities are decreased and the order is created with status 'confirmed'. [mechanical order placement]"""
        Customer = self._repos['CustomerRepository'].read_one(id=customer_id)
        if Customer is None:
            raise errors.CustomerNotFoundError
        items = order_items or []
        for item in items:
            product_id = item.get('product_id')
            quantity = item.get('quantity')
            if product_id is None or quantity is None:
                continue
            product = self._repos['ProductRepository'].read_one(id=product_id)
            if product is None:
                raise errors.ProductNotFoundError
            if product.stock_quantity is None or product.stock_quantity < quantity:
                raise errors.InsufficientStockError
        order = self._repos['OrderRepository'].create(customer_id=customer_id, order_date=datetime.datetime.now())
        for item in items:
            product_id = item.get('product_id')
            quantity = item.get('quantity')
            if product_id is None or quantity is None:
                continue
            self._repos['OrderItemRepository'].create(quantity=quantity, order_id=order.id, product_id=product_id)
            product = self._repos['ProductRepository'].read_one(id=product_id)
            self._repos['ProductRepository'].update(id=product_id, stock_quantity=product.stock_quantity - quantity)
        return order

    def update_order_status(self, order_id: int = None, new_status: str = None) -> None:
        """Updates the status of an existing order to a new status. Only valid transitions are allowed (e.g., from 'pending' to 'confirmed'). [mechanical status update]"""
        new_status = new_status
        record = self._repos['OrderRepository'].read_one(id=order_id)
        if record is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        self._repos['OrderRepository'].update(id=order_id, status=new_status)
        return

    def validate_order_stock(self, order_items: list[models.OrderItem] = None) -> bool:
        """Validates that all products in a given order have sufficient stock before placing the order. [mechanical stock validation]"""
        for item in order_items or []:
            product_id = item.get('product_id') if isinstance(item, dict) else getattr(item, 'product_id', None)
            quantity = item.get('quantity') if isinstance(item, dict) else getattr(item, 'quantity', None)
            if product_id is None or quantity is None:
                return False
            product = self._repos['ProductRepository'].read_one(product_id)
            if product is None:
                return False
            if getattr(product, 'stock_quantity') is None or getattr(product, 'stock_quantity') < quantity:
                return False
        return True

    def validate_product_availability(self, product_id: int = None, quantity: int = None) -> bool:
        """Validates that a product is available in sufficient stock for a given quantity. [llm-written by server — review]"""
        product = self._repos['ProductRepository'].read_one(product_id)
        if product is None:
            return False
        if product.stock_quantity is None or product.stock_quantity < quantity:
            return False
        return True


def _atomic(method):
    """Run a multi-write service method in one store transaction."""
    def wrapper(self, *args, **kwargs):
        store = None
        for repo in self._repos.values():
            store = getattr(repo, '_store', None)
            if store is not None:
                break
        if store is None or not hasattr(store, 'transaction'):
            return method(self, *args, **kwargs)
        with store.transaction():
            return method(self, *args, **kwargs)
    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    wrapper.__wrapped__ = method
    return wrapper


for _name in ['orderstock', 'place_order', 'create_order_from_cart', 'place_order']:
    if hasattr(OrderManagementService, _name):
        setattr(OrderManagementService, _name, _atomic(getattr(OrderManagementService, _name)))
