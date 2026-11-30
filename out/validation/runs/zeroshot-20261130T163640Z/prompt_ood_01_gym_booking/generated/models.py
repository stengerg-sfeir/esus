"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class Booking:
    id: int = None
    member_id: int = None
    class_id: int = None
    status: str = None
    created_at: datetime.datetime = None
    confirmed_at: Optional[datetime.datetime] = None


@dataclass
class Member:
    id: int = None
    email: str = None
    subscription_status: str = None
    subscription_expiry_date: Optional[datetime.date] = None


@dataclass
class WorkoutClass:
    id: int = None
    class_name: str = None
    max_capacity: int = None
    available_spots: int = None
    schedule_date: datetime.datetime = None
