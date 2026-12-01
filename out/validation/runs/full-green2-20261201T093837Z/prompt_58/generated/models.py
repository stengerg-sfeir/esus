"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class Customer:
    id: int = None
    first_name: str = None
    last_name: str = None
    email: str = None
    phone: Optional[str] = None
    created_at: datetime.datetime = None
    updated_at: datetime.datetime = None


@dataclass
class CustomerExternalData:
    id: int = None
    external_data_id: str = None
    last_fetched: datetime.datetime = None
    is_fresh: bool = None
    error_message: Optional[str] = None


@dataclass
class ExternalServiceResponse:
    id: int = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    country: Optional[str] = None
    additional_info: Optional[str] = None
