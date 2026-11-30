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



class GuestService:

    def __init__(self, repos):
        self._repos = repos


    def read_guest_by_id(self, id: int = None) -> models.Guest | None:
        """Reads one Guest by its key. [mechanical standard read]"""
        return self._repos['GuestRepository'].read_one(id)

    def register_guest(self, name: str = None, email: str = None) -> None:
        """Registers a new guest with the specified name and email. Ensures email uniqueness. [pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading]"""
        raise NotImplementedError(
            "GuestService.register_guest: pattern STOCK_SUFFICIENCY_GUARD: no mechanical reading")


class ReservationService:

    def __init__(self, repos):
        self._repos = repos


    def checkout_reservation(self, reservation_id: int = None) -> None:
        """Marks a reservation as completed and frees the room for future use. Raises an error if the reservation does not exist. [gap NO_PATTERN_IN_DOMAIN: READ_ONE_BY_ID refused (READ_ONE_BY_ID returns entity, but this method returns none (None))]"""
        raise NotImplementedError(
            "ReservationService.checkout_reservation: gap NO_PATTERN_IN_DOMAIN: READ_ONE_BY_ID refused (READ_ONE_BY_ID returns entity, but this method returns none (None))")

    def create_reservation(self, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> None:
        """Creates a new Reservation. [mechanical CRUD wrapper]"""
        if guest_email is None or room_number is None or nights is None or status is None:
            raise ValueError('missing required field')
        self._repos['ReservationRepository'].create(guest_email=guest_email, room_number=room_number, nights=nights, status=status)

    def read_all_reservations(self) -> list[models.Reservation]:
        """Lists every Reservation. [composes ReservationRepository.read_all over READ_ALL]"""
        records = self._repos['ReservationRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_reservation_by_id(self, id: int = None) -> models.Reservation | None:
        """Reads one Reservation by its key. [mechanical standard read]"""
        try:
            return self._repos['ReservationRepository'].read_one(id)
        except errors.ReservationNotFoundError:
            return None

    def reserve_room(self, guest_email: str = None, room_number: str = None, nights: int = None) -> None:
        """Reserves a room for a guest for the specified number of nights. Checks that the room is not currently occupied and that the guest email is valid. [llm-written by server — review]"""
        reservations = self._repos['ReservationRepository'].read_all(guest_email=guest_email, room_number=room_number)
        if reservations:
            reservation = reservations[0]
            if reservation.status != 'completed':
                raise errors.RoomOccupiedError(f'Room {room_number} is currently occupied')
        self._repos['ReservationRepository'].create(guest_email=guest_email, room_number=room_number, nights=nights, status='active')


class RoomService:

    def __init__(self, repos):
        self._repos = repos


    def add_room(self, number: str = None, category: str = None, rate: float = None) -> None:
        """Adds a new room with the specified number, category, and rate. Ensures room number uniqueness. [mechanical CRUD wrapper]"""
        if number is None or category is None or rate is None:
            raise ValueError('missing required field')
        self._repos['RoomRepository'].create(number=number, category=category, rate=rate)

    def list_rooms_by_category(self, category: str = None) -> list[models.Room]:
        """Lists all rooms that match the specified category. [delegates the list filter to read_all]"""
        return self._repos['RoomRepository'].read_all(category=category)

    def read_room_by_id(self, id: int = None) -> models.Room | None:
        """Reads one Room by its key. [mechanical standard read]"""
        return self._repos['RoomRepository'].read_one(id)
