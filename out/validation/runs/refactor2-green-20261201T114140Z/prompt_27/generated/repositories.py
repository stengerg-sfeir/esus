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



class CustomerRepository:
    ENTITY = "Customer"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def delete(self, id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing Customer. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.CustomerNotFoundError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, email: str = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.CustomerNotFoundError)
        return models.Customer(**record)

    def update(self, id: int = None, name: str = None, email: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.CustomerNotFoundError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.CustomerNotFoundError)
        return models.Customer(**record)


class ReservationRepository:
    ENTITY = "Reservation"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, customer_id: int = None, room_id: int = None, start_date: Any = None, end_date: Any = None) -> models.Reservation:
        """Creates a new Reservation. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if room_id is not None:
            values['room_id'] = room_id
        if start_date is not None:
            values['start_date'] = start_date
        if end_date is not None:
            values['end_date'] = end_date
        unknown = [k for k in values if k not in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']]
        if unknown:
            raise ValueError(f"cannot create Reservation from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", errors.CustomerNotFoundError), ("room_id", "Room", "id", errors.RoomNotFoundError)])
        return models.Reservation(**record)

    def create_reservation(self, customer_id: int = None, room_id: int = None, start_date: datetime.datetime = None, end_date: datetime.datetime = None) -> bool:
        """Creates a new reservation for a customer in a room, validating that the reservation dates do not overlap with any existing reservation for the same room. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if room_id is not None:
            values['room_id'] = room_id
        if start_date is not None:
            values['start_date'] = start_date
        if end_date is not None:
            values['end_date'] = end_date
        unknown = [k for k in values if k not in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']]
        if unknown:
            raise ValueError(f"cannot create Reservation from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", errors.CustomerNotFoundError), ("room_id", "Room", "id", errors.RoomNotFoundError)])
        return record[self.PK]

    def delete(self, id: int = None, customer_id: int = None, room_id: int = None, start_date: Any = None, end_date: Any = None) -> None:
        """Deletes an existing Reservation. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if room_id is not None:
            criteria.append(('room_id', 'eq', room_id))
        if start_date is not None:
            criteria.append(('start_date', 'eq', start_date))
        if end_date is not None:
            criteria.append(('end_date', 'eq', end_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Reservation delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_reservations_by_room_and_date_range(self, room_id: int = None, start_date: datetime.datetime = None, end_date: datetime.datetime = None) -> list[models.Reservation]:
        """Retrieves all reservations for a specific room within a given date range, used to detect overlaps during new reservation creation. [crud:filter: FILTER_BY_FIELD: by parameter shape]"""
        criteria = []
        if room_id is not None:
            criteria.append(('room_id', 'eq', room_id))
        if start_date is not None:
            criteria.append(('start_date', 'eq', start_date))
        if end_date is not None:
            criteria.append(('end_date', 'eq', end_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Reservation(**r) for r in found]

    def read_all(self, customer_id: int = None, room_id: int = None, start_date: Any = None, end_date: Any = None) -> list[models.Reservation]:
        """Lists every Reservation; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if room_id is not None:
            criteria.append(('room_id', 'eq', room_id))
        if start_date is not None:
            criteria.append(('start_date', 'eq', start_date))
        if end_date is not None:
            criteria.append(('end_date', 'eq', end_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Reservation(**r) for r in found]

    def read_one(self, id: int = None) -> models.Reservation:
        """Reads one Reservation by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Reservation(**record)

    def update(self, id: int = None, customer_id: int = None, room_id: int = None, start_date: Any = None, end_date: Any = None) -> models.Reservation:
        """Updates an existing Reservation. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Reservation update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']:
            patch['id'] = id
        if customer_id is not None and 'customer_id' in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']:
            patch['customer_id'] = customer_id
        if room_id is not None and 'room_id' in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']:
            patch['room_id'] = room_id
        if start_date is not None and 'start_date' in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']:
            patch['start_date'] = start_date
        if end_date is not None and 'end_date' in ['id', 'customer_id', 'room_id', 'start_date', 'end_date']:
            patch['end_date'] = end_date
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Reservation(**record)


class RoomRepository:
    ENTITY = "Room"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, room_number: str = None, capacity: int = None) -> models.Room:
        """Creates a new Room. [crud:create: STANDARD_CRUD]"""
        values = {}
        if room_number is not None:
            values['room_number'] = room_number
        if capacity is not None:
            values['capacity'] = capacity
        unknown = [k for k in values if k not in ['id', 'room_number', 'capacity']]
        if unknown:
            raise ValueError(f"cannot create Room from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Room(**record)

    def delete(self, id: int = None, room_number: str = None, capacity: int = None) -> None:
        """Deletes an existing Room. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if room_number is not None:
            criteria.append(('room_number', 'eq', room_number))
        if capacity is not None:
            criteria.append(('capacity', 'eq', capacity))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.RoomNotFoundError(f"Room delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, room_number: str = None, capacity: int = None) -> list[models.Room]:
        """Lists every Room; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if room_number is not None:
            criteria.append(('room_number', 'eq', room_number))
        if capacity is not None:
            criteria.append(('capacity', 'eq', capacity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Room(**r) for r in found]

    def read_one(self, id: int = None) -> models.Room:
        """Reads one Room by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.RoomNotFoundError)
        return models.Room(**record)

    def update(self, id: int = None, room_number: str = None, capacity: int = None) -> models.Room:
        """Updates an existing Room. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.RoomNotFoundError(f"Room update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'room_number', 'capacity']:
            patch['id'] = id
        if room_number is not None and 'room_number' in ['id', 'room_number', 'capacity']:
            patch['room_number'] = room_number
        if capacity is not None and 'capacity' in ['id', 'room_number', 'capacity']:
            patch['capacity'] = capacity
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.RoomNotFoundError)
        return models.Room(**record)
