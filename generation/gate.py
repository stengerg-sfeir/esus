"""Generation gate: probe blockers and residual review ties."""

import os

import pipeline.probe_readiness as probe_readiness

from generation.surface import load_context


def gate(output_dir):
    """`(ok, message)`: refuse generation when the probe would blame us."""
    name = os.path.basename(output_dir.rstrip(os.sep))
    blockers, risks, _ = probe_readiness.check_prompt(name, output_dir)
    questions = probe_readiness.open_questions(output_dir)
    # A context repair may rebind an aggregate-create adapter to the entity's
    # plain create. The probe reads the source documents, where the old DTO
    # fields still look unknown; those findings and the field-mapping review
    # they prompted describe a surface the generator is no longer emitting.
    try:
        repaired = load_context(output_dir)
    except Exception:
        repaired = {}
    retargeted = {
        adapter.get("action_name") for adapter in repaired.get("adapters") or []
        if isinstance(adapter, dict) and adapter.get("_surface_retargeted")}
    if retargeted:
        def still_applies(finding):
            if finding.rule == "unknown_model_field" and any(
                    f"'{action}'" in finding.message for action in retargeted):
                return False
            # Keep human-review findings fail-closed. A retargeted adapter
            # does not prove that every field-mapping decision is obsolete;
            # suppressing by message substring can hide an unrelated action.
            return True
        blockers = [finding for finding in blockers if still_applies(finding)]
    if blockers:
        first = "; ".join(f"[{b.rule}] {b.message}" for b in blockers[:5])
        return False, f"refusing: {len(blockers)} generator blocker(s): {first}"
    if questions:
        return False, (f"refusing: {questions} open tie(s) need a human "
                       f"(python review_ties.py {output_dir})")
    return True, (f"gate passed ({len(risks)} residual risk(s); "
                   "gaps stay documented stubs)")


def is_degenerate(ctx):
    """True when the documents carry no domain for the mechanical emitter.

    A program with no models, services, repositories or adapters has no
    architecture — the mechanical emitters would write an empty shell.  A
    command table alone is not architecture either: the command has no
    service method to call, so the generator can only emit an UNBOUND shell.
    The requirements describe the whole tiny program, so the direct `app.py`
    fallback is the honest path.  Any real domain content disables it.
    """
    return not (ctx["models"] or ctx["services"] or ctx["repositories"]
                or ctx["adapters"])

