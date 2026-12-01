"""Data models. The store assigns integer primary keys on insert,
and updates merge only non-None values. Explicit application defaults
from the requirements are preserved on the dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional



@dataclass
class Artwork:
    id: int = None
    catalog_ref: str = None
    title: str = None
    artist_name: str = None
    acquisition_cost: Decimal = None
    asking_price: Decimal = None
    status: str = None
    room_id: Optional[int] = None


@dataclass
class ExhibitionRoom:
    id: int = None
    name: str = None
    floor: int = None
    max_artworks: int = None
