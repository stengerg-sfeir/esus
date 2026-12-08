"""Prompt-grounded linguistic candidates for intention normalization.

The parser is deliberately deterministic and CPU-only. The model may choose a
canonical action/object, but only from the candidates this module extracts from
the requirements.
"""

from __future__ import annotations

import os
import re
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


def _content_tokens(text):
    return {
        normalize(token)
        for token in re.findall(r"[A-Za-z0-9]+", str(text or ""))
        if normalize(token)
    }


def parse_requirements(requirements):
    """Return deterministic sentence records with verb/object candidates."""
    doc = _nlp()(str(requirements or ""))
    sentences = []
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
        sentences.append({
            "source": sent.text.strip(),
            "verbs": verbs,
            "objects": objects,
        })
    return sentences


def candidates_for_intentions(requirements, raw_intentions):
    """Map each raw intention to a source sentence and its candidate words."""
    sentences = parse_requirements(requirements)
    records = []
    for raw in raw_intentions or ():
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
            "raw": raw,
            "source": source,
            "verbs": sorted(set(verbs)),
            "objects": sorted(set(objects)),
        })
    return records


def candidate_block(records):
    """Render candidates in the normalizer prompt."""
    lines = []
    for record in records or ():
        lines.extend([
            f"- Raw intention: {record['raw']}",
            f"  Source span: {record['source']}",
            f"  Verb candidates: {', '.join(record['verbs']) or '(none)'}",
            f"  Object candidates: {', '.join(record['objects']) or '(none)'}",
        ])
    return "\n".join(lines)
