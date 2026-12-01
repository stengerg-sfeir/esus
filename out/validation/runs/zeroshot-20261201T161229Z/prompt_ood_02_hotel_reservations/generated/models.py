"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class Guest:
    id: int = None
    name: str = None
    email: str = None


@dataclass
class Reservation:
    id: int = None
    guest_email: str = None
    room_number: str = None
    nights: int = None
    status: str = None


@dataclass
class Room:
    id: int = None
    number: str = None
    category: str = None
    rate: float = None
