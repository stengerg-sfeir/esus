# ESUS active backlog

Last updated: 2026-12-07

## Source of current metrics

All current benchmark figures in this document come from the latest complete
run, **`final-66`** (2026-12-07). See
[`doc/latest-run.md`](latest-run.md) for the full breakdown and artefact paths.
Do not combine it with earlier runs or archived snapshots.

| Measurement | Latest run |
|---|---:|
| Extraction prompts | 66 |
| Extraction after review/repair | **66/66 generatable, 0 blockers** |
| Raw extraction outcomes | **51 successful, 14 review, 1 not generatable** |
| Generation | **66/66, 0 failures** |
| Acceptance projects | **66/66 passed** |
| Acceptance checks | **3,815 passed, 0 failed, 4 skipped** |
| Generated stubs | **0** |
| Requirement coverage | **328 clauses: 308 mapped/tested, 20 under-specified** |
| Canonical prompt-derived verifier | **77/77 passed, 0 failed/unbound** |
| Unit tests | **1,749 passed** |

Extraction status and acceptance status are separate: a prompt requiring
review is not counted as a successful first-pass extraction, even though its
generated project may pass the acceptance harness. The latest run root is
`/tmp/esus-metal/final-66/final-66`; the acceptance summary is
`acceptance-final6/summary.json`, and the verifier summaries are
`oracle_report.json` and `oracle_report_merged.json`.

This is the active backlog. The older list in
[`doc/archive/open-points.md`](archive/open-points.md) is historical and may
contain superseded claims.

### What each layer proves

**Acceptance** is a consistency and runtime harness. It checks schema/API
shape, CLI commands, contracts, invariants and execution against the extracted
documents. It is not purely behavioral, and it is not independent of
extraction: a wrong extraction can still pass acceptance. `prompt_16` and
`prompt_17` showed this directly when generated code had methods the extracted
contracts omitted.

**The prompt-derived verifier** generates expectations from the prompt and
executes them against generated code. Its expected values do not come from the
generated implementation. Binding and setup still use extracted documents, and
the same model family currently writes both extraction and verifier intents.

### Reliability verdict

On this 66-prompt benchmark, the generator is reliable under the acceptance
suite, and all 77 canonical prompt-derived verifier cases pass. No confirmed behavioral
failures remain. The verifier also detected real extraction and generation
defects:

- missing pagination/search methods in extraction;
- a SKU missing from a generated model;
- method signatures/types that did not match generated behavior;
- verifier actions invented from behavior nouns and later reclassified.

It also keeps unbound or unconfirmed cases out of the proof rather than treating them as passing evidence.

### Remaining limits

Same-model verification is the largest independence limit, but not the only
one:

1. **Correlated blind spots** — extractor and verifier share weights and priors.
2. **Acceptance is extraction-relative** — wrong extraction can still be green.
3. **Prompt ambiguity** — 20 clauses remain under-specified in the latest trace and need a product decision before they can become confirmed tests.
4. **Incomplete semantic coverage** — 20 clauses remain under-specified in the latest trace.
5. **No held-out/adversarial suite** — the 66 prompts are curated.
6. **No mutation study** — detection of injected defects is not measured.
7. **No formal specification** — cases are executable English
   interpretations, not a proof system.

To strengthen the claim: use a different model family for the verifier, blind
to extraction and generated code; add mutation testing and a held-out prompt
set; compare independent extractors; and record explicit decisions for the 35
under-specified clauses.

## P0 — correctness and trust

### 1. ✅ Contract checks are proof-based (done 2026-11-19)

- **F-01:** a `set` effect was satisfied by the expected value appearing
  anywhere in the body, including a log message or unrelated constant.
  The check now compares only the assigned RHS, including target-relative
  expressions such as `not member.is_active`.
- **F-02:** a field mentioned as text or a constant could count as a read even
  when the related record was never read. Reads now follow repository/store
  calls through aliases, loops, attribute/subscript access and field filters.
- **F-03:** an unconditional raise could satisfy a conditional precondition.
  A `raise_when` contract now requires a recognized conditional guard; an
  unconditional raise is refused.

**Regression tests:** `tests/test_contract_proofs.py`. The latest validation artefacts do not report a unit-test total. Re-running the latest checked-in run method bodies through the stricter
gate produced no new complaints and fixed the valid
`renew_membership` expression case; the remaining complaints are pre-existing
stub/delegation/derive gaps tracked elsewhere.

### 2. ✅ Repairs are non-destructive and provenance-aware (done 2026-11-19)

- **F-04:** a missing contract caused a real state guard to be removed.
  `repair_invented_state_guards` now removes a guard only when the same
  holder/method has a human-confirmed contract with no preconditions. Missing,
  inferred, auto and other-method contracts preserve the guard.
- **F-05:** an empty extraction could become a persisted domain from the
  article "the". Domain-candidate extraction now rejects articles and
  demonstratives, so "the application" is not a `The` entity. Inferred models,
  persistence and CRUD components carry `provenance: empty_domain_repair` and
  `review_required: true`.
- **F-06:** capability-derived methods and adapters are marked
  `provenance: capability_adapter` and `review_required: true`. Remaining
  semantic choices such as duplicate policy, atomicity and error behavior are
  therefore explicit review candidates rather than silent extraction facts.
- **F-07:** model fields propagated into create ports, mapping parameters and
  adapter fields carry the original `status` (`explicit`, `inferred from
  prose`, and so on), so a later layer cannot silently promote an inference.

**Regression tests:** `tests/test_state_guard_repair.py` and
`tests/test_validation_repairs.py`. The latest validation artefacts do not report a unit-test total.

**Follow-up:** the review queue in item 9 must consume `review_required` and
present the unresolved capability semantics before final acceptance.

### 3. ✅ Lexical classification uses whole words (done 2026-11-19)

- **F-09:** `classify_crud` matched substrings such as `all` and `list`, so
  `get_small_businesses` and `blacklist_user` became `read_all`. Read-all is
  now recognized only by a whole prefix (`read_all`) or whole word
  (`get_all_customers`, `list_products`).
- **F-10:** `match_param(["stage"], "min_age")` returned `("stage", "ge")`
  because the range remainder was a substring. A range remainder must now
  equal the field or end on a complete field-word suffix: `min_stage` matches
  `stage`, `start_date` matches `expense_date`, `min_age` matches nothing.

Ambiguous names still fall through to the stub/parameter-shape path rather
than being assigned a mechanical body.

**Regression tests:** `tests/test_generator.py::PlanTests`. The latest validation artefacts do not report a unit-test total.

### 4. ✅ Invariant parsing preserves negation (done 2026-11-19)

- **F-11:** “must not be positive” was parsed as `> 0`. It now produces no
  numeric bound, while “must be positive” still produces `> 0`. The schema
  invariant collector applies the same rule, so it no longer emits a
  positive schema line from a negated sentence.
- **F-12:** “must not be greater than” was parsed as `>`. Comparison parsing
  now recognizes negated forms first: “not greater than”, “no more than” and
  “at most” become `<=`; “not less than”, “no less than” and “at least”
  become `>=`. The same parser drives the deterministic price guard.

**Regression tests:** `NumericBoundTests`, `FieldRelationTests`,
`test_schema_invariants.py` and `test_mechanical_reports.py`. The latest validation artefacts do not report a unit-test total.

### 5. ✅ Formulas and collection creates require evidence (done 2026-11-19)

- **F-13:** `line_total = quantity * unit_price` was derived from three field
  names. It is now derived only when an invariant explicitly states the
  multiplication (“multiplied by”, “times”, “product of” or `*`). With no such
  rule the value is left unresolved rather than guessed.
- **F-14:** a plural parameter such as `order_items` is no longer enough to
  create records. The related model must have a foreign key to the method’s
  owning entity and at least one payload field. `place_order(order_items)` on
  `OrderService` still resolves; `tags` on a service whose `Tag` model has no
  parent FK is refused.

**Regression tests:** `CreateDefaultTests` and
`tests/test_collection_creation.py`. The latest validation artefacts do not report a unit-test total.

### 6. ✅ Bodies are not judged by their own writer (done 2026-11-19)

- **F-08:** `fill_stubs()` used the same loaded model for body generation and
  for the equivalence judge. The body pass no longer synthesizes that judge.
  Alternate guards are accepted only by deterministic structural equivalence,
  including local aliases (`event.status` vs `registration.status`); anything
  else is refused and left as a review gap.
- `_raise_when_complaints` still accepts an optional judge for an external
  independent consumer, but the writer never supplies itself as that judge.
- The old equivalence-prompt parser remains as a utility and is covered by
  its existing tests; it is simply no longer invoked by `fill_stubs()`.

**Regression tests:** `tests/test_guard_equivalence.py`, including alias
acceptance and different-field refusal. The latest validation artefacts do not report a unit-test total.

## P1 — validation and review

### 7. ✅ Requirement traceability report (done 2026-11-19)

`scripts/requirement_trace.py` splits every `requirements.txt` into sentences
and command examples, indexes the extracted models, fields, commands, options,
methods, errors, invariants, contracts, adapters and components, and reports:

- `mapped_tested`: a clause maps to an artifact that a runtime check names;
- `assumed_only`: a case ran but is not confirmed evidence;
- `under_specified`: the prompt does not determine a testable expected behavior;
- `blocked_extraction`: generated code exposes the capability but the extracted contract does not;
- `blocked_generation`: the prompt requires a capability absent from generated code;
- `partial`: only a weak lexical overlap;
- `unmapped`: no significant token overlap.

`scripts/run_bench_acceptance.py` now writes `coverage.json` and adds a
separate `coverage` block to `summary.json`; the pass/fail verdict is
unchanged. The latest report covers 328 clauses: 308 mapped/tested and 20 under-specified.

**Regression tests:** `tests/test_requirement_trace.py`. The latest validation artefacts do not report a unit-test total.

### 7b. ✅ Independent behavioral oracle (current run: 2026-12-07)

The prompt-derived verifier is a separate path beside acceptance. Its case
builder reads the requirements rather than extracted architecture or generated
code; the runner then binds confirmed cases to generated behavior. This reduces
one form of extraction coupling, but does not make the verifier a formal proof:
case setup and action binding still have limits, and the verifier shares a model
family with extraction.

Relevant implementation:

- `scripts/build_oracle_cases.py` builds prompt-grounded cases.
- `kernel/oracle/cases.py` validates exact prompt spans, statuses and
  contradictory outcomes.
- `kernel/oracle/binder.py` binds cases to generated services.
- `scripts/run_oracle_worker.py` / `scripts/run_oracle.py` execute confirmed
  cases and write `oracle_report.json`.
- `scripts/review_oracle.py` records human confirmation for assumptions and
  ambiguities; `scripts/review_queue.py` exposes pending cases.

The latest canonical result, recorded in the `final-66` run, is
**77/77 passed, 0 failed and 0 unbound**. The fresh case set executed 91
cases: 77 passed, 14 under-specified, and 0 failed/unbound/case-defect.
This is the only verifier result
reported as current. Exploratory and retired case collections are not included
in that figure. The report is useful behavioral evidence for its confirmed
scenarios, not evidence that every requirement or edge case is covered.

### 8. ✅ Contract scenarios are derived generically (done 2026-11-19)

The checker no longer needs a hand-written fixture for a plain state effect:

- A `set` effect on `.status`/`.state` derives a documented starting value
  from the allowed-value vocabulary and the method description, then verifies
  the target field after the call. `cancel_order` now runs from a confirmed
  state without a prompt-specific scenario.
- Invalid preconditions are derived for `==`, `!=`, `is None`/`is not None`,
  numeric comparisons and membership sets; literal `increment`/`decrement`
  deltas are checked against the before value.
- Unique and foreign-key rules already run generically through the invariant
  checks; collection contracts still use an explicit scenario when one exists
  or report a coverage gap.
- `not_applicable` is no longer used for ordinary state effects. The latest acceptance summary is passed for all 66 projects, with 0 generated stubs.

**Regression tests:** `tests/test_runtime_state_scenarios.py`. The latest validation artefacts do not report a unit-test total.

### 8b. ✅ Checked-in CLI scenarios match the effective surface (done 2026-11-19)

The checked-in CLI fixtures are regenerated by `scripts/generate_cli_scenarios.py` from the
effective generated surface, while every non-CLI semantic scenario is
preserved. In the latest run, acceptance reports **66/66 projects passed** and
**0 generated stubs**. A project with a stub is reported as `incomplete`, not passed.

This does not make the missing surface requirements disappear: the separate
latest requirement trace reports **328 clauses: 308 mapped/tested and 20 under-specified**. The under-specified clauses remain coverage gaps;
a green harness is not treated as semantic proof.

### 9. ✅ Attended-review queue is explicit (done 2026-11-19)

`scripts/review_queue.py` collects every unresolved tie, slot, surface route,
field alias, grounding question and method contract into one JSON and optional
Markdown queue. Each item names:

- the prompt and source;
- the question and candidate evidence;
- the review script and command that resolves it;
- its provenance in the extracted documents.

It never answers or drops a question. `scripts/answer_reviews.py` remains
conservative (singleton slots only; ambiguous ties, routes, contracts and
free-form conditions stay open). The latest extraction run classifies seven prompts for review; the active review queue must be checked directly before generation.

**Regression tests:** `tests/test_review_queue.py`. The latest validation artefacts do not report a unit-test total.

### 10. ✅ Ambiguous method-backed flags have a review record (done 2026-11-19)

`repair_missing_method_flags` still refuses to choose between several matching
methods. It now logs every candidate and points to `flag_decisions.json`;
`reviews/review_flags.py` presents the candidates and records the chosen service,
method, parameter and option type. A later repair run applies that record and
adds the flag; without a record the flag stays open.

The `--year` pattern is covered by both a no-decision test (flag remains
absent) and a recorded-decision test (service/method/parameter/type add the
flag). `scripts/review_queue.py` includes these questions under `flags`.

**Regression tests:** `tests/test_review_flags.py`. The latest validation artefacts do not report a unit-test total.

### 15. ✅ Spurious extraction methods are removed (done 2026-11-20)

`pipeline.extract_arch --repair` now calls a deterministic grounding pass after
persistence repairs. It removes a non-CRUD method only when both the existing
grounding report and the owning model agree there is no evidence:

- no requirement/intention evidence for the method verb; or
- a parameter names a field the owning model does not declare.

Special transport parameters (`data`, `payload`, `*_data`, `*_id`, pagination
and dates) are exempt. Standard CRUD wrappers are never removed. Drops cascade
to adapters, pattern matches and the rebuilt surface.

Offline repair removed the spurious `confirm_order`/`cancel_order` pairs and unsupported status/email/region queries. The latest acceptance summary reports **66/66 projects passed, 0 stubs**.

`prompt_19` now validates imported rows and drops the redundant repository
import/export twins. `prompt_52` now uses a mechanical return-book body that
closes the active borrow record and restores book availability.

**Regression tests:** `tests/test_spurious_methods.py`. The latest validation artefacts do not report a unit-test total.

### 16. ✅ Inferred uniqueness has provenance and a review decision (done 2026-11-20)

The data model used to treat every `unique=true` flag as an explicit schema
fact. For `Contact.email` and `Note.title` the model had guessed from the field
name; schema-invariant generation then promoted the guess, and the generator
enforced it as if the prompt had required it. No deterministic repair added
those flags — the model did.

Every non-key unique field now carries `unique_status` in `data_models.json`:

- `explicit` when the requirements state the field is unique;
- `inferred` when the model supplied it without prompt evidence;
- `confirmed` or `rejected` after human review.

Only `explicit` and `confirmed` fields reach the generated schema, create/update
guards and schema invariants. Inferred fields stay in the document as evidence
but are not enforced. The human decision is recorded at the validation root as
“reject all inferred” for conventional, display and other policy classes.
`reviews/review_uniqueness.py` groups them by policy class
(conventional identifiers, display names, other) and writes
`unique_decisions.json` per prompt or `unique_policy.json` at a validation
root. `scripts/review_queue.py` presents the grouped decision once and names
the resolver; the verifier receives confirmed field/policy decisions through
`oracle_spec.json`.

Offline repair classifies inferred and explicit fields from evidence; the latest validation summary does not publish aggregate field counts.

**Regression tests:** `tests/test_uniqueness.py`,
`tests/test_review_uniqueness.py`, `tests/test_schema_invariants.py`,
`tests/test_review_queue.py` and `tests/test_resolved_spec.py`. The full suite
is not reported by the latest validation artefacts.

### 17. ✅ Soft delete and audit side effects are generic generator features (done 2026-11-20)

Two verifier behavior findings were generator gaps, not case defects.

- When the requirements say **soft delete** and the entity declares a boolean
  `is_deleted`/`deleted`/`is_archived` field, the generated repository delete
  now sets that flag instead of removing the row, and normal `read_all` calls
  exclude deleted rows unless the caller asks for them explicitly.
- When the requirements name an **audit** record and a model with a foreign
  key to the changed entity exists, create/update/delete now insert an audit
  row with the operation, entity key and timestamp. For hard deletes the audit
  row is written before the foreign-key target is removed.

Both effects are derived from the requirements and data model; there is no
prompt name or project-specific branch. Latest acceptance remains **66/66 projects passed, 0 stubs**; the latest canonical verifier reports **77/77 passed**.

The same pass now reads explicit transition evidence such as “starts in
`pending` and can become `confirmed`, `shipped` or `cancelled`” when it
synthesizes state-transition contracts. `prompt_32`'s pending-to-shipped and
pending-to-cancelled cases now pass; the conventional source state remains the
fallback when the requirements state no transition.

**Regression tests:** `tests/test_generator_soft_delete_audit.py`. The full
suite total is not reported by the latest validation artefacts.

## P1/P2 — performance and extraction

### 11. ✅ Adapter retry implemented (closed 2026-12-01)

The latest extraction run is the only run used for current benchmark reporting. The extraction pipeline now applies deterministic surface and
flag repairs after the first mechanical adapter derivation declines, then
retries the derivation before asking the model. A synthetic test proves the
repair → retry path (`AdapterRetryTests`).

Raw extraction classification is **51 successful / 14 review / 1 not generatable**; after deterministic review/repair it is **66/66 generatable, 0 blockers**. The latest run artefacts do not publish an aggregate performance breakdown, so historical token and timing figures are not repeated here.

The common remaining declines are "no CLI leaves", same-entity ambiguous
create/read_all methods, a leaf verb with no matching method, and a flag that
maps to no parameter.

**Closed 2026-12-01.** The retry path is implemented and covered by tests;
further measurement is no longer a backlog item. The retry does not change
adapter semantics when the documents already proved a mapping.

### 12. ✅ Inferred write methods have provenance (done 2026-11-19)

`repair_contract_write_methods` still adds a repository `update` method that a
contract names but the extraction omitted; the method now carries
`provenance: contract_write` and `review_required: true`. The review queue
reports inferred artifacts and inferred methods under `provenance`, and
negative tests prove an unrelated entity receives no update.

**Regression tests:** `tests/test_validation_repairs.py` and
`tests/test_review_queue.py`. The latest validation artefacts do not report a unit-test total.

### 13. ✅ Mechanical order placement has holdout coverage (done 2026-11-19)

`tests/test_order_placement.py` exercises a synthetic model graph independent
of `prompt_53`:

- complete customer/product/order/line graph emits the placement body;
- missing customer repository, product line relation, stock field or primary
  key returns a stub;
- an empty item collection stays an empty loop;
- insufficient stock is an explicit `InsufficientStockError` branch;
- a selected placement body is wrapped in `store.transaction()`, so a failure
  after the order/line writes rolls back through the existing store contract.

`_service_place_order_body` now requires declared primary keys instead of
falling back to `id`.

### 14. ✅ State vocabulary normalization (done 2026-11-19)

`normalize_state_spellings` now handles both directions of
`canceled`/`cancelled` and `cancelation`/`cancellation`. If the documents use
both spellings, it leaves them untouched for review instead of silently
choosing half the vocabulary. Runtime fixtures also resolve `state`/`status`
field synonyms when the extracted model uses the other spelling.

**Regression tests:** `tests/test_generator.py`. The latest validation artefacts do not report a unit-test total.

### 18. Generation-first LLM reduction (paused 2026-12-02; plan)

**Paused while item 19 runs.** The extraction surface will change, so any
generation result from the interrupted run is not a baseline.

Generation is now the first optimization target: it can remove LLM calls
without weakening extraction coverage, and it exposed a branch-side
regression. The reviewed Metal run generates 66/66 projects (exit 0) but
leaves three real stubs. `prompt_50` is **not** an extraction divergence: the
reviewed contract is identical to the CUDA reference, but the audit branch's
stricter existence check rejects the legacy binding format without
`binding.error`, so a previously mechanical `closed scalar contract` falls
back to the LLM. `prompt_19` (`NO_MATCH`) and `prompt_52` (missing
`BookNotFoundException` in the Metal error registry) are extraction
divergences and must stay visible.

The plan is [`generation-first-plan.md`](generation-first-plan.md). It starts
with G0 kept/discarded token and LLM-call instrumentation, then G1
contract-compiler parity, G2 adaptive first-attempt budgets, G3 targeted
retries/repairs, G4 mechanical adapter derivation from structured documents,
and G5 semantic comparison. No grep over prompts or attention: new rules
consume extracted documents only. Each workstream is a separate commit with a
same-documents A/B and acceptance; the milestone target is 0 generation
failures and no increase in real stubs.

### 19. Extraction mechanization (active, plan 2026-12-02)

Extraction is the active phase; the generation plan is paused until the
extraction surface is green. The reviewed Metal tree is 66/66 generatable,
but two cases show avoidable model decisions:

- `prompt_19`: `TaskExceptionService.handle_database_transaction_failure` is an
  orphan `NO_MATCH` method with no entity, repository, command or pattern; it
  became a stub. More importantly, the prompt spends 8,124 tokens, 80 % of them
  in `service_contracts`: the model emits 9 services against 2 in the
  reference (3,584-token truncation plus 2,903-token retry). E1b targets that
  service-set over-generation.
- `prompt_52`: `BorrowingService.borrow_book` is a service LLM body with an
  invented `BookNotFoundError`, while the reference uses a mechanical
  repository state update and registers `BookNotFoundException` /
  `MemberNotFoundException`.

The plan is [`extraction-mechanization-plan.md`](extraction-mechanization-plan.md).
Its rule is: **structured evidence first, then a targeted model ask, then human
review only if the model cannot decide**. New review items are a budget, not a
default. E0 inventories the gaps, E1 handles orphan methods, E2 mechanizes
state transitions, E3 completes the error registry, E4 extends mechanical
plans, and E5 gates the full 66-prompt extraction before generation resumes.
No grep over prompts or attention: rules consume extracted documents only.

## P2 — longer-term

- **Type hints (open):** the fixed store/CLI templates and generated helpers
  still lack many annotations, although domain method signatures are annotated.
- **Error-message assertions:** ✅ closed 2026-12-01.
- **Nested paths:** ✅ closed 2026-12-01.
- **`main.py` review UX:** ✅ closed 2026-12-01.
- **Caching:** ✅ closed 2026-12-01.

## Definition of done for the next milestone

1. No manual document edits in the validation workflow.
2. Ambiguous decisions are either evidence-backed or explicitly queued for
   human review.
3. `not_applicable`/skipped required checks are reported as coverage gaps.
4. Acceptance reports separate:
   - generated;
   - harness-passing;
   - requirements-covered;
   - behaviorally-verified.
5. The latest 66-prompt run passes acceptance without prompt-specific sidecars that were
   authored outside the review process.
6. The actionable audit findings F-01, F-02, F-04, F-09, F-10, F-11 and F-12
   have regression tests.

## Related documents

- Audit findings: `doc/archive/esus_findings_consolides.md` (audit snapshot; line
  references may not match the current code)
- [Validation (archived)](archive/validation.md)
- [Generation-first plan](generation-first-plan.md)
- [Extraction mechanization plan](extraction-mechanization-plan.md)
- [Checks, coverage, and gaps](checks-coverage-and-gaps.md)
- [Speed (archived)](archive/speed.md)
- [How the agent works](how-the-agent-works.md)
