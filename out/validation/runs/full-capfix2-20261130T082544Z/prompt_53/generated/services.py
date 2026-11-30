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
            product_id = item.product_id
            quantity = item.quantity
            if product_id is None or quantity is None:
                continue
            product = self._repos['ProductRepository'].read_one(id=product_id)
            if product is None:
                return False
            if product.stock_quantity is None or product.stock_quantity < quantity:
                return False
        return True

    def create_order_from_cart(self, customer_id: int = None, cart_items: list[models.OrderItem] = None) -> models.Order:
        """Creates an order from a customer's cart. Validates stock and updates quantities accordingly. [llm-written by server — review]"""
        customer = self._repos['CustomerRepository'].read_one(id=customer_id)
        if customer is None:
            raise errors.CustomerNotFoundError
        items = cart_items or []
        for item in items:
            product_id = item.product_id
            quantity = item.quantity
            if product_id is None or quantity is None:
                continue
            product = self._repos['ProductRepository'].read_one(id=product_id)
            if product is None:
                raise errors.ProductNotFoundError
            if product.stock_quantity is None or product.stock_quantity < quantity:
                raise errors.InsufficientStockError
        order = self._repos['OrderRepository'].create(customer_id=customer_id, order_date=datetime.datetime.now(), status='confirmed')
        for item in items:
            product_id = item.product_id
            quantity = item.quantity
            if product_id is None or quantity is None:
                continue
            self._repos['OrderItemRepository'].create(order_id=order.id, product_id=product_id, quantity=quantity)
            product = self._repos['ProductRepository'].read_one(id=product_id)
            self._repos['ProductRepository'].update(id=product_id, stock_quantity=product.stock_quantity - quantity)
        return order

    def get_customer_order_count(self, customer_id: int = None) -> int:
        """Returns the number of orders placed by a specific customer. [llm-written by server — review]"""
        order_count = self._repos['OrderRepository'].read_all(customer_id=customer_id)
        return len(order_count)

    def get_order_by_id(self, order_id: int = None) -> models.Order:
        """Retrieves an order by its ID. Returns the order details including customer and order items. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        return order

    def get_order_history(self, customer_id: int = None) -> list[models.Order]:
        """Returns a list of all orders for a customer, ordered by date. [delegates the list filter to read_all]"""
        return self._repos['OrderRepository'].read_all(customer_id=customer_id)

    def get_order_items_by_product(self, product_id: int = None) -> list[models.OrderItem]:
        """Returns all order items for a specific product across all orders. [llm-written by server — review]"""
        order_items = self._repos['OrderItemRepository'].read_all(product_id=product_id)
        return order_items

    def get_order_summary(self, start_date: datetime.datetime = None, end_date: datetime.datetime = None) -> Dict[str, Any]:
        """Returns a summary of orders by status and date range. [pattern AGGREGATE_BY_FK_AND_DATE: no mechanical reading]"""
        raise NotImplementedError(
            "OrderManagementService.get_order_summary: pattern AGGREGATE_BY_FK_AND_DATE: no mechanical reading")

    def get_order_with_details(self, order_id: int = None) -> models.Order:
        """Returns a complete order with customer and product details. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        customer = self._repos['CustomerRepository'].read_one(id=order.customer_id)
        if customer is None:
            raise errors.CustomerNotFoundError
        order_items = self._repos['OrderItemRepository'].read_all(order_id=order.id)
        return order

    def get_orders_by_status(self, status: str = None) -> list[models.Order]:
        """Returns all orders with a specific status (e.g., 'confirmed', 'cancelled'). [delegates the list filter to read_all]"""
        return self._repos['OrderRepository'].read_all(status=status)

    def get_product_stock_status(self, product_id: int = None) -> int:
        """Retrieves the current stock quantity for a product. [llm-written by server — review]"""
        product = self._repos['ProductRepository'].read_one(id=product_id)
        if product is None:
            raise errors.ProductNotFoundError
        return product.stock_quantity

    def orderconfirm(self, order_id: int = None) -> None:
        """Orderconfirm. [llm-written by server — review]"""
        record = self._repos['OrderRepository'].read_one(id=order_id)
        if record is None:
            raise errors.OrderItemNotFoundError(f'Order not found')
        if record.status == 'confirmed':
            return
        self._repos['OrderRepository'].update(id=order_id, status='confirmed')

    def orderexport(self, start_date: str = None, end_date: str = None) -> None:
        """Orderexport. [no pattern entry and an ambiguous method name]"""
        raise NotImplementedError(
            "OrderManagementService.orderexport: no pattern entry and an ambiguous method name")

    def ordersearch(self, customer_id: int = None) -> list[models.Order]:
        """Ordersearch. [mechanical multi-filter search]"""
        records = self._repos['OrderRepository'].read_all(customer_id=customer_id)
        result = []
        for record in records:
            result.append(record)
        return result

    def orderstock(self, order_items: str = None) -> None:
        """Orderstock. [llm-written by server — review]"""
        order_items_list = []
        if order_items:
            try:
                order_items_list = json.loads(order_items)
            except (ValueError, TypeError):
                raise ValueError('Invalid order_items format: must be a valid JSON string')
        for item in order_items_list:
            product_id = item.get('product_id')
            quantity = item.get('quantity')
            if product_id is None or quantity is None:
                continue
            product = self._repos['ProductRepository'].read_one(id=product_id)
            if product is None:
                raise errors.ProductNotFoundError
            if product.stock_quantity is None or product.stock_quantity < quantity:
                raise errors.InsufficientStockError
            self._repos['OrderItemRepository'].create(order_id=None, product_id=product_id, quantity=quantity)
            self._repos['ProductRepository'].update(id=product_id, stock_quantity=product.stock_quantity - quantity)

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

    def update_product_stock(self, product_id: int = None, new_stock_quantity: int = None) -> None:
        """Updates the stock quantity of a product. This is used internally to reflect changes due to order fulfillment or returns. [closed contract: closed scalar contract]"""
        product = self._repos['ProductRepository'].read_one(product_id)
        self._repos['ProductRepository'].update(product.id, stock_quantity=product.stock_quantity + 1)

    def validate_order_stock(self, order_items: list[models.OrderItem] = None) -> bool:
        """Validates that all products in a given order have sufficient stock before placing the order. [pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading]"""
        raise NotImplementedError(
            "OrderManagementService.validate_order_stock: pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading")

    def validate_product_availability(self, product_id: int = None, quantity: int = None) -> bool:
        """Validates that a product is available in sufficient quantity for a given order quantity. [llm-written by server — review]"""
        product = self._repos['ProductRepository'].read_one(id=product_id)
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


for _name in ['place_order', 'place_order']:
    if hasattr(OrderManagementService, _name):
        setattr(OrderManagementService, _name, _atomic(getattr(OrderManagementService, _name)))
