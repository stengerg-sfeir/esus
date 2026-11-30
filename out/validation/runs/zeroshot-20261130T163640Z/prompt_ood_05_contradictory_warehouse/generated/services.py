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



class ParcelService:

    def __init__(self, repos):
        self._repos = repos


    def create_parcel(self, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Creates a new Parcel. [mechanical CRUD wrapper]"""
        if weight_kg is None or destination_zone is None or status is None:
            raise ValueError('missing required field')
        self._repos['ParcelRepository'].create(weight_kg=weight_kg, destination_zone=destination_zone, status=status)

    def delete_parcel(self, id: int = None) -> None:
        """Deletes an existing Parcel. [mechanical CRUD wrapper]"""
        self._repos['ParcelRepository'].delete(id=id)

    def list_parcel_by_status(self, status: str = None) -> list[dict]:
        """List all parcels with a given status (received, in_transit, delivered). [delegates the list filter to read_all]"""
        return self._repos['ParcelRepository'].read_all(status=status)

    def read_parcel_by_id(self, id: int = None) -> models.Parcel | None:
        """Reads one Parcel by its key. [mechanical standard read]"""
        try:
            return self._repos['ParcelRepository'].read_one(id)
        except errors.ParcelNotFoundError:
            return None

    def update_parcel(self, id: int = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Updates an existing Parcel. [mechanical CRUD wrapper]"""
        self._repos['ParcelRepository'].update(id=id, weight_kg=weight_kg, destination_zone=destination_zone, status=status)
