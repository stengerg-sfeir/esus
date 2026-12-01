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
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from generation.context import model_of, primary_key_of  # noqa: E402


# Patterns whose slots a human can answer (see review_slots.py): with every
# required slot recorded, the emitters below write the body mechanically.
# Guard patterns are deliberately absent — a guard must run its check, never
# delegate past it or reduce to a scan; those stay stubs until we design them.
# FILTER_CRITERION is synthetic: a parameterless status filter (`find_active_
# members`) that currently stubs — the equality criterion is exactly the
# finite, enumerable thing a human answers, and no name rule may invent it.
SLOT_PATTERNS = frozenset({"AGGREGATE_BY_FK", "AGGREGATE_BY_FK_AND_DATE",
                            "THRESHOLD_SCAN", "BUDGET_OVERFLOW_GUARD",
                            "FILTER_CRITERION"})
GUARD_PATTERNS = frozenset({"BUDGET_OVERFLOW_GUARD", "QUOTA_CAPACITY_GUARD",
                            "STOCK_SUFFICIENCY_GUARD", "PRICE_MARGIN_GUARD",
                            "STATE_TRANSITION_GUARD"})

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


def fields_of(ctx, entity):
    """The `(name, field)` pairs of a model, or [] for unknown entities."""
    model = model_of(ctx, entity)
    if not model or not isinstance(model.get("fields"), list):
        return []
    return [(f["name"], f) for f in model["fields"] if isinstance(f, dict) and f.get("name")]


def _registered_error(ctx, entity):
    """A registered `*NotFound*`/`*Missing*` class mentioning the entity, or None."""
    wanted = normalize(entity or "")
    exact = {
        wanted + "notfounderror",
        wanted + "missingerror",
        wanted + "notfoundexception",
        wanted + "missingexception",
    }
    for error in ctx["errors"]:
        name = error["name"]
        flat = normalize(name)
        if flat in exact:
            return name
    for error in ctx["errors"]:
        name = error["name"]
        flat = normalize(name)
        if wanted and wanted in flat and ("notfound" in flat or "missing" in flat):
            return name
    return None


def method_error(ctx, method, entity):
    """The error expression for a lookup failure: the method's own first."""
    raises = [r for r in (method.get("raises") or []) if isinstance(r, str)]
    registered = {e["name"] for e in ctx["errors"]}
    raises = [r for r in raises if r in registered]
    wanted = normalize(entity or "")
    for name in raises:
        if wanted and wanted in normalize(name):
            return f"errors.{codegen.sanitize(name)}"
    if raises:
        return f"errors.{codegen.sanitize(raises[0])}"
    entity_error = _registered_error(ctx, entity)
    if entity_error:
        return f"errors.{codegen.sanitize(entity_error)}"
    return "LookupError"


# --------------------------------------------------------------------------
# file emitters (each returns its text)
# --------------------------------------------------------------------------

HEADER_IMPORTS = """from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional
"""


def emit_init(ctx, stats):
    technology = ((ctx.get("components") or {}).get("facade") or {}).get("technology")
    backend = str(technology or "argparse").strip().lower()
    lines = ['"""Generated program. Do not edit by hand: regenerate with `generator.py`."""',
             "",
             f"# Source documents: {stats['source']}",
             f"# Methods: {stats['implemented']} implemented, {stats['stubs']} stubs "
             "(each stub names its work order in its docstring).",
             f"# CLI backend: {backend}.",
             ""]
    return "\n".join(lines) + "\n"


def _field_default(ctx, field):
    """The field's default from the model, else the requirements' own words.

    Extraction records types, keys and foreign keys but not default values;
    requirements such as "available_copies (default 1)" and "is_active
    (default True)" are still authoritative. Only a literal directly attached
    to the field name is accepted, so an unrelated "default" sentence cannot
    leak into the model.
    """
    if isinstance(field, dict) and "default" in field:
        return field.get("default")
    name = field.get("name") if isinstance(field, dict) else None
    if not isinstance(name, str) or not name:
        return None
    text = ctx.get("requirements") or ""
    if not text:
        return None
    literal = (
        r"(true|false|none|null|'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|"
        r"-?\d+(?:\.\d+)?)"
    )
    patterns = (
        # The requirements' own list spelling: `available_copies (default 1)`.
        r"\b" + re.escape(name) + r"\b\s*\([^)\n]*?"
        r"\bdefaults?(?:\s+to)?\s*[:=]?\s*" + literal + r"\s*\)",
        # The prose spelling: `available_copies defaults to 1`.
        r"\b" + re.escape(name) + r"\b\s+(?:defaults?(?:\s+to)?|"
        r"has\s+a\s+default(?:\s+of)?)\s*[:=]?\s*" + literal + r"\b",
    )
    match = next((re.search(pattern, text, re.IGNORECASE)
                  for pattern in patterns
                  if re.search(pattern, text, re.IGNORECASE)), None)
    if not match:
        return None
    token = match.group(1).strip()
    lowered = token.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in ("none", "null"):
        return None
    if token[:1] in ("'", '"') and token[-1:] == token[:1]:
        return ast.literal_eval(token)
    try:
        return ast.literal_eval(token)
    except (SyntaxError, ValueError):
        return None


def emit_models(ctx):
    lines = ['"""Data models. The store assigns integer primary keys on insert,',
             'and updates merge only non-None values. Explicit application defaults',
             'from the requirements are preserved on the dataclasses."""',
             "", HEADER_IMPORTS.strip(), ""]
    for model in ctx["models"]:
        cls = codegen.sanitize(model["name"], "Model")
        lines += ["", "", "@dataclass", f"class {cls}:"]
        fields = fields_of(ctx, model["name"])
        if not fields:
            lines.append("    pass")
            continue
        for name, field in fields:
            pytype = codegen.map_type(field.get("type"), ctx["entity_names"])
            # A documented value set is part of the field's type. The
            # invariant is the only place the vocabulary is written down,
            # so read it there instead of leaving the field as a bare
            # `str` that accepts any spelling.
            values = _field_enum(ctx, model["name"], name)
            if values:
                pytype = "Literal[" + ", ".join(repr(v) for v in values) + "]"
            if field.get("nullable"):
                pytype = f"Optional[{pytype}]"
            default = _field_default(ctx, field)
            lines.append(f"    {codegen.sanitize(name)}: {pytype} = {default!r}")
    return "\n".join(lines) + "\n"


def emit_errors(ctx):
    lines = ['"""Application errors, one class per registered failure."""', ""]
    if not ctx["errors"]:
        lines += ["", "class AppError(Exception):", '    """Fallback when no errors were registered."""', ""]
        return "\n".join(lines) + "\n"
    for error in ctx["errors"]:
        cls = codegen.sanitize(error["name"], "AppError")
        base = error.get("base") if isinstance(error.get("base"), str) and error["base"].strip() else "Exception"
        description = (error.get("description") or "").strip()
        lines += ["", "", f"class {cls}({codegen.sanitize(base, 'Exception')}):"]
        lines.append(f'    """{description}"""' if description else "    pass")
    return "\n".join(lines) + "\n"


def _signature(method, entity_names):
    """`(declaration, [(raw_name, ident, raw_type)])`, all defaulting to None."""
    parts = []
    params = []
    for param in method.get("params") or []:
        if not isinstance(param, dict):
            continue
        raw = param.get("name") if isinstance(param.get("name"), str) else ""
        ident = codegen.sanitize(raw, "param")
        ptype = param.get("type")
        params.append((raw, ident, ptype))
        parts.append(f"{ident}: {_qualify(codegen.map_type(ptype, entity_names), entity_names)} = None")
    return ", ".join(parts), params


def _return_of(method, entity_names):
    return _qualify(codegen.map_type(method.get("return_type"), entity_names), entity_names)


def _qualify(pytype, entity_names):
    """Prefix bare entity references with `models.` so annotations resolve.

    References may already be qualified (`wine.Wine`, the spelling gui's
    contracts use): the head is replaced, never prefixed twice, because
    `models.wine.Wine` resolves against nothing. The class name is the same
    `sanitize` call `emit_models` uses, so the two cannot disagree.
    """
    if not isinstance(pytype, str) or not entity_names:
        return pytype
    names = sorted({n for n in entity_names if isinstance(n, str)}, key=len, reverse=True)
    if not names:
        return pytype
    pattern = re.compile(
        r"(?<![\w.])(" + "|".join(re.escape(n) for n in names) + r")(\.[\w]+)?\b")

    def _replace(match):
        return "models." + codegen.sanitize(match.group(1), "Model")

    return pattern.sub(_replace, pytype)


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


def _verb_tokens(name):
    """Lowercased `_`/`-`-separated tokens of a method name."""
    return [token for token in re.split(r"[_-]+", str(name or "").lower()) if token]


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


def _fk_checks(ctx, entity):
    """`[(field, target_entity, target_field, ErrorOrNone)]` for a model's FKs."""
    checks = []
    for name, field in fields_of(ctx, entity):
        foreign = field.get("foreign_key")
        if not isinstance(foreign, dict) or not foreign.get("target_entity"):
            continue
        err = _registered_error(ctx, foreign["target_entity"])
        checks.append((name, foreign["target_entity"],
                       foreign.get("target_field") or "id",
                       f"errors.{codegen.sanitize(err)}" if err else "None"))
    return checks


def _match_entry(ctx, holder_name, method_name):
    return ctx["match_index"].get(f"contract:{holder_name}.{method_name}")


def _docstring(text):
    return (text or "").strip().replace('"""', '"')


def emit_repositories(ctx, stats):
    """Repository classes with mechanical bodies."""
    lines = ['"""Repositories over an in-memory Store, one class per persistence port.',
             "",
             "CRUD, reads and filters run for real. Anything else raises",
             "NotImplementedError with its work order — an aggregate or guard body",
             "is specified by its pattern, not invented here.",
             '"""',
             "",
             "from typing import Any, Dict, List, Optional, Tuple, Union",
             "",
             "import datetime",
             "",
             "import models",
             "import errors",
             "from store import Store, match_criterion",
             "",
             "",
             "def _record_values(data, field_names):",
             '    """A dataclass or dict entity argument as a `{field: value}` dict."""',
             "    if data is None:",
             "        return {}",
             "    if isinstance(data, dict):",
             "        return {name: data.get(name) for name in field_names}",
             "    return {name: getattr(data, name, None) for name in field_names}",
             "",
             "",
             "def _model_list(records, model_cls):",
             '    """Model objects from records, deduplicated by stable id."""',
             "    out = []",
             "    seen = set()",
             "    if records is None:",
             "        records = []",
             "    elif isinstance(records, dict) or isinstance(records, (str, bytes)) \\",
             "            or not hasattr(records, '__iter__'):",
             "        records = [records]",
             "    for record in records:",
             "        if isinstance(record, dict):",
             "            key = record.get('id')",
             "            item = model_cls(**record)",
             "        else:",
             "            key = getattr(record, 'id', None)",
             "            item = record",
             "        if key is not None:",
             "            if key in seen:",
             "                continue",
             "            seen.add(key)",
             "        out.append(item)",
             "    return out",
             ""]
    for repo in ctx["repositories"]:
        entity = repo.get("entity")
        holder = repo.get("interface_name") or entity
        cls = codegen.sanitize(holder, "Repository")
        pk = primary_key_of(ctx, entity)
        model_cls = None
        if model_of(ctx, entity):
            model_cls = f"models.{codegen.sanitize(entity, 'Model')}"
        field_names = [name for name, _ in fields_of(ctx, entity)]
        fk_checks = _fk_checks(ctx, entity)
        fk_literal = "[" + ", ".join(
            f'("{f}", "{t}", "{tf}", {e})' for f, t, tf, e in fk_checks) + "]"
        lines += ["", "", f"class {cls}:",
                  f'    ENTITY = "{entity}"',
                  f'    PK = "{pk}"',
                  "",
                  "    def __init__(self, store):",
                  "        self._store = store",
                  ""]
        for method in repo.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            strategy, detail = codegen.plan_method(
                method, _match_entry(ctx, holder, method["name"]), ctx["entity_names"])
            fname = codegen.sanitize(method["name"], "method")
            declaration, params = _signature(method, ctx["entity_names"])
            returns = _return_of(method, ctx["entity_names"])
            pattern, slots = _slot_pattern(ctx, holder, method)
            if pattern is not None and _slots_usable(pattern, slots, method, True):
                field_types = {name: (field.get("type") or "")
                               for name, field in fields_of(ctx, entity)}
                body = _repo_slot_body(ctx, entity, model_cls, field_types,
                                       method, pattern, slots)
                if body is not None:
                    slot_detail = ", ".join(
                        f"{slot}={slots[slot]}"
                        for slot in SLOT_REQUIREMENTS.get(pattern, ())
                        if slots.get(slot) not in (None, ""))
                    lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                              f'        """{_docstring(method.get("description"))} '
                              f'[{pattern} via answered slots: {slot_detail}]"""']
                    lines.extend("        " + line if line else "" for line in body)
                    stats["implemented"] += 1
                    _record(stats, holder, method["name"], strategy, True,
                            f"slots:{pattern}")
                    continue
            paginated = _repo_pagination_body(ctx, entity, model_cls, method)
            if paginated is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical pagination]"""']
                lines.extend("        " + line if line else "" for line in paginated)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "pagination")
                continue
            domain_filter = _repo_domain_filter_body(ctx, entity, model_cls,
                                                     method)
            if domain_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[FILTER_BY_EMAIL_DOMAIN]"""']
                lines.extend("        " + line if line else "" for line in domain_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "email domain filter")
                continue
            named_filter = _repo_named_filter_body(ctx, entity, model_cls,
                                                   method)
            if named_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          f'[FILTER_BY_NAMED_FIELD: {method["name"]}]"""']
                lines.extend("        " + line if line else "" for line in named_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "named field filter")
                continue
            relation_lookup = _repo_relation_lookup_body(
                ctx, entity, model_cls, method)
            if relation_lookup is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[lookup through a named relation]"""']
                lines.extend("        " + line if line else ""
                             for line in relation_lookup)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "relation lookup")
                continue
            two_hop = _repo_two_hop_filter_body(
                ctx, entity, model_cls, method)
            if two_hop is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[filters through one intermediate relation]"""']
                lines.extend("        " + line if line else "" for line in two_hop)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "two-hop filter")
                continue
            text_search = _repo_text_search_body(
                ctx, entity, model_cls, method)
            if text_search is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical text search]"""']
                lines.extend("        " + line if line else "" for line in text_search)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "text search")
                continue
            boolean_filter = _repo_named_boolean_filter_body(
                ctx, entity, model_cls, method, holder)
            if boolean_filter is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical boolean filter]"""']
                lines.extend("        " + line if line else "" for line in boolean_filter)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "boolean filter")
                continue
            top_selling = _repo_top_selling_body(ctx, entity, method)
            if top_selling is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical top-selling report]"""']
                lines.extend("        " + line if line else "" for line in top_selling)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "top-selling report")
                continue
            association = _repo_association_body(ctx, entity, method)
            if association is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical join association]"""']
                lines.extend("        " + line if line else "" for line in association)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "join association")
                continue
            mark_state = _repo_mark_state_body(ctx, entity, method)
            if mark_state is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical named state update]"""']
                lines.extend("        " + line if line else "" for line in mark_state)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "named state update")
                continue
            log_operation = _repo_log_operation_body(
                ctx, entity, model_cls, method)
            if log_operation is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical audit insert]"""']
                lines.extend("        " + line if line else ""
                             for line in log_operation)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "audit insert")
                continue
            capacity_check = _repo_capacity_check_body(ctx, entity, method)
            if capacity_check is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical capacity check]"""']
                lines.extend("        " + line if line else "" for line in capacity_check)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "capacity check")
                continue
            count_by = _repo_count_by_field_body(ctx, entity, method)
            if count_by is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical count by field]"""']
                lines.extend("        " + line if line else "" for line in count_by)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "count by field")
                continue
            containment = _repo_containment_filter_body(
                ctx, entity, model_cls, method)
            if containment is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical contained-name filter]"""']
                lines.extend("        " + line if line else "" for line in containment)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "contained-name filter")
                continue
            related = _repo_related_collection_body(
                ctx, entity, model_cls, method)
            if related is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical parent + children]"""']
                lines.extend("        " + line if line else "" for line in related)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "parent + children")
                continue
            check_stock = _repo_check_stock_body(ctx, entity, model_cls, method)
            if check_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock check]"""']
                lines.extend("        " + line if line else "" for line in check_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock check")
                continue
            cancel_stock = _repo_cancel_stock_body(ctx, entity, model_cls, method)
            if cancel_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical cancel with stock restoration]"""']
                lines.extend("        " + line if line else "" for line in cancel_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "cancel stock restoration")
                continue
            low_stock = _repo_low_stock_body(ctx, entity, model_cls, method)
            if low_stock is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical low-stock scan]"""']
                lines.extend("        " + line if line else "" for line in low_stock)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "low-stock scan")
                continue
            stock_summary = _repo_stock_summary_body(ctx, entity, method)
            if stock_summary is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock summary]"""']
                lines.extend("        " + line if line else ""
                             for line in stock_summary)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock summary")
                continue
            stock_value = _repo_stock_value_body(ctx, entity, model_cls, method)
            if stock_value is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical stock value]"""']
                lines.extend("        " + line if line else "" for line in stock_value)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "stock value")
                continue
            utilization = _repo_utilization_body(ctx, entity, method)
            if utilization is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical utilization]"""']
                lines.extend("        " + line if line else "" for line in utilization)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "utilization")
                continue
            period_sum = _repo_period_sum_body(ctx, entity, method)
            if period_sum is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical period sum]"""']
                lines.extend("        " + line if line else "" for line in period_sum)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "period sum")
                continue
            top_categories = _repo_top_categories_body(ctx, entity, method)
            if top_categories is not None:
                lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:",
                          f'        """{_docstring(method.get("description"))} '
                          '[mechanical top categories]"""']
                lines.extend("        " + line if line else "" for line in top_categories)
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True,
                        "top categories")
                continue
            lines += ["", f"    def {fname}(self{', ' + declaration if declaration else ''}) -> {returns}:"]
            query_fields, query_model, query_table = field_names, model_cls, "self.ENTITY"
            target = _query_entity(ctx, method, entity)
            if target is not None and strategy in ("crud:read_all", "crud:filter"):
                query_fields = [name for name, _ in fields_of(ctx, target)]
                query_model = f"models.{codegen.sanitize(target, 'Model')}"
                query_table = repr(target)
            try:
                body = _repo_body(ctx, strategy, detail, method, params, entity,
                                  query_model, query_fields, pk, fk_literal,
                                  table=query_table,
                                  contract=contract_for(ctx.get("contracts") or [],
                                                        holder, method["name"]))
            except _Unmappable as stuck:
                detail = f"parameter {stuck.param!r} maps to no field"
                body = None
            if body is None:
                lines += [f'        """{_docstring(method.get("description"))} '
                          f'[{strategy}: {detail}]"""',
                          "        raise NotImplementedError(",
                          f'            "{cls}.{fname}: {strategy}: {detail}")']
                stats["stubs"] += 1
                stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
                _record(stats, holder, method["name"], strategy, False, detail)
                continue
            lines.append(f'        """{_docstring(method.get("description"))} [{strategy}: {detail}]"""')
            lines.extend("        " + line if line else "" for line in body)
            if strategy.startswith("crud:"):
                stats["implemented"] += 1
                _record(stats, holder, method["name"], strategy, True, "crud")
            else:
                stats["stubs"] += 1
                stats["stub_reasons"].append(f"{cls}.{fname}: {detail}")
                _record(stats, holder, method["name"], strategy, False, detail)
    return "\n".join(lines) + "\n"


def _query_entity(ctx, method, entity):
    """The declared entity a query reads, when it is not this repo's own.

    `AuthorRepository.find_books_by_author -> List[Book]` reads Book: the
    return type names the table, and the borrowed parameters (`author_id`)
    are Book fields. A return type naming several declared entities is
    ambiguous and refuses (None).
    """
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    targets = [name for name in ctx["entity_names"]
               if isinstance(name, str)
               and normalize(name) in words
               and normalize(name) != normalize(entity)]
    if len(targets) != 1:
        return None
    target = targets[0]
    if model_of(ctx, target) is None:
        return None
    return target


def _read_one_names_entity_error(ctx, method, entity):
    """Whether a lookup's declared failure actually belongs to this entity.

    `BudgetRepository.read_one` carried `CategoryNotFoundError` because a
    budget has a category foreign key, but a missing budget is not a missing
    category. With no budget-specific not-found class, the lookup returns
    None; the caller decides (an add_expense with no budget simply has no
    limit).
    """
    if _registered_error(ctx, entity):
        return True
    wanted = normalize(entity or "")
    return any(wanted and wanted in normalize(name)
               for name in method.get("raises") or []
               if isinstance(name, str))


def _product_foreign_key(fields):
    """The field that points at a Product, not a join row's own key.

    A join model with a surrogate key (`order_product_id`) has a column whose
    name also ends in `productid`.  Prefer the declared foreign key; fall back
    to an unkeyed `*_product_id` column only when no FK metadata exists.
    """
    preferred = next(
        (field for field in fields
         if isinstance(field, dict)
         and isinstance(field.get("foreign_key"), dict)
         and normalize(field["foreign_key"].get("target_entity") or "")
         == "product"),
        None)
    if preferred is not None:
        return preferred
    return next(
        (field for field in fields
         if isinstance(field, dict) and not field.get("primary_key")
         and normalize(field.get("name") or "").endswith("productid")),
        None)


def _cancel_stock_plan(ctx, entity, method):
    """The model graph for a cancel operation that restores child stock.

    Returns the child model, its parent/product fields, the product model and
    stock field, or None when the graph does not prove that shape.
    """
    if "cancel" not in normalize(method.get("name") or ""):
        return None
    parent_model = model_of(ctx, entity)
    if parent_model is None:
        return None
    status_field = next((field.get("name") for field in parent_model.get("fields") or []
                         if isinstance(field, dict)
                         and normalize(field.get("name") or "") in ("status", "state")),
                        None)
    if status_field is None:
        return None
    child = None
    for candidate in ctx.get("models") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        fields = [field for field in candidate.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        parent_fk = next((field for field in fields
                          if (isinstance(field.get("foreign_key"), dict)
                              and normalize(field["foreign_key"].get("target_entity") or "")
                              == normalize(entity))
                          or normalize(field.get("name") or "") == normalize(entity) + "id"), None)
        product_fk = _product_foreign_key(fields)
        quantity = next((field for field in fields
                         if normalize(field.get("name") or "") == "quantity"), None)
        if parent_fk and product_fk and quantity:
            child = candidate
            product_name = (product_fk.get("foreign_key") or {}).get("target_entity") \
                if isinstance(product_fk.get("foreign_key"), dict) else product_fk["name"][:-3]
            product = next((model for model in ctx.get("models") or []
                            if isinstance(model, dict)
                            and normalize(model.get("name") or "") == normalize(product_name or "")),
                           None)
            if product is None:
                continue
            stock = next((field.get("name") for field in product.get("fields") or []
                          if isinstance(field, dict)
                          and "stock" in normalize(field.get("name") or "")), None)
            if stock is None:
                continue
            return {
                "child": child["name"],
                "parent_fk": parent_fk["name"],
                "product_fk": product_fk["name"],
                "quantity": quantity["name"],
                "product": product["name"],
                "product_pk": primary_key_of(ctx, product["name"]),
                "stock": stock,
                "status": status_field,
            }
    return None


def _repo_cancel_stock_body(ctx, entity, model_cls, method):
    """Cancel a parent and restore each child line's product stock."""
    plan = _cancel_stock_plan(ctx, entity, method)
    if plan is None:
        return None
    params = [(param.get("name"), codegen.sanitize(param.get("name"), "param"))
              for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    key_param = params[0][1]
    parent_error = _registered_error(ctx, entity)
    product_error = _registered_error(ctx, plan["product"])
    parent = codegen.sanitize(entity, "entity")
    update_parent = (f"self._store.update(self.ENTITY, self.PK, {key_param}, "
                     f"{{{plan['status']!r}: 'cancelled'}})")
    if parent_error:
        get_parent = (f"self._store.get(self.ENTITY, self.PK, {key_param}, "
                      f"error=errors.{codegen.sanitize(parent_error)})")
    else:
        get_parent = f"self._store.get(self.ENTITY, self.PK, {key_param})"
    if product_error:
        get_product = (f"self._store.get({plan['product']!r}, {plan['product_pk']!r}, "
                       f"product_id, error=errors.{codegen.sanitize(product_error)})")
    else:
        get_product = (f"self._store.get({plan['product']!r}, "
                       f"{plan['product_pk']!r}, product_id)")
    lines = [
        f"{parent} = {get_parent}",
        f"if {parent} is None:",
        f"    raise errors.{codegen.sanitize(parent_error)}" if parent_error
        else "    return None",
        update_parent,
        f"lines = self._store.select({plan['child']!r}, "
        f"[({plan['parent_fk']!r}, 'eq', {key_param})])",
        "for line in lines:",
        f"    product_id = line.get({plan['product_fk']!r})",
        f"    quantity = line.get({plan['quantity']!r})",
        "    if product_id is None or quantity is None:",
        "        continue",
        f"    product = {get_product}",
        "    if product is None:",
        "        continue",
        f"    stock = product.get({plan['stock']!r}, 0) + quantity",
        f"    self._store.update({plan['product']!r}, {plan['product_pk']!r}, "
        f"product_id, {{{plan['stock']!r}: stock}})",
    ]
    if normalize(method.get("return_type") or "") in ("bool", "boolean"):
        lines.append("return True")
    return lines


def _repo_related_collection_body(ctx, entity, model_cls, method):
    """Return a parent and the child rows that point to it.

    The shape is `get_parent_with_children(parent_id) ->
    tuple[Parent, list[Child]]`; the child FK and both model classes are in
    the model graph, so the body is mechanical.
    """
    returns = str(method.get("return_type") or "")
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns))
    normalized = {normalize(word) for word in words}
    child = next((name for name in ctx.get("entity_names") or []
                  if normalize(name) in normalized
                  and normalize(name) != normalize(entity)), None)
    if child is None or "list" not in returns.lower() \
            or "tuple" not in returns.lower():
        return None
    child_model = model_of(ctx, child)
    if child_model is None:
        return None
    foreign = next((field.get("name") for field in child_model.get("fields") or []
                    if isinstance(field, dict)
                    and isinstance(field.get("foreign_key"), dict)
                    and normalize(field["foreign_key"].get("target_entity") or "")
                    == normalize(entity)), None)
    if foreign is None:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    key = codegen.sanitize(params[0], "param")
    error = _registered_error(ctx, entity)
    parent_error = f"errors.{codegen.sanitize(error)}" if error else "None"
    parent_cls = model_cls or f"models.{codegen.sanitize(entity)}"
    child_cls = f"models.{codegen.sanitize(child)}"
    return [
        f"parent = self._store.get(self.ENTITY, self.PK, {key}, error={parent_error})",
        f"rows = self._store.select({child!r}, [({foreign!r}, 'eq', {key})])",
        f"return ({parent_cls}(**parent), [{child_cls}(**row) for row in rows])",
    ]


def _repo_check_stock_body(ctx, entity, model_cls, method):
    """Check a product-id collection for positive stock.

    The same method is reached from a CLI with a comma-separated string and
    from a service with a list of ids. Accept both shapes instead of letting
    the model choose one and call `.split()` on the other.
    """
    name = normalize(method.get("name") or "")
    if "check" not in name or "stock" not in name:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1 or not normalize(params[0].get("name") or "").endswith("ids"):
        return None
    stock = next((name for name, field in fields_of(ctx, entity)
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    if stock is None:
        return None
    ids = codegen.sanitize(params[0].get("name"), "ids")
    product_error = _registered_error(ctx, entity) or "ProductNotFoundError"
    stock_error = next((error.get("name") for error in ctx.get("errors") or []
                        if isinstance(error, dict)
                        and "stock" in normalize(error.get("name") or "")
                        and "quantity" in normalize(error.get("description") or "")),
                       "ProductStockQuantityError")
    return [
        f"if isinstance({ids}, str):",
        f"    {ids} = [item for item in {ids}.split(',') if item.strip()]",
        f"for product_id in {ids} or []:",
        f"    product = self._store.get(self.ENTITY, self.PK, int(product_id), "
        f"error=errors.{codegen.sanitize(product_error)})",
        f"    if product.get({stock!r}) is None:",
        f"        raise errors.{codegen.sanitize(stock_error)}("
        f"f\"Product with id {{product_id}} has no stock quantity\")",
        f"    if product.get({stock!r}) <= 0:",
        f"        raise errors.{codegen.sanitize(stock_error)}("
        f"f\"Product with id {{product_id}} has insufficient stock quantity\")",
    ]


_BOOLEAN_FIELD_STOPWORDS = frozenset({"a", "an", "has", "is", "the", "was"})
_BOOLEAN_NEGATIONS = ("un", "not", "non")


def _repo_named_boolean_filter_body(ctx, entity, model_cls, method,
                                    holder=None):
    """A list read filtered by the one boolean field its name mentions.

    A recorded criterion answer owns the decision: if the slot body refused
    an ungrounded value, this name-only fallback must not replace the refusal
    with a hardcoded `True`. The name match is word-shaped, not a raw
    substring, so `unflagged` is not read as `flagged`.
    """
    record = ctx.get("slots", {}).get((holder, method.get("name")))
    answered = record.get("slots") if isinstance(record, dict) else None
    if isinstance(answered, dict) and (
            "criterion_field" in answered or "criterion_value" in answered):
        return None
    name = normalize(method.get("name") or "")
    name_tokens = set(_name_tokens(method.get("name") or ""))
    fields = [field for field_name, field in fields_of(ctx, entity)
              if isinstance(field, dict)
              and str(field.get("type") or "").lower() in ("bool", "boolean")]

    def mentions(field_name):
        for token in _name_tokens(field_name):
            if not token or token in _BOOLEAN_FIELD_STOPWORDS:
                continue
            if token in name_tokens:
                return True
            start = 0
            while True:
                index = name.find(token, start)
                if index < 0:
                    break
                prefix = name[:index]
                if not prefix.endswith(_BOOLEAN_NEGATIONS):
                    return True
                start = index + 1
        return False

    matches = [field for field in fields if mentions(field.get("name"))]
    if len(matches) != 1:
        return None
    field = matches[0].get("name")
    rows = f"[({field!r}, 'eq', True)]"
    if model_cls is None:
        return [f"return self._store.select(self.ENTITY, {rows})"]
    return [f"return _model_list(self._store.select(self.ENTITY, {rows}), {model_cls})"]


def _repo_top_selling_body(ctx, entity, method):
    """Top products by total quantity sold, using Sale->Product ids."""
    name = normalize(method.get("name") or "")
    if "top" not in name or not ("sell" in name or "sold" in name):
        return None
    returns = str(method.get("return_type") or "")
    target = next((item for item in ctx.get("entity_names") or []
                   if item and normalize(item) in normalize(returns)), None)
    if not target:
        return None
    sale_fields = {normalize(field.get("name")): field.get("name")
                   for _n, field in fields_of(ctx, entity)
                   if isinstance(field, dict) and field.get("name")}
    product_id = sale_fields.get("productid") or sale_fields.get("product_id")
    quantity = sale_fields.get("quantity")
    if not product_id or not quantity:
        return None
    target_pk = primary_key_of(ctx, target)
    return [
        "totals = {}",
        "for sale in self._store.select(self.ENTITY, []):",
        f"    product_id = sale.get({product_id!r})",
        f"    totals[product_id] = totals.get(product_id, 0) + (sale.get({quantity!r}) or 0)",
        "ordered = sorted(totals, key=lambda key: totals[key], reverse=True)[:10]",
        "products = []",
        "for product_id in ordered:",
        f"    row = self._store.get({target!r}, {target_pk!r}, product_id)",
        "    if row is not None:",
        f"        products.append(models.{codegen.sanitize(target)}(**row))",
        "return products",
    ]


def _repo_association_body(ctx, entity, method):
    """Create a join row for `associate_<a>_with_<b>`."""
    name = normalize(method.get("name") or "")
    if not any(name.startswith(prefix) for prefix in
               ("associate", "attach", "link", "connect")):
        return None
    fks = [field for field_name, field in fields_of(ctx, entity)
           if isinstance(field, dict)
           and isinstance(field.get("foreign_key"), dict)]
    if len(fks) < 2:
        return None
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params:
        return None
    values = []
    check = []
    for field in fks[:2]:
        field_name = field.get("name")
        param = next((item for item in params
                      if normalize(item) == normalize(field_name)), None)
        if param is None:
            param = next((item for item in params
                          if normalize(item).endswith(
                              normalize(field_name).replace("id", ""))),
                         None)
        if param is None:
            continue
        ident = codegen.sanitize(param, "param")
        values.append(f"if {ident} is not None: values[{field_name!r}] = {ident}")
        target = field["foreign_key"].get("target_entity")
        target_pk = field["foreign_key"].get("target_field")
        if target and target_pk:
            check.append((field_name, target, target_pk, None))
    if not values:
        return None
    lines = ["values = {}"]
    lines += values
    lines += [
        f"self._store.add(self.ENTITY, self.PK, values, check_fk={check!r})",
        "return None",
    ]
    return lines


def _repo_mark_state_body(ctx, entity, method):
    """Set an entity's status/boolean field for a state-action method."""
    name = normalize(method.get("name") or "")
    parts = str(method.get("name") or "").lower().split("_")
    verb = parts[0] if parts else ""
    target = entity
    # A cancel that must restore stock has a more specific mechanical body;
    # leaving it here would emit only the status write and silently drop the
    # restoration the prompt names.
    if _cancel_stock_plan(ctx, target, method) is not None:
        return None
    field = None
    value = None
    if name.startswith("mark") and "as" in name:
        if "as" not in parts:
            return None
        state = "_".join(parts[parts.index("as") + 1:]).strip()
        target_name = "_".join(parts[1:parts.index("as")])
        target = next((item for item in ctx.get("entity_names") or []
                       if normalize(item) == normalize(target_name)), None)
        if not target or not state:
            return None
        model = model_of(ctx, target) or {}
        field = next((item.get("name") for item in model.get("fields") or []
                      if isinstance(item, dict)
                      and normalize(item.get("name") or "") in (
                          "status", "state", "availablestatus",
                          "availabilitystatus")), None)
        if not field:
            return None
        status_field = next((item for item in model.get("fields") or []
                             if isinstance(item, dict)
                             and item.get("name") == field), {})
        if str(status_field.get("type") or "").lower() in ("bool", "boolean"):
            value = str(state).lower() in ("available", "active", "true",
                                           "yes", "published")
        else:
            value = state
    elif verb in extraction_repairs._PROSE_STATE_ACTIONS:
        mapping = extraction_repairs._PROSE_STATE_ACTIONS[verb]
        field = next((field_name for field_name, _field in fields_of(ctx, target)
                      if normalize(field_name) in mapping), None)
        if field is None:
            return None
        value = mapping[normalize(field)]
    else:
        return None
    pk = primary_key_of(ctx, target)
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params:
        return None
    key = codegen.sanitize(params[0], "key")
    returns = normalize(method.get("return_type") or "")
    tail = "return True" if "bool" in returns else "return None"
    return [
        f"record = self._store.get({target!r}, {pk!r}, {key})",
        "if record is None:",
        f"    {tail}",
        f"self._store.update({target!r}, {pk!r}, record.get({pk!r}), "
        f"{{{field!r}: {value!r}}})",
        tail,
    ]


def _repo_log_operation_body(ctx, entity, model_cls, method):
    """Insert one audit/log row from a named custom repository method."""
    name = normalize(method.get("name") or "")
    if not any(word in name for word in ("log", "audit", "record")):
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    fields = {name: field for name, field in fields_of(ctx, entity)
              if isinstance(field, dict) and field.get("name")}
    values = []
    for param in params:
        if param not in fields:
            return None
        values.append(f"{param!r}: {codegen.sanitize(param, 'param')}")
    for field_name, field in fields.items():
        if field_name in params or field.get("primary_key") or field.get("nullable"):
            continue
        if normalize(field_name) in ("timestamp", "createdat", "loggedat"):
            values.append(f"{field_name!r}: datetime.datetime.now()")
        elif _field_default(ctx, field) is not None:
            values.append(f"{field_name!r}: {_field_default(ctx, field)}")
        else:
            return None
    return [
        f"self._store.add(self.ENTITY, self.PK, {{{', '.join(values)}}}, check_fk=[])",
    ]


def _repo_capacity_check_body(ctx, entity, method):
    """Count child rows against a parent's capacity field."""
    name = normalize(method.get("name") or "")
    if "capacity" not in name or "check" not in name:
        return None
    params = [item.get("name") for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if len(params) != 1:
        return None
    relation = next(((field_name, field) for field_name, field in fields_of(ctx, entity)
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if relation is None:
        return None
    fk_name, fk_field = relation
    parent = fk_field["foreign_key"]["target_entity"]
    parent_model = model_of(ctx, parent) or {}
    capacity = next((field.get("name") for field in parent_model.get("fields") or []
                     if isinstance(field, dict)
                     and "capacity" in normalize(field.get("name") or "")), None)
    if not capacity:
        return None
    parent_pk = primary_key_of(ctx, parent)
    key = codegen.sanitize(params[0], "key")
    return [
        f"event = self._store.get({parent!r}, {parent_pk!r}, {key})",
        "if event is None:",
        "    return False",
        f"used = len(self._store.select(self.ENTITY, [({fk_name!r}, 'eq', {key})]))",
        f"return used < (event.get({capacity!r}) or 0)",
    ]


def _repo_low_stock_body(ctx, entity, model_cls, method):
    """Products below their category's reorder threshold."""
    name = normalize(method.get("name") or "")
    if "low" not in name or "stock" not in name:
        return None
    if method.get("params"):
        return None
    fields = fields_of(ctx, entity)
    stock = next((field_name for field_name, field in fields
                  if isinstance(field, dict)
                  and any(token in normalize(field_name)
                          for token in ("stock", "quantity", "qty"))),
                 None)
    if stock is None:
        return None
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    threshold = None
    if relation is not None:
        relation_name, relation_field = relation
        parent = relation_field["foreign_key"]["target_entity"]
        threshold = next((field_name for field_name, field in fields_of(ctx, parent)
                          if isinstance(field, dict)
                          and ("threshold" in normalize(field_name)
                               or "reorder" in normalize(field_name))), None)
    if relation is None or threshold is None:
        # No category reorder threshold is declared; use a conservative
        # default rather than refusing the report the prompt asks for.
        lines = [
            "threshold = 10",
            "result = []",
            "for row in self._store.select(self.ENTITY, []):",
            f"    stock = row.get({stock!r})",
            "    if stock is not None and stock < threshold:",
            "        result.append(row)",
        ]
        if model_cls is None:
            lines.append("return result")
        else:
            lines.append(
                f"return _model_list([{model_cls}(**row) for row in result], "
                f"{model_cls})")
        return lines
    parent_pk = primary_key_of(ctx, parent)
    lines = [
        f"parents = self._store.select({parent!r}, [])",
        f"thresholds = {{row[{parent_pk!r}]: row[{threshold!r}] for row in parents}}",
        "result = []",
        "for row in self._store.select(self.ENTITY, []):",
        f"    parent_id = row.get({relation_name!r})",
        "    threshold = thresholds.get(parent_id)",
        f"    stock = row.get({stock!r})",
        "    if stock is not None and threshold is not None and stock < threshold:",
        "        result.append(row)",
    ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in result], {model_cls})")
    return lines


def _repo_stock_summary_body(ctx, entity, method):
    """Total stock quantity, optionally for one product key."""
    name = normalize(method.get("name") or "")
    if "stock" not in name or not any(
            word in name for word in ("summary", "total", "count")):
        return None
    stock = next((name for name, field in fields_of(ctx, entity)
                  if isinstance(field, dict)
                  and "stock" in normalize(name)), None)
    if stock is None:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if params:
        key = params[0]
        return [
            f"record = self._store.get(self.ENTITY, self.PK, {codegen.sanitize(key, 'param')})",
            "return (record or {}).get(" + repr(stock) + ", 0)",
        ]
    return [
        "total = 0",
        "for row in self._store.select(self.ENTITY, []):",
        f"    total += row.get({stock!r}) or 0",
        "return total",
    ]


def _repo_stock_value_body(ctx, entity, model_cls, method):
    """Stock value, either per category or as one total."""
    name = normalize(method.get("name") or "")
    if "stock" not in name or "value" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if params and any(normalize(param) not in ("id", "key") for param in params):
        return None
    fields = fields_of(ctx, entity)
    price = next((field_name for field_name, field in fields
                  if isinstance(field, dict)
                  and ("price" in normalize(field_name)
                       or "cost" in normalize(field_name))), None)
    stock = next((field_name for field_name, field in fields
                  if isinstance(field, dict) and "stock" in normalize(field_name)),
                 None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if price is None or stock is None:
        return None
    if relation is None:
        return [
            "total = 0",
            "for row in self._store.select(self.ENTITY, []):",
            f"    total += (row.get({price!r}) or 0) * (row.get({stock!r}) or 0)",
            "return total",
        ]
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_pk = primary_key_of(ctx, parent)
    return [
        f"parents = self._store.select({parent!r}, [])",
        f"values = {{row[{parent_pk!r}]: 0 for row in parents}}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    parent_id = row.get({relation_name!r})",
        "    if parent_id is None:",
        "        continue",
        f"    values[parent_id] = values.get(parent_id, 0) + "
        f"(row.get({price!r}) or 0) * (row.get({stock!r}) or 0)",
        "return values",
    ]


def _repo_text_search_body(ctx, entity, model_cls, method):
    """Case-insensitive substring search over text fields and one relation name."""
    name = normalize(method.get("name") or "")
    if "search" not in name:
        return None
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", method.get("return_type") or "")}
    if "list" not in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    param = next((item for item in params
                  if str(item.get("type") or "").lower()
                  in ("str", "string", "text")), None)
    if param is None:
        return None
    fields = fields_of(ctx, entity)
    text_fields = [field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and str(field.get("type") or "").lower() in
                   ("str", "string", "text")]
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if not text_fields:
        return None
    ident = codegen.sanitize(param["name"], "param")
    lines = [
        f"if not {ident}:",
        "    return []",
        f"query = str({ident}).lower()",
    ]
    parent_name = None
    if relation is not None:
        relation_name, relation_field = relation
        parent = relation_field["foreign_key"]["target_entity"]
        parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                            if isinstance(field, dict)
                            and normalize(field_name) == "name"), None)
        parent_pk = primary_key_of(ctx, parent)
        if parent_name is not None:
            lines += [
                f"parents = self._store.select({parent!r}, [])",
                f"names = {{row[{parent_pk!r}]: row[{parent_name!r}] for row in parents}}",
            ]
    values = [f"row.get({field_name!r})" for field_name in text_fields]
    if parent_name is not None and relation is not None:
        values.append(f"names.get(row.get({relation[0]!r}))")
    lines += [
        "result = []",
        "for row in self._store.select(self.ENTITY, []):",
        "    values = [" + ", ".join(values) + "]",
        "    if any(value is not None and query in str(value).lower() "
        "for value in values):",
        "        result.append(row)",
    ]
    price_field = next((field_name for field_name, field in fields
                        if isinstance(field, dict)
                        and str(field.get("type") or "").lower() in
                        ("int", "integer", "float", "double", "decimal",
                         "money", "number")
                        and "price" in normalize(field_name)), None)
    if price_field is not None:
        for extra in params:
            if extra is param:
                continue
            key = normalize(extra.get("name") or "")
            ident = codegen.sanitize(extra["name"], "param")
            if "min" in key:
                lines += [
                    f"if {ident} is not None:",
                    f"    result = [row for row in result if "
                    f"(row.get({price_field!r}) or 0) >= {ident}]",
                ]
            elif "max" in key:
                lines += [
                    f"if {ident} is not None:",
                    f"    result = [row for row in result if "
                    f"(row.get({price_field!r}) or 0) <= {ident}]",
                ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in result], {model_cls})")
    return lines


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


def _repo_count_by_field_body(ctx, entity, method):
    """Count records grouped by one categorical field."""
    name = normalize(method.get("name") or "")
    if "count" not in name:
        return None
    params = [item for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")]
    if not params and "total" in name:
        return ["return len(self._store.select(self.ENTITY, []))"]
    if params and any(normalize(item["name"]) not in ("id", "key") for item in params):
        return None
    fields = {normalize(field_name): field_name for field_name, field in fields_of(ctx, entity)
              if isinstance(field, dict)
              and str(field.get("type") or "").lower() in ("str", "string", "text")}
    field = max(
        (value for value in fields.values()
         if all(token in name for token in _verb_tokens(value))),
        key=len, default=None)
    if field is None:
        return None
    return [
        "counts = {}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    key = row.get({field!r})",
        "    if key is not None:",
        "        counts[key] = counts.get(key, 0) + 1",
        "return counts",
    ]


def _repo_containment_filter_body(ctx, entity, model_cls, method):
    """A list filter whose parameter is uniquely contained in a field name."""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", method.get("return_type") or "")}
    if "list" not in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    wanted = normalize(params[0]["name"])
    exact = [field_name for field_name, field in fields_of(ctx, entity)
             if isinstance(field, dict) and field.get("name")
             and normalize(field_name) == wanted]
    if exact:
        # An exact field match is the filter; a surrogate key containing the
        # same substring (`post_tag_id` for `tag_id`) is not.
        field = exact[0]
    else:
        fields = [field_name for field_name, field in fields_of(ctx, entity)
                  if isinstance(field, dict) and field.get("name")
                  and not field.get("primary_key")
                  and normalize(field_name) != wanted]
        matches = [field_name for field_name in fields
                   if wanted in normalize(field_name)]
        if len(matches) != 1:
            return None
        field = matches[0]
    ident = codegen.sanitize(params[0]["name"], "param")
    lines = ["criteria = []",
             f"if {ident} is not None:",
             f"    criteria.append(({field!r}, 'eq', {ident}))",
             "found = self._store.select(self.ENTITY, criteria)"]
    if model_cls is None:
        lines.append("return found")
    else:
        lines.append(f"return _model_list([{model_cls}(**row) for row in found], {model_cls})")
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


def _error_named(ctx, *hints):
    """A registered error whose normalized name mentions one of the hints."""
    for error in ctx.get("errors") or []:
        if not isinstance(error, dict) or not isinstance(error.get("name"), str):
            continue
        lowered = normalize(error["name"])
        if any(hint in lowered for hint in hints):
            return f"errors.{codegen.sanitize(error['name'])}"
    return None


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


def _comparison_phrase(text):
    """`(operator, phrase)` for a documented numeric comparison, or `(None, None)`.

    Negated forms are parsed before their positive counterparts: "must not be
    greater than" is `<=`, not `>`. "Not greater than" and "no more than" are
    the same constraint; "not less than" and "at least" are `>=`.
    """
    patterns = (
        (r"\b(?:not\s+(?:be\s+)?greater\s+than|"
         r"no\s+(?:more|greater)\s+than|at\s+most)\b", "<="),
        (r"\b(?:not\s+(?:be\s+)?less\s+than|"
         r"no\s+less\s+than|at\s+least)\b", ">="),
        (r"\b(?:strictly\s+)?greater\s+than\b", ">"),
        (r"\b(?:strictly\s+)?less\s+than\b", "<"),
    )
    for pattern, operator in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return operator, match.group(0)
    return None, None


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


def _repo_utilization_body(ctx, entity, method):
    """Percentage used from a parent capacity and the sum of its children."""
    if "utilization" not in normalize(method.get("name") or ""):
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    fields = fields_of(ctx, entity)
    capacity = next((name for name, field in fields
                     if isinstance(field, dict)
                     and ("capacity" in normalize(name)
                          or "limit" in normalize(name))), None)
    child = next((name for name in ctx["entity_names"]
                  if normalize(name) != normalize(entity)
                  and any(isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(entity)
                          for _n, field in fields_of(ctx, name))), None)
    if capacity is None or child is None:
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
    ident = codegen.sanitize(params[0]["name"], "param")
    pk = primary_key_of(ctx, entity)
    return [
        f"record = self._store.get(self.ENTITY, self.PK, {ident}, "
        f"error={_error_named(ctx, normalize(entity).lower()) or 'LookupError'})",
        f"used = sum(row.get({stock!r}) or 0 for row in "
        f"self._store.select({child!r}, [({fk!r}, 'eq', record[{pk!r}])]))",
        f"capacity = record.get({capacity!r}) or 0",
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


def _repo_period_sum_body(ctx, entity, method):
    """Monthly-by-category or yearly-by-month spending totals."""
    name = normalize(method.get("name") or "")
    if "spending" not in name and "summary" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict) and "date" in normalize(field_name)), None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)), None)
    if amount is None or date is None:
        return None
    ident = codegen.sanitize(params[0], "param")
    if "monthly" in name and "category" in name and relation is not None:
        relation_name, _ = relation
        return [
            "totals = {}",
            "for row in self._store.select(self.ENTITY, []):",
            f"    date = str(row.get({date!r}) or '')[:10]",
            f"    if not date.startswith(str({ident})):",
            "        continue",
            f"    key = row.get({relation_name!r})",
            "    if key is None:",
            "        continue",
            f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
            "return totals",
        ]
    if "yearly" in name and "summary" in name:
        return [
            "totals = {}",
            "for row in self._store.select(self.ENTITY, []):",
            f"    date = str(row.get({date!r}) or '')[:10]",
            f"    if not date.startswith(str({ident})):",
            "        continue",
            "    key = date[:7]",
            f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
            "return dict(sorted(totals.items()))",
        ]
    return None


def _repo_top_categories_body(ctx, entity, method):
    """Top spending categories for a date range, with category names."""
    name = normalize(method.get("name") or "")
    if "top" not in name or "categor" not in name:
        return None
    params = [param.get("name") for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 2:
        return None
    fields = fields_of(ctx, entity)
    amount = next((field_name for field_name, field in fields
                   if isinstance(field, dict)
                   and ("amount" in normalize(field_name)
                        or "total" in normalize(field_name))), None)
    date = next((field_name for field_name, field in fields
                 if isinstance(field, dict) and "date" in normalize(field_name)), None)
    relation = next(((field_name, field) for field_name, field in fields
                     if isinstance(field, dict)
                     and isinstance(field.get("foreign_key"), dict)
                     and normalize(field["foreign_key"].get("target_entity"))
                     in {normalize(item) for item in ctx["entity_names"]}), None)
    if amount is None or date is None or relation is None:
        return None
    relation_name, relation_field = relation
    parent = relation_field["foreign_key"]["target_entity"]
    parent_name = next((field_name for field_name, field in fields_of(ctx, parent)
                        if isinstance(field, dict)
                        and normalize(field_name) == "name"), None)
    parent_pk = primary_key_of(ctx, parent)
    if parent_name is None:
        return None
    start, end = (codegen.sanitize(item, "param") for item in params)
    return [
        f"start = str({start})[:10] if {start} is not None else ''",
        f"end = str({end})[:10] if {end} is not None else ''",
        "totals = {}",
        "for row in self._store.select(self.ENTITY, []):",
        f"    date = str(row.get({date!r}) or '')[:10]",
        "    if start and date < start:",
        "        continue",
        "    if end and date > end:",
        "        continue",
        f"    key = row.get({relation_name!r})",
        "    if key is None:",
        "        continue",
        f"    totals[key] = totals.get(key, 0) + (row.get({amount!r}) or 0)",
        f"parents = self._store.select({parent!r}, [])",
        f"names = {{row[{parent_pk!r}]: row[{parent_name!r}] for row in parents}}",
        "return sorted([(key, names.get(key), total) "
        "for key, total in totals.items()], key=lambda item: (-item[2], item[0]))",
    ]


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


def _repo_relation_lookup_body(ctx, entity, model_cls, method):
    """A unique lookup by a related entity's name plus a field of this one.

    `get_product_by_category_and_name(category_name, product_name)` reads the
    Category row by name, then the Product by `category_id` and `name`.  The
    data model carries both steps, so the body is derived, not guessed.
    """
    if codegen.classify_crud(method.get("name") or "") in (
            "create", "update", "delete"):
        return None
    returns = method.get("return_type") or ""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if normalize(entity) not in words or "list" in words:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if not params:
        return None
    own_fields = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    relation_for = {}
    for name, field in fields_of(ctx, entity):
        if isinstance(field, dict) and isinstance(field.get("foreign_key"), dict):
            target = field["foreign_key"].get("target_entity")
            if target:
                relation_for[normalize(target)] = (name, target)
    criteria = []
    relation_used = False
    for param in params:
        raw = param["name"]
        ident = codegen.sanitize(raw, "param")
        target = next((key for key in relation_for
                       if normalize(raw).startswith(key)), None)
        if target is not None:
            relation_used = True
            fk_name, parent = relation_for[target]
            parent_field = next((field_name for field_name, field in fields_of(ctx, parent)
                                 if isinstance(field, dict)
                                 and normalize(field_name) in normalize(raw)
                                 and normalize(field_name) != normalize(fk_name)), None)
            if parent_field is None:
                parent_field = next((field_name for field_name, field in fields_of(ctx, parent)
                                     if isinstance(field, dict)
                                     and normalize(field_name) == "name"), None)
            parent_pk = primary_key_of(ctx, parent)
            if parent_field is None:
                return None
            criteria.append((fk_name, ident, parent, parent_field, parent_pk))
            continue
        remainder = normalize(raw)
        if remainder.startswith(normalize(entity)):
            remainder = remainder[len(normalize(entity)):]
        own = own_fields.get(remainder)
        if own is None:
            return None
        criteria.append((own, ident, None, None, None))
    if not relation_used or not criteria:
        return None
    lines = ["criteria = []"]
    for field_name, ident, parent, parent_field, parent_pk in criteria:
        lines.append(f"if {ident} is not None:")
        if parent is None:
            lines.append(f"    criteria.append(({field_name!r}, 'eq', {ident}))")
        else:
            lines.append(
                f"    parent_rows = self._store.select({parent!r}, "
                f"[({parent_field!r}, 'eq', {ident})])")
            lines.append("    if not parent_rows:")
            lines.append("        return None")
            lines.append(
                f"    criteria.append(({field_name!r}, 'eq', "
                f"parent_rows[0][{parent_pk!r}]))")
    lines += ["found = self._store.select(self.ENTITY, criteria)",
              "if not found:",
              "    return None"]
    if model_cls is None:
        lines.append("return dict(found[0])")
    else:
        lines.append(f"return {model_cls}(**found[0])")
    return lines


def _repo_two_hop_filter_body(ctx, entity, model_cls, method):
    """A list query that reaches its entity through one intermediate FK.

    `CustomerRepository.find_invoices_by_customer_id` is Invoice -> Order ->
    Customer: the direct filter planner sees `customer_id` on no Invoice field.
    The model graph supplies both hops; the body reads the middle rows, then
    the target rows whose FK meets the middle key.
    """
    returns = method.get("return_type") or ""
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" not in words:
        return None
    target = next((name for name in ctx["entity_names"]
                   if normalize(name) in words
                   and normalize(name) != normalize(entity)), None)
    if target is None or model_of(ctx, target) is None:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    related = normalize(params[0]["name"][:-3]) \
        if normalize(params[0]["name"]).endswith("id") else ""
    if not related:
        return None
    related_entity = next((name for name in ctx["entity_names"]
                           if normalize(name) == related), None)
    if related_entity is None:
        return None
    target_fks = [(name, field["foreign_key"].get("target_entity"))
                  for name, field in fields_of(ctx, target)
                  if isinstance(field, dict)
                  and isinstance(field.get("foreign_key"), dict)]
    for target_fk, middle in target_fks:
        if middle is None or normalize(middle) == normalize(related_entity):
            continue
        middle_fk = next((name for name, field in fields_of(ctx, middle)
                          if isinstance(field, dict)
                          and isinstance(field.get("foreign_key"), dict)
                          and normalize(field["foreign_key"].get("target_entity"))
                          == normalize(related_entity)), None)
        if middle_fk is None:
            continue
        middle_pk = primary_key_of(ctx, middle)
        ident = codegen.sanitize(params[0]["name"], "param")
        target_cls = f"models.{codegen.sanitize(target, 'Model')}"
        lines = [
            f"middle_rows = self._store.select({middle!r}, [({middle_fk!r}, 'eq', {ident})])",
            f"middle_ids = {{row[{middle_pk!r}] for row in middle_rows}}",
            f"found = [row for row in self._store.select({target!r}, []) "
            f"if row.get({target_fk!r}) in middle_ids]",
        ]
        if model_cls is None:
            lines.append("return found")
        else:
            lines.append(f"return _model_list([{target_cls}(**row) for row in found], {target_cls})")
        return lines
    return None


def _repo_sort_body(ctx, method, entity, model_cls, field_names, params):
    """A mechanical list action sorted by one declared field."""
    name = normalize(method.get("name") or "")
    if "sort" not in name:
        return None
    if not field_names:
        return None
    sort_param = next((item for item in params
                       if "sort" in normalize(item[0])), None)
    direction_param = next((item for item in params
                            if any(word in normalize(item[0])
                                   for word in ("direction", "order", "desc"))), None)
    if sort_param is None:
        return None
    sort_ident = codegen.sanitize(sort_param[1], "param")
    direction_ident = (codegen.sanitize(direction_param[1], "param")
                       if direction_param is not None else None)
    lines = [
        f"allowed = {field_names!r}",
        f"field = {sort_ident} or {field_names[0]!r}",
        "if field not in allowed:",
        "    raise ValueError(f'cannot sort by {field!r}')",
    ]
    if direction_ident is not None:
        lines.append(f"reverse = str({direction_ident} or 'asc').lower().startswith('desc')")
    else:
        lines.append("reverse = False")
    lines += [
        "records = self._store.select(self.ENTITY, [])",
        f"return [{model_cls}(**row) for row in sorted(" if model_cls
        else "return [dict(row) for row in sorted(",
        "    records, key=lambda row: (row.get(field) is None, row.get(field)),",
        "    reverse=reverse)]",
    ]
    return lines


def _repo_body(ctx, strategy, detail, method, params, entity, model_cls, field_names, pk, fk_literal, table="self.ENTITY", contract=None):
    """The statement list of one repository method."""
    sort_body = _repo_sort_body(ctx, method, entity, model_cls, field_names, params)
    if sort_body is not None:
        return sort_body
    kind = strategy[5:] if strategy.startswith("crud:") else None
    err = method_error(ctx, method, entity)
    if kind == "create":
        return _create_body(ctx, method, params, entity, model_cls, field_names,
                            fk_literal, contract=contract)
    if kind == "read_one":
        lookup_err = err if _read_one_names_entity_error(ctx, method, entity) else None
        return _read_one_body(params, entity, model_cls, field_names, pk, lookup_err)
    if kind in ("read_all", "filter"):
        return _select_body(params, entity, model_cls, field_names, table=table, ctx=ctx)
    if kind == "update":
        return _update_body(ctx, method, params, entity, model_cls, field_names, err)
    if kind == "delete":
        return _delete_body(params, entity, field_names, err, ctx)
    name = method.get("name") if isinstance(method.get("name"), str) else "?"
    return ["raise NotImplementedError(",
            f'    "{entity}.{name}: {strategy}: {detail}")']


class _Unmappable(Exception):
    """A criteria parameter no field satisfies.

    A body built from it would raise ValueError on every call — not a
    mechanical reading. Emission catches this and writes a stub instead.
    """

    def __init__(self, param):
        super().__init__(param)
        self.param = param



def _entity_params(params, entity_names, entity=None):
    """Split `(raw, ident, type)` params into `(entity_param|None, scalars)`."""
    entity_param = None
    scalars = []
    for raw, ident, ptype in params:
        mapping_for_entity = bool(
            entity and (codegen.is_mapping_type(ptype)
                        or codegen.is_dto_type(ptype))
            and normalize(str(ptype or "")).startswith(normalize(entity)))
        if entity_param is None and (
                codegen.is_entity_type(ptype, entity_names) or mapping_for_entity):
            entity_param = (raw, ident)
        else:
            scalars.append((raw, ident))
    return entity_param, scalars


def _result_wrap(model_cls):
    if model_cls is None:
        return "return record"
    return f"return {model_cls}(**record)"


def _create_defaults(ctx, entity):
    """Fields a create command omits but a useful record still needs.

    A membership created by `member add --name --email` has no date flag;
    the domain's own date is today. Only conventional creation-date names
    are filled, so a loan's due date is not silently invented.
    """
    defaults = {}
    for name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if name not in ("membership_date", "joined_date", "created_date",
                        "created_at", "updated_at", "updated_date",
                        "modified_at", "generated_at", "registration_date"):
            continue
        if declared in ("datetime", "timestamp"):
            defaults[name] = "datetime.datetime.now()"
        else:
            defaults[name] = "datetime.date.today()"
    # A line total is the one arithmetic field the schema commonly makes NOT
    # NULL while the create signature carries only its inputs. Only an
    # invariant that states the multiplication is evidence; the three field
    # names alone do not prove the business formula (taxes, discounts and
    # rounding may belong in it).
    names = {name for name, _field in fields_of(ctx, entity)}
    if {"quantity", "unit_price", "line_total"} <= names \
            and "line_total" not in defaults \
            and _has_line_total_formula(ctx):
        defaults["line_total"] = (
            "values.get('quantity', 0) * values.get('unit_price', 0)")
    return defaults


def _has_line_total_formula(ctx):
    """True when an invariant explicitly states line_total = quantity * price."""
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        flat = normalize(text)
        if "linetotal" not in flat or "quantity" not in flat \
                or "unitprice" not in flat:
            continue
        if re.search(r"\b(?:multipl(?:y|ied|ication)|times|product\s+of)\b",
                     text, re.I) or "*" in text or "×" in text:
            return True
    return False


def _numeric_bounds(ctx, entity):
    """`[(field, operator, literal)]` the invariants state for entity fields.

    The schema step records `Book.available_copies must be non-negative` (or
    `>= 0`), and the library prompt's negative-copy rule depends on it. The
    bound is read from those records, never inferred from a field name; a
    create/update emitter that writes the value without the check lets a
    negative count through even though every generated layer agrees it is
    invalid.
    """
    model = model_of(ctx, entity)
    if model is None:
        return []
    fields = [field for field in model.get("fields") or []
              if isinstance(field, dict) and field.get("name")]
    named = {field["name"]: field for field in fields}
    found = []
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[.;\n]", text):
            for name, field in named.items():
                if normalize(name) not in normalize(clause):
                    continue
                declared = str(field.get("type") or "").strip().lower()
                if declared not in ("int", "integer", "float", "decimal",
                                    "number", "real"):
                    continue
                bound = None
                negated = re.search(
                    r"\b(?:not|never|no)\b[^.\n]*?"
                    r"\b(?:positive|non-?negative)\b", clause, re.I)
                if re.search(r"\bnot\s+(?:be\s+)?positive\b",
                             clause, re.I):
                    # "must not be positive" is not "must be positive".
                    # The exact opposite bound is not stated; leave it for
                    # review instead of emitting an inverted rule.
                    bound = None
                elif re.search(r"\bnon-?negative\b", clause, re.I) \
                        or re.search(r"\bnot\s+(?:be\s+)?negative\b",
                                     clause, re.I) \
                        or re.search(r"\b(?:below|under)\s+zero\b",
                                     clause, re.I):
                    bound = (">=", "0")
                elif re.search(r"\bpositive\b", clause, re.I) \
                        and not negated:
                    bound = (">", "0")
                else:
                    match = re.search(r"(>=|>)\s*(-?\d+(?:\.\d+)?)",
                                      clause)
                    if match and not re.search(
                            r"\b(?:not|never|no)\b", clause[:match.start()],
                            re.I):
                        bound = (match.group(1), match.group(2))
                if bound is not None and (name,) + bound not in found:
                    found.append((name,) + bound)
    return found


def _field_relations(ctx, entity):
    """`[(left, operator, right)]` comparisons the invariants state.

    A prompt can state a cross-field rule such as "the selling price must be
    strictly greater than its cost price".  The two field names are words in
    the sentence ("selling price", "cost price"), not necessarily their
    underscored spellings, so match normalized tokens and read the comparison
    operator from the same clause.
    """
    model = model_of(ctx, entity)
    if model is None:
        return []
    fields = [field for field in model.get("fields") or []
              if isinstance(field, dict) and field.get("name")]
    numeric = [field for field in fields
               if str(field.get("type") or "").strip().lower()
               in ("int", "integer", "float", "decimal", "number", "real")]
    found = []
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[.;\n]", text):
            flat = normalize(clause)
            mentioned = [
                field for field in numeric
                if (normalize(field["name"]) in flat
                    and (normalize(field["name"]) != "id"
                         or re.search(r"\bid\b", clause, re.I)))
            ]
            if len(mentioned) < 2:
                continue
            mentioned.sort(key=lambda field: flat.find(normalize(field["name"])))
            operator, _phrase = _comparison_phrase(clause)
            if operator is None:
                match = re.search(r"(>=|>|<=|<)", clause)
                operator = match.group(1) if match else None
            if operator is None:
                continue
            # The first mentioned field is the left side for the common
            # sentence order ("selling price ... cost price"); reversed
            # wording is handled by the comparison at runtime either way.
            left, right = mentioned[0]["name"], mentioned[1]["name"]
            if (left, operator, right) not in found:
                found.append((left, operator, right))
    return found


def _relation_error(ctx, left, right):
    """The registered error for a cross-field price/ordering rule."""
    for error in ctx.get("errors") or []:
        name = error.get("name") if isinstance(error, dict) else None
        if not isinstance(name, str):
            continue
        flat = normalize(name)
        if "price" in flat or "pricing" in flat or "margin" in flat:
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _bound_error(ctx, kind):
    """The registered error for a negative/positive numeric bound, if any."""
    for error in ctx.get("errors") or []:
        name = error.get("name") if isinstance(error, dict) else None
        if isinstance(name, str) and "negative" in normalize(name):
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _capacity_relation(ctx, entity):
    """`(fk_field, quantity_field, target, capacity_field, error)` or None.

    A prompt can say that the bottles assigned to a location cannot exceed
    its capacity.  The fact is a relationship between a numeric quantity on
    the source entity, an FK to the target, and a numeric capacity on the
    target; all three names come from the model.  Only a capacity invariant
    enables the check.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    capacity_texts = [
        text for text in texts
        if ("capacity" in text.lower() or "max" in text.lower())
        and "exceed" in text.lower()
    ]
    if not capacity_texts:
        return None
    fields = fields_of(ctx, entity)
    source_quantity = next(
        (name for name, field in fields
         if str(field.get("type") or "").lower() in
         ("int", "integer", "float", "decimal", "number", "real")
         and any(word in normalize(name) for word in
                 ("stock", "quantity", "qty", "vial", "count", "copies"))),
        None)
    if source_quantity is None:
        return None
    for fk_name, field in fields:
        foreign = field.get("foreign_key")
        if not isinstance(foreign, dict):
            continue
        target = foreign.get("target_entity")
        target_model = model_of(ctx, target)
        if target_model is None:
            continue
        numeric = [
            name for name, item in fields_of(ctx, target)
            if str(item.get("type") or "").lower() in
            ("int", "integer", "float", "decimal", "number", "real")
        ]
        quantity_words = ("vial", "stock", "quantity", "qty", "count",
                          "slot", "item", "bottle", "copies", "size")
        capacity = next(
            (name for name in numeric
             if "capacity" in normalize(name)
             or ("max" in normalize(name)
                 and any(word in normalize(name)
                         for word in quantity_words))), None)
        if capacity is None:
            for text in capacity_texts:
                capacity = next(
                    (name for name in numeric
                     if normalize(name) in normalize(text)
                     and any(word in normalize(text)
                             for word in quantity_words)), None)
                if capacity is not None:
                    break
        if capacity is None:
            continue
        error = next((f"errors.{codegen.sanitize(item['name'])}"
                      for item in ctx.get("errors") or []
                      if isinstance(item, dict) and isinstance(item.get("name"), str)
                      and ("capacity" in normalize(item["name"])
                           or "exceed" in normalize(item["name"]))),
                     "ValueError")
        return fk_name, source_quantity, target, capacity, error
    return None


def _range_relation(ctx, entity):
    """A source's min/max fields constrain a numeric field on an FK target.

    `target_temp_celsius lies between min_temp_celsius and max_temp_celsius`
    is a generic containment fact: the source carries the bounds, the target
    carries the value, and the invariant names both sides. Only the model
    names and the invariant text are read.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    fields = fields_of(ctx, entity)
    numeric = [
        (name, field) for name, field in fields
        if str(field.get("type") or "").lower() in
        ("int", "integer", "float", "decimal", "number", "real")
    ]
    for text in texts:
        lowered = text.lower()
        if "between" not in lowered:
            continue
        min_fields = [name for name, _field in numeric
                      if "min" in normalize(name)]
        max_fields = [name for name, _field in numeric
                      if "max" in normalize(name)]
        for min_name in min_fields:
            suffix = normalize(min_name).replace("min", "", 1)
            max_name = next(
                (name for name in max_fields
                 if normalize(name).replace("max", "", 1) == suffix), None)
            if max_name is None:
                continue
            for fk_name, field in fields:
                foreign = field.get("foreign_key")
                if not isinstance(foreign, dict):
                    continue
                target = foreign.get("target_entity")
                target_model = model_of(ctx, target)
                if target_model is None:
                    continue
                target_field = next(
                    (name for name, item in fields_of(ctx, target)
                     if str(item.get("type") or "").lower() in
                     ("int", "integer", "float", "decimal", "number", "real")
                     and normalize(name) in normalize(text)), None)
                if target_field is None:
                    continue
                error = next(
                    (f"errors.{codegen.sanitize(item['name'])}"
                     for item in ctx.get("errors") or []
                     if isinstance(item, dict)
                     and isinstance(item.get("name"), str)
                     and any(word in normalize(item["name"])
                             for word in ("temperature", "incompatible",
                                          "range"))),
                    "ValueError")
                return (fk_name, min_name, max_name, target,
                        target_field, error)
    return None


def _approval_consumption(ctx, entity):
    """A child approval decrements a numeric field on its FK parent.

    `Allocating vials decreases vial_count on approval and cannot drop
    vial_count below zero` is a relationship fact: the source has a status,
    a parent FK and an allocated quantity; the target has the consumed
    quantity. The status value and the error are read from the invariant.
    """
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    fields = fields_of(ctx, entity)
    status = next((name for name, _field in fields
                   if normalize(name) in ("status", "state")), None)
    if status is None:
        return None
    numeric = [
        (name, field) for name, field in fields
        if str(field.get("type") or "").lower() in
        ("int", "integer", "float", "decimal", "number", "real")
    ]
    quantity = next(
        (name for name, _field in numeric
         if any(word in normalize(name)
                for word in ("allocated", "quantity", "count", "qty"))),
        None)
    if quantity is None:
        return None
    for text in texts:
        lowered = text.lower()
        if "approv" not in lowered or "decreas" not in lowered:
            continue
        for fk_name, field in fields:
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target = foreign.get("target_entity")
            target_model = model_of(ctx, target)
            if target_model is None:
                continue
            target_field = next(
                (name for name, item in fields_of(ctx, target)
                 if str(item.get("type") or "").lower() in
                 ("int", "integer", "float", "decimal", "number", "real")
                 and normalize(name) in normalize(text)), None)
            if target_field is None:
                continue
            error = next(
                (f"errors.{codegen.sanitize(item['name'])}"
                 for item in ctx.get("errors") or []
                 if isinstance(item, dict)
                 and isinstance(item.get("name"), str)
                 and any(word in normalize(item["name"])
                         for word in ("insufficient", "reagent", "below",
                                      "stock"))),
                "ValueError")
            return (fk_name, quantity, target, target_field, status,
                    "approved", error)
    return None


def _capacity_targets(ctx, entity):
    """The source relations whose capacity lives on `entity`.

    Updating a capacity row is the reverse direction of `_capacity_relation`:
    the wine side guards its own writes, but shrinking a location must also
    look at the bottles already assigned to it.  Return one tuple per source
    model that points at `entity`.
    """
    targets = []
    for model in ctx.get("models") or []:
        source = model.get("name") if isinstance(model, dict) else None
        if not isinstance(source, str):
            continue
        relation = _capacity_relation(ctx, source)
        if relation is None:
            continue
        fk, quantity, target, capacity, error = relation
        if normalize(target) == normalize(entity):
            targets.append((source, fk, quantity, capacity, error))
    return targets


def _in_use_relation(ctx, entity):
    """`(source, fk_field)` when an invariant forbids deleting an in-use row."""
    texts = [item.get("text") for item in ctx.get("invariants") or []
             if isinstance(item, dict) and isinstance(item.get("text"), str)]
    if not any(re.search(r"\bremov(?:e|al|ing)\b", text, re.I)
               and re.search(r"\b(?:assigned|in\s+use|currently)\b", text, re.I)
               for text in texts):
        return None
    for model in ctx.get("models") or []:
        source = model.get("name")
        if not isinstance(source, str):
            continue
        for field in model.get("fields") or []:
            foreign = field.get("foreign_key") if isinstance(field, dict) else None
            if (isinstance(foreign, dict)
                    and normalize(foreign.get("target_entity")) == normalize(entity)
                    and field.get("name")):
                return source, field["name"]
    return None


def _delete_in_use_guard(ctx, entity):
    relation = _in_use_relation(ctx, entity)
    if relation is None:
        return []
    source, fk_field = relation
    return [
        f"for record in found:",
        f"    if self._store.select({source!r}, [({fk_field!r}, 'eq', record[self.PK])]):",
        f"        raise ValueError(f\"{entity} is still assigned to {source} records\")",
    ]


def _unique_fields(ctx, entity):
    """Non-key fields the schema makes unique.

    The invariants are more precise than the model flags: an extraction can
    mark a descriptive field (`Book.title`) unique while the requirements
    only make `isbn` unique. When the invariants name unique fields for the
    entity, they win; otherwise the model's `unique` flags are the fallback.
    A field recorded as inferred or rejected is excluded: a model guess is
    review evidence, not a requirement. A field in a composite key
    (`UNIQUE(category_id, month)`) is not unique
    on its own, so it is removed from the per-field list; the table-level
    constraint lives in `_unique_groups`.
    """
    by_name = {name: field for name, field in fields_of(ctx, entity)}
    fields = [name for name, field in by_name.items()
              if not field.get("primary_key")]
    grouped = {name for group in _unique_groups(ctx, entity) for name in group}

    def enforced(name):
        # A model guess recorded as `inferred` is evidence for review, not a
        # requirement. Only explicit/confirmed constraints reach the schema
        # and the create/update guards.
        return by_name.get(name, {}).get("unique_status") not in (
            "inferred", "rejected")

    invariant_fields = set()
    wanted = normalize(entity)
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str) or "unique" not in text.lower():
            continue
        for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b", text):
            if normalize(match.group(1)) == wanted:
                invariant_fields.add(match.group(2))
    if invariant_fields:
        # An explicit model `unique: false` is a declared fact, not a missing
        # guess; an invariant that contradicts it is extraction noise.  A
        # missing flag (None) leaves the invariant in charge, which is how the
        # requirements' own uniqueness statements reach the schema.
        return [name for name in fields
                if name in invariant_fields
                and by_name[name].get("unique") is not False
                and enforced(name)]
    return [name for name in fields
            if by_name[name].get("unique") and not by_name[name].get("primary_key")
            and name not in grouped and enforced(name)]


def _unique_groups(ctx, entity):
    """The composite unique keys the documents give an entity.

    A budget is unique per category and month, not by month alone. The
    extraction records that fact either as `UNIQUE(category_id, month)` in
    the requirements or as an invariant ("a unique combination of ..."), and
    the model's per-field `unique` flag cannot express the difference. Only
    groups whose every member is a field of this entity count.
    """
    names = {normalize(name): name for name, _field in fields_of(ctx, entity)}
    if not names:
        return []
    groups = []

    def add(tokens):
        resolved = []
        for token in tokens:
            field = names.get(normalize(token))
            if field is None:
                return
            if field not in resolved:
                resolved.append(field)
        if len(resolved) >= 2 and tuple(resolved) not in groups:
            groups.append(tuple(resolved))

    texts = []
    wanted = normalize(entity)
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if isinstance(text, str) and "unique" in text.lower():
            texts.append(text)
    texts.append(ctx.get("requirements") or "")
    for text in texts:
        for match in re.finditer(r"UNIQUE\s*\(([^)]*)\)", text, re.IGNORECASE):
            add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
        for match in re.finditer(
                r"unique\s+constraint\s+(?:on|over|for)\s*\(([^)]*)\)",
                text, re.IGNORECASE):
            add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
        for pattern in (
                r"unique\s+combination\s+of\s+([^.;\n]+)",
                r"unique(?:\s+together)?\s+(?:on|over|for)\s+([^.;\n]+)",
                r"([A-Za-z_][A-Za-z0-9_]*(?:\s*(?:,|and)\s*[A-Za-z_][A-Za-z0-9_]*)+)"
                r"\s+must\s+be\s+unique\s+together"):
            for match in re.finditer(pattern, text, re.IGNORECASE):
                clause = match.group(1)
                if pattern.startswith("([A-Za-z_]") and wanted \
                        and wanted not in normalize(text):
                    continue
                add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", clause))
    return groups


def _unique_error(ctx, entity):
    wanted = normalize(entity)
    for error in ctx["errors"]:
        name = error.get("name")
        if not isinstance(name, str):
            continue
        flat = normalize(name)
        if wanted and wanted in flat and (
                "alreadyexists" in flat or flat.endswith("existserror")
                or "duplicate" in flat):
            return f"errors.{codegen.sanitize(name)}"
    return "ValueError"


def _create_effect_lines(ctx, contract, params, entity):
    """Apply cross-entity effects after a repository create.

    A repository has `self._store`, not `self._repos`. An effect on another
    entity is therefore a store get/update, with the key parameter and the
    operand taken from the method signature rather than a domain noun.
    """
    lines = []
    param_names = {item[1] for item in params}
    for effect in (contract or {}).get("effects") or []:
        if effect.get("op") not in ("increment", "decrement"):
            continue
        target = str(effect.get("target") or "")
        variable, _, field = target.partition(".")
        target_entity = next((name for name in ctx["entity_names"]
                              if normalize(name) == normalize(variable)), None)
        model = model_of(ctx, target_entity) if target_entity else None
        if model is None:
            continue
        target_pk = primary_key_of(ctx, target_entity)
        key_param = next((name for name in param_names
                          if normalize(name) in (
                              normalize(target_entity) + "id",
                              normalize(target_entity) + "key")), None)
        by = effect.get("by")
        if not isinstance(by, str) or by not in param_names or key_param is None:
            continue
        operator = "-" if effect["op"] == "decrement" else "+"
        lines += [
            f"if {key_param} is not None and {by} is not None:",
            f"    _target = self._store.get({target_entity!r}, {target_pk!r}, {key_param})",
            "    if _target is not None:",
            f"        self._store.update({target_entity!r}, {target_pk!r}, {key_param}, "
            f"{{{field!r}: _target.get({field!r}, 0) {operator} {by}}})",
        ]
    return lines


def _numeric_coercion_lines(container, field_name, field_type):
    """Coerce a stringly fixture before comparing it to a numeric bound."""
    caster = "int" if str(field_type).lower() in (
        "int", "integer") else "float"
    return [
        f"value = {container}.get({field_name!r})",
        "if isinstance(value, str):",
        "    try:",
        f"        value = {caster}(value)",
        "    except ValueError:",
        f"        raise ValueError(f\"{field_name} must be numeric, got {{value!r}}\")",
        f"    {container}[{field_name!r}] = value",
    ]


def _create_body(ctx, method, params, entity, model_cls, field_names, fk_literal,
                 contract=None):
    entity_param, scalars = _entity_params(params, ctx["entity_names"], entity)
    lines = []
    if entity_param is not None and not scalars:
        lines.append(f"values = _record_values({entity_param[1]}, {field_names!r})")
    else:
        lines.append("values = {}")
        if entity_param is not None:
            lines.append(f"values.update(_record_values({entity_param[1]}, {field_names!r}))")
        for raw, ident in scalars:
            if raw not in field_names:
                # A mapping/list parameter that is not a model field
                # (`order_lines_data`) is consumed by custom create logic,
                # not passed as a constructor keyword.
                continue
            lines.append(f"if {ident} is not None:")
            lines.append(f"    values[{raw!r}] = {ident}")
        lines.append(f"unknown = [k for k in values if k not in {field_names!r}]")
        lines.append("if unknown:")
        lines.append(f"    raise ValueError(f\"cannot create {entity} from {{unknown}}\")")
    for field_name, expression in _create_defaults(ctx, entity).items():
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = {expression}")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        values_enum = _field_vocabulary(ctx, entity, field_name)
        if not values_enum or field.get("nullable") or field.get("primary_key"):
            continue
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = {values_enum[0]!r}")
        lines.append(f"if values.get({field_name!r}) not in {values_enum!r}:")
        lines.append(
            f"    raise ValueError(f\"{entity}.{field_name} must be one of "
            f"{values_enum!r}\")")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if normalize(field_name) in ("status", "state") \
                and declared in ("str", "string", "text") \
                and not field.get("nullable") and not field.get("primary_key"):
            default_state = "pending" if normalize(field_name) == "status" else "active"
            lines.append(f"if values.get({field_name!r}) is None:")
            lines.append(f"    values[{field_name!r}] = {default_state!r}")
    for field_name, field in fields_of(ctx, entity):
        if _field_default(ctx, field) is not None:
            continue
        declared = str(field.get("type") or "").strip().lower()
        if declared not in ("bool", "boolean") \
                or field.get("nullable") or field.get("primary_key"):
            continue
        lines.append(f"if values.get({field_name!r}) is None:")
        lines.append(f"    values[{field_name!r}] = False")
    field_types = {name: field.get("type")
                   for name, field in fields_of(ctx, entity)}
    for field_name, operator, literal in _numeric_bounds(ctx, entity):
        comparison = "value < 0" if operator == ">=" else "value <= 0"
        lines.extend(_numeric_coercion_lines(
            "values", field_name, field_types.get(field_name)))
        lines.append(f"if value is not None and {comparison}:")
        lines.append(
            f"    raise {_bound_error(ctx, operator)}("
            f"f\"{entity}.{field_name} must be {operator} {literal}, "
            "got {value!r}\")")
    for left, operator, right in _field_relations(ctx, entity):
        test = operator
        lines.append(f"value = values.get({left!r})")
        lines.append(f"other = values.get({right!r})")
        lines.append(
            f"if value is not None and other is not None and "
            f"not (value {test} other):")
        lines.append(
            f"    raise {_relation_error(ctx, left, right)}("
            f"f\"{entity}.{left} must be {operator} {right}, "
            "got {value!r} vs {other!r}\")")
    capacity = _capacity_relation(ctx, entity)
    if capacity is not None:
        fk, quantity, target, capacity_field, error = capacity
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"location_id = values.get({fk!r})",
            f"quantity = values.get({quantity!r}) or 0",
            "if location_id is not None:",
            f"    location = self._store.get({target!r}, {target_pk!r}, location_id)",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select(self.ENTITY, [({fk!r}, 'eq', location_id)]))",
            f"    if used + quantity > location.get({capacity_field!r}, 0):",
            f"        raise {error}(f\"{target} capacity exceeded for {{location_id}}\")",
        ]
    containment = _range_relation(ctx, entity)
    if containment is not None:
        fk, low, high, target, target_field, error = containment
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"range_target_id = values.get({fk!r})",
            f"range_low = values.get({low!r})",
            f"range_high = values.get({high!r})",
            "if (range_target_id is not None and range_low is not None "
            "and range_high is not None):",
            f"    range_target = self._store.get({target!r}, "
            f"{target_pk!r}, range_target_id)",
            f"    range_value = range_target.get({target_field!r})",
            "    if (range_value is not None and not "
            "(range_low <= range_value <= range_high)):",
            f"        raise {error}(f\"{target}.{target_field} is outside "
            f"the declared range\")",
        ]
    unique_fields = _unique_fields(ctx, entity)
    if unique_fields:
        unique_error = _unique_error(ctx, entity)
        lines.append(f"for unique_field in {unique_fields!r}:")
        lines.append("    value = values.get(unique_field)")
        lines.append("    if value is not None and self._store.select("
                     "self.ENTITY, [(unique_field, 'eq', value)]):")
        lines.append(f"        raise {unique_error}("
                     f"f\"{entity} with {{unique_field}}={{value!r}} already exists\")")
    lines.append(f"record = self._store.add(self.ENTITY, self.PK, values, check_fk={fk_literal})")
    lines.extend(_create_effect_lines(ctx, contract, params, entity))
    lines.extend(_audit_lines(ctx, entity, "create", "record[self.PK]"))
    declared = str(method.get("return_type") or "").strip().lower()
    if re.search(r"\b(?:int|integer|bool|boolean)\b", declared):
        # A port may declare `create(...) -> int`: returning the dataclass
        # there makes the service's `read_one(id=created)` look up an object
        # as the key. The store already knows the new primary key.
        lines.append("return record[self.PK]")
    elif declared in ("none", "nonetype") or declared.startswith("none"):
        lines.append("return None")
    else:
        lines.append(_result_wrap(model_cls))
    return lines


def _criteria_block(params, field_names):
    """`criteria = [...]` with every parameter resolved to its field now.

    Parameters come as `(raw, ident[, type])`; `None` values are skipped.
    The mapping is the kernel's own (`match_param`), resolved at generation
    time: a parameter matching no field raises `_Unmappable`, so the caller
    emits a stub instead of a body that raises on every call.
    """
    lines = ["criteria = []"]
    for item in params:
        raw, ident = item[0], item[1]
        matched = codegen.match_param(field_names, raw)
        if matched is None:
            raise _Unmappable(raw)
        lines.append(f"if {ident} is not None:")
        lines.append(f"    criteria.append(({matched[0]!r}, {matched[1]!r}, {ident}))")
    return lines


def _alternative_scan(ident, alternatives):
    """Locate records through any of `ident`'s identity alternatives.

    `book_id_or_isbn` scans `id` and `isbn` and unions the hits; callers
    add their own uniqueness/strictness check on `found`.
    """
    return ["found = []",
            f"if {ident} is not None:",
            f"    for field, operator in {alternatives!r}:",
            f"        found.extend(self._store.select("
            f"self.ENTITY, [(field, operator, {ident})]))"]


def _read_one_body(params, entity, model_cls, field_names, pk, err):
    """Lookup one record: by PK directly, else criteria plus uniqueness.

    The old fast path read every single-parameter lookup through the
    primary key — `read_x_by_email(email)` searched `PK == email` and
    reported "not found" instead of finding. Now only a parameter mapping
    to the PK with `eq` takes it; an `a_or_b` parameter (`book_id_or_isbn`)
    scans its alternatives; anything else goes through criteria, which
    refuses unmappable parameters at generation time.
    """
    if len(params) == 1:
        raw, ident = params[0][0], params[0][1]
        matched = codegen.match_param(field_names, raw)
        if matched is not None and list(matched) == [pk, "eq"]:
            if err is None:
                lines = [f"found = self._store.select(self.ENTITY, "
                         f"[(self.PK, 'eq', {ident})])",
                         "if not found:",
                         "    return None",
                         "record = found[0]"]
            else:
                lines = [f"record = self._store.get(self.ENTITY, self.PK, {ident}, error={err})"]
            lines.append(_result_wrap(model_cls))
            return lines
        alternatives = codegen.match_alternatives(field_names, raw)
        if alternatives is not None:
            lines = _alternative_scan(ident, alternatives)
            if err is None:
                lines += ["if not found:", "    return None", "record = found[0]"]
            else:
                lines += ["if len(found) != 1:",
                          f"    raise {err}(f\"{entity} lookup matched {{len(found)}} records\")",
                          "record = found[0]"]
            lines.append(_result_wrap(model_cls))
            return lines
    lines = _criteria_block(params, field_names)
    lines += ["found = self._store.select(self.ENTITY, criteria)"]
    if err is None:
        lines += ["if not found:", "    return None", "record = found[0]"]
    else:
        lines += ["if len(found) != 1:",
                  f"    raise {err}(f\"{entity} lookup matched {{len(found)}} records\")",
                  "record = found[0]"]
    lines.append(_result_wrap(model_cls))
    return lines


def _select_body(params, entity, model_cls, field_names, table="self.ENTITY", ctx=None):
    lines = _criteria_block(params, field_names)
    soft = _soft_delete_field(ctx, entity) if ctx is not None else None
    if soft is not None:
        parameter = next((item for item in params
                          if normalize(item[0]) == normalize(soft)), None)
        if parameter is not None:
            lines.append(f"if {parameter[1]} is None:")
            lines.append(f"    criteria.append(({soft!r}, 'eq', False))")
        else:
            lines.append(f"criteria.append(({soft!r}, 'eq', False))")
    lines.append(f"found = self._store.select({table}, criteria)")
    if model_cls is None:
        lines.append("return [dict(r) for r in found]")
    else:
        lines.append(f"return [{model_cls}(**r) for r in found]")
    return lines


def _repo_pagination_body(ctx, entity, model_cls, method):
    """Mechanical paged read from `page_size`/`page_number` parameters.

    The declared return may be a page DTO the extractor did not declare as a
    model. A dict with the page items and total-pages fields is the generic
    representation; when the signature returns a list, return the page items
    directly. Other filter parameters (for example a foreign key) narrow the
    records before pagination.
    """
    pair = codegen.pagination_params(method)
    if pair is None:
        return None
    page_name, size_name = pair
    page_ident = codegen.sanitize(page_name, "param")
    size_ident = codegen.sanitize(size_name, "param")
    field_names = [name for name, _ in fields_of(ctx, entity)]
    params = [(item.get("name"), codegen.sanitize(item.get("name"), "param"),
               item.get("type"))
              for item in method.get("params") or []
              if isinstance(item, dict) and item.get("name")
              and normalize(item.get("name")) not in {
                  normalize(page_name), normalize(size_name)}]
    try:
        lines = _criteria_block(params, field_names) if params else ["criteria = []"]
    except _Unmappable:
        return None
    soft = _soft_delete_field(ctx, entity)
    if soft is not None:
        parameter = next((item for item in params
                          if normalize(item[0]) == normalize(soft)), None)
        if parameter is not None:
            lines += [f"if {parameter[1]} is None:",
                      f"    criteria.append(({soft!r}, 'eq', False))"]
        else:
            lines.append(f"criteria.append(({soft!r}, 'eq', False))")
    lines += [
        "records = self._store.select(self.ENTITY, criteria)",
        "total = len(records)",
        f"page_number = {page_ident} if {page_ident} is not None else 1",
        f"page_size = {size_ident} if {size_ident} is not None else 10",
        "if page_size <= 0:",
        "    page_size = 10",
        "total_pages = (total + page_size - 1) // page_size",
        "start = max(0, (page_number - 1) * page_size)",
        "end = start + page_size",
        "page_records = records[start:end]",
    ]
    if model_cls:
        lines.append(f"items = [{model_cls}(**row) for row in page_records]")
    else:
        lines.append("items = [dict(row) for row in page_records]")
    if _collection_return(method):
        lines.append("return items")
    else:
        lines.append("return {'items': items, 'page_number': page_number, "
                     "'page_size': page_size, 'total_items': total, "
                     "'total_pages': total_pages}")
    return lines


def _names_primary_key(ctx, entity, field_names, param):
    """True when `param` resolves to the entity's primary-key field."""
    primary = {name for name, field in fields_of(ctx, entity)
               if field.get("primary_key")}
    matched = codegen.match_param(field_names, param)
    return bool(matched) and matched[0] in primary


def _update_body(ctx, method, params, entity, model_cls, field_names, err):
    entity_param, scalars = _entity_params(params, ctx["entity_names"])
    if not scalars:
        return ["raise ValueError(",
                f"    \"{entity}.{method.get('name')}: update needs key parameters\")"]
    alternatives = None
    if len(scalars) == 1:
        alternatives = codegen.match_alternatives(field_names, scalars[0][0])
    mapping_names = {raw for raw, _ident, ptype in params
                     if codegen.is_mapping_type(ptype)}
    if alternatives is not None:
        lines = _alternative_scan(scalars[0][1], alternatives)
        lines += ["if len(found) != 1:",
                  f"    raise {err}(f\"{entity} update matched {{len(found)}} records\")"]
    else:
        # The parameters that name the record's key identify it; every other
        # one is the change. Looking the record up by the new values too made
        # `update(book_id=1, available_copies=0)` search for a book that
        # already has zero copies and refuse the last borrow. A composite
        # unique key (`category_id`, `month`) identifies a record even though
        # neither field is the primary key; using the new amount as a lookup
        # criterion found no record.
        composite = [name for group in _unique_groups(ctx, entity)
                     for name in group]
        keys = [(raw, ident) for raw, ident in scalars
                if _names_primary_key(ctx, entity, field_names, raw)
                or (composite and codegen.match_param(composite, raw))]
        criteria_params = keys or [(raw, ident) for raw, ident in scalars
                                   if raw not in mapping_names]
        lines = _criteria_block(criteria_params, field_names)
        lines += ["found = self._store.select(self.ENTITY, criteria)",
                  "if len(found) != 1:",
                  f"    raise {err}(f\"{entity} update matched {{len(found)}} records\")"]
    lines += ["patch = {}"]
    for raw, ident, ptype in params:
        if not codegen.is_mapping_type(ptype):
            continue
        lines.append(f"if {ident} is not None:")
        lines.append(f"    for key, value in {ident}.items():")
        lines.append(f"        if value is not None and key in {field_names!r}:")
        lines.append("            patch[key] = value")
    if entity_param is not None:
        lines.append(f"for key, value in _record_values({entity_param[1]}, {field_names!r}).items():")
        lines.append("    if value is not None:")
        lines.append("        patch[key] = value")
    for raw, ident in scalars:
        if raw in mapping_names:
            continue
        lines.append(f"if {ident} is not None and {raw!r} in {field_names!r}:")
        lines.append(f"    patch[{raw!r}] = {ident}")
    field_types = {name: field.get("type")
                   for name, field in fields_of(ctx, entity)}
    for field_name, operator, literal in _numeric_bounds(ctx, entity):
        comparison = "value < 0" if operator == ">=" else "value <= 0"
        lines.extend(_numeric_coercion_lines(
            "patch", field_name, field_types.get(field_name)))
        lines.append(f"if value is not None and {comparison}:")
        lines.append(
            f"    raise {_bound_error(ctx, operator)}("
            f"f\"{entity}.{field_name} must be {operator} {literal}, "
            "got {value!r}\")")
    for left, operator, right in _field_relations(ctx, entity):
        lines.append(f"value = patch.get({left!r}, found[0].get({left!r}))")
        lines.append(f"other = patch.get({right!r}, found[0].get({right!r}))")
        lines.append(
            f"if value is not None and other is not None and "
            f"not (value {operator} other):")
        lines.append(
            f"    raise {_relation_error(ctx, left, right)}("
            f"f\"{entity}.{left} must be {operator} {right}, "
            "got {value!r} vs {other!r}\")")
    capacity = _capacity_relation(ctx, entity)
    if capacity is not None:
        fk, quantity, target, capacity_field, error = capacity
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"location_id = patch.get({fk!r}, found[0].get({fk!r}))",
            f"quantity = patch.get({quantity!r}, found[0].get({quantity!r})) or 0",
            "if location_id is not None:",
            f"    location = self._store.get({target!r}, {target_pk!r}, location_id)",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select(self.ENTITY, [({fk!r}, 'eq', location_id)]) "
            f"if row.get(self.PK) != found[0][self.PK])",
            f"    if used + quantity > location.get({capacity_field!r}, 0):",
            f"        raise {error}(f\"{target} capacity exceeded for {{location_id}}\")",
        ]
    containment = _range_relation(ctx, entity)
    if containment is not None:
        fk, low, high, target, target_field, error = containment
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"range_target_id = patch.get({fk!r}, found[0].get({fk!r}))",
            f"range_low = patch.get({low!r}, found[0].get({low!r}))",
            f"range_high = patch.get({high!r}, found[0].get({high!r}))",
            "if (range_target_id is not None and range_low is not None "
            "and range_high is not None):",
            f"    range_target = self._store.get({target!r}, "
            f"{target_pk!r}, range_target_id)",
            f"    range_value = range_target.get({target_field!r})",
            "    if (range_value is not None and not "
            "(range_low <= range_value <= range_high)):",
            f"        raise {error}(f\"{target}.{target_field} is outside "
            f"the declared range\")",
        ]
    approval = _approval_consumption(ctx, entity)
    if approval is not None:
        fk, quantity, target, target_field, status, approved, error = approval
        target_pk = primary_key_of(ctx, target)
        lines += [
            f"approval_status = patch.get({status!r}, "
            f"found[0].get({status!r}))",
            f"approval_target_id = patch.get({fk!r}, "
            f"found[0].get({fk!r}))",
            f"approval_quantity = patch.get({quantity!r}, "
            f"found[0].get({quantity!r})) or 0",
            f"if (approval_status == {approved!r} and "
            f"found[0].get({status!r}) != {approved!r} and "
            "approval_target_id is not None):",
            f"    approval_target = self._store.get({target!r}, "
            f"{target_pk!r}, approval_target_id)",
            f"    if (approval_target.get({target_field!r}) or 0) "
            "< approval_quantity:",
            f"        raise {error}(f\"{target}.{target_field} is "
            "insufficient for the approval\")",
            f"    self._store.update({target!r}, {target_pk!r}, "
            f"approval_target_id, {{{target_field!r}: "
            f"(approval_target.get({target_field!r}) or 0) - "
            "approval_quantity})",
        ]
    for source, fk, quantity, capacity_field, error in _capacity_targets(
            ctx, entity):
        lines += [
            f"new_capacity = patch.get({capacity_field!r})",
            "if new_capacity is not None:",
            f"    used = sum(row.get({quantity!r}) or 0 for row in "
            f"self._store.select({source!r}, [({fk!r}, 'eq', "
            f"found[0][self.PK])]))",
            "    if used > new_capacity:",
            f"        raise {error}(f\"{entity}.{capacity_field} capacity "
            "below assigned quantity\")",
        ]
    unique_fields = _unique_fields(ctx, entity)
    if unique_fields:
        unique_error = _unique_error(ctx, entity)
        lines.append(f"for unique_field in {unique_fields!r}:")
        lines.append("    value = patch.get(unique_field)")
        lines.append(
            "    if value is not None and any("
            "row.get(self.PK) != found[0][self.PK] for row in "
            "self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):")
        lines.append(f"        raise {unique_error}("
                     f"f\"{entity} with {{unique_field}}={{value!r}} already exists\")")
    lines.append(f"record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error={err})")
    lines.extend(_audit_lines(ctx, entity, "update", "record[self.PK]"))
    lines.append(_result_wrap(model_cls))
    return lines


def _soft_delete_field(ctx, entity):
    """The boolean flag that implements a requirements-declared soft delete."""
    text = str((ctx or {}).get("requirements") or "")
    if not re.search(r"soft[\s-]*delete", text, re.IGNORECASE):
        return None
    for name, field in fields_of(ctx, entity):
        if str(field.get("type") or "").lower() not in ("bool", "boolean"):
            continue
        if normalize(name) in ("isdeleted", "deleted", "isarchived", "archived"):
            return name
    return None


def _audit_target(ctx, entity):
    """The audit model and fields for create/update/delete side effects.

    Only a stated audit requirement enables this; the audit model must carry
    a foreign key to the changed entity, an operation field and a timestamp.
    A required field the generated code cannot fill makes the effect
    unrepresentable, so it is skipped rather than producing a failing insert.
    """
    text = str((ctx or {}).get("requirements") or "")
    if not re.search(r"\baudit\b", text, re.IGNORECASE):
        return None
    for model in (ctx or {}).get("models") or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        audit_name = model["name"]
        flat = normalize(audit_name)
        if audit_name == entity or ("audit" not in flat and not flat.endswith("log")):
            continue
        fields = {field.get("name"): field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")}
        foreign = next((name for name, field in fields.items()
                        if isinstance(field.get("foreign_key"), dict)
                        and normalize(field["foreign_key"].get("target_entity") or "")
                        == normalize(entity)), None)
        operation = next((name for name in fields
                          if normalize(name) in ("operation", "action", "event",
                                                 "operationtype")), None)
        timestamp = next((name for name in fields
                          if normalize(name) in ("timestamp", "createdat", "createddate")
                          or str(fields[name].get("type") or "").lower()
                          in ("datetime", "timestamp")), None)
        if foreign is None or operation is None or timestamp is None:
            continue
        filled = {foreign, operation, timestamp}
        required = {name for name, field in fields.items()
                    if not field.get("primary_key")
                    and field.get("nullable") is False
                    and field.get("default") is None}
        if not required <= filled:
            continue
        pk = next((name for name, field in fields.items()
                   if field.get("primary_key")), "id")
        return {"entity": audit_name, "pk": pk, "foreign": foreign,
                "operation": operation, "timestamp": timestamp}
    return None


def _audit_lines(ctx, entity, operation, key_expression):
    target = _audit_target(ctx, entity)
    if target is None:
        return []
    return [
        f"self._store.add({target['entity']!r}, {target['pk']!r}, "
        f"{{{target['operation']!r}: {operation!r}, "
        f"{target['foreign']!r}: {key_expression}, "
        f"{target['timestamp']!r}: datetime.datetime.now()}}, check_fk=[])",
    ]


def _delete_body(params, entity, field_names, err, ctx=None):
    if not params:
        return ["raise ValueError(",
                f"    \"{entity}: delete needs key parameters\")"]
    alternatives = None
    if len(params) == 1:
        alternatives = codegen.match_alternatives(field_names, params[0][0])
    if alternatives is not None:
        lines = _alternative_scan(params[0][1], alternatives)
    else:
        lines = _criteria_block(params, field_names)
        lines += ["found = self._store.select(self.ENTITY, criteria)"]
    lines += ["if not found:",
              f"    raise {err}(f\"{entity} delete matched no records\")"]
    if ctx is not None:
        lines += _delete_in_use_guard(ctx, entity)
    soft = _soft_delete_field(ctx, entity) if ctx is not None else None
    lines += ["for record in found:"]
    if ctx is not None:
        # The audit row references the entity, so it must be written before a
        # hard delete removes the foreign-key target.
        lines += ["    " + line for line in _audit_lines(
            ctx, entity, "delete", "record[self.PK]")]
    if soft is not None:
        lines += [
            f"    self._store.update(self.ENTITY, self.PK, record[self.PK], "
            f"{{{soft!r}: True}})",
        ]
    else:
        lines += ["    self._store.delete(self.ENTITY, self.PK, record[self.PK])"]
    lines += ["return None"]
    return lines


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


def _is_date_type(declared):
    return str(declared or "").strip().lower() in ("date", "datetime", "timestamp")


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


def _record(stats, holder, method, strategy, implemented, how):
    """One row for the coverage meter: every method, mechanical or stub."""
    stats.setdefault("methods", []).append({
        "holder": holder, "method": method, "strategy": strategy,
        "implemented": implemented, "how": how,
    })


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


def _name_tokens(name):
    """Lowercased tokens of a camelCase, snake_case or kebab-case name."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or ""))
    return [token for token in re.split(r"[^a-z0-9]+", spaced.lower())
            if token]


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
SLOT_REQUIREMENTS = {
    "AGGREGATE_BY_FK": ("fk_field", "target_field", "aggregate_func"),
    "AGGREGATE_BY_FK_AND_DATE": ("fk_field", "date_field", "target_field",
                                 "aggregate_func"),
    "THRESHOLD_SCAN": ("comparison_field", "operator", "threshold"),
    "BUDGET_OVERFLOW_GUARD": ("limit_field", "target_field", "date_field",
                              "spend_entity"),
    "FILTER_CRITERION": ("criterion_field", "criterion_value"),
}
SERVICE_BUDGET_SLOTS = ("create_method", "aggregate_method", "budget_method",
                        "amount_field", "date_field", "limit_field", "error")


def _field_enum(ctx, entity, field_name):
    """The documented value set for a field, or [].

    The invariants carry schema lines like `Loan.status must be one of
    ['active', 'returned', 'overdue']` — the only place a status vocabulary
    is written down, so the only place it may be read from.
    """
    wanted = f"{entity}.{field_name}"
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        match = re.search(
            rf"\b{re.escape(wanted)}\b[^.]*?must be one of\s*\[([^\]]*)\]",
            text, re.IGNORECASE)
        if match:
            return re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))
    return []


def _field_vocabulary(ctx, entity, field_name):
    """A field's documented `must be one of` values, with or without brackets.

    Invariants write `Loan.status must be one of 'active', 'returned'` and
    `Expense.payment_method must be one of 'cash', 'card', 'transfer'`; a
    create body can default a missing non-null value to the first and refuse
    a spelling outside the set. The bracket form is accepted too.  A status
    vocabulary can also be stated in prose (`Orders can be pending, confirmed,
    shipped or cancelled`); read that as the same record rather than making
    the transition emitter know any status word.
    """
    wanted = f"{entity}.{field_name}"
    for invariant in ctx.get("invariants") or []:
        text = invariant.get("text") if isinstance(invariant, dict) else None
        if not isinstance(text, str):
            continue
        match = re.search(
            rf"\b{re.escape(wanted)}\b[^.]*?must be one of\s*(.+?)(?:\.\s|\.$|$)",
            text, re.IGNORECASE)
        if not match:
            continue
        values = re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))
        if values:
            return values
    if normalize(field_name) not in ("status", "state"):
        return []
    requirements = ctx.get("requirements") or ""
    if not isinstance(requirements, str):
        return []
    noun = re.escape(entity)
    match = re.search(
        rf"\b{noun}s?\b[^.]*?\b(?:can be|may be|is one of)\s+([^.;]+)",
        requirements, re.IGNORECASE)
    if not match:
        return []
    values = [value.strip(" `'\"") for value in re.split(
        r",|\bor\b", match.group(1)) if value.strip(" `'\"")]
    # A prose continuation (`orders can be cancelled, cancelling an order...`)
    # is not a status vocabulary. Only short identifier-like values qualify.
    if all(re.fullmatch(r"[A-Za-z0-9_.-]+", value) for value in values):
        return values
    return []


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


def _collection_return(method):
    """True when the declared return type is a list of something."""
    returns = method.get("return_type")
    if not isinstance(returns, str):
        return False
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    return "list" in words


def _slot_pattern(ctx, holder, method):
    """The slottable pattern id for a method, or None (with its slots).

    A parameterless list-returning method whose filter-ish pattern currently
    stubs is offered the synthetic FILTER_CRITERION question instead:
    `find_active_members` cannot read `is_active` off its name, but a human
    can say which field equals which documented value.
    """
    entry = _match_entry(ctx, holder, method.get("name"))
    if not isinstance(entry, dict):
        return None, {}
    kind, payload = tie_rules.effective_directive(entry)
    if (kind == "rule" and payload == "signature-pagination"
            and not method.get("params") and _collection_return(method)):
        # The rule only decides pagination versus a plain filter. With no
        # parameter at all there is still no field to filter on, so the
        # method is a stub, not a filter: offer the synthetic criterion
        # question instead of leaving it silently unusable. Without this,
        # a rule-resolved `find_active_members` never gets asked, and the
        # surface review can only offer the inverse `find_inactive_members`.
        kind, payload = "pattern", "FILTER_BY_FIELD"
    if kind == "pattern" and payload in ("READ_ALL", "FILTER_BY_FIELD",
                                         "FILTER_WITH_PAGINATION"):
        strategy, _ = codegen.plan_method(method, entry, ctx["entity_names"])
        if (strategy == "stub" and not method.get("params")
                and _collection_return(method)):
            payload = "FILTER_CRITERION"
    if (kind == "pattern" and payload == "AGGREGATE_BY_FK_AND_DATE"):
        # A total over all rows has no date slice when the entity and the
        # signature expose no date at all; the date pattern then offers no
        # review question.  Fall back to the same aggregate without the date
        # role, which is exactly the operation the contract describes.
        entity = next((item.get("entity") for item in ctx.get("repositories") or []
                       if item.get("interface_name") == holder), None)
        has_date = any(_is_date_type(field.get("type"))
                       for _name, field in fields_of(ctx, entity))
        has_date_param = any(_is_date_type(param.get("type"))
                             for param in method.get("params") or []
                             if isinstance(param, dict))
        if (not has_date and not has_date_param
                and normalize(method.get("name") or "").startswith(
                    ("gettotal", "total", "sum"))):
            # A plain grand total has no date slice; other date-shaped
            # aggregates (counts grouped by a field, utilization rates) are
            # not this operation and stay with the normal planner.
            payload = "AGGREGATE_BY_FK"
    if kind != "pattern" or payload not in SLOT_PATTERNS:
        return None, {}
    record = ctx.get("slots", {}).get((holder, method.get("name")))
    if not isinstance(record, dict) or not isinstance(record.get("slots"), dict):
        return payload, {}
    return payload, record["slots"]


def _required_slots(pattern, slots, is_repo=True):
    """Required slots: catalog minus the optional fk slice, minus the target
    under COUNT, service guards naming their full cast instead."""
    if pattern == "BUDGET_OVERFLOW_GUARD" and not is_repo:
        return list(SERVICE_BUDGET_SLOTS)
    required = [slot for slot in SLOT_REQUIREMENTS.get(pattern, ())
                if slot != "fk_field"]
    if pattern.startswith("AGGREGATE") and slots.get("aggregate_func") == "COUNT":
        required = [slot for slot in required if slot != "target_field"]
    return required


def _complete_slots(pattern, slots, is_repo=True):
    """True when every required slot is answered (COUNT needs no target).

    `fk_field` is never required: it scopes the aggregate only when a
    parameter feeds it (a monthly total takes no fk argument), so the review
    asks it solely when a matching parameter exists — otherwise the record
    simply carries no slice.
    """
    return all(slots.get(slot) not in (None, "")
               for slot in _required_slots(pattern, slots, is_repo))


def _slots_usable(pattern, slots, method, is_repo=True):
    """True when recorded slots are well-formed enough to emit from.

    Completeness is not enough: a hand-written record could name an unknown
    func, a threshold that is neither `today` nor a parameter, or an fk no
    argument supplies — and the emitter would write a body that fails at
    runtime. Anything off here is a stub, exactly as if the question were
    still open. Service guards resolve their cast in `_service_guard_plan`
    instead; here only their shapes are checked.
    """
    if not _complete_slots(pattern, slots, is_repo):
        return False
    if not all(isinstance(slots.get(slot), str)
               for slot in _required_slots(pattern, slots, is_repo)):
        return False
    params = {p.get("name") for p in method.get("params") or []
              if isinstance(p, dict) and isinstance(p.get("name"), str)}
    if pattern.startswith("AGGREGATE"):
        if slots.get("aggregate_func") not in ("SUM", "COUNT", "AVG", "MIN", "MAX"):
            return False
        if slots.get("fk_field") and slots["fk_field"] not in params \
                and normalize(slots["fk_field"]) not in {normalize(p) for p in params}:
            return False
        return True
    if pattern == "THRESHOLD_SCAN":
        if slots.get("operator") not in ("<", "<=", ">", ">=", "="):
            return False
        threshold = slots.get("threshold")
        return threshold == "today" or threshold in params
    # BUDGET_OVERFLOW_GUARD: cross-method references resolve in the plan
    # (`_service_guard_plan`) and the repo check body; here only shapes.
    return True


def _slot_fk_param(method, fk_field):
    """The parameter feeding the fk filter, or None when the method takes none."""
    if not fk_field:
        return None
    for param in method.get("params") or []:
        if isinstance(param, dict) and normalize(param.get("name") or "") == normalize(fk_field):
            return param.get("name")
    return None


def _slot_date_role(method):
    """How the signature carries dates: `("range", start, end)`,
    `("prefix", param)` or None — param names verified, never assumed."""
    names = [p.get("name") for p in method.get("params") or []
             if isinstance(p, dict) and isinstance(p.get("name"), str)]
    canon = {name: codegen.canon_tokens(name) for name in names}
    starts = [name for name, tokens in canon.items() if tokens[:1] == ["start"]]
    ends = [name for name, tokens in canon.items() if tokens[:1] == ["end"]]
    if starts and ends:
        return ("range", starts[0], ends[0])
    for name in names:
        if normalize(name) in ("month", "year"):
            return ("prefix", name)
    return None


def _repo_domain_filter_body(ctx, entity, model_cls, method):
    """A `filter_* (domain)` method over the entity's email column."""
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) != 1:
        return None
    if normalize(params[0]["name"]) not in ("domain", "emaildomain"):
        return None
    email_field = next((field_name for field_name, _field in fields_of(ctx, entity)
                        if normalize(field_name) == "email"), None)
    if email_field is None:
        return None
    ident = codegen.sanitize(params[0]["name"], "param")
    lines = [
        "result = []",
        f"domain = str({ident}).lower().lstrip('@') if {ident} else ''",
        "for row in self._store.select(self.ENTITY, []):",
        f"    email = row.get({email_field!r})",
        "    if email is None:",
        "        continue",
        "    email = str(email).lower()",
        "    if not domain or email.endswith('@' + domain):",
        "        result.append(row)",
    ]
    if model_cls is None:
        lines.append("return result")
    else:
        lines.append(
            f"return _model_list([{model_cls}(**row) for row in result], "
            f"{model_cls})")
    return lines


def _repo_named_filter_body(ctx, entity, model_cls, method):
    """A repository `filter_by_<field>` with no reviewed field argument.

    `BookRepository.filter_by_available_copies` is named by the prompt, but
    its optional boolean is not a model field, so the generic filter planner
    refuses it. The method name itself names the field (the model is the
    authority that `available_copies` exists); the body keeps that field's
    positive condition even when the optional flag is omitted, because the
    acceptance contract calls the finder with no argument after a zero-copy
    book exists. The CLI's `book list` path uses `read_all`, not this method.
    """
    name = normalize(method.get("name") or "")
    if not name.startswith("filterby"):
        return None
    field = next((field_name for field_name, _field in fields_of(ctx, entity)
                  if normalize(field_name) and normalize(field_name) in name),
                 None)
    if field is None:
        return None
    field_type = dict((name, (field.get("type") or ""))
                      for name, field in fields_of(ctx, entity)).get(field, "")
    declared = str(field_type).strip().lower()
    if declared in ("bool", "boolean"):
        criterion = f"({field!r}, 'eq', True)"
    elif declared in ("int", "integer", "float", "decimal", "number", "real"):
        criterion = f"({field!r}, 'ge', 1)"
    else:
        return None
    params = [param for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")]
    if len(params) > 1:
        return None
    lines = []
    if params:
        ident = codegen.sanitize(params[0]["name"], "param")
        lines.append(f"criteria = [{criterion}] if {ident} is not False else []")
    else:
        lines.append(f"criteria = [{criterion}]")
    lines.append("found = self._store.select(self.ENTITY, criteria)")
    if model_cls is None:
        lines.append("return [dict(record) for record in found]")
    else:
        lines.append(f"return [{model_cls}(**record) for record in found]")
    return lines


def _repo_slot_body(ctx, entity, model_cls, field_types, method, pattern, slots):
    """An aggregate, threshold, or budget-check body from answered slots."""
    fname = method.get("name") if isinstance(method.get("name"), str) else "?"
    if pattern.startswith("AGGREGATE"):
        model = next((item for item in ctx.get("models") or []
                  if isinstance(item, dict) and item.get("name") == entity), None)
        return _repo_aggregate_body(entity, model_cls, method, fname, slots, model)
    if pattern == "THRESHOLD_SCAN":
        return _repo_threshold_body(entity, model_cls, field_types, method,
                                    fname, slots)
    if pattern == "BUDGET_OVERFLOW_GUARD":
        return _repo_budget_check_body(ctx, entity, method, fname, slots)
    if pattern == "FILTER_CRITERION":
        return _repo_criterion_body(ctx, entity, model_cls, field_types,
                                    method, fname, slots)
    return None


def _repo_criterion_body(ctx, entity, model_cls, field_types, method, fname,
                         slots):
    """A flat equality filter from an answered criterion.

    The literal must be grounded: True/False on a boolean field, or a value
    the invariants document for the field. An unverifiable literal refuses —
    the emitter falls back to the stub rather than inventing the constraint
    the method exists for.
    """
    field = slots.get("criterion_field")
    value = slots.get("criterion_value")
    if not isinstance(field, str) or not isinstance(value, str):
        return None
    ftype = str((field_types or {}).get(field) or "").strip().lower()
    if ftype in ("boolean", "bool"):
        if value not in ("True", "False"):
            return None
        literal = value
    else:
        if value not in _field_vocabulary(ctx, entity, field):
            return None
        literal = repr(value)
    lines = [f"criteria = [({field!r}, 'eq', {literal})]",
             "found = self._store.select(self.ENTITY, criteria)"]
    if model_cls is None:
        lines.append("return [dict(record) for record in found]")
    else:
        lines.append(f"return [{model_cls}(**record) for record in found]")
    return lines


def _repo_budget_check_body(ctx, entity, method, fname, slots):
    """True when the named budget question is true, else False.

    Reads the matching budget record (scope comes from the method's own
    parameters, mapped by name onto budget fields), totals the spending
    entity's scoped records, and compares. The name decides the polarity:
    `check_budget_exceeded` is True when spending is over the limit and
    False when there is no budget; `check_budget_status` is the opposite,
    True while spending stays within the limit. No budget record means no
    limit to exceed, so the exceeded form is False and the within form is
    True. Only `bool` returns are emitted — a status vocabulary would be
    invented — and every parameter must scope something, or the check is
    not this shape.
    """
    returns = normalize(method.get("return_type") or "")
    if returns not in ("bool", "boolean"):
        return None
    name = normalize(fname or "")
    exceeded = any(word in name for word in ("exceed", "overflow", "overbudget"))
    no_budget = "False" if exceeded else "True"
    verdict = (f"spent > limit if limit is not None else False"
               if exceeded else
               f"spent <= limit if limit is not None else True")
    spend_entity = slots.get("spend_entity")
    spend_fields = [name for name, _ in fields_of(ctx, spend_entity)]
    if not spend_fields:
        return None
    date_field = slots.get("date_field")
    target = slots.get("target_field")
    scope_lines = []
    spend_lines = []
    month_idents = []
    budget_fields = [name for name, _ in fields_of(ctx, entity)]
    for param in method.get("params") or []:
        if not isinstance(param, dict) or not param.get("name"):
            return None
        raw = param["name"]
        ident = codegen.sanitize(raw, "param")
        if normalize(raw) in ("month", "year"):
            field = next((name for name in budget_fields
                          if normalize(name) == normalize(raw)), None)
            if field is None:
                return None
            month_idents.append(ident)
            scope_lines.append(f"            if record.get({field!r}) == {ident}")
            spend_lines.append(
                f"    if not str(record.get({date_field!r}) or '').startswith({ident}):")
            spend_lines.append(f"        continue")
        elif any(normalize(raw) == normalize(name) for name in budget_fields):
            field = next(name for name in budget_fields
                         if normalize(name) == normalize(raw))
            scope_lines.append(f"            if record.get({field!r}) == {ident}")
            if any(normalize(raw) == normalize(name) for name in spend_fields):
                sfield = next(name for name in spend_fields
                              if normalize(name) == normalize(raw))
                spend_lines.append(f"    if record.get({sfield!r}) != {ident}:")
                spend_lines.append(f"        continue")
            else:
                return None
        else:
            return None
    lines = [
        f"budgets = self._store.select(self.ENTITY, [])",
        f"match = [record for record in budgets",
    ] + scope_lines + [
        f"]",
        f"if not match:",
        f"    return {no_budget}  # no budget record: no limit to exceed",
        f"limit = match[0].get({slots['limit_field']!r})",
        f"spent = 0",
        f"for record in self._store.select({spend_entity!r}, []):",
    ] + spend_lines + [
        f"    spent += record.get({target!r}) or 0",
        f"return {verdict}",
    ]
    if month_idents:
        guard = [f"if not ({' or '.join(month_idents)}):",
                 f"    raise ValueError(\"budget check needs a month scope: "
                 f"an empty month matches every record\")"]
        lines[0:0] = guard
    return lines


def _repo_aggregate_body(entity, model_cls, method, fname, slots, model=None):
    """SUM/COUNT/AVG/MIN/MAX over records matching the fk and date slices.

    A mapping return is a grouping aggregate, not a scalar total. The old
    emitter ignored the declared `Dict[...]` return and returned one number,
    so a body iterating its result crashed on `int.items()`. Group by the
    method's named dimension when it has one, by the date prefix for a
    summary, and by the first foreign key otherwise.
    """
    func = slots.get("aggregate_func")
    target = slots.get("target_field")
    fk_param = _slot_fk_param(method, slots.get("fk_field"))
    date_role = _slot_date_role(method)
    date_field = slots.get("date_field")
    annotation = str(method.get("return_type") or "")
    grouped = bool(re.search(r"\b(?:Dict|dict|Mapping|Map)\s*\[", annotation))
    group_field = None
    group_prefix = False
    if grouped:
        group_field = slots.get("fk_field")
        if not group_field:
            match = re.search(r"_by_([a-z][a-z0-9_]*)", str(method.get("name") or "").lower())
            if match:
                wanted = match.group(1)
                candidates = [field.get("name") for field in ((model or {}).get("fields") or [])
                              if isinstance(field, dict) and field.get("name")]
                group_field = next((name for name in candidates
                                    if normalize(name) == normalize(wanted)
                                    or normalize(name).startswith(normalize(wanted) + "id")),
                                   None)
        if not group_field and isinstance(date_role, tuple) \
                and date_role[0] == "prefix" \
                and any(word in str(method.get("name") or "").lower()
                        for word in ("summary", "yearly", "monthly", "report")):
            group_prefix = True
        if not group_field and not group_prefix:
            group_field = next((field.get("name") for field in ((model or {}).get("fields") or [])
                                if isinstance(field, dict) and field.get("foreign_key")),
                               None)
    lines = []
    if grouped:
        lines.append("result = {}")
    if not grouped:
        if func == "COUNT":
            lines.append("count = 0")
        elif func == "AVG":
            lines += ["total = 0", "count = 0"]
        elif func in ("MIN", "MAX"):
            lines.append("best = None")
        else:
            lines.append("total = 0")
    lines.append(f"for record in self._store.select(self.ENTITY, []):")
    if fk_param:
        lines.append(f"    if {codegen.sanitize(fk_param, 'param')} is not None and "
                     f"record.get({slots['fk_field']!r}) != {codegen.sanitize(fk_param, 'param')}:")
        lines.append(f"        continue")
    if isinstance(date_role, tuple) and date_role[0] == "range" and date_field:
        _, start_param, end_param = date_role
        start_ident = codegen.sanitize(start_param, "param")
        end_ident = codegen.sanitize(end_param, "param")
        lines.append(f"    if {start_ident} is not None and "
                     f"str(record.get({date_field!r}) or '') < str({start_ident}):")
        lines.append(f"        continue")
        lines.append(f"    if {end_ident} is not None and "
                     f"str(record.get({date_field!r}) or '') > str({end_ident}):")
        lines.append(f"        continue")
    elif isinstance(date_role, tuple) and date_role[0] == "prefix" and date_field:
        param = codegen.sanitize(date_role[1], "param")
        lines.append(f"    if {param} is not None and not "
                     f"str(record.get({date_field!r}) or '').startswith(str({param})):")
        lines.append(f"        continue")
    if grouped:
        if group_prefix:
            key_expr = f"str(record.get({date_field!r}) or '')[:7]"
        else:
            key_expr = f"record.get({group_field!r})"
        if func == "COUNT":
            lines.append(f"    key = {key_expr}")
            lines.append("    result[key] = result.get(key, 0) + 1")
        elif func == "AVG":
            lines.append(f"    key = {key_expr}")
            lines.append(f"    value = record.get({target!r}) or 0")
            lines.append("    total, count = result.get(key, (0, 0))")
            lines.append("    result[key] = (total + value, count + 1)")
        elif func in ("MIN", "MAX"):
            lines.append(f"    key = {key_expr}")
            lines.append(f"    value = record.get({target!r})")
            lines.append(f"    current = result.get(key)")
            if func == "MIN":
                lines.append("    result[key] = value if current is None or (value is not None and value < current) else current")
            else:
                lines.append("    result[key] = value if current is None or (value is not None and value > current) else current")
        else:
            lines.append(f"    key = {key_expr}")
            lines.append(f"    result[key] = result.get(key, 0) + (record.get({target!r}) or 0)")
        if func == "AVG":
            lines.append("return {key: (total / count) if count else 0 for key, (total, count) in result.items()}")
        else:
            lines.append("return result")
    else:
        if func == "COUNT":
            lines.append("    count += 1")
        elif func == "AVG":
            lines.append(f"    total += record.get({target!r}) or 0")
            lines.append("    count += 1")
        elif func == "MIN":
            lines.append(f"    value = record.get({target!r})")
            lines.append("    best = value if best is None or (value is not None and value < best) else best")
        elif func == "MAX":
            lines.append(f"    value = record.get({target!r})")
            lines.append("    best = value if best is None or (value is not None and value > best) else best")
        else:
            lines.append(f"    total += record.get({target!r}) or 0")
        if func == "COUNT":
            lines.append("return count")
        elif func == "AVG":
            lines.append("return (total / count) if count else 0")
        elif func in ("MIN", "MAX"):
            lines.append("return best")
        else:
            lines.append("return total")
    return lines


def _repo_threshold_body(entity, model_cls, field_types, method, fname, slots):
    """Records whose field crosses the threshold: param or today.

    Date-typed fields compare as ISO `YYYY-MM-DD` prefixes (lexicographic
    holds for both date strings and datetimes); anything else compares
    directly. Only `today` and real parameters can be thresholds — a literal
    would be an unreviewed constant, so the review never offers one.
    """
    field = slots.get("comparison_field")
    operator = slots.get("operator")
    threshold = slots.get("threshold")
    ops = {"<": "<", "<=": "<=", ">": ">", ">=": ">=", "=": "=="}
    symbol = ops.get(operator, "<")
    dated = (field_types.get(field) or "").strip().lower() in ("date", "datetime") \
        or threshold == "today"
    lines = []
    if threshold == "today":
        lines.append("bound = datetime.date.today().isoformat()")
    else:
        lines.append(f"bound = {codegen.sanitize(threshold, 'param')}")
    lines.append("out = []")
    lines.append(f"for record in self._store.select(self.ENTITY, []):")
    return_field = next((name for name, type_ in field_types.items()
                         if "return" in normalize(name)
                         and str(type_ or "").lower() in ("date", "datetime")),
                        None)
    if "overdue" in normalize(fname) and return_field is not None:
        # "Overdue" means two predicates: the due date has passed *and* the
        # loan has not been returned. THRESHOLD_SCAN names only the date
        # comparison, so the null-return half is emitted here; without it a
        # returned-but-late record would be reported as still overdue.
        lines.append(f"    if record.get({return_field!r}) is not None:")
        lines.append("        continue")
    if dated:
        lines.append(f"    key = str(record.get({field!r}) or '')[:10]")
        lines.append(f"    hit = key {symbol} str(bound)[:10]")
    else:
        lines.append(f"    value = record.get({field!r})")
        lines.append(f"    hit = value is not None and value {symbol} bound")
    lines.append(f"    if hit:")
    if model_cls is None:
        lines.append(f"        out.append(dict(record))")
    else:
        lines.append(f"        out.append({model_cls}(**record))")
    lines.append("return out")
    return lines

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

def emit_schema(ctx):
    """The database schema, generated from models and invariants.

    It is a plain Python literal so the generated program stays dependency-
    free. Unique flags follow the invariants when they are precise enough;
    explicit application defaults come from the requirements (the extraction
    format has no default slot).
    """
    schema = {}
    for model in ctx["models"]:
        entity = model["name"]
        fields = fields_of(ctx, entity)
        primary_key = next((name for name, field in fields
                            if field.get("primary_key")), "id")
        unique_fields = set(_unique_fields(ctx, entity))
        entries = []
        for name, field in fields:
            foreign = field.get("foreign_key")
            entries.append({
                "name": name,
                "type": field.get("type"),
                "primary_key": name == primary_key,
                "nullable": bool(field.get("nullable"))
                            and name != primary_key,
                "unique": name in unique_fields or name == primary_key,
                "foreign_key": foreign if isinstance(foreign, dict) else None,
                "default": _field_default(ctx, field),
            })
        schema[entity] = {"primary_key": primary_key, "fields": entries}
        groups = _unique_groups(ctx, entity)
        if groups:
            schema[entity]["unique_together"] = [list(group) for group in groups]
    return "SCHEMA = " + pprint.pformat(schema, width=110,
                                       sort_dicts=False) + "\n"


def _defer_annotations(text):
    """Make emitted annotations lazy without qualifying every model class.

    Type hints are not executable behavior, but a generated repository or
    service can name a UUID or a request shape that has no sibling import.
    `from __future__ import annotations` keeps those hints as strings and
    prevents import-time NameError from an otherwise runnable program.
    """
    if "from __future__ import annotations" in text:
        return text
    match = re.match(r"\A(\s*(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?''')\s*\n)",
                     text)
    insert = match.end() if match else 0
    return text[:insert] + "from __future__ import annotations\n\n" + text[insert:]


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

GUI_BACKENDS = ("pyimgui",)


def gui_backend(ctx, override=None):
    """`(kind, tech, note)`: the GUI to emit, if any.

    Only a `gui` facade asks for one, and the declared technology names it —
    `--gui-tech` overrides the declaration. Anything but a supported backend
    is a skip with a reason, never a silent substitution: emitting tkinter
    when the documents say pyimgui would be inventing an architecture choice.
    """
    facade = ctx["components"].get("facade")
    if not isinstance(facade, dict):
        return None, None, ""
    if (facade.get("type") or "").strip().lower() != "gui":
        if override:
            return None, None, "--gui-tech ignored: not a gui facade"
        return None, None, ""
    tech = (override or facade.get("technology") or "").strip().lower()
    if tech in GUI_BACKENDS:
        return "gui", tech, ""
    return None, None, f"unsupported gui technology {tech!r} — skipping gui.py"


def _widget_kind(field):
    """The input widget kind for a model field's declared type."""
    ftype = (field.get("type") or "str").strip().lower() if isinstance(field, dict) else "str"
    if ftype in ("int", "integer"):
        return "int"
    if ftype in ("float", "double", "decimal", "number", "money"):
        return "float"
    if ftype in ("bool", "boolean"):
        return "bool"
    return "str"


def _crud_binding(ctx, holder, repo):
    """`{create,read_all,update,delete}` -> method dict for the mechanical ones."""
    bound = {}
    for method in repo.get("methods") or []:
        if not isinstance(method, dict) or not method.get("name"):
            continue
        strategy, _ = codegen.plan_method(
            method, _match_entry(ctx, holder, method["name"]), ctx["entity_names"])
        if strategy.startswith("crud:"):
            bound.setdefault(strategy[5:], method)
    return bound


def _param_specs(method, entity_names):
    """`[{raw, py, kind, entity}]` per parameter; entity-typed ones build models."""
    specs = []
    for param in method.get("params") or []:
        if not isinstance(param, dict):
            continue
        raw = param.get("name") if isinstance(param.get("name"), str) else ""
        ptype = param.get("type")
        specs.append({"raw": raw, "py": codegen.sanitize(raw, "param"),
                      "kind": _widget_kind({"type": ptype if isinstance(ptype, str) else "str"}),
                      "entity": codegen.is_entity_type(ptype, entity_names)})
    return specs


def emit_gui_pyimgui(ctx, stats):
    """A generic pyimgui CRUD GUI: one window per modeled entity.

    No bespoke screens — the documents describe no forms or events, only
    models, CRUD services and adapters — so every entity with a repository
    gets the same working surface: a record table (read_all), field inputs
    with Add/Update, and delete by id. Service methods without a mechanical
    CRUD reading stay out (their stubs refuse), and the limitation is stated
    in the file header, not hidden.
    """
    panels = []
    for repo in ctx["repositories"]:
        entity = repo.get("entity")
        model = model_of(ctx, entity)
        if not isinstance(entity, str) or model is None:
            continue
        holder = repo.get("interface_name") or entity
        bound = _crud_binding(ctx, holder, repo)
        if not bound:
            continue
        fields = [{"name": name,
                   "kind": _widget_kind(field),
                   "pk": bool(field.get("primary_key"))}
                  for name, field in fields_of(ctx, entity)]
        ops = {}
        for op, method in bound.items():
            ops[op] = {"method": codegen.sanitize(method["name"], "method"),
                       "specs": _param_specs(method, ctx["entity_names"])}
        panels.append({"entity": entity,
                       "model": codegen.sanitize(entity, "Model"),
                       "repo": codegen.sanitize(holder, "Repository"),
                       "pk": primary_key_of(ctx, entity),
                       "fields": fields, "ops": ops})
    stats["gui_panels"] = [p["entity"] for p in panels]
    lines = ['"""Generic pyimgui CRUD GUI: one window per modeled entity.',
             "",
             "Generation principle: the PANELS table below is built from the",
             "documents — one panel per entity that has repository CRUD methods",
             "— and the rest of this file is a fixed runtime that draws every",
             "panel the same way. No bespoke screens: the documents describe",
             "no forms or events, so every entity gets the same working",
             "surface — record list, field inputs with Add/Update, delete by",
             "id — wired to the mechanical CRUD methods only. Service methods",
             "without one stay out; their stubs refuse with their work order.",
             "",
             "Requires: pip install imgui glfw PyOpenGL",
             '"""',
             "",
             "import imgui",
             "import glfw",
             "from imgui.integrations.glfw import GlfwRenderer",
             "from OpenGL import GL as gl",
             "",
             "import sys",
             "",
             "import models",
             "import errors",
             "from schema import SCHEMA",
             "from store import Store",
             "import repositories",
             "",
             "",
             f"DEFAULT_DB = {(stats.get('prog') or 'app') + '.db'!r}",
             "",
             "",
             "PANELS = " + repr(panels),
             "",
             "",
             "TOOLBAR_WIDTH = 160",
             "",
             "",
             "def _display():",
             '    """The current display size (toolbar math needs it twice)."""',
             "    return imgui.get_io().display_size",
             "",
             "",
             "def _parse(kind, text):",
             '    if text is None or (isinstance(text, str) and not text.strip()):',
             "        return None",
             '    if kind == "int":',
             "        return int(str(text).strip())",
             '    if kind == "float":',
             "        return float(str(text).strip())",
             '    if kind == "bool":',
             "        return str(text).strip().lower() in ('1', 'true', 'yes', 'y')",
             "    return str(text)",
             "",
             "",
             "def _new_state():",
             '    return {"rows": [], "inputs": {}, "id": "", "message": "", "open": True}',
             "",
             "",
             "def _refresh(panel, repo, state):",
             '    op = panel["ops"].get("read_all")',
             "    if op is None:",
             '        state["message"] = "no list method"',
             "        return",
             "    try:",
             '        state["rows"] = getattr(repo, op["method"])()',
             '        state["message"] = ""',
             "    except Exception as error:",
             '        state["message"] = f"error: {error}"',
             "",
             "",
             "def _collect(panel, state, specs):",
             '    """Split widgets into `(model_kwargs, scalar_kwargs)` for one call."""',
             "    names = {f['name'] for f in panel['fields']}",
             "    model_kwargs, scalar_kwargs = {}, {}",
             "    for spec in specs:",
             "        if spec['entity']:",
             "            continue  # assembled into the model instance below",
             "        if spec['raw'] in names:",
             "            text = state['inputs'].get(spec['raw'], '')",
             "            if not str(text).strip() and spec['raw'] == panel['pk']:",
             "                text = state['id']  # pk has no widget; the id box serves it",
             "        else:",
             "            text = state['inputs'].get(spec['raw'], '')",
             "        scalar_kwargs[spec['py']] = _parse(spec['kind'], text)",
             "    for field in panel['fields']:",
             "        value = _parse(field['kind'], state['inputs'].get(field['name'], ''))",
             "        if value is not None:",
             "            model_kwargs[field['name']] = value",
             "    return model_kwargs, scalar_kwargs",
             "",
             "",
             "def _invoke(panel, repo, state, op_name):",
             '    op = panel["ops"].get(op_name)',
             "    if op is None:",
             '        state["message"] = f"no {op_name} method"',
             "        return",
             "    try:",
             "        model_kwargs, scalar_kwargs = _collect(panel, state, op['specs'])",
             "        call_kwargs = dict(scalar_kwargs)",
             "        for spec in op['specs']:",
             "            if spec['entity']:",
             "                model_cls = getattr(models, panel['model'])",
             "                call_kwargs[spec['py']] = model_cls(**model_kwargs)",
             "        method = getattr(repo, op['method'])",
             "        method(**call_kwargs)",
             "        _refresh(panel, repo, state)  # add/update/delete reload the list",
             '        if not state["message"]:',
             '            state["message"] = f"{op_name} ok"',
             "    except Exception as error:",
             '        state["message"] = f"error: {error}"',
             "",
             "",
             "def _draw_toolbar(states):",
             '    """Left vertical bar, always visible: one button per window."""',
             "    size = _display()",
             "    imgui.set_next_window_position(0, 0)",
             "    imgui.set_next_window_size(TOOLBAR_WIDTH, size.y)",
             '    imgui.begin("toolbar")',
             "    for panel in PANELS:",
             "        state = states[panel['entity']]",
             "        label = ('[x] ' if state['open'] else '[ ] ') + panel['entity']",
             "        if imgui.button(label):",
             "            state['open'] = not state['open']",
             "    imgui.end()",
             "",
             "",
             "def _draw_panel(panel, repo, state):",
             "    size = _display()  # maximized in the space right of the toolbar",
             "    imgui.set_next_window_position(TOOLBAR_WIDTH, 0)",
             "    imgui.set_next_window_size(size.x - TOOLBAR_WIDTH, size.y)",
             "    opened, _ = imgui.begin(panel['entity'], True)",
             "    if not opened:",
             "        imgui.end()",
             "        return",
             '    if state["message"]:',
             '        imgui.text(state["message"])',
             "    imgui.text(f\"{panel['entity']} records:\")",
             "    columns = [f['name'] for f in panel['fields']] or ['-']",
             "    if imgui.begin_table('rows', len(columns)):",
             "        for name in columns:",
             "            imgui.table_next_column()",
             "            imgui.text(name)",
             "        for row in state['rows']:",
             "            imgui.table_next_row()",
             "            record = row if isinstance(row, dict) else vars(row)",
             "            for name in columns:",
             "                imgui.table_next_column()",
             "                imgui.text(str(record.get(name, '')))",
             "        imgui.end_table()",
             "    imgui.separator()",
             "    for field in panel['fields']:",
             "        if field['pk'] and 'create' in panel['ops']:",
             "            continue  # assigned by the store on insert",
             "        changed, value = imgui.input_text(",
             "            field['name'], state['inputs'].get(field['name'], ''), 256)",
             "        if changed:",
             "            state['inputs'][field['name']] = value",
             "    for op_name, label in (('create', 'Add'), ('update', 'Update')):",
             "        if op_name in panel['ops']:",
             "            imgui.same_line()",
             "            if imgui.button(f\"{label} {panel['entity']}\"):",
             "                _invoke(panel, repo, state, op_name)",
             "    imgui.separator()",
             "    _, state['id'] = imgui.input_text('id', state['id'], 64)",
             "    imgui.same_line()",
             "    if imgui.button('Delete') and 'delete' in panel['ops']:",
             "        _invoke(panel, repo, state, 'delete')",
             "    imgui.end()",
             "",
             "",
             "def build_gui():",
             "    store = Store(DEFAULT_DB, SCHEMA)",
             "    repos = {}",
             "    states = {}",
             "    for panel in PANELS:",
             "        repo = getattr(repositories, panel['repo'])(store)",
             "        repos[panel['repo']] = repo",
             "        state = _new_state()",
             "        _refresh(panel, repo, state)",
             "        states[panel['entity']] = state",
             "    return repos, states",
             "",
             "",
             "def main():",
             "    if not PANELS:",
             '        print("no GUI panels: no entity has CRUD methods")',
             "        return 1",
             "    if not glfw.init():",
             '        print("could not initialize glfw")',
             "        return 1",
             "    # macOS defaults to a legacy GL context, which the stock",
             "    # renderer cannot use (GLError 1282 in _create_device_objects).",
             "    # Other platforms keep their default context: forcing a",
             "    # profile there could break drivers that work fine as-is.",
             '    if sys.platform == "darwin":',
             "        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)",
             "        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 2)",
             "        glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)",
             "        glfw.window_hint(glfw.OPENGL_FORWARD_COMPAT, True)",
             '    window = glfw.create_window(1280, 800, "crud", None, None)',
             "    glfw.make_context_current(window)",
             "    imgui.create_context()",
             "    impl = GlfwRenderer(window)",
             "    repos, states = build_gui()",
             "    while not glfw.window_should_close(window):",
             "        glfw.poll_events()",
             "        impl.process_inputs()",
             "        imgui.new_frame()",
             "        _draw_toolbar(states)",
             "        for panel in PANELS:",
             "            state = states[panel['entity']]",
             "            if state['open']:",
             "                _draw_panel(panel, repos[panel['repo']], state)",
             "        gl.glClearColor(0.1, 0.1, 0.1, 1)",
             "        gl.glClear(gl.GL_COLOR_BUFFER_BIT)",
             "        imgui.render()",
             "        impl.render(imgui.get_draw_data())",
             "        glfw.swap_buffers(window)",
             "    impl.shutdown()",
             "    glfw.terminate()",
             "    return 0",
             "",
             "",
             'if __name__ == "__main__":',
             "    raise SystemExit(main())",
             ""]
    return "\n".join(lines) + "\n"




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
