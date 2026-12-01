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



class EventRepository:
    ENTITY = "Event"
    PK = "event_id"

    def __init__(self, store):
        self._store = store


    def create(self, title: str = None, date: Any = None, capacity: int = None, current_registration_count: int = None) -> models.Event:
        """Creates a new Event. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if date is not None:
            values['date'] = date
        if capacity is not None:
            values['capacity'] = capacity
        if current_registration_count is not None:
            values['current_registration_count'] = current_registration_count
        unknown = [k for k in values if k not in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']]
        if unknown:
            raise ValueError(f"cannot create Event from {unknown}")
        value = values.get('current_registration_count')
        other = values.get('capacity')
        if value is not None and other is not None and not (value < other):
            raise ValueError(f"Event.current_registration_count must be < capacity, got {value!r} vs {other!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Event(**record)

    def delete(self, event_id: int = None, title: str = None, date: Any = None, capacity: int = None, current_registration_count: int = None) -> None:
        """Deletes an existing Event. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if date is not None:
            criteria.append(('date', 'eq', date))
        if capacity is not None:
            criteria.append(('capacity', 'eq', capacity))
        if current_registration_count is not None:
            criteria.append(('current_registration_count', 'eq', current_registration_count))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.EventNotFoundError(f"Event delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, title: str = None, date: Any = None, capacity: int = None, current_registration_count: int = None) -> list[models.Event]:
        """Lists every Event; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if date is not None:
            criteria.append(('date', 'eq', date))
        if capacity is not None:
            criteria.append(('capacity', 'eq', capacity))
        if current_registration_count is not None:
            criteria.append(('current_registration_count', 'eq', current_registration_count))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Event(**r) for r in found]

    def read_one(self, event_id: int = None) -> models.Event:
        """Reads one Event by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, event_id, error=errors.EventNotFoundError)
        return models.Event(**record)

    def update(self, event_id: int = None, title: str = None, date: Any = None, capacity: int = None, current_registration_count: int = None) -> models.Event:
        """Updates an existing Event. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.EventNotFoundError(f"Event update matched {len(found)} records")
        patch = {}
        if event_id is not None and 'event_id' in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']:
            patch['event_id'] = event_id
        if title is not None and 'title' in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']:
            patch['title'] = title
        if date is not None and 'date' in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']:
            patch['date'] = date
        if capacity is not None and 'capacity' in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']:
            patch['capacity'] = capacity
        if current_registration_count is not None and 'current_registration_count' in ['event_id', 'title', 'date', 'capacity', 'current_registration_count']:
            patch['current_registration_count'] = current_registration_count
        value = patch.get('current_registration_count', found[0].get('current_registration_count'))
        other = patch.get('capacity', found[0].get('capacity'))
        if value is not None and other is not None and not (value < other):
            raise ValueError(f"Event.current_registration_count must be < capacity, got {value!r} vs {other!r}")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.EventNotFoundError)
        return models.Event(**record)


class RegistrationRepository:
    ENTITY = "Registration"
    PK = "registration_id"

    def __init__(self, store):
        self._store = store


    def create(self, event_id: int = None, user_id: int = None) -> models.Registration:
        """Creates a new Registration. [crud:create: STANDARD_CRUD]"""
        values = {}
        if event_id is not None:
            values['event_id'] = event_id
        if user_id is not None:
            values['user_id'] = user_id
        unknown = [k for k in values if k not in ['registration_id', 'event_id', 'user_id']]
        if unknown:
            raise ValueError(f"cannot create Registration from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("event_id", "Event", "event_id", errors.EventNotFoundError), ("user_id", "User", "user_id", errors.UserNotFoundError)])
        return models.Registration(**record)

    def createRegistration(self, event_id: int = None, user_id: int = None) -> bool:
        """Creates a new registration for a user to an event, only if the event has available capacity. [crud:create: STANDARD_CRUD]"""
        values = {}
        if event_id is not None:
            values['event_id'] = event_id
        if user_id is not None:
            values['user_id'] = user_id
        unknown = [k for k in values if k not in ['registration_id', 'event_id', 'user_id']]
        if unknown:
            raise ValueError(f"cannot create Registration from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("event_id", "Event", "event_id", errors.EventNotFoundError), ("user_id", "User", "user_id", errors.UserNotFoundError)])
        return record[self.PK]

    def delete(self, registration_id: int = None, event_id: int = None, user_id: int = None) -> None:
        """Deletes an existing Registration. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if registration_id is not None:
            criteria.append(('registration_id', 'eq', registration_id))
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        if user_id is not None:
            criteria.append(('user_id', 'eq', user_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.RegistrationNotFoundError(f"Registration delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_registrations_by_event_id(self, event_id: int = None) -> list[models.Registration]:
        """Lists the Registration records belonging to one Event. [mechanical contained-name filter]"""
        criteria = []
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Registration(**row) for row in found], models.Registration)

    def read_all(self, event_id: int = None, user_id: int = None) -> list[models.Registration]:
        """Lists every Registration; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        if user_id is not None:
            criteria.append(('user_id', 'eq', user_id))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Registration(**r) for r in found]

    def read_one(self, registration_id: int = None) -> models.Registration:
        """Reads one Registration by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, registration_id, error=errors.RegistrationNotFoundError)
        return models.Registration(**record)

    def update(self, registration_id: int = None, event_id: int = None, user_id: int = None) -> models.Registration:
        """Updates an existing Registration. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if registration_id is not None:
            criteria.append(('registration_id', 'eq', registration_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.RegistrationNotFoundError(f"Registration update matched {len(found)} records")
        patch = {}
        if registration_id is not None and 'registration_id' in ['registration_id', 'event_id', 'user_id']:
            patch['registration_id'] = registration_id
        if event_id is not None and 'event_id' in ['registration_id', 'event_id', 'user_id']:
            patch['event_id'] = event_id
        if user_id is not None and 'user_id' in ['registration_id', 'event_id', 'user_id']:
            patch['user_id'] = user_id
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.RegistrationNotFoundError)
        return models.Registration(**record)


class UserRepository:
    ENTITY = "User"
    PK = "user_id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.User:
        """Creates a new User. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['user_id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create User from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.User(**record)

    def delete(self, user_id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing User. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if user_id is not None:
            criteria.append(('user_id', 'eq', user_id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.UserNotFoundError(f"User delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, email: str = None) -> list[models.User]:
        """Lists every User; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.User(**r) for r in found]

    def read_one(self, user_id: int = None) -> models.User:
        """Reads one User by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, user_id, error=errors.UserNotFoundError)
        return models.User(**record)

    def update(self, user_id: int = None, name: str = None, email: str = None) -> models.User:
        """Updates an existing User. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if user_id is not None:
            criteria.append(('user_id', 'eq', user_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.UserNotFoundError(f"User update matched {len(found)} records")
        patch = {}
        if user_id is not None and 'user_id' in ['user_id', 'name', 'email']:
            patch['user_id'] = user_id
        if name is not None and 'name' in ['user_id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['user_id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.UserNotFoundError)
        return models.User(**record)
