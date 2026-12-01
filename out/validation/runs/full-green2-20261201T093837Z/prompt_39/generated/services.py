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


    def create_order(self, user_id: int = None, order_date: Any = None, total_amount: int = None, status: str = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if user_id is None or order_date is None or total_amount is None or status is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(user_id=user_id, order_date=order_date, total_amount=total_amount, status=status)

    def delete_order(self, order_id: int = None) -> None:
        """Deletes an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].delete(order_id=order_id)

    def get_user_orders(self, user_id: int = None) -> list[models.Order]:
        """Retrieves all orders for a specific user, filtered by user_id. [delegates the list filter to read_all]"""
        return self._repos['OrderRepository'].read_all(user_id=user_id)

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

    def update_order(self, order_id: int = None, user_id: int = None, order_date: Any = None, total_amount: int = None, status: str = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(order_id=order_id, user_id=user_id, order_date=order_date, total_amount=total_amount, status=status)


class ProductService:

    def __init__(self, repos):
        self._repos = repos


    def create_product(self, name: str = None, price: float = None, description: str = None, created_at: datetime.datetime = None) -> models.Product:
        """Creates a new product with the specified name, price, and description. Requires admin privileges. [mechanical CRUD wrapper]"""
        if name is None or price is None or created_at is None:
            raise ValueError('missing required field')
        return self._repos['ProductRepository'].create(name=name, price=price, description=description, created_at=created_at)

    def delete_product(self, product_id: int = None) -> None:
        """Deletes an existing Product. [mechanical CRUD wrapper]"""
        self._repos['ProductRepository'].delete(product_id=product_id)

    def get_product(self, product_id: int = None) -> models.Product:
        """Retrieves a product by its product_id. [llm-written by server — review]"""
        try:
            return self._repos['ProductRepository'].read_one(product_id)
        except errors.ProductNotFoundError:
            return None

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

    def update_product(self, product_id: int = None, name: str = None, price: float = None, description: str = None) -> models.Product:
        """Updates an existing product's name, price, or description. Requires admin privileges. [mechanical CRUD wrapper]"""
        return self._repos['ProductRepository'].update(product_id=product_id, name=name, price=price, description=description)


class UserService:

    def __init__(self, repos):
        self._repos = repos


    def create_user(self, email: str = None, password_hash: str = None, is_admin: bool = None, created_at: datetime.datetime = None) -> models.User:
        """Creates a new user with the specified email and password hash. Requires admin privileges. [mechanical CRUD wrapper]"""
        if email is None or password_hash is None or is_admin is None or created_at is None:
            raise ValueError('missing required field')
        return self._repos['UserRepository'].create(email=email, password_hash=password_hash, is_admin=is_admin, created_at=created_at)

    def delete_user(self, user_id: int = None) -> None:
        """Deletes an existing User. [mechanical CRUD wrapper]"""
        self._repos['UserRepository'].delete(user_id=user_id)

    def get_user(self, user_id: int = None) -> models.User:
        """Retrieves a user by their user_id. [llm-written by server — review]"""
        try:
            return self._repos['UserRepository'].read_one(user_id)
        except errors.UserNotFoundError:
            return None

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
        """Reads one User by its key. [mechanical standard read]"""
        try:
            return self._repos['UserRepository'].read_one(user_id)
        except errors.UserNotFoundError:
            return None

    def update_user(self, user_id: int = None, email: str = None, password_hash: str = None) -> models.User:
        """Updates a user's email or password hash. Requires admin privileges. [mechanical CRUD wrapper]"""
        return self._repos['UserRepository'].update(user_id=user_id, email=email, password_hash=password_hash)
