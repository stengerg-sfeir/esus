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
        """Creates a new category with a name. No validation on name is performed beyond being non-empty. [llm-written by server — review]"""
        if category_name is None or name is None:
            raise ValueError('missing required field')
        self._repos['CategoryRepository'].create(name=name)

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

    def search_invoices(self, customer_id: int = None) -> list[dict]:
        """Searches for invoices by customer ID or invoice reference. Returns a list of matching invoices with their total amount and generation time. [llm-written by server — review]"""
        records = self._repos['InvoiceRepository'].read_all()
        result = []
        for record in records:
            if customer_id is not None and record.order_id != customer_id:
                continue
            result.append({'total_amount': float(record.total_amount) if record.total_amount is not None else 0, 'generated_at': record.generated_at.isoformat() if record.generated_at is not None else None})
        return result

    def search_orders(self, customer_id: int = None) -> list[dict]:
        """Searches for orders by customer ID or order reference. Returns a list of matching orders with their status and total amount. [delegates the list filter to read_all]"""
        return self._repos['OrderRepository'].read_all(customer_id=customer_id)

    def update_customer(self, customer_id: int = None, name: str = None, email: str = None) -> None:
        """Updates an existing Customer. [mechanical CRUD wrapper]"""
        self._repos['CustomerRepository'].update(customer_id=customer_id, name=name, email=email)


class InvoiceService:

    def __init__(self, repos):
        self._repos = repos


    def create_invoice(self, order_id: int = None, total_amount: int = None, generated_at: Any = None) -> None:
        """Creates a new Invoice. [mechanical CRUD wrapper]"""
        if order_id is None or total_amount is None or generated_at is None:
            raise ValueError('missing required field')
        self._repos['InvoiceRepository'].create(order_id=order_id, total_amount=total_amount, generated_at=generated_at)

    def generate_invoice(self, order_id: int = None) -> Dict[str, Any]:
        """Generates an invoice when an order is confirmed. The invoice is created with the order's total amount and generation timestamp. [AGGREGATE_BY_FK_AND_DATE via extraction plan]"""
        records = self._repos['InvoiceRepository'].read_all()
        total = 0
        by_key = {}
        for record in records:
            if order_id is not None and record.order_id != order_id:
                continue
            value = record.total_amount or 0
            total += value
            key = record.order_id
            by_key[key] = by_key.get(key, 0) + value
        return {'total_spending': total, 'category_spending': by_key}

    def invoicesearch(self, customer_id: int = None) -> list[models.Invoice]:
        """Invoicesearch. [llm-written by server — review]"""
        records = self._repos['InvoiceRepository'].read_all()
        result = []
        for record in records:
            if customer_id is not None and record.order_id != customer_id:
                continue
            result.append(record)
        return result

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


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def cancel_order(self, order_id: int = None) -> None:
        """Cancels a confirmed order, releasing the reserved stock. The order status is updated to cancelled. If the order is not confirmed or already cancelled, an error is raised. [mechanical state transition]"""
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
        """Confirms an order, which reserves the stock for the products in the order. If the order is already confirmed or would result in insufficient stock, an error is raised. [mechanical confirm + stock reservation]"""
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

    def orderconfirm(self, order_id: int = None) -> None:
        """Orderconfirm. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise errors.OrderNotFoundError
        if order.status != 'pending':
            raise errors.OrderAlreadyConfirmedError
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
        """Ships an order. The order status is updated to shipped. The order must be confirmed to be shipped. [closed contract: closed scalar contract]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if not (order.status == 'confirmed'):
            raise ValueError("order.status == 'confirmed'")
        self._repos['OrderRepository'].update(order.order_id, status='shipped')


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def create_product(self, product_name: str = None, category_id: int = None, stock_quantity: int = None, name: str = None, price: Decimal = None) -> None:
        """Creates a new product with a name, category ID, and stock quantity. Validates that the category exists and that the stock quantity is positive. [pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading]"""
        raise NotImplementedError(
            "ProductService.create_product: pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading")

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
        """Updates the stock quantity of a product. The new stock quantity must be non-negative. [mechanical CRUD wrapper]"""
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


for _name in ['cancel_order', 'confirm_order', 'cancel_order', 'confirm_order']:
    if hasattr(OrderService, _name):
        setattr(OrderService, _name, _atomic(getattr(OrderService, _name)))
