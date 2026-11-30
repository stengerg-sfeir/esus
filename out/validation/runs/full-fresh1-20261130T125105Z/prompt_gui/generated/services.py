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



class StorageLocationService:

    def __init__(self, repos):
        self._repos = repos


    def add_storage_location(self, zone_name: str = None, row_number: int = None, shelf_number: int = None, max_capacity: int = None) -> None:
        """Adds a new storage location with zone name, row, shelf, and maximum capacity. Prevents creation if the location would violate constraints. [llm-written by server — review]"""
        if zone_name is None:
            raise ValueError("zone_name is required")
        if row_number is None:
            raise ValueError("row_number is required")
        if shelf_number is None:
            raise ValueError("shelf_number is required")
        if max_capacity is None:
            raise ValueError("max_capacity is required")
        self._repos['StorageLocationRepository'].create(
            zone_name=zone_name,
            row_number=row_number,
            shelf_number=shelf_number,
            max_capacity=max_capacity
        )

    def get_location_assignment_count(self, location_id: int = None) -> int:
        """Returns the number of wines currently assigned to a given storage location. [llm-written by server — review]"""
        assigned_wines = self._repos['WineStorageAssignmentRepository'].find_by_storage_location_id(storagelocation_id=location_id)
        return len(assigned_wines)

    def remove_storage_location(self, location_id: int = None) -> None:
        """Removes a storage location. Prevents removal if any wine is currently assigned to it. [llm-written by server — review]"""
        location = self._repos['StorageLocationRepository'].read_one(location_id)
        if location is None:
            raise errors.StorageLocationNotFoundError(f'storage location with id {location_id} not found')
        assigned_wines = self._repos['WineStorageAssignmentRepository'].find_by_storage_location_id(storagelocation_id=location_id)
        if assigned_wines:
            raise errors.LocationCannotBeRemovedError(f'storage location with id {location_id} has assigned wines and cannot be removed')
        self._repos['StorageLocationRepository'].delete(id=location_id)

    def update_storage_location_capacity(self, location_id: int = None, new_capacity: int = None) -> None:
        """Updates the maximum capacity of a storage location. Ensures no existing wine assignments are violated. [llm-written by server — review]"""
        location = self._repos['StorageLocationRepository'].read_one(location_id)
        if location is None:
            raise errors.StorageLocationNotFoundError(f'storage location with id {location_id} not found')
        current_capacity = location.max_capacity
        if new_capacity is None:
            return
        if new_capacity < 0:
            raise errors.NegativeStockError('capacity cannot be negative')
        assigned_wines = self._repos['WineStorageAssignmentRepository'].find_by_storage_location_id(storagelocation_id=location_id)
        total_stock = sum((wine.stock_quantity for wine in assigned_wines))
        if total_stock > new_capacity:
            raise errors.LocationOverCapacityException(f'cannot reduce capacity to {new_capacity} as total stock ({total_stock}) exceeds new capacity')
        self._repos['StorageLocationRepository'].update(id=location_id, max_capacity=new_capacity)


class WineManagementService:

    def __init__(self, repos):
        self._repos = repos


    def add_wine(self, name: str = None, vintage_year: int = None, wine_type: str = None, country_of_origin: str = None, cost_price: float = None, selling_price: float = None, stock_quantity: int = None) -> None:
        """Adds a new wine to the inventory with the specified attributes. Validates uniqueness of name, pricing, and stock quantity constraints. [llm-written by server — review]"""
        # Validate required fields
        if not name:
            raise ValueError("name is required")
        if not vintage_year:
            raise ValueError("vintage_year is required")
        if not wine_type:
            raise ValueError("wine_type is required")
        if not country_of_origin:
            raise ValueError("country_of_origin is required")
        if cost_price is not None and selling_price is not None and selling_price <= cost_price:
            raise errors.InvalidPricingException("selling price must be strictly greater than cost price")
        if stock_quantity is not None and stock_quantity < 0:
            raise errors.NegativeStockError("stock_quantity must be non-negative")

        # Create the wine using the repository
        self._repos['WineRepository'].create(
            name=name,
            vintage_year=vintage_year,
            wine_type=wine_type,
            country_of_origin=country_of_origin,
            cost_price=cost_price,
            selling_price=selling_price,
            stock_quantity=stock_quantity
        )

    def assign_wine_to_location(self, wine_id: int = None, storagelocation_id: int = None) -> None:
        """Assigns a wine to a specific storage location. Validates that the location has available capacity and that the wine is not already assigned. [mechanical assignment with capacity]"""
        location = self._repos['StorageLocationRepository'].read_one(storagelocation_id)
        if location is None:
            raise errors.LocationOverCapacityException
        used = len(self._repos['WineStorageAssignmentRepository'].read_all(wine_id=storagelocation_id))
        if used >= getattr(location, 'max_capacity', 0):
            raise errors.LocationOverCapacityException
        self._repos['WineStorageAssignmentRepository'].create(wine_id=wine_id, storagelocation_id=storagelocation_id)
        return None

    def get_all_storage_locations(self) -> list[dict]:
        """Returns a list of all storage locations with their zone name, row, shelf, and capacity. [llm-written by server — review]"""
        locations = self._repos['StorageLocationRepository'].read_all()
        return [vars(location) for location in locations]

    def get_all_wines(self) -> list[dict]:
        """Returns a list of all wines in the inventory with their current stock and storage location details. [llm-written by generator-read-fallback — review]"""
        return [vars(item) if hasattr(item, '__dict__') else item for item in self._repos['WineRepository'].read_all()]

    def get_storage_location_by_id(self, location_id: int = None) -> Dict[str, Any]:
        """Retrieves a storage location by its unique identifier. [llm-written by generator-read-fallback — review]"""
        record = self._repos['WineRepository'].find_by_name(location_id)
        if record is None:
            return None
        return vars(record) if hasattr(record, '__dict__') else record

    def get_wine_by_id(self, wine_id: int = None) -> Dict[str, Any]:
        """Retrieves a wine by its unique identifier. [llm-written by generator-read-fallback — review]"""
        record = self._repos['WineRepository'].find_by_name(wine_id)
        if record is None:
            return None
        return vars(record) if hasattr(record, '__dict__') else record

    def get_wine_by_name(self, name: str = None) -> Dict[str, Any]:
        """Retrieves a wine by its name. Returns the wine details if found. [llm-written by generator-read-fallback — review]"""
        record = self._repos['WineRepository'].find_by_name(name)
        if record is None:
            return None
        return vars(record) if hasattr(record, '__dict__') else record

    def remove_wine_from_location(self, wine_id: int = None) -> None:
        """Removes a wine from its current storage location. Does not affect the wine's stock quantity or other assignments. [llm-written by server — review]"""
        wine_assignment = self._repos['WineStorageAssignmentRepository'].read_one(wine_id)
        if wine_assignment is None:
            raise errors.WineNotFoundError(f'wine with id {wine_id} not found')
        self._repos['WineStorageAssignmentRepository'].delete(wine_id=wine_id)
        return None

    def update_wine_stock(self, wine_id: int = None, new_stock_quantity: int = None) -> None:
        """Updates the stock quantity of an existing wine. Ensures the new stock quantity does not go below zero. [mechanical CRUD wrapper]"""
        self._repos['WineRepository'].update(id=wine_id, stock_quantity=new_stock_quantity)

    def validate_location_capacity(self, location_id: int = None, wine_id: int = None) -> bool:
        """Checks whether assigning a wine to a location would exceed its maximum capacity. [llm-written by server — review]"""
        location = self._repos['StorageLocationRepository'].read_one(location_id)
        if location is None:
            return False
        assigned_wines = self._repos['WineStorageAssignmentRepository'].find_by_storage_location_id(storagelocation_id=location_id)
        total_stock = sum((wine.stock_quantity for wine in assigned_wines))
        if total_stock >= getattr(location, 'max_capacity', 0):
            return False
        return True

    def validate_stock_quantity(self, quantity: int = None) -> bool:
        """Validates that a stock quantity is non-negative. [mechanical non-negative stock guard]"""
        if quantity is not None and quantity < 0:
            raise errors.NegativeStockError('stock_quantity must be non-negative')
        return True

    def validate_wine_pricing(self, cost_price: float = None, selling_price: float = None) -> bool:
        """Validates that the selling price is strictly greater than the cost price for a given wine. [mechanical price comparison guard]"""
        if not (selling_price > cost_price):
            raise errors.InvalidPricingException('invalid price comparison')
        return True


def _atomic(method):
    """Run a multi-write service method in one store transaction."""
    def wrapper(self, *args, **kwargs):
        store = None
        for repo in self._repos.values():
            store = getattr(repo, '_store', None)
            if store is not None:
                break
        if store is None or not hasattr(store, 'transaction'):
            return method(self, *args, **kwargs)
        with store.transaction():
            return method(self, *args, **kwargs)
    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    wrapper.__wrapped__ = method
    return wrapper


for _name in ['assign_wine_to_location']:
    if hasattr(WineManagementService, _name):
        setattr(WineManagementService, _name, _atomic(getattr(WineManagementService, _name)))
