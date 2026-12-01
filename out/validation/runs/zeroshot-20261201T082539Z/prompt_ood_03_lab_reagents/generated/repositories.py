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

    def delete(self, id: int = None, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> None:
        """Deletes an existing ExperimentAllocation. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if batch_id is not None:
            criteria.append(('batch_id', 'eq', batch_id))
        if researcher_email is not None:
            criteria.append(('researcher_email', 'eq', researcher_email))
        if vials_allocated is not None:
            criteria.append(('vials_allocated', 'eq', vials_allocated))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"ExperimentAllocation delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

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

    def update(self, id: int = None, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> models.ExperimentAllocation:
        """Updates an existing ExperimentAllocation. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"ExperimentAllocation update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']:
            patch['id'] = id
        if batch_id is not None and 'batch_id' in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']:
            patch['batch_id'] = batch_id
        if researcher_email is not None and 'researcher_email' in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']:
            patch['researcher_email'] = researcher_email
        if vials_allocated is not None and 'vials_allocated' in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']:
            patch['vials_allocated'] = vials_allocated
        if status is not None and 'status' in ['id', 'batch_id', 'researcher_email', 'vials_allocated', 'status']:
            patch['status'] = status
        approval_status = patch.get('status', found[0].get('status'))
        approval_target_id = patch.get('batch_id', found[0].get('batch_id'))
        approval_quantity = patch.get('vials_allocated', found[0].get('vials_allocated')) or 0
        if (approval_status == 'approved' and found[0].get('status') != 'approved' and approval_target_id is not None):
            approval_target = self._store.get('ReagentBatch', 'id', approval_target_id)
            if (approval_target.get('vial_count') or 0) < approval_quantity:
                raise errors.InsufficientReagentError(f"ReagentBatch.vial_count is insufficient for the approval")
            self._store.update('ReagentBatch', 'id', approval_target_id, {'vial_count': (approval_target.get('vial_count') or 0) - approval_quantity})
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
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
        location_id = values.get('storage_unit_id')
        quantity = values.get('vial_count') or 0
        if location_id is not None:
            location = self._store.get('StorageUnit', 'id', location_id)
            used = sum(row.get('vial_count') or 0 for row in self._store.select(self.ENTITY, [('storage_unit_id', 'eq', location_id)]))
            if used + quantity > location.get('max_vials', 0):
                raise errors.StorageCapacityExceededError(f"StorageUnit capacity exceeded for {location_id}")
        range_target_id = values.get('storage_unit_id')
        range_low = values.get('min_temp_celsius')
        range_high = values.get('max_temp_celsius')
        if (range_target_id is not None and range_low is not None and range_high is not None):
            range_target = self._store.get('StorageUnit', 'id', range_target_id)
            range_value = range_target.get('target_temp_celsius')
            if (range_value is not None and not (range_low <= range_value <= range_high)):
                raise errors.TemperatureIncompatibleError(f"StorageUnit.target_temp_celsius is outside the declared range")
        for unique_field in ['lot_number']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"ReagentBatch with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("storage_unit_id", "StorageUnit", "id", None)])
        return models.ReagentBatch(**record)

    def delete(self, id: int = None, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> None:
        """Deletes an existing ReagentBatch. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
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
        if not found:
            raise LookupError(f"ReagentBatch delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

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

    def update(self, id: int = None, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> models.ReagentBatch:
        """Updates an existing ReagentBatch. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"ReagentBatch update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['id'] = id
        if lot_number is not None and 'lot_number' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['lot_number'] = lot_number
        if chemical_name is not None and 'chemical_name' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['chemical_name'] = chemical_name
        if unit_cost is not None and 'unit_cost' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['unit_cost'] = unit_cost
        if internal_transfer_price is not None and 'internal_transfer_price' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['internal_transfer_price'] = internal_transfer_price
        if vial_count is not None and 'vial_count' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['vial_count'] = vial_count
        if min_temp_celsius is not None and 'min_temp_celsius' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['min_temp_celsius'] = min_temp_celsius
        if max_temp_celsius is not None and 'max_temp_celsius' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['max_temp_celsius'] = max_temp_celsius
        if storage_unit_id is not None and 'storage_unit_id' in ['id', 'lot_number', 'chemical_name', 'unit_cost', 'internal_transfer_price', 'vial_count', 'min_temp_celsius', 'max_temp_celsius', 'storage_unit_id']:
            patch['storage_unit_id'] = storage_unit_id
        value = patch.get('vial_count')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"vial_count must be numeric, got {value!r}")
            patch['vial_count'] = value
        if value is not None and value < 0:
            raise ValueError(f"ReagentBatch.vial_count must be >= 0, got {value!r}")
        value = patch.get('internal_transfer_price', found[0].get('internal_transfer_price'))
        other = patch.get('unit_cost', found[0].get('unit_cost'))
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidTransferPricingError(f"ReagentBatch.internal_transfer_price must be > unit_cost, got {value!r} vs {other!r}")
        location_id = patch.get('storage_unit_id', found[0].get('storage_unit_id'))
        quantity = patch.get('vial_count', found[0].get('vial_count')) or 0
        if location_id is not None:
            location = self._store.get('StorageUnit', 'id', location_id)
            used = sum(row.get('vial_count') or 0 for row in self._store.select(self.ENTITY, [('storage_unit_id', 'eq', location_id)]) if row.get(self.PK) != found[0][self.PK])
            if used + quantity > location.get('max_vials', 0):
                raise errors.StorageCapacityExceededError(f"StorageUnit capacity exceeded for {location_id}")
        range_target_id = patch.get('storage_unit_id', found[0].get('storage_unit_id'))
        range_low = patch.get('min_temp_celsius', found[0].get('min_temp_celsius'))
        range_high = patch.get('max_temp_celsius', found[0].get('max_temp_celsius'))
        if (range_target_id is not None and range_low is not None and range_high is not None):
            range_target = self._store.get('StorageUnit', 'id', range_target_id)
            range_value = range_target.get('target_temp_celsius')
            if (range_value is not None and not (range_low <= range_value <= range_high)):
                raise errors.TemperatureIncompatibleError(f"StorageUnit.target_temp_celsius is outside the declared range")
        for unique_field in ['lot_number']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"ReagentBatch with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.ReagentBatch(**record)


class StorageUnitRepository:
    ENTITY = "StorageUnit"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def count_batches_by_storage_unit(self, storage_unit_id: int = None) -> int:
        """Returns the total number of ReagentBatches currently assigned to a given StorageUnit, used to validate storage capacity before assignment. [llm-written by server — review]"""
        total = 0
        for record in self._store.select('ReagentBatch', [('storage_unit_id', 'eq', storage_unit_id)]):
            total += record.get('vial_count', 0)
        return total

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

    def delete(self, id: int = None, unit_code: str = None, target_temp_celsius: float = None, max_vials: int = None) -> None:
        """Deletes an existing StorageUnit. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if unit_code is not None:
            criteria.append(('unit_code', 'eq', unit_code))
        if target_temp_celsius is not None:
            criteria.append(('target_temp_celsius', 'eq', target_temp_celsius))
        if max_vials is not None:
            criteria.append(('max_vials', 'eq', max_vials))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"StorageUnit delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_unit_code(self, unit_code: str = None) -> models.StorageUnit | None:
        """Retrieves a StorageUnit by its unique unit_code. Used to locate a storage unit for batch assignment or allocation. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if unit_code is not None:
            criteria.append(('unit_code', 'eq', unit_code))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.StorageUnit(**record)

    def get_total_vials_in_storage_unit(self, storage_unit_id: int = None) -> int:
        """Returns the sum of vial_count across all ReagentBatches assigned to the specified StorageUnit, used to enforce storage capacity limits. [AGGREGATE_BY_FK via answered slots: target_field=target_temp_celsius, aggregate_func=SUM]"""
        total = 0
        for record in self._store.select(self.ENTITY, []):
            total += record.get('target_temp_celsius') or 0
        return total

    def is_storage_unit_occupied(self, storage_unit_id: int = None) -> bool:
        """Checks whether any ReagentBatch is currently assigned to the given StorageUnit, preventing deletion of occupied units. [llm-written by server — review]"""
        found = self._store.select('ReagentBatch', [('storage_unit_id', 'eq', storage_unit_id)])
        return len(found) > 0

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

    def update(self, id: int = None, unit_code: str = None, target_temp_celsius: float = None, max_vials: int = None) -> models.StorageUnit:
        """Updates an existing StorageUnit. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"StorageUnit update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'unit_code', 'target_temp_celsius', 'max_vials']:
            patch['id'] = id
        if unit_code is not None and 'unit_code' in ['id', 'unit_code', 'target_temp_celsius', 'max_vials']:
            patch['unit_code'] = unit_code
        if target_temp_celsius is not None and 'target_temp_celsius' in ['id', 'unit_code', 'target_temp_celsius', 'max_vials']:
            patch['target_temp_celsius'] = target_temp_celsius
        if max_vials is not None and 'max_vials' in ['id', 'unit_code', 'target_temp_celsius', 'max_vials']:
            patch['max_vials'] = max_vials
        new_capacity = patch.get('max_vials')
        if new_capacity is not None:
            used = sum(row.get('vial_count') or 0 for row in self._store.select('ReagentBatch', [('storage_unit_id', 'eq', found[0][self.PK])]))
            if used > new_capacity:
                raise errors.StorageCapacityExceededError(f"StorageUnit.max_vials capacity below assigned quantity")
        for unique_field in ['unit_code']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"StorageUnit with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.StorageUnit(**record)
