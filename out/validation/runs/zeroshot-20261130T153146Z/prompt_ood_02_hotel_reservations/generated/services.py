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


    def delete_guest(self, id: int = None) -> None:
        """Deletes an existing Guest. [mechanical CRUD wrapper]"""
        self._repos['GuestRepository'].delete(id=id)

    def read_all_guests(self) -> list[models.Guest]:
        """Lists every Guest. [composes GuestRepository.read_all over READ_ALL]"""
        records = self._repos['GuestRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_guest_by_id(self, id: int = None) -> models.Guest | None:
        """Reads one Guest by its key. [mechanical standard read]"""
        return self._repos['GuestRepository'].read_one(id)

    def register_guest(self, name: str = None, email: str = None) -> None:
        """Registers a new guest with the specified name and email. Ensures email uniqueness. [llm-written by server — review]"""
        if not email:
            raise ValueError('email is required')
        existing_guest = self._repos['GuestRepository'].find_by_email(email)
        if existing_guest:
            raise errors.DuplicateRoomError(f'Guest with email {email} already exists')
        self._repos['GuestRepository'].create_guest(name=name, email=email)

    def update_guest(self, id: int = None, name: str = None, email: str = None) -> None:
        """Updates an existing Guest. [mechanical CRUD wrapper]"""
        self._repos['GuestRepository'].update(id=id, name=name, email=email)


class ReservationService:

    def __init__(self, repos):
        self._repos = repos


    def checkout_reservation(self, reservation_id: int = None) -> None:
        """Marks a reservation as completed and frees the room for future use. Raises an error if the reservation does not exist. [closed contract: closed scalar contract]"""
        reservation = self._repos['ReservationRepository'].read_one(reservation_id)
        self._repos['ReservationRepository'].update(reservation.id, status='completed')

    def create_reservation(self, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> None:
        """Creates a new Reservation. [mechanical CRUD wrapper]"""
        if guest_email is None or room_number is None or nights is None or status is None:
            raise ValueError('missing required field')
        self._repos['ReservationRepository'].create(guest_email=guest_email, room_number=room_number, nights=nights, status=status)

    def delete_reservation(self, id: int = None) -> None:
        """Deletes an existing Reservation. [mechanical CRUD wrapper]"""
        self._repos['ReservationRepository'].delete(id=id)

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
        guest = self._repos['GuestRepository'].find_by_email(guest_email)
        if not guest:
            raise errors.ReservationNotFoundError(f'Guest with email {guest_email} not found')
        room = self._repos['RoomRepository'].find_by_number(room_number)
        if not room:
            raise errors.ReservationNotFoundError(f'Room with number {room_number} not found')
        existing_reservation = self._repos['ReservationRepository'].find_by_guest_email_and_room_number(guest_email, room_number)
        if existing_reservation and existing_reservation.status != 'completed':
            raise errors.RoomOccupiedError(f'Room {room_number} is currently occupied by another reservation')
        self._repos['ReservationRepository'].create(guest_email=guest_email, room_number=room_number, nights=nights, status='active')

    def update_reservation(self, id: int = None, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> None:
        """Updates an existing Reservation. [mechanical CRUD wrapper]"""
        self._repos['ReservationRepository'].update(id=id, guest_email=guest_email, room_number=room_number, nights=nights, status=status)


class RoomService:

    def __init__(self, repos):
        self._repos = repos


    def add_room(self, number: str = None, category: str = None, rate: float = None) -> None:
        """Adds a new room with the specified number, category, and rate. Ensures room number uniqueness. [mechanical CRUD wrapper]"""
        if number is None or category is None or rate is None:
            raise ValueError('missing required field')
        self._repos['RoomRepository'].create(number=number, category=category, rate=rate)

    def delete_room(self, id: int = None) -> None:
        """Deletes an existing Room. [mechanical CRUD wrapper]"""
        self._repos['RoomRepository'].delete(id=id)

    def list_rooms_by_category(self, category: str = None) -> list[models.Room]:
        """Lists all rooms that match the specified category. [delegates the list filter to read_all]"""
        return self._repos['RoomRepository'].read_all(category=category)

    def read_room_by_id(self, id: int = None) -> models.Room | None:
        """Reads one Room by its key. [mechanical standard read]"""
        return self._repos['RoomRepository'].read_one(id)

    def update_room(self, id: int = None, number: str = None, category: str = None, rate: float = None) -> None:
        """Updates an existing Room. [mechanical CRUD wrapper]"""
        self._repos['RoomRepository'].update(id=id, number=number, category=category, rate=rate)
