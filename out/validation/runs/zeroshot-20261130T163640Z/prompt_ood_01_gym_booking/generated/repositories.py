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



class BookingRepository:
    ENTITY = "Booking"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> models.Booking:
        """Creates a new Booking. [crud:create: STANDARD_CRUD]"""
        values = {}
        if member_id is not None:
            values['member_id'] = member_id
        if class_id is not None:
            values['class_id'] = class_id
        if status is not None:
            values['status'] = status
        if created_at is not None:
            values['created_at'] = created_at
        if confirmed_at is not None:
            values['confirmed_at'] = confirmed_at
        unknown = [k for k in values if k not in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']]
        if unknown:
            raise ValueError(f"cannot create Booking from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("member_id", "Member", "id", errors.MemberNotFoundError), ("class_id", "WorkoutClass", "id", errors.WorkoutClassNotFoundError)])
        return models.Booking(**record)

    def delete(self, id: int = None, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> None:
        """Deletes an existing Booking. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if class_id is not None:
            criteria.append(('class_id', 'eq', class_id))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if confirmed_at is not None:
            criteria.append(('confirmed_at', 'eq', confirmed_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.BookingNotFoundError(f"Booking delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> list[models.Booking]:
        """Lists every Booking; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if class_id is not None:
            criteria.append(('class_id', 'eq', class_id))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if confirmed_at is not None:
            criteria.append(('confirmed_at', 'eq', confirmed_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Booking(**r) for r in found]

    def read_one(self, id: int = None) -> models.Booking:
        """Reads one Booking by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.BookingNotFoundError)
        return models.Booking(**record)

    def update(self, id: int = None, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> models.Booking:
        """Updates an existing Booking. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.BookingNotFoundError(f"Booking update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['id'] = id
        if member_id is not None and 'member_id' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['member_id'] = member_id
        if class_id is not None and 'class_id' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['class_id'] = class_id
        if status is not None and 'status' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['status'] = status
        if created_at is not None and 'created_at' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['created_at'] = created_at
        if confirmed_at is not None and 'confirmed_at' in ['id', 'member_id', 'class_id', 'status', 'created_at', 'confirmed_at']:
            patch['confirmed_at'] = confirmed_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.BookingNotFoundError)
        return models.Booking(**record)


class MemberRepository:
    ENTITY = "Member"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> models.Member:
        """Creates a new Member. [crud:create: STANDARD_CRUD]"""
        values = {}
        if email is not None:
            values['email'] = email
        if subscription_status is not None:
            values['subscription_status'] = subscription_status
        if subscription_expiry_date is not None:
            values['subscription_expiry_date'] = subscription_expiry_date
        unknown = [k for k in values if k not in ['id', 'email', 'subscription_status', 'subscription_expiry_date']]
        if unknown:
            raise ValueError(f"cannot create Member from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Member(**record)

    def delete(self, id: int = None, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> None:
        """Deletes an existing Member. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if subscription_status is not None:
            criteria.append(('subscription_status', 'eq', subscription_status))
        if subscription_expiry_date is not None:
            criteria.append(('subscription_expiry_date', 'eq', subscription_expiry_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.MemberNotFoundError(f"Member delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> list[models.Member]:
        """Lists every Member; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        if subscription_status is not None:
            criteria.append(('subscription_status', 'eq', subscription_status))
        if subscription_expiry_date is not None:
            criteria.append(('subscription_expiry_date', 'eq', subscription_expiry_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Member(**r) for r in found]

    def read_one(self, id: int = None) -> models.Member:
        """Reads one Member by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.MemberNotFoundError)
        return models.Member(**record)

    def update(self, id: int = None, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> models.Member:
        """Updates an existing Member. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.MemberNotFoundError(f"Member update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'email', 'subscription_status', 'subscription_expiry_date']:
            patch['id'] = id
        if email is not None and 'email' in ['id', 'email', 'subscription_status', 'subscription_expiry_date']:
            patch['email'] = email
        if subscription_status is not None and 'subscription_status' in ['id', 'email', 'subscription_status', 'subscription_expiry_date']:
            patch['subscription_status'] = subscription_status
        if subscription_expiry_date is not None and 'subscription_expiry_date' in ['id', 'email', 'subscription_status', 'subscription_expiry_date']:
            patch['subscription_expiry_date'] = subscription_expiry_date
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.MemberNotFoundError)
        return models.Member(**record)


class WorkoutClassRepository:
    ENTITY = "WorkoutClass"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> models.WorkoutClass:
        """Creates a new WorkoutClass. [crud:create: STANDARD_CRUD]"""
        values = {}
        if class_name is not None:
            values['class_name'] = class_name
        if max_capacity is not None:
            values['max_capacity'] = max_capacity
        if available_spots is not None:
            values['available_spots'] = available_spots
        if schedule_date is not None:
            values['schedule_date'] = schedule_date
        unknown = [k for k in values if k not in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']]
        if unknown:
            raise ValueError(f"cannot create WorkoutClass from {unknown}")
        value = values.get('available_spots')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"available_spots must be numeric, got {value!r}")
            values['available_spots'] = value
        if value is not None and value < 0:
            raise ValueError(f"WorkoutClass.available_spots must be >= 0, got {value!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.WorkoutClass(**record)

    def delete(self, id: int = None, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> None:
        """Deletes an existing WorkoutClass. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if class_name is not None:
            criteria.append(('class_name', 'eq', class_name))
        if max_capacity is not None:
            criteria.append(('max_capacity', 'eq', max_capacity))
        if available_spots is not None:
            criteria.append(('available_spots', 'eq', available_spots))
        if schedule_date is not None:
            criteria.append(('schedule_date', 'eq', schedule_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.WorkoutClassNotFoundError(f"WorkoutClass delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> list[models.WorkoutClass]:
        """Lists every WorkoutClass; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if class_name is not None:
            criteria.append(('class_name', 'eq', class_name))
        if max_capacity is not None:
            criteria.append(('max_capacity', 'eq', max_capacity))
        if available_spots is not None:
            criteria.append(('available_spots', 'eq', available_spots))
        if schedule_date is not None:
            criteria.append(('schedule_date', 'eq', schedule_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.WorkoutClass(**r) for r in found]

    def read_one(self, id: int = None) -> models.WorkoutClass:
        """Reads one WorkoutClass by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.WorkoutClassNotFoundError)
        return models.WorkoutClass(**record)

    def update(self, id: int = None, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> models.WorkoutClass:
        """Updates an existing WorkoutClass. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.WorkoutClassNotFoundError(f"WorkoutClass update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']:
            patch['id'] = id
        if class_name is not None and 'class_name' in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']:
            patch['class_name'] = class_name
        if max_capacity is not None and 'max_capacity' in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']:
            patch['max_capacity'] = max_capacity
        if available_spots is not None and 'available_spots' in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']:
            patch['available_spots'] = available_spots
        if schedule_date is not None and 'schedule_date' in ['id', 'class_name', 'max_capacity', 'available_spots', 'schedule_date']:
            patch['schedule_date'] = schedule_date
        value = patch.get('available_spots')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"available_spots must be numeric, got {value!r}")
            patch['available_spots'] = value
        if value is not None and value < 0:
            raise ValueError(f"WorkoutClass.available_spots must be >= 0, got {value!r}")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.WorkoutClassNotFoundError)
        return models.WorkoutClass(**record)
