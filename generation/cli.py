"""Command-line entry point for the generator."""

import argparse
import hashlib
import json
import os
import sys

from kernel.consistency.loader import load_requirements
from kernel.extraction.decisions import requirements_sha

from generation.constants import DEFAULT_STUB_CONTEXT, GENERATED_DIR
from generation.emitters.gui import emit_gui_pyimgui, gui_backend
from generation.emitters.schema import _defer_annotations
from generation.fallback import generate_fallback
from generation.gate import gate, is_degenerate
from generation.render import render_program
from generation.stubs import (
    fill_contract_create_bodies, fill_import_service_bodies,
    fill_simple_service_crud, fill_simple_service_reads, fill_stubs,
    load_method_repairs, load_previous_generated, normalize_state_spellings,
    repair_invented_state_guards, repair_related_primary_keys,
    repair_service_dates, reuse_reviewed_bodies,
)
from generation.surface import (
    apply_aggregate_decisions, load_aggregate_decisions, load_context,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_dir", help="Extraction output directory (e.g. out/expenses)")
    parser.add_argument("--model", default=None,
                        help="GGUF model for the LLM passes, or `server` to "
                             "use an already-running llama-server at "
                             "LLAMA_SERVER_URL (default "
                             "http://127.0.0.1:8080): the degenerate "
                             "fallback (clean but empty documents) writes "
                             "generated/app.py from requirements.txt, and a "
                             "normal run fills every method body the "
                             "mechanical emitter refused (bodies are "
                             "provisional until behavior is verified)")
    parser.add_argument("--gui-tech", default=None,
                        help="Override the declared GUI technology (default: "
                             "the components facade declaration)")
    parser.add_argument("--verbose", action="store_true",
                        help="Also print harmless diagnostics (skipped "
                             "argparse-owned options, adapter fields with no "
                             "CLI flag). Anything actionable is already a "
                             "probe blocker, which refuses generation.")
    parser.add_argument("--reuse-reviewed-bodies", action="store_true",
                        help="Keep bodies tagged `llm-written` from the "
                             "existing generated/repositories.py and "
                             "services.py when their method labels still "
                             "match a stub; mechanical code is regenerated "
                             "underneath them")
    parser.add_argument("--stub-context",
                        choices=("full", "minimal", "honest", "exact"),
                        default=DEFAULT_STUB_CONTEXT,
                        help="What a body ask shows besides the task rules, "
                             "the requirements and the module text: `exact` "
                             "(default) shows models.py as code and repeats "
                             "the target's return dataclass above the ask; "
                             "`full` adds the repository signatures and the "
                             "API facts; `honest` adds them with the facts a "
                             "live run proved wrong corrected; `minimal` "
                             "omits the facts, to measure which the model "
                             "actually needs")
    args = parser.parse_args(argv)

    ok, message = gate(args.out_dir)
    print(message)
    if not ok:
        return 1

    ctx = load_context(args.out_dir)
    repairs_by_method = load_method_repairs(
        args.out_dir, requirements_sha(ctx.get("requirements") or ""),
        ctx.get("architecture_sha256"))
    if is_degenerate(ctx):
        if not args.model:
            print("degenerate architecture (no models, services or commands) — "
                  "LLM fallback needs --model PATH to write generated/app.py "
                  "from requirements.txt")
            return 2
        return generate_fallback(args.out_dir, args.model)

    stats = {"source": args.out_dir, "implemented": 0, "stubs": 0,
             "stub_reasons": [], "prog": os.path.basename(args.out_dir.rstrip(os.sep))}
    previous = (load_previous_generated(args.out_dir)
                if args.reuse_reviewed_bodies else {})
    files = render_program(ctx, stats)
    def keyed_records(mapping):
        return [
            [holder, method, record]
            for (holder, method), record in sorted((mapping or {}).items())
        ]

    review_context = {
        "contracts": ctx.get("contracts") or [],
        "method_repairs": keyed_records(repairs_by_method),
        "method_plans": keyed_records(ctx.get("method_plans")),
        "method_programs": keyed_records(ctx.get("programs")),
        "method_slots": keyed_records(ctx.get("slots")),
        "surface_routes": ctx.get("routes") or [],
        "services": ctx.get("services") or [],
        "repositories": ctx.get("repositories") or [],
        "adapters": ctx.get("adapters") or [],
    }
    review_sha = hashlib.sha256(json.dumps(
        review_context, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    body_provenance = {
        "requirements_sha": requirements_sha(ctx.get("requirements") or ""),
        "architecture_sha256": ctx.get("architecture_sha256"),
        "review_sha256": review_sha,
    }
    if args.reuse_reviewed_bodies:
        stats["reused_bodies"] = reuse_reviewed_bodies(
            files, previous, body_provenance)

    kind, tech, note = gui_backend(ctx, args.gui_tech)
    if note:
        print(f"gui: {note}")
    if kind == "gui" and tech == "pyimgui":
        files["gui.py"] = emit_gui_pyimgui(ctx, stats)
    if args.model:
        stats["llm_stubs"] = fill_stubs(
            files, args.model, load_requirements(args.out_dir),
            dump_path=os.path.join(args.out_dir, "llm_stub_answers.json"),
            context=args.stub_context, contracts=ctx.get("contracts"),
            repairs_by_method=repairs_by_method,
            provenance=body_provenance)
    files, mechanical_fallbacks = fill_simple_service_crud(files, ctx)
    files, read_fallbacks = fill_simple_service_reads(files, ctx)
    files, import_fallbacks = fill_import_service_bodies(files, ctx)
    files, contract_fallbacks = fill_contract_create_bodies(files, ctx)
    if import_fallbacks:
        stats["import_fallbacks"] = import_fallbacks
        print("import fallback: " + ", ".join(import_fallbacks))
    if read_fallbacks:
        stats["read_fallbacks"] = read_fallbacks
        print("read fallback: " + ", ".join(read_fallbacks))
    if mechanical_fallbacks:
        stats["mechanical_fallbacks"] = mechanical_fallbacks
        print("mechanical fallback: " + ", ".join(mechanical_fallbacks))
    if contract_fallbacks:
        stats["contract_fallbacks"] = contract_fallbacks
        print("contract fallback: " + ", ".join(contract_fallbacks))
    repair_invented_state_guards(files, ctx)
    aggregate_decisions = load_aggregate_decisions(
        args.out_dir, requirements_sha(ctx.get("requirements") or ""),
        ctx.get("architecture_sha256"))
    files, applied_aggregates = apply_aggregate_decisions(
        files, aggregate_decisions)
    if applied_aggregates:
        stats["aggregate_decisions"] = applied_aggregates
        print("aggregate decisions: " + ", ".join(applied_aggregates))
    files, repaired_keys = repair_related_primary_keys(files, ctx)
    if repaired_keys:
        stats["related_pk_repairs"] = repaired_keys
        print("related primary keys: " + ", ".join(repaired_keys))
    repair_service_dates(files)
    normalize_state_spellings(files, ctx)

    target = os.path.join(args.out_dir, GENERATED_DIR)
    os.makedirs(target, exist_ok=True)
    if ctx.get("dropped_slots"):
        print(f"dropped {ctx['dropped_slots']} predated slot record(s) — "
              f"their questions reopen in review_slots.py")
    if ctx.get("dropped_contracts"):
        print(f"dropped {ctx['dropped_contracts']} predated method "
              f"contract(s) — their questions reopen in review_contracts.py")
    if ctx.get("dropped_routes"):
        print(f"dropped {ctx['dropped_routes']} predated route decision(s) — "
              f"their questions reopen in review_surface.py")
    for filename, text in files.items():
        if filename.endswith(".py"):
            text = _defer_annotations(text)
        with open(os.path.join(target, filename), "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"[write] {os.path.join(target, filename)}")
    total = stats["implemented"] + stats["stubs"]
    coverage = stats["implemented"] / total if total else 1.0
    print(f"methods: {stats['implemented']} implemented, {stats['stubs']} stubs "
          f"({coverage:.0%} mechanical)")
    reused = stats.get("reused_bodies") or []
    if reused:
        count = sum(1 for _label, status, _note in reused if status == "reused")
        print(f"llm: reused {count} reviewed body(s) from the previous output")
        for label, status, note in reused:
            print(f"  llm {status}: {label} — {note}")
    rows = stats.get("llm_stubs") or []
    if rows:
        written = sum(1 for _label, status, _note in rows if status == "written")
        print(f"llm: {written} of {len(rows)} refused stub(s) written "
              f"provisionally by {os.path.basename(args.model)} — "
              "behavior is not verified by syntax or contract checks")
        for label, status, note in rows:
            word = ("llm provisional" if status == "written"
                    else "llm kept stub")
            print(f"  {word}: {label}{' — ' + note if note else ''}")
    if stats.get("gui_panels") is not None:
        print(f"  gui pyimgui panels: {stats['gui_panels'] or 'none'}")
    for reason in stats["stub_reasons"]:
        print(f"  stub: {reason}")
    for where, bound in sorted(stats["bindings"].items()):
        print(f"  cli {where} -> {bound[0] if bound else 'UNBOUND'}"
              f"{'' if not bound else f' [score {bound[1]}]'}")
    for route in stats.get("choice_routes") or []:
        print(f"  cli route: {route}")
    if args.verbose and stats["skipped_options"]:
        print(f"skipped argparse-owned options: {sorted(set(stats['skipped_options']))}")
    if args.verbose and stats.get("unbound_fields"):
        print(f"adapter fields with no CLI flag: {sorted(set(stats['unbound_fields']))}")
    for finding in sorted(set(stats.get("dead_options") or [])):
        print(f"  dead option: {finding}")
    return 0

