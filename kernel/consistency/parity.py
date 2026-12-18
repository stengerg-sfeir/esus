"""Conservative cross-platform parity gate for validation runs.

A successful run on one backend is not evidence that the prompt is stable.  The
gate compares the stable specification artifacts and the validation verdict of
Mac and CUDA.  Any mismatch is a parity failure, never a success.
"""

from __future__ import annotations

import json
from pathlib import Path


def _read(path, key):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload.get(key) if isinstance(payload, dict) else payload


def _metrics(prompt_dir):
    try:
        payload = json.loads(
            (Path(prompt_dir) / "metrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _rules(metrics):
    summary = metrics.get("summary") if isinstance(metrics, dict) else {}
    return tuple(sorted(
        item.get("rule") for item in (summary or {}).get("rules") or ()
        if isinstance(item, dict) and item.get("rule")
    ))


def _surface_integrity(root):
    """Structural integrity of the CLI surface: duplicates and unbound leaves.

    Names may legitimately differ between two backends, but a duplicate leaf
    or a leaf no adapter can execute is a structural defect regardless of
    naming.  Keeping that independent from the naming-sensitive surface lets
    parity expose the hidden failure without flagging every renamed command.
    """
    components = _read(root / "components.json", "components") or {}
    invocation = (((components.get("facade") or {}).get("invocation")
                   if isinstance(components, dict) else None) or {})
    commands = invocation.get("commands") if isinstance(invocation, dict) else None
    duplicate_leaves = []
    tops = {}
    for command in commands or ():
        if isinstance(command, dict) and isinstance(command.get("name"), str):
            from kernel.consistency.naming import normalize
            tops.setdefault(normalize(command["name"]), command)
    for command in commands or ():
        if not isinstance(command, dict) or not isinstance(command.get("name"), str):
            continue
        from kernel.consistency.naming import normalize
        for sub in command.get("subcommands") or ():
            if not isinstance(sub, dict) or not isinstance(sub.get("name"), str):
                continue
            top = tops.get(normalize(sub["name"]))
            if top is not None and top is not command:
                duplicate_leaves.append(
                    [command["name"], sub["name"]])
    adapters = _read(root / "interaction_adapters.json",
                     "interaction_adapters") or []
    unbound = []
    try:
        from kernel.codegen import bind_commands
        from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
        bindings, _unmapped = bind_commands(
            adapters, invocation, COMMAND_VERB_STEMS)
        unbound = sorted(
            " ".join(part for part in (command, sub) if part)
            for (command, sub), bound in bindings.items()
            if bound is None
        )
    except Exception:
        unbound = []
    return {
        "duplicate_leaves": sorted(duplicate_leaves),
        "unbound_leaves": unbound,
    }


def signature(prompt_dir):
    """The platform-independent portion of a prompt's extracted spec."""
    root = Path(prompt_dir)
    audit = _read(root / "specification_audit.json", "specification_audit") or {}
    deterministic = audit.get("clauses") if isinstance(audit, dict) else None
    if deterministic:
        clauses = [
            [
                item.get("id"), item.get("kind"), item.get("source"),
                list(item.get("actions") or ()),
                list(item.get("objects") or ()),
            ]
            for item in deterministic if isinstance(item, dict)
        ]
    else:
        # Older archives predate the deterministic audit; keep their
        # clause-intention signature readable.
        clauses = [
            [item.get("clause_id"), item.get("verb"),
             item.get("object"), item.get("qualifier")]
            for item in _read(
                root / "clause_intentions.json", "clause_intentions") or []
            if isinstance(item, dict)
        ]
    plan = _read(root / "capability_plan.json", "capability_plan") or {}
    responsibilities = _read(
        root / "responsibilities.json", "responsibilities") or {}
    services = _read(
        root / "capability_services.json", "capability_services") or {}
    return {
        "clauses": clauses,
        "capabilities": [
            [list(item.get("clause_ids") or ()), item.get("capability")]
            for item in (plan.get("capabilities") or ())
            if isinstance(item, dict)
        ],
        "technical": [
            [list(item.get("clause_ids") or ()), item.get("concern")]
            for item in (plan.get("technical_concerns") or ())
            if isinstance(item, dict)
        ],
        "excluded": sorted(
            [str(clause_id), item.get("owner")]
            for item in (plan.get("excluded_clauses") or ())
            if isinstance(item, dict)
            for clause_id in (item.get("clause_ids") or ())
        ),
        "responsibility_coverage": responsibilities.get("coverage"),
        "service_coverage": services.get("coverage"),
        "surface_integrity": _surface_integrity(root),
    }


def compare_prompt(mac_dir, pod_dir):
    mac_metrics = _metrics(mac_dir)
    pod_metrics = _metrics(pod_dir)
    mac_status = mac_metrics.get("classification")
    pod_status = pod_metrics.get("classification")
    structural_equal = signature(mac_dir) == signature(pod_dir)
    blocker_equal = _rules(mac_metrics) == _rules(pod_metrics)
    if not structural_equal:
        verdict = "parity_mismatch"
        reason = "stable specification artifacts differ"
    elif mac_status != pod_status:
        verdict = "parity_mismatch"
        reason = f"verdict differs: {mac_status!r} vs {pod_status!r}"
    elif not blocker_equal:
        verdict = "parity_mismatch"
        reason = "blocker classes differ"
    elif mac_status == "successful":
        verdict = "parity_success"
        reason = "same spec, same successful verdict"
    else:
        verdict = "parity_review"
        reason = "same spec and same non-success verdict"
    return {
        "verdict": verdict,
        "reason": reason,
        "mac": mac_status,
        "pod": pod_status,
        "structural_equal": structural_equal,
        "blockers_equal": blocker_equal,
    }


def compare_runs(mac_root, pod_root):
    mac_root, pod_root = Path(mac_root), Path(pod_root)
    names = sorted({
        path.name for path in mac_root.iterdir() if path.is_dir()
    } & {
        path.name for path in pod_root.iterdir() if path.is_dir()
    })
    return {
        name: compare_prompt(mac_root / name, pod_root / name)
        for name in names
    }
