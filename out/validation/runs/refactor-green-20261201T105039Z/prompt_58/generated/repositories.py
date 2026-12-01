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



class CustomerExternalDataRepository:
    ENTITY = "CustomerExternalData"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, external_data_id: str = None, last_fetched: Any = None, is_fresh: bool = None, error_message: str = None) -> models.CustomerExternalData:
        """Creates a new CustomerExternalData. [crud:create: STANDARD_CRUD]"""
        values = {}
        if external_data_id is not None:
            values['external_data_id'] = external_data_id
        if last_fetched is not None:
            values['last_fetched'] = last_fetched
        if is_fresh is not None:
            values['is_fresh'] = is_fresh
        if error_message is not None:
            values['error_message'] = error_message
        unknown = [k for k in values if k not in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']]
        if unknown:
            raise ValueError(f"cannot create CustomerExternalData from {unknown}")
        if values.get('is_fresh') is None:
            values['is_fresh'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.CustomerExternalData(**record)

    def delete(self, id: int = None, external_data_id: str = None, last_fetched: Any = None, is_fresh: bool = None, error_message: str = None) -> None:
        """Deletes an existing CustomerExternalData. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if external_data_id is not None:
            criteria.append(('external_data_id', 'eq', external_data_id))
        if last_fetched is not None:
            criteria.append(('last_fetched', 'eq', last_fetched))
        if is_fresh is not None:
            criteria.append(('is_fresh', 'eq', is_fresh))
        if error_message is not None:
            criteria.append(('error_message', 'eq', error_message))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"CustomerExternalData delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def fetch_latest_external_data_by_customer_id(self, customer_id: int = None) -> Optional[models.CustomerExternalData]:
        """Retrieves the most recently fetched external data for a given customer ID, handling cases where the external service is unavailable by returning the last known valid data or null if no data exists. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', customer_id)])
        if not found:
            return None
        record = found[0]
        return models.CustomerExternalData(**record)

    def get_fresh_external_data_status_by_customer_id(self, customer_id: int = None) -> bool:
        """Checks whether a customer has fresh external data (i.e., is_fresh = true) for the most recent fetch, returning true if fresh and false otherwise. Returns false if the external service is unreachable or no data exists. [mechanical boolean filter]"""
        return _model_list(self._store.select(self.ENTITY, [('is_fresh', 'eq', True)]), models.CustomerExternalData)

    def read_all(self, external_data_id: str = None, last_fetched: Any = None, is_fresh: bool = None, error_message: str = None) -> list[models.CustomerExternalData]:
        """Lists every CustomerExternalData; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if external_data_id is not None:
            criteria.append(('external_data_id', 'eq', external_data_id))
        if last_fetched is not None:
            criteria.append(('last_fetched', 'eq', last_fetched))
        if is_fresh is not None:
            criteria.append(('is_fresh', 'eq', is_fresh))
        if error_message is not None:
            criteria.append(('error_message', 'eq', error_message))
        found = self._store.select(self.ENTITY, criteria)
        return [models.CustomerExternalData(**r) for r in found]

    def read_one(self, id: int = None) -> models.CustomerExternalData:
        """Reads one CustomerExternalData by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.CustomerExternalData(**record)

    def update(self, id: int = None, external_data_id: str = None, last_fetched: Any = None, is_fresh: bool = None, error_message: str = None) -> models.CustomerExternalData:
        """Updates an existing CustomerExternalData. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"CustomerExternalData update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']:
            patch['id'] = id
        if external_data_id is not None and 'external_data_id' in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']:
            patch['external_data_id'] = external_data_id
        if last_fetched is not None and 'last_fetched' in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']:
            patch['last_fetched'] = last_fetched
        if is_fresh is not None and 'is_fresh' in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']:
            patch['is_fresh'] = is_fresh
        if error_message is not None and 'error_message' in ['id', 'external_data_id', 'last_fetched', 'is_fresh', 'error_message']:
            patch['error_message'] = error_message
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.CustomerExternalData(**record)


class CustomerRepository:
    ENTITY = "Customer"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, first_name: str = None, last_name: str = None, email: str = None, phone: str = None, created_at: Any = None, updated_at: Any = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if first_name is not None:
            values['first_name'] = first_name
        if last_name is not None:
            values['last_name'] = last_name
        if email is not None:
            values['email'] = email
        if phone is not None:
            values['phone'] = phone
        if created_at is not None:
            values['created_at'] = created_at
        if updated_at is not None:
            values['updated_at'] = updated_at
        unknown = [k for k in values if k not in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        if values.get('updated_at') is None:
            values['updated_at'] = datetime.datetime.now()
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def delete(self, id: int = None, first_name: str = None, last_name: str = None, email: str = None, phone: str = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Deletes an existing Customer. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if first_name is not None:
            criteria.append(('first_name', 'eq', first_name))
        if last_name is not None:
            criteria.append(('last_name', 'eq', last_name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if phone is not None:
            criteria.append(('phone', 'eq', phone))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, first_name: str = None, last_name: str = None, email: str = None, phone: str = None, created_at: Any = None, updated_at: Any = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if first_name is not None:
            criteria.append(('first_name', 'eq', first_name))
        if last_name is not None:
            criteria.append(('last_name', 'eq', last_name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if phone is not None:
            criteria.append(('phone', 'eq', phone))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def update(self, id: int = None, first_name: str = None, last_name: str = None, email: str = None, phone: str = None, created_at: Any = None, updated_at: Any = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['id'] = id
        if first_name is not None and 'first_name' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['first_name'] = first_name
        if last_name is not None and 'last_name' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['last_name'] = last_name
        if email is not None and 'email' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['email'] = email
        if phone is not None and 'phone' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['phone'] = phone
        if created_at is not None and 'created_at' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['created_at'] = created_at
        if updated_at is not None and 'updated_at' in ['id', 'first_name', 'last_name', 'email', 'phone', 'created_at', 'updated_at']:
            patch['updated_at'] = updated_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Customer(**record)
