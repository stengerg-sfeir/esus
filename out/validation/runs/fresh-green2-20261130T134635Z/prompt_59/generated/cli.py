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


MODELS = ['Customer', 'Discount', 'Order', 'OrderLine', 'Product', 'Tax']
REPOSITORIES = ['CustomerRepository', 'DiscountRepository', 'OrderLineRepository', 'OrderRepository', 'ProductRepository', 'TaxRepository']
SERVICES = ['CustomerService']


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
    'create_customer': {
        'service': 'CustomerRepository',
        'method': 'create',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('email', ('email', 'DIRECT', True)),
            ('phone', ('phone', 'DIRECT', False)),
        ],
        'argv': {'name': 'name', 'email': 'email', 'phone': 'phone'},
        'targets': {'name': None, 'email': None, 'phone': None},
        'assembled': [],
        'creates': True,
    },
    'create_discount': {
        'service': 'DiscountRepository',
        'method': 'create',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('discount_type', ('discount_type', 'DIRECT', True)),
            ('value', ('value', 'DECIMAL_TO_CENTS', True)),
            ('applies_to', ('applies_to', 'DIRECT', False)),
        ],
        'argv': {'name': 'name', 'discount_type': 'discount_type', 'value': 'value', 'applies_to': 'applies_to'},
        'targets': {'name': None, 'discount_type': None, 'value': None, 'applies_to': None},
        'assembled': [],
        'creates': True,
    },
    'create_order': {
        'service': 'OrderRepository',
        'method': 'create',
        'fields': [
            ('customer_id', ('customer_id', 'LOOKUP_ID', True)),
            ('order_date', ('order_date', 'ISO_DATE', True)),
            ('status', ('status', 'DIRECT', True)),
            ('total_amount', ('total_amount', 'DECIMAL_TO_CENTS', True)),
        ],
        'argv': {'customer_id': 'customer_id', 'order_date': 'order_date', 'status': 'status', 'total_amount': 'total_amount'},
        'targets': {'customer_id': None, 'order_date': None, 'status': None, 'total_amount': None},
        'assembled': [],
        'creates': True,
    },
    'create_order_line': {
        'service': 'OrderLineRepository',
        'method': 'create',
        'fields': [
            ('order_id', ('order_id', 'LOOKUP_ID', True)),
            ('product_id', ('product_id', 'LOOKUP_ID', True)),
            ('quantity', ('quantity', 'DIRECT', True)),
            ('unit_price', ('unit_price', 'DECIMAL_TO_CENTS', True)),
            ('line_total', ('line_total', 'DECIMAL_TO_CENTS', True)),
        ],
        'argv': {'order_id': 'order_id', 'product_id': 'product_id', 'quantity': 'quantity', 'unit_price': 'unit_price', 'line_total': 'line_total'},
        'targets': {'order_id': None, 'product_id': None, 'quantity': None, 'unit_price': None, 'line_total': None},
        'assembled': [],
        'creates': True,
    },
    'create_product': {
        'service': 'ProductRepository',
        'method': 'create',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('description', ('description', 'DIRECT', False)),
            ('price', ('price', 'DECIMAL_TO_CENTS', True)),
            ('stock_quantity', ('stock_quantity', 'DIRECT', True)),
        ],
        'argv': {'name': 'name', 'description': 'description', 'price': 'price', 'stock_quantity': 'stock_quantity'},
        'targets': {'name': None, 'description': None, 'price': None, 'stock_quantity': None},
        'assembled': [],
        'creates': True,
    },
    'create_tax': {
        'service': 'TaxRepository',
        'method': 'create',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('rate', ('rate', 'DIRECT', True)),
            ('taxable_type', ('taxable_type', 'DIRECT', True)),
        ],
        'argv': {'name': 'name', 'rate': 'rate', 'taxable_type': 'taxable_type'},
        'targets': {'name': None, 'rate': None, 'taxable_type': None},
        'assembled': [],
        'creates': True,
    },
    'delete_customer': {
        'service': 'CustomerRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
            ('phone', ('phone', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'email': 'email', 'phone': 'phone'},
        'targets': {'id': None, 'name': None, 'email': None, 'phone': None},
        'assembled': [],
        'creates': False,
    },
    'delete_product': {
        'service': 'ProductRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('description', ('description', 'DIRECT', False)),
            ('price', ('price', 'DECIMAL_TO_CENTS', False)),
            ('stock_quantity', ('stock_quantity', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'description': 'description', 'price': 'price', 'stock_quantity': 'stock_quantity'},
        'targets': {'id': None, 'name': None, 'description': None, 'price': None, 'stock_quantity': None},
        'assembled': [],
        'creates': False,
    },
    'export_customers_to_csv': {
        'service': 'CustomerService',
        'method': 'export_customers_to_csv',
        'fields': [
            ('file_path', ('file_path', 'DIRECT', False)),
        ],
        'argv': {'file_path': 'file_path'},
        'targets': {'file_path': None},
        'assembled': [],
        'creates': False,
    },
    'taxdelete': {
        'service': 'TaxRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('rate', ('rate', 'DIRECT', False)),
            ('taxable_type', ('taxable_type', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'rate': 'rate', 'taxable_type': 'taxable_type'},
        'targets': {'id': None, 'name': None, 'rate': None, 'taxable_type': None},
        'assembled': [],
        'creates': False,
    },
    'taxupdate': {
        'service': 'TaxRepository',
        'method': 'update',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('rate', ('rate', 'DIRECT', False)),
            ('taxable_type', ('taxable_type', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'rate': 'rate', 'taxable_type': 'taxable_type'},
        'targets': {'id': None, 'name': None, 'rate': None, 'taxable_type': None},
        'assembled': [],
        'creates': False,
    },
    'update_customer': {
        'service': 'CustomerRepository',
        'method': 'update',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', True)),
            ('email', ('email', 'DIRECT', True)),
            ('phone', ('phone', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'email': 'email', 'phone': 'phone'},
        'targets': {'id': None, 'name': None, 'email': None, 'phone': None},
        'assembled': [],
        'creates': False,
    },
    'update_product': {
        'service': 'ProductRepository',
        'method': 'update',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', True)),
            ('description', ('description', 'DIRECT', False)),
            ('price', ('price', 'DECIMAL_TO_CENTS', True)),
            ('stock_quantity', ('stock_quantity', 'DIRECT', True)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'description': 'description', 'price': 'price', 'stock_quantity': 'stock_quantity'},
        'targets': {'id': None, 'name': None, 'description': None, 'price': None, 'stock_quantity': None},
        'assembled': [],
        'creates': False,
    },
}


BINDINGS = {  # (command, subcommand) -> [(action, score, need)]
    ('Customer', 'add'): [('create_customer', 26, ())],
    ('Customer', 'delete'): [('delete_customer', 35, ())],
    ('Customer', 'export'): [('export_customers_to_csv', 17, ())],
    ('Customer', 'update'): [('update_customer', 35, ())],
    ('Discount', 'add'): [('create_discount', 32, ())],
    ('Order', 'add'): [('create_order', 32, ())],
    ('OrderLine', 'add'): [('create_order_line', 38, ())],
    ('Product', 'add'): [('create_product', 32, ())],
    ('Product', 'delete'): [('delete_product', 41, ())],
    ('Product', 'update'): [('update_product', 41, ())],
    ('Tax', 'add'): [('create_tax', 26, ())],
    ('Tax', 'delete'): [('taxdelete', 35, ())],
    ('Tax', 'update'): [('taxupdate', 35, ())],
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


DEFAULT_DB = 'prompt_59.db'


def build_parser():
    parser = argparse.ArgumentParser(prog='prompt_59')
    parser.add_argument('--db', default=None,
                        help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))
    sub = parser.add_subparsers(dest='command')
    p_Customer = sub.add_parser('Customer')
    sub_Customer = p_Customer.add_subparsers(dest='subcommand')
    p_Customer_add = sub_Customer.add_parser('add')
    p_Customer_add.add_argument('--name', type=str, required=True, dest='name')
    p_Customer_add.add_argument('--email', type=str, required=True, dest='email')
    p_Customer_add.add_argument('--phone', type=str, required=False, dest='phone')
    p_Customer_add.set_defaults(_binding=('Customer', 'add'))
    p_Customer_delete = sub_Customer.add_parser('delete')
    p_Customer_delete.add_argument('--id', type=int, required=True, dest='id')
    p_Customer_delete.add_argument('--name', type=str, required=False, dest='name')
    p_Customer_delete.add_argument('--email', type=str, required=False, dest='email')
    p_Customer_delete.add_argument('--phone', type=str, required=False, dest='phone')
    p_Customer_delete.set_defaults(_binding=('Customer', 'delete'))
    p_Customer_export = sub_Customer.add_parser('export')
    p_Customer_export.add_argument('--file-path', type=str, required=False, dest='file_path')
    p_Customer_export.set_defaults(_binding=('Customer', 'export'))
    p_Customer_update = sub_Customer.add_parser('update')
    p_Customer_update.add_argument('--id', type=int, required=True, dest='id')
    p_Customer_update.add_argument('--name', type=str, required=True, dest='name')
    p_Customer_update.add_argument('--email', type=str, required=True, dest='email')
    p_Customer_update.add_argument('--phone', type=str, required=False, dest='phone')
    p_Customer_update.set_defaults(_binding=('Customer', 'update'))
    p_Discount = sub.add_parser('Discount')
    sub_Discount = p_Discount.add_subparsers(dest='subcommand')
    p_Discount_add = sub_Discount.add_parser('add')
    p_Discount_add.add_argument('--name', type=str, required=True, dest='name')
    p_Discount_add.add_argument('--discount-type', type=str, required=True, dest='discount_type')
    p_Discount_add.add_argument('--value', type=int, required=True, dest='value')
    p_Discount_add.add_argument('--applies-to', type=str, required=False, dest='applies_to')
    p_Discount_add.set_defaults(_binding=('Discount', 'add'))
    p_Order = sub.add_parser('Order')
    sub_Order = p_Order.add_subparsers(dest='subcommand')
    p_Order_add = sub_Order.add_parser('add')
    p_Order_add.add_argument('--customer-id', type=int, required=True, dest='customer_id')
    p_Order_add.add_argument('--order-date', type=str, required=True, dest='order_date')
    p_Order_add.add_argument('--status', type=str, required=True, dest='status')
    p_Order_add.add_argument('--total-amount', type=int, required=True, dest='total_amount')
    p_Order_add.set_defaults(_binding=('Order', 'add'))
    p_OrderLine = sub.add_parser('OrderLine')
    sub_OrderLine = p_OrderLine.add_subparsers(dest='subcommand')
    p_OrderLine_add = sub_OrderLine.add_parser('add')
    p_OrderLine_add.add_argument('--order-id', type=int, required=True, dest='order_id')
    p_OrderLine_add.add_argument('--product-id', type=int, required=True, dest='product_id')
    p_OrderLine_add.add_argument('--quantity', type=int, required=True, dest='quantity')
    p_OrderLine_add.add_argument('--unit-price', type=int, required=True, dest='unit_price')
    p_OrderLine_add.add_argument('--line-total', type=int, required=True, dest='line_total')
    p_OrderLine_add.set_defaults(_binding=('OrderLine', 'add'))
    p_Product = sub.add_parser('Product')
    sub_Product = p_Product.add_subparsers(dest='subcommand')
    p_Product_add = sub_Product.add_parser('add')
    p_Product_add.add_argument('--name', type=str, required=True, dest='name')
    p_Product_add.add_argument('--description', type=str, required=False, dest='description')
    p_Product_add.add_argument('--price', type=int, required=True, dest='price')
    p_Product_add.add_argument('--stock-quantity', type=int, required=True, dest='stock_quantity')
    p_Product_add.set_defaults(_binding=('Product', 'add'))
    p_Product_delete = sub_Product.add_parser('delete')
    p_Product_delete.add_argument('--id', type=int, required=True, dest='id')
    p_Product_delete.add_argument('--name', type=str, required=False, dest='name')
    p_Product_delete.add_argument('--description', type=str, required=False, dest='description')
    p_Product_delete.add_argument('--price', type=int, required=False, dest='price')
    p_Product_delete.add_argument('--stock-quantity', type=int, required=False, dest='stock_quantity')
    p_Product_delete.set_defaults(_binding=('Product', 'delete'))
    p_Product_update = sub_Product.add_parser('update')
    p_Product_update.add_argument('--id', type=int, required=True, dest='id')
    p_Product_update.add_argument('--name', type=str, required=True, dest='name')
    p_Product_update.add_argument('--description', type=str, required=False, dest='description')
    p_Product_update.add_argument('--price', type=int, required=True, dest='price')
    p_Product_update.add_argument('--stock-quantity', type=int, required=True, dest='stock_quantity')
    p_Product_update.set_defaults(_binding=('Product', 'update'))
    p_Tax = sub.add_parser('Tax')
    sub_Tax = p_Tax.add_subparsers(dest='subcommand')
    p_Tax_add = sub_Tax.add_parser('add')
    p_Tax_add.add_argument('--name', type=str, required=True, dest='name')
    p_Tax_add.add_argument('--rate', type=int, required=True, dest='rate')
    p_Tax_add.add_argument('--taxable-type', type=str, required=True, dest='taxable_type')
    p_Tax_add.set_defaults(_binding=('Tax', 'add'))
    p_Tax_delete = sub_Tax.add_parser('delete')
    p_Tax_delete.add_argument('--id', type=int, required=True, dest='id')
    p_Tax_delete.add_argument('--name', type=str, required=False, dest='name')
    p_Tax_delete.add_argument('--rate', type=int, required=False, dest='rate')
    p_Tax_delete.add_argument('--taxable-type', type=str, required=False, dest='taxable_type')
    p_Tax_delete.set_defaults(_binding=('Tax', 'delete'))
    p_Tax_update = sub_Tax.add_parser('update')
    p_Tax_update.add_argument('--id', type=int, required=True, dest='id')
    p_Tax_update.add_argument('--name', type=str, required=False, dest='name')
    p_Tax_update.add_argument('--rate', type=int, required=False, dest='rate')
    p_Tax_update.add_argument('--taxable-type', type=str, required=False, dest='taxable_type')
    p_Tax_update.set_defaults(_binding=('Tax', 'update'))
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

