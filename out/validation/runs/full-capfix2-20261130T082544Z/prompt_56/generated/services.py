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



class OrderItemService:

    def __init__(self, repos):
        self._repos = repos


    def create_order_item(self, order_id: int = None, product_id: int = None, quantity: int = None) -> None:
        """Creates a new OrderItem. [llm-written by server — review]"""
        if order_id is None or product_id is None or quantity is None:
            raise ValueError('missing required field')
        if quantity <= 0:
            raise ValueError('Quantity must be a positive integer')
        self._repos['OrderItemRepository'].create(order_id=order_id, product_id=product_id, quantity=quantity)

    def delete_order_item(self, order_item_id: int = None) -> None:
        """Deletes an existing OrderItem. [llm-written by server — review]"""
        self._repos['OrderItemRepository'].delete(order_item_id=order_item_id)

    def read_all_order_items(self) -> list[models.OrderItem]:
        """Lists every OrderItem. [composes OrderItemRepository.read_all over READ_ALL]"""
        records = self._repos['OrderItemRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_order_item_by_id(self, order_item_id: int = None) -> models.OrderItem | None:
        """Reads one OrderItem by its key. [mechanical standard read]"""
        try:
            return self._repos['OrderItemRepository'].read_one(order_item_id)
        except errors.OrderItemNotFoundError:
            return None

    def update_order_item(self, order_item_id: int = None, order_id: int = None, product_id: int = None, quantity: int = None) -> None:
        """Updates an existing OrderItem. [llm-written by server — review]"""
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be a positive integer")
        self._repos['OrderItemRepository'].update(order_item_id=order_item_id, order_id=order_id, product_id=product_id, quantity=quantity)

    def validate_order_item_quantity(self, quantity: int = None) -> bool:
        """Validates that the quantity in an order item is positive and numeric. [llm-written by server — review]"""
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be a positive integer")
        return True


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def cancel_order(self, order_id: int = None) -> None:
        """Cancels an order, which releases the reserved stock quantities of the products in the order. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        for line in self._repos['OrderItemRepository'].get_order_items_by_order_id(order_id=order_id):
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is None:
                continue
            self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity + line.quantity)
        self._repos['OrderRepository'].update(order_id=order.order_id, status='cancelled')

    def create_order(self, customer_id: int = None, order_date: Any = None, status: str = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if customer_id is None or order_date is None or status is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(customer_id=customer_id, order_date=order_date, status=status)

    def delete_order(self, order_id: int = None) -> None:
        """Deletes an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].delete(order_id=order_id)

    def orderconfirm(self, order_id: int = None) -> None:
        """Orderconfirm. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        if order.status != 'pending':
            raise errors.InvalidOrderStatusError(f'Order status must be "pending" to confirm')
        for line in self._repos['OrderItemRepository'].get_order_items_by_order_id(order_id=order_id):
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is not None:
                self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity - line.quantity)
        self._repos['OrderRepository'].update(order_id=order.order_id, status='confirmed')

    def read_all_orders(self) -> list[models.Order]:
        """Lists every Order. [composes OrderRepository.read_all over READ_ALL]"""
        records = self._repos['OrderRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_order_by_id(self, order_id: int = None) -> models.Order | None:
        """Reads one Order by its key. [mechanical standard read]"""
        try:
            return self._repos['OrderRepository'].read_one(order_id)
        except errors.OrderNotFoundError:
            return None

    def update_order(self, order_id: int = None, customer_id: int = None, order_date: Any = None, status: str = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(order_id=order_id, customer_id=customer_id, order_date=order_date, status=status)


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def create_product(self, name: str = None, price: int = None, stock_quantity: int = None) -> None:
        """Creates a new Product. [mechanical CRUD wrapper]"""
        if name is None or price is None or stock_quantity is None:
            raise ValueError('missing required field')
        self._repos['ProductRepository'].create(name=name, price=price, stock_quantity=stock_quantity)

    def delete_product(self, product_id: int = None) -> None:
        """Deletes an existing Product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].delete(product_id=product_id)

    def productsearch(self, query: str = None, min_price: str = None, max_price: str = None) -> list[models.Product]:
        """Productsearch. [llm-written by server — review]"""
        if query is not None:
            results = self._repos['ProductRepository'].search_products(query, min_price, max_price)
            return results
        if min_price is not None or max_price is not None:
            results = self._repos['ProductRepository'].read_all()
            filtered = []
            for product in results:
                price = product.price if product.price is not None else None
                if min_price is not None and price is not None and (price < float(min_price)):
                    continue
                if max_price is not None and price is not None and (price > float(max_price)):
                    continue
                filtered.append(product)
            return filtered
        return self._repos['ProductRepository'].read_all()

    def read_all_products(self) -> list[models.Product]:
        """Lists every Product. [composes ProductRepository.read_all over READ_ALL]"""
        records = self._repos['ProductRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_product_by_id(self, product_id: int = None) -> models.Product | None:
        """Reads one Product by its key. [mechanical standard read]"""
        try:
            return self._repos['ProductRepository'].read_one(product_id)
        except errors.ProductNotFoundError:
            return None

    def search_products(self, query: str = None, min_price: float = None, max_price: float = None) -> list[models.Product]:
        """Searches for products based on name or other filters, returning a list of matching products. [delegates to ProductRepository.search_products]"""
        return self._repos['ProductRepository'].search_products(query, min_price, max_price)

    def update_product(self, product_id: int = None, name: str = None, price: int = None, stock_quantity: int = None) -> None:
        """Updates an existing Product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].update(product_id=product_id, name=name, price=price, stock_quantity=stock_quantity)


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


for _name in ['cancel_order', 'cancel_order']:
    if hasattr(OrderService, _name):
        setattr(OrderService, _name, _atomic(getattr(OrderService, _name)))
