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



class SaleService:

    def __init__(self, repos):
        self._repos = repos


    def create_sale(self, product_id: int = None, quantity: int = None, sale_timestamp: Any = None) -> None:
        """Creates a new Sale. [mechanical CRUD wrapper]"""
        if product_id is None or quantity is None or sale_timestamp is None:
            raise ValueError('missing required field')
        self._repos['SaleRepository'].create(product_id=product_id, quantity=quantity, sale_timestamp=sale_timestamp)

    def delete_sale(self, id: int = None) -> None:
        """Deletes an existing Sale. [mechanical CRUD wrapper]"""
        self._repos['SaleRepository'].delete(id=id)

    def read_all_sales(self) -> list[models.Sale]:
        """Lists every Sale. [composes SaleRepository.read_all over READ_ALL]"""
        records = self._repos['SaleRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_sale_by_id(self, id: int = None) -> models.Sale | None:
        """Reads one Sale by its key. [mechanical standard read]"""
        return self._repos['SaleRepository'].read_one(id)

    def update_sale(self, id: int = None, product_id: int = None, quantity: int = None, sale_timestamp: Any = None) -> None:
        """Updates an existing Sale. [mechanical CRUD wrapper]"""
        self._repos['SaleRepository'].update(id=id, product_id=product_id, quantity=quantity, sale_timestamp=sale_timestamp)
