"""Services. A method with the same name as a repository method delegates
to it; anything else raises NotImplementedError with its work order.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import calendar
import csv
import datetime
import json

import models
import errors
from store import match_criterion


def _holds(actual, operator, expected):
    """Twin of `store._holds`: the operators filter composition reuses."""
    if operator == "eq":
        return actual == expected
    if operator == "ge":
        return actual is not None and actual >= expected
    if operator == "le":
        return actual is not None and actual <= expected
    if operator == "gt":
        return actual is not None and actual > expected
    if operator == "lt":
        return actual is not None and actual < expected
    raise ValueError(f"unknown operator {operator!r}")


def _as_date(value):
    """Accept an ISO string or a date object; return a date or None."""
    if value is None or isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))



class ExperimentAllocationService:

    def __init__(self, repos):
        self._repos = repos


    def create_experiment_allocation(self, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> None:
        """Creates a new ExperimentAllocation. [llm-written by server — review]"""
        batch = self._repos['ReagentBatchRepository'].read_one(batch_id)
        if batch is None:
            raise errors.InsufficientReagentError(f'Reagent batch with id {batch_id} not found')
        if batch.vial_count is not None and vials_allocated > batch.vial_count:
            raise errors.InsufficientReagentError(f'Cannot allocate more vials than available in batch. Requested: {vials_allocated}, Available: {batch.vial_count}')
        new_allocation = self._repos['ExperimentAllocationRepository'].create(batch_id=batch_id, researcher_email=researcher_email, vials_allocated=vials_allocated, status=status)
        if status is None:
            status = 'pending'

    def delete_experiment_allocation(self, id: int = None) -> None:
        """Deletes an existing ExperimentAllocation. [llm-written by server — review]"""
        self._repos['ExperimentAllocationRepository'].delete(id=id)

    def read_all_experiment_allocations(self) -> list[models.ExperimentAllocation]:
        """Lists every ExperimentAllocation. [composes ExperimentAllocationRepository.read_all over READ_ALL]"""
        records = self._repos['ExperimentAllocationRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_experiment_allocation_by_id(self, id: int = None) -> models.ExperimentAllocation | None:
        """Reads one ExperimentAllocation by its key. [mechanical standard read]"""
        return self._repos['ExperimentAllocationRepository'].read_one(id)

    def update_experiment_allocation(self, id: int = None, batch_id: int = None, researcher_email: str = None, vials_allocated: int = None, status: str = None) -> None:
        """Updates an existing ExperimentAllocation. [llm-written by server — review]"""
        record = self._repos['ExperimentAllocationRepository'].update(id=id, batch_id=batch_id, researcher_email=researcher_email, vials_allocated=vials_allocated, status=status)
        if record.status is not None and record.status == 'approved' and (record.vials_allocated is not None):
            batch = self._repos['ReagentBatchRepository'].read_one(batch_id)
            if batch is None:
                raise errors.InsufficientReagentError(f'Reagent batch with id {batch_id} not found')
            if batch.vial_count is not None and record.vials_allocated > batch.vial_count:
                raise errors.InsufficientReagentError(f'Cannot allocate more vials than available in batch. Requested: {record.vials_allocated}, Available: {batch.vial_count}')


class ReagentBatchService:

    def __init__(self, repos):
        self._repos = repos


    def create_reagent_batch(self, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> None:
        """Creates a new ReagentBatch. [llm-written by generator-mechanical-fallback — review]"""
        return self._repos['ReagentBatchRepository'].create(lot_number=lot_number, chemical_name=chemical_name, unit_cost=unit_cost, internal_transfer_price=internal_transfer_price, vial_count=vial_count, min_temp_celsius=min_temp_celsius, max_temp_celsius=max_temp_celsius, storage_unit_id=storage_unit_id)

    def delete_reagent_batch(self, id: int = None) -> None:
        """Deletes an existing ReagentBatch. [llm-written by generator-mechanical-fallback — review]"""
        return self._repos['ReagentBatchRepository'].delete(id=id)

    def read_all_reagent_batches(self) -> list[models.ReagentBatch]:
        """Lists every ReagentBatch. [composes ReagentBatchRepository.read_all over READ_ALL]"""
        records = self._repos['ReagentBatchRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_reagent_batch_by_id(self, id: int = None) -> models.ReagentBatch | None:
        """Reads one ReagentBatch by its key. [mechanical standard read]"""
        return self._repos['ReagentBatchRepository'].read_one(id)

    def update_reagent_batch(self, id: int = None, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> None:
        """Updates an existing ReagentBatch. [llm-written by server — review]"""
        record = self._repos['ReagentBatchRepository'].update(id=id, lot_number=lot_number, chemical_name=chemical_name, unit_cost=unit_cost, internal_transfer_price=internal_transfer_price, vial_count=vial_count, min_temp_celsius=min_temp_celsius, max_temp_celsius=max_temp_celsius, storage_unit_id=storage_unit_id)
        if record.internal_transfer_price is not None and record.unit_cost is not None:
            if record.internal_transfer_price <= record.unit_cost:
                raise errors.InvalidTransferPricingError(f'Internal transfer price must be strictly greater than unit cost. Unit cost: {record.unit_cost}, Internal transfer price: {record.internal_transfer_price}')
        if record.storage_unit_id is not None:
            storage_unit = self._repos['StorageUnitRepository'].read_one(record.storage_unit_id)
            if storage_unit is None:
                raise errors.StorageCapacityExceededError(f'Storage unit with id {record.storage_unit_id} not found')
            if not record.min_temp_celsius <= storage_unit.target_temp_celsius <= record.max_temp_celsius:
                raise errors.TemperatureIncompatibleError(f'Batch temperature range ({record.min_temp_celsius} to {record.max_temp_celsius}) is incompatible with storage unit target temperature {storage_unit.target_temp_celsius}')
            current_vials = 0
            for batch in self._repos['ReagentBatchRepository'].read_all(storage_unit_id=storage_unit.id):
                if batch.vial_count is not None:
                    current_vials += batch.vial_count
            new_vials = current_vials - (batch.vial_count if batch.vial_count is not None else 0) + (record.vial_count if record.vial_count is not None else 0)
            if new_vials > storage_unit.max_vials:
                raise errors.StorageCapacityExceededError(f'Total vials in storage unit {storage_unit.unit_code} would exceed capacity {storage_unit.max_vials}. Current vials: {current_vials}, new vials: {new_vials}')
        if record.vial_count is not None and record.vial_count < 0:
            raise errors.InsufficientReagentError(f'Vial count cannot be negative. New vial count: {record.vial_count}')
        if record.vial_count is not None and record.vial_count < 0:
            raise errors.InsufficientReagentError(f'Vial count cannot be negative. New vial count: {record.vial_count}')
