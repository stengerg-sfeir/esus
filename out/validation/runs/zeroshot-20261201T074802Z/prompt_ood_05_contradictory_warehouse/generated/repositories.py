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



class ParcelRepository:
    ENTITY = "Parcel"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> models.Parcel:
        """Creates a new Parcel. [crud:create: STANDARD_CRUD]"""
        values = {}
        if tracking_code is not None:
            values['tracking_code'] = tracking_code
        if weight_kg is not None:
            values['weight_kg'] = weight_kg
        if destination_zone is not None:
            values['destination_zone'] = destination_zone
        if status is not None:
            values['status'] = status
        unknown = [k for k in values if k not in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']]
        if unknown:
            raise ValueError(f"cannot create Parcel from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        value = values.get('weight_kg')
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                raise ValueError(f"weight_kg must be numeric, got {value!r}")
            values['weight_kg'] = value
        if value is not None and value <= 0:
            raise ValueError(f"Parcel.weight_kg must be > 0, got {value!r}")
        for unique_field in ['tracking_code']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Parcel with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Parcel(**record)

    def delete(self, id: int = None, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> None:
        """Deletes an existing Parcel. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if tracking_code is not None:
            criteria.append(('tracking_code', 'eq', tracking_code))
        if weight_kg is not None:
            criteria.append(('weight_kg', 'eq', weight_kg))
        if destination_zone is not None:
            criteria.append(('destination_zone', 'eq', destination_zone))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.ParcelNotFoundError(f"Parcel delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> list[models.Parcel]:
        """Lists every Parcel; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if tracking_code is not None:
            criteria.append(('tracking_code', 'eq', tracking_code))
        if weight_kg is not None:
            criteria.append(('weight_kg', 'eq', weight_kg))
        if destination_zone is not None:
            criteria.append(('destination_zone', 'eq', destination_zone))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Parcel(**r) for r in found]

    def read_one(self, id: int = None) -> models.Parcel:
        """Reads one Parcel by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.ParcelNotFoundError)
        return models.Parcel(**record)

    def update(self, id: int = None, tracking_code: str = None, weight_kg: int = None, destination_zone: str = None, status: str = None) -> models.Parcel:
        """Updates an existing Parcel. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ParcelNotFoundError(f"Parcel update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']:
            patch['id'] = id
        if tracking_code is not None and 'tracking_code' in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']:
            patch['tracking_code'] = tracking_code
        if weight_kg is not None and 'weight_kg' in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']:
            patch['weight_kg'] = weight_kg
        if destination_zone is not None and 'destination_zone' in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']:
            patch['destination_zone'] = destination_zone
        if status is not None and 'status' in ['id', 'tracking_code', 'weight_kg', 'destination_zone', 'status']:
            patch['status'] = status
        value = patch.get('weight_kg')
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                raise ValueError(f"weight_kg must be numeric, got {value!r}")
            patch['weight_kg'] = value
        if value is not None and value <= 0:
            raise ValueError(f"Parcel.weight_kg must be > 0, got {value!r}")
        for unique_field in ['tracking_code']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"Parcel with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ParcelNotFoundError)
        return models.Parcel(**record)
