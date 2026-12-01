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


MODELS = ['ExperimentAllocation', 'ReagentBatch', 'StorageUnit']
REPOSITORIES = ['ExperimentAllocationRepository', 'ReagentBatchRepository', 'StorageUnitRepository']
SERVICES = ['ExperimentAllocationService', 'ReagentBatchService']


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
    'experimentallocationadd': {
        'service': 'ExperimentAllocationService',
        'method': 'create_experiment_allocation',
        'fields': [
            ('batch_id', ('batch_id', 'LOOKUP_ID', True)),
            ('researcher_email', ('researcher_email', 'DIRECT', True)),
            ('vials_allocated', ('vials_allocated', 'DIRECT', True)),
            ('status', ('status', 'DIRECT', True)),
        ],
        'argv': {'batch_id': 'batch_id', 'researcher_email': 'researcher_email', 'vials_allocated': 'vials_allocated', 'status': 'status'},
        'targets': {'batch_id': None, 'researcher_email': None, 'vials_allocated': None, 'status': None},
        'assembled': [],
        'creates': True,
    },
    'experimentallocationdelete': {
        'service': 'ExperimentAllocationService',
        'method': 'delete_experiment_allocation',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
        ],
        'argv': {'id': 'id'},
        'targets': {'id': None},
        'assembled': [],
        'creates': False,
    },
    'experimentallocationupdate': {
        'service': 'ExperimentAllocationService',
        'method': 'update_experiment_allocation',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', False)),
            ('batch_id', ('batch_id', 'LOOKUP_ID', False)),
            ('researcher_email', ('researcher_email', 'DIRECT', False)),
            ('vials_allocated', ('vials_allocated', 'DIRECT', False)),
            ('status', ('status', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'batch_id': 'batch_id', 'researcher_email': 'researcher_email', 'vials_allocated': 'vials_allocated', 'status': 'status'},
        'targets': {'id': None, 'batch_id': None, 'researcher_email': None, 'vials_allocated': None, 'status': None},
        'assembled': [],
        'creates': False,
    },
    'reagentbatchadd': {
        'service': 'ReagentBatchService',
        'method': 'create_reagent_batch',
        'fields': [
            ('lot_number', ('lot_number', 'DIRECT', True)),
            ('chemical_name', ('chemical_name', 'DIRECT', True)),
            ('unit_cost', ('unit_cost', 'DECIMAL_TO_CENTS', True)),
            ('internal_transfer_price', ('internal_transfer_price', 'DECIMAL_TO_CENTS', True)),
            ('vial_count', ('vial_count', 'DIRECT', True)),
            ('min_temp_celsius', ('min_temp_celsius', 'DIRECT', True)),
            ('max_temp_celsius', ('max_temp_celsius', 'DIRECT', True)),
            ('storage_unit_id', ('storage_unit_id', 'LOOKUP_ID', True)),
        ],
        'argv': {'lot_number': 'lot_number', 'chemical_name': 'chemical_name', 'unit_cost': 'unit_cost', 'internal_transfer_price': 'internal_transfer_price', 'vial_count': 'vial_count', 'min_temp_celsius': 'min_temp_celsius', 'max_temp_celsius': 'max_temp_celsius', 'storage_unit_id': 'storage_unit_id'},
        'targets': {'lot_number': None, 'chemical_name': None, 'unit_cost': None, 'internal_transfer_price': None, 'vial_count': None, 'min_temp_celsius': None, 'max_temp_celsius': None, 'storage_unit_id': None},
        'assembled': [],
        'creates': True,
    },
    'reagentbatchdelete': {
        'service': 'ReagentBatchService',
        'method': 'delete_reagent_batch',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
        ],
        'argv': {'id': 'id'},
        'targets': {'id': None},
        'assembled': [],
        'creates': False,
    },
    'reagentbatchupdate': {
        'service': 'ReagentBatchService',
        'method': 'update_reagent_batch',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', False)),
            ('lot_number', ('lot_number', 'DIRECT', False)),
            ('chemical_name', ('chemical_name', 'DIRECT', False)),
            ('unit_cost', ('unit_cost', 'DECIMAL_TO_CENTS', False)),
            ('internal_transfer_price', ('internal_transfer_price', 'DECIMAL_TO_CENTS', False)),
            ('vial_count', ('vial_count', 'DIRECT', False)),
            ('min_temp_celsius', ('min_temp_celsius', 'DIRECT', False)),
            ('max_temp_celsius', ('max_temp_celsius', 'DIRECT', False)),
            ('storage_unit_id', ('storage_unit_id', 'LOOKUP_ID', False)),
        ],
        'argv': {'id': 'id', 'lot_number': 'lot_number', 'chemical_name': 'chemical_name', 'unit_cost': 'unit_cost', 'internal_transfer_price': 'internal_transfer_price', 'vial_count': 'vial_count', 'min_temp_celsius': 'min_temp_celsius', 'max_temp_celsius': 'max_temp_celsius', 'storage_unit_id': 'storage_unit_id'},
        'targets': {'id': None, 'lot_number': None, 'chemical_name': None, 'unit_cost': None, 'internal_transfer_price': None, 'vial_count': None, 'min_temp_celsius': None, 'max_temp_celsius': None, 'storage_unit_id': None},
        'assembled': [],
        'creates': False,
    },
    'storageunitadd': {
        'service': 'StorageUnitRepository',
        'method': 'create',
        'fields': [
            ('unit_code', ('unit_code', 'DIRECT', False)),
            ('target_temp_celsius', ('target_temp_celsius', 'DIRECT', False)),
            ('max_vials', ('max_vials', 'DIRECT', False)),
        ],
        'argv': {'unit_code': 'unit_code', 'target_temp_celsius': 'target_temp_celsius', 'max_vials': 'max_vials'},
        'targets': {'unit_code': None, 'target_temp_celsius': None, 'max_vials': None},
        'assembled': [],
        'creates': True,
    },
    'storageunitdelete': {
        'service': 'StorageUnitRepository',
        'method': 'delete',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('unit_code', ('unit_code', 'DIRECT', False)),
            ('target_temp_celsius', ('target_temp_celsius', 'DIRECT', False)),
            ('max_vials', ('max_vials', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'unit_code': 'unit_code', 'target_temp_celsius': 'target_temp_celsius', 'max_vials': 'max_vials'},
        'targets': {'id': None, 'unit_code': None, 'target_temp_celsius': None, 'max_vials': None},
        'assembled': [],
        'creates': False,
    },
    'storageunitupdate': {
        'service': 'StorageUnitRepository',
        'method': 'update',
        'fields': [
            ('id', ('id', 'LOOKUP_ID', True)),
            ('unit_code', ('unit_code', 'DIRECT', False)),
            ('target_temp_celsius', ('target_temp_celsius', 'DIRECT', False)),
            ('max_vials', ('max_vials', 'DIRECT', False)),
        ],
        'argv': {'id': 'id', 'unit_code': 'unit_code', 'target_temp_celsius': 'target_temp_celsius', 'max_vials': 'max_vials'},
        'targets': {'id': None, 'unit_code': None, 'target_temp_celsius': None, 'max_vials': None},
        'assembled': [],
        'creates': False,
    },
}


BINDINGS = {  # (command, subcommand) -> [(action, score, need)]
    ('ExperimentAllocation', 'add'): [('experimentallocationadd', 33, ())],
    ('ExperimentAllocation', 'delete'): [('experimentallocationdelete', 17, ())],
    ('ExperimentAllocation', 'update'): [('experimentallocationupdate', 41, ())],
    ('ReagentBatch', 'add'): [('reagentbatchadd', 57, ())],
    ('ReagentBatch', 'delete'): [('reagentbatchdelete', 17, ())],
    ('ReagentBatch', 'update'): [('reagentbatchupdate', 65, ())],
    ('StorageUnit', 'add'): [('storageunitadd', 27, ())],
    ('StorageUnit', 'delete'): [('storageunitdelete', 35, ())],
    ('StorageUnit', 'update'): [('storageunitupdate', 35, ())],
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


DEFAULT_DB = 'prompt_ood_03_lab_reagents.db'


def build_parser():
    parser = argparse.ArgumentParser(prog='prompt_ood_03_lab_reagents')
    parser.add_argument('--db', default=None,
                        help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))
    sub = parser.add_subparsers(dest='command')
    p_ExperimentAllocation = sub.add_parser('ExperimentAllocation')
    sub_ExperimentAllocation = p_ExperimentAllocation.add_subparsers(dest='subcommand')
    p_ExperimentAllocation_add = sub_ExperimentAllocation.add_parser('add')
    p_ExperimentAllocation_add.add_argument('--batch-id', type=int, required=True, dest='batch_id')
    p_ExperimentAllocation_add.add_argument('--researcher-email', type=str, required=True, dest='researcher_email')
    p_ExperimentAllocation_add.add_argument('--vials-allocated', type=int, required=True, dest='vials_allocated')
    p_ExperimentAllocation_add.add_argument('--status', type=str, required=True, dest='status')
    p_ExperimentAllocation_add.set_defaults(_binding=('ExperimentAllocation', 'add'))
    p_ExperimentAllocation_delete = sub_ExperimentAllocation.add_parser('delete')
    p_ExperimentAllocation_delete.add_argument('--id', type=int, required=True, dest='id')
    p_ExperimentAllocation_delete.set_defaults(_binding=('ExperimentAllocation', 'delete'))
    p_ExperimentAllocation_update = sub_ExperimentAllocation.add_parser('update')
    p_ExperimentAllocation_update.add_argument('--id', type=int, required=False, dest='id')
    p_ExperimentAllocation_update.add_argument('--batch-id', type=int, required=False, dest='batch_id')
    p_ExperimentAllocation_update.add_argument('--researcher-email', type=str, required=False, dest='researcher_email')
    p_ExperimentAllocation_update.add_argument('--vials-allocated', type=int, required=False, dest='vials_allocated')
    p_ExperimentAllocation_update.add_argument('--status', type=str, required=False, dest='status')
    p_ExperimentAllocation_update.set_defaults(_binding=('ExperimentAllocation', 'update'))
    p_ReagentBatch = sub.add_parser('ReagentBatch')
    sub_ReagentBatch = p_ReagentBatch.add_subparsers(dest='subcommand')
    p_ReagentBatch_add = sub_ReagentBatch.add_parser('add')
    p_ReagentBatch_add.add_argument('--lot-number', type=str, required=True, dest='lot_number')
    p_ReagentBatch_add.add_argument('--chemical-name', type=str, required=True, dest='chemical_name')
    p_ReagentBatch_add.add_argument('--unit-cost', type=float, required=True, dest='unit_cost')
    p_ReagentBatch_add.add_argument('--internal-transfer-price', type=float, required=True, dest='internal_transfer_price')
    p_ReagentBatch_add.add_argument('--vial-count', type=int, required=True, dest='vial_count')
    p_ReagentBatch_add.add_argument('--min-temp-celsius', type=float, required=True, dest='min_temp_celsius')
    p_ReagentBatch_add.add_argument('--max-temp-celsius', type=float, required=True, dest='max_temp_celsius')
    p_ReagentBatch_add.add_argument('--storage-unit-id', type=int, required=True, dest='storage_unit_id')
    p_ReagentBatch_add.set_defaults(_binding=('ReagentBatch', 'add'))
    p_ReagentBatch_delete = sub_ReagentBatch.add_parser('delete')
    p_ReagentBatch_delete.add_argument('--id', type=int, required=True, dest='id')
    p_ReagentBatch_delete.set_defaults(_binding=('ReagentBatch', 'delete'))
    p_ReagentBatch_update = sub_ReagentBatch.add_parser('update')
    p_ReagentBatch_update.add_argument('--id', type=int, required=False, dest='id')
    p_ReagentBatch_update.add_argument('--lot-number', type=str, required=False, dest='lot_number')
    p_ReagentBatch_update.add_argument('--chemical-name', type=str, required=False, dest='chemical_name')
    p_ReagentBatch_update.add_argument('--unit-cost', type=float, required=False, dest='unit_cost')
    p_ReagentBatch_update.add_argument('--internal-transfer-price', type=float, required=False, dest='internal_transfer_price')
    p_ReagentBatch_update.add_argument('--vial-count', type=int, required=False, dest='vial_count')
    p_ReagentBatch_update.add_argument('--min-temp-celsius', type=float, required=False, dest='min_temp_celsius')
    p_ReagentBatch_update.add_argument('--max-temp-celsius', type=float, required=False, dest='max_temp_celsius')
    p_ReagentBatch_update.add_argument('--storage-unit-id', type=int, required=False, dest='storage_unit_id')
    p_ReagentBatch_update.set_defaults(_binding=('ReagentBatch', 'update'))
    p_StorageUnit = sub.add_parser('StorageUnit')
    sub_StorageUnit = p_StorageUnit.add_subparsers(dest='subcommand')
    p_StorageUnit_add = sub_StorageUnit.add_parser('add')
    p_StorageUnit_add.add_argument('--unit-code', type=str, required=False, dest='unit_code')
    p_StorageUnit_add.add_argument('--target-temp-celsius', type=float, required=False, dest='target_temp_celsius')
    p_StorageUnit_add.add_argument('--max-vials', type=int, required=False, dest='max_vials')
    p_StorageUnit_add.set_defaults(_binding=('StorageUnit', 'add'))
    p_StorageUnit_delete = sub_StorageUnit.add_parser('delete')
    p_StorageUnit_delete.add_argument('--id', type=int, required=True, dest='id')
    p_StorageUnit_delete.add_argument('--unit-code', type=str, required=False, dest='unit_code')
    p_StorageUnit_delete.add_argument('--target-temp-celsius', type=float, required=False, dest='target_temp_celsius')
    p_StorageUnit_delete.add_argument('--max-vials', type=int, required=False, dest='max_vials')
    p_StorageUnit_delete.set_defaults(_binding=('StorageUnit', 'delete'))
    p_StorageUnit_update = sub_StorageUnit.add_parser('update')
    p_StorageUnit_update.add_argument('--id', type=int, required=True, dest='id')
    p_StorageUnit_update.add_argument('--unit-code', type=str, required=False, dest='unit_code')
    p_StorageUnit_update.add_argument('--target-temp-celsius', type=float, required=False, dest='target_temp_celsius')
    p_StorageUnit_update.add_argument('--max-vials', type=int, required=False, dest='max_vials')
    p_StorageUnit_update.set_defaults(_binding=('StorageUnit', 'update'))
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

