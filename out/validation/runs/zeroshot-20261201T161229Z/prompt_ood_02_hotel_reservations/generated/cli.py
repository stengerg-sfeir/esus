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


MODELS = ['Guest', 'Reservation', 'Room']
REPOSITORIES = ['GuestRepository', 'ReservationRepository', 'RoomRepository']
SERVICES = ['GuestService', 'ReservationService', 'RoomService']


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
    'checkout': {
        'service': 'ReservationService',
        'method': 'checkout_reservation',
        'fields': [
            ('reservation_id', ('reservation_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'reservation_id': 'reservation_id'},
        'targets': {'reservation_id': None},
        'assembled': [],
        'creates': False,
    },
    'guestadd': {
        'service': 'GuestRepository',
        'method': 'create',
        'fields': [
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'name': 'name', 'email': 'email'},
        'targets': {'name': None, 'email': None},
        'assembled': [],
        'creates': True,
    },
    'guestdelete': {
        'service': 'GuestRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'email': 'email'},
        'targets': {'id': None, 'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
    'guestlist': {
        'service': 'GuestRepository',
        'method': 'read_all',
        'fields': [
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'name': 'name', 'email': 'email'},
        'targets': {'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
    'guestregister': {
        'service': 'GuestService',
        'method': 'register_guest',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('email', ('email', 'DIRECT', True)),
        ],
        'argv': {'name': 'name', 'email': 'email'},
        'targets': {'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
    'guestupdate': {
        'service': 'GuestService',
        'method': 'update_guest',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'name': 'name', 'email': 'email'},
        'targets': {'id': None, 'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
    'reservationadd': {
        'service': 'ReservationService',
        'method': 'create_reservation',
        'fields': [
            ('guest_email', ('guest_email', 'DIRECT', False)),
            ('room_number', ('room_number', 'DIRECT', False)),
            ('nights', ('nights', 'DIRECT', False)),
            ('status', ('status', 'DIRECT', False)),
        ],
        'argv': {'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'targets': {'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'assembled': [],
        'creates': True,
    },
    'reservationdelete': {
        'service': 'ReservationRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('guest_email', ('guest_email', 'DIRECT', False)),
            ('room_number', ('room_number', 'DIRECT', False)),
            ('nights', ('nights', 'DIRECT', False)),
            ('status', ('status', 'DIRECT', False)),
        ],
        'argv': {'id': None, 'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'targets': {'id': None, 'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'assembled': [],
        'creates': False,
    },
    'reservationlist': {
        'service': 'ReservationRepository',
        'method': 'read_all',
        'fields': [
            ('guest_email', ('guest_email', 'DIRECT', False)),
            ('room_number', ('room_number', 'DIRECT', False)),
            ('nights', ('nights', 'DIRECT', False)),
            ('status', ('status', 'DIRECT', False)),
        ],
        'argv': {'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'targets': {'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'assembled': [],
        'creates': False,
    },
    'reservationupdate': {
        'service': 'ReservationService',
        'method': 'update_reservation',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('guest_email', ('guest_email', 'DIRECT', False)),
            ('room_number', ('room_number', 'DIRECT', False)),
            ('nights', ('nights', 'DIRECT', False)),
            ('status', ('status', 'DIRECT', False)),
        ],
        'argv': {'id': None, 'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'targets': {'id': None, 'guest_email': None, 'room_number': None, 'nights': None, 'status': None},
        'assembled': [],
        'creates': False,
    },
    'reserve': {
        'service': 'ReservationService',
        'method': 'reserve_room',
        'fields': [
            ('guest_email', ('guest_email', 'DIRECT', True)),
            ('room_number', ('room_number', 'DIRECT', True)),
            ('nights', ('nights', 'DIRECT', True)),
        ],
        'argv': {'guest_email': 'guest_email', 'room_number': 'room_number', 'nights': 'nights'},
        'targets': {'guest_email': None, 'room_number': None, 'nights': None},
        'assembled': [],
        'creates': False,
    },
    'roomadd': {
        'service': 'RoomService',
        'method': 'add_room',
        'fields': [
            ('number', ('number', 'DIRECT', True)),
            ('category', ('category', 'DIRECT', True)),
            ('rate', ('rate', 'DIRECT', True)),
        ],
        'argv': {'number': 'number', 'category': 'category', 'rate': 'rate'},
        'targets': {'number': None, 'category': None, 'rate': None},
        'assembled': [],
        'creates': True,
    },
    'roomdelete': {
        'service': 'RoomRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('number', ('number', 'DIRECT', False)),
            ('category', ('category', 'DIRECT', False)),
            ('rate', ('rate', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'number': 'number', 'category': 'category', 'rate': 'rate'},
        'targets': {'id': None, 'number': None, 'category': None, 'rate': None},
        'assembled': [],
        'creates': False,
    },
    'roomlist': {
        'service': 'RoomService',
        'method': 'list_rooms_by_category',
        'fields': [
            ('category', ('category', 'DIRECT', False)),
        ],
        'argv': {'category': 'category'},
        'targets': {'category': None},
        'assembled': [],
        'creates': False,
    },
    'roomupdate': {
        'service': 'RoomService',
        'method': 'update_room',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('number', ('number', 'DIRECT', False)),
            ('category', ('category', 'DIRECT', False)),
            ('rate', ('rate', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'number': 'number', 'category': 'category', 'rate': 'rate'},
        'targets': {'id': None, 'number': None, 'category': None, 'rate': None},
        'assembled': [],
        'creates': False,
    },
}


BINDINGS = {  # (command, subcommand) -> [(action, score, need)]
    ('checkout', None): [('checkout', 13, ())],
    ('guest', 'add'): [('guestadd', 21, ())],
    ('guest', 'delete'): [('guestdelete', 29, ())],
    ('guest', 'list'): [('guestlist', 21, ())],
    ('guest', 'register'): [('guestregister', 23, ())],
    ('guest', 'update'): [('guestupdate', 29, ())],
    ('reserve', None): [('reserve', 25, ())],
    ('room', 'add'): [('roomadd', 29, ())],
    ('room', 'delete'): [('roomdelete', 35, ())],
    ('room', 'list'): [('roomlist', 17, ())],
    ('room', 'update'): [('roomupdate', 35, ())],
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


DEFAULT_DB = 'prompt_ood_02_hotel_reservations.db'


def build_parser():
    parser = argparse.ArgumentParser(prog='prompt_ood_02_hotel_reservations')
    parser.add_argument('--db', default=None,
                        help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))
    sub = parser.add_subparsers(dest='command')
    p_room = sub.add_parser('room')
    sub_room = p_room.add_subparsers(dest='subcommand')
    p_room_add = sub_room.add_parser('add')
    p_room_add.add_argument('--number', '-n', type=str, required=True, dest='number')
    p_room_add.add_argument('--category', '-c', type=str, required=True, dest='category')
    p_room_add.add_argument('--rate', '-r', type=float, required=True, dest='rate')
    p_room_add.set_defaults(_binding=('room', 'add'))
    p_room_list = sub_room.add_parser('list')
    p_room_list.add_argument('--category', '-c', type=str, required=False, dest='category')
    p_room_list.set_defaults(_binding=('room', 'list'))
    p_room_update = sub_room.add_parser('update')
    p_room_update.add_argument('--id', type=int, required=True, dest='id')
    p_room_update.add_argument('--number', type=str, required=False, dest='number')
    p_room_update.add_argument('--category', type=str, required=False, dest='category')
    p_room_update.add_argument('--rate', type=float, required=False, dest='rate')
    p_room_update.set_defaults(_binding=('room', 'update'))
    p_room_delete = sub_room.add_parser('delete')
    p_room_delete.add_argument('--id', type=int, required=True, dest='id')
    p_room_delete.add_argument('--number', type=str, required=False, dest='number')
    p_room_delete.add_argument('--category', type=str, required=False, dest='category')
    p_room_delete.add_argument('--rate', type=float, required=False, dest='rate')
    p_room_delete.set_defaults(_binding=('room', 'delete'))
    p_guest = sub.add_parser('guest')
    sub_guest = p_guest.add_subparsers(dest='subcommand')
    p_guest_register = sub_guest.add_parser('register')
    p_guest_register.add_argument('--name', '-n', type=str, required=True, dest='name')
    p_guest_register.add_argument('--email', '-e', type=str, required=True, dest='email')
    p_guest_register.set_defaults(_binding=('guest', 'register'))
    p_guest_add = sub_guest.add_parser('add')
    p_guest_add.add_argument('--name', type=str, required=False, dest='name')
    p_guest_add.add_argument('--email', type=str, required=False, dest='email')
    p_guest_add.set_defaults(_binding=('guest', 'add'))
    p_guest_list = sub_guest.add_parser('list')
    p_guest_list.add_argument('--name', type=str, required=False, dest='name')
    p_guest_list.add_argument('--email', type=str, required=False, dest='email')
    p_guest_list.set_defaults(_binding=('guest', 'list'))
    p_guest_update = sub_guest.add_parser('update')
    p_guest_update.add_argument('--id', type=int, required=True, dest='id')
    p_guest_update.add_argument('--name', type=str, required=False, dest='name')
    p_guest_update.add_argument('--email', type=str, required=False, dest='email')
    p_guest_update.set_defaults(_binding=('guest', 'update'))
    p_guest_delete = sub_guest.add_parser('delete')
    p_guest_delete.add_argument('--id', type=int, required=True, dest='id')
    p_guest_delete.add_argument('--name', type=str, required=False, dest='name')
    p_guest_delete.add_argument('--email', type=str, required=False, dest='email')
    p_guest_delete.set_defaults(_binding=('guest', 'delete'))
    p_reserve = sub.add_parser('reserve')
    p_reserve.add_argument('--guest-email', '-e', type=str, required=True, dest='guest_email')
    p_reserve.add_argument('--room-number', '-r', type=str, required=True, dest='room_number')
    p_reserve.add_argument('--nights', '-n', type=int, required=True, dest='nights')
    p_reserve.set_defaults(_binding=('reserve', None))
    p_checkout = sub.add_parser('checkout')
    p_checkout.add_argument('--reservation-id', '-r', type=int, required=True, dest='reservation_id')
    p_checkout.set_defaults(_binding=('checkout', None))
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

