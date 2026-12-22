# Prompt specification reference

This directory is a clean-room modelling reference extracted from the 72
prompts under `prompts/initial`, `prompts/validation` and `prompts/zeroshot`.
It is intentionally independent of the legacy `pipeline/extract_arch.py`
documents: do not copy generated documents into it.

Each prompt gets one JSON file under `reference/specs/{initial,validation,zeroshot}/`
named after the prompt file (`prompt_20.txt` -> `prompt_20.json`).

## Purpose

The reference records what the prompt asks for in a small, structured form:

- the domain model;
- operation contracts, including effects and preconditions;
- global invariants;
- explicit constraints (runtime, persistence, interface, architecture, quality);
- obligations from every prompt clause to model elements, contracts and tests;
- open decisions, with **possible choices only** (never a selected choice);
- human-readable responsibilities/rationales, marked non-contractual.

The reference is a modelling artefact, not generated code and not a decision
record. No `default`, `recommended`, `selected` or `chosen` field is allowed in
a decision.

## Extraction rules

1. Use only the prompt text. Do not inspect legacy extraction outputs.
2. Quote exact prompt spans in `source` and `quote`.
3. `origin` values:
   - `explicit`: directly and unambiguously stated in the prompt;
   - `derived`: mechanical consequence of an explicit statement (for example a
     primary key for a persisted entity, or a join entity for an explicitly
     many-to-many relation);
   - `candidate`: a useful modelling proposal that depends on an open choice.
     Every `candidate` item must carry a `decision_ref`.
4. Do not silently invent a behaviour when the prompt does not determine it.
   Put the possible behaviours in `decisions[].options`, with no preferred
   option. Reference the decision from any affected contract/model element.
5. `CRUD` expands to create/read/update/delete for each listed entity. An
   explicit list of verbs/states/fields stays explicit. Vague verbs such as
   `manage`, `handle`, `search`, `report`, `process` produce an operation
   shell and open decisions for the missing details; do not invent details
   such as search criteria, report format or validation rules.
6. `responsibilities` are display/documentation summaries only. They never
   replace an obligation, a contract, an invariant or a decision.
7. Every sentence/clause of the prompt must be represented by at least one
   `obligations[]` entry. A clause with missing details still has an
   obligation; it points to the relevant `decision`.
8. Keep only fields needed by the prompt or mechanically required
   (`id`/primary key, foreign keys). If useful extra fields are proposed,
   mark them `candidate` and attach a decision.
9. Types: `int`, `decimal`, `float`, `string`, `text`, `boolean`, `date`,
   `datetime`, `EntityName`, `list<T>`, `enum:EnumName`, or `unknown` when the
   type itself is an explicit open choice.

## JSON shape

```json
{
  "prompt_id": "validation/prompt_20",
  "source_file": "prompts/validation/prompt_20.txt",
  "prompt": "exact prompt text",
  "model": {
    "entities": [
      {
        "name": "Product",
        "origin": "explicit",
        "source": "...",
        "fields": [
          {"name": "id", "type": "int", "required": true, "unique": true,
           "primary_key": true, "origin": "derived", "source": "derived: primary key",
           "decision_ref": null}
        ]
      }
    ],
    "relations": [
      {"from": "Sale", "field": "product_id", "to": "Product",
       "cardinality": "many_to_one", "origin": "candidate",
       "source": "...", "decision_ref": "D1"}
    ],
    "enums": [
      {"name": "OrderStatus", "entity": "Order", "field": "status",
       "values": ["pending", "confirmed"], "origin": "explicit",
       "source": "...", "decision_ref": null}
    ]
  },
  "constraints": [
    {"id": "C1", "kind": "runtime|persistence|interface|architecture|quality|other",
     "statement": "Python 3.12", "origin": "explicit", "source": "...",
     "decision_ref": null}
  ],
  "operations": [
    {
      "name": "create_product",
      "kind": "command",
      "origin": "derived",
      "source": "CRUD operations for products and sales",
      "decision_ref": null,
      "signature": {
        "inputs": [{"name": "name", "type": "string", "required": true,
                    "decision_ref": "D1"}],
        "returns": "Product"
      },
      "preconditions": [
        {"id": "P1", "condition": "...", "source": "...", "decision_ref": null}
      ],
      "effects": [
        {"target": "Product", "op": "create",
         "fields": {"name": "name"}, "decision_ref": null}
      ],
      "errors": [
        {"id": "E1", "when": "P1 fails", "behavior": "reject",
         "error_name": null, "decision_ref": "D4"}
      ],
      "atomicity": "not_stated",
      "reads": ["Product"],
      "writes": ["Product"]
    }
  ],
  "invariants": [
    {"id": "I1", "statement": "Account.balance >= 0 in every state",
     "origin": "explicit", "source": "...", "decision_ref": null}
  ],
  "decisions": [
    {
      "id": "D1",
      "question": "How should the open behaviour be resolved?",
      "context": "Why the prompt leaves a real implementation choice.",
      "source": "prompt gap or ambiguous span",
      "options": [
        {"id": "D1.a", "label": "First possible choice",
         "consequences": "What changes if this option is chosen."},
        {"id": "D1.b", "label": "Second possible choice",
         "consequences": "What changes if this option is chosen."}
      ]
    }
  ],
  "obligations": [
    {"id": "O1", "quote": "exact prompt span",
     "meaning": "Normalized requirement",
     "realized_by": ["constraint:C1", "operation:create_product",
                      "decision:D1"],
     "test": "Observable behaviour to verify once choices are settled."}
  ],
  "responsibilities": [
    "Display/documentation only: ..."
  ]
}
```

`atomicity` is `required`, `not_required`, or `not_stated`. When it is not
stated and matters for an operation with several effects, add a decision.

`effects[].op` values: `create`, `delete`, `soft_delete`, `restore`, `set`,
`increment`, `decrement`, `reject`, `no_change`.

`operations[].kind`: `command` or `query`.

`relations[].cardinality`: `one_to_one`, `one_to_many`, `many_to_one`,
`many_to_many`.

`errors[].error_name`: only a name explicitly present in the prompt, otherwise
`null` and point to a decision when the failure contract is open.

`obligations[].realized_by` uses references such as `entity:Product`,
`field:Product.price`, `relation:Sale->Product`, `enum:OrderStatus`,
`constraint:C1`, `operation:create_product`, `invariant:I1`, `decision:D1`.

No decision may contain a preferred, recommended or selected choice.
