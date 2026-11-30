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



class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def create_order(self, user_id: int = None, order_date: Any = None, status: str = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if user_id is None or order_date is None or status is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(user_id=user_id, order_date=order_date, status=status)

    def get_user_orders(self, user_id: int = None) -> list[dict]:
        """Retrieves all orders placed by a specific user. [delegates the list filter to read_all]"""
        return self._repos['OrderRepository'].read_all(user_id=user_id)

    def orderconfirm(self, order_id: int = None) -> None:
        """Orderconfirm. [llm-written by server — review]"""
        order = self._repos['OrderRepository'].read_order_by_id(order_id)
        if order is None:
            raise errors.OrderNotFoundError(f'Order with id {order_id} not found')
        if order.status != 'pending':
            raise errors.InvalidOrderStatusError(f'Order status must be "pending" to confirm')
        order.status = 'confirmed'
        self._repos['OrderRepository'].update(order_id=order.order_id, status=order.status)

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
        """Reads one Order by its key. [delegates to OrderRepository.read_order_by_id]"""
        return self._repos['OrderRepository'].read_order_by_id(order_id)


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def create_product(self, name: str = None, price: float = None, description: str = None) -> None:
        """Creates a new product with the provided name, price, and description. Only accessible to administrators. [mechanical CRUD wrapper]"""
        if name is None or price is None:
            raise ValueError('missing required field')
        self._repos['ProductRepository'].create(name=name, price=price, description=description)

    def get_product(self, product_id: int = None) -> Dict[str, Any]:
        """Retrieves a product by its product_id. [llm-written by server — review]"""
        record = self._repos['ProductRepository'].read_product_by_id(product_id)
        if record is None:
            raise errors.ProductNotFoundError(f'Product with id {product_id} not found')
        return {field: getattr(record, field) for field in vars(record)}

    def read_all_products(self) -> list[models.Product]:
        """Lists every Product. [delegates to ProductRepository.read_all_products]"""
        return self._repos['ProductRepository'].read_all_products()

    def read_product_by_id(self, product_id: int = None) -> models.Product | None:
        """Reads one Product by its key. [delegates to ProductRepository.read_product_by_id]"""
        return self._repos['ProductRepository'].read_product_by_id(product_id)


class UserService:

    def __init__(self, repos):
        self._repos = repos


    def create_user(self, email: str = None, password_hash: str = None, is_admin: bool = None) -> None:
        """Creates a new user with the provided email and password hash. Only accessible to administrators. [mechanical CRUD wrapper]"""
        if email is None or password_hash is None or is_admin is None:
            raise ValueError('missing required field')
        self._repos['UserRepository'].create(email=email, password_hash=password_hash, is_admin=is_admin)

    def delete_user(self, user_id: int = None) -> None:
        """Deletes an existing User. [mechanical CRUD wrapper]"""
        self._repos['UserRepository'].delete(user_id=user_id)

    def get_user(self, user_id: int = None) -> Dict[str, Any]:
        """Retrieves a user by their user_id. [llm-written by server — review]"""
        record = self._repos['UserRepository'].read_user_by_id(user_id)
        if record is None:
            raise errors.UserNotFoundError(f'User with id {user_id} not found')
        return {field: getattr(record, field) for field in vars(record)}

    def read_all_users(self) -> list[models.User]:
        """Lists every User. [composes UserRepository.read_all over READ_ALL]"""
        records = self._repos['UserRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_user_by_id(self, user_id: int = None) -> models.User | None:
        """Reads one User by its key. [delegates to UserRepository.read_user_by_id]"""
        return self._repos['UserRepository'].read_user_by_id(user_id)

    def update_user(self, user_id: int = None, email: str = None, password_hash: str = None, is_admin: bool = None) -> None:
        """Updates an existing User. [mechanical CRUD wrapper]"""
        self._repos['UserRepository'].update(user_id=user_id, email=email, password_hash=password_hash, is_admin=is_admin)
