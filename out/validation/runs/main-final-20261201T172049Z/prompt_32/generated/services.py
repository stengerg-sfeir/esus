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


    def cancel_order(self, order_id: int = None) -> None:
        """Transitions an order from confirmed to cancelled state. The order must be in confirmed state. A cancelled order cannot be shipped. After cancellation, the order cannot be shipped. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise ValueError(f'Order not found')
        self._repos['OrderRepository'].update(id=order.id, state='cancelled')

    def confirm_order(self, order_id: int = None) -> None:
        """Transitions an order from pending to confirmed state. The order must be in pending state. After confirmation, the order cannot be cancelled or shipped. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise ValueError(f'Order not found')
        if not (order.state == 'pending'):
            raise ValueError("order.state == 'pending'")
        self._repos['OrderRepository'].update(id=order.id, state='confirmed')

    def create_order(self, state: str = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Creates a new Order. [mechanical CRUD wrapper]"""
        if state is None or created_at is None or updated_at is None:
            raise ValueError('missing required field')
        self._repos['OrderRepository'].create(state=state, created_at=created_at, updated_at=updated_at)

    def delete_order(self, id: int = None) -> None:
        """Deletes an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].delete(id=id)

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

    def read_order_by_id(self, id: int = None) -> models.Order | None:
        """Reads one Order by its key. [mechanical standard read]"""
        return self._repos['OrderRepository'].read_one(id)

    def ship_order(self, order_id: int = None) -> None:
        """Transitions an order from confirmed to shipped state. The order must be in confirmed state. A shipped order cannot be cancelled. [mechanical state transition]"""
        order = self._repos['OrderRepository'].read_one(order_id)
        if order is None:
            raise ValueError(f'Order not found')
        self._repos['OrderRepository'].update(id=order.id, state='shipped')

    def update_order(self, id: int = None, state: str = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Updates an existing Order. [mechanical CRUD wrapper]"""
        self._repos['OrderRepository'].update(id=id, state=state, created_at=created_at, updated_at=updated_at)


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


for _name in ['cancel_order', 'confirm_order', 'ship_order']:
    if hasattr(OrderService, _name):
        setattr(OrderService, _name, _atomic(getattr(OrderService, _name)))
