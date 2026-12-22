"""The extraction steps, run in order and chained.

Each step receives the names its predecessors actually produced, both in the
prompt (as an authoritative list) and in its grammar (as the only writable
strings). Steps whose predecessor produced nothing usable fall back to the
unconstrained grammar and say so in the log, so a degraded run is visible
rather than silent.
"""

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from kernel.consistency.checks_crud import check_crud_coverage
from kernel.consistency.checks_surface import check_flag_coverage, check_surface_coverage
from kernel.consistency.report import Report
from kernel.extraction import (
    adapters_mechanical,
    capabilities as capability_ops,
    classification,
    clause_intentions as clause_intents,
    command_lines,
    components_completion,
    dedupe,
    error_registry,
    grammar_builders,
    grammar_check,
    grammar_components,
    grammar_open,
    grammar_persistence,
    intentions,
    linguistics,
    interfaces,
    mappings,
    ordering,
    persistence_plan,
    prompts,
    repairs,
    repository_contracts,
    responsibilities as responsibility_ops,
    return_types,
    runner,
    schema_invariants,
    service_contracts,
    service_plan,
    specification,
    spec_review,
    surface_completion,
    uniqueness,
    vocabulary,
)

# Greedy decoding plus a fixed seed: the same prompt yields the same document
# (modulo GPU arithmetic), so a healed rerun proves the fix rather than luck.
# Reproducibility is diagnostic, not corrective — but the first attempt is the
# baseline everything is judged against, so it stays cold and reproducible.
TEMPERATURE = 0.0
SEED = 20261012

# A second attempt at a higher temperature, used when a step returns something
# JSON rejects — and, deliberately, for coverage retries too. Measured
# 2026-10-13: three temp-0 library runs came back token-identical, and a cold
# coverage retry re-asked and re-omitted the same two commands. A retry that
# cannot differ cannot heal; the first attempt stays reproducible, the retry
# explores once, and the probe judges the result either way.
RETRY_TEMPERATURE = 0.35


# Document keys, which are also the top-level JSON keys the checker reads.
INTENTIONS = "intentions"
CANONICAL_INTENTIONS = "canonical_intentions"
INTENT_CANDIDATES = "intent_candidates"
SPECIFICATION_AUDIT = "specification_audit"
SPECIFICATION_QUESTIONS = "spec_questions"
CLAUSE_INTENTIONS = "clause_intentions"
RESPONSIBILITIES = "responsibilities"
CAPABILITY_SERVICES = "capability_services"
DATA_MODELS = "data_models"
ERRORS = "errors"
INVARIANTS = "invariants"
COMPONENTS = "components"
SERVICE_CONTRACTS = "service_contracts"
TECHNICAL_CONCERNS = "technical_concerns"
COMPONENTS_SPLIT = os.environ.get("ESUS_COMPONENTS_SPLIT") == "1"
PARALLEL = os.environ.get("ESUS_PARALLEL") == "1"
MECHANICAL_SCHEMA = os.environ.get("ESUS_MECHANICAL_SCHEMA") == "1"
MECHANICAL_SERVICES = os.environ.get("ESUS_MECHANICAL_SERVICES") == "1"
# Adapters are derivable from the documents; keep the conservative derivation
# on everywhere and make `=0` the explicit opt-out to the model path.
MECHANICAL_ADAPTERS = os.environ.get("ESUS_MECHANICAL_ADAPTERS", "1") != "0"
# The local model's service-plan call returned zero services on all 66
# calibration prompts. Keep the mechanism for a stronger planner, but do not
# pay a model call per prompt by default; explicit service names in the
# intentions are the active fallback.
SERVICE_PLAN_LLM = os.environ.get("ESUS_SERVICE_PLAN_LLM", "1") != "0"
PATTERN_MATCHES = "pattern_matches"
INTERACTION_ADAPTERS = "interaction_adapters"
PERSISTENCE_PORTS = "persistence_ports"


def describe_step(name, documents):
    """One line saying what a step produced (`components: 9 command(s)`).

    Counts what the document holds, never the model's token counts: the user
    asked "how many intentions/entities came out", not "how long it took".
    A missing or unusable document says so instead of reporting zero.
    """
    body = documents.get(name)
    if name == "errors_repair":
        errors = documents.get(ERRORS)
        services = documents.get(SERVICE_CONTRACTS)
        if not isinstance(errors, list) or not isinstance(services, list):
            return "no usable documents"
        return f"{len(errors)} error(s), {len(services)} service(s) after repair"
    if body is None:
        return "no usable document"
    if name == INTENTIONS:
        return f"{len(body)} phrase(s)" if isinstance(body, list) else "no usable document"
    if name == DATA_MODELS:
        if not isinstance(body, list):
            return "no usable document"
        fields = sum(len(e.get("fields") or []) for e in body
                     if isinstance(e, dict))
        return f"{len(body)} entities, {fields} field(s)"
    if name == ERRORS:
        return f"{len(body)} error(s)" if isinstance(body, list) else "no usable document"
    if name == INVARIANTS:
        return f"{len(body)} invariant(s)" if isinstance(body, list) else "no usable document"
    if name == COMPONENTS:
        if not isinstance(body, dict):
            return "no usable document"
        facade = body.get("facade") if isinstance(body.get("facade"), dict) else {}
        invocation = facade.get("invocation")
        commands = (invocation.get("commands") if isinstance(invocation, dict)
                    else None)
        if isinstance(commands, list):
            return f"{len(commands)} command(s)"
        # A non-CLI facade (gui) legitimately has no invocation: the surface
        # is the crud list, not a command table. Reporting "no usable
        # document" here once hid a fine gui/pyimgui facade as a failure.
        crud = body.get("crud_services")
        kinds = f"{len(crud)} crud service(s), " if isinstance(crud, list) else ""
        return f"{kinds}{facade.get('type', '?')} facade (no CLI surface)"
    if name == SERVICE_CONTRACTS:
        if not isinstance(body, list):
            return "no usable document"
        methods = sum(len(s.get("methods") or []) for s in body
                      if isinstance(s, dict))
        return f"{len(body)} service(s), {methods} method(s)"
    if name == PATTERN_MATCHES:
        return f"{len(body)} item(s)" if isinstance(body, list) else "no usable document"
    if name == INTERACTION_ADAPTERS:
        return f"{len(body)} adapter(s)" if isinstance(body, list) else "no usable document"
    if name == PERSISTENCE_PORTS:
        if not isinstance(body, dict):
            return "no usable document"
        repos = body.get("repositories")
        return f"{len(repos)} repositor(y/ies)" if isinstance(repos, list) else "no usable document"
    return "done"


class Pipeline:
    """Runs steps A–H over one set of requirements."""

    def __init__(self, llm, classifier=None, log=None, classifier_factory=None,
                 progress_fn=None, preferred_service_names=(),
                 service_owner_decisions=()):
        self.llm = llm
        self.preferred_service_names = tuple(preferred_service_names or ())
        self.service_owner_decisions = tuple(service_owner_decisions or ())
        # `progress_fn(name, summary)` runs after each step with one line
        # describing what the step produced (`components: 9 command(s)`).
        # The run log already narrates repairs and retries; this is the
        # concise per-step result the terminal shows, quiet or not.
        self.progress_fn = progress_fn
        # Step F reads the next-token distribution from the model already
        # loaded for A–E, so `classifier` defaults to `llm` when no separate
        # instance is supplied. `classifier_factory` remains for callers and
        # tests that want a deferred or different classifier; it is no longer
        # used by `extract_arch.py`, which would otherwise load the GGUF twice.
        self.classifier = classifier
        self.classifier_factory = classifier_factory
        self.log = log
        self.documents = {}
        self.results = []
        # Per-step attempt history. The last two entries are the first and
        # retry attempt when a coverage retry runs; `_mark_retry_selection`
        # uses them to flag the attempt whose body was kept.
        self._last_results = {}
        # Parallel extraction is opt-in and only safe for the HTTP backend:
        # one `llama_cpp.Llama` context is not a thread-safe object. A server
        # with one slot still accepts concurrent requests, but queues them;
        # the run log says so instead of pretending there was a speed-up.
        self.parallel = (PARALLEL
                         and getattr(llm, "is_server", False)
                         and getattr(llm, "parallel", True))
        slots = getattr(llm, "total_slots", 1)
        self.parallel_workers = max(1, int(slots)) if self.parallel else 1
        # `run` sets this false when resuming: a resumed run is deliberately
        # one step at a time against archived documents, even if the server
        # can accept concurrent requests.
        self.parallel_run = False

    def run(self, requirements, start=None):
        # Kept so the post-contract error repair can consult the requirements — the
        # only authority on whether a declared-but-unraised error belongs.
        self.requirements = requirements
        self.parallel_run = self.parallel and start is None
        if PARALLEL and not self.parallel and self.log is not None:
            if getattr(self.llm, "is_server", False):
                self.log.write(
                    "[!] ESUS_PARALLEL=1 is ignored for this run because the "
                    "server backend was loaded sequentially"
                )
            else:
                self.log.write(
                    "[!] ESUS_PARALLEL=1 needs --model server; running "
                    "sequentially because a local llama.cpp context is "
                    "single-threaded"
                )
        elif self.parallel and self.parallel_workers < 2 and self.log is not None:
            self.log.write(
                "[!] ESUS_PARALLEL=1 but llama-server has one slot; requests "
                "will queue — start it with SLOTS=2 (and twice the context) "
                "to get overlap"
            )
        steps = [
            (INTENTIONS, lambda: self._step_intentions(requirements)),
            (DATA_MODELS, lambda: self._step_data_models(requirements)),
            (ERRORS, lambda: self._step_errors(requirements)),
            (INVARIANTS, lambda: self._step_invariants(requirements)),
            (COMPONENTS, lambda: self._step_components(requirements)),
            (SERVICE_CONTRACTS, lambda: self._step_contracts(requirements)),
            ("errors_repair", self._repair_errors),
            # Persistence runs before pattern matching and adapters so its
            # custom repository methods are part of the contract they see.
            (PERSISTENCE_PORTS, lambda: self._step_persistence(requirements)),
            (PATTERN_MATCHES, self._step_patterns),
            (INTERACTION_ADAPTERS, lambda: self._step_adapters(requirements)),
        ]
        index = 0
        if start is not None:
            # Resuming (`extract_arch.py --from-step`) reruns one failed step
            # against the earlier steps' archived documents instead of the
            # whole pipeline: a D-fix validates in minutes, not half an hour.
            # Documents already in `self.documents` are the context the
            # remaining steps chain from.
            index = [name for name, _ in steps].index(start)
        if self.parallel_run:
            self._run_parallel(steps)
        else:
            for name, step in steps[index:]:
                step()
                if self.progress_fn is not None:
                    self.progress_fn(name, describe_step(name, self.documents))
        # The adapters are written against step E's service names.  Canonicalise
        # every holder once more at the end so a resumed or archived run cannot
        # leave a reference pointing at the old spelling.
        repairs.repair_holder_names(self.documents, log=self.log)
        return self.documents

    def _run_parallel(self, steps):
        """Run the independent steps two at a time, keeping the rest chained.

        The dependencies are the point: A and B are chained because B reads
        A's phrases; errors and invariants both read B and write different
        documents; components needs the repaired B; contracts needs the
        components/errors; persistence needs the components; and pattern
        matching and adapters are the last two independent consumers.

        The only shared writer is `RunLog`, which is line-locked. Each step
        writes its own document key, so no document is raced. The step order
        is fixed for the progress lines; the model-call log lines can appear in
        completion order, which is the honest record of a parallel run.
        """
        by_name = dict(steps)

        def run_one(name):
            by_name[name]()

        def report(names):
            if self.progress_fn is not None:
                for name in names:
                    self.progress_fn(name, describe_step(name, self.documents))

        def sequence(names):
            for name in names:
                run_one(name)
                report([name])

        def together(names):
            workers = min(self.parallel_workers, len(names))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(run_one, name) for name in names]
                for future in futures:
                    future.result()
            report(names)

        sequence([INTENTIONS, DATA_MODELS])
        together([ERRORS, INVARIANTS])
        sequence([COMPONENTS, SERVICE_CONTRACTS, "errors_repair",
                  PERSISTENCE_PORTS])
        together([PATTERN_MATCHES, INTERACTION_ADAPTERS])

    def _generate(self, key, prompt, grammar_text, temperature=TEMPERATURE,
                  retry_temperature=RETRY_TEMPERATURE, store=True,
                  first_budget=None):
        """Validate the grammar, generate, and store the document under `key`.

        One unusable document used to cost the whole run: library's missing
        components.json and every downstream warning came from a single
        malformed step. A grammar-constrained step fails only when the model
        writes something the grammar permits but JSON rejects, so one retry at a
        higher temperature recovers it cheaply. Coverage retries (a miss the
        checker names) keep the cold temperature instead — see TEMPERATURE.
        """
        grammar_check.assert_valid(grammar_text, label=f"step {key}")

        body = None
        # The ceiling the retry runs under. It starts as None, meaning the
        # first-attempt ceiling of `MAX_NEW_TOKENS`.
        retry_budget = None
        for attempt, attempt_temperature in enumerate((temperature, retry_temperature)):
            attempt_budget = first_budget if attempt == 0 else retry_budget
            result = runner.generate(
                self.llm, prompt, grammar_text, key,
                temperature=attempt_temperature,
                max_new_tokens=attempt_budget,
                seed=SEED,
            )
            self.results.append(result)
            self._last_results.setdefault(key, []).append(result)
            self.log.write(result.describe())

            body = _parse_document(result.text, key, self.log)
            # A truncated document is retried even when it parsed. It can parse and
            # still be incomplete — the ceiling can fall exactly on a valid list
            # boundary — and accepting that silently is the one outcome this must
            # not produce, because a short document is indistinguishable from a
            # complete one downstream. Only an untruncated, parseable document ends
            # the loop.
            if body is not None and not result.truncated:
                result.selected = True
                break
            if attempt == 0:
                if result.truncated:
                    # Retrying a truncation under the ceiling that caused it can
                    # only truncate again — that is what happened to expenses'
                    # adapters, which hit `MAX_NEW_TOKENS` twice while the context
                    # still held room for thousands more tokens. So the retry gets
                    # the whole room the prompt left behind.
                    retry_budget = runner.available_tokens(self.llm, prompt)
                    if retry_budget <= (result.budget or 0):
                        self.log.write(
                            f"[!] step {key}: the context has no room left to raise the "
                            f"{result.budget}-token ceiling — retrying at the same ceiling"
                        )
                    reason = (
                        f"hit the {result.budget}-token ceiling — its document may be "
                        f"incomplete, retrying with a {retry_budget}-token ceiling"
                    )
                else:
                    reason = "produced unusable JSON"
                self.log.write(f"[!] step {key} {reason} — retrying once")

        if body is not None and result.truncated:
            self.log.write(
                f"[!] step {key} is still truncated after the retry — "
                f"the document written is incomplete"
            )

        if body is None:
            self.log.write(f"[!] step {key} produced unusable JSON — dependent steps degrade")
            return None
        # A still-truncated retry is the document that survives: mark it so
        # the metrics do not count the final body as discarded. A failed
        # retry left `body` as None and selected nothing.
        result.selected = True

        # A repeated name cannot be prevented by the grammar (distinctness over
        # free text is not a regular property) and must not be prevented by a
        # length cap either, which would truncate a legitimate long list. So the
        # exact repeat is removed here, keeping the first occurrence untouched.
        body, removed = dedupe.deduplicate(key, body)
        if removed:
            self.log.write(f"[ok] step {key}: removed {removed} exactly repeated name(s)")

        if store:
            self.documents[key] = body
        return body

    def _mark_retry_selection(self, key, first_body, kept,
                              first_result=None, retry_result=None):
        """Flag which attempt is the document that survives.

        `_generate` marks each usable attempt selected. A coverage retry then
        compares the first and retry bodies and may keep the first (a richer
        adapter document, a tie, or an unusable retry). The call site passes
        the result of the first `_generate` and of the retry, so an internal
        truncation retry inside either one is not mistaken for the pair.
        """
        if first_result is None or retry_result is None:
            results = self._last_results.get(key) or []
            if len(results) < 2:
                if results and kept is first_body:
                    results[-1].selected = True
                return
            first_result = first_result or results[-2]
            retry_result = retry_result or results[-1]
        if kept is first_body:
            first_result.selected = True
            retry_result.selected = False
        else:
            first_result.selected = False
            retry_result.selected = True

    def _entities(self):
        return vocabulary.entities_from(self.documents.get(DATA_MODELS))

    def _services(self):
        return vocabulary.services_from(self.documents.get(SERVICE_CONTRACTS))

    def _capability_intentions(self):
        """Structured canonical clause intentions for capability/responsibility steps."""
        audit = self.documents.get(SPECIFICATION_AUDIT) or {}
        clauses = audit.get("clauses") if isinstance(audit, dict) else ()
        kinds = {
            clause.get("id"): clause.get("kind")
            for clause in clauses or ()
            if isinstance(clause, dict) and clause.get("id")
        }
        records = self.documents.get(CLAUSE_INTENTIONS) or ()
        if records:
            return [
                {
                    "clause_id": record.get("clause_id"),
                    "kind": kinds.get(record.get("clause_id"), "unknown"),
                    "verb": record.get("verb"),
                    "object": record.get("object"),
                    "qualifier": record.get("qualifier") or "",
                    "source": record.get("source") or "",
                }
                for record in records if isinstance(record, dict)
            ]
        if clauses:
            return [
                {
                    "clause_id": clause.get("id"),
                    "kind": clause.get("kind"),
                    "verb": " ".join(clause.get("actions") or ()),
                    "object": " ".join(clause.get("objects") or ()),
                    "qualifier": " ".join(clause.get("qualifiers") or ()),
                    "source": clause.get("source") or "",
                }
                for clause in clauses if isinstance(clause, dict)
            ]
        return list(self.documents.get(INTENTIONS) or ())

    def _stable_intention_sources(self):
        """Clause sources for explicit names; raw intentions are only a fallback."""
        audit = self.documents.get(SPECIFICATION_AUDIT) or {}
        clauses = (audit.get("clauses") if isinstance(audit, dict) else ()) or ()
        sources = [
            clause.get("source") for clause in clauses
            if isinstance(clause, dict) and clause.get("source")
        ]
        if sources:
            return sources
        return list(self.documents.get(INTENTIONS) or ())

    def _responsibility_plan(self, capabilities, capability_intentions,
                             command_leaves, entity_names):
        """Generate responsibilities and retry once when coverage is incomplete.

        Missing or invalid responsibilities are re-asked with the named miss;
        the retry is kept only when it strictly improves coverage (or reduces
        the issue count at the same coverage).
        """
        first = self._generate(
            RESPONSIBILITIES,
            prompts.capability_responsibilities(
                capabilities,
                capability_intentions,
                command_leaves,
                entity_names,
            ),
            grammar_open.capability_responsibilities(),
            store=True,
        )
        body, issues = responsibility_ops.normalize(
            first, capabilities, self.log, intentions=capability_intentions)
        if issues or body["coverage"]["ratio"] < 1.0:
            repaired = self._generate(
                RESPONSIBILITIES,
                prompts.capability_responsibilities(
                    capabilities,
                    capability_intentions,
                    command_leaves,
                    entity_names,
                    feedback=issues,
                    previous=first,
                ),
                grammar_open.capability_responsibilities(),
                store=False,
            )
            if isinstance(repaired, (dict, list)):
                repaired_body, repaired_issues = responsibility_ops.normalize(
                    repaired, capabilities, self.log,
                    intentions=capability_intentions)
                if (repaired_body["coverage"]["ratio"]
                        > body["coverage"]["ratio"]
                        or (
                            repaired_body["coverage"]["ratio"]
                            == body["coverage"]["ratio"]
                            and len(repaired_issues) < len(issues)
                        )):
                    body = repaired_body
                    self.log.write(
                        "[ok] responsibilities: repair improved coverage")
                else:
                    self.log.write(
                        "[!] responsibilities: repair did not improve coverage")
        return body

    def _step_intentions(self, requirements):
        audit = specification.audit(requirements)
        self.documents[SPECIFICATION_AUDIT] = audit
        gaps = [
            clause["id"] for clause in audit["clauses"]
            if clause.get("status") != "complete"
        ]
        self.log.write(
            f"[ok] specification: {audit['coverage']['clauses']} deterministic "
            f"clause(s); structural gaps: {', '.join(gaps) or 'none'}")
        question_payload = self._generate(
            SPECIFICATION_QUESTIONS,
            prompts.specification_questions(audit["clauses"], requirements),
            grammar_open.specification_questions(),
            store=True,
        )
        questions, _question_rejected = spec_review.validate_questions(
            question_payload, audit, requirements, self.log)
        self.documents[SPECIFICATION_QUESTIONS] = questions
        if questions:
            self.log.write(
                f"[!] specification review: {len(questions)} question(s) "
                "need a human before planner decisions")
        clause_candidates = clause_intents.candidates(audit)
        if clause_candidates:
            clause_payload = self._generate(
                CLAUSE_INTENTIONS,
                prompts.clause_intentions(
                    audit["clauses"],
                    candidate_text=linguistics.candidate_block(
                        clause_candidates)),
                grammar_open.clause_intentions(),
                store=True,
            )
            clause_records, clause_rejected = (
                clause_intents.validate_clause_intentions(
                    audit, clause_payload, requirements, self.log))
            # Repair missing clauses one at a time; a whole-set repair lets
            # the model repeat the same cross-clause merge that caused the
            # miss.
            covered = {
                record.get("clause_id") for record in clause_records
            }
            gaps = clause_intents.action_gaps(audit, clause_records)
            for clause in audit["clauses"]:
                clause_id = clause.get("id")
                if clause.get("kind") not in ("capability", "constraint"):
                    continue
                if clause_id in covered and clause_id not in gaps:
                    continue
                focused_inventory = {"clauses": [clause]}
                focused_candidates = clause_intents.candidates(
                    focused_inventory)
                focused_payload = self._generate(
                    CLAUSE_INTENTIONS,
                    prompts.clause_intentions(
                        [clause],
                        candidate_text=linguistics.candidate_block(
                            focused_candidates)),
                    grammar_open.clause_intentions(),
                    store=False,
                )
                repaired, _rejected = (
                    clause_intents.validate_clause_intentions(
                        focused_inventory, focused_payload, requirements,
                        self.log))
                if repaired:
                    clause_records.extend(repaired)
                    clause_records = clause_intents.canonicalize_records(
                        audit, clause_records)
                    covered.update(
                        record.get("clause_id") for record in repaired)
                    self.log.write(
                        f"[ok] clause intentions: focused repair recovered "
                        f"{clause_id}")
                else:
                    self.log.write(
                        f"[!] clause intentions: {clause_id} remains "
                        "uncovered")
            self.documents[CLAUSE_INTENTIONS] = (
                clause_intents.canonicalize_records(audit, clause_records))
            self.log.write(
                f"[ok] clause intentions: "
                f"{len(self.documents[CLAUSE_INTENTIONS])} record(s); "
                f"coverage {clause_intents.coverage(audit, clause_records)}")
        else:
            self.documents[CLAUSE_INTENTIONS] = []
        body = self._generate(
            INTENTIONS,
            prompts.intentions(requirements),
            grammar_open.phrase_list(INTENTIONS),
        )
        if not isinstance(body, list):
            return
        # IDs in canonical intentions must refer to the same ordered list
        # that is written to intentions.json; otherwise a file-based reviewer
        # sees A6 on a different sentence than the planner used.
        body = ordering.canonicalize(INTENTIONS, body)
        self.documents[INTENTIONS] = body
        candidates = linguistics.candidates_for_intentions(requirements, body)
        self.documents[INTENT_CANDIDATES] = candidates
        candidate_text = linguistics.candidate_block(candidates)
        payload = self._generate(
            CANONICAL_INTENTIONS,
            prompts.canonical_intentions(
                requirements, body, candidate_text=candidate_text),
            grammar_open.canonical_intentions(),
        )
        records, rejected = intentions.validate_canonical_intentions(
            body, payload, requirements, self.log)
        raw_by_id = {
            f"A{index}": text for index, text in enumerate(body, 1)
        }

        def covered(record_list):
            return {
                raw_id
                for record in record_list
                for raw_id in record.get("raw_ids") or ()
            }

        # Repair each uncovered raw intention on its own.  A repair of the
        # complete set lets the model repeat the same merge or abstraction that
        # caused the miss; one raw intention and one id make the target exact.
        unresolved = []
        for raw_id, raw_text in raw_by_id.items():
            if raw_id in covered(records):
                continue
            focused_candidates = [
                candidate for candidate in candidates
                if candidate.get("id") == raw_id
            ]
            focused = self._generate(
                CANONICAL_INTENTIONS,
                prompts.canonical_intentions(
                    requirements, [raw_text], intention_ids=[raw_id],
                    candidate_text=linguistics.candidate_block(
                        focused_candidates)),
                grammar_open.canonical_intentions(),
                store=False,
            )
            repaired, repair_rejected = (
                intentions.validate_canonical_intentions(
                    {raw_id: raw_text}, focused, requirements, self.log))
            if not repaired:
                fallback = intentions.grounded_fallback(
                    raw_id, raw_text, requirements, focused_candidates)
                if fallback is not None:
                    repaired = [fallback]
                    self.log.write(
                        f"[ok] canonical intentions: {raw_id} recovered by "
                        "the source-only fallback")
            if repaired:
                records.extend(repaired)
                records = intentions.canonicalize_records(records)
                self.log.write(
                    f"[ok] canonical intentions: focused repair recovered "
                    f"{raw_id}")
            else:
                unresolved.append(raw_id)
                self.log.write(
                    f"[!] canonical intentions: {raw_id} remains unresolved "
                    f"after focused repair")
        self.documents[CANONICAL_INTENTIONS] = intentions.canonicalize_records(
            records)
        if unresolved:
            self.log.write(
                "[!] canonical intentions: unresolved raw intention(s): "
                + ", ".join(unresolved))

    def _data_model_grounding(self):
        """Canonical intention phrases shown to the data-model step.

        Raw `intentions.json` is a free paraphrase and can differ between
        backends even when the canonical records agree (`in the application`
        vs `in the employee management application`).  Ground the model on the
        validated clause/canonical records first, keeping raw phrases only as
        a fallback when no canonical document exists.
        """
        phrases = []
        seen = set()
        for key in (CLAUSE_INTENTIONS, CANONICAL_INTENTIONS):
            for record in self.documents.get(key) or ():
                if not isinstance(record, dict):
                    continue
                verb = str(record.get("verb") or "").strip()
                obj = str(record.get("object") or "").strip()
                if not verb or not obj:
                    continue
                qualifier = str(record.get("qualifier") or "").strip()
                phrase = f"{verb} {obj}"
                if qualifier:
                    phrase += f" ({qualifier})"
                if phrase not in seen:
                    seen.add(phrase)
                    phrases.append(phrase)
        if phrases:
            return phrases
        return [
            phrase for phrase in (self.documents.get(INTENTIONS) or ())
            if isinstance(phrase, str) and phrase.strip()
        ]

    def _step_data_models(self, requirements):
        """Step B: the one step nothing constrains, grounded on canonical use cases.

        Every other step's grammar is generated from the names an earlier step
        produced, so it *cannot* invent one. A emits prose, which cannot become
        a vocabulary — so B ran on the raw requirements with an open grammar.
        Showing it the canonical clause/intention records supplies the
        program's own words without relying on a backend-specific paraphrase.
        See `prompts.intentions_block`.
        """
        phrases = self._data_model_grounding()
        grounding = prompts.intentions_block(phrases)
        if grounding is None:
            self.log.write(
                "[!] step data_models: step A produced no usable phrases — running ungrounded"
            )
        body = self._generate(
            DATA_MODELS,
            prompts.data_models(requirements, grounding),
            grammar_open.data_models(),
        )
        # A primary key declaring `unique=false` contradicts itself; the flag
        # was never read anywhere, so it is noise, not modeling — fixed here
        # so the check below judges the repaired models.
        if isinstance(body, list):
            body = repairs.repair_empty_domain(
                body, requirements, phrases, self.log)
            repairs.repair_primary_key_shapes(body, self.log)
            repairs.repair_primary_key_names(body, self.log)
            repairs.repair_foreign_key_types(body, self.log)
            repairs.repair_primary_key_uniqueness(body, self.log)
            repairs.repair_primary_key_foreign_keys(body, self.log)
            repairs.repair_primary_key_foreign_key_names(body, self.log)
            repairs.repair_entity_status_field_names(body, self.log)
            uniqueness.classify_unique_fields(body, requirements, self.log)
            self.documents[DATA_MODELS] = body
        return body

    def _step_errors(self, requirements):
        """Step E': the application error types, before the services that raise them.

        Placed after step B so a type named for an entity is spelled with that
        entity's own name, and before step E because a contract method names the
        errors it may raise — the registry has to exist first for the reference to
        mean anything. This is the one thing the requirements name that had
        nowhere to go: inventory asks for `CategoryNotFoundError` and
        `ProductNotFoundError`, and every earlier run dropped them silently,
        because no document had a place to record an exception type.

        Ungated: a program with no domain can still fail, and cli_tool's "error
        handling for missing files and malformed CSV" is exactly that case.
        """
        vocab = vocabulary.Vocabulary(entities=self._entities())
        block = prompts.entity_block(vocab) if vocab.entity_names else None
        body = self._generate(
            ERRORS,
            prompts.errors(requirements, block),
            grammar_open.errors(),
        )
        if isinstance(body, list):
            body = error_registry.canonicalize(
                body, self.documents.get(DATA_MODELS), requirements, self.log)
            self.documents[ERRORS] = body

    def _step_invariants(self, requirements):
        """Step C: chained on step B, because an invariant can contradict it.

        The plan's dependency table marked this pair as needing no chaining
        ("chaining here adds noise"), and that was wrong in a way the checker
        could see: an invariant claiming `category_id must be nullable` against a
        model that declares it not nullable, and 60 claiming `product_id must be
        unique` for a foreign key that cannot be. Giving step C the model it has
        to agree with is the same move as every other chained step.
        """
        vocab = vocabulary.Vocabulary(entities=self._entities())
        block = prompts.entity_block(vocab) if vocab.entity_names else None
        if MECHANICAL_SCHEMA:
            body = self._generate(
                INVARIANTS,
                prompts.invariant_rules(requirements, block),
                grammar_open.invariant_list(INVARIANTS),
            )
            rules = [item for item in body if isinstance(item, dict)
                     and item.get("kind") == "rule"] if isinstance(body, list) else []
            rules = schema_invariants.canonicalize_rules(
                rules, self.documents, requirements, self.log)
            body = schema_invariants.merge_invariants(
                schema_invariants.schema_invariants(self.documents, requirements),
                rules,
            )
            self.documents[INVARIANTS] = body
            self.log.write(
                f"[ok] step invariants: {len(body)} invariant(s) — "
                f"{len(body) - len(rules)} schema generated mechanically, "
                f"{len(rules)} rule(s) from the model"
            )
        else:
            body = self._generate(
                INVARIANTS,
                prompts.invariants(requirements, block),
                grammar_open.invariant_list(INVARIANTS),
            )
            if isinstance(body, list):
                schema_items = [
                    item for item in body
                    if isinstance(item, dict) and item.get("kind") != "rule"
                ]
                rules = schema_invariants.canonicalize_rules(
                    [item for item in body
                     if isinstance(item, dict) and item.get("kind") == "rule"],
                    self.documents, requirements, self.log)
                body = schema_invariants.merge_invariants(schema_items, rules)
                self.documents[INVARIANTS] = body
        models = self.documents.get(DATA_MODELS)
        if isinstance(models, list):
            repairs.repair_period_field_types(
                models, requirements, self.log,
                body if isinstance(body, list) else None)
            if isinstance(body, list):
                body = uniqueness.filter_invariants(models, body, self.log)
                body = uniqueness.ensure_invariants(models, body, self.log)
                self.documents[INVARIANTS] = body
            self.documents[DATA_MODELS] = models

    def _step_components(self, requirements):
        """Step D: crud_services is closed to the entities of step B."""
        vocab = vocabulary.Vocabulary(entities=self._entities())
        if not vocab.entity_names:
            self.log.write("[!] step components: no entities from step B — crud_services unconstrained")
        block = prompts.components_block(vocab)
        # The command lines the requirements state, enumerated: discovery is
        # what fails, so the step is handed each line to cover rather than
        # asked to find them. An empty list (prose-only prompts) falls back
        # to discovery, and says so in the log.
        spans = command_lines.extract_command_lines(requirements)
        # A prompt that nests command groups may name a subcommand by a path
        # ("category add"); every other prompt keeps the grammar it always had.
        grammar = grammar_builders.components(
            vocab, paths=command_lines.uses_paths(spans))
        lines_block = prompts.command_lines_block(spans)
        if lines_block is None:
            self.log.write("[!] step components: no command lines extracted — "
                           "deriving the surface from prose")
        else:
            self.log.write(f"[ok] step components: {len(spans)} command line(s) enumerated")
        # The split path exists to bound one call per explicitly named command
        # group.  A prose-only prompt names none, so there is nothing to split
        # on: the plan call would invent the groups and every group call would
        # then ask for a subtree with no required line to fill.  Measured on
        # prompt_60: 14 calls (the plan plus 13 groups) and ~13k generated
        # tokens for a surface the single call writes in one answer.  Disable
        # split here rather than in main.py so every caller gets the same rule.
        split = COMPONENTS_SPLIT and lines_block is not None
        if COMPONENTS_SPLIT and not split:
            self.log.write("[ok] step components: split disabled — no command "
                           "lines to divide into groups")
        if split:
            body = self._generate_components_split(
                requirements, block, lines_block,
                spans=spans,
                paths=command_lines.uses_paths(spans),
            )
        else:
            body = self._generate(
                COMPONENTS,
                prompts.components(requirements, block, lines_block),
                grammar,
            )
            # The single prose call is meant for a CLI surface.  A GUI/API
            # facade is a different judgement: the plan path is what chose the
            # facade and the CRUD operations that feed every later prompt, and
            # the single call can silently drop an operation (GUI's
            # StorageLocation delete).  When the single call comes back
            # non-CLI, ask for the plan instead and keep that answer.
            facade = (body.get("facade") if isinstance(body, dict) else None)
            facade_kind = (facade.get("type") if isinstance(facade, dict) else None)
            if COMPONENTS_SPLIT and facade_kind in ("gui", "api"):
                plan = self._generate(
                    COMPONENTS,
                    prompts.component_plan(requirements, block, lines_block),
                    grammar_components.plan(self._vocabulary(), paths=False),
                )
                if isinstance(plan, dict):
                    self.log.write(
                        "[ok] step components: prose facade is "
                        f"{facade_kind} — kept the plan surface")
                    body = plan
        # A bare command line (`` `library overdue` ``) comes back with a
        # subcommand named `none` stating there is none. The grammar leaves
        # subcommand names free text, so the placeholder is removed here —
        # before the coverage check, so the check judges the real surface.
        if isinstance(body, dict):
            repairs.repair_placeholder_subcommands(body, self.log)
            repairs.repair_argument_signature_subcommands(body, self.log)
            # A prompt that nests command groups gets its path leaves built
            # from its own lines (no-op for every other prompt).
            repairs.repair_nested_paths(body, requirements, self.log)
        # A required flag the requirements pass and the leaf does not declare
        # is added here when the data model types it — the name comes from the
        # requirements' own command line, the type from the model field, so the
        # coverage check below judges the repaired surface.
        if isinstance(body, dict):
            repairs.repair_missing_surface(
                body, requirements, self.documents.get(DATA_MODELS), self.log
            )
            repairs.repair_option_defaults(
                body, self.documents.get(DATA_MODELS), self.log,
                requirements)
            repairs.repair_option_types(
                body, self.documents.get(DATA_MODELS), self.log)
        # A flat `a_b` duplicating a declared `a b` pair goes last: the pair
        # itself may have been added by the surface repair just above (the
        # retry body lacked `member history` while keeping a flat
        # `member_history`), so running this any earlier finds no pair and
        # keeps the flat form it should drop.
        if isinstance(body, dict):
            repairs.repair_flat_command_duplicates(body, self.log)
            repairs.repair_misread_flat_commands(body, self.log)
            repairs.repair_program_word_subcommands(
                body, requirements, self.log)
            repairs.repair_surface_to_command_lines(
                body, self.documents.get(DATA_MODELS), requirements, self.log)
            repairs.repair_duplicate_flat_crud_commands(
                body, requirements, self.log)
            repairs.repair_long_option_names(body, self.log)
            repairs.repair_supported_gui_tech(body, self.log)
        # The prompt orders every requirements command line onto the surface,
        # but the grammar cannot enforce presence — omission is always
        # representable. A surface missing a named command (or a named flag
        # behind a declared verb, like inventory's flagless `product add`)
        # leaves a path the CLI parses but can never run, so a miss is
        # retried once with the miss itself appended to the requirements,
        # exactly as named.
        missing = _missing_commands(body, requirements) + _missing_flags(body, requirements)
        if missing and split:
            # The split path has already asked every group separately.  A
            # full-surface retry here would recreate the very unbounded
            # generation the split exists to avoid.
            self.log.write(
                f"[!] step components still omits {len(missing)} surface item(s); "
                f"split mode keeps the merged result"
            )
        elif missing:
            self.log.write(
                f"[!] step components omits {len(missing)} surface item(s) the requirements "
                f"name — retrying once"
            )
            first = body
            first_result = (self._last_results.get(COMPONENTS) or [None])[-1]
            retry = self._generate(
                COMPONENTS,
                prompts.components(
                    _with_miss_note(
                        requirements, missing,
                        command_lines=_command_lines(requirements),
                    ),
                    block,
                ),
                grammar,
            )
            if isinstance(retry, dict):
                repairs.repair_placeholder_subcommands(retry, self.log)
                repairs.repair_argument_signature_subcommands(retry, self.log)
                repairs.repair_nested_paths(retry, requirements, self.log)
                repairs.repair_missing_surface(
                    retry, requirements, self.documents.get(DATA_MODELS), self.log
                )
                repairs.repair_option_defaults(
                    retry, self.documents.get(DATA_MODELS), self.log,
                    requirements)
                repairs.repair_option_types(
                    retry, self.documents.get(DATA_MODELS), self.log)
                repairs.repair_flat_command_duplicates(retry, self.log)
                repairs.repair_misread_flat_commands(retry, self.log)
                repairs.repair_program_word_subcommands(
                    retry, requirements, self.log)
                repairs.repair_surface_to_command_lines(
                    retry, self.documents.get(DATA_MODELS), requirements,
                    self.log)
                repairs.repair_duplicate_flat_crud_commands(
                    retry, requirements, self.log)
                repairs.repair_long_option_names(retry, self.log)
                repairs.repair_supported_gui_tech(retry, self.log)
                retry_misses = (_missing_commands(retry, requirements)
                                + _missing_flags(retry, requirements))
            else:
                retry_misses = list(missing)
            retry_result = (self._last_results.get(COMPONENTS) or [None])[-1]
            body, _ = _settle_retry(
                COMPONENTS, first, missing, retry, retry_misses,
                self.log, unit="surface item(s)",
            )
            self._mark_retry_selection(COMPONENTS, first, body,
                                       first_result, retry_result)
            # _generate stores every attempt: point the document back at the
            # kept one, or a degrading retry silently replaces good content.
            self.documents[COMPONENTS] = body
        components_completion.complete_crud_entities(
            body, self.documents.get(DATA_MODELS), self.log)
        components_completion.complete_standard_operations(body, self.log)
        repairs.repair_empty_domain_components(
            body, self.documents.get(DATA_MODELS), self.log)
        return body

    def _step_contracts(self, requirements):
        """Step E: service names are new, so the grammar stays open.

        Gated on there being entities, as step H is gated on persistence: a
        service contract exists to act on a domain, so no domain means no
        services. Ungated, this step invented a `HelloWorldService` for a
        program whose data model was, correctly, empty — and step G then
        faithfully built an adapter onto it.
        """
        self.documents[DATA_MODELS] = repairs.repair_join_models(
            self.documents.get(DATA_MODELS), requirements, self.log)
        entities = self._entities()
        if not entities:
            self.log.write("[ok] step contracts: step B produced no entities — no services")
            self.documents[SERVICE_CONTRACTS] = []
            return
        self.documents[COMPONENTS] = repairs.repair_crud_requirements(
            self.documents.get(COMPONENTS), self.documents.get(DATA_MODELS),
            requirements, self.log)
        components_completion.complete_standard_operations(
            self.documents.get(COMPONENTS), self.log)
        vocab = vocabulary.Vocabulary(
            entities=entities,
            crud_operations=vocabulary.crud_requirements(self.documents.get(COMPONENTS)),
            errors=self.documents.get(ERRORS) or (),
        )
        # The service set is a fact about the command surface and the stored
        # entities, not a judgement the open name grammar should leave to the
        # model. Deriving it first is what stops `prompt_19` from spending
        # 6.4k tokens on seven helper services with no command or adapter.
        plan = service_plan.derive(
            self.documents.get(DATA_MODELS),
            self.documents.get(COMPONENTS),
            adapters=self.documents.get(INTERACTION_ADAPTERS),
            persistence_ports=self.documents.get(PERSISTENCE_PORTS),
            log=self.log,
        )
        # The mechanical skeleton is repositories only. Service ownership is
        # discovered in three semantic steps: capabilities first, their
        # responsibilities second, then one owner decision per capability.
        # A service explicitly named in an intention remains a factual fallback.
        entity_names = [entity.name for entity in entities]
        command_leaves = service_plan.command_leaves(
            self.documents.get(COMPONENTS))
        responsibilities = None
        if plan is not None:
            if SERVICE_PLAN_LLM and self.llm is not None:
                capability_intentions = self._capability_intentions()
                audit = self.documents.get(SPECIFICATION_AUDIT) or {}
                actionable_ids = [
                    clause.get("id") for clause in audit.get("clauses") or ()
                    if isinstance(clause, dict)
                    and clause.get("kind") in ("capability", "constraint")
                ]
                first_payload = self._generate(
                    "capability_plan",
                    prompts.capability_plan(
                        capability_intentions,
                        command_leaves,
                        entity_names,
                        actionable_ids=actionable_ids,
                    ),
                    grammar_open.capability_plan(),
                    store=True,
                )
                capability_payload = first_payload
                if isinstance(first_payload, dict):
                    capability_payload, capability_issues = (
                        capability_ops.normalize(
                            first_payload, audit, self.log,
                            complete_missing=True))
                    if (capability_issues
                            or capability_payload["coverage"]["ratio"] < 1.0):
                        repaired = self._generate(
                            "capability_plan",
                            prompts.capability_plan(
                                capability_intentions,
                                command_leaves,
                                entity_names,
                                actionable_ids=actionable_ids,
                                feedback=capability_issues,
                                previous=first_payload,
                            ),
                            grammar_open.capability_plan(),
                            store=False,
                        )
                        if isinstance(repaired, dict):
                            repaired, repaired_issues = capability_ops.normalize(
                                repaired, audit, self.log,
                                complete_missing=True)
                            if repaired["coverage"]["ratio"] > \
                                    capability_payload["coverage"]["ratio"]:
                                capability_payload = repaired
                                capability_issues = repaired_issues
                                self.log.write(
                                    "[ok] capability plan: repair improved "
                                    "clause coverage")
                            else:
                                self.log.write(
                                    "[!] capability plan: repair did not improve "
                                    "clause coverage")
                    self.documents["capability_plan"] = capability_payload
                    capabilities = capability_payload.get("capabilities")
                    self.documents[TECHNICAL_CONCERNS] = (
                        capability_payload.get("technical_concerns") or [])
                else:
                    capabilities = None
                responsibilities = None
                if capabilities is not None:
                    responsibility_body = self._responsibility_plan(
                        capabilities,
                        capability_intentions,
                        command_leaves,
                        entity_names,
                    )
                    self.documents[RESPONSIBILITIES] = responsibility_body
                    responsibilities = responsibility_body["responsibilities"]
                decisions = None
                if capabilities is not None and responsibilities is not None:
                    repositories = [
                        f"{name}: create, read_one, read_all, update, delete"
                        for name in plan.names if name.endswith("Repository")
                    ]
                    explicit_names = service_plan.explicit_service_names(
                        self.documents.get(INTENTIONS) or ())
                    decisions = self._generate(
                        CAPABILITY_SERVICES,
                        prompts.capability_services(
                            capabilities,
                            responsibilities,
                            repositories,
                            entity_names,
                            command_leaves,
                            explicit_names,
                        ),
                        grammar_open.capability_services(),
                        store=True,
                    )
                    mechanical_ids = ()
                    if decisions is not None:
                        mechanical_ids = service_plan.mechanical_capabilities(
                            capabilities,
                            audit,
                            self.documents.get(DATA_MODELS),
                            self.documents.get(COMPONENTS),
                            responsibilities,
                        )
                        decisions = service_plan.normalize_assignments(
                            capabilities, decisions, self.log,
                            mechanical_ids=mechanical_ids,
                            preferred_names=self.preferred_service_names,
                            owner_decisions=self.service_owner_decisions)
                        coverage = service_plan.assignment_coverage(
                            capabilities, decisions)
                        coverage_issues = (
                            list(coverage["missing"])
                            + list(coverage["duplicates"])
                            + list(coverage["invalid"])
                        )
                        if coverage_issues:
                            repaired = self._generate(
                                CAPABILITY_SERVICES,
                                prompts.capability_services(
                                    capabilities,
                                    responsibilities,
                                    repositories,
                                    entity_names,
                                    command_leaves,
                                    explicit_names,
                                    feedback=coverage_issues,
                                    previous=decisions,
                                ),
                                grammar_open.capability_services(),
                                store=False,
                            )
                            if isinstance(repaired, dict):
                                repaired = service_plan.normalize_assignments(
                                    capabilities, repaired, self.log,
                                    mechanical_ids=mechanical_ids,
                                    preferred_names=self.preferred_service_names,
                                    owner_decisions=self.service_owner_decisions)
                                repaired_coverage = (
                                    service_plan.assignment_coverage(
                                        capabilities, repaired))
                                repaired_issues = (
                                    len(repaired_coverage["missing"])
                                    + len(repaired_coverage["duplicates"])
                                    + len(repaired_coverage["invalid"])
                                )
                                if repaired_issues < len(coverage_issues):
                                    decisions = repaired
                                    coverage = repaired_coverage
                                    self.log.write(
                                        "[ok] capability services: repair "
                                        "improved capability coverage")
                                else:
                                    self.log.write(
                                        "[!] capability services: repair did "
                                        "not improve capability coverage")
                        decisions = service_plan.canonicalize_rationales(
                            decisions, capabilities, responsibilities)
                        decisions["coverage"] = coverage
                        self.documents[CAPABILITY_SERVICES] = decisions
                        plan = service_plan.apply_capability_services(
                            plan,
                            capabilities,
                            responsibilities,
                            decisions,
                            entity_names,
                            log=self.log,
                        )
            else:
                self.log.write(
                    "[ok] service plan: LLM planner disabled; using explicit "
                    "intention service names"
                )
            plan = service_plan.apply_explicit_services(
                plan, self._stable_intention_sources(), log=self.log,
            )
        service_names = plan.names if plan is not None else ()
        plan_block = prompts.service_plan_block(
            service_names, plan.evidence if plan is not None else ())
        if service_names:
            self.log.write(
                f"[ok] step contracts: service plan closed to "
                f"{len(service_names)} name(s): {', '.join(service_names)}"
            )
        else:
            self.log.write(
                "[!] step contracts: service plan could not be closed — using "
                "the open service-name grammar"
            )
        # E owns the repositories it declares, so it must be told which
        # operations each entity needs — otherwise it writes "standard CRUD"
        # from an adjective rather than from the list, and every delete is lost.
        # The completion below adds any repository E omits; service contracts
        # are still the authoritative list for the later adapter step.
        block = prompts.requirements_block(vocab)
        if plan_block:
            block = f"{block}\n\n{plan_block}" if block else plan_block
        custom_names = prompts.requirements_block(vocab, operations=False)
        if plan_block:
            custom_names = (
                f"{custom_names}\n\n{plan_block}" if custom_names else plan_block
            )
        grammar = grammar_open.service_contracts(service_names)
        if MECHANICAL_SERVICES:
            body = self._generate(
                SERVICE_CONTRACTS,
                prompts.service_contracts_custom(requirements, custom_names),
                grammar,
            )
            body = service_contracts.complete(
                body,
                self.documents.get(DATA_MODELS),
                vocab.crud_operations,
                self.documents.get(ERRORS),
                self.log,
            )
        else:
            body = self._generate(
                SERVICE_CONTRACTS,
                prompts.service_contracts(requirements, block),
                grammar,
            )
        # The grammar now closes these suffixes, but a resume can start from a
        # document written before that rule existed.  Canonicalising here also
        # lets the mechanical CRUD completion find `EntityService` and
        # `EntityRepository` under their expected names.
        repairs.repair_holder_names(self.documents, log=self.log)
        body = self.documents.get(SERVICE_CONTRACTS)
        repairs.repair_parameter_names(
            body, self.documents.get(DATA_MODELS), self.log)
        repairs.repair_numeric_parameter_types(body, self.log)
        repairs.repair_create_parameter_names(
            body, self.documents.get(DATA_MODELS), self.log)
        repairs.repair_service_entities(
            self.documents.get(COMPONENTS),
            self.documents.get(DATA_MODELS),
            body,
            self.log,
        )
        repairs.repair_required_create_parameters(
            body, self.documents.get(DATA_MODELS), self.log)
        repairs.repair_delete_capabilities(
            self.documents.get(COMPONENTS), body,
            self.documents.get(DATA_MODELS), self.log)
        body = repairs.repair_planned_service_actions(
            body,
            self.documents.get(DATA_MODELS),
            responsibilities or (),
            self.documents.get(CAPABILITY_SERVICES),
            requirements,
            self.log,
        )
        # The service body can name an entity the components step omitted
        # (`Customer` in a short order prompt). That repair has just added it
        # to crud_services, so recompute the operations before repository
        # completion; a stale snapshot would leave `CustomerRepository`
        # undeclared and the first-pass probe would report no_repository.
        operations = vocabulary.crud_requirements(
            self.documents.get(COMPONENTS))
        # Repositories are derived facts, not a judgement the open grammar can
        # safely leave out.  Fill every required repository and required CRUD
        # method mechanically, keeping any custom methods the model supplied.
        body = repository_contracts.complete(
            body,
            self.documents.get(DATA_MODELS),
            operations,
            self.documents.get(ERRORS),
            self.log,
        )
        body = repository_contracts.complete_methods(
            body,
            self.documents.get(DATA_MODELS),
            operations,
            self.documents.get(ERRORS),
            self.log,
        )
        body = repairs.repair_missing_key_parameters(
            body, self.documents.get(DATA_MODELS), self.log
        )
        body = repairs.repair_total_count_parameters(
            body, self.documents.get(DATA_MODELS), self.log
        )
        repairs.repair_create_signature_fields(
            body, self.documents.get(DATA_MODELS), self.log
        )
        self.documents[COMPONENTS] = surface_completion.complete(
            self.documents.get(COMPONENTS),
            body,
            self.documents.get(DATA_MODELS),
            requirements,
            self.log,
        )
        # A signature is a specification the generated body must honour, so a
        # method that returns `dict[str, object]` where the entity is known is a
        # defect no generation can repair without overriding the contract.
        if isinstance(body, list):
            # A sibling class that landed inside this service's method list is
            # not a callable; remove it before return types or patterns see it.
            body = repairs.repair_nested_declarations(
                body, self.log, document=SERVICE_CONTRACTS)
            self.documents[SERVICE_CONTRACTS] = return_types.repair_contract_returns(
                body, self._entities(), self.log
            )
        # The operations block is a minimum the interface must provide, but the
        # grammar cannot enforce that a create/delete method exists — absence is
        # always representable. A miss is retried once with the miss itself
        # appended, exactly as named.
        missing = _unmet_operations(
            self.documents.get(COMPONENTS),
            {
                SERVICE_CONTRACTS: self.documents.get(SERVICE_CONTRACTS),
                PERSISTENCE_PORTS: self.documents.get(PERSISTENCE_PORTS),
            },
        ) + _missing_planned_services(
            self.documents.get(CAPABILITY_SERVICES),
            self.documents.get(SERVICE_CONTRACTS),
        )
        if missing:
            self.log.write(
                f"[!] step contracts omits {len(missing)} required operation(s) — "
                f"retrying once"
            )
            first = self.documents.get(SERVICE_CONTRACTS)
            first_result = (self._last_results.get(SERVICE_CONTRACTS) or [None])[-1]
            retry = self._generate(
                SERVICE_CONTRACTS,
                prompts.service_contracts_custom(
                    _with_miss_note(requirements, missing), custom_names)
                if MECHANICAL_SERVICES else
                prompts.service_contracts(
                    _with_miss_note(requirements, missing), block),
                grammar,
            )
            if MECHANICAL_SERVICES:
                retry = service_contracts.complete(
                    retry,
                    self.documents.get(DATA_MODELS),
                    vocab.crud_operations,
                    self.documents.get(ERRORS),
                    self.log,
                )
            retry = repository_contracts.complete(
                retry,
                self.documents.get(DATA_MODELS),
                vocab.crud_operations,
                self.documents.get(ERRORS),
                self.log,
            )
            if isinstance(retry, list):
                retry = return_types.repair_contract_returns(
                    retry, self._entities(), self.log
                )
                self.documents[SERVICE_CONTRACTS] = retry
                retry_misses = _unmet_operations(
                    self.documents.get(COMPONENTS),
                    {
                        SERVICE_CONTRACTS: retry,
                        PERSISTENCE_PORTS: self.documents.get(PERSISTENCE_PORTS),
                    },
                ) + _missing_planned_services(
                    self.documents.get(CAPABILITY_SERVICES), retry)
            else:
                retry_misses = list(missing)
            retry_result = (self._last_results.get(SERVICE_CONTRACTS) or [None])[-1]
            body, _ = _settle_retry(
                SERVICE_CONTRACTS, first, missing, retry, retry_misses,
                self.log, unit="required operation(s)",
            )
            self._mark_retry_selection(SERVICE_CONTRACTS, first, body,
                                       first_result, retry_result)
            self.documents[SERVICE_CONTRACTS] = body
        self.documents[SERVICE_CONTRACTS] = (
            repairs.repair_generic_type_spellings(
                self.documents.get(SERVICE_CONTRACTS),
                self.documents.get(DATA_MODELS), self.log))
        self.documents[SERVICE_CONTRACTS] = repairs.repair_id_param_types(
            self.documents.get(SERVICE_CONTRACTS), self.documents.get(DATA_MODELS),
            self.log)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_mapping_create_params(
            self.documents.get(SERVICE_CONTRACTS), self.documents.get(DATA_MODELS),
            self.log)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_create_key_parameters(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.log,
            requirements=requirements)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_total_count_parameters(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.log)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_prose_query_actions(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), requirements, self.log)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_named_service_methods(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.documents.get(ERRORS),
            requirements, self.log)
        self.documents[SERVICE_CONTRACTS] = repairs.repair_nullable_finders(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.log)
        self.documents[SERVICE_CONTRACTS] = (
            repairs.repair_state_action_repository_methods(
                self.documents.get(SERVICE_CONTRACTS),
                self.documents.get(DATA_MODELS), self.log))

    def _repair_errors(self):
        """Remove the two error contradictions the grammar cannot express (§9.28).

        Run after step E because both documents have to exist first: the registry
        is what `raises` resolves against, and the keep/drop decision for a
        duplicate subject follows which name a method actually raises. The
        constraints are global — two names meaning one thing, a create raising
        its own not-found — so no GBNF expresses them, and the check for each is
        shared with the checker to keep one definition.
        """
        services = self.documents.get(SERVICE_CONTRACTS)
        errors, services = repairs.repair_errors(
            self.documents.get(ERRORS), services, self.log
        )
        # A raised name that the registry does not declare is a hard blocker.
        # Validation-shaped names the prompt never grounds are dropped; the
        # remaining names are registered so the contract stays implementable.
        errors, services = repairs.repair_unknown_raises(
            errors, services, getattr(self, "requirements", ""), self.log
        )
        # A state action taking an entity key needs the matching not-found
        # error; the key parameter and the verb are the evidence. This runs
        # before the unraised-error pass so the new raise keeps the class.
        errors, services = repairs.repair_state_action_not_found(
            errors, services, self.documents.get(DATA_MODELS), self.log)
        # A declared error that no method raises is dead code. The registry keeps
        # one when a method raises it, when the requirements name it, or when a
        # distinctive word of its name is grounded in the requirements; otherwise
        # it is dropped (§9.34).
        errors = repairs.repair_unraised_errors(
            errors, services, getattr(self, "requirements", ""), self.log
        )
        services = repairs.repair_reader_not_found_raises(
            services, self.documents.get(DATA_MODELS), errors, self.log
        )
        errors = error_registry.format_registry(
            errors, self.documents.get(DATA_MODELS))
        self.documents[ERRORS] = errors
        if isinstance(services, list):
            self.documents[SERVICE_CONTRACTS] = services

    def _step_patterns(self):
        """Step F: classify invariants and contract methods into kernel patterns.

        The classifier reads the last-token logits from the ordinary
        `logits_all=False` extractor context, so a no-domain run still loads
        nothing extra. `classifier_factory` is a deferred-loader escape hatch
        for callers that genuinely need a separate model; when it is absent,
        the extractor itself is the classifier.
        """
        items = classification.classification_items(self.documents)
        if not items:
            self.log.write("[ok] step patterns: nothing to classify")
            self.documents[PATTERN_MATCHES] = []
            return
        if self.classifier is None and self.classifier_factory is not None:
            self.classifier = self.classifier_factory()
        classifier = self.classifier or self.llm
        matches = classification.classify_documents(classifier, self.documents, self.log)
        matches = repairs.repair_compound_aggregate_patterns(matches, self.log)
        self.documents[PATTERN_MATCHES] = (
            repairs.repair_unsupported_price_margins(matches, self.log))

    def _step_adapters(self, requirements):
        """Step G: targets are closed to step E's services and step B's entities.

        Gated on there being services: an adapter maps an external action onto a
        service method, so with no services there is nothing to map onto and an
        empty list is the correct answer rather than an invention.
        """
        repairs.repair_flat_prose_surface(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            requirements,
            self.log,
        )
        vocab = vocabulary.Vocabulary(entities=self._entities(), services=self._services())
        if not vocab.services:
            self.log.write("[ok] step adapters: step E produced no services — no adapters")
            self.documents[INTERACTION_ADAPTERS] = []
            return
        facade = (self.documents.get(COMPONENTS) or {}).get("facade")
        facade_kind = (facade.get("type") if isinstance(facade, dict) else "") or ""
        if facade_kind.lower() in ("gui", "api"):
            # Interaction adapters map command-line input.  The GUI emitter
            # binds its CRUD panels straight to the repositories/services, and
            # the GUI acceptance suite passes with an empty adapter list; asking
            # the model for one costs ~96 s and ~3.4k tokens on the wine prompt.
            self.log.write(
                "[ok] step adapters: non-CLI facade — no CLI input adapters")
            self.documents[INTERACTION_ADAPTERS] = []
            return
        block = prompts.combined_block(vocab)
        grammar = grammar_builders.adapters(vocab)
        body = None
        components = self.documents.get(COMPONENTS)
        services = self.documents.get(SERVICE_CONTRACTS)
        models = self.documents.get(DATA_MODELS)
        if MECHANICAL_ADAPTERS:
            explicit_surface = bool(
                command_lines.extract_command_lines(requirements))
            derived, reason = adapters_mechanical.derive_adapters(
                components, services, models, requirements, allow_prose=True)
            if derived is not None:
                self.documents[INTERACTION_ADAPTERS] = derived
                source = "explicit surface" if explicit_surface \
                    else "model-chosen prose surface"
                self.log.write(
                    f"[ok] step adapters: {len(derived)} adapter(s) derived "
                    f"mechanically from the {source}"
                )
                body = derived
            else:
                # Surface and flag repairs are deterministic. Try them before
                # paying for a model call: the post-repair re-derivation was
                # previously only reached after the model had already run.
                repairs.repair_missing_surface(
                    components, requirements, models, self.log)
                repairs.repair_missing_method_flags(
                    components, requirements, services, self.log)
                retried, retry_reason = adapters_mechanical.derive_adapters(
                    components, services, models, requirements,
                    allow_prose=True)
                if retried is not None:
                    self.documents[INTERACTION_ADAPTERS] = retried
                    self.log.write(
                        f"[ok] step adapters: {len(retried)} adapter(s) "
                        "re-derived after surface repairs"
                    )
                    body = retried
                else:
                    self.log.write(
                        f"[!] step adapters: mechanical derivation declined "
                        f"({reason}); retry after surface repairs declined "
                        f"({retry_reason}) — asking the model"
                    )
        if body is None:
            self._generate(
                INTERACTION_ADAPTERS,
                prompts.adapters(requirements, block),
                grammar,
            )
        self._repair_adapters()
        self.documents[INTERACTION_ADAPTERS] = repairs.repair_duplicate_adapters(
            self.documents.get(INTERACTION_ADAPTERS), self.log)
        self.documents[INTERACTION_ADAPTERS] = repairs.repair_duplicate_action_adapters(
            self.documents.get(INTERACTION_ADAPTERS), self.log)
        ports = self.documents.get(PERSISTENCE_PORTS)
        repairs.repair_adapter_missing_params(
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            self.log,
            repositories=(ports.get("repositories")
                          if isinstance(ports, dict) else None),
        )
        # An adapter assembling an undeclared model field (`author_id` into a
        # `Book` with no such field) fails at construction no matter what the
        # CLI supplies, and a required field no bound leaf flag supplies
        # (`file_path` where the leaf offers `--output`) strands the action.
        # Field names are free text the grammar cannot constrain, so either
        # miss is retried once with the miss itself appended, exactly as named.
        # (A miss the surface owns instead — a flag the requirements name and
        # no leaf declares, like inventory's flagless `product add` — is step
        # D's retry to heal; it is listed here only when the adapter side can
        # also move, e.g. renaming the field to the flag.)
        # A mapping create whose CLI only exposes line fields cannot consume
        # them. The generator already falls back to the entity's plain create;
        # doing it here makes readiness judge the same surface generation
        # will emit instead of a false hard blocker.
        adapters = self.documents.get(INTERACTION_ADAPTERS)
        ports = self.documents.get(PERSISTENCE_PORTS)
        repositories = (ports.get("repositories")
                        if isinstance(ports, dict) else None) or []
        repairs.repair_aggregate_create_adapters(
            self.documents.get(COMPONENTS), adapters,
            self.documents.get(SERVICE_CONTRACTS), repositories,
            self.documents.get(DATA_MODELS), self.log)
        unknown = _unknown_model_fields(self.documents) + _uncovered_cli_fields(self.documents)
        if unknown:
            self.log.write(
                f"[!] step adapters has {len(unknown)} unreachable field(s) — "
                f"retrying once"
            )
            first = self.documents.get(INTERACTION_ADAPTERS)
            first_result = (self._last_results.get(INTERACTION_ADAPTERS) or [None])[-1]
            retry = self._generate(
                INTERACTION_ADAPTERS,
                prompts.adapters(_with_miss_note(requirements, unknown), block),
                grammar,
            )
            if isinstance(retry, list):
                self._repair_adapters()
                retry_misses = (_unknown_model_fields(self.documents)
                                + _uncovered_cli_fields(self.documents))
            else:
                retry, retry_misses = None, list(unknown)
            retry_result = (self._last_results.get(INTERACTION_ADAPTERS) or [None])[-1]
            kept, _ = _settle_retry(
                INTERACTION_ADAPTERS, first, unknown, retry, retry_misses,
                self.log, unit="unreachable field(s)", prefer_richer=True,
            )
            self._mark_retry_selection(INTERACTION_ADAPTERS, first, kept,
                                       first_result, retry_result)
            # _generate stores every attempt: point the document back at the
            # kept one, or a degrading retry silently replaces good content.
            self.documents[INTERACTION_ADAPTERS] = kept
        # A search/export action whose service contract only names `read_all`
        # has no capability method to call; an import described in prose has
        # no action at all. Add both mechanically, then let the surface pass
        # below derive the leaves from the completed adapter set.
        repairs.repair_capability_adapters(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(DATA_MODELS),
            requirements,
            self.log,
            persistence_ports=self.documents.get(PERSISTENCE_PORTS),
        )
        # A capability method added to a repository contract after step H must
        # reach the persistence port too; otherwise the checker sees one
        # interface declared two ways.
        if isinstance(self.documents.get(PERSISTENCE_PORTS), dict):
            self.documents[PERSISTENCE_PORTS] = interfaces.unify_repository_interfaces(
                self.documents.get(PERSISTENCE_PORTS),
                self.documents.get(SERVICE_CONTRACTS),
                self.log,
            )
        # A capability method is added after the first target pass. Its
        # parameter names are the new truth: an adapter that still points at
        # the method it replaced (`file_path`/`start_date` vs
        # `output`/`from_date`) must be redirected now, before readiness.
        repairs.repair_adapter_targets(
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(SERVICE_CONTRACTS), self.log)
        # The surface and adapter steps are separate: an adapter can require
        # a value the surface never declares. Expose it after both exist so
        # the readiness probe judges a runnable leaf, not a stranded call.
        repairs.repair_missing_adapter_flags(
            self.documents.get(COMPONENTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            self.log,
        )
        # A boolean selector can name a filter the adapter document never
        # wired (`--available-only` beside `filter_books_by_available_copies`).
        # The flag otherwise parses and is ignored; the one-parameter method
        # supplies the missing action.
        repairs.repair_missing_filter_actions(
            self.documents.get(COMPONENTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            self.log,
        )
        repairs.repair_delete_adapter_fields(
            self.documents.get(INTERACTION_ADAPTERS), self.log)
        repairs.repair_delete_surface(
            self.documents.get(COMPONENTS), self.log)
        repairs.repair_surface_from_adapters(
            self.documents.get(COMPONENTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(DATA_MODELS),
            self.documents.get(SERVICE_CONTRACTS),
            requirements,
            self.log,
        )
        # Rebuild the explicit prose surface after the adapter repairs: the
        # surface-from-adapters pass can shrink it to the actions the model
        # happened to emit. The CRUD completion then restores the commands the
        # service contracts prove, and the adapter completion binds them.
        self.documents[COMPONENTS] = surface_completion.complete(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            requirements,
            self.log,
        )
        repairs.repair_surface_to_command_lines(
            self.documents.get(COMPONENTS),
            self.documents.get(DATA_MODELS),
            requirements,
            self.log,
        )
        repairs.repair_duplicate_flat_crud_commands(
            self.documents.get(COMPONENTS), requirements, self.log)
        # Dropping a model-named group can also drop a nested leaf the
        # requirements explicitly name (`hotel reserve` inside a model's
        # `Reservation` group).  Restore any missing explicit command line
        # before adapter completion binds it.
        repairs.repair_missing_surface(
            self.documents.get(COMPONENTS),
            requirements,
            self.documents.get(DATA_MODELS),
            self.log,
        )
        self.documents[INTERACTION_ADAPTERS] = adapters_mechanical.complete_missing(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS),
            self.documents.get(INTERACTION_ADAPTERS),
            requirements,
            self.log,
        )
        self.documents[INTERACTION_ADAPTERS] = repairs.repair_duplicate_adapters(
            self.documents.get(INTERACTION_ADAPTERS), self.log)
        self.documents[INTERACTION_ADAPTERS] = repairs.repair_duplicate_action_adapters(
            self.documents.get(INTERACTION_ADAPTERS), self.log)
        # The surface and the adapter now exist, so their spellings can be
        # reconciled: `--budget` to the adapter's `monthly_budget` target, and
        # a truly dead optional flag removed from a bound leaf.  Then drop a
        # flat command neither a method nor an adapter can serve.
        repairs.repair_adapter_surface_fields(
            self.documents.get(COMPONENTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.log,
        )
        repairs.repair_unbacked_flat_commands(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.log,
        )
        repairs.repair_unbacked_subcommands(
            self.documents.get(COMPONENTS),
            self.documents.get(SERVICE_CONTRACTS),
            requirements,
            self.log,
        )
        repairs.repair_cross_entity_adapters(
            self.documents.get(COMPONENTS),
            self.documents.get(INTERACTION_ADAPTERS),
            self.documents.get(SERVICE_CONTRACTS),
            self.log,
        )
        # Step E's reader repair ran before the adapter/grounding pass could
        # remove a duplicate state service. Re-run it on the final contracts so
        # a not-found error still has its reader after that pruning.
        self.documents[SERVICE_CONTRACTS] = (
            repairs.repair_reader_not_found_raises(
                self.documents.get(SERVICE_CONTRACTS),
                self.documents.get(DATA_MODELS),
                self.documents.get(ERRORS),
                self.log,
                force=True,
            )
        )

    def _repair_adapters(self):
        """Deterministic adapter repairs, sharing the checker's predicates."""
        adapters = self.documents.get(INTERACTION_ADAPTERS)
        if not isinstance(adapters, list):
            return
        ports = self.documents.get(PERSISTENCE_PORTS)
        repositories = (ports.get("repositories")
                        if isinstance(ports, dict) else None) or []
        # A transform that contradicts the field's name — a count converted
        # to cents, a single name read as a list — is not expressible in the
        # grammar (transform is an enum, the name is free text), so it is
        # removed here, reusing the checker's own predicate (§9.28).
        repairs.repair_adapter_transforms(
            adapters, self.log, self.documents.get(SERVICE_CONTRACTS))
        repairs.repair_adapter_id_transforms(
            adapters, self.documents.get(SERVICE_CONTRACTS), self.log)
        repairs.repair_adapter_lookup_entities(
            adapters, self.documents.get(SERVICE_CONTRACTS), repositories,
            self.documents.get(DATA_MODELS), self.log)
        # A field mapped past a parameter of its own name — `category_id`
        # into `data` while the method declares `category_id` — is the same
        # class of defect: the field's name and the method's parameter list
        # are never related by the prompt block or the grammar, so the
        # redirect happens here, reusing the checker's predicate.
        repairs.repair_adapter_targets(
            adapters, self.documents.get(SERVICE_CONTRACTS), self.log
        )
        # A field targeting an entity parameter must spell a declared model
        # field — the generator builds `Model(**fields)` — so a flag spelling
        # with proven units is renamed to its unique model field (`amount` to
        # `amount_cents` under DECIMAL_TO_CENTS). DIRECT carries no unit
        # evidence and is never renamed.
        repairs.repair_adapter_field_names(
            adapters, self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.log
        )
        # Required NOT NULL fields the adapter never maps are added from the
        # model. Exposing the new flags happens after the retry/settle pass:
        # a field the surface cannot supply is a miss to name to the model
        # first, not one to paper over with a flag before that attempt.
        repairs.repair_create_adapter_fields(
            adapters, self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(DATA_MODELS), self.log)

    @staticmethod
    def _group_block(spans, group):
        """The exact command lines belonging to one top-level group.

        Prose-only prompts have no such lines; the model then chooses the
        subtree.  When the requirements do name command lines, passing all of
        them to every group makes a group repeat the whole surface instead of
        filling only its own subtree.
        """
        if not spans:
            return None
        attributed = command_lines.path_attribution(spans)
        lines = []
        for span, (command, path, flags) in zip(spans, attributed):
            if command != group:
                continue
            flag_text = " ".join(
                ("--" + flag if required else "[--" + flag + "]")
                for flag, required in flags
            )
            target = (
                f"subcommand `{path}`" if path
                else "this command's own options; no subcommand"
            )
            lines.append(f"- `{span}` -> {target}; flags: {flag_text or 'none'}")
        if not lines:
            return None
        return (
            f"Required lines for the top-level command `{group}`. "
            "Do not create a subcommand named after the top-level command. "
            "Use exactly these subcommands and flags; do not add unrelated "
            "subcommands:\n" + "\n".join(lines)
        )

    @staticmethod
    def _group_option_specs(spans, group):
        if not spans:
            return {}
        attributed = command_lines.path_attribution(spans)
        specs = {}
        for command, path, flags in attributed:
            if command == group:
                specs[path] = [name for name, _required in flags]
        return specs

    @staticmethod
    def _group_subcommands(spans, group):
        if not spans:
            return None
        attributed = command_lines.path_attribution(spans)
        return [path for command, path, _flags in attributed
                if command == group and path]

    def _generate_components_split(self, requirements, block, lines_block,
                                   spans=(), paths=False):
        """Generate the surface plan, then one subtree per top-level command."""
        plan = self._generate(
            COMPONENTS,
            prompts.component_plan(requirements, block, lines_block),
            grammar_components.plan(self._vocabulary(), paths=paths),
        )
        if not isinstance(plan, dict):
            return None
        facade = plan.get("facade")
        invocation = facade.get("invocation") if isinstance(facade, dict) else None
        if not isinstance(invocation, dict):
            # A CLI technology with no invocation is contradictory.  When the
            # requirements give explicit command lines, seed the plan from them
            # rather than accepting an empty surface from the model.
            technology = facade.get("technology") if isinstance(facade, dict) else None
            if technology in {"click", "argparse", "sys.argv"} and spans:
                commands = []
                for command, _path, _flags in command_lines.path_attribution(spans):
                    if command not in commands:
                        commands.append(command)
                if commands:
                    invocation = {
                        "positional": [],
                        "options": [],
                        "commands": [{"name": name} for name in commands],
                    }
                    facade["invocation"] = invocation
                    self.log.write(
                        f"[ok] step components: repaired empty invocation with "
                        f"{len(commands)} planned command group(s)"
                    )
            if not isinstance(invocation, dict):
                return plan
        commands = invocation.get("commands")
        if not isinstance(commands, list) or not commands:
            return plan

        # Each top-level command group is independent once the plan exists.
        # `_generate(store=False)` keeps the per-group answers out of the
        # document map: only the merged plan is the components document. A
        # single-slot server will queue these requests, so the caller can turn
        # the option off again without changing the result.
        pending = []
        for entry in commands:
            name = entry.get("name") if isinstance(entry, dict) else entry
            if not isinstance(name, str) or not name.strip():
                continue
            pending.append(name)

        def generate_group(name):
            return self._generate(
                "command_group",
                prompts.component_group(
                    requirements, name, block,
                    self._group_block(spans, name),
                ),
                grammar_components.command_group(
                    paths=paths,
                    subcommands=self._group_subcommands(spans, name),
                    option_specs=self._group_option_specs(spans, name),
                ),
                # Concurrent groups must not race on one document key. In the
                # sequential path keep the historical intermediate file.
                store=not self.parallel_run,
            )

        if self.parallel_run and self.parallel_workers > 1 and len(pending) > 1:
            with ThreadPoolExecutor(
                max_workers=min(self.parallel_workers, len(pending))
            ) as pool:
                groups = list(pool.map(generate_group, pending))
        else:
            groups = [generate_group(name) for name in pending]

        merged = []
        for name, group in zip(pending, groups):
            if not isinstance(group, dict):
                self.log.write(
                    f"[!] step components: group '{name}' produced no usable subtree"
                )
                continue
            merged.append({
                "name": name,
                "options": group.get("options") or [],
                "subcommands": group.get("subcommands") or [],
            })
        invocation["commands"] = merged
        # Each group was generated independently, so the same subcommand or
        # option can occur twice after merging.  The single-call path gets the
        # same pass in `_generate`; the split path must apply it to the merged
        # plan, not to the separate group answers.
        plan, removed = dedupe.deduplicate(COMPONENTS, plan)
        if removed:
            self.log.write(
                f"[ok] step components: removed {removed} exactly repeated "
                "name(s) from the merged split surface"
            )
        self.documents[COMPONENTS] = plan
        return plan

    def _vocabulary(self):
        return vocabulary.Vocabulary(entities=self._entities())

    def _step_persistence(self, requirements):
        """Step H: repositories and mappings are fixed by steps B and D."""
        components = self.documents.get(COMPONENTS)
        repairs.repair_persistence_consistency(components, self.log)
        if not persistence_required(components):
            # A skipped step must not leave a `null` ports document behind.
            # Nothing is required, so the clean representation is no file at
            # all; the checker only demands one when persistence is required.
            self.documents.pop(PERSISTENCE_PORTS, None)
            self.log.write("[ok] step persistence: components declare no persistence — step skipped")
            return
        vocab = vocabulary.Vocabulary(
            entities=self._entities(),
            crud_entities=vocabulary.crud_entity_names(components),
            crud_operations=vocabulary.crud_requirements(components),
        )
        if not vocab.entity_names and not vocab.crud_entities:
            self.documents.pop(PERSISTENCE_PORTS, None)
            self.log.write("[!] step persistence: no entities to persist — step skipped")
            return
        entries = grammar_persistence.persisted_entities(vocab)
        planned_services = (
            (self.documents.get(CAPABILITY_SERVICES) or {}).get("services")
            if isinstance(self.documents.get(CAPABILITY_SERVICES), dict)
            else None
        )
        if isinstance(planned_services, list) and not planned_services:
            intentions = (
                self.documents.get(CLAUSE_INTENTIONS)
                or self._capability_intentions()
            )
            planned = persistence_plan.repositories(
                self.documents.get(DATA_MODELS), intentions)
            body = {"repositories": [
                {
                    "entity": entity,
                    "interface_name": f"{entity}Repository",
                    "methods": planned.get(entity, []),
                }
                for entity, _key in entries
            ]}
            self.log.write(
                "[ok] step persistence: derived repository methods "
                "deterministically (no domain service)"
            )
        else:
            body = self._generate(
                PERSISTENCE_PORTS,
                prompts.repository_methods(
                    requirements, prompts.requirements_block(vocab)),
                grammar_persistence.repository_methods(vocab),
            )
        if body is None:
            return
        # Mappings are a function of the data model.  Add them mechanically;
        # the model only supplied the custom repository methods above.
        if isinstance(body, dict):
            body = {
                **body,
                "entity_mappings": mappings.entity_mappings(
                    self.documents.get(DATA_MODELS),
                    [entity for entity, _key in entries],
                ),
            }
        # Custom aggregates are discovered by H, but adapters and code
        # generation read E.  Merge H's extra methods into the mechanical E
        # repository before unification makes E the final method set.
        self.documents[SERVICE_CONTRACTS] = interfaces.merge_repository_methods(
            self.documents.get(SERVICE_CONTRACTS), body, self.log
        )
        self.documents[SERVICE_CONTRACTS], removed = dedupe.deduplicate(
            SERVICE_CONTRACTS, self.documents.get(SERVICE_CONTRACTS))
        if removed:
            self.log.write(
                f"[ok] step persistence: removed {removed} duplicate service "
                "method name(s) after merging repositories"
            )
        # A repository step E already declared is the same class, so its method
        # set is E's; H keeps the mapping it alone produces. Without this the two
        # documents described one interface two ways in all five domain prompts.
        unified = interfaces.unify_repository_interfaces(
            body, self.documents.get(SERVICE_CONTRACTS), self.log
        )
        # H can repeat the same nesting defect, and a repository H declares
        # alone is not overwritten by E; clean it before pattern matching.
        if isinstance(unified, dict):
            repairs.repair_nested_declarations(
                unified.get("repositories"), self.log,
                document=PERSISTENCE_PORTS)
        # Repaired after unification so the figure logged is what the document
        # actually ends up with, and so a repository only step H declares is
        # covered too.
        self.documents[PERSISTENCE_PORTS] = return_types.repair_port_returns(
            unified, self._entities(), self.log
        )
        self.documents[PERSISTENCE_PORTS], removed = dedupe.deduplicate(
            PERSISTENCE_PORTS, self.documents.get(PERSISTENCE_PORTS))
        if removed:
            self.log.write(
                f"[ok] step persistence: removed {removed} duplicate method or "
                "parameter name(s) after unification"
            )
        # E can declare a repository H omitted: a reference entity reached
        # through a domain service rather than its own repository. Copy the
        # E interface into the ports now, before readiness, so the first pass
        # and the repair pass judge one consistent interface set.
        self.documents[PERSISTENCE_PORTS] = (
            interfaces.complete_missing_repositories(
                self.documents.get(PERSISTENCE_PORTS),
                self.documents.get(SERVICE_CONTRACTS),
                self.log,
            )
        )
        repairs.repair_delegation_signatures(
            self.documents.get(SERVICE_CONTRACTS),
            self.documents.get(PERSISTENCE_PORTS), self.log)
        self.documents[PERSISTENCE_PORTS] = (
            repairs.repair_generic_type_spellings(
                self.documents.get(PERSISTENCE_PORTS),
                self.documents.get(DATA_MODELS), self.log))
        # A list filter keyed by `<related>_id` needs that FK on the model.
        # Add it before the create repairs so the same pass can expose the
        # required column on the repository's plain create.
        self.documents[DATA_MODELS] = repairs.repair_missing_relation_filters(
            self.documents.get(DATA_MODELS),
            (self.documents.get(PERSISTENCE_PORTS) or {}).get("repositories"),
            self.log)
        port_repositories = (
            (self.documents.get(PERSISTENCE_PORTS) or {}).get("repositories")
            if isinstance(self.documents.get(PERSISTENCE_PORTS), dict) else [])
        repairs.repair_parameter_names(
            port_repositories, self.documents.get(DATA_MODELS), self.log)
        repairs.repair_numeric_parameter_types(port_repositories, self.log)
        repairs.repair_create_parameter_names(
            port_repositories, self.documents.get(DATA_MODELS), self.log)
        # A create that describes a required field its parameters omit can
        # never succeed at the store; the description is the evidence.
        repairs.repair_create_missing_fields(
            self.documents[PERSISTENCE_PORTS], self.documents.get(DATA_MODELS),
            self.log)
        # A plain create still cannot insert a required field it does not take;
        # add those mechanically from the model. Mapping/entity-style creates
        # are skipped inside the repair.
        repairs.repair_required_create_fields(
            self.documents[PERSISTENCE_PORTS], self.documents.get(DATA_MODELS),
            self.log)
        ports = self.documents.get(PERSISTENCE_PORTS)
        if isinstance(ports, dict):
            repairs.repair_mapping_create_params(
                ports.get("repositories"), self.documents.get(DATA_MODELS),
                self.log)
        # Step H owns the same minimum as step E: a repository per listed entity
        # with a method for every required operation. A miss is logged, not
        # retried — the document is already unified with E's method sets, so a
        # retry would re-ask for methods E owns, and the probe reports the rest.
        still = _unmet_operations(
            self.documents.get(COMPONENTS), self.documents
        )
        if still:
            self.log.write(
                f"[!] step persistence still omits {len(still)} required operation(s) — "
                f"kept, the probe will report it"
            )


def persistence_required(components):
    """True when step D asked for persistence."""
    if not isinstance(components, dict):
        return False
    persistence = components.get("persistence")
    return isinstance(persistence, dict) and persistence.get("required") is True


def _settle_retry(step, first_body, first_misses, second_body, second_misses,
                  log, unit="item(s)", prefer_richer=False):
    """Keep the retry iff it strictly reduces the misses; ties keep the first.

    A coverage retry that returns a fragment (expenses' adapters came back as
    one action) must not replace a fuller document with the same miss count.
    An unusable retry always loses. The outcome is logged either way, naming
    both counts, so a degraded retry is visible rather than silent.

    `prefer_richer` protects adapter coverage: a retry that fixes one missed
    field by deleting nine actions is not an improvement. The first adapter
    set is kept; the remaining misses stay visible to the probe.
    """
    if second_body is None:
        log.write(f"[!] step {step} retry is unusable — kept first attempt")
        return first_body, first_misses
    if prefer_richer:
        first_size = len(first_body) if isinstance(first_body, (list, dict)) else 0
        second_size = len(second_body) if isinstance(second_body, (list, dict)) else 0
        if second_size < first_size:
            log.write(
                f"[!] step {step} retry has {second_size} item(s) versus "
                f"{first_size} in the first attempt — kept the fuller first "
                f"attempt; its {len(first_misses)} {unit} stay reported"
            )
            return first_body, first_misses
    if len(second_misses) < len(first_misses):
        log.write(f"[ok] step {step} retry healed "
                  f"{len(first_misses)}->{len(second_misses)} {unit}")
        return second_body, second_misses
    log.write(f"[!] step {step} still omits {len(first_misses)} {unit} "
              f"(retry: {len(second_misses)}) — kept first attempt; "
              f"the probe will report it")
    return first_body, first_misses


def _missing_commands(components, requirements):
    """The `missing_command` messages for a components body, or [].

    The checker's own rule, run against the requirements the step was given —
    so the retry asks for exactly what the probe would report.
    """
    if not isinstance(components, dict) or not requirements:
        return []
    report = Report("components")
    check_surface_coverage(components, requirements, report)
    return [
        finding.message for finding in report.warnings if finding.rule == "missing_command"
    ]


def _missing_flags(components, requirements):
    """The `missing_flag` warnings for a components body, or [].

    The checker's own rule: a verb the surface declares with none of the
    flags the requirements pass behind it. Optional (bracketed) flags report
    as notes and are not retried — the generator can omit an optional.
    """
    if not isinstance(components, dict) or not requirements:
        return []
    report = Report("components")
    check_flag_coverage(components, requirements, report)
    return [
        finding.message for finding in report.warnings if finding.rule == "missing_flag"
    ]


def _unmet_operations(components, documents):
    """The `unmet_crud_operation` messages for a components body, or [].

    The checker's own rule, scoped to the entity's own interface — so the retry
    asks for exactly what the probe would report.
    """
    if not isinstance(components, dict):
        return []
    report = Report("crud")
    check_crud_coverage(components, documents, report)
    return [
        finding.message
        for finding in report.warnings
        if finding.rule == "unmet_crud_operation"
    ]


def _missing_planned_services(capability_services, service_contracts):
    """Planned business services with no materialized contract entry."""
    planned = (capability_services.get("services")
               if isinstance(capability_services, dict) else None) or []
    names = [
        str(service.get("service_name"))
        for service in planned
        if isinstance(service, dict) and service.get("service_name")
    ]
    declared = {
        service.get("service_name")
        for service in service_contracts or ()
        if isinstance(service, dict) and service.get("service_name")
        and service.get("methods")
    }
    return [
        f"planned service {name} is missing from service_contracts"
        for name in names if name not in declared
    ]


def _unknown_model_fields(documents):
    """`adapter builds Entity with undeclared field` messages, or [].

    The generator's own predicate (`codegen.unknown_model_fields` — one
    definition): a field targeting an entity-typed parameter must name a
    declared field of that entity, or construction fails at runtime.
    """
    from kernel.codegen import unknown_model_fields

    if not isinstance(documents, dict):
        return []
    adapters = documents.get(INTERACTION_ADAPTERS)
    services = documents.get(SERVICE_CONTRACTS)
    models = documents.get(DATA_MODELS)
    found = unknown_model_fields(adapters or [], services or [], [], models or [])
    return [f"adapter '{action}' builds {entity} with undeclared '{field}'"
            for action, field, entity in found]


def _uncovered_cli_fields(documents):
    """`adapter requires a field no bound leaf flag supplies` messages, or [].

    The generator's own predicate, over CLI facades only: a GUI takes no
    flags by design. Step D owns surface-side misses (a flag the requirements
    name and no leaf declares); this fires the retry when the adapter side
    can move too — renaming the field to the flag, or decomposing a lone
    aggregate like a solitary `data`.
    """
    from kernel.codegen import action_targets, uncovered_required_fields

    if not isinstance(documents, dict):
        return []
    components = documents.get(COMPONENTS)
    facade = (components or {}).get("facade") if isinstance(components, dict) else {}
    if not isinstance(facade, dict) or facade.get("type") != "cli":
        return []
    invocation = facade.get("invocation")
    if not isinstance(invocation, dict):
        return []
    adapters = documents.get(INTERACTION_ADAPTERS) or []
    services = documents.get(SERVICE_CONTRACTS) or []
    models = documents.get(DATA_MODELS) or []
    entity_names = [m.get("name") for m in models
                    if isinstance(m, dict) and m.get("name")]
    targets = action_targets(adapters, services, [], entity_names)
    found = uncovered_required_fields(adapters, invocation, targets)
    return [f"adapter '{action}' requires '{field}' but no bound leaf flag supplies it"
            for action, field in found]


def _with_miss_note(requirements, messages, command_lines=()):
    """The requirements plus the previous attempt's misses, exactly as named.

    `command_lines` carries the requirements' own backtick-quoted command lines
    (CLI steps only): a summary like "the command 'member'" tells the model what
    is missing, but only the exact lines tell it the flags each verb takes —
    which is what the library retry needed and the summary alone did not give.
    """
    listed = "\n".join(f"- {message}" for message in messages)
    note = (
        f"{requirements}\n\nThe previous attempt was incomplete. "
        f"The following must be covered, exactly as named:\n{listed}\n"
    )
    lines = [line for line in command_lines if line]
    if lines:
        quoted = "\n".join(f"- `{line}`" for line in lines)
        note += f"\nThe exact command lines in the requirements are:\n{quoted}\n"
    return note


def _command_lines(requirements):
    """Every backtick-quoted span in the requirements, in order."""
    if not isinstance(requirements, str):
        return []
    return [span.strip() for span in re.findall(r"`([^`]*)`", requirements) if span.strip()]


def _entity_block(vocab):
    return prompts.entity_block(vocab) if vocab.entity_names else None


def _parse_document(text, key, log=None):
    """Parse a generated document, returning None when it is unusable.

    The parse is strict: the grammar guarantees bare JSON, so anything else is a
    real defect to report rather than to recover from. An experiment with the
    mask off (§9.31) is why no lenient path exists here — accepting a fence or
    trailing prose would be papering over a failure the grammar prevents.

    Diagnostics go through the run log (file always, terminal unless quiet),
    never straight to stderr: a raw print would bypass `--quiet` and appear
    beside the concise progress with no context.
    """
    def report(message):
        if log is not None:
            log.write(message)
        else:  # pragma: no cover - every live caller passes the run log
            print(message, file=sys.stderr)

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        report(f"[!] {key}: JSON error: {error}")
        return None
    if not isinstance(payload, dict) or key not in payload:
        report(f"[!] {key}: generated JSON has no '{key}' key")
        return None
    return payload[key]
