"""Command line. Every declared verb parses; bound verbs dispatch to
their adapter's service method, unbound ones fail with the reason.

Transforms follow the adapter document: DIRECT passes through, ISO_DATE
validates ISO format, DECIMAL_TO_CENTS converts money to integer cents,
CSV_LIST splits on commas, INT_LIST converts a list to integers,
LOOKUP_ID coerces to int (existence is enforced by the repository's
foreign-key check on write, or by the record lookup itself on read),
BOOL_TO_ONE turns a selector such as --available-only into the
minimum count of one.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import sys

import models
import errors
from schema import SCHEMA
from store import Store
import repositories
import services


MODELS = ['Category', 'Customer', 'Invoice', 'Order', 'OrderItem', 'Product']
REPOSITORIES = ['CategoryRepository', 'CustomerRepository', 'InvoiceRepository', 'OrderItemRepository', 'OrderRepository', 'ProductRepository']
SERVICES = ['CategoryService', 'CustomerService', 'OrderService', 'ProductService', 'SearchService']


def _transform(kind, value, field):
    if kind == "DIRECT" or value is None:
        return value
    if kind == "ISO_DATE":
        text = str(value)
        if "T" in text or " " in text:
            return datetime.datetime.fromisoformat(text)
        return datetime.date.fromisoformat(text)
    if kind == "DECIMAL_TO_CENTS":
        return int(round(float(value) * 100))
    if kind == "CSV_LIST":
        items = value if isinstance(value, (list, tuple)) else [value]
        split = []
        for part in items:
            split.extend(p.strip() for p in str(part).split(",") if p.strip())
        return split
    if kind == "INT_LIST":
        items = value if isinstance(value, (list, tuple)) else [value]
        return [int(item) for item in items]
    if kind == "LOOKUP_ID":
        return int(value)
    if kind == "ENUM_LOOKUP":
        return str(value)
    if kind == "BOOL_TO_ONE":
        return 1 if value else 0
    raise ValueError(f"unknown transform {kind!r} for {field!r}")


def _show(result):
    if result is None:
        return
    if isinstance(result, list):
        for item in result:
            _show(item)
        return
    if dataclasses.is_dataclass(result):
        print(json.dumps(dataclasses.asdict(result), default=str))
        return
    if isinstance(result, (dict, tuple)):
        print(json.dumps(result, default=str))
        return
    print(result)


ADAPTERS = {
    'categoryadd': {
        'service': 'CategoryService',
        'method': 'add_category',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
        ],
        'argv': {'name': 'name'},
        'targets': {'name': None},
        'assembled': [],
        'creates': True,
    },
    'customeradd': {
        'service': 'CustomerService',
        'method': 'create_customer',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('email', ('email', 'DIRECT', True)),
        ],
        'argv': {'name': 'name', 'email': 'email'},
        'targets': {'name': None, 'email': None},
        'assembled': [],
        'creates': True,
    },
    'customerdelete': {
        'service': 'CustomerService',
        'method': 'delete_customer',
        'fields': [
            ('customer_id', ('customer_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'customer_id': 'customer_id'},
        'targets': {'customer_id': None},
        'assembled': [],
        'creates': False,
    },
    'customerupdate': {
        'service': 'CustomerService',
        'method': 'update_customer',
        'fields': [
            ('customer_id', ('customer_id', 'LOOKUP_ID', False)),
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'customer_id': 'customer_id', 'name': 'name', 'email': 'email'},
        'targets': {'customer_id': None, 'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
    'invoiceadd': {
        'service': 'InvoiceRepository',
        'method': 'create',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('total_amount', ('total_amount', 'DECIMAL_TO_CENTS', False)),
            ('generated_at', ('generated_at', 'DIRECT', False)),
        ],
        'argv': {'order_id': 'order_id', 'total_amount': 'total_amount', 'generated_at': 'generated_at'},
        'targets': {'order_id': None, 'total_amount': None, 'generated_at': None},
        'assembled': [],
        'creates': True,
    },
    'invoicedelete': {
        'service': 'InvoiceRepository',
        'method': 'delete',
        'fields': [
            ('invoice_id', ('invoice_id', 'LOOKUP_ID', True)),
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('total_amount', ('total_amount', 'DECIMAL_TO_CENTS', False)),
            ('generated_at', ('generated_at', 'DIRECT', False)),
        ],
        'argv': {'invoice_id': 'invoice_id', 'order_id': 'order_id', 'total_amount': 'total_amount', 'generated_at': 'generated_at'},
        'targets': {'invoice_id': None, 'order_id': None, 'total_amount': None, 'generated_at': None},
        'assembled': [],
        'creates': False,
    },
    'invoiceupdate': {
        'service': 'InvoiceRepository',
        'method': 'update',
        'fields': [
            ('invoice_id', ('invoice_id', 'LOOKUP_ID', True)),
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('total_amount', ('total_amount', 'DECIMAL_TO_CENTS', False)),
            ('generated_at', ('generated_at', 'DIRECT', False)),
        ],
        'argv': {'invoice_id': 'invoice_id', 'order_id': 'order_id', 'total_amount': 'total_amount', 'generated_at': 'generated_at'},
        'targets': {'invoice_id': None, 'order_id': None, 'total_amount': None, 'generated_at': None},
        'assembled': [],
        'creates': False,
    },
    'orderadd': {
        'service': 'OrderService',
        'method': 'create_order',
        'fields': [
            ('customer_id', ('customer_id', 'LOOKUP_ID', True)),
            ('status', ('status', 'DIRECT', True)),
            ('created_at', ('created_at', 'ISO_DATE', True)),
            ('confirmed_at', ('confirmed_at', 'DIRECT', True)),
            ('shipped_at', ('shipped_at', 'DIRECT', True)),
            ('cancelled_at', ('cancelled_at', 'DIRECT', True)),
        ],
        'argv': {'customer_id': 'customer_id', 'status': 'status', 'created_at': 'created_at', 'confirmed_at': 'confirmed_at', 'shipped_at': 'shipped_at', 'cancelled_at': 'cancelled_at'},
        'targets': {'customer_id': None, 'status': None, 'created_at': None, 'confirmed_at': None, 'shipped_at': None, 'cancelled_at': None},
        'assembled': [],
        'creates': True,
    },
    'ordercancel': {
        'service': 'OrderService',
        'method': 'cancel_order',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'order_id': 'order_id'},
        'targets': {'order_id': None},
        'assembled': [],
        'creates': False,
    },
    'orderconfirm': {
        'service': 'OrderService',
        'method': 'confirm_order',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'order_id': 'order_id'},
        'targets': {'order_id': None},
        'assembled': [],
        'creates': False,
    },
    'orderdelete': {
        'service': 'OrderService',
        'method': 'delete_order',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'order_id': 'order_id'},
        'targets': {'order_id': None},
        'assembled': [],
        'creates': False,
    },
    'orderitemadd': {
        'service': 'OrderItemRepository',
        'method': 'create',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('product_id', ('product_id', 'LOOKUP_ID', False)),
            ('quantity', ('quantity', 'DIRECT', False)),
            ('unit_price', ('unit_price', 'DECIMAL_TO_CENTS', False)),
        ],
        'argv': {'order_id': 'order_id', 'product_id': 'product_id', 'quantity': 'quantity', 'unit_price': 'unit_price'},
        'targets': {'order_id': None, 'product_id': None, 'quantity': None, 'unit_price': None},
        'assembled': [],
        'creates': True,
    },
    'orderitemdelete': {
        'service': 'OrderItemRepository',
        'method': 'delete',
        'fields': [
            ('order_item_id', ('order_item_id', 'LOOKUP_ID', True)),
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('product_id', ('product_id', 'LOOKUP_ID', False)),
            ('quantity', ('quantity', 'DIRECT', False)),
            ('unit_price', ('unit_price', 'DECIMAL_TO_CENTS', False)),
        ],
        'argv': {'order_item_id': 'order_item_id', 'order_id': 'order_id', 'product_id': 'product_id', 'quantity': 'quantity', 'unit_price': 'unit_price'},
        'targets': {'order_item_id': None, 'order_id': None, 'product_id': None, 'quantity': None, 'unit_price': None},
        'assembled': [],
        'creates': False,
    },
    'orderitemupdate': {
        'service': 'OrderItemRepository',
        'method': 'update',
        'fields': [
            ('order_item_id', ('order_item_id', 'LOOKUP_ID', True)),
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('product_id', ('product_id', 'LOOKUP_ID', False)),
            ('quantity', ('quantity', 'DIRECT', False)),
            ('unit_price', ('unit_price', 'DECIMAL_TO_CENTS', False)),
        ],
        'argv': {'order_item_id': 'order_item_id', 'order_id': 'order_id', 'product_id': 'product_id', 'quantity': 'quantity', 'unit_price': 'unit_price'},
        'targets': {'order_item_id': None, 'order_id': None, 'product_id': None, 'quantity': None, 'unit_price': None},
        'assembled': [],
        'creates': False,
    },
    'ordership': {
        'service': 'OrderService',
        'method': 'ship_order',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'order_id': 'order_id'},
        'targets': {'order_id': None},
        'assembled': [],
        'creates': False,
    },
    'orderupdate': {
        'service': 'OrderService',
        'method': 'update_order',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', False)),
            ('customer_id', ('customer_id', 'LOOKUP_ID', False)),
            ('status', ('status', 'DIRECT', False)),
            ('created_at', ('created_at', 'ISO_DATE', False)),
            ('confirmed_at', ('confirmed_at', 'DIRECT', False)),
            ('shipped_at', ('shipped_at', 'DIRECT', False)),
            ('cancelled_at', ('cancelled_at', 'DIRECT', False)),
        ],
        'argv': {'order_id': 'order_id', 'customer_id': 'customer_id', 'status': 'status', 'created_at': 'created_at', 'confirmed_at': 'confirmed_at', 'shipped_at': 'shipped_at', 'cancelled_at': 'cancelled_at'},
        'targets': {'order_id': None, 'customer_id': None, 'status': None, 'created_at': None, 'confirmed_at': None, 'shipped_at': None, 'cancelled_at': None},
        'assembled': [],
        'creates': False,
    },
    'productadd': {
        'service': 'ProductService',
        'method': 'add_product',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('category_id', ('category_id', 'LOOKUP_ID', True)),
            ('stock_quantity', ('stock_quantity', 'DIRECT', True)),
            ('price', ('price', 'DECIMAL_TO_CENTS', True)),
        ],
        'argv': {'name': 'name', 'category_id': 'category_id', 'stock_quantity': 'stock_quantity', 'price': 'price'},
        'targets': {'name': None, 'category_id': None, 'stock_quantity': None, 'price': None},
        'assembled': [],
        'creates': True,
    },
    'productdelete': {
        'service': 'ProductService',
        'method': 'delete_product',
        'fields': [
            ('product_id', ('product_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'product_id': 'product_id'},
        'targets': {'product_id': None},
        'assembled': [],
        'creates': False,
    },
    'productupdate': {
        'service': 'ProductService',
        'method': 'update_product_stock',
        'fields': [
            ('product_id', ('product_id', 'LOOKUP_ID', False)),
            ('new_stock_quantity', ('new_stock_quantity', 'DIRECT', False)),
        ],
        'argv': {'product_id': 'product_id', 'new_stock_quantity': 'new_stock_quantity'},
        'targets': {'product_id': None, 'new_stock_quantity': None},
        'assembled': [],
        'creates': False,
    },
}


BINDINGS = {  # (command, subcommand) -> [(action, score, need)]
    ('Category', 'add'): [('categoryadd', 17, ())],
    ('Customer', 'add'): [('customeradd', 21, ())],
    ('Customer', 'delete'): [('customerdelete', 17, ())],
    ('Customer', 'update'): [('customerupdate', 29, ())],
    ('Invoice', 'add'): [('invoiceadd', 27, ())],
    ('Invoice', 'delete'): [('invoicedelete', 35, ())],
    ('Invoice', 'update'): [('invoiceupdate', 35, ())],
    ('Order', 'add'): [('orderadd', 45, ())],
    ('Order', 'cancel'): [('ordercancel', 17, ())],
    ('Order', 'confirm'): [('orderconfirm', 17, ())],
    ('Order', 'delete'): [('orderdelete', 17, ())],
    ('Order', 'ship'): [('ordership', 17, ())],
    ('Order', 'update'): [('orderupdate', 53, ())],
    ('OrderItem', 'add'): [('orderitemadd', 33, ())],
    ('OrderItem', 'delete'): [('orderitemdelete', 41, ())],
    ('OrderItem', 'update'): [('orderitemupdate', 41, ())],
    ('Product', 'add'): [('productadd', 35, ())],
    ('Product', 'delete'): [('productdelete', 17, ())],
    ('Product', 'update'): [('productupdate', 23, ())],
}


def _normalize(text):
    return "".join(c for c in str(text).lower() if c.isalnum())


def _needs_met(present, need):
    for dest, kind, _flag in need:
        value = present.get(_normalize(dest))
        if kind == 'truthy':
            if not value:
                return False
        elif value is None:
            return False
    return True


def _choose(bound, values):
    """The first choice whose flags are all passed: routes and
    filters before the fallback, which needs nothing."""
    present = {_normalize(k): v for k, v in values.items()}
    for choice in bound:
        if _needs_met(present, choice[2]):
            return choice, present
    return bound[-1], present


def _incomplete(chosen, bound, present):
    """Flags passed that select a choice also needing companions
    (`--category` without `--month`): naming the missing flag beats
    ignoring the one passed."""
    consumed = {dest for dest, _kind, _flag in chosen[2]}
    for action, _score, need in bound:
        if action == chosen[0]:
            continue
        passed = [item for item in need if _needs_met(present, (item,))]
        if not passed or len(passed) == len(need):
            continue
        if any(item[0] in consumed for item in passed):
            continue
        missing = ' and '.join(item[2] for item in need
                               if item not in passed)
        return f'{action!r} also needs {missing}'
    return None


def _error_text(error):
    """A domain error keeps its class name when it carries no text."""
    detail = str(error)
    name = type(error).__name__
    return f'{name}: {detail}' if detail else name


DEFAULT_DB = 'prompt_60.db'


def build_parser():
    parser = argparse.ArgumentParser(prog='prompt_60')
    parser.add_argument('--db', default=None,
                        help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))
    sub = parser.add_subparsers(dest='command')
    p_Category = sub.add_parser('Category')
    sub_Category = p_Category.add_subparsers(dest='subcommand')
    p_Category_add = sub_Category.add_parser('add')
    p_Category_add.add_argument('--name', type=str, required=True, dest='name')
    p_Category_add.set_defaults(_binding=('Category', 'add'))
    p_Customer = sub.add_parser('Customer')
    sub_Customer = p_Customer.add_subparsers(dest='subcommand')
    p_Customer_add = sub_Customer.add_parser('add')
    p_Customer_add.add_argument('--name', type=str, required=True, dest='name')
    p_Customer_add.add_argument('--email', type=str, required=True, dest='email')
    p_Customer_add.set_defaults(_binding=('Customer', 'add'))
    p_Customer_delete = sub_Customer.add_parser('delete')
    p_Customer_delete.add_argument('--customer-id', type=int, required=True, dest='customer_id')
    p_Customer_delete.set_defaults(_binding=('Customer', 'delete'))
    p_Customer_update = sub_Customer.add_parser('update')
    p_Customer_update.add_argument('--customer-id', type=int, required=False, dest='customer_id')
    p_Customer_update.add_argument('--name', type=str, required=False, dest='name')
    p_Customer_update.add_argument('--email', type=str, required=False, dest='email')
    p_Customer_update.set_defaults(_binding=('Customer', 'update'))
    p_Invoice = sub.add_parser('Invoice')
    sub_Invoice = p_Invoice.add_subparsers(dest='subcommand')
    p_Invoice_add = sub_Invoice.add_parser('add')
    p_Invoice_add.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_Invoice_add.add_argument('--total-amount', type=int, required=False, dest='total_amount')
    p_Invoice_add.add_argument('--generated-at', type=str, required=False, dest='generated_at')
    p_Invoice_add.set_defaults(_binding=('Invoice', 'add'))
    p_Invoice_delete = sub_Invoice.add_parser('delete')
    p_Invoice_delete.add_argument('--invoice-id', type=int, required=True, dest='invoice_id')
    p_Invoice_delete.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_Invoice_delete.add_argument('--total-amount', type=int, required=False, dest='total_amount')
    p_Invoice_delete.add_argument('--generated-at', type=str, required=False, dest='generated_at')
    p_Invoice_delete.set_defaults(_binding=('Invoice', 'delete'))
    p_Invoice_update = sub_Invoice.add_parser('update')
    p_Invoice_update.add_argument('--invoice-id', type=int, required=True, dest='invoice_id')
    p_Invoice_update.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_Invoice_update.add_argument('--total-amount', type=int, required=False, dest='total_amount')
    p_Invoice_update.add_argument('--generated-at', type=str, required=False, dest='generated_at')
    p_Invoice_update.set_defaults(_binding=('Invoice', 'update'))
    p_Order = sub.add_parser('Order')
    sub_Order = p_Order.add_subparsers(dest='subcommand')
    p_Order_add = sub_Order.add_parser('add')
    p_Order_add.add_argument('--customer-id', type=int, required=True, dest='customer_id')
    p_Order_add.add_argument('--status', type=str, required=True, dest='status')
    p_Order_add.add_argument('--created-at', type=str, required=True, dest='created_at')
    p_Order_add.add_argument('--confirmed-at', type=str, required=True, dest='confirmed_at')
    p_Order_add.add_argument('--shipped-at', type=str, required=True, dest='shipped_at')
    p_Order_add.add_argument('--cancelled-at', type=str, required=True, dest='cancelled_at')
    p_Order_add.set_defaults(_binding=('Order', 'add'))
    p_Order_cancel = sub_Order.add_parser('cancel')
    p_Order_cancel.add_argument('--order-id', type=int, required=True, dest='order_id')
    p_Order_cancel.set_defaults(_binding=('Order', 'cancel'))
    p_Order_confirm = sub_Order.add_parser('confirm')
    p_Order_confirm.add_argument('--order-id', type=int, required=True, dest='order_id')
    p_Order_confirm.set_defaults(_binding=('Order', 'confirm'))
    p_Order_delete = sub_Order.add_parser('delete')
    p_Order_delete.add_argument('--order-id', type=int, required=True, dest='order_id')
    p_Order_delete.set_defaults(_binding=('Order', 'delete'))
    p_Order_ship = sub_Order.add_parser('ship')
    p_Order_ship.add_argument('--order-id', type=int, required=True, dest='order_id')
    p_Order_ship.set_defaults(_binding=('Order', 'ship'))
    p_Order_update = sub_Order.add_parser('update')
    p_Order_update.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_Order_update.add_argument('--customer-id', type=int, required=False, dest='customer_id')
    p_Order_update.add_argument('--status', type=str, required=False, dest='status')
    p_Order_update.add_argument('--created-at', type=str, required=False, dest='created_at')
    p_Order_update.add_argument('--confirmed-at', type=str, required=False, dest='confirmed_at')
    p_Order_update.add_argument('--shipped-at', type=str, required=False, dest='shipped_at')
    p_Order_update.add_argument('--cancelled-at', type=str, required=False, dest='cancelled_at')
    p_Order_update.set_defaults(_binding=('Order', 'update'))
    p_OrderItem = sub.add_parser('OrderItem')
    sub_OrderItem = p_OrderItem.add_subparsers(dest='subcommand')
    p_OrderItem_add = sub_OrderItem.add_parser('add')
    p_OrderItem_add.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_OrderItem_add.add_argument('--product-id', type=int, required=False, dest='product_id')
    p_OrderItem_add.add_argument('--quantity', type=int, required=False, dest='quantity')
    p_OrderItem_add.add_argument('--unit-price', type=int, required=False, dest='unit_price')
    p_OrderItem_add.set_defaults(_binding=('OrderItem', 'add'))
    p_OrderItem_delete = sub_OrderItem.add_parser('delete')
    p_OrderItem_delete.add_argument('--order-item-id', type=int, required=True, dest='order_item_id')
    p_OrderItem_delete.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_OrderItem_delete.add_argument('--product-id', type=int, required=False, dest='product_id')
    p_OrderItem_delete.add_argument('--quantity', type=int, required=False, dest='quantity')
    p_OrderItem_delete.add_argument('--unit-price', type=int, required=False, dest='unit_price')
    p_OrderItem_delete.set_defaults(_binding=('OrderItem', 'delete'))
    p_OrderItem_update = sub_OrderItem.add_parser('update')
    p_OrderItem_update.add_argument('--order-item-id', type=int, required=True, dest='order_item_id')
    p_OrderItem_update.add_argument('--order-id', type=int, required=False, dest='order_id')
    p_OrderItem_update.add_argument('--product-id', type=int, required=False, dest='product_id')
    p_OrderItem_update.add_argument('--quantity', type=int, required=False, dest='quantity')
    p_OrderItem_update.add_argument('--unit-price', type=int, required=False, dest='unit_price')
    p_OrderItem_update.set_defaults(_binding=('OrderItem', 'update'))
    p_Product = sub.add_parser('Product')
    sub_Product = p_Product.add_subparsers(dest='subcommand')
    p_Product_add = sub_Product.add_parser('add')
    p_Product_add.add_argument('--name', type=str, required=True, dest='name')
    p_Product_add.add_argument('--category-id', type=int, required=True, dest='category_id')
    p_Product_add.add_argument('--stock-quantity', type=int, required=True, dest='stock_quantity')
    p_Product_add.add_argument('--price', type=float, required=True, dest='price')
    p_Product_add.set_defaults(_binding=('Product', 'add'))
    p_Product_delete = sub_Product.add_parser('delete')
    p_Product_delete.add_argument('--product-id', type=int, required=True, dest='product_id')
    p_Product_delete.set_defaults(_binding=('Product', 'delete'))
    p_Product_update = sub_Product.add_parser('update')
    p_Product_update.add_argument('--product-id', type=int, required=False, dest='product_id')
    p_Product_update.add_argument('--new-stock-quantity', type=int, required=False, dest='new_stock_quantity')
    p_Product_update.set_defaults(_binding=('Product', 'update'))
    return parser


def _call(bound, values, deps):
    action = bound[0]
    spec = ADAPTERS[action]
    service = deps['services'][_sanitize(spec['service'])]
    method = getattr(service, _sanitize(spec['method']))
    present = {_normalize(k): v for k, v in values.items()}
    argv = spec.get('argv', {})
    targets = spec.get('targets', {})
    assembled = set(spec.get('assembled', []))
    grouped = {}
    for field_name, (target_param, kind, required) in spec['fields']:
        if field_name in assembled:
            continue  # built from its sibling fields, not from argv
        dest = argv.get(field_name)
        given = present.get(_normalize(dest)) if dest is not None else None
        # An absent no-value flag parses as False: it was not given, so the
        # method's own default applies (`member list` without --active-only
        # lists everyone, not the inactive).
        if given is None or given is False:
            if required and given is None:
                raise ValueError(f"missing required field {field_name!r} for {action!r}")
            if given is None and spec.get('creates') and str(field_name).endswith('date') and str(field_name) not in ('due_date', 'return_date', 'start_date', 'end_date', 'birth_date'):
                given = datetime.date.today()
            else:
                continue
        value = _transform(kind, given, field_name)
        if targets.get(target_param) and targets[target_param].startswith('__mapping__:'):
            grouped.setdefault(target_param, {})[field_name] = value
        elif targets.get(target_param) is not None:
            grouped.setdefault(target_param, {})[field_name] = value
        else:
            grouped[target_param] = value
    call_kwargs = {}
    for target_param, value in grouped.items():
        model_name = targets.get(target_param)
        if model_name and model_name.startswith('__mapping__:'):
            call_kwargs[_sanitize(target_param)] = value
        elif model_name is not None and isinstance(value, dict):
            call_kwargs[_sanitize(target_param)] = getattr(models, model_name)(**value)
        else:
            call_kwargs[_sanitize(target_param)] = value
    return method(**call_kwargs)


def _sanitize(text):
    cleaned = "".join(c if c.isalnum() or c == "_" else "_" for c in str(text))
    cleaned = cleaned.strip("_") or "opt"
    return "_" + cleaned if cleaned[:1].isdigit() else cleaned


def build_cli(db_path=None):
    store = Store(db_path, SCHEMA)
    repos = {cls_name: getattr(repositories, cls_name)(store) for cls_name in REPOSITORIES}
    hired = {cls_name: getattr(services, cls_name)(repos) for cls_name in SERVICES}
    entities = {_normalize(name): getattr(models, name) for name in MODELS}
    return build_parser(), {'store': store, 'repos': repos,
                           'services': {**repos, **hired},
                           'entities': entities}


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    _, deps = build_cli(args.db or DEFAULT_DB)
    try:
        return dispatch(parser, args, deps)
    finally:
        deps['store'].close()


def dispatch(parser, args, deps):
    """Run one parsed command against shared dependencies."""
    binding = (getattr(args, '_binding', None)
               or getattr(args, '_parent_binding', None))
    if binding is None:
        parser.print_usage()
        return 2
    bound = BINDINGS.get(tuple(binding))
    if bound is None:
        print(f"no adapter bound for {' '.join(binding)} — not implemented")
        return 1
    values = {key: value for key, value in vars(args).items()
              if key not in ('command', 'subcommand', '_binding',
                             '_parent_binding', 'db')}
    choice, present = _choose(bound, values)
    trouble = _incomplete(choice, bound, present)
    if trouble:
        print(f"error: {' '.join(binding)}: {trouble}")
        return 1
    try:
        _show(_call(choice, values, deps))
    except Exception as error:
        print(f"error: {_error_text(error)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

