"""Code-generation planning shared by the generator and its tests: import this.

A method body is decided in exactly one place. `plan_method` maps a contract
method plus its pattern_matches entry to a `(strategy, detail)` pair:

- `"crud:<kind>"` — mechanical in-memory implementation. Kinds: `create`,
  `read_one`, `read_all`, `update`, `delete`, `filter`. Reached two ways: the
  tie-breaker says so (`effective_directive` returns `pattern STANDARD_CRUD`,
  `READ_ALL`, `FILTER_BY_FIELD`, or a `rule`), or — when step F never saw the
  method (no entry at all) — the name alone is unambiguous.
- `"stub"` — anything else (aggregates, guards, exports, gaps, open ties).
  The generator emits `raise NotImplementedError` with the directive and the
  refusal reason in the docstring, never an invented body. A stub is a
  work order for the LLM pass, not a defect.

`MODEL_TYPES` maps the closed model-type vocabulary to Python spellings;
anything else passes through verbatim when it looks like a reference
(`Optional[`, `List[`, a declared entity) and becomes `Any` otherwise, so an
unknown spelling is visible in the signature rather than guessed at.
"""

from kernel import tie_rules
from kernel.consistency.naming import normalize, strip_role_suffix

import re

MODEL_TYPES = {
    "int": "int",
    "str": "str",
    "bool": "bool",
    "dict": "Dict[str, Any]",
    "string": "str",
    "boolean": "bool",
    "decimal": "Decimal",
    "datetime": "datetime.datetime",
    "date": "datetime.date",
    "text": "str",
    "float": "float",
}

# Method-name prefixes with an unambiguous mechanical reading. `get`/`find`
# are deliberately absent: `get_monthly_spending` aggregates while
# `get_product_by_id` reads, and a prefix rule cannot tell them apart — those
# stay stubs unless their pattern entry says otherwise.
CREATE_PREFIXES = ("create", "add", "insert", "save", "register", "make", "new", "record")
READ_ONE_MARKERS = ("readone", "byid", "byemail", "byname", "bysku", "byisbn", "bycode")
READ_ALL_PREFIXES = ("readall", "getall", "findall", "listall", "browseall",
                     "list", "browse")
UPDATE_PREFIXES = ("update", "edit")
DELETE_PREFIXES = ("delete", "remove", "drop", "destroy")
FILTER_PREFIXES = ("find", "filter", "search", "query", "history")

MECHANICAL_PATTERNS = frozenset({"STANDARD_CRUD", "READ_ALL", "FILTER_BY_FIELD"})


def sanitize(identifier, fallback="unnamed"):
    """A valid Python identifier for any name string, or `fallback`."""
    cleaned = "".join(
        character if character.isalnum() or character == "_" else "_"
        for character in str(identifier or "")
    ).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned or fallback


def map_type(spelling, entity_names=()):
    """A Python type spelling for a model or parameter type string."""
    if not isinstance(spelling, str) or not spelling.strip():
        return "Any"
    text = spelling.strip()
    # Service contracts sometimes spell an entity as `models.Expense` rather
    # than `Expense`.  The namespace is a rendering detail, not a different
    # type; leaving it on made `map_type` fall through to `Any`, so a
    # read-by-id delegation could not tell one repository's return from
    # another's.
    text = re.sub(r"\bmodels\.", "", text)
    lowered = text.lower()
    if lowered in MODEL_TYPES:
        return MODEL_TYPES[lowered]
    if lowered in ("none", "null", "void", "nonetype"):
        return "None"
    optional = re.fullmatch(r"(?i)optional\[(.+)\]", text)
    if optional:
        return f"Optional[{map_type(optional.group(1), entity_names)}]"
    if "|" in text:
        return " | ".join(
            map_type(part.strip(), entity_names) for part in text.split("|"))
    known = {normalize(name) for name in entity_names}
    bare = normalize(text.split("[", 1)[0].split("|", 1)[0])
    if text[:1].isupper() or "[" in text or "|" in text or "optional" in lowered:
        if bare and (not known or bare in known or "[" in text or "|" in text
                     or "optional" in lowered or text[:1].isupper()):
            return text
    return "Any"


def _name_words(name):
    """Lower-case words in a camelCase or snake_case name."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or ""))
    return [normalize(part) for part in re.split(r"[^A-Za-z0-9]+", text)
            if part]


def _is_range_suffix(field, remainder):
    """True when a range remainder names a complete field or word suffix.

    `min_age` against `stage` is not a range on `stage`: `age` is only a
    substring. `start_date` against `expense_date` is, because `date` is a
    whole word of the field name.
    """
    field_name = normalize(field)
    if field_name == remainder:
        return True
    remainder_words = _name_words(remainder)
    field_words = _name_words(field)
    return bool(remainder_words) and len(remainder_words) <= len(field_words) \
        and field_words[-len(remainder_words):] == remainder_words


def match_param(field_names, param):
    """Map a filter parameter to `(field, operator)` or None.

    The single definition of the rule; `codegen_store_template` carries a
    twin beside its user so generated programs stay dependency-free.
    Exact normalized equality is `eq`; a `start_`/`from_`/`min_` prefix is
    `ge` and an `end_`/`to_`/`max_` prefix is `le` against the field
    containing the remainder (`start_date` filters `expense_date`,
    `min_available_copies` filters `available_copies`). A remainder matching
    several fields refuses — first-match-wins would silently filter the
    wrong field. Finally a `<x>_id` parameter names the entity's own `id`
    (`author_id` reads `Author.id`) when nothing else claimed it.
    """
    wanted = normalize(param or "")
    if not wanted:
        return None
    for field in field_names:
        if normalize(field) == wanted:
            return (field, "eq")
    for prefix, operator in (("start", "ge"), ("from", "ge"),
                             ("end", "le"), ("to", "le"),
                             ("min", "ge"), ("max", "le"),
                             ("below", "lt"), ("under", "lt")):
        if wanted.startswith(prefix) and len(wanted) > len(prefix):
            rest = wanted[len(prefix):]
            candidates = [field for field in field_names
                          if rest and _is_range_suffix(field, rest)]
            if len(candidates) == 1:
                return (candidates[0], operator)
    raw = str(param or "").strip().lower()
    if raw.endswith("_id") and len(raw) > 3:
        for field in field_names:
            if normalize(field) == "id":
                return (field, "eq")
    return None


def match_alternatives(field_names, param):
    """Field mappings for an `a_or_b` parameter, or None when not all map.

    `book_id_or_isbn` resolves to `[("id", "eq"), ("isbn", "eq")]`: each
    part must map to a distinct equality criterion, so a lookup can scan
    every alternative and stay exact. Anything less — a part mapping
    nothing, a part wanting a range, two parts collapsing to one field —
    is not mechanical and refuses.
    """
    parts = re.split(r"(?i)_or_", str(param or ""))
    if len(parts) < 2 or any(not part.strip() for part in parts):
        return None
    unique = []
    for part in parts:
        matched = match_param(field_names, part.strip())
        if matched is None or matched[1] != "eq":
            return None
        if matched not in unique:
            unique.append(matched)
    return unique if len(unique) >= 2 else None


def is_entity_type(text, entity_names):
    """True when a type spelling names a declared entity (unwrapping generics)."""
    if not isinstance(text, str):
        return False
    known = {normalize(name) for name in entity_names}
    tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    return any(normalize(token) in known for token in tokens)


MAPPING_TARGET = "__mapping__:"


def mapping_entity(target):
    """The entity a mapping target names, or None for a scalar target."""
    if isinstance(target, str) and target.startswith(MAPPING_TARGET):
        return target[len(MAPPING_TARGET):] or None
    return None


def is_mapping_target(target):
    return isinstance(target, str) and target.startswith(MAPPING_TARGET)


def is_mapping_type(text):
    """True when a parameter type spells a dict/mapping of values.

    An update method may take `data: dict[str, any]`: the adapter's fields
    name the keys of that mapping, not parameters of the method. The CLI
    groups them into one dict and the repository merges it into its patch.
    """
    if not isinstance(text, str):
        return False
    lowered = text.strip().lower()
    return (lowered.startswith(("dict", "mapping", "map["))
            or "dict[" in lowered or "mapping[" in lowered)


def is_dto_type(text):
    """True for a named request/DTO type carried as a field mapping.

    `OrderCreationData` and `OrderCreateRequest` are not Python `dict`
    spellings, but adapters still target their members as keys of one value.
    A command that exposes those members must group them, exactly as it does
    for a plain mapping; a named aggregate is not a scalar string.
    """
    if not isinstance(text, str):
        return False
    return normalize(text).endswith(("data", "request", "input", "dto", "payload"))


def classify_crud(method_name):
    """The mechanical CRUD kind of a method name, or None when ambiguous.

    Read-all markers are whole prefixes or whole words, never substrings:
    `get_small_businesses` is not an `all` read and `blacklist_user` is not a
    `list` read. A false read-all would return every record instead of the
    filtered set the name asks for.
    """
    name = normalize(method_name or "")
    if not name:
        return None
    if name.startswith(CREATE_PREFIXES):
        return "create"
    if name.startswith(UPDATE_PREFIXES):
        return "update"
    if name.startswith(DELETE_PREFIXES):
        return "delete"
    if any(marker in name for marker in READ_ONE_MARKERS):
        return "read_one"
    if name.startswith(FILTER_PREFIXES):
        return "filter"
    words = _name_words(method_name)
    if name.startswith(READ_ALL_PREFIXES) \
            or (words and words[0] in ("all", "list", "browse")) \
            or (words and "all" in words and words[0] in (
                "read", "get", "find", "list", "browse", "search")):
        return "read_all"
    return None


PAGINATION_PAGE_NAMES = frozenset({
    "page", "pagenumber", "pagenum", "pageindex", "pageno",
})
PAGINATION_SIZE_NAMES = frozenset({
    "pagesize", "perpage", "pagecount", "limit",
})


def pagination_params(method):
    """`(page_name, size_name)` when the method takes a page pair.

    Pagination is a signature fact, not a pattern claim: `read_all_paginated`
    may have been classified as a one-record read because its declared return
    is a page DTO rather than a list. The emitter can still write the paged
    read from the parameters and the entity.
    """
    names = [param.get("name") for param in (method or {}).get("params") or []
             if isinstance(param, dict) and isinstance(param.get("name"), str)]
    page = next((name for name in names
                 if normalize(name) in PAGINATION_PAGE_NAMES), None)
    size = next((name for name in names
                 if normalize(name) in PAGINATION_SIZE_NAMES), None)
    if page is None or size is None:
        return None
    return page, size


def plan_method(method, entry, entity_names=()):
    """Return `(strategy, detail)` for one contract method.

    `method` is the service_contracts/persistence_ports method object, `entry`
    its pattern_matches entry or None when step F never saw it. Detail is the
    CRUD kind, the rule id, or the stub reason — everything the emitter needs,
    nothing it must re-derive.
    """
    method = method if isinstance(method, dict) else {}
    name = method.get("name") if isinstance(method.get("name"), str) else ""
    pagination = pagination_params(method)
    if pagination is not None and normalize(name).startswith(
            ("readall", "list", "find", "search", "getall", "browse")):
        return ("crud:paginate",
                f"page parameters {pagination[0]}/{pagination[1]}")
    if normalize(name).startswith("record"):
        return ("crud:create", "record verb")
    if entry is not None:
        kind, payload = tie_rules.effective_directive(entry)
        if kind == "pattern":
            crud = classify_crud(name)
            if crud == "filter" and not _has_params(method):
                # A filter with no parameters filters nothing: `find_active`
                # with no status argument emitted a body returning every
                # record, silently dropping the constraint the name states.
                return ("stub", f"pattern {payload}: filter with no parameters filters nothing")
            if payload == "READ_ONE_BY_ID":
                # One record by its key: scalar parameters and an entity
                # return are the whole claim, whatever the method is called.
                if _shape_crud(method, entity_names) == "read_one":
                    return ("crud:read_one", payload)
                return ("stub", "pattern READ_ONE_BY_ID: needs scalar key "
                                "parameters and an entity return")
            if payload in MECHANICAL_PATTERNS and crud is not None:
                return (f"crud:{crud}", payload)
            if payload in ("FILTER_BY_FIELD", "FILTER_WITH_PAGINATION"):
                # Both patterns describe a filtered read; when the signature
                # is exactly that (list return, scalar-only parameters) the
                # filter body is the whole method. Pagination parameters
                # (limit, offset, order_by) match no field and the emitter
                # refuses those bodies loudly, so nothing is dropped here.
                shape = _filter_by_shape(method, entity_names)
                if shape is not None:
                    return (f"crud:{shape}", f"{payload}: by parameter shape")
            return ("stub", f"pattern {payload}: no mechanical reading")
        if kind == "rule":
            crud = classify_crud(name)
            if crud == "filter" and not _has_params(method):
                return ("stub", f"rule {payload}: filter with no parameters filters nothing")
            if crud is not None:
                return (f"crud:{crud}", payload)
            return ("stub", f"rule {payload}: method needs custom logic")
        if kind == "llm-gap":
            # A refused claim is about the claim, not the signature: a gap
            # refusing AGGREGATE for an entity return still reads as the
            # unique lookup its parameters describe (UNIQUE scopes read
            # exactly the read_one body). List returns stay refused — a
            # collection claim dismissed is not a filter earned. An
            # `update` name is stronger than a shape guess: a gap on
            # `BudgetRepository.update(category_id, month, new_limit)`
            # must not emit a read that searches for the new limit.
            if classify_crud(name) == "update":
                return ("crud:update", _gap_reason(entry, payload))
            if _shape_crud(method, entity_names) == "read_one":
                return ("crud:read_one",
                        f"{_gap_reason(entry, payload)}; read-one by parameter shape")
            return ("stub", _gap_reason(entry, payload))
        return ("stub", _tie_reason(payload))
    crud = classify_crud(name)
    if crud == "filter" and not _has_params(method):
        return ("stub", "no pattern entry and a filter with no parameters")
    if crud is not None:
        return (f"crud:{crud}", "name-only: step F never saw this method")
    shape = _shape_crud(method, entity_names)
    if shape is not None:
        return (f"crud:{shape}",
                "name-only: step F never saw this method; by parameter shape")
    return ("stub", "no pattern entry and an ambiguous method name")


def _has_params(method):
    """True when the method declares at least one parameter."""
    return bool([p for p in (method.get("params") or []) if isinstance(p, dict)])


def _filter_by_shape(method, entity_names):
    """crud 'filter' from parameter shape, when the name says nothing.

    A FILTER_BY_FIELD method named `read_expenses_by_category` fails every
    name prefix yet describes a filter exactly: it returns a list and takes
    only scalar parameters, which `_select_body` turns into criteria (a
    parameter matching no field raises loudly at runtime instead of
    filtering wrong). Entity-typed parameters disqualify — that shape is a
    create/update carrying a record, not a filter over scalars.
    """
    if _shape_crud(method, entity_names) == "filter":
        return "filter"
    return None


def _shape_crud(method, entity_names):
    """`filter`, `read_one`, or None from parameter shape alone.

    List-of-entity returns with scalar-only parameters are filters;
    single-entity returns with scalar-only parameters are unique lookups
    (`read_budget_by_category_and_month` over a UNIQUE scope reads exactly
    the read_one body: criteria plus a loud complaint unless one record
    matches). Anything carrying a record, taking nothing, or returning
    nothing shaped is not a query shape at all.
    """
    params = [p for p in (method.get("params") or []) if isinstance(p, dict)]
    if not params:
        return None
    for param in params:
        if is_entity_type(param.get("type"), entity_names):
            return None
    returns = (method.get("return_type") or "")
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    entity = next((name for name in entity_names
                   if isinstance(name, str) and normalize(name) in words
                   and normalize(name) not in ("list", "dict", "optional",
                                               "none")), None)
    if entity is None:
        return None
    if "list" in words:
        return "filter"
    return "read_one"


def _gap_reason(entry, payload):
    gap = (entry or {}).get("pattern_id")
    claimed = (payload or {}).get("claimed_pattern_id")
    rejection = (payload or {}).get("rejection")
    if claimed:
        return f"gap {gap}: {claimed} refused ({rejection})"
    return f"gap {gap}: no pattern covers this method"


def _tie_reason(payload):
    candidates = payload.get("candidates") if isinstance(payload, dict) else None
    if candidates:
        return f"open tie between {' and '.join(candidates)}: review skipped"
    return "unclassifiable match entry"


def canon_tokens(text):
    """Lowercased `_`/`-`-separated tokens with CLI date synonyms folded.

    `--from-date` and `--start-date` name the same bound: leading `from`
    becomes `start` and leading `to` becomes `end`. Only the first token is
    folded, so `total` and `tomorrow` are untouched.
    """
    tokens = [t for t in re.split(r"[_-]+", str(text or "").lower()) if t]
    if tokens and tokens[0] == "from":
        tokens[0] = "start"
    if tokens and tokens[0] == "to":
        tokens[0] = "end"
    return tokens


def bind_field(dests, field):
    """An option dest for an adapter field: exact match, else unique containment.

    CLI flags abbreviate (`--price` for `price_cents`, `--category` for
    `category_id`, `--from-date` for `start_date`); containment in either
    direction resolves those, and an ambiguous or absent match is None.
    When several containments match, the longest one wins: `category` is a
    better spelling of `category_id` than the generic `id` suffix.
    """
    wanted = "".join(canon_tokens(field))
    if not wanted:
        return None
    flats = {d: "".join(canon_tokens(d)) for d in dests}
    exact = [d for d, flat in flats.items() if flat == wanted]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    fuzzy = [d for d, flat in flats.items()
             if flat and (flat in wanted or wanted in flat)]
    if not fuzzy:
        return None
    # When the field is a fragment of several dests, no dest names it:
    # `date` is not more `start_date` than `end_date`.  Longest-wins only
    # settles the other direction, where one dest is a better abbreviation
    # of the field (`category` over `id` for `category_id`).
    if len(fuzzy) > 1 and all(wanted in flats[d] for d in fuzzy):
        return None
    fuzzy.sort(key=lambda d: len(flats[d]), reverse=True)
    if len(fuzzy) > 1 and len(flats[fuzzy[0]]) == len(flats[fuzzy[1]]):
        return None
    return fuzzy[0]


def surface_dests(invocation):
    """Every CLI option dest on the surface (global, command and subcommand)."""
    dests = []
    if not isinstance(invocation, dict):
        return dests

    def gather(options):
        if isinstance(options, list):
            for option in options:
                dest = option_dest(option)
                if dest:
                    dests.append(dest)

    gather(invocation.get("positional"))
    gather(invocation.get("options"))
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict):
            continue
        gather(command.get("options"))
        for sub in command.get("subcommands") or []:
            if isinstance(sub, dict):
                gather(sub.get("options"))
    return dests


def option_dest(option):
    """The argparse dest for one option object, or None when it has none."""
    if not isinstance(option, dict):
        return None
    raw = (option.get("name") or option.get("short") or "").strip()
    if not raw.startswith("-"):
        raw = "--" + raw if raw else ""
    if not raw or raw.lstrip("-").lower() in ("help", "version"):
        return None
    return sanitize(raw.lstrip("-").replace("-", "_"), "opt")


def uncovered_required_fields(adapters, invocation):
    """Required adapter fields no CLI flag can supply, as `(action, field)`.

    A command the surface omits is `missing_command`; a *flag* it omits while
    an adapter requires the value strands the action: the CLI parses but can
    never invoke it. Optional fields are excluded — omitting those is correct.
    """
    if not isinstance(adapters, list):
        return []
    dests = surface_dests(invocation)
    uncovered = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or not field.get("field_name"):
                continue
            if not field.get("required"):
                continue
            if bind_field(dests, field["field_name"]) is None:
                uncovered.append((adapter.get("action_name"), field["field_name"]))
    return uncovered


def leaf_options(invocation, command, sub):
    """The option objects of a bare command or subcommand, or [] ."""
    if not isinstance(invocation, dict):
        return []
    for entry in invocation.get("commands") or []:
        if not isinstance(entry, dict) or entry.get("name") != command:
            continue
        if sub is None:
            options = entry.get("options")
            return options if isinstance(options, list) else []
        for item in entry.get("subcommands") or []:
            if isinstance(item, dict) and item.get("name") == sub:
                options = item.get("options")
                return options if isinstance(options, list) else []
    return []


def bind_commands(adapters, invocation, verb_stems):
    """Map `(command, subcommand_or_None)` to `(action_name, score)` or None.

    Entity affinity outranks verb spelling: `budget add` must reach the
    budget creator, not `add_category`, even though the latter spells the verb
    literally — implementing another entity's command is the failure this
    scoring exists to prevent. A group may also have a real parent action:
    `return --loan-id` can coexist with a generated `return loan` child, so a
    recognized verb command with its own options gets a parent binding as well
    as the child bindings.
    """
    bindings = {}
    unmapped = []
    if not isinstance(adapters, list):
        return bindings, unmapped
    commands = (invocation or {}).get("commands") if isinstance(invocation, dict) else None
    if not isinstance(commands, list):
        return bindings, unmapped
    for command in commands:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        subs = [s for s in (command.get("subcommands") or [])
                if isinstance(s, dict) and s.get("name")]
        if not subs:
            bindings[(command["name"], None)] = _best_adapter(
                adapters, verb_stems, command["name"], None, unmapped,
                leaf_options(invocation, command["name"], None))
            continue
        # The components document can represent both a group and options on
        # that group. If its name is itself a known action verb, preserve that
        # leaf instead of making the parent inaccessible just because it also
        # has subcommands. Noun groups such as `member` and `book` stay groups.
        parent_verb = command["name"].strip().lower()
        if command.get("options") and parent_verb in verb_stems:
            bindings[(command["name"], None)] = _best_adapter(
                adapters, verb_stems, command["name"], None, unmapped,
                leaf_options(invocation, command["name"], None))
        for sub in subs:
            bindings[(command["name"], sub["name"])] = _best_adapter(
                adapters, verb_stems, command["name"], sub["name"], unmapped,
                leaf_options(invocation, command["name"], sub["name"]))
    return bindings, unmapped


def _option_names(options):
    return [name for name in
            (option_dest(option) for option in options or [])
            if name]


def _flag_score(adapter, options):
    """How well an adapter's declared fields explain the leaf's flags.

    Coverage and exactness, never the action-name sort order.  A command that
    already says `--customer-id` must prefer the adapter whose input field is
    `customer_id` over one that needs `order_id`, even when both spell the
    same verb and entity.  A required adapter field the leaf cannot supply is
    negative evidence; an optional flag the adapter cannot consume is weaker
    negative evidence.  With no flags or no declared fields there is no
    evidence either way, so the older name-based score is left untouched.
    """
    dests = _option_names(options)
    if not dests or not isinstance(adapter, dict):
        return 0
    fields = [field for field in adapter.get("input_fields") or []
              if isinstance(field, dict)]
    if not fields:
        return 0
    used = set()
    score = 0
    for field in fields:
        field_name = field.get("field_name")
        target = field.get("target_param")
        hit = None
        for name in (field_name, target):
            if isinstance(name, str):
                hit = bind_field(dests, name)
                if hit is not None:
                    break
        if hit is None:
            if field.get("required"):
                score -= 3
            continue
        used.add(hit)
        score += 3
        if isinstance(field_name, str) \
                and normalize(field_name) == normalize(hit):
            score += 2
        if isinstance(target, str) and normalize(target) == normalize(hit):
            score += 1
    score -= sum(1 for dest in dests if dest not in used)
    return score


def _word_tokens(value):
    """Identifier words, with CamelCase and snake_case split apart."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or ""))
    return {normalize(token)
            for token in re.findall(r"[A-Za-z0-9]+", text)}


def _adapter_words(adapter):
    """The identifier words an adapter names.

    Matching has to be word-exact: `task` must not match the `tasks` in
    `delete_project_with_tasks`, or a Task command binds to a Project
    operation merely because that operation's name mentions tasks.
    """
    words = set()
    for value in (adapter.get("target_service"), adapter.get("target_method"),
                  adapter.get("action_name")):
        words.update(_word_tokens(value))
    return words


def _best_path_adapter(adapters, verb_stems, command, sub, unmapped,
                       options=()):
    """The adapter for a path subcommand (`category add` under `expense`).

    The verb is the last word that is a known verb, and the other words name
    the thing the line acts on: `category` in `category add`, `monthly` in
    `report monthly`. The command's own name is not the thing here (`expense`
    would make `add_expense` outscore `create_category` for `expense category
    add`), so a path is scored by its nouns, and by the command only when the
    path has none.
    """
    words = sub.strip().lower().split()
    verb = next((word for word in reversed(words) if word in verb_stems), None)
    nouns = [word for word in words if word != verb]
    stems = verb_stems.get(verb, (verb,)) if verb else None
    scored = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = normalize(adapter.get("target_method") or "")
        action = normalize(adapter.get("action_name") or "")
        if (stems and not any(stem in method for stem in stems)
                and not any(stem in action for stem in stems)):
            continue
        words_in_adapter = _adapter_words(adapter)
        score = 0
        if nouns and any(_word_tokens(noun) <= words_in_adapter
                         for noun in nouns):
            score += 4
        # The command word is the fallback only when the path itself names no
        # thing: `expense category add` acts on `category`, not on `expense`.
        if not nouns and (_word_tokens(command) <= words_in_adapter
                          or normalize(command) in action):
            score += 1
        if verb and verb in method:
            score += 2
        if verb and verb in action:
            score += 1
        score += _flag_score(adapter, options)
        scored.append((score, adapter.get("action_name"), adapter))
    if not scored:
        unmapped.append(f"{command} {sub}")
        return None
    choice = _unambiguous_choice(scored)
    if choice is None:
        unmapped.append(f"{command} {sub}")
        return None
    return choice


def _unambiguous_choice(scored):
    """The best scored adapter, or None when the best score is a real tie.

    Sorting by action name is not a decision: two adapters with the same
    evidence must be refused so the probe can ask for the missing distinction.
    The same adapter reached twice is not a tie.
    """
    scored.sort(key=lambda item: (-item[0], item[1] or ""))
    best = scored[0]
    best_names = {best[1]}
    for item in scored[1:]:
        if item[0] != best[0]:
            break
        best_names.add(item[1])
    if len(best_names) > 1:
        return None
    return (best[1], best[0])


def _best_adapter(adapters, verb_stems, command, sub, unmapped, options=()):
    if sub and " " in sub.strip():
        return _best_path_adapter(adapters, verb_stems, command, sub, unmapped,
                                  options)
    command_verb = (command or "").strip().lower()
    sub_verb = (sub or "").strip().lower()
    # Prefer the leaf token when it is a recognized verb (`member history`,
    # `book list`). If the leaf is an unrecognized noun beneath a verb parent
    # (`return loan`), use the parent verb; matching the noun as a substring
    # would otherwise bind it to an unrelated method such as
    # `get_member_loan_history`.
    if sub_verb in verb_stems:
        verb = sub_verb
    elif command_verb in verb_stems:
        verb = command_verb
    else:
        verb = sub_verb or command_verb
    stems = verb_stems.get(verb, (verb,))
    scored = []
    for adapter in adapters:
        if not isinstance(adapter, dict):
            continue
        method = normalize(adapter.get("target_method") or "")
        action = normalize(adapter.get("action_name") or "")
        if (verb and not any(stem in method for stem in stems)
                and verb not in action):
            continue
        words = _adapter_words(adapter)
        score = 0
        expected_action = normalize(command) + normalize(sub or "")
        if action and action == expected_action:
            # `product update` must not tie with `orderproduct update`: the
            # adapter named exactly after the command is the direct match.
            score += 5
        command_words = _word_tokens(command)
        if command_words and command_words <= words:
            score += 4
        action_words = _word_tokens(
            str(adapter.get("action_name") or "") + " "
            + str(adapter.get("target_method") or ""))
        if command_words and all(
                any(word == value or word == value.rstrip("s")
                    or value == word.rstrip("s") for value in action_words)
                for word in command_words):
            score += 4
        # When every word the adapter/action names is the command noun or the
        # verb itself, it is the direct leaf (`Order list` -> list_orders),
        # not a narrower relative leaf (`list_order_items`).
        actionist = {word.rstrip("s") for word in action_words}
        expected_words = {
            word.rstrip("s") for word in command_words
        } | {verb.rstrip("s")} | {stem.rstrip("s") for stem in stems}
        if actionist and actionist <= expected_words:
            score += 2
        # A service named exactly after the command's entity (`TagRepository`
        # for `Tag add`) outranks one that merely contains the token
        # (`PostTagRepository`, whose relation also mentions `tag`).
        if command and normalize(strip_role_suffix(
                adapter.get("target_service") or "")) == normalize(command):
            score += 4
        if verb and verb in method:
            score += 2
        if verb and verb in action:
            score += 1
        score += _flag_score(adapter, options)
        scored.append((score, adapter.get("action_name"), adapter))
    if not scored:
        unmapped.append(f"{command} {sub}" if sub else f"{command}")
        return None
    choice = _unambiguous_choice(scored)
    if choice is None:
        unmapped.append(f"{command} {sub}" if sub else f"{command}")
        return None
    return choice


def _method_returns_nothing(method):
    """True when a method explicitly returns None/void, not an entity."""
    if not isinstance(method, dict):
        return False
    returns = method.get("return_type")
    return isinstance(returns, str) and normalize(returns) in ("none", "void")


def action_targets(adapters, services, repositories, entity_names):
    """`{action_name: {target_param: model_class_or_None}}` from signatures.

    An adapter field targeting `data` carries no type of its own; whether it
    is an entity comes from the target method's parameter of that name.
    Resolved here, baked into the CLI spec, so nothing guesses at runtime.
    """
    methods = {}
    for service in services or []:
        if not isinstance(service, dict):
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict) and method.get("name"):
                methods.setdefault((normalize(service.get("service_name") or ""),
                                    normalize(method["name"])), method)
    repo_methods = {}
    for repo in repositories or []:
        if not isinstance(repo, dict):
            continue
        holder = repo.get("interface_name") or repo.get("entity")
        for method in repo.get("methods") or []:
            if isinstance(method, dict) and method.get("name"):
                repo_methods.setdefault((normalize(holder or ""),
                                         normalize(method["name"])), method)
    targets = {}
    for adapter in adapters or []:
        if not isinstance(adapter, dict):
            continue
        key = (normalize(adapter.get("target_service") or ""),
               normalize(adapter.get("target_method") or ""))
        # A repository interface is the concrete call target when its name
        # collides with a service contract. The repository signature is what
        # the generated body actually accepts.
        method = repo_methods.get(key) or methods.get(key)
        ptypes = {}
        if method:
            for param in method.get("params") or []:
                if isinstance(param, dict) and param.get("name"):
                    ptypes[normalize(param["name"])] = param.get("type")
        mapping = {}
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            target = field.get("target_param")
            model_cls = None
            ptype = ptypes.get(normalize(target)) if isinstance(target, str) else None
            if is_entity_type(ptype, entity_names):
                tokens = {normalize(t) for t in
                          re.findall(r"[A-Za-z_][A-Za-z0-9_]*", ptype or "")}
                for name in entity_names:
                    if normalize(name) in tokens:
                        model_cls = sanitize(name, "Model")
                        break
            elif is_mapping_type(ptype) or is_dto_type(ptype):
                if method is not None and _method_returns_nothing(method):
                    # `ship_order(order_id, shipping_details: dict) -> None`
                    # carries an auxiliary payload, not an entity to construct.
                    # It is still a mapping parameter: the CLI must group its
                    # sibling flags into one dict. The empty entity suffix
                    # keeps construction off while preserving that grouping.
                    model_cls = MAPPING_TARGET
                else:
                    owner = adapter.get("target_service") or ""
                    entity = next((name for name in entity_names
                                   if normalize(owner).startswith(normalize(name))),
                                  None)
                    model_cls = MAPPING_TARGET + (entity or "")
            if isinstance(target, str):
                mapping[target] = model_cls
        targets[adapter.get("action_name")] = mapping
    return targets


def is_assembly_field(adapter, field_name, targets):
    """True when a field is the assembled object, not a flaggable value.

    A field named exactly like its entity-typed target (`data` into `data`)
    carries the whole object its sibling fields build — no CLI flag supplies
    it, and none should. Lone (sibling-less) markers do not qualify: with
    nothing assembling the object, the value is genuinely unsuppliable.
    """
    if not isinstance(adapter, dict) or not isinstance(field_name, str):
        return False
    fields = [f for f in adapter.get("input_fields") or []
              if isinstance(f, dict) and f.get("field_name")]
    quede = [f for f in fields if normalize(f["field_name"]) == normalize(field_name)]
    if not quede:
        return False
    target = quede[0].get("target_param")
    if not isinstance(target, str) or normalize(field_name) != normalize(target):
        return False
    if targets.get(target) is None:
        return False
    siblings = [f for f in fields if f is not quede[0]
                and f.get("target_param") == target]
    return bool(siblings)


def action_argv(adapters, bindings, invocation):
    """`{action_name: {field_name: dest_or_None}}` over the bound leaves' flags."""
    leaves = {}
    for (command, sub), bound in bindings.items():
        if bound is None:
            continue
        dests = [d for d in (option_dest(o) for o in leaf_options(invocation, command, sub)) if d]
        leaves.setdefault(bound[0], []).append(dests)
    argv = {}
    for adapter in adapters or []:
        if not isinstance(adapter, dict):
            continue
        name = adapter.get("action_name")
        union = []
        for dests in leaves.get(name, []):
            union.extend(d for d in dests if d not in union)
        argv[name] = {}
        for field in adapter.get("input_fields") or []:
            if isinstance(field, dict) and field.get("field_name"):
                argv[name][field["field_name"]] = bind_field(union, field["field_name"])
    return argv


def uncovered_required_fields(adapters, invocation, targets=None):
    """`(action, field)` required pairs no bound CLI flag can supply.

    Only actions a command reaches are judged: orphan actions no leaf binds
    are dead weight, not stranded paths. Assembly markers (a `data` field its
    siblings build) need no flag. Optional fields are excluded — omitting
    those is correct.
    """
    if not isinstance(adapters, list):
        return []
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
    targets = targets if isinstance(targets, dict) else {}
    bindings, _ = bind_commands(adapters, invocation, COMMAND_VERB_STEMS)
    argv = action_argv(adapters, bindings, invocation)
    by_name = {a.get("action_name"): a for a in adapters if isinstance(a, dict)}
    uncovered = []
    for (command, sub), bound in bindings.items():
        if bound is None:
            continue
        action, spec_argv = bound[0], argv.get(bound[0], {})
        adapter = by_name.get(action, {})
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or not field.get("field_name"):
                continue
            if not field.get("required"):
                continue
            if is_assembly_field(adapter, field["field_name"], targets.get(action, {})):
                continue
            if spec_argv.get(field["field_name"]) is None:
                pair = (action, field["field_name"])
                if pair not in uncovered:
                    uncovered.append(pair)
    return uncovered


def unknown_model_fields(adapters, services, repositories, models):
    """`(action, field, entity)` triples assembling unknown model fields.

    An adapter field targeting an entity-typed parameter becomes a constructor
    keyword of that entity. A keyword the model does not declare (`author_id`
    into a `Book` with no such field) fails at runtime no matter what the CLI
    supplies — the adapter and the model disagree, and no flag fixes that.
    Assembly markers and scalar targets are excluded: only real keywords.
    """
    if not isinstance(adapters, list):
        return []
    entity_names = [m.get("name") for m in models or []
                    if isinstance(m, dict) and m.get("name")]
    fields_of = {}
    for model in models or []:
        if isinstance(model, dict) and model.get("name"):
            names = model.get("fields") if isinstance(model.get("fields"), list) else []
            fields_of[normalize(model["name"])] = {
                normalize(f.get("name")) for f in names
                if isinstance(f, dict) and f.get("name")}
    targets = action_targets(adapters, services, repositories, entity_names)
    by_name = {a.get("action_name"): a for a in adapters if isinstance(a, dict)}
    unknown = []
    for action, spec in targets.items():
        adapter = by_name.get(action, {})
        for target_param, model_cls in spec.items():
            if model_cls is None:
                continue
            known_entity = mapping_entity(model_cls) or model_cls
            known = fields_of.get(normalize(known_entity), set())
            if is_mapping_target(model_cls) and not mapping_entity(model_cls):
                # A mapping with no entity name cannot be resolved against a
                # model; its field names are the adapter's business.
                continue
            for field in adapter.get("input_fields") or []:
                if not isinstance(field, dict) or not field.get("field_name"):
                    continue
                if field.get("target_param") != target_param:
                    continue
                if normalize(field["field_name"]) == normalize(target_param):
                    # The adapter's field is the mapping parameter itself
                    # (`order_data`), not a keyword for an entity constructor.
                    continue
                if is_assembly_field(adapter, field["field_name"], spec):
                    continue
                if normalize(field["field_name"]) not in known:
                    unknown.append((action, field["field_name"], known_entity))
    return unknown
