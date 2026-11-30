"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class AuditLog:
    id: int = None
    event_id: str = None
    payload: str = None
    signature: str = None
    target_url: str = None
    status: str = None
    attempt_number: int = None
    timestamp: datetime.datetime = None
