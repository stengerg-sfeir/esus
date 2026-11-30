"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class Category:
    id: int = None
    category_name: str = None
    description: Optional[str] = None


@dataclass
class Product:
    id: int = None
    sku: str = None
    category_id: int = None
    product_name: str = None
    created_at: datetime.datetime = None
    updated_at: datetime.datetime = None
