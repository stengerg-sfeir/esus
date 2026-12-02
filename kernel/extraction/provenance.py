"""Fail-closed provenance for decisions tied to extracted architecture.

Requirements hashes alone do not detect a changed schema or method contract.
Reusable sidecars therefore carry both the prompt hash and a canonical hash of
all architecture documents.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def _requirements_sha(text):
    if not isinstance(text, str):
        return None
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

DOCUMENT_KEYS = {
    "intentions": "intentions",
    "invariants": "invariants",
    "data_models": "data_models",
    "components": "components",
    "service_contracts": "service_contracts",
    "interaction_adapters": "interaction_adapters",
    "persistence_ports": "persistence_ports",
    "pattern_matches": "pattern_matches",
    "errors": "errors",
}
OPTIONAL_DOCUMENTS = {"interaction_adapters", "persistence_ports"}


def architecture_sha_from_documents(documents):
    """Hash the complete architecture mapping, or return None if incomplete."""
    if not isinstance(documents, dict):
        return None
    architecture = {}
    for filename, key in DOCUMENT_KEYS.items():
        if key not in documents:
            return None
        if documents[key] is None and filename not in OPTIONAL_DOCUMENTS:
            return None
        architecture[key] = documents[key]
    canonical = json.dumps(
        architecture, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def current_provenance(output_dir):
    """Return both current hashes, or None values when inputs are missing."""
    root = Path(output_dir)
    try:
        requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    except OSError:
        return {"requirements_sha": None, "architecture_sha256": None}
    documents = {}
    for filename, key in DOCUMENT_KEYS.items():
        path = root / f"{filename}.json"
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if filename in OPTIONAL_DOCUMENTS:
                documents[key] = None
                continue
            return {"requirements_sha": _requirements_sha(requirements),
                    "architecture_sha256": None}
        except OSError:
            return {"requirements_sha": _requirements_sha(requirements),
                    "architecture_sha256": None}
        try:
            payload = json.loads(raw)
        except ValueError:
            return {"requirements_sha": _requirements_sha(requirements),
                    "architecture_sha256": None}
        if not isinstance(payload, dict) or key not in payload:
            return {"requirements_sha": _requirements_sha(requirements),
                    "architecture_sha256": None}
        if payload[key] is None:
            return {"requirements_sha": _requirements_sha(requirements),
                    "architecture_sha256": None}
        documents[key] = payload[key]
    return {
        "requirements_sha": _requirements_sha(requirements),
        "architecture_sha256": architecture_sha_from_documents(documents),
    }

def stamp_payload(output_dir, payload):
    """Add current provenance to a sidecar envelope."""
    result = dict(payload) if isinstance(payload, dict) else {}
    result.update(current_provenance(output_dir))
    return result


def provenance_matches(payload, current=None):
    """True only when both current hashes exist and exactly match the envelope."""
    if not isinstance(payload, dict):
        return False
    current = current or {}
    requirements = current.get("requirements_sha")
    architecture = current.get("architecture_sha256")
    return bool(
        requirements and architecture
        and payload.get("requirements_sha") == requirements
        and payload.get("architecture_sha256") == architecture
    )
