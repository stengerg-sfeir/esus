"""Prompt-grounded linguistic candidates for intention normalization.

The parser is deliberately deterministic and CPU-only. The model may choose a
canonical action/object, but only from the candidates this module extracts from
the requirements.
"""

from __future__ import annotations

import os
from functools import lru_cache

from kernel.consistency.naming import normalize

_MODEL_NAME = os.environ.get("ESUS_SPACY_MODEL", "en_core_web_sm")
_AUXILIARY_LEMMAS = {
    "be", "do", "can", "could", "may", "might", "must",
    "shall", "should", "will", "would", "to",
}
# `have` is deliberately absent: in requirements it usually states a real
# relationship ("orders have products"), not an auxiliary tense.


@lru_cache(maxsize=1)
def _nlp():
    try:
        import spacy
    except ImportError as error:  # pragma: no cover - dependency error
        raise RuntimeError(
            "spaCy is required for the linguistic intention pass; install "
            "spacy and the configured model") from error
    try:
        return spacy.load(_MODEL_NAME)
    except OSError as error:  # pragma: no cover - environment error
        raise RuntimeError(
            f"spaCy model {_MODEL_NAME!r} is not installed") from error


@lru_cache(maxsize=256)
def _doc(text):
    return _nlp()(str(text or ""))


def document(text):
    """Public spaCy document access for deterministic clause segmentation."""
    return _doc(text)


def _content_tokens(text):
    tokens = set()
    for token in _doc(text):
        if token.is_space or token.is_punct:
            continue
        lemma = normalize(token.lemma_.lower() or token.lower_)
        surface = normalize(token.text.lower())
        if lemma:
            tokens.add(lemma)
        if surface:
            tokens.add(surface)
    return tokens


def token_forms(text):
    """Per-token lemma/surface alternatives, for tolerant grounding.

    `bookings` can be lemmatized as `booking` in one context and as `book` in
    another.  A phrase is supported when every one of its tokens has at least
    one of its forms in the source, rather than requiring every variant.
    """
    forms = []
    for token in _doc(str(text or "")):
        if token.is_space or token.is_punct:
            continue
        alternatives = {
            normalize(token.lemma_.lower() or token.lower_),
            normalize(token.text.lower()),
        }
        alternatives.discard("")
        if alternatives:
            forms.append(alternatives)
    return forms


def content_tokens(text):
    """Public lemma/token set used by intent grounding checks."""
    return _content_tokens(text)


def _salient_tokens(text):
    """Content lemmas without the stop words that make every sentence match."""
    return {
        normalize(token.lemma_.lower() or token.lower_)
        for token in _doc(str(text or ""))
        if not token.is_space and not token.is_punct and not token.is_stop
        and normalize(token.lemma_.lower() or token.lower_)
    }


def sentences(text):
    """Exact prompt sentences from spaCy, without a regex splitter."""
    return [sent.text.strip() for sent in _doc(text).sents if sent.text.strip()]


def _syntactic_object_phrases(lexical):
    """Canonical noun phrases standing as objects of one lexical document.

    spaCy's dependency parser already groups a head noun with its compound and
    adjectival modifiers (`CRUD operations` -> `crud operation`).  Treating
    every NOUN/PROPN token as an independent object split that phrase into
    `crud` and `operation`, letting two backends pick different pieces.  Noun
    chunks keep the phrase together; nouns spaCy leaves outside a chunk (some
    coordinated verb lists are tagged that way) remain individual fallback
    objects so existing grounding is not lost.
    """
    phrases = []
    covered = set()
    for chunk in lexical.noun_chunks:
        content = [
            token for token in chunk
            if not token.is_space and not token.is_punct
            and token.pos_ in ("NOUN", "PROPN")
        ]
        if not content:
            continue
        covered.update(token.i for token in content)
        phrase = canonical_phrase(
            " ".join(token.text for token in content))
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    for token in lexical:
        if token.i in covered or token.is_space or token.is_punct:
            continue
        if token.pos_ not in ("NOUN", "PROPN"):
            continue
        phrase = canonical_phrase(token.text)
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def object_phrases(text):
    """Return the canonical object phrases for a clause/sentence."""
    return sorted(set(_syntactic_object_phrases(
        _doc(str(text or "").lower()))))


def _sentence_candidates(source):
    """Word candidates from one sentence, independent of its capitalisation.

    spaCy tags a sentence-initial `Delete` as a proper noun, which used to hide
    the action from the normalizer.  Parsing the lower-cased sentence keeps
    the source span exact while giving the POS tagger a normal sentence.
    """
    lexical = _doc(str(source or "").lower())
    verbs = []
    qualifiers = []
    for token in lexical:
        lemma = token.lemma_.lower() or token.lower_
        if token.pos_ in ("VERB", "AUX"):
            if lemma not in _AUXILIARY_LEMMAS and lemma not in verbs:
                verbs.append(lemma)
        if (token.pos_ in ("ADJ", "ADV")
                and (token.dep_ in ("acomp", "attr", "advmod")
                     or token.head.pos_ in ("VERB", "AUX"))):
            value = token.text.lower()
            if value not in qualifiers:
                qualifiers.append(value)
            lemma = token.lemma_.lower()
            if lemma not in qualifiers:
                qualifiers.append(lemma)
    # A constraint sentence ("The ISBN must be unique.") has no lexical
    # action. Keep its modal verb as a candidate rather than leaving the
    # normalizer with no grounded verb at all.
    if not verbs:
        for token in lexical:
            lemma = token.lemma_.lower() or token.lower_
            if token.pos_ == "AUX" and lemma not in verbs:
                verbs.append(lemma)
    return {
        "verbs": sorted(set(verbs)),
        "objects": _syntactic_object_phrases(lexical),
        "qualifiers": sorted(set(qualifiers)),
    }


def parse_requirements(requirements):
    """Return deterministic sentence records with verb/object candidates."""
    doc = _doc(requirements)
    records = []
    for sent in doc.sents:
        source = sent.text.strip()
        candidates = _sentence_candidates(source)
        records.append({
            "source": source,
            **candidates,
        })
    return records


def actions(text):
    """Public lexical-action set, used by the grounding fallback."""
    return _raw_actions(text)


def _raw_actions(raw):
    """Lexical actions named by the raw intention, using lower-cased spaCy.

    spaCy tags a sentence-initial imperative inconsistently (`update` came back
    as PROPN, `list` as VERB).  The first token is therefore kept when it is a
    content word, in addition to the tokens the POS tagger calls verbs.
    """
    tokens = list(_doc(str(raw or "").lower()))
    actions = {
        token.lemma_.lower() or token.lower_
        for token in tokens
        if token.pos_ in ("VERB", "AUX")
        and (token.lemma_.lower() or token.lower_) not in _AUXILIARY_LEMMAS
    }
    if tokens:
        first = tokens[0]
        lemma = first.lemma_.lower() or first.lower_
        if (lemma not in _AUXILIARY_LEMMAS
                and first.pos_ not in (
                    "NOUN", "DET", "PRON", "ADP", "CCONJ", "SCONJ",
                    "PUNCT", "NUM", "SYM")):
            actions.add(lemma)
    return actions


def _combined_source(sentences, best_index, raw_tokens):
    """The shortest adjacent window that grounds more of the raw intention.

    A raw intention can combine an action from one sentence with an object or
    attributes from the sentence beside it.  Returning only the best single
    sentence then makes the required verb and object impossible to ground at
    once.  The window is still an exact fragment of the requirements.
    """
    best_cover = raw_tokens & _salient_tokens(
        sentences[best_index]["source"])
    choices = []
    for start in range(max(0, best_index - 1), best_index + 1):
        for end in range(best_index, min(len(sentences), best_index + 2)):
            if start == best_index and end == best_index:
                continue
            text = " ".join(
                sentence["source"] for sentence in sentences[start:end + 1])
            cover = raw_tokens & _salient_tokens(text)
            if len(cover) > len(best_cover):
                choices.append((len(cover), -(end - start), text))
    return max(choices)[2] if choices else None


def candidates_for_intentions(requirements, raw_intentions):
    """Map each raw intention to grounded source spans and candidate words.

    Action lemmas are ranked before general word overlap.  Without that,
    `Delete a book from the library` ties the "create/library" sentence and
    `Search ...` ties the "manage/books" sentence, so the normalizer receives a
    span that cannot support the action it is asked to normalize.
    """
    sentences = parse_requirements(requirements)
    records = []
    for index, raw in enumerate(raw_intentions or (), start=1):
        words = _salient_tokens(raw)
        actions = _raw_actions(raw)
        best = None
        best_score = None
        best_index = 0
        for sentence_index, sentence in enumerate(sentences):
            source_tokens = _content_tokens(sentence["source"])
            action_hits = actions & source_tokens
            overlap = words & _salient_tokens(sentence["source"])
            score = (
                bool(action_hits),
                len(action_hits),
                len(overlap),
                -len(sentence["source"]),
            )
            if best_score is None or score > best_score:
                best = sentence
                best_score = score
                best_index = sentence_index
        source = (
            best["source"] if best is not None
            else str(requirements or "").strip()
        )
        sources = [source]
        if best is not None:
            combined = _combined_source(sentences, best_index, words)
            if combined and combined != source:
                sources.append(combined)
            # Give the normalizer the other sentences that ground the same
            # raw words.  A long requirements sentence often holds the action
            # while a short sentence holds the object; the normalizer must be
            # able to choose the source that supports both.
            best_overlap = len(words & _salient_tokens(source))
            ranked = sorted(
                sentences,
                key=lambda sentence: (
                    len(words & _salient_tokens(sentence["source"])),
                    -len(sentence["source"]),
                ),
                reverse=True,
            )
            for sentence in ranked:
                if len(sources) >= 2:
                    break
                overlap = len(words & _salient_tokens(sentence["source"]))
                if (sentence["source"] != source
                        and overlap >= max(1, best_overlap)
                        and sentence["source"] not in sources):
                    sources.append(sentence["source"])
        chosen = [best] if best is not None else sentences
        if len(sources) > 1:
            chosen = [
                sentence for sentence in sentences
                if any(sentence["source"] == chosen_source
                       or sentence["source"] in chosen_source
                       for chosen_source in sources)
            ]
        grounded_actions = {
            action for action in actions
            if action in _content_tokens(" ".join(sources))
        }
        verbs = sorted({
            verb for sentence in chosen for verb in sentence["verbs"]
        } | grounded_actions)
        objects = sorted({
            obj for sentence in chosen for obj in sentence["objects"]
        })
        qualifiers = sorted({
            qualifier
            for sentence in chosen
            for qualifier in sentence.get("qualifiers", ())
            if normalize(qualifier) in words
            and normalize(qualifier) not in {
                normalize(verb) for verb in verbs
            }
        })
        records.append({
            "id": f"A{index}",
            "raw": raw,
            "source": source,
            "sources": sources,
            "verbs": verbs,
            "objects": objects,
            "qualifiers": qualifiers,
        })
    return records


@lru_cache(maxsize=1)
def _wordnet():
    """The optional nominal morphology source, or None when unavailable."""
    try:
        from nltk.corpus import wordnet
        wordnet.morphy("taxes", "n")
    except (ImportError, LookupError, OSError):
        return None
    return wordnet


def _canonical_token(token):
    lemma = token.lemma_.lower() or token.lower_
    if token.pos_ not in ("NOUN", "PROPN"):
        return lemma
    surface = token.text.lower()
    wordnet = _wordnet()
    if wordnet is not None:
        base = wordnet.morphy(surface, "n")
        # WordNet returns the surface itself when it has no better analysis.
        # In that case spaCy's lemma still handles regular plurals (`rooms`),
        # while a real correction (`taxes -> tax`) wins over it.
        if base and base != surface:
            return base
    return lemma


def canonical_phrase(text):
    """Normalize a canonical verb/object/qualifier.

    Verbs and adjectives use spaCy lemmas.  Nouns prefer WordNet's nominal
    morphology because spaCy's tagger can lemmatize a plural as a different
    valid word (`taxes -> taxis`).  The source surface remains the fallback
    when WordNet is unavailable.
    """
    words = [
        _canonical_token(token)
        for token in _doc(text)
        if not token.is_space and not token.is_punct
    ]
    return " ".join(words)


def candidate_block(records):
    """Render candidates in the normalizer prompt."""
    lines = []
    for record in records or ():
        sources = record.get("sources") or [record["source"]]
        lines.append(f"- {record.get('id', '?')}: {record['raw']}")
        for index, source in enumerate(sources):
            label = "preferred" if index == 0 else "additional"
            lines.append(f"  Source span ({label}): {source}")
        lines.extend([
            f"  Verb candidates: {', '.join(record['verbs']) or '(none)'}",
            f"  Object candidates: {', '.join(record['objects']) or '(none)'}",
        ])
        if record.get("qualifiers"):
            lines.append(
                "  Qualifier candidates: "
                + ", ".join(record["qualifiers"]))
    return "\n".join(lines)
