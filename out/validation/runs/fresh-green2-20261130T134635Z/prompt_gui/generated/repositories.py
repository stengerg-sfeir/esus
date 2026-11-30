"""Repositories over an in-memory Store, one class per persistence port.

CRUD, reads and filters run for real. Anything else raises
NotImplementedError with its work order — an aggregate or guard body
is specified by its pattern, not invented here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import datetime

import models
import errors
from store import Store, match_criterion


def _record_values(data, field_names):
    """A dataclass or dict entity argument as a `{field: value}` dict."""
    if data is None:
        return {}
    if isinstance(data, dict):
        return {name: data.get(name) for name in field_names}
    return {name: getattr(data, name, None) for name in field_names}


def _model_list(records, model_cls):
    """Model objects from records, deduplicated by stable id."""
    out = []
    seen = set()
    if records is None:
        records = []
    elif isinstance(records, dict) or isinstance(records, (str, bytes)) \
            or not hasattr(records, '__iter__'):
        records = [records]
    for record in records:
        if isinstance(record, dict):
            key = record.get('id')
            item = model_cls(**record)
        else:
            key = getattr(record, 'id', None)
            item = record
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(item)
    return out



class StorageLocationRepository:
    ENTITY = "StorageLocation"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, zone_name: str = None, row_number: int = None, shelf_number: int = None, max_capacity: int = None) -> models.StorageLocation:
        """Creates a new StorageLocation. [crud:create: STANDARD_CRUD]"""
        values = {}
        if zone_name is not None:
            values['zone_name'] = zone_name
        if row_number is not None:
            values['row_number'] = row_number
        if shelf_number is not None:
            values['shelf_number'] = shelf_number
        if max_capacity is not None:
            values['max_capacity'] = max_capacity
        unknown = [k for k in values if k not in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']]
        if unknown:
            raise ValueError(f"cannot create StorageLocation from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.StorageLocation(**record)

    def delete(self, id: int = None, zone_name: str = None, row_number: int = None, shelf_number: int = None, max_capacity: int = None) -> None:
        """Deletes an existing StorageLocation. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if zone_name is not None:
            criteria.append(('zone_name', 'eq', zone_name))
        if row_number is not None:
            criteria.append(('row_number', 'eq', row_number))
        if shelf_number is not None:
            criteria.append(('shelf_number', 'eq', shelf_number))
        if max_capacity is not None:
            criteria.append(('max_capacity', 'eq', max_capacity))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.StorageLocationNotFoundError(f"StorageLocation delete matched no records")
        for record in found:
            if self._store.select('WineStorageAssignment', [('storagelocation_id', 'eq', record[self.PK])]):
                raise ValueError(f"StorageLocation is still assigned to WineStorageAssignment records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, zone_name: str = None, row_number: int = None, shelf_number: int = None, max_capacity: int = None) -> list[models.StorageLocation]:
        """Lists every StorageLocation; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if zone_name is not None:
            criteria.append(('zone_name', 'eq', zone_name))
        if row_number is not None:
            criteria.append(('row_number', 'eq', row_number))
        if shelf_number is not None:
            criteria.append(('shelf_number', 'eq', shelf_number))
        if max_capacity is not None:
            criteria.append(('max_capacity', 'eq', max_capacity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.StorageLocation(**r) for r in found]

    def read_one(self, id: int = None) -> models.StorageLocation:
        """Reads one StorageLocation by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.StorageLocationNotFoundError)
        return models.StorageLocation(**record)

    def update(self, id: int = None, zone_name: str = None, row_number: int = None, shelf_number: int = None, max_capacity: int = None) -> models.StorageLocation:
        """Updates an existing StorageLocation. [crud:update: name-only: step F never saw this method]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.StorageLocationNotFoundError(f"StorageLocation update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']:
            patch['id'] = id
        if zone_name is not None and 'zone_name' in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']:
            patch['zone_name'] = zone_name
        if row_number is not None and 'row_number' in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']:
            patch['row_number'] = row_number
        if shelf_number is not None and 'shelf_number' in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']:
            patch['shelf_number'] = shelf_number
        if max_capacity is not None and 'max_capacity' in ['id', 'zone_name', 'row_number', 'shelf_number', 'max_capacity']:
            patch['max_capacity'] = max_capacity
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.StorageLocationNotFoundError)
        return models.StorageLocation(**record)


class WineRepository:
    ENTITY = "Wine"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, vintage_year: int = None, wine_type: str = None, country_of_origin: str = None, cost_price: int = None, selling_price: int = None, stock_quantity: int = None) -> models.Wine:
        """Creates a new Wine. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if vintage_year is not None:
            values['vintage_year'] = vintage_year
        if wine_type is not None:
            values['wine_type'] = wine_type
        if country_of_origin is not None:
            values['country_of_origin'] = country_of_origin
        if cost_price is not None:
            values['cost_price'] = cost_price
        if selling_price is not None:
            values['selling_price'] = selling_price
        if stock_quantity is not None:
            values['stock_quantity'] = stock_quantity
        unknown = [k for k in values if k not in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']]
        if unknown:
            raise ValueError(f"cannot create Wine from {unknown}")
        value = values.get('stock_quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"stock_quantity must be numeric, got {value!r}")
            values['stock_quantity'] = value
        if value is not None and value < 0:
            raise errors.NegativeStockError(f"Wine.stock_quantity must be >= 0, got {value!r}")
        value = values.get('selling_price')
        other = values.get('cost_price')
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidPricingException(f"Wine.selling_price must be > cost_price, got {value!r} vs {other!r}")
        for unique_field in ['name']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise errors.DuplicateWineNameError(f"Wine with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Wine(**record)

    def delete(self, id: int = None, name: str = None, vintage_year: int = None, wine_type: str = None, country_of_origin: str = None, cost_price: int = None, selling_price: int = None, stock_quantity: int = None) -> None:
        """Deletes an existing Wine. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if vintage_year is not None:
            criteria.append(('vintage_year', 'eq', vintage_year))
        if wine_type is not None:
            criteria.append(('wine_type', 'eq', wine_type))
        if country_of_origin is not None:
            criteria.append(('country_of_origin', 'eq', country_of_origin))
        if cost_price is not None:
            criteria.append(('cost_price', 'eq', cost_price))
        if selling_price is not None:
            criteria.append(('selling_price', 'eq', selling_price))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.WineNotFoundError(f"Wine delete matched no records")
        for record in found:
            if self._store.select('WineStorageAssignment', [('wine_id', 'eq', record[self.PK])]):
                raise ValueError(f"Wine is still assigned to WineStorageAssignment records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_country_of_origin(self, country_of_origin: str = None) -> list[models.Wine]:
        """Retrieves all wines originating from a specific country, supporting regional inventory tracking. [mechanical contained-name filter]"""
        criteria = []
        if country_of_origin is not None:
            criteria.append(('country_of_origin', 'eq', country_of_origin))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Wine(**row) for row in found], models.Wine)

    def find_by_name(self, name: str = None) -> models.Wine | None:
        """Retrieves a wine by its unique name, ensuring name uniqueness and returning the full wine record. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.WineNotFoundError(f"Wine lookup matched {len(found)} records")
        record = found[0]
        return models.Wine(**record)

    def find_by_vintage_year(self, vintage_year: int = None) -> list[models.Wine]:
        """Retrieves all wines from a specific vintage year, useful for filtering by vintage. [mechanical contained-name filter]"""
        criteria = []
        if vintage_year is not None:
            criteria.append(('vintage_year', 'eq', vintage_year))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Wine(**row) for row in found], models.Wine)

    def find_by_wine_type(self, wine_type: str = None) -> list[models.Wine]:
        """Retrieves all wines of a specific type (e.g., red, white), enabling type-based filtering. [mechanical contained-name filter]"""
        criteria = []
        if wine_type is not None:
            criteria.append(('wine_type', 'eq', wine_type))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Wine(**row) for row in found], models.Wine)

    def read_all(self, name: str = None, vintage_year: int = None, wine_type: str = None, country_of_origin: str = None, cost_price: int = None, selling_price: int = None, stock_quantity: int = None) -> list[models.Wine]:
        """Lists every Wine; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if vintage_year is not None:
            criteria.append(('vintage_year', 'eq', vintage_year))
        if wine_type is not None:
            criteria.append(('wine_type', 'eq', wine_type))
        if country_of_origin is not None:
            criteria.append(('country_of_origin', 'eq', country_of_origin))
        if cost_price is not None:
            criteria.append(('cost_price', 'eq', cost_price))
        if selling_price is not None:
            criteria.append(('selling_price', 'eq', selling_price))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Wine(**r) for r in found]

    def read_one(self, id: int = None) -> models.Wine:
        """Reads one Wine by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.WineNotFoundError)
        return models.Wine(**record)

    def update(self, id: int = None, name: str = None, vintage_year: int = None, wine_type: str = None, country_of_origin: str = None, cost_price: int = None, selling_price: int = None, stock_quantity: int = None) -> models.Wine:
        """Updates an existing Wine. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.WineNotFoundError(f"Wine update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['name'] = name
        if vintage_year is not None and 'vintage_year' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['vintage_year'] = vintage_year
        if wine_type is not None and 'wine_type' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['wine_type'] = wine_type
        if country_of_origin is not None and 'country_of_origin' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['country_of_origin'] = country_of_origin
        if cost_price is not None and 'cost_price' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['cost_price'] = cost_price
        if selling_price is not None and 'selling_price' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['selling_price'] = selling_price
        if stock_quantity is not None and 'stock_quantity' in ['id', 'name', 'vintage_year', 'wine_type', 'country_of_origin', 'cost_price', 'selling_price', 'stock_quantity']:
            patch['stock_quantity'] = stock_quantity
        value = patch.get('stock_quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"stock_quantity must be numeric, got {value!r}")
            patch['stock_quantity'] = value
        if value is not None and value < 0:
            raise errors.NegativeStockError(f"Wine.stock_quantity must be >= 0, got {value!r}")
        value = patch.get('selling_price', found[0].get('selling_price'))
        other = patch.get('cost_price', found[0].get('cost_price'))
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidPricingException(f"Wine.selling_price must be > cost_price, got {value!r} vs {other!r}")
        for unique_field in ['name']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise errors.DuplicateWineNameError(f"Wine with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.WineNotFoundError)
        return models.Wine(**record)


class WineStorageAssignmentRepository:
    ENTITY = "WineStorageAssignment"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def count_wines_in_location(self) -> int:
        """Returns the total number of wines currently assigned to a given storage location, used for capacity monitoring. [llm-written by server — review]"""
        wines_in_location = self._store.select(self.ENTITY, [])
        count = 0
        for record in wines_in_location:
            if record.get('storagelocation_id') is not None:
                count += 1
        return count

    def create(self, wine_id: int = None, storagelocation_id: int = None) -> models.WineStorageAssignment:
        """Creates a new WineStorageAssignment. [crud:create: STANDARD_CRUD]"""
        values = {}
        if wine_id is not None:
            values['wine_id'] = wine_id
        if storagelocation_id is not None:
            values['storagelocation_id'] = storagelocation_id
        unknown = [k for k in values if k not in ['id', 'wine_id', 'storagelocation_id']]
        if unknown:
            raise ValueError(f"cannot create WineStorageAssignment from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("wine_id", "Wine", "id", errors.WineNotFoundError), ("storagelocation_id", "StorageLocation", "id", errors.StorageLocationNotFoundError)])
        return models.WineStorageAssignment(**record)

    def delete(self, id: int = None, wine_id: int = None, storagelocation_id: int = None) -> None:
        """Deletes an existing WineStorageAssignment. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if wine_id is not None:
            criteria.append(('wine_id', 'eq', wine_id))
        if storagelocation_id is not None:
            criteria.append(('storagelocation_id', 'eq', storagelocation_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"WineStorageAssignment delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_by_storage_location_id(self, storagelocation_id: int = None) -> list[models.Wine]:
        """Retrieves all wines currently assigned to a specific storage location, supporting location-level stock audits. [mechanical contained-name filter]"""
        criteria = []
        if storagelocation_id is not None:
            criteria.append(('storagelocation_id', 'eq', storagelocation_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.WineStorageAssignment(**row) for row in found], models.WineStorageAssignment)

    def find_by_wine_id(self, wine_id: int = None) -> models.StorageLocation | None:
        """Retrieves the storage location assigned to a specific wine by wine ID, enabling location tracking. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if wine_id is not None:
            criteria.append(('wine_id', 'eq', wine_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.WineStorageAssignment(**record)

    def read_all(self, wine_id: int = None, storagelocation_id: int = None) -> list[models.WineStorageAssignment]:
        """Lists every WineStorageAssignment; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if wine_id is not None:
            criteria.append(('wine_id', 'eq', wine_id))
        if storagelocation_id is not None:
            criteria.append(('storagelocation_id', 'eq', storagelocation_id))
        found = self._store.select(self.ENTITY, criteria)
        return [models.WineStorageAssignment(**r) for r in found]

    def read_one(self, id: int = None) -> models.WineStorageAssignment:
        """Reads one WineStorageAssignment by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.WineStorageAssignment(**record)

    def update(self, id: int = None, wine_id: int = None, storagelocation_id: int = None) -> models.WineStorageAssignment:
        """Updates an existing WineStorageAssignment. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"WineStorageAssignment update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'wine_id', 'storagelocation_id']:
            patch['id'] = id
        if wine_id is not None and 'wine_id' in ['id', 'wine_id', 'storagelocation_id']:
            patch['wine_id'] = wine_id
        if storagelocation_id is not None and 'storagelocation_id' in ['id', 'wine_id', 'storagelocation_id']:
            patch['storagelocation_id'] = storagelocation_id
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.WineStorageAssignment(**record)
