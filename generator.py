#!/usr/bin/env python3
"""Generate a runnable Python program from extraction output.

The probe proves the documents agree; this writes the program they describe:

    python generator.py out/expenses

writes `out/expenses/generated/` — `models.py`, `errors.py`, `schema.py`,
`store.py`, `repositories.py`, `services.py`, `cli.py` — and refuses (exit 1) when the
probe reports blockers or open ties, because generating from a document the
probe rejects means inventing code silently.

Bodies follow one rule per method (`kernel.codegen.plan_method`, which itself
follows `kernel.tie_rules.effective_directive` — there is one definition, and
this file does not reimplement it):

- mechanical CRUD and filters run on an in-memory `Store`;
- services delegate to the repository method of the same name;
- everything else (aggregates, guards, exports, gaps, open ties) is a
  `raise NotImplementedError` stub carrying its directive and refusal reason
  in the docstring: a work order for the LLM pass, never an invented body.

The CLI backend follows the facade declaration: `click` gets real click
commands with typed options, every other technology gets the stdlib
`argparse` fallback. Each `(command, subcommand)` is bound to the adapter that
serves its verb, the binding baked into `cli.py` with its score beside it.

A `gui` facade additionally gets `gui.py` from the backend its declaration
names (`--gui-tech` overrides): today only `pyimgui`, a generic one-window-
per-entity CRUD surface wired to the mechanical methods. Bespoke screens
(forms, events) are not in the documents, so they are not generated — the
file header says so.

Degenerate case: when the documents are clean but empty (no models, services,
repositories, adapters or commands — hello, cli_tool), there is no
architecture to be faithful to and the mechanical files would be an empty
shell. With `--model PATH`, the generator instead writes one
`generated/app.py` from `requirements.txt` directly (LLM fallback, said aloud
on stdout and in the file header); without `--model` it stops with exit 2
rather than writing the empty shell silently.

`--model PATH` also fills the stubs a normal run leaves behind: method
bodies the emitter refused (custom logic, unmappable parameters) are written
by the model, one call per method, temperature 0 with a fixed seed. An
answer is accepted only when its module still compiles, it names only
`self.<name>`, store methods, `models.*` classes and `errors.*` classes the
sibling modules define, and it breaks none of the API facts the prompt
states (model fields, declared parameters, the method's return type). A
refused answer gets up to two repair asks carrying the exact complaint; a body
that still fails keeps the stub. Accepted docstrings are tagged
`[llm-written by ... — review]` and the method still counts as a stub in
the mechanical coverage. These bodies are provisional: syntax, API and
contract checks do not establish runtime behavior. The run leaves every raw
answer and its per-answer timing (wall, prompt, cached prompt and decode
seconds) in `<out>/llm_stub_answers.json`; each run moves the previous dump to `<out>/llm_stub_answers_runs/` before overwriting it, so a truncated answer is not lost.
The default body ask (`--stub-context exact`) shows `models.py` as code and
repeats the target signature and return dataclass; the other contexts
remain available for experiments.

`--model server` selects an already-running llama-server instead of a GGUF
path, using the same `LLAMA_SERVER_URL` setting as `extract_arch.py`.
"""

import argparse
import ast
import datetime
import builtins
import io
import json
import os
import pprint
import re
import sys
import textwrap
import tokenize

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import probe_readiness  # noqa: E402
from kernel import codegen  # noqa: E402
from kernel import contract_compiler  # noqa: E402
from kernel import tie_rules  # noqa: E402
from kernel.consistency.checks_surface import COMMAND_VERB_STEMS  # noqa: E402
from kernel.consistency.loader import load_documents, load_requirements  # noqa: E402
from kernel.consistency.naming import normalize  # noqa: E402
from kernel.consistency.report import Report  # noqa: E402
from kernel.extraction import repairs as extraction_repairs  # noqa: E402
from kernel.extraction import runner  # noqa: E402
from kernel.extraction.server_backend import ServerError  # noqa: E402
from kernel.extraction.contracts import (  # noqa: E402
    contract_for,
    load_method_contracts,
)
from kernel.extraction.decisions import requirements_sha  # noqa: E402
from kernel.store_contract import DEFAULT_STORE  # noqa: E402
from generation.constants import (  # noqa: E402
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE, GUARD_PATTERNS, SLOT_PATTERNS,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from generation.context import model_of, primary_key_of  # noqa: E402
from generation.constants import GUI_BACKENDS, HEADER_IMPORTS  # noqa: E402
from generation.context import (  # noqa: E402
    _field_enum, _match_entry, fields_of,
)
from generation.relations import _unique_fields, _unique_groups  # noqa: E402
from generation.emitters.models import (  # noqa: E402
    _field_default, emit_errors, emit_init, emit_models,
)
from generation.emitters.schema import (  # noqa: E402
    _defer_annotations, emit_schema,
)
from generation.emitters.shared import (  # noqa: E402
    _comparison_phrase, _docstring, _error_named, _is_date_type,
    _name_tokens, _qualify, _record, _registered_error, _return_of,
    _signature, _verb_tokens, method_error, _Unmappable,
)
from generation.patterns.slots import (  # noqa: E402
    _collection_return, _complete_slots, _field_vocabulary,
    _required_slots, _slot_date_role, _slot_fk_param, _slot_pattern,
    _slots_usable, SERVICE_BUDGET_SLOTS, SLOT_REQUIREMENTS,
)
from generation.emitters.repositories import (  # noqa: E402
    _alternative_scan, _approval_consumption, _audit_lines, _audit_target,
    _bound_error, _cancel_stock_plan, _capacity_relation, _capacity_targets, _create_body,
    _create_defaults, _create_effect_lines, _criteria_block,
    _delete_body, _delete_in_use_guard, _entity_params, _field_relations,
    _fk_checks, _has_line_total_formula, _in_use_relation, _names_primary_key,
    _numeric_bounds, _numeric_coercion_lines, _product_foreign_key,
    _query_entity, _range_relation, _read_one_body, _read_one_names_entity_error,
    _relation_error, _repo_aggregate_body, _repo_association_body,
    _repo_body, _repo_budget_check_body, _repo_cancel_stock_body,
    _repo_capacity_check_body, _repo_check_stock_body, _repo_containment_filter_body,
    _repo_count_by_field_body,
    _repo_criterion_body, _repo_domain_filter_body, _repo_low_stock_body,
    _repo_mark_state_body, _repo_named_boolean_filter_body,
    _repo_named_filter_body, _repo_pagination_body, _repo_period_sum_body,
    _repo_related_collection_body, _repo_relation_lookup_body, _repo_slot_body,
    _repo_sort_body, _repo_stock_summary_body, _repo_stock_value_body,
    _repo_text_search_body, _repo_threshold_body, _repo_top_categories_body,
    _repo_top_selling_body, _repo_two_hop_filter_body, _repo_utilization_body,
    _result_wrap, _select_body, _soft_delete_field, _update_body,
    emit_repositories,
)
from generation.relations import _unique_error  # noqa: E402
from generation.emitters.gui import (  # noqa: E402
    _crud_binding, _param_specs, _widget_kind, emit_gui_pyimgui, gui_backend,
)


# Patterns whose slots a human can answer (see review_slots.py): with every
# required slot recorded, the emitters below write the body mechanically.
# Guard patterns are deliberately absent — a guard must run its check, never
# delegate past it or reduce to a scan; those stay stubs until we design them.
# FILTER_CRITERION is synthetic: a parameterless status filter (`find_active_
# members`) that currently stubs — the equality criterion is exactly the
# finite, enumerable thing a human answers, and no name rule may invent it.

# `method_slots.json` beside the documents: `{holder, method, pattern,
# slots, decided_by, requirements_sha}` from the slot review.
METHOD_SLOTS_NAME = "method_slots.json"
METHOD_SLOTS_KEY = "slots"

# `method_plans.json` beside the documents (written by extract_arch.py):
# extraction-side decisions that a body is mechanically emittable.
METHOD_PLANS_NAME = "method_plans.json"
METHOD_PLANS_KEY = "plans"

# `method_programs.json` beside the documents: reviewed, declarative service
# bodies (read/query/check/for_each/update/create/assign actions).  The
# emitter interprets only these generic operations; it contains no domain
# noun, status value or entity name.
METHOD_PROGRAMS_NAME = "method_programs.json"
METHOD_PROGRAMS_KEY = "programs"

# `grounding_decisions.json` beside the documents: review decisions that drop
# service capabilities with no requirement evidence.  The generator applies
# them before adapters/commands are emitted, so a dropped service cannot leave
# a dangling CLI verb behind.
GROUNDING_DECISIONS_NAME = "grounding_decisions.json"

# `method_repairs.json`: reviewed LLM-body complaints.  The model gets the
# failed body and the exact behavioral complaint; this is still a model-written
# body, not a mechanical substitution.

# `aggregate_decisions.json`: reviewed answer to whether a grouped mapping
# includes parent rows that have no child rows.  The generator applies the
# decision to the final repository body, after the mechanical or LLM body is
# chosen, so the behavior is not left to a model prompt.
AGGREGATE_DECISIONS_NAME = "aggregate_decisions.json"

# `surface_decisions.json` beside the documents (written by
# review_surface.py): duplicate-node keeps, and `kind: "route"` records
# binding a declared CLI flag to the method it selects. Route records are
# consumed here, at generation time — they shape the emitted dispatch.
SURFACE_DECISIONS_NAME = "surface_decisions.json"
SURFACE_DECISIONS_KEY = "decisions"
SURFACE_ROUTE_KIND = "route"


# --------------------------------------------------------------------------
# document access
# --------------------------------------------------------------------------

def _leaf_node(components, command, subcommand):
    """The command or subcommand node named by a surface decision."""
    invocation = ((components or {}).get("facade") or {}).get("invocation") or {}
    node = next((c for c in invocation.get("commands") or []
                 if isinstance(c, dict) and c.get("name") == command), None)
    if subcommand is not None and isinstance(node, dict):
        node = next((s for s in node.get("subcommands") or []
                     if isinstance(s, dict) and s.get("name") == subcommand), None)
    return node


def _adapt_route_options(components, routes):
    """Retype routed flags from the human route record.

    `review_surface` also writes the type into components.json. This second
    application makes a recorded route self-contained: if a rerun rebuilds a
    boolean flag before the sidecar is replayed, the generator still emits
    the value-taking parser the route needs.
    """
    for record in routes or []:
        if not isinstance(record, dict):
            continue
        option_type = record.get("option_type")
        flag = record.get("flag")
        if not isinstance(option_type, str) or not isinstance(flag, str):
            continue
        leaf = _leaf_node(components, record.get("command"),
                          record.get("subcommand"))
        if not isinstance(leaf, dict):
            continue
        for option in leaf.get("options") or []:
            if codegen.option_dest(option) != flag:
                continue
            if option.get("type") != option_type:
                option["type"] = option_type
                option["required"] = False
                option["default"] = None
            break


def load_grounding_decisions(output_dir, current_sha=None):
    """Read review-approved service/command drops, or an empty decision."""
    try:
        with open(os.path.join(output_dir, GROUNDING_DECISIONS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    stamped = payload.get("requirements_sha")
    if current_sha is not None and isinstance(stamped, str) \
            and stamped != current_sha:
        return {}
    return payload


def _filter_commands(commands, drop_verbs):
    kept = []
    for command in commands or []:
        if not isinstance(command, dict):
            continue
        name = normalize(command.get("name") or "")
        if name in drop_verbs:
            continue
        subcommands = command.get("subcommands")
        if isinstance(subcommands, list):
            command = dict(command)
            filtered = _filter_commands(subcommands, drop_verbs)
            # A reviewed drop that removes the only verb of a group leaves an
            # empty group in the surface; it is not a command and must not be
            # emitted as one.
            if subcommands and not filtered:
                continue
            command["subcommands"] = filtered
        kept.append(command)
    return kept


def load_aggregate_decisions(output_dir, current_sha=None):
    """Read reviewed aggregate group-coverage decisions."""
    try:
        with open(os.path.join(output_dir, AGGREGATE_DECISIONS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    stamped = payload.get("requirements_sha")
    if current_sha is not None and isinstance(stamped, str) \
            and stamped != current_sha:
        return []
    return [record for record in payload.get("decisions") or []
            if isinstance(record, dict)
            and isinstance(record.get("holder"), str)
            and isinstance(record.get("method"), str)
            and record.get("include_empty_groups") is True]


def _insert_before_first_class(text, helper):
    marker = "\n\nclass "
    if text.startswith("class "):
        return helper + "\n\n" + text
    index = text.find(marker)
    if index < 0:
        return helper + "\n\n" + text
    return text[:index] + "\n\n" + helper + text[index:]


def _unwrap_aggregate_expression(expression, helper_name):
    """Strip repeated generator wrappers before applying one coverage call."""
    try:
        node = ast.parse(expression, mode="eval").body
    except SyntaxError:
        return expression
    while isinstance(node, ast.Call) \
            and isinstance(node.func, ast.Name) \
            and node.func.id == helper_name \
            and node.args:
        node = node.args[0]
    return ast.unparse(node)


def apply_aggregate_decisions(files, decisions):
    """Apply reviewed empty-group coverage to final aggregate bodies.

    The decision is applied after the LLM/mechanical body is selected.  It
    wraps the final return of a grouped mapping, asking the parent source for
    every key and filling missing keys with zero.  Repository and service
    layers use their own parent access path.
    """
    if not decisions:
        return files, []
    applied = []
    changed = set()
    helper_name = "_include_empty_groups"
    for record in decisions:
        layer = record.get("layer", "repository")
        if layer not in ("repository", "service"):
            continue
        filename = "services.py" if layer == "service" else "repositories.py"
        text = files.get(filename)
        holder = record["holder"]
        method = record["method"]
        parent = record.get("parent_entity")
        key = record.get("key_field") or "id"
        if not isinstance(text, str) or not isinstance(parent, str) \
                or not isinstance(key, str):
            continue
        lines = text.splitlines()
        class_start = next((index for index, line in enumerate(lines)
                            if line.strip() == f"class {holder}:"), None)
        if class_start is None:
            continue
        method_start = next((index for index in range(class_start + 1, len(lines))
                             if lines[index].startswith(f"    def {method}(")), None)
        if method_start is None:
            continue
        method_end = next((index for index in range(method_start + 1, len(lines))
                           if lines[index].startswith("    def ")
                           or lines[index].startswith("class ")), len(lines))
        return_index = None
        for index in range(method_end - 1, method_start, -1):
            if lines[index].startswith("        return "):
                return_index = index
                break
        if return_index is None:
            continue
        expression = lines[return_index][len("        return "):]
        expression = _unwrap_aggregate_expression(expression, helper_name)
        if layer == "service":
            parent_repository = record.get("parent_repository") \
                or f"{parent}Repository"
            parent_rows = (
                f"self._repos[{parent_repository!r}].read_all()")
        else:
            parent_rows = f"self._store.select({parent!r}, [])"
        lines[return_index] = (
            "        return "
            f"{helper_name}({expression}, {parent_rows}, {key!r})")
        text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        files[filename] = text
        changed.add(filename)
        applied.append(f"{holder}.{method}")
    helper = (
        "def _include_empty_groups(result, parent_rows, key):\n"
        "    \"\"\"Add parent keys absent from a grouped mapping as zero.\"\"\"\n"
        "    for row in parent_rows:\n"
        "        value = row.get(key) if isinstance(row, dict) else getattr(row, key, None)\n"
        "        result.setdefault(value, 0)\n"
        "    return result")
    for filename in changed:
        text = files[filename]
        if "def _include_empty_groups" not in text:
            files[filename] = _insert_before_first_class(text, helper)
    return files, applied


def filter_grounded_repositories(repositories, decisions):
    """Apply reviewed method drops to repository interfaces too.

    The same capability is represented in service and repository documents;
    filtering only the service side leaves a slot/pattern consumer looking at
    the repository method that the review just removed.
    """
    if not decisions or not isinstance(repositories, list):
        return repositories
    drop_services = {normalize(name) for name in decisions.get("drop_services") or []
                     if isinstance(name, str)}
    drop_methods = {(normalize(item.get("holder") or ""), normalize(item.get("method") or ""))
                    for item in decisions.get("drop_methods") or []
                    if isinstance(item, dict)}
    kept = []
    for repo in repositories:
        if not isinstance(repo, dict):
            continue
        holder = repo.get("interface_name") or repo.get("entity") or ""
        if normalize(holder) in drop_services:
            continue
        methods = [method for method in repo.get("methods") or []
                   if not (isinstance(method, dict)
                           and (normalize(holder), normalize(method.get("name") or ""))
                           in drop_methods)]
        if methods:
            repo = dict(repo)
            repo["methods"] = methods
            kept.append(repo)
    return kept


def apply_grounding_decisions(services, adapters, components, routes, decisions):
    """Drop review-marked capabilities and the surfaces that referenced them."""
    if not decisions:
        return services, adapters, components, routes
    drop_services = {normalize(name) for name in decisions.get("drop_services") or []
                     if isinstance(name, str)}
    drop_methods = {(normalize(item.get("holder") or ""), normalize(item.get("method") or ""))
                    for item in decisions.get("drop_methods") or []
                    if isinstance(item, dict)}
    kept_services = []
    for service in services:
        name = normalize(service.get("service_name") or "")
        if name in drop_services:
            continue
        methods = []
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            key = (name, normalize(method.get("name") or ""))
            if key in drop_methods:
                continue
            methods.append(method)
        if methods:
            service = dict(service)
            service["methods"] = methods
            kept_services.append(service)
    available = {
        (normalize(service.get("service_name") or ""), normalize(method.get("name") or ""))
        for service in kept_services
        for method in service.get("methods") or []
        if isinstance(method, dict)
    }
    kept_adapters = []
    for adapter in adapters:
        key = (normalize(adapter.get("target_service") or ""),
               normalize(adapter.get("target_method") or ""))
        if key not in available:
            continue
        kept_adapters.append(adapter)
    if isinstance(components, dict):
        components = dict(components)
        facade = components.get("facade")
        if isinstance(facade, dict):
            facade = dict(facade)
            invocation = facade.get("invocation")
            if isinstance(invocation, dict):
                invocation = dict(invocation)
                drop_verbs = {normalize(verb) for verb in
                              decisions.get("drop_command_verbs") or []
                              if isinstance(verb, str)}
                invocation["commands"] = _filter_commands(
                    invocation.get("commands") or [], drop_verbs)
                facade["invocation"] = invocation
            components["facade"] = facade
    kept_routes = []
    for route in routes:
        key = (normalize(route.get("service") or ""),
               normalize(route.get("method") or ""))
        if key not in available:
            continue
        kept_routes.append(route)
    return kept_services, kept_adapters, components, kept_routes


def load_context(output_dir):
    """The generation context: every body plus the indexes the emitters need."""
    output_dir = str(output_dir)
    report = Report(os.path.basename(output_dir.rstrip(os.sep)))
    documents = load_documents(output_dir, report)
    models = [m for m in (documents.get("data_models") or []) if isinstance(m, dict) and m.get("name")]
    errors = [e for e in (documents.get("errors") or []) if isinstance(e, dict) and e.get("name")]
    invariants = [i for i in (documents.get("invariants") or []) if isinstance(i, dict)]
    services = [s for s in (documents.get("service_contracts") or []) if isinstance(s, dict) and s.get("service_name")]
    ports = documents.get("persistence_ports")
    repositories = []
    if isinstance(ports, dict) and isinstance(ports.get("repositories"), list):
        repositories = [r for r in ports["repositories"] if isinstance(r, dict) and r.get("entity")]
    if not repositories:
        # An in-memory application can skip the persistence step while its
        # service contracts still carry the repository interface. Reuse those
        # interfaces against the in-memory Store instead of dropping CRUD.
        for service in services:
            name = service.get("service_name") or ""
            if not normalize(name).endswith("repository"):
                continue
            entity = name[:-len("Repository")]
            repositories.append({
                "entity": entity,
                "interface_name": name,
                "methods": service.get("methods") or [],
            })
    mappings = {}
    if isinstance(ports, dict) and isinstance(ports.get("entity_mappings"), list):
        for mapping in ports["entity_mappings"]:
            if isinstance(mapping, dict) and mapping.get("entity"):
                mappings[normalize(mapping["entity"])] = mapping
    matches = documents.get("pattern_matches")
    if not isinstance(matches, list):
        matches = []
    matches = extraction_repairs.repair_paginated_patterns(
        matches, services, repositories)
    match_index = {}
    for entry in matches:
        if isinstance(entry, dict) and entry.get("source"):
            match_index[entry["source"]] = entry
    adapters = [a for a in (documents.get("interaction_adapters") or []) if isinstance(a, dict) and a.get("action_name")]
    components = documents.get("components")
    if not isinstance(components, dict):
        components = {}
    slots = {}
    requirements_text = load_requirements(output_dir)
    current = requirements_sha(requirements_text)
    contracts, dropped_contracts = load_method_contracts(
        output_dir, requirements_text)
    contracts = extraction_repairs.repair_contracts(
        contracts, services, repositories, models, requirements_text)
    contracts = extraction_repairs.repair_create_fields(
        contracts, repositories, models, requirements_text, invariants)
    dropped = 0
    try:
        with open(os.path.join(output_dir, METHOD_SLOTS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
        records = payload.get(METHOD_SLOTS_KEY)
        if isinstance(records, list):
            for record in records:
                if isinstance(record, dict) and record.get("holder") and record.get("method"):
                    stamped = record.get("requirements_sha")
                    if current is not None and isinstance(stamped, str) \
                            and stamped != current:
                        dropped += 1
                        continue
                    slots[(record["holder"], record["method"])] = record
    except (OSError, ValueError):
        pass
    routes = []
    dropped_routes = 0
    try:
        with open(os.path.join(output_dir, SURFACE_DECISIONS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
        records = payload.get(SURFACE_DECISIONS_KEY)
        if isinstance(records, list):
            for record in records:
                if not (isinstance(record, dict)
                        and record.get("kind") == SURFACE_ROUTE_KIND
                        and record.get("command") and record.get("flag")
                        and record.get("service") and record.get("method")):
                    continue
                stamped = record.get("requirements_sha")
                if current is not None and isinstance(stamped, str) \
                        and stamped != current:
                    dropped_routes += 1
                    continue
                routes.append(record)
    except (OSError, ValueError):
        pass
    programs = {}
    dropped_programs = 0
    try:
        with open(os.path.join(output_dir, METHOD_PROGRAMS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
        stamped = payload.get("requirements_sha")
        if current is None or not isinstance(stamped, str) or stamped == current:
            for record in payload.get(METHOD_PROGRAMS_KEY) or []:
                if not isinstance(record, dict):
                    continue
                holder = record.get("holder")
                method = record.get("method")
                if isinstance(holder, str) and isinstance(method, str):
                    programs[(holder, method)] = record
        else:
            dropped_programs = len(payload.get(METHOD_PROGRAMS_KEY) or [])
    except (OSError, ValueError):
        pass
    method_plans = {}
    dropped_plans = 0
    try:
        with open(os.path.join(output_dir, METHOD_PLANS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
        stamped = payload.get("requirements_sha")
        if current is None or not isinstance(stamped, str) or stamped == current:
            for record in payload.get(METHOD_PLANS_KEY) or []:
                if not isinstance(record, dict):
                    continue
                holder = record.get("holder")
                method = record.get("method")
                if isinstance(holder, str) and isinstance(method, str):
                    method_plans[(holder, method)] = record
        else:
            dropped_plans = len(payload.get(METHOD_PLANS_KEY) or [])
    except (OSError, ValueError):
        pass
    decisions = load_grounding_decisions(output_dir, current)
    services, adapters, components, routes = apply_grounding_decisions(
        services, adapters, components, routes, decisions)
    repositories = filter_grounded_repositories(repositories, decisions)
    # A reviewed/extracted document can predate the create-surface and id
    # repairs. Apply them at generation time too, so an already-valid run does
    # not need a full re-extraction just to expose a required field or type an
    # integer key. These are context repairs only; the source documents stay
    # untouched.
    services = extraction_repairs.repair_id_param_types(services, models)
    services = extraction_repairs.repair_mapping_create_params(services, models)
    for repository in repositories:
        extraction_repairs.repair_mapping_create_params([repository], models)
    adapters = extraction_repairs.repair_adapter_id_transforms(
        adapters, services)
    adapters = extraction_repairs.repair_adapter_targets(
        adapters, services, None)
    adapters = extraction_repairs.repair_aggregate_create_adapters(
        components, adapters, services, repositories, models, None)
    method_owners = list(services) + list(repositories)
    # Repository interfaces win over a same-named service contract here:
    # `CustomerRepository.update_customer` may take a mapping while the
    # service-contract twin still lists the individual fields.
    extraction_repairs.repair_adapter_mapping_fields(
        adapters, list(repositories) + list(services))
    adapters = extraction_repairs.repair_adapter_transforms(
        adapters, None, method_owners)
    extraction_repairs.repair_create_adapter_fields(
        adapters, method_owners, models)
    extraction_repairs.repair_missing_adapter_flags(
        components, adapters, method_owners, models, None)
    adapters = extraction_repairs.repair_delete_adapter_fields(adapters)
    extraction_repairs.repair_delete_surface(components)
    _adapt_route_options(components, routes)
    return {
        "models": models,
        "errors": errors,
        "invariants": invariants,
        "services": services,
        "repositories": repositories,
        "mappings": mappings,
        "match_index": match_index,
        "adapters": adapters,
        "components": components,
        "entity_names": [m["name"] for m in models],
        "slots": slots,
        "dropped_slots": dropped,
        "contracts": contracts,
        "dropped_contracts": dropped_contracts,
        "method_plans": method_plans,
        "dropped_plans": dropped_plans,
        "programs": programs,
        "dropped_programs": dropped_programs,
        "routes": routes,
        "dropped_routes": dropped_routes,
        "method_repairs": load_method_repairs(output_dir),
        "requirements": requirements_text,
    }






def _declared_primary_key(ctx, entity):
    """The model's declared primary-key field, or None (no `id` fallback)."""
    model = model_of(ctx, entity)
    if not isinstance(model, dict):
        return None
    field = next((item for item in model.get("fields") or []
                  if isinstance(item, dict) and item.get("primary_key")
                  and item.get("name")), None)
    return field["name"] if field else None








# --------------------------------------------------------------------------
# file emitters (each returns its text)
# --------------------------------------------------------------------------

















def _repo_index(ctx):
    """Normalized repo method name -> `[(repo_class, method)]` in ports order."""
    index = {}
    for repo in ctx["repositories"]:
        cls = codegen.sanitize(repo.get("interface_name") or repo.get("entity"), "Repository")
        for method in repo.get("methods") or []:
            if isinstance(method, dict) and method.get("name"):
                index.setdefault(normalize(method["name"]), []).append((cls, method))
    return index


def _standard_read_repo(ctx, method, params):
    """`(repo_class, repo_method, entity)` for a standard read-by-id wrapper."""
    name = normalize(method.get("name") or "")
    if not name.startswith("read") or not name.endswith("byid"):
        return None
    if len(params) != 1:
        return None
    service_params = sorted(normalize(item[0]) for item in params)
    for repo in ctx["repositories"]:
        entity = repo.get("entity")
        if not isinstance(entity, str) or normalize(entity) not in name:
            continue
        cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, cls, candidate["name"]),
                ctx["entity_names"])
            if strategy != "crud:read_one":
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if len(candidate_params) != 1 or candidate_params != service_params:
                continue
            return cls, candidate, entity
    return None


def _service_standard_read_body(ctx, method, params, returns):
    """Mechanical `read_<entity>_by_id` delegation, even across return spelling."""
    # The exact-name read-one path below already handles matching signatures;
    # this fallback exists only for the mechanically completed wrapper whose
    # optional return (`Entity | None`) differs from the repository's `Entity`.
    params_norm = [normalize(item[0]) for item in params]
    if _read_one_target(ctx, method, params_norm, normalize(returns)) is not None:
        return None
    target = _standard_read_repo(ctx, method, params)
    if target is None:
        return None
    repo_cls, repo_method, entity = target
    rname = codegen.sanitize(repo_method["name"], "method")
    arg = params[0][1]
    call = f"self._repos[{repo_cls!r}].{rname}({arg})"
    optional = bool(re.search(r"\bNone\b", returns or ""))
    if not optional:
        return [f"return {call}"]
    error = method_error(ctx, repo_method, entity)
    if error == "LookupError":
        return [f"return {call}"]
    return [
        "try:",
        f"    return {call}",
        f"except {error}:",
        "    return None",
    ]


# A standard `<verb>_<entity>` service wrapper is only mechanical when its
# description does not hide a domain check.  A description that mentions a
# budget or another business rule is not a plain CRUD wrapper; the repository
# already owns FK existence, but it does not own the rule.
SERVICE_CRUD_BLOCK_WORDS = (
    "budget", "exceed", "overage", "balance", "insufficient", "capacity",
    "guard", "pricing", "discount", "tax",
)


def _preexisting_fk_messages(ctx, entity, contract):
    """True when every precondition is only an FK existence the repo checks."""
    preconditions = contract.get("preconditions") or []
    if not preconditions:
        return True
    model = model_of(ctx, entity)
    if model is None:
        return False
    fk_targets = {
        normalize(field["foreign_key"].get("target_entity"))
        for _name, field in fields_of(ctx, entity)
        if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict)
    }
    registered = {normalize(error.get("name"))
                  for error in ctx.get("errors") or []
                  if isinstance(error, dict) and error.get("name")}
    for item in preconditions:
        if not isinstance(item, dict):
            return False
        check = str(item.get("check") or "").strip()
        match = re.fullmatch(r"([A-Za-z_]\w*)\s+exists", check)
        if match is None:
            return False
        target = normalize(match.group(1))
        error = normalize(item.get("error") or "")
        if target not in fk_targets or error not in registered:
            return False
    return True


def _repair_is_input_validation(record):
    """True when a repair record only asks for required-value validation."""
    complaints = record.get("complaints") if isinstance(record, dict) else None
    if not complaints:
        return False
    allowed = ("required", "is none", "valueerror", "read_all", "duplicate",
               "missing", "empty")
    return all(any(word in str(item).lower() for word in allowed)
               for item in complaints)


def _service_crud_wrapper(ctx, service_name, method, params, returns):
    """Body for a plain `<verb>_<entity>` create/update/delete wrapper.

    This is the contract the model does not need to write: a service method
    named exactly after one entity's CRUD verb, whose parameters map one-for-one
    to that repository method, and whose description names no extra rule.  It
    returns None for anything less certain.
    """
    name = method.get("name") or ""
    tokens = _verb_tokens(name)
    if len(tokens) < 2 or tokens[0] not in ("create", "add", "update", "delete",
                                            "remove"):
        return None
    if len(tokens) > 2 and not (tokens[0] == "update"
                                and tokens[2] in ("stock", "quantity", "count")):
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) == normalize(tokens[1])), None)
    if entity is None:
        return None
    description = str(method.get("description") or "").lower()
    if any(word in description for word in SERVICE_CRUD_BLOCK_WORDS):
        return None
    kind = codegen.classify_crud(name)
    if kind not in ("create", "update", "delete"):
        return None
    repair = (ctx.get("method_repairs") or {}).get((service_name, name))
    if repair is not None and not (
            kind == "create" and _repair_is_input_validation(repair)):
        return None
    contract = contract_for(ctx.get("contracts") or [], service_name, name)
    if isinstance(contract, dict):
        if contract.get("effects") or contract.get("reads") \
                or contract.get("derives"):
            return None
        if not _preexisting_fk_messages(ctx, entity, contract):
            return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    target = next((item for item in repo.get("methods") or []
                   if isinstance(item, dict) and item.get("name")
                   and codegen.classify_crud(item["name"]) == kind), None)
    if target is None:
        return None
    target_params = [item.get("name") for item in target.get("params") or []
                     if isinstance(item, dict) and item.get("name")]
    mapped = []
    used = set()
    for raw, ident, _ptype in params:
        key = _service_param_target(raw, entity, target_params)
        if key is None or key in used:
            return None
        used.add(key)
        mapped.append((key, ident))
    model = model_of(ctx, entity)
    fields = fields_of(ctx, entity) if model else []
    required = {}
    if kind == "create":
        required = {normalize(name): name for name, field in fields
                    if isinstance(field, dict) and not field.get("primary_key")
                    and not field.get("nullable")}
        supplied = {normalize(key) for key, _ in mapped}
        if set(required) - supplied:
            return None
    else:
        primary = primary_key_of(ctx, entity)
        if normalize(primary) not in {normalize(key) for key, _ in mapped}:
            return None
    holder = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    repo_method = codegen.sanitize(target["name"], "method")
    args = ", ".join(f"{codegen.sanitize(key, 'kw')}={ident}"
                     for key, ident in mapped)
    call = f"self._repos[{holder!r}].{repo_method}({args})"
    lines = []
    if kind == "create":
        missing = [ident for key, ident in mapped
                   if normalize(key) in {normalize(item) for item in required}]
        if missing:
            check = " or ".join(f"{item} is None" for item in missing)
            lines += [f"if {check}:", "    raise ValueError('missing required field')"]
    if normalize(returns) in ("none", "nonetype", "void", ""):
        lines.append(call)
    else:
        lines.append(f"return {call}")
    return lines


def _service_param_target(raw, entity, target_params):
    """The repository parameter a service parameter feeds, or None."""
    wanted = normalize(raw)
    exact = [name for name in target_params if normalize(name) == wanted]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    entity_prefix = normalize(entity)
    rest = wanted[len(entity_prefix):] if wanted.startswith(entity_prefix) else ""
    if rest:
        matches = [name for name in target_params if normalize(name) == rest]
        if len(matches) == 1:
            return matches[0]
    if wanted.startswith("new") and len(wanted) > 3:
        rest = wanted[3:]
        matches = [name for name in target_params if normalize(name) == rest]
        if len(matches) == 1:
            return matches[0]
    return None


def _service_delegate(ctx, method, repo_index):
    """The `(repo_class, repo_method)` of the same normalized name, or None.

    Several repositories may declare one name; the one whose entity the method
    names wins, else ports order decides — recorded in a comment beside the call.
    """
    candidates = repo_index.get(normalize(method.get("name") or ""), [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    haystack = normalize(method.get("name") or "")
    for cls, candidate in candidates:
        _ = candidate
        entity_hit = next((r.get("entity") or "" for r in ctx["repositories"]
                           if codegen.sanitize(r.get("interface_name") or r.get("entity")) == cls), "")
        if entity_hit and normalize(entity_hit) in haystack:
            return (cls, candidate)
    return sorted(candidates, key=lambda item: item[0])[0]


# Neighboring verbs for cross-name delegation: the same call spelled with the
# neighboring verb (`get_expense_by_id` → `read_expense_by_id`). Anything
# outside these families is a different operation, not a respelling.
RENAME_FAMILIES = ({"get", "read"}, {"add", "create"}, {"update", "edit"},
                   {"delete", "remove"}, {"list", "read_all"})




def _rename_target(ctx, method, param_names, returns):
    """`(repo_class, repo_method)` for the same call under a neighboring verb.

    Same normalized parameters and same normalized return type, and a
    mechanical target — delegating past a guard or into a stub would move
    the refusal, not implement the method. The same-name path owns exact
    matches; this only fires across neighboring verbs.
    """
    want = _verb_tokens(method.get("name"))
    if not want:
        return None
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        cls = codegen.sanitize(holder, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            got = _verb_tokens(candidate["name"])
            if len(got) != len(want) or got == want:
                continue
            if got[0] == want[0]:
                if got[1:] != want[1:]:
                    continue
            elif not any({got[0], want[0]} <= family for family in RENAME_FAMILIES) \
                    or got[1:] != want[1:]:
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if not strategy.startswith("crud:"):
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if candidate_params != sorted(param_names):
                continue
            if normalize(_return_of(candidate, ctx["entity_names"])) != returns:
                continue
            return (cls, candidate)
    return None


def _read_one_target(ctx, method, param_names, returns):
    """`(repo_class, repo_method)` that already reads one record by key.

    A service `read_book_by_id(book_id) -> Book | None` is the repository's
    `read_one(book_id)` under another name; the verbs differ in shape
    (`read_one` has no noun), so `_rename_target` cannot pair them. Same
    normalized parameters and return type, and a mechanical read-one target:
    delegating into a guard or a stub would move the refusal, not implement
    the method.
    """
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        cls = codegen.sanitize(holder, "Repository")
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if strategy != "crud:read_one":
                continue
            candidate_params = sorted(
                normalize(p.get("name") or "")
                for p in candidate.get("params") or [] if isinstance(p, dict))
            if candidate_params != sorted(param_names):
                continue
            if normalize(_return_of(candidate, ctx["entity_names"])) != returns:
                continue
            return (cls, candidate)
    return None


def _service_cancel_stock_delegate(ctx, method, params, delegate):
    """Same-name delegation for a mechanically emitted cancel/restore body."""
    if delegate is None:
        return None
    target_cls, target = delegate
    repo = next((item for item in ctx.get("repositories") or []
                 if isinstance(item, dict)
                 and (item.get("interface_name") or item.get("entity")) == target_cls),
                None)
    entity = repo.get("entity") if isinstance(repo, dict) else None
    if entity is None or _cancel_stock_plan(ctx, entity, target) is None:
        return None
    wanted = sorted(normalize(raw) for raw, _, _ in params)
    have = sorted(normalize(param.get("name") or "")
                  for param in target.get("params") or []
                  if isinstance(param, dict) and param.get("name"))
    if wanted != have:
        return None
    return target_cls, target.get("name")


def _realized_delegate(ctx, service_name, method, params, returns, delegate):
    """Same-name delegation past a non-mechanical service plan — when safe.

    Fires only when the old same-name rule did not: the service plan is not
    crud (typically a slotted pattern like an aggregate), but the target is
    mechanical with identical parameters and returns. Guard-patterned
    services never delegate: the check must run, so the stub stands.
    """
    if delegate is None:
        return None
    target_cls, target = delegate
    holder = next((r.get("interface_name") or r.get("entity")
                   for r in ctx["repositories"]
                   if any(m is target for m in (r.get("methods") or []))), None)
    tstrategy, _ = codegen.plan_method(
        target, _match_entry(ctx, holder, target.get("name")), ctx["entity_names"])
    if not tstrategy.startswith("crud:"):
        # A slot-answered aggregate or threshold is mechanical too: the
        # emitter writes it from the recorded slots, so delegating to it is
        # delegating to running code, not to a refusal.
        pattern, slots = _slot_pattern(ctx, holder, target)
        if pattern is None or not _slots_usable(pattern, slots, target, True):
            return None
    tparams = sorted(normalize(p.get("name") or "")
                     for p in target.get("params") or [] if isinstance(p, dict))
    if tparams != sorted(normalize(raw) for raw, _, _ in params):
        return None
    if normalize(_return_of(target, ctx["entity_names"])) != normalize(returns):
        return None
    entry = _match_entry(ctx, service_name, method.get("name"))
    if isinstance(entry, dict):
        kind, payload = tie_rules.effective_directive(entry)
        if kind == "pattern" and payload in GUARD_PATTERNS:
            return None
    return (target_cls, codegen.sanitize(target.get("name"), "method"))


def _service_filter_plan(ctx, method, params):
    """`(repo_cls, read_all, entity, fields, detail)` for a service filter.

    A FILTER_BY_FIELD — or read_all-shaped — service with mappable parameters
    runs over the entity's read-all: the criteria are the kernel's own field
    matching, so the body filters exactly as the repository would. Parameterless
    reads compose to a straight pass-through. Anything else (no list entity
    in the return, an entity-typed parameter, an unmappable parameter, no
    read-all repository) is None — a stub, not a guess.
    """
    returns = (method.get("return_type") or "")
    words = {normalize(token)
             for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" not in words:
        return None
    entity = next((name for name in ctx["entity_names"]
                   if isinstance(name, str) and normalize(name) in words
                   and normalize(name) not in ("list", "dict", "optional", "none")),
                  None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    field_names = [name for name, _ in fields_of(ctx, entity)] if model else []
    if not field_names:
        return None
    field_types = {name: (field.get("type") or "")
                   for name, field in fields_of(ctx, entity)}
    for raw, _, ptype in params:
        if codegen.is_entity_type(ptype, ctx["entity_names"]):
            return None
        if codegen.match_param(field_names, raw) is None:
            return None
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        for candidate in repo.get("methods") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                candidate, _match_entry(ctx, holder, candidate["name"]),
                ctx["entity_names"])
            if strategy == "crud:read_all":
                return (codegen.sanitize(holder, "Repository"),
                        codegen.sanitize(candidate["name"], "method"),
                        entity, field_names, field_types)
    return None














































def _service_overdue_body(ctx, method, params, returns):
    """Active records whose due date is before today."""
    name = normalize(method.get("name") or "")
    if "overdue" not in name or params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    due = next((field_name for field_name, field in fields
                if isinstance(field, dict) and "due" in normalize(field_name)), None)
    returned = next((field_name for field_name, field in fields
                     if isinstance(field, dict)
                     and "return" in normalize(field_name)), None)
    status = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and normalize(field_name) in ("status", "state")), None)
    if due is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item.get("name") for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    var = codegen.sanitize(entity.lower(), "row")
    due_attr = codegen.sanitize(due, "attr")
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "today = datetime.date.today()",
        "result = []",
        f"for {var} in records:",
        f"    if {var}.{due_attr} is None or {var}.{due_attr} >= today:",
        "        continue",
    ]
    if returned is not None:
        lines += [f"    if {var}.{codegen.sanitize(returned, 'attr')} is not None:",
                  "        continue"]
    if status is not None:
        lines.append(f"    {var}.{codegen.sanitize(status, 'attr')} = 'overdue'")
    lines += ["    result.append(" + var + ")", "return result"]
    return lines


def _service_count_all_body(ctx, service_name, method, params):
    """Count every record when a method is `count_<entity>` with no filter."""
    name = normalize(method.get("name") or "")
    if "count" not in name or params:
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if repo is None:
        return None
    read_all = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_all"), None)
    if read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return len(self._repos[{repo_cls!r}]."
            f"{codegen.sanitize(read_all['name'], 'method')}())"]


def _service_borrow_status_body(ctx, service_name, method, params):
    """Return a book's borrow/availability status by its key."""
    name = normalize(method.get("name") or "")
    if "borrow" not in name or "status" not in name or len(params) != 1:
        return None
    ident = params[0][1]
    stem = normalize(params[0][0])[:-2] if normalize(params[0][0]).endswith("id") \
        else normalize(params[0][0])
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) == stem), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    read_one = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    if read_one is None:
        return None
    pk = primary_key_of(ctx, entity)
    borrow = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and "borrow" in normalize(field.get("name") or "")), None)
    available = next((field.get("name") for field in model.get("fields") or []
                      if isinstance(field, dict)
                      and "available" in normalize(field.get("name") or "")), None)
    if borrow is None and available is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    value = (f"getattr(record, {borrow!r}, None)" if borrow
             else f"'borrowed' if getattr(record, {available!r}, False) is False "
                  f"else 'available'")
    return [
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one['name'], 'method')}({codegen.sanitize(pk, 'param')}={ident})",
        "if record is None:",
        "    return None",
        f"return {value}",
    ]


def _service_update_status_body(ctx, service_name, method, params):
    """Set a status/availability field from an explicit status argument."""
    name = normalize(method.get("name") or "")
    if "status" not in name or len(params) != 2:
        return None
    id_param = next(((raw, ident) for raw, ident, _kind in params
                     if normalize(raw).endswith("id")), None)
    value_param = next(((raw, ident) for raw, ident, _kind in params
                        if not normalize(raw).endswith("id")), None)
    if id_param is None or value_param is None:
        return None
    base = normalize(service_name or "")
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in base), None)
    if entity is None:
        stem = normalize(id_param[0])[:-2]
        entity = next((item for item in ctx.get("entity_names") or []
                       if normalize(item) == stem), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and normalize(field.get("name") or "") in
                   ("status", "state", "availablestatus", "isavailable")), None)
    if status is None:
        return None
    status_type = str(next((field.get("type") for field in model.get("fields") or []
                            if isinstance(field, dict)
                            and field.get("name") == status), "")).lower()
    read_one = next((m for m in repo.get("methods") or []
                     if isinstance(m, dict)
                     and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    update = next((m for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and codegen.classify_crud(m.get("name") or "") == "update"), None)
    if read_one is None or update is None:
        return None
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    value = value_param[1]
    if status_type in ("bool", "boolean"):
        target = f"{value}.lower() in ('available', 'active', 'true', 'returned', 'enabled', '1')"
    else:
        target = value
    return [
        f"{value} = {value}",
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read_one['name'], 'method')}({codegen.sanitize(pk, 'param')}={id_param[1]})",
        "if record is None:",
        f"    raise {('errors.' + codegen.sanitize(_registered_error(ctx, entity))) if _registered_error(ctx, entity) else 'ValueError'}(f'{entity} not found')",
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={id_param[1]}, {codegen.sanitize(status, 'kw')}={target})",
        "return",
    ]


def _service_available_list_body(ctx, method, params, returns):
    """List the records whose availability field is true / stock is positive."""
    name = normalize(method.get("name") or "")
    if "available" not in name or params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    preferred = next((method for method in repo.get("methods") or []
                      if isinstance(method, dict)
                      and "available" in normalize(method.get("name") or "")), None)
    if preferred is not None:
        return [f"return self._repos[{repo_cls!r}]."
                f"{codegen.sanitize(preferred['name'], 'method')}()"]
    read_all = next((method for method in repo.get("methods") or []
                     if isinstance(method, dict)
                     and codegen.classify_crud(method.get("name") or "") == "read_all"), None)
    if read_all is None:
        return None
    field = next((name for name, item in fields_of(ctx, entity)
                  if isinstance(item, dict)
                  and ("available" in normalize(name)
                       or "stock" in normalize(name))), None)
    if field is None:
        return None
    truth = "is True" if str(
        dict(fields_of(ctx, entity)).get(field, {}).get("type") or "").lower() in (
            "bool", "boolean") else "> 0"
    return [
        f"records = self._repos[{repo_cls!r}]."
        f"{codegen.sanitize(read_all['name'], 'method')}()",
        "return [record for record in records "
        f"if getattr(record, {field!r}, None) {truth}]",
    ]


def _service_search_delegate_body(ctx, method, params, returns):
    """Delegate a list search to the matching repository search."""
    name = normalize(method.get("name") or "")
    if "search" not in name or len(params) != 1:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    target = next((item.get("name") for item in repo.get("methods") or []
                   if isinstance(item, dict) and "search" in normalize(item.get("name") or "")), None)
    if target is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return self._repos[{repo_cls!r}].{codegen.sanitize(target, 'method')}"
            f"({codegen.sanitize(params[0][0], 'param')})"]


def _service_search_multi_body(ctx, method, params, returns):
    """Search a list through the repository method that covers most filters.

    `SearchService.search_invoices(customer_id, generated_after,
    generated_before)` has no same-name repository method, but
    `InvoiceRepository.find_invoices_by_customer` covers the customer and the
    returned model carries `generated_at` for the remaining range.
    """
    name = normalize(method.get("name") or "")
    if "search" not in name or not params:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        return None
    repository = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "")
                       == normalize(entity)), None)
    if repository is None:
        return None
    service_params = {normalize(raw): (raw, ident)
                      for raw, ident, _kind in params}
    best = None
    for candidate in repository.get("methods") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        if codegen.classify_crud(candidate.get("name") or "") in (
                "create", "update", "delete"):
            continue
        # A list-returning service cannot call a finder that returns one
        # model: `for record in book` raises TypeError.
        if "list" in normalize(returns) \
                and "list" not in normalize(candidate.get("return_type") or ""):
            continue
        candidate_params = [param.get("name")
                            for param in candidate.get("params") or []
                            if isinstance(param, dict) and param.get("name")]
        covered = [name for name in candidate_params
                   if normalize(name) in service_params]
        if candidate_params and not covered:
            continue
        score = len(covered)
        if best is None or score > best[0]:
            best = (score, candidate, candidate_params, covered)
    if best is None:
        return None
    _score, candidate, candidate_params, covered = best
    call_args = ", ".join(
        f"{codegen.sanitize(param, 'kw')}={service_params[normalize(param)][1]}"
        for param in candidate_params if normalize(param) in service_params)
    repo_cls = codegen.sanitize(
        repository.get("interface_name") or entity, "Repository")
    lines = [
        f"records = self._repos[{repo_cls!r}]."
        f"{codegen.sanitize(candidate['name'], 'method')}({call_args})",
        "result = []",
        "for record in records:",
    ]
    fields = [name for name, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")]
    for raw, ident, _kind in params:
        if normalize(raw) in {normalize(name) for name in covered}:
            continue
        base = re.sub(r"_(?:after|before|from|to|start|end)$", "", raw,
                      flags=re.IGNORECASE)
        field = next(
            (name for name in fields
             if normalize(base) in normalize(name)
             or normalize(name).startswith(normalize(base))), None)
        if field is None:
            return None
        closing = re.search(r"_(?:before|to|end)$", raw, re.IGNORECASE)
        operator = "<=" if closing else ">="
        lines += [
            f"    if {ident} is not None and getattr(record, {field!r}, None) "
            f"is not None and not (getattr(record, {field!r}) {operator} {ident}):",
            "        continue",
        ]
    lines += ["    result.append(record)", "return result"]
    return lines






def _model_param_field(ctx, entity, raw):
    """The model field a service parameter names, allowing `new_` prefixes."""
    fields = [name for name, _field in fields_of(ctx, entity)]
    wanted = normalize(raw)
    exact = [name for name in fields if normalize(name) == wanted]
    if len(exact) == 1:
        return exact[0]
    for prefix in ("new", "updated", "current"):
        if wanted.startswith(prefix) and len(wanted) > len(prefix):
            rest = wanted[len(prefix):]
            matches = [name for name in fields if normalize(name) == rest]
            if len(matches) == 1:
                return matches[0]
    matches = [name for name in fields
               if wanted in normalize(name) or normalize(name) in wanted]
    return matches[0] if len(matches) == 1 else None




def _service_negative_stock_body(ctx, service_name, method, params, returns):
    """A bool guard rejecting a negative value written to a stock field."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    text = (normalize(method.get("name") or "") + " "
            + normalize(method.get("description") or ""))
    if "stock" not in text or "negative" not in text:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    numeric = [item for item in params
               if str(item[2]).lower() in ("int", "integer", "float", "decimal")]
    matches = [(item, _model_param_field(ctx, entity, item[0])) for item in numeric]
    matches = [(item, field) for item, field in matches
               if field and "stock" in normalize(field)]
    if len(matches) != 1:
        return None
    (raw, ident, _ptype), field = matches[0]
    error = _error_named(ctx, "negativestock", "negative", "stock")
    if error is None:
        return None
    return [
        f"if {ident} is not None and {ident} < 0:",
        f"    raise {error}({field + ' must be non-negative'!r})",
        "return True",
    ]




def _service_price_guard_body(ctx, service_name, method, params, returns):
    """A bool guard comparing two numeric model fields named in the description."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    description = str(method.get("description") or "").lower()
    operator, comparator = _comparison_phrase(description)
    if comparator is None:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    numeric = []
    for item in params:
        if str(item[2]).lower() not in ("int", "integer", "float", "decimal"):
            continue
        field = _model_param_field(ctx, entity, item[0])
        if field is None:
            continue
        phrase = normalize(field).replace("_", " ")
        position = description.find(field.replace("_", " "))
        if position < 0:
            position = description.find(normalize(field))
        if position >= 0:
            numeric.append((position, item, field))
    if len(numeric) != 2:
        return None
    numeric.sort()
    if numeric[0][0] >= description.find(comparator):
        return None
    if numeric[1][0] <= description.find(comparator):
        return None
    left, right = numeric[0][1], numeric[1][1]
    error = _error_named(ctx, "pricing", "price", "invalidpricing")
    if error is None:
        return None
    return [
        f"if not ({left[1]} {operator} {right[1]}):",
        f"    raise {error}('invalid price comparison')",
        "return True",
    ]


def _service_utilization_body(ctx, service_name, method, params, returns):
    """A percentage from a parent capacity and the sum of its children's stock."""
    if normalize(returns) not in ("float", "number", "decimal"):
        return None
    if "utilization" not in normalize(method.get("name") or ""):
        return None
    if len(params) != 1:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if _param_for_entity([params[0][0]], item)), None)
    if entity is None:
        return None
    parent_fields = fields_of(ctx, entity)
    capacity = next((name for name, field in parent_fields
                     if isinstance(field, dict)
                     and ("capacity" in normalize(name)
                          or "limit" in normalize(name))), None)
    if capacity is None:
        return None
    child = next((name for name in ctx["entity_names"]
                  if normalize(name) != normalize(entity)
                  and any(isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(entity)
                          for _n, field in fields_of(ctx, name))), None)
    if child is None:
        return None
    fk = next((name for name, field in fields_of(ctx, child)
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity"))
               == normalize(entity)), None)
    stock = next((name for name, field in fields_of(ctx, child)
                  if isinstance(field, dict) and "stock" in normalize(name)), None)
    if fk is None or stock is None:
        return None
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(entity)), None)
    child_repo = next((item for item in ctx["repositories"]
                       if normalize(item.get("entity")) == normalize(child)), None)
    if parent_repo is None or child_repo is None:
        return None
    read_parent = next((item.get("name") for item in parent_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_one"),
                       None)
    read_children = next((item.get("name") for item in child_repo.get("methods") or []
                          if isinstance(item, dict)
                          and codegen.classify_crud(item.get("name") or "") == "read_all"),
                         None)
    if read_parent is None or read_children is None:
        return None
    parent_cls = codegen.sanitize(parent_repo.get("interface_name") or entity, "Repository")
    child_cls = codegen.sanitize(child_repo.get("interface_name") or child, "Repository")
    pk = codegen.sanitize(primary_key_of(ctx, entity), "attr")
    param = codegen.sanitize(params[0][0], "param")
    return [
        f"record = self._repos[{parent_cls!r}].{codegen.sanitize(read_parent, 'method')}({param})",
        f"used = sum(item.{codegen.sanitize(stock, 'attr')} or 0 "
        f"for item in self._repos[{child_cls!r}].{codegen.sanitize(read_children, 'method')}() "
        f"if item.{codegen.sanitize(fk, 'attr')} == getattr(record, {pk!r}))",
        f"capacity = getattr(record, {codegen.sanitize(capacity, 'attr')!r}, 0) or 0",
        "if not capacity:",
        "    return 0.0",
        "return float(used) / capacity * 100.0",
    ]




def _service_plain_list_filter_body(ctx, method, params, returns):
    """Delegate a list-shaped filter to the entity repository's read_all."""
    raw_returns = method.get("return_type") or returns
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", raw_returns or "")}
    if "list" not in words or not params:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_params = [item.get("name") for item in read_all.get("params") or []
                   if isinstance(item, dict) and item.get("name")]
    args = []
    for raw, ident, _ptype in params:
        target = next((item for item in repo_params
                       if normalize(item) == normalize(raw)), None)
        if target is None:
            return None
        args.append(f"{codegen.sanitize(target, 'kw')}={ident}")
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    return [f"return self._repos[{repo_cls!r}].{codegen.sanitize(read_all.get('name'), 'method')}"
            f"({', '.join(args)})"]






def _entity_for_service(ctx, service_name):
    """The declared entity a service/repository name is built around.

    `ExpenseService` is exact; `WineInventoryService` contains `Wine`, so the
    longest declared entity name contained in the service name wins.  No
    domain-specific service spelling is assumed.
    """
    base = re.sub(r"(?:Service|Repository)$", "", str(service_name or ""))
    exact = next((item for item in ctx["entity_names"]
                  if normalize(item) == normalize(base)), None)
    if exact is not None:
        return exact
    contained = [item for item in ctx["entity_names"]
                 if normalize(item) and normalize(item) in normalize(base)]
    return max(contained, key=lambda item: len(normalize(item)), default=None)


def _service_export_csv_body(ctx, service_name, method, params, returns):
    """CSV export of the date-filtered records of the service's entity."""
    name = normalize(method.get("name") or "")
    if "export" not in name or "csv" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    model = model_of(ctx, entity) if entity else None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)         if entity else None
    if model is None or repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    field_names = [field_name for field_name, _field in fields_of(ctx, entity)]
    date_field = next((field_name for field_name, field in fields_of(ctx, entity)
                       if isinstance(field, dict)
                       and str(field.get("type") or "").lower()
                       in ("date", "datetime")), None)
    path_param = next((item for item in params
                       if any(word in normalize(item[0])
                              for word in ("file", "output", "path"))), None)
    if path_param is None:
        path_param = next((item for item in params
                           if str(item[2]).lower() in ("str", "string", "text")),
                          None)
    date_params = [item for item in params if item is not path_param]
    start = next((item for item in date_params
                  if any(word in normalize(item[0])
                         for word in ("start", "from"))), None)
    end = next((item for item in date_params
                if any(word in normalize(item[0])
                       for word in ("end", "to"))), None)
    path_expr = (codegen.sanitize(path_param[0], "param") if path_param
                 else repr(f"{normalize(entity) or 'export'}.csv"))
    row_values = []
    for field_name in field_names:
        field = next((item for name_, item in fields_of(ctx, entity)
                      if name_ == field_name), {})
        attr = f"record.{codegen.sanitize(field_name, 'attr')}"
        if str(field.get("type") or "").lower() in (
                "str", "string", "text", "date", "datetime"):
            attr = f"'' if {attr} is None else {attr}"
        row_values.append(attr)
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
    ]
    if date_field is not None:
        if start is not None:
            ident = codegen.sanitize(start[0], "param")
            lines.append(f"start = str({ident})[:10] if {ident} is not None else ''")
        else:
            lines.append("start = ''")
        if end is not None:
            ident = codegen.sanitize(end[0], "param")
            lines.append(f"end = str({ident})[:10] if {ident} is not None else ''")
        else:
            lines.append("end = ''")
        lines += [
            "filtered = []",
            "for record in records:",
            f"    date = str(getattr(record, {date_field!r}, None) or '')[:10]",
            "    if start and date < start:",
            "        continue",
            "    if end and date > end:",
            "        continue",
            "    filtered.append(record)",
        ]
    else:
        lines.append("filtered = records")
    lines += [
        f"with open({path_expr}, 'w', newline='', encoding='utf-8') as handle:",
        "    writer = csv.writer(handle)",
        f"    writer.writerow({field_names!r})",
        "    for record in filtered:",
        f"        writer.writerow([{', '.join(row_values)}])",
    ]
    return lines


def _service_export_json_body(ctx, service_name, method, params, returns):
    """JSON export of all records of the service's entity."""
    name = normalize(method.get("name") or "")
    if "export" not in name or "json" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    model = model_of(ctx, entity) if entity else None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if model is None or repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    field_names = [field_name for field_name, _field in fields_of(ctx, entity)]
    path_param = next((item for item in params
                       if any(word in normalize(item[0])
                              for word in ("file", "output", "path"))), None)
    path_expr = (codegen.sanitize(path_param[0], "param") if path_param
                 else repr(f"{normalize(entity) or 'export'}.json"))
    return [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "rows = []",
        "for record in records:",
        "    rows.append({",
        *[f"        {field_name!r}: getattr(record, {field_name!r}, None),"
          for field_name in field_names],
        "    })",
        f"with open({path_expr}, 'w', encoding='utf-8') as handle:",
        "    json.dump(rows, handle, indent=2, default=str)",
    ]


def _service_detect_recurring_body(ctx, service_name, method, params, returns):
    """Mark groups of same amount/related-record present in more than one month."""
    name = normalize(method.get("name") or "")
    if "recurring" not in name or "detect" not in name:
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    if repo is None:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name)
                        or "price" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict)
                 and ("date" in normalize(field_name)
                      or "period" in normalize(field_name))), None)
    relation = next((field_name for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)), None)
    recurring = next((field_name for field_name, field in fields
                      if isinstance(field, dict)
                      and "recurr" in normalize(field_name)), None)
    if amount is None or date is None or recurring is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    read_all = next((item.get("name") for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    update = next((item.get("name") for item in repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"),
                  None)
    if read_all is None or update is None:
        return None
    key_parts = [f"record.{codegen.sanitize(amount, 'attr')}"]
    if relation is not None:
        key_parts.append(f"record.{codegen.sanitize(relation, 'attr')}")
    month_attr = codegen.sanitize(date, "attr")
    flag_attr = codegen.sanitize(recurring, "kw")
    return [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        "groups = {}",
        "for record in records:",
        f"    key = ({', '.join(key_parts)}{',' if len(key_parts) == 1 else ''})",
        "    groups.setdefault(key, []).append(record)",
        "result = []",
        "for group in groups.values():",
        f"    months = {{str(getattr(item, {date!r}, None) or '')[:7] for item in group}}",
        "    if len(months) <= 1:",
        "        continue",
        "    for item in group:",
        f"        result.append(self._repos[{repo_cls!r}].{codegen.sanitize(update, 'method')}(item.{codegen.sanitize(primary_key_of(ctx, entity), 'attr')}, {flag_attr}=True))",
        "return result",
    ]


def _service_stock_value_body(ctx, method, params, returns):
    """Delegate a stock-value report to its repository aggregate."""
    name = normalize(method.get("name") or "")
    if params or "stock" not in name or "value" not in name:
        return None
    candidates = []
    for repo in ctx["repositories"]:
        for target in repo.get("methods") or []:
            if not isinstance(target, dict):
                continue
            target_name = normalize(target.get("name") or "")
            if "stock" in target_name and "value" in target_name:
                candidates.append((repo, target))
    if len(candidates) != 1:
        return None
    repo, target = candidates[0]
    holder = codegen.sanitize(repo.get("interface_name") or repo.get("entity"), "Repository")
    return [f"return self._repos[{holder!r}].{codegen.sanitize(target['name'], 'method')}()"]


def _service_mapping_update_body(ctx, service_name, method, params):
    """An update taking one dict, delegated to the repository's update."""
    if codegen.classify_crud(method.get("name") or "") != "update":
        return None
    if (service_name, method.get("name")) in (ctx.get("method_repairs") or {}):
        return None
    description = str(method.get("description") or "").lower()
    if any(word in description for word in SERVICE_CRUD_BLOCK_WORDS):
        return None
    mapping = next((item for item in params
                    if codegen.is_mapping_type(item[2])), None)
    key = next((item for item in params if item is not mapping), None)
    if mapping is None or key is None:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    target = next((item for item in (repo or {}).get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if repo is None or target is None:
        return None
    holder = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    key_name = codegen.sanitize(key[0], "param")
    data_name = codegen.sanitize(mapping[0], "param")
    target_params = [item.get("name") for item in target.get("params") or []
                     if isinstance(item, dict) and item.get("name")]
    key_target = next((item for item in target_params
                       if normalize(item) == normalize(key[0])), None)
    if key_target is None:
        return None
    extras = [item for item in target_params if item != key_target]
    call_args = [f"{codegen.sanitize(key_target, 'kw')}={key_name}"]
    call_args += [f"{codegen.sanitize(item, 'kw')}={data_name}.get({item!r})"
                  for item in extras]
    return [
        f"if {data_name} is None:",
        "    return",
        f"self._repos[{holder!r}].{codegen.sanitize(target['name'], 'method')}"
        f"({', '.join(call_args)})",
    ]











































































# --------------------------------------------------------------------------
# services (delegate on exact same-name repo methods, else stub)
# --------------------------------------------------------------------------

def _service_filter_uses_dates(ctx, port_names):
    """Whether any filter-composition body compares a date-typed field.

    The service twin of `_holds` compares raw values; a dataclass read
    carries `datetime.date`, while a CLI argument is ISO text, so a date
    criterion would raise `TypeError`. The module gets a small normaliser
    only when such a body exists, which keeps programs without date filters
    byte-identical.
    """
    for service in ctx["services"]:
        if normalize(service.get("service_name")) in port_names:
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            _declaration, params = _signature(method, ctx["entity_names"])
            plan = _service_filter_plan(ctx, method, params)
            if plan is None:
                continue
            field_names, field_types = plan[3], plan[4]
            for raw, _ident, _ptype in params:
                matched = codegen.match_param(field_names, raw)
                if matched and _is_date_type(field_types.get(matched[0])):
                    return True
    return False




def _service_validate_collection_body(ctx, service_name, method, params, returns):
    """Return required-field errors for an imported collection."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "list" not in normalize(returns) or not any(
            word in text for word in ("validat", "import")):
        return None
    entity = _entity_for_service(ctx, service_name)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    if model is None:
        return None
    required = [
        field["name"] for field in model.get("fields") or []
        if isinstance(field, dict) and field.get("name")
        and not field.get("primary_key")
        and field.get("nullable") is False
        and not normalize(field.get("name") or "").endswith("at")
    ]
    collection = next((ident for raw, ident, _kind in params
                       if "data" in normalize(raw) or "items" in normalize(raw)),
                      None)
    if collection is None:
        return None
    lines = ["errors = []"]
    lines += [f"for item in {collection} or []:",
              "    if not isinstance(item, dict):",
              "        errors.append('item must be an object')",
              "        continue"]
    for field in required:
        lines += [f"    if not item.get({field!r}):",
                  f"        errors.append({f'{entity}.{field} is required'!r})"]
    lines.append("return errors")
    return lines


def _service_validate_stock_body(ctx, service_name, method, params, returns):
    """Validate a collection of child lines against each product's stock."""
    name = normalize(method.get("name") or "")
    if not (name.startswith("validate") and "stock" in name):
        return None
    if normalize(returns) not in ("bool", "boolean"):
        return None
    collection = None
    for raw, ident, kind in params:
        if "list" in str(kind or "").lower() or "items" in normalize(raw):
            collection = (raw, ident, kind)
            break
    if collection is None:
        return None
    raw, ident, kind = collection
    tokens = {normalize(token) for token in
              re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(kind or ""))}
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in tokens), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    if model is None:
        return None
    fields = {normalize(field.get("name")): field for _n, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")}
    product_fk = None
    for field in fields.values():
        foreign = field.get("foreign_key") if isinstance(field, dict) else None
        target = foreign.get("target_entity") if isinstance(foreign, dict) else None
        target_model = model_of(ctx, target) if target else None
        if target_model is not None and any(
                "stock" in normalize(item.get("name") or "")
                for item in target_model.get("fields") or []
                if isinstance(item, dict)):
            product_fk = field
            break
    quantity = fields.get("quantity")
    if product_fk is None or quantity is None:
        return None
    product_entity = product_fk["foreign_key"].get("target_entity")
    product_model = model_of(ctx, product_entity)
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "")
                         == normalize(product_entity)), None)
    if product_model is None or product_repo is None:
        return None
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    read = next((item.get("name") for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"),
                None)
    if stock is None or read is None:
        return None
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_entity, "Repository")
    product_key = product_fk.get("name")
    qty_key = quantity.get("name")
    lines = [f"for item in {ident} or []:",
             f"    product_id = item.get({product_key!r}) if isinstance(item, dict) else getattr(item, {product_key!r}, None)",
             f"    quantity = item.get({qty_key!r}) if isinstance(item, dict) else getattr(item, {qty_key!r}, None)",
             "    if product_id is None or quantity is None:",
             "        return False",
             f"    product = self._repos[{product_cls!r}].{read}(product_id)",
             "    if product is None:",
             "        return False",
             f"    if getattr(product, {codegen.sanitize(stock, 'attr')!r}) is None or getattr(product, {codegen.sanitize(stock, 'attr')!r}) < quantity:",
             "        return False",
             "return True"]
    return lines


def _service_stock_collection_body(ctx, service_name, method, params, returns):
    """Apply a JSON/list of product quantities to stock.

    Some prose surfaces expose a batch `stock` action whose payload is a JSON
    string (`--order-items`) rather than typed child rows. Parse that payload,
    require enough stock, and decrement each product. An empty list is a valid
    no-op.
    """
    name = normalize(method.get("name") or "")
    if "stock" not in name or name.startswith(("validate", "update", "check")):
        return None
    if normalize(returns) not in ("none", "void", "nonetype", ""):
        return None
    payload = None
    for raw, ident, kind in params:
        if "items" in normalize(raw) or "lines" in normalize(raw):
            payload = (raw, ident, kind)
            break
    if payload is None:
        return None
    _raw, ident, kind = payload
    product_entity = next((item for item in ctx.get("entity_names") or []
                           if any("stock" in normalize(field.get("name") or "")
                                  for field in (model_of(ctx, item) or {}).get("fields") or []
                                  if isinstance(field, dict))), None)
    product_model = model_of(ctx, product_entity) if product_entity else None
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if normalize(repo.get("entity") or "")
                         == normalize(product_entity or "")), None)
    if product_model is None or product_repo is None:
        return None
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    read = next((item.get("name") for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"),
                None)
    update = next((item.get("name") for item in product_repo.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"),
                  None)
    if stock is None or read is None or update is None:
        return None
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_entity, "Repository")
    update_params = [item.get("name") for item in
                     (next((method_item for method_item in product_repo.get("methods") or []
                            if isinstance(method_item, dict)
                            and method_item.get("name") == update), {})
                      .get("params") or [])
                     if isinstance(item, dict) and item.get("name")]
    pk_name = update_params[0] if update_params else "id"
    error = next((error_item.get("name") for error_item in ctx.get("errors") or []
                  if isinstance(error_item, dict)
                  and ("stock" in normalize(error_item.get("name") or "")
                       or "insufficient" in normalize(error_item.get("name") or ""))),
                 "ValueError")
    is_list = "list" in str(kind or "").lower()
    lines = []
    if is_list:
        lines.append(f"items = {ident} or []")
    else:
        lines += [f"items = {ident} or '[]'",
                  "items = json.loads(items) if isinstance(items, str) else items"]
    lines += [
        "for item in items:",
        "    if not isinstance(item, dict):",
        "        continue",
        "    product_id = item.get('product_id')",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = self._repos[{product_cls!r}].{read}(product_id)",
        "    if product is None:",
        f"        raise errors.{codegen.sanitize(error)}",
        f"    available = getattr(product, {codegen.sanitize(stock, 'attr')!r}, None)",
        "    if available is None or available < quantity:",
        f"        raise errors.{codegen.sanitize(error)}",
        f"    self._repos[{product_cls!r}].{update}({codegen.sanitize(pk_name, 'kw')}=product_id, {codegen.sanitize(stock, 'kw')}=available - quantity)",
        "return None",
    ]
    return lines


def _canonical_read_one(repo):
    """The repository's key read, preferring `read_one` over a named finder."""
    methods = [item for item in (repo or {}).get("methods") or []
               if isinstance(item, dict) and item.get("name")]
    preferred = next((item["name"] for item in methods
                      if normalize(item["name"]) in
                      ("readone", "readonebyid", "getbyid", "findbyid")),
                     None)
    if preferred is not None:
        return preferred
    return next((item["name"] for item in methods
                 if codegen.classify_crud(item["name"]) == "read_one"), None)


def _service_availability_body(ctx, service_name, method, params, returns):
    """Answer `is_<entity>_available` from the entity's availability field."""
    name = normalize(method.get("name") or "")
    if normalize(returns) not in ("bool", "boolean") or "available" not in name:
        return None
    if len(params) != 1:
        return None
    raw, ident, _kind = params[0]
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    token = normalize(raw[:-3] if raw.endswith("_id") else raw)
    entity = next((item for key, item in entities.items()
                   if key == token or token in key), None)
    if entity is None:
        base = normalize(service_name or "")
        for suffix in ("service", "manager"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        entity = entities.get(base)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    field = next((item for item in model.get("fields") or []
                  if isinstance(item, dict)
                  and ("available" in normalize(item.get("name") or "")
                       or "borrowed" in normalize(item.get("name") or ""))),
                 None)
    read = _canonical_read_one(repo)
    if field is None or read is None:
        return None
    repo_cls = codegen.sanitize(
        repo.get("interface_name") or entity, "Repository")
    attr = codegen.sanitize(field.get("name"), "attr")
    kind = str(field.get("type") or "").lower()
    if kind in ("int", "integer", "float", "double", "decimal", "money"):
        value = f"(getattr(record, {attr!r}, None) or 0) > 0"
    elif kind in ("bool", "boolean"):
        value = f"bool(getattr(record, {attr!r}, False))"
    else:
        value = (f"str(getattr(record, {attr!r}, '')).lower() in "
                 "('available', 'true', 'yes', 'active')")
    return [
        f"record = self._repos[{repo_cls!r}].{read}({ident})",
        "if record is None:",
        "    return False",
        f"return {value}",
    ]


def _service_validate_borrow_body(ctx, service_name, method, params, returns):
    """Validate a borrow request from book availability and member existence."""
    name = normalize(method.get("name") or "")
    if not name.startswith("validate") or "borrow" not in name:
        return None
    if normalize(returns) not in ("bool", "boolean"):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    book_ident = next((ident for raw, ident, _kind in params
                       if "book" in normalize(raw)), None)
    member_ident = next((ident for raw, ident, _kind in params
                         if "member" in normalize(raw)), None)
    if book_ident is None:
        return None
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    book_entity = next((item for key, item in entities.items()
                        if "book" in key or "item" in key), None)
    member_entity = next((item for key, item in entities.items()
                          if "member" in key), None)
    if book_entity is None:
        return None
    book_model = model_of(ctx, book_entity)
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book_entity)),
                     None)
    if book_model is None or book_repo is None:
        return None
    read_book = _canonical_read_one(book_repo)
    available = next((field.get("name") for field in book_model.get("fields") or []
                      if isinstance(field, dict)
                      and str(field.get("type") or "").lower() in ("bool", "boolean")
                      and ("available" in normalize(field.get("name") or "")
                           or "borrowed" in normalize(field.get("name") or ""))),
                     None)
    if read_book is None or available is None:
        return None
    book_cls = codegen.sanitize(
        book_repo.get("interface_name") or book_entity, "Repository")
    lines = [
        f"book = self._repos[{book_cls!r}].{read_book}({book_ident})",
        "if book is None:",
        "    return False",
        f"if not getattr(book, {codegen.sanitize(available, 'attr')!r}, False):",
        "    return False",
    ]
    if member_ident is not None and member_entity is not None:
        member_repo = next((repo for repo in ctx.get("repositories") or []
                            if normalize(repo.get("entity") or "")
                            == normalize(member_entity)), None)
        read_member = _canonical_read_one(member_repo)
        if read_member is not None:
            member_cls = codegen.sanitize(
                member_repo.get("interface_name") or member_entity, "Repository")
            lines += [
                f"member = self._repos[{member_cls!r}].{read_member}({member_ident})",
                "if member is None:",
                "    return False",
            ]
    lines.append("return True")
    return lines


def _service_borrow_body(ctx, service_name, method, params, returns):
    """Borrow a book: create the loan row and mark the book unavailable."""
    name = normalize(method.get("name") or "")
    if not (name.startswith("borrow") or "borrow" in name):
        return None
    if normalize(returns) not in ("none", "void", "nonetype", ""):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    member_ident = next((ident for raw, ident, _kind in params
                         if "member" in normalize(raw)), None)
    book_ident = next((ident for raw, ident, _kind in params
                       if "book" in normalize(raw)), None)
    if member_ident is None or book_ident is None:
        return None
    entities = {normalize(item): item for item in ctx.get("entity_names") or []}
    member_entity = next((item for key, item in entities.items()
                          if "member" in key), None)
    book_entity = next((item for key, item in entities.items()
                        if "book" in key or "item" in key), None)
    record_entity = next((item for key, item in entities.items()
                          if "borrow" in key or "loan" in key), None)
    if member_entity is None or book_entity is None or record_entity is None:
        return None
    book_model = model_of(ctx, book_entity)
    record_model = model_of(ctx, record_entity)
    if book_model is None or record_model is None:
        return None
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book_entity)),
                     None)
    member_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(member_entity)),
                       None)
    record_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(record_entity)),
                       None)
    if book_repo is None or member_repo is None or record_repo is None:
        return None
    read_member = _canonical_read_one(member_repo)
    read_book = _canonical_read_one(book_repo)
    create_record = next((item.get("name") for item in record_repo.get("methods") or []
                          if isinstance(item, dict)
                          and codegen.classify_crud(item.get("name") or "") == "create"),
                         None)
    update_book = next((item.get("name") for item in book_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "update"),
                       None)
    if None in (read_member, read_book, create_record, update_book):
        return None
    available = next((field.get("name") for field in book_model.get("fields") or []
                      if isinstance(field, dict)
                      and normalize(field.get("name") or "") in
                      ("availablestatus", "available", "isavailable", "status")), None)
    if available is None:
        return None
    book_fields = {normalize(field.get("name")): field.get("name")
                   for field in record_model.get("fields") or []
                   if isinstance(field, dict) and field.get("name")}
    book_key = next((value for key, value in book_fields.items()
                     if "book" in key or key == "itemid"), None)
    member_key = next((value for key, value in book_fields.items()
                       if "member" in key), None)
    date_key = next((value for key, value in book_fields.items()
                     if "borrow" in key and ("date" in key or "at" in key)), None)
    if book_key is None or member_key is None:
        return None
    member_repo_cls = codegen.sanitize(
        member_repo.get("interface_name") or member_entity, "Repository")
    book_repo_cls = codegen.sanitize(
        book_repo.get("interface_name") or book_entity, "Repository")
    record_repo_cls = codegen.sanitize(
        record_repo.get("interface_name") or record_entity, "Repository")
    member_error = _registered_error(ctx, member_entity) or "ValueError"
    book_error = _registered_error(ctx, book_entity) or "ValueError"
    create_args = [f"{codegen.sanitize(member_key, 'kw')}={member_ident}",
                   f"{codegen.sanitize(book_key, 'kw')}={book_ident}"]
    if date_key:
        create_args.append(f"{codegen.sanitize(date_key, 'kw')}=datetime.datetime.now()")
    lines = [
        f"member = self._repos[{member_repo_cls!r}].{read_member}({member_ident})",
        "if member is None:",
        f"    raise errors.{codegen.sanitize(member_error)}",
        f"book = self._repos[{book_repo_cls!r}].{read_book}({book_ident})",
        "if book is None:",
        f"    raise errors.{codegen.sanitize(book_error)}",
        f"if not book.{codegen.sanitize(available, 'attr')}:",
        f"    raise errors.{codegen.sanitize(book_error)}",
        f"self._repos[{record_repo_cls!r}].{create_record}({', '.join(create_args)})",
        f"self._repos[{book_repo_cls!r}].{update_book}({codegen.sanitize(book_key, 'kw')}={book_ident}, {codegen.sanitize(available, 'kw')}=False)",
        "return None",
    ]
    return lines


def _service_return_book_body(ctx, service_name, method, params, returns):
    """Return a borrowed book: close the active record and make it available."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "return" not in text or "book" not in text:
        return None
    book = next((name for name in ctx.get("entity_names") or []
                 if any(isinstance(field, dict)
                        and ("available" in normalize(field.get("name") or "")
                             or "status" in normalize(field.get("name") or ""))
                        for field in (model_of(ctx, name) or {}).get("fields") or [])),
                None)
    if book is None:
        return None
    record = next((name for name in ctx.get("entity_names") or []
                   if name != book and any(
                       isinstance(field.get("foreign_key"), dict)
                       and normalize(field["foreign_key"].get("target_entity") or "")
                       == normalize(book)
                       for field in (model_of(ctx, name) or {}).get("fields") or [])
                   and any(normalize(field.get("name") or "") in (
                       "isreturned", "returndate") for field in
                       (model_of(ctx, name) or {}).get("fields") or [])), None)
    if record is None:
        return None
    record_model = model_of(ctx, record) or {}
    book_model = model_of(ctx, book) or {}
    record_pk = primary_key_of(ctx, record)
    book_pk = primary_key_of(ctx, book)
    returned = next((field["name"] for field in record_model.get("fields") or []
                     if isinstance(field, dict)
                     and normalize(field.get("name") or "") == "isreturned"), None)
    return_date = next((field["name"] for field in record_model.get("fields") or []
                        if isinstance(field, dict)
                        and normalize(field.get("name") or "") in
                        ("returndate", "returneddate")), None)
    available_field = next((field for field in book_model.get("fields") or []
                            if isinstance(field, dict)
                            and "available" in normalize(field.get("name") or "")),
                           None)
    available = available_field.get("name") if available_field else None
    if not available or not (returned or return_date):
        return None
    available_numeric = str(available_field.get("type") or "").lower() in (
        "int", "integer", "float", "double", "decimal", "money")
    return_field = next((field for field in record_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in
                         ("returndate", "returneddate")), None)
    return_is_date = str((return_field or {}).get("type") or "").lower() == "date"
    now_expr = ("datetime.date.today()" if return_is_date
                else "datetime.datetime.now()")
    status_field = next((field.get("name")
                         for field in record_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in
                         ("status", "state")), None)
    record_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(record)), None)
    book_repo = next((repo for repo in ctx.get("repositories") or []
                      if normalize(repo.get("entity") or "") == normalize(book)), None)
    if record_repo is None or book_repo is None:
        return None
    read_all = next((m.get("name") for m in record_repo.get("methods") or []
                     if isinstance(m, dict) and normalize(m.get("name") or "") == "readall"), None)
    update_record = next((m.get("name") for m in record_repo.get("methods") or []
                          if isinstance(m, dict) and normalize(m.get("name") or "") == "update"), None)
    update_book = next((m.get("name") for m in book_repo.get("methods") or []
                        if isinstance(m, dict) and normalize(m.get("name") or "") == "update"), None)
    if not read_all or not update_record or not update_book:
        return None
    book_read = _canonical_read_one(book_repo)
    if available_numeric and book_read is None:
        return None
    record_holder = codegen.sanitize(record_repo.get("interface_name") or record, "Repository")
    book_holder = codegen.sanitize(book_repo.get("interface_name") or book, "Repository")
    names = {normalize(raw): ident for raw, ident, _kind in params}
    book_param = next((ident for raw, ident in names.items() if raw.endswith("bookid")), None)
    member_param = next((ident for raw, ident in names.items() if raw.endswith("memberid")), None)
    borrow_param = next((ident for raw, ident in names.items()
                         if raw.endswith(("borrowid", "recordid", "loanid",
                                           "borrowrecordid"))), None)
    if not book_param and borrow_param:
        read_one = _canonical_read_one(record_repo)
        book_fk = next((field.get("name")
                        for field in record_model.get("fields") or []
                        if isinstance(field, dict)
                        and isinstance(field.get("foreign_key"), dict)
                        and normalize(field["foreign_key"].get("target_entity") or "")
                        == normalize(book)), None)
        if read_one is None or book_fk is None or book_read is None:
            return None
        record_error = _registered_error(ctx, record)
        error = (f"errors.{codegen.sanitize(record_error)}"
                 if record_error else "ValueError")
        patch = []
        if return_date:
            patch.append(f"{return_date}={now_expr}")
        if returned:
            patch.append(f"{returned}=True")
        if status_field:
            patch.append(f"{status_field}='returned'")
        lines = [
            f"record = self._repos[{record_holder!r}].{read_one}({borrow_param})",
            "if record is None:",
            f"    raise {error}",
            f"self._repos[{record_holder!r}].{update_record}({record_pk}=record.{record_pk}, {', '.join(patch)})",
        ]
        if available_numeric:
            lines += [
                f"book = self._repos[{book_holder!r}].{book_read}(record.{book_fk})",
                "if book is None:",
                f"    raise ValueError('book not found')",
                f"self._repos[{book_holder!r}].{update_book}({book_pk}=record.{book_fk}, {available}=book.{available} + 1)",
            ]
        else:
            lines.append(
                f"self._repos[{book_holder!r}].{update_book}({book_pk}=record.{book_fk}, {available}=True)")
        lines.append("return")
        return lines
    if not book_param:
        return None
    criteria = f"{book_param}={book_param}" + (f", {member_param}={member_param}" if member_param else "")
    if returned:
        condition = f"getattr(record, {returned!r}, None)"
        changes = [f"{returned}=True"]
        if return_date:
            changes.append(f"{return_date}={now_expr}")
    else:
        condition = f"getattr(record, {return_date!r}, None) is not None"
        changes = [f"{return_date}={now_expr}"]
    if status_field:
        changes.append(f"{status_field}='returned'")
    error = "errors.BorrowRecordNotFoundError" if any(
        isinstance(item, dict) and "BorrowRecord" in str(item.get("name") or "")
        for item in ctx.get("errors") or []) else "ValueError"
    lines = [
        f"records = self._repos[{record_holder!r}].{read_all}({criteria})",
        "for record in records:",
        f"    if {condition}:",
        "        continue",
        f"    self._repos[{record_holder!r}].{update_record}({record_pk}=record.{record_pk}, {', '.join(changes)})",
    ]
    if available_numeric:
        lines += [
            f"    book = self._repos[{book_holder!r}].{book_read}({book_param})",
            "    if book is None:",
            "        continue",
            f"    self._repos[{book_holder!r}].{update_book}({book_pk}={book_param}, {available}=book.{available} + 1)",
        ]
    else:
        lines.append(
            f"    self._repos[{book_holder!r}].{update_book}({book_pk}={book_param}, {available}=True)")
    lines += [
        "    return",
        f"raise {error}('borrow record not found')",
    ]
    return lines


def _service_capacity_guard_body(ctx, service_name, method, params, returns):
    """A bool guard rejecting a child addition over a parent capacity."""
    if normalize(returns) not in ("bool", "boolean"):
        return None
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "capacity" not in text:
        return None
    parent = None
    parent_id = None
    for raw, ident, _kind in params:
        base = normalize(raw)
        if not base.endswith("id"):
            continue
        candidate = next((name for name in ctx.get("entity_names") or []
                          if normalize(name) == base[:-2]
                          or normalize(name).endswith(base[:-2])
                          or normalize(name) in base), None)
        if candidate and any("capacity" in normalize(field.get("name") or "")
                             for field in (model_of(ctx, candidate) or {}).get("fields") or []):
            parent, parent_id = candidate, ident
            break
    if parent is None:
        return None
    child = next((name for name in ctx.get("entity_names") or []
                  if name != parent
                  and any(isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity") or "")
                          == normalize(parent)
                          for field in (model_of(ctx, name) or {}).get("fields") or [])
                  and any("stock" in normalize(field.get("name") or "")
                          or "quantity" in normalize(field.get("name") or "")
                          for field in (model_of(ctx, name) or {}).get("fields") or [])),
                 None)
    parent_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(parent)), None)
    child_repo = next((repo for repo in ctx.get("repositories") or []
                       if normalize(repo.get("entity") or "") == normalize(child)), None)
    if child is None or parent_repo is None or child_repo is None:
        return None
    capacity = next((field["name"] for field in
                     (model_of(ctx, parent) or {}).get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    quantity = next((field["name"] for field in
                     (model_of(ctx, child) or {}).get("fields") or []
                     if isinstance(field, dict)
                     and ("stock" in normalize(field.get("name") or "")
                          or "quantity" in normalize(field.get("name") or ""))), None)
    fk = next((field["name"] for field in (model_of(ctx, child) or {}).get("fields") or []
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity") or "")
               == normalize(parent)), None)
    if not capacity or not quantity or not fk:
        return None
    error = _error_named(ctx, "overcapacity", "capacity", "location")
    error_expr = error or "ValueError"
    parent_holder = codegen.sanitize(parent_repo.get("interface_name") or parent, "Repository")
    child_holder = codegen.sanitize(child_repo.get("interface_name") or child, "Repository")
    child_read = next((m.get("name") for m in child_repo.get("methods") or []
                       if isinstance(m, dict) and normalize(m.get("name") or "") == "readall"), None)
    parent_read = next((m.get("name") for m in parent_repo.get("methods") or []
                        if isinstance(m, dict) and normalize(m.get("name") or "") == "readone"), None)
    if not child_read or not parent_read:
        return None
    return [
        f"location = self._repos[{parent_holder!r}].{parent_read}({parent_id})",
        "if location is None:",
        f"    raise {error_expr}('location not found')",
        f"wines = self._repos[{child_holder!r}].{child_read}({fk}={parent_id})",
        f"used = sum((item.{quantity} or 0) for item in wines)",
        f"if used + 1 > location.{capacity}:",
        f"    raise {error_expr}('storage location capacity exceeded')",
        "return True",
    ]


def _service_notification_body(method, params, returns):
    """Log a notification for a side-effect method the prompt asks to log."""
    text = normalize(str(method.get("name") or "") + " " +
                     str(method.get("description") or ""))
    if "notif" not in text or normalize(returns) not in (
            "none", "void", "", "nonetype"):
        return None
    names = {normalize(raw): ident for raw, ident, _kind in params}
    recipient = next((ident for raw, ident in names.items()
                      if "recipient" in raw or raw in ("to", "email")), None)
    message = next((ident for raw, ident in names.items()
                    if "message" in raw or "body" in raw or "text" in raw), None)
    if recipient and message:
        return [
            f"message = f\"Notification to {{{recipient}}}: "
            f"{{{message}}}\"",
            "print(message)",
        ]
    if recipient:
        return [f"print(f\"Notification sent to {{{recipient}}}\")"]
    if message:
        return [f"print(f\"Notification: {{{message}}}\")"]
    return ['print("Notification sent")']


def _service_confirm_stock_body(ctx, service_name, method, params):
    """Confirm an existing order, reserve child-line stock, create its invoice.

    The graph is the rule: a parent with `status`, a child carrying the
    parent key + product key + quantity, a product with a stock field, and an
    invoice repository when the contract creates one.  Every call name comes
    from the extracted repositories.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("confirm"):
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    pk = _declared_primary_key(ctx, entity)
    repository = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or pk is None or repository is None:
        return None
    read = next((item for item in repository.get("methods") or []
                 if isinstance(item, dict)
                 and codegen.classify_crud(item.get("name") or "") == "read_one"), None)
    update = next((item for item in repository.get("methods") or []
                   if isinstance(item, dict)
                   and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and (normalize(field.get("name") or "") in ("status", "state")
                        or normalize(field.get("name") or "").endswith("status"))), None)
    child = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [field for field in candidate.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        parent_fk = next((field for field in fields
                          if isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity") or "")
                          == normalize(entity)), None)
        product_fk = _product_foreign_key(fields)
        quantity = next((field for field in fields
                         if normalize(field.get("name") or "") == "quantity"), None)
        if parent_fk and product_fk and quantity:
            child = (candidate, parent_fk, product_fk, quantity)
            break
    if child is None:
        return None
    child_model, parent_fk, product_fk, quantity_field = child
    child_repo = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "")
                       == normalize(child_model["name"])), None)
    product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
        if isinstance(product_fk.get("foreign_key"), dict) else None
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "")
                         == normalize(product_name or "")), None)
    product_model = model_of(ctx, product_name)
    if child_repo is None or product_repo is None or product_model is None:
        return None
    product_pk = _declared_primary_key(ctx, product_name)
    stock = next((field.get("name") for field in product_model.get("fields") or []
                  if isinstance(field, dict)
                  and "stock" in normalize(field.get("name") or "")), None)
    product_read = next((item for item in product_repo.get("methods") or []
                         if isinstance(item, dict)
                         and normalize(item.get("name") or "") in
                         ("readone", "getbyid", "findbyid")), None) \
        or next((item for item in product_repo.get("methods") or []
                 if isinstance(item, dict)
                 and normalize(item.get("name") or "").startswith("readone")), None)
    product_update = next((item for item in product_repo.get("methods") or []
                           if isinstance(item, dict)
                           and codegen.classify_crud(item.get("name") or "") == "update"), None)
    if not product_pk or not stock or product_read is None or product_update is None:
        return None
    list_method = next(
        (item for item in child_repo.get("methods") or []
         if isinstance(item, dict)
         and ("by" + normalize(entity) + "id") in normalize(item.get("name") or "")),
        None) or next((item for item in child_repo.get("methods") or []
                       if isinstance(item, dict)
                       and codegen.classify_crud(item.get("name") or "") == "read_all"), None)
    if list_method is None:
        return None
    key = next((p.get("name") for p in method.get("params") or []
                if isinstance(p, dict) and normalize(p.get("name") or "").endswith("id")),
               None)
    if key is None:
        return None
    def exact_error(name):
        wanted = normalize(name + "NotFoundError")
        return next((error.get("name") for error in ctx.get("errors") or []
                     if isinstance(error, dict)
                     and normalize(error.get("name") or "") == wanted), None)

    parent_error = exact_error(entity) or f"{entity}NotFoundError"
    product_error = exact_error(product_name) or f"{product_name}NotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and ("stock" in normalize(error.get("name") or "")
                             or "insufficient" in normalize(error.get("name") or ""))),
                       "InsufficientStockError")
    child_cls = codegen.sanitize(child_repo.get("interface_name") or child_model["name"],
                                 "Repository")
    product_cls = codegen.sanitize(
        product_repo.get("interface_name") or product_name, "Repository")
    list_params = [p.get("name") for p in list_method.get("params") or []
                   if isinstance(p, dict) and p.get("name")]
    list_call = (f"self._repos[{child_cls!r}]."
                 f"{codegen.sanitize(list_method['name'], 'method')}("
                 f"{codegen.sanitize(list_params[0], 'param')}={codegen.sanitize(key, 'param')})"
                 if list_params else
                 f"self._repos[{child_cls!r}]."
                 f"{codegen.sanitize(list_method['name'], 'method')}()")
    lines = [
        f"{entity.lower()} = self._repos[{codegen.sanitize(repository.get('interface_name') or entity, 'Repository')!r}].{codegen.sanitize(read['name'], 'method')}({codegen.sanitize(key, 'param')})",
        f"if {entity.lower()} is None:",
        f"    raise errors.{codegen.sanitize(parent_error)}",
        f"lines = {list_call}",
        "total = 0",
        "for line in lines:",
        f"    product = self._repos[{product_cls!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=line.{codegen.sanitize(product_fk['name'], 'attr')})",
        f"    if product is None:",
        f"        raise errors.{codegen.sanitize(product_error)}",
        f"    if product.{codegen.sanitize(stock, 'attr')} < line.{codegen.sanitize(quantity_field['name'], 'attr')}:",
        f"        raise errors.{codegen.sanitize(stock_error)}",
        f"    self._repos[{product_cls!r}].{codegen.sanitize(product_update['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=product.{codegen.sanitize(product_pk, 'attr')}, {codegen.sanitize(stock, 'kw')}=product.{codegen.sanitize(stock, 'attr')} - line.{codegen.sanitize(quantity_field['name'], 'attr')})",
        f"    total += line.{codegen.sanitize(quantity_field['name'], 'attr')} * getattr(line, 'unit_price', 0)",
    ]
    update_kwargs = []
    if status:
        update_kwargs.append(f"{codegen.sanitize(status, 'kw')}='confirmed'")
    for field in model.get("fields") or []:
        if isinstance(field, dict) and normalize(field.get("name") or "") == "confirmedat":
            update_kwargs.append(f"{codegen.sanitize(field['name'], 'kw')}=datetime.datetime.now()")
    if update_kwargs:
        lines.append(
            f"self._repos[{codegen.sanitize(repository.get('interface_name') or entity, 'Repository')!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={entity.lower()}.{codegen.sanitize(pk, 'attr')}, {', '.join(update_kwargs)})")
    invoice = next((repo for repo in ctx.get("repositories") or []
                    if isinstance(repo, dict)
                    and normalize(repo.get("entity") or "") == "invoice"), None)
    if invoice is not None:
        invoice_create = next((item for item in invoice.get("methods") or []
                               if isinstance(item, dict)
                               and codegen.classify_crud(item.get("name") or "") == "create"), None)
        if invoice_create is not None:
            invoice_cls = codegen.sanitize(
                invoice.get("interface_name") or "InvoiceRepository", "Repository")
            invoice_params = {
                normalize(p.get("name")): p.get("name")
                for p in invoice_create.get("params") or []
                if isinstance(p, dict) and p.get("name")}
            call = []
            for key_name, param_name in invoice_params.items():
                if key_name == normalize(entity) + "id":
                    value = (f"{entity.lower()}."
                             f"{codegen.sanitize(pk, 'attr')}")
                elif any(token in key_name for token in
                         ("date", "time", "generated", "created")):
                    value = "datetime.datetime.now()"
                elif any(token in key_name for token in
                         ("total", "amount", "price", "value")):
                    value = "total"
                else:
                    continue
                call.append(f"{codegen.sanitize(param_name, 'kw')}={value}")
            lines.append(
                f"self._repos[{invoice_cls!r}].{codegen.sanitize(invoice_create['name'], 'method')}({', '.join(call)})")
    return lines


def _transition_precondition_lines(ctx, service_name, method, entity, status):
    """Guard a transition with a contract's documented source state."""
    contract = contract_for(ctx.get("contracts") or [], service_name,
                            method.get("name"))
    if not isinstance(contract, dict):
        return []
    lines = []
    for precondition in contract.get("preconditions") or []:
        if not isinstance(precondition, dict):
            continue
        if precondition.get("raise_when") != "false":
            continue
        check = str(precondition.get("check") or "")
        match = re.search(
            r"[A-Za-z_]\w*\.([A-Za-z_]\w*)\s*==\s*['\"]([^'\"]+)['\"]",
            check)
        if match is None or normalize(match.group(1)) != normalize(status):
            continue
        error = str(precondition.get("error") or "ValueError")
        if error in ("ValueError", "TypeError", "Exception"):
            raise_line = f"raise {error}({check!r})"
        else:
            raise_line = f"raise errors.{codegen.sanitize(error)}({check!r})"
        lines += [
            f"if not ({entity.lower()}.{status} == {match.group(2)!r}):",
            f"    {raise_line}",
        ]
    return lines


def _service_transition_body(ctx, service_name, method, params):
    """Set a status field for cancel/ship and restore stock on cancel."""
    name = normalize(method.get("name") or "")
    verb = next((word for word in ("cancel", "ship", "close", "reopen",
                                   "approve", "reject", "confirm")
                 if name.startswith(word)), None)
    if verb is None:
        return None
    # Confirming with child lines and stock has its own reservation body; let
    # that run instead of replacing it with a plain status write.
    if verb == "confirm" and _service_confirm_stock_body(
            ctx, service_name, method, params) is not None:
        return None
    base = normalize(service_name or "")
    for suffix in ("service", "manager"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    entity = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) in name), None) \
        or next((item for item in ctx.get("entity_names") or []
                 if normalize(item) == base), None)
    if entity is None:
        return None
    model = model_of(ctx, entity)
    repo = next((repo for repo in ctx.get("repositories") or []
                 if normalize(repo.get("entity") or "") == normalize(entity)), None)
    if model is None or repo is None:
        return None
    read = next((m for m in repo.get("methods") or []
                 if isinstance(m, dict)
                 and codegen.classify_crud(m.get("name") or "") == "read_one"), None)
    update = next((m for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and codegen.classify_crud(m.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    status = next((field.get("name") for field in model.get("fields") or []
                   if isinstance(field, dict)
                   and (normalize(field.get("name") or "") in ("status", "state")
                        or normalize(field.get("name") or "").endswith("status"))), None)
    if status is None:
        return None
    key = next((p.get("name") for p in method.get("params") or []
                if isinstance(p, dict) and normalize(p.get("name") or "").endswith("id")),
               None)
    if key is None:
        return None
    target = {"cancel": "cancelled", "ship": "shipped", "close": "closed",
              "reopen": "open", "approve": "approved",
              "reject": "rejected", "confirm": "confirmed"}[verb]
    pk = primary_key_of(ctx, entity)
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    update_kwargs = [f"{codegen.sanitize(status, 'kw')}={target!r}"]
    stamp = next((field.get("name") for field in model.get("fields") or []
                  if isinstance(field, dict)
                  and normalize(field.get("name") or "")
                  == normalize(target) + "at"), None)
    if stamp:
        update_kwargs.append(
            f"{codegen.sanitize(stamp, 'kw')}=datetime.datetime.now()")
    lines = [
        f"{entity.lower()} = self._repos[{repo_cls!r}].{codegen.sanitize(read['name'], 'method')}({codegen.sanitize(key, 'param')})",
        f"if {entity.lower()} is None:",
        f"    raise {('errors.' + codegen.sanitize(_registered_error(ctx, entity))) if _registered_error(ctx, entity) else 'ValueError'}(f'{entity} not found')",
    ]
    lines.extend(_transition_precondition_lines(
        ctx, service_name, method, entity, status))
    if verb == "cancel":
        child = None
        for candidate in ctx.get("models") or []:
            if not isinstance(candidate, dict) or not candidate.get("name"):
                continue
            fields = [field for field in candidate.get("fields") or []
                      if isinstance(field, dict) and field.get("name")]
            parent_fk = next((field for field in fields
                              if isinstance(field.get("foreign_key"), dict)
                              and normalize(field["foreign_key"].get("target_entity") or "")
                              == normalize(entity)), None)
            product_fk = _product_foreign_key(fields)
            quantity = next((field for field in fields
                             if normalize(field.get("name") or "") == "quantity"), None)
            if parent_fk and product_fk and quantity:
                child = (candidate, parent_fk, product_fk, quantity)
                break
        if child is not None:
            child_model, parent_fk, product_fk, quantity_field = child
            child_repo = next((repo for repo in ctx.get("repositories") or []
                               if isinstance(repo, dict)
                               and normalize(repo.get("entity") or "")
                               == normalize(child_model["name"])), None)
            product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
                if isinstance(product_fk.get("foreign_key"), dict) else None
            product_repo = next((repo for repo in ctx.get("repositories") or []
                                 if isinstance(repo, dict)
                                 and normalize(repo.get("entity") or "")
                                 == normalize(product_name or "")), None)
            product_model = model_of(ctx, product_name)
            if child_repo and product_repo and product_model:
                stock = next((field.get("name")
                              for field in product_model.get("fields") or []
                              if isinstance(field, dict)
                              and "stock" in normalize(field.get("name") or "")), None)
                product_pk = _declared_primary_key(ctx, product_name)
                product_read = next(
                    (m for m in product_repo.get("methods") or []
                     if isinstance(m, dict)
                     and normalize(m.get("name") or "") in
                     ("readone", "getbyid", "findbyid", "readbyid")), None) \
                    or next((m for m in product_repo.get("methods") or []
                             if isinstance(m, dict)
                             and codegen.classify_crud(m.get("name") or "") ==
                             "read_one"
                             and "stock" not in normalize(m.get("name") or "")),
                            None)
                product_update = next((m for m in product_repo.get("methods") or []
                                       if isinstance(m, dict)
                                       and codegen.classify_crud(m.get("name") or "") == "update"), None)
                list_method = next((m for m in child_repo.get("methods") or []
                                    if isinstance(m, dict)
                                    and ("by" + normalize(entity) + "id")
                                    in normalize(m.get("name") or "")), None) \
                    or next((m for m in child_repo.get("methods") or []
                             if isinstance(m, dict)
                             and codegen.classify_crud(m.get("name") or "") == "read_all"), None)
                if stock and product_pk and product_read and product_update and list_method:
                    child_cls = codegen.sanitize(
                        child_repo.get("interface_name") or child_model["name"],
                        "Repository")
                    product_cls = codegen.sanitize(
                        product_repo.get("interface_name") or product_name,
                        "Repository")
                    list_params = [p.get("name") for p in list_method.get("params") or []
                                   if isinstance(p, dict) and p.get("name")]
                    call = (f"self._repos[{child_cls!r}]."
                            f"{codegen.sanitize(list_method['name'], 'method')}("
                            f"{codegen.sanitize(list_params[0], 'param')}={codegen.sanitize(key, 'param')})"
                            if list_params else
                            f"self._repos[{child_cls!r}]."
                            f"{codegen.sanitize(list_method['name'], 'method')}()")
                    lines += [
                        f"for line in {call}:",
                        f"    product = self._repos[{product_cls!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=line.{codegen.sanitize(product_fk['name'], 'attr')})",
                        "    if product is None:",
                        "        continue",
                        f"    self._repos[{product_cls!r}].{codegen.sanitize(product_update['name'], 'method')}({codegen.sanitize(product_pk, 'param')}=product.{codegen.sanitize(product_pk, 'attr')}, {codegen.sanitize(stock, 'kw')}=product.{codegen.sanitize(stock, 'attr')} + line.{codegen.sanitize(quantity_field['name'], 'attr')})",
                    ]
    lines.append(
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update['name'], 'method')}({codegen.sanitize(pk, 'param')}={entity.lower()}.{codegen.sanitize(pk, 'attr')}, {', '.join(update_kwargs)})")
    return lines


def _service_place_order_body(ctx, method, params, returns):
    """Mechanical order placement: validate, create parent/lines, decrement stock.

    This is the recurring shape of `place_order(customer_id, order_items)`.
    Every name below comes from the extracted model/repository graph; if a
    required relation or stock field is absent, the method stays a stub.
    """
    return_text = method.get("return_type") or returns or ""
    if "place" not in normalize(method.get("name") or "") \
            or "order" not in normalize(str(return_text)):
        return None
    entity_names = ctx.get("entity_names") or []
    order = next((name for name in entity_names
                  if normalize(name) in normalize(str(return_text))), None)
    if order is None:
        return None
    order_model = model_of(ctx, order)
    order_pk = _declared_primary_key(ctx, order)
    order_repo = next((repo for repo in ctx.get("repositories") or []
                       if isinstance(repo, dict)
                       and normalize(repo.get("entity") or "") == normalize(order)), None)
    if order_model is None or order_repo is None or order_pk is None:
        return None
    create_order = next((m for m in order_repo.get("methods") or []
                         if isinstance(m, dict)
                         and normalize(m.get("name") or "") == "create"), None)
    if create_order is None:
        return None
    customer = next((name for name in entity_names
                     if any(normalize(p.get("name") or "") == normalize(name) + "id"
                            or normalize(p.get("name") or "") == normalize(name)
                            for p in method.get("params") or []
                            if isinstance(p, dict))), None)
    if customer is None:
        return None
    customer_repo = next((repo for repo in ctx.get("repositories") or []
                          if isinstance(repo, dict)
                          and normalize(repo.get("entity") or "") == normalize(customer)), None)
    if customer_repo is None:
        return None
    customer_read = next((m for m in customer_repo.get("methods") or []
                          if isinstance(m, dict)
                          and normalize(m.get("name") or "") == "readone"), None)
    if customer_read is None:
        return None
    line_model = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [f for f in candidate.get("fields") or [] if isinstance(f, dict)]
        if any(isinstance(f.get("foreign_key"), dict)
               and normalize(f["foreign_key"].get("target_entity") or "") == normalize(order)
               for f in fields) and _product_foreign_key(fields) is not None \
                and any(normalize(f.get("name") or "") == "quantity" for f in fields):
            line_model = candidate
            break
    if line_model is None:
        return None
    line_pk = _declared_primary_key(ctx, line_model["name"])
    line_repo = next((repo for repo in ctx.get("repositories") or []
                      if isinstance(repo, dict)
                      and normalize(repo.get("entity") or "") == normalize(line_model["name"])), None)
    if line_repo is None or line_pk is None:
        return None
    create_line = next((m for m in line_repo.get("methods") or []
                        if isinstance(m, dict)
                        and normalize(m.get("name") or "") == "create"), None)
    if create_line is None:
        return None
    product_fk = _product_foreign_key(line_model.get("fields") or [])
    product_name = None
    if product_fk and isinstance(product_fk.get("foreign_key"), dict):
        product_name = product_fk["foreign_key"].get("target_entity")
    if product_name is None:
        return None
    product_model = model_of(ctx, product_name)
    product_repo = next((repo for repo in ctx.get("repositories") or []
                         if isinstance(repo, dict)
                         and normalize(repo.get("entity") or "") == normalize(product_name)), None)
    product_pk = _declared_primary_key(ctx, product_name)
    if product_model is None or product_repo is None or product_pk is None:
        return None
    stock = next((name for name, field in fields_of(ctx, product_name)
                  if isinstance(field, dict) and "stock" in normalize(name)), None)
    if stock is None:
        return None
    product_read = next((m for m in product_repo.get("methods") or []
                         if isinstance(m, dict)
                         and normalize(m.get("name") or "") == "readone"), None)
    product_update = next((m for m in product_repo.get("methods") or []
                           if isinstance(m, dict)
                           and normalize(m.get("name") or "") == "update"), None)
    if product_read is None or product_update is None:
        return None
    customer_param = next((p.get("name") for p in method.get("params") or []
                           if isinstance(p, dict)
                           and (normalize(p.get("name") or "") == normalize(customer) + "id"
                                or normalize(p.get("name") or "") == normalize(customer))), None)
    items_param = next((p.get("name") for p in method.get("params") or []
                        if isinstance(p, dict)
                        and "item" in normalize(p.get("name") or "")), None)
    if customer_param is None or items_param is None:
        return None
    customer_read_params = [p.get("name") for p in customer_read.get("params") or []
                            if isinstance(p, dict) and p.get("name")]
    if not customer_read_params:
        return None
    order_create_params = {p.get("name") for p in create_order.get("params") or []
                           if isinstance(p, dict) and p.get("name")}
    line_create_params = {p.get("name") for p in create_line.get("params") or []
                          if isinstance(p, dict) and p.get("name")}
    product_read_params = [p.get("name") for p in product_read.get("params") or []
                           if isinstance(p, dict) and p.get("name")]
    product_update_params = {p.get("name") for p in product_update.get("params") or []
                             if isinstance(p, dict) and p.get("name")}
    if not product_read_params:
        return None
    customer_error = _registered_error(ctx, customer) or "CustomerNotFoundError"
    product_error = _registered_error(ctx, product_name) or "ProductNotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and ("stock" in normalize(error.get("name") or "")
                             or "insufficient" in normalize(error.get("name") or ""))),
                       "InsufficientStockError")
    order_call = [
        f"{codegen.sanitize(k, 'kw')}={codegen.sanitize(customer_param, 'param')}"
        for k in order_create_params if normalize(k) == normalize(customer) + "id"]
    if any(normalize(k) in ("orderdate", "createdat", "date") for k in order_create_params):
        date_key = next(k for k in order_create_params
                        if normalize(k) in ("orderdate", "createdat", "date"))
        order_call.append(f"{codegen.sanitize(date_key, 'kw')}=datetime.datetime.now()")
    lines = [
        f"{codegen.sanitize(customer_param, 'param')} = {codegen.sanitize(customer_param, 'param')}",
        f"{codegen.sanitize(customer, 'customer')} = self._repos[{codegen.sanitize(customer_repo.get('interface_name') or customer, 'Repository')!r}].{codegen.sanitize(customer_read['name'], 'method')}({codegen.sanitize(customer_read_params[0], 'param')}={codegen.sanitize(customer_param, 'param')})",
        f"if {codegen.sanitize(customer, 'customer')} is None:",
        f"    raise errors.{codegen.sanitize(customer_error)}",
        f"items = {codegen.sanitize(items_param, 'param')} or []",
        "for item in items:",
        f"    product_id = item.get({product_fk['name']!r})",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_read_params[0], 'param')}=product_id)",
        f"    if product is None:",
        f"        raise errors.{codegen.sanitize(product_error)}",
        f"    if product.{stock} is None or product.{stock} < quantity:",
        f"        raise errors.{codegen.sanitize(stock_error)}",
        f"order = self._repos[{codegen.sanitize(order_repo.get('interface_name') or order, 'Repository')!r}].{codegen.sanitize(create_order['name'], 'method')}({', '.join(order_call)})",
        "for item in items:",
        f"    product_id = item.get({product_fk['name']!r})",
        "    quantity = item.get('quantity')",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    self._repos[{codegen.sanitize(line_repo.get('interface_name') or line_model['name'], 'Repository')!r}].{codegen.sanitize(create_line['name'], 'method')}(" + ", ".join(
            f"{codegen.sanitize(k, 'kw')}=" + (
                f"order.{codegen.sanitize(order_pk, 'param')}"
                if normalize(k) == normalize(order) + "id"
                else "product_id" if normalize(k) == normalize(product_fk["name"])
                else "quantity")
            for k in line_create_params
            if normalize(k) in (normalize(order) + "id", normalize(product_fk["name"]), "quantity")) + ")",
        f"    product = self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_read['name'], 'method')}({codegen.sanitize(product_read_params[0], 'param')}=product_id)",
        f"    self._repos[{codegen.sanitize(product_repo.get('interface_name') or product_name, 'Repository')!r}].{codegen.sanitize(product_update['name'], 'method')}(" + ", ".join(
            [f"{codegen.sanitize(k, 'kw')}=product_id" for k in product_update_params if normalize(k) == normalize(product_pk)] + [f"{codegen.sanitize(stock, 'kw')}=product.{stock} - quantity"] ) + ")",
        "return order",
    ]
    # Remove a leading no-op assignment for readability.
    if lines and lines[0].count(" = ") == 1 and lines[0].split(" = ")[0] == lines[0].split(" = ")[1]:
        lines = lines[1:]
    return lines


def _service_aggregate_body(ctx, service_name, method, plan):
    """A service-level aggregate from an extraction-side plan."""
    entity = plan.get("entity")
    slots = plan.get("slots") or {}
    repo = next((item for item in ctx["repositories"]
                 if item.get("entity") == entity), None)
    if repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity,
                               "Repository")
    read_all = next((item for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if read_all is None:
        return None
    target = slots.get("target_field")
    date_field = slots.get("date_field")
    fk_field = slots.get("fk_field")
    if not target or not date_field:
        return None
    params = [p.get("name") for p in method.get("params") or []
              if isinstance(p, dict) and p.get("name")]
    fk_param = fk_field if fk_field in params else None
    start = next((p for p in params if "start" in p.lower()
                  or p.lower().startswith("from")), None)
    end = next((p for p in params if "end" in p.lower()
                or p.lower().startswith("to")), None)
    lines = [
        f"records = self._repos[{repo_cls!r}].{codegen.sanitize(read_all['name'], 'method')}()",
        "total = 0",
        "by_key = {}",
        "for record in records:",
    ]
    indent = "    "
    if fk_param:
        lines += [f"{indent}if {fk_param} is not None and "
                  f"record.{fk_field} != {fk_param}:",
                  f"{indent}    continue"]
    if start:
        lines += [f"{indent}when = str(record.{date_field} or '')[:10]",
                  f"{indent}if {start} is not None and when < str({start})[:10]:",
                  f"{indent}    continue"]
    if end:
        lines += [f"{indent}when = str(record.{date_field} or '')[:10]",
                  f"{indent}if {end} is not None and when > str({end})[:10]:",
                  f"{indent}    continue"]
    lines += [f"{indent}value = record.{target} or 0",
              f"{indent}total += value",
              f"{indent}key = record.{fk_field}" if fk_field else f"{indent}key = None",
              f"{indent}by_key[key] = by_key.get(key, 0) + value"]
    returns = normalize(method.get("return_type") or "")
    if "dict" in returns or "mapping" in returns:
        lines.append("return {'total_spending': total, 'category_spending': by_key}")
    elif "list" in returns:
        return None
    else:
        lines.append("return total")
    return lines


def emit_services(ctx, repo_index, stats):
    """Service classes: same-name delegation or documented stubs."""
    port_names = {normalize(r.get("interface_name") or "") for r in ctx["repositories"]}
    date_filters = _service_filter_uses_dates(ctx, port_names)
    lines = ['"""Services. A method with the same name as a repository method delegates',
             "to it; anything else raises NotImplementedError with its work order.",
             '"""',
             "",
             "from typing import Any, Dict, List, Optional, Tuple, Union",
             "",
             "import calendar",
             "import csv",
             "import datetime",
             "import json",
             "",
             "import models",
             "import errors",
             "from store import match_criterion",
             "",
             "",
             "def _holds(actual, operator, expected):",
             '    """Twin of `store._holds`: the operators filter composition reuses."""',
             '    if operator == "eq":',
             "        return actual == expected",
             '    if operator == "ge":',
             "        return actual is not None and actual >= expected",
             '    if operator == "le":',
             "        return actual is not None and actual <= expected",
             '    if operator == "gt":',
             "        return actual is not None and actual > expected",
             '    if operator == "lt":',
             "        return actual is not None and actual < expected",
             '    raise ValueError(f"unknown operator {operator!r}")',
             ""]
    lines += ["",
              "def _as_date(value):",
              '    """Accept an ISO string or a date object; return a date or None."""',
              "    if value is None or isinstance(value, datetime.date):",
              "        return value",
              "    return datetime.date.fromisoformat(str(value))",
              ""]
    if date_filters:
        lines += ["",
                  "def _filter_value(value):",
                  '    """Dates compare as ISO text, the form the store keeps."""',
                  '    return value.isoformat() if hasattr(value, "isoformat") else value',
                  ""]
    emitted = set()
    atomic_extra = {}
    for service in ctx["services"]:
        name = service.get("service_name")
        if normalize(name) in port_names \
                or normalize(name).endswith("repository"):
            # A repository contract is implemented by repositories.py. When
            # persistence is skipped there is no port name to compare, but
            # the `*Repository` suffix still identifies the same layer.
            continue
        cls = codegen.sanitize(name, "Service")
        emitted.add(cls)
        lines += ["", "", f"class {cls}:",
                  "",
                  "    def __init__(self, repos):",
                  "        self._repos = repos",
                  ""]
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, detail = codegen.plan_method(
                method, _match_entry(ctx, name, method["name"]), ctx["entity_names"])
            fname = codegen.sanitize(method["name"], "method")
            declaration, params = _signature(method, ctx["entity_names"])
            returns = _return_of(method, ctx["entity_names"])
            program = (ctx.get("programs") or {}).get(
                (name, method["name"]))
            if isinstance(program, dict):
                program_body = _program_body(ctx, program)
                if program_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              '[reviewed program]"""']
                    lines.extend("        " + line if line else ""
                                 for line in program_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "reviewed program")
                    continue
            # A recognized state verb has a mechanical body. A compiled
            # contract must not replace it with a weaker assignment (the old
            # confirm contract appended `'confirmed'` to the current state).
            transition = _service_transition_body(ctx, name, method, params)
            if transition is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical state transition]"""']
                lines.extend("        " + line if line else ""
                             for line in transition)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "state transition")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            contract = contract_for(
                ctx.get("contracts") or [], name, method["name"])
            compiled, compile_reason = contract_compiler.compile_contract(
                contract, method, ctx)
            if compiled is not None:
                compiled_body = _program_body(ctx, compiled)
                if compiled_body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[closed contract: {compile_reason}]"""']
                    lines.extend("        " + line if line else ""
                                 for line in compiled_body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "closed-contract", True,
                            compile_reason)
                    continue
            validate_collection = _service_validate_collection_body(
                ctx, name, method, params, returns)
            if validate_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical collection validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "collection validation")
                continue
            return_book = _service_return_book_body(
                ctx, name, method, params, returns)
            if return_book is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical return]"""']
                lines.extend("        " + line if line else ""
                             for line in return_book)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "return book")
                continue
            capacity_guard = _service_capacity_guard_body(
                ctx, name, method, params, returns)
            if capacity_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical capacity guard]"""']
                lines.extend("        " + line if line else ""
                             for line in capacity_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "capacity guard")
                continue
            notification = _service_notification_body(method, params, returns)
            if notification is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical notification log]"""']
                lines.extend("        " + line if line else ""
                             for line in notification)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "notification log")
                continue
            place_order = _service_place_order_body(ctx, method, params, returns)
            if place_order is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical order placement]"""']
                lines.extend("        " + line if line else "" for line in place_order)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "order placement")
                # Placement writes an order, its lines and product stock;
                # wrap it in the store transaction like a multi-write contract.
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            availability = _service_availability_body(
                ctx, name, method, params, returns)
            if availability is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability check]"""']
                lines.extend("        " + line if line else ""
                             for line in availability)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability check")
                continue
            validate_borrow = _service_validate_borrow_body(
                ctx, name, method, params, returns)
            if validate_borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow validation")
                continue
            stock_collection = _service_stock_collection_body(
                ctx, name, method, params, returns)
            if stock_collection is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock update]"""']
                lines.extend("        " + line if line else ""
                             for line in stock_collection)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock update")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            borrow = _service_borrow_body(ctx, name, method, params, returns)
            if borrow is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow + availability]"""']
                lines.extend("        " + line if line else "" for line in borrow)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            validate_stock = _service_validate_stock_body(
                ctx, name, method, params, returns)
            if validate_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock validation]"""']
                lines.extend("        " + line if line else ""
                             for line in validate_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock validation")
                continue
            confirm_stock = _service_confirm_stock_body(
                ctx, name, method, params)
            if confirm_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical confirm + stock reservation]"""']
                lines.extend("        " + line if line else ""
                             for line in confirm_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "confirm stock reservation")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            wrapper = _service_crud_wrapper(
                ctx, name, method, params, returns)
            if wrapper is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CRUD wrapper]"""']
                lines.extend("        " + line if line else "" for line in wrapper)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mechanical CRUD wrapper")
                continue
            count_report = _service_count_report_body(
                ctx, method, params, returns)
            if count_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count report]"""']
                lines.extend("        " + line if line else "" for line in count_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count report")
                continue
            stock_report = _service_stock_report_body(
                ctx, method, params, returns)
            if stock_report is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock report]"""']
                lines.extend("        " + line if line else "" for line in stock_report)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock report")
                continue
            plan = (ctx.get("method_plans") or {}).get((name, method["name"]))
            if plan and plan.get("strategy") == "mechanical" \
                    and str(plan.get("pattern") or "").startswith("AGGREGATE"):
                body = _service_aggregate_body(ctx, name, method, plan)
                if body is not None:
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[{plan.get("pattern")} via extraction plan]"""']
                    lines.extend("        " + line if line else "" for line in body)
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], "mechanical", True,
                            f"plan:{plan.get('pattern')}")
                    continue
            low_stock_body = _service_low_stock_body(
                ctx, method, params, returns, name)
            if low_stock_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical low-stock filter]"""']
                lines.extend("        " + line if line else ""
                             for line in low_stock_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "low-stock filter")
                continue
            stock_value = _service_stock_value_body(ctx, method, params, returns)
            if stock_value is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the stock-value aggregate]"""']
                lines.extend("        " + line if line else "" for line in stock_value)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "stock value delegation")
                continue
            mapping_update = _service_mapping_update_body(
                ctx, name, method, params)
            if mapping_update is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the mapping to the repository update]"""']
                lines.extend("        " + line if line else "" for line in mapping_update)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "mapping update")
                continue
            export_csv = _service_export_csv_body(ctx, name, method, params, returns)
            if export_csv is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical CSV export]"""']
                lines.extend("        " + line if line else "" for line in export_csv)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "csv export")
                continue
            export_json = _service_export_json_body(
                ctx, name, method, params, returns)
            if export_json is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical JSON export]"""']
                lines.extend("        " + line if line else ""
                             for line in export_json)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "json export")
                continue
            recurring = _service_detect_recurring_body(
                ctx, name, method, params, returns)
            if recurring is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical recurring detection]"""']
                lines.extend("        " + line if line else "" for line in recurring)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "recurring detection")
                continue
            overdue = _service_overdue_body(ctx, method, params, returns)
            if overdue is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical overdue read]"""']
                lines.extend("        " + line if line else "" for line in overdue)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "overdue read")
                continue
            count_all = _service_count_all_body(ctx, name, method, params)
            if count_all is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count]"""']
                lines.extend("        " + line if line else ""
                             for line in count_all)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "count all")
                continue
            borrow_status = _service_borrow_status_body(
                ctx, name, method, params)
            if borrow_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical borrow status]"""']
                lines.extend("        " + line if line else ""
                             for line in borrow_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "borrow status")
                continue
            update_status = _service_update_status_body(
                ctx, name, method, params)
            if update_status is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical status update]"""']
                lines.extend("        " + line if line else ""
                             for line in update_status)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "status update")
                continue
            available_list = _service_available_list_body(
                ctx, method, params, returns)
            if available_list is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical availability list]"""']
                lines.extend("        " + line if line else ""
                             for line in available_list)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "availability list")
                continue
            search_delegate = _service_search_delegate_body(
                ctx, method, params, returns)
            if search_delegate is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates to the repository search]"""']
                lines.extend("        " + line if line else "" for line in search_delegate)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "search delegation")
                continue
            search_multi = _service_search_multi_body(
                ctx, method, params, returns)
            if search_multi is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical multi-filter search]"""']
                lines.extend("        " + line if line else ""
                             for line in search_multi)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "multi-filter search")
                continue
            plain_filter = _service_plain_list_filter_body(
                ctx, method, params, returns)
            if plain_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[delegates the list filter to read_all]"""']
                lines.extend("        " + line if line else "" for line in plain_filter)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "plain list filter")
                continue
            negative_stock = _service_negative_stock_body(
                ctx, name, method, params, returns)
            if negative_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical non-negative stock guard]"""']
                lines.extend("        " + line if line else "" for line in negative_stock)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "negative stock guard")
                continue
            price_guard = _service_price_guard_body(
                ctx, name, method, params, returns)
            if price_guard is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical price comparison guard]"""']
                lines.extend("        " + line if line else "" for line in price_guard)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "price guard")
                continue
            utilization = _service_utilization_body(
                ctx, name, method, params, returns)
            if utilization is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical utilization]"""']
                lines.extend("        " + line if line else "" for line in utilization)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "utilization")
                continue
            related_body = _service_related_filter_body(ctx, method, params)
            if related_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[filters through one relation]"""']
                lines.extend("        " + line if line else ""
                             for line in related_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "related filter")
                continue
            assign_capacity = _service_assign_capacity_body(
                ctx, name, method, params, returns)
            if assign_capacity is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical assignment with capacity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_capacity)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign capacity")
                atomic_extra.setdefault(cls, []).append(fname)
                continue
            assign_body = _service_assign_body(
                ctx, name, method, params, returns)
            if assign_body is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[assigns a record to its related entity]"""']
                lines.extend("        " + line if line else ""
                             for line in assign_body)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "assign relation")
                continue
            standard_read = _service_standard_read_body(
                ctx, method, params, returns)
            if standard_read is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical standard read]"""']
                lines.extend("        " + line if line else ""
                             for line in standard_read)
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        "standard read")
                continue
            delegate = _service_delegate(ctx, method, repo_index)
            cancel_delegate = _service_cancel_stock_delegate(
                ctx, method, params, delegate)
            if cancel_delegate is not None:
                target_cls, tname = cancel_delegate
                call = ", ".join(ident for _, ident, _ in params)
                prefix = "return " if normalize(returns) not in (
                    "none", "nonetype", "void", "") else ""
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          f'[delegates to {target_cls}.{tname} — cancel/restore]"""',
                          f"        {prefix}self._repos[{target_cls!r}].{tname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True,
                        f"delegate-cancel:{target_cls}.{tname}")
                continue
            if delegate is not None and strategy.startswith("crud:"):
                target_cls, _ = delegate
                call = ", ".join(ident for _, ident, _ in params)
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} [delegates to {target_cls}.{fname}]"""',
                          f"        return self._repos[{target_cls!r}].{fname}({call})"]
                stats["implemented"] += 1
                _record(stats, name, method["name"], strategy, True, "delegate")
                continue
            if strategy.startswith("crud:"):
                renamed = _rename_target(
                    ctx, method,
                    [normalize(raw) for raw, _, _ in params],
                    normalize(returns))
                if renamed is None and strategy == "crud:read_one":
                    renamed = _read_one_target(
                        ctx, method,
                        [normalize(raw) for raw, _, _ in params],
                        normalize(returns))
                if renamed is not None:
                    target_cls, target_method = renamed
                    tname = codegen.sanitize(target_method["name"], "method")
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — renamed from {fname}]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True, "rename")
                    continue
                if strategy in ("crud:filter", "crud:read_all"):
                    composed = _service_filter_plan(ctx, method, params)
                    if composed is not None:
                        repo_cls, read_all, entity, field_names, field_types = composed
                        try:
                            body = _service_filter_body(
                                fname, declaration, returns, method, repo_cls,
                                read_all, entity, field_names, field_types,
                                params, detail)
                        except _Unmappable as stuck:
                            body = None
                            detail = (f"parameter {stuck.param!r} maps to "
                                      "no field")
                        if body is not None:
                            lines += body
                            stats["implemented"] += 1
                            _record(stats, name, method["name"], strategy, True,
                                    f"compose:{repo_cls}.{read_all}")
                            continue
            record = ctx.get("slots", {}).get((name, method["name"]))
            plan = _service_guard_plan(
                ctx, name, method,
                record.get("slots", {}) if isinstance(record, dict) else {})
            if plan is not None:
                body = _service_guard_body(
                    fname, declaration, returns, method, plan, detail)
                if body is not None:
                    lines += body
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            "guard")
                    continue
            if delegate is not None:
                realized = _realized_delegate(ctx, name, method, params,
                                              returns, delegate)
                if realized is not None:
                    target_cls, tname = realized
                    call = ", ".join(ident for _, ident, _ in params)
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[delegates to {target_cls}.{tname} — pattern realized by target]"""',
                              f"        return self._repos[{target_cls!r}].{tname}({call})"]
                    stats["implemented"] += 1
                    _record(stats, name, method["name"], strategy, True,
                            f"delegate-realized:{target_cls}.{tname}")
                    continue
                where = f" [same-name repo method on {delegate[0]} is {detail}]"
            elif strategy.startswith("crud:"):
                where = " [no same-name repository method to delegate to]"
            else:
                where = f" [{detail}]"
            lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                      f'        """{_docstring(method.get("description"))}{where}"""',
                      "        raise NotImplementedError(",
                      f'            "{cls}.{fname}: {detail}")']
            stats["stubs"] += 1
            stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
            _record(stats, name, method["name"], strategy, False, detail)
    atomic = {holder: list(names) for holder, names in atomic_extra.items()}
    for contract in ctx.get("contracts") or []:
        if not isinstance(contract, dict):
            continue
        writes = (len(contract.get("effects") or [])
                  + len(contract.get("creates") or []))
        holder = codegen.sanitize(contract.get("holder"), "Service")
        method = codegen.sanitize(contract.get("method"), "method")
        if writes > 1 and holder in emitted and method:
            atomic.setdefault(holder, []).append(method)
    if atomic:
        lines += [
            "", "",
            "def _atomic(method):",
            '    """Run a multi-write service method in one store transaction."""',
            "    def wrapper(self, *args, **kwargs):",
            "        store = None",
            "        for repo in self._repos.values():",
            "            store = getattr(repo, '_store', None)",
            "            if store is not None:",
            "                break",
            "        if store is None or not hasattr(store, 'transaction'):",
            "            return method(self, *args, **kwargs)",
            "        with store.transaction():",
            "            return method(self, *args, **kwargs)",
            "    wrapper.__name__ = method.__name__",
            "    wrapper.__doc__ = method.__doc__",
            "    wrapper.__wrapped__ = method",
            "    return wrapper",
        ]
        for holder in sorted(atomic):
            lines += ["", "", f"for _name in {atomic[holder]!r}:"]
            lines += [f"    if hasattr({holder}, _name):"]
            lines += [f"        setattr({holder}, _name, "
                      f"_atomic(getattr({holder}, _name)))"]
    return "\n".join(lines) + "\n"




def _program_expr(value):
    """A reviewed program expression, validated as a Python expression."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        ast.parse(value, mode="eval")
    except SyntaxError:
        return None
    return value


def _program_error(ctx, name):
    """`errors.Name` for a registered error, or `ValueError`."""
    if not isinstance(name, str) or not name:
        return "ValueError"
    registered = {item.get("name") for item in ctx.get("errors") or []
                  if isinstance(item, dict)}
    if name in registered:
        return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _program_call(repo, method, args):
    rendered = ", ".join(_program_expr(arg) or "None" for arg in args or [])
    return f"self._repos[{repo!r}].{codegen.sanitize(method, 'method')}({rendered})"


def _program_steps(ctx, steps, indent=0):
    """Lines for a reviewed declarative service program, or None."""
    pad = " " * indent
    lines = []
    for step in steps or []:
        if not isinstance(step, dict):
            return None
        op = str(step.get("op") or "").strip().lower()
        repo = step.get("repo")
        method = step.get("method")
        if op in ("read", "query", "call", "create", "update"):
            if not isinstance(repo, str) or not isinstance(method, str):
                return None
        if op == "read":
            target = step.get("as")
            expr = _program_expr(step.get("expr")) if step.get("expr") else None
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args) or not isinstance(target, str):
                return None
            call = _program_call(repo, method, args)
            if expr:
                call = f"{expr} if {expr} is not None else {call}"
            lines.append(f"{pad}{target} = {call}")
            error = step.get("error")
            if error:
                message = step.get("message") or f"{target} not found"
                lines.append(f"{pad}if {target} is None:")
                lines.append(f"{pad}    raise {_program_error(ctx, error)}({message!r})")
            continue
        if op == "query":
            target = step.get("as")
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args) or not isinstance(target, str):
                return None
            lines.append(f"{pad}{target} = {_program_call(repo, method, args)}")
            continue
        if op == "check":
            condition = _program_expr(step.get("condition"))
            if condition is None:
                return None
            error = _program_error(ctx, step.get("error"))
            message = step.get("message") or condition
            lines.append(f"{pad}if {condition}:")
            lines.append(f"{pad}    raise {error}({message!r})")
            continue
        if op == "assign":
            name = step.get("name")
            expr = _program_expr(step.get("expr"))
            if not isinstance(name, str) or expr is None:
                return None
            lines.append(f"{pad}{name} = {expr}")
            continue
        if op == "add":
            name = step.get("name")
            expr = _program_expr(step.get("expr"))
            if not isinstance(name, str) or expr is None:
                return None
            lines.append(f"{pad}{name} += {expr}")
            continue
        if op == "for_each":
            collection = _program_expr(step.get("collection"))
            name = step.get("as")
            if collection is None or not isinstance(name, str):
                return None
            nested = _program_steps(ctx, step.get("steps") or [], indent + 4)
            if nested is None:
                return None
            lines.append(f"{pad}for {name} in {collection}:")
            lines.extend(nested or [f"{pad}    pass"])
            continue
        if op == "update":
            args = [_program_expr(arg) for arg in step.get("args") or []]
            fields = step.get("fields") or {}
            if any(arg is None for arg in args) or not isinstance(fields, dict):
                return None
            rendered_fields = []
            for key, value in fields.items():
                expr = _program_expr(value)
                if expr is None:
                    return None
                rendered_fields.append(f"{codegen.sanitize(key, 'kw')}={expr}")
            lines.append(
                f"{pad}{_program_call(repo, method, args)}" if not rendered_fields
                else f"{pad}self._repos[{repo!r}].{codegen.sanitize(method, 'method')}"
                     f"({', '.join([*(_program_expr(arg) for arg in args or []), *rendered_fields])})")
            continue
        if op == "create":
            fields = step.get("fields") or {}
            if not isinstance(fields, dict):
                return None
            rendered = []
            for key, value in fields.items():
                expr = _program_expr(value)
                if expr is None:
                    return None
                rendered.append(f"{codegen.sanitize(key, 'kw')}={expr}")
            lines.append(
                f"{pad}self._repos[{repo!r}].{codegen.sanitize(method, 'method')}"
                f"({', '.join(rendered)})")
            continue
        if op == "call":
            args = [_program_expr(arg) for arg in step.get("args") or []]
            if any(arg is None for arg in args):
                return None
            lines.append(f"{pad}{_program_call(repo, method, args)}")
            continue
        if op == "return":
            expr = _program_expr(step.get("expr"))
            lines.append(f"{pad}return {expr if expr is not None else 'None'}")
            continue
        if op == "raise":
            error = _program_error(ctx, step.get("error"))
            message = step.get("message") or "refused"
            lines.append(f"{pad}raise {error}({message!r})")
            continue
        return None
    return lines


def _program_body(ctx, program):
    """A body from one reviewed declarative program, with no domain nouns."""
    lines = _program_steps(ctx, program.get("steps") or [])
    if lines is None:
        return None
    # Validate the expressions and generated body as one unit.
    source = "def _body():\n" + "\n".join(
        "    " + line if line.strip() else "" for line in lines)
    try:
        compile(source, "service_program", "exec")
    except SyntaxError:
        return None
    return lines


def _service_low_stock_body(ctx, method, params, returns, service_name=None):
    """A list/report of products below their category's reorder threshold.

    The data model carries the whole rule: the product's stock field, its
    category FK, and the category's threshold field.  The model kept writing
    the `low_only=False` branch as "not None", which returned only low-stock
    products for a false flag; deriving the body from the fields removes that
    whole class of prompt-dependent error.
    """
    name = normalize(method.get("name") or "")
    raw_params = [item[0] if isinstance(item, tuple) else item.get("name")
                  for item in params if item]
    low_param = next((raw for raw in raw_params
                      if "low" in normalize(raw)), None)
    if "low" not in name and low_param is None:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in words), None)
    if entity is None:
        # A service may type a report as `list[dict]` even though the body is
        # a scan over one entity.  The method name and its description name
        # the entity the same way the prompt does; use that evidence rather
        # than falling back to an unguarded LLM body.
        text = normalize(
            str(method.get("name") or "") + " "
            + str(method.get("description") or ""))
        candidates = [item for item in ctx["entity_names"]
                      if normalize(item) in text]
        # A low-stock sentence mentions both the product and its category.
        # The entity being scanned is the one that owns the stock field.
        stocked = [item for item in candidates
                   if any("stock" in normalize(field_name)
                          for field_name, _field in fields_of(ctx, item))]
        if len(stocked) == 1:
            entity = stocked[0]
        elif len(candidates) == 1:
            entity = candidates[0]
    if entity is None and service_name:
        base = normalize(service_name)
        for suffix in ("service", "repository"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        entity = next((item for item in ctx["entity_names"]
                       if normalize(item) == base), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    stock = next((name for name, field in fields
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    relation = next(((name, field) for name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if stock is None or relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    threshold = next((name for name, field in fields_of(ctx, parent)
                      if isinstance(field, dict)
                      and ("threshold" in normalize(name)
                           or "reorder" in normalize(name))), None)
    if threshold is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(parent)), None)
    if repo is None or parent_repo is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    parent_cls = codegen.sanitize(
        parent_repo.get("interface_name") or parent, "Repository")
    read_all = next((item["name"] for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    parent_read = next((item["name"] for item in parent_repo.get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_all"),
                       None)
    if read_all is None or parent_read is None:
        return None
    category_param = next((raw for raw in raw_params
                           if normalize(raw) == normalize(relation_name)), None)
    repo_params = {item.get("name") for item in
                   (next(method for method in repo.get("methods") or []
                         if isinstance(method, dict)
                         and method.get("name") == read_all).get("params") or [])
                   if isinstance(item, dict)}
    category_arg = (f"{codegen.sanitize(category_param, 'param')}="
                    f"{codegen.sanitize(category_param, 'param')}"
                    if category_param and relation_name in repo_params else "")
    base = f"self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}({category_arg})"
    parent_pk = primary_key_of(ctx, parent)
    product_fk = codegen.sanitize(relation_name, "attr")
    stock_attr = codegen.sanitize(stock, "attr")
    threshold_attr = codegen.sanitize(threshold, "attr")
    parent_pk_attr = codegen.sanitize(parent_pk, "attr")
    lines = [f"products = {base}"]
    if low_param is not None:
        low = codegen.sanitize(low_param, "param")
        lines.append(f"if {low} is not True:")
        lines.append("    return products")
    lines += [
        f"categories = self._repos[{parent_cls!r}].{codegen.sanitize(parent_read, 'method')}()",
        f"thresholds = {{row.{parent_pk_attr}: row.{threshold_attr} for row in categories}}",
        "result = []",
        "for product in products:",
        f"    if product.{product_fk} is None:",
        "        continue",
        f"    threshold = thresholds.get(product.{product_fk})",
        "    if threshold is not None and product." + f"{stock_attr} < threshold:",
        "        result.append(product)",
        "return result",
    ]
    return lines


def _service_count_report_body(ctx, method, params, returns):
    """A `{status: count}` report over one entity field."""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    if "dict" not in words or "list" in words or params:
        return None
    name_tokens = _tokens_for_report(method.get("name") or "")
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in name_tokens), None)
    if entity is None:
        return None
    fields = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    field = next((fields[token] for token in name_tokens if token in fields), None)
    if field is None:
        return None
    values = _field_vocabulary(ctx, entity, field)
    if not values:
        match = re.search(r"status(?:es)?\s*:\s*(.+)",
                          method.get("description") or "", re.IGNORECASE)
        if match:
            values = [value.strip(" `'\"") for value in re.split(
                r",|\bor\b", match.group(1)) if value.strip(" `'\"")]
    if not values:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    read_all = next((item["name"] for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    if repo is None or read_all is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    attr = codegen.sanitize(field, "attr")
    var = codegen.sanitize(entity.lower(), "row")
    return [
        f"counts = {{{', '.join(repr(value) + ': 0' for value in values)}}}",
        f"for {var} in self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}():",
        f"    key = {var}.{attr}",
        "    if key in counts:",
        "        counts[key] += 1",
        "return counts",
    ]


def _tokens_for_report(name):
    return [token for token in re.split(r"[_-]+", str(name or "").lower()) if token]


def _service_stock_report_body(ctx, method, params, returns):
    """A list of product rows carrying their category name."""
    name = normalize(method.get("name") or "")
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns or "")}
    if params or "list" not in words or "stock" not in name or "report" not in name:
        return None
    entity = next((item for item in ctx["entity_names"]
                   if normalize(item) in normalize(method.get("name") or "")), None)
    if entity is None:
        return None
    fields = fields_of(ctx, entity)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                        if isinstance(field, dict)
                        and normalize(field_name) == "name"), None)
    if parent_name is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(entity)), None)
    parent_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(parent)), None)
    read_all = next((item["name"] for item in (repo or {}).get("methods") or []
                     if isinstance(item, dict)
                     and codegen.classify_crud(item.get("name") or "") == "read_all"),
                    None)
    parent_read = next((item["name"] for item in (parent_repo or {}).get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_all"),
                       None)
    if repo is None or parent_repo is None or read_all is None or parent_read is None:
        return None
    repo_cls = codegen.sanitize(repo.get("interface_name") or entity, "Repository")
    parent_cls = codegen.sanitize(
        parent_repo.get("interface_name") or parent, "Repository")
    parent_pk = codegen.sanitize(primary_key_of(ctx, parent), "attr")
    rows = {}
    for field_name, _field in fields:
        rows[field_name] = f"'{field_name}': {codegen.sanitize(entity.lower(), 'row')}.{codegen.sanitize(field_name, 'attr')}"
    rows[f"{normalize(parent)}_name"] = (
        f"'{normalize(parent)}_name': names.get("
        f"{codegen.sanitize(entity.lower(), 'row')}.{codegen.sanitize(relation_name, 'attr')})")
    var = codegen.sanitize(entity.lower(), "row")
    return [
        f"rows = self._repos[{repo_cls!r}].{codegen.sanitize(read_all, 'method')}()",
        f"parents = self._repos[{parent_cls!r}].{codegen.sanitize(parent_read, 'method')}()",
        f"names = {{row.{parent_pk}: row.{codegen.sanitize(parent_name, 'attr')} for row in parents}}",
        "result = []",
        f"for {var} in rows:",
        "    result.append({" + ", ".join(rows.values()) + "})",
        "return result",
    ]


def _service_related_filter_body(ctx, method, params):
    """Filter a list through one intermediate relation (Invoice -> Order -> Customer).

    A service method such as `search_invoices_by_customer(customer_id)` has no
    direct FK from Invoice to Customer; the path is one hop through Order.
    The model graph is the authority, so this emits a read-all plus an id set
    instead of inventing a field or delegating to a wrong repository.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith(("search", "find", "list", "get")):
        return None
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return None
    target = next((entity for entity in ctx["entity_names"]
                   if normalize(entity) in normalize(returns)), None)
    if target is None or len(params) != 1:
        return None
    raw = params[0][0] if isinstance(params[0], tuple) else params[0].get("name")
    if not isinstance(raw, str) or not raw.endswith("_id"):
        return None
    related = next((entity for entity in ctx["entity_names"]
                    if normalize(entity) == normalize(raw[:-3])), None)
    if related is None or normalize(target) == normalize(related):
        return None
    target_model = model_of(ctx, target)
    if target_model is None:
        return None
    target_fks = [field for field in target_model.get("fields") or []
                  if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict)]
    if any(normalize(field["foreign_key"].get("target_entity")) == normalize(related)
           for field in target_fks):
        return None  # the normal filter planner handles a direct FK
    for field in target_fks:
        middle = field["foreign_key"].get("target_entity")
        middle_model = model_of(ctx, middle)
        if middle_model is None:
            continue
        middle_related = next(
            (item["name"] for item in middle_model.get("fields") or []
             if isinstance(item, dict) and isinstance(item.get("foreign_key"), dict)
             and normalize(item["foreign_key"].get("target_entity")) == normalize(related)),
            None)
        if middle_related is None:
            continue
        target_repo = next((item for item in ctx["repositories"]
                            if normalize(item.get("entity")) == normalize(target)), None)
        middle_repo = next((item for item in ctx["repositories"]
                            if normalize(item.get("entity")) == normalize(middle)), None)
        if target_repo is None or middle_repo is None:
            continue
        t_cls = target_repo.get("interface_name") or f"{target}Repository"
        m_cls = middle_repo.get("interface_name") or f"{middle}Repository"
        t_read = next((item["name"] for item in target_repo.get("methods") or []
                       if isinstance(item, dict) and normalize(item.get("name") or "") == "readall"), None)
        m_read = next((item["name"] for item in middle_repo.get("methods") or []
                       if isinstance(item, dict) and normalize(item.get("name") or "") == "readall"), None)
        if not t_read or not m_read:
            continue
        param = codegen.sanitize(raw, "param")
        return [
            f"middle = [row for row in self._repos[{m_cls!r}].{codegen.sanitize(m_read, 'method')}() if row.{codegen.sanitize(middle_related, 'attr')} == {param}]",
            "middle_ids = {row." + codegen.sanitize(primary_key_of(ctx, middle), 'attr') + " for row in middle}",
            f"return [row for row in self._repos[{t_cls!r}].{codegen.sanitize(t_read, 'method')}() if row.{codegen.sanitize(field['name'], 'attr')} in middle_ids]",
        ]
    return None




def _param_for_entity(raw_params, entity):
    """The parameter whose tokens name the entity, when exactly one does."""
    tokens = set(_name_tokens(entity))
    matches = []
    for raw in raw_params:
        if not isinstance(raw, str):
            continue
        overlap = tokens & set(_name_tokens(raw))
        if overlap:
            matches.append((len(overlap), raw))
    if not matches:
        return None
    matches.sort(key=lambda item: -item[0])
    if len(matches) > 1 and matches[1][0] == matches[0][0]:
        return None
    return matches[0][1]


def _service_assign_capacity_body(ctx, service_name, method, params, returns):
    """Assign a source row to a capacity-limited target through a join model.

    The GUI prompt's WineStorageAssignment is a join model with one foreign key
    to each side; the service operation checks the target's capacity and then
    creates the assignment. This is the join-model twin of the FK-move
    `assign_<entity>_to_<target>` body.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("assign") or len(params) != 2:
        return None
    param_names = [normalize(raw) for raw, _ident, _kind in params]
    source = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) and normalize(item) in param_names[0]), None)
    target = next((item for item in ctx.get("entity_names") or []
                   if normalize(item) and normalize(item) in param_names[1]), None)
    if source is None or target is None or source == target:
        return None
    association = None
    for model in ctx.get("models") or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fks = [field for field in model.get("fields") or []
               if isinstance(field, dict)
               and isinstance(field.get("foreign_key"), dict)]
        targets = {normalize(field["foreign_key"].get("target_entity") or "")
                   for field in fks}
        if normalize(source) in targets and normalize(target) in targets:
            association = model
            break
    if association is None:
        return None
    target_model = model_of(ctx, target)
    if target_model is None:
        return None
    capacity = next((field.get("name") for field in target_model.get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    association_repo = next((repo for repo in ctx.get("repositories") or []
                             if normalize(repo.get("entity") or "")
                             == normalize(association["name"])), None)
    if capacity is None or association_repo is None:
        return None
    create = next((method_item for method_item in association_repo.get("methods") or []
                   if isinstance(method_item, dict)
                   and codegen.classify_crud(method_item.get("name") or "") == "create"),
                  None)
    read_all = next((method_item for method_item in association_repo.get("methods") or []
                     if isinstance(method_item, dict)
                     and codegen.classify_crud(method_item.get("name") or "") == "read_all"),
                    None)
    if create is None or read_all is None:
        return None
    target_repo = next((repo for repo in ctx.get("repositories") or []
                        if normalize(repo.get("entity") or "") == normalize(target)),
                       None)
    target_read = next((item.get("name") for item in (target_repo or {}).get("methods") or []
                        if isinstance(item, dict)
                        and codegen.classify_crud(item.get("name") or "") == "read_one"),
                       None)
    if target_repo is None or target_read is None:
        return None
    association_cls = codegen.sanitize(
        association_repo.get("interface_name") or association["name"], "Repository")
    target_cls = codegen.sanitize(
        target_repo.get("interface_name") or target, "Repository")
    target_fk = next((field.get("name") for field in association.get("fields") or []
                      if isinstance(field, dict)
                      and isinstance(field.get("foreign_key"), dict)
                      and normalize(field["foreign_key"].get("target_entity") or "")
                      == normalize(target)), None)
    source_fk = next((field.get("name") for field in association.get("fields") or []
                      if isinstance(field, dict)
                      and isinstance(field.get("foreign_key"), dict)
                      and normalize(field["foreign_key"].get("target_entity") or "")
                      == normalize(source)), None)
    if target_fk is None or source_fk is None:
        return None
    target_ident = params[1][1]
    source_ident = params[0][1]
    read_params = [item.get("name") for item in read_all.get("params") or []
                   if isinstance(item, dict) and item.get("name")]
    list_call = (f"self._repos[{association_cls!r}].{read_all['name']}"
                 f"({codegen.sanitize(read_params[0], 'param')}={target_ident})"
                 if read_params else
                 f"self._repos[{association_cls!r}].{read_all['name']}()")
    error = next((error_item.get("name") for error_item in ctx.get("errors") or []
                  if isinstance(error_item, dict)
                  and ("capacity" in normalize(error_item.get("name") or "")
                       or "overcapacity" in normalize(error_item.get("name") or ""))),
                 "ValueError")
    lines = [
        f"location = self._repos[{target_cls!r}].{target_read}({target_ident})",
        "if location is None:",
        f"    raise errors.{codegen.sanitize(error)}",
        f"used = len({list_call})",
        f"if used >= getattr(location, {codegen.sanitize(capacity, 'attr')!r}, 0):",
        f"    raise errors.{codegen.sanitize(error)}",
        f"self._repos[{association_cls!r}].{create['name']}("
        f"{codegen.sanitize(source_fk, 'kw')}={source_ident}, "
        f"{codegen.sanitize(target_fk, 'kw')}={target_ident})",
        "return True" if normalize(returns) in ("bool", "boolean") else "return None",
    ]
    return lines


def _service_assign_body(ctx, service_name, method, params, returns):
    """A `assign_<entity>_to_<target>` service method that moves a record.

    The GUI prompt's wine-to-storage-location operation is a foreign-key move
    with no domain-specific arithmetic.  The source repository supplies the
    read and update; the target id is the second parameter.  Repository update
    guards (capacity) still run underneath.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("assign"):
        return None
    if len(params) < 2:
        return None
    raw_params = [item[0] if isinstance(item, tuple) else item.get("name")
                  for item in params if item]
    source = target = None
    for raw in raw_params:
        if not isinstance(raw, str):
            continue
        token = normalize(raw[:-3] if raw.endswith("_id") else raw)
        entity = next((item for item in ctx["entity_names"]
                       if normalize(item) == token
                       or token in normalize(item)), None)
        if entity is not None and source is None:
            source = entity
        elif entity is not None and target is None and entity != source:
            target = entity
    if source is None or target is None:
        return None
    source_model = model_of(ctx, source)
    if source_model is None:
        return None
    fk = next((field_name for field_name, field in fields_of(ctx, source)
               if isinstance(field.get("foreign_key"), dict)
               and normalize(field["foreign_key"].get("target_entity"))
               == normalize(target)), None)
    if fk is None:
        return None
    repo = next((item for item in ctx["repositories"]
                 if normalize(item.get("entity")) == normalize(source)), None)
    if repo is None:
        return None
    repo_cls = repo.get("interface_name") or f"{source}Repository"
    read = next((m["name"] for m in repo.get("methods") or []
                 if isinstance(m, dict)
                 and normalize(m.get("name") or "").startswith("readone")), None)
    update = next((m["name"] for m in repo.get("methods") or []
                   if isinstance(m, dict)
                   and normalize(m.get("name") or "") == "update"), None)
    if read is None or update is None:
        return None
    target_repo = next((item for item in ctx["repositories"]
                        if normalize(item.get("entity")) == normalize(target)),
                       None)
    if target_repo is None:
        return None
    target_cls = target_repo.get("interface_name") or f"{target}Repository"
    target_read = next((m["name"] for m in target_repo.get("methods") or []
                        if isinstance(m, dict)
                        and normalize(m.get("name") or "").startswith("readone")),
                       None)
    if target_read is None:
        return None
    source_param = _param_for_entity(raw_params, source)
    target_param = _param_for_entity(raw_params, target)
    if source_param is None or target_param is None:
        return None
    not_found = next((f"errors.{codegen.sanitize(item['name'])}"
                      for item in ctx.get("errors") or []
                      if isinstance(item, dict) and isinstance(item.get("name"), str)
                      and normalize(source) in normalize(item["name"])
                      and "notfound" in normalize(item["name"])), None)
    target_not_found = next((f"errors.{codegen.sanitize(item['name'])}"
                             for item in ctx.get("errors") or []
                             if isinstance(item, dict) and isinstance(item.get("name"), str)
                             and normalize(target) in normalize(item["name"])
                             and "notfound" in normalize(item["name"])), None)
    pk = primary_key_of(ctx, source)
    source_ident = codegen.sanitize(source_param, "param")
    target_ident = codegen.sanitize(target_param, "param")
    lines = [
        f"if {target_ident} is None:",
        f"    raise {target_not_found or 'ValueError'}("
        f"{target_param + ' is required'!r})",
        f"self._repos[{target_cls!r}].{codegen.sanitize(target_read, 'method')}"
        f"({target_ident})",
        f"record = self._repos[{repo_cls!r}].{codegen.sanitize(read, 'method')}"
        f"({source_ident})",
        "if record is None:",
        f"    raise {not_found or 'LookupError'}(f\"{source} not found\")",
        f"record.{codegen.sanitize(fk, 'attr')} = {target_ident}",
        f"self._repos[{repo_cls!r}].{codegen.sanitize(update, 'method')}"
        f"(record.{codegen.sanitize(pk, 'attr')}, "
        f"{codegen.sanitize(fk, 'kw')}={target_ident})",
    ]
    declared = str(method.get("return_type") or "").strip().lower()
    if "bool" in declared:
        lines.append("return True")
    elif "none" not in declared:
        lines.append("return record")
    return lines


def _service_filter_body(fname, declaration, returns, method, repo_cls,
                         read_all, entity, field_names, field_types, params,
                         detail):
    """A service filter over the entity's read-all, with kernel criteria.

    The criteria are the kernel's own field matching (`match_param`),
    resolved at generation time — the body filters exactly as the
    repository would, and a parameter no field satisfies refuses
    (`_Unmappable`) instead of emitting a body that raises when called.
    A date criterion compares the dataclass's date with a CLI string, so
    both sides go through `_filter_value`, the module's ISO normaliser.
    """
    lines = [
        "",
        f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
        f'        """{_docstring(method.get("description"))} '
        f'[composes {repo_cls}.{read_all} over {detail}]"""',
        f"        records = self._repos[{repo_cls!r}].{read_all}()",
        "        criteria = []",
    ]
    date_criteria = False
    for raw, ident, _ in params:
        matched = codegen.match_param(field_names, raw)
        if matched is None:
            raise _Unmappable(raw)
        if _is_date_type(field_types.get(matched[0])):
            date_criteria = True
        lines.append(f"        if {ident} is not None:")
        lines.append(f"            criteria.append(({matched[0]!r}, "
                     f"{matched[1]!r}, {ident}))")
    lines += [
        "        out = []",
        "        for record in records:",
        "            row = record if isinstance(record, dict) else vars(record)",
    ]
    if date_criteria:
        lines += [
            "            if all(_holds(_filter_value(row.get(field)), operator,",
            "                          _filter_value(value))",
            "                   for field, operator, value in criteria):",
        ]
    else:
        lines += [
            "            if all(_holds(row.get(field), operator, value)",
            "                   for field, operator, value in criteria):",
        ]
    lines += [
        "                out.append(record)",
        "        return out",
    ]
    return lines


def _guard_entity_param(ctx, method):
    """The single record the guard acts on: `(raw, ident, entity)`, or None.

    A budget guard wraps one record (add this expense); anything else — no
    record, several records, extra scalar arguments — is update/exclusion
    semantics no template covers, so a stub.
    """
    found = [(p.get("name"), codegen.sanitize(p.get("name"), "param"), ptype)
             for p in method.get("params") or [] if isinstance(p, dict)
             for ptype in [p.get("type")] if codegen.is_entity_type(ptype, ctx["entity_names"])]
    params = [p for p in method.get("params") or [] if isinstance(p, dict)]
    if len(found) != 1 or len(params) != 1:
        return None
    return found[0]


def _mechanical_creates(ctx, entity):
    """`[(repo_cls, method)]` crud:create methods for one entity, in order."""
    out = []
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, _ = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]),
                ctx["entity_names"])
            if strategy == "crud:create":
                out.append((cls, method))
    return out


def _usable_aggregates(ctx, entity):
    """`[(repo_cls, method)]` slot-answered aggregates over one entity."""
    out = []
    for repo in ctx["repositories"]:
        if repo.get("entity") != entity:
            continue
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            pattern, slots = _slot_pattern(ctx, holder, method)
            if pattern is not None and pattern.startswith("AGGREGATE") \
                    and _slots_usable(pattern, slots, method, True):
                out.append((cls, method))
    return out


def _aggregate_feed(ctx, entity, date_field, method):
    """How an aggregate's parameters are fed, or None when one cannot be.

    An fk parameter takes the same-named entity field; `month`/`year` take
    the date field's `YYYY-MM` prefix; `start`/`end` take that month's
    bounds. Anything else is unfeedable — the aggregate answers a different
    question than the guard asks. Kinds: `field`, `month`, `start`, `end`.
    """
    feed = {}
    for param in method.get("params") or []:
        if not isinstance(param, dict) or not param.get("name"):
            return None
        raw = param["name"]
        if any(normalize(raw) == normalize(name)
               for name, _ in fields_of(ctx, entity)):
            feed[raw] = ("field", next(
                name for name, _ in fields_of(ctx, entity)
                if normalize(name) == normalize(raw)))
        elif normalize(raw) in ("month", "year"):
            feed[raw] = ("month",)
        else:
            tokens = codegen.canon_tokens(raw)
            if tokens[:1] == ["start"]:
                feed[raw] = ("start",)
            elif tokens[:1] == ["end"]:
                feed[raw] = ("end",)
            else:
                return None
    return feed


def _service_guard_plan(ctx, service_name, method, slots):
    """A resolved budget-guard composition, or None.

    Every reference answers from the recorded slots and is re-verified
    here — a renamed method, a dropped aggregate, a hand-written record —
    so a stale answer degrades to a stub at generation time, never to a
    body wired to the wrong call.
    """
    entry = _match_entry(ctx, service_name, method.get("name"))
    pattern = None
    if isinstance(entry, dict):
        kind, payload = tie_rules.effective_directive(entry)
        if kind == "pattern" and payload == "BUDGET_OVERFLOW_GUARD":
            pattern = payload
    if pattern is None:
        return None
    if not _complete_slots(pattern, slots, False):
        return None
    acted = _guard_entity_param(ctx, method)
    if acted is None:
        return None
    _, entity_ident, entity = acted
    entity_name = next((n for n in ctx["entity_names"]
                        if codegen.is_entity_type(entity, [n])), None)
    if entity_name is None:
        return None
    creates = {m["name"]: (c, m) for c, m in _mechanical_creates(ctx, entity_name)}
    if slots.get("create_method") not in creates:
        return None
    create_cls, create_method = creates[slots["create_method"]]
    aggregates = {}
    for agg_cls, agg_method in _usable_aggregates(ctx, entity_name):
        feed = _aggregate_feed(ctx, entity_name, slots.get("date_field"),
                               agg_method)
        if feed is not None:
            aggregates[agg_method["name"]] = (agg_cls, agg_method, feed)
    if slots.get("aggregate_method") not in aggregates:
        return None
    agg_cls, agg_method, feed = aggregates[slots["aggregate_method"]]
    budget = _resolve_budget_read(ctx, entity_name, slots.get("budget_method"),
                                  slots.get("date_field"))
    if budget is None:
        return None
    budget_cls, budget_method, budget_entity, budget_feed, budget_kind = budget
    limit_field = slots.get("limit_field")
    if not any(name == limit_field or normalize(name) == normalize(limit_field)
               for name, _ in fields_of(ctx, budget_entity)):
        return None
    errors = {e["name"] for e in ctx["errors"]
              if isinstance(e, dict) and e.get("name")}
    if slots.get("error") not in errors:
        return None
    budget_errors = []
    for candidate in (method_error(ctx, budget_method, budget_entity),
                      "LookupError"):
        if candidate not in budget_errors:
            budget_errors.append(candidate)
    amount_field = slots.get("amount_field")
    if not any(name == amount_field or normalize(name) == normalize(amount_field)
               for name, _ in fields_of(ctx, entity_name)):
        return None
    date_field = slots.get("date_field")
    if not any(name == date_field or normalize(name) == normalize(date_field)
               for name, _ in fields_of(ctx, entity_name)):
        return None
    return {
        "entity": entity_name, "entity_ident": entity_ident,
        "create_cls": create_cls, "create_method": create_method,
        "agg_cls": agg_cls, "agg_method": agg_method, "feed": feed,
        "budget_cls": budget_cls, "budget_method": budget_method,
        "budget_entity": budget_entity, "budget_feed": budget_feed,
        "budget_kind": budget_kind, "budget_errors": budget_errors,
        "amount_field": amount_field, "date_field": date_field,
        "limit_field": limit_field, "error": slots["error"],
    }


def _feed_scopes(feed, ctx, entity_name):
    """True when a budget feed constrains more than identity.

    A feed matching only the guarded entity's primary key
    (`read_budget_by_id` fed `expense.id`) looks up one arbitrary record
    by a cross-entity id collision — scoped in form, unscoped in fact.
    At least one feed entry must name a non-key field.
    """
    key_names = {normalize(name) for name, field in fields_of(ctx, entity_name)
                 if isinstance(field, dict) and field.get("primary_key")}
    for kind, field in feed.values():
        if kind == "field" and normalize(field) not in key_names:
            return True
        if kind in ("month", "start", "end"):
            return True
    return False


def _resolve_budget_read(ctx, entity_name, method_name, date_field):
    """`(cls, method, budget_entity, feed, kind)` for a recorded budget read.

    The read returns one budget record (`kind="one"`) or a list to pick
    from (`kind="many"`); a missing record means no limit either way. Its
    parameters must all feed from the guarded entity (same name, or the
    month from the date field), and at least one must — an unscoped read
    cannot serve a scoped guard. The read itself must be mechanical
    (crud or usable slots): the guard refuses to build on a refusal.
    """
    for repo in ctx["repositories"]:
        holder = repo.get("interface_name") or repo.get("entity")
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or method.get("name") != method_name:
                continue
            returns = (method.get("return_type") or "")
            words = {normalize(token) for token in
                     re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
            budget_entity = next(
                (n for n in ctx["entity_names"]
                 if isinstance(n, str) and normalize(n) in words
                 and normalize(n) not in ("dict", "optional", "none")),
                None)
            if budget_entity is None:
                return None
            strategy, _ = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]),
                ctx["entity_names"])
            mechanical = strategy.startswith("crud:")
            if not mechanical:
                pattern, slots = _slot_pattern(ctx, holder, method)
                mechanical = pattern is not None and _slots_usable(
                    pattern, slots, method, True)
            if not mechanical:
                return None
            feed = _aggregate_feed(ctx, entity_name, date_field, method)
            if not feed:
                return None
            if not _feed_scopes(feed, ctx, entity_name):
                return None
            kind = "many" if "list" in words else "one"
            return (codegen.sanitize(holder, "Repository"), method,
                    budget_entity, feed, kind)
    return None


def _service_guard_body(fname, declaration, returns, method, plan, detail):
    """Check-then-act: scope the month, total it, compare the limit, create."""
    entity_ident = plan["entity_ident"]

    def call_args(feed, params):
        """One call-site expression per parameter, in signature order."""
        args = []
        for param in params:
            if not isinstance(param, dict):
                continue
            kind = feed.get(param.get("name"), (None,))[0]
            if kind == "field":
                args.append(f"record.get({feed[param['name']][1]!r})")
            elif kind == "month":
                args.append("month")
            elif kind == "start":
                args.append("month_start")
            elif kind == "end":
                args.append("month_end")
            else:
                return None
        return args

    agg = plan["agg_method"]
    agg_args = call_args(plan["feed"],
                         [p for p in agg.get("params") or [] if isinstance(p, dict)])
    budget = plan["budget_method"]
    budget_args = call_args(
        plan["budget_feed"],
        [p for p in budget.get("params") or [] if isinstance(p, dict)])
    if agg_args is None or budget_args is None:
        return None
    create = plan["create_method"]
    needs_bounds = any(kind in ("start", "end")
                       for kind, *_ in list(plan["feed"].values())
                       + list(plan["budget_feed"].values()))
    lines = [
        "",
        f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
        f'        """{_docstring(method.get("description"))} '
        f'[budget guard over {plan["agg_cls"]}.{agg["name"]}]"""',
        f"        record = {entity_ident} if isinstance({entity_ident}, dict) "
        f"else vars({entity_ident})",
        f"        month = str(record.get({plan['date_field']!r}) or '')[:7]",
        f"        if not month:",
        f"            raise ValueError("
        f"f\"budget guard needs {plan['date_field']}: without it the expense "
        f"cannot be scoped to a month\")",
    ]
    if needs_bounds:
        lines += [
            "        year, mon = [int(part) for part in month.split('-')]",
            "        month_start = f\"{year:04d}-{mon:02d}-01\"",
            "        month_end = f\"{year:04d}-{mon:02d}-{calendar.monthrange(year, mon)[1]:02d}\"",
        ]
    lines += [
        f"        current = self._repos[{plan['agg_cls']!r}]."
        f"{codegen.sanitize(agg['name'], 'method')}({', '.join(agg_args)})",
    ]
    budget_call = (
        f"self._repos[{plan['budget_cls']!r}]."
        f"{codegen.sanitize(budget['name'], 'method')}({', '.join(budget_args)})"
    )
    if plan["budget_kind"] == "many":
        lines += [
            f"        rows = {budget_call}",
            f"        if len(rows) > 1:",
            f"            raise ValueError("
            f"f\"several budgets match this scope\")",
            f"        budget = rows[0] if rows else None",
        ]
    else:
        caught = ", ".join(plan["budget_errors"])
        lines += [
            f"        try:",
            f"            budget = {budget_call}",
            f"        except ({caught}):",
            f"            budget = None  # no budget record: no limit to exceed",
        ]
    lines += [
        f"        if budget is not None:",
        f"            limit = budget.get({plan['limit_field']!r}) "
        f"if isinstance(budget, dict) else getattr(budget, {plan['limit_field']!r}, None)",
        f"            new_amount = record.get({plan['amount_field']!r}) or 0",
        f"            if limit is not None and current + new_amount > limit:",
        f"                raise errors.{codegen.sanitize(plan['error'])}("
        f"f\"exceeds budget limit of {{limit}}\")",
        f"        return self._repos[{plan['create_cls']!r}]."
        f"{codegen.sanitize(create['name'], 'method')}({entity_ident})",
    ]
    return lines


# --------------------------------------------------------------------------
# slotted patterns (human-answered slots -> mechanical bodies)
# --------------------------------------------------------------------------

# Required slots per pattern, from the kernel catalogues. COUNT needs no
# target (it counts rows); everything else does. BUDGET differs by role: a
# repository check reads the limit and compares, while a service guard also
# names the create to run, the aggregate for the current total, the budget
# read, and the error to raise.






def _criterion_values(ctx, entity, field_name):
    """Literal candidates for an equality criterion on a model field, or [].

    Boolean fields read True/False; a string field must carry a documented
    value set — a status word with no vocabulary would be invented, not
    read. Fields of any other type offer nothing.
    """
    model = model_of(ctx, entity)
    if model is None or not isinstance(field_name, str) or not field_name:
        return []
    for field in model.get("fields") or []:
        if not isinstance(field, dict):
            continue
        if normalize(field.get("name") or "") != normalize(field_name):
            continue
        ftype = str(field.get("type") or "").strip().lower()
        if ftype in ("boolean", "bool"):
            return ["True", "False"]
        if ftype in ("str", "string", "text"):
            # Invariants write both `must be one of ['a', 'b']` and the
            # bracket-less `must be one of 'a', 'b'`; the review needs the
            # value set either way.  The bracket-only reader missed the
            # library's `Loan.status` vocabulary and left `find_active_loans`
            # unasked.
            return _field_vocabulary(ctx, entity, field.get("name") or field_name)
        return []
    return []





























def _option_plans(options, stats):
    """Emitted `{flags, dest, type, ...}` per declared option.

    One planning pass so the parser lines and the binding choices read the
    same skips: help/version are argparse's, a repeated dest registers once,
    a flag string taken twice on one parser keeps its free strings or is
    skipped with none left — reported either way, since one flag goes
    unreachable.
    """
    plans = []
    seen = set()
    taken = {"-h", "--help"}
    for option in options or []:
        if not isinstance(option, dict):
            continue
        raw = (option.get("name") or option.get("short") or "").strip()
        if not raw.startswith("-"):
            raw = "--" + raw if raw else ""
        # A multi-character single-dash token is a long option written with
        # the wrong arity (`-title`), not a short flag. Emit the standard
        # spelling the requirements use (`--title`); a true short flag such
        # as `-t` is left alone.
        if raw.startswith("-") and not raw.startswith("--") \
                and len(raw) > 2:
            raw = "--" + raw[1:]
        if not raw:
            continue
        if raw.lstrip("-").lower() in ("help", "version"):
            stats.setdefault("skipped_options", []).append(raw)
            continue
        dest = codegen.sanitize(raw.lstrip("-").replace("-", "_"), "opt")
        if dest in seen:
            continue
        seen.add(dest)
        flags = [raw]
        short = (option.get("short") or "").strip()
        if short and short != raw:
            flags.append(short)
        flags = [f for f in flags if f not in taken]
        if not flags:
            stats.setdefault("skipped_options", []).append(f"{raw} (all flag strings taken)")
            continue
        taken.update(flags)
        plans.append({"flags": flags, "dest": dest,
                      "otype": (option.get("type") or "str").strip().lower(),
                      "required": bool(option.get("required")),
                      "default": option.get("default")})
    return plans


def _render_plan(indent, parser_var, plan):
    """The `add_argument` line for one planned option."""
    parts = [f"{flag!r}" for flag in plan["flags"]]
    otype = plan["otype"]
    if otype == "bool":
        parts.append("action='store_true'" if not plan["default"] else "action='store_false'")
        if plan["default"]:
            parts.append("default=True")
    elif otype == "list":
        parts.append("nargs='*'")
        if plan["default"] is not None:
            parts.append(f"default={plan['default']!r}")
    else:
        parts.append(f"type={ {'str': 'str', 'int': 'int', 'float': 'float'}.get(otype, 'str')}")
        parts.append(f"required={plan['required']!r}")
        if plan["default"] is not None:
            parts.append(f"default={plan['default']!r}")
    parts.append(f"dest={plan['dest']!r}")
    return f"{indent}{parser_var}.add_argument({', '.join(parts)})"


def _emit_options(indent, parser_var, options, stats, destinations=None):
    """`add_argument` lines; emitted `(dest, flag, kind)` pairs are collected
    into `destinations` for the binding choices and dead-option check."""
    lines = []
    for plan in _option_plans(options, stats):
        lines.append(_render_plan(indent, parser_var, plan))
        if destinations is not None:
            destinations.append(
                (plan["dest"], plan["flags"][0],
                 "truthy" if plan["otype"] == "bool" else "value"))
    return lines


def _service_method(ctx, service_ref, method_name):
    """The documented method object for a service/repo reference, or None."""
    wanted = normalize(service_ref or "")
    for repo in ctx["repositories"]:
        names = {normalize(repo.get("interface_name") or ""),
                 normalize(repo.get("entity") or "")}
        if wanted not in names:
            continue
        for method in repo.get("methods") or []:
            if isinstance(method, dict) and method.get("name") == method_name:
                return method
    for service in ctx["services"]:
        if normalize(service.get("service_name") or "") != wanted:
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict) and method.get("name") == method_name:
                return method
    return None


def _return_shape(ctx, returns):
    """`collection`, `entity` or `scalar` — how a method's result displays."""
    if not isinstance(returns, str):
        return "scalar"
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" in words:
        return "collection"
    names = {normalize(name) for name in ctx["entity_names"]
             if isinstance(name, str)}
    return "entity" if words & names else "scalar"


def _alternate_actions(ctx, base_action, dests, actions):
    """Adapter actions this leaf's flags feed end-to-end, sorted.

    Only a leaf whose bound method takes no arguments can be refined by its
    flags — `budget list` reading everything becomes the category-month
    read when both flags are passed. A method that already takes arguments
    (`remove_product(id)`, `get_product(id)`) is not an unfiltered fallback,
    and its flags must never redirect it to a different action.

    An alternate counts only when every declared field binds to one of the
    leaf's own flags AND the same names are actual parameters of the
    action's target method, whose result still displays like a list. The
    parameter check is what refuses a mis-targeted document: the action
    `list_books_by_author` points at the availability filter with an
    `author_id` field, and no wiring may paper over that contradiction.
    """
    base = actions.get(base_action) or {}
    service = base.get("target_service")
    base_method = _service_method(ctx, service, base.get("target_method"))
    if base_method is None or base_method.get("params"):
        return []
    alternates = []
    for name in sorted(actions):
        spec = actions.get(name)
        if not isinstance(spec, dict) or name == base_action:
            continue
        if spec.get("target_service") != service:
            continue
        fields = [f for f in spec.get("input_fields") or []
                  if isinstance(f, dict) and f.get("field_name")]
        if not fields:
            continue
        method = _service_method(ctx, service, spec.get("target_method"))
        if method is None:
            continue
        params = {p.get("name") for p in method.get("params") or []
                  if isinstance(p, dict) and isinstance(p.get("name"), str)}
        if not all(f["field_name"] in params for f in fields):
            continue
        if _return_shape(ctx, method.get("return_type")) not in ("collection",
                                                                 "entity"):
            continue
        bindings = []
        used = set()
        ok = True
        for field in fields:
            source = field.get("flag") or field["field_name"]
            dest = codegen.bind_field(dests, source)
            if dest is None or dest in used:
                ok = False
                break
            used.add(dest)
            bindings.append((field["field_name"], dest))
        if not ok:
            continue
        alternates.append((name, bindings))
    return alternates


def _route_field(record, method):
    """The adapter field that carries a routed flag into the method.

    A parameterless route has none (the flag is a switch). A value route
    names the method's single parameter and the transform its CLI type
    needs; the record was checked against the signature by the review.
    """
    target = record.get("target_param")
    if not isinstance(target, str) or not target:
        return None
    params = [p for p in (method or {}).get("params") or []
              if isinstance(p, dict)]
    if len(params) != 1:
        return None
    if normalize(params[0].get("name") or "") != normalize(target):
        return None
    return {"field_name": params[0].get("name"), "target_param": target,
            "transform": record.get("transform") or "DIRECT",
            "required": True}


def _route_action_key(actions, service, method, field=None, dest=None):
    """An action key for a recorded route, synthesized when none exists.

    A parameterless routed method usually has no adapter action (that is why
    the flag is stranded); the virtual entry calls it with no arguments. A
    value route always gets its own action: reusing an adapter that maps the
    same method to different flags would send the value to the wrong dest.
    """
    if field is None:
        for name, spec in actions.items():
            if (isinstance(spec, dict)
                    and spec.get("target_service") == service
                    and spec.get("target_method") == method
                    and not (spec.get("input_fields") or [])):
                return name
        key = codegen.sanitize(method, "route")
        while key in actions:
            key += "_route"
        actions[key] = {"action_name": key, "target_service": service,
                        "target_method": method, "input_fields": []}
        return key
    key = codegen.sanitize(f"{method}_{dest or field['field_name']}", "route")
    while key in actions:
        key += "_route"
    actions[key] = {"action_name": key, "target_service": service,
                    "target_method": method, "input_fields": [field]}
    return key


def _leaf_choices(ctx, where, destinations, base_bound, actions, usage):
    """`[(action, score, need)]`: routes, mechanical alternates, fallback.

    `need` items are `(dest, kind, flag)` — `kind` `truthy` for boolean
    selectors, `value` for valued flags. The recorded routes come first
    (explicit human decisions), then alternates (document-derived), and
    the bound action last with an empty need, so dispatch always has a
    fallback and flags win over it whenever they are passed.
    """
    command, subcommand = where
    base_action, base_score = base_bound
    flag_of = {dest: flag for dest, flag, _kind in destinations}
    kind_of = {dest: kind for dest, _flag, kind in destinations}
    choices = []
    for record in ctx.get("routes") or []:
        if (record.get("command"), record.get("subcommand")) != where:
            continue
        flag = record.get("flag")
        if flag not in flag_of:
            continue
        service = record.get("service")
        method = record.get("method")
        method_spec = _service_method(ctx, service, method)
        if method_spec is None:
            continue
        field = _route_field(record, method_spec)
        if record.get("target_param") and field is None:
            continue
        if field is not None and kind_of[flag] != "value":
            # The component was not retyped: a boolean switch cannot carry
            # an author_id. Refuse rather than call the method with True.
            continue
        key = _route_action_key(actions, service, method, field, flag)
        if field is not None:
            usage.setdefault(key, []).append((field["field_name"], flag))
        choices.append((key, base_score,
                        ((flag, kind_of[flag], flag_of[flag]),)))
    used = [dest for dest, _flag, _kind in destinations]
    for name, bindings in _alternate_actions(ctx, base_action, used, actions):
        usage.setdefault(name, []).extend(bindings)
        need = tuple((dest, kind_of[dest], flag_of[dest])
                     for _field, dest in bindings)
        choices.append((name, base_score, need))
    choices.append((base_action, base_score, ()))
    return choices


def _report_dead_options(where, dead, stats):
    """Declared options no choice reads: parsed, then ignored.

    `member list -active-only` printed every member — the flag parsed and
    did nothing, which is worse than refusing. The surface is the
    documents'; removing or wiring the flag is a human decision, so it is
    reported here, never silently dropped and never guessed at.
    """
    for _dest, flag, _kind in dead:
        stats.setdefault("dead_options", []).append(
            f"{where}: {flag} — no adapter field reads it")


def _leaf_scan(ctx, bindings, stats):
    """Plan every leaf once: flags, choices, and flags no choice reads.

    Shared by the emitter and the route review (`review_surface.py`): the
    same numbers decide what the CLI dispatches to and what the review asks
    about. Returns `(leaves, actions, argv, targets, assembled)`; each leaf
    carries `plans`, `destinations`, `choices` and `dead`.
    """
    actions = {a["action_name"]: a for a in ctx["adapters"]}
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    argv = codegen.action_argv(ctx["adapters"], bindings, invocation)
    targets = codegen.action_targets(ctx["adapters"], ctx["services"],
                                     ctx["repositories"], ctx["entity_names"])
    assembled = {}
    for name, adapter in actions.items():
        assembled[name] = [
            f["field_name"] for f in adapter.get("input_fields") or []
            if isinstance(f, dict) and f.get("field_name")
            and codegen.is_assembly_field(adapter, f["field_name"],
                                          targets.get(name, {}))]
    # The choices phase: plan every leaf's flags once, work out what each
    # leaf may dispatch to, and only then let the emitter write the file in
    # its final order.
    leaves = []
    usage = {}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        subs = [s for s in (command.get("subcommands") or [])
                if isinstance(s, dict) and s.get("name")]
        if not subs:
            leaf_names = [None]
        else:
            # A recognized action group may also expose its own leaf (for
            # example `return --loan-id`) beside nested commands. The binding
            # phase adds that parent key only when the group has an action.
            leaf_names = ([None] if bindings.get((cname, None)) is not None else [])
            leaf_names.extend(s["name"] for s in subs)
        for sname in leaf_names:
            plans = _option_plans(codegen.leaf_options(invocation, cname, sname),
                                  stats)
            destinations = [(plan["dest"], plan["flags"][0],
                             "truthy" if plan["otype"] == "bool" else "value")
                            for plan in plans]
            bound = bindings.get((cname, sname))
            choices = None
            consumed = set()
            if bound:
                choices = _leaf_choices(ctx, (cname, sname), destinations,
                                        bound, actions, usage)
                for _action, _score, need in choices:
                    consumed.update(dest for dest, _kind, _flag in need)
                base_action = bound[0]
                for field in (actions.get(base_action) or {}).get("input_fields") or []:
                    if not isinstance(field, dict) or not field.get("field_name"):
                        continue
                    if field["field_name"] in assembled.get(base_action, []):
                        continue
                    dest = argv.get(base_action, {}).get(field["field_name"])
                    if dest:
                        consumed.add(dest)
            leaves.append({"command": cname, "subcommand": sname,
                           "plans": plans, "destinations": destinations,
                           "choices": choices,
                           "dead": [item for item in destinations
                                    if item[0] not in consumed] if bound else []})
    # Alternate choices read flags through argv: fill in their field→dest
    # mapping from the leaves that select them (the action itself was never
    # bound, so action_argv could not know these).
    for action, pairs in usage.items():
        entry = argv.setdefault(action, {})
        for field, dest in pairs:
            if entry.get(field) is None:
                entry[field] = dest
    # Routes may have synthesized actions after the first target pass.
    targets = codegen.action_targets(list(actions.values()), ctx["services"],
                                     ctx["repositories"], ctx["entity_names"])
    return leaves, actions, argv, targets, assembled


def _click_commands(invocation, leaves):
    """A declarative command tree for the click backend.

    Keeping the tree as data makes the generated module small: one generic
    `_make_command` turns plans into `click.Option`s, and click owns parsing,
    help, typing and exit codes.
    """
    leaf_index = {(leaf["command"], leaf["subcommand"]): leaf
                  for leaf in leaves}
    tree = {}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        subs = [sub for sub in (command.get("subcommands") or [])
                if isinstance(sub, dict) and sub.get("name")]
        if not subs:
            leaf = leaf_index.get((cname, None)) or {}
            tree[cname] = {"binding": (cname, None),
                           "plans": leaf.get("plans") or []}
            continue
        children = {}
        for sub in subs:
            sname = sub["name"]
            leaf = leaf_index.get((cname, sname)) or {}
            node = {"binding": (cname, sname), "plans": leaf.get("plans") or []}
            words = sname.split()
            if len(words) <= 1:
                children[sname] = node
                continue
            # A path (`category add`) becomes nested groups: `category` holds
            # `add`. The binding keeps the whole path, so dispatch still finds
            # the leaf by (command, path).
            holder = children
            for word in words[:-1]:
                holder = holder.setdefault(word, {}).setdefault("subcommands", {})
            holder.setdefault(words[-1], {}).update(node)
        group = {"subcommands": children}
        parent = leaf_index.get((cname, None))
        if parent is not None:
            group["binding"] = (cname, None)
            group["plans"] = parent.get("plans") or []
        tree[cname] = group
    return tree


def _click_cli_tail(leaves, invocation, stats):
    """The click-specific half of `cli.py`; shares ADAPTERS/BINDINGS/helpers."""
    commands = _click_commands(invocation, leaves)
    lines = ["", "",
             "COMMANDS = " + pprint.pformat(commands, width=110,
                                             sort_dicts=False),
             "",
             "",
             "def _make_option(plan):",
             "    attrs = {}",
             "    otype = plan.get('otype')",
             "    if otype == 'bool':",
             "        attrs['is_flag'] = True",
             "        attrs['default'] = bool(plan.get('default'))",
             "    elif otype == 'list':",
             "        attrs['multiple'] = True",
             "        attrs['type'] = str",
             "    else:",
             "        attrs['type'] = {'str': str, 'int': int,",
             "                         'float': float}.get(otype, str)",
             "        attrs['required'] = bool(plan.get('required'))",
             "        if plan.get('default') is not None:",
             "            attrs['default'] = plan['default']",
             "    return click.Option(list(plan['flags']) + [plan['dest']], **attrs)",
             "",
             "",
             "def _make_command(name, spec):",
             "    if 'subcommands' in spec:",
             "        params = [_make_option(dict(plan, required=False))",
             "                  for plan in spec.get('plans', [])]",
             "        callback = None",
             "        if 'binding' in spec:",
             "            def callback(ctx, **kwargs):",
             "                if ctx.invoked_subcommand is None:",
             "                    return _dispatch(spec['binding'], kwargs, ctx.obj)",
             "            callback = click.pass_context(callback)",
             "        group = click.Group(name, params=params, callback=callback,",
             "                            invoke_without_command=('binding' in spec))",
             "        for child_name, child in spec['subcommands'].items():",
             "            group.add_command(_make_command(child_name, child))",
             "        return group",
             "    def callback(deps, **kwargs):",
             "        return _dispatch(spec['binding'], kwargs, deps)",
             "    params = [_make_option(plan) for plan in spec.get('plans', [])]",
             "    return click.Command(name, params=params,",
             "                         callback=click.pass_obj(callback))",
             "",
             "",
             "def _call(bound, values, deps):",
             "    action = bound[0]",
             "    spec = ADAPTERS[action]",
             "    service = deps['services'][_sanitize(spec['service'])]",
             "    method = getattr(service, _sanitize(spec['method']))",
             "    present = {_normalize(k): v for k, v in values.items()}",
             "    argv = spec.get('argv', {})",
             "    targets = spec.get('targets', {})",
             "    assembled = set(spec.get('assembled', []))",
             "    grouped = {}",
             "    for field_name, (target_param, kind, required) in spec['fields']:",
             "        if field_name in assembled:",
             "            continue  # built from its sibling fields, not from argv",
             "        dest = argv.get(field_name)",
             "        given = present.get(_normalize(dest)) if dest is not None else None",
             "        # An absent no-value flag parses as False: it was not given, so the",
             "        # method's own default applies (`member list` without --active-only",
             "        # lists everyone, not the inactive).",
             "        if given is None or given is False:",
             "            if required and given is None:",
             "                raise ValueError(f\"missing required field {field_name!r} for {action!r}\")",
             "            if given is None and spec.get('creates') and str(field_name).endswith('date') and str(field_name) not in ('due_date', 'return_date', 'start_date', 'end_date', 'birth_date'):",
             "                given = datetime.date.today()",
             "            else:",
             "                continue",
             "        value = _transform(kind, given, field_name)",
             "        if targets.get(target_param) and targets[target_param].startswith('__mapping__:'):",
             "            grouped.setdefault(target_param, {})[field_name] = value",
             "        elif targets.get(target_param) is not None:",
             "            grouped.setdefault(target_param, {})[field_name] = value",
             "        else:",
             "            grouped[target_param] = value",
             "    call_kwargs = {}",
             "    for target_param, value in grouped.items():",
             "        model_name = targets.get(target_param)",
             "        if model_name and model_name.startswith('__mapping__:'):",
             "            call_kwargs[_sanitize(target_param)] = value",
             "        elif model_name is not None and isinstance(value, dict):",
             "            call_kwargs[_sanitize(target_param)] = getattr(models, model_name)(**value)",
             "        else:",
             "            call_kwargs[_sanitize(target_param)] = value",
             "    return method(**call_kwargs)",
             "",
             "",
             "def _sanitize(text):",
             '    cleaned = "".join(c if c.isalnum() or c == "_" else "_" for c in str(text))',
             '    cleaned = cleaned.strip("_") or "opt"',
             '    return "_" + cleaned if cleaned[:1].isdigit() else cleaned',
             "",
             "",
             "def build_cli(db_path=None):",
             "    store = Store(db_path, SCHEMA)",
             "    repos = {cls_name: getattr(repositories, cls_name)(store) for cls_name in REPOSITORIES}",
             "    hired = {cls_name: getattr(services, cls_name)(repos) for cls_name in SERVICES}",
             "    entities = {_normalize(name): getattr(models, name) for name in MODELS}",
             "    return {'store': store, 'repos': repos,",
             "            'services': {**repos, **hired},",
             "            'entities': entities}",
             "",
             "",
             "def _dispatch(binding, values, deps):",
             "    \"\"\"Run one click command against shared dependencies.\"\"\"",
             "    bound = BINDINGS.get(tuple(binding))",
             "    if bound is None:",
             "        raise click.ClickException(",
             "            f\"no adapter bound for {' '.join(binding)} — not implemented\")",
             "    choice, present = _choose(bound, values)",
             "    trouble = _incomplete(choice, bound, present)",
             "    if trouble:",
             "        raise click.ClickException(",
             "            f\"{' '.join(binding)}: {trouble}\")",
             "    try:",
             "        _show(_call(choice, values, deps))",
             "    except click.ClickException:",
             "        raise",
             "    except Exception as error:",
             "        raise click.ClickException(_error_text(error)) from error",
             "    return 0",
             "",
             "",
             "@click.group(" + repr(stats["prog"]) + ")",
             "@click.option('--db', default=None,",
             "              help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))",
             "@click.pass_context",
             "def cli(ctx, db):",
             "    deps = build_cli(db or DEFAULT_DB)",
             "    ctx.obj = deps",
             "    ctx.call_on_close(lambda: deps['store'].close())",
             "",
             "",
             "for _name, _spec in COMMANDS.items():",
             "    cli.add_command(_make_command(_name, _spec))",
             "",
             "",
             "def main(argv=None):",
             "    try:",
             "        cli.main(args=argv, prog_name=" + repr(stats["prog"]) + ",",
             "                 standalone_mode=False)",
             "    except click.exceptions.Exit as error:",
             "        return error.exit_code",
             "    except click.ClickException as error:",
             "        error.show()",
             "        return error.exit_code",
             "    except click.Abort:",
             "        click.echo('Aborted!', err=True)",
             "        return 1",
             "    return 0",
             "",
             "",
             'if __name__ == "__main__":',
             "    sys.exit(main())",
             ""]
    return lines


def emit_cli(ctx, bindings, stats):
    """A CLI in the declared backend: every verb parses; bound verbs dispatch.

    A leaf may bind several choices: recorded routes (a flag selecting a
    method the documents never linked it to), mechanical alternates (an
    adapter action every one of whose fields the leaf's flags supply, and
    whose own target method agrees with those field names), then the plain
    bound action as the fallback. The first choice whose flags are all
    passed wins; flags that select nothing are reported, not ignored.
    """
    technology = ((ctx.get("components") or {}).get("facade") or {}).get("technology")
    click_backend = str(technology or "").strip().lower() == "click"
    repo_classes = [codegen.sanitize(r.get("interface_name") or r.get("entity"), "Repository")
                    for r in ctx["repositories"]]
    port_names = {normalize(r.get("interface_name") or "") for r in ctx["repositories"]}
    service_classes = [codegen.sanitize(s["service_name"], "Service")
                       for s in ctx["services"]
                       if normalize(s["service_name"]) not in port_names
                       and not normalize(s["service_name"]).endswith("repository")]
    model_names = [codegen.sanitize(m["name"], "Model") for m in ctx["models"]]
    leaves, actions, argv, targets, assembled = _leaf_scan(ctx, bindings, stats)
    for leaf in leaves:
        where = (leaf["command"] if leaf["subcommand"] is None
                 else f"{leaf['command']} {leaf['subcommand']}")
        _report_dead_options(where, leaf["dead"], stats)
        for action, _score, need in leaf["choices"] or []:
            if not need:
                continue
            stats.setdefault("choice_routes", []).append(
                f"{where}: "
                f"{' '.join(flag for _dest, _kind, flag in need)} -> {action}")
    lines = ['"""Command line. Every declared verb parses; bound verbs dispatch to',
             "their adapter's service method, unbound ones fail with the reason.",
             "",
             "Transforms follow the adapter document: DIRECT passes through, ISO_DATE",
             "validates ISO format, DECIMAL_TO_CENTS converts money to integer cents,",
             "CSV_LIST splits on commas, INT_LIST converts a list to integers,",
             "LOOKUP_ID coerces to int (existence is enforced by the repository's",
             "foreign-key check on write, or by the record lookup itself on read),",
             "BOOL_TO_ONE turns a selector such as --available-only into the",
             "minimum count of one.",
             '"""',
             "",
             "import click" if click_backend else "import argparse",
             "import dataclasses",
             "import datetime",
             "import json",
             "import sys",
             "",
             "import models",
             "import errors",
             "from schema import SCHEMA",
             "from store import Store",
             "import repositories",
             "import services",
             "",
             "",
             "MODELS = " + repr(model_names),
             "REPOSITORIES = " + repr(repo_classes),
             "SERVICES = " + repr(service_classes),
             "",
             "",
             "def _transform(kind, value, field):",
             '    if kind == "DIRECT" or value is None:',
             "        return value",
             '    if kind == "ISO_DATE":',
             "        text = str(value)",
             '        if "T" in text or " " in text:',
             "            return datetime.datetime.fromisoformat(text)",
             "        return datetime.date.fromisoformat(text)",
             '    if kind == "DECIMAL_TO_CENTS":',
             "        return int(round(float(value) * 100))",
             '    if kind == "CSV_LIST":',
              "        items = value if isinstance(value, (list, tuple)) else [value]",
              "        split = []",
              "        for part in items:",
              "            split.extend(p.strip() for p in str(part).split(\",\") if p.strip())",
              "        return split",
             '    if kind == "INT_LIST":',
              "        items = value if isinstance(value, (list, tuple)) else [value]",
              "        return [int(item) for item in items]",
             '    if kind == "LOOKUP_ID":',
             "        return int(value)",
             '    if kind == "ENUM_LOOKUP":',
             "        return str(value)",
             '    if kind == "BOOL_TO_ONE":',
             "        return 1 if value else 0",
             '    raise ValueError(f"unknown transform {kind!r} for {field!r}")',
             "",
             "",
             "def _show(result):",
             "    if result is None:",
             "        return",
             "    if isinstance(result, list):",
             "        for item in result:",
             "            _show(item)",
             "        return",
             "    if dataclasses.is_dataclass(result):",
             "        print(json.dumps(dataclasses.asdict(result), default=str))",
             "        return",
             "    if isinstance(result, (dict, tuple)):",
             "        print(json.dumps(result, default=str))",
             "        return",
             "    print(result)",
             "",
             "",
             "ADAPTERS = {"]
    for name in sorted(actions):
        adapter = actions[name]
        lines.append(f"    {name!r}: {{")
        lines.append(f"        'service': {adapter.get('target_service')!r},")
        lines.append(f"        'method': {adapter.get('target_method')!r},")
        lines.append("        'fields': [")
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            lines.append(
                f"            ({field.get('field_name')!r}, "
                f"({field.get('target_param')!r}, {field.get('transform')!r}, "
                f"{bool(field.get('required'))!r})),")
        lines.append("        ],")
        lines.append(f"        'argv': {argv.get(name, {})!r},")
        lines.append(f"        'targets': {targets.get(name, {})!r},")
        lines.append(f"        'assembled': {assembled.get(name, [])!r},")
        creates = str(adapter.get("target_method") or "").lower().startswith(
            ("add", "create"))
        lines.append(f"        'creates': {creates!r},")
        lines.append("    },")
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or not field.get("field_name"):
                continue
            if argv.get(name, {}).get(field["field_name"]) is None:
                stats.setdefault("unbound_fields", []).append(
                    f"{name}.{field['field_name']} (required={bool(field.get('required'))})")
    lines.append("}")
    choice_index = {(leaf["command"], leaf["subcommand"]): leaf["choices"]
                    for leaf in leaves}
    lines += ["", "", "BINDINGS = {  # (command, subcommand) -> [(action, score, need)]"]
    for (command, sub), bound in sorted(bindings.items(), key=lambda item: str(item[0])):
        if bound is None:
            lines.append(f"    {(command, sub)!r}: None,")
            stats["unmapped"].append(f"{command} {sub}" if sub else f"{command}")
        else:
            choices = choice_index.get((command, sub)) or [(bound[0], bound[1], ())]
            rendered = ", ".join(f"({action!r}, {score}, {need!r})"
                                 for action, score, need in choices)
            lines.append(f"    {(command, sub)!r}: [{rendered}],")
    lines.append("}")
    lines += ["", "",
              "def _normalize(text):",
              '    return "".join(c for c in str(text).lower() if c.isalnum())',
              "",
              "",
              "def _needs_met(present, need):",
              "    for dest, kind, _flag in need:",
              "        value = present.get(_normalize(dest))",
              "        if kind == 'truthy':",
              "            if not value:",
              "                return False",
              "        elif value is None:",
              "            return False",
              "    return True",
              "",
              "",
              "def _choose(bound, values):",
              "    \"\"\"The first choice whose flags are all passed: routes and",
              "    filters before the fallback, which needs nothing.\"\"\"",
              "    present = {_normalize(k): v for k, v in values.items()}",
              "    for choice in bound:",
              "        if _needs_met(present, choice[2]):",
              "            return choice, present",
              "    return bound[-1], present",
              "",
              "",
              "def _incomplete(chosen, bound, present):",
              "    \"\"\"Flags passed that select a choice also needing companions",
              "    (`--category` without `--month`): naming the missing flag beats",
              "    ignoring the one passed.\"\"\"",
              "    consumed = {dest for dest, _kind, _flag in chosen[2]}",
              "    for action, _score, need in bound:",
              "        if action == chosen[0]:",
              "            continue",
              "        passed = [item for item in need if _needs_met(present, (item,))]",
              "        if not passed or len(passed) == len(need):",
              "            continue",
              "        if any(item[0] in consumed for item in passed):",
              "            continue",
              "        missing = ' and '.join(item[2] for item in need",
              "                               if item not in passed)",
              "        return f'{action!r} also needs {missing}'",
              "    return None",
              "",
              "",
              "def _error_text(error):",
              "    \"\"\"A domain error keeps its class name when it carries no text.\"\"\"",
              "    detail = str(error)",
              "    name = type(error).__name__",
              "    return f'{name}: {detail}' if detail else name",
              "",
              "",
              f"DEFAULT_DB = {stats['prog'] + '.db'!r}",
              ""]
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    if click_backend:
        lines += _click_cli_tail(leaves, invocation, stats)
        return "\n".join(lines) + "\n"
    lines += ["",
              "def build_parser():",
              f"    parser = argparse.ArgumentParser(prog={stats['prog']!r})",
              "    parser.add_argument('--db', default=None,",
              "                        help=('SQLite file for record storage "
              "(default: ' + DEFAULT_DB + ' in the working directory; "
              "use :memory: to stay in memory)'))",
              "    sub = parser.add_subparsers(dest='command')"]
    leaf_index = {(leaf["command"], leaf["subcommand"]): leaf
                  for leaf in leaves}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        cvar = codegen.sanitize(cname, "cmd")
        subs = [s for s in (command.get("subcommands") or [])
                if isinstance(s, dict) and s.get("name")]
        if not subs:
            lines.append(f"    p_{cvar} = sub.add_parser({cname!r})")
            for plan in (leaf_index.get((cname, None)) or {}).get("plans", []):
                lines.append(_render_plan("    ", f"p_{cvar}", plan))
            lines.append("    p_" + cvar + ".set_defaults(_binding=" + repr((cname, None)) + ")")
        else:
            lines.append(f"    p_{cvar} = sub.add_parser({cname!r})")
            parent_leaf = leaf_index.get((cname, None))
            if parent_leaf is not None:
                # Parent options must be optional while parsing a child path;
                # the adapter completeness check enforces them only when the
                # parent action itself runs.
                for plan in parent_leaf.get("plans", []):
                    group_plan = dict(plan, required=False)
                    lines.append(_render_plan("    ", f"p_{cvar}", group_plan))
                lines.append("    p_" + cvar + ".set_defaults(_parent_binding=" + repr((cname, None)) + ")")
            lines.append(f"    sub_{cvar} = p_{cvar}.add_subparsers(dest='subcommand')")
            groups = {(): f"sub_{cvar}"}
            for item in subs:
                sname = item["name"]
                svar = codegen.sanitize(sname, "sub")
                words = sname.split()
                holder = ()
                # A path (`category add`) is a chain of parsers: `category`
                # holds `add`. Each level stores its chosen name in the same
                # `subcommand` slot, which dispatch already ignores.
                for word in words[:-1] if len(words) > 1 else []:
                    key = holder + (word,)
                    if key not in groups:
                        gvar = codegen.sanitize("_".join(key), "grp")
                        lines.append(f"    p_{cvar}_{gvar} = {groups[holder]}.add_parser({word!r})")
                        lines.append(f"    sub_{cvar}_{gvar} = p_{cvar}_{gvar}.add_subparsers(dest='subcommand')")
                        groups[key] = f"sub_{cvar}_{gvar}"
                    holder = key
                leaf_name = words[-1] if len(words) > 1 else sname
                lines.append(f"    p_{cvar}_{svar} = {groups[holder]}.add_parser({leaf_name!r})")
                for plan in (leaf_index.get((cname, sname)) or {}).get("plans", []):
                    lines.append(_render_plan("    ", f"p_{cvar}_{svar}", plan))
                lines.append("    p_" + cvar + "_" + svar + ".set_defaults(_binding=" + repr((cname, sname)) + ")")
    lines += ["    return parser",
              "",
              "",
              "def _call(bound, values, deps):",
              "    action = bound[0]",
              "    spec = ADAPTERS[action]",
              "    service = deps['services'][_sanitize(spec['service'])]",
              "    method = getattr(service, _sanitize(spec['method']))",
              "    present = {_normalize(k): v for k, v in values.items()}",
              "    argv = spec.get('argv', {})",
              "    targets = spec.get('targets', {})",
              "    assembled = set(spec.get('assembled', []))",
              "    grouped = {}",
              "    for field_name, (target_param, kind, required) in spec['fields']:",
              "        if field_name in assembled:",
              "            continue  # built from its sibling fields, not from argv",
              "        dest = argv.get(field_name)",
              "        given = present.get(_normalize(dest)) if dest is not None else None",
              "        # An absent no-value flag parses as False: it was not given, so the",
              "        # method's own default applies (`member list` without --active-only",
              "        # lists everyone, not the inactive).",
              "        if given is None or given is False:",
              "            if required and given is None:",
              "                raise ValueError(f\"missing required field {field_name!r} for {action!r}\")",
              "            if given is None and spec.get('creates') and str(field_name).endswith('date') and str(field_name) not in ('due_date', 'return_date', 'start_date', 'end_date', 'birth_date'):",
              "                given = datetime.date.today()",
              "            else:",
              "                continue",
              "        value = _transform(kind, given, field_name)",
              "        if targets.get(target_param) and targets[target_param].startswith('__mapping__:'):",
              "            grouped.setdefault(target_param, {})[field_name] = value",
              "        elif targets.get(target_param) is not None:",
              "            grouped.setdefault(target_param, {})[field_name] = value",
              "        else:",
              "            grouped[target_param] = value",
              "    call_kwargs = {}",
              "    for target_param, value in grouped.items():",
              "        model_name = targets.get(target_param)",
              "        if model_name and model_name.startswith('__mapping__:'):",
              "            call_kwargs[_sanitize(target_param)] = value",
              "        elif model_name is not None and isinstance(value, dict):",
              "            call_kwargs[_sanitize(target_param)] = getattr(models, model_name)(**value)",
              "        else:",
              "            call_kwargs[_sanitize(target_param)] = value",
              "    return method(**call_kwargs)",
              "",
              "",
              "def _sanitize(text):",
              '    cleaned = "".join(c if c.isalnum() or c == "_" else "_" for c in str(text))',
              '    cleaned = cleaned.strip("_") or "opt"',
              '    return "_" + cleaned if cleaned[:1].isdigit() else cleaned',
              "",
              "",
              "def build_cli(db_path=None):",
              "    store = Store(db_path, SCHEMA)",
              "    repos = {cls_name: getattr(repositories, cls_name)(store) for cls_name in REPOSITORIES}",
              "    hired = {cls_name: getattr(services, cls_name)(repos) for cls_name in SERVICES}",
              "    entities = {_normalize(name): getattr(models, name) for name in MODELS}",
              "    return build_parser(), {'store': store, 'repos': repos,",
              "                           'services': {**repos, **hired},",
              "                           'entities': entities}",
              "",
              "",
              "def main(argv=None):",
              "    parser = build_parser()",
              "    args = parser.parse_args(argv)",
              "    _, deps = build_cli(args.db or DEFAULT_DB)",
              "    try:",
              "        return dispatch(parser, args, deps)",
              "    finally:",
              "        deps['store'].close()",
              "",
              "",
              "def dispatch(parser, args, deps):",
              "    \"\"\"Run one parsed command against shared dependencies.\"\"\"",
              "    binding = (getattr(args, '_binding', None)",
              "               or getattr(args, '_parent_binding', None))",
              "    if binding is None:",
              "        parser.print_usage()",
              "        return 2",
              "    bound = BINDINGS.get(tuple(binding))",
              "    if bound is None:",
              "        print(f\"no adapter bound for {' '.join(binding)} — not implemented\")",
              "        return 1",
              "    values = {key: value for key, value in vars(args).items()",
              "              if key not in ('command', 'subcommand', '_binding',",
              "                             '_parent_binding', 'db')}",
              "    choice, present = _choose(bound, values)",
              "    trouble = _incomplete(choice, bound, present)",
              "    if trouble:",
              "        print(f\"error: {' '.join(binding)}: {trouble}\")",
              "        return 1",
              "    try:",
              "        _show(_call(choice, values, deps))",
              "    except Exception as error:",
              "        print(f\"error: {_error_text(error)}\")",
              "        return 1",
              "    return 0",
              "",
              "",
              'if __name__ == "__main__":',
              "    sys.exit(main())",
              ""]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------





def render_program(ctx, stats):
    """Every file of the package as `{filename: text}`."""
    stats.setdefault("skipped_options", [])
    stats.setdefault("unmapped", [])
    stats.setdefault("dead_options", [])
    repo_index = _repo_index(ctx)
    files = {
        "models.py": emit_models(ctx),
        "errors.py": emit_errors(ctx),
        "repositories.py": emit_repositories(ctx, stats),
        "services.py": emit_services(ctx, repo_index, stats),
        "schema.py": emit_schema(ctx),
    }
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "kernel", STORE_CONTRACT.template),
              encoding="utf-8") as handle:
        files["store.py"] = handle.read()
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    bindings, unmapped = codegen.bind_commands(ctx["adapters"], invocation, COMMAND_VERB_STEMS)
    for item in unmapped:
        if item not in stats["unmapped"]:
            stats["unmapped"].append(item)
    stats["bindings"] = {f"{c} {s}" if s else c: (b[0], b[1]) if b else None
                         for (c, s), b in bindings.items()}
    files["cli.py"] = emit_cli(ctx, bindings, stats)
    files["__init__.py"] = emit_init(ctx, stats)
    return files


def gate(output_dir):
    """`(ok, message)`: refuse generation when the probe would blame us."""
    name = os.path.basename(output_dir.rstrip(os.sep))
    blockers, risks, _ = probe_readiness.check_prompt(name, output_dir)
    questions = probe_readiness.open_questions(output_dir)
    # A context repair may rebind an aggregate-create adapter to the entity's
    # plain create. The probe reads the source documents, where the old DTO
    # fields still look unknown; those findings and the field-mapping review
    # they prompted describe a surface the generator is no longer emitting.
    try:
        repaired = load_context(output_dir)
    except Exception:
        repaired = {}
    retargeted = {
        adapter.get("action_name") for adapter in repaired.get("adapters") or []
        if isinstance(adapter, dict) and adapter.get("_surface_retargeted")}
    if retargeted:
        def still_applies(finding):
            if finding.rule == "unknown_model_field" and any(
                    f"'{action}'" in finding.message for action in retargeted):
                return False
            if (finding.rule == "open_human_review"
                    and "field mapping" in finding.message):
                return False
            return True
        blockers = [finding for finding in blockers if still_applies(finding)]
    if blockers:
        first = "; ".join(f"[{b.rule}] {b.message}" for b in blockers[:5])
        return False, f"refusing: {len(blockers)} generator blocker(s): {first}"
    if questions:
        return False, (f"refusing: {questions} open tie(s) need a human "
                       f"(python review_ties.py {output_dir})")
    return True, (f"gate passed ({len(risks)} residual risk(s); "
                   "gaps stay documented stubs)")


def is_degenerate(ctx):
    """True when the documents carry no domain for the mechanical emitter.

    A program with no models, services, repositories or adapters has no
    architecture — the mechanical emitters would write an empty shell.  A
    command table alone is not architecture either: the command has no
    service method to call, so the generator can only emit an UNBOUND shell.
    The requirements describe the whole tiny program, so the direct `app.py`
    fallback is the honest path.  Any real domain content disables it.
    """
    return not (ctx["models"] or ctx["services"] or ctx["repositories"]
                or ctx["adapters"])


# --------------------------------------------------------------------------
# GUI backends (one generic emitter per declared technology)
# --------------------------------------------------------------------------















def generate_fallback(out_dir, model_path):
    """Write `generated/app.py` from the requirements; return the exit code."""
    requirements = load_requirements(out_dir)
    if not requirements:
        print(f"error: {out_dir} has no requirements.txt to generate from")
        return 1
    ctx = load_context(out_dir)
    prompt = fallback_prompt(requirements, ctx["errors"])
    try:
        llm = runner.load_model(model_path, logits_all=False)
    except ServerError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    result = runner.generate_free(llm, prompt, "fallback",
                                  temperature=FALLBACK_TEMPERATURE,
                                  seed=FALLBACK_SEED)
    code = strip_code_fences(result.text)
    if not code:
        print("error: the model returned no code for the fallback program")
        return 1
    code = _clean_error_boundary(code)
    try:
        compile(code, "app.py", "exec")
    except SyntaxError as error:
        print(f"error: the fallback program does not parse ({error}) — "
              f"not writing it")
        return 1
    header = ('"""LLM-generated fallback: the extracted architecture is empty (no models,\n'
              'services or commands), so there is nothing mechanical to be faithful to.\n'
              f'Generated from {out_dir}/requirements.txt by `generator.py --model`; '
              'verify by running it.\n'
              '"""\n\n')
    target = os.path.join(out_dir, GENERATED_DIR)
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, "app.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(header + code + "\n")
    print(f"degenerate architecture (no models, services or commands) — LLM fallback")
    print(f"[write] {path} ({result.tokens} tokens in {result.seconds:.1f}s)")
    print(f"verify by running it: python3 {path}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_dir", help="Extraction output directory (e.g. out/expenses)")
    parser.add_argument("--model", default=None,
                        help="GGUF model for the LLM passes, or `server` to "
                             "use an already-running llama-server at "
                             "LLAMA_SERVER_URL (default "
                             "http://127.0.0.1:8080): the degenerate "
                             "fallback (clean but empty documents) writes "
                             "generated/app.py from requirements.txt, and a "
                             "normal run fills every method body the "
                             "mechanical emitter refused (bodies are "
                             "provisional until behavior is verified)")
    parser.add_argument("--gui-tech", default=None,
                        help="Override the declared GUI technology (default: "
                             "the components facade declaration)")
    parser.add_argument("--verbose", action="store_true",
                        help="Also print harmless diagnostics (skipped "
                             "argparse-owned options, adapter fields with no "
                             "CLI flag). Anything actionable is already a "
                             "probe blocker, which refuses generation.")
    parser.add_argument("--reuse-reviewed-bodies", action="store_true",
                        help="Keep bodies tagged `llm-written` from the "
                             "existing generated/repositories.py and "
                             "services.py when their method labels still "
                             "match a stub; mechanical code is regenerated "
                             "underneath them")
    parser.add_argument("--stub-context",
                        choices=("full", "minimal", "honest", "exact"),
                        default=DEFAULT_STUB_CONTEXT,
                        help="What a body ask shows besides the task rules, "
                             "the requirements and the module text: `exact` "
                             "(default) shows models.py as code and repeats "
                             "the target's return dataclass above the ask; "
                             "`full` adds the repository signatures and the "
                             "API facts; `honest` adds them with the facts a "
                             "live run proved wrong corrected; `minimal` "
                             "omits the facts, to measure which the model "
                             "actually needs")
    args = parser.parse_args(argv)

    ok, message = gate(args.out_dir)
    print(message)
    if not ok:
        return 1

    ctx = load_context(args.out_dir)
    repairs_by_method = load_method_repairs(args.out_dir)
    if is_degenerate(ctx):
        if not args.model:
            print("degenerate architecture (no models, services or commands) — "
                  "LLM fallback needs --model PATH to write generated/app.py "
                  "from requirements.txt")
            return 2
        return generate_fallback(args.out_dir, args.model)

    stats = {"source": args.out_dir, "implemented": 0, "stubs": 0,
             "stub_reasons": [], "prog": os.path.basename(args.out_dir.rstrip(os.sep))}
    previous = (load_previous_generated(args.out_dir)
                if args.reuse_reviewed_bodies else {})
    files = render_program(ctx, stats)
    if args.reuse_reviewed_bodies:
        stats["reused_bodies"] = reuse_reviewed_bodies(files, previous)

    kind, tech, note = gui_backend(ctx, args.gui_tech)
    if note:
        print(f"gui: {note}")
    if kind == "gui" and tech == "pyimgui":
        files["gui.py"] = emit_gui_pyimgui(ctx, stats)
    if args.model:
        stats["llm_stubs"] = fill_stubs(
            files, args.model, load_requirements(args.out_dir),
            dump_path=os.path.join(args.out_dir, "llm_stub_answers.json"),
            context=args.stub_context, contracts=ctx.get("contracts"),
            repairs_by_method=repairs_by_method)
    files, mechanical_fallbacks = fill_simple_service_crud(files, ctx)
    files, read_fallbacks = fill_simple_service_reads(files, ctx)
    files, import_fallbacks = fill_import_service_bodies(files, ctx)
    files, contract_fallbacks = fill_contract_create_bodies(files, ctx)
    if import_fallbacks:
        stats["import_fallbacks"] = import_fallbacks
        print("import fallback: " + ", ".join(import_fallbacks))
    if read_fallbacks:
        stats["read_fallbacks"] = read_fallbacks
        print("read fallback: " + ", ".join(read_fallbacks))
    if mechanical_fallbacks:
        stats["mechanical_fallbacks"] = mechanical_fallbacks
        print("mechanical fallback: " + ", ".join(mechanical_fallbacks))
    if contract_fallbacks:
        stats["contract_fallbacks"] = contract_fallbacks
        print("contract fallback: " + ", ".join(contract_fallbacks))
    repair_invented_state_guards(files, ctx)
    aggregate_decisions = load_aggregate_decisions(
        args.out_dir, requirements_sha(ctx.get("requirements") or ""))
    files, applied_aggregates = apply_aggregate_decisions(
        files, aggregate_decisions)
    if applied_aggregates:
        stats["aggregate_decisions"] = applied_aggregates
        print("aggregate decisions: " + ", ".join(applied_aggregates))
    files, repaired_keys = repair_related_primary_keys(files, ctx)
    if repaired_keys:
        stats["related_pk_repairs"] = repaired_keys
        print("related primary keys: " + ", ".join(repaired_keys))
    repair_service_dates(files)
    normalize_state_spellings(files, ctx)

    target = os.path.join(args.out_dir, GENERATED_DIR)
    os.makedirs(target, exist_ok=True)
    if ctx.get("dropped_slots"):
        print(f"dropped {ctx['dropped_slots']} predated slot record(s) — "
              f"their questions reopen in review_slots.py")
    if ctx.get("dropped_contracts"):
        print(f"dropped {ctx['dropped_contracts']} predated method "
              f"contract(s) — their questions reopen in review_contracts.py")
    if ctx.get("dropped_routes"):
        print(f"dropped {ctx['dropped_routes']} predated route decision(s) — "
              f"their questions reopen in review_surface.py")
    for filename, text in files.items():
        if filename.endswith(".py"):
            text = _defer_annotations(text)
        with open(os.path.join(target, filename), "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"[write] {os.path.join(target, filename)}")
    total = stats["implemented"] + stats["stubs"]
    coverage = stats["implemented"] / total if total else 1.0
    print(f"methods: {stats['implemented']} implemented, {stats['stubs']} stubs "
          f"({coverage:.0%} mechanical)")
    reused = stats.get("reused_bodies") or []
    if reused:
        count = sum(1 for _label, status, _note in reused if status == "reused")
        print(f"llm: reused {count} reviewed body(s) from the previous output")
        for label, status, note in reused:
            print(f"  llm {status}: {label} — {note}")
    rows = stats.get("llm_stubs") or []
    if rows:
        written = sum(1 for _label, status, _note in rows if status == "written")
        print(f"llm: {written} of {len(rows)} refused stub(s) written "
              f"provisionally by {os.path.basename(args.model)} — "
              "behavior is not verified by syntax or contract checks")
        for label, status, note in rows:
            word = ("llm provisional" if status == "written"
                    else "llm kept stub")
            print(f"  {word}: {label}{' — ' + note if note else ''}")
    if stats.get("gui_panels") is not None:
        print(f"  gui pyimgui panels: {stats['gui_panels'] or 'none'}")
    for reason in stats["stub_reasons"]:
        print(f"  stub: {reason}")
    for where, bound in sorted(stats["bindings"].items()):
        print(f"  cli {where} -> {bound[0] if bound else 'UNBOUND'}"
              f"{'' if not bound else f' [score {bound[1]}]'}")
    for route in stats.get("choice_routes") or []:
        print(f"  cli route: {route}")
    if args.verbose and stats["skipped_options"]:
        print(f"skipped argparse-owned options: {sorted(set(stats['skipped_options']))}")
    if args.verbose and stats.get("unbound_fields"):
        print(f"adapter fields with no CLI flag: {sorted(set(stats['unbound_fields']))}")
    for finding in sorted(set(stats.get("dead_options") or [])):
        print(f"  dead option: {finding}")
    return 0


from generation import stubs as _stub_module  # noqa: E402
for _stub_name in dir(_stub_module):
    if not _stub_name.startswith("__"):
        globals()[_stub_name] = getattr(_stub_module, _stub_name)

if __name__ == "__main__":
    sys.exit(main())
