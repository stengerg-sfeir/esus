"""Deterministic clause inventory for the specification layer.

The inventory is deliberately structural.  It does not try to decide whether a
requirement is semantically sufficient, ambiguous or contradictory; those are
review questions.  What it fixes is the set of units every later stage must
refer to: an exact source span, a stable ``R`` id, and the syntactic slots that
are visibly present or absent.

This is the anchor the prose pipeline lacked: two backends can phrase an
intention differently, but they cannot invent a different clause inventory for
the same requirements.
"""

from __future__ import annotations

from kernel.extraction import linguistics

_NOUN_POS = frozenset({"NOUN", "PROPN", "NUM"})
_FINITE_TAGS = frozenset({"VB", "VBZ", "VBD", "VBP"})
_TRAILING = " \t\r\n,;:"
_BOOTSTRAP_ACTIONS = frozenset({"build", "create", "make"})
_BOOTSTRAP_OBJECTS = frozenset({
    "app", "application", "program", "service", "system", "tool",
})
_QUALITY_WORDS = frozenset({
    "clean", "clear", "correct", "easy", "maintain", "maintainability",
    "maintainable", "modular", "modularity", "module", "modules", "robust",
    "secure", "security",
})


def _is_quality_clause(source):
    """Recognize quality prose without treating a verb as an adjective.

    A substring test classified ``maintain inventory`` and ``clear the cache``
    as quality prose.  The lexical token must be an adjective/adverb (or a
    quality noun), never the verb itself.
    """
    doc = linguistics.document(source)
    for token in doc:
        lemma = (token.lemma_ or token.text).lower()
        surface = token.text.lower()
        if lemma not in _QUALITY_WORDS and surface not in _QUALITY_WORDS:
            continue
        if token.pos_ in ("ADJ", "ADV"):
            return True
        if token.pos_ == "NOUN" and lemma in {
                "maintainability", "modularity", "module", "modules",
                "security", "clarity", "correctness"}:
            return True
    return False


def _has_predicate(tokens):
    return any(token.pos_ in ("VERB", "AUX") for token in tokens)


def _subject_near_start(tokens, limit=2):
    """A subject in the first two tokens, for `but the application ...`."""
    return any(
        token.dep_ in ("nsubj", "nsubjpass", "csubj", "expl")
        and _finite_head(token.head)
        for token in tokens[:limit]
    )


def _starts_with_finite_verb(tokens):
    return bool(tokens) and (
        tokens[0].tag_ in _FINITE_TAGS or tokens[0].pos_ == "AUX")


def _has_explicit_subject(source):
    """Whether the clause names its own subject (not a bare continuation)."""
    return any(
        token.dep_ in ("nsubj", "nsubjpass", "csubj", "expl")
        for token in linguistics.document(source)
    )


def _finite_head(token):
    if token.pos_ in ("VERB", "AUX") and token.tag_ in _FINITE_TAGS:
        return True
    if token.pos_ == "VERB":
        return any(
            child.dep_ in ("aux", "auxpass")
            and child.tag_ in _FINITE_TAGS
            for child in token.children
        )
    return False


def _split_sentence(sent):
    """Split coordinated independent clauses without a regex sentence splitter.

    A coordination is a boundary only when both sides carry a predicate.  That
    keeps `books and members` and `pending, confirmed, shipped or cancelled`
    together, while separating `... end after it starts, but the application
    must also support ...`.
    """
    tokens = list(sent)
    cuts = []
    for index, token in enumerate(tokens):
        if token.pos_ != "CCONJ" or token.dep_ != "cc":
            continue
        left = tokens[:index]
        right = tokens[index + 1:]
        if not left or not right:
            continue
        if not _finite_head(token.head):
            continue
        if not _has_predicate(left) or not _has_predicate(right):
            continue
        if not (_starts_with_finite_verb(right)
                or _subject_near_start(right)):
            continue
        if (left[-1].pos_ in _NOUN_POS
                and right[0].pos_ in _NOUN_POS):
            continue
        cut = token.idx - sent.start_char
        if 0 < cut < len(sent.text):
            cuts.append(cut)
    # Comma/semicolon-separated independent clauses ("Customers can have
    # orders, orders contain products, ...").  A list of nouns or verbs has no
    # second subject, so it stays one clause.
    for index, token in enumerate(tokens):
        if token.text not in (",", ";"):
            continue
        left = tokens[:index]
        right = tokens[index + 1:]
        if not left or not right:
            continue
        if not _has_predicate(left) or not _has_predicate(right):
            continue
        if not _subject_near_start(right):
            continue
        cut = token.idx - sent.start_char
        if 0 < cut < len(sent.text):
            cuts.append(cut)
    if not cuts:
        return [sent.text.strip()]
    boundaries = [0] + sorted(set(cuts)) + [len(sent.text)]
    clauses = []
    for start, end in zip(boundaries, boundaries[1:]):
        text = sent.text[start:end].strip(_TRAILING)
        for conjunction in ("and ", "but ", "or "):
            if text.lower().startswith(conjunction):
                text = text[len(conjunction):].lstrip()
                break
        if text:
            clauses.append(text)
    return clauses


_AUX_LEMMAS = frozenset({
    "be", "do", "can", "could", "may", "might", "must",
    "shall", "should", "will", "would", "to",
})


def clause_qualifier(source):
    """A deterministic qualifier phrase derived from the clause source.

    The normalizer's own qualifier wording is useful prose, but it is not a
    stable identity: one backend says `one`, another `to one author`.  This
    function keeps the modifiers and prepositional phrases in source order so
    the canonical qualifier is a function of the requirements, not of the
    backend.
    """
    doc = linguistics.document(source)
    used = set()
    chunks = []
    for token in doc:
        if token.dep_ != "prep":
            continue
        indices = {item.i for item in token.subtree}
        if indices & used:
            continue
        chunks.append((
            token.i,
            " ".join(item.text for item in token.subtree),
        ))
        used.update(indices)
    for token in doc:
        if token.i in used:
            continue
        if token.dep_ in ("advmod", "acomp", "attr", "neg"):
            chunks.append((token.i, token.text))
            used.add(token.i)
    phrase = " ".join(text for _index, text in sorted(chunks))
    return linguistics.canonical_phrase(phrase)


def clause_actions(source):
    """Top-level lexical actions of one clause.

    Subordinate verbs (`after it starts`) are qualifiers of the main action,
    not separate capabilities.  Coordinated top-level verbs (`searched and
    filtered`) remain distinct actions and must each be represented.
    """
    actions = []
    for token in linguistics.document(source):
        if token.pos_ not in ("VERB", "AUX"):
            continue
        lemma = token.lemma_.lower() or token.lower_
        if lemma in _AUX_LEMMAS:
            continue
        if token.dep_ not in ("ROOT", "conj", "xcomp", "ccomp"):
            continue
        if lemma not in actions:
            actions.append(lemma)
    return sorted(actions)


def _object_words(objects):
    words = set()
    for value in objects or ():
        words.update(linguistics.content_tokens(str(value)))
    return words


def _clause(identifier, source, sentence):
    parsed = linguistics.parse_requirements(source)
    record = parsed[0] if parsed else {"objects": [], "qualifiers": []}
    actions = clause_actions(source)
    objects = list(record.get("objects") or ())
    qualifiers = list(record.get("qualifiers") or ())
    negated = any(
        token.text.lower() in ("not", "never", "cannot", "without")
        for token in linguistics.document(source)
    )
    if (actions and set(actions) & _BOOTSTRAP_ACTIONS
            and _object_words(objects) & _BOOTSTRAP_OBJECTS):
        kind = "context"
    elif _is_quality_clause(source):
        kind = "quality"
    elif negated:
        kind = "constraint"
    elif actions:
        kind = "capability"
    elif objects or qualifiers:
        kind = "constraint"
    else:
        kind = "context"

    missing = []
    if kind == "capability" and not objects:
        missing.append("object")
    elif kind == "context" and not actions and not objects:
        missing.extend(("action", "object"))
    status = "unresolved" if missing and kind == "context" else (
        "partial" if missing else "complete")
    return {
        "id": identifier,
        "source": source,
        "sentence": sentence,
        "kind": kind,
        "actions": actions,
        "objects": objects,
        "qualifiers": qualifiers,
        "missing": missing,
        "status": status,
    }


def audit(requirements):
    """Return the deterministic clause inventory and its structural coverage.

    ``structural_only`` is important: a complete structural status is not a
    claim that the requirement is sufficient.  Semantic sufficiency,
    ambiguity and contradictions are review questions layered on top of these
    stable clause ids.
    """
    text = str(requirements or "")
    clauses = []
    for sentence in linguistics.document(text).sents:
        source_sentence = sentence.text.strip()
        previous = None
        for source in _split_sentence(sentence):
            clause = _clause(
                f"R{len(clauses) + 1}", source, source_sentence)
            # A continuation clause shares the subject of the preceding clause
            # in the same sentence.  Its lexical subject is not repeated, so
            # inherit the object instead of asking a false missing-object
            # question.
            if (previous is not None
                    and clause["kind"] == "capability"
                    and clause["missing"] == ["object"]
                    and previous.get("objects")
                    and not _has_explicit_subject(source)):
                clause["objects"] = list(previous["objects"])
                clause["missing"] = []
                clause["status"] = "complete"
            clauses.append(clause)
            previous = clause
    return {
        "clauses": clauses,
        "coverage": {
            "clauses": len(clauses),
            "covered": len(clauses),
            "ratio": 1.0 if clauses else 0.0,
        },
        "structural_only": True,
    }


def clause_ids(inventory):
    """The stable clause ids of an inventory, in order."""
    if not isinstance(inventory, dict):
        return ()
    return tuple(
        item.get("id") for item in inventory.get("clauses") or ()
        if isinstance(item, dict) and item.get("id")
    )
