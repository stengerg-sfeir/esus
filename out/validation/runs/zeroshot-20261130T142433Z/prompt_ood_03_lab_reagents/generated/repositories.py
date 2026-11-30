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



class ExperimentAllocationRepository:
    ENTITY = "ExperimentAllocation"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> models.ExperimentAllocation:
        """Creates a new ExperimentAllocation. [crud:create: STANDARD_CRUD]"""
        values = {}
        if batch_id is not None:
            values['batch_id'] = batch_id
        if researcher_email is not None:
            values['researcher_email'] = researcher_email
        if vials_allocated is not None:
            values['vials_allocated'] = vials_allocated
        if status is not None:
            values['status'] = status
        unknown = [k for k in values if k not in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']]
        if unknown:
            raise ValueError(f"cannot create ExperimentAllocation from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("batch_id", "ReagentBatch", "id", None)])
        return models.ExperimentAllocation(**record)

    def find_by_batch_id(self, batch_id: int = None) -> List[models.ExperimentAllocation]:
        """Retrieves all experiment allocations associated with a specific batch ID. [mechanical contained-name filter]"""
        criteria = []
        if batch_id is not None:
            criteria.append(('batch_id', 'eq', batch_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.ExperimentAllocation(**row) for row in found], models.ExperimentAllocation)

    def find_by_researcher_email_and_status(self, researcher_email: str = None, status: str = None) -> List[models.ExperimentAllocation]:
        """Retrieves all experiment allocations for a given researcher email with a specific status (e.g., pending or approved). [mechanical text search]"""
        if not researcher_email:
            return []
        query = str(researcher_email).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('researcher_email'), row.get('status')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        return _model_list([models.ExperimentAllocation(**row) for row in result], models.ExperimentAllocation)

    def read_all(self, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> list[models.ExperimentAllocation]:
        """Lists every ExperimentAllocation; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if batch_id is not None:
            criteria.append(('batch_id', 'eq', batch_id))
        if researcher_email is not None:
            criteria.append(('researcher_email', 'eq', researcher_email))
        if vials_allocated is not None:
            criteria.append(('vials_allocated', 'eq', vials_allocated))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.ExperimentAllocation(**r) for r in found]

    def read_one(self, id: int = None) -> models.ExperimentAllocation:
        """Reads one ExperimentAllocation by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.ExperimentAllocation(**record)


class ReagentBatchRepository:
    ENTITY = "ReagentBatch"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> models.ReagentBatch:
        """Creates a new ReagentBatch. [crud:create: STANDARD_CRUD]"""
        values = {}
        if lot_number is not None:
            values['lot_number'] = lot_number
        if chemical_name is not None:
            values['chemical_name'] = chemical_name
        if unit_cost is not None:
            values['unit_cost'] = unit_cost
        if internal_transfer_price is not None:
            values['internal_transfer_price'] = internal_transfer_price
        if vial_count is not None:
            values['vial_count'] = vial_count
        if min_temp_celsius is not None:
            values['min_temp_celsius'] = min_temp_celsius
        if max_temp_celsius is not None:
            values['max_temp_celsius'] = max_temp_celsius
        if storage_unit_id is not None:
            values['storage_unit_id'] = storage_unit_id
        unknown = [k for k in values if k not in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']]
        if unknown:
            raise ValueError(f"cannot create ReagentBatch from {unknown}")
        value = values.get('vial_count')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"vial_count must be numeric, got {value!r}")
            values['vial_count'] = value
        if value is not None and value < 0:
            raise ValueError(f"ReagentBatch.vial_count must be >= 0, got {value!r}")
        value = values.get('internal_transfer_price')
        other = values.get('unit_cost')
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidTransferPricingError(f"ReagentBatch.internal_transfer_price must be > unit_cost, got {value!r} vs {other!r}")
        for unique_field in ['lot_number']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"ReagentBatch with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("storage_unit_id", "StorageUnit", "id", None)])
        return models.ReagentBatch(**record)

    def find_by_lot_number(self, lot_number: str = None) -> models.ReagentBatch:
        """Retrieves a reagent batch by its unique lot number. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if lot_number is not None:
            criteria.append(('lot_number', 'eq', lot_number))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.ReagentBatch(**record)

    def find_by_storage_unit_id(self, storage_unit_id: int = None) -> List[models.ReagentBatch]:
        """Retrieves all reagent batches assigned to a specific storage unit ID. [mechanical contained-name filter]"""
        criteria = []
        if storage_unit_id is not None:
            criteria.append(('storage_unit_id', 'eq', storage_unit_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.ReagentBatch(**row) for row in found], models.ReagentBatch)

    def read_all(self, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> list[models.ReagentBatch]:
        """Lists every ReagentBatch; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if lot_number is not None:
            criteria.append(('lot_number', 'eq', lot_number))
        if chemical_name is not None:
            criteria.append(('chemical_name', 'eq', chemical_name))
        if unit_cost is not None:
            criteria.append(('unit_cost', 'eq', unit_cost))
        if internal_transfer_price is not None:
            criteria.append(('internal_transfer_price', 'eq', internal_transfer_price))
        if vial_count is not None:
            criteria.append(('vial_count', 'eq', vial_count))
        if min_temp_celsius is not None:
            criteria.append(('min_temp_celsius', 'eq', min_temp_celsius))
        if max_temp_celsius is not None:
            criteria.append(('max_temp_celsius', 'eq', max_temp_celsius))
        if storage_unit_id is not None:
            criteria.append(('storage_unit_id', 'eq', storage_unit_id))
        found = self._store.select(self.ENTITY, criteria)
        return [models.ReagentBatch(**r) for r in found]

    def read_one(self, id: int = None) -> models.ReagentBatch:
        """Reads one ReagentBatch by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.ReagentBatch(**record)


class StorageUnitRepository:
    ENTITY = "StorageUnit"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, unit_code: str = None, target_temp_celsius: float = None, max_vials: int = None) -> models.StorageUnit:
        """Creates a new StorageUnit. [crud:create: STANDARD_CRUD]"""
        values = {}
        if unit_code is not None:
            values['unit_code'] = unit_code
        if target_temp_celsius is not None:
            values['target_temp_celsius'] = target_temp_celsius
        if max_vials is not None:
            values['max_vials'] = max_vials
        unknown = [k for k in values if k not in ['id', 'unit_code', 'target_temp_celsius', 'max_vials']]
        if unknown:
            raise ValueError(f"cannot create StorageUnit from {unknown}")
        for unique_field in ['unit_code']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"StorageUnit with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.StorageUnit(**record)

    def find_by_unit_code(self, unit_code: str = None) -> models.StorageUnit:
        """Retrieves a storage unit by its unique unit code. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if unit_code is not None:
            criteria.append(('unit_code', 'eq', unit_code))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.StorageUnit(**record)

    def get_available_vial_capacity(self, storage_unit_id: int = None) -> int:
        """Returns the total available vial capacity in a storage unit after accounting for currently stored batches. [llm-written by server — review]"""
        if storage_unit_id is None:
            return 0
        # Get the storage unit by ID
        unit_record = self._store.get(self.ENTITY, self.PK, storage_unit_id)
        if not unit_record:
            return 0
        max_vials = unit_record.get('max_vials', 0)
        if max_vials <= 0:
            return 0

        # Get all reagent batches assigned to this storage unit
        criteria = [('storage_unit_id', 'eq', storage_unit_id)]
        batch_records = self._store.select(self.ENTITY, criteria)
        total_vials = 0
        for record in batch_records:
            vial_count = record.get('vial_count')
            if vial_count is not None:
                total_vials += vial_count

        # Available capacity is max_vials minus total vials in batches
        return max_vials - total_vials

    def read_all(self, unit_code: str = None, target_temp_celsius: float = None, max_vials: int = None) -> list[models.StorageUnit]:
        """Lists every StorageUnit; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if unit_code is not None:
            criteria.append(('unit_code', 'eq', unit_code))
        if target_temp_celsius is not None:
            criteria.append(('target_temp_celsius', 'eq', target_temp_celsius))
        if max_vials is not None:
            criteria.append(('max_vials', 'eq', max_vials))
        found = self._store.select(self.ENTITY, criteria)
        return [models.StorageUnit(**r) for r in found]

    def read_one(self, id: int = None) -> models.StorageUnit:
        """Reads one StorageUnit by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.StorageUnit(**record)
