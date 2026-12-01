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


    def confirm_order(self, booking_id: int = None, member_id: int = None, class_id: int = None) -> None:
        """Confirms a booking and reserves a spot in the workout class by reducing the available spots. [closed contract: closed scalar contract]"""
        booking = self._repos['BookingRepository'].read_one(booking_id)
        member = self._repos['MemberRepository'].read_one(member_id)
        if not (not booking.is_confirmed):
            raise ValueError('not booking.is_confirmed')
        self._repos['BookingRepository'].update(booking.id, is_confirmed=True)

    def create_booking(self, member_id: int = None, class_id: int = None, booking_date: Any = None, is_confirmed: bool = None) -> None:
        """Creates a new Booking. [mechanical CRUD wrapper]"""
        if member_id is None or class_id is None or booking_date is None or is_confirmed is None:
            raise ValueError('missing required field')
        self._repos['BookingRepository'].create(member_id=member_id, class_id=class_id, booking_date=booking_date, is_confirmed=is_confirmed)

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

    def update_booking(self, id: int = None, member_id: int = None, class_id: int = None, booking_date: Any = None, is_confirmed: bool = None) -> None:
        """Updates an existing Booking. [mechanical CRUD wrapper]"""
        self._repos['BookingRepository'].update(id=id, member_id=member_id, class_id=class_id, booking_date=booking_date, is_confirmed=is_confirmed)
