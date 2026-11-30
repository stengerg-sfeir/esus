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


    def create(self, name: str = None, email: str = None, phone: str = None) -> models.Customer:
        """Creates a new Customer. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        if phone is not None:
            values['phone'] = phone
        unknown = [k for k in values if k not in ['id', 'name', 'email', 'phone']]
        if unknown:
            raise ValueError(f"cannot create Customer from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Customer(**record)

    def delete(self, id: int = None, name: str = None, email: str = None, phone: str = None) -> None:
        """Deletes an existing Customer. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if phone is not None:
            criteria.append(('phone', 'eq', phone))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, email: str = None, phone: str = None) -> list[models.Customer]:
        """Lists every Customer; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if phone is not None:
            criteria.append(('phone', 'eq', phone))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Customer(**r) for r in found]

    def read_one(self, id: int = None) -> models.Customer:
        """Reads one Customer by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def update(self, id: int = None, name: str = None, email: str = None, phone: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email', 'phone']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email', 'phone']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email', 'phone']:
            patch['email'] = email
        if phone is not None and 'phone' in ['id', 'name', 'email', 'phone']:
            patch['phone'] = phone
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Customer(**record)


class DiscountRepository:
    ENTITY = "Discount"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, discount_type: str = None, value: int = None, applies_to: str = None) -> models.Discount:
        """Creates a new Discount. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if discount_type is not None:
            values['discount_type'] = discount_type
        if value is not None:
            values['value'] = value
        if applies_to is not None:
            values['applies_to'] = applies_to
        unknown = [k for k in values if k not in ['id', 'name', 'discount_type', 'value', 'applies_to']]
        if unknown:
            raise ValueError(f"cannot create Discount from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Discount(**record)

    def delete(self, id: int = None, name: str = None, discount_type: str = None, value: int = None, applies_to: str = None) -> None:
        """Deletes an existing Discount. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if discount_type is not None:
            criteria.append(('discount_type', 'eq', discount_type))
        if value is not None:
            criteria.append(('value', 'eq', value))
        if applies_to is not None:
            criteria.append(('applies_to', 'eq', applies_to))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Discount delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, discount_type: str = None, value: int = None, applies_to: str = None) -> list[models.Discount]:
        """Lists every Discount; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if discount_type is not None:
            criteria.append(('discount_type', 'eq', discount_type))
        if value is not None:
            criteria.append(('value', 'eq', value))
        if applies_to is not None:
            criteria.append(('applies_to', 'eq', applies_to))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Discount(**r) for r in found]

    def read_one(self, id: int = None) -> models.Discount:
        """Reads one Discount by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Discount(**record)

    def update(self, id: int = None, name: str = None, discount_type: str = None, value: int = None, applies_to: str = None) -> models.Discount:
        """Updates an existing Discount. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Discount update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'discount_type', 'value', 'applies_to']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'discount_type', 'value', 'applies_to']:
            patch['name'] = name
        if discount_type is not None and 'discount_type' in ['id', 'name', 'discount_type', 'value', 'applies_to']:
            patch['discount_type'] = discount_type
        if value is not None and 'value' in ['id', 'name', 'discount_type', 'value', 'applies_to']:
            patch['value'] = value
        if applies_to is not None and 'applies_to' in ['id', 'name', 'discount_type', 'value', 'applies_to']:
            patch['applies_to'] = applies_to
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Discount(**record)


class OrderLineRepository:
    ENTITY = "OrderLine"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, order_id: int = None, product_id: int = None, quantity: int = None, unit_price: int = None, line_total: int = None) -> models.OrderLine:
        """Creates a new OrderLine. [crud:create: STANDARD_CRUD]"""
        values = {}
        if order_id is not None:
            values['order_id'] = order_id
        if product_id is not None:
            values['product_id'] = product_id
        if quantity is not None:
            values['quantity'] = quantity
        if unit_price is not None:
            values['unit_price'] = unit_price
        if line_total is not None:
            values['line_total'] = line_total
        unknown = [k for k in values if k not in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']]
        if unknown:
            raise ValueError(f"cannot create OrderLine from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("order_id", "Order", "id", None), ("product_id", "Product", "id", None)])
        return models.OrderLine(**record)

    def delete(self, id: int = None, order_id: int = None, product_id: int = None, quantity: int = None, unit_price: int = None, line_total: int = None) -> None:
        """Deletes an existing OrderLine. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if order_id is not None:
            criteria.append(('order_id', 'eq', order_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        if unit_price is not None:
            criteria.append(('unit_price', 'eq', unit_price))
        if line_total is not None:
            criteria.append(('line_total', 'eq', line_total))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"OrderLine delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_order_lines_by_order_id(self, order_id: int = None) -> Any:
        """Fetches all order lines for a given order ID, including product name, quantity, and unit price. [mechanical contained-name filter]"""
        criteria = []
        if order_id is not None:
            criteria.append(('order_id', 'eq', order_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.OrderLine(**row) for row in found], models.OrderLine)

    def read_all(self, order_id: int = None, product_id: int = None, quantity: int = None, unit_price: int = None, line_total: int = None) -> list[models.OrderLine]:
        """Lists every OrderLine; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if order_id is not None:
            criteria.append(('order_id', 'eq', order_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        if unit_price is not None:
            criteria.append(('unit_price', 'eq', unit_price))
        if line_total is not None:
            criteria.append(('line_total', 'eq', line_total))
        found = self._store.select(self.ENTITY, criteria)
        return [models.OrderLine(**r) for r in found]

    def read_one(self, id: int = None) -> models.OrderLine:
        """Reads one OrderLine by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.OrderLine(**record)

    def update(self, id: int = None, order_id: int = None, product_id: int = None, quantity: int = None, unit_price: int = None, line_total: int = None) -> models.OrderLine:
        """Updates an existing OrderLine. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"OrderLine update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['id'] = id
        if order_id is not None and 'order_id' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['order_id'] = order_id
        if product_id is not None and 'product_id' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['product_id'] = product_id
        if quantity is not None and 'quantity' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['quantity'] = quantity
        if unit_price is not None and 'unit_price' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['unit_price'] = unit_price
        if line_total is not None and 'line_total' in ['id', 'order_id', 'product_id', 'quantity', 'unit_price', 'line_total']:
            patch['line_total'] = line_total
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.OrderLine(**record)


class OrderRepository:
    ENTITY = "Order"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def cancel_order(self, order_id: int = None) -> bool:
        """Marks an order as canceled and updates its status. Triggers stock restoration for all products in the order lines. [mechanical cancel with stock restoration]"""
        Order = self._store.get(self.ENTITY, self.PK, order_id)
        if Order is None:
            return None
        self._store.update(self.ENTITY, self.PK, order_id, {'status': 'cancelled'})
        lines = self._store.select('OrderLine', [('order_id', 'eq', order_id)])
        for line in lines:
            product_id = line.get('product_id')
            quantity = line.get('quantity')
            if product_id is None or quantity is None:
                continue
            product = self._store.get('Product', 'id', product_id)
            if product is None:
                continue
            stock = product.get('stock_quantity', 0) + quantity
            self._store.update('Product', 'id', product_id, {'stock_quantity': stock})
        return True

    def create(self, customer_id: int = None, order_date: Any = None, status: str = None, total_amount: int = None) -> models.Order:
        """Creates a new Order. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if order_date is not None:
            values['order_date'] = order_date
        if status is not None:
            values['status'] = status
        if total_amount is not None:
            values['total_amount'] = total_amount
        unknown = [k for k in values if k not in ['id', 'customer_id', 'order_date', 'status', 'total_amount']]
        if unknown:
            raise ValueError(f"cannot create Order from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", None)])
        return models.Order(**record)

    def delete(self, id: int = None, customer_id: int = None, order_date: Any = None, status: str = None, total_amount: int = None) -> None:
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
        if total_amount is not None:
            criteria.append(('total_amount', 'eq', total_amount))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Order delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_order_with_lines_and_customer(self, order_id: int = None) -> Dict[str, Any]:
        """Retrieves an order with its associated customer and order lines, including product details and pricing. [llm-written by server — review]"""
        order = self._store.get(self.ENTITY, self.PK, order_id)
        if order is None:
            return {}
        customer = self._store.get("Customer", "id", order.get("customer_id"))
        order_lines = self._store.select("OrderLine", [("order_id", "eq", order_id)])
        product_details = {}
        for line in order_lines:
            product_id = line.get("product_id")
            if product_id is None:
                continue
            product = self._store.get("Product", "id", product_id)
            if product is None:
                continue
            product_details[product_id] = {
                "name": product.get("name"),
                "description": product.get("description"),
                "price": product.get("price"),
                "stock_quantity": product.get("stock_quantity")
            }
        result = {
            "order": {
                "id": order.get("id"),
                "customer_id": order.get("customer_id"),
                "order_date": order.get("order_date"),
                "status": order.get("status"),
                "total_amount": order.get("total_amount")
            },
            "customer": {
                "id": customer.get("id"),
                "name": customer.get("name"),
                "email": customer.get("email"),
                "phone": customer.get("phone")
            } if customer else {},
            "order_lines": [
                {
                    "product_id": line.get("product_id"),
                    "quantity": line.get("quantity"),
                    "unit_price": line.get("unit_price"),
                    "line_total": line.get("line_total"),
                    "product": product_details.get(line.get("product_id"))
                }
                for line in order_lines
            ]
        }
        return result

    def read_all(self, customer_id: int = None, order_date: Any = None, status: str = None, total_amount: int = None) -> list[models.Order]:
        """Lists every Order; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if order_date is not None:
            criteria.append(('order_date', 'eq', order_date))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if total_amount is not None:
            criteria.append(('total_amount', 'eq', total_amount))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Order(**r) for r in found]

    def read_one(self, id: int = None) -> models.Order:
        """Reads one Order by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Order(**record)

    def update(self, id: int = None, customer_id: int = None, order_date: Any = None, status: str = None, total_amount: int = None) -> models.Order:
        """Updates an existing Order. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Order update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'customer_id', 'order_date', 'status', 'total_amount']:
            patch['id'] = id
        if customer_id is not None and 'customer_id' in ['id', 'customer_id', 'order_date', 'status', 'total_amount']:
            patch['customer_id'] = customer_id
        if order_date is not None and 'order_date' in ['id', 'customer_id', 'order_date', 'status', 'total_amount']:
            patch['order_date'] = order_date
        if status is not None and 'status' in ['id', 'customer_id', 'order_date', 'status', 'total_amount']:
            patch['status'] = status
        if total_amount is not None and 'total_amount' in ['id', 'customer_id', 'order_date', 'status', 'total_amount']:
            patch['total_amount'] = total_amount
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Order(**record)


class ProductRepository:
    ENTITY = "Product"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, description: str = None, price: int = None, stock_quantity: int = None) -> models.Product:
        """Creates a new Product. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if description is not None:
            values['description'] = description
        if price is not None:
            values['price'] = price
        if stock_quantity is not None:
            values['stock_quantity'] = stock_quantity
        unknown = [k for k in values if k not in ['id', 'name', 'description', 'price', 'stock_quantity']]
        if unknown:
            raise ValueError(f"cannot create Product from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Product(**record)

    def delete(self, id: int = None, name: str = None, description: str = None, price: int = None, stock_quantity: int = None) -> None:
        """Deletes an existing Product. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if price is not None:
            criteria.append(('price', 'eq', price))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Product delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_product_by_name(self, name: str = None) -> Dict[str, Any]:
        """Retrieves a product by its name, including price and stock quantity. [llm-written by server — review]"""
        found = self._store.select(self.ENTITY, [('name', 'eq', name)])
        if not found:
            return {}
        record = found[0]
        return {key: record.get(key) for key in ['name', 'description', 'price', 'stock_quantity']}

    def read_all(self, name: str = None, description: str = None, price: int = None, stock_quantity: int = None) -> list[models.Product]:
        """Lists every Product; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if price is not None:
            criteria.append(('price', 'eq', price))
        if stock_quantity is not None:
            criteria.append(('stock_quantity', 'eq', stock_quantity))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def read_one(self, id: int = None) -> models.Product:
        """Reads one Product by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Product(**record)

    def update(self, id: int = None, name: str = None, description: str = None, price: int = None, stock_quantity: int = None) -> models.Product:
        """Updates an existing Product. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Product update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['name'] = name
        if description is not None and 'description' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['description'] = description
        if price is not None and 'price' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['price'] = price
        if stock_quantity is not None and 'stock_quantity' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['stock_quantity'] = stock_quantity
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Product(**record)

    def update_stock_quantity(self, product_id: int = None, quantity: int = None) -> bool:
        """Updates the stock quantity of a product. Decreases stock when an order is fulfilled, increases when restocking. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if product_id is not None:
            criteria.append(('id', 'eq', product_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Product update matched {len(found)} records")
        patch = {}
        if product_id is not None and 'product_id' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['product_id'] = product_id
        if quantity is not None and 'quantity' in ['id', 'name', 'description', 'price', 'stock_quantity']:
            patch['quantity'] = quantity
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Product(**record)


class TaxRepository:
    ENTITY = "Tax"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, rate: int = None, taxable_type: str = None) -> models.Tax:
        """Creates a new Tax. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if rate is not None:
            values['rate'] = rate
        if taxable_type is not None:
            values['taxable_type'] = taxable_type
        unknown = [k for k in values if k not in ['id', 'name', 'rate', 'taxable_type']]
        if unknown:
            raise ValueError(f"cannot create Tax from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Tax(**record)

    def delete(self, id: int = None, name: str = None, rate: int = None, taxable_type: str = None) -> None:
        """Deletes an existing Tax. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if rate is not None:
            criteria.append(('rate', 'eq', rate))
        if taxable_type is not None:
            criteria.append(('taxable_type', 'eq', taxable_type))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Tax delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_tax_by_name(self, name: str = None) -> Dict[str, Any]:
        """Retrieves a tax by its name, including rate and taxable type. [llm-written by server — review]"""
        found = self._store.select(self.ENTITY, [('name', 'eq', name)])
        if not found:
            return {}
        record = found[0]
        return {key: record.get(key) for key in ['name', 'rate', 'taxable_type']}

    def read_all(self, name: str = None, rate: int = None, taxable_type: str = None) -> list[models.Tax]:
        """Lists every Tax; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if rate is not None:
            criteria.append(('rate', 'eq', rate))
        if taxable_type is not None:
            criteria.append(('taxable_type', 'eq', taxable_type))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Tax(**r) for r in found]

    def read_one(self, id: int = None) -> models.Tax:
        """Reads one Tax by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Tax(**record)

    def update(self, id: int = None, name: str = None, rate: int = None, taxable_type: str = None) -> models.Tax:
        """Updates an existing Tax. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Tax update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'rate', 'taxable_type']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'rate', 'taxable_type']:
            patch['name'] = name
        if rate is not None and 'rate' in ['id', 'name', 'rate', 'taxable_type']:
            patch['rate'] = rate
        if taxable_type is not None and 'taxable_type' in ['id', 'name', 'rate', 'taxable_type']:
            patch['taxable_type'] = taxable_type
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Tax(**record)
