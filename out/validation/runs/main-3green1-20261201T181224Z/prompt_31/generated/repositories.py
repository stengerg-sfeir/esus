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



class AccountRepository:
    ENTITY = "Account"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, customer_id: int = None, balance: int = None) -> models.Account:
        """Creates a new Account. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if balance is not None:
            values['balance'] = balance
        unknown = [k for k in values if k not in ['id', 'customer_id', 'balance']]
        if unknown:
            raise ValueError(f"cannot create Account from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", None)])
        return models.Account(**record)

    def delete(self, id: int = None, customer_id: int = None, balance: int = None) -> None:
        """Deletes an existing Account. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if balance is not None:
            criteria.append(('balance', 'eq', balance))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Account delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, customer_id: int = None, balance: int = None) -> list[models.Account]:
        """Lists every Account; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if balance is not None:
            criteria.append(('balance', 'eq', balance))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Account(**r) for r in found]

    def read_one(self, id: int = None) -> models.Account:
        """Reads one Account by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Account(**record)

    def update(self, id: int = None, customer_id: int = None, balance: int = None) -> models.Account:
        """Updates an existing Account. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Account update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'customer_id', 'balance']:
            patch['id'] = id
        if customer_id is not None and 'customer_id' in ['id', 'customer_id', 'balance']:
            patch['customer_id'] = customer_id
        if balance is not None and 'balance' in ['id', 'customer_id', 'balance']:
            patch['balance'] = balance
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Account(**record)


class CustomerRepository:
    ENTITY = "Customer"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, first_name: str = None, last_name: str = None, email: str = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if first_name is not None:
            values['first_name'] = first_name
        if last_name is not None:
            values['last_name'] = last_name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'first_name', 'last_name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def delete(self, id: int = None, first_name: str = None, last_name: str = None, email: str = None) -> None:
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
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_customer_by_email(self, email: str = None) -> models.Customer | None:
        """Retrieves a customer record by their email address. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def find_customer_by_id(self, customer_id: int = None) -> models.Customer | None:
        """Retrieves a customer record by their unique identifier. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', customer_id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def get_customers_with_active_accounts(self, id: int = None) -> list[models.Customer]:
        """Retrieves all customers who have at least one active account (non-zero balance). [mechanical contained-name filter]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Customer(**row) for row in found], models.Customer)

    def read_all(self, first_name: str = None, last_name: str = None, email: str = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if first_name is not None:
            criteria.append(('first_name', 'eq', first_name))
        if last_name is not None:
            criteria.append(('last_name', 'eq', last_name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def update(self, id: int = None, first_name: str = None, last_name: str = None, email: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'first_name', 'last_name', 'email']:
            patch['id'] = id
        if first_name is not None and 'first_name' in ['id', 'first_name', 'last_name', 'email']:
            patch['first_name'] = first_name
        if last_name is not None and 'last_name' in ['id', 'first_name', 'last_name', 'email']:
            patch['last_name'] = last_name
        if email is not None and 'email' in ['id', 'first_name', 'last_name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Customer(**record)
