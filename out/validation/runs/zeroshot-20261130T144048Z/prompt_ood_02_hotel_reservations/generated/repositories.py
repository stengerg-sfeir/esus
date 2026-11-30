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

    def read_one(self, id: int = None) -> models.Guest:
        """Reads one Guest by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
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
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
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
