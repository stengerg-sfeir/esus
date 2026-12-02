#!/usr/bin/env python3
"""Plan or apply review-sidecar reuse after a fresh extraction.

A sidecar is only meaningful for the extraction surface it was reviewed
against. Compare the fresh project's commands, models, services, repositories,
adapters and requirements hash with a reference run. Matching projects may
copy the reviewed sidecars; mismatching projects must be reviewed/regenerated
instead of replaying stale decisions.

Usage:
    python3 scripts/plan_review_sidecars.py RUN_ROOT --reference REF_ROOT
    python3 scripts/plan_review_sidecars.py RUN_ROOT --reference REF_ROOT --copy

The comparison is read-only unless --copy is passed. It writes
<RUN_ROOT>/sidecar_plan.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SIDECARS = (
    "decisions.json",
    "method_slots.json",
    "surface_decisions.json",
    "method_contracts.json",
    "grounding_decisions.json",
    "unique_decisions.json",
    "flag_decisions.json",
    "aggregate_decisions.json",
    "method_programs.json",
    "method_plans.json",
    "method_repairs.json",
)


def load(path, key):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload.get(key) if isinstance(payload, dict) and key in payload else None


def commands(components):
    facade = components.get("facade") if isinstance(components, dict) else None
    if not isinstance(facade, dict):
        return []
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return []
    found = []
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict):
            continue
        found.append([
            command.get("name"),
            sorted(sub.get("name") for sub in command.get("subcommands") or []
                   if isinstance(sub, dict) and sub.get("name")),
        ])
    return sorted(found, key=lambda item: str(item[0]))


def names(values, key):
    return sorted(str(item.get(key) or "") for item in values or []
                  if isinstance(item, dict) and item.get(key))


def signatures(project):
    components = load(project / "components.json", "components")
    models = load(project / "data_models.json", "data_models")
    services = load(project / "service_contracts.json", "service_contracts")
    ports = load(project / "persistence_ports.json", "persistence_ports") or {}
    adapters = load(project / "interaction_adapters.json", "interaction_adapters")
    requirements = project / "requirements.txt"
    requirement_hash = (
        hashlib.sha256(
            requirements.read_text(encoding="utf-8").strip().encode("utf-8")
        ).hexdigest()
        if requirements.is_file() else None)
    service_signatures = {}
    for service in services or []:
        if isinstance(service, dict) and service.get("service_name"):
            service_signatures[service["service_name"]] = names(
                service.get("methods"), "name")
    repo_signatures = {}
    for repo in (ports.get("repositories") if isinstance(ports, dict) else []) or []:
        if isinstance(repo, dict) and repo.get("interface_name"):
            repo_signatures[repo["interface_name"]] = names(
                repo.get("methods"), "name")
    adapter_signature = sorted(
        (str(adapter.get("action_name") or ""),
         str(adapter.get("target_service") or ""),
         str(adapter.get("target_method") or ""))
        for adapter in adapters or [] if isinstance(adapter, dict))
    # Sidecar reuse must be tied to the complete extracted architecture,
    # not only entity/method names. Field types, method parameters, invariants,
    # adapter mappings, and pattern evidence can all change the meaning of a
    # previously reviewed decision while those names remain identical.
    document_keys = {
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
    optional_documents = {"interaction_adapters", "persistence_ports"}
    architecture = {}
    architecture_complete = True
    for key, payload_key in document_keys.items():
        document_path = project / f"{key}.json"
        if not document_path.is_file() and key in optional_documents:
            architecture[key] = None
            continue
        value = load(document_path, payload_key)
        if not document_path.is_file() or value is None:
            architecture_complete = False
        architecture[key] = value
    architecture_hash = None
    if architecture_complete:
        canonical = json.dumps(
            architecture, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"),
        )
        architecture_hash = hashlib.sha256(
            canonical.encode("utf-8")).hexdigest()
    return {
        "requirements_sha256": requirement_hash,
        "architecture_sha256": architecture_hash,
        "commands": commands(components),
        "models": names(models, "name"),
        "services": sorted(service_signatures.items()),
        "repositories": sorted(repo_signatures.items()),
        "adapters": adapter_signature,
    }


def diff(fresh, reference):
    changes = {}
    for key in fresh:
        if fresh.get(key) != reference.get(key):
            changes[key] = {"fresh": fresh.get(key), "reference": reference.get(key)}
    return changes


def valid_sidecar(path, signature):
    """Only reuse a sidecar whose own envelope matches the reference run."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(
        isinstance(payload, dict)
        and signature.get("requirements_sha256")
        and signature.get("architecture_sha256")
        and payload.get("requirements_sha") == signature["requirements_sha256"]
        and payload.get("architecture_sha256") == signature["architecture_sha256"]
    )

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", help="fresh validation run root")
    parser.add_argument("--reference", required=True, help="reviewed reference run")
    parser.add_argument("--copy", action="store_true",
                        help="copy matching sidecars into the fresh run")
    parser.add_argument("--output", default=None,
                        help="plan path (default: <run>/sidecar_plan.json)")
    args = parser.parse_args(argv)

    run = Path(args.run)
    reference = Path(args.reference)
    projects = []
    matched = mismatched = pending = copied = 0
    for fresh_project in sorted(run.glob("prompt_*")):
        if not fresh_project.is_dir():
            continue
        ref_project = reference / fresh_project.name
        fresh_sig = signatures(fresh_project)
        ref_sig = signatures(ref_project)
        if not (fresh_project / "components.json").is_file():
            status = "pending"
            changes = {}
            pending += 1
        elif (fresh_sig["requirements_sha256"] is not None
              and fresh_sig["architecture_sha256"] is not None
              and ref_sig["requirements_sha256"] is not None
              and ref_sig["architecture_sha256"] is not None
              and fresh_sig["requirements_sha256"] == ref_sig["requirements_sha256"]
              and not diff(fresh_sig, ref_sig)):
            status = "match"
            changes = {}
            matched += 1
        else:
            status = "mismatch"
            changes = diff(fresh_sig, ref_sig)
            mismatched += 1
        available_sidecars = [
            name for name in SIDECARS if (ref_project / name).is_file()
        ]
        sidecars = [
            name for name in available_sidecars
            if valid_sidecar(ref_project / name, ref_sig)
        ]
        rejected_sidecars = sorted(set(available_sidecars) - set(sidecars))
        record = {
            "prompt": fresh_project.name,
            "status": status,
            "changes": changes,
            "sidecars": sidecars,
            "rejected_sidecars": rejected_sidecars,
        }
        if status != "match" or rejected_sidecars or not sidecars:
            record["action"] = (
                "review" if status == "mismatch" or rejected_sidecars else "wait"
            )
        else:
            record["action"] = "copy"
            if args.copy:
                for name in sidecars:
                    shutil.copy2(ref_project / name, fresh_project / name)
                record["copied"] = sidecars
                copied += len(sidecars)
        projects.append(record)

    # Root-scoped uniqueness policies span multiple prompt architectures.
    # A per-project match cannot prove that the policy is safe for the whole run.
    root_sidecars = []

    plan = {
        "run": run.name,
        "reference": str(reference),
        "summary": {
            "projects": len(projects),
            "match": matched,
            "mismatch": mismatched,
            "pending": pending,
            "sidecars_copied": copied,
            "root_sidecars_copied": root_sidecars,
        },
        "projects": projects,
    }
    output = Path(args.output) if args.output else run / "sidecar_plan.json"
    output.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    print(json.dumps(plan["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
