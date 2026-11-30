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
        if batch_id is None:
            raise ValueError('batch_id is required')
        if researcher_email is None:
            raise ValueError('researcher_email is required')
        if vials_allocated is None:
            raise ValueError('vials_allocated is required')
        if status is None:
            status = 'pending'
        self._repos['ExperimentAllocationRepository'].create(batch_id=batch_id, researcher_email=researcher_email, vials_allocated=vials_allocated, status=status)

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


class ReagentBatchService:

    def __init__(self, repos):
        self._repos = repos


    def create_reagent_batch(self, lot_number: str = None, chemical_name: str = None, unit_cost: float = None, internal_transfer_price: float = None, vial_count: int = None, min_temp_celsius: float = None, max_temp_celsius: float = None, storage_unit_id: int = None) -> None:
        """Creates a new ReagentBatch. [llm-written by server — review]"""
        if lot_number is None:
            raise ValueError('lot_number is required')
        if unit_cost is None:
            raise ValueError('unit_cost is required')
        if vial_count is None:
            raise ValueError('vial_count is required')
        if min_temp_celsius is None:
            raise ValueError('min_temp_celsius is required')
        if max_temp_celsius is None:
            raise ValueError('max_temp_celsius is required')
        if internal_transfer_price is not None and internal_transfer_price <= unit_cost:
            raise errors.InvalidTransferPricingError()
        if storage_unit_id is not None:
            storage_unit = self._repos['StorageUnitRepository'].read_one(storage_unit_id)
            if storage_unit is None:
                raise errors.StorageCapacityExceededError()
            if not min_temp_celsius <= storage_unit.target_temp_celsius <= max_temp_celsius:
                raise errors.TemperatureIncompatibleError()
            existing_batches = self._repos['ReagentBatchRepository'].find_by_storage_unit_id(storage_unit_id)
            total_vials = sum((batch.vial_count for batch in existing_batches))
            if total_vials + vial_count > storage_unit.max_vials:
                raise errors.StorageCapacityExceededError()
        new_batch = self._repos['ReagentBatchRepository'].create(lot_number=lot_number, chemical_name=chemical_name, unit_cost=unit_cost, internal_transfer_price=internal_transfer_price, vial_count=vial_count, min_temp_celsius=min_temp_celsius, max_temp_celsius=max_temp_celsius, storage_unit_id=storage_unit_id)
        pass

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
