> **Archived on 2026-12-01.** Historical review. The first resolver pass remains in the code; the remaining findings are no longer active backlog.

# Extraction candidate resolution — review

## Scope

This review covers the deterministic stages that choose one holder, method,
adapter, flag, entity or contract effect when several candidates exist:

- adapter-to-command binding;
- mechanical adapter completion;
- surface reconstruction and flag repair;
- filter and state-action repair;
- repository/interface unification;
- contract effect/binding repair;
- prose query/state repairs.

The question was whether the `prompt_60` problem — a command refused as
ambiguous even though its flags identify the correct method — occurs elsewhere.

It does. The same family appears in two forms:

1. **Too strict** — the code refuses a choice even though the documents contain
   distinguishing evidence.
2. **Too arbitrary** — the code silently picks the first/lexicographically
   smallest candidate even though the evidence is a real tie.

The second form is more dangerous because it hides the ambiguity.

## The `prompt_60` example

The documents contain:

```text
Order search --customer-id

SearchService.search_orders_by_customer(customer_id)
SearchService.search_invoices_by_order(order_id)
```

Only `search_orders_by_customer` consumes `customer_id`.

The pipeline nevertheless:

1. bound `Order search` to one of the two methods;
2. added `--order-id` to the leaf because the chosen adapter required it;
3. created a genuine two-method tie;
4. declined the resulting ambiguity.

The refusal at the end was correct. The defect was earlier: the binder ignored
the command's existing flag evidence, and the flag repair trusted that binding.

## Findings

### 1. Adapter binding ignores flags and does not detect ties

**Files:** `kernel/codegen.py` — `_best_adapter`, `_best_path_adapter`,
`bind_commands`.

**Severity:** high.

The scoring uses command words, service/method/action words and verb stems. It
does not use:

- the leaf's options;
- the adapter's `input_fields`;
- required parameters;
- return-type compatibility.

If two adapters score equally, the code sorts by action name and returns the
first. That is an arbitrary choice, not an ambiguity refusal.

This is the direct root of the `prompt_60` shape.

### 2. Flag repair trusts the arbitrary binding and creates false ties

**File:** `kernel/extraction/repairs.py` — `repair_missing_adapter_flags`.

**Severity:** high.

The repair binds a leaf to one adapter, then adds every required adapter field
to that leaf. If the binding is wrong, it adds the wrong selector.

In `prompt_60` it added `--order-id` for `search_invoices_by_order` beside the
existing `--customer-id`, manufacturing a tie that the next pass correctly
refused.

Required flags must be added only after the adapter is selected using the
leaf's flag evidence, or the repair must refuse to add a conflicting selector.

### 3. Surface reconstruction keeps the first adapter for an entity/verb

**File:** `kernel/extraction/repairs.py` — `repair_surface_from_adapters`.

**Severity:** high.

Adapters are grouped by entity and verb. If two adapters share the group, the
first is kept and the others are dropped from the rebuilt surface. There is no
comparison of flags or tie detection.

The surviving surface can therefore expose the wrong target or the wrong
options.

### 4. Mechanical method choice counts coverage, not evidence quality

**File:** `kernel/extraction/adapters_mechanical.py` — `_pick_method`,
`_coverage`, `derive_adapters`.

**Severity:** high/medium.

`_coverage` counts how many flags a method can consume. It does not distinguish:

- an exact field-name match from a fuzzy match;
- a required flag from an optional one;
- the correct selector from a competing selector.

`derive_adapters` is also all-or-nothing: one ambiguous leaf makes the whole
derivation decline. `complete_missing` is per-leaf, but uses the same scoring.

### 5. Surface-field repair inherits the binding weakness

**File:** `kernel/extraction/repairs.py` — `repair_adapter_surface_fields`.

**Severity:** high.

The repair calls `bind_commands`, then renames or removes flags on the bound
adapter. If the binder chose the wrong adapter, it can remove a valid flag
rather than fix the target.

It should not remove a flag until the target is resolved with flag evidence.

### 6. Filter repair has the same base-action problem

**File:** `kernel/extraction/repairs.py` — `repair_missing_filter_actions`.

**Severity:** medium.

The repair starts from `bind_commands` and attaches a boolean selector to the
bound action. With two same-verb methods, the selector can be wired to the
wrong method.

### 7. Repository/interface unification relies on exact names

**File:** `kernel/extraction/interfaces.py` — `unify_repository_interfaces`,
`merge_repository_methods`.

**Severity:** medium.

E and H are unified only by exact normalized interface name. A different
spelling leaves duplicate or divergent interfaces, even when the entity and
method set prove they are the same concept.

### 8. Contract stock effects can bind to the wrong entity

**File:** `review_contracts.py` — `_stock_reservation_effect`.

**Severity:** medium/high when several stock-bearing models exist.

The helper chooses the first stock/copies field across all models. It does not
tie the effect to the method's owning entity, parameters or return type.

### 9. Prose repairs can choose the first plausible subject

**File:** `kernel/extraction/repairs.py` — prose query/state repairs.

**Severity:** medium.

Examples:

- filter prose chooses the first model in the sentence;
- state prose attaches a verb to the entity named in the sentence;
- search repair treats any existing search method as sufficient.

These heuristics are conservative, but they can add a method to the wrong
entity or suppress a distinct capability because a related one exists.

## Root cause

There is no single candidate-resolution model shared by:

- surface reconstruction;
- adapter completion;
- flag repair;
- filter repair;
- contract effects.

Each stage has its own heuristic. Sometimes it refuses too early; sometimes it
picks arbitrarily. The documents often contain enough evidence to decide, but
that evidence is not in the score.

## Proposed shared resolver

A deterministic resolver should rank candidates by an explicit evidence order:

1. exact action/service/method name;
2. entity match;
3. verb/operation match;
4. leaf flag coverage, with exact field/parameter names first;
5. required versus optional parameters;
6. return-type compatibility;
7. only then, if the candidates are still equal, refuse as ambiguous.

The resolver should take the leaf options and the candidate's input fields
together. It should be used by:

- `bind_commands`;
- `repair_surface_from_adapters`;
- `repair_missing_adapter_flags`;
- `repair_missing_filter_actions`;
- `repair_adapter_surface_fields`;
- mechanical adapter completion.

Repairs must not mutate the surface before the resolver has selected a target.

## Guardrails

- Do **not** relax ambiguity handling globally.
- Do **not** add a required flag from an adapter whose target was chosen without
  considering the leaf's existing flags.
- Do **not** silently choose by action-name sort order; that is not a decision.
- Do **not** drop a flag merely because the currently bound adapter cannot
  consume it; first verify that the binding is correct.
- When two candidates remain equal after all evidence, refusing is the correct
  outcome.

## Test plan

Add regression cases for:

- `prompt_60` shape: one `Order search --customer-id` command, two search
  methods, only one consuming `customer_id`;
- surface rebuild with two adapters sharing entity/verb but different flags;
- flag repair when the first-bound adapter would add a conflicting selector;
- filter repair with two same-verb methods;
- contract stock effect with two stock-bearing entities;
- interface names differing only by a role suffix or punctuation.

Then rerun the extraction/sidecar/repair/probe cycle three times and verify:

- the `prompt_60` shape binds to the method consuming the command flags;
- no new ambiguity blockers are introduced;
- a genuinely equal tie still refuses.

## Status

The first resolver pass is implemented:

- adapter binding now scores the leaf's declared flags against the adapter's
  input fields, including exact field and target-parameter matches;
- nested path bindings pass their leaf options through to the scorer;
- a genuine tie is refused instead of resolved by action-name sort order;
- mechanical method choice treats the selector fallback as boolean-only and
  compares identifier words, so a generic `id` token cannot make every
  `*_id` parameter look covered;
- path bindings are scored by their own nouns, matching the stated rule that
  the command word is only a fallback.

Regression tests cover the `Order search --customer-id` shape, a genuine tie,
nested-path flag forwarding, and the same-service search tie.

Remaining from the findings above:

- surface reconstruction still keeps the first adapter for an entity/verb;
- repository/interface unification still relies on exact normalized names;
- contract stock effects still choose the first stock-bearing model;
- some prose repairs still choose the first plausible subject.
