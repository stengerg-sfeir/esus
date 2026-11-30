"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class ExperimentAllocation:
    id: int = None
    batch_id: int = None
    researcher_email: str = None
    vials_allocated: int = None
    status: str = None


@dataclass
class ReagentBatch:
    id: int = None
    lot_number: str = None
    chemical_name: str = None
    unit_cost: float = None
    internal_transfer_price: float = None
    vial_count: int = None
    min_temp_celsius: float = None
    max_temp_celsius: float = None
    storage_unit_id: Optional[int] = None


@dataclass
class StorageUnit:
    id: int = None
    unit_code: str = None
    target_temp_celsius: float = None
    max_vials: int = None
