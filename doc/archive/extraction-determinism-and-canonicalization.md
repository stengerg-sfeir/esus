> **Archived on 2026-12-01.** Historical design review. The canonicalizer was not implemented; the reproduction measurements are kept for reference.

# Extraction determinism and data-model canonicalization

## Context

The target is not merely a green acceptance run. We want:

- acceptance green for every run;
- as little document and generated-code variation as possible;
- enough semantic review that a green result does not hide a missing requirement.

The current baseline established two different facts:

- three consecutive same-server runs produced **66/66 acceptance**, **0 stubs**
  and byte-identical extraction documents (528/528 files);
- a fresh-server run produced a different extraction set:
  **3/66 exact, 11/66 prose-only, 52/66 structural**.

The second result matters. The three identical runs prove reproducibility under
one server state, not model invariance. A restart changes the model's choices
broadly enough that we must not treat same-server identity as a general
stability guarantee.

## Current deterministic blocks

`kernel/extraction/pipeline.py` already has these switches:

| Switch | Current default | What it removes from the model |
|---|---|---|
| `MECHANICAL_ADAPTERS` | on | adapter derivation for deducible surfaces |
| `MECHANICAL_SCHEMA` | off unless `ESUS_MECHANICAL_SCHEMA=1` | mechanical schema invariants; LLM keeps rules |
| `MECHANICAL_SERVICES` | off unless `ESUS_MECHANICAL_SERVICES=1` | standard CRUD repositories; LLM keeps custom methods |
| `COMPONENTS_SPLIT` | off unless `ESUS_COMPONENTS_SPLIT=1` | split component calls for explicit command groups |

`scripts/run_validation.py` enables the mechanical flags for validation runs,
but `extract_arch.py` and other callers do not get them by default. Before
optimising further, the schema/service switches should become opt-out defaults
(`=0` to disable), as `MECHANICAL_ADAPTERS` already is.

## Remaining LLM output that is partly deducible

The three largest remaining opportunities are errors, components and
persistence ports. Token counts below are from same-server green run
`full-green1-20261130T112301Z`.

| Prompt | Errors | Components | Persistence | Share of output |
|---|---:|---:|---:|---:|
| `prompt_gui` | 323 | 270 | 490 | ~48% |
| `prompt_library_system` | 632 | 253 | 704 | ~38% |
| `prompt_60` | 699 | 1903 | 804 | ~50% |
| `prompt_53` | 180 | 341 | 417 | ~43% |

The claim of a 50–60% token reduction is therefore an upper bound. A realistic
average is **40–50%**, with some prompts reaching 50–60%. Time also does not
fall proportionally because `data_models` and `service_contracts` remain large
LLM calls.

### 1. Persistence ports (Step H)

Today Step H asks the model for a full ports document, then mechanical code adds
`entity_mappings` and unifies interfaces. Most standard repository methods are
already derivable.

**Proposal:** skip the call when no custom repository query is needed; otherwise
ask only for missing custom signatures.

**Required predicate:** not merely "no aggregate/filter in invariants". Custom
repository methods include textual search, joins, counts, reports, multi-column
filters and methods required by service bodies. The safe predicate is:

> every service is CRUD or mechanically composable from existing
> `read_all`/`read_one`, and no rule or contract requires a non-derivable query.

**Fallback:** if a service body, probe or acceptance later needs a missing
repository method, run H for that prompt. Never skip H on a guess.

**Gain:** 12–27% of output tokens on sampled prompts. **Risk:** medium; a missed
query becomes a hidden stub.

### 2. Components (Step D)

`command_lines.extract_command_lines()` already extracts backtick-quoted command
lines. The model still regenerates the full `invocation` tree even when those
lines are explicit.

**Proposal:** for explicit CLI spans, build the invocation tree deterministically
and let the model supply only facade metadata, persistence choice and
`crud_services`. Keep LLM inference for prose-only prompts, GUI/API facades and
low-confidence span parses.

**Hard parts:** option types, required vs optional flags, defaults, positional
arguments, nested paths, global options and short aliases. The builder needs a
fallback and must consume every span; "zero omission" is a goal, not an
assumption.

**Gain:** 7–28% of output tokens on sampled prompts. **Risk:** high; a wrong
surface also changes scenarios and can make acceptance look green because the
tests were regenerated from that same surface. Requirement tracing and surface
checkers must remain authoritative.

### 3. Errors (Step E')

Today the model emits the whole error list, including free-text descriptions.
Later repairs add missing raised errors and remove unused ones.

**Proposal:** extract explicit class names with a regex, generate
`<Entity>NotFoundError` mechanically for entities with `read_one`/`update`/
`delete`, and use templates for descriptions. Keep the LLM only for implicit
failure conditions that name no class (for example "malformed CSV").

**Gain:** 10–18% of output tokens on sampled prompts. **Risk:** low/medium;
explicit names are easy, but implicit errors and error hierarchy need a
fallback.

## Data-model canonicalization

The canonicalizer discussed here is a **representation** layer, not a semantic
model generator. Candidate rules:

- singularise regular plurals and a small irregular table;
- canonical surrogate primary key `id`;
- foreign keys `<target_entity>_id`, preserving role-specific FKs;
- type aliases (`text` → `string`, `integer` → `int`, …);
- temporal suffix from type (`_date`, `_at`, `_time`);
- casing and snake_case;
- no renames on collision or missing evidence.

### What it can reduce

From the fresh-server comparison, only a minority of the 22 data-model
differences are pure representation:

- `project_id` / `task_id` / `category_id` → `id`;
- `text` vs `string`;
- `sale_timestamp` vs `sale_date`;
- `maximum_capacity` vs `max_capacity`.

A plausible estimate is **5–10 of the 22** data-model cases. Most fresh-server
differences are semantic: entities added/renamed, fields added/removed, types
changed, uniqueness changed, capabilities chosen differently.

### What it cannot reduce

- `OrderProduct` vs `OrderItem`;
- `due_date` present or absent;
- `total_amount` present or absent;
- `role` present or absent;
- service capabilities and custom methods;
- the 30/52 structural cases with no visible data-model difference.

Canonicalization alone will therefore not make unseen prompts safe. It makes
the **representation** reproducible and the remaining semantic differences
easier to see.

## Risks of canonicalization

The main risk is hiding a real difference:

- merging `Sales` (a sales journal) with `Sale` (one record);
- forcing a natural key (`isbn`, `email`) into a surrogate `id`;
- collapsing two role-specific foreign keys into one;
- treating `start_time` and `start_date` as the same when their types differ;
- renaming a field the requirements explicitly name;
- making acceptance green because scenarios are regenerated from the renamed
  documents rather than because behaviour is correct.

Guardrails:

- rename only with document evidence and a free target name;
- log every `old → new` with its reason;
- keep an alias/remap table for requirements and references;
- refuse ambiguous and colliding cases;
- keep a semantic digest that ignores representation aliases;
- add negative tests for collisions, natural keys, role FKs and temporal
  ambiguity;
- run requirement trace and the independent verifier, not only acceptance.

## Recommended order

1. Make `MECHANICAL_SCHEMA` and `MECHANICAL_SERVICES` opt-out defaults.
2. Deterministic errors for explicit names and templates, with LLM fallback for
   implicit failures.
3. Step H short-circuit with the broad "no custom query" predicate and fallback.
4. Components builder from explicit spans, staged with fallback for prose,
   GUI/API and low-confidence parses.
5. Conservative data-model canonicalizer.
6. Validate each stage with:
   - three fresh-server full cycles;
   - the zero-shot prompt set;
   - acceptance, requirement coverage and semantic-digest comparison.

## Success criteria

A change is acceptable only when:

- acceptance remains green for validation and zero-shot prompts;
- no stub or coverage gap is hidden;
- canonicalization does not change the semantic digest;
- representation-only differences decrease;
- requirements named by the prompt remain traceable;
- token and latency gains are measured, not assumed.

## Current status

- Same-server baseline: three green cycles, 66/66 acceptance, 528/528 identical
  extraction documents.
- The first fresh-server run reached 65/66 before the `is_book_available` fix.
- After that fix, two fresh-server cycles (with a server restart before each)
  both reached 66/66 acceptance with 0 stubs.
- Fresh-server reproducibility:
  - cycle 1 vs cycle 2 extraction documents: **66/66 exact**;
  - generated code, after normalising the run path in provenance headers:
    **65/66 projects byte-identical**;
  - `prompt_53` differs only in keyword argument order in one LLM-written
    service body, which is behaviourally identical.
- Same-server versus fresh-server:
  - documents: 3/66 exact, 11/66 prose-only, 52/66 structural;
  - generated code after path normalisation: 20/66 identical.
- This confirms two distinct reproducible basins: the same long-lived server
  state and a freshly restarted server state. Stability within a basin does not
  imply stability across a restart.
- Canonicalizer: **not implemented**; reserved for a controlled experiment
  after the fresh-server acceptance runs.
