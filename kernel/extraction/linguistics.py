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
    "be", "have", "do", "can", "could", "may", "might", "must",
    "shall", "should", "will", "would", "to",
}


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


def _content_tokens(text):
    return {
        normalize(token.lemma_.lower() or token.lower_)
        for token in _doc(text)
        if not token.is_space and not token.is_punct
        and normalize(token.lemma_.lower() or token.lower_)
    }


def content_tokens(text):
    """Public lemma/token set used by intent grounding checks."""
    return _content_tokens(text)


def sentences(text):
    """Exact prompt sentences from spaCy, without a regex splitter."""
    return [sent.text.strip() for sent in _doc(text).sents if sent.text.strip()]


def parse_requirements(requirements):
    """Return deterministic sentence records with verb/object candidates."""
    doc = _doc(requirements)
    records = []
    for sent in doc.sents:
        verbs = []
        objects = []
        for token in sent:
            if token.pos_ in ("VERB", "AUX"):
                lemma = token.lemma_.lower()
                if lemma not in _AUXILIARY_LEMMAS and lemma not in verbs:
                    verbs.append(lemma)
            if token.pos_ in ("NOUN", "PROPN"):
                value = token.text.lower()
                if value not in objects:
                    objects.append(value)
        records.append({
            "source": sent.text.strip(),
            "verbs": verbs,
            "objects": objects,
        })
    return records


def candidates_for_intentions(requirements, raw_intentions):
    """Map each raw intention to a source sentence and its candidate words."""
    sentences = parse_requirements(requirements)
    records = []
    for index, raw in enumerate(raw_intentions or (), start=1):
        words = _content_tokens(raw)
        best = None
        best_score = 0
        for sentence in sentences:
            score = len(words & _content_tokens(sentence["source"]))
            if score > best_score:
                best = sentence
                best_score = score
        source = best["source"] if best is not None and best_score else str(
            requirements or "").strip()
        verbs = list(best["verbs"]) if best is not None and best_score else [
            verb for sentence in sentences for verb in sentence["verbs"]]
        objects = list(best["objects"]) if best is not None and best_score else [
            obj for sentence in sentences for obj in sentence["objects"]]
        records.append({
            "id": f"A{index}",
            "raw": raw,
            "source": source,
            "verbs": sorted(set(verbs)),
            "objects": sorted(set(objects)),
        })
    return records


def canonical_phrase(text):
    """Normalize a canonical verb/object/qualifier with spaCy lemmas."""
    words = [
        token.lemma_.lower() or token.lower_
        for token in _doc(text)
        if not token.is_space and not token.is_punct
    ]
    return " ".join(words)


def candidate_block(records):
    """Render candidates in the normalizer prompt."""
    lines = []
    for record in records or ():
        lines.extend([
            f"- {record.get('id', '?')}: {record['raw']}",
            f"  Source span: {record['source']}",
            f"  Verb candidates: {', '.join(record['verbs']) or '(none)'}",
            f"  Object candidates: {', '.join(record['objects']) or '(none)'}",
        ])
    return "\n".join(lines)
