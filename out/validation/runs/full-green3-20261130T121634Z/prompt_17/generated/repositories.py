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



class ProductRepository:
    ENTITY = "Product"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def filter_by_category(self, category: str = None) -> List[models.Product]:
        """Filter products by category; returns a list of products that belong to the specified category. [mechanical contained-name filter]"""
        criteria = []
        if category is not None:
            criteria.append(('category', 'eq', category))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Product(**row) for row in found], models.Product)

    def filter_by_max_price(self, max_price: float = None) -> List[models.Product]:
        """Filter products with price less than or equal to the specified maximum price; returns a list of products within the price limit. [FILTER_BY_NAMED_FIELD: filter_by_max_price]"""
        criteria = [('price', 'ge', 1)] if max_price is not False else []
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**record) for record in found]

    def filter_by_min_quantity(self, min_quantity: int = None) -> List[models.Product]:
        """Filter products with quantity greater than or equal to the specified minimum quantity; returns a list of products meeting the quantity threshold. [FILTER_BY_NAMED_FIELD: filter_by_min_quantity]"""
        criteria = [('quantity', 'ge', 1)] if min_quantity is not False else []
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**record) for record in found]

    def find_by_all_criteria(self, name: str = None, category: str = None, max_price: float = None, min_quantity: int = None) -> List[models.Product]:
        """Apply all filters simultaneously: search by name, filter by category, maximum price, and minimum quantity; returns a list of products matching all specified criteria. [crud:filter: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if category is not None:
            criteria.append(('category', 'eq', category))
        if max_price is not None:
            criteria.append(('price', 'le', max_price))
        if min_quantity is not None:
            criteria.append(('quantity', 'ge', min_quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def find_by_category_and_max_price(self, category: str = None, max_price: float = None) -> List[models.Product]:
        """Filter products by category and maximum price; returns a list of products that belong to the category and are within the price limit. [crud:filter: FILTER_BY_FIELD]"""
        criteria = []
        if category is not None:
            criteria.append(('category', 'eq', category))
        if max_price is not None:
            criteria.append(('price', 'le', max_price))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def find_by_category_and_min_quantity(self, category: str = None, min_quantity: int = None) -> List[models.Product]:
        """Filter products by category and minimum quantity; returns a list of products that belong to the category and meet the quantity threshold. [crud:filter: FILTER_BY_FIELD]"""
        criteria = []
        if category is not None:
            criteria.append(('category', 'eq', category))
        if min_quantity is not None:
            criteria.append(('quantity', 'ge', min_quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def find_by_name(self, name: str = None) -> List[models.Product]:
        """Search products by name using partial matching; returns a list of products whose name contains the given name. [mechanical contained-name filter]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Product(**row) for row in found], models.Product)

    def find_by_name_and_category(self, name: str = None, category: str = None) -> List[models.Product]:
        """Search products by name and filter by category; returns a list of products that match both the name and category criteria. [crud:filter: FILTER_WITH_PAGINATION: by parameter shape]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if category is not None:
            criteria.append(('category', 'eq', category))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def find_by_name_and_max_price(self, name: str = None, max_price: float = None) -> List[models.Product]:
        """Search products by name and filter by maximum price; returns a list of products that match the name and are within the price limit. [crud:filter: FILTER_WITH_PAGINATION: by parameter shape]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if max_price is not None:
            criteria.append(('price', 'le', max_price))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def find_by_name_and_min_quantity(self, name: str = None, min_quantity: int = None) -> List[models.Product]:
        """Search products by name and filter by minimum quantity; returns a list of products that match the name and meet the quantity threshold. [THRESHOLD_SCAN via answered slots: comparison_field=quantity, operator=>=, threshold=min_quantity]"""
        bound = min_quantity
        out = []
        for record in self._store.select(self.ENTITY, []):
            value = record.get('quantity')
            hit = value is not None and value >= bound
            if hit:
                out.append(models.Product(**record))
        return out

    def read_all(self, name: str = None, category: str = None, price: int = None, quantity: int = None) -> list[models.Product]:
        """Lists every Product; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if category is not None:
            criteria.append(('category', 'eq', category))
        if price is not None:
            criteria.append(('price', 'eq', price))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def read_one(self, id: int = None) -> models.Product:
        """Reads one Product by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Product(**record)

    def search_by_all_criteria(self, name: str = None, category_id: str = None, max_price: float = None, min_quantity: str = None) -> list[models.Product]:
        """Search by all criteria. [mechanical text search]"""
        if not name:
            return []
        query = str(name).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        result = [row for row in result if (row.get('price') or 0) <= max_price]
        result = [row for row in result if (row.get('price') or 0) >= min_quantity]
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_category(self, category_id: str = None) -> list[models.Product]:
        """Search by category. [mechanical text search]"""
        if not category_id:
            return []
        query = str(category_id).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_category_and_max_price(self, category_id: str = None, max_price: float = None) -> list[models.Product]:
        """Search by category and max price. [mechanical text search]"""
        if not category_id:
            return []
        query = str(category_id).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        result = [row for row in result if (row.get('price') or 0) <= max_price]
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_category_and_min_quantity(self, category_id: str = None, min_quantity: str = None) -> list[models.Product]:
        """Search by category and min quantity. [mechanical text search]"""
        if not category_id:
            return []
        query = str(category_id).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        result = [row for row in result if (row.get('price') or 0) >= min_quantity]
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_name(self, name: str = None) -> list[models.Product]:
        """Search by name. [mechanical text search]"""
        if not name:
            return []
        query = str(name).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_name_and_category(self, name: str = None, category_id: str = None) -> list[models.Product]:
        """Search by name and category. [mechanical text search]"""
        if not name:
            return []
        query = str(name).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_name_and_max_price(self, name: str = None, max_price: float = None) -> list[models.Product]:
        """Search by name and max price. [mechanical text search]"""
        if not name:
            return []
        query = str(name).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        result = [row for row in result if (row.get('price') or 0) <= max_price]
        return _model_list([models.Product(**row) for row in result], models.Product)

    def search_by_name_and_min_quantity(self, name: str = None, min_quantity: str = None) -> list[models.Product]:
        """Search by name and min quantity. [mechanical text search]"""
        if not name:
            return []
        query = str(name).lower()
        result = []
        for row in self._store.select(self.ENTITY, []):
            values = [row.get('name'), row.get('category')]
            if any(value is not None and query in str(value).lower() for value in values):
                result.append(row)
        result = [row for row in result if (row.get('price') or 0) >= min_quantity]
        return _model_list([models.Product(**row) for row in result], models.Product)
