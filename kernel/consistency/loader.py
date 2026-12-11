"""Safe loading of the per-step extraction documents.

"Safe" means one unusable file never aborts the run: a missing, unreadable,
malformed or wrongly shaped document becomes a finding and is skipped, so the
remaining checks still run and the report is still produced.
"""

import json
from dataclasses import dataclass
from pathlib import Path

# Steps A-E always run. Step H is skipped when step D declares no persistence, so
# `persistence_ports.json` may legitimately be absent — it is, for the hello-world
# prompt. `interaction_adapters` is optional for a weaker reason: step G is never
# skipped, so the document is absent only when that step failed to produce usable
# JSON. Note that `Documents.missing` is consulted only by checks_persistence (for
# `persistence_ports`), so an absent adapters document currently produces no
# finding at all rather than a tolerated one.
CORE_DOCUMENTS = (
    "intentions",
    "invariants",
    "data_models",
    # Step E' runs before step E and is never skipped: a program without a
    # domain can still fail, and its error types have nowhere else to be
    # recorded. Its document is therefore always written.
    "errors",
    "components",
    "service_contracts",
    # Step F classifies the invariants and contract methods. It is never
    # skipped, so its document is always written and its absence is a defect
    # rather than a tolerated state — which is why nothing checked it before,
    # and why `checks_patterns` now can.
    "pattern_matches",
)
OPTIONAL_DOCUMENTS = (
    "intent_candidates",
    "specification_audit",
    "spec_questions",
    "clause_intentions",
    "canonical_intentions",
    "capability_plan",
    "responsibilities",
    "capability_services",
    "interaction_adapters",
    "persistence_ports",
    "technical_concerns",
)
DOCUMENT_NAMES = CORE_DOCUMENTS + OPTIONAL_DOCUMENTS

LIST_DOCUMENTS = (
    "intentions",
    "intent_candidates",
    "spec_questions",
    "clause_intentions",
    "canonical_intentions",
    "invariants",
    "data_models",
    "errors",
    "service_contracts",
    "interaction_adapters",
    "pattern_matches",
    "technical_concerns",
)


@dataclass
class Documents:
    """The loaded document bodies, plus the names of the absent ones."""

    bodies: dict
    missing: tuple = ()

    def get(self, name, default=None):
        return self.bodies.get(name, default)


def load_requirements(output_dir):
    """The requirements a run was given, when the run recorded them.

    Written beside the documents by `extract_arch.py`. A directory from before
    that change has no such file, and its absence is not a finding: the coverage
    check simply does not run, rather than reporting every older run for a file
    it could not have written.
    """
    path = Path(output_dir) / "requirements.txt"
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def load_documents(output_dir, report):
    """Load every extraction document in `output_dir`.

    Each body is the value under the document's own top-level key:
    data_models.json holds {"data_models": [...]} and yields the array.
    """
    directory = Path(output_dir)
    if not directory.is_dir():
        report.error("missing_directory", f"Output directory not found: {output_dir}")
        return Documents({}, tuple(DOCUMENT_NAMES))

    bodies = {}
    missing = []

    for name in DOCUMENT_NAMES:
        path = directory / f"{name}.json"
        if not path.is_file():
            if name in OPTIONAL_DOCUMENTS:
                missing.append(name)
            else:
                report.error("missing_document", f"MISSING: {path.name}")
            continue

        body = _read_document(path, name, report)
        if body is not None:
            bodies[name] = body

    return Documents(bodies, tuple(missing))


def _read_document(path, name, report):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        report.error("malformed_document", f"UNREADABLE: {path.name}: {error}")
        return None

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        report.error(
            "malformed_document",
            f"MALFORMED: {path.name}: {error.msg} (line {error.lineno}, column {error.colno})",
        )
        return None

    if not isinstance(payload, dict):
        report.error(
            "unexpected_shape",
            f"UNEXPECTED SHAPE: {path.name} should hold a JSON object, "
            f"found {type(payload).__name__}",
        )
        return None

    if name not in payload:
        keys = ", ".join(sorted(payload)) or "none"
        report.error(
            "unexpected_shape",
            f"UNEXPECTED SHAPE: {path.name} has no '{name}' key (found: {keys})",
        )
        return None

    extra_keys = sorted(set(payload) - {name})
    if extra_keys:
        report.warning(
            "unexpected_shape",
            f"UNEXPECTED SHAPE: {path.name} carries unexpected key(s): {', '.join(extra_keys)}",
        )

    body = payload[name]
    expected_type = list if name in LIST_DOCUMENTS else dict
    if not isinstance(body, expected_type):
        kind = "array" if expected_type is list else "object"
        report.error(
            "unexpected_shape",
            f"UNEXPECTED SHAPE: {path.name}['{name}'] should be a JSON {kind}, "
            f"found {type(body).__name__}",
        )
        return None

    return body
