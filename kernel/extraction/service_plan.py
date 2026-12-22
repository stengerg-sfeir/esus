"""The closed service set step E is allowed to emit.

Only the schema facts are mechanical:

* the entities of `data_models` and `components.crud_services` own an
  `EntityRepository`, which carries the standard CRUD methods;
* an adapter or persistence interface already present in a resumed run keeps
  its exact name.

Everything that is business behaviour — a lending service, a report service,
a restock capability — is proposed by the small plan call from the
intentions, with a responsibility or `unknown`. No command verb, service-name
prefix/suffix or name fragment is used to invent a service here.

The result is a finite set, and `grammar_open.service_contracts(names)` turns it
into the only service names the model can write. The model still chooses every
method, parameter, return type and error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from kernel.extraction.interfaces import normalize
from kernel.extraction.ordering import name_key

SERVICE_MENTION_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*Service\b")

MAX_SERVICES = 20
MAX_PLANNED_CUSTOM_SERVICES = 8

UNKNOWN_RESPONSIBILITIES = frozenset({
    "", "unknown", "n/a", "na", "none", "null", "todo", "tbd",
})


@dataclass(frozen=True)
class ServicePlan:
    """The allowed service names and the evidence for each name."""

    names: tuple
    evidence: tuple

    def reason(self, name):
        for candidate, reason in self.evidence:
            if candidate == name:
                return reason
        return ""

    def evidence_block(self):
        lines = []
        for name, reason in self.evidence:
            lines.append(f"{name}: {reason}" if reason else name)
        return "\n".join(lines)


def command_leaves(components):
    """The structured command leaves, for the coverage context of the plan call."""
    comp = _components(components)
    facade = comp.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return ()
    leaves = []
    for command in _dicts(invocation.get("commands")):
        name = _name(command.get("name"))
        if not name:
            continue
        subs = _dicts(command.get("subcommands"))
        if subs:
            for sub in subs:
                sub_name = _name(sub.get("name"))
                if sub_name:
                    leaves.append(f"{name} {sub_name}")
        else:
            leaves.append(name)
    return tuple(leaves)


def derive(data_models, components, adapters=None, persistence_ports=None,
           log=None):
    """Return the schema-only plan: repositories plus existing interfaces.

    No command surface is read here. A command such as `product restock` does
    not mechanically create `ProductService`; that is a business-service
    decision made by the plan call and by the downstream coverage check.
    """
    comp = _components(components)
    entities = _entities(data_models, comp)
    if not entities:
        if log is not None:
            log.write("[!] service plan: no entities in data_models or crud_services")
        return None

    evidence = {}

    def add(name, reason):
        if not name:
            return
        evidence.setdefault(name, [])
        if reason and reason not in evidence[name]:
            evidence[name].append(reason)

    for entity in entities:
        add(f"{entity}Repository", f"entity {entity}")

    # These names come from archived documents, not from a heuristic. They are
    # kept so resuming a run does not lose an established interface.
    for target in _adapter_targets(adapters):
        add(target, "existing adapter")
    for interface in _persistence_interfaces(persistence_ports):
        add(interface, "persistence port")

    if len(evidence) > MAX_SERVICES:
        if log is not None:
            log.write(
                f"[!] service plan: {len(evidence)} services exceed the "
                f"{MAX_SERVICES}-service cap"
            )
        return None

    ordered = sorted(evidence, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple(
            (name, "; ".join(evidence[name])) for name in ordered
        ),
    )


def apply_model_plan(plan, payload, log=None):
    """Add services proposed by the model, without name heuristics.

    The model must provide a responsibility for each service. `unknown` is the
    explicit escape hatch: such a service is dropped. A name already in the
    mechanical plan is dropped too, and two services with the same normalised
    responsibility are collapsed to the first one.
    """
    if plan is None or not isinstance(payload, list):
        return plan

    reasons = dict(plan.evidence)
    seen_names = {normalize(name) for name in reasons}
    seen_responsibilities = set()
    added = 0

    for item in payload:
        if not isinstance(item, dict):
            continue
        name = _name(item.get("service_name"))
        responsibility = _name(
            item.get("responsibility") or item.get("evidence")
        )
        if not name or not responsibility:
            continue
        if not name.endswith("Service"):
            continue
        normalized_name = normalize(name)
        if normalized_name in seen_names:
            if log is not None:
                log.write(
                    f"[ok] service plan: dropped `{name}` — already in the "
                    "mechanical plan"
                )
            continue
        normalized_responsibility = normalize(responsibility)
        if normalized_responsibility in UNKNOWN_RESPONSIBILITIES:
            if log is not None:
                log.write(
                    f"[ok] service plan: dropped `{name}` — responsibility "
                    "is unknown"
                )
            continue
        if normalized_responsibility in seen_responsibilities:
            if log is not None:
                log.write(
                    f"[ok] service plan: dropped `{name}` — responsibility "
                    "duplicates an earlier service"
                )
            continue
        if added >= MAX_PLANNED_CUSTOM_SERVICES:
            break

        reasons[name] = f"model plan: {responsibility}"
        seen_names.add(normalized_name)
        seen_responsibilities.add(normalized_responsibility)
        added += 1

    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def apply_service_decisions(plan, responsibilities, decisions, entities,
                            log=None):
    """Add only the responsibilities whose owner is explicit `service`.

    The responsibility ids are validated against stage 1, the root entity
    against the extracted models, and a service name against the mechanical
    repositories. A repository/none/unknown decision never creates a service.
    """
    if plan is None:
        return plan
    responsibility_text = {}
    for item in responsibilities or ():
        if not isinstance(item, dict):
            continue
        identifier = _name(item.get("id"))
        if identifier:
            responsibility_text[identifier] = _name(
                item.get("responsibility")) or ""
    entity_names = {normalize(name) for name in entities or ()}
    reasons = dict(plan.evidence)
    seen = {normalize(name) for name in reasons}
    used_responsibilities = {}
    added = 0
    for decision in decisions or ():
        if not isinstance(decision, dict):
            continue
        owner = str(decision.get("owner") or "").strip().lower()
        if owner != "service":
            continue
        identifier = _name(decision.get("responsibility"))
        service_name = _name(decision.get("service_name"))
        rationale = _name(decision.get("rationale"))
        raw_roots = decision.get("root_entities")
        if isinstance(raw_roots, str):
            raw_roots = [raw_roots]
        roots = [
            _name(item) for item in raw_roots or ()
            if _name(item) is not None
        ]
        if identifier not in responsibility_text or not service_name:
            if log is not None:
                log.write(
                    f"[!] service decisions: ignored invalid service decision "
                    f"{decision!r}")
            continue
        if not service_name.endswith("Service") or not rationale or not roots:
            if log is not None:
                log.write(
                    f"[!] service decisions: {service_name or identifier} "
                    "needs a Service name, a rationale and root_entities")
            continue
        if any(normalize(root) not in entity_names for root in roots):
            if log is not None:
                log.write(
                    f"[!] service decisions: {service_name} has unknown root "
                    f"{roots!r} — ignored")
            continue
        if identifier in used_responsibilities:
            continue
        normalized_name = normalize(service_name)
        if normalized_name in seen and normalized_name not in {
                normalize(name) for name in used_responsibilities.values()}:
            # A repository (or a different existing service) cannot be
            # redefined by a decision. Existing decision services may collect
            # more responsibilities.
            continue
        evidence = responsibility_text[identifier]
        if rationale and rationale not in evidence:
            evidence = f"{evidence}; {rationale}"
        if decision.get("evidence"):
            evidence = f"{evidence}; {decision.get('evidence')}"
        reasons[service_name] = (
            f"{reasons[service_name]}; {evidence}"
            if service_name in reasons else evidence
        )
        seen.add(normalized_name)
        used_responsibilities[identifier] = service_name
        added += 1
    if log is not None and added:
        log.write(
            f"[ok] service decisions: {added} responsibility-led service "
            "assignment(s)")
    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def _term_variants(value):
    """Normalized forms of a name and its common plural spelling."""
    base = normalize(value)
    if not base:
        return set()
    values = {base}
    if base.endswith("ies") and len(base) > 3:
        values.add(base[:-3] + "y")
    elif base.endswith("es") and len(base) > 2:
        values.add(base[:-2])
    elif base.endswith("s") and len(base) > 1:
        values.add(base[:-1])
    return values


def _inventory_clauses(inventory):
    if isinstance(inventory, dict) and "specification_audit" in inventory:
        inventory = inventory.get("specification_audit") or {}
    records = inventory.get("clauses") if isinstance(inventory, dict) else ()
    return {
        record.get("id"): record
        for record in records or ()
        if isinstance(record, dict) and record.get("id")
    }


def mechanical_capabilities(capabilities, inventory, data_models, components,
                            responsibilities):
    """Capabilities whose whole content is repository CRUD/query/data shape.

    The action vocabulary comes from the extracted command surface and its
    CRUD operations, not from a hand-written verb list.  A clause that only
    lists fields of one entity is data shape.  A capability carrying a
    validation responsibility is deliberately kept as a service candidate:
    it may encode a real policy.
    """
    clauses = _inventory_clauses(inventory)
    comp = _components(components)
    models = data_models
    if isinstance(models, dict):
        models = models.get("data_models") or ()
    entity_variants = {}
    field_terms = set()
    for model in _dicts(models):
        name = _name(model.get("name"))
        if not name:
            continue
        entity_variants[name] = _term_variants(name)
        for field in _dicts(model.get("fields")):
            field_name = _name(field.get("name"))
            if field_name:
                field_terms.update(_term_variants(field_name))
    for item in _dicts(comp.get("crud_services")):
        name = _name(item.get("entity"))
        if name:
            entity_variants.setdefault(name, _term_variants(name))
    if not entity_variants:
        return ()

    mechanical_actions = set()
    for item in _dicts(comp.get("crud_services")):
        for operation in item.get("operations") or ():
            mechanical_actions.update(_term_variants(operation))
    facade = comp.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else {}
    commands = _dicts(invocation.get("commands")
                      if isinstance(invocation, dict) else ())
    entity_terms = set().union(*entity_variants.values())
    field_and_key_terms = field_terms | entity_terms | {"id"}
    for command in commands:
        root = normalize(command.get("name"))
        if root not in entity_terms:
            continue
        for subcommand in _dicts(command.get("subcommands")):
            options = [
                normalize(option.get("name"))
                for option in _dicts(subcommand.get("options"))
                if _name(option.get("name"))
            ]
            if all(option in field_and_key_terms or not option
                   for option in options):
                name = _name(subcommand.get("name"))
                if name:
                    mechanical_actions.add(normalize(name))

    def clause_is_mechanical(clause):
        actions = set()
        for action in clause.get("actions") or ():
            actions.update(_term_variants(action))
        source = str(clause.get("source") or "").lower()
        # Multi-entity atomic creation is a business transaction, not a
        # mechanical repository wrapper even when its verbs are CRUD-like.
        if "atomically" in source and "create" in actions:
            return False
        if actions and actions <= mechanical_actions:
            return True
        objects = set()
        for value in clause.get("objects") or ():
            objects.update(_term_variants(value))
        field_hits = objects & field_terms
        entity_hits = {
            name for name, variants in entity_variants.items()
            if objects & variants
        }
        if len(entity_hits) != 1:
            return False
        # A single-entity clause that names one of that entity's fields and
        # no other entity is a data/query shape.  This covers a search clause
        # even when the stage's surface is still the flat CRUD plan and has
        # not yet been expanded into its command/subcommand form.
        return bool(field_hits)

    validation_caps = {
        str(item.get("capability") or "").strip()
        for item in responsibilities or ()
        if isinstance(item, dict)
        and str(item.get("kind") or "").strip() == "validation"
    }
    mechanical = set()
    for capability in capabilities or ():
        if not isinstance(capability, dict):
            continue
        identifier = str(capability.get("id") or "").strip()
        clause_ids = [
            str(value).strip() for value in capability.get("clause_ids") or ()
            if str(value).strip()
        ]
        if (not identifier or identifier in validation_caps or not clause_ids):
            continue
        if all(
                clause_id in clauses
                and clause_is_mechanical(clauses[clause_id])
                for clause_id in clause_ids):
            mechanical.add(identifier)
    return tuple(sorted(mechanical, key=name_key))


def apply_owner_decisions(capabilities, payload, decisions):
    """Apply frozen human service-owner decisions before normalizing ties.

    A decision names one capability and its canonical service owner (roots,
    rationale and service name); every competing proposal for that capability
    is removed first, so the frozen choice is never left as a duplicate.
    """
    if not isinstance(payload, dict) or not decisions:
        return payload
    capability_ids = {
        str(item.get("id") or "").strip()
        for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    }
    services = []
    for service in payload.get("services") or ():
        if not isinstance(service, dict):
            continue
        services.append({
            **service,
            "capabilities": list(service.get("capabilities") or ()),
        })
    non_service = [
        dict(item) for item in payload.get("non_service_capabilities") or ()
        if isinstance(item, dict)
    ]
    for decision in decisions or ():
        if not isinstance(decision, dict):
            continue
        capability = str(decision.get("capability") or "").strip()
        if not capability or capability not in capability_ids:
            continue
        owner = str(decision.get("owner") or "service").strip().lower()
        service_name = _name(decision.get("service_name"))
        for service in services:
            service["capabilities"] = [
                value for value in service.get("capabilities") or ()
                if str(value).strip() != capability
            ]
        services = [
            service for service in services if service.get("capabilities")
        ]
        non_service = [
            item for item in non_service
            if str(item.get("capability") or "").strip() != capability
        ]
        if owner == "service" and service_name:
            existing = next(
                (service for service in services
                 if normalize(service.get("service_name") or "")
                 == normalize(service_name)), None)
            roots = list(decision.get("root_entities") or ())
            rationale = str(decision.get("rationale") or "")
            if existing is not None:
                existing["capabilities"].append(capability)
                if roots:
                    existing["root_entities"] = roots
                if rationale:
                    existing["rationale"] = rationale
            else:
                services.append({
                    "service_name": service_name,
                    "root_entities": roots,
                    "rationale": rationale,
                    "capabilities": [capability],
                })
        else:
            non_service.append({
                "capability": capability,
                "owner": owner or "repository",
                "rationale": str(decision.get("rationale") or ""),
            })
    return {**payload, "services": services,
            "non_service_capabilities": non_service}


def normalize_assignments(capabilities, payload, log=None, mechanical_ids=(),
                          preferred_names=(), owner_decisions=()):
    """Give every capability exactly one owner.

    A service owner wins over a non-service owner when the model emits both.
    Multiple services are resolved by the lexicographically first service name,
    which keeps the result independent of model emission order.  When a frozen
    decision carries the only service holder for a single-service prompt, that
    holder is the canonical name, so downstream decisions keep applying.
    """
    if not isinstance(payload, dict):
        return payload
    payload = apply_owner_decisions(capabilities, payload, owner_decisions)
    mechanical = {
        str(value).strip() for value in mechanical_ids or () if str(value).strip()
    }
    preferred = tuple(
        str(value).strip() for value in preferred_names or ()
        if str(value).strip().endswith("Service")
    )
    capability_ids = {
        item.get("id") for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    }
    service_records = []
    for service in payload.get("services") or ():
        if not isinstance(service, dict):
            continue
        name = _name(service.get("service_name"))
        caps = [
            str(value).strip() for value in service.get("capabilities") or ()
            if str(value).strip() in capability_ids
        ]
        if not name or not caps:
            continue
        service_records.append((service, name, list(dict.fromkeys(caps))))
    service_candidates = {}
    for _service, name, caps in service_records:
        for capability in caps:
            service_candidates.setdefault(capability, []).append(name)
    chosen = {}
    ambiguous_owners = []
    for capability, names in service_candidates.items():
        normalized = {normalize(name) for name in names}
        if len(normalized) == 1:
            chosen[capability] = sorted(names, key=name_key)[0]
        else:
            # Different services claiming one capability are a semantic
            # ambiguity, not an ordering detail.  Keep every claimant so
            # coverage reports the duplicate and the attended review can
            # choose the owner; never pick one by lexical name.
            ambiguous_owners.append(capability)
    cleaned_services = []
    moved_mechanical = []
    for service, name, caps in service_records:
        kept = [
            cap for cap in caps
            if cap in ambiguous_owners or chosen.get(cap) == name
        ]
        business = [cap for cap in kept if cap not in mechanical]
        moved_mechanical.extend(cap for cap in kept if cap in mechanical)
        if business:
            cleaned_services.append({**service, "capabilities": business})
    if len(cleaned_services) == 1 and len(preferred) == 1:
        service = cleaned_services[0]
        if service.get("service_name") != preferred[0]:
            cleaned_services = [{**service, "service_name": preferred[0]}]
    non_service = []
    seen = set()
    for item in payload.get("non_service_capabilities") or ():
        if not isinstance(item, dict):
            continue
        capability = str(item.get("capability") or "").strip()
        if capability not in capability_ids or capability in seen:
            continue
        if capability in chosen:
            # A service won this capability; a simultaneous non-service
            # proposal is ignored.  Do not mark it seen before that service
            # survives the mechanical filter below.
            continue
        seen.add(capability)
        non_service.append(item)
    for capability in moved_mechanical:
        if capability in seen:
            continue
        seen.add(capability)
        non_service.append({
            "capability": capability,
            "owner": "repository",
            "rationale": (
                "Mechanical CRUD/query/data capability: a repository operation "
                "or the data model owns it, so it cannot justify a service."
            ),
        })
    for capability in sorted(mechanical):
        if capability not in capability_ids or capability in seen:
            continue
        seen.add(capability)
        moved_mechanical.append(capability)
        non_service.append({
            "capability": capability,
            "owner": "repository",
            "rationale": (
                "Mechanical CRUD/query/data capability: a repository operation "
                "or the data model owns it, so it cannot justify a service."
            ),
        })
    result = {
        **payload,
        "services": cleaned_services,
        "non_service_capabilities": non_service,
    }
    if log is not None:
        if ambiguous_owners:
            log.write(
                "[!] capability services: ambiguous service owners for "
                + ", ".join(sorted(ambiguous_owners))
            )
        if moved_mechanical:
            log.write(
                "[ok] capability services: moved mechanical capabilities to "
                "repository: " + ", ".join(sorted(set(moved_mechanical))))
    return result


def assignment_coverage(capabilities, payload):
    """Measure whether service/non-service decisions assign every capability once."""
    capability_ids = [
        item.get("id") for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    ]
    expected = set(capability_ids)
    seen = set()
    duplicates = []
    invalid = []
    for service in (payload.get("services") if isinstance(payload, dict) else ()) or ():
        if not isinstance(service, dict):
            continue
        for capability in service.get("capabilities") or ():
            capability = str(capability).strip()
            if capability not in expected:
                invalid.append(capability)
            elif capability in seen:
                duplicates.append(capability)
            else:
                seen.add(capability)
    for item in (payload.get("non_service_capabilities")
                 if isinstance(payload, dict) else ()) or ():
        if not isinstance(item, dict):
            continue
        capability = str(item.get("capability") or "").strip()
        if capability not in expected:
            invalid.append(capability)
        elif capability in seen:
            duplicates.append(capability)
        else:
            seen.add(capability)
    return {
        "expected": len(expected),
        "covered": len(expected & seen),
        "missing": sorted(expected - seen),
        "duplicates": sorted(set(duplicates)),
        "invalid": sorted(set(invalid)),
        "ratio": (len(expected & seen) / len(expected)) if expected else 1.0,
    }


def canonicalize_rationales(payload, capabilities, responsibilities):
    """Replace model-written rationales with a deterministic template.

    The rationale is evidence for the service boundary, not a judgement the
    model needs to phrase.  Model prose (`query and transaction
    responsibilities` vs `query and transactional responsibilities`) differs
    across backends even when every input document is identical.  Build the
    evidence from the stable identifiers already present in the plan.
    """
    if not isinstance(payload, dict):
        return payload
    capability_order = {
        str(item.get("id")).strip(): index
        for index, item in enumerate(capabilities or ())
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    capability_labels = {
        str(item.get("id")).strip(): str(item.get("capability") or "").strip()
        for item in capabilities or ()
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    responsibilities_by_capability = {}
    responsibility_texts = {}
    for item in responsibilities or ():
        if not isinstance(item, dict):
            continue
        capability = str(item.get("capability") or "").strip()
        identifier = str(item.get("id") or "").strip()
        kind = str(item.get("kind") or "unknown").strip() or "unknown"
        if capability and identifier:
            responsibilities_by_capability.setdefault(capability, []).append(
                (identifier, kind))
            text = str(item.get("responsibility") or "").strip()
            if text:
                responsibility_texts[identifier] = text

    def capability_order_key(value):
        return (
            capability_order.get(value, 10**9),
            name_key(value),
        )

    def capability_summary(capability_ids):
        labels = []
        for capability in sorted(set(capability_ids), key=capability_order_key):
            label = capability_labels.get(capability)
            labels.append(f"{capability} ({label})" if label else capability)
        return "; ".join(labels) if labels else "no capability"

    def responsibility_summary(capability_ids):
        seen = set()
        summary = []
        for capability in sorted(set(capability_ids),
                                 key=capability_order_key):
            for identifier, kind in responsibilities_by_capability.get(
                    capability, ()):
                if identifier in seen:
                    continue
                seen.add(identifier)
                text = responsibility_texts.get(identifier)
                line = f"{identifier} ({kind})"
                if text:
                    line += f": {text}"
                summary.append(line)
        return "; ".join(summary)

    services = []
    for service in payload.get("services") or ():
        if not isinstance(service, dict):
            continue
        raw_caps = [
            str(value).strip() for value in service.get("capabilities") or ()
            if str(value).strip()
        ]
        raw_roots = [
            str(value).strip() for value in service.get("root_entities") or ()
            if str(value).strip()
        ]
        name = str(service.get("service_name") or "").strip() or "Service"
        roots = ", ".join(sorted(set(raw_roots), key=name_key))
        rationale = (
            f"{name} is the planned business service for "
            f"{capability_summary(raw_caps)} over root entities {roots}."
        )
        responsibilities = responsibility_summary(raw_caps)
        if responsibilities:
            rationale += f" It owns responsibilities {responsibilities}."
        services.append({**service, "rationale": rationale})
    non_service = []
    for item in payload.get("non_service_capabilities") or ():
        if not isinstance(item, dict):
            continue
        capability = str(item.get("capability") or "").strip()
        owner = str(item.get("owner") or "unknown").strip() or "unknown"
        rationale = (
            f"{capability_summary([capability] if capability else [])} "
            f"is owned by {owner}."
        )
        responsibilities = responsibility_summary(
            [capability] if capability else [])
        if responsibilities:
            rationale += f" Responsibilities: {responsibilities}."
        non_service.append({**item, "rationale": rationale})
    return {**payload, "services": services,
            "non_service_capabilities": non_service}


def apply_capability_services(plan, capabilities, responsibilities, payload,
                              entities, log=None):
    """Add a service set chosen before capability assignment."""
    if plan is None or not isinstance(payload, dict):
        return plan
    capability_text = {}
    for item in capabilities or ():
        if not isinstance(item, dict):
            continue
        identifier = _name(item.get("id"))
        if identifier:
            capability_text[identifier] = _name(item.get("capability")) or ""
    responsibilities_by_capability = {}
    for item in responsibilities or ():
        if not isinstance(item, dict):
            continue
        identifier = _name(item.get("id"))
        capability = _name(item.get("capability"))
        if identifier and capability:
            responsibilities_by_capability.setdefault(capability, []).append(
                (identifier, _name(item.get("responsibility")) or ""))
    entity_names = {normalize(name) for name in entities or ()}
    reasons = dict(plan.evidence)
    seen = {normalize(name) for name in reasons}
    decision_services = set()
    assigned = set()
    added = 0

    def assign_service(service):
        nonlocal added
        if not isinstance(service, dict):
            return
        service_name = _name(service.get("service_name"))
        rationale = _name(service.get("rationale"))
        raw_roots = service.get("root_entities")
        roots = [_name(item) for item in raw_roots or () if _name(item)]
        capability_ids = [
            _name(item) for item in service.get("capabilities") or ()
            if _name(item)
        ]
        if not service_name or not service_name.endswith("Service") \
                or not rationale or not roots or not capability_ids:
            if log is not None:
                log.write(
                    f"[!] capability services: invalid service {service!r}")
            return
        if any(normalize(root) not in entity_names for root in roots):
            if log is not None:
                log.write(
                    f"[!] capability services: {service_name} has unknown "
                    f"root(s) {roots!r} — ignored")
            return
        valid_capabilities = [
            capability for capability in capability_ids
            if capability in capability_text
        ]
        if not valid_capabilities:
            if log is not None:
                log.write(
                    f"[!] capability services: {service_name} names no known "
                    "capability")
            return
        normalized_name = normalize(service_name)
        if normalized_name in seen and normalized_name not in decision_services:
            if log is not None:
                log.write(
                    f"[!] capability services: {service_name} collides with "
                    "an existing repository/service")
            return
        evidence_parts = [rationale]
        for capability in valid_capabilities:
            evidence_parts.append(capability_text[capability])
            evidence_parts.extend(
                text for _identifier, text in
                responsibilities_by_capability.get(capability, ()) if text)
        evidence = "; ".join(part for part in evidence_parts if part)
        reasons[service_name] = (
            f"{reasons[service_name]}; {evidence}"
            if service_name in reasons else evidence
        )
        seen.add(normalized_name)
        decision_services.add(normalized_name)
        for capability in valid_capabilities:
            if capability in assigned:
                if log is not None:
                    log.write(
                        f"[!] capability services: capability {capability} is "
                        "assigned more than once — ignored in the later service")
                continue
            assigned.add(capability)
            added += 1

    for service in payload.get("services") or ():
        assign_service(service)

    for item in payload.get("non_service_capabilities") or ():
        if not isinstance(item, dict):
            continue
        capability = _name(item.get("capability"))
        owner = str(item.get("owner") or "").strip().lower()
        if capability not in capability_text or owner not in (
                "repository", "none", "unknown"):
            if log is not None:
                log.write(
                    f"[!] capability services: invalid non-service decision "
                    f"{item!r}")
            continue
        if capability in assigned:
            if log is not None:
                log.write(
                    f"[!] capability services: capability {capability} is "
                    "assigned more than once")
            continue
        assigned.add(capability)

    missing = sorted(set(capability_text) - assigned)
    if missing and log is not None:
        log.write(
            f"[!] capability services: {len(missing)} capability(ies) not "
            f"assigned: {', '.join(missing)}")
    if log is not None and added:
        log.write(
            f"[ok] capability services: {added} capability(ies) assigned to "
            f"{len(decision_services)} service(s)")
    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def apply_capability_decisions(plan, capabilities, responsibilities, decisions,
                               entities, log=None):
    """Add services decided per capability, allowing multi-root grouping."""
    if plan is None:
        return plan
    capability_text = {}
    for item in capabilities or ():
        if not isinstance(item, dict):
            continue
        identifier = _name(item.get("id"))
        if identifier:
            capability_text[identifier] = _name(item.get("capability")) or ""
    responsibilities_by_capability = {}
    for item in responsibilities or ():
        if not isinstance(item, dict):
            continue
        identifier = _name(item.get("id"))
        capability = _name(item.get("capability"))
        if identifier and capability:
            responsibilities_by_capability.setdefault(capability, []).append(
                (identifier, _name(item.get("responsibility")) or ""))
    entity_names = {normalize(name) for name in entities or ()}
    reasons = dict(plan.evidence)
    seen = {normalize(name) for name in reasons}
    decision_services = set()
    used_capabilities = set()
    added = 0
    for decision in decisions or ():
        if not isinstance(decision, dict):
            continue
        owner = str(decision.get("owner") or "").strip().lower()
        capability = _name(decision.get("capability"))
        if owner != "service":
            continue
        service_name = _name(decision.get("service_name"))
        rationale = _name(decision.get("rationale"))
        raw_roots = decision.get("root_entities")
        if isinstance(raw_roots, str):
            raw_roots = [raw_roots]
        roots = [_name(item) for item in raw_roots or () if _name(item)]
        if capability not in capability_text:
            if log is not None:
                log.write(
                    f"[!] capability decisions: unknown capability {capability!r}")
            continue
        if not service_name or not service_name.endswith("Service") \
                or not rationale or not roots:
            if log is not None:
                log.write(
                    f"[!] capability decisions: {service_name or capability} "
                    "needs a Service name, a rationale and root_entities")
            continue
        if any(normalize(root) not in entity_names for root in roots):
            if log is not None:
                log.write(
                    f"[!] capability decisions: {service_name} has unknown "
                    f"root(s) {roots!r} — ignored")
            continue
        if capability in used_capabilities:
            continue
        normalized_name = normalize(service_name)
        if normalized_name in seen and normalized_name not in decision_services:
            if log is not None:
                log.write(
                    f"[!] capability decisions: {service_name} collides with "
                    "an existing repository/service")
            continue
        evidence_parts = [capability_text[capability]]
        evidence_parts.extend(
            text for _identifier, text in
            responsibilities_by_capability.get(capability, ()) if text)
        evidence_parts.append(rationale)
        if decision.get("evidence"):
            evidence_parts.append(decision["evidence"])
        evidence = "; ".join(part for part in evidence_parts if part)
        reasons[service_name] = (
            f"{reasons[service_name]}; {evidence}"
            if service_name in reasons else evidence
        )
        seen.add(normalized_name)
        decision_services.add(normalized_name)
        used_capabilities.add(capability)
        added += 1
    if log is not None and added:
        log.write(
            f"[ok] capability decisions: {added} capability ownership "
            "decision(s)")
    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def explicit_service_names(intentions):
    """Service names the extracted intentions state, in first-seen order."""
    names = []
    for text in intentions or ():
        if not isinstance(text, str):
            continue
        for name in SERVICE_MENTION_RE.findall(text):
            if name not in names:
                names.append(name)
    return tuple(names)


def apply_explicit_services(plan, intentions, log=None):
    """Add services explicitly named in an intention (`InventoryService`).

    This is a factual fallback for a small model that returns an empty plan:
    the name is written in the extracted intention, not derived from a command
    verb or from a service-name suffix. Existing mechanical names are skipped.
    """
    if plan is None or not isinstance(intentions, (list, tuple)):
        return plan

    reasons = dict(plan.evidence)
    seen = {normalize(name) for name in reasons}
    added = 0
    for index, text in enumerate(intentions, 1):
        if not isinstance(text, str):
            continue
        for name in SERVICE_MENTION_RE.findall(text):
            if normalize(name) in seen:
                continue
            if added >= MAX_PLANNED_CUSTOM_SERVICES:
                break
            reasons[name] = f"intention {index}: {text.strip()}"
            seen.add(normalize(name))
            added += 1
    if log is not None and added:
        log.write(
            f"[ok] service plan: added {added} service name(s) explicitly "
            "named by an intention"
        )
    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def _components(value):
    if not isinstance(value, dict):
        return {}
    nested = value.get("components")
    return nested if isinstance(nested, dict) else value


def _entities(data_models, components):
    names = []
    for model in _dicts(data_models):
        name = _name(model.get("name"))
        if name:
            names.append(name)
    for item in _dicts(components.get("crud_services")):
        name = _name(item.get("entity"))
        if name:
            names.append(name)
    return tuple(sorted(set(names), key=name_key))


def _adapter_targets(adapters):
    if isinstance(adapters, dict):
        adapters = adapters.get("interaction_adapters")
    return tuple(
        name for name in (
            _name(adapter.get("target_service"))
            for adapter in _dicts(adapters)
        )
        if name
    )


def _persistence_interfaces(ports):
    if not isinstance(ports, dict):
        return ()
    return tuple(
        name for name in (
            _name(repo.get("interface_name"))
            for repo in _dicts(ports.get("repositories"))
        )
        if name
    )


def _name(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _dicts(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
