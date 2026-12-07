# Latest full validation run — 2026-12-07

This page records the latest complete extraction, generation, acceptance and
verifier run. It is the current reference for the 66-prompt benchmark.

- Run id: `final-66`
- Date: 2026-12-07
- Branch: `fix/audit-findings-2026-12`
- Commit: `2e3e9302`
- Model: `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` via `llama-server`
- Scope: 60 validation prompts plus 6 initial prompts
- Run root: `/tmp/esus-metal/final-66/final-66`

The run root is a local validation artefact; the summary files it contains are
the source for the numbers below.

## Extraction

Raw first-pass classification across the 66 prompts:

| Outcome | Count |
|---|---:|
| Successful | 51 |
| Review required | 14 |
| Not generatable | 1 |

The review and deterministic repair pass resolved every prompt:
**66/66 prompts are generatable, with 0 blockers and 0 open ties**.

The one raw `not_generatable` prompt was `prompt_expenses`; its budget
adapter/update mapping was repaired deterministically.

## Generation

| Measurement | Result |
|---|---:|
| Generated projects | **66/66** |
| Generation failures | **0** |
| Generated stubs | **0** |

## Acceptance

| Measurement | Result |
|---|---:|
| Projects passed | **66/66** |
| Checks passed | **3,815 / 3,819** |
| Failed checks | **0** |
| Skipped checks | **4** |
| Generated stubs | **0** |
| Requirement coverage | **308 tested / 20 under-specified (328 clauses)** |

Acceptance artefact:
`/tmp/esus-metal/final-66/final-66/acceptance-final6/summary.json`

## Prompt-derived verifier

Fresh prompt-derived case set:

| Outcome | Count |
|---|---:|
| Cases generated | 165 |
| Cases selected/executed | 91 |
| Passed | **77** |
| Failed | **0** |
| Unbound | **0** |
| Case defects | **0** |
| Under-specified | **14** |

Canonical merged verifier:

| Measurement | Result |
|---|---:|
| Merged cases | **77** |
| Passed | **77/77** |
| Failed | **0** |
| Unbound | **0** |

Verifier artefacts:

- `/tmp/esus-metal/final-66/final-66/oracle_report.json`
- `/tmp/esus-metal/final-66/final-66/oracle_report_merged.json`
- `/tmp/esus-metal/final-66/final-66/verifier_variance.json`

The 14 remaining under-specified cases are:

- `prompt_24` — nested project/task construction is not determined by the prompt.
- `prompt_36` (2) — the case supplies a category name where the FK expects an id.
- `prompt_41` (3) — `cancel_loan`/`confirm_loan` are not required actions; `return_book` exists.
- `prompt_49` — the case expects persistence from a read method.
- `prompt_51` (4) — `create` and `create_with_category` are both generated, so the case action is ambiguous.
- `prompt_59` — `stock_quantity` is not a `Product` field; the model uses `stock_level`.
- `prompt_library_system` (2) — `author_name` is not a `Book` field, and the overdue case asserts stored status for a read-only result.

These are case/coverage limitations, not generated-code failures.

Surface gaps found during this review and fixed:

- `prompt_52` — added `BookRepository.return_book(book_id)` for the required
  returned-book availability transition.
- `prompt_inventory` — exposed the prompt-named
  `InventoryService.update_product` wrapper with the model fields instead of an
  opaque `data` parameter.

## Tests

- **1,749 unit tests passed**

## Artifact layout

```text
/tmp/esus-metal/final-66/final-66/
├── acceptance-final6/summary.json
├── oracle_report.json
├── oracle_report_merged.json
└── verifier_variance.json
```

## Interpretation

The extraction → generation → acceptance chain is green for this prompt set:
66/66 projects pass acceptance with no stubs, and the canonical verifier passes
77/77 executable cases with no behavior failures, unbound cases or case
defects.

This is strong benchmark evidence, not a formal proof:

- acceptance is relative to the extracted documents and the scenarios it runs;
- the verifier is independent of extraction but shares the Qwen model family
  with the writer;
- 14 cases remain under-specified and are not counted as passing evidence;
- the 66-prompt suite is curated, with no held-out or adversarial set.
