"""Schema invariants derived from the data model, without a model call.

Step C used to ask the small model for both business rules and field-level
facts: a field's type, nullability, uniqueness, primary key, foreign key,
default and allowed values. Those facts are already in `data_models.json`;
asking for them again spends output tokens and lets the model contradict the
model it is supposed to describe.

`SCHEMA` text is the kind the collector already skips in step F, so these
entries cost nothing downstream. The model keeps the part only it can write:
rules relating fields, aggregates, states and operations.
"""

import re

from kernel.consistency.naming import normalize

_TYPE_WORDS = {
    "int": "integer",
    "integer": "integer",
    "float": "number",
    "double": "number",
    "decimal": "number",
    "str": "string",
    "string": "string",
    "text": "string",
    "bool": "boolean",
    "boolean": "boolean",
    "date": "date",
    "datetime": "datetime",
    "timestamp": "datetime",
}


def _field_names(entity):
    return [field.get("name") for field in entity.get("fields") or []
            if isinstance(field, dict) and isinstance(field.get("name"), str)]


def _composite_groups(entity, requirements):
    """Composite unique keys named by the requirements for one entity."""
    names = {name.lower() for name in _field_names(entity)}
    if len(names) < 2 or not isinstance(requirements, str):
        return []
    groups = []

    def add(tokens):
        resolved = []
        for token in tokens:
            lowered = str(token).lower()
            if lowered in names and lowered not in resolved:
                resolved.append(lowered)
        if len(resolved) >= 2 and tuple(resolved) not in groups:
            groups.append(tuple(resolved))

    for match in re.finditer(r"UNIQUE\s*\(([^)]*)\)", requirements, re.I):
        add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
    for match in re.finditer(
            r"unique\s+(?:constraint\s+)?(?:on|over|for)\s*\(([^)]*)\)",
            requirements, re.I):
        add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
    for match in re.finditer(
            r"([A-Za-z_][A-Za-z0-9_]*(?:\s*(?:,|and)\s*[A-Za-z_][A-Za-z0-9_]*)+)"
            r"\s+must\s+be\s+unique\s+together", requirements, re.I):
        add(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(1)))
    return [tuple(name for name in group) for group in groups]



def _enum_values(field_name, requirements):
    """The slash/`one of` vocabulary a requirement gives one field, or []."""
    if not isinstance(requirements, str):
        return []
    field = re.escape(field_name)
    match = re.search(rf"\b{field}\b\s*\(([^)]*/[^)]*)\)", requirements, re.I)
    if match:
        return [value.strip(" `'\"") for value in match.group(1).split("/")
                if value.strip(" `'\"")]
    match = re.search(
        rf"\b{field}\b[^.\n]*?must be one of\s*([^.\n]+)", requirements, re.I)
    if match:
        values = re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))
        if values:
            return values
    return []

def _numeric_bound(entity_name, field_name, requirements):
    """`(word, value)` for a documented non-negative/positive bound, or None.

    A negated predicate is never read as its positive form. In particular
    "must not be positive" has no mechanical non-negative bound; leaving it
    unresolved is safer than emitting the opposite invariant.
    """
    if not isinstance(requirements, str):
        return None
    field = re.escape(field_name)
    match = re.search(rf"\b{field}\b([^.\n]*)", requirements, re.I)
    if match is None:
        return None
    tail = match.group(1)
    if re.search(r"\bnot\s+(?:be\s+)?positive\b", tail, re.I) \
            or re.search(r"\bnot\s+(?:be\s+)?non-?negative\b", tail, re.I):
        return None
    if re.search(r"\bnon-negative\b", tail, re.I) \
            or re.search(r"\bnot\s+(?:be\s+)?negative\b", tail, re.I) \
            or re.search(r"\b(?:below|under)\s+zero\b", tail, re.I):
        return ("non-negative", "0")
    if re.search(r"\bpositive\b", tail, re.I) \
            and not re.search(r"\b(?:not|never|no)\b[^.\n]*?\bpositive\b",
                              tail, re.I):
        return ("positive", "1")
    if re.search(r"(?<!not\s)(?<!not\sbe\s)>=\s*0\b", tail, re.I):
        return (">=", "0")
    if re.search(r"(?<!not\s)(?<!not\sbe\s)>\s*0\b", tail, re.I):
        return (">", "0")
    return None


def schema_invariants(documents, requirements=""):
    """`[{text, kind: 'schema'}]` derived from the data models."""
    entries = []
    seen = set()

    def add(text):
        key = " ".join(text.lower().split())
        if key not in seen:
            seen.add(key)
            entries.append({"text": text, "kind": "schema"})

    for entity in documents.get("data_models") or []:
        if not isinstance(entity, dict):
            continue
        entity_name = entity.get("name")
        if not isinstance(entity_name, str) or not entity_name.strip():
            continue
        fields = [field for field in entity.get("fields") or []
                  if isinstance(field, dict) and field.get("name")]
        for field in fields:
            name = field["name"]
            declared = str(field.get("type") or "").strip().lower()
            type_word = _TYPE_WORDS.get(declared)
            if field.get("primary_key"):
                add(f"{entity_name}.{name} must be an auto-incremented "
                    f"integer primary key with default value None")
            elif type_word:
                article = "an" if type_word[0] in "aeiou" else "a"
                add(f"{entity_name}.{name} must be {article} {type_word}")
            if not field.get("primary_key") and field.get("nullable") is False:
                add(f"{entity_name}.{name} must not be null")
            if (not field.get("primary_key") and field.get("unique")
                    and field.get("unique_status") not in ("inferred", "rejected")):
                add(f"{entity_name}.{name} must be unique")
            enum_values = _enum_values(name, requirements)
            if enum_values:
                add(f"{entity_name}.{name} must be one of "
                    + ", ".join(repr(value) for value in enum_values))
            foreign = field.get("foreign_key")
            if isinstance(foreign, dict) and foreign.get("target_entity"):
                target = foreign["target_entity"]
                target_field = foreign.get("target_field") or "id"
                add(f"{entity_name}.{name} must reference an existing "
                    f"{target}.{target_field}")
            if field.get("default") is not None and not field.get("primary_key"):
                add(f"{entity_name}.{name} must default to {field['default']}")
            bound = _numeric_bound(entity_name, name, requirements)
            if bound is not None:
                word, value = bound
                if word in (">=", ">"):
                    add(f"{entity_name}.{name} must be {word} {value}")
                else:
                    add(f"{entity_name}.{name} must be {word}")

        for group in _composite_groups(entity, requirements):
            add(f"{entity_name} must have a unique constraint on "
                f"({', '.join(group)})")
    return entries


def merge_invariants(schema, rules):
    """Schema first, then the model's rules, with exact duplicates removed."""
    merged = []
    seen = set()
    for item in list(schema) + list(rules or []):
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        key = " ".join(text.lower().split())
        if key in seen:
            continue
        seen.add(key)
        merged.append({"text": text.strip(),
                       "kind": item.get("kind") if item.get("kind") in
                       ("schema", "rule") else "rule"})
    return merged


# --- canonical business rules -------------------------------------------------
#
# The LLM writes rules as prose; two backends can state the same rule with
# different words (or invent one extra field-level rule).  The model supplies
# the semantics, but the recorded text is rebuilt from entities and fields the
# data model already names.  Rules whose content words are neither in the
# requirements nor in the model are dropped instead of leaking a backend-only
# invention into the architecture.

_RULE_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "by",
    "with", "from", "as", "at", "is", "are", "be", "must", "should", "can",
    "may", "will", "that", "this", "these", "those", "it", "its", "their",
    "each", "every", "all", "any", "only", "when", "if", "then", "than",
    "value", "values", "field", "fields", "entity", "entities", "record",
    "records", "have", "has", "had", "valid", "existing", "exists", "equal",
    "equals", "reference",
    "references", "referenced", "via", "through", "positive", "negative",
    "non", "sum", "multiplied", "multiply", "times", "plus", "minus",
    "greater", "less", "least", "most", "between", "same", "different",
    "associated", "belong", "belongs", "contain", "contains", "zero", "one",
    "more", "many", "both", "either", "after", "before",
})
_RULE_NUMERIC = frozenset({"int", "integer", "float", "double", "decimal",
                           "number", "money"})


def _rule_tokens(text):
    return re.findall(r"[a-z]+", str(text or "").lower())


def _rule_corpus(requirements):
    return normalize(" ".join(str(requirements or "").split()))


def _rule_grounded(text, corpus):
    hits = set()
    for token in _rule_tokens(text):
        if token in _RULE_STOPWORDS or len(token) < 3:
            continue
        norm = normalize(token)
        if not norm:
            continue
        if norm in corpus:
            hits.add(token)
        elif token.endswith("s") and normalize(token[:-1]) in corpus:
            hits.add(token)
    return len(hits) >= 2


def _rule_field_mentions(text, models):
    compact = normalize(text)
    candidates = []
    field_owners = {}
    for entity in models:
        for field in entity.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            field_owners.setdefault(normalize(field["name"]), []).append(
                (entity, field))
    for entity in models:
        for field in entity.get("fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            if field.get("primary_key"):
                continue
            name = normalize(field["name"])
            if len(name) < 4:
                continue
            owners = field_owners.get(name) or []
            if len(owners) > 1:
                entity_mentions = [
                    owner for owner, _f in owners
                    if normalize(owner["name"]) in compact
                ]
                if len(entity_mentions) != 1:
                    continue
            position = compact.find(name)
            if position >= 0:
                candidates.append((position, len(name), entity, field))
    candidates.sort(key=lambda item: (item[0], -item[1]))
    chosen = []
    spans = []
    for position, length, entity, field in candidates:
        end = position + length
        if any(not (end <= left or position >= right)
               for left, right in spans):
            continue
        spans.append((position, end))
        chosen.append((position, entity, field))
    return [(entity, field) for _position, entity, field in chosen]



def _mentioned_models(text, models):
    """Models named by whole word sequences, preferring the longest match."""
    tokens = re.findall(r"[a-z0-9]+", str(text or "").lower())
    candidates = []
    for index, entity in enumerate(models):
        name = str(entity.get("name") or "")
        spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()
        words = re.findall(r"[a-z0-9]+", spaced)
        if not words:
            continue
        length = len(words)
        for start in range(len(tokens) - length + 1):
            if tokens[start:start + length] == words:
                candidates.append((start, -length, index, entity))
    candidates.sort(key=lambda item: (item[0], item[1]))
    chosen = []
    used = set()
    occupied = set()
    for start, neg_length, index, entity in candidates:
        length = -neg_length
        span = set(range(start, start + length))
        if span & occupied:
            continue
        occupied.update(span)
        if index not in used:
            used.add(index)
            chosen.append((start, entity))
    chosen.sort(key=lambda item: item[0])
    return [entity for _start, entity in chosen]


def _canonical_reference(text, compact, models, mentions):
    for entity, field in mentions:
        foreign = field.get("foreign_key")
        if not isinstance(foreign, dict):
            continue
        target = str(foreign.get("target_entity") or "").strip()
        if not target:
            continue
        return (f"{entity['name']} must reference a valid {target} via "
                f"{field['name']}.")
    if not any(word in compact for word in ("reference", "references",
                                            "valid", "exists", "belong")):
        return None
    mentioned_models = _mentioned_models(text, models)
    relations = []
    for source in mentioned_models:
        for field in source.get("fields") or []:
            if not isinstance(field, dict):
                continue
            foreign = field.get("foreign_key")
            if not isinstance(foreign, dict):
                continue
            target = str(foreign.get("target_entity") or "").strip()
            if any(normalize(target) == normalize(other.get("name"))
                   for other in mentioned_models
                   if other.get("name") != source.get("name")):
                relations.append((source, field, target))
    if len(relations) == 1:
        source, field, target = relations[0]
        return (f"{source['name']} must reference a valid {target} via "
                f"{field['name']}.")
    return None


def _canonical_rule(text, models, corpus):
    if not isinstance(text, str) or not text.strip():
        return None
    if not _rule_grounded(text, corpus):
        return None
    compact = normalize(text)
    mentions = _rule_field_mentions(text, models)
    if "reference" in compact or "references" in compact \
            or "belongs" in compact or "belong" in compact:
        canonical = _canonical_reference(text, compact, models, mentions)
        if canonical:
            return canonical
    numeric = [
        (entity, field) for entity, field in mentions
        if str(field.get("type") or "").strip().lower() in _RULE_NUMERIC
        or str(field.get("type") or "").strip().lower() in (
            "int", "integer", "float", "double", "decimal", "number",
            "money")
    ]
    if "equal" in compact and len(numeric) >= 2:
        first_entity, first_field = numeric[0]
        target = f"{first_entity['name']}.{first_field['name']}"
        if "sum" in compact:
            source_entity, source_field = numeric[1]
            return (f"{target} must equal the sum of "
                    f"{source_entity['name']}.{source_field['name']}.")
        if "multiplied" in compact or "times" in compact:
            operands = [
                f"{entity['name']}.{field['name']}"
                for entity, field in numeric[1:]
            ]
            return f"{target} must equal " + " multiplied by ".join(operands) + "."
    if len(numeric) == 1:
        entity, field = numeric[0]
        target = f"{entity['name']}.{field['name']}"
        if "nonnegative" in compact or "non-negative" in compact:
            return f"{target} must be non-negative."
        if "positive" in compact:
            return f"{target} must be positive."
    return " ".join(str(text).split())


def canonicalize_rules(rules, documents, requirements="", log=None):
    """Return sorted, de-duplicated rule invariants in canonical wording."""
    models = [
        entity for entity in documents.get("data_models") or []
        if isinstance(entity, dict) and entity.get("name")
    ]
    corpus = _rule_corpus(requirements)
    items = []
    seen = set()
    dropped = 0
    for raw in rules or ():
        if isinstance(raw, str):
            text = raw
        elif isinstance(raw, dict):
            text = raw.get("text")
        else:
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        canonical = _canonical_rule(text, models, corpus)
        if canonical is None:
            dropped += 1
            continue
        key = " ".join(canonical.lower().split())
        if key in seen:
            continue
        seen.add(key)
        items.append({"text": canonical, "kind": "rule"})
    items.sort(key=lambda item: item["text"].casefold())
    if log is not None and dropped:
        log.write(f"[ok] step invariants: dropped {dropped} ungrounded rule(s)")
    return items
