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



class BookingService:

    def __init__(self, repos):
        self._repos = repos


    def create_booking(self, room_id: int = None, guest_id: int = None, check_in_date: Any = None, check_out_date: Any = None, status: str = None) -> None:
        """Creates a new Booking. [mechanical CRUD wrapper]"""
        if room_id is None or guest_id is None or check_in_date is None or check_out_date is None or status is None:
            raise ValueError('missing required field')
        self._repos['BookingRepository'].create(room_id=room_id, guest_id=guest_id, check_in_date=check_in_date, check_out_date=check_out_date, status=status)

    def delete_booking(self, id: int = None) -> None:
        """Deletes an existing Booking. [mechanical CRUD wrapper]"""
        self._repos['BookingRepository'].delete(id=id)

    def read_all_bookings(self) -> list[models.Booking]:
        """Lists every Booking. [composes BookingRepository.read_all over READ_ALL]"""
        records = self._repos['BookingRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_booking_by_id(self, id: int = None) -> models.Booking | None:
        """Reads one Booking by its key. [mechanical standard read]"""
        try:
            return self._repos['BookingRepository'].read_one(id)
        except errors.BookingNotFoundError:
            return None

    def update_booking(self, id: int = None, room_id: int = None, guest_id: int = None, check_in_date: Any = None, check_out_date: Any = None, status: str = None) -> None:
        """Updates an existing Booking. [mechanical CRUD wrapper]"""
        self._repos['BookingRepository'].update(id=id, room_id=room_id, guest_id=guest_id, check_in_date=check_in_date, check_out_date=check_out_date, status=status)

    def validate_booking(self, room_id: int = None, guest_id: int = None, check_in_date: datetime.datetime = None, check_out_date: datetime.datetime = None) -> bool:
        """Validates whether a booking can be created for the specified room and guest during the given date range, checking for conflicts with existing bookings. [llm-written by server — review]"""
        if check_in_date is None or check_out_date is None:
            return False
        check_in_date = _as_date(check_in_date)
        check_out_date = _as_date(check_out_date)
        if check_in_date >= check_out_date:
            return False
        try:
            bookings = self._repos['BookingRepository'].read_all(room_id=room_id, guest_id=guest_id, check_in_date=check_in_date, check_out_date=check_out_date)
        except errors.BookingNotFoundError:
            return True
        for booking in bookings:
            if booking.check_in_date is not None and booking.check_out_date is not None:
                if check_in_date < booking.check_out_date and check_out_date > booking.check_in_date:
                    return False
        return True
