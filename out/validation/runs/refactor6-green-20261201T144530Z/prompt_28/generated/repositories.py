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

    def delete(self, id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing Customer. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Customer delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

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
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Customer(**record)

    def update(self, id: int = None, name: str = None, email: str = None) -> models.Customer:
        """Updates an existing Customer. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Customer update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Customer(**record)


class InvoiceLineRepository:
    ENTITY = "InvoiceLine"
    PK = "line_id"

    def __init__(self, store):
        self._store = store


    def create(self, invoice_id: int = None, product_id: int = None, quantity: int = None, line_total: int = None) -> models.InvoiceLine:
        """Creates a new InvoiceLine. [crud:create: STANDARD_CRUD]"""
        values = {}
        if invoice_id is not None:
            values['invoice_id'] = invoice_id
        if product_id is not None:
            values['product_id'] = product_id
        if quantity is not None:
            values['quantity'] = quantity
        if line_total is not None:
            values['line_total'] = line_total
        unknown = [k for k in values if k not in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']]
        if unknown:
            raise ValueError(f"cannot create InvoiceLine from {unknown}")
        value = values.get('quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"quantity must be numeric, got {value!r}")
            values['quantity'] = value
        if value is not None and value <= 0:
            raise ValueError(f"InvoiceLine.quantity must be > 0, got {value!r}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("invoice_id", "Invoice", "id", None), ("product_id", "Product", "id", None)])
        return models.InvoiceLine(**record)

    def delete(self, line_id: int = None, invoice_id: int = None, product_id: int = None, quantity: int = None, line_total: int = None) -> None:
        """Deletes an existing InvoiceLine. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if line_id is not None:
            criteria.append(('line_id', 'eq', line_id))
        if invoice_id is not None:
            criteria.append(('invoice_id', 'eq', invoice_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        if line_total is not None:
            criteria.append(('line_total', 'eq', line_total))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"InvoiceLine delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_line_by_product_and_invoice(self, invoice_id: int = None, product_id: int = None) -> models.InvoiceLine | None:
        """Retrieve a specific invoice line by product ID and invoice ID to ensure accurate line-level data access. [lookup through a named relation]"""
        criteria = []
        if invoice_id is not None:
            parent_rows = self._store.select('Invoice', [('id', 'eq', invoice_id)])
            if not parent_rows:
                return None
            criteria.append(('invoice_id', 'eq', parent_rows[0]['id']))
        if product_id is not None:
            parent_rows = self._store.select('Product', [('id', 'eq', product_id)])
            if not parent_rows:
                return None
            criteria.append(('product_id', 'eq', parent_rows[0]['id']))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        return models.InvoiceLine(**found[0])

    def get_lines_by_invoice_id(self, invoice_id: int = None) -> list[models.InvoiceLine]:
        """Fetch all invoice lines associated with a specific invoice ID. [mechanical contained-name filter]"""
        criteria = []
        if invoice_id is not None:
            criteria.append(('invoice_id', 'eq', invoice_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.InvoiceLine(**row) for row in found], models.InvoiceLine)

    def read_all(self, invoice_id: int = None, product_id: int = None, quantity: int = None, line_total: int = None) -> list[models.InvoiceLine]:
        """Lists every InvoiceLine; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if invoice_id is not None:
            criteria.append(('invoice_id', 'eq', invoice_id))
        if product_id is not None:
            criteria.append(('product_id', 'eq', product_id))
        if quantity is not None:
            criteria.append(('quantity', 'eq', quantity))
        if line_total is not None:
            criteria.append(('line_total', 'eq', line_total))
        found = self._store.select(self.ENTITY, criteria)
        return [models.InvoiceLine(**r) for r in found]

    def read_one(self, line_id: int = None) -> models.InvoiceLine:
        """Reads one InvoiceLine by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', line_id)])
        if not found:
            return None
        record = found[0]
        return models.InvoiceLine(**record)

    def update(self, line_id: int = None, invoice_id: int = None, product_id: int = None, quantity: int = None, line_total: int = None) -> models.InvoiceLine:
        """Updates an existing InvoiceLine. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if line_id is not None:
            criteria.append(('line_id', 'eq', line_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"InvoiceLine update matched {len(found)} records")
        patch = {}
        if line_id is not None and 'line_id' in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']:
            patch['line_id'] = line_id
        if invoice_id is not None and 'invoice_id' in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']:
            patch['invoice_id'] = invoice_id
        if product_id is not None and 'product_id' in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']:
            patch['product_id'] = product_id
        if quantity is not None and 'quantity' in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']:
            patch['quantity'] = quantity
        if line_total is not None and 'line_total' in ['line_id', 'invoice_id', 'product_id', 'quantity', 'line_total']:
            patch['line_total'] = line_total
        value = patch.get('quantity')
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"quantity must be numeric, got {value!r}")
            patch['quantity'] = value
        if value is not None and value <= 0:
            raise ValueError(f"InvoiceLine.quantity must be > 0, got {value!r}")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.InvoiceLine(**record)


class InvoiceRepository:
    ENTITY = "Invoice"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, customer_id: int = None, issue_date: Any = None, total_amount: int = None) -> models.Invoice:
        """Creates a new Invoice. [crud:create: STANDARD_CRUD]"""
        values = {}
        if customer_id is not None:
            values['customer_id'] = customer_id
        if issue_date is not None:
            values['issue_date'] = issue_date
        if total_amount is not None:
            values['total_amount'] = total_amount
        unknown = [k for k in values if k not in ['id', 'customer_id', 'issue_date', 'total_amount']]
        if unknown:
            raise ValueError(f"cannot create Invoice from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("customer_id", "Customer", "id", None)])
        return models.Invoice(**record)

    def delete(self, id: int = None, customer_id: int = None, issue_date: Any = None, total_amount: int = None) -> None:
        """Deletes an existing Invoice. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if issue_date is not None:
            criteria.append(('issue_date', 'eq', issue_date))
        if total_amount is not None:
            criteria.append(('total_amount', 'eq', total_amount))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Invoice delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_invoice_by_customer_and_date(self, customer_id: int = None, issue_date: datetime.datetime = None) -> models.Invoice | None:
        """Find an invoice by customer ID and issue date to retrieve the invoice with matching criteria. [lookup through a named relation]"""
        criteria = []
        if customer_id is not None:
            parent_rows = self._store.select('Customer', [('id', 'eq', customer_id)])
            if not parent_rows:
                return None
            criteria.append(('customer_id', 'eq', parent_rows[0]['id']))
        if issue_date is not None:
            criteria.append(('issue_date', 'eq', issue_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        return models.Invoice(**found[0])

    def read_all(self, customer_id: int = None, issue_date: Any = None, total_amount: int = None) -> list[models.Invoice]:
        """Lists every Invoice; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if customer_id is not None:
            criteria.append(('customer_id', 'eq', customer_id))
        if issue_date is not None:
            criteria.append(('issue_date', 'eq', issue_date))
        if total_amount is not None:
            criteria.append(('total_amount', 'eq', total_amount))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Invoice(**r) for r in found]

    def read_one(self, id: int = None) -> models.Invoice:
        """Reads one Invoice by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Invoice(**record)

    def update(self, id: int = None, customer_id: int = None, issue_date: Any = None, total_amount: int = None) -> models.Invoice:
        """Updates an existing Invoice. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Invoice update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'customer_id', 'issue_date', 'total_amount']:
            patch['id'] = id
        if customer_id is not None and 'customer_id' in ['id', 'customer_id', 'issue_date', 'total_amount']:
            patch['customer_id'] = customer_id
        if issue_date is not None and 'issue_date' in ['id', 'customer_id', 'issue_date', 'total_amount']:
            patch['issue_date'] = issue_date
        if total_amount is not None and 'total_amount' in ['id', 'customer_id', 'issue_date', 'total_amount']:
            patch['total_amount'] = total_amount
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Invoice(**record)


class ProductRepository:
    ENTITY = "Product"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, price: int = None) -> models.Product:
        """Creates a new Product. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if price is not None:
            values['price'] = price
        unknown = [k for k in values if k not in ['id', 'name', 'price']]
        if unknown:
            raise ValueError(f"cannot create Product from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Product(**record)

    def delete(self, id: int = None, name: str = None, price: int = None) -> None:
        """Deletes an existing Product. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if price is not None:
            criteria.append(('price', 'eq', price))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Product delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_product_by_name(self, name: str = None) -> models.Product | None:
        """Find a product by its name to allow lookup during invoice line creation or modification. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.Product(**record)

    def get_product_with_price_and_name(self, id: int = None) -> list[models.Product]:
        """Retrieve product details including name and price for use in invoice line calculations and display. [mechanical contained-name filter]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Product(**row) for row in found], models.Product)

    def read_all(self, name: str = None, price: int = None) -> list[models.Product]:
        """Lists every Product; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if price is not None:
            criteria.append(('price', 'eq', price))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Product(**r) for r in found]

    def read_one(self, id: int = None) -> models.Product:
        """Reads one Product by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Product(**record)

    def update(self, id: int = None, name: str = None, price: int = None) -> models.Product:
        """Updates an existing Product. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Product update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'price']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'price']:
            patch['name'] = name
        if price is not None and 'price' in ['id', 'name', 'price']:
            patch['price'] = price
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Product(**record)
