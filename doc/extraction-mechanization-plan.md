# Extraction mechanization plan: fewer model decisions, same coverage

Status: active, 2026-12-02. This phase takes priority; the
[generation-first plan](generation-first-plan.md) is paused until extraction is
green.

## Why this phase

The reviewed Metal tree is generatable for all 66 prompts, but raw extraction
still diverges from the CUDA reference and leaves avoidable model decisions.
Two concrete cases:

- `prompt_19` created `TaskExceptionService.handle_database_transaction_failure`,
  a service method with pattern `NO_MATCH`, no entity, no repository and no
  command. The reference does not have that service. The method cannot be
  generated mechanically, so it became a stub.
- `prompt_52` created `BorrowingService.borrow_book` as an LLM body, while the
  reference has a mechanical `BookRepository.borrow_book` state update. The
  Metal error registry lacks `BookNotFoundException`/`MemberNotFoundException`;
  the model body invented `BookNotFoundError`, was refused, and the method
  stayed a stub.

Both are extraction-side opportunities: a structured rule can decide more,
and the model can resolve the remaining ambiguity before a human is asked.

## Goal

Make extraction green for the 66-prompt set while reducing model work and
**without increasing the human-review load**:

- all 66 prompts generatable after the normal review pass;
- no new blockers or open ties when a structured rule can decide the fact;
- no new review item unless the model has first been asked and failed;
- statuses and documents semantically stable against the reference;
- generation can resume from a stable extraction surface.

## Non-goals

- No grep over the prompt, requirements prose, attention or raw text. New rules
  consume extracted documents only: `data_models`, `components`,
  `service_contracts`, `persistence_ports`, `interaction_adapters`, `errors`,
  `invariants`, `pattern_matches`, `method_plans`, `method_contracts`.
- No silent drop of a method, error or requirement. If the evidence is
  insufficient, the model is asked; if the model also cannot decide, the item
  is queued for review.
- No generation-plan work in this phase, except keeping the existing guard
  tests green.
- No prompt-specific sidecar or fixture.

## Principles

1. **Review load is a budget.** A new review question is the last resort. The
   order is: structured evidence → targeted model ask → human review.
2. **Ask for the missing fact, not the whole document.** A targeted ask names
   the method, missing error, target or state transition. It does not
   regenerate an architecture document.
3. **Prefer mechanical derivation when the documents prove it.** A rule must
   name the field(s) it reads; no inference from prose.
4. **Keep uncertainty visible.** A model answer that cannot be validated keeps
   the item open; it never becomes a silent guess.
5. **Measure before changing.** E0 freezes the current extraction surface and
   the review queue.
6. **A/B every rule.** Same-documents comparison isolates extraction changes
   from CUDA/Metal divergence; full-run status and semantic diffs are reported.

## Baseline

- Reviewed Metal tree: 66/66 prompts generatable after the review pass, 0
  blockers, 0 open ties.
- Raw extraction still differs from `out/validation/runs/main-3green3-...`;
  the known cases are `prompt_19` (orphan `NO_MATCH` method) and `prompt_52`
  (service state action + missing not-found errors).
- The generation plan is paused; no generation result from the interrupted
  66-prompt run is used as a baseline.

## Workstreams

### E0 — Inventory and frozen baseline

No behavior change. Over the reviewed tree and the reference:

- count extraction LLM calls per step and per prompt;
- list every `NO_MATCH` / `NO_PATTERN_IN_DOMAIN` method and whether it has an
  entity, repository, command or adapter target;
- list service methods that take entity keys but whose registry has no matching
  not-found error;
- list review-queue items and classify each as structured, model-answerable or
  genuinely human;
- snapshot the reviewed run and its probe/review queue.

Exit: an inventory report; no code behavior changed.

### E1 — Orphan method triage (`prompt_19`)

A service method with no entity, repository target, command/adapter and no
matching pattern cannot be implemented. Today it becomes a stub.

Plan:

- detect the orphan from structured facts only;
- ask the model a targeted question: what target/behavior does this method
  have? If it names a valid target, record it in a review sidecar (a method
  contract or method plan);
- if the model cannot name a safe target, queue the method for review;
- never silently drop it and never let it become an LLM body stub.

Tests: an orphan `NO_MATCH` method is detected; a model answer with a valid
repository target becomes a plan; a model refusal keeps it in the review queue.

### E1b — Service-set over-generation (`prompt_19`)

`prompt_19` spends **8,124 output tokens**: 6,487 of them (80%) are the
`service_contracts` step, split into a 3,584-token truncated attempt and a
2,903-token retry. The model emits **9 services** where the reference has
**2** (`TaskRepository`, `TaskService`). Seven services
(`TaskConfigurationService`, `TaskErrorService`, `TaskExceptionService`,
`TaskStateTransitionService`, `TaskStatusService`,
`TaskValidationGuardService`, `TaskValidationService`) have no adapter and no
command; three of their methods are pattern gaps. The token cost is not a
missing error or body rule: it is the service set itself.

Plan:

- derive the allowed service skeleton from structured evidence:
  `data_models` (entity services), `persistence_ports` (repositories),
  `components.facade.invocation` (commands) and existing adapters;
- keep a custom service only when a command/adapter targets it or a structured
  intention names its role; otherwise ask the model for a service plan before
  generating the contracts, and review only if the model cannot justify it;
- prune unreachable services/methods after adapters and surface are complete
  (E1) so downstream steps do not pay for them;
- consider splitting the contracts step by service/entity, and keep a targeted
  retry for a truncated service document;
- measure the service count and tokens against the reference on every prompt.

Tests: the `prompt_19` shape produces only the entity/repository services plus
adapter-targeted custom services; a custom report service with a command is
kept; an unreachable `TaskValidationService` is asked about or removed; a
truncated contracts document retries only the affected service group.

Exit: service-contract tokens and retries fall, no orphan service becomes a
generation stub, and the review queue does not grow.

### E1c — First-budget experiment (parked, negative result)

Raising the first budget for `service_contracts` and `interaction_adapters` to
8,192 was tested on `prompt_19`, `prompt_47` and `prompt_59`:

- `prompt_47`: 12,331 → 8,745 tokens, still successful (good);
- `prompt_59`: 14,746 → 11,152 tokens, but review grows from 1 to 3 unanswered
  contracts;
- `prompt_19`: 8,124 → 6,362 tokens, but the service set grows from 9 to 17
  services and the prompt becomes review with 2 unanswered contracts.

The 3,584 ceiling plus the 0.35 retry is not only a cost guard: the retry can
produce a better document than the temperature-0 first attempt. On
`prompt_19`, the old final document came from the retry: the first
temperature-0 attempt was truncated at 3,584, the 0.35 retry produced 2,903
tokens and 9 services. The 8,192 run kept the temperature-0 sample: 3,652
tokens and **17 services**. The larger budget did not invent the extra
services; it let the greedy trajectory finish. The retry is a **fresh sample**
at 0.35, not a continuation, and it acted as a diversity escape from the
one-service-per-role trajectory (`TaskValidationService`, `TaskErrorService`,
`TaskExportService`, `TaskImportService`, ...). The 17-service document then
changed the downstream path: adapter derivation fell back to the model
(975+98 tokens), prompt tokens grew from 3,868 to 5,307, and two method
contracts became blockers. Total tokens moved from 11,992 to 11,669 (−2.7 %)
and time from 239 s to 194 s — not worth the review increase.

This is a **selection effect**, not evidence that 0.35 is a better default.
The old pipeline selected the retry only because the first attempt was
truncated; a global 0.35 would change every document and lose the
deterministic temperature-0 baseline. If diversity is useful, it should be a
**targeted retry triggered by a structural pathology** (for example an
over-large or duplicate service set), with feedback/constraints — not a
blanket temperature change. A first-attempt 0.35 would also need a different
retry temperature or seed: with the same seed, the “retry” could reproduce the
same sample instead of providing a diversity escape.

Keep the global 3,584 first ceiling for now. The optional
`_generate(first_budget=...)` parameter remains for experiments; revisit a
**per-step** budget only after E1b constrains the service set.

### E2 — Mechanical state transitions (`prompt_52`)

A borrow/return/confirm-style action can be a repository state update plus a
service delegation, as the CUDA reference shows. Today Metal sometimes emits a
service body and asks the model.

Plan:

- derive the state field and value from the method verb, the entity fields and
  the existing `pattern_matches` / `method_plans`;
- prefer a mechanical repository update plus delegation when the target and
  field are unique;
- if several targets remain, ask the model for the target; if it fails, queue
  the bridge for review;
- keep the generated plan visible and testable.

Tests: a unique borrow/return transition is emitted mechanically; an ambiguous
transition asks the model; a refusal leaves a review question.

### E3 — Error registry completion (`prompt_52`)

A service method taking `book_id`/`member_id` and reading the entity usually
needs `BookNotFoundError`/`MemberNotFoundError`. The reference registry has
equivalent names; Metal sometimes omits them.

Plan:

- derive candidate not-found errors from entity-key parameters and repository
  read bindings, using the registry's existing suffix style (`Error` vs
  `Exception`) and the entity name;
- add the error to the registry and to the method's `raises` only when the
  structured evidence is unique;
- if naming or ownership is ambiguous, ask the model; if it fails, queue the
  review;
- reuse `repair_reader_not_found_raises` where it already applies, and extend
  it to the observed service/state-action shapes.

Tests: a unique key read adds the error; an existing error is reused, not
duplicated; an ambiguous name asks the model; a refusal leaves the review item.

### E4 — More mechanical plans and classifications

After E1–E3, extend the mechanical surface only where the documents prove it:

- standard CRUD and repository wrappers (already partly done);
- aggregates/reports whose target, date field and function are unique;
- guards whose precondition and state field are explicit in the contract;
- adapters/surface cases already covered by `adapters_mechanical` and
  `surface_completion`.

For each candidate:

- derive from structured evidence;
- if ambiguous, ask the model with the candidate set;
- if the model fails, queue review;
- never read requirements prose with regex.

### E5 — Full extraction run and green gate

- Run the 66 prompts on the reviewed tree with the new rules.
- Measure: LLM calls, blockers, open ties, review-queue size, status changes,
  semantic diffs vs the reference and vs the pre-change tree.
- Require: 66/66 generatable, no new review items, no unexplained structural
  change, and no regression in the known prompt_19/prompt_52 cases (each is
  either mechanically resolved or explicitly reviewed, not silently stubbed).
- Only then resume the generation plan.

## Metrics

| Metric | Why |
|---|---|
| Extraction LLM calls per step/prompt | the primary cost |
| Pattern gap / orphan count | the E1/E4 target |
| Missing not-found errors | the E3 target |
| Review-queue size and new items | the review-load rule |
| Blockers / open ties | readiness |
| Status changes vs reference | stability |
| Semantic document diffs | behavior change |
| Generation stubs (after resumption) | downstream effect |

## Tests and A/B

- Unit tests for every new rule, including the refusal path.
- Same-documents A/B: current branch vs previous commit on the reviewed tree.
- Reference A/B: compare statuses and structure with `main-3green3`; exact
  equality is not required, but every structural difference must be explained.
- Run the full 66 only after the targeted prompts and unit tests pass.
- No prompt-specific sidecars.

## Exit criteria

1. E0 inventory is recorded.
2. E1–E3 have tests and resolve or explicitly review their cases.
3. The 66-prompt extraction tree is 66/66 generatable.
4. The review queue has not grown; every new item has a model-failure reason.
5. Status and semantic diffs are explained.
6. The generation plan can resume against the frozen extraction surface.

## Related documents

- [Generation-first plan](generation-first-plan.md) (paused)
- [Open points](open-points.md)
- [How the agent works](how-the-agent-works.md)
- [Checks, coverage, and gaps](checks-coverage-and-gaps.md)
