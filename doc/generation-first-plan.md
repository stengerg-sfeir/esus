# Generation-first plan: fewer LLM calls, same coverage

Status: paused, 2026-12-02. Extraction mechanization is now the active
priority; this plan resumes once extraction is green. See
[`extraction-mechanization-plan.md`](extraction-mechanization-plan.md).

Scope: the generation stage first. Extraction-stage changes are explicitly
deferred until generation is stable and measured.

## Why this plan

The audit branch was expected to be neutral on extraction. The A/B checks on
the same Metal server support that for the sampled prompts: `main` and the
audit branch produce the same documents on `prompt_17`, `prompt_34` and
`prompt_55`. The remaining differences against the CUDA reference are
backend-induced (CUDA vs Metal kernels and floating-point order), not an
extraction regression.

Generation is different. The reviewed Metal run generates 66/66 projects
without a pipeline failure, but it leaves three real `NotImplementedError`
stubs, and at least one of them is a **branch-side generation regression**:

- `prompt_50`, `EventRegistrationService.register_for_event`: the reviewed
  `method_contracts.json` record is equivalent to the CUDA reference record
  (same bindings, effects and preconditions; only the audit envelope stamps
  differ). The audit branch's stricter `_check_steps` now requires
  the contract binding to carry its read error (`binding.error`); the legacy
  reviewed contract does not. `compile_contract()` therefore returns
  `None`, generation falls back to the LLM, and the LLM body is refused
  because it does not write `event.capacity`. Adding the binding errors
  derived from the `event exists` / `user exists` preconditions makes the
  same contract compile again as `closed scalar contract`, exactly as the
  CUDA reference did.
- `prompt_52`, `BorrowingService.borrow_book`: the Metal error registry lacks
  the reference's `BookNotFoundException`/`MemberNotFoundException`; the LLM
  body calls an undefined `errors.BookNotFoundError`, so the generator keeps
  the stub. This is an extraction divergence and must stay visible.
- `prompt_19`,
  `TaskExceptionService.handle_database_transaction_failure`: pattern
  `NO_MATCH`; no mechanical reading exists. The stub is a documented gap and
  must stay visible.

The plan starts with generation because it is the cheapest place to remove
LLM calls without weakening extraction coverage: the architecture already
exists, the decisions are recorded, and the generator can be made more
mechanical from structured evidence.

## Goal

Reduce LLM calls and retry spend in generation while preserving or improving:

- coverage of arbitrary prompts (ambiguous, incomplete or contradictory
  requirements) — no replacement of LLM extraction by grep over the prompt or
  attention text;
- visible failure semantics: a method that cannot be generated safely stays a
  stub, and is reported;
- semantic parity with the current baseline, measured rather than assumed.

Primary objective: minimize generation LLM calls and retry/discarded tokens
without increasing real `NotImplementedError` stubs or acceptance failures.

## Non-goals

- Do not replace extraction or review with regex/grep over requirements,
  prompts, token attention, or raw prose. New derivation rules consume
  structured documents only: `data_models`, `components`, `service_contracts`,
  `persistence_ports`, `interaction_adapters`, `errors`, `invariants`,
  `pattern_matches`, `method_plans`, `method_contracts`.
- Do not hide or auto-fill a stub that failed a contract/API check.
- Do not change extraction-step prompts or grammars in this milestone.
- Do not tune the pipeline just to make Metal match CUDA. Cross-backend output
  equality is not a goal; semantic/acceptance parity is.
- Do not remove the fail-closed retry safety net. Retries stay conditional;
  the plan removes their avoidable cost and their avoidable collateral
  documents.

## Principles

1. **Measure first, change second.** G0 records what is kept and what is
   discarded before any behavior change.
2. **Structured evidence only.** Every new mechanical rule names the document
   field(s) that prove it. If the evidence is ambiguous, emit a review
   question or keep the stub.
3. **Smallest useful change.** Prefer a targeted repair or a single-method
   retry to a whole-document regeneration.
4. **Fail closed.** A mechanical path that cannot prove the contract returns
   no program; the caller then uses the existing review/repair path, not a
   guess.
5. **Keep changes reversible.** Each workstream lands with an A/B and a
   rollback criterion.
6. **Stubs are metrics, not failures.** A generation run fails on exit code,
   crash, missing output or compile error. Stubs are counted separately and
   must not increase silently.
7. **Review load is a budget.** When structured evidence does not settle an
   ambiguity, ask the model first; queue a human review only if the model
   cannot produce a safe answer. Do not move model ambiguity into the review
   queue by default.

## Baseline

Local diagnostic, 2026-12-02: reviewed Metal run, 66 prompts, Qwen3-4B Q4_K_M,
llama.cpp b12110, Metal, one slot, 16,384-token context. These figures are a
portability diagnostic, not a replacement for the checked-in CUDA reference
(`out/validation/runs/main-3green3-20261201T190552Z`).

| Measurement | Baseline |
|---|---:|
| Reviewed extraction | 66/66 generatable, 0 blockers, 0 open ties |
| Generation exit 0 | 66/66 |
| Generation failures | 0 |
| Generated Python files | 501 |
| Compileall | pass |
| Methods labelled stub | 68 |
| Bodies written by the LLM (provisional) | 63 |
| Real `raise NotImplementedError` | 3 (`prompt_19`, `prompt_50`, `prompt_52`) |
| Prompts with at least one stub | 25 |
| Degenerate `app.py` fallbacks | 4 (`prompt_01`, `prompt_02`, `prompt_cli_tool`, `prompt_hello_world`) |
| Generation wall time | 1,215 s (~20 min) |

Token decomposition from the extraction diagnostic, useful for the retry
workstreams (CUDA reference vs Metal diagnostic):

| Poste | Delta Metal vs CUDA |
|---|---:|
| Primary attempts, excluding retries and extra stages | −4,187 |
| Retry tokens | +3,060 |
| Extra `interaction_adapters` model calls | +16,879 |
| Total output-token delta | +15,752 |

19 `retrying once` messages on Metal (16 adapter coverage retries, 3
truncations) across 15 prompts; 51 prompts made no retry. The extra adapter
calls are first attempts, not retries: mechanical derivation declined on
ambiguous methods, so the model wrote the whole adapter document.

## Metrics to add (G0)

No behavior change. Add per-step and per-prompt counters:

- `llm_calls`, `llm_calls_kept`, `llm_calls_discarded`;
- `tokens_out_kept`, `tokens_out_retry`, `tokens_out_discarded`;
- `retry_calls`, `retry_reasons` (truncation, unusable JSON, missing
  command/flag/operation, adapter coverage);
- `extra_stage_calls` and their tokens;
- `stub_calls`, `stub_written_provisional`, `stub_refused`, `stub_reason`;
- generation `exit_code`, compile result, acceptance result.

The runner result already records every attempt. Add a `selected`/`kept` flag
when the pipeline chooses the first or the retry, and aggregate both totals.
The adapter `_settle_retry(prefer_richer=True)` path is the reference case:
the retry must be marked discarded when the fuller first attempt is kept.

Provisional targets, to be calibrated after the first measured baseline:

- generation failures: 0/66;
- real `NotImplementedError`: ≤ 3, ideally 0 without masking;
- LLM body calls: at least 25% below baseline;
- extra adapter LLM calls: at least 50% below baseline;
- retry calls: at least 30% below baseline;
- discarded tokens: measured and trending down;
- acceptance: not worse than the reference run.

## Workstreams

### G0 — Instrumentation and frozen baseline

Deliverables:

- `selected`/`kept` on runner results; kept/discarded aggregation in
  `metrics.json` and `summary.csv`;
- per-reason retry counts and per-method body-call accounting;
- a frozen copy of the reviewed generation tree and its acceptance report for
  later semantic comparison.

Tests:

- a retry rejected by `_settle_retry` is marked discarded;
- a tie keeps the first attempt and marks the retry discarded;
- a truncation retry kept as the final body is marked kept;
- the aggregate kept + discarded equals the existing total.

Exit: instrumentation lands without changing generated code, stubs or
acceptance. Baseline is recorded.

### G1 — Contract-compiler parity for mechanical bodies

This is the first behavior fix because it removes an LLM call and a stub that
the audit branch introduced.

Root cause found on `prompt_50`: the strict existence check compares the
precondition error with `binding.error`, but legacy reviewed contracts carry
the error only in the precondition and in the repository method's `raises`.
The contract is otherwise identical to the reference.

Options, in order:

1. **Migrate the reviewed contract writer.** When finalizing a contract,
   populate `binding.error` from the binding's single declared not-found
   raise (or from the matching `exists` precondition). This is structured
   evidence; no prompt grep.
2. **Derive in the compiler when unambiguous.** If `binding.error` is absent
   and the read method declares exactly one not-found error that also matches
   the precondition, use it; if zero or several candidates, keep the current
   fail-closed refusal.

Add a regression test with the exact `prompt_50` shape: legacy binding without
`error` + matching precondition + `read_one` raise → `closed scalar contract`;
a divergent error still refuses.

Add a generation A/B on the **reference extraction documents**: run the
current generator on a copy of `out/validation/runs/main-3green3-...` with no
model, so only mechanical/closed-contract bodies are compared, and compare
body provenance with the checked-in generated code. This isolates branch-side
mechanical-generation regressions from backend divergence and from LLM body
sampling. `prompt_50` must become mechanical and lose its LLM call/stub.

The reference run's reviewed sidecars predate the audit envelope. Migrate a
**copy** by stamping them with the current requirements/architecture
provenance and by adding the binding errors described above; keep the loader
fail-closed. This migration is a data operation, not a prompt/attention rule.
Without it, the branch would drop the legacy sidecars and the A/B would
measure the migration gap instead of the compiler behavior.

Exit: `prompt_50` mechanical, no LLM body, no stub; no other reference body
changes provenance.

### G2 — Adaptive first-attempt budget

Current behavior: a step starts with `MAX_NEW_TOKENS = 3,584`; a truncated
document is retried with the whole remaining context (for example 15,155
tokens). The first attempt is still counted even when the retry is kept or
discarded.

Plan:

- estimate the initial budget from structured size signals only:
  number of adapters/commands/options, methods/parameters, models/fields,
  invariants/pattern matches, previous step output size for the same prompt,
  and remaining context;
- clamp to `min(estimate, available_context)` so the prompt is never
  over-committed;
- keep the retry path unchanged as a safety net;
- record the budget and truncation reason in the result.

This may change which document is kept for truncated steps (the first
attempt can now be complete instead of the 0.35 retry), so it is a behavior
change on both backends and requires a fresh A/B. No prompt/attention text is
read.

Body asks need their own guard, because a method body is a few hundred tokens,
not a document:

- use a dedicated `BODY_MAX_NEW_TOKENS` (1,024) for body asks and never retry
  a truncated body with the whole remaining context; a truncated body keeps
  its visible stub;
- send `repeat_penalty=1.1` and `repeat_last_n=256` on chat body calls. This
  targets the single-token phenomenon seen on `prompt_59`; it is a mitigation,
  not a proof, and must be A/B-tested because it can change valid bodies;
- record the body budget, truncation and discarded tokens per method.

Evidence: `prompt_59`'s `ReportService.generate_order_status_report` emitted
9,317 repetitions of `8` and was kept as a stub. The reconstructed prompt
returns a valid body at 256 and 1,024 tokens with and without
`repeat_penalty=1.1`; the exact failing prompt is not reproducible from the
post-run module, so the guard must combine cap, penalty and detection rather
than rely on any one of them.

Tests: a synthetic large document gets a budget above 3,584; a small document
keeps the default; a context-bound estimate never exceeds the available
window; truncation retry still works when the estimate is wrong; a body ask
uses 1,024 and is not retried with the full context.

Exit: truncation retries and discarded tokens fall; no new stubs; acceptance
not worse.

### G3 — Targeted retries and targeted repairs

Current whole-document retries are the expensive part:

- adapter coverage: regenerate every adapter for one unreachable field; the
  retry often returns a fragment (for example 1 item vs 39) and is discarded;
- components: regenerate the whole surface for a missing command/flag;
- contracts: regenerate every service for one missing operation;
- truncation: regenerate the whole document.

Plan:

- when the defect is local and the checker names it, apply a deterministic
  repair or retry only the affected unit;
- keep a whole-document retry only for structural defects (unusable JSON,
  missing document, no local evidence);
- preserve `_settle_retry` and its `prefer_richer` guard; log kept/discarded;
- if a local repair cannot be proven, ask the model with a targeted ask; if
  the model cannot produce a safe answer, queue the review. A review question
  is the fallback, not the default.

Degenerate answers also need a guard, because a loop can consume the whole
budget without producing code:

- detect a repeated single character, token or line in the body answer
  (post-hoc first);
- mark the method `kept` with a `degenerate repetition` reason, never splice
  the answer, and count its tokens as discarded;
- do not retry a degenerate answer with a larger budget;
- streamed early abort is the next layer: `ServerModel` currently sends
  `stream: false`, so it only sees the full JSON. Enabling SSE and aborting
  after the detector fires is a follow-up, not a prerequisite for correctness.

Tests: one unreachable adapter field with a fragment retry keeps the first and
records a discarded retry; a targeted repair adds the field without a second
model call; an irreducible ambiguity goes to review, not to the model; a
`888…` body is kept as a stub, not spliced; a valid body is not flagged.

Exit: retry calls and discarded tokens fall; the kept document still passes
the probe; no new stubs; no degenerate answer reaches generated code.

### G4 — Mechanical adapter derivation from structured evidence

Current behavior: when the surface-to-method mapping is ambiguous, the
mechanical derivation declines and asks the model for the whole adapter
document. This is the largest single cost in the diagnostic (+16,879 tokens,
12 calls).

Structured evidence to use:

- `components.facade.invocation` commands/subcommands/options;
- `service_contracts` and `persistence_ports` methods, parameters, return
  types, CRUD classification;
- `data_models` fields, keys and foreign keys;
- `pattern_matches` and `method_plans` as already-proven method facts;
- `method_contracts` bindings/effects, when present.

Deterministic resolution order, for example:

1. exact verb/name match in the same entity/service;
2. CRUD role + return shape + parameter compatibility;
3. route/subcommand context and option names;
4. exact entity ownership;
5. if several candidates remain equally supported, ask the model for the
   remaining mapping; queue the candidates for review only if the model fails.

Do not read the requirements text, prompt, attention or prose with regex.
If a command has no method match, keep the existing review/repair path; do not
invent a method.

Tests: the observed ambiguity classes — `read_all` vs `read_one`, several
`create` methods, `search`/`export`/`import` without a matching verb, a flag
that maps to no parameter. Each must either resolve from structured evidence
or become a review question.

Exit: extra adapter model calls fall substantially; acceptance and the review
queue remain honest; no prompt-specific sidecars.

### G5 — Semantic comparison and the 0-failed retest

Define **failed** as: generator exit code non-zero, missing `generated/`,
compile failure, or acceptance worker failure. Stubs are reported separately;
they are not hidden and not counted as a generation failure.

Comparison layers, in order:

1. **Same-docs A/B**: `main` vs the changed branch on identical reviewed
   documents, same backend. This isolates branch-side generation changes
   (G1 is the first case).
2. **Pre/post change**: same backend and docs before/after a workstream, with
   the G0 baseline.
3. **Cross-backend**: CUDA reference vs Metal, each on its own extraction.
   This is a portability metric, not a regression gate; exact document equality
   is impossible.

Build a `compare_generated_runs.py` (or extend the existing comparison tool)
that classifies, per project and per method:

- `exact`;
- `formatting/prose-only`;
- `structure` (files, classes, public signatures, CLI surface);
- `body` (mechanical vs LLM vs stub, body text/provenance);
- `behavior` (acceptance/oracle results);
- `missing`.

Ignore formatting, comments, docstring prose and list order. Report the
counts and the first diverging unit. For acceptance, run
`scripts/run_bench_acceptance.py`; it already regenerates CLI scenarios from
the emitted surface and preserves the semantic fixtures. Generate or adjust
fixtures only when the surface genuinely changed, and record why.

Exit criteria for the generation milestone:

- 66/66 generation runs exit 0; no compile failures;
- real `NotImplementedError` not above baseline (target 0 without masking);
- LLM body calls, extra adapter calls and retry calls measurably lower;
- kept/discarded tokens reported;
- acceptance not worse than the reference, with failures explained;
- semantic diffs classified — no unexplained structure/body/behavior change;
- `prompt_50` mechanical; `prompt_19` and `prompt_52` still visible as stubs
  until extraction/review decides them.

## Change-control rules

- Each workstream is a separate commit with its tests and its A/B report.
- A behavior change that is not supported by structured evidence is rejected.
- Any extraction change (models, contracts, adapters, patterns) requires a
  fresh review and re-baseline; it is out of scope here.
- CUDA/Metal differences are measured, not "fixed" by prompt-specific rules.
- Keep the fail-closed checks; migrate the data format instead of weakening
  the check when the data is incomplete.

## Risks and mitigations

- **Overfitting to the 66 prompts.** Add synthetic fixtures and a holdout for
  adapter and budget rules; never key on a prompt name.
- **Mechanical rules that guess.** Require a named evidence field and a
  fail-closed fallback; tests cover the refusal path.
- **Budget changes alter truncated outputs.** Treat as a behavior change,
  re-run the A/B, and keep the old budget path behind the same retry.
- **Targeted retries hide a defect.** The probe and acceptance still run; a
  repair that cannot be proven becomes a review question.
- **Generation changes surface/CLI.** Re-run acceptance and compare the
  emitted CLI; semantic fixtures are regenerated only from the current
  surface.
- **CUDA regression.** Same-docs A/B on the reference run catches branch-side
  generation changes; cross-backend differences are reported, not used as a
  parity gate.

## Related documents

- [Open points](open-points.md)
- [How the agent works](how-the-agent-works.md)
- [Checks, coverage, and gaps](checks-coverage-and-gaps.md)
- [Extraction retry policy](extraction-retry-policy.md)
- [Validation (archived)](archive/validation.md)
