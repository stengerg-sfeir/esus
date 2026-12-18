#!/usr/bin/env python3
"""Extract a software architecture from requirements, one step at a time.

Reads the requirements on stdin (or --requirements PATH) and writes one
`<step>.json` per document into the output directory, plus `run.log`. Each
step is handed the names its predecessors produced — in its prompt as an
authoritative list, and in its GBNF grammar as the only strings it can
write — so the documents agree by construction rather than by repair.

With a terminal on stdin, the run continues after writing: the probe
judges the output, and the tie, slot, surface, alias and contract reviews
ask about whatever needs a human, right here — one entry point for the
attended pipeline. With piped stdin (no terminal) it stops after writing
and warns that no human review ran: the documents may be mechanically
generatable while the generated code is still incomplete or wrong. Pass
`--chat`/`--no-chat` to override the default.

Usage:
    python3.12 -m pipeline.extract_arch --model MODEL.gguf --output out/library \\
        --requirements prompts/initial/prompt_library_system.txt
    python3.12 -m pipeline.extract_arch --model MODEL.gguf --output out/library \\
        --requirements prompts/initial/prompt_library_system.txt --chat
    python3.12 -m pipeline.extract_arch --model server --output out/library \\
        --requirements prompts/initial/prompt_library_system.txt --no-chat

`--model server` uses an already-running llama-server instead of loading the
GGUF here. Set LLAMA_SERVER_URL (default http://127.0.0.1:8080) to point at it;
the server's context size and native grammar sampler are used.
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kernel.extraction import adapters_mechanical
from kernel.extraction import downstream
from kernel.extraction import generation_plans
from kernel.extraction import mappings
from kernel.extraction import pipeline as pipeline_module
from kernel.extraction import runner, triage, uniqueness, writer
from kernel.extraction.aliases import apply_aliases, apply_model_fields, load_aliases
from kernel.extraction.server_backend import ServerError
from kernel.extraction.decisions import apply_decisions, load_decisions
from kernel.extraction.provenance import architecture_sha_from_documents
from kernel.extraction.contracts import load_method_contracts, save_method_contracts
from reviews.review_surface import apply_surface_decisions, load_surface_decisions


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--model",
        required=False,
        help="Path to the GGUF model, or `server` to use an already-running "
             "llama-server at LLAMA_SERVER_URL (default "
             "http://127.0.0.1:8080)",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Directory to write the step documents and run.log into",
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help="Apply the deterministic document repairs to an existing output "
             "(no model run); used to heal archived documents after a repair "
             "rule changes",
    )
    parser.add_argument(
        "--context",
        type=int,
        default=8192,
        help="Context size in tokens when loading a GGUF model "
             "(default 8192); ignored with --model server, which uses the "
             "server's n_ctx",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run the consistency checker over the output once the run finishes",
    )
    parser.add_argument(
        "--requirements",
        default=None,
        metavar="PATH",
        help="Read requirements from PATH instead of stdin (needed for chat, "
             "so stdin stays free for answers)",
    )
    chat_group = parser.add_mutually_exclusive_group()
    chat_group.add_argument(
        "--chat",
        dest="chat",
        action="store_true",
        default=None,
        help="After writing, loop: probe, review what needs a human, resume "
             "the earliest step that can heal the rest — keeping a strictly "
             "better state or rolling back — until clean, stuck, or 3 rounds. "
             "The default when stdin is a terminal.",
    )
    chat_group.add_argument(
        "--no-chat",
        dest="chat",
        action="store_false",
        help="Write the documents without human review. This is the default "
             "when stdin is not a terminal; the run warns that the output is "
             "unreviewed.",
    )
    parser.add_argument(
        "--resume-round",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Print only the step plan (name: description), one result line "
             "per step, questions, and the final SUMMARY — full detail stays "
             "in run.log",
    )
    parser.add_argument(
        "--from-step",
        default=None,
        choices=(
            pipeline_module.INTENTIONS,
            pipeline_module.DATA_MODELS,
            pipeline_module.ERRORS,
            pipeline_module.INVARIANTS,
            pipeline_module.COMPONENTS,
            pipeline_module.SERVICE_CONTRACTS,
            pipeline_module.PATTERN_MATCHES,
            pipeline_module.INTERACTION_ADAPTERS,
            pipeline_module.PERSISTENCE_PORTS,
        ),
        help="Resume at one step, chaining from the archived documents instead "
             "of rerunning the whole pipeline (requirements are read from the "
             "output directory's requirements.txt, not stdin)",
    )
    return parser


def resolve_requirements(args):
    """The requirements text from --requirements or stdin, or None when empty."""
    if args.requirements is not None:
        try:
            text = Path(args.requirements).read_text(encoding="utf-8").strip()
        except OSError as error:
            print(f"error: cannot read {args.requirements}: {error}", file=sys.stderr)
            return None
        if not text:
            print(f"error: {args.requirements} is empty", file=sys.stderr)
            return None
        return text
    text = sys.stdin.read().strip()
    if not text:
        print("error: no requirements were provided on stdin", file=sys.stderr)
        return None
    return text


def resolve_chat_mode(args, stdin=None):
    """`(chat, interactive)`; chat defaults to whether stdin is a terminal.

    An explicit --chat or --no-chat always wins. `None` means neither was
    given. A non-terminal chat run is still allowed for scripted answers,
    but the caller must report the output as unreviewed.
    """
    stdin = stdin if stdin is not None else sys.stdin
    try:
        interactive = bool(stdin.isatty())
    except (AttributeError, ValueError):
        interactive = False
    if getattr(args, "resume_round", False):
        # An internal resume child never reviews or prints a verdict; the
        # parent chat loop owns both.
        return False, interactive
    explicit = getattr(args, "chat", None)
    return (interactive if explicit is None else bool(explicit)), interactive


def unreviewed_warning(interactive, explicit_chat):
    """The warning for a run that will not ask a human anything.

    A clean probe means the generator can run, not that its output is
    correct: method behavior, late/duplicate policy and ambiguous surface
    wording are exactly what the reviews settle.
    """
    if explicit_chat is False:
        reason = "--no-chat was given"
    elif not interactive:
        reason = "stdin is not a terminal"
    else:
        reason = "chat review is off"
    return (
        f"warning: {reason}; no human review will run (ties, pattern slots, "
        "surface duplicates/flags, field aliases, method contracts, "
        "inferred uniqueness). "
        "A clean probe only means the generator can run; the generated code "
        "may be incomplete or wrong. Run from a terminal with "
        "--requirements PATH for the default chat review."
    )


def noninteractive_chat_warning():
    """The warning for an explicit --chat whose answers may hit EOF."""
    return (
        "warning: --chat is on but stdin is not a terminal; questions read "
        "from stdin can hit EOF and be skipped. The final summary will mark "
        "the output unreviewed."
    )


# The pipeline plan a --quiet run prints up front: step name and what it
# produces. Keys match `pipeline_module` document names; `errors_repair` is a
# deterministic fix, not a model call, and prints as such.
STEP_PLAN = (
    ("intentions", "the program's own phrases from the requirements"),
    ("data_models", "entities and their fields"),
    ("errors", "application error types"),
    ("invariants", "rules the program must always hold"),
    ("components", "CLI surface and CRUD services"),
    ("service_contracts", "service methods with params and raises"),
    ("errors_repair", "deterministic error-registry fix (no model call)"),
    ("pattern_matches", "pattern classification of invariants and methods"),
    ("interaction_adapters", "CLI input to service-method mapping"),
    ("persistence_ports", "repository interfaces for the entities"),
)

# A per-step generation result, as `StepResult.describe` writes it:
# `[components] 2310 tokens in 76.3s (30.3 tok/s)`, plus the run totals line
# `[run] 11 steps, 18409 generated tokens in 621.2s` — and only that `[run]`
# line, never the requirements/temperature preamble.
STEP_RESULT = __import__("re").compile(r"^\[.+\] \d+ tokens in .*tok/s")
RUN_TOTALS = __import__("re").compile(r"^\[run\] \d+ steps?, \d+ generated tokens in ")


def print_step_plan(out_fn=print, start=None):
    """The steps, one `name: description` line each — the quiet header.

    A resume (`--from-step`) continues a plan already shown by its parent
    run, so it prints nothing: without this every chat-loop round repeats
    the same ten lines.
    """
    if start is not None:
        return
    out_fn("steps:")
    for name, description in STEP_PLAN:
        out_fn(f"  {name}: {description}")


def print_quiet_results(log, out_fn=print):
    """One result line per generation plus the totals; detail stays in run.log."""
    for line in log.lines:
        if STEP_RESULT.match(line) or RUN_TOTALS.match(line):
            out_fn(line)


def write_extraction_metrics(output_dir, results):
    """Keep per-attempt selection beside the documents.

    The run log remains the human record; this sidecar is the machine-readable
    one. A retry that was generated and then rejected still consumed tokens,
    so the totals separate the attempt that survived from the ones discarded
    by `_settle_retry` or by the truncation loop.
    """
    calls = [{
        "label": result.label,
        "tokens": int(result.tokens or 0),
        "selected": bool(getattr(result, "selected", False)),
        "truncated": bool(result.truncated),
        "budget": result.budget,
        "seconds": round(float(result.seconds or 0.0), 3),
        "prompt_tokens": result.prompt_tokens,
    } for result in results]
    kept = [call for call in calls if call["selected"]]
    discarded = [call for call in calls if not call["selected"]]
    payload = {
        "calls": calls,
        "totals": {
            "calls": len(calls),
            "calls_kept": len(kept),
            "calls_discarded": len(discarded),
            "tokens_out": sum(call["tokens"] for call in calls),
            "tokens_out_kept": sum(call["tokens"] for call in kept),
            "tokens_out_retry": sum(call["tokens"] for call in discarded),
            "tokens_out_discarded": sum(call["tokens"] for call in discarded),
            "tokens_prompt": sum(call["prompt_tokens"] or 0 for call in calls),
            "seconds": round(sum(call["seconds"] for call in calls), 3),
        },
    }
    path = Path(output_dir) / "extraction_metrics.json"
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return path


def chat_flow(output_dir, out_fn=print, tie_runner=None, alias_runner=None,
              surface_runner=None, slot_runner=None, contract_runner=None,
              unique_runner=None, spec_runner=None):
    """Probe, ask, re-probe: the attended tail of an extraction run.

    Runs the probe over `output_dir`; when ties need a human, runs the tie
    review, pattern slots get the slot review, surface duplicates/flags the
    surface review, field pairs the alias review, method behavior facts the
    contract review, and inferred uniqueness the uniqueness review. Slots
    run before the surface review because a
    parameterless filter (`find_active_members`) is only a routable surface
    candidate once its slot answer says what it filters. Structural blockers
    (missing commands, uncovered fields, unknown model fields) are reported,
    never asked — no answer the user can type fixes those; a rerun or a code
    fix does. Returns the remaining blockers (a list — the loop judges them
    without re-probing).
    `*_runner` override the reviews (output_dir -> (asked, answered)) for
    tests.
    """
    import pipeline.probe_readiness as probe_readiness
    import reviews.review_aliases as review_aliases
    import reviews.review_contracts as review_contracts
    import reviews.review_slots as review_slots
    import reviews.review_spec as review_spec
    import reviews.review_surface as review_surface
    import reviews.review_ties as review_ties
    import reviews.review_uniqueness as review_uniqueness

    specification_questions = review_spec.collect_questions(str(output_dir))
    if specification_questions:
        out_fn(
            f"{len(specification_questions)} specification question(s) need a "
            f"human — starting the specification review")
        (spec_runner or review_spec.run_review)(str(output_dir))

    unique_questions, _ = review_uniqueness.collect_questions(str(output_dir))
    if unique_questions:
        out_fn(f"{len(unique_questions)} uniqueness question(s) need a human — "
               f"starting the uniqueness review")
        (unique_runner or review_uniqueness.run_review)(str(output_dir))

    name = os.path.basename(str(output_dir).rstrip(os.sep))
    blockers, _, _ = probe_readiness.check_prompt(name, str(output_dir))
    questions = probe_readiness.open_questions(str(output_dir))
    if questions:
        out_fn(f"{questions} tie(s) need a human — starting the tie review")
        (tie_runner or review_ties.run_review)(str(output_dir))
    # Slots first: a parameterless filter such as `find_active_members` is a
    # stub until its slot answer says which field/value it filters, and a
    # stub is not a routable surface candidate. Asking surface first turns
    # `member list --active-only` into a false "drop only" question.
    slot_questions, _ = review_slots.collect_slots(str(output_dir))
    if slot_questions:
        out_fn(f"{len(slot_questions)} pattern slot(s) need a human — "
               f"starting the slot review")
        (slot_runner or review_slots.run_review)(str(output_dir))
    duplicates, _ = review_surface.collect_duplicates(str(output_dir))
    # A declared flag that selects nothing is a surface question too
    # (`member list -active-only` parsed and printed every member). It is
    # not a duplicate node, so the old duplicate-only test skipped it and
    # the chat loop never asked. Ask both kinds through the one review.
    routes, _ = review_surface.collect_routes(str(output_dir))
    surface_questions = len(duplicates) + len(routes)
    if surface_questions:
        out_fn(f"{surface_questions} surface node/flag(s) need a human — "
               f"starting the surface review")
        (surface_runner or review_surface.run_review)(str(output_dir))
    pairs, _ = review_aliases.collect_questions(str(output_dir))
    if pairs:
        out_fn(f"{len(pairs)} field mapping(s) need a human — starting the alias review")
        (alias_runner or review_aliases.run_review)(str(output_dir))
    contract_questions, _ = review_contracts.collect_contracts(str(output_dir))
    if contract_questions:
        out_fn(f"{len(contract_questions)} method contract(s) need a human — "
               f"starting the contract review")
        (contract_runner or review_contracts.run_review)(str(output_dir))
    final, _, _ = probe_readiness.check_prompt(name, str(output_dir))
    out_fn(f"chat: {len(final)} blocker(s) remain")
    for finding in final:
        out_fn(f"  - [{finding.rule}] {finding.message}")
    return final


def repair_existing(output_dir):
    """Re-run the deterministic repairs over archived documents, no model.

    The repairs are part of extraction, not a hand edit: they add a missing
    optional flag the requirements name, expose a required adapter field on
    the leaf that can supply it, and drop placeholders/duplicate surface
    nodes. This path exists so a repair-rule change can heal an existing
    extraction without regenerating its model-written content.
    """
    from kernel.consistency.loader import load_documents, load_requirements
    from kernel.consistency.report import Report
    from types import SimpleNamespace
    from kernel.extraction import (
        adapters_mechanical, components_completion, dedupe, interfaces,
        repairs, repository_contracts, surface_completion,
    )

    directory = Path(output_dir)
    report = Report(directory.name)
    documents = load_documents(str(directory), report).bodies
    if report.errors:
        print(f"error: {directory} holds unusable documents:", file=sys.stderr)
        for finding in report.errors:
            print(f"  {finding.render()}", file=sys.stderr)
        return 1
    requirements = load_requirements(str(directory))
    if not requirements:
        print(f"error: {directory} has no requirements.txt", file=sys.stderr)
        return 1

    log = writer.RunLog(None)
    recorded = load_decisions(str(directory))
    if recorded and isinstance(
            documents.get(pipeline_module.PATTERN_MATCHES), list):
        documents[pipeline_module.PATTERN_MATCHES] = apply_decisions(
            documents.get(pipeline_module.PATTERN_MATCHES), recorded, log,
            requirements_text=requirements,
        )
    components = documents.get(pipeline_module.COMPONENTS)
    models = documents.get(pipeline_module.DATA_MODELS)
    adapters = documents.get(pipeline_module.INTERACTION_ADAPTERS)
    services = documents.get(pipeline_module.SERVICE_CONTRACTS)
    if isinstance(models, list):
        models = repairs.repair_requirement_fields(models, requirements, log)
        models = repairs.repair_join_models(models, requirements, log)
        documents[pipeline_module.DATA_MODELS] = models
        ports_doc = documents.get(pipeline_module.PERSISTENCE_PORTS)
        if isinstance(ports_doc, dict):
            repairs.repair_entity_mapping_keys(ports_doc, models, log)
            documents[pipeline_module.PERSISTENCE_PORTS] = ports_doc
        repairs.repair_primary_key_uniqueness(models, log)
        repairs.repair_primary_key_foreign_keys(models, log)
        repairs.repair_primary_key_foreign_key_names(models, log)
        repairs.repair_period_field_types(
            models, requirements, log, documents.get(pipeline_module.INVARIANTS))
    errors = documents.get(pipeline_module.ERRORS)
    services = repairs.repair_generic_type_spellings(services, models, log)
    services = repairs.repair_id_param_types(services, models, log)
    services = repairs.repair_mapping_create_params(services, models, log)
    if isinstance(services, list):
        resp_doc = documents.get(pipeline_module.RESPONSIBILITIES)
        responsibilities = (
            resp_doc.get("responsibilities")
            if isinstance(resp_doc, dict) else resp_doc) or []
        services = repairs.repair_planned_service_actions(
            services, models, responsibilities,
            documents.get(pipeline_module.CAPABILITY_SERVICES),
            requirements, log)
        services = repairs.repair_named_service_methods(
            services, models, errors, requirements, log)
        services, removed = dedupe.deduplicate(
            pipeline_module.SERVICE_CONTRACTS, services)
        if removed:
            log.write(
                f"[ok] step persistence: removed {removed} duplicate service "
                "method name(s)"
            )
        errors, services = repairs.repair_unknown_raises(
            errors, services, requirements, log)
        services = repairs.repair_nested_declarations(
            services, log, document=pipeline_module.SERVICE_CONTRACTS)
        documents[pipeline_module.ERRORS] = errors
        documents[pipeline_module.SERVICE_CONTRACTS] = services
    if isinstance(components, dict):
        components = repairs.repair_crud_requirements(
            components, models, requirements, log)
        documents[pipeline_module.COMPONENTS] = components
        repairs.repair_persistence_consistency(components, log)
        repairs.repair_empty_domain_components(components, models, log)
        persistence = components.get("persistence")
        if not (isinstance(persistence, dict) and persistence.get("required")):
            documents.pop(pipeline_module.PERSISTENCE_PORTS, None)
        repairs.repair_missing_surface(components, requirements, models, log)
        repairs.repair_option_types(components, models, log)
        repairs.repair_missing_method_flags(
            components, requirements, services, log,
            decisions=repairs.load_flag_decisions(str(directory)))
        repairs.repair_placeholder_subcommands(components, log)
        repairs.repair_argument_signature_subcommands(components, log)
        repairs.repair_flat_command_duplicates(components, log)
        repairs.repair_surface_to_command_lines(
            components, models, requirements, log)
        repairs.repair_duplicate_flat_crud_commands(
            components, requirements, log)
        repairs.repair_missing_surface(components, requirements, models, log)
        components_completion.complete_crud_entities(components, models, log)
    ports = documents.get(pipeline_module.PERSISTENCE_PORTS)
    if isinstance(ports, dict):
        ports = repairs.repair_generic_type_spellings(ports, models, log)
        ports, removed = dedupe.deduplicate(
            pipeline_module.PERSISTENCE_PORTS, ports)
        if removed:
            log.write(
                f"[ok] step persistence: removed {removed} duplicate method or "
                "parameter name(s)"
            )
        documents[pipeline_module.PERSISTENCE_PORTS] = ports
        documents[pipeline_module.DATA_MODELS] = (
            repairs.repair_missing_relation_filters(
                models,
                ports.get("repositories") if isinstance(ports, dict) else None,
                log))
        models = documents[pipeline_module.DATA_MODELS]
        repairs.repair_mapping_create_params(
            ports.get("repositories") if isinstance(ports, dict) else None,
            models, log)
        repairs.repair_create_missing_fields(ports, models, log)
        repairs.repair_required_create_fields(ports, models, log)
    services = documents.get(pipeline_module.SERVICE_CONTRACTS) or []
    repairs.repair_parameter_names(
        services, documents.get(pipeline_module.DATA_MODELS) or [], log)
    repairs.repair_numeric_parameter_types(services, log)
    repairs.repair_create_parameter_names(
        services, documents.get(pipeline_module.DATA_MODELS) or [], log)
    if isinstance(documents.get(pipeline_module.PERSISTENCE_PORTS), dict):
        repositories = documents[pipeline_module.PERSISTENCE_PORTS].get(
            "repositories") or []
        repairs.repair_parameter_names(
            repositories, documents.get(pipeline_module.DATA_MODELS) or [], log)
        repairs.repair_numeric_parameter_types(repositories, log)
        repairs.repair_create_parameter_names(
            repositories, documents.get(pipeline_module.DATA_MODELS) or [], log)
    repairs.repair_create_signature_fields(
        documents.get(pipeline_module.SERVICE_CONTRACTS) or [],
        documents.get(pipeline_module.DATA_MODELS) or [], log)
    services = repairs.repair_create_key_parameters(
        documents.get(pipeline_module.SERVICE_CONTRACTS) or [],
        documents.get(pipeline_module.DATA_MODELS) or [], log,
        requirements=requirements)
    documents[pipeline_module.SERVICE_CONTRACTS] = services
    services = repairs.repair_total_count_parameters(
        services, documents.get(pipeline_module.DATA_MODELS) or [], log)
    services = repairs.repair_prose_query_actions(
        services, documents.get(pipeline_module.DATA_MODELS) or [],
        requirements, log)
    documents[pipeline_module.SERVICE_CONTRACTS] = services
    ports_for_signature = documents.get(pipeline_module.PERSISTENCE_PORTS)
    if isinstance(ports_for_signature, dict):
        repairs.repair_create_signature_fields(
            ports_for_signature.get("repositories") or [],
            documents.get(pipeline_module.DATA_MODELS) or [], log)
        repairs.repair_total_count_parameters(
            ports_for_signature.get("repositories") or [],
            documents.get(pipeline_module.DATA_MODELS) or [], log)
    services = documents.get(pipeline_module.SERVICE_CONTRACTS) or []
    if isinstance(services, list) and isinstance(components, dict):
        components = repairs.repair_service_entities(
            components, models, services, log)
        services = repairs.repair_required_create_parameters(
            services, models, log)
        components = repairs.repair_delete_capabilities(
            components, services, models, log)
        documents[pipeline_module.COMPONENTS] = components
        crud_ops = [
            SimpleNamespace(entity=item.get("entity"),
                            operations=item.get("operations") or [])
            for item in components.get("crud_services") or []
            if isinstance(item, dict) and item.get("entity")
        ]
        services = repository_contracts.complete(
            services, models, crud_ops, errors, log)
        services = repository_contracts.complete_methods(
            services, models, crud_ops, errors, log)
        services = repairs.repair_missing_key_parameters(services, models, log)
        documents[pipeline_module.SERVICE_CONTRACTS] = services
        if isinstance(ports_for_signature, dict):
            ports_for_signature = interfaces.complete_missing_repositories(
                ports_for_signature, services, log)
            mapped = {
                item.get("entity")
                for item in ports_for_signature.get("entity_mappings") or []
                if isinstance(item, dict) and item.get("entity")
            }
            missing_entities = [
                repository.get("entity")
                for repository in ports_for_signature.get("repositories") or []
                if isinstance(repository, dict)
                and repository.get("entity") not in mapped
            ]
            if missing_entities:
                ports_for_signature.setdefault("entity_mappings", []).extend(
                    mappings.entity_mappings(
                        documents.get(pipeline_module.DATA_MODELS) or [],
                        missing_entities))
            ports_for_signature["repositories"] = (
                repository_contracts.complete_methods(
                    ports_for_signature.get("repositories") or [],
                    models, crud_ops, errors, log))
            documents[pipeline_module.PERSISTENCE_PORTS] = ports_for_signature
        surface_completion.complete(
            components, services, models, requirements, log)
        repairs.repair_surface_to_command_lines(
            components, models, requirements, log)
        repairs.repair_duplicate_flat_crud_commands(
            components, requirements, log)
        repairs.repair_missing_surface(components, requirements, models, log)
        documents[pipeline_module.COMPONENTS] = components
    repairs.repair_ungrounded_methods(
        documents, requirements, documents.get(pipeline_module.INTENTIONS), log)
    services = documents.get(pipeline_module.SERVICE_CONTRACTS) or []
    ports = documents.get(pipeline_module.PERSISTENCE_PORTS) or {}
    if isinstance(services, list) and isinstance(ports, dict):
        repairs.repair_requirement_create_params(
            services, ports.get("repositories") or [], models, log)
        documents[pipeline_module.SERVICE_CONTRACTS] = services
        documents[pipeline_module.PERSISTENCE_PORTS] = ports
    adapters = documents.get(pipeline_module.INTERACTION_ADAPTERS) or []
    if isinstance(adapters, list):
        repairs.repair_capability_adapters(
            components, services, adapters, models, requirements, log)
        repositories = (ports.get("repositories")
                        if isinstance(ports, dict) else None) or []
        repairs.repair_aggregate_create_adapters(
            components, adapters, services, repositories, models, log)
        repairs.repair_adapter_transforms(adapters, log, services)
        repairs.repair_adapter_id_transforms(adapters, services, log)
        repairs.repair_adapter_lookup_entities(
            adapters, services, repositories, models, log)
        repairs.repair_adapter_targets(adapters, services, log)
        repairs.repair_adapter_field_names(adapters, services, models, log)
        repairs.repair_create_adapter_fields(adapters, services, models, log)
        repairs.repair_adapter_missing_params(
            adapters, services, models, log, repositories=repositories)
        adapters = repairs.repair_duplicate_adapters(adapters, log)
        adapters = repairs.repair_duplicate_action_adapters(adapters, log)
        documents[pipeline_module.INTERACTION_ADAPTERS] = adapters
        repairs.repair_missing_adapter_flags(
            components, adapters, services, models, log)
        repairs.repair_missing_filter_actions(
            components, adapters, services, models, log)
        repairs.repair_delete_adapter_fields(adapters, log)
        repairs.repair_delete_surface(components, log)
        repairs.repair_surface_from_adapters(
            components, adapters, models, services, requirements, log)
        derived, reason = adapters_mechanical.derive_adapters(
            components, services, models, requirements, allow_prose=True)
        if derived is not None and len(derived) > len(adapters or []):
            documents[pipeline_module.INTERACTION_ADAPTERS] = derived
            log.write(
                f"[ok] step adapters: {len(derived)} adapter(s) re-derived "
                "after surface repairs")
        elif reason and log is not None:
            log.write(
                f"[!] step adapters: mechanical re-derivation declined "
                f"({reason}) — keeping the existing adapters")
        adapters = adapters_mechanical.complete_missing(
            components, services, models, adapters, requirements, log)
        adapters = repairs.repair_duplicate_adapters(adapters, log)
        adapters = repairs.repair_duplicate_action_adapters(adapters, log)
        repairs.repair_adapter_surface_fields(components, adapters, log)
        repairs.repair_unbacked_flat_commands(
            components, services, adapters, log)
        repairs.repair_unbacked_subcommands(
            components, services, requirements, log)
        documents[pipeline_module.COMPONENTS] = components
        documents[pipeline_module.INTERACTION_ADAPTERS] = adapters
        if isinstance(ports, dict):
            # Step H can discover a custom repository method that step E did
            # not write; merge it before unification, as the live pipeline
            # does. Without this, repairing an archive narrows the interface
            # to E's method set and drops a grounded search/filter method.
            services = interfaces.merge_repository_methods(
                services, ports, log)
            documents[pipeline_module.SERVICE_CONTRACTS] = services
            documents[pipeline_module.PERSISTENCE_PORTS] = (
                interfaces.unify_repository_interfaces(ports, services, log))
    # A custom create method can be added by the repository completion after
    # the first required-field pass. Re-run both passes on the final method
    # set so `createOrderItem` receives the model fields it cannot insert.
    ports = documents.get(pipeline_module.PERSISTENCE_PORTS)
    if isinstance(ports, dict):
        repairs.repair_parameter_names(
            ports.get("repositories") or [],
            documents.get(pipeline_module.DATA_MODELS) or [], log)
        repairs.repair_numeric_parameter_types(
            ports.get("repositories") or [], log)
        repairs.repair_create_parameter_names(
            ports.get("repositories") or [],
            documents.get(pipeline_module.DATA_MODELS) or [], log)
        repairs.repair_required_create_fields(
            ports, documents.get(pipeline_module.DATA_MODELS) or [], log)
    services = repairs.repair_orphan_capability_methods(
        documents.get(pipeline_module.SERVICE_CONTRACTS),
        documents.get(pipeline_module.INTERACTION_ADAPTERS), log)
    capability_services_doc = documents.get(pipeline_module.CAPABILITY_SERVICES)
    planned_services = [
        item.get("service_name")
        for item in ((capability_services_doc or {}).get("services") or [])
        if isinstance(item, dict) and item.get("service_name")
    ] if isinstance(capability_services_doc, dict) else []
    services = repairs.prune_unreferenced_service_methods(
        services,
        documents.get(pipeline_module.INTERACTION_ADAPTERS), log,
        planned_services=planned_services)
    documents[pipeline_module.SERVICE_CONTRACTS] = services
    ports_snapshot = documents.get(pipeline_module.PERSISTENCE_PORTS)
    repository_snapshot = (
        ports_snapshot.get("repositories")
        if isinstance(ports_snapshot, dict) else ()) or ()
    documents[pipeline_module.PATTERN_MATCHES] = (
        repairs.prune_orphan_contract_patterns(
            documents.get(pipeline_module.PATTERN_MATCHES),
            services, repository_snapshot, log))
    repairs.repair_delegation_signatures(
        services, documents.get(pipeline_module.PERSISTENCE_PORTS), log)
    # A capability method was copied into the persistence port when the two
    # documents were unified.  Dropping it from E alone leaves the port
    # declaring a method the service no longer has, so E's method set is
    # re-applied after the removal.
    ports = documents.get(pipeline_module.PERSISTENCE_PORTS)
    if isinstance(ports, dict):
        ports = interfaces.unify_repository_interfaces(ports, services, log)
        documents[pipeline_module.PERSISTENCE_PORTS] = ports
    repositories = (ports.get("repositories")
                    if isinstance(ports, dict) else None) or []
    documents[pipeline_module.PATTERN_MATCHES] = repairs.repair_paginated_patterns(
        documents.get(pipeline_module.PATTERN_MATCHES), services,
        repositories, log)
    documents[pipeline_module.PATTERN_MATCHES] = (
        repairs.repair_compound_aggregate_patterns(
            documents.get(pipeline_module.PATTERN_MATCHES), log))
    documents[pipeline_module.PATTERN_MATCHES] = (
        repairs.repair_unsupported_price_margins(
            documents.get(pipeline_module.PATTERN_MATCHES), log))
    contracts, _dropped_contracts = load_method_contracts(
        str(directory), requirements)
    contracts = repairs.repair_holder_names(documents, contracts, log)
    if contracts:
        contracts = repairs.repair_contracts(
            contracts, services, repositories, models, requirements, log)
        # Save after the repaired documents are written: stamping now would
        # bind the sidecar to the pre-repair architecture, and the next load
        # would discard it as predated.
    downstream_decisions = downstream.load_decisions(
        str(directory), requirements)
    if downstream_decisions:
        contracts = downstream.apply_contracts(
            contracts, downstream_decisions)
        documents[pipeline_module.PATTERN_MATCHES] = (
            downstream.apply_patterns(
                documents.get(pipeline_module.PATTERN_MATCHES),
                downstream_decisions))
    if isinstance(components, dict):
        decisions = load_surface_decisions(directory)
        if decisions:
            documents[pipeline_module.COMPONENTS] = apply_surface_decisions(
                components, decisions, log, requirements_text=requirements)
    if isinstance(models, list) and isinstance(
            documents.get(pipeline_module.INVARIANTS), list):
        models, invariants = uniqueness.finalize(
            models, documents[pipeline_module.INVARIANTS],
            directory, requirements, log)
        documents[pipeline_module.DATA_MODELS] = models
        documents[pipeline_module.INVARIANTS] = invariants
    for path in writer.write_documents(directory, documents):
        print(f"[write] {path}")
    if contracts:
        # The repaired documents are now the provenance authority. Merge the
        # stock effects into the in-memory records before stamping the
        # sidecar; reloading here would drop the status contract as predated
        # and reintroduce the status-only synthesis.
        from reviews import review_contracts
        context = review_contracts.generator.load_context(str(directory))
        merged = review_contracts.merge_inferred_stock_effects(
            context, contracts, only_existing=True)
        save_method_contracts(str(directory), contracts)
        if merged:
            print(f"[ok] method contracts: merged {merged} inferred stock effect(s)")
    return 0


def main():
    args = build_parser().parse_args()
    return run(args)


def triage_shortcut(output_dir, requirements, log, args, outcome):
    """Write the minimal documents for a no-domain prompt and stop.

    The generator's degenerate path writes one `app.py` from the requirements;
    it needs the document files only because the normal gate reads them.  No
    extraction step has anything to add here, so the run is one model call.
    """
    directory = Path(output_dir)
    documents = {
        pipeline_module.INTENTIONS: [],
        pipeline_module.DATA_MODELS: [],
        pipeline_module.ERRORS: [],
        pipeline_module.INVARIANTS: [],
        pipeline_module.COMPONENTS: {
            "facade": {"type": "cli", "technology": "none",
                       "invocation": None},
            "persistence": {"required": False, "technology": None},
            "crud_services": [],
        },
        pipeline_module.SERVICE_CONTRACTS: [],
        pipeline_module.PATTERN_MATCHES: [],
        pipeline_module.INTERACTION_ADAPTERS: [],
    }
    # A rerun in place must not leave a previous domain run's plans or code
    # beside the new empty architecture; the fallback writes only app.py.
    for stale in ("method_plans.json", "command_group.json",
                  "llm_stub_answers.json"):
        path = directory / stale
        if path.is_file():
            path.unlink()
    generated = directory / "generated"
    if generated.exists():
        shutil.rmtree(generated)
    speed = outcome.tokens / outcome.seconds if outcome.seconds else 0.0
    log.write(
        f"[triage] {outcome.tokens} tokens in {outcome.seconds:.1f}s "
        f"({speed:.1f} tok/s, {outcome.prompt_tokens} prompt) — {outcome.answer}"
    )
    log.write("[ok] triage: no domain data model — extraction skipped")
    for path in writer.write_documents(directory, documents):
        log.write(f"[write] {path}")
    log.write(f"[write] {writer.write_requirements(directory, requirements)}")
    log.write(
        f"[run] 1 step, {outcome.tokens} generated tokens in "
        f"{outcome.seconds:.1f}s"
    )
    log.flush()
    if getattr(args, "quiet", False):
        print_quiet_results(log)
    status = 0
    if getattr(args, "check", False):
        status = check_output(directory, quiet=getattr(args, "quiet", False))
    report_verdict(directory, out_fn=print, reviewed=False)
    return status


def run(args):
    """One extraction round (initial or resume); returns the exit code."""

    output_dir = Path(args.output)
    if getattr(args, "repair", False):
        return repair_existing(output_dir)
    if not args.model:
        print("error: --model is required unless --repair is used", file=sys.stderr)
        return 2
    start = args.from_step
    chat, interactive = resolve_chat_mode(args)
    internal_resume = bool(getattr(args, "resume_round", False))
    if not chat and not internal_resume:
        print(unreviewed_warning(interactive, getattr(args, "chat", None)),
              file=sys.stderr)
    elif not interactive and not internal_resume:
        print(noninteractive_chat_warning(), file=sys.stderr)
    if chat and args.requirements is None and start is None:
        # Questions arrive over stdin: a piped requirements text would leave
        # every question at EOF, silently skipping the whole point of chat.
        print("error: chat needs --requirements PATH (stdin stays free for "
              "answers); pass --no-chat to extract unreviewed",
              file=sys.stderr)
        return 2
    if start is None:
        requirements = resolve_requirements(args)
        if requirements is None:
            return 1
        preloaded = {}
    else:
        # Resuming: the archived requirements are the run's own, so the rerun
        # judges itself against what it was actually given — never against a
        # retyped prompt on stdin.
        from kernel.consistency.loader import load_documents, load_requirements
        from kernel.consistency.report import Report

        requirements = load_requirements(str(output_dir))
        if not requirements:
            print(f"error: {output_dir} has no requirements.txt to resume from",
                  file=sys.stderr)
            return 1
        report = Report(output_dir.name)
        preloaded = load_documents(str(output_dir), report).bodies
        if report.errors:
            print(f"error: {output_dir} holds unusable documents:",
                  file=sys.stderr)
            for finding in report.errors:
                print(f"  {finding.render()}", file=sys.stderr)
            return 1

    log = writer.RunLog(output_dir / writer.RUN_LOG_NAME,
                        quiet=getattr(args, "quiet", False))
    if getattr(args, "quiet", False):
        print_step_plan(start=start)
    log.write(f"[run] requirements: {len(requirements)} characters")
    log.write(f"[run] temperature={pipeline_module.TEMPERATURE} seed={pipeline_module.SEED}")
    if start is not None:
        log.write(f"[run] resuming at step {start} from archived documents")
        # RunLog overwrites on flush: carry the earlier rounds forward, or
        # every resume erases the history that explains the current documents.
        try:
            previous = (output_dir / writer.RUN_LOG_NAME).read_text(encoding="utf-8").splitlines()
        except OSError:
            previous = []
        if previous:
            log.lines[:0] = previous + ["[run] --- resumed ---"]

    try:
        extractor = runner.load_model(
            args.model, context_size=args.context, logits_all=False,
            quiet=getattr(args, "quiet", False),
            parallel=(pipeline_module.PARALLEL and start is None),
        )
    except ServerError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    triage_result = None
    if (os.environ.get("ESUS_DOMAIN_TRIAGE") == "1"
            and start is None and not internal_resume):
        triage_result = triage.classify(
            extractor, requirements, seed=pipeline_module.SEED)
        if triage_result.answer == "N":
            return triage_shortcut(output_dir, requirements, log, args,
                                   triage_result)
        speed = (triage_result.tokens / triage_result.seconds
                 if triage_result.seconds else 0.0)
        log.write(
            f"[triage] {triage_result.tokens} tokens in "
            f"{triage_result.seconds:.1f}s ({speed:.1f} tok/s, "
            f"{triage_result.prompt_tokens} prompt) — "
            f"{triage_result.answer}; running the architecture steps"
        )

    # A frozen method contract names the canonical service holder.  Feed it
    # back into the service plan so a model that picks a longer synonym
    # (`OrderProductAndProductService`) cannot orphan the decision.
    frozen = downstream.load_decisions(str(output_dir), requirements)
    preferred_service_names = sorted({
        str((item.get("value") or {}).get("holder") or "").strip()
        for item in frozen
        if item.get("kind") == "method_contract"
        and isinstance(item.get("value"), dict)
        and str((item.get("value") or {}).get("holder") or "").strip()
    })
    service_owner_decisions = [
        item.get("value") for item in frozen
        if item.get("kind") == "service_owner"
        and isinstance(item.get("value"), dict)
    ]
    # Step F reads last-token logits from the extractor's own context, so the
    # GGUF is loaded once. The high-level `logprobs` API would need a second
    # `logits_all=True` context; `_next_token_logprobs` avoids that.
    pipeline = pipeline_module.Pipeline(
        extractor,
        log=log,
        progress_fn=lambda name, summary: print(f"{name}: {summary}"),
        preferred_service_names=preferred_service_names,
        service_owner_decisions=service_owner_decisions,
    )
    pipeline.documents.update(preloaded)
    documents = pipeline.run(requirements, start=start)
    # Grounding can drop a duplicated state service after step E. Restore the
    # not-found raises on the final readers so the registry stays reachable.
    if isinstance(documents.get(pipeline_module.SERVICE_CONTRACTS), list):
        from kernel.extraction import repairs as extraction_repairs
        documents[pipeline_module.SERVICE_CONTRACTS] = (
            extraction_repairs.repair_reader_not_found_raises(
                documents.get(pipeline_module.SERVICE_CONTRACTS),
                documents.get(pipeline_module.DATA_MODELS),
                documents.get(pipeline_module.ERRORS),
                log,
                force=True,
            )
        )

    # A human decision outranks a coin flip: re-apply the recorded answers to
    # near-tied classifications, so one review settles each tie permanently.
    recorded = load_decisions(
        output_dir, architecture_sha_from_documents(documents))
    if recorded and isinstance(documents.get(pipeline_module.PATTERN_MATCHES), list):
        documents[pipeline_module.PATTERN_MATCHES] = apply_decisions(
            documents[pipeline_module.PATTERN_MATCHES], recorded, log,
            requirements_text=requirements,
        )

    # Human-asserted field mappings outrank flag spellings the model chose:
    # one recorded alias settles each pair permanently, like decisions do.
    mapped = load_aliases(output_dir)
    if mapped and isinstance(documents.get(pipeline_module.INTERACTION_ADAPTERS), list):
        documents[pipeline_module.INTERACTION_ADAPTERS] = apply_aliases(
            documents[pipeline_module.INTERACTION_ADAPTERS], mapped, log,
            requirements_text=requirements,
        )
    if mapped and isinstance(documents.get(pipeline_module.DATA_MODELS), list):
        documents[pipeline_module.DATA_MODELS] = apply_model_fields(
            documents[pipeline_module.DATA_MODELS], mapped, log,
            requirements_text=requirements,
        )

    # A human surface deletion outranks a regenerated duplicate: reruns
    # rebuild the duplicate from the same ambiguous line, so the recorded
    # keeper is re-applied while the prompt stands.
    dropped = load_surface_decisions(output_dir)
    if dropped and isinstance(documents.get(pipeline_module.COMPONENTS), dict):
        documents[pipeline_module.COMPONENTS] = apply_surface_decisions(
            documents[pipeline_module.COMPONENTS], dropped, log,
            requirements_text=requirements,
        )

    models = documents.get(pipeline_module.DATA_MODELS)
    if isinstance(models, list) and isinstance(
            documents.get(pipeline_module.INVARIANTS), list):
        models, invariants = uniqueness.finalize(
            models, documents[pipeline_module.INVARIANTS],
            output_dir, requirements, log)
        documents[pipeline_module.DATA_MODELS] = models
        documents[pipeline_module.INVARIANTS] = invariants

    plan_path, plan = generation_plans.write(output_dir, documents, requirements)
    log.write(f"[write] {plan_path}")
    if plan.get("plans"):
        log.write(
            f"[ok] method plans: {len(plan['plans'])} mechanical candidate(s)"
        )
    if plan.get("questions"):
        log.write(
            f"[!] method plans: {len(plan['questions'])} ambiguous question(s) "
            "— human review required"
        )
    for path in writer.write_documents(output_dir, documents):
        log.write(f"[write] {path}")
    # The requirements accompany the documents so the checker can later compare
    # the recorded surface against what was actually asked for.
    log.write(f"[write] {writer.write_requirements(output_dir, requirements)}")

    metrics_results = list(pipeline.results)
    if triage_result is not None:
        # The triage decision was used; count it as kept so totals match the
        # [run] line, which already includes it.
        triage_result.selected = True
        metrics_results.insert(0, triage_result)
    metrics_path = write_extraction_metrics(output_dir, metrics_results)
    log.write(f"[metrics] {metrics_path}")

    tokens = sum(result.tokens for result in pipeline.results)
    seconds = sum(result.seconds for result in pipeline.results)
    steps = len(pipeline.results)
    if triage_result is not None:
        tokens += triage_result.tokens
        seconds += triage_result.seconds
        steps += 1
    log.write(
        f"[run] {steps} steps, {tokens} generated tokens in {seconds:.1f}s"
    )
    log.flush()
    if getattr(args, "quiet", False):
        print_quiet_results(log)

    if args.check:
        status = check_output(output_dir, quiet=getattr(args, "quiet", False))
    else:
        status = 0
    if chat:
        remaining = chat_loop(
            output_dir,
            lambda start: resume_in_subprocess(args, output_dir, start),
            out_fn=print,
            reviewed=interactive,
        )
        return 1 if remaining or status else 0
    if not internal_resume:
        report_verdict(output_dir, out_fn=print, reviewed=False)
    return status


# --------------------------------------------------------------------------
# chat loop: probe, review, resume — keeping better, rolling back worse
# --------------------------------------------------------------------------

ROUND_LIMIT = 3

# Resume attempts per round: both crashes seen so far landed in classifier
# decode (llama_decode -3, transient Metal state) and succeeded on the next
# run, so a crashed resume is retried rather than aborting the session.
# Retries run as fresh child processes (see resume_in_subprocess): reloading
# beside a crashed decode fails with pressure errors, so in-process retry
# would poison its own well.
RESUME_ATTEMPTS = 2

# Findings a rerun can heal, mapped to the earliest step that owns them. A
# rule absent here (malformed documents, placeholders, duplicate names) is
# not a coverage miss but a structural defect: no round of generation fixes
# it, so the loop stops and reports instead of burning model calls.
RULE_STEPS = {
    "missing_command": pipeline_module.COMPONENTS,
    "missing_flag": pipeline_module.COMPONENTS,
    "unbacked_command": pipeline_module.COMPONENTS,
    "non_unique_primary_key": pipeline_module.DATA_MODELS,
    "unmet_crud_operation": pipeline_module.SERVICE_CONTRACTS,
    "uncovered_field": pipeline_module.INTERACTION_ADAPTERS,
    "unknown_model_field": pipeline_module.INTERACTION_ADAPTERS,
}
STEP_ORDER = (
    pipeline_module.DATA_MODELS,
    pipeline_module.COMPONENTS,
    pipeline_module.SERVICE_CONTRACTS,
    pipeline_module.INTERACTION_ADAPTERS,
)


def resume_in_subprocess(args, output_dir, start):
    """One resume round in a child process; raise on failure.

    Model runs are isolated per attempt on purpose: a crashed decode can
    leave Metal state unusable, and reloading beside the wreckage fails
    with pressure errors (`Failed to load model`) that look like missing
    files. The child inherits stdio, so its run.log lines stream live, and
    anything it leaves behind dies with it — the loop's snapshot decides
    what survives, never a half-written directory. `--resume-round` is
    always passed: the parent owns the review loop, and a child that
    defaulted to chat on a terminal would nest a second loop inside the
    resume; the flag also suppresses the child's unreviewed warning and
    verdict, which would be false for a round the parent will judge.
    """
    import subprocess

    root = Path(__file__).resolve().parent.parent
    cmd = [sys.executable, "-m", "pipeline.extract_arch",
           "--model", args.model, "--output", str(output_dir),
           "--context", str(args.context), "--from-step", start,
           "--resume-round"]
    if getattr(args, "quiet", False):
        cmd.append("--quiet")
    completed = subprocess.run(cmd, cwd=root)
    if completed.returncode != 0:
        raise RuntimeError(f"resume exited {completed.returncode}")


def resume_step_for(blockers):
    """The earliest pipeline step that can heal one of these findings, or None."""
    steps = {RULE_STEPS[finding.rule] for finding in blockers if finding.rule in RULE_STEPS}
    if not steps:
        return None
    return min(steps, key=STEP_ORDER.index)


def snapshot_output(output_dir):
    """Copy the output dir aside for rollback; return the snapshot path."""
    output_dir = Path(output_dir)
    snapshot = output_dir.parent / f".chat_snapshot_{output_dir.name}"
    import shutil

    if snapshot.is_dir():
        shutil.rmtree(snapshot)
    shutil.copytree(output_dir, snapshot)
    return snapshot


def restore_snapshot(snapshot, output_dir):
    """Roll back to the snapshot, keeping the snapshot itself as evidence."""
    import shutil

    shutil.rmtree(output_dir)
    shutil.copytree(snapshot, output_dir)


def report_verdict(output_dir, out_fn=print, reviewed=True):
    """One explicit tail: GENERATABLE yes/no, with the reasons, or the blocker list.

    The pipeline log narrates repairs and retries; this is the only line that
    answers the question the run was for. Blockers (with rules) come from the
    probe; open ties come from the probe's question list. Both print even when
    empty, so `GENERATABLE: YES` is never the absence of a message. A
    non-chat run passes `reviewed=False`: the mechanical verdict stays, but
    the summary says the output was never reviewed by a human.
    Returns the blocker count.
    """
    import pipeline.probe_readiness as probe_readiness

    name = os.path.basename(str(output_dir).rstrip(os.sep))
    blockers, _, _ = probe_readiness.check_prompt(name, str(output_dir))
    questions = probe_readiness.open_questions(str(output_dir))
    out_fn("==== SUMMARY ====")
    out_fn("review: human review ran (chat)" if reviewed
           else "review: none — the documents are unreviewed")
    out_fn(f"blockers: {len(blockers)}, open tie(s): {questions}")
    if not blockers and not questions:
        if reviewed:
            out_fn("GENERATABLE: YES — `pipeline.generator` can run on this output")
        else:
            out_fn("GENERATABLE: YES (UNREVIEWED) — `pipeline.generator` can run, "
                   "but no human review ran; the generated code may be "
                   "incomplete or wrong")
    else:
        out_fn("GENERATABLE: NO — `pipeline.generator` will refuse this output")
        for finding in blockers:
            out_fn(f"  - [{finding.rule}] {finding.message}")
        if questions:
            out_fn(f"  - {questions} tie(s) still need a human answer "
                   f"(`reviews.review_ties`)")
    return len(blockers)


def chat_loop(output_dir, rerun, out_fn=print, max_rounds=ROUND_LIMIT,
              tie_runner=None, alias_runner=None, surface_runner=None,
              slot_runner=None, contract_runner=None, unique_runner=None,
              reviewed=True):
    """Probe, review, resume — until clean, stuck, or out of rounds.

    `rerun(start)` performs one model round from `start` (raising on crash).
    Each round keeps a strictly better state or rolls back to the snapshot:
    the loop can never leave the documents worse than it found them, and it
    always terminates — 0 blockers, nothing rerunnable, a crash, a
    non-improving round, or `max_rounds`. Returns remaining blockers.
    """
    import pipeline.probe_readiness as probe_readiness

    name = os.path.basename(str(output_dir).rstrip(os.sep))
    current = None
    for _ in range(max(1, max_rounds)):
        flow_kwargs = {
            "tie_runner": tie_runner,
            "alias_runner": alias_runner,
            "surface_runner": surface_runner,
            "slot_runner": slot_runner,
            "unique_runner": unique_runner,
        }
        if contract_runner is not None:
            flow_kwargs["contract_runner"] = contract_runner
        blockers = chat_flow(output_dir, out_fn=out_fn, **flow_kwargs)
        if not blockers:
            report_verdict(output_dir, out_fn=out_fn, reviewed=reviewed)
            return 0
        step = resume_step_for(blockers)
        if step is None:
            out_fn("chat: remaining blockers need more than a rerun "
                   "(see rules above) — stopping")
            report_verdict(output_dir, out_fn=out_fn, reviewed=reviewed)
            return len(blockers)
        snapshot = snapshot_output(output_dir)
        before = len(blockers)
        try:
            attempt_resume(rerun, step, out_fn)
        except Exception as error:
            restore_snapshot(snapshot, output_dir)
            out_fn(f"chat: resume crashed twice ({error}) — rolled back to {before} blocker(s); "
                   f"pre-round state kept at {snapshot}")
            report_verdict(output_dir, out_fn=out_fn, reviewed=reviewed)
            return before
        after, _, _ = probe_readiness.check_prompt(name, str(output_dir))
        current = after
        if len(after) < before:
            out_fn(f"chat: round improved {before}->{len(after)} — continuing")
            _drop_snapshot(snapshot)
            continue
        restore_snapshot(snapshot, output_dir)
        out_fn(f"chat: round did not improve ({before}->{len(after)}) — "
               f"rolled back, keeping {before} blocker(s); pre-round state kept at {snapshot}")
        report_verdict(output_dir, out_fn=out_fn, reviewed=reviewed)
        return before
    out_fn(f"chat: {max_rounds} rounds done — stopping")
    report_verdict(output_dir, out_fn=out_fn, reviewed=reviewed)
    return len(current) if current is not None else 0


def attempt_resume(rerun, step, out_fn=print, attempts=RESUME_ATTEMPTS):
    """Run one resume round, retrying a crashed attempt.

    Raises the last error when every attempt crashes, so the caller rolls
    back to the snapshot instead of continuing on a half-written directory.
    """
    error = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            rerun(step)
            return
        except Exception as exc:
            error = exc
            if attempt < max(1, attempts):
                out_fn(f"chat: resume crashed ({error}) — retrying the resume "
                       f"({attempt + 1}/{max(1, attempts)})")
    raise error


def _drop_snapshot(snapshot):
    import shutil

    shutil.rmtree(snapshot, ignore_errors=True)


def check_output(output_dir, quiet=False):
    """Run the consistency checker over a finished run."""
    from kernel.consistency import check_directory, render_report

    report = check_directory(str(output_dir), output_dir.name)
    if not quiet:
        print(render_report(report, show_all=True))
    errors, warnings = report.counts
    summary = f"consistency: {errors} error(s), {warnings} warning(s)"
    if report.notes:
        summary += f", {len(report.notes)} note(s)"
    print(summary)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
