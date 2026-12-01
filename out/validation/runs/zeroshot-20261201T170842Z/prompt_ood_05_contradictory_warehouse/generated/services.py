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
        result = []
        parcels = self._repos['ParcelRepository'].read_all(status=status)
        for parcel in parcels:
            result.append({'id': parcel.id, 'tracking_code': parcel.tracking_code, 'weight_kg': float(parcel.weight_kg), 'destination_zone': parcel.destination_zone, 'status': parcel.status})
        return result

    def mark_delivered(self, tracking_code: str = None) -> None:
        """Transition a parcel from in_transit to delivered status. Ensures the parcel is currently in in_transit state and cannot transition delivered parcels back. [llm-written by server — review]"""
        parcel = self._repos['ParcelRepository'].read_all(tracking_code=tracking_code)
        if not parcel:
            raise errors.ParcelNotFoundError(f'Parcel with tracking code {tracking_code} not found')
        if len(parcel) > 1:
            raise errors.ParcelStatusTransitionError(f'Multiple parcels found with tracking code {tracking_code}')
        if parcel[0].status == 'delivered':
            raise errors.ParcelStatusTransitionError(f'Cannot transition delivered parcel to delivered')
        if parcel[0].status != 'in_transit':
            raise errors.ParcelStatusTransitionError(f'Parcel with tracking code {tracking_code} is not in in_transit state')
        self._repos['ParcelRepository'].update(tracking_code=tracking_code, status='delivered')

    def move_to_transit(self, tracking_code: str = None) -> None:
        """Transition a parcel from received to in_transit status. Ensures the parcel is currently in received state and cannot transition delivered parcels. [llm-written by server — review]"""
        parcel = self._repos['ParcelRepository'].read_all(tracking_code=tracking_code)
        if not parcel:
            raise errors.ParcelNotFoundError(f'Parcel with tracking code {tracking_code} not found')
        if len(parcel) > 1:
            raise errors.ParcelStatusTransitionError(f'Multiple parcels found with tracking code {tracking_code}')
        if parcel[0].status == 'delivered':
            raise errors.ParcelStatusTransitionError(f'Cannot transition delivered parcel to in_transit')
        if parcel[0].status == 'received':
            self._repos['ParcelRepository'].update(tracking_code=tracking_code, status='in_transit')
        else:
            raise errors.ParcelStatusTransitionError(f'Parcel with tracking code {tracking_code} is not in received state')

    def read_parcel_by_id(self, id: int = None) -> models.Parcel | None:
        """Reads one Parcel by its key. [mechanical standard read]"""
        try:
            return self._repos['ParcelRepository'].read_one(id)
        except errors.ParcelNotFoundError:
            return None

    def receive_parcel(self, tracking_code: str = None) -> None:
        """Mark a parcel as received by tracking code. Validates that the parcel does not already exist in received state and that the weight is strictly positive. [llm-written by server — review]"""
        parcel = self._repos['ParcelRepository'].read_all(tracking_code=tracking_code)
        if not parcel:
            raise errors.ParcelNotFoundError(f'Parcel with tracking code {tracking_code} not found')
        if len(parcel) > 1:
            raise errors.ParcelNotFoundError(f'Multiple parcels found with tracking code {tracking_code}')
        if parcel[0].status == 'received':
            raise errors.ParcelStatusTransitionError(f'Parcel with tracking code {tracking_code} is already received')
        if parcel[0].status == 'delivered':
            raise errors.ParcelStatusTransitionError(f'Cannot transition delivered parcel to received')
        if parcel[0].weight_kg is None or parcel[0].weight_kg <= 0:
            raise errors.InvalidWeightError(f'Weight must be strictly positive; got {parcel[0].weight_kg}')
        self._repos['ParcelRepository'].update(tracking_code=tracking_code, status='received')

    def update_parcel(self, id: int = None, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Updates an existing Parcel. [mechanical CRUD wrapper]"""
        self._repos['ParcelRepository'].update(id=id, tracking_code=tracking_code, weight_kg=weight_kg, destination_zone=destination_zone, status=status)
