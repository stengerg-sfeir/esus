"""Stub subsystem module.

Split by responsibility; the package re-exports the public surface.
"""

from __future__ import annotations

import ast
import builtins
import datetime
import io
import json
import os
import re
import sys
import textwrap
import tokenize

from kernel import codegen
from kernel.consistency.naming import normalize
from kernel.extraction import runner
from kernel.extraction.contracts import contract_for

from ..constants import (
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from . import config

from .config import BODY_IMPORTS, STUB_PROMPT_BUDGET
from .config import BODY_IMPORTS, STUB_PROMPT_BUDGET
from .parser import _class_names, _clip_module, _declared_return, _model_fields, _return_annotation, _stub_method


def stub_prompt(requirements, module_text, info, references=(), api=(),
                budget=STUB_PROMPT_BUDGET, previous=None, complaints=(),
                context=DEFAULT_STUB_CONTEXT, contract=(), hints=()):
    """One ask: the emitted module is the API reference; fill one hole.

    Nothing is rewritten into a summary — the module shows the real store
    calls, model constructors and error raises the body must imitate, and
    a model told a simplified API invents one that does not exist. When
    the text would not fit `budget` it is clipped to the module header and
    the stub's own class; `references` lists signatures a service body
    may need from the repositories module, and `api` names what the module
    text cannot show — the fields of each model and the error classes the
    errors module defines (a model that could not see them guessed
    `book.author`, `models.date_today` and made-up exception names).

    With `previous` and `complaints`, the same ask becomes the repair ask:
    the refused answer is shown back with the exact contract violations,
    so the second answer can be a correction instead of a guess.
    """
    method = _stub_method(info)
    # The store rule is for repository bodies: a service has no
    # `self._store` and no `self.ENTITY`, and the first live service
    # answer copied the example verbatim into a class with neither.
    # Minimal has no reference list, so the rule must not point at one.
    if info.get("file") == "services.py" and context == "minimal":
        call_rule = [
            "- Call only what the module shows: `self._repos['Name']`",
            "  repositories, `models.*`, `errors.*`, module helpers.",
            "  A service body has no `self._store` and no `self.ENTITY`:",
            "  read through the repositories and filter what they return",
            "  in Python.",
        ]
    elif info.get("file") == "services.py":
        call_rule = [
            "- Call only what the module shows: `self._repos['Name']`",
            "  repositories and the methods listed below, `models.*`,",
            "  `errors.*`, module helpers. A service body has no",
            "  `self._store` and no `self.ENTITY`: read through the",
            "  repositories and filter what they return in Python.",
            "- Standard CRUD is on the repositories, not on this service.",
            "  Do not call a service method that is absent from the module;",
            "  use `self._repos['...']` for create/read/update/delete.",
            "- A method declared by another repository is reached as",
            "  `self._repos['OtherRepository'].method(...)`, never as",
            "  `self.method(...)`; `self` is the holder you are writing.",
            "- Copy repository parameter names exactly from the method",
            "  list; a keyword can use a different noun than the entity",
            "  id. When a method takes one value, passing it positionally",
            "  is always safe. Never invent `__ge`, `__le` or other",
            "  query suffixes: `read_all` takes only the named fields;",
            "  filter a date or range in Python after reading.",
            "- A repository `create` whose signature says `-> int` returns",
            "  the new id, not a record; read it back with `read_one` before",
            "  using its fields.",
            "- A related collection is not an attribute of a dataclass.",
            "  When the contract changes records related through a foreign",
            "  key, read them with the repository finder listed below, then",
            "  update each record through its own repository. Never write",
            "  `record.<plural>` or invent a collection attribute.",
            "- Use an exception class that appears in `errors.*` exactly;",
            "  do not invent a synonym. If the contract names no error for",
            "  a condition, use the closest registered name or ValueError.",
            "- Every non-optional parameter of a referenced create/update",
            "  method must be supplied. Compute an amount from the related",
            "  records when the created record has one, and use",
            "  `datetime.datetime.now()` for a current date/time field.",
            "- A status/state precondition in the contract is checked before",
            "  any write, and raises the exact named error.",
        ]
    else:
        operators = "`, `".join(config.STORE_CONTRACT.criteria_operators)
        call_rule = [
            "- Call only what the module shows: `self._store` methods used",
            "  in sibling bodies, `models.*`, `errors.*`, module helpers.",
            f"  `_store.select` criteria support only `{operators}` —",
            "  anything else (substring search, several fields) reads",
            "  `self._store.all(self.ENTITY)` and filters in Python.",
        ]
    lines = [
        "A Python module was generated mechanically from the architecture",
        "documents below. Exactly one method could not be derived",
        "mechanically and raises NotImplementedError; write its body.",
        "",
        "Rules:",
        "- Reply with ONLY the replacement for the raise statement: the",
        "  body's lines, indented with 8 spaces. No `def` line, no",
        "  docstring, no markdown fences, no explanation.",
    ]
    # The method-specific part goes after the shared prefix. llama-server
    # reuses the longest matching prompt prefix; a method name near the top
    # (as it used to be) makes every request diverge after ~88 tokens.
    tail = [
        f"- The method is `{info['cls']}.{method}`; the emitter refused it"
        " with:",
        f"  {info['reason']}",
    ]
    lines += call_rule
    if info.get("file") == "services.py":
        lines += [
            "- A repository update that lists individual fields takes them",
            "  as named keywords (`update(id=..., field=value)`); only",
            "  a method that declares a `data` parameter takes a dict.",
            "- A `data` mapping parameter may be None; treat None as an",
            "  empty mapping before reading or iterating it.",
            "- Changing a dataclass in memory does not save it: call the",
            "  repository's update method for every record you mark.",
        ]
    requirement_line = _requirements_line(requirements, method)
    if re.search(
            r"\bafter\s+(?:the\s+)?(?:insert(?:ion)?|creat(?:e|ion)|"
            r"sav(?:e|ing)|add(?:ing)?)\b",
            requirement_line or "", re.IGNORECASE):
        tail += [
            "- The requirement says the check runs AFTER the insert: call",
            "  the create first, then perform the check. When the check",
            "  raises, the created record stays saved — that is intended.",
        ]
    signature = info.get("def") or ""
    if re.search(r"\bmonth\b", signature):
        tail += [
            "- A `month` value is a `YYYY-MM` label, not an ISO date.",
            "  A range covering that month starts at `<month>-01`; its end",
            "  is the last day of that calendar month (`<month>-31` for a",
            "  31-day month), never a bare `31-01`.",
        ]
    if re.search(r"recurr", method, re.IGNORECASE) \
            or "recurr" in (requirement_line or "").lower():
        tail += [
            "- Recurring records share the fields that define the",
            "  recurrence and appear in more than one period. Group the",
            "  records themselves, collect the distinct period prefixes,",
            "  and for each group with at least two periods set the",
            "  recurring flag on every record and save it through the",
            "  repository update. Never reuse a loop variable from another",
            "  loop; compare period prefixes as a set, never parse them",
            "  with a date constructor.",
        ]
    flat_method = normalize(method)
    if re.search(r"year|annual", method, re.IGNORECASE):
        tail += [
            "- A yearly summary keys period totals by `YYYY-MM` labels,",
            "  not by bare month numbers.",
            "- A yearly repository aggregate returns a mapping from",
            "  `YYYY-MM` to the total; never return one scalar.",
            "- A top-category result must be JSON-serialisable: a list of",
            "  [key, amount] pairs or a string-keyed dict, never tuple",
            "  keys or a name built from an id.",
        ]
    if "monthly" in flat_method or "month" in flat_method:
        tail += [
            "- A monthly spending-by-category aggregate returns a mapping",
            "  from the related record's id to its total; never one",
            "  scalar.",
            "- For a monthly report, read the records with `read_all()`",
            "  (no keyword arguments), keep rows whose date field starts",
            "  with the requested `YYYY-MM`, then group them. Never pass the",
            "  same keyword twice.",
            "- Never construct the month end as a fixed `-31`; use",
            "  `calendar.monthrange` or filter by the `YYYY-MM` prefix.",
            "- Keep the exact output keys the method and contract declare;",
            "  do not rename them.",
            "- Budget status: `exceeded` when the period total is above the",
            "  limit, `warning` at 90% or more, otherwise `on_track`.",
        ]
    if re.search(r"top|categor", flat_method) and re.search(
            r"date|spend", flat_method + requirement_line, re.IGNORECASE):
        tail += [
            "- For an inclusive date window, compare full ISO date strings",
            "  with `>= start_text` and `<= end_text`; never use",
            "  `startswith` or `endswith`.",
            "- When the return includes a related record's name, read the",
            "  parent rows and use that record's name field; never return",
            "  `str(id)` as the name.",
            "- When the return type declares pairs of a numeric key and an",
            "  amount, keep the key numeric; do not stringify it.",
        ]
    if re.search(r"add|create", flat_method) and re.search(
            r"budget|month", flat_method + requirement_line, re.IGNORECASE):
        tail += [
            "- After creating a record whose amount counts toward a",
            "  period total, recompute that period total from all records",
            "  and compare it with the budget's limit field; never compare",
            "  only the new record.",
        ]
    if "budget" in flat_method and "status" in flat_method:
        tail += [
            "- A budget record exposes its limit through its own model",
            "  attribute, not a store dict.",
            "- Status is `exceeded` only when the period total is above the",
            "  limit, `warning` at 90% or more, otherwise `on_track`.",
        ]
    if info.get("file") == "repositories.py" and "search" in flat_method:
        tail += [
            "- When the search covers a related record's name as well as",
            "  the row's own text fields, read the related rows too and",
            "  compare each text field independently.",
            "- Collect matching rows in a list and return that list; never",
            "  rebuild `select` criteria from a set/comprehension of ids.",
        ]
    if info.get("file") == "repositories.py" and "top" in flat_method:
        tail += [
            "- When a repository reads a parent row by key, the store",
            "  returns a dict, not a model; read the field with `.get(...)`.",
        ]

    if re.search(r"spend(?:ing)?|total|aggregate|\bsum\b", method, re.IGNORECASE):
        tail += [
            "- This method aggregates: return the total, or the keyed",
            "  totals its return type declares — never one entry per input",
            "  record.",
            "- For a date-range aggregate, call `read_all()` with no",
            "  keyword filters and filter the returned records in Python:",
            "  compare the record's date field as ISO text with the ISO",
            "  start/end. Never invent `__ge` or `__le` suffixes.",
        ]
    if any(line.strip() == "creates:" for line in contract):
        tail += [
            "- A non-null model field still needs a value on create. When",
            "  an optional flag is omitted, use the requirement's stated",
            "  default; with none stated, use today for a date and the",
            "  first documented value of an enumerated field.",
            "- Preconditions run before the create. If a precondition reads",
            "  a parent record, do that read and raise its error before",
            "  calling create; never store the record first and validate",
            "  afterwards.",
        ]
    if any(line.strip() == "creates:" for line in contract):
        tail += [
            "- If the body both creates a record and changes an existing",
            "  one, create the record first; a failed create must not leave",
            "  the change behind.",
        ]
    reference_text = (module_text or "") + "\n" + "\n".join(references or ())
    if info.get("file") == "services.py" \
            and any(line.strip() == "creates:" for line in contract) \
            and re.search(r"\bdue\b", requirement_line or "",
                          re.IGNORECASE) \
            and re.search(r"\b(?:calendar\s+)?days?\b",
                          requirements or "", re.IGNORECASE):
        tail += [
            "- The requirements state a due date. Compute it from the",
            "  record's start date and the stated number of days (for",
            "  example, `start + datetime.timedelta(days=14)`), and pass",
            "  both dates to the create call; do not leave a non-null date",
            "  field None.",
        ]
    if context in ("honest", "exact") \
            and re.search(r"search|filter|find", method, re.I):
        tail += [
            "- A search or filter over several fields tests each field",
            "  independently: a record matching any one is a hit. Do not",
            "  put the fields in one `elif` chain — the later fields then",
            "  never run.",
            "- A `search` matches text fields by "
            f"{config.STORE_CONTRACT.text_search}",
            "  and compares ids/numbers exactly. `select(..., 'eq', ...)`",
            "  is an exact test, so read the records and filter text in",
            "  Python.",
        ]
    if info.get("file") == "repositories.py":
        tail += [
            "- `_store.select` and `_store.get` return plain dictionaries.",
            "  If the declared return type is a model (or a list of models),",
            "  construct `models.X(**record)`; never read attributes on a",
            "  store dictionary.",
            "- `_store.select` always takes the entity and a criteria list;",
            "  use `self._store.select(self.ENTITY, [])` for every record.",
            "- A stored date may already be a `datetime.date`, not a string.",
            "  Normalise it with `str(value)[:10]` before slicing or comparing;",
            "  use `str(value)[:7]` for a `YYYY-MM` month key.",
        ]
    if re.search(r"report|summary", flat_method):
        tail += [
            "- The requirements name the report's keys; use their snake_case",
            "  spellings exactly (for example `total spent` -> `total_spent`),",
            "  not invented synonyms.",
            "- An id stays an int in every returned structure; never call",
            "  `str()` on it, even when a dict key must be a string.",
        ]
    if re.search(r"year|annual", method, re.IGNORECASE):
        tail += [
            "- A method with a `year` parameter filters records by that",
            "  year; compare `str(record_date)[:4] == str(year)` and never",
            "  ignore the parameter.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"only|include|available|active", signature
            + " ".join(info.get("params") or []), re.IGNORECASE):
        tail += [
            "- A boolean selector filters only when it is true. When it is",
            "  false or omitted, return the unfiltered records; do not use",
            "  `is None` as the only off switch.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"stock|quantity|qty", flat_method + signature, re.IGNORECASE):
        tail += [
            "- Apply every numeric bound the requirements state before",
            "  saving a stock/quantity change; a negative restock is a",
            "  rejection, not a smaller number. Raise ValueError for the",
            "  invalid value before changing the record, not a not-found",
            "  error.",
        ]
    if any(line.strip() == "creates:" for line in contract):
        tail += [
            "- Every required (non-null) create field must be checked",
            "  before the create. If a required value is missing, raise",
            "  ValueError; never let a schema NOT NULL error escape.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"stock|value|aggregate|sum", flat_method, re.IGNORECASE) \
            and "dict" in _return_annotation(info).lower():
        tail += [
            "- A category-keyed map includes every category in the model,",
            "  initialising categories with no products to zero.",
        ]
    if info.get("file") == "repositories.py" and re.search(
            r"stock|value|aggregate|sum", flat_method, re.IGNORECASE) \
            and "dict" in _return_annotation(info).lower():
        tail += [
            "- A category-keyed map includes a zero entry for every",
            "  category, even when no product references it.",
            "- Build that map from the parent rows first: initialise each",
            "  parent id to zero, then add each child row's value. Do not",
            "  build the map only from child rows.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"return|borrow|confirm|cancel|ship", flat_method,
            re.IGNORECASE):
        tail += [
            "- A state guard checks every field that defines the state",
            "  before writing.",
            "- A reservation that decrements stock on confirmation must",
            "  increment it on cancellation; base the write on the record's",
            "  current value, not a recomputed opposite.",
        ]

    if info.get("file") == "services.py" and re.search(
            r"capacity|summary|utilization", flat_method, re.IGNORECASE):
        tail += [
            "- Capacity is the sum of each assigned wine's",
            "  `stock_quantity`, not the number of wine rows.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"pricing|price", flat_method, re.IGNORECASE):
        tail += [
            "- When validating a partial price update, compare the supplied",
            "  value with the other existing field on the wine; do not",
            "  reject a one-sided update merely because one argument is None.",
        ]
    if info.get("file") == "services.py" and "| None" in (info.get("def") or ""):
        tail += [
            "- The return annotation permits `None`: if the repository lookup",
            "  raises its not-found error, catch that exact error and return",
            "  None instead of letting it escape.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"export|write", flat_method, re.IGNORECASE):
        tail += [
            "- Catch OSError around file I/O and raise ValueError with a",
            "  concise message naming the path; never re-raise the raw",
            "  filesystem exception.",
        ]
    if info.get("file") == "services.py" and re.search(
            r"report|budget|monthly|yearly", flat_method, re.IGNORECASE):
        tail += [
            "- A period budget status compares the period total for each",
            "  category, not one expense row at a time.",
            "- A yearly category table aggregates once per category over",
            "  the whole year; do not key it by (category, month).",
        ]
    if info.get("file") == "services.py" and "invoice" in flat_method \
            and "customer" in flat_method:
        tail += [
            "- To find invoices for a customer, first find that customer's",
            "  orders, then match invoices on each invoice's `order_id`;",
            "  an invoice id is not an order id.",
        ]
    if info.get("file") == "services.py" and "status" in flat_method \
            and "report" in flat_method:
        tail += [
            "- A status report starts by initialising every documented",
            "  status to zero, then counts the records; absent statuses",
            "  must still appear with zero.",
        ]

    lines += [
        "- If the requirements do not determine the behavior, reply with",
        '  `raise NotImplementedError("...")` and nothing else.',
    ]
    if complaints:
        repair_block = [
            "",
            "Your previous answer to this method was refused:",
        ]
        repair_block += [f"  - {complaint}" for complaint in complaints]
        if hints:
            repair_block += ["", "Concrete corrections from the declared API:"]
            repair_block += [f"  - {hint}" for hint in hints]
        if previous:
            repair_block += [
                "",
                "The refused answer was:",
                "```python",
                previous.strip(),
                "```",
                "Write the body again, fixing exactly what was refused and",
                "keeping what was right.",
            ]
    else:
        repair_block = []
    if references:
        lines += ["", "Methods this module may lean on:"]
        lines += [f"  {signature}" for signature in references]
    if api:
        lines += [""] + list(api)
    lines += ["", "requirements:", (requirements or "").strip(), "",
              f"module ({info.get('file', 'module')}):",
              "```python",
              _clip_module(module_text, info["cls"], budget).rstrip(),
              "```",
              ]
    if contract:
        lines += [""] + list(contract)
    if info.get("file") == "services.py" and re.search(
            r"date|month|year", " ".join(info.get("params") or []) + " " + signature,
            re.IGNORECASE):
        tail += [
            "- A date or month parameter may already arrive as a",
            "  `datetime.date`; the CLI validates ISO text and converts it.",
            "  Use the value directly. Only parse it when it is still a",
            "  string; never call `fromisoformat` on a date object.",
        ]
    annotation = _return_annotation(info)
    if annotation and annotation not in ("None", "NoneType"):
        lines += ["",
                  f"The method is declared `-> {annotation}`; end the body",
                  "by returning its value."]
    lines += ["", "Method-specific rules:"] + tail
    # The correction is the last thing before the ask: a small model that
    # saw the complaint at the top and then thousands of tokens of API and
    # module text repeated the refused keyword twice in a live
    # `return_book` repair. Recency is what makes it fix the named call.
    lines += repair_block
    lines += [
              "",
              f"Now write the body of `{info['cls']}.{method}`, replacing",
              "the `raise NotImplementedError(...)` statement:",
              "```python"]
    return "\n".join(lines) + "\n"


def _api_reference(files, filename=""):
    """Prompt lines naming the data surfaces the module text cannot show.

    Tailored by file: a repository body reads `self._store` and its
    `self.ENTITY` table, a service body has `self._repos` and no store —
    the shared block (and the shared rule, above) taught a live service
    answer to write `self._store.all(self.ENTITY)` in a class with
    neither, and the invented-name guard rightly refused it.
    """
    lines = ["The data the sibling modules hand you:"]
    if filename == "services.py":
        lines.append("- `self._repos` maps repository names to instances:")
        lines.append("  call their methods and filter the dataclasses they")
        lines.append("  return, in Python. A service has no `self._store`")
        lines.append("  and no `self.ENTITY`.")
    else:
        lines.append(f"- `self._store` reads return {config.STORE_CONTRACT.read_shape}:")
        lines.append('  read them with `record.get("field")`; `self.ENTITY`')
        lines.append("  is this class's table.")
    entries = _model_fields(files.get("models.py") or "")
    if entries:
        lines.append("- The dataclasses in models.py and their fields; read")
        lines.append("  them as attributes (`entity.title`), never `.get(...)`,")
        lines.append("  never a field that is not listed. They are plain")
        lines.append("  dataclasses: set the fields and pass the instance back —")
        lines.append("  there is no `copy(...)` with keyword updates:")
        lines += [f"  {entry}" for entry in entries]
        lines.append(f"- The store {config.STORE_CONTRACT.date_read}.")
        lines.append(f"  It {config.STORE_CONTRACT.date_write}. Compare a typed")
        lines.append("  date field with `datetime.date.today()` or")
        lines.append("  `datetime.datetime.now()` directly; store a")
        lines.append("  date/datetime (or its `.isoformat()`) back.")
        if filename != "services.py":
            lines.append(f"- {config.STORE_CONTRACT.mutation}.")
    errors = sorted(_class_names(files.get("errors.py") or ""))
    if errors:
        lines.append(f"- errors.py defines only these: {', '.join(errors)}")
    lines.append("- A body may use these stdlib modules; a needed import")
    lines.append(f"  is added for you: {', '.join(BODY_IMPORTS)}")
    return lines


def _honest_api_reference(files, filename=""):
    """The full ask's facts, corrected where a live run showed them lying.

    The full block tells a body to compare date fields as ISO strings but
    calls `read_one_*` nullable when it raises, and lists error names
    without saying when they apply: a live body formatted a space-separated
    timestamp (which never compares equal to the stored ISO text) and
    reached for an error to enforce a rule the requirements never stated.
    The surfaces are the same; the lines that were wrong or missing are
    different.
    """
    lines = ["The data the sibling modules hand you:"]
    if filename == "services.py":
        lines += [
            "- `self._repos` maps repository names to instances:",
            "  call their methods and filter the dataclasses they",
            "  return, in Python. A service has no `self._store`",
            "  and no `self.ENTITY`.",
            "- If a repository method already does the work under a",
            "  different name, delegate to it; do not re-filter",
            "  `read_all_*` in Python.",
            "- `read_one_*` raises `<Entity>NotFoundError` when nothing",
            "  matches, despite the `| None` in its annotation; a `None`",
            "  check after it is dead code.",
        ]
    else:
        lines.append(f"- `self._store` reads return {config.STORE_CONTRACT.read_shape}:")
        lines.append('  read them with `record.get("field")`; `self.ENTITY`')
        lines.append("  is this class's table.")
    entries = _model_fields(files.get("models.py") or "")
    if entries:
        lines.append("- The dataclasses in models.py and their fields; read")
        lines.append("  them as attributes (`entity.title`), never `.get(...)`,")
        lines.append("  never a field that is not listed. They are plain")
        lines.append("  dataclasses: set the fields and pass the instance back —")
        lines.append("  there is no `copy(...)` with keyword updates:")
        lines += [f"  {entry}" for entry in entries]
        lines.append(f"- The store {config.STORE_CONTRACT.date_read} and")
        lines.append(f"  {config.STORE_CONTRACT.date_write}. Compare a typed date")
        lines.append("  field with `datetime.date.today()` or")
        lines.append("  `datetime.datetime.now()` directly; store a")
        lines.append("  date/datetime (or its `.isoformat()`) back. Never")
        lines.append('  `strftime("%Y-%m-%d %H:%M:%S")`: space-separated text does not match')
        lines.append("  the stored ISO values.")
    errors = sorted(_class_names(files.get("errors.py") or ""))
    if errors:
        lines.append(f"- errors.py defines only these: {', '.join(errors)}")
        lines.append("  The list is a vocabulary, not a work order: raise one")
        lines.append("  only where the requirements or the human-confirmed")
        lines.append("  contract describe that failure. Do not add checks")
        lines.append("  they do not state.")
    lines.append("- A body may use these stdlib modules; a needed import")
    lines.append(f"  is added for you: {', '.join(BODY_IMPORTS)}")
    return lines


def _store_signatures(store_text):
    """The public `Store` methods a repository body may call, by name."""
    try:
        tree = ast.parse(store_text or "")
    except SyntaxError:
        return {}
    signatures = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "Store":
            continue
        for item in node.body:
            if not isinstance(item, ast.FunctionDef) \
                    or item.name.startswith("_"):
                continue
            args = item.args.args[1:]
            defaults = item.args.defaults
            parts = []
            for index, arg in enumerate(args):
                offset = len(args) - len(defaults)
                if index >= offset:
                    parts.append(
                        f"{arg.arg}={ast.unparse(defaults[index - offset])}")
                else:
                    parts.append(arg.arg)
            signatures[item.name] = {
                "names": [arg.arg for arg in args],
                "required": len(args) - len(defaults),
                "total": len(args),
                "varargs": item.args.vararg is not None,
                "display": f"{item.name}({', '.join(parts)})",
            }
        break
    return signatures


def _store_api_lines(files):
    """The exact store calls a repository body may use, with signatures."""
    signatures = _store_signatures(files.get("store.py") or "")
    wanted = ("get", "select", "add", "update", "delete")
    lines = [f"    self._store.{signatures[name]['display']}"
             for name in wanted if name in signatures]
    if not lines:
        return []
    return ["`self._store` has exactly these calls:", *lines,
            "The key argument is the value of the record's primary-key field;",
            "`self.PK` is this class's key, not another entity's key."]


def _class_constants(module_text, class_name):
    """String constants such as `ENTITY`/`PK` declared by one class."""
    try:
        tree = ast.parse(module_text or "")
    except SyntaxError:
        return {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        constants = {}
        for item in node.body:
            if not (isinstance(item, ast.Assign) and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)):
                continue
            try:
                value = ast.literal_eval(item.value)
            except (ValueError, SyntaxError):
                continue
            if isinstance(value, str):
                constants[item.targets[0].id] = value
        return constants
    return {}


def _schema_primary_keys(files):
    """`{entity: primary_key}` from the generated schema module."""
    try:
        tree = ast.parse(files.get("schema.py") or "")
    except SyntaxError:
        return {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "SCHEMA"):
            continue
        try:
            schema = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            return {}
        if not isinstance(schema, dict):
            return {}
        return {str(entity): (spec or {}).get("primary_key")
                for entity, spec in schema.items() if isinstance(spec, dict)}
    return {}


def _class_source(text, name):
    """One `class` block from the emitted models module, decorator included."""
    lines = (text or "").splitlines()
    class_line = next((index for index, line in enumerate(lines)
                       if re.match(rf"^class {re.escape(name)}\b", line)),
                      None)
    if class_line is None:
        return ""
    start = class_line
    while start and lines[start - 1].lstrip().startswith("@"):
        start -= 1
    end = class_line + 1
    while end < len(lines) and not re.match(r"^class \w+", lines[end]):
        end += 1
    return "\n".join(lines[start:end]).rstrip()


def _exact_api_reference(files, filename=""):
    """The honest facts, with models.py shown as code instead of a summary.

    A compressed `Loan(id, book_id, ...)` line is technically complete and
    practically invisible: a live return body read `loan.title` from it.
    The class source carries the decorator, the defaults and the layout a
    body can pattern-match; the target method's return class is repeated
    above the ask by `_target_contract`. The behavioral facts stay, because
    they are not visible in the source: dates are normalized by the store,
    mutating a dataclass does not persist it, and the error list is a
    vocabulary rather than a work order.
    """
    lines = ["The data the sibling modules hand you:"]
    if filename == "services.py":
        lines += [
            "- `self._repos` maps repository names to instances:",
            "  call their methods and filter the dataclasses they",
            "  return, in Python. A service has no `self._store`",
            "  and no `self.ENTITY`.",
            "- If a repository method already does the work under a",
            "  different name, delegate to it; do not re-filter",
            "  `read_all_*` in Python.",
            "- `read_one_*` raises `<Entity>NotFoundError` when nothing",
            "  matches, despite the `| None` in its annotation; a `None`",
            "  check after it is dead code.",
        ]
    else:
        lines += [
            f"- `self._store` reads return {config.STORE_CONTRACT.read_shape}:",
            '  read them with `record.get("field")`; `self.ENTITY`',
            "  is this class's table.",
        ]
    models_text = (files.get("models.py") or "").rstrip()
    if models_text:
        lines.append("- models.py, exactly as defined (types, defaults and")
        lines.append("  imports); read attributes, never `.get(...)`:")
        lines.append("```python")
        lines += models_text.splitlines()
        lines.append("```")
        lines += [
            "- The dataclasses annotate dates as `datetime.date`/",
            "  `datetime.datetime`; the store",
            f"  {config.STORE_CONTRACT.date_read}. It",
            f"  {config.STORE_CONTRACT.date_write}. Compare a typed date field",
            "  with `datetime.date.today()` or `datetime.datetime.now()`",
            "  directly; store a date/datetime (or its `.isoformat()`)",
            "  back. Never `strftime(\"%Y-%m-%d %H:%M:%S\")`:",
            "  space-separated text does not match the stored ISO values.",
        ]
        if filename == "services.py":
            lines += [
                "- Changing a dataclass does not save it: write through the",
                "  repository's `update_*` method; returning a mutated",
                "  object alone saves nothing.",
            ]
        else:
            lines += [
                f"- {config.STORE_CONTRACT.mutation}.",
            ]
    errors = sorted(_class_names(files.get("errors.py") or ""))
    if errors:
        lines.append(f"- errors.py defines only these: {', '.join(errors)}")
        lines.append("  The list is a vocabulary, not a work order: raise one")
        lines.append("  only where the requirements or the human-confirmed")
        lines.append("  contract describe that failure. Do not add checks")
        lines.append("  they do not state.")
    lines.append("- A body may use these stdlib modules; a needed import")
    lines.append(f"  is added for you: {', '.join(BODY_IMPORTS)}")
    return lines


def _requirements_line(requirements, method):
    """The requirements sentence that names this method, if any.

    A method's requirement line can carry an order or a value the model
    would otherwise retrieve from the middle of a long prompt. The full
    requirements are at the top; the target contract repeats the one line
    at the elbow. Domain facts, when they exist, come from the human-
    confirmed method contract rather than from this line.
    """
    for line in (requirements or "").splitlines():
        if method and re.search(
                rf"\b{re.escape(method)}\b\s*(?:\(|:)", line):
            return line.strip()
    return ""


def _ordered_assigned_fields(check, assigned):
    """The fields in `check` that a body sets and compares by order.

    Only `a > b`, `a < b`, `a >= b`, `a <= b` mean "compare the value this
    body is about to assign". An existence check such as
    `loan.return_date is not None` tests the old value (already returned),
    so it stays among the early preconditions.
    """
    try:
        expression = ast.parse(check, mode="eval").body
    except SyntaxError:
        return []
    if not isinstance(expression, ast.Compare):
        return []
    if not any(isinstance(op, (ast.Gt, ast.Lt, ast.GtE, ast.LtE))
               for op in expression.ops):
        return []
    found = []
    for node in ast.walk(expression):
        if isinstance(node, ast.Attribute):
            name = ast.unparse(node)
            if name in assigned:
                found.append(name)
    return sorted(set(found))


def _contract_lines(contract):
    """The human's method contract as prompt lines.

    The generator knows the schema, never the domain: every name below comes
    from the record. A library return and a stock consumption render through
    the same function.

    A check that compares a field the body sets is about the new value, so
    it is rendered after the sets and before the save: a small model shown
    it among the preconditions tested the old value (still None) and the
    branch could never fire. Existence checks such as `return_date is not
    None` stay early; they are about the old value.
    """
    if not contract:
        return []
    lines = ["The human-confirmed contract for this method (where it",
             "differs from the requirement, this contract wins):"]
    preconditions = contract.get("preconditions") or []
    effects = contract.get("effects") or []
    assigned = {item["target"] for item in effects
                if item.get("op") == "set" and item.get("target")}
    early, late = [], []
    for item in preconditions:
        named = _ordered_assigned_fields(item.get("check") or "", assigned)
        if named:
            late.append((item, named))
        else:
            early.append(item)
    if early:
        lines.append("  preconditions:")
        for item in early:
            check = item["check"]
            error = item.get("error")
            raise_when = item.get("raise_when")
            if error and raise_when in ("true", "false"):
                guard = (f"if {check}: raise {error}(...)"
                         if raise_when == "true"
                         else f"if not ({check}): raise {error}(...)")
                lines.append(
                    f"    - raise `{error}` when `{check}` is {raise_when}; "
                    f"write exactly `{guard}`")
            else:
                suffix = f"; otherwise raise `{error}`" if error else ""
                lines.append(f"    - `{check}`{suffix}")
    creates = contract.get("creates") or []
    if creates:
        lines.append("  creates:")
        for item in creates:
            class_name, call = item.get("class"), item.get("call")
            if class_name and call:
                lines.append(
                    f"    - create `models.{class_name}` through `{call}(...)`")
            elif call:
                lines.append(f"    - create through `{call}(...)`")
            elif class_name:
                lines.append(f"    - create `models.{class_name}`")
    def effect_line(item):
        target, op = item["target"], item["op"]
        detail = ""
        if op == "set":
            detail = f" to `{item['value']}`" if "value" in item else ""
        elif "by" in item:
            detail = f" by `{item['by']}`"
        return f"    - {op} `{target}`{detail}"

    def late_line(item):
        check = item.get("check") or ""
        error = item.get("error")
        raise_when = item.get("raise_when")
        if error and raise_when in ("true", "false"):
            guard = (f"if {check}: raise {error}(...)"
                     if raise_when == "true"
                     else f"if not ({check}): raise {error}(...)")
            return f"    - then, before saving, write `{guard}`"
        return f"    - then, before saving, check `{check}`"

    rendered_late = set()
    if effects:
        lines.append("  effects:")
        index = 0
        while index < len(effects):
            item = effects[index]
            write = item.get("write")
            group = [item]
            cursor = index + 1
            if write:
                while cursor < len(effects) \
                        and effects[cursor].get("write") == write:
                    group.append(effects[cursor])
                    cursor += 1
            for member in group:
                lines.append(effect_line(member))
            group_targets = {member.get("target") for member in group
                             if member.get("target")}
            for late_item, named in late:
                if id(late_item) in rendered_late:
                    continue
                if any(target in group_targets for target in named):
                    lines.append(late_line(late_item))
                    rendered_late.add(id(late_item))
            if write:
                owners = []
                for member in group:
                    prefix = (member.get("target") or "").split(".")[0]
                    if prefix and prefix not in owners:
                        owners.append(prefix)
                noun = (" and ".join(f"`{owner}`" for owner in owners)
                        if owners else "record")
                lines.append(
                    f"    - save the changed {noun} with `{write}(...)`")
            index = cursor
    reads = contract.get("reads") or []
    if reads:
        lines.append("  reads:")
        for item in reads:
            via = f" (related through `{item['via']}`)" if item.get("via") \
                else ""
            lines.append(
                f"    - read `{item['entity']}.{item['field']}` from the "
                f"`{item['entity']}` records{via}; matching against the "
                f"foreign key alone is wrong")
    derives = contract.get("derives") or []
    if derives:
        lines.append("  derived values (in memory only):")
        for item in derives:
            lines.append(
                f"    - every returned record carries `{item['target']}` = "
                f"{item['value']!r}: set it on the returned objects and do "
                "not save it (no `update` call)")
    order = contract.get("order") or []
    if order:
        lines.append("  order: " + " -> ".join(f"`{step}`" for step in order))
    forbid = contract.get("forbid") or []
    if forbid:
        lines.append("  forbidden:")
        for item in forbid:
            message = f": {item['message']}" if item.get("message") else ""
            lines.append(
                f"    - the value assigned to `{item['target']}` must not "
                f"read `{item['reads']}`{message}")
    for late_item, _named in late:
        if id(late_item) not in rendered_late:
            lines.append(late_line(late_item))
            rendered_late.add(id(late_item))
    if len(lines) == 1:
        return []
    return lines + [""]


def _target_contract(info, files, requirements="", contract=None):
    """The target method, its requirement and confirmed contract, above the ask.

    The API block is long by design; a small model does not reliably
    retrieve a schema from its middle. The class the declared return type
    names is the one the body must construct or mutate, so it goes last.
    The requirement sentence goes first so the model does not have to find
    it in the middle. The human-confirmed contract follows it: those are the
    only domain-specific facts the generator uses, and they come from a
    review record rather than a phrase in this file.
    """
    lines = []
    requirement = _requirements_line(requirements, _stub_method(info))
    if requirement:
        lines += ["The requirement for this method:", "    " + requirement,
                  ""]
    lines += _contract_lines(contract)
    signature = (info.get("def") or "").strip()
    if signature:
        lines += ["The method you are writing:", "    " + signature, ""]
    declared = _declared_return(info)
    if declared:
        source = _class_source(files.get("models.py") or "", declared)
        if source:
            lines += [f"`models.{declared}` is exactly:", "```python",
                      *source.splitlines(), "```", ""]
    if info.get("file") == "services.py":
        lines += ["Changing a dataclass does not save it: call the",
                  "repository's `update_*` method with the instance.",
                  "Returning the mutated object alone saves nothing.", ""]
    else:
        lines += ["Changing a record dict does not save it: write through",
                  "`self._store.update(...)`.", ""]
        lines += _store_api_lines(files) + [""]
    return lines

