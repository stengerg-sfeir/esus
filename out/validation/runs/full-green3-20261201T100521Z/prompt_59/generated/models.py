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
    name: str = None
    email: str = None
    phone: Optional[str] = None


@dataclass
class Discount:
    id: int = None
    name: str = None
    discount_type: str = None
    value: Decimal = None
    applies_to: Optional[str] = None


@dataclass
class Order:
    id: int = None
    customer_id: int = None
    order_date: datetime.datetime = None
    status: str = None
    total_amount: Decimal = None


@dataclass
class OrderLine:
    id: int = None
    order_id: int = None
    product_id: int = None
    quantity: int = None
    unit_price: Decimal = None
    line_total: Decimal = None


@dataclass
class Product:
    id: int = None
    name: str = None
    description: Optional[str] = None
    price: Decimal = None
    stock_quantity: int = None


@dataclass
class Tax:
    id: int = None
    name: str = None
    rate: Decimal = None
    taxable_type: Optional[str] = None
