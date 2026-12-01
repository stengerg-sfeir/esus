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


MODELS = ['Book', 'BorrowRecord', 'Member']
REPOSITORIES = ['BookRepository', 'BorrowRecordRepository', 'MemberRepository']
SERVICES = ['AvailabilityService', 'BookService', 'BookStatusService', 'BorrowHistoryService', 'BorrowingPolicyService', 'BorrowingService', 'BorrowRecordService', 'BorrowStatusService', 'BorrowValidationService', 'LibraryReportService', 'MemberService', 'StockService', 'ValidationService']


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
    'bookadd': {
        'service': 'BookService',
        'method': 'create_book',
        'fields': [
            ('title', ('title', 'DIRECT', True)),
            ('author', ('author', 'DIRECT', True)),
            ('isbn', ('isbn', 'DIRECT', True)),
            ('available_status', ('available_status', 'DIRECT', True)),
            ('borrow_status', ('borrow_status', 'DIRECT', True)),
        ],
        'argv': {'title': 'title', 'author': 'author', 'isbn': 'isbn', 'available_status': 'available_status', 'borrow_status': 'borrow_status'},
        'targets': {'title': None, 'author': None, 'isbn': None, 'available_status': None, 'borrow_status': None},
        'assembled': [],
        'creates': True,
    },
    'bookdelete': {
        'service': 'BookService',
        'method': 'delete_book',
        'fields': [
            ('book_id', ('book_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'book_id': 'book_id'},
        'targets': {'book_id': None},
        'assembled': [],
        'creates': False,
    },
    'bookupdate': {
        'service': 'BookService',
        'method': 'update_book',
        'fields': [
            ('book_id', ('book_id', 'LOOKUP_ID', False)),
            ('title', ('title', 'DIRECT', False)),
            ('author', ('author', 'DIRECT', False)),
            ('isbn', ('isbn', 'DIRECT', False)),
            ('available_status', ('available_status', 'DIRECT', False)),
            ('borrow_status', ('borrow_status', 'DIRECT', False)),
        ],
        'argv': {'book_id': 'book_id', 'title': 'title', 'author': 'author', 'isbn': 'isbn', 'available_status': 'available_status', 'borrow_status': 'borrow_status'},
        'targets': {'book_id': None, 'title': None, 'author': None, 'isbn': None, 'available_status': None, 'borrow_status': None},
        'assembled': [],
        'creates': False,
    },
    'borrowrecordadd': {
        'service': 'BorrowRecordService',
        'method': 'create_borrow_record',
        'fields': [
            ('book_id', ('book_id', 'LOOKUP_ID', True)),
            ('member_id', ('member_id', 'LOOKUP_ID', True)),
            ('borrow_date', ('borrow_date', 'ISO_DATE', True)),
            ('return_date', ('return_date', 'ISO_DATE', True)),
        ],
        'argv': {'book_id': 'book_id', 'member_id': 'member_id', 'borrow_date': 'borrow_date', 'return_date': 'return_date'},
        'targets': {'book_id': None, 'member_id': None, 'borrow_date': None, 'return_date': None},
        'assembled': [],
        'creates': True,
    },
    'borrowrecorddelete': {
        'service': 'BorrowRecordService',
        'method': 'delete_borrow_record',
        'fields': [
            ('borrow_id', ('borrow_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'borrow_id': 'borrow_id'},
        'targets': {'borrow_id': None},
        'assembled': [],
        'creates': False,
    },
    'borrowrecordupdate': {
        'service': 'BorrowRecordService',
        'method': 'update_borrow_record',
        'fields': [
            ('borrow_id', ('borrow_id', 'LOOKUP_ID', False)),
            ('book_id', ('book_id', 'LOOKUP_ID', False)),
            ('member_id', ('member_id', 'LOOKUP_ID', False)),
            ('borrow_date', ('borrow_date', 'ISO_DATE', False)),
            ('return_date', ('return_date', 'ISO_DATE', False)),
        ],
        'argv': {'borrow_id': 'borrow_id', 'book_id': 'book_id', 'member_id': 'member_id', 'borrow_date': 'borrow_date', 'return_date': 'return_date'},
        'targets': {'borrow_id': None, 'book_id': None, 'member_id': None, 'borrow_date': None, 'return_date': None},
        'assembled': [],
        'creates': False,
    },
    'memberadd': {
        'service': 'MemberService',
        'method': 'create_member',
        'fields': [
            ('name', ('name', 'DIRECT', True)),
            ('email', ('email', 'DIRECT', True)),
        ],
        'argv': {'name': 'name', 'email': 'email'},
        'targets': {'name': None, 'email': None},
        'assembled': [],
        'creates': True,
    },
    'memberdelete': {
        'service': 'MemberService',
        'method': 'delete_member',
        'fields': [
            ('member_id', ('member_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'member_id': 'member_id'},
        'targets': {'member_id': None},
        'assembled': [],
        'creates': False,
    },
    'memberupdate': {
        'service': 'MemberService',
        'method': 'update_member',
        'fields': [
            ('member_id', ('member_id', 'LOOKUP_ID', False)),
            ('name', ('name', 'DIRECT', False)),
            ('email', ('email', 'DIRECT', False)),
        ],
        'argv': {'member_id': 'member_id', 'name': 'name', 'email': 'email'},
        'targets': {'member_id': None, 'name': None, 'email': None},
        'assembled': [],
        'creates': False,
    },
}


BINDINGS = {  # (command, subcommand) -> [(action, score, need)]
    ('Book', 'add'): [('bookadd', 39, ())],
    ('Book', 'delete'): [('bookdelete', 17, ())],
    ('Book', 'update'): [('bookupdate', 47, ())],
    ('BorrowRecord', 'add'): [('borrowrecordadd', 33, ())],
    ('BorrowRecord', 'delete'): [('borrowrecorddelete', 17, ())],
    ('BorrowRecord', 'update'): [('borrowrecordupdate', 41, ())],
    ('Member', 'add'): [('memberadd', 21, ())],
    ('Member', 'delete'): [('memberdelete', 17, ())],
    ('Member', 'update'): [('memberupdate', 29, ())],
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


DEFAULT_DB = 'prompt_52.db'


def build_parser():
    parser = argparse.ArgumentParser(prog='prompt_52')
    parser.add_argument('--db', default=None,
                        help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))
    sub = parser.add_subparsers(dest='command')
    p_Book = sub.add_parser('Book')
    sub_Book = p_Book.add_subparsers(dest='subcommand')
    p_Book_add = sub_Book.add_parser('add')
    p_Book_add.add_argument('--title', type=str, required=True, dest='title')
    p_Book_add.add_argument('--author', type=str, required=True, dest='author')
    p_Book_add.add_argument('--isbn', type=str, required=True, dest='isbn')
    p_Book_add.add_argument('--available-status', action='store_true', dest='available_status')
    p_Book_add.add_argument('--borrow-status', type=str, required=True, dest='borrow_status')
    p_Book_add.set_defaults(_binding=('Book', 'add'))
    p_Book_delete = sub_Book.add_parser('delete')
    p_Book_delete.add_argument('--book-id', type=int, required=True, dest='book_id')
    p_Book_delete.set_defaults(_binding=('Book', 'delete'))
    p_Book_update = sub_Book.add_parser('update')
    p_Book_update.add_argument('--book-id', type=int, required=False, dest='book_id')
    p_Book_update.add_argument('--title', type=str, required=False, dest='title')
    p_Book_update.add_argument('--author', type=str, required=False, dest='author')
    p_Book_update.add_argument('--isbn', type=str, required=False, dest='isbn')
    p_Book_update.add_argument('--available-status', action='store_true', dest='available_status')
    p_Book_update.add_argument('--borrow-status', type=str, required=False, dest='borrow_status')
    p_Book_update.set_defaults(_binding=('Book', 'update'))
    p_BorrowRecord = sub.add_parser('BorrowRecord')
    sub_BorrowRecord = p_BorrowRecord.add_subparsers(dest='subcommand')
    p_BorrowRecord_add = sub_BorrowRecord.add_parser('add')
    p_BorrowRecord_add.add_argument('--book-id', type=int, required=True, dest='book_id')
    p_BorrowRecord_add.add_argument('--member-id', type=int, required=True, dest='member_id')
    p_BorrowRecord_add.add_argument('--borrow-date', type=str, required=True, dest='borrow_date')
    p_BorrowRecord_add.add_argument('--return-date', type=str, required=True, dest='return_date')
    p_BorrowRecord_add.set_defaults(_binding=('BorrowRecord', 'add'))
    p_BorrowRecord_delete = sub_BorrowRecord.add_parser('delete')
    p_BorrowRecord_delete.add_argument('--borrow-id', type=int, required=True, dest='borrow_id')
    p_BorrowRecord_delete.set_defaults(_binding=('BorrowRecord', 'delete'))
    p_BorrowRecord_update = sub_BorrowRecord.add_parser('update')
    p_BorrowRecord_update.add_argument('--borrow-id', type=int, required=False, dest='borrow_id')
    p_BorrowRecord_update.add_argument('--book-id', type=int, required=False, dest='book_id')
    p_BorrowRecord_update.add_argument('--member-id', type=int, required=False, dest='member_id')
    p_BorrowRecord_update.add_argument('--borrow-date', type=str, required=False, dest='borrow_date')
    p_BorrowRecord_update.add_argument('--return-date', type=str, required=False, dest='return_date')
    p_BorrowRecord_update.set_defaults(_binding=('BorrowRecord', 'update'))
    p_Member = sub.add_parser('Member')
    sub_Member = p_Member.add_subparsers(dest='subcommand')
    p_Member_add = sub_Member.add_parser('add')
    p_Member_add.add_argument('--name', type=str, required=True, dest='name')
    p_Member_add.add_argument('--email', type=str, required=True, dest='email')
    p_Member_add.set_defaults(_binding=('Member', 'add'))
    p_Member_delete = sub_Member.add_parser('delete')
    p_Member_delete.add_argument('--member-id', type=int, required=True, dest='member_id')
    p_Member_delete.set_defaults(_binding=('Member', 'delete'))
    p_Member_update = sub_Member.add_parser('update')
    p_Member_update.add_argument('--member-id', type=int, required=False, dest='member_id')
    p_Member_update.add_argument('--name', type=str, required=False, dest='name')
    p_Member_update.add_argument('--email', type=str, required=False, dest='email')
    p_Member_update.set_defaults(_binding=('Member', 'update'))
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

