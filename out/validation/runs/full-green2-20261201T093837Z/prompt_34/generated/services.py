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


    def create_order_with_lines(self, order_data: OrderCreateRequest = None, status: str = None) -> models.Order:
        """Creates an order and all its order lines atomically. If any order line is invalid, the entire transaction fails and neither the order nor any order lines are persisted. [llm-written by server — review]"""
        order_lines = order_data.order_lines if order_data else []
        if not order_lines:
            raise ValueError('Order must have at least one line')
        for line in order_lines:
            if not line.product_id or not line.quantity or (not line.unit_price):
                raise ValueError('All order line fields (product_id, quantity, unit_price) are required')
            if line.quantity <= 0:
                raise ValueError('Quantity must be positive')
            if line.unit_price <= 0:
                raise ValueError('Unit price must be positive')
            if line.is_valid is not None and (not isinstance(line.is_valid, bool)):
                raise ValueError('is_valid must be a boolean value')
            try:
                self._repos['OrderLineRepository'].read_one(order_line_id=line.order_line_id)
            except errors.OrderLineNotFoundError:
                raise errors.OrderLineNotFoundError(f'Order line with id {line.order_line_id} does not exist')
        created_order = self._repos['OrderRepository'].create(status=status or 'pending')
        for line in order_lines:
            line_data = {'order_id': created_order.order_id, 'product_id': line.product_id, 'quantity': line.quantity, 'unit_price': line.unit_price, 'total_price': line.quantity * line.unit_price, 'is_valid': line.is_valid}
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

    def update_order(self, order_id: int = None, created_at: Any = None, updated_at: Any = None, status: str = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(order_id=order_id, created_at=created_at, updated_at=updated_at, status=status)
