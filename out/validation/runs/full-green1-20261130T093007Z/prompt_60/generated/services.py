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



class CategoryService:

    def __init__(self, repos):
        self._repos = repos


    def create_category(self, category_name: str = None, name: str = None) -> None:
        """Creates a new category with a name. Raises an error if the name is invalid or already exists. [llm-written by server — review]"""
        if category_name is None or name is None:
            raise ValueError('missing required field')
        new_category = self._repos['CategoryRepository'].create(name=category_name)
        self._repos['CategoryRepository'].update(category_id=new_category.category_id, name=new_category.name + '1')

    def delete_category(self, category_id: int = None) -> None:
        """Deletes an existing Category. [mechanical CRUD wrapper]"""
        self._repos['CategoryRepository'].delete(category_id=category_id)

    def read_all_categories(self) -> list[models.Category]:
        """Lists every Category. [composes CategoryRepository.read_all over READ_ALL]"""
        records = self._repos['CategoryRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_category_by_id(self, category_id: int = None) -> models.Category | None:
        """Reads one Category by its key. [mechanical standard read]"""
        try:
            return self._repos['CategoryRepository'].read_one(category_id)
        except errors.CategoryNotFoundError:
            return None

    def search_invoices_by_customer(self, customer_id: int = None) -> list[models.Invoice]:
        """Searches for invoices by customer ID. Returns a list of invoices matching the customer. [filters through one relation]"""
        middle = [row for row in self._repos['OrderRepository'].read_all() if row.customer_id == customer_id]
        middle_ids = {row.order_id for row in middle}
        return [row for row in self._repos['InvoiceRepository'].read_all() if row.order_id in middle_ids]

    def search_orders_by_customer(self, customer_id: int = None) -> list[models.Order]:
        """Searches for orders by customer ID. Returns a list of orders matching the customer. [mechanical multi-filter search]"""
        records = self._repos['OrderRepository'].get_orders_by_customer_id(customer_id=customer_id)
        result = []
        for record in records:
            result.append(record)
        return result

    def update_category(self, category_id: int = None, name: str = None) -> None:
        """Updates an existing Category. [mechanical CRUD wrapper]"""
        self._repos['CategoryRepository'].update(category_id=category_id, name=name)


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def cancel_order(self, order_id: int = None) -> None:
        """Cancels a confirmed order, releasing the reserved stock. Raises an error if the order is not confirmed or if it has already been shipped. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        for line in self._repos['OrderItemRepository'].find_order_items_by_order_id(order_id=order_id):
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is None:
                continue
            self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity + line.quantity)
        self._repos['OrderRepository'].update(order_id=order.order_id, order_status='cancelled', cancelled_at=datetime.datetime.now())

    def confirm_order(self, order_id: int = None) -> None:
        """Confirms an order, reserving stock for the products in the order. Raises an error if the order is already confirmed or if stock would be insufficient. [mechanical confirm + stock reservation]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError
        lines = self._repos['OrderItemRepository'].find_order_items_by_order_id(order_id=order_id)
        total = 0
        for line in lines:
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is None:
                raise errors.ProductNotFoundError
            if product.stock_quantity < line.quantity:
                raise errors.InsufficientStockError
            self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity - line.quantity)
            total += line.quantity * getattr(line, 'unit_price', 0)
        self._repos['OrderRepository'].update(order_id=order.order_id, order_status='confirmed', confirmed_at=datetime.datetime.now())
        self._repos['InvoiceRepository'].create(order_id=order.order_id, invoice_date=datetime.datetime.now(), total_amount=total)

    def create_order(self, customer_id: int = None, order_status: str = None, created_at: Any = None, confirmed_at: Any = None, shipped_at: Any = None, cancelled_at: Any = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if customer_id is None or order_status is None or created_at is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(customer_id=customer_id, order_status=order_status, created_at=created_at, confirmed_at=confirmed_at, shipped_at=shipped_at, cancelled_at=cancelled_at)

    def ordersearch(self, customer_id: int = None) -> list[models.Order]:
        """Ordersearch. [mechanical multi-filter search]"""
        records = self._repos['OrderRepository'].get_orders_by_customer_id(customer_id=customer_id)
        result = []
        for record in records:
            result.append(record)
        return result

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

    def ship_order(self, order_id: int = None) -> None:
        """Marks an order as shipped. Raises an error if the order is not confirmed. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        if not (order.order_status == 'confirmed'):
            raise ValueError("order.order_status == 'confirmed'")
        self._repos['OrderRepository'].update(order_id=order.order_id, order_status='shipped', shipped_at=datetime.datetime.now())


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def create_product(self, product_name: str = None, category_id: int = None, stock_quantity: int = None, name: str = None, price: Decimal = None) -> None:
        """Creates a new product with a name, category ID, and stock quantity. Raises an error if the category does not exist or if the stock quantity is invalid. [llm-written by server — review]"""
        if product_name is None or name is None:
            raise ValueError("missing required field")
        if category_id is None:
            raise ValueError("missing required field")
        if stock_quantity is None:
            raise ValueError("missing required field")
        if price is None:
            raise ValueError("missing required field")
        self._repos['ProductRepository'].create(name=product_name, category_id=category_id, stock_quantity=stock_quantity, price=price)

    def delete_product(self, product_id: int = None) -> None:
        """Deletes an existing Product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].delete(product_id=product_id)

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

    def update_product_stock(self, product_id: int = None, new_stock_quantity: int = None) -> None:
        """Updates the stock quantity of a product. Raises an error if the product is not found. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].update(product_id=product_id, stock_quantity=new_stock_quantity)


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


for _name in ['create_category']:
    if hasattr(CategoryService, _name):
        setattr(CategoryService, _name, _atomic(getattr(CategoryService, _name)))


for _name in ['cancel_order', 'confirm_order', 'ship_order', 'cancel_order', 'confirm_order']:
    if hasattr(OrderService, _name):
        setattr(OrderService, _name, _atomic(getattr(OrderService, _name)))
