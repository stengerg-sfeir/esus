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


    def add_category(self, name: str = None) -> None:
        """Adds a new category to the system. [mechanical CRUD wrapper]"""
        if name is None:
            raise ValueError('missing required field')
        self._repos['CategoryRepository'].create(name=name)

    def get_category_by_id(self, category_id: int = None) -> models.Category:
        """Retrieves a category by its ID. [delegates to CategoryRepository.read_one — renamed from get_category_by_id]"""
        return self._repos['CategoryRepository'].read_one(category_id)


class CustomerService:

    def __init__(self, repos):
        self._repos = repos


    def create_customer(self, name: str = None, email: str = None) -> None:
        """Creates a new Customer. [mechanical CRUD wrapper]"""
        if name is None or email is None:
            raise ValueError('missing required field')
        self._repos['CustomerRepository'].create(name=name, email=email)

    def delete_customer(self, customer_id: int = None) -> None:
        """Deletes an existing Customer. [mechanical CRUD wrapper]"""
        self._repos['CustomerRepository'].delete(customer_id=customer_id)

    def get_customer_invoices(self, customer_id: int = None) -> list[models.Invoice]:
        """Returns all invoices generated for a customer. [filters through one relation]"""
        middle = [row for row in self._repos['OrderRepository'].read_all() if row.customer_id == customer_id]
        middle_ids = {row.order_id for row in middle}
        return [row for row in self._repos['InvoiceRepository'].read_all() if row.order_id in middle_ids]

    def get_customer_orders(self, customer_id: int = None) -> list[models.Order]:
        """Returns all orders placed by a customer. [llm-written by server — review]"""
        records = self._repos['OrderRepository'].get_orders_by_customer_id(customer_id=customer_id)
        return records

    def read_all_customers(self) -> list[models.Customer]:
        """Lists every Customer. [composes CustomerRepository.read_all over READ_ALL]"""
        records = self._repos['CustomerRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_customer_by_id(self, customer_id: int = None) -> models.Customer | None:
        """Reads one Customer by its key. [mechanical standard read]"""
        try:
            return self._repos['CustomerRepository'].read_one(customer_id)
        except errors.CustomerNotFoundError:
            return None

    def update_customer(self, customer_id: int = None, name: str = None, email: str = None) -> None:
        """Updates an existing Customer. [mechanical CRUD wrapper]"""
        self._repos['CustomerRepository'].update(customer_id=customer_id, name=name, email=email)


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def cancel_order(self, order_id: int = None) -> None:
        """Cancels a confirmed order, releasing the reserved stock. Cannot cancel an order that has been shipped or is not confirmed. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        for line in self._repos['OrderItemRepository'].get_order_items_by_order_id(order_id=order_id):
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is None:
                continue
            self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity + line.quantity)
        self._repos['OrderRepository'].update(order_id=order.order_id, status='cancelled', cancelled_at=datetime.datetime.now())

    def confirm_order(self, order_id: int = None) -> None:
        """Confirms an order, reserving stock for the products in the order. An invoice is created at this point. [mechanical confirm + stock reservation]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError
        lines = self._repos['OrderItemRepository'].get_order_items_by_order_id(order_id=order_id)
        total = 0
        for line in lines:
            product = self._repos['ProductRepository'].read_one(product_id=line.product_id)
            if product is None:
                raise errors.ProductNotFoundError
            if product.stock_quantity < line.quantity:
                raise errors.InsufficientStockError
            self._repos['ProductRepository'].update(product_id=product.product_id, stock_quantity=product.stock_quantity - line.quantity)
            total += line.quantity * getattr(line, 'unit_price', 0)
        self._repos['OrderRepository'].update(order_id=order.order_id, status='confirmed', confirmed_at=datetime.datetime.now())
        self._repos['InvoiceRepository'].create(order_id=order.order_id, total_amount=total, generated_at=datetime.datetime.now())

    def create_order(self, customer_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None, shipped_at: Any = None, cancelled_at: Any = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if customer_id is None or status is None or created_at is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(customer_id=customer_id, status=status, created_at=created_at, confirmed_at=confirmed_at, shipped_at=shipped_at, cancelled_at=cancelled_at)

    def delete_order(self, order_id: int = None) -> None:
        """Deletes an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].delete(order_id=order_id)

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
        """Ships an order that has been confirmed. Cannot ship an order that is not confirmed. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        if not (order.status == 'confirmed'):
            raise ValueError("order.status == 'confirmed'")
        self._repos['OrderRepository'].update(order_id=order.order_id, status='shipped', shipped_at=datetime.datetime.now())

    def update_order(self, order_id: int = None, customer_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None, shipped_at: Any = None, cancelled_at: Any = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(order_id=order_id, customer_id=customer_id, status=status, created_at=created_at, confirmed_at=confirmed_at, shipped_at=shipped_at, cancelled_at=cancelled_at)


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def add_product(self, name: str = None, category_id: int = None, stock_quantity: int = None, price: float = None) -> None:
        """Adds a new product to the system with a specified name, category, and stock quantity. [mechanical CRUD wrapper]"""
        if name is None or category_id is None or stock_quantity is None or price is None:
            raise ValueError('missing required field')
        self._repos['ProductRepository'].create(name=name, category_id=category_id, stock_quantity=stock_quantity, price=price)

    def delete_product(self, product_id: int = None) -> None:
        """Deletes an existing Product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].delete(product_id=product_id)

    def get_product_by_id(self, product_id: int = None) -> models.Product:
        """Retrieves a product by its ID. [delegates to ProductRepository.read_one — renamed from get_product_by_id]"""
        return self._repos['ProductRepository'].read_one(product_id)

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

    def update_product_stock(self, product_id: int = None, new_stock_quantity: int = None) -> None:
        """Updates the stock quantity of an existing product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].update(product_id=product_id, stock_quantity=new_stock_quantity)


class SearchService:

    def __init__(self, repos):
        self._repos = repos


    def search_invoices(self, customer_id: int = None, generated_after: datetime.datetime = None, generated_before: datetime.datetime = None) -> list[models.Invoice]:
        """Searches for invoices by customer ID, invoice date, or order ID. [llm-written by server — review]"""
        records = self._repos['InvoiceRepository'].read_all()
        result = []
        for record in records:
            if customer_id is not None and record.order_id is not None and (record.order_id != customer_id):
                continue
            if generated_after is not None and record.generated_at is not None and (record.generated_at < generated_after):
                continue
            if generated_before is not None and record.generated_at is not None and (record.generated_at > generated_before):
                continue
            result.append(record)
        return result

    def search_orders(self, customer_id: int = None, status: str = None, created_after: datetime.datetime = None, created_before: datetime.datetime = None) -> list[models.Order]:
        """Searches for orders by customer ID, order status, or date range. [mechanical multi-filter search]"""
        records = self._repos['OrderRepository'].read_all(customer_id=customer_id, status=status)
        result = []
        for record in records:
            if created_after is not None and getattr(record, 'created_at', None) is not None and not (getattr(record, 'created_at') >= created_after):
                continue
            if created_before is not None and getattr(record, 'created_at', None) is not None and not (getattr(record, 'created_at') <= created_before):
                continue
            result.append(record)
        return result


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


for _name in ['cancel_order', 'confirm_order', 'ship_order', 'cancel_order', 'confirm_order']:
    if hasattr(OrderService, _name):
        setattr(OrderService, _name, _atomic(getattr(OrderService, _name)))
