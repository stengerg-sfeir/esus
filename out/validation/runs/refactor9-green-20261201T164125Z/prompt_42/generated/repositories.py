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
    PK = "customer_id"

    def __init__(self, store):
        self._store = store


    def create(self, email: str = None, name: str = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if email is not None:
            values['email'] = email
        if name is not None:
            values['name'] = name
        unknown = [k for k in values if k not in ['customer_id', 'email', 'name']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def delete(self, customer_id: int = None, email: str = None, name: str = None) -> None:
        """Deletes an existing Customer. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, email: str = None, name: str = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, customer_id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', customer_id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def update(self, customer_id: int = None, email: str = None, name: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Customer update matched {len(found)} records")
        patch = {}
        if customer_id is not None and 'customer_id' in ['customer_id', 'email', 'name']:
            patch['customer_id'] = customer_id
        if email is not None and 'email' in ['customer_id', 'email', 'name']:
            patch['email'] = email
        if name is not None and 'name' in ['customer_id', 'email', 'name']:
            patch['name'] = name
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Customer(**record)


class PurchaseRepository:
    ENTITY = "Purchase"
    PK = "purchase_id"

    def __init__(self, store):
        self._store = store


    def create(self, customer_id: int = None, amount: int = None, purchase_date: Any = None) -> models.Purchase:
        """Creates a new Purchase. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if amount is not None:
            values['amount'] = amount
        if purchase_date is not None:
            values['purchase_date'] = purchase_date
        unknown = [k for k in values if k not in ['purchase_id', 'customer_id', 'amount', 'purchase_date']]
        if unknown:
            raise ValueError(f"cannot create Purchase from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "customer_id", None)])
        return models.Purchase(**record)

    def delete(self, purchase_id: int = None, customer_id: int = None, amount: int = None, purchase_date: Any = None) -> None:
        """Deletes an existing Purchase. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if purchase_id is not None:
            criteria.append(('purchase_id', 'eq', purchase_id))
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if amount is not None:
            criteria.append(('amount', 'eq', amount))
        if purchase_date is not None:
            criteria.append(('purchase_date', 'eq', purchase_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Purchase delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_purchases_by_customer_id(self, customer_id: int = None) -> list[models.Purchase]:
        """Lists the Purchase records belonging to one Customer. [mechanical contained-name filter]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Purchase(**row) for row in found], models.Purchase)

    def read_all(self, customer_id: int = None, amount: int = None, purchase_date: Any = None) -> list[models.Purchase]:
        """Lists every Purchase; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if amount is not None:
            criteria.append(('amount', 'eq', amount))
        if purchase_date is not None:
            criteria.append(('purchase_date', 'eq', purchase_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Purchase(**r) for r in found]

    def read_one(self, purchase_id: int = None) -> models.Purchase:
        """Reads one Purchase by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', purchase_id)])
        if not found:
            return None
        record = found[0]
        return models.Purchase(**record)

    def update(self, purchase_id: int = None, customer_id: int = None, amount: int = None, purchase_date: Any = None) -> models.Purchase:
        """Updates an existing Purchase. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if purchase_id is not None:
            criteria.append(('purchase_id', 'eq', purchase_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Purchase update matched {len(found)} records")
        patch = {}
        if purchase_id is not None and 'purchase_id' in ['purchase_id', 'customer_id', 'amount', 'purchase_date']:
            patch['purchase_id'] = purchase_id
        if customer_id is not None and 'customer_id' in ['purchase_id', 'customer_id', 'amount', 'purchase_date']:
            patch['customer_id'] = customer_id
        if amount is not None and 'amount' in ['purchase_id', 'customer_id', 'amount', 'purchase_date']:
            patch['amount'] = amount
        if purchase_date is not None and 'purchase_date' in ['purchase_id', 'customer_id', 'amount', 'purchase_date']:
            patch['purchase_date'] = purchase_date
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Purchase(**record)
