#!/usr/bin/env python3
"""Generate a runnable Python program from extraction output.

The probe proves the documents agree; this writes the program they describe:

    python -m pipeline.generator out/expenses

writes `out/expenses/generated/` — `models.py`, `errors.py`, `schema.py`,
`store.py`, `repositories.py`, `services.py`, `cli.py` — and refuses (exit 1) when the
probe reports blockers or open ties, because generating from a document the
probe rejects means inventing code silently.

Bodies follow one rule per method (`kernel.codegen.plan_method`, which itself
follows `kernel.tie_rules.effective_directive` — there is one definition, and
this file does not reimplement it):

- mechanical CRUD and filters run on an in-memory `Store`;
- services delegate to the repository method of the same name;
- everything else (aggregates, guards, exports, gaps, open ties) is a
  `raise NotImplementedError` stub carrying its directive and refusal reason
  in the docstring: a work order for the LLM pass, never an invented body.

The CLI backend follows the facade declaration: `click` gets real click
commands with typed options, every other technology gets the stdlib
`argparse` fallback. Each `(command, subcommand)` is bound to the adapter that
serves its verb, the binding baked into `cli.py` with its score beside it.

A `gui` facade additionally gets `gui.py` from the backend its declaration
names (`--gui-tech` overrides): today only `pyimgui`, a generic one-window-
per-entity CRUD surface wired to the mechanical methods. Bespoke screens
(forms, events) are not in the documents, so they are not generated — the
file header says so.

Degenerate case: when the documents are clean but empty (no models, services,
repositories, adapters or commands — hello, cli_tool), there is no
architecture to be faithful to and the mechanical files would be an empty
shell. With `--model PATH`, the generator instead writes one
`generated/app.py` from `requirements.txt` directly (LLM fallback, said aloud
on stdout and in the file header); without `--model` it stops with exit 2
rather than writing the empty shell silently.

`--model PATH` also fills the stubs a normal run leaves behind: method
bodies the emitter refused (custom logic, unmappable parameters) are written
by the model, one call per method, temperature 0 with a fixed seed. An
answer is accepted only when its module still compiles, it names only
`self.<name>`, store methods, `models.*` classes and `errors.*` classes the
sibling modules define, and it breaks none of the API facts the prompt
states (model fields, declared parameters, the method's return type). A
refused answer gets up to two repair asks carrying the exact complaint; a body
that still fails keeps the stub. Accepted docstrings are tagged
`[llm-written by ... — review]` and the method still counts as a stub in
the mechanical coverage. These bodies are provisional: syntax, API and
contract checks do not establish runtime behavior. The run leaves every raw
answer and its per-answer timing (wall, prompt, cached prompt and decode
seconds) in `<out>/llm_stub_answers.json`; each run moves the previous dump to `<out>/llm_stub_answers_runs/` before overwriting it, so a truncated answer is not lost.
The default body ask (`--stub-context exact`) shows `models.py` as code and
repeats the target signature and return dataclass; the other contexts
remain available for experiments.

`--model server` selects an already-running llama-server instead of a GGUF
path, using the same `LLAMA_SERVER_URL` setting as `pipeline/pipeline/extract_arch.py`.
"""

import argparse
import ast
import datetime
import builtins
import io
import json
import os
import pprint
import re
import sys
import textwrap
import tokenize

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pipeline.probe_readiness as probe_readiness  # noqa: E402
from kernel import codegen  # noqa: E402
from kernel import contract_compiler  # noqa: E402
from kernel import tie_rules  # noqa: E402
from kernel.consistency.checks_surface import COMMAND_VERB_STEMS  # noqa: E402
from kernel.consistency.loader import load_documents, load_requirements  # noqa: E402
from kernel.consistency.naming import normalize  # noqa: E402
from kernel.consistency.report import Report  # noqa: E402
from kernel.extraction import repairs as extraction_repairs  # noqa: E402
from kernel.extraction import runner  # noqa: E402
from kernel.extraction.server_backend import ServerError  # noqa: E402
from kernel.extraction.contracts import (  # noqa: E402
    contract_for,
    load_method_contracts,
)
from kernel.extraction.decisions import requirements_sha  # noqa: E402
from kernel.store_contract import DEFAULT_STORE  # noqa: E402
from generation.constants import (  # noqa: E402
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE, GUARD_PATTERNS, SLOT_PATTERNS,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from generation.context import model_of, primary_key_of  # noqa: E402
from generation.constants import GUI_BACKENDS, HEADER_IMPORTS  # noqa: E402
from generation.context import (  # noqa: E402
    _field_enum, _match_entry, fields_of,
)
from generation.relations import _unique_fields, _unique_groups  # noqa: E402
from generation.emitters.models import (  # noqa: E402
    _field_default, emit_errors, emit_init, emit_models,
)
from generation.emitters.schema import (  # noqa: E402
    _defer_annotations, emit_schema,
)
from generation.emitters.shared import (  # noqa: E402
    _comparison_phrase, _docstring, _error_named, _is_date_type,
    _name_tokens, _qualify, _record, _registered_error, _return_of,
    _signature, _verb_tokens, method_error, _Unmappable,
)
from generation.patterns.slots import (  # noqa: E402
    _collection_return, _complete_slots, _field_vocabulary,
    _required_slots, _slot_date_role, _slot_fk_param, _slot_pattern,
    _slots_usable, _criterion_values, SERVICE_BUDGET_SLOTS, SLOT_REQUIREMENTS,
)
from generation.gate import gate, is_degenerate  # noqa: E402
from generation.fallback import generate_fallback  # noqa: E402
from generation.cli import main  # noqa: E402
from generation.render import _repo_index, render_program  # noqa: E402
from generation.emitters.cli import (  # noqa: E402
    _option_plans,
    _render_plan,
    _emit_options,
    _service_method,
    _return_shape,
    _alternate_actions,
    _route_field,
    _route_action_key,
    _leaf_choices,
    _report_dead_options,
    _leaf_scan,
    _click_commands,
    _click_cli_tail,
    emit_cli,
)
from generation.surface import (  # noqa: E402
    _leaf_node,
    _adapt_route_options,
    load_grounding_decisions,
    _filter_commands,
    load_aggregate_decisions,
    _insert_before_first_class,
    _unwrap_aggregate_expression,
    apply_aggregate_decisions,
    filter_grounded_repositories,
    apply_grounding_decisions,
    load_context,
)
from generation.surface import (  # noqa: E402
    AGGREGATE_DECISIONS_NAME, GROUNDING_DECISIONS_NAME, METHOD_PLANS_KEY,
    METHOD_PLANS_NAME, METHOD_PROGRAMS_KEY, METHOD_PROGRAMS_NAME,
    METHOD_SLOTS_KEY, METHOD_SLOTS_NAME, SURFACE_DECISIONS_KEY,
    SURFACE_DECISIONS_NAME, SURFACE_ROUTE_KIND,
)
from generation.emitters.services import (  # noqa: E402
    _declared_primary_key, _standard_read_repo, _service_standard_read_body, _preexisting_fk_messages,
    _repair_is_input_validation, _service_crud_wrapper, _service_param_target, _service_delegate,
    _rename_target, _read_one_target, _service_cancel_stock_delegate, _realized_delegate,
    _service_filter_plan, _service_overdue_body, _service_count_all_body, _service_borrow_status_body,
    _service_update_status_body, _service_available_list_body, _service_search_delegate_body, _service_search_multi_body,
    _model_param_field, _service_negative_stock_body, _service_price_guard_body, _service_utilization_body,
    _service_plain_list_filter_body, _entity_for_service, _service_export_csv_body, _service_export_json_body,
    _service_detect_recurring_body, _service_stock_value_body, _service_mapping_update_body, _service_filter_uses_dates,
    _service_validate_collection_body, _service_validate_stock_body, _service_stock_collection_body, _canonical_read_one,
    _service_availability_body, _service_validate_borrow_body, _service_borrow_body, _service_return_book_body,
    _service_capacity_guard_body, _service_notification_body, _service_confirm_stock_body, _transition_precondition_lines,
    _service_transition_body, _service_place_order_body, _service_aggregate_body, emit_services,
    _program_expr, _program_error, _program_call, _program_steps,
    _program_body, _service_low_stock_body, _service_count_report_body, _tokens_for_report,
    _service_stock_report_body, _service_related_filter_body, _param_for_entity, _service_assign_capacity_body,
    _service_assign_body, _service_filter_body, _guard_entity_param, _mechanical_creates,
    _usable_aggregates, _aggregate_feed, _service_guard_plan, _feed_scopes,
    _resolve_budget_read, _service_guard_body,
)
from generation.emitters.repositories import (  # noqa: E402
    _alternative_scan, _approval_consumption, _audit_lines, _audit_target,
    _bound_error, _cancel_stock_plan, _capacity_relation, _capacity_targets, _create_body,
    _create_defaults, _create_effect_lines, _criteria_block,
    _delete_body, _delete_in_use_guard, _entity_params, _field_relations,
    _fk_checks, _has_line_total_formula, _in_use_relation, _names_primary_key,
    _numeric_bounds, _numeric_coercion_lines, _product_foreign_key,
    _query_entity, _range_relation, _read_one_body, _read_one_names_entity_error,
    _relation_error, _repo_aggregate_body, _repo_association_body,
    _repo_body, _repo_budget_check_body, _repo_cancel_stock_body,
    _repo_capacity_check_body, _repo_check_stock_body, _repo_containment_filter_body,
    _repo_count_by_field_body,
    _repo_criterion_body, _repo_domain_filter_body, _repo_low_stock_body,
    _repo_mark_state_body, _repo_named_boolean_filter_body,
    _repo_named_filter_body, _repo_pagination_body, _repo_period_sum_body,
    _repo_related_collection_body, _repo_relation_lookup_body, _repo_slot_body,
    _repo_sort_body, _repo_stock_summary_body, _repo_stock_value_body,
    _repo_text_search_body, _repo_threshold_body, _repo_top_categories_body,
    _repo_top_selling_body, _repo_two_hop_filter_body, _repo_utilization_body,
    _result_wrap, _select_body, _soft_delete_field, _update_body,
    emit_repositories,
)
from generation.relations import _unique_error  # noqa: E402
from generation.emitters.gui import (  # noqa: E402
    _crud_binding, _param_specs, _widget_kind, emit_gui_pyimgui, gui_backend,
)


# Patterns whose slots a human can answer (see reviews/review_slots.py): with every
# required slot recorded, the emitters below write the body mechanically.
# Guard patterns are deliberately absent — a guard must run its check, never
# delegate past it or reduce to a scan; those stay stubs until we design them.
# FILTER_CRITERION is synthetic: a parameterless status filter (`find_active_
# members`) that currently stubs — the equality criterion is exactly the
# finite, enumerable thing a human answers, and no name rule may invent it.

# `method_slots.json` beside the documents: `{holder, method, pattern,
# slots, decided_by, requirements_sha}` from the slot review.

# `method_plans.json` beside the documents (written by pipeline/extract_arch.py):
# extraction-side decisions that a body is mechanically emittable.

# `method_programs.json` beside the documents: reviewed, declarative service
# bodies (read/query/check/for_each/update/create/assign actions).  The
# emitter interprets only these generic operations; it contains no domain
# noun, status value or entity name.

# `grounding_decisions.json` beside the documents: review decisions that drop
# service capabilities with no requirement evidence.  The generator applies
# them before adapters/commands are emitted, so a dropped service cannot leave
# a dangling CLI verb behind.

# `method_repairs.json`: reviewed LLM-body complaints.  The model gets the
# failed body and the exact behavioral complaint; this is still a model-written
# body, not a mechanical substitution.

# `aggregate_decisions.json`: reviewed answer to whether a grouped mapping
# includes parent rows that have no child rows.  The generator applies the
# decision to the final repository body, after the mechanical or LLM body is
# chosen, so the behavior is not left to a model prompt.

# `surface_decisions.json` beside the documents (written by
# reviews/review_surface.py): duplicate-node keeps, and `kind: "route"` records
# binding a declared CLI flag to the method it selects. Route records are
# consumed here, at generation time — they shape the emitted dispatch.


# --------------------------------------------------------------------------
# document access
# --------------------------------------------------------------------------



































# --------------------------------------------------------------------------
# file emitters (each returns its text)
# --------------------------------------------------------------------------























# A standard `<verb>_<entity>` service wrapper is only mechanical when its
# description does not hide a domain check.  A description that mentions a
# budget or another business rule is not a plain CRUD wrapper; the repository
# already owns FK existence, but it does not own the rule.












# Neighboring verbs for cross-name delegation: the same call spelled with the
# neighboring verb (`get_expense_by_id` → `read_expense_by_id`). Anything
# outside these families is a different operation, not a respelling.





















































































































































































# --------------------------------------------------------------------------
# services (delegate on exact same-name repo methods, else stub)
# --------------------------------------------------------------------------





















































































# --------------------------------------------------------------------------
# slotted patterns (human-answered slots -> mechanical bodies)
# --------------------------------------------------------------------------

# Required slots per pattern, from the kernel catalogues. COUNT needs no
# target (it counts rows); everything else does. BUDGET differs by role: a
# repository check reads the limit and compares, while a service guard also
# names the create to run, the aggregate for the current total, the budget
# read, and the error to raise.































































# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------











# --------------------------------------------------------------------------
# GUI backends (one generic emitter per declared technology)
# --------------------------------------------------------------------------



















from generation import stubs as _stub_module  # noqa: E402
for _stub_name in dir(_stub_module):
    if not _stub_name.startswith("__"):
        globals()[_stub_name] = getattr(_stub_module, _stub_name)

if __name__ == "__main__":
    sys.exit(main())
