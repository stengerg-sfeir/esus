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

    def read_one(self, id: int = None) -> models.CustomerExternalData:
        """Reads one CustomerExternalData by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.CustomerExternalData(**record)


class CustomerRepository:
    ENTITY = "Customer"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)
