"""Data-driven semantic rules used by extraction and contract review.

The classifier catalogues describe what a method looks like. This catalogue
describes what a named rule *does*: stock effects, state transitions, overlap
guards and the extraction-only mappings that used to be hardcoded in repairs.

Keeping the rule data here means a new domain verb, status or field token is a
JSON change, not a new branch in code. The consumers still validate every slot
against the extracted models; a catalog entry never overrides the documents.
"""

from __future__ import annotations

import json
from pathlib import Path

PATTERNS_PATH = Path(__file__).with_name("patterns.json")

_CACHE = None

_REQUIRED = ("pattern_id", "layer", "data")


def load():
    """The catalogue keyed by pattern id."""
    global _CACHE
    if _CACHE is None:
        payload = json.loads(PATTERNS_PATH.read_text(encoding="utf-8"))
        entries = payload.get("patterns")
        if not isinstance(entries, list):
            raise ValueError("pattern rules: 'patterns' must be a list")
        catalog = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("pattern rules: every entry must be an object")
            missing = [key for key in _REQUIRED if key not in entry]
            if missing:
                raise ValueError(
                    f"pattern rules: missing {', '.join(missing)} in {entry!r}")
            pattern_id = entry["pattern_id"]
            if pattern_id in catalog:
                raise ValueError(f"pattern rules: duplicate {pattern_id!r}")
            if not isinstance(entry["data"], dict):
                raise ValueError(
                    f"pattern rules: {pattern_id!r} data must be an object")
            catalog[pattern_id] = entry
        _CACHE = catalog
    return _CACHE


def get(pattern_id):
    """One catalogue entry, or None."""
    return load().get(pattern_id)


def data(pattern_id):
    """The data object of one pattern, or None."""
    entry = get(pattern_id)
    return entry.get("data") if entry is not None else None


def stock_flow():
    return data("STOCK_FLOW") or {}


def state_transition_synthesis():
    return data("STATE_TRANSITION_SYNTHESIS") or {}


def state_transition_text():
    return data("STATE_TRANSITION_TEXT") or {}


def interval_overlap():
    return data("INTERVAL_OVERLAP") or {}


def precondition_error_rules():
    return (data("PRECONDITION_ERROR_RULES") or {}).get("rules") or []


def prose_state_actions():
    return data("PROSE_STATE_ACTIONS") or {}


def state_action_verbs():
    return tuple((data("STATE_ACTION_VERBS") or {}).get("verbs") or ())


def command_families():
    return (data("COMMAND_FAMILIES") or {}).get("families") or {}


def capability_actions():
    return data("CAPABILITY_ACTIONS") or {}


def state_evidence():
    return data("STATE_EVIDENCE") or {}


def contract_repair_words():
    return data("CONTRACT_REPAIR_WORDS") or {}


def command_verb_stems():
    return (data("COMMAND_VERB_STEMS") or {}).get("stems") or {}


def slot_preferences():
    return data("SLOT_PREFERENCES") or {}
