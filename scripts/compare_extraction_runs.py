#!/usr/bin/env python3
"""Compare two extraction runs by structure, prose and metadata.

A raw JSON diff overstates instability: a changed description, intention
sentence or invariant wording is not a changed callable interface.  This
script normalizes list order and classifies each project as:

- ``exact``          every tracked document is identical after normalization;
- ``prose-only``     structure is identical, but descriptions/intentions/text
                     differ;
- ``structure``      a name, field, type, method, parameter, command, option,
                     adapter, transform, mapping or invariant kind differs;
- ``metadata-only``  only review/provenance flags differ;
- ``missing``        a document exists in one run but not the other.

Usage:
    python scripts/compare_extraction_runs.py RUN_A RUN_B
    python scripts/compare_extraction_runs.py RUN_A RUN_B --json report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

DOCUMENTS = (
    "data_models",
    "errors",
    "invariants",
    "components",
    "service_contracts",
    "interaction_adapters",
    "persistence_ports",
    "intentions",
)

# Values that carry wording, not behavior.
PROSE_KEYS = frozenset({
    "description", "docstring", "rationale", "note", "notes", "message",
    "summary", "text",
})

# Values that carry review bookkeeping, not behavior or wording.
METADATA_KEYS = frozenset({
    "provenance", "review_required", "mechanical", "confidence", "status",
    "source", "generated_at", "run_id", "model", "prompt_tokens",
    "completion_tokens",
})


def _canon(value):
    """A stable JSON value: sorted mappings and order-insensitive lists."""
    if isinstance(value, dict):
        return {key: _canon(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        items = [_canon(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(
            item, sort_keys=True, ensure_ascii=False, default=str))
    return value


def _walk(value, prose, metadata):
    """Collect prose and metadata values while dropping their keys."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in PROSE_KEYS:
                prose.append(_canon(item))
                continue
            if key in METADATA_KEYS:
                metadata.append([key, _canon(item)])
                continue
            result[key] = _walk(item, prose, metadata)
        return result
    if isinstance(value, list):
        return [_walk(item, prose, metadata) for item in value]
    return value


def split_document(name, body):
    """`(structure, prose, metadata)` for one document body."""
    if name == "intentions":
        # The document is a list of natural-language statements.
        return [], _canon(body), []
    prose: list = []
    metadata: list = []
    structure = _walk(body, prose, metadata)
    return structure, _canon(prose), _canon(metadata)


def _load(run: Path, project: str, name: str):
    path = run / project / f"{name}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload.get(name)


def _same(left, right):
    return json.dumps(_canon(left), sort_keys=True, ensure_ascii=False,
                      default=str) == json.dumps(
                          _canon(right), sort_keys=True, ensure_ascii=False,
                          default=str)


def compare_project(run_a: Path, run_b: Path, project: str):
    changed = []
    structural = []
    prose = []
    metadata = []
    missing = []
    for name in DOCUMENTS:
        left = _load(run_a, project, name)
        right = _load(run_b, project, name)
        if left is None or right is None:
            if left is not right:
                missing.append(name)
            continue
        left_structure, left_prose, left_meta = split_document(name, left)
        right_structure, right_prose, right_meta = split_document(name, right)
        if not _same(left, right):
            changed.append(name)
        if not _same(left_structure, right_structure):
            structural.append(name)
        if not _same(left_prose, right_prose):
            prose.append(name)
        if not _same(left_meta, right_meta):
            metadata.append(name)
    if missing:
        category = "missing"
    elif structural:
        category = "structure"
    elif prose:
        category = "prose-only"
    elif changed or metadata:
        category = "metadata-only"
    else:
        category = "exact"
    return {
        "project": project,
        "category": category,
        "changed": changed,
        "structure": structural,
        "prose": prose,
        "metadata": metadata,
        "missing": missing,
    }


def projects(run: Path):
    return sorted(path.name for path in run.glob("prompt_*") if path.is_dir())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_a", type=Path)
    parser.add_argument("run_b", type=Path)
    parser.add_argument("--json", type=Path, default=None,
                        help="write the full per-project report here")
    parser.add_argument("--details", action="store_true",
                        help="print the first diverging documents per project")
    args = parser.parse_args(argv)

    if not args.run_a.is_dir() or not args.run_b.is_dir():
        print("both arguments must be extraction run directories",
              file=sys.stderr)
        return 2
    names = sorted(set(projects(args.run_a)) | set(projects(args.run_b)))
    reports = [compare_project(args.run_a, args.run_b, name)
               for name in names]
    counts = Counter(report["category"] for report in reports)
    for category in ("exact", "prose-only", "structure", "metadata-only",
                     "missing"):
        if counts[category]:
            print(f"{category}: {counts[category]}")
    if args.details:
        for report in reports:
            if report["category"] in ("exact", "prose-only"):
                continue
            first = (report["structure"] or report["prose"]
                     or report["metadata"] or report["missing"])
            print(f"  {report['project']}: {report['category']} "
                  f"({', '.join(first)})")
    if args.json:
        args.json.write_text(json.dumps({
            "run_a": str(args.run_a),
            "run_b": str(args.run_b),
            "counts": dict(counts),
            "projects": reports,
        }, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
