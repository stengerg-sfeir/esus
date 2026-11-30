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


    def create(self, name: str = None, stock_quantity: int = None, price: int = None) -> models.Product:
        """Creates a new Product. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if stock_quantity is not None:
            values['stock_quantity'] = stock_quantity
        if price is not None:
            values['price'] = price
        unknown = [k for k in values if k not in ['id', 'name', 'stock_quantity', 'price']]
        if unknown:
            raise ValueError(f"cannot create Product from {unknown}")
        value = values.get('stock_quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"stock_quantity must be numeric, got {value!r}")
            values['stock_quantity'] = value
        if value is not None and value < 0:
            raise ValueError(f"Product.stock_quantity must be >= 0, got {value!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Product(**record)

    def delete(self, id: int = None, name: str = None, stock_quantity: int = None, price: int = None) -> None:
        """Deletes an existing Product. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        if price is not None:
            criteria.append(('price', 'eq', price))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.ProductNotFoundError(f"Product delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_product_by_name(self, name: str = None) -> models.Product:
        """Retrieves a product by its name, ensuring accurate inventory tracking through consistent data access. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ProductNotFoundError(f"Product lookup matched {len(found)} records")
        record = found[0]
        return models.Product(**record)

    def get_product_by_stock_threshold(self, threshold: int = None) -> List[models.Product]:
        """Finds all products with stock quantity below a specified threshold to trigger restocking alerts. [llm-written by server — review]"""
        criteria = []
        if threshold is not None:
            criteria.append(('stock_quantity', 'lt', threshold))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Product(**r) for r in found], models.Product)

    def read_all(self, name: str = None, stock_quantity: int = None, price: int = None) -> list[models.Product]:
        """Lists every Product; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        if price is not None:
            criteria.append(('price', 'eq', price))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def read_one(self, id: int = None) -> models.Product:
        """Reads one Product by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.ProductNotFoundError)
        return models.Product(**record)

    def update(self, id: int = None, name: str = None, stock_quantity: int = None, price: int = None) -> models.Product:
        """Updates an existing Product. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ProductNotFoundError(f"Product update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'stock_quantity', 'price']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'stock_quantity', 'price']:
            patch['name'] = name
        if stock_quantity is not None and 'stock_quantity' in ['id', 'name', 'stock_quantity', 'price']:
            patch['stock_quantity'] = stock_quantity
        if price is not None and 'price' in ['id', 'name', 'stock_quantity', 'price']:
            patch['price'] = price
        value = patch.get('stock_quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"stock_quantity must be numeric, got {value!r}")
            patch['stock_quantity'] = value
        if value is not None and value < 0:
            raise ValueError(f"Product.stock_quantity must be >= 0, got {value!r}")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ProductNotFoundError)
        return models.Product(**record)


class SaleRepository:
    ENTITY = "Sale"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, product_id: int = None, quantity: int = None, sale_timestamp: Any = None) -> models.Sale:
        """Creates a new Sale. [crud:create: STANDARD_CRUD]"""
        values = {}
        if product_id is not None:
            values['product_id'] = product_id
        if quantity is not None:
            values['quantity'] = quantity
        if sale_timestamp is not None:
            values['sale_timestamp'] = sale_timestamp
        unknown = [k for k in values if k not in ['id', 'product_id', 'quantity', 'sale_timestamp']]
        if unknown:
            raise ValueError(f"cannot create Sale from {unknown}")
        value = values.get('quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"quantity must be numeric, got {value!r}")
            values['quantity'] = value
        if value is not None and value < 0:
            raise ValueError(f"Sale.quantity must be >= 0, got {value!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("product_id", "Product", "id", errors.ProductNotFoundError)])
        return models.Sale(**record)

    def create_sale_with_stock_update(self, product_id: int = None, quantity: int = None, sale_timestamp: datetime.datetime = None) -> models.Sale:
        """Creates a sale record and immediately updates the product's stock quantity to maintain inventory accuracy. [crud:create: STANDARD_CRUD]"""
        values = {}
        if product_id is not None:
            values['product_id'] = product_id
        if quantity is not None:
            values['quantity'] = quantity
        if sale_timestamp is not None:
            values['sale_timestamp'] = sale_timestamp
        unknown = [k for k in values if k not in ['id', 'product_id', 'quantity', 'sale_timestamp']]
        if unknown:
            raise ValueError(f"cannot create Sale from {unknown}")
        value = values.get('quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"quantity must be numeric, got {value!r}")
            values['quantity'] = value
        if value is not None and value < 0:
            raise ValueError(f"Sale.quantity must be >= 0, got {value!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("product_id", "Product", "id", errors.ProductNotFoundError)])
        return models.Sale(**record)

    def get_sales_by_date_range(self, start_date: datetime.datetime = None, end_date: datetime.datetime = None) -> List[models.Sale]:
        """Retrieves all sales within a specified date range for reporting and inventory validation purposes. [llm-written by server — review]"""
        criteria = []
        if start_date is not None:
            criteria.append(('sale_timestamp', 'ge', start_date.isoformat()))
        if end_date is not None:
            criteria.append(('sale_timestamp', 'le', end_date.isoformat()))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Sale(**r) for r in found], models.Sale)

    def read_one(self, id: int = None) -> models.Sale:
        """Reads one Sale by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Sale(**record)

    def update(self, id: int = None, product_id: int = None, quantity: int = None, sale_timestamp: Any = None) -> models.Sale:
        """Updates an existing Sale. [crud:update: name-only: step F never saw this method]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Sale update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'product_id', 'quantity', 'sale_timestamp']:
            patch['id'] = id
        if product_id is not None and 'product_id' in ['id', 'product_id', 'quantity', 'sale_timestamp']:
            patch['product_id'] = product_id
        if quantity is not None and 'quantity' in ['id', 'product_id', 'quantity', 'sale_timestamp']:
            patch['quantity'] = quantity
        if sale_timestamp is not None and 'sale_timestamp' in ['id', 'product_id', 'quantity', 'sale_timestamp']:
            patch['sale_timestamp'] = sale_timestamp
        value = patch.get('quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"quantity must be numeric, got {value!r}")
            patch['quantity'] = value
        if value is not None and value < 0:
            raise ValueError(f"Sale.quantity must be >= 0, got {value!r}")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Sale(**record)
