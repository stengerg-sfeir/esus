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



class OrderLineService:

    def __init__(self, repos):
        self._repos = repos


    def create_order_line(self, order_id: int = None, product_id: str = None, quantity: int = None, unit_price: int = None, total_price: int = None) -> None:
        """Creates a new OrderLine. [llm-written by server — review]"""
        order_line = self._repos['OrderLineRepository'].create(order_id=order_id, product_id=product_id, quantity=quantity, unit_price=unit_price, total_price=total_price)
        if not product_id or not quantity or (not unit_price):
            raise ValueError('All order line fields (product_id, quantity, unit_price) are required')
        if quantity <= 0:
            raise ValueError('Quantity must be positive')
        if unit_price <= 0:
            raise ValueError('Unit price must be positive')
        if total_price <= 0:
            raise ValueError('Total price must be positive')
        if total_price != quantity * unit_price:
            raise ValueError('Total price must equal quantity times unit price')

    def delete_order_line(self, order_line_id: int = None) -> None:
        """Deletes an existing OrderLine. [llm-written by server — review]"""
        self._repos['OrderLineRepository'].delete(order_line_id=order_line_id)

    def read_all_order_lines(self) -> list[models.OrderLine]:
        """Lists every OrderLine. [composes OrderLineRepository.read_all over READ_ALL]"""
        records = self._repos['OrderLineRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_order_line_by_id(self, order_line_id: int = None) -> models.OrderLine | None:
        """Reads one OrderLine by its key. [mechanical standard read]"""
        try:
            return self._repos['OrderLineRepository'].read_one(order_line_id)
        except errors.OrderLineNotFoundError:
            return None

    def update_order_line(self, order_line_id: int = None, order_id: int = None, product_id: str = None, quantity: int = None, unit_price: int = None, total_price: int = None) -> None:
        """Updates an existing OrderLine. [llm-written by server — review]"""
        order_line = self._repos['OrderLineRepository'].read_one(order_line_id)
        if not order_line:
            raise errors.OrderLineNotFoundError(f'Order line with id {order_line_id} not found')
        if quantity is not None and quantity <= 0:
            raise ValueError('Quantity must be positive')
        if unit_price is not None and unit_price <= 0:
            raise ValueError('Unit price must be positive')
        if total_price is not None and total_price <= 0:
            raise ValueError('Total price must be positive')
        updated_order_line = self._repos['OrderLineRepository'].update(order_line_id=order_line_id, order_id=order_id, product_id=product_id, quantity=quantity, unit_price=unit_price, total_price=total_price)


class OrderService:

    def __init__(self, repos):
        self._repos = repos


    def create_order_with_lines(self, order_data: OrderCreationData = None) -> models.Order:
        """Creates an order and all its order lines atomically. If any order line contains invalid data (e.g., negative quantity, invalid product ID), the entire operation fails and neither the order nor any order lines are persisted. [llm-written by server — review]"""
        order_lines = order_data.order_lines if order_data and order_data.order_lines else []
        if not order_lines:
            raise ValueError('Order must have at least one order line')
        for line in order_lines:
            if not line.product_id or not line.quantity or (not line.unit_price):
                raise ValueError('All order line fields (product_id, quantity, unit_price) are required')
            if line.quantity <= 0:
                raise ValueError('Quantity must be positive')
            if line.unit_price <= 0:
                raise ValueError('Unit price must be positive')
            try:
                self._repos['OrderLineRepository'].read_one(order_line_id=line.order_line_id)
            except errors.OrderLineNotFoundError:
                raise errors.OrderLineNotFoundError(f'Order line with id {line.order_line_id} does not exist')
        created_order = self._repos['OrderRepository'].create(created_at=datetime.datetime.now())
        for line in order_lines:
            line_data = {'order_id': created_order.order_id, 'product_id': line.product_id, 'quantity': line.quantity, 'unit_price': line.unit_price, 'total_price': line.quantity * line.unit_price}
            self._repos['OrderLineRepository'].create(**line_data)
        return created_order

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
        except errors.OrderLineNotFoundError:
            return None

    def update_order(self, order_id: int = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(order_id=order_id, created_at=created_at, updated_at=updated_at)
