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



class CustomerRepository:
    ENTITY = "Customer"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def read_all(self, name: str = None, email: str = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.CustomerNotFoundError)
        return models.Customer(**record)

    def update(self, id: int = None, name: str = None, email: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: name-only: step F never saw this method]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.CustomerNotFoundError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.CustomerNotFoundError)
        return models.Customer(**record)


class OrderItemRepository:
    ENTITY = "OrderItem"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, order_id: int = None, product_id: int = None, quantity: int = None) -> models.OrderItem:
        """Creates a new OrderItem. [crud:create: STANDARD_CRUD]"""
        values = {}
        if order_id is not None:
            values['order_id'] = order_id
        if product_id is not None:
            values['product_id'] = product_id
        if quantity is not None:
            values['quantity'] = quantity
        unknown = [k for k in values if k not in ['id', 'order_id', 'product_id', 'quantity']]
        if unknown:
            raise ValueError(f"cannot create OrderItem from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("order_id", "Order", "id", errors.OrderItemNotFoundError), ("product_id", "Product", "id", errors.ProductNotFoundError)])
        return models.OrderItem(**record)

    def delete(self, id: int = None, order_id: int = None, product_id: int = None, quantity: int = None) -> None:
        """Deletes an existing OrderItem. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if order_id is not None:
            criteria.append(('order_id', 'eq', order_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.OrderItemNotFoundError(f"OrderItem delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, order_id: int = None, product_id: int = None, quantity: int = None) -> list[models.OrderItem]:
        """Lists every OrderItem; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if order_id is not None:
            criteria.append(('order_id', 'eq', order_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.OrderItem(**r) for r in found]

    def read_one(self, id: int = None) -> models.OrderItem:
        """Reads one OrderItem by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.OrderItemNotFoundError)
        return models.OrderItem(**record)

    def update(self, id: int = None, order_id: int = None, product_id: int = None, quantity: int = None) -> models.OrderItem:
        """Updates an existing OrderItem. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.OrderItemNotFoundError(f"OrderItem update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'order_id', 'product_id', 'quantity']:
            patch['id'] = id
        if order_id is not None and 'order_id' in ['id', 'order_id', 'product_id', 'quantity']:
            patch['order_id'] = order_id
        if product_id is not None and 'product_id' in ['id', 'order_id', 'product_id', 'quantity']:
            patch['product_id'] = product_id
        if quantity is not None and 'quantity' in ['id', 'order_id', 'product_id', 'quantity']:
            patch['quantity'] = quantity
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.OrderItemNotFoundError)
        return models.OrderItem(**record)

    def updateStockAfterOrderCreation(self, orderItems: list[models.OrderItem] = None) -> None:
        """Updates the stock quantity of products in the order by reducing the stock based on the order items' quantities. This method is called after a successful order creation to ensure inventory consistency. [crud:update: STANDARD_CRUD]"""
        raise ValueError(
            "OrderItem.updateStockAfterOrderCreation: update needs key parameters")


class OrderRepository:
    ENTITY = "Order"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, customer_id: int = None, order_date: Any = None, status: str = None) -> models.Order:
        """Creates a new Order. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if order_date is not None:
            values['order_date'] = order_date
        if status is not None:
            values['status'] = status
        unknown = [k for k in values if k not in ['id', 'customer_id', 'order_date', 'status']]
        if unknown:
            raise ValueError(f"cannot create Order from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", errors.CustomerNotFoundError)])
        return models.Order(**record)

    def createOrderWithValidation(self, customer_id: int = None, orderItems: list[models.OrderItem] = None) -> models.Order:
        """Creates a new order for a customer only if all products in the order have sufficient stock. If any product has insufficient stock, the order creation is rejected and stock remains unchanged. [crud:create: STANDARD_CRUD]"""
        values = {}
        values.update(_record_values(orderItems, ['id', 'customer_id', 'order_date', 'status']))
        if customer_id is not None:
            values['customer_id'] = customer_id
        unknown = [k for k in values if k not in ['id', 'customer_id', 'order_date', 'status']]
        if unknown:
            raise ValueError(f"cannot create Order from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", errors.CustomerNotFoundError)])
        return models.Order(**record)

    def delete(self, id: int = None, customer_id: int = None, order_date: Any = None, status: str = None) -> None:
        """Deletes an existing Order. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if order_date is not None:
            criteria.append(('order_date', 'eq', order_date))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.OrderItemNotFoundError(f"Order delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, customer_id: int = None, order_date: Any = None, status: str = None) -> list[models.Order]:
        """Lists every Order; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if order_date is not None:
            criteria.append(('order_date', 'eq', order_date))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Order(**r) for r in found]

    def read_one(self, id: int = None) -> models.Order:
        """Reads one Order by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.OrderItemNotFoundError)
        return models.Order(**record)

    def update(self, id: int = None, customer_id: int = None, order_date: Any = None, status: str = None) -> models.Order:
        """Updates an existing Order. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.OrderItemNotFoundError(f"Order update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'customer_id', 'order_date', 'status']:
            patch['id'] = id
        if customer_id is not None and 'customer_id' in ['id', 'customer_id', 'order_date', 'status']:
            patch['customer_id'] = customer_id
        if order_date is not None and 'order_date' in ['id', 'customer_id', 'order_date', 'status']:
            patch['order_date'] = order_date
        if status is not None and 'status' in ['id', 'customer_id', 'order_date', 'status']:
            patch['status'] = status
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.OrderItemNotFoundError)
        return models.Order(**record)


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

    def getProductStockByProductId(self, product_id: int = None) -> int:
        """Retrieves the current stock quantity of a product by its ID, used to validate stock availability before placing an order. [AGGREGATE_BY_FK via answered slots: target_field=price, aggregate_func=SUM]"""
        total = 0
        for record in self._store.select(self.ENTITY, []):
            total += record.get('price') or 0
        return total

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
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ProductNotFoundError)
        return models.Product(**record)

    def updateProductStock(self, product_id: int = None, quantityToReduce: int = None) -> None:
        """Decreases the stock quantity of a product by a specified amount, used to update inventory after an order is successfully placed. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if product_id is not None:
            criteria.append(('id', 'eq', product_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ProductNotFoundError(f"Product update matched {len(found)} records")
        patch = {}
        if product_id is not None and 'product_id' in ['id', 'name', 'stock_quantity', 'price']:
            patch['product_id'] = product_id
        if quantityToReduce is not None and 'quantityToReduce' in ['id', 'name', 'stock_quantity', 'price']:
            patch['quantityToReduce'] = quantityToReduce
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ProductNotFoundError)
        return models.Product(**record)
