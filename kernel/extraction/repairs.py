"""The two contradictions a grammar cannot express, removed deterministically.

The project's rule is consistency *by construction*: a value that must not exist
is made unrepresentable in the GBNF, and a prompt sentence is the second line of
defence, not the first. Three defects stay outside both, because they are global
properties of the document rather than the shape of any one field:

- **Two declared errors for one missing thing.** `CategoryNotFoundError` and
  `MissingCategoryError` are the same failure; whether two names mean one thing is
  a comparison *between* entries, and GBNF cannot express "distinct subjects over
  an unbounded alphabet" any more than it can express "distinct method names"
  (§9.7). The prompt says one name per failure and the model wrote two.
- **A create that reports a not-found of what it creates.** `create_product`
  raising `ProductNotFoundError` needs the method's *verb* and its *noun* to be
  compared against the error's noun; the contract grammar leaves both names free,
  so it cannot.
- **A transform that does not fit the field's name.** `DECIMAL_TO_CENTS` on
  `copies` needs the field's *name* and its *transform* to agree on a kind of
  value; the adapter grammar closes `transform` to an enum and `field_name` to
  free text, so the pair is not a regular property either.
- **A field sent past its own parameter.** `category_id` mapped into `data`
  while the method declares a `category_id` needs the field's *name* and the
  method's *parameter list* to be compared; neither the prompt block nor the
  grammar relates the two, so it cannot.

This is the same move as `dedupe.py` (§9.7): a *removal* of something that
contradicts the rest of the document, never the invention or rewriting of a
value. Every decision is logged, and the predicates are imported from
`kernel.consistency` — the checker is the single definition of each
contradiction, so a repair and the rule that reports it can never disagree. Run
after every step that produces the documents it touches, and before writing.
"""

import json
import re
from pathlib import Path

from kernel import pattern_rules
from kernel.consistency import checks_adapters, checks_errors, checks_models
from kernel.consistency import checks_surface as surface_checks
from kernel.consistency.methods import PLACEHOLDER_VALUES, param_names
from kernel.consistency.naming import normalize
from kernel.extraction.provenance import current_provenance, provenance_matches, stamp_payload

from kernel.codegen import (
    bind_field, classify_crud, is_entity_type, is_mapping_type, option_dest,
    pagination_params,
)


def repair_nested_declarations(holders, log, document="document"):
    """Drop class declarations the model nested inside another holder's methods.

    A service document is a list of services and a persistence document a list
    of repositories; a method named like a sibling holder, with no parameters
    and no return type, is a declaration that landed one level too deep. The
    grammar permits it because method names are free text — library's
    `BookRepository` ended up with `AuthorRepository`, `MemberRepository`,
    `LoanRepository` and `LibraryService` as "methods", which then became
    zero-argument stubs and LLM targets of their own. A real method is never
    named after a sibling class, so dropping the entry cannot lose a callable.
    """
    if not isinstance(holders, list):
        return holders
    declared = set()
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name")
        if isinstance(name, str) and name.strip():
            declared.add(normalize(name))
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        methods = holder.get("methods")
        if not isinstance(methods, list):
            continue
        owner = (holder.get("service_name")
                 or holder.get("interface_name") or "?")
        kept = []
        for method in methods:
            name = method.get("name") if isinstance(method, dict) else None
            if (isinstance(name, str)
                    and name.endswith(("Repository", "Service"))
                    and not method.get("params")
                    and method.get("return_type") in (None, "", "None", "void")):
                if log is not None:
                    log.write(
                        f"[ok] step {document}: dropped nested declaration "
                        f"'{name}' from {owner}.methods")
                continue
            kept.append(method)
        holder["methods"] = kept
    return holders


def _class_name(value):
    """A deterministic class-style spelling of an identifier.

    `expense_service`, `Expense-Service` and `expense_service` all become
    `ExpenseService`; an already class-shaped name is returned unchanged.  This
    is only used for names the grammar should have closed; it is not a general
    renamer and never touches fields or methods.
    """
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", text) if part]
    if len(parts) > 1:
        text = "".join(part[:1].upper() + part[1:] for part in parts)
    return text[:1].upper() + text[1:]


def _with_role_suffix(value, default):
    """Return `value` with a `Service` or `Repository` suffix.

    A name that already ends in a role word keeps that role; a manager/handler
    is treated as the supplied default.  The suffix is the part the rest of the
    pipeline reads, so it is made explicit rather than guessed again later.
    """
    text = _class_name(value)
    if not text:
        return ""
    lowered = text.lower()
    for suffix in ("Repository", "Service"):
        if lowered.endswith(suffix.lower()) and len(text) > len(suffix):
            return text[:-len(suffix)] + suffix
    for suffix in ("Manager", "Handler", "Controller"):
        if lowered.endswith(suffix.lower()) and len(text) > len(suffix):
            return text[:-len(suffix)] + default
    if lowered.endswith("repo") and len(text) > len("repo"):
        return text[:-len("repo")] + "Repository"
    return text + default


def _with_error_suffix(value):
    """Return `value` ending in `Error` or `Exception`, preserving either."""
    text = _class_name(value)
    if not text:
        return ""
    lowered = text.lower()
    for suffix in ("Error", "Exception"):
        if lowered.endswith(suffix.lower()) and len(text) > len(suffix):
            return text[:-len(suffix)] + suffix
    return text + "Error"


def _remap_reference(value, mapping):
    """Remap a `Holder.method` reference, or a bare holder name."""
    if not isinstance(value, str) or not mapping:
        return value
    head, separator, tail = value.partition(".")
    renamed = mapping.get(normalize(head))
    if renamed is None:
        return value
    return f"{renamed}{separator}{tail}" if separator else renamed


def _service_role(service):
    """Infer whether a suffix-less holder is a service or a repository.

    The service document is where domain services live; repositories are
    completed mechanically under `<Entity>Repository` and appear again in the
    persistence ports.  A bare name here is therefore treated as a service
    unless its own spelling already says repository.  The ports themselves are
    always canonicalised with the repository suffix below.
    """
    name = service.get("service_name") if isinstance(service, dict) else None
    if not isinstance(name, str) or not name.strip():
        return "Service"
    lowered = name.lower()
    if lowered.endswith(("repository", "repo")):
        return "Repository"
    return "Service"


def repair_holder_names(documents, contracts=None, log=None):
    """Give services, repositories and errors their role suffix and remap refs.

    The extraction grammars now make a suffix-less name unrepresentable, but
    archived documents and older runs still carry bare names.  Renaming is
    deterministic and every reference in the same document set is updated:
    adapter targets, `raises` entries, method-contract holders and repository
    bindings.  The function mutates `documents` (and `contracts` when supplied)
    and returns the contracts it was given.
    """
    if not isinstance(documents, dict):
        return contracts

    services = documents.get("service_contracts")
    errors = documents.get("errors")
    ports = documents.get("persistence_ports")
    adapters = documents.get("interaction_adapters")

    repositories = (ports.get("repositories")
                    if isinstance(ports, dict) else None) or []

    service_map = {}
    error_map = {}
    port_map = {}

    if isinstance(services, list):
        for service in services:
            if not isinstance(service, dict):
                continue
            old = service.get("service_name")
            if not isinstance(old, str) or not old.strip():
                continue
            canonical = _with_role_suffix(old, _service_role(service))
            if canonical != old:
                service_map[normalize(old)] = canonical
                service["service_name"] = canonical

    if isinstance(repositories, list):
        for repository in repositories:
            if not isinstance(repository, dict):
                continue
            old = repository.get("interface_name")
            if not isinstance(old, str) or not old.strip():
                continue
            canonical = _with_role_suffix(old, "Repository")
            if canonical != old:
                port_map[normalize(old)] = canonical
                repository["interface_name"] = canonical

    if isinstance(errors, list):
        for error in errors:
            if not isinstance(error, dict):
                continue
            old = error.get("name")
            if not isinstance(old, str) or not old.strip():
                continue
            canonical = _with_error_suffix(old)
            if canonical != old:
                error_map[normalize(old)] = canonical
                error["name"] = canonical

    if error_map and isinstance(services, list):
        for service in services:
            if not isinstance(service, dict):
                continue
            for method in service.get("methods") or []:
                if not isinstance(method, dict):
                    continue
                raises = method.get("raises")
                if isinstance(raises, list):
                    method["raises"] = [
                        error_map.get(normalize(name), name)
                        if isinstance(name, str) else name
                        for name in raises
                    ]

    if service_map and isinstance(adapters, list):
        for adapter in adapters:
            if isinstance(adapter, dict):
                target = adapter.get("target_service")
                if isinstance(target, str):
                    adapter["target_service"] = service_map.get(
                        normalize(target), target)

    if isinstance(contracts, list):
        for record in contracts:
            if not isinstance(record, dict):
                continue
            holder = record.get("holder")
            if isinstance(holder, str):
                record["holder"] = service_map.get(normalize(holder), holder)
            for binding in record.get("bindings") or []:
                if isinstance(binding, dict):
                    binding["repository"] = _remap_reference(
                        binding.get("repository"), port_map)
            for create in record.get("creates") or []:
                if isinstance(create, dict):
                    create["call"] = _remap_reference(
                        create.get("call"), port_map)
            for effect in record.get("effects") or []:
                if isinstance(effect, dict):
                    effect["write"] = _remap_reference(
                        effect.get("write"), port_map)

    renamed = len(service_map) + len(port_map) + len(error_map)
    if renamed and log is not None:
        names = list(service_map.values()) + list(port_map.values()) \
            + list(error_map.values())
        log.write(
            f"[ok] step names: canonicalized {renamed} name suffix(es): "
            f"{', '.join(names[:8])}")
    return contracts


def repair_errors(errors, services, log):
    """Remove the two error-registry contradictions; return `(errors, services)`.

    The order matters: duplicates are resolved (and their `raises` references
    redirected) *before* the create/not-found raises are dropped, so a reference
    that becomes contradictory only after a redirect is still caught.

    Doing nothing to a document that cannot hold the defect is deliberate: a
    program with no services and a clean registry passes through untouched.
    """
    errors, services = _resolve_duplicate_subjects(errors, services, log)
    services = _drop_contradictory_raises(services, log)
    return errors, services


def repair_unknown_raises(errors, services, requirements, log):
    """Make every raised error name resolvable.

    A service contract may name an error the registry does not declare. That
    is a hard generator blocker, not a review decision. Two generic outcomes
    are safe:

    - a validation-shaped name (`Invalid…`) the requirements never ground is
      removed from `raises`, because the prompt does not establish that check;
    - any other raised name is registered as a small error class, preserving
      the declared failure surface.
    """
    if not isinstance(services, list):
        return errors, services
    registry = errors if isinstance(errors, list) else []
    names = {
        item.get("name") for item in registry
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    lowered = (requirements or "").lower()
    for service in services:
        if not isinstance(service, dict):
            continue
        service_name = service.get("service_name") or "Service"
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            method_name = method.get("name") or "method"
            raises = method.get("raises")
            if not isinstance(raises, list):
                continue
            kept = []
            for raw in raises:
                if not isinstance(raw, str) or not raw.strip():
                    kept.append(raw)
                    continue
                name = raw.rsplit(".", 1)[-1]
                if name in names:
                    kept.append(raw)
                    continue
                alias = _not_found_alias(name, names)
                if alias is not None:
                    kept.append(alias)
                    if log is not None:
                        log.write(
                            f"[ok] step errors: {service_name}.{method_name} "
                            f"raise '{name}' normalized to '{alias}'")
                    continue
                if _is_validation_error(name) and not _validation_word_grounded(
                        name, lowered):
                    if log is not None:
                        log.write(
                            f"[ok] step errors: dropped unregistered validation "
                            f"raise '{name}' from {service_name}.{method_name}")
                    continue
                registry.append({
                    "name": name,
                    "base": _base_for_error(name),
                    "scope": "method",
                    "description": (
                        f"Raised by {service_name}.{method_name} when the "
                        "requested operation is not valid."
                    ),
                })
                names.add(name)
                kept.append(raw)
                if log is not None:
                    log.write(
                        f"[ok] step errors: registered raised error '{name}' "
                        f"from {service_name}.{method_name}")
            method["raises"] = kept
    return registry, services




def _not_found_alias(name, names):
    """The already-registered not-found name with the other Error/Exception suffix."""
    for suffix in ("NotFoundError", "NotFoundException"):
        if not name.endswith(suffix):
            continue
        prefix = name[: -len(suffix)]
        wanted = {
            normalize(f"{prefix}NotFoundError"),
            normalize(f"{prefix}NotFoundException"),
        }
        for existing in names or ():
            if (normalize(existing) in wanted
                    and normalize(existing) != normalize(name)):
                return existing
    return None


def _base_for_error(name):
    """A conservative Python base for a raised-but-undeclared error name."""
    lowered = name.lower()
    if "notfound" in lowered or "missing" in lowered:
        return "LookupError"
    if "permission" in lowered or "forbidden" in lowered:
        return "PermissionError"
    if "invalid" in lowered or "stock" in lowered or "price" in lowered \
            or "name" in lowered:
        return "ValueError"
    if "state" in lowered or "transition" in lowered:
        return "RuntimeError"
    return "RuntimeError"


# --- a declared error nothing raises and the requirements never name ---------------

# Too common to prove an error is grounded on their own: every name ends in one,
# and "invalid" is the shape this repair exists to remove, not evidence for it.
_GROUNDING_STOPWORDS = frozenset(
    {"error", "exception", "found", "not", "the", "invalid", "missing"}
)

# The validation shapes `ERRORS_SYSTEM` forbids: a class named for an input check
# rather than a failure the program must handle.
_VALIDATION_PREFIXES = ("invalid", "malformed", "bad", "unrecognized", "unexpected")
_VALIDATION_MARKERS = ("validation", "parse", "format")


_NULLABLE_FINDER_DESCRIPTION = re.compile(
    r"\b(?:otherwise|if\s+(?:not|no\s+match)|when\s+(?:not|no\s+match))"
    r"[^.;\n]{0,60}\b(?:null|none)\b"
    r"|\breturn(?:s|ing)?\s+(?:null|none)\b",
    re.IGNORECASE)


def _single_entity_return(text, entity_names):
    """The entity a non-collection return annotation names, or None."""
    value = str(text or "").strip()
    if not value or "|" in value or "[" in value:
        return None
    match = re.fullmatch(r"(?:models\.)?([A-Z][A-Za-z0-9_]*)", value)
    if not match or normalize(match.group(1)) not in entity_names:
        return None
    return match.group(1)


def repair_nullable_finders(services, data_models, log=None):
    """Make a finder documented to return null carry a nullable return type.

    `findMemberByEmail` was extracted as `-> models.Member` while its
    description says "returning the member if found, otherwise null". The
    not-found error then looked unreachable: a non-null reader must raise it.
    The description is the behavior statement, so the return type becomes
    nullable and the readiness check can treat absence as None rather than an
    error. The repair is limited to a single entity return and an explicit
    null/None phrase; collections and non-null lookups are untouched.
    """
    if not isinstance(services, list):
        return services
    entity_names = {
        normalize(model.get("name"))
        for model in data_models or []
        if isinstance(model, dict) and model.get("name")
    }
    repaired = []
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            entity = _single_entity_return(method.get("return_type"),
                                           entity_names)
            if entity is None:
                continue
            description = str(method.get("description") or "")
            if not _NULLABLE_FINDER_DESCRIPTION.search(description):
                continue
            original = str(method["return_type"]).strip()
            method["return_type"] = f"{original} | None"
            repaired.append(
                f"{service.get('service_name')}.{method.get('name')}")
    if repaired and log is not None:
        log.write(
            f"[ok] step contracts: {len(repaired)} nullable finder return "
            f"type(s) repaired: {', '.join(repaired[:8])}")
    return services


_READER_VERBS = ("read", "get", "find", "fetch", "load", "lookup")
_READER_KEY_MARKERS = ("byid", "byemail", "byname", "bysku", "byisbn",
                       "bycode", "bykey", "bynumber")


def _is_natural_key_reader(name):
    normalized = normalize(name)
    return normalized.startswith(_READER_VERBS) and any(
        marker in normalized for marker in _READER_KEY_MARKERS)


def _reader_error(entity, errors):
    """The registered not-found error naming this entity, or None."""
    candidates = [str(entity)]
    parts = re.findall(r"[A-Z][a-z0-9]*", str(entity))
    for index in range(1, len(parts)):
        candidates.append("".join(parts[index:]))
    wanted = set()
    for candidate in candidates:
        wanted.update({
            normalize(f"{candidate}NotFoundError"),
            normalize(f"{candidate}NotFoundException"),
            normalize(f"Missing{candidate}Error"),
        })
    return next(
        (item.get("name") for item in errors or []
         if isinstance(item, dict) and item.get("name")
         and normalize(item["name"]) in wanted),
        None,
    )


def _not_found_error(entity, errors):
    """The registered not-found error for `entity`, or None."""
    wanted = {
        normalize(f"{entity}NotFoundError"),
        normalize(f"{entity}NotFoundException"),
        normalize(f"Missing{entity}Error"),
    }
    return next(
        (item.get("name") for item in errors or []
         if isinstance(item, dict) and item.get("name")
         and normalize(item["name"]) in wanted),
        None,
    )


def _not_found_suffix(errors):
    """Follow the registry's existing Error/Exception spelling."""
    exception_count = sum(
        1 for item in errors or []
        if isinstance(item, dict)
        and str(item.get("name") or "").endswith("Exception"))
    error_count = sum(
        1 for item in errors or []
        if isinstance(item, dict)
        and str(item.get("name") or "").endswith("Error"))
    return "NotFoundException" if exception_count > error_count else "NotFoundError"


def repair_state_action_not_found(errors, services, data_models, log=None):
    """Declare the entity not-found error a state action needs.

    `borrow_book(book_id, member_id)` reads a Book and a Member before changing
    state. When the registry has no not-found error for one of those entities,
    a model-written body cannot name the failure and the gate refuses it. The
    key parameters and the state verb are structured evidence; the name follows
    the registry's existing suffix. No requirements text is read.
    """
    if not isinstance(services, list):
        return errors, services
    if not isinstance(errors, list):
        errors = []
    model_names = {
        normalize(model.get("name")): model.get("name")
        for model in data_models or []
        if isinstance(model, dict) and model.get("name")
    }
    suffix = _not_found_suffix(errors)
    added = []
    for service in services:
        if not isinstance(service, dict):
            continue
        holder = service.get("service_name") or service.get("component")
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            name = str(method.get("name") or "")
            normalized = normalize(name)
            if not any(normalized.startswith(verb)
                       for verb in pattern_rules.state_action_verbs()):
                continue
            entities = []
            for param in method.get("params") or []:
                if not isinstance(param, dict):
                    continue
                param_name = str(param.get("name") or "")
                if not param_name.endswith("_id") or param_name == "id":
                    continue
                entity = model_names.get(normalize(param_name[:-3]))
                if entity and entity not in entities:
                    entities.append(entity)
            if not entities:
                continue
            raises = method.get("raises")
            if not isinstance(raises, list):
                raises = []
                method["raises"] = raises
            raised = {str(item).strip().lower() for item in raises
                      if isinstance(item, str)}
            for entity in entities:
                error = _not_found_error(entity, errors)
                if error is None:
                    error = f"{entity}{suffix}"
                    errors.append({
                        "name": error,
                        "base": "LookupError",
                        "scope": "method",
                        "description": (
                            f"Raised when the requested {entity} does not exist."),
                    })
                if error.lower() not in raised:
                    raises.append(error)
                    raised.add(error.lower())
                    added.append(f"{holder}.{name} -> {error}")
    if added and log is not None:
        log.write(
            f"[ok] step errors: added {len(added)} not-found raise(s) to "
            f"state action(s): {', '.join(added[:8])}")
    return errors, services


def repair_reader_not_found_raises(services, data_models, errors, log=None,
                                   force=False):
    """Declare the entity's not-found error on a non-null key reader.

    `findMemberByEmail -> models.Member` with no `raises` makes the registered
    `MemberNotFoundException` unreachable: the readiness check refuses a
    non-null lookup that cannot report its documented absence. A nullable
    reader expresses absence as None and is left alone. Only an error already
    kept by the registry is added, so this cannot resurrect one the
    unraised-error repair dropped.
    """
    if not isinstance(services, list) or not isinstance(errors, list):
        return services
    entity_names = {
        normalize(model.get("name"))
        for model in data_models or []
        if isinstance(model, dict) and model.get("name")
    }
    raised = {
        str(name).strip().lower()
        for service in services if isinstance(service, dict)
        for method in service.get("methods") or []
        if isinstance(method, dict)
        for name in method.get("raises") or []
        if isinstance(name, str)
    }
    added = []
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            name = method.get("name")
            if not isinstance(name, str) or not _is_natural_key_reader(name):
                continue
            entity = _single_entity_return(method.get("return_type"),
                                           entity_names)
            if entity is None:
                continue
            error = _reader_error(entity, errors)
            if error is None or (not force and error.lower() in raised):
                continue
            raises = method.get("raises")
            if not isinstance(raises, list):
                raises = []
                method["raises"] = raises
            if error.lower() in {
                    str(item).strip().lower() for item in raises
                    if isinstance(item, str)}:
                continue
            raises.append(error)
            raised.add(error.lower())
            added.append(f"{service.get('service_name')}.{name} -> {error}")
    if added and log is not None:
        log.write(
            f"[ok] step errors: added {len(added)} not-found raise(s) to "
            f"natural-key reader(s): {', '.join(added[:8])}")
    return services


def repair_unraised_errors(errors, services, requirements, log):
    """Drop an error no method raises and the requirements never name.

    An error type that no method raises is a class the generator would emit and
    never use. Whether it belongs is decided by the requirements, the only
    authority on the program's failures:

    - **Kept when a method raises it** — nothing to repair.
    - **Kept when the requirements spell it out** — `CategoryNotFoundError` in
      inventory is named character for character, and the registry must carry it.
    - **Kept when a distinctive word of its name is grounded** — cli_tool's
      `MalformedCSVError` is warranted by "malformed CSV", and library's
      `OverdueLoanFoundError` by "overdue"; their being unraised is a gap in the
      contracts, not in the registry, so the registry stays faithful and the
      checker reports the gap.
    - **Dropped otherwise** — and always dropped when the name is a validation
      shape (`Invalid*`, `Malformed*`), which `ERRORS_SYSTEM` forbids outright
      unless the requirements name it.

    Measured on library: `InvalidInputError` and `MalformedCSVError` (neither
    grounded, both validation-shaped) are dropped, `OverdueLoanFoundError`
    (grounded) is kept.
    """
    # With no requirements text there is no authority to judge against, so the
    # registry is left exactly as generated.
    if not isinstance(errors, list) or not errors or not requirements:
        return errors
    lowered = requirements.lower()
    raised = _raised_names(services)
    kept = []
    for item in errors:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            kept.append(item)
            continue
        if _should_keep_error(name, raised, lowered):
            kept.append(item)
            continue
        if log is not None:
            why = "a validation shape the requirements never name" if _is_validation_error(
                name
            ) else "named nowhere in the requirements"
            log.write(
                f"[ok] step errors: no method raises '{name}' and it is {why} — dropped"
            )
    return kept


def _should_keep_error(name, raised, lowered_requirements):
    """True when an error must survive the unraised-error repair."""
    if name.strip().lower() in raised:
        return True
    if name.strip().lower() in lowered_requirements:
        return True
    if _is_validation_error(name):
        # A validation class is warranted only when the requirements describe
        # that failure — cli_tool's "malformed CSV" grounds `MalformedCSVError`,
        # while nothing in library or expenses grounds `InvalidInputError` or
        # `InvalidBudgetAmountError`. Its own validation word must be present.
        return _validation_word_grounded(name, lowered_requirements)
    return _is_grounded(name, lowered_requirements)


def _is_validation_error(name):
    """True when the name is a validation shape rather than a failure."""
    lowered = name.strip().lower()
    if lowered.startswith(_VALIDATION_PREFIXES):
        return True
    return any(marker in lowered for marker in _VALIDATION_MARKERS)


def _validation_word_grounded(name, lowered_requirements):
    """True when the requirements use the validation word the name is built on.

    Only the leading validation word is consulted: `MalformedCSVError` is kept
    when the requirements say "malformed", `InvalidInputError` is dropped when
    they never say "invalid". A marker such as "format" is deliberately not used
    as grounding — it appears in ordinary prose about dates and rarely describes
    a failure.
    """
    lowered = name.strip().lower()
    return any(
        lowered.startswith(prefix) and prefix in lowered_requirements
        for prefix in _VALIDATION_PREFIXES
    )


def _is_grounded(name, lowered_requirements):
    """True when a distinctive word of the error's name appears in the requirements.

    The name is a CamelCase identifier, so its words are recovered by separating a
    capital that follows a lowercase before lowering — `OverdueLoanFoundError` is
    `overdue`, `loan`, `found`, `error`, not one token. Only a distinctive word
    can prove grounding: the stopwords every name shares (`error`, `found`, `not`)
    carry no subject.
    """
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    for word in re.findall(r"[a-z]+", spaced.lower()):
        if word in _GROUNDING_STOPWORDS or len(word) < 4:
            continue
        if word in lowered_requirements:
            return True
    return False


# --- one name per missing subject -------------------------------------------------


def _resolve_duplicate_subjects(errors, services, log):
    """Keep one error per missing subject; redirect the others' references to it.

    The kept name is the one a method actually raises, so the registry follows
    the code rather than the code following the registry. When neither is raised
    the first declared wins — a deterministic tie-break, logged, so the choice is
    visible rather than silent.
    """
    if not isinstance(errors, list):
        return errors, services

    subjects = {}
    for index, item in enumerate(errors):
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        subject = checks_errors._missing_subject(name)
        if subject:
            subjects.setdefault(subject, []).append(index)

    raised = _raised_names(services)
    redirect = {}
    dropped_indexes = set()
    for subject, indexes in sorted(subjects.items()):
        if len(indexes) < 2:
            continue
        names = [errors[index].get("name") for index in indexes]
        keep_name = next(
            (name for name in names if isinstance(name, str) and name.strip().lower() in raised),
            names[0],
        )
        kept_index = next(
            index for index in indexes
            if errors[index].get("name") == keep_name
        )
        for index in indexes:
            if index == kept_index:
                continue
            drop_name = errors[index].get("name")
            dropped_indexes.add(index)
            if isinstance(drop_name, str):
                redirect[drop_name.strip().lower()] = keep_name
            if log is not None:
                log.write(
                    f"[ok] step errors: '{drop_name}' and '{keep_name}' name one missing "
                    f"record ({subject}) — dropped '{drop_name}', kept '{keep_name}'"
                )

    if not dropped_indexes:
        return errors, services

    kept_errors = [item for index, item in enumerate(errors) if index not in dropped_indexes]
    _redirect_raises(services, redirect)
    return kept_errors, services


def _raised_names(services):
    """Every error name any method raises, lowercased."""
    raised = set()
    if not isinstance(services, list):
        return raised
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict):
                for target in method.get("raises") or []:
                    if isinstance(target, str):
                        raised.add(target.strip().lower())
    return raised


def _redirect_raises(services, redirect):
    """Point every `raises` entry at the kept spelling of its subject."""
    if not redirect or not isinstance(services, list):
        return services
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not isinstance(method.get("raises"), list):
                continue
            method["raises"] = [
                redirect.get(target.strip().lower(), target)
                if isinstance(target, str) else target
                for target in method["raises"]
            ]
    return services


# --- a create cannot fail to find what it creates ---------------------------------


def _drop_contradictory_raises(services, log):
    """Remove a not-found raise from the create-like method that contradicts it.

    The predicate is the checker's: the created noun and the absent noun must be
    the same, so `add_stock(product_id, ...)` keeping `ProductNotFoundError` is
    left alone while `add_product` raising it is not.
    """
    if not isinstance(services, list):
        return services
    for service in services:
        if not isinstance(service, dict):
            continue
        owner = service.get("service_name")
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not isinstance(method.get("raises"), list):
                continue
            name = method.get("name")
            kept = [
                target for target in method["raises"]
                if not (isinstance(target, str)
                        and checks_errors.is_contradictory_raise(name, target))
            ]
            if len(kept) != len(method["raises"]):
                for target in method["raises"]:
                    if target not in kept and log is not None:
                        log.write(
                            f"[ok] step contracts: {owner}.{name} is a create and cannot fail to "
                            f"find what it creates — dropped raises '{target}'"
                        )
                method["raises"] = kept
    return services


# --- a field sent past its own parameter ----------------------------------------

def repair_adapter_targets(adapters, services, log):
    """Redirect a field to the parameter spelled like the field itself.

    A field whose own name is a parameter of the target method belongs to that
    parameter — the method has already said where the value goes. Sending it
    into an aggregate beside it silently drops the value (expenses'
    `add_expense` sent `category_id` into `data` while the method declares a
    `category_id` of its own; `update_budget` sent `month` into `budget` while
    a `month` parameter exists). The predicate is the checker's
    (`_check_target_param`), so the repair and `misplaced_field` share one
    definition of "belongs". An adapter whose service or method cannot be
    resolved is left alone: the checker reports the unknown reference, and
    there is no honest target to redirect to.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        action = adapter.get("action_name")
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        declared = {}
        for name in param_names(method):
            if isinstance(name, str) and name.strip():
                declared.setdefault(normalize(name), name)
        if not declared:
            continue
        seen_targets = set()
        kept = []
        for field_entry in adapter.get("input_fields") or []:
            if not isinstance(field_entry, dict):
                kept.append(field_entry)
                continue
            field_name = field_entry.get("field_name")
            target_param = field_entry.get("target_param")
            if not isinstance(field_name, str) or not isinstance(target_param, str):
                kept.append(field_entry)
                continue
            wanted_field = normalize(field_name)
            wanted_target = normalize(target_param)
            if wanted_target in declared:
                honest = declared[wanted_target]
                if target_param != honest:
                    if log is not None:
                        log.write(
                            f"[ok] step adapters: {action}.{field_name} targets "
                            f"param '{target_param}' which the method spells "
                            f"'{honest}' — canonicalized"
                        )
                    field_entry["target_param"] = honest
                    target_param = honest
            if wanted_target not in declared:
                if wanted_field in declared:
                    honest = declared[wanted_field]
                    if log is not None:
                        log.write(
                            f"[ok] step adapters: {action}.{field_name} targets "
                            f"undeclared '{target_param}' while the method "
                            f"declares '{honest}' — redirected"
                        )
                    field_entry["target_param"] = honest
                    wanted_target = normalize(honest)
                else:
                    if log is not None:
                        log.write(
                            f"[ok] step adapters: {action}.{field_name} targets "
                            f"'{target_param}', which the method does not "
                            f"declare — dropped"
                        )
                    continue
            if wanted_field in declared and wanted_field != wanted_target:
                honest = declared[wanted_field]
                if log is not None:
                    log.write(
                        f"[ok] step adapters: {action}.{field_name} went to "
                        f"'{target_param}' while the method declares '{honest}' — "
                        f"redirected to '{honest}'"
                    )
                field_entry["target_param"] = honest
                wanted_target = normalize(honest)
            # A scalar parameter takes one value. A second field aimed at it is
            # a duplicate binding (library sent both isbn and author_id to
            # `isbn`); aggregate parameters such as `data` intentionally collect
            # several fields, so they are exempt.
            ptype = _param_type(method, field_entry.get("target_param"))
            if (ptype and _is_scalar_type(ptype)
                    and wanted_target in seen_targets
                    and wanted_field != wanted_target):
                if log is not None:
                    log.write(
                        f"[ok] step adapters: {action}.{field_name} duplicates "
                        f"the scalar parameter '{field_entry.get('target_param')}' "
                        f"already filled — dropped"
                    )
                continue
            seen_targets.add(wanted_target)
            kept.append(field_entry)
        adapter["input_fields"] = kept
    return adapters


def _is_scalar_type(ptype):
    """True for a parameter type that holds one value, not a record/list."""
    text = str(ptype or "").strip().lower()
    if any(token in text for token in ("list", "dict", "set", "tuple")):
        return False
    return any(token in text for token in (
        "int", "str", "bool", "float", "decimal", "date", "time", "object",
        "any", "string", "text", "integer", "number"))


def _service_method_index(services):
    """Map (normalized service, normalized method) to the method object."""
    index = {}
    if not isinstance(services, list):
        return index
    for service in services:
        if not isinstance(service, dict):
            continue
        service_name = service.get("service_name") or service.get("interface_name")
        if not isinstance(service_name, str) or not service_name.strip():
            continue
        methods = index.setdefault(normalize(service_name), {})
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            method_name = method.get("name")
            if isinstance(method_name, str) and method_name.strip():
                methods.setdefault(normalize(method_name), method)
    return index


def _resolve_adapter_method(adapter, index):
    """The service-contract method an adapter targets, or None when unknown."""
    target_service = adapter.get("target_service")
    target_method = adapter.get("target_method")
    if not isinstance(target_service, str) or not isinstance(target_method, str):
        return None
    return index.get(normalize(target_service), {}).get(normalize(target_method))


# --- a subcommand named as a placeholder ------------------------------------------

def repair_placeholder_subcommands(components, log):
    """Drop a subcommand whose name is a placeholder.

    A subcommand named `none` states that the command takes no subcommand —
    library's bare `` `library overdue` `` line came back as command `overdue`
    with subcommand `none`, which no method can serve and no CLI framework can
    route. The grammar leaves subcommand names free text, so presence of a
    placeholder cannot be unrepresentable; it is removed here, leaving the
    command with no subcommands, which is what the requirements describe. Only
    the placeholder entries go: real siblings are untouched, and every removal
    is logged.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    commands = invocation.get("commands")
    if not isinstance(commands, list):
        return components
    for command in commands:
        if not isinstance(command, dict):
            continue
        subcommands = command.get("subcommands")
        if not isinstance(subcommands, list):
            continue
        kept = [
            sub for sub in subcommands
            if not (isinstance(sub, dict) and _is_placeholder_name(sub.get("name")))
        ]
        removed = len(subcommands) - len(kept)
        if removed:
            if log is not None:
                log.write(
                    f"[ok] step components: command '{command.get('name')}' had "
                    f"{removed} placeholder subcommand(s) meaning no subcommand — "
                    f"dropped"
                )
            command["subcommands"] = kept
    return components


def repair_duplicate_flat_crud_commands(components, requirements="", log=None):
    """Drop flat top-level CRUD aliases when a command group exposes them.

    On a prose-only prompt the model can emit both `create/list/update/delete`
    as top-level commands and a `Note add/list/update/delete` group.  The two
    surfaces describe the same operations and the duplicate leaves become
    review questions.  Keep the named group and remove a flat command whose
    CRUD operation is already exposed as a subcommand, unless the requirements
    explicitly name the flat command in backticks.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    commands = invocation.get("commands")
    if not isinstance(commands, list):
        return components
    explicit = set()
    for span in re.findall(r"`([^`]*)`", requirements or ""):
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]*", span):
            explicit.add(normalize(token))
    group_ops = set()
    for command in commands:
        if not isinstance(command, dict) or not command.get("subcommands"):
            continue
        for sub in command.get("subcommands") or []:
            if not isinstance(sub, dict) or not sub.get("name"):
                continue
            operation = classify_crud(sub["name"])
            if operation:
                group_ops.add(operation)
    kept = []
    removed = []
    for command in commands:
        if not isinstance(command, dict) or not command.get("name"):
            kept.append(command)
            continue
        name = str(command["name"])
        has_subs = bool(command.get("subcommands"))
        operation = classify_crud(name)
        if (not has_subs and operation in group_ops
                and normalize(name) not in explicit):
            removed.append(name)
            continue
        kept.append(command)
    if removed:
        invocation["commands"] = kept
        if log is not None:
            log.write(
                f"[ok] step components: dropped duplicate flat CRUD "
                f"command(s) covered by a command group: {', '.join(removed)}")
    return components


def _is_placeholder_name(name):
    """True when a command name is junk rather than a word of the requirements."""
    return normalize(name) in PLACEHOLDER_VALUES if isinstance(name, str) else False


def repair_flat_command_duplicates(components, log):
    """Drop a flat `a_b` command duplicating a declared `a b` pair.

    The model sometimes emits both the spaced pair (command `member` with
    subcommand `history`, carrying the flags) and a flat single command
    (`member_history`, with no subcommands and no method behind it). The
    flat form is the same path spelled twice: it adds no flags, serves no
    method, and the checker reports it as `unbacked_command` while the
    spaced form passes. Only the flat duplicate goes — kept is the form
    carrying the subcommand — and only when the spaced pair exists, so a
    genuinely flat command is never touched. Every removal is logged.

    Ordering matters: run this after `repair_missing_surface`, because the
    pair it matches may itself have been repaired in — a retry body can
    lack `member history` while keeping a flat `member_history`, and an
    earlier pass would find no pair and keep the flat form.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    commands = invocation.get("commands")
    if not isinstance(commands, list):
        return components

    def parts(name):
        return [p for p in re.split(r"[_\-\s]+", name.strip().lower()) if p] \
            if isinstance(name, str) else []

    paired = set()
    for command in commands:
        if not isinstance(command, dict):
            continue
        name = command.get("name")
        subs = command.get("subcommands")
        if not isinstance(name, str) or not isinstance(subs, list):
            continue
        for sub in subs:
            if isinstance(sub, dict) and isinstance(sub.get("name"), str):
                paired.add((name.strip().lower(),
                            sub["name"].strip().lower()))

    kept = []
    for command in commands:
        if not isinstance(command, dict):
            kept.append(command)
            continue
        name = command.get("name")
        subs = command.get("subcommands")
        if (isinstance(name, str) and (not subs)
                and len(parts(name)) == 2
                and tuple(parts(name)) in paired):
            if log is not None:
                first, second = parts(name)
                log.write(
                    f"[ok] step components: dropped flat '{name}' duplicating "
                    f"'{first} {second}' — kept the form carrying the subcommand"
                )
            continue
        kept.append(command)
    invocation["commands"] = kept
    return components


def repair_argument_signature_subcommands(components, log=None):
    """Remove argument signatures the model put into subcommand names.

    A CLI line such as `hotel room add --number ...` can come back as a
    subcommand literally named `add <str> <str> <float>`, or as a bare
    `<int>` child under `checkout`. The name is not a command: keep its leading
    word when there is one, otherwise promote the child options to the parent
    and drop the fake child. Duplicate names created by the rename are merged.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components

    signature = re.compile(r"<\s*[^>]+>")

    def merge_options(existing, incoming):
        kept = list(existing or [])
        seen = {normalize(item.get("name"))
                for item in kept if isinstance(item, dict) and item.get("name")}
        for item in incoming or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            key = normalize(item.get("name"))
            if key in seen:
                continue
            seen.add(key)
            kept.append(item)
        return kept

    changed = 0
    for command in commands:
        if not isinstance(command, dict):
            continue
        subs = command.get("subcommands")
        if not isinstance(subs, list) or not subs:
            continue
        kept = []
        for sub in subs:
            if not isinstance(sub, dict) or not isinstance(sub.get("name"), str):
                kept.append(sub)
                continue
            raw = sub["name"].strip()
            if not signature.search(raw):
                kept.append(sub)
                continue
            base = raw.split()[0] if raw and not raw.startswith("<") else ""
            if base:
                sub = dict(sub)
                sub["name"] = base
                existing = next((item for item in kept
                                 if isinstance(item, dict)
                                 and normalize(item.get("name")) == normalize(base)),
                                None)
                if existing is not None:
                    existing["options"] = merge_options(
                        existing.get("options"), sub.get("options"))
                else:
                    kept.append(sub)
                changed += 1
                continue
            # A bare signature is not a subcommand; its options belong to the
            # parent. Only safe when it is the sole child of this parent.
            if len(subs) == 1:
                command["options"] = merge_options(
                    command.get("options"), sub.get("options"))
                changed += 1
                continue
            kept.append(sub)
        merged = []
        by_name = {}
        for sub in kept:
            if not isinstance(sub, dict) or not isinstance(sub.get("name"), str):
                merged.append(sub)
                continue
            key = normalize(sub["name"])
            if key in by_name:
                by_name[key]["options"] = merge_options(
                    by_name[key].get("options"), sub.get("options"))
                continue
            by_name[key] = sub
            merged.append(sub)
        command["subcommands"] = merged
    if changed and log is not None:
        log.write(
            f"[ok] step components: normalized {changed} argument-signature "
            "subcommand name(s)")
    return components


def repair_misread_flat_commands(components, log):
    """Fix a top-level command misread as nested: `borrow member_id` with flag `--book-id`
    should be flat `borrow` with flags `--member-id` `--book-id`.

    The model misreads `<program> <verb> --flag1 --flag2` as command `<verb>`
    with subcommand `<flag1>` carrying `<flag2>`. This repair detects a command
    with exactly one subcommand whose name looks like a flag (ends with `_id`
    or is a known flag name), has no subcommands of its own, and whose options
    are the flags that belong on the parent. It promotes the subcommand's
    options to the parent, renames the first flag from the subcommand name,
    and drops the subcommand.

    Also handles the case where the parent already has some data options
    (e.g., `borrow` has `--book-id` on both parent and subcommand) — the
    missing flag from the subcommand name is added, duplicates are removed,
    and the subcommand is dropped.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    commands = invocation.get("commands")
    if not isinstance(commands, list):
        return components

    def flag_from_subcommand_name(name):
        """Convert a misread subcommand name to the flag it represents."""
        if not isinstance(name, str):
            return None
        n = name.strip().lower()
        # member_id → --member-id, loan_id → --loan-id, book_id → --book-id
        # member_history → --member-id (history is the verb, member is the entity)
        if n == "member_history":
            return "--member-id"
        if n.endswith("_id"):
            return f"--{n[:-3]}-id"
        if n.endswith("_date"):
            return f"--{n[:-5]}-date"
        return None

    for command in commands:
        if not isinstance(command, dict):
            continue
        subs = command.get("subcommands")
        if not isinstance(subs, list) or len(subs) != 1:
            continue
        sub = subs[0]
        if not isinstance(sub, dict):
            continue
        sub_name = sub.get("name")
        flag_from_sub = flag_from_subcommand_name(sub_name)
        if flag_from_sub is None:
            continue
        parent_opts = command.get("options") or []
        sub_opts = sub.get("options") or []
        if not sub_opts:
            continue
        # Collect existing parent data option names (excluding globals)
        parent_data_names = {o.get("name") for o in parent_opts
                             if isinstance(o, dict) and o.get("name")
                             and o.get("name") not in ("--help", "--version", "-h", "-v")}
        # Build the corrected options for the parent
        promoted = []
        # First flag comes from the subcommand name (if not already present)
        if flag_from_sub not in parent_data_names:
            promoted.append({
                "name": flag_from_sub,
                "short": None,
                "type": "int",  # IDs are integers
                "required": True,
                "default": None
            })
        # Remaining flags come from the subcommand's options
        for opt in sub_opts:
            if not isinstance(opt, dict):
                continue
            opt_name = opt.get("name")
            if opt_name and opt_name.startswith("--"):
                # Avoid duplicating flags already on parent or from subcommand name
                if opt_name not in parent_data_names and opt_name != flag_from_sub:
                    promoted.append(opt)
        if not promoted:
            continue  # Nothing to add
        if log is not None:
            log.write(
                f"[ok] step components: fixed misread flat command '{command.get('name')}' "
                f"(had subcommand '{sub_name}') — promoted {len(promoted)} flag(s) to parent, "
                f"dropped subcommand"
            )
        command["options"] = parent_opts + promoted
        command["subcommands"] = []
    return components


def repair_primary_key_shapes(models, log):
    """Normalize a placeholder/non-integer primary key to the store's `id`.

    `primary_key` is a shape word, not a model field name; the GUI prompt says
    "unique identifier" and the extractor wrote a string field literally named
    `primary_key`.  The generated schema then made it a TEXT primary key and
    the store's auto-increment insert looked up an integer rowid, so every
    create failed with KeyError.  The store only supports an integer
    auto-incremented surrogate key; when the key field is placeholder-named or
    non-integer, rename it to `id` and retarget every foreign key that named
    the placeholder.  Field names are data, never inferred from prose.
    """
    if not isinstance(models, list):
        return models
    placeholders = {"primarykey", "pk", "identifier", "key"}
    renames = []
    for model in models:
        if not isinstance(model, dict):
            continue
        fields = [field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        pks = [field for field in fields if field.get("primary_key")]
        if not pks:
            # The prompt's "unique identifier" is the surrogate key the store
            # already supplies; without one, every model create has no key.
            if not any(normalize(field["name"]) == "id" for field in fields):
                fields.insert(0, {"name": "id", "type": "int",
                                  "primary_key": True, "nullable": False,
                                  "unique": True, "foreign_key": None,
                                  "status": "explicit"})
                model["fields"] = fields
                if log is not None:
                    log.write(f"[ok] step data_models: {model.get('name')} had "
                              "no primary key — added integer id")
            continue
        for field in pks:
            declared = str(field.get("type") or "").strip().lower()
            if normalize(field["name"]) in placeholders \
                    or declared not in ("int", "integer"):
                old = field["name"]
                if normalize(old) != "id":
                    field["name"] = "id"
                    renames.append((normalize(model.get("name")), normalize(old),
                                    "id"))
                field["type"] = "int"
                field["primary_key"] = True
                field["unique"] = True
                field["nullable"] = False
                field["foreign_key"] = None
                if log is not None:
                    log.write(
                        f"[ok] step data_models: {model.get('name')}.{old} "
                        "became the integer primary key id")
    for model in models:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if not isinstance(field, dict):
                continue
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target = normalize(foreign.get("target_entity") or "")
            target_field = normalize(foreign.get("target_field") or "")
            for entity, old, new in renames:
                if target == entity and target_field == old:
                    foreign["target_field"] = new
    return models


def repair_primary_key_names(models, log=None):
    """Give an integer `<entity>_id` surrogate primary key the canonical `id`.

    The extraction spells the same surrogate key `department_id` on one
    backend and `id` on another.  Both are valid schemas, but their downstream
    names diverge in mappings, contracts and CLI adapters.  Rename only an
    integer primary key named after its own entity (`department_id` on
    `Department`, `order_item_id` on `OrderItem`) when `id` is free, and
    retarget foreign keys that pointed at the old field.  Natural/custom keys
    and collisions are left alone.
    """
    if not isinstance(models, list):
        return models
    renames = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        fields = [
            field for field in model.get("fields") or []
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        ]
        primary_keys = [field for field in fields if field.get("primary_key")]
        if len(primary_keys) != 1:
            continue
        field = primary_keys[0]
        old = field["name"]
        if normalize(old) == "id":
            continue
        kind = str(field.get("type") or "").strip().lower()
        if kind not in ("int", "integer"):
            continue
        entity = normalize(model["name"])
        if not entity or normalize(old) != entity + "id":
            continue
        if any(normalize(item.get("name")) == "id"
               for item in fields if item is not field):
            continue
        field["name"] = "id"
        renames.append((entity, normalize(old)))
        if log is not None:
            log.write(
                f"[ok] step data_models: {model['name']}.{old} renamed to id "
                "(canonical integer primary key)")
    if renames:
        for model in models:
            if not isinstance(model, dict):
                continue
            for field in model.get("fields") or []:
                if not isinstance(field, dict):
                    continue
                foreign = field.get("foreign_key")
                if not isinstance(foreign, dict):
                    continue
                target = normalize(foreign.get("target_entity") or "")
                target_field = normalize(foreign.get("target_field") or "")
                for entity, old in renames:
                    if target == entity and target_field == old:
                        foreign["target_field"] = "id"
    return models


def repair_foreign_key_types(models, log=None):
    """Make a foreign-key field's scalar type agree with its target key.

    A GUI extraction described the storage-location field as `string` while
    the target's new primary key is an integer.  The store compares the FK to
    the target key directly, so `'1'` never equals `1` and the assignment
    reads back as a stale string.  The target model is the authority for the
    key type; only the contradicted source field changes.
    """
    if not isinstance(models, list):
        return models
    by_name = {normalize(model.get("name")): model for model in models
               if isinstance(model, dict) and model.get("name")}
    for model in models:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target_model = by_name.get(normalize(foreign.get("target_entity")))
            if target_model is None:
                continue
            target_field = next(
                (item for item in target_model.get("fields") or []
                 if isinstance(item, dict)
                 and normalize(item.get("name"))
                 == normalize(foreign.get("target_field") or "id")),
                None)
            if target_field is None:
                continue
            target_type = str(target_field.get("type") or "").strip().lower()
            source_type = str(field.get("type") or "").strip().lower()
            if target_type in ("int", "integer") \
                    and source_type not in ("int", "integer"):
                field["type"] = "int"
                if log is not None:
                    log.write(
                        f"[ok] step data_models: {model.get('name')}."
                        f"{field['name']} retyped to int for its "
                        f"{foreign.get('target_entity')} key")
    return models


def repair_primary_key_foreign_key_names(models, log=None):
    """Rename `<Entity> primary_key` FK fields to the conventional `<entity>_id`.

    The extraction sometimes records a relationship as `book_primary_key` or
    `member_primary_key`.  The field is a foreign key, not a second primary key;
    repositories and relation filters look for `book_id`/`member_id`. Rename
    only when the target is unambiguous and the conventional name is free.
    """
    if not isinstance(models, list):
        return models
    for model in models:
        if not isinstance(model, dict):
            continue
        fields = model.get("fields")
        if not isinstance(fields, list):
            continue
        existing = {normalize(field.get("name") or "")
                    for field in fields if isinstance(field, dict)}
        for field in fields:
            if not isinstance(field, dict):
                continue
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target = foreign.get("target_entity")
            name = field.get("name")
            if not isinstance(target, str) or not isinstance(name, str):
                continue
            wanted = f"{target.lower()}_id"
            family = {
                normalize(f"{target.lower()}_primary_key"),
                normalize(f"{target.lower()}_key"),
                normalize(f"{target.lower()}_pk"),
            }
            if normalize(name) not in family or normalize(wanted) in existing:
                continue
            field["name"] = wanted
            existing.add(normalize(wanted))
            if log is not None:
                log.write(
                    f"[ok] step data_models: renamed {model.get('name')}.{name} "
                    f"to {wanted} (foreign key to {target})")
    return models


def repair_entity_status_field_names(models, log=None):
    """Drop an entity prefix from its own `status`/`state` field.

    A model can spell `Order.order_status` while another run spells
    `Order.status`; the field means the order's own state. Rename only when the
    unprefixed name is free, so a genuine second status (`booking_status` beside
    `status`) is left alone.
    """
    if not isinstance(models, list):
        return models
    changed = 0
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fields = [field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        taken = {normalize(field["name"]) for field in fields}
        entity = normalize(model["name"])
        for suffix in ("status", "state"):
            if suffix in taken:
                continue
            prefixed = entity + suffix
            field = next((item for item in fields
                          if normalize(item["name"]) == prefixed
                          and not item.get("primary_key")
                          and not item.get("foreign_key")), None)
            if field is None:
                continue
            old = field["name"]
            field["name"] = suffix
            taken.discard(prefixed)
            taken.add(suffix)
            changed += 1
            if log is not None:
                log.write(
                    f"[ok] step data_models: {model['name']}.{old} is the "
                    f"entity's own state — renamed to '{suffix}'")
    return models


def repair_primary_key_uniqueness(models, log):
    """Set `unique=true` on primary-key fields declaring `unique=false`.

    A primary key is unique by definition; the predicate is the checker's own
    (`checks_models.key_uniqueness_contradicted`), so repair and rule cannot
    disagree. Only the contradicted flag is touched — a nullable primary key
    is left alone (auto-incremented ids are declared optional-None by several
    prompts, so nullability is modeling, not noise). Every fix is logged.
    """
    if not isinstance(models, list):
        return models
    fixed = 0
    for model in models:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if checks_models.key_uniqueness_contradicted(field):
                field["unique"] = True
                fixed += 1
                if log is not None:
                    log.write(
                        f"[ok] step data_models: {model.get('name')}.{field.get('name')} "
                        f"is a primary key — unique=false contradicts it, set true"
                    )
    return models


def repair_period_field_types(models, requirements, log, invariants=None):
    """A `month`/`year` field the requirements call a string is not a date.

    `"2024-01"` is a period label, not a point in time: `date.fromisoformat`
    rejects it, and a generated CLI that validates the flag as an ISO date
    cannot run `budget add --month 2024-01`. The model reads the word "month"
    as a date even when the requirements write `month (str like "2024-01")`
    or an invariant says `Budget.month must be a string in the format
    'YYYY-MM'`. Only the two period names are corrected, and only when the
    document states the string form; every other date field is left alone.
    """
    if not isinstance(models, list):
        return models
    text = requirements or ""
    invariants_text = " ".join(
        item.get("text") or "" for item in (invariants or [])
        if isinstance(item, dict))
    fixed = 0
    for model in models:
        if not isinstance(model, dict):
            continue
        entity = model.get("name") or ""
        for field in model.get("fields") or []:
            if not isinstance(field, dict):
                continue
            name = field.get("name")
            if not isinstance(name, str) or normalize(name) not in ("month", "year"):
                continue
            declared = str(field.get("type") or "").strip().lower()
            if declared not in ("date", "datetime", "timestamp"):
                continue
            if not _period_is_declared_text(name, entity, text, invariants_text):
                continue
            field["type"] = "string"
            fixed += 1
            if log is not None:
                log.write(
                    f"[ok] step data_models: {entity}.{name} is a period label "
                    f"declared as text — type date changed to string")
    return models


def _period_is_declared_text(name, entity, requirements, invariants):
    """Whether the documents spell this period field as text or `YYYY-MM`."""
    patterns = (
        r"\b" + re.escape(name) + r"\s*\(([^)]*)\)",
        r"\b" + re.escape(entity) + r"\." + re.escape(name) + r"\b([^\n.;]*)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, requirements, re.IGNORECASE):
            detail = match.group(1).lower()
            if re.search(r"\bstr(?:ing)?\b", detail) or "yyyy-mm" in detail:
                return True
    wanted = normalize(entity)
    for match in re.finditer(
            r"\b" + re.escape(entity) + r"\s*\.\s*" + re.escape(name)
            + r"\b([^\n;]*)", invariants, re.IGNORECASE):
        detail = match.group(1).lower()
        if re.search(r"\bstr(?:ing)?\b", detail) or "yyyy-mm" in detail:
            return True
    for sentence in re.split(r"[.;\n]", invariants):
        if wanted and wanted not in normalize(sentence):
            continue
        if normalize(name) not in normalize(sentence):
            continue
        if re.search(r"\bstr(?:ing)?\b", sentence, re.IGNORECASE) \
                or "yyyy-mm" in sentence.lower():
            return True
    return False


def repair_primary_key_foreign_keys(models, log):
    """Move a foreign key attached to a primary key into its own FK field.

    A surrogate primary key (`id`) identifies the entity itself; attaching a
    foreign key to it (e.g. `Book.id -> Author.id`) conflates the entity's key
    with a relationship. The foreign key belongs on its own column (`author_id`),
    leaving `id` as an independent auto-increment key.
    """
    if not isinstance(models, list):
        return models
    for model in models:
        if not isinstance(model, dict):
            continue
        entity = model.get("name") or ""
        fields = model.get("fields")
        if not isinstance(fields, list):
            continue
        new_fields = []
        for field in fields:
            if not isinstance(field, dict):
                continue
            fk = field.get("foreign_key")
            if field.get("primary_key") and isinstance(fk, dict):
                target_entity = fk.get("target_entity")
                if target_entity and normalize(target_entity) != normalize(entity):
                    field["foreign_key"] = None
                    fk_col = f"{target_entity.lower()}_id"
                    if not any(normalize(f.get("name")) == normalize(fk_col)
                               for f in fields if isinstance(f, dict)):
                        new_fields.append({
                            "name": fk_col,
                            "type": "int",
                            "primary_key": False,
                            "nullable": False,
                            "unique": False,
                            "foreign_key": {
                                "target_entity": target_entity,
                                "target_field": fk.get("target_field") or "id",
                                "relationship": "many_to_one",
                            },
                            "status": "explicit",
                        })
                        if log is not None:
                            log.write(
                                f"[ok] step data_models: {entity}.{field.get('name')} was a primary "
                                f"key carrying an FK to {target_entity} — moved to {entity}.{fk_col}"
                            )
        fields.extend(new_fields)
    return models


def repair_missing_relation_filters(models, repositories, log=None):
    """Add the FK a repository list filter needs to read its entity.

    A repository method such as `read_all_for_invoice(invoice_id)` filters the
    entity by a related entity, but the model may omit that FK column
    (`InvoiceLine` without `invoice_id`). The method and the related model are
    the evidence: add the missing column with the related model's primary key
    as its target. A field already present is left alone for the checker.
    """
    if not isinstance(models, list) or not isinstance(repositories, list):
        return models
    model_by_name = {normalize(model.get("name")): model
                     for model in models
                     if isinstance(model, dict) and model.get("name")}
    for repository in repositories:
        if not isinstance(repository, dict):
            continue
        entity = repository.get("entity")
        model = model_by_name.get(normalize(entity))
        if model is None:
            continue
        fields = model.get("fields")
        if not isinstance(fields, list):
            continue
        existing = {normalize(field.get("name")) for field in fields
                    if isinstance(field, dict) and field.get("name")}
        for method in repository.get("methods") or []:
            if not isinstance(method, dict):
                continue
            returns = normalize(method.get("return_type") or "")
            if "list" not in returns or normalize(entity) not in returns:
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict):
                    continue
                match = re.fullmatch(r"(.+)_id", str(param.get("name") or ""),
                                     re.I)
                if not match:
                    continue
                related = model_by_name.get(normalize(match.group(1)))
                if related is None or normalize(related.get("name")) == normalize(entity):
                    continue
                fk_name = f"{match.group(1)}_id"
                related_pk = next(
                    (field.get("name") for field in related.get("fields") or []
                     if isinstance(field, dict) and field.get("primary_key")
                     and field.get("name")), "id")
                if normalize(fk_name) in existing:
                    for field in fields:
                        if (isinstance(field, dict)
                                and normalize(field.get("name")) == normalize(fk_name)
                                and not field.get("foreign_key")):
                            field["foreign_key"] = {
                                "target_entity": related.get("name"),
                                "target_field": related_pk,
                                "relationship": "many_to_one",
                            }
                            if log is not None:
                                log.write(
                                    f"[ok] step persistence: {method.get('name')} "
                                    f"filters {entity} by {match.group(1)} ID — "
                                    f"declared {entity}.{fk_name} as an FK to "
                                    f"{related.get('name')}")
                            break
                    continue
                fields.append({
                    "name": fk_name,
                    "type": "int",
                    "primary_key": False,
                    "nullable": False,
                    "unique": False,
                    "foreign_key": {
                        "target_entity": related.get("name"),
                        "target_field": related_pk,
                        "relationship": "many_to_one",
                    },
                    "status": "deduced",
                })
                existing.add(normalize(fk_name))
                if log is not None:
                    log.write(
                        f"[ok] step persistence: {method.get('name')} filters "
                        f"{entity} by {match.group(1)} ID — added "
                        f"{entity}.{fk_name} as an FK to {related.get('name')}")
    return models


# --- a create whose description names a field its parameters omit -----------------

_PORT_TYPES = {"string": "str", "text": "str", "integer": "int",
               "boolean": "bool"}


_DOMAIN_STOPWORDS = frozenset({
    "python", "application", "system", "program", "tool", "simple", "basic",
    "management", "manager", "service", "services", "data", "model",
    "the", "a", "an", "this", "that", "these", "those", "its", "their",
})


def _domain_candidates(text):
    """Singular nouns a prose prompt names as the application's subject."""
    found = []
    for pattern in (
            r"\b([a-z][a-z0-9_]*)\s+(?:application|management|manager|tracker)\b",
            r"\b(?:managing|manage|management of)\s+([a-z][a-z0-9_]*)\b",
            r"\b([a-z][a-z0-9_]*)\s+records?\b",
    ):
        for match in re.finditer(pattern, text, re.IGNORECASE):
            noun = match.group(1).lower()
            if noun.endswith("ies"):
                noun = noun[:-3] + "y"
            elif noun.endswith("s") and not noun.endswith("ss"):
                noun = noun[:-1]
            if len(noun) < 3 or noun in _DOMAIN_STOPWORDS:
                continue
            if noun not in found:
                found.append(noun)
    return found


def repair_empty_domain(models, requirements, intentions=None, log=None):
    """Build a minimal persisted entity when extraction yields no data model.

    A prose prompt such as "an order application that confirms orders" names a
    real domain record but contains no field list, so step B can legitimately
    return `[]`.  That is not a no-domain utility: the prompt asks for state and
    a notification around an order.  Infer the single subject noun from the
    application phrase and give it the smallest useful record: an integer key,
    a status when the prose describes a transition, and timestamps only when
    the requirements do.  The model is marked as inferred, so a reviewer can
    see that no field was copied from a nonexistent specification.
    """
    if models:
        return models
    text = " ".join([requirements or ""] + [
        str(item) for item in (intentions or [])])
    candidates = _domain_candidates(text)
    if not candidates:
        return models
    noun = candidates[0]
    name = noun.replace("_", " ").title().replace(" ", "")
    fields = [
        {"name": "id", "type": "int", "primary_key": True,
         "nullable": False, "unique": True, "foreign_key": None,
         "status": "inferred"},
        {"name": "status", "type": "string", "primary_key": False,
         "nullable": False, "unique": False, "foreign_key": None,
         "status": "inferred"},
    ]
    if re.search(r"\b(?:created|creation|opened)\b", text, re.IGNORECASE):
        fields.append({"name": "created_at", "type": "datetime",
                       "primary_key": False, "nullable": False, "unique": False,
                       "foreign_key": None, "status": "inferred"})
    model = {"name": name, "fields": fields,
             "status": "inferred from prose",
             "provenance": "empty_domain_repair",
             "review_required": True}
    if log is not None:
        log.write(
            f"[ok] step data_models: no model was extracted; inferred "
            f"{name} from the application phrase"
        )
    return [model]


def repair_empty_domain_components(components, models, log=None):
    """Give an inferred persisted entity the standard CRUD service set."""
    if not isinstance(components, dict) or not isinstance(models, list):
        return components
    if not any(isinstance(model, dict)
               and model.get("status") == "inferred from prose"
               for model in models):
        return components
    persistence = components.get("persistence")
    if not isinstance(persistence, dict):
        persistence = {"required": False, "technology": None}
        components["persistence"] = persistence
    if persistence.get("required") is not True:
        # The inferred record exists to hold order state; a service cannot act
        # on it if the persistence step is skipped. The prose named no database,
        # so SQLite is the generator's default store.
        persistence["required"] = True
        persistence["provenance"] = "empty_domain_repair"
        persistence["review_required"] = True
        if str(persistence.get("technology") or "").strip().lower() in (
                "none", "null", ""):
            persistence["technology"] = "sqlite"
        if log is not None:
            log.write(
                "[ok] step components: inferred entity needs a store — "
                "enabled persistence"
            )
    facade = components.get("facade")
    if isinstance(facade, dict) and facade.get("invocation") is None:
        # The prose-only components step often leaves no command graph. The
        # adapter pass can derive one, but only if the invocation object
        # exists to receive it and a concrete CLI backend parses it.
        facade["invocation"] = {"positional": [], "options": [],
                                "commands": []}
        if str(facade.get("technology") or "").strip().lower() in (
                "none", "null", ""):
            facade["technology"] = "argparse"
    elif isinstance(facade, dict) and facade.get("invocation") is not None \
            and str(facade.get("technology") or "").strip().lower() in (
                "none", "null", ""):
        facade["technology"] = "argparse"
    if components.get("crud_services"):
        return components
    added = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        components.setdefault("crud_services", []).append({
            "entity": model["name"],
            "operations": ["create", "read_one", "read_all", "update"],
            "provenance": "empty_domain_repair",
            "review_required": True,
        })
        added.append(model["name"])
    if added and log is not None:
        log.write(
            f"[ok] step components: inferred CRUD services for "
            f"{', '.join(added)}"
        )
    return components


def _split_type_arguments(text):
    """Split generic arguments at top-level commas."""
    parts = []
    depth = 0
    current = []
    for char in text:
        if char in "<[(":
            depth += 1
        elif char in ">])":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if current:
        parts.append("".join(current).strip())
    return parts


def _python_type(text, entity_names):
    """Turn Java-shaped `List<T>`/`Map<K,V>` spellings into Python types."""
    if not isinstance(text, str):
        return text
    value = text.strip()
    match = re.match(r"^([A-Za-z_]\w*)\s*<(.+)>$", value)
    if match:
        base = match.group(1).lower()
        args = [_python_type(part, entity_names)
                for part in _split_type_arguments(match.group(2))]
        if base in ("list", "arraylist", "collection"):
            return "list[" + ", ".join(args) + "]"
        if base == "set":
            return "set[" + ", ".join(args) + "]"
        if base in ("map", "hashmap", "dictionary", "dict"):
            return "dict[" + ", ".join(args) + "]"
        if base == "optional":
            return "Optional[" + ", ".join(args) + "]"
        return f"{match.group(1)}[" + ", ".join(args) + "]"
    key = normalize(value)
    if key in entity_names:
        return "models." + entity_names[key]
    return {"string": "str", "integer": "int", "boolean": "bool",
            "double": "float"}.get(value.lower(), value)


_REQUIREMENT_FIELD_TYPES = {
    "sku": "string", "code": "string", "name": "string", "title": "string",
    "description": "string", "email": "string", "phone": "string",
    "category": "string", "status": "string", "address": "string",
    "type": "string", "country": "string", "zone": "string",
    "price": "number", "costprice": "number", "amount": "number",
    "balance": "number", "total": "number", "quantity": "integer",
    "stockquantity": "integer", "year": "integer", "vintageyear": "integer",
    "capacity": "integer", "rownumber": "integer",
    "shelfnumber": "integer",
}
_FIELD_CANONICAL = {
    "stockquantity": "stock_quantity", "stockqty": "stock_qty",
    "vintageyear": "vintage_year", "rownumber": "row_number",
    "shelfnumber": "shelf_number", "costprice": "cost_price",
}


def repair_requirement_fields(models, requirements, log=None):
    """Add model fields explicitly listed in `Entity has A, B and C` prose."""
    if not isinstance(models, list) or not isinstance(requirements, str):
        return models
    by_name = {normalize(model.get("name") or ""): model
               for model in models if isinstance(model, dict)
               and model.get("name")}
    added = 0
    for sentence in re.split(r"[.;\n]", requirements):
        match = re.search(
            r"\b([A-Z][A-Za-z0-9_]+?)s?\s+(?:has|have|with|includes?|contains?)\s+([^.;\n]+)",
            sentence)
        if not match:
            continue
        model = by_name.get(normalize(match.group(1)))
        if model is None:
            continue
        existing = {normalize(field.get("name")) for field in
                    model.get("fields") or [] if isinstance(field, dict)}
        for raw in re.split(r",|\band\b", match.group(2)):
            word = re.sub(r"^(?:a|an|the)\s+", "", raw.strip(), flags=re.I)
            word = re.sub(r"\s+", "", word).strip(" :")
            name = normalize(word)
            canonical = _FIELD_CANONICAL.get(name, name)
            kind = _REQUIREMENT_FIELD_TYPES.get(name)
            if not kind or canonical in existing \
                    or normalize(canonical) in existing:
                continue
            model.setdefault("fields", []).append({
                "name": canonical,
                "type": kind,
                "primary_key": False,
                "nullable": False,
                "unique": False,
                "foreign_key": None,
                "status": "explicit",
                "source": "requirements",
            })
            existing.add(normalize(canonical))
            added += 1
            if log is not None:
                log.write(f"[ok] step data_models: added {model['name']}."
                          f"{canonical} from the requirement field list")
    return models


def repair_generic_type_spellings(services, models, log=None):
    """Normalize method annotations emitted from Java-shaped type prose.

    The model occasionally writes `List<Entity>` or `Map<string, int>` into a
    contract. Those are valid in the source language but syntax errors in
    Python; the same names are already Python types (`list`, `dict`) and model
    classes are qualified as `models.<Entity>`.
    """
    if isinstance(services, dict):
        holders = services.get("repositories") or services.get("service_contracts") or []
    elif isinstance(services, list):
        holders = services
    else:
        return services
    entity_names = {
        normalize(model.get("name")): model.get("name")
        for model in models or []
        if isinstance(model, dict) and isinstance(model.get("name"), str)
    }
    changed = 0
    for service in holders:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            original = method.get("return_type")
            method["return_type"] = _python_type(original, entity_names)
            if method["return_type"] != original:
                changed += 1
            for param in method.get("params") or []:
                if not isinstance(param, dict):
                    continue
                before = param.get("type")
                param["type"] = _python_type(before, entity_names)
                if param["type"] != before:
                    changed += 1
    if changed and log is not None:
        log.write(
            f"[ok] step contracts: normalized {changed} generic type "
            "spelling(s) to Python annotations"
        )
    return services


def repair_persistence_consistency(components, log=None):
    """Normalize the one persistence contradiction we can settle without a model.

    A component block that says persistence is required while its technology is
    `none` describes no store at all. The prompt may legitimately ask for an
    in-memory application, so the safe interpretation is "no persistence
    required", not inventing a persistence port. Technology `none` is the
    explicit signal; a non-empty technology is left untouched.
    """
    if not isinstance(components, dict):
        return components
    persistence = components.get("persistence")
    if not isinstance(persistence, dict):
        return components
    technology = str(persistence.get("technology") or "").strip().lower()
    if persistence.get("required") is True and technology in ("none", "null", ""):
        persistence["required"] = False
        if log is not None:
            log.write(
                "[ok] step components: persistence required with technology "
                f"'{technology or 'empty'}' — marked not required")
    return components


def repair_requirement_create_params(services, repositories, models, log=None):
    """Expose requirement-added fields on the matching create methods."""
    required = {}
    for model in models or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or field.get("source") != "requirements":
                continue
            if field.get("primary_key") or field.get("nullable") is not False:
                continue
            required.setdefault(normalize(model["name"]), []).append(field)
    if not required:
        return
    holders = list(services or []) + list(repositories or [])
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") \
            or holder.get("entity") or ""
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        fields = required.get(base)
        if not fields:
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            if not normalize(method.get("name") or "").startswith("create"):
                continue
            params = {normalize(param.get("name"))
                      for param in method.get("params") or []
                      if isinstance(param, dict) and param.get("name")}
            for field in fields:
                if normalize(field["name"]) in params:
                    continue
                method.setdefault("params", []).append({
                    "name": field["name"], "type": field.get("type") or "string"})
                params.add(normalize(field["name"]))
                if log is not None:
                    log.write(
                        f"[ok] step contracts: added {field['name']} to "
                        f"{name}.{method['name']} from the requirement field list")


def repair_create_signature_fields(holders, models, log=None):
    """Add a required model field a create method's description names.

    This is the list form used for both step-E services and step-H ports. It
    covers custom create spellings (`create_audit_log`), not only the literal
    `create`; the description is the evidence that the field belongs.
    """
    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    from kernel.codegen import classify_crud

    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") \
            or holder.get("entity") or ""
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        model = next((m for m in models if isinstance(m, dict)
                      and normalize(m.get("name") or "") == base), None)
        if model is None:
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            if classify_crud(method.get("name") or "") != "create":
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            if any(is_entity_type(p.get("type"), [m.get("name") for m in models
                                                  if isinstance(m, dict)])
                   for p in params if isinstance(p, dict)):
                continue
            taken = {normalize(p.get("name")) for p in params
                     if isinstance(p, dict) and p.get("name")}
            description = str(method.get("description") or "").lower()
            for field in model.get("fields") or []:
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                field_name = field["name"]
                if (field.get("primary_key") or field.get("nullable")
                        or normalize(field_name) in taken):
                    continue
                spelled = "(?:" + "|".join(
                    re.escape(form) for form in (field_name.lower(),
                                                 field_name.lower().replace("_", " "))
                ) + ")"
                described = re.search(r"\b" + spelled + r"\b", description)
                # A deduced state column is still a required create value:
                # the emitted create cannot insert NULL and the prompt does
                # not give it a default. Expose it rather than let every call
                # fail at the store. `timestamp` covers audit-style creates.
                if not described and field_name not in (
                        "status", "state", "timestamp"):
                    continue
                declared = str(field.get("type") or "").strip()
                params.append({
                    "name": field_name,
                    "type": _PORT_TYPES.get(declared.lower(), declared),
                    "status": _field_status(field)})
                taken.add(normalize(field_name))
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {name}.{method.get('name')} "
                        f"describes '{field_name}' but takes no such parameter "
                        f"— added")
    return holders


def repair_create_key_parameters(holders, models, log=None, requirements=None):
    """Remove a create parameter that only repeats a store-generated key.

    A model's int primary key is assigned by the store. A service create
    (`add_category(category_id, name)`) that takes that key has no repository
    parameter to feed and no caller who knows the next id; the generated CRUD
    wrapper cannot map it, so the method becomes a stub. The description is
    evidence only when the requirements do not speak: a model-written sentence
    must not keep a key the prompt never names.
    """
    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    from kernel.codegen import classify_crud

    by_name = {normalize(model.get("name")): model for model in models
               if isinstance(model, dict) and model.get("name")}
    removed = []
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") or ""
        if not str(name).lower().endswith("service"):
            continue
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        model = by_name.get(base)
        if model is None:
            continue
        keys = {normalize(field.get("name"))
                for field in model.get("fields") or []
                if isinstance(field, dict) and field.get("name")
                and field.get("primary_key")
                and str(field.get("type") or "").strip().lower()
                in ("int", "integer")}
        if not keys:
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            if classify_crud(method.get("name") or "") != "create":
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            description = normalize(method.get("description") or "")
            prompt = normalize(requirements or "")
            kept = []
            for param in params:
                param_name = param.get("name") if isinstance(param, dict) else None
                key_named = (normalize(param_name) in description
                             if requirements is None
                             else normalize(param_name) in prompt)
                if (isinstance(param_name, str)
                        and normalize(param_name) in keys
                        and not key_named):
                    removed.append(
                        f"{name}.{method.get('name')}.{param_name}")
                    continue
                kept.append(param)
            method["params"] = kept
    if removed and log is not None:
        log.write(
            f"[ok] step contracts: removed {len(removed)} create key "
            f"parameter(s) the store generates: {', '.join(removed[:6])}")
    return holders


def repair_total_count_parameters(holders, models, log=None):
    """Remove a key parameter from a method that counts every row.

    `get_user_count(user_id)` with "Count the total number of users" has no
    dimension to filter: the key is not named by the description and the
    method returns one scalar. Keeping it forces every body to ignore a
    declared parameter, which the body checker refuses, so the method stays a
    stub. A filtered count (`count active orders`) keeps its status filter.
    """
    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    fields_by_entity = {}
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fields_by_entity[normalize(model["name"])] = {
            normalize(field.get("name")) for field in model.get("fields") or []
            if isinstance(field, dict) and field.get("name")}
    removed = []
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") or ""
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        fields = fields_by_entity.get(base, set())
        if not fields:
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            method_name = normalize(method.get("name") or "")
            if "count" not in method_name:
                continue
            description = str(method.get("description") or "").lower()
            if not re.search(r"\b(?:total\s+(?:number|count)|count\s+the\s+total|"
                             r"total\s+of)\b", description):
                continue
            returns = normalize(method.get("return_type") or "")
            if "int" not in returns or "list" in returns:
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            kept = []
            for param in params:
                param_name = param.get("name") if isinstance(param, dict) else None
                if (isinstance(param_name, str)
                        and normalize(param_name) in fields
                        and (normalize(param_name) == "id"
                             or normalize(param_name).endswith("id"))
                        and normalize(param_name) not in normalize(description)):
                    removed.append(
                        f"{name}.{method.get('name')}.{param_name}")
                    continue
                kept.append(param)
            method["params"] = kept
    if removed and log is not None:
        log.write(
            f"[ok] step contracts: removed {len(removed)} key parameter(s) "
            f"from total-count method(s): {', '.join(removed[:6])}")
    return holders


NUMERIC_PARAMETER_NAMES = frozenset({
    "maxresults", "minresults", "limit", "offset", "pagesize", "pagenumber",
    "count", "quantity", "capacity", "maxprice", "minprice", "price",
    "costprice", "sellingprice", "unitprice", "totalamount", "amount",
})


def repair_delete_capabilities(components, services, models, log=None):
    """Make a `remove_<entity>` service method back onto a repository delete.

    A service can declare removal while the components CRUD minimum omits
    delete (the GUI storage-location case). The repository completion only
    adds methods listed in `crud_services`, so record the operation before
    that completion runs.
    """
    if not isinstance(components, dict) or not isinstance(services, list):
        return components
    entries = {}
    for entry in components.get("crud_services") or []:
        if isinstance(entry, dict) and isinstance(entry.get("entity"), str):
            entries.setdefault(normalize(entry["entity"]), entry)
    model_names = [model.get("name") for model in models or []
                   if isinstance(model, dict) and model.get("name")]
    added = []
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            name = normalize(method["name"])
            if not name.startswith(("remove", "delete")):
                continue
            candidates = [entity for entity in model_names
                          if normalize(entity) and normalize(entity) in name]
            if not candidates:
                base = normalize(service.get("service_name") or "")
                for suffix in ("service", "manager"):
                    if base.endswith(suffix):
                        base = base[:-len(suffix)]
                        break
                candidates = [entity for entity in model_names
                              if normalize(entity) == base]
            if not candidates:
                continue
            entity = max(candidates, key=lambda item: len(normalize(item)))
            entry = entries.get(normalize(entity))
            if entry is None:
                entry = {"entity": entity, "operations": ["delete"]}
                components.setdefault("crud_services", []).append(entry)
                entries[normalize(entity)] = entry
                added.append(entity)
            elif "delete" not in (entry.get("operations") or []):
                entry.setdefault("operations", []).append("delete")
                added.append(entity)
    if added and log is not None:
        log.write(
            f"[ok] step components: removal methods require delete — added "
            f"{', '.join(added[:8])}")
    return components


def repair_numeric_parameter_types(holders, log=None):
    """Give count/limit/quantity/price parameters a numeric type.

    A model can spell `maxResults: str` even though the surface and the body
    use it as a bound. The name is the evidence; only a string/empty spelling
    is changed, so an already-declared numeric type is untouched.
    """
    if not isinstance(holders, list):
        return holders
    changed = 0
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                key = normalize(param["name"])
                if key not in NUMERIC_PARAMETER_NAMES:
                    continue
                declared = str(param.get("type") or "").strip().lower()
                if declared not in ("", "str", "string", "text", "none"):
                    continue
                numeric = "float" if any(
                    token in key for token in ("price", "cost", "amount")) else "int"
                param["type"] = numeric
                changed += 1
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {param['name']} is a "
                        f"{numeric} value — retyped from {declared or 'empty'}")
    return holders


def repair_parameter_names(holders, models, log=None):
    """Spell a parameter as the model field it uniquely names.

    A method can say `bookId` while the Book model says `book_id`; the body
    then calls the repository with a keyword the column does not have. The
    normalized name is unique, so the model field is the canonical spelling.
    """
    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    by_name = {}
    for model in models:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            by_name.setdefault(normalize(field["name"]), set()).add(field["name"])
    canonical = {key: next(iter(names)) for key, names in by_name.items()
                 if len(names) == 1}
    changed = 0
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                wanted = canonical.get(normalize(param["name"]))
                if wanted is None or wanted == param["name"]:
                    continue
                old = param["name"]
                param["name"] = wanted
                changed += 1
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {old} is model field "
                        f"'{wanted}' — canonicalized")
    return holders


def repair_delegation_signatures(services, ports, log=None):
    """Give a repository read the parameters its same-name service passes.

    `ProductService.search_products(query, min_price, max_price)` can call the
    repository of the same name, but a narrower repository signature makes the
    generated service pass three positional values to a one-value method. The
    service signature is the caller; copy its extra read parameters onto the
    repository method.
    """
    repositories = (ports.get("repositories")
                    if isinstance(ports, dict) else None)
    if not isinstance(services, list) or not isinstance(repositories, list):
        return
    by_entity = {}
    for repo in repositories:
        if not isinstance(repo, dict):
            continue
        entity = repo.get("entity")
        if not entity and isinstance(repo.get("interface_name"), str):
            entity = repo["interface_name"].removesuffix("Repository")
        if entity:
            by_entity[normalize(entity)] = repo
    read_words = ("search", "find", "filter", "report", "summary",
                  "list", "readall")
    for service in services:
        if not isinstance(service, dict):
            continue
        base = normalize(service.get("service_name") or "")
        for suffix in ("service", "manager"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        repo = by_entity.get(base)
        if repo is None:
            continue
        methods = {normalize(method.get("name")): method
                   for method in repo.get("methods") or []
                   if isinstance(method, dict) and method.get("name")}
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            key = normalize(method["name"])
            if not any(word in key for word in read_words):
                continue
            target = methods.get(key)
            if target is None:
                continue
            declared = {normalize(param.get("name"))
                        for param in target.get("params") or []
                        if isinstance(param, dict) and param.get("name")}
            added = []
            params = target.setdefault("params", [])
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                if normalize(param["name"]) in declared:
                    continue
                params.append({"name": param["name"],
                               "type": param.get("type")})
                declared.add(normalize(param["name"]))
                added.append(param["name"])
            if added and log is not None:
                log.write(
                    f"[ok] step persistence: {repo.get('interface_name') or base}."
                    f"{target.get('name')} accepts the service's "
                    f"{', '.join(added)} parameter(s)")


def repair_create_parameter_names(holders, models, log=None):
    """Spell a create parameter as the model field it clearly names.

    Custom contracts can use camelCase (`orderId`, `productId`) while the
    generated store reads snake_case columns.  A parameter whose normalized
    name equals exactly one model field is that field, not a new value.
    """
    from kernel.codegen import classify_crud

    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    by_model = {
        normalize(model.get("name")): model
        for model in models
        if isinstance(model, dict) and model.get("name")
    }
    changed = 0
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") \
            or holder.get("entity") or ""
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        model = by_model.get(base)
        if model is None:
            continue
        fields = {
            normalize(field.get("name")): field.get("name")
            for field in model.get("fields") or []
            if isinstance(field, dict) and field.get("name")
        }
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            if classify_crud(method.get("name") or "") != "create":
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                canonical = fields.get(normalize(param["name"]))
                if canonical is not None and canonical != param["name"]:
                    old = param["name"]
                    param["name"] = canonical
                    changed += 1
                    if log is not None:
                        log.write(
                            f"[ok] step contracts: "
                            f"{name}.{method.get('name')} parameter "
                            f"'{old}' is model field '{canonical}'")
    return holders


def repair_create_missing_fields(ports, models, log):
    """Add the required field a create describes but does not take.

    `LoanRepository.create` described itself as taking `due_date` and
    `status` and listed neither as a parameter; the table declares both
    NOT NULL, so every create failed at the store. The method's own
    description is the evidence: a required, non-key model field it names
    is added as a parameter, typed from the model. A field the description
    does not name is left alone — nothing is invented, and the probe
    reports any required field no create can still reach.
    """
    repositories = ports.get("repositories") if isinstance(ports, dict) else None
    if not isinstance(repositories, list) or not isinstance(models, list):
        return ports
    for repository in repositories:
        if not isinstance(repository, dict):
            continue
        model = next((m for m in models if isinstance(m, dict)
                      and m.get("name") == repository.get("entity")), None)
        if model is None:
            continue
        for method in repository.get("methods") or []:
            if not isinstance(method, dict):
                continue
            from kernel.codegen import classify_crud
            if classify_crud(method.get("name") or "") != "create":
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            if any(is_entity_type(p.get("type"), [m.get("name") for m in models
                                                  if isinstance(m, dict)])
                   for p in params if isinstance(p, dict)):
                continue
            taken = {normalize(p.get("name")) for p in params
                     if isinstance(p, dict)}
            description = str(method.get("description") or "").lower()
            for field in model.get("fields") or []:
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                name = field["name"]
                if (field.get("primary_key") or field.get("nullable")
                        or normalize(name) in taken):
                    continue
                spelled = "(?:" + "|".join(
                    re.escape(form) for form in (name.lower(),
                                                 name.lower().replace("_", " "))
                ) + ")"
                described = re.search(r"\b" + spelled + r"\b", description)
                # A deduced state column is still a required create value:
                # the emitted create cannot insert NULL and the prompt does
                # not give it a default. Expose it rather than let every call
                # fail at the store. `timestamp` covers audit-style creates.
                if not described and name not in (
                        "status", "state", "timestamp"):
                    continue
                declared = str(field.get("type") or "").strip()
                params.append({
                    "name": name,
                    "type": _PORT_TYPES.get(declared.lower(), declared),
                    "status": _field_status(field)})
                taken.add(normalize(name))
                if log is not None:
                    log.write(
                        f"[ok] step persistence: "
                        f"{repository.get('interface_name') or repository.get('entity')}"
                        f".create describes '{name}' but takes no such "
                        f"parameter — added as {params[-1]['type']}")
    return ports


# --- a transform that does not fit the field's name -------------------------------

def _is_mapping_type(type_name):
    """A request/DTO-shaped parameter already carries the model fields."""
    if not isinstance(type_name, str):
        return False
    normalized = normalize(type_name)
    return normalized.endswith(("data", "request", "input", "dto", "payload"))


def _field_status(field):
    """The provenance to carry when a model field is propagated."""
    status = field.get("status") if isinstance(field, dict) else None
    return status if isinstance(status, str) and status else "explicit"


def repair_required_create_fields(ports, models, log=None):
    """Add every required model field a plain create method cannot receive.

    `repair_create_missing_fields` adds only fields the description names.  A
    repository create with no entity/mapping parameter still cannot insert a
    NOT NULL field that is absent from its signature; this pass adds those
    fields mechanically from the model, which is the same authority the CREATE
    emitter already uses.  Entity/mapping-style creates are left alone.
    """
    repositories = ports.get("repositories") if isinstance(ports, dict) else None
    if not isinstance(repositories, list) or not isinstance(models, list):
        return ports
    model_names = [m.get("name") for m in models if isinstance(m, dict)]
    for repository in repositories:
        if not isinstance(repository, dict):
            continue
        model = next((m for m in models if isinstance(m, dict)
                      and m.get("name") == repository.get("entity")), None)
        if model is None:
            continue
        for method in repository.get("methods") or []:
            if not isinstance(method, dict):
                continue
            from kernel.codegen import classify_crud
            if classify_crud(method.get("name") or "") != "create":
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            if any(is_entity_type(p.get("type"), model_names)
                   or _is_mapping_type(p.get("type"))
                   for p in params if isinstance(p, dict)):
                continue
            taken = {normalize(p.get("name")) for p in params
                     if isinstance(p, dict)}
            for field in model.get("fields") or []:
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                name = field["name"]
                if (field.get("primary_key") or field.get("nullable")
                        or normalize(name) in taken):
                    continue
                declared = str(field.get("type") or "").strip()
                params.append({
                    "name": name,
                    "type": _PORT_TYPES.get(declared.lower(), declared),
                    "status": _field_status(field)})
                taken.add(normalize(name))
                if log is not None:
                    log.write(
                        f"[ok] step persistence: "
                        f"{repository.get('interface_name') or repository.get('entity')}"
                        f".create cannot receive required '{name}' — added as "
                        f"{params[-1]['type']}")
    return ports


def repair_required_create_parameters(holders, models, log=None):
    """Add required model fields to custom create-like methods."""
    if not isinstance(holders, list) or not isinstance(models, list):
        return holders
    model_names = [m.get("name") for m in models if isinstance(m, dict)]
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        name = holder.get("service_name") or holder.get("interface_name") \
            or holder.get("entity") or ""
        base = normalize(name)
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        for method in holder.get("methods") or []:
            if not isinstance(method, dict):
                continue
            from kernel.codegen import classify_crud
            if classify_crud(method.get("name") or "") != "create":
                continue
            method_key = normalize(method.get("name") or "")
            model = next((m for m in models if isinstance(m, dict)
                          and normalize(m.get("name") or "") == base), None)
            if model is None:
                by_method = [
                    m for m in models if isinstance(m, dict)
                    and normalize(m.get("name") or "")
                    and normalize(m["name"]) in method_key
                ]
                candidates = [m for m in models if isinstance(m, dict)
                              and normalize(m.get("name") or "")
                              and normalize(m["name"]) in base]
                model = (by_method or candidates or [None])[0]
            if model is None:
                continue
            # A service can host a create for another entity
            # (`CustomerService.create_order`). The return type names the
            # created model, so its required fields — not the service name's
            # model — define the method parameters.
            returned = [
                candidate for candidate in models
                if isinstance(candidate, dict) and candidate.get("name")
                and normalize(candidate["name"]) in normalize(
                    str(method.get("return_type") or ""))
                and normalize(candidate["name"]) in method_key
            ]
            if len(returned) == 1:
                model = returned[0]
            params = method.get("params")
            if not isinstance(params, list):
                continue
            if any(is_entity_type(p.get("type"), model_names)
                   or _is_mapping_type(p.get("type"))
                   for p in params if isinstance(p, dict)):
                continue
            taken = {normalize(p.get("name")) for p in params
                     if isinstance(p, dict)}
            for field in model.get("fields") or []:
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                field_name = field["name"]
                if (field.get("primary_key") or field.get("nullable")
                        or normalize(field_name) in taken):
                    continue
                declared = str(field.get("type") or "").strip()
                params.append({
                    "name": field_name,
                    "type": _PORT_TYPES.get(declared.lower(), declared),
                    "status": _field_status(field)})
                taken.add(normalize(field_name))
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {name}.{method.get('name')} "
                        f"cannot receive required '{field_name}' — added")
    return holders


def repair_mapping_create_params(services, models, log=None):
    """Replace a create/update DTO parameter with the model fields it carries.

    A contract can describe a create as `create_customer(customer_data: dict)`
    even when the model declares name/email/phone/address.  The generated CRUD
    body then tries to insert the dictionary as a column named `customer_data`.
    The mapping's own name identifies its model; expanding it keeps the
    documented operation while making the body and the CLI surface concrete.
    """
    if not isinstance(services, list):
        return services
    models_by_name = {normalize(m.get("name")): m for m in models or []
                      if isinstance(m, dict) and m.get("name")}
    changed = 0
    for service in services:
        if not isinstance(service, dict):
            continue
        owner = normalize(str(service.get("service_name") or ""))
        for suffix in ("repository", "service"):
            if owner.endswith(suffix):
                owner = owner[:-len(suffix)]
                break
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            params = method.get("params")
            if not isinstance(params, list):
                continue
            replacement = []
            for param in params:
                if not isinstance(param, dict):
                    replacement.append(param)
                    continue
                name = str(param.get("name") or "")
                prefix = normalize(name)
                name_hint = any(prefix.endswith(suffix) for suffix in
                                ("data", "request", "input", "dto", "payload"))
                type_text = str(param.get("type") or "").strip().lower()
                for suffix in ("data", "request", "input", "dto", "payload"):
                    if prefix.endswith(suffix):
                        prefix = prefix[:-len(suffix)]
                        break
                from kernel.codegen import classify_crud
                is_create = classify_crud(method.get("name") or "") == "create"
                # An untyped mapping is expanded from the model. A named
                # create DTO such as `CustomerCreateRequest` is also the
                # model's create payload when its type starts with the model
                # name; without expansion the generated service accepts one
                # opaque object and cannot forward the documented fields.
                expand_dto = (
                    name_hint and is_create and type_text
                    and type_text.startswith(prefix)
                    and any(token in type_text
                            for token in ("request", "create", "dto")))
                if not (name_hint and type_text in (
                        "dict", "dict[str, any]", "mapping", "object")) \
                        and not expand_dto:
                    replacement.append(param)
                    continue
                model = models_by_name.get(prefix) or models_by_name.get(owner)
                if model is None:
                    replacement.append(param)
                    continue
                fields = [field for field in model.get("fields") or []
                          if isinstance(field, dict) and field.get("name")
                          and not field.get("primary_key")]
                if not fields:
                    replacement.append(param)
                    continue
                for field in fields:
                    declared = str(field.get("type") or "").strip()
                    replacement.append({
                        "name": field["name"],
                        "type": _PORT_TYPES.get(declared.lower(), declared),
                        "status": _field_status(field),
                    })
                changed += 1
            method["params"] = replacement
    if changed and log is not None:
        log.write(f"[ok] step contracts: expanded {changed} mapping parameter(s) "
                  "into model fields")
    return services


def repair_id_param_types(services, models, log=None):
    """A `*_id` method parameter is integer when its model key is.

    Matching the exact field name covers ordinary foreign keys.  A service
    method often names its own entity key `order_id` while the model calls the
    key `id`, and a repository key can be a composite (`OrderProduct.order_id`).
    Both cases are resolved from the model's primary key so a string id does
    not reach an integer store lookup.
    """
    if not isinstance(services, list):
        return services
    fields = {}
    models_by_name = {}
    for model in models or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        name = normalize(model["name"])
        models_by_name[name] = model
        for field in model.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                fields[normalize(field["name"])] = field

    def int_key(model):
        if not isinstance(model, dict):
            return False
        key = next((field for field in model.get("fields") or []
                    if isinstance(field, dict)
                    and (field.get("primary_key")
                         or normalize(field.get("name") or "") == "id")),
                   None)
        if key is None:
            key = next((field for field in model.get("fields") or []
                        if isinstance(field, dict)
                        and normalize(field.get("name") or "")
                        == normalize(str(model.get("name") or "") + "_id")),
                       None)
        return (isinstance(key, dict)
                and str(key.get("type") or "").strip().lower()
                in ("int", "integer"))

    changed = 0
    for service in services:
        if not isinstance(service, dict):
            continue
        holder = normalize(str(service.get("service_name") or ""))
        owner = holder
        for suffix in ("repository", "service"):
            if owner.endswith(suffix):
                owner = owner[:-len(suffix)]
                break
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict):
                    continue
                name = param.get("name")
                if not isinstance(name, str) or not normalize(name).endswith("id"):
                    continue
                if str(param.get("type") or "").strip().lower() not in (
                        "str", "string", "text", "uuid"):
                    continue
                field = fields.get(normalize(name))
                if field is not None:
                    is_int = str(field.get("type") or "").strip().lower() in (
                        "int", "integer")
                else:
                    prefix = normalize(name)[:-2] if normalize(name).endswith("id") else ""
                    is_int = int_key(models_by_name.get(prefix))
                if (field is None and not is_int
                        and normalize(name) in (
                            normalize(owner) + "id", "id")):
                    # A service's own key may omit the entity spelling
                    # (`OrderService.confirm_order(order_id)` for `Order.id`),
                    # but a declared field spelling wins: `Order.order_id` is
                    # a string order number, not the integer primary key.
                    is_int = int_key(models_by_name.get(owner))
                if is_int:
                    param["type"] = "int"
                    changed += 1
    if changed and log is not None:
        log.write(f"[ok] step contracts: retyped {changed} id parameter(s) to int")
    return services


def repair_adapter_id_transforms(adapters, services, log=None):
    """A flag naming an integer/UUID key must use LOOKUP_ID, not DIRECT.

    The CLI parser hands strings to adapters; a method declared
    `update(user_id: int)` cannot match the store key if DIRECT leaves it as
    `"1"`. Only fields whose name is an id and whose target parameter is
    integer-like are changed.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        ptypes = {normalize(p.get("name")): p.get("type")
                  for p in method.get("params") or []
                  if isinstance(p, dict) and p.get("name")}
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or field.get("transform") not in (
                    "DIRECT", "LOOKUP_ID"):
                continue
            name = str(field.get("field_name") or "")
            if not (normalize(name).endswith("id") or normalize(name) == "id"):
                continue
            declared = str(ptypes.get(normalize(field.get("target_param"))) or "").lower()
            if declared not in ("int", "integer", "uuid"):
                continue
            field["transform"] = "LOOKUP_ID"
            if not field.get("lookup_entity"):
                base = name[:-3] if normalize(name).endswith("id") else ""
                if not base:
                    target = str(field.get("target_param") or "")
                    base = target[:-3] if normalize(target).endswith("id") else ""
                if not base:
                    # A bare `id` names no entity. The repository/service that
                    # owns the method does: CategoryRepository -> Category.
                    holder = str(adapter.get("target_service") or "")
                    for suffix in ("Repository", "Service"):
                        if holder.endswith(suffix):
                            holder = holder[:-len(suffix)]
                            break
                    base = holder
                if base and base.lower() not in ("", "id"):
                    field["lookup_entity"] = base[:1].upper() + base[1:]
            if log is not None:
                log.write(
                    f"[ok] step adapters: {adapter.get('action_name')}.{name} "
                    f"targets an integer key — changed DIRECT to LOOKUP_ID")
    return adapters


_LOOKUP_STOPWORDS = frozenset({
    "add", "create", "delete", "remove", "update", "save", "set", "read",
    "get", "fetch", "find", "list", "one", "all", "by", "id", "service",
    "repository", "controller", "handler",
})


def _lookup_entity_candidates(adapter, method, field):
    """Names a LOOKUP_ID field could resolve to, most specific first."""
    candidates = []
    for text in (
            field.get("target_param"),
            (method or {}).get("name"),
            adapter.get("action_name"),
            adapter.get("target_service"),
    ):
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", str(text or "")):
            if normalize(token) not in _LOOKUP_STOPWORDS:
                candidates.append(token)
                for suffix in ("Repository", "Service"):
                    if token.endswith(suffix) and len(token) > len(suffix):
                        candidates.append(token[:-len(suffix)])
    return candidates


def repair_adapter_lookup_entities(adapters, services, repositories, models,
                                   log=None):
    """Resolve a LOOKUP_ID entity that names no declared model.

    A weaker extractor can write the service name (`Inventory`) where the
    model entity (`Product`) belongs. The target parameter, method name,
    command action and owning service are all evidence of the entity; use
    them when the recorded lookup name does not resolve to a model. Leave
    truly unknown names in place for the checker to report.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(list(services or []) + list(repositories or []))
    entities = {
        normalize(model.get("name")): model.get("name")
        for model in models or []
        if isinstance(model, dict) and model.get("name")
    }
    if not entities:
        return adapters
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or field.get("transform") != "LOOKUP_ID":
                continue
            lookup = field.get("lookup_entity")
            if isinstance(lookup, str) and normalize(lookup) in entities:
                canonical = entities[normalize(lookup)]
                if lookup != canonical:
                    field["lookup_entity"] = canonical
                    if log is not None:
                        log.write(
                            f"[ok] step adapters: {adapter.get('action_name')}."
                            f"{field.get('field_name')} lookup entity "
                            f"{lookup!r} canonicalized to {canonical}")
                continue
            resolved = next((entities[normalize(candidate)]
                             for candidate in _lookup_entity_candidates(
                                 adapter, method, field)
                             if normalize(candidate) in entities), None)
            if resolved is None:
                # A short relation name (`batch_id` -> `Batch`) can be a
                # suffix of the declared model (`ReagentBatch`). Accept only
                # a unique suffix match so an ambiguous abbreviation stays for
                # the checker rather than guessing.
                for candidate in _lookup_entity_candidates(
                        adapter, method, field):
                    token = normalize(candidate)
                    if len(token) < 3:
                        continue
                    matches = [
                        canonical for key, canonical in entities.items()
                        if key.endswith(token) and len(key) > len(token)
                    ]
                    if len(matches) == 1:
                        resolved = matches[0]
                        break
            if resolved is None:
                continue
            field["lookup_entity"] = resolved
            if log is not None:
                log.write(
                    f"[ok] step adapters: {adapter.get('action_name')}."
                    f"{field.get('field_name')} lookup entity {lookup!r} "
                    f"resolved to {resolved}")
    return adapters


def repair_compound_aggregate_patterns(matches, log=None):
    """Mark aggregates over a product expression as custom gaps.

    A method such as `calculate_total_order_amount` sums
    `quantity * unit_price` over child rows.  The model classifies it as a
    single-field aggregate, but every slot choice (SUM(quantity),
    SUM(unit_price)) would produce wrong code.  Keep it as a gap so the
    generator treats it as custom logic instead of asking an impossible slot
    question.
    """
    if not isinstance(matches, list):
        return matches
    changed = 0
    for entry in matches:
        if not isinstance(entry, dict):
            continue
        pattern = str(entry.get("pattern_id") or "")
        if not pattern.startswith("AGGREGATE"):
            continue
        text = str(entry.get("text") or "").lower()
        if not any(hint in text for hint in
                   ("product of", "multiplied by", "*")):
            continue
        entry["claimed_pattern_id"] = (
            entry.get("claimed_pattern_id") or pattern)
        entry["claimed_confidence"] = entry.get("confidence")
        entry["pattern_id"] = "NO_PATTERN_IN_DOMAIN"
        entry["decision"] = "undefined"
        entry["undecided_stage"] = None
        entry["runner_up_pattern_id"] = None
        entry["runner_up_confidence"] = 0.0
        entry["margin"] = None
        entry["rejection"] = (
            "compound aggregate multiplies fields; no single-field "
            "aggregate pattern applies")
        changed += 1
        if log is not None:
            log.write(
                f"[ok] step patterns: {entry.get('source')} computes a "
                "compound aggregate — classified as custom gap instead of "
                "asking a single-field slot")
    return matches


def repair_unsupported_price_margins(matches, log=None):
    """Drop a price-margin guard whose invariant names no price pair.

    A single `amount > 0` invariant is a positivity check, not a
    selling-price-vs-cost rule. The price-margin emitter otherwise pairs the
    first two numeric fields (`id` and `amount`) and rejects valid updates.
    """
    kept = []
    for match in matches or []:
        if not isinstance(match, dict):
            continue
        if normalize(match.get("pattern_id") or "") == "pricemarginguard":
            text = normalize(match.get("text") or "")
            if not any(word in text for word in
                       ("price", "cost", "selling", "margin", "discount")):
                if log is not None:
                    log.write(
                        "[ok] step patterns: dropped price-margin guard with "
                        "no price/cost pair")
                continue
        kept.append(match)
    return kept


def repair_orphan_capability_methods(services, adapters, log=None):
    """Drop an adapter-provenance method no adapter can reach.

    A capability method is added for an adapter. If later surface/adapter
    repair removes that adapter, the method remains as an unreachable stub and
    makes an otherwise complete project report a stub. Only methods explicitly
    marked `capability_adapter` are considered.
    """
    targets = {
        (normalize(item.get("target_service") or ""),
         normalize(item.get("target_method") or ""))
        for item in adapters or [] if isinstance(item, dict)
    }
    kept = []
    for service in services or []:
        if not isinstance(service, dict):
            continue
        holder = normalize(service.get("service_name") or "")
        methods = []
        for method in service.get("methods") or []:
            if (isinstance(method, dict)
                    and method.get("provenance") == "capability_adapter"
                    and (holder, normalize(method.get("name") or "")) not in targets):
                if log is not None:
                    log.write(
                        f"[ok] step adapters: dropped orphan capability method "
                        f"{service.get('service_name')}.{method.get('name')}")
                continue
            methods.append(method)
        if methods:
            service = dict(service)
            service["methods"] = methods
            kept.append(service)
    return kept


def prune_unreferenced_service_methods(services, adapters, log=None,
                                        planned_services=()):
    """Keep only service methods an interaction adapter can reach.

    The contract generator is free to propose helper methods, but a service
    method with no command/adapter target is an unreachable stub.  Keeping it
    creates method-contract review questions and platform drift; pruning it
    makes the service surface follow the command surface.  A planned business
    service from capability_services is the exception: it is part of the
    structural contract even while its adapter mapping is being repaired.
    """
    targets = {
        (normalize(item.get("target_service") or ""),
         normalize(item.get("target_method") or ""))
        for item in adapters or () if isinstance(item, dict)
    }
    planned = {normalize(name) for name in planned_services or () if name}
    kept = []
    removed = 0
    for service in services or ():
        if not isinstance(service, dict):
            continue
        service_name = str(service.get("service_name") or "")
        if not service_name.endswith("Service"):
            kept.append(service)
            continue
        if normalize(service_name) in planned:
            kept.append(service)
            continue
        holder = normalize(service_name)
        methods = []
        for method in service.get("methods") or ():
            if not isinstance(method, dict):
                continue
            if (holder, normalize(method.get("name") or "")) not in targets:
                removed += 1
                if log is not None:
                    log.write(
                        "[ok] step contracts: pruned unreferenced service "
                        f"method {service_name}.{method.get('name')}")
                continue
            methods.append(method)
        if methods:
            kept.append({**service, "methods": methods})
    if log is not None and removed:
        log.write(
            f"[ok] step contracts: pruned {removed} unreferenced service "
            "method(s)")
    return kept


def prune_orphan_contract_patterns(matches, services, repositories=(), log=None):
    """Drop pattern entries whose contract holder/method was pruned."""
    known = set()
    for service in list(services or ()) + list(repositories or ()):
        if not isinstance(service, dict):
            continue
        holder = normalize(
            service.get("service_name")
            or service.get("interface_name")
            or service.get("entity")
            or "")
        for method in service.get("methods") or ():
            if isinstance(method, dict) and method.get("name"):
                known.add((holder, normalize(method.get("name") or "")))
    kept = []
    removed = 0
    for entry in matches or ():
        if not isinstance(entry, dict):
            kept.append(entry)
            continue
        source = str(entry.get("source") or "")
        if source.startswith("contract:"):
            holder, separator, method = source[len("contract:"):].partition(".")
            if separator and (
                    normalize(holder), normalize(method)) not in known:
                removed += 1
                continue
        kept.append(entry)
    if log is not None and removed:
        log.write(
            f"[ok] step patterns: pruned {removed} orphan contract pattern(s)")
    return kept


def repair_paginated_patterns(matches, services, repositories, log=None):
    """Classify a page-parameter read from its signature, not its DTO shape.

    A method returning a page wrapper (`PaginatedCustomerList`) has no entity
    in its return annotation, so the classifier can call it READ_ONE_BY_ID
    even when it takes page/page_size. The signature is decisive.
    """
    if not isinstance(matches, list):
        return matches
    index = _service_method_index(list(services or []) + list(repositories or []))
    for entry in matches:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        if not isinstance(source, str) or not source.startswith("contract:"):
            continue
        holder, _, method_name = source[len("contract:"):].partition(".")
        method = index.get(normalize(holder), {}).get(normalize(method_name))
        if method is None or pagination_params(method) is None:
            continue
        if entry.get("pattern_id") == "FILTER_WITH_PAGINATION":
            continue
        entry["pattern_id"] = "FILTER_WITH_PAGINATION"
        entry["decision"] = "decided"
        entry["undecided_stage"] = None
        entry["rejection"] = None
        entry["claimed_pattern_id"] = "FILTER_WITH_PAGINATION"
        entry["claimed_confidence"] = 1.0
        if log is not None:
            log.write(
                f"[ok] step patterns: {holder}.{method_name} classified as "
                "FILTER_WITH_PAGINATION from its page parameters")
    return matches


def repair_contract_write_methods(contracts, repositories, models, log=None):
    """Add a standard update method a contract names but the repository omits.

    `confirm_order` may write `OrderRepository.update` while the extraction
    omitted that operation from the Order repository. The update signature is
    still fully determined by the Order model; the contract cannot be compiled
    or checked without it.
    """
    if not isinstance(contracts, list) or not isinstance(repositories, list):
        return repositories
    by_name = {
        normalize(repo.get("interface_name") or repo.get("entity") or ""): repo
        for repo in repositories if isinstance(repo, dict)
    }
    model_by_name = {
        normalize(model.get("name") or ""): model
        for model in models or [] if isinstance(model, dict) and model.get("name")
    }
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        for effect in contract.get("effects") or []:
            if not isinstance(effect, dict):
                continue
            write = effect.get("write")
            if not isinstance(write, str) or "." not in write:
                continue
            repo_name, method_name = write.split(".", 1)
            repo = by_name.get(normalize(repo_name))
            if repo is None or normalize(method_name) != "update":
                continue
            methods = repo.setdefault("methods", [])
            if any(isinstance(method, dict)
                   and normalize(method.get("name") or "") == "update"
                   for method in methods):
                continue
            entity = repo.get("entity")
            model = model_by_name.get(normalize(entity or ""))
            if model is None:
                continue
            fields = [field for field in model.get("fields") or []
                      if isinstance(field, dict) and field.get("name")]
            primary = next((field["name"] for field in fields
                            if field.get("primary_key")), "id")
            params = [{"name": primary, "type": "int"}]
            for field in fields:
                if field["name"] == primary:
                    continue
                params.append({
                    "name": field["name"],
                    "type": {
                        "int": "int", "integer": "int", "string": "str",
                        "text": "str", "boolean": "bool", "bool": "bool",
                        "float": "float", "decimal": "int",
                        "date": "datetime.date", "datetime": "datetime.datetime",
                        "timestamp": "datetime.datetime",
                    }.get(str(field.get("type") or "").strip().lower(), "str"),
                    "status": _field_status(field),
                })
            methods.append({
                "name": "update",
                "description": f"Updates an existing {entity}.",
                "params": params,
                "return_type": entity,
                "raises": [],
                "provenance": "contract_write",
                "review_required": True,
            })
            if log is not None:
                log.write(
                    f"[ok] step contracts: added {repo_name}.update for "
                    f"{entity} named by a contract")
    return repositories


def ungrounded_methods(services, repositories, models, requirements,
                       intentions=None):
    """`[(holder, method, reason)]` for methods with no prompt/model evidence.

    Two safe signals are used: the existing grounding report (verb has no
    requirement support) and a method parameter that names a field the owning
    model does not declare. Standard CRUD wrappers and special transport
    parameters are exempt.
    """
    from kernel.extraction import grounding

    reasons = {}
    report = grounding.report(requirements or "", intentions or [], services or [])
    for item in report.get("extra_methods") or []:
        reasons[(item.get("holder"), item.get("method"))] = item.get("reason")

    special = {
        "id", "ids", "page", "pagesize", "limit", "offset", "query", "data",
        "payload", "json", "jsondata", "file", "filepath", "path", "output",
        "start", "startdate", "end", "enddate", "from", "fromdate", "to",
        "todate", "month", "year", "sort", "sortby", "order", "orderby",
        "direction", "ascending", "descending", "asc", "desc",
        "filter", "filterby", "groupby", "searchby",
        "domain", "emaildomain", "threshold",
        # Operands of stock/quantity capabilities: `restock(id, qty)` names
        # how much to add, not a field the Product model must declare.
        "qty", "quantity", "amount",
    }
    model_by_name = {normalize(model.get("name")): model
                     for model in models or []
                     if isinstance(model, dict) and model.get("name")}

    def model_for(holder):
        base = normalize(holder or "")
        for suffix in ("repository", "service", "manager"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        return model_by_name.get(base)

    def inspect(holder, method):
        if not isinstance(method, dict) or not isinstance(method.get("name"), str):
            return
        name = method.get("name")
        key = (holder, name)
        if key in reasons:
            return
        model = model_for(holder)
        if model is None:
            candidates = [
                m for m in models or []
                if isinstance(m, dict) and m.get("name")
                and (normalize(m["name"]) in normalize(holder or "")
                     or normalize(m["name"]) in normalize(name))
            ]
            if len(candidates) == 1:
                model = candidates[0]
        if model is None:
            # A composite service such as BorrowingReportService has no
            # entity to strip from its name; a return type naming no declared
            # model (`BookBorrowReport`) is still an ungrounded invention.
            known = set(model_by_name) | {
                "list", "dict", "tuple", "set", "optional", "union", "any",
                "none", "str", "int", "float", "bool", "datetime", "date",
            }
            returns = str(method.get("return_type") or "")
            for token in re.findall(r"[A-Z][A-Za-z0-9_]*", returns):
                key_type = normalize(token)
                if key_type in known or key_type in normalize(requirements):
                    continue
                reasons[key] = (
                    f"return type {token!r} is not a declared model or prompt type")
                return
            return
        fields = {normalize(field.get("name"))
                  for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")}
        if not fields:
            return
        if normalize(name) in model_by_name or normalize(name).endswith(
                ("repository", "service")):
            reasons[key] = "method name is an entity/repository, not an operation"
            return
        method_norm = normalize(name)
        if method_norm in ("cancelorder", "confirmorder") \
                and normalize(model.get("name")) not in ("order", "orderline") \
                and "status" not in fields \
                and not any("order" in field_name for field_name in fields):
            reasons[key] = (
                f"order action on {model.get('name')}, which has no order or "
                "status field")
            return
        if method_norm.startswith(("set", "update", "change")) \
                and len(method.get("params") or []) == 2:
            value_param = next(
                (str(param.get("name")) for param in method.get("params") or []
                 if isinstance(param, dict) and param.get("name")
                 and not normalize(param["name"]).endswith("id")), None)
            if value_param:
                tokens = [token for token in re.split(
                    r"[^a-z0-9]+", normalize(value_param)) if len(token) >= 3]
                fields = {
                    normalize(field.get("name"))
                    for field in model.get("fields") or []
                    if isinstance(field, dict) and field.get("name")
                }
                if not any(token in field_name
                           for token in tokens for field_name in fields):
                    reasons[key] = (
                        f"state parameter {value_param!r} names no "
                        f"{model.get('name')} field")
                    return
        # A due/overdue/deadline method needs a date/deadline field, or an
        # explicit temporal statement in the prompt. Otherwise the method
        # invents a capability the model cannot support.
        temporal_text = normalize(str(name) + " " + str(method.get("description") or ""))
        temporal_terms = ("due", "overdue", "deadline", "expired", "expiring",
                          "expiration", "upcoming", "withinnext", "next24")
        if any(term in temporal_text for term in temporal_terms):
            supports_temporal = any(
                any(marker in normalize(field_name)
                    for marker in ("due", "deadline", "expire", "expir",
                                   "schedule"))
                for field_name in fields)
            if not supports_temporal and not any(
                    term in normalize(requirements) for term in temporal_terms):
                reasons[key] = (
                    "temporal method names a due/deadline predicate but the "
                    f"model has no {model.get('name')} date field and the prompt "
                    "does not state one")
                return
        if pagination_params(method) is not None:
            # A paginated read returns a page wrapper, not an entity; its
            # page/page_size parameters are the decisive evidence.
            return
        returns = str(method.get("return_type") or "")
        known_types = set(model_by_name) | {
            "list", "dict", "tuple", "set", "optional", "union", "any",
            "none", "str", "int", "float", "bool", "datetime", "date",
        }
        for token in re.findall(r"[A-Z][A-Za-z0-9_]*", returns):
            key_type = normalize(token)
            if key_type in known_types or key_type in normalize(requirements):
                continue
            reasons[key] = (
                f"return type {token!r} is not a declared model or prompt type")
            return
        # A parameterless `..._by_region`/`..._by_dimension` name needs that
        # dimension in the prompt or model. Methods with parameters are
        # checked parameter by parameter below.
        if not method.get("params"):
            for dimension in re.findall(r"_by_([a-z][a-z0-9_]*)",
                                        str(name).lower()):
                dimension = normalize(dimension)
                if dimension not in fields and dimension not in normalize(requirements):
                    reasons[key] = (
                        f"grouping dimension {dimension!r} is not in the prompt "
                        f"or {model.get('name')} fields")
                    return
        method_key = normalize(name)
        if method_key.startswith(("create", "read", "update", "delete")):
            return
        for param in method.get("params") or []:
            if not isinstance(param, dict) or not param.get("name"):
                continue
            raw = str(param["name"])
            key_name = normalize(raw)
            if key_name in fields or key_name in special \
                    or key_name.endswith(("id", "ids", "data", "payload",
                                          "request", "input", "dto")):
                continue
            base_name = next(
                (key_name[len(prefix):] for prefix in
                 ("max", "min", "from", "to", "start", "end",
                  "below", "under")
                 if key_name.startswith(prefix)
                 and key_name[len(prefix):] in fields),
                None)
            if base_name is not None:
                continue
            reasons[key] = (
                f"parameter {raw!r} names no {model.get('name')} field")
            return

    for service in services or []:
        if not isinstance(service, dict):
            continue
        holder = service.get("service_name")
        for method in service.get("methods") or []:
            inspect(holder, method)
    service_high_level = {
        normalize(method.get("name"))
        for service in services or [] if isinstance(service, dict)
        for method in service.get("methods") or []
        if isinstance(method, dict)
        and normalize(method.get("name") or "").startswith(("import", "export"))
    }
    for repo in repositories or []:
        if not isinstance(repo, dict):
            continue
        holder = repo.get("interface_name") or repo.get("entity")
        for method in repo.get("methods") or []:
            inspect(holder, method)
            name = method.get("name") if isinstance(method, dict) else None
            if isinstance(name, str) and normalize(name).startswith(
                    ("import", "export")) \
                    and normalize(name) in service_high_level:
                reasons[(holder, name)] = (
                    "repository duplicates the higher-level service operation")
    return [(holder, method, reason) for (holder, method), reason in reasons.items()]


def repair_ungrounded_methods(documents, requirements, intentions=None, log=None):
    """Remove methods with no prompt/model evidence and cascade references."""
    services = documents.get("service_contracts") or []
    ports = documents.get("persistence_ports") or {}
    repositories = ((ports.get("repositories") if isinstance(ports, dict) else [])
                    or [])
    models = documents.get("data_models") or []
    drops = ungrounded_methods(services, repositories, models, requirements,
                               intentions)
    dropped = {(normalize(holder), normalize(method))
               for holder, method, _reason in drops}

    def keep_method(holder, method):
        return (normalize(holder or ""), normalize(method or "")) not in dropped

    kept_services = []
    for service in services:
        methods = [m for m in service.get("methods") or []
                   if isinstance(m, dict)
                   and keep_method(service.get("service_name"), m.get("name"))]
        if methods:
            service = dict(service)
            service["methods"] = methods
            kept_services.append(service)
    documents["service_contracts"] = kept_services

    if isinstance(ports, dict):
        kept_repos = []
        for repo in repositories:
            methods = [m for m in repo.get("methods") or []
                       if isinstance(m, dict)
                       and keep_method(repo.get("interface_name") or repo.get("entity"),
                                       m.get("name"))]
            if methods:
                repo = dict(repo)
                repo["methods"] = methods
                kept_repos.append(repo)
        ports = dict(ports)
        ports["repositories"] = kept_repos
        documents["persistence_ports"] = ports

    available = {
        (normalize(service.get("service_name")), normalize(m.get("name")))
        for service in kept_services for m in service.get("methods") or []
        if isinstance(m, dict)
    }
    available.update({
        (normalize(repo.get("interface_name") or repo.get("entity")),
         normalize(m.get("name")))
        for repo in (ports.get("repositories") if isinstance(ports, dict) else [])
        for m in repo.get("methods") or [] if isinstance(m, dict)
    })
    adapters = [adapter for adapter in documents.get("interaction_adapters") or []
                if isinstance(adapter, dict)
                and (normalize(adapter.get("target_service")),
                     normalize(adapter.get("target_method"))) in available]
    documents["interaction_adapters"] = adapters
    available = {
        (normalize(service.get("service_name")), normalize(m.get("name")))
        for service in kept_services for m in service.get("methods") or []
        if isinstance(m, dict)
    }
    available.update({
        (normalize(repo.get("interface_name") or repo.get("entity")),
         normalize(m.get("name")))
        for repo in (ports.get("repositories") if isinstance(ports, dict) else [])
        for m in repo.get("methods") or [] if isinstance(m, dict)
    })
    matches = []
    for match in documents.get("pattern_matches") or []:
        source = str(match.get("source") or "") if isinstance(match, dict) else ""
        if source.startswith("contract:"):
            holder, _, method = source.removeprefix("contract:").partition(".")
            if (normalize(holder), normalize(method)) not in available:
                continue
        matches.append(match)
    documents["pattern_matches"] = matches
    contracts_doc = documents.get("method_contracts")
    if isinstance(contracts_doc, dict):
        contracts_doc = dict(contracts_doc)
        contracts_doc["method_contracts"] = [
            contract for contract in contracts_doc.get("method_contracts") or []
            if not (isinstance(contract, dict)
                    and (normalize(contract.get("holder")),
                         normalize(contract.get("method"))) in dropped)
        ]
        documents["method_contracts"] = contracts_doc
    if log is not None:
        for holder, method, reason in drops:
            log.write(f"[ok] step grounding: dropped {holder}.{method} — {reason}")
    return drops


def _transition_evidence(requirements):
    """`(entity, target) -> source states` stated by the requirements.

    A prompt can say "An order starts in pending and can become confirmed,
    shipped or cancelled." The extraction has no structured transition table,
    so the sentence is read here. A missing sentence leaves the method's
    conventional source state as the fallback.
    """
    evidence = {}
    text = requirements if isinstance(requirements, str) else ""
    spec = pattern_rules.state_evidence()
    ignored = set(spec.get("ignored_words") or ())
    for sentence in re.split(r"[.;\n]", text):
        match = re.search(spec.get("pattern") or r"$^", sentence,
                          re.IGNORECASE)
        if not match:
            continue
        entity = normalize(match.group(1))
        source = match.group(2).lower()
        targets = []
        for quoted, single, bare in re.findall(
                r"`([^`]+)`|'([^']+)'|\b([A-Za-z_][A-Za-z0-9_]*)\b",
                match.group(3)):
            word = (quoted or single or bare).strip().lower()
            if word and word not in ignored:
                targets.append(word)
        for target in targets:
            evidence.setdefault((entity, normalize(target)), set()).add(source)
    return evidence


def repair_create_fields(contracts, repositories, models, requirements="",
                         invariants=(), log=None):
    """Give a create contract every required field the model declares.

    A confirmed create may name only the call and the two foreign keys; the
    generated closed-contract body then omits a required non-null date or
    status and the repository raises NOT NULL at runtime. The model fields are
    the authority: bind an FK to its seeded binding, use today for a date, the
    documented interval for a due date, and the first documented status value.
    """
    if not isinstance(contracts, list):
        return contracts
    text = requirements or ""
    repos = {
        item.get("interface_name") or item.get("entity"): item
        for item in repositories or []
        if isinstance(item, dict)
    }
    models_by = {
        normalize(item.get("name")): item
        for item in models or []
        if isinstance(item, dict) and item.get("name")
    }
    added = []
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        bindings = {
            normalize(item.get("name")): item
            for item in contract.get("bindings") or []
            if isinstance(item, dict) and item.get("name")
        }
        for create in contract.get("creates") or []:
            if not isinstance(create, dict):
                continue
            class_name = create.get("class")
            call = str(create.get("call") or "")
            repo_name, _, method_name = call.partition(".")
            repo = repos.get(repo_name)
            model = models_by.get(normalize(class_name or ""))
            if repo is None or model is None:
                continue
            method = next(
                (item for item in repo.get("methods") or []
                 if isinstance(item, dict)
                 and item.get("name") == method_name), None)
            if method is None:
                continue
            params = {
                item.get("name") for item in method.get("params") or []
                if isinstance(item, dict) and item.get("name")
            }
            fields = create.setdefault("fields", {})
            if not isinstance(fields, dict):
                continue
            for field in model.get("fields") or []:
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                name = field["name"]
                if (field.get("primary_key") or field.get("nullable")
                        or name in fields or name not in params):
                    continue
                if name.endswith("_id"):
                    binding = bindings.get(normalize(name[:-3]))
                    if binding is not None:
                        fields[name] = f"{binding['name']}.id"
                        added.append(f"{class_name}.{name}")
                    continue
                kind = str(field.get("type") or "").lower()
                if kind in ("date", "datetime", "timestamp"):
                    if ("due" in normalize(name)
                            and re.search(r"\b14\s+(?:calendar\s+)?days?\b",
                                          text, re.IGNORECASE)):
                        fields[name] = "today+14d"
                    else:
                        fields[name] = "today"
                    added.append(f"{class_name}.{name}")
                    continue
                if normalize(name) in ("status", "state"):
                    allowed = []
                    pattern = re.compile(
                        rf"\b{re.escape(class_name)}\.{re.escape(name)}\s+"
                        rf"must\s+be\s+one\s+of\s*\[([^\]]*)\]",
                        re.IGNORECASE)
                    for invariant in invariants or ():
                        if not isinstance(invariant, dict):
                            continue
                        match = pattern.search(str(invariant.get("text") or ""))
                        if match:
                            allowed = re.findall(
                                r"['\"]([^'\"]+)['\"]", match.group(1))
                            if allowed:
                                break
                    fields[name] = repr(allowed[0]) if allowed else "'active'"
                    added.append(f"{class_name}.{name}")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: filled {len(added)} required create "
            f"field(s): {', '.join(added[:8])}")
    return contracts


def _natural_key_crud_contract(record, services, models):
    """A contract for update/delete by a non-key field is obsolete.

    The generator resolves the natural key to the primary key and performs the
    repository write itself. Keeping a contract whose effect targets the
    natural key makes the verifier demand a fake increment or a failed lookup.
    """
    if not isinstance(record, dict):
        return False
    method_name = normalize(record.get("method") or "")
    if not any(word in method_name for word in ("update", "delete", "remove")):
        return False
    service = next(
        (item for item in services or []
         if isinstance(item, dict)
         and item.get("service_name") == record.get("holder")), None)
    method = next(
        (item for item in (service or {}).get("methods") or []
         if isinstance(item, dict) and item.get("name") == record.get("method")),
        None)
    if method is None:
        return False
    params_list = [str(param.get("name")) for param in method.get("params") or []
                   if isinstance(param, dict) and param.get("name")]
    if method_name.startswith(("set", "update", "change")) \
            and len(params_list) == 2:
        value_params = [name for name in params_list
                        if not normalize(name).endswith("id")]
        if value_params:
            value_tokens = {
                token for token in re.split(r"[^a-z0-9]+",
                                            normalize(value_params[0]))
                if len(token) >= 3
            }
            for effect in record.get("effects") or []:
                target = str(effect.get("target") or "")
                field = normalize(target.split(".", 1)[-1])
                if any(token in field for token in value_tokens):
                    return True
    params = {normalize(param.get("name")) for param in method.get("params") or []
              if isinstance(param, dict) and param.get("name")}
    entity = next(
        (model for model in models or []
         if isinstance(model, dict) and model.get("name")
         and normalize(model["name"]) in normalize(record.get("holder") or "")),
        None)
    if entity is None:
        return False
    fields = {
        normalize(field.get("name")): field
        for field in entity.get("fields") or []
        if isinstance(field, dict) and field.get("name")
    }
    primary = next((name for name, field in fields.items()
                    if field.get("primary_key")), None)
    if primary and primary in params:
        return False
    return any(
        name in params and (field.get("unique")
                            or name in ("isbn", "sku", "email", "code"))
        for name, field in fields.items()
        if not field.get("primary_key")
    ) or any(
        match and normalize(match) in fields
        for match in re.findall(
            r"\bby\s+([A-Za-z_][A-Za-z0-9_]*)",
            str(method.get("description") or ""), re.IGNORECASE)
    )


def repair_contracts(contracts, services, repositories, models, requirements="",
                     log=None):
    """Repair generic contract holes the model can infer from the prompt.

    Two structural mistakes recur when the contract review is answered
    automatically:

    - an effect on a cancellation/return says `decrement` even though the
      prompt says the stock or copy count is restored;
    - the contract names an entity in a precondition/effect but carries no
      binding for the `<entity>_id` parameter that reads it.

    Both are document defects, not code-generation defects. The repair is
    limited to words present in the prompt, and it only adds bindings to
    repositories whose `read_one` method exists.
    """
    if not isinstance(contracts, list):
        return contracts
    kept_contracts = []
    for record in contracts:
        if _natural_key_crud_contract(record, services, models):
            if log is not None:
                log.write(
                    f"[ok] step contracts: dropped obsolete natural-key "
                    f"contract {record.get('holder')}.{record.get('method')}")
            continue
        kept_contracts.append(record)
    contracts[:] = kept_contracts
    text = (requirements or "").lower()
    repair_words = pattern_rules.contract_repair_words()
    restore_intent = any(
        phrase in text for phrase in repair_words.get("restore_phrases") or ())
    returned_intent = (repair_words.get("returned_value") or "") in text
    cancelled_intent = any(
        value in text for value in repair_words.get("cancelled_values") or ())
    index = _service_method_index(list(services or []) + list(repositories or []))
    repos_by_entity = {}
    for repo in repositories or []:
        if not isinstance(repo, dict):
            continue
        entity = repo.get("entity")
        interface = repo.get("interface_name") or entity
        if not isinstance(entity, str) or not isinstance(interface, str):
            continue
        methods = {normalize(method.get("name"))
                   for method in repo.get("methods") or []
                   if isinstance(method, dict) and method.get("name")}
        if "readone" in methods:
            repos_by_entity.setdefault(normalize(entity), interface)
    model_names = {normalize(model.get("name")): model.get("name")
                   for model in models or []
                   if isinstance(model, dict) and model.get("name")}
    known = {(record.get("holder"), record.get("method"))
             for record in contracts if isinstance(record, dict)}
    # A state transition may have a service method and human description but
    # no contract at all (ship_order is the common case). Synthesize the
    # single, unambiguous status write from the method verb and its `<x>_id`
    # parameter; the contract compiler can then emit it mechanically.
    state_verbs = {
        verb: tuple(values)
        for verb, values in (
            pattern_rules.state_transition_synthesis().get("verbs") or {}
        ).items()
    }
    transition_evidence = _transition_evidence(requirements)
    models_by_name = {
        normalize(model.get("name")): model
        for model in models or []
        if isinstance(model, dict) and model.get("name")
    }
    for service in services or []:
        if not isinstance(service, dict):
            continue
        holder = service.get("service_name") or ""
        if normalize(holder).endswith("repository"):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            method_name = method.get("name")
            verb = next((word for word in state_verbs
                         if normalize(method_name).startswith(word)), None)
            if verb is None or (holder, method_name) in known:
                continue
            params = [param.get("name") for param in method.get("params") or []
                      if isinstance(param, dict) and param.get("name")]
            entity = next((model_names[normalize(name[:-3])]
                           for name in params
                           if normalize(name).endswith("id")
                           and normalize(name[:-3]) in model_names), None)
            if entity is None:
                continue
            entity_param = next(name for name in params
                                if normalize(name[:-3]) == normalize(entity)
                                and normalize(name).endswith("id"))
            interface = repos_by_entity.get(normalize(entity))
            if interface is None:
                continue
            value, expected = state_verbs[verb]
            # A synthesized effect must name a field the model actually has.
            # A booking model may use `is_confirmed` rather than `status`;
            # writing a contract for the absent `status` makes every body
            # unprovable. Prefer the string state field, then the boolean flag
            # that names this verb or its destination state.
            model = models_by_name.get(normalize(entity)) or {}
            fields = [field for field in model.get("fields") or []
                      if isinstance(field, dict) and field.get("name")]
            state_field = next(
                (field for field in fields
                 if normalize(field["name"]) in ("status", "state")), None)
            boolean_field = None
            if state_field is None:
                boolean_field = next(
                    (field for field in fields
                     if str(field.get("type") or "").lower()
                     in ("bool", "boolean")
                     and (normalize(verb) in normalize(field["name"])
                          or normalize(value) in normalize(field["name"]))),
                    None)
            if state_field is None and boolean_field is None:
                if log is not None:
                    log.write(
                        f"[!] step contracts: not synthesizing "
                        f"{holder}.{method_name} — {entity} has no state field")
                continue
            sources = transition_evidence.get(
                (normalize(entity), normalize(value)), set()).copy()
            if expected:
                sources.add(expected)
            binding_name = normalize(entity)
            error = next((item.get("name") for item in models or []
                          if isinstance(item, dict)
                          and "status" in normalize(item.get("name") or "")),
                         None) or "ValueError"
            field_name = (state_field or boolean_field)["name"]
            record = {
                "holder": holder,
                "method": method_name,
                "decided_by": "auto",
                "bindings": [{
                    "name": binding_name,
                    "repository": interface,
                    "method": "read_one",
                    "args": [entity_param],
                }],
                "effects": [{
                    "target": f"{binding_name}.{field_name}",
                    "op": "set",
                    "value": f"'{value}'" if state_field else "True",
                    "write": f"{interface}.update",
                }],
            }
            if sources:
                if state_field:
                    ordered_sources = sorted(sources)
                    if len(ordered_sources) == 1:
                        check = (f"{binding_name}.{field_name} == "
                                 f"'{ordered_sources[0]}'")
                    else:
                        check = (f"{binding_name}.{field_name} in "
                                 "{" + ", ".join(repr(item) for item in ordered_sources) + "}")
                else:
                    check = f"not {binding_name}.{field_name}"
                record["preconditions"] = [{
                    "check": check,
                    "raise_when": "false",
                    "error": error,
                }]
            contracts.append(record)
            known.add((holder, method_name))
            if log is not None:
                log.write(
                    f"[ok] step contracts: synthesized {holder}.{method_name} "
                    f"{field_name}={value} from its {verb} verb")
    for record in contracts:
        if not isinstance(record, dict):
            continue
        holder = record.get("holder")
        method_name = record.get("method")
        method = index.get(normalize(holder or ""), {}).get(
            normalize(method_name or ""))
        if method is None:
            continue
        params = [param.get("name") for param in method.get("params") or []
                  if isinstance(param, dict) and isinstance(param.get("name"), str)]
        # A contract may spell a status effect as `order.status` while the
        # model declares `order_status`.  The model field is authoritative;
        # rewrite only an unambiguous suffix alias.
        for effect in record.get("effects") or []:
            if not isinstance(effect, dict):
                continue
            target = effect.get("target")
            if not isinstance(target, str) or "." not in target:
                continue
            variable, _sep, field = target.partition(".")
            model = next(
                (item for item in models or []
                 if isinstance(item, dict)
                 and normalize(item.get("name") or "") == normalize(variable)),
                None)
            if model is None:
                continue
            model_fields = [
                item.get("name") for item in model.get("fields") or []
                if isinstance(item, dict) and item.get("name")
            ]
            if field in model_fields:
                continue
            candidates = [
                name for name in model_fields
                if normalize(name).endswith(normalize(field))
                or normalize(field).endswith(normalize(name))
            ]
            if len(candidates) == 1:
                effect["target"] = f"{variable}.{candidates[0]}"
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {holder}.{method_name} effect "
                        f"{target} uses model field {candidates[0]}")
        for precondition in record.get("preconditions") or []:
            check = precondition.get("check") if isinstance(precondition, dict) else None
            if not isinstance(check, str):
                continue
            def replace_check(match):
                variable, field = match.group(1), match.group(2)
                model = next(
                    (item for item in models or []
                     if isinstance(item, dict)
                     and normalize(item.get("name") or "") == normalize(variable)),
                    None)
                if model is None:
                    return match.group(0)
                names = [item.get("name") for item in model.get("fields") or []
                         if isinstance(item, dict) and item.get("name")]
                if field in names:
                    return match.group(0)
                aliases = [name for name in names
                           if normalize(name).endswith(normalize(field))
                           or normalize(field).endswith(normalize(name))]
                if len(aliases) == 1:
                    return f"{variable}.{aliases[0]}"
                return match.group(0)
            check = re.sub(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b",
                           replace_check, check)
            precondition["check"] = check
        bindings = record.setdefault("bindings", [])
        bound = {normalize(item.get("name")) for item in bindings
                 if isinstance(item, dict) and item.get("name")}
        referenced = []
        for effect in record.get("effects") or []:
            target = effect.get("target") if isinstance(effect, dict) else None
            if isinstance(target, str) and "." in target:
                referenced.append(target.split(".", 1)[0])
        for precondition in record.get("preconditions") or []:
            check = precondition.get("check") if isinstance(precondition, dict) else None
            if isinstance(check, str):
                match = re.fullmatch(r"([A-Za-z_]\w*)\s+exists", check.strip())
                if match:
                    referenced.append(match.group(1))
        for entity in referenced:
            key = normalize(entity)
            if key in bound:
                continue
            interface = repos_by_entity.get(key)
            if interface is None:
                continue
            param = next((name for name in params
                          if normalize(name) == normalize(entity) + "id"), None)
            if param is None:
                continue
            bindings.append({
                "name": entity,
                "repository": interface,
                "method": "read_one",
                "args": [param],
            })
            bound.add(key)
            if log is not None:
                log.write(
                    f"[ok] step contracts: {holder}.{method_name} bound "
                    f"{entity} to {interface}.read_one({param})")
        # A method parameter `<entity>_id` is itself a read even when the
        # effect only names a child (`cancel_order(order_id)` changes the
        # order's products). Bind it before the contract compiler and the
        # acceptance fixture look for the parent record.
        for param in params:
            if not param.lower().endswith("_id"):
                continue
            entity = param[:-3]
            key = normalize(entity)
            if key in bound or key not in repos_by_entity:
                continue
            bindings.append({
                "name": entity,
                "repository": repos_by_entity[key],
                "method": "read_one",
                "args": [param],
            })
            bound.add(key)
            if log is not None:
                log.write(
                    f"[ok] step contracts: {holder}.{method_name} bound "
                    f"{entity} from parameter {param}")
        normalized_method = normalize(method_name or "")
        cancelling = "cancel" in normalized_method
        returning = normalized_method.startswith("return") \
            or normalized_method.startswith("returnbook")
        stock_tokens = tuple(repair_words.get("stock_target_tokens") or ())
        returned_value = repair_words.get("returned_value") or "returned"
        returned_sources = tuple(
            repair_words.get("returned_source_values") or ())
        cancelled_values = tuple(repair_words.get("cancelled_values") or ())
        invoice_token = repair_words.get("invoice_token") or "invoice"
        parent_tokens = tuple(
            repair_words.get("parent_binding_tokens") or ())
        if cancelling or returning:
            for effect in record.get("effects") or []:
                if not isinstance(effect, dict):
                    continue
                target = normalize(effect.get("target") or "")
                if restore_intent and any(token in target for token in stock_tokens) \
                        and effect.get("op") == "decrement":
                    effect["op"] = "increment"
                    if log is not None:
                        log.write(
                            f"[ok] step contracts: {holder}.{method_name} "
                            f"restores {effect.get('target')} (increment)")
                if returning and target.endswith(("status", "state")) \
                        and effect.get("op") == "set" \
                        and str(effect.get("value")).strip("'\"").lower() \
                        in returned_sources and returned_intent:
                    effect["value"] = repr(returned_value)
                    if log is not None:
                        log.write(
                            f"[ok] step contracts: {holder}.{method_name} "
                            f"sets {effect.get('target')} to {returned_value}")
        if "confirm" in normalized_method and invoice_token in text:
            has_invoice = any(
                isinstance(create, dict)
                and invoice_token in normalize(create.get("class") or "")
                for create in record.get("creates") or [])
            if not has_invoice:
                invoice = next((model for model in models or []
                                if isinstance(model, dict)
                                and invoice_token in normalize(model.get("name") or "")),
                               None)
                repo = next((item for item in repositories or []
                             if isinstance(item, dict)
                             and invoice_token in normalize(item.get("entity") or "")
                             and any(isinstance(method, dict)
                                     and normalize(method.get("name") or "") == "create"
                                     for method in item.get("methods") or [])),
                            None)
                order_binding = next(
                    (item for item in bindings
                     if isinstance(item, dict)
                     and normalize(item.get("name") or "") in parent_tokens),
                    None) or next(
                    (item for item in bindings
                     if isinstance(item, dict)
                     and isinstance(item.get("args"), list)
                     and item["args"]), None)
                if invoice and repo and order_binding:
                    fields = {}
                    for field in invoice.get("fields") or []:
                        if not isinstance(field, dict) or field.get("primary_key"):
                            continue
                        name = field.get("name")
                        kind = str(field.get("type") or "").lower()
                        if "id" in normalize(name or ""):
                            fields[name] = f"param:{order_binding['args'][0]}"
                        elif kind in ("datetime", "timestamp", "date"):
                            fields[name] = "now"
                        elif kind in ("int", "integer", "float", "double",
                                      "decimal", "money"):
                            fields[name] = "0"
                        elif not field.get("nullable"):
                            fields[name] = "''"
                    if fields:
                        record["creates"] = [{
                            "class": invoice.get("name"),
                            "call": f"{repo.get('interface_name') or repo.get('entity')}.create",
                            "fields": fields,
                        }]
                        if log is not None:
                            log.write(
                                f"[ok] step contracts: {holder}.{method_name} "
                                "creates the model named by the prompt")
        if cancelling and cancelled_intent:
            has_status = any(
                isinstance(effect, dict)
                and normalize(effect.get("target") or "").endswith(("status", "state"))
                for effect in record.get("effects") or [])
            order_binding = next(
                (item for item in bindings
                 if isinstance(item, dict)
                 and normalize(item.get("name")) in parent_tokens), None)
            if not has_status and order_binding:
                value = repr(next(
                    (candidate for candidate in cancelled_values if candidate in text),
                    cancelled_values[0] if cancelled_values else "cancelled"))
                record.setdefault("effects", []).append({
                    "target": f"{order_binding['name']}.status",
                    "op": "set",
                    "value": value,
                    "write": f"{order_binding['repository']}.update",
                })
                if log is not None:
                    log.write(
                        f"[ok] step contracts: {holder}.{method_name} "
                        f"sets {order_binding['name']}.status to {value}")
        unique = []
        seen = set()
        for effect in record.get("effects") or []:
            if not isinstance(effect, dict):
                continue
            key = (effect.get("target"), effect.get("op"),
                   effect.get("value"), effect.get("by"), effect.get("write"))
            if key in seen:
                continue
            seen.add(key)
            unique.append(effect)
        if unique:
            record["effects"] = unique
    repair_contract_write_methods(contracts, repositories, models, log)
    return contracts


def repair_adapter_mapping_fields(adapters, services, log=None):
    """Retarget per-field adapter inputs at a method's mapping parameter.

    A method such as `update_customer(customer_id, updated_data: dict)` has
    one mapping parameter. The adapter may still carry model-field names as
    its target params (`name`, `email`, ...); the CLI then passes those as
    keyword arguments and the repository rejects them. When the method has
    exactly one mapping parameter, fields whose targets are not method
    parameters belong inside that mapping.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        params = [param for param in method.get("params") or []
                  if isinstance(param, dict) and param.get("name")]
        mapping_params = [param for param in params
                          if is_mapping_type(param.get("type"))]
        if len(mapping_params) != 1:
            continue
        mapping_name = mapping_params[0].get("name")
        param_names = {normalize(param.get("name")) for param in params}
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            target = field.get("target_param")
            if not isinstance(target, str) or not target:
                continue
            if normalize(target) in param_names:
                continue
            field["target_param"] = mapping_name
            if log is not None:
                log.write(
                    f"[ok] step adapters: {adapter.get('action_name')}."
                    f"{field.get('field_name')} moved into {mapping_name}")
    return adapters


def repair_adapter_transforms(adapters, log, services=None):
    """Replace a transform whose kind contradicts the field or target type.

    A transform states how a value's representation changes; the field's name
    and the target parameter's type are the evidence of what kind of value it
    is. When they disagree — a year parsed as a date, an ISBN looked up as an
    integer id, a count converted to cents — the transform is wrong, and
    `DIRECT` is the honest replacement: copy the value unchanged. The hint sets
    and the comparison come from the checker, so the repair and
    `mismatched_transform` share one definition of "fits".
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        action = adapter.get("action_name")
        method = _resolve_adapter_method(adapter, index)
        for field_entry in adapter.get("input_fields") or []:
            if not isinstance(field_entry, dict):
                continue
            if (field_entry.get("transform") == "DIRECT"
                    and field_entry.get("lookup_entity") is not None):
                # A lookup entity is the record LOOKUP_ID resolves; DIRECT
                # copies the value unchanged and has nothing to resolve.
                field_entry["lookup_entity"] = None
                if log is not None:
                    log.write(
                        f"[ok] step adapters: {action}.{field_entry.get('field_name')} "
                        f"kept a lookup entity with DIRECT — cleared")
            replacement = _fitter_transform(field_entry, method)
            if replacement is None:
                continue
            field_name = field_entry.get("field_name")
            if log is not None:
                log.write(
                    f"[ok] step adapters: {action}.{field_name} was '{field_entry.get('transform')}' "
                    f"but its name or target type describes no such value — replaced with DIRECT"
                )
            field_entry["transform"] = replacement
            if replacement == "DIRECT":
                field_entry["lookup_entity"] = None
    return adapters


# Which transform claims a kind of value, and the hints its field name must carry.
_TRANSFORM_HINTS = (
    ("DECIMAL_TO_CENTS", checks_adapters.MONEY_FIELD_HINTS),
    ("CSV_LIST", checks_adapters.CSV_FIELD_HINTS),
    ("ISO_DATE", checks_adapters.DATE_FIELD_HINTS),
)


def _fitter_transform(field_entry, method=None):
    """`DIRECT` when the transform contradicts the field or target type."""
    transform = field_entry.get("transform")
    field_name = field_entry.get("field_name")
    if not isinstance(field_name, str):
        return None
    lowered = field_name.strip().lower()
    # `2024-01` is a month label, not an ISO date. The model routinely tags a
    # `month`/`year` flag ISO_DATE because the field name carries a date hint,
    # and the generated validator then rejects the only value the prompt
    # allows (`Invalid isoformat string: '2024-01'`).
    if transform == "ISO_DATE" and normalize(field_name) in ("month", "year"):
        return "DIRECT"
    for claimed, hints in _TRANSFORM_HINTS:
        if transform == claimed and not checks_adapters._mentions(lowered, hints):
            return "DIRECT"
    ptype = _param_type(method, field_entry.get("target_param"))
    if not ptype:
        return None
    kind = str(ptype).strip().lower()
    scalar = any(token in kind for token in (
        "int", "integer", "str", "string", "text", "float", "double",
        "decimal", "money", "date", "datetime", "timestamp", "bool",
        "boolean", "object", "any"))
    if not scalar:
        # A DTO/mapping parameter carries the sibling fields; its declared
        # class name says nothing about each field's representation. A
        # boolean count still cannot feed an object parameter.
        if transform == "BOOL_TO_ONE":
            return "DIRECT"
        return None
    if transform == "ISO_DATE" and not any(
            token in kind for token in
            ("date", "time", "str", "string", "text", "object")):
        return "DIRECT"
    if transform == "CSV_LIST" and kind in ("str", "string", "text"):
        # The target method takes one string, not a list. Splitting the CLI
        # value into a list here makes a generated body call `.split()` on a
        # list; the method itself owns the string parsing.
        return "DIRECT"
    if transform == "LOOKUP_ID" and not any(
            token in kind for token in
            ("int", "integer", "float", "decimal")):
        return "DIRECT"
    if transform == "DECIMAL_TO_CENTS" and not any(
            token in kind for token in
            ("int", "integer", "float", "decimal")):
        return "DIRECT"
    if transform == "BOOL_TO_ONE" and kind in ("bool", "boolean"):
        # A presence flag onto a boolean parameter is the value itself;
        # BOOL_TO_ONE only supplies a count for an integer threshold.
        return "DIRECT"
    if transform == "ENUM_LOOKUP" and kind in ("bool", "boolean"):
        # A boolean model field is not an enum key.  The option already carries
        # a boolean value, so copying it is the only valid transform.
        return "DIRECT"
    if transform == "BOOL_TO_ONE" and kind not in (
            "int", "integer", "float", "decimal"):
        # BOOL_TO_ONE is only the count/threshold adapter.  On a scalar bool or
        # an entity parameter it is a type mismatch, not a conversion.
        return "DIRECT"
    return None


def _param_type(method, name):
    """The declared type of a method parameter, or None."""
    if not isinstance(method, dict) or not isinstance(name, str):
        return None
    wanted = normalize(name)
    for param in method.get("params") or []:
        if (isinstance(param, dict)
                and isinstance(param.get("name"), str)
                and normalize(param["name"]) == wanted):
            return param.get("type")
    return None


# --- a required flag the requirements pass and the leaf does not declare ----

OPTION_TYPES_BY_MODEL = {
    "int": "int",
    "string": "str",
    "text": "str",
    "boolean": "bool",
    "float": "float",
    "decimal": "float",
    "datetime": "str",
    "date": "str",
}


def repair_option_types(components, models, log=None):
    """Align a CLI option's parser type with its uniquely bound model field.

    Command extraction is allowed to spell a flag without its type; the data
    model is the authority. A `--price` emitted as text made an update compare
    the string `"2"` with the seeded numeric `2.0` and match no row. Only a
    flag whose name binds exactly one model field (or several agreeing on one
    type) is touched; an ambiguous spelling stays as written.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return components
    fields = _model_fields(models)
    if not fields:
        return components
    changed = []

    def visit(node):
        for option in node.get("options") or []:
            if not isinstance(option, dict):
                continue
            flag = option_dest(option)
            if not flag:
                continue
            typed = _typed_model_field(fields, flag)
            if typed is None:
                continue
            label, option_type = typed
            if option.get("type") == option_type:
                continue
            option["type"] = option_type
            changed.append(f"--{flag} -> {option_type} ({label})")
        for child in node.get("subcommands") or []:
            visit(child)

    for command in invocation.get("commands") or []:
        if isinstance(command, dict):
            visit(command)
    if changed and log is not None:
        log.write(
            f"[ok] step components: aligned {len(changed)} option type(s) "
            f"with the data model: {', '.join(changed[:8])}"
        )
    return components


def repair_option_defaults(components, models, log=None, requirements=""):
    """Make a flag optional when the requirements or model give it a default.

    The requirements block writes ``--copies`` without brackets, but the
    prose says it defaults to one. The data model may carry that default; when
    it does not, the same sentence is the record. A split component group saw
    only its own command line and wrote the flag as required. A flag bound to
    a documented default is optional and uses it, exactly as the create
    emitter does.
    """
    if not isinstance(components, dict) or not isinstance(models, list):
        return components
    field_defaults = []
    for model in models:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            if field.get("default") is None or field.get("primary_key"):
                continue
            field_defaults.append((field["name"], field["default"]))

    def prose_default(flag):
        """`(optional, default)` the requirements sentence states for flag."""
        if not isinstance(requirements, str) or not flag:
            return False, None
        for sentence in re.split(r"(?<=[.;])\s+|\n", requirements):
            if not re.search(rf"(?<!\w){re.escape(flag)}(?!\w)", sentence):
                continue
            # Only what follows the flag can describe that flag: the member
            # sentence "membership_date defaults to today ... add --name
            # --email is sufficient" must not make --name default to today.
            tail = sentence.split(flag, 1)[1]
            optional = bool(re.search(r"\boptional\b", tail, re.I))
            match = re.search(
                r"\bdefaults?\s+to\s+([A-Za-z0-9_.-]+)", tail, re.I)
            value = match.group(1).rstrip(".,;:") if match else None
            if value is not None:
                words = {"one": "1", "two": "2", "three": "3", "zero": "0",
                         "true": "True", "false": "False"}
                value = words.get(value.lower(), value)
            if optional or value is not None:
                return True, value
        return False, None

    invocation = (components.get("facade") or {}).get("invocation") or {}
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components

    def visit(node):
        for option in node.get("options") or []:
            if not isinstance(option, dict) or not option.get("name"):
                continue
            if option.get("default") is not None:
                continue
            dest = option_dest(option)
            matches = [default for name, default in field_defaults
                       if bind_field([dest], name) is not None]
            optional, default = prose_default(option["name"])
            if len(matches) == 1:
                optional, default = True, matches[0]
            elif not optional:
                continue
            if default is None:
                continue
            option["required"] = False
            option["default"] = default
            if log is not None:
                log.write(
                    f"[ok] step components: '{option['name']}' is optional "
                    f"with default {default!r} (requirements/model default)")
        for child in node.get("subcommands") or []:
            visit(child)

    for command in commands:
        if isinstance(command, dict):
            visit(command)
    return components


def repair_flat_prose_surface(components, services, models, requirements, log=None):
    """Derive a backed CLI surface from services when prose names no command.

    A prose-only prompt (no backticked command lines) leaves the components
    splitter with action names such as ``add_customer``.  Asked for one group,
    the model tends to repeat every action as a subcommand of every group, so
    the merged surface becomes a Cartesian product no service can back.  When
    the requirements name no command lines, the service contract is the
    authority for the operations: group its methods by model noun and verb
    (``create_customer`` -> ``customer add``), and give each leaf that
    method's parameters as flags.  Explicit command lines never take this path.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not isinstance(services, list):
        return components
    if command_lines.extract_command_lines(requirements or ""):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict) or (facade.get("type") or "").lower() != "cli":
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict) or not isinstance(invocation.get("commands"), list):
        return components

    entities = [model.get("name") for model in models or []
                if isinstance(model, dict) and isinstance(model.get("name"), str)]
    if not entities:
        return components

    methods = []
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict) and isinstance(method.get("name"), str):
                methods.append(method)
    if not methods:
        return components

    type_names = {
        "int": "int", "integer": "int", "bool": "bool", "boolean": "bool",
        "float": "float", "double": "float", "decimal": "float",
        "money": "float", "str": "str", "string": "str", "text": "str",
        "datetime": "str", "date": "str", "list": "str", "dict": "str",
    }
    verbs = {
        "create": "add", "add": "add", "read_all": "list", "list": "list",
        "read_one": "get", "get": "get", "find": "find", "search": "search",
        "update": "update", "delete": "delete", "remove": "delete",
        "confirm": "confirm", "cancel": "cancel", "ship": "ship",
        "export": "export", "import": "import", "sort": "sort",
        "report": "report", "summary": "report",
        "stock": "stock", "restock": "restock",
    }

    def entity_for(name):
        flat = normalize(name)
        found = []
        for entity in entities:
            token = normalize(entity)
            index = flat.find(token)
            if index >= 0:
                found.append((index, -len(token), entity))
        return min(found)[2] if found else None

    def verb_for(name):
        tokens = [token for token in re.split(r"[^a-z0-9]+", name.lower())
                  if token]
        for token in tokens:
            if token in verbs:
                return verbs[token]
        return None

    def options_for(method, verb):
        params = [param for param in method.get("params") or []
                  if isinstance(param, dict) and param.get("name")]
        optional = verb in ("search", "find", "list", "get", "update")
        options = []
        for index, param in enumerate(params):
            raw = param["name"]
            declared = str(param.get("type") or "").strip().lower()
            required = (not optional and index == 0) or (
                not optional and verb in ("add", "delete", "confirm",
                                          "cancel", "ship", "restock",
                                          "export", "report"))
            options.append({
                "name": "--" + raw.replace("_", "-"),
                "short": None,
                "type": type_names.get(declared, "str"),
                "required": required,
                "default": None,
            })
        return options

    groups = {}
    order = []
    for method in methods:
        name = method["name"]
        entity = entity_for(name)
        verb = verb_for(name)
        if entity is None or verb is None or verb in ("find", "get"):
            # Repository `find_*`/`get_*` variants are implementation filters,
            # not necessarily distinct user commands; `search`/`list` carry
            # the prompt-facing lookup when one exists.  Keeping a `get` leaf
            # with no options made the CLI bind it to a method that requires
            # an id.
            continue
        key = normalize(entity)
        if key not in groups:
            groups[key] = {"name": entity, "options": [], "subcommands": []}
            order.append(key)
        group = groups[key]
        if any(sub.get("name") == verb for sub in group["subcommands"]):
            continue
        group["subcommands"].append({
            "name": verb,
            "options": options_for(method, verb),
        })
    repaired = [groups[key] for key in order if groups[key]["subcommands"]]
    if not repaired:
        return components
    invocation["commands"] = repaired
    if log is not None:
        log.write(
            f"[ok] step adapters: derived {len(repaired)} command group(s) "
            f"from {len(methods)} service method(s)")
    return components

def repair_supported_gui_tech(components, log=None):
    """Use a GUI backend the generator can actually emit.

    The requirements name a GUI but not a toolkit; the extractor can write
    `tkinter` or another plausible word while `generator.py` has one concrete
    backend (`pyimgui`).  An unsupported word would otherwise drop `gui.py`
    entirely, leaving the prompt's central surface missing.  Normalizing the
    declaration is a capability choice, not a domain decision: the panels,
    fields and CRUD wiring still come from the documents.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict) or (facade.get("type") or "").lower() != "gui":
        return components
    supported = {"pyimgui"}
    tech = str(facade.get("technology") or "").strip().lower()
    if tech in supported:
        return components
    facade["technology"] = "pyimgui"
    if log is not None:
        log.write(
            f"[ok] step components: GUI technology {tech or '(none)'!r} has no "
            "emitter — using the supported pyimgui backend for the same panels")
    return components


def _capability_verb(name):
    """The capability verb an action/method name states, or None."""
    normalized = normalize(name or "")
    # `update_product_stock` is an ordinary create/update action, not a
    # separate stock capability; only a capability-shaped leading verb is
    # repaired here.
    if normalized.startswith(("create", "update", "delete", "read", "list",
                              "add", "remove", "edit", "set")):
        return None
    stems = pattern_rules.capability_actions().get("stems") or {}
    for verb, values in stems.items():
        if any(stem in normalized for stem in values):
            return verb
    return None


def _capability_tokens(name):
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or ""))
    return [normalize(token)
            for token in re.split(r"[^A-Za-z0-9]+", text) if token]


def _capability_reuse_method(service, action, entity, verb):
    """An existing service method that already states this capability.

    Capability repair used to add a second method beside `confirm_order` or
    `get_monthly_report` (`orderconfirm`, `expensereportmonthly`), leaving a
    duplicate stub the surface could bind to. Reuse the method that already
    carries the verb and the most of the action's distinguishing words.
    """
    capability = pattern_rules.capability_actions()
    if not isinstance(service, dict) or verb not in (
            capability.get("reuse_verbs") or ()):
        return None
    stems = (capability.get("stems") or {}).get(verb, (verb,))
    flat_action = normalize(action)
    generic = {"get", "read", "service", "repository", "manager", "by"}
    matches = []
    for method in service.get("methods") or []:
        if not isinstance(method, dict) or not method.get("name"):
            continue
        name = method["name"]
        if normalize(name) == flat_action:
            continue
        flat = normalize(name)
        if not any(stem in flat for stem in stems):
            continue
        method_tokens = set(_capability_tokens(name))
        if entity is not None \
                and normalize(entity) not in normalize(service.get("service_name") or "") \
                and normalize(entity) not in method_tokens:
            continue
        # The action is often concatenated (`expensereportmonthly`), so ask
        # how many of the method's own words the action also contains.
        overlap = sum(1 for token in method_tokens
                      if token not in generic and token in flat_action)
        if overlap:
            matches.append((overlap, name, method))
    if not matches:
        return None
    matches.sort(key=lambda item: -item[0])
    if len(matches) > 1 and matches[1][0] == matches[0][0]:
        return None
    return matches[0][2]


def _capability_entity(name, models):
    """The longest declared entity contained in a service/action name."""
    normalized = normalize(name or "")
    found = [(len(normalize(model.get("name"))), model.get("name"))
             for model in models or []
             if isinstance(model, dict) and isinstance(model.get("name"), str)
             and normalize(model.get("name")) in normalized]
    return max(found)[1] if found else None


def _capability_service(services, name):
    wanted = normalize(name)
    for service in services or []:
        if isinstance(service, dict) and normalize(service.get("service_name")) == wanted:
            return service
    service = {"service_name": name, "methods": []}
    services.append(service)
    return service


def _capability_param_type(field_name, models, method=None):
    if isinstance(method, dict):
        for param in method.get("params") or []:
            if (isinstance(param, dict)
                    and normalize(param.get("name")) == normalize(field_name)):
                declared = str(param.get("type") or "").strip()
                if declared:
                    return declared
    for model in models or []:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if (isinstance(field, dict)
                    and normalize(field.get("name")) == normalize(field_name)):
                declared = str(field.get("type") or "").strip().lower()
                return _PORT_TYPES.get(declared, field.get("type") or "str")
    return "str"


def _add_capability_method(service, name, adapter, entity, verb, models, log):
    """Add and return one capability method, or complete the existing one."""
    fields = []
    seen = set()
    for item in adapter.get("input_fields") or []:
        if not isinstance(item, dict) or not item.get("field_name"):
            continue
        field_name = item["field_name"]
        key = normalize(field_name)
        if key in seen:
            continue
        seen.add(key)
        fields.append({
            "name": field_name,
            "type": _capability_param_type(field_name, models),
        })
    for method in service.get("methods") or []:
        if isinstance(method, dict) and normalize(method.get("name")) == normalize(name):
            params = method.setdefault("params", [])
            taken = {normalize(param.get("name")) for param in params
                     if isinstance(param, dict)}
            for field in fields:
                if normalize(field["name"]) not in taken:
                    params.append(field)
            return method
    if verb == "search":
        returns = (f"list[{entity}]" if entity else "list")
    elif verb == "import":
        returns = "int"
    else:
        returns = "None"
    method = {
        "name": name,
        "description": f"{name.replace('_', ' ').capitalize()}.",
        "params": fields,
        "return_type": returns,
        "raises": [],
        "provenance": "capability_adapter",
        "review_required": True,
    }
    service.setdefault("methods", []).append(method)
    if log is not None:
        log.write(
            f"[ok] step adapters: added capability method "
            f"{service.get('service_name')}.{name} ({verb})"
        )
    return method


def _expose_prose_sort_action(components, services, adapters, models,
                              requirements, log=None, persistence_ports=None):
    """Expose `sorted by a, b or c` as a mechanical sort command."""
    text = requirements or ""
    match = re.search(r"sorted\s+by\s+(.+?)(?:[.;]|\s+in\s+)",
                      text, re.IGNORECASE)
    if match is None:
        return
    wanted = [normalize(item) for item in
              re.split(r"\s*(?:,|\bor\b|\band\b)\s*", match.group(1))
              if normalize(item)]
    if not wanted:
        return
    model = next((item for item in models or []
                  if isinstance(item, dict) and item.get("name")
                  and all(any(normalize(field.get("name")) == name
                              for field in item.get("fields") or []
                              if isinstance(field, dict))
                          for name in wanted)), None)
    if model is None:
        return
    entity = model["name"]
    facade = (components or {}).get("facade") if isinstance(components, dict) else None
    invocation = (facade or {}).get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return
    group = _prose_file_group(commands, models, text)
    if group is None:
        return
    if any(isinstance(sub, dict) and normalize(sub.get("name")) == "sort"
           for sub in group.get("subcommands") or []):
        return
    holder = next((service for service in services or []
                   if isinstance(service, dict)
                   and normalize(service.get("service_name") or "").endswith("repository")
                   and normalize(entity) in normalize(service.get("service_name") or "")),
                  None)
    if holder is None:
        return
    action = f"sort_{entity.lower()}s"
    method = {
        "name": action,
        "description": f"Lists {entity} records sorted by one declared field.",
        "params": [{"name": "sort_by", "type": "str"},
                   {"name": "direction", "type": "str"}],
        "return_type": f"list[{entity}]",
        "raises": [],
        "provenance": "capability_adapter",
        "review_required": True,
    }
    holder.setdefault("methods", []).append(method)
    port_root = persistence_ports if isinstance(persistence_ports, dict) else {}
    if isinstance(port_root.get("persistence_ports"), dict):
        port_root = port_root["persistence_ports"]
    ports = port_root.get("repositories")
    port = next((item for item in ports or []
                 if isinstance(item, dict)
                 and normalize(item.get("entity") or "") == normalize(entity)), None)
    if port is not None:
        port.setdefault("methods", []).append(dict(method))
    adapter = {
        "action_name": action,
        "target_service": holder.get("service_name"),
        "target_method": action,
        "provenance": "capability_adapter",
        "review_required": True,
        "input_fields": [
            {"field_name": "sort_by", "target_param": "sort_by",
             "transform": "DIRECT", "lookup_entity": None, "required": True},
            {"field_name": "direction", "target_param": "direction",
             "transform": "DIRECT", "lookup_entity": None, "required": False},
        ],
    }
    adapters.append(adapter)
    group.setdefault("subcommands", []).append({
        "name": "sort",
        "options": [
            {"name": "--sort-by", "short": None, "type": "str",
             "required": True, "default": None},
            {"name": "--direction", "short": None, "type": "str",
             "required": False, "default": None},
        ],
    })
    if log is not None:
        log.write(f"[ok] step adapters: exposed prose sort as "
                  f"{group.get('name')} sort")


def _prose_file_group(commands, models, text):
    group = next((command for command in commands
                  if isinstance(command, dict)
                  and _capability_entity(command.get("name"), models)), None)
    if group is None:
        group = next((command for command in commands
                      if isinstance(command, dict)
                      and normalize(command.get("name")) in normalize(text)), None)
    return group


def _prose_model(noun, models):
    """The model a prose noun names, or None when it is not unique."""
    wanted = normalize(noun)
    if not wanted:
        return None
    singular = wanted[:-1] if wanted.endswith("s") and not wanted.endswith("ss") else wanted
    exact = []
    fuzzy = []
    for model in models or []:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        name = normalize(model["name"])
        if name in (wanted, singular):
            exact.append(model)
        elif name.startswith(wanted) or name.startswith(singular) \
                or wanted.startswith(name) or singular.startswith(name):
            fuzzy.append(model)
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    return fuzzy[0] if len(fuzzy) == 1 else None


def _prose_repository(services, model):
    wanted = normalize(model.get("name")) + "repository"
    for service in services or []:
        if not isinstance(service, dict):
            continue
        if normalize(service.get("service_name")) == wanted:
            return service
    return None


def _declared_method_names(services):
    """Every method name already declared by any service or repository."""
    return {
        normalize(method.get("name"))
        for service in services or [] if isinstance(service, dict)
        for method in service.get("methods") or [] if isinstance(method, dict)
        and method.get("name")
    }


def _prose_field(model, noun):
    wanted = normalize(noun)
    if not wanted:
        return None
    for field in model.get("fields") or []:
        if not isinstance(field, dict) or not field.get("name"):
            continue
        name = normalize(field["name"])
        if (name == wanted or name.startswith(wanted)
                or wanted.startswith(name) or wanted in name):
            return field
    return None


def _prose_type(field):
    declared = str((field or {}).get("type") or "").strip().lower()
    return _PORT_TYPES.get(declared, declared or "str")





def _snake(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", str(name or "")).lower()


def _service_error_names(description, entity, errors):
    """Application errors the prose description actually names."""
    text = normalize(description)
    names = []
    for error in errors or []:
        if not isinstance(error, dict) or not error.get("name"):
            continue
        name = error["name"]
        key = normalize(name)
        for suffix in ("exception", "error"):
            if key.endswith(suffix):
                key = key[:-len(suffix)]
        spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
        tokens = [normalize(token) for token in
                  re.findall(r"[A-Za-z0-9]+", spaced)
                  if normalize(token) not in
                  ("not", "found", "already", "exists", "error", "exception")]
        if not tokens:
            continue
        if any(token in text for token in tokens):
            # A create does not raise not-found for the entity it creates.
            entity_name = (entity.get("name")
                           if isinstance(entity, dict) else entity)
            if entity_name and normalize(entity_name) in key \
                    and "notfound" in normalize(name) \
                    and any(token in text for token in ("add", "create", "insert")):
                continue
            names.append(name)
    return names


def _service_method_params(signature, model):
    """Parameters from a prose signature, or the model's writable fields."""
    params = []
    if signature:
        depth = 0
        part = []
        parts = []
        for character in signature:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
            if character == "," and depth == 0:
                parts.append("".join(part))
                part = []
            else:
                part.append(character)
        if part:
            parts.append("".join(part))
        for raw in parts:
            raw = raw.strip()
            if not raw:
                continue
            name = re.match(r"([A-Za-z_]\w*)", raw)
            if not name:
                continue
            declared = re.search(r"\(\s*(?:Optional\[)?\s*([A-Za-z_.]+)",
                                 raw)
            ptype = declared.group(1) if declared else "str"
            params.append({"name": name.group(1), "type": ptype})
        return params
    if model is not None:
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            if field.get("primary_key"):
                continue
            declared = str(field.get("type") or "").strip().lower()
            params.append({
                "name": field["name"],
                "type": _PORT_TYPES.get(declared, declared or "str"),
            })
    return params


def repair_planned_service_actions(services, models, responsibilities,
                                   capability_services, requirements="",
                                   log=None):
    """Add missing planned business actions stated by responsibilities/prose.

    A model can choose the right planned service (`EventRegistrationService`,
    `ProductStockService`) but emit unrelated state methods and omit the
    action the prompt actually asks for.  Responsibility text or a requirements
    modal phrase names the verb and object; when both map to a model owned by
    that service, add the missing method so adapter derivation and readiness
    judge the real service boundary.
    """
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    by_service = {
        normalize(service.get("service_name") or ""): service
        for service in services
        if isinstance(service, dict) and service.get("service_name")
    }
    capability_to_service = {}
    planned_services = []
    planned = capability_services.get("services") if isinstance(
        capability_services, dict) else None
    for service in planned or ():
        if not isinstance(service, dict) or not service.get("service_name"):
            continue
        owner = {
            "service_name": service["service_name"],
            "root_entities": service.get("root_entities") or [],
        }
        planned_services.append(owner)
        for capability in service.get("capabilities") or ():
            capability_to_service[str(capability).strip()] = owner
    model_by_name = {
        normalize(model.get("name") or ""): model
        for model in models
        if isinstance(model, dict) and model.get("name")
    }
    added = []

    def ensure_action(text, owner, verb, preposition, model):
        service = by_service.get(normalize(owner["service_name"]))
        if service is None or model is None:
            return
        entity = model.get("name")
        if normalize(entity) not in {
                normalize(root) for root in owner["root_entities"]}:
            return
        method_name = (f"{verb}_for_{normalize(entity)}"
                       if preposition else
                       f"{verb}_{normalize(entity)}")
        existing = {
            normalize(method.get("name") or "")
            for method in service.get("methods") or ()
            if isinstance(method, dict)
        }
        if normalize(method_name) in existing:
            return
        sibling = next((
            model_by_name[normalize(root)]
            for root in owner["root_entities"]
            if normalize(root) != normalize(entity)
            and normalize(root) in model_by_name
        ), None)
        params = []
        if sibling is not None:
            for field in sibling.get("fields") or ():
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                if field.get("primary_key"):
                    continue
                params.append({
                    "name": field["name"],
                    "type": _PORT_TYPES.get(
                        str(field.get("type") or "").strip().lower(),
                        field.get("type") or "str"),
                })
        else:
            for field in model.get("fields") or ():
                if not isinstance(field, dict) or not field.get("name"):
                    continue
                if field.get("primary_key"):
                    params.append({
                        "name": f"{normalize(entity)}_id",
                        "type": _PORT_TYPES.get(
                            str(field.get("type") or "").strip().lower(),
                            field.get("type") or "int"),
                    })
                    break
        service.setdefault("methods", []).append({
            "name": method_name,
            "description": text,
            "params": params,
            "return_type": (f"models.{sibling.get('name')}"
                            if sibling is not None else "None"),
            "raises": [],
            "provenance": "prose_action",
            "review_required": True,
        })
        added.append(f"{service.get('service_name')}.{method_name}")

    modal_action = re.compile(
        r"\b(?:should be able to|be able to|able to|can|could|should|must)"
        r"\s+([a-z][a-z_]*)\s+(?:(for)\s+)?([a-z][a-z_]*)\b",
        re.IGNORECASE)

    def parse_actions(text):
        for match in modal_action.finditer(text):
            verb = match.group(1).lower()
            preposition = (match.group(2) or "").lower()
            object_word = match.group(3).lower()
            candidates = [normalize(object_word)]
            if object_word.endswith("s"):
                candidates.append(normalize(object_word[:-1]))
            model = next((model_by_name[name] for name in candidates
                          if name in model_by_name), None)
            if model is not None:
                yield verb, preposition, model

    for responsibility in responsibilities or ():
        if not isinstance(responsibility, dict):
            continue
        if str(responsibility.get("kind") or "") in (
                "validation", "error_handling", "unknown"):
            continue
        owner = capability_to_service.get(
            str(responsibility.get("capability") or "").strip())
        if not owner:
            continue
        text = str(responsibility.get("responsibility") or "")
        for verb, preposition, model in parse_actions(text):
            ensure_action(text, owner, verb, preposition, model)
    for sentence in re.split(r"(?<=[.;])\s+|\n+", requirements or ""):
        for verb, preposition, model in parse_actions(sentence):
            entity = normalize(model.get("name") or "")
            owners = [owner for owner in planned_services
                      if entity in {
                          normalize(root) for root in owner["root_entities"]}]
            if len(owners) == 1:
                ensure_action(sentence.strip(), owners[0], verb,
                              preposition, model)
    if added and log is not None:
        log.write(
            "[ok] step contracts: added planned prose action method(s): "
            + ", ".join(added[:8]))
    return services


def repair_named_service_methods(services, models, errors, requirements,
                                 log=None):
    """Add the service methods the prompt lists explicitly.

    The extraction can omit a method that the prompt names in its
    `**XService** — business logic:` list (`add_expense`).  The list entry and
    the entity model are the evidence: the signature comes from the parentheses
    when present, otherwise from the entity's writable fields; the return and
    declared application errors come from the prose.
    """
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    by_name = {normalize(service.get("service_name")): service
               for service in services
               if isinstance(service, dict) and service.get("service_name")}
    current = None
    added = []
    for line in (requirements or "").splitlines():
        header = re.search(r"\*\*([A-Za-z0-9_]+Service)\*\*", line)
        if header:
            current = header.group(1)
            continue
        match = re.match(
            r"\s*[-*]\s+([A-Za-z_][A-Za-z0-9_]*)(.*?):\s*(.+)$", line)
        if not match:
            continue
        name, tail, description = match.group(1), match.group(2).strip(), match.group(3).strip()
        if not current:
            continue
        # A business-logic list entry names the method and, optionally, its
        # signature.  A prose bullet such as `- Every day a loan is overdue:
        # ...` is not a method: without this guard the identifier before the
        # colon (`Every`) became a zero-argument service method.  Accept only
        # an empty tail or a parenthesised signature.
        if tail and not (tail.startswith("(") and tail.endswith(")")):
            continue
        if name.lower() in {"every", "each", "when", "while", "if", "all",
                            "the", "this", "these", "those"}:
            continue
        service = by_name.get(normalize(current))
        if service is None:
            continue
        signature = ""
        if tail.startswith("(") and tail.endswith(")"):
            signature = tail[1:-1]
        verb = name.split("_", 1)[0]
        entity_noun = name.split("_", 1)[1] if "_" in name else current[:-7]
        entity = _prose_model(entity_noun, models)
        existing = next(
            (method for method in service.get("methods") or []
             if isinstance(method, dict)
             and normalize(method.get("name")) == normalize(name)),
            None)
        if existing is not None:
            if existing.get("provenance") == "prose_service_method":
                existing["raises"] = sorted(
                    _service_error_names(description, entity, errors))
                existing["description"] = description
            continue
        param_names = _service_method_params(signature, entity) \
            if verb in ("add", "create", "new") or signature else []
        if verb == "update" and entity is not None:
            # `update_product(id, data)` names a DTO in prose, but the
            # repository update is field-addressed. Expose those fields so the
            # wrapper can forward them instead of passing an opaque `data`.
            param_names = [
                {"name": field["name"],
                 "type": _PORT_TYPES.get(
                     str(field.get("type") or "").strip().lower(),
                     field.get("type") or "str"),
                 "status": _field_status(field)}
                for field in entity.get("fields") or []
                if isinstance(field, dict) and field.get("name")
            ]
        returns = "None"
        if entity is not None:
            if verb in ("add", "create", "new", "get", "read") \
                    and not name.startswith(("list", "find", "search")):
                returns = f"models.{entity['name']}"
            elif name.startswith(("list", "find", "search")) or noun_plural(name):
                returns = f"list[{entity['name']}]"
        service.setdefault("methods", []).append({
            "name": name,
            "description": description,
            "params": param_names,
            "return_type": returns,
            "raises": _service_error_names(description, entity, errors),
            "provenance": "prose_service_method",
            "review_required": True,
        })
        added.append(f"{service.get('service_name')}.{name}")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added {len(added)} prompt-named service "
            f"method(s): {', '.join(added[:8])}")
    return services


def noun_plural(name):
    return name.endswith("s") or name.startswith(("list", "find", "search"))


def repair_join_models(models, requirements, log=None):
    """Give a many-to-many join model a surrogate key and both FKs.

    `PostTag` was deduced as `post_id` primary key + `tag_id` FK, which makes a
    post hold one tag.  When the prompt says "multiple", the join is
    many-to-many: the old key becomes an FK, both sides point at their entity,
    and a surrogate `<join>_id` keys the row.
    """
    if not isinstance(models, list):
        return models
    text = requirements or ""
    if not re.search(r"\b(?:multiple|many)\b", text, re.IGNORECASE):
        return models
    by_name = {normalize(model.get("name")): model for model in models
               if isinstance(model, dict) and model.get("name")}
    changed = []
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        name = normalize(model["name"])
        ends = [(part, name[len(part):]) for part in by_name
                if part != name and name.startswith(part)
                and name[len(part):] in by_name]
        if len(ends) != 1:
            continue
        left_key, right_key = ends[0]
        left, right = by_name[left_key], by_name[right_key]
        fields = [field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        by_field = {normalize(field["name"]): field for field in fields}
        left_field = by_field.get(normalize(_snake(left["name"]) + "_id"))
        right_field = by_field.get(normalize(_snake(right["name"]) + "_id"))
        if left_field is None or right_field is None:
            continue
        primary = next((field for field in fields if field.get("primary_key")),
                       None)
        if primary is None or primary not in (left_field, right_field):
            continue
        surrogate = _snake(model["name"]) + "_id"
        if normalize(surrogate) in by_field:
            continue
        old_primary = primary
        old_primary["primary_key"] = False
        old_primary["unique"] = False
        old_primary["status"] = "deduced"
        old_primary["unique_status"] = "rejected"
        target = left if old_primary is left_field else right
        target_pk = next((field.get("name") for field in target.get("fields") or []
                          if isinstance(field, dict)
                          and field.get("primary_key")), None)
        if target_pk:
            old_primary["foreign_key"] = {
                "target_entity": target["name"],
                "target_field": target_pk,
                "relationship": "many_to_one",
            }
        other = right if old_primary is left_field else left
        other_pk = next((field.get("name") for field in other.get("fields") or []
                         if isinstance(field, dict)
                         and field.get("primary_key")), None)
        other_field = right_field if old_primary is left_field else left_field
        if other_pk and not other_field.get("foreign_key"):
            other_field["foreign_key"] = {
                "target_entity": other["name"],
                "target_field": other_pk,
                "relationship": "many_to_one",
            }
        model["fields"] = [{
            "name": surrogate,
            "type": "int",
            "primary_key": True,
            "nullable": False,
            "unique": True,
            "foreign_key": None,
            "status": "deduced",
            "unique_status": "explicit",
        }] + fields
        changed.append(model["name"])
    if changed and log is not None:
        log.write(
            f"[ok] step data_models: many-to-many join key added to "
            f"{', '.join(changed)}")
    return models


def repair_entity_mapping_keys(ports, models, log=None):
    """Re-derive mapping primary keys after a model key repair."""
    if not isinstance(ports, dict) or not isinstance(models, list):
        return ports
    records = ports.get("entity_mappings")
    if not isinstance(records, list):
        return ports
    from kernel.extraction import mappings as mapping_module
    entities = [item.get("entity") for item in records
                if isinstance(item, dict) and item.get("entity")]
    regenerated = {
        item["entity"]: item
        for item in mapping_module.entity_mappings(models, entities)}
    changed = []
    for item in records:
        if not isinstance(item, dict) or not item.get("entity"):
            continue
        new = regenerated.get(item["entity"])
        if new is None:
            continue
        if item.get("primary_key") != new.get("primary_key"):
            changed.append(
                f"{item['entity']}: {item.get('primary_key')} -> "
                f"{new.get('primary_key')}")
            item.update(new)
    if changed and log is not None:
        log.write(
            f"[ok] step persistence: mapping key repaired for "
            f"{', '.join(changed[:6])}")
    return ports


def repair_join_create_params(services, models, log=None):
    """A join repository's create must accept both foreign keys."""
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    models_by_name = {normalize(model.get("name")): model for model in models
                      if isinstance(model, dict) and model.get("name")}
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fields = [field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        fks = [field for field in fields
               if isinstance(field.get("foreign_key"), dict)]
        if len(fks) < 2:
            continue
        repository = _prose_repository(services, model)
        if repository is None:
            continue
        for method in repository.get("methods") or []:
            if not isinstance(method, dict) or normalize(method.get("name")) != "create":
                continue
            params = method.setdefault("params", [])
            names = {normalize(param.get("name")) for param in params
                     if isinstance(param, dict)}
            for field in fks:
                if normalize(field["name"]) not in names:
                    params.append({"name": field["name"], "type": "int"})
                    names.add(normalize(field["name"]))
                    if log is not None:
                        log.write(
                            f"[ok] step contracts: {repository.get('service_name')}"
                            f".create accepts join key {field['name']}")
    return services


def repair_join_method_keys(services, models, log=None):
    """Point standard join CRUD keys at the surrogate primary key."""
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    key_methods = {"readone", "readbyid", "getbyid", "update", "delete"}
    changed = []
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        fields = [field for field in model.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        primary = next((field for field in fields if field.get("primary_key")),
                       None)
        fks = [field for field in fields
               if isinstance(field.get("foreign_key"), dict)]
        if primary is None or len(fks) < 2:
            continue
        if normalize(primary["name"]) in {normalize(f["name"]) for f in fks}:
            continue
        repository = _prose_repository(services, model)
        if repository is None:
            continue
        fk_names = {normalize(field["name"]) for field in fks}
        for method in repository.get("methods") or []:
            if not isinstance(method, dict):
                continue
            if normalize(method.get("name") or "") not in key_methods:
                continue
            params = method.get("params")
            if not params or not isinstance(params[0], dict):
                continue
            if normalize(params[0].get("name") or "") in fk_names:
                old = params[0]["name"]
                params[0]["name"] = primary["name"]
                changed.append(
                    f"{repository.get('service_name')}.{method.get('name')}"
                    f"({old}->{primary['name']})")
    if changed and log is not None:
        log.write(
            f"[ok] step contracts: join CRUD key updated: "
            f"{', '.join(changed[:6])}")
    return services


def repair_join_associations(services, models, requirements, log=None):
    """Add `associate_<a>_with_<b>` for a prose many-to-many link."""
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    text = requirements or ""
    pairs = []
    for match in re.finditer(
            r"\b([A-Za-z]+)\s+can\s+be\s+associated\s+with\s+multiple\s+"
            r"([A-Za-z]+)", text, re.IGNORECASE):
        pairs.append((match.group(1), match.group(2)))
    added = []
    for left_noun, right_noun in pairs:
        left = _prose_model(left_noun, models)
        right = _prose_model(right_noun, models)
        if left is None or right is None:
            continue
        join = next(
            (model for model in models
             if isinstance(model, dict) and model.get("name")
             and normalize(model["name"]) in
             {normalize(left["name"] + right["name"]),
              normalize(right["name"] + left["name"])}), None)
        if join is None:
            continue
        repository = _prose_repository(services, join)
        if repository is None:
            continue
        action = (f"associate_{_snake(left['name'])}_with_"
                  f"{_snake(right['name'])}")
        names = {normalize(method.get("name"))
                 for method in repository.get("methods") or []
                 if isinstance(method, dict)}
        if normalize(action) in names:
            continue
        right_pk = next((field.get("name") for field in right.get("fields") or []
                         if isinstance(field, dict)
                         and field.get("primary_key")), "id")
        left_pk = next((field.get("name") for field in left.get("fields") or []
                        if isinstance(field, dict)
                        and field.get("primary_key")), "id")
        repository.setdefault("methods", []).append({
            "name": action,
            "description": (f"Associates a {left['name']} with a "
                            f"{right['name']}."),
            "params": [{"name": right_pk, "type": "int"},
                       {"name": left_pk, "type": "int"}],
            "return_type": "None",
            "raises": [],
            "provenance": "prose_association",
            "review_required": True,
        })
        added.append(f"{repository.get('service_name')}.{action}")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added {len(added)} prose association(s): "
            f"{', '.join(added[:6])}")
    return services


def _prose_state_service(services, model, actions):
    """The one domain service that already owns this entity's state actions."""
    entity = normalize(model.get("name"))
    expected = {
        normalize(f"{verb}_"
                  + re.sub(r"(?<!^)(?=[A-Z])", "_", model.get("name", "")).lower())
        for verb in actions
    }
    candidates = []
    for service in services or []:
        if not isinstance(service, dict):
            continue
        name = normalize(service.get("service_name"))
        if not name.endswith("service"):
            continue
        methods = {
            normalize(method.get("name"))
            for method in service.get("methods") or []
            if isinstance(method, dict) and method.get("name")
        }
        if methods & expected:
            candidates.append(service)
    return candidates[0] if len(candidates) == 1 else None


def repair_state_action_repository_methods(services, models, log=None):
    """Give a service state action its repository twin when the model omitted it.

    `OrderService.cancel_order(order_id)` is callable directly by the semantic
    suite, but the scenario also calls `OrderRepository.cancel_order`. If the
    repository contract omitted the twin, add the same signature; the service
    delegate and repository state body already know how to implement it.
    """
    if not isinstance(services, list):
        return services
    entity_names = [model.get("name") for model in models or []
                    if isinstance(model, dict) and model.get("name")]
    added = []
    state_verbs = ("cancel", "confirm", "ship", "return", "restore",
                   "complete", "activate", "deactivate")
    for service in services:
        if not isinstance(service, dict):
            continue
        holder = normalize(service.get("service_name") or "")
        if not holder.endswith("service"):
            continue
        entity = next((name for name in entity_names
                       if normalize(name) and normalize(name) in holder), None)
        if entity is None:
            continue
        repository = _prose_repository(services, {"name": entity})
        if repository is None:
            continue
        existing = {normalize(method.get("name"))
                    for method in repository.get("methods") or []
                    if isinstance(method, dict)}
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            normalized = normalize(method["name"])
            if not any(normalized.startswith(verb) for verb in state_verbs):
                continue
            if normalized in existing:
                continue
            clone = {
                "name": method["name"],
                "description": method.get("description") or (
                    f"{method['name'].replace('_', ' ').capitalize()}."),
                "params": list(method.get("params") or []),
                "return_type": method.get("return_type") or "None",
                "raises": [],
                "provenance": "state_service_twin",
                "review_required": True,
            }
            repository.setdefault("methods", []).append(clone)
            existing.add(normalized)
            added.append(f"{repository.get('service_name')}.{method['name']}")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added {len(added)} state repository "
            f"twin(s): {', '.join(added[:8])}")
    return services


def repair_prose_state_actions(services, models, requirements, log=None,
                               adapters=None):
    """Add the state verb a prompt states (`complete tasks`, `confirm order`).

    `adapters`, when supplied, is the surface that actually exists.  A prose
    verb with no adapter is not a callable action yet; adding a method for it
    only creates dead code that the verifier can bind by accident.  The
    declared-method check already prevents a second implementation when a
    domain service owns the transition.
    """
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    text = requirements or ""
    sentences = re.split(r"(?<=[.;])\s+", text)
    adapter_text = ""
    if adapters is not None:
        adapter_text = " ".join(
            normalize(adapter.get("action_name") or "")
            + " " + normalize(adapter.get("target_method") or "")
            for adapter in adapters if isinstance(adapter, dict))
    added = []
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        entity = model["name"]
        entity_key = normalize(entity)
        fields = {normalize(item.get("name")): item
                  for item in model.get("fields") or []
                  if isinstance(item, dict) and item.get("name")}
        repository = _prose_repository(services, model)
        if repository is None:
            continue
        primary = next((item.get("name") for item in model.get("fields") or []
                        if isinstance(item, dict) and item.get("primary_key")),
                       None)
        if primary is None:
            continue
        action_spec = pattern_rules.prose_state_actions()
        actions = action_spec.get("actions") or {}
        forms_by_verb = action_spec.get("forms") or {}
        always = set(action_spec.get("always_without_adapter") or ())
        member_entities = tuple(action_spec.get("member_entities") or ())
        state_service = _prose_state_service(services, model, actions)
        declared = _declared_method_names(services)
        for verb, mapping in actions.items():
            forms = forms_by_verb.get(verb) or rf"\b{verb}(?:s|ed|ing)?\b"
            sentence_match = any(
                re.search(forms, sentence, re.IGNORECASE)
                and (entity_key in normalize(sentence)
                     or entity_key.rstrip("s") in normalize(sentence))
                for sentence in sentences)
            if not sentence_match and verb in (
                    "return", "cancel", "confirm", "ship") \
                    and entity_key in normalize(text):
                # A lifecycle sentence often omits the noun it refers to
                # (`When it is returned...`); the prompt still names the
                # entity and the verb in the same requirement block.
                sentence_match = any(
                    re.search(forms, sentence, re.IGNORECASE)
                    for sentence in sentences)
            if not sentence_match:
                continue
            field = next((name for name in mapping if name in fields), None)
            if field is None:
                continue
            # Cancellation is often named as a noun in prose, without a CLI
            # adapter yet; the repository transition is still required (the
            # acceptance scenario calls it directly). Other prose verbs keep
            # the surface guard so dead capabilities are not invented.
            if (adapters is not None and normalize(verb) not in adapter_text
                    and verb not in always):
                continue
            method_name = (f"{verb}_"
                           f"{re.sub(r'(?<!^)(?=[A-Z])', '_', entity).lower()}")
            params = [{"name": primary, "type": "int"}]
            if verb in ("borrow", "loan"):
                member = next(
                    (item for item in models
                     if normalize(item.get("name")) in member_entities), None)
                if member is not None:
                    member_pk = next(
                        (item.get("name") for item in member.get("fields") or []
                         if isinstance(item, dict) and item.get("primary_key")),
                        None)
                    if member_pk:
                        params.append({"name": member_pk, "type": "int"})
            method_key = normalize(method_name)
            method = {
                "name": method_name,
                "description": f"{verb.capitalize()}s a {entity}.",
                "params": params,
                "return_type": "None",
                "raises": [],
                "provenance": "prose_state_action",
                "review_required": True,
            }
            if method_key not in declared:
                repository.setdefault("methods", []).append(dict(method))
                declared.add(method_key)
                added.append(f"{repository.get('service_name')}.{method_name}")
            if state_service is not None:
                service_methods = {
                    normalize(item.get("name"))
                    for item in state_service.get("methods") or []
                    if isinstance(item, dict) and item.get("name")
                }
                if method_key not in service_methods:
                    state_service.setdefault("methods", []).append(
                        dict(method))
                    service_methods.add(method_key)
                    added.append(
                        f"{state_service.get('service_name')}.{method_name}")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added {len(added)} prose state action(s): "
            f"{', '.join(added[:8])}")
    return services


def repair_crud_requirements(components, models, requirements, log=None):
    """Ensure every entity named by "CRUD operations for ..." gets all five.

    Step D can record only the operations it saw (`create/read` for a sales
    record) while the prompt explicitly asks for CRUD.  The sentence is the
    authority: add the missing operations, and the existing repository
    completion emits their methods.
    """
    if not isinstance(components, dict) or not isinstance(models, list):
        return components
    text = requirements or ""
    wanted = []
    for match in re.finditer(r"\bCRUD operations?\s+for\s+([^.;\n]+)",
                             text, re.IGNORECASE):
        for raw in re.split(r",|\band\b", match.group(1)):
            model = _prose_model(raw.strip(), models)
            if model is not None and model not in wanted:
                wanted.append(model)
    crud = components.get("crud_services")
    if not isinstance(crud, list):
        crud = []
        components["crud_services"] = crud
    by_entity = {normalize(item.get("entity")): item for item in crud
                 if isinstance(item, dict) and item.get("entity")}
    added = []
    for model in wanted:
        item = by_entity.get(normalize(model.get("name")))
        if item is None:
            item = {"entity": model["name"], "operations": []}
            crud.append(item)
            by_entity[normalize(model["name"])] = item
        operations = item.setdefault("operations", [])
        for operation in ("create", "read_one", "read_all", "update", "delete"):
            if operation not in operations:
                operations.append(operation)
                added.append(f"{model['name']}.{operation}")

    # A command line can name an entity the CRUD sentence did not: library's
    # `library author add` proves Author is a stored entity even though the
    # model emitted no Author CRUD entry.  The command's own noun is the
    # evidence; only an exact model name is accepted.
    from kernel.extraction import command_lines
    spans = command_lines.extract_command_lines(text)
    model_names = {
        normalize(model.get("name")): model.get("name")
        for model in models or []
        if isinstance(model, dict) and model.get("name")
    }
    verb_operations = {
        "add": "create", "create": "create", "register": "create",
        "new": "create", "list": "read_all", "read": "read_all",
        "show": "read_all", "update": "update", "edit": "update",
        "delete": "delete", "remove": "delete",
    }

    def ensure(entity, operation):
        item = by_entity.get(normalize(entity))
        if item is None:
            item = {"entity": entity, "operations": []}
            crud.append(item)
            by_entity[normalize(entity)] = item
        operations = item.setdefault("operations", [])
        for op in (operation, "read_one"):
            if op and op not in operations:
                operations.append(op)
                added.append(f"{entity}.{op}")

    for command, sub, _flags in command_lines.attribute_lines(
            spans, list(model_names.values())):
        entity = model_names.get(normalize(command))
        if entity is None:
            continue
        verb = (sub or "").split()[-1].lower() if sub else ""
        ensure(entity, verb_operations.get(verb))

    # A prose prompt can expose an entity through the surface without a
    # backticked command line (`Product add` in prompt_39).  The model entity
    # and the emitted command prove persistence; without a CRUD entry the
    # repository is never generated and the service body is a stub.
    persistence = components.get("persistence")
    if isinstance(persistence, dict) and persistence.get("required"):
        facade = components.get("facade")
        invocation = facade.get("invocation") if isinstance(facade, dict) else None
        for command in (invocation or {}).get("commands") or []:
            if not isinstance(command, dict) or not command.get("name"):
                continue
            entity = model_names.get(normalize(command["name"]))
            if entity is None:
                continue
            operations = [verb_operations.get(
                str(sub.get("name") or "").split()[-1].lower())
                for sub in command.get("subcommands") or []
                if isinstance(sub, dict) and sub.get("name")]
            operations = [op for op in operations if op]
            if not operations:
                continue
            for operation in operations:
                ensure(entity, operation)
    # A prose stock movement needs the entity's update method even when the
    # CRUD sentence never names it: `place_order` decrements each product.
    if re.search(r"\bstock\b[^.]*\b(?:decreas|reduc|increas|restor|deduct)",
                 text, re.IGNORECASE) or re.search(
                     r"\b(?:decreas|reduc|increas|restor|deduct)[^.]*\bstock\b",
                     text, re.IGNORECASE):
        for model in models:
            if not isinstance(model, dict) or not model.get("name"):
                continue
            if any(isinstance(field, dict)
                   and "stock" in normalize(field.get("name") or "")
                   for field in model.get("fields") or []):
                ensure(model["name"], "update")
    if added and log is not None:
        log.write(
            f"[ok] step components: CRUD prose added "
            f"{len(added)} operation(s): {', '.join(added[:8])}")
    return components


def repair_service_entities(components, models, services, log=None):
    """Add a persisted entity a service clearly acts on.

    `BookService.get_available_books` names Book in its return type, but the
    surface may expose only Loan/Member; without a Book CRUD entry no
    BookRepository exists and the service body is a stub.  A model referenced
    by a service signature is a stored entity when persistence is required.
    """
    if not isinstance(components, dict) or not isinstance(models, list):
        return components
    persistence = components.get("persistence")
    if not isinstance(persistence, dict) or not persistence.get("required"):
        return components
    if not isinstance(services, list):
        return components
    referenced = set()
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            text = normalize(str(method.get("return_type") or ""))
            for model in models:
                if isinstance(model, dict) and model.get("name") \
                        and normalize(model["name"]) in text:
                    referenced.add(normalize(model["name"]))
            for param in method.get("params") or []:
                if not isinstance(param, dict):
                    continue
                kind = normalize(str(param.get("type") or ""))
                stem = normalize(str(param.get("name") or ""))
                if stem.endswith("id"):
                    stem = stem[:-2]
                for model in models:
                    if not isinstance(model, dict) or not model.get("name"):
                        continue
                    name = normalize(model["name"])
                    if name in kind or name == stem:
                        referenced.add(name)
    if not referenced:
        return components
    crud = components.get("crud_services")
    if not isinstance(crud, list):
        crud = []
        components["crud_services"] = crud
    known = {normalize(item.get("entity")) for item in crud
             if isinstance(item, dict) and item.get("entity")}
    added = []
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        key = normalize(model["name"])
        if key not in referenced or key in known:
            continue
        crud.append({"entity": model["name"],
                     "operations": ["create", "read_one", "read_all"]})
        known.add(key)
        added.append(model["name"])
    state_verbs = ("return", "update", "cancel", "confirm", "close",
                   "reopen", "ship", "receive", "approve", "reject")
    for service in services:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict) or not method.get("name"):
                continue
            if not any(str(method["name"]).lower().startswith(verb)
                       for verb in state_verbs):
                continue
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                stem = normalize(str(param["name"]))
                if stem.endswith("id"):
                    stem = stem[:-2]
                candidates = [
                    model.get("name") for model in models
                    if isinstance(model, dict) and model.get("name")
                    and (normalize(model["name"]).startswith(stem)
                         or stem.startswith(normalize(model["name"])))
                ]
                if len(candidates) != 1:
                    continue
                entity = candidates[0]
                item = next((entry for entry in crud
                             if isinstance(entry, dict)
                             and normalize(entry.get("entity"))
                             == normalize(entity)), None)
                if item is None:
                    item = {"entity": entity,
                            "operations": ["create", "read_one", "read_all"]}
                    crud.append(item)
                operations = item.setdefault("operations", [])
                if "update" not in operations:
                    operations.append("update")
                    added.append(f"{entity}.update")
            # A return/update operation on a book and member updates the
            # borrow record that references both.  The model graph proves the
            # single child, so its update method must exist too.
            parent_names = set()
            for param in method.get("params") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                stem = normalize(str(param["name"]))
                if stem.endswith("id"):
                    stem = stem[:-2]
                parent_names.update(
                    normalize(model.get("name")) for model in models
                    if isinstance(model, dict) and model.get("name")
                    and (normalize(model["name"]).startswith(stem)
                         or stem.startswith(normalize(model["name"]))))
            related = [
                model.get("name") for model in models
                if isinstance(model, dict) and model.get("name")
                and any(isinstance(field, dict)
                        and isinstance(field.get("foreign_key"), dict)
                        and normalize(field["foreign_key"].get("target_entity") or "")
                        in parent_names
                        for field in model.get("fields") or [])
            ]
            if len(related) == 1:
                entity = related[0]
                item = next((entry for entry in crud
                             if isinstance(entry, dict)
                             and normalize(entry.get("entity"))
                             == normalize(entity)), None)
                if item is None:
                    item = {"entity": entity,
                            "operations": ["create", "read_one", "read_all"]}
                    crud.append(item)
                operations = item.setdefault("operations", [])
                if "update" not in operations:
                    operations.append("update")
                    added.append(f"{entity}.update")
    if added and log is not None:
        log.write(
            f"[ok] step components: added {len(added)} entity(ies) named by "
            f"service signatures: {', '.join(added[:8])}")
    return components


def repair_prose_query_actions(services, models, requirements, log=None):
    """Add the filter/search/low-stock methods the prose names.

    The extractor often keeps only CRUD for an application whose prompt says
    "filter products by category", "search by name", or "low-stock
    reporting".  The entity model and the prose are the evidence; the methods
    are mechanical list reads, and the generator's filter/search emitters
    supply the bodies.
    """
    if not isinstance(services, list) or not isinstance(models, list):
        return services
    text = requirements or ""
    # The application noun is the fallback entity for prose that omits it
    # ("search by name" in a customer application).
    sole = models[0] if len(models) == 1 else None
    added = []

    def entity_from(sentence, explicit=None):
        model = _prose_model(explicit, models) if explicit else None
        if model is not None:
            return model
        # Prefer a model named in the sentence; otherwise the sole model.
        for candidate in models:
            name = normalize(candidate.get("name"))
            if name and name in normalize(sentence):
                return candidate
        return sole

    def add_method(model, method):
        repository = _prose_repository(services, model)
        if repository is None:
            return
        existing = next(
            (item for item in repository.get("methods") or []
             if isinstance(item, dict)
             and normalize(item.get("name")) == normalize(method["name"])),
            None)
        if existing is not None:
            if existing.get("provenance") == "prose_query":
                # The prose parser learned a better parameter spelling or
                # strictness on a later repair pass; keep one method.
                existing.update(method)
            return
        # A capability method may already live on a domain service rather than
        # the entity repository (`LibraryService.search_books`).  Adding the
        # same capability to the repository as well gives one action two
        # implementations and makes the verifier bind the wrong one.  A
        # narrower method counts too: `search_orders_by_customer` already
        # provides the search that `search_orders` would duplicate.
        wanted = normalize(method["name"])
        declared = _declared_method_names(services)
        if any(existing == wanted or existing.startswith(wanted)
               for existing in declared):
            return
        if wanted.startswith("search") and any(
                existing.startswith("search") for existing in declared):
            # One search capability is enough: `search_by_title` already
            # implements "search books by title"; adding `search_books` beside
            # it gives the verifier two methods for one prompt sentence.
            return
        repository.setdefault("methods", []).append(method)
        added.append(f"{repository.get('service_name')}.{method['name']}")

    for sentence in re.split(r"(?<=[.;])\s+", text):
        lowered = sentence.lower()
        # filter <entity> by <field> [and ... below threshold]
        match = re.search(
            r"\bfilter(?:ing)?\s+(?:the\s+)?([A-Za-z][A-Za-z ]*?)\s+by\s+"
            r"([A-Za-z_][A-Za-z_ ]*?)(?=\s+and\b|[,.;]|$)",
            sentence, re.IGNORECASE)
        if match:
            model = entity_from(sentence, match.group(1))
            field = _prose_field(model, match.group(2)) if model else None
            if model is not None and field is not None:
                stock = next((item for item in model.get("fields") or []
                              if isinstance(item, dict) and item.get("name")
                              and any(token in normalize(item["name"])
                                      for token in ("stock", "quantity", "qty"))),
                             None)
                threshold = bool(re.search(
                    r"\b(?:below|under|less than)\b[^.]*\b(?:threshold|limit)\b",
                    lowered))
                if threshold and stock is not None:
                    add_method(model, {
                        "name": (f"filter_"
                                 f"{re.sub(r'(?<!^)(?=[A-Z])', '_', model['name']).lower()}s"),
                        "description": (f"Filters {model['name']} records by "
                                        f"{field['name']} and a maximum "
                                        f"{stock['name']}."),
                        "params": [
                            {"name": field["name"], "type": _prose_type(field)},
                            {"name": f"below_{stock['name']}",
                             "type": _prose_type(stock)},
                        ],
                        "return_type": f"list[{model['name']}]",
                        "raises": [],
                        "provenance": "prose_query",
                        "review_required": True,
                    })
                else:
                    add_method(model, {
                        "name": f"filter_by_{normalize(field['name'])}",
                        "description": (f"Filters {model['name']} records by "
                                        f"{field['name']}."),
                        "params": [{"name": field["name"],
                                    "type": _prose_type(field)}],
                        "return_type": f"list[{model['name']}]",
                        "raises": [],
                        "provenance": "prose_query",
                        "review_required": True,
                    })
        # filtering by <field> (filtering by email domain)
        for field_match in re.finditer(
                r"\bfiltering\s+by\s+([A-Za-z_][A-Za-z_ ]*?)"
                r"(?=[,.;]|\s+and\b|$)", sentence, re.IGNORECASE):
            model = entity_from(sentence)
            field = _prose_field(model, field_match.group(1)) if model else None
            if model is not None and field is not None:
                phrase = normalize(field_match.group(1))
                param_name = field["name"]
                if normalize(field["name"]) == "email" and "domain" in phrase:
                    param_name = "domain"
                add_method(model, {
                    "name": (f"filter_"
                             f"{re.sub(r'(?<!^)(?=[A-Z])', '_', model['name']).lower()}s"),
                    "description": (f"Filters {model['name']} records by "
                                    f"{field['name']}."),
                    "params": [{"name": param_name,
                                "type": _prose_type(field)}],
                    "return_type": f"list[{model['name']}]",
                    "raises": [],
                    "provenance": "prose_query",
                    "review_required": True,
                })
        # <field> filtering (category filtering)
        for field_match in re.finditer(
                r"\b([A-Za-z_][A-Za-z_ ]*?)\s+filtering\b", sentence,
                re.IGNORECASE):
            model = entity_from(sentence)
            field = _prose_field(model, field_match.group(1)) if model else None
            if model is not None and field is not None:
                add_method(model, {
                    "name": f"filter_by_{normalize(field['name'])}",
                    "description": (f"Filters {model['name']} records by "
                                    f"{field['name']}."),
                    "params": [{"name": field["name"],
                                "type": _prose_type(field)}],
                    "return_type": f"list[{model['name']}]",
                    "raises": [],
                    "provenance": "prose_query",
                    "review_required": True,
                })
        # search by <field> / <entity> search
        search = re.search(
            r"\bsearch(?:ing)?\s+(?:by\s+)?([A-Za-z_][A-Za-z_ ]*?)(?=[,.;]|\s+and\b|$)",
            sentence, re.IGNORECASE)
        entity_search = re.search(
            r"\b([A-Za-z][A-Za-z ]*?)\s+search\b", sentence, re.IGNORECASE)
        if search or entity_search:
            # The entity being searched is the object after "search", not
            # necessarily the sentence's subject: "Customers should be able to
            # search their orders" searches orders, not customers.
            object_model = None
            if search:
                object_text = normalize(search.group(1))
                object_model = next(
                    (candidate for candidate in models
                     if isinstance(candidate, dict)
                     and candidate.get("name")
                     and normalize(candidate["name"]) in object_text),
                    None)
            model = object_model or entity_from(
                sentence, entity_search.group(1) if entity_search else None)
            if model is not None:
                search_field = (_prose_field(model, search.group(1))
                                if search else None)
                param_name = search_field["name"] if search_field else "query"
                add_method(model, {
                    "name": f"search_{re.sub(r'(?<!^)(?=[A-Z])', '_', model['name']).lower()}s",
                    "description": (f"Searches {model['name']} records across "
                                    "their text fields."),
                    "params": [{"name": param_name, "type": "str"}],
                    "return_type": f"list[{model['name']}]",
                    "raises": [],
                    "provenance": "prose_query",
                    "review_required": True,
                })
        # low-stock reporting
        if re.search(r"\blow[- ]stock\s+report(?:ing)?\b", sentence,
                     re.IGNORECASE):
            model = entity_from(sentence)
            if model is not None:
                stock = next((item for item in model.get("fields") or []
                              if isinstance(item, dict) and item.get("name")
                              and any(token in normalize(item["name"])
                                      for token in ("stock", "quantity", "qty"))),
                             None)
                if stock is not None:
                    add_method(model, {
                        "name": "report_low_stock",
                        "description": (f"Reports {model['name']} records whose "
                                        f"{stock['name']} is below the "
                                        "threshold."),
                        "params": [],
                        "return_type": f"list[{model['name']}]",
                        "raises": [],
                        "provenance": "prose_query",
                        "review_required": True,
                    })
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added {len(added)} prose query method(s): "
            f"{', '.join(added[:8])}")
    return services


def _expose_prose_pagination_action(components, services, adapters, models,
                                    requirements, log=None):
    """Expose a prose paginated listing as a page-parameter read.

    The extractor can keep only the entity's CRUD `read_all` and bind the
    surface's `--page-number`/`--page-size` to the first declared fields.  The
    requirement names the paginated operation, so the page read is mechanical:
    add `read_all_paginated(page_number, page_size)` to the repository that
    owns the entity and point the existing paginated adapter at it.  The
    generator's `_repo_pagination_body` supplies the items/total-pages shape.
    """
    text = requirements or ""
    if not re.search(r"\bpaginat(?:ed|ion)\b", text, re.IGNORECASE) \
            and not (re.search(r"\bpage\s+number\b", text, re.IGNORECASE)
                     and re.search(r"\bpage\s+size\b", text, re.IGNORECASE)):
        return
    for adapter in adapters or []:
        if not isinstance(adapter, dict):
            continue
        if "paginat" not in normalize(adapter.get("action_name") or ""):
            continue
        service = next(
            (item for item in services or []
             if isinstance(item, dict)
             and normalize(item.get("service_name")) ==
             normalize(adapter.get("target_service") or "")), None)
        if service is None:
            continue
        entity = _capability_entity(service.get("service_name"), models)
        if entity is None:
            continue
        method = next(
            (item for item in service.get("methods") or []
             if isinstance(item, dict)
             and pagination_params(item) is not None), None)
        if method is None:
            method = next(
                (item for item in service.get("methods") or []
                 if isinstance(item, dict)
                 and normalize(item.get("name") or "") == "readallpaginated"),
                None)
        if method is None:
            method = {
                "name": "read_all_paginated",
                "description": (f"Lists {entity} records with the requested "
                                "page number and page size."),
                "params": [{"name": "page_number", "type": "int"},
                           {"name": "page_size", "type": "int"}],
                "return_type": f"list[{entity}]",
                "raises": [],
                "provenance": "capability_adapter",
                "review_required": True,
            }
            service.setdefault("methods", []).append(method)
            if log is not None:
                log.write(
                    f"[ok] step adapters: added paginated read "
                    f"{service.get('service_name')}.read_all_paginated "
                    f"({entity})")
        elif pagination_params(method) is None:
            params = method.setdefault("params", [])
            names = {normalize(item.get("name")) for item in params
                     if isinstance(item, dict)}
            for name in ("page_number", "page_size"):
                if normalize(name) not in names:
                    params.append({"name": name, "type": "int"})
            method["return_type"] = f"list[{entity}]"
        adapter["target_method"] = method["name"]
        adapter["input_fields"] = [
            {"field_name": "page_number", "target_param": "page_number",
             "transform": "DIRECT", "lookup_entity": None, "required": True},
            {"field_name": "page_size", "target_param": "page_size",
             "transform": "DIRECT", "lookup_entity": None, "required": True},
        ]
        return


def _expose_prose_file_action(components, services, adapters, models,
                              requirements, verb, log=None):
    """Expose a prose import/export over CSV/JSON as a real CLI action."""
    text = requirements or ""
    if not re.search(rf"\b{verb}\b", text, re.IGNORECASE):
        return
    fmt = "json" if re.search(r"\bjson\b", text, re.IGNORECASE) else "csv"
    if not re.search(rf"\b{fmt}\b", text, re.IGNORECASE):
        return
    facade = (components or {}).get("facade") if isinstance(components, dict) else None
    invocation = (facade or {}).get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return
    for command in commands:
        if not isinstance(command, dict):
            continue
        if any(isinstance(sub, dict)
               and normalize(sub.get("name")) == verb
               for sub in command.get("subcommands") or []):
            return
    group = _prose_file_group(commands, models, text)
    if group is None:
        return
    entity = _capability_entity(group.get("name"), models)
    if entity is None:
        return
    service_name = entity + "Service"
    service = _capability_service(services, service_name)
    action = f"{verb}_{entity.lower()}s_{'from' if verb == 'import' else 'to'}_{fmt}"
    adapter = {
        "action_name": action,
        "target_service": service_name,
        "target_method": action,
        "provenance": "capability_adapter",
        "review_required": True,
        "input_fields": [{
            "field_name": "file_path",
            "target_param": "file_path",
            "transform": "DIRECT",
            "lookup_entity": None,
            "required": verb == "import",
        }],
    }
    _add_capability_method(service, action, adapter, entity, verb, models, log)
    adapters.append(adapter)
    group.setdefault("subcommands", []).append({
        "name": verb,
        "options": [{
            "name": "--file-path",
            "short": None,
            "type": "str",
            "required": verb == "import",
            "default": None,
        }],
    })
    if log is not None:
        log.write(f"[ok] step adapters: exposed prose {verb} as "
                  f"{group.get('name')} {verb}")


def repair_cross_entity_adapters(components, adapters, services, log=None):
    """Drop a one-word verb command whose adapter targets another entity.

    `Book search` must not silently execute `BorrowRecordRepository.find...`.
    Nested paths such as `expense category list` are excluded: the noun there
    is part of the path, not a single-command noun.
    """
    if not isinstance(components, dict) or not isinstance(adapters, list):
        return adapters
    from kernel.codegen import bind_commands, strip_role_suffix
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
    invocation = (components.get("facade") or {}).get("invocation") or {}
    bindings, _ = bind_commands(adapters, invocation, COMMAND_VERB_STEMS)
    by_action = {
        adapter.get("action_name"): adapter for adapter in adapters
        if isinstance(adapter, dict) and adapter.get("action_name")
    }
    drop_actions = set()
    for (command, sub), binding in bindings.items():
        if not binding or not sub or " " in str(sub).strip():
            continue
        action = binding[0]
        adapter = by_action.get(action)
        if not isinstance(adapter, dict):
            continue
        target = str(adapter.get("target_service") or "")
        if not normalize(target).endswith("repository"):
            continue
        entity = strip_role_suffix(target)
        noun = normalize(command)
        if noun and noun not in normalize(entity) \
                and normalize(entity) not in noun:
            drop_actions.add(action)
            if log is not None:
                log.write(
                    f"[ok] step adapters: dropped {command} {sub} — target "
                    f"{target} belongs to {entity}")
    if not drop_actions:
        return adapters
    adapters[:] = [adapter for adapter in adapters
                   if not isinstance(adapter, dict)
                   or adapter.get("action_name") not in drop_actions]
    commands = invocation.get("commands") if isinstance(invocation, dict) else []
    for command in commands or []:
        if not isinstance(command, dict):
            continue
        def drops(item):
            if not (isinstance(item, dict)
                    and isinstance(item.get("name"), str)
                    and " " not in item["name"]):
                return False
            binding = bindings.get((command.get("name"), item["name"]))
            return bool(binding and binding[0] in drop_actions)

        command["subcommands"] = [
            sub for sub in command.get("subcommands") or []
            if not drops(sub)
        ]
    return adapters


def repair_capability_adapters(components, services, adapters, models,
                               requirements, log=None, persistence_ports=None):
    """Give capability actions a method and expose import when prose asks for it.

    A search/export/import action can be fully described by its adapter, yet
    the service contract names only the CRUD method it delegates to (`read_all`).
    The CLI leaf then has no method whose name states the capability, and the
    readiness checker correctly refuses to generate it.  Add the missing
    capability method on the service that owns the entity; export/import get a
    service rather than a repository because their generated body writes a file.
    The adapter is retargeted to that method, so the surface and the call agree.
    """
    if not isinstance(services, list) or not isinstance(adapters, list):
        return components
    for adapter in list(adapters):
        if not isinstance(adapter, dict):
            continue
        action = adapter.get("action_name")
        verb = _capability_verb(action)
        if verb is None:
            continue
        # A capability is a user-facing promise: do not invent one the prompt
        # never makes. The same wording test already guards export/import.
        evidence = pattern_rules.capability_actions().get("evidence") or {}
        corpus = normalize(requirements or "")
        words = evidence.get(verb)
        if requirements and words and not any(word in corpus for word in words):
            adapters.remove(adapter)
            if log is not None:
                log.write(
                    f"[!] step adapters: '{action}' names {verb} but the "
                    "requirements never ask for it — removed")
            continue
        target_service = adapter.get("target_service")
        target_method = adapter.get("target_method")
        if not isinstance(target_service, str) or not target_service:
            continue
        entity = _capability_entity(action, models) \
            or _capability_entity(target_service, models)
        declared = next((service for service in services
                         if isinstance(service, dict)
                         and normalize(service.get("service_name")) == normalize(target_service)),
                        None)
        existing = any(
            isinstance(method, dict)
            and normalize(method.get("name")) == normalize(action)
            for method in (declared or {}).get("methods") or [])
        reuse = _capability_reuse_method(declared, action, entity, verb)
        if reuse is not None:
            adapter["target_method"] = reuse["name"]
            if log is not None:
                log.write(
                    f"[ok] step adapters: '{action}' reuses existing "
                    f"{declared.get('service_name')}.{reuse['name']}")
            continue
        # A file capability is a user-facing promise, not a verb the model may
        # invent: the prompt must mention export/import or a file format.
        if verb in ("export", "import"):
            corpus = normalize(requirements or "")
            if not any(word in corpus for word in (
                    "export", "import", "csv", "json", "file", "download",
                    "upload")):
                adapters.remove(adapter)
                if log is not None:
                    log.write(
                        f"[!] step adapters: '{action}' names {verb} but the "
                        "requirements never ask for a file — removed")
                continue
        owns_target = (entity is None
                       or normalize(entity) in normalize(target_service)
                       or existing)
        if verb in ("export", "import") and target_service.endswith("Repository"):
            service_name = (entity or target_service[:-len("Repository")]) + "Service"
        elif owns_target:
            service_name = target_service
        else:
            owner = next((service.get("service_name") for service in services
                          if isinstance(service, dict)
                          and isinstance(service.get("service_name"), str)
                          and entity is not None
                          and normalize(entity) in normalize(service["service_name"])
                          and normalize(service["service_name"]).endswith("service")),
                         None)
            if owner is None:
                if log is not None:
                    log.write(
                        f"[!] step adapters: '{action}' names {entity} but no "
                        "owning service declares it; adapter removed rather "
                        "than attached to the wrong service")
                adapters.remove(adapter)
                continue
            service_name = owner
        if target_service != service_name:
            adapter["target_service"] = service_name
        method = _add_capability_method(
            _capability_service(services, service_name), action, adapter,
            entity, verb, models, log)
        adapter["target_method"] = method["name"]

    # Prose import/export requirements have no action yet. Add the command,
    # method and adapter together; the command is the surface the prompt asks
    # for. Both verbs survive the later surface rebuild.
    _expose_prose_file_action(components, services, adapters, models,
                              requirements, "import", log)
    _expose_prose_file_action(components, services, adapters, models,
                              requirements, "export", log)
    _expose_prose_sort_action(components, services, adapters, models,
                              requirements, log, persistence_ports)
    _expose_prose_pagination_action(components, services, adapters, models,
                                    requirements, log)
    repair_prose_state_actions(services, models, requirements, log, adapters)
    repair_join_create_params(services, models, log)
    repair_join_method_keys(services, models, log)
    repair_join_associations(services, models, requirements, log)
    return components


def repair_surface_from_adapters(components, adapters, models, services, requirements, log=None):
    """Rebuild a prose-derived CLI surface from the adapters that actually run.

    After the adapter step, every action has a concrete service method and a
    field list.  Using the service list directly can name a leaf whose adapter
    was never emitted (``product delete`` beside ``delete_order``) or whose
    flag target belongs to a different method.  This pass groups the adapters
    by model noun and verb and takes the flags from each adapter's own input
    fields, so every leaf has a call behind it.  Explicit command lines are
    never rewritten.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not isinstance(adapters, list):
        return components
    if command_lines.extract_command_lines(requirements or ""):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict) or (facade.get("type") or "").lower() != "cli":
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict) or not isinstance(invocation.get("commands"), list):
        return components
    entities = [model.get("name") for model in models or []
                if isinstance(model, dict) and isinstance(model.get("name"), str)]
    if not entities or not adapters:
        return components

    method_params = {}
    for service in services or []:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict) and method.get("name"):
                method_params[(normalize(service.get("service_name")),
                               normalize(method["name"]))] = {
                    normalize(param.get("name")): param.get("type")
                    for param in method.get("params") or []
                    if isinstance(param, dict) and param.get("name")}
    types = {}
    for model in models or []:
        if not isinstance(model, dict):
            continue
        for field in model.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                declared = str(field.get("type") or "").strip().lower()
                types[field["name"]] = {
                    "int": "int", "integer": "int", "bool": "bool",
                    "boolean": "bool", "float": "float", "double": "float",
                    "decimal": "float", "money": "float", "str": "str",
                    "string": "str", "text": "str", "datetime": "str",
                    "date": "str", "list": "str", "dict": "str",
                }.get(declared, "str")

    verbs = {
        "create": "add", "add": "add", "read_all": "list", "list": "list",
        "read_one": "get", "get": "get", "find": "find", "search": "search",
        "update": "update", "delete": "delete", "remove": "delete",
        "confirm": "confirm", "cancel": "cancel", "ship": "ship",
        "export": "export", "import": "import", "sort": "sort",
        "report": "report", "summary": "report",
        "stock": "stock", "restock": "restock",
    }

    def entity_for(name):
        flat = normalize(name)
        found = []
        for entity in entities:
            token = normalize(entity)
            index = flat.find(token)
            if index >= 0:
                found.append((index, -len(token), entity))
        return min(found)[2] if found else None

    def verb_for(name):
        for token in re.split(r"[^a-z0-9]+", name.lower()):
            if token in verbs:
                return verbs[token]
        # Capability adapters use the concatenated action name as their
        # method (`ordersearch`, `orderconfirm`), so a separator-based token
        # scan misses the verb and the rebuild would silently drop the leaf.
        # The capability classifier already reads those names; reuse its
        # answer instead of inventing a second vocabulary.
        capability = _capability_verb(name)
        if capability is not None:
            return verbs.get(capability, capability)
        tokens = [token for token in re.split(r"[^a-z0-9]+", name.lower())
                  if token]
        if (len(tokens) >= 2 and tokens[0] not in ("find", "get")
                and (not requirements or re.search(
                    rf"\b{re.escape(tokens[0])}\b", requirements,
                    re.IGNORECASE))):
            return tokens[0]
        return None

    groups = {}
    order = []
    selected_actions = set()
    for adapter in adapters:
        if not isinstance(adapter, dict) or not adapter.get("target_method"):
            continue
        method = adapter["target_method"]
        entity = entity_for(adapter.get("action_name") or method) \
            or entity_for(method)
        verb = verb_for(adapter.get("action_name") or method) \
            or verb_for(method)
        if entity is None or verb is None or verb in ("find", "get"):
            # Repository `find_*`/`get_*` variants are implementation filters,
            # not necessarily distinct user commands; `search`/`list` carry
            # the prompt-facing lookup when one exists.  Keeping a `get` leaf
            # with no options made the CLI bind it to a method that requires
            # an id.
            continue
        key = normalize(entity)
        if key not in groups:
            groups[key] = {"name": entity, "options": [], "subcommands": []}
            order.append(key)
        group = groups[key]
        if any(sub.get("name") == verb for sub in group["subcommands"]):
            continue
        selected_actions.add(adapter.get("action_name"))
        options = []
        seen_options = set()
        for item in adapter.get("input_fields") or []:
            if not isinstance(item, dict) or not item.get("field_name"):
                continue
            field = item["field_name"]
            if field in seen_options:
                continue
            seen_options.add(field)
            target_type = method_params.get(
                (normalize(adapter.get("target_service")),
                 normalize(adapter.get("target_method"))), {}).get(
                     normalize(item.get("target_param") or field))
            declared = str(target_type or types.get(field, "str")).strip().lower()
            options.append({
                "name": "--" + field.replace("_", "-"),
                "short": None,
                "type": {"int": "int", "integer": "int",
                         "bool": "bool", "boolean": "bool",
                         "float": "float", "double": "float",
                         "decimal": "float", "money": "float",
                         "str": "str", "string": "str", "text": "str",
                         "datetime": "str", "date": "str"}.get(declared, "str"),
                "required": bool(item.get("required")),
                "default": None,
            })
        group["subcommands"].append({"name": verb, "options": options})
    repaired = [groups[key] for key in order if groups[key]["subcommands"]]
    if not repaired:
        return components
    invocation["commands"] = repaired
    # Keep only the adapter that the surface actually exposes.  A second
    # adapter for the same noun/verb (find by status versus find by customer
    # and status) would otherwise demand a flag no kept command can supply.
    adapters[:] = [
        adapter for adapter in adapters
        if isinstance(adapter, dict)
        and adapter.get("action_name") in selected_actions
    ]
    if log is not None:
        log.write(
            f"[ok] step adapters: rebuilt prose-derived surface from "
            f"{len(adapters)} adapter(s)")
    return components


def repair_program_word_subcommands(components, requirements, log=None):
    """Fold a flat command misread as `<command> <program> --flag`.

    A model reading a flat requirements line such as ``library overdue`` can
    turn it into top-level ``overdue`` with a subcommand named after the
    program word (``overdue library --overdue``).  The program word is not a
    command path; it is the executable.  When the requirements have
    ``<program> <command>`` and no line names ``<program> <command>
    <program>``, promote the subcommand's options to the command and remove
    the bogus subcommand.  This is deterministic: the words and flags come
    from the requirements surface, not from domain inference.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not requirements:
        return components
    spans = command_lines.extract_command_lines(requirements)
    if not spans:
        return components
    parts = [span.split() for span in spans if isinstance(span, str)]
    programs = {words[0].lower() for words in parts if words}
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components
    for command in commands:
        if not isinstance(command, dict):
            continue
        name = command.get("name")
        subs = command.get("subcommands")
        if (not isinstance(name, str) or not isinstance(subs, list)
                or len(subs) != 1):
            continue
        sub = subs[0]
        if not isinstance(sub, dict):
            continue
        sub_name = sub.get("name")
        if not isinstance(sub_name, str) or sub_name.lower() not in programs:
            continue
        # The flat line must exist, and no path may explicitly nest the
        # program word under this command.
        flat = any(len(words) >= 2
                   and words[0].lower() == sub_name.lower()
                   and words[1].lower() == name.lower()
                   for words in parts)
        nested = any(len(words) >= 3
                     and words[0].lower() == sub_name.lower()
                     and words[1].lower() == name.lower()
                     and words[2].lower() == sub_name.lower()
                     for words in parts)
        if not flat or nested:
            continue
        existing = {option.get("name") for option in command.get("options") or []
                    if isinstance(option, dict)}
        for option in sub.get("options") or []:
            if not isinstance(option, dict) or not option.get("name"):
                continue
            if option.get("name") not in existing:
                command.setdefault("options", []).append(option)
                existing.add(option.get("name"))
        command["subcommands"] = []
        if log is not None:
            log.write(
                f"[ok] step components: folded accidental subcommand "
                f"'{name} {sub_name}' into flat '{name}' (the program word "
                "is not a command path)"
            )
    return components


def repair_surface_to_command_lines(components, models, requirements, log=None):
    """Drop a model-entity command group the requirements never name.

    A prompt that enumerates CLI lines is the authority for which entity
    groups are commands.  The model can add a top-level `Category` beside
    `expense category`, or a `Loan` group the prompt never exposes; those
    groups duplicate another path or introduce a surface with no adapter.
    Only an exact model name is removed, and only when it has subcommands.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not requirements:
        return components
    spans = command_lines.extract_command_lines(requirements)
    if not spans:
        return components
    expected = {normalize(command)
                for command, _path, _flags in command_lines.path_attribution(spans)}
    model_names = {normalize(model.get("name"))
                   for model in models or []
                   if isinstance(model, dict) and model.get("name")}
    # With a single line `program_word` cannot tell the executable from the
    # command (`library member add` reads as command `library`), so there is
    # no model command in `expected`.  Pruning then would drop the real
    # command; only prune when the attribution found at least one model word.
    if not (expected & model_names):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components
    kept = []
    removed = []
    for command in commands:
        if not isinstance(command, dict) or not command.get("name"):
            kept.append(command)
            continue
        name = normalize(command["name"])
        if (name in model_names and name not in expected
                and command.get("subcommands")):
            removed.append(command["name"])
            continue
        kept.append(command)
    if removed:
        invocation["commands"] = kept
        if log is not None:
            log.write(
                f"[ok] step components: dropped command group(s) not named "
                f"by the CLI requirements: {', '.join(removed[:8])}")
    return components


def repair_unbacked_flat_commands(components, services, adapters, log=None):
    """Drop a flat command no method and no adapter can serve.

    `prompt_42` emitted a flat `history` command from a prose noun while its
    only methods were `read_all`/`get_purchases_by_customer_id`; the command
    had no method behind it and the generator could only stub it.  A flat
    command with a service-method stem or an adapter target is kept.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components
    method_words = [
        normalize(method.get("name"))
        for service in services or [] if isinstance(service, dict)
        for method in service.get("methods") or []
        if isinstance(method, dict) and method.get("name")
    ]
    adapter_words = [
        normalize(adapter.get("action_name") or "")
        + normalize(adapter.get("target_method") or "")
        for adapter in adapters or [] if isinstance(adapter, dict)
    ]
    kept = []
    removed = []
    for command in commands:
        if not isinstance(command, dict) or not command.get("name"):
            kept.append(command)
            continue
        if command.get("subcommands"):
            kept.append(command)
            continue
        name = normalize(command["name"])
        stem = name[:-1] if name.endswith("s") and len(name) > 3 else name
        if (any(stem in method for method in method_words)
                or any(stem in text for text in adapter_words)):
            kept.append(command)
            continue
        removed.append(command["name"])
    if removed:
        invocation["commands"] = kept
        if log is not None:
            log.write(
                f"[ok] step components: dropped flat command(s) with no "
                f"method behind them: {', '.join(removed[:8])}")
    return components


def repair_unbacked_subcommands(components, services, requirements="", log=None):
    """Drop a subcommand no service method can serve and no requirement names.

    A model occasionally invents a leaf verb (``Sale cancel``) beside valid
    CRUD commands; leaving it reports `unbacked_command` forever.  Keep a
    subcommand whose verb is named in the requirements or whose stem matches a
    declared method.
    """
    if not isinstance(components, dict):
        return components
    from kernel.consistency.checks_surface import _path_stems, _served_by_stems
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return components
    methods = [
        normalize(method.get("name"))
        for service in services or () if isinstance(service, dict)
        for method in service.get("methods") or ()
        if isinstance(method, dict) and method.get("name")
    ]
    lowered = str(requirements or "").lower()
    removed = []
    for command in commands:
        if not isinstance(command, dict):
            continue
        subs = command.get("subcommands")
        if not isinstance(subs, list):
            continue
        kept = []
        for sub in subs:
            if not isinstance(sub, dict) or not isinstance(sub.get("name"), str):
                kept.append(sub)
                continue
            verb = sub["name"].strip()
            stems = _path_stems(verb)
            if (_served_by_stems(stems, methods)
                    or verb.lower() in lowered):
                kept.append(sub)
                continue
            removed.append(f"{command.get('name')} {verb}")
        command["subcommands"] = kept
    if removed and log is not None:
        log.write(
            "[ok] step components: dropped unbacked subcommand(s): "
            + ", ".join(removed[:8]))
    return components


def repair_adapter_surface_fields(components, adapters, log=None):
    """Align a bound leaf's flags with the adapter fields it already carries.

    The surface spells the prompt's flag (`--budget`, `--copies`), while the
    adapter may carry the method/model spelling (`monthly_budget`,
    `available_copies`).  Renaming the adapter field to the surface spelling
    keeps the target parameter and makes the flag consumable.  A truly dead
    optional flag on a bound leaf is dropped; a required one stays reported.
    """
    from kernel.codegen import bind_commands, option_dest
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS

    if not isinstance(components, dict) or not isinstance(adapters, list):
        return adapters
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return adapters
    bindings, _unmapped = bind_commands(adapters, invocation, COMMAND_VERB_STEMS)
    by_action = {adapter.get("action_name"): adapter
                 for adapter in adapters if isinstance(adapter, dict)}
    renamed = 0
    dropped = 0
    for command in commands:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        subs = [sub for sub in command.get("subcommands") or []
                if isinstance(sub, dict) and sub.get("name")]
        leaves = ([(command, None, command.get("options") or [])]
                  if not subs else
                  [(command, sub, sub.get("options") or []) for sub in subs])
        for owner, sub, options in leaves:
            binding = bindings.get((owner["name"], sub["name"] if sub else None))
            if not binding:
                continue
            adapter = by_action.get(binding[0])
            if not isinstance(adapter, dict):
                continue
            fields = [field for field in adapter.get("input_fields") or []
                      if isinstance(field, dict)]
            kept = []
            for option in options:
                if not isinstance(option, dict):
                    kept.append(option)
                    continue
                dest = option_dest(option)
                if not dest:
                    kept.append(option)
                    continue
                if any(normalize(field.get("field_name")) == normalize(dest)
                       for field in fields):
                    kept.append(option)
                    continue
                candidates = [
                    field for field in fields
                    if normalize(field.get("field_name")) != normalize(dest)
                    and (
                        normalize(field.get("target_param")) == normalize(dest)
                        or (len(normalize(dest)) > 2
                            and (normalize(dest) in normalize(field.get("field_name"))
                                 or normalize(dest) in normalize(field.get("target_param"))))
                    )
                ]
                if len(candidates) == 1:
                    candidates[0]["field_name"] = dest
                    renamed += 1
                    kept.append(option)
                    continue
                if not option.get("required"):
                    dropped += 1
                    continue
                kept.append(option)
            if sub is not None:
                sub["options"] = kept
            else:
                command["options"] = kept
    if renamed and log is not None:
        log.write(
            f"[ok] step adapters: aligned {renamed} surface flag(s) with "
            "their adapter field spelling")
    if dropped and log is not None:
        log.write(
            f"[ok] step adapters: dropped {dropped} optional flag(s) no "
            "bound method can consume")
    return adapters


def repair_long_option_names(components, log=None):
    """Normalize a multi-character single-dash option to `--name`.

    The requirements spell long flags with two dashes (`--title`), and the
    command-line parser accepts only that spelling. A model sometimes writes
    `-title` (a long name with a short flag's arity); the destination and
    review decisions are unchanged, only the spelling is repaired. A true
    short flag (`-t`) is left alone. Idempotent.
    """
    if not isinstance(components, dict):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return components

    def visit(node):
        if not isinstance(node, dict):
            return
        for option in node.get("options") or []:
            if not isinstance(option, dict):
                continue
            name = option.get("name")
            if (isinstance(name, str) and name.startswith("-")
                    and not name.startswith("--") and len(name) > 2):
                option["name"] = "--" + name[1:]
                if log is not None:
                    log.write(
                        f"[ok] step components: normalized option '{name}' "
                        f"to '{option['name']}'")
        for child in node.get("subcommands") or []:
            visit(child)
        for child in node.get("commands") or []:
            visit(child)

    visit(invocation)
    return components


def repair_nested_paths(components, requirements, log):
    """File a nesting prompt's lines as path leaves and fold the flat form away.

    A prompt that nests command groups (`expense category add --name`) names
    its subcommands by a path (`category add` under `expense`). A small model
    asked for that surface flattens it: `category` becomes a command of its own
    and `report monthly`/`report yearly` merge into one `report`. The lines are
    authoritative and the model is good at typing flags, so each line becomes
    the leaf it names, takes the flags the model already typed on its flat
    leaves (matched as flags are matched everywhere, by name or unique
    containment: a `--yearly` stands for `--year`), and the flat nodes the paths
    supersede are folded away. Nothing is invented: the paths come from the
    requirements and the option types from the model's own output; a flag with
    no donor is left for `repair_missing_flags`. Every step is logged, and a
    prompt that does not nest is not touched.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not requirements:
        return components
    spans = command_lines.extract_command_lines(requirements)
    if not command_lines.uses_paths(spans):
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict) or not isinstance(invocation.get("commands"), list):
        return components
    attributed = command_lines.path_attribution(spans)
    paths = [(command, path, flags) for command, path, flags in attributed
             if path and " " in path]

    def leaf_options(leaf):
        return [o for o in (leaf or {}).get("options") or [] if isinstance(o, dict)]

    def flat(command, sub):
        return _find_leaf(invocation, command, sub)

    # 1. each path becomes a leaf, typed from the model's own flat leaves
    for command, path, flags in paths:
        first, *rest = path.split()
        donors = [flat(first, rest[0]) if rest else None,   # `category` / `add`
                  flat(command, first),                      # `report` under `expense`
                  flat(first, None)]
        entry = _ensure_command(invocation, command, log)
        if entry is None:
            continue
        _ensure_subcommand(entry, command, path, log)
        leaf = _find_leaf(invocation, command, path)
        if leaf is None:
            continue
        for flag, required in flags:
            if _leaf_has_flag(leaf, flag):
                continue
            for donor in filter(None, donors):
                match = next((o for o in leaf_options(donor)
                              if bind_field([option_dest(o)], flag) is not None), None)
                if match is None:
                    continue
                leaf.setdefault("options", []).append({
                    "name": f"--{flag}", "short": None,
                    "type": match.get("type"), "required": required,
                    "default": match.get("default")})
                if log is not None:
                    log.write(
                        f"[ok] step components: '{command} {path}' lacked '--{flag}' "
                        f"the requirements pass — added as {match.get('type')} "
                        f"(typed like the model's own '{match.get('name')}')")
                break

    # 2. fold away the flat nodes the paths supersede
    line_commands = {command for command, _path, _flags in attributed}
    bare = {(command, path) for command, path, _flags in attributed if path}
    commands = invocation["commands"]
    for command, path, _flags in paths:
        first, *rest = path.split()
        # a top-level `category` whose `add` is now `expense` / `category add`
        if first not in line_commands and rest:
            holder = next((c for c in commands if isinstance(c, dict)
                           and c.get("name") == first), None)
            if holder is not None:
                subs = holder.get("subcommands") or []
                kept = [x for x in subs if not (isinstance(x, dict)
                        and x.get("name") == rest[0])]
                if len(kept) != len(subs):
                    holder["subcommands"] = kept
                    if log is not None:
                        log.write(f"[ok] step components: folded flat '{first} {rest[0]}' "
                                  f"into '{command} {path}' (the requirements nest it)")
                if not kept and not holder.get("options"):
                    commands.remove(holder)
                    if log is not None:
                        log.write(f"[ok] step components: dropped the emptied flat "
                                  f"command '{first}'")
        # a leaf `report` beside `report monthly` and `report yearly`
        owner = next((c for c in commands if isinstance(c, dict)
                      and c.get("name") == command), None)
        if owner is not None and (command, first) not in bare:
            subs = owner.get("subcommands") or []
            kept = [x for x in subs if not (isinstance(x, dict)
                    and x.get("name") == first)]
            if len(kept) != len(subs):
                owner["subcommands"] = kept
                if log is not None:
                    log.write(f"[ok] step components: folded flat '{command} {first}' "
                              f"into its paths such as '{command} {path}'")
    return components


FLAG_DECISIONS_NAME = "flag_decisions.json"


def load_flag_decisions(output_dir):
    """The recorded answers for ambiguous method-backed flags."""
    try:
        with open(Path(output_dir) / FLAG_DECISIONS_NAME,
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
    if not provenance_matches(payload, current_provenance(output_dir)):
        return []
    records = payload.get("decisions") if isinstance(payload, dict) else payload
    return [record for record in records or [] if isinstance(record, dict)]


def save_flag_decisions(output_dir, records):
    """Persist the ambiguous-flag review answers."""
    path = Path(output_dir) / FLAG_DECISIONS_NAME
    payload = stamp_payload(output_dir, {"decisions": records})
    path.write_text(json.dumps(payload, indent=2,
                               ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def repair_missing_method_flags(components, requirements, services, log=None,
                                decisions=None):
    """Add a required flag whose type is grounded in a service parameter.

    `expense report yearly --year` has no model field called `year`; the
    method `get_yearly_summary(year: int)` is the only proof of its type.
    An unambiguous method/parameter pair is used directly. When several
    methods can satisfy the same flag, the choice must be recorded in
    `flag_decisions.json`; the repair never picks one by name alone.
    """
    if not isinstance(components, dict) or not requirements:
        return components
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return components
    commands = surface_checks._commands_by_name(invocation)
    program = surface_checks._program_name(requirements)
    for span in re.findall(r"`([^`]*)`", requirements):
        target = surface_checks._resolve_span(span, program, commands)
        if target is None:
            continue
        command, sub = target
        leaf = _find_leaf(invocation, command, sub)
        if leaf is None:
            continue
        for flag, bracketed in surface_checks._flags_in(span):
            if _leaf_has_flag(leaf, flag):
                continue
            candidates = []
            for service in services or []:
                if not isinstance(service, dict):
                    continue
                for method in service.get("methods") or []:
                    if not isinstance(method, dict) or not method.get("name"):
                        continue
                    if normalize(flag) not in normalize(method["name"]):
                        continue
                    for param in method.get("params") or []:
                        if (isinstance(param, dict)
                                and normalize(param.get("name") or "") == normalize(flag)):
                            candidates.append((service, method, param))
            chosen = None
            if len(candidates) == 1:
                chosen = candidates[0]
            elif decisions:
                for candidate in candidates:
                    service, method, param = candidate
                    for record in decisions:
                        if (normalize(record.get("command") or "") != normalize(command)
                                or normalize(record.get("subcommand") or "")
                                != normalize(sub or "")
                                or normalize(record.get("flag") or "") != normalize(flag)
                                or normalize(record.get("service") or "")
                                != normalize(service.get("service_name") or "")
                                or normalize(record.get("method") or "")
                                != normalize(method.get("name") or "")
                                or normalize(record.get("param") or "")
                                != normalize(param.get("name") or "")):
                            continue
                        chosen = candidate
                        break
                    if chosen is not None:
                        break
            if chosen is None:
                if log is not None:
                    shown = f"[--{flag}]" if bracketed else f"--{flag}"
                    candidates = ", ".join(
                        f"{service.get('service_name')}.{method.get('name')}"
                        f"({param.get('name')}: {param.get('type')})"
                        for service, method, param in candidates)
                    log.write(
                        f"[!] step components: {command} {sub or ''} lacks "
                        f"'{shown}' but several methods can satisfy it "
                        f"({candidates}); record one in "
                        f"{FLAG_DECISIONS_NAME} before generation")
                continue
            _service, _method, param = chosen
            option_type = _option_type(param.get("type"))
            leaf.setdefault("options", []).append({
                "name": f"--{flag}",
                "short": None,
                "type": option_type,
                "required": not bracketed,
                "default": None,
            })
            if log is not None:
                shown = f"[--{flag}]" if bracketed else f"--{flag}"
                source = "human decision" if len(candidates) > 1 else "requirements"
                log.write(
                    f"[ok] step components: {command} {sub or ''} lacked "
                    f"'{shown}' the requirements pass — added as {option_type} "
                    f"({source}: {_service.get('service_name')}. "
                    f"{_method.get('name')})")
    return components


def repair_missing_key_parameters(services, models, log=None):
    """Give a parameterless entity lookup the entity's primary key.

    A repository method such as ``get_event_with_registration_count`` was
    emitted with no parameters while its body must identify one Event. The
    body filler then rejected the only reasonable body (`event_id` is not
    bound) and left a stub. A one-row lookup over a persisted entity always
    has its primary key available from the model; adding it is a structural
    completion, not a guessed domain rule.
    """
    if not isinstance(services, list):
        return services
    fields_by_entity = {}
    for model in models or ():
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        fields_by_entity[model["name"]] = [
            field for field in model.get("fields") or []
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        ]
    added = []
    for service in services:
        if not isinstance(service, dict):
            continue
        holder = service.get("interface_name") or service.get("service_name")
        if not isinstance(holder, str) or not holder.endswith("Repository"):
            continue
        entity = holder[:-len("Repository")]
        primary = next(
            (field["name"] for field in fields_by_entity.get(entity, [])
             if field.get("primary_key")),
            "id" if fields_by_entity.get(entity) else None,
        )
        if not primary:
            continue
        for method in service.get("methods") or []:
            if not isinstance(method, dict):
                continue
            name = method.get("name")
            params = method.get("params")
            if not isinstance(name, str):
                continue
            lowered = normalize(name)
            # Canonical repository `delete` must take the primary key even
            # when the model emitted a field-only parameter list (`delete(title)`).
            if lowered == "delete":
                existing = {
                    normalize(param.get("name") or "")
                    for param in params or ()
                    if isinstance(param, dict)
                }
                if normalize(primary) not in existing:
                    method.setdefault("params", []).insert(
                        0, {"name": primary, "type": "int"})
                    added.append(f"{holder}.{name}({primary})")
                continue
            if not isinstance(params, list) or params:
                continue
            if not lowered.startswith(("get", "find", "read", "lookup")):
                continue
            if lowered.startswith(("getall", "readall", "findall", "listall",
                                   "count", "total")):
                continue
            # `get_user_count` is a whole-table count, not a one-row lookup;
            # `get_discount` is not a count at all, so match the word.
            if "count" in re.split(r"[^a-z0-9]+", name.lower()):
                continue
            method["params"] = [{"name": primary, "type": "int"}]
            added.append(f"{holder}.{name}({primary})")
    if added and log is not None:
        log.write(
            f"[ok] step contracts: added the primary key to "
            f"{len(added)} parameterless lookup(s): {', '.join(added[:6])}"
        )
    return services


def repair_missing_surface(components, requirements, models, log):
    """Ensure every attributable command line exists on the surface.

    The model omits whole commands (`member` with add/history/list) that no
    retry recovers; the lines themselves are parseable without it, so the
    structure is built here and only judgment stays modeled. For each
    attributed line the command and subcommand are created when absent
    (requirements spelling, empty options), then `repair_missing_flags`
    fills the flags it can type — one function, one pass, no divergence.
    Never deletes or restructures model content: a bare line against a
    nested command (`borrow` filed with subcommands) is left for the probe,
    as is anything the lines never resolve to. Idempotent: a healed surface
    comes back unchanged and unlogged.
    """
    from kernel.extraction import command_lines

    if not isinstance(components, dict) or not requirements:
        return repair_missing_flags(components, requirements, models, log)
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    entities = {m.get("name") for m in (models or [])
                if isinstance(m, dict) and m.get("name")}
    spans = command_lines.extract_command_lines(requirements)
    attributed = command_lines.attribute_lines(spans, entities)
    if len(attributed) != len(spans) and log is not None:
        log.write(
            f"[!] step components: {len(spans) - len(attributed)} command line(s) "
            f"need judgment, left to the model"
        )
    for command, sub, _flags in attributed:
        entry = _ensure_command(invocation, command, log)
        if entry is None:
            continue
        if sub is not None:
            _ensure_subcommand(entry, command, sub, log)
    return repair_missing_flags(components, requirements, models, log)


def _ensure_command(invocation, command, log):
    """The named command entry, created with empty options when absent."""
    commands = invocation.get("commands")
    if not isinstance(commands, list):
        return None
    for entry in commands:
        if isinstance(entry, dict) and normalize(entry.get("name") or "") == normalize(command):
            return entry
    entry = {"name": command, "options": [], "subcommands": []}
    commands.append(entry)
    if log is not None:
        log.write(f"[ok] step components: added command '{command}' the requirements name")
    return entry


def _ensure_subcommand(entry, command, sub, log):
    """The named subcommand entry, created with empty options when absent."""
    subcommands = entry.get("subcommands")
    if not isinstance(subcommands, list):
        return
    for item in subcommands:
        if isinstance(item, dict) and normalize(item.get("name") or "") == normalize(sub):
            return
    subcommands.append({"name": sub, "options": []})
    if log is not None:
        log.write(f"[ok] step components: added '{command} {sub}' the requirements name")


def repair_missing_flags(components, requirements, models, log):
    """Add a requirements flag the owning leaf does not declare.

    Inventory's `product add` carried only `-help`/`-version` while the
    requirements pass `--sku --name --category --price`: the verb check passes
    and the path is still stranded. Both halves of the addition are grounded
    elsewhere — the flag name in the requirements' own command line, the
    option type in the data model field it uniquely binds to — so nothing is
    invented: a flag with no unique model field, an unmappable type, or a
    missing leaf is left for the retry and the probe, and every addition is
    logged.

    An optional (bracketed) flag is added too when its type is grounded:
    either it binds a unique model field (`[--stock]` to `Product.stock_qty`)
    or its name is a boolean selector (`[--available-only]`, `[--low-only]`).
    The old rule skipped every optional flag, which left inventory's
    `stock_qty` adapter field with no CLI flag — a run that parsed and could
    never complete. An optional flag with neither grounding (`[--icon]`) is
    still left for the retry and the probe.
    """
    if not isinstance(components, dict) or not requirements:
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    commands = surface_checks._commands_by_name(invocation)
    if not commands:
        return components
    program = surface_checks._program_name(requirements)
    fields = _model_fields(models)
    if not fields:
        return components
    seen = set()
    for span in re.findall(r"`([^`]*)`", requirements):
        target = surface_checks._resolve_span(span, program, commands)
        if target is None:
            continue
        command, sub = target
        leaf = _find_leaf(invocation, command, sub)
        if leaf is None:
            continue
        for flag, bracketed in surface_checks._flags_in(span):
            if (command, sub, flag) in seen:
                continue
            seen.add((command, sub, flag))
            if _leaf_has_flag(leaf, flag):
                continue
            if _collides_with_subcommand(leaf, flag):
                # The leaf already has this word as a subcommand (`borrow`
                # carries `member_id` while the requirements pass
                # `--member-id`): adding the flag would make one word both a
                # flag and a command, a defect of its own. Yield to the model
                # text — the probe reports the unbacked subcommand instead.
                if log is not None:
                    log.write(
                        f"[ok] step components: '--{flag}' matches subcommand "
                        f"'{flag}' of {command} {sub or ''} — flag not added".rstrip()
                    )
                continue
            match = _typed_model_field(fields, flag)
            if match is None and bracketed and _boolean_flag(flag):
                label, option_type = "boolean flag name", "bool"
            elif match is not None:
                label, option_type = match
            else:
                continue
            leaf.setdefault("options", []).append({
                "name": f"--{flag}",
                "short": None,
                "type": option_type,
                "required": not bracketed,
                "default": None,
            })
            if log is not None:
                qualifier = "optional " if bracketed else ""
                log.write(
                    f"[ok] step components: {command} {sub or ''} lacked "
                    f"{qualifier}'--{flag}' the requirements pass — added as "
                    f"{option_type} (typed from {label})".rstrip()
                )
    return components


def _model_fields(models):
    """`[(model, field, type)]` for every declared model field."""
    found = []
    if not isinstance(models, list):
        return found
    for model in models:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        for field in model.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                found.append((model["name"], field["name"], field.get("type")))
    return found


def _find_leaf(invocation, command, sub):
    """The command or subcommand dict owning a leaf, or None."""
    for entry in invocation.get("commands") or []:
        if not isinstance(entry, dict) or entry.get("name") != command:
            continue
        if sub is None:
            return entry
        for item in entry.get("subcommands") or []:
            if isinstance(item, dict) and item.get("name") == sub:
                return item
    return None


def _collides_with_subcommand(leaf, flag):
    """True when the flag normalizes to an existing subcommand name."""
    wanted = normalize(flag or "")
    return any(isinstance(sub, dict) and normalize(sub.get("name")) == wanted
               for sub in leaf.get("subcommands") or [])


def _leaf_has_flag(leaf, flag):
    """True when any declared option already supplies the flag (aliases count)."""
    dests = [dest for dest in (option_dest(o) for o in leaf.get("options") or []) if dest]
    return bind_field(dests, flag) is not None


def _typed_model_field(fields, flag):
    """`(label, option_type)` for a flag, or None when ungrounded.

    The flag must bind at least one model field, and every binding must agree
    on the option type (`--name` matches `Category.name` and `Product.name`,
    both strings). A flag matching nothing, or fields of different types, is
    left for the retry and the probe — typing it would be invention.
    """
    matched = [(model, name) for model, name, _ in fields
               if bind_field([flag], name) == flag]
    if not matched:
        return None
    typed = {OPTION_TYPES_BY_MODEL.get(_field_type(fields, model, name))
             for model, name in matched}
    typed.discard(None)
    if len(typed) != 1:
        return None
    [option_type] = typed
    if len(matched) == 1:
        label = f"{matched[0][0]}.{matched[0][1]}"
    else:
        label = f"{len(matched)} models agreeing on {option_type}"
    return label, option_type


def _field_type(fields, model, name):
    for candidate_model, candidate_name, candidate_type in fields:
        if candidate_model == model and candidate_name == name:
            return (candidate_type or "").strip().lower()
    return ""


# Words in a flag name that make it a boolean selector rather than a value.
# This is only used for *optional* flags with no model field to type them;
# an optional value flag (`[--author]`) has no such word and stays with the
# retry/probe. The list is deliberately small and semantic, not a model of
# the prompt: `only`, `all`, `active`, `available`, `include`, `force`,
# `quiet`, `verbose`, `dry` describe switches, not data.
_BOOLEAN_FLAG_TOKENS = frozenset({
    "only", "all", "active", "available", "include", "force", "quiet",
    "verbose", "dry", "no",
})


def _boolean_flag(flag):
    """True when a flag's own name says it is a switch, not a value."""
    tokens = [token for token in re.split(r"[-_]+", str(flag or "").lower())
              if token]
    return any(token in _BOOLEAN_FLAG_TOKENS for token in tokens)


# --- a required adapter field the bound leaf does not expose -----------------


def repair_delete_surface(components, log=None):
    """Only the key is required on a delete verb.

    A delete repository method takes the key plus optional narrowing fields.
    Extraction often copies every model field onto the command as required, so
    `delete --id 1` is rejected for lack of a timestamp that the method can
    leave out. The key named by the leaf is enough; every other filter becomes
    optional, exactly as the generated delete body treats it.
    """
    if not isinstance(components, dict):
        return components
    invocation = ((components.get("facade") or {}).get("invocation")
                  if isinstance(components.get("facade"), dict) else None)
    changed = 0
    def walk(nodes):
        nonlocal changed
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            subcommands = node.get("subcommands")
            if isinstance(subcommands, list) and subcommands:
                walk(subcommands)
                continue
            if str(node.get("name") or "").lower() not in ("delete", "remove"):
                continue
            options = node.get("options") or []
            key = None
            for option in options:
                if not isinstance(option, dict):
                    continue
                dest = normalize(str(option.get("name") or "").lstrip("-"))
                if dest == "id" or dest.endswith("id"):
                    key = option
                    break
            if key is None:
                continue
            for option in options:
                if option is key or not isinstance(option, dict):
                    continue
                if option.get("required"):
                    option["required"] = False
                    changed += 1
    if isinstance(invocation, dict):
        walk(invocation.get("commands"))
    if changed and log is not None:
        log.write(f"[ok] step surface: made {changed} delete filter(s) optional")
    return components


def repair_delete_adapter_fields(adapters, log=None):
    """Make non-key fields optional on an adapter bound to delete."""
    if not isinstance(adapters, list):
        return adapters
    changed = 0
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        if str(adapter.get("target_method") or "").lower() not in (
                "delete", "remove"):
            continue
        fields = [field for field in adapter.get("input_fields") or []
                  if isinstance(field, dict)]
        key = next((field for field in fields
                    if str(field.get("field_name") or "").lower().endswith("id")),
                   None)
        if key is None:
            continue
        for field in fields:
            if field is not key and field.get("required"):
                field["required"] = False
                changed += 1
    if changed and log is not None:
        log.write(f"[ok] step adapters: made {changed} delete field(s) optional")
    return adapters


def repair_aggregate_create_adapters(components, adapters, services, repositories,
                                     models, log=None):
    """Fall back to a plain create when an aggregate cannot consume its flags.

    A command surface may expose only the line fields of an aggregate create
    (`Order add --product-id --quantity ...`) while the service takes a named
    DTO (`OrderCreationData`) and the store creates `Order`. The bound method
    can never consume those flags, so the emitted command would always fail.
    Expose the entity's own plain create instead: it is the only create whose
    parameters the model can supply. The action name stays for the review
    trail; the adapter is pointed at the repository/service `create` method.
    """
    if not isinstance(adapters, list):
        return adapters
    from kernel.codegen import is_entity_type, unknown_model_fields

    all_methods = list(services or []) + list(repositories or [])
    index = _service_method_index(all_methods)
    entity_names = [m.get("name") for m in models or []
                    if isinstance(m, dict) and m.get("name")]
    models_by_name = {normalize(m.get("name")): m for m in models or []
                      if isinstance(m, dict) and m.get("name")}
    repo_by_entity = {}
    for repo in repositories or []:
        if isinstance(repo, dict) and repo.get("entity"):
            repo_by_entity.setdefault(normalize(repo["entity"]), repo)
    changed = 0
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None or not str(method.get("name") or "").startswith("create"):
            continue
        params = [p for p in method.get("params") or [] if isinstance(p, dict)]
        mapping_names = {
            normalize(p.get("name")) for p in params
            if p.get("name") and (
                _is_mapping_type(p.get("type"))
                or str(p.get("type") or "").strip().lower().startswith("list"))}
        targets = {
            normalize(f.get("target_param"))
            for f in adapter.get("input_fields") or []
            if isinstance(f, dict) and f.get("target_param")}
        # The aggregate can also be unusable while a scalar rides beside it:
        # `createOrderWithValidation(customer_id, order_items)` with
        # `--customer-id --product-ids` has one mapping target and one scalar,
        # but `product_ids` is not an OrderItem field. The checker's own
        # predicate decides, so this fallback and the readiness report agree.
        unknown = unknown_model_fields([adapter], services, repositories, models)
        # A single field carrying a list of entities (`--cart-items` into
        # `cart_items: list[OrderItem]`) cannot be assembled from scalar flags;
        # the CLI would construct one OrderItem with a `cart_items` keyword.
        param_types = {normalize(p.get("name")): p.get("type")
                       for p in params if isinstance(p, dict) and p.get("name")}
        whole_list = any(
            isinstance(field, dict)
            and normalize(field.get("field_name")) == normalize(field.get("target_param"))
            and "list" in str(param_types.get(normalize(field.get("target_param"))) or "").lower()
            and is_entity_type(param_types.get(normalize(field.get("target_param"))),
                               entity_names)
            for field in adapter.get("input_fields") or [])
        if not targets or (not unknown and not whole_list
                           and not targets <= mapping_names):
            continue
        returned = normalize(str(method.get("return_type") or ""))
        returned = returned.replace("models", "").replace("list[", "").replace("]", "")
        entity = next((name for key, name in models_by_name.items()
                       if key and (key in returned or returned in key)), None)
        if entity is None:
            owner = normalize(str(adapter.get("target_service") or ""))
            for suffix in ("repository", "service"):
                if owner.endswith(suffix):
                    owner = owner[:-len(suffix)]
                    break
            entity = models_by_name.get(owner)
        if entity is None:
            continue
        entity_name = entity.get("name")
        model_fields = {
            normalize(f.get("name")) for f in entity.get("fields") or []
            if isinstance(f, dict) and f.get("name")}
        exposed = {
            normalize(f.get("field_name"))
            for f in adapter.get("input_fields") or []
            if isinstance(f, dict) and f.get("field_name")}
        if exposed and exposed <= model_fields:
            continue
        repo = repo_by_entity.get(normalize(entity_name))
        candidates = []
        if repo is not None:
            for candidate in repo.get("methods") or []:
                if isinstance(candidate, dict) and \
                        normalize(candidate.get("name")) == "create":
                    candidates.append(
                        (repo.get("interface_name") or entity_name, candidate))
        for service in services or []:
            if not isinstance(service, dict):
                continue
            name = normalize(service.get("service_name") or "")
            if not name.endswith(normalize(entity_name)):
                continue
            for candidate in service.get("methods") or []:
                if isinstance(candidate, dict) and \
                        normalize(candidate.get("name")) == "create":
                    candidates.append((service.get("service_name"), candidate))
        if not candidates:
            continue
        owner, create = candidates[0]
        adapter["target_service"] = owner
        adapter["target_method"] = create.get("name")
        # Keep the scalar fields the plain create can actually consume; the
        # aggregate-only fields (a list of order items, a DTO) are dropped.
        plain_params = {
            normalize(param.get("name")): param
            for param in create.get("params") or []
            if isinstance(param, dict) and param.get("name")
        }
        kept = []
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            match = (plain_params.get(normalize(field.get("field_name")))
                     or plain_params.get(normalize(field.get("target_param"))))
            if match is None:
                continue
            kept.append({**field, "target_param": match["name"]})
        adapter["input_fields"] = kept
        adapter["_surface_retargeted"] = True
        changed += 1
        _prune_leaf_options(components, adapter)
    if changed and log is not None:
        log.write(
            f"[ok] step adapters: retargeted {changed} aggregate create "
            "adapter(s) to plain create")
    return adapters


def _prune_leaf_options(components, adapter):
    """Remove flags the retargeted adapter no longer reads."""
    if not isinstance(components, dict):
        return
    facade = components.get("facade")
    invocation = facade.get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return
    from kernel.codegen import bind_commands, bind_field, option_dest
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
    bindings, _ = bind_commands([adapter], invocation, COMMAND_VERB_STEMS)
    action = adapter.get("action_name")
    consumed = [
        field.get("flag") or field.get("field_name")
        for field in adapter.get("input_fields") or []
        if isinstance(field, dict)
        and (field.get("flag") or field.get("field_name"))
    ]
    for (command, sub), bound in bindings.items():
        if bound is None or bound[0] != action:
            continue
        leaf = _find_leaf(invocation, command, sub)
        if leaf is None:
            continue
        if not consumed:
            leaf["options"] = []
            continue
        leaf["options"] = [
            option for option in leaf.get("options") or []
            if isinstance(option, dict)
            and option_dest(option)
            and any(bind_field([option_dest(option)], source) == option_dest(option)
                    for source in consumed)
        ]


def repair_create_adapter_fields(adapters, services, models, log=None):
    """Expose every required model field a create adapter does not map.

    Adapters and persistence ports are written in different steps.  A port can
    correctly require `quantity` or `customer_id` while the adapter still maps
    only the visible scalar field, leaving the generated create to insert a
    NULL.  The model's NOT NULL fields are the authority; only plain create
    methods are extended, and only fields their signatures already accept.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    models_by_name = {}
    for model in models or []:
        if isinstance(model, dict) and model.get("name"):
            models_by_name[normalize(model["name"])] = model
    changed = 0
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None or not str(method.get("name") or "").startswith("create"):
            continue
        target = normalize(str(adapter.get("target_service") or ""))
        for suffix in ("repository", "service"):
            if target.endswith(suffix):
                target = target[:-len(suffix)]
                break
        model = models_by_name.get(target)
        if model is None:
            returned = normalize(str(method.get("return_type") or ""))
            returned = returned.replace("list[", "").replace("]", "")
            model = models_by_name.get(returned)
        if model is None:
            continue
        params = {normalize(p.get("name")): p for p in method.get("params") or []
                  if isinstance(p, dict) and p.get("name")}
        mapped = set()
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            for key in ("field_name", "target_param"):
                if field.get(key):
                    mapped.add(normalize(field[key]))
        for field in model.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            name = field["name"]
            if (field.get("primary_key") or field.get("nullable")
                    or normalize(name) not in params
                    or normalize(name) in mapped):
                continue
            declared = str(field.get("type") or "").strip().lower()
            if declared in ("bool", "boolean"):
                # Booleans usually have a false/default at the store; exposing
                # every one as a required create flag is not a NOT NULL fix.
                continue
            transform = "DIRECT"
            lookup = None
            if declared in ("int", "integer") and normalize(name).endswith("id"):
                transform = "LOOKUP_ID"
                base = name[:-3]
                lookup = base[:1].upper() + base[1:]
            elif declared in ("datetime", "date", "time", "datetime.datetime"):
                transform = "ISO_DATE"
            elif declared in ("decimal", "float", "money"):
                transform = "DECIMAL_TO_CENTS"
            adapter.setdefault("input_fields", []).append({
                "field_name": name,
                "target_param": name,
                "transform": transform,
                "lookup_entity": lookup,
                "required": True,
                "status": _field_status(field),
            })
            mapped.add(normalize(name))
            changed += 1
    if changed and log is not None:
        log.write(f"[ok] step adapters: added {changed} required create field(s)")
    return adapters


def repair_duplicate_adapters(adapters, log=None):
    """Keep one adapter per distinct action targeting one method.

    Repeated deterministic repairs can append the same action again with a
    `_2` suffix. The duplicate may lack fields the first one has, and the
    command binder can then choose the poorer copy. Target service and method
    plus the action name identify the call; two distinct commands may share a
    target method with different flag mappings (`reserve` vs `add`).
    """
    if not isinstance(adapters, list):
        return adapters
    groups = {}
    order = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        action = re.sub(r"_\d+$", "",
                        normalize(adapter.get("action_name") or ""))
        key = (
            action,
            normalize(adapter.get("target_service") or ""),
            normalize(adapter.get("target_method") or ""),
        )
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(adapter)
    kept = []
    removed = 0
    for key in order:
        candidates = groups[key]
        candidates.sort(
            key=lambda item: (len(item.get("input_fields") or []),
                              -len(str(item.get("action_name") or ""))),
            reverse=True)
        kept.append(candidates[0])
        removed += len(candidates) - 1
    if removed and log is not None:
        log.write(f"[ok] step adapters: removed {removed} duplicate adapter(s)")
    return kept


def repair_duplicate_action_adapters(adapters, log=None):
    """Keep one adapter per action name, preferring the matching target.

    A capability can be added twice under one action: `place_order` targeted
    both `validate_order_stock` and `place_order`.  The command binder can
    then pick the guard adapter, whose parameters do not include the action's
    required customer.  One action is one call; keep the adapter whose target
    method is named by the action, then the one with the most fields.
    """
    if not isinstance(adapters, list):
        return adapters
    groups = {}
    order = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        action = normalize(adapter.get("action_name") or "")
        if not action:
            continue
        if action not in groups:
            groups[action] = []
            order.append(action)
        groups[action].append(adapter)
    kept = []
    removed = 0
    for action in order:
        candidates = groups[action]
        if len(candidates) == 1:
            kept.append(candidates[0])
            continue
        candidates.sort(
            key=lambda item: (
                normalize(str(item.get("target_method") or "")) == action,
                normalize(str(item.get("target_method") or "")) in action
                or action in normalize(str(item.get("target_method") or "")),
                len(item.get("input_fields") or []),
            ),
            reverse=True)
        kept.append(candidates[0])
        removed += len(candidates) - 1
    # Keep adapters without an action name untouched.
    kept.extend(adapter for adapter in adapters
                if isinstance(adapter, dict)
                and not normalize(adapter.get("action_name") or ""))
    if removed and log is not None:
        log.write(f"[ok] step adapters: removed {removed} duplicate action adapter(s)")
    return kept


def repair_adapter_missing_params(adapters, services, models, log=None,
                                  repositories=None):
    """Expose a required method parameter the adapter never mapped.

    A custom create such as `create_audit_log` can gain a required `timestamp`
    parameter from the description while the adapter still lists only the
    original fields. The CLI then has no flag, the create inserts NULL, and
    acceptance fails at the store. The parameter and the model field are both
    authoritative; this adds the missing direct mapping, and the existing
    flag repair exposes it on the surface.
    """
    if not isinstance(adapters, list) or not isinstance(services, list):
        return adapters
    index = _service_method_index(
        list(services) + list(repositories or ()))
    model_fields = {}
    for model in models or ():
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        model_fields[normalize(model["name"])] = {
            normalize(field.get("name")): field
            for field in model.get("fields") or ()
            if isinstance(field, dict) and field.get("name")
        }
    added = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        holder = adapter.get("target_service")
        base = normalize(holder or "")
        for suffix in ("repository", "service"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        method_params = {
            normalize(param.get("name")): param.get("name")
            for param in method.get("params") or []
            if isinstance(param, dict) and param.get("name")
        }
        retargeted = []
        for field_entry in adapter.get("input_fields") or []:
            if not isinstance(field_entry, dict):
                continue
            field_name = normalize(field_entry.get("field_name") or "")
            if not field_name:
                continue
            match = method_params.get(field_name)
            if match is not None:
                if field_entry.get("target_param") != match:
                    field_entry["target_param"] = match
                    retargeted.append(f"{field_entry.get('field_name')}->{match}")
                continue
            # `line_id`/`document_id` name the record itself even though the
            # repository primary key is plain `id`. Do not pass them through
            # as method parameters; bind them to the identity field.
            if "id" in method_params and field_name.endswith("id"):
                prefix = field_name[:-2]
                if prefix and (base == prefix or base.endswith(prefix)):
                    field_entry["target_param"] = "id"
                    field_entry["lookup_entity"] = (
                        field_entry.get("lookup_entity")
                        or adapter.get("target_entity")
                        or base)
                    field_entry["transform"] = "LOOKUP_ID"
                    retargeted.append(f"{field_entry.get('field_name')}->id")
        if retargeted and log is not None:
            log.write(
                f"[ok] step adapters: retargeted {adapter.get('action_name')} "
                f"field(s) {', '.join(retargeted[:6])}")
        from kernel.codegen import classify_crud
        if classify_crud(method.get("name") or "") not in ("create", "update"):
            continue
        fields = model_fields.get(base) or {}
        if not fields:
            continue
        present = {
            normalize(field.get("target_param") or field.get("field_name") or "")
            for field in adapter.get("input_fields") or ()
            if isinstance(field, dict)
        }
        for param in method.get("params") or ():
            if not isinstance(param, dict) or not param.get("name"):
                continue
            name = param["name"]
            if normalize(name) in present:
                continue
            field = fields.get(normalize(name))
            if field is None:
                continue
            foreign = field.get("foreign_key")
            adapter.setdefault("input_fields", []).append({
                "field_name": name,
                "target_param": name,
                "transform": "LOOKUP_ID" if isinstance(foreign, dict) else "DIRECT",
                "lookup_entity": foreign.get("target_entity") if isinstance(foreign, dict) else None,
                "required": field.get("nullable") is False,
            })
            present.add(normalize(name))
            added.append(f"{adapter.get('action_name')}.{name}")
    if added and log is not None:
        log.write(
            f"[ok] step adapters: added {len(added)} missing method parameter(s) "
            f"to adapters: {', '.join(added[:8])}"
        )
    return adapters


def repair_missing_adapter_flags(components, adapters, services, models, log):
    """Add an optional CLI flag for every required adapter field it lacks.

    The surface step and the adapter step are generated independently. An
    adapter can require a value the surface never declares (`stock_qty` with
    only `--sku --name --category --price`, or `customer_id` on a search
    leaf), and then the command parses and can never invoke its method. The
    field name and the method's parameter type are already documented; this
    repair exposes them as an optional flag on every leaf that binds the
    action. It adds no value the documents do not already require: the
    adapter names the field, the method names its type.
    """
    if not isinstance(components, dict) or not isinstance(adapters, list):
        return components
    facade = components.get("facade")
    if not isinstance(facade, dict):
        return components
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return components
    from kernel.codegen import bind_commands
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS

    bindings, _unmapped = bind_commands(adapters, invocation, COMMAND_VERB_STEMS)
    by_name = {a.get("action_name"): a for a in adapters
               if isinstance(a, dict) and a.get("action_name")}
    index = _service_method_index(services)
    for (command, sub), bound in bindings.items():
        if bound is None:
            continue
        action_name = bound[0]
        adapter = by_name.get(action_name)
        if adapter is None:
            continue
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        ptypes = {normalize(p.get("name")): p.get("type")
                  for p in method.get("params") or []
                  if isinstance(p, dict) and p.get("name")}
        leaf = _find_leaf(invocation, command, sub)
        if leaf is None:
            continue
        dests = [dest for dest in
                 (option_dest(option) for option in leaf.get("options") or [])
                 if dest]
        for field_entry in adapter.get("input_fields") or []:
            if not isinstance(field_entry, dict):
                continue
            field_name = field_entry.get("field_name")
            if not isinstance(field_name, str) or not field_name.strip():
                continue
            if not field_entry.get("required"):
                continue
            # A primary-key field named simply `id` is not supplied by
            # `--category-id`: containment would hide the missing key and the
            # update would search on the wrong field. Only an exact `--id`
            # flag satisfies it.
            if normalize(field_name) == "id":
                if "id" in {normalize(dest) for dest in dests}:
                    continue
            elif bind_field(dests, field_name) is not None:
                continue
            option_type = _option_type(ptypes.get(normalize(field_name)))
            option = {
                "name": "--" + field_name.replace("_", "-"),
                "short": None,
                "type": option_type,
                "required": False,
                "default": None,
            }
            options = leaf.get("options")
            if not isinstance(options, list):
                options = []
                leaf["options"] = options
            options.append(option)
            dests.append(option_dest(option))
            if log is not None:
                log.write(
                    f"[ok] step adapters: {command} {sub or ''} lacked "
                    f"'--{field_name.replace('_', '-')}' required by "
                    f"'{action_name}' — added as {option_type}"
                )
    return components


# Boolean selectors whose name only narrows a result set; the remaining
# noun is what has to meet the filter method's parameter (`available-only`
# meets `min_available_copies`).
SELECTOR_STOPWORDS = frozenset({"only", "all", "is", "has", "with", "show"})


def repair_missing_filter_actions(components, adapters, services, models, log):
    """Wire a boolean selector to a one-parameter filter on the same service.

    A requirements line can say ``book list [--available-only]`` while the
    adapter document only contains the unfiltered ``read_all_books`` call and
    the filter method ``filter_books_by_available_copies(min_available_copies)``.
    The flag then parses and is ignored. When the selector's noun occurs in
    exactly that method's parameter, the action is grounded on both documents:
    it selects the filter, and ``BOOL_TO_ONE`` supplies the minimum count the
    selector means. A selector with no same-service parameter match (such as a
    bare ``--author`` whose method lives on another service) is left for the
    human surface review, not guessed.
    """
    if (not isinstance(components, dict) or not isinstance(adapters, list)
            or not isinstance(services, list)):
        return adapters
    facade = components.get("facade")
    invocation = (facade or {}).get("invocation") if isinstance(facade, dict) else None
    if not isinstance(invocation, dict):
        return adapters
    from kernel.codegen import bind_commands
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS

    bindings, _unmapped = bind_commands(adapters, invocation, COMMAND_VERB_STEMS)
    by_name = {a.get("action_name"): a for a in adapters
               if isinstance(a, dict) and a.get("action_name")}
    index = _service_method_index(services)
    existing_targets = {
        (normalize(a.get("target_service")), normalize(a.get("target_method")))
        for a in adapters
        if isinstance(a, dict) and a.get("action_name")
        and _adapter_fields_are_parameters(a, index)
    }
    for (command, sub), bound in sorted(bindings.items(), key=lambda item: str(item[0])):
        if bound is None:
            continue
        adapter = by_name.get(bound[0])
        if adapter is None:
            continue
        base_method = _resolve_adapter_method(adapter, index)
        if base_method is None or base_method.get("params"):
            continue
        service_name = adapter.get("target_service")
        methods = index.get(normalize(service_name), {})
        leaf = _find_leaf(invocation, command, sub)
        if leaf is None:
            continue
        dests = [dest for dest in
                 (option_dest(option) for option in leaf.get("options") or [])
                 if dest]
        for option in leaf.get("options") or []:
            if not isinstance(option, dict) or option.get("type") != "bool":
                continue
            dest = option_dest(option)
            if not dest:
                continue
            if _selector_already_consumed(adapters, dest):
                continue
            tokens = {word for word in re.findall(r"[a-z0-9]+", dest.lower())
                      if word not in SELECTOR_STOPWORDS}
            if not tokens:
                continue
            match = _filter_method_for(service_name, methods, tokens,
                                       existing_targets, base_method)
            if match is None:
                continue
            method_name, method = match
            param = method["params"][0]["name"]
            action_name = method_name
            while action_name in by_name:
                action_name += "_filter"
            action = {
                "action_name": action_name,
                "target_service": service_name,
                "target_method": method_name,
                "input_fields": [{
                    "field_name": param,
                    "flag": dest,
                    "target_param": param,
                    "transform": "BOOL_TO_ONE",
                    "lookup_entity": None,
                    "required": False,
                }],
            }
            adapters.append(action)
            by_name[action_name] = action
            existing_targets.add((normalize(service_name), normalize(method_name)))
            if log is not None:
                log.write(
                    f"[ok] step adapters: {command} {sub or ''} selector "
                    f"'--{dest.replace('_', '-')}' has no action — wired to "
                    f"{service_name}.{method_name} as BOOL_TO_ONE"
                )
            break
    return adapters


def _adapter_fields_are_parameters(adapter, index):
    """True when every field on the action names a target-method parameter."""
    method = _resolve_adapter_method(adapter, index)
    if method is None:
        return False
    params = {p.get("name") for p in method.get("params") or []
              if isinstance(p, dict) and isinstance(p.get("name"), str)}
    fields = [f for f in adapter.get("input_fields") or []
              if isinstance(f, dict) and f.get("field_name")]
    return bool(fields) and all(f["field_name"] in params for f in fields)


def _selector_already_consumed(adapters, dest):
    """True when any adapter field already binds this selector dest."""
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            source = field.get("flag") or field.get("field_name")
            if isinstance(source, str) and bind_field([dest], source) == dest:
                return True
    return False


def _filter_method_for(service, methods, tokens, existing_targets, base_method):
    """The first one-parameter filter method whose parameter matches tokens."""
    prefixes = ("filter", "find", "search", "list")
    for method_name, method in sorted(methods.items()):
        if method is base_method or not isinstance(method, dict):
            continue
        if not method_name.startswith(prefixes):
            continue
        params = [p for p in method.get("params") or []
                  if isinstance(p, dict) and isinstance(p.get("name"), str)]
        if len(params) != 1:
            continue
        if (normalize(service), normalize(method.get("name"))) in existing_targets:
            continue
        param_tokens = set(re.findall(r"[a-z0-9]+", params[0]["name"].lower()))
        if param_tokens & set(tokens):
            return method.get("name"), method
    return None


def _option_type(ptype):
    """A CLI option type for a documented parameter type, defaulting to str."""
    text = str(ptype or "").strip().lower()
    text = re.sub(r"optional\[|\]|list\[|union\[|\s+", "", text)
    for spelling, option_type in (
            ("bool", "bool"), ("boolean", "bool"),
            ("int", "int"), ("integer", "int"),
            ("float", "float"), ("decimal", "float"),
            ("str", "str"), ("string", "str"), ("text", "str"),
    ):
        if text == spelling or text.startswith(spelling):
            return option_type
    return "str"


# --- an entity-targeted field spelled like the flag, not the model field -----

# Transforms that carry unit evidence: DECIMAL_TO_CENTS turns flag dollars
# into model cents, LOOKUP_ID turns a flag value into a foreign-key id. A
# field renamed under either keeps its meaning — the value was already that
# unit. DIRECT carries no unit evidence (flag `amount` in dollars into a
# cents field would silently change money), so it is never renamed.
RENAMEABLE_TRANSFORMS = frozenset({"DECIMAL_TO_CENTS", "LOOKUP_ID"})


def repair_adapter_field_names(adapters, services, models, log):
    """Rename an entity-targeted field to the model field it uniquely contains.

    The generator builds `Model(**fields)`, so a field targeting an entity
    parameter must spell a declared model field — yet adapters are written
    from the command line outward and spell flag names (`amount` for
    `amount_cents`, `category` for `category_id`). When the spelling is
    contained in exactly one model field, no sibling already holds that name,
    and the transform proves the units, the rename is grounded on all three
    sides. Anything else — DIRECT transforms, ambiguous or colliding names,
    unresolvable methods — is left for the retry and the probe.
    """
    if not isinstance(adapters, list):
        return adapters
    index = _service_method_index(services)
    model_fields = {}
    for model in models or []:
        if isinstance(model, dict) and model.get("name"):
            model_fields[normalize(model["name"])] = [
                f.get("name") for f in model.get("fields") or []
                if isinstance(f, dict) and f.get("name")
            ]
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        action = adapter.get("action_name")
        method = _resolve_adapter_method(adapter, index)
        if method is None:
            continue
        ptypes = {normalize(p.get("name")): p.get("type")
                  for p in method.get("params") or []
                  if isinstance(p, dict) and p.get("name")}
        for field_entry in adapter.get("input_fields") or []:
            if not isinstance(field_entry, dict):
                continue
            renamed = _rename_to_model_field(
                adapter, field_entry, ptypes, model_fields)
            if renamed is not None and log is not None:
                old, new = renamed
                log.write(
                    f"[ok] step adapters: {action}.{old} targets an entity but "
                    f"spells no model field — renamed to '{new}'"
                )
    return adapters


def _rename_to_model_field(adapter, field_entry, ptypes, model_fields):
    """The `(old, new)` spelling fix for one field, or None to leave it."""
    field_name = field_entry.get("field_name")
    target = field_entry.get("target_param")
    if not isinstance(field_name, str) or not isinstance(target, str):
        return None
    ptype = ptypes.get(normalize(target))
    # A scalar parameter is its own target: the adapter field is the value
    # passed to the method, so the method's parameter spelling is the
    # canonical name (`--budget` -> `monthly_budget`). Mapping parameters are
    # left to the entity rename below.
    if not is_mapping_type(ptype) and normalize(field_name) != normalize(target) \
            and normalize(field_name) in normalize(target):
        field_entry["field_name"] = target
        return field_name, target
    entity = _entity_of(ptype, model_fields)
    if entity is None and is_mapping_type(ptype):
        # `update(id, data: dict[str, any])` carries the entity only in the
        # service name (`CategoryRepository`), not in the mapping's type.
        owner = normalize(adapter.get("target_service") or "")
        matches = [name for name in model_fields if owner.startswith(name)]
        if len(matches) == 1:
            entity = matches[0]
    if entity is None:
        return None
    fields = model_fields[entity]
    if normalize(field_name) in {normalize(name) for name in fields}:
        return None
    transform = field_entry.get("transform")
    if transform not in RENAMEABLE_TRANSFORMS and transform != "DIRECT":
        return None
    # Forward containment only: the flag abbreviates the model field
    # (`amount` in `amount_cents`). The reverse (`id` in `author_id`) matches
    # a different concept sharing a suffix — renaming `author_id` to `id`
    # silently repoints an author reference at the record itself — so it is
    # never a rename, however unique.
    candidates = [name for name in fields
                  if normalize(field_name) in normalize(name)]
    if len(candidates) != 1:
        return None
    if transform == "DIRECT":
        # DIRECT carries no unit evidence. A qualifier that changes the
        # concept (`budget` -> `monthly_budget`) is still grounded by the
        # field's own name; a unit or identity suffix (`amount` ->
        # `amount_cents`, `author` -> `author_id`) is not, because the flag's
        # value may use the other unit.
        extra = normalize(candidates[0]).replace(normalize(field_name), "")
        if any(marker in extra for marker in (
                "cent", "id", "date", "time", "price", "amount", "cost",
                "quantity", "count")):
            return None
    if any(isinstance(other, dict) and other is not field_entry
           and normalize(other.get("field_name")) == normalize(candidates[0])
           for other in adapter.get("input_fields") or []):
        return None
    field_entry["field_name"] = candidates[0]
    return field_name, candidates[0]


def _entity_of(ptype, model_fields):
    """The normalized entity a type spelling names, or None."""
    if not isinstance(ptype, str):
        return None
    tokens = {normalize(token) for token in ptype.replace("[", " ").replace("]", " ").split()}
    for entity in model_fields:
        if entity in tokens:
            return entity
    return None
