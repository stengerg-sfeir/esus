"""Extraction decisions and context loading.

The review sidecars beside the documents (method slots, plans, programs,
grounding, aggregates, surface routes) and the context the emitters consume.
"""

import ast
import json
import os

from kernel import codegen, contract_compiler
from kernel.consistency.loader import load_documents, load_requirements
from kernel.consistency.naming import normalize
from kernel.consistency.report import Report
from kernel.extraction import repairs as extraction_repairs
from kernel.extraction import runner
from kernel.extraction.contracts import (
    contract_for, load_method_contracts,
)
from kernel.extraction.decisions import requirements_sha
from kernel.extraction.provenance import current_provenance, provenance_matches
from kernel.extraction.server_backend import ServerError
from kernel.store_contract import DEFAULT_STORE

from generation.constants import GENERATED_DIR
from generation.stubs.reuse import load_method_repairs


METHOD_SLOTS_NAME = "method_slots.json"


METHOD_SLOTS_KEY = "slots"


METHOD_PLANS_NAME = "method_plans.json"


METHOD_PLANS_KEY = "plans"


METHOD_PROGRAMS_NAME = "method_programs.json"


METHOD_PROGRAMS_KEY = "programs"


GROUNDING_DECISIONS_NAME = "grounding_decisions.json"


AGGREGATE_DECISIONS_NAME = "aggregate_decisions.json"


SURFACE_DECISIONS_NAME = "surface_decisions.json"


SURFACE_DECISIONS_KEY = "decisions"


SURFACE_ROUTE_KIND = "route"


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


def load_grounding_decisions(output_dir, current_sha=None, current_architecture_sha=None):
    """Read review-approved service/command drops, or an empty decision."""
    try:
        with open(os.path.join(output_dir, GROUNDING_DECISIONS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    current = {"requirements_sha": current_sha,
               "architecture_sha256": current_architecture_sha}
    if not provenance_matches(payload, current):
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


def load_aggregate_decisions(output_dir, current_sha=None, current_architecture_sha=None):
    """Read reviewed aggregate group-coverage decisions."""
    try:
        with open(os.path.join(output_dir, AGGREGATE_DECISIONS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    current = {"requirements_sha": current_sha,
               "architecture_sha256": current_architecture_sha}
    if not provenance_matches(payload, current):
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
    provenance = current_provenance(output_dir)
    current = provenance.get("requirements_sha")
    architecture_sha = provenance.get("architecture_sha256")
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
        if not isinstance(payload, dict):
            payload = {}
        records = payload.get(METHOD_SLOTS_KEY)
        if not provenance_matches(payload, provenance):
            dropped += len(records) if isinstance(records, list) else 0
            records = []
        if isinstance(records, list):
            for record in records:
                if isinstance(record, dict) and record.get("holder") and record.get("method"):
                    stamped = record.get("requirements_sha")
                    if current is None or stamped != current:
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
        if not isinstance(payload, dict):
            payload = {}
        records = payload.get(SURFACE_DECISIONS_KEY)
        if not provenance_matches(payload, provenance):
            dropped_routes += len(records) if isinstance(records, list) else 0
            records = []
        if isinstance(records, list):
            for record in records:
                if not (isinstance(record, dict)
                        and record.get("kind") == SURFACE_ROUTE_KIND
                        and record.get("command") and record.get("flag")
                        and record.get("service") and record.get("method")):
                    continue
                stamped = record.get("requirements_sha")
                if current is None or stamped != current:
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
        if not isinstance(payload, dict):
            payload = {}
        stamped = payload.get("requirements_sha")
        if provenance_matches(payload, provenance) and stamped == current:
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
        if not isinstance(payload, dict):
            payload = {}
        stamped = payload.get("requirements_sha")
        if provenance_matches(payload, provenance) and stamped == current:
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
    decisions = load_grounding_decisions(
        output_dir, current, architecture_sha)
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
        "method_repairs": load_method_repairs(
            output_dir, current, architecture_sha),
        "architecture_sha256": architecture_sha,
        "requirements": requirements_text,
    }

