"""The closed service set step E is allowed to emit.

Step E used to choose its own service names. On `prompt_19` that produced nine
services where the command surface and the CRUD list only require a service and
a repository for `Task`: helper services such as `TaskValidationService` or
`TaskErrorService` have no command, no adapter and no repository behind them, so
they only added tokens and later became generation stubs.

This module derives the names from structured documents only:

* the entities of `data_models` and the stored entities of
  `components.crud_services` own an `EntityRepository`, which is also the CRUD
  owner; an `EntityService` is not required just because an entity exists;
* every command leaf whose first word is an entity is served by that entity's
  repository, or by a custom service chosen by the small plan call;
* a command leaf whose first word is not an entity needs a custom service named
  after that word (`borrow` -> `BorrowService`);
* services already targeted by an adapter or declared by a persistence port are
  kept, so a resumed run does not lose an established interface.

The result is a finite set, and `grammar_open.service_contracts(names)` turns it
into the only service names the model can write. The model still chooses every
method, parameter, return type and error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from kernel.extraction.interfaces import normalize
from kernel.extraction.ordering import name_key

# A command that starts with one of these verbs and names no entity cannot be
# assigned to a service from the extracted documents. Returning no plan makes
# the caller use the open grammar instead of inventing an `AddService`.
GENERIC_COMMAND_VERBS = frozenset({
    "add", "create", "delete", "edit", "fetch", "find", "get", "list",
    "read", "remove", "set", "update",
})

# A service whose whole role is a cross-cutting concern is not a domain
# service. The model plan may still propose one for prompt_19; this filter keeps
# the helper shape out of the closed grammar even when the plan text is eager.
HELPER_SERVICE_SUFFIXES = (
    "configuration", "error", "exception", "guard", "handler", "state",
    "status", "transition", "validation",
)

MAX_SERVICES = 20
MAX_PLANNED_CUSTOM_SERVICES = 8


@dataclass(frozen=True)
class ServicePlan:
    """The allowed service names and the structured evidence for each name."""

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


def derive(data_models, components, adapters=None, persistence_ports=None,
           log=None):
    """Return a `ServicePlan`, or None when the command surface is ambiguous.

    A None result is deliberately a fallback, not a failure: the caller keeps
    the historical open grammar and logs that the service set was not closed.
    """
    def fail(reason):
        if log is not None:
            log.write(f"[!] service plan: {reason}")
        return None

    comp = _components(components)
    entities = _entities(data_models, comp)
    if not entities:
        return fail("no entities in data_models or crud_services")

    evidence = {}

    def add(name, reason):
        if not name:
            return
        evidence.setdefault(name, [])
        if reason and reason not in evidence[name]:
            evidence[name].append(reason)

    for entity in entities:
        # CRUD is served by the repository. The entity service exists only for
        # a non-CRUD capability the command surface actually exposes.
        add(f"{entity}Repository", f"entity {entity}")

    for leaf in _command_leaves(comp):
        first = leaf.split()[0] if leaf.split() else ""
        entity = _entity_for(first, entities)
        if entity is not None:
            # The repository is the entity's CRUD owner. Custom behaviour is
            # named by the model plan or by an unmatched command; an
            # `EntityService` here only invited the model to invent confirm/
            # cancel helpers on a library prompt.
            continue
        if normalize(first) in GENERIC_COMMAND_VERBS:
            # A bare `list`/`add` names no aggregate in a structured field. It
            # stays in the command surface for the adapter step, but it does
            # not justify a `ListService`; the entity services/repositories
            # already allow an adapter to target it.
            if log is not None:
                log.write(
                    f"[ok] service plan: command `{leaf}` names no entity — "
                    "left to the adapters, no service added"
                )
            continue
        add(f"{_pascal(first)}Service", f"command {leaf}")

    for target in _adapter_targets(adapters):
        # A resumed adapter may point at an entity service that the mechanical
        # plan no longer needs; repositories cover CRUD. Keep only custom
        # adapter targets, which are the ones the plan cannot derive.
        if _is_entity_service(target, entities):
            continue
        add(target, "existing adapter")
    for interface in _persistence_interfaces(persistence_ports):
        add(interface, "persistence port")

    if not evidence:
        return fail("no service evidence was derived")
    if len(evidence) > MAX_SERVICES:
        return fail(
            f"{len(evidence)} services exceed the {MAX_SERVICES}-service cap"
        )

    ordered = sorted(evidence, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple(
            (name, "; ".join(evidence[name])) for name in ordered
        ),
    )


def command_leaves(components):
    """The structured CLI leaves, for the service-plan prompt and tests."""
    return _command_leaves(_components(components))


def apply_model_plan(plan, payload, entities, log=None):
    """Add the model's custom services to a mechanical plan.

    The plan call is deliberately small: it answers "which custom domain
    services own a capability the command surface or an intention names?", not
    "write the contracts". Helper services and entity services are rejected
    even if the model lists them; repositories are always mechanical.
    """
    if plan is None or not isinstance(payload, list):
        return plan
    entity_services = {
        normalize(f"{entity}Service") for entity in entities or ()
    }
    reasons = dict(plan.evidence)
    added = 0
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = _name(item.get("service_name"))
        evidence = _name(item.get("evidence"))
        if not name or not evidence:
            continue
        if not name.endswith("Service"):
            continue
        normalized = normalize(name)
        if normalized in entity_services:
            continue
        if normalized in {normalize(candidate) for candidate in reasons}:
            continue
        if _helper_service(name):
            if log is not None:
                log.write(
                    f"[ok] service plan: dropped helper service `{name}` "
                    "from the model plan"
                )
            continue
        if added >= MAX_PLANNED_CUSTOM_SERVICES:
            break
        reasons[name] = f"model plan: {evidence}"
        added += 1
    ordered = sorted(reasons, key=name_key)
    return ServicePlan(
        names=tuple(ordered),
        evidence=tuple((name, reasons[name]) for name in ordered),
    )


def _helper_service(name):
    base = name[:-len("Service")] if name.endswith("Service") else name
    normalized = normalize(base)
    return any(normalized.endswith(suffix) for suffix in HELPER_SERVICE_SUFFIXES)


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


def _command_leaves(components):
    facade = components.get("facade")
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


def _is_entity_service(name, entities):
    normalized = normalize(name)
    return any(
        normalized == normalize(f"{entity}Service") for entity in entities or ()
    )


def _entity_for(token, entities):
    wanted = normalize(token)
    if not wanted:
        return None
    for entity in entities:
        if normalize(entity) == wanted:
            return entity
    # A command may use the plural of the entity (`books add`).
    for entity in entities:
        if normalize(entity) + "s" == wanted:
            return entity
    return None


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


def _pascal(text):
    text = str(text or "")
    if any(char.isupper() for char in text):
        return text[:1].upper() + text[1:]
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", text) if part]
    return "".join(part[:1].upper() + part[1:] for part in parts)


def _dicts(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
