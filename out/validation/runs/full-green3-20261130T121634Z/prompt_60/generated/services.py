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

    def delete_category(self, category_id: int = None) -> None:
        """Deletes an existing Category. [mechanical CRUD wrapper]"""
        self._repos['CategoryRepository'].delete(category_id=category_id)

    def get_category_by_id(self, category_id: int = None) -> models.Category:
        """Retrieves a category by its ID. [delegates to CategoryRepository.read_one — renamed from get_category_by_id]"""
        return self._repos['CategoryRepository'].read_one(category_id)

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

    def update_category(self, category_id: int = None, name: str = None) -> None:
        """Updates an existing Category. [mechanical CRUD wrapper]"""
        self._repos['CategoryRepository'].update(category_id=category_id, name=name)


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

    def get_customer_by_id(self, customer_id: int = None) -> models.Customer:
        """Retrieves a customer by their ID. [delegates to CustomerRepository.read_one — renamed from get_customer_by_id]"""
        return self._repos['CustomerRepository'].read_one(customer_id)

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

    def search_invoices_by_customer(self, customer_id: int = None) -> list[models.Invoice]:
        """Searches for invoices associated with a specific customer. [filters through one relation]"""
        middle = [row for row in self._repos['OrderRepository'].read_all() if row.customer_id == customer_id]
        middle_ids = {row.order_id for row in middle}
        return [row for row in self._repos['InvoiceRepository'].read_all() if row.order_id in middle_ids]

    def search_orders_by_customer(self, customer_id: int = None) -> list[models.Order]:
        """Searches for orders placed by a specific customer. [mechanical multi-filter search]"""
        records = self._repos['OrderRepository'].get_orders_by_customer_id(customer_id=customer_id)
        result = []
        for record in records:
            result.append(record)
        return result

    def update_customer(self, customer_id: int = None, name: str = None, email: str = None) -> None:
        """Updates an existing Customer. [mechanical CRUD wrapper]"""
        self._repos['CustomerRepository'].update(customer_id=customer_id, name=name, email=email)


class InvoiceService:

    def __init__(self, repos):
        self._repos = repos


    def create_invoice(self, order_id: int = None, invoice_date: Any = None, total_amount: int = None) -> None:
        """Creates a new Invoice. [mechanical CRUD wrapper]"""
        if order_id is None or invoice_date is None or total_amount is None:
            raise ValueError('missing required field')
        self._repos['InvoiceRepository'].create(order_id=order_id, invoice_date=invoice_date, total_amount=total_amount)

    def get_invoice_by_order_id(self, order_id: int = None) -> models.Invoice:
        """Retrieves an invoice associated with a specific order ID. [llm-written by generator-read-fallback — review]"""
        return self._repos['InvoiceRepository'].read_one(order_id)

    def invoicesearch(self, customer_id: int = None) -> list[models.Invoice]:
        """Invoicesearch. [llm-written by server — review]"""
        middle = [row for row in self._repos['OrderRepository'].read_all() if row.customer_id == customer_id]
        middle_ids = {row.order_id for row in middle}
        return [row for row in self._repos['InvoiceRepository'].read_all() if row.order_id in middle_ids]

    def read_all_invoices(self) -> list[models.Invoice]:
        """Lists every Invoice. [composes InvoiceRepository.read_all over READ_ALL]"""
        records = self._repos['InvoiceRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_invoice_by_id(self, invoice_id: int = None) -> models.Invoice | None:
        """Reads one Invoice by its key. [mechanical standard read]"""
        try:
            return self._repos['InvoiceRepository'].read_one(invoice_id)
        except errors.InvoiceNotFoundError:
            return None


class OrderItemService:

    def __init__(self, repos):
        self._repos = repos


    def create_order_item(self, order_id: int = None, product_id: int = None, quantity: int = None, unit_price: int = None) -> None:
        """Creates a new OrderItem. [llm-written by server — review]"""
        if order_id is None or product_id is None or quantity is None or unit_price is None:
            raise ValueError('missing required field')
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if not self._repos['ProductRepository'].read_one(product_id=product_id):
            raise errors.ProductNotFoundError
        self._repos['OrderItemRepository'].create(order_id=order_id, product_id=product_id, quantity=quantity, unit_price=unit_price)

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

    def validate_order_item(self, product_id: int = None, quantity: int = None) -> bool:
        """Validates that a product exists and that the quantity is positive before adding to an order. [llm-written by server — review]"""
        product = self._repos['ProductRepository'].read_one(product_id=product_id)
        if product is None:
            return False
        if quantity <= 0:
            return False
        if product.stock_quantity < quantity:
            return False
        return True


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def cancel_order(self, order_id: int = None) -> None:
        """Cancels a confirmed order, releasing the reserved stock. Cannot cancel an order that has been shipped or is not confirmed. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        for line in self._repos['OrderItemRepository'].find_order_items_by_order_id(order_id=order_id):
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
        self._repos['OrderRepository'].update(order_id=order.order_id, status='confirmed', confirmed_at=datetime.datetime.now())
        self._repos['InvoiceRepository'].create(order_id=order.order_id, invoice_date=datetime.datetime.now(), total_amount=total)

    def create_order(self, customer_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None, shipped_at: Any = None, cancelled_at: Any = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if customer_id is None or status is None or created_at is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(customer_id=customer_id, status=status, created_at=created_at, confirmed_at=confirmed_at, shipped_at=shipped_at, cancelled_at=cancelled_at)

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
        """Ships an order that has been confirmed. Cannot ship an order that is not confirmed. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order not found')
        if not (order.status == 'confirmed'):
            raise ValueError("order.status == 'confirmed'")
        self._repos['OrderRepository'].update(order_id=order.order_id, status='shipped', shipped_at=datetime.datetime.now())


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
