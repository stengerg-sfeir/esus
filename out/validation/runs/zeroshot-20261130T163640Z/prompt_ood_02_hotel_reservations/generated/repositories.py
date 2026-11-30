"""Repositories over an in-memory Store, one class per persistence port.

CRUD, reads and filters run for real. Anything else raises
NotImplementedError with its work order — an aggregate or guard body
is specified by its pattern, not invented here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import datetime

import models
import errors
from store import Store, match_criterion


def _record_values(data, field_names):
    """A dataclass or dict entity argument as a `{field: value}` dict."""
    if data is None:
        return {}
    if isinstance(data, dict):
        return {name: data.get(name) for name in field_names}
    return {name: getattr(data, name, None) for name in field_names}


def _model_list(records, model_cls):
    """Model objects from records, deduplicated by stable id."""
    out = []
    seen = set()
    if records is None:
        records = []
    elif isinstance(records, dict) or isinstance(records, (str, bytes)) \
            or not hasattr(records, '__iter__'):
        records = [records]
    for record in records:
        if isinstance(record, dict):
            key = record.get('id')
            item = model_cls(**record)
        else:
            key = getattr(record, 'id', None)
            item = record
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(item)
    return out



class GuestRepository:
    ENTITY = "Guest"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.Guest:
        """Creates a new Guest. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Guest from {unknown}")
        for unique_field in ['email']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Guest with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Guest(**record)

    def create_guest(self, name: str = None, email: str = None) -> models.Guest:
        """Create a new guest record with the provided name and email. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Guest from {unknown}")
        for unique_field in ['email']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Guest with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Guest(**record)

    def delete(self, id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing Guest. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Guest delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_email(self, email: str = None) -> models.Guest | None:
        """Retrieve a guest record by their email address. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.Guest(**record)

    def read_all(self, name: str = None, email: str = None) -> list[models.Guest]:
        """Lists every Guest; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Guest(**r) for r in found]

    def read_one(self, id: int = None) -> models.Guest:
        """Reads one Guest by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Guest(**record)

    def update(self, id: int = None, name: str = None, email: str = None) -> models.Guest:
        """Updates an existing Guest. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Guest update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email']:
            patch['email'] = email
        for unique_field in ['email']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"Guest with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Guest(**record)


class ReservationRepository:
    ENTITY = "Reservation"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> models.Reservation:
        """Creates a new Reservation. [crud:create: STANDARD_CRUD]"""
        values = {}
        if guest_email is not None:
            values['guest_email'] = guest_email
        if room_number is not None:
            values['room_number'] = room_number
        if nights is not None:
            values['nights'] = nights
        if status is not None:
            values['status'] = status
        unknown = [k for k in values if k not in ['id', 'guest_email', 'room_number', 'nights', 'status']]
        if unknown:
            raise ValueError(f"cannot create Reservation from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("guest_email", "Guest", "email", None), ("room_number", "Room", "number", None)])
        return models.Reservation(**record)

    def create_reservation(self, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> models.Reservation:
        """Create a new reservation with the specified guest email, room number, nights, and status. [crud:create: STANDARD_CRUD]"""
        values = {}
        if guest_email is not None:
            values['guest_email'] = guest_email
        if room_number is not None:
            values['room_number'] = room_number
        if nights is not None:
            values['nights'] = nights
        if status is not None:
            values['status'] = status
        unknown = [k for k in values if k not in ['id', 'guest_email', 'room_number', 'nights', 'status']]
        if unknown:
            raise ValueError(f"cannot create Reservation from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("guest_email", "Guest", "email", None), ("room_number", "Room", "number", None)])
        return models.Reservation(**record)

    def delete(self, id: int = None, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> None:
        """Deletes an existing Reservation. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if guest_email is not None:
            criteria.append(('guest_email', 'eq', guest_email))
        if room_number is not None:
            criteria.append(('room_number', 'eq', room_number))
        if nights is not None:
            criteria.append(('nights', 'eq', nights))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.ReservationNotFoundError(f"Reservation delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_guest_email_and_room_number(self, guest_email: str = None, room_number: str = None) -> models.Reservation | None:
        """Retrieve a reservation record by guest email and room number. [lookup through a named relation]"""
        criteria = []
        if guest_email is not None:
            parent_rows = self._store.select('Guest', [('email', 'eq', guest_email)])
            if not parent_rows:
                return None
            criteria.append(('guest_email', 'eq', parent_rows[0]['id']))
        if room_number is not None:
            parent_rows = self._store.select('Room', [('number', 'eq', room_number)])
            if not parent_rows:
                return None
            criteria.append(('room_number', 'eq', parent_rows[0]['id']))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        return models.Reservation(**found[0])

    def find_by_id(self, reservation_id: int = None) -> models.Reservation | None:
        """Retrieve a reservation record by its unique ID. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, reservation_id, error=errors.ReservationNotFoundError)
        return models.Reservation(**record)

    def mark_as_checked_out(self, reservation_id: int = None) -> None:
        """Mark a reservation as checked out and free the room for future use. [llm-written by server — review]"""
        reservation = self._store.get(self.ENTITY, self.PK, reservation_id, error=errors.ReservationNotFoundError)
        if reservation is None:
            return
        if reservation.get('status') != 'active':
            return
        reservation['status'] = 'checked_out'
        self._store.update(self.ENTITY, self.PK, reservation[self.PK], reservation, error=errors.ReservationNotFoundError)

    def read_all(self, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> list[models.Reservation]:
        """Lists every Reservation; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if guest_email is not None:
            criteria.append(('guest_email', 'eq', guest_email))
        if room_number is not None:
            criteria.append(('room_number', 'eq', room_number))
        if nights is not None:
            criteria.append(('nights', 'eq', nights))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Reservation(**r) for r in found]

    def read_one(self, id: int = None) -> models.Reservation:
        """Reads one Reservation by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.ReservationNotFoundError)
        return models.Reservation(**record)

    def update(self, id: int = None, guest_email: str = None, room_number: str = None, nights: int = None, status: str = None) -> models.Reservation:
        """Updates an existing Reservation. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ReservationNotFoundError(f"Reservation update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'guest_email', 'room_number', 'nights', 'status']:
            patch['id'] = id
        if guest_email is not None and 'guest_email' in ['id', 'guest_email', 'room_number', 'nights', 'status']:
            patch['guest_email'] = guest_email
        if room_number is not None and 'room_number' in ['id', 'guest_email', 'room_number', 'nights', 'status']:
            patch['room_number'] = room_number
        if nights is not None and 'nights' in ['id', 'guest_email', 'room_number', 'nights', 'status']:
            patch['nights'] = nights
        if status is not None and 'status' in ['id', 'guest_email', 'room_number', 'nights', 'status']:
            patch['status'] = status
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ReservationNotFoundError)
        return models.Reservation(**record)


class RoomRepository:
    ENTITY = "Room"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, number: str = None, category: str = None, rate: float = None) -> models.Room:
        """Creates a new Room. [crud:create: STANDARD_CRUD]"""
        values = {}
        if number is not None:
            values['number'] = number
        if category is not None:
            values['category'] = category
        if rate is not None:
            values['rate'] = rate
        unknown = [k for k in values if k not in ['id', 'number', 'category', 'rate']]
        if unknown:
            raise ValueError(f"cannot create Room from {unknown}")
        for unique_field in ['number']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise errors.DuplicateRoomError(f"Room with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Room(**record)

    def create_room(self, number: str = None, category: str = None, rate: float = None) -> models.Room:
        """Create a new room with the specified number, category, and rate. [crud:create: STANDARD_CRUD]"""
        values = {}
        if number is not None:
            values['number'] = number
        if category is not None:
            values['category'] = category
        if rate is not None:
            values['rate'] = rate
        unknown = [k for k in values if k not in ['id', 'number', 'category', 'rate']]
        if unknown:
            raise ValueError(f"cannot create Room from {unknown}")
        for unique_field in ['number']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise errors.DuplicateRoomError(f"Room with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Room(**record)

    def delete(self, id: int = None, number: str = None, category: str = None, rate: float = None) -> None:
        """Deletes an existing Room. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if number is not None:
            criteria.append(('number', 'eq', number))
        if category is not None:
            criteria.append(('category', 'eq', category))
        if rate is not None:
            criteria.append(('rate', 'eq', rate))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Room delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_category(self, category: str = None) -> list[models.Room]:
        """Retrieve all rooms that match the specified category. [mechanical contained-name filter]"""
        criteria = []
        if category is not None:
            criteria.append(('category', 'eq', category))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Room(**row) for row in found], models.Room)

    def find_by_number(self, number: str = None) -> models.Room | None:
        """Retrieve a room record by its room number. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if number is not None:
            criteria.append(('number', 'eq', number))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.Room(**record)

    def read_all(self, number: str = None, category: str = None, rate: float = None) -> list[models.Room]:
        """Lists every Room; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if number is not None:
            criteria.append(('number', 'eq', number))
        if category is not None:
            criteria.append(('category', 'eq', category))
        if rate is not None:
            criteria.append(('rate', 'eq', rate))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Room(**r) for r in found]

    def read_one(self, id: int = None) -> models.Room:
        """Reads one Room by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Room(**record)

    def update(self, id: int = None, number: str = None, category: str = None, rate: float = None) -> models.Room:
        """Updates an existing Room. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Room update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'number', 'category', 'rate']:
            patch['id'] = id
        if number is not None and 'number' in ['id', 'number', 'category', 'rate']:
            patch['number'] = number
        if category is not None and 'category' in ['id', 'number', 'category', 'rate']:
            patch['category'] = category
        if rate is not None and 'rate' in ['id', 'number', 'category', 'rate']:
            patch['rate'] = rate
        for unique_field in ['number']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise errors.DuplicateRoomError(f"Room with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Room(**record)
