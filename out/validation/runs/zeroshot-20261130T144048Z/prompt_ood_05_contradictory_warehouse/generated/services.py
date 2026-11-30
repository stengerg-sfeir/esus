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


    def create_parcel(self, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Creates a new Parcel. [mechanical CRUD wrapper]"""
        if tracking_code is None or weight_kg is None or destination_zone is None or status is None:
            raise ValueError('missing required field')
        self._repos['ParcelRepository'].create(tracking_code=tracking_code, weight_kg=weight_kg, destination_zone=destination_zone, status=status)

    def delete_parcel(self, id: int = None) -> None:
        """Deletes an existing Parcel. [mechanical CRUD wrapper]"""
        self._repos['ParcelRepository'].delete(id=id)

    def list_by_status(self, status: str = None) -> list[dict]:
        """Retrieve all parcels filtered by a given status (received, in_transit, delivered). [llm-written by server — review]"""
        result = self._repos['ParcelRepository'].read_all(status=status)
        return [vars(parcel) for parcel in result]

    def mark_delivered(self, tracking_code: str = None) -> None:
        """Transition a parcel from in_transit to delivered status. Ensures the parcel is currently in in_transit state and cannot transition delivered parcels back. [llm-written by server — review]"""
        parcel = self._repos['ParcelRepository'].read_one(id=tracking_code)
        if not parcel:
            raise errors.ParcelNotFoundError('Parcel not found')
        if parcel.status != 'in_transit':
            raise errors.ParcelStatusTransitionError("Parcel must be in 'in_transit' state to be delivered")
        if parcel.status == 'delivered':
            raise errors.ParcelStatusTransitionError('Delivered parcels cannot transition back')
        self._repos['ParcelRepository'].update(id=parcel.id, status='delivered')

    def move_to_transit(self, tracking_code: str = None) -> None:
        """Transition a parcel from received to in_transit status. Ensures the parcel is currently in received state and cannot transition delivered parcels. [llm-written by server — review]"""
        parcel = self._repos['ParcelRepository'].read_one(id=tracking_code)
        if not parcel:
            raise errors.ParcelNotFoundError('Parcel not found')
        if parcel.status != 'received':
            raise errors.ParcelStatusTransitionError("Parcel must be in 'received' state to move to transit")
        if parcel.status == 'delivered':
            raise errors.ParcelStatusTransitionError('Delivered parcels cannot transition back')
        self._repos['ParcelRepository'].update(id=tracking_code, status='in_transit')

    def read_parcel_by_id(self, id: int = None) -> models.Parcel | None:
        """Reads one Parcel by its key. [mechanical standard read]"""
        try:
            return self._repos['ParcelRepository'].read_one(id)
        except errors.ParcelNotFoundError:
            return None

    def receive_parcel(self, tracking_code: str = None) -> None:
        """Mark a parcel as received by tracking code. Validates that the parcel does not already exist in received state and that the weight is strictly positive. [pattern STATE_TRANSITION_GUARD: no mechanical reading]"""
        raise NotImplementedError(
            "ParcelService.receive_parcel: pattern STATE_TRANSITION_GUARD: no mechanical reading")

    def update_parcel(self, id: int = None, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Updates an existing Parcel. [mechanical CRUD wrapper]"""
        self._repos['ParcelRepository'].update(id=id, tracking_code=tracking_code, weight_kg=weight_kg, destination_zone=destination_zone, status=status)
