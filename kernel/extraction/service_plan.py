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
